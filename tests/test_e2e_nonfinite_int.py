"""A Pine ``int`` holding ``math.floor(100 / 0)``, replayed against TradingView.

TradingView keeps +Infinity in an ``int`` a ``math.floor``/``math.ceil``/
``math.round`` of a division by zero fills: ``>``/``>=`` against any number
hold and ``<``/``<=`` do not, while ``==`` and ``!=`` are both false,
``str.tostring`` prints NaN, ``na()`` is true, ``nz(v, -1)`` replaces it, and
``strategy.entry(qty = v)`` trades the default quantity. For example, when
``shares = math.floor(100 / 0)``, ``shares > 0`` still allows an entry.
Converting infinity to the C++ integer ``na`` sentinel would block it.

What is written to an int decides its storage, not where it stands or who reads
it: a number that can be infinite, missing or a fraction is a ``double``. Every
read takes it as it is, so it compares and calculates like a float. TradingView's
tape of ``fixtures/nonfinite_int_tv/int_inf.pine`` is replayed end to end: every
leg's entry id and quantity and every exit comment -- the read-outs
``i=11110000,NaN,true,-1`` and ``n=0000,NaN,true,-1`` -- equal TradingView's.
"""

from __future__ import annotations

import csv
import datetime as dt
import re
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
    # The double takes the floor as it is (docs/reference/known-codegen-quirks.md, 9).
    assert any(line.strip().startswith("shares = std::floor(") for line in cpp.splitlines())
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
    # A round to two digits gives a float: nothing cuts its digits.
    cpp = transpile(HEAD + "shares = math.round(100 / z, 2)\nplot(shares > 0 ? 1 : 0)\n")
    assert any(line.strip().startswith("shares = ::_pf_round_digits(") for line in cpp.splitlines())


# No divisor here can be zero, or nz gives a finite number for the infinity and
# for na. Such a number is an ordinary whole number, whoever reads it.
@pytest.mark.parametrize("reader", ["", "oneMore = shares + 1\n"], ids=["comparison-only", "sum"])
@pytest.mark.parametrize("value", [
    "math.floor(length / 2)", "math.floor(close / step)", "math.floor(nz(100 / z))",
])
def test_a_number_that_is_never_infinite_keeps_its_storage(value, reader):
    cpp = transpile(HEAD + 'length = input.int(14, "Length")\nstep = 5\n'
                    f"shares = {value}\nisUp = shares > 0\n{reader}")
    assert "int64_t shares = 0;" in cpp
    assert "std::isfinite(shares)" not in cpp


# One value that can be missing is enough: a double has one na, and every reader
# finds it (docs/reference/known-codegen-quirks.md, 9).
@pytest.mark.parametrize("value", [
    # TradingView's one-argument round gives na for the infinity.
    pytest.param("math.round(100 / z)", id="calculation"),
    pytest.param("bar_index[1]", id="earlier-value"),
    pytest.param("close > open ? 5 : int(na)", id="written-na"),
    pytest.param("strategy.closedtrades.entry_bar_index(0)", id="built-in"),
])
def test_a_number_that_can_be_missing_is_stored_as_a_double(value):
    assert "double shares = 0.0;" in transpile(HEAD + f"shares = {value}\nisUp = shares > 0\n")


def test_a_length_an_index_and_a_counter_stay_whole_numbers():
    # None of them can be missing, infinite or a fraction. ``place`` begins with 0: a variable
    # that begins with a calculation has a double for its slot whatever it holds
    # (docs/reference/known-codegen-quirks.md, 9).
    cpp = transpile(HEAD + (
        'length = input.int(14, "Length")\nlevels = array.new<float>(5, 0.0)\nplace = 0\n'
        "place := bar_index % 5\nlevels.set(place, ta.sma(close, length))\nfilled = 0\n"
        "for i = 0 to levels.size() - 1\n    filled += na(levels.get(i)) ? 0 : 1\nplot(filled)\n"))
    for name in ("length", "place", "filled"):
        assert re.search(rf"\bint(64_t)? {name} = 0;", cpp), name
    assert re.search(r"\bfor \(int(64_t)? i = ", cpp)


def test_a_color_that_can_be_na_stays_a_color():
    cpp = transpile(HEAD + "shade = close > open ? color.red : na\nisBare = na(shade)\n")
    assert re.search(r"\bint64_t shade\b", cpp)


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


def _answers(body, members=ANSWER_MEMBERS, libraries=None):
    """``members`` on three bars that open at 9, 10, 12 and close at 10, 12, 11.
    An order fills at the next open; the default size is 3."""
    cpp = transpile(
        '//@version=6\nstrategy("Sizes", initial_capital = 1000000, '
        "default_qty_type = strategy.fixed, default_qty_value = 3)\n" + body,
        libraries=libraries)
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
    # The call of ``f`` tells the type of ``v``, and so which method runs.
    pytest.param(f"method judge(int n) => {_signs('n')}\nf(v) => v.judge()\nseen = f({SIZE})\n",
                 id="method-of-a-parameter"),
    pytest.param(f"method judge(int n) => {_signs('n')}\nmethod judge(float n) => {_signs('n')}\n"
                 f"f(v) => v.judge()\nprice = f(close)\nseen = f({SIZE})\n",
                 id="one-of-two-methods-of-a-parameter"),
    pytest.param(f"method judge(int n) => {_signs('n')}\nf(v) =>\n    w = v\n    w.judge()\n"
                 f"seen = f({SIZE})\n", id="method-of-a-copy-of-a-parameter"),
    pytest.param(f"n = close > 0 ? {SIZE} : 0\nseen = {_signs('n')}\n", id="selected-arm"),
    pytest.param(f"shares = {SIZE}\nn = shares\nseen = {_signs('n')}\n", id="copy"),
])
def test_every_place_keeps_the_infinity(body):
    assert _answers(body, ("seen",)) == [(100111,), (1100000,), (100000,)]


