"""A user call with a history mark behind a lazy edge runs whenever its block runs.

``f(...)[k]`` on a user function's call in the lazily evaluated right operand
of ``and``/``or``, or in a ternary's arm, is the call's value ``k`` bars ago:
the call is a variable of the block its statement stands in, and the lazy edge
gates only the read. TradingView's tape
``fixtures/lazy_call_history/tg-lazyhist-btc15`` (BINANCE:BTCUSDT 15, see its
README) reads ``t(bar_index)[1] == bar_index - 1`` on every third bar, where it
reads at all, in functions and at the top level, and
``isNew(s) => inS(s) and not inS(s)[1]`` on the first bar of every session. The
codegen used to push the call's history only where the operand ran
(``_hist_call_*`` in the lazy lambda), so ``[1]`` read the previous time the
operand ran, three bars back, and ``isNew`` was true once in a whole run.

The BTCUSDT feed does not ship here: the tape's own structure is checked, and
the rule is pinned end to end (``tests/_e2e.py``: ``transpile_json``, the built
runtime, ``run_strategy.py`` over the corpus 15m feed, ``@pf-trace`` values)
bar by bar against the spelled-out every-bar reads. The lane's base build
(``LEGACY``) reads the previous execution instead.
"""

from __future__ import annotations

import csv
import datetime as dt
import re
from collections import Counter
from pathlib import Path

import pytest

from pineforge_codegen import transpile
from tests._e2e import (
    Build, derive_chart_feed, execute_all, ok, per_bar_mismatches,
    reference_codegen, same, skip_unless_e2e_env,
)
from tests._private_fixtures import fixture_path
from tests.test_e2e_made_chart import TEXTS


TAPE = Path(__file__).parent / "fixtures" / "lazy_call_history" / "tg-lazyhist-btc15"
QUARTER_HOUR = dt.timedelta(minutes=15)
# Pre-change baseline (PR #150): the call-local history.
LEGACY = "76a5b264b7ffe3e1e97d2aabf218d122ad5d037c"

HEADER = '//@version=6\nstrategy("Lazy call history", overlay=true)\n'
NAMES = ("a", "l", "p1", "p3", "pn", "tn", "tna", "tt")
TRACES = "".join(f"// @pf-trace {name}={name}\n" for name in NAMES)
# The tape's shapes: in functions called on every bar, and at the top level.
SUBJECT = (HEADER
           + "t(int x) => x\n"
           + "inS(string s) => not na(time(timeframe.period, s))\n"
           + "isNew(string s) => inS(s) and not inS(s)[1]\n"
           + "prevIs(int k) => bar_index % 3 == 0 and t(bar_index)[1] == bar_index - k\n"
           + "prevNa() => bar_index % 3 == 0 and na(t(bar_index)[1])\n"
           + "tern() => bar_index % 3 == 0 ? t(bar_index)[1] : -1\n"
           + 'a = isNew("0000-0800") ? 1 : 0\n'
           + 'l = isNew("0800-1600") ? 1 : 0\n'
           + "p1 = prevIs(1) ? 1 : 0\n"
           + "p3 = prevIs(3) ? 1 : 0\n"
           + "pn = prevNa() ? 1 : 0\n"
           + "tn = nz(tern(), -7)\n"
           + "tna = bar_index % 3 == 0 and na(t(bar_index)[1]) ? 1 : 0\n"
           + "tt = nz(bar_index % 3 == 0 ? t(bar_index)[1] : -1, -7)\n"
           + TRACES)
# The every-bar reads, spelled out: the call's previous value is the previous
# bar's (na, traced as -7, only on the first bar), and a session's first bar
# is new.
REFERENCE = (HEADER
             + "inS(string s) => not na(time(timeframe.period, s))\n"
             + 's1 = inS("0000-0800")\n'
             + 's2 = inS("0800-1600")\n'
             + "a = s1 and not s1[1] ? 1 : 0\n"
             + "l = s2 and not s2[1] ? 1 : 0\n"
             + "third = bar_index % 3 == 0\n"
             + "p1 = third and bar_index > 0 ? 1 : 0\n"
             + "p3 = 0\n"
             + "pn = third and bar_index == 0 ? 1 : 0\n"
             + "tn = third ? (bar_index > 0 ? bar_index - 1 : -7) : -1\n"
             + "tna = pn\n"
             + "tt = tn\n"
             + TRACES)


