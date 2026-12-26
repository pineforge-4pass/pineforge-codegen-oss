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


# A line works something out of ``size``, a later line changes ``size``, and the request stands
# below both. It has what the first line gave, as the chart has it. For each row the lines, what
# the request asks for, and its value for each of the five hours, which close at 7, 3, 9, 4 and 10.
ON_EVERY_BAR = "float size = 7.0\n"
THAT_STAYS = "var float size = 5.0\n"
WORKED_OUT_BEFORE_A_CHANGE = {
    "twice_a_number": (
        ON_EVERY_BAR + "twice = size * 2\nsize := close\n", "twice", (14,) * 5),
    # Twice what the hour before has left: 5 at first, then the closes.
    "twice_a_number_that_stays": (
        THAT_STAYS + "twice = size * 2\nsize := close\n", "twice", (10, 14, 6, 18, 8)),
    # Only 7, 9 and 10 are above all before them.
    "a_close_above_all_before_it": (
        "var float top = 0.0\nbroke = close > top ? 1 : 0\ntop := math.max(top, close)\n", "broke",
        (1, 0, 1, 0, 1)),
    "through_a_second_line": (
        ON_EVERY_BAR + "twice = size * 2\nmore = twice + 1\nsize := close\n", "more", (15,) * 5),
    "through_a_function": (
        ON_EVERY_BAR + "doubled() => size * 2\ntwice = doubled()\nsize := close\n", "twice",
        (14,) * 5),
    "a_part_of_a_tuple": (
        ON_EVERY_BAR + "pair() => [size, size * 2]\n[one, twice] = pair()\nsize := close\n",
        "twice", (14,) * 5),
    # 5 + 7, 7 + 3, 3 + 9 and 9 + 4. There is no sum of two in the first hour.
    "under_an_indicator": (
        THAT_STAYS + "both = math.sum(size, 2)\nsize := close\n", "both", (NA, 12, 10, 12, 13)),
    "the_size_of_a_list": (
        "var held = array.new<float>()\ncount = held.size()\nheld.push(close)\n", "count",
        (0, 1, 2, 3, 4)),
    "a_block_changes_it": (
        ON_EVERY_BAR + "twice = size * 2\nif close > 5.0\n    size := close\n", "twice",
        (14,) * 5),
    # Twice the close, and the close and 1 added to that.
    "a_third_line_reads_both": (
        "float size = close\ntwice = size * 2\nsize := size + 1.0\nfloat both = 0.0\n"
        "both := twice + size\n", "both", (22, 10, 28, 13, 31)),
    # Nothing changes for these: a plain copy, and what only the changing line itself reads.
    "a_plain_copy": (
        THAT_STAYS + "before = size\nsize := close\n", "before", (5, 7, 3, 9, 4)),
    "read_by_the_changing_line_alone": (
        "float size = close\ntwice = size * 2\nsize := twice + 1.0\n", "size",
        (15, 7, 19, 9, 21)),
}


@pytest.mark.parametrize("ask", [
    pytest.param("p = @\n", id="on_a_line"),
    pytest.param("asks() => @\np = asks()\n", id="in_a_function"),
])
@pytest.mark.parametrize("name", list(WORKED_OUT_BEFORE_A_CHANGE))
def test_a_request_has_what_a_line_worked_out_before_a_later_line_changed_its_source(name, ask):
    lines, expression, hours = WORKED_OUT_BEFORE_A_CHANGE[name]
    bars = _shown(
        lines + ask.replace("@", f'request.security(syminfo.tickerid, "60", {expression})'), ["p"],
        HOURS, parts=4, chart="15")
    assert [value for value, in bars] == pytest.approx(_on_the_chart(hours), nan_ok=True)