THREE_PASSES = "    seen += 1\n    if seen == 3\n        break\n"


@pytest.mark.parametrize("body", [
    pytest.param(f"seen = 0\nfor i = 0 to {SIZE}\n{THREE_PASSES}", id="up"),
    pytest.param(f"seen = 0\nfor i = 0 to -{SIZE}\n{THREE_PASSES}", id="down"),
    # The end is worked out again before each pass. Such a loop runs only if something shows it.
    pytest.param(f"seen = 0\nfor i = 0 to {SIZE} - i\n{THREE_PASSES}plot(seen)\n",
                 id="reads-its-counter"),
    # From 10, 8 and 9: a start that can be infinite makes the counter a double.
    pytest.param(f"seen = 0\nfor i = math.floor(100 / close) to {SIZE}\n{THREE_PASSES}",
                 id="from-a-quotient"),
    pytest.param(f"passes() =>\n    made = 0\n    for i = 0 to {SIZE}\n        made += 1\n"
                 "        if made == 3\n            break\n    made\n"
                 "seen = request.security(syminfo.tickerid, timeframe.period, passes())\n",
                 id="in-a-request"),
])
def test_a_loop_to_an_infinite_end_goes_on_until_it_is_left(body):
    # The ends are infinity, 50 and 100, and each loop is left at its third pass.
    # expectation corrected: 0 passes to infinity -> 3, because TradingView's recording
    # (the rows below) goes on to the break, up and down.
    assert _answers(body, ("seen",)) == [(3,), (3,), (3,)]


@pytest.mark.parametrize("body", [
    pytest.param(f"seen = 0\nfor i = {SIZE} to 500\n{THREE_PASSES}", id="infinity"),
    pytest.param(f"seen = 0\nfor i = -{SIZE} to 5\n{THREE_PASSES}", id="minus-infinity"),
    # Its end is 3 at every pass, also beside an infinite counter.
    pytest.param(f"seen = 0\nfor i = {SIZE} to math.min(i, 3)\n{THREE_PASSES}plot(seen)\n",
                 id="end-reads-its-counter"),
    pytest.param(f"passes() =>\n    made = 0\n    for i = {SIZE} to 500\n        made += 1\n"
                 "        if made == 3\n            break\n    made\n"
                 "seen = request.security(syminfo.tickerid, timeframe.period, passes())\n",
                 id="in-a-request"),
])
def test_a_loop_from_an_infinite_start_goes_on_until_it_is_left(body):
    # The same three numbers and the same break.
    # expectation corrected: 0 passes from infinity -> 3, because TradingView's recording
    # (the rows below) goes on to the break from both infinities.
    assert _answers(body, ("seen",)) == [(3,), (3,), (3,)]


# Recorded on TradingView with a = math.floor(100 / (close - close)), which is infinite,
# and u = int(na): how many passes a loop makes that is left at its sixth, and its counter
# in the last one as a text, which is NaN for either infinity. The one below 0 is marked.
@pytest.mark.parametrize("header, passes, counter", [
    ("0 to a", 6, "5"), ("0 to math.max(0, a)", 6, "5"), ("0 to -a", 6, "below 0: -5"),
    ("a to 5", 6, "NaN"), ("-a to 5", 6, "below 0: NaN"), ("-a to a", 6, "below 0: NaN"),
    ("a to -a", 6, "NaN"),
    ("0 to 5 by a", 1, "0"), ("3 to 5 by a", 1, "3"), ("5 to 3 by a", 1, "5"),
    ("0 to a by a", 1, "0"), ("0 to 5 by u", 1, "0"), ("5 to 0 by u", 1, "5"),
    ("a to a", 0, ""), ("0 to u", 0, ""), ("u to 5", 0, ""),
])
def test_an_infinite_or_missing_number_in_a_loops_head_makes_the_recorded_passes(
        header, passes, counter):
    assert _answers(f"""int a = math.floor(100 / (close - close))
int u = int(na)
int seen = 0
string last = ""
for i = {header}
    seen += 1
    last := (i < 0 ? "below 0: " : "") + str.tostring(i)
    if seen >= 6
        break
bool as_recorded = last == "{counter}"
""", ("seen", "as_recorded")) == [(passes, 1)] * 3


@pytest.mark.parametrize("end", ["100 / (close - close)", "-100 / (close - close)"],
                         ids=["up", "down"])
def test_a_loop_to_an_infinite_end_that_nothing_leaves_runs_out_of_time(end):
    # Three lines stand before ``seen``, so the loop is line 5. The limit stops it there.
    cpp = transpile(f"""{HEAD}seen = 0
for i = 0 to {end}
    seen += 1
plot(seen)
""", loop_timeout_ms=5)
    with pytest.raises(AssertionError, match=r"Error on bar 0: Pine line 5: .*\b5 ms\b"):
        run_emitted_tu(cpp, per_bar_driver(("seen",), closes=(10,)), opt="-O2",
                       label="a loop without an end")


@pytest.mark.parametrize("header", ["0 to last", "last to 200", "int(last) to 200"],
                         ids=["end", "start", "cast-start"])
