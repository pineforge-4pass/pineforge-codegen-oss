"""Lower-timeframe tuple elements retain independent array types."""

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.symbols import TypeSpec
from tests._compile import compile_cpp, run_emitted_tu


@pytest.mark.parametrize("helper", [False, True], ids=["inline", "helper"])
@pytest.mark.parametrize("named", [False, True], ids=["positional", "named"])
def test_lower_timeframe_tuple_collection_types_are_per_element(helper, named):
    payload = '[close, bar_index, close > open, "sample", color.blue]'
    declaration = ""
    if helper:
        declaration = (
            "pack(float price, int ordinal, bool rising) =>\n"
            '    [price, ordinal, rising, "sample", color.blue]\n'
        )
        payload = "pack(close, bar_index, close > open)"
    arguments = (
        f'expression = {payload}, timeframe = "15", symbol = syminfo.tickerid'
        if named else f'syminfo.tickerid, "15", {payload}'
    )
    source = (
        '//@version=6\nstrategy("typed lower tuple")\n' + declaration
        + f"[prices, positions, rising, labels, colors] = request.security_lower_tf({arguments})\n"
        + "plot(array.size(prices) + array.size(positions) + array.size(rising)"
        + " + array.size(labels) + array.size(colors))\n"
    )
    ast = Parser(Lexer(source).tokenize(), source=source).parse()
    context = Analyzer(ast).analyze()
    for name, inner in zip(
        ("prices", "positions", "rising", "labels", "colors"),
        ("float", "int64", "bool", "string", "color"),
    ):
        assert context.collection_types[name] == TypeSpec.array(TypeSpec.primitive(inner))
    compile_cpp(transpile(source, check_support=True), label="lower-tuple-per-element-types")


def test_lower_timeframe_tuple_arrays_keep_lexical_method_dispatch():
    source = """//@version=6
strategy("local lower tuple")
readSize() =>
    [prices, rising] = request.security_lower_tf(syminfo.tickerid, "15", [close, close > open])
    prices.size() + rising.size()
plot(readSize())
"""
    compile_cpp(transpile(source, check_support=True), label="lower-tuple-lexical-array-dispatch")


def test_lower_timeframe_tuple_arrays_are_handed_on():
    """To a parameter without a type, to a kept variable and to a new name."""
    source = """//@version=6
strategy("lower tuple under other names")
total(xs) => xs.sum()
[closes, lows] = request.security_lower_tf(syminfo.tickerid, "15", [close, low])
var array<float> kept = array.new<float>()
kept := lows
b = closes
plot(total(closes) + kept.size() + b.size())
"""
    compile_cpp(transpile(source, check_support=True), label="lower-tuple-arrays-handed-on")


def test_a_requested_function_reads_the_arrays_of_a_tuple():
    """The test puts the arrays in place itself, one set for each requested hour.

    The values then follow from the language: the opening time of the first bar
    that closed above the bar before it, and the halves of the closes up to there.
    """
    cpp = transpile("""//@version=6
strategy("requested lower tuple")
half(float v) => v / 2.0
firstRise() =>
    [times, closes] = request.security_lower_tf(syminfo.tickerid, "15", [time, close])
    int rose = na
    float halves = 0.0
    if times.size() >= 2
        for k = 1 to times.size() - 1
            halves += half(closes.get(k))
            if closes.get(k) > closes.get(k - 1)
                rose := times.get(k)
                break
    [rose, halves]
[at, total] = request.security(syminfo.tickerid, "60", firstRise())
plot(at)
plot(total)
""", check_support=True)
    finer, = set(re.findall(r"_req_sec_lower_tf_(\d+)\{\};", cpp))
    asked, = set(re.findall(r"std::tuple<double, double> _req_sec_(\d+) = ", cpp))
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    strategy.configure_security_evaluators();
    int64_t opens = 1704067200000LL;
    for (const std::vector<double>& hour : std::vector<std::vector<double>>{
            {5.0, 4.0, 3.0, 6.0}, {7.0, 8.0, 1.0, 2.0}, {4.0, 3.0, 2.0, 1.0}, {9.0}}) {
        auto& [times, closes] = strategy._req_sec_lower_tf_FINER;
        times.clear();
        for (int64_t opened = opens; times.size() < hour.size(); opened += 900000) times.push_back(opened);
        closes = hour;
        strategy._eval_security_ASKED(pineforge::Bar{5.0, 9.0, 1.0, 5.0, 1.0, opens}, true);
        const auto [rose, halves] = strategy._req_sec_ASKED;
        if (rose > 0.0) std::cout << static_cast<int64_t>(rose); else std::cout << "none";
        std::cout << ' ' << halves << '\n';
        opens += 3600000;
    }
}
'''.replace("FINER", finer).replace("ASKED", asked)
    assert run_emitted_tu(cpp, driver, opt="-O0", label="requested lower tuple").splitlines() == [
        "1704069900000 6.5",  # the fourth bar: (4 + 3 + 6) / 2
        "1704071700000 4",  # the second bar: 8 / 2
        "none 3",  # (3 + 2 + 1) / 2
        "none 0",  # one bar has none before it
    ]
