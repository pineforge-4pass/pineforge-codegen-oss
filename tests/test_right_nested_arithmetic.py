"""A sum or a product in parentheses on the right side is worked out from the left.

TradingView works out ``x + (y - z)`` as ``(x + y) - z`` and ``x * (y * z)`` as
``(x * y) * z``. Every other pair keeps its parentheses. An operation of two
constants is worked out first and stays one value.

The rows use numbers for which the two groupings give different doubles. ``p``
is 1e16, where neighbouring doubles are 2 apart, so ``p + 1`` falls back to
``p``. With ``E`` = 2**-52, ``b``, ``d`` and ``g`` are 1 + E, and ``c`` and
``j`` are 1 + 2E. A wanted value follows from the grouping TradingView uses and
from rounding each step to the nearest double. The parts are variables whose
values neither the translator nor the C++ compiler can see.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import _generate, transpile
from pineforge_codegen.errors import CompileError
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests._compile import run_emitted_tu


E = 2.0 ** -52

HEAD = """//@version=6
strategy("Grouping from the left")
"""

NAMES = HEAD + """type Cell
    float held = 0.0
    int count = 0
const float CA = 0.3
const float CB = 0.7
const int CI = 1
DA = 0.3
DB = 0.7
one = close * 0 + 1
three = close * 0 + 3
five = close * 0 + 5
p = one * 1e16
p2 = one * 20000000000000004.0
b = one + 2.220446049250313e-16
d = one + 2.220446049250313e-16
g = one + 2.220446049250313e-16
c = one + 4.440892098500626e-16
j = one + 4.440892098500626e-16
n = int(three)
i = input.int(3)
inner = one + one
add(float x, float y) => x + y
float changed = 0.0
if close > 0
    changed := 1.0
