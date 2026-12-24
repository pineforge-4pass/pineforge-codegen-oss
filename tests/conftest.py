"""Optional split of the test suite into parts, so that CI can run one part per job.

PF_TEST_SHARD unset or empty: nothing happens and the whole suite is collected.

PF_TEST_SHARD=I/N, where I and N are two decimal numbers without sign, spaces or
leading zeros and 1 <= I <= N <= 64: only the tests of part I are kept, in their
original order, and the others are deselected. Recorded tests are assigned
longest first to the lightest part. An unrecorded id uses its UTF-8 SHA-256
as a big-endian integer modulo N, plus 1. The separate native run has no
native timing history; it balances module fixtures by their test counts.

Any other value is a pytest usage error, raised before collection.

The variable is consumed when pytest starts: it is read once and then removed from
the environment of the process, so no child process that a test starts (a nested
pytest run, for example) can see it, and such a run collects the whole suite. Under
pytest-xdist the controller passes the value on to each worker through the worker
input that xdist provides, and a worker never reads the environment variable.
"""
from collections import Counter
from decimal import Decimal
import hashlib
import heapq
import json
import os
from pathlib import Path
import re

import pytest

SHARD_VARIABLE = "PF_TEST_SHARD"
MAX_PARTS = 64
_SHARD = re.compile(r"([1-9][0-9]?)/([1-9][0-9]?)")
# The value of this run, (I, N) or None, kept on the pytest config.
SHARD_STASH = pytest.StashKey()
# Where an xdist controller puts the value for its workers: the text I/N, or the
# empty text when there is no value.
WORKER_INPUT_KEY = "pf_test_shard"
REFERENCE_ENGINE_COUNT = pytest.StashKey()
REFERENCE_ENGINE_COUNT_KEY = "pf_reference_engine_count"

# The engine's scripts/run_strategy.py can hand a run to the engine's own program and
# says so in the run's log. These tests are about the C++ that the converter writes, so
# each run stays in the script's own process unless the variable asks for the program.
os.environ.setdefault("PINEFORGE_STRATEGY_RUNNER", "ctypes")


def parse_shard(value):
    """Return (I, N) for the value I/N, None for an unset or empty value, else refuse."""
    if not value:
        return None
    match = _SHARD.fullmatch(value)
    if match is not None:
        index, parts = int(match[1]), int(match[2])
        if 1 <= index <= parts <= MAX_PARTS:
            return index, parts
    raise pytest.UsageError(
        f"{SHARD_VARIABLE} must be I/N, two decimal numbers without sign, spaces or "
        f"leading zeros, with 1 <= I <= N <= {MAX_PARTS}; got {value!r}"
    )


def part_of(nodeid, parts):
    """The part, from 1 to parts, that holds the test with this node id."""
    digest = hashlib.sha256(nodeid.encode("utf-8")).digest()
    return int.from_bytes(digest, "big") % parts + 1


def balanced_parts(weights, parts):
    """Greedy assignment with stable ties, including tests timed at zero."""
    loads = [(0, 0, part) for part in range(1, parts + 1)]
    assigned = {}
    for key in sorted(weights, key=lambda key: (-weights[key], key)):
        load, count, part = loads[0]
        assigned[key] = part
        heapq.heapreplace(loads, (load + weights[key], count + 1, part))
    return assigned


def suite_parts(items, parts, root):
    if os.environ.get("PINEFORGE_REFERENCE_ENGINE") and os.environ.get("PINEFORGE_REQUIRE_NATIVE"):
        # The ordinary matrix excludes reference cases and skips other native
        # work. Its timings cannot estimate the native module fixture builds.
        modules = {item.nodeid: item.nodeid.partition("::")[0] for item in items}
        assigned = balanced_parts(Counter(modules.values()), parts)
        return {nodeid: assigned[module] for nodeid, module in modules.items()}

    path = root / ".test_durations"
    if not path.is_file():
        return {}
    # Preserve JUnit's decimal precision so equal totals tie even after many additions.
    durations = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    if not isinstance(durations, dict) or any(
        type(value) not in (int, Decimal) or value < 0
        for value in durations.values()
    ):
        raise pytest.UsageError(".test_durations must map node ids to nonnegative seconds")
    weights = {item.nodeid: durations[item.nodeid] for item in items if item.nodeid in durations}
    return balanced_parts(weights, parts)


def pytest_configure(config):
    if hasattr(config, "workerinput"):
        # An xdist worker takes the value from its controller, never from the
        # environment.
        value = config.workerinput[WORKER_INPUT_KEY]
    else:
        # Read the variable once and remove it, so that no child process of this
        # run, an xdist worker included, inherits it. A malformed value is refused
        # here, before collection.
        value = os.environ.pop(SHARD_VARIABLE, None)
    config.stash[SHARD_STASH] = parse_shard(value)


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node):
    """Hook of pytest-xdist, optional so that this file loads without xdist.

    Hands a worker the value that its controller took from the environment.
    """
    shard = node.config.stash[SHARD_STASH]
    node.workerinput[WORKER_INPUT_KEY] = "" if shard is None else "%d/%d" % shard


def pytest_collection_modifyitems(config, items):
    if (
        "GITHUB_ACTIONS" in os.environ
        and not os.environ.get("PINEFORGE_REFERENCE_ENGINE")
    ):
        kept, reference_items = [], []
        for item in items:
            marker = item.get_closest_marker("needs_reference_engine")
            (reference_items if marker is not None else kept).append(item)
        if reference_items:
            config.hook.pytest_deselected(items=reference_items)
            items[:] = kept
        count = len(reference_items)
        if hasattr(config, "workeroutput"):
            config.workeroutput[REFERENCE_ENGINE_COUNT_KEY] = count
        else:
            config.stash[REFERENCE_ENGINE_COUNT] = count

    shard = config.stash[SHARD_STASH]
    if shard is None:
        return
    index, parts = shard
    assigned = suite_parts(items, parts, config.rootpath)
    kept, dropped = [], []
    for item in items:
        part = assigned.get(item.nodeid) or part_of(item.nodeid, parts)
        (kept if part == index else dropped).append(item)
    if dropped:
        config.hook.pytest_deselected(items=dropped)
    items[:] = kept


def pytest_collection_finish(session):
    if session.config.option.collectonly and os.environ.get("PF_RECORD_COLLECTION") == "1":
        # Record the final selected items, after the same CI-only deselections.
        with Path("collected.txt").open("w", encoding="utf-8") as output:
            output.writelines(f"{item.nodeid}\n" for item in session.items)


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node):
    count = getattr(node, "workeroutput", {}).get(REFERENCE_ENGINE_COUNT_KEY)
    if count is not None:
        # Each worker gets the full collection before splitting. Keep one count.
        node.config.stash.setdefault(REFERENCE_ENGINE_COUNT, count)


def pytest_terminal_summary(terminalreporter, config):
    count = config.stash.get(REFERENCE_ENGINE_COUNT, None)
    if count is not None:
        terminalreporter.write_line(
            f"{count} tests need the reference engine; they run in the private gate"
        )
