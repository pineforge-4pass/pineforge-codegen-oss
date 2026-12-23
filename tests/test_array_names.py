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
])
def test_a_name_that_takes_another_array_leaves_the_others(body):
    assert _observe(body) == "20"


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
])
def test_a_script_whose_copies_miss_no_change_keeps_its_vectors(body):
    assert "_PFSliceArray" not in transpile(HEADER + body)
