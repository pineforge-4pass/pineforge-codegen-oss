"""Collection keywords bind by position; array history at a callable boundary.

Keyword arguments of the matrix methods and the checked array methods bind to
their own parameter slot, the omitted optional parameters taking their
defaults in place; a keyword the lowering does not consume is refused with the
diagnostic the namespace already reports for a call that does not bind. An
array history passed to a function or method preserves its missing ID,
whatever the function reads of it.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.collection_history import (
    CONCAT_HISTORY_PREFIX, CONCAT_HISTORY_SUFFIX, CONCAT_NA_PREFIX, CONCAT_NA_SUFFIX,
    NA_MATRIX_MESSAGE,
)
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp, run_emitted_tu
from tests._e2e import (
    Build, assert_run_stopped_with, chart_feed_head, execute_all, ok,
    skip_unless_e2e_env, trade_count,
)
from tests.test_matrix_arithmetic_overloads import HEADER, witness
from tests.test_string_split_empty_separator import DRIVER


# Rows [10, 1] and [20, 0].
MATRIX = """m1 = matrix.new<float>(2, 2, 0.0)
m1.set(0, 0, 10.0)
m1.set(1, 0, 20.0)
m1.set(0, 1, 1.0)
"""

# Four rows whose first-column order differs under all four sorts:
# column 0 ascending 1,2,3,4; descending 4,3,2,1; column 1 ascending 2,4,1,3;
# descending 3,1,4,2.
ROWS = """m1 = matrix.new<float>(4, 2, 0.0)
m1.set(0, 0, 1.0)
m1.set(0, 1, 30.0)
m1.set(1, 0, 4.0)
m1.set(1, 1, 20.0)
m1.set(2, 0, 3.0)
m1.set(2, 1, 40.0)
m1.set(3, 0, 2.0)
m1.set(3, 1, 10.0)
"""


def first_column(*values):
    return " and ".join(f"m1.get({row}, 0) == {value}" for row, value in enumerate(values))


# --- P1-1: every keyword binds to its own slot ---------------------------------

SORTS = {
    "sort_default_control": ("matrix.sort(m1)", (1, 2, 3, 4)),
    "sort_column": ("matrix.sort(m1, column = 1)", (2, 4, 1, 3)),
    "sort_order_method": ("m1.sort(order = order.descending)", (4, 3, 2, 1)),
    "sort_ascending_keyword": ("m1.sort(column = 1, order = order.ascending)", (2, 4, 1, 3)),
    "sort_both": ("matrix.sort(m1, column = 1, order = order.descending)", (3, 1, 4, 2)),
    "sort_mixed": ("matrix.sort(m1, 1, order = order.descending)", (3, 1, 4, 2)),
    "sort_reversed": ("matrix.sort(order = order.descending, column = 1, id = m1)", (3, 1, 4, 2)),
}

KEYWORD_CASES = {
    "submatrix_from_row": (
        "result = matrix.submatrix(m1, from_row = 1)",
        "result.rows() == 1 and result.columns() == 2 and result.get(0, 0) == 20 and result.get(0, 1) == 0"),
    "submatrix_to_row": (
        "result = m1.submatrix(to_row = 1)",
        "result.rows() == 1 and result.columns() == 2 and result.get(0, 0) == 10"),
    "submatrix_to_column": (
        "result = m1.submatrix(to_column = 1)",
        "result.rows() == 2 and result.columns() == 1 and result.get(0, 0) == 10 and result.get(1, 0) == 20"),
    "submatrix_mixed": (
        "result = m1.submatrix(1, to_column = 1)",
        "result.rows() == 1 and result.columns() == 1 and result.get(0, 0) == 20"),
    "submatrix_reversed": (
        "result = matrix.submatrix(to_column = 1, from_row = 1, id = m1)",
        "result.rows() == 1 and result.columns() == 1 and result.get(0, 0) == 20"),
    "submatrix_all_keywords": (
        "result = m1.submatrix(from_row = 0, to_row = 1, from_column = 1, to_column = 2)",
        "result.rows() == 1 and result.columns() == 1 and result.get(0, 0) == 1"),
    "insert_row": (
        "m1.add_row(row = 0)",
        "m1.rows() == 3 and na(m1.get(0, 0)) and m1.get(1, 0) == 10 and m1.get(2, 0) == 20"),
    "insert_col": (
        "matrix.add_col(m1, column = 0)",
        "m1.columns() == 3 and na(m1.get(0, 0)) and m1.get(0, 1) == 10"),
    "append_row_array_keyword": (
        "m1.add_row(array_id = array.from(3.0, 4.0))",
        "m1.rows() == 3 and m1.get(2, 0) == 3 and m1.get(2, 1) == 4"),
    "insert_row_array_keyword": (
        "m1.add_row(row = 1, array_id = array.from(3.0, 4.0))",
        "m1.rows() == 3 and m1.get(1, 0) == 3 and m1.get(2, 0) == 20"),
    "insert_row_mixed": (
        "m1.add_row(0, array_id = array.from(3.0, 4.0))",
        "m1.rows() == 3 and m1.get(0, 0) == 3 and m1.get(1, 0) == 10"),
    "append_col_array_keyword": (
        "matrix.add_col(m1, array_id = array.from(5.0, 6.0))",
        "m1.columns() == 3 and m1.get(0, 2) == 5 and m1.get(1, 2) == 6"),
    "array_fill_end": (
        "a = array.from(1.0, 2.0, 3.0)\na.fill(7.0, index_to = 1)",
        "a.get(0) == 7 and a.get(1) == 2 and a.get(2) == 3"),
    "array_fill_namespace": (
        "a = array.from(1.0, 2.0, 3.0)\narray.fill(id = a, index_to = 1, value = 7.0)",
        "a.get(0) == 7 and a.get(1) == 2 and a.get(2) == 3"),
    "array_fill_mixed": (
        "a = array.from(1.0, 2.0, 3.0)\na.fill(7.0, 1, index_to = 2)",
        "a.get(0) == 1 and a.get(1) == 7 and a.get(2) == 3"),
    "array_fill_start": (
        "a = array.from(1.0, 2.0, 3.0)\na.fill(value = 7.0, index_from = 1)",
        "a.get(0) == 1 and a.get(1) == 7 and a.get(2) == 7"),
}

SUCCESS = {name: witness(ROWS + call + "\n", first_column(*order)) for name, (call, order) in SORTS.items()}
SUCCESS.update({name: witness(("" if "a = " in call else MATRIX) + call + "\n", condition)
                for name, (call, condition) in KEYWORD_CASES.items()})

# --- P2-4: an index-only add_row / add_col takes any numeric index -------------

INDEX_SHAPES = {
    "dynamic": "bar_index % 2",
    "function": "pos()",
    "input": "input.int(0)",
    "builtin": "math.min(1, m1.rows())",
}
for method, index_name, count, access in (
    ("add_row", "row", "rows", "m1.get(position, 0)"),
    ("add_col", "column", "columns", "m1.get(0, position)"),
):
    for shape, expression in INDEX_SHAPES.items():
        for form, argument in (("positional", expression), ("keyword", f"{index_name} = {expression}")):
            SUCCESS[f"{method}_{shape}_{form}"] = witness(
                "pos() => 0\n" + MATRIX + f"position = {expression}\nm1.{method}({argument})\n",
                f"m1.{count}() == 3 and na({access})")

# --- P2-1: a defaulted submatrix evaluates its receiver once --------------------

RECEIVER_ONCE = """var calls = array.new<int>(1, 0)
mk() =>
    calls.set(0, calls.get(0) + 1)
    matrix.new<float>(3, 3, 1.0)
