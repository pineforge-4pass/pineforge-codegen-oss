"""Pine ``int`` is 64-bit: epoch-millisecond arrays and int-literal products.

The script stores each level's creation time in ``array.new_int()`` and
expires the level when ``time - existingTime > 90 * 24 * 60 * 60 * 1000``.
Both the timestamp and the 90-day interval in milliseconds exceed the
range of a 32-bit ``int``. Narrowing either can expire a level too soon.
"""
from textwrap import indent

import pytest

from pineforge_codegen import transpile, transpile_full
from tests._compile import run_emitted_tu
from tests.test_lower_timeframe_array_history import DRIVER as FINER_BARS


def _gen(body: str) -> str:
    return transpile(f'//@version=6\nstrategy("T")\n{body}\n')


LEVEL_MACHINE = '''
var float[] levelPrices = array.new_float()
var int[]   levelTimes  = array.new_int()
if close > open
    threeMonths = 90 * 24 * 60 * 60 * 1000
    if array.size(levelPrices) > 0
        for i = array.size(levelPrices) - 1 to 0
            existingTime = array.get(levelTimes, i)
            if (time - existingTime) > threeMonths
                array.remove(levelPrices, i)
                array.remove(levelTimes, i)
    array.push(levelPrices, open)
    array.push(levelTimes, time)
if array.size(levelPrices) > 3
    strategy.entry("L", strategy.long)
'''


def test_int_array_holding_time_is_int64():
    cpp = _gen(LEVEL_MACHINE)
    assert "std::vector<int64_t> levelTimes;" in cpp
    # Every constructor of the member spells the wide element type too.
    assert "std::vector<int> levelTimes" not in cpp
    assert "levelTimes = std::vector<int>()" not in cpp
    assert "levelTimes = std::vector<int64_t>()" in cpp
    # The element read keeps the epoch: the local is not narrowed.
    assert "int64_t existingTime = " in cpp
    assert " int existingTime = " not in cpp
    # A float array is untouched.
    assert "std::vector<double> levelPrices;" in cpp


def test_int_literal_product_beyond_int32_is_folded_to_a_64_bit_literal():
    cpp = _gen(LEVEL_MACHINE)
    assert "static_cast<int64_t>(7776000000LL)" in cpp
    assert "((((90 * 24) * 60) * 60) * 1000)" not in cpp


def test_in_range_int_literal_arithmetic_is_unchanged():
    cpp = _gen("oneDay = 24 * 60 * 60 * 1000\nif close > oneDay\n    strategy.entry(\"L\", strategy.long)\n")
    assert "((24 * 60) * 60) * 1000" in cpp
    assert "static_cast<int64_t>(" not in cpp.split("oneDay = ")[1].split("\n")[0]


def test_method_form_push_of_time_widens_the_array():
    cpp = _gen('''
var times = array.new<int>()
times.push(time)
if times.size() > 0 and time - times.get(0) > 30 * 24 * 60 * 60 * 1000
    strategy.entry("L", strategy.long)
''')
    assert "std::vector<int64_t> times;" in cpp
    assert "times = std::vector<int64_t>()" in cpp
    assert "static_cast<int64_t>(2592000000LL)" in cpp


@pytest.mark.parametrize("constructor, write", [
    ("array.new_int(1, 4294967297)", ""),
    ("array.new<int>(initial_value = 4294967297, size = 1)", ""),
    ("array.new_int()", "array.push(items, 4294967297)"),
    ("array.new_int()", "items.push(int(4294967297))"),
    ("array.new_int()", "items.push(bar_index + 4294967297)"),
    ("array.new_int(1)", "items.set(0, wide)"),
    ("array.new_int()", "array.insert(items, 0, wide)"),
    ("array.new_int()", "items.unshift(wide)"),
    ("array.new_int(1)", "items.fill(wide)"),
    ("array.from(wide)", ""),
])
def test_integer_writes_and_copies_keep_all_bits(constructor, write):
    result = transpile_full(f'''//@version=6
strategy("Wide elements")
const int wide = 4294967297
var array<int> items = {constructor}
{write}
array<int> copied = array.copy(items)
int saved = copied.get(0)
plot(saved)
''')
    cpp = result["cpp"]
    # expectation corrected: int64_t -> double for array.new_int(1), because an
    # element without a value is na, and whole numbers that can be missing are
    # doubles (docs/reference/known-codegen-quirks.md, 9). A double holds this
    # wide number with all its bits too.
    kept = "double" if constructor == "array.new_int(1)" else "int64_t"
    assert f"std::vector<{kept}> items;" in cpp
    assert f"std::vector<{kept}> copied" in cpp
    assert f"{kept} saved" in cpp
    assert not any("array<int> element is stored as a 32-bit int" in d.message
                   for d in result["diagnostics"])


