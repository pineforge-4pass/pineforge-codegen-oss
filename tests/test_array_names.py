"""A variable, a field, an argument and a result hold an array by its name.

TradingView's tape ``cgs2_udt_array_fields`` (``fixtures/silent2_tv/README.md``):
``h.xs.push(1.0)`` reaches the array ``a`` that the object was built from, and an
object that is kept reads the array as it was on the bar that built it. After
``var c = a`` only the pushes of the first bar show in ``c``
(``test_array_retained_alias.py``, ``plain-var-alias``). So a change shows under
every name of an array for as long as the bar runs, and each name that lives on
has an array of its own from the next bar on.

The C++ holds an array as a value. A script gets a storage whose copies are
names only where a copy would miss a change (``codegen/array_names.py``).
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


HEADER = '//@version=6\nstrategy("names of an array")\n'

# Bars of 15 minutes from midnight on. The prices play no part.
DRIVER = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    pineforge::Bar bars[8];
    for (int i = 0; i < 8; ++i)
        bars[i] = {100.0, 104.0, 99.0, 103.0, 10.0, i * 900000LL};
    strategy.run(bars, @BARS@, "15", "@CHART@");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 2;
    }
    std::cout << strategy.observed << '\n';
}
'''


def _observe(body: str, bars: int = 3, chart: str = "15", header: str = HEADER) -> str:
    """``observed`` on the last bar."""
    return run_emitted_tu(
        transpile(header + body),
        DRIVER.replace("@BARS@", str(bars)).replace("@CHART@", chart),
        opt="-O0", label="names of an array",
    ).strip()


# One element and one push: 1 + 1 = 2. A push that went to a copy leaves 1.
@pytest.mark.parametrize("body", [
    pytest.param('''a = array.from(1)
b = a
b.push(2)
observed = a.size()
''', id="through the second name"),
    pytest.param('''a = array.from(1)
b = a
a.push(2)
observed = b.size()
''', id="through the first name"),
    pytest.param('''type Bag
    array<int> items
a = array.from(1)
bag = Bag.new(a)
bag.items.push(2)
observed = a.size()
''', id="through a field"),
    pytest.param('''type Pair
    array<int> left
    array<int> right
a = array.from(1)
pair = Pair.new(a, a)
pair.left.push(2)
observed = pair.right.size()
''', id="through another field"),
    pytest.param('''type Bag
    array<int> items
bag = Bag.new(array.from(1))
b = bag.items
b.push(2)
observed = bag.items.size()
''', id="of a field"),
    pytest.param('''same(array<int> x) => x
a = array.from(1)
b = same(a)
b.push(2)
observed = a.size()
''', id="through the result of a function"),
    pytest.param('''type Bag
    array<int> items
refill(Bag owner) =>
    owner.items := array.from(1)
bag = Bag.new()
b = refill(bag)
b.push(2)
observed = bag.items.size()
''', id="through what a function put into a field"),
    pytest.param('''twice() =>
    x = array.from(1)
    [x, x]
[p, q] = twice()
p.push(2)
observed = q.size()
''', id="through a part of a tuple"),
    pytest.param('''a = array.from(1)
b = if close > 0
    a
else
    array.new_int()
b.push(2)
observed = a.size()
''', id="through the value of an if"),
    pytest.param('''method grow(array<int> this) => this.push(2)
a = array.from(1)
b = a
b.grow()
observed = a.size()
''', id="in a method"),
    pytest.param('''a = array.from(1)
b = a
grow() => a.push(2)
grow()
observed = b.size()
''', id="in a function that names the array"),
])
def test_a_change_shows_under_every_name(body):
    assert _observe(body) == "2"


# ``a[0]`` is the array that ``a`` holds now (``fixtures/array_history_tv``,
# ahist_zero_push): what takes it has one more name of that array. One element and one
# push: 1 + 1 = 2, and a slice writes a 2 over the 1. A change that went to a copy
# leaves 1.
@pytest.mark.parametrize("body", [
    pytest.param('''a = array.from(1)
b = a[0]
b.push(2)
observed = a.size()
''', id="a second name"),
    pytest.param('''a = array.from(1)
b = a[0]
a.push(2)
observed = b.size()
''', id="a second name that reads"),
    pytest.param('''grow(array<int> x) => x.push(2)
a = array.from(1)
grow(a[0])
observed = a.size()
''', id="given to a function"),
    pytest.param('''method grow(array<int> this) => this.push(2)
a = array.from(1)
(a[0]).grow()
observed = a.size()
''', id="given to a method"),
    pytest.param('''grow(x) =>
    y = x[0]
    y.push(2)
a = array.from(1)
grow(a)
observed = a.size()
''', id="of a parameter without a type"),
    pytest.param('''method grow(array<int> this) => array.push(this[0], 2)
a = array.from(1)
a.grow()
observed = a.size()
''', id="straight in a call of a method"),
    pytest.param('''grown() =>
    x = array.from(1)
    y = x[0]
    y.push(2)
    x.size()
observed = grown()
''', id="of an array of the function"),
    pytest.param('''a = array.from(1)
b = close > 0 ? a[0] : array.new_int()
b.push(2)
observed = a.size()
''', id="in a choice"),
    pytest.param('''type Bag
    array<int> items
a = array.from(1)
bag = Bag.new(a[0])
bag.items.push(2)
observed = a.size()
''', id="in a field"),
    pytest.param('''a = array.from(1)
b = (a[0]).slice(0, 1)
b.set(0, 2)
observed = a.get(0)
''', id="a slice of it"),
    pytest.param('''a = array.from(1)
observed = str.tostring(a[0]) == str.tostring(a) ? 2 : 1
''', id="in a text"),
    pytest.param('''m = matrix.new<int>(1, 1, 1)
n = m[0]
n.add_row(1, array.from(2))
observed = m.rows()
''', id="a matrix"),
    pytest.param('''grow(map<string, int> x) =>
    y = x[0]
    y.put("b", 2)
    y.size()
m = map.new<string, int>()
m.put("a", 1)
grow(m)
observed = m.size()
''', id="a map that a function is given"),
])
def test_a_zero_offset_is_the_array_itself(body):
    assert _observe(body) == "2"


# The same where the script works the offset out (ahist_more, t5: at 0 it reads the
# array of now). ``a`` gets one element on every bar, after what takes ``a[back]``. On
# bar 2 the offset is 0, and both show 3 elements. On bar 3 it is 1: that is the array
# as bar 2 left it, 3 elements beside 4.
@pytest.mark.parametrize("bars, expected", [(3, "33"), (4, "43")], ids=["zero", "one"])
@pytest.mark.parametrize("body", [
    pytest.param('''held = a[back]
a.push(1)
observed = a.size() * 10 + held.size()
''', id="a second name"),
    pytest.param('''grown(array<int> taken) =>
    a.push(1)
    a.size() * 10 + taken.size()
observed = grown(a[back])
''', id="given to a function"),
    pytest.param('''past() => a[back]
held = past()
a.push(1)
observed = a.size() * 10 + held.size()
''', id="given by a function"),
    pytest.param('''held = close > 0 ? a[back] : array.new<int>()
a.push(1)
observed = a.size() * 10 + held.size()
''', id="in a choice"),
    pytest.param('''type Bag
    array<int> items
bag = Bag.new(a[back])
a.push(1)
observed = a.size() * 10 + bag.items.size()
''', id="in a field"),
])
def test_an_offset_that_is_worked_out_can_be_zero(body, bars, expected):
    setup = "var a = array.new<int>()\nint back = bar_index % 2\n"
    assert _observe(setup + body, bars=bars) == expected


# A function gives its array a second name and pushes once through it: 1 + 1 = 2
# elements. A function without types, one with a type and a method show it: 222.
@pytest.mark.parametrize("lines", [
    pytest.param("""    other = items
    array.push(other, v)
