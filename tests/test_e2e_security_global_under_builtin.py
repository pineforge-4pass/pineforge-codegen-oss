"""A global read under a builtin call in a request.security payload is
evaluated on the requested bar.

TradingView evaluates a payload's globals in the requested context, wherever
they sit: ``nz(s)`` reads the requested bar's ``s`` as the bare payload
``s`` does. PineForge's builder inlines a bare global on the requested bar,
but a builtin call it does not lower itself (``nz``) went to the expression
visitor, which read the global's chart member: silently the chart's value
(a pre-existing defect), and beside a user call
the builder inlined (``nz(s) + nz(f())``) the evaluator fell back to the
chart for both. The visitor now hands the global and its history back to
the builder. ``nz(s[1])`` reads the previous completed requested value.

TradingView's tape of ``fixtures/open_items_tv/sec_global_builtin``
(BINANCE:ETHUSDT.P 15, 265 closes) spells ``nz(s)``, ``nz(g)``
with ``g`` a ta.sma, ``nz(s, -1) + 1``, ``math.max(nz(s), 0)``,
``nz(s) + nz(f())`` and the bare ``s`` on every close; the replay compares
all 265.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile, transpile_full
from tests._compile import run_emitted_tu
from tests._e2e import Build, skip_unless_e2e_env
from tests._security_tapes import mismatches, replay
from tests._series_sma_oracle import per_bar_driver, per_bar_rows
from tests._tv_tapes import FIXTURES, exits_by_time


def test_the_global_under_builtin_tape_replays(tmp_path):
    engine = skip_unless_e2e_env()
    name = "sec_global_builtin"
    engine_exits = replay(engine, tmp_path, {
        name: Build((FIXTURES / f"{name}.pine").read_text())})[name]
    tape = exits_by_time(name)
    assert len(tape) == 265
    missed = mismatches(tape, engine_exits)
    assert not missed, f"{len(missed)} of {len(tape)}: {missed[:3]}"


HEAD = ('//@version=6\nstrategy("global under builtin", overlay = true)\n'
        "s = close - open\ng = ta.sma(close, 3)\n")


def _payload(expr: str) -> tuple[str, list[str]]:
    result = transpile_full(
        HEAD + f'v = request.security(syminfo.tickerid, "60", {expr})\n'
        "if v > 0\n    strategy.entry(\"L\", strategy.long)\n")
    cpp = result["cpp"]
    body = cpp[cpp.index("void _eval_security_0"):]
    body = body[:body.index("\n    }\n")]
    return body, [d.message for d in result["diagnostics"] if "request.security" in d.message]


@pytest.mark.parametrize("expr", ["nz(s)", "nz(g)", "nz(s, -1.0) + 1"])
def test_a_global_under_a_builtin_reads_the_requested_bar(expr):
    body, warnings = _payload(expr)
    assert "bar.close" in body
    assert "(s)" not in body and "(g)" not in body
    assert warnings == []


@pytest.mark.parametrize("name,previous", [
    # TradingView reading e2d057c3, recorded 12-14: s[1] reads the previous requested hour's close minus open.
    pytest.param("s", "_sec0_expr_hist_0[_hidx - 1]", id="s"),
    # TradingView reading e2d057c3, recorded 12-14: g[1] reads the previous requested hour's three-bar SMA.
    pytest.param("g", "_sec0__ta_sma_1_hist[0]", id="g"),
])
def test_a_globals_history_under_a_builtin_reads_the_previous_requested_bar(name, previous):
    body, warnings = _payload(f"nz({name}[1])")
    assert previous in body and f"{name}[1]" not in body, body
    assert warnings == []


# Variables that hold one value for the whole run. The first requested bar comes before the script's
# own lines have run once, and each of the requests gives 10 on it.
ONE_VALUE = """\
//@version=6
strategy("One value for the whole run under a builtin")
start = input.int(5)
lim = start * 2
again = lim
share = lim / 4
above = start > 3
steps = syminfo.mintick > 0 ? 10 : 20
own() => nz(close[1], lim)
"""
OF_ONE_VALUE = {
    "bare": "lim",
    "filling": "nz(close[1], lim)",
    "greatest": "math.max(lim, 0)",
    "of_another": "nz(again)",
    "with_a_fraction": "nz(share) * 4",
    "choosing": "nz(above ? 10 : close)",
    "as_a_text": 'str.tostring(lim) == "10" ? 10 : 0',
    "of_the_symbol": "nz(steps)",
    "in_a_function": "own()",
    "in_an_indicator": "ta.sma(math.max(lim, 0), 1)",
    "beside_the_chart": "math.max(barstate.islast ? 1 : 0, lim)",
    "an_input_there": "math.max(barstate.islast ? 1 : 0, start) * 2",
}


def test_a_variable_with_one_value_has_it_on_the_first_requested_bar():
    requests = "".join(
        f"{name} = request.security(syminfo.tickerid, timeframe.period, {read}, "
        "lookahead = barmerge.lookahead_on)\n" for name, read in OF_ONE_VALUE.items())
    closes = (20, 21, 22)
    out = run_emitted_tu(
        transpile(ONE_VALUE + requests),
        per_bar_driver(OF_ONE_VALUE, closes=closes, minutes=15),
        opt="-O0", label="one value for the whole run under a builtin")
    first = per_bar_rows(out, len(OF_ONE_VALUE), bars=len(closes))[0]
    assert dict(zip(OF_ONE_VALUE, first)) == dict.fromkeys(OF_ONE_VALUE, 10)


# Variables made of a word of the timeframe. The chart has bars of 15 minutes and the requests ask
# for 60: each of the requests gives 60, and none the chart's 15.
TIMEFRAME = """\
//@version=6
strategy("The timeframe under a builtin")
whole = timeframe.multiplier
minutes = timeframe.multiplier * 1.0
later = minutes + 1
hourly = timeframe.multiplier == 60
seconds = timeframe.in_seconds()
own(x) => nz(x)
"""
OF_THE_TIMEFRAME = {
    "bare": "minutes",
    "filled": "nz(minutes)",
    "filled_whole": "nz(whole)",
    "filling": "nz(close < 0 ? close : na, minutes)",
    "of_another": "nz(later) - 1",
    "in_an_arm": "nz(close > 0 ? minutes : na)",
    "cut": "int(minutes)",
    "made_a_float": "float(whole)",
    "as_a_text": 'str.tostring(whole) == "60" ? 60 : 0',
    "a_yes_as_a_text": 'str.tostring(hourly) == "true" ? 60 : 0',
    "of_the_hour_before": "nz(minutes[1])",
    "handed_on": "own(minutes)",
    "in_seconds": "nz(seconds) / 60",
    "beside_the_chart": "math.max(barstate.islast ? 1 : 0, minutes)",
}


def test_a_variable_of_the_timeframe_under_a_builtin_is_the_requests():
    requests = "".join(
        f'{name} = request.security(syminfo.tickerid, "60", {read})\n'
        for name, read in OF_THE_TIMEFRAME.items())
    # Two hours end with the eighth bar.
    closes = tuple(range(10, 19))
    out = run_emitted_tu(
        transpile(TIMEFRAME + requests),
        per_bar_driver(OF_THE_TIMEFRAME, closes=closes, minutes=15),
        opt="-O0", label="the timeframe under a builtin")
    values = per_bar_rows(out, len(OF_THE_TIMEFRAME), bars=len(closes))[-1]
    assert dict(zip(OF_THE_TIMEFRAME, values)) == dict.fromkeys(OF_THE_TIMEFRAME, 60)
