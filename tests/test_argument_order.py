"""The arguments of a call are worked out from left to right.

TradingView works the arguments of a call out in the order of the function's
parameter list, before the body and once each: from left to right when they are
given by position, and in that same order when the call names them in another
one. C++ leaves the order of a call's arguments open, and g++ takes the last
one first.

When one part of a call or a tuple has an effect that another part can see,
each of these parts is bound to a name before the next one runs. A value is
copied, so a later part cannot change the element or the field it was read
from. Every other call keeps its C++.

Each row below runs with ``a`` set back to 0. ``next()`` adds one to its only
element and gives the new value.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from tests.test_pinemap_semantics import _compile_and_run


_HELD = re.compile(r"\[&\]\((auto&&|auto|bool) (__pf_call_arg_\d+)\)")

_HEAD = '''//@version=6
strategy("argument order")
var a = array.from(0)
next() =>
    array.set(a, 0, array.get(a, 0) + 1)
    array.get(a, 0)
'''


def _assignment(cpp: str, target: str) -> str:
    return next(
        line for line in cpp.splitlines()
        if line.strip().startswith(f"{target} =")
    )


def _held_names(cpp: str) -> list[str]:
    """The names of the held parts, in the order ``cpp`` first reads them."""
    return list(dict.fromkeys(re.findall(r"\b__pf_call_arg_\d+\b", cpp)))


def _script(head: str, rows) -> str:
    """One assignment per row, each with ``a`` set back to 0, and the element
    it leaves in ``<name>_left``."""
    return head + "".join(
        f"array.set(a, 0, 0)\n{name} = {expression}\n{name}_left = array.get(a, 0)\n"
        for name, expression, *_ in rows
    )


def _run(cpp: str, names, *, label: str, bars: int = 1) -> str:
    printed = ' << "|" << '.join(f"strategy.{name}" for name in names)
    chart = ", ".join(
        f"Bar{{1.0, 1.0, 1.0, 1.0, 1.0, {60000 * index}}}" for index in range(bars))
    return _compile_and_run(cpp + f'''
#include <iostream>
int main() {{
    GeneratedStrategy strategy;
    Bar bars[] = {{{chart}}};
    strategy.run(bars, {bars});
    if (!strategy.last_error().empty()) {{
        std::cout << strategy.last_error() << "\\n";
        return 2;
    }}
    std::cout << {printed} << "\\n";
}}
''', label=label)


_OWN_HEAD = _HEAD + '''f(x, y) => 10 * x + y
g(x, y, z) => 100 * x + 10 * y + z
back(x, y) => 10 * y + x
twice(x) => x + x
either(x, y) => x > 0 ? x : y
peek() => array.get(a, 0)
pick(bool seen, int n) => seen ? 10 : n
var flags = array.from(false)
flip() =>
    array.set(flags, 0, true)
    1
var grown = array.from(7)
grow() =>
    for i = 1 to 100
        array.push(grown, i)
    array.size(grown)
type Counter
    int n = 0
raise_count(Counter c) =>
    c.n += 1
    c.n
method both(Counter self, int x, int y) => 100 * self.n + 10 * x + y
method bump(Counter self) =>
    self.n += 1
    self.n
var counter = Counter.new()
var other = Counter.new()
var third = Counter.new()
var idle = Counter.new()
'''

# name, expression, how each part is held, the value, the element left in ``a``.
_OWN_ROWS = (
    ("two_calls", "f(next(), next())", ("auto&&", "auto&&"), 12, 2),
    ("three_calls", "g(next(), next(), next())", ("auto&&",) * 3, 123, 3),
    # The parameter list decides, not the written order of the names.
    ("named_calls", "f(y = next(), x = next())", ("auto&&", "auto&&"), 12, 2),
    # Nor does the place where the body first uses a parameter.
    ("body_uses_y_first", "back(next(), next())", ("auto&&", "auto&&"), 21, 2),
    ("named_y_first", "back(y = next(), x = next())", ("auto&&", "auto&&"), 21, 2),
    ("read_twice", "twice(next())", (), 2, 1),
    # The arm that is not taken mentions y, so y is worked out.
    ("untaken_arm", "either(next(), next())", ("auto&&", "auto&&"), 1, 2),
    # A value is read before the next argument changes where it came from.
    ("element_first", "f(array.get(a, 0), next())", ("auto", "auto&&"), 1, 1),
    ("reader_first", "f(peek(), next())", ("auto&&", "auto&&"), 1, 1),
    ("bool_element_first", "pick(array.get(flags, 0), flip())", ("bool", "auto&&"), 1, 0),
    ("growing_array", "f(array.last(grown), grow())", ("auto", "auto&&"), 171, 0),
    ("field_first", "f(counter.n, raise_count(counter))", ("auto", "auto&&"), 1, 0),
    ("field_twice", "f(raise_count(other), raise_count(other))", ("auto&&", "auto&&"), 12, 0),
    ("method_twice", "f(third.bump(), third.bump())", ("auto&&", "auto&&"), 12, 0),
    # The receiver is a plain variable, so only the two arguments are bound.
    ("method_arguments", "idle.both(next(), next())", ("auto&&", "auto&&"), 12, 2),
    # Not recorded for a method: it follows the rule for functions.
    ("method_named","idle.both(y = next(), x = next())", ("auto&&", "auto&&"), 12, 2),
    # ``and`` and ``?:`` stay lazy inside an argument that is bound first.
    ("lazy_argument", "f(false and next() > 0 ? 1 : 2, next())", ("auto", "auto&&"), 21, 1),
)


def test_own_calls_bind_their_arguments_in_parameter_order():
    cpp = transpile(_script(_OWN_HEAD, _OWN_ROWS))
    for name, _expression, held, *_ in _OWN_ROWS:
        line = _assignment(cpp, name)
        bound = _HELD.findall(line)
        assert tuple(how for how, _token in bound) == held, line
        if held:
            nest = "".join(
                f"[&]({how} {token})->decltype(auto){{ return " for how, token in bound)
            assert nest in line, line
            assert f"{', '.join(token for _how, token in bound)}); }}((" in line, line


def test_own_calls_give_the_values_of_that_order():
    cpp = transpile(_script(_OWN_HEAD, _OWN_ROWS))
    names = [part for name, *_ in _OWN_ROWS for part in (name, f"{name}_left")]
    wanted = [str(part) for *_, value, left in _OWN_ROWS for part in (value, left)]
    assert _run(cpp, names, label="own-call-order") == "|".join(wanted) + "\n"


# A parameter the body never mentions: name, expression, the value, the element
# left in ``a``.
_UNREAD_ROWS = (
    ("second_unread", "first_of(next(), next())", 1, 1),
    ("middle_unread", "ends(next(), next(), next())", 12, 2),
    ("unread_named", "first_of(y = next(), x = next())", 1, 1),
    ("unread_array", "beside_array(next(), made())", 1, 1),
    ("unread_text", "beside_text(next(), str.tostring(next()))", 1, 1),
    ("unread_object", "beside_object(next(), counted())", 1, 1),
    ("unread_in_method", "idle.only(next(), next())", 1, 1),
)


def test_an_argument_no_body_mentions_is_not_worked_out():
    cpp = transpile(_script(_OWN_HEAD + '''first_of(x, y) => x
ends(x, y, z) => 10 * x + z
beside_array(int x, array<int> y) => x
beside_text(int x, string y) => x
beside_object(int x, Counter y) => x
method only(Counter self, int x, int y) => self.n + x
made() =>
    next()
    array.new<int>(1, 0)
counted() =>
    next()
    Counter.new()
''', _UNREAD_ROWS))
    for name, *_ in _UNREAD_ROWS:
        line = _assignment(cpp, name)
        assert line.count("next()") == (2 if name == "middle_unread" else 1), line
        assert "made()" not in line and "counted()" not in line, line
    names = [part for name, *_ in _UNREAD_ROWS for part in (name, f"{name}_left")]
    wanted = [str(part) for *_, value, left in _UNREAD_ROWS for part in (value, left)]
    assert _run(cpp, names, label="unread-parameter") == "|".join(wanted) + "\n"


def test_an_unread_parameter_keeps_an_argument_without_an_effect():
    cpp = transpile(_OWN_HEAD + "first_of(x, y) => x\nkept = first_of(1, peek())\n")
    assert "peek()" in _assignment(cpp, "kept")


def test_own_calls_without_a_visible_effect_keep_their_text():
    rows = (
        ("no_effect", "f(array.get(a, 0), peek())"),
        ("one_effect", "f(5, next())"),
        ("constant_beside", "f(next(), color.red == color.blue ? 1 : 2)"),
        ("past_beside", "f(next(), bar_index[1])"),
        ("pure_call_beside", "f(next(), math.abs(bar_index - 3))"),
    )
    cpp = transpile(_script(_OWN_HEAD, rows))
    for name, _expression in rows:
        assert "__pf_call_arg_" not in _assignment(cpp, name), name


# The names a built-in call's parts are held by. The calls of arrays and maps
# have some of their own.
_BOUND = re.compile(
    r"\b(auto&&|auto|bool) (?:__pf_call_arg_\d+\)|__pf_map_param_arg_\d+\)"
    r"|_pf_array_new_\w+_arg = \(|__pf_array_arg_\d+=\()")

# Built-in calls: name, the lines before the read, how each part is held, the
# read, the text it prints, the element left in ``a``.
_BUILTIN_ROWS = (
    ("powered", "", ("auto", "auto&&"), "math.pow(next() + 1, next())", "4", 2),
    ("rounded", "", ("auto", "auto&&"), "math.round(next() + 0.1234, next())", "1.12", 2),
    ("averaged", "", ("auto", "auto&&", "auto&&"),
     "math.avg(10 * next(), next(), next())", "5", 3),
    ("formatted", "", ("auto&&", "auto"),
     'str.tostring(next(), next() == 2 ? "0.0" : "0.00")', "1.0", 2),
    ("replaced", "", ("auto", "auto"),
     'str.replace(str.tostring(next()) + "-", str.tostring(next() - 1), "x")', "x-", 2),
    ("started", "", ("auto", "auto"),
     "str.startswith(str.tostring(next()), str.tostring(next() - 1))", "1", 2),
    ("shaded", "shade = color.rgb(next(), next(), next())", ("auto&&",) * 3,
     "100 * color.r(shade) + 10 * color.g(shade) + color.b(shade)", "123", 3),
    # An indicator call as a variable's whole value, and one inside an expression.
    ("latest", "", ("bool", "auto&&"), "ta.valuewhen(next() == 1, next(), 0)", "2", 2),
    ("latest_in_sum", "", ("bool", "auto&&"),
     "10 + ta.valuewhen(next() == 1, next(), 0)", "12", 2),
    # A matrix that is declared, and one that is passed on.
    ("declared_matrix", "grid = matrix.new<float>(next(), next(), next())", ("auto&&",) * 3,
     "100 * matrix.rows(grid) + 10 * matrix.columns(grid) + matrix.get(grid, 0, 0)", "123", 3),
    ("passed_matrix",
     "extent(matrix<float> m) => 100 * matrix.rows(m) + 10 * matrix.columns(m) + matrix.get(m, 0, 0)",
     ("auto&&",) * 3, "extent(matrix.new<float>(next(), next(), next()))", "123", 3),
    ("matrix_element", '''var cells = matrix.new<float>(2, 2, 0.0)
matrix.set(cells, next() - 1, next() - 1, next())''', ("auto", "auto", "auto&&"),
     "matrix.get(cells, 0, 1)", "3", 3),
    # The size is taken off the array first, then the value.
    ("new_array", '''var queue = array.from(3, 4)
sized = array.new<int>(array.shift(queue), array.shift(queue))''', ("auto", "auto"),
     "10 * array.size(sized) + array.get(sized, 0)", "34", 0),
    # The value is made before the place in the array is looked up.
    ("array_that_grows", '''var stack = array.from(7)
stacked() =>
    for i = 1 to 100
        array.push(stack, i)
    array.size(stack)
array.unshift(stack, stacked())''', ("auto",), "array.get(stack, 0)", "101", 0),
    # The index and the key are read before the value changes where they came from.
    ("array_index", '''var slots = array.from(1, 5, 7)
shifted() =>
    array.set(slots, 0, 2)
    9
array.set(slots, array.get(slots, 0), shifted())''', ("auto", "auto&&"),
     "100 * array.get(slots, 0) + 10 * array.get(slots, 1) + array.get(slots, 2)", "297", 0),
    ("map_key", '''var ids = array.from(1)
renamed() =>
    array.set(ids, 0, 2)
    9
var kept = map.new<int, int>()
map.put(kept, array.get(ids, 0), renamed())''', ("auto", "auto&&"),
     "10 * array.get(map.keys(kept), 0) + array.get(map.values(kept), 0)", "19", 0),
    ("new_label", "mark = label.new(next(), next(), str.tostring(next()))",
     ("auto&&", "auto&&", "auto"),
     'str.tostring(label.get_x(mark)) + " " + str.tostring(label.get_y(mark))'
     ' + " " + label.get_text(mark)', "1 2 3", 3),
    ("moved_label", '''var tag = label.new(0, 0, "")
label.set_xy(tag, next(), next())''', ("auto&&",) * 2,
     "10 * label.get_x(tag) + label.get_y(tag)", "12", 2),
    # The parameter list is time, index, price.
    ("named_point", "spot = chart.point.new(price = next(), index = next(), time = next())",
     ("auto&&",) * 3, "100 * spot.time + 10 * spot.index + spot.price", "123", 3),
    ("returned_tuple", '''pair() => [next(), next()]
[first, second] = pair()''', ("auto&&",) * 2, "10 * first + second", "12", 2),
    # These two are in order as they are, so nothing is held.
    ("larger", "", (), "math.max(10 * next(), next())", "10", 2),
    ("named_fields", '''type Pair
    int x
    int y
made = Pair.new(y = next(), x = next())''', (), "10 * made.x + made.y", "12", 2),
)


@pytest.mark.parametrize("row", _BUILTIN_ROWS, ids=lambda row: row[0])
def test_built_in_calls_hold_the_parts_that_see_each_other(row):
    name, before, held, read, *_ = row
    cpp = transpile(f"{_HEAD}{before}\n{name} = {read}\n")
    assert tuple(_BOUND.findall(cpp)) == held


def test_built_in_calls_give_the_values_of_that_order():
    cpp = transpile(_HEAD + "".join(
        f"array.set(a, 0, 0)\n{before}\n{name} = {read}\n{name}_left = array.get(a, 0)\n"
        for name, before, _held, read, *_ in _BUILTIN_ROWS))
    names = [part for name, *_ in _BUILTIN_ROWS for part in (name, f"{name}_left")]
    wanted = [str(part) for *_, text, left in _BUILTIN_ROWS for part in (text, left)]
    assert _run(cpp, names, label="built-in-call-order") == "|".join(wanted) + "\n"


@pytest.mark.parametrize("order", [
    'strategy.order("o", strategy.long, qty = next(), comment = str.tostring(next()))',
    'strategy.order(comment = str.tostring(next()), qty = next(), id = "o", direction = strategy.long)',
    'strategy.entry("o", strategy.long, qty = next(), comment = str.tostring(next()))',
], ids=["order", "order_by_name", "entry"])
def test_an_order_takes_its_quantity_before_its_comment(order):
    cpp = transpile(_HEAD + f'''float quantity = na
string note = ""
if bar_index == 0
    {order}
if strategy.opentrades > 0
    quantity := strategy.opentrades.size(0)
    note := strategy.opentrades.entry_comment(0)
''')
    assert _BOUND.findall(cpp) == ["auto&&", "auto"]
    assert _run(cpp, ("quantity", "note"), label="order-arguments", bars=3) == "1|2\n"


@pytest.mark.parametrize("statement, held, call", [
    ('strategy.exit("x", "e", stop = next(), limit = next())', ["auto&&", "auto&&"], "strategy_exit("),
    ('strategy.close("e", qty = next(), comment = str.tostring(next()))', ["auto", "auto&&"],
     "strategy_close("),
    ('opened = time("", timeframe_bars_back = next(), bars_back = next())', ["auto&&", "auto&&"],
     "pine_time_offset("),
    ("[middle, upper, lower] = ta.vwap(next(), next() > 0, 1.0)", ["auto&&", "bool"], ".compute("),
], ids=["exit", "close", "time", "indicator_tuple"])
def test_the_first_parameter_is_bound_outermost(statement, held, call):
    cpp = transpile(f"{_HEAD}{statement}\n")
    bound = _HELD.findall(cpp)
    assert [how for how, _token in bound] == held
    (_, first), (_, second) = bound
    # The C++ call takes these two in the order of the parameter list, too.
    start = cpp.index(call, cpp.index(f"{second})"))
    assert _held_names(cpp[start:])[:2] == [first, second], cpp[start:][:600]


def test_a_requested_expression_binds_its_parts_too():
    # An expression that changes an array of the script is a line of the script. The
    # evaluator writes one that changes only what its own function makes.
    line = _assignment(transpile(_HEAD + '''raised() =>
    queue = array.from(5, 10, 2, 3)
    math.pow(queue.remove(-1), queue.remove(-1))
payload = request.security(syminfo.tickerid, "60", raised())
'''), "_req_sec_0")
    (first_held, first), (second_held, second) = _HELD.findall(line)
    assert (first_held, second_held) == ("auto", "auto")
    assert _held_names(line[line.index("pow("):])[:2] == [first, second], line


@pytest.mark.parametrize("statement", [
    'strategy.entry("a", strategy.long, qty = next())',
    "mark = label.new(bar_index, next(), color = color.red)",
])
def test_a_call_with_one_part_that_sees_an_effect_keeps_its_text(statement):
    assert not _BOUND.findall(transpile(f"{_HEAD}{statement}\n"))
