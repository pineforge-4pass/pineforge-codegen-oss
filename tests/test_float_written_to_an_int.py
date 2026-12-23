"""A variable of the type int takes no float.

TradingView refuses the write (CE10173). Recorded: ``n = 5`` with ``n *= 0.5``,
``n += 0.5`` and ``n -= 0.5``, ``n = 7`` with ``n %= 2.5``, and an int that is
given a choice of 1 and 1.5. The types decide, not the numbers: ``n / 2`` is an
int there and is taken, whatever it holds.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import CompileError, transpile


HEADER = '//@version=6\nstrategy("A float for an int")\n'

# Each script, and the line that writes the float.
REFUSED = {
    "times": ("n = 5\nn *= 0.5\nplot(n)\n", 4),
    "plus": ("n = 5\nn += 0.5\nplot(n)\n", 4),
    "minus": ("n = 5\nn -= 0.5\nplot(n)\n", 4),
    "modulo": ("n = 7\nn %= 2.5\nplot(n)\n", 4),
    "a_decimal": ("int n = 5\nn := 5.7\nplot(n)\n", 4),
    "a_choice_of_1_and_1_5": (
        "int n = 5\nn := close > open ? 1 : 1.5\nplot(n)\n", 4),
    "a_half_of_a_price": ("int n = 5\nn := close / 2\nplot(n)\n", 4),
    "a_variable_of_a_function": (
        "f(float x) =>\n    var int n = 5\n    n := x\n    n\nplot(f(close))\n", 5),
    # TradingView names float for what math.sqrt() and float() give, for an int too.
    "a_root": ("n = 5\nn := math.sqrt(n)\nplot(n)\n", 4),
    "a_cast": ("int n = 5\nn := float(n)\nplot(n)\n", 4),
    # A field and a function of the script have the type that they are written with.
    "a_field": (
        "type Held\n    float price\nheld = Held.new(1.5)\nn = 5\nn := held.price\nplot(n)\n", 7),
    "a_function_of_the_script": ("twice(v) => v * 2.0\nn = 5\nn := twice(1)\nplot(n)\n", 5),
}

# A value that is an int by its type, or whose type the script's own words do
# not tell. Version 1.16.0 takes these scripts.
TAKEN = {
    "a_counter_that_starts_at_a_half": (
        "n = 0\nfor i = bar_index / 2 to bar_index\n    n := i\nplot(n)\n"),
    "a_number_of_the_symbol": "int n = 0\nn := syminfo.pricescale\nplot(n)\n",
}


@pytest.mark.parametrize("name", tuple(REFUSED))
def test_a_float_is_not_written_to_an_int(name):
    body, line = REFUSED[name]
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + body)
    [found] = refused.value.diagnostics
    # Only a decimal that stands in the script itself is a literal.
    written = "literal float" if name == "a_decimal" else "float"
    assert (found.code, found.message, found.location.line) == (
        "PF-E2107",
        f'Cannot assign a value of the "{written}" type to the "n" variable. '
        'The variable is declared with the "int" type. Use a value such as int(x).', line)


@pytest.mark.parametrize("name", tuple(TAKEN))
def test_a_value_that_can_be_an_int_is_taken(name):
    assert transpile(HEADER + TAKEN[name])