"""
SUCCESS["receiver_once_method"] = witness(
    RECEIVER_ONCE + "matrix<float> result = mk().submatrix()\n",
    "calls.get(0) == bar_index + 1 and result.rows() == 3 and result.columns() == 3")
SUCCESS["receiver_once_namespace"] = witness(
    RECEIVER_ONCE + "result = matrix.submatrix(mk(), 1)\n",
    "calls.get(0) == bar_index + 1 and result.rows() == 2 and result.columns() == 3")
SUCCESS["receiver_once_keyword"] = witness(
    RECEIVER_ONCE + "result = matrix.submatrix(mk(), to_column = 1)\n",
    "calls.get(0) == bar_index + 1 and result.rows() == 3 and result.columns() == 1")

# --- Array history given to a callable that does not ask na() of it ------------

CALLEES = {
    "typed": "f(array<float> x) => bar_index > 0 ? x.size() : 0",
    "untyped": "f(x) => bar_index > 0 ? array.size(x) : 0",
    "method": "method cnt(array<float> x) => bar_index > 0 ? x.size() : 0",
}
CALLS = {
    "direct": ("typed", "", "f(a[1])"),
    "direct_untyped": ("untyped", "", "f(a[1])"),
    "bound": ("typed", "pb = a[1]\n", "f(pb)"),
    "bound_untyped": ("untyped", "pb = a[1]\n", "f(pb)"),
    "method": ("method", "pb = a[1]\n", "pb.cnt()"),
    "method_direct": ("method", "", "(a[1]).cnt()"),
}
CALLABLE = {}
for shape, (callee, binding, call) in CALLS.items():
    # A growing var array, as TradingView's history copies it (bar k reads
    # the k elements bar k - 1 left) and a fresh one-element array each bar.
    CALLABLE[f"callable_{shape}"] = witness(
        CALLEES[callee] + "\nvar a = array.new<float>()\na.push(close)\n" + binding + f"result = {call}\n",
        "result == bar_index")
    CALLABLE[f"callable_{shape}_fresh"] = witness(
        CALLEES[callee] + "\na = array.from(close)\n" + binding + f"result = {call}\n",
        "result == (bar_index == 0 ? 0 : 1)")
SUCCESS.update(CALLABLE)

ERRORS = {
    "matrix_bound": (HEADER + MATRIX + "pb = m1[20]\nresult = pb.get(0, 0)\n", NA_MATRIX_MESSAGE),
    "matrix_alias": (HEADER + MATRIX + "pb = m1[20]\nalias = pb\nresult = matrix.get(alias, 0, 0)\n", NA_MATRIX_MESSAGE),
}
# The engine failure code each case stops with (read off a run against a built
# library): the run ends with the engine's own code, it does not crash.
FAILURE_CODES = {
    "matrix_bound": "pine_na_reference",
    "matrix_alias": "pine_na_reference",
}

SUCCESS.update({
    "array_sort_namespace_keyword": witness(
        "a = array.from(1.0, 3.0, 2.0)\narray.sort(a, order = order.descending)\n",
        "a.get(0) == 3 and a.get(1) == 2 and a.get(2) == 1"),
    "array_sort_method_keyword": witness(
        "a = array.from(1.0, 3.0, 2.0)\na.sort(order = order.descending)\n",
        "a.get(0) == 3 and a.get(1) == 2 and a.get(2) == 1"),
    "array_sort_namespace_reversed_keywords": witness(
        "a = array.from(1.0, 3.0, 2.0)\narray.sort(order = order.descending, id = a)\n",
        "a.get(0) == 3 and a.get(1) == 2 and a.get(2) == 1"),
    "array_sort_namespace_default": witness(
        "a = array.from(1.0, 3.0, 2.0)\narray.sort(id = a)\n",
        "a.get(0) == 1 and a.get(1) == 2 and a.get(2) == 3"),
    "array_sort_method_default": witness(
        "a = array.from(1.0, 3.0, 2.0)\na.sort()\n",
        "a.get(0) == 1 and a.get(1) == 2 and a.get(2) == 3"),
    "array_sort_method_ascending_keyword": witness(
        "a = array.from(1.0, 3.0, 2.0)\na.sort(order = order.ascending)\n",
        "a.get(0) == 1 and a.get(1) == 2 and a.get(2) == 3"),
    "array_indexof_method_keyword": witness(
        "a = array.from(1.0, 2.0)\nresult = a.indexof(value = 2.0)\n", "result == 1"),
    "array_indexof_namespace_keyword": witness(
        "a = array.from(1.0, 2.0)\nresult = array.indexof(id = a, value = 2.0)\n", "result == 1"),
    "array_indexof_namespace_reversed_keywords": witness(
        "a = array.from(1.0, 2.0)\nresult = array.indexof(value = 2.0, id = a)\n", "result == 1"),
    "array_unshift_namespace_keyword": witness(
        "a = array.from(2.0)\narray.unshift(a, value = 1.0)\n",
        "a.size() == 2 and a.get(0) == 1 and a.get(1) == 2"),
    "array_unshift_method_keyword": witness(
        "a = array.from(2.0)\na.unshift(value = 1.0)\n",
        "a.size() == 2 and a.get(0) == 1 and a.get(1) == 2"),
    "array_unshift_namespace_reversed_keywords": witness(
        "a = array.from(2.0)\narray.unshift(value = 1.0, id = a)\n",
        "a.size() == 2 and a.get(0) == 1 and a.get(1) == 2"),
})


@pytest.mark.parametrize("name", sorted(SUCCESS))
def test_review_shape_transpiles(name):
    cpp = transpile(SUCCESS[name])
    if name in CALLABLE:
        # expectation corrected: value(1), a copy that is empty where there is no earlier array ->
        # reference(1), because the function gets the earlier array itself, as on TradingView
        # (fixtures/array_history_tv, ahist_param_push), and on the first bar that is na (issue #832).
        assert "_pf_collection_hist_a.reference(1)" in cpp
        assert "_pf_collection_hist_a.value(1)" not in cpp
    if name.startswith("receiver_once"):
        assert cpp.count("}(mk())") == 1
        assert "mk().rows()" not in cpp and "mk().columns()" not in cpp


@pytest.mark.parametrize("name", sorted(SUCCESS))
def test_review_shape_compiles(name):
    compile_cpp(transpile(SUCCESS[name]), label=name)


# A keyword form lowers to exactly the C++ of its positional twin.
TWINS = [
    ("r = m1.get(row = 0, column = 1)", "r = m1.get(0, 1)"),
    ("r = matrix.get(id = m1, row = 0, column = 1)", "r = matrix.get(m1, 0, 1)"),
    ("m1.set(row = 0, column = 1, value = 5.0)", "m1.set(0, 1, 5.0)"),
    ("matrix.set(m1, 0, 1, value = 5.0)", "matrix.set(m1, 0, 1, 5.0)"),
    ("m1.fill(value = 3.0)", "m1.fill(3.0)"),
    ("r = m1.row(row = 1)", "r = m1.row(1)"),
    ("r = matrix.col(m1, column = 1)", "r = matrix.col(m1, 1)"),
    ("m1.remove_row(row = 1)", "m1.remove_row(1)"),
    ("matrix.remove_col(m1, column = 1)", "matrix.remove_col(m1, 1)"),
    ("m1.swap_rows(row1 = 0, row2 = 1)", "m1.swap_rows(0, 1)"),
    ("matrix.swap_columns(m1, column2 = 1, column1 = 0)", "matrix.swap_columns(m1, 0, 1)"),
    ("m1.reshape(rows = 1, columns = 4)", "m1.reshape(1, 4)"),
    ("r = m1.concat(id2 = m2)", "r = m1.concat(m2)"),
    ("r = matrix.concat(id1 = m1, id2 = m2)", "r = matrix.concat(m1, m2)"),
    ("r = matrix.pow(sq, power = 2)", "r = matrix.pow(sq, 2)"),
    ("r = matrix.kron(id1 = m1, id2 = m2)", "r = matrix.kron(m1, m2)"),
    ("r = m1.diff(id2 = m2)", "r = m1.diff(m2)"),
    ("r = matrix.mult(id1 = m1, id2 = m2)", "r = matrix.mult(m1, m2)"),
    ("m1.add_row(row = 1, array_id = array.from(3.0, 4.0))", "m1.add_row(1, array.from(3.0, 4.0))"),
    ("matrix.add_col(m1, column = 1, array_id = array.from(3.0, 4.0))",
     "matrix.add_col(m1, 1, array.from(3.0, 4.0))"),
    ("m1.add_row(array_id = array.from(3.0, 4.0))", "m1.add_row(array.from(3.0, 4.0))"),
    ("matrix.add_col(m1, array_id = array.from(5.0, 6.0))", "matrix.add_col(m1, array.from(5.0, 6.0))"),
    ("matrix.fill(m1, 1.0, to_row = 1)", "matrix.fill(m1, 1.0, 0, 1)"),
    # Recorded on TradingView: the range counts, so this isn't ``m1.fill(2.0)``.
    ("m1.fill(to_row = 1, value = 2.0)", "m1.fill(2.0, 0, 1)"),
    ("matrix.sort(m1, column = 1, order = order.descending)", "matrix.sort(m1, 1, order.descending)"),
    ("r = m1.submatrix(from_row = 0, to_row = 1, from_column = 1, to_column = 2)", "r = m1.submatrix(0, 1, 1, 2)"),
    ("a.fill(value = 7.0, index_from = 1, index_to = 2)", "a.fill(7.0, 1, 2)"),
    ("array.fill(id = a, value = 7.0, index_from = 1, index_to = 2)", "array.fill(a, 7.0, 1, 2)"),
    ("r = a.get(index = 1)", "r = a.get(1)"),
    ("a.set(value = 4.0, index = 1)", "a.set(1, 4.0)"),
    ("a.insert(index = 1, value = 9.0)", "a.insert(1, 9.0)"),
    ("r = a.remove(index = 1)", "r = a.remove(1)"),
    ("array.sort(a, order = order.descending)", "array.sort(a, order.descending)"),
    ("a.sort(order = order.descending)", "a.sort(order.descending)"),
    ("array.sort(order = order.descending, id = a)", "array.sort(a, order.descending)"),
    ("array.sort(id = a)", "array.sort(a)"),
    ("array.sort(id = a, order = order.ascending)", "array.sort(a, order.ascending)"),
    ("a.sort(order = order.ascending)", "a.sort(order.ascending)"),
    ("r = a.indexof(value = 2.0)", "r = a.indexof(2.0)"),
    ("r = array.indexof(value = 2.0, id = a)", "r = array.indexof(a, 2.0)"),
    ("r = array.size(id = array.from(open, close))", "r = array.size(array.from(open, close))"),
    ("r = array.includes(value = close, id = a)", "r = array.includes(a, close)"),
    ("r = array.covariance(id2 = array.from(open), id1 = a)",
     "r = array.covariance(a, array.from(open))"),
    ("a.unshift(value = 1.0)", "a.unshift(1.0)"),
    ("array.unshift(a, value = 1.0)", "array.unshift(a, 1.0)"),
    ("array.unshift(value = 1.0, id = a)", "array.unshift(a, 1.0)"),
]
TWIN_PRELUDE = HEADER + """m1 = matrix.new<float>(2, 2, 1.0)
m2 = matrix.new<float>(2, 2, 2.0)
sq = matrix.new<float>(2, 2, 1.0)
a = array.from(1.0, 2.0, 3.0)
"""


@pytest.mark.parametrize("keyword,positional", TWINS, ids=[twin[0] for twin in TWINS])
def test_keyword_form_lowers_like_its_positional_twin(keyword, positional):
    assert transpile(TWIN_PRELUDE + keyword + "\n") == transpile(TWIN_PRELUDE + positional + "\n")


@pytest.mark.parametrize("call,method", [
    ("a.indexof()", "indexof"), ("array.indexof(a)", "indexof"),
    ("a.unshift()", "unshift"), ("array.unshift(a)", "unshift"),
    ("a.lastindexof()", "lastindexof"), ("array.includes(a)", "includes"),
])
def test_array_template_missing_argument_is_a_located_refusal(call, method):
    with pytest.raises(CompileError) as raised:
        transpile(TWIN_PRELUDE + call + "\n")
    diagnostic = raised.value.diagnostics[0]
    assert diagnostic.message == f"array.{method}: wrong number of arguments"
    assert diagnostic.code
    assert diagnostic.location.line == len(TWIN_PRELUDE.splitlines()) + 1
    assert diagnostic.location.col > 0


@pytest.mark.parametrize("call", [
    "matrix.sort(m1, columm = 1)", "m1.sort(order = order.descending, bogus = 1)",
    "matrix.submatrix(m1, row = 1)", "m1.add_row(index = 0)",
    # The Pine reference names these parameters row and column.
    "m1.add_row(row_index = 0)", "matrix.add_col(m1, col_index = 0)",
    "matrix.add_col(m1, row = 0)", "matrix.rows(m1, ignored = 1)",
    "matrix.sort(m1, 1, column = 0)", "matrix.fill(m1, 1.0, rows = 1)",
    "matrix.add_row(m1, row = 0, row_index = 1)", "m1.add_row(0, row = 1)",
    "matrix.sort(column = 1)", "m1.set(row = 0, value = 1.0)",
    "m1.get(0, column = 0, row = 1)", "m1.concat(m1, vertical = false)",
])
def test_unconsumed_matrix_keyword_uses_existing_diagnostic(call):
    with pytest.raises(CompileError, match="wrong number of arguments") as error:
        transpile(HEADER + MATRIX + call + "\n")
    assert all(diagnostic.code for diagnostic in error.value.diagnostics)


def test_concat_takes_two_matrices_and_nothing_more():
    """Pine's manual: ``matrix.concat(id1, id2)``."""
    with pytest.raises(CompileError, match="wrong number of arguments") as error:
        transpile(HEADER + MATRIX + "matrix.concat(m1, m1, false)\n")
    assert all(diagnostic.code for diagnostic in error.value.diagnostics)


