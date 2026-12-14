"""TradingView compares the binary64 gap, including the boundary."""

import re

import pytest

from pineforge_codegen import Lexer, Parser, transpile, transpile_full
from pineforge_codegen.codegen.constant_fold import fold_constant_expression
from tests._compile import run_emitted_tu
from tests._legacy_cpp import legacy_cpp


def test_emitted_float_comparison_helpers():
    cpp = transpile("""//@version=6
strategy("Float comparisons")
float value = close <= open ? 1.0 : 0.0
plot(value)
""")
    driver = r"""
#include <iostream>
#include <limits>
int main() {
    const double missing = std::numeric_limits<double>::quiet_NaN();
    const auto compare = [](double x, double y) {
        std::cout << ::_pf_float_eq(x, y) << ' ' << ::_pf_float_ne(x, y) << ' '
                  << ::_pf_float_lt(x, y) << ' ' << ::_pf_float_le(x, y) << ' '
                  << ::_pf_float_gt(x, y) << ' ' << ::_pf_float_ge(x, y) << '\n';
    };
    compare(0.0, 9.999e-11);
    compare(9.999e-11, 0.0);
    compare(0.0, 1e-10);
    compare(1e-10, 0.0);
    compare(1.0, 1.0 + 1e-10);
    compare(1.0 + 1e-10, 1.0);
    compare(1.0, 1.0);
    compare(missing, 1.0);
    compare(1.0, missing);
    compare(missing, missing);
}
"""
    output = run_emitted_tu(cpp, driver, opt="-O0", label="float comparison helpers")
    equal = (1, 0, 0, 1, 0, 1)
    less = (0, 1, 1, 1, 0, 0)
    greater = (0, 1, 0, 0, 1, 1)
    missing = (0, 0, 0, 0, 0, 0)
    expected = [equal, equal, equal, equal, less, greater, equal, missing, missing, missing]
    rows = [line.split() for line in output.splitlines()]
    widths = [len(row) for row in rows]
    assert widths == [6] * len(expected), (
        f"NOT COMPARED: expected {len(expected)} rows of six helpers, got widths {widths}"
    )
    assert [tuple(map(int, row)) for row in rows] == expected


@pytest.mark.parametrize("left, right, forward, reverse", [
    ("1.0", "(1.0 + 1e-10)", (False, True, True), (False, False, False)),
    ("1e6", "(1e6 + 9.999e-11)", (False, True, True), (False, False, False)),
    ("0.0", "1e-10", (True, False, True), (True, False, True)),
    ("0.0", "9.999e-11", (True, False, True), (True, False, True)),
    ("0.0", "1.0001e-10", (False, True, True), (False, False, False)),
])
def test_fold_uses_the_computed_gap(left, right, forward, reverse):
    for lhs, rhs, expected in ((left, right, forward), (right, left, reverse)):
        for op, want in zip(("==", "<", "<="), expected, strict=True):
            source = f"{lhs} {op} {rhs}\n"
            expr = Parser(Lexer(source).tokenize())._parse_expression()
            value, proven = fold_constant_expression(expr, {}, {})
            assert proven and value is want, (source, value, proven, want)


@pytest.mark.parametrize("condition, symbol", [
    ("0.0 == 1e-10", "TVC:DXY"),
    ("0 != 1e-10", "TVC:VIX"),
])
def test_request_default_folds_the_float_condition(condition, symbol):
    full = transpile_full(f"""//@version=6
strategy("Feed selection")
sym = {condition} ? "TVC:DXY" : "TVC:VIX"
c = request.security(sym, "D", close)
if c > 0
    strategy.entry("L", strategy.long)
""")
    request, = full["requests"]
    assert request["symbol"]["value"] == symbol


@pytest.mark.parametrize("setup, end", [("", "0.0"), ("limit = input.float(0.0)", "limit")])
def test_series_and_both_loop_directions_share_the_inclusive_comparator(setup, end):
    cpp = transpile(f"""//@version=6
strategy("Counter boundary")
{setup}
float acc = close <= open ? 1.0 : 0.0
for walkIndex = -1e-10 to {end} by 2e-10
    acc += walkIndex
plot(acc)
""")
    header = next(line for line in cpp.splitlines() if "for (double walkIndex =" in line)
    condition = header.split(";")[1]
    assert re.search(
        r"_for_down_(\d+) \? ::_pf_float_ge\(walkIndex, _for_end_\1\)"
        r" : ::_pf_float_le\(walkIndex, _for_end_\1\)", condition,
    ), condition
    assert "::_pf_float_le(_pfc_l, _pfc_r)" in cpp
    assert cpp.count("std::fabs(x - y) <= 1e-10") == 1
    assert header in legacy_cpp(cpp)
