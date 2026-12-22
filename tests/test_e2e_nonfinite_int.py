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

What is written to an int decides whether it can hold an infinity, not where it
stands or who reads it: such a number is stored as a ``double``. Every read
takes it as it is, so it compares and calculates like a float. TradingView's
tape of ``fixtures/nonfinite_int_tv/int_inf.pine`` is replayed end to end: every
leg's entry id and quantity and every exit comment -- the read-outs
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
    # Every value written to such a number goes through one store, which keeps
    # it a double (docs/reference/known-codegen-quirks.md, 9).
    assert any(line.strip().startswith("shares = ([](auto _pf_v) -> double") and "std::floor(" in line
               for line in cpp.splitlines())
    # The ordering operand and the quantity both take the number itself.
    # A parameter with the same name cannot change how the global
    # behaves in comparisons or missing-value checks.
    assert "auto _pna_l = (shares);" in cpp
    assert "std::isfinite(shares) ? shares" not in cpp


# One written value that can be infinite is enough, whoever reads the number:
# TradingView enters with such a size alone (fixtures/nonfinite_int_tv, leg
# IINF). Every reader takes the number itself
# (docs/reference/known-codegen-quirks.md, 9).
@pytest.mark.parametrize("body, ordered", [
    pytest.param('shares = math.floor(100 / z)\nstrategy.entry("L", strategy.long, qty = shares)\n',
                 False, id="quantity"),
    pytest.param("shares = math.floor(100 / z)\nif shares > 0\n"
                 '    strategy.close("L", qty = shares)\n', True, id="close"),
    pytest.param("shares = math.floor(100 / z)\noneMore = shares + 1\n", False, id="sum"),
    pytest.param("f(int v) => v > 0\nshares = math.floor(100 / z)\nisUp = f(shares)\n",
                 False, id="argument"),
    pytest.param("shares = math.floor(100 / z)\nshares := bar_index\nisUp = shares > 0\n",
                 True, id="finite-second-write"),
    pytest.param("shares = 0\nif close > open\n    shares := math.floor(100 / z)\n"
                 "isUp = shares > 0\n", True, id="infinite-second-write"),
    pytest.param("shares = 0\nshares := 1 - math.floor(100 / z)\nisUp = shares > 0\n",
                 True, id="difference"),
    pytest.param("shares = if close > open\n    0\nelse\n    math.floor(100 / z)\n"
                 "isUp = shares > 0\n", True, id="if-value"),
    pytest.param("ratio(a, b) => a / b\nshares = math.floor(ratio(100, z))\nisUp = shares > 0\n"
                 "oneMore = shares + 1\n", True, id="function-quotient"),
    pytest.param("levels = array.from(10.0, 20.0)\nshares = math.floor(100 / z)\nisUp = shares > 0\n"
                 "level = na(shares) ? 0.0 : array.get(levels, shares)\n", True, id="index"),
    pytest.param("shares = math.floor(100 / z)\nshares -= 1\nisUp = shares > 0\n",
                 True, id="update"),
])
def test_a_written_infinity_decides_the_storage(body, ordered):
    cpp = transpile(HEAD + body)
    assert "double shares = 0.0;" in cpp
    assert ("auto _pna_l = (shares);" in cpp) is ordered
    assert "std::isfinite(shares) ? shares" not in cpp


def test_a_float_is_no_whole_number():
    # A round to two digits gives a float: it does not go through the store of
    # a whole number.
    cpp = transpile(HEAD + "shares = math.round(100 / z, 2)\nplot(shares > 0 ? 1 : 0)\n")
    assert "std::trunc(_pf_v)" not in cpp


# No divisor here can be zero, or the infinity is gone before it is written:
# TradingView's one-argument round gives na for it, and nz a finite number.
# Such a number is an ordinary whole number, whoever reads it.
@pytest.mark.parametrize("reader", ["", "oneMore = shares + 1\n"], ids=["comparison-only", "sum"])
@pytest.mark.parametrize("value", [
    "math.floor(length / 2)", "math.floor(close / step)", "math.round(100 / z)",
    "math.floor(nz(100 / z))",
])
def test_a_number_that_is_never_infinite_keeps_its_storage(value, reader):
    cpp = transpile(HEAD + 'length = input.int(14, "Length")\nstep = 5\n'
                    f"shares = {value}\nisUp = shares > 0\n{reader}")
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


