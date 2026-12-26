"""An object of the script's own type that ``request.security`` gives.

Its fields are worked out on the requested bars, and the chart reads them as
it reads the parts of a tuple (``pineforge_codegen/request_objects.py``). The
rows print what a script reads on each of eight 15-minute bars. The hourly
values come with the fourth and the eighth bar: open 10, high 17, low 9,
close 16, then open 20, high 22, low 13, close 14.
"""

from __future__ import annotations

import re

import pytest

import pineforge_codegen
from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import run_emitted_tu


HEADER = '//@version=6\nstrategy("Requested objects")\n'
RANGE = "type R\n    float hi\n    float lo\n"
MARK = "type Mark\n    int n\n    bool up\n    string side\n    float level\n"
MARK_REQUEST = (
    'request.security(syminfo.tickerid, "60", Mark.new(int(high), close > open, '
    'close > open ? "up" : "down", int(low)))\n')
COUNT = "type Count\n    int n\n"
COUNT_REQUEST = (
    'request.security(syminfo.tickerid, "60", Count.new(close > 15 ? int(high) : na))\n')

_DRIVER = r"""
#include <iostream>

struct ObjectObserver : GeneratedStrategy {
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        if (is_na(actual)) std::cout << "na ";
        else std::cout << actual << ' ';
    }
};

int main() {
    Bar bars[] = {
        {10, 12, 9, 11, 1, 0},
        {11, 14, 10, 13, 1, 900000},
        {13, 14, 11, 12, 1, 1800000},
        {12, 17, 11, 16, 1, 2700000},
        {20, 22, 19, 21, 1, 3600000},
        {21, 22, 17, 18, 1, 4500000},
        {18, 20, 16, 19, 1, 5400000},
        {19, 20, 13, 14, 1, 6300000},
    };
    ObjectObserver strategy;
    strategy.run(bars, 8, "15", "15");
    std::cout << strategy.last_error();
}
"""


def _observe(body: str, chart: str = "15") -> str:
    return run_emitted_tu(
        transpile(HEADER + body), _DRIVER.replace('"15", "15"', f'"15", "{chart}"'), opt="-O0",
        label="requested object",
    ).strip()


@pytest.mark.parametrize("body, expected", [
    pytest.param(
        RANGE + 'b = request.security(syminfo.tickerid, "60", R.new(high, low))\n'
        "actual = b.hi + b.lo\n",
        # 17 + 9, then 22 + 13. A field reads na until the first hour is over.
        "na na na 26 26 26 26 35", id="two-fields",
    ),
    pytest.param(
        RANGE + 'b = request.security(syminfo.tickerid, "60", '
        "R.new(ta.highest(high, 2), ta.sma(close, 2)))\n"
        "actual = b.hi + b.lo\n",
        # The average of two closes needs the second hour: 22 + (16 + 14) / 2.
        "na na na na na na na 37", id="indicators-on-the-requested-bars",
    ),
    pytest.param(
        RANGE + 'b = request.security(syminfo.tickerid, "60", R.new(high[1], low))\n'
        "actual = na(b) ? -1.0 : na(b.hi) ? -2.0 : b.hi\n",
        # No object, then one whose field is na, then the first hour's high.
        "-1 -1 -1 -2 -2 -2 -2 17", id="no-object-is-not-an-na-field",
    ),
    pytest.param(
        "type Candle\n    int t = time\n    float o = open\n    float c = close\n"
        'b = request.security(syminfo.tickerid, "60", Candle.new())\n'
        "actual = b.t / 60000 + b.c - b.o\n",
        # Minutes and the hour's body: 0 + 16 - 10, then 60 + 14 - 20.
        "na na na 6 6 6 6 54", id="defaults-of-the-requested-bar",
    ),
    pytest.param(
        "type Inner\n    float v\ntype Outer\n    Inner top\n    float bottom\n"
        'b = request.security(syminfo.tickerid, "60", Outer.new(Inner.new(high), low))\n'
        "actual = b.top.v - b.bottom\n",
        # 17 - 9, then 22 - 13.
        "na na na 8 8 8 8 9", id="an-object-in-an-object",
    ),
    pytest.param(
        RANGE + 'b = request.security(syminfo.tickerid, "60", R.new(high, low), '
        "gaps = barmerge.gaps_on)\n"
        "actual = na(b) ? -1.0 : b.hi\n",
        # An object only on the bars that end an hour.
        "-1 -1 -1 17 -1 -1 -1 22", id="gaps",
    ),
    pytest.param(
        RANGE + "R b = na\nif close > 0\n"
        '    b := request.security(syminfo.tickerid, "60", R.new(high, low))\n'
        "actual = na(b) ? -1.0 : b.hi\n",
        "-1 -1 -1 17 17 17 17 22", id="assigned-in-a-block",
    ),
    pytest.param(
        RANGE + 'actual = request.security(syminfo.tickerid, "60", R.new(high, low)).hi\n',
        "na na na 17 17 17 17 22", id="a-field-of-the-request-itself",
    ),
])
def test_the_chart_reads_the_fields_of_a_requested_object(body, expected):
    assert _observe(body) == expected


# For each row lines of a script, what the request asks for, what the chart reads of that
# object ``b``, and its value on each bar. The first hour rises and the second one falls.
OBJECTS = {
    # The high and the low of each hour.
    "of_a_function": (
        "make() =>\n    R.new(high, low)\n", "make()", "b.hi * 100 + b.lo",
        "na na na 1709 1709 1709 1709 2213"),
    "of_a_variable": (
        "v = R.new(high, low)\n", "v", "b.hi * 100 + b.lo", "na na na 1709 1709 1709 1709 2213"),
    # In the second hour the two are the other way round.
    "of_a_choice": (
        "", "close > open ? R.new(high, low) : R.new(low, high)", "b.hi * 100 + b.lo",
        "na na na 1709 1709 1709 1709 1322"),
    "of_an_if": (
        "v = if close > open\n    R.new(high, low)\nelse\n    R.new(low, high)\n", "v",
        "b.hi * 100 + b.lo", "na na na 1709 1709 1709 1709 1322"),
    # One object for all hours: the sum of the highs, 17 and then 39, and the last low.
    "that_the_script_keeps": (
        "var v = R.new(0.0, 0.0)\nv.hi := v.hi + high\nv.lo := low\n", "v", "b.hi * 100 + b.lo",
        "na na na 1709 1709 1709 1709 3913"),
    # That of the hour before, which the first hour doesn't have.
    "of_the_bar_before": (
        "v = R.new(high, low)\n", "v[1]", "na(b) ? -1.0 : b.hi", "-1 -1 -1 -1 -1 -1 -1 17"),
    # Where the requested bar has no object, the chart has none, as on TradingView (recorded on
    # 24 December 2026).
    "that_only_a_rising_hour_has": (
        "R v = na\nif close > open\n    v := R.new(high, low)\n", "v", "na(b) ? -1.0 : b.hi",
        "-1 -1 -1 17 17 17 17 -1"),
    "of_every_kind_of_field": (
        MARK + 'v = Mark.new(int(high), close > open, close > open ? "up" : "down", int(low))\n',
        "v", 'b.n * 100 + b.level + (b.up ? 0.5 : 0) + (b.side == "up" ? 0.25 : 0)',
        "na na na 1709.75 1709.75 1709.75 1709.75 2213"),
    # 3600 for the second hour is a number of more than 32 bits; its other number is na.
    "with_a_large_and_a_missing_whole_number": (
        "type Stamp\n    int t\n    int n\n"
        "v = Stamp.new(time * 1000, close > 15 ? int(high) : na)\n", "v",
        "na(b) ? -1.0 : b.t / 1000000 + nz(b.n, -2)", "-1 -1 -1 17 17 17 17 3598"),
    # The middles of the hours are 13 and 17.5: 1709 + 13, then 2213 + 17.5.
    "with_an_object_in_it": (
        "type Pair\n    R both\n    float mid\nv = Pair.new(R.new(high, low), hl2)\n", "v",
        "b.both.hi * 100 + b.both.lo + b.mid", "na na na 1722 1722 1722 1722 2230.5"),
    "with_a_field_whose_object_can_be_na": (
        "type Pair\n    R both\n    float mid\n"
        "v = Pair.new(close > open ? R.new(high, low) : na, hl2)\n", "v",
        "na(b) ? -1.0 : na(b.both) ? -2.0 : b.both.hi", "-1 -1 -1 17 17 17 17 -2"),
}


