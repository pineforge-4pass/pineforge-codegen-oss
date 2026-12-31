"""An out-of-range integer must reach the array bounds check."""

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.helpers import na_preserving_int_cast, pine_index_int_cast
from tests._checked_ta_cpp import with_every_index_checked
from tests._compile import run_emitted_tu
from tests.test_infinite_number_rows import INDEX_ERROR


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
    cpp = with_every_index_checked(transpile(_source(operation, value)))
    store, = (line for line in cpp.splitlines()
              if "storedIndex = " in line and "rawValue" in line)
    read, = (line for line in cpp.splitlines() if "__pf_raw_index_value" in line)
    assert store.count("rawValue") == 1
    assert read.count("storedIndex") == 1
    # Round loses infinity at the store. A number that can be infinite or missing
    # stays the double it is, and the read checks it. The last two values never
    # are: theirs is an ordinary whole number
    # (docs/reference/known-codegen-quirks.md, 9).
    rounded = operation == "math.round"
    kept = "1e300" not in value
    assert ("std::isinf(_pf_round_v) ? na<double>()" in store) == rounded
    assert ("(int64_t)" in store) != kept
    assert "static_cast<int" not in store
    conversion = store + read
    assert ("std::isinf(_pf_v)" in read) == kept
    range_check = "_pf_v < -9223372036854775808.0 ? -std::numeric_limits<int64_t>::max()"
    if rounded or kept:
        assert conversion.index("std::isinf(_pf_") < conversion.index(range_check)
    assert (
        conversion.index("!std::isfinite(_pf_v)")
        < conversion.index(range_check)
        < conversion.index("_pf_v >= 9223372036854775808.0 ? std::numeric_limits<int64_t>::max()")
        < conversion.index("(int64_t)_pf_v")
    )
    assert (
        read.index("std::isnan(__pf_raw_index_value)")
        < read.index("std::isinf(__pf_raw_index_value)")
        < read.index("__pf_raw_index_wide<(long double)std::numeric_limits<int64_t>::min()")
        < read.index("__pf_raw_index_wide>=-(long double)std::numeric_limits<int64_t>::min()")
        < read.index("(int64_t)__pf_raw_index_value")
    )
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
    # TradingView's words, the private fixture krunerr_tv/array_negative_index_verdicts.json.
    # expectation corrected: -9223372036854775807 and 9223372036854775807 -> a number with
    # that sign, because no recording has the words for an index so far out.
    words = r"0 In 'array\.get\(\)' function\. Index (-?)\d+ is out of bounds, array size is 2\."
    rows = run_emitted_tu(cpp, driver, opt="-O2", label=operation).splitlines()
    infinity = missing if operation == "math.round" else "0 " + INDEX_ERROR
    low, *between, high = rows
    assert between == [infinity, missing, infinity]
    stops = [re.fullmatch(words, row) for row in (low, high)]
    assert [stop and stop[1] for stop in stops] == ["-", ""], rows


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
    # expectation corrected: an infinity is missing, no largest number. Version 1.16.0 took it
    # as na wherever a whole number of C++ is needed (docs/reference/known-codegen-quirks.md, 9).
    expected = [missing, -high, -3, missing, 3, high, missing, -high, missing, high]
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
