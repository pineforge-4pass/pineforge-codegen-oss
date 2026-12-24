"""Lower-timeframe tuple elements retain independent array types."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.symbols import TypeSpec
from tests._compile import compile_cpp, run_emitted_tu
from tests.test_lower_timeframe_array_history import DRIVER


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
    """Each requested hour has the arrays of its own bars of 15 minutes.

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
var string tape = ""
if bar_index % 4 == 3 or bar_index == 13
    tape += (na(at) ? "none" : str.tostring(at)) + " " + str.tostring(total) + ";"
if bar_index == 13
    strategy.entry("L", strategy.long, comment = tape)
""", check_support=True)
    driver = r'''
#include <iostream>
#include <vector>
int main() {
    GeneratedStrategy strategy;
    const std::vector<std::vector<double>> hours{
        {5.0, 4.0, 3.0, 6.0}, {7.0, 8.0, 1.0, 2.0}, {4.0, 3.0, 2.0, 1.0}, {9.0}, {9.0}};
    std::vector<pineforge::Bar> bars;
    int64_t opens = 1704067200000LL;
    for (const auto& hour : hours) {
        for (std::size_t k = 0; k < hour.size(); ++k)
            bars.push_back({hour[k], hour[k], hour[k], hour[k], 1.0, opens + static_cast<int64_t>(k) * 900000});
        opens += 3600000;
    }
    strategy.run(bars.data(), static_cast<int>(bars.size()), "15", "15");
    std::cout << strategy.last_error() << strategy.tape;
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O0", label="requested lower tuple").split(";") == [
        "1704069900000 6.5",  # the fourth bar: (4 + 3 + 6) / 2
        "1704071700000 4",  # the second bar: 8 / 2
        "none 3",  # (3 + 2 + 1) / 2
        "none 0",  # one bar has none before it
        "",
    ]


def test_functions_tell_the_arrays_of_one_tuple_apart():
    """One without a parameter type, and two of one name with the type of their array.

    Each of the chart's four bars is made of three finer ones. Finer bar n, from 0,
    closes at n + 0.5 and opens n times five minutes after the first. The second one
    of each three, and their number, follow from the language.
    """
    script = """//@version=6
strategy("Three arrays of one finer tuple")
[closes, times, halves] = request.security_lower_tf(syminfo.tickerid, "5",
     [close, time, int(close) / 2])
pair(held) => [held.copy(), held.size()]
second(held) =>
    [kept, count] = pair(held)
    kept.get(1) + count
kind(array<float> held) => "decimals"
kind(array<int> held) => "whole numbers"
price = str.tostring(second(closes)) + " " + kind(closes)
stamp = str.tostring(second(times)) + " " + kind(times)
half = str.tostring(second(halves)) + " " + kind(halves)
"""
    columns = " << '|' << ".join(("price", "stamp", "half"))
    output = run_emitted_tu(
        transpile(script, check_support=True), DRIVER.replace("@COLUMNS@", columns),
        opt="-O0", label="three arrays of one finer tuple")
    assert output.splitlines() == [
        f"{3 * bar + 4.5} decimals|{1704067500003 + 900000 * bar} whole numbers"
        f"|{(3 * bar + 1) / 2 + 3:g} decimals" for bar in range(4)]


# Each of the chart's four bars is made of three finer ones. Finer bar number n,
# from 0, closes at n + 0.5. For each name: the type, what the request asks for,
# and its values in the array that each bar of the chart gets.
ANSWERS = {
    # Bar 2 closes at 2.5. Before it there is nothing to count from.
    "counted": ("int", "ta.barssince(close == 2.5)",
                ["NaN NaN 0", "1 2 3", "4 5 6", "7 8 9"]),
    # Bar 4 is the first one that closes above 4.
    "answered": ("bool", "ta.crossover(close, 4.0)", [
        "false false false", "false true false", "false false false", "false false false"]),
    "counted_by_nz": ("int", "before()", ["-1 0 1", "2 3 4", "5 6 7", "8 9 10"]),
    "answered_by_a_function": ("bool", "crossed()", [
        "false false false", "false true false", "false false false", "false false false"]),
    # One bar later. The first bar has none before it, and a bool is never na.
    "answered_before": ("bool", "rose[1]", [
        "false false false", "false false true", "false false false", "false false false"]),
    # What a method of a collection gives: a list with one close more on each finer bar, and
    # a map that knows whether the bar closes above 4.
    "held": ("int", "seen.size()", ["1 2 3", "4 5 6", "7 8 9", "10 11 12"]),
    "held_by_a_function": ("int", "size_of()", ["1 2 3", "4 5 6", "7 8 9", "10 11 12"]),
    "mapped": ("bool", 'above.get("now")', [
        "false false false", "false true true", "true true true", "true true true"]),
}
FINER = 'request.security_lower_tf(syminfo.tickerid, "5", {})\n'
GIVEN = ", ".join(f"{name}_given" for name in ANSWERS)
PARTS = ", ".join(asked for _kind, asked, _values in ANSWERS.values())
WAYS = {
    "alone": "".join(
        f"{name}_given = " + FINER.format(asked)
        for name, (_kind, asked, _values) in ANSWERS.items()),
    "declared": "".join(
        f"array<{kind}> {name}_given = " + FINER.format(asked)
        for name, (kind, asked, _values) in ANSWERS.items()),
    "in_a_tuple": f"[{GIVEN}] = " + FINER.format(f"[{PARTS}]"),
    "in_the_tuple_of_a_function": (
        f"parts() =>\n    [{PARTS}]\n[{GIVEN}] = " + FINER.format("parts()")),
}


@pytest.mark.parametrize("way", WAYS)
def test_whole_numbers_and_bools_keep_their_type_in_the_array(way):
    """Also those that an indicator, ``nz``, a function or a collection gives. An
    ``array<int>`` and an ``array<bool>`` take the request's array. The values then
    follow from the language."""
    script = """//@version=6
strategy("Types in the arrays of a finer timeframe")
before() => nz(bar_index[1], -1)
crossed() =>
    up = ta.crossover(close, 4.0)
    up
rose = ta.crossover(close, 4.0)
var seen = array.new<float>()
seen.push(close)
size_of() => seen.size()
above = map.new<string, bool>()
above.put("now", close > 4.0)
""" + WAYS[way] + "".join(f"""\
array<{kind}> {name}_kept = array.new<{kind}>()
if bar_index >= 0
    {name}_kept := {name}_given
string {name} = ""
for item in {name}_kept
    {name} += str.tostring(item) + " "
""" for name, (kind, _asked, _values) in ANSWERS.items())
    output = run_emitted_tu(
        transpile(script, check_support=True),
        DRIVER.replace("@COLUMNS@", " << '|' << ".join(ANSWERS)),
        opt="-O0", label=f"types in the arrays of a finer timeframe {way}")
    rows = [[cell.strip() for cell in line.split("|")] for line in output.splitlines()]
    assert dict(zip(ANSWERS, map(list, zip(*rows)))) == {
        name: values for name, (_kind, _asked, values) in ANSWERS.items()}
