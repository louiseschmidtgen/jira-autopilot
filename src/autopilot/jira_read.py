"""Read-only Jira access: REST search with an endpoint allow-list, and JSON snapshots."""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Final, Protocol

from autopilot.config import JiraSettings
from autopilot.models import JiraCard

SEARCH_PATH: Final = "/rest/api/3/search/jql"
READ_ENDPOINTS: Final = frozenset({("POST", SEARCH_PATH)})
POINTS_FIELD: Final = "customfield_10016"
FIELDS: Final = [
    "summary",
    "status",
    "issuetype",
    "parent",
    "description",
    "labels",
    "updated",
    POINTS_FIELD,
]
ERROR_BODY_CHARS: Final = 300

_CARDS: Final = frozenset({"inlineCard", "blockCard", "embedCard"})
_BLOCKS: Final = frozenset(
    {"paragraph", "heading", "listItem", "codeBlock", "blockquote", "blockCard", "embedCard"}
)
_EXCESS_NEWLINES: Final = re.compile(r"\n{3,}")


class JiraError(Exception):
    """Jira returned an error or data this module cannot interpret."""


class JiraAuthError(JiraError):
    """Credentials are not available from the configured environment variables."""


class JiraWriteBlocked(RuntimeError):
    """A request outside the read-only endpoint allow-list was attempted."""


class Transport(Protocol):
    """Performs one HTTP exchange and returns (status code, response body)."""

    def __call__(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, bytes]: ...


class JiraReader(Protocol):
    """Source of the cards to mirror."""

    def search(self) -> list[JiraCard]: ...


def urllib_transport(
    method: str,
    url: str,
    headers: Mapping[str, str],
    body: bytes | None,
    timeout: float,
) -> tuple[int, bytes]:
    """Transport over urllib; HTTP error responses are returned rather than raised."""
    if urllib.parse.urlsplit(url).scheme != "https":
        raise ValueError(f"only https URLs are allowed: {url}")
    request = urllib.request.Request(url, body, dict(headers), method=method)  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return int(response.status), bytes(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


class RestJiraReader:
    """Searches Jira Cloud via REST; only allow-listed read endpoints can be called."""

    def __init__(
        self,
        settings: JiraSettings,
        *,
        transport: Transport = urllib_transport,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._env = env

    def search(self) -> list[JiraCard]:
        """Return every card matched by the configured JQL, following page tokens."""
        cards: list[JiraCard] = []
        token: str | None = None
        while True:
            payload: dict[str, object] = {
                "jql": self._settings.jql,
                "fields": FIELDS,
                "maxResults": self._settings.page_size,
            }
            if token:
                payload["nextPageToken"] = token
            page = self._request("POST", SEARCH_PATH, payload)
            cards.extend(_parse_issues(page.get("issues", []), "search response"))
            next_token = page.get("nextPageToken")
            if page.get("isLast") is True or not isinstance(next_token, str) or not next_token:
                return cards
            token = next_token

    def _request(
        self, method: str, path: str, payload: Mapping[str, object] | None = None
    ) -> Mapping[str, object]:
        if (method, path) not in READ_ENDPOINTS:
            raise JiraWriteBlocked(f"{method} {path} is not an allow-listed read endpoint")
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": self._authorization(),
        }
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        status, raw = self._transport(
            method, self._settings.site + path, headers, body, float(self._settings.timeout_s)
        )
        text = raw.decode("utf-8", errors="replace")
        if not 200 <= status < 300:
            raise JiraError(f"{method} {path} failed with HTTP {status}: {text[:ERROR_BODY_CHARS]}")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise JiraError(f"{method} {path} returned invalid JSON: {exc}") from None
        if not isinstance(data, Mapping):
            raise JiraError(f"{method} {path} returned {type(data).__name__}, expected an object")
        return data

    def _authorization(self) -> str:
        env = os.environ if self._env is None else self._env
        names = (self._settings.email_env, self._settings.token_env)
        for name in names:
            if not env.get(name):
                raise JiraAuthError(f"environment variable {name} is missing or empty")
        email, token = (env[name] for name in names)
        return "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode("ascii")


class SnapshotJiraReader:
    """Reads issues from a JSON file: {"issues": [...]} or a bare list, in REST issue shape."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def search(self) -> list[JiraCard]:
        data = json.loads(self._path.read_text(encoding="utf-8"))
        issues = data.get("issues") if isinstance(data, Mapping) else data
        return _parse_issues(issues, str(self._path))


def _parse_issues(issues: object, source: str) -> list[JiraCard]:
    if not isinstance(issues, list):
        raise JiraError(f"{source}: issues must be a list")
    cards: list[JiraCard] = []
    for issue in issues:
        if not isinstance(issue, Mapping):
            raise JiraError(f"{source}: each issue must be an object")
        cards.append(parse_issue(issue))
    return cards


def parse_issue(raw: Mapping[str, object]) -> JiraCard:
    """Convert one Jira REST issue to a card; optional fields may be absent or null."""
    key = raw.get("key")
    if not isinstance(key, str) or not key:
        raise JiraError("issue has no key")
    fields = _mapping(raw.get("fields"))
    description = fields.get("description")
    parent_key = _mapping(fields.get("parent")).get("key")
    return JiraCard(
        key=key,
        issue_type=_str(_mapping(fields.get("issuetype")).get("name")),
        status=_str(_mapping(fields.get("status")).get("name")),
        summary=_str(fields.get("summary")),
        description=(
            description.strip() if isinstance(description, str) else adf_to_text(description)
        ),
        parent_key=parent_key if isinstance(parent_key, str) and parent_key else None,
        labels=tuple(sorted(_str_items(fields.get("labels")))),
        story_points=_points(fields.get(POINTS_FIELD)),
        updated=_str(fields.get("updated")),
    )


def _str_items(values: object) -> list[str]:
    return [item for item in values if isinstance(item, str)] if isinstance(values, list) else []


def _points(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def adf_to_text(node: object) -> str:
    """Render an Atlassian Document Format tree as plain text."""
    return _EXCESS_NEWLINES.sub("\n\n", _render(node)).strip()


def _render(node: object) -> str:
    if isinstance(node, list):
        return "".join(_render(child) for child in node)
    if not isinstance(node, Mapping):
        return ""
    kind = node.get("type")
    attrs = _mapping(node.get("attrs"))
    if kind == "hardBreak":
        return "\n"
    if kind == "text":
        text = _render_text(node)
    elif kind in _CARDS:
        text = _str(attrs.get("url"))
    elif kind == "mention":
        text = _str(attrs.get("text"))
    else:
        text = _render(node.get("content"))
    if kind == "listItem":
        text = "- " + text
    if kind in _BLOCKS and not text.endswith("\n"):
        text += "\n"
    return text


def _render_text(node: Mapping[str, object]) -> str:
    text = _str(node.get("text"))
    marks = node.get("marks")
    for mark in marks if isinstance(marks, list) else ():
        mark_map = _mapping(mark)
        if mark_map.get("type") != "link":
            continue
        href = _str(_mapping(mark_map.get("attrs")).get("href"))
        if href and href != text:
            text = f"{text} ({href})"
    return text


def _mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""
