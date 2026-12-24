"""A request of the chart's own bars can leave the script the last ones alone.

TradingView works out a request of the chart's own symbol and timeframe on the
chart itself. So its ``calc_bars_count`` holds for the whole script, which then
runs on that many of the chart's last bars: ``bar_index`` and every average
start with the first of them. Only the run knows the chart's timeframe. So the
emitted class lists what each request says, and the engine judges it.
"""

import re

import pytest

from pineforge_codegen import transpile, transpile_full
from tests._compile import run_emitted_tu


def _request(count=None, name="own", symbol="syminfo.tickerid", frame="timeframe.period") -> str:
    """A request with a number of bars or without."""
    number = "" if count is None else f", calc_bars_count = {count}"
    return f"{name} = request.security({symbol}, {frame}, close{number})\n"


def _script(lines: str, declared: int | None = None) -> str:
    number = "" if declared is None else f", calc_bars_count = {declared}"
    return f'//@version=6\nstrategy("last bars"{number})\nprice = close\n{lines}'


def _asked(cpp: str) -> tuple[list[str], int] | None:
    """What the class says of its requests, and the number of strategy().
    None when it says nothing: the script runs on the whole chart."""
    found = re.search(
        r"    int last_chart_bars\(\) const override \{\n"
        r"        return chart_bars_asked_for\(\{\n(.+?)"
        r"        \}, (\d+)\);\n    \}\n", cpp, re.S)
    if found is None:
        assert "last_chart_bars" not in cpp
        return None
    return [line.strip().rstrip(",") for line in found[1].splitlines()], int(found[2])


OWN = "{true, script_tf_, 9}"
OTHER = '{false, "", 9}'
EVERY_BAR = '{true, "", std::nullopt}'


@pytest.mark.parametrize("declared, requested, asked", [
    pytest.param(5, (), None, id="the-declaration-alone"),
    pytest.param(None, (None, None), None, id="no-number"),
    pytest.param(None, (5, 9), (["{true, script_tf_, 5}", OWN], 0), id="two-numbers"),
    pytest.param(5, (9,), ([OWN], 5), id="beside-the-number-of-the-declaration"),
    pytest.param(None, (9, None), ([OWN, "{true, script_tf_, std::nullopt}"], 0),
                 id="beside-a-request-without-one"),
])
def test_the_run_hears_what_every_request_says(declared, requested, asked):
    lines = "".join(_request(count, f"own{place}") for place, count in enumerate(requested))
    assert _asked(transpile(_script(lines, declared))) == asked


@pytest.mark.parametrize("lines, asked", [
    pytest.param(
        "symbol = syminfo.tickerid\nframe = timeframe.period\nbars = 9\n"
        + _request("bars", symbol="symbol", frame="frame"), [OWN], id="names"),
    pytest.param(
        "f(symbol, frame, bars) =>\n"
        "    request.security(symbol, frame, close, calc_bars_count = bars)\n"
        "own = f(syminfo.tickerid, timeframe.period, 9)\n", [OWN], id="parameters-of-a-function"),
    pytest.param(
        "f(frame) => request.security(syminfo.tickerid, frame, close, calc_bars_count = 9)\n"
        'lower = f("15")\nupper = f("60")\n', ['{true, "15", 9}', '{true, "60", 9}'],
        id="two-timeframes-through-one-function"),
    pytest.param(_request(9, symbol='""', frame='""'), ['{true, "", 9}'], id="empty-texts"),
    pytest.param(
        "unused() => request.security(syminfo.tickerid, timeframe.period, close)\n" + _request(9),
        [OWN], id="beside-a-function-that-nothing-calls"),
    pytest.param(_request(9, symbol="ticker.heikinashi(syminfo.tickerid)"), [OTHER],
                 id="heikin-ashi"),
    pytest.param(_request(9, symbol='"OTHER:SYMBOL"')
                 + 'if own > price\n    strategy.entry("in", strategy.long)\n', [OTHER],
                 id="another-symbol"),
    pytest.param('frame = close > open ? "15" : "60"\n' + _request(9, frame="frame"),
                 [EVERY_BAR, OTHER], id="a-timeframe-that-changes-may-need-every-bar"),
])
def test_a_request_says_the_same_however_it_is_written(lines, asked):
    assert _asked(transpile(_script(lines))) == (asked, 0)


@pytest.mark.parametrize("frame", [
    pytest.param('"15"', id="a-text"),
    pytest.param('input.timeframe("15", "Frame")', id="an-input"),
    pytest.param('input.bool(true, "Own") ? timeframe.period : "60"', id="a-choice"),
])
def test_the_run_compares_the_timeframe_that_the_request_registers(frame):
    cpp = transpile(_script(f"frame = {frame}\n" + _request(9, frame="frame")))
    registered, = re.findall(r"register_security_eval\(0, (.+), input_tf_, ", cpp)
    assert _asked(cpp) == ([f"{{true, {registered}, 9}}"], 0)


