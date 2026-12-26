"""A request uses each call's context and recomputes its payload on the requested bars."""

from __future__ import annotations

import pytest

import pineforge_codegen
from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp, run_emitted_tu
from tests._e2e import transpile_json
from tests.test_method_function_syntax_calls import run_members


_PRELUDE = '//@version=6\nstrategy("Requested parameter")\n'
_WIDE = (
    "pull(string tf) => request.security(syminfo.tickerid, tf, close)\n"
    "method wide(float v, string tf) => v * 0 + pull(tf)\n"
)

_CASES = [
    pytest.param(
        'pull(string id) => request.security(id, "60", close - open)\n'
        "method wide(float v, string id) => v * 0 + pull(id)\n",
        "close.wide(syminfo.tickerid)", "close - open",
        ("6 6", "-6 -6"),  # The chart's hourly bodies: 16 - 10 and 14 - 20.
        id="symbol-through-method",
    ),
    pytest.param(
        _WIDE + "method outer(float v, string tf) => v.wide(tf)\n",
        'close.outer("60")', "close",
        ("16 16", "14 14"),  # Both methods pass on the hour: bars four and eight close it.
        id="timeframe-through-two-methods",
    ),
    pytest.param(
        _WIDE, 'wide(close, "60")', "close",
        ("16 16", "14 14"),  # The same hourly closes with the receiver written first.
        id="timeframe-through-method-in-function-syntax",
    ),
    pytest.param(
        "pull(string tf, float source) => request.security(syminfo.tickerid, tf, source)\n"
        "method wide(float v, string tf) => pull(tf, v)\n",
        '(close - open).wide("60")', "close - open",
        ("6 6", "-6 -6"),  # The receiver is recomputed on the hour named by the second argument.
        id="timeframe-and-payload-through-method",
    ),
    pytest.param(
        'method sample(float self) => request.security(syminfo.tickerid, "60", self)\n',
        "(close - open).sample()", "close - open",
        ("6 6", "-6 -6"),  # Hourly close minus open: 16 - 10 = 6; 14 - 20 = -6.
        id="method-receiver",
    ),
    pytest.param(
        'method sample(float source) => request.security(syminfo.tickerid, "60", source)\n',
        "(close - open).sample()", "close - open",
        ("6 6", "-6 -6"),  # Renaming the receiver leaves 16 - 10 and 14 - 20.
        id="renamed-receiver",
    ),
    pytest.param(
        'method sample(float anchor, float source) => '
        'anchor * 0 + request.security(syminfo.tickerid, "60", source)\n',
        "close.sample(close - open)", "close - open",
        ("6 6", "-6 -6"),  # The second argument is the hourly body, independent of anchor.
        id="second-parameter",
    ),
    pytest.param(
        'method sample(float anchor, float bias, float source) => '
        'anchor * 0 + request.security(syminfo.tickerid, "60", source + bias)\n',
        "close.sample(source = close - open, bias = 2.0)", "close - open + 2.0",
        ("8 8", "-4 -4"),  # The third parameter contributes 6 + 2 and -6 + 2.
        id="third-parameter-keyword",
    ),
    pytest.param(
        'pull(float source) => request.security(syminfo.tickerid, "60", source)\n'
        "method sample(float value) => pull(value)\n",
        "(close - open).sample()", "close - open",
        ("6 6", "-6 -6"),  # The plain function receives the same hourly body through the method.
        id="function-parameter-through-method",
    ),
    pytest.param(
        'pull(float bias, float source) => '
        'request.security(syminfo.tickerid, "60", source + bias)\n'
        "method sample(float value) => pull(2.0, value)\n",
        "(close - open).sample()", "close - open + 2.0",
        ("8 8", "-4 -4"),  # The function's second parameter gives 6 + 2 and -6 + 2.
        id="function-second-parameter-through-method",
    ),
    pytest.param(
        'method sample(float source) => request.security(syminfo.tickerid, "60", source)\n'
        "pull(float value) => value.sample()\n",
        "pull(close - open)", "close - open",
        ("6 6", "-6 -6"),  # The method receiver resolves through the function to each hourly body.
        id="method-through-function",
    ),
    pytest.param(
        'method sample(float source) => request.security(syminfo.tickerid, "60", source)\n',
        "(close - open).sample() + (high - low).sample()",
        "(close - open) + (high - low)",
        ("14 14", "3 3"),  # Separate calls give 6 + (17 - 9) and -6 + (22 - 13).
        id="distinct-call-arguments",
    ),
    pytest.param(
        'method sample(float source, float bias = 2.0) => '
        'request.security(syminfo.tickerid, "60", source + bias)\n',
        "(close - open).sample()", "close - open + 2.0",
        ("8 8", "-4 -4"),  # The omitted argument binds its default: 6 + 2 and -6 + 2.
        id="method-default",
    ),
    pytest.param(
        'method sample(float source) => request.security(syminfo.tickerid, "60", source[1])\n',
        "close.sample()", "close[1]",
        ("na na", "16 16"),  # No preceding hour at first; the second hour reads the first close, 16.
        id="requested-parameter-history",
    ),
    pytest.param(
        "method sample(int index) => index + 100\n"
        'method sample(float source) => request.security(syminfo.tickerid, "60", source)\n',
        "(close - open).sample() + int(1).sample()", "close - open + 101",
        ("107 107", "95 95"),  # Only the float method requests data; the int method adds 101.
        id="typed-method-dispatch",
    ),
    pytest.param(
        'method sample(float value, float adjustment = 2.0) => '
        'request.security(syminfo.tickerid, "60", value + adjustment)\n',
        "float(close - open).sample()", "float(close - open) + 2.0",
        ("8 8", "-4 -4"),  # The cast keeps each hourly body; the default adds 2: 8, -4.
        id="cast-receiver-default",
    ),
    pytest.param(
        "method sample(float value) => value + 0.5\n"
        'method sample(int value) => request.security(syminfo.tickerid, "60", value)\n',
        "int(close - open).sample() + float(1).sample()", "int(close - open) + 1.5",
        ("7.5 7.5", "-4.5 -4.5"),  # Integer hourly bodies 6, -6 plus float(1) + 0.5.
        id="cast-integer-method-dispatch",
    ),
    # A parameter as the offset of a history. The hourly ranges are 17 - 9 = 8 and
    # 22 - 13 = 9, so an offset that asks for more than 8 is 0 and then 1; the
    # chart's own last bars, 17 - 11 = 6 and 20 - 13 = 7, would give 0 twice.
    pytest.param(
        'pull(int back) => request.security(syminfo.tickerid, "60", close[back])\n',
        "pull(high - low > 8 ? 1 : 0)", "close[high - low > 8 ? 1 : 0]",
        ("16 16", "16 16"),  # The first close, 16, then one hour back, the first close again.
        id="history-offset-by-bar",
    ),
    pytest.param(
        'hours = input.int(1, "Hours")\n'
        'pull(int back) => request.security(syminfo.tickerid, "60", close[back])\n',
        "pull(hours)", "close[1]",
        ("na na", "16 16"),  # One hour back: nothing yet, then the first close, 16.
        id="history-offset-input",
    ),
    pytest.param(
        'mix(float source, int back) => '
        'request.security(syminfo.tickerid, "60", source[1] + close[back])\n',
        "mix(open, high - low > 8 ? 1 : 0)", "open[1] + close[high - low > 8 ? 1 : 0]",
        ("na na", "26 26"),  # The second hour reads the first hour's open and close, 10 + 16.
        id="source-and-history-offset",
    ),
    pytest.param(
        'span(int near, int far) => '
        'request.security(syminfo.tickerid, "60", close[near] - open[far])\n',
        "span(high - low > 8 ? 1 : 0, high - low > 8 ? 0 : 1)",
        "close[high - low > 8 ? 1 : 0] - open[high - low > 8 ? 0 : 1]",
        ("na na", "-4 -4"),  # No open one hour back at first; then 16 - 20.
        id="two-history-offsets",
    ),
    pytest.param(
        'pull(int back) => request.security(syminfo.tickerid, "60", close[back])\n',
        "pull(0) * 100 + pull(high - low > 8 ? 1 : 0)",
        "close * 100 + close[high - low > 8 ? 1 : 0]",
        ("1616 1616", "1416 1416"),  # 16 * 100 + 16, then 14 * 100 + 16.
        id="history-offset-of-each-call",
    ),
    pytest.param(
        'pull(int back) => request.security(syminfo.tickerid, "60", (close - open)[back])\n',
        "pull(1)", "(close - open)[1]",
        ("na na", "6 6"),  # The body one hour back: nothing yet, then 16 - 10.
        id="history-offset-of-an-expression",
    ),
    pytest.param(
        'method pull(float source, int back) => '
        'request.security(syminfo.tickerid, "60", source[back])\n',
        "close.pull(high - low > 8 ? 1 : 0)", "close[high - low > 8 ? 1 : 0]",
        ("16 16", "16 16"),  # The receiver's first value, 16, then one hour back.
        id="method-history-offset-by-bar",
    ),
    # A call passes another function's value, or an earlier bar chosen on each
    # bar. TradingView works out both on the hourly bar.
    pytest.param(
        "body() => close - open\n"
        "mean() => ta.sma(close, 2)\n"
        'pull(float source) => request.security(syminfo.tickerid, "60", source)\n',
        "pull(body()) * 100 + pull(mean())", "(close - open) * 100 + ta.sma(close, 2)",
        ("na na", "-585 -585"),  # No mean of one hour; then (14 - 20) * 100 + (16 + 14) / 2.
        id="value-of-a-function",
    ),
    pytest.param(
        'pull(float source) => request.security(syminfo.tickerid, "60", source)\n',
        "pull(open[high - low > 8 ? 1 : 0])", "open[high - low > 8 ? 1 : 0]",
        ("10 10", "10 10"),  # The first open, 10, then one hour back, the first open again.
        id="earlier-bar-by-bar",
    ),
    # The request's own expression calls a function and leaves an argument out.
    # Recorded on TradingView: it reads the same as with the default written.
    pytest.param(
        "shift(float value, float extra = 2.0) => value + extra\n",
        'request.security(syminfo.tickerid, "60", shift(close - open))', "close - open + 2.0",
        ("8 8", "-4 -4"),  # 16 - 10 + 2 and 14 - 20 + 2.
        id="function-default",
    ),
    pytest.param(
        "pair(float extra = 1.0) => [extra, close - open + extra]\n"
        "[first, second] = pair()\n",
        'request.security(syminfo.tickerid, "60", second)', "close - open + 1.0",
        ("7 7", "-5 -5"),  # 16 - 10 + 1 and 14 - 20 + 1.
        id="function-default-in-a-tuple",
    ),
]


