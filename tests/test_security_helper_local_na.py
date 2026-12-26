"""``request.security`` helper locals keep ``na`` as the chart's locals do.

The linear helper emitter declared a local of its declaration's C++ type
from the builder's text as is: ``int k = na`` became ``int ... =
na<double>()`` (a NaN narrowed implicitly: undefined, 0 on arm64), and
``int k = math.round(x)`` narrowed a double without asking for na. A local now
takes ``na<T>()`` of its own type, on its declaration and on each ``:=``, and a
whole number that can be missing is a double
(docs/reference/known-codegen-quirks.md, 9). Every earlier build had the defect
in a bare payload's helper.
"""

from __future__ import annotations

import re

from pineforge_codegen import transpile
from tests import _compile as compile_env
from tests._numeric_expected import ROUND_WHOLE, integer_to_double

# The text around a number that goes into a double: na where it is missing.
READ, HANDED_ON = map(re.escape, integer_to_double("\0").split("\0"))


def _eval_bodies(cpp: str) -> str:
    return cpp[cpp.index("void _eval_security_0("):cpp.index("void evaluate_security(")]


def test_na_locals_take_their_own_type():
    # A bool cannot be na in Pine v6; int and string locals remain nullable.
    src = """//@version=6
strategy("helper na locals")
f() =>
    int k = na
    if close > open
        k := 1
    else
        k := na
    nz(k, -1)
g() =>
    string s = na
    if close > open
        s := "up"
    s == "up" ? 1.0 : 0.0
a = request.security(syminfo.tickerid, "60", f())
b = request.security(syminfo.tickerid, "60", g())
plot(a + b)
"""
    cpp = transpile(src)
    body = _eval_bodies(cpp)
    # expectation corrected: int and na<int>() -> double and na<double>(), because k
    # can be missing (docs/reference/known-codegen-quirks.md, 9).
    declared, later = body.split("_k = na<double>();", 1)
    assert re.search(r"double _sec0_f_\d+$", declared), body
    assert re.search(r"_sec0_f_\d+_k = na<double>\(\);", later), body
    assert re.search(r"std::string _sec1_g_\d+_s = na<std::string>\(\);", body), body
    assert "na<int>()" not in body, body
    compile_env.compile_cpp(cpp, label="security-helper-na-locals")


def test_int_locals_narrow_without_losing_na():
    src = """//@version=6
strategy("helper int narrowing")
f() =>
    int k = math.round(close[5] / close[1])
    nz(k, -1)
v = request.security(syminfo.tickerid, "60", f())
plot(v)
"""
    cpp = transpile(src)
    body = _eval_bodies(cpp)
    # expectation corrected: a cast to int64_t -> a double, because the rounded
    # quotient can be missing (docs/reference/known-codegen-quirks.md, 9).
    assert re.search(
        rf"double _sec0_f_\d+_k = {READ}{re.escape(ROUND_WHOLE)}\(.*\){HANDED_ON};", body,
    ), body
    compile_env.compile_cpp(cpp, label="security-helper-int-narrowing")


def test_int_locals_read_from_helper_state_narrow_without_losing_na():
    # A local that takes a count kept from bar to bar takes its na as well.
    src = """//@version=6
strategy("helper state narrowing")
mc(float x) =>
    var int cnt = na
    if x > open and x > close[1]
        cnt := nz(cnt) + 1
    int c2 = cnt
    na(c2) ? -1 : c2
v = request.security(syminfo.tickerid, "60", mc(close))
plot(v)
"""
    cpp = transpile(src)
    body = _eval_bodies(cpp)
    # expectation corrected: a cast to int from a history of whole numbers -> a double
    # from one of doubles, because the count can be missing
    # (docs/reference/known-codegen-quirks.md, 9).
    assert re.search(
        rf'double _sec0_mc_\d+_c2 = {READ}_security_helper_series_\["[^"]+"\]\[0\]{HANDED_ON};',
        body,
    ), body
    compile_env.compile_cpp(cpp, label="security-helper-state-narrowing")
