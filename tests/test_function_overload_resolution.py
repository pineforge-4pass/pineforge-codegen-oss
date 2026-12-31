"""Scalar function overloads share one binding across lowering and emission."""

from __future__ import annotations

from pathlib import Path

import pytest

import pineforge_codegen as codegen
from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp, run_emitted_tu


HEADER = '//@version=6\nstrategy("function overloads")\n'
DEFINITIONS = """probe(float value) => value
probe(int value) => value + 1
"""
PROBE = HEADER + DEFINITIONS + """identity(value) => value
floatResult = probe(close - open)
intResult = probe(2)
passedResult = probe(identity(close - open))
"""


def _driver(fields: tuple[str, ...], *, counts=(1,), timeframe="") -> str:
    output = ' << " " << '.join("strategy." + field for field in fields)
    lengths = ", ".join(str(count) for count in counts)
    return r'''
#include <iostream>
int main() {
    Bar bars[] = {
        {10.0, 15.0, 9.0, 12.5, 1.0, 0},
        {20.0, 25.0, 19.0, 24.0, 1.0, 60000},
    };
    for (int count : {''' + lengths + r'''}) {
        GeneratedStrategy strategy;
        strategy.run(bars, count, "''' + timeframe + r'''", "''' + timeframe + r'''");
        if (!strategy.last_error().empty()) {
            std::cerr << strategy.last_error() << "\n";
            return 1;
        }
        std::cout << ''' + output + r''' << "\n";
    }
}
'''


def test_float_call_uses_the_first_overload_and_compiles() -> None:
    cpp = transpile(PROBE)
    # The first of two definitions has identity pf_overload_probe_1; its float body returns value.
    assert """    double pf_overload_probe_1(double value) {
        return value;
    }""" in cpp
    assert "floatResult = pf_overload_probe_1(" in cpp
    compile_cpp(cpp, label="float and int function overloads")


def test_scheduled_strategy_uses_the_float_overload() -> None:
    source = """//@version=6
strategy("overload strategy", overlay = true, initial_capital = 1000000, pyramiding = 2, process_orders_on_close = false)
cycleIndex = int(math.floor(bar_index / 20))
flip = cycleIndex % 2 == 0
probe(float value) => value
probe(int value) => value + 1
signalValue = probe(close - open)
tradeQty = na(signalValue) ? 0.75 : (signalValue > 0 ? 1.25 : signalValue < 0 ? 2.5 : 3.75) + math.abs(signalValue) / (1.0 + math.abs(signalValue))
if bar_index % 20 == 5
    strategy.entry("Long", strategy.long, qty = tradeQty)
if bar_index % 20 == 15
    strategy.close("Long", comment = "scheduled")
"""
    cpp = transpile(source)
    # The float difference 12.5-10=2.5 must call the first definition before quantity calculation.
    assert "signalValue = pf_overload_probe_1(" in cpp
    compile_cpp(cpp, label="scheduled overload strategy")


def test_integer_call_and_passed_float_have_their_own_definitions() -> None:
    cpp = transpile(PROBE)
    # Literal 2 is an int. A function whose parameter has no type keeps the type of each
    # call's argument (a TradingView export: fixtures/silent2_tv, cgs2_untyped_params), so
    # identity(...) gives a float back.
    assert "intResult = probe(" in cpp
    assert "passedResult = pf_overload_probe_1(" in cpp
    assert "floatResult = pf_overload_probe_1(" in cpp


def test_float_integer_and_passed_arguments_run_on_literal_bars() -> None:
    cpp = transpile(PROBE)
    # 12.5-10=2.5; int 2 adds 1; the float that identity passes on stays 2.5
    # (fixtures/silent2_tv, cgs2_untyped_params: twice(1.25) keeps its fraction).
    assert run_emitted_tu(
        cpp, _driver(("floatResult", "intResult", "passedResult")),
        opt="-O0", label="literal overload arguments",
    ) == "2.5 3 2.5\n"


@pytest.mark.parametrize(
    "definitions, actual",
    [
        # The float difference is 2.5 and selects the first float identity.
        ("probe(float value) => value\nprobe(int value) => value + 1\n",
         "close - open"),
        # Literal 2 is int, so the first int definition returns 3.
        ("probe(int value) => value + 1\nprobe(float value) => value\n", "2"),
        # A comparison is bool, so the first definition negates true to false.
        ("probe(bool value) => not value\nprobe(int value) => value + 1\n",
         "close > open"),
        # A literal string has length four and selects the first string definition.
        ("probe(string value) => str.length(value)\nprobe(int value) => value + 1\n",
         '"abcd"'),
        # str.tostring is certainly string, and its argument 12.5 formats to four characters.
        ("probe(string value) => str.length(value)\nprobe(int value) => value + 1\n",
         "str.tostring(close)"),
        # Hex color 0x12,0x34,0x56 has red channel 18 and selects the first color definition.
        ("probe(color value) => color.r(value)\nprobe(int value) => value + 1\n",
         "#123456"),
    ],
)
def test_proven_scalar_families_select_the_first_identity(
    definitions: str, actual: str,
) -> None:
    cpp = transpile(HEADER + definitions + "result = probe(" + actual + ")\n")
    assert "result = pf_overload_probe_1(" in cpp
    compile_cpp(cpp, label="proven scalar overload")