""", id="at its top"),
    pytest.param("""    if close > 0
        other = items
        array.push(other, v)
""", id="in an if"),
    pytest.param("""    for i = 1 to 1
        other = items
        array.push(other, v)
""", id="in a for"),
    pytest.param("""    left = 1
    while left > 0
        other = items
        array.push(other, v)
        left -= 1
""", id="in a while"),
    pytest.param("""    switch
        close > 0 =>
            other = items
            array.push(other, v)
""", id="in a switch"),
])
def test_a_function_gives_its_array_a_second_name(lines):
    functions = "".join(f"""{written} =>
    items = array.from(v)
{lines}    items.size()
""" for written in ("bare(v)", "typed(float v)", "method dotted(float v)"))
    assert _observe(
        f"{functions}observed = bare(close) * 100 + typed(close) * 10 + close.dotted()\n",
    ) == "222"


# Both names have what one of them was given: 2 elements, or the 2 in a matrix.
@pytest.mark.parametrize("body", [
    pytest.param('''type Zone
    float top
held(v) =>
    items = array.from(Zone.new(v))
    if close > 0
        other = items
        array.push(other, Zone.new(v))
    items.size()
observed = held(close)
''', id="objects"),
    pytest.param('''held(v) =>
    items = array.new<label>()
    if close > 0
        other = items
        array.push(other, label.new(bar_index, v))
        array.push(other, label.new(bar_index, v))
    items.size()
observed = held(close)
''', id="drawings"),
    pytest.param('''held(v) =>
    items = array.from(v)
    found = 0
    if close > 0
        other = items
        array.push(items, v)
        found := other.size()
    found
observed = held(close)
''', id="a name that is only read"),
    pytest.param('''held(v) =>
    items = array.from(v)
    more = array.from(v, v, v)
    other = close > 0 ? items : more
    array.push(other, v)
    items.size()
observed = held(close)
''', id="out of a choice"),
    pytest.param('''held(v) =>
    items = array.from(v)
    other = if close > 0
        items
    else
        array.from(v, v, v)
    array.push(other, v)
    items.size()
observed = held(close)
''', id="out of an if"),
    pytest.param('''held(v) =>
    items = array.from(v)
    [other, count] = if close > 0
        [items, 1]
    else
        [array.from(v, v, v), 3]
    array.push(other, v)
    items.size()
observed = held(close)
''', id="out of an if, beside a number"),
    pytest.param('''held(v) =>
    items = array.from(v)
    [other, count] = if close > 0
        made = array.from(v, v)
        [made, 1]
    else
        [items, 3]
    other.size()
observed = held(close)
''', id="made in an if, beside a number"),
    pytest.param('''items = array.from("a")
held(v) =>
    items = array.from(v)
    other = items
    array.push(other, v)
    items.size()
observed = held(close)
''', id="beside an array of the script with the same name"),
    # Pine has a variable ``second``. The function gets a bool here.
    pytest.param('''held(v) =>
    items = array.from(v)
    second = items
    array.push(second, v)
    items.size()
observed = held(close > 0)
''', id="under the name of a built-in variable"),
    pytest.param('''observed = 0
for v in array.from(close)
    items = array.from(v)
    other = items
    array.push(other, v)
    observed := items.size()
''', id="in a loop of the script"),
    pytest.param('''observed = 0
for i = 1 to 2
    items = map.new<string, float>()
    other = items
    map.put(other, "a", close)
    map.put(other, "b", close)
    observed := items.size()
''', id="a map in a loop of the script"),
    pytest.param('''observed = 0.0
for i = 1 to 2
    items = matrix.new<float>(1, 1, 0.0)
    other = items
    matrix.set(other, 0, 0, 2.0)
    observed := items.get(0, 0)
''', id="a matrix in a loop of the script"),
])
def test_a_second_name_has_the_type_of_the_first(body):
    assert _observe(body) == "2"


def test_a_second_name_of_a_number_is_no_array_of_the_script():
    # The parameter has the name of the script's array and is given 1: 1 + 1 = 2.
    assert _observe('''items = array.from(5.0)
raised(items) =>
    other = items
    other + 1
observed = raised(1) + items.size() - 1
''') == "2"


# The array goes on under its other name: 1 + 1 = 2 elements. The one that takes
# its place is empty: 2 * 10 + 0 = 20.
@pytest.mark.parametrize("body", [
    pytest.param('''renewed() =>
    x = array.from(1)
    y = x
    x := array.new_int()
    y.push(2)
    y.size() * 10 + x.size()
observed = renewed()
''', id="a variable"),
    pytest.param('''type Bag
    array<int> items
renew(array<int> x, Bag owner) =>
    owner.items := array.new_int()
    x.push(2)
    x.size() * 10 + owner.items.size()
var bag = Bag.new()
bag.items := array.from(1)
observed = renew(bag.items, bag)
''', id="a field, while a parameter holds the array"),
    # ``y`` gives ``a`` its second element, and then ``b`` its only one.
    pytest.param('''grown(x, other) =>
    y = x
    y.push(2)
    y := other
    y.push(3)
    y.size()
a = array.from(1)
b = array.new_int()
found = grown(a, b)
observed = a.size() * 10 + b.size() - found
''', id="a name for a parameter"),
])
def test_a_name_that_takes_another_array_leaves_the_others(body):
    assert _observe(body) == "20"


# A function's own name for an array that it is given. The caller's arrays keep their 2
# and 3 elements, whatever the name takes, and nothing changes an array here.
@pytest.mark.parametrize("lines, elements", [
    pytest.param("y = a\n    if b.size() > y.size()\n        y := b\n", 3, id="the-other-one-later"),
    pytest.param("y = a.size() > 5 ? a : b\n    y := a.copy()\n", 2, id="a-new-one-later"),
    pytest.param("y = a.size() > 5 ? a : a.copy()\n", 2, id="a-choice-with-a-copy"),
    pytest.param("y = if a.size() > 5\n        a\n    else\n        b\n", 3, id="an-if"),
    pytest.param("y = switch\n        a.size() > 5 => a\n        => b\n", 3, id="a-switch"),
])
@pytest.mark.parametrize("element", ["int", "float"])
def test_a_functions_own_name_leaves_the_callers_arrays_alone(lines, elements, element):
    one, two = ("1", "2") if element == "int" else ("1.5", "2.5")
    assert _observe(f"""chosen(a, b) =>
    {lines}    y.size()
