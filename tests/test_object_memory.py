"""An object of a script's own type goes when nothing can reach it any more.

A program looks for such objects before a calculation starts, once 4,096 of them
are in use. Every script here makes more than 10,000, so it does so several times
in a run. What the script computes must stay the same: the rows compare with the
same program without the lines that free objects, which keeps all of them.
"""

import re
from pathlib import Path

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp, run_emitted_tu
from tests._private_fixtures import private_scripts


# Twice the number in use before the first look.
MOST_SLOTS = 8192
# A program that says so stops where it uses an object that was freed.
CHECKED = "#define _PF_OBJECTS_CHECKED\n"

HEAD = '''//@version=6
strategy("objects")
type Zone
    float top
    Zone next = na
var float total = 0.0
'''
# One object on every bar that nothing holds on the next one.
LOOSE = '''loose = Zone.new(open)
total += loose.top
'''

_BARS = r'''
#include <algorithm>
#include <cstdio>
#include <vector>
constexpr std::int64_t hour_ms = 3600000;
// The close stands above the open on every ``rise``-th bar only.
std::vector<Bar> hourly_bars(int count, int rise) {
    std::vector<Bar> bars;
    for (int i = 0; i < count; ++i) {
        const double close = 100.0 + i % 997;
        const double open = i % rise == 0 ? close - 1.0 : close + 1.0;
        bars.push_back(Bar{open, std::max(open, close) + 1.0, std::min(open, close) - 1.0,
                           close, 1.0, (i + 1) * hour_ms});
    }
    return bars;
}
'''
_DRIVER = _BARS + r'''
int main() {
    GeneratedStrategy strategy;
    for (const int count : {@COUNTS@}) {
        const auto bars = hourly_bars(count, 3);
@RUN@
        std::printf("%s|%.17g|%zu\n", strategy.last_error().c_str(),
                    static_cast<double>(strategy.total), strategy._pf_udt_Zone.size());
    }
}
'''
_RUN = "        strategy.run(bars.data(), count);"
# The other symbol closes higher so seldom that its last object gets old.
_RUN_WITH_ANOTHER_SYMBOL = r'''        const auto asked = hourly_bars(count, 5000);
        std::vector<std::int64_t> closes;
        for (const Bar& bar : asked) closes.push_back(bar.timestamp + hour_ms);
        strategy.set_syminfo_session("24x7");
        if (!strategy.set_symbol_facts("1", "timezone", "UTC")
                || !strategy.set_symbol_facts("1", "session", "24x7")
                || !strategy.set_symbol_feed("1", "60", asked.data(), closes.data(), count)) {
            return 1;
        }
        strategy.run(bars.data(), count, "60", "60");'''


def _run(cpp, *, counts=(20_000,), run=_RUN, opt="-O0"):
    """The error, the total and the slots of the store after each number of bars."""
    driver = _DRIVER.replace("@RUN@", run).replace("@COUNTS@", ", ".join(map(str, counts)))
    lines = run_emitted_tu(cpp, driver, opt=opt, label="objects").splitlines()
    rows = [line.rsplit("|", 2) for line in lines]
    return [(error, total, int(slots)) for error, total, slots in rows]


