"""What goes into an array, a matrix or a map has the type of its elements.

TradingView asks for that type (CE10123). Recorded are an array in place of an element
(``tests/test_array_history.py``), 1.5 pushed into an array of ints (the row ``push`` below) and a
number as the first value of an array and of a matrix of bools. The other pairs of types follow from
the same rule. Only an int goes in as another type, a float. The mark ``^`` stands in front of the
place that the message points at.
"""

import pytest

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests.test_joined_elements import _refused
from tests.test_variables_named_like_namespaces import rows


SCRIPT = """//@version=6
strategy("Elements of one type")
type Held
    array<int> sizes
sizes = array.new<int>(2, 3)
grid = matrix.new<int>(1, 2, 3)
counts = map.new<string, int>()
held = Held.new(array.from(1, 2))
"""


@pytest.mark.parametrize("line, function, name", [
    pytest.param("sizes.push(^1.5)", "array.push", "value", id="push"),
    pytest.param("array.unshift(sizes, ^close)", "array.unshift", "value", id="unshift"),
    pytest.param("sizes.insert(0, ^close / 2)", "array.insert", "value", id="insert"),
    pytest.param("sizes.set(value = ^1.5, index = 0)", "array.set", "value", id="set-by-name"),
    pytest.param("array.fill(sizes, ^ta.sma(close, 2), 0, 1)", "array.fill", "value", id="fill"),
    pytest.param("held.sizes.push(^1.5)", "array.push", "value", id="into-a-field"),
    pytest.param("grid.set(0, 1, ^math.sqrt(4))", "matrix.set", "value", id="matrix-set"),
    pytest.param("matrix.fill(grid, ^1.5)", "matrix.fill", "value", id="matrix-fill"),
    pytest.param('counts.put("a", ^volume)', "map.put", "value", id="map-put"),
    pytest.param("x = array.new<int>(2, ^1.5)", "array.new", "initial_value", id="new"),
    pytest.param("x = array.new_int(initial_value = ^1.5, size = 2)", "array.new_int",
                 "initial_value", id="new-by-its-older-name"),
    pytest.param("x = matrix.new<int>(1, 2, ^1.5)", "matrix.new", "initial_value",
                 id="new-matrix"),
])
def test_a_decimal_does_not_go_among_whole_numbers(line, function, name):
    assert _refused(line, SCRIPT) == (
        "PF-E2095",
        f"Cannot call '{function}' with an argument of type float for int parameter '{name}'.")


EVERY_TYPE = """//@version=6
strategy("Elements of every type")
type Held
    float v
type Other
    float v
enum Side
    buy
enum Size
    small
sizes = array.from(1, 2)
prices = array.from(1.5, 2.5)
names = array.from("a", "b")
flags = array.from(true, false)
shades = array.from(color.red, color.blue)
objects = array.from(Held.new(1.0))
lines = array.new<line>()
sides = array.new<Side>()
words = matrix.new<string>(1, 2, "a")
marks = matrix.new<bool>(1, 2, true)
by_name = map.new<string, float>()
by_number = map.new<int, string>()
by_price = map.new<float, bool>()
"""


