"""Native witnesses for #433: the snapshots left by one written function call."""

from typing import NamedTuple

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu, skip_if_no_engine_lib
from tests._engine_interface import expected


START = 1743466500000
MINUTE = 60_000
# open, high, low, close, volume
BARS = [(1, 15, 1, 11, 7), (2, 28, 2, 21, 4), (3, 18, 3, 13, 9),
        (4, 54, 4, 50, 2), (5, 37, 5, 34, 6)]


def _observe(source, fields, *, bars=BARS, configure="", opt="-O0"):
    """Observe *every* execution of the emitted body through the native scheduler."""
    driver = r"""
#include <iomanip>
#include <iostream>
struct Probe : GeneratedStrategy {
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::cout << std::setprecision(17) << FIELDS << '\n';
    }
};
int main() {
    Bar bars[] = {BARS};
    Probe probe;
    CONFIGURE
    probe.run(bars, sizeof(bars) / sizeof(bars[0]), "1", "1");
    if (!probe.last_error().empty()) {
        std::cerr << probe.last_error();
        return 1;
    }
}
"""
    literals = ",\n".join(
        "{" + ", ".join(map(str, prices)) + f", {START + i * MINUTE}LL}}"
        for i, prices in enumerate(bars)
    )
    driver = (driver.replace("BARS", literals).replace("CONFIGURE", configure)
              .replace("FIELDS", " << ' ' << ".join(fields)))
    output = run_emitted_tu(transpile(source), driver, opt=opt, label="local array history")
    return [tuple(map(float, line.split())) for line in output.splitlines()]


def test_reported_local_array_history():
    source = """//@version=6
strategy("Local array history")
f(float y) =>
    la = array.from(y)
    na(la[1]) ? -1.0 : (la[1]).get(0)
r = f(close)
if r > 0
    strategy.entry("L", strategy.long)
"""
    assert _observe(source, ["r"]) == [
        (BARS[i - 1][3] if i else -1,) for i in range(len(BARS))
    ]


def test_dense_sparse_and_chart_snapshots():
    source = """//@version=6
strategy("Separate clocks")
f(float y) =>
    la = array.from(y)
    prior = na(la[1]) ? -1.0 : (la[1]).get(0)
    la.set(0, y + 100)
    prior
la = array.from(high)
dense = f(close)
sparse = bar_index % 2 == 0 ? f(open) : -9.0
chartPrev = na(la[1]) ? -1.0 : (la[1]).get(0)
"""
    expected = []
    dense = sparse = chart = -1
    for i, (opening, high, _, close, _) in enumerate(BARS):
        expected.append((dense, sparse if i % 2 == 0 else -9, chart))
        dense, chart = close + 100, high
        if i % 2 == 0:
            sparse = opening + 100
    assert _observe(source, ["dense", "sparse", "chartPrev"]) == expected


def test_missing_empty_and_valued_local_array():
    source = """//@version=6
strategy("Nullable local")
f(float y, int phase) =>
    array<float> a = na
    if phase == 1
        a := array.new<float>()
    if phase == 2
        a := array.from(y)
    prior = na(a[1]) ? -1.0 : (a[1]).size() == 0 ? -2.0 : (a[1]).get(0)
    live = na(a[0]) ? -1.0 : a.size() == 0 ? -2.0 : a.get(0)
    [prior, live]
[previous, current] = f(close, bar_index % 3)
"""
    live = [(-1, -2, bar[3])[i % 3] for i, bar in enumerate(BARS)]
    assert _observe(source, ["previous", "current"]) == list(zip([-1, *live[:-1]], live))


def test_returned_local_snapshot_without_copy_elision():
    source = """//@version=6
strategy("Array return")
carry(float price) =>
    a = array.from(price)
    prior = na(a[1]) ? -1.0 : (a[1]).size() == 0 ? -2.0 : (a[1]).get(0)
    a.push(prior)
    a
result = carry(close)
"""
    closes = [bar[3] for bar in BARS]
    assert _observe(source, ["result.at(0)", "result.at(1)"],
                    opt="-fno-elide-constructors") == list(zip(closes, [-1, *closes[:-1]]))


