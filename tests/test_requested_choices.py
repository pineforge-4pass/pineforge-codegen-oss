"""A choice in a request gives what the chart's gives.

An ``if`` or a ``switch`` of which no arm runs is na, and false if it is a bool
(recorded on a chart, ``tests/fixtures/open_items_tv/if_tail_na.pine``). What a
``switch`` compares with its cases is worked out once, however many there are.
``request.security`` runs the same lines on its bars. The prices are made up.
"""

from __future__ import annotations

import functools

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_requested_arm_not_taken import _DRIVER
from tests.test_requested_function_lengths import _hours
from tests.test_requests_in_functions import _shown

# No arm of these runs with a 2, and each bar closes at 50.
ONE_LINE = """one_line(int k) =>
    switch k
        1 => close > 10
"""
OTHERS = """a_block(int k) =>
    switch k
        1 =>
            up = close > 10
            up
a_local(int k) =>
    bool up = switch k
        1 => close > 10
    up
given(int k, bool up) =>
    switch k
        1 => up
given_to_an_if(int k, bool up) =>
    if k == 1
        up
without_a_type(k, up) =>
    switch k
        1 => up
one_of_two(k, up, down) =>
    if k == 1
        close > 90 ? down : up
above = switch
    close > 90 => close > 10
"""

# What is asked for, and what the request holds then: 1 is true and 0 is false.
ROWS = {
    "one_line(2)": "0",
    "a_block(2)": "0",
    "a_local(2)": "0",
    "given(2, close > 10)": "0",
    "given_to_an_if(2, close > 10)": "0",
    "without_a_type(2, close > 10)": "0",
    "one_of_two(2, close > 10, close > 90)": "0",
    "above": "0",
    "not one_line(2)": "1",
    "one_line(2) or close > 90": "0",
    "one_line(2) ? 17.0 : 18.0": "18",
    # With an arm that runs.
    "one_line(1)": "1",
    "given(1, close > 10)": "1",
    "given_to_an_if(1, close > 10)": "1",
}

# "longer" has six letters, and ten are added for a text that is na.
NAMED = """named(int k) =>
    switch k
        1 =>
            word = "long"
            word + "er"
        3 => "short"
"""
LETTERS = "str.length(named(1)) + (na(named(2)) ? 10.0 : 0.0)"

# ``counted`` counts the bars, and three cases ask for it.
TENS = """counted() =>
    var float n = 0.0
    n += 1.0
    n
tens() =>
    switch counted()
        1.0 => 10.0
        2.0 => 20.0
        3.0 => 30.0
        => 40.0
"""


def _held(source: str, count: int, label: str) -> list[str]:
    """What the first ``count`` requests of the script hold after the one bar."""
    rows = "".join(
        f"    row({index}, [](GeneratedStrategy& strategy) "
        f"{{ return static_cast<double>(strategy._req_sec_{index}); }});\n"
        for index in range(count))
    return run_emitted_tu(
        transpile('//@version=6\nstrategy("Choices in a request")\n' + source),
        _DRIVER.replace("@ROWS@", rows), opt="-O0", label=label,
    ).splitlines()


@functools.lru_cache(maxsize=1)
def _measured() -> list[str]:
    # A comparison takes a bool as well as a number.
    source = ONE_LINE + OTHERS + "".join(
        f'v{index} = request.security(syminfo.tickerid, "60", {asked})\n'
        f"plot(v{index} == v{index} ? 1 : 0)\n" for index, asked in enumerate(ROWS))
    return _held(source, len(ROWS), "bools of a request")


@pytest.mark.parametrize("asked", list(ROWS))
def test_a_bool_is_false_where_no_arm_runs(asked):
    assert _measured()[list(ROWS).index(asked)] == ROWS[asked]


def test_a_text_is_missing_where_no_arm_runs():
    source = f'{NAMED}v = request.security(syminfo.tickerid, "60", {LETTERS})\nplot(v)\n'
    assert _held(source, 1, "a text of a request") == ["16"]


def test_a_selector_is_worked_out_once():
    assert _hours(TENS, "tens()", "the selector of a switch") == [10, 20, 30, 40, 40]


def test_the_chart_gives_the_same():
    source = (ONE_LINE + NAMED + TENS + "chosen = one_line(2) ? 17.0 : 18.0\n"
              f"letters = {LETTERS}\nten = tens()\n")
    bars = _shown(source, ["chosen", "letters", "ten"], (50.0,) * 5, parts=1, chart="15")
    assert bars == [[18, 16, ten] for ten in (10, 20, 30, 40, 40)]
