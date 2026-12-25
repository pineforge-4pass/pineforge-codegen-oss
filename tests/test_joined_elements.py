"""A matrix, a row, an array or a map takes only elements that it can hold.

Only whole numbers go among decimals, as on TradingView; from one map to another they do not yet.
Most of the calls that are refused here had C++ that did not compile. The others had some that
made other elements without a word: a decimal lost its fraction among whole numbers, and among
bools, numbers and colors each became one of the others. The mark ``^`` stands in front of the
argument that the message points at.
"""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests import _series_sma_oracle as oracle
from tests.test_array_recorded_values import _texts
from tests.test_variables_named_like_namespaces import rows


KINDS = """//@version=6
strategy("Elements of two types")
type Held
    matrix<int> m
type Other
    float v
made() => matrix.new<int>(1, 2, 3)
whole = matrix.new<int>(1, 2, 3)
part = matrix.new<float>(1, 2, 1.5)
names = matrix.new<string>(1, 2, "a")
held = Held.new(made())
other = Other.new(1.0)
numbers = array.from(1.5)
texts = array.from("a")
keyed = map.new<string, float>()
"""


def _refused(marked: str, script: str = KINDS) -> tuple[str, str]:
    """The code and the message of the refusal, which stands at the mark."""
    before, after = (script + marked + "\n").split("^")
    with pytest.raises(CompileError) as error:
        transpile(before + after)
    found = error.value.diagnostics[0]
    lines = before.split("\n")
    assert (found.location.line, found.location.col) == (len(lines), len(lines[-1]) + 1)
    return found.code, found.message


@pytest.mark.parametrize("line, function, second, first", [
    pytest.param("whole.concat(^part)", "matrix.concat", "matrix<float>", "matrix<int>",
                 id="decimals-below-whole-numbers"),
    pytest.param("matrix.concat(id2 = ^part, id1 = whole)", "matrix.concat", "matrix<float>",
                 "matrix<int>", id="by-name"),
    pytest.param("part.concat(^matrix.new<bool>(1, 2, true))", "matrix.concat", "matrix<bool>",
                 "matrix<float>", id="bools"),
    pytest.param("names.concat(^made())", "matrix.concat", "matrix<int>", "matrix<string>",
                 id="out-of-a-function"),
    pytest.param("held.m.concat(^part)", "matrix.concat", "matrix<float>", "matrix<int>",
                 id="to-a-field"),
    pytest.param("matrix.concat(whole, ^close > open ? part : part.copy())", "matrix.concat",
                 "matrix<float>", "matrix<int>", id="a-choice"),
    pytest.param("x = (close > open ? whole : made()).concat(^part)", "matrix.concat",
                 "matrix<float>", "matrix<int>", id="to-a-choice"),
    pytest.param("matrix.new<Held>(1, 1, held).concat(^matrix.new<Other>(1, 1, other))",
                 "matrix.concat", "matrix<Other>", "matrix<Held>", id="objects"),
    pytest.param("whole.add_row(^array.from(1.5, 2))", "matrix.add_row", "array<float>",
                 "matrix<int>", id="a-row-of-decimals"),
    pytest.param("matrix.add_col(whole, 0, array_id = ^numbers)", "matrix.add_col",
                 "array<float>", "matrix<int>", id="a-column-of-decimals"),
    pytest.param("x = array.from(1, 2).concat(^numbers)", "array.concat", "array<float>",
                 "array<int>", id="decimals-behind-whole-numbers"),
    pytest.param('whole.add_row(^array.from("a", "b"))', "matrix.add_row", "array<string>",
                 "matrix<int>", id="a-row-of-texts"),
    pytest.param("numbers.concat(^texts)", "array.concat", "array<string>", "array<float>",
                 id="texts-behind-numbers"),
    pytest.param("array.concat(id2 = ^numbers, id1 = texts)", "array.concat", "array<float>",
                 "array<string>", id="numbers-behind-texts"),
    pytest.param("array.from(held).concat(^array.from(other))", "array.concat", "array<Other>",
                 "array<Held>", id="an-array-of-objects"),
    pytest.param("array.from(true).concat(^numbers)", "array.concat", "array<float>",
                 "array<bool>", id="numbers-behind-bools"),
    pytest.param("numbers.concat(^array.from(color.red))", "array.concat", "array<color>",
                 "array<float>", id="colors-behind-numbers"),
    pytest.param("whole.add_row(^array.from(true, false))", "matrix.add_row", "array<bool>",
                 "matrix<int>", id="a-row-of-bools"),
    pytest.param("keyed.put_all(^map.new<string, string>())", "map.put_all",
                 "map<string,string>", "map<string,float>", id="a-map-of-texts"),
    pytest.param("map.put_all(id2 = ^map.new<string, int>(), id = keyed)", "map.put_all",
                 "map<string,int>", "map<string,float>", id="a-map-of-whole-numbers"),
    pytest.param("keyed.put_all(^map.new<int, float>())", "map.put_all", "map<int,float>",
                 "map<string,float>", id="a-map-with-other-keys"),
])
def test_elements_of_another_type_are_not_joined(line, function, second, first):
    assert _refused(line) == ("PF-E2115", f"{function}() cannot join {second} to {first}.")


def test_a_function_without_types_is_refused_for_the_call_that_does_not_fit():
    function = "joined(a, b) =>\n    a.concat({}b)\n    a.rows()\n"
    fits = "one = joined(part, matrix.new<float>(1, 2, 2.5))\n"
    transpile(KINDS + function.format("") + fits)
    assert _refused(function.format("^") + fits + "two = joined(whole, part)") == (
        "PF-E2115", "matrix.concat() cannot join matrix<float> to matrix<int>.")