def test_a_returned_local_that_a_choice_gave_keeps_its_content():
    # The function returns the array that the choice gave on the even bars, so
    # its history is written before the return empties it. On an even bar the
    # choice of the bar before is ``b``, that bar's open (2 and 4), on an odd
    # one it is ``a``, that bar's close (11 and 13).
    source = """//@version=6
strategy("Returned choice")
carry(float price, float start) =>
    a = array.from(price)
    b = array.from(start)
    older = (bar_index % 2 == 0 ? a : b)[1]
    a.push(na(older) ? -1.0 : older.get(0))
    a
result = carry(close, open)
"""
    assert _observe(source, ["result.at(1)"], opt="-fno-elide-constructors") == [
        (-1,), (11,), (2,), (13,), (4,)]


# ``x[1]`` is a copy of the array or matrix as it stood at the end of the bar
# before (fixtures/array_history_tv/README.md, ``ahist_ref`` and ``ahist_mtx``);
# -1 stands for na. bar_index runs from 0 to 4: an array that got an element on
# every bar had bar_index of them at the end of the bar before.
READS = {
    "script_variable_in_a_function": ("""var grown = array.new<int>()
grown.push(bar_index)
var late = array.from(100)
var other = array.from(100)
var cell = matrix.new<float>(1, 1, 0.0)
cell.set(0, 0, close)
pair() => [array.new<int>(bar_index + 1, 0), close]
[made, price] = pair()
grownBefore() => na(grown[1]) ? -1 : array.size(grown[1])
lateBefore() => na(late[1]) ? -1 : (late[1]).last()
otherBefore() => na(other[1]) ? -1 : (other[1]).last()
cellBefore() => na(cell[1]) ? -1.0 : (cell[1]).get(0, 0) + matrix.rows(cell[1])
madeBefore() => na(made[1]) ? -1 : array.size(made[1])
grownRead = grownBefore()
lateRead = lateBefore()
otherRead = otherBefore()
cellRead = cellBefore()
madeRead = madeBefore()
late.push(bar_index)
other := array.from(bar_index)
""", {
        "grownRead": [-1, 1, 2, 3, 4],
        # The element added after the call is there at the end of the bar.
        "lateRead": [-1, 0, 1, 2, 3],
        # Another array after the call is not the one the call saw
        # (docs/reference/known-codegen-quirks.md, 18).
        "otherRead": [-1, 100, 0, 1, 2],
        # The close before, 11, 21, 13, 50, and one row.
        "cellRead": [-1, 12, 22, 14, 51],
        "madeRead": [-1, 1, 2, 3, 4],
    }),
    "names_of_a_tuple": ("""arrays() => [array.new<int>(bar_index + 1, 0), array.new<int>(bar_index + 11, 0)]
grids() => [matrix.new<float>(1, 2, close), matrix.new<float>(3, 1, open)]
[left, right] = arrays()
[wide, tall] = grids()
leftRead = na(left[1]) ? -1 : array.size(left[1])
rightRead = na(right[1]) ? -1 : array.size(right[1])
wideRead = na(wide[1]) ? -1.0 : (wide[1]).get(0, 1) + matrix.columns(wide[1])
tallRead = na(tall[1]) ? -1.0 : (tall[1]).get(2, 0) + matrix.rows(tall[1])
""", {
        "leftRead": [-1, 1, 2, 3, 4],
        "rightRead": [-1, 11, 12, 13, 14],
        # The close before and two columns; the open before, 1 to 4, and three rows.
        "wideRead": [-1, 13, 23, 15, 52],
        "tallRead": [-1, 4, 5, 6, 7],
    }),
    # Each written call has its own history, and a bar without a call repeats
    # the call before it (docs/reference/known-codegen-quirks.md, 18): on bar 2
    # both offsets read bar 0's one element, on bar 4 bar 2's three.
    "calls_on_some_bars": ("""var xs = array.new<int>()
xs.push(bar_index)
before() => na(xs[1]) ? -1 : array.size(xs[1])
twoBefore() => na(xs[2]) ? -1 : array.size(xs[2])
dense = before()
sparse = bar_index % 2 == 0 ? before() : -9
sparseTwo = bar_index % 2 == 0 ? twoBefore() : -9
""", {
        "dense": [-1, 1, 2, 3, 4],
        "sparse": [-1, -9, 1, -9, 3],
        "sparseTwo": [-1, -9, 1, -9, 3],
    }),
    # A block's variable goes by the chart's bars, and a bar that skips the
    # block shows the value left last (docs/PUBLIC_CONTRACT.md; recorded on
    # TradingView in December 2026 for every kind of variable). So on bar 2
    # both offsets read bar 0's one element, and on bar 4 bar 2's three.
    # Counted by the block's runs, two back would be na on bar 2 and bar 0's
    # one element on bar 4.
    "tuple_in_a_block": ("""pair() => [array.new<int>(bar_index + 1, 0), close]
inside() =>
    int one = -9
    int two = -9
    if bar_index % 2 == 0
        [ys, price] = pair()
        one := na(ys[1]) ? -1 : array.size(ys[1])
        two := na(ys[2]) ? -1 : array.size(ys[2])
    [one, two]
int onChart = -9
int onChartTwo = -9
if bar_index % 2 == 0
    [xs, price] = pair()
    onChart := na(xs[1]) ? -1 : array.size(xs[1])
    onChartTwo := na(xs[2]) ? -1 : array.size(xs[2])
[inFunction, inFunctionTwo] = inside()
""", {
        "onChart": [-1, -9, 1, -9, 3],
        "onChartTwo": [-1, -9, 1, -9, 3],
        "inFunction": [-1, -9, 1, -9, 3],
        "inFunctionTwo": [-1, -9, 1, -9, 3],
    }),
    # A loop's variable has one place for each bar, with the last pass's value
    # (test_e2e_loop_local_history.py): three times the close before plus 2,
    # and three times the close before plus 2 less the open before less 2.
    "variable_of_a_loop": ("""pair(int i) => [array.from(close + i), array.from(open - i)]
inside() =>
    float total = 0.0
    for i = 0 to 2
        ys = array.from(close + i)
        total += na(ys[1]) ? 0.0 : (ys[1]).get(0)
    total
float onChart = 0.0
for i = 0 to 2
    xs = array.from(close + i)
    onChart += na(xs[1]) ? 0.0 : (xs[1]).get(0)
float ofMatrix = 0.0
for i = 0 to 2
    cells = matrix.new<float>(1, 1, close + i)
    ofMatrix += na(cells[1]) ? 0.0 : (cells[1]).get(0, 0)
float fromTuple = 0.0
for i = 0 to 2
    [up, down] = pair(i)
    fromTuple += na(up[1]) ? 0.0 : (up[1]).get(0) - (down[1]).get(0)
inFunction = inside()
""", {
        "onChart": [0, 39, 69, 45, 156],
        "ofMatrix": [0, 39, 69, 45, 156],
        "fromTuple": [0, 42, 69, 42, 150],
        "inFunction": [0, 39, 69, 45, 156],
    }),
    # A parameter reads the call before (``ahist_fn``, a2 and m1). The matrix
    # had bar_index rows then, and two columns.
    "count_of_a_parameter": ("""arrayBefore(array<int> x) => na(x[1]) ? -1 : array.size(x[1])
matrixBefore(matrix<float> x) => na(x[1]) ? -1 : matrix.rows(x[1]) + matrix.columns(x[1])
var xs = array.new<int>()
xs.push(bar_index)
grid = matrix.new<float>(bar_index + 1, 2, close)
arrayRead = arrayBefore(xs)
matrixRead = matrixBefore(grid)
""", {
        "arrayRead": [-1, 1, 2, 3, 4],
        "matrixRead": [-1, 3, 4, 5, 6],
    }),
    # ``(c ? a : b)[1]`` is the array that the choice gave on the bar before,
    # with its content of that bar, not the past of the one it gives now; in a
    # block it is the one of the block's last run (recorded on TradingView in
    # December 2026). ``made`` holds the close and ``other`` the close plus 100.
    "choice_of_two_arrays": ("""even = bar_index % 2 == 0
made = array.from(close)
other = array.from(close + 100)
var first = array.new<int>()
var second = array.from(0)
first.push(1)
second.push(2)
second.push(3)
var held = array.from(0.0)
ofParameters(array<float> x, array<float> y) =>
    chosen = (bar_index % 2 == 0 ? x : y)[1]
    na(chosen) ? -1.0 : chosen.get(0)
older = (even ? made : other)[1]
olderRead = na(older) ? -1.0 : older.get(0)
sizes = (even ? first : second)[1]
sizeRead = na(sizes) ? -1 : sizes.size()
sometimes = (even ? made : na)[1]
sometimesRead = na(sometimes) ? -1.0 : sometimes.get(0)
parameterRead = ofParameters(made, other)
float blockRead = -9.0
if bar_index % 3 == 0
    inBlock = (even ? made : other)[1]
    blockRead := na(inBlock) ? -1.0 : inBlock.get(0)
replaced = (even ? held : made)[1]
replacedRead = na(replaced) ? -1.0 : replaced.get(0)
held := array.from(close + 1000)
""", {
        # The closes before: 11, 21 + 100, 13 and 50 + 100.
        "olderRead": [-1, 11, 121, 13, 150],
        # At the end of bar n ``first`` has n + 1 elements, ``second`` 2n + 3.
        "sizeRead": [-1, 1, 5, 3, 9],
        # On an odd bar the choice gave na.
        "sometimesRead": [-1, 11, -1, 13, -1],
        "parameterRead": [-1, 11, 121, 13, 150],
        # The block runs on bars 0 and 3: on bar 3 it reads bar 0's close.
        "blockRead": [-1, -9, -9, 11, -9],
        # ``held`` gets another array after the choice, which keeps the one it
        # gave: the first one on bar 0, bar 1's 21 + 1000 on bar 2.
        "replacedRead": [-1, 0, 21, 1021, 50],
    }),
    # A call's array is a new one on every bar (fixtures/array_history_tv/README.md,
    # ``ahist_fn``, c1): the close before. A matrix is chosen as an array is:
    # the close before, less than zero after an odd bar.
    "call_and_choice_of_two_matrices": ("""make(float price) => array.from(price)
up = matrix.new<float>(1, 1, close)
down = matrix.new<float>(1, 1, -close)
given = make(close)[1]
givenRead = na(given) ? -1.0 : given.get(0)
older = (bar_index % 2 == 0 ? up : down)[1]
olderRead = na(older) ? -1.0 : older.get(0, 0)
""", {
        "givenRead": [-1, 11, 21, 13, 50],
        "olderRead": [-1, 11, -21, 13, -50],
    }),
    # A ``var`` in a function, a loop or a block has the history of any other
    # variable there (recorded on TradingView in December 2026): as the last
    # call left it, on every bar or on the even ones, and in both passes of a
    # loop as the bar before left it, with two elements more for each bar.
    "var_in_a_function_and_in_a_loop": ("""counted(int value) =>
    var xs = array.new<int>()
    xs.push(value)
    na(xs[1]) ? -1 : array.size(xs[1])
cellBefore(float price) =>
    var grid = matrix.new<float>(1, 1, 0.0)
    before = na(grid[1]) ? -1.0 : (grid[1]).get(0, 0)
    grid.set(0, 0, price)
    before
everyBar = counted(bar_index)
evenBars = bar_index % 2 == 0 ? counted(bar_index) : -9
cellRead = cellBefore(close)
int inLoop = 0
for i = 0 to 1
    var seen = array.new<int>()
    seen.push(i)
    inLoop += na(seen[1]) ? -1 : array.size(seen[1])
""", {
        "everyBar": [-1, 1, 2, 3, 4],
        "evenBars": [-1, -9, 1, -9, 2],
        "cellRead": [-1, 11, 21, 13, 50],
        # Bar n reads 2n elements twice.
        "inLoop": [-2, 4, 8, 12, 16],
    }),
    # The block's own ``made`` hides the script's: one element on bar 0, three
    # on bar 2 (recorded on TradingView: a block's variable shows its last run).
    "block_that_declares_a_script_name_again": ("""made = array.from(close)
int blockRead = -9
if bar_index % 2 == 0
    made = array.new<float>(bar_index + 1, 0.0)
    blockRead := na(made[1]) ? -1 : array.size(made[1])
scriptRead = na(made[1]) ? -1.0 : (made[1]).get(0)
""", {
        "blockRead": [-1, -9, 1, -9, 3],
        "scriptRead": [-1, 11, 21, 13, 50],
    }),
    # The array of the bar before stays that array in a choice, as a function's
    # result, in a tuple and in a field (``ahist_ref``: a copy of the bar's end).
    "history_handed_on": ("""type Holder
    array<float> kept
made = array.from(close)
other = array.from(close + 100)
result() => made[1]
pair() => [made[1], 1]
arm = bar_index % 2 == 0 ? made[1] : other
armRead = na(arm) ? -1.0 : arm.get(0)
fromFunction = result()
functionRead = bar_index == 0 ? -1.0 : fromFunction.get(0)
[fromTuple, one] = pair()
tupleRead = bar_index == 0 ? -1.0 : fromTuple.get(0)
holder = Holder.new(made[1])
fieldRead = bar_index == 0 ? -1.0 : holder.kept.get(0)
""", {
        # The close before on an even bar, this bar's close plus 100 on an odd one.
        "armRead": [-1, 121, 21, 150, 50],
        "functionRead": [-1, 11, 21, 13, 50],
        "tupleRead": [-1, 11, 21, 13, 50],
        "fieldRead": [-1, 11, 21, 13, 50],
    }),
    # A function's local takes the list of the bar before in each copy, each of
    # its own kind.
    "local_in_two_kinds_of_copy": ("""older(v) =>
    past = v[1]
    na(past) ? -1 : past.size()
prices = array.from(close)
words = array.from("up", "down")
priceRead = older(prices)
wordRead = older(words)
""", {
        "priceRead": [-1, 1, 1, 1, 1],
        "wordRead": [-1, 2, 2, 2, 2],
    }),
    # A list that the function makes of such a parameter, too, whether a name or
    # a choice has the mark. Each shows the last element of the bar before.
    "list_made_in_three_kinds_of_copy": ("""older(v) =>
    made = array.from(v, v)
    past = made[1]
    na(past) ? "" : str.tostring(past.last())
chosen(v) =>
    one = array.from(v)
    two = array.from(v, v)
    past = (bar_index % 2 == 0 ? one : two)[1]
    na(past) ? "" : str.tostring(past.last())
priceRead = nz(str.tonumber(older(close)), -1)
wordRead = str.length(older(close > 20 ? "up" : "down"))
flagRead = older(close > 20) == "true" ? 1 : 0
chosenPrice = nz(str.tonumber(chosen(close)), -1)
chosenWord = str.length(chosen(close > 20 ? "up" : "down"))
""", {
        "priceRead": [-1, 11, 21, 13, 50],
        "wordRead": [0, 4, 2, 4, 2],
        "flagRead": [0, 0, 1, 0, 1],
        "chosenPrice": [-1, 11, 21, 13, 50],
        "chosenWord": [0, 4, 2, 4, 2],
    }),
    # ``(made[1])[1]`` is what ``made[1]`` was on the bar before, as the past of
    # a choice is above: the close two bars before, and na as long as there was
    # none. A block that skips a bar goes by its last run, bar 2 by bar 0's
    # (both recorded: fixtures/array_history_tv/README.md).
    "past_of_a_past": ("""made = array.from(close)
words = array.from("a", "b")
grid = matrix.new<float>(1, 1, close)
prices = map.new<string, float>()
prices.put("k", close)
typed(array<float> x) =>
    before = (x[1])[1]
    na(before) ? -1.0 : before.get(0)
untyped(x) => na((x[1])[1]) ? -1 : ((x[1])[1]).size()
older = (made[1])[1]
olderRead = na(older) ? -1.0 : older.get(0)
olderGrid = (grid[1])[1]
gridRead = na(olderGrid) ? -1.0 : olderGrid.get(0, 0)
olderPrices = (prices[1])[1]
mapRead = na(olderPrices) ? -1.0 : olderPrices.get("k")
threeBack = ((made[1])[1])[1]
threeRead = na(threeBack) ? -1.0 : threeBack.get(0)
either = (made[1])[bar_index % 2]
eitherRead = na(either) ? -1.0 : either.get(0)
typedRead = typed(made)
numbersRead = untyped(made)
textsRead = untyped(words)
float blockRead = -9.0
if bar_index % 2 == 0
    inBlock = (made[1])[1]
    blockRead := na(inBlock) ? -1.0 : inBlock.get(0)
""", {
        "olderRead": [-1, -1, 11, 21, 13],
        "gridRead": [-1, -1, 11, 21, 13],
        "mapRead": [-1, -1, 11, 21, 13],
        "threeRead": [-1, -1, -1, 11, 21],
        # The close before on an even bar, the one before that on an odd bar.
        "eitherRead": [-1, -1, 21, 21, 50],
        "typedRead": [-1, -1, 11, 21, 13],
        "numbersRead": [-1, -1, 1, 1, 1],
        "textsRead": [-1, -1, 2, 2, 2],
        "blockRead": [-1, -9, -1, -9, 21],
    }),
    # ``a[0]`` is the array itself (``ahist_zero_push``), so its past has what
    # was added later on that bar, and stays that array when ``held`` gets
    # another one.
    "past_of_the_array_itself": ("""var grown = array.new<int>()
grown.push(bar_index)
same = (grown[0])[1]
sizeRead = na(same) ? -1 : same.size()
grown.push(-1)
var held = array.from(0.0)
left = (held[0])[1]
leftRead = na(left) ? -1.0 : left.get(0)
held := array.from(close + 1000)
""", {
        "sizeRead": [-1, 2, 4, 6, 8],
        "leftRead": [-1, 0, 1011, 1021, 1013],
    }),
    # So does the past of a choice that can be na: ``grown`` ends bar n with
    # 2n + 2 elements, of which it got the last one after the choice.
    "choice_changed_later_on_its_bar": ("""even = bar_index % 2 == 0
var grown = array.new<int>()
grown.push(bar_index)
one = array.from(bar_index)
maybe = (even ? grown : na)[1]
maybeRead = na(maybe) ? -1 : maybe.size()
either = (even ? one[1] : grown)[1]
eitherRead = na(either) ? -1 : either.size()
grown.push(-1)
""", {
        # On an odd bar the choice gave na.
        "maybeRead": [-1, 2, -1, 6, -1],
        # On an even bar it gave the bar before's ``one``, which bar 0 had not.
        "eitherRead": [-1, -1, 4, 1, 8],
    }),
    # And so does the past at an offset that the script works out. It is 0 on an
    # even bar and gives ``grown`` itself, on an odd one what the bar before left.
    "past_at_an_offset_that_is_worked_out": ("""var grown = array.new<int>()
grown.push(bar_index)
int back = bar_index % 2
turned = (grown[back])[1]
turnedRead = na(turned) ? -1 : turned.size()
grown.push(-1)
""", {
        "turnedRead": [-1, 2, 2, 6, 6],
    }),
}


