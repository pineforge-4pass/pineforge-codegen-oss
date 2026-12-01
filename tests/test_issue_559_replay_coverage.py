"""Coverage rows for request.security replay behavior (#559)."""

from __future__ import annotations

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import compile_cpp, run_emitted_tu
from tests.test_issue_495_requested_string_history import _requested_values


_SKIPPED_STRING_HISTORY = """//@version=6
strategy("skipped string history read")
txt = close == 7 ? na : str.tostring(close)
h() => close == 316 ? -1 : na(txt[1]) ? -2 : str.length(txt[1])
plot(request.security(syminfo.tickerid, "60", h(), lookahead=barmerge.lookahead_on))
"""


def test_string_history_under_default_lookahead_projection():
    # Runs the skipped-read lookahead_on script at the default historical
    # lookahead projection (provisional=False -> projection=None) and checks
    # the completed hourly bars [1:] (closes 42, 316, 2024, 5).
    assert _requested_values(_SKIPPED_STRING_HISTORY)[1:] == [-2, -1, 3, 4]


_STATEFUL_TUPLE_IN_HELPER_WHILE = """//@version=6
strategy("stateful tuple binding read inside a requested helper while loop")
g2() =>
    float s = ta.sma(open, 2)
    [s, s + 1.0]
[a, b] = g2()
h() =>
    float acc = 0.0
    int i = 0
    while i < 3
        acc := acc + a + b
        i += 1
    acc
sample = request.security(syminfo.tickerid, "60", h())
plot(sample)
"""

# Ten half-hours from midnight UTC (hourly opens: 9, 13, 11, 19, 12).
_HALF_HOUR_CLOSES = (10, 13, 12, 11, 16, 19, 14, 12, 18, 17)


def test_stateful_tuple_in_helper_while_advances_once_per_requested_bar():
    cpp = transpile(
        _STATEFUL_TUPLE_IN_HELPER_WHILE,
        filename="issue-559-stateful-tuple-in-helper-while.pine",
    )
    assert cpp.strip(), "NOT COMPARED: expected a translation unit, got empty C++"
    compile_cpp(cpp, label="issue-559-stateful-tuple-in-helper-while")
    driver = oracle.per_bar_driver(("sample",), closes=_HALF_HOUR_CLOSES, minutes=30)
    output = run_emitted_tu(
        cpp, driver, opt="-O0", label="issue-559-stateful-tuple-in-helper-while",
    )
    cells = [line.split() for line in output.splitlines()]
    # One ta.sma(open, 2) advance per hourly bar on opens (9, 13, 11, 19, 12):
    # hour 0 -> na; hours 1..4 -> sma 11.0, 12.0, 15.0, 15.5, summed 3 times
    # as (a + b) = (2 * sma + 1.0) inside the while loop.
    expected = (None, 69.0, 75.0, 93.0, 96.0)
    assert len(cells) == 2 * len(expected) and all(len(row) == 1 for row in cells), (
        f"NOT COMPARED: expected {2 * len(expected)} single-value chart rows, "
        f"got {len(cells)}: {cells!r}"
    )
    for hour, (row, want) in enumerate(zip(cells[1::2], expected, strict=True)):
        actual = None if row[0] == "na" else float(row[0])
        if want is None:
            assert actual is None, (hour, want, actual)
        else:
            assert actual is not None and abs(actual - want) <= 1e-9, (
                hour, want, actual
            )
