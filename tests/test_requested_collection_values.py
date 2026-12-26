"""A collection that ``request.security`` makes takes its values from the requested bars.

``array.from(close, close[1])`` in a function that a request of the hours runs
holds the closes of two hours, whatever bars the chart has. It is the array that
the same function makes on a chart of the hours. The last test runs that chart.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile, transpile_full
from tests._compile import run_emitted_tu
from tests.test_requested_loop_state import _CHART_DRIVER, HOURS, NA, _bars, _closed_and_open_runs
from tests.test_security_chart_array_in_request import _evaluator

HEAD = """//@version=6
strategy("Collections on requested bars")
doubled = close * 2.0
second(float given) => array.from(given, given[1]).get(1)
first_of(array<float> xs) => xs.get(0) * 100.0 + xs.get(1)
number_before() =>
    xs = array.from(bar_index, bar_index[1])
    xs.get(1)
taken_out() =>
    xs = array.from(close, close[1])
    float last = xs.pop()
    last
levels = matrix.new<float>(1, 1, 7.0)
through(array<float> given) => first_of(given)
last_in(array<float> xs) => array.last(xs)
cells(matrix<float> given) => given.get(0, 0) * 100.0 + matrix.get(given, 0, 1)
price_of(map<string, float> given, string key) => given.get(key)
twofold(array<float> doubled) => doubled.get(1)
highest(array<float> levels) => levels.max()
apart(array<int> given) => (given.get(0) - given.get(1)) * 10.0
last_of(array<int> given) =>
    int n = given.size()
    given.get(n - 1)
