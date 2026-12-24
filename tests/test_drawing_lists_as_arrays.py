"""The lists of live drawings take the places an ordinary array takes.

Scripts recorded on TradingView search ``line.all`` and its siblings, walk
them with a counter, hand them to functions of their own and search their own
arrays of drawings. They print places and counts, and so do these rows. The
programs run on made-up bars, one where nothing else is said.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.helpers import cpp_code_only
from tests._compile import run_emitted_tu
from tests._series_sma_oracle import per_bar_driver, per_bar_rows


HEADER = '//@version=6\nstrategy("drawing lists", overlay = true)\n'
KINDS = ("line", "box", "label", "linefill", "polyline", "table")


def new(kind, *names, start=0):
    """Make alike drawings. Tables need distinct places, also across bars."""
    if kind == "table":
        places = ", ".join(f"position.{row}_{column}"
                           for row in ("top", "middle", "bottom")
                           for column in ("left", "center", "right"))
        return "".join(
            f"{name} = table.new(array.from({places}).get(bar_index + {i}), 1, 1)\n"
            for i, name in enumerate(names, start))
    text = {
        "line": "{0} = line.new(0, 1.0, 1, 2.0)\n",
        "box": "{0} = box.new(0, 2.0, 1, 1.0)\n",
        "label": '{0} = label.new(0, 1.0, "same")\n',
        "linefill": ("{0}_low = line.new(0, 1.0, 1, 1.0)\n"
                     "{0}_high = line.new(0, 2.0, 1, 2.0)\n"
                     "{0} = linefill.new({0}_low, {0}_high, color.red)\n"),
        "polyline": ("{0} = polyline.new(array.from(chart.point.from_index(0, 1.0), "
                     "chart.point.from_index(1, 2.0)))\n"),
    }[kind]
    return "".join(text.format(name) for name in names)


def check(script, expected):
    """Run one bar and compare the named global values as whole numbers."""
    values = "".join(
        f' << " " << static_cast<long long>(strategy.{name})' for name in expected)
    output = run_emitted_tu(transpile(HEADER + script), f"""
#include <iostream>
int main() {{
    GeneratedStrategy strategy;
    Bar bar{{1.0, 1.0, 1.0, 1.0, 1.0, 0}};
    strategy.run(&bar, 1);
    std::cout << strategy.last_error() << "\\n"{values} << "\\n";
}}
""", opt="-O0", label="drawing_lists")
    lines = output.splitlines()
    assert lines[0] == ""
    assert dict(zip(expected, map(int, lines[1].split()))) == expected


def bar_by_bar(script, names, bars):
    """The values that the named globals have at the end of each bar."""
    output = run_emitted_tu(
        transpile(script), per_bar_driver(names, closes=tuple(range(10, 10 + bars))),
        opt="-O0", label="drawing_lists")
    return per_bar_rows(output, len(names), bars)


@pytest.mark.parametrize("kind", KINDS)
def test_a_search_finds_the_place_of_a_live_drawing(kind):
    # The points are equal, so only the drawing itself tells one place from
    # another. Oldest first: one stands at 0, two at 1, three at 2, each of
    # them once. The answer of includes is a bool.
    check(new(kind, "one", "two", "three") + f"""
first_place = {kind}.all.indexof(one)
third_place = array.indexof({kind}.all, three)
last_place = {kind}.all.lastindexof(one)
holds_two = array.includes({kind}.all, two) ? 1 : 0
as_text = str.tostring({kind}.all.includes(two)) == "true" ? 1 : 0
""", {"first_place": 0, "third_place": 2, "last_place": 0, "holds_two": 1, "as_text": 1})


@pytest.mark.parametrize("kind", KINDS)
def test_a_counter_walks_the_live_drawings_from_zero(kind):
    # The counter reads 0, 1, 2, so the digits of counter + 1 spell 123, and
    # all 3 drawings stand where it says.
    check(new(kind, "one", "two", "three") + f"""
digits = 0
matched = 0
for [i, d] in {kind}.all
    digits := digits * 10 + i + 1
    matched += {kind}.all.indexof(d) == i ? 1 : 0
