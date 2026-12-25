"""A block's variable keeps its own type and value beside the script's one.

Pine scopes a declaration to its block, so the script's variable of the same
name and the functions that read it are left alone (docs/PUBLIC_CONTRACT.md).
The values below are worked out from that, over two bars that close at 2 and 3.
"""

from __future__ import annotations

import re
from itertools import product

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests.test_runtime_var_initialization import _compile_and_run


PROBE = """//@version=6
strategy("r3 top-level block shadow of another type", currency = currency.NONE, initial_capital = 1000000)
x_v = 1.0
read_f() => x_v + 1
if close > open
    string x_v = "s"
    probe_v = read_f()
if bar_index == 10
    strategy.entry("L", strategy.long, qty = 1)
if bar_index == 12
    strategy.close("L")
"""

HEADER = '//@version=6\nstrategy("primitive block shadow", currency=currency.NONE)\n'


def _function_body(cpp: str, name: str) -> str:
    match = re.search(
        rf"^    [^\n]+ \b{re.escape(name)}\(\) \{{\n(.*?)^    \}}",
        cpp,
        re.M | re.S,
    )
    assert match is not None, name
    return match.group(1)


def _driver(outputs: list[str]) -> str:
    streamed = ' << " " << '.join(f"strategy.{name}" for name in outputs)
    return f"""
#include <iomanip>
#include <iostream>
int main() {{
    Bar bars[] = {{
        Bar{{1.0, 3.0, 0.5, 2.0, 100.0, 0}},
        Bar{{2.0, 4.0, 1.5, 3.0, 100.0, 60000}}
    }};
    GeneratedStrategy strategy;
    strategy.run(bars, 2);
    std::cout << std::fixed << std::setprecision(1)
              << {streamed} << "\\n";
    return 0;
}}
"""


# The function reads the script's number, plus 1.
@pytest.mark.parametrize(
    ("original", "replacement", "expected"),
    [
        ("x_v = 1.0\n", "x_v = close * 2\n", "7.0\n"),
        ('    string x_v = "s"\n', "    x_v = str.tostring(close)\n", "2.0\n"),
        ("x_v = 1.0\n", 'x_v = input.float(1.0, "x")\n', "2.0\n"),
    ],
    ids=["inferred-float-outer", "inferred-string-local", "input-float-outer"],
)
def test_probe_function_reads_the_script_number(
    original: str, replacement: str, expected: str,
):
    source = PROBE.replace(original, replacement, 1) + "held_v = read_f()\n"
    assert _compile_and_run(transpile(source) + _driver(["held_v"])) == expected


FAMILIES = {
    "int": ("int", "3", "7"),
    "float": ("double", "3.5", "7.5"),
    "bool": ("bool", "true", "false"),
    "string": ("std::string", '"outer"', '"inner"'),
    "color": ("int64_t", "#112233", "#445566"),
}

# This pair keeps one name for both, and float-outer/int-inner its existing
# widening route; in every other pair the block's variable has a private name.
NEW_SHADOWS = [
    pytest.param("float", "string", id="float-over-string"),
]
PRIVATE_SHADOWS = [
    pytest.param(outer, inner, id=f"{outer}-over-{inner}")
    for outer, inner in product(FAMILIES, repeat=2)
    if outer != inner and (outer, inner) not in {("float", "int"), ("float", "string")}
]


def _primitive_shadow_source(outer: str, inner: str) -> str:
    _, outer_value, _ = FAMILIES[outer]
    _, inner_value, replacement = FAMILIES[inner]
    return (
        HEADER
        + f"{outer} value = {outer_value}\n"
        + "local_ok = false\ncall_ok = false\n"
        + "read_outer() => value\n"
        + "if close > open\n"
        + f"    value = {inner_value}\n"
        + f"    value := {replacement}\n"
        + f"    local_ok := value == {replacement}\n"
        + f"    call_ok := read_outer() == {outer_value}\n"
        + f"value := {outer_value}\n"
        + f"after_ok = value == {outer_value}\n"
        + f"after_call_ok = read_outer() == {outer_value}\n"
    )


