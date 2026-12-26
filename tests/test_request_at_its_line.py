"""What a request gives depends on where its line stands.

A request runs the lines above it on the requested bars, and none of the lines
below it. A list, a variable of the script and a variable of a function have
there what the lines above gave them. For a request in a function, the script's
lines above it are those above the call of the function.

Recorded on TradingView with a request of an hour on a chart of 15 minutes, the
first four rows below with 60 of 60 chart bars each. Before the first hour ends
a request gives na.
"""

from __future__ import annotations

import pytest

from tests.test_requests_in_functions import HOURS, NA, _shown

# For each row a script and what its variables show for each of the five hours.
ROWS = {
    # One push stands above the first request and two above the second.
    "a_list_made_on_every_bar": ("""
held = array.new<float>()
held.push(close)
p = request.security(syminfo.tickerid, "60", held.size())
held.push(open)
q = request.security(syminfo.tickerid, "60", held.size())
""", {"p": (1, 1, 1, 1, 1), "q": (2, 2, 2, 2, 2)}),
    # No push stands above the first request.
    "a_list_that_is_kept": ("""
var array<float> held = array.new<float>()
p = request.security(syminfo.tickerid, "60", held.size())
held.push(close)
q = request.security(syminfo.tickerid, "60", held.size())
""", {"p": (0, 0, 0, 0, 0), "q": (1, 2, 3, 4, 5)}),
    # The same with one request, in a function that is called twice.
    "a_function_called_above_and_below_a_line": ("""
var float v = 0.0
ask() => request.security(syminfo.tickerid, "60", v)
p = ask()
v := v + 1.0
q = ask()
""", {"p": (0, 0, 0, 0, 0), "q": (1, 2, 3, 4, 5)}),
    # The 100 comes too late for the request.
    "a_functions_variable_changed_below": ("""
var float v = 0.0
v := v + 1.0
more(float x) =>
    float y = x
    float r = request.security(syminfo.tickerid, "60", y)
    y := y + 100.0
    r
p = more(v)
""", {"p": (1, 2, 3, 4, 5)}),
    # Each close and 1.
    "a_functions_variable_changed_above": ("""
f() =>
    float y = close
    y := y + 1.0
    request.security(syminfo.tickerid, "60", y)
p = f()
""", {"p": (8, 4, 10, 5, 11)}),
    # The same. The function reads its own variable, not the script's.
    "a_functions_variable_called_like_the_scripts": ("""
float y = -1.0
f() =>
    float y = close
    y := y + 1.0
    request.security(syminfo.tickerid, "60", y)
p = f()
""", {"p": (8, 4, 10, 5, 11)}),
}


def _on_the_chart(hours) -> list[float]:
    """An hour's value shows from the hour's last quarter on."""
    return [NA] * 3 + [value for value in hours for _quarter in range(4)][:17]


@pytest.mark.parametrize("name", list(ROWS))
def test_a_request_runs_the_lines_above_it_and_none_below(name):
    source, expected = ROWS[name]
    bars = _shown(source, list(expected), HOURS, parts=4, chart="15")
    assert dict(zip(expected, map(list, zip(*bars)))) == {
        variable: pytest.approx(_on_the_chart(hours), nan_ok=True)
        for variable, hours in expected.items()}