# What holds the objects, and how the program spells it. An object that is made on
# one bar of 7,000 is read on every bar until the next one takes its place.
HOLDERS = {
    "a list": ('''var array<Zone> stock = array.new<Zone>()
if bar_index % 7000 == 0
    stock.push(Zone.new(close))
total += stock.first().top + stock.last().top
''', "std::vector<::pfudt::pf_safe_Zone> stock"),
    "a map": ('''var map<string, Zone> stock = map.new<string, Zone>()
if bar_index % 7000 == 0
    stock.put("a", Zone.new(close))
total += stock.get("a").top
''', "PineMap<std::string, ::pfudt::pf_safe_Zone> stock"),
    "a matrix": ('''var stock = matrix.new<Zone>(2, 2, Zone.new(0.0))
if bar_index % 7000 == 0
    stock.set(1, 0, Zone.new(close))
total += stock.get(1, 0).top + stock.get(0, 1).top
''', "PineGenericMatrix<::pfudt::pf_safe_Zone> stock"),
    "a field of another object": ('''var Zone outer = Zone.new(0.0)
if bar_index % 7000 == 0
    outer.next := Zone.new(close)
total += outer.next.top
''', "::pfudt::pf_safe_Zone outer"),
    "a ring": ('''var Zone ring = na
if bar_index % 7000 == 0
    ring := Zone.new(close)
    ring.next := Zone.new(close + 1.0, ring)
total += ring.next.next.top + ring.next.top
''', "::pfudt::pf_safe_Zone ring"),
    "a past value": ('''made = Zone.new(close)
if bar_index > 3
    total += (made[3]).top
''', "Series<::pfudt::pf_safe_Zone> made"),
    "its own past value": ('''Zone held = na
held := held[1]
if bar_index % 7000 == 0
    held := Zone.new(close)
total += na(held) ? 0.0 : held.top
''', "Series<::pfudt::pf_safe_Zone> held"),
    "the past value of a list": ('''var array<Zone> stock = array.new<Zone>()
stock.push(Zone.new(close))
if stock.size() > 3
    stock.shift()
if bar_index > 5
    total += (stock[2]).get(0).top
''', "_PFCollectionHistory<decltype(stock)>"),
    "the past value of a list in a function": ('''stock = array.from(Zone.new(close))
known() => na(stock[2]) ? 0 : 1
total += known()
''', "_PFLocalArrayHistory<decltype(stock)>"),
    "a function called at two places": ('''keep(float x) =>
    var Zone held = na
    if bar_index % 7000 == 0
        held := Zone.new(x)
    held.top
total += keep(close) + keep(open)
''', "::pfudt::pf_safe_Zone held_cs1"),
    "a function in a loop": ('''keep(float x) =>
    var Zone held = na
    if bar_index % 7000 == 0
        held := Zone.new(x)
    held.top
for i = 0 to 2
    total += keep(close + i)
''', "::pfudt::pf_safe_Zone held"),
    "varip": ('''varip held = Zone.new(close)
if bar_index % 7000 == 0
    held := Zone.new(close)
total += held.top
''', "::pfudt::pf_safe_Zone held"),
    "a request for another symbol": ('''var Zone held = Zone.new(0.0)
if close > open
    held := Zone.new(close)
before = na(held[1]) ? 0.0 : (held[1]).top
asked = request.security("1", "60", held.top)
total += before + nz(asked)
if asked < 0
    strategy.entry("L", strategy.long)
''', "Series<::pfudt::pf_safe_Zone> _sec0_held"),
    "a tuple": ('''pair(float x) =>
    [Zone.new(x), x]
[made, seen] = pair(close)
var Zone held = na
if bar_index % 7000 == 0
    held := made
total += held.top + seen
''', "::pfudt::pf_safe_Zone held"),
    "a copy": ('''fresh = Zone.new(close)
var Zone held = na
if bar_index % 7000 == 0
    held := fresh.copy()
total += held.top
''', "::pfudt::pf_safe_Zone held"),
    "a list in an object": ('''type Book
    array<Zone> zones
var Book book = Book.new(array.new<Zone>())
if bar_index % 7000 == 0
    book.zones.push(Zone.new(close))
total += book.zones.get(0).top
''', "std::vector<::pfudt::pf_safe_Zone> zones"),
    "a list that an object of one bar takes over": ('''type Book
    array<Zone> zones
var array<Zone> stock = array.new<Zone>()
if bar_index % 7000 == 0
    stock.push(Zone.new(close))
book = Book.new(stock)
total += book.zones.get(0).top
''', "_PFArrayField<::pfudt::pf_safe_Zone> zones"),
    "a list in a copied object": ('''type Book
    array<Zone> zones
var Book book = Book.new(array.new<Zone>())
if bar_index % 7000 == 0
    fresh = Book.new(array.from(Zone.new(close)))
    book := fresh.copy()
total += book.zones.get(0).top
''', "_PFRetainedArrayField<::pfudt::pf_safe_Zone> zones"),
    "a slice": ('''var array<Zone> stock = array.new<Zone>()
if bar_index % 7000 == 0
    stock.push(Zone.new(close))
part = stock.slice(0, 1)
total += part.get(0).top
''', "_PFSliceArray<::pfudt::pf_safe_Zone> part"),
    "a slice that outlives its list": ('''var array<Zone> part = array.new<Zone>()
if bar_index % 7000 == 0
    stock = array.from(Zone.new(close), Zone.new(open))
    part := stock.slice(0, 1)
total += part.get(0).top
''', "_PFSliceArray<::pfudt::pf_safe_Zone> part"),
}