""", {"digits": 123, "matched": 3})


@pytest.mark.parametrize("kind", KINDS)
def test_a_function_gets_the_list_as_it_is_at_the_call(kind):
    # One drawing lives at the first call of the bar and two at the second.
    check(f"count(array<{kind}> xs) => xs.size()\n"
          + new(kind, "one") + f"before = count({kind}.all)\n"
          + new(kind, "two", start=1) + f"after = count({kind}.all)\n",
          {"before": 1, "after": 2})


@pytest.mark.parametrize("kind", KINDS)
def test_a_function_gives_the_list_beside_a_number(kind):
    # Two drawings stand. Each function gives the list and a 2 beside it, and
    # two is at place 1 of every list. The last gives the oldest of them.
    ways = {
        "written": "written() => [@.all, @.all.size()]\n",
        "named": "named() =>\n    living = @.all\n    [living, living.size()]\n",
        "of_the_script": "every = @.all\nof_the_script() => [every, every.size()]\n",
        "beside": "beside(more) => [@.all, more]\n",
        "handed": "handed(xs) => [xs, xs.size()]\n",
        "typed": "typed(array<@> xs) => [xs, xs.size()]\n",
        "through": "through() =>\n    [xs, n] = written()\n    [xs, n]\n",
        "chosen": "chosen(yes) =>\n    if yes\n        [@.all, 2]\n"
                  "    else\n        [array.new<@>(), 0]\n",
    }
    given = {"beside": "2", "handed": "@.all", "typed": "@.all", "chosen": "true"}
    script = new(kind, "one", "two") + "".join(
        made + f"[in_{way}, beside_{way}] = {way}({given.get(way, '')})\n"
        f"place_{way} = in_{way}.indexof(two)\n" for way, made in ways.items())
    script += "oldest() => [@.all.first(), 2]\n[first, beside_first] = oldest()\n"
    script += "place_first = @.all.indexof(first)\n"
    check(script.replace("@", kind), {
        **{f"beside_{way}": 2 for way in (*ways, "first")},
        **{f"place_{way}": 1 for way in ways}, "place_first": 0})


@pytest.mark.parametrize("kind", KINDS)
def test_a_search_in_an_array_of_the_script_compares_the_drawing(kind):
    # The array holds one, two, one: one stands first at 0 and last at 2, two
    # stands in it, and three does not, although its points are the same.
    check(new(kind, "one", "two", "three") + f"""
var array<{kind}> kept = array.new<{kind}>()
kept.push(one)
kept.push(two)
kept.push(one)
first_place = kept.indexof(one)
last_place = array.lastindexof(kept, one)
holds_two = kept.includes(two) ? 1 : 0
holds_three = array.includes(kept, three) ? 1 : 0
""", {"first_place": 0, "last_place": 2, "holds_two": 1, "holds_three": 0})


@pytest.mark.parametrize("script,expected", [
    # A deleted line leaves the list, and the next one moves up to place 0.
    pytest.param(new("line", "one", "two") + """
line.delete(one)
gone = line.all.indexof(one)
still_there = line.all.includes(one) ? 1 : 0
moved_up = line.all.indexof(two)
""", {"gone": -1, "still_there": 0, "moved_up": 0}, id="deleted-before-the-search"),
    # The loop walks the 2 lines there were when it began and makes 2 more.
    pytest.param(new("line", "one", "two") + """
passes = 0
for [i, d] in line.all
    line.new(0, 1.0, 1, 2.0)
    passes := i + 1
alive = line.all.size()
""", {"passes": 2, "alive": 4}, id="made-inside-the-loop"),
    # The function empties its own copy. Its setter and its delete reach the
    # drawings: 1 of the 2 lines lives on, with the new price 7.
    pytest.param("""
drain(array<line> xs) =>
    line.set_y1(xs.first(), 7.0)
    line.delete(xs.last())
    xs.clear()
    xs.size()
