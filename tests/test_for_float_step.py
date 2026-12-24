"""TradingView loop-step type boundaries and integer-loop controls."""

import re

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import CompileError
from tests import _compile as compile_env
from tests._e2e import reference_codegen, transpile_json
from tests._legacy_cpp import legacy_tickerid_cpp, with_whole_loop_ends, without_loop_watchdog
from tests._for_counter_header_cases import MAIN_COMMIT as LOOP_CPP_REFERENCE
from tests._for_float_step import (
    DIVISION_STARTS, DIVISION_VALUE_STARTS,
    assert_float_step_refused, loop_step_source,
)
from tests._for_fractional_carriers import CARRIER_SOURCES
from tests._numeric_expected import prior_int_widths

# TradingView refuses this form.
COUNTER_DEPENDENT_STEP = """//@version=6
strategy("Counter-dependent float step", initial_capital = 1000000, currency = currency.NONE)
float acc = 0.0
for i = 0 to 4 by (i == 0 ? 1.0 : 2.0)
    acc := acc + i + 1
// 15 if TradingView accepts a float step for the int counter; a refusal otherwise
if bar_index > 6 and bar_index % 7 == 3
    strategy.entry("L", strategy.long, qty = acc)
if bar_index > 6 and bar_index % 7 == 5
    strategy.close("L")
"""

# TradingView refuses this form.
VARIABLE_STEP = """//@version=6
strategy("Loop step reading a variable the body changes", initial_capital = 1000000, currency = currency.NONE)
float stride = 1.0
float acc = 0.0
for i = 0 to 6 by stride
    stride := stride + 1.0
    acc := acc + 1.0
// acc is 7 if the step is read once before the loop (0,1,2,3,4,5,6), 3 if it is read again before every iteration (0,1,3,6)
if bar_index > 6 and bar_index % 7 == 3
    strategy.entry("L", strategy.long, qty = acc)
if bar_index > 6 and bar_index % 7 == 5
    strategy.close("L")
"""

# TradingView refuses a float literal step for an int counter.
FLOAT_LITERAL_STEP = """//@version=6
strategy("Float literal step for an int counter", initial_capital = 1000000, currency = currency.NONE)
float acc = 0.0
for i = 0 to 4 by 1.0
    acc := acc + i + 1
// 15 if TradingView accepts a float literal step for the int counter; a refusal otherwise
if bar_index > 6 and bar_index % 7 == 3
    strategy.entry("L", strategy.long, qty = acc)
if bar_index > 6 and bar_index % 7 == 5
    strategy.close("L")
"""

# TradingView accepts this form with quantity 15.
FLOAT_COUNTER_FLOAT_STEP = """//@version=6
strategy("Float start and float step", initial_capital = 1000000, currency = currency.NONE)
float acc = 0.0
for i = 0.0 to 4.0 by 1.0
    acc := acc + i + 1
// 15 if TradingView accepts a float counter with a float step; a refusal otherwise
if bar_index > 6 and bar_index % 7 == 3
    strategy.entry("L", strategy.long, qty = acc)
if bar_index > 6 and bar_index % 7 == 5
    strategy.close("L")
"""

# TradingView accepts this form with quantity 15.
INT_COUNTER_FLOAT_END = """//@version=6
strategy("Int start, float end, int step", initial_capital = 1000000, currency = currency.NONE)
float acc = 0.0
for i = 0 to 4.0 by 1
    acc := acc + i + 1
// 15 if TradingView accepts a float end bound for the int counter with an int step; a refusal otherwise
if bar_index > 6 and bar_index % 7 == 3
    strategy.entry("L", strategy.long, qty = acc)
if bar_index > 6 and bar_index % 7 == 5
    strategy.close("L")
"""

# TradingView accepts this form with quantity 5.
FRACTIONAL_FLOAT_STEP = """//@version=6
strategy("Fractional float step", initial_capital = 1000000, currency = currency.NONE)
float acc = 0.0
for x = 0.0 to 1.0 by 0.25
    acc := acc + 1.0
if bar_index > 6 and bar_index % 7 == 3
    strategy.entry("L", strategy.long, qty = acc)
if bar_index > 6 and bar_index % 7 == 5
    strategy.close("L")
"""