def test_a_copy_a_sum_and_a_product_keep_the_infinity():
    # Recorded on TradingView: each is missing to na() and above 0.
    body = ("twice(int n) => n * 2\nshares = math.floor(100 / (close - close))\n"
            "copied = shares\noneMore = shares + 1\ndoubled = twice(shares)\n"
            "allMissing = na(copied) and na(oneMore) and na(doubled) ? 1 : 0\n"
            "allAbove = copied > 0 and oneMore > 0 and doubled > 0 ? 1 : 0\n")
    assert _answers(body, ("allMissing", "allAbove")) == [(1, 1)] * 3


# ``x -= y`` means ``x := x - y``.
@pytest.mark.parametrize("update", ["shares -= 1", "shares := shares - 1"])
def test_an_update_reads_the_number_like_a_difference(update):
    # 100 / (10 - 10) is infinite, and so is the difference: na() is true, and
    # it is above 0 (recorded on TradingView with a sum).
    # 100 / (12 - 10) - 1 = 49 and 100 / (11 - 10) - 1 = 99.
    body = (f"shares = math.floor(100 / (close - 10))\n{update}\n"
            "isMissing = na(shares) ? 1 : 0\nreplaced = nz(shares, -1)\n"
            "isAbove = shares > 0 ? 1 : 0\n")
    assert _answers(body, ("isMissing", "replaced", "isAbove")) == [
        (1, -1, 1), (0, 49, 1), (0, 99, 1),
    ]


def test_a_finite_size_keeps_its_value():
    # floor(100 / 10) = 10, floor(100 / 12 = 8.33) = 8, floor(100 / 11 = 9.09) = 9;
    # the entry of bar 0 takes 10.
    assert _answers("shares = math.floor(100 / close)\n" + ANSWERS + "oneMore = shares + 1\n",
                    (*ANSWER_MEMBERS, "oneMore")) == [
        (0, 10, 0, 1, 0, 0, 1, 0, 11), (0, 8, 0, 1, 0, 0, 1, 10, 9), (0, 9, 0, 1, 0, 0, 1, 10, 10),
    ]


def test_a_number_that_is_never_infinite_keeps_its_value():
    # floor(10 * 0.75 = 7.5) = 7, floor(12 * 0.75 = 9) = 9, floor(11 * 0.75 = 8.25) = 8;
    # the entry of bar 0 takes 7.
    assert _answers("shares = math.floor(close * 0.75)\n" + ANSWERS) == [
        (0, 7, 0, 1, 0, 0, 1, 0), (0, 9, 0, 1, 0, 0, 1, 7), (0, 8, 0, 1, 0, 0, 1, 7),
    ]


# 100 / (10 - 10) is infinite, 100 / (12 - 10) = 50 and 100 / (11 - 10) = 100.
SIZE = "math.floor(100 / (close - 10))"


def _signs(number):
    """A digit for each recorded answer -- > 0, < 0, == 0, na, nz and the text
    NaN -- behind one that says whether the number is 50."""
    return (f"({number} == 50 ? 1000000 : 0) + ({number} > 0 ? 100000 : 0)"
            f" + ({number} < 0 ? 10000 : 0) + ({number} == 0 ? 1000 : 0)"
            f" + (na({number}) ? 100 : 0) + (nz({number}, -1) == -1 ? 10 : 0)"
            f' + (str.tostring({number}) == "NaN" ? 1 : 0)')


