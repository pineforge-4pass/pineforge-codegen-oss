"""Exercise the CI collection comparison for counting tests and refreshing durations."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import xml.etree.ElementTree as ET

import pytest


ROOT = Path(__file__).resolve().parents[1]
VERSIONS = ("3.11", "3.12", "3.13", "3.14")
CASES = [("tests.test_sample", "test_first")] + [
    ("tests.test_sample.TestGroup", f"test_value[{i}]") for i in range(1, 10)
]
IDS = "".join(
    ["tests/test_sample.py::test_first\n"]
    + [f"tests/test_sample.py::TestGroup::test_value[{i}]\n" for i in range(1, 10)]
)
FIRST = CASES[0]
LAST = CASES[-1]
OTHER = ("tests.test_other", "test_other")


# No tests/ tree is written: every id-list case resolves the JUnit rows against the
# collected ids alone, as the CI check must when its checkout lacks the head's modules.
@pytest.mark.parametrize("collected, last_part, expected, words", [
    pytest.param("10\n", [LAST], 0, ["Python 3.11: 10 = 10"], id="count-equal"),
    pytest.param("10\n", [LAST, FIRST], 1, ["collection and part totals differ", "before=10, parts=11"],
                 id="count-differ"),
    pytest.param(IDS, [LAST], 0, ["Python 3.11: 10 = 10"], id="ids-exact"),
    pytest.param(IDS, [FIRST], 1, ["missing=1", "repeated=1", "before=10, parts=10"],
                 id="ids-missing-and-repeated"),
    pytest.param(IDS, [OTHER], 1, ["missing=1", "extra=1", "before=10, parts=10"], id="ids-unknown-row"),
])
def test_reader(tmp_path, collected, last_part, expected, words):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copyfile(ROOT / "scripts/ci_pytest.py", scripts / "ci_pytest.py")
    reports = tmp_path / "reports"
    for version in VERSIONS:
        collection = reports / f"pytest-{version}-collection-1"
        collection.mkdir(parents=True)
        (collection / "collected.txt").write_text(collected, encoding="utf-8")
        # Vary only the first version so later good versions cannot hide a failure.
        for part, case in enumerate(CASES, 1):
            rows = last_part if version == "3.11" and part == 10 else [case]
            suite = ET.Element("testsuite", tests=str(len(rows)))
            for classname, name in rows:
                ET.SubElement(suite, "testcase", classname=classname, name=name)
            directory = reports / f"pytest-{version}-shard-{part}-1"
            directory.mkdir()
            ET.ElementTree(suite).write(directory / "pytest-results.xml", encoding="utf-8")

    result = subprocess.run(
        ["python3", "-I", "scripts/ci_pytest.py", "count"],
        cwd=tmp_path, env={**os.environ, "GITHUB_RUN_ATTEMPT": "1"},
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    for word in words:
        assert word in result.stdout, result.stdout
    if expected:
        assert "::error::Python 3.11 NOT COMPARED:" in result.stdout
        assert "::error::Python 3.12" not in result.stdout


FIFTEEN = [("tests.test_sample", "test_first")] + [
    ("tests.test_sample.TestGroup", f"test_value[{i}]") for i in range(1, 15)
]


# The workflows may run ten, fifteen or forty parts: the check reads the whole set the run
# uploaded, and refuses a set that is not 1 to N for an admitted N.
@pytest.mark.parametrize("dropped, expected, words", [
    pytest.param(None, 0, ["Python 3.11: 15 = 15 over 15 parts"], id="fifteen-exact"),
    pytest.param(7, 1, ["pytest parts for Python 3.11: found [1, 2, 3, 4, 5, 6, 8,",
                        "before=15, parts=unavailable"], id="fifteen-one-missing"),
    pytest.param(15, 1, ["pytest parts for Python 3.11: found [1, 2,",
                         "before=15, parts=unavailable"], id="fourteen-parts"),
])
def test_reader_part_count(tmp_path, dropped, expected, words):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copyfile(ROOT / "scripts/ci_pytest.py", scripts / "ci_pytest.py")
    reports = tmp_path / "reports"
    for version in VERSIONS:
        collection = reports / f"pytest-{version}-collection-1"
        collection.mkdir(parents=True)
        (collection / "collected.txt").write_text(f"{len(FIFTEEN)}\n", encoding="utf-8")
        for part, (classname, name) in enumerate(FIFTEEN, 1):
            if version == "3.11" and part == dropped:
                continue
            suite = ET.Element("testsuite", tests="1")
            ET.SubElement(suite, "testcase", classname=classname, name=name)
            directory = reports / f"pytest-{version}-shard-{part}-1"
            directory.mkdir()
            ET.ElementTree(suite).write(directory / "pytest-results.xml", encoding="utf-8")

    result = subprocess.run(
        ["python3", "-I", "scripts/ci_pytest.py", "count"],
        cwd=tmp_path, env={**os.environ, "GITHUB_RUN_ATTEMPT": "1"},
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    for word in words:
        assert word in result.stdout, result.stdout
    if expected:
        assert "::error::Python 3.11 NOT COMPARED:" in result.stdout
        assert "::error::Python 3.12" not in result.stdout


# On main, Python 3.12 runs forty parts beside the fifteen of the other versions.
@pytest.mark.parametrize("dropped, expected, words", [
    pytest.param(None, 0, ["Python 3.11: 15 = 15 over 15 parts", "Python 3.12: 40 = 40 over 40 parts"],
                 id="forty-exact"),
    pytest.param(23, 1, ["pytest parts for Python 3.12: found [1, 2,", "before=40, parts=unavailable"],
                 id="forty-one-missing"),
])
def test_reader_takes_a_finer_cut_of_one_version(tmp_path, dropped, expected, words):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copyfile(ROOT / "scripts/ci_pytest.py", scripts / "ci_pytest.py")
    reports = tmp_path / "reports"
    for version in VERSIONS:
        count = 40 if version == "3.12" else 15
        collection = reports / f"pytest-{version}-collection-1"
        collection.mkdir(parents=True)
        (collection / "collected.txt").write_text(f"{count}\n", encoding="utf-8")
        for part in range(1, count + 1):
            if version == "3.12" and part == dropped:
                continue
            suite = ET.Element("testsuite", tests="1")
            ET.SubElement(suite, "testcase", classname="tests.test_sample", name=f"test_value[{part}]")
            directory = reports / f"pytest-{version}-shard-{part}-1"
            directory.mkdir()
            ET.ElementTree(suite).write(directory / "pytest-results.xml", encoding="utf-8")

    result = subprocess.run(
        ["python3", "-I", "scripts/ci_pytest.py", "count"],
        cwd=tmp_path, env={**os.environ, "GITHUB_RUN_ATTEMPT": "1"},
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    for word in words:
        assert word in result.stdout, result.stdout


@pytest.mark.parametrize("collected, uploaded, expected", [
    pytest.param(15, 10, 1, id="parts-11-15-missing"),
    pytest.param(16, 15, 1, id="one-report-missing"),
    pytest.param(15, 15, 0, id="complete"),
])
def test_refresh_requires_complete_collection(tmp_path, collected, uploaded, expected):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copyfile(ROOT / "scripts/ci_pytest.py", scripts / "ci_pytest.py")
    tests = tmp_path / "tests"
    tests.mkdir()
    names = [f"test_case_{i}" for i in range(1, collected + 1)]
    (tests / "test_sample.py").write_text(
        "".join(f"def {name}(): pass\n" for name in names), encoding="utf-8",
    )
    reports = tmp_path / "reports"
    collection = reports / "pytest-3.12-collection-1"
    collection.mkdir(parents=True)
    ids = [f"tests/test_sample.py::{name}" for name in names]
    (collection / "collected.txt").write_text("\n".join(ids) + "\n", encoding="utf-8")
    for part, name in enumerate(names[:uploaded], 1):
        suite = ET.Element("testsuite", tests="1")
        ET.SubElement(suite, "testcase", classname="tests.test_sample", name=name, time=str(part))
        directory = reports / f"pytest-3.12-shard-{part}-1"
        directory.mkdir()
        ET.ElementTree(suite).write(directory / "pytest-results.xml", encoding="utf-8")

    result = subprocess.run(
        ["python3", "-I", "scripts/ci_pytest.py", "refresh"],
        cwd=tmp_path, env={**os.environ, "GITHUB_RUN_ATTEMPT": "1"},
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    durations = tmp_path / ".test_durations"
    if expected:
        assert "NOT COMPARED:" in result.stderr
        assert f"missing={collected - uploaded} " in result.stderr
        for missing in ids[uploaded:]:
            assert missing in result.stderr
        assert f"before={collected}, parts={uploaded}" in result.stderr
        assert not durations.exists()
    else:
        assert json.loads(durations.read_text(encoding="utf-8")) == {
            key: float(part) for part, key in enumerate(ids, 1)
        }
