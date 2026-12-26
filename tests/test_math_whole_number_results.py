"""math.abs, math.max and math.min of whole numbers are whole numbers.

TradingView keeps the type of the arguments in these three functions, so it runs
a script that gives such a result to an int parameter of a script function. The
types decide, not the numbers: a quotient of two ints is an int, too. A result
counts as a float only when an argument is known to be one.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import run_emitted_tu, skip_if_no_engine_lib
from tests.test_requested_tuple_values import _bars


_HEADER = '//@version=6\nstrategy("whole numbers")\n'
_ADD = "add(int value) => value + 1\n"


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            "int size = bar_index > 1 ? -6 : 4\nplot(add(math.abs(size)))\n",
            id="abs-of-a-declared-int"),
        pytest.param(
            "int first = 3\nint second = -8\nplot(add(math.max(first, second)))\n",
            id="max-of-two"),
        pytest.param(
            "int first = 3\nint second = -8\nplot(add(math.min(first, second)))\n",
            id="min-of-two"),
        pytest.param("plot(add(math.max(3, -8, 5)))\n", id="max-of-three"),
        pytest.param(
            "int first = 3\nplot(add(math.min(first, -8, 5, bar_index)))\n",
            id="min-of-four"),
        pytest.param(
            "int first = -3\n"
            "plot(add(math.abs(first) * 2 - math.min(first, 4)))\n",
            id="arithmetic-on-the-results"),
        pytest.param(
            "int size = bar_index > 1 ? -6 : 4\nplot(add(-math.abs(size)))\n",
            id="minus-in-front-of-a-result"),
        pytest.param(
            "int first = -3\nplot(add(math.abs(math.max(first, -9))))\n",
            id="one-call-inside-another"),
        pytest.param(
            "int first = -3\nheld = math.abs(first)\nplot(add(held))\n",
            id="variable-that-holds-the-result"),
        pytest.param(
            "length = input.int(14)\nplot(add(math.max(length, 1)))\n",
            id="int-input"),
        pytest.param(
            "step = bar_index > 1 ? -2 : 3\nplot(add(math.abs(step)))\n",
            id="conditional-value"),
        pytest.param(
            "step = bar_index > 1 ? -2 : 3\nplot(add(math.max(nz(step[1]), 1)))\n",
            id="nz-of-an-earlier-value"),
        pytest.param(
            "tally = 0\ntally := tally + 1\nplot(add(math.max(tally, 1)))\n",
            id="reassigned-variable"),
        pytest.param(
            "total = 0\n"
            "for i = 0 to 3\n"
            "    total := total + add(math.max(i, 1))\n"
            "plot(total)\n",
            id="loop-counter"),
        pytest.param(
            "pick(int v) => v > 0 ? v : -v\nplot(add(math.max(pick(4), 1)))\n",
            id="result-of-a-script-function"),
        pytest.param(
            "picks = array.from(3, -8)\n"
            "plot(add(math.min(picks.get(0), array.get(picks, 1))))\n",
            id="array-elements"),
        pytest.param(
            "type Cell\n"
            "    int width\n"
            "cell = Cell.new(6)\n"
            "plot(add(math.abs(cell.width)))\n",
            id="record-field"),
        pytest.param("plot(add(math.max(ta.median(bar_index, 2), 1)))\n", id="median-of-ints"),
        pytest.param(
            "middle = ta.median(bar_index, 2)\nplot(add(math.max(middle, 1)))\n",
            id="variable-that-holds-a-median"),
        pytest.param(
            "picks = array.from(3, -8)\nplot(add(math.max(picks.avg(), 1)))\n",
            id="average-of-an-int-array"),
        # TradingView is recorded to take these: 7 / 2 is an int that holds
        # 3.5, na is one beside an int, and so is what wrap(-3) is given.
        pytest.param("int first = 7\nplot(add(first / 2))\n", id="quotient"),
        pytest.param("int first = 7\nplot(add(math.abs(first / 2)))\n", id="abs-of-a-quotient"),
        # An exact quotient and a varying one both have type int, even after a copy.
        pytest.param("plot(add(math.max(6 / 2, 1)))\n", id="quotient-of-two-literals"),
        pytest.param("plot(add(bar_index / 2))\n", id="quotient-alone"),
        pytest.param(
            "half = bar_index / 2\nplot(add(half))\n", id="variable-that-holds-a-quotient"),
        pytest.param("int first = 7\nplot(add(math.max(first, na)))\n", id="na-argument"),
        pytest.param(
            "wrap(v) => add(math.abs(v))\nplot(wrap(-3))\n",
            id="parameter-without-a-type"),
    ],
)
def test_int_parameter_takes_a_math_result_of_whole_numbers(body: str) -> None:
    assert transpile(_HEADER + _ADD + body)


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("plot(add(math.abs(close)))\n", id="float-series"),
        pytest.param("plot(add(math.max(1, 2.5)))\n", id="float-literal"),
        pytest.param(
            "int first = 1\nplot(add(math.min(first, 2, close)))\n",
            id="one-float-of-three"),
        pytest.param(
            "width = input.float(1.5)\nplot(add(math.max(width, 1)))\n",
            id="float-input"),
        pytest.param(
            "wrap(v) => add(math.abs(v))\nwhole = wrap(-3)\nplot(wrap(close))\n",
            id="float-for-a-parameter-without-a-type"),
    ],
)
def test_int_parameter_still_refuses_a_float_math_result(body: str) -> None:
    with pytest.raises(CompileError) as caught:
        transpile(_HEADER + _ADD + body)
    diagnostic = caught.value.diagnostics[0]
    assert (diagnostic.code, diagnostic.message) == (
        "PF-E2073",
        "Cannot call 'add' with a float argument for int parameter 'value'.",
    )


# ``same`` is fed 32-bit values only. ``keep`` is fed values past 2**31, so its
# parameter is 64-bit. ``bar_index[1]`` is na on the first bar.
_VALUES = """//@version=6
strategy("whole numbers")
same(int value) => value
keep(int value) => value
int big = 3000000000
int neg = -4000000000
int gap = na
held = math.abs(neg)
wide_abs = keep(math.abs(neg))
wide_max = keep(math.max(big, 7))
wide_min = keep(math.min(neg, big, -1))
wide_time = keep(math.max(time, 1))
wide_held = keep(held)
gap_abs = keep(math.abs(gap))
gap_max = keep(math.max(gap, 5))
gap_min = keep(math.min(2, bar_index[1], 9))
gap_narrow = same(math.max(bar_index[1], 5))
"""

_DRIVER = r"""
#include <iomanip>
#include <iostream>

