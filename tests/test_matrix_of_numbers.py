"""A matrix function takes every matrix of numbers, whatever gives the matrix.

``matrix.det(x)`` and ``x.det()`` are one call: ``x`` is a name, a field, the
result of a call, the field of an element or a selection, and its numbers are
floats or ints. ``matrix.mult`` takes a matrix, a number or an array.
"""

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import run_emitted_tu
from tests.test_matrix_call_receiver import DRIVER, EVERY_FUNCTION


HEADER = '//@version=6\nstrategy("matrix of numbers")\n'

# The matrix [[4, 1], [1, 3]], and the places that hold it.
MATRIX = """make() =>
    m = matrix.new<{element}>(2, 2, 1)
    matrix.set(m, 0, 0, 4)
    matrix.set(m, 1, 1, 3)
    m
type Holder
    matrix<{element}> m
named = make()
held = Holder.new(make())
holders = array.from(held)
"""
PLACES = ("make()", "named", "held.m", "holders.get(0).m", "(bar_index > 5 ? held.m : named)")


def _observed(body: str, element: str = "float") -> str:
    source = HEADER + MATRIX.replace("{element}", element) + body
    return run_emitted_tu(transpile(source), DRIVER, opt="-O0", label="matrix of numbers").strip()


@pytest.mark.parametrize("element", ["float", "int"])
def test_both_call_forms_read_the_matrix_of_every_place(element):
    # ``matrix.diff(make(), make())`` in its other form is ``make().diff(make())``.
    asked = [
        (form.replace("make()", place), str(value))
        for expression, value in EVERY_FUNCTION
        for form in (expression, re.sub(r"matrix\.(\w+)\(make\(\)(?:, )?", r"make().\1(", expression))
        for place in PLACES]
    body = 'observed = ""\n' + "".join(
        f'observed += str.tostring(math.round({call})) + ","\n' for call, _ in asked)
    seen = _observed(body, element).split(",")
    assert list(zip((call for call, _ in asked), seen)) == asked


# A matrix times an array gives one element per row, the row times the array:
# [[4, 1], [1, 3]] * [1, 2] = [4 * 1 + 1 * 2, 1 * 1 + 3 * 2] = [6, 7].
@pytest.mark.parametrize("element, body, expected", [
    pytest.param("float", "product = matrix.mult(named, array.from(1.0, 2.0))\n", "6,7", id="floats"),
    pytest.param("float", "product = held.m.mult(array.from(1.0, 2.0))\n", "6,7", id="method"),
    pytest.param("float", "product = matrix.mult(id2 = array.from(1.0, 2.0), id1 = named)\n",
                 "6,7", id="by name"),
    pytest.param("float", "var product = matrix.mult(make(), array.from(1.0, 2.0))\n", "6,7", id="var"),
    pytest.param("float", "array<float> product = na\nif bar_index >= 0\n"
                 "    product := matrix.mult(named, array.from(1, 2))\n", "6,7", id="ints beside floats"),
    pytest.param("float", "times(matrix<float> m, array<float> xs) =>\n"
                 "    result = matrix.mult(m, xs)\n"
                 "    result\n"
                 "product = times(named, array.from(1.0, 2.0))\n", "6,7", id="in a function"),
    pytest.param("int", "array<int> product = matrix.mult(named, array.from(1, 2))\n", "6,7", id="ints"),
    # 4 * 1.5 + 1 * 0.5 and 1 * 1.5 + 3 * 0.5.
    pytest.param("int", "product = matrix.mult(named, array.from(1.5, 0.5))\n", "6.5,3",
                 id="floats beside ints"),
    # [[1, 1, 5], [1, 1, 1]] * [1, 2, 3] = [1 + 2 + 15, 1 + 2 + 3].
    pytest.param("float", "wide = matrix.new<float>(2, 3, 1.0)\nwide.set(0, 2, 5.0)\n"
                 "product = wide.mult(array.from(1.0, 2.0, 3.0))\n", "18,6", id="more columns than rows"),
])
def test_a_matrix_times_an_array_is_an_array(element, body, expected):
    read = ('observed = product.size() == 2 ? '
            'str.tostring(product.get(0)) + "," + str.tostring(product.get(1)) : "size"\n')
    assert _observed(body + read, element) == expected


@pytest.mark.parametrize("element, body, expected", [
    # The product [6, 7] handed on: 6 + 7.
    pytest.param("float", "total(array<float> xs) => xs.sum()\n"
                 "observed = total(matrix.mult(named, array.from(1.0, 2.0)))\n", "13",
                 id="handed to a function"),
    # A product with a missing number is missing.
    pytest.param("float", "product = matrix.mult(named, array.from(na, 2.0))\n"
                 "observed = na(product.get(0)) and na(product.get(1)) ? 1 : 0\n", "1",
                 id="a missing float"),
    pytest.param("int", "int missing = na\nproduct = matrix.mult(named, array.from(missing, 2))\n"
                 "observed = na(product.get(0)) and na(product.get(1)) ? 1 : 0\n", "1",
                 id="a missing int"),
    # Four ones: their sum, and the sum of [1 + 2, 1 + 2].
    pytest.param("int", "ones() => matrix.new<int>(2, 2, 1)\n"
                 'observed = request.security(syminfo.tickerid, "15", matrix.sum(ones()) * 100 '
                 "+ array.sum(matrix.mult(ones(), array.from(1, 2))))\n", "406",
                 id="in a request"),
])
def test_the_product_is_an_array_like_any_other(element, body, expected):
    assert _observed(body, element) == expected


