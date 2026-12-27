import os
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tests.test_gke_pr_admission import runs, step_blocks, step_env
from tests.test_pr_workflows import job_blocks, workflow_step_fields


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "release_version.py"
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
DATE_STEP = "Date the changelog heading"
COMMIT_STEP = "Commit + tag + push"


def _changelog_command(mode, path, version, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "changelog", mode, str(path), version, *args],
        capture_output=True, text=True, check=False,
    )


def _release_steps():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    return step_blocks(job_blocks(workflow)["release"])


def _step_index(steps, name):
    for index, step in enumerate(steps):
        if workflow_step_fields(step).get("name") == name:
            return index
    pytest.fail(f"release step {name!r} is missing")


# Writing adds a fresh Unreleased heading above the dated heading and preserves the rest.
def test_write_dates_only_the_unreleased_heading(tmp_path):
    changelog = tmp_path / "CHANGELOG.md"
    before = b"# Changelog\r\n\r\n"
    after = (
        "\r\n\r\n- Keep ## Unreleased (1.16.0) and café.  \n"
        "## 1.15.0 — 2026-12-02\r\n- Earlier notes"
    ).encode("utf-8")
    changelog.write_bytes(before + b"## Unreleased (1.16.0)" + after)

    result = _changelog_command("write", changelog, "1.16.0", "--date=2026-12-03")

    assert result.returncode == 0, result.stderr
    headings = "## Unreleased\r\n\r\n## 1.16.0 — 2026-12-03".encode("utf-8")
    assert changelog.read_bytes() == before + headings + after


# Checking reports why each invalid changelog cannot be released.
@pytest.mark.parametrize(("text", "reason"), [
    pytest.param(
        "## Release note policy\n\nRelease notes.\n",
        "{path}: missing release heading", id="missing",
    ),
    pytest.param(
        "## Unreleased (1.16.1)\n",
        "expected first release heading '## Unreleased' or '## Unreleased (1.16.0)', "
        "found '## Unreleased (1.16.1)'",
        id="wrong-version",
    ),
    pytest.param(
        "## Unreleased (1.16.0)\n\n## Unreleased (1.16.0)\n",
        "extra Unreleased heading: '## Unreleased (1.16.0)'", id="extra-unreleased",
    ),
    pytest.param(
        "## 1.15.0 — 2026-12-02\n\n## Unreleased (1.16.0)\n",
        "found '## 1.15.0 — 2026-12-02'", id="version-heading-first",
    ),
    pytest.param(
        "## Unreleased (1.16.0)\n\n## 1.16.0 — 2026-12-02\n",
        "release heading already exists: '## 1.16.0 — 2026-12-02'", id="already-dated",
    ),
])
def test_check_refuses_invalid_changelog_heading(tmp_path, text, reason):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_bytes(("# Changelog\n\n" + text).encode("utf-8"))

    result = _changelog_command("check", changelog, "1.16.0")

    assert result.returncode == 1, result.stderr
    assert result.stderr.startswith("::error::"), result.stderr
    assert reason.format(path=changelog) in result.stderr, result.stderr


# Writing keeps the policy first and leaves a fresh Unreleased heading above the dated heading.
def test_write_dates_unreleased_below_release_note_policy(tmp_path):
    changelog = tmp_path / "CHANGELOG.md"
    policy = b"# Changelog\n\n## Release note policy\r\n\r\n- Keep release notes.\r\n\r\n"
    notes = b"\r\n\r\n- New notes.\n"
    changelog.write_bytes(policy + b"## Unreleased (1.16.0)" + notes)

    result = _changelog_command("write", changelog, "1.16.0", "--date=2026-12-03")

    assert result.returncode == 0, result.stderr
    headings = "## Unreleased\r\n\r\n## 1.16.0 — 2026-12-03".encode("utf-8")
    assert changelog.read_bytes() == policy + headings + notes


# Writing keeps the prerelease suffix and uses LF for new lines when the heading has no line ending.
def test_write_keeps_the_prerelease_suffix(tmp_path):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_bytes(b"## Unreleased (1.16.0-rc.1)")

    result = _changelog_command("write", changelog, "1.16.0-rc.1", "--date=2026-12-03")

    assert result.returncode == 0, result.stderr
    assert changelog.read_bytes() == "## Unreleased\n\n## 1.16.0-rc.1 — 2026-12-03".encode("utf-8")


# Checking accepts a bare Unreleased heading, and writing dates its notes the same way.
def test_check_and_write_accept_bare_unreleased_heading(tmp_path):
    changelog = tmp_path / "CHANGELOG.md"
    notes = b"\n\n- New notes.\n"
    changelog.write_bytes(b"## Unreleased" + notes)

    checked = _changelog_command("check", changelog, "1.16.0")
    assert checked.returncode == 0, checked.stderr

    written = _changelog_command("write", changelog, "1.16.0", "--date=2026-12-03")
    assert written.returncode == 0, written.stderr
    headings = "## Unreleased\n\n## 1.16.0 — 2026-12-03".encode("utf-8")
    assert changelog.read_bytes() == headings + notes


# Checking a valid heading leaves the file byte for byte as it was.
def test_check_leaves_changelog_bytes_untouched(tmp_path):
    changelog = tmp_path / "CHANGELOG.md"
    original = "# Changelog\r\n\n## Unreleased (1.16.0)\r\n\n- Notes for café.  ".encode("utf-8")
    changelog.write_bytes(original)

    result = _changelog_command("check", changelog, "1.16.0")

    assert result.returncode == 0, result.stderr
    assert changelog.read_bytes() == original


