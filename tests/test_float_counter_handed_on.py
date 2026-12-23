"""A loop's counter has the type of its start, also where it is handed on.

``for x = 0.0 to 1.0 by 0.25`` counts with a float. TradingView is recorded to
give 5 for the sum of ``twice(x)``, where ``twice(v) => v * 2`` names no type. The
other rows follow from the same type. The sum of each row stands beside it.
"""

from __future__ import annotations

import pytest

from tests.test_first_value_with_a_fraction import _observed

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
    # The end is 1.0 for 0 and 0.25, and 0.6 from 0.5 on: three passes
    "to_the_function_that_gives_the_end": ("""
        limit(v) => v < 0.4 ? 1.0 : 0.6
        observed = 0
        for x = 0.0 to limit(x) by 0.25
            observed += 1
    """, 3),
}


@pytest.mark.parametrize("name", tuple(HANDED_ON))
def test_a_float_counter_keeps_its_type_where_it_is_handed_on(name):
    body, expected = HANDED_ON[name]
    assert _observed(body, name) == expected
