"""A ``request.security`` timeframe ``switch`` with no default arm.

``tf = switch choice`` with a string arm per choice and no ``=>`` default was
refused ("request.security timeframe switch requires a default arm";
awab-hassan-zone-flow-s-r-strategy, 7 rows), where TradingView runs it. When no
arm matches, the switch yields ``na``, and TradingView's own tape
(``fixtures/popfix_tv/tf_switch_no_arm``: the selector matches no arm) shows
``request.security`` then reads the chart's timeframe: on all 41 trades the
requested close equals the chart close and not the hour's. The registration
time timeframe now falls back to the chart's (``script_tf_``,
``timeframe.period``'s spelling) when no arm matches.

The tape is replayed end to end and each exit comment -- the requested
close, the chart close and the hour close -- equals TradingView's Signal. A
matching arm (an override picking "4H") runs like the same selection spelled
as a ternary: identical traces and trades.

The lower-timeframe tape records one intrabar per chart bar, the chart
bar itself. Both requests register the same fallback for an explicit
``na`` arm and a switch with no matching arm.
"""

from __future__ import annotations

import csv
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from pineforge_codegen import transpile
from tests._compile import compile_cpp
from tests._e2e import (
    Build, assert_same_runs, chart_feed_head, closed_trades, derive_chart_feed,
    execute_all, ok, skip_unless_e2e_env,
)
from tests._private_fixtures import private_fixture


FIXTURES = Path(__file__).parent / "fixtures" / "popfix_tv"
TAPE_TZ = ZoneInfo("Asia/Taipei")  # the exporting account's chart timezone

HEAD = '//@version=6\nstrategy("popfix tf switch", overlay = true)\n'
TAIL = """
reqClose = request.security(syminfo.tickerid, tf, close)
if ta.crossover(ta.ema(reqClose, 5), ta.ema(reqClose, 20))
    strategy.entry("L", strategy.long)
if ta.crossunder(ta.ema(reqClose, 5), ta.ema(reqClose, 20))
    strategy.close("L")
// @pf-trace req=reqClose
"""
SHAPE = HEAD + """
pick = input.string("none", "Pick")
tf = switch pick
    "1H" => "60"
    "4H" => "240"
""" + TAIL
REFERENCE = HEAD + """
pick = input.string("none", "Pick")
tf = pick == "1H" ? "60" : pick == "4H" ? "240" : timeframe.period
""" + TAIL


def _tape(name: str) -> list[dict]:
    with private_fixture(f"{FIXTURES.name}/{name}").open(encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def test_unmatched_switch_reads_the_chart_timeframe_like_the_tape(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("popfix_tf_switch_tape")
    full_feed = derive_chart_feed(engine, base / "full_chart.csv")
    # The tape covers 2025-04-01..04-03 (Asia/Taipei): three days of 15m bars
    # from 2025-03-31 16:00 UTC, plus the hour before for the 60m request.
    feed = base / "chart.csv"
    with full_feed.open() as inp, feed.open("w") as out:
        out.write(next(inp))
        for line in inp:
            if 1743433200000 <= int(line.split(",", 1)[0]) < 1743696000000:
                out.write(line)
    runs = execute_all(engine, feed, base, {
        "probe": Build((FIXTURES / "tf_switch_no_arm.pine").read_text())})
    ok(runs, "probe")
    engine_exits = {t["exit_time"]: t["exit_comment"]
                    for t in closed_trades(engine, base / "probe", feed)}
    rows = _tape("tf_switch_no_arm_tv_trades.csv")
    assert {r["Signal"] for r in rows if r["Type"].startswith("Entry")} == {
        "tf=na chart=true hour=false"}
    tape_exits = {
        int(dt.datetime.strptime(r["Date and time"], "%Y-%m-%d %H:%M")
            .replace(tzinfo=TAPE_TZ).timestamp() * 1000): r["Signal"]
        for r in rows if r["Type"].startswith("Exit")
    }
    assert len(tape_exits) == 41
    assert {ms: engine_exits.get(ms) for ms in tape_exits} == tape_exits
    print(f"tf switch, no arm matched: {len(tape_exits)} exit comments equal TradingView's")


@pytest.fixture(scope="module")
def pair_runs(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("popfix_tf_switch_pair")
    feed = chart_feed_head(engine, base, 3000)
    return execute_all(engine, feed, base, {
        "shape": Build(SHAPE, overrides={"Pick": "4H"}, trace=True),
        "reference": Build(REFERENCE, overrides={"Pick": "4H"}, trace=True),
    })


def test_switch_without_default_runs_like_its_ternary(pair_runs):
    print("tf switch:", assert_same_runs(ok(pair_runs, "shape"), ok(pair_runs, "reference")))


def _check_entries(tape, entry_signal):
    rows = _tape(tape)  # TradingView runs the probe: 41 trades, each entry this Signal
    assert len({r["Trade number"] for r in rows}) == 41
    assert {r["Signal"] for r in rows if r["Type"].startswith("Entry")} == {entry_signal}


def test_unmatched_lower_timeframe_switch_registers_the_chart_timeframe():
    _check_entries("lowertf_no_arm_tv_trades.csv", "n=1 chart=true")
    cpp = transpile((FIXTURES / "lowertf_no_arm.pine").read_text())
    [registration] = [line for line in cpp.splitlines()
                      if "register_security_lower_tf_eval(" in line]
    assert ": (script_tf_)" in registration


def test_an_na_arm_of_a_timeframe_switch_registers_the_chart():
    _check_entries("tf_switch_no_arm_tv_trades.csv", "tf=na chart=true hour=false")
    cpp = transpile((FIXTURES / "tf_switch_na_arm.pine").read_text())
    # TradingView reading: the missing timeframe reads the chart close.
    assert any("register_security_eval(0," in line and "? (script_tf_)" in line
               for line in cpp.splitlines())
    compile_cpp(cpp, label="missing timeframe arm")


def test_an_na_arm_of_a_lower_timeframe_switch_registers_the_chart():
    source = (FIXTURES / "lowertf_no_arm.pine").read_text().replace(
        '    "5" => "5"\n', '    "5" => "5"\n    "none" => na\n    => "1"\n')
    assert '"none" => na' in source
    cpp = transpile(source)
    # TradingView reading: a missing lower timeframe returns the chart bar.
    assert any("register_security_lower_tf_eval(" in line and "? (script_tf_)" in line
               for line in cpp.splitlines())
    compile_cpp(cpp, label="missing lower timeframe arm")
