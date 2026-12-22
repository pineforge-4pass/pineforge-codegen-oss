"""Compile the emitted formatter and check numeric rounding and padding.

The test driver uses the exact C++ helper that codegen emits. Only the engine's
mintick and time helpers are stubbed; none of these cases calls those separate
paths, whose TradingView behavior is covered by test_e2e_tv_number_rendering.py
and test_str_format_patterns.py. The same driver source is also compiled on
Linux amd64 with GCC 13 in the C6 gate.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from pineforge_codegen.codegen.tv_number_format import TV_NUMBER_FORMAT_CPP
from pineforge_codegen.codegen.run_stops import RUN_STOP_SHIMS_CPP
from tests import _compile as compile_env


# Values such as 1.0049999999999999 are rounded to an IEEE double before
# formatting. Its shortest round-trip text is "1.005", so it ties upward.
# nextafter supplies doubles whose shortest text is genuinely below/above it.
CASES = (
    ("exact_0125", "_pf_tv_decimal(0.125, 0, 2, false)", "0.13"),
    ("exact_25", "_pf_tv_decimal(2.5, 0, 0, false)", "3"),
    ("short_1005", "_pf_tv_decimal(1.005, 0, 2, false)", "1.01"),
    ("short_1015", "_pf_tv_decimal(1.015, 0, 2, false)", "1.02"),
    ("short_0285", "_pf_tv_decimal(0.285, 0, 2, false)", "0.29"),
    ("literal_10049999999999999",
     "_pf_tv_decimal(1.0049999999999999, 0, 2, false)", "1.01"),
    ("below_1005", "_pf_tv_decimal(std::nextafter(1.005, 0.0), 0, 2, false)",
     "1"),
    ("above_1005", "_pf_tv_decimal(std::nextafter(1.005, 2.0), 0, 2, false)",
     "1.01"),
    ("below_0125", "_pf_tv_decimal(std::nextafter(0.125, 0.0), 0, 2, false)",
     "0.12"),
    ("above_0125", "_pf_tv_decimal(std::nextafter(0.125, 1.0), 0, 2, false)",
     "0.13"),
    ("large_1e15", "_pf_tv_decimal(1e15, 0, 0, true)",
     "1,000,000,000,000,000"),
    ("large_half_1e15", "_pf_tv_decimal(999999999999999.5, 0, 0, true)",
     "1,000,000,000,000,000"),
    ("large_below_1e15",
     "_pf_tv_decimal(std::nextafter(999999999999999.5, 0.0), 0, 0, true)",
     "999,999,999,999,999"),
    ("large_above_1e15",
     "_pf_tv_decimal(std::nextafter(999999999999999.5, "
     "std::numeric_limits<double>::infinity()), 0, 0, true)",
     "1,000,000,000,000,000"),
    ("large_1e17", "_pf_tv_decimal(1e17, 0, 0, true)",
     "100,000,000,000,000,000"),
    ("large_below_1e17", "_pf_tv_decimal(std::nextafter(1e17, 0.0), 0, 0, true)",
     "99,999,999,999,999,984"),
    ("large_above_1e17",
     "_pf_tv_decimal(std::nextafter(1e17, "
     "std::numeric_limits<double>::infinity()), 0, 0, true)",
     "100,000,000,000,000,016"),
    ("negative_tie", "_pf_tv_decimal(-0.125, 0, 2, false)", "-0.13"),
    ("negative_rounded_zero",
     "_pf_tv_decimal(-std::nextafter(0.005, 0.0), 0, 2, false)", "0"),
    ("negative_005", "_pf_tv_decimal(-0.005, 0, 2, false)", "-0.01"),
    ("negative_zero", "_pf_tv_decimal(-0.0, 0, 2, false)", "0"),
    ("min_fraction", '_pf_tv_pattern(1.2, "#.00")', "1.20"),
    # measured on TradingView with owned scripts (2026-11-02)
    ("required_18_two", '_pf_tv_pattern(2.5, "0.000000000000000000")',
     "2.500000000000000000"),
    # measured on TradingView with owned scripts (2026-11-02)
    ("required_18_three", '_pf_tv_pattern(3.5, "0.000000000000000000")',
     "3.500000000000000000"),
    # measured on TradingView with owned scripts (2026-11-02)
    ("required_18_four", '_pf_tv_pattern(4.5, "0.000000000000000000")',
     "4.500000000000000000"),
    # measured on TradingView with owned scripts (2026-12-02)
    ("optional_20_above_tie", '_pf_tv_pattern(0.12345678901234025, "#.####################")',
     "0.1234567890123403"),
    # measured on TradingView with owned scripts (2026-12-02)
    ("required_20_above_tie", '_pf_tv_pattern(0.12345678901234025, "0.00000000000000000000")',
     "0.12345678901234030000"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("optional_20_one_seventh", '_pf_tv_pattern(1.0 / 7.0, "#.####################")',
     "0.1428571428571428"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("required_20_one_seventh", '_pf_tv_pattern(1.0 / 7.0, "0.00000000000000000000")',
     "0.14285714285714280000"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("optional_20_below_tie_even", '_pf_tv_pattern(0.12345678901230045, "#.####################")',
     "0.1234567890123004"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("required_20_below_tie_even", '_pf_tv_pattern(0.12345678901230045, "0.00000000000000000000")',
     "0.12345678901230040000"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("optional_20_below_tie_odd", '_pf_tv_pattern(0.12345678901230055, "#.####################")',
     "0.1234567890123005"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("required_20_below_tie_odd", '_pf_tv_pattern(0.12345678901230055, "0.00000000000000000000")',
     "0.12345678901230050000"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("optional_20_short_decimal", '_pf_tv_pattern(0.3, "#.####################")',
     "0.3"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("required_20_short_decimal", '_pf_tv_pattern(0.3, "0.00000000000000000000")',
     "0.30000000000000000000"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("optional_20_inexact_sum", '_pf_tv_pattern(0.1 + 0.2, "#.####################")',
     "0.3"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("required_20_inexact_sum", '_pf_tv_pattern(0.1 + 0.2, "0.00000000000000000000")',
     "0.30000000000000000000"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("optional_20_full_integer", '_pf_tv_pattern(99999999999999984.0, "#.####################")',
     "99999999999999984"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("required_20_full_integer", '_pf_tv_pattern(99999999999999984.0, "0.00000000000000000000")',
     "99999999999999984.00000000000000000000"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("optional_20_tie_even_digit", '_pf_tv_pattern(16181.0 / 131072.0, "#.####################")',
     "0.1234512329101562"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("required_20_tie_even_digit", '_pf_tv_pattern(16181.0 / 131072.0, "0.00000000000000000000")',
     "0.12345123291015620000"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("optional_20_tie_odd_digit", '_pf_tv_pattern(16183.0 / 131072.0, "#.####################")',
     "0.1234664916992188"),
    # measured on TradingView with owned scripts (2026-12-05)
    ("required_20_tie_odd_digit", '_pf_tv_pattern(16183.0 / 131072.0, "0.00000000000000000000")',
     "0.12346649169921880000"),
    ("default_tostring", "pine_str_tostring_tv(0.1234567890123)",
     "0.123456789"),
    ("tostring_percent", 'pine_str_tostring_tv(1.005, "percent")', "1.01%"),
    ("pattern_percent_below",
     '_pf_tv_pattern(std::nextafter(0.01005, 0.0), "#.##%")', "1%"),
    ("pattern_percent_tie", '_pf_tv_pattern(0.01005, "#.##%")', "1.01%"),
    ("pattern_percent_above",
     '_pf_tv_pattern(std::nextafter(0.01005, 1.0), "#.##%")', "1.01%"),
    ("preset_percent_below",
     '_pf_tv_number_style(std::nextafter(0.125, 0.0), "percent")', "12%"),
    # The styles of str.format round a half to the even digit. Recorded on
    # TradingView for a pattern (format_half_even); here derived from it.
    ("preset_percent_tie", '_pf_tv_number_style(0.125, "percent")', "12%"),
    ("currency_below",
     '_pf_tv_number_style(std::nextafter(1.005, 0.0), "currency")', "$1.00"),
    # The double 1.005 is 1.00499999999999989..., so it is no half at all.
    ("currency_tie", '_pf_tv_number_style(1.005, "currency")', "$1.00"),
    ("currency_negative", '_pf_tv_number_style(-1234.567, "currency")',
     "-$1,234.57"),
    ("volume_below", 'pine_str_tostring_tv(std::nextafter(1005.0, 0.0), "volume")',
     "1K"),
    ("volume_tie", 'pine_str_tostring_tv(1005.0, "volume")', "1.01K"),
    ("volume_above", 'pine_str_tostring_tv(std::nextafter(1005.0, 2000.0), "volume")',
     "1.01K"),
    ("volume_small", 'pine_str_tostring_tv(12.34, "volume")', "12"),
    ("volume_trillion", 'pine_str_tostring_tv(1e12, "volume")', "1T"),
    ("format_grouped", 'pine_str_format_tv("{0}", {1234.56789})',
     "1,234.568"),
    # Recorded on TradingView: the half goes to the even digit, and the blank in
    # front of the pattern is printed.
    ("format_half_even", 'pine_str_format_tv("{0, number, #.#}", {1.25})', " 1.2"),
    # Derived from Java's DecimalFormat, whose rule that is.
    ("format_half_odd", 'pine_str_format_tv("{0,number,#.##}", {0.375})', "0.38"),
    ("format_half_integer", 'pine_str_format_tv("{0,number,integer}", {2.5})', "2"),
    ("format_below_half", 'pine_str_format_tv("{0,number,#.##}", {1.005})', "1"),
    ("format_negative_blank", 'pine_str_format_tv("{0, number, #.#}", {-1.25})', "- 1.2"),
    # Recorded on TradingView for str.format("{0}", 1e300 * 1e300).
    ("format_inf",
     'pine_str_format_tv("{0}", {std::numeric_limits<double>::infinity()})', "∞"),
    # Derived: an infinity keeps its sign and what a style puts around a number.
    ("format_negative_inf",
     'pine_str_format_tv("{0}", {-std::numeric_limits<double>::infinity()})', "-∞"),
    ("format_inf_percent",
     'pine_str_format_tv("{0,number,percent}", '
     "{std::numeric_limits<double>::infinity()})", "∞%"),
    ("format_nan",
     'pine_str_format_tv("{0}", {std::numeric_limits<double>::quiet_NaN()})', "NaN"),
    ("nan", "_pf_tv_decimal(std::numeric_limits<double>::quiet_NaN(), 0, 2, false)",
     "NaN"),
    # TradingView reading 2026-12-09 (#607): a division by zero prints NaN
    ("positive_inf",
     "_pf_tv_decimal(std::numeric_limits<double>::infinity(), 0, 2, false)",
     "NaN"),
    ("negative_inf",
     "_pf_tv_decimal(-std::numeric_limits<double>::infinity(), 0, 2, false)",
     "NaN"),
    ("tostring_positive_inf",
     "pine_str_tostring_tv(std::numeric_limits<double>::infinity())", "NaN"),
    ("tostring_negative_inf",
     'pine_str_tostring_tv(-std::numeric_limits<double>::infinity(), "percent")', "NaN"),
    ("nan_percent_pattern",
     '_pf_tv_pattern(std::numeric_limits<double>::quiet_NaN(), "#.##%")', "NaN"),
)


def render_driver_source() -> str:
    prelude = r"""