# Recorded on TradingView: a whole number keeps the infinity wherever it is
# stored (docs/reference/known-codegen-quirks.md, 9).
@pytest.mark.parametrize("body", [
    pytest.param(f"f() =>\n    n = {SIZE}\n    {_signs('n')}\nseen = f()\n", id="function-local"),
    pytest.param(f"f() =>\n    var int n = 0\n    n := {SIZE}\n    {_signs('n')}\nseen = f()\n",
                 id="function-var"),
    pytest.param(f"seen = 0\nif close > 0\n    n = {SIZE}\n    seen := {_signs('n')}\n",
                 id="block-local"),
    pytest.param(f"var int n = 0\nn := {SIZE}\nseen = {_signs('n')}\n", id="var"),
    pytest.param(f"type Plan\n    int size\nplan = Plan.new({SIZE})\nseen = {_signs('plan.size')}\n",
                 id="new-field"),
    pytest.param(f"type Plan\n    int size = 0\nplan = Plan.new()\nplan.size := {SIZE}\n"
                 f"seen = {_signs('plan.size')}\n", id="written-field"),
    # The type of the object is known in its scope alone: a loop declares its
    # variable, and two functions can use one name for objects of two types.
    pytest.param(f"type Plan\n    int size\nplans = array.from(Plan.new({SIZE}))\nseen = 0\n"
                 f"for plan in plans\n    seen := {_signs('plan.size')}\n", id="field-in-a-loop"),
    pytest.param("type Plan\n    int size = 0\ntype Goal\n    int size = 0\n"
                 f"f() =>\n    one = Plan.new()\n    one.size := {SIZE}\n    {_signs('one.size')}\n"
                 "g() =>\n    one = Goal.new()\n    one.size\nseen = f()\nother = g()\n",
                 id="field-of-one-of-two-types"),
    pytest.param(f"n = int(100 / (close - 10))\nseen = {_signs('n')}\n", id="int-cast"),
    pytest.param(f"sizeOf() => {SIZE}\nn = sizeOf()\nseen = {_signs('n')}\n", id="result"),
    pytest.param(f"sizeOf() => {SIZE}\nseen = {_signs('sizeOf()')}\n", id="result-on-the-spot"),
    pytest.param(f"sizeOf() =>\n    if close > 0\n        {SIZE}\n    else\n        0\n"
                 f"n = sizeOf()\nseen = {_signs('n')}\n", id="result-of-an-if"),
    pytest.param(f"judge(n) => {_signs('n')}\nseen = judge({SIZE})\n", id="parameter"),
    pytest.param(f"method judge(int n) => {_signs('n')}\nshares = {SIZE}\nseen = shares.judge()\n",
                 id="method"),
    pytest.param(f"method judge(int n) => {_signs('n')}\nshares = {SIZE}\nseen = judge(shares)\n",
                 id="method-as-a-function"),
    pytest.param(f"n = close > 0 ? {SIZE} : 0\nseen = {_signs('n')}\n", id="selected-arm"),
    pytest.param(f"shares = {SIZE}\nn = shares\nseen = {_signs('n')}\n", id="copy"),
])
def test_every_place_keeps_the_infinity(body):
    assert _answers(body, ("seen",)) == [(100111,), (1100000,), (100000,)]


# Recorded on TradingView: such a number calculates like a float. The infinity
# plus 1, times 2 or divided by 2 stays, its negative is minus infinity, and
# nothing is left of it when it is subtracted from itself, divided for the rest
# or multiplied by 0. It is larger than 5, and its sign is 1.
@pytest.mark.parametrize("number, expected", [
    # 50 + 1 = 51 and 100 + 1 = 101, 50 * 2 = 100 and 100 * 2 = 200.
    pytest.param("n + 1", [(100111,), (100000,), (100000,)], id="sum"),
    pytest.param("n * 2", [(100111,), (100000,), (100000,)], id="product"),
    # 50 / 2 = 25 and 100 / 2 = 50.
    pytest.param("n / 2", [(100111,), (100000,), (1100000,)], id="quotient"),
    # -50 and -100.
    pytest.param("-n", [(10111,), (10000,), (10000,)], id="negative"),
    pytest.param("math.abs(n)", [(100111,), (1100000,), (100000,)], id="abs"),
    # Of 5 and 50, and of 5 and 100, 5 is the smaller one.
    pytest.param("math.max(n, 5)", [(100111,), (1100000,), (100000,)], id="max"),
    pytest.param("math.min(n, 5)", [(100000,)] * 3, id="min"),
    pytest.param("math.sign(n)", [(100000,)] * 3, id="sign"),
    # 50 - 50, 50 % 2 and 50 * 0 are 0, and so they are for 100.
    pytest.param("n - n", [(111,), (1000,), (1000,)], id="difference-with-itself"),
    pytest.param("n % 2", [(111,), (1000,), (1000,)], id="rest"),
    pytest.param("n * 0", [(111,), (1000,), (1000,)], id="times-zero"),
])
@pytest.mark.parametrize("stored", [True, False], ids=["stored", "on-the-spot"])
def test_a_calculation_reads_the_infinity(number, expected, stored):
    seen = f"m = {number}\nseen = {_signs('m')}\n" if stored else f"seen = {_signs(f'({number})')}\n"
    assert _answers(f"n = {SIZE}\n{seen}", ("seen",)) == expected