def test_a_version_5_librarys_loop_makes_no_pass_with_an_infinite_bound(header):
    # Infinity, 50 and 100 again. Such a loop cuts its start and its end to whole numbers
    # first, and an infinity is none. That is what version 1.16.0 does; it is not recorded.
    library = f"""//@version=5
library("Walk")
export passes(float last) =>
    int made = 0
    for i = {header}
        made += 1
        if made == 3
            break
    made
"""
    assert _answers(
        f"import examples/Walk/1 as W\nseen = W.passes({SIZE})\n", ("seen",),
        {"examples/Walk/1": library}) == [(0,), (3,), (3,)]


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
    # A float reads the same (recorded). Each written call keeps the history of
    # its arguments, and that of a script variable its function reads.
    pytest.param(f"shares = {SIZE}\nearlier(int v) => v[1]\nn = earlier(shares)\n"
                 f"seen = {_signs('n')}\n", id="parameter"),
    pytest.param("ratio = 100 / (close - 10)\nearlier(float v) => v[1]\nn = earlier(ratio)\n"
                 f"seen = {_signs('n')}\n", id="float-parameter"),
    pytest.param(f"shares = {SIZE}\nmethod earlier(int v) => v[1]\nn = shares.earlier()\n"
                 f"seen = {_signs('n')}\n", id="method"),
    pytest.param("method earlier(int v) => v[1]\nmethod earlier(float v) => v[1]\nf(v) => v.earlier()\n"
                 f"price = f(close)\nn = f({SIZE})\nseen = {_signs('n')}\n",
                 id="one-of-two-methods-of-a-parameter"),
    pytest.param(f"shares = {SIZE}\nearlier(int v) =>\n    int kept = v\n    kept[1]\n"
                 f"n = earlier(shares)\nseen = {_signs('n')}\n", id="copy-of-a-parameter"),
    pytest.param(f"shares = {SIZE}\nearlier() => shares[1]\nn = earlier()\nseen = {_signs('n')}\n",
                 id="script-variable-in-a-function"),
    # Here a requested function reads the history of its parameter.
    pytest.param("ratio = 100 / (close - 10)\nearlier(float v) => v[1]\n"
                 "n = request.security(syminfo.tickerid, timeframe.period, earlier(ratio))\n"
                 f"seen = {_signs('n')}\n", id="float-parameter-in-a-request"),
    pytest.param(f"shares = {SIZE}\nearlier(int v) => v[1]\n"
                 "n = request.security(syminfo.tickerid, timeframe.period, earlier(shares))\n"
                 f"seen = {_signs('n')}\n", id="parameter-in-a-request"),
    # A ``var`` array keeps it for the next bar (recorded), and so does the past
    # of an array (derived).
    pytest.param(f"var sizes = array.new<int>(1)\nn = sizes.get(0)\nsizes.set(0, {SIZE})\n"
                 f"seen = {_signs('n')}\n", id="var-array"),
    pytest.param(f"sizes = array.from({SIZE})\nn = bar_index > 0 ? (sizes[1]).get(0) : int(na)\n"
                 f"seen = {_signs('n')}\n", id="array"),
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
    pytest.param("method both(int v) => [v, 1]\nf(v) =>\n    [part, one] = v.both()\n    part\n"
                 "part = f(n)\n", id="method-of-a-parameter"),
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


# Recorded on TradingView: an element of an array, a map or a matrix keeps the
# infinity, the key of a map too, and so does the name that ``for ... in``
# gives it.
@pytest.mark.parametrize("body", [
    pytest.param(f"sizes = array.from({SIZE})\nseen = {_signs('array.get(sizes, 0)')}\n", id="array-from"),
    pytest.param(f"sizes = array.new<int>(2, 0)\narray.set(sizes, 1, {SIZE})\n"
                 f"seen = {_signs('array.get(sizes, 1)')}\n", id="array-set"),
    pytest.param(f'sizes = map.new<string, int>()\nmap.put(sizes, "a", {SIZE})\nseen = '
                 + _signs('map.get(sizes, "a")') + "\n", id="map"),
    pytest.param(f"sizes = matrix.new<int>(1, 1, {SIZE})\nseen = {_signs('matrix.get(sizes, 0, 0)')}\n",
                 id="matrix"),
    pytest.param(f"sizes = array.from({SIZE})\nn = 0\nfor size in sizes\n    n := size\n"
                 f"seen = {_signs('n')}\n", id="for-in"),
    pytest.param(f"counts = map.new<int, int>()\nmap.put(counts, {SIZE}, 7)\nn = 0\n"
                 f"for size in map.keys(counts)\n    n := size\nseen = {_signs('n')}\n", id="map-keys"),
    pytest.param(f"counts = map.new<int, int>()\nmap.put(counts, {SIZE}, 7)\nn = 0\n"
                 f"for [size, count] in counts\n    n := size\nseen = {_signs('n')}\n", id="map-pairs"),
    # Recorded for the function itself: the most frequent number can be infinite.
    pytest.param(f"sizes = array.from({SIZE})\nint n = sizes.mode()\nseen = {_signs('n')}\n", id="mode"),
    # Derived from these: an array in an object, one that a request makes, and
    # a function that takes an array of whole numbers and one of prices.
    pytest.param(f"type Plan\n    array<int> sizes\nplan = Plan.new(array.from({SIZE}))\n"
                 f"seen = {_signs('plan.sizes.get(0)')}\n", id="array-in-an-object"),
    pytest.param(f"sizeOf() =>\n    sizes = array.from({SIZE}, 1)\n    sizes.get(0)\n"
                 "n = request.security(syminfo.tickerid, timeframe.period, sizeOf())\n"
                 f"seen = {_signs('n')}\n", id="array-in-a-request"),
    pytest.param("lastOf(values) =>\n    kept = values.get(0)\n    for value in values\n"
                 f"        kept := value\n    kept\nsizes = array.from({SIZE})\n"
                 "prices = array.from(close + 0.25)\nn = lastOf(sizes)\nprice = lastOf(prices)\n"
                 f"seen = {_signs('n')} + (price == close + 0.25 ? 0 : 5)\n", id="arrays-of-two-types"),
])
def test_an_element_keeps_the_infinity(body):
    assert _answers(body, ("seen",)) == [(100111,), (1100000,), (100000,)]


def test_an_infinite_key_of_a_map_is_not_the_key_of_na():
    # Recorded on TradingView: two entries, 7 under the infinity and 8 under na.
    body = (f"n = {SIZE}\nint missing = na\ncounts = map.new<int, int>()\nmap.put(counts, n, 7)\n"
            "map.put(counts, missing, 8)\nseen = map.size(counts) * 100"
            " + map.get(counts, n) * 10 + map.get(counts, missing)\n")
    assert _answers(body, ("seen",)) == [(278,)] * 3


