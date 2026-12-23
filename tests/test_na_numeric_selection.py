"""Nullable numeric selections retain their storage at each scope boundary."""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import compile_cpp, run_emitted_tu
from tests._numeric_expected import integer_arithmetic, integer_store, integer_to_double


def _source(body: str) -> str:
    return (
        '//@version=6\nstrategy("numeric selection")\n'
        "c = close > open\n"
        "int k = c ? 1 : na\n"
        + body
        + '\nif bar_index == 5\n    strategy.entry("L", strategy.long)\n'
    )


_ROWS = [
    pytest.param(
        "y = math.max(c ? 1 : na, 0)\n",
        ("? (1) : (na<double>())",),
        "1 0 0 1 1 1\n",  # max(na, 0) is na; max(1, 0) is 1.
        0,
        id="math-source",
    ),
    pytest.param(
        "y = ta.sma(c ? 1 : na, 2)\n",
        ("? (1) : (na<double>())", ".compute("),
        "1 0 0 1 1 1\n",  # Two missing samples give na; mean(1, 1) is 1.
        0,
        id="ta-source",
    ),
    pytest.param(
        "t = c ? time : na\n"
        "y = t + 60000 < time ? 1.0 : 0.0\n",
        ("double t = 0.0;", "? (current_bar_.timestamp) : (na<double>())"),
        "0 0 0 0 1 1\n",  # na compares false; time + 60000 is later than time.
        0,
        id="untyped-time-future",
    ),
    pytest.param(
        "t = c ? time : na\n"
        "y = t - 60000 < time ? 1.0 : 0.0\n",
        ("double t = 0.0;", "? (current_bar_.timestamp) : (na<double>())"),
        "0 0 0 1 1 1\n",  # na compares false; time - 60000 is earlier than time.
        0,
        id="untyped-time-past",
    ),
    pytest.param(
        "x = c ? bar_index : na\n"
        "y = x + 1\n",
        ("double x = 0.0;", "? (pine_bar_index()) : (na<double>())"),
        "1 0 0 2 1 1\n",  # na + 1 is na; the second bull bar has index 1, so 1 + 1 is 2.
        0,
        id="untyped-bar-index",
    ),
    pytest.param(
        "add_half(bool choose) =>\n"
        "    x = choose ? 1 : na\n"
        "    x + 0.5\n"
        "y = add_half(c)\n",
        ("double x = ", "? (1) : (na<double>())"),
        "1 0 0 1.5 1 1\n",  # The local is na or 1; adding 0.5 gives na or 1.5.
        0,
        id="local-addition",
    ),
    pytest.param(
        "half_distance(bool choose) =>\n"
        "    x = choose ? 1 : na\n"
        "    (bar_index - x) / 2\n"
        "y = half_distance(c)\n",
        ("double x = ", "? (1) : (na<double>())"),
        "1 0 0 0 1 1\n",  # (index - na) / 2 is na; on bull bar 1, (1 - 1) / 2 is 0.
        0,
        id="local-division",
    ),
    pytest.param(
        "a = high > open\n"
        "b = c\n"
        "float z = a ? (b ? 1 : na) : 2.5\n"
        "y = z\n",
        ("? (1) : (na<double>())",),
        "1 0 0 1 1 1\n",  # Both bars select the inner arm: missing on bear, 1 on bull.
        0,
        id="nested-float",
    ),
    pytest.param(
        "values = array.from(1)\n"
        "y = c ? values.shift() : na\n"
        "remaining = values.size()\n"
        "if remaining != (c ? 0 : 1)\n"
        '    runtime.error("selection must evaluate only its chosen arm")\n',
        ("double y = 0.0;", ": (na<double>())"),
        "1 0 0 1 1 1\n",  # Bear leaves the array alone; bull shifts its only element once.
        1,
        id="selected-effect",
    ),
    pytest.param(
        "choose_value(bool choose) =>\n"
        "    values = array.from(7)\n"
        "    choose ? na : values.shift()\n"
        "y = choose_value(not c) + 1\n",
        ("double choose_value(bool choose)", "? (na<double>()) : ("),
        "1 0 0 8 1 1\n",  # Bear gives NaN + 1 = NaN; bull gives 7 + 1 = 8.
        1,
        id="array-element-return-na-first",
    ),
    pytest.param(
        "choose_value(bool choose) => choose ? na : 1\n"
        "selected = choose_value(not c)\n"
        "y = selected + 1\n"
        "plot(selected)\nplot(y)\n",
        ("double choose_value(bool choose)", "? (na<double>()) : (1)"),
        "1 0 0 2 1 1\n",  # Bear returns NaN; bull returns 1, then 1 + 1 = 2.
        0,
        id="literal-return-na-first",
    ),
    pytest.param(
        "choose_value(bool choose) => choose ? na : time\n"
        "selected = choose_value(not c)\n"
        "y = selected + 1\n"
        "plot(selected)\nplot(y)\n",
        ("double choose_value(bool choose)", "? (na<double>()) : (current_bar_.timestamp)"),
        "1 0 0 1700000060001 1 1\n",  # Bull bar 1 has time 1700000060000; adding 1 is exact.
        0,
        id="timestamp-return-na-first",
    ),
    pytest.param(
        "choose_value(bool choose) => choose ? na : bar_index\n"
        "selected = choose_value(not c)\n"
        "y = selected + 1\n"
        "plot(selected)\nplot(y)\n",
        ("double choose_value(bool choose)", "? (na<double>()) : (pine_bar_index())"),
        "1 0 0 2 1 1\n",  # Bear returns NaN; bull bar 1 returns index 1, then 1 + 1 = 2.
        0,
        id="bar-index-return-na-first",
    ),
    pytest.param(
        "choose_value(bool choose) =>\n"
        "    n = 5\n"
        "    choose ? na : n\n"
        "selected = choose_value(not c)\n"
        "y = selected + 1\n"
        "plot(selected)\nplot(y)\n",
        ("double choose_value(bool choose)", "? (na<double>()) : ("),
        "1 0 0 6 1 1\n",  # Bear returns NaN; bull returns the local 5, then 5 + 1 = 6.
        0,
        id="local-integer-return-na-first",
    ),
    pytest.param(
        "type Holder\n"
        "    array<int> items\n"
        "choose_value(bool choose) =>\n"
        "    holder = Holder.new(array.from(7))\n"
        "    choose ? na : holder.items.shift()\n"
        "selected = choose_value(not c)\n"
        "y = selected + 1\n"
        "plot(selected)\nplot(y)\n",
        ("double choose_value(bool choose)", "? (na<double>()) : ("),
        "1 0 0 8 1 1\n",  # Bear returns NaN; bull shifts 7 from its fresh field array, then adds 1.
        1,
        id="field-array-return-na-first",
    ),
    pytest.param(
        "choose_value(bool choose) => choose ? na : array.from(7).shift()\n"
        "selected = choose_value(not c)\n"
        "y = selected + 1\n"
        "plot(selected)\nplot(y)\n",
        ("double choose_value(bool choose)", "? (na<double>()) : ("),
        "1 0 0 8 1 1\n",  # The missing branch is NaN; the temporary's sole element is 7.
        1,
        id="temporary-array-return-na-first",
    ),
    pytest.param(
        "choose_value(bool choose) =>\n"
        "    values = array.from(7)\n"
        "    selected_value = choose ? na : values.shift()\n"
        "    selected_value\n"
        "selected = choose_value(not c)\n"
        "y = selected + 1\n"
        "plot(selected)\nplot(y)\n",
        ("double choose_value(bool choose)", "double selected_value = ", "? (na<double>()) : ("),
        "1 0 0 8 1 1\n",  # The alias preserves NaN on bear and 7 on bull before addition.
        1,
        id="aliased-array-return-na-first",
    ),
    pytest.param(
        "type Holder\n"
        "    array<int> items\n"
        "method take(Holder this, bool choose) =>\n"
        "    choose ? na : this.items.shift()\n"
        "holder = Holder.new(array.from(7))\n"
        "selected = holder.take(not c)\n"
        "y = selected + 1\n"
        "plot(selected)\nplot(y)\n",
        ("double _udt_Holder_take(", "? (na<double>()) : ("),
        "1 0 0 8 1 1\n",  # Each bar creates one field array; the method selects NaN or 7.
        1,
        id="method-array-return-na-first",
    ),
    pytest.param(
        "choose_value(bool choose) =>\n"
        "    values = map.new<string, int>()\n"
        '    values.put("k", 7)\n'
        '    choose ? na : values.get("k")\n'
        "selected = choose_value(not c)\n"
        "y = selected + 1\n"
        "plot(selected)\nplot(y)\n",
        ("double choose_value(bool choose)", "? (na<double>()) : ("),
        "1 0 0 8 1 1\n",  # Bear returns NaN; the populated map returns 7 on bull, then adds 1.
        1,
        id="map-value-return-na-first",
    ),
    pytest.param(
        "choose_value(bool choose) =>\n"
        "    values = matrix.new<int>(1, 1, 7)\n"
        "    choose ? na : values.get(0, 0)\n"
        "selected = choose_value(not c)\n"
        "y = selected + 1\n"
        "plot(selected)\nplot(y)\n",
        ("double choose_value(bool choose)", "? (na<double>()) : ("),
        "1 0 0 8 1 1\n",  # Bear returns NaN; the single matrix element is 7 on bull, then adds 1.
        1,  # An integer-valued arm, like the map's value above: a missing one stays missing.
        id="matrix-value-return-na-first",
    ),
    pytest.param(
        "choose_value(value, bool choose) => choose ? na : value\n"
        "selected = choose_value(5, not c)\n"
        "y = selected + 1\n"
        "plot(selected)\nplot(y)\n",
        ("double choose_value(int value, bool choose)",
         "? (na<double>()) : (value)"),
        "1 0 0 6 1 1\n",  # The integer argument is 5; the missing function result is NaN.
        0,  # ea9ad9d: the parameter's only actual is the present literal 5.
        id="untyped-parameter-na-first",
    ),
    pytest.param(
        "choose_value(value, bool choose) => choose ? value : na\n"
        "selected = choose_value(5, c)\n"
        "y = selected + 1\n"
        "plot(selected)\nplot(y)\n",
        ("double choose_value(int value, bool choose)",
         "? (value) : (na<double>())"),
        "1 0 0 6 1 1\n",  # Bear selects NaN; bull returns the integer argument 5, then adds 1.
        0,  # ea9ad9d: the parameter's only actual is the present literal 5.
        id="untyped-parameter-na-second",
    ),
]


