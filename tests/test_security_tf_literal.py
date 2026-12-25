"""A timeframe written in the script is checked when the script is translated.

A timeframe is a whole number of minutes, or one of ``S``, ``D``, ``W`` and
``M`` with or without a whole number before it; the number is 1 or more, and
an empty text is the chart's own. TradingView stops the run at any other text
(there is no hour letter), so a script whose run could only stop is refused
with the words of that stop. A text the run works out, or can pass by, stops
the run that uses it.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError, Level
from pineforge_codegen.support_checker import invalid_tf_literal
from tests._compile import compile_cpp, run_emitted_tu
from tests._cpp_tokens import string_values


PRELUDE = '//@version=6\nstrategy("t")\n'
REQUESTS = ("request.security", "request.security_lower_tf")
TIME_FUNCTIONS = ("time", "time_close", "timeframe.change", "timeframe.in_seconds")


def _call(function: str, timeframe: str) -> str:
    if function in REQUESTS:
        return f"{function}(syminfo.tickerid, {timeframe}, close)"
    return f"{function}({timeframe})"


def _script(body: str, function: str) -> str:
    """A script of ``body``, each ``CALL(text)`` in it a call of ``function``."""
    return PRELUDE + re.sub(r"CALL\((.*?)\)", lambda text: _call(function, text[1]), body)


def _refusal(function: str, tf: str) -> tuple[str, str]:
    """The code and the words that answer ``tf`` in a call of ``function``."""
    if function in REQUESTS:
        return "PF-E1098", (f"Invalid value of the 'timeframe' argument ('{tf}') "
                            f"in the '{function.removeprefix('request.')}' function.")
    if function == "timeframe.in_seconds":
        # expectation corrected: PF-E1099 in the words of time() -> PF-E1100, because TradingView
        # has these words here (recorded for "4H" out of an input).
        return "PF-E1100", (f"Invalid value of the 'period' argument ('{tf}') "
                            "in the 'timeframe.in_seconds()' function.")
    return "PF-E1099", f"Cannot parse resolution '{tf}'. - Invalid format"


def _errors(source: str) -> list:
    with pytest.raises(CompileError) as caught:
        transpile(source)
    return [d for d in caught.value.diagnostics if d.level is Level.ERROR]


# -- invalid_tf_literal unit tests -----------------------------------------

@pytest.mark.parametrize(
    "tf",
    ["1", "3", "5", "15", "30", "45", "60", "120", "240", "480", "1440",
     "1S", "5S", "10S", "15S", "30S", "45S",
     "1D", "1W", "1M", "3M", "12M",
     # Bare suffix shorthand accepted by Pine: "D" == "1D", etc.
     "D", "W", "M", "S"],
)
def test_validate_pine_tf_literal_accepts_valid(tf: str) -> None:
    assert invalid_tf_literal(tf, "request.security") is None


# expectation corrected: "1H", "2H", "3H", "4H" and "H" accepted -> refused, because
# TradingView stops the run at an hour letter: "Invalid value of the 'timeframe' argument
# ('4H') in the 'security' function."
@pytest.mark.parametrize(
    "tf",
    ["", "abc", "1.5", "1.5H", "1X", "1Q", "-15", "0", "0H",
     "1HH", "h", "d", "1m", "1H", "2H", "3H", "4H", "H"],
)
def test_validate_pine_tf_literal_rejects_invalid(tf: str) -> None:
    assert invalid_tf_literal(tf, "request.security") is not None


# -- the words and the place of the refusal --------------------------------

@pytest.mark.parametrize("named", [False, True], ids=["in-the-call", "through-a-constant"])
@pytest.mark.parametrize("tf", ["4H", "4h", "5x", "5 ", "-5", "1.5D", "0"])
@pytest.mark.parametrize("function", REQUESTS + TIME_FUNCTIONS)
def test_text_that_is_no_timeframe_is_refused(function: str, tf: str, named: bool):
    argument = "tf" if named else f'"{tf}"'
    call = "x = " + _call(function, argument)
    source = PRELUDE + (f'tf = "{tf}"\n' if named else "") + call + "\n"
    error, = _errors(source)
    assert (error.code, error.message) == _refusal(function, tf)
    # Reported at the argument of the call: its line and its first column.
    assert (error.location.line, error.location.col) == (
        4 if named else 3, call.index(argument, call.index("(")) + 1)


@pytest.mark.parametrize("function", ["time", "request.security"])
@pytest.mark.parametrize("body", [
    'f() => CALL("4H")\nx = f()\n',
    'f(tf) => CALL(tf)\nx = f("4H")\n',
    'x = 0\nif CALL("4H") > 0\n    x := 1\n',
    'x = CALL("4H") > 0 ? 1 : 2\n',
    'x = CALL("4H") > 0 and close > open\n',
    'x = switch CALL("4H") > 0\n    true => 1\n    => 2\n',
    'x = 0\nfor i = 0 to (CALL("4H") > 0 ? 1 : 2)\n    x := i\n',
    'x = request.security(syminfo.tickerid, "240", CALL("4H"))\n',
    'plot(CALL("4H"))\n',
    'x = CALL("4" + "H")\n',
], ids=["function", "parameter", "if-condition", "choice-condition", "left-of-and",
        "switch-subject", "loop-bound", "requested-expression", "plot", "joined-text"])
def test_call_every_run_makes_is_refused(body: str, function: str):
    assert [(e.code, e.message) for e in _errors(_script(body, function))] == [
        _refusal(function, "4H")]


PASSED_BY = {
    "if-body": 'x = 0.0\nif close > open\n    x := CALL("4H")\n',
    "choice-arm": 'x = close > open ? CALL("4H") : 0\n',
    "right-of-and": 'x = close > open and CALL("4H") > 0\n',
    "loop": 'x = 0.0\nfor i = 1 to 2\n    x := CALL("4H")\n',
    "switch-arm": 'x = switch\n    close > open => CALL("4H")\n    => 0\n',
    "function-called-in-an-arm": 'f() => CALL("4H")\nx = close > open ? f() : 0\n',
}


@pytest.mark.parametrize("body", [
    *PASSED_BY.values(),
    'f() => CALL("4H")\nx = close\n',
    'pick = input.bool(false)\nx = CALL(pick ? "4H" : "240")\n',
], ids=[*PASSED_BY, "function-nothing-calls", "text-in-an-arm"])
def test_time_function_a_run_can_pass_by_keeps_translating(body: str):
    # TradingView runs the script as long as it never makes the call.
    transpile(_script(body, "time"))  # no exception


@pytest.mark.parametrize("body", PASSED_BY.values(), ids=PASSED_BY.keys())
def test_request_a_run_can_pass_by_stops_where_it_is_made(body: str):
    # The text names no bars, so the request registers nothing before the first bar.
    cpp = transpile(_script(body, "request.security"))
    assert "register_security_eval(" not in cpp
    assert _refusal("request.security", "4H")[1] in string_values(cpp)


# Three 15-minute bars, the last one closes at 103; "Pick" is off in the first run and on in
# the second.
TWO_RUNS = r'''
#include <iostream>
int main() {
    const pineforge::Bar bars[] = {
        {100.0, 104.0, 99.0, 101.0, 10.0, 1743465600000LL},
        {101.0, 105.0, 98.0, 102.0, 11.0, 1743466500000LL},
        {102.0, 106.0, 97.0, 103.0, 12.0, 1743467400000LL},
    };
    for (const char* pick : {"false", "true"}) {
        GeneratedStrategy strategy;
        strategy.set_input("Pick", pick);
        std::string stop;
        try {
            strategy.run(bars, 3, "15", "15");
            stop = strategy.last_error();
        } catch (const std::exception& error) {
            stop = error.what();
        }
        if (stop.empty()) std::cout << strategy.observed << '\n';
        else std::cout << "stopped: " << stop << '\n';
    }
}
'''


@pytest.mark.parametrize("body, function, tf", [
    pytest.param('tf = switch pick\n    true => "1Q"\n    => "15"\n'
                 'observed = request.security(syminfo.tickerid, tf, close)\n',
                 "request.security", "1Q", id="text"),
    pytest.param('observed = pick ? request.security(syminfo.tickerid, "4H", close) : close\n',
                 "request.security", "4H", id="request"),
    pytest.param('f(tf) => request.security(syminfo.tickerid, tf, close)\nother = f("15")\n'
                 'observed = pick ? f("4H") : other\n',
                 "request.security", "4H", id="function"),
    pytest.param('observed = close\nif pick\n'
                 '    [first, last] = request.security(syminfo.tickerid, "4H", [open, close])\n'
                 '    observed := last - first\n',
                 "request.security", "4H", id="several-values"),
    pytest.param('observed = close\nif pick\n'
                 '    parts = request.security_lower_tf(syminfo.tickerid, "4H", close)\n'
                 '    observed := array.size(parts)\n',
                 "request.security_lower_tf", "4H", id="lower-timeframe"),
])
def test_text_in_an_arm_stops_only_the_run_that_takes_it(body, function, tf):
    # TradingView stops the run in these words (docs/PUBLIC_CONTRACT.md).
    script = (PRELUDE + 'pick = input.bool(false, "Pick")\n' + body
              + 'if observed > 0\n    strategy.entry("L", strategy.long)\n')
    out = run_emitted_tu(transpile(script), TWO_RUNS, opt="-O0", label="timeframe text in an arm")
    passed, _, chosen = out.partition("\n")
    assert passed == "103"
    assert chosen.startswith("stopped: ") and _refusal(function, tf)[1] in chosen


# -- request.security integration ------------------------------------------

def test_security_invalid_tf_literal_rejected():
    src = PRELUDE + 'x = request.security("ETHUSDT", "abc", close)\n'
    # expectation corrected: "invalid timeframe literal" -> TradingView's own words, because
    # the run could only stop with them.
    with pytest.raises(Exception, match=r"'timeframe' argument \('abc'\) in the 'security' function"):
        transpile(src)


def test_security_lower_tf_invalid_literal_rejected():
    src = PRELUDE + 'x = request.security_lower_tf(syminfo.tickerid, "BAD", close)\n'
    # expectation corrected: as above, with the name of this function.
    with pytest.raises(Exception, match=r"argument \('BAD'\) in the 'security_lower_tf' function"):
        transpile(src)


# expectation corrected: '"1H"' accepted -> refused, because TradingView stops the run at an
# hour letter (test_text_that_is_no_timeframe_is_refused holds its words).
@pytest.mark.parametrize(
    "tf",
    ['"1"', '"5"', '"15"', '"60"', '"240"', '"1440"', '"D"', '"1D"', '"W"', '"1W"',
     '"1M"', '"3M"', '"15S"', '"30S"'],
)
def test_security_valid_tf_literals_accepted(tf: str):
    src = PRELUDE + f"x = request.security(syminfo.tickerid, {tf}, close)\n"
    transpile(src)  # no exception


@pytest.mark.parametrize("tf", ["1", "240", "1440", "D", "1D", "30S", "W", "3M", ""])
@pytest.mark.parametrize("function", TIME_FUNCTIONS)
def test_time_function_timeframes_accepted(function: str, tf: str):
    transpile(PRELUDE + f'x = {function}("{tf}")\n')  # no exception


@pytest.mark.parametrize("function", REQUESTS + TIME_FUNCTIONS)
def test_security_variable_tf_skipped(function: str):
    # The run can set another timeframe; the engine refuses the text a run uses.
    src = PRELUDE + 'htf = input.timeframe("4H")\n' + f"x = {_call(function, 'htf')}\n"
    transpile(src)  # no exception


@pytest.mark.parametrize("tf", ["4H", "1Q"])
def test_request_in_a_function_nothing_calls_is_not_checked(tf: str):
    # No run makes the request: it is registered on the chart's timeframe.
    src = PRELUDE + f'f() => request.security(syminfo.tickerid, "{tf}", close)\nplot(close)\n'
    assert "register_security_eval(0, input_tf_, input_tf_, false, false);" in transpile(src)


@pytest.mark.parametrize("arguments", [
    'syminfo.tickerid, "", close',
    'symbol=syminfo.tickerid, timeframe="", expression=close',
])
def test_security_empty_tf_uses_chart_timeframe(arguments):
    src = PRELUDE + f'x = request.security({arguments})\nplot(x)\n'
    cpp = transpile(src)
    compile_cpp(cpp, label="empty request timeframe")


def test_security_lower_tf_valid_literal_accepted():
    src = (
        PRELUDE
        + 'a = request.security_lower_tf(syminfo.tickerid, "1", close)\n'
    )
    transpile(src)  # no exception


def test_security_tf_kwarg_form_validated():
    src = (
        PRELUDE
        + 'x = request.security(symbol=syminfo.tickerid, timeframe="1Q", '
          'expression=close)\n'
    )
    # expectation corrected: "invalid timeframe literal" -> TradingView's own words.
    with pytest.raises(Exception, match=r"'timeframe' argument \('1Q'\) in the 'security' function"):
        transpile(src)
