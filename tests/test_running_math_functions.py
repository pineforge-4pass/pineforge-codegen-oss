"""math.asin, math.acos, math.atan and math.log10 while the script runs.

TradingView ends them in another digit than a C library does now and then. The
generated C++ calls the engine's functions for these four, which end as there.
"""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen import CodeGen
from pineforge_codegen.cpp_allowlist import check_generated_cpp
from tests._compile import run_emitted_tu


HEADER = '//@version=6\nstrategy("running functions")\n'
INCLUDE = "#include <pineforge/source/pine_math.hpp>\n"
PLACES = "#." + "#" * 40

# Recorded on TradingView (2026-12-23) from made-up numbers, printed with room for
# forty places. The zero of the bar keeps each call out of the constants.
RECORDED = {
    "math.asin(0.32 + zero)": "0.32572948729463014",
    "math.asin(0.507 + zero)": "0.5317007169557098",
    "math.asin(0.987 + zero)": "1.409375976646468",
    "math.acos(-0.94 + zero)": "2.793426632316832",
    "math.acos(0.29 + zero)": "1.2765694890459143",
    "math.acos(0.795 + zero)": "0.6517887472931206",
    "math.atan(0.36 + zero)": "0.3455555805817121",
    "math.atan(0.87 + zero)": "0.7159911144163003",
    "math.atan(9.6 + zero)": "1.4670039863378537",
    "math.log10(3.23 + zero)": "0.5092025223311029",
    "math.log10(50.0 + zero)": "1.6989700043360187",
    "math.log10(1000.0 + zero)": "3",
}


def test_the_last_digit_is_the_one_on_tradingview():
    cpp = transpile(HEADER + "float zero = close - close\n" + "".join(
        f'row{n} = str.tostring({call}, "{PLACES}")\n' for n, call in enumerate(RECORDED)))
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 2;
    }
''' + "".join(f'    std::cout << strategy.row{n} << "\\n";\n' for n in range(len(RECORDED))) + "}\n"
    texts = run_emitted_tu(cpp, driver, opt="-O0", label="running functions").splitlines()
    assert dict(zip(RECORDED, texts)) == RECORDED


@pytest.mark.parametrize("name", ["asin", "acos", "atan", "log10"])
def test_a_request_calls_the_same_function_and_brings_the_header(name):
    cpp = transpile(HEADER + f'x = request.security(syminfo.tickerid, "60", math.{name}(close))\n')
    assert f"::pineforge::source::pine_{name}(" in cpp
    assert cpp.startswith(INCLUDE)
    assert check_generated_cpp(cpp) == []


def test_a_script_without_them_has_no_header():
    assert "pine_math.hpp" not in transpile(HEADER + "x = math.log(close) + math.sin(close)\n")


@pytest.mark.parametrize("fallback", [False, True], ids=["visitor", "fallback"])
def test_a_length_reads_them_like_a_function_of_the_c_library(monkeypatch, fallback):
    # The input has the name of a part of the function's own name in the C++.
    if fallback:
        monkeypatch.setattr(
            CodeGen, "_lower_reset_expr_via_visitor", lambda self, *arguments: None)

    def length(function):
        cpp = transpile(HEADER + 'source = input.int(1000, "Count")\n'
                        f"x = ta.sma(close, {function}(source))\n")
        return [line.strip() for line in cpp.splitlines()
                if "= pineforge::source::PineFixedSma(" in line and "get_input_int" in line]

    ours, theirs = length("math.log10"), length("math.log")
    assert ours and "::pineforge::source::pine_log10(" in ours[0]
    assert [line.replace("::pineforge::source::pine_log10(", "std::log(")
            for line in ours] == theirs
