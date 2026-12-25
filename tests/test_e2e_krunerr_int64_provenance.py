"""A Pine ``int`` holding an epoch keeps all 64 bits wherever it is copied.

A ``switch`` can select a ``timestamp()`` for comparison with ``time``.
If ``sel`` holds only 32 bits, ``time == sel`` misses the selected bar.
The full millisecond value must survive each assignment, function argument
and return, even when the original timestamp is several copies away.

``fixtures/krunerr_tv/int64_provenance.pine`` records the switch, ternary,
alias, copy, parameter and returned ``t + 1`` in TradingView's entry signals.
``fixtures/krunerr_tv/env_facts.pine`` records the spelling of chart flags:
``str.tostring(chart.is_standard)`` gives "true" on a standard chart.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pineforge_codegen import transpile
from tests._e2e import Build, closed_trades, derive_chart_feed, execute_all, ok, skip_unless_e2e_env
from tests._private_fixtures import fixture_path
from tests._tape_trades import assert_same_trades, tape_trades
from tests.test_e2e_made_chart import ENTRY_NAMES


FIXTURES = Path(__file__).parent / "fixtures" / "krunerr_tv"
# TradingView's range: 2025-04-01 00:00 UTC for two days (bar_index 3 is
# 00:45 UTC, the bar both probes place their entries on).
RANGE_MS = (1743465600000, 1743638400000)


def _recording(name: str) -> list[dict]:
    return tape_trades(fixture_path(FIXTURES / f"{name}_tv_trades.csv"))


def _entry_names(trades: list[dict]) -> list[str]:
    return sorted(trade["entry_id"] for trade in trades)


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    engine = skip_unless_e2e_env()
    _recording("int64_provenance")  # each run is compared with one
    base = tmp_path_factory.mktemp("krunerr_int64")
    full_feed = derive_chart_feed(engine, base / "full_chart.csv")
    feed = base / "chart.csv"
    with full_feed.open() as inp, feed.open("w") as out:
        out.write(next(inp))
        for line in inp:
            if RANGE_MS[0] <= int(line.split(",", 1)[0]) < RANGE_MS[1]:
                out.write(line)
    outcomes = execute_all(engine, feed, base, {
        "int64": Build((FIXTURES / "int64_provenance.pine").read_text()),
        "cast": Build((FIXTURES / "int64_cast.pine").read_text()),
        "env": Build((FIXTURES / "env_facts.pine").read_text()),
    })
    return engine, feed, base, outcomes


def test_epoch_ints_read_like_the_tape(runs):
    engine, feed, base, outcomes = runs
    ok(outcomes, "int64")
    recording = _recording("int64_provenance")
    tape = _entry_names(recording)
    # What the rule gives (tests/test_e2e_made_chart.py), on the same bars.
    assert tape == sorted(ENTRY_NAMES["krunerr_tv/int64_provenance"])
    trades = closed_trades(engine, base / "int64", feed)
    assert _entry_names(trades) == tape
    assert_same_trades(recording, trades)
    print("int64 provenance:", len(tape), "entry ids equal TradingView's Signals")


def test_int_cast_of_an_epoch_keeps_it(runs):
    # int(time), int(time_close), int(timestamp(...)) and int(t) over an int
    # parameter fed time: Pine int holds the epoch, where the cast used to be
    # a 32-bit (int) narrowing.
    engine, feed, base, outcomes = runs
    ok(outcomes, "cast")
    recording = _recording("int64_cast")
    tape = _entry_names(recording)
    assert tape == sorted(ENTRY_NAMES["krunerr_tv/int64_cast"])
    trades = closed_trades(engine, base / "cast", feed)
    assert _entry_names(trades) == tape
    assert_same_trades(recording, trades)


def test_chart_type_reads_spell_true(runs):
    engine, feed, base, outcomes = runs
    ok(outcomes, "env")
    # Only the chart-type entry is independent of the symbol settings.
    # The fixture uses a fixed size of 0.01 so all three orders can fill
    # with the engine defaults (fixtures/krunerr_tv/README.md).
    recording = _recording("env_facts")
    tape = [name for name in _entry_names(recording) if name.startswith("tf=")]
    assert tape == ENTRY_NAMES["krunerr_tv/env_facts"]
    trades = closed_trades(engine, base / "env", feed)
    assert [name for name in _entry_names(trades) if name.startswith("tf=")] == tape
    # Times, prices and sizes read no syminfo: all three trades are compared.
    assert_same_trades(recording, trades)


def test_every_wide_slot_is_declared_int64():
    cpp = transpile((FIXTURES / "int64_provenance.pine").read_text())
    # A double holds an epoch as well, and it keeps those that can be missing: the
    # switch without a default and what comes from ``firstT``, na at first (quirk 9 in
    # docs/reference/known-codegen-quirks.md).
    for declaration in (
        "double sel = 0.0;", "int64_t tern = 0;", "double alias = 0.0;",
        "double copyT;", "std::string f_t(double t)", "int64_t f_plus(int64_t t)",
    ):
        assert declaration in cpp, declaration


@pytest.mark.parametrize("source, narrow", [
    # A counter that never meets an epoch keeps its C++ int.
    ("var int cnt = 0\ncnt += 1\nplot(cnt)", "int cnt;"),
    # So does a declared int parameter no call feeds an epoch.
    ("f(int k) => k * 2\nplot(f(bar_index))", "int f(int k)"),
])
def test_narrow_ints_stay_int(source, narrow):
    cpp = transpile('//@version=6\nstrategy("krunerr narrow ints")\n' + source)
    assert narrow in cpp