MEASURED_REFUSALS = (
    pytest.param(COUNTER_DEPENDENT_STEP, 4, 19, 39, id="counter-dependent"),
    pytest.param(VARIABLE_STEP, 5, 19, 25, id="variable"),
    pytest.param(FLOAT_LITERAL_STEP, 4, 19, 22, id="float-literal"),
)

MEASURED_ACCEPTANCES = (
    pytest.param(FLOAT_COUNTER_FLOAT_STEP, id="float-counter-float-step"),
    pytest.param(INT_COUNTER_FLOAT_END, id="int-counter-float-end"),
    pytest.param(FRACTIONAL_FLOAT_STEP, id="fractional-float-step"),
)


def _assert_step_diagnostic(source: str, line: int, col: int, end_col: int) -> None:
    assert_float_step_refused(source, location=(line, col, end_col))


@pytest.mark.parametrize("source,line,col,end_col", MEASURED_REFUSALS)
def test_float_step_is_refused_at_the_step_expression(
    source: str, line: int, col: int, end_col: int,
) -> None:
    _assert_step_diagnostic(source, line, col, end_col)


@pytest.mark.parametrize("source", MEASURED_ACCEPTANCES)
def test_accepted_step_types_do_not_raise_float_step_diagnostic(source: str) -> None:
    assert transpile(source)


def _in_helper(source: str, requested: bool) -> str:
    lines = source.splitlines()
    # Keep the declaration and loop body together in the callable's scope.
    body = lines[2:lines.index("if bar_index > 6 and bar_index % 7 == 3")]
    result = 'request.security(syminfo.tickerid, "60", walk())' if requested else "walk()"
    return (
        "\n".join(lines[:2]) + "\nwalk() =>\n"
        + "\n".join("    " + line for line in body) + "\n    acc\n"
        + f"plot({result})\n"
    )


@pytest.mark.parametrize("requested", [False, True], ids=["function", "security"])
@pytest.mark.parametrize("source,line,col,end_col", MEASURED_REFUSALS)
def test_float_step_is_refused_in_helper_bodies(
    source: str, line: int, col: int, end_col: int, requested: bool,
) -> None:
    _assert_step_diagnostic(_in_helper(source, requested), line + 1, col + 4, end_col + 4)


def _script(body: str, version: int = 6) -> str:
    return (
        f"//@version={version}\n"
        'strategy("Loop step types", currency=currency.NONE)\n' + body
    )


INTEGER_LOOPS = (
    pytest.param(_script(
        "float acc = 0.0\n"
        "for i = 0 to 4 by 1\n"
        "    acc += i + 1\n"
        "plot(acc)\n"
    ), "1", id="int-literal"),
    pytest.param(_script(
        "int stride = 1\n"
        "float acc = 0.0\n"
        "for i = 0 to 6 by stride\n"
        "    stride += 1\n"
        "    acc += i + 1\n"
        "plot(acc)\n"
    ), "stride", id="body-modified-int-variable"),
    pytest.param(_script(
        "float acc = 0.0\n"
        "for i = 0 to 4 by (i == 0 ? 1 : 2)\n"
        "    acc += i + 1\n"
        "plot(acc)\n"
    ), "(i == 0 ? 1 : 2)", id="counter-dependent-int"),
    pytest.param(_script(
        "float acc = 0.0\n"
        "for i = 0 to 4\n"
        "    acc += i + 1\n"
        "plot(acc)\n"
    ), None, id="implicit-step"),
    pytest.param(_script(
        "walk(stride) =>\n"
        "    float acc = 0.0\n"
        "    for i = 0 to 4 by stride\n"
        "        acc += i + 1\n"
        "    acc\n"
        "plot(walk(1))\n"
    ), "stride", id="untyped-step-parameter"),
    pytest.param(_script(
        "stride = int(1.0)\n"
        "float acc = 0.0\n"
        "for i = 0 to 4 by stride\n"
        "    acc += i + 1\n"
        "plot(acc)\n"
    ), "stride", id="inferred-int-cast"),
    pytest.param(_script(
        "stride = math.min(1, 2)\n"
        "float acc = 0.0\n"
        "for i = 0 to 4 by stride\n"
        "    acc += i + 1\n"
        "plot(acc)\n"
    ), "stride", id="inferred-int-overload"),
)