def _assert_nullable_target(cpp: str) -> None:
    # A nullable integer selection needs double storage so arithmetic preserves na.
    assert "double k = 0.0;" in cpp
    assignment = next(
        line.strip() for line in cpp.splitlines()
        if line.strip().startswith("k = ")
    )
    assert "? (1) : (na<double>())" in assignment
    assert "na<int>()" not in assignment


@pytest.mark.parametrize("body,fragments,expected,adapters", _ROWS)
def test_numeric_selection_emits_nan_with_a_declared_integer(
    body: str, fragments: tuple[str, ...], expected: str, adapters: int,
) -> None:
    cpp = transpile(_source(body))
    for fragment in fragments:
        assert fragment in cpp
    _assert_nullable_target(cpp)
    # Only an integer-valued arm needs conversion before the double join.
    assert cpp.count("auto _pf_w = (") == adapters
    assert cpp.count(
        "else return is_na(_pf_w) ? na<double>() : (double)_pf_w; }()"
    ) == adapters
    compile_cpp(cpp, label="numeric-selection")


_DRIVER = r"""
#include <cmath>
#include <cstdio>
#include <limits>
#include <type_traits>

int main() {
    GeneratedStrategy bear_strategy;
    GeneratedStrategy bull_strategy;
    static_assert(std::is_same_v<decltype(bear_strategy.y), double>);
    static_assert(std::is_same_v<decltype(bear_strategy.k), double>);
    pineforge::Bar bears[] = {
        {100.0, 101.0, 98.0, 99.0, 10.0, 1700000000000LL},
        {100.0, 101.0, 98.0, 99.0, 10.0, 1700000060000LL},
    };
    pineforge::Bar bulls[] = {
        {100.0, 102.0, 99.0, 101.0, 10.0, 1700000000000LL},
        {100.0, 102.0, 99.0, 101.0, 10.0, 1700000060000LL},
    };
    bear_strategy.run(bears, 2);
    bull_strategy.run(bulls, 2);
    if (!bear_strategy.last_error().empty() || !bull_strategy.last_error().empty())
        return 1;
    const bool bear_na = std::isnan(bear_strategy.y);
    const bool bull_na = std::isnan(bull_strategy.y);
    std::printf("%d %.17g %d %.17g %d %d\n",
                bear_na, bear_na ? 0.0 : bear_strategy.y,
                bull_na, bull_na ? 0.0 : bull_strategy.y,
                std::isnan(bear_strategy.k),
                bull_strategy.k == 1.0);
}
"""


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
@pytest.mark.parametrize("body,fragments,expected,adapters", _ROWS)
def test_numeric_selection_values_on_bear_and_bull_bars(
    body: str, fragments: tuple[str, ...], expected: str, adapters: int, opt: str,
) -> None:
    assert run_emitted_tu(
        transpile(_source(body)), _DRIVER, opt=opt, label="numeric-selection",
    ) == expected