@pytest.mark.parametrize("name", list(OBJECTS))
def test_an_object_is_made_and_kept_on_the_requested_bars(name):
    lines, asked, reading, expected = OBJECTS[name]
    assert _observe(
        RANGE + lines + f'b = request.security(syminfo.tickerid, "60", {asked})\n'
        f"actual = {reading}\n") == expected


# Fields that hold collections: for each row the lines of a script, what the request asks for,
# what the chart reads of the object ``b``, and its value on each bar.
BOOK = "type Book\n    array<float> values\n    float mid\n"
COLLECTIONS = {
    # 1700 + 9 and the middle, 13, then 2200 + 13 and 17.5.
    "a_list_by_the_constructor": (
        BOOK, "Book.new(array.from(high, low), hl2)",
        "b.values.get(0) * 100 + b.values.get(1) + b.mid", "-1 -1 -1 1722 1722 1722 1722 2230.5"),
    "a_list_by_a_variable": (
        BOOK + "v = Book.new(array.from(high, low), hl2)\n", "v",
        "b.values.get(0) * 100 + b.values.get(1) + b.mid", "-1 -1 -1 1722 1722 1722 1722 2230.5"),
    # A list for all hours: the sum of the highs, 17 and then 39, and how many there are.
    "a_list_that_the_script_keeps": (
        BOOK + "var v = Book.new(array.new<float>(), 0.0)\nv.values.push(high)\n", "v",
        "b.values.sum() * 100 + b.values.size()", "-1 -1 -1 1701 1701 1701 1701 3902"),
    # A copy of that object has its list, too.
    "a_list_in_a_copied_object": (
        BOOK + "var kept = Book.new(array.new<float>(), 0.0)\nkept.values.push(high)\n",
        "kept.copy()",
        "b.values.sum() * 100 + b.values.size()", "-1 -1 -1 1701 1701 1701 1701 3902"),
    "a_matrix_and_a_map": (
        "type Grid\n    matrix<float> cells\n    map<string, float> names\n"
        "v = Grid.new(matrix.new<float>(1, 1, high), map.new<string, float>())\n"
        'v.names.put("low", low)\n', "v",
        'b.cells.get(0, 0) * 100 + b.names.get("low")', "-1 -1 -1 1709 1709 1709 1709 2213"),
    # The close, the high in the list, and a half for the text of a rising hour.
    "a_number_a_text_and_a_list": (
        "type Row\n    float level\n    string side\n    array<float> values\n",
        'Row.new(close, close > open ? "up" : "down", array.from(high, low))',
        'b.level * 100 + b.values.get(0) + (b.side == "up" ? 0.5 : 0)',
        "-1 -1 -1 1617.5 1617.5 1617.5 1617.5 1422"),
}


@pytest.mark.parametrize("name", list(COLLECTIONS))
def test_a_field_of_a_requested_object_can_hold_a_collection(name):
    lines, asked, reading, expected = COLLECTIONS[name]
    assert _observe(
        lines + f'b = request.security(syminfo.tickerid, "60", {asked})\n'
        f"actual = na(b) ? -1.0 : {reading}\n") == expected


# Fields that hold a member of an enum or a point: for each row the lines of a script, what the
# request asks for, what the chart reads of the object ``b``, and its value on each bar.
SIDE = "enum Side\n    up\n    down\n"
SIDE_ROW = SIDE + "type Row\n    Side side\n    float level\n"
SPOT = "type Spot\n    chart.point at\n    float level\n"
ENUMS_AND_POINTS = {
    # The first hour rises and closes at 16, the second one falls and closes at 14.
    "an_enum_by_the_constructor": (
        SIDE_ROW, "Row.new(close > open ? Side.up : Side.down, close)",
        "b.side == Side.up ? b.level : -b.level", "-1 -1 -1 16 16 16 16 -14"),
    "an_enum_by_a_variable": (
        SIDE_ROW + "v = Row.new(close > open ? Side.up : Side.down, close)\n", "v",
        "b.side == Side.up ? b.level : -b.level", "-1 -1 -1 16 16 16 16 -14"),
    "the_title_of_an_enum": (
        SIDE_ROW, "Row.new(close > open ? Side.up : Side.down, close)",
        'str.tostring(b.side) == "down" ? b.level : 0.0', "-1 -1 -1 0 0 0 0 14"),
    "an_enum_that_only_a_rising_hour_has": (
        SIDE_ROW + "v = Row.new(close > open ? Side.down : na, close)\n", "v",
        "na(b.side) ? -2.0 : b.side == Side.down ? b.level : 0.0", "-1 -1 -1 16 16 16 16 -2"),
    "an_enum_in_an_object_in_it": (
        SIDE + "type Top\n    Side side\ntype Row\n    Top top\n",
        "Row.new(Top.new(close > open ? Side.up : Side.down))",
        "b.top.side == Side.up ? 1.0 : 2.0", "-1 -1 -1 1 1 1 1 2"),
    # The hours begin at the minutes 0 and 60, and the closes stand in the points, too.
    "a_point_by_the_constructor": (
        SPOT, "Spot.new(chart.point.now(close), high)",
        "b.at.time / 60000 + b.at.price", "-1 -1 -1 16 16 16 16 74"),
    # The closes with the highs, 17 and then 22.
    "a_point_by_a_variable": (
        SPOT + "v = Spot.new(chart.point.now(close), high)\n", "v",
        "b.at.price * 100 + b.level", "-1 -1 -1 1617 1617 1617 1617 1422"),
    "a_point_that_only_a_rising_hour_has": (
        SPOT + "v = Spot.new(close > open ? chart.point.now(close) : na, high)\n", "v",
        "na(b.at) ? -2.0 : b.at.price", "-1 -1 -1 16 16 16 16 -2"),
    # The high of the rising hour, 17, and the low of the falling one, 13, with the closes.
    "a_choice_of_points": (
        SPOT, "Spot.new(close > open ? chart.point.from_index(0, high) : "
        "chart.point.from_index(0, low), close)",
        "b.at.price * 100 + b.level", "-1 -1 -1 1716 1716 1716 1716 1314"),
    # The highs with the lows, 9 and then 13.
    "a_list_of_points": (
        "type Path\n    array<chart.point> points\n",
        "Path.new(array.from(chart.point.now(high), chart.point.now(low)))",
        "b.points.get(0).price * 100 + b.points.get(1).price",
        "-1 -1 -1 1709 1709 1709 1709 2213"),
}


@pytest.mark.parametrize("name", list(ENUMS_AND_POINTS))
def test_a_field_of_a_requested_object_can_hold_an_enum_or_a_point(name):
    # TradingView runs a script with each of these fields.
    lines, asked, reading, expected = ENUMS_AND_POINTS[name]
    assert _observe(
        lines + f'b = request.security(syminfo.tickerid, "60", {asked})\n'
        f"actual = na(b) ? -1.0 : {reading}\n") == expected