@pytest.mark.parametrize("call,message", [
    ("a.fill(7.0, end = 1)", "unknown keyword argument"),
    ("array.fill(a, 7.0, ignored = 1)", "unknown keyword argument"),
    ("a.first(ignored = 1)", "unknown keyword argument"),
    ("a.fill(7.0, 0, index_from = 1)", "passed both positionally and by keyword"),
    ("a.slice(index_to = 1)", "missing required argument"),
    ("array.sort(order = order.descending)", "missing required argument"),
    ("array.indexof(value = 2.0)", "missing required argument"),
    ("array.unshift(value = 1.0)", "missing required argument"),
    ("a.sort(direction = order.descending)", "unknown keyword argument"),
    ("a.indexof(needle = 2.0)", "unknown keyword argument"),
    ("a.unshift(item = 1.0)", "unknown keyword argument"),
    ("a.sort(order.ascending, order = order.descending)", "passed both positionally and by keyword"),
    ("a.indexof(2.0, value = 1.0)", "passed both positionally and by keyword"),
    ("array.unshift(a, 1.0, value = 2.0)", "passed both positionally and by keyword"),
])
def test_unconsumed_array_keyword_uses_existing_diagnostic(call, message):
    with pytest.raises(CompileError, match=message) as error:
        transpile(HEADER + "a = array.from(1.0)\n" + call + "\n")
    assert all(diagnostic.code for diagnostic in error.value.diagnostics)


