"""Historical comparisons for scripts without shadowed builtin reads.

The fix for issues #491 and #423 gives a script-scope declaration named like a
built-in variable a private spelling only where the built-in would otherwise
answer for it: the script body reads the history of that spelling, or the
name is a price series or ``dayofweek``. The rows include scripts with no such declaration, among
them one that uses ``dayofweek``, ``size`` and ``label`` only as built-ins,
and declarations spelled like a built-in whose reads the base already bound
to the script's variable.

The comparison is with this repository's code generator as of the base commit
(``tests._e2e.reference_codegen``); the test fails, NOT COMPARED, when that
commit is not in the checkout's history.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._checked_ta_cpp import without_nonfinite_float_forms, without_ordered_na_predicate
from tests._e2e import reference_codegen, transpile_json
from tests._legacy_cpp import legacy_tickerid_cpp


# Base commit before the shadowed-builtin separation change.
BASE = "af22f4b7d4db86ffc0d1a78e13ef15167c95552e"

HEADER = '//@version=6\nstrategy("unchanged")\n'

NO_SHADOW = HEADER + (
    "length = input.int(5)\n"
    "plain = close * 2\n"
    "previous = plain[1]\n"
    "clock = hour[1] + minute + bar_index[1] + dayofweek\n"
    "stamp = time[1]\n"
    "prices = close[1] + hl2[2] + volume\n"
    "reader() => plain[2] + high[1]\n"
    "float seen = na\n"
    "if close > open\n"
    "    inner = close - open\n"
    "    seen := inner[1]\n"
    "plot(ta.sma(close, length) + previous + clock + prices + nz(seen) + reader())\n"
)

PLAIN_CALENDAR_NAMES = HEADER + (
    "float second = na\n"
    "minute = 5\n"
    "second := close + minute\n"
    "month = second * 2\n"
    "plot(month)\n"
)

TRACED_HISTORY = HEADER + (
    "hour = bar_index\n"
    "// @pf-trace previous=hour[1]\n"
)

BLOCK_TUPLE = HEADER + (
    "pair(float value) => [value, value + 0.5]\n"
    "observed = 0.0\n"
    "if close > open\n"
    "    [a, second] = pair(close - open)\n"
    "    observed := second\n"
    "s = second\n"
    "plot(observed + s)\n"
)

CALLABLE_LOCAL = HEADER + (
    "f() =>\n"
    "    close = open * 2\n"
    "    close[1]\n"
    "plot(f())\n"
)

# ``dayofweek``, ``size`` and ``label`` as the built-in variable and the
# built-in namespaces only: the script declares none of them.
BUILTINS_ONLY = HEADER + (
    "monday = dayofweek == dayofweek.monday\n"
    'lb = label.new(bar_index, close, "hi", yloc=yloc.abovebar, '
    "color=color.green, style=label.style_label_down)\n"
    "plotshape(close > open, style=shape.triangleup, "
    "location=location.belowbar, size=size.small)\n"
    "plot(monday ? 1 : 0)\n"
)

# The collector reserves a slot even when the enclosing builtin delegates
# the read to the chart. Compare the evaluator separately from its storage.
REQUEST_READS_AN_ORDINARY_VARIABLE = HEADER + (
    "held = math.max(open, low)\n"
    'v = request.security(syminfo.tickerid, "60", nz(held[1]))\n'
    "plot(v)\n"
)


@pytest.fixture(scope="module")
def base():
    tree = reference_codegen(BASE)
    assert tree is not None, f"NOT COMPARED: the base commit {BASE} is unavailable"
    return tree


@pytest.mark.parametrize("source", [
    pytest.param(NO_SHADOW, id="no-builtin-named-declaration"),
    pytest.param(PLAIN_CALENDAR_NAMES, id="calendar-names-without-history"),
    pytest.param(TRACED_HISTORY, id="history-read-by-a-trace-only"),
    pytest.param(BLOCK_TUPLE, id="block-tuple-without-history"),
    pytest.param(CALLABLE_LOCAL, id="function-local"),
    pytest.param(BUILTINS_ONLY, id="dayofweek-size-label-as-builtins-only"),
])
def test_cpp_is_the_base_commits(source, base, tmp_path):
    pine = tmp_path / "strategy.pine"
    pine.write_text(source, encoding="utf-8")
    before = transpile_json(pine, root=base)
    assert before["ok"], before
    assert before["cpp"].strip()
    actual = without_ordered_na_predicate(legacy_tickerid_cpp(transpile(source)))
    assert without_nonfinite_float_forms(actual) == before["cpp"]


def test_requested_builtin_history_preserves_the_chart_read(base, tmp_path):
    pine = tmp_path / "strategy.pine"
    pine.write_text(REQUEST_READS_AN_ORDINARY_VARIABLE, encoding="utf-8")
    before = transpile_json(pine, root=base)
    assert before["ok"] and before["cpp"], before
    cpp = transpile(REQUEST_READS_AN_ORDINARY_VARIABLE)
    assert "Series<double> _sec0_expr_hist_0" in cpp

    def evaluator(unit):
        return unit.split("void _eval_security_0(", 1)[1].split("\n    }\n", 1)[0]

    assert "held[1]" in evaluator(before["cpp"])
    assert evaluator(cpp) == evaluator(before["cpp"])
