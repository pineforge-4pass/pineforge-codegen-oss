"""A variable or a parameter may bear the name of a built-in namespace or of one
of the script's own types. The functions of that namespace or type are still
meant, ``math.abs(-3.0)`` beside ``float math``; any other function name is a
method of the value, ``math.bump()``."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu


def rows(source, *members):
    output = run_emitted_tu(
        transpile(source), oracle.per_bar_driver(members),
        opt="-O0", label="variables named like namespaces",
    )
    return oracle.per_bar_rows(output, len(members))


def test_objects_named_like_namespaces_read_their_own_fields():
    # Recorded on TradingView: each object reads its own pf_part. A different
    # value for each one also catches a field read from the wrong object.
    names = (
        "adjustment", "alert", "array", "backadjustment", "barmerge", "barstate",
        "box", "chart", "color", "currency", "dayofweek", "display", "dividends", "earnings",
        "extend", "font", "footprint", "format", "hline", "input", "label", "line",
        "linefill", "location", "log", "map", "math", "matrix", "order", "plot",
        "polyline", "position", "request", "runtime", "scale", "session",
        "settlement_as_close", "shape", "size", "splits", "str", "syminfo", "ta",
        "table", "ticker", "time", "timeframe", "timenow", "volume_row", "xloc", "yloc",
    )
    members = [f"part{i}" for i in range(1, len(names) + 1)]
    source = (
        '//@version=6\nstrategy("Object fields")\ntype Cell\n    int pf_part\n'
        + "".join(f"{name} = Cell.new({i})\n" for i, name in enumerate(names, 1))
        + "".join(f"int {member} = {name}.pf_part\n" for member, name in zip(members, names))
        + 'strategy.entry("L", strategy.long, qty = ' + " + ".join(members) + ")\n"
    )
    assert rows(source, *members) == [tuple(range(1, len(names) + 1))] * oracle.BARS


def test_object_method_is_not_a_namespace_function():
    # Recorded on TradingView: twice belongs to Cell, so math.twice() gives 2.
    source = """//@version=6
strategy("Object method")
type Cell
    int value
method twice(Cell self) => self.value * 2
math = Cell.new(1)
int units = math.twice()
strategy.entry("L", strategy.long, qty = units)
"""
    assert rows(source, "units") == [(2,)] * oracle.BARS


def test_an_object_may_be_named_like_its_type_and_a_namespace():
    # Recorded on TradingView: neither namespace has a function new, so
    # order.new and math.new are the types' own.
    source = """//@version=6
strategy("Objects named like their types")
type order
    float price
type math
    float part
order order = order.new(2.5)
math = math.new(3.5)
float first = order.price
float second = math.part
"""
    assert rows(source, "first", "second") == [(2.5, 3.5)] * oracle.BARS


def test_a_constant_is_read_beside_a_parameter_of_the_same_name():
    # Recorded on TradingView: 2.5/small. The object has no field small, so
    # size.small is the constant.
    source = """//@version=6
strategy("A constant beside a parameter")
type tag
    float factor
read(tag size) => str.tostring(size.factor) + "/" + size.small
int same = read(tag.new(2.5)) == "2.5/small" ? 1 : 0
"""
    assert rows(source, "same") == [(1,)] * oracle.BARS


def test_loop_element_keeps_its_field_beside_a_namespace_constant():
    # The two elements supply 2 and 3. The loop variable shares its name
    # with the day of the week, but value is not a day constant.
    source = """//@version=6
strategy("Object loop")
type Cell
    int value
cells = array.from(Cell.new(2), Cell.new(3))
int total = 0
for dayofweek in cells
    total += dayofweek.value
strategy.entry("L", strategy.long, qty = total)
"""
    assert rows(source, "total") == [(5,)] * oracle.BARS


def test_the_functions_of_the_namespace_are_still_meant():
    """Recorded on TradingView: numbers and a text named like a namespace, each
    read beside a function of that namespace."""
    source = """//@version=6