_BINARY_ROWS = [
    pytest.param(
        "float y = array.size(array.new_float(3)) + na\n",
        "+ na<double>()",
        "1 0 1 0 1 1\n",  # The size is 3 on both feeds; 3 + NaN is NaN.
        id="array-size-addition",
    ),
    pytest.param(
        "float y = array.size(array.new_float(3)) / na\n",
        "/ (double)(na<double>())",
        "1 0 1 0 1 1\n",  # 3 / NaN is NaN on either feed.
        id="array-size-division",
    ),
    pytest.param(
        "float y = array.size(array.new_float(3)) % na\n",
        ", (double)(na<double>())",
        "1 0 1 0 1 1\n",  # fmod(3, NaN) is NaN on either feed.
        id="array-size-remainder",
    ),
]


@pytest.mark.parametrize("body,fragment,expected", _BINARY_ROWS)
def test_numeric_binary_na_and_string_concatenation_emit_the_numeric_nan(
    body: str, fragment: str, expected: str,
) -> None:
    cpp = transpile(_source(body + 's = "a" + na\n'))
    # Numeric addition, division and remainder keep NaN rather than INT_MIN.
    assert fragment in cpp
    # The numeric NaN is formatted once as "nan", so the string is "anan".
    assert 's = (std::string("a") + std::to_string(na<double>()));' in cpp
    _assert_nullable_target(cpp)
    compile_cpp(cpp, label="numeric-and-string-na")


_BINARY_DRIVER = _DRIVER.replace(
    "    const bool bear_na",
    '    if (bear_strategy.s != "anan" || bull_strategy.s != "anan") return 2;\n'
    "    const bool bear_na",
)


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
@pytest.mark.parametrize("body,fragment,expected", _BINARY_ROWS)
def test_numeric_binary_na_and_string_concatenation_values(
    body: str, fragment: str, expected: str, opt: str,
) -> None:
    # "a" followed by the numeric na text "nan" is the literal string "anan".
    assert run_emitted_tu(
        transpile(_source(body + 's = "a" + na\n')),
        _BINARY_DRIVER, opt=opt, label="numeric-and-string-na",
    ) == expected


