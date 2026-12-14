"""The function overload reads its supplied symbol; the variable reads the chart."""

import re
import subprocess

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.pine_spelling import pine_string_literal
from tests._compile import _COMPILER, compile_cpp
from tests._cpp_tokens import string_values

PRELUDE = '//@version=6\nstrategy("prefix probe")\n'
SYMBOLS = [
    ("NASDAQ:AAPL", "NASDAQ", "AAPL"),
    ("BINANCE:BTCUSDT", "BINANCE", "BTCUSDT"),
    ("", "", ""),
    ("AAPL", "", "AAPL"),
    (":AAPL", "", "AAPL"),
    ("NASDAQ:", "", ""),
    ("FIRST:SECOND:THIRD", "FIRST", "SECOND:THIRD"),
    ("交易所:股票", "交易所", "股票"),
]


@pytest.mark.parametrize("function", ["prefix", "ticker"])
@pytest.mark.parametrize("symbol, expected_prefix, expected_ticker", SYMBOLS)
@pytest.mark.parametrize("keyword", [False, True], ids=["positional", "keyword"])
def test_symbol_function_emits_its_symbol_argument(function, symbol, expected_prefix, expected_ticker, keyword):
    argument = pine_string_literal(symbol)
    if keyword:
        argument = "symbol=" + argument
    cpp = transpile(PRELUDE + f"prefixValue = syminfo.{function}({argument})\nplot(str.length(prefixValue))\n")
    (expression,) = re.findall(r"^\s+prefixValue = ([^\n]+);", cpp, re.MULTILINE)
    assert cpp.isascii()
    assert expression.startswith("([](const auto& _pf_symbol)")
    assert re.search(r'\)\(std::string\("(?:\\.|[^"\\])*"\)\)$', expression)
    assert string_values(expression) == [symbol]


@pytest.mark.parametrize("function", ["prefix", "ticker"])
@pytest.mark.parametrize("argument, emitted", [
    ("syminfo.tickerid", "syminfo_.tickerid"),
    ('input.symbol("NASDAQ:AAPL", "Symbol")', 'get_input_string("Symbol"'),
    ('close > open ? "NASDAQ:AAPL" : "BINANCE:BTCUSDT"', "current_bar_.close"),
])
def test_symbol_function_keeps_runtime_symbol_expressions(function, argument, emitted):
    cpp = transpile(PRELUDE + f"prefixValue = syminfo.{function}({argument})\nplot(str.length(prefixValue))\n")
    (expression,) = re.findall(r"^\s+prefixValue = ([^\n]+);", cpp, re.MULTILINE)
    assert emitted in expression
    assert expression not in {"_pf_derive_prefix(syminfo_.tickerid)", "syminfo_.ticker"}
    if argument.startswith("input.symbol"):
        assert expression.count('get_input_string("Symbol"') == 1


def test_chart_and_supplied_ids_share_the_prefix_extractor():
    cpp = transpile(PRELUDE + 'chartPart = syminfo.prefix\nbarePart = syminfo.prefix("AAPL")\n')
    assert "chartPart = _pf_derive_prefix(syminfo_.tickerid);" in cpp
    (bare,) = re.findall(r"^\s+barePart = (.+);$", cpp, re.MULTILINE)
    assert "_pf_derive_prefix(_pf_symbol)" in bare


def test_country_uses_the_extracted_prefix_as_its_lookup_key():
    cpp = transpile(PRELUDE + "country = syminfo.country\n")
    (lookup,) = re.findall(r"static inline std::string _pf_derive_country\(.*?\n\}", cpp, re.DOTALL)
    assert "prefix = _pf_derive_prefix(tickerid);" in lookup
    assert "_tbl.find(prefix)" in lookup


@pytest.mark.parametrize("function", ["prefix", "ticker"])
def test_omitted_symbol_uses_the_missing_string_argument(function):
    omitted = transpile(PRELUDE + f"prefixValue = syminfo.{function}()\n")
    missing = transpile(PRELUDE + f"prefixValue = syminfo.{function}(na)\n")
    assert omitted == missing


