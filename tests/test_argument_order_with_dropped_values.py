"""A call runs its arguments in order, also those whose values it drops.

The generated C++ has no place for some arguments: the tooltip of a label, the
alert text of an order, every argument of a table. What such an argument does
still happens, at the argument's own place in the parameter list.

Each row below runs with ``a`` set back to 0. ``next()`` adds one to its only
element and gives the new value.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests.test_argument_order import _HEAD, _HELD, _run


# name, the lines before the read, the read, the text it prints, the element
# left in ``a``.
_ROWS = (
    ("placed", 'mark = label.new(next(), next(), "x", tooltip = str.tostring(next()))',
     "10 * label.get_x(mark) + label.get_y(mark)", "12", 3),
    ("placed_by_name",
     'named = label.new(tooltip = str.tostring(next()), y = next(), x = next(), text = "x")',
     "10 * label.get_x(named) + label.get_y(named)", "12", 3),
    ("drawn", "trend = line.new(next(), next(), next(), next(), width = next())",
     "1000 * line.get_x1(trend) + 100 * line.get_y1(trend)"
     " + 10 * line.get_x2(trend) + line.get_y2(trend)", "1234", 5),
    # Between two points a line takes its extension before its looks, too.
    ("drawn_by_name", '''var ran = array.new_string()
told(string s) =>
    ran.push(s)
    ran.size()
ray = line.new(first_point = chart.point.from_index(0, 1.0),
     second_point = chart.point.from_index(1, 2.0), width = told("width"),
     extend = told("extend") > 0 ? extend.right : extend.none)''',
     'array.join(ran, " ")', "extend width", 0),
    # The format of its text has the last place of a label.
    ("formatted", '''plain = label.new(0, 5, "", xloc.bar_index, yloc.price, color.red,
     label.style_none, color.red, size.normal, text.align_left, "", font.family_default, false,
     next() == 1 ? text.format_bold : text.format_none)''', "label.get_y(plain)", "5", 1),
    # An object keeps no value for a field that holds a table.
    ("table_first", '''type Board
    table grid
    int rows
board = Board.new(table.new(position.top_right, 1, next()), next())''', "board.rows", "2", 2),
    ("table_last", '''type Tally
    int rows
    table grid
tally = Tally.new(next(), table.new(position.top_right, 1, next()))''', "tally.rows", "1", 2),
    # A choice with a missing arm runs ahead of it too, whatever kind of value it gives.
    ("table_behind_a_number", '''type Counted
    int rows
    table grid
counted = Counted.new(bar_index < 0 ? na : next(), table.new(position.top_right, 1, next()))''',
     "counted.rows", "1", 2),
    ("table_behind_a_color", '''type Painted
    color tint
    table grid
shade() => color.rgb(next(), 0, 0)
painted = Painted.new(bar_index < 0 ? na : shade(), table.new(position.top_right, 1, next()))''',
     "color.r(painted.tint)", "1", 2),
    ("table_behind_a_drawing", '''type Marked
    label mark
    table grid
marked = Marked.new(bar_index < 0 ? na : label.new(next(), close), table.new(position.top_right, 1, next()))''',
     "label.get_x(marked.mark)", "1", 2),
    # So does an array that the argument makes, itself or in a function.
    ("table_behind_an_array", '''type Shelf
    array<int> items
    table grid
shelf = Shelf.new(array.from(next(), 7), table.new(position.top_right, 1, next()))''',
     "array.get(shelf.items, 0)", "1", 2),
    ("table_behind_a_made_array", '''type Store
    array<int> items
    table grid
made() => array.from(next(), 7)
store = Store.new(made(), table.new(position.top_right, 1, next()))''',
     "array.get(store.items, 0)", "1", 2),
    ("written", '''var seen = array.new_string()
note(string s) =>
    seen.push(s)
    s
var panel = table.new(position.top_right, 1, 2)
table.cell(panel, 0, next(), tooltip = note("tip"), text = note("text"))''',
     'array.join(seen, " ")', "text tip", 1),
    ("nested", "f(x, y) => 10 * x + y",
     "f(next(), label.get_x(label.new(next(), close, tooltip = str.tostring(next()))))",
     "12", 3),
    # A setter called with names drops nothing and follows the same order.
    ("moved_by_name", '''var tag = label.new(0, 0, "")
label.set_xy(tag, y = next(), x = next())''',
     "10 * label.get_x(tag) + label.get_y(tag)", "12", 2),
)


def test_an_argument_with_a_dropped_value_runs_at_its_own_place():
    cpp = transpile(_HEAD + "".join(
        f"array.set(a, 0, 0)\n{before}\n{name} = {read}\n{name}_left = array.get(a, 0)\n"
        for name, before, read, *_ in _ROWS))
    names = [part for name, *_ in _ROWS for part in (name, f"{name}_left")]
    wanted = [str(part) for *_, text, left in _ROWS for part in (text, left)]
    assert _run(cpp, names, label="dropped-value-order") == "|".join(wanted) + "\n"


def test_an_order_takes_its_quantity_before_its_alert():
    cpp = transpile(_HEAD + '''float bought = na
if bar_index == 0
    strategy.entry("L", strategy.long, alert_message = str.tostring(next()), qty = next())
if strategy.opentrades > 0
    bought := strategy.opentrades.size(0)
left = array.get(a, 0)
''')
    assert _run(cpp, ("bought", "left"), label="order-alert", bars=3) == "1|2\n"


@pytest.mark.parametrize("statement, held, call", [
    ('mark = label.new(next(), next(), "x", tooltip = str.tostring(next()))',
     ["auto&&", "auto&&", "auto"], "pf_label_new("),
    ('tag = label.new(0, 0, "")\nlabel.set_xy(tag, y = next(), x = next())',
     ["auto&&", "auto&&"], "pf_label_set_xy"),
], ids=["dropped", "by_name"])
def test_a_part_that_runs_ahead_of_its_call_has_one_name(statement, held, call):
    cpp = transpile(f"{_HEAD}{statement}\n")
    bound = _HELD.findall(cpp)
    assert [how for how, _name in bound] == held
    assert "_pf_held_arg" not in cpp
    # x is the first parameter: it is bound outermost and read first.
    (_, x), (_, y), *_ = bound
    start = cpp.index(call, cpp.index(f"{y})"))
    assert cpp.index(x, start) < cpp.index(y, start)
