"""A history mark makes a call a variable of the block its statement stands in.

``ready and f(x)[1] > 0`` is written as if the script said ``tmp = f(x)`` right
before the statement and then ``ready and tmp[1] > 0``. So ``f(x)`` is worked out
whenever that block runs, and ``[n]`` goes by the chart's bars: a bar that skips
the block shows the value given last. An ``if`` with its ``else if`` parts is one
statement, and so is a ``switch``.

The scripts in ``fixtures/call_memory`` asked TradingView for 325 such calls, each
beside references in the same script. ``test_lazy_edge_ta_every_bar.py`` has the
C++ of the common statements.

A variable that holds one constant for the whole run is no variable there: its
past in a block is that of an expression.
"""

from __future__ import annotations

import math
import re

import pytest

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import compile_cpp, run_emitted_tu
from tests._order_comments import differing_places, order_comments, recorded_comments

HEADER = '//@version=6\nstrategy("Calls with a history mark")\n'
NA = math.nan

# ``ta.cum(1.0)`` counts how often it was worked out, so its history tells on
# which bars that was. ``ready`` holds on bars 1, 2, 5, 8 and 9 of the twelve,
# ``wide`` on bars 4, 7 and 11 as well.
COUNTED = HEADER + """\
bool ready = bar_index == 1 or bar_index == 2 or bar_index == 5 or bar_index == 8 or bar_index == 9
bool wide = ready or bar_index == 4 or bar_index == 7 or bar_index == 11
counted() => ta.cum(1.0)
one_back() => ta.cum(1.0)[1]
arm_inside(bool on) => on ? ta.cum(1.0)[1] : na
block_inside(bool on) =>
    float answer = na
    if on
        answer := ta.cum(1.0)[1]
    answer
in_arm_1 = ready ? ta.cum(1.0)[1] : na
in_arm_3 = ready ? ta.cum(1.0)[3] : na
own_in_arm = ready ? counted()[1] : na
sum_in_arm = ready ? (ta.cum(1.0) + 0.5)[1] : na
difference = ready ? ta.cum(1.0) - ta.cum(1.0)[1] : na
arm_in_function = arm_inside(ready)
float later_case = switch
    not ready => 3.0
    ta.cum(1.0)[1] > 4.0 => 1.0
    => 0.0
float else_if = 2.0
if not ready
    else_if := 3.0
else if ta.cum(1.0)[1] > 4.0
    else_if := 1.0
else
    else_if := 0.0
float if_in_else = 2.0
if not ready
    if_in_else := 3.0
else
    if close > 0 and ta.cum(1.0)[1] > 4.0
        if_in_else := 1.0
    else
        if_in_else := 0.0
float in_block_1 = na
float in_block_3 = na
float in_loop = na
if ready
    in_block_1 := ta.cum(1.0)[1]
    in_block_3 := ta.cum(1.0)[3]
    for i = 1 to 2
        in_loop := ta.cum(1.0)[1]
float in_value_if = if ready
    ta.cum(1.0)[1]
else
    na
float in_first_case = switch
    ready => ta.cum(1.0)[1]
    => na
block_in_function = block_inside(ready)
float in_wide_block = na
if wide
    in_wide_block := ready ? ta.cum(1.0)[1] : na
called_when_ready = ready ? one_back() : na
called_when_wide = wide ? one_back() : na
"""

# Every bar works the call out: on bar b it has counted b + 1, and b one bar back.
EVERY_BAR = (NA, 1, 2, NA, NA, 5, NA, NA, 8, 9, NA, NA)
# The five ready bars count 1 to 5. One bar back is the value given last.
READY_BARS = (NA, NA, 1, NA, NA, 2, NA, NA, 3, 4, NA, NA)
# 3 where the bar isn't ready, else whether the count one bar back is above 4.
ABOVE_4_BY_EVERY_BAR = (3, 0, 0, 3, 3, 1, 3, 3, 1, 1, 3, 3)