# A field that holds a list of objects: for each row the lines of a script, what the request
# asks for, what the chart reads of the object ``b``, and its value on each bar.
LEAVES = "type Leaf\n    float level\ntype Row\n    array<Leaf> leaves\n"
LEAF_LISTS = "type Leaf\n    array<float> values\ntype Row\n    array<Leaf> leaves\n"
LISTS_OF_OBJECTS = {
    # The closes, 16 and then 14, with the opens, 10 and then 20.
    "by_the_constructor": (
        LEAVES, "Row.new(array.from(Leaf.new(close), Leaf.new(open)))",
        "b.leaves.get(0).level * 100 + b.leaves.get(1).level",
        "-1 -1 -1 1610 1610 1610 1610 1420"),
    "by_a_variable_out_of_a_function": (
        LEAVES + "make() =>\n    Row.new(array.from(Leaf.new(close), Leaf.new(open)))\n"
        "v = make()\n", "v",
        "b.leaves.get(0).level * 100 + b.leaves.get(1).level",
        "-1 -1 -1 1610 1610 1610 1610 1420"),
    # One list for all hours: its last close, and how many there are.
    "that_the_script_keeps": (
        LEAVES + "var v = Row.new(array.new<Leaf>())\nv.leaves.push(Leaf.new(close))\n", "v",
        "b.leaves.last().level * 100 + b.leaves.size()", "-1 -1 -1 1601 1601 1601 1601 1402"),
    # Ten times the high and the low. The rising hour adds a half, a quarter and an eighth.
    "with_every_kind_of_field": (
        SIDE + "type Leaf\n    int n\n    bool up\n    string side\n    Side way\n"
        "    chart.point at\ntype Row\n    array<Leaf> leaves\nseen(Leaf one) =>\n"
        '    one.n * 10 + one.at.price + (one.up ? 0.5 : 0) + (one.side == "up" ? 0.25 : 0)'
        " + (one.way == Side.up ? 0.125 : 0)\n",
        'Row.new(array.from(Leaf.new(int(high), close > open, close > open ? "up" : "down", '
        "close > open ? Side.up : Side.down, chart.point.now(low))))",
        "seen(b.leaves.get(0))", "-1 -1 -1 179.875 179.875 179.875 179.875 233"),
    # The falling hour has no second object, and the list keeps its place.
    "with_a_missing_object": (
        LEAVES, "Row.new(array.from(Leaf.new(close), close > open ? Leaf.new(open) : na))",
        "b.leaves.size() * 100 + (na(b.leaves.get(1)) ? 0.0 : b.leaves.get(1).level)",
        "-1 -1 -1 210 210 210 210 200"),
    # The rising hour has an empty list. The falling one has its close and its open, 14 and 20,
    # and a missing object between them.
    "that_is_empty_or_has_a_hole": (
        LEAVES + "v = Row.new(array.new<Leaf>())\nif close < open\n"
        "    v.leaves.push(Leaf.new(close))\n    v.leaves.push(close > open ? Leaf.new(low) : na)\n"
        "    v.leaves.push(Leaf.new(open))\n", "v",
        "b.leaves.size() == 3 and na(b.leaves.get(1)) "
        "? b.leaves.get(0).level * 100 + b.leaves.get(2).level : b.leaves.size()",
        "-1 -1 -1 0 0 0 0 1420"),
    # The high of the rising hour and the closes.
    "with_objects_in_its_objects": (
        "type Top\n    float v\ntype Leaf\n    Top top\n    float level\n"
        "type Row\n    array<Leaf> leaves\n",
        "Row.new(array.from(Leaf.new(close > open ? Top.new(high) : na, close)))",
        "b.leaves.get(0).level + (na(b.leaves.get(0).top) ? 0.0 : b.leaves.get(0).top.v * 100)",
        "-1 -1 -1 1716 1716 1716 1716 14"),
    # A thousand times the hours' beginnings, 0 and 3600000: more than 32 bits hold.
    "with_large_whole_numbers": (
        "type Leaf\n    int at\ntype Row\n    array<Leaf> leaves\n"
        "var v = Row.new(array.new<Leaf>())\nv.leaves.push(Leaf.new(time * 1000))\n", "v",
        "b.leaves.last().at / 1000000 + b.leaves.size() * 10000",
        "-1 -1 -1 10000 10000 10000 10000 23600"),
    # The objects of the list hold lists themselves. A list of one number, an empty one, which
    # the falling hour has no object for, and one of two: the open, and the high a hundred times.
    # Ten thousand for each place in the list of objects.
    "with_lists_in_its_objects": (
        LEAF_LISTS,
        "Row.new(array.from(Leaf.new(array.from(close)), "
        "close > open ? Leaf.new(array.new<float>()) : na, Leaf.new(array.from(open, high))))",
        "b.leaves.size() * 10000 + b.leaves.last().values.get(1) * 100 "
        "+ b.leaves.last().values.get(0)",
        "-1 -1 -1 31710 31710 31710 31710 32220"),
    # The closes in lists that the script keeps, 16 and then 14, and a thousand for each number.
    "with_a_list_that_the_script_keeps_in_its_object": (
        LEAF_LISTS + "var v = Row.new(array.from(Leaf.new(array.new<float>())))\n"
        "v.leaves.first().values.push(close)\n", "v",
        "b.leaves.first().values.last() + b.leaves.first().values.size() * 1000",
        "-1 -1 -1 1016 1016 1016 1016 2014"),
    "with_a_list_that_can_be_na_in_its_object": (
        LEAF_LISTS, "Row.new(array.from(Leaf.new(close > open ? array.from(close) : na)))",
        "na(b.leaves.first().values) ? -2.0 : b.leaves.first().values.first()",
        "-1 -1 -1 16 16 16 16 -2"),
    # Two columns with the high and the low, and the close ten thousand times.
    "with_a_matrix_and_a_map_in_its_object": (
        SIDE + "type Leaf\n    matrix<float> cells\n    map<Side, float> ends\n"
        "type Row\n    array<Leaf> leaves\n"
        "make() =>\n    one = Leaf.new(matrix.new<float>(1, 2, high), map.new<Side, float>())\n"
        "    one.cells.set(0, 1, low)\n    one.ends.put(Side.down, close)\n"
        "    Row.new(array.from(one))\n", "make()",
        "b.leaves.first().ends.get(Side.down) * 10000 + b.leaves.first().cells.get(0, 0) * 100 "
        "+ b.leaves.first().cells.get(0, 1)",
        "-1 -1 -1 161709 161709 161709 161709 142213"),
    "with_a_list_of_points_in_its_object": (
        "type Leaf\n    array<chart.point> points\ntype Row\n    array<Leaf> leaves\n",
        "Row.new(array.from(Leaf.new(array.from(chart.point.now(high), chart.point.now(low)))))",
        "b.leaves.first().points.get(0).price * 100 + b.leaves.first().points.get(1).price",
        "-1 -1 -1 1709 1709 1709 1709 2213"),
    # The second object of the list has two of its own. Each has the open or the high, 10 and 17.
    "with_a_list_of_objects_in_its_objects": (
        "type Twig\n    float v\ntype Leaf\n    array<Twig> twigs\n"
        "type Row\n    array<Leaf> leaves\n",
        "Row.new(array.from(Leaf.new(array.from(Twig.new(close))), "
        "Leaf.new(array.from(Twig.new(open), Twig.new(high)))))",
        "b.leaves.last().twigs.last().v * 100 + b.leaves.last().twigs.first().v",
        "-1 -1 -1 1710 1710 1710 1710 2220"),
}


@pytest.mark.parametrize("name", list(LISTS_OF_OBJECTS))
def test_a_field_of_a_requested_object_can_hold_a_list_of_objects(name):
    lines, asked, reading, expected = LISTS_OF_OBJECTS[name]
    assert _observe(
        lines + f'b = request.security(syminfo.tickerid, "60", {asked})\n'
        f"actual = na(b) ? -1.0 : {reading}\n") == expected


