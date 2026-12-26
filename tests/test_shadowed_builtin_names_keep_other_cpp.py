"""Scripts outside the shadowed built-in name fix keep their C++ byte for byte.

The fix for issues #491 and #423 gives a script-scope declaration named like a
built-in variable a private spelling only where the built-in would otherwise
answer for it: the script body reads the history of that spelling, or the
name is a price series or ``dayofweek``. Every other script must emit the C++
the base commit emitted. The rows are scripts with no such declaration, among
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
from tests._numeric_expected import (
    integer_to_double, require_numeric_hunk, without_missing_questions, without_missing_reads,
)


# Base commit before the shadowed-builtin separation change.
BASE = "af22f4b7d4db86ffc0d1a78e13ef15167c95552e"

HEADER = '//@version=6\nstrategy("unchanged")\n'

# The block's variable is read without history: the C++ of that history has
# changed since the base (tests/test_variable_history_by_bars.py).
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
    "    seen := inner\n"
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
    cpp = transpile(source)
    # expectation corrected: 64 bits -> a double for clock, because a sum with earlier
    # values can be missing. The base has a double there, too.
    if source == TRACED_HISTORY:
        # expectation corrected: the earlier value as it lies in memory -> as a number that
        # can be missing, because a trace recorded a missing one as -2147483648. Every read
        # of an earlier value makes it a double (docs/reference/known-codegen-quirks.md, 9).
        cpp = require_numeric_hunk(
            cpp, "(double)(hour[1])", f"(double)(({integer_to_double('hour[1]')}))")
    expected = before["cpp"]
    if source == NO_SHADOW:
        # expectation corrected: 64 bits -> a double for stamp, because the time of an earlier
        # bar can be missing; and a sum with such a value no longer asks for it (the same page).
        cpp = without_missing_reads(cpp, 3)  # hour[1], bar_index[1] and time[1]
        cpp = require_numeric_hunk(cpp, "int64_t stamp = 0;", "double stamp = 0.0;")
        cpp = require_numeric_hunk(cpp, "this->stamp = 0;", "this->stamp = 0.0;")
        expected = without_missing_questions(expected)
    actual = without_ordered_na_predicate(legacy_tickerid_cpp(cpp))
    assert without_nonfinite_float_forms(actual) == expected