NAMED_DEFAULTS = HEADER + """var counter = array.new<float>(1, 0.0)
tick() =>
    array.set(counter, 0, array.get(counter, 0) + 1.0)
    array.get(counter, 0)
probe(float value, int scale = 2, float extra = 0.5) => value * scale + extra
probe(int value, int scale = 2, float extra = 0.5) => value + 100
named = probe(value = float(tick()))
afterNamed = array.get(counter, 0)
defaulted = probe(float(tick()))
afterDefaulted = array.get(counter, 0)
reordered = probe(extra = 0.25, value = 2.5, scale = 4)
"""


def test_named_and_default_arguments_evaluate_each_actual_once() -> None:
    cpp = transpile(NAMED_DEFAULTS)
    # tick gives 1 then 2 once each: 1*2+.5=2.5, 2*2+.5=4.5; reordered gives 2.5*4+.25=10.25.
    assert run_emitted_tu(
        cpp, _driver(("named", "afterNamed", "defaulted", "afterDefaulted", "reordered")),
        opt="-O0", label="named and default overload arguments",
    ) == "2.5 1 4.5 2 10.25\n"


def test_unique_overload_output_matches_explicit_literal_identities() -> None:
    source = HEADER + DEFINITIONS + "result = probe(close - open)\n"
    literal = HEADER + """pf_overload_probe_1(float value) => value
probe(int value) => value + 1
result = pf_overload_probe_1(close - open)
"""
    # Renaming the first definition and its float call is the complete transform for this source.
    assert transpile(source) == transpile(literal)


def test_single_definition_keeps_its_literal_emission(monkeypatch) -> None:
    source = HEADER + "probe(float value) => value\nresult = probe(close - open)\n"
    cpp = transpile(source)
    # One float definition keeps probe(double value), returns value, and calls probe directly.
    assert """    double probe(double value) {
        return value;
    }""" in cpp
    assert "result = probe(" in cpp
    assert "pf_overload_" not in cpp
    monkeypatch.setattr(
        codegen, "bind_scalar_overloads", lambda program, **_kwargs: program, raising=False,
    )
    assert cpp == transpile(source)


def test_qualifiers_alone_tell_two_definitions_apart() -> None:
    source = HEADER + """pick(simple int value) => value + 100
pick(series int value) => value + 900
result = pick(7)
"""
    cpp = transpile(source)
    # TradingView's pick(7) is 107 (fixtures/tail_f_tv, overload_qualifiers): a literal
    # goes to the simple definition, 7+100=107.
    assert "result = pf_overload_pick_1(" in cpp


def test_the_recorded_qualifier_script_calls_the_recorded_definitions() -> None:
    source = (
        Path(__file__).parent / "fixtures" / "tail_f_tv" / "overload_qualifiers.pine"
    ).read_text()
    cpp = transpile(source)
    # TradingView's first exit reads 107|103|106|900|915: the literal, the input and the
    # declaration of an input take the simple definition, both values of the bar the series one.
    for name in ("r1", "r2", "r3"):
        assert f"{name} = pf_overload_pick_1(" in cpp
    for name in ("r4", "r5"):
        assert f"{name} = pick(" in cpp


def test_duplicate_signature_still_has_its_original_refusal() -> None:
    source = HEADER + """probe(float value) => value
probe(int value) => value + 1
probe(float other) => other + 2.0
result = probe(close)
"""
    # The first and third definitions have the same float signature; names and bodies do not distinguish it.
    with pytest.raises(CompileError) as caught:
        transpile(source)
    assert caught.value.diagnostics[0].code == "PF-E2055"


@pytest.mark.parametrize("definitions", [
    # Recorded on TradingView: neither definition requires an argument.
    'h(int a = 1) => a\nh(string s = "ab") => str.length(s)\n',
    # The same rule applies when both defaults are numeric.
    "h(float value = 1.5) => value\nh(int value = 2) => value + 1\n",
], ids=("different-default-types", "numeric-defaults"))
def test_overloads_with_only_optional_parameters_are_refused(definitions: str) -> None:
    with pytest.raises(CompileError) as caught:
        transpile(HEADER + definitions + "result = h()\n")
    [refusal] = caught.value.diagnostics
    # The second definition starts on the fourth line, after the two header lines.
    assert (refusal.code, refusal.location.line) == ("PF-E2055", 4)
    assert "same required parameters" in refusal.message


def test_untyped_required_parameters_are_compared_without_the_defaults() -> None:
    source = HEADER + """f(value) => value
f(other, float extra = 1.5) => other + extra
result = f(2)
"""
    # The rule recorded on TradingView compares only the one required parameter.
    with pytest.raises(CompileError) as caught:
        transpile(source)
    assert caught.value.diagnostics[0].code == "PF-E2055"


