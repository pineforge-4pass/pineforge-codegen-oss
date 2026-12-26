"""Exercise the cross-job engine check with synthetic pytest JUnit reports."""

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


def check(tmp_path, *, reason=MISSING, overrides=None, listed=False):
    exceptions = tmp_path / "tests" / "engine_skips.tsv"
    exceptions.parent.mkdir()
    exceptions.write_text(f"{CASE}\tNeeds a newer engine interface.\n" if listed else "",
                          encoding="utf-8")

    def report(job, count, filename):
        # The last part holds the target. Other parameters must not satisfy it.
        skip = (overrides or {}).get(job, reason)
        for part in range(1, count + 1):
            path = tmp_path / "reports" / f"{job}-{part}-1" / filename
            path.parent.mkdir(parents=True)
            suite = ET.Element("testsuite", tests="1")
            name = NAME if part == count else f"test_compile[{part}]"
            case = ET.SubElement(suite, "testcase", classname=CLASS, name=name)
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


@pytest.mark.parametrize("reason", [
    "private fixtures not present: sample",
    "population sources require PINEFORGE_STRING_SETTINGS_SOURCES",
])
def test_private_skips_name_the_exact_case_and_missing_input_once(tmp_path, reason):
    result = check(tmp_path, overrides={"pytest-3.12-shard": reason, "native-part": reason})
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines().count(f"SKIP: {CASE}: {reason}") == 1


def test_exception_expires_when_the_test_runs(tmp_path):
    result = check(tmp_path, reason=None, listed=True)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "stale" in result.stdout and CASE in result.stdout