CHOSEN_TUPLES = {
    "times-first": "if close > open\n    [{times}, 1]\nelse\n    [{counts}, 2]\n",
    "counts-first": "if close <= open\n    [{counts}, 2]\nelse\n    [{times}, 1]\n",
    "switch": "switch\n    close > open => [{times}, 1]\n    => [{counts}, 2]\n",
}


@pytest.mark.parametrize("in_a_function", [False, True])
@pytest.mark.parametrize("chosen", CHOSEN_TUPLES.values(), ids=CHOSEN_TUPLES)
def test_the_arrays_that_a_tuple_is_chosen_from_have_one_type(chosen, in_a_function):
    chosen = chosen.format(times="array.from(time, time + 2)", counts="array.from(1, 2)")
    function = "pick() =>\n" + indent(chosen, "    ") if in_a_function else ""
    value = "pick()\n" if in_a_function else chosen
    cpp = _gen(f'var seen = ""\n{function}[items, place] = {value}[_, again] = {value}'
               'seen += str.tostring(items) + str.tostring(place + again) + " "')
    driver = """
#include <iostream>
int main() {
    Bar bars[] = {Bar{100.0, 103.0, 97.0, 101.0, 1.0, 1700000000000LL},
                  Bar{100.0, 103.0, 97.0, 99.0, 1.0, 1700000900000LL}};
    GeneratedStrategy strategy;
    strategy.run(bars, 2);
    std::cout << strategy.last_error() << strategy.seen;
}
"""
    assert run_emitted_tu(cpp, driver, opt="-O0", label="chosen-tuple") == (
        "[1700000000000, 1700000000002]2 [1, 2]4 ")


TIMES, COUNTS = "array.from(1700000000000, 1700000000002)", "array.from(1, 2)"
ASK = 'request.security(syminfo.tickerid, "15", {})'
ASKED = ASK.format(TIMES)
# ``early`` holds on the first two of four bars. ``last`` is the last of the times there,
# and the last of the small numbers on the other two.
REQUESTED_ARRAYS = {
    "in-a-name-of-its-own": f"x = {ASKED}\nlast = early ? x.last() : 2",
    "in-a-choice": f"r = {ASKED}\nx = early ? r : {COUNTS}\nlast = x.last()",
    "in-a-name-of-small-numbers": (
        f"x = {COUNTS}\nif early\n    x := {ASKED}\nlast = x.last()"),
    "in-a-parameter": (
        f"of(array<int> x) => x.last()\nt = of({ASKED})\nc = of({COUNTS})\nlast = early ? t : c"),
    "in-a-function": (
        f"of() =>\n    r = {ASKED}\n    x = early ? r : {COUNTS}\n    x.last()\nlast = of()"),
    "made-by-a-function": (
        f"made() => {TIMES}\nr = {ASK.format('made()')}\n"
        f"x = early ? r : {COUNTS}\nlast = x.last()"),
    "chosen-in-the-request": (
        f"x = {ASK.format(f'early ? {TIMES} : {COUNTS}')}\nlast = x.last()"),
    "small-numbers-in-the-request": (
        f"x = {ASK.format(COUNTS)}\nif early\n    x := {TIMES}\nlast = x.last()"),
    "both-in-a-tuple": (
        f"[t, c] = {ASK.format(f'[{TIMES}, {COUNTS}]')}\nx = early ? t : c\nlast = x.last()"),
    "a-row-of-a-matrix": (
        f"g = matrix.new<int>(1, 2, 1700000000002)\nr = {ASK.format('g.row(0)')}\n"
        f"x = early ? r : {COUNTS}\nlast = x.last()"),
}