def test_collision_with_an_authored_identity_and_variant_is_avoided() -> None:
    source = HEADER + """pf_overload_probe_1(float value) => value + 20.0
float pf_overload_probe_1_2_cs0 = 99.0
probe(float value) => value
probe(int value) => value + 1
result = probe(close - open)
occupied = pf_overload_probe_1(close - open)
"""
    cpp = transpile(source)
    # The stem and suffix 2's call-site family are occupied, so suffix 3 is the first free identity.
    assert "result = pf_overload_probe_1_3(" in cpp
    assert "occupied = pf_overload_probe_1(" in cpp
    compile_cpp(cpp, label="overload identity collision")


def test_typed_parameters_aliases_and_shadowing_preserve_exact_binding() -> None:
    source = HEADER + DEFINITIONS + """forward(float value) => probe(value)
untyped(value) => probe(value)
difference = close - open
outside = probe(difference)
float total = 0.0
if true
    int difference = 2
    total := probe(difference)
after = probe(difference)
typed = forward(close - open)
fallback = untyped(close - open)
"""
    cpp = transpile(source)
    # The float alias and typed parameter retain 2.5; the block's int 2 becomes 3; the function
    # without types passes the float of its call on (fixtures/silent2_tv, cgs2_untyped_params:
    # wrap(0.75) reaches twice with its fraction).
    assert "outside = pf_overload_probe_1(" in cpp
    assert "after = pf_overload_probe_1(" in cpp
    assert run_emitted_tu(
        cpp, _driver(("outside", "total", "after", "typed", "fallback")),
        opt="-O0", label="lexical overload types",
    ) == "2.5 3 2.5 2.5 2.5\n"


def test_methods_of_two_types_keep_byte_identical_output(monkeypatch) -> None:
    # Their receiver alone tells them apart.
    source = HEADER + (
        "type Near\n    float level\ntype Far\n    float level\n"
        "method read(Near this) => this.level\nmethod read(Far this) => this.level * 2\n"
        "near = Near.new(close)\nfar = Far.new(open)\nresult = near.read() + far.read()\n"
    )
    cpp = transpile(source)
    assert "pf_overload_" not in cpp
    monkeypatch.setattr(
        codegen, "bind_scalar_overloads", lambda program, **_kwargs: program, raising=False,
    )
    assert cpp == transpile(source)


def test_a_call_in_the_first_definition_is_a_call_of_itself() -> None:
    source = HEADER + (
        "probe(float value) => probe(int(value))\n"
        "probe(int value) => value + 1\nresult = probe(close)\n"
    )
    # TradingView finds no function below a call (CE10271, tests/test_function_definition_scope.py),
    # so the first definition's own call on line 3 can mean no other one.
    with pytest.raises(CompileError) as caught:
        transpile(source)
    [refusal] = caught.value.diagnostics
    assert (refusal.code, refusal.location.line) == ("PF-E2056", 3)
    assert refusal.message == "Function 'probe' cannot call itself."


def test_a_float_through_math_abs_means_the_float_definition() -> None:
    source = HEADER + DEFINITIONS + """absolute = probe(math.abs(close - open))
exact = probe(close - open)
"""
    cpp = transpile(source)
    # math.abs has the type of its argument (type_of in signatures.py), a float.
    assert "absolute = pf_overload_probe_1(" in cpp
    assert "exact = pf_overload_probe_1(" in cpp


def test_unknown_argument_is_not_an_exact_match_for_an_untyped_parameter() -> None:
    source = HEADER + """count(v) => 1
count(array<string> v) => v.size()
parts = str.split("ab,c", ",")
found = count(parts)
"""
    # str.split gives an array of strings, and a definition that names a
    # parameter's type goes before one that leaves it open.
    assert "found = count(" in transpile(source)


def test_a_named_math_argument_tells_the_definition() -> None:
    source = HEADER + DEFINITIONS + "result = probe(value = math.abs(close - open))\n"
    # The absolute value of a float is a float.
    assert "result = pf_overload_probe_1(" in transpile(source)


def test_a_reassigned_variable_keeps_the_type_of_its_first_value() -> None:
    source = HEADER + DEFINITIONS + """inferred = close - open
inferred := close
float declared = close - open
declared := close
found = probe(inferred)
exact = probe(declared)
"""
    cpp = transpile(source)
    # A write does not change the type that TradingView checks: from an int that got a
    # half, it still refuses a loop with a float step (fixtures/for_counter_headers/widened_float_step.pine).
    assert "found = pf_overload_probe_1(" in cpp
    assert "exact = pf_overload_probe_1(" in cpp


def test_ta_call_sites_are_owned_by_the_selected_overload() -> None:
    source = HEADER + """probe(float value) => ta.sma(value, 2)
probe(int value) => value + 100
first = probe(close - open)
second = probe((close - open) * 2.0)
integer = probe(2)
"""
    cpp = transpile(source)
    # Two float call sites get independent SMA state; (2.5+4)/2=3.25 and (5+8)/2=6.5; int gives 102.
    assert "first = pf_overload_probe_1_cs0(" in cpp
    assert "second = pf_overload_probe_1_cs1(" in cpp
    assert run_emitted_tu(
        cpp, _driver(("first", "second", "integer"), counts=(2,)),
        opt="-O0", label="overload TA ownership",
    ) == "3.25 6.5 102\n"


