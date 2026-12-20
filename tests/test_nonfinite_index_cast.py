"""An out-of-range integer must reach the array bounds check."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.helpers import na_preserving_int_cast, pine_index_int_cast
from tests._compile import run_emitted_tu


def _source(operation, value):
    return f'''//@version=6
strategy("Stored index")
float rawValue = {value}
int storedIndex = {operation}(rawValue)
values = array.from(10.0, 20.0)
resultValue = array.get(values, storedIndex)
continued = bar_index + 1
'''


@pytest.mark.parametrize("operation", ["int", "math.floor", "math.ceil", "math.round"])
@pytest.mark.parametrize("value", [
    "close / (close - close)", "-close / (close - close)", "close * float(na)",
    "close * 1e300", "-close * 1e300",
])
def test_stored_index_checks_range_before_cast(operation, value):
    cpp = transpile(_source(operation, value))
    store = next(line for line in cpp.splitlines() if "storedIndex = [&]" in line)
    assert store.count("rawValue") == 1
    assert ("std::isinf(_pf_round_v)" in store) == (operation == "math.round")
    assert "-std::numeric_limits<int64_t>::max()" in store
    assert "9223372036854775808.0 ? std::numeric_limits<int64_t>::max()" in store
    assert store.index("std::isnan(_pf_v)") < store.index("(int64_t)_pf_v")
    read = next(line for line in cpp.splitlines() if "__pf_raw_index_value" in line)
    assert "storedIndex" in read
    assert "return na<__pf_array_value_type>();" in read
    assert '_PF_ARRAY_STOP("index_out_of_bounds", "get",' in read


@pytest.mark.parametrize("operation", ["int", "math.floor", "math.ceil", "math.round"])
def test_stored_index_stops_or_returns_missing(operation):
    # Five fresh runs: -1e300, -infinity, missing, +infinity, +1e300.
    cpp = transpile(_source(
        operation, "(close - 3.0) / (math.abs(close - 3.0) > 1 ? 2e-300 : 0.0)",
    ))
    driver = r"""
#include <iostream>
int main() {
    for (double price : {1., 2., 3., 4., 5.}) {
        GeneratedStrategy strategy;
        Bar bar{price, price, price, price, 1.0, 0};
        strategy.run(&bar, 1);
        std::cout << strategy.continued << " ";
        if (strategy.last_error().empty())
            std::cout << (is_na(strategy.resultValue) ? "missing" : "present");
        else
            std::cout << strategy.last_error();
        std::cout << "\n";
    }
}
"""
    missing = "1 missing"
    low = "0 Index -9223372036854775807 is out of bounds. Array size is 2"
    high = "0 Index 9223372036854775807 is out of bounds. Array size is 2"
    rows = run_emitted_tu(cpp, driver, opt="-O2", label=operation).splitlines()
    assert rows == [low, missing if operation == "math.round" else low, missing,
                    missing if operation == "math.round" else high, high]


def test_narrow_index_and_store_preserve_sign_and_missingness():
    driver = f"""
#include <iostream>
int main() {{
    for (double v : {{-HUGE_VAL, -1e300, -3.75, na<double>(), 3.75, 1e300, HUGE_VAL}}) {{
        std::cout << {pine_index_int_cast("v")} << " "
                  << {na_preserving_int_cast("v")} << "\\n";
    }}
    for (int64_t v : {{-INT64_MAX, na<int64_t>(), INT64_MAX}}) {{
        std::cout << {pine_index_int_cast("v")} << " "
                  << {na_preserving_int_cast("v")} << "\\n";
    }}
}}
"""
    cpp = transpile('//@version=6\nstrategy("Narrowing")\nplot(close)\n')
    rows = run_emitted_tu(cpp, driver, opt="-O2", label="narrow index").splitlines()
    high = 2147483647
    missing = -2147483648
    expected = [-high, -high, -3, missing, 3, high, high, -high, missing, high]
    assert rows == [f"{n} {n}" for n in expected]


def test_length_overflow_is_invalid_before_the_window_is_built():
    cpp = transpile('''//@version=6
strategy("Window")
divisor = input.float(0.0, "Divisor")
average = ta.ema(close, math.floor(1.0 / divisor))
''')
    reset = next(line for line in cpp.splitlines()
                 if "std::floor(" in line and 'get_input_double("Divisor"' in line)
    assert "if (_pf_v < -2147483648.0 || _pf_v >= 2147483648.0) return na<int>();" in reset


def test_stored_overflow_keeps_history_missing_but_a_raw_offset_is_checked():
    cpp = transpile('''//@version=6
strategy("History")
rawValue = close / (close - close)
int storedIndex = math.floor(rawValue)
priorValue = close[storedIndex]
directValue = close[rawValue]
''')
    prior = next(line for line in cpp.splitlines() if "priorValue = " in line and "storedIndex" in line)
    direct = next(line for line in cpp.splitlines() if "directValue = " in line and "rawValue" in line)
    assert prior.index("return na<int64_t>();") < prior.index("History reference at line")
    assert "return na<int64_t>();" not in direct
    assert "History reference at line" in direct