def _source(definitions: str, call: str, payload: str) -> str:
    return (
        _PRELUDE + definitions
        + f"actual = {call}\n"
        + f'reference = request.security(syminfo.tickerid, "60", {payload})\n'
        + "plot(actual + reference)\n"
    )


_DRIVER = r"""
#include <iostream>

struct ParameterObserver : GeneratedStrategy {
    static void print_value(double value) {
        if (is_na(value)) std::cout << "na";
        else std::cout << value;
    }

    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        if (bar.timestamp == 2700000 || bar.timestamp == 6300000) {
            print_value(actual);
            std::cout << ' ';
            print_value(reference);
            std::cout << '\n';
        }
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
    ParameterObserver strategy;
    strategy.run(bars, 8, "15", "15");
}
"""


@pytest.mark.parametrize("definitions,call,payload,expected", _CASES)
def test_payload_parameters_translate_and_compile(definitions, call, payload, expected):
    cpp = transpile(_source(definitions, call, payload))
    compile_cpp(cpp, label="request payload parameter")


@pytest.mark.parametrize("definitions,call,payload,expected", _CASES)
def test_payload_parameters_match_inline_on_hourly_bars(
    tmp_path, definitions, call, payload, expected,
):
    pine = tmp_path / "strategy.pine"
    pine.write_text(_source(definitions, call, payload), encoding="utf-8")
    result = transpile_json(pine)
    assert result["ok"], result.get("diagnostics")
    output = run_emitted_tu(
        result["cpp"], _DRIVER, opt="-O0", label="request payload parameter",
    )
    assert tuple(output.splitlines()) == expected