# A field that has ``na`` in place of a list on one of the two hours: for each row the lines of a
# script, what the request asks for, what the chart reads of the object ``b``, and its value on
# each bar. A field that holds ``na`` in Pine holds it on the chart as on the requested bar.
LISTED = "type Row\n    float level\n    array<float> values\n"
RISING_LIST = "Row.new(close, close > open ? array.from(high, low) : na)"
MISSING_LISTS = {
    # The rising hour has its high and its low, 17 and 9.
    "by_the_constructor": (
        LISTED, RISING_LIST, "na(b.values) ? -2.0 : b.values.get(0) * 100 + b.values.get(1)",
        "-1 -1 -1 1709 1709 1709 1709 -2"),
    "by_a_variable": (
        LISTED + f"v = {RISING_LIST}\n", "v",
        "na(b.values) ? -2.0 : b.values.get(0) * 100 + b.values.get(1)",
        "-1 -1 -1 1709 1709 1709 1709 -2"),
    # An empty list is one.
    "beside_an_empty_one": (
        LISTED, "Row.new(close, close > open ? array.new<float>() : na)",
        "na(b.values) ? -2.0 : b.values.size()", "-1 -1 -1 0 0 0 0 -2"),
    # Both hours have a list, 17 with 9 and 22 with 13. Another object of the script has none.
    "in_another_object": (
        LISTED + "make() =>\n    Row.new(close, array.from(high, low))\n"
        "Row empty = Row.new(close, na)\n", "make()",
        "b.values.get(0) * 100 + b.values.get(1)", "-1 -1 -1 1709 1709 1709 1709 2213"),
    "in_an_object_in_it": (
        LISTED + "type Top\n    Row row\n", f"Top.new({RISING_LIST})",
        "na(b.row.values) ? -2.0 : b.row.values.get(0)", "-1 -1 -1 17 17 17 17 -2"),
    # The falling hour begins at 3600000. A thousand times that needs more than 32 bits.
    "of_large_whole_numbers": (
        "type Row\n    array<int> times\n",
        "Row.new(close > open ? na : array.from(time * 1000))",
        "na(b.times) ? -2.0 : b.times.get(0) / 1000000", "-1 -1 -1 -2 -2 -2 -2 3600"),
    # The closes, 16 and then 14.
    "of_objects": (
        LEAVES, "Row.new(close > open ? array.from(Leaf.new(close)) : na)",
        "na(b.leaves) ? -2.0 : b.leaves.get(0).level", "-1 -1 -1 16 16 16 16 -2"),
    "of_objects_in_another_object": (
        LEAVES + "make() =>\n    Row.new(array.from(Leaf.new(close)))\nRow empty = Row.new(na)\n",
        "make()", "b.leaves.get(0).level", "-1 -1 -1 16 16 16 16 14"),
    # Ten where the map is missing, and one where the matrix is.
    "a_matrix_and_a_map": (
        "type Grid\n    matrix<float> cells\n    map<string, float> names\n"
        "make() =>\n    close > open ? Grid.new(matrix.new<float>(1, 1, high), na) : "
        "Grid.new(na, map.new<string, float>())\n", "make()",
        "(na(b.names) ? 10 : 0) + (na(b.cells) ? 1 : 0)", "-1 -1 -1 10 10 10 10 1"),
}


@pytest.mark.parametrize("name", list(MISSING_LISTS))
def test_a_list_that_the_requested_bar_leaves_na_is_na_on_the_chart(name):
    # expectation corrected: a refusal (PF-E3131) for a field that can hold na -> the values.
    lines, asked, reading, expected = MISSING_LISTS[name]
    assert _observe(
        lines + f'b = request.security(syminfo.tickerid, "60", {asked})\n'
        f"actual = na(b) ? -1.0 : {reading}\n") == expected


def test_a_function_requests_an_object_with_a_list_of_objects():
    # The closes, 16 and then 14.
    assert _observe(
        LEAVES + "pull(float source) =>\n    v = Row.new(array.from(Leaf.new(source)))\n"
        '    request.security(syminfo.tickerid, "60", v)\nb = pull(close)\n'
        "actual = na(b) ? -1.0 : b.leaves.get(0).level\n") == "-1 -1 -1 16 16 16 16 14"


# What the chart does on each bar with the object ``b`` that it has: for each row the lines of a
# script, what the request asks for, that line, and what the chart reads. Each of them counts the
# bars since the object came.
COUNTED = "type Row\n    float level\n    int seen = 0\n"
CHANGED = {
    "by_the_constructor": (COUNTED, "Row.new(close)", "b.seen += 1", "b.seen"),
    "by_a_variable": (COUNTED + "v = Row.new(close)\n", "v", "b.seen += 1", "b.seen"),
    "by_a_function": (
        COUNTED + "make() =>\n    Row.new(close)\n", "make()", "b.seen += 1", "b.seen"),
    "an_object_in_it": (
        "type Inner\n    int seen = 0\ntype Row\n    Inner inside\n    float level\n",
        "Row.new(Inner.new(), close)", "b.inside.seen += 1", "b.inside.seen"),
    "a_list_in_it": (
        BOOK, "Book.new(array.from(high, low), hl2)", "b.values.push(close)",
        "b.values.size() - 2"),
    "a_list_in_it_that_can_be_na": (
        BOOK, "Book.new(close > 0 ? array.from(high, low) : na, hl2)", "b.values.push(close)",
        "b.values.size() - 2"),
    "an_object_of_a_list_in_it": (
        LEAVES, "Row.new(array.from(Leaf.new(0 * close), Leaf.new(open)))",
        "Leaf one = b.leaves.get(0)\n    one.level += 1", "b.leaves.get(0).level"),
    "a_list_in_an_object_of_a_list_in_it": (
        LEAF_LISTS, "Row.new(array.from(Leaf.new(array.from(high))))",
        "b.leaves.first().values.push(close)", "b.leaves.first().values.size() - 1"),
    # The request has one object for all hours, and the chart a new one for each.
    "an_object_that_the_request_keeps": (
        COUNTED + "keep() =>\n    var Row kept = Row.new(close)\n    kept.level := close\n"
        "    kept\n", "keep()", "b.seen += 1", "b.seen"),
}


@pytest.mark.parametrize("name", list(CHANGED))
def test_what_the_chart_writes_into_a_requested_object_stays_until_the_next_one(name):
    # As on TradingView for the first row, for the object in an object and for the one that the
    # request keeps: 1, 2, 3 and 4 on the four bars of an hour. The object was made anew on each
    # bar: 1 on all.
    lines, asked, change, reading = CHANGED[name]
    assert _observe(
        lines + f'b = request.security(syminfo.tickerid, "60", {asked})\n'
        f"if not na(b)\n    {change}\nactual = na(b) ? -1.0 : {reading}\n"
    ) == "-1 -1 -1 1 2 3 4 1"


@pytest.mark.parametrize("lines, reading, expected", [
    # One bar has the object, and the next one that has one is the last bar of the next hour.
    # Recorded on TradingView on 25 December 2026, as is the hour without an object.
    ('b = request.security(syminfo.tickerid, "60", Row.new(close), gaps = barmerge.gaps_on)\n',
     "b.seen", "-1 -1 -1 1 -1 -1 -1 1"),
    # The falling hour has no object.
    ('b = request.security(syminfo.tickerid, "60", close > open ? Row.new(close) : na)\n',
     "b.seen", "-1 -1 -1 1 2 3 4 -1"),
    # A hundred times the count, and the closes, 16 and then 14.
    ('[b, c] = request.security(syminfo.tickerid, "60", [Row.new(close), close])\n',
     "b.seen * 100 + c", "-1 -1 -1 116 216 316 416 114"),
    ('pull() =>\n    request.security(syminfo.tickerid, "60", Row.new(close))\nb = pull()\n',
     "b.seen", "-1 -1 -1 1 2 3 4 1"),
    # A half hour has two bars, so its own count goes 1, 2, 1, 2 beside that of the hour.
    ('b = request.security(syminfo.tickerid, "60", Row.new(close))\n'
     'c = request.security(syminfo.tickerid, "30", Row.new(close))\n'
     "if not na(c)\n    c.seen += 1\n", "b.seen * 10 + c.seen", "-1 -1 -1 11 22 31 42 11"),
    # With lookahead an hour's object is there from the hour's first bar on.
    ('b = request.security(syminfo.tickerid, "60", Row.new(close), '
     'lookahead = barmerge.lookahead_on)\n', "b.seen", "1 2 3 4 1 2 3 4"),
], ids=["with gaps", "missing in an hour", "in a tuple", "out of a function", "beside another",
        "with lookahead"])
