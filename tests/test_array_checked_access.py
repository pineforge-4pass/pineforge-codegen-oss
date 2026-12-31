"""Pine v6 checked array access and negative-index regression coverage."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from functools import partial
from pathlib import Path

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen import tables
from tests import _compile as compile_env
from tests._checked_ta_cpp import with_every_index_checked
from tests._legacy_cpp import without_source_rename
from tests._list_memory import without_list_memory


def _generate(body: str) -> str:
    return transpile(f'//@version=6\nstrategy("T")\n{body}\n')


@pytest.mark.parametrize(
    "body",
    [
        "a = array.from(1, 2, 3)\nx = array.get(a, -1)",
        "a = array.from(1, 2, 3)\nx = a.get(-1)",
        "a = array.from(1, 2, 3)\nx = array.get(id=a, index=-1)",
        "a = array.from(1, 2, 3)\nx = a.get(index=-1)",
        "a = array.from(1, 2, 3)\narray.set(a, -2, 9)",
        "a = array.from(1, 2, 3)\na.set(-2, 9)",
        "a = array.from(1, 2, 3)\narray.set(id=a, index=-2, value=9)",
        "a = array.from(1, 2, 3)\na.set(index=-2, value=9)",
        "a = array.from(1, 2, 3)\narray.set(a, index=-2, value=9)",
        "a = array.from(1, 2, 3)\na.set(-2, value=9)",
        "a = array.from(1, 2, 3)\nx = array.remove(a, -3)",
        "a = array.from(1, 2, 3)\nx = a.remove(-3)",
        "a = array.from(1, 2, 3)\nx = array.remove(id=a, index=-3)",
        "a = array.from(1, 2, 3)\nx = a.remove(index=-3)",
        "a = array.from(1)\nx = array.first(a)",
        "a = array.from(1)\nx = array.first(id=a)",
        "a = array.from(1)\nx = a.last()",
        "a = array.from(1)\nx = array.last(id=a)",
        "a = array.from(1)\nx = array.pop(a)",
        "a = array.from(1)\nx = array.pop(id=a)",
        "a = array.from(1)\nx = a.shift()",
        "a = array.from(1)\nx = array.shift(id=a)",
    ],
)
def test_checked_methods_route_through_runtime_error_path(body: str):
    cpp = _generate(body)
    # Coded array stops retain the legacy exception path behind their shim.
    assert "_PF_ARRAY_STOP" in cpp


def test_checked_get_binds_temporary_receiver_and_index_once():
    cpp = _generate(
        "values = array.from(10, 20, 30)\n"
        "idx() =>\n"
        "    -1\n"
        "x = array.get(array.slice(values, 0, 3), idx())"
    )
    assignment = next(
        line for line in cpp.splitlines() if line.startswith("        x =")
    )
    # The temporary slice receiver is built exactly once (its own receiver
    # ``values`` is substituted once), and the index is evaluated once.
    assert assignment.count("_pf_slice_view<_PFSliceArray<int>>") == 1
    assert assignment.count("values") == 1
    assert assignment.count("idx()") == 1
    assert "_PF_ARRAY_STOP" in assignment


@pytest.mark.parametrize(
    ("setup", "receiver"),
    [
        ("make_values() =>\n    array.from(10, 20, 30)\n", "make_values()"),
        ("", "array.from(10, 20, 30)"),
        ("m = matrix.new<float>(1, 3, 10)\n", "m.row(0)"),
        (
            "a = array.from(10, 20)\nb = array.from(30, 40)\n",
            "(close > open ? a : b)",
        ),
    ],
)
def test_checked_get_supports_temporary_method_receiver(setup: str, receiver: str):
    cpp = _generate(f"{setup}x = {receiver}.get(-1)")
    assignment = next(
        line for line in cpp.splitlines() if line.startswith("        x =")
    )
    assert "None(" not in assignment
    assert "_PF_ARRAY_STOP" in assignment


def test_checked_set_emission_preserves_receiver_index_value_order():
    cpp = _generate(
        "values = array.from(10, 20, 30)\n"
        "recv() =>\n"
        "    array.copy(values)\n"
        "idx() =>\n"
        "    -1\n"
        "val() =>\n"
        "    99\n"
        "array.set(recv(), idx(), val())"
    )
    statement = next(
        line for line in cpp.splitlines() if "recv()" in line and "idx()" in line
    )
    assert statement.count("recv()") == 1
    assert statement.count("idx()") == 1
    assert statement.count("val()") == 1
    assert statement.index("[&](auto&& __pf_array)") < statement.index(
        "[&](auto&& __pf_raw_index_value)"
    ) < statement.index("[&](auto&& __pf_array_value)")
    # The calls close in reverse textual order because the outermost receiver
    # lambda executes first, then invokes the index lambda, which invokes the
    # value lambda.  The executable order probe below locks the semantics.
    assert statement.index("}((val()))") < statement.index("}((idx()))")
    assert statement.index("}((idx()))") < statement.index("}((recv()))")


def test_checked_index_rejects_na_nonfinite_and_range_before_integer_cast():
    cpp = _generate("a = array.from(1, 2, 3)\nx = a.get(close)")
    assignment = next(
        line for line in cpp.splitlines() if line.startswith("        x =")
    )
    integer_cast = assignment.index(
        "int64_t __pf_raw_index=(int64_t)__pf_raw_index_value"
    )
    # Derived, not measured: classify the original operand before narrowing.
    float_test = assignment.index("if constexpr(std::is_floating_point_v<__pf_raw_index_type>)")
    int_test = assignment.index("else return is_na(__pf_raw_index_value)")
    assert float_test < assignment.index("std::isnan(__pf_raw_index_value)") < int_test
    assert int_test < assignment.index("std::isinf(__pf_raw_index_value)") < integer_cast
    assert assignment.index("std::numeric_limits<int64_t>::min()") < integer_cast
    assert assignment.index("__pf_raw_index_wide>=-(long double)std::numeric_limits<int64_t>::min()") < integer_cast


@pytest.mark.parametrize(
    ("index", "proven_finite"),
    [
        pytest.param("( + (2) )", True, id="grouped-positive"),
        pytest.param("-(-2)", True, id="grouped-signs"),
        pytest.param("((1 + 2) - (2 * 2))", True, id="safe-negative-arithmetic"),
        pytest.param(
            "(46340 * 46340) - 2147395600", True, id="safe-large-product",
        ),
        pytest.param("-4", True, id="finite-negative-oob"),
        pytest.param("3", True, id="finite-positive-oob"),
        pytest.param("2147483647", True, id="int-max"),
        pytest.param("-2147483647", True, id="int-min-plus-one"),
        pytest.param("-2147483648", False, id="int-min-sentinel"),
        pytest.param(
            "(-2147483647 - 1)", False, id="int-min-expression",
        ),
        pytest.param("2147483648", False, id="beyond-int-max"),
        pytest.param(
            "(2147483647 + 1) - 2147483647", False, id="overflow-add-cancels",
        ),
        pytest.param(
            "(-2147483647 - 2) + 2147483647", False, id="overflow-sub-cancels",
        ),
        pytest.param(
            "(65536 * 65536) * 0", False, id="overflow-product-zero",
        ),
        pytest.param("(-1.5)", True, id="negative-decimal"),
        pytest.param("1e20", True, id="finite-large-double"),
        pytest.param(
            "1.7976931348623155e308", True, id="below-double-max",
        ),
        pytest.param(
            "1.7976931348623157e308", False, id="rounded-double-max",
        ),
        pytest.param("1e309", False, id="positive-nonfinite-double"),
        pytest.param("-1e309", False, id="negative-nonfinite-double"),
        pytest.param("1.0 + 1.0", False, id="unknown-floating-arithmetic"),
        pytest.param("raw_index", False, id="unknown-name"),
        pytest.param("next_index()", False, id="unknown-call"),
        pytest.param("int(-2147483648)", False, id="unknown-functional-cast"),
        pytest.param(
            "static_cast<int>(next_index())", False, id="unknown-static-cast",
        ),
    ],
)
def test_array_index_finite_selection_keeps_checked_get_set(
    index: str, proven_finite: bool,
):
    assert tables._array_index_is_proven_finite(index) is proven_finite
    getter, setter = map(with_every_index_checked, (
        tables.ARRAY_METHODS["get"]("values", [index]),
        tables.ARRAY_METHODS["set"]("values", [index, "next_value()"])))
    # Recorded on TradingView (2026-12-13): a missing get index returns na.
    assert ("return na<__pf_array_value_type>();" in getter) is (not proven_finite)
    # Recorded on TradingView (2026-12-22): set writes nothing at a missing index.
    assert ("}()) { return; }" in setter) is (not proven_finite)
    for emitted in (getter, setter):
        # Derived, not measured: a finite proof keeps classification and bounds checks.
        assert "else return is_na(__pf_raw_index_value)" in emitted
        assert "return std::isnan(__pf_raw_index_value)" in emitted
        assert "if(std::isinf(__pf_raw_index_value)) _PF_ARRAY_STOP" in emitted
        assert "std::numeric_limits<int64_t>::min()" in emitted
        assert "__pf_raw_index_wide>=-(long double)std::numeric_limits<int64_t>::min()" in emitted
        assert (
            "int64_t __pf_array_index=__pf_raw_index<0?"
            "__pf_raw_index+__pf_array_size:__pf_raw_index;"
        ) in emitted
        assert (
            "if(__pf_array_index<0||__pf_array_index>=__pf_array_size)"
        ) in emitted
    assert setter.count("next_value()") == 1


def test_a_read_and_a_write_of_an_element_are_put_in_line():
    # Without the mark g++ at -O2 and clang at -O1 call each of these lambdas for every element.
    for method, values, lambdas in (("get", ["place"], 2), ("set", ["place", "value"], 3)):
        call = tables.ARRAY_METHODS[method]("values", values)
        assert call.count("[&](auto&& ") == lambdas
        assert len(re.findall(
            r"\[&\]\(auto&& \w+\) __attribute__\(\(always_inline\)\) ", call)) == lambdas


def test_percentrank_checks_bounds_without_normalizing_negative_indices():
    cpp = _generate(
        "values = array.from(1.0, 2.0, 3.0)\n"
        "idx() =>\n"
        "    -1\n"
        "rank = array.percentrank(values, idx())"
    )
    assignment = next(
        line for line in cpp.splitlines() if line.startswith("        rank =")
    )
    assert assignment.count("idx()") == 1
    assert "[&](auto&& __pf_array)" in assignment
    assert "return [&](auto&& __pf_raw_index_value)" in assignment
    assert "__pf_array.size()<=1" in assignment
    assert "_PF_ARRAY_STOP" in assignment
    assert "int64_t __pf_array_index=__pf_raw_index;" in assignment
    assert "__pf_raw_index<0?" not in assignment


def test_percentrank_keeps_temporary_receiver_before_index_once():
    cpp = _generate(
        "values = array.from(1.0, 2.0, 3.0)\n"
        "receiver() =>\n"
        "    array.copy(values)\n"
        "idx() =>\n"
        "    2\n"
        "rank = array.percentrank(receiver(), idx())"
    )
    assignment = next(
        line for line in cpp.splitlines() if line.startswith("        rank =")
    )
    assert assignment.count("receiver()") == 1
    assert assignment.count("idx()") == 1
    assert assignment.index("[&](auto&& __pf_array)") < assignment.index(
        "[&](auto&& __pf_raw_index_value)"
    )
    assert assignment.index("}((idx()))") < assignment.index("}((receiver()))")


@pytest.mark.parametrize(
    "expression",
    [
        "array.percentrank(id=values, index=2)",
        "array.percentrank(index=2, id=values)",
        "array.percentrank(values, index=2)",
        "values.percentrank(index=2)",
        "array.from(1.0, 2.0, 3.0).percentrank(index=2)",
    ],
)
def test_percentrank_keyword_forms_route_to_checked_lowering(expression: str):
    cpp = _generate(
        "values = array.from(1.0, 2.0, 3.0)\n"
        f"rank = {expression}"
    )
    assignment = next(
        line for line in cpp.splitlines() if line.startswith("        rank =")
    )
    assert "_PF_ARRAY_STOP" in assignment
    assert "int64_t __pf_array_index=__pf_raw_index;" in assignment
    assert "__pf_array[(size_t)__pf_array_index]" in assignment


@pytest.mark.parametrize(
    "access",
    ["array.get(pivots, i)", "array.first(pivots)", "pivots.last()"],
)
def test_checked_udt_lvalue_access_preserves_alias(access: str):
    cpp = _generate(
        "type Pivot\n"
        "    float level\n"
        "var array<Pivot> pivots = array.new<Pivot>()\n"
        "update(int i) =>\n"
        f"    Pivot p = {access}\n"
        "    p.level := close\n"
        "    0\n"
        "if array.size(pivots) == 0\n"
        "    array.push(pivots, Pivot.new(na))\n"
        "update(0)"
    )
    assert re.search(r"::pfudt::pf_safe_Pivot p = .*_PF_ARRAY_STOP", cpp)
    assert "::pfudt::pf_safe_Pivot& p =" not in cpp
    assert "_pf_udt_Pivot.get(p).level = current_bar_.close;" in cpp


_VALID_NEGATIVE_SOURCE = """//@version=6
strategy("Checked array valid negative indices")
make_values() =>
    array.from(7, 8)
