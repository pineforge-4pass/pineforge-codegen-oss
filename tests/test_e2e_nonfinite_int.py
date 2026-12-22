"""A Pine ``int`` holding ``math.floor(100 / 0)``, replayed against TradingView.

TradingView keeps +Infinity in an ``int`` a ``math.floor``/``math.ceil``/
``math.round`` of a division by zero fills: ``>``/``>=`` against any number
hold and ``<``/``<=`` do not, while ``==`` and ``!=`` are both false,
``str.tostring`` prints NaN, ``na()`` is true, ``nz(v, -1)`` replaces it, and
``strategy.entry(qty = v)`` trades the default quantity -- as na does. The
codegen narrowed the value into a C++ ``int`` at the assignment, where the
infinity became ``na<int>()`` and ordered as na: ``if shares > 0`` never held
where TradingView entered at the default quantity (the job-2545 MR VWAP SVP
TDV strategy's VWAP reset bars, ``shares = math.floor(riskPerTrade /
riskDiff)``; the nonfinite-int case).

What is written to a plain global int decides whether it can hold an infinity,
not who reads it: such a number is stored as the ``double`` its value already
is. An ordering comparison's operand reads the number; every other reader gets
na for an infinity, and takes nothing from the others. TradingView's tape of
``fixtures/nonfinite_int_tv/int_inf.pine`` is replayed end to end: every leg's
entry id and quantity and every exit comment -- the read-outs
``i=11110000,NaN,true,-1`` and ``n=0000,NaN,true,-1`` -- equal TradingView's.
"""

from __future__ import annotations

import csv
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests._e2e import Build, closed_trades, derive_chart_feed, execute_all, ok, skip_unless_e2e_env
from tests._series_sma_oracle import per_bar_driver, per_bar_rows
from tests._tape_trades import assert_same_trades, tape_trades


FIXTURES = Path(__file__).parent / "fixtures" / "nonfinite_int_tv"
TAPE_TZ = ZoneInfo("Asia/Taipei")  # the exporting account's chart timezone
# TradingView's range: 2025-04-01 00:00 UTC through the 2025-04-04 00:00 bar.
RANGE_MS = (1743465600000, 1743724800000)


