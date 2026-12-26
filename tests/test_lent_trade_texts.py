"""The names and comments of trades are read where the engine keeps them.

``codegen/lent_texts.py`` says where a script reads the lent text itself and where
it makes a string of it. These rows hold which names keep the lent text, that every
kind of place takes one, that a second walk over the trades makes no string, and
that a joined text still ends where TradingView ends it.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


_HEADER = '//@version=6\nstrategy("Names of trades", pyramiding = 100, initial_capital = 1000000)\n'
_READ = "strategy.closedtrades.entry_id(i)"
_LENT = "const auto name = closed_trade_entry_id_text(i);"
_OWN = "std::string name = closed_trade_entry_id_text(i);"


@pytest.mark.parametrize("body, declared", [
    pytest.param(f'name = {_READ}\n    if name == "L"\n        hits += 1', _LENT, id="read only"),
    pytest.param(f'string name = {_READ}\n    if name == "L"\n        hits += 1', _LENT,
                 id="read only, with its type"),
    pytest.param(f'name = {_READ}\n    if i > 1\n        name := "other"\n    if name == "L"\n        hits += 1',
                 _OWN, id="written again"),
    pytest.param(f'name = {_READ}\n    if i > 1\n        name += "!"\n    if name == "L"\n        hits += 1',
                 _OWN, id="made longer"),
    # The name of another block is another name.
    pytest.param(f'name = {_READ}\n    if i > 1\n        name = "other"\n        hits += str.length(name)\n'
                 '    if name == "L"\n        hits += 1', _LENT, id="hidden by a name inside"),
    pytest.param(f'first = {_READ}\n    name = first\n    if name == "L"\n        hits += 1',
                 "const auto name = first;", id="given on"),
    pytest.param(f'name = i > 1 ? {_READ} : strategy.closedtrades.exit_id(i)\n    if name == "L"\n        hits += 1',
                 "const auto name = ", id="one of two"),
    pytest.param(f'name = i > 1 ? {_READ} : "none"\n    if name == "L"\n        hits += 1',
                 "std::string name = ", id="or a written one"),
    pytest.param(f'name = str.upper({_READ})\n    if name == "L"\n        hits += 1',
                 "std::string name = ", id="another text of it"),
])
def test_a_name_that_is_only_read_holds_the_lent_text(body, declared):
    cpp = transpile(f"{_HEADER}hits = 0\nfor i = 0 to 9\n    {body}\nplot(hits)\n")
    assert declared in cpp


def test_who_keeps_a_text_has_a_string():
    cpp = transpile(_HEADER + '''last = strategy.closedtrades.entry_id(strategy.closedtrades - 1)
var string first = strategy.closedtrades.entry_id(0)
nameOf(int i) => strategy.closedtrades.entry_id(i)
both(int i) => [strategy.closedtrades.entry_id(i), strategy.closedtrades.profit(i)]
[name, profit] = both(0)
plot(last == last[1] and first == nameOf(0) and name == "L" ? profit : 0)
''')
    for kept in ("Series<std::string> last", "std::string first", "std::string nameOf(",
                 "std::make_tuple(std::string(closed_trade_entry_id_text("):
        assert kept in cpp, kept


_TRADES = '''if bar_index == 0
    strategy.entry("first entry of the run", strategy.long, qty = 1, comment = "a comment on the first one")
if bar_index == 1
    strategy.entry("Long", strategy.long, qty = 1)
if bar_index == 2
    strategy.close("first entry of the run", comment = "closed by its own name")
if bar_index == 3
    strategy.close_all(comment = "all the rest")
if bar_index == 4
    strategy.entry("a lot that stays open", strategy.long, qty = 1)
'''

_BARS = '''
    Bar bars[@BARS@];
    for (int i = 0; i < @BARS@; ++i) bars[i] = Bar{100.0, 101.0, 99.0, 100.0, 1.0, 60000LL * (i + 1)};
    strategy.run(bars, @BARS@);
'''

_EVERY_PLACE = _HEADER + '''type Note
    string words
    int count = 0
nameOf(int i) => strategy.closedtrades.entry_id(i)
parts(int i) => [strategy.closedtrades.entry_id(i), strategy.closedtrades.entry_comment(i)]
shout(string words) => str.upper(words) + "!"
method twice(string words) => words + words
''' + _TRADES + '''var string seen = ""
last = strategy.closedtrades.entry_id(strategy.closedtrades - 1)
if bar_index == 5
    name = strategy.closedtrades.entry_id(0)
    again = name
    either = strategy.closedtrades > 1 ? name : strategy.closedtrades.entry_comment(0)
    mixed = strategy.closedtrades > 5 ? name : "none of them"
    written = strategy.closedtrades.entry_id(1)
    written := written + "er"
    [id, note] = parts(0)
    seen := name + "|" + again + "|" + either + "|" + mixed + "|" + written + "|" + id + "|" + note
    seen += "|" + nameOf(1) + "|" + shout(strategy.closedtrades.entry_id(1)) + "|" + name.twice()
    kept = array.from(name, strategy.closedtrades.entry_id(1))
    kept.push(strategy.closedtrades.entry_comment(0))
    kept.unshift(again)
    kept.set(1, strategy.closedtrades.exit_comment(0))
    kept.insert(1, name)
    seen += "|" + kept.join(",") + "|" + str.tostring(kept.indexof(strategy.closedtrades.entry_id(1)))
    seen += kept.includes(name) ? "|has it" : "|lacks it"
    profits = map.new<string, int>()
    profits.put(strategy.closedtrades.entry_id(1), 7)
    seen += "|" + str.tostring(profits.get(strategy.closedtrades.entry_id(1)))
    held = Note.new(strategy.closedtrades.entry_id(1))
    held.words := held.words + strategy.closedtrades.entry_id(1)
    seen += "|" + held.words
    part = switch strategy.closedtrades.entry_id(0)
        "first entry" => "a part of it"
        "first entry of the run" => strategy.closedtrades.entry_comment(1)
        => "another"
    seen += "|" + part
    seen += "|" + str.format("{0} and {1}", name, strategy.closedtrades.exit_comment(1))
    seen += "|" + str.tostring(value = strategy.closedtrades.entry_id(1)) + string(strategy.closedtrades.entry_id(1))
    seen += "|" + str.tostring(str.length(name)) + "," + str.tostring(str.pos(name, "of the"))
    seen += "|" + str.substring(name, 6, 11) + "|" + str.replace(name, "first", "last")
    seen += "|" + str.replace_all(strategy.closedtrades.entry_id(1), strategy.closedtrades.entry_id(1), name)
    seen += "|" + strategy.opentrades.entry_id(0) + "|" + strategy.opentrades.entry_comment(0) + "|" + strategy.position_entry_name
    seen += "|" + last + "|" + last[2] + "|" + last[1]
    seen += str.startswith(name, "first entry of") and str.endswith(name, "of the run") ? "|both ends" : "|no end"
    seen += str.contains(name, "entry of the") and not str.contains(name, "Entry") ? "|inside" : "|outside"
    seen += na(strategy.closedtrades.entry_id(9)) and not na(name) ? "|missing" : "|there"
'''

_FIRST = "first entry of the run"
_COMMENT = "a comment on the first one"
_SEEN = "|".join([
    _FIRST, _FIRST, _FIRST, "none of them", "Longer", _FIRST, _COMMENT,
    "Long", "LONG!", _FIRST + _FIRST,
    # name, "Long" -> the comment behind them, the name in front, the second one set, the name put there.
    f"{_FIRST},{_FIRST},closed by its own name,Long,{_COMMENT}", "3", "has it", "7", "LongLong",
    # An entry without a comment shows its name.
    "Long", f"{_FIRST} and all the rest", "LongLong", "22,12", "entry", "last entry of the run", _FIRST,
    "a lot that stays open", "a lot that stays open", "a lot that stays open",
    # The last closed trade is "Long" from bar 4 on, and the first one is alone on bar 3.
    "Long", _FIRST, "Long", "both ends", "inside", "missing",
])


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_every_place_takes_a_lent_text(opt):
    driver = "#include <iostream>\nint main() {\n    GeneratedStrategy strategy;" + _BARS.replace("@BARS@", "6") + (
        "    std::cout << strategy.last_error() << strategy.seen;\n}\n")
    assert run_emitted_tu(transpile(_EVERY_PLACE), driver, opt=opt, label="places of a lent text") == _SEEN


# All texts are longer than a std::string holds in itself, so each string that is made
# asks for memory. The first walk brings the trades in and takes copies on its way. The
# last bar walks over them once more and sends no order: a loop that can end early goes
# through all trades each time.
_WALK = _HEADER + '''if bar_index < 40
    if bar_index % 4 < 2
        strategy.entry(bar_index % 2 == 0 ? "a long name of the first kind" : "a long name of the second kind",
             strategy.long, qty = 1, comment = "a comment that is not short")
    else
        strategy.close_all("closed with a comment as well")
else if bar_index < 43
    strategy.entry("a lot that stays open to the end", strategy.long, qty = 1)
int first = 0
int second = 0
int searched = 0
int chosen = 0
int standing = 0
if bar_index >= 44
    for i = 0 to strategy.closedtrades - 1
        if i == 1000
            break
        name = strategy.closedtrades.entry_id(i)
        if name == "a long name of the first kind"
            first += 1
        if name != "a long name of the first kind"
            second += 1
        if str.contains(strategy.closedtrades.exit_comment(i), "with a comment as well")
            searched += 1
        switch strategy.closedtrades.entry_comment(i)
            "a comment that is not long" => chosen += 100
            "a comment that is not short" => chosen += 1
    for i = 0 to strategy.opentrades - 1
        if strategy.opentrades.entry_id(i) == strategy.position_entry_name
            standing += 1
'''

_WALK_DRIVER = r'''
#include <cstdlib>
#include <iostream>
#include <new>

static std::size_t made = 0;
void* operator new(std::size_t size) {
    ++made;
    if (void* place = std::malloc(size ? size : 1)) return place;
    throw std::bad_alloc();
}
void operator delete(void* place) noexcept { std::free(place); }
void operator delete(void* place, std::size_t) noexcept { std::free(place); }

struct Counted : GeneratedStrategy {
    std::size_t made_by_the_last_bar = 0;
    void on_source_bar(const Bar& bar) override {
        const std::size_t before = made;
        GeneratedStrategy::on_source_bar(bar);
        made_by_the_last_bar = made - before;
    }
};

int main() {
    Counted strategy;''' + _BARS.replace("@BARS@", "46") + r'''
    std::cout << strategy.last_error() << strategy.trade_count() << " trades: " << strategy.first << " "
              << strategy.second << " " << strategy.searched << " " << strategy.chosen << " "
              << strategy.standing << ", " << strategy.made_by_the_last_bar << " strings";
}
'''


def test_a_second_walk_over_the_trades_makes_no_string():
    # Ten rounds of two entries that one order closes, and three lots that stay.
    assert run_emitted_tu(transpile(_WALK), _WALK_DRIVER, opt="-O2", label="walk over the trades") == (
        "20 trades: 10 10 20 20 3, 0 strings")


@pytest.mark.parametrize("joined", [
    'strategy.closedtrades.entry_id(0) + str.repeat("x", @MORE@)',
    'str.repeat("x", @MORE@) + strategy.closedtrades.entry_id(0)',
    'name + str.repeat("x", @MORE@)',
], ids=["in front", "behind", "a name that holds it"])
@pytest.mark.parametrize("more, told", [
    (40_960 - len(_FIRST), "40960"),
    (40_961 - len(_FIRST), "String is too long 40961, max allowed length is 40960."),
], ids=["the longest", "one more"])
def test_a_joined_text_ends_where_every_text_ends(joined, more, told):
    # The end is TradingView's (tests/test_text_end.py). A lent text counts like any other.
    cpp = transpile(_HEADER + _TRADES + f'''var int units = 0
if bar_index == 5
    name = strategy.closedtrades.entry_id(0)
    if name != ""
        units := str.length({joined.replace("@MORE@", str(more))})
''')
    driver = "#include <iostream>\nint main() {\n    GeneratedStrategy strategy;" + _BARS.replace("@BARS@", "6") + (
        "    if (strategy.last_error().empty()) std::cout << strategy.units;\n"
        "    else std::cout << strategy.last_error();\n}\n")
    assert told in run_emitted_tu(cpp, driver, opt="-O0", label="end of a joined text")
