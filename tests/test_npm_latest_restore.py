# tests/test_npm_latest_restore.py
"""Run the shipped step that sets npm's `latest` back, beside an npm made here.

The npm of these tests keeps its dist-tags in a file and writes down every call
that would change something, so each test sees what npm would have been told.
"""
import json
import os
import subprocess
from pathlib import Path
from textwrap import dedent

import pytest

from tests.test_gke_pr_admission import runs, step_blocks, step_env
from tests.test_pr_workflows import job_blocks, workflow_step_fields


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github" / "workflows" / "publish-pyodide.yml").read_text(encoding="utf-8")
PACKAGE = "@pineforge/codegen-pyodide"
STEP = "Set latest back"
SCRATCH = "restore-7-1"

NPM = dedent('''\
    #!/usr/bin/env python3
    import json, os, pathlib, sys
    here = pathlib.Path(__file__).parent
    state = json.loads((here / "state.json").read_text())
    args = [a for a in sys.argv[1:] if a != "--prefer-online"]
    def fail(words):
        print(words, file=sys.stderr)
        sys.exit(1)
    if state.get("down"):
        fail("npm error code ENOTFOUND")
    if args[0] == "view" and args[2] == "version":
        wanted = args[1].rsplit("@", 1)[1]
        if wanted == state.get("no_answer_about"):
            fail("npm error code ETIMEDOUT")
        if wanted not in state["versions"]:
            fail("npm error code E404\\nnpm error 404 No match found for version " + wanted)
        print(wanted)
    elif args[0] == "view":
        name = args[2].split(".", 1)[1]
        shown = state["tags"].get(name)
        if name == "latest" and state.get("lags", 0) > 0 and state.get("moved"):
            state["lags"] -= 1
            shown = state["moved"]
        if shown:
            print(shown)
    elif args[:2] in (["dist-tag", "add"], ["dist-tag", "rm"]):
        with (here / "calls").open("a") as calls:
            calls.write(" ".join(args[1:]) + "\\n")
        name = args[3]
        refused = state.get("refuses", {}).get(args[1] + " " + ("latest" if name == "latest" else "scratch"))
        if refused:
            fail(refused)
        if args[1] == "add":
            if name == "latest":
                state["moved"] = state["tags"]["latest"]
            state["tags"][name] = args[2].rsplit("@", 1)[1]
        else:
            state["tags"].pop(name, None)
    else:
        fail("this npm doesn't know " + " ".join(args))
    (here / "state.json").write_text(json.dumps(state))
''')


def restore_step():
    steps = [s for s in step_blocks(job_blocks(WORKFLOW)["restore-latest"])
             if workflow_step_fields(s).get("name") == STEP]
    assert len(steps) == 1, "the way back must be one step"
    return steps[0]


