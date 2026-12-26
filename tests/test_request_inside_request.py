"""A request inside another request runs on the bars of the outer one.

``before() => request.security(syminfo.tickerid, "", close[1])`` asked for in
``request.security(syminfo.tickerid, "60", before())`` is the close of the hour
before: the whole expression runs there as on a chart of 60 minutes. It is
recorded on TradingView. The bars here are made up: twelve of 15 minutes from
midnight, and the k-th one closes at k.
"""

import copy
from types import SimpleNamespace

import pytest

from pineforge_codegen import transpile_full
from pineforge_codegen.codegen.security import SecurityEmitter
from pineforge_codegen.errors import CompileError
from pineforge_codegen.external_requests import RequestRef
from tests._compile import compile_cpp, run_emitted_tu
from tests._own_lines import no_own_lines

HEADER = '//@version=6\nstrategy("requests inside requests")\n'
CANDLES = "ticker.heikinashi(syminfo.tickerid)"
BEFORE = 'before() => request.security(syminfo.tickerid, "", close[1])\n'
STEPS = """steps() =>
    float s = 0.0
    for i = 1 to 3
        s := ta.cum(i)
    s
"""

COUNT = "count(array<float> v) => na(v) ? -1 : array.size(v)\n"
# The close of the bar before out of a matrix: only the script's own lines keep it.
GRID = "grid = matrix.new<float>(1, 1, close)\n"
OF_GRID = "(bar_index > 0 ? (grid[1]).get(0, 0) : 0.0)"

# What each chart bar reads.
TAPE = """
var string tape = ""
tape += (na(v) ? "na" : str.tostring(v)) + " "
if bar_index == 11
    strategy.entry("L", strategy.long, comment = tape)
"""

DRIVER = r'''
#include <iostream>
#include <vector>
int main() {
    GeneratedStrategy strategy;
    std::vector<pineforge::Bar> bars;
    for (int k = 1; k <= 12; ++k) {
        const double close = k;
        bars.push_back({close, close, close, close, 1.0, 1704067200000LL + (k - 1) * 900000LL});
    }
    strategy.run(bars.data(), 12, "15", "15");
    std::cout << strategy.last_error() << strategy.tape;
}
'''


