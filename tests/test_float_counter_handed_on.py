"""A loop's counter has the type of its start, also where it is handed on.

``for x = 0.0 to 1.0 by 0.25`` counts with a float. TradingView is recorded to
give 5 for the sum of ``twice(x)``, where ``twice(v) => v * 2`` names no type. The
other rows follow from the same type. The sum of each row stands beside it.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests.test_first_value_with_a_fraction import _observed, _script

HANDED_ON = {
    # Recorded. 2 * (0.25 + 0.5 + 0.75 + 1)
    "to_a_function_without_types": ("""
        twice(v) => v * 2
        observed = 0.0
        for x = 0.0 to 1.0 by 0.25
            observed += twice(x)
    """, 5),
    # 0.25 + 0.5 + 0.75 + 1
    "into_an_array": ("""
        observed = 0.0
        for x = 0.0 to 1.0 by 0.25
            part = array.from(x)
            observed += part.get(0)
    """, 2.5),
    # The end is 1.0 for 0 and 0.25, and 0.6 from 0.5 on: three passes. Like
    # TradingView, PineForge leaves out a loop that reads its own end anew and
    # that nobody reads (tests/fixtures/endless_for): the plot reads this one.
    "to_the_function_that_gives_the_end": ("""
        limit(v) => v < 0.4 ? 1.0 : 0.6
        observed = 0
        for x = 0.0 to limit(x) by 0.25
            observed += 1
        plot(observed)
    """, 3),
}


@pytest.mark.parametrize("name", tuple(HANDED_ON))
def test_a_float_counter_keeps_its_type_where_it_is_handed_on(name):
    body, expected = HANDED_ON[name]
    assert _observed(body, name) == expected


COUNT = """\
count(from) =>
    total = 0.0
    for i = from to 3
        total += i
    total
"""

# As in float_counter_no_step, the start sets the counter type. Each call
# starts at its own value, even when the same loop serves both calls.
PASSED_STARTS = {
    # 0.5 + 1.5 + 2.5
    "direct": (COUNT + "observed = count(0.5)\n", 4.5),
    # (0 + 1 + 2 + 3) + (0.5 + 1.5 + 2.5)
    "mixed": (COUNT + "observed = count(0) + count(0.5)\n", 10.5),
    # outer passes 0.5 on: 0.5 + 1.5 + 2.5
    "forwarded": (COUNT + "outer(v) => count(v)\nobserved = outer(0.5)\n", 4.5),
    # The receiver is the start: 0.5 + 1.5 + 2.5
    "method_receiver": ("""
        method count(float from, int end) =>
            total = 0.0
            for i = from to end
                total += i
            total
        start = 0.5
        observed = start.count(3)
    """, 4.5),
    # The named argument is the start: 0.5 + 1.5 + 2.5
    "method_argument": ("""
        method count(int end, from) =>
            total = 0.0
            for i = from to end by 1
                total += i
            total
        last = 3
        observed = last.count(from = 0.5)
    """, 4.5),
    # As in helper_param, 5 / 2 keeps its half. Only 2.5 is at most 3.
    "quotient": (COUNT + "observed = count(5 / 2)\n", 2.5),
}


@pytest.mark.parametrize("name", tuple(PASSED_STARTS))
def test_counter_starts_at_the_value_passed(name):
    body, expected = PASSED_STARTS[name]
    assert _observed(body, name) == expected


def test_only_an_int_is_passed_to_the_counter():
    # The sole start, 2, is an int and so is the counter.
    cpp = transpile(_script(COUNT + "observed = count(2)\n"))
    assert "for (int i = " in cpp
