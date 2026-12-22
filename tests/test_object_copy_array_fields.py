"""A copy of an object holds the arrays of its original until the bar of the copy ends.

The copy is a new object with the same field values. In its bar both objects reach
one array, so a push through either is seen through the other. When the bar ends,
every object keeps the array it holds as its own. A new array put into a field is
never seen through the other object. The sizes of the first test were read on
TradingView; the other tests apply the same rule.
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


HEAD = '''//@version=6
strategy("Copies of objects")
var array<float> pool = array.from(1.0, 2.0)
var float sizes = 0.0
var float poolSize = 0.0
'''
BAG = '''type Bag
    array<float> xs
'''
TAIL = '''observed = sizes
observedPool = poolSize
'''
DRIVER = r'''
#include <iostream>
using Played = GeneratedStrategy;
int main() {
    Played strategy;
    pineforge::Bar bars[9];
    for (int i = 0; i < 9; ++i)
        bars[i] = {100.0, 104.0, 99.0, 103.0, 10.0, 1743466500000LL + i * 60000LL};
    strategy.run(bars, 9, "1", "1");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 2;
    }
    std::cout << strategy.observed << ' ' << strategy.observedPool;
}
'''


def _observe(body, *, head=HEAD, driver=DRIVER):
    return run_emitted_tu(
        transpile(head + body + TAIL), driver, opt="-O0", label="object copies",
    )


# An array starts with two elements. A push through a, then the size through b; a push
# through b, then the size through a; a new array for a, then the size through b.
STEPS = '''    a.xs.push(3.0)
    viaB = b.xs.size()
    b.xs.push(4.0)
    viaA = a.xs.size()
    a.xs := array.from(9.0)
    sizes := viaB * 100 + viaA * 10 + b.xs.size()
    poolSize := pool.size()
'''
# With a var of its type in the script, an object does not end with its bar.
KEPT = "var Bag other = na\n"


# One array for both: 2 + 1 = 3 through b, 3 + 1 = 4 through a, and b keeps those 4,
# so 3 * 100 + 4 * 10 + 4 = 344. Each its own: b still has 2, a has 2 + 1 = 3, b has
# 2 + 1 = 3, so 2 * 100 + 3 * 10 + 3 = 233. The second number is the size of the var
# array: 4 while the objects hold it, 2 when they never did or parted from it before.
@pytest.mark.parametrize("objects, expected", [
    pytest.param(KEPT + '''if bar_index == 2
    a = Bag.new(array.from(1.0, 2.0))
    b = a.copy()
''' + STEPS, "344 2", id="object-of-this-bar"),
    pytest.param(KEPT + '''if bar_index == 2
    a = Bag.new(pool)
    b = a.copy()
''' + STEPS, "344 4", id="object-of-this-bar-with-a-var-array"),
    pytest.param('''var Bag a = Bag.new(array.from(1.0, 2.0))
if bar_index == 2
    b = a.copy()
''' + STEPS, "344 2", id="var-object"),
    pytest.param('''var Bag a = Bag.new(pool)
if bar_index == 2
    b = a.copy()
''' + STEPS, "344 2", id="var-object-with-a-var-array"),
    pytest.param('''var Bag a = Bag.new(array.from(1.0, 2.0))
var Bag b = na
if bar_index == 2
    b := a.copy()
''' + STEPS, "344 2", id="both-var"),
    pytest.param('''var Bag a = Bag.new(array.from(1.0, 2.0))
var Bag b = na
if bar_index == 2
    b := a.copy()
if bar_index == 3
''' + STEPS, "233 2", id="both-var-one-bar-later"),
    pytest.param('''var Bag a = Bag.new(array.from(1.0, 2.0))
var Bag b = a.copy()
if bar_index == 7
''' + STEPS, "233 2", id="both-from-the-first-bar"),
])
def test_sizes_through_an_object_and_its_copy(objects, expected):
    assert _observe(BAG + objects) == expected


@pytest.mark.parametrize("declaration, copying", [
    pytest.param("", "    b = Bag.copy(a)\n", id="as-a-function"),
    pytest.param("twin(Bag bag) =>\n    bag.copy()\n", "    b = twin(a)\n",
                 id="inside-a-function"),
    pytest.param("method twin(Bag bag) =>\n    bag.copy()\n", "    b = a.twin()\n",
                 id="inside-a-method"),
    pytest.param("same(Bag bag) =>\n    bag\n", "    b = same(a.copy())\n",
                 id="as-an-argument"),
    pytest.param("type Crate\n    Bag inner\n",
                 "    crate = Crate.new(a.copy())\n    b = crate.inner\n",
                 id="as-a-field-value"),
    pytest.param("", "    Bag b = na\n    if close > 0\n        b := a.copy()\n",
                 id="in-an-if-block"),
    pytest.param("", "    Bag b = na\n    for i = 1 to 2\n        b := a.copy()\n",
                 id="in-a-loop"),
])
def test_every_way_to_copy_shares_the_array(declaration, copying):
    # One array for both, as above: 3 * 100 + 4 * 10 + 4.
    assert _observe(
        BAG + declaration + "var Bag a = Bag.new(array.from(1.0, 2.0))\nif bar_index == 2\n"
        + copying + STEPS) == "344 2"


def test_copies_kept_in_an_array_part_from_each_other():
    # One bar after the copies a push through the first gives it 2 + 1 = 3 elements. The
    # second copy and the original still have 2: 3 * 100 + 2 * 10 + 2.
    assert _observe(BAG + '''var Bag a = Bag.new(array.from(1.0, 2.0))
var array<Bag> bags = array.new<Bag>()
if bar_index == 2
    for i = 1 to 2
        bags.push(a.copy())
if bar_index == 3
    one = bags.get(0)
    two = bags.get(1)
    one.xs.push(3.0)
    sizes := one.xs.size() * 100 + two.xs.size() * 10 + a.xs.size()
''') == "322 0"


@pytest.mark.parametrize("element, value", [
    ("int", "1"),
    ("int", "time"),
    ("string", '"x"'),
    ("bool", "true"),
    ("Item", "Item.new(1.0)"),
    ("line", "line.new(bar_index, close, bar_index, close)"),
])
def test_the_kind_of_element_makes_no_difference(element, value):
    # Two pushes through a in the bar of the copy: b reads 2. One bar later a third push
    # through a: a has 3, b keeps 2. So 2 * 100 + 3 * 10 + 2.
    assert _observe(f'''type Item
    float level
type Bag
    array<{element}> xs
var Bag a = Bag.new(array.new<{element}>())
var Bag b = na
if bar_index == 2
    b := a.copy()
    a.xs.push({value})
    a.xs.push({value})
    sizes := b.xs.size() * 100
if bar_index == 3
    a.xs.push({value})
    sizes += a.xs.size() * 10 + b.xs.size()
''') == "232 0"


def test_an_object_with_several_fields():
    # In the bar of the copy a map, a matrix and an object are shared like the arrays, a
    # number is not: 1 * 10000 + 2 * 1000 + 1 * 100 + 4 * 10 + 5 + 0. One bar later each
    # object has its own arrays: b keeps 1 name and a keeps 2 levels, 1 * 10 + 2.
    assert _observe('''type Item
    float level
type Bag
    array<string> names
    array<float> levels
    map<string, float> rates
    matrix<float> grid
    Item item
    int count
var Bag a = Bag.new(array.new<string>(), array.new<float>(), map.new<string, float>(), matrix.new<float>(1, 1, 0.0), Item.new(0.0), 0)
var Bag b = na
if bar_index == 2
    b := a.copy()
    a.names.push("x")
    b.levels.push(1.0)
    b.levels.push(2.0)
    a.rates.put("x", 3.0)
    a.grid.set(0, 0, 4.0)
    a.item.level := 5.0
    a.count := 6
    sizes := b.names.size() * 10000 + a.levels.size() * 1000 + b.rates.size() * 100 + b.grid.get(0, 0) * 10 + b.item.level + b.count
if bar_index == 3
    a.names.push("y")
    b.levels.push(3.0)
    poolSize := b.names.size() * 10 + a.levels.size()
''') == "12145 12"


@pytest.mark.parametrize("kept, copying", [
    ("var ", "a.copy()"),
    ("var ", "Bag.copy(a)"),
    ("var ", "Bag.copy(na)"),
    ("", "a.copy()"),
])
def test_a_copy_of_na_is_na(kept, copying):
    assert _observe(BAG + f'''{kept}Bag a = na
Bag b = {copying}
sizes := na(b) ? 1 : 0
''') == "1 0"


def test_an_object_without_an_array_can_be_copied():
    # The array of the copy is na (10). An array put into the copy leaves the original
    # without one (1).
    assert _observe(BAG + '''var Bag a = Bag.new()
var Bag b = na
if bar_index == 2
    b := a.copy()
    sizes := na(b.xs) ? 10 : 0
    b.xs := array.from(1.0)
    sizes += na(a.xs) ? 1 : 0
''') == "11 0"


def test_an_array_chosen_by_if_replaces_only_the_field_it_is_put_into():
    # b keeps the 2 elements, a gets the array of 1: 2 * 10 + 1.
    assert _observe(BAG + '''var Bag a = Bag.new(array.from(1.0, 2.0))
if bar_index == 2
    b = a.copy()
    a.xs := if close > 0
        array.from(9.0)
    else
        array.from(8.0)
    sizes := b.xs.size() * 10 + a.xs.size()
''') == "21 0"


def test_the_result_of_concat_does_not_hold_the_copies_together():
    # concat adds 1 element to the array of a and gives back that array, so b reads 3.
    # One bar later a push through a gives a 4 and leaves b its 3: 3 * 100 + 4 * 10 + 3.
    assert _observe(BAG + '''var Bag a = Bag.new(array.from(1.0, 2.0))
var Bag b = na
if bar_index == 2
    joined = a.xs.concat(array.from(5.0))
    b := a.copy()
    sizes := b.xs.size() * 100
if bar_index == 3
    a.xs.push(6.0)
    sizes += a.xs.size() * 10 + b.xs.size()
''') == "343 0"


PLAYED_TWICE = r'''struct Played : GeneratedStrategy {
    void on_source_bar(const pineforge::Bar& bar) override {
        snapshot_script_state();
        GeneratedStrategy::on_source_bar(bar);
        restore_script_state();
        GeneratedStrategy::on_source_bar(bar);
    }
};'''


@pytest.mark.parametrize("settings", ["", ", calc_on_order_fills = true"],
                         ids=["plain", "calc-on-order-fills"])
def test_a_bar_played_again_starts_from_the_same_arrays(settings):
    # Bar 1 leaves 1, 2, 3 in both objects, however often it is played. Bar 2 adds 4 to
    # one and 5 and 6 to the other: (1 + 2 + 3 + 4) * 100 + (1 + 2 + 3 + 5 + 6).
    assert _observe(BAG + '''var Bag a = Bag.new(array.from(1.0, 2.0))
var Bag b = na
if bar_index == 1
    b := a.copy()
    b.xs.push(3.0)
if bar_index == 2
    a.xs.push(4.0)
    b.xs.push(5.0)
    b.xs.push(6.0)
    sizes := a.xs.sum() * 100 + b.xs.sum()
''', head=HEAD.replace('objects"', 'objects"' + settings),
        driver=DRIVER.replace("using Played = GeneratedStrategy;", PLAYED_TWICE)) == "1017 0"


def test_a_copy_in_a_requested_expression():
    # The copy reads the 2 elements of its original, which are 1 apart: 2 * 10 + 1.
    assert _observe(BAG + KEPT + '''readCopy() =>
    one = Bag.new(array.from(close, close + 1.0))
    two = one.copy()
    two.xs.size() * 10 + two.xs.get(1) - two.xs.get(0)
level = request.security(syminfo.tickerid, "1", readCopy())
sizes := level
''') == "21 0"


def test_only_a_copy_brings_the_code_for_copies():
    cpp = transpile(HEAD + BAG + "var Bag a = Bag.new(pool)\nsizes := a.xs.size()\n" + TAIL)
    assert "class _PFRetainedArrayManager" in cpp
    assert "void share(" not in cpp and "_pf_retained_copies" not in cpp