values = array.from(10, 20, 30)
get_last = values.get(-1)
array.set(values, -2, 99)
removed = array.remove(values, -3)
first_after = values.first()
last_after = array.last(values)
popped = values.pop()
array.push(values, 40)
shifted = array.shift(values)
remaining = values.get(0)
temporary = array.get(array.slice(values, 0, 1), -1)
keyword_function = array.get(id=values, index=-1)
keyword_method = values.get(index=-1)
temporary_method = make_values().get(-1)
keyword_values = array.from(1, 2, 3)
array.set(id=keyword_values, index=-1, value=77)
array.set(keyword_values, index=-2, value=66)
keyword_values.set(index=-3, value=55)
keyword_values.set(-1, value=88)
keyword_set_first = keyword_values.get(0)
keyword_set_middle = keyword_values.get(1)
keyword_set_last = keyword_values.get(2)
keyword_removed_function = array.remove(id=keyword_values, index=-2)
keyword_removed_method = keyword_values.remove(index=-1)
keyword_set_remaining = keyword_values.get(0)
"""


_ORDER_SOURCE = """//@version=6
strategy("Checked array evaluation order")
var values = array.from(10, 20, 30)
var order = array.new<int>()

receiver() =>
    array.push(order, 1)
    array.copy(values)

index() =>
    array.push(order, 2)
    -1