def test_a_changed_object_goes_with_the_value_that_it_came_with(lines, reading, expected):
    assert _observe(
        COUNTED + lines + "if not na(b)\n    b.seen += 1\n"
        f"actual = na(b) ? -1.0 : {reading}\n") == expected


def test_a_requested_object_is_found_in_a_list_until_the_next_one():
    # The list gets one object an hour.
    assert _observe(
        COUNTED + "var held = array.new<Row>()\n"
        'b = request.security(syminfo.tickerid, "60", Row.new(close))\n'
        "if not na(b) and not held.includes(b)\n    held.push(b)\nactual = held.size()\n"
    ) == "0 0 0 1 1 1 1 2"


def test_only_a_script_that_changes_or_looks_for_something_keeps_the_object():
    # No other one can tell it from an object that is made anew.
    request = COUNTED + 'b = request.security(syminfo.tickerid, "60", Row.new(close))\n'
    assert "_pf_values_given_" not in transpile(HEADER + request + "plot(b.level + b.seen)\n")
    assert "_pf_values_given_" in transpile(HEADER + request + "if not na(b)\n    b.seen += 1\n")


# An array of objects by itself: for each row the lines of a script, what the request asks for,
# what the chart does with the array ``b`` on each bar, what it reads, and its value there.
SHELF = "type Leaf\n    float level\n    int seen = 0\n"
KEPT_SHELF = SHELF + "var v = array.new<Leaf>()\nv.push(Leaf.new(close))\n"
ARRAYS_OF_OBJECTS = {
    # A hundred for each hour, and the last close: 16, then 14.
    "that_lines_of_the_script_make": (
        SHELF + "var hours = 0\nhours += 1\n", "array.from(Leaf.new(hours), Leaf.new(close))", "",
        "b.first().level * 100 + b.last().level", "-1 -1 -1 116 116 116 116 214"),
    "that_is_made_on_each_bar": (
        SHELF + "v = array.new<Leaf>()\nv.push(Leaf.new(close))\n", "v", "",
        "b.size() * 100 + b.last().level", "-1 -1 -1 116 116 116 116 114"),
    "that_a_function_keeps": (
        SHELF + "keep() =>\n    var v = array.new<Leaf>()\n    v.push(Leaf.new(close))\n    v\n",
        "keep()", "", "b.size() * 100 + b.last().level", "-1 -1 -1 116 116 116 116 214"),
    "with_gaps": (
        KEPT_SHELF, "v, gaps = barmerge.gaps_on", "", "b.size() * 100 + b.last().level",
        "-1 -1 -1 116 -1 -1 -1 214"),
    "with_lists_in_its_objects": (
        "type Leaf\n    array<float> values\nvar v = array.new<Leaf>()\n"
        "v.push(Leaf.new(array.from(open, close)))\n", "v", "",
        "b.size() * 100 + b.last().values.last()", "-1 -1 -1 116 116 116 116 214"),
    # The chart puts one object more into it on each bar. The next hour gives two and gets one.
    "that_the_chart_adds_to": (
        KEPT_SHELF, "v", "b.push(Leaf.new(0.0))", "b.size()", "-1 -1 -1 2 3 4 5 3"),
    # The chart counts its bars in the first object.
    "with_an_object_that_the_chart_changes": (
        KEPT_SHELF, "v", "Leaf one = b.first()\n    one.seen += 1", "b.first().seen",
        "-1 -1 -1 1 2 3 4 1"),
}


@pytest.mark.parametrize("no_value", ["na(b)", "b.size() == 0"], ids=["na", "empty"])
@pytest.mark.parametrize("name", list(ARRAYS_OF_OBJECTS))
def test_a_request_gives_an_array_of_objects(name, no_value):
    # As on TradingView for scripts that ask ``na()``, with three objects in the array: the values
    # of the last hours, gaps, 4, 5, 6 and 7 objects on the four bars of an hour, and a count of
    # 1, 2, 3 and 4 in the second one.
    # A script that doesn't ask reads an empty array where there is no value.
    lines, asked, change, reading, expected = ARRAYS_OF_OBJECTS[name]
    assert _observe(
        lines + f'b = request.security(syminfo.tickerid, "60", {asked})\n'
        + (f"if not ({no_value})\n    {change}\n" if change else "")
        + f"actual = {no_value} ? -1.0 : {reading}\n") == expected


@pytest.mark.parametrize("lines, asked", [
    (KEPT_SHELF, "[v, close]"),
    (SHELF + "both() =>\n    var v = array.new<Leaf>()\n    v.push(Leaf.new(close))\n"
     "    [v, close]\n", "both()"),
], ids=["written out", "out of a function"])
def test_an_array_of_objects_can_be_a_part_of_a_requested_tuple(lines, asked):
    # A hundred for each hour, and the close.
    assert _observe(
        lines + f'[b, c] = request.security(syminfo.tickerid, "60", {asked})\n'
        "actual = b.size() == 0 ? -1.0 : b.size() * 100 + c\n") == "-1 -1 -1 116 116 116 116 214"


# Objects that one line asks for on two timeframes in turn: for each row lines of a script, what
# the request asks for, how the chart counts its bars in the object ``b``, and that count.
IN_TURN = {
    "with_plain_values": (COUNTED, "Row.new(close)", "b.seen += 1", "b.seen"),
    "with_an_enum": (
        SIDE + "type Row\n    Side side\n    int seen = 0\n", "Row.new(Side.up)",
        "b.seen += 1", "b.seen"),
    "with_a_point": (
        "type Row\n    chart.point at\n    int seen = 0\n",
        "Row.new(chart.point.from_index(0, high))", "b.seen += 1", "b.seen"),
    "with_a_list_of_objects": (
        LEAVES, "Row.new(array.from(Leaf.new(close)))", "b.leaves.push(Leaf.new(close))",
        "b.leaves.size() - 1"),
    "with_an_array_by_itself": (
        KEPT_SHELF, "v", "Leaf one = b.first()\n        one.seen += 1", "b.first().seen"),
}
IN_TURN_LOOP = 'actual = 0.0\nfor period in array.from("60", "30")\n    b = '


def _counts_in_turn(change: str, reading: str) -> str:
    return (f"    if not na(b)\n        {change}\n"
            f'        actual += ({reading}) * (period == "60" ? 10 : 1)\n')


@pytest.mark.parametrize("name", list(IN_TURN))
def test_each_timeframe_of_a_line_keeps_its_own_object(name):
    # Ten times the bars since the hour's object came, and those since the half hour's did.
    # As on TradingView for the first row: 1, 2, 3 and 4 beside 1, 2, 1 and 2 in each hour.
    # expectation corrected: PF-E3131 -> the counts for the other rows, because the timeframes
    # keep their objects there. Each turn had a new one in the first row: 1 beside 1.
    lines, asked, change, reading = IN_TURN[name]
    assert _observe(
        lines + IN_TURN_LOOP + f"request.security(syminfo.tickerid, period, {asked})\n"
        + _counts_in_turn(change, reading)) == "0 1 2 11 22 31 42 11"


def test_a_function_that_a_loop_calls_keeps_an_object_for_each_timeframe():
    lines, asked, change, reading = IN_TURN["with_an_enum"]
    assert _observe(
        lines + f"pull(string period) => request.security(syminfo.tickerid, period, {asked})\n"
        + IN_TURN_LOOP + "pull(period)\n" + _counts_in_turn(change, reading)
    ) == "0 1 2 11 22 31 42 11"


def test_a_timeframe_that_changes_from_bar_to_bar_comes_back_to_its_object():
    # Every second bar asks for the hour, whose object is there from the fourth bar on: it counts
    # 1 on the fifth bar and 2 on the seventh. The bars between have a half hour's new one.
    assert _observe(
        COUNTED + 'period = bar_index % 2 == 0 ? "60" : "30"\n'
        "b = request.security(syminfo.tickerid, period, Row.new(close))\n"
        "if not na(b)\n    b.seen += 1\nactual = na(b) ? -1.0 : b.seen\n") == "-1 1 -1 1 1 1 2 1"