def test_array_sort_keyword_keeps_its_previously_compiling_shape():
    source = HEADER + "a = array.from(2.0, 1.0)\narray.sort(a, order = order.descending)\n"
    assert "std::sort(a.rbegin(), a.rend(), [](" in transpile(source)


ARRAY_DESCRIPTION = """//@version=6
strategy("array history tested through na", overlay = true)
stamps = request.security_lower_tf(syminfo.tickerid, "5", time)
describe(array<int> a) =>
    string s = ""
    if not na(a) and array.size(a) > 0
        for k = 0 to array.size(a) - 1
            s += str.tostring(array.get(a, k)) + ";"
    s
if barstate.islast
    label.new(bar_index, high, describe(stamps[1]))
if close > open
    strategy.entry("L", strategy.long)
"""


def test_lower_tf_array_history_passed_to_na_guard_compiles():
    cpp = transpile(ARRAY_DESCRIPTION)
    assert "_pf_collection_hist_stamps.reference(1)" in cpp
    compile_cpp(cpp, label="lower timeframe array history")


def test_array_history_parameter_distinguishes_missing_from_empty():
    cpp = transpile(ARRAY_DESCRIPTION)
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    auto& history = strategy._pf_collection_hist_stamps;
    auto& current = strategy.stamps;
    auto observe = [&] {
        history.open_slot(current, true);
        auto previous = history.reference(1);
        std::cout << is_na(previous) << ':' << strategy.describe(previous) << '\n';
    };
    observe();
    history.close(current);
    observe();
    pineforge::Bar requested{};
    requested.timestamp = 1704067200000LL;
    strategy.configure_security_evaluators();
    strategy.evaluate_security(0, requested, true);
    if (!strategy.last_error().empty()) return 1;
    current = strategy._req_sec_lower_tf_0;
    history.close(current);
    observe();
}
"""
    assert run_emitted_tu(cpp, driver, opt="-O0", label="array parameter history") == (
        "1:\n0:\n0:1704067200000;\n"
    )


def test_plain_array_parameter_read_compiles():
    cpp = transpile(HEADER + """readFirst(array<int> a) => str.tostring(array.get(a, 0))