value() =>
    array.push(order, 3)
    99

array.set(receiver(), index(), value())
order_code = array.get(order, 0) * 100 + array.get(order, 1) * 10 + array.get(order, 2)
order_size = array.size(order)
"""


_ERROR_ORDER_SOURCE = """//@version=6
strategy("Checked array error evaluation order")
var values = array.from(10, 20, 30)
var order = array.new<int>()
var after = 0

receiver() =>
    array.push(order, 1)
    array.copy(values)

bad_index() =>
    array.push(order, 2)
    3

value() =>
    array.push(order, 3)
    99

array.set(receiver(), bad_index(), value())
after := 1
"""


_BOOL_ACCESS_SOURCE = """//@version=6
strategy("Checked bool array access")
values = array.from(true, false, true)
got = values.get(-1)
array.set(values, -2, true)
removed = array.remove(values, -3)
first_value = values.first()
last_value = values.last()
popped = values.pop()
array.push(values, false)
shifted = values.shift()
remaining = values.get(0)
"""


_ERROR_MATRIX_SOURCE = """//@version=6
strategy("Checked array error matrix")
local_na_get(array<int> source) =>
    int missing = na
    array.get(source, missing)
selector = close
values = array.from(1, 2, 3)
empty = array.new<int>(0)
int global_missing = na
sink = 0

if selector == 1
    sink := array.get(values, 3)
else if selector == 2
    sink := values.get(-4)
else if selector == 3
    array.set(values, 3, 9)
else if selector == 4
    values.set(-4, 9)
else if selector == 5
    sink := array.remove(values, 3)
else if selector == 6
    sink := values.remove(-4)
else if selector == 7
    sink := array.first(empty)
else if selector == 8
    sink := empty.last()
else if selector == 9
    sink := array.pop(empty)
else if selector == 10
    sink := empty.shift()
else if selector == 11
    sink := local_na_get(values)
else if selector == 12
    sink := array.get(values, global_missing)
else if selector == 13
    sink := array.get(values, math.pow(10, 400))
"""


_TYPED_ARRAY_PARAM_METHOD_SOURCE = """//@version=6
strategy("Typed array parameter methods")
type Pivot
    float level
var order = array.new<int>()
var array<float> shadow_array = array.from(99.0)
var map<string, float> shadow_map = map.new<string, float>()
var matrix<float> shadow_matrix = matrix.new<float>(1, 1, 99.0)

next_index() =>
    order.push(1)
    0

next_value() =>
    order.push(2)
    9

rank_pos(array<float> source, int index) =>
    source.percentrank(index)

