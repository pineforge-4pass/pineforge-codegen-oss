"""Giving a block variable its parameter's name must not change any bar."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import run_emitted_tu
from tests._series_sma_oracle import column, per_bar_driver, per_bar_rows


_HEADER = '//@version=6\nstrategy("One name inside a function")\n'
_CLOSES = (10, 20, 30, 40, 50, 60)


def _twins(body, members=("total",), *, parameter="x"):
    driver = per_bar_driver(members, closes=_CLOSES)

    def run(inner, other):
        script = _HEADER + body.format(parameter=parameter, inner=inner, other=other)
        output = run_emitted_tu(transpile(script), driver, opt="-O0", label=script)
        return per_bar_rows(output, len(members), bars=len(_CLOSES))

    renamed = run("y", "z")
    shared = run(parameter, parameter)
    assert shared == renamed
    return shared


@pytest.mark.parametrize("parameter", ["value_cs1", "value__ni1"])
def test_a_parameter_and_its_shadow_can_look_like_a_copy_of_another_name(parameter):
    # Both parameters are in use. A private name for the block must be
    # available even when the longer name starts like a copy of `value`.
    _twins("""steps(float {parameter}, float value) =>
    float before = {parameter}[1]
    float kept = na
    if bar_index % 2 == 0
        var float {inner} = 0.0
        {inner} := nz({inner}[1]) + value
        kept := {inner}
    nz(before) + nz(kept)
total = steps(close, 1.0)
otherTotal = steps(open, 10.0)
""", ("total", "otherTotal"), parameter=parameter)


_STEPS = """steps(float x) =>
    float before = x[1]
    float kept = na
    if bar_index % 2 == 0
        var float {inner} = 0.0
        {inner} := nz({inner}[1]) + 1
        kept := {inner}
    nz(before) + nz(kept)
"""
_CALL = """total = steps(close)
if total > 100
    strategy.entry("Long", strategy.long)
"""


def test_parameter_and_block_count_have_separate_histories():
    # The previous close contributes 0, 10, 20, 30, 40, 50. The block runs
    # on bars 0, 2 and 4, adding 1, 2 and 3. On skipped bars kept is na.
    assert column(_twins(_STEPS + _CALL)) == [1, 10, 22, 30, 43, 50]


@pytest.mark.parametrize("storage", ["float", "varip float"])
def test_history_of_a_plain_or_intrabar_variable(storage):
    _twins(_STEPS.replace("var float", storage) + _CALL)


@pytest.mark.parametrize("body", [
    pytest.param("""steps(int x) =>
    int kept = 0
    if bar_index % 2 == 0
        var int {inner} = 0
        {inner} := nz({inner}[1]) + 1
        kept := {inner}
    nz(x[1]) * 10 + kept
total = steps(bar_index)
""", id="int"),
    pytest.param("""steps(bool x) =>
    bool kept = false
    if bar_index % 2 == 0
        var bool {inner} = false
        {inner} := not {inner}[1]
        kept := {inner}
    (x[1] ? 2 : 0) + (kept ? 1 : 0)
total = steps(bar_index % 3 == 0)
""", id="bool"),
    pytest.param("""steps(string x) =>
    string kept = ""
    if bar_index % 2 == 0
        var string {inner} = ""
        {inner} := {inner}[1] == "a" ? "b" : "a"
        kept := {inner}
    (x[1] == "first" ? 10 : 0) + (kept == "a" ? 1 : kept == "b" ? 2 : 0)
total = steps(bar_index < 3 ? "first" : "last")
""", id="string"),
    pytest.param("""steps(color x) =>
    float kept = 0.0
    if bar_index % 2 == 0
        var color {inner} = #010000
        {inner} := {inner}[1] == #020000 ? #030000 : #020000
        kept := color.r({inner})
    nz(color.r(x[1])) + kept
total = steps(bar_index < 3 ? #100000 : #200000)
""", id="color"),
])
def test_each_history_keeps_its_type(body):
    _twins(body)


@pytest.mark.parametrize("block", [
    pytest.param("""    for i = 0 to (bar_index % 2 == 0 ? 0 : int(na))
        float prior = nz(x[1])
        var float {inner} = x
        {inner} := nz({inner}[1], {inner}) + prior
        kept := {inner}
""", id="for"),
    pytest.param("""    bool again = bar_index % 2 == 0
    while again
        again := false
        var float {inner} = nz(x[1], x)
        {inner} := nz({inner}[1], {inner}) + 1
        kept := {inner}
""", id="while"),
    pytest.param("""    switch bar_index % 2
        0 =>
            var float {inner} = x
            {inner} := nz({inner}[1], {inner}) + 1
            kept := {inner}
        => kept := x
""", id="switch"),
])
def test_parameter_before_the_declaration_and_after_the_block(block):
    # The initializer still reads the parameter, even inside the block.
    _twins("steps(float x) =>\n    float kept = na\n" + block
           + "    nz(x[1]) + nz(kept)\n" + _CALL)


def test_two_blocks_keep_their_own_counts():
    _twins("""steps(float x) =>
    float kept = 0.0
    if bar_index % 2 == 0
        var float {inner} = 0.0
        {inner} := nz({inner}[1]) + 1
        kept += {inner}
    if bar_index % 3 == 0
        var float {other} = 0.0
        {other} := nz({other}[1]) + 10
        kept += {other}
    nz(x[1]) + kept
""" + _CALL)


@pytest.mark.parametrize("body", [
    pytest.param(_STEPS.replace("before = x[1]", "before = x"), id="only-block"),
    pytest.param(_STEPS.replace("nz({inner}[1])", "{inner}"), id="only-parameter"),
])
def test_only_one_declaration_needs_history(body):
    _twins(body + _CALL)


def test_reassigned_argument_supplies_the_parameter_history():
    _twins(_STEPS + """float sample = open
sample := close + 1
total = steps(sample)
""")


@pytest.mark.parametrize("inner", ["x", "y"])
def test_a_write_after_the_block_is_a_parameter_write(inner):
    # Pine permits writing the block variable, but not the parameter.
    body = _STEPS.replace("    nz(before)", "    x := kept\n    nz(before)")
    with pytest.raises(CompileError) as caught:
        transpile(_HEADER + body.format(inner=inner) + _CALL)
    (error,) = caught.value.diagnostics
    assert error.code == "PF-E2059"
    assert error.message == "Function parameter 'x' cannot be reassigned."
    assert (error.location.line, error.location.col) == (10, 5)
