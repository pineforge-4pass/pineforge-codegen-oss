"""Exercise the collection artifact and the fifteen-part CI check together."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest


ROOT = Path(__file__).resolve().parents[1]
VALUES = ["é[0]::x", *range(1, 14)]
FIRST = ("tests.test_sample", "test_first")
CASES = [FIRST] + [("tests.test_sample.TestGroup", f"test_value[{v}]") for v in VALUES]
LAST = CASES[-1]


def collect(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    shutil.copyfile(ROOT / "tests/conftest.py", tests / "conftest.py")
    (tmp_path / "pytest.ini").write_text(
        "[pytest]\ndisable_test_id_escaping_and_forfeit_all_rights_to_community_support = true\n",
        encoding="utf-8",
    )
    (tests / "test_sample.py").write_text(
        "import pytest\n\n"
        "def test_first(): pass\n\n"
        "class TestGroup:\n"
        f"    @pytest.mark.parametrize('value', {VALUES!r})\n"
        "    def test_value(self, value): pass\n",
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("PYTEST_") and k != "PF_TEST_SHARD"}
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q"],
        cwd=tmp_path, env={**env, "PF_RECORD_COLLECTION": "1"},
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("last_part, expected", [
    pytest.param([FIRST], 1, id="missing-and-repeated"),
    pytest.param([LAST], 0, id="exact"),
    pytest.param([LAST, FIRST], 1, id="repeated-only"),
])
def test_count(tmp_path, last_part, expected):
    collect(tmp_path)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copyfile(ROOT / "scripts/ci_pytest.py", scripts / "ci_pytest.py")
    reports = tmp_path / "reports"
    for version in ("3.11", "3.12", "3.13", "3.14"):
        collection = reports / f"pytest-{version}-collection-1"
        collection.mkdir(parents=True)
        shutil.copyfile(tmp_path / "collected.txt", collection / "collected.txt")
        # Vary only the first version so later good versions cannot hide a failure.
        for part, case in enumerate(CASES, 1):
            rows = last_part if version == "3.11" and part == 15 else [case]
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
    if expected:
        assert "::error::Python 3.11 NOT COMPARED:" in result.stdout
        assert f"before=15, parts={14 + len(last_part)}" in result.stdout
