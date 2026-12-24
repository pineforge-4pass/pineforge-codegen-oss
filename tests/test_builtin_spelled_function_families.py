"""A script function keeps its argument families despite a builtin namesake."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp, have_compile_env, run_emitted_tu
from tests.test_function_overload_resolution import HEADER, _driver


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


@pytest.mark.parametrize("name", ["nz", "fixnan", "plot", "year", "input", "barssince"])
def test_script_keywords_and_results_reach_the_declared_function(name):
    cpp = transpile(f"""//@version=6
strategy("Named call")
{name}(float amount) => amount > 1.0
chosen = {name}(amount = 2.0)
""")
    assert f"bool pf_user_{name}(double amount)" in cpp
    assert f"chosen = pf_user_{name}(2.0);" in cpp


@pytest.mark.parametrize("body, expected", [
    # TradingView takes both calls in one script. The built-in one gives the close, 12.5.
    pytest.param("built = nz(close)\nown = nz(\"abcd\")\n", "12.5 4\n", id="another-type"),
    # No bar is before the first one, so the replacement stands.
    pytest.param("built = nz(close[1], 3.5)\nown = nz(\"abcd\")\n", "3.5 4\n", id="more-arguments"),
    # One line means the one or the other, as its function is called.
    pytest.param("size(v) => nz(v)\nbuilt = size(close)\nown = size(\"abc\")\n", "12.5 3\n",
                 id="both-from-one-line"),
])
def test_a_call_that_the_script_function_does_not_take_is_the_builtin_one(body, expected):
    cpp = transpile(HEADER + "nz(string s) => str.length(s)\n" + body)
    assert run_emitted_tu(
        cpp, _driver(("built", "own")), opt="-O0", label="own and built-in function",
    ) == expected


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


def test_each_forwarded_call_reaches_a_body_of_the_script_function():
    cpp = transpile("""//@version=6
strategy("Forwarded numbers")
second(x) => x + 0.5
relay(y) => second(y)
whole = relay(7)
fraction = relay(2.5)
plot(whole + fraction)
""")
    # expectation corrected: int64_t -> double for both parameters where 7 is handed on,
    # because one parameter has one kind of number, and 2.5 has a fraction
    # (docs/reference/known-codegen-quirks.md, 9). Each call still has a body of its own.
    for index, result, argument in ((0, "whole", "7"), (1, "fraction", "2.5")):
        wrapper = f"relay_cs{index}"
        helper = f"pf_user_second_cs{index}"
        assert f"{result} = {wrapper}({argument});" in cpp
        signature = f"double {wrapper}(double y) {{"
        assert signature in cpp
        body = cpp.split(signature, 1)[1].split("\n    }", 1)[0]
        assert f"{helper}(y)" in body, body
        assert "pine_second(" not in body
        assert f"double {helper}(double x)" in cpp

    if have_compile_env():
        compile_cpp(cpp)
