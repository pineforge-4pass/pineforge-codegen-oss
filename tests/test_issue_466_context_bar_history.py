"""#466: helper parameter history uses the bars of its execution context.

The expected values follow rules measured on TradingView with owned scripts (2026-12-05).
"""

from __future__ import annotations

import math
import warnings

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import run_emitted_tu


_START = 0
_BAR_MS = 15 * 60_000
_CHILD_MS = 5 * 60_000
_TIMES = [_START + i * _BAR_MS for i in range(16)]
_CALLS = (1, 3, 6, 7, 11, 14)
_BAR_INDEX = tuple(range(len(_TIMES)))
_HIGH = tuple(20 + i for i in range(len(_TIMES)))


def _report_cell(text):
    print(text)
    warnings.warn(text, UserWarning, stacklevel=2)


def _history_value(values, calls, bar, offset):
    """Return the value at the last call no later than ``bar - offset``."""
    previous = [j for j in calls if j <= bar - offset]
    return math.nan if not previous else values[previous[-1]]


_REQUEST_DRIVER = r"""
#include <iomanip>
#include <iostream>
#include <vector>
struct Observer : GeneratedStrategy {
    void evaluate_security(int id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(id, bar, complete);
        if (id == 0)
            std::cout << bar.timestamp << ' ' << complete << ' ' << bar.close
                      << ' ' << _req_sec_0 << '\n';
    }
};
int main() {
    Observer strategy;
    std::cout << std::setprecision(17);
    std::vector<Bar> bars = {BARS};
    strategy.run(bars.data(), bars.size(), "5", "5");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    return 0;
}
"""


def _request_rows(source, label):
    bars = [
        (
            f"Bar{{10, {20 + i}, 9, {11 if i in _CALLS else 9}, 1, "
            f"{timestamp + child * _CHILD_MS}LL}}"
        )
        for i, timestamp in enumerate(_TIMES)
        for child in range(3)
    ]
    output = run_emitted_tu(
        transpile(source),
        _REQUEST_DRIVER.replace("BARS", ",\n".join(bars)),
        opt="-O2",
        label=label,
    )
    raw = [line.split() for line in output.splitlines()]
    if not all(len(row) == 4 and row[1] in ("0", "1") for row in raw):
        message = (
            "NOT COMPARED: request rows have an unexpected shape; "
            f"observed {raw}; expected four fields and a completion flag"
        )
        _report_cell(message)
        pytest.fail(message)
    rows = [
        (int(timestamp), complete == "1", float(close), float(value))
        for timestamp, complete, close, value in raw
    ]
    completed = [row for row in rows if row[1]]
    expected = list(_TIMES)
    observed = [row[0] for row in completed]
    if observed != expected:
        message = (
            "NOT COMPARED: completed request bars differ; "
            f"observed {observed}; expected {expected}"
        )
        _report_cell(message)
        pytest.fail(message)
    for row in rows:
        if not row[1]:
            _report_cell(
                f"NOT COMPARED: provisional request row at {row[0]} "
                "was outside the measured completed-bar cells"
            )
    return {timestamp: value for timestamp, _complete, _close, value in completed}


def _chart_rows(source, label):
    bars = [
        (
            f"Bar{{10, {20 + i}, 9, {11 if i in _CALLS else 9}, 1, "
            f"{timestamp}LL}}"
        )
        for i, timestamp in enumerate(_TIMES)
    ]
    driver = r"""
#include <iomanip>
#include <iostream>
#include <vector>
struct Observer : GeneratedStrategy {
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::cout << bar.timestamp << ' ' << bar.close << ' '
                  << static_cast<double>(out) << '\n';
    }
};
int main() {
    Observer strategy;
    std::cout << std::setprecision(17);
    std::vector<Bar> bars = {BARS};
    strategy.run(bars.data(), bars.size(), "15", "15");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    return 0;
}
""".replace("BARS", ",\n".join(bars))
    output = run_emitted_tu(
        transpile(source),
        driver,
        opt="-O2",
        label=label,
    )
    raw = [line.split() for line in output.splitlines()]
    if not all(len(row) == 3 for row in raw):
        message = (
            "NOT COMPARED: chart rows have an unexpected shape; "
            f"observed {raw}; expected three fields"
        )
        _report_cell(message)
        pytest.fail(message)
    observed = [int(row[0]) for row in raw]
    if observed != _TIMES:
        message = (
            "NOT COMPARED: chart bars differ; "
            f"observed {observed}; expected {_TIMES}"
        )
        _report_cell(message)
        pytest.fail(message)
    return {int(timestamp): float(value) for timestamp, _close, value in raw}