@pytest.mark.parametrize("body, holder", HOLDERS.values(), ids=list(HOLDERS))
def test_a_held_object_stays_and_a_loose_one_goes(body, holder):
    cpp = transpile(HEAD + LOOSE + body)
    assert holder in cpp
    run = _RUN_WITH_ANOTHER_SYMBOL if "request.security(" in body else _RUN
    [(error, total, slots)] = _run(cpp, run=run)
    assert error == ""
    assert slots <= MOST_SLOTS
    assert float(total) > 0

    from pineforge_codegen.codegen.object_memory import without_object_memory
    [(error, kept_total, made)] = _run(without_object_memory(cpp), run=run)
    assert (error, kept_total) == ("", total)
    assert made > 10_000
    [(error, checked_total, _)] = _run(CHECKED + cpp, run=run)
    assert (error, checked_total) == ("", total)


def test_a_request_frees_what_its_own_lines_made():
    # The chart and the request run the same lines, each on objects of its own.
    cpp = transpile(HEAD + '''loose = Zone.new(open)
var Zone held = na
if bar_index % 7000 == 0
    held := Zone.new(close)
asked = request.security(syminfo.tickerid, "60", loose.top + held.top, lookahead = barmerge.lookahead_on)
total += asked
''')
    own = re.search(r"decltype\(GeneratedStrategy::_pf_udt_Zone\) (_pf_value_\d+);", cpp)[1]
    run = (_RUN.replace("count", 'count, "60", "60"')
           + f'\n        std::printf("%zu|", strategy._pf_requested_now_0_->{own}.size());')
    [(first, total, _)] = _run(cpp, run=run)
    slots, error = first.split("|")
    assert error == ""
    assert int(slots) <= MOST_SLOTS
    assert float(total) > 0

    from pineforge_codegen.codegen.object_memory import without_object_memory
    [(first, kept_total, _)] = _run(without_object_memory(cpp), run=run)
    made, error = first.split("|")
    assert (error, kept_total) == ("", total)
    assert int(made) > 10_000
    [(first, checked_total, _)] = _run(CHECKED + cpp, run=run)
    assert (first.split("|")[1], checked_total) == ("", total)


def test_the_store_does_not_grow_with_the_run():
    # The same bars twice, then ten times as many, all in one handle.
    cpp = transpile(HEAD + '''var zones = array.new<Zone>()
zones.push(Zone.new(close))
if zones.size() > 10
    zones.shift()
total += zones.first().top
''')
    first, again, longer = _run(cpp, counts=(20_000, 20_000, 200_000), opt="-O2")
    assert first[0] == longer[0] == ""
    assert max(first[2], longer[2]) <= MOST_SLOTS
    assert again == first


def test_a_ring_that_nothing_holds_goes():
    cpp = transpile(HEAD + '''one = Zone.new(close)
two = Zone.new(open, one)
one.next := two
total += one.next.next.top
''')
    [(error, _, slots)] = _run(cpp)
    assert error == ""
    assert slots <= MOST_SLOTS


# What makes a look long while few objects are new: 20,000 places that hold one and
# the same object, or 20,000 objects that all stay. A value of a map counts as 16.
PLACES = 20_000
MANY_PLACES = {
    "a long list": ('''var array<Zone> stock = array.new<Zone>(20000, Zone.new(close))
total += stock.last().top
''', 1),
    "a large matrix": ('''var stock = matrix.new<Zone>(100, 200, Zone.new(close))
total += stock.get(99, 199).top
''', 1),
    "a map": ('''var Zone held = Zone.new(close)
var map<string, Zone> stock = map.new<string, Zone>()
if bar_index == 0
    for i = 1 to 1250
        stock.put(str.tostring(i), held)
total += stock.get("1250").top
''', 16),
    "a deep history": ('''var array<Zone> stock = array.new<Zone>(100, Zone.new(close))
if bar_index > 200
    total += (stock[200]).get(99).top
''', 1),
    "a long chain": ('''var Zone chain = na
if bar_index < 20000
    chain := Zone.new(close, chain)
total += chain.top
''', 1),
}