RIGHT_SIDES = {
    # A number that can be missing is a double already
    # (docs/reference/known-codegen-quirks.md, 9).
    "scalar": ("matrix.{method}(leftMatrix, int(na))",
               r"leftMatrix.*std::trunc\(na<double>\(\)\)"),
    "element": ("leftMatrix.{method}(id2 = items.get(0))", r"^ +std::vector<double> items;"),
    # An array can have elements of any type, so each one is asked.
    "array": ("matrix.{method}(id2 = items, id1 = leftMatrix)",
              r"leftMatrix.*is_na\((\w+)\) \? na<double>\(\) : \(double\)\1\b"),
}


# expectation corrected: diff and sum of a matrix and an array are converted -> refused, below in
# test_an_array_and_a_map_are_no_second_matrix, because only matrix.mult takes an array: the
# others take a matrix or a number (docs/reference/support-contracts.md). That C++ never compiled.
@pytest.mark.parametrize("method, call, missing", [
    pytest.param(method, *RIGHT_SIDES[side], id=f"{side}-{method}")
    for side in RIGHT_SIDES for method in ("mult", "diff", "sum")
    if side != "array" or method == "mult"])
def test_matrix_arithmetic_preserves_integer_na_on_the_right(method, call, missing):
    cpp = transpile(HEADER + (
        "leftMatrix = matrix.new<float>(1, 1, 2.0)\n"
        "items = array.new<int>(1)\n"
        f"result = {call.format(method=method)}\n"))
    # An unfilled int element is missing, just like int(na).
    assert any(re.search(missing, line) for line in cpp.splitlines())


def test_sums_and_products_of_ints_are_ints():
    # m = [[4, 1], [1, 3]]: 4 * 4 + 1 * 1 = 17 in the square and in m * m,
    # 4 + 4, 4 - 1, 4 * 2, and 4 * 4 in the Kronecker product.
    body = (
        "matrix<int> product = matrix.mult(named, named)\n"
        "matrix<int> sums = named.sum(named)\n"
        "matrix<int> less = matrix.diff(named, 1)\n"
        "var matrix<int> twice = make().mult(2)\n"
        "matrix<int> power = matrix.pow(named, 2)\n"
        "matrix<int> blocks = named.kron(named)\n"
        # The inverse is [[3, -1], [-1, 4]] / 11, and 4 + 0.5 is no int.
        "matrix<float> inverse = matrix.inv(named)\n"
        "matrix<float> half = matrix.sum(named, 0.5)\n"
        "matrix<int> hole = matrix.new<int>(1, 1, na)\n"
        "missing = na(matrix.sum(hole, 1).get(0, 0)) ? 1 : 0\n"
        "observed = " + ' + "," + '.join(f"str.tostring({value})" for value in (
            "product.get(0, 0)", "sums.get(0, 0)", "less.get(0, 0)", "twice.get(0, 0)",
            "power.get(0, 0)", "blocks.get(0, 0)", "math.round(inverse.get(0, 0) * 1100)",
            "half.get(0, 0)", "missing")) + "\n")
    assert _observed(body, "int") == "17,8,3,8,17,16,300,4.5,1"


def test_ints_beside_floats_in_one_sum_and_one_product():
    # Recorded on TradingView: 1 + 0.5, then 1 * 0.5 + 1 * 0.5 by a matrix and
    # by an array.
    body = (
        "whole = matrix.new<int>(2, 2, 1)\n"
        "part = matrix.new<float>(2, 2, 0.5)\n"
        "observed = " + ' + "," + '.join(f"str.tostring({value})" for value in (
            "matrix.sum(whole, part).get(0, 0)", "matrix.mult(whole, part).get(0, 0)",
            "matrix.mult(whole, array.from(0.5, 0.5)).get(0)")) + "\n")
    assert _observed(body) == "1.5,1,1"


@pytest.mark.parametrize("given, given_type", [
    ("matrix.new<bool>(2, 2, true)", "matrix<bool>"),
    ('matrix.new<string>(2, 2, "a")', "matrix<string>"),
    ("array.from(1.0, 2.0)", "array<float>"),
])
def test_a_number_function_refuses_what_is_no_matrix_of_numbers(given, given_type):
    with pytest.raises(CompileError) as error:
        transpile(HEADER + f"x = matrix.det({given})\n")
    found = error.value.diagnostics[0]
    assert (found.code, found.location.line) == ("PF-E2095", 3)
    assert f"type {given_type} for matrix<float> parameter 'id'" in found.message


@pytest.mark.parametrize("call, column", [
    ("matrix.sum(m, {})", 19), ("m.sum({})", 11), ("matrix.diff(m, {})", 20),
    ("matrix.kron(m, {})", 20), ("matrix.concat(m, {})", 22),
])
@pytest.mark.parametrize("given, given_type", [
    ("array.from(1.0, 2.0)", "array<float>"),
    ("array.new<int>(1)", "array<int>"),
    ("map.new<string, float>()", "map<string,float>"),
])
def test_an_array_and_a_map_are_no_second_matrix(call, column, given, given_type):
    # Only matrix.mult takes an array. The C++ of the others did not compile.
    with pytest.raises(CompileError) as error:
        transpile(HEADER + "m = matrix.new<float>(2, 2, 1.0)\n"
                  f"held = {given}\nx = {call.format('held')}\n")
    found = error.value.diagnostics[0]
    assert found.code == "PF-E2095"
    assert (found.location.line, found.location.col) == (5, column)
    assert f"type {given_type} for matrix<float> parameter 'id2'" in found.message


def test_every_array_a_built_in_makes_can_be_handed_to_a_function():
    # The levels of the bar before, 105, 98 and 102: the pivot is a third of
    # their sum, 305.
    body = ("first(array<float> xs) => xs.get(0)\n"
            'observed = math.round(first(ta.pivot_point_levels("Traditional", true)) * 3)\n')
    assert _observed(body) == "305"
