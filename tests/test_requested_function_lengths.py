"""The length of an indicator in a requested function is the one its line reads.

``request.security`` runs a function on the requested bar line by line. A local
that a later line, an arm or a loop gives another value is still the length
that it was where the indicator stands. An array or a map of the function, a
function of several lines and an indicator further down give a length as well.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests.test_requested_loop_state import _request_run, NA

HEAD = """//@version=6
strategy("Lengths in a requested function")
mean_of(float v, int k) => ta.sma(v, k)
three_or_four(float x) =>
    int n = 3
    if x > 10.0
        n := 4
    n
"""

# ``v`` is 1, 5, 9, 13 and 17 on the five hours. The mean of three hours:
# (1 + 5 + 9) / 3, (5 + 9 + 13) / 3 and (9 + 13 + 17) / 3.
OF_THREE = (NA, NA, 5, 9, 13)

# For each function the lines after ``v`` and its value on the hours 0 to 4.
ROWS = {
    "another_value_later": ("""
    int n = 3
    float a = ta.sma(v, n)
    n := 4
    a""", OF_THREE),
    # The mean of four hours is 7 on hour 3 and 11 on hour 4.
    "each_call_its_own": ("""
    int n = 3
    float a = ta.sma(v, n)
    n := 4
    nz(a) * 100.0 + nz(ta.sma(v, n))""", (0, 0, 500, 907, 1311)),
    "made_from_a_local": ("""
    int n = 2
    int m = n + 1
    n := 4
    ta.sma(v, m)""", OF_THREE),
    "handed_to_a_function": ("""
    int n = 3
    float a = mean_of(v, n)
    n := 4
    a""", OF_THREE),
    "in_an_arm": ("""
    int n = 3
    float a = 0.0
    if v > 0.0
        a := ta.sma(v, n)
        n := 4
    a""", OF_THREE),
    "an_arm_after_it": ("""
    int n = 3
    float a = ta.sma(v, n)
    if v > 5.0
        n := 4
    a + n * 0.0""", OF_THREE),
    "a_loop_after_it": ("""
    int n = 3
    float a = ta.sma(v, n)
    for i = 1 to 2
        n := n + i
    a + n * 0.0""", OF_THREE),
    # The lowest of three hours is 1, 5 and 9.
    "the_lowest": ("""
    int n = 3
    float bottom = ta.lowest(v, n)
    n := 2
    bar_index < 2 ? 0.0 : bottom""", (0, 0, 1, 5, 9)),
    # 9 - 1, 13 - 5 and 17 - 9. Here the length stays 3 on every line.
    "the_range": ("""
    int n = 3
    float top = ta.highest(v, n)
    float bottom = ta.lowest(v, n)
    bar_index < 2 ? 0.0 : top - bottom""", (0, 0, 8, 8, 8)),
    "from_an_array": ("""
    lengths = array.from(3, 5)
    ta.sma(v, lengths.get(0))""", OF_THREE),
    "from_an_array_through_a_name": ("""
    lengths = array.from(5, 3)
    int n = lengths.get(1)
    ta.sma(v, n)""", OF_THREE),
    "the_lowest_from_an_array": ("""
    lengths = array.from(3, 5)
    float bottom = ta.lowest(v, lengths.get(0))
    bar_index < 2 ? 0.0 : bottom""", (0, 0, 1, 5, 9)),
    # Three hours before the array changes, four after it.
    "from_an_array_that_changes": ("""
    lengths = array.from(3, 5)
    float a = ta.sma(v, lengths.get(0))
    lengths.set(0, 4)
    nz(a) * 100.0 + nz(ta.sma(v, lengths.get(0)))""", (0, 0, 500, 907, 1311)),
    # The first pass takes three hours, the second one four.
    "from_an_array_in_a_loop": ("""
    lengths = array.from(3, 4)
    float s = 0.0
    for i = 0 to 1
        s := s * 100.0 + nz(ta.sma(v, lengths.get(i)))
    s""", (0, 0, 500, 907, 1311)),
    "from_a_map": ("""
    lengths = map.new<string, int>()
    lengths.put("short", 3)
    ta.sma(v, lengths.get("short"))""", OF_THREE),
    # ``v`` is above 10 from hour 3 on: the mean of four hours there.
    "from_a_function": ("""
    ta.sma(v, three_or_four(v))""", (NA, NA, 5, 7, 11)),
}


def _hours(script: str, payload: str, label: str) -> list[float]:
    """The value of ``payload`` on the requested hours 0 to 4."""
    output = _request_run(
        HEAD + script + f'row = request.security(syminfo.tickerid, "60", {payload}, '
        "lookahead = barmerge.lookahead_on)\nplot(row)\n",
        "closed", label,
    )
    hours = [line.split() for line in output.splitlines()]
    return [float(value) for _run, _time, closed, _close, value in hours if closed == "1"]


@pytest.mark.parametrize("name", list(ROWS))
def test_a_length_is_the_one_its_line_reads(name):
    lines, expected = ROWS[name]
    script = "f() =>\n    float v = time / 900000.0 + 1.0" + lines + "\n"
    assert _hours(script, "f()", f"{name} as a length") == pytest.approx(
        list(expected), nan_ok=True)


def test_a_length_from_an_indicator_further_down():
    """The indicator that gives the length has one sample for each hour, also
    where its line stands below the function that takes the length."""
    script = "w = time / 900000.0 + 1.0\nhours = ta.sma(w, 3) > 5.5 ? 2 : 1\n"
    # The mean of three hours is 5 on hour 2, 9 on hour 3 and 13 on hour 4. So
    # one hour counts until hour 2, then two: (9 + 13) / 2 and (13 + 17) / 2.
    assert _hours(script, "mean_of(w, hours)", "a length from further down") == (
        pytest.approx([1, 5, 9, 11, 15]))


@pytest.mark.parametrize("read", ["lengths.get(0)", "array.get(lengths, 0)"])
def test_one_length_for_the_whole_run_does_not_come_from_an_array(read):
    # ``ta.ema`` takes one length for the whole run, on TradingView too.
    with pytest.raises(CompileError, match="simple parameter 'length'"):
        transpile(
            HEAD + "f() =>\n    lengths = array.from(3, 5)\n"
            f"    ta.ema(close, {read})\n"
            'plot(request.security(syminfo.tickerid, "60", f()))\n'
        )
