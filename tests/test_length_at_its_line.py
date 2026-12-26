"""The length of an indicator is the one that the line of its call reads.

A script can give a name another value further down. A call above that line
takes what the name holds where the call stands, whether the length is the
name, is made from it, is kept in a function's own variable or is handed to a
function, and whether it stays the same or changes by bar. In
``request.security`` it is what the name holds there on the requested bar.
``docs/reference/support-contracts.md`` has the rule, in the
row on lengths the constructor cannot take: a length that never changes answers
the fixed-length call's values, and one that changes counts, on each call, for
that call, over the bars of the context it stands in.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu
from tests.test_requested_loop_state import _request_run, NA

HEAD = '//@version=6\nstrategy("Lengths at their lines")\n'

# ``m`` is 5 + 1 while ``n`` is 5, and 9 once ``n`` is 9.
KEPT = """
int n = 5
kept() =>
    int m = if n > 7
        n
    else
        n + 1
    ta.sma(close, m)
"""

# For each script the length that its call has on bar 0, 1, 2, ... of eighteen.
ROWS = {
    # 5 + 1, and not 9 + 1.
    "made_from_the_name": ("""
int n = 5
seen = ta.sma(close, n + 1)
n := 9
""", [6] * 18),
    "handed_to_a_function": ("""
mean(int k) => ta.sma(close, k)
int n = 5
seen = mean(n)
n := 9
""", [5] * 18),
    # 2 + 1, then doubled in the function.
    "made_on_both_sides": ("""
mean(int k) => ta.sma(close, k * 2)
int n = 2
seen = mean(n + 1)
n := 9
""", [6] * 18),
    # ``len`` got 5 + 1 before ``n`` became 9.
    "a_name_made_from_it": ("""
int n = 5
len = n + 1
seen = ta.sma(close, len)
n := 9
""", [6] * 18),
    # ``m`` got the 5 before ``n`` became 9.
    "copied_before": ("""
int n = 5
int m = 1
m := n
n := 9
seen = ta.sma(close, m)
""", [5] * 18),
    "changes_by_bar": ("""
n = bar_index < 3 ? 2 : 4
seen = ta.sma(close, n)
n := 7
""", [2] * 3 + [4] * 15),
    "made_from_one_that_changes": ("""
n = bar_index < 3 ? 2 : 4
seen = ta.sma(close, n - 1)
n := 7
""", [1] * 3 + [3] * 15),
    "handed_over_and_changes": ("""
mean(int k) => ta.sma(close, k)
n = bar_index < 3 ? 2 : 4
seen = mean(n)
n := 7
""", [2] * 3 + [4] * 15),
    # The bar chooses between 5 and 7 above the call.
    "chosen_by_bar": ("""
int n = 5
if bar_index >= 8
    n := 7
