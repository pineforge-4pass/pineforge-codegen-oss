"""A block of a requested function has variables of its own.

``request.security`` runs a function on the requested bar. A local that an arm
or a loop declares under the name of a variable outside is another variable:
its first value can read the one outside, and no line of the block writes it.
"""

from __future__ import annotations

import pytest

from tests.test_requested_function_lengths import _hours
from tests.test_requested_loop_state import NA

HEAD = """levels = array.from(1.5, 2.5)
f() =>
    float v = time / 900000.0 + 1.0
    float s = 0.0"""

# For each function the lines after ``s`` and its value on the hours 0 to 4.
# ``v`` is 1, 5, 9, 13 and 17 there: above 5 from hour 2 on.
ROWS = {
    # v, and 100 from hour 2 on.
    "in_an_arm": ("""
    float x = v
    if v > 5.0
        float x = 100.0
        s := x
    x + s""", (1, 5, 109, 113, 117)),
    # v + 100 on the hours 0 and 1, then v + 1.
    "in_the_other_arm": ("""
    float x = v
    if v > 5.0
        s := 1.0
    else
        float x = 100.0
        s := x
    x + s""", (101, 105, 10, 14, 18)),
    # v + 10 + 20
    "in_a_loop": ("""
    float x = v
    for i = 1 to 2
        float x = i * 10.0
        s += x
    x + s""", (31, 35, 39, 43, 47)),
    # v + 2 * (v + 1): each pass starts from the one outside.
    "made_from_the_one_outside": ("""
    float x = v
    for i = 1 to 2
        float x = x + 1.0
        s += x
    x + s""", (5, 17, 29, 41, 53)),
    # v of the hour before, and 100 from hour 2 on.
    "with_the_hour_before_of_the_one_outside": ("""
    float x = v
    if v > 5.0
        float x = 100.0
        s := x
    x[1] + s""", (NA, 1, 105, 109, 113)),
    # 3, and 0.5 from hour 2 on.
    "of_another_type": ("""
    int x = 3
    if v > 5.0
        float x = 0.5
        s := x
    x + s""", (3, 3, 3.5, 3.5, 3.5)),
    # 2.5 + 10 + 20
    "under_the_name_of_an_array": ("""
    x = array.from(1.5, 2.5)
    for i = 1 to 2
        float x = i * 10.0
        s += x
    x.get(1) + s""", (32.5,) * 5),
    "under_the_name_of_an_array_of_the_script": ("""
    for i = 1 to 2
        float levels = i * 10.0
        s += levels
    levels.get(1) + s""", (32.5,) * 5),
}


@pytest.mark.parametrize("name", list(ROWS))
def test_a_block_does_not_write_the_variable_outside(name):
    lines, expected = ROWS[name]
    assert _hours(HEAD + lines + "\n", "f()", f"a local {name}") == pytest.approx(
        list(expected), nan_ok=True)