def _assert_request_values(source, label, expected_value):
    observed = _request_rows(source, label)
    for i, timestamp in enumerate(_TIMES):
        value = observed[timestamp]
        expected = expected_value(i)
        if math.isnan(expected):
            assert math.isnan(value), (i, value)
        else:
            assert value == expected, (i, value, expected)


def _assert_chart_values(source, label, expected_value):
    observed = _chart_rows(source, label)
    for i, timestamp in enumerate(_TIMES):
        value = observed[timestamp]
        expected = expected_value(i)
        if math.isnan(expected):
            assert math.isnan(value), (i, value)
        else:
            assert value == expected, (i, value, expected)


def test_e0_conditional_local_and_parameter_history_uses_request_bars():
    source = """//@version=6
strategy("context history e0")
lag(float x) =>
    y = x
    y[2] - x[2]
out = request.security(syminfo.tickerid, "15", close > open ? lag(high) : -2, lookahead=barmerge.lookahead_on)
plot(out)
"""
    _assert_request_values(
        source,
        "context-bar history e0",
        lambda i: -2 if i not in _CALLS else (
            math.nan
            if math.isnan(_history_value(_HIGH, _CALLS, i, 2))
            else 0
        ),
    )


def test_dE_conditional_parameter_difference_uses_request_bars():
    source = """//@version=6
strategy("context history dE")
lag(float x) =>
    y = x
    y[2] - x[2]
out = request.security(syminfo.tickerid, "15", close > open ? lag(bar_index) : -999, lookahead=barmerge.lookahead_on)
plot(out)
"""
    _assert_request_values(
        source,
        "context-bar history dE",
        lambda i: -999 if i not in _CALLS else (
            math.nan
            if math.isnan(_history_value(_BAR_INDEX, _CALLS, i, 2))
            else 0
        ),
    )


def test_dY_conditional_local_copy_history_uses_request_bars():
    source = """//@version=6
strategy("context history dY")
lagY(float x) =>
    y = x
    y[2]
out = request.security(syminfo.tickerid, "15", close > open ? bar_index - lagY(bar_index) : -999, lookahead=barmerge.lookahead_on)
plot(out)
"""
    _assert_request_values(
        source,
        "context-bar history dY",
        lambda i: -999 if i not in _CALLS else (
            math.nan
            if math.isnan(_history_value(_BAR_INDEX, _CALLS, i, 2))
            else i - _history_value(_BAR_INDEX, _CALLS, i, 2)
        ),
    )


def test_dX_conditional_parameter_history_uses_request_bars():
    source = """//@version=6
strategy("context history dX")
lagX(float x) =>
    y = x
    x[2]
out = request.security(syminfo.tickerid, "15", close > open ? bar_index - lagX(bar_index) : -999, lookahead=barmerge.lookahead_on)
plot(out)
"""
    _assert_request_values(
        source,
        "context-bar history dX",
        lambda i: -999 if i not in _CALLS else (
            math.nan
            if math.isnan(_history_value(_BAR_INDEX, _CALLS, i, 2))
            else i - _history_value(_BAR_INDEX, _CALLS, i, 2)
        ),
    )


def test_u0_unconditional_local_and_parameter_history_uses_request_bars():
    source = """//@version=6
strategy("context history u0")
lag(float x) =>
    y = x
    y[2] - x[2]
out = request.security(syminfo.tickerid, "15", lag(bar_index), lookahead=barmerge.lookahead_on)
plot(out)
"""
    _assert_request_values(
        source,
        "context-bar history u0",
        lambda i: (
            math.nan
            if math.isnan(_history_value(_BAR_INDEX, range(len(_TIMES)), i, 2))
            else 0
        ),
    )