@pytest.mark.parametrize("body, reads", [
    # The hour ends with the chart's fourth, eighth and twelfth bar.
    pytest.param(BEFORE + 'v = request.security(syminfo.tickerid, "60", before())\n',
                 "na na na na na na na 4 4 4 4 8", id="in a function"),
    pytest.param('v = request.security(syminfo.tickerid, "60",'
                 ' request.security(syminfo.tickerid, "", close[1]))\n',
                 "na na na na na na na 4 4 4 4 8", id="written in place"),
    # The inner request alone reads a part of an indicator's tuple, a variable that a line with an
    # indicator writes, and a copy from ahead of such a line. Each is the close of its bar.
    pytest.param('[middle, upper, lower] = ta.bb(close, 1, 1)\n'
                 'v = request.security(syminfo.tickerid, "60",'
                 ' request.security(syminfo.tickerid, "", middle[1]))\n',
                 "na na na na na na na 4 4 4 4 8", id="a part of an indicator's tuple"),
    pytest.param('var float kept = na\n'
                 'top = ta.highest(close, 1)\n'
                 'if top > 4\n'
                 '    kept := top\n'
                 'v = request.security(syminfo.tickerid, "60",'
                 ' request.security(syminfo.tickerid, "", kept))\n',
                 "na na na na na na na 8 8 8 8 12", id="a variable with an indicator's value"),
    pytest.param('var float level = 0.0\n'
                 'kept = level\n'
                 'level := ta.highest(close, 1)\n'
                 'v = request.security(syminfo.tickerid, "60",'
                 ' request.security(syminfo.tickerid, "", kept[1]))\n',
                 "na na na na na na na 0 0 0 0 4", id="a copy of such a variable"),
    pytest.param(BEFORE + 'v = request.security(syminfo.tickerid, "60", before(),'
                 ' lookahead = barmerge.lookahead_on)\n',
                 "na na na na 4 4 4 4 8 8 8 8", id="with lookahead"),
    # The chart keeps its own b beside it: the close of the chart bar before.
    pytest.param('b = request.security(syminfo.tickerid, timeframe.period, close[1])\n'
                 'v = request.security(syminfo.tickerid, "60", b) * 100 + b\n',
                 "na na na na na na na 407 408 409 410 811", id="in a variable"),
    # Only the chart knows whether its bar is new: in a backtest each one is. The
    # first hour has no b.
    pytest.param('b = request.security(syminfo.tickerid, "", close[1])\n'
                 'v = request.security(syminfo.tickerid, "60", nz(b, barstate.isnew ? 0 : 1))\n',
                 "na na na 0 0 0 0 4 4 4 4 8", id="in a variable beside a fact of the chart"),
    # As on a chart of half hours: a bool is false until the first hour closes at 4, and its past
    # one half hour longer.
    pytest.param('bool up = request.security(syminfo.tickerid, "60", close > 3)\n'
                 'v = request.security(syminfo.tickerid, "30", up ? 1 : 0)\n',
                 "na 0 0 1 1 1 1 1 1 1 1 1", id="in a bool"),
    pytest.param('bool up = request.security(syminfo.tickerid, "60", close > 3)\n'
                 'v = request.security(syminfo.tickerid, "30", up[1] ? 1 : 0)\n',
                 "na 0 0 0 0 1 1 1 1 1 1 1", id="in the past of a bool"),
    pytest.param('bool up = false\nif close > 1\n'
                 '    up := request.security(syminfo.tickerid, "60", close > 3)\n'
                 'v = request.security(syminfo.tickerid, "30", up ? 1 : 0)\n',
                 "na 0 0 1 1 1 1 1 1 1 1 1", id="in a bool that a line writes"),
    pytest.param('type Pair\n    float first\n'
                 'p = request.security(syminfo.tickerid, "", Pair.new(close[1]))\n'
                 'v = request.security(syminfo.tickerid, "60", p.first)\n',
                 "na na na na na na na 4 4 4 4 8", id="in a field of an object"),
    # The last hour of the first two, and the hour before it.
    pytest.param(BEFORE + 'last() => request.security(syminfo.tickerid, "60", before())\n'
                 'v = request.security(syminfo.tickerid, "120", last())\n',
                 "na na na na na na na 4 4 4 4 4", id="inside a second one"),
    # The first of the hour's bars times ten, and how many there are.
    pytest.param('parts() =>\n'
                 '    closes = request.security_lower_tf(syminfo.tickerid, "15", close)\n'
                 '    closes.get(0) * 10 + closes.size()\n'
                 'v = request.security(syminfo.tickerid, "60", parts())\n',
                 "na na na 14 14 14 14 54 54 54 54 94", id="an array"),
    pytest.param('closes = request.security_lower_tf(syminfo.tickerid, "15", close)\n'
                 'v = request.security(syminfo.tickerid, "60", closes.get(0) * 10 + closes.size())\n',
                 "na na na 14 14 14 14 54 54 54 54 94", id="an array in a variable"),
    # A second name, by itself and out of a choice, holds the same array.
    pytest.param(COUNT + 'parts() =>\n'
                 '    closes = request.security_lower_tf(syminfo.tickerid, "15", close)\n'
                 '    again = closes\n'
                 '    third = close > 0 ? again : closes\n'
                 '    third.get(0) * 10 + count(again)\n'
                 'v = request.security(syminfo.tickerid, "60", parts())\n',
                 "na na na 14 14 14 14 54 54 54 54 94", id="an array with other names"),
    # The hours open 0, 60 and 120 minutes behind midnight, their last quarters 45 later.
    pytest.param('parts() =>\n'
                 '    openings = request.security_lower_tf(syminfo.tickerid, "15", time)\n'
                 '    latest = openings.size() > 0 ? openings.last() : int(na)\n'
                 '    [close, latest]\n'
                 '[price, quarter] = request.security(syminfo.tickerid, "60", parts())\n'
                 'v = (quarter - timestamp("UTC", 2024, 1, 1)) / 60000\n',
                 "na na na 45 45 45 45 105 105 105 105 165",
                 id="a value out of an array beside others"),
    # The last half hour closes with its hour, so the text is the close of the hour before.
    pytest.param('asks() =>\n'
                 '    [word, _] = request.security(syminfo.tickerid, "30", [str.tostring(close), 1])\n'
                 '    request.security(syminfo.tickerid, "60", str.tonumber(word[1]))\n'
                 'v = asks()\n',
                 "na na na na na na na 4 4 4 4 8", id="the past of a text out of a tuple"),
    pytest.param('float v = na\nif close > 0\n'
                 '    [word, _] = request.security(syminfo.tickerid, "30", [str.tostring(close), 1])\n'
                 '    v := request.security(syminfo.tickerid, "60", str.tonumber(word[1]))\n',
                 "na na na na na na na 4 4 4 4 8", id="the past of such a text in a block"),
    pytest.param('half() => request.security(syminfo.tickerid, "30", [str.tostring(close), 1])\n'
                 'asks() =>\n'
                 '    [word, _] = half()\n'
                 '    request.security(syminfo.tickerid, "60", str.tonumber(word[1]))\n'
                 'v = asks()\n',
                 "na na na na na na na 4 4 4 4 8", id="the past of such a text from a function"),
    # Each pass starts from the sum that the hour before left: the last adds 3.
    pytest.param(STEPS + 'inner() => request.security(syminfo.tickerid, "", steps())\n'
                 'v = request.security(syminfo.tickerid, "60", inner())\n',
                 "na na na 3 3 3 3 6 6 6 6 9", id="a loop that keeps state"),
    # Each hour closes above its open, so the close of its last half takes the open's place.
    pytest.param('reads() =>\n'
                 '    w = open\n'
                 '    for turn = 1 to 2\n'
                 '        if close > open\n'
                 '            w := request.security(syminfo.tickerid, "30", close)\n'
                 '    w\n'
                 'v = request.security(syminfo.tickerid, "60", reads())\n',
                 "na na na 4 4 4 4 8 8 8 8 12", id="in a loop of the function"),
    # The rest reads a variable of the function that asks for both. The hours add
    # 0, 4 and 8, the close of the hour before: a hundred times the sum and twice it.
    pytest.param('kept(float share) =>\n'
                 '    before = request.security(syminfo.tickerid, "", close[1])\n'
                 '    var float total = 0.0\n'
                 '    total += nz(before) * share\n'
                 '    request.security(syminfo.tickerid, "60", total)\n'
                 'v = kept(1.0) * 100 + kept(2.0)\n',
                 "na na na 0 0 0 0 408 408 408 408 1224", id="in what a function keeps"),
    # The second hour closes 4 above the first one. The third one reads that.
    pytest.param('apart() =>\n'
                 '    before = request.security(syminfo.tickerid, "", close[1])\n'
                 '    float gap = close - before\n'
                 '    request.security(syminfo.tickerid, "60", gap[1])\n'
                 'v = apart()\n',
                 "na na na na na na na na na na na 4", id="in the past of a variable"),
    pytest.param('again() =>\n'
                 '    before = request.security(syminfo.tickerid, "", close[1])\n'
                 '    before := nz(before, 1.0)\n'
                 '    request.security(syminfo.tickerid, "60", before)\n'
                 'v = again()\n',
                 "na na na 1 1 1 1 4 4 4 4 8", id="in a variable written again"),
    # The call decides what the request above asks for. The last half of each hour opens at 3, 7
    # and 11, its last quarter at 4, 8 and 12: a hundred times the sum of the first ones and the
    # sum of the others.
    pytest.param('kept(string frame) =>\n'
                 '    opened = request.security(syminfo.tickerid, frame, open)\n'
                 '    var float total = 0.0\n'
                 '    total += nz(opened)\n'
                 '    request.security(syminfo.tickerid, "60", total)\n'
                 'v = kept("30") * 100 + kept("15")\n',
                 "na na na 304 304 304 304 1012 1012 1012 1012 2124",
                 id="in what a function keeps, with the timeframe from its call"),
    pytest.param('kept(float price) =>\n'
                 '    opened = request.security(syminfo.tickerid, "30", price)\n'
                 '    var float total = 0.0\n'
                 '    total += nz(opened)\n'
                 '    request.security(syminfo.tickerid, "60", total)\n'
                 'v = kept(open)\n',
                 "na na na 3 3 3 3 10 10 10 10 21",
                 id="in what a function keeps, with the price from its call"),
    pytest.param('first(string frame) => request.security(syminfo.tickerid, frame, open)\n'
                 'kept(string frame) =>\n'
                 '    opened = first(frame)\n'
                 '    var float total = 0.0\n'
                 '    total += nz(opened)\n'
                 '    request.security(syminfo.tickerid, "60", total)\n'
                 'v = kept("30")\n',
                 "na na na 3 3 3 3 10 10 10 10 21",
                 id="in what a function keeps, from a second function"),
    pytest.param('method kept(string frame) =>\n'
                 '    opened = request.security(syminfo.tickerid, frame, open)\n'
                 '    var float total = 0.0\n'
                 '    total += nz(opened)\n'
                 '    request.security(syminfo.tickerid, "60", total)\n'
                 'half = "30"\n'
                 'v = half.kept()\n',
                 "na na na 3 3 3 3 10 10 10 10 21", id="in what a method keeps"),
    pytest.param('first(string frame) => request.security(syminfo.tickerid, frame, open)\n'
                 'float v = na\n'
                 'if close > 0\n'
                 '    opened = first("30")\n'
                 '    var float total = 0.0\n'
                 '    total += nz(opened)\n'
                 '    v := request.security(syminfo.tickerid, "60", total)\n',
                 "na na na 3 3 3 3 10 10 10 10 21", id="in what a block keeps"),
    # One more than the same open, an hour later.
    pytest.param('later(string frame) =>\n'
                 '    level = nz(request.security(syminfo.tickerid, frame, open))\n'
                 '    level := level + 1\n'
                 '    request.security(syminfo.tickerid, "60", level[1])\n'
                 'v = later("30")\n',
                 "na na na na na na na 4 4 4 4 8",
                 id="in the past of a variable, with the timeframe from the call"),
    # Each asks for what the one above it has added up. The last quarter of each half hour opens at
    # 2, 4, 6, 8, 10 and 12, which gives 2, 6, 12, 20, 30 and 42. The hours end with 6, 20 and 42.
    pytest.param('sums() =>\n'
                 '    opened = request.security(syminfo.tickerid, "15", open)\n'
                 '    var float halves = 0.0\n'
                 '    halves += nz(opened)\n'
                 '    summed = request.security(syminfo.tickerid, "30", halves)\n'
                 '    var float hours = 0.0\n'
                 '    hours += nz(summed)\n'
                 '    request.security(syminfo.tickerid, "60", hours)\n'
                 'v = sums()\n',
                 "na na na 6 6 6 6 26 26 26 26 68", id="in what a function keeps, twice"),
    pytest.param('b = request.security(syminfo.tickerid, timeframe.period, close[1])\n'
                 'frame = str.tostring(60 * math.ceil(close / 100))\n'
                 'v = request.security(syminfo.tickerid, frame, b) * 100 + b\n',
                 "na na na na na na na 407 408 409 410 811",
                 id="in a variable, inside a timeframe that only the run knows"),
    # The hours of Heikin-Ashi bars close at 2.5, 6.5 and 10.5. Inside a request of such bars
    # syminfo.tickerid is that request's own id.
    pytest.param(BEFORE + f'v = request.security({CANDLES}, "60", before())\n',
                 "na na na na na na na 2.5 2.5 2.5 2.5 6.5", id="in Heikin-Ashi bars"),
    pytest.param(f'v = request.security({CANDLES}, "60",'
                 ' request.security(ticker.standard(syminfo.tickerid), "", close[1]))\n',
                 "na na na na na na na 4 4 4 4 8", id="of plain bars in Heikin-Ashi bars"),
    pytest.param('v = request.security(syminfo.tickerid, "60",'
                 f' request.security({CANDLES}, "", close[1]))\n',
                 "na na na na na na na 2.5 2.5 2.5 2.5 6.5", id="of Heikin-Ashi bars"),
    # Each opens in the middle of the one before.
    pytest.param(f'v = request.security({CANDLES}, "",'
                 ' request.security(syminfo.tickerid, "", open))\n',
                 "1 1 1.5 2.25 3.125 4.0625 5.03125 6.015625 7.0078125 8.00390625 9.001953125"
                 " 10.0009765625", id="in Heikin-Ashi bars of the chart's timeframe"),
    pytest.param(f'v = request.security(syminfo.tickerid, "", request.security({CANDLES}, "", open))\n',
                 "1 1 1.5 2.25 3.125 4.0625 5.03125 6.015625 7.0078125 8.00390625 9.001953125"
                 " 10.0009765625", id="of Heikin-Ashi bars in the chart's own"),
    pytest.param('first() =>\n'
                 '    opens = request.security_lower_tf(syminfo.tickerid, "15", open)\n'
                 '    opens.get(0)\n'
                 f'v = request.security({CANDLES}, "60", first())\n',
                 "na na na 1 1 1 1 3.125 3.125 3.125 3.125 7.0078125",
                 id="an array in Heikin-Ashi bars"),
    pytest.param(STEPS + 'inner() => request.security(syminfo.tickerid, "", steps())\n'
                 f'v = request.security({CANDLES}, "60", inner())\n',
                 "na na na 3 3 3 3 6 6 6 6 9", id="a loop that keeps state in Heikin-Ashi bars"),
    pytest.param('type Pair\n    float first\n'
                 'p = request.security(syminfo.tickerid, "", Pair.new(close[1]))\n'
                 f'v = request.security({CANDLES}, "60", p.first)\n',
                 "na na na na na na na 2.5 2.5 2.5 2.5 6.5",
                 id="in a field of an object in Heikin-Ashi bars"),
])
def test_an_inner_request_reads_the_bars_of_the_outer_one(body, reads):
    cpp = transpile_full(HEADER + body + TAPE)["cpp"]
    assert run_emitted_tu(cpp, DRIVER, opt="-O0", label="request inside a request").split() \
        == reads.split()


