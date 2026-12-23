"""A scope gives a name to one variable.

TradingView refuses the second declaration, in each form below, on the line
of the second one (CE10095). A function's parameters belong to the scope of
its body.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import CompileError, transpile


# Each script, and the line of its second declaration of ``s``.
TWICE = {
    "two_plain_ones": ("int s = 1\nint s = 2\nplot(s)\n", 4),
    "a_persistent_one_and_a_plain_one": ("var int s = 1\nint s = 2\nplot(s)\n", 4),
    "a_parameter_and_a_plain_one": (
        "f(float s) =>\n    float s = 2.0\n    s\nplot(f(close))\n", 4),
    "a_parameter_and_a_persistent_one": (
        "f(float s) =>\n    var float s = 2.0\n    s\nplot(f(close))\n", 4),
    "a_parameter_and_an_element_of_a_tuple": (
        "pair() => [3.0, 4.0]\nf(float s) =>\n    [s, other] = pair()\n    s + other\n"
        "plot(f(close))\n", 5),
}


@pytest.mark.parametrize("name", tuple(TWICE))
def test_the_second_declaration_of_a_name_is_refused(name):
    body, line = TWICE[name]
    with pytest.raises(CompileError) as refused:
        transpile('//@version=6\nstrategy("One name once")\n' + body)
    [found] = refused.value.diagnostics
    assert (found.message, found.location.line) == (
        '"s" is already defined in this scope. Use another name, '
        "or write := to change the value of an existing variable.", line)