def test_u0_if_block_local_and_parameter_history_uses_request_bars():
    # As in u0 every request bar runs the call, so x[2] is two bars back. The
    # var counts the bars 6, 7 and so on.
    source = """//@version=6
strategy("context history u0 if block")
lag(float x) =>
    y = if x > 5
        var float acc = 0.0
        acc := acc + 1
        acc
    else
        0.0
    y - x[2]
out = request.security(syminfo.tickerid, "15", lag(bar_index), lookahead=barmerge.lookahead_on)
plot(out)
"""
    _assert_request_values(
        source,
        "context-bar history u0 if block",
        lambda i: math.nan if i < 2 else max(i - 5, 0) - (i - 2),
    )


def test_u0_switch_block_local_and_parameter_history_uses_request_bars():
    source = """//@version=6
strategy("context history u0 switch block")
lag(float x) =>
    y = switch
        x > 5 => x + 1
        => 0.0
    y - x[2]
out = request.security(syminfo.tickerid, "15", lag(bar_index), lookahead=barmerge.lookahead_on)
plot(out)
"""
    _assert_request_values(
        source,
        "context-bar history u0 switch block",
        lambda i: math.nan if i < 2 else (i + 1 if i > 5 else 0) - (i - 2),
    )


def test_uX_unconditional_parameter_history_uses_request_bars():
    source = """//@version=6
strategy("context history uX")
lagX(float x) =>
    y = x
    x[2]
out = request.security(syminfo.tickerid, "15", bar_index - lagX(bar_index), lookahead=barmerge.lookahead_on)
plot(out)
"""
    _assert_request_values(
        source,
        "context-bar history uX",
        lambda i: (
            math.nan
            if math.isnan(_history_value(_BAR_INDEX, range(len(_TIMES)), i, 2))
            else 2
        ),
    )


def test_f0_conditional_parameter_difference_uses_request_bars_with_lookahead_off():
    source = """//@version=6
strategy("context history f0")
lag(float x) =>
    y = x
    y[2] - x[2]
out = request.security(syminfo.tickerid, "15", close > open ? lag(bar_index) : -999)
plot(out)
"""
    _assert_request_values(
        source,
        "context-bar history f0 lookahead off",
        lambda i: -999 if i not in _CALLS else (
            math.nan
            if math.isnan(_history_value(_BAR_INDEX, _CALLS, i, 2))
            else 0
        ),
    )


def test_fX_conditional_parameter_history_uses_request_bars_with_lookahead_off():
    source = """//@version=6
strategy("context history fX")
lagX(float x) =>
    y = x
    x[2]
out = request.security(syminfo.tickerid, "15", close > open ? bar_index - lagX(bar_index) : -999)
plot(out)
"""
    _assert_request_values(
        source,
        "context-bar history fX lookahead off",
        lambda i: -999 if i not in _CALLS else (
            math.nan
            if math.isnan(_history_value(_BAR_INDEX, _CALLS, i, 2))
            else i - _history_value(_BAR_INDEX, _CALLS, i, 2)
        ),
    )


def test_g0_conditional_local_and_parameter_history_uses_chart_bars():
    source = """//@version=6
strategy("context history g0")
lag(float x) =>
    y = x
    y[2] - x[2]
out = close > open ? lag(bar_index) : -999
plot(out)
"""
    _assert_chart_values(
        source,
        "context-bar history g0",
        lambda i: -999 if i not in _CALLS else (
            math.nan
            if math.isnan(_history_value(_BAR_INDEX, _CALLS, i, 2))
            else 0
        ),
    )


def test_gX_conditional_parameter_history_uses_chart_bars():
    source = """//@version=6
strategy("context history gX")
lagX(float x) =>
    y = x
    x[2]
out = close > open ? bar_index - lagX(bar_index) : -999
plot(out)
"""
    _assert_chart_values(
        source,
        "context-bar history gX",
        lambda i: -999 if i not in _CALLS else (
            math.nan
            if math.isnan(_history_value(_BAR_INDEX, _CALLS, i, 2))
            else i - _history_value(_BAR_INDEX, _CALLS, i, 2)
        ),
    )