short = array.from({one}, {two})
long = array.from({two}, {two}, {one})
found = chosen(short, long)
observed = found * 100 + short.size() * 10 + long.size()
""") == f"{elements}23"


def test_a_loop_goes_on_for_what_its_body_adds_under_another_name():
    # The passes of 1 to 4 push 4 to 7, so the loop reads 1 to 7: the sum is
    # 7 * 8 / 2 = 28, and 28 * 10 + 7 elements = 287.
    assert _observe('''a = array.from(1, 2, 3)
b = a
total = 0
for v in a
    total += v
    if v < 5
        b.push(v + 3)
observed = total * 10 + a.size()
''') == "287"


def test_a_loop_keeps_its_array_when_the_variable_takes_another():
    # The loop goes over the two elements it began with: 1 + 2 = 3. The
    # variable has the new array of one element: 3 * 10 + 1 = 31.
    assert _observe('''a = array.from(1, 2)
total = 0
for v in a
    a := array.from(5)
    total += v
observed = total * 10 + a.size()
''') == "31"


# Each call hands over its own kind of numbers, and the function's own name takes that kind.
@pytest.mark.parametrize("one, two, expected", [
    # 8 * 1000 + 2.5, and the other way round 2.5 * 1000 + 8.
    ("array.from(7, 8, 9)", "array.from(0.25, 2.5, 1.5)", "8002.5"),
    ("array.from(0.25, 2.5, 1.5)", "array.from(7, 8, 9)", "2508"),
], ids=["whole-numbers-first", "decimals-first"])
def test_a_choice_with_a_copy_has_the_kind_of_each_call(one, two, expected):
    assert _observe(f'''second_of(list) =>
    y = list.get(0) > 5 ? list : list.copy()
    y.get(1)
observed = second_of({one}) * 1000 + second_of({two})
''') == expected


# What lives on for three bars. ``b`` gets one push on each of them.
@pytest.mark.parametrize("body, expected", [
    # ``b`` is a name of ``a`` again on every bar: both have 1 + 3 = 4 elements.
    pytest.param('''var a = array.from(1)
var b = array.new_int()
b := a
b.push(2)
observed = a.size() * 10 + b.size()
''', "44", id="one array on every bar"),
    # The names share the first bar only. ``a`` keeps 1 + 1 = 2 elements and
    # ``b`` goes on to 2 + 2 = 4.
    pytest.param('''var a = array.from(1)
var b = array.new_int()
if bar_index == 0
    b := a
b.push(2)
observed = a.size() * 10 + b.size()
''', "24", id="one array on the first bar"),
    # Every bar pushes twice into ``a``, once through the object that it builds:
    # 1 + 3 * 2 = 7. The first object keeps the 1 + 2 = 3 of its bar.
    pytest.param('''type Bag
    array<int> items
var a = array.from(1)
var bags = array.new<Bag>()
a.push(2)
bag = Bag.new(a)
bags.push(bag)
bag.items.push(3)
observed = a.size() * 10 + bags.first().items.size()
''', "73", id="an object that is kept"),
])
def test_the_names_part_when_the_bar_ends(body, expected):
    assert _observe(body) == expected


def test_order_comments_show_the_arrays_bound_to_object_fields():
    observed = _observe('''type Saved
    array<int> items
type Clock
    array<int> items
type Scoped
    array<int> items
type Choice
    array<int> items
type Quote
    float price
show(float n) => na(n) ? "na" : str.tostring(n, "0.##########")
var source = array.new<int>()
var Saved saved = na
varip ticks = array.new<int>()
var outer = array.new<int>()
localSize() =>
    outer = array.new<int>()
    outer := array.from(9)
    outer.size()
var picked = array.new<int>()
words = array.new<string>(1)
word = words.get(0)
grid = matrix.new<int>(1, 1)
quote = Quote.new()
var values = array.from(3, 4)
var alias = values
if bar_index == 1
    source := array.new<int>()
    saved := Saved.new(source)
    saved.items.push(1)
    clock = Clock.new(ticks)
    clock.items.push(1)
    scoped = Scoped.new(outer)
    scoped.items.push(1)
    choice = Choice.new(close > open ? picked : picked)
    choice.items.push(1)
    window = alias.slice(0, 1)
    alias.set(0, 8)
    sizes = " rebound=" + show(source.size()) + " intrabar=" + show(ticks.size())
    scopes = " outer=" + show(outer.size()) + " inner=" + show(localSize()) + " chosen=" + show(picked.size())
    fills = " stringFill=" + (na(word) ? "na" : show(str.length(word))) + " grid=" + show(grid.get(0, 0))
    rest = " price=" + show(quote.price) + " window=" + show(window.get(0))
    strategy.entry("L", strategy.long, comment = sizes + scopes + fills + rest)
if bar_index == 3
    source.push(2)
    strategy.close("L", comment = " retained=" + show(saved.items.size()))
observed = str.tostring(strategy.closedtrades)
if strategy.closedtrades == 1
    observed := observed + "|" + strategy.closedtrades.entry_comment(0) + "|" + strategy.closedtrades.exit_comment(0)
''', bars=5)
    count, *comments = observed.split("|")
    assert count == "1", f"NOT COMPARED: expected 1 closed trade, got {count!r}"
    # TradingView: each push reaches its array on the entry bar. The later
    # push leaves the saved field at one. The unfilled int stays na in show().
    assert comments == [
        " rebound=1 intrabar=1 outer=1 inner=1 chosen=1 stringFill=na grid=na price=na window=8",
        " retained=1",
    ]


@pytest.mark.parametrize("setup, name, take, release", [
    pytest.param("var array<float> other = na", "other", "source", "na",
                 id="variable"),
    pytest.param("type Holder\n    array<float> items\nvar holder = Holder.new()",
                 "holder.items", "source", "na", id="field"),
    pytest.param("choose(array<float> a, bool keep) => keep ? a : na\n"
                 "var array<float> other = na",
                 "other", "choose(source, true)", "choose(source, false)",
                 id="function result"),
])
def test_a_missing_name_can_share_an_array_then_let_it_go(setup, name, take, release):
    cpp = transpile(HEADER + f"""{setup}
