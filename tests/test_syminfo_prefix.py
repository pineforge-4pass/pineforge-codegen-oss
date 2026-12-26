"""The function overload reads its supplied symbol; the variable reads the chart."""

import json
import re
import subprocess

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.pine_spelling import pine_string_literal
from tests._compile import _COMPILER, _ENGINE_INC, compile_cpp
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
    assert expression.startswith(f"_pf_derive_{function}(")
    assert re.search(r'\(std::string\("(?:\\.|[^"\\])*"\)\)$', expression)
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
    if argument != "syminfo.tickerid":
        assert expression not in {f"_pf_derive_{function}(syminfo_.tickerid)", "syminfo_.ticker"}
        if argument.startswith("input.symbol"):
            assert expression.count('get_input_string("Symbol"') == 1


def test_prefix_variable_and_chart_symbol_function_are_identical():
    variable = transpile(PRELUDE + "prefixValue = syminfo.prefix\n")
    chart = transpile(PRELUDE + "prefixValue = syminfo.prefix(syminfo.tickerid)\n")
    assert variable == chart


def _printed(cpp, expressions, chart, tmp_path, opt="-O0"):
    """What ``expressions`` of ``cpp`` give on a chart with the ID ``chart``:
    the program's helpers and the engine's reader, without the rest of both."""
    if _COMPILER is None or _ENGINE_INC is None:
        pytest.skip("a C++ compiler and the engine's headers are needed")
    helpers = [re.search(rf"static inline std::string {name}\(.*?\n\}}", cpp, re.DOTALL).group()
               for name in sorted(set(re.findall(r"_pf_derive_\w+", " ".join(expressions))))]
    source = tmp_path / "parts.cpp"
    executable = tmp_path / "parts"
    source.write_text(
        "#include <iostream>\n#include <pineforge/source/pine_ticker_id.hpp>\n" + "\n".join(helpers)
        + f"\nstruct {{ std::string tickerid; }} syminfo_{{{json.dumps(chart)}}};\nint main() {{\n"
        + "".join(f"std::cout << {expression} << '\\n';\n" for expression in expressions) + "}\n",
        encoding="utf-8")
    build = subprocess.run([_COMPILER, "-std=c++17", "-Wall", "-Werror", opt, "-I", str(_ENGINE_INC),
                            str(source), "-o", str(executable)], capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(executable)], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    return run.stdout.splitlines()


@pytest.mark.parametrize("function", ["prefix", "ticker"])
@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_symbol_literal_expressions_return_the_expected_parts(function, opt, tmp_path):
    body = "".join(f"prefixValue{index} = syminfo.{function}({pine_string_literal(symbol)})\n"
                   for index, (symbol, _prefix, _ticker) in enumerate(SYMBOLS))
    body += f"prefixValue{len(SYMBOLS)} = syminfo.{function}(syminfo.tickerid)\n"
    cpp = transpile(PRELUDE + body)
    expressions = re.findall(r"^\s+prefixValue\d+ = ([^\n]+);", cpp, re.MULTILINE)
    assert len(expressions) == len(SYMBOLS) + 1
    expected = ([prefix for _symbol, prefix, _ticker in SYMBOLS] + ["CHART"]
                if function == "prefix" else
                [ticker for _symbol, _prefix, ticker in SYMBOLS] + ["SYMBOL"])
    assert _printed(cpp, expressions, "CHART:SYMBOL", tmp_path, opt) == expected


# docs/reference/conventions.md: the symbol inside data settings comes first; its
# prefix is empty without a colon.
@pytest.mark.parametrize("chart, prefix, ticker", [
    ("XEX:ABC", "XEX", "ABC"),
    ("ABC", "", "ABC"),
    ('={"session":"extended","symbol":"XEX:ABC"}', "XEX", "ABC"),
])
def test_the_chart_id_has_the_parts_of_the_same_text(chart, prefix, ticker, tmp_path):
    text = pine_string_literal(chart)
    cpp = transpile(PRELUDE + (
        "ofChart = syminfo.prefix\n"
        "ofId = syminfo.prefix(syminfo.tickerid)\n"
        f"ofText = syminfo.prefix({text})\n"
        "tickerOfId = syminfo.ticker(syminfo.tickerid)\n"
        f"tickerOfText = syminfo.ticker({text})\n"
    ))
    reads = re.findall(r"^\s+(?:tickerOf|of)(?:Chart|Id|Text) = ([^\n]+);", cpp, re.MULTILINE)
    assert _printed(cpp, reads, chart, tmp_path) == [prefix] * 3 + [ticker] * 2


def _requested_main_ids(tmp_path, contexts):
    """Run the emitted setup and request read with distinct chart and feed IDs."""
    if _COMPILER is None:
        pytest.skip("C++ compiler unavailable")
    cpp = transpile(PRELUDE + (
        'mainId = request.security("PF:A", "60", syminfo.main_tickerid)\n'
        'if mainId == syminfo.tickerid\n    strategy.entry("L", strategy.long)\n'
    ))
    setup = cpp.split("void configure_security_evaluators() override {")[1].split("\n    }")[0]
    evaluator = cpp.split("void _eval_security_0(")[1].split("\n    }")[0]
    (member,) = re.findall(r"this->(\w+) = syminfo_\.tickerid;", setup)
    (expression,) = re.findall(r"_req_sec_0 = (.*);", evaluator)
    source = tmp_path / "main_id.cpp"
    executable = tmp_path / "main_id"
    source.write_text(
        "#include <iostream>\n#include <string>\n"
        "struct Request {\n"
        "    struct { std::string tickerid; } syminfo_;\n"
        f"    std::string {member};\n"
        "    std::string read(std::string chart, std::string active) {\n"
        "        syminfo_.tickerid = chart;\n"
        f"        this->{member} = syminfo_.tickerid;\n"
        "        syminfo_.tickerid = active;\n"
        f"        return {expression};\n"
        "    }\n};\n"
        "int main() {\n"
        "    std::string chart, active;\n"
        "    while (std::getline(std::cin, chart) && std::getline(std::cin, active))\n"
        "        std::cout << Request{}.read(chart, active) << '\\n';\n"
        "}\n", encoding="utf-8")
    subprocess.run([_COMPILER, "-std=c++17", str(source), "-o", str(executable)], check=True)
    inputs = "".join(f"{chart}\n{active}\n" for chart, active in contexts)
    run = subprocess.run([str(executable)], input=inputs, capture_output=True, text=True, check=True)
    return run.stdout.splitlines()


def test_main_tickerid_preserves_numbered_suffixes(tmp_path):
    ids = ["XEX:4321", "ABC9", "XEX:ABC12!", "ABC!", "XEX:12!"]
    modified = '={"symbol":"XEX:ABC12!","session":"extended"}'
    plain = [(ticker, ticker) for ticker in ids]
    requested = [(modified, ticker) for ticker in ids]
    # The chart's own ID, whichever symbol is asked for.
    assert _requested_main_ids(tmp_path, plain + requested) == ids + [modified] * len(ids)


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