def test_history_and_persistent_state_follow_the_selected_identity() -> None:
    source = HEADER + """probe(float value) =>
    var float total = 0.0
    total += nz(value[1])
    total
probe(int value) => value + 100
first = probe(close - open)
second = probe((close - open) * 2.0)
integer = probe(2)
"""
    cpp = transpile(source)
    # Bar zero has no previous call; bar one adds 2.5 and 5 to separate persistent totals; int stays 102.
    assert run_emitted_tu(
        cpp, _driver(("first", "second", "integer"), counts=(1, 2)),
        opt="-O0", label="overload history ownership",
    ) == "0 0 102\n2.5 5 102\n"


def test_tuple_return_metadata_belongs_to_the_selected_definition() -> None:
    source = HEADER + """probe(float value) => [value, value + 0.5]
probe(int value) => [value + 100, value + 200]
[first, second] = probe(close - open)
[integer, other] = probe(2)
total = first + second + integer + other
"""
    cpp = transpile(source)
    # 2.5+3+102+202 = 309.5; the scalar observes both selected tuple results.
    assert run_emitted_tu(
        cpp, _driver(("total",)),
        opt="-O0", label="overload tuple metadata",
    ) == "309.5\n"


@pytest.mark.parametrize(
    "body",
    [
        # The global tuple holds 2.5 and 3, so reading both elements gives 5.5.
        """pair(float value) => [value, value + 0.5]
[first, second] = pair(close - open)
total = first + second
""",
        # Calendar reads before the local tuple and outside its helper are 0; the pair still sums to 5.5.
        """pair(float value) => [value, value + 0.5]
readPair() =>
    calendar = second
    [first, second] = pair(close - open)
    first + second + calendar
total = readPair() + second
""",
    ],
    ids=("global", "local"),
)
def test_tuple_element_shadows_the_calendar_builtin(body: str) -> None:
    # The first bar's close-open is 12.5-10=2.5, and the other tuple element is 2.5+.5=3.
    assert run_emitted_tu(
        transpile(HEADER + body), _driver(("total",)),
        opt="-O0", label="tuple calendar name",
    ) == "5.5\n"


def test_tuple_calendar_name_keeps_its_current_value_and_history() -> None:
    source = HEADER + """pair(float value) => [value, value + 0.5]
[first, second] = pair(close - open)
total = first + nz(second[1]) + second
"""
    # Bar zero gives 2.5+0+3=5.5; bar one gives 4+3+4.5=11.5 from the same tuple history.
    assert run_emitted_tu(
        transpile(source), _driver(("total",), counts=(1, 2)),
        opt="-O0", label="tuple calendar history",
    ) == "5.5\n11.5\n"


def test_tuple_calendar_history_has_one_slot_per_bar() -> None:
    source = HEADER + """pair(float value) => [value, value + 0.5]
[first, minute] = pair(close - open)
current = minute[0]
previous = nz(minute[1], -10.0)
olderMissing = na(minute[2])
builtinPrevious = nz(second[1], -20)
"""
    assert run_emitted_tu(
        transpile(source),
        _driver(("current", "previous", "olderMissing", "builtinPrevious"), counts=(1, 2)),
        opt="-O0", label="tuple calendar history slots",
    ) == (
        # 12.5-10+.5=3; tuple offsets 1 and 2 are missing, as is calendar second[1].
        "3 -10 1 -20\n"
        # 24-20+.5=4.5; tuple [1]=3, [2] is missing, and the previous calendar second is 0.
        "4.5 3 1 0\n"
    )


def test_nested_fixnan_state_uses_the_selected_overload_on_each_call_path() -> None:
    source = HEADER + """probe(float value) => fixnan(value)
probe(int value) => value + 100
outer(float value) => probe(value)
source = bar_index == 0 ? close - open : float(na)
first = outer(float(source))
second = outer(float(source * 2.0))
integer = probe(2)
"""
    cpp = transpile(source)
    # The two paths seed fixnan with 2.5 and 5, then each retains its seed on na; the int call gives 102.
    assert run_emitted_tu(
        cpp, _driver(("first", "second", "integer"), counts=(1, 2)),
        opt="-O0", label="nested overload fixnan ownership",
    ) == "2.5 5 102\n2.5 5 102\n"


def test_security_contexts_resolve_the_selected_helper_before_analysis() -> None:
    source = HEADER + """probe(float value, string tf) =>
    request.security(syminfo.tickerid, tf, value)
probe(int value, string tf) => value + 100
first = probe(close - open, "1")
second = probe((close - open) * 2.0, "2")
integer = probe(2, "1")
"""
    cpp = transpile(source)
    # Both requests specialize the float helper; explicit int 2 keeps the separate final definition.
    assert "pf_overload_probe_1" in cpp
    assert 'register_security_eval(0, "1", input_tf_, false, false);' in cpp
    assert 'register_security_eval(1, "2", input_tf_, false, false);' in cpp
    compile_cpp(cpp, label="overload security contexts")


SHOW = """show(float v) => v
show(array<float> v) => v.sum()
"""