""" + new("line", "one", "two") + """
left_over = drain(line.all)
alive = line.all.size()
price = line.get_y1(one)
""", {"left_over": 0, "alive": 1, "price": 7}, id="changed-inside-a-function"),
    # Each written call keeps a counter of its own, so both read 1 call:
    # 1 line gives 1 * 10 + 1 and 2 lines give 2 * 10 + 1. The second call
    # gets the list by a name.
    pytest.param("""
tally(xs) =>
    var calls = 0
    calls += 1
    array.size(xs) * 10 + calls
""" + new("line", "one") + "before = tally(line.all)\n"
        + new("line", "two") + "saved = line.all\nafter = tally(saved)\n",
        {"before": 11, "after": 21}, id="parameter-without-a-type"),
    # Clearing a separate copy leaves the two lines standing.
    pytest.param(new("line", "one", "two") + """
copied = array.copy(line.all)
before = copied.size()
copied.clear()
after = copied.size()
alive = line.all.size()
""", {"before": 2, "after": 0, "alive": 2}, id="copied-and-emptied"),
    # A persistent copy is made after two lines and before the third.
    pytest.param(new("line", "one", "two") + """
var kept = line.all.copy()
line.new(0, 1.0, 1, 2.0)
held = kept.size()
alive = line.all.size()
""", {"held": 2, "alive": 3}, id="a-lasting-copy"),
    # Two names of one list: what one of them empties is empty for the other,
    # and the 2 lines stand.
    pytest.param(new("line", "one", "two") + """
saved = line.all
same = saved
same.clear()
left_over = saved.size()
alive = line.all.size()
""", {"left_over": 0, "alive": 2}, id="two-names-of-one-list"),
    # The parts of a call are worked out from left to right, as TradingView
    # does (test_argument_order.py). The search walks the 1 line that stood
    # before its argument drew the second, and the count sees all 3.
    pytest.param("""
behind(line drawn, int count) => na(drawn) ? 0 : count
""" + new("line", "one") + """
place = line.all.indexof(line.new(0, 1.0, 1, 2.0))
counted = behind(line.new(0, 1.0, 1, 2.0), line.all.size())
""", {"place": -1, "counted": 3}, id="beside-an-argument-that-draws"),
    # The list is read before the index is worked out: the function draws a
    # second line and asks for the last one.
    pytest.param("""
draw() =>
    two = line.new(0, 3.0, 1, 3.0)
    -1
""" + new("line", "one") + """
first_y = line.get_y1(line.all.get(draw()))
""", {"first_y": 1}, id="at-a-place-that-a-drawing-function-gives"),
    # TradingView refuses a method that never uses its first parameter (PF-E5087 in
    # docs/PUBLIC_CONTRACT.md), so this one reads it.
    pytest.param("method drawn(float this) => na(this) ? 0 : line.all.size()\n"
                 + new("line", "one") + """
var counts = array.from(close.drawn())
found = counts.get(0)
""", {"found": 1}, id="read-by-a-method-in-a-var-array"),
])
def test_the_list_is_a_copy_of_the_live_handles(script, expected):
    check(script, expected)


@pytest.mark.parametrize("kind", KINDS)
def test_a_name_holds_the_list_as_it_was_at_its_line(kind):
    # One drawing a bar for six bars, and the oldest is deleted on the fifth.
    # Recorded on TradingView with lines (2026-12-23, 15-minute chart), six of
    # six rows: a var that takes the list above the first line stays at 0 for
    # good, a name that takes it before the bar's own line is one short, and
    # the living list goes 1, 2, 3, 4, 4, 5. A var below the first drawing
    # holds that one alone. Also recorded, 20 of 20 bars: clear() of a name
    # empties the name, and the living list holds as many as before.
    names = ("above", "below", "early", "living", "emptied", "after")
    script = HEADER + f"""
var array<{kind}> held_above = {kind}.all
var {kind} oldest = na
var int n = 0
n += 1
before = {kind}.all
""" + new(kind, "drawn") + f"""
var held_below = {kind}.all
if n == 1
    oldest := drawn
if n == 5
    {kind}.delete(oldest)
