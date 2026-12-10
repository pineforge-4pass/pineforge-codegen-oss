"""A requested helper can read a local copy's history with a scalar formal."""

from pineforge_codegen import transpile
from tests._compile import compile_cpp


def test_integer_copy_history_with_requested_bar_index():
    cpp = transpile("""//@version=6
strategy("Integer copy history")
f(int x) =>
    y = x
    y[1]
out = request.security(syminfo.tickerid, "D", f(bar_index))
plot(out)
""")
    compile_cpp(cpp, label="requested_integer_copy_history")


def test_float_copy_history_with_another_local_call():
    cpp = transpile("""//@version=6
strategy("Float copy history")
f(float x) =>
    y = x
    m = math.max(x, 0.0)
    y[1] + m
out = request.security(syminfo.tickerid, "D", f(close * 2))
plot(out)
""")
    compile_cpp(cpp, label="requested_float_copy_history")