_INTEGER_TARGET_BODY = """accept_int(int value) => value
local_int(bool choose) =>
    int local = choose ? 1 : na
    local
returned_int(bool choose) =>
    choose ? 1 : na
argument_value = accept_int(c ? 1 : na)
local_value = local_int(c)
return_value = returned_int(c)
int wide = c ? time : na
y = math.max(c ? 1 : na, 0)
"""


def test_nullable_integer_targets_keep_their_scope_storage() -> None:
    cpp = transpile(_source(_INTEGER_TARGET_BODY))
    # A declared parameter, local and integer return keep guarded integer storage.
    assert "int accept_int(int value)" in cpp
    assert "int local = [&](){ auto _pf_v = (" in cpp
    assert "int local_int(bool choose)" in cpp
    assert "int returned_int(" in cpp
    assert "int argument_value = 0;" in cpp
    assert "int local_value = 0;" in cpp
    assert "int return_value = 0;" in cpp
    # The timestamp is exactly representable as a double beside a NaN arm.
    assert "double wide = " in cpp
    assert "? (current_bar_.timestamp) : (na<double>())" in cpp
    # The independent math argument still takes the default NaN representation.
    assert "? (1) : (na<double>())" in cpp
    _assert_nullable_target(cpp)
    compile_cpp(cpp, label="integer-selection-targets")


_INTEGER_TARGET_DRIVER = _DRIVER.replace(
    "    const bool bear_na",
    r"""    static_assert(std::is_same_v<decltype(bear_strategy.argument_value), int>);
    static_assert(std::is_same_v<decltype(bear_strategy.local_value), int>);
    static_assert(std::is_same_v<decltype(bear_strategy.return_value), int>);
    static_assert(std::is_same_v<decltype(bear_strategy.wide), double>);
    if (bear_strategy.argument_value != -2147483648LL
            || bear_strategy.local_value != -2147483648LL
            || bear_strategy.return_value != -2147483648LL
            || !std::isnan(bear_strategy.wide))
        return 2;
    if (bull_strategy.argument_value != 1.0 || bull_strategy.local_value != 1.0
            || bull_strategy.return_value != 1.0 || bull_strategy.wide != 1700000060000.0)
        return 3;
    const bool bear_na""",
)


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_integer_targets_preserve_na_beside_float_consumers(opt: str) -> None:
    # Bear has three INT_MIN values and a NaN timestamp; bull has 1 and the timestamp.
    assert run_emitted_tu(
        transpile(_source(_INTEGER_TARGET_BODY)), _INTEGER_TARGET_DRIVER,
        opt=opt, label="integer-selection-targets",
    ) == "1 0 0 1 1 1\n"


_CONSUMER_ROWS = [
    pytest.param(
        "selected = k\n",
        ("double selected = 0.0;",),
        "1 0 0 2 1 1\n",  # The global is NaN or 1, so adding 1 yields NaN or 2.
        id="global",
    ),
    pytest.param(
        "float selected = 0.0\n"
        "if high > open\n"
        "    int local = c ? 1 : na\n"
        "    selected := local\n",
        ("double local = ",),
        "1 0 0 2 1 1\n",  # Both feeds enter the block; its local selects NaN or 1.
        id="block-local",
    ),
]


_INT64_CONSUMER_VALUES = (
    "-9223372036854775808 nan 0 NaN nan nan -9223372036854775808 1\n"
    "1 2 1 1 1 1 1 0\n"
)


# A method whose int parameter comes back unchanged.
_TAKE_METHOD = (
    "type Holder\n"
    "    int seed\n"
    "method take(Holder self, int value) => self, value\n"
    "holder = Holder.new(0)\n"
)


