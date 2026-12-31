"""Pine v6 negative array indices, replayed against TradingView.

Pine v6 counts a negative index from the end for ``array.get``, ``array.set``,
``array.insert`` and ``array.remove`` (and their method forms): ``-1`` is the
last element, and an insertion at ``-k`` lands before the k-th element from
the end. ``array.slice``, ``array.fill`` and ``array.percentrank`` take no
negative index, and an index outside ``[-size, size)`` stops the script.
TradingView's tape of ``fixtures/krunerr_tv/array_negative_index.pine`` pins the
values (int, string and float arrays; function and method forms), and
``array_negative_index_cases.json`` beside it says how each index outside of that
range stops its script: "In 'array.<fn>()' function. Index <i> is
out of bounds, array size is <n>." TradingView stops with the same words; its own
answers are kept privately, and one row here compares them.

TradingView drops a call whose result is never used (``array.get(a, -4)`` as a
bare statement does not stop its script), where PineForge evaluates it; the
cases all use the result.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests._e2e import Build, closed_trades, derive_chart_feed, execute_all, ok, skip_unless_e2e_env
from tests._private_fixtures import fixture_path, private_fixture
from tests._tape_trades import assert_same_trades, tape_trades
from tests.test_e2e_made_chart import ENTRY_NAMES


FIXTURES = Path(__file__).parent / "fixtures" / "krunerr_tv"
RANGE_MS = (1743465600000, 1743638400000)  # TradingView's 2025-04-01..04-03
CASES = json.loads((FIXTURES / "array_negative_index_cases.json").read_text())


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("krunerr_array_negative_index")
    full_feed = derive_chart_feed(engine, base / "full_chart.csv")
    feed = base / "chart.csv"
    with full_feed.open() as inp, feed.open("w") as out:
        out.write(next(inp))
        for line in inp:
            if RANGE_MS[0] <= int(line.split(",", 1)[0]) < RANGE_MS[1]:
                out.write(line)
    builds = {"values": Build((FIXTURES / "array_negative_index.pine").read_text())}
    for case in CASES:
        builds[case["probe"]] = Build(case["source"])
    return engine, feed, base, execute_all(engine, feed, base, builds)


def test_negative_indices_read_like_the_tape(runs):
    engine, feed, base, outcomes = runs
    ok(outcomes, "values")
    recording = tape_trades(fixture_path(FIXTURES / "array_negative_index_tv_trades.csv"))
    tape = sorted(t["entry_id"] for t in recording)
    # What the rule gives (tests/test_e2e_made_chart.py).
    assert tape == sorted(ENTRY_NAMES["krunerr_tv/array_negative_index"])
    trades = closed_trades(engine, base / "values", feed)
    engine_ids = sorted(t["entry_id"] for t in trades)
    assert engine_ids == tape
    assert_same_trades(recording, trades)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["probe"])
def test_an_index_out_of_the_range_stops_the_script_with_its_words(runs, case):
    engine, feed, base, outcomes = runs
    probe = case["probe"]
    if "stop" in case:
        error = outcomes[probe].error
        assert error is not None, f"{probe} ran"
        assert case["stop"] in error, error
    else:
        ok(outcomes, probe)
        engine_ids = sorted(t["entry_id"] for t in closed_trades(engine, base / probe, feed))
        assert engine_ids == case["entries"]


def test_tradingview_stops_with_the_same_words():
    def answer(record):
        if record["verdict"] == "ran":
            return {"entries": record["entry_signals"]}
        # Its sentence without the "Error on bar" in front.
        return {"stop": record["error"].split(": ", 1)[1].format(**record["ctx"])}

    recorded = private_fixture("krunerr_tv/array_negative_index_verdicts.json").read_text(encoding="utf-8")
    assert CASES == [{"probe": probe["probe"], "source": probe["source"], **answer(probe["tradingview"])}
                     for probe in json.loads(recorded)["probes"]]