def _tape() -> list[dict]:
    """``entry`` (ms, signal, qty) and ``exit`` (ms, signal) per closed tape
    trade; the range end's trade (an empty exit signal) is left out."""
    trades: dict[str, dict] = {}
    with (FIXTURES / "int_inf_tv_trades.csv").open(encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            when = dt.datetime.strptime(row["Date and time"], "%Y-%m-%d %H:%M")
            ms = int(when.replace(tzinfo=TAPE_TZ).timestamp() * 1000)
            trade = trades.setdefault(row["Trade number"], {})
            if row["Type"].startswith("Entry"):
                trade["entry"] = (ms, row["Signal"], float(row["Size (qty)"]))
            else:
                trade["exit"] = (ms, row["Signal"])
    return [t for t in trades.values() if t["exit"][1]]


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("nonfinite_int")
    full_feed = derive_chart_feed(engine, base / "full_chart.csv")
    feed = base / "chart.csv"
    with full_feed.open() as inp, feed.open("w") as out:
        out.write(next(inp))
        for line in inp:
            if RANGE_MS[0] <= int(line.split(",", 1)[0]) <= RANGE_MS[1]:
                out.write(line)
    outcomes = execute_all(engine, feed, base, {
        "inf": Build((FIXTURES / "int_inf.pine").read_text()),
    })
    return engine, feed, base, outcomes


def test_every_leg_and_read_out_is_the_tapes(run):
    engine, feed, base, outcomes = run
    ok(outcomes, "inf")
    tape = _tape()
    assert len(tape) == 66
    assert {t["exit"][1] for t in tape} == {"i=11110000,NaN,true,-1|n=0000,NaN,true,-1"}
    ours = closed_trades(engine, base / "inf", feed)
    assert_same_trades(tape_trades(FIXTURES / "int_inf_tv_trades.csv"), ours)
    by_entry = {t["entry_time"]: t for t in ours}
    misses = []
    for trade in tape:
        twin = by_entry.get(trade["entry"][0])
        got = None if twin is None else (
            twin["entry_id"], round(twin["qty"], 8), twin["exit_time"], twin["exit_comment"])
        want = (trade["entry"][1], trade["entry"][2], *trade["exit"])
        if got != want:
            misses.append(f"{want} -> {got}")
    assert not misses, "\n".join(misses)
    print("nonfinite int:", len(tape), "trades equal TradingView's")


HEAD = '//@version=6\nstrategy("t")\nz = close - close\n'


def test_a_floor_fed_global_keeps_the_double():
    cpp = transpile(HEAD + (
        "shares = math.floor(100 / z)\n"
        "if shares > 0\n"
        "    strategy.entry(\"L\", strategy.long, qty = shares)\n"))
    assert "double shares = 0.0;" in cpp
    assert "shares = std::floor(" in cpp
    # The ordering operand reads the number; the quantity reads na for it.
    # A parameter with the same name cannot change how the global
    # behaves in comparisons or missing-value checks.
    assert "auto _pna_l = (shares);" in cpp
    assert "(std::isfinite(shares) ? shares : na<double>())" in cpp


# One written value that can be infinite is enough, whoever reads the number:
# TradingView enters with such a size alone (fixtures/nonfinite_int_tv, leg
# IINF), and a reader without a recording reads na for the infinity
# (docs/reference/known-codegen-quirks.md, 9).
@pytest.mark.parametrize("body, ordered, other", [
    pytest.param('shares = math.floor(100 / z)\nstrategy.entry("L", strategy.long, qty = shares)\n',
                 False, True, id="quantity"),
    pytest.param("shares = math.floor(100 / z)\nif shares > 0\n"
                 '    strategy.close("L", qty = shares)\n', True, True, id="close"),
    pytest.param("shares = math.floor(100 / z)\noneMore = shares + 1\n", False, True, id="sum"),
    pytest.param("f(int v) => v > 0\nshares = math.floor(100 / z)\nisUp = f(shares)\n",
                 False, True, id="argument"),
    pytest.param("shares = math.floor(100 / z)\nshares := bar_index\nisUp = shares > 0\n",
                 True, False, id="finite-second-write"),
    pytest.param("shares = 0\nif close > open\n    shares := math.floor(100 / z)\n"
                 "isUp = shares > 0\n", True, False, id="infinite-second-write"),
    pytest.param("shares = 0\nshares := 1 - math.floor(100 / z)\nisUp = shares > 0\n",
                 True, False, id="difference"),
    pytest.param("shares = if close > open\n    0\nelse\n    math.floor(100 / z)\n"
                 "isUp = shares > 0\n", True, False, id="if-value"),
    pytest.param("ratio(a, b) => a / b\nshares = math.floor(ratio(100, z))\nisUp = shares > 0\n"
                 "oneMore = shares + 1\n", True, True, id="function-quotient"),
    pytest.param("levels = array.from(10.0, 20.0)\nshares = math.floor(100 / z)\nisUp = shares > 0\n"
                 "level = na(shares) ? 0.0 : array.get(levels, shares)\n", True, True, id="index"),
])
def test_a_written_infinity_decides_the_storage(body, ordered, other):
    cpp = transpile(HEAD + body)
    assert "double shares = 0.0;" in cpp
    assert ("auto _pna_l = (shares);" in cpp) is ordered
    assert ("(std::isfinite(shares) ? shares : na<double>())" in cpp) is other


# A var member, a number whose history is read and a float have storage of their own.
@pytest.mark.parametrize("body", [
    "var int shares = na\nshares := math.floor(100 / z)\nplot(shares > 0 ? 1 : 0)\n",
    "shares = math.floor(100 / z)\nplot(shares[1])\n",
    "shares = math.round(100 / z, 2)\nplot(shares > 0 ? 1 : 0)\n",
])
def test_other_storages_are_left_alone(body):
    assert "std::isfinite(shares) ? shares" not in transpile(HEAD + body)


# No divisor here can be zero, or the infinity is gone before it is written:
# TradingView's one-argument round gives na for it, and nz a finite number.
@pytest.mark.parametrize("value", [
    "math.floor(length / 2)", "math.floor(close / step)", "math.round(100 / z)",
    "math.floor(nz(100 / z))",
])
def test_a_number_that_is_never_infinite_keeps_its_storage(value):
    cpp = transpile(HEAD + 'length = input.int(14, "Length")\nstep = 5\n'
                    f"shares = {value}\nisUp = shares > 0\noneMore = shares + 1\n")
    assert "int64_t shares = 0;" in cpp
    assert "std::isfinite(shares)" not in cpp


# The recorded answers, then the size an entry of the number gets on bar 0.
ANSWERS = (
    "isMissing = na(shares) ? 1 : 0\n"
    "replaced = nz(shares, -1)\n"
    'isPrinted = str.tostring(shares) == "NaN" ? 1 : 0\n'
    "isAbove = shares > 0 ? 1 : 0\n"
    "isBelow = shares < 0 ? 1 : 0\n"
    "isEqual = shares == 0 ? 1 : 0\n"
    "isOther = shares != 0 ? 1 : 0\n"
    "if bar_index == 0\n"
    '    strategy.entry("L", strategy.long, qty = shares)\n'
    "heldSize = strategy.position_size\n"
)
ANSWER_MEMBERS = (
    "isMissing", "replaced", "isPrinted", "isAbove", "isBelow", "isEqual", "isOther", "heldSize",
)


def _answers(body, members=ANSWER_MEMBERS):
    """``members`` on three bars that open at 9, 10, 12 and close at 10, 12, 11.
    An order fills at the next open; the default size is 3."""
    cpp = transpile(
        '//@version=6\nstrategy("Sizes", initial_capital = 1000000, '
        "default_qty_type = strategy.fixed, default_qty_value = 3)\n" + body)
    closes = (10, 12, 11)
    output = run_emitted_tu(
        cpp, per_bar_driver(members, closes=closes), opt="-O2", label="stored infinity")
    return per_bar_rows(output, width=len(members), bars=len(closes))


# One more reader takes nothing from the recorded answers.
@pytest.mark.parametrize("reader", [
    "", 'if bar_index == 2\n    strategy.close("L", qty = shares)\n', "copied = shares\n",
    "twice(int n) => n * 2\ndoubled = twice(shares)\n",
    "levels = array.from(10.0, 20.0)\nlevel = na(shares) ? 0.0 : array.get(levels, shares)\n",
], ids=["recorded-readers", "close", "copy", "argument", "index"])
def test_recorded_answers_do_not_depend_on_another_reader(reader):
    # close - close is 0, so 100 / 0 and its floor are +Infinity on every bar.
    infinite = (1, -1, 1, 1, 0, 0, 0)
    assert _answers("shares = math.floor(100 / (close - close))\n" + reader + ANSWERS) == [
        (*infinite, 0), (*infinite, 3), (*infinite, 3),
    ]


def test_a_later_infinity_is_read_like_a_first_one():
    # The first two bars rise and write 100 / 0. The third falls and keeps 0,
    # which is present, equal to 0 and nothing else; the entry of bar 0 stays.
    infinite = (1, -1, 1, 1, 0, 0, 0)
    assert _answers("shares = 0\nif close > open\n"
                    "    shares := math.floor(100 / (close - close))\n" + ANSWERS) == [
        (*infinite, 0), (*infinite, 3), (0, 0, 0, 0, 0, 1, 0, 3),
    ]


def test_a_reader_without_a_recorded_answer_reads_na():
    # Three missing values, and na > 0 is false.
    body = ("twice(int n) => n * 2\nshares = math.floor(100 / (close - close))\n"
            "copied = shares\noneMore = shares + 1\ndoubled = twice(shares)\n"
            "copyMissing = na(copied) ? 1 : 0\nsumMissing = na(oneMore) ? 1 : 0\n"
            "doubledMissing = na(doubled) ? 1 : 0\ncopyAbove = copied > 0 ? 1 : 0\n")
    members = ("copyMissing", "sumMissing", "doubledMissing", "copyAbove")
    assert _answers(body, members) == [(1, 1, 1, 0)] * 3


def test_a_finite_size_keeps_its_value():
    # floor(100 / 10) = 10, floor(100 / 12 = 8.33) = 8, floor(100 / 11 = 9.09) = 9;
    # the entry of bar 0 takes 10.
    assert _answers("shares = math.floor(100 / close)\n" + ANSWERS + "oneMore = shares + 1\n",
                    (*ANSWER_MEMBERS, "oneMore")) == [
        (0, 10, 0, 1, 0, 0, 1, 0, 11), (0, 8, 0, 1, 0, 0, 1, 10, 9), (0, 9, 0, 1, 0, 0, 1, 10, 10),
    ]