_FUNCTION_CONSUMER_ROWS = [
    pytest.param(
        "var int held = c ? 1 : na\n"
        "selected = held\n",
        ("int64_t held = na<int64_t>();",),
        "int64_t", _INT64_CONSUMER_VALUES,
        id="persistent-global",
    ),
    pytest.param(
        "varip int held = c ? 1 : na\n"
        "selected = held\n",
        ("int64_t held = na<int64_t>();",),
        "int64_t", _INT64_CONSUMER_VALUES,
        id="persistent-intrabar-global",
    ),
    pytest.param(
        "int current = c ? 1 : na\n"
        "previous = current[1]\n"
        "selected = current\n"
        "if (bar_index == 0 or not c) and not na(previous)\n"
        '    runtime.error("missing history must remain na")\n'
        "if bar_index == 1 and c and previous != 1\n"
        '    runtime.error("previous bull value must be one")\n',
        ("Series<int64_t> current",),
        "int64_t", _INT64_CONSUMER_VALUES,
        id="global-history",
    ),
    pytest.param(
        "choose_local(bool choose) =>\n"
        "    int local = choose ? 1 : na\n"
        "    local\n"
        "selected = choose_local(c)\n",
        ("int local = [&](){ auto _pf_v = (", "int choose_local("),
        "int",
        "-2147483648 nan 0 NaN nan nan -2147483648 1\n"
        "1 2 1 1 1 1 1 0\n",  # Integer slots retain na; double consumers receive NaN.
        id="function-local",
    ),
    pytest.param(
        "choose_leaf(bool choose) =>\n"
        "    int leaf = choose ? 1 : na\n"
        "    leaf\n"
        "choose_caller(bool choose) =>\n"
        "    int local = choose_leaf(choose)\n"
        "    local\n"
        "selected = choose_caller(c)\n",
        ("int leaf = [&](){ auto _pf_v = (", "int choose_leaf(",
         "int local = choose_leaf(choose);", "int choose_caller("),
        "int",
        "-2147483648 nan 0 NaN nan nan -2147483648 1\n"
        "1 2 1 1 1 1 1 0\n",  # Both calls keep integer na before the double boundary.
        id="local-through-call",
    ),
    pytest.param(
        "accept_value(int value) => value\n"
        "selected = accept_value(c ? 1 : na)\n",
        ("int accept_value(int value)", "accept_value([&](){ auto _pf_v = ("),
        "int",
        "-2147483648 nan 0 NaN nan nan -2147483648 1\n"
        "1 2 1 1 1 1 1 0\n",  # The integer argument remains missing through addition.
        id="parameter",
    ),
    pytest.param(
        "default_value(int value = true ? na : 1) => value\n"
        "selected = c ? default_value(1) : default_value()\n",
        ("int default_value(int value)", "default_value([&](){ auto _pf_v = ("),
        "int",
        "-2147483648 nan 0 NaN nan nan -2147483648 1\n"
        "1 2 1 1 1 1 1 0\n",  # Bear narrows the missing default to INT_MIN; bull passes 1.
        id="parameter-default",
    ),
    pytest.param(
        "choose_return(bool choose) => choose ? 1 : na\n"
        "selected = choose_return(c)\n",
        ("int choose_return(", "return [&](){ auto _pf_v = ("),
        "int",
        "-2147483648 nan 0 NaN nan nan -2147483648 1\n"
        "1 2 1 1 1 1 1 0\n",  # The integer return stays na through its double consumers.
        id="return",
    ),
    pytest.param(
        "choose_nested(bool choose) =>\n"
        "    int local = high > open ? (choose ? 1 : na) : 2\n"
        "    local\n"
        "selected = choose_nested(c)\n",
        ("int local = [&](){ auto _pf_v = (", "int choose_nested("),
        "int",
        "-2147483648 nan 0 NaN nan nan -2147483648 1\n"
        "1 2 1 1 1 1 1 0\n",  # Both feeds take the inner selection, then narrow to INT_MIN or 1.
        id="nested-local",
    ),
    pytest.param(
        "history_value(int value) =>\n"
        "    previous = value[1]\n"
        "    na(previous) ? value : previous\n"
        "selected = history_value(c ? 1 : na)\n",
        ("int64_t history_value_cs0(const Series<int64_t>& value)",
         f"double previous = {integer_to_double('value[1]')};"),
        "int64_t", _INT64_CONSUMER_VALUES,
        # Missing parameter history becomes NaN before the fallback reads it.
        id="parameter-history",
    ),
    pytest.param(
        "choose_loop(bool choose) =>\n"
        "    for iteration = 0 to 0\n"
        "        int local = choose ? 1 : na\n"
        "        local\n"
        "selected = choose_loop(c)\n",
        ("int local = [&](){ auto _pf_v = (", "double choose_loop("),
        "double",
        # The int local retains its sentinel; the double loop result receives NaN.
        "NaN nan 0 NaN nan nan NaN 1\n"
        "1 2 1 1 1 1 1 0\n",
        id="loop-return",
    ),
    pytest.param(
        "choose_assignment(bool choose) =>\n"
        "    int local = choose ? 1 : na\n"
        "    local := choose ? 1 : na\n"
        "selected = choose_assignment(c)\n",
        ("int local = [&](){ auto _pf_v = (", "int choose_assignment(",
         "local = [&](){ auto _pf_v = ("),
        "int",
        "-2147483648 nan 0 NaN nan nan -2147483648 1\n"
        "1 2 1 1 1 1 1 0\n",  # The assignment narrows to INT_MIN or 1 and returns that integer.
        id="assignment-return",
    ),
    pytest.param(
        "choose_shadow(bool choose) =>\n"
        "    int captured = k\n"
        "    int k = choose ? 1 : na\n"
        "    captured\n"
        "selected = choose_shadow(c)\n",
        ("int captured = [&](){ auto _pf_v = (", "int choose_shadow(",
         "int k = [&](){ auto _pf_v = ("),
        "int",
        "-2147483648 nan 0 NaN nan nan -2147483648 1\n"
        "1 2 1 1 1 1 1 0\n",  # The earlier global read narrows to INT_MIN or 1 before shadowing.
        id="global-before-local-shadow",
    ),
    pytest.param(
        _TAKE_METHOD + "selected = holder.take(math.abs(k))\n",
        ("_udt_Holder_take(holder, [&](){ auto _pf_v = (",),
        "int",
        "-2147483648 nan 0 NaN nan nan -2147483648 1\n"
        "1 2 1 1 1 1 1 0\n",  # abs(na) stays missing in the parameter; abs(1) is 1.
        id="method-parameter-math-call",
    ),
    pytest.param(
        _TAKE_METHOD + "selected = holder.take(math.max(k, 3) + 1)\n",
        ("_udt_Holder_take(holder, [&](){ auto _pf_v = (",),
        "int",
        "-2147483648 nan 0 NaN nan nan -2147483648 1\n"
        "4 5 1 4 4 4 4 0\n",  # max(na, 3) + 1 is na; max(1, 3) + 1 is 4.
        id="method-parameter-arithmetic",
    ),
    pytest.param(
        _TAKE_METHOD + "selected = holder.take(c ? math.abs(k) : na)\n",
        ("_udt_Holder_take(holder, [&](){ auto _pf_v = (",),
        "int",
        "-2147483648 nan 0 NaN nan nan -2147483648 1\n"
        "1 2 1 1 1 1 1 0\n",  # Bear takes the na arm; bull takes abs(1), which is 1.
        id="method-parameter-conditional-around-math",
    ),
    pytest.param(
        _TAKE_METHOD + "selected = holder.take(c ? math.max(k, 3) : 7)\n",
        ("_udt_Holder_take(holder, ",),
        "int",
        # Never missing: bear takes 7, bull takes max(1, 3), which is 3.
        "7 8 1 7 7 7 7 0\n"
        "3 4 1 3 3 3 3 0\n",
        id="method-parameter-present",
    ),
    # An argument held in 64 bits: a missing one stays missing in the 32-bit
    # parameter. docs/reference/known-codegen-quirks.md, "Preserve `na` at
    # numeric boundaries": "an integer crossing between those widths, must go
    # through `helpers.na_preserving_int_cast`". Beside each stands the same
    # argument with a number in it.
    pytest.param(
        _TAKE_METHOD
        + "var int n = na\n"
        "if c\n"
        "    n := 1\n"
        "selected = holder.take(n + 1)\n",
        ("int n;",
         "_udt_Holder_take(holder, [&](){ auto _pf_v = (([&]() { auto _pna_l = (n); "),
        "int",
        "-2147483648 nan 0 NaN nan nan -2147483648 1\n"
        "2 3 1 2 2 2 2 0\n",  # na + 1 is na; 1 + 1 is 2.
        id="method-parameter-whole-sum",
    ),
    pytest.param(
        _TAKE_METHOD
        + "var int n = na\n"
        "if c\n"
        "    n := 1\n"
        "else\n"
        "    n := 7\n"
        "selected = holder.take(n + 1)\n",
        ("int n;", "_udt_Holder_take(holder, "),
        "int",
        "8 9 1 8 8 8 8 0\n"
        "2 3 1 2 2 2 2 0\n",  # 7 + 1 is 8; 1 + 1 is 2.
        id="method-parameter-whole-sum-present",
    ),
    pytest.param(
        _TAKE_METHOD
        + "var int held = c ? 1 : na\n"
        "selected = holder.take(held)\n",
        ("int64_t held = na<int64_t>();",
         "_udt_Holder_take(holder, [&](){ auto _pf_v = (held); "),
        "int",
        "-2147483648 nan 0 NaN nan nan -2147483648 1\n"
        "1 2 1 1 1 1 1 0\n",  # Bear holds na from its first bar on; bull holds 1.
        id="method-parameter-held",
    ),
    pytest.param(
        _TAKE_METHOD
        + "var int held = c ? 1 : na\n"
        "if not c\n"
        "    held := 7\n"
        "selected = holder.take(held)\n",
        ("int64_t held = na<int64_t>();", "_udt_Holder_take(holder, "),
        "int",
        "7 8 1 7 7 7 7 0\n"
        "1 2 1 1 1 1 1 0\n",  # Bear writes 7 over the na on each bar; bull holds 1.
        id="method-parameter-held-present",
    ),
    pytest.param(
        _TAKE_METHOD
        + "var int held = c ? 1 : na\n"
        "selected = holder.take(held[1])\n",
        ("Series<int64_t> held",
         "_udt_Holder_take(holder, [&](){ auto _pf_v = (held[1]); "),
        "int",
        # The first bar has none before it, so held[1] is na there on both
        # feeds. On the second bear reads na and bull reads 1, and one number
        # makes no average of two.
        "-2147483648 nan 0 NaN nan nan -2147483648 1\n"
        "1 2 1 1 1 nan 1 0\n",
        id="method-parameter-held-before",
    ),
    pytest.param(
        _TAKE_METHOD
        + "var int held = c ? 1 : na\n"
        "if not c\n"
        "    held := 7\n"
        "selected = bar_index > 0 ? holder.take(held[1]) : holder.take(7)\n",
        ("Series<int64_t> held", "_udt_Holder_take(holder, 7)"),
        "int",
        # Both feeds take 7 on the first bar. On the second bear reads 7 and
        # bull reads 1: the averages are (7 + 7) / 2 = 7 and (7 + 1) / 2 = 4.
        "7 8 1 7 7 7 7 0\n"
        "1 2 1 1 1 4 1 0\n",
        id="method-parameter-held-before-present",
    ),
]


