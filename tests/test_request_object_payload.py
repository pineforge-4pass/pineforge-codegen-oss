"""An object of the script's own type that ``request.security`` gives.

Its fields are worked out on the requested bars, and the chart reads them as
it reads the parts of a tuple (``pineforge_codegen/request_objects.py``). The
rows print what a script reads on each of eight 15-minute bars. The hourly
values come with the fourth and the eighth bar: open 10, high 17, low 9,
close 16, then open 20, high 22, low 13, close 14.
"""

from __future__ import annotations

import re

import pytest

import pineforge_codegen
from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


HEADER = '//@version=6\nstrategy("Requested objects")\n'
RANGE = "type R\n    float hi\n    float lo\n"
MARK = "type Mark\n    int n\n    bool up\n    string side\n    float level\n"
MARK_REQUEST = (
    'request.security(syminfo.tickerid, "60", Mark.new(int(high), close > open, '
    'close > open ? "up" : "down", int(low)))\n')
COUNT = "type Count\n    int n\n"
COUNT_REQUEST = (
    'request.security(syminfo.tickerid, "60", Count.new(close > 15 ? int(high) : na))\n')

_DRIVER = r"""
#include <iostream>

struct ObjectObserver : GeneratedStrategy {
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        if (is_na(actual)) std::cout << "na ";
        else std::cout << actual << ' ';
    }
};

int main() {
    Bar bars[] = {
        {10, 12, 9, 11, 1, 0},
        {11, 14, 10, 13, 1, 900000},
        {13, 14, 11, 12, 1, 1800000},
        {12, 17, 11, 16, 1, 2700000},
        {20, 22, 19, 21, 1, 3600000},
        {21, 22, 17, 18, 1, 4500000},
        {18, 20, 16, 19, 1, 5400000},
        {19, 20, 13, 14, 1, 6300000},
    };
    ObjectObserver strategy;
    strategy.run(bars, 8, "15", "15");
    std::cout << strategy.last_error();
}
"""


def _observe(body: str) -> str:
    return run_emitted_tu(
        transpile(HEADER + body), _DRIVER, opt="-O0", label="requested object",
    ).strip()


@pytest.mark.parametrize("body, expected", [
    pytest.param(
        RANGE + 'b = request.security(syminfo.tickerid, "60", R.new(high, low))\n'
        "actual = b.hi + b.lo\n",
        # 17 + 9, then 22 + 13. A field reads na until the first hour is over.
        "na na na 26 26 26 26 35", id="two-fields",
    ),
    pytest.param(
        RANGE + 'b = request.security(syminfo.tickerid, "60", '
        "R.new(ta.highest(high, 2), ta.sma(close, 2)))\n"
        "actual = b.hi + b.lo\n",
        # The average of two closes needs the second hour: 22 + (16 + 14) / 2.
        "na na na na na na na 37", id="indicators-on-the-requested-bars",
    ),
    pytest.param(
        RANGE + 'b = request.security(syminfo.tickerid, "60", R.new(high[1], low))\n'
        "actual = na(b) ? -1.0 : na(b.hi) ? -2.0 : b.hi\n",
        # No object, then one whose field is na, then the first hour's high.
        "-1 -1 -1 -2 -2 -2 -2 17", id="no-object-is-not-an-na-field",
    ),
    pytest.param(
        "type Candle\n    int t = time\n    float o = open\n    float c = close\n"
        'b = request.security(syminfo.tickerid, "60", Candle.new())\n'
        "actual = b.t / 60000 + b.c - b.o\n",
        # Minutes and the hour's body: 0 + 16 - 10, then 60 + 14 - 20.
        "na na na 6 6 6 6 54", id="defaults-of-the-requested-bar",
    ),
    pytest.param(
        "type Inner\n    float v\ntype Outer\n    Inner top\n    float bottom\n"
        'b = request.security(syminfo.tickerid, "60", Outer.new(Inner.new(high), low))\n'
        "actual = b.top.v - b.bottom\n",
        # 17 - 9, then 22 - 13.
        "na na na 8 8 8 8 9", id="an-object-in-an-object",
    ),
    pytest.param(
        RANGE + 'b = request.security(syminfo.tickerid, "60", R.new(high, low), '
        "gaps = barmerge.gaps_on)\n"
        "actual = na(b) ? -1.0 : b.hi\n",
        # An object only on the bars that end an hour.
        "-1 -1 -1 17 -1 -1 -1 22", id="gaps",
    ),
    pytest.param(
        RANGE + "R b = na\nif close > 0\n"
        '    b := request.security(syminfo.tickerid, "60", R.new(high, low))\n'
        "actual = na(b) ? -1.0 : b.hi\n",
        "-1 -1 -1 17 17 17 17 22", id="assigned-in-a-block",
    ),
    pytest.param(
        RANGE + 'actual = request.security(syminfo.tickerid, "60", R.new(high, low)).hi\n',
        "na na na 17 17 17 17 22", id="a-field-of-the-request-itself",
    ),
])
def test_the_chart_reads_the_fields_of_a_requested_object(body, expected):
    assert _observe(body) == expected