@pytest.mark.parametrize("body, weight", MANY_PLACES.values(), ids=list(MANY_PLACES))
def test_a_run_passes_no_more_places_than_it_makes_objects(body, weight):
    # The program itself counts each place where it looks for an object.
    cpp = transpile(HEAD + LOOSE + body)
    place = "    void reach(_PFHandle value) {\n"
    assert cpp.count(place) == 1
    cpp = ("static long long places_passed = 0;\n"
           + cpp.replace(place, place + "        ++places_passed;\n"))
    bars = 100_000  # each one makes an object
    run = _RUN + '\n        std::printf("%lld|", places_passed);'
    [(first, _, slots)] = _run(cpp, counts=(bars,), run=run)
    passed, error = first.split("|")
    assert error == ""
    assert PLACES <= weight * int(passed) <= bars
    # What stays, twice the places, and what was in use before the first look.
    assert slots <= 3 * PLACES + MOST_SLOTS


def test_a_script_that_keeps_nothing_uses_no_more_than_before_the_first_look():
    # 300 objects on every bar, and none of them is held on the next one.
    cpp = transpile(HEAD + '''for i = 1 to 300
    loose = Zone.new(close + i)
    total += loose.top
''')
    [(error, _, slots)] = _run(cpp, counts=(2_000,))
    assert error == ""
    assert slots <= 4096 + 300


def test_a_look_frees_what_only_calculations_that_were_taken_back_made():
    # A bar is calculated four times. A varip could hold an object of each of
    # them, so none goes before the next look.
    cpp = transpile(
        HEAD.replace('"objects"', '"objects", calc_on_every_history_tick = true')
        + LOOSE + HOLDERS["varip"][0])
    [(error, total, slots)] = _run(cpp)
    assert error == ""
    assert slots <= MOST_SLOTS
    [(error, checked_total, _)] = _run(CHECKED + cpp)
    assert (error, checked_total) == ("", total)


# A fill takes the calculation of its bar back and makes the bar's objects again.
FILLS = '''//@version=6
strategy("objects", calc_on_order_fills = true, initial_capital = 100000000)
type Zone
    float top
    Zone next = na
varip int runs = 0
runs += 1
var zones = array.new<Zone>()
zones.push(Zone.new(1.0 + bar_index % 5, Zone.new(close)))
if zones.size() > 5
    zones.shift()
if bar_index % 4 == 0 and zones.first().next.top > 0
    strategy.entry("L", strategy.long, qty = zones.first().top)
if bar_index % 4 == 2
    strategy.close("L")
'''
_FILLS_DRIVER = _BARS + r'''
int main() {
    const auto bars = hourly_bars(12000, 3);
    GeneratedStrategy strategy;
    strategy.run(bars.data(), static_cast<int>(bars.size()));
    std::printf("%s|%lld|%zu\n", strategy.last_error().c_str(),
                static_cast<long long>(strategy.runs), strategy._pf_udt_Zone.size());
    for (int i = 0; i < strategy.trade_count(); ++i) {
        const auto trade = strategy.get_trade(i);
        std::printf("%lld %lld %.17g %.17g %.17g %.17g\n",
                    static_cast<long long>(trade.entry_time),
                    static_cast<long long>(trade.exit_time),
                    trade.entry_price, trade.exit_price, trade.qty, trade.pnl);
    }
}
'''


def test_objects_made_during_a_fill_change_no_trade():
    def trades(program):
        first, *rows = run_emitted_tu(
            program, _FILLS_DRIVER, opt="-O0", label="objects and fills").splitlines()
        error, runs, slots = first.rsplit("|", 2)
        assert error == ""
        assert int(runs) > 12_000
        assert len(rows) > 2_000
        return rows, int(slots)

    cpp = transpile(FILLS)
    rows, slots = trades(cpp)
    assert slots <= MOST_SLOTS

    from pineforge_codegen.codegen.object_memory import without_object_memory
    kept_rows, made = trades(without_object_memory(cpp))
    assert kept_rows == rows
    assert made > 10_000
    assert trades(CHECKED + cpp)[0] == rows


def test_a_script_without_a_type_of_its_own_says_nothing_about_objects():
    cpp = transpile('''//@version=6
strategy("no objects")
var stock = array.new<float>()
stock.push(close)
older = bar_index > 2 ? (stock[2]).size() : 0
''')
    assert "object memory" not in cpp
    assert "_PF_OBJECTS_CHECKED" not in cpp