rank_kw(array<float> source, int index) =>
    source.percentrank(index=index)

mutate_int(array<int> source) =>
    source.set(index=next_index(), value=next_value())
    source.push(10)
    source.get(index=0)

probe_bool(array<bool> source) =>
    bool before = source.first()
    source.set(0, false)
    source.push(true)
    before and source.last() and not source.get(0)

mutate_pivot(array<Pivot> source) =>
    Pivot p = source.get(0)
    p.level := 7
    p.level

shadow_array_probe(array<string> shadow_array) =>
    array<string> copied = shadow_array.copy()
    shadow_array.push("tail")
    copied.size()

shadow_map_rank(array<float> shadow_map, int index) =>
    shadow_map.percentrank(index)

shadow_matrix_rank(array<float> shadow_matrix, int index) =>
    shadow_matrix.percentrank(index=index)

float_values = array.from(1.0, 2.0, 3.0)
int_values = array.from(1, 2)
bool_values = array.from(true)
pivot_values = array.from(Pivot.new(1))
string_values = array.from("head")
rank_pos_result = rank_pos(float_values, 2)
rank_kw_result = rank_kw(float_values, 2)
int_result = mutate_int(int_values)
bool_result = probe_bool(bool_values)
pivot_result = mutate_pivot(pivot_values)
shadow_array_copy_size = shadow_array_probe(string_values)
shadow_map_result = shadow_map_rank(float_values, 2)
shadow_matrix_result = shadow_matrix_rank(float_values, 2)
int_caller_value = int_values.get(0)
int_caller_size = int_values.size()
bool_caller_value = bool_values.get(0)
bool_caller_size = bool_values.size()
pivot_caller_value = pivot_values.get(0).level
string_caller_size = string_values.size()
order_code = order.get(0) * 10 + order.get(1)
"""


_PERCENTRANK_BOUNDS_ERROR_SOURCE = """//@version=6
strategy("PercentRank bounds errors")
selector = close
values = array.from(1.0, 2.0, 3.0)
singleton = array.from(7.0)
int missing = na
rank = 0.0

if selector == 1
    rank := array.percentrank(values, -1)
else if selector == 2
    rank := array.percentrank(values, 3)
else if selector == 3
    rank := array.percentrank(values, missing)
else if selector == 4
    rank := array.percentrank(values, math.pow(10, 400))
else if selector == 5
    rank := array.percentrank(singleton, -999)
"""


_PERCENTRANK_VALID_AND_DEGENERATE_SOURCE = """//@version=6
strategy("PercentRank valid and degenerate indices")
values = array.from(1.0, 2.0, 3.0)
empty = array.new<float>(0)
singleton = array.from(7.0)
var calls = array.new<int>()
var keyword_order = array.new<int>()

empty_index() =>
    array.push(calls, 1)
    999

singleton_index() =>
    array.push(calls, 2)
    0

keyword_receiver() =>
    array.push(keyword_order, 1)
    array.copy(values)

keyword_index() =>
    array.push(keyword_order, 2)
    2

low = array.percentrank(values, 0)
high = array.percentrank(values, 2)
keyword_function = array.percentrank(id=values, index=2)
keyword_mixed = array.percentrank(values, index=2)
keyword_method = values.percentrank(index=2)
keyword_temporary = array.from(1.0, 2.0, 3.0).percentrank(index=2)
keyword_stateful = array.percentrank(
    id=keyword_receiver(),
    index=keyword_index())
empty_rank = array.percentrank(empty, empty_index())
singleton_rank = array.percentrank(singleton, singleton_index())
call_count = array.size(calls)
call_code = array.get(calls, 0) * 10 + array.get(calls, 1)
keyword_order_code = array.get(keyword_order, 0) * 10 + array.get(keyword_order, 1)
"""


_PERCENTRANK_INTERNAL_NAME_SOURCE = """//@version=6
strategy("PercentRank internal-name collision")
__pf_array = array.from(1.0, 2.0, 3.0)
__pf_raw_index_value = 2
rank = array.percentrank(__pf_array, __pf_raw_index_value)
"""


_PERCENTRANK_ERROR_ORDER_SOURCE = """//@version=6
strategy("PercentRank error evaluation order")
var values = array.from(1.0, 2.0, 3.0)
var order = array.new<int>()
var after = 0

receiver() =>
    array.push(order, 1)
    array.copy(values)

bad_index() =>
    array.push(order, 2)
    -1

rank = array.percentrank(receiver(), bad_index())
after := 1
"""


def _find_engine_library() -> Path | None:
    explicit = os.environ.get("PINEFORGE_ENGINE_LIB")
    if explicit:
        path = Path(explicit).expanduser().resolve()
        return path if path.is_file() else None
    if compile_env._ENGINE_INC is None:
        return None
    candidates: list[Path] = []
    for pattern in ("build*/lib/libpineforge.a", "build*/lib/libpineforge.dylib"):
        candidates.extend(sorted(compile_env._ENGINE_INC.parent.glob(pattern)))
    return candidates[0].resolve() if candidates else None


def _compile_and_run(cpp_source: str, *, opt: str = "-O0") -> str:
    compile_env.skip_if_no_compile_env()
    engine_lib = _find_engine_library()
    if engine_lib is None:
        pytest.skip("built libpineforge not found; set PINEFORGE_ENGINE_LIB")
    compiler = compile_env._COMPILER
    engine_inc = compile_env._ENGINE_INC
    eigen_inc = compile_env._EIGEN_INC
    assert compiler is not None and engine_inc is not None and eigen_inc is not None

    with tempfile.TemporaryDirectory(prefix="pineforge-array-access-") as tmp:
        cpp_path = Path(tmp) / "probe.cpp"
        exe_path = Path(tmp) / "probe"
        cpp_path.write_text(cpp_source)
        command = [
            compiler,
            "-std=c++17",
            opt,
            *compile_env.STRATEGY_FP_FLAGS,
            "-I",
            str(engine_inc),
            "-I",
            str(eigen_inc),
        ]
        if compile_env._GENERATED_INC is not None:
            command += ["-I", str(compile_env._GENERATED_INC)]
        command += [str(cpp_path), str(engine_lib), "-pthread", "-o", str(exe_path)]
        built = subprocess.run(command, capture_output=True, text=True)
        if built.returncode != 0:
            raise AssertionError(
                "checked-array runtime probe failed to link\n"
                + "\n".join((built.stderr or built.stdout).splitlines()[:100])
            )
        ran = subprocess.run(
            [str(exe_path)], capture_output=True, text=True
        )
        if ran.returncode != 0:
            raise AssertionError(
                f"checked-array runtime probe exited {ran.returncode}\n"
                f"stdout:\n{ran.stdout}\nstderr:\n{ran.stderr}"
            )
        return ran.stdout


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_array_index_finite_selection_native_boundaries_and_evaluation(opt: str):
    # Feed C++ operands directly to the actual emitters so Pine's literal/cast
    # lowering cannot accidentally hide the selector boundary being exercised.
    driver = r"""