@pytest.mark.parametrize(
    "body, fields, expected",
    [
        # Recorded on TradingView: both the widened int and the float prefer float.
        pytest.param(
            "f(float v) => 2\nf(v) => 1\nwhole = f(2)\npart = f(2.5)\n",
            ("whole", "part"), "2 2\n", id="typed-before-untyped"),
        # Recorded on TradingView: the same calls with the definitions reversed.
        pytest.param(
            "f(v) => 1\nf(float v) => 2\nwhole = f(2)\npart = f(2.5)\n",
            ("whole", "part"), "2 2\n", id="untyped-before-typed"),
        # Recorded on TradingView: only the untyped parameter takes a string.
        pytest.param(
            'f(float v) => 2\nf(v) => 1\nletters = f("ab")\npart = f(2.5)\n',
            ("letters", "part"), "1 2\n", id="string-and-float"),
        # Recorded on TradingView: 7 + 100 = 107 and on bar zero, 0 % 5 + 900 = 900.
        pytest.param(
            "pick(series int n) => n + 900\npick(simple int n) => n + 100\n"
            "m = bar_index % 5\nfixed = pick(7)\nmoving = pick(m)\n",
            ("fixed", "moving"), "107 900\n", id="series-before-simple"),
        # Recorded on TradingView: each fits one argument exactly, so the first wins.
        pytest.param(
            "f(int a, float b) => 1\nf(float a, int b) => 2\nresult = f(1, 2)\n",
            ("result",), "1\n", id="one-exact-match-each"),
        # By the same rule recorded on TradingView, both typed versions match
        # a exactly. Only the second also has a type for b, which can widen.
        pytest.param(
            "f(int a, b) => 1\nf(float b, int a) => 2\nf(a, b) => 3\n"
            "result = f(b = 2, a = 1)\n",
            ("result",), "2\n", id="reordered-parameters"),
        # As recorded on TradingView, the untyped parameter takes a value the typed
        # one cannot accept. Here close is 12.5, a float, and the other parameter is int.
        pytest.param(
            "probe(value) => value\nprobe(int value) => value + 1\nresult = probe(close)\n",
            ("result",), "12.5\n", id="float-does-not-fit-int"),
        # Recorded on TradingView (fixtures/tail_f_tv/README.md): 7 + 100 = 107.
        pytest.param(
            "probe(simple int value) => value + 100\n"
            "probe(series int value) => value + 900\nresult = probe(7)\n",
            ("result",), "107\n", id="simple-before-series"),
        # The close is 12.5; the close and the open together are 12.5+10=22.5.
        pytest.param(
            SHOW + "a = show(close)\nb = show(array.from(close, open))\nplot(a + b)\n",
            ("a", "b"), "12.5 22.5\n", id="float-and-array"),
        # Whole numbers give 1+2+1000=1003; a float among them makes a float array, 12.5+2=14.5.
        pytest.param(
            "total(array<int> v) => v.sum() + 1000\ntotal(array<float> v) => v.sum()\n"
            "whole = total(array.from(1, 2))\npart = total(array.from(close, 2))\n",
            ("whole", "part"), "1003 14.5\n", id="array-elements"),
        # The matrix holds the close 12.5, the map the open 10.
        pytest.param(
            "peek(matrix<float> held) => held.get(0, 0)\n"
            "peek(map<string, float> held) => held.get(\"x\")\n"
            "grid = matrix.new<float>(1, 1, close)\nbook = map.new<string, float>()\n"
            "book.put(\"x\", open)\nfirst = peek(grid)\nsecond = peek(book)\n",
            ("first", "second"), "12.5 10\n", id="matrix-and-map"),
        # The line starts at the low 9; the label stands at the close, 12.5+100=112.5.
        pytest.param(
            "top(line mark) => line.get_y1(mark)\ntop(label mark) => label.get_y(mark) + 100\n"
            "trend = line.new(bar_index, low, bar_index, high)\n"
            "note = label.new(bar_index, close)\nfirst = top(trend)\nsecond = top(note)\n",
            ("first", "second"), "9 112.5\n", id="line-and-label"),
        # The point holds the close 12.5; the float is the open, 10+1=11.
        pytest.param(
            "level(chart.point at) => at.price\nlevel(float at) => at + 1\n"
            "corner = chart.point.new(time, bar_index, close)\n"
            "first = level(corner)\nsecond = level(open)\n",
            ("first", "second"), "12.5 11\n", id="point-and-float"),
        # The table's definition gives 1, the other one the close 12.5.
        pytest.param(
            "cells(table shown) => 1\ncells(float shown) => shown\n"
            "var table panel = table.new(position.top_right, 1, 1)\n"
            "first = cells(panel)\nsecond = cells(close)\n",
            ("first", "second"), "1 12.5\n", id="table-and-float"),
        # The one field is the close 12.5; the two fields are 15 and 9, 15-9=6.
        pytest.param(
            "type Level\n    float price\ntype Span\n    float upper\n    float lower\n"
            "width(Level of) => of.price\nwidth(Span of) => of.upper - of.lower\n"
            "level = Level.new(close)\nspan = Span.new(high, low)\n"
            "first = width(level)\nsecond = width(span)\n",
            ("first", "second"), "12.5 6\n", id="script-types"),
        # The named factor gives 12.5*4=50; the array's own default gives 22.5*3=67.5.
        pytest.param(
            "grow(float v, float times = 2) => v * times\n"
            "grow(array<float> v, float times = 3) => v.sum() * times\n"
            "named = grow(times = 4, v = close)\ndefaulted = grow(array.from(close, open))\n",
            ("named", "defaulted"), "50 67.5\n", id="named-and-default"),
        # (12.5+1)+(12.5+2)+(12.5+3)=43.5.
        pytest.param(
            SHOW + "added = 0.0\nfor i = 1 to 3\n    added += show(close + i)\n",
            ("added",), "43.5\n", id="in-a-loop"),
        # 12.5, then 12.5+10=22.5, then the four characters of the text.
        pytest.param(
            SHOW + "show(string v) => str.length(v)\n"
            "first = show(close)\nsecond = show(array.from(close, open))\nthird = show(\"abcd\")\n",
            ("first", "second", "third"), "12.5 22.5 4\n", id="three-definitions"),
        # 2 is an int, 2+100=102; the close goes to the float, 12.5/4=3.125.
        pytest.param(
            "pick(int v) => v + 100\npick(float v) => v / 4\npick(array<float> v) => v.sum()\n"
            "exact = pick(2)\nother = pick(close)\n",
            ("exact", "other"), "102 3.125\n", id="exact-before-widened"),
        # A literal binds to the simple parameter and a series to the other one: 4+100=104,
        # and on bar 0 (0+3)/2=1.5.
        pytest.param(
            "slot(simple int v) => v + 100\nslot(float v) => v / 2\n"
            "fixed = slot(4)\nmoving = slot(bar_index + 3)\n",
            ("fixed", "moving"), "104 1.5\n", id="series-beside-a-simple-parameter"),
        # No definition takes an int, so 3 goes to the float, 3/2=1.5; na fits it beside the text.
        pytest.param(
            "half(float v) => v / 2\nhalf(array<float> v) => v.sum() / 2\n"
            "half(float v, string s) => na(v) ? str.length(s) : v\n"
            "widened = half(3)\nmissing = half(na, \"abc\")\n",
            ("widened", "missing"), "1.5 3\n", id="widened-and-na"),
        # The last definition calls the first with its sum, 22.5*2=45.
        pytest.param(
            "twice(float v) => v * 2\ntwice(array<float> v) => twice(v.sum())\n"
            "both = twice(array.from(close, open))\n",
            ("both",), "45\n", id="from-the-other-definition"),
        # The parameter without a type holds the float its only call passes.
        pytest.param(
            SHOW + "pass(v) => show(v)\nb = show(array.from(close, open))\na = pass(close)\n",
            ("a", "b"), "12.5 22.5\n", id="through-an-untyped-parameter"),
        # No type is written, but each definition takes its own number of values:
        # the text has four characters, and 12.5+10=22.5.
        pytest.param(
            "join(v) => str.length(v)\njoin(v, w) => v + w\n"
            "one = join(\"abcd\")\ntwo = join(close, open)\n",
            ("one", "two"), "4 22.5\n", id="by-the-number-of-values"),
        # 12.5+10+1=23.5 with the default; 12.5+22.5=35 with the array.
        pytest.param(
            "type Account\n    float base\n"
            "method add(Account this, float x, float extra = 1) => this.base + x + extra\n"
            "method add(Account this, array<float> xs) => this.base + xs.sum()\n"
            "account = Account.new(close)\npair = array.from(close, open)\n"
            "first = add(account, open)\nsecond = account.add(pair)\n",
            ("first", "second"), "23.5 35\n", id="methods-of-one-type"),
        # A split text is an array of texts: two parts.
        pytest.param(
            "count(string v) => str.length(v)\ncount(array<string> v) => v.size()\n"
            "parts = str.split(\"ab,c\", \",\")\nfound = count(parts)\n",
            ("found",), "2\n", id="split-text"),
        # The largest of 3 and 7 is an int, 7+100=107; that of 12.5 and 10 is a float, 12.5/4=3.125.
        pytest.param(
            "pick(int v) => v + 100\npick(float v) => v / 4\n"
            "whole = pick(array.max(array.from(3, 7)))\n"
            "part = pick(array.max(array.from(close, open)))\n",
            ("whole", "part"), "107 3.125\n", id="largest-of-an-array"),
        # The same in a field, and at least 2: 7+100=107.
        pytest.param(
            "type Crate\n    array<int> held\n"
            "pick(int v) => v + 100\npick(float v) => v / 4\n"
            "crate = Crate.new(array.from(3, 7))\n"
            "found = pick(math.max(crate.held.max(), 2))\n",
            ("found",), "107\n", id="largest-of-a-field"),
        # TradingView selects int for both symbol values and for the determinant
        # and rank of ints. Float inputs and even the covariance of ints give floats.
        pytest.param(
            "kind(int v) => 1\nkind(float v) => 2\n"
            "mi = matrix.new<int>(1, 1, 2)\nmf = matrix.new<float>(1, 1, 2.0)\n"
            "ai = array.from(2, 1, 3)\naf = array.from(2.0, 1.0, 3.0)\n"
            "moveKind = kind(syminfo.minmove)\nscaleKind = kind(syminfo.pricescale)\n"
            "detKind = kind(mi.det())\nrankKind = kind(ai.percentrank(0))\n"
            "floatDet = kind(mf.det())\nfloatRank = kind(af.percentrank(0))\n"
            "covKind = kind(ai.covariance(ai))\n",
            ("moveKind", "scaleKind", "detKind", "rankKind", "floatDet", "floatRank", "covKind"),
            "1 1 1 1 2 2 2\n", id="whole-number-arguments"),
        # TradingView gives the rank to the int definition with its fraction:
        # one of the other eight values is below 2, so the rank is 100 / 8.
        pytest.param(
            "same(int v) => v\nsame(float v) => v + 100\n"
            "ai = array.from(2, 1, 3, 4, 5, 6, 7, 8, 9)\n"
            "rankValue = same(ai.percentrank(0))\n",
            ("rankValue",), "12.5\n", id="fractional-rank-of-ints"),
        # TradingView uses the input's element type for these results, including
        # the array of eigenvalues that comes from a matrix.
        pytest.param(
            "shape(array<int> v) => 1\nshape(array<float> v) => 2\n"
            "shape(matrix<int> v) => 1\nshape(matrix<float> v) => 2\n"
            "ai = array.from(-1, 2)\nmi = matrix.new<int>(1, 1, 2)\n"
            "af = array.from(-1.0, 2.0)\nmf = matrix.new<float>(1, 1, 2.0)\n"
            "intAbs = shape(ai.abs())\nintScores = shape(ai.standardize())\n"
            "intValues = shape(mi.eigenvalues())\nintVectors = shape(mi.eigenvectors())\n"
            "intInv = shape(mi.inv())\nintPinv = shape(mi.pinv())\n"
            "floatAbs = shape(af.abs())\nfloatScores = shape(af.standardize())\n"
            "floatValues = shape(mf.eigenvalues())\nfloatVectors = shape(mf.eigenvectors())\n"
            "floatInv = shape(mf.inv())\nfloatPinv = shape(mf.pinv())\n",
            ("intAbs", "intScores", "intValues", "intVectors", "intInv", "intPinv",
             "floatAbs", "floatScores", "floatValues", "floatVectors", "floatInv", "floatPinv"),
            "1 1 1 1 1 1 2 2 2 2 2 2\n", id="collection-result-elements"),
        # With no matching int collection parameter, the existing float
        # definitions can still read the two magnitudes and the inverse's half.
        pytest.param(
            "read(array<float> v) => v.size()\nread(matrix<float> v) => v.get(0, 0)\n"
            "ai = array.from(-1, 2)\nmi = matrix.new<int>(1, 1, 2)\n"
            "magnitudes = ai.abs()\ncounted = read(magnitudes)\ncell = read(mi.inv())\n",
            ("counted", "cell"), "2 0.5\n", id="float-collection-parameters-only"),
        # TradingView selects matrix<int> for the inverse too. Its cell still
        # holds 1/2, so the same definition adds 100 to 2 and to 0.5.
        pytest.param(
            "corner(matrix<int> held) => held.get(0, 0) + 100\n"
            "corner(matrix<float> held) => held.get(0, 0) + 1\n"
            "grid = matrix.new<int>(1, 1, 2)\n"
            "kept = corner(grid)\nturned = corner(matrix.inv(grid))\n",
            ("kept", "turned"), "102 100.5\n", id="inverse-of-ints"),
        # What ta.cum adds up is a float, of ints too: 3/4=.75. The mode of ints is an int: 3+100=103.
        pytest.param(
            "pick(float v) => v / 4\npick(int v) => v + 100\n"
            "total = pick(ta.cum(3))\ncommon = pick(ta.mode(3, 1))\n",
            ("total", "common"), "0.75 103\n", id="indicators-of-ints"),
    ],
)
def test_a_call_means_the_definition_its_types_fit(body, fields, expected) -> None:
    assert run_emitted_tu(
        transpile(HEADER + body), _driver(fields), opt="-O0", label="overloads of any type",
    ) == expected


