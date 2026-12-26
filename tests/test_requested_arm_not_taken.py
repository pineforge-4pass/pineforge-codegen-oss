"""A request works out only the arm that it takes.

A function that ``request.security`` calls behind ``?``, ``and`` or ``or``, or
in an arm of a ``switch``, runs on the requested bars that reach the call and on
no other. TradingView's recording shows it for a function with a ``var``, which
counts only those bars (``tests/test_requested_function_lines.py``). So an error
in the function stops the run only where the call is reached.

The prices are made up: one requested bar that opens at 40 and closes at 50.
"""

from __future__ import annotations

import functools

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_requested_loop_state import _closed_and_open_runs, NA

# ``beyond`` asks for the third element of two, which stops the run.
HEAD = """//@version=6
strategy("Arms that a request leaves out")
beyond() =>
    two = array.from(close, open)
    float third = two.get(two.size())
    third
within() =>
    two = array.from(close, open)
    float second = two.get(two.size() - 1)
    second
one_line() => beyond() + 1.0
picked() =>
    switch
        close > 90 => beyond()
        => 6.0
with_a_block() =>
    switch
        close > 90 => beyond()
        =>
            float seven = close / 10.0 + 2.0
            seven
in_a_local() =>
    float value = close > 90 ? beyond() : 10.0
    value
in_an_if() =>
    float value = 11.0
    if close > 90 and beyond() > 0
        value := 0.0
    value
one_more(float v) =>
    float n = v + 1.0
    n
flagged() =>
    flags = array.from(close > 10, false)
    flags.get(0)
shared = within()
with_shared() =>
    float v = shared + 1.0
    v
chosen = close > 90 ? beyond() : 12.0
"""

# For each row the expression of the request and what it gives.
ROWS = {
    "a_condition": ("close > 90 ? beyond() : 1.0", "1"),
    "the_other_side": ("close > 10 ? 2.0 : beyond()", "2"),
    "a_chain_of_conditions": ("close > 90 ? 0.0 : close > 10 ? 3.0 : beyond()", "3"),
    "an_and": ("close > 90 and beyond() > 0 ? 0.0 : 4.0", "4"),
    "an_or": ("close > 10 or beyond() > 0 ? 5.0 : 0.0", "5"),
    "a_switch": ("picked()", "6"),
    # 50 / 10 + 2.
    "a_switch_with_a_block": ("with_a_block()", "7"),
    "under_a_built_in": ("close > 90 ? math.abs(beyond()) : 8.0", "8"),
    "through_a_function": ("close > 90 ? one_line() : 9.0", "9"),
    "a_local": ("in_a_local()", "10"),
    "the_condition_of_an_if": ("in_an_if()", "11"),
    "a_variable": ("chosen", "12"),
    # 12 + 1.
    "an_argument": ("one_more(close > 90 ? beyond() : 12.0)", "13"),
    # The arm that is taken runs. ``within`` gives the open.
    "taken": ("close > 10 ? within() : 0.0", "40"),
    "taken_behind_an_and": ("close > 10 and within() > 39 ? 14.0 : 0.0", "14"),
    "a_bool": ("close > 10 and flagged() ? 15.0 : 0.0", "15"),
    # A variable of the script that the function reads and the other arm too.
    "a_variable_in_both_arms": ("close > 10 ? with_shared() : shared", "41"),
    "a_variable_in_the_arm_that_is_taken": ("close > 90 ? with_shared() : shared", "40"),
    "taken_and_stopped": ("close > 10 ? beyond() : 0.0", "stopped"),
    # A condition is worked out on every bar.
    "the_condition_itself": ("beyond() > 0 ? 1.0 : 2.0", "stopped"),
    # The past of a word of the clock runs on every bar, and the arm still waits. The
    # one bar has no bar before it.
    "beside_the_past_of_the_hour": ("close > 90 ? beyond() : nz(hour[1], 16)", "16"),
}

_DRIVER = r"""
#include <iostream>
template <class Read> static void row(int index, Read read) {
    GeneratedStrategy strategy;
    strategy.configure_security_evaluators();
    // Open, high, low, close, volume and start.
    pineforge::Bar requested{40.0, 60.0, 30.0, 50.0, 1.0, 1704067200000LL};
    try {
        strategy.evaluate_security(index, requested, true);
        std::cout << read(strategy) << '\n';
    } catch (...) {
        std::cout << "stopped\n";
    }
}
int main() {
@ROWS@}
"""


@functools.lru_cache(maxsize=1)
def _measured() -> list[str]:
    source, rows = HEAD, ""
    for index, (expression, _output) in enumerate(ROWS.values()):
        source += (f'v{index} = request.security(syminfo.tickerid, "60", {expression})\n'
                   f"plot(v{index})\n")
        rows += (f"    row({index}, [](GeneratedStrategy& strategy) "
                 f"{{ return static_cast<double>(strategy._req_sec_{index}); }});\n")
    return run_emitted_tu(
        transpile(source), _DRIVER.replace("@ROWS@", rows), opt="-O0",
        label="arms that a request leaves out",
    ).splitlines()


@pytest.mark.parametrize("name", list(ROWS))
def test_a_function_runs_only_where_its_call_is_reached(name):
    assert _measured()[list(ROWS).index(name)] == ROWS[name][1]


def test_a_bool_element_outlives_the_array_of_its_function():
    # In C++ an element of a bool array is a reference into that array, which
    # ends with the function that is run on the spot.
    cpp = transpile(HEAD + 'v = request.security(syminfo.tickerid, "60", '
                    "close > 10 and flagged())\nplot(v ? 1 : 0)\n")
    evaluator = cpp[cpp.index("void _eval_security_0("):cpp.index("void evaluate_security(")]
    assert "return bool(" in evaluator


# ``g`` is 1, 2, 3, 4 and 5 on the hours 0 to 4. The hours 1 and 3 end below 5
# and don't ask for the function, which gives ``g`` as its call before saw it:
# recorded on TradingView, where a function that the hours 0 and 3 of each seven
# call finds ``x[1]`` 4 and 3 hours old.
_A_HISTORY = """//@version=6
strategy("A history behind a condition")
hours() =>
    float n = time / 3600000.0
    n + 1.0
g = hours()
before() =>
    float last = g[1]
    last
row = request.security(syminfo.tickerid, "60", close > 5.0 ? before() : -1.0, \
lookahead = barmerge.lookahead_on)
plot(row)
"""


def test_a_function_behind_a_condition_sees_what_its_call_before_saw():
    """The run "closed" works an hour out once, with its last close. The run
    "open" works it out on each of its four chart bars."""
    rows = {"closed": [], "open": []}
    for line in _closed_and_open_runs(_A_HISTORY, "a history behind a condition").splitlines():
        run, _timestamp, closed, _close, value = line.split()
        if run == "open" or closed == "1":
            rows[run].append(float(value))
    assert rows["closed"] == pytest.approx([NA, -1, 1, -1, 3], nan_ok=True)
    assert rows["open"] == pytest.approx([
        -1, NA, -1, NA,
        1, -1, -1, -1,
        -1, 1, 1, 1,
        3, -1, 3, -1,
        -1, 3, 3, 3,
    ], nan_ok=True)
