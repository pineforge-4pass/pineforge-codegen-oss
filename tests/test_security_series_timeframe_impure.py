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


def test_foreign_draw_keeps_the_feed_registration(monkeypatch):
    pine = request("tf1 + tf2", parts(DRAW), symbol='"AAA:YYY"')
    actual = compare_with_setup(pine, monkeypatch)
    # The order reads the result. Only a retained foreign item emits this overload.
    assert 'const std::string _pf_symbol = std::string("AAA:YYY");' in actual["cpp"]
    assert "register_security_eval(0, _pf_symbol," in actual["cpp"]
    assert any("read from the feed the requests manifest pins" in d.message
               for d in actual["diagnostics"])


def test_foreign_timeframe_with_a_price_read_keeps_the_missing_data_warning(monkeypatch):
    pine = request("tf1 + tf2", parts(f"{DRAW} and close > open"), symbol='"AAA:YYY"')
    actual = compare_with_setup(pine, monkeypatch)
    assert "register_security_eval(" not in actual["cpp"]
    assert "_PF_OTHER_SYMBOL_STOP(" in actual["cpp"]
    assert any("no data is pinned for this request" in d.message
               and "registration computes its timeframe before the first bar" in d.hint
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
