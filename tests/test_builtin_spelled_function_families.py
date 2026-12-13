"""A script function keeps its argument families despite a builtin namesake."""

from pineforge_codegen import transpile
from tests._compile import compile_cpp, have_compile_env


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
        helper = f"second_cs{index}"
        assert f"{result} = {wrapper}({argument});" in cpp
        signature = f"double {wrapper}({family} y) {{"
        assert signature in cpp
        body = cpp.split(signature, 1)[1].split("\n    }", 1)[0]
        assert f"{helper}(y)" in body, body
        assert "pine_second(" not in body
        assert f"double {helper}({family} x)" in cpp

    if have_compile_env():
        compile_cpp(cpp)