def test_integer_quotient_selects_int_and_keeps_its_fraction() -> None:
    source = HEADER + """pick(int n) => n + 1000
pick(float n) => n
result = pick(bar_index / 2)
"""
    # Recorded on TradingView: int / int selects int but keeps the half.
    # On the second bar the result is 1000 + 1 / 2 = 1000.5.
    assert run_emitted_tu(
        transpile(source), _driver(("result",), counts=(2,)),
        opt="-O0", label="integer quotient overload",
    ) == "1000.5\n"


def test_a_request_evaluates_the_definition_its_types_fit() -> None:
    source = HEADER + SHOW + """span = request.security(syminfo.tickerid, "1", show(high - low) + 1)
"""
    # Both bars span 15-9=6 and 25-19=6, so either of them gives 6+1=7.
    assert run_emitted_tu(
        transpile(source), _driver(("span",), counts=(2,), timeframe="1"),
        opt="-O0", label="overload in a request",
    ) == "7\n"


# Which definition a call means. One is out where another is as narrow for every argument, by type
# and by qualifier, and narrower for one. Of those that are left the first is meant. An int is
# narrower than a float, a simple value than a series. The word na has no type: it goes to a plain
# value before a list, a map, a drawing or an object, and plain values don't compare for it, but
# for an int and a float. Recorded on TradingView in December 2026 for the first four rows, for na
# with a number written before a text, and for a list before a line. The others follow the rule.
# expectation corrected: the refusal PF-E5112 -> the first of a line and a label, of a list and a
# map, and by a named argument, and the int of an int and a float, because TradingView refuses no
# such call and takes the first of a list and a line.
# name -> (the definitions, each with a number of its own, the call, the number of the one meant)
CHOICES = {
    # The second and the third are narrower than the first.
    "one_narrower": (
        "{f}(float a, float b) => 1\n{f}(int a, float b) => 2\n{f}(float a, int b) => 3\n",
        "{f}(3, 4)", 2),
    # Here one is narrower by its type and the other one by its qualifier or for the other value.
    "type_or_qualifier": (
        "{f}(simple float v) => 1\n{f}(series int v) => 2\n", "{f}(7)", 1),
    "qualifier_and_type": (
        "{f}(series int a, int b) => 1\n{f}(simple int a, float b) => 2\n", "{f}(3, 4)", 1),
    "na_and_type": ("{f}(int a, float b) => 1\n{f}(string a, int b) => 2\n", "{f}(na, 4)", 1),
    "number_text": ("{f}(int v) => 1\n{f}(string v) => 2\n", "{f}(na)", 1),
    "text_number": ("{f}(string v) => 2\n{f}(int v) => 1\n", "{f}(na)", 2),
    "color_number": ("{f}(color v) => 3\n{f}(float v) => 1\n", "{f}(na)", 3),
    "float_int": ("{f}(float v) => 4\n{f}(int v) => 1\n", "{f}(na)", 1),
    # A bool is never missing: it is false.
    "bool_number": ("{f}(bool v) => v ? 10 : 11\n{f}(int v) => 1\n", "{f}(na)", 11),
    "list_text": ("{f}(array<float> v) => 5\n{f}(string v) => 2\n", "{f}(na)", 2),
    "line_color": ("{f}(line v) => 6\n{f}(color v) => 3\n", "{f}(na)", 3),
    "line_label": ("{f}(line v) => 6\n{f}(label v) => 7\n", "{f}(na)", 6),
    "list_map": ("{f}(array<float> v) => 5\n{f}(map<string, float> v) => 8\n", "{f}(na)", 5),
    # Numbers rank ahead of the list and of a parameter without a type.
    "four": ("{f}(array<float> v) => 5\n{f}(float v) => 4\n{f}(int v) => 1\n{f}(v) => 0\n",
             "{f}(na)", 1),
    # The same named argument goes to different positions in the definitions.
    "by_name": ("{f}(int n, line v) => 6\n{f}(box v, int n) => 9\n", "{f}(v = na, n = 1)", 6),
    # The receiver settles the method's first parameter, but not its second. TradingView refuses
    # a method that never uses its first parameter (PF-E5087 in docs/PUBLIC_CONTRACT.md), so
    # these two read it.
    "method_argument": ("method {f}(float x, line v) => na(x) ? 0 : 6\n"
                        "method {f}(float x, box v) => na(x) ? 0 : 9\n", "close.{f}(na)", 6),
    # One line of a function that is called with a number and with a text: 13 and 14.
    "in_a_helper": (
        "{f}(int a, bool b) => b ? 12 : 13\n{f}(string a, int b) => na(b) ? 14 : 15\n"
        "{f}_of(x) => {f}(x, na)\n", '{f}_of(1) * 100 + {f}_of("a")', 1314),
}