# Beside the chart, which is PF:CHART, stand PF:A and PF:B. The k-th quarter of PF:A closes at
# 100 + k, its k-th hour at 200 + k and its k-th two hours at 300 + k. PF:B has quarters alone,
# which close at 500 + k.
OTHERS_DRIVER = r'''
#include <iostream>
#include <vector>
struct Chart : GeneratedStrategy {
    Chart() { syminfo_.tickerid = "PF:CHART"; }
    void hand_in(const char* symbol, const char* timeframe, int minutes, double before) {
        const auto width = minutes * 60000LL;
        std::vector<pineforge::Bar> bars;
        std::vector<std::int64_t> closes;
        for (int k = 1; k * minutes <= 180; ++k) {
            const double close = before + k;
            const auto opens = 1704067200000LL + (k - 1) * width;
            bars.push_back({close, close, close, close, 1.0, opens});
            closes.push_back(opens + width);
        }
        set_symbol_feed(symbol, timeframe, bars.data(), closes.data(), static_cast<int>(bars.size()));
    }
};
int main() {
    Chart strategy;
    strategy.hand_in("PF:A", "15", 15, 100);
    strategy.hand_in("PF:A", "60", 60, 200);
    strategy.hand_in("PF:A", "120", 120, 300);
    strategy.hand_in("PF:B", "15", 15, 500);
    std::vector<pineforge::Bar> bars;
    for (int k = 1; k <= 12; ++k) {
        const double close = k;
        bars.push_back({close, close, close, close, 1.0, 1704067200000LL + (k - 1) * 900000LL});
    }
    strategy.run(bars.data(), 12, "15", "15");
    std::cout << strategy.last_error() << strategy.tape;
}
'''


