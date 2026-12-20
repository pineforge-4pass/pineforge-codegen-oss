"""A script function keeps its argument families despite a builtin namesake."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp, have_compile_env


@pytest.mark.parametrize("check_support", [True, False])
def test_builtin_calls_change_binding_only_after_the_definition(check_support):
    cpp = transpile("""//@version=6
strategy("Visible function")
prior = nz(close, 4.0)
nz(float x) => x + 1.0
after = nz(2.0)
plot(prior + after)
""", check_support=check_support)
    assert "prior = ([&]{ auto _nz_v = " in cpp
    assert "after = pf_user_nz(2.0);" in cpp
    assert "double pf_user_nz(double x)" in cpp


@pytest.mark.parametrize("name", ["nz", "fixnan", "plot", "year", "input"])
def test_script_keywords_and_results_reach_the_declared_function(name):
    cpp = transpile(f"""//@version=6
strategy("Named call")
{name}(float amount) => amount > 1.0
chosen = {name}(amount = 2.0)
""")
    assert f"bool pf_user_{name}(double amount)" in cpp
    assert f"chosen = pf_user_{name}(2.0);" in cpp


def test_builtin_spelling_does_not_allow_a_recursive_definition():
    with pytest.raises(CompileError, match="Function 'nz' cannot call itself"):
        transpile("""//@version=6
strategy("Recursion")
nz(float x) => nz(x)
v = nz(close)
""")


def test_trace_binds_calls_after_the_last_definition():
    cpp = transpile("""//@version=6
strategy("Trace binding")
nz(float x) => x + 1.0
// @pf-trace value=nz(2.0)
""")
    assert "pf_user_nz(2.0)" in cpp


def test_forwarded_calls_reach_the_script_function_with_their_own_types():
    cpp = transpile("""//@version=6
strategy("Forwarded numbers")
second(x) => x + 0.5
relay(y) => second(y)
whole = relay(7)
fraction = relay(2.5)
plot(whole + fraction)
""")
    for index, family, result, argument in (
        (0, "int64_t", "whole", "7"),
        (1, "double", "fraction", "2.5"),
    ):
        wrapper = f"relay_cs{index}"
        helper = f"pf_user_second_cs{index}"
        assert f"{result} = {wrapper}({argument});" in cpp
        signature = f"double {wrapper}({family} y) {{"
        assert signature in cpp
        body = cpp.split(signature, 1)[1].split("\n    }", 1)[0]
        assert f"{helper}(y)" in body, body
        assert "pine_second(" not in body
        assert f"double {helper}({family} x)" in cpp

    if have_compile_env():
        compile_cpp(cpp)