# The changelog is dated right after VERSION and before release checks and publication, even on a dry run.
def test_changelog_step_runs_after_version_on_every_release_run():
    steps = _release_steps()
    position = _step_index(steps, DATE_STEP)
    assert position == _step_index(steps, "Write VERSION") + 1
    for later in ("Run conformance gate (blocking)", "Build sdist + wheel", "Publish to PyPI", COMMIT_STEP):
        assert position < _step_index(steps, later), f"the changelog must be dated before {later}"
    assert "if" not in workflow_step_fields(steps[position])


# The release commit includes both the new VERSION and the dated changelog.
def test_release_commit_adds_version_and_changelog_together():
    steps = _release_steps()
    commands, = runs(steps[_step_index(steps, COMMIT_STEP)])
    before_commit, found, _ = commands.partition("\ngit commit ")
    assert found, "the release step must make a commit"
    added = [
        shlex.split(line, comments=True)[2:]
        for line in before_commit.splitlines()
        if line.startswith("git add ")
    ]
    assert any({"VERSION", "CHANGELOG.md"}.issubset(files) for files in added), (
        "git add must include VERSION and CHANGELOG.md"
    )


# The commit uses the changelog step's timestamp for both Git dates.
def test_release_commit_dates_come_from_the_changelog_step():
    steps = _release_steps()
    dated = steps[_step_index(steps, DATE_STEP)]
    step_id = workflow_step_fields(dated)["id"]
    commands, = runs(dated)
    assert r'''printf 'timestamp=%s\n' "$timestamp" >> "$GITHUB_OUTPUT"''' in commands.splitlines()
    commit = step_env(steps[_step_index(steps, COMMIT_STEP)])
    timestamp = "${{ steps." + step_id + ".outputs.timestamp }}"
    assert commit.get("GIT_AUTHOR_DATE") == timestamp
    assert commit.get("GIT_COMMITTER_DATE") == timestamp


def _dated(tmp_path, moment, asked):
    """Run the shipped step at `moment` (UTC): its exit, the heading and the timestamp it hands on."""
    step = _release_steps()[_step_index(_release_steps(), DATE_STEP)]
    assert step_env(step).get("RELEASE_DATE") == "${{ inputs.date }}"
    commands, = runs(step)
    epoch = int(datetime.fromisoformat(moment).replace(tzinfo=timezone.utc).timestamp())
    tools = tmp_path / "tools"
    tools.mkdir()
    # Only the reading of the clock is replaced; every other call is the machine's own date.
    (tools / "date").write_text(
        f'#!/bin/sh\nif [ "$*" = "+%s" ]; then echo {epoch}; else exec {shutil.which("date")} "$@"; fi\n',
        encoding="utf-8",
    )
    (tools / "date").chmod(0o755)
    (tools / "python3").symlink_to(sys.executable)
    (tmp_path / "scripts").symlink_to(SCRIPT.parent)
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n\n## Unreleased\n\n- New notes.\n", encoding="utf-8")
    (tmp_path / "output").touch()
    done = subprocess.run(
        ["bash", "-c", commands], cwd=tmp_path, capture_output=True, text=True, check=False,
        env={**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "NEW_VERSION": "1.16.0",
             "RELEASE_DATE": asked, "GITHUB_OUTPUT": str(tmp_path / "output")},
    )
    heading = [line for line in (tmp_path / "CHANGELOG.md").read_text(encoding="utf-8").splitlines()
               if line.startswith("## 1.16.0")]
    return done, heading, (tmp_path / "output").read_text(encoding="utf-8").strip(), epoch


# Without a day the heading and the commit go by UTC, as before.
def test_a_release_without_a_day_is_dated_by_utc(tmp_path):
    done, heading, handed_on, _epoch = _dated(tmp_path, "2030-12-31T23:30:00", "")

    assert done.returncode == 0, done.stdout + done.stderr
    assert heading == ["## 1.16.0 — 2030-12-31"]
    assert handed_on == "timestamp=2030-12-31T23:30:00+0000"


# The given day stands in the heading, and the commit's date shows the same day without moving the moment.
@pytest.mark.parametrize(("moment", "asked", "timestamp"), [
    pytest.param("2030-12-31T23:30:00", "2031-01-01", "2031-01-01T07:30:00+0800", id="morning-in-the-east"),
    pytest.param("2030-12-31T23:30:00", "2030-12-31", "2030-12-31T23:30:00+0000", id="the-day-by-utc"),
    pytest.param("2030-12-31T11:00:00", "2031-01-01", "2031-01-01T01:00:00+1400", id="first-place-with-the-day"),
    pytest.param("2031-01-01T03:00:00", "2030-12-31", "2030-12-31T15:00:00-1200", id="last-place-with-the-day"),
])
def test_a_given_day_dates_the_heading_and_the_commit(tmp_path, moment, asked, timestamp):
    done, heading, handed_on, epoch = _dated(tmp_path, moment, asked)

    assert done.returncode == 0, done.stdout + done.stderr
    assert heading == [f"## 1.16.0 — {asked}"]
    assert handed_on == f"timestamp={timestamp}"
    assert datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%S%z").timestamp() == epoch, "the commit must keep the true moment"


# A day that is over, or hasn't come, or isn't one, stops the release before anything is written.
@pytest.mark.parametrize("asked", ["2030-12-30", "2031-01-02", "2030-01-01", "01.01.2031", "tomorrow"])
def test_a_day_that_is_not_today_anywhere_is_refused(tmp_path, asked):
    done, heading, handed_on, _epoch = _dated(tmp_path, "2030-12-31T23:30:00", asked)

    assert done.returncode == 1
    assert f"::error::'{asked}' isn't today anywhere on earth; by UTC it is 2030-12-31" in done.stdout
    assert heading == [] and handed_on == ""
