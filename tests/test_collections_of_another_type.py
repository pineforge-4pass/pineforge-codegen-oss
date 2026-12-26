"""An array, a matrix or a map goes only where its own type belongs.

TradingView asks for the declared type (CE10173): recorded is a matrix of ints where a matrix of
floats is declared, and the other pairs of types follow from the same rule. C++ turns none into one
of another type either: but for one, the scripts that are refused here had C++ that did not compile.
The mark ``^`` stands in front of the value that the message points at.
"""

import pytest

from tests import _series_sma_oracle as oracle
from tests.test_joined_elements import _refused
from tests.test_variables_named_like_namespaces import rows


SCRIPT = """//@version=6
strategy("Collections of another type")
type Held
    array<float> prices
type Whole
    array<int> sizes
sizes = array.new<int>(2, 3)
grid = matrix.new<int>(1, 2, 3)
counts = map.new<string, int>()
held = Held.new()
whole = Whole.new(sizes)
made() => array.new<int>(2, 3)
"""


@pytest.mark.parametrize("lines, given, written", [
    # Whole numbers in every place for decimals.
    pytest.param("array<float> x = ^sizes", "array<int>", "array<float>", id="a-variable"),
    pytest.param("var array<float> x = ^sizes", "array<int>", "array<float>", id="a-kept-variable"),
    pytest.param("if close > open\n    array<float> x = ^sizes\n    log.info(str.tostring(x))",
                 "array<int>", "array<float>", id="in-a-block"),
    pytest.param("f() =>\n    array<float> x = ^sizes\n    x.get(0)\ny = f()",
                 "array<int>", "array<float>", id="in-a-function"),
    # The C++ of this one compiled, and the array stored the 1.5 as 1.
    pytest.param("f() =>\n    array<float> x = ^sizes\n    x.push(1.5)\n    x.last()\ny = f()",
                 "array<int>", "array<float>", id="changed-in-a-function"),
    pytest.param("f() =>\n    n = array.from(1, 2)\n    array<float> x = ^n\n    x.get(0)\n"
                 'y = request.security(syminfo.tickerid, "60", f())',
                 "array<int>", "array<float>", id="in-a-request"),
    pytest.param("array<float> x = array.new<float>()\nx := ^sizes",
                 "array<int>", "array<float>", id="a-later-value"),
    pytest.param("x = array.from(1.5)\nx := ^sizes",
                 "array<int>", "array<float>", id="behind-a-first-value"),
    pytest.param("x = Held.new(^sizes)", "array<int>", "array<float>", id="a-new-object"),
    pytest.param("held.prices := ^sizes", "array<int>", "array<float>", id="a-field"),
    pytest.param("array<float> x = close > open ? array.from(1.5) : ^sizes",
                 "array<int>", "array<float>", id="a-choice"),
    pytest.param("array<float> x = if close > open\n    array.from(1.5)\nelse\n    ^sizes",
                 "array<int>", "array<float>", id="an-if"),
    # Whole numbers that a call or a field gives.
    pytest.param("array<float> x = ^made()", "array<int>", "array<float>", id="of-a-function"),
    pytest.param("array<float> x = ^whole.sizes", "array<int>", "array<float>", id="of-a-field"),
    pytest.param("array<float> x = ^sizes.copy()", "array<int>", "array<float>", id="a-copy"),
    pytest.param("array<float> x = ^sizes.sort_indices()",
                 "array<int>", "array<float>", id="sorted-places"),
    pytest.param("array<float> x = ^grid.row(0)", "array<int>", "array<float>", id="a-row"),
    # A matrix and a map of whole numbers.
    pytest.param("matrix<float> x = ^grid", "matrix<int>", "matrix<float>", id="a-matrix"),
    pytest.param("map<string, float> x = ^counts",
                 "map<string,int>", "map<string,float>", id="a-map"),
    # A collection of another kind.
    pytest.param("array<int> x = ^grid", "matrix<int>", "array<int>", id="a-matrix-as-an-array"),
    pytest.param("matrix<int> x = ^sizes", "array<int>", "matrix<int>", id="an-array-as-a-matrix"),
    pytest.param("map<string, int> x = ^grid",
                 "matrix<int>", "map<string,int>", id="a-matrix-as-a-map"),
    pytest.param("array<int> x = ^map.new<string, int>()",
                 "map<string,int>", "array<int>", id="a-new-map-as-an-array"),
])
def test_a_place_takes_no_collection_of_another_type(lines, given, written):
    assert _refused(lines, SCRIPT) == (
        "PF-E2117", f"PineForge cannot store {given} in a place for {written}.")


