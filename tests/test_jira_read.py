"""Read-only Jira access: paging, write blocking, credentials, errors and parsing."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from autopilot.config import JiraSettings
from autopilot.jira_read import (
    FIELDS,
    JiraAuthError,
    JiraError,
    JiraWriteBlocked,
    RestJiraReader,
    SnapshotJiraReader,
    adf_to_text,
    parse_issue,
    urllib_transport,
)

FIXTURES = Path(__file__).parent / "fixtures" / "jira"
SETTINGS = JiraSettings(jql="project = DEMO ORDER BY key", page_size=2)
SEARCH_URL = "https://example.atlassian.net/rest/api/3/search/jql"
USER = "demo-user"
CRED = "demo-api-value"
ENV = {SETTINGS.email_env: USER, SETTINGS.token_env: CRED}
EXPECTED_AUTH = "Basic " + base64.b64encode(f"{USER}:{CRED}".encode()).decode("ascii")


@dataclass(frozen=True)
class Call:
    method: str
    url: str
    headers: Mapping[str, str]
    body: bytes | None


@dataclass
class FakeTransport:
    responses: list[tuple[int, bytes]]
    calls: list[Call] = field(default_factory=list)

    def __call__(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, bytes]:
        self.calls.append(Call(method, url, dict(headers), body))
        return self.responses.pop(0)


def _page(name: str) -> tuple[int, bytes]:
    return 200, (FIXTURES / name).read_bytes()


def _issues(name: str) -> list[dict[str, object]]:
    issues: list[dict[str, object]] = json.loads((FIXTURES / name).read_text())["issues"]
    return issues


def test_search_follows_page_tokens_with_read_only_post() -> None:
    transport = FakeTransport([_page("search_page1.json"), _page("search_page2.json")])
    reader = RestJiraReader(SETTINGS, transport=transport, env=ENV)

    cards = reader.search()

    assert [card.key for card in cards] == ["DEMO-1", "DEMO-2", "DEMO-3"]
    assert [(call.method, call.url) for call in transport.calls] == [("POST", SEARCH_URL)] * 2
    first, second = (json.loads(call.body or b"") for call in transport.calls)
    assert first == {"jql": SETTINGS.jql, "fields": FIELDS, "maxResults": 2}
    assert second == {**first, "nextPageToken": "page-2-token"}
    for call in transport.calls:
        assert call.headers["Authorization"] == EXPECTED_AUTH
        assert call.headers["Accept"] == "application/json"
        assert call.headers["Content-Type"] == "application/json"


def test_search_stops_without_next_page_token() -> None:
    body = json.dumps({"issues": _issues("search_page2.json")}).encode()
    transport = FakeTransport([(200, body)])

    cards = RestJiraReader(SETTINGS, transport=transport, env=ENV).search()

    assert [card.key for card in cards] == ["DEMO-3"]
    assert len(transport.calls) == 1


def test_env_is_read_lazily_from_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(SETTINGS.email_env, raising=False)
    monkeypatch.delenv(SETTINGS.token_env, raising=False)
    transport = FakeTransport([_page("search_page2.json")])
    reader = RestJiraReader(SETTINGS, transport=transport)
    monkeypatch.setenv(SETTINGS.email_env, USER)
    monkeypatch.setenv(SETTINGS.token_env, CRED)

    reader.search()

    assert transport.calls[0].headers["Authorization"] == EXPECTED_AUTH


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("PUT", "/rest/api/3/issue/DEMO-1"),
        ("POST", "/rest/api/3/issue"),
        ("POST", "/rest/api/3/issue/DEMO-1/transitions"),
        ("DELETE", "/rest/api/3/issue/DEMO-1"),
        ("GET", "/rest/api/3/search/jql"),
        ("POST", "/rest/api/3/search/jql?expand=changelog"),
    ],
)
def test_non_allow_listed_requests_are_blocked_before_transport(method: str, path: str) -> None:
    transport = FakeTransport([(200, b"{}")])
    reader = RestJiraReader(SETTINGS, transport=transport, env=ENV)

    with pytest.raises(JiraWriteBlocked, match="allow-listed"):
        reader._request(method, path, {"fields": {"summary": "changed"}})

    assert transport.calls == []


@pytest.mark.parametrize("missing", [SETTINGS.email_env, SETTINGS.token_env])
@pytest.mark.parametrize("empty", [True, False])
def test_missing_credentials_name_the_variable(missing: str, empty: bool) -> None:
    env = dict(ENV)
    if empty:
        env[missing] = ""
    else:
        del env[missing]
    transport = FakeTransport([_page("search_page2.json")])

    with pytest.raises(JiraAuthError) as info:
        RestJiraReader(SETTINGS, transport=transport, env=env).search()

    assert missing in str(info.value)
    assert USER not in str(info.value)
    assert CRED not in str(info.value)
    assert transport.calls == []


def test_error_status_raises_with_truncated_body_and_no_credentials() -> None:
    transport = FakeTransport([(401, b"x" * 1000)])

    with pytest.raises(JiraError) as info:
        RestJiraReader(SETTINGS, transport=transport, env=ENV).search()

    message = str(info.value)
    assert "401" in message
    assert "x" * 300 in message
    assert "x" * 301 not in message
    for secret in (EXPECTED_AUTH, EXPECTED_AUTH.removeprefix("Basic "), CRED, "Authorization"):
        assert secret not in message


def test_error_on_second_page_raises() -> None:
    transport = FakeTransport([_page("search_page1.json"), (503, b"unavailable")])

    with pytest.raises(JiraError, match="503: unavailable"):
        RestJiraReader(SETTINGS, transport=transport, env=ENV).search()


def test_urllib_transport_rejects_non_https() -> None:
    with pytest.raises(ValueError, match="https"):
        urllib_transport("POST", "http://example.atlassian.net/rest/api/3/search/jql", {}, None, 1)


def test_parse_issue_reads_fields_and_detects_epic() -> None:
    epic_raw, story_raw = _issues("search_page1.json")

    epic = parse_issue(epic_raw)
    story = parse_issue(story_raw)

    assert epic.is_epic
    assert epic.description == "Umbrella for observer work."
    assert epic.story_points is None
    assert not story.is_epic
    assert story.issue_type == "Story"
    assert story.status == "To Do"
    assert story.summary == "Mirror cards into SQLite"
    assert story.parent_key == "DEMO-1"
    assert story.labels == ("observer", "sqlite")
    assert story.story_points == 3.0
    assert story.updated == "2026-12-02T10:30:00.000+0000"
    assert story.description == "Context: https://github.com/demo/repo/issues/3"


def test_parse_issue_tolerates_missing_optional_fields() -> None:
    card = parse_issue({"key": "DEMO-9", "fields": {"description": None, "parent": None}})

    assert card.key == "DEMO-9"
    assert (card.issue_type, card.status, card.summary, card.description) == ("", "", "", "")
    assert card.parent_key is None
    assert card.labels == ()
    assert card.story_points is None


def test_parse_issue_keeps_markdown_description() -> None:
    (raw,) = _issues("search_page2.json")

    card = parse_issue(raw)

    assert card.description == "## Goal\n\nPrint a **daily** digest."
    assert card.story_points == 1.5


def test_parse_issue_requires_key() -> None:
    with pytest.raises(JiraError, match="key"):
        parse_issue({"fields": {"summary": "no key"}})


def _node(kind: str, *content: object, **attrs: object) -> dict[str, object]:
    return {"type": kind, "attrs": attrs, "content": list(content)}


def _text(text: str, href: str | None = None) -> dict[str, object]:
    marks: list[dict[str, object]] = [{"type": "strong"}]
    if href:
        marks.append({"type": "link", "attrs": {"href": href}})
    return {"type": "text", "text": text, "marks": marks}


def test_adf_to_text_renders_blocks_links_cards_and_mentions() -> None:
    same = "https://example.com/same"
    doc = _node(
        "doc",
        _node("heading", _text("Goal"), level=2),
        _node(
            "paragraph",
            _text("See "),
            _text("the design", "https://example.com/design"),
            _text(" and "),
            _node("inlineCard", url="https://github.com/demo/repo/pull/7"),
            {"type": "hardBreak"},
            _text(same, same),
        ),
        _node("paragraph"),
        _node("paragraph"),
        _node(
            "bulletList",
            _node("listItem", _node("paragraph", _text("ask "), _node("mention", text="@Demo"))),
            _node("listItem", _node("paragraph", _text("second"))),
        ),
        _node("codeBlock", _text("make test"), language="bash"),
        _node("expand", _node("paragraph", _text("detail")), title="More"),
        _node("blockCard", url="https://example.com/board"),
    )

    assert adf_to_text(doc) == (
        "Goal\n"
        "See the design (https://example.com/design) and https://github.com/demo/repo/pull/7\n"
        "https://example.com/same\n"
        "\n"
        "- ask @Demo\n"
        "- second\n"
        "make test\n"
        "detail\n"
        "https://example.com/board"
    )


def test_adf_to_text_handles_empty_input() -> None:
    assert adf_to_text(None) == ""
    assert adf_to_text({"type": "doc", "content": []}) == ""


def test_snapshot_reader_accepts_issues_object() -> None:
    cards = SnapshotJiraReader(FIXTURES / "snapshot.json").search()

    assert [card.key for card in cards] == ["DEMO-10", "DEMO-11"]
    assert cards[0].is_epic
    assert cards[0].description == ""
    assert cards[1].parent_key == "DEMO-10"
    assert cards[1].labels == ("a", "b")


def test_snapshot_reader_accepts_bare_list(tmp_path: Path) -> None:
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(_issues("snapshot.json")), encoding="utf-8")

    cards = SnapshotJiraReader(path).search()

    assert [card.key for card in cards] == ["DEMO-10", "DEMO-11"]


def test_snapshot_reader_rejects_other_shapes(tmp_path: Path) -> None:
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps({"items": []}), encoding="utf-8")

    with pytest.raises(JiraError, match="list"):
        SnapshotJiraReader(path).search()
