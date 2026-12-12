"""Compare pytest counts, refresh timing data, or join the native reports."""
import json
import math
import os
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET


REPORTS = Path("reports")
VERSIONS = ("3.11", "3.12", "3.13", "3.14")
# The part counts a workflow may run, as tests/test_gke_pr_admission.py admits them.
PARTS = (10, 15)


def inputs(names, filename):
    attempt = os.environ["GITHUB_RUN_ATTEMPT"]
    if not attempt.isdecimal():
        raise ValueError("invalid run attempt")
    paths = [REPORTS / f"{name}-{attempt}" / filename for name in names]
    print("Files to read:", *(str(path) for path in paths), flush=True)
    for path in paths:
        if any(parent.is_symlink() for parent in (*path.parents, path)):
            raise ValueError(f"unexpected link: {path}")
    return paths


def suites(path):
    root = ET.parse(path).getroot()
    rows = list(root.iter("testsuite"))
    if not rows:
        raise ValueError(f"{path}: no test suites")
    for row in rows:
        total = int(row.attrib["tests"])
        cases = len(row.findall("testcase"))
        if total <= 0 or total != cases:
            raise ValueError(f"{path}: reported tests={total}, testcase elements={cases}")
    return rows


def parts(version):
    # Take every part the run uploaded; they must be exactly 1 to N for an admitted N.
    attempt = os.environ["GITHUB_RUN_ATTEMPT"]
    shape = re.compile(rf"pytest-{re.escape(version)}-shard-([1-9][0-9]*)-{re.escape(attempt)}")
    found = sorted(int(match[1]) for match in map(shape.fullmatch, os.listdir(REPORTS)) if match)
    if len(found) not in PARTS or found != list(range(1, len(found) + 1)):
        raise ValueError(f"pytest parts for Python {version}: found {found}, "
                         f"expected 1 to N for N in {PARTS}")
    return inputs((f"pytest-{version}-shard-{i}" for i in found), "pytest-results.xml")


def _inventory(ids):
    seen = set()
    repeated = set()
    total = 0
    for key in ids:
        total += 1
        if key in seen:
            repeated.add(key)
        seen.add(key)
    return total, seen, repeated


def junit_id(case, collected):
    # Pytest joins the module path and any class scopes with dots in JUnit. Take the split
    # whose node id the collection holds. The collection is the tested head's own; the
    # checkout may be main (pull_request_target), which lacks the head's new test modules.
    fields = case.attrib["classname"].split(".")
    name = case.attrib["name"]
    for end in range(2, len(fields) + 1):
        key = "::".join((Path(*fields[:end]).with_suffix(".py").as_posix(), *fields[end:], name))
        if key in collected:
            return key
    return "::".join((case.attrib["classname"], name))


def _compare_collection(version):
    """Return the collection size, part count and parsed cases only on a match."""
    before = after = "unavailable"
    problems = []
    collected = None
    try:
        baseline, = inputs([f"pytest-{version}-collection"], "collected.txt")
        with baseline.open(encoding="utf-8") as source:
            lines = [line.removesuffix("\n") for line in source]
        if len(lines) == 1 and lines[0].isdecimal():
            # A bare count, as the collection writer records it before the id list.
            before = int(lines[0])
        else:
            before, collected, collection_repeats = _inventory(lines)
    except (OSError, ValueError, KeyError) as error:
        problems.append(str(error))
    try:
        paths = parts(version)
        cases = [case for path in paths for row in suites(path)
                 for case in row.findall("testcase")]
        after = len(cases)
        if collected is not None:
            _, reported, part_repeats = _inventory(junit_id(case, collected) for case in cases)
    except (OSError, ValueError, KeyError, ET.ParseError) as error:
        problems.append(str(error))
    if not problems and collected is None and (before <= 0 or before != after):
        problems.append("collection and part totals differ or are empty")
    if not problems and collected is not None:
        missing = collected - reported
        extra = reported - collected
        repeated = collection_repeats | part_repeats
        if not collected:
            problems.append("empty collection")
        if not collected or missing or extra or repeated:
            problems.extend((
                f"missing={len(missing)} {sorted(missing)[:5]}",
                f"extra={len(extra)} {sorted(extra)[:5]}",
                f"repeated={len(repeated)} {sorted(repeated)[:5]} "
                f"(in collection={len(collection_repeats)}, in parts={len(part_repeats)})",
            ))
    if problems:
        raise ValueError(f"{'; '.join(problems)}; before={before}, parts={after}")
    return before, len(paths), cases


def count():
    failed = False
    for version in VERSIONS:
        try:
            before, part_count, cases = _compare_collection(version)
        except ValueError as error:
            print(f"::error::Python {version} NOT COMPARED: {error}")
            failed = True
        else:
            print(f"Collected tests for Python {version}: {before} = {len(cases)} "
                  f"over {part_count} parts")
    return int(failed)


def nodeid(case):
    # Pytest joins the module path and any class scopes with dots in JUnit.
    # Resolve the module against the checked-out tests, preserving any scopes
    # and the full test name (including parameter ids) after it.
    fields = case.attrib["classname"].split(".")
    if fields[0] != "tests" or not all(field.isidentifier() for field in fields):
        raise ValueError(f"unexpected test class: {fields}")
    for end in range(2, len(fields) + 1):
        module = Path(*fields[:end]).with_suffix(".py")
        if module.is_file():
            return "::".join((module.as_posix(), *fields[end:], case.attrib["name"]))
    raise ValueError(f"missing test module: {fields}")


def refresh():
    _, _, cases = _compare_collection("3.12")
    durations = {}
    for case in cases:
        key = nodeid(case)
        seconds = float(case.attrib["time"])
        if key in durations or not math.isfinite(seconds) or seconds < 0:
            raise ValueError(f"duplicate node or invalid duration: {key}")
        durations[key] = seconds
    Path(".test_durations").write_text(
        json.dumps(durations, sort_keys=True, indent=1) + "\n", encoding="utf-8",
    )
    print(f"Recorded {len(durations)} Python 3.12 durations")


def merge():
    combined = ET.Element("testsuites")
    seen = set()
    for path in inputs(("native-part-1", "native-part-2", "native-part-3"), "junit.xml"):
        for row in suites(path):
            for case in row.findall("testcase"):
                key = nodeid(case)
                if key in seen:
                    raise ValueError(f"duplicate native test: {key}")
                seen.add(key)
            combined.append(row)
    ET.ElementTree(combined).write(REPORTS / "junit.xml", encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    try:
        sys.exit({"count": count, "refresh": refresh, "merge": merge}[sys.argv[1]]())
    except (OSError, ValueError, KeyError, ET.ParseError) as error:
        sys.exit(f"NOT COMPARED: expected complete pytest reports, received {error}")
