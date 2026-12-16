import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError


PRELUDE = '//@version=6\nstrategy("Math members")\n'


def _assert_uncalled_function_refused(read):
    with pytest.raises(CompileError) as caught:
        transpile(PRELUDE + f"x = {read}\n")
    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == "PF-E5036"
    assert diagnostic.args == {"name": read}


def test_uncalled_math_abs_is_refused():
    _assert_uncalled_function_refused("math.abs")


def test_uncalled_math_max_is_refused():
    _assert_uncalled_function_refused("math.max")


def test_uncalled_math_min_is_refused():
    _assert_uncalled_function_refused("math.min")


def test_math_pi_is_a_value():
    assert "M_PI" in transpile(PRELUDE + "x = math.pi\n")


def test_math_max_call_succeeds():
    assert "std::max(" in transpile(PRELUDE + "x = math.max(1, 2)\n")