int main() {
    GeneratedStrategy strategy;
    pineforge::Bar bar{100.0, 101.0, 99.0, 100.0, 1.0, 1700000000000LL};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 2;
    }
    using pineforge::is_na;
    std::cout << std::setprecision(17)
              << strategy.wide_abs << ' ' << strategy.wide_max << ' '
              << strategy.wide_min << ' ' << strategy.wide_time << ' '
              << strategy.wide_held << '\n'
              << is_na(strategy.gap_abs) << is_na(strategy.gap_max)
              << is_na(strategy.gap_min) << is_na(strategy.gap_narrow) << '\n';
}
"""


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_math_results_keep_wide_and_missing_whole_numbers(opt: str) -> None:
    skip_if_no_engine_lib()
    output = run_emitted_tu(
        transpile(_VALUES), _DRIVER, opt=opt, label="whole-number-math",
    )
    assert output.split() == [
        "4000000000",     # |-4000000000|
        "3000000000",     # max(3000000000, 7)
        "-4000000000",    # min(-4000000000, 3000000000, -1)
        "1700000000000",  # max(the bar's time 1700000000000, 1)
        "4000000000",     # the value held in a variable
        "1111",           # each of the four has an na argument
    ]


@pytest.mark.parametrize("expression, second", [
    ("math.max(1.0, 2, 3, 4, previous)", "4"),
    ("math.min(1.0, 2, 3, 4, previous)", "0"),
    ("math.avg(1.0, 2, 3, 4, 5, 6, previous)", "3"),
], ids=["max", "min", "avg"])
def test_a_missing_last_argument_on_chart_and_requested_bars(expression, second):
    rows = _bars(f"""\
measure() =>
    int previous = bar_index[1]
    {expression}
int previous = bar_index[1]
onChart = {expression}
onHour = request.security(syminfo.tickerid, "60", measure())
""", ("onChart", "onHour"), (10,) * 8, 15)
    # Each timeframe starts without a previous bar. On the next bar its
    # index is zero: the largest is 4, the smallest 0 and the mean 21 / 7.
    chart = [row[0] for row in rows[:2]]
    hourly = [row[1] for row in rows[3::4]]
    assert (chart, hourly) == (["na", second], ["na", second])