@pytest.mark.parametrize("line, function, name, given, wanted", [
    pytest.param('prices.push(^"a")', "array.push", "value", "string", "float",
                 id="a-text-among-numbers"),
    pytest.param("prices.unshift(^close > open)", "array.unshift", "value", "bool", "float",
                 id="a-bool-among-numbers"),
    pytest.param("sizes.insert(0, ^color.red)", "array.insert", "value", "color", "int",
                 id="a-color-among-numbers"),
    pytest.param("prices.push(^Side.buy)", "array.push", "value", "Side", "float",
                 id="an-enum-among-numbers"),
    pytest.param("prices.push(^objects.first())", "array.push", "value", "Held", "float",
                 id="an-object-among-numbers"),
    pytest.param("prices.push(^array.from(1.5))", "array.push", "value", "array<float>", "float",
                 id="a-list-among-numbers"),
    pytest.param("names.set(0, ^65)", "array.set", "value", "int", "string",
                 id="a-number-among-texts"),
    pytest.param("names.fill(^true)", "array.fill", "value", "bool", "string",
                 id="a-bool-among-texts"),
    pytest.param("names.set(1, ^color.red)", "array.set", "value", "color", "string",
                 id="a-color-among-texts"),
    pytest.param("flags.push(^1)", "array.push", "value", "int", "bool",
                 id="a-whole-number-among-bools"),
    pytest.param("flags.set(0, ^close)", "array.set", "value", "float", "bool",
                 id="a-decimal-among-bools"),
    pytest.param("shades.push(^0)", "array.push", "value", "int", "color",
                 id="a-number-among-colors"),
    pytest.param("shades.fill(^true)", "array.fill", "value", "bool", "color",
                 id="a-bool-among-colors"),
    pytest.param("objects.push(^Other.new(1.0))", "array.push", "value", "Other", "Held",
                 id="an-object-of-another-type"),
    pytest.param("objects.set(0, ^1)", "array.set", "value", "int", "Held",
                 id="a-number-among-objects"),
    pytest.param("lines.push(^label.new(bar_index, close))", "array.push", "value", "label",
                 "line", id="a-label-among-lines"),
    pytest.param("sides.push(^Size.small)", "array.push", "value", "Size", "Side",
                 id="another-enum"),
    pytest.param("words.set(0, 0, ^0)", "matrix.set", "value", "int", "string",
                 id="a-zero-in-a-matrix-of-texts"),
    pytest.param("marks.fill(^close)", "matrix.fill", "value", "float", "bool",
                 id="a-number-in-a-matrix-of-bools"),
    pytest.param('by_name.put("a", ^"b")', "map.put", "value", "string", "float",
                 id="a-text-in-a-map-of-numbers"),
    # The first value of a new one.
    pytest.param("x = array.new_bool(2, ^0)", "array.new_bool", "initial_value", "int", "bool",
                 id="a-new-array-of-bools"),
    pytest.param("x = matrix.new<bool>(1, 1, ^close)", "matrix.new", "initial_value", "float",
                 "bool", id="a-new-matrix-of-bools"),
    pytest.param("x = array.new<color>(1, ^0)", "array.new", "initial_value", "int", "color",
                 id="a-new-array-of-colors"),
    # What is looked for.
    pytest.param("x = sizes.includes(^1.5)", "array.includes", "value", "float", "int",
                 id="includes"),
    pytest.param("x = names.indexof(^1)", "array.indexof", "value", "int", "string",
                 id="indexof"),
    pytest.param("x = array.lastindexof(flags, ^1)", "array.lastindexof", "value", "int", "bool",
                 id="lastindexof"),
    # The key of a map.
    pytest.param('by_number.put(^1.5, "a")', "map.put", "key", "float", "int",
                 id="put-by-a-decimal"),
    pytest.param("x = by_number.get(^close)", "map.get", "key", "float", "int",
                 id="get-by-a-decimal"),
    pytest.param('x = map.contains(by_number, ^"a")', "map.contains", "key", "string", "int",
                 id="contains-a-text"),
    pytest.param("by_name.remove(key = ^1)", "map.remove", "key", "int", "string",
                 id="remove-by-a-number"),
    pytest.param('by_number.put(^true, "a")', "map.put", "key", "bool", "int",
                 id="put-by-a-bool"),
])
def test_a_value_of_another_type_does_not_go_among_the_elements(
        line, function, name, given, wanted):
    assert _refused(line, EVERY_TYPE) == (
        "PF-E2095",
        f"Cannot call '{function}' with an argument of type {given} for {wanted} parameter "
        f"'{name}'.")


@pytest.mark.parametrize("line", [
    pytest.param("prices.push(1)", id="a-whole-number-among-decimals"),
    pytest.param("x = prices.includes(2)", id="a-search-for-a-whole-number"),
    pytest.param("by_price.put(1, true)", id="a-whole-number-as-a-decimal-key"),
    # What is missing goes in everywhere but among bools.
    pytest.param("names.push(na)", id="na"),
    pytest.param("shades.push(close > open ? na : na)", id="a-choice-of-two-na"),
    pytest.param("by_number.put(na, na)", id="na-as-a-key"),
    # The type of these isn't certain.
    pytest.param('names.push(input("a"))', id="an-input-of-a-text"),
    pytest.param("flags.push(input(true))", id="an-input-of-a-bool"),
    pytest.param("shades.push(input(color.red))", id="an-input-of-a-color"),
    pytest.param("same(v) => v\nflags.push(same(1))", id="out-of-a-function-without-types"),
    # The script's own method, not the built-in one.
    pytest.param("method indexof(array<float> xs, string word) => xs.size() + str.length(word)\n"
                 'x = prices.indexof("a")', id="a-method-named-like-a-built-in-one"),
])
def test_what_fits_and_what_is_not_certain_is_taken(line):
    assert transpile(EVERY_TYPE + line + "\n")