values = array.new<int>(1, 7)
rendered = readFirst(values)
""")
    assert "_PFArrayHistoryValue" not in cpp
    compile_cpp(cpp, label="plain array parameter")


@pytest.mark.parametrize("shape", sorted(CALLS))
def test_callee_na_reads_nullable_array_history(shape):
    callee, binding, call = CALLS[shape]
    signature = CALLEES[callee].partition(" => ")[0]
    cpp = transpile(HEADER + f"{signature} => na(x) ? 0 : array.size(x)\n"
                    + "a = array.from(close)\n" + binding + f"result = {call}\n")
    assert "_pf_collection_hist_a.reference(1)" in cpp
    compile_cpp(cpp, label=shape)


def test_forwarded_array_history_uses_the_named_parameter_slot():
    cpp = transpile(HEADER + """f(array<float> x) => na(x) ? 0 : array.size(x)
countBoth(array<float> live, array<float> prior) => live.size() + f(prior)
a = array.from(close)
result = countBoth(prior = a[1], live = a)
""")
    assert "countBoth(std::vector<double>& live, _PFArrayHistoryValue<std::vector<double>> prior)" in cpp
    compile_cpp(cpp, label="forwarded array history")


@pytest.mark.parametrize("binding, first_size", [
    pytest.param("c = a.concat(b)", 3, id="method"),
    pytest.param("c = array.concat(a, b)", 3, id="namespace"),
    pytest.param("c = array.concat(id2=b, id1=a)", 3, id="named"),
    pytest.param("c = array.new<float>()\nc := array.concat(a, b)", 3, id="namespace-rebind"),
    pytest.param("c = array.new<float>()\nc := a.concat(b)", 3, id="method-rebind"),
    pytest.param("var c = a.concat(b)", 3, id="persistent"),
    pytest.param("c = array.copy(a).concat(b)", 1, id="temporary"),
])
def test_concat_returns_the_array_it_appended_to(binding, first_size):
    source = (
        HEADER + "a = array.from(1.25)\nb = array.from(2.5)\n" + binding + "\n"
        "joinedCount = c.size()\njoinedFirst = c.get(0)\njoinedSecond = c.get(1)\n"
        "c.push(3.75)\nfirstSize = a.size()\nsecondSize = b.size()\njoinedLast = c.get(2)\n"
        "plot(joinedCount + firstSize + secondSize + joinedFirst + joinedSecond + joinedLast)\n"
    )
    # The joined values are not measured on TradingView: this row only builds the generated code.
    compile_cpp(transpile(source), label="joined array identity")


CONCAT_HISTORY_SOURCE = (
    HEADER + "a = array.from(1.25)\nb = array.from(2.5)\n"
    "prior = a[1]\nc = array.concat(prior, b)\nplot(c.size())\n"
)


def _concat_bars(source, code):
    # Record the original array size on each completed bar and the exact stop on the next.
    driver = DRIVER.replace(
        "GeneratedStrategy strategy;", r"""struct : GeneratedStrategy {
        bool expected_stop = false;
        void on_source_bar(const Bar& bar) override {
            try { GeneratedStrategy::on_source_bar(bar); }
            catch (const std::exception& error) {
                expected_stop = std::string(run_failure_code_name(classify_run_failure(error).code)) == "EXPECTED_CODE";
                std::cout << error.what();
                throw;
            }
            std::cout << a.size() << '\n';
        }
    } strategy;""".replace("EXPECTED_CODE", code),
    ).replace("return 14;", "return strategy.expected_stop ? 0 : 14;")
    return run_emitted_tu(transpile(source), driver, opt="-O0", label="array history concat").splitlines()


# measured on TradingView with owned scripts (2026-12-03).
def test_concat_on_a_missing_array_stops_the_script():
    assert _concat_bars(CONCAT_HISTORY_SOURCE, "pine_na_reference") == [
        CONCAT_NA_PREFIX + "0" + CONCAT_NA_SUFFIX,
    ]


# measured on TradingView with owned scripts (2026-12-03).
def test_concat_on_a_selected_historical_array_stops_the_script():
    source = CONCAT_HISTORY_SOURCE.replace("prior = a[1]", "prior = bar_index > 0 ? a[1] : a")
    assert _concat_bars(source, "pine_array_error") == [
        "2", CONCAT_HISTORY_PREFIX + "1" + CONCAT_HISTORY_SUFFIX,
    ]


def test_split_arrays_can_be_concatenated_and_shared():
    source = HEADER + (
        'firstParts = str.split("a,b", ",")\n'
        'moreParts = str.split("c", "")\n'
        'joinedParts = array.concat(firstParts, moreParts)\n'
        'joinedParts.push("d")\n'
        'joinedText = array.join(firstParts, "")\nplot(str.length(joinedText))\n'
    )
    # The joined text is not measured on TradingView: this row only builds the generated code.
    compile_cpp(transpile(source), label="split array concatenation")


@pytest.mark.parametrize("statement", [
    "a.concat(b)", "array.concat(a, b)",
    "m3 = m1.concat(m2)", "m3 = matrix.concat(m1, m2)",
])
def test_concat_statement_and_matrix_forms_still_transpile(statement):
    transpile(HEADER + "a = array.from(1.0)\nb = array.from(2.0)\n"
              "m1 = matrix.new<float>(1, 1, 1.0)\nm2 = matrix.new<float>(1, 1, 2.0)\n" + statement + "\n")


@pytest.mark.parametrize("source", [
    # A user method named concat is not the array built-in.
    "method concat(array<float> self, array<float> other) => self.size() + other.size()\n"
    "a = array.from(1.0)\nb = array.from(2.0)\nn = a.concat(b)\n",
    # An element an array function returns is not an array, whatever it holds.
    "ms = array.new<matrix<float>>()\nms.push(matrix.new<float>(1, 1, 1.0))\nm2 = matrix.new<float>(1, 1, 2.0)\n"
    "m3 = array.get(ms, 0)\nc = m3.concat(m2)\n",
    # A parameter named like a global array is that parameter's matrix.
    "a = array.from(1.0)\nf(matrix<float> a, matrix<float> b) =>\n    c = a.concat(b)\n    c.rows()\n"
    "r = f(matrix.new<float>(1, 1, 1.0), matrix.new<float>(1, 1, 2.0))\n",
])
def test_concat_of_something_else_than_an_array_still_transpiles(source):
    transpile(HEADER + source)


def test_index_only_add_row_on_an_untyped_receiver_is_not_an_internal_error():
    source = (HEADER + "tup() => [matrix.new<float>(2, 2, 1.0), 1]\n"
              "[mm, n] = tup()\nmatrix.add_row(mm, bar_index % 2)\n")
    try:
        transpile(source)
    except CompileError:
        pass


def test_untyped_index_or_array_argument_is_told_by_its_cpp_type():
    # ``pos()`` has no resolvable spec at the call: the lambda picks the
    # index or the array form by the argument's C++ type.
    cpp = transpile(HEADER + "pos() => 0\nm1 = matrix.new<float>(2, 2, 1.0)\nm1.add_row(pos())\n")
    assert "if constexpr (std::is_arithmetic_v" in cpp


def test_review_native_values(tmp_path):
    engine = skip_unless_e2e_env()
    feed = chart_feed_head(engine, tmp_path, 24)
    runs = execute_all(engine, feed, tmp_path, {name: Build(source, trace=True) for name, source in SUCCESS.items()})
    for name in SUCCESS:
        run = ok(runs, name)
        assert trade_count(run.trades["default"]) == 1, name
        values = [record["value"] for record in run.traces["default"] if record["name"] == "valid"]
        assert values == [1] * 24, name


def test_review_bound_na_matrix_errors(tmp_path):
    engine = skip_unless_e2e_env()
    feed = chart_feed_head(engine, tmp_path, 4)
    runs = execute_all(engine, feed, tmp_path, {name: Build(source) for name, (source, _) in ERRORS.items()})
    for name, (_, message) in ERRORS.items():
        assert_run_stopped_with(runs, name, FAILURE_CODES[name], message)


def test_every_error_case_names_its_failure_code():
    assert set(FAILURE_CODES) == set(ERRORS)
