"""A variable, a field, an element and an argument hold a chart.point by its name.

A point is an object with three fields. On TradingView a variable of an object
holds a reference (``fixtures/udt_history_tv/README.md``): a change through one
name shows under every other, and the history of an object is the object itself
(``udth_ref``, ``n2`` and ``d1``). Only ``chart.point.copy`` and the makers of a
point give a new one.

The C++ keeps the engine's value for a point where the script writes no field of
one, for there nobody can tell. A script that writes one gets a handle
(``codegen/drawing.py``).
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests._series_sma_oracle import per_bar_driver, per_bar_rows


HEADER = '//@version=6\nstrategy("names of a point")\n'
CLOSES = (10, 20, 30)


# Each script starts every bar with a new point at the close: 10, 20, 30.
@pytest.mark.parametrize("body, expected", [
    # The point of the bar before has the close of that bar and 1: 11, then 21.
    pytest.param('''p.price += 1
earlier = bar_index > 0 ? (p[1]).price : -1.0
''', {"earlier": (-1, 11, 21)}, id="its past"),
    pytest.param('''q = p
q.price := 5
first = p.price
''', {"first": (5, 5, 5)}, id="a second name"),
    # The function adds 1 to the point it is given and reads what it was given
    # on the bar before.
    pytest.param('''lift(chart.point given) =>
    given.price += 1
    bar_index > 0 ? (given[1]).price : -1.0
earlier = lift(p)
first = p.price
''', {"earlier": (-1, 11, 21), "first": (11, 21, 31)}, id="an argument"),
    pytest.param('''type Mark
    chart.point at
mark = Mark.new(p)
twin = mark.copy()
listed = array.from(p)
p.price := 7
inObject = mark.at.price
inCopy = twin.at.price
inList = listed.get(0).price
''', {"inObject": (7, 7, 7), "inCopy": (7, 7, 7), "inList": (7, 7, 7)},
        id="fields and elements"),
    pytest.param('''type Mark
    chart.point at
mark = Mark.new(p)
mark.at.price := 7
listed = array.from(p)
for one in listed
    one.price += 1
first = p.price
''', {"first": (8, 8, 8)}, id="changed through a field and a loop"),
    pytest.param('''q = chart.point.copy(p)
q.price := 5
first = p.price
copied = q.price
''', {"first": (10, 20, 30), "copied": (5, 5, 5)}, id="a copy"),
    pytest.param('''q = p.copy()
q.price := 5
first = p.price
copied = q.price
''', {"first": (10, 20, 30), "copied": (5, 5, 5)}, id="a copy by its method"),
    pytest.param("p.copy()\nfirst = p.price\n", {"first": (10, 20, 30)},
                 id="a copy that nobody takes"),
    # A drawing takes the numbers it is given: close + 2.
    pytest.param('''p.price += 2
drawn = line.new(p, chart.point.from_index(bar_index + 1, close))
p.price := 0
height = line.get_y1(drawn)
''', {"height": (12, 22, 32)}, id="a line made from it"),
    # A missing whole number is a missing price, and an index can be missing.
    pytest.param('''int missing = na
p.price := missing
p.index := na
noPrice = na(p.price)
noIndex = na(p.index)
''', {"noPrice": (1, 1, 1), "noIndex": (1, 1, 1)}, id="na in its fields"),
])
def test_a_change_shows_under_every_name(body, expected):
    source = f"{HEADER}p = chart.point.from_index(bar_index, close)\n{body}"
    output = run_emitted_tu(
        transpile(source), per_bar_driver(tuple(expected), closes=CLOSES), opt="-O1",
        label="names of a point")
    assert per_bar_rows(output, len(expected), len(CLOSES)) == list(zip(*expected.values()))


@pytest.mark.parametrize("change", ["", "p.price += 1\n"], ids=["only read", "with names"])
def test_the_bar_or_the_time_that_a_point_lacks_is_missing(change):
    # A point made from a time has no bar, and one made from a bar has no time.
    source = f'''{HEADER}p = chart.point.from_time(time, close)
{change}there = chart.point.from_index(bar_index, close)
bar_of(chart.point given) => given.index
int kept = p.index
noVariable = na(kept)
noResult = na(bar_of(p))
noHalf = na(p.index / 2)
below = p.index < 5
noTime = na(there.time + 1)
half = there.index / 2
'''
    expected = {"noVariable": (1, 1, 1), "noResult": (1, 1, 1), "noHalf": (1, 1, 1),
                "below": (0, 0, 0), "noTime": (1, 1, 1), "half": (0, 0.5, 1)}
    output = run_emitted_tu(
        transpile(source), per_bar_driver(tuple(expected), closes=CLOSES), opt="-O1",
        label="a point without its bar")
    assert per_bar_rows(output, len(expected), len(CLOSES)) == list(zip(*expected.values()))


def test_a_calculation_that_is_taken_back_changed_no_point():
    # The point has the price 1. Each calculation makes it 50 and puts it into
    # the list a second time. Taken back, it has 1 again and stands there once,
    # and both names are still those of one point: 7 through the list is 7.
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    pineforge::Bar bar{100.0, 104.0, 99.0, 103.0, 10.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) return 2;
    strategy.snapshot_script_state();
    for (int calculation = 0; calculation < 2; ++calculation) {
        strategy._pf_points_.change(strategy.p).price = 50.0;
        strategy.listed.push_back(strategy.p);
        strategy.restore_script_state();
        if (strategy.p.now().price != 1.0 || strategy.listed.size() != 1) return 3;
    }
    strategy._pf_points_.change(strategy.listed[0]).price = 7.0;
    std::cout << strategy.p.now().price << '\n';
}
'''
    source = f'''{HEADER}var p = chart.point.from_index(0, 0)
var listed = array.from(p)
p.price := 1
'''
    assert run_emitted_tu(
        transpile(source), driver, opt="-O0", label="a point of a calculation taken back",
    ) == "7\n"


@pytest.mark.parametrize("made, second", [
    # The second hour closes at 8, and bar 7 adds 1 to its point.
    pytest.param("point() => chart.point.from_index(0, close)\n", 9, id="a new point for each hour"),
    # The request adds up the closes in a point of its own: 4 + 8, and 1. What the
    # chart added to the point of the first hour stays out of it.
    pytest.param('''point() =>
    var kept = chart.point.from_index(0, 0.0)
    kept.price += close
    kept
''', 13, id="a point that the request keeps"),
])
def test_a_request_holds_its_point_until_its_next_value(made, second):
    # As a request holds an array (``test_array_names.py``). The first hour closes
    # at 4. Bars 3 to 6 add 1 each to its one point: 5, 6, 7 and 8.
    source = f'''{HEADER}{made}[p, price] = request.security(syminfo.tickerid, "60", [point(), close])
if bar_index >= 3
    p.price += 1
height = bar_index >= 3 ? p.price : 0.0
'''
    output = run_emitted_tu(
        transpile(source), per_bar_driver(("height",), closes=tuple(range(1, 9)), minutes=15),
        opt="-O1", label="a point that a request gives")
    assert per_bar_rows(output, 1, 8) == [(height,) for height in (0, 0, 0, 5, 6, 7, 8, second)]


@pytest.mark.parametrize("made, asked", [
    ("", "p = @chart.point.now(close))"),
    ("", "[p, price] = @[chart.point.now(close), close])"),
    ("point = chart.point.now(close)\n", "p = @point)"),
    ("point() => chart.point.now(close)\n", "p = @point())"),
], ids=["by itself", "in a tuple", "in a variable", "out of a function"])
def test_a_point_of_a_requested_bar_has_the_number_of_that_bar(made, asked):
    # The hours are the bars 0 and 1 for bar_index in a request, and end with the bars 3 and 7
    # of the chart. A point had the chart's number, 2 and then 6.
    request = asked.replace("@", 'request.security(syminfo.tickerid, "60", ')
    output = run_emitted_tu(
        transpile(f"{HEADER}{made}{request}\nplace = na(p) ? -1 : p.index\n"),
        per_bar_driver(("place",), closes=tuple(range(1, 9)), minutes=15),
        opt="-O0", label="the number of a point in a request")
    assert per_bar_rows(output, 1, 8) == [(place,) for place in (-1, -1, -1, 0, 0, 0, 0, 1)]


def test_a_script_that_writes_no_field_keeps_the_value():
    assert "_PFPoint" not in transpile(f'''{HEADER}p = chart.point.from_index(bar_index, close)
q = chart.point.copy(p)
earlier = bar_index > 0 ? (p[1]).price + q.price : -1.0
''')
