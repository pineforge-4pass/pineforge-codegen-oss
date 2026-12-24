"""What only the chart knows is reported wherever a request comes to it.

A request runs the lines of the script on the requested bars. The position, the
orders and the trades belong to the chart alone, so a request that comes to one
of them has the chart's value. The script's author is told where that stands: in
the request itself, in a function that it calls, or in a line above it that
leads to its value (``pineforge_codegen/codegen/request_sources.py``).

The mark ``^`` in a script below stands ahead of each name that is reported. It
is taken out before the script is translated.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile_full

HEAD = '//@version=6\nstrategy("The strategy in a request")\n'
VALUE, ORDER = "PF-W3014", "PF-W3015"


def _request(expression: str) -> str:
    return f'x = request.security(syminfo.tickerid, "60", {expression})\nplot(x)\n'


# Each script makes one request.
REPORTED = {
    "in_the_request": _request("^strategy.position_size"),
    "under_a_built_in_call": _request("nz(^strategy.openprofit) + close"),
    "two_of_them": _request("^strategy.wintrades / ^strategy.closedtrades"),
    "of_one_trade": _request("^strategy.closedtrades.profit(0)"),
    "the_size_of_an_order": _request("^strategy.default_entry_qty(close)"),
    "in_an_array_of_a_lower_timeframe": """
x = request.security_lower_tf(syminfo.tickerid, "5", ^strategy.equity)
plot(x.size())
""",
    # Two calls of one function stand for one place.
    "in_a_function": """
worth(v) => v + ^strategy.equity
""" + _request("worth(close) + worth(open)"),
    "in_a_function_of_a_function": """
held() => ^strategy.position_size
both(v) => v + held()
""" + _request("both(close)"),
    "in_what_a_function_is_given": """
ask(v) => request.security(syminfo.tickerid, "60", v + close)
x = ask(^strategy.equity)
plot(x)
""",
    "in_a_variable": """
held = ^strategy.position_size
twice = held * 2.0
""" + _request("twice + close"),
    "in_the_condition_of_a_write": """
s = 0.0
if ^strategy.position_size > 0.0
    s := close
""" + _request("s"),
    # The second arm runs only where the first one doesn't.
    "in_the_condition_of_an_arm_above": """
t = 0.0
s = 0.0
switch
    ^strategy.position_size > 0.0 => t := open
    close > open => s := close
plot(t)
""" + _request("s"),
    "in_how_often_a_loop_runs": """
s = 0.0
for i = 0 to ^strategy.closedtrades
    s := s + close
""" + _request("s"),
    "in_what_ends_a_loop": """
s = 0.0
for i = 1 to 3
    if ^strategy.opentrades > i
        break
    s := s + close
""" + _request("s"),
    "in_a_list": """
seen = array.new<float>()
seen.push(^strategy.equity)
""" + _request("seen.sum()"),
    "in_a_list_that_a_function_fills": """
note(array<float> list) =>
    list.push(^strategy.equity)
seen = array.new<float>()
note(seen)
""" + _request("seen.sum()"),
    "in_a_line_of_the_function_around_the_request": """
ask() =>
    held = ^strategy.position_size
    held := held * 2.0
    request.security(syminfo.tickerid, "60", held)
x = ask()
plot(x)
""",
}

NOT_REPORTED = {
    # A request sees only the lines above its call.
    "a_line_below_the_request": "var float s = 0.0\n" + _request("s") + "s := strategy.equity\n",
    "a_function_that_the_request_does_not_call": """
worth(v) => v + strategy.equity
plot(worth(close))
""" + _request("close"),
    # The function reads the number it is given, and leaves it as it is.
    "a_function_that_is_given_the_same_number": """
total = close * 2.0
worth(v) => v + strategy.equity
plot(worth(total))
""" + _request("total"),
    "the_condition_of_an_arm_below": """
t = 0.0
s = 0.0
switch
    close > open => s := close
    strategy.position_size > 0.0 => t := open
plot(t)
""" + _request("s"),
    # The chart runs these lines too, and places the order there.
    "an_order_in_a_line_above": """
s = 0.0
if close > open
    s := close
    strategy.entry("L", strategy.long)
""" + _request("s"),
    "an_order_in_a_function_of_a_line_above": """
trade(v) =>
    strategy.entry("L", strategy.long)
    v * 2.0
s = trade(close)
""" + _request("s"),
    "an_order_in_a_line_of_the_function_around_the_request": """
ask() =>
    s = 0.0
    if close > open
        s := close
        strategy.entry("L", strategy.long)
    request.security(syminfo.tickerid, "60", s)
x = ask()
plot(x)
""",
    # The rate of the requested bar's day.
    "a_conversion": _request("strategy.convert_to_account(close)"),
}


def _marked(script: str) -> tuple[str, list[tuple[int, int, str]]]:
    """``script`` without its marks, and the line, the column and the name
    behind each of them."""
    lines, marks = script.split("\n"), []
    for number, text in enumerate(lines, 1):
        while (at := text.find("^")) >= 0:
            text = text[:at] + text[at + 1:]
            marks.append((number, at + 1, re.match(r"[\w.]+", text[at:]).group()))
        lines[number - 1] = text
    return "\n".join(lines), marks


def _reported(script: str) -> list[tuple]:
    return [(d.location.line, d.location.col, d.code, d.args)
            for d in transpile_full(script)["diagnostics"] if d.code in (VALUE, ORDER)]


def _line_of_the_request(script: str) -> int:
    return next(number for number, text in enumerate(script.split("\n"), 1) if "request." in text)


@pytest.mark.parametrize("name", list(REPORTED))
def test_a_value_of_the_strategy_is_reported_where_it_stands(name):
    script, marks = _marked(HEAD + REPORTED[name])
    request = _line_of_the_request(script)
    assert _reported(script) == [
        (line, col, VALUE, {"line": request, "name": value}) for line, col, value in marks]


@pytest.mark.parametrize("name", list(NOT_REPORTED))
def test_nothing_is_reported_that_the_request_does_not_come_to(name):
    assert _reported(HEAD + NOT_REPORTED[name]) == []


def test_an_order_in_a_function_of_the_request_is_reported():
    script, ((line, col, value), (below, at, order)) = _marked(HEAD + """
both(v) =>
    if ^strategy.position_size == 0.0
        ^strategy.entry("L", strategy.long)
    v * 2.0
""" + _request("both(close)"))
    request = _line_of_the_request(script)
    assert _reported(script) == [
        (line, col, VALUE, {"line": request, "name": value}),
        (below, at, ORDER, {"line": request, "name": order})]


def test_each_request_is_told_apart():
    script, ((line, col, value),) = _marked(HEAD + """
held = ^strategy.position_size
x = request.security(syminfo.tickerid, "60", held + close)
y = request.security(syminfo.tickerid, "240", held)
plot(x + y)
""")
    first = _line_of_the_request(script)
    assert _reported(script) == [
        (line, col, VALUE, {"line": request, "name": value}) for request in (first, first + 1)]