@pytest.mark.parametrize("body, reads", [
    pytest.param('v = request.security(syminfo.tickerid, "60", request.security("PF:A", "15", close))\n',
                 "na na na 104 104 104 104 108 108 108 108 112", id="another symbol"),
    pytest.param('v = request.security(syminfo.tickerid, "60", request.security("PF:A", "15", close,'
                 ' lookahead = barmerge.lookahead_on), lookahead = barmerge.lookahead_on)\n',
                 "101 101 101 101 105 105 105 105 109 109 109 109",
                 id="another symbol, both with lookahead"),
    pytest.param('b = request.security("PF:A", timeframe.period, close[1])\n'
                 'v = request.security(syminfo.tickerid, "60", b)\n',
                 "na na na na na na na 201 201 201 201 202",
                 id="another symbol in the outer timeframe, in a variable"),
    pytest.param('b = request.security("PF:A", "15", close)\n'
                 'hourly(float asked) => request.security(syminfo.tickerid, "60", asked)\n'
                 'v = hourly(b + 1)\n',
                 "na na na 105 105 105 105 109 109 109 109 113", id="another symbol in an argument"),
    # The first of the hour's bars times ten, and how many there are.
    pytest.param('closes = request.security_lower_tf("PF:A", "15", close)\n'
                 'v = request.security(syminfo.tickerid, "60", closes.get(0) * 10 + closes.size())\n',
                 "na na na 1014 1014 1014 1014 1054 1054 1054 1054 1094", id="an array of another symbol"),
    # Inside a request of PF:A syminfo.tickerid is PF:A.
    pytest.param(BEFORE + 'v = request.security("PF:A", "60", before())\n',
                 "na na na na na na na 201 201 201 201 202", id="in another symbol"),
    pytest.param('b = request.security(syminfo.tickerid, "", close[1])\n'
                 'v = request.security("PF:A", "60", b) * 100 + b\n',
                 "na na na na na na na 20107 20108 20109 20110 20211", id="in another symbol, in a variable"),
    pytest.param('v = request.security("PF:A", "60", request.security("", "15", close))\n',
                 "na na na 104 104 104 104 108 108 108 108 112", id="without a symbol in another one"),
    pytest.param('v = request.security("PF:A", "60", request.security(syminfo.main_tickerid, "15", close))\n',
                 "na na na 4 4 4 4 8 8 8 8 12", id="the chart in another symbol"),
    pytest.param('v = request.security("PF:A", "60", request.security("PF:CHART", "15", close))\n',
                 "na na na 4 4 4 4 8 8 8 8 12", id="the chart by its name in another symbol"),
    pytest.param('v = request.security("PF:A", "60", request.security("PF:B", "15", close))\n',
                 "na na na 504 504 504 504 508 508 508 508 512", id="a third symbol in another one"),
    pytest.param(STEPS + 'inner() => request.security(syminfo.tickerid, "", steps())\n'
                 'v = request.security("PF:A", "60", inner())\n',
                 "na na na 3 3 3 3 6 6 6 6 9", id="a loop that keeps state in another symbol"),
    pytest.param('[a, i] = request.security(syminfo.tickerid, "15", [close[1], bar_index])\n'
                 'v = request.security("PF:A", "60", a * 10 + i)\n',
                 "na na na 1033 1033 1033 1033 1077 1077 1077 1077 1121", id="a tuple in another symbol"),
    # Only the chart knows whether its bar is new: in a backtest each one is. The
    # first hour has no b.
    pytest.param('b = request.security(syminfo.tickerid, "", close[1])\n'
                 'v = request.security("PF:A", "60", nz(b, barstate.isnew ? 0 : 1))\n',
                 "na na na 0 0 0 0 201 201 201 201 202",
                 id="in another symbol, beside a fact of the chart"),
    pytest.param('b = request.security("PF:A", "", close[1])\n'
                 'v = request.security(syminfo.tickerid, "60", nz(b, barstate.isnew ? 0 : 1))\n',
                 "na na na 0 0 0 0 201 201 201 201 202",
                 id="another symbol beside a fact of the chart"),
    pytest.param(BEFORE + 'frame = str.tostring(60 * math.ceil(close / 100))\n'
                 'v = request.security("PF:A", frame, before())\n',
                 "na na na na na na na 201 201 201 201 202",
                 id="in another symbol and a timeframe that only the run knows"),
    pytest.param('b = request.security("PF:A", "", close[1])\n'
                 'frame = str.tostring(60 * math.ceil(close / 100))\n'
                 'v = request.security(syminfo.tickerid, frame, b)\n',
                 "na na na na na na na 201 201 201 201 202",
                 id="another symbol in a timeframe that only the run knows"),
    # The quarters that end the hours close at 104, 108 and 112, which add up to 104, 212 and 324.
    pytest.param('kept(string symbol) =>\n'
                 '    other = request.security(symbol, "15", close)\n'
                 '    var float total = 0.0\n'
                 '    total += nz(other)\n'
                 '    request.security(syminfo.tickerid, "60", total)\n'
                 'v = kept("PF:A")\n',
                 "na na na 104 104 104 104 212 212 212 212 324",
                 id="another symbol from the call, in what a function keeps"),
    # The last hour of the first two, and the hour before it.
    pytest.param(BEFORE + 'last() => request.security(syminfo.tickerid, "60", before())\n'
                 'v = request.security("PF:A", "120", last())\n',
                 "na na na na na na na 201 201 201 201 201", id="three requests in another symbol"),
    pytest.param(BEFORE + 'last() => request.security(syminfo.main_tickerid, "60", before())\n'
                 'v = request.security("PF:A", "120", last())\n',
                 "na na na na na na na 4 4 4 4 4", id="two of the chart in another symbol"),
    pytest.param(BEFORE + 'last() => request.security("PF:A", "60", before())\n'
                 'v = request.security(syminfo.tickerid, "120", last())\n',
                 "na na na na na na na 201 201 201 201 201", id="two of another symbol in the chart's"),
    # The first hour has none before it. A thousand times what the request inside gives.
    pytest.param(GRID + 'v = request.security("PF:A", "60", ' + OF_GRID
                 + ' + 1000 * nz(request.security(syminfo.tickerid, "", close[1])))\n',
                 "na na na 0 0 0 0 201201 201201 201201 201201 202202",
                 id="beside the past of a matrix, in another symbol"),
    pytest.param(GRID + 'v = request.security(syminfo.tickerid, "60", ' + OF_GRID
                 + ' + 1000 * nz(request.security("PF:A", "", close[1])))\n',
                 "na na na 0 0 0 0 201004 201004 201004 201004 202008",
                 id="another symbol beside the past of a matrix"),
])
def test_an_inner_request_reads_the_bars_of_each_symbol(body, reads):
    result = transpile_full(HEADER + body + TAPE)
    assert "PF-W3016" not in [d.code for d in result["diagnostics"]]
    assert run_emitted_tu(result["cpp"], OTHERS_DRIVER, opt="-O0",
                          label="request of another symbol inside a request").split() == reads.split()