def test_a_call_means_the_first_definition_that_no_other_is_narrower_than() -> None:
    body = "".join(f"{definitions}{name} = {call}\n".format(f=f"show_{name}")
                   for name, (definitions, call, _meant) in CHOICES.items())
    out = run_emitted_tu(transpile(HEADER + body), _driver(tuple(CHOICES)), opt="-O0",
                         label="which definition a call means")
    assert dict(zip(CHOICES, map(int, out.split()), strict=True)) == {
        name: meant for name, (_definitions, _call, meant) in CHOICES.items()}


# Here the converter doesn't know the type, and the first definition would be a guess.
@pytest.mark.parametrize("body, line, choices", [
    # The first call supplies a type. The next one passes na through the same helper.
    pytest.param(
        "show(string v) => str.length(v)\nshow(color v) => color.r(v)\n"
        'relay(x) => show(x)\nknown = relay("abc")\nresult = relay(na)\n',
        5, "show(string) or show(color)", id="forwarded-scalar"),
    # The collection is known, but none of its elements gives it a type.
    pytest.param(
        "show(array<int> v) => v.size()\nshow(array<float> v) => v.size()\n"
        "result = show(array.from(na))\n",
        5, "show(array<int>) or show(array<float>)", id="unknown-element"),
])
def test_an_unresolved_call_lists_only_its_closest_definitions(body, line, choices):
    with pytest.raises(CompileError) as caught:
        transpile(HEADER + body)
    [refusal] = caught.value.diagnostics
    # Each line number counts the two header lines and points to the call itself.
    assert (refusal.code, refusal.location.line) == ("PF-E5112", line)
    assert f"can mean {choices}:" in refusal.message