def test_method_calls_keep_distinct_request_timeframes():
    source = _PRELUDE + _WIDE + 'x = close.wide("60")\ny = close.wide("240")\n'
    # Five hours from midnight close at 105 through 109. Only the first four
    # have formed a complete four-hour bar when the fifth hour closes.
    assert run_members(source, ["x", "y"]) == {"x": 109, "y": 108}


def test_uncalled_method_does_not_hide_a_direct_request():
    cpp = transpile(_PRELUDE + _WIDE + 'x = pull("60")\n')
    # Only the direct call reaches pull, with the one-hour timeframe.
    assert 'register_security_eval(0, "60", input_tf_, false, false);' in cpp


def test_a_method_that_only_a_trace_calls_makes_its_request():
    cpp = transpile(_PRELUDE + (
        'method pull(float v) => v * 0 + request.security(syminfo.tickerid, "60", close)\n'
        "// @pf-trace hourly=close.pull()\n"))
    assert 'register_security_eval(0, "60", input_tf_, false, false);' in cpp


def test_a_trace_can_call_a_method_whose_line_calls_a_copy():
    # The payload reads a name of the method, so the line has a copy of its own.
    cpp = transpile(_PRELUDE + (
        "method pull(float v) =>\n    m = v\n    m := m + 1\n"
        '    request.security(syminfo.tickerid, "60", m)\n'
        "x = close.pull()\n// @pf-trace hourly=close.pull()\n"))
    assert 'trace(std::string("hourly"), ' in cpp


