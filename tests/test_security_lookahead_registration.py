"""Historical request.security timing belongs to the evaluator's lookahead argument."""

import re

import pytest

from pineforge_codegen import transpile


@pytest.mark.parametrize("body, frames", [
    pytest.param('v = request.security(syminfo.tickerid, "D", close{})', ("D",), id="daily"),
    pytest.param('v = request.security(syminfo.ticker, "1D", close{})', ("1D",), id="ticker"),
    pytest.param('v = request.security(syminfo.tickerid, "W", close{})', ("W",), id="weekly"),
    pytest.param('v = request.security(syminfo.ticker, "1W", close{})', ("1W",), id="one-week"),
    pytest.param('v = request.security(syminfo.tickerid, "2W", close{})', ("2W",), id="counted"),
    pytest.param('src = close\nv = request.security(syminfo.tickerid, "W", src{})',
                 ("W",), id="variable"),
    pytest.param('get_close() => close\nv = request.security(syminfo.tickerid, "W", get_close(){})',
                 ("W",), id="function"),
    pytest.param('read_close(tf) => request.security(syminfo.tickerid, tf, close{})\n'
                 'v = read_close("W")', ("W",), id="helper"),
    pytest.param('tf = "W"\nv = request.security(syminfo.tickerid, tf, close{})',
                 ("W",), id="alias"),
    pytest.param('v = request.security(syminfo.tickerid, "W", close, gaps=barmerge.gaps_off{})',
                 ("W",), id="explicit-gaps"),
    pytest.param('v = request.security(syminfo.tickerid, "W", close[1]{})', ("W",), id="offset"),
    pytest.param('tf = close > open ? "W" : "2W"\nv = request.security(syminfo.tickerid, tf, close{})',
                 ("W", "2W"), id="series"),
])
@pytest.mark.parametrize("option, lookahead", [
    pytest.param(", lookahead=barmerge.lookahead_on", "true", id="on"),
    pytest.param(", lookahead=barmerge.lookahead_off", "false", id="off"),
    pytest.param("", "false", id="omitted"),
])
def test_one_registration_per_requested_period(body, frames, option, lookahead):
    source = '//@version=6\nstrategy("Publication")\n' + body.format(option) + "\nplot(v)\n"
    cpp = transpile(source)
    calls = re.findall(r"^\s*(register_security\w*\(.*\);)$", cpp, re.MULTILINE)
    assert calls == [
        f'register_security_eval({index}, "{tf}", input_tf_, {lookahead}, false);'
        for index, tf in enumerate(frames)
    ]
    assert "input_tf_ ==" not in cpp
    assert "publish_security_chart" not in cpp


@pytest.mark.parametrize("option, value", [
    pytest.param(", lookahead=barmerge.lookahead_on", "1", id="on"),
    pytest.param(", lookahead=barmerge.lookahead_off", "0", id="off"),
    pytest.param("", "false", id="omitted"),
])
def test_open_series_timeframe_passes_lookahead_to_its_cursor(option, value):
    cpp = transpile(
        '//@version=6\nstrategy("Runtime publication")\n'
        'chosen_tf = str.tostring(bar_index)\n'
        f'v = request.security(syminfo.tickerid, chosen_tf, close{option})\nplot(v)\n'
    )
    assert f"_runtime_request_0(chosen_tf, {value}, false)" in cpp
    assert cpp.count("make_runtime_security_cursor(tf, lookahead, gaps, lower, heikinashi)") == 1
    assert "register_security_eval(" not in cpp
    assert "register_security_chart_eval(" not in cpp