@pytest.mark.parametrize("function", ["prefix", "ticker"])
@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_symbol_literal_expressions_return_the_expected_parts(function, opt, tmp_path):
    if _COMPILER is None:
        pytest.skip("C++ compiler unavailable")
    body = "".join(f"prefixValue{index} = syminfo.{function}({pine_string_literal(symbol)})\n"
                   for index, (symbol, _prefix, _ticker) in enumerate(SYMBOLS))
    body += f"prefixValue{len(SYMBOLS)} = syminfo.{function}(syminfo.tickerid)\n"
    body += f"chartValue = syminfo.{function}\n"
    cpp = transpile(PRELUDE + body)
    (chart,) = re.findall(r"^\s+chartValue = ([^\n]+);", cpp, re.MULTILINE)
    expressions = re.findall(r"^\s+prefixValue\d+ = ([^\n]+);", cpp, re.MULTILINE)
    assert len(expressions) == len(SYMBOLS) + 1
    helper = re.search(r"static inline std::string _pf_derive_prefix\(.*?\n\}", cpp, re.DOTALL)
    assert helper is not None
    helper_text = helper.group() if function == "prefix" else ""
    driver = ('#include <iostream>\n#include <string>\n#include <type_traits>\n' + helper_text
              + '\nstruct { std::string tickerid; std::string ticker; } syminfo_{"CHART:SYMBOL", "SYMBOL"};\nint main() {\n') + "".join(
        f"std::cout << {expression} << '\\n';\n" for expression in expressions
    ) + f"return {chart} == {expressions[-1]} ? 0 : 1;\n}}\n"
    source = tmp_path / "prefix.cpp"
    executable = tmp_path / "prefix"
    source.write_text(driver, encoding="utf-8")
    build = subprocess.run([_COMPILER, "-std=c++17", "-Wall", "-Werror", opt,
                            str(source), "-o", str(executable)],
                           capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(executable)], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    expected = ([prefix for _symbol, prefix, _ticker in SYMBOLS] + ["CHART"]
                if function == "prefix" else
                [ticker for _symbol, _prefix, ticker in SYMBOLS] + ["SYMBOL"])
    assert run.stdout.splitlines() == expected


# In prefix:symbol, strip digits plus '!' only after a nonempty stem; keep every other form unchanged.
def test_main_tickerid_requires_a_numbered_suffix(tmp_path):
    if _COMPILER is None:
        pytest.skip("C++ compiler unavailable")
    cpp = transpile(PRELUDE + "mainId = syminfo.main_tickerid\n")
    helper = re.search(r"static inline std::string _pf_derive_main_tickerid\(.*?\n\}", cpp, re.DOTALL)
    assert helper is not None
    source = tmp_path / "main_id.cpp"
    executable = tmp_path / "main_id"
    source.write_text(
        "#include <cctype>\n#include <iostream>\n#include <string>\n" + helper.group()
        + r'''
int main() {
    for (auto id : {"XEX:4321", "ABC9", "XEX:ABC12!", "ABC!", "XEX:12!"})
        std::cout << _pf_derive_main_tickerid(id) << '\n';
}
''', encoding="utf-8")
    subprocess.run([_COMPILER, "-std=c++17", str(source), "-o", str(executable)], check=True)
    run = subprocess.run([str(executable)], capture_output=True, text=True, check=True)
    assert run.stdout.splitlines() == ["XEX:4321", "ABC9", "XEX:ABC", "ABC!", "XEX:12!"]


@pytest.mark.parametrize("function", ["prefix", "ticker"])
@pytest.mark.parametrize("declaration, argument", [
    ("", "na"),
    ("string symbol = na\n", "symbol"),
    ("var string symbol = na\nsymbol := syminfo.tickerid\n", "symbol"),
    ("", 'close > open ? "NASDAQ:AAPL" : na'),
])
def test_symbol_missing_value_arguments_still_compile(function, declaration, argument):
    cpp = transpile(PRELUDE + declaration + f"prefixValue = syminfo.{function}({argument})\n")
    compile_cpp(cpp, label=f"syminfo_{function}_missing", standard="c++20")