def _moment(row: dict[str, str]) -> dt.datetime:
    return dt.datetime.strptime(row["Date and time"], "%Y-%m-%d %H:%M")


def test_tradingview_tape_reads_the_call_on_every_bar():
    with fixture_path(TAPE / "tv_trades.csv").open(encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    # The chart's first bar places the first entry, and the next one fills it.
    first = min(_moment(row) for row in rows) - QUARTER_HOUR
    readings = {(_moment(row) - first) // QUARTER_HOUR - 1: row["Signal"]
                for row in rows if row["Type"].startswith("Exit") and row["Signal"]}
    # From the second bar on, each bar places a close that says what it read, and
    # that is what the rule gives (tests/test_e2e_made_chart.py).
    rule = TEXTS["lazy_call_history/tg-lazyhist-btc15"]
    assert readings == {bar: rule(bar) for bar in range(1, 288)}


def test_each_marked_call_is_written_once():
    # A marked call in the argument of another one stays in that call's own
    # lines, which run on every bar; one in a statement the lowering drops is
    # not written.
    cpp = transpile(HEADER
                    + "t(int x) => x\n"
                    + "c = bar_index % 3 == 0\n"
                    + "x = c and ta.sma(t(bar_index)[2], 3)[1] > 0 ? 1 : 0\n"
                    + "y = c and t(bar_index)[2] > 0 ? 1 : 0\n"
                    + "plot(c and t(bar_index)[1] > 0 ? 1 : 0)\n"
                    + "plot(x + y)\n")
    before = re.findall(
        r"^ +if \(history_advances_new_bar\(\)\) (_hist_call_\d+)\.push\(", cpp, re.M)
    assert len(before) == len(set(before)) == 2
    in_place = set(re.findall(r"(_hist_call_\d+)\.push\(_hv\)", cpp))
    assert len(in_place) == 1 and in_place.isdisjoint(before)
    assert set(re.findall(r"(_hist_call_\d+)\.push\(", cpp)) == in_place | set(before)


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory):
    engine_root = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("lazy_call_history")
    feed = derive_chart_feed(engine_root, base / "ohlcv_ETH-USDT-USDT_15m.csv")
    builds = {"subject": Build(SUBJECT, trace=True),
              "reference": Build(REFERENCE, trace=True)}
    legacy = reference_codegen(LEGACY)
    if legacy is not None:
        builds["legacy"] = Build(SUBJECT, trace=True, codegen=legacy)
    return execute_all(engine_root, feed, base, builds)


def test_lazy_call_history_reads_every_bar(outcomes):
    subject = ok(outcomes, "subject").traces["default"]
    reference = ok(outcomes, "reference").traces["default"]
    compared, mismatched, first = per_bar_mismatches(
        subject, reference, ("lazy call", "spelled out"))
    assert compared > 0
    assert mismatched == 0, first
    # The feed has a session start on every day: isNew fires again and again.
    assert sum(1 for rec in subject if rec["name"] == "a" and rec["value"] == 1) > 1000


def test_the_pre_lane_build_read_the_previous_execution(outcomes):
    assert "legacy" in outcomes, f"NOT COMPARED: codegen {LEGACY} is unavailable"
    legacy = ok(outcomes, "legacy").traces["default"]
    reference = ok(outcomes, "reference").traces["default"]
    expected = {(rec["name"], rec["timestamp"]): rec["value"] for rec in reference}
    missed = Counter(rec["name"] for rec in legacy
                     if not same(rec["value"], expected[(rec["name"], rec["timestamp"])]))
    # Every read at an offset below the lazy edges read the previous
    # execution; isNew held after the first session of each kind.
    assert set(missed) == set(NAMES) - {"pn", "tna"}
    assert missed["a"] > 1000 and missed["p3"] > 1000
