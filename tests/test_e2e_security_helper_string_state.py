"""String state in ``request.security`` helpers and string payloads.

``var string state = "Neutral"`` in a helper was refused ("request.security
helper-local var state currently supports only int, float, and bool
values"): helper state lives in ``_security_helper_series_``, a map of
``Series<double>``. A string ``var`` (or a string local read with history)
now lives in a second map, ``_security_helper_series_str_`` of
``Series<std::string>``, declared only when a payload's helper holds one, with
the same new-slot push and recompute rollback. A payload of string type was a
``double`` result the chart then compared with a string literal; the analyzer
now types it ``string`` and the result member is a ``std::string`` holding
``na`` (empty) until the first requested value.

TradingView's tape of ``sec2_var_string`` (``fixtures/security2_tv``): a
string state machine whose ``if`` conditions guard ``ta.crossover`` behind a
lazy ``and``, on 60 and 240 minutes and on the chart; the 240-minute state
reads empty until the first 4-hour bar completes. Every exit Signal
matches.
"""

from __future__ import annotations

from pineforge_codegen import transpile
from tests._e2e import Build, execute_all, ok, skip_unless_e2e_env
from tests._made_chart import (
    BARS, close, closing_texts, engine_or_skip, high, low, open_, write_chart,
)
from tests._security_tapes import START_MS, mismatches, replay, source, tape_exits


def test_helper_string_state_matches_the_tape(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("security2_var_string")
    tape = tape_exits("sec2_var_string")
    exits = replay(engine, base, {"probe": Build(source("sec2_var_string"))})
    assert len(tape) == 265
    # The 4-hour state is empty until the first 4-hour bar has closed.
    for closed, text in tape.items():
        assert (text.split("|")[1] == "") is (closed < START_MS + 4 * 3_600_000), closed
    missed = mismatches(tape, exits["probe"])
    assert not missed, "\n".join(missed[:10])
    print(f"helper string state: {len(tape)} of {len(tape)} exit Signals equal "
          "TradingView's")


def _states(length: int) -> list[str]:
    """The state behind each bar that takes ``length`` made bars. A close that crosses the open of
    the last falling bar says Bullish, and one that crosses the open of the last rising bar says
    Bearish. A bar inside the one before it moves neither open."""
    states, state = [], "Neutral"
    fell = rose = None  # the two opens, as they stood when the bar began
    last = None  # the close of the last bar and its two opens, its high and its low
    for first in range(0, BARS - length + 1, length):
        bars = range(first, first + length)
        opened, closed = open_(first), close(bars[-1])
        top, bottom = max(map(high, bars)), min(map(low, bars))
        if last is not None:
            last_close, last_fell, last_rose, *_ = last
            if last_fell is not None and last_close <= last_fell and closed > fell:
                state = "Bullish"
            if last_rose is not None and last_close >= last_rose and closed < rose:
                state = "Bearish"
        inside = last is not None and top < last[3] and bottom > last[4]
        last = closed, fell, rose, top, bottom
        if closed < opened and not inside:
            fell = opened
        if closed > opened and not inside:
            rose = opened
        states.append(state)
    return states


def test_helper_string_state_on_made_prices(tmp_path):
    """The same script, held to its state machine with no tape. Each request gives the state of its
    last bar that has closed. The first five hours are left out: in them the comparison behind the
    guard runs for the first time in the hourly request, and what the last close is for it then is
    not this test's question."""
    engine = engine_or_skip()
    chart = write_chart(tmp_path / "chart.csv")
    ok(execute_all(engine, chart, tmp_path, {"probe": Build(source("sec2_var_string"))}), "probe")
    hours, four_hours, quarters = _states(4), _states(16), _states(1)
    said = closing_texts(engine, tmp_path / "probe", chart)
    assert {bar: text for bar, text in said.items() if bar > 20} == {
        bar: f"{hours[(bar + 1) // 4 - 1]}|{four_hours[(bar + 1) // 16 - 1]}|{quarters[bar]}"
        for bar in range(21, BARS - 1, 2)}


def test_string_state_lives_in_the_string_series_map():
    cpp = transpile(source("sec2_var_string"))
    assert ("std::unordered_map<std::string, Series<std::string>> "
            "_security_helper_series_str_;") in cpp
    assert "std::string _req_sec_0 = na<std::string>();" in cpp
    clear = cpp[cpp.index("void clear_security(int sec_id)"):]
    assert "_req_sec_0 = na<std::string>();" in clear
    assert "std::string s60 = " in cpp
    # A script without string helper state keeps its members unchanged.
    plain = transpile(source("sec2_var_ctx"))
    assert "_security_helper_series_str_" not in plain


def test_string_na_reaches_string_state():
    src = """//@version=6
strategy("string na")
f() =>
    var string st = ""
    if close > open
        st := "up"
    else
        st := na
    st
v = request.security(syminfo.tickerid, "60", f())
if v == "up"
    strategy.entry("L", strategy.long)
"""
    cpp = transpile(src)
    assert '_security_helper_series_str_["' in cpp and ".update(na<std::string>());" in cpp
    from tests import _compile as compile_env
    compile_env.compile_cpp(cpp, label="security-helper-string-na")


def test_string_literals_are_not_renamed_after_helper_locals():
    src = """//@version=6
strategy("literal beside local")
f() =>
    bull = close > open
    bull ? "bull" : "bear"
x = request.security(syminfo.tickerid, "60", f())
if x == "bull"
    strategy.entry("L", strategy.long)
"""
    body = transpile(src)
    assert '(std::string("bull")) : (std::string("bear"))' in body
