"""The past of a word of the clock in a request is the requested bars'.

``hour[1]`` in the expression of ``request.security`` is the hour of the
requested bar before, as ``close[1]`` is its close: written in the request
itself, held in a variable, read in a function, given to one, or under a
built-in call. TradingView's recordings show it for the flags of the session,
which are words of the read bar too (``test_e2e_session_history.py``).
"""

from __future__ import annotations

from math import nan

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.tables import CURRENT_BAR_BUILTINS, SECURITY_BAR_FIELDS
from tests.test_security_helper_arg_history import _assert_completed, _run_requested
from tests.test_security_helper_local_var import _eval_body

# Five hours from midnight UTC in quarters: ``hour`` is 0 to 4. Where an hour ends,
# the chart's own ``hour[1]`` is that hour again: 0, 1, 2, 3 and 4.
ROWS = {
    "itself": ("", "hour[1]", (nan, 0, 1, 2, 3)),
    "of_a_variable": ("h = hour\n", "h[1]", (nan, 0, 1, 2, 3)),
    "held_in_a_variable": ("past = hour[1]\n", "past", (nan, 0, 1, 2, 3)),
    "in_a_function": ("f() => hour[1]\n", "f()", (nan, 0, 1, 2, 3)),
    "given_to_a_function": ("f(x) => x[1]\n", "f(hour)", (nan, 0, 1, 2, 3)),
    "under_a_built_in": ("", "nz(hour[1], -1)", (-1, 0, 1, 2, 3)),
    "in_a_line_that_writes": (
        "var int g = 0\ng := nz(hour[1], -1)\n", "g", (-1, 0, 1, 2, 3)),
    # All five hours belong to the day that began at 0 ms.
    "the_trading_day": ("", "time_tradingday[1]", (nan, 0, 0, 0, 0)),
    # What stands beside the read is the chart's. No hour ends on the chart's first
    # bar, so that part is 0.
    "beside_the_chart": (
        "", "nz(hour[1] + (barstate.isfirst ? 100 : 0), -1)", (-1, 0, 1, 2, 3)),
    # Here the function stays on the chart as well, and counts 0 times.
    "beside_a_function_on_the_chart": (
        "f(x) => x + 1\n",
        "0 * nz(f(close)) + nz(hour[1] + (barstate.isfirst ? 100 : 0), -1)",
        (-1, 0, 1, 2, 3)),
    # The past counts the hours, read or not.
    "on_every_other_hour": ("", "hour % 2 == 1 ? hour[1] : -1", (-1, 0, -1, 2, -1)),
    "behind_an_and": (
        "f() => hour == 3 and hour[1] == 2\n", "f() ? 1 : 0", (0, 0, 0, 1, 0)),
    # In a function it is what the call before saw, and an hour without a call keeps
    # that, as recorded on a chart (``test_function_reads_are_tradingviews``). The
    # call at 1 is the first. At 3 both reads give 1, and 1 + 1 = 2.
    "in_a_function_called_on_every_other_hour": (
        "f() => hour[1] + hour[2]\n", "hour % 2 == 1 ? f() : -1", (-1, nan, -1, 2, -1)),
}


def _script(definitions: str, expression: str) -> str:
    return ('//@version=6\nstrategy("The past of a word of the clock")\n' + definitions
            + f'row = request.security(syminfo.tickerid, "60", {expression})\nplot(row)\n')


@pytest.mark.parametrize("name", list(ROWS))
def test_the_past_is_the_requested_bars(name):
    definitions, expression, values = ROWS[name]
    cpp = transpile(_script(definitions, expression))
    _assert_completed(_run_requested(cpp)["chart15"], list(values))


@pytest.mark.parametrize("word", sorted(set(CURRENT_BAR_BUILTINS) - SECURITY_BAR_FIELDS))
def test_every_word_keeps_a_past_of_its_own_in_the_request(word):
    """Needs no engine: the evaluator reads its own history, not the chart's."""
    body = _eval_body(transpile(_script("", f"{word}[1]")), 0, None)
    assert "_sec0_expr_hist_0[" in body and f"{word}[" not in body
