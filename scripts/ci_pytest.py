"""Prepare engine inputs, compare pytest inventories and skips, refresh timings or join reports."""
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET


REPORTS = Path("reports")
VERSIONS = ("3.11", "3.12", "3.13", "3.14")
# The part counts a workflow may run, as tests/test_gke_pr_admission.py admits them.
PARTS = (10, 15, 40)


def require_native_file(path):
    if not path.is_file() or not path.stat().st_size:
        raise ValueError(f"required native input missing or empty: {path}")


def engine_env():
    """Use the same builds for the unsharded collection and every Python 3.12 part."""
    native = Path.cwd() / ".native"
    engine = native / "engine"
    reference = native / "reference-engine"
    for checkout in (engine, reference):
        archive = native / f"{checkout.name}.tar.zst"
        require_native_file(archive)
        # Each archive already includes the checkout directory in its paths.
        subprocess.run(["tar", "--zstd", "-xf", archive], cwd=native, check=True)
        commit = checkout / "build/commit"
        require_native_file(commit)
        actual = commit.read_text(encoding="ascii").strip()
        expected = subprocess.check_output(
            ["git", "-C", checkout, "rev-parse", "--verify", "HEAD^{commit}"], text=True,
        ).strip()
        if actual != expected:
            raise ValueError(f"{checkout.name} archive {actual}, checkout {expected}")
        for name in ("scripts/run_strategy.py", "build/include/pineforge/version.h",
                     "build/lib/libpineforge.a"):
            require_native_file(checkout / name)

    eigen = engine / "build/_deps/eigen-src"
    corpus = engine / "corpus"
    feed = corpus / "data/ohlcv_ETH-USDT-USDT_1m.csv"
    hourly = Path.cwd() / "tests/fixtures/binance_btcusdt_1h_2024_jan_feb.csv"
    for path in (engine / "include/pineforge/engine.hpp",
                 reference / "include/pineforge/source/pine_strategy_host.hpp",
                 eigen / "Eigen/Dense", feed, hourly):
        require_native_file(path)
    size = feed.stat().st_size
    if size < 1_000_000:
        raise ValueError(f"corpus 1m feed looks like an LFS pointer: {feed} "
                         f"(expected at least 1000000 bytes, got {size})")
    strategies = list(corpus.glob("*/*/strategy.pine"))
    if not strategies:
        raise ValueError(f"expected at least one {corpus}/*/*/strategy.pine, found none")
    for strategy in strategies:
        require_native_file(strategy)

    # The ordinary matrix uses duration-based sharding and may lack private fixtures.
    paths = {
        "PINEFORGE_ENGINE_INCLUDE": engine / "include",
        "PINEFORGE_GENERATED_INCLUDE": engine / "build/include",
        "PINEFORGE_ENGINE_LIB": engine / "build/lib/libpineforge.a",
        "PINEFORGE_EIGEN_INCLUDE": eigen,
        "PINEFORGE_ENGINE_CORPUS": corpus,
        "PINEFORGE_REFERENCE_ENGINE": reference,
        "PINEFORGE_BTCUSDT_1H_FEED": hourly,
    }
    with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf-8") as output:
        for name, path in paths.items():
            print(f"{name}={path}", file=output)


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


def native_parts():
    return inputs(("native-part-1", "native-part-2", "native-part-3"), "junit.xml")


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


# Module marks, fixtures and runtime guards can each stop a test first. Match
# the prerequisite they name, including capabilities reported as strict xfails.
ENGINE_INPUT = re.compile(
    r"\b(?:PINEFORGE_(?:ENGINE_\w+|REFERENCE_ENGINE|EIGEN_INCLUDE|GENERATED_INCLUDE|\w+_FEED)"
    r"|engine|libpineforge|Eigen3?|CXX|compiler|clang|paired (?:native|runtime) inputs"
    r"|corpus 1m feed|scripts/run_strategy\.py)\b",
    re.IGNORECASE,
)


def engine_skip_reason(case):
    skip = case.find("skipped")
    if skip is None:
        return None
    message = skip.get("message", "")
    detail = skip.text or ""
    if "private fixtures not present:" in message or "private fixtures not present:" in detail:
        return None
    for reason in (message, detail):
        if ENGINE_INPUT.search(reason):
            return reason
    return None


def engine_skips():
    reports = [path for version in VERSIONS for path in parts(version)]
    reports.extend(native_parts())
    exceptions = Path("tests/engine_skips.tsv")
    print("Files to read:", exceptions, flush=True)
    listed = {}
    for number, line in enumerate(exceptions.read_text(encoding="utf-8").splitlines(), 1):
        key, _, reason = line.partition("\t")
        if not key.strip() or not reason.strip() or key in listed:
            raise ValueError(f"{exceptions}:{number}: expected a unique id and reason, got {line!r}")
        listed[key] = reason

    blocked = {}
    other_skips = {}
    ran = set()
    for path in reports:
        for row in suites(path):
            for case in row.findall("testcase"):
                if not case.get("classname") or not case.get("name"):
                    raise ValueError(f"{path}: expected testcase classname and name, got {case.attrib}")
                key = f"{case.attrib['classname']}::{case.attrib['name']}"
                reason = engine_skip_reason(case)
                if reason is not None:
                    blocked.setdefault(key, set()).add(reason)
                elif (skip := case.find("skipped")) is not None:
                    other_skips.setdefault(key, set()).add(skip.get("message") or skip.text or "unspecified")
                else:
                    ran.add(key)

    # Private fixtures and other prerequisites are separate from engine inputs.
    # Name each skipped parameter without exempting its siblings or a whole module.
    for key in sorted(other_skips.keys() - ran):
        print(f"SKIP: {key}: " + "; ".join(sorted(other_skips[key])))
    missing = blocked.keys() - ran - other_skips.keys()
    for key in sorted(missing):
        if key in listed:
            print(f"SKIP: {key}: {listed[key]}")
        else:
            print(f"::error::Engine input missing in every collecting job: {key}: "
                  + "; ".join(sorted(blocked[key])))
    for key in sorted(listed.keys() - missing):
        print(f"::error::Remove stale engine skip: {key}")
    print(f"Skipped everywhere for engine inputs: {len(missing)}; listed: {len(listed)}; "
          f"unlisted: {len(missing - listed.keys())}")
    return int(missing != listed.keys())


def merge():
    combined = ET.Element("testsuites")
    seen = set()
    for path in native_parts():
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
        commands = {"count": count, "refresh": refresh, "merge": merge,
                    "engine-env": engine_env, "engine-skips": engine_skips}
        sys.exit(commands[sys.argv[1]]())
    except (OSError, ValueError, KeyError, ET.ParseError, subprocess.CalledProcessError) as error:
        if sys.argv[1] == "engine-env":
            print(f"::error::NOT COMPARED: expected complete native inputs, got {error}")
            sys.exit(1)
        sys.exit(f"NOT COMPARED: expected complete pytest reports, received {error}")