def _assert_integer_loop_translates(source: str, step: str | None) -> None:
    result = transpile_full(source)
    assert result["cpp"]
    assert all(d.code != "PF-E2079" for d in result["diagnostics"])
    if step is not None:
        grouped_source = source.replace(f" by {step}\n", f" by ({step})\n")
        assert grouped_source != source
        grouped_result = transpile_full(grouped_source)
        assert all(d.code != "PF-E2079" for d in grouped_result["diagnostics"])
        assert result["cpp"] == grouped_result["cpp"]


@pytest.mark.parametrize("source,step", INTEGER_LOOPS)
def test_integer_loops_still_translate(
    source: str, step: str | None,
) -> None:
    _assert_integer_loop_translates(source, step)


@pytest.mark.parametrize("step", [
    "int(1.0)", "math.min(1, 2)", "math.max(1, 2)", "math.floor(1.5)",
    "math.round(1.5)", "nz(1)",
])
def test_integer_step_expressions_still_translate(step: str) -> None:
    source = _script(
        "float acc = 0.0\n"
        f"for i = 0 to 4 by {step}\n"
        "    acc += i + 1\n"
        "plot(acc)\n"
    )
    _assert_integer_loop_translates(source, step)


@pytest.mark.parametrize("prefix,start,double_counter", [
    ("", "0.0", True),
    ("", "float(0)", True),
    ("", "4 / 2.0", True),
    ("", "math.max(0, 0.0)", True),
    ("", "math.round(0, 2)", True),
    ("", "(true ? na : 0.0)", True),
    ("first = math.sqrt(0)\n", "first", True),
    ("float first = 0\n", "first", True),
    ("", "0", False),
    ("", "int(0.0)", False),
    ("", "math.max(0, 0)", False),
    ("", "math.round(0)", False),
    ("", "(true ? na : 0)", False),
    ("first = math.min(0, 1)\n", "first", False),
])
def test_float_step_refusal_uses_the_same_counter_family_as_emission(
    prefix, start, double_counter,
):
    # The literal int start with float end and step is measured in
    # tradingview_quantities.json: int_start_float_end_float_step.
    # The other start expressions are derived controls.
    source = _script(
        prefix + "float acc = 0.0\n"
        f"for i = {start} to 1.0 by 0.25\n"
        "    acc += 1\nplot(acc)\n"
    )
    if double_counter:
        cpp = transpile(source)
        assert re.search(r"\bfor \(double i = ", cpp)
    else:
        assert_float_step_refused(source)


@pytest.mark.parametrize("name", sorted(DIVISION_STARTS))
def test_int_division_start_still_refuses_a_float_step(name):
    prefix, start, _family = DIVISION_STARTS[name]
    assert_float_step_refused(loop_step_source(start, prefix=prefix))


@pytest.mark.parametrize("name", sorted(DIVISION_STARTS))
def test_division_start_emits_its_value_family_with_default_step(name):
    prefix, start, family = DIVISION_STARTS[name]
    cpp = transpile(loop_step_source(start, prefix=prefix, step=None))
    assert re.search(rf"\bfor \({family} i = ", cpp), cpp
    other = "int" if family == "double" else "double"
    assert not re.search(rf"\bfor \({other} i = ", cpp), cpp
    for slot in ("start", "end", "step"):
        assert re.search(rf"\b{family} _for_{slot}_\d+ = ", cpp), cpp


@pytest.mark.parametrize("start,end,step", [
    pytest.param("0", "4", "1.0", id="int-literal"),
    pytest.param("1 + 1", "6", "0.5", id="int-addition"),
    pytest.param("4 - 2", "6", "0.5", id="int-subtraction"),
    pytest.param("2 * 1", "6", "0.5", id="int-multiplication"),
    pytest.param("7 % 4", "6", "0.5", id="int-remainder"),
])
def test_integer_start_arithmetic_still_refuses_a_float_step(start, end, step):
    assert_float_step_refused(loop_step_source(start, end=end, step=step))