@pytest.mark.parametrize("name", sorted(READS))
def test_history_kept_by_functions_tuples_and_loops(name):
    body, values = READS[name]
    rows = _observe('//@version=6\nstrategy("Array history")\n' + body, list(values))
    assert rows == list(zip(*values.values(), strict=True))


# Both market entries fill at ENTRY. Only the two target closes round up:
# sig10(99999999.0078125) = 99999999.01 and sig10(100000000.0625) =
# 100000000.1. The second residual exceeds the first trade's 1/128 profit.
# Every OHLC and fill price is exactly representable on the 1/128 tick grid.
ENTRY = 99_999_999
FILL_BARS = [
    (ENTRY - 1, ENTRY - 1, ENTRY - 1, ENTRY - 1, 11),
    (ENTRY, ENTRY + 1, ENTRY - 1, ENTRY, 21),
    (ENTRY, ENTRY + 1, ENTRY - 1, ENTRY + 1 / 128, 31),
    (ENTRY, ENTRY + 1, ENTRY - 1, ENTRY, 41),
    (ENTRY - 1, ENTRY - 1, ENTRY - 1, ENTRY - 1, 51),
    (ENTRY, ENTRY + 1, ENTRY - 1, ENTRY, 61),
    (ENTRY, ENTRY + 2, ENTRY - 1, ENTRY + 1 + 1 / 16, 71),
    (ENTRY, ENTRY + 1, ENTRY - 1, ENTRY, 81),
]
FILL_SOURCE = f"""//@version=6
strategy("Sparse close fills", initial_capital={ENTRY}, pyramiding=1, margin_long=100,
     calc_on_order_fills=true, process_orders_on_close=false, commission_value=0, slippage=0)
sample(float y) =>
BODY
varip int calls = 0
var int walks = 0
calls += 1
walks += 1
held = strategy.position_size
closedCount = strategy.closedtrades
exitBar = closedCount > 0 ? strategy.closedtrades.exit_bar_index(closedCount - 1) : -1
exitPrice = closedCount > 0 ? strategy.closedtrades.exit_price(closedCount - 1) : 0.0
marginExit = closedCount > 0 and strategy.closedtrades.exit_comment(closedCount - 1) == "Margin call"
buy = bar_index == 0 or bar_index == 4
checkFill = bar_index == 2 or bar_index == 6
reached = held == 0 and (buy or checkFill or bar_index == 7)
float sampled = -9.0
float r = -9.0
if reached
    [prev, live] = sample(volume)
    sampled := live
    r := prev
if buy
    strategy.entry("L", strategy.long, qty=1)
"""


