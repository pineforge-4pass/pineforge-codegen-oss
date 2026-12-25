"""TA state a ``request.security`` multi-statement helper reaches: computed
once per requested bar, where the evaluator can compute it.

A multi-statement helper computes its own TA sites where it is inlined, and
the prepass marked every TA site it reached that way -- a global's too
(``s = ta.sma(close, 5)`` read in the body). The evaluator's prologue then
skipped the global's site, so each read computed it again, feeding the
series twice per requested bar when the payload read it twice; a stateful
math reducer (``math.sum``) that was skipped fell through to the scalar
``math.*`` lowering and read ``0.0 /* unsupported: math.sum */``. A global's
TA site is now left to the prologue, and a reducer the prologue did not
compute is computed where the helper is inlined, as any TA site.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from tests import _compile as compile_env
from tests.test_request_inside_request import DRIVER, TAPE


def _eval_bodies(cpp: str) -> str:
    return cpp[cpp.index("void _eval_security_0("):cpp.index("void evaluate_security(")]


def test_a_global_ta_a_helper_reads_is_computed_once():
    src = """//@version=6
strategy("global TA through a helper")
s = ta.sma(close, 5)
g() =>
    y = close * 0 + s
    y
v = request.security(syminfo.tickerid, "60", g() + s)
plot(v)
"""
    cpp = transpile(src)
    body = _eval_bodies(cpp)
    member = re.search(r"auto _secval_\w+ = security_series_slot_is_new\(0\) \? (\w+)\.compute", body)
    assert member, body
    assert body.count(f"{member.group(1)}.compute(") == 1, body
    compile_env.compile_cpp(cpp, label="security-global-ta-once")


# The bars of the shared driver: twelve quarters of an hour, and the k-th one closes at k. So the
# hours close at 4, 8 and 12. TradingView works a request out on the bars that it asks for, behind
# the lines above it, each of them once.
@pytest.mark.parametrize("line, asked, reads", [
    # The sum of the closes: 4, 12 and 24. A price stands beside the call, since a request that asks
    # for the call alone gives the chart's own value (tests/test_requested_objects.py).
    pytest.param("level := ta.cum(close)", "reads() + close * 0",
                 "na na na 4 4 4 4 12 12 12 12 24", id="a line"),
    pytest.param("level := ta.cum(close)", "before()", "na na na na na na na 4 4 4 4 12",
                 id="a line, and its past"),
    # Only the second and the third hour close above 4: 0, 8 and 20.
    pytest.param("if close > 4\n    level := ta.cum(close)", "reads() + close * 0",
                 "na na na 0 0 0 0 8 8 8 8 20", id="a block"),
    # The function has two calls with other arguments: three times the sum.
    pytest.param("level := ta.cum(close)", "times(1) + times(2)",
                 "na na na 12 12 12 12 36 36 36 36 72", id="two calls"),
])
def test_an_indicator_that_a_line_writes_takes_one_step_for_a_function(line, asked, reads):
    cpp = transpile(f"""//@version=6
strategy("a variable of an indicator through a function")
float level = 0.0
reads() => level
before() => level[1]
times(float n) => level * n
{line}
v = request.security(syminfo.tickerid, "60", {asked})
""" + TAPE)
    assert _eval_bodies(cpp).count("_sec0__ta_cum_1.compute(") == 1, _eval_bodies(cpp)
    assert compile_env.run_emitted_tu(
        cpp, DRIVER, opt="-O0", label="security-written-ta-once").split() == reads.split()


def test_a_math_reducer_in_a_helper_is_computed_not_zero():
    src = """//@version=6
strategy("math.sum in a helper")
ms = math.sum(close, 5)
g() =>
    y = ms + 1
    y
h() =>
    z = math.sum(close, 3) + 1
    z
v = request.security(syminfo.tickerid, "60", g() + h())
plot(v)
"""
    cpp = transpile(src)
    body = _eval_bodies(cpp)
    assert "unsupported: math.sum" not in body, body
    assert len(re.findall(r"_ta_sum_\d+\w*\.(?:compute|recompute)\(bar\.close\)", body)) >= 2, body
    compile_env.compile_cpp(cpp, label="security-math-sum-helper")