# Recorded on TradingView. n[1] is missing on bar 0, then the infinity, then 50.
@pytest.mark.parametrize("body", [
    pytest.param(f"n = {SIZE}\nseen = {_signs('n[1]')}\n", id="global"),
    pytest.param(f"seen = {_signs(f'{SIZE}[1]')}\n", id="on-the-spot"),
    pytest.param(f"var int n = 0\nn := {SIZE}\nseen = {_signs('n[1]')}\n", id="var"),
    pytest.param(f"f() =>\n    n = {SIZE}\n    {_signs('n[1]')}\nseen = f()\n", id="function-local"),
    pytest.param(f"n = {SIZE}\nseen = {_signs('(close > 0 ? n : 0)[1]')}\n", id="selection"),
    pytest.param(f"n = {SIZE}\nf() => [n, 1]\n[part, one] = f()\nseen = {_signs('part[1]')}\n",
                 id="tuple-part"),
])
def test_a_history_keeps_the_infinity(body):
    assert _answers(body, ("seen",)) == [(111,), (100111,), (1100000,)]


# The type of a tuple's part and of a history is asked at the call and in the
# function: two answers would turn a missing value into a number. Recorded on
# TradingView: a part of a tuple keeps the infinity like any other number.
@pytest.mark.parametrize("body, expected", [
    # 100 / 0 is infinite, 100 / 1 = 100 and 100 / 2 = 50, whole numbers of 32 bits.
    pytest.param(f"f(int v) => [v, 1]\n[part, one] = f(int(100 / bar_index))\nseen = {_signs('part')}\n",
                 [(100111,), (100000,), (1100000,)], id="tuple-part"),
    pytest.param("f(int v) => [v, 1]\n[part, one] = if close > 0\n    f(int(100 / bar_index))\n"
                 f"else\n    [0, 1]\nseen = {_signs('part')}\n",
                 [(100111,), (100000,), (1100000,)], id="tuple-part-of-an-arm"),
    # The same numbers one bar later, and nothing on bar 0.
    pytest.param(f"f(int v) => {_signs('(close > 0 ? v : 0)[1]')}\nseen = f(int(100 / bar_index))\n",
                 [(111,), (100111,), (100000,)], id="history"),
    pytest.param(f"f(v) => {_signs('(close > 0 ? v : 0)[1]')}\nseen = f(int(100 / bar_index))\n",
                 [(111,), (100111,), (100000,)], id="history-untyped"),
    pytest.param(f"shares = {SIZE}\nf() =>\n    n = shares\n    [n, 1]\n[part, one] = f()\n"
                 f"seen = {_signs('part')}\n", [(100111,), (1100000,), (100000,)], id="copied-tuple-part"),
])
def test_a_call_and_its_function_agree_on_the_type(body, expected):
    assert _answers(body, ("seen",)) == expected


