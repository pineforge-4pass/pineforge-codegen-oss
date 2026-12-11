"""Float observations on synthetic bars and in constant strategy settings."""

import pytest

from pineforge_codegen import transpile, transpile_full
from tests._compile import run_emitted_tu


_PINE = """//@version=6
strategy("Float observations")
type Sample
    float value
float zeroValue = close - open
float posValue = close / zeroValue
float negValue = -close / zeroValue
float undefinedValue = zeroValue / zeroValue
float missingValue = na
float previousSample = posValue
sample = Sample.new(negValue)
"""

# Each na() row uses #607 and engine #1500: non-finite floats are missing.
_OBSERVATIONS = {
    "na(posValue)": True,
    "na(negValue)": True,
    "na(previousSample[1])": True,
    "na(sample.value)": True,
    "na(undefinedValue)": True,
    "na(na)": True,
    "na(missingValue)": True,
    "na(close)": False,
}

# Each == / != row uses #607 and engine #1500: neither holds for a non-finite
# operand. The finite rows retain the existing band. For every ordered row:
# engine #1500: an infinity keeps its sign; a NaN makes every comparison false
_PAIRS = (
    ("posValue", "posValue", "<= >="),
    ("negValue", "negValue", "<= >="),
    ("posValue", "negValue", "> >="),
    ("negValue", "posValue", "< <="),
    ("posValue", "close", "> >="),
    ("close", "posValue", "< <="),
    ("negValue", "close", "< <="),
    ("close", "negValue", "> >="),
    ("posValue", "3", "> >="),
    ("3", "negValue", "> >="),
    ("undefinedValue", "close", ""),
    ("close", "undefinedValue", ""),
    ("undefinedValue", "posValue", ""),
    ("posValue", "undefinedValue", ""),
    ("undefinedValue", "negValue", ""),
    ("negValue", "undefinedValue", ""),
    ("missingValue", "close", ""),
    ("close", "missingValue", ""),
    ("close", "(close + 0.00000000004)", "== <= >="),
    ("close", "(close + 0.0000000004)", "!= < <="),
)
for _left, _right, _true_ops in _PAIRS:
    # engine #1500: an infinity keeps its sign; a NaN makes every comparison false
    for _op in ("==", "!=",  # #607 and engine #1500
                "<", "<=", ">", ">="):
        _OBSERVATIONS[f"{_left} {_op} {_right}"] = _op in _true_ops.split()


@pytest.fixture(scope="module")
def bar_readings():
    pine = _PINE + "".join(
        f"bool reading{i} = {expr}\n" for i, expr in enumerate(_OBSERVATIONS)
    )
    readings = "".join(f" << strategy.reading{i}" for i in range(len(_OBSERVATIONS)))
    driver = r"""
#include <cmath>
#include <iostream>

int main() {
    Bar bars[] = {{7, 7, 7, 7, 1, 60000}, {11, 11, 11, 11, 1, 120000}};
    for (int count = 1; count <= 2; ++count) {
        GeneratedStrategy strategy;
        if (!strategy.set_syminfo_string("tickerid", "AAA:XXX")) return 1;
        strategy.run(bars, count);
        if (!strategy.last_error().empty()) {
            std::cerr << strategy.last_error();
            return 2;
        }
        if (!(std::isinf(strategy.posValue) && strategy.posValue > 0
              && std::isinf(strategy.negValue) && strategy.negValue < 0
              && std::isnan(strategy.undefinedValue))) {
            std::cerr << "NOT COMPARED: expected +inf, -inf, NaN; got "
                      << strategy.posValue << ", " << strategy.negValue
                      << ", " << strategy.undefinedValue;
            return 3;
        }
        std::cout""" + readings + r""" << '\n';
    }
}
"""
    rows = run_emitted_tu(transpile(pine), driver, opt="-O0", label="float observations").splitlines()
    assert [len(row) for row in rows] == [len(_OBSERVATIONS)] * 2, (
        f"NOT COMPARED: expected two bars of {len(_OBSERVATIONS)} readings, "
        f"got widths {[len(row) for row in rows]}"
    )
    return dict(zip(_OBSERVATIONS, zip(*rows), strict=True))


@pytest.mark.parametrize("expression,expected", _OBSERVATIONS.items())
def test_bar_float_observation(bar_readings, expression, expected):
    assert bar_readings[expression] == (str(int(expected)),) * 2


def test_named_float_observation_uses_the_same_operand():
    # A named argument binds like a positional one.
    def assignment(call):
        cpp = transpile(_PINE + f"bool observed = {call}\n")
        line, = [line.strip() for line in cpp.splitlines() if line.lstrip().startswith("observed = ")]
        return line

    assert assignment("na(x=posValue)") == assignment("na(posValue)")


@pytest.mark.parametrize("expression,expected", [
    # == / !=: #607 and engine #1500. The finite values control the existing band.
    ("(7.0 / 0.0) == (7.0 / 0.0)", False),
    ("(-7.0 / 0.0) != (7.0 / 0.0)", False),
    ("(7.0 / 0.0) != 3", False),
    ("3 != (-7.0 / 0.0)", False),
    ("(0.0 / 0.0) != 3", False),
    # engine #1500: an infinity keeps its sign; a NaN makes every comparison false
    ("(-7.0 / 0.0) < 3", True),
    ("(7.0 / 0.0) >= (7.0 / 0.0)", True),
    ("0.00000000004 == 0.0", True),
    ("0.0000000004 != 0.0", True),
])
def test_folded_float_observation(expression, expected):
    source = f'//@version=6\nstrategy("Folded float", overlay={expression})\n'
    assert transpile_full(source)["strategyParams"]["overlay"] is expected