#include <algorithm>
#include <charconv>
#include <cmath>
#include <iomanip>
#include <iostream>
#include <limits>
#include <locale>
#include <sstream>
#include <stdexcept>
#include <string>
#include <system_error>
#include <type_traits>
#include <vector>

template <class T> bool is_na(T value) {
    if constexpr (std::is_floating_point_v<T>) return std::isnan(value);
    return value == std::numeric_limits<T>::min();
}
template <class T> T na() { return std::numeric_limits<T>::quiet_NaN(); }
std::string pine_str_tostring(double, const std::string&, double) {
    return "unused mintick stub";
}
std::string pine_str_format_time(long long, const std::string&, const std::string&) {
    return "unused time stub";
}
[[noreturn]] void pine_runtime_error(const std::string& english) {
    throw std::runtime_error(english);
}
"""
    lines = ["int main() {"]
    for name, expression, _ in CASES:
        lines.append(f'    std::cout << "{name}\\t" << ({expression}) << "\\n";')
    lines.append("}")
    # The standalone formatter now needs the same legacy stop shim as a TU.
    return prelude + RUN_STOP_SHIMS_CPP + TV_NUMBER_FORMAT_CPP + "\n" + "\n".join(lines) + "\n"


def test_shortest_decimal_half_up_edge_battery(tmp_path: Path) -> None:
    compile_env.skip_if_no_compile_env()
    source = tmp_path / "tv_number_format_rounding.cpp"
    binary = tmp_path / "tv_number_format_rounding"
    source.write_text(render_driver_source())
    build = subprocess.run(
        [compile_env._COMPILER, "-std=c++17", "-O2",
         *compile_env.STRATEGY_FP_FLAGS, str(source), "-o", str(binary)],
        capture_output=True, text=True,
    )
    assert build.returncode == 0, build.stderr[:4000]
    run = subprocess.run([str(binary)], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    actual = dict(line.split("\t", 1) for line in run.stdout.splitlines())
    expected = {name: value for name, _, value in CASES}
    assert actual == expected, [
        (name, expected[name], actual.get(name))
        for name in expected if actual.get(name) != expected[name]
    ]