#include <cassert>
#include <cmath>
#include <string>
#include <vector>
int main() {
    for (double price : {81234.56, 105.25}) {
        const std::vector<double> original{price, price + 4.0, price + 9.0};
        std::vector<double> values = original;
        std::vector<int> order;
        int raw_index = -1;
        const auto receiver = [&]() -> std::vector<double>& {
            order.push_back(1);
            return values;
        };
        const auto next_index = [&]() {
            order.push_back(2);
            return raw_index;
        };
        const auto next_value = [&]() {
            order.push_back(3);
            return price + 37.0;
        };
        const auto check_valid = [&](auto fetch, auto store,
                                     const std::vector<int>& get_order,
                                     const std::vector<int>& set_order) {
            values = original;
            order.clear();
            assert(fetch() == price + 9.0);
            assert(order == get_order);
            order.clear();
            store();
            assert(order == set_order);
            assert((values == std::vector<double>{
                price, price + 4.0, price + 37.0}));
        };
        const auto check_missing = [&](auto fetch, auto store,
                                       const std::vector<int>& get_order,
                                       const std::vector<int>& set_order) {
            values = original;
            order.clear();
            assert(std::isnan(fetch()));
            assert(order == get_order);
            assert(values == original);
            order.clear();
            store();
            assert(order == set_order);
            assert(values == original);
        };
        const auto expect_error = [](auto operation, const std::string& message) {
            try {
                operation();
            } catch (const std::exception& error) {
                assert(std::string(error.what()) == message);
                return;
            }
            assert(false && "expected the checked-array error");
        };
        const auto check_error = [&](auto fetch, auto store,
                                     const std::string& message,
                                     const std::vector<int>& get_order,
                                     const std::vector<int>& set_order,
                                     const std::string& set_message = "") {
            values = original;
            order.clear();
            expect_error(fetch, message);
            assert(order == get_order);
            assert(values == original);
            order.clear();
            expect_error(store, set_message.empty() ? message : set_message);
            assert(order == set_order);
            assert(values == original);
        };
        check_valid(@GROUPED@, {1}, {1, 3});
        check_valid(@ARITHMETIC@, {1}, {1, 3});
        check_valid(@DECIMAL@, {1}, {1, 3});
        check_valid(@NAME@, {1}, {1, 3});
        check_valid(@CALL@, {1, 2}, {1, 2, 3});
        check_valid(@CAST@, {1, 2}, {1, 2, 3});
        check_missing(@SENTINEL_CAST@, {1}, {1, 3});
        check_missing(@SENTINEL_EXPRESSION@, {1}, {1, 3});
        raw_index = na<int>();
        check_missing(@NAME@, {1}, {1, 3});
        check_missing(@CALL@, {1, 2}, {1, 2, 3});
        check_missing(@CAST@, {1, 2}, {1, 2, 3});
        // TradingView's words, the private fixture krunerr_tv/array_negative_index_verdicts.json.
        const auto bounds = [](const std::string& call, const std::string& index) {
            return "In 'array." + call + "()' function. Index " + index
                + " is out of bounds, array size is 3.";
        };
        check_error(@POSITIVE_OOB@, bounds("get", "3"), {1}, {1, 3}, bounds("set", "3"));
        check_error(@NEGATIVE_OOB@, bounds("get", "-4"), {1}, {1, 3}, bounds("set", "-4"));
        raw_index = 3;
        check_error(@CALL@, bounds("get", "3"), {1, 2}, {1, 2, 3}, bounds("set", "3"));
        check_error(@LARGE_DOUBLE@, bounds("get", "100000000000000000000.000000"),
                    {1}, {1, 3}, bounds("set", "100000000000000000000.000000"));
        // Recorded on TradingView (2026-12-13): an infinite get index reports division by zero.
        const std::string get_error =
            "Division by zero encountered in the 'index' parameter of the 'array.get' function.";
        // Derived, not measured: the same index error names the setter on a write.
        const std::string set_error =
            "Division by zero encountered in the 'index' parameter of the 'array.set' function.";
        check_error(@POSITIVE_NONFINITE@, get_error, {1}, {1, 3}, set_error);
        // Derived, not measured: the sign of infinity does not change the error.
        check_error(@NEGATIVE_NONFINITE@, get_error, {1}, {1, 3}, set_error);
    }
}
"""
    for marker, index in (
        ("@GROUPED@", "( + (2) )"),
        ("@ARITHMETIC@", "((1 + 2) - (2 * 2))"),
        ("@DECIMAL@", "(-1.5)"),
        ("@NAME@", "raw_index"),
        ("@CALL@", "next_index()"),
        ("@CAST@", "static_cast<int>(next_index())"),
        ("@SENTINEL_CAST@", "int(-2147483648)"),
        ("@SENTINEL_EXPRESSION@", "(-2147483647 - 1)"),
        ("@POSITIVE_OOB@", "3"),
        ("@NEGATIVE_OOB@", "-4"),
        ("@LARGE_DOUBLE@", "1e20"),
        ("@POSITIVE_NONFINITE@", "1e309"),
        ("@NEGATIVE_NONFINITE@", "-1e309"),
    ):
        getter = tables.ARRAY_METHODS["get"]("receiver()", [index])
        setter = tables.ARRAY_METHODS["set"]("receiver()", [index, "next_value()"])
        driver = driver.replace(
            marker, f"[&] {{ return {getter}; }}, [&] {{ {setter}; }}",
        )
    assert _compile_and_run(_generate("seed = close") + driver, opt=opt) == ""


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_an_index_that_lies_in_the_array_is_taken_as_the_check_takes_it(opt: str):
    # It is taken before the check. ``with_every_index_checked`` sends the same number through the
    # whole check, as every number went before. ``kept`` can be missing or infinite.
    plain, kept = [], []
    for index in (tables._end_relative_index, tables._absolute_index):
        for method, keep in (("get", tables._integer_get_index), ("set", tables.index_with_infinity)):
            emit = partial(tables.ARRAY_INDEX_METHODS[method], "values", index=index)
            for calls, number, whole in (
                    (plain, "number", "number"),
                    (kept, tables.DoubleIndex("number", keep), keep("number"))):
                quick = emit([number, "-1.0"])
                checked = with_every_index_checked(emit([whole, "-1.0"]))
                assert "if(__pf_array_holds_index)" in quick
                assert "__pf_array_holds_index" not in checked
                calls.append(f"    compare([&](auto& values) {{ return {quick}; }},\n"
                             f"            [&](auto& values) {{ return {checked}; }});\n")
    driver = r"""