method gap(array<float> pair) => pair.get(0) - pair.get(1)
"""

# The last close of the hour before each of the five hours.
BEFORE = (NA, 7.0, 3.0, 9.0, 4.0)

# The lines of a function, or a payload that needs none, and the value for a
# close of an hour and the last close of the hour before.
SHAPES = {
    "an_array": ("""
    xs = array.from(close, close[1])
    xs.get(0) * 100.0 + xs.get(1)""", lambda close, before: close * 100 + before),
    "an_array_of_one_value": ("""
    xs = array.new<float>(2, close[1])
    xs.get(0) * 100.0 + xs.get(1)""", lambda close, before: before * 101),
    "a_matrix": ("""
    m = matrix.new<float>(1, 2, close[1])
    m.get(0, 0) * 100.0 + m.get(0, 1)""", lambda close, before: before * 101),
    "a_map": ("""
    m = map.new<string, float>()
    m.put("before", close[1])
    m.get("before")""", lambda close, before: before),
    # The call gives back what the key held, so it can stand in a declaration.
    "a_map_filled_by_a_declaration": ("""
    m = map.new<string, float>()
    float held = m.put("before", close[1])
    m.get("before")""", lambda close, before: before),
    "a_script_series_in_an_array": ("""
    xs = array.from(close, doubled[1])
    xs.get(0) * 100.0 + xs.get(1)""", lambda close, before: close * 100 + before * 2),
    "a_script_series_in_a_matrix": ("""
    m = matrix.new<float>(1, 2, doubled[1])
    m.get(0, 0) * 100.0 + m.get(0, 1)""", lambda close, before: before * 2 * 101),
    "a_script_series_in_a_map": ("""
    m = map.new<string, float>()
    float held = m.put("before", doubled[1])
    m.get("before")""", lambda close, before: before * 2),
    "a_series_of_the_function": ("""
    float x = close * 2.0
    xs = array.from(x, x[1])
    xs.get(0) * 100.0 + xs.get(1)""", lambda close, before: close * 200 + before * 2),
    # The mean of the closes of two hours.
    "an_indicator_in_an_array": ("""
    xs = array.from(close, ta.sma(close, 2))
    xs.get(0) * 100.0 + xs.get(1)""",
                                 lambda close, before: close * 100 + (close + before) / 2),
    "an_indicator_in_a_matrix": ("""
    m = matrix.new<float>(1, 2, ta.sma(close, 2))
    m.get(0, 0) * 100.0 + m.get(0, 1)""", lambda close, before: (close + before) / 2 * 101),
    "an_indicator_in_a_map": ("""
    m = map.new<string, float>()
    float held = m.put("mean", ta.sma(close, 2))
    m.get("mean")""", lambda close, before: (close + before) / 2),
    # Ten for one hour. The first hour has none before it.
    "whole_numbers": ("""
    xs = array.from(bar_index, bar_index[1])
    (xs.get(0) - xs.get(1)) * 10.0""", lambda close, before: before * 0 + 10),
    # ``row`` is also the script's variable that takes the request.
    "whole_numbers_under_a_name_of_the_script": ("""
    row = array.from(bar_index, bar_index[1])
    (row.get(0) - row.get(1)) * 10.0""", lambda close, before: before * 0 + 10),
    "a_whole_number_handed_back": (
        "(bar_index - number_before()) * 10.0", lambda close, before: before * 0 + 10),
    # 10 above the hour before and 1 above 5.
    "yes_or_no": ("""
    xs = array.from(close > close[1], close > 5.0)
    (xs.get(0) ? 10.0 : 0.0) + (xs.get(1) ? 1.0 : 0.0)""",
                  lambda close, before: 10.0 * (close > before) + (close > 5)),
    # 10 above the hour before and 1 below it.
    "texts_that_can_be_missing": ("""
    m = matrix.new<string>(1, 1, close > close[1] ? "above" : na)
    xs = array.from("none", close < close[1] ? "below" : na)
    (m.get(0, 0) == "above" ? 10.0 : 0.0) + (xs.get(1) == "below" ? 1.0 : 0.0)""",
                                  lambda close, before: 10.0 * (close > before) + (close < before)),
    "without_a_function": ("array.from(close, close[1]).get(1)", lambda close, before: before),
    "a_parameter": ("second(close)", lambda close, before: before),
    "an_array_handed_on": ("""
    xs = array.from(close, close[1])
    first_of(xs)""", lambda close, before: close * 100 + before),
    "an_element_taken_out": ("float(taken_out())", lambda close, before: before),
    # In a function a collection has the name of the parameter it is given to.
    "an_array_under_another_name": ("""
    ys = array.from(close, close[1])
    first_of(ys)""", lambda close, before: close * 100 + before),
    "an_array_handed_on_twice": ("""
    ys = array.from(close, close[1])
    through(ys)""", lambda close, before: close * 100 + before),
    "an_array_made_in_the_call": (
        "first_of(array.from(close, close[1]))", lambda close, before: close * 100 + before),
    "a_matrix_under_another_name": ("""
    m = matrix.new<float>(1, 2, close[1])
    cells(m)""", lambda close, before: before * 101),
    "a_map_under_another_name": ("""
    m = map.new<string, float>()
    float held = m.put("before", close[1])
    price_of(m, "before")""", lambda close, before: before),
    # Both functions call their array ``xs``: 100 * close + 1 and the close before.
    "one_name_in_two_functions": ("""
    ys = array.from(close, 1.0)
    zs = array.from(2.0, close[1])
    first_of(ys) + last_in(zs)""", lambda close, before: close * 100 + 1 + before),
    # The caller has a list of texts of that name. 5 is not above 5.
    "a_parameter_called_like_a_list_of_the_caller": ("""
    xs = array.from(close > 5.0 ? "above" : "below")
    ys = array.from(close, close[1])
    xs.get(0) == "above" ? first_of(ys) : 0.0""",
                                                     lambda close, before:
                                                     close * 100 + before if close > 5 else 0.0),
    "a_parameter_called_like_a_number_of_the_script": ("""
    ys = array.from(close, close[1])
    twofold(ys)""", lambda close, before: before),
    # No close is below 2, so it is the larger one.
    "a_parameter_called_like_a_matrix_of_the_script": ("""
    ys = array.from(close, 1.0)
    highest(ys)""", lambda close, before: close),
    "whole_numbers_under_another_name": ("""
    ns = array.from(bar_index, bar_index[1])
    apart(ns)""", lambda close, before: before * 0 + 10),
    "a_whole_number_of_an_array_handed_on": ("""
    ns = array.from(bar_index, bar_index[1])
    (bar_index - last_of(ns)) * 10.0""", lambda close, before: before * 0 + 10),
    "a_method_of_the_script": ("""
    ys = array.from(close, close[1])
    ys.gap()""", lambda close, before: close - before),
}

# How the chart's own values are spelled in C++.
CHART = re.compile(r"\b(?:_s_close|_ta_\w+|doubled|levels|bar_index|given)\b")


def _function(name: str) -> str:
    text = SHAPES[name][0]
    return f"{name}() =>{text}\n" if text.startswith("\n") else ""


def _payload(name: str) -> str:
    return f"{name}()" if _function(name) else SHAPES[name][0]


def _script(name: str) -> str:
    return (HEAD + _function(name)
            + f'row = request.security(syminfo.tickerid, "60", {_payload(name)}, '
            + "lookahead = barmerge.lookahead_on)\nplot(row)\n")


def _value(name: str, hour: int, part: int) -> float:
    return SHAPES[name][1](HOURS[hour][part], BEFORE[hour])


@pytest.mark.parametrize("name", list(SHAPES))
def test_the_evaluator_reads_nothing_of_the_chart(name):
    result = transpile_full(_script(name))
    assert not [d.message for d in result["diagnostics"] if "on the chart's bar" in d.message]
    assert not CHART.findall(_evaluator(result["cpp"]))


def _check_the_hours(source: str, label: str, wanted) -> None:
    """The run "closed" works an hour out once, with its last close. The run
    "open" works it out on each of its four chart bars."""
    output = _closed_and_open_runs(source, label)
    values = {"closed": [], "open": []}
    for line in output.splitlines():
        run, _timestamp, closed, _close, value = line.split()
        if run == "open" or closed == "1":
            values[run].append(float(value))
    assert values["closed"] == pytest.approx(
        [wanted(hour, 3) for hour in range(5)], nan_ok=True)
    assert values["open"] == pytest.approx(
        [wanted(hour, part) for hour in range(5) for part in range(4)], nan_ok=True)


@pytest.mark.parametrize("name", list(SHAPES))
def test_the_values_are_those_of_the_requested_bars(name):
    _check_the_hours(_script(name), f"{name} on requested bars",
                     lambda hour, part: _value(name, hour, part))


def test_an_array_of_the_script_is_the_same_one_under_another_name():
    """The lines that fill an array are repeated for the request, which keeps
    a copy of it. A function that is given the array reads the same."""
    def evaluator(payload):
        cpp = transpile('//@version=6\nstrategy("A collection of the script")\n'
                        "prices = array.from(close)\nprices.set(0, high)\n"
                        "read_from(array<float> given) => given.get(0)\n"
                        f'row = request.security(syminfo.tickerid, "60", {payload})\nplot(row)\n')
        # The temporaries are numbered over the whole script.
        return re.sub(r"_\d+\b", "", _evaluator(cpp))

    itself = evaluator("prices.get(0)")
    assert re.search(r"\b_sec0_prices\b", itself)
    assert evaluator("read_from(prices)") == itself


@pytest.mark.parametrize("kind, lines, read", [
    ("matrix<float>", "prices = matrix.new<float>(1, 1, close)\n", "get(0, 0)"),
    ("map<string, float>",
     'prices = map.new<string, float>()\nprices.put("last", close)\n', 'get("last")'),
])
def test_a_matrix_or_a_map_of_the_script_is_filled_on_the_requested_bars(kind, lines, read):
    # expectation corrected: the chart's own collection -> the hour's, because the
    # lines above a request run on its bars, as recorded on TradingView
    # (tests/test_requested_lines_above_the_call.py). By its name and through a
    # function that is given it, it holds the close of the hour: close * 100 + close.
    _check_the_hours(
        '//@version=6\nstrategy("A collection of the script")\n' + lines
        + f"read_from({kind} given) => given.{read}\n"
        + f'row = request.security(syminfo.tickerid, "60", prices.{read} * 100.0 + '
          "read_from(prices), lookahead = barmerge.lookahead_on)\nplot(row)\n",
        f"a {kind} of the script", lambda hour, part: HOURS[hour][part] * 101.0)


def test_a_chart_of_the_hours_gives_the_same_values():
    output = run_emitted_tu(
        transpile(HEAD + "".join(map(_function, SHAPES))
                  + "".join(f"{name}_row = {_payload(name)}\n" for name in SHAPES)
                  + "plot(an_array_row)\n"),
        _CHART_DRIVER
        .replace("@VALUES@", " << ' ' << ".join(
            f"pf_test_value(strategy.{name}_row)" for name in SHAPES))
        .replace("@BARS@", _bars([closes[-1] for closes in HOURS], 60)),
        opt="-O0", label="collections on a chart",
    )
    hours = [line.split() for line in output.splitlines()]
    assert len(hours) == 5
    for column, name in enumerate(SHAPES):
        assert [float(values[column]) for values in hours] == pytest.approx(
            [_value(name, hour, 3) for hour in range(5)], nan_ok=True), name