@pytest.mark.parametrize("depth", (1, 2), ids=("one-bar", "two-bars"))
def test_reopened_conditional_arms_keep_independent_context_bar_histories(depth):
    source = """//@version=6
strategy("context history reopened")
lag(float x) => x[DEPTH]
sample() => close > open ? nz(bar_index - lag(bar_index), 999) : -nz(bar_index - lag(bar_index), 999)
out = request.security(syminfo.tickerid, "15", sample(), lookahead=barmerge.lookahead_on)
plot(out)
""".replace("DEPTH", str(depth))
    false_calls = tuple(i for i in range(len(_TIMES)) if i not in _CALLS)

    def expected(i):
        calls = _CALLS if i in _CALLS else false_calls
        previous = _history_value(_BAR_INDEX, calls, i, depth)
        delta = 999 if math.isnan(previous) else i - previous
        return delta if i in _CALLS else -delta

    _assert_request_values(
        source,
        "context-bar history reopened conditional arms",
        expected,
    )


_DAY_MS = 24 * 60 * 60 * 1000
_HOUR_MS = 60 * 60 * 1000
_DYNAMIC_DELTAS = (
    3, -1, -3, 1, -1, -1, 3, -1, -1, -1, -3, 1, -1, -1, 1, 1,
    3, -1, 1, -3, -1, 3, -1, -1, -1, -1, -3, 1, 3, -1, -1, -1,
)


def _dynamic_feed():
    bars = []
    value = 100.0
    for day, delta in enumerate(_DYNAMIC_DELTAS):
        step = delta / 24.0
        for hour in range(24):
            close = value + step
            bars.append(
                "Bar{"
                + ", ".join(map(repr, (
                    value,
                    max(value, close),
                    min(value, close),
                    close,
                    1.0,
                    day * _DAY_MS + hour * _HOUR_MS,
                )))
                + "}"
            )
            value = close
    return bars


def _dynamic_context_values(span):
    directions = [
        sum(_DYNAMIC_DELTAS[start:start + span]) > 0
        for start in range(0, len(_DYNAMIC_DELTAS), span)
    ]
    true_calls = tuple(i for i, direction in enumerate(directions) if direction)
    false_calls = tuple(i for i, direction in enumerate(directions) if not direction)
    values = []
    for index, direction in enumerate(directions):
        calls = true_calls if direction else false_calls
        previous = [j for j in calls if j <= index - 1]
        distance = 999 if not previous else index - previous[-1]
        values.append(distance if direction else -distance)
    return values


_DYNAMIC_A_VALUES = _dynamic_context_values(1)
_DYNAMIC_B_VALUES = _dynamic_context_values(2)
_DYNAMIC_SOURCE = """//@version=6
strategy("context history dynamic timeframes")
var int counter = 0
counter += 1
A = "1D"
B = "2D"
lag(float x) => x[1]
sample() => close > open ? nz(bar_index - lag(bar_index), 999) : -nz(bar_index - lag(bar_index), 999)
h0 = request.security(syminfo.tickerid, A, sample())
h1 = request.security(syminfo.tickerid, B, sample())
tf2 = if counter % 2 == 0
    A
else
    B
h2 = request.security(syminfo.tickerid, tf2, sample())
h3 = request.security(syminfo.tickerid, close > open ? B : A, sample())
h4 = request.security(syminfo.tickerid, bar_index >= 0 ? A : B, sample())
plot(h0)
plot(h1)
plot(h2)
plot(h3)
plot(h4)
"""
# Run-time string timeframe: see test_timeframe_from_a_run_time_string_follows_the_chosen_fixed_request.


_FIXED_DYNAMIC_SOURCE = """//@version=6
strategy("context history fixed timeframes")
lag(float x) => x[1]
sample() => close > open ? nz(bar_index - lag(bar_index), 999) : -nz(bar_index - lag(bar_index), 999)
h0 = request.security(syminfo.tickerid, "1D", sample())
h1 = request.security(syminfo.tickerid, "2D", sample())
plot(h0)
plot(h1)
"""


