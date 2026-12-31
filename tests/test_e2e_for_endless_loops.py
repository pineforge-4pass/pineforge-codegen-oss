"""A loop that never ends is left out where nobody reads it and stops the run where something does.

TradingView does the same. What it traded and said is kept privately, and one row here compares it.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
import json

import pytest

from pineforge_codegen import transpile
from tests import _compile as compile_env
from tests._e2e import Build, chart_feed_head, execute_all, ok, skip_unless_e2e_env
from tests._endless_for_cases import (
    FIXTURES, LIVE_REACHABILITY_CONTROLS, MOVING_END_RUNS, MOVING_END_STOPS, OMITTED_RUNS, RUNS,
    STOPS, source,
)
from tests._for_counter_quantities import entry_bars
from tests._order_comments import order_comments
from tests._private_fixtures import private_fixture


STOP_DRIVER = r'''
#include <cassert>
#include <iostream>
int main() {
    Bar bar{10.0, 10.0, 10.0, 10.0, 1.0, 60000};
    GeneratedStrategy strategy;
    strategy.run(&bar, 1, "1", "1");
    assert(strategy.last_error() == "@EXPECTED@");
    assert(strategy.trade_count() == 0);
    std::cout << "stopped before trades";
}
'''
# The words of a stop name the limit. These loops are stopped at once, so nobody waits for it.
LIMIT_MS = 1500


def _stop_words(limit_ms: int) -> str:
    return f"Error on bar 0: Loop takes too long to execute (> {limit_ms} ms)"


@pytest.mark.parametrize("name", STOPS)
def test_used_endless_loop_stops_at_bar_zero_without_trades(name):
    compile_env.skip_if_no_engine_lib()
    pine = (FIXTURES / f"{name}.pine").read_text(encoding="utf-8")
    cpp = transpile(pine, loop_timeout_ms=LIMIT_MS)
    # Fail before executing an unchanged translator's endless loop.
    assert "Loop takes too long to execute" in cpp
    assert compile_env.run_emitted_tu(
        cpp, STOP_DRIVER.replace("@EXPECTED@", _stop_words(LIMIT_MS)), opt="-O2", label=name,
    ) == "stopped before trades"


@pytest.mark.parametrize("name", LIVE_REACHABILITY_CONTROLS)
def test_transitive_order_dependencies_stop_at_bar_zero_without_trades(name):
    compile_env.skip_if_no_engine_lib()
    cpp = transpile(LIVE_REACHABILITY_CONTROLS[name], loop_timeout_ms=LIMIT_MS)
    assert "Loop takes too long to execute" in cpp
    assert compile_env.run_emitted_tu(
        cpp, STOP_DRIVER.replace("@EXPECTED@", _stop_words(LIMIT_MS)), opt="-O2", label=name,
    ) == "stopped before trades"


@pytest.mark.parametrize("name", MOVING_END_STOPS)
def test_a_read_loop_that_moves_its_end_stops_at_bar_zero(name):
    pine = (FIXTURES / f"{name}.pine").read_text(encoding="utf-8")
    expected = ("Error on bar 0: Pine line 5: loop time limit exceeded (5 ms); "
                "loop_timeout_ms sets it")
    assert compile_env.run_emitted_tu(
        transpile(pine, loop_timeout_ms=5), STOP_DRIVER.replace("@EXPECTED@", expected),
        opt="-O2", label=name,
    ) == "stopped before trades"


# These scripts order on each bar of one day from noon on, and buy on the even ones.
MINUTES = 15
BARS_AHEAD = 8
DAY = range(BARS_AHEAD, BARS_AHEAD + 24 * 60 // MINUTES)
NOON_MS = int(datetime(2025, 10, 15, 12, tzinfo=timezone.utc).timestamp()) * 1000


@pytest.mark.parametrize("name", MOVING_END_RUNS)
def test_an_unread_loop_that_moves_its_end_gives_the_recorded_orders(name):
    played = order_comments(
        f"../{FIXTURES.name}/{name}", bars=DAY.stop + 2,
        start_ms=NOON_MS - BARS_AHEAD * MINUTES * 60000, minutes=MINUTES,
    )
    # The orders open and close by turns.
    assert played == [f"b={bar} the loop is written, its result is not read" for bar in DAY]


FEED_BARS = 1442


@pytest.fixture(scope="module")
def clean_runs(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("dead_for")
    feed = chart_feed_head(engine, base, FEED_BARS)
    builds = {}
    for name in RUNS:
        pine = (FIXTURES / f"{name}.pine").read_text(encoding="utf-8")
        cpp = transpile(pine)
        assert "Loop takes too long" not in cpp
        if name in OMITTED_RUNS:
            # Fail promptly before running an unmodified endless chart loop.
            assert "_for_start_" not in cpp
        builds[name] = Build(pine)
    return execute_all(engine, feed, base, builds)


@pytest.mark.parametrize("name", RUNS)
def test_dead_chart_or_uncalled_function_loop_runs_the_measured_schedule(clean_runs, name):
    # Includes a function call in a branch that is never taken.
    outcome = ok(clean_runs, name)
    rows = csv.DictReader(outcome.trades["default"].decode("utf-8-sig").splitlines())
    quantities = [float(row["Qty"]) for row in rows if row["Type"].startswith("Entry")]
    # Each script buys one contract at a time.
    assert quantities == [1.0] * len(entry_bars(FEED_BARS))


ENDS_BY_THE_COUNTER = ("i", "i + 1", "i - 1")
BREAK_AT = 100000


@pytest.fixture(scope="module")
def break_runs(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("for_with_break")
    # The first entry is closed again on bar 13.
    feed = chart_feed_head(engine, base, 14)
    builds = {}
    for end in ENDS_BY_THE_COUNTER:
        pine = source(
            "float acc = 0.0\n"
            f"for i = 0 to {end}\n"
            "    acc += 1.0\n"
            f'    if acc >= {BREAK_AT}.0\n'
            "        break\n",
            'if bar_index > 6 and bar_index % 7 == 3\n'
            '    strategy.entry("L", strategy.long, qty=1.0 + acc / 1000000.0)\n'
            'if bar_index > 6 and bar_index % 7 == 5\n'
            '    strategy.close("L")\n',
        )
        cpp = transpile(pine)
        assert "Loop takes too long" not in cpp
        assert "_for_start_" in cpp
        builds[end] = Build(pine)
    return execute_all(engine, feed, base, builds)


@pytest.mark.parametrize("end", ENDS_BY_THE_COUNTER)
def test_reachable_break_keeps_the_measured_iteration_count(break_runs, end):
    outcome = ok(break_runs, end)
    rows = csv.DictReader(outcome.trades["default"].decode("utf-8-sig").splitlines())
    entries = [row for row in rows if row["Type"].startswith("Entry")]
    assert len(entries) == 1
    assert float(entries[0]["Qty"]) == 1.0 + BREAK_AT / 1000000.0


def test_tradingview_runs_and_stops_the_same_scripts():
    theirs = json.loads(private_fixture("endless_for/tradingview.json").read_text(encoding="utf-8"))
    moving = theirs["moving_end"]
    groups = (theirs["runs"], theirs["stops"], moving["runs"], moving["stops"])
    assert tuple(map(tuple, groups)) == (RUNS, STOPS, MOVING_END_RUNS, MOVING_END_STOPS)
    for group in groups:
        for name, row in group.items():
            script = (FIXTURES / f"{name}.pine").read_bytes()
            assert hashlib.sha256(script).hexdigest() == row["source_sha256"], name
    assert {(row["entries"], row["quantity"]) for row in theirs["runs"].values()} == {
        (len(entry_bars(FEED_BARS)), 1)}
    # Every second order of the day opens.
    assert {row["entries"] for row in moving["runs"].values()} == {len(DAY[::2])}
    stop = theirs["stop"]
    assert stop["message"].format(**stop) == _stop_words(stop["maxTimeMs"])
    assert moving["stop"]["bar_index"] == 0
    assert theirs["break_control"] == {
        "end_bounds": list(ENDS_BY_THE_COUNTER), "break_at": BREAK_AT,
        "entry_quantity": 1.0 + BREAK_AT / 1000000.0}
