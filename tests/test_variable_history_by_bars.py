"""The history of a variable goes by the chart's bars, whatever block declares it.

``v[n]`` is the value of n bars back. A bar that skips the declaration shows the
value given last, and na stands before the first (docs/PUBLIC_CONTRACT.md). It is
the same for a number, a string, a bool, a part of a tuple, an array, an object and
a drawing, in a block, a function and a method; a loop's body gives one value for
each bar, the last one. A count of the block's own runs would give the same one bar
back, or where no bar skips the block, so these rows skip bars and look further.

``test_callable_local_histories.py`` has the buffer that each declaration gets.
"""

from __future__ import annotations

import math

import pytest

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu

HEADER = '//@version=6\nstrategy("Histories of variables")\n'
NA = math.nan

# The variables hold the bar's number. ``ready`` holds on bars 1, 2, 5, 8 and 9 of
# the twelve, ``wide`` on bars 4, 7 and 11 as well.
SKIPPED = HEADER + """\
type Cell
    float v
bool ready = bar_index == 1 or bar_index == 2 or bar_index == 5 or bar_index == 8 or bar_index == 9
bool wide = ready or bar_index == 4 or bar_index == 7 or bar_index == 11
pair(float x) => [x, x + 0.5]
own_number(float x) =>
    mine = x + 100.0
    mine[2]
own_list(float x) =>
    mine = array.from(x)
    na(mine[2]) ? na : (mine[2]).get(0)
own_cell(float x) =>
    mine = Cell.new(x)
    na(mine[2]) ? na : (mine[2]).v
method back(float self, float other) => self[2] + other[2]
float got_number_2 = na
float got_number_3 = na
float got_changed = na
float got_words = na
float got_flag = na
float got_tuple = na
float got_count = na
float got_list = na
float got_cell = na
float got_loop = na
float got_outer = na
if ready
    number = float(bar_index)
    got_number_2 := number[2]
    got_number_3 := number[3]
    changed = float(bar_index)
    changed := changed + 0.5
    got_changed := changed[2]
    words = str.tostring(bar_index)
    got_words := words[2] == "2" ? 2.0 : words[2] == "5" ? 5.0 : na
    flag = bar_index < 3
    got_flag := flag[2] ? 1.0 : 0.0
    [first, second] = pair(bar_index)
    got_tuple := second[2]
    count = ta.cum(1.0)
    got_count := count[2]
    list = array.from(float(bar_index))
    got_list := na(list[2]) ? na : (list[2]).get(0)
    cell = Cell.new(bar_index)
    got_cell := na(cell[2]) ? na : (cell[2]).v
    for i = 1 to 2
        passed = bar_index + i * 0.25
        got_loop := passed[2]
if wide
    outer = float(bar_index)
    if ready
        got_outer := outer[3]
here = float(bar_index)
got_own_number = ready ? own_number(bar_index) : na
got_own_list = ready ? own_list(bar_index) : na
got_own_cell = ready ? own_cell(bar_index) : na
got_method = ready ? here.back(here * 10.0) : na
"""

# The answers on bars 1, 2, 5, 8 and 9. Two bars before bar 5 the block had last run
# on bar 2, and two bars before bars 8 and 9 on bar 5. Counted by runs it would be
# bars 1, 2 and 5.
READY = (1, 2, 5, 8, 9)
ANSWERS = {
    "got_number_2": (NA, NA, 2, 5, 5),
    # Three bars before bars 5, 8 and 9 it had last run on the same bars.
    "got_number_3": (NA, NA, 2, 5, 5),
    # The value a bar leaves is the one after `:=`.
    "got_changed": (NA, NA, 2.5, 5.5, 5.5),
    "got_words": (NA, NA, 2, 5, 5),
    # True on bars 1 and 2. A bool before the first value is false.
    "got_flag": (0, 0, 1, 0, 0),
    "got_tuple": (NA, NA, 2.5, 5.5, 5.5),
    # It counts 2 on bar 2 and 3 on bar 5.
    "got_count": (NA, NA, 2, 3, 3),
    "got_list": (NA, NA, 2, 5, 5),
    "got_cell": (NA, NA, 2, 5, 5),
    # The second pass leaves the bar's number and 2 * 0.25.
    "got_loop": (NA, NA, 2.5, 5.5, 5.5),
    # The wide block ran on bars 2 and 5, and bar 6 shows bar 5's value.
    "got_outer": (NA, NA, 2, 5, 5),
    # A function behind `?:` runs where it is reached.
    "got_own_number": (NA, NA, 102, 105, 105),
    "got_own_list": (NA, NA, 2, 5, 5),
    "got_own_cell": (NA, NA, 2, 5, 5),
    # The receiver and ten times as much.
    "got_method": (NA, NA, 2 + 20, 5 + 50, 5 + 50),
}