# The same two arrays without a request, in every other place where they can meet.
MEETING_ARRAYS = {
    # Chosen at once.
    "a-choice": f"x = early ? {TIMES} : {COUNTS}\nlast = x.last()",
    "a-choice-turned": f"x = not early ? {COUNTS} : {TIMES}\nlast = x.last()",
    "a-choice-without-a-name": f"last = (early ? {TIMES} : {COUNTS}).last()",
    "a-choice-of-names": f"t = {TIMES}\nc = {COUNTS}\nx = early ? t : c\nlast = x.last()",
    "a-choice-of-three": (
        f"x = early ? {TIMES} : close < 0 ? array.new<int>() : {COUNTS}\nlast = x.last()"),
    "an-if": f"x = if early\n    {TIMES}\nelse\n    {COUNTS}\nlast = x.last()",
    "an-if-of-names": (
        f"t = {TIMES}\nc = {COUNTS}\nx = if early\n    t\nelse\n    c\nlast = x.last()"),
    "a-switch": f"x = switch\n    early => {TIMES}\n    => {COUNTS}\nlast = x.last()",
    "a-choice-with-the-values-of-a-map": (
        'm = map.new<string, int>()\nm.put("a", 1700000000002)\n'
        f"x = early ? m.values() : {COUNTS}\nlast = x.last()"),
    "a-choice-with-a-row": (
        "g = matrix.new<int>(1, 2, 1700000000002)\n"
        f"x = early ? g.row(0) : {COUNTS}\nlast = x.last()"),
    "a-choice-with-places": (
        f"x = early ? {TIMES} : {COUNTS}.sort_indices()\nlast = x.last() + (early ? 0 : 1)"),
    # A name that takes both, or the elements of both.
    "taken-later": f"x = {COUNTS}\nif early\n    x := {TIMES}\nlast = x.last()",
    "taken-later-turned": f"x = {TIMES}\nif not early\n    x := {COUNTS}\nlast = x.last()",
    "kept-and-taken": (
        f"var x = array.new<int>()\nif early\n    x := {TIMES}\nelse\n    x := {COUNTS}\n"
        "last = x.last()"),
    "with-a-type": f"array<int> x = {COUNTS}\nif early\n    x := {TIMES}\nlast = x.last()",
    "an-element-later": f"x = {COUNTS}\nif early\n    x.set(1, 1700000000002)\nlast = x.last()",
    "pushed-later": f"x = {COUNTS}\nif early\n    x.push(1700000000002)\nlast = x.last()",
    "joined": f"x = {COUNTS}\nif early\n    x.concat({TIMES})\nlast = x.last()",
    "joined-turned": f"x = {TIMES}\nif not early\n    x.concat({COUNTS})\nlast = x.last()",
    # One name in two places.
    "two-blocks": (
        f"last = 0\nif early\n    x = {TIMES}\n    last := x.last()\n"
        f"else\n    x = {COUNTS}\n    last := x.last()"),
    "a-block-below-times": (
        f"x = {TIMES}\nlast = x.last()\nif not early\n    x = {COUNTS}\n    last := x.last()"),
    "a-block-below-small-numbers": (
        f"x = {COUNTS}\nlast = x.last()\nif early\n    x = {TIMES}\n    last := x.last()"),
    "a-function-and-the-script": (
        f"x = {COUNTS}\nf() =>\n    x = {TIMES}\n    x.last()\nlast = early ? f() : x.last()"),
    # In and out of a function.
    "a-parameter": f"f(x) => x.last()\nt = {TIMES}\nc = {COUNTS}\nlast = early ? f(t) : f(c)",
    "a-parameter-with-a-type": (
        f"f(array<int> x) => x.last()\nt = {TIMES}\nc = {COUNTS}\nlast = early ? f(t) : f(c)"),
    "a-chosen-argument": (
        f"f(array<int> x) => x.last()\nt = {TIMES}\nc = {COUNTS}\nlast = f(early ? t : c)"),
    "a-new-argument": (
        f"f(array<int> x) => x.last()\nlast = early ? f({TIMES}) : f({COUNTS})"),
    "a-result": (
        f"f() =>\n    if early\n        {TIMES}\n    else\n        {COUNTS}\n"
        "x = f()\nlast = x.last()"),
    "one-argument-or-the-other": (
        f"f(x, y) => early ? x : y\nx = f({TIMES}, {COUNTS})\nlast = x.last()"),
    "two-functions": (
        f"t() => {TIMES}\nc() => {COUNTS}\nx = early ? t() : c()\nlast = x.last()"),
    "kept-by-a-function": (
        f"f(bool first) =>\n    var x = {COUNTS}\n    x := first ? {TIMES} : {COUNTS}\n"
        "    x.last()\nlast = f(early)"),
    # Out of a tuple.
    "a-chosen-tuple-in-a-function": (
        f"f() =>\n    [x, n] = if early\n        [{TIMES}, 1]\n    else\n        [{COUNTS}, 2]\n"
        "    x.last()\nlast = f()"),
    "a-tuple-of-both": (
        f"f() => [{TIMES}, {COUNTS}]\n[t, c] = f()\nx = early ? t : c\nlast = x.last()"),
    "a-name-of-a-tuple-taken-later": (
        f"f() => [{COUNTS}, 1]\n[x, n] = f()\nif early\n    x := {TIMES}\nlast = x.last()"),
    "a-chosen-tuple-taken-later": (
        f"[x, n] = if close > 0\n    [{COUNTS}, 1]\nelse\n    [{COUNTS}, 2]\n"
        f"if early\n    x := {TIMES}\nlast = x.last()"),
    # In a field of an object.
    "a-field": (
        "type Box\n    array<int> x\n"
        f"b = early ? Box.new({TIMES}) : Box.new({COUNTS})\nlast = b.x.last()"),
    "a-field-taken-later": (
        f"type Box\n    array<int> x\nb = Box.new({COUNTS})\nif early\n    b.x := {TIMES}\n"
        "last = b.x.last()"),
    "a-field-and-a-name": (
        f"type Box\n    array<int> x\nb = Box.new({TIMES})\nc = {COUNTS}\nx = early ? b.x : c\n"
        "last = x.last()"),
    # In a loop, and under a call on the choice itself.
    "a-loop-over-a-choice": f"last = 0\nfor v in (early ? {TIMES} : {COUNTS})\n    last := v",
    "a-loop-over-names": (
        f"last = 0\nt = {TIMES}\nc = {COUNTS}\nfor v in early ? t : c\n    last := v"),
    "a-copy-of-a-choice": f"x = (early ? {TIMES} : {COUNTS}).copy()\nlast = x.last()",
    "a-slice-of-a-choice": f"x = (early ? {TIMES} : {COUNTS}).slice(1, 2)\nlast = x.last()",
    "the-largest-of-a-choice": f"last = (early ? {TIMES} : {COUNTS}).max()",
    # Only the first bar takes the times here, and each other bar reads the bar before it.
    "the-past-of-a-choice": (
        f"x = bar_index < 1 ? {TIMES} : {COUNTS}\n"
        "last = bar_index == 0 ? 1700000000002 : (x[1]).last()"),
}