#include <cmath>
#include <iostream>
#include <string>
#include <vector>
template <class Call> std::string outcome(std::vector<double> values, Call call) {
    std::string text;
    try {
        if constexpr (std::is_void_v<decltype(call(values))>) call(values);
        else text = std::to_string(call(values));
    } catch (const std::exception& error) {
        text = error.what();
    }
    for (double value : values) text += " " + std::to_string(value);
    return text;
}
template <class Number> void compare_all(const std::vector<double>& start, Number number) {
    const auto compare = [&](auto quick, auto checked) {
        const std::string said = outcome(start, quick), expected = outcome(start, checked);
        if (said != expected)
            std::cout << number << " of " << start.size() << ": " << said << ", not " << expected << "\n";
    };
@PLAIN@    if constexpr (std::is_same_v<Number, double>) {
@KEPT@    }
}
int main() {
    for (size_t size : {0, 1, 3}) {
        std::vector<double> start;
        while (start.size() < size) start.push_back(10.0 * (start.size() + 1));
        for (double near : {0.0, 0.5, 1.0, 2.0, 2.5, 3.0, 4.0, 2147483648.0, 4294967296.0,
                            9007199254740992.0, 9223372036854775808.0, 18446744073709551616.0,
                            1e300, HUGE_VAL, double(NAN)})
            for (double number : {near, -near, std::nextafter(near, 0.0), -std::nextafter(near, 0.0),
                                  std::nextafter(near, HUGE_VAL)})
                compare_all(start, number);
        for (int number : {0, 1, 2, 3, 4, -1, -3, -4, 2147483647, -2147483647, na<int>()})
            compare_all(start, number);
        for (int64_t number : {INT64_C(0), INT64_C(2), INT64_C(3), INT64_C(-1), INT64_C(-4),
                               INT64_C(4294967296), INT64_C(4294967298), INT64_C(-4294967295),
                               INT64_MAX, -INT64_MAX, na<int64_t>()})
            compare_all(start, number);
    }
}
""".replace("@PLAIN@", "".join(plain)).replace("@KEPT@", "".join(kept))
    assert _compile_and_run(_generate("seed = close") + driver, opt=opt) == ""


def test_percentrank_valid_and_degenerate_indices_runtime():
    driver = r"""
#include <cmath>
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 2;
    }
    std::cout << strategy.low << " " << strategy.high << " "
              << strategy.keyword_function << " "
              << strategy.keyword_mixed << " "
              << strategy.keyword_method << " "
              << strategy.keyword_temporary << " "
              << strategy.keyword_stateful << " "
              << strategy.keyword_order_code << " "
              << std::isnan(strategy.empty_rank) << " "
              << std::isnan(strategy.singleton_rank) << " "
              << strategy.call_count << " " << strategy.call_code << "\n";
}
"""
    output = _compile_and_run(
        transpile(_PERCENTRANK_VALID_AND_DEGENERATE_SOURCE) + driver
    )
    assert tuple(int(float(value)) for value in output.split()) == (
        0,
        100,
        100,
        100,
        100,
        100,
        100,
        12,
        1,
        1,
        2,
        12,
    )


def test_percentrank_internal_names_compile_without_self_initialization():
    cpp = transpile(_PERCENTRANK_INTERNAL_NAME_SOURCE)
    assert "auto&& __pf_array=(__pf_array)" not in cpp
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 2;
    }
    std::cout << strategy.rank << "\n";
}
"""
    assert float(_compile_and_run(cpp + driver)) == 100.0