def _normalize_declared_loop_start(cpp, family):
    # Only the declaration's initializer may differ. In particular, do not
    # match an end refresh in the for header or stop at an inline lambda's ';'.
    cpp, count = re.subn(
        rf"(?m)^(\s*{family} _for_start_\d+ = )[^\n]*(;\n)",
        r"\1<start>\2", cpp,
    )
    assert count == 1, cpp
    return cpp


@pytest.mark.parametrize("name", [
    name for name, row in sorted(DIVISION_VALUE_STARTS.items()) if row[-1] == "double"
])
def test_division_start_without_step_matches_a_float_start(name):
    prefix, start, end, twin, twin_end, family = DIVISION_VALUE_STARTS[name]
    assert end == twin_end
    sources = [
        loop_step_source(start, prefix=prefix, end=end, step=None),
        loop_step_source(twin, prefix=prefix, end=twin_end, step=None),
    ]
    normalized = []
    for source in sources:
        cpp = transpile(source)
        assert re.search(rf"\bfor \({family} i = ", cpp), cpp
        for slot in ("start", "end", "step"):
            assert re.search(rf"\b{family} _for_{slot}_\d+ = ", cpp), cpp
        # All other C++ bytes, including the end, step and body,
        # must match the twin whose Pine source differs only in the start.
        normalized.append(_normalize_declared_loop_start(cpp, family))
    assert normalized[0] == normalized[1]


@pytest.mark.parametrize("start,twin", [
    pytest.param("4 / 2", "2", id="four-over-two"),
    pytest.param("8 / 4", "2", id="eight-over-four"),
    pytest.param("-4 / 2", "-2", id="negative-four-over-two"),
])
def test_proved_integral_division_matches_an_int_start(start, twin, tmp_path):
    reference = reference_codegen(LOOP_CPP_REFERENCE)
    assert reference is not None, "Required loop C++ reference unavailable; restore git history."
    headers = []
    for first in (start, twin):
        source = loop_step_source(first, step=None)
        cpp = transpile(source)
        assert re.search(r"\bfor \(int i = ", cpp), cpp
        for slot in ("start", "end", "step"):
            assert re.search(rf"\bint _for_{slot}_\d+ = ", cpp), cpp
        # Division already emits an na-preserving cast and guards where a
        # literal does not. Preserve every byte of BOTH frozen outputs.
        pine = tmp_path / "strategy.pine"
        pine.write_text(source, encoding="utf-8")
        before = transpile_json(pine, root=reference)
        assert before["ok"], before["diagnostics"]
        assert legacy_tickerid_cpp(without_loop_watchdog(cpp)) == before["cpp"]
        end = re.search(r"(?m)^ *int _for_end_\d+ = (.+);$", cpp)
        step = re.search(r"(?m)^ *int _for_step_\d+ = (.+);$", cpp)
        body = re.search(r"(?m)^ *for \(int i = [^\n]+\{\n(?P<body>.*?)^ *}", cpp, re.S)
        assert end and step and body, cpp
        headers.append((end[1], step[1], body["body"]))
    assert headers[0] == headers[1]


@pytest.mark.parametrize("prefix,start", [
    pytest.param("", "5 / 2", id="five-over-two"),
    pytest.param("", "4 / 3", id="four-over-three"),
    pytest.param("n = input.int(5)\n", "n / 2", id="input"),
    pytest.param("n = 5 + bar_index % 2\n", "n / 2", id="series"),
    pytest.param("", "4 / 0", id="zero-divisor"),
])
def test_unproved_division_uses_double_headers(prefix, start):
    cpp = transpile(loop_step_source(start, prefix=prefix, step=None))
    assert re.search(r"\bfor \(double i = ", cpp), cpp
    assert not re.search(r"\bfor \(int i = ", cpp), cpp
    for slot in ("start", "end", "step"):
        assert re.search(rf"\bdouble _for_{slot}_\d+ = ", cpp), cpp
    assert_float_step_refused(loop_step_source(start, prefix=prefix))


# Whole numbers 32 bits may not hold: a loop that starts at one counts in 64.
# Recorded on TradingView: a whole number has 64 bits. By the start: the C++ of
# the operand that is widened before it is used, if there is one.
# expectation corrected: 64 bits -> 32 for the rounded half of a setting, because it is half of
# a number of 32 bits. Its loop ends at 6 and goes by one, so the step behind the last pass is
# 5 or 7.
_STARTS_OF_64_BITS = {"n * 2": ("n",)}


