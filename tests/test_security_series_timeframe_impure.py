"""Register the periods selected by separate draws on the chart bar."""

import re

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.codegen import CodeGen


HEADER = '//@version=6\nstrategy("Selected timeframe", currency = currency.NONE)\n'
DRAW = "math.random() > 0.5"


def registrations(cpp):
    return re.findall(r"^\s*register_security_eval\((.*)\);$", cpp, re.MULTILINE)


def parts(condition):
    return (f'tf1 = {condition} ? "1" : "2"\n'
            f'tf2 = {condition} ? "5" : "0"\n')


def request(timeframe, setup="", *, symbol="syminfo.tickerid", header=HEADER):
    # On the synthetic chart AAA:XXX, syminfo.tickerid names the chart itself.
    return (header + setup + f'value = request.security({symbol}, {timeframe}, close)\n'
            'if value > close\n    strategy.entry("Sample", strategy.long)\n')


@pytest.mark.parametrize("setup,timeframe", (
    pytest.param(parts(DRAW), "tf1 + tf2", id="named"),
    pytest.param("", f'({DRAW} ? "1" : "2") + ({DRAW} ? "5" : "0")', id="inline"),
    pytest.param(parts("math.random(0, 1, 7) > 0.5"), "tf1 + tf2", id="seeded"),
))
def test_joined_draws_register_each_period(setup, timeframe):
    actual = registrations(transpile(request(timeframe, setup)))
    # Each left arm takes both right arms, in source order.
    expected = [f'{i}, "{period}", input_tf_, false, false'
                for i, period in enumerate(("15", "10", "25", "20"))]
    assert actual == expected, f"NOT COMPARED: expected registrations {expected}, got {actual}"


@pytest.mark.parametrize("condition,periods", (
    pytest.param('time("60") % 7200000 == 0', ("15", "10", "25", "20"), id="clock"),
    # Two calls on one bar give one answer, so the first arms belong together.
    pytest.param('timeframe.change("D")', ("15", "20"), id="new-day"),
))
def test_a_call_that_moves_with_the_bars_registers_each_period(condition, periods):
    assert registrations(transpile(request("tf1 + tf2", parts(condition)))) == [
        f'{i}, "{period}", input_tf_, false, false' for i, period in enumerate(periods)]


def test_a_counter_beside_a_session_flag_registers_each_period():
    # The counter and the flag are worked out on the requested bars, so each
    # timeframe has a counter of its own.
    actual = transpile_full(
        HEADER + "payload() =>\n    var int saved_v = 0\n    saved_v += 1\n    saved_v\n"
        'value = request.security(syminfo.tickerid, '
        'str.tostring(timeframe.change("D") ? 60 : 30), '
        "nz(payload() + (session.isfirstbar ? 1 : 0)))\nplot(value)\n")
    assert registrations(actual["cpp"]) == [
        '0, "60", input_tf_, false, false',
        '1, "30", input_tf_, false, false',
    ]
    assert not any("on the chart's bar" in d.message for d in actual["diagnostics"])


def test_draw_as_the_direct_condition_registers_both_arms():
    assert registrations(transpile(request(f'{DRAW} ? "60" : "240"'))) == [
        '0, "60", input_tf_, false, false',
        '1, "240", input_tf_, false, false',
    ]


def compare_with_setup(pine, monkeypatch):
    actual = transpile_full(pine)
    with monkeypatch.context() as previous:
        previous.setattr(CodeGen, "_expand_security_series_timeframes", lambda self: None)
        setup = transpile_full(pine)
    assert actual["cpp"] == setup["cpp"]
    assert actual["diagnostics"] == setup["diagnostics"]
    return actual


@pytest.mark.parametrize("condition", (
    DRAW, 'timeframe.change("D")', f"{DRAW} and close > open",
), ids=("draw", "new-day", "draw-and-price"))
def test_another_symbol_is_asked_for_the_period_each_bar_draws(condition):
    # The chart's request has an evaluator for each period; another symbol's is
    # opened with the one the bar has drawn (tests/test_request_symbol_by_bar.py).
    actual = transpile_full(request("tf1 + tf2", parts(condition), symbol='"AAA:YYY"'))
    assert "register_security_eval(" not in actual["cpp"]
    assert "_runtime_request_0(" in actual["cpp"]
    assert any("read from the feed the requests manifest pins" in d.message
               for d in actual["diagnostics"])


def test_opaque_call_without_a_bar_argument_keeps_one_setup_registration(monkeypatch):
    actual = compare_with_setup(request("tf1 + tf2", parts("hour(0) > 0.5")), monkeypatch)
    row, = registrations(actual["cpp"])
    assert "pine_hour(" in row


def test_dynamic_requests_off_keeps_one_setup_registration(monkeypatch):
    header = HEADER.replace("currency.NONE)", "currency.NONE, dynamic_requests = false)")
    actual = compare_with_setup(request("tf1 + tf2", parts(DRAW), header=header), monkeypatch)
    row, = registrations(actual["cpp"])
    # A draw is a call of ``math::RandomStream::draw`` (the engine's ``math.hpp``).
    assert re.search(r"_pf_random_streams\[\d+\]\.draw\(", row)