# The same bars with drawings, each one drawn at the height of its bar's number.
# TradingView showed it for a line, a line set with ``:=``, a label, a box, a
# linefill, a chart point and the line of a function that is called in the block:
# up to five bars back, 6,720 answers of 6,720.
DRAWN = HEADER + """\
bool ready = bar_index == 1 or bar_index == 2 or bar_index == 5 or bar_index == 8 or bar_index == 9
of_line(line x) => na(x) ? na : line.get_y1(x)
of_label(label x) => na(x) ? na : label.get_y(x)
of_box(box x) => na(x) ? na : box.get_top(x)
of_fill(linefill x) => na(x) ? na : line.get_y1(linefill.get_line1(x))
of_point(chart.point x) => na(x) ? na : x.price
new_line(float y) => line.new(bar_index, y, bar_index + 1, 0.0)
own_line(float y) =>
    mine = line.new(bar_index, y + 100.0, bar_index + 1, 0.0)
    of_line(mine[2])
method back(box self, box other) => of_box(self[2]) + of_box(other[2])
float got_line_2 = na
float got_line_3 = na
float got_moved = na
float got_label = na
float got_box = na
float got_fill = na
float got_point = na
float got_call = na
if ready
    drawn = line.new(bar_index, bar_index, bar_index + 1, 0.0)
    got_line_2 := of_line(drawn[2])
    got_line_3 := of_line(drawn[3])
    line moved = na
    moved := line.new(bar_index, bar_index + 0.5, bar_index + 1, 0.0)
    got_moved := of_line(moved[2])
    note = label.new(bar_index, bar_index, "note")
    got_label := of_label(note[2])
    frame = box.new(bar_index, bar_index, bar_index + 1, 0.0)
    got_box := of_box(frame[2])
    between = linefill.new(drawn, moved, color.blue)
    got_fill := of_fill(between[2])
    spot = chart.point.from_index(bar_index, bar_index + 0.0)
    got_point := of_point(spot[2])
    got_call := of_line(new_line(bar_index)[2])
here = box.new(bar_index, bar_index, bar_index + 1, 0.0)
there = box.new(bar_index, bar_index * 10.0, bar_index + 1, 0.0)
got_own_line = ready ? own_line(bar_index) : na
got_method = ready ? here.back(there) : na
"""
DRAWN_ANSWERS = {
    "got_line_2": (NA, NA, 2, 5, 5),
    "got_line_3": (NA, NA, 2, 5, 5),
    # Declared na, then given a line half a point higher.
    "got_moved": (NA, NA, 2.5, 5.5, 5.5),
    "got_label": (NA, NA, 2, 5, 5),
    "got_box": (NA, NA, 2, 5, 5),
    # The height of the fill's first line.
    "got_fill": (NA, NA, 2, 5, 5),
    "got_point": (NA, NA, 2, 5, 5),
    # A call with a history mark is a variable of its block.
    "got_call": (NA, NA, 2, 5, 5),
    "got_own_line": (NA, NA, 102, 105, 105),
    # The receiver's height and the argument's, ten times as much.
    "got_method": (NA, NA, 2 + 20, 5 + 50, 5 + 50),
}


@pytest.mark.parametrize("script, answers", [
    pytest.param(SKIPPED, ANSWERS, id="values"),
    pytest.param(DRAWN, DRAWN_ANSWERS, id="drawings"),
])
def test_a_skipped_bar_shows_the_value_given_last(script, answers):
    output = run_emitted_tu(
        transpile(script),
        oracle.per_bar_driver(tuple(answers), closes=tuple(range(10, 22))),
        opt="-O0", label="histories of variables")
    rows = oracle.per_bar_rows(output, len(answers), bars=12)
    for index, (name, expected) in enumerate(answers.items()):
        actual = [oracle.column(rows, index)[bar] for bar in READY]
        assert [None if math.isnan(value) else value for value in actual] == [
            None if math.isnan(value) else value for value in expected], name


@pytest.mark.parametrize("value, read, given", [
    pytest.param("close", "seen[2]", "seen.update(current_bar_.close);", id="number"),
    pytest.param("line.new(bar_index, close, bar_index + 1, close)",
                 "line.get_y1(seen[2])", "seen.update(", id="line"),
])
def test_every_bar_opens_a_slot_with_the_value_given_last(value, read, given):
    lines = transpile(HEADER + f"""\
float older = na
if close > open
    seen = {value}
    older := {read}
""").splitlines()
    opened = lines.index("        if (history_advances_new_bar()) seen.push(seen.current());")
    [written] = [index for index, line in enumerate(lines)
                 if line.startswith("            " + given)]
    assert opened < written