@pytest.mark.parametrize("prefix,start,end", [
    pytest.param("", "2", "6", id="int-literal"),
    pytest.param("", "1 + 1", "6", id="int-addition"),
    pytest.param("", "2 * 1", "6", id="int-multiplication"),
    pytest.param("", "7 % 4", "6", id="int-remainder"),
    pytest.param("", "0", "7 / 2", id="division-only-in-end"),
    pytest.param("n = input.int(5)\n", "int(n / 2)", "6", id="explicit-int-division"),
    pytest.param("n = input.int(5)\n", "math.floor(n / 2)", "6", id="floor-division"),
    pytest.param("n = input.int(5)\n", "math.round(n / 2)", "6", id="round-division"),
    pytest.param("n = input.int(5)\n", "n % 2", "6", id="input-remainder"),
    pytest.param("n = input.int(5)\n", "n * 2", "12", id="input-product"),
    pytest.param("a = array.from(1, 2, 3, 4, 5)\n", "0", "array.size(a) / 2",
                 id="array-size-division-only-in-end"),
])
def test_integer_counter_keeps_frozen_cpp(prefix, start, end, tmp_path):
    source = loop_step_source(start, prefix=prefix, end=end, step=None)
    # expectation corrected: an end with a fraction isn't cut any more. Recorded on
    # TradingView: 4 / 2 to 0.5 counts 2 and 1.
    cpp = with_whole_loop_ends(transpile(source))
    if start in _STARTS_OF_64_BITS:
        cpp = prior_int_widths(cpp, *_STARTS_OF_64_BITS[start],
                               names=("i", *(rf"_for_{slot}_\d+" for slot in ("start", "end", "step"))))
    assert re.search(r"\bfor \(int i = ", cpp), cpp
    for slot in ("start", "end", "step"):
        assert re.search(rf"\bint _for_{slot}_\d+ = ", cpp), cpp
    # The header and body still match the reference outside the watchdog.
    reference = reference_codegen(LOOP_CPP_REFERENCE)
    assert reference is not None, "Required loop C++ reference unavailable; restore git history."
    pine = tmp_path / "strategy.pine"
    pine.write_text(source, encoding="utf-8")
    before = transpile_json(pine, root=reference)
    assert before["ok"], before["diagnostics"]
    assert legacy_tickerid_cpp(without_loop_watchdog(cpp)) == before["cpp"]


@pytest.mark.parametrize("name", sorted(DIVISION_VALUE_STARTS))
def test_division_start_preserves_its_twins_counter_values(name):
    prefix, start, end, twin, twin_end, _family = DIVISION_VALUE_STARTS[name]
    driver = r'''
#include <cassert>
#include <iostream>
int main() {
    Bar bars[] = {
        {10.0, 10.0, 10.0, 10.0, 1.0, 60000},
        {10.0, 10.0, 10.0, 10.0, 1.0, 120000},
    };
    GeneratedStrategy first_bar, second_bar;
    first_bar.run(bars, 1, "1", "1");
    second_bar.run(bars, 2, "1", "1");
    assert(first_bar.last_error().empty());
    assert(second_bar.last_error().empty());
    std::cout << first_bar.acc << "," << second_bar.acc;
}
'''
    # This is a differential control. The actual per-entry quantity oracle is
    # the recorded TradingView export in test_e2e_for_counter_headers.
    outputs = [
        compile_env.run_emitted_tu(
            transpile(loop_step_source(first, prefix=prefix, end=last, step=None)),
            driver, opt="-O2", label=name + suffix,
        )
        for suffix, first, last in (("", start, end), ("_twin", twin, twin_end))
    ]
    assert outputs[0] == outputs[1]


@pytest.mark.parametrize("name", sorted(CARRIER_SOURCES))
def test_fractional_carrier_keeps_its_current_counter_family(name):
    # A double counter alone cannot establish value parity: the native rows of
    # the same loops catch a fraction lost before the loop starts. A function's
    # parameter hands one on, too: helper_param is recorded as 10.5.
    cpp = transpile(CARRIER_SOURCES[name])
    assert re.findall(r"\bfor \((\w+) i = _for_start_\d+;", cpp) == ["double"]
    for slot in ("start", "end", "step"):
        assert re.findall(rf"\b(\w+) _for_{slot}_\d+ = ", cpp) == ["double"]


