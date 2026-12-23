"""A call moves when it is reached, wherever it is written.

TradingView brings an indicator forward on the bars that reach its call: behind
``and``, ``or`` or ``?:``, in a block, in a function, in a loop. Its sums, counters
and windows take one value for each of those bars, and ``source[i]`` goes by the
chart's bars. Which of the two a function works with is the business of its class
in the engine, so the C++ names the same class and takes the same step at every
place. The place decides one thing only: a call that a bar can skip isn't worked
out before the run. A variable such as ``ta.obv`` is no call. It moves on every
bar, wherever the script reads it. Only ``ta.accdist`` and ``ta.vwap`` go on with
the calls of a function that reads them.

The scripts in ``fixtures/call_memory`` asked TradingView for 15 functions in 18
places and for 54 values of calls that some bars skip, each beside references in
the same script. ``test_marked_calls.py`` has the calls with a history mark, and
``test_ta_loop_one_sample_per_bar.py`` the calls that a loop repeats.
"""

from __future__ import annotations

import math
import re

import pytest

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu
from tests._order_comments import differing_places, order_comments, recorded_comments

# The gate is open on bars 1, 4, 7 and so on.
HEADER = """\
//@version=6
strategy("Places of a call")
bool gate = bar_index % 3 == 1
float x = na
"""
NA = math.nan


@pytest.mark.parametrize("script", ["places-1", "places-2", "places-3", "clocks-1", "clocks-2"])
def test_the_recorded_answers(script):
    # The scripts read the bar's number only. Their last order is that of bar 2015.
    played = order_comments(script, bars=2018, start_ms=1759276800000, minutes=15)
    assert differing_places(script, played) == {}
    assert played == recorded_comments(script)


# One call in each place, and whether it is worked out before the run.
PLACES = {
    "alone": ("x := CALL\n", True),
    "condition of ?:": ("x := CALL > 4 ? 1.0 : 0.0\n", True),
    # The mark makes it a variable of the script's own scope.
    "arm with a mark": ("x := gate ? CALL[1] : na\n", True),
    # Every bar reaches this one too, but the head of a block isn't worked out
    # before the run.
    "if head": ("if CALL > 4\n    x := 1.0\n", False),
    "behind and": ("bool b = gate and CALL > 4\n", False),
    "behind or": ("bool b = gate or CALL > 4\n", False),
    "first arm": ("x := gate ? CALL : 0.0\n", False),
    "second arm": ("x := gate ? 0.0 : CALL\n", False),
    "if": ("if gate\n    x := CALL\n", False),
    "else": ("if gate\n    x := 0.0\nelse\n    x := CALL\n", False),
    "else if": ("if gate\n    x := 1.0\nelse if CALL > 4\n    x := 2.0\n", False),
    "if of a value": ("float y = if gate\n    CALL\nelse\n    0.0\n", False),
    "condition in a block": ("if gate\n    if CALL > 4\n        x := 1.0\n", False),
    "arm in a block": ("if gate\n    x := close > open ? CALL : 0.0\n", False),
    "argument in a block": ("if gate\n    x := ta.sma(CALL, 3)\n", False),
    "declaration in a block": ("if gate\n    float y = CALL\n    x := y\n", False),
    "addition in a block": ("if gate\n    x += CALL\n", False),
    "mark in a block": ("if gate\n    x := CALL[1]\n", False),
    "case of a switch": ("float y = switch\n    gate => CALL\n    => 0.0\n", False),
    "later case": ("float y = switch\n    gate => 1.0\n    CALL > 4 => 2.0\n    => 0.0\n", False),
    "for": ("for i = 1 to 2\n    x := CALL\n", False),
    "while": ("int i = 0\nwhile i < 2\n    x := CALL\n    i += 1\n", False),
    "function in a block": ("f() => CALL\nif gate\n    x := f()\n", False),
    "function behind and": ("f() => CALL\nbool b = gate and f() > 4\n", False),
    "block in a function": ("""\
f(bool on) =>
    float y = na
    if on
        y := CALL
    y
x := f(gate)
""", False),
    "first value of a var": ("var float y = CALL\n", False),
}