def test_percentrank_oob_indices_surface_deterministic_last_error():
    driver = r"""
#include <iostream>
int main() {
    for (int selector = 1; selector <= 5; ++selector) {
        GeneratedStrategy strategy;
        double value = static_cast<double>(selector);
        Bar bar{value, value, value, value, 1.0, selector};
        strategy.run(&bar, 1);
        std::cout << selector << "\t" << strategy.last_error() << "\n";
    }
}
"""
    output = _compile_and_run(transpile(_PERCENTRANK_BOUNDS_ERROR_SOURCE) + driver)
    assert output.splitlines() == [
        # TradingView's words, the private fixture krunerr_tv/array_negative_index_verdicts.json.
        "1\tIn 'array.percentrank()' function. Index -1 is out of bounds, array size is 3.",
        "2\tIn 'array.percentrank()' function. Index 3 is out of bounds, array size is 3.",
        # Recorded on TradingView (2026-12-23): a missing index reads the first element, an infinite one is
        # the greatest whole number.
        "3\t",
        "4\tIn 'array.percentrank()' function. Index 2147483647 is out of bounds, array size is 3.",
        # Derived from the infinite index of a list with one element, which stops there, too.
        "5\tIn 'array.percentrank()' function. Index -999 is out of bounds, array size is 1.",
    ]


def test_percentrank_error_preserves_receiver_index_order_and_halts():
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    std::cout << strategy.last_error() << "\n";
    for (auto value : strategy.order) std::cout << value;
    std::cout << " " << strategy.after << "\n";
}
"""
    output = _compile_and_run(
        transpile(_PERCENTRANK_ERROR_ORDER_SOURCE) + driver
    ).splitlines()
    # TradingView's words, the private fixture krunerr_tv/array_negative_index_verdicts.json.
    assert output == [
        "In 'array.percentrank()' function. Index -1 is out of bounds, array size is 3.",
        "12 0",
    ]


@pytest.mark.parametrize(
    "access",
    [
        "array.get(array.from(Pivot.new(1), Pivot.new(2)), -1)",
        "array.first(array.from(Pivot.new(1), Pivot.new(2)))",
        "array.from(Pivot.new(1), Pivot.new(2)).last()",
    ],
)
def test_temporary_udt_access_returns_safe_value(access: str):
    source = f'''//@version=6
strategy("Temporary UDT checked access")
type Pivot
    float level
probe() =>
    Pivot p = {access}
    p.level := 7
    p.level
observed = probe()
'''
    cpp = transpile(source)
    assert "::pfudt::pf_safe_Pivot& p =" not in cpp
    assert re.search(r"::pfudt::pf_safe_Pivot p = .*_PF_ARRAY_STOP", cpp)
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 2;
    }
    std::cout << strategy.observed << "\n";
}
"""
    assert float(_compile_and_run(cpp + driver)) == 7.0


def test_nested_array_udt_access_keeps_write_through_alias():
    source = '''//@version=6
strategy("Nested UDT checked access")
type Pivot
    float level
var inner = array.from(Pivot.new(1))
var outer = array.from(inner)
mutate() =>
    Pivot p = array.get(array.get(outer, 0), 0)
    p.level := 9
    0
mutate()
observed = array.get(array.get(outer, 0), 0).level
'''
    cpp = transpile(source)
    assert re.search(r"::pfudt::pf_safe_Pivot p = .*_PF_ARRAY_STOP", cpp)
    assert "::pfudt::pf_safe_Pivot& p =" not in cpp
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 2;
    }
    std::cout << strategy.observed << "\n";
}
"""
    assert float(_compile_and_run(cpp + driver)) == 9.0


def test_valid_negative_indices_and_end_operations_runtime():
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 2;
    }
    std::cout << strategy.get_last << " " << strategy.removed << " "
              << strategy.first_after << " " << strategy.last_after << " "
              << strategy.popped << " " << strategy.shifted << " "
              << strategy.remaining << " " << strategy.temporary << " "
              << strategy.keyword_function << " " << strategy.keyword_method << " "
              << strategy.temporary_method << " "
              << strategy.keyword_set_first << " "
              << strategy.keyword_set_middle << " "
              << strategy.keyword_set_last << " "
              << strategy.keyword_removed_function << " "
              << strategy.keyword_removed_method << " "
              << strategy.keyword_set_remaining << "\n";
}
"""
    output = _compile_and_run(transpile(_VALID_NEGATIVE_SOURCE) + driver)
    assert tuple(int(value) for value in output.split()) == (
        30,
        10,
        99,
        30,
        30,
        99,
        40,
        40,
        40,
        40,
        8,
        55,
        66,
        88,
        66,
        88,
        55,
    )


def test_receiver_index_value_runtime_order_and_one_evaluation():
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 2;
    }
    std::cout << strategy.order_code << " " << strategy.order_size << "\n";
}
"""
    output = _compile_and_run(transpile(_ORDER_SOURCE) + driver)
    order_code, order_size = (int(float(value)) for value in output.split())
    assert (order_code, order_size) == (123, 3)


def test_oob_set_evaluates_receiver_index_and_value_once_before_error():
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    std::cout << strategy.last_error() << "\n";
    for (auto value : strategy.order) std::cout << value;
    std::cout << " " << strategy.after << "\n";
}
"""
    lines = _compile_and_run(transpile(_ERROR_ORDER_SOURCE) + driver).splitlines()
    # TradingView's words, the private fixture krunerr_tv/array_negative_index_verdicts.json.
    assert lines == [
        "In 'array.set()' function. Index 3 is out of bounds, array size is 3.",
        "123 0",
    ]


def test_bool_array_checked_operations_do_not_dangle_vector_bool_proxies():
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 2;
    }
    std::cout << strategy.got << " " << strategy.removed << " "
              << strategy.first_value << " " << strategy.last_value << " "
              << strategy.popped << " " << strategy.shifted << " "
              << strategy.remaining << "\n";
}
"""
    output = _compile_and_run(transpile(_BOOL_ACCESS_SOURCE) + driver)
    assert tuple(int(value) for value in output.split()) == (1, 1, 1, 1, 1, 1, 0)


def test_oob_and_empty_methods_surface_deterministic_last_error():
    driver = r"""
