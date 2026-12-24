"""``for`` and ``while`` loops in a ``request.security`` helper (a prior item).

A multi-statement helper with control flow was refused ("request.security
does not support multi-statement helpers with control flow"): the TMO shape
of hary349veo3-tmo-dual-timeframe-strategy-hary -- a helper scoring the
requested close against its last n opens in a ``for`` loop, smoothing the
score through a helper whose if/else chain picks the TA call -- never
transpiled. The linear helper lowering now runs the loop on the requested
bar: the counter is a local, ``o[i]`` reads the requested bar's open ``i``
requested bars back, ``for`` keeps Pine's direction, step and ``to`` refresh,
and ``while`` / ``break`` / ``continue`` lower as themselves. A loop's body can
hold a TA call, a TA variable, a ``var``, a local read with history and a call of
a function with such state (``tests/test_requested_loop_state.py``). A loop with
state in its header, with a ``varip`` or over the values of an array runs as a
line of the script (``tests/test_requested_statements.py``).

TradingView's tapes of ``te_sec_loop_helper`` (the hour with lookahead off
and on, the chart's own 15 minutes, a ``while`` loop that breaks) and
``te_sec_loop_ltf`` (5 and 3 minutes, under the chart) spell every value on
every bar (``fixtures/tail_e_tv``). They replay without any run flag.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._e2e import skip_unless_e2e_env
from tests._tail_e_tapes import (
    BAR_MS, DAY_MS, START_MS, aux_1m_feed, build, engine_rows, feed, mismatches, source,
    tape_rows,
)
from tests.test_security_helper_arg_history import _assert_completed, _run_requested

END_MS = START_MS + 7 * DAY_MS + BAR_MS


def test_the_loop_helper_lowers_in_the_requested_context():
    cpp = transpile(source("te_sec_loop_helper"))
    evaluator = cpp[cpp.index("void _eval_security_0("):cpp.index("void _eval_security_1(")]
    assert "for (int _sec0_tally_" in evaluator
    assert "_sec0_hist_open[_hidx - 1]" in evaluator
    streak = cpp[cpp.index("void _eval_security_3("):cpp.index("void evaluate_security(")]
    assert "while (" in streak and "break;" in streak


def test_the_hour_and_chart_timeframe_tape_replays(tmp_path):
    engine = skip_unless_e2e_env()
    tape = tape_rows("te_sec_loop_helper_eth15")
    assert len(tape) == 672
    chart = feed(engine, tmp_path, END_MS)
    workdir = build(tmp_path, "loop", source("te_sec_loop_helper"))
    rows, _ = engine_rows(engine, workdir, chart)
    missed = mismatches(tape, rows)
    assert not missed, f"{len(missed)} of {len(tape)} rows differ:\n" + "\n".join(missed[:5])


def test_the_lower_timeframe_tape_replays(tmp_path):
    engine = skip_unless_e2e_env()
    tape = tape_rows("te_sec_loop_ltf_eth15")
    assert len(tape) == 672
    chart = feed(engine, tmp_path, END_MS)
    aux = aux_1m_feed(engine, tmp_path, END_MS)
    workdir = build(tmp_path, "ltf", source("te_sec_loop_ltf"))
    lower = dict(input_tf="15", script_tf="15", aux_security_ohlcv_csv=aux,
                 aux_security_input_tf="1")
    rows, _ = engine_rows(engine, workdir, chart, **lower)
    missed = mismatches(tape, rows)
    assert not missed, f"{len(missed)} of {len(tape)} rows differ:\n" + "\n".join(missed[:5])


HELPER = '''//@version=6
strategy("loops with state")
g(float v) => v * 2
f(float c, int n) =>
    s = 0.0
    for {rounds}
{body}
    s
x = request.security(syminfo.tickerid, "60", f(close, 3))
if x > 0
    strategy.entry("L", strategy.long)
'''


# The hours close at 3, 6, 9, 12 and 15.
@pytest.mark.parametrize("rounds, body, values", [
    # The averages are none, none, 6, 9 and 12: 4, 4, 10, 13 and 16 rounds.
    ("i = 0 to n + int(nz(ta.sma(c, 3)))", "        s := s + c", (12, 24, 90, 156, 240)),
    # Twice the close and 4 more: 10, 16, 22, 28 and 34 rounds.
    ("i = 0 to n + int(g(c))", "        s := s + c", (30, 96, 198, 336, 510)),
    # Four rounds an hour go on counting: 1 + 2 + 3 + 4, 5 + 6 + 7 + 8 and so on.
    ("i = 0 to n", "        varip float k = 0.0\n        k += 1.0\n        s := s + k",
     (10, 26, 42, 58, 74)),
    ("v in array.from(1.0, 2.0)", "        s := s + v", (3, 3, 3, 3, 3)),
])
def test_a_loop_runs_on_the_requested_bar_whatever_it_holds(rounds, body, values):
    src = HELPER.replace("{rounds}", rounds).replace("{body}", body)
    _assert_completed(_run_requested(transpile(src))["chart15"], values)


def test_a_loop_reads_the_script_variable_not_a_parameter_of_its_caller():
    script = '''//@version=6
strategy("a script variable read below a parameter of its name")
src = close
inner() =>
    s = 0.0
    for i = 0 to 2
        s += src
    s
outer(src) => inner() + src
x = request.security(syminfo.tickerid, "60", outer(ta.sma(close, 3)))
if x > 0
    strategy.entry("L", strategy.long)
'''
    # Three times the hour's close, and the average of the last three closes.
    values = (float("nan"), float("nan"), 33, 45, 57)
    _assert_completed(_run_requested(transpile(script))["chart15"], values)