mine = {kind}.all
above = held_above.size()
below = held_below.size()
early = before.size()
living = mine.size()
mine.clear()
emptied = mine.size()
after = {kind}.all.size()
"""
    assert bar_by_bar(script, names, 6) == [
        (0, 1, 0, 1, 0, 1), (0, 1, 1, 2, 0, 2), (0, 1, 2, 3, 0, 3),
        (0, 1, 3, 4, 0, 4), (0, 1, 4, 4, 0, 4), (0, 1, 4, 5, 0, 5)]


@pytest.mark.parametrize("kind", KINDS)
def test_a_write_to_the_living_list_reaches_no_drawing(kind):
    # Recorded on TradingView with lines (2026-12-23): each of the three
    # changes a list that nobody holds, so both drawings stand after each.
    check(new(kind, "one", "two") + f"""
{kind}.all.pop()
after_pop = {kind}.all.size()
{kind}.all.push(one)
after_push = {kind}.all.size()
array.clear({kind}.all)
after_clear = {kind}.all.size()
missing = na(two) ? 1 : 0
""", {"after_pop": 2, "after_push": 2, "after_clear": 2, "missing": 0})


@pytest.mark.parametrize("kind", KINDS)
def test_a_list_goes_wherever_an_array_goes(kind):
    # The copy is taken while three drawings stand and keeps three places, the
    # first of them missing once that drawing is deleted. The field, the
    # method, the slice and both blocks see the two that are left, two at place
    # 0 and three at 1. The loop then deletes these two.
    check(f"""
type Shelf
    array<{kind}> items
method count(array<{kind}> xs) => xs.size()
grab() =>
    snap = {kind}.all
""" + new(kind, "one", "two", "three") + f"""
copied = {kind}.all.copy()
{kind}.delete(one)
shelf = Shelf.new(grab())
picked = if bar_index == 0
    snap = {kind}.all
else
    other = array.new<{kind}>()
in_copy = copied.size()
missing = na(copied.first()) ? 1 : 0
by_method = {kind}.all.count()
in_field = shelf.items.size()
place = shelf.items.indexof(three)
in_slice = {kind}.all.slice(0, 1).size()
in_block = picked.size()
for item in {kind}.all
    {kind}.delete(item)
left_over = {kind}.all.size()
""", {"in_copy": 3, "missing": 1, "by_method": 2, "in_field": 2, "place": 1,
      "in_slice": 1, "in_block": 2, "left_over": 0})


def _polylines(count=""):
    return f"""//@version=6
strategy("polylines", overlay = true{count})
var array<polyline> kept = array.new<polyline>()
var polyline first = na
drawn = polyline.new(array.from(chart.point.from_index(bar_index, close), chart.point.from_index(bar_index + 1, close)))
kept.push(drawn)
if bar_index == 0
    first := drawn
int gone = 0
for one in kept
    if na(one)
        gone += 1
alive = polyline.all.size()
first_gone = na(first) ? 1 : 0
"""


def test_polylines_are_removed_in_the_steps_of_lines():
    # Recorded on TradingView (2026-12-23), 30 of 30 rows: with a count of 5,
    # ten polylines may stand. The 11th leaves 5 and takes 6 away, so do the
    # 17th, the 23rd and the 29th. The first one is held by a var and stays,
    # although the var array holds it and all the others as well.
    expected = [(n, 0, 0) if n < 11 else
                (5 + (n - 11) % 6, 6 * ((n - 11) // 6 + 1), 0) for n in range(1, 31)]
    assert [expected[n - 1] for n in (10, 11, 16, 17, 23, 29, 30)] == [
        (10, 0, 0), (5, 6, 0), (10, 6, 0), (5, 12, 0), (5, 18, 0), (5, 24, 0), (6, 24, 0)]
    assert bar_by_bar(_polylines(", max_polylines_count = 5"),
                      ("alive", "gone", "first_gone"), 30) == expected


def test_fifty_polylines_stand_where_no_count_is_declared():
    # Recorded on TradingView (2026-12-23), 15 of 15 rows: 50 at the 50th bar,
    # 55 at the 55th, 50 at the 56th and again at the 62nd.
    alive = [row[0] for row in bar_by_bar(_polylines(), ("alive",), 62)]
    assert alive == [*range(1, 56), *range(50, 56), 50]


TWO_NEW_LINES = ("drawn = linefill.new(line.new(bar_index, 1.0, bar_index + 1, 1.0), "
                 "line.new(bar_index, 2.0, bar_index + 1, 2.0), color.red)\n")


def _linefills(drawing, count="", oldest=0):
    """``drawing`` makes one linefill a bar. The search starts at ``oldest`` and
    ends at the place of the first one that still stands."""
    return f"""//@version=6