# A tuple of each kind: from the arms of an if, from a function inside of a
# function, from a method, from a request, and from a request that selects one.
@pytest.mark.parametrize("body", [
    pytest.param("[part, one] = if close > 0\n    [n, 1]\nelse\n    [3, 1]\n", id="arm"),
    pytest.param("f() => [n, 1]\ng() =>\n    [part, one] = f()\n    [part, one]\n[part, one] = g()\n",
                 id="handed-on"),
    pytest.param("method both(int v) => [v, 1]\n[part, one] = n.both()\n", id="method"),
    pytest.param("[part, one] = request.security(syminfo.tickerid, timeframe.period, [n, 1])\n",
                 id="request"),
    pytest.param("f() =>\n    m = n\n    [m, 1]\n"
                 "[part, one] = request.security(syminfo.tickerid, timeframe.period, f())\n",
                 id="request-of-a-function"),
    pytest.param("f() =>\n    switch\n        close > 0 =>\n            m = n * 1\n            [m, 1]\n"
                 "        => [2 * 3, 1]\n"
                 "[part, one] = request.security(syminfo.tickerid, timeframe.period, f())\n",
                 id="request-of-a-switch"),
])
def test_a_part_of_each_tuple_keeps_the_infinity(body):
    assert _answers(f"n = {SIZE}\n{body}seen = {_signs('part')}\n", ("seen",)) == [
        (100111,), (1100000,), (100000,)]


# A float takes the infinity of a whole number, and a request keeps it in a
# local of the function it calls (recorded on TradingView). Both are above 0.
@pytest.mark.parametrize("body", [
    pytest.param("shares = math.floor(100 / (close - close))\nfloat copied = shares\n"
                 "seen = copied > 0 ? 1 : 0\n", id="float"),
    pytest.param("f() =>\n    n = math.floor(100 / (close - close))\n    n > 0 and na(n) ? 1 : 0\n"
                 "seen = request.security(syminfo.tickerid, timeframe.period, f())\n", id="request"),
])
def test_the_infinity_is_handed_on(body):
    assert _answers(body, ("seen",)) == [(1,)] * 3


def test_an_update_of_a_field_reads_the_number_like_a_difference():
    # As for a variable: the infinity stays, then 50 - 1 = 49 and 100 - 1 = 99.
    body = (f"type Plan\n    int size\nplan = Plan.new({SIZE})\nplan.size -= 1\n"
            "isMissing = na(plan.size) ? 1 : 0\nreplaced = nz(plan.size, -1)\n"
            "isAbove = plan.size > 0 ? 1 : 0\n")
    assert _answers(body, ("isMissing", "replaced", "isAbove")) == [
        (1, -1, 1), (0, 49, 1), (0, 99, 1),
    ]


# These can be infinite and are not: their values must not move.
@pytest.mark.parametrize("body, members, expected", [
    # 2 * floor(100 / 10) = 20, 2 * 8 = 16 and 2 * 9 = 18. The price keeps its
    # fraction: 2 * 10.25 = 20.5, 2 * 12.25 = 24.5 and 2 * 11.25 = 22.5.
    pytest.param("twice(x) => x * 2\nwhole = twice(math.floor(100 / close))\n"
                 "price = twice(close + 0.25)\n", ("whole", "price"),
                 [(20, 20.5), (16, 24.5), (18, 22.5)], id="whole-number-and-price"),
    # 9000000, 4500000 and 3000000 times 1000: each passes 2147483647.
    pytest.param("n = int(9000000 / (bar_index + 1))\nproduct = n * 1000\n", ("product",),
                 [(9000000000,), (4500000000,), (3000000000,)], id="product-past-32-bits"),
    # One place takes a whole number or a price. The price keeps its fraction:
    # floor(100 / 10) = 10, then 12.25 and 11.25.
    pytest.param("f() => [math.floor(100 / close), 1]\n[part, one] = if bar_index == 0\n    f()\n"
                 "else\n    [close + 0.25, 1]\ncopied = part\n", ("copied",),
                 [(10,), (12.25,), (11.25,)], id="tuple-of-a-whole-number-or-a-price"),
])
def test_finite_numbers_keep_their_values(body, members, expected):
    assert _answers(body, members) == expected


def test_a_fixed_divisor_leaves_every_place_as_it_is():
    # close / 5 is never infinite: nothing is stored as a double for it.
    cpp = transpile(HEAD + (
        "type Plan\n    int size = 0\nfifth(v) =>\n    n = math.floor(v / 5)\n    n\n"
        "var int kept = 0\nkept := math.floor(close / 5)\nplan = Plan.new(int(close / 5))\n"
        "plan.size := fifth(close)\nshares = close > open ? math.ceil(close / 5) : kept\n"
        "isUp = shares[1] > plan.size\n"))
    assert "std::trunc(_pf_v)" not in cpp