seen = ta.sma(close, n)
n := 9
""", [5] * 8 + [7] * 10),
    "kept_in_a_function_above": (
        KEPT + "seen = kept()\nn := 9\nother = kept()\n", [6] * 18),
    "kept_in_a_function_below": (
        KEPT + "other = kept()\nn := 9\nseen = kept()\n", [9] * 18),
}


@pytest.mark.parametrize("name", list(ROWS))
def test_a_call_takes_the_length_that_its_line_reads(name):
    lines, lengths = ROWS[name]
    rows = oracle.per_bar_rows(
        run_emitted_tu(transpile(HEAD + lines + "plot(seen)\n"),
                       oracle.per_bar_driver(("seen",)), opt="-O0", label=name), 1)
    # The sum of the bar's last ``length`` closes, and none before there are so many.
    windows = [
        (length, sum(oracle.CLOSES[bar + 1 - length:bar + 1]) if bar + 1 >= length else None)
        for bar, length in enumerate(lengths)
    ]
    oracle.assert_per_bar(oracle.column(rows), windows, name)


def test_a_function_that_needs_one_length_takes_that_of_its_line():
    rows = oracle.per_bar_rows(
        run_emitted_tu(
            transpile(HEAD + "int n = 1\nseen = ta.ema(close, n + 1)\nn := 5\nplot(seen)\n"),
            oracle.per_bar_driver(("seen",)), opt="-O0", label="one length at its line"), 1)
    # The length is 1 + 1. The same page, "Chart EMA warmup": na, then the
    # average of the first two closes, 10 and 12, and from there two thirds of
    # the way to each close.
    average = 11.0
    expected = [float("nan"), average]
    for close in oracle.CLOSES[2:]:
        average += (close - average) * 2 / 3
        expected.append(average)
    assert oracle.column(rows) == pytest.approx(expected, nan_ok=True)


# ``v`` is 1, 5, 9, 13 and 17 on the five hours. The mean of three hours:
# (1 + 5 + 9) / 3, (5 + 9 + 13) / 3 and (9 + 13 + 17) / 3.
OF_THREE = (NA, NA, 5, 9, 13)

# For each script the lines above the request, its payload, the lines below it
# and its value on the hours 0 to 4.
REQUESTED_ROWS = {
    "an_input_written_below": (
        "int n = input.int(3)\n", "ta.sma(v, n)", "n := 4\n", OF_THREE),
    "made_from_it": (
        "int n = input.int(2)\n", "ta.sma(v, n + 1)", "n := 4\n", OF_THREE),
    "a_name_made_from_it": (
        "int n = input.int(2)\nlen = n + 1\n", "ta.sma(v, len)", "n := 4\n", OF_THREE),
    "handed_to_a_function": (
        "mean(float x, int k) => ta.sma(x, k)\nint n = input.int(3)\n",
        "mean(v, n)", "n := 4\n", OF_THREE),
    # Two hours at first, (1 + 5) / 2 and (5 + 9) / 2, then three.
    "changes_on_the_requested_bars": (
        "n = bar_index < 3 ? 2 : 3\n", "ta.sma(v, n)", "n := 4\n", (NA, 3, 7, 9, 13)),
    "an_input_chooses": (
        "more = input.bool(true)\nint n = 2\nif more\n    n := 3\n", "ta.sma(v, n)", "", OF_THREE),
    "an_input_that_is_kept": (
        "var int n = input.int(3)\n", "ta.sma(v, n)", "", OF_THREE),
    # The first requested bar comes before the script's own lines have run.
    "a_whole_number_handed_over": (
        "mean(float x, int k) => ta.sma(x, k)\nsteps = timeframe.isdaily ? 5 : 3\n",
        "mean(v, int(steps))", "", OF_THREE),
    "one_that_is_kept_handed_over": (
        "mean(float x, int k) => ta.sma(x, k)\nvar int kept = input.int(2) + 1\n",
        "mean(v, math.max(kept, 1))", "", OF_THREE),
    # Three hours lie 4, 0 and 4 from their mean: 32 / 3, for a sample 32 / 2.
    "beside_a_setting_made_of_an_input": (
        "spread(float x, int k, bool whole) => ta.variance(x, k, whole)\n"
        "int n = input.int(3)\npopulation = not input.bool(false)\n",
        "spread(v, n, population)", "n := 4\n", (NA, NA, 32 / 3, 32 / 3, 32 / 3)),
}


@pytest.mark.parametrize("name", list(REQUESTED_ROWS))
def test_a_request_takes_the_length_that_its_line_reads(name):
    above, payload, below, expected = REQUESTED_ROWS[name]
    output = _request_run(
        HEAD + "float v = time / 900000.0 + 1.0\n" + above
        + f'row = request.security(syminfo.tickerid, "60", {payload}, '
        "lookahead = barmerge.lookahead_on)\n" + below + "plot(row)\n",
        "closed", f"{name} in a request",
    )
    hours = [line.split() for line in output.splitlines()]
    assert [float(value) for _run, _time, closed, _close, value in hours
            if closed == "1"] == pytest.approx(list(expected), nan_ok=True)