var source = array.from(1.0)
missing_before = na({name})
if bar_index == 0
    {name} := {take}
    source.push(2.0)
if bar_index == 4
    source.push(3.0)
    {name}.push(4.0)
    {name}.push(5.0)
source_size = source.size()
source_last = source.last()
other_size = {name}.size()
other_last = {name}.last()
if bar_index == 4
    {name} := {release}
missing_after = na({name})
observed = source.size()
""")
    driver = r"""
#include <iostream>
int main() {
    pineforge::Bar bars[5];
    for (int i = 0; i < 5; ++i)
        bars[i] = {100.0, 104.0, 99.0, 103.0, 10.0, i * 900000LL};
    for (int n : {1, 5}) {
        GeneratedStrategy s;
        s.run(bars, n, "15", "15");
        if (!s.last_error().empty()) {
            std::cerr << s.last_error();
            return 2;
        }
        std::cout << s.missing_before << ' '
                  << s.source_size << ' ' << s.source_last << ' '
                  << s.other_size << ' ' << s.other_last << ' '
                  << s.missing_after << ' ' << s.observed << '\n';
    }
}
"""
    # TradingView: the first push reaches both names. Four bars later each
    # has its own tail, and releasing the second leaves the first intact.
    assert run_emitted_tu(cpp, driver, opt="-O0", label="nullable names").splitlines() == [
        "1 2 2 2 2 0 2",
        "0 3 3 4 5 1 3",
    ]


def test_two_nullable_names_part_even_when_the_write_precedes_the_binding():
    # The second name keeps the one element present when it was bound on
    # the first bar. Only the source sees the next two pushes.
    assert _observe("""var array<int> source = na
