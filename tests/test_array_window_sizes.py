"""An array and a window that ``array.slice`` makes of it, when one of the two changes its size.

Recorded on TradingView: a window is a first place and a length in its array. What it adds comes into
the array there, what it takes goes from there, and a window that others are cut from grows and
shrinks with them. A change of the array leaves the window at its places, and it shows whatever
stands there then, on every later bar too. When the array becomes too short for the window, the
window shows the places that are left, and the others again as soon as the array has grown. Only an
index of a lost place stops the script.
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


HEADER = '''//@version=6
strategy("windows")
show(array<int> numbers) =>
    string digits = ""
    for number in numbers
        digits += str.tostring(number)
    digits == "" ? "-" : digits
var seen = array.new<string>()
'''
# Bars of 15 minutes. Bar i closes at 100 + i.
DRIVER = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bars[8];
    for (int i = 0; i < 8; ++i)
        bars[i] = {100.0 + i, 101.0 + i, 99.0 + i, 100.0 + i, 1.0, i * 900000LL};
    strategy.run(bars, @BARS@, "15", "@CHART@");
    std::cout << strategy.last_error() << '\n';
    for (const auto& text : strategy.seen) std::cout << text << '\n';
}
'''


def _seen(body: str, bars: int = 1, chart: str = "15") -> list[str]:
    """What the script put into ``seen``."""
    error, *seen = run_emitted_tu(
        transpile(HEADER + body), DRIVER.replace("@BARS@", str(bars)).replace("@CHART@", chart),
        opt="-O0", label="windows").splitlines()
    assert not error
    return seen


# Recorded on TradingView.
def test_what_a_window_adds_comes_into_its_array():
    assert _seen('''parent = array.from(1, 2, 3)
child = array.slice(parent, 0, 2)
array.push(child, 4)
array.set(child, 0, 9)
seen.push(str.tostring(array.get(parent, 0)) + " " + str.tostring(array.size(parent)))
''') == ["9 4"]


# Recorded on TradingView.
def test_the_second_name_of_a_window_sees_what_the_first_adds():
    assert _seen('''a = array.from(5, 6)
w = array.slice(a, 0, 1)
other = w
array.push(w, 7)
seen.push(str.tostring(array.size(other)))
''') == ["2"]


BOTH = 'show(a) + " " + show(w)'
GIVEN = BOTH + ' + " " + str.tostring(x)'
# What happens to ``a`` = 1 2 3 4 5 and its window ``w`` = 2 3, and what they show then.
# Recorded on TradingView.
CHANGES = {
    "w.push": ("w.push(9)", BOTH, "123945 239"),
    "w.insert": ("w.insert(1, 9)", BOTH, "129345 293"),
    "w.unshift": ("w.unshift(9)", BOTH, "192345 923"),
    "w.pop": ("x = w.pop()", GIVEN, "1245 2 3"),
    "w.shift": ("x = w.shift()", GIVEN, "1345 3 2"),
    "w.remove": ("x = w.remove(0)", GIVEN, "1345 3 2"),
    "w.clear": ("w.clear()", BOTH, "145 -"),
    "w.fill": ("w.fill(7)", BOTH, "17745 77"),
    "w.reverse": ("w.reverse()", BOTH, "13245 32"),
    "w.sort": ("w.sort(order.descending)", BOTH, "13245 32"),
    "w.concat": ("w.concat(array.from(8, 9))", BOTH, "1238945 2389"),
    "a.push": ("a.push(9)", BOTH, "123459 23"),
    "a.unshift": ("a.unshift(9)", BOTH, "912345 12"),
    "a.insert": ("a.insert(2, 9)", BOTH, "129345 29"),
    "a.remove in front of the window": ("a.remove(0)", BOTH, "2345 34"),
    "a.shift": ("a.shift()", BOTH, "2345 34"),
    "a.remove inside the window": ("a.remove(2)", BOTH, "1245 24"),
    "a.sort": ("a.sort(order.descending)", BOTH, "54321 43"),
    "a.reverse": ("a.reverse()", BOTH, "54321 43"),
    "a.concat": ("a.concat(array.from(8, 9))", BOTH, "1234589 23"),
    # The outer window grows with the inner one.
    "a window in the window": (
        "inner = w.slice(1, 2)\n    inner.push(9)", BOTH + ' + " " + show(inner)', "123945 239 39"),
    "two windows": (
        "left = a.slice(0, 2)\n    right = a.slice(2, 4)\n    left.push(9)",
        'show(a) + " " + show(left) + " " + show(right)', "129345 129 93"),
    "a copy of the window": (
        "copied = w.copy()\n    copied.set(0, 9)", BOTH + ' + " " + show(copied)', "12345 23 93"),
    "calculations behind a push": (
        "w.push(9)", 'w.join("+") + " " + str.tostring(w.sum()) + " " + str.tostring(w.size())'
        ' + " " + str.tostring(w.last())', "2+3+9 14 3 9"),
}


@pytest.fixture(scope="module")
def shown():
    """What each row of ``CHANGES`` shows, all from one program."""
    body = "".join(
        f"row_{at}() =>\n    a = array.from(1, 2, 3, 4, 5)\n    w = a.slice(1, 3)\n"
        f"    {lines}\n    {value}\nseen.push(row_{at}())\n"
        for at, (lines, value, _) in enumerate(CHANGES.values()))
    return dict(zip(CHANGES, _seen(body), strict=True))


@pytest.mark.parametrize("change", CHANGES)
def test_a_change_of_a_size_by_the_window_or_by_its_array(change, shown):
    assert shown[change] == CHANGES[change][2]


def test_a_window_that_var_holds_stays_on_its_array():
    # Recorded on TradingView for the two numbers that each bar writes, one through the array and
    # one through the window. What the window adds on each bar follows from the rows above.
    assert _seen('''var a = array.from(1, 2, 3, 4, 5)
var w = a.slice(1, 3)
a.set(1, bar_index + 6)
w.set(1, 9)
w.push(bar_index)
seen.push(show(a) + " " + show(w))
''', bars=3) == ["169045 690", "1790145 7901", "18901245 89012"]


THREE = BOTH + ' + " " + str.tostring(w.size())'
STOP = "pine_array_error In 'array.get()' function. Index {} is out of bounds, array size is {}."
# ``w`` is the window 2 3 4 of an array ``a`` that has only 1 2 left. Recorded on TradingView.
CUT_SHORT = {
    "its size": ("w.size()", "1"),
    "a place that is left": ("w.get(0)", "2"),
    "a loop": ("show(w)", "2"),
    "a number for a place that is left": ("w.set(0, 9)\n    show(a)", "19"),
    "an array that grows by one": (f"a.push(7)\n    {THREE}", "127 27 2"),
    "an array that grows by two": (f"a.push(7)\n    a.push(8)\n    {THREE}", "1278 278 3"),
    # A lost place is named as the array counts it.
    "a place that is lost": ("w.get(2)", STOP.format(3, 2)),
    "the last place": ("w.last()", STOP.format(3, 2)),
    # A place behind the window's own length is named as the window counts it.
    "a place behind a window": ("a.slice(0, 1).get(1)", STOP.format(1, 1)),
    "a sum": ("w.sum()", "2"),
    "a number that it adds": (f"w.push(9)\n    {BOTH}", "129 29"),
    "an array without elements": ("a.clear()\n    w.size()", "0"),
}


def test_a_window_of_an_array_that_has_become_too_short():
    rows = range(len(CUT_SHORT))
    body = "".join(
        f"row_{at}() =>\n    a = array.from(1, 2, 3, 4, 5)\n    w = a.slice(1, 4)\n"
        f"    a.pop()\n    a.pop()\n    a.pop()\n    {lines}\n"
        for at, (lines, _) in enumerate(CUT_SHORT.values()))
    body += "armed = input.bool(false)\nif armed\n" + "".join(f"    row_{at}()\n" for at in rows)
    driver = r'''
#include <iostream>
template <typename Use>
void show(Use use) {
    try { std::cout << use() << '\n'; }
    catch (const std::exception& error) {
        std::cout << ::pineforge::run_failure_code_name(::pineforge::classify_run_failure(error).code)
                  << ' ' << error.what() << '\n';
    }
}
int main() {
    GeneratedStrategy strategy;
    Bar bar{100.0, 101.0, 99.0, 100.0, 1.0, 0};
    strategy.run(&bar, 1);
    std::cout << strategy.last_error();
    @ROWS@
}
'''.replace("@ROWS@", " ".join(f"show([&] {{ return strategy.row_{at}(); }});" for at in rows))
    shown = run_emitted_tu(transpile(HEADER + body), driver, opt="-O0", label="cut short")
    assert dict(zip(CUT_SHORT, shown.splitlines(), strict=True)) == {
        name: value for name, (_, value) in CUT_SHORT.items()}


def test_a_window_of_a_list_that_was_emptied():
    # Each bar makes enough objects for the next one to look for those still in use, and there
    # it meets the window of a list that has none left.
    assert _seen('''type Zone
    float top
var zones = array.new<Zone>()
for i = 1 to 5000
    zones.push(Zone.new(i))
recent = zones.slice(0, zones.size())
zones.clear()
seen.push(str.tostring(zones.size()))
''', bars=3) == ["0", "0", "0"]


def test_a_window_on_the_list_of_a_request_keeps_the_list_of_its_bar():
    # An hour has four closes of 15 minutes. The second hour has a list of its own.
    assert _seen('''part = request.security_lower_tf(syminfo.tickerid, "15", close).slice(0, 2)
var first = array.new<float>()
if bar_index == 0
    first := part
seen.push(str.tostring(first.get(0)) + " " + str.tostring(first.get(1)))
''', bars=8, chart="60") == ["100 101", "100 101"]


RECALCULATED = '''//@version=6
strategy("windows", calc_on_every_history_tick = true)
varip string seen = ""
{lines}
seen += str.tostring({value}) + " "
'''
# By two rules that are recorded for arrays without a window: every further calculation of a bar
# takes a ``var`` back to the bar's opening, and nothing takes a ``varip`` back.
GOING_BACK = {
    "a var array and what its window added": (
        "var array<int> a = array.from(1, 2)\npart = a.slice(0, 1)\npart.push(9)", "a.size()",
        "3 3 3 3 4 4 4 4 5 5 5 5 "),
    "a varip array and what its window added": (
        "varip array<int> kept = array.new<int>(1, 0)\npart = kept.slice(0, 1)\npart.push(1)",
        "kept.size()", "2 3 4 5 6 7 8 9 10 11 12 13 "),
    "a varip array that has a window and grows": (
        "varip array<int> kept = array.new<int>()\nkept.push(1)\npart = kept.slice(0, 1)",
        "kept.size()", "1 2 3 4 5 6 7 8 9 10 11 12 "),
    "a varip array that has a window and counts": (
        "varip array<int> kept = array.new<int>(1, 0)\nkept.set(0, kept.get(0) + 1)\n"
        "part = kept.slice(0, 1)", "part.get(0)", "1 2 3 4 5 6 7 8 9 10 11 12 "),
    # The array has one element more than its window from the start.
    "a varip window of a varip array, which grows": (
        "varip array<int> kept = array.from(0, 0)\nvarip array<int> part = kept.slice(0, 1)\n"
        "part.push(1)", "kept.size() * 100 + part.size()",
        "302 403 504 605 706 807 908 1009 1110 1211 1312 1413 "),
    "a varip window of a varip array, which counts": (
        "varip array<int> kept = array.from(0, 0)\nvarip array<int> part = kept.slice(0, 1)\n"
        "part.set(0, part.get(0) + 1)", "kept.get(0)", "1 2 3 4 5 6 7 8 9 10 11 12 "),
    # Recorded on TradingView with more arrays of this kind in one script: each keeps its own.
    "two varip arrays and what their windows added": (
        "varip array<int> kept = array.from(1, 1)\nvarip array<int> other = array.from(2, 2, 2)\n"
        "part = kept.slice(0, 1)\npart.push(1)\nrest = other.slice(0, 1)\nrest.push(2)",
        "kept.size() * 100 + other.size()",
        "304 405 506 607 708 809 910 1011 1112 1213 1314 1415 "),
}
# A heap where whoever asks for some room gets the place of that size that was given back last.
# On it an array always comes to lie where another one has just been.
LAST_PLACE_FIRST = r'''
#include <cstdlib>
#include <new>
struct GivenBack { GivenBack* before; };
static GivenBack* given_back[64];
// The number of its size stands in front of each place, 0 for a large one.
void* operator new(std::size_t size) {
    const std::size_t kind = size < 1000 ? size / 16 + 1 : 0;
    if (GivenBack* last = given_back[kind]) {
        given_back[kind] = last->before;
        return last;
    }
    auto* front = static_cast<std::size_t*>(std::malloc(16 + (kind ? kind * 16 : size)));
    if (!front) throw std::bad_alloc();
    *front = kind;
    return front + 2;
}
void operator delete(void* place) noexcept {
    if (!place) return;
    auto* front = static_cast<std::size_t*>(place) - 2;
    const std::size_t kind = *front;
    if (!kind) {
        std::free(front);
        return;
    }
    auto* last = static_cast<GivenBack*>(place);
    last->before = given_back[kind];
    given_back[kind] = last;
}
void operator delete(void* place, std::size_t) noexcept { operator delete(place); }
'''


@pytest.mark.parametrize("lines, value, expected", GOING_BACK.values(), ids=list(GOING_BACK))
def test_a_bar_that_is_calculated_again(lines, value, expected):
    # Three bars, each calculated at its open, both extremes and its close.
    driver = r'''
#include <iostream>
int main() {
    Bar bars[3];
    for (int i = 0; i < 3; ++i)
        bars[i] = {100.0 + i, 102.0 + i, 99.0 + i, 101.0 + i, 1.0, (i + 1) * 3600000LL};
    GeneratedStrategy strategy;
    strategy.run(bars, 3);
    std::cout << strategy.last_error() << '|' << strategy.seen;
}
'''
    cpp = transpile(RECALCULATED.format(lines=lines, value=value))
    assert run_emitted_tu(
        cpp, LAST_PLACE_FIRST + driver, opt="-O0", label="calculated again") == f"|{expected}"


@pytest.mark.parametrize("body", [
    pytest.param("a = array.from(1)\nb = a.concat(array.from(2))\nb.push(3)\n", id="a joined array"),
    pytest.param("a = array.from(1)\nb = a\nb.push(2)\nc = a.size()\n", id="two names of an array"),
    pytest.param("varip array<int> a = array.from(1)\nb = a\nb.push(2)\nc = a.size()\n",
                 id="two names of a varip array"),
])
def test_a_script_that_makes_no_window_keeps_its_storage(body):
    cpp = transpile(HEADER + body)
    assert "class _PFSliceArray" in cpp
    assert "void structural_write()" in cpp and "_pf_slice_length" not in cpp
    assert "@pf-" not in cpp and "@KEPT" not in cpp and ".varips" not in cpp
