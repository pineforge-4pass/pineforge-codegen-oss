"""A loop over closed trades goes on behind the passes that it has made.

A closed trade never changes, so a loop that depends on nothing else would make the same
passes on every bar. codegen/loop_passes.py keeps what they have left. These rows hold that
each trade is read once, that every value stays the same to the bit, what a loop compares
before it goes on, and which loops make all their passes on every bar.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests._trade_loops import WAYS, run, script


# A trade closes on every other bar. Its size is fixed: the whole equity can't pay for an entry
# whose price has risen by the next bar.
_TRADES = '''//@version=6
strategy("Sums over closed trades", initial_capital = 1000000, default_qty_type = strategy.fixed,
     default_qty_value = 1)
if bar_index % 2 == 0
    strategy.entry("L", strategy.long)
else
    strategy.close("L")
'''
_ALL = "for i = 0 to strategy.closedtrades - 1"


def _loop(line: str, header: str = _ALL, ahead: str = "") -> str:
    return (f"{ahead}float won = 0.0\nif strategy.closedtrades > 0\n    {header}\n"
            f"        {line}\n")


_SUM = _loop("won += strategy.closedtrades.profit(i)")
_BARS = r'''
#include <cstdio>
#include <vector>

std::vector<Bar> thousand_bars(double unit) {
    std::vector<Bar> bars;
    for (int k = 0; k < 1000; ++k) {
        const double price = unit * (100 + k * 37 % 23);
        bars.push_back(Bar{price, price + unit, price - unit, price, 1.0, (k + 1) * std::int64_t{3600000}});
    }
    return bars;
}
void run_on(GeneratedStrategy& strategy, const std::vector<Bar>& bars) {
    strategy.run(bars.data(), static_cast<int>(bars.size()), "60", "60");
}
'''


def test_a_sum_over_all_closed_trades_reads_each_of_them_once():
    cpp = transpile(_TRADES + "int i = bar_index\n" + _SUM + "int behind = i\n")
    read = "closed_trade_profit(i)"
    assert cpp.count(read) == 1
    printed = run_emitted_tu(
        "static long trade_reads = 0;\n" + cpp.replace(read, f"(++::trade_reads, {read})"), _BARS + r'''
int main() {
    GeneratedStrategy strategy;
    run_on(strategy, thousand_bars(1.0));
    std::printf("%s|%d trades|%ld reads|%d", strategy.last_error().c_str(), strategy.trade_count(),
                trade_reads, static_cast<int>(strategy.behind));
}
''', opt="-O0", label="a sum over closed trades")
    # A loop that reads all of them on every bar reads 249,500. The name of its counter means
    # the script's own variable again behind the loop, and that holds the last bar.
    assert printed == "|499 trades|499 reads|999"


def test_a_new_run_begins_with_the_first_pass():
    printed = run_emitted_tu(transpile(_TRADES + _SUM), _BARS + r'''
int main() {
    GeneratedStrategy twice, once;
    run_on(twice, thousand_bars(1.0));
    const double first = twice.won;
    run_on(twice, thousand_bars(3.0));
    run_on(once, thousand_bars(3.0));
    std::printf("%s|%s", first == once.won ? "the same money" : "other money",
                twice.won == once.won ? "as in a new strategy" : "not as in a new strategy");
}
''', opt="-O0", label="two runs of one strategy")
    assert printed == "other money|as in a new strategy"


@pytest.mark.parametrize("way", WAYS)
def test_a_loop_leaves_the_same_as_one_that_makes_all_its_passes(way):
    # ``python -m tests._trade_loops 2000`` draws more of them.
    found = run(script(7, 24, way), way)
    assert found.error == ""
    assert found.differences == 0, found.first_difference
    # Else there would be little to see: many loops went on, and some trades closed in two pieces.
    assert found.went_on >= 8
    assert found.closed_on_one_bar > 0
    assert found.cut_by_margin_calls > 0
    assert found.calculations >= 160


# How a loop has made the passes 0 to 4 over five closed trades, what is different when it begins
# the next time, and whether it goes on behind them.
_AGAIN = {
    "nothing": ("", "", True),
    "one more trade": ("", "now.closed = 6; now.end = 5;", True),
    # A calculation that is taken back can take a trade along.
    "one trade fewer": ("", "now.closed = 4;", False),
    "the first number": ("", "now.start = 1;", False),
    "the step": ("", "now.step = 2;", False),
    "the direction": ("", "now.down = true;", False),
    "the end lies ahead of the last pass": ("", "now.end = 3;", False),
    "a value from outside": ("", "now.outside = 2.5;", False),
    "a value from outside is missing both times": ("then.outside = NAN;", "", True),
    "the sign of the zero that the sum begins with": ("", "now.sum = -0.0;", False),
    "the text that the names begin with": ("", 'now.names = "S";', False),
    "one more trade, and the loop counts down from the same one": (
        "then.start = 4; then.end = 0; then.down = true;", "now.closed = 6;", True),
    # Such a trade reads as na or 0.
    "nothing, and a pass has read a trade that is still open": ("then.distance = 1;", "", True),
    "one more trade, which a pass has read before it closed": (
        "then.distance = 1;", "now.closed = 6;", False),
    "one more trade, and the passes read how many there are": (
        "then.distance.reset();", "now.closed = 6;", False),
    "nothing, and no pass was made": ("then.end = -1;", "", False),
    # The first pass is the last one then, and leaves no number.
    "nothing, and the step is missing": ("then.step = na<int>();", "", False),
}
_AGAIN_DRIVER = r'''
#include <cmath>
#include <cstdio>

struct TestedLoop {
    int start = 0, end = 4, step = 1;
    bool down = false;
    int closed = 5;
    double outside = 1.5, sum = 0.0;
    std::string names = "L";
    std::optional<int> distance = 0;

    bool makes(int number) const { return down ? number >= end : number <= end; }
};

bool goes_on(const TestedLoop& then, const TestedLoop& now) {
    std::any place;
    const auto begin = [&place](const TestedLoop& loop) {
        return _PFLoopPasses(place, loop.closed, loop.start, loop.step, loop.down,
                             [&loop](int number) { return loop.makes(number); },
                             std::make_tuple(loop.outside), std::make_tuple(loop.sum, loop.names));
    };
    auto passes = begin(then);
    int next = then.start;
    while (!is_na(next) && then.makes(next))
        next = is_na(then.step) ? na<int>() : next + (then.down ? -then.step : then.step);
    passes.keep(next, std::make_tuple(10.0, std::string("LL")), then.distance);
    return begin(now).holds();
}

int main() {
@ROWS@}
'''


def test_what_makes_a_loop_begin_with_its_first_pass():
    rows = "".join(f'''    {{
        TestedLoop then;
        {made}
        TestedLoop now = then;
        {begun}
        std::printf("{name}|%d\\n", goes_on(then, now));
    }}
''' for name, (made, begun, _goes_on) in _AGAIN.items())
    printed = run_emitted_tu(
        transpile(_TRADES + _SUM), _AGAIN_DRIVER.replace("@ROWS@", rows), opt="-O0",
        label="a loop that begins once more")
    assert dict(line.split("|") for line in printed.splitlines()) == {
        name: str(int(goes_on)) for name, (_made, _begun, goes_on) in _AGAIN.items()}


@pytest.mark.parametrize("lines", [
    pytest.param(_SUM, id="a sum"),
    pytest.param(_loop("won += strategy.closedtrades.profit(i)", "for i = strategy.closedtrades - 1 to 0"),
                 id="counting down"),
    pytest.param(_loop("won += strategy.closedtrades.profit(i)",
                       "for i = math.max(0, strategy.closedtrades - 20) to strategy.closedtrades - 1"),
                 id="the last twenty"),
    pytest.param(_loop("won += i > 0 ? strategy.closedtrades.profit(i - 1) : 0.0"),
                 id="the trade before"),
    pytest.param(_loop('won += strategy.closedtrades.entry_id(i) == name ? level : 0.0',
                       ahead='level = input.float(10.0)\nname = close > open ? "L" : "S"\n'),
                 id="values from outside"),
    pytest.param(_loop("for j = 0 to i\n            won += strategy.closedtrades.profit(j)"),
                 id="a loop inside"),
    pytest.param('''most(float least) =>
    float found = least
    string name = ""
    for i = 0 to strategy.closedtrades - 1
        profit = strategy.closedtrades.profit(i)
        if profit > found
            found := profit
            name := strategy.closedtrades.entry_id(i)
        else if na(profit)
            continue
    name == "" ? na : found
best = most(10.0)
''', id="in a function"),
])
def test_a_loop_that_depends_on_closed_trades_goes_on(lines):
    assert ".keep(_for_next_" in transpile(_TRADES + lines)


_PROFIT = "strategy.closedtrades.profit(i)"


@pytest.mark.parametrize("lines", [
    pytest.param(_loop(f"if won > 1000\n            break\n        won += {_PROFIT}"), id="it can end early"),
    pytest.param(_loop(f"won += {_PROFIT} * close"), id="a price"),
    pytest.param(_loop(f"won += strategy.closedtrades.exit_time(i) > time - 86400000 ? {_PROFIT} : 0.0"),
                 id="the time"),
    pytest.param(_loop(f"won += {_PROFIT} - nz(won[1])"), id="an earlier value"),
    pytest.param(_loop(f"won += {_PROFIT} * math.random()"), id="a random number"),
    pytest.param(_loop(f"won += {_PROFIT} / strategy.equity"), id="the running strategy"),
    pytest.param(_loop(f"won += {_PROFIT} - strategy.opentrades.profit(0)"), id="an open trade"),
    pytest.param(_loop(f"won += half({_PROFIT})", ahead="half(float x) => x / 2\n"),
                 id="a function of the script"),
    pytest.param(_loop(f"won += {_PROFIT} * weights.get(i % 2)", ahead="weights = array.from(1.0, 2.0)\n"),
                 id="an array that it reads"),
    pytest.param(_loop(f"profits.push({_PROFIT})", ahead="var profits = array.new<float>()\n"),
                 id="an array that it fills"),
    pytest.param(_loop(f"tally.won += {_PROFIT}",
                       ahead="type Tally\n    float won = 0.0\ntally = Tally.new()\n"), id="a field"),
    pytest.param(_loop(f"var float most = 0.0\n        most := math.max(most, {_PROFIT})\n        won += most"),
                 id="a variable that it keeps"),
    pytest.param(_loop("strategy.cancel(strategy.closedtrades.entry_id(i))"), id="an order"),
    pytest.param(_loop("log.info(strategy.closedtrades.entry_id(i))"), id="a line in the log"),
    pytest.param(_loop(f"won += {_PROFIT}", "for i = 0 to strategy.closedtrades - (won > 100 ? 2 : 1)"),
                 id="an end that moves with the sum"),
    pytest.param(f"last = for i = 0 to 9\n    {_PROFIT}\n", id="its value is used"),
    pytest.param('''float won = 0.0
int k = 0
while k < strategy.closedtrades
    won += strategy.closedtrades.profit(k)
    k += 1
''', id="while"),
    pytest.param(_loop("won += i"), id="it reads no trade"),
])
def test_any_other_loop_makes_all_its_passes(lines):
    cpp = transpile(_TRADES + lines)
    # The program holds nothing of what such a loop would need.
    assert [name for name in ("_for_passes_", "_for_next_", "LoopPasses", "_kept_passes", "<any>")
            if name in cpp] == []
