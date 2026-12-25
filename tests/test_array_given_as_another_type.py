"""A script function takes an array of the type it is written with, and no other.

In C++ the two are different types and neither becomes the other, so a program
that handed one over as the other never compiled. The refusal names both types
and the place. The two widths of a whole number are one type.
"""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError

HEADER = '//@version=6\nstrategy("Array of another type")\n'


@pytest.mark.parametrize("written, value, given", (
    pytest.param("float", "array.from(1, 2)", "int", id="whole-numbers-for-decimals"),
    pytest.param("int", "array.from(1.5)", "float", id="decimals-for-whole-numbers"),
    pytest.param("string", "array.from(1.5)", "float", id="decimals-for-texts"),
    pytest.param("bool", 'array.from("a")', "string", id="texts-for-flags"),
))
@pytest.mark.parametrize("definition, call, function, column", (
    pytest.param("measure(array<{written}> values) => values.size()\n", "measure(held)",
                 "measure", 13, id="function"),
    pytest.param("method beside(float this, array<{written}> values) => this + values.size()\n",
                 "close.beside(held)", "beside", 18, id="method"),
))
def test_an_array_of_another_type_is_refused(
        written, value, given, definition, call, function, column):
    source = HEADER + definition.format(written=written) + f"held = {value}\nx = {call}\nplot(x)\n"
    with pytest.raises(CompileError) as refused:
        transpile(source)
    [error] = [d for d in refused.value.diagnostics if d.code == "PF-E2095"]
    assert error.args == {
        "function_name": function, "name": "values",
        "argument_type": f"array<{given}>", "parameter_type": f"array<{written}>",
    }
    assert (error.location.line, error.location.col) == (5, column)


@pytest.mark.parametrize("written, value", (
    ("float", "array.from(1.5, 2)"), ("int", "array.from(1, 2)"), ("int", "array.from(time, 2)"),
    ("string", 'array.from("a")'), ("color", "array.from(color.red)"),
))
def test_an_array_of_the_written_type_is_taken(written, value):
    assert transpile(HEADER + f"measure(array<{written}> values) => values.size()\n"
                     f"held = {value}\nx = measure(held)\nplot(x)\n")
