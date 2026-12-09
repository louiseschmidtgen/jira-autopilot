import re
from pathlib import Path

import pytest

from autopilot.models import JiraCard, ProposedUnit, TriageResult
from autopilot.resolve import RepoCatalog, RepoEntry, ResolvedUnit, branch_name, resolve

EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "repos.example.yaml"


def _card(summary: str = "Add retry to sync") -> JiraCard:
    return JiraCard(
        key="DEMO-12",
        issue_type="Task",
        status="To Do",
        summary=summary,
        description="",
        parent_key=None,
        labels=(),
        story_points=None,
        updated="2026-01-01T00:00:00Z",
    )


def _triage(*units: ProposedUnit) -> TriageResult:
    return TriageResult(
        card_class="code",
        autonomy="L1",
        work_units=list(units),
        needs_context=False,
        rationale="clear code change",
    )


@pytest.mark.parametrize(
    ("summary", "expected"),
    [
        ("Fix the CNI bug", "DEMO-12/fix-the-cni-bug"),
        ("Crème brûlée für Ångström", "DEMO-12/creme-brulee-fur-angstrom"),
        ("  [api] Handle: errors!!  (v2) ", "DEMO-12/api-handle-errors-v2"),
        ("", "DEMO-12/work"),
        ("!!! ??? ...", "DEMO-12/work"),
        ("日本語", "DEMO-12/work"),
        (
            "Upgrade the controller manager to the newest supported release",
            "DEMO-12/upgrade-the-controller-manager-to-the-ne",
        ),
        ("a" * 39 + " bcd", "DEMO-12/" + "a" * 39),
    ],
)
def test_branch_name(summary: str, expected: str) -> None:
    assert branch_name("DEMO-12", summary) == expected


def test_branch_name_slug_is_bounded() -> None:
    slug = branch_name("DEMO-12", "word " * 50).split("/", 1)[1]
    assert len(slug) <= 40
    assert not slug.endswith("-")


def test_catalog_missing_file_is_empty(tmp_path: Path) -> None:
    catalog = RepoCatalog.load(tmp_path / "absent.yaml")
    assert catalog.repos == {}
    assert catalog.get("example-org/service") is None


def test_catalog_empty_file_is_empty(tmp_path: Path) -> None:
    path = tmp_path / "repos.yaml"
    path.write_text("", encoding="utf-8")
    assert RepoCatalog.load(path).repos == {}


def test_catalog_example_loads() -> None:
    catalog = RepoCatalog.load(EXAMPLE)
    service = catalog.get("example-org/service")
    assert service is not None
    assert service.base_branch == "main"
    assert service.checks["unit"] == ["tox", "-e", "unit"]
    assert service.reviewers == ["reviewer-handle"]
    assert ".github/workflows/**" in service.protected_paths
    docs = catalog.get("example-org/docs")
    assert docs is not None
    assert docs.base_branch == "develop"


def test_catalog_entry_defaults(tmp_path: Path) -> None:
    path = tmp_path / "repos.yaml"
    path.write_text("repos:\n  example-org/tool: {}\n", encoding="utf-8")
    assert RepoCatalog.load(path).get("example-org/tool") == RepoEntry()


@pytest.mark.parametrize(
    "content",
    [
        "- example-org/service\n",
        "projects: {}\n",
        "repos:\n  not-a-repo: {}\n",
        "repos:\n  example-org/service: {branch: main}\n",
        "repos:\n  example-org/service: {checks: {deploy: [make]}}\n",
        "repos:\n  example-org/service: {checks: {lint: make lint}}\n",
        "repos:\n  example-org/service: {checks: {lint: []}}\n",
        "repos: [unclosed\n",
    ],
)
def test_catalog_invalid_names_path(tmp_path: Path, content: str) -> None:
    path = tmp_path / "repos.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match=re.escape(str(path))):
        RepoCatalog.load(path)


def test_resolve_base_branch_precedence() -> None:
    catalog = RepoCatalog(
        {
            "example-org/service": RepoEntry(base_branch="develop"),
            "example-org/docs": RepoEntry(base_branch="trunk"),
        }
    )
    triage = _triage(
        ProposedUnit(repo="example-org/service", rationale="code"),
        ProposedUnit(repo="example-org/docs", base_branch="release-1.0", rationale="docs"),
        ProposedUnit(repo="example-org/unknown", rationale="other"),
    )
    units = resolve(_card(), triage, catalog)
    assert [(u.repo, u.base_branch, u.known) for u in units] == [
        ("example-org/service", "develop", True),
        ("example-org/docs", "release-1.0", True),
        ("example-org/unknown", "main", False),
    ]
    assert {u.branch for u in units} == {"DEMO-12/add-retry-to-sync"}


def test_resolve_dedupes_first_wins() -> None:
    triage = _triage(
        ProposedUnit(repo="example-org/service", base_branch="stable", rationale="first"),
        ProposedUnit(repo="example-org/service", rationale="second"),
    )
    assert resolve(_card(), triage, RepoCatalog()) == [
        ResolvedUnit(
            repo="example-org/service",
            base_branch="stable",
            branch="DEMO-12/add-retry-to-sync",
            known=False,
            rationale="first",
        )
    ]


def test_resolve_without_units() -> None:
    assert resolve(_card(), _triage(), RepoCatalog()) == []