# With dynamic_requests = false TradingView evaluates every request on its own and hands the value
# of the inner one on ("Nested requests" on its page on other timeframes and data). So the inner
# one asks for the chart's symbol and timeframe, whatever stands around it.
FIXED = HEADER.replace('")', '", dynamic_requests = false)')
# Each hour ends with the chart's fourth, eighth and twelfth bar. The bar before closes at:
BEFORE_THE_LAST = "na na na 3 3 3 3 7 7 7 7 11"
OF_THE_CHART = 'b = request.security(syminfo.tickerid, timeframe.period, close[1])\n'
# The first two hours end with the eighth bar, and so do their last hour and its last half.
INSIDE_THREE = (BEFORE + 'half() => request.security(syminfo.tickerid, "30", before())\n'
                'last() => request.security(syminfo.tickerid, "60", half())\n'
                'v = request.security(syminfo.tickerid, "120", last())\n')


@pytest.mark.parametrize("body, reads", [
    pytest.param('v = request.security(syminfo.tickerid, "60",'
                 ' request.security(syminfo.tickerid, timeframe.period, close[1]))\n',
                 BEFORE_THE_LAST, id="written in place"),
    pytest.param(BEFORE + 'v = request.security(syminfo.tickerid, "60", before())\n',
                 BEFORE_THE_LAST, id="without a timeframe, in a function"),
    pytest.param('before(string frame) => request.security(syminfo.tickerid, frame, close[1])\n'
                 'v = request.security(syminfo.tickerid, "60", before(timeframe.period))\n',
                 BEFORE_THE_LAST, id="through a parameter"),
    # The chart has 15 minutes, the request around it 60.
    pytest.param('v = request.security(syminfo.tickerid, "60", request.security(syminfo.tickerid,'
                 ' timeframe.multiplier < 30 ? timeframe.period : "30", close[1]))\n',
                 BEFORE_THE_LAST, id="through a choice"),
    pytest.param('pick = input.int(2)\n'
                 'frame = switch pick\n    1 => "30"\n    => timeframe.period\n'
                 'v = request.security(syminfo.tickerid, "60",'
                 ' request.security(syminfo.tickerid, frame, close[1]))\n',
                 BEFORE_THE_LAST, id="through a switch"),
    pytest.param('frame = input.timeframe("")\n'
                 'v = request.security(syminfo.tickerid, "60",'
                 ' request.security(syminfo.tickerid, frame, close[1]))\n',
                 BEFORE_THE_LAST, id="through an input"),
    # A timeframe of its own stays: the last half hour of each hour, and the one before it.
    pytest.param('v = request.security(syminfo.tickerid, "60",'
                 ' request.security(syminfo.tickerid, "30", close[1]))\n',
                 "na na na 2 2 2 2 6 6 6 6 10", id="with a timeframe of its own"),
    pytest.param('frame = timeframe.period\n'
                 'b = request.security(syminfo.tickerid, frame, close[1])\n'
                 'v = request.security(syminfo.tickerid, "60", b) * 100 + b\n',
                 "na na na 303 304 305 306 707 708 709 710 1111",
                 id="in a variable, beside the chart's"),
    pytest.param(BEFORE + 'last() => request.security(syminfo.tickerid, "60", before())\n'
                 'v = request.security(syminfo.tickerid, "120", last())\n',
                 "na na na na na na na 7 7 7 7 7", id="inside two"),
    pytest.param(INSIDE_THREE, "na na na na na na na 7 7 7 7 7", id="inside three"),
    # The hours have 3, 7 and 11, which the expression around it adds up, keeps and compares.
    pytest.param('added(float x) =>\n    var float total = 0.0\n    total += nz(x)\n    total\n'
                 + OF_THE_CHART + 'v = request.security(syminfo.tickerid, "60", added(b))\n',
                 "na na na 3 3 3 3 10 10 10 10 21", id="in what a function keeps"),
    pytest.param(OF_THE_CHART + 'v = request.security(syminfo.tickerid, "60", b[1] * 100 + b)\n',
                 "na na na na na na na 307 307 307 307 711", id="beside its past"),
    pytest.param(OF_THE_CHART + 'v = request.security(syminfo.tickerid, "60",'
                 ' ta.change(b) * 100 + ta.sma(close, 2))\n',
                 "na na na na na na na 406 406 406 406 410", id="in an indicator"),
    pytest.param(OF_THE_CHART + '[a, c] = request.security(syminfo.tickerid, "60", [b, close])\n'
                 'v = a * 100 + c\n',
                 "na na na 304 304 304 304 708 708 708 708 1112", id="in a tuple"),
    # The hour's close and open, added up in a loop, which the script's own lines do on its bars.
    pytest.param('pick = input.bool(true)\n'
                 'b = request.security(syminfo.tickerid,'
                 ' pick ? timeframe.period : "30", close[1])\n'
                 'both(float x) =>\n    float s = 0.0\n    for e in array.from(x, open)\n'
                 '        s += e\n    s\n'
                 'v = request.security(syminfo.tickerid, "60", nz(both(close)) + 100 * nz(b))\n',
                 "na na na 305 305 305 305 713 713 713 713 1121",
                 id="beside a function with a loop"),
    pytest.param(BEFORE + f'v = request.security({CANDLES}, "60", before())\n',
                 BEFORE_THE_LAST, id="in Heikin-Ashi bars"),
])
def test_without_dynamic_requests_an_inner_request_asks_for_the_charts_timeframe(body, reads):
    result = transpile_full(FIXED + body + TAPE)
    assert not [d.code for d in result["diagnostics"] if str(d.code).startswith("PF-W30")]
    assert run_emitted_tu(result["cpp"], DRIVER, opt="-O0",
                          label="request on the chart inside a request").split() == reads.split()


