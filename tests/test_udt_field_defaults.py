"""Pine v6 starts an omitted numeric field at na, unless the type gives it a value."""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


LEVEL = """type Level
    float price
    int bar
"""


def _observe(source, *names, replay=False):
    # The three lows rise, so only the first one can set a new minimum.
    driver = r"""
#include <iostream>
struct Played : GeneratedStrategy {
    void on_source_bar(const pineforge::Bar& bar) override {
        snapshot_script_state();
        GeneratedStrategy::on_source_bar(bar);
        restore_script_state();
        GeneratedStrategy::on_source_bar(bar);
    }
};
int main() {
    pineforge::Bar bars[3];
    for (int i = 0; i < 3; ++i)
        bars[i] = {100.0+i, 102.0+i, 99.0+i, 101.0+i, 10.0, 1704067200000LL+i*60000LL};
    STRATEGY script;
    script.run(bars, 3, "1", "1");
    if (!script.last_error().empty()) {
        std::cerr << script.last_error();
        return 1;
    }
    std::cout << READS;
}
"""
    driver = driver.replace("STRATEGY", "Played" if replay else "GeneratedStrategy")
    driver = driver.replace("READS", " << ' ' << ".join(f"script.{name}" for name in names))
    output = run_emitted_tu(transpile("//@version=6\n" + source), driver,
                            opt="-O0", label="object field defaults")
    return dict(zip(names, output.split(), strict=True))


@pytest.mark.parametrize("settings, fill", [("", "1"), (", process_orders_on_close = true", "0")])
def test_first_low_opens_a_short(settings, fill):
    source = f'strategy("Short at a new low"{settings})\n' + LEVEL + """\
var Level bottom = Level.new()
if na(bottom.price) or low < bottom.price
    bottom.price := low
    bottom.bar := bar_index
    strategy.entry("Short", strategy.short)
if bar_index - bottom.bar > 20
    strategy.close("Short")
firstLow = bottom.price
signalBar = bottom.bar
shortOpen = strategy.position_size < 0
fillBar = strategy.opentrades > 0 ? strategy.opentrades.entry_bar_index(0) : -1
"""
    # The first low signals on bar zero. A market order fills at the next
    # open by default, or at that first close with process_orders_on_close.
    assert _observe(source, "firstLow", "signalBar", "shortOpen", "fillBar") == {
        "firstLow": "99", "signalBar": "0", "shortOpen": "1", "fillBar": fill,
    }


@pytest.mark.parametrize("default, construction", [
    pytest.param("", "Level.new()", id="empty"),
    pytest.param("", "Level.new(1.5)", id="positional"),
    pytest.param("", "Level.new(price = 1.5)", id="named"),
    pytest.param("", "Level.new(bar = na)", id="explicit"),
    pytest.param(" = na", "Level.new()", id="default"),
    pytest.param("", "Level.new(bar = 2)\nlevel.bar := na", id="assigned"),
    # There are only three bars, so all of these are missing on each of them.
    pytest.param("", "Level.new(bar = bar_index[5])", id="an-earlier-value"),
    pytest.param("", "Level.new(bar = ta.barssince(close < 0))", id="a-built-in-call"),
    pytest.param("", "Level.new(bar = int(close / open[5]))", id="a-quotient"),
    pytest.param(
        "", "Level.new(bar = 2)\nsource = Level.new(bar = 3)\nlevel.bar := int(source.price)",
        id="a-price-of-an-object"),
    pytest.param(
        "", 'Level.new(bar = request.security(syminfo.tickerid, "60", bar_index))',
        id="a-request"),
    pytest.param(
        "", "Level.new(bar = 2)\nholes = array.new<int>(1, na)\nfor hole in holes\n"
        "    level.bar := hole", id="an-element-of-a-list"),
    pytest.param(
        "", "Level.new(bar = 2)\npair() => [bar_index[5], 7]\n[part, seven] = pair()\n"
        "level.bar := part", id="a-part-of-a-tuple"),
    pytest.param(
        "", "Level.new(bar = 2)\ntype Source\n    int at\nsource = Source.new(bar_index[5])\n"
        "level.bar := source.at", id="a-field-of-another-object"),
    pytest.param(
        "", "Level.new(bar = 2)\nlevel.bar := if close < 0\n    5",
        id="an-arm-that-is-not-there"),
    pytest.param(
        "", "Level.new(bar = 2)\nint none = na\nlevel.bar := switch\n    close > 0 => none\n"
        "    => 5", id="an-arm-that-gives-none"),
])
def test_missing_integer_survives_reads_and_stores(default, construction):
    # Each script has a single source of missingness. One constructor must
    # not cause the converter to guard the other cases in this test.
    source = 'strategy("Reading an integer field")\n' + LEVEL.rstrip() + default + f"""
missing(int n) => na(n)
barOf(Level item) => item.bar
barsOf(Level item) => [item.bar, item.bar]
Level level = {construction}
direct = na(level.bar)
int b = level.bar
copied = na(b)
argument = missing(level.bar)
returned = na(barOf(level))
[one, other] = barsOf(level)
returnedInATuple = na(one) and na(other)
levels = array.new<Level>()
levels.push(level)
int listed = levels.get(0).bar
fromAList = na(listed)
sumMissing = na(level.bar + 1)
less = level.bar < 5
equal = level.bar == 0
replacement = nz(level.bar, 5)
values = array.new<int>()
values.push(level.bar)
stored = na(values.get(0))
maximum = na(math.max(level.bar, 3))
level.bar += 1
incremented = na(level.bar)
"""
    # Pine propagates na through arithmetic and math.max. Comparisons
    # with it are false, and nz alone supplies the replacement.
    expected = {
        "direct": "1", "copied": "1", "argument": "1", "returned": "1",
        "returnedInATuple": "1", "fromAList": "1", "sumMissing": "1", "less": "0",
        "equal": "0", "replacement": "5", "stored": "1", "maximum": "1", "incremented": "1",
    }
    assert _observe(source, *expected) == expected


