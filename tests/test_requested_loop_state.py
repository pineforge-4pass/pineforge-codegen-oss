"""A loop in a function that ``request.security`` runs keeps state on the requested bars.

The function runs there as it does on a chart of that timeframe. Each written
call has one state. A ``var``, in the loop or in a function that it calls, is
written by every pass. A built-in indicator is brought forward once for each
bar, by the last pass that calls it; a few of them count every call, as a
``var`` does. A history holds one slot for each bar, with the last pass's value.
A requested bar that is still open is worked out again on every chart bar, and
each time it starts from what the bar before it left.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import CompileError
from tests._compile import run_emitted_tu, with_unfinished_requested_bars

HEAD = """//@version=6
strategy("Loop state on requested bars")
adds(float v) =>
    var float total = 0.0
    total += v
    total
adds_in_a_loop(float v) =>
    float t = 0.0
    for j = 1 to 2
        t := ta.cum(v)
    t
sum_of(float v) => ta.cum(v)
two_lines(float v) =>
    float a = v * 2.0
    a + 1.0
doubled(float v) => v + v
slot_before(float v) => v[1]
passed_on(float w) =>
    float b = slot_before(w)
    b
passed_on_by_name(float v) =>
    float b = slot_before(v)
    b
own_slot_before(float v) =>
    float x = v
    x[1]