_METHOD_CONSUMER_ROWS = [
    pytest.param(
        "type Holder\n"
        "    int seed\n"
        "method take(Holder self, int value) => self, value\n"
        "holder = Holder.new(0)\n"
        "selected = holder.take(c ? 1 : na)\n",
        "selected = _udt_Holder_take(holder, "
        + integer_store("((c) ? (1) : (na<double>()))") + ");",
        # docs/reference/known-codegen-quirks.md, "Preserve `na` at numeric
        # boundaries": "A `double` expression reaching an `int` / `int64_t`
        # slot [...] must go through `helpers.na_preserving_int_cast`".
        id="method-parameter",
    ),
    pytest.param(
        "type Holder\n"
        "    int seed\n"
        "method take(Holder self, int value = true ? na : 1) => self, value\n"
        "holder = Holder.new(0)\n"
        "selected = c ? holder.take(1) : holder.take()\n",
        "selected = ((c) ? (_udt_Holder_take(holder, 1)) : "
        "(_udt_Holder_take(holder, "
        + integer_store("((true) ? (na<double>()) : (1))") + ")));",
        # The omitted int parameter receives its authored numeric selection at
        # the call, converted by the same sentence of that page. The written 1
        # is never missing and keeps its text.
        id="method-parameter-default",
    ),
]


