"""An ``if`` or a ``switch`` has the common type of all its arms, as ``?:`` has.

A whole number beside a decimal makes a decimal, so a choice with a whole
number in one arm keeps the fraction of the others wherever its value stands.
Two objects of one type make that type, so what is chosen has its fields and
its methods.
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
    "name-of-an-element": """if close > open
    1
else
    half = prices.get(0)
""",
    # The third pass leaves 3 / 2.
    "loop": """if close > open
    1
else
    for i = 1 to 3
        i / 2.0
""",
    # The numbers are 1, 2, 1, 2, and between two neighbours lies 1.5.
    "median-of-whole-numbers": """if bar_index < 0
    1
else
    ta.median(bar_index % 2 + 1, 2)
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


# How the variable is declared that takes 1 or the arm, and then 1 more.
# expectation corrected: a whole number of C++ -> a double for the rounded price,
# because 1 more can leave the whole numbers that 53 bits hold. Recorded on
# TradingView: such a sum is rounded as that of two floats.
# expectation corrected: the same for int(na), because a whole number that can be missing is
# held in a double (docs/reference/known-codegen-quirks.md, 9).
_WHOLE = r"int(?:64_t)? x = "
WHOLE_ARMS = {
    "2": _WHOLE, "lots": _WHOLE, "int(na)": r"double x = ", "math.round(close)": r"double x = ",
    "nz(lots, 3)": _WHOLE, "prices.size()": _WHOLE,
}


@pytest.mark.parametrize("arm", WHOLE_ARMS)
def test_a_choice_of_whole_numbers_is_held_as_what_it_can_be(arm):
    cpp = transpile(HEADER + f"x = if close > open\n    1\nelse\n    {arm}\nx := x + 1\nplot(x)\n")
    assert re.search(rf"^\s*{WHOLE_ARMS[arm]}", cpp, re.MULTILINE)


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


# A period of 45 minutes opens with the first of the four bars and with the last one.
@pytest.mark.parametrize("missing", ["int(na)", "na", "unset"])
def test_a_missing_number_beside_a_declared_time_is_missing(missing):
    assert _run(f"""var int unset = na
int opened = time("45")
first = opened == time ? {missing} : opened
second = opened != time ? opened : {missing}
seen = str.tostring(first) + " " + str.tostring(second) + " " + str.tostring((time - first[1]) / 60000)
""") == ["NaN", "NaN", "45"]


OBJECTS = """type Cell
    float v
method kept(Cell this) =>
    var float total = 0.0
    total += this.v
    total
var a = Cell.new(1.5)
var b = Cell.new(2.5)
var aLine = line.new(0, 1.5, 1, 1.5)
var bLine = line.new(0, 2.5, 1, 2.5)
"""

# Each of them gives the first object on the first two bars, then the second.
OBJECT_CHOICES = {
    "?:": "close > open ? {first} : {second}\n",
    "if": """if close > open
    {first}
else
    {second}
""",
    "else-if": """if bar_index == 0
    {first}
else if bar_index == 1
    {first}
else
    {second}
""",
    "switch": """switch
    close > open => {first}
    => {second}
""",
}


@pytest.mark.parametrize("first, second, place, reading, shown", [
    pytest.param("a", "b", "{name} = {choice}", "{name}.v", "2.5", id="field"),
    # Each of the two calls adds up 1.5 + 1.5 + 2.5 + 2.5 = 8 for itself.
    pytest.param("a", "b", "{name} = {choice}"
                 "{name}One = {name}.kept()\n{name}Two = {name}.kept()\n",
                 "{name}One * 100 + {name}Two", "808", id="method"),
    # Two bars add 1 to each object: 1.5 + 2 = 3.5 and 2.5 + 2 = 4.5.
    pytest.param("{name}A", "{name}B",
                 "var {name}A = Cell.new(1.5)\nvar {name}B = Cell.new(2.5)\n"
                 "{name} = {choice}{name}.v += 1\n",
                 "{name}A.v * 100 + {name}B.v", "354.5", id="written-field"),
    # The first bar has no object before it, and a field of a missing object
    # stops the run: tests/fixtures/udt_history_tv, udth_na_field.
    pytest.param("a", "b", "{name} = {choice}", "na({name}[1]) ? 0.0 : ({name}[1]).v", "2.5",
                 id="bar-before"),
    # The first bar closes above its open, so it keeps the first object.
    pytest.param("a", "b", "var {name} = {choice}", "{name}.v", "1.5", id="var"),
    pytest.param("a", "b", "{name} = {choice}if bar_index < 0\n    {name} := a\n",
                 "{name}.v", "2.5", id="written-again"),
    pytest.param("a", "b", "{name}() =>\n    picked = {inner}    picked.v\n",
                 "{name}()", "2.5", id="name-in-a-function"),
    pytest.param("aLine", "bLine", "{name} = {choice}", "{name}.get_y1()", "2.5", id="line"),
])
def test_a_choice_between_two_objects_is_the_chosen_one(first, second, place, reading, shown):
    script, readings = OBJECTS, []
    for number, form in enumerate(OBJECT_CHOICES.values()):
        name = f"x{number}"
        choice = form.format(first=first.format(name=name), second=second.format(name=name))
        script += place.format(
            name=name, choice=choice, inner=indent(choice, "    ").lstrip())
        readings.append(f"str.tostring({reading.format(name=name)})")
    seen = _run(script + "seen = " + ' + " " + '.join(readings) + "\n")
    assert dict(zip(OBJECT_CHOICES, seen, strict=True)) == dict.fromkeys(OBJECT_CHOICES, shown)