class Frame(NamedTuple):
    bar: int
    time: int
    advance: bool
    calls: int
    walks: int
    held: int
    closed: int
    exit_bar: int
    exit_price: float
    margin: bool
    reached: bool
    payload: float
    sampled: float
    result: float


def _fill_frames(body, closed_by_bar):
    fields = ["bar_index_", "bar.timestamp", "history_advances_new_bar()", "calls", "walks",
              "held", "closedCount", "exitBar", "exitPrice", "marginExit", "reached",
              "bar.volume", "sampled", "r"]
    configure = """probe.set_syminfo_metadata("qty_step", 1);
    probe.set_syminfo_pointvalue(1);
    probe.set_syminfo_mintick(1.0 / 128);"""
    rows = _observe(FILL_SOURCE.replace("BODY", body), fields, bars=FILL_BARS, configure=configure)
    why = "NOT COMPARED: close-fill callback precondition"
    assert rows and all(len(row) == len(Frame._fields) for row in rows), (why, rows)
    frames = [Frame(*row) for row in rows]
    # A carried buy can recalculate at the open. Keep that callback too:
    # both executions start from the preceding committed bar in that case.
    groups = [[r for r in frames if r.bar == i] for i in range(len(FILL_BARS))]
    assert [r for group in groups for r in group] == frames, (why, frames)
    calls = sum(map(len, closed_by_bar))
    assert [r.calls for r in frames] == list(range(1, calls + 1)), (why, frames)
    exits = [(-1, 0), (2, FILL_BARS[2][3]), (6, FILL_BARS[6][3])]
    for i, (group, counts) in enumerate(zip(groups, closed_by_bar, strict=True)):
        bar = FILL_BARS[i]
        assert len(group) == len(counts), (why, i, counts, group)
        for r, closed in zip(group, counts, strict=True):
            late = closed != counts[0]
            exit_bar, exit_price = exits[closed]
            assert (r.time, r.payload) == (START + MINUTE * i, bar[4]), (why, r)
            assert (r.walks, r.advance) == (i + 1 + int(late), not late), (why, r)
            assert r.held == (1 if i in (1, 2, 5, 6) and not late else 0), (why, r)
            assert (r.closed, r.margin, r.exit_bar, r.exit_price) == (
                closed, bool(closed), exit_bar, exit_price), (why, r)
            assert r.reached == (late or i in (0, 4, 7)), (why, r)
            assert r.sampled == (bar[4] if r.reached else -9), (why, r)
    return frames


