"""A block of a requested function has variables of its own, and so has the
function.

``request.security`` runs a function on the requested bar. A local that an arm
or a loop declares under the name of a variable outside is another variable:
its first value can read the one outside, and no line of the block writes it.
A name of the function that the script uses as well has the type of its own
value.
"""

from __future__ import annotations

import pytest

from tests.test_requested_function_lengths import _hours
from tests.test_requested_loop_state import NA
from tests.test_requested_tuple_values import _bars


def test_a_request_and_a_history_in_sibling_blocks():
    rows = _bars("""\
float requested = na
float past = na
if close > 0
    level = close + 10
    requested := request.security("", "60", level)
if close > 0
    level = close + 1
    past := level[1]
""", ("requested", "past"), (2, 3, 4, 5, 6), 15)
    # The first hour closes at 5 and holds 5 + 10. The other block
    # reads its own previous close plus one, starting without a past.
    assert [row[0] for row in rows] == ["na"] * 3 + ["15", "15"]
    assert [row[1] for row in rows] == ["na", "3", "4", "5", "6"]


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


# A half of ``v``: 0.5, 2.5, 4.5, 6.5 and 8.5.
HALVES = (0.5, 2.5, 4.5, 6.5, 8.5)

# The script's own lines with ``level``, and as above the lines after ``s`` and
# the values. The function's ``level`` is a number that the script's can't be.
TYPES = {
    "a_whole_number_of_the_script": ("level = 3", """
    level = v * 0.5
    level""", HALVES),
    "a_yes_or_no_of_the_script": ("level = close > open", """
    level = v * 0.5
    level""", HALVES),
    "a_text_of_the_script": ('level = "a"', """
    level = v * 0.5
    level""", HALVES),
    # Three letters, and four from hour 2 on.
    "a_text_of_the_function": ("level = 3", """
    level = v > 5.0 ? "high" : "low"
    str.length(level)""", (3, 3, 4, 4, 4)),
    "read_by_another_name": ("level = 3", """
    float level = v * 0.5
    held = level
    held""", HALVES),
    # 0.5 + 1, and 5, 9, 13 and 17 more.
    "kept_between_the_hours": ("level = 3", """
    var level = 0.5
    level := level + v
    level""", (1.5, 6.5, 15.5, 28.5, 45.5)),
    "in_an_arm": ("level = 3", """
    if v > 5.0
        level = v * 0.5
        s := level
    s""", (0, 0, 4.5, 6.5, 8.5)),
    # 0.75 + 1.5
    "in_a_loop": ("level = 3", """
    for i = 1 to 2
        level = i * 0.75
        s += level
    s""", (2.25,) * 5),
    "in_the_last_value": ("level = 3", """
    if v > 5.0
        level = v * 0.5
        level + s
    else
        0.0""", (0, 0, 4.5, 6.5, 8.5)),
    "chosen": ("level = 3", """
    level = v * 0.5
    held = v > 5.0 ? level : 1
    held""", (1, 1, 4.5, 6.5, 8.5)),
    # The mean of two hours: 0.5 and 2.5, 2.5 and 4.5, and so on.
    "of_a_tuple": ("level = 3", """
    [level, top, bottom] = ta.bb(v * 0.5, 2, 1.0)
    held = level
    held""", (NA, 1.5, 3.5, 5.5, 7.5)),
    # 1 + 2
    "a_counter": ("level = close > open", """
    for level = 1 to 2
        held = level
        s += held
    s""", (3,) * 5),
    "a_parameter": ("""level = 3
given(float level) =>
    held = level
    held""", """
    given(v * 0.5)""", HALVES),
    "a_parameter_without_a_type": ("""level = 3
given(level) =>
    held = level
    held""", """
    given(v * 0.5)""", HALVES),
    "made_from_a_parameter_without_a_type": ("""level = 3
given(x) =>
    level = x
    level""", """
    given(v * 0.5)""", HALVES),
    # Nothing on hour 0.
    "a_parameter_or_nothing": ("""level = close > open
given(level) =>
    held = level > 2.0 ? level : na
    held""", """
    given(v * 0.5)""", (NA, 2.5, 4.5, 6.5, 8.5)),
}


@pytest.mark.parametrize("name", list(TYPES))
def test_a_name_of_the_function_has_the_type_of_its_value(name):
    script, lines, expected = TYPES[name]
    assert _hours(f"{script}\n{HEAD}{lines}\n", "f()", f"a type {name}") == pytest.approx(
        list(expected), nan_ok=True)