@pytest.mark.parametrize("lines, given, taken", [
    pytest.param("f(matrix<float> v) => v.rows()\ny = f(^grid)",
                 "matrix<int>", "matrix<float>", id="a-matrix"),
    pytest.param("f(map<string, float> v) => v.size()\ny = f(^counts)",
                 "map<string,int>", "map<string,float>", id="a-map"),
    pytest.param("f(array<int> v) => v.size()\ny = f(^grid)",
                 "matrix<int>", "array<int>", id="a-matrix-as-an-array"),
    pytest.param("method f(float x, matrix<int> v) => x + v.rows()\ny = close.f(^sizes)",
                 "array<int>", "matrix<int>", id="an-array-as-a-matrix"),
])
def test_a_parameter_takes_no_collection_of_another_type(lines, given, taken):
    assert _refused(lines, SCRIPT) == (
        "PF-E2095", f"Cannot call 'f' with an argument of type {given} for {taken} parameter 'v'.")


def test_a_new_matrix_in_a_place_for_an_array_is_read_as_a_matrix():
    # A function's variable has the type of the new matrix in the C++, which has no size().
    # Nothing refused the line.
    # expectation corrected: PF-E5115 at x -> PF-E5035 at the call, because a function's variable
    # gets this message for a method that it doesn't have, as in version 1.16.0.
    assert _refused(
        "f() =>\n    array<int> x = matrix.new<int>(1, 2, 3)\n    x.size^()\ny = f()", SCRIPT
    ) == ("PF-E5035", "Unknown call 'x.size(...)' — 'x' is not a PineForge-supported namespace "
                      "or a user-defined type.")


def test_what_has_the_type_of_the_place_in_the_cpp_is_stored():
    source = """//@version=6
strategy("Whole numbers in a place for decimals")
array<float> made = array.new<int>(2, 3)
array<float> listed = array.from(3, 4)
var array<float> chosen = close > open ? array.from(3, 4) : array.from(3, 5)
matrix<float> grid = matrix.new<int>(1, 1, 3)
array<float> sizes = array.from(-3, 4).abs()
keyed = map.new<int, float>()
keyed.put(1, 2.5)
map<float, float> prices = keyed
inFunction() =>
    matrix<float> own = matrix.new<int>(1, 1, 3)
    own.get(0, 0) / 2
float halves = (made.get(0) / 2 + listed.get(0) / 2 + chosen.get(0) / 2 + grid.get(0, 0) / 2
     + sizes.get(0) / 2 + inFunction())
float price = prices.get(1.0)
"""
    # Six times 1.5.
    assert rows(source, "halves", "price") == [(9, 2.5)] * oracle.BARS


RESULTS = """//@version=6
strategy("What whole numbers make")
type Held
    array<int> sizes
moves = array.from(-3, 4)
grid = matrix.new<int>(1, 1, 2)
held = Held.new(moves)
sized(v) => v.abs()
copied(v) =>
    array<int> own = v.abs()
    own.copy()
"""


@pytest.mark.parametrize("lines, first", [
    pytest.param("array<int> x = moves.abs()", 3, id="a-variable"),
    pytest.param("var array<int> x = array.abs(moves)", 3, id="a-kept-variable"),
    pytest.param("array<int> x = na\nx := close > 0 ? moves.abs() : na", 3, id="a-later-value"),
    pytest.param("other = Held.new(moves.abs())\nx = other.sizes", 3, id="a-new-object"),
    pytest.param("held.sizes := moves.abs()\nx = held.sizes", 3, id="a-field"),
    pytest.param("array<int> x = sized(moves)", 3, id="of-a-function"),
    pytest.param("x = copied(moves)", 3, id="in-a-function"),
    pytest.param("x = moves.abs()\nx := moves", -3, id="whole-numbers-behind-them"),
    # The mean of 1 and 3 is 2 and their deviation 1. An inverse of 2 keeps its half.
    pytest.param("array<int> x = array.from(1, 3).standardize()", -1, id="scores"),
    pytest.param("matrix<int> turned = grid.inv()\nx = turned.row(0)", 0.5, id="an-inverse"),
])
def test_what_whole_numbers_make_goes_among_whole_numbers(lines, first):
    # TradingView types these results by the elements they are made of
    # (``test_function_overload_resolution.py``). The C++ holds them as floats.
    source = f"{RESULTS}{lines}\nfloat seen = x.get(0) / 2\n"
    assert rows(source, "seen") == [(first / 2,)] * oracle.BARS


def test_whole_numbers_with_a_half_among_them_go_among_decimals():
    # The converter holds such an array as decimals.
    source = """//@version=6
strategy("A half in a place for decimals")
type Held
    array<float> prices
n = 5
halves = array.new<int>()
halves.push(n / 2)
held = Held.new(halves)
array<float> prices = halves
float half = held.prices.get(0) + prices.get(0)
"""
    assert rows(source, "half") == [(5,)] * oracle.BARS


def test_a_loop_puts_whole_numbers_among_decimals():
    source = """//@version=6
strategy("What the refusal advises")
sizes = array.from(3, 4)
array<float> prices = array.new<float>()
for size in sizes
    prices.push(size)
prices.push(0.5)
float total = prices.sum()
"""
    # 3 + 4 + 0.5
    assert rows(source, "total") == [(7.5,)] * oracle.BARS