def _called_loop(
    call: str, *, head: str = "measure(first)", before: str = "", lines: str = "",
    after: str = "", start: str = "first", step: str = "0.25",
) -> str:
    return _script(
        f"{before}{head} =>\n"
        "    float acc = 0.0\n"
        f"{lines}"
        f"    for i = {start} to 1.0 by {step}\n"
        "        acc += 1.0\n"
        "    acc\n"
        f"{after}"
        f"plot({call})\n"
    )


# expectation corrected: a call that gives the start an int was taken. TradingView types a
# function without types for each of its calls and refuses this one at the step
# (helper_int_argument_float_step in tradingview_quantities.json, CE10106).
@pytest.mark.parametrize("source", [
    pytest.param(_called_loop("measure(0)"), id="int"),
    # An int divided by an int is an int to the check, as in DIVISION_STARTS.
    pytest.param(_called_loop("measure(4 / 2)"), id="int-division"),
    pytest.param(_called_loop("measure(0.0) + measure(0)"), id="beside-a-float"),
    pytest.param(_called_loop("measure(0)", lines="    begin = first + 1\n", start="begin"),
                 id="through-a-local"),
    pytest.param(_called_loop("outer(0)", after="outer(value) => measure(value)\n"),
                 id="through-another-function"),
    pytest.param(_called_loop("measure(0.25)", start="0", step="first"), id="step-of-the-call"),
    # A method has to read its first parameter.
    pytest.param(_called_loop("close.measure(0)", head="method measure(float this, first)",
                              lines="    price = this\n"), id="method"),
])
def test_a_call_that_gives_the_start_an_int_forbids_a_float_step(source):
    assert_float_step_refused(source)


@pytest.mark.parametrize("source", [
    pytest.param(_called_loop("measure(0.0)"), id="float"),
    pytest.param(_called_loop("measure(4 / 2.0)"), id="float-division"),
    pytest.param(_called_loop("outer(0.0)", after="outer(value) => measure(value)\n"),
                 id="through-another-function"),
    # The int goes to ``measure`` and not to the parameter of the same name.
    pytest.param(_called_loop("measure(0)", before="whole(first) => first\n",
                              start="whole(0.0)"), id="namesake-in-another-function"),
    # No recording refuses the call in a body that never runs.
    pytest.param(_called_loop("measure(0.0)", after="unused() => measure(0)\n"),
                 id="beside-an-uncalled-function"),
])
def test_a_call_that_gives_the_start_a_float_keeps_the_step(source):
    cpp = transpile(source)
    assert re.search(r"\bfor \(double i = ", cpp)


# A version-5 loop header does not see its own counter, so only the variable
# step (which does not read the counter) is a valid version-5 source.
@pytest.mark.parametrize("source", [VARIABLE_STEP])
def test_float_steps_in_v5_library_bodies_still_translate(source: str) -> None:
    helper = _in_helper(source, requested=False).splitlines()
    library = "\n".join([
        "//@version=5",
        'library("LoopSteps")',
        "export walk() =>",
        *helper[3:-1],
    ]) + "\n"
    caller = _script(
        "import examples/LoopSteps/1 as steps\n"
        "plot(steps.walk())\n"
    )
    result = transpile_full(caller, libraries={"examples/LoopSteps/1": library})
    assert result["cpp"]
    assert all(d.code != "PF-E2079" for d in result["diagnostics"])


@pytest.mark.parametrize("source", [COUNTER_DEPENDENT_STEP, VARIABLE_STEP])
def test_top_level_v5_keeps_its_existing_version_diagnostic(source: str) -> None:
    # TradingView's "To Pine Script version 6", Introduction: convert v5 first.
    with pytest.raises(CompileError) as caught:
        transpile(source.replace("//@version=6", "//@version=5"))
    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == "PF-E2102"
    assert diagnostic.message == "PineForge supports Pine Script v6 only (found //@version=5)."
    assert diagnostic.hint == (
        "Open the script in TradingView's Pine Editor. "
        'In the "Manage script" menu (three dots), choose "Convert code to v6".'
    )