strategy("values named like namespaces")
float held = strategy.position_size
float math = close - open
float str = close * 2
float array = close * 3
float color = close * 4
float request = close * 5
string strategy = str.repeat("x", 4)
items = array.from(3.0, 8.0)
float distance = math.abs(-3.0)
int letters = str.length("abc")
float listed = array.get(items, 1)
float red = color.r(color.rgb(3, 4, 5))
float asked = request.security(syminfo.tickerid, timeframe.period, 3.0)
float total = math + str + array + color + request
if bar_index == 10
    strategy.entry("r", strategy.long, qty = str.length(strategy))
"""

    assert rows(source, "distance", "letters", "listed", "red", "asked", "total", "held") == [
        (3, 3, 8, 3, 3, close - open_ + close * 14, 4 if bar > 10 else 0)
        for bar, (open_, close) in enumerate(zip(oracle.OPENS, oracle.CLOSES))
    ]


def test_a_collection_is_handed_to_the_functions_of_its_namespace():
    """Recorded on TradingView: a list named array, a map named map and a
    matrix named matrix. By its reference page matrix.concat adds the second
    matrix to the first, here the one named matrix to the other."""
    source = """//@version=6
strategy("collections named like namespaces")
array = array.new<float>()
array.push(array, close)
array.push(array, 2.5)
map = map.new<string, float>()
map.put(map, "a", close)
matrix = matrix.new<float>(1, 1, 2.5)
other = matrix.new<float>(1, 1, 1.0)
matrix.concat(other, matrix)
int amount = array.size(array)
float second = array.get(array, 1)
float named = map.get(map, "a")
float corner = matrix.get(matrix, 0, 0)
int joined = matrix.elements_count(other)
int kept = matrix.elements_count(matrix)
"""

    assert rows(source, "amount", "second", "named", "corner", "joined", "kept") == [
        (2, 2.5, close, 2.5, 2, 1) for close in oracle.CLOSES
    ]


def test_a_list_named_array_keeps_the_methods_of_a_list():
    """A call that does not hand the list over is a method of the list."""
    source = """//@version=6
strategy("a list named array sorts itself")
array = array.from(1.0, 3.0, 2.0)
array.sort(order.descending)
float greatest = array.get(array, 0)
float second = array.max(1)
"""

    assert rows(source, "greatest", "second") == [(3, 2)] * oracle.BARS


def test_a_drawing_is_handed_to_the_functions_of_its_namespace():
    """Recorded on TradingView: a line named line, a box named box, a table
    named table and a text named label."""
    source = """//@version=6
strategy("drawings named like namespaces")
var line line = na
line := line.new(bar_index, low, bar_index + 1, high)
line.set_y1(line, close)
box box = box.new(bar_index, high, bar_index + 1, low)
string label = "here"
mark = label.new(bar_index, high + 1, label)
var table table = table.new(position.top_right, 1, 1)
table.cell(table, 0, 0, label)
float start = line.get_y1(line)
float finish = line.get_y2(line)
float roof = box.get_top(box)
float note = label.get_y(mark)
"""

    assert rows(source, "start", "finish", "roof", "note") == [
        (close, max(open_, close), max(open_, close), max(open_, close) + 1)
        for open_, close in zip(oracle.OPENS, oracle.CLOSES)
    ]


def test_a_block_may_name_its_own_value_like_a_namespace():
    """Recorded on TradingView: the namespace is meant inside the block and
    after it."""
    source = """//@version=6
strategy("a block's values named like namespaces")
float inside = 0.0
upper = line.new(bar_index, 5.0, bar_index + 1, 6.0)
lower = line.new(bar_index, 2.0, bar_index + 1, 3.0)
filled = linefill.new(upper, lower, color.blue)
mark = label.new(bar_index, 3.0, "note")
if bar_index >= 0
    float math = 7.0
    own_read = math
    inside := math.abs(-3.0) + own_read / 10.0
    label label = na
    linefill linefill = na