@pytest.mark.parametrize("definitions, request_line", [
    pytest.param("", "b = {}", id="top-level"),
    pytest.param("pull() => {}", "b = pull()\n", id="function"),
])
@pytest.mark.parametrize("requested, reading, expected", [
    pytest.param(
        (MARK, MARK_REQUEST),
        "b.n * 100 + b.level + (b.up ? 0.5 : 0) + (b.side == \"up\" ? 0.25 : 0)",
        # 1700 + 9 + 0.5 + 0.25 in the rising hour, 2200 + 13 in the falling one.
        "na na na 1709.75 1709.75 1709.75 1709.75 2213", id="kinds-of-fields",
    ),
    pytest.param(
        (COUNT, COUNT_REQUEST),
        "na(b) ? -1.0 : na(b.n) ? -2.0 : b.n",
        # The second hour closes at 14, not above 15: its number is na.
        "-1 -1 -1 17 17 17 17 -2", id="a-missing-whole-number",
    ),
])
def test_a_field_keeps_its_type_and_its_missing_value(
    definitions, request_line, requested, reading, expected,
):
    declaration, request = requested
    assert _observe(
        declaration + definitions.format(request) + request_line.format(request)
        + f"actual = {reading}\n") == expected


@pytest.mark.parametrize("body, expected", [
    pytest.param(
        'pull(string tf) => request.security(syminfo.tickerid, tf, R.new(high, low))\n'
        'a = pull("60")\nb = pull("30")\n',
        # Hourly highs 17 and 22; half-hourly ones 14, 17, 22 and 20.
        "na na na 1717 1717 1722 1722 2220", id="timeframe",
    ),
    pytest.param(
        "pull(float source) => "
        'request.security(syminfo.tickerid, "60", R.new(source, low))\n'
        "a = pull(high)\nb = pull(close - open)\n",
        # 1700 + 16 - 10, then 2200 + 14 - 20.
        "na na na 1706 1706 1706 1706 2194", id="field",
    ),
    pytest.param(
        "method pull(float source) => "
        'request.security(syminfo.tickerid, "60", R.new(source, low))\n'
        "a = high.pull()\nb = (close - open).pull()\n",
        "na na na 1706 1706 1706 1706 2194", id="field-of-a-method",
    ),
])
def test_each_call_of_a_function_requests_its_own_object(body, expected):
    assert _observe(RANGE + body + "actual = a.hi * 100 + b.hi\n") == expected


def test_any_other_na_object_stops_the_run():
    # TradingView stops a run that reads a field of an na object.
    assert _observe(
        RANGE + 'b = request.security(syminfo.tickerid, "60", R.new(high, low))\n'
        "R missing = na\n"
        "actual = na(b) ? missing.hi : b.hi\n"
    ) == "UDT access on na or invalid object ID"


def test_the_requested_bars_evaluate_a_tuple_of_the_fields():
    def evaluator(body: str) -> str:
        found = re.findall(
            r"void _eval_security_0\(const Bar& bar, bool is_complete\) \{\n(.*?)\n    \}",
            transpile(HEADER + body), re.S)
        assert len(found) == 1
        return found[0]

    request = 'request.security(syminfo.tickerid, "60", {})\n'
    assert evaluator(
        RANGE + "b = " + request.format("R.new(high, close - open)") + "plot(b.hi + b.lo)\n"
    ) == evaluator(
        "[hi, lo, given] = " + request.format("[high, close - open, true]") + "plot(hi + lo)\n")


def test_a_request_nothing_reaches_keeps_its_cpp(monkeypatch):
    # Nothing calls ``wrap``, and the body of ``pull`` is written all the same.
    source = (
        HEADER + RANGE
        + 'pull() => request.security(syminfo.tickerid, "60", R.new(high, low))\n'
        + "wrap() => pull()\nplot(close)\n")
    cpp = transpile(source)
    monkeypatch.setattr(
        pineforge_codegen, "lower_requested_objects", lambda program: None, raising=False)
    assert transpile(source) == cpp