"""

# The closes of five hours, one for each 15 minutes. Open, high and low are the
# close. The second and the fourth hour are above 5 only while they are open.
HOURS = (
    (3.0, 9.0, 5.0, 7.0),
    (8.0, 4.0, 2.0, 3.0),
    (5.0, 8.0, 10.0, 9.0),
    (11.0, 5.0, 6.0, 4.0),
    (5.0, 8.0, 11.0, 10.0),
)
HOUR_MS = 3_600_000
NA = float("nan")

# For each function the lines after ``float s = 0.0`` (it returns ``s``) and its
# value on the hours 0 to 4. ``time / 360000.0`` is 10 on hour 1, 20 on hour 2.
# TradingView's steps are recorded on requested hours for every shape but the
# last four.
SHAPES = {
    # The last pass adds 3 to what the hour before left.
    "an_indicator": ("""
    for i = 1 to 3
        s := ta.cum(i)""", (3, 6, 9, 12, 15)),
    # The last passes give 3, 13, 23, 33, 43: the mean of three hours.
    "a_moving_average": ("""
    for i = 1 to 3
        s := ta.sma(time / 360000.0 + i, 3)""", (NA, NA, 13, 23, 33)),
    # 1 + 2 + 3 for each hour.
    "a_var": ("""
    for i = 1 to 3
        var float n = 0.0
        n += i
        s := n""", (6, 12, 18, 24, 30)),
    # Three times the last pass of the hour before: 3, 13, 23, 33.
    "a_history": ("""
    for i = 1 to 3
        float x = time / 360000.0 + i
        s += x[1]""", (NA, 9, 39, 69, 99)),
    # The sum as the hour before left it.
    "an_indicators_history": ("""
    for i = 1 to 3
        s := ta.cum(i)[1]""", (NA, 3, 6, 9, 12)),
    # 1 + 2 + 3 for each hour.
    "a_function": ("""
    for i = 1 to 3
        s := adds(i)""", (6, 12, 18, 24, 30)),
    # Each call has its own sum: 1 + 2 + 3, and 100 * (1 + 1 + 1), for each hour.
    "two_calls": ("""
    for i = 1 to 3
        s := adds(i) + 100.0 * adds(1.0)""", (306, 612, 918, 1224, 1530)),
    # Six passes in all. The last one adds 3.
    "a_function_with_a_loop": ("""
    for i = 1 to 3
        s := adds_in_a_loop(i)""", (3, 6, 9, 12, 15)),
    # (2 + 1) + (4 + 1) + (6 + 1) on every hour.
    "a_function_without_memory": ("""
    for i = 1 to 3
        s += two_lines(i)""", (15, 15, 15, 15, 15)),
    # Twice the sum that grows by 3.
    "an_indicator_read_twice": ("""
    for i = 1 to 3
        s := doubled(ta.cum(i))""", (6, 12, 18, 24, 30)),
    # Read twice, called once: 2 * (1 + 2 + 3) for each hour.
    "a_call_read_twice": ("""
    for i = 1 to 3
        s := doubled(adds(i))""", (12, 24, 36, 48, 60)),
    # The argument of the last pass of the hour before.
    "an_argument_passed_on": ("""
    for i = 1 to 3
        s := passed_on(time / 360000.0 + i)""", (NA, 3, 13, 23, 33)),
    "a_functions_own_history": ("""
    for i = 1 to 3
        s := own_slot_before(time / 360000.0 + i)""", (NA, 3, 13, 23, 33)),
    # The last pass passes on what the second one set: 2.5, 12.5, 22.5, 32.5.
    "a_float_from_zero": ("""
    float v = 0
    for i = 1 to 3
        s := slot_before(v)
        v := time / 360000.0 + i + 0.5""", (NA, 2.5, 12.5, 22.5, 32.5)),
    # 3 * (1 + 2) for each hour.
    "nested": ("""
    for i = 1 to 3
        for j = 1 to 2
            s := adds(j)""", (9, 18, 27, 36, 45)),
    # The last pass adds 3.
    "a_while": ("""
    int i = 0
    while i < 3
        i += 1
        s := ta.cum(i)""", (3, 6, 9, 12, 15)),
    # One value for each 15 minutes. An hour counts, with 6, when its close is
    # above 5: what an open hour added is gone when it ends at 5 or below.
    "a_condition": ("""
    for i = 1 to 3
        if close > 5.0
            s := adds(i)""", ((0, 6, 0, 6), (12, 0, 0, 0), (0, 12, 12, 12),
                              (18, 0, 18, 0), (0, 18, 18, 18))),
    # Every call notes an occurrence, so the one before the last is the second
    # pass's of the last hour above 5: 2, 12, 22, 32 or 42.
    "an_indicator_that_counts_calls": ("""
    for i = 1 to 3
        s := ta.valuewhen(close > 5.0, time / 360000.0 + i, 1)""", (
        (NA, 2, NA, 2), (12, 2, 2, 2), (2, 22, 22, 22), (32, 22, 32, 22), (22, 42, 42, 42))),
    # As outside a loop: the volume so far, 1 to 4, is added in an hour above
    # the close of the hour before (7, 3, 9, 4) and taken off in one below it.
    "a_variable": ("""
    for i = 1 to 3
        s := ta.obv""", ((NA, NA, NA, NA), (1, -2, -3, -4), (-3, -2, -1, 0),
                         (1, -2, -3, -4), (-3, -2, -1, 0))),
    # Recorded on a chart: the last pass that calls the function counts.
    "a_function_with_the_call": ("""
    for i = 1 to 3
        s := sum_of(i)""", (3, 6, 9, 12, 15)),
    # The second pass is the last one that calls it, as recorded on a chart.
    "a_pass_without_the_call": ("""
    for i = 1 to 3
        if i <= 2
            s := ta.cum(i)""", (2, 4, 6, 8, 10)),
    # The counter and a parameter are spelled like the parameter they are passed
    # to. The arguments of the last pass of the hour before: 3 + 10 * (3 + 1).
    "names_like_the_parameter": ("""
    for v = 1 to 3
        s := slot_before(v) + 10.0 * passed_on_by_name(v + 1)""", (NA, 43, 43, 43, 43)),
    # The length changes from pass to pass and from hour to hour. The last pass
    # counts, with its own length: the mean of 3 closes in an even hour and of
    # 4 in an odd one. Hour 2 begins at (7 + 3 + 5) / 3, hour 3 at
    # (7 + 3 + 9 + 11) / 4 and hour 4 at (9 + 4 + 5) / 3.
    "a_length_that_the_loop_changes": ("""
    int n = bar_index % 2
    for i = 1 to 3
        n += 1
        s := ta.sma(close, n)""", (
        NA, NA, (15 / 3, 18 / 3, 20 / 3, 19 / 3), (30 / 4, 24 / 4, 25 / 4, 23 / 4),
        (18 / 3, 21 / 3, 24 / 3, 23 / 3))),
}

# No recording covers the slots of these on a chart when a loop runs them.
WITHOUT_A_CHART_ROW = {
    "an_indicators_history", "an_argument_passed_on", "a_functions_own_history",
    "names_like_the_parameter",
}


def _function(name: str) -> str:
    return f"{name}() =>\n    float s = 0.0{SHAPES[name][0]}\n    s\n"


def _request(name: str) -> str:
    return (f'{name}_row = request.security(syminfo.tickerid, "60", {name}(), '
            "lookahead = barmerge.lookahead_on)\n")


def _script(name: str) -> str:
    return HEAD + _function(name) + _request(name) + f"plot({name}_row)\n"


def _value(name: str, hour: int, part: int) -> float:
    value = SHAPES[name][1][hour]
    return value[part] if isinstance(value, tuple) else value


def _bars(closes, minutes: int) -> str:
    # A volume of 1 for each 15 minutes.
    return ", ".join(
        f"Bar{{{close}, {close}, {close}, {close}, {minutes / 15}, {index * minutes * 60_000}LL}}"
        for index, close in enumerate(closes)
    )


_REQUEST_DRIVER = r"""
#include <iomanip>
#include <iostream>
#include <vector>

struct Observer : GeneratedStrategy {
    const char* tag = "";