def test_two_calls_of_a_function_outside_of_a_loop_keep_an_object_each():
    lines, asked, _change, _reading = IN_TURN["with_an_enum"]
    assert _observe(
        lines + f"pull(string period) => request.security(syminfo.tickerid, period, {asked})\n"
        'a = pull("60")\nb = pull("30")\n'
        "if not na(a)\n    a.seen += 1\nif not na(b)\n    b.seen += 1\n"
        "actual = (na(a) ? 0 : a.seen * 10) + (na(b) ? 0 : b.seen)\n") == "0 1 2 11 22 31 42 11"


# An object as a part of a tuple: for each row lines of a script, what the request asks for,
# what the chart reads of the object ``b`` and of ``c`` beside it, and its value on each bar.
TUPLES = {
    # The close, 16 and then 14, stands beside the object with the high, 17 and then 22.
    "a_constructor": (
        "", "[R.new(high, low), close]", "b.hi * 100 + c", "na na na 1716 1716 1716 1716 2214"),
    "a_variable": (
        "v = R.new(high, low)\n", "[v, close]", "b.hi * 100 + c",
        "na na na 1716 1716 1716 1716 2214"),
    "a_function_that_gives_both": (
        "pair() =>\n    [R.new(high, low), close]\n", "pair()", "b.hi * 100 + c",
        "na na na 1716 1716 1716 1716 2214"),
    "a_function_with_arguments": (
        "pair(source, other) =>\n    [R.new(source, low), other]\n",
        "pair(other = close, source = high)", "b.hi * 100 + c",
        "na na na 1716 1716 1716 1716 2214"),
    # The second hour has a close and no object.
    "an_object_that_only_a_rising_hour_has": (
        "", "[close > open ? R.new(high, low) : na, close]", "na(b) ? -c : b.hi",
        "na na na 17 17 17 17 -14"),
    # The open, 10 and then 20, in the second object.
    "two_objects": (
        "", "[R.new(high, low), R.new(open, close)]", "b.hi * 100 + c.hi",
        "na na na 1710 1710 1710 1710 2220"),
    # The hours are 0 and 1: a whole number out of a tuple has room for a half.
    "a_whole_number_beside_it": (
        "", "[R.new(high, low), bar_index]", "b.hi + c / 2", "na na na 17 17 17 17 22.5"),
    "a_text_beside_it": (
        "v = R.new(high, low)\n", '[v, close > open ? "up" : "down"]',
        'b.hi + (c == "up" ? 0.5 : 0.25)', "na na na 17.5 17.5 17.5 17.5 22.25"),
    # The high of the rising hour, 17, and the low of the falling one, 13. The C++ held a number
    # for a point that ``?:`` chooses, and didn't compile.
    "a_choice_of_points": (
        "", "[close > open ? chart.point.from_index(0, high) : chart.point.from_index(0, low), "
        "close]", "b.price * 100 + c", "na na na 1716 1716 1716 1716 1314"),
}


@pytest.mark.parametrize("name", list(TUPLES))
def test_an_object_can_be_a_part_of_a_requested_tuple(name):
    lines, asked, reading, expected = TUPLES[name]
    assert _observe(
        RANGE + lines + f'[b, c] = request.security(syminfo.tickerid, "60", {asked})\n'
        f"actual = {reading}\n") == expected


def test_an_object_of_a_tuple_is_a_variable_like_any_other():
    # A function reads it, and the bar before has one from the fifth bar on: 17 + 17, 17 + 22.
    assert _observe(
        RANGE + '[b, c] = request.security(syminfo.tickerid, "60", [R.new(high, low), close])\n'
        "top() => b.hi\nbefore = b[1]\n"
        "actual = na(before) ? -1.0 : before.hi + top()\n") == "-1 -1 -1 -1 34 34 34 39"


