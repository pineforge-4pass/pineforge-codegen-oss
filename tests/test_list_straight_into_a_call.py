"""A list goes straight from the built-in that makes it into a function of the script.

The whole numbers of a list have 64 bits where the script adds to one of them, and 32 where each is
known to fit. All lists that meet in one parameter have one type, whoever made them and wherever
the numbers came from.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests._series_sma_oracle import per_bar_driver, per_bar_rows
from tests.test_common_type_of_choice_arms import DRIVER

# The script counts in ``counted``, so its element has 64 bits. Each function takes that list and
# then the one under test, and gives ten times the sum and the first number.
TAKERS = """\
//@version=6
strategy("Lists straight into a call")
var counted = array.new<int>(1, 0)
counted.set(0, counted.get(0) + 1)
typed(array<int> list) => list.sum() * 10 + list.first()
untyped(list) => list.sum() * 10 + list.first()
method own(array<int> list) => list.sum() * 10 + list.first()
int counts = typed(counted) + untyped(counted) + counted.own()
"""
LOCALS = """\
    prices = array.from(3.0, 1.0, 2.0)
    whole = array.from(4, 5, 6)
    book = map.new<int, int>()
    book.put(8, 2)
    book.put(9, 3)
    grid = matrix.new<int>(2, 3, 7)
"""
# The function ``as_<place>`` hands the list on in that place. Each bar closes higher than it opens.
PLACES = {
    "argument": "typed({made})",
    "argument_without_a_type": "untyped({made})",
    "receiver": "{made}.own()",
    "arm_of_a_choice": "typed(close > open ? {made} : whole)",
}
# name -> (the call that makes the list, ten times the sum and the first number)
LISTS = {
    "sort_indices": ("array.sort_indices(prices, order.ascending)", 31),  # 1, 2, 0
    "sort_indices_method": ("prices.sort_indices(order.descending)", 30),  # 0, 2, 1
    "sort_indices_of_a_copy": ("prices.copy().sort_indices()", 31),
    "new": ("array.new<int>(3, 4)", 124),  # 4, 4, 4
    "from": ("array.from(7, 8, 9)", 247),
    "slice": ("array.slice(whole, 1, 3)", 115),  # 5, 6
    "copy": ("whole.copy()", 154),  # 4, 5, 6
    "slice_of_a_copy": ("whole.copy().slice(0, 2)", 94),  # 4, 5
    "keys": ("map.keys(book)", 178),  # 8, 9
    "values": ("book.values()", 52),  # 2, 3
    "row": ("matrix.row(grid, 1)", 217),  # 7, 7, 7
    "col": ("grid.col(0)", 147),  # 7, 7
}


@pytest.mark.parametrize("name", LISTS)
def test_a_list_straight_from_a_built_in_fits_its_parameter(name: str):
    made, expected = LISTS[name]
    script = TAKERS
    for place, call in PLACES.items():
        script += f"as_{place}() =>\n{LOCALS}    {call.format(made=made)}\n"
        script += f"int {place} = as_{place}()\n"
    script += f"given() =>\n{LOCALS}    {made}\nint result_of_a_function = typed(given())\n"
    script += f"var int block = 0\nif close > open\n{LOCALS}    block := typed({made})\n"
    values = dict.fromkeys((*PLACES, "result_of_a_function", "block"), expected)
    values["counts"] = 66  # 3 * (10 * 2 + 2) on the second bar
    out = run_emitted_tu(transpile(script), per_bar_driver(values, closes=(2, 3)),
                         opt="-O0", label=f"{name} straight into a call")
    assert dict(zip(values, per_bar_rows(out, len(values), bars=2)[-1])) == values


def test_the_order_of_a_parameter_fits_the_next_one():
    # No line outside of the function has a list with the name of its parameter.
    made = "array.sort_indices(quotes, order.ascending)"  # 1, 2, 0
    script = (f"{TAKERS}ranked(array<float> quotes) =>\n"
              f"    typed({made}) + untyped({made}) + {made}.own()\n"
              "int seen = ranked(array.from(3.0, 1.0, 2.0))\n")
    out = run_emitted_tu(transpile(script), per_bar_driver(("seen",), closes=(2, 3)),
                         opt="-O0", label="the order of a parameter")
    assert per_bar_rows(out, 1, bars=2) == [(93,), (93,)]  # 3 * 31


# The engine gives the keys and the values of a map out piece by piece, texts too.
@pytest.mark.parametrize("made, shown", [
    ("map.keys(book)", "a+b"), ("book.keys()", "a+b"),
    ("map.values(book)", "x+y"), ("book.values()", "x+y"),
])
def test_the_texts_of_a_map_fit_a_parameter(made: str, shown: str):
    script = f"""//@version=6
strategy("Texts of a map straight into a call")
typed(array<string> list) => array.join(list, "+")
untyped(list) => array.join(list, "+")
method own(array<string> list) => array.join(list, "+")
book = map.new<string, string>()
book.put("a", "x")
book.put("b", "y")
handed(map<string, string> book) => typed({made})
string seen = typed({made}) + " " + untyped({made}) + " " + {made}.own()
seen += " " + typed(close > open ? {made} : {made}) + " " + handed(book)
"""
    assert run_emitted_tu(transpile(script), DRIVER, opt="-O0", label=f"{made} into a call",
                          ).split() == [shown] * 5