    void evaluate_security(int sec_id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(sec_id, bar, complete);
        std::cout << tag << ' ' << bar.timestamp << ' ' << complete
                  << ' ' << bar.close << ' ' << _req_sec_0 << '\n';
    }
};

int main() {
    const std::vector<Bar> bars = {@BARS@};
    std::cout << std::setprecision(17);
    Observer strategy;
    strategy.tag = "@RUN@";
    strategy.run(bars.data(), bars.size(), "15", "15");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    return 0;
}
"""


def _request_run(source: str, run: str, label: str) -> str:
    """The evaluations of the script's request over ``HOURS``, tagged ``run``."""
    return run_emitted_tu(
        transpile(source),
        _REQUEST_DRIVER
        .replace("@BARS@", _bars([close for hour in HOURS for close in hour], 15))
        .replace("@RUN@", run),
        opt="-O0", label=label,
    )


def _closed_and_open_runs(source: str, label: str) -> str:
    """The run "closed" of the script as it is, the run "open" with gaps on."""
    return (_request_run(source, "closed", label)
            + _request_run(with_unfinished_requested_bars(source), "open", label))


_CHART_DRIVER = r"""
#include <iomanip>
#include <iostream>
#include <type_traits>
#include <vector>

template <class T> static double pf_test_value(const T& value) {
    if constexpr (std::is_arithmetic_v<T>) return static_cast<double>(value);
    else return static_cast<double>(value[0]);
}

int main() {
    const std::vector<Bar> bars = {@BARS@};
    std::cout << std::setprecision(17);
    for (std::size_t count = 1; count <= bars.size(); ++count) {
        GeneratedStrategy strategy;
        strategy.run(bars.data(), count, "60", "60");
        if (!strategy.last_error().empty()) {
            std::cerr << strategy.last_error();
            return 1;
        }
        std::cout << @VALUES@ << '\n';
    }
    return 0;
}
"""


@pytest.mark.parametrize("name", list(SHAPES))
def test_the_function_runs_on_the_requested_bars(name):
    result = transpile_full(_script(name))
    kept_on_the_chart = [d.message for d in result["diagnostics"]
                         if "on the chart's bar" in d.message]
    assert not kept_on_the_chart


@pytest.mark.parametrize("name", list(SHAPES))
def test_each_hour_starts_from_what_the_hour_before_left(name):
    """The run "closed" works an hour out once, with its last close. The run
    "open" works it out on each of its four chart bars."""
    output = _closed_and_open_runs(_script(name), f"{name} on requested bars")
    # Each evaluation: (hour, is it closed, close, value).
    rows = {"closed": [], "open": []}
    for line in output.splitlines():
        run, timestamp, closed, close, value = line.split()
        rows[run].append((int(timestamp) // HOUR_MS, closed == "1", float(close), float(value)))

    closed_hours = [row for row in rows["closed"] if row[1]]
    assert [(hour, close) for hour, _, close, _ in closed_hours] == [
        (hour, closes[-1]) for hour, closes in enumerate(HOURS)]
    assert [row[-1] for row in closed_hours] == pytest.approx(
        [_value(name, hour, 3) for hour in range(5)], nan_ok=True)

    assert [row[:3] for row in rows["open"]] == [
        (hour, part == 3, close)
        for hour, closes in enumerate(HOURS) for part, close in enumerate(closes)]
    assert [row[-1] for row in rows["open"]] == pytest.approx(
        [_value(name, hour, part) for hour in range(5) for part in range(4)], nan_ok=True)


def test_a_chart_of_the_hours_gives_the_same_values():
    names = [name for name in SHAPES if name not in WITHOUT_A_CHART_ROW]
    output = run_emitted_tu(
        transpile(HEAD + "".join(map(_function, names))
                  + "".join(f"{name}_row = {name}()\n" for name in names)
                  + f"plot({names[0]}_row)\n"),
        _CHART_DRIVER
        .replace("@VALUES@", " << ' ' << ".join(
            f"pf_test_value(strategy.{name}_row)" for name in names))
        .replace("@BARS@", _bars([closes[-1] for closes in HOURS], 60)),
        opt="-O0", label="loop state on a chart",
    )
    hours = [line.split() for line in output.splitlines()]
    assert len(hours) == 5
    for column, name in enumerate(names):
        assert [float(values[column]) for values in hours] == pytest.approx(
            [_value(name, hour, 3) for hour in range(5)], nan_ok=True), name


def test_a_length_that_the_loop_changes_is_refused_where_it_must_be_simple():
    # ``ta.ema`` has one length for the whole run, on TradingView too.
    with pytest.raises(CompileError, match="not a stable per-run scalar"):
        transpile(HEAD + """changing() =>
    int n = 2
    float s = 0.0
    for i = 1 to 3
        s := ta.ema(close, n)
        n := 3
    s
row = request.security(syminfo.tickerid, "60", changing())
plot(row)
""")