@pytest.mark.parametrize("lines", [
    pytest.param(_request(9), id="own-bars"),
    pytest.param(_request(9, frame='"D"'), id="own-bars-of-a-daily-chart"),
    pytest.param(
        "f(frame) => request.security(syminfo.tickerid, frame, close, calc_bars_count = 9)\n"
        'lower = f("15")\nupper = f("60")\n', id="two-timeframes-through-one-function"),
    pytest.param(_request("str.length(syminfo.ticker)"), id="a-number-from-the-symbol"),
    pytest.param('frame = close > open ? "15" : "60"\n' + _request(9, frame="frame"),
                 id="a-timeframe-that-changes"),
    pytest.param(_request(9, symbol="ticker.heikinashi(syminfo.tickerid)"), id="heikin-ashi"),
    pytest.param('parts = request.security_lower_tf(syminfo.tickerid, "1", close, '
                 "calc_bars_count = 9)\n", id="lower-timeframe"),
])
def test_no_request_says_that_its_number_has_no_effect(lines):
    # Where the number doesn't hold for the script, it holds for the request's own bars.
    diagnostics = transpile_full(_script(lines))["diagnostics"]
    assert not any(d.code == "PF-W1557" for d in diagnostics)


_DRIVER = r"""
#include <iostream>
#include <vector>
void show(const char* chart, std::int64_t minutes, const char* wanted) {
    std::vector<pineforge::Bar> bars;
    for (int i = 0; i < 21; ++i)
        bars.push_back({100.0, 100.0, 100.0, 100.0, 1.0,
                        1743465600000LL + i * minutes * 60000LL});
    GeneratedStrategy strategy;
    strategy.set_input("Bars", wanted);
    strategy.run(bars.data(), 21, chart, chart);
    if (!strategy.last_error().empty()) {
        std::cout << strategy.last_error() << '\n';
        return;
    }
    std::cout << strategy.seen << ' ' << strategy.newest << ' ' << strategy.averages << ' '
              << strategy.earliers << ' ' << strategy.place << '\n';
}
"""


def _counts(number: str, *runs: str) -> list[str]:
    """What a script counts that asks for ``number`` bars of 15 minutes three times,
    one line for each run: the chart, its minutes and the input ``bars``."""
    ask = f'request.security(syminfo.tickerid, "15", {{}}, calc_bars_count = {number})'
    script = _script(
        'bars = input.int(4, "Bars")\n'
        f"average = {ask.format('ta.sma(close, 3)')}\n"
        f"earlier = {ask.format('close[1]')}\n"
        f"place = {ask.format('bar_index')}\n"
        "var int seen = 0\nvar int averages = 0\nvar int earliers = 0\n"
        "seen += 1\naverages += na(average) ? 1 : 0\nearliers += na(earlier) ? 1 : 0\n"
        "newest = last_bar_index\n", declared=3)
    shown = "".join(f"    show({run});\n" for run in runs)
    return run_emitted_tu(transpile(script), f"{_DRIVER}int main() {{\n{shown}}}\n",
                          opt="-O0", label="last bars").splitlines()


def test_a_request_of_15_minutes_leaves_a_chart_of_15_minutes_its_last_bars():
    """21 bars, and 3 in strategy(). Each line shows the bars that the script ran
    on, the index of the last one, the bars without the requested average of
    three, those without the requested bar before, and the last requested index.

    Asked for four bars, the script runs on four. The request starts with the
    first of them too: the average is missing on two bars and the bar before on
    one. Fewer bars than strategy() says are not enough: the script runs on
    all 21. On a chart of 5 minutes the request is one of another timeframe. Three
    chart bars make one of its own. The request gets the last four of seven
    (see test_request_last_bars.py). They close on chart bars 12, 15, 18 and
    21, so the average is missing for 17 bars, the previous close for 14, and
    the last requested index is 3. TradingView does not take 0.
    """
    # expectation corrected: "21 20 8 5 6" -> "21 20 17 14 3", because a request of another
    # timeframe, too, reads only its last four bars when it is asked for four.
    assert _counts("bars", '"15", 15, "4"', '"15", 15, "6"', '"15", 15, "2"',
                   '"5", 5, "4"', '"15", 15, "0"') == [
        "4 3 2 1 3", "6 5 2 1 5", "21 20 2 1 20", "21 20 17 14 3",
        "Error before the first bar: Invalid value of the 'calc_bars_count' argument (0) "
        "in the 'request.security' function. It must be > 0."]


@pytest.mark.parametrize("number", ["int(12 / bars)", "math.floor(12 / bars)", "int(4 * bars / bars)"],
                         ids=["infinite", "infinite-floor", "missing"])
def test_a_number_that_turns_out_to_be_none_leaves_the_chart_whole(number):
    """12 / 3 and 4 * 3 / 3 are 4: the script runs on four bars, as above. 12 / 0 is
    infinite and 4 * 0 / 0 is missing. Neither is a number, like a written na, and the
    script runs on all 21 bars. What TradingView does with either is not recorded."""
    assert _counts(number, '"15", 15, "3"', '"15", 15, "0"') == ["4 3 2 1 3", "21 20 2 1 20"]