@pytest.mark.parametrize("body, reads", [
    # The close of the hour before.
    pytest.param(BEFORE + 'v = request.security(syminfo.tickerid, "60", before())\n',
                 "na na na na na na na 4 4 4 4 8", id="inside one"),
    # The close of the half hour before.
    pytest.param(INSIDE_THREE, "na na na na na na na 6 6 6 6 6", id="inside three"),
])
def test_with_dynamic_requests_written_out_it_asks_for_the_outer_timeframe(body, reads):
    cpp = transpile_full(FIXED.replace("false", "true") + body + TAPE)["cpp"]
    assert run_emitted_tu(cpp, DRIVER, opt="-O0",
                          label="request inside a request, with the word").split() == reads.split()


@pytest.mark.parametrize("body, reads", [
    pytest.param(BEFORE + 'v = request.security("PF:A", "60", before())\n',
                 BEFORE_THE_LAST, id="in another symbol"),
    # The averages of three quarters are 3, 7 and 11, and those of two of them 5 and 9.
    pytest.param('b = request.security(syminfo.tickerid, timeframe.period, ta.sma(close, 3))\n'
                 'v = request.security("PF:A", "60", ta.sma(b, 2))\n',
                 "na na na na na na na 5 5 5 5 9", id="in another symbol, in an indicator"),
    pytest.param('v = request.security("PF:A", "60", request.security("", "",'
                 ' syminfo.tickerid == "PF:CHART" and timeframe.period == "15" ? 1 : 0))\n',
                 "na na na 1 1 1 1 1 1 1 1 1", id="what the inner one knows of itself"),
    pytest.param('b = request.security("PF:A", timeframe.period, close[1])\n'
                 'v = request.security(syminfo.tickerid, "60", b)\n',
                 "na na na 103 103 103 103 107 107 107 107 111", id="another symbol"),
])
def test_without_dynamic_requests_an_inner_request_asks_for_the_charts_symbol(body, reads):
    result = transpile_full(FIXED + body + TAPE)
    assert not [d.code for d in result["diagnostics"] if str(d.code).startswith("PF-W30")]
    assert run_emitted_tu(result["cpp"], OTHERS_DRIVER, opt="-O0",
                          label="request on the chart inside another symbol's").split() \
        == reads.split()