def restore(tmp_path, tag, dry_run="false", **state):
    """What the step says, and which changes it asked of npm, in their order."""
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "npm").write_text(NPM, encoding="utf-8")
    (tools / "npm").chmod(0o755)
    kept = {"tags": {"latest": "1.1.0", "next": "1.2.0-rc.1"},
            "versions": ["1.0.0", "1.1.0", "1.2.0-rc.1"], **state}
    (tools / "state.json").write_text(json.dumps(kept), encoding="utf-8")
    script, = runs(restore_step())
    done = subprocess.run(
        ["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True, timeout=60,
        env={**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "TAG": tag,
             "DRY_RUN": dry_run, "PACKAGE": PACKAGE, "SCRATCH": SCRATCH, "PAUSE": "0"},
    )
    calls = (tools / "calls").read_text(encoding="utf-8").splitlines() if (tools / "calls").exists() else []
    return done, calls, json.loads((tools / "state.json").read_text(encoding="utf-8"))["tags"]


def test_latest_goes_back_after_the_right_was_tried_on_a_scratch_name(tmp_path):
    done, calls, tags = restore(tmp_path, "v1.0.0")

    assert done.returncode == 0, done.stdout + done.stderr
    assert calls == [f"add {PACKAGE}@1.0.0 {SCRATCH}", f"rm {PACKAGE} {SCRATCH}", f"add {PACKAGE}@1.0.0 latest"]
    assert tags == {"latest": "1.0.0", "next": "1.2.0-rc.1"}
    assert "::notice::latest: 1.1.0 -> 1.0.0" in done.stdout


def test_the_version_that_latest_names_already_proves_the_right_and_changes_nothing(tmp_path):
    done, calls, tags = restore(tmp_path, "v1.1.0")

    assert done.returncode == 0, done.stdout + done.stderr
    assert calls[0] == f"add {PACKAGE}@1.1.0 {SCRATCH}", "the right must be tried here, too"
    assert tags == {"latest": "1.1.0", "next": "1.2.0-rc.1"}


# npm shows a change a little later than it takes it.
def test_a_late_answer_of_npm_is_waited_for(tmp_path):
    done, _calls, tags = restore(tmp_path, "v1.0.0", lags=5)

    assert done.returncode == 0, done.stdout + done.stderr
    assert tags["latest"] == "1.0.0"


def test_an_answer_that_never_comes_is_told(tmp_path):
    done, _calls, _tags = restore(tmp_path, "v1.0.0", lags=1000)

    assert done.returncode == 1
    assert "::error::npm took the change to 1.0.0, but still answers latest = 1.1.0" in done.stdout


@pytest.mark.parametrize(("tag", "state", "reason"), [
    pytest.param("v1.0.9", {}, "1.0.9 isn't published at npm; latest is still 1.1.0", id="not-published"),
    pytest.param("v1.2.0-rc.1", {}, "latest never goes to a prerelease, and 1.2.0-rc.1 is one", id="prerelease"),
    pytest.param("v1.0.0", {"no_answer_about": "1.0.0"},
                 "npm doesn't say whether 1.0.0 is published, its own words stand above; latest is still 1.1.0",
                 id="no-answer-about-the-version"),
    pytest.param("v1.0.0", {"down": True}, "npm doesn't say where latest stands; nothing was changed", id="no-answer"),
    pytest.param("v1.0.0", {"tags": {}}, "npm doesn't say where latest stands; nothing was changed", id="no-latest"),
])
def test_a_wrong_version_is_refused_before_anything_changes(tmp_path, tag, state, reason):
    done, calls, _tags = restore(tmp_path, tag, **state)

    assert done.returncode == 1, done.stdout + done.stderr
    assert "::error::" in done.stdout and reason in done.stdout
    assert calls == []


@pytest.mark.parametrize("code", ["E401", "E403", "E404", "ENEEDAUTH"])
def test_a_missing_right_names_the_tick_that_the_owner_has_to_set(tmp_path, code):
    done, calls, tags = restore(tmp_path, "v1.0.0", refuses={"add scratch": f"npm error code {code}"})

    assert done.returncode == 1
    assert '"Allow npm dist-tag"' in done.stdout and PACKAGE in done.stdout
    assert "latest is still 1.1.0" in done.stdout
    assert code in done.stderr, "npm's own words must be readable"
    assert calls == [f"add {PACKAGE}@1.0.0 {SCRATCH}"], "latest must not be tried without the right"
    assert tags["latest"] == "1.1.0"


def test_another_failure_of_npm_is_not_blamed_on_the_owner(tmp_path):
    done, calls, tags = restore(tmp_path, "v1.0.0", refuses={"add scratch": "npm error code E503"})

    assert done.returncode == 1
    assert "Allow npm dist-tag" not in done.stdout
    assert f"::error::npm didn't move {SCRATCH}, its own words stand above; latest is still 1.1.0" in done.stdout
    assert len(calls) == 1 and tags["latest"] == "1.1.0"


# In the night of a way back a stray name must not keep latest where it is.
def test_a_scratch_name_that_stays_does_not_stop_the_way_back(tmp_path):
    done, _calls, tags = restore(tmp_path, "v1.0.0", refuses={"rm scratch": "npm error code E503"})

    assert done.returncode == 0, done.stdout + done.stderr
    assert "::warning::" in done.stdout and SCRATCH in done.stdout
    assert tags["latest"] == "1.0.0"


@pytest.mark.parametrize("dry_run", ["true", ""])
def test_a_dry_run_only_looks(tmp_path, dry_run):
    done, calls, tags = restore(tmp_path, "v1.0.0", dry_run=dry_run)

    assert done.returncode == 0, done.stdout + done.stderr
    assert "DRY RUN: latest is 1.1.0 and would go to 1.0.0" in done.stdout
    assert calls == [] and tags["latest"] == "1.1.0"


def test_the_job_has_npms_own_right_and_no_stored_token():
    job = job_blocks(WORKFLOW)["restore-latest"]

    assert "    environment: npm-publish\n" in job, "npm binds the right to this environment"
    assert "permissions: { contents: read, id-token: write }" in job
    assert "secrets." not in job and "actions/checkout" not in job
    assert "npm install -g npm@11.21.0" in job, "a dist-tag without a stored token needs this npm"
    assert "npm install -g npm@11.5.1" in job_blocks(WORKFLOW)["publish"], "publish keeps its own"
    env = step_env(restore_step())
    assert env["TAG"] == "${{ inputs.tag }}" and env["DRY_RUN"] == "${{ inputs.dry_run }}"
    assert env["SCRATCH"] == "restore-${{ github.run_id }}-${{ github.run_attempt }}"


# A person chooses it; a run that publishes or claims a name never does it as well.
def test_it_runs_by_hand_alone_and_never_beside_a_publication():
    conditions = {name: workflow_job_if(body) for name, body in job_blocks(WORKFLOW).items()}

    assert conditions["restore-latest"] == "${{ github.ref == 'refs/heads/main' && inputs.restore_latest }}"
    for other in ("publish", "claim-npm"):
        assert conditions[other].endswith("&& !inputs.restore_latest }}"), other
    declared = WORKFLOW.split("      restore_latest:\n", 1)[1].split("\n      claim_version:", 1)[0]
    assert "type: boolean" in declared and "default: false" in declared


def workflow_job_if(body):
    lines = [line.strip() for line in body.splitlines() if line.startswith("    if:")]
    return lines[0].removeprefix("if: ") if lines else None
