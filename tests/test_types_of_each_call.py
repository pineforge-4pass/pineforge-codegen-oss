"""A call of a function has the types of its own arguments, whoever makes it.

TradingView compiles a function without parameter types once for each mixture
of argument types (its recording: ``fixtures/silent2_tv/cgs2_untyped_params``).
What reaches it through another function, through a local or by a default
counts as well as what a script writes in the call.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_common_type_of_choice_arms import DRIVER


HEADER = """//@version=6
strategy("Types of each call")
type Holder
    float v
"""

# Helpers, two calls and what these show. The last bar opens at 100 and closes
# at 98.
CALLS = {
    "through_a_function": (
        "{passed}(y) => {shown}(y)\n", "{shown}(5)", "{passed}(2.5)", "5,2.5"),
    "through_a_local": (
        "{passed}(y) =>\n    kept = y\n    {shown}(kept)\n",
        "{shown}(5)", "{passed}(2.5)", "5,2.5"),
    # 5 / 2 is 2.5 for whole numbers too.
    "with_a_quotient": (
        "{passed}(y) => {shown}(y / 2)\n", "{shown}(5)", "{passed}(5)", "5,2.5"),
    "with_a_condition": (
        "{passed}(y) => {shown}(y)\n", "{shown}(5)", "{passed}(close < open)", "5,true"),
    "by_a_default": (
        "{passed}(x, y = 2.5) => str.tostring(y)\n",
        "{passed}(1, 2)", "{passed}(1)", "2,2.5"),
    # Recorded on TradingView: a whole number has no room for the last digit of
    # 9007199254740993 either, so it isn't greater than the one before it.
    "with_a_large_number": (
        "{passed}(x) => str.tostring(x > 9007199254740992)\n",
        "{passed}(2.5)", "{passed}(9007199254740993)", "false,false"),
    # Both arms give the same, and 128 paths lead to the first helper.
    "on_many_paths": (
        "{passed}0(x) => {shown}(x)\n" + "".join(
            f"{{passed}}{k}(x) => close > 0 ? {{passed}}{k - 1}(x) : {{passed}}{k - 1}(x)\n"
            for k in range(1, 8)),
        "{passed}7(true)", "{passed}7(2.5)", "true,2.5"),
}


def _run(script: str) -> list[str]:
    return run_emitted_tu(
        transpile(HEADER + script), DRIVER, opt="-O0", label="types of each call",
    ).split()


def test_each_call_hands_on_its_own_types():
    script, readings = "", []
    for name, (helpers, first, second, _shown) in CALLS.items():
        names = {"shown": f"shown_{name}", "passed": f"passed_{name}"}
        script += ("{shown}(x) => str.tostring(x)\n" + helpers).format(**names)
        readings.append(f'{first} + "," + {second}'.format(**names))
    seen = _run(script + "seen = " + ' + " " + '.join(readings) + "\n")
    assert dict(zip(CALLS, seen, strict=True)) == {
        name: shown for name, (*_calls, shown) in CALLS.items()}


@pytest.mark.parametrize("calls", [
    pytest.param("held = same(Holder.new(1.5))\nnumber = same(2.5)\n", id="object-first"),
    pytest.param("number = same(2.5)\nheld = same(Holder.new(1.5))\n", id="number-first"),
])
def test_an_object_and_a_number_go_through_one_function(calls):
    assert _run("same(x) => x\n" + calls
                + 'seen = str.tostring(held.v) + " " + str.tostring(number)\n',
                ) == ["1.5", "2.5"]


@pytest.mark.parametrize("body", [
    # The average keeps a value, so the function has a copy for each path.
    pytest.param("    average = ta.sma(close, 1)\n    array.from(x, x)\n", id="with-a-state"),
    pytest.param("    array.from(x, x)\n", id="without-a-state"),
    pytest.param("    made = array.from(x, x)\n    made\n", id="by-its-name"),
    # The first element alone has a written type.
    pytest.param("    array.from(int(x * 2), 0 * x)\n", id="beside-a-whole-number"),
])
def test_a_list_made_of_the_arguments_has_one_type_in_and_out(body):
    # 1 + 1 and 1.5 + 1.5; int(1 * 2) + 0 and int(1.5 * 2) + 0.
    assert _run(f"""listed(x) =>
{body}total(y) => str.tostring(array.sum(listed(y)))
kept = listed(1)
seen = total(1) + " " + total(1.5) + " " + str.tostring(array.sum(kept))
""") == ["2", "3", "2"]


@pytest.mark.parametrize("body, counts, decimals", [
    pytest.param("    x = list.last()\n    x + 1\n", "9", "3.5", id="an-element"),
    pytest.param("    x = list.first()\n    y = list.last()\n    x * 10 + y\n",
                 "48", "37.5", id="two-elements"),
    pytest.param("    s = 0.0\n    for v in list\n        s += v\n    s\n",
                 "12", "6", id="a-loop"),
    pytest.param("    y = list.copy()\n    y.push(y.first())\n    y.sum()\n",
                 "16", "9.5", id="a-copy"),
])
def test_decimals_keep_their_fraction_after_a_list_the_script_counts_in(body, counts, decimals):
    # Four bars make 4 and 8 of the counted list, whose numbers have 64 bits.
    assert _run(f"""of_a_list(list) =>
{body}var counted = array.new<int>(2, 0)
counted.set(0, counted.get(0) + 1)
counted.set(1, counted.get(1) + 2)
a = of_a_list(counted)
b = of_a_list(counted.copy())
c = of_a_list(array.from(3.5, 2.5))
seen = str.tostring(a) + " " + str.tostring(b) + " " + str.tostring(c)
""") == [counts, counts, decimals]