# The chart of 15 minutes is made of bars of five minutes here, and the k-th one closes at k.
SHORT_BARS = DRIVER.replace("k <= 12", "k <= 36").replace("900000LL", "300000LL").replace(
    '12, "15", "15"', '36, "5", "15"')


@pytest.mark.parametrize("lookahead, reads", [
    pytest.param("", "na na na 112 112 112 112 1312 1312 1312 1312 2512", id="as usual"),
    pytest.param(", lookahead = barmerge.lookahead_on",
                 "112 112 112 112 1312 1312 1312 1312 2512 2512 2512 2512", id="with lookahead"),
])
def test_without_dynamic_requests_an_inner_array_has_the_bars_of_the_outer_one(lookahead, reads):
    # A hundred times the first close in the array, and how many it has, as on TradingView: all
    # twelve bars of the hour, as with dynamic requests, and with lookahead from the hour's first
    # bar on.
    cpp = transpile_full(
        FIXED + "inside() =>\n"
        '    closes = request.security_lower_tf(syminfo.tickerid, "5", close)\n'
        "    closes.size() == 0 ? 0 : closes.first() * 100 + closes.size()\n"
        f'v = request.security(syminfo.tickerid, "60", inside(){lookahead})\n' + TAPE)["cpp"]
    assert run_emitted_tu(cpp, SHORT_BARS, opt="-O0",
                          label="shorter bars inside a request").split() == reads.split()


def test_a_copied_read_belongs_to_the_nearest_request():
    # A read that is copied alone belongs to the request that it was written for. One that is
    # copied with its function belongs to the request in that copy.
    def request_of(ref, *carried):
        requests = SimpleNamespace(_pf_request_refs={id(one): one for one in carried})
        return SecurityEmitter._request_of_ref(requests, ref)

    written = RequestRef()
    read = copy.deepcopy(written)
    in_copy, read_there = copy.deepcopy((written, read))
    assert request_of(read, written, in_copy) is written
    assert request_of(copy.deepcopy(read), written, in_copy) is written
    assert request_of(read_there, written, in_copy) is in_copy
    assert request_of(copy.deepcopy(read_there), written, in_copy) is in_copy
    assert request_of(copy.deepcopy(in_copy), written, in_copy) is in_copy


@pytest.mark.parametrize("condition, stops", [("close < 0", False), ("close > 0", True)])
def test_an_inner_request_without_bars_of_the_outer_symbol_stops_where_it_is_read(condition, stops):
    # Nobody handed in half hours of PF:A.
    cpp = transpile_full(HEADER + 'v = request.security("PF:A", "60", ' + condition
                         + ' ? request.security(syminfo.tickerid, "30", close) : close)\n' + TAPE)["cpp"]
    shown = run_emitted_tu(cpp, OTHERS_DRIVER, opt="-O0", label="inner request without bars")
    if stops:
        assert ('request.security(syminfo.tickerid, "30", ...) at line 3: no data is pinned for this'
                ' request, and its value was read') in shown
    else:
        assert shown.split() == "na na na 201 201 201 201 202 202 202 202 203".split()


def _array(timeframe, ignore="true", symbol="syminfo.tickerid"):
    timeframe = f'"{timeframe}"' if isinstance(timeframe, int) else timeframe
    return (f"request.security_lower_tf({symbol}, {timeframe}, close,"
            f" ignore_invalid_timeframe = {ignore})")


# Recorded on TradingView: an array of a larger timeframe is na, for which count() gives -1.
@pytest.mark.parametrize("body, reads", [
    # The first hour ends with the fourth bar and has four quarters, but no two hours.
    pytest.param(f"parts() =>\n    a = {_array(120)}\n    b = {_array(15)}\n"
                 "    count(a) * 10 + count(b)\n"
                 'v = request.security(syminfo.tickerid, "60", parts())\n',
                 ["na"] * 3 + ["-6"] * 9, id="inside an hour"),
    # The hour's own timeframe is not larger: the array holds the hour itself.
    pytest.param(f"a = {_array('timeframe.period')}\n"
                 'v = request.security(syminfo.tickerid, "60", count(a))\n',
                 ["na"] * 3 + ["1"] * 9, id="inside an hour, from a variable"),
    pytest.param(f"a = {_array(30)}\nv = count(a)\n", ["-1"] * 12, id="on the chart"),
    pytest.param(f"a = {_array(15)}\nv = count(a)\n", ["1"] * 12, id="the chart's own timeframe"),
    pytest.param(f"ignore = input.bool(true)\na = {_array(30, 'ignore')}\nv = count(a)\n",
                 ["-1"] * 12, id="with an input"),
    pytest.param(f"v = na({_array(30)}) ? -1 : 0\n", ["-1"] * 12, id="without a name"),
    # Nobody handed in bars of this symbol. None are asked for.
    pytest.param('other = "PF:A"\n' f"a = {_array(30, symbol='other')}\nv = count(a)\n",
                 ["-1"] * 12, id="of another symbol"),
    pytest.param('frame = close > 6 ? "30" : "15"\n' f"a = {_array('frame')}\nv = count(a)\n",
                 ["1"] * 6 + ["-1"] * 6, id="a timeframe that changes"),
    pytest.param(f"type Held\n    array<float> closes\ngiven() => {_array(30)}\n"
                 f"both() => [{_array(30)}, close]\nheld = Held.new({_array(30)})\n"
                 "[part, _] = both()\n"
                 "v = count(given()) * 100 + count(held.closes) * 10 + count(part)\n",
                 ["-111"] * 12, id="handed on by a result, a field and a tuple"),
    # The array that is not na has two names and is a row of a matrix.
    pytest.param(f"a = {_array(15)}\nm = matrix.new<float>(0, 1)\nm.add_row(0, a)\n"
                 f"b = a\nb.push(0.0)\nv = m.rows() * 100 + a.size() * 10 + count({_array(30)})\n",
                 ["119"] * 12, id="beside an array with two names"),
    # One cell of 1 times the k-th close. By TradingView's reference only matrix.mult takes an array.
    pytest.param(f"a = {_array(15)}\nm = matrix.new<float>(1, 1, 1.0)\n"
                 "v = array.get(matrix.mult(m, a), 0)\n",
                 [str(k) for k in range(1, 13)], id="as the one column beside a matrix"),
])
def test_an_array_of_a_larger_timeframe_is_na_where_the_script_asks_for_that(body, reads):
    cpp = transpile_full(HEADER + COUNT + body + TAPE)["cpp"]
    assert run_emitted_tu(
        cpp, DRIVER, opt="-O0", label="array of a larger timeframe").split() == reads