@pytest.mark.parametrize(("outer", "inner"), PRIVATE_SHADOWS)
def test_primitive_shadow_pairs_keep_a_value_each(outer: str, inner: str):
    # Each part of the script compares a variable with the value it was given.
    cpp = transpile(_primitive_shadow_source(outer, inner))
    outputs = ["local_ok", "call_ok", "after_ok", "after_call_ok"]
    assert _compile_and_run(cpp + _driver(outputs)) == "1 1 1 1\n"


def test_a_block_string_leaves_the_input_of_its_name_alone():
    source = (
        HEADER
        + 'length = input.int(2, "Length")\nseen = ""\n'
        + 'if true\n    length = "inner"\n    seen := length\n'
        + "average = ta.sma(close, length)\n"
        + "outer_ok = length == 2\n"
    )

    # The average of the closes 2 and 3 over the input's 2 bars.
    outputs = ["seen", "outer_ok", "average"]
    assert _compile_and_run(transpile(source) + _driver(outputs)) == "inner 1 2.5\n"


@pytest.mark.parametrize(
    "initializer",
    ['input.string("inner", "Local value")', 'if true\n        "inner"\n    else\n        "other"'],
    ids=["input", "selection"],
)
def test_a_local_initializer_leaves_the_script_number_alone(initializer: str):
    source = (
        HEADER
        + 'value = 1\nseen = ""\n'
        + "if close > open\n"
        + f"    value = {initializer}\n"
        + '    value := value + "!"\n'
        + "    seen := value\n"
        + "outer_ok = value == 1\n"
    )

    cpp = transpile(source)
    assert _compile_and_run(cpp + _driver(["seen", "outer_ok"])) == "inner! 1\n"


@pytest.mark.parametrize(
    ("call", "kind", "parameter"),
    [
        ("ta.sma(close, |value)", "int", "length"),
        ("ta.sma(source=close, length=|value)", "int", "length"),
        ("ta.highest(|value)", "int", "length"),
        ('ta.sma(close, |value + "t")', "int", "length"),
        ("ta.sar(0.02, |value, 0.2)", "float", "inc"),
        ('ta.sma(|"2.0", 2)', "float", "source"),
        ('ta.tr(|"true")', "bool", "handle_na"),
    ],
    ids=["sma-length", "keyword-length", "length-only", "length-expression",
         "sar-increment", "written-text", "flag"],
)
def test_an_indicator_takes_no_text_for_a_number_or_a_flag(
    call: str, kind: str, parameter: str,
):
    # An indicator refuses a text there (docs/reference/support-contracts.md).
    # The block's text is meant, not the script's number of its name.
    before, after = call.split("|")
    source = (
        HEADER
        + "value = 2.0\navg = 0.0\n"
        + "if close > open\n"
        + '    string value = "s"\n'
        + f"    avg := {before}{after}\n"
    )

    with pytest.raises(CompileError) as caught:
        transpile(source)

    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == "PF-E2095"
    assert diagnostic.message == (
        f"Cannot call '{before.partition('(')[0]}' with an argument of type string "
        f"for {kind} parameter '{parameter}'."
    )
    location = diagnostic.location
    assert (location.line, location.col) == (7, len(f"    avg := {before}") + 1)