# The objects of the four quarters of each hour: for each row lines of a script, what the
# request asks for, lines that read the list ``b`` into ``seen``, and that on both hours. The
# highs of the quarters are 12, 14, 14 and 17, then 22, 22, 20 and 20, and their lows 9, 10,
# 11 and 11, then 19, 17, 16 and 13. The third one falls, then the second and the fourth.
FINER = {
    "a_constructor": (
        "", "R.new(high, low)", "seen = b.size() * 1000 + b.last().hi * 10 + b.first().lo\n",
        "4179 4219"),
    # The low stands first in a falling quarter: 12 + 14 + 11 + 17 and 22 + 17 + 20 + 13.
    "a_choice": (
        "", "close > open ? R.new(high, low) : R.new(low, high)",
        "seen = 0.0\nfor one in b\n    seen += one.hi\n", "54 72"),
    "a_variable": (
        "v = R.new(high, low)\n", "v", "seen = b.get(1).hi * 100 + b.get(1).lo\n", "1410 2217"),
    # A quarter without an object has none in the list, which keeps its length, as on TradingView
    # (recorded on 24 December 2026).
    "an_object_that_only_a_rising_quarter_has": (
        "", "close > open ? R.new(high, low) : na",
        "seen = 0.0\nfor one in b\n    seen += na(one) ? 100.0 : one.hi\n", "143 242"),
    # Ten times the sum of the highs, and 2 for each rising quarter: 3 and 2 of them.
    "every_kind_of_field": (
        MARK, 'Mark.new(int(high), close > open, close > open ? "up" : "down", low)',
        "seen = 0.0\nfor one in b\n"
        '    seen += one.n * 10 + (one.up ? 1 : 0) + (one.side == "up" ? 1 : 0)\n', "576 844"),
    # The last quarters begin 45 and 105 minutes after the start: more than 32 bits hold.
    "a_large_whole_number": (
        "type Stamp\n    int t\n", "Stamp.new(time * 1000)", "seen = b.last().t / 1000000\n",
        "2700 6300"),
    # The middle of the last quarter is 14, and then 16.5.
    "an_object_in_an_object": (
        "type Pair\n    R both\n    float mid\n", "Pair.new(R.new(high, low), hl2)",
        "seen = b.last().both.hi + b.last().mid\n", "31 36.5"),
    # The closes, less those of the falling quarters: 11 + 13 - 12 + 16 and 21 - 18 + 19 - 14.
    "an_enum": (
        SIDE_ROW, "Row.new(close > open ? Side.up : Side.down, close)",
        "seen = 0.0\nfor one in b\n    seen += one.side == Side.up ? one.level : -one.level\n",
        "28 8"),
    "an_enum_by_a_variable": (
        SIDE_ROW + "v = Row.new(close > open ? Side.up : Side.down, close)\n", "v",
        "seen = 0.0\nfor one in b\n    seen += one.side == Side.up ? one.level : -one.level\n",
        "28 8"),
    # Ten thousand for each quarter, a hundred times the last high, and the first low.
    "a_list": (
        BOOK, "Book.new(array.from(high, low), hl2)",
        "seen = b.size() * 10000 + b.last().values.get(0) * 100 + b.first().values.get(1)\n",
        "41709 42019"),
    # One list for all quarters, which has a high more in each. The four objects have 1, 2, 3 and
    # 4 numbers, then 5, 6, 7 and 8, a hundred for each of them, and the last ones are the highs.
    "a_list_that_the_script_keeps": (
        BOOK + "var v = Book.new(array.new<float>(), 0.0)\nv.values.push(high)\n", "v",
        "seen = 0.0\nfor one in b\n    seen += one.values.size() * 100 + one.values.last()\n",
        "1057 2684"),
    # Two numbers in a rising quarter and none in a falling one, in the order of the quarters.
    "a_list_that_is_empty_in_a_falling_quarter": (
        LISTED, "Row.new(close, close > open ? array.from(high, low) : array.new<float>())",
        "seen = 0.0\nfor one in b\n    seen := seen * 10 + one.values.size()\n", "2202 2020"),
    # Nine stands for no list.
    "a_list_that_is_na_in_a_falling_quarter": (
        LISTED, RISING_LIST,
        "seen = 0.0\nfor one in b\n"
        "    seen := seen * 10 + (na(one.values) ? 9 : one.values.size())\n", "2292 2929"),
    # The highs of the rising quarters, and a thousand for each quarter without an object.
    "a_list_in_an_object_that_only_a_rising_quarter_has": (
        BOOK, "close > open ? Book.new(array.from(high, low), hl2) : na",
        "seen = 0.0\nfor one in b\n    seen += na(one) ? 1000 : one.values.first()\n",
        "1043 2042"),
    "a_list_of_large_whole_numbers": (
        "type Row\n    array<int> times\n", "Row.new(array.from(time * 1000))",
        "seen = b.last().times.get(0) / 1000000\n", "2700 6300"),
    # The highs of the rising quarters, and a thousand for each missing number.
    "a_list_with_a_missing_whole_number": (
        "type Row\n    array<int> highs\n", "Row.new(array.from(close > open ? int(high) : na))",
        "seen = 0.0\nfor one in b\n"
        "    seen += na(one.highs.first()) ? 1000 : one.highs.first()\n", "1043 2042"),
    # Five for a rising quarter and two for a falling one.
    "lists_of_texts_and_bools": (
        "type Row\n    array<string> words\n    array<bool> ups\n",
        'Row.new(array.from(close > open ? "up" : "down"), array.from(close > open))',
        "seen = 0.0\nfor one in b\n"
        '    seen := seen * 10 + (one.words.first() == "up" ? 1 : 2) + (one.ups.first() ? 4 : 0)\n',
        "5525 5252"),
    # Two rows and three columns: the high in the first row, and the low in the second one.
    "a_matrix": (
        "type Grid\n    matrix<float> cells\nv = Grid.new(matrix.new<float>(2, 3, 0.0))\n"
        "v.cells.set(0, 1, high)\nv.cells.set(1, 2, low)\n", "v",
        "cells = b.last().cells\nseen = cells.rows() * 100000 + cells.columns() * 10000 "
        "+ cells.get(0, 1) * 100 + cells.get(1, 2)\n", "231711 232013"),
    # Ten thousand for each of the two keys, a hundred times the open, and the close.
    "a_map": (
        "type Ends\n    map<string, float> named\nv = Ends.new(map.new<string, float>())\n"
        'v.named.put("open", open)\nv.named.put("close", close)\n', "v",
        "ends = b.last().named\n"
        'seen = ends.size() * 10000 + ends.get("open") * 100 + ends.get("close")\n',
        "21216 21914"),
    # One for a matrix and two for a map. A rising quarter has the first alone, a falling one the
    # second.
    "a_matrix_and_a_map_that_can_be_na": (
        "type Grid\n    matrix<float> cells\n    map<string, float> names\n"
        "make() =>\n    close > open ? Grid.new(matrix.new<float>(1, 1, high), na) : "
        "Grid.new(na, map.new<string, float>())\n", "make()",
        "seen = 0.0\nfor one in b\n"
        "    seen := seen * 10 + (na(one.cells) ? 0 : 1) + (na(one.names) ? 0 : 2)\n",
        "1121 1212"),
    # A hundred times the last close, and the first open.
    "a_list_of_objects": (
        LEAVES, "Row.new(array.from(Leaf.new(close), Leaf.new(open)))",
        "seen = b.last().leaves.get(0).level * 100 + b.first().leaves.get(1).level\n",
        "1610 1420"),
    # The closes again, less those of the falling quarters.
    "a_list_of_objects_with_an_enum": (
        SIDE + "type Leaf\n    Side side\n    float level\ntype Row\n    array<Leaf> leaves\n",
        "Row.new(array.from(Leaf.new(close > open ? Side.up : Side.down, close)))",
        "seen = 0.0\nfor one in b\n    Leaf leaf = one.leaves.first()\n"
        "    seen += leaf.side == Side.up ? leaf.level : -leaf.level\n", "28 8"),
    # A hundred times the four highs, 57 and then 84, and the four closes, 52 and then 72.
    "lists_in_the_objects_of_a_list": (
        LEAF_LISTS,
        "Row.new(array.from(Leaf.new(array.from(close)), Leaf.new(array.from(open, high))))",
        "seen = 0.0\nfor one in b\n    seen += one.leaves.get(1).values.get(1) * 100 "
        "+ one.leaves.get(0).values.get(0)\n", "5752 8472"),
}


@pytest.mark.parametrize("name", list(FINER))
def test_finer_bars_give_a_list_of_objects(name):
    lines, asked, reading, expected = FINER[name]
    assert _observe(
        RANGE + lines + f'b = request.security_lower_tf(syminfo.tickerid, "15", {asked})\n'
        + reading + "actual = seen\n", chart="60") == expected


@pytest.mark.parametrize("lines, asked, reading", [
    (RANGE, "R.new(high, low)", "b.last().hi"),
    (BOOK, "Book.new(array.from(low, high), hl2)", "b.last().values.last()"),
], ids=["with_plain_fields", "with_a_list"])
def test_finer_bars_give_a_list_for_each_part_of_a_tuple_with_an_object(lines, asked, reading):
    # The last high, 17 and then 20, and the last close, 16 and then 14.
    assert _observe(
        lines + "[b, c] = request.security_lower_tf(\n"
        f'     syminfo.tickerid, "15", [{asked}, close])\n'
        f"actual = {reading} * 100 + c.last()\n", chart="60") == "1716 2014"


LARGER = "-1 -1 -1 -1 -1 -1 -1 -1"
CHANGING = 'frame = bar_index < 4 ? "30" : "15"\n'


@pytest.mark.parametrize("lines, timeframe, asked, ignore, expected", [
    (RANGE, '"30"', "R.new(high, low)", "true", LARGER),
    (RANGE + "v = R.new(high, low)\n", '"30"', "v", "true", LARGER),
    (BOOK, '"30"', "Book.new(array.from(high, low), hl2)", "true", LARGER),
    (RANGE + "ignore = input.bool(true)\n", '"30"', "R.new(high, low)", "ignore", LARGER),
    # The chart's own timeframe isn't larger: each bar has one object.
    (RANGE, '"15"', "R.new(high, low)", "true", "1 1 1 1 1 1 1 1"),
    # Half hours in the first hour and quarters in the second one.
    (RANGE + CHANGING, "frame", "R.new(high, low)", "true", "-1 -1 -1 -1 1 1 1 1"),
    (BOOK + CHANGING, "frame", "Book.new(array.from(high, low), hl2)", "true",
     "-1 -1 -1 -1 1 1 1 1"),
], ids=["by a constructor", "by a variable", "with a list", "with an input",
        "the chart's own timeframe", "a timeframe that changes",
        "a list and a timeframe that changes"])
def test_objects_of_a_larger_timeframe_are_na_where_the_script_asks_for_that(
        lines, timeframe, asked, ignore, expected):
    # TradingView's reference: with that argument the function gives na for a timeframe that is
    # larger than the chart's, and the run goes on.
    assert _observe(
        lines + f"b = request.security_lower_tf(syminfo.tickerid, {timeframe}, {asked},\n"
        f"     ignore_invalid_timeframe = {ignore})\nactual = na(b) ? -1.0 : b.size()\n"
    ) == expected


def test_a_tuple_with_an_object_of_a_larger_timeframe_stops_the_run():
    # As any tuple of arrays does.
    assert "must be finer than script timeframe" in _observe(
        RANGE + '[b, c] = request.security_lower_tf(syminfo.tickerid, "30",\n'
        "     [R.new(high, low), close], ignore_invalid_timeframe = true)\nactual = b.size()\n")


@pytest.mark.parametrize("last_line", ["{}", "[one, two] = {}"], ids=["a_request", "a_declaration"])
def test_a_function_hands_on_the_tuple_of_its_request(last_line):
    request = 'request.security(syminfo.tickerid, "60", [R.new(high, low), close])'
    assert _observe(
        RANGE + f"pull() =>\n    {last_line.format(request)}\n[b, c] = pull()\n"
        "actual = b.hi * 100 + c\n") == "na na na 1716 1716 1716 1716 2214"