_DYNAMIC_REQUEST_DRIVER = r"""
#include <iomanip>
#include <iostream>
#include <vector>
struct Observer : GeneratedStrategy {
    void evaluate_security(int id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(id, bar, complete);
        if (complete && id == 0)
            std::cout << "R 0 " << bar.timestamp << ' ' << bar.open << ' '
                      << bar.close << ' ' << _req_sec_0 << '\n';
        if (complete && id == 1)
            std::cout << "R 1 " << bar.timestamp << ' ' << bar.open << ' '
                      << bar.close << ' ' << _req_sec_1 << '\n';
    }
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::cout << "C " << bar.timestamp << ' '
                  << static_cast<double>(h0) << ' '
                  << static_cast<double>(h1) << ' '
                  << static_cast<double>(h2) << ' '
                  << static_cast<double>(h3) << ' '
                  << static_cast<double>(h4) << '\n';
    }
};
int main() {
    Observer strategy;
    std::cout << std::setprecision(17);
    std::vector<Bar> bars = {BARS};
    strategy.run(bars.data(), bars.size(), "60", "60");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    return 0;
}
"""


_FIXED_REQUEST_DRIVER = r"""
#include <iomanip>
#include <iostream>
#include <vector>
struct Observer : GeneratedStrategy {
    void evaluate_security(int id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(id, bar, complete);
        if (complete && id == 0)
            std::cout << "R 0 " << bar.timestamp << ' ' << bar.open << ' '
                      << bar.close << ' ' << _req_sec_0 << '\n';
        if (complete && id == 1)
            std::cout << "R 1 " << bar.timestamp << ' ' << bar.open << ' '
                      << bar.close << ' ' << _req_sec_1 << '\n';
    }
};
int main() {
    Observer strategy;
    std::cout << std::setprecision(17);
    std::vector<Bar> bars = {BARS};
    strategy.run(bars.data(), bars.size(), "60", "60");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    return 0;
}
"""