strategy("linefills", overlay = true{count})
var array<linefill> made = array.new<linefill>()
var int oldest = {oldest}
{drawing}made.push(drawn)
while oldest < made.size() and linefill.all.indexof(made.get(oldest)) < 0
    oldest += 1
alive = linefill.all.size()
lines_alive = line.all.size()
"""


def test_linefills_are_removed_by_the_count_of_lines():
    # Recorded on TradingView (2026-12-23), 40 of 40 rows: forty pairs of ten
    # lines, so no line is near its limit. With a count of 20 lines, 25
    # linefills may stand. The 26th leaves 20 and takes the six oldest away, so
    # do the 32nd and the 38th. An array holds none of them.
    pairs = """var array<line> kept = array.new<line>()
if bar_index == 0
    for i = 0 to 9
        kept.push(line.new(0, i, 1, i))
var int one = 0
var int two = 0
two += 1
if two > 9
    one += 1
    two := one + 1
drawn = linefill.new(kept.get(one), kept.get(two), color.red)
"""
    expected = [(n, 0, 10) if n < 26 else
                (20 + (n - 26) % 6, 6 * ((n - 26) // 6 + 1), 10) for n in range(1, 41)]
    assert [expected[n - 1] for n in (25, 26, 31, 32, 38, 40)] == [
        (25, 0, 10), (20, 6, 10), (25, 6, 10), (20, 12, 10), (20, 18, 10), (22, 18, 10)]
    assert bar_by_bar(_linefills(pairs, ", max_lines_count = 20"),
                      ("alive", "oldest", "lines_alive"), 40) == expected


def test_a_line_that_goes_by_the_limit_leaves_its_linefill():
    # Recorded on TradingView (2026-12-23), 70 of 70 rows: each linefill has two
    # lines of its own and no count is declared. The 56th line comes with the
    # 28th linefill and takes six lines away, but no linefill. The 56th
    # linefill leaves 50.
    expected = [(n if n < 56 else 50 + (n - 56) % 6,
                 0 if n < 56 else 6 * ((n - 56) // 6 + 1),
                 2 * n if n < 28 else 50 + (2 * n - 56) % 6) for n in range(1, 71)]
    assert [expected[n - 1] for n in (27, 28, 30, 55, 56, 61, 62, 70)] == [
        (27, 0, 54), (28, 0, 50), (30, 0, 54), (55, 0, 50),
        (50, 6, 52), (55, 6, 50), (50, 12, 52), (52, 18, 50)]
    assert bar_by_bar(_linefills(TWO_NEW_LINES),
                      ("alive", "oldest", "lines_alive"), 70) == expected


def test_a_var_keeps_its_linefill_and_not_the_lines():
    # Recorded on TradingView (2026-12-23), 30 of 30 rows, with a count of 20.
    # The 26th line comes with the 13th linefill and takes both lines of the
    # first one away, so its line has no price. The 26th linefill leaves 20: the
    # first one, which a var holds, and the youngest 19, from place 7 on.
    script = _linefills(TWO_NEW_LINES, ", max_lines_count = 20", oldest=1) + """