@pytest.mark.parametrize("value, printed", [
    # Derived from the recorded elements: 100 / (10 - 10) is infinite and
    # 100 / (12 - 10) = 50, alone and as the first part of a tuple.
    pytest.param(SIZE, ["inf", "inf", "50", "50"], id="infinity"),
    # 10 / 4 = 2.5 and 12 / 4 = 3. A whole number keeps its fraction (recorded
    # for a variable).
    pytest.param("math.floor(close) / 4", ["2.5", "2.5", "3", "3"], id="fraction"),
])
def test_a_lower_timeframe_fills_its_arrays_with_the_number(value, printed):
    cpp = transpile(HEAD + (
        f'sizes = request.security_lower_tf(syminfo.tickerid, "1", {value})\n'
        f'[parts, ones] = request.security_lower_tf(syminfo.tickerid, "1", [{value}, 1])\n'
        "plot(sizes.size() + parts.size())\n"))
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    strategy.configure_security_evaluators();
    for (double price : {10.0, 12.0}) {
        const pineforge::Bar bar{price, price, price, price, 1.0, 1704067200000LL};
        for (int request : {0, 1}) strategy.evaluate_security(request, bar, true);
        std::cout << strategy._req_sec_lower_tf_0.back() << ' '
                  << std::get<0>(strategy._req_sec_lower_tf_1).back() << ' ';
    }
}
"""
    assert run_emitted_tu(cpp, driver, opt="-O2", label="lower timeframe").split() == printed


def test_a_color_is_no_whole_number_of_an_array():
    # The whole numbers stand in an array of doubles, the color does not.
    cpp = transpile(HEAD + "sizes = array.from(math.floor(100 / z))\nshades = array.from(color.red)\n"
                           "plot(sizes.get(0), color = shades.get(0))\n")
    assert "std::vector<double> sizes" in cpp
    assert "std::vector<int64_t> shades" in cpp


# A float takes the infinity of a whole number, and a request keeps it in a
# local of the function it calls (recorded on TradingView). All are above 0.
@pytest.mark.parametrize("body", [
    pytest.param("shares = math.floor(100 / (close - close))\nfloat copied = shares\n"
                 "seen = copied > 0 ? 1 : 0\n", id="float"),
    # The same for an ``int(...)`` written straight to a float: to a variable, a
    # field and a parameter, and as a result of a function that gives floats.
    pytest.param("float copied = int(100 / (close - close))\nseen = copied > 0 and na(copied) ? 1 : 0\n",
                 id="int-to-a-float"),
    pytest.param("type Plan\n    float size\nplan = Plan.new(int(100 / (close - close)))\n"
                 "seen = plan.size > 0 and na(plan.size) ? 1 : 0\n", id="int-to-a-float-field"),
    pytest.param("judge(float v) => v > 0 and na(v) ? 1 : 0\nseen = judge(int(100 / (close - close)))\n",
                 id="int-to-a-float-parameter"),
    pytest.param("pick(float v) =>\n    if v < 0\n        v\n    else\n        int(100 / (close - close))\n"
                 "n = pick(close)\nseen = n > 0 and na(n) ? 1 : 0\n", id="int-to-a-float-result"),
    pytest.param("f() =>\n    n = math.floor(100 / (close - close))\n    n > 0 and na(n) ? 1 : 0\n"
                 "seen = request.security(syminfo.tickerid, timeframe.period, f())\n", id="request"),
    # A function there reads the number and its past. On bar 0 the past is missing.
    pytest.param("judge(int v) => na(v[1]) and v + 1 > 0 ? 1 : 0\nshares = math.floor(100 / (close - close))\n"
                 "seen = request.security(syminfo.tickerid, timeframe.period, judge(shares))\n",
                 id="number-and-past-in-a-request"),
])
def test_the_infinity_is_handed_on(body):
    assert _answers(body, ("seen",)) == [(1,)] * 3


# A reader that needs a whole number of C++ takes an infinity for na, as version
# 1.16.0 does; TradingView's answers are not recorded. The number is infinite on
# bar 0 alone, and there its reader gives what it gives for na (1). On the other
# bars it gives what it gives for the number itself (2). 1720000000000 is a time
# in 2024.
@pytest.mark.parametrize("number, reader", [
    pytest.param("1720000000000", "year({})", id="part-of-a-time"),
    pytest.param("1720000000000", 'str.format_time({}, "yyyy")', id="written-time"),
    # 1 is the second "a", na the first one.
    pytest.param("1", 'str.replace("aba", "a", "z", {})', id="occurrence"),
    pytest.param("1", "color.r(color.rgb({}, 0, 0))", id="channel"),
    pytest.param("1", "nz(line.get_x1(line.new({}, close, bar_index, close)), -1)", id="coordinate"),
])
def test_a_reader_takes_an_infinity_for_a_missing_number(number, reader):
    body = (f"n = int({number} / (close == 10 ? 0 : 1))\nint none = na\n"
            f"given = {reader.format('n')}\nmissing = {reader.format('none')}\n"
            f"plain = {reader.format(number)}\n"
            "seen = given == missing ? 1 : given == plain ? 2 : 0\n")
    assert _answers(body, ("seen",)) == [(1,), (2,), (2,)]


# The same for a number that only the engine reads.
@pytest.mark.parametrize("call, read_by", [
    pytest.param('time("60", bars_back = n)', "pine_time_offset(", id="bars-back"),
    pytest.param("matrix.pow(grid, n)", "grid.pow(", id="power-of-a-matrix"),
])
def test_the_engine_gets_na_for_an_infinite_number(call, read_by):
    cpp = transpile(HEAD + f"grid = matrix.new<float>(2, 2, 1)\nn = int(10 / z)\nseen = {call}\n")
    lines = [line for line in cpp.splitlines() if read_by in line]
    assert lines
    assert all(re.search(r"!std::isfinite\(\w+\) \? na<int>\(\)", line) for line in lines), lines


# 10 * 1e308 leaves the range of a double. Such an infinity isn't known before
# the run, so int() makes a whole number of it: na, as in version 1.16.0. On
# TradingView na() is true for an infinite whole number, too (recorded).
def test_an_overflow_that_becomes_a_whole_number_is_missing():
    body = "seen = na(int(close * (close == 10 ? 1e308 : 1.0))) ? 1 : 0\n"
    assert _answers(body, ("seen",)) == [(1,), (0,), (0,)]


def test_an_update_of_a_field_reads_the_number_like_a_difference():
    # As for a variable: the infinity stays, then 50 - 1 = 49 and 100 - 1 = 99.
    body = (f"type Plan\n    int size\nplan = Plan.new({SIZE})\nplan.size -= 1\n"
            "isMissing = na(plan.size) ? 1 : 0\nreplaced = nz(plan.size, -1)\n"
            "isAbove = plan.size > 0 ? 1 : 0\n")
    assert _answers(body, ("isMissing", "replaced", "isAbove")) == [
        (1, -1, 1), (0, 49, 1), (0, 99, 1),
    ]


# nz gives its replacement as it is, a missing one too. x is missing on bars 0
# and 1 and is 11, 100 and 11 on bar 2; m is missing on bar 0. int(na) keeps m in
# an integer of the C++, a bare na would make it a double. An order of a missing
# size takes the default size, 3.
MISSING_ON_BAR_0 = "int m = close == 10 ? int(na) : 50\n"


@pytest.mark.parametrize("source", [
    pytest.param("float x = close == 11 ? close : na", id="float"),
    pytest.param("int x = math.floor(100 / (close == 11 ? 1.0 : 0.0))", id="infinite-whole-number"),
    pytest.param("int x = close == 11 ? int(close) : int(na)", id="whole-number-of-64-bits"),
])
def test_a_missing_replacement_stays_missing(source):
    body = (f"{source}\n{MISSING_ON_BAR_0}seen = {_signs('nz(x, m)')}\n"
            'if bar_index == 0\n    strategy.entry("L", strategy.long, qty = nz(x, m))\n'
            "heldSize = strategy.position_size\n")
    assert _answers(body, ("seen", "heldSize")) == [(111, 0), (1100000, 3), (100000, 3)]


def test_a_request_gives_the_replacement_of_the_chart():
    # The chart keeps the function's result in an integer, the request in a
    # double. x is missing on bars 0 and 1 and is 5 on bar 2.
    body = (f"pick() => close == 11 ? 5 : na\nint x = pick()\n{MISSING_ON_BAR_0}"
            f"seen = {_signs('nz(x, m)')}\n"
            "n = request.security(syminfo.tickerid, timeframe.period, nz(x, m))\n"
            f"asked = {_signs('n')}\n")
    assert _answers(body, ("seen", "asked")) == [(111, 111), (1100000, 1100000), (100000, 100000)]


# A number that is missing stays missing where the script also reads the past
# of its variable. x is missing on bars 0 and 1 and is 5 on bar 2: 5 + 45 = 50.
FIVE_ON_BAR_2 = "x = close == 11 ? 5 : na"


@pytest.mark.parametrize("body", [
    pytest.param(f"{FIVE_ON_BAR_2}\nbefore = x[1]\nseen = {_signs('(x + 45)')}\n", id="script"),
    pytest.param(f"int {FIVE_ON_BAR_2}\nbefore = x[1]\nseen = {_signs('(x + 45)')}\n", id="declared"),
    pytest.param(f"f() =>\n    {FIVE_ON_BAR_2}\n    before = x[1]\n    {_signs('(x + 45)')}\n"
                 "seen = f()\n", id="function-local"),
    pytest.param(f"f() =>\n    {FIVE_ON_BAR_2}\n    before = x[1]\n    x += 45\n    {_signs('x')}\n"
                 "seen = f()\n", id="update"),
    # The script has an x too, so the past of the loop's variable has its own name.
    pytest.param(f"seen = 0\nfor i = 0 to 0\n    {FIVE_ON_BAR_2}\n    before = x[1]\n"
                 f"    seen := {_signs('(x + 45)')}\nx = close\n", id="loop"),
    pytest.param(f"{FIVE_ON_BAR_2}\nbefore = x[1]\nfloat y = x\nseen = {_signs('(y + 45)')}\n",
                 id="float"),
    pytest.param(f"{FIVE_ON_BAR_2}\nbefore = x[1]\nfloat y = na\nseen = {_signs('(nz(y, x) + 45)')}\n",
                 id="replacement"),
    pytest.param(f"{FIVE_ON_BAR_2}\nbefore = x[1]\nkept = array.new<int>(0)\nkept.push(x + 45)\n"
                 f"seen = {_signs('kept.last()')}\n", id="element"),
    pytest.param(f"int {FIVE_ON_BAR_2}\nbefore = x[1]\nkept = array.new<int>(0)\nkept.push(x)\n"
                 f"seen = {_signs('(kept.last() + 45)')}\n", id="copied-element"),
    # The first bar that closes at 11 is bar 2, 0 bars ago: 0 + 50 = 50.
    pytest.param(f"int x = ta.barssince(close == 11)\nbefore = x[1]\nseen = {_signs('(x + 50)')}\n",
                 id="counted-bars"),
    pytest.param("f() =>\n    int x = ta.barssince(close == 11)\n    before = x[1]\n"
                 f"    {_signs('(x + 50)')}\nseen = f()\n", id="counted-bars-in-a-function"),
])
def test_a_missing_number_stays_missing_beside_its_past(body):
    assert _answers(body, ("seen",)) == [(111,), (111,), (1100000,)]


def test_a_present_number_needs_no_check_beside_its_past():
    cpp = transpile(HEAD + "n = bar_index - 5\nbefore = n[1]\nm = n + 1\n")
    assert "(n[0] + 1)" in cpp


# na + 1 is na, so what starts missing is missing on bars 0 and 1. Bar 2 closes
# at 11 and sets it to 5: 5 + 45 = 50.
COUNTED = "x := close == 11 ? 5 : x + 1"
FIVE_OR_NONE = "int x = close == 11 ? 5 : int(na)"
UNTIL_BAR_2 = [(111,), (111,), (1100000,)]


@pytest.mark.parametrize("body, expected", [
    pytest.param(f"var int x = na\n{COUNTED}\nseen = {_signs('(x + 45)')}\n", UNTIL_BAR_2, id="counter"),
    pytest.param(f"var x = int(na)\n{COUNTED}\nseen = {_signs('(x + 45)')}\n", UNTIL_BAR_2,
                 id="untyped-counter"),
    pytest.param(f"f() =>\n    var int x = na\n    {COUNTED}\n    {_signs('(x + 45)')}\nseen = f()\n",
                 UNTIL_BAR_2, id="counter-in-a-function"),
    pytest.param(f"{FIVE_OR_NONE}\nkept = array.new<int>(0)\nkept.push(close == 11 ? 5 : x + 1)\n"
                 f"seen = {_signs('(kept.last() + 45)')}\n", UNTIL_BAR_2, id="element"),
    # Bars 0 and 1 choose the missing number that stands beside the sum.
    pytest.param(f"{FIVE_OR_NONE}\nfloat y = close == 11 ? x + 45 : x\nseen = {_signs('y')}\n",
                 UNTIL_BAR_2, id="beside-a-sum"),
    pytest.param(f"{FIVE_OR_NONE}\ny = request.security(syminfo.tickerid, timeframe.period, "
                 f"close == 11 ? x + 45 : x)\nseen = {_signs('y')}\n", UNTIL_BAR_2,
                 id="beside-a-sum-in-a-request"),
    # The rounded number beside it is a double: 11 + 39 = 50.
    pytest.param(f"{FIVE_OR_NONE}\nfloat y = close == 11 ? math.round(close) : -x\n"
                 f"seen = {_signs('(y + 39)')}\n", UNTIL_BAR_2, id="beside-a-rounded-number"),
    pytest.param(f"{FIVE_OR_NONE}\nfloat y = switch\n    close == 11 => math.round(close)\n    => -x\n"
                 f"seen = {_signs('(y + 39)')}\n", UNTIL_BAR_2, id="beside-a-rounded-number-in-a-switch"),
    # 44 + 1 = 45 and 45 + 1 = 46; then it is set to 5.
    pytest.param(f"var int x = 44\n{COUNTED}\nseen = x\n", [(45,), (46,), (5,)], id="present"),
])
def test_a_choice_with_a_sum_keeps_a_missing_number(body, expected):
    assert _answers(body, ("seen",)) == expected


# m and x are missing on bar 0, the one that closes at 10, and 50 after it. m has
# 32 bits in the C++ and x has 64, because the script reads its past.
BOTH_MISSING_ON_BAR_0 = f"{MISSING_ON_BAR_0}int x = close == 10 ? na : 50\nbefore = x[1]\n"
FROM_BAR_1 = [(111,), (1100000,), (1100000,)]


@pytest.mark.parametrize("body, expected", [
    pytest.param(f"float y = close == 10 ? m : nz(m)\nseen = {_signs('y')}\n", FROM_BAR_1,
                 id="32-bits"),
    pytest.param(f"float y = close == 10 ? x : nz(m)\nseen = {_signs('y')}\n", FROM_BAR_1,
                 id="64-bits"),
    pytest.param(f"float y = close == 10 ? m : nz(x)\nseen = {_signs('y')}\n", FROM_BAR_1,
                 id="32-bits-beside-64"),
    pytest.param(f"float y = close == 10 ? x : nz(x)\nseen = {_signs('y')}\n", FROM_BAR_1,
                 id="64-bits-beside-64"),
    pytest.param(f"float y = close == 10 ? m : nz(x, 5)\nseen = {_signs('y')}\n", FROM_BAR_1,
                 id="with-a-replacement"),
    # x is missing on bar 0 and so is its replacement.
    pytest.param(f"float y = close == 10 ? nz(x, m) : nz(m)\nseen = {_signs('y')}\n", FROM_BAR_1,
                 id="with-a-missing-replacement"),
    pytest.param(f"int y = close == 10 ? x : nz(x)\nseen = {_signs('y')}\n", FROM_BAR_1,
                 id="kept-as-an-integer"),
    # 50 + 1 - 1 = 50.
    pytest.param(f"float y = close == 10 ? m : nz(x) + 1\nseen = {_signs('(y - 1)')}\n", FROM_BAR_1,
                 id="sum"),
    # Bar 1 closes at 12 and bar 2 at 11.
    pytest.param(f"float y = close == 10 ? m : close == 12 ? nz(x) : 50\nseen = {_signs('y')}\n",
                 FROM_BAR_1, id="chain"),
    pytest.param(f"pick(int v) => close == 10 ? v : nz(v)\ny = pick(m)\nseen = {_signs('y')}\n",
                 FROM_BAR_1, id="function"),
    pytest.param("y = request.security(syminfo.tickerid, timeframe.period, close == 10 ? m : nz(x))\n"
                 f"seen = {_signs('y')}\n", FROM_BAR_1, id="request"),
    # Nothing is missing here. Bars 0 and 1 close above their open and give 0,
    # bar 2 does not: 0 + 1 = 1.
    pytest.param("var int n = 0\nn := close > open ? 0 : nz(n[1]) + 1\nseen = n\n",
                 [(0,), (0,), (1,)], id="present"),
])
def test_a_choice_beside_nz_keeps_a_missing_number(body, expected):
    assert _answers(BOTH_MISSING_ON_BAR_0 + body, ("seen",)) == expected


# m is missing on bar 0 and 50 after it. A number that can be missing is na for
# whoever takes it.
@pytest.mark.parametrize("body, expected", [
    # Bar 1 closes at 12 and takes the other arm, which is missing there. Bar 2
    # closes at 11: 50.
    pytest.param("kept = close == 11 ? 50 : na\nfloat y = close == 10 ? m : kept\n"
                 f"seen = {_signs('y')}\n", UNTIL_BAR_2, id="beside-a-float"),
    pytest.param("float y = close == 10 ? m : last_bar_time\nseen = na(y) ? 1 : 0\n",
                 [(1,), (0,), (0,)], id="beside-a-time"),
    # close[1] is missing on bar 0, then 10 and 12.
    pytest.param("pick(v) => nz(close[1], v)\n"
                 "y = request.security(syminfo.tickerid, timeframe.period, pick(m))\n"
                 f"seen = {_signs('y')}\n", [(111,), (100000,), (100000,)], id="parameter-in-a-request"),
    # A method that reads the past takes the buffer of x itself, a double like
    # that of its parameter. 50 + 1 - 1 = 50.
    pytest.param("method before(int n) => n[1]\nint x = m\nx += 1\nearlier = x.before()\n"
                 f"seen = {_signs('(x - 1)')}\n", FROM_BAR_1, id="update-beside-a-method"),
    # Its value one bar earlier: there is none on bar 0, and on bar 1 it is na.
    pytest.param(f"earlier(int v) => v[1]\nn = earlier(m)\nseen = {_signs('n')}\n", UNTIL_BAR_2,
                 id="past-of-a-parameter"),
    # Recorded on TradingView: get and remove at a missing index, and get at a
    # missing row, give na. m - 50 is na on bar 0, then 0: 5 + 45 = 50.
    pytest.param(f"sizes = array.from(5, 6)\nseen = {_signs('(sizes.get(m - 50) + 45)')}\n",
                 FROM_BAR_1, id="element-at-a-missing-index"),
    pytest.param("sizes = array.from(5, 6)\nx = sizes.remove(index = m - 50)\n"
                 f"seen = {_signs('(x + 45)')}\n", FROM_BAR_1, id="removed-at-a-missing-index"),
    pytest.param(f"sizes = matrix.new<int>(1, 1, 5)\nseen = {_signs('(sizes.get(m - 50, 0) + 45)')}\n",
                 FROM_BAR_1, id="element-of-a-missing-row"),
    pytest.param("sizeOf() =>\n    sizes = array.from(5, 6)\n    sizes.get(m - 50) + 45\n"
                 "y = request.security(syminfo.tickerid, timeframe.period, sizeOf())\n"
                 f"seen = {_signs('y')}\n", FROM_BAR_1, id="element-in-a-request"),
    # A loop to na makes no pass. n is 1, 2 and 3 and its past is na, 1 and 2:
    # from int(9 / 2) = 4 down to 1 are 4 passes, from 9 / 3 = 3 down to 2 are 2.
    pytest.param("passes(int n) =>\n    made = 0\n    for i = int(9 / n) to n[1]\n        made += 1\n"
                 "    made\nseen = request.security(syminfo.tickerid, timeframe.period, "
                 "passes(bar_index + 1))\n", [(0,), (4,), (2,)], id="end-of-a-loop-in-a-request"),
])
def test_a_missing_number_is_na_for_every_reader(body, expected):
    assert _answers(MISSING_ON_BAR_0 + body, ("seen",)) == expected


# These can be infinite and are not: their values must not move.
@pytest.mark.parametrize("body, members, expected", [
    # 2 * floor(100 / 10) = 20, 2 * 8 = 16 and 2 * 9 = 18. The price keeps its
    # fraction: 2 * 10.25 = 20.5, 2 * 12.25 = 24.5 and 2 * 11.25 = 22.5.
    pytest.param("twice(x) => x * 2\nwhole = twice(math.floor(100 / close))\n"
                 "price = twice(close + 0.25)\n", ("whole", "price"),
                 [(20, 20.5), (16, 24.5), (18, 22.5)], id="whole-number-and-price"),
    # The same by two methods, of which the call of ``f`` tells the one that runs.
    pytest.param("method twice(int x) => x * 2\nmethod twice(float x) => x * 2\nf(v) => v.twice()\n"
                 "whole = f(math.floor(100 / close))\nprice = f(close + 0.25)\n", ("whole", "price"),
                 [(20, 20.5), (16, 24.5), (18, 22.5)], id="one-of-two-methods-of-a-parameter"),
    # int(100 / 10) = 10, int(100 / 12 = 8.33) = 8 and int(100 / 11 = 9.09) = 9.
    # The float that takes them has a fraction again after a division.
    pytest.param("float whole = int(100 / close)\nquarter = whole / 4\n", ("whole", "quarter"),
                 [(10, 2.5), (8, 2), (9, 2.25)], id="int-to-a-float"),
    # 9000000, 4500000 and 3000000 times 1000: each passes 2147483647.
    pytest.param("n = int(9000000 / (bar_index + 1))\nproduct = n * 1000\n", ("product",),
                 [(9000000000,), (4500000000,), (3000000000,)], id="product-past-32-bits"),
    # One place takes a whole number or a price. The price keeps its fraction:
    # floor(100 / 10) = 10, then 12.25 and 11.25.
    pytest.param("f() => [math.floor(100 / close), 1]\n[part, one] = if bar_index == 0\n    f()\n"
                 "else\n    [close + 0.25, 1]\ncopied = part\n", ("copied",),
                 [(10,), (12.25,), (11.25,)], id="tuple-of-a-whole-number-or-a-price"),
    # A collection beside an infinite one. 3 1 2 becomes 7 9 3 1 2 5; 5, 7 and 9
    # go again. The smallest of 3 1 2 stands at 1, then 2, then 0. Sorted, place
    # times number is 0, 2 and 6. Two eights are 16.
    pytest.param(f"kept = array.from({SIZE})\ncounts = array.from(3, 1, 2)\ncounts.push(5)\n"
                 "counts.unshift(4)\ncounts.insert(1, 9)\ncounts.set(0, 7)\ntail = counts.pop()\n"
                 "head = counts.shift()\ngone = counts.remove(0)\nplaces = counts.sort_indices()\n"
                 "ranks = places.get(0) * 100 + places.get(1) * 10 + places.get(2)\ncounts.sort()\n"
                 "total = 0\nfor [place, count] in counts\n    total := total * 10 + place * count\n"
                 'isText = counts.join("/") == "1/2/3" ? 1 : 0\nblank = array.new<int>(2)\n'
                 "isBlank = na(blank.get(1)) ? 1 : 0\nblank.fill(8)\nfilled = blank.sum()\n",
                 ("tail", "head", "gone", "ranks", "total", "isText", "isBlank", "filled"),
                 [(5, 7, 9, 120, 26, 1, 1, 16)] * 3, id="array"),
    # 41 takes the place of 40: 7 * 41 + 8 * 50 = 687. The keys are 7 and 8.
    pytest.param(f"kept = map.new<int, int>()\nkept.put(0, {SIZE})\nages = map.new<int, int>()\n"
                 "isNew = na(ages.put(7, 40)) ? 1 : 0\nearlier = ages.put(7, 41)\nages.put(8, 50)\n"
                 "total = 0\nfor [key, age] in ages\n    total += key * age\nnames = ages.keys()\n"
                 "both = names.get(0) * 10 + names.get(1)\ngone = ages.remove(8)\n"
                 "rest = array.sum(ages.values())\n",
                 ("isNew", "earlier", "total", "both", "gone", "rest"),
                 [(1, 40, 687, 78, 50, 41)] * 3, id="map"),
    # 1 5, 1 1 and 6 7: twice the 7 is 14, 6 * 1 + 7 * 10 = 76, and the first
    # numbers of the rows add up to 8.
    pytest.param(f"kept = matrix.new<int>(1, 1, {SIZE})\ngrid = matrix.new<int>(2, 2, 1)\n"
                 "grid.set(0, 1, 5)\ngrid.add_row(2, array.from(6, 7))\ncells = grid.row(2)\n"
                 "corner = cells.get(1)\ntwice = matrix.mult(grid, 2)\ndoubled = twice.get(2, 1)\n"
                 "products = matrix.mult(grid, array.from(1, 10))\nproduct = products.get(2)\n"
                 "heads = 0\nfor numbers in grid\n    heads += numbers.get(0)\n",
                 ("corner", "doubled", "product", "heads"), [(7, 14, 76, 8)] * 3, id="matrix"),
    # Up from floor(100 / close) = 10, 8 and 9 to 12: 10 + 11 + 12 = 33, then 50
    # and 42. Down from 12 by floor(50 / close) = 5, 4 and 4: 12 + 7 + 2 = 21,
    # then 12 + 8 + 4 + 0 = 24. Down from 5, 3 and 4 to 2.5: 5 + 4 + 3 = 12, then
    # 3 and 4 + 3 = 7. The end isn't cut: recorded on TradingView, a loop from
    # 4 / 2 to 0.5 counts 2 and 1. The numbers of an array from place 2, 1 and 1 down.
    pytest.param("numbers = array.from(1, 2, 3)\nup = 0\nfor i = math.floor(100 / close) to 12\n"
                 "    up += i\ndown = 0\nfor i = 12 to 0 by math.floor(50 / close)\n    down += i\n"
                 "cut = 0\nfor i = math.floor(100 / close) - 5 to 2.5\n    cut += i\n"
                 "digits = 0\nfor i = math.floor(30 / close) - 1 to 0\n"
                 "    digits := digits * 10 + numbers.get(i)\n", ("up", "down", "cut", "digits"),
                 [(33, 21, 12, 321), (50, 24, 3, 21), (42, 24, 7, 21)], id="loop"),
])
def test_finite_numbers_keep_their_values(body, members, expected):
    assert _answers(body, members) == expected


def test_a_fixed_divisor_leaves_every_place_as_it_is():
    # close / 5 is never infinite or missing: nothing is stored as a double for
    # it. What a map gives for a key can be missing, so nothing takes that here.
    cpp = transpile(HEAD + (
        "type Plan\n    int size = 0\nfifth(v) =>\n    n = math.floor(v / 5)\n    n\n"
        "var int kept = 0\nkept := math.floor(close / 5)\nplan = Plan.new(int(close / 5))\n"
        "plan.size := fifth(close)\nshares = close > open ? math.ceil(close / 5) : kept\n"
        "sizes = array.from(math.floor(close / 5))\nages = map.new<string, int>()\n"
        'ages.put("a", math.floor(close / 5))\ngrid = matrix.new<int>(1, 1, math.floor(close / 5))\n'
        "counts = map.new<int, int>()\ncounts.put(math.floor(close / 5), 1)\n"
        "for size in sizes\n    kept := math.max(size, grid.get(0, 0), ages.size(), counts.size())\n"
        "for i = math.floor(close / 5) to 9 by int(close / 5)\n    kept := i\n"
        "isUp = shares[1] > plan.size\n"))
    for name in ("size", "kept", "sizes", "ages", "grid", "counts", "i"):
        types = re.findall(rf"([\w:<>, ]+) {name}(?: =|;)", cpp)
        assert re.search(r"\bint(64_t)?\b", " ".join(types)), name
        assert "double" not in " ".join(types), name
    # expectation corrected: int64_t -> double, because the past of a name without a written
    # type that begins with a rounded number was held so before this list of names, too.
    assert "Series<double> shares" in cpp