float after = label.get_y(mark)
float behind = line.get_y1(linefill.get_line1(filled))
"""

    assert rows(source, "inside", "after", "behind") == [(3.7, 3, 5)] * oracle.BARS


def test_a_parameter_may_be_named_like_a_namespace():
    """Recorded on TradingView: a number, a text, a list, a line and an object
    of the script's own type as parameters."""
    source = """//@version=6
strategy("parameters named like namespaces")
type cell
    float price
type Measure
    int small
plus(float math) => math.abs(-3) + math
first(array<float> array) => array.get(array, 0)
top(line line) => line.get_y2(line)
count(string str) => str.length(str)
field(cell math) => math.abs(-1.0) * math.price
units(Measure size) => size.small
kept = array.from(2.5, 4.0)
drawn = line.new(bar_index, low, bar_index + 1, high)
float added = plus(7.0)
float opening = first(kept)
float peak = top(drawn)
int letters = count("abc")
float given = field(cell.new(close))
int amount = units(Measure.new(5))
strategy.entry("L", strategy.long, qty = amount, comment = str.tostring(given))
"""

    # Recorded on TradingView: a parameter can share the namespace's name
    # even beside math.abs or when size.small names the parameter's field.
    assert rows(source, "added", "opening", "peak", "letters", "given", "amount") == [
        (10, 2.5, max(open_, close), 3, close, 5)
        for open_, close in zip(oracle.OPENS, oracle.CLOSES)
    ]


def test_a_drawing_is_placed_by_the_field_of_a_parameter():
    # ``xloc.bar_time`` is the parameter's field, as ``size.small`` is above, and
    # it holds the other axis. A line that is placed by time has no price at a bar.
    source = """//@version=6
strategy("an axis in a field")
type Axis
    string bar_time
placed(Axis xloc) => line.new(0, 2.0, 4, 6.0, xloc = xloc.bar_time)
line drawn = placed(Axis.new(xloc.bar_index))
float beside = line.get_price(drawn, 1)
"""
    assert rows(source, "beside") == [(3,)] * oracle.BARS


def test_a_method_the_namespace_does_not_have_is_the_values_own():
    """Recorded on TradingView: a variable named math calls the script's method
    bump, and its method abs does not take math.abs over. A list, a parameter
    and a function's own variable follow the same rule."""
    source = """//@version=6
strategy("own methods of values named like namespaces")
method bump(float self) => self + 3.0
method abs(float self) => self * 100.0
float math = -close
log = array.new<float>()
log.push(close)
log.push(open)
ticker = array.from(close, open)
grow(float math) => math.bump() + math.abs(-1.0)
measure(float value) =>
    float str = value
    str.bump() + str.length("ab")
float lifted = math.bump()
float distance = math.abs(-2.0)
float bigger = math.max(math, 1.0)
float summed = log.sum()
int digits = str.length(str.tostring(ticker.size()))
float grown = grow(close)
float measured = measure(close)
"""

    # The list named ticker holds two numbers, and "2" is one character long.
    assert rows(
        source, "lifted", "distance", "bigger", "summed", "digits", "grown", "measured") == [
        (3 - close, 2, 1, close + open_, 1, close + 4, close + 5)
        for open_, close in zip(oracle.OPENS, oracle.CLOSES)
    ]


def test_a_type_keeps_its_functions_beside_a_value_of_its_name():
    """Recorded on TradingView: a number beside the type, a number of a block
    that has ended, and an object named like its own type."""
    source = """//@version=6
strategy("types and values of one name")
type cell
    float price
type part
    float price
type coin
    float price
method twice(coin self) => self.price * 2
float cell = 7.0
made = cell.new(3.0)
if bar_index >= 0
    float part = 7.0
ended = part.new(4.0)
coin coin = coin.new(close)
other = coin.new(2.5)
twin = coin.copy(coin)
float live = made.price * 10.0 + cell
float later = ended.price
float own = coin.price
float second = other.price
float doubled = coin.twice()
float copied = twin.price
"""

    assert rows(source, "live", "later", "own", "second", "doubled", "copied") == [
        (37, 4, close, 2.5, close * 2, close) for close in oracle.CLOSES
    ]


def test_a_method_above_the_value_it_is_called_on_is_refused():
    source = """//@version=6
strategy("a value named math, declared too late")
method bump(float self) => self + 3.0
float lifted = math.bump()
float math = close
"""
    with pytest.raises(CompileError) as refused:
        transpile(source)

    diagnostic = refused.value.diagnostics[0]
    assert diagnostic.message == (
        "Variable 'math' is not declared in the current lexical scope before this use."
    )
    assert diagnostic.location.line == 4