@pytest.mark.parametrize("line, name, declared, given, example", [
    pytest.param("^array<int> x = array.from(1.5, 2)", "x", "array<int>", "array<float>",
                 "array.new<int>()", id="first-value"),
    pytest.param("^matrix<int> x = matrix.new<float>(1, 1, 1.5)", "x", "matrix<int>",
                 "matrix<float>", "matrix.new<int>()", id="first-matrix"),
    pytest.param("^map<string, int> x = map.new<string, float>()", "x", "map<string,int>",
                 "map<string,float>", "map.new<string,int>()", id="first-map"),
    pytest.param("^sizes := array.from(close)", "sizes", "array<int>", "array<float>",
                 "array.new<int>()", id="later-value"),
    pytest.param("^held.sizes := array.from(close)", "sizes", "array<int>", "array<float>",
                 "array.new<int>()", id="field"),
    pytest.param("^array<bool> x = array.from(1, 0)", "x", "array<bool>", "array<int>",
                 "array.new<bool>()", id="numbers-for-bools"),
    pytest.param("^array<string> x = array.new<color>(1)", "x", "array<string>", "array<color>",
                 "array.new<string>()", id="colors-for-texts"),
    pytest.param("^map<int, float> x = map.new<string, float>()", "x", "map<int,float>",
                 "map<string,float>", "map.new<int,float>()", id="other-keys"),
])
def test_a_list_does_not_go_where_another_type_is_declared(line, name, declared, given, example):
    assert _refused(line, SCRIPT) == (
        "PF-E2107",
        f'Cannot assign a value of the "{given}" type to the "{name}" variable. '
        f'The variable is declared with the "{declared}" type. Use a value such as {example}.')


@pytest.mark.parametrize("line, function, name", [
    pytest.param("x = Held.new(^array.from(1.5))", "Held.new", "sizes", id="a-new-object"),
    pytest.param("f(array<int> list) => list.size()\nx = f(^array.from(1.5))", "f", "list",
                 id="a-function"),
])
def test_a_list_of_decimals_is_no_argument_for_whole_numbers(line, function, name):
    assert _refused(line, SCRIPT) == (
        "PF-E2095",
        f"Cannot call '{function}' with an argument of type array<float> for array<int> "
        f"parameter '{name}'.")


# One function stores what it is given, and another one hands a list on to it.
ADD = "add(list, value) =>\n    list.push({}value)\n    list.size()\n"
FILL = "fill(list) => add(list, 1.5)\n"
FITS = "a = add(array.new<float>(), 1.5)\nb = add(sizes, 1)\nc = fill(array.new<float>())\n"


@pytest.mark.parametrize("line", ["d = add(sizes, 1.5)\n", "d = fill(sizes)\n"],
                         ids=["called-by-the-script", "called-by-a-function"])
def test_a_function_without_types_is_refused_for_the_call_that_does_not_fit(line):
    transpile(SCRIPT + ADD.format("") + FILL + FITS)
    assert _refused(ADD.format("^") + FILL + FITS + line, SCRIPT) == (
        "PF-E2095",
        "Cannot call 'array.push' with an argument of type float for int parameter 'value'.")


def test_half_of_a_whole_number_goes_into_every_collection():
    # Recorded on TradingView for a new array, push and put: 5 / 2 is an int to the type check,
    # and the array holds 2.5. The other calls follow from the same rule.
    source = """//@version=6
strategy("Halves among whole numbers")
n = bar_index < 0 ? 4 : 5
sizes = array.new<int>(1, 1)
sizes.unshift(n / 2)
sizes.insert(1, n / 2)
sizes.set(2, n / 2)
sizes.concat(array.from(n / 2, 1))
float listed = sizes.sum()
grid = matrix.new<int>(1, 2, 1)
grid.add_row(1, array.from(n / 2, 1))
grid.add_col(0, array.from(n / 2, n / 2))
grid.set(0, 1, n / 2)
float above = grid.get(0, 0) + grid.get(0, 1) + grid.get(0, 2)
float below = grid.get(1, 0) + grid.get(1, 1) + grid.get(1, 2)
"""
    # The array holds 2.5 2.5 2.5 2.5 1, and each row of the matrix 2.5 2.5 1.
    assert rows(source, "listed", "above", "below") == [(11, 6, 6)] * oracle.BARS


@pytest.mark.parametrize("value", [
    pytest.param("same(1.5)", id="out-of-a-function-without-types"),
    pytest.param("input(5)", id="an-input-without-a-type"),
])
def test_a_value_whose_type_is_not_certain_is_taken(value):
    assert transpile(SCRIPT + f"same(v) => v\nsizes.push({value})\n")


def test_a_missing_decimal_stays_missing_where_its_type_is_not_certain():
    # Of its eleven levels "DM" has three, and the others are na.
    source = """//@version=6
strategy("Levels behind whole numbers")
sizes = array.from(1, 2)
sizes.concat(ta.pivot_point_levels("DM", timeframe.change("1D")))
int missing = na(sizes.last()) ? 1 : 0
"""
    # C++ leaves open which whole number it makes of a missing decimal.
    assert "std::vector<int> _pf_result;" in transpile(source)
    assert rows(source, "missing") == [(1,)] * oracle.BARS
