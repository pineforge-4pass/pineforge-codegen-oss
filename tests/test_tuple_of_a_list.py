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


# Each script gives the same thing three times beside a number: written in the
# function, by a name of the script and as a parameter without a type. The
# numbers make the hundreds, and what is read out of the three the rest.
@pytest.mark.parametrize("body, expected", [
    pytest.param("""type Point
    float price
points = array.from(Point.new(1.5), Point.new(2.5))
written() => [array.from(Point.new(1.5), Point.new(2.5)), 2]
by_name() => [points, points.size()]
handed(xs) => [xs, xs.size()]
[one, in_one] = written()
[two, in_two] = by_name()
[three, in_three] = handed(points)
prices = one.get(1).price + two.get(1).price + three.get(1).price
observed = (in_one + in_two + in_three) * 100 + prices
""", "607.5", id="a list of the script's objects"),
    pytest.param("""type Point
    float price
corner = Point.new(2.5)
written() => [Point.new(2.5), 2]
by_name() => [corner, 2]
handed(p) => [p, 2]
[one, in_one] = written()
[two, in_two] = by_name()
[three, in_three] = handed(corner)
observed = (in_one + in_two + in_three) * 100 + one.price + two.price + three.price
""", "607.5", id="an object of the script"),
    pytest.param("""prices = map.new<string, float>()
prices.put("a", 1.5)
prices.put("b", 2.5)
written() =>
    made = map.new<string, float>()
    made.put("a", 1.5)
    made.put("b", 2.5)
    [made, made.size()]
by_name() => [prices, prices.size()]
handed(m) => [m, m.size()]
[one, in_one] = written()
[two, in_two] = by_name()
[three, in_three] = handed(prices)
observed = (in_one + in_two + in_three) * 100 + one.get("b") + two.get("b") + three.get("b")
""", "607.5", id="a map"),
    pytest.param("""grid = matrix.new<float>(2, 3, 2.5)
written() => [matrix.new<float>(2, 3, 2.5), 2]
by_name() => [grid, grid.rows()]
handed(m) => [m, m.rows()]
[one, in_one] = written()
[two, in_two] = by_name()
[three, in_three] = handed(grid)
observed = (in_one + in_two + in_three) * 100 + one.get(1, 2) + two.get(1, 2) + three.get(1, 2)
""", "607.5", id="a matrix"),
    # Eleven levels, whatever the bars are.
    pytest.param("""levels = ta.pivot_point_levels("Fibonacci", true)
written() => [ta.pivot_point_levels("Fibonacci", true), 1]
by_name() => [levels, 1]
handed(xs) => [xs, 1]
[one, in_one] = written()
[two, in_two] = by_name()
[three, in_three] = handed(levels)
observed = (in_one + in_two + in_three) * 100 + one.size() + two.size() + three.size()
""", "333", id="the levels of a pivot"),
])
def test_what_stands_beside_a_number_in_a_tuple_keeps_its_type(body, expected):
    assert _observe(body) == expected