if na(source)
    source := array.new<int>()
source.push(1)
var array<int> other = na
if bar_index == 0
    other := source
observed = source.size() * 10 + other.size()
""") == "31"


def test_a_requested_function_has_names_too():
    # One element and one push on the hour's bar.
    assert _observe('''same(array<int> x) => x
made() =>
    a = array.from(1)
    b = same(a)
    b.push(2)
    a.size()
observed = request.security(syminfo.tickerid, "60", made())
''', bars=7) == "2"


# Recorded on TradingView with an hour on a chart of 15 minutes: a request gives
# one array for the whole hour. What the script pushes into it on one bar is there
# on the next, and the next finished hour brings a new array.
REQUESTED = '''[pair, price] = request.security(syminfo.tickerid, "60", [array.from(close, open), close])
'''


@pytest.mark.parametrize("header, order", [
    pytest.param(HEADER, "", id="one calculation on every bar"),
    # The order fills on bar 5. What the first calculation of that bar pushed is
    # taken back before the second one.
    pytest.param(HEADER.replace(")", ", calc_on_order_fills = true)"), '''if bar_index == 4
    strategy.entry("Long", strategy.long)
''', id="a bar that is worked out twice"),
])
def test_a_request_holds_its_array_until_its_next_value(header, order):
    # Bars 3 to 6 read the array of the first hour, and each of them pushes once:
    # 2 + 1 = 3 elements, then 4, 5 and 6. Bar 7 has the array of the second: 3.
    assert _observe(f'''{REQUESTED}{order}var observed = 0
if bar_index >= 3
    b = pair
    b.push(1.0)
    observed := observed * 10 + pair.size()
''', bars=8, header=header) == "34563"


def test_a_slice_of_a_requested_array_is_a_window_on_it():
    # The first hour closes at 103. Each of the bars 3 to 6 adds 1 through a slice.
    assert _observe(f'''{REQUESTED}observed = 0.0
if bar_index >= 3
    window = pair.slice(0, 1)
    window.set(0, window.get(0) + 1.0)
    observed := pair.get(0)
''', bars=7) == "107"


# TradingView's manual: what changes in a slice changes in its array, and the other way
# round. The slice sets the first element to 7, the array ``x`` its second one to 8:
# 7 * 10 + 8 = 78. A slice that is a copy leaves 1 and 2, which makes 12.
SET_BOTH = '''    part = x.slice(0, 2)
    part.set(0, 7)
    x.set(1, 8)
'''


@pytest.mark.parametrize("body, expected", [
    # The function's own array has whole numbers in one call and decimals in the other:
    # 78 * 100 + 78.
    pytest.param(f'''changed(list) =>
    x = list.copy()
{SET_BOTH}    x.get(0) * 10 + part.get(1)
observed = changed(array.from(1, 2)) * 100 + changed(array.from(1.5, 2.5))
''', "7878", id="made of a parameter without a type"),
    pytest.param(f'''pair() => [array.from(1, 2), 5]
changed() =>
    [x, count] = pair()
{SET_BOTH}    x.get(0) * 10 + part.get(1)
observed = changed()
''', "78", id="a part of a tuple in a function"),
    pytest.param(f'''grid = matrix.new<int>(2, 2, 1)
observed = 0
for x in grid
{SET_BOTH}    observed := x.get(0) * 10 + part.get(1)
''', "78", id="a row in a loop over a matrix"),
    # A field, the field of an element, a choice and a function's result, one after the
    # other in one text.
    pytest.param(f'''type Box
    array<int> items
changed(array<int> x, array<int> part) =>
    part.set(0, 7)
    x.set(1, 8)
    str.tostring(x.get(0) * 10 + part.get(1))
same(array<int> x) => x
box = Box.new(array.from(1, 2))
boxes = array.from(Box.new(array.from(1, 2)))
a = array.from(1, 2)
b = array.from(1, 2)
observed = changed(box.items, box.items.slice(0, 2))
observed += changed(boxes.get(0).items, boxes.get(0).items.slice(0, 2))
observed += changed(a, (close > 0 ? a : b).slice(0, 2))
observed += changed(b, same(b).slice(0, 2))
''', "78787878", id="what has no name of its own"),
])
def test_a_slice_is_a_window_whatever_it_is_taken_from(body, expected):
    assert _observe(body) == expected


def test_the_arrays_of_a_finer_timeframe_have_names():
    # An hour has four closes of 15 minutes: 4 + 1 = 5.
    assert _observe('''[closes, lows] = request.security_lower_tf(syminfo.tickerid, "15", [close, low])
b = closes
b.push(1.0)
observed = closes.size()
''', bars=8, chart="60") == "5"


@pytest.mark.parametrize("body", [
    pytest.param('''a = array.from(1)
a.push(2)
b = a
observed = b.size()
''', id="changed before it has a second name"),
    pytest.param('''grow(array<int> x) => x.push(2)
var a = array.from(1)
grow(a)
b = a.copy()
b.push(3)
observed = a.size()
''', id="changed in a function, and a copy of it"),
    pytest.param(f'''{REQUESTED}b = pair.copy()
b.push(1.0)
observed = pair.size()
''', id="a copy of what a request gives"),
    pytest.param('''var a = array.from(1)
a.push(2)
b = a[bar_index % 2]
observed = b.size()
''', id="changed before an offset that is worked out"),
    pytest.param('''var a = array.from(1)
b = (a[bar_index % 2]).size()
a.push(2)
observed = b
''', id="read at such an offset before it is changed"),
])
def test_a_script_whose_copies_miss_no_change_keeps_its_vectors(body):
    assert "_PFSliceArray" not in transpile(HEADER + body)