@pytest.mark.parametrize("script, before_the_run", list(PLACES.values()), ids=list(PLACES))
def test_a_place_does_not_change_the_class(script, before_the_run):
    cpp = transpile(HEADER + script.replace("CALL", "ta.lowest(low, 5)"))
    classes = set(re.findall(r"^    (\S+) _ta_lowest_\w+;$", cpp, re.M))
    assert classes == {"pineforge::source::PineFixedLowest"}
    assert ("_precalc__ta_lowest_" in cpp) == before_the_run


# The class of each call. The first length is an input, the second is known once
# the run starts, and the third can change from bar to bar. The second is worked
# out when the run is set up, so its call has the class of a written number.
LENGTHS = """\
inputLength = input.int(5, "Length")
simpleLength = syminfo.type == "crypto" ? 5 : 6
seriesLength = bar_index < 3 ? 5 : 6
"""
CLASSES = {
    "ta.change(close, 3)": "ta::Change",
    "ta.mom(close, 3)": "pineforge::source::PineMom",
    "ta.roc(close, 3)": "pineforge::source::PineRoc",
    "ta.range(close, 5)": "pineforge::source::PineFixedRange",
    "ta.stoch(close, high, low, 5)": "pineforge::source::PineFixedStoch",
    "ta.wpr(5)": "pineforge::source::PineFixedWpr",
}
for _name in ("Highest", "Lowest", "HighestBars", "LowestBars"):
    _call, _fixed = f"ta.{_name.lower()}", f"pineforge::source::PineFixed{_name}"
    CLASSES.update({
        f"{_call}(close, 5)": _fixed,
        f"{_call}(5)": _fixed,
        f"{_call}(close, inputLength)": _fixed,
        f"{_call}(close, simpleLength)": _fixed,
        f"{_call}(close, seriesLength)": f"pineforge::source::Series{_name}",
    })


def _steps(place: str) -> list[tuple[str, str]]:
    """The class of each call of ``CLASSES``, all written as ``place`` says,
    and what the call hands over."""
    cpp = transpile(HEADER + LENGTHS + "".join(
        place.replace("CALL", call).replace("#", str(number))
        for number, call in enumerate(CLASSES)))
    return [
        (cpp_type, re.search(rf"\b{member}\.compute\((.*)\) : {member}\.recompute\(", cpp)[1])
        for cpp_type, member in re.findall(r"^    (\S.*\S) (_ta_\w+);$", cpp, re.M)
    ]


@pytest.mark.parametrize("place", [
    "x := gate ? CALL : 0.0\n",
    "if gate and CALL > 4\n    x := 1.0\n",
    "if gate\n    x := CALL\n",
    "if gate\n    x := 1.0\nelse if CALL > 4\n    x := 2.0\n",
    "f#() => CALL\nif gate\n    x := f#()\n",
], ids=["arm", "and", "block", "else_if", "function"])
def test_every_place_takes_the_step_of_a_call_on_every_bar(place):
    steps = _steps(place)
    assert [cpp_type for cpp_type, _values in steps] == list(CLASSES.values())
    assert steps == _steps("x := CALL\n")


VARIABLES = ("obv", "accdist", "nvi", "pvi", "pvt", "wad", "wvad", "iii", "vwap")
# The start of a bar opens the bar's sample, so a read further down replaces it.
AT_THE_START = re.compile(
    r"^        \(history_advances_new_bar\(\) && (\w+) != bar_index_ \? "
    r"\(\1 = bar_index_, (_ta_([a-z]+)_\w+)\.compute\(.*\)\) : \2\.recompute\(.*\)\);$", re.M)


@pytest.mark.parametrize("script, moved", [
    ("".join(f"v_{name} = gate ? ta.{name} : na\n" for name in VARIABLES), VARIABLES),
    ("bool b = gate and ta.obv > 2\n", ("obv",)),
    ("if gate\n    x := ta.obv\n", ("obv",)),
    # Each of the two calls has a variable of its own.
    ("f() => ta.obv\nif gate\n    x := f()\nelse\n    x := f() + 1\n", ("obv", "obv")),
    # The function's own calls move these two.
    ("f() => ta.accdist + ta.vwap + ta.pvt\nif gate\n    x := f()\n", ("pvt",)),
    # Every bar reaches these where they stand.
    ("x := ta.obv\n", ()),
    ("f() => ta.obv\nx := f()\n", ()),
    # A request works it out on its own bars.
    ('x := request.security(syminfo.tickerid, "60", ta.obv)\n', ()),
], ids=["arms", "and", "block", "function", "sums_of_a_function", "alone", "function_on_every_bar", "request"])
def test_the_start_of_a_bar_moves_a_variable_that_the_bar_can_skip(script, moved):
    bar = transpile(HEADER + script).split("void on_source_bar(", 1)[1]
    before_the_script = bar.split("gate = ", 1)[0]
    assert tuple(name for *_, name in AT_THE_START.findall(before_the_script)) == moved


