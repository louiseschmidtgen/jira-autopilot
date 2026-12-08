"""Public-content guard tests; every sensitive sample is assembled at runtime."""

from pathlib import Path

import pytest

from autopilot.guards.public_content import JIRA_PROJECT_KEYS, main, scan_paths, scan_text

ISSUE_KEY = JIRA_PROJECT_KEYS[0] + "-" + "1234"

SAMPLES = [
    ("jira_key", ISSUE_KEY),
    ("internal_host", "warthogs" + ".atlassian.net"),
    ("internal_host", "chat." + "canonical" + ".com"),
    ("internal_host", "wiki." + "canonical" + ".com"),
    ("internal_host", "ci-runner" + ".internal"),
    ("google_doc", "docs." + "google.com/document/d/abc"),
    ("email", "someone" + "@" + "example.org"),
    ("token", "gh" + "p_" + "a" * 36),
    ("token", "github" + "_pat_" + "A" * 30),
    ("token", "s" + "k-" + "B" * 24),
    ("token", "AK" + "IA" + "C" * 16),
    ("token", "-" * 5 + "BEGIN OPENSSH PRIVATE KEY" + "-" * 5),
]


@pytest.mark.parametrize(("rule", "sample"), SAMPLES)
def test_rule_detected_with_redacted_excerpt(rule: str, sample: str) -> None:
    findings = scan_text(f"clean line\nsee {sample} here\n", "notes.txt")

    assert [(f.path, f.line, f.rule) for f in findings] == [("notes.txt", 2, rule)]
    assert sample not in findings[0].excerpt
    assert findings[0].excerpt == f"{rule} at column 5"


@pytest.mark.parametrize(
    "text",
    [
        "Plain prose about bounded agent loops and approval gates.",
        "https://ubuntu.com/kubernetes and https://canonical.com",
        "https://www." + "canonical.com/about",
        "https://github.com/canonical/k8s-snap",
        "Co-authored-by: bot <" + "noreply" + "@github.com>",
        "Signed-off-by: bot <" + "123+bot" + "@users.noreply.github.com>",
        "task-" + "x" * 30,
        "OTHER-" + "42",
    ],
)
def test_public_text_passes(text: str) -> None:
    assert scan_text(text, "README.md") == []


def test_scan_paths_skips_binary_and_ignored_dirs(tmp_path: Path) -> None:
    (tmp_path / "data.bin").write_bytes(b"\0" + ISSUE_KEY.encode())
    for ignored in (".git", ".venv", "__pycache__"):
        (tmp_path / ignored).mkdir()
        (tmp_path / ignored / "leak.txt").write_text(ISSUE_KEY)
    leak = tmp_path / "src" / "leak.py"
    leak.parent.mkdir()
    leak.write_text(f"# {ISSUE_KEY}\n")

    findings = scan_paths([tmp_path])

    assert [(f.path, f.line, f.rule) for f in findings] == [(str(leak), 1, "jira_key")]


def test_main_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    clean = tmp_path / "clean.md"
    clean.write_text("nothing to see\n")
    dirty = tmp_path / "dirty.md"
    dirty.write_text("intro\nfixes " + ISSUE_KEY + "\n")

    assert main([str(clean)]) == 0
    assert capsys.readouterr().out == ""

    assert main([str(clean), str(dirty)]) == 1
    out = capsys.readouterr().out
    assert out == f"{dirty}:2: jira_key\n"
    assert ISSUE_KEY not in out


def test_commit_msg_mode(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text("Add guard\n\nRefs " + ISSUE_KEY + "\n")
    assert main(["--commit-msg", str(message)]) == 1
    assert capsys.readouterr().out == f"{message}:3: jira_key\n"


def test_commit_msg_scans_comments_and_scissors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # git -m and --cleanup=verbatim keep these lines, so they must be scanned.
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text(
        "Add guard\n\n# On branch " + ISSUE_KEY + "/guard\n"
        "# ------------------------ >8 ------------------------\n"
        "+mentions " + ISSUE_KEY + " in the verbose diff\n"
    )
    assert main(["--commit-msg", str(message)]) == 1
    assert capsys.readouterr().out == f"{message}:3: jira_key\n{message}:5: jira_key\n"