def test_each_copy_of_a_function_joins_two_of_its_own_type():
    source = """//@version=6
strategy("One type in each call")
joined(a, b) =>
    a.concat(b)
    a.rows()
int wholes = joined(matrix.new<int>(1, 2, 3), matrix.new<int>(2, 2, 4))
int parts = joined(matrix.new<float>(1, 2, 1.5), matrix.new<float>(1, 2, 2.5))
"""
    # One row and two more, one row and one more.
    assert rows(source, "wholes", "parts") == [(3, 2)] * oracle.BARS


@pytest.mark.parametrize("line, function, given, taken, name", [
    pytest.param("x = part.mult(^names)", "matrix.mult", "matrix<string>", "matrix<float>", "id2",
                 id="mult-by-a-matrix-of-texts"),
    pytest.param("x = matrix.mult(part, ^keyed)", "matrix.mult", "map<string,float>",
                 "matrix<float>", "id2", id="mult-by-a-map"),
    pytest.param("x = matrix.mult(part, ^texts)", "matrix.mult", "array<string>", "matrix<float>",
                 "id2", id="mult-by-an-array-of-texts"),
    pytest.param('x = part.mult(^"a")', "matrix.mult", "string", "matrix<float>", "id2",
                 id="mult-by-a-text"),
    pytest.param('x = matrix.sum(whole, ^"a")', "matrix.sum", "string", "matrix<int>", "id2",
                 id="sum-with-a-text"),
    pytest.param("x = part.diff(^true)", "matrix.diff", "bool", "matrix<float>", "id2",
                 id="diff-with-a-bool"),
    pytest.param("x = matrix.kron(part, ^2)", "matrix.kron", "int", "matrix<float>", "id2",
                 id="kron-with-a-number"),
    pytest.param("part.add_row(0, ^5)", "matrix.add_row", "int", "array<float>", "array_id",
                 id="a-number-as-a-row"),
    pytest.param("numbers.concat(^part)", "array.concat", "matrix<float>", "array<float>", "id2",
                 id="a-matrix-behind-an-array"),
    pytest.param("keyed.put_all(^numbers)", "map.put_all", "array<float>", "map<string,float>",
                 "id2", id="an-array-into-a-map"),
    pytest.param("x = array.covariance(numbers, ^texts)", "array.covariance", "array<string>",
                 "array<float>", "id2", id="covariance-with-texts"),
    *(pytest.param(f'x = numbers.{search}(^"a")', f"array.{search}", "string", "float", "val",
                   id=search)
      for search in ("binary_search", "binary_search_leftmost", "binary_search_rightmost")),
])
def test_a_value_that_the_function_cannot_calculate_with(line, function, given, taken, name):
    assert _refused(line) == (
        "PF-E2095", f"Cannot call '{function}' with an argument of type {given} for {taken} "
                    f"parameter '{name}'.")


def test_whole_numbers_go_among_decimals():
    # Recorded on TradingView with this text: a matrix, an array and a row of whole numbers
    # become decimals where they join some.
    _texts("""half = 0.5
joined = matrix.new<float>(1, 2, 1.0 + half)
joined.concat(matrix.new<int>(1, 2, 3))
listed = array.from(1.0 + half, 2.0 + half)
listed.concat(array.from(3, 4))
rowed = matrix.new<float>(1, 2, 1.0 + half)
rowed.add_row(1, array.from(3, 4))
listed.push(1.0 + half)
joined.set(1, 1, 2.0 + half)
rowed.set(1, 0, 2.0 + half)
shown = "joined=" + str.tostring(joined.rows()) + "x" + str.tostring(joined.columns())
shown += ":" + str.tostring(joined.get(0, 0)) + "," + str.tostring(joined.get(1, 0))
shown += "," + str.tostring(joined.get(1, 1)) + " listed=" + listed.join(",")
shown += " rowed=" + str.tostring(rowed.rows()) + "x" + str.tostring(rowed.columns())
shown += ":" + str.tostring(rowed.get(1, 0)) + "," + str.tostring(rowed.get(1, 1))
""", {
        "shown": "joined=2x2:1.5,3,2.5 listed=1.5,2.5,3.0,4.0,1.5 rowed=2x2:2.5,4",
    }, "whole numbers among decimals")


def test_each_way_to_join_whole_numbers_to_decimals():
    # These forms were refused until the recording above showed that TradingView takes them.
    source = KINDS + """matrix.concat(id2 = whole, id1 = part)
part.concat(made())
matrix.concat(part, close > open ? whole : made())
grown = (close > open ? part : part.copy()).concat(whole)
grown.add_row(0, array.from(4, 5))
matrix.add_col(grown, 0, array_id = array.from(1, 2, 3, 4, 5, 6))
int height = grown.rows()
int width = grown.columns()
float total = grown.sum()
"""
    # One row of 1.5 and four of 3, the row 4 5, and a column that adds up to 21.
    assert rows(source, "height", "width", "total") == [(6, 3, 57)] * oracle.BARS


def test_a_missing_whole_number_stays_missing_among_decimals():
    source = """//@version=6
strategy("A missing whole number among decimals")
gaps = matrix.new<int>(1, 2, 3)
gaps.set(0, 1, na)
part = matrix.new<float>(1, 2, 1.5)
part.concat(gaps)
part.add_row(2, array.from(4, na))
int missing = (na(part.get(1, 1)) ? 1 : 0) + (na(part.get(2, 1)) ? 10 : 0)
float present = part.get(1, 0) + part.get(2, 0)
"""
    assert rows(source, "missing", "present") == [(11, 7)] * oracle.BARS
