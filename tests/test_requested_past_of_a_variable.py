"""The past of a variable that other lines write belongs to the requested bar.

``held[1]``, in the expression of ``request.security`` or in a line that fills
a variable it reads, is what the line left on the requested bar before. What
stands beside it under a built-in call is worked out on the requested bar too.

Recorded on TradingView: under a built-in call ``s[1]`` reads the requested hour
before (``test_e2e_security_global_under_builtin.py``), and the past of a copy of
a variable that other lines write is the requested bars'
(``test_issue_393_security_relations.py``).
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile, transpile_full
from tests._compile import compile_cpp
from tests.test_requested_loop_state import _closed_and_open_runs, HOUR_MS, NA

# ``counts()`` is the number of the hour and the quarters before it: 1, 2 + 4,
# 3 + 8, 4 + 12 and 5 + 16 on the five hours.
HEAD = """//@version=6
strategy("The past of a variable on requested bars")
frame = input.timeframe("60", "Frame")
counts() =>
    var int n = 0
    n += 1
    n + time / 900000.0
atr = ta.atr(2)
mean = ta.sma(close, 2)
var float trail = na
trail := math.max(nz(trail[1]), close - atr * 0.5)
var float smooth = na
smooth := nz(smooth[1] * 0.5 + mean)
float held = 0.0
held := close * 2.0
array<float> samples = array.from(held[1], open)
"""

# For each row the expression of the request and its value on the hours 0 to 4.
# They close at 7, 3, 9, 4 and 10.
ROWS = {
    # Their true ranges are 6, 6, 7, 7 and 7, so ``atr`` is na, 6, 6.5, 6.75 and
    # 6.875. ``trail`` is the largest so far of 0, 5.75, 0.625 and 6.5625. With
    # the function 0 + 6, 5.75 + 11, 5.75 + 16 and 6.5625 + 21.
    "a_trail_and_a_function": ("trail + nz(counts())", (NA, 6, 16.75, 21.75, 27.5625)),
    # ``mean`` is na, 5, 6, 6.5 and 7, and half of the hour before goes on top:
    # 5, 6 + 2.5, 6.5 + 4.25 and 7 + 5.375. ``nz`` makes 0 of hour 0.
    "an_indicator": ("smooth", (0, 5, 8.5, 10.75, 12.375)),
    # Twice the close of the hour before: 6 + 14, 11 + 6, 16 + 18 and 21 + 8.
    "a_function": ("nz(counts() + held[1])", (0, 20, 17, 34, 29)),
    "an_array": ("samples.get(0)", (NA, 14, 6, 18, 8)),
}


@pytest.mark.parametrize("name, timeframe", [
    *((name, '"60"') for name in ROWS),
    # A timeframe from an input changes nothing.
    ("a_trail_and_a_function", "frame"),
])
def test_what_stands_beside_it_is_worked_out_on_the_requested_bar(name, timeframe):
    """The run "closed" works an hour out with its last close. The run "open"
    works it out on each of its four chart bars, and ends it at the same value."""
    expression, values = ROWS[name]
    source = (
        HEAD + f"row = request.security(syminfo.tickerid, {timeframe}, {expression}, "
        "lookahead = barmerge.lookahead_on)\nplot(row)\n")
    assert not [d.message for d in transpile_full(source)["diagnostics"]
                if "on the chart's bar" in d.message]
    output = _closed_and_open_runs(source, f"{name} beside the past of a variable")
    hours = {"closed": [], "open": []}
    for line in output.splitlines():
        run, timestamp, closed, _close, value = line.split()
        if closed == "1":
            hours[run].append((int(timestamp) // HOUR_MS, float(value)))
    for run in ("closed", "open"):
        assert [hour for hour, _ in hours[run]] == list(range(5)), run
        assert [value for _, value in hours[run]] == pytest.approx(
            list(values), nan_ok=True), run


def test_a_timeframe_that_changes_keeps_a_past_for_each_of_its_values():
    # ``counts()`` keeps state, so nothing in this request may need the chart.
    cpp = transpile(
        HEAD + 'row = request.security(syminfo.tickerid, close > open ? "45" : "60", '
        "counts() + nz(held[1]))\nplot(row)\n")
    assert "_sec0_held[1]" in cpp and "_sec1_held[1]" in cpp
    compile_cpp(cpp, label="the past of a variable at a timeframe that changes")