def _assert_fixed_dynamic_controls():
    output = run_emitted_tu(
        transpile(_FIXED_DYNAMIC_SOURCE),
        _FIXED_REQUEST_DRIVER.replace("BARS", ",\n".join(_dynamic_feed())),
        opt="-O2",
        label="context-bar fixed timeframe controls",
    )
    rows = [line.split() for line in output.splitlines() if line.startswith("R ")]
    expected = (("0", _DAY_MS, _DYNAMIC_A_VALUES), ("1", 2 * _DAY_MS, _DYNAMIC_B_VALUES))
    for request_id, scale, wanted in expected:
        selected = [row for row in rows if row[1] == request_id]
        completed = [row for row in selected if len(row) == 6]
        if len(completed) != len(wanted):
            message = (
                f"NOT COMPARED: request {request_id} completed rows differ; "
                f"observed {len(completed)}; expected {len(wanted)}"
            )
            _report_cell(message)
            pytest.fail(message)
        for row in completed:
            index = int(int(row[2]) // scale)
            assert float(row[5]) == wanted[index], (request_id, index, row, wanted[index])


def _dynamic_chart_rows(output, width):
    rows = [line.split() for line in output.splitlines() if line.startswith("C ")]
    expected_count = len(_DYNAMIC_DELTAS) * (_DAY_MS // _HOUR_MS)
    if len(rows) != expected_count:
        message = (
            "NOT COMPARED: dynamic timeframe chart rows differ; "
            f"observed {len(rows)}; expected {expected_count}"
        )
        _report_cell(message)
        pytest.fail(message)
    for index, row in enumerate(rows):
        timestamp = index * _HOUR_MS
        if len(row) != width or row[1] != str(timestamp):
            message = (
                f"NOT COMPARED: chart row {index} is {row}; "
                f"expected {width} fields at {timestamp}"
            )
            _report_cell(message)
            pytest.fail(message)
        values = tuple(map(float, row[2:]))
        # The tables describe completed requested bars. At each such close
        # the fixed chart column must publish that bar's independent value.
        for name, observed, period, table in (
            ("h0", values[0], _DAY_MS, _DYNAMIC_A_VALUES),
            ("h1", values[1], 2 * _DAY_MS, _DYNAMIC_B_VALUES),
        ):
            close_time = timestamp + _HOUR_MS
            if close_time % period == 0:
                expected = table[close_time // period - 1]
                assert observed == expected, (index, name, observed, expected)
        yield index, values


def test_dynamic_timeframe_controls_follow_the_selected_context():
    _assert_fixed_dynamic_controls()
    try:
        cpp = transpile(_DYNAMIC_SOURCE)
    except CompileError as error:
        pytest.fail(str(error))

    output = run_emitted_tu(
        cpp,
        _DYNAMIC_REQUEST_DRIVER.replace("BARS", ",\n".join(_dynamic_feed())),
        opt="-O2",
        label="context-bar dynamic timeframe controls",
    )
    mismatches = []
    for index, (h0, h1, h2, h3, h4) in _dynamic_chart_rows(output, 7):
        chosen_h2 = h0 if (index + 1) % 2 == 0 else h1
        chosen_h3 = h1 if _DYNAMIC_DELTAS[index // 24] > 0 else h0
        if not _same_value(h2, chosen_h2):
            mismatches.append((index, "h2", h2, chosen_h2))
        if not _same_value(h3, chosen_h3):
            mismatches.append((index, "h3", h3, chosen_h3))
        if not _same_value(h4, h0):
            mismatches.append((index, "h4", h4, h0))
    assert not mismatches, mismatches


def _same_value(observed, chosen):
    """Two cells agree when they are equal or when both are na."""
    if math.isnan(observed) or math.isnan(chosen):
        return math.isnan(observed) and math.isnan(chosen)
    return observed == chosen


_RUN_TIME_STRING_SOURCE = """//@version=6
strategy("context history run-time string timeframe")
var int counter = 0
counter += 1
A = "1D"
B = "2D"
lag(float x) => x[1]
sample() => close > open ? nz(bar_index - lag(bar_index), 999) : -nz(bar_index - lag(bar_index), 999)
h0 = request.security(syminfo.tickerid, A, sample())
h1 = request.security(syminfo.tickerid, B, sample())
tf5 = str.tostring(counter % 2 == 0 ? 1 : 2) + "D"
h5 = request.security(syminfo.tickerid, tf5, sample())
plot(h0)
plot(h1)
plot(h5)
"""


_RUN_TIME_STRING_DRIVER = r"""
#include <iomanip>
#include <iostream>
#include <vector>
struct Observer : GeneratedStrategy {
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::cout << "C " << bar.timestamp << ' '
                  << static_cast<double>(h0) << ' '
                  << static_cast<double>(h1) << ' '
                  << static_cast<double>(h5) << '\n';
    }
};
int main() {
    Observer strategy;
    std::cout << std::setprecision(17);
    std::vector<Bar> bars = {BARS};
    strategy.run(bars.data(), bars.size(), "60", "60");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    return 0;
}
"""


def test_timeframe_from_a_run_time_string_follows_the_chosen_fixed_request():
    """Measured on TradingView with owned scripts (2026-12-05): a request whose timeframe is chosen on each chart bar equals, on every chart bar, the fixed-timeframe request of the chosen timeframe.

    Form: tf5 = str.tostring(counter % 2 == 0 ? 1 : 2) + "D", the timeframe of h5.
    """
    output = run_emitted_tu(
        transpile(_RUN_TIME_STRING_SOURCE),
        _RUN_TIME_STRING_DRIVER.replace("BARS", ",\n".join(_dynamic_feed())),
        opt="-O2",
        label="context-bar run-time string timeframe",
    )
    mismatches = []
    for index, (h0, h1, h5) in _dynamic_chart_rows(output, 5):
        # The counter on chart bar index is index + 1: "1D" (h0) when even, "2D" (h1) when odd.
        chosen = h0 if (index + 1) % 2 == 0 else h1
        if not _same_value(h5, chosen):
            mismatches.append((index, "h5", h5, chosen))
    assert not mismatches, mismatches