float again = 0.0
again := 1.0
"""

# (name, expression, wanted value)
SUMS = [
    ("sum", "(p + (one + one)) - p", 0.0),
    # p + 3 rounds to p + 4, and so does p + 4 - 1.
    ("difference", "(p + (three - one)) - p", 4.0),
    ("chain", "(p + (one + (one + (one + one)))) - p", 0.0),
    ("two_sums", "((p + one) + (one + one)) - p", 0.0),
    ("large_part_last", "(one + (one + p)) - p", 2.0),
    ("double_parentheses", "(p + ((one + one))) - p", 0.0),
    ("float_call", "(p + float(one + one)) - p", 0.0),
    ("history", "(p + (one[1] + one)) - p", 0.0),
    ("function_result", "(p + (add(one, 0) + one)) - p", 0.0),
    ("one_constant_first", "(p + (1.0 + one)) - p", 0.0),
    ("one_constant_last", "(p + (one + 1)) - p", 0.0),
    ("name_that_changes", "(p + (changed + changed)) - p", 0.0),
    # nz() waits for the bar, also for a number of the script (recorded 2026-12-23).
    ("nz_of_a_constant", "(p + (nz(1.0) + 1.0)) - p", 0.0),
    ("inside_max", "math.max(p + (one + one), 0) - p", 0.0),
    ("inside_an_arm", "close > 0 ? (p + (one + one)) - p : 9.0", 0.0),
    ("inside_ta", "ta.sma(p + (one + one), 2) - p", 0.0),
    ("inside_request",
     "request.security(syminfo.tickerid, timeframe.period, p + (one + one)) - p", 0.0),
    # Near p2 doubles are 4 apart: p2 + 2 rounds to p2 + 4, and that plus 3 to p2 + 8.
    ("two_constants_then_a_variable", "(p2 + (1 + 1 + three)) - p2", 8.0),
]

KEPT_SUMS = [
    ("minus_a_sum", "(p - (one + one)) - p", -2.0),
    ("minus_a_difference", "(p - (three - one)) - p", -2.0),
    ("a_variable", "(p + inner) - p", 2.0),
    ("an_argument", "add(p, one + one) - p", 2.0),
    ("an_arm", "(p + (close > 0 ? one + one : one)) - p", 2.0),
    ("an_int_call", "(p + int(one + one)) - p", 2.0),
    ("two_constants", "(p + (1.0 + 1.0)) - p", 2.0),
    ("two_whole_constants", "(p + (1 + 1)) - p", 2.0),
    ("a_signed_constant", "(p + (-1 + 3)) - p", 2.0),
    ("two_constant_names", "(p + (CI + CI)) - p", 2.0),
    # A name that is set again is a constant where the script shows its value, but not where
    # a block of the bar sets it (name_that_changes). Recorded on TradingView (2026-12-23).
    ("a_name_set_again", "(p + (again + again)) - p", 2.0),
]

PRODUCTS = [
    ("product", "three * (b * d) - 3", 8 * E),
    ("chain_of_products", "three * (b * (g * d)) - 3", 12 * E),
    ("two_products", "(three * b) * (g * d) - 3", 12 * E),
    ("float_call_of_a_product", "three * float(b * d) - 3", 8 * E),
    ("quotient_stays_together", "three * (b / c * d) - 3", -2 * E),
    ("one_constant_in_a_product", "three * (5 * c) - 15", 32 * E),
    ("an_input_is_no_constant", "b * (i * 3) - 9", 16 * E),
    ("two_constants_then_a_factor", "three * (0.3 * 0.7 * five)", 3.15),
]

KEPT_PRODUCTS = [
    ("divided_by_a_product", "three / (b * d) - 3", -6 * E),
    ("times_a_quotient", "three * (b / j) - 3", -4 * E),
    ("times_a_divided_product", "three * (b * d / j) - 3", 0.0),
    ("an_int_call_of_a_product", "b * int(3 * n) - 9", 8 * E),
    ("two_whole_constant_factors", "b * (3 * 3) - 9", 8 * E),
    ("two_constant_factors", "three * (0.3 * 0.7)", 0.63),
    ("two_constant_factor_names", "three * (CA * CB)", 0.63),
    ("a_constant_name_and_a_number", "three * (CA * 0.7)", 0.63),
    ("names_that_never_change", "three * (DA * DB)", 0.63),
]

ROWS = SUMS + KEPT_SUMS + PRODUCTS + KEPT_PRODUCTS

# (name, statements that set it, wanted value)
UPDATES = [
    ("plus_equals", "float v1 = p\nv1 += one + one\nplus_equals = v1 - p\n", 0.0),
    ("minus_equals", "float v2 = p\nv2 -= one + one\nminus_equals = v2 - p\n", -2.0),
    ("reassigned", "float v3 = p\nv3 := v3 + (one + one)\nreassigned = v3 - p\n", 0.0),
    ("times_equals", "float v4 = b\nv4 *= d * i\ntimes_equals = v4 - 3\n", 6 * E),
    ("field", "cell = Cell.new(p)\ncell.held += one + one\nfield = cell.held - p\n", 0.0),
    ("field_product",
     "scaled = Cell.new(b)\nscaled.held *= d * i\nfield_product = scaled.held - 3\n", 6 * E),
    ("whole_field",
     "counted = Cell.new(p)\ncounted.count += n + i\nwhole_field = counted.count\n", 6.0),
    # The object comes from a call that shortens the array. It runs once.
    ("field_behind_a_call",
     "taken = Cell.new(p)\ncells = array.from(taken, Cell.new(one), Cell.new(one))\n"
     "cells.shift().held += one + one\nfield_behind_a_call = taken.held - p\n", 0.0),
    ("calls_of_the_target", "calls_of_the_target = cells.size()\n", 2.0),
    ("loop_in_a_function",
     "total(float start) =>\n    float s = start\n    for k = 0 to 2\n"
     "        s += one[k] + one\n    s\nloop_in_a_function = total(p) - p\n", 0.0),
]

DRIVER = r"""
#include <cstdio>

int main() {
    GeneratedStrategy strategy;
    Bar bars[5];
    for (int k = 0; k < 5; ++k) bars[k] = Bar{1.0, 1.0, 1.0, 1.0, 1.0, k * 60000LL};
    strategy.run(bars, 5, "1", "1");
    if (!strategy.last_error().empty()) {
        std::printf("%s\n", strategy.last_error().c_str());
        return 2;
    }
PRINTS
}
"""


@pytest.fixture(scope="module")
def values():
    """Every row's value on the last of five equal bars, from one run."""
    script = NAMES + "".join(f"{name}_row = {expression}\n" for name, expression, _ in ROWS)
    script += "".join(statements for _, statements, _ in UPDATES)
    names = [f"{name}_row" for name, _, _ in ROWS] + [name for name, _, _ in UPDATES]
    prints = "\n".join(
        f'    std::printf("{name} %.17g\\n", static_cast<double>(strategy.{name}));'
        for name in names
    )
    out = run_emitted_tu(
        transpile(script), DRIVER.replace("PRINTS", prints), opt="-O2",
        label="right-nested arithmetic",
    )
    return {name: float(value) for name, value in map(str.split, out.splitlines())}