_CONSUMERS = """y = selected + 1
bool positive = selected > 0
string formatted_value = str.tostring(selected)
maximum = math.max(selected, 0)
average = ta.sma(selected, 2)
plot_value = selected
bool missing_value = na(selected)
plot(plot_value)
direct_y = k + 1
bool direct_positive = k > 0
string direct_text = str.tostring(k)
direct_maximum = math.max(k, 0)
direct_average = ta.sma(k, 2)
direct_plot_value = k
plot(direct_plot_value)
"""


@pytest.mark.parametrize("body,fragments,expected", _CONSUMER_ROWS)
def test_declared_nullable_integer_consumers_keep_double_storage(
    body: str, fragments: tuple[str, ...], expected: str,
) -> None:
    cpp = transpile(_source(body + _CONSUMERS))
    _assert_nullable_target(cpp)
    for fragment in fragments:
        assert fragment in cpp
    # The value supplied to plot stays the same double read as every numeric consumer.
    assert "plot_value = selected;" in cpp
    assert "direct_plot_value = k;" in cpp
    # Default formatting maps a numeric NaN to the literal text "NaN".
    assert "pine_str_tostring_tv(selected, std::string(), syminfo_mintick_)" in cpp
    compile_cpp(cpp, label="nullable-integer-consumers")


# Missing inputs give NaN arithmetic/max/SMA/plot, false comparisons and text "NaN".
# Finite 1 gives y=2, true comparisons, text "1", max=1, SMA(1,1)=1 and plot=1.
_CONSUMER_DRIVER = _DRIVER.replace(
    "    const bool bear_na",
    r"""    static_assert(std::is_same_v<decltype(bear_strategy.selected), double>);
    static_assert(std::is_same_v<decltype(bear_strategy.positive), bool>);
    static_assert(std::is_same_v<decltype(bear_strategy.maximum), double>);
    static_assert(std::is_same_v<decltype(bear_strategy.average), double>);
    static_assert(std::is_same_v<decltype(bear_strategy.plot_value), double>);
    static_assert(std::is_same_v<decltype(bear_strategy.direct_y), double>);
    static_assert(std::is_same_v<decltype(bear_strategy.direct_positive), bool>);
    static_assert(std::is_same_v<decltype(bear_strategy.direct_plot_value), double>);
    if (!std::isnan(bear_strategy.selected) || !bear_strategy.missing_value
            || bear_strategy.positive || bear_strategy.formatted_value != "NaN"
            || !std::isnan(bear_strategy.maximum)
            || !std::isnan(bear_strategy.average)
            || !std::isnan(bear_strategy.plot_value)
            || !std::isnan(bear_strategy.direct_y) || bear_strategy.direct_positive
            || bear_strategy.direct_text != "NaN"
            || !std::isnan(bear_strategy.direct_maximum)
            || !std::isnan(bear_strategy.direct_average)
            || !std::isnan(bear_strategy.direct_plot_value))
        return 2;
    if (bull_strategy.selected != 1.0 || bull_strategy.missing_value
            || !bull_strategy.positive || bull_strategy.formatted_value != "1"
            || bull_strategy.maximum != 1.0 || bull_strategy.average != 1.0
            || bull_strategy.plot_value != 1.0 || bull_strategy.direct_y != 2.0
            || !bull_strategy.direct_positive || bull_strategy.direct_text != "1"
            || bull_strategy.direct_maximum != 1.0 || bull_strategy.direct_average != 1.0
            || bull_strategy.direct_plot_value != 1.0)
        return 3;
    const bool bear_na""",
)


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
@pytest.mark.parametrize("body,fragments,expected", _CONSUMER_ROWS)
def test_declared_nullable_integer_consumers_on_bear_and_bull_bars(
    body: str, fragments: tuple[str, ...], expected: str, opt: str,
) -> None:
    # Two bear samples are NaN; two bull samples are 1, so SMA(2) is NaN or 1.
    assert run_emitted_tu(
        transpile(_source(body + _CONSUMERS)), _CONSUMER_DRIVER,
        opt=opt, label="nullable-integer-consumers",
    ) == expected


