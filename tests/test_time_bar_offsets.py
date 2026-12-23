"""``time()`` / ``time_close()`` reading another bar (a prior item).

Pine v6's ``time(timeframe, bars_back, timeframe_bars_back)``,
``time(timeframe, session, bars_back, timeframe_bars_back)`` and ``time(timeframe,
session, timezone, bars_back, timeframe_bars_back)`` put a bar offset where the
longer form has a string: ``time("", "", -1)`` is the next bar's open,
``time("60", -1)`` the hour holding the next bar, ``time("D", 0, 1)`` the
day before. They were refused ("the engine exposes no other chart bar's
time"; job-2660-pinecoderstasc-tasc-2026-06-one-percent-a-week-adaptive reads
the next bar's weekday). They now lower to the host's ``pine_time_offset``,
which steps the chart's bars and the requested timeframe's as TradingView
does: the engine's ``tests/test_time_bars_back_tapes.cpp`` replays the tapes
of six charts cell by cell; here TradingView's BINANCE:ETHUSDT.P 15 tapes of
both probes (``fixtures/tail_e_tv``) replay end to end. A call whose offsets
are literal 0 reads the current bar through the plain lowering. In a request
the call stands on the requested bar and steps over the request's own bars.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import compile_cpp
from tests._e2e import skip_unless_e2e_env
from tests._tail_e_tapes import (
    BAR_MS, DAY_MS, START_MS, build, engine_rows, feed, mismatches, source, tape_rows,
)
from tests.test_security_helper_arg_history import _assert_completed, _run_requested


HEAD = '//@version=6\nstrategy("time offsets")\n'

OFFSETS = [
    ('time("", "", -1)',
     'pine_time_offset(current_bar_.timestamp, ((-1)), std::string(""), std::string(""), '
     'std::string(""), 0, false)'),
    ('time("60", -1)',
     'pine_time_offset(current_bar_.timestamp, ((-1)), std::string("60"), std::string(""), '
     'std::string(""), 0, false)'),
    ('time("D", 0, 1)',
     'pine_time_offset(current_bar_.timestamp, (0), std::string("D"), std::string(""), '
     'std::string(""), (1), false)'),
    ('time_close("60", bars_back = 2)',
     'pine_time_offset(current_bar_.timestamp, (2), std::string("60"), std::string(""), '
     'std::string(""), 0, true)'),
    ('time("60", timeframe_bars_back = -1)',
     'pine_time_offset(current_bar_.timestamp, 0, std::string("60"), std::string(""), '
     'std::string(""), ((-1)), false)'),
    ('time("D", "0930-1600", "America/New_York", 1, -1)',
     'pine_time_offset(current_bar_.timestamp, (1), std::string("D"), '
     'std::string("0930-1600"), std::string("America/New_York"), ((-1)), false)'),
]


@pytest.mark.parametrize("pine, call", OFFSETS)
def test_offsets_lower_to_the_host(pine, call):
    cpp = transpile(HEAD + f"x = {pine}\n"
                    'if x > 0\n    strategy.entry("L", strategy.long)\n')
    assert call in cpp
    compile_cpp(cpp, label=pine)


def test_zero_offset_and_timezone_forms_compile():
    cpp = transpile(HEAD + 'x = time("D", "", 0)\n'
                    'y = time("D", "0930-1600", "America/New_York")\n'
                    'z = time_close("", 0)\n'
                    'if x > 0 and y > 0 and z > 0\n    strategy.entry("L", strategy.long)\n')
    assert 'std::string("D"), std::string(""), std::string(""), script_tf_' in cpp
    assert 'std::string("0930-1600"), std::string("America/New_York")' in cpp
    # time_close("", 0): the 0 is an offset, never the session.
    assert "pine_time_close(current_bar_.timestamp, std::string(\"\"), std::string(\"\")," in cpp
    assert "pine_time_offset" not in cpp
    compile_cpp(cpp, label="time offset 0")


@pytest.mark.parametrize("pine, call", OFFSETS)
def test_offsets_in_a_request_start_at_the_requested_bar(pine, call):
    cpp = transpile(HEAD + f'x = request.security(syminfo.tickerid, "60", {pine})\n'
                    f'y = request.security("PF:A", "60", {pine})\n'
                    'if x > 0 and y > 0\n    strategy.entry("L", strategy.long)\n')
    own, other = cpp.split("void _eval_security_")[1:]
    assert call.replace("current_bar_.", "bar.") in own
    assert call.replace("current_bar_.", "bar.") in other
    compile_cpp(cpp, label=f"requested {pine}")


# Five hours of a 15-minute chart from midnight on, for a symbol that never
# closes: the hour before and the hour after, not the 15 minutes.
@pytest.mark.parametrize("pine, hours", [
    ('nz(time("", 1), -3600000)', [-1, 0, 1, 2, 3]),  # no hour before the first
    ('time("", -1)', [1, 2, 3, 4, 5]),
    ('time_close("", -1)', [2, 3, 4, 5, 6]),
])
def test_offsets_in_a_request_step_over_its_own_bars(pine, hours):
    cpp = transpile(HEAD + f'x = request.security(syminfo.tickerid, "60", {pine})\nplot(x)\n')
    _assert_completed(_run_requested(cpp)["chart15"], [hour * 3_600_000 for hour in hours])


# time_tradingday without the class-scope helper, which no script gets.
TRADINGDAY_FREE = "pine_time_tradingday(current_bar_.timestamp, syminfo_.session, syminfo_.timezone)"
TRADINGDAY_DEF = "    std::int64_t _pf_time_tradingday_(std::int64_t t) const {"
TRADINGDAY_READ = HEAD + 'x = time_tradingday\nif x > 0\n    strategy.entry("L", strategy.long)\n'


def _tradingday_helper(cpp: str) -> list[str]:
    """The lines of the one helper definition, its signature to its close."""
    lines = cpp.splitlines()
    assert lines.count(TRADINGDAY_DEF) == 1, "no single time_tradingday helper"
    start = lines.index(TRADINGDAY_DEF)
    return lines[start:start + 3]


def test_time_tradingday_reads_one_class_helper():
    cpp = transpile(TRADINGDAY_READ)
    helper = _tradingday_helper(cpp)
    assert helper[1:] == ["        return pine_time_tradingday_calendar(t);", "    }"]
    assert "_pf_time_tradingday_(current_bar_.timestamp)" in cpp
    assert TRADINGDAY_FREE not in cpp


def test_a_script_without_time_tradingday_has_no_helper():
    cpp = transpile(HEAD + 'x = time\nif x > 0\n    strategy.entry("L", strategy.long)\n')
    assert "_pf_time_tradingday_" not in cpp


# The host reads a requested bar in the calendar of the symbol it belongs to.
@pytest.mark.parametrize("symbol", ["syminfo.tickerid", '"PF:A"'],
                         ids=["chart-symbol", "other-symbol"])
def test_time_tradingday_inside_a_security_payload(symbol):
    cpp = transpile(HEAD + f'x = request.security({symbol}, "60", time_tradingday)\n'
                    'if x > 0\n    strategy.entry("L", strategy.long)\n')
    assert "_pf_time_tradingday_(bar.timestamp)" in cpp
    assert TRADINGDAY_FREE.replace("current_bar_.", "bar.") not in cpp


@pytest.mark.parametrize("name", ["te_time_bb_chart", "te_time_bb_tf"])
def test_the_offset_tapes_replay(name, tmp_path):
    engine = skip_unless_e2e_env()
    tape = tape_rows(f"{name}_eth15")
    assert len(tape) == 192
    # One bar past the range, so the last order fills.
    chart = feed(engine, tmp_path, START_MS + 2 * DAY_MS + 2 * BAR_MS)
    rows, _ = engine_rows(engine, build(tmp_path, name, source(name)), chart)
    missed = mismatches(tape, rows)
    assert not missed, f"{len(missed)} of {len(tape)} rows differ:\n" + "\n".join(missed[:5])