#include <cassert>
#include <iostream>
int main() {
    for (int selector = 1; selector <= 13; ++selector) {
        GeneratedStrategy strategy;
        double value = static_cast<double>(selector);
        Bar bar{value, value, value, value, 1.0, selector};
        strategy.run(&bar, 1);
        // Recorded on TradingView (2026-12-13): a missing get index reads na.
        if (strategy.last_error().empty()) assert(is_na(strategy.sink));
        std::cout << selector << "\t" << strategy.last_error() << "\n";
    }
}
"""
    output = _compile_and_run(transpile(_ERROR_MATRIX_SOURCE) + driver)
    observed = {
        int(selector): message
        for selector, message in (
            line.split("\t", 1) for line in output.splitlines()
        )
    }
    # TradingView's words, the private fixture krunerr_tv/array_negative_index_verdicts.json.
    words = "In 'array.{}()' function. Index {} is out of bounds, array size is 3."
    assert observed == {
        1: words.format("get", 3),
        2: words.format("get", -4),
        3: words.format("set", 3),
        4: words.format("set", -4),
        5: words.format("remove", 3),
        6: words.format("remove", -4),
        7: "Cannot use first() if array is empty.",
        8: "Cannot use last() if array is empty.",
        9: "Cannot use pop() if array is empty.",
        10: "Cannot use shift() if array is empty.",
        # Recorded on TradingView (2026-12-13): array.get continues on a missing index.
        11: "",
        12: "",
        # Recorded on TradingView (2026-12-13): an infinite index stops array.get.
        13: "Division by zero encountered in the 'index' parameter of the 'array.get' function.",
    }


def test_array_typed_udf_parameter_methods_route_by_typespec():
    cpp = with_every_index_checked(
        without_source_rename(transpile(_TYPED_ARRAY_PARAM_METHOD_SOURCE)))

    # Declared parameter element types survive into both the C++ reference
    # signature and method lowering (including vector<bool>'s proxy type and a
    # user-defined element type).
    assert "double rank_pos(std::vector<double>& source, int index)" in cpp
    assert "double rank_kw(std::vector<double>& source, int index)" in cpp
    assert "int mutate_int(std::vector<int>& source)" in cpp
    assert "bool probe_bool(std::vector<bool>& source)" in cpp
    assert "double mutate_pivot(std::vector<::pfudt::pf_safe_Pivot>& source)" in cpp
    assert (
        "double shadow_array_probe(std::vector<std::string>& shadow_array)"
        in cpp
    )
    assert (
        "double shadow_map_rank(std::vector<double>& shadow_map, int index)"
        in cpp
    )
    assert (
        "double shadow_matrix_rank(std::vector<double>& shadow_matrix, int index)"
        in cpp
    )
    assert (
        "std::vector<std::string> copied = "
        "std::vector<std::string>(shadow_array);"
    ) in cpp

    # Both positional and keyword PercentRank forms use the non-normalizing,
    # checked lowering.  The remaining checked reads use the separate v6
    # negative-index normalization expression.
    assert cpp.count("int64_t __pf_array_index=__pf_raw_index;") == 4
    assert "int64_t __pf_array_index=__pf_raw_index<0?" in cpp
    assert cpp.count("_PF_ARRAY_STOP") >= 2

    # Read and mutation methods no longer leak as raw, invalid C++ member
    # calls.  Mutation still targets the reference parameter directly.
    for raw_call in (
        "source.percentrank(",
        "source.set(",
        "source.push(",
        "source.get(",
        "source.first(",
        "source.last(",
        "shadow_array.push(",
        "shadow_array.copy(",
        "shadow_map.percentrank(",
        "shadow_matrix.percentrank(",
    ):
        assert raw_call not in cpp
    assert "source.push_back(10);" in without_list_memory(cpp)
    assert "source.push_back(true);" in without_list_memory(cpp)
    assert re.search(r"::pfudt::pf_safe_Pivot p = .*_PF_ARRAY_STOP", cpp)
    assert "::pfudt::pf_safe_Pivot& p =" not in cpp

    # The checked set wrapper evaluates index then value exactly once.  Its
    # nested-call spelling closes in reverse textual order, locking execution
    # order the same way as the namespace/global/local receiver lanes.
    statement = next(
        line for line in cpp.splitlines()
        if "next_index()" in line and "next_value()" in line
    )
    assert statement.count("next_index()") == 1
    assert statement.count("next_value()") == 1
    assert statement.index("[&](auto&& __pf_array)") < statement.index(
        "[&](auto&& __pf_raw_index_value)"
    ) < statement.index("[&](auto&& __pf_array_value)")
    assert statement.index("}((next_value()))") < statement.index(
        "}((next_index()))"
    )


def test_array_typed_udf_parameter_methods_preserve_runtime_aliases():
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 2;
    }
    std::cout << strategy.rank_pos_result << " "
              << strategy.rank_kw_result << " "
              << strategy.int_result << " "
              << strategy.int_caller_value << " "
              << strategy.int_caller_size << " "
              << strategy.bool_result << " "
              << strategy.bool_caller_value << " "
              << strategy.bool_caller_size << " "
              << strategy.pivot_result << " "
              << strategy.pivot_caller_value << " "
              << strategy.shadow_map_result << " "
              << strategy.shadow_matrix_result << " "
              << strategy.string_caller_size << " "
              << strategy.shadow_array_copy_size << " "
              << strategy.order_code << "\n";
}
"""
    output = _compile_and_run(
        transpile(_TYPED_ARRAY_PARAM_METHOD_SOURCE) + driver
    )
    assert tuple(int(float(value)) for value in output.split()) == (
        100,
        100,
        9,
        9,
        3,
        1,
        0,
        2,
        7,
        7,
        100,
        100,
        2,
        1,
        12,
    )