def _last_on_each_bar(lines: str) -> str:
    cpp = _gen('early = bar_index < 2\nvar seen = ""\n'
               f'{lines}\nseen += str.tostring(last) + " "')
    driver = """
#include <iostream>
int main() {
    Bar bars[4];
    for (int i = 0; i < 4; ++i)
        bars[i] = Bar{100.0, 103.0, 97.0, 102.0, 1.0, 1743465600000LL + i * 900000LL};
    GeneratedStrategy strategy;
    strategy.run(bars, 4, "15", "15");
    std::cout << strategy.last_error() << strategy.seen;
}
"""
    return run_emitted_tu(cpp, driver, opt="-O0", label="two widths")


@pytest.mark.parametrize("lines", REQUESTED_ARRAYS.values(), ids=REQUESTED_ARRAYS)
def test_a_requested_array_has_the_type_of_the_arrays_that_it_meets(lines):
    assert _last_on_each_bar(lines) == "1700000000002 1700000000002 2 2 "


@pytest.mark.parametrize("lines", MEETING_ARRAYS.values(), ids=MEETING_ARRAYS)
def test_arrays_that_meet_have_one_type(lines):
    # Pine has one kind of whole number, so each of these is an ordinary script.
    assert _last_on_each_bar(lines) == "1700000000002 1700000000002 2 2 "


def test_an_array_of_finer_bars_has_the_type_of_the_arrays_that_it_meets():
    # Each of the chart's four bars is made of three finer ones, which have the numbers 0 to 11.
    cpp = _gen(f'''
opens = request.security_lower_tf(syminfo.tickerid, "5", time)
places = request.security_lower_tf(syminfo.tickerid, "5", bar_index)
early = bar_index < 2
x = early ? opens : {COUNTS}
y = early ? {TIMES} : places
last = str.tostring(x.last()) + " " + str.tostring(y.last())
''')
    output = run_emitted_tu(
        cpp, FINER_BARS.replace("@COLUMNS@", "last"), opt="-O0", label="finer-arrays")
    assert output.splitlines() == [
        "1704067800000 1700000000002", "1704068700000 1700000000002", "2 8", "2 11"]


def test_int_array_with_small_elements_stays_narrow():
    cpp = _gen('''
var int[] counts = array.new_int()
array.push(counts, 3)
c = array.get(counts, 0)
if c > 1
    strategy.entry("L", strategy.long)
''')
    assert "std::vector<int> counts;" in cpp
    assert "counts = std::vector<int>()" in cpp
    assert "int64_t" not in cpp.split("std::vector<int> counts;")[1].split("counts = std::vector<int>()")[0]