var linefill held = drawn
in_list = linefill.all.indexof(held) >= 0 ? 1 : 0
has_price = na(line.get_y1(linefill.get_line1(held))) ? 0 : 1
"""
    expected = [(n if n < 26 else n - 6, 1, 1 if n < 26 else 7, 1 if n < 13 else 0)
                for n in range(1, 31)]
    assert [expected[n - 1] for n in (12, 13, 25, 26, 30)] == [
        (12, 1, 1, 1), (13, 1, 1, 0), (25, 1, 1, 0), (20, 1, 7, 0), (24, 1, 7, 0)]
    assert bar_by_bar(script, ("alive", "in_list", "oldest", "has_price"), 30) == expected


def test_two_lines_have_one_linefill():
    # Recorded on TradingView (2026-12-23), six of six rows: a second call for
    # the lines at 1 and 2 gives the linefill that stands, whichever line is
    # named first, and its first line stays the one of the first call. Deleted
    # through one name it is missing (2) in all four places; the one between
    # the lines at 2 and 3 is left.
    script = HEADER + """
var line one = line.new(0, 1.0, 1, 1.0)
var line two = line.new(0, 2.0, 1, 2.0)
var line three = line.new(0, 3.0, 1, 3.0)
var array<linefill> made = array.new<linefill>()
if bar_index == 2
    made.push(linefill.new(two, one, color.red))
else if bar_index == 3
    made.push(linefill.new(two, three, color.red))
else if bar_index == 5
    made.get(0).delete()
else
    made.push(linefill.new(one, two, color.red))
alive = linefill.all.size()
there = 0
for fill in made
    there := there * 10 + (na(fill) ? 2 : 1)
oldest = linefill.all.first()
ends = line.get_y1(oldest.get_line1()) * 10 + line.get_y1(oldest.get_line2())
"""
    assert bar_by_bar(script, ("alive", "there", "ends"), 6) == [
        (1, 1, 12), (1, 11, 12), (1, 111, 12), (2, 1111, 12), (2, 11111, 12), (1, 22212, 23)]


def test_two_lines_get_a_new_linefill_after_a_delete():
    # Recorded on TradingView (2026-12-23), every step: seventy calls for the
    # lines at 1 and 2, one a bar, give one linefill. Deleted through the
    # newest name it is missing under all seventy, and deleting the first name
    # does nothing more. The next call for these lines makes a new one. The
    # line at 1 takes that one along when it is deleted, and the one between the
    # lines at 2 and 3 is left. standing spells the names, counted from 1.
    script = HEADER + """
var line one = line.new(0, 1.0, 1, 1.0)
var line two = line.new(0, 2.0, 1, 2.0)
var line three = line.new(0, 3.0, 1, 3.0)
var array<linefill> made = array.new<linefill>()
if bar_index < 70
    made.push(linefill.new(one, two, color.red))
if bar_index == 70
    linefill.delete(made.get(69))
if bar_index == 71
    linefill.delete(made.get(0))
if bar_index == 72
    made.push(linefill.new(two, three, color.red))
    made.push(linefill.new(one, two, color.red))
if bar_index == 73
    line.delete(one)
alive = linefill.all.size()
missing = 0
for fill in made
    missing += na(fill) ? 1 : 0
standing = 0
for fill in linefill.all
    standing := standing * 100 + made.indexof(fill) + 1
"""
    assert bar_by_bar(script, ("alive", "missing", "standing"), 75) == [
        *[(1, 0, 1)] * 70,
        (0, 70, 0), (0, 70, 0), (2, 70, 7172), (1, 71, 71), (1, 71, 71)]


def test_only_a_search_among_drawings_compares_handle_numbers():
    # A handle has no ==, and floats are compared by their distance.
    def search(element, needle):
        cpp = cpp_code_only(transpile(
            HEADER + new("line", "one")
            + f"items = array.new_{element}()\nplace = items.indexof({needle})\n"))
        return next(line for line in cpp.splitlines() if line.strip().startswith("place = "))

    lines, numbers = search("line", "one"), search("float", "1.0")
    assert "_pf_item.id==_pf_needle.id" in lines and "_pf_item==_pf_needle" not in lines
    assert "std::fabs(_pf_item-_pf_needle)<=1e-10" in numbers and ".id==" not in numbers