@pytest.mark.parametrize("body, error", [
    pytest.param(f"a = {_array(30, 'false')}\nv = array.size(a)\n",
                 "must be finer than script timeframe", id="without asking for na"),
    # TradingView stops at the size of an array that is na. An empty one has size 0.
    pytest.param(f"a = {_array(30)}\nv = array.size(a)\n",
                 "Cannot call array methods when id of array is na.", id="the size of na"),
])
def test_an_array_of_a_larger_timeframe_stops_the_run(body, error):
    cpp = transpile_full(HEADER + body + TAPE)["cpp"]
    assert error in run_emitted_tu(cpp, DRIVER, opt="-O0", label="array of a larger timeframe")


def test_arrays_of_a_tuple_stop_the_run_with_a_warning():
    # No recording shows what a request of several arrays gives then.
    result = transpile_full(HEADER + """[a, b] = request.security_lower_tf(syminfo.tickerid, "30",
     [open, close], ignore_invalid_timeframe = true)
v = array.size(a) + array.size(b)
""" + TAPE)
    warning, = (d for d in result["diagnostics"] if d.code == "PF-W1557")
    assert warning.args == {
        "name": "request.security_lower_tf", "parameter": "ignore_invalid_timeframe"}
    assert "must be finer than script timeframe" in run_emitted_tu(
        result["cpp"], DRIVER, opt="-O0", label="tuple of arrays of a larger timeframe")


def test_an_inner_request_beside_values_of_the_chart_stays_there_with_a_warning():
    # Only the chart knows whether its bar is new. Where the outer request can't have lines
    # of its own, the call beside that stays there.
    with no_own_lines():
        result = transpile_full(HEADER + """b = request.security(syminfo.tickerid, "", close[1])
v = request.security(syminfo.tickerid, "60", nz(b, barstate.isnew ? 0 : 1))
if v > 5
    strategy.entry("L", strategy.long)
""")
    assert [d.location.line for d in result["diagnostics"] if d.code == "PF-W3016"] == [3]
    compile_cpp(result["cpp"], label="an inner request on the chart's bars")


def test_without_dynamic_requests_no_warning_names_an_inner_request_of_the_chart():
    # The chart is where TradingView evaluates it then.
    with no_own_lines():
        result = transpile_full(FIXED + """b = request.security(syminfo.tickerid, "", close[1])
v = request.security(syminfo.tickerid, "60", nz(b, barstate.isnew ? 0 : 1))
""" + TAPE)
    assert "PF-W3016" not in [d.code for d in result["diagnostics"]]


@pytest.mark.parametrize("read", ["w", "w[1]"])
def test_a_variable_that_a_loop_takes_out_of_another_request_is_refused(read):
    # TradingView gives a request in a loop one value in every pass, which the requested bar works
    # out from the variable (recorded). The evaluator has the chart's of the hour before.
    asks = 'asks() => request.security(syminfo.tickerid, "60", '
    with pytest.raises(CompileError) as refused:
        transpile_full(HEADER + f"""w = open
reads() => {read}
{asks}reads())
v = 0.0
for turn = 1 to 2
    if close > open
        w := request.security(syminfo.tickerid, "30", close)
    v := asks()
""" + TAPE)
    assert [(found.code, found.args, found.location.line, found.location.col)
            for found in refused.value.diagnostics] == [
        ("PF-E3134", {"name": "w"}, 5, len(asks) + 1)]


def test_a_variable_out_of_a_request_that_a_parameter_decides_is_the_charts_with_a_warning():
    # expectation corrected: a function -> a method whose line calls another method, because a
    # request has the value of its own bar in both now ("in what a function keeps, with the
    # timeframe from its call" and "in what a method keeps" above). A copy of such a line doesn't
    # say which method it calls.
    result = transpile_full(HEADER + """method plus(float sum, float more) => sum + more
method asked(string frame) =>
    before = request.security(syminfo.tickerid, frame, close)
    var float total = 0.0
    total := total.plus(nz(before))
    request.security(syminfo.tickerid, "60", total)
half = "30"
v = half.asked()
""" + TAPE)
    assert [(d.location.line, d.args) for d in result["diagnostics"] if d.code == "PF-W3017"] == [
        (8, {"name": "total"})]
    compile_cpp(result["cpp"], label="a variable out of another request of its function")
