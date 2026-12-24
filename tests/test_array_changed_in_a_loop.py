"""A pass of a loop can change the array that the loop goes over (issue #827).

``for v in a`` was a C++ range loop, which fixes its first and its last place
before the first pass. After a push that gave the elements other memory it read
memory that was given back, and after a shift it read behind the new end. It
asks for the size before each pass now and takes the element at the pass's own
index, as ``for [i, v] in a`` does (docs/reference/conventions.md, "Array
loops").
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


HEADER = '//@version=6\nstrategy("An array that changes in a loop")\n'

GROW = '''grow(array<int> list, int x) =>
    list.push(x)
    list.size()
'''
# ``n`` counts the passes that are done. No loop goes on after 20 of them. The
# five elements fill the memory they get, so the first push moves them.
WALK = '''@NAME@(int kind) =>
    a = array.from(10, 20, 30, 40, 50)
    string seen = ""
    int n = 0
    for @BINDER@ in a
        seen += str.tostring(v) + " "
        if kind == 1
            a.push(100 + n)
        if kind == 2
            a.shift()
        if kind == 3
            a.pop()
        if kind == 4 and n == 2
            a.remove(0)
        if kind == 5 and n == 1
            a.remove(3)
        if kind == 6
            a.insert(0, 100 + n)
        if kind == 7 and n == 1
            a.clear()
        if kind == 8 and n == 1
            a.set(3, 77)
        if kind == 9
            grow(a, 100 + n)
        n += 1
        if n >= 20
            break
    seen + "| " + str.tostring(n) + " passes, size " + str.tostring(a.size())
'''
PUSHED = "10 20 30 40 50 " + "".join(f"{100 + n} " for n in range(15)) + "| 20 passes, size 25"
# In the order of ``kind``. Each value follows from the rule above: pass n reads
# the element at index n of the array as it stands when the pass begins.
SEEN = {
    "push in each pass": PUSHED,
    "shift in each pass": "10 30 50 | 3 passes, size 2",
    "pop in each pass": "10 20 30 | 3 passes, size 2",
    "an earlier element is removed": "10 20 30 50 | 4 passes, size 4",
    "a later element is removed": "10 20 30 50 | 4 passes, size 4",
    "insert at the front in each pass": "10 " * 20 + "| 20 passes, size 25",
    "clear": "10 20 | 2 passes, size 0",
    "a later element is set": "10 20 30 77 50 | 5 passes, size 5",
    "a function pushes in each pass": PUSHED,
}
FORMS = {"for v in a": "v", "for [i, v] in a": "[i, v]"}

# How the C++ holds an array depends on what else the script does with arrays.
STORAGE = {
    "plain arrays": "",
    "a slice in the script": "whole = array.from(1, 2, 3)\npart = whole.slice(0, 2)\n",
    "an array that can be na": "earlier = array.from(close)\nkept = earlier[1]\n",
}

DRIVER = r'''
#include <iostream>
int main() {
    Bar bar{100.0, 101.0, 99.0, 100.0, 1.0, 1700000000000LL};
    GeneratedStrategy strategy;
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 2;
    }
    for (const auto& readout : strategy.readouts) std::cout << readout << '\n';
}
'''


def _readouts(body: str) -> list[str]:
    source = HEADER + "readouts = array.new<string>()\n" + body + "plot(readouts.size())\n"
    return run_emitted_tu(
        transpile(source), DRIVER, opt="-O0", label="array changed in a loop").splitlines()


@pytest.fixture(scope="module", params=STORAGE)
def walked(request):
    walks = [WALK.replace("@NAME@", f"walk{at}").replace("@BINDER@", binder)
             for at, binder in enumerate(FORMS.values())]
    calls = [f"    readouts.push(walk{at}(kind))\n" for at in range(len(walks))]
    lines = _readouts("".join([
        STORAGE[request.param], GROW, *walks, f"for kind = 1 to {len(SEEN)}\n", *calls]))
    return dict(zip([(change, form) for change in SEEN for form in FORMS], lines, strict=True))


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("change", SEEN)
def test_each_pass_reads_the_array_as_it_stands(change, form, walked):
    assert walked[change, form] == SEEN[change]


OTHER_HOLDERS = '''type Shelf
    array<int> items
of_an_object() =>
    shelf = Shelf.new(array.from(1, 2, 3))
    string seen = ""
    for v in shelf.items
        seen += str.tostring(v) + " "
        if v < 5
            shelf.items.push(v + 3)
    seen
of_a_parameter(array<int> list) =>
    string seen = ""
    for v in list
        seen += str.tostring(v) + " "
        if v < 5
            list.push(v + 3)
    seen
of_objects() =>
    shelves = array.from(Shelf.new(array.from(1)), Shelf.new(array.from(2)))
    string seen = ""
    for shelf in shelves
        lowest = shelf.items.first()
        seen += str.tostring(lowest) + " "
        if lowest < 5
            shelves.push(Shelf.new(array.from(lowest + 2)))
    seen
given = array.from(1, 2, 3)
readouts.push(of_an_object())
readouts.push(of_a_parameter(given))
readouts.push(of_objects())
'''


def test_the_loop_follows_an_array_whoever_holds_it():
    # Each number below 5 pushes one: 1 to 4 push 4 to 7, and as objects 3 to 6.
    assert _readouts(OTHER_HOLDERS) == [
        "1 2 3 4 5 6 7 ", "1 2 3 4 5 6 7 ", "1 2 3 4 5 6 "]


def test_a_bool_element_keeps_the_value_it_had_when_its_pass_began():
    # TradingView's tape cgs2_array_loop_bool_copy: a loop that turns each flag
    # over still counts the flags as they were, and the array has the new ones.
    assert _readouts('''flags = array.from(true, false, true)
int at = 0
string before = ""
for flag in flags
    flags.set(at, not flag)
    before += flag ? "1" : "0"
    at += 1
string after = ""
for flag in flags
    after += flag ? "1" : "0"
readouts.push(before + " " + after)
''') == ["101 010"]
