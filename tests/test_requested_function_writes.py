"""A function that ``request.security`` runs can write into a collection it made.

The function runs on the requested bars as it does on a chart of that timeframe.
Its array, matrix or map is made anew each time a requested bar is worked out,
so nothing is left in it from the bar before, or from the same bar while it was
still open. One that is kept with ``var`` goes on from the bar before, and a
second name or another function reaches the same array.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile, transpile_full
from tests._compile import run_emitted_tu
from tests.test_requested_loop_state import (
    _CHART_DRIVER, HOURS, NA, _bars, _closed_and_open_runs,
)

HEAD = """//@version=6
strategy("Writes on requested bars")
level = close
prices = array.new<float>(1, close)
prices.push(close)
adds(float v) =>
    var float total = 0.0
    total += v
    total
count_of(float v) =>
    counts = array.new<int>()
    counts.push(na)
    counts.push(5)
    counts.get(v > 5.0 ? 1 : 0)
filled(float v) =>
    float begin = v
    level = array.new<float>()
    level.unshift(begin)
    level.unshift(begin)
    level.sum() + level.size()
grid = matrix.new<float>(1, 1, close)
puts_one(array<float> a) =>
    a.push(1.0)
    0.0
sum_of(array<float> a) => a.sum()
"""


def _from_the_close(value) -> tuple:
    """A value for each 15 minutes of each hour."""
    return tuple(tuple(value(close) for close in hour) for hour in HOURS)


# For each function its lines and its value on the hours 0 to 4: one number, or
# one for each 15 minutes. ``time / 360000.0`` is 10 on hour 1, 20 on hour 2.
SHAPES = {
    "a_matrix": ("""
    m = matrix.new<float>(1, 2, 0.0)
    matrix.set(m, 0, 0, 4.0)
    m.set(0, 1, close)
    matrix.get(m, 0, 0) * 100.0 + m.get(0, 1)""", _from_the_close(lambda close: 400 + close)),
    "an_array": ("""
    xs = array.new<float>()
    array.push(xs, 1.0)
    xs.push(time / 360000.0)
    xs.sum()""", (1, 11, 21, 31, 41)),
    # 10 * 6 and one element, or 10 * (0 + 2) and two.
    "arms_of_an_if": ("""
    xs = array.new<float>(1, 0.0)
    if close > 5.0
        xs.set(0, 6.0)
    else
        xs.push(2.0)
    xs.sum() * 10.0 + xs.size()""", _from_the_close(lambda close: 61 if close > 5 else 22)),
    # The closes of the two hours before: none, 7, 3 + 7, 9 + 3 and 4 + 9.
    "a_loop_over_the_hours_before": ("""
    xs = array.new<float>()
    for i = 0 to 2
        xs.push(nz(close[i]))
    xs.sum()""", tuple(tuple(close + before for close in hour)
                       for hour, before in zip(HOURS, (0, 7, 10, 12, 13)))),
    # 3, 4 and 5 are left: 10 * (3 + 4) + 5.
    "a_while_that_takes_out": ("""
    xs = array.new<float>()
    for i = 1 to 5
        xs.push(i)
    while xs.size() > 3
        xs.shift()
    xs.slice(0, 2).sum() * 10.0 + xs.last()""", (75, 75, 75, 75, 75)),
    # 1 more from the indicator and 2 more from the function on each hour.
    "values_with_a_memory": ("""
    xs = array.new<float>()
    xs.push(ta.cum(1.0))
    xs.push(adds(2.0))
    xs.sum()""", (3, 6, 9, 12, 15)),
    # 3 2 1, then 3 9 2 1, 1 2 9 3, 2 9 3 and 9 3.
    "another_order": ("""
    xs = array.from(3.0, 1.0, 2.0)
    xs.sort(order.descending)
    xs.insert(1, 9.0)
    xs.reverse()
    xs.remove(0)
    xs.shift()
    xs.first() * 10.0 + xs.last()""", (93, 93, 93, 93, 93)),
    # 10 * (7 + 7 + 5), read before the array is emptied.
    "a_read_before_a_write": ("""
    xs = array.new<float>(3, 5.0)
    xs.fill(7.0, 0, 2)
    float s = xs.sum()
    xs.clear()
    s * 10.0 + xs.size()""", (190, 190, 190, 190, 190)),
    # 1000 * 4 + 100 * 1, and what is left: 2 + 10 for each hour.
    "elements_taken_out": ("""
    xs = array.from(1.0, 2.0, time / 360000.0)
    xs.push(4.0)
    float last = xs.pop()
    float first = 0.0
    first := xs.shift()
    last * 1000.0 + first * 100.0 + xs.sum()""", (4102, 4112, 4122, 4132, 4142)),
    # 10 * (1 + 2 + 8) and 1 + 2 + 4.
    "a_copy": ("""
    xs = array.from(1.0, 2.0)
    ys = xs.copy()
    ys.push(4.0)
    xs.push(8.0)
    xs.sum() * 10.0 + ys.sum()""", (117, 117, 117, 117, 117)),
    # 10 * the last value of "a", and one key.
    "a_map": ("""
    m = map.new<string, float>()
    m.put("a", 3.0)
    map.put(m, "b", 2.0)
    m.put("a", time / 360000.0)
    m.remove("b")
    m.get("a") * 10.0 + m.size()""", (1, 101, 201, 301, 401)),
    # The rows 5 6, 1 1 and 2 2: 100 * 3 + 10 * 6 + 2.
    "a_matrix_that_grows": ("""
    m = matrix.new<float>(1, 2, 1.0)
    below = matrix.new<float>(1, 2, 2.0)
    matrix.concat(m, below)
    m.add_row(0, array.from(5.0, 6.0))
    m.rows() * 100.0 + m.get(0, 1) * 10.0 + m.get(2, 0)""", (362, 362, 362, 362, 362)),
    # The array of ``filled`` is spelled like a number here and like one of the
    # script, and its number like a member of a C++ array. Each call has an array
    # of its own: 100 * 3, 10 * (4 + 4 + two elements) and 3 + 3 + two elements.
    "names": ("""
    float level = 3.0
    level * 100.0 + filled(level + 1.0) * 10.0 + filled(level)""", (408, 408, 408, 408, 408)),
    # 60 minutes. The first hour has none before it.
    "times": ("""
    ts = array.new<int>()
    ts.push(time)
    ts.push(time[1])
    (ts.get(0) - ts.get(1)) / 60000.0""", (NA, 60, 60, 60, 60)),
    # Ten for one hour. The first hour has none before it.
    "whole_numbers": ("""
    xs = array.new<int>()
    xs.push(bar_index)
    xs.push(bar_index[1])
    (xs.get(0) - xs.get(1)) * 10.0""", (NA, 10, 10, 10, 10)),
    # 5 / 2, or half of nothing.
    "integers": ("""
    float half = count_of(close) / 2
    half""", _from_the_close(lambda close: 2.5 if close > 5 else NA)),
    "a_missing_integer": ("""
    int none = na
    xs = array.new<float>()
    xs.push(none)
    xs.push(close)
    (na(xs.get(0)) ? 100.0 : 0.0) + xs.get(1)""", _from_the_close(lambda close: 100 + close)),
    # The script's array holds the close twice.
    "an_array_of_the_script": ("""
    xs = array.new<float>()
    xs.push(prices.sum())
    xs.sum()""", _from_the_close(lambda close: 2 * close)),
    # The script's matrix holds the close.
    "a_matrix_of_the_script": ("""
    xs = array.new<float>()
    xs.push(grid.get(0, 0))
    xs.sum()""", _from_the_close(lambda close: close)),
    # One element more on each hour.
    "an_array_that_stays": ("""
    var xs = array.new<float>()
    xs.push(1.0)
    xs.sum()""", (1, 2, 3, 4, 5)),
    "a_second_name": ("""
    xs = array.new<float>()
    ys = xs
    ys.push(1.0)
    xs.sum()""", (1, 1, 1, 1, 1)),
    # The array that takes the place of the first one has an element already.
    "another_value": ("""
    xs = array.new<float>()
    xs := array.from(1.0)
    xs.push(1.0)
    xs.sum()""", (2, 2, 2, 2, 2)),
    "another_function_writes": ("""
    xs = array.new<float>()
    puts_one(xs)
    xs.sum()""", (1, 1, 1, 1, 1)),
    "another_function_reads": ("""
    xs = array.new<float>()
    xs.push(1.0)
    sum_of(xs)""", (1, 1, 1, 1, 1)),
    # The first bar of a request is its first hour, however often that is worked out.
    "a_question_for_the_first_bar": ("""
    xs = array.new<float>()
    xs.push(barstate.isfirst ? 1.0 : 0.0)
    xs.sum()""", (1, 0, 0, 0, 0)),
    "a_write_on_the_first_bar": ("""
    xs = array.new<float>()
    if barstate.isfirst
        xs.push(close)
    xs.size()""", (1, 0, 0, 0, 0)),
}

# What the request asks for. A built-in call around a function changes nothing
# in it (recorded on TradingView, see ``tests/test_requested_function_lines.py``):
# one with a write among its own lines, one with all of them in a loop, and two
# that ask which bar runs.
PAYLOADS = [pytest.param(name, f"{name}()", id=name) for name in SHAPES] + [
    pytest.param(name, f"nz({name}())", id=f"{name} under nz")
    for name in ("an_array", "a_loop_over_the_hours_before",
                 "a_question_for_the_first_bar", "a_write_on_the_first_bar")
]


def _function(name: str) -> str:
    return f"{name}() =>{SHAPES[name][0]}\n"


def _request(payload: str) -> str:
    return (f'row = request.security(syminfo.tickerid, "60", {payload}, '
            "lookahead = barmerge.lookahead_on)\nplot(row)\n")


def _script(name: str, payload: str) -> str:
    return HEAD + _function(name) + _request(payload)


def _value(name: str, hour: int, part: int) -> float:
    value = SHAPES[name][1][hour]
    return value[part] if isinstance(value, tuple) else value


def _kept_on_the_chart(source: str) -> list[str]:
    return [d.message for d in transpile_full(source)["diagnostics"]
            if "on the chart's bar" in d.message]


@pytest.mark.parametrize("name, payload", PAYLOADS)
def test_the_function_runs_on_the_requested_bars(name, payload):
    assert not _kept_on_the_chart(_script(name, payload))


@pytest.mark.parametrize("name, payload", PAYLOADS)
def test_each_hour_makes_its_collections_anew(name, payload):
    """The run "closed" works an hour out once, with its last close. The run
    "open" works it out on each of its four chart bars."""
    output = _closed_and_open_runs(_script(name, payload), f"{payload} on requested bars")
    values = {"closed": [], "open": []}
    for line in output.splitlines():
        run, _timestamp, closed, _close, value = line.split()
        if run == "open" or closed == "1":
            values[run].append(float(value))
    assert values["closed"] == pytest.approx(
        [_value(name, hour, 3) for hour in range(5)], nan_ok=True)
    assert values["open"] == pytest.approx(
        [_value(name, hour, part) for hour in range(5) for part in range(4)], nan_ok=True)


def test_a_chart_of_the_hours_gives_the_same_values():
    output = run_emitted_tu(
        transpile(HEAD + "".join(map(_function, SHAPES))
                  + "".join(f"{name}_row = {name}()\n" for name in SHAPES)
                  + "plot(a_matrix_row)\n"),
        _CHART_DRIVER
        .replace("@VALUES@", " << ' ' << ".join(
            f"pf_test_value(strategy.{name}_row)" for name in SHAPES))
        .replace("@BARS@", _bars([closes[-1] for closes in HOURS], 60)),
        opt="-O0", label="writes on a chart",
    )
    hours = [line.split() for line in output.splitlines()]
    assert len(hours) == 5
    for column, name in enumerate(SHAPES):
        assert [float(values[column]) for values in hours] == pytest.approx(
            [_value(name, hour, 3) for hour in range(5)], nan_ok=True), name