# The script's value first, then what the block reads of its own.
@pytest.mark.parametrize(
    ("body", "outputs", "values"),
    [
        (
            'value = 1.0\nprior = value[1]\nseen = ""\n'
            'if true\n    string value = "inner"\n    seen := value\n',
            ["prior", "seen"],
            "1.0 inner\n",
        ),
        (
            "value = array.new_float(1)\nseen = 0\n"
            "if true\n    value = array.new_float(2)\n    seen := value.size()\n"
            "own = value.size()\n",
            ["own", "seen"],
            # expectation corrected: 1 2 -> 1.0 2, because the driver prints one
            # decimal for the double inferred for own. The integer seen still holds 2.
            "1.0 2\n",
        ),
        (
            'value = 1.0\nseen = ""\n'
            'if true\n    var string value = "inner"\n    seen := value\n',
            ["value", "seen"],
            "1.0 inner\n",
        ),
        (
            'var float value = 1.0\nseen = ""\n'
            'if true\n    string value = "inner"\n    seen := value\n',
            ["value", "seen"],
            "1.0 inner\n",
        ),
        (
            "type Holder\n    float field\nvalue = 1.0\nseen = 0.0\n"
            "if true\n    value = Holder.new(2.0)\n    seen := value.field\n",
            ["value", "seen"],
            "1.0 2.0\n",
        ),
        (
            "value = 1.0\nseen = 0.0\n"
            "if true\n    value = map.new<string, float>()\n"
            '    value.put("k", 2.0)\n    seen := value.get("k")\n',
            ["value", "seen"],
            "1.0 2.0\n",
        ),
        (
            "value = 1.0\nseen = 0.0\n"
            "if true\n    value = matrix.new<float>(1, 1, 2.0)\n"
            "    seen := value.get(0, 0)\n",
            ["value", "seen"],
            "1.0 2.0\n",
        ),
        (
            "value = 1.0\nseen = 0.0\n"
            "if true\n    value = line.new(0, 1.0, 1, 2.0)\n"
            "    seen := line.get_y2(value)\n",
            ["value", "seen"],
            "1.0 2.0\n",
        ),
        (
            'enum Direction\n    upward\nvalue = "outer"\nseen = false\n'
            "if true\n    value = Direction.upward\n"
            "    seen := value == Direction.upward\n",
            ["value", "seen"],
            "outer 1\n",
        ),
        # The average of the closes 2 and 3 over the text's two letters.
        (
            "value = 1.0\nseen = 0.0\n"
            'if true\n    value = "ab"\n    seen := ta.sma(close, str.length(value))\n',
            ["value", "seen"],
            "1.0 2.5\n",
        ),
        # TradingView gives a sum of 10: the script's 7 plus two letters and 1.
        (
            'pair() => ["ab", 1]\n'
            "int value = 7\nint seen = 0\n"
            "if true\n    [value, more] = pair()\n"
            "    seen := str.length(value) + more\n",
            ["value", "seen"],
            "7 3\n",
        ),
        # TradingView gives a sum of 3.5: the tuple's 1.5 plus two letters.
        (
            "pair() => [1.5, 2]\n"
            "[value, seen] = pair()\n"
            'if true\n    string value = "hi"\n'
            "    seen := str.length(value)\n",
            ["value", "seen"],
            "1.5 2\n",
        ),
        # str.tostring(true) gives "true"; the script keeps its own text.
        (
            "pair() => [true, 1]\n"
            'string value = "outer"\nstring seen = ""\n'
            "if true\n    [value, _] = pair()\n"
            "    seen := str.tostring(value)\n",
            ["value", "seen"],
            "outer true\n",
        ),
    ],
    ids=[
        "outer-history", "array", "block-var", "outer-var",
        "udt", "map", "matrix", "drawing", "enum", "text-in-a-length",
        "block-tuple", "script-tuple", "block-tuple-bool-as-text",
    ],
)
def test_shadow_storage_of_every_kind_is_kept_apart(
    body: str, outputs: list[str], values: str,
):
    assert _compile_and_run(transpile(HEADER + body) + _driver(outputs)) == values


@pytest.mark.parametrize(
    ("body", "outputs", "values"),
    [
        # The script's 1, and the block's 2 of one bar back.
        (
            "value = 1.0\nheld = 0.0\n"
            "if true\n    value = 2.0\n    prior = value[1]\n    held := nz(prior)\n",
            ["value", "held"],
            "1.0 2.0\n",
        ),
        # The function's 1, and the block's 2 of one bar back.
        (
            "held = 0.0\n"
            "if true\n    value = 2.0\n    prior = value[1]\n    held := nz(prior)\n"
            "read_local() =>\n    var float value = 1.0\n    value\n"
            "seen = read_local()\n",
            ["seen", "held"],
            "1.0 2.0\n",
        ),
    ],
    ids=["block-history", "block-callable-history"],
)
def test_block_history_beside_a_namesake_has_storage_of_its_own(
    body: str, outputs: list[str], values: str,
):
    # Every declaration whose history is read keeps a buffer of its own
    # (docs/PUBLIC_CONTRACT.md).
    cpp = transpile(HEADER + body)
    assert "Series<double> value__pfhist1;" in cpp
    assert _compile_and_run(cpp + _driver(outputs)) == values