def test_a_holder_of_an_unknown_kind_leaves_the_program_as_it_was(monkeypatch):
    from pineforge_codegen.codegen.object_memory import _FORMS, without_object_memory
    source = HEAD + LOOSE + HOLDERS["a list"][0]
    whole = transpile(source)
    known = {name: form for name, form in _FORMS.items() if name != "std::vector"}
    monkeypatch.setattr("pineforge_codegen.codegen.object_memory._FORMS", known)
    cpp = transpile(source)
    assert cpp == without_object_memory(whole) != whole
    compile_cpp(cpp, label="a holder of an unknown kind")


def test_the_check_stops_a_program_that_forgets_a_holder():
    cpp = transpile(HEAD + LOOSE + HOLDERS["a list"][0])
    line = "    _PFReach<decltype(GeneratedStrategy::stock)>::walk(this->stock, *this);\n"
    assert cpp.count(line) == 1
    [(error, _, _)] = _run(CHECKED + cpp.replace(line, ""))
    assert "a freed object was used" in error


def test_only_the_check_asks_on_every_read_whether_an_object_was_freed():
    from pineforge_codegen.codegen.object_memory import without_object_memory
    # Every read and every write of a field goes through one of these two.
    access = re.compile(r"^    (?:const )?_PFRecord& get\(.*?^    }\n", re.MULTILINE | re.DOTALL)
    cpp = transpile(HEAD + LOOSE)
    checked = access.findall(cpp)
    assert [text.count("        check_live(value.__pf_id);\n") for text in checked] == [1, 1]
    # Without the check they are what they were when objects stayed until the end.
    left_out = re.compile(
        r"^#ifdef _PF_OBJECTS_CHECKED\n.*?^#endif\n|^ *// object memory: \w+\n",
        re.MULTILINE | re.DOTALL)
    ordinary = [left_out.sub("", text) for text in checked]
    assert ordinary == access.findall(without_object_memory(cpp))


def test_a_tuple_and_an_optional_hold_their_objects():
    # No member has these types today, so the forms run on values made here.
    from pineforge_codegen.codegen.object_memory import _FORMS
    forms = "\n".join(_FORMS[name].replace("@REACH@", "_PFReach")
                      for name in ("std::optional", "std::tuple"))
    driver = "#include <cstdio>\n#include <optional>\n#include <tuple>\n" + forms + r'''
int main() {
    using Zone = ::pfudt::pf_safe_Zone;
    using Held = std::tuple<double, std::optional<Zone>, std::string, Zone>;
    GeneratedStrategy strategy;
    auto& zones = strategy._pf_udt_Zone;
    const Held held{1.0, zones.create({}), "text", zones.create({})};
    zones.create({});
    _PFReach<Held>::walk(held, strategy);
    const std::size_t kept = zones.free_unreached();
    std::printf("%zu %zu %zu", kept, zones.used(), zones.size());
}
'''
    cpp = transpile(HEAD + LOOSE)
    # Two objects are held and the third is not; its slot waits for the next one.
    assert run_emitted_tu(cpp, driver, opt="-O0", label="tuple and optional") == "2 2 3"


def test_a_script_may_use_the_names_of_the_lines_that_free_objects():
    compile_cpp(transpile('''//@version=6
strategy("names")
type _PFReach
    float top
var _PFReach _pf_free_objects_ = _PFReach.new(close)
x = _pf_free_objects_.top
'''), label="names of a script")


def _test_data() -> list[Path]:
    return sorted(Path(__file__).parent.rglob("*.pine"))


@pytest.mark.parametrize("scripts", [_test_data, private_scripts], ids=["public", "private"])
def test_every_script_of_the_test_data_frees_its_objects(scripts):
    own_type = re.compile(r"^(?:export )?type [A-Za-z_]", re.MULTILINE)
    programs = {}
    for path in scripts():
        source = path.read_text(encoding="utf-8")
        if own_type.search(source):
            try:
                programs[path.name] = transpile(source)
            except CompileError:
                continue  # A script that is refused has no program.
    assert programs
    assert [name for name, cpp in programs.items()
            if "// object memory: begin" not in cpp] == []