ANSWERS = {
    "in_arm_1": EVERY_BAR,
    # Three bars back it had counted b - 2.
    "in_arm_3": (NA, NA, NA, NA, NA, 3, NA, NA, 6, 7, NA, NA),
    "own_in_arm": EVERY_BAR,
    "sum_in_arm": (NA, 1.5, 2.5, NA, NA, 5.5, NA, NA, 8.5, 9.5, NA, NA),
    # The call without a mark counts the bars that reach it, 1 to 5.
    "difference": (NA, 1 - 1, 2 - 2, NA, NA, 3 - 5, NA, NA, 4 - 8, 5 - 9, NA, NA),
    # The function runs on every bar, and the call stands in its body.
    "arm_in_function": EVERY_BAR,
    "later_case": ABOVE_4_BY_EVERY_BAR,
    "else_if": ABOVE_4_BY_EVERY_BAR,
    # An `if` alone in the `else` block is a statement of that block. Only the
    # ready bars run it, and one bar back they never counted more than 4.
    "if_in_else": (3, 0, 0, 3, 3, 0, 3, 3, 0, 0, 3, 3),
    "in_block_1": READY_BARS,
    # Three bars before bar 5 the count is 2. Bar 5 counts 3, and that is what
    # bars 5 and 6 show, three bars before bars 8 and 9.
    "in_block_3": (NA, NA, NA, NA, NA, 2, NA, NA, 3, 3, NA, NA),
    # Both passes of a bar give one value.
    "in_loop": READY_BARS,
    "in_value_if": READY_BARS,
    "in_first_case": READY_BARS,
    "block_in_function": READY_BARS,
    # The wide block runs on bars 1, 2, 4, 5, 7, 8, 9 and 11 and counts 1 to 8.
    "in_wide_block": (NA, NA, 1, NA, NA, 3, NA, NA, 5, 6, NA, NA),
    # A function behind `?:` runs where it is reached. Its two calls count apart.
    "called_when_ready": READY_BARS,
    "called_when_wide": (NA, NA, 1, NA, 2, 3, NA, 4, 5, 6, NA, 7),
}


@pytest.mark.parametrize("script", ["marked-1", "marked-2", "marked-3"])
def test_the_recorded_answers(script):
    """The first has 15 functions in seven places, the others five in twenty-two."""
    # The scripts read the bar's number only. Their last order is that of bar 2015.
    played = order_comments(script, bars=2018, start_ms=1759276800000, minutes=15)
    assert differing_places(script, played) == {}
    assert played == recorded_comments(script)


@pytest.mark.parametrize("script", ["constants-1", "constants-2"])
def test_the_recorded_past_of_a_constant(script):
    """In a block it is na for the bars before the first that ran the block."""
    # The scripts read the bar's number only. Their last order is that of bar 40.
    played = order_comments(script, bars=50, start_ms=1759276800000, minutes=15)
    assert played == recorded_comments(script)


# A number, a whole number, a yes or no, a text, a color and a drawing. The nine
# reads stand in blocks of the script, of a function and of a loop, one of them
# in the first value of a ``var``.
CONSTANTS = HEADER + """\
ratio = 1.0 / 7.0
var count = 3
flag = true
word = "abc"
shade = color.red
line ray = na
inside(bool on) =>
    limit = 4
    float answer = na
    if on
        answer := limit[1] + ratio[2]
    answer
x = 0.0
if close > open
    var float first = ratio[1]
    x := flag[1] and word[1] == "abc" and shade[1] == color.red and na(ray[1]) ? first : count[1]
    for i = 1 to 2
        x += nz(ratio[i])
y = inside(close > open)
"""


def test_the_past_of_a_constant_is_kept_for_each_read_in_a_block():
    cpp = transpile(CONSTANTS)
    assert len(re.findall(r"^    Series<[^>]+> _hist_call_\d+", cpp, re.M)) == 9
    compile_cpp(cpp, label="constants read in blocks")


