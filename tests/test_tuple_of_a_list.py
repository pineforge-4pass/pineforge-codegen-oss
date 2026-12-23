"""A function can give a list together with other values.

The list stands in the tuple as a value of its own. Whoever takes the tuple
apart knows what the list holds, whether or not the function names the type of
its parameter. Recorded on TradingView: one function that is given a list of
whole numbers and a list of texts reads the element of its own call each time.
The other rows follow from the language.
"""

import pytest

from tests.test_table_receiver_types import _observe


PAIR = "pair(source) => [source, 0]\n"
TAKEN = """taken(values) =>
    [held, place] = pair(values)
    array.get(held, place)
"""


@pytest.mark.parametrize("body, expected", [
    pytest.param("""pair(array<int> values) => [values, 1]
taken(array<int> values) =>
    [held, place] = pair(values)
    array.get(held, place)
numbers = array.from(5, bar_index)
var observed = ""
observed := observed + str.tostring(taken(numbers)) + " "
""", "0 1 2", id="a list of numbers"),
    pytest.param(PAIR + TAKEN + """var observed = ""
observed := observed + taken(array.from("b" + str.tostring(bar_index)))
""", "b0b1b2", id="a list of texts"),
    pytest.param(PAIR + TAKEN + """var observed = ""
observed := observed + str.tostring(taken(array.from(bar_index))) + taken(array.from("b"))
""", "0b1b2b", id="numbers and texts"),
    pytest.param(PAIR + """var observed = ""
[held, place] = pair(array.from("b" + str.tostring(bar_index)))
observed := observed + array.get(held, place)
""", "b0b1b2", id="read by the script itself"),
    pytest.param(PAIR + "handed(source) => pair(source)\n"
                 + TAKEN.replace("pair(", "handed(") + """var observed = ""
observed := observed + taken(array.from("b" + str.tostring(bar_index)))
""", "b0b1b2", id="through another function"),
    pytest.param("""pair(source, shift) => [source, shift]
taken(values) =>
    [held, place] = pair(values, bar_index - bar_index)
    array.get(held, place)
var observed = ""
observed := observed + taken(array.from("b" + str.tostring(bar_index)))
""", "b0b1b2", id="beside a calculation"),
])
def test_a_list_in_a_tuple_keeps_what_it_holds(body, expected):
    assert _observe(body) == expected