def test_method_passes_each_symbol_to_the_requested_feed():
    cpp = transpile(_PRELUDE + (
        'pull(string id) => request.security(id, "60", close)\n'
        'method wide(float v, string id) => v * 0 + pull(id)\n'
        'if close.wide("PF:A") > close.wide("PF:B")\n'
        '    strategy.entry("Long", strategy.long)\n'))
    # Both symbols are fixed by the calls, so each has its own hourly feed.
    for index, symbol in enumerate(("PF:A", "PF:B")):
        assert f'const std::string _pf_symbol = std::string("{symbol}");' in cpp
        assert f'register_security_eval({index}, _pf_symbol, "60",' in cpp


def test_currency_alone_distinguishes_method_requests():
    cpp = transpile(_PRELUDE + (
        'method price(float v, string unit) => '
        'v * 0 + request.security(syminfo.tickerid, "60", close, currency = unit)\n'
        'x = close.price("CAD")\ny = close.price("EUR")\n'))
    # The two calls ask for the same hourly close in different currencies.
    assert '_pf_sec_currency_0 = std::string("CAD");' in cpp
    assert '_pf_sec_currency_1 = std::string("EUR");' in cpp


def test_dynamic_method_request_names_the_feed_that_it_needs():
    result = pineforge_codegen.transpile_full(_PRELUDE + (
        'count() =>\n    var int n = 0\n    n += 1\n    n\n'
        'method price(string id) => '
        'request.security(id, "60", nz(count() + (session.isfirstbar ? 1 : 0)))\n'
        'symbol = close > open ? "PF:A" : "PF:B"\n'
        'if symbol.price() > 0\n    strategy.entry("Long", strategy.long)\n'))
    # The symbol changes with each bar, so the request opens with the one that
    # comes. Without a feed for it the run stops where the value is read.
    # expectation corrected: "no data is pinned" -> the feed that is read, because
    # a counter and a session flag now run on bars that are chosen during the run.
    messages = [d.message for d in result["diagnostics"]]
    assert any("another symbol's bars, read from the feed" in text for text in messages), messages
    assert not any("no data is pinned" in text for text in messages), messages
    assert '_PF_OTHER_SYMBOL_STOP("request.security",' in result["cpp"]


def test_method_timeframe_reports_the_request_that_needs_a_bar():
    source = ('//@version=6\nstrategy("Fixed requests", dynamic_requests = false)\n'
              + _WIDE + 'x = close.wide(close > open ? "60" : "240")\n')
    with pytest.raises(CompileError) as caught:
        transpile(source, filename="fixed.pine")
    diagnostic = caught.value.diagnostics[0]
    # Fixed requests need the timeframe before close has a value. The call
    # starts at the opening parenthesis of request.security in pull.
    assert "request.security timeframe cannot be resolved before the first bar" in diagnostic.message
    assert "wide() -> pull()" in diagnostic.message
    loc = diagnostic.location
    assert (loc.file, loc.line, loc.col) == ("fixed.pine", 3, _WIDE.index("(syminfo") + 1)


@pytest.mark.parametrize("definitions,call,payload", [
    ("", 'request.security(syminfo.tickerid, "60", close - open)', "close - open"),
    ('pull(float source) => request.security(syminfo.tickerid, "60", source)\n',
     "pull(close - open)", "close - open"),
    ("method twice(float source) => source * 2\n",
     'request.security(syminfo.tickerid, "60", close.twice())', "close * 2"),
    ('method sample(float source) => source, request.security(syminfo.tickerid, "60", close)\n',
     "(close - open).sample()", "close"),
])
def test_payloads_without_method_parameter_reads_keep_cpp(
    monkeypatch, definitions, call, payload,
):
    source = _source(definitions, call, payload)
    cpp = transpile(source)
    monkeypatch.setattr(
        pineforge_codegen, "specialize_method_security_payloads",
        lambda *args, **kwargs: False, raising=False,
    )
    assert transpile(source) == cpp