def test_a_marked_call_is_worked_out_whenever_its_block_runs():
    output = run_emitted_tu(
        transpile(COUNTED),
        oracle.per_bar_driver(tuple(ANSWERS), closes=tuple(range(10, 22))),
        opt="-O0", label="calls with a history mark")
    rows = oracle.per_bar_rows(output, len(ANSWERS), bars=12)
    for index, (name, expected) in enumerate(ANSWERS.items()):
        actual = oracle.column(rows, index)
        assert [None if math.isnan(value) else value for value in actual] == [
            None if math.isnan(value) else value for value in expected], name


# A script with one marked call; whether the C++ writes the call before the
# statement or in it, where every run of the statement reaches it; the depth of
# the block; how the statement begins there.
WRITTEN = {
    "later case of a switch": ("""\
x = switch
    pred => 3.0
    ta.sma(close, 5)[1] > 4.0 => 1.0
    => 0.0
""", "before", 2, "if ("),
    "arm of a switch": ("""\
x = switch
    pred => ta.sma(close, 5)[1]
    => 0.0
""", "in", 3, "x = "),
    "else if of a value": ("""\
x = if pred
    3.0
else if ta.sma(close, 5)[1] > 4.0
    1.0
else
    0.0
""", "before", 2, "if ("),
    "if alone in an else": ("""\
x = 2.0
if pred
    x := 3.0
else
    if open > 0 and ta.sma(close, 5)[1] > 4.0
        x := 1.0
""", "before", 3, "if ("),
    "function of the script": ("""\
own(float s) => ta.sma(s, 5)
x = pred ? own(close)[1] : na
""", "before", 2, "x = ("),
    "expression": ("""\
x = pred ? (ta.sma(close, 5) + 1.0)[1] : na
""", "before", 2, "x = ("),
    "argument": ("""\
x = pred ? math.abs(ta.sma(close, 5)[1]) : na
""", "before", 2, "x = ("),
    "block in a function": ("""\
own(bool on) =>
    float answer = na
    if on
        answer := ta.sma(close, 5)[1]
    answer
x = own(pred)
""", "in", 3, "answer = "),
    "value of a function behind an arm": ("""\
own() => ta.sma(close, 5)[1]
x = pred ? own() : na
""", "in", 2, "return "),
    "arm in a loop": ("""\
x = 0.0
for i = 1 to 2
    x := pred ? ta.sma(close, 5)[1] : na
""", "before", 3, "x = ("),
    # Every pass asks it again.
    "condition of a while": ("""\
int n = 0
while n < 3 and ta.sma(close, 5)[1] > n
    n += 1
""", "in", 2, "while ("),
}
A_LINE_OF_ITS_OWN = re.compile(
    r"\s*(?:if \(history_advances_new_bar\(\)\) |else )?_hist_call_\d+\.(?:push|update)\(")


def _depth(line: str) -> int:
    return (len(line) - len(line.lstrip())) // 4


@pytest.mark.parametrize("script, place, depth, statement", list(WRITTEN.values()),
                         ids=list(WRITTEN))
def test_where_the_call_is_written(script, place, depth, statement):
    lines = transpile(HEADER + "pred = close > open\n" + script).splitlines()
    at = max(index for index, line in enumerate(lines)
             if re.search(r"\b_hist_call_1\.(?:push|update)\(", line)
             # A bar that skips the block starts with the value given last.
             and ".push(_hist_call_1.current());" not in line)
    assert _depth(lines[at]) == depth
    if place == "before":
        assert A_LINE_OF_ITS_OWN.match(lines[at])
        at += 1
        assert _depth(lines[at]) == depth
    assert lines[at].strip().startswith(statement), lines[at]


def test_a_call_on_every_bar_is_worked_out_before_the_run():
    """``src`` is a plain copy of the close, which is known before the run."""
    cpp = transpile(HEADER + """\
src = close
x = close > open and close > ta.highest(src, 20)[1]
""")
    written = [line for line in cpp.splitlines() if A_LINE_OF_ITS_OWN.match(line)]
    assert len(written) == 2
    assert all("(_use_precalc ? _precalc__ta_highest_1[bar_index_] : " in line for line in written)