def test_sparse_first_reach_after_close_fill():
    skip_if_no_engine_lib()
    # Each tuple lists the visible closed trades on one bar.
    closed_by_bar = expected(
        old=[(0,), (0, 0), (0, 1), (1,), (1,), (1, 1), (1, 2), (2,)],
        # Derived, not measured: a margin call found at the close
        # is recorded, but not one that comes from a rounding
        # difference alone.
        new=[(0,), (0, 0), (0,), (1,), (1,), (1, 1), (1,), (2,)],
    )

    # Exercise the actual scheduler independently of the #433 lowering,
    # including on the base where the history-bearing body cannot translate.
    control = _fill_frames("    [y, y]", closed_by_bar)
    assert [r.result for r in control] == [
        r.payload if r.reached else -9 for r in control
    ], "NOT COMPARED: scalar call payload or branch did not match"

    frames = _fill_frames("""    a = array.from(y)
    prior = na(a[1]) ? -1.0 : (a[1]).get(0)
    [prior, a.get(0)]""", closed_by_bar)
    assert [r[:-1] for r in frames] == [r[:-1] for r in control], (
        "NOT COMPARED: callback sentinels changed between bodies", frames, control)
    # Only ordinary reached closes commit a new payload. A first reach on
    # the post-close callback sees that committed seed; the next seed must
    # not see the provisional fill-bar write.
    results = []
    committed = -1
    for r in control:
        results.append(committed if r.reached else -9)
        if r.reached and r.advance:
            committed = r.payload
    assert [r.result for r in frames] == results