@pytest.mark.parametrize("name,wanted", [
    pytest.param(f"{name}_row", wanted, id=name) for name, _, wanted in ROWS
] + [
    pytest.param(name, wanted, id=name) for name, _, wanted in UPDATES
])
def test_value(values, name, wanted):
    assert values[name] == wanted


PARTS = HEAD + "px = close * 2\npy = open * 3\npz = high * 5\n"


@pytest.mark.parametrize("expression,cpp", [
    ("px + (py + pz)", "((px + py) + pz)"),
    ("px + (py - pz)", "((px + py) - pz)"),
    ("px * (py * pz)", "((px * py) * pz)"),
    ("px - (py + pz)", "(px - (py + pz))"),
    ("px * (py - pz)", "(px * (py - pz))"),
    ("px + (1.5 + 2.5)", "(px + (1.5 + 2.5))"),
    ("px + (1.5 + 2.5 + pz)", "((px + (1.5 + 2.5)) + pz)"),
])
def test_cpp_of_an_expression(expression, cpp):
    assert f"result = {cpp};" in transpile(PARTS + f"result = {expression}\n")


@pytest.mark.parametrize("update,cpp", [
    ("result += py + pz", "result = ((result + py) + pz);"),
    ("result += py - pz", "result = ((result + py) - pz);"),
    ("result *= py * pz", "result = ((result * py) * pz);"),
    ("result -= py + pz", "result -= (py + pz);"),
    ("result *= py + pz", "result *= (py + pz);"),
])
def test_cpp_of_an_update(update, cpp):
    assert cpp in transpile(PARTS + f"float result = px\n{update}\n")


def test_cpp_of_an_update_in_an_arm_beside_a_request():
    """The value of the ``if`` is used, and the request reads what an arm updates."""
    cpp = transpile(PARTS + """float held = px
chosen = if close > open
    held += py + pz
    1
else
    0
asked = request.security(syminfo.tickerid, timeframe.period, held)
plot(chosen + asked)
""")
    assert "held = ((held + py) + pz);" in cpp


@pytest.mark.parametrize("expression", [
    # A whole number is the same either way, and so is a text.
    "whole + (whole - 1)",
    "whole * (whole * whole)",
    '"a" + ("b" + str.tostring(px))',
    # These have no TradingView reading.
    "px * (py % pz)",
    "px % (py * pz)",
    "px + (1 / 2 + 1)",
])
def test_stays_as_written(expression):
    script = PARTS + f"whole = bar_index % 7\nresult = {expression}\n"
    _, analysed, *_ = _generate(script, True, "<input>")
    written = Parser(Lexer(script).tokenize()).parse()
    assert analysed.ast.body[-1] == written.body[-1]


def test_refusal_quotes_the_script_as_written():
    with pytest.raises(CompileError) as caught:
        transpile(PARTS + "result = math.sqrt(px + (py + pz)) + (close > open)\n")
    assert "math.sqrt(px + (py + pz))" in caught.value.diagnostics[0].message


@pytest.mark.parametrize("statements,message", [
    pytest.param("result = px + ((close > open) + py)",
                 "Operator '+' cannot combine bool and float.", id="sum"),
    pytest.param("float result = px\nresult += (close > open) + py",
                 "Operator '+' cannot combine bool and float.", id="update"),
    # These strategy values have no known qualifier, so the generator still
    # quotes the operation. The parentheses keep the subtraction on the right.
    pytest.param("result = ta.ema(close, int(strategy.equity + "
                 "(strategy.netprofit - strategy.openprofit)))",
                 "length 'int(strategy.equity + (strategy.netprofit - strategy.openprofit))' "
                 "for ta::EMA", id="length"),
    pytest.param('result = ta.linreg(close, 5, timeframe.change("D") ? '
                 "int(strategy.equity + (strategy.netprofit - strategy.openprofit)) : 1)",
                 "int(strategy.equity + (strategy.netprofit - strategy.openprofit))", id="offset"),
])
def test_refusal_names_the_operation_the_script_wrote(statements, message):
    with pytest.raises(CompileError) as caught:
        transpile(PARTS + statements + "\n")
    assert message in caught.value.diagnostics[0].message
