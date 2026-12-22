"""The lists of live drawings take the places an ordinary array takes.

Scripts recorded on TradingView search ``line.all`` and its siblings, walk
them with a counter, hand them to functions of their own and search their own
arrays of drawings. They print places and counts, and so do these rows. Every
program runs on one made-up bar.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.helpers import cpp_code_only
from tests._compile import run_emitted_tu


HEADER = '//@version=6\nstrategy("drawing lists", overlay = true)\n'
KINDS = ("line", "box", "label", "linefill")


def new(kind, *names):
    """Declare one drawing per name, all of them with the same points."""
    text = {
        "line": "{0} = line.new(0, 1.0, 1, 2.0)\n",
        "box": "{0} = box.new(0, 2.0, 1, 1.0)\n",
        "label": '{0} = label.new(0, 1.0, "same")\n',
        "linefill": ("{0}_low = line.new(0, 1.0, 1, 1.0)\n"
                     "{0}_high = line.new(0, 2.0, 1, 2.0)\n"
                     "{0} = linefill.new({0}_low, {0}_high, color.red)\n"),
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
          + new(kind, "two") + f"after = count({kind}.all)\n",
          {"before": 1, "after": 2})


@pytest.mark.parametrize("kind", KINDS)
def test_a_search_in_an_array_of_the_script_compares_the_drawing(kind):
    # The array holds one, two, one: one stands first at 0 and last at 2, two
    # stands in it, and three does not, although its points are the same.
    check(new(kind, "one", "two", "three") + f"""
var array<{kind}> kept = array.new_{kind}()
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
])
def test_the_list_is_a_copy_of_the_live_handles(script, expected):
    check(script, expected)


def test_only_a_search_among_drawings_compares_handle_numbers():
    # A handle has no ==, a number does.
    def search(element, needle):
        cpp = cpp_code_only(transpile(
            HEADER + new("line", "one")
            + f"items = array.new_{element}()\nplace = items.indexof({needle})\n"))
        return next(line for line in cpp.splitlines() if line.strip().startswith("place = "))

    lines, numbers = search("line", "one"), search("float", "1.0")
    assert "_pf_item.id==_pf_needle.id" in lines and "_pf_item==_pf_needle" not in lines
    assert "_pf_item==_pf_needle" in numbers and ".id==" not in numbers
