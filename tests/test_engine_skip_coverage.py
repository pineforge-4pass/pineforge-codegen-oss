"""Check the installed engine jobs and their coverage using synthetic JUnit reports."""

import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ci_pytest.py"
CLASS = "tests.test_sample.TestGroup"
NAME = "test_compile[left :: right]"
CASE = f"{CLASS}::{NAME}"
MISSING = "PINEFORGE_ENGINE_INCLUDE not set or invalid."


def test_engine_collection_and_shards_use_the_same_native_builds():
    from tests.test_gke_pr_admission import jobs, step_blocks, value_at

    workflow = SCRIPT.parents[1] / ".github/workflows/test.yml"
    bodies = jobs(workflow.read_text(encoding="utf-8"))
    setups = []
    for name in ("pytest", "pytest-collect"):
        body = bodies[name]
        assert "native-checks" in value_at(body, 4, "needs")
        steps = step_blocks(body)
        setup = [step for step in steps if "if: matrix.python-version == '3.12'" in step]
        assert setup and steps.index(setup[-1]) < next(
            i for i, step in enumerate(steps) if "run: python -m pytest " in step
        )
        setups.append(setup)
    assert setups[0] == setups[1]


def check(tmp_path, *, reason=MISSING, overrides=None, listed=False, target=CASE, replacements=None):
    exceptions = tmp_path / "tests" / "engine_skips.tsv"
    exceptions.parent.mkdir()
    exceptions.write_text(f"{target}\tNeeds a newer engine interface.\n" if listed else "",
                          encoding="utf-8")

    def report(job, count, filename):
        # The last part holds the target. Other parameters must not satisfy it.
        skip = (overrides or {}).get(job, reason)
        reported = (replacements or {}).get(job, target)
        for part in range(1, count + 1):
            path = tmp_path / "reports" / f"{job}-{part}-1" / filename
            path.parent.mkdir(parents=True)
            suite = ET.Element("testsuite", tests="1")
            key = reported if part == count else f"{CLASS}::test_compile[{part}]"
            classname, name = key.split("::", 1)
            case = ET.SubElement(suite, "testcase", classname=classname, name=name)
            if part == count and skip is not None:
                ET.SubElement(case, "skipped", message=skip)
            ET.ElementTree(suite).write(path, encoding="utf-8")

    for version in ("3.11", "3.12", "3.13", "3.14"):
        report(f"pytest-{version}-shard", 15, "pytest-results.xml")
    report("native-part", 3, "junit.xml")
    return subprocess.run(
        [sys.executable, "-I", SCRIPT, "engine-skips"], cwd=tmp_path,
        env={**os.environ, "GITHUB_RUN_ATTEMPT": "1"}, capture_output=True, text=True,
    )


def test_names_a_test_skipped_for_engine_inputs_everywhere(tmp_path):
    result = check(tmp_path, overrides={"native-part": "corpus 1m feed missing"})
    assert result.returncode == 1, result.stdout + result.stderr
    assert CASE in result.stdout


@pytest.mark.parametrize("reason", [None, MISSING, "private fixtures not present: sample"])
def test_empty_corpus_row_requires_an_executed_strategy(tmp_path, reason):
    test = "tests.test_parser::test_parse_basic_strategy"
    job = "pytest-3.12-shard"
    result = check(tmp_path, target=f"{test}[no-engine-checkout]",
                   replacements={job: f"{test}[sample]"}, overrides={job: reason})
    assert result.returncode == int(reason is not None), result.stdout + result.stderr
    if reason is not None:
        assert f"{test}[no-engine-checkout]" in result.stdout


@pytest.mark.parametrize("job", ["native-part", "pytest-3.12-shard"])
def test_one_execution_is_enough(tmp_path, job):
    result = check(tmp_path, overrides={job: None})
    assert result.returncode == 0, result.stdout + result.stderr


def test_listed_engine_capability_can_still_be_missing(tmp_path):
    result = check(tmp_path, reason="engine has no coded run-stop interface", listed=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_private_fixture_is_a_separate_prerequisite(tmp_path):
    result = check(tmp_path, overrides={"pytest-3.12-shard": "private fixtures not present: sample"})
    assert result.returncode == 0, result.stdout + result.stderr


def test_exception_expires_when_the_test_runs(tmp_path):
    result = check(tmp_path, reason=None, listed=True)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "stale" in result.stdout and CASE in result.stdout