@pytest.mark.parametrize("body,fragments,storage,expected", _FUNCTION_CONSUMER_ROWS)
def test_function_integer_consumers_keep_guarded_storage(
    body: str, fragments: tuple[str, ...], storage: str, expected: str,
) -> None:
    cpp = transpile(_source(body + _CONSUMERS))
    _assert_nullable_target(cpp)
    for fragment in fragments:
        assert fragment in cpp
    # Calls keep their result type; arithmetic is assigned to a double.
    initializer = "0.0" if storage == "double" else "0"
    assert f"{storage} selected = {initializer};" in cpp
    assert "double y = 0.0;" in cpp
    expected_sum = (
        "(selected + 1)" if storage == "double"
        else integer_to_double(integer_arithmetic("selected", "+", "1"))
    )
    assert f"y = {expected_sum};" in cpp
    assert "plot_value = selected;" in cpp
    assert "direct_plot_value = k;" in cpp
    assert "pine_str_tostring_tv(selected, std::string(), syminfo_mintick_)" in cpp
    compile_cpp(cpp, label="function-integer-consumers")


# Integer storage preserves its sentinel; double consumers preserve missingness.
_FUNCTION_CONSUMER_DRIVER = _DRIVER.split("    const bool bear_na", 1)[0] + r"""
    static_assert(std::is_same_v<decltype(bear_strategy.selected), _EXPECTED_INT_TYPE>);
    static_assert(std::is_same_v<decltype(bear_strategy.positive), bool>);
    static_assert(std::is_same_v<decltype(bear_strategy.maximum), double>);
    static_assert(std::is_same_v<decltype(bear_strategy.average), double>);
    static_assert(std::is_same_v<decltype(bear_strategy.plot_value), _EXPECTED_INT_TYPE>);
    static_assert(std::is_same_v<decltype(bear_strategy.direct_y), double>);
    static_assert(std::is_same_v<decltype(bear_strategy.direct_positive), bool>);
    static_assert(std::is_same_v<decltype(bear_strategy.direct_plot_value), double>);
    if (!std::isnan(bear_strategy.k) || bull_strategy.k != 1.0
            || !std::isnan(bear_strategy.direct_y) || bear_strategy.direct_positive
            || bear_strategy.direct_text != "NaN"
            || !std::isnan(bear_strategy.direct_maximum)
            || !std::isnan(bear_strategy.direct_average)
            || !std::isnan(bear_strategy.direct_plot_value))
        return 2;
    if (bull_strategy.direct_y != 2.0 || !bull_strategy.direct_positive
            || bull_strategy.direct_text != "1"
            || bull_strategy.direct_maximum != 1.0 || bull_strategy.direct_average != 1.0
            || bull_strategy.direct_plot_value != 1.0)
        return 3;
    const auto integer_text = [](auto value) {
        if constexpr (std::is_floating_point_v<decltype(value)>) {
            if (std::isnan(value)) return std::string("NaN");
        }
        return std::to_string(static_cast<long long>(value));
    };
    std::printf("%s %.17g %d %s %.17g %.17g %s %d\n",
                integer_text(bear_strategy.selected).c_str(), bear_strategy.y,
                bear_strategy.positive, bear_strategy.formatted_value.c_str(),
                bear_strategy.maximum, bear_strategy.average,
                integer_text(bear_strategy.plot_value).c_str(), bear_strategy.missing_value);
    std::printf("%s %.17g %d %s %.17g %.17g %s %d\n",
                integer_text(bull_strategy.selected).c_str(), bull_strategy.y,
                bull_strategy.positive, bull_strategy.formatted_value.c_str(),
                bull_strategy.maximum, bull_strategy.average,
                integer_text(bull_strategy.plot_value).c_str(), bull_strategy.missing_value);
}
"""


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
@pytest.mark.parametrize("body,fragments,storage,expected", _FUNCTION_CONSUMER_ROWS)
def test_function_integer_consumers_on_bear_and_bull_bars(
    body: str, fragments: tuple[str, ...], storage: str, expected: str, opt: str,
) -> None:
    # Each row spells the values of both feeds, including their two-sample averages.
    assert run_emitted_tu(
        transpile(_source(body + _CONSUMERS)),
        _FUNCTION_CONSUMER_DRIVER.replace("_EXPECTED_INT_TYPE", storage),
        opt=opt, label="function-integer-consumers",
    ) == expected


@pytest.mark.parametrize("body,expected_assignment", _METHOD_CONSUMER_ROWS)
def test_method_integer_consumers_keep_their_signature_and_argument_expression(
    body: str, expected_assignment: str,
) -> None:
    cpp = transpile(_source(body + _CONSUMERS))
    _assert_nullable_target(cpp)
    # An int identity method keeps its parameter and return, including a defaulted call.
    # Its receiver is read first (the method refuses an unused first parameter).
    assert (
        "    int _udt_Holder_take(::pfudt::pf_safe_Holder self, int value) {\n"
        "        self;\n"
        "        return value;\n"
        "    }"
    ) in cpp
    assignment = next(
        line.strip() for line in cpp.splitlines()
        if line.strip().startswith("selected = ")
    )
    assert assignment == expected_assignment
    assert "int selected = 0;" in cpp
    assert "int plot_value = 0;" in cpp
    assert "double y = 0.0;" in cpp
    expected_sum = integer_to_double(integer_arithmetic("selected", "+", "1"))
    assert f"y = {expected_sum};" in cpp
    assert "plot_value = selected;" in cpp
    assert "direct_plot_value = k;" in cpp
    assert "pine_str_tostring_tv(selected, std::string(), syminfo_mintick_)" in cpp
    compile_cpp(cpp, label="method-integer-consumers")