def test_a_float_field_is_missing_where_an_arm_gives_no_number():
    source = 'strategy("An arm for a price")\n' + LEVEL + """\
int none = na
given = Level.new(1.5)
given.price := if close > 0
    none
left = Level.new(1.5)
left.price := switch
    close < 0 => 2
fromAnArm = na(given.price)
withoutAnArm = na(left.price)
"""
    expected = {"fromAnArm": "1", "withoutAnArm": "1"}
    assert _observe(source, *expected) == expected


def test_only_omitted_fields_without_defaults_start_missing():
    source = """strategy("Field values")
type Quote
    float bid
    float ask
    int count
    bool active
    string text
    color tint
    array<float> samples
    label marker
    float step = 7.5
    int limit = 3
var Quote blank = Quote.new()
one = Quote.new(1.5)
other = Quote.new(ask = 2.5)
both = Quote.new(na, 0.0, 0)
prices = na(blank.bid) and na(blank.ask) and na(blank.count)
others = not blank.active and na(blank.text) and na(blank.tint)
handles = na(blank.samples) and na(blank.marker)
defaults = blank.step == 7.5 and blank.limit == 3
positional = one.bid == 1.5 and na(one.ask)
named = na(other.bid) and other.ask == 2.5
explicitValues = na(both.bid) and both.ask == 0.0 and both.count == 0
missingSum = na(blank.bid + 1.0)
below = low < blank.bid
zero = blank.bid == 0.0
"""
    # Pine v6 keeps false for a flag and honors explicit zeroes and defaults.
    # The program below reads each variable by its name, so none is called like a
    # function of the engine: missingSum was ``arithmetic``, which is one now.
    expected = {
        "prices": "1", "others": "1", "handles": "1", "defaults": "1", "positional": "1",
        "named": "1", "explicitValues": "1", "missingSum": "1", "below": "0", "zero": "0",
    }
    assert _observe(source, *expected) == expected


def test_construction_in_functions_requests_and_containers():
    source = 'strategy("Levels in different places")\n' + LEVEL + """\
type Holder
    Level inner
makeLevel() => Level.new(bar = 4)
readLevel() =>
    local = Level.new()
    na(local.price) and na(local.bar) ? 1 : 0
fresh = Level.new()
levels = array.new<Level>()
levels.push(fresh)
saved = levels.get(0)
duplicate = Level.copy(fresh)
absent = Holder.new()
nested = Holder.new(Level.new())
fromFunction = makeLevel()
requested = request.security(syminfo.tickerid, "1", readLevel())
inArray = na(saved.price) and na(saved.bar)
inCopy = na(duplicate.price) and na(duplicate.bar)
noObject = na(absent.inner)
inObject = na(nested.inner.price) and na(nested.inner.bar)
inFunction = na(fromFunction.price) and fromFunction.bar == 4
"""
    # Omission gives a missing handle for the outer field, but a real
    # Level with two missing numbers when the caller supplies Level.new().
    expected = {"requested": "1", "inArray": "1", "inCopy": "1",
                "noObject": "1", "inObject": "1", "inFunction": "1"}
    assert _observe(source, *expected) == expected


def test_fresh_and_kept_fields_when_a_bar_is_recalculated():
    source = 'strategy("Remember a level")\n' + LEVEL + """\
var Level kept = Level.new()
fresh = Level.new()
fresh.price := nz(fresh.price, 100.0) + 1.0
kept.price := nz(kept.price, 100.0) + 1.0
kept.bar += 1
freshPrice = fresh.price
keptPrice = kept.price
stillMissing = na(kept.bar)
"""
    # One committed increment per bar, from 100. Only the fresh price
    # starts again each bar. Adding one to a missing integer leaves it na.
    assert _observe(source, "freshPrice", "keptPrice", "stillMissing", replay=True) == {
        "freshPrice": "101", "keptPrice": "103", "stillMissing": "1",
    }


def test_varip_field_starts_missing_and_keeps_intrabar_writes():
    source = """strategy("Intrabar values")
type Counts
    int bars
    varip int ticks
var Counts counts = Counts.new()
if bar_index > 0
    counts.bars := nz(counts.bars, 10) + 1
    counts.ticks := nz(counts.ticks, 10) + 1
perBar = counts.bars
perTick = counts.ticks
"""
    # Start with a committed object. On each of the two later bars the
    # ordinary write rolls back, while the varip field keeps both increments.
    assert _observe(source, "perBar", "perTick", replay=True) == {
        "perBar": "12", "perTick": "14",
    }


def test_omitted_integer_uses_the_storage_chosen_for_the_field():
    # An integer that can hold infinity lives in a double, and so does one
    # that can be missing. The missing value must be NaN, not an integer
    # sentinel converted to a double.
    cpp = transpile("""//@version=6
strategy("Integer storage")
type Counts
    int ordinary
    int ratio
counts = Counts.new()
if bar_index > 0
    counts.ratio := math.floor(100 / (close - 10))
plot(na(counts.ordinary) and na(counts.ratio) ? 1 : 0)
""")
    # expectation corrected: na<int64_t>() -> na<double>(), because the field is left out
    # (docs/reference/known-codegen-quirks.md, 9).
    assert "double ordinary = na<double>();" in cpp
    assert "double ratio = na<double>();" in cpp
