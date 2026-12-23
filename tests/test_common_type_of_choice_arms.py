"""An ``if`` or a ``switch`` has the common type of all its arms, as ``?:`` has.

A whole number beside a decimal makes a decimal, so a choice with a whole
number in one arm keeps the fraction of the others wherever its value stands.
"""

from __future__ import annotations

import re
from textwrap import indent

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


HEADER = """//@version=6
strategy("Common type of the arms")
lots = input.int(2, "Lots")
prices = array.from(1.5)
tenfold(v) => v * 10
"""

# The first two bars close above their open and the last two below it.
DRIVER = r"""
#include <iostream>
int main() {
    Bar bars[] = {
        Bar{100.0, 103.0, 97.0, 102.0, 1.0, 1743465600000LL},
        Bar{100.0, 103.0, 97.0, 102.0, 1.0, 1743466500000LL},
        Bar{100.0, 103.0, 97.0, 98.0, 1.0, 1743467400000LL},
        Bar{100.0, 103.0, 97.0, 98.0, 1.0, 1743468300000LL},
    };
    GeneratedStrategy strategy;
    strategy.run(bars, 4, "15", "15");
    if (!strategy.last_error().empty()) return 2;
    std::cout << strategy.seen;
}
"""

# Each of them gives 1.5 on the last two bars.
CHOICES = {
    "if": """if close > open
    1
else
    1.5
""",
    "else-if": """if bar_index == 0
    1
else if bar_index == 1
    2
else
    1.5
""",
    "switch": """switch bar_index
    0 => 1
    1 => 2
    => 1.5
""",
    "switch-without-default": """switch bar_index
    0 => 1
    2 => 1.5
    3 => 1.5
""",
    "whole-number-last": """switch bar_index
    2 => 1.5
    3 => 1.5
    1 => 2
    => 1
""",
    "choice-in-the-last-arm": """if close > open
    1
else
    switch bar_index
        0 => 2
        => 1.5
""",
    "choice-in-the-first-arm": """if close < open
    if bar_index == 0
        1
    else
        1.5
else
    2
""",
    "na-arm": """switch bar_index
    0 => 1
    1 => na
    => 1.5
""",
    "na-arm-first": """if bar_index == 0
    na
else if bar_index == 1
    1
else
    1.5
""",
    "missing-whole-number": """if bar_index == 0
    1
else if bar_index == 1
    int(na)
else
    1.5
""",
    "input": """if close > open
    lots
else
    1.5
""",
    "name-of-the-arm": """if close > open
    1
else
    half = 3.0 / 2.0
    half
""",
    "array-element": """if close > open
    1
else
    prices.get(0)
""",
}


def _run(script: str) -> list[str]:
    return run_emitted_tu(
        transpile(HEADER + script), DRIVER, opt="-O0", label="common type of the arms",
    ).split()


@pytest.mark.parametrize("choice", CHOICES.values(), ids=CHOICES)
def test_the_slot_of_the_choice_is_a_decimal(choice):
    # The second name is written again later, which types it in another way.
    cpp = transpile(
        HEADER + f"x = {choice}y = {choice}if bar_index < 0\n    y := 0\nplot(x + y)\n")
    for name in ("x", "y"):
        assert re.search(rf"^\s*double {name} = ", cpp, re.MULTILINE), name


# What stands before the reading, the reading, and what it shows on the last
# bar for 1.5: ten times 1.5 is 15.
@pytest.mark.parametrize("place, reading, shown", [
    pytest.param("{name} = {choice}", "{name}", "1.5", id="declaration"),
    pytest.param("{name} = {choice}if bar_index < 0\n    {name} := 0\n", "{name}", "1.5",
                 id="written-again"),
    pytest.param("{name} = {choice}", "{name}[1]", "1.5", id="bar-before"),
    pytest.param("{name} = {choice}", "tenfold({name})", "15", id="argument"),
    pytest.param("{name}() =>\n    {inner}", "{name}()", "1.5", id="last-line-of-a-function"),
    pytest.param("{name}() =>\n    picked = {inner}    picked\n", "{name}()", "1.5",
                 id="name-in-a-function"),
    pytest.param("{name}Pair() =>\n    picked = {inner}    [picked, 1]\n"
                 "[{name}, {name}One] = {name}Pair()\n", "{name}", "1.5", id="tuple"),
])
def test_every_choice_keeps_its_fraction(place, reading, shown):
    script, readings = "", []
    for number, choice in enumerate(CHOICES.values()):
        name = f"x{number}"
        script += place.format(
            name=name, choice=choice, inner=indent(choice, "    ").lstrip())
        readings.append(f"str.tostring({reading.format(name=name)})")
    seen = _run(script + "seen = " + ' + " " + '.join(readings) + "\n")
    assert dict(zip(CHOICES, seen, strict=True)) == dict.fromkeys(CHOICES, shown)


@pytest.mark.parametrize("script", [
    # The first bar closes above its open, so it keeps 1.5 for all bars.
    pytest.param("""var kept = if close < open
    1
else
    1.5
seen = str.tostring(kept)
""", id="var"),
    pytest.param("""pick(v) =>
    picked = if close > open
        1
    else
        v
    picked
seen = str.tostring(pick(1.5))
""", id="parameter-without-a-type"),
    pytest.param("""pick(v) => close > open ? 1 : v
seen = str.tostring(pick(1.5))
""", id="parameter-without-a-type-in-a-conditional"),
    pytest.param("""pick(v) =>
    picked = switch
        close > open => 1
        => v
    picked[1]
seen = str.tostring(pick(1.5))
""", id="bar-before-in-a-function"),
    pytest.param("""picked = close > open ? 1 : prices.get(0)
kept = picked
seen = str.tostring(kept)
""", id="element-in-a-conditional"),
    pytest.param("""chosen = if close > open
    1
else
    1.5
asked = request.security(syminfo.tickerid, timeframe.period, chosen)
seen = str.tostring(asked[1])
""", id="request"),
    pytest.param("""pick() =>
    switch
        close > open => 1
        => 1.5
asked = request.security(syminfo.tickerid, timeframe.period, pick())
seen = str.tostring(asked[1])
""", id="function-in-a-request"),
])
def test_a_choice_keeps_its_fraction_in_other_places(script):
    assert _run(script) == ["1.5"]


@pytest.mark.parametrize("arm", [
    "2", "lots", "int(na)", "math.round(close)", "nz(lots, 3)", "prices.size()",
])
def test_whole_numbers_alone_stay_a_whole_number(arm):
    cpp = transpile(HEADER + f"x = if close > open\n    1\nelse\n    {arm}\nx := x + 1\nplot(x)\n")
    assert re.search(r"^\s*int(?:64_t)? x = ", cpp, re.MULTILINE)


def test_no_arm_and_a_missing_whole_number_stay_missing():
    # The last bar meets no case, and it takes the arm of the missing number.
    assert _run("""unmet = switch bar_index
    0 => 1
    1 => 1.5
whole = if close > open
    1
else
    int(na)
seen = (na(unmet) ? "missing" : "number") + " " + (na(whole) ? "missing" : "number")
""") == ["missing", "missing"]