@pytest.mark.parametrize("definitions, request_line", [
    pytest.param("", "b = {}", id="top-level"),
    pytest.param("pull() => {}", "b = pull()\n", id="function"),
])
@pytest.mark.parametrize("requested, reading, expected", [
    pytest.param(
        (MARK, MARK_REQUEST),
        "b.n * 100 + b.level + (b.up ? 0.5 : 0) + (b.side == \"up\" ? 0.25 : 0)",
        # 1700 + 9 + 0.5 + 0.25 in the rising hour, 2200 + 13 in the falling one.
        "na na na 1709.75 1709.75 1709.75 1709.75 2213", id="kinds-of-fields",
    ),
    pytest.param(
        (COUNT, COUNT_REQUEST),
        "na(b) ? -1.0 : na(b.n) ? -2.0 : b.n",
        # The second hour closes at 14, not above 15: its number is na.
        "-1 -1 -1 17 17 17 17 -2", id="a-missing-whole-number",
    ),
])
def test_a_field_keeps_its_type_and_its_missing_value(
    definitions, request_line, requested, reading, expected,
):
    declaration, request = requested
    assert _observe(
        declaration + definitions.format(request) + request_line.format(request)
        + f"actual = {reading}\n") == expected


@pytest.mark.parametrize("body, expected", [
    pytest.param(
        'pull(string tf) => request.security(syminfo.tickerid, tf, R.new(high, low))\n'
        'a = pull("60")\nb = pull("30")\n',
        # Hourly highs 17 and 22; half-hourly ones 14, 17, 22 and 20.
        "na na na 1717 1717 1722 1722 2220", id="timeframe",
    ),
    pytest.param(
        "pull(float source) => "
        'request.security(syminfo.tickerid, "60", R.new(source, low))\n'
        "a = pull(high)\nb = pull(close - open)\n",
        # 1700 + 16 - 10, then 2200 + 14 - 20.
        "na na na 1706 1706 1706 1706 2194", id="field",
    ),
    pytest.param(
        "method pull(float source) => "
        'request.security(syminfo.tickerid, "60", R.new(source, low))\n'
        "a = high.pull()\nb = (close - open).pull()\n",
        "na na na 1706 1706 1706 1706 2194", id="field-of-a-method",
    ),
    # The body of an hour, 6 and -6, is below its low, 9 and 13: the low is ``b.hi``.
    pytest.param(
        "pull(float source) =>\n"
        "    v = source > low ? R.new(source, low) : R.new(low, source)\n"
        '    request.security(syminfo.tickerid, "60", v)\n'
        "a = pull(high)\nb = pull(close - open)\n",
        "na na na 1709 1709 1709 1709 2213", id="object-of-the-function",
    ),
    pytest.param(
        "method pull(float source) => request.security(syminfo.tickerid, "
        '"60", source > low ? R.new(source, low) : R.new(low, source))\n'
        "a = high.pull()\nb = (close - open).pull()\n",
        "na na na 1709 1709 1709 1709 2213", id="object-of-the-method",
    ),
])
def test_each_call_of_a_function_requests_its_own_object(body, expected):
    assert _observe(RANGE + body + "actual = a.hi * 100 + b.hi\n") == expected


def test_any_other_na_object_stops_the_run():
    # TradingView stops a run that reads a field of an na object.
    assert _observe(
        RANGE + 'b = request.security(syminfo.tickerid, "60", R.new(high, low))\n'
        "R missing = na\n"
        "actual = na(b) ? missing.hi : b.hi\n"
    ) == "UDT access on na or invalid object ID"


def test_the_requested_bars_evaluate_a_tuple_of_the_fields():
    def evaluator(body: str) -> str:
        found = re.findall(
            r"void _eval_security_0\(const Bar& bar, bool is_complete\) \{\n(.*?)\n    \}",
            transpile(HEADER + body), re.S)
        assert len(found) == 1
        return found[0]

    request = 'request.security(syminfo.tickerid, "60", {})\n'
    assert evaluator(
        RANGE + "b = " + request.format("R.new(high, close - open)") + "plot(b.hi + b.lo)\n"
    ) == evaluator(
        "[hi, lo, given] = " + request.format("[high, close - open, true]") + "plot(hi + lo)\n")


def test_a_request_nothing_reaches_keeps_its_cpp(monkeypatch):
    # Nothing calls ``wrap``, and the body of ``pull`` is written all the same.
    source = (
        HEADER + RANGE
        + 'pull() => request.security(syminfo.tickerid, "60", R.new(high, low))\n'
        + "wrap() => pull()\nplot(close)\n")
    cpp = transpile(source)
    monkeypatch.setattr(
        pineforge_codegen, "lower_requested_objects", lambda *_given: None, raising=False)
    assert transpile(source) == cpp


# Objects of the type ``Row`` that a request can't hand to the chart: for each row lines of a
# script, the line with the request, and the reason that the refusal gives.
KEPT_BACK = {
    "a_drawing_in_the_objects_of_a_list": (
        "type Leaf\n    label mark\ntype Row\n    array<Leaf> leaves\n",
        'Row b = request.security(syminfo.tickerid, "60", '
        "Row.new(array.from(Leaf.new(label.new(bar_index, close)))))\n",
        "its field 'leaves.mark' has the type label"),
    "a_list_of_its_own_type": (
        "type Row\n    float level\n    array<Row> parts\n"
        "make() =>\n    Row.new(close, array.new<Row>())\n",
        'Row b = request.security(syminfo.tickerid, "60", make())\n',
        "its field 'parts' has the type array<Row>"),
    "a_drawing": (
        "type Row\n    label mark\n    float level\n",
        'Row b = request.security(syminfo.tickerid, "60", '
        "Row.new(label.new(bar_index, close), close))\n",
        "its field 'mark' has the type label"),
    "a_drawing_in_an_object_in_it": (
        "type Top\n    label mark\ntype Row\n    Top top\n",
        'Row b = request.security(syminfo.tickerid, "60", '
        "Row.new(Top.new(label.new(bar_index, close))))\n",
        "its field 'top.mark' has the type label"),
    "one_of_its_own_type_in_it": (
        "type Row\n    float level\n    Row next\nmake() =>\n    Row.new(close, Row.new(open))\n",
        'Row b = request.security(syminfo.tickerid, "60", make())\n',
        "its field 'next' has the type Row"),
}


@pytest.mark.parametrize("name", list(KEPT_BACK))
def test_an_object_that_a_request_cannot_hand_over_is_refused_with_the_reason(name):
    lines, request, reason = KEPT_BACK[name]
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + lines + request + "plot(close)\n")
    [found] = refused.value.diagnostics
    assert (found.code, found.args["type_name"], found.args["reason"], found.location.line) == (
        "PF-E3131", "Row", reason, (HEADER + lines).count("\n") + 1)


@pytest.mark.parametrize("name, above, reading", [
    pytest.param("a_drawing", "", "b.level", id="its field"),
    pytest.param("a_drawing_in_the_objects_of_a_list", "", "b.leaves.size()", id="a list in it"),
    pytest.param("a_drawing", "method twice(Row this) => this.level * 2\n", "b.twice()",
                 id="a method of the script"),
])
def test_a_name_without_a_type_for_such_an_object_is_refused_in_the_same_words(
        name, above, reading):
    # What the field or the method alone can tell would mislead: the object has both.
    # A plot is not written into the C++, so a line of the script reads it here.
    lines, request, reason = KEPT_BACK[name]
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + lines + above + request.removeprefix("Row ") + f"actual = {reading}\n")
    [found] = refused.value.diagnostics
    assert (found.code, found.args["reason"]) == ("PF-E3131", reason)


def test_such_a_request_that_nothing_reaches_refuses_no_script():
    # Nothing calls ``pull``.
    lines, request, _reason = KEPT_BACK["a_drawing"]
    assert "GeneratedStrategy" in transpile(
        HEADER + lines + "pull() => " + request.removeprefix("Row b = ") + "plot(close)\n")