# Each bar has a volume of 1. ``ta.obv`` adds it when the close rises and takes it
# away when the close falls. The first bar has no close before it.
CLOSES = (10, 12, 11, 13, 14, 12, 15, 16, 15)
OBV = (NA, 1, 0, 1, 2, 1, 2, 3, 2)
AT_THE_GATE = (NA, 1, NA, NA, 2, NA, NA, 3, NA)
READS = HEADER + """\
read() => ta.obv
read_inside(bool on) =>
    float answer = na
    if on
        answer := ta.obv
    answer
alone = ta.obv
in_an_arm = gate ? ta.obv : na
behind_and = gate and ta.obv > 1 ? 1.0 : 0.0
float in_a_block = na
float in_a_loop = na
if gate
    in_a_block := ta.obv
    for i = 1 to 2
        in_a_loop := ta.obv
called_at_the_gate = gate ? read() : na
block_in_a_function = read_inside(gate)
""" + "".join(
    f"every_{name} = ta.{name}\nsome_{name} = gate ? ta.{name} : na\n" for name in VARIABLES)
ANSWERS = {
    "alone": OBV,
    "in_an_arm": AT_THE_GATE,
    "behind_and": (0, 0, 0, 0, 1, 0, 0, 1, 0),
    "in_a_block": AT_THE_GATE,
    "in_a_loop": AT_THE_GATE,
    "called_at_the_gate": AT_THE_GATE,
    "block_in_a_function": AT_THE_GATE,
}


def test_a_variable_has_the_same_value_wherever_it_is_read():
    members = (*ANSWERS, *(f"{bars}_{name}" for name in VARIABLES for bars in ("every", "some")))
    output = run_emitted_tu(
        transpile(READS), oracle.per_bar_driver(members, closes=CLOSES),
        opt="-O0", label="variables that move on every bar")
    rows = oracle.per_bar_rows(output, len(members), bars=len(CLOSES))
    values = {
        name: [None if math.isnan(value) else value for value in oracle.column(rows, index)]
        for index, name in enumerate(members)
    }
    for name, expected in ANSWERS.items():
        assert values[name] == [None if math.isnan(value) else value for value in expected], name
    for name in VARIABLES:
        at_the_gate = [
            value if bar % 3 == 1 else None for bar, value in enumerate(values[f"every_{name}"])]
        assert at_the_gate.count(None) == 6, name
        assert values[f"some_{name}"] == at_the_gate, name


def test_a_function_adds_up_its_own_calls():
    """``ta.vwap`` and ``ta.accdist`` in a function that some bars call: the
    first begins anew with the first call of a day. ``ta.obv`` is the chart's.
    The rules were recorded on TradingView, the bars here are made up.

    A bar has four hours and a volume of 1, and six bars make a day. The calls
    come on bars 1, 4, 7 and 10, so the second day's first bar has none.
    """
    names = ("vwap", "accdist", "obv")
    closes = (10, 12, 11, 13, 11, 14, 15, 13, 16, 17, 14)
    script = HEADER + "".join(
        f"read_{name}() => ta.{name}\ncalled_{name} = gate ? read_{name}() : na\n" for name in names)
    output = run_emitted_tu(
        transpile(script),
        oracle.per_bar_driver([f"called_{name}" for name in names], closes=closes, minutes=240),
        opt="-O0", label="variables that a function reads")
    calls = oracle.per_bar_rows(output, len(names), bars=len(closes))[1::3]
    # The high, the low and the close of these bars add up to 34, 35, 41 and 45.
    assert [vwap for vwap, *_ in calls] == pytest.approx(
        [34 / 3, (34 + 35) / 6, 41 / 3, (41 + 45) / 6])
    # The first of them closes at its high and adds 1, the others close at their low.
    assert [accdist for _, accdist, _ in calls] == [1, 0, -1, -2]
    # The chart's bars rise, but for bars 2, 4, 7 and 10.
    assert [obv for *_, obv in calls] == [1, 0, 1, 2]
