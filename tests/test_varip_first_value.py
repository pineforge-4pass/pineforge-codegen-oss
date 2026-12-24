"""A ``varip`` gets its first value once in a run.

With ``calc_on_every_history_tick = true`` a bar of the past is calculated four
times. Before each further calculation TradingView takes every ``var`` back to
its value at the bar's open. On the first bar that is no value at all, so the
``var`` gets its first value again. A ``varip`` is never taken back: it keeps
what the calculation before put in, on the first bar like on any other.

An object goes back with the bar too, even one that a ``varip`` holds. Two kinds
stay as they are: an object made after the bar opened, which has nothing to go back
to, and one in a ``varip`` array, map or matrix. A ``var`` or ``varip`` that holds
such an object itself takes it back all the same.
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


SCRIPT = '''//@version=6
strategy("first value", calc_on_every_history_tick = true)
varip string seen = ""
{declaration}
{step}
seen += str.tostring({value}) + " "
'''
# Three bars, each calculated at its open, both extremes and its close. A second
# run of the same strategy starts afresh.
DRIVER = r'''
#include <cstdio>

int main() {
    const Bar bars[] = {
        Bar{10.0, 12.0, 9.0, 11.0, 1.0, 3600000LL},
        Bar{11.0, 13.0, 10.0, 12.0, 1.0, 7200000LL},
        Bar{12.0, 14.0, 11.0, 13.0, 1.0, 10800000LL},
    };
    GeneratedStrategy strategy;
    for (int run = 0; run < 2; ++run) {
        strategy.run(bars, 3);
        std::printf("%s|%s\n", strategy.last_error().c_str(), strategy.seen.c_str());
    }
}
'''
# Every row is recorded on TradingView.
NEVER_TAKEN_BACK = "1 2 3 4 5 6 7 8 9 10 11 12 "
TAKEN_BACK = "1 1 1 1 2 2 2 2 3 3 3 3 "
TAKEN_BACK_ONCE_IT_IS_OLD = "1 2 3 4 5 5 5 5 6 6 6 6 "

COUNTER = "type Counter\n    int n = 0\n"
KEPT = "varip array<Counter> kept = array.new<Counter>()"
COUNTERS = {
    "a varip array": (
        "varip array<int> kept = array.new<int>(1, 0)",
        "kept.set(0, kept.get(0) + 1)",
        "kept.get(0)",
        NEVER_TAKEN_BACK,
    ),
    "a var array": (
        "var array<int> kept = array.new<int>(1, 0)",
        "kept.set(0, kept.get(0) + 1)",
        "kept.get(0)",
        TAKEN_BACK,
    ),
    "a varip matrix": (
        "varip matrix<int> kept = matrix.new<int>(1, 1, 0)",
        "kept.set(0, 0, kept.get(0, 0) + 1)",
        "kept.get(0, 0)",
        NEVER_TAKEN_BACK,
    ),
    "a varip map": (
        "varip map<string, int> kept = map.new<string, int>()",
        'kept.put("k", nz(kept.get("k")) + 1)',
        'kept.get("k")',
        NEVER_TAKEN_BACK,
    ),
    "a varip number whose past is read": (
        "varip int kept = 0",
        "kept += 1",
        "kept == kept[1] ? 0 : kept",
        NEVER_TAKEN_BACK,
    ),
    "a varip number whose past is read, with a start from the bar": (
        "varip int kept = bar_index",
        "kept += 1",
        "kept == kept[1] ? 0 : kept",
        NEVER_TAKEN_BACK,
    ),
    "a varip text whose past is read": (
        'varip string kept = ""',
        'kept += "+"',
        "kept == kept[1] ? 0 : str.length(kept)",
        NEVER_TAKEN_BACK,
    ),
    "a varip object": (
        COUNTER + "varip Counter kept = Counter.new(0)",
        "kept.n += 1",
        "kept.n",
        TAKEN_BACK_ONCE_IT_IS_OLD,
    ),
    "a varip object that a var changes": (
        COUNTER + "varip Counter kept = Counter.new(0)\nvar Counter also = kept",
        "also.n += 1",
        "kept.n",
        TAKEN_BACK_ONCE_IT_IS_OLD,
    ),
    "a list in a varip object": (
        "type Holder\n    array<int> list\n"
        "varip Holder kept = Holder.new(array.new<int>(1, 0))",
        "kept.list.set(0, kept.list.get(0) + 1)",
        "kept.list.get(0)",
        TAKEN_BACK_ONCE_IT_IS_OLD,
    ),
    # The names of one array part when the bar ends, not with each calculation of it.
    # The tens are the first name's array, the ones the second's.
    "a list in a varip object that a varip array names too": (
        "type Holder\n    array<int> list\n"
        "varip Holder kept = Holder.new(array.new<int>(1, 0))\n"
        "varip array<int> also = kept.list",
        "kept.list.set(0, kept.list.get(0) + 1)",
        "10 * kept.list.get(0) + also.get(0)",
        "11 22 33 44 54 54 54 54 64 64 64 64 ",
    ),
    # Each bar's first calculation gives the varip the array of the var. The next one
    # takes the var back, and what both have written stays with the varip.
    "a var array that a varip array names too": (
        "var array<int> made = array.new<int>(1, 0)\nvarip array<int> kept = na\n"
        "varip int calls = 0",
        "calls += 1\nif calls % 4 == 1\n    kept := made\n"
        "made.set(0, made.get(0) + 1)\nkept.set(0, kept.get(0) + 1)",
        "10 * made.get(0) + kept.get(0)",
        "22 13 14 15 33 24 25 26 44 35 36 37 ",
    ),
    # Every further calculation of the first bar gives the var another object.
    "a varip that starts with the object of a var": (
        COUNTER + "var Counter made = Counter.new(0)\nvarip Counter kept = made",
        "made.n += 1",
        "kept.n",
        "1 " * 12,
    ),
    # A plain variable of the script reads the object in every calculation. That
    # does not take it back.
    "an object in a varip array, and its own list": (
        "type Counter\n    int n = 0\n    array<int> list\n" + KEPT,
        "if kept.size() == 0\n    kept.push(Counter.new(0, array.new<int>(1, 0)))\n"
        "Counter found = kept.first()\nfound.n += 1\n"
        "found.list.set(0, found.list.get(0) + 1)",
        "found.n == found.list.get(0) ? found.n : 0",
        NEVER_TAKEN_BACK,
    ),
    "an object in a varip map": (
        COUNTER + "varip map<string, Counter> kept = map.new<string, Counter>()",
        'if kept.size() == 0\n    kept.put("k", Counter.new())\n'
        'Counter found = kept.get("k")\nfound.n += 1',
        "found.n",
        NEVER_TAKEN_BACK,
    ),
    "an object in a varip matrix": (
        COUNTER + "varip matrix<Counter> kept = matrix.new<Counter>(1, 1, Counter.new())",
        "Counter found = kept.get(0, 0)\nfound.n += 1",
        "found.n",
        NEVER_TAKEN_BACK,
    ),
    # The first of the two is in a var array as well, the second in a field.
    "two objects in a varip array that a var array and a field hold too": (
        COUNTER + "    Counter next = na\n" + KEPT
        + "\nvar array<Counter> also = array.new<Counter>()",
        "if kept.size() == 0\n    kept.push(Counter.new())\n    kept.push(Counter.new())\n"
        "    Counter holder = kept.first()\n    holder.next := kept.last()\n"
        "if also.size() == 0\n    also.push(kept.first())\n"
        "Counter listed = kept.first()\nlisted.n += 1\n"
        "Counter near = kept.last()\nnear.n += 1",
        "listed.n == near.n ? listed.n : 0",
        NEVER_TAKEN_BACK,
    ),
    "an object in a varip array that a varip gives up on the second bar": (
        COUNTER + KEPT + "\nvarip Counter also = na\nvarip int calls = 0",
        "calls += 1\nif calls == 1\n    kept.push(Counter.new())\n    also := kept.first()\n"
        "if calls == 5\n    also := na\nCounter found = kept.first()\nfound.n += 1",
        "found.n",
        NEVER_TAKEN_BACK,
    ),
    "two objects in a varip array that a var and a varip hold too": (
        COUNTER + KEPT + "\nvar Counter also = na\nvarip Counter again = na",
        "if kept.size() == 0\n    kept.push(Counter.new())\n    kept.push(Counter.new())\n"
        "if na(also)\n    also := kept.first()\nif na(again)\n    again := kept.last()\n"
        "also.n += 1\nagain.n += 1",
        "also.n == again.n ? also.n : 0",
        TAKEN_BACK_ONCE_IT_IS_OLD,
    ),
    "two objects that only a field and a list of such an object hold": (
        COUNTER + "    Counter next = na\n    array<Counter> list\n" + KEPT,
        "if kept.size() == 0\n"
        "    Counter made = Counter.new(0, Counter.new(), array.new<Counter>())\n"
        "    made.list.push(Counter.new())\n    kept.push(made)\n"
        "Counter holder = kept.first()\nCounter near = holder.next\nnear.n += 1\n"
        "Counter listed = holder.list.first()\nlisted.n += 1",
        "near.n == listed.n ? near.n : 0",
        TAKEN_BACK_ONCE_IT_IS_OLD,
    ),
}


def _seen(declaration, step, value):
    """The error and the text of each run."""
    cpp = transpile(SCRIPT.format(declaration=declaration, step=step, value=value))
    return run_emitted_tu(cpp, DRIVER, opt="-O0").splitlines()


@pytest.mark.parametrize(
    "declaration, step, value, recorded", COUNTERS.values(), ids=list(COUNTERS))
def test_only_a_var_gets_its_first_value_again_on_the_first_bar(
        declaration, step, value, recorded):
    assert _seen(declaration, step, value) == [f"|{recorded}"] * 2


# Recorded on TradingView for the script's own scope: ``kept`` counts from 1 to 12, and
# in all four calculations of a bar ``kept[1]`` is the last value of the bar before.
# The function runs in every calculation, so the same holds there.
PASTS = {
    "a number": ("varip int kept = 0", "kept += 1", "nz(kept[1])"),
    "a number in a function": (
        "counted() =>\n    varip int kept = 0\n    kept += 1\n    nz(kept[1])",
        "past = counted()",
        "past",
    ),
}


@pytest.mark.parametrize("declaration, step, value", PASTS.values(), ids=list(PASTS))
def test_the_past_of_a_varip_goes_by_bars(declaration, step, value):
    assert _seen(declaration, step, value) == ["|0 0 0 0 4 4 4 4 8 8 8 8 "] * 2


# ``calls`` counts the calculations of the run, ``nth`` those of the bar.
CALCULATIONS = '''
varip int calls = 0
varip int bar = -1
varip int nth = 0
calls += 1
nth := bar == bar_index ? nth + 1 : 1
bar := bar_index'''
# Each bar's second calculation makes an object that starts at a thousand times its
# number, and every calculation adds one to the object it finds.
MADE_LATER = {
    "a varip holds it": (
        COUNTER + "varip Counter found = na",
        "if nth == 2\n    found := Counter.new(1000 * calls)",
        "0 2001 2002 2003 2004 6001 6002 6003 6004 10001 10002 10003 ",
    ),
    "a varip map holds it": (
        COUNTER + "varip map<string, Counter> kept = map.new<string, Counter>()",
        'if nth == 2\n    kept.put("k", Counter.new(1000 * calls))\n'
        'Counter found = kept.get("k")',
        "0 2001 2002 2003 2004 6001 6002 6003 6004 10001 10002 10003 ",
    ),
    # Once the holder is older than the bar, it goes back to the object it held.
    "an object that a varip holds has it in a field": (
        "type Counter\n    int n = 0\n    Counter next = na\n"
        "varip Counter holder = Counter.new(0)",
        "if nth == 2\n    holder.next := Counter.new(1000 * calls)\n"
        "Counter found = holder.next",
        "0 2001 2002 2003 2004 6001 2004 2004 2005 10001 2005 2005 ",
    ),
}


@pytest.mark.parametrize(
    "declaration, step, recorded", MADE_LATER.values(), ids=list(MADE_LATER))
def test_an_object_made_after_the_bar_opened_stays_as_it_is(declaration, step, recorded):
    step += "\nif not na(found)\n    found.n += 1"
    assert _seen(declaration + CALCULATIONS, step, "na(found) ? 0 : found.n") \
        == [f"|{recorded}"] * 2


# Two bars of the past, then two live ones. With ``calc_on_every_tick = true`` each of
# those is calculated at three prices and at its close.
LIVE_DRIVER = r'''
#include <cstdint>
#include <cstdio>

int main() {
    constexpr std::int64_t minute = 60000, start = 1893456000000;
    const Bar bars[] = {
        Bar{10.0, 10.0, 10.0, 10.0, 1.0, start},
        Bar{10.0, 10.0, 10.0, 10.0, 1.0, start + minute},
    };
    GeneratedStrategy strategy;
    bool ok = strategy.stream_begin(bars, 2, "1", "1")
        && strategy.stream_push_calculation(10.0, start + 2 * minute);
    for (int trade = 0; ok && trade < 6; ++trade) {
        const std::int64_t time = start + (2 + trade / 3) * minute + (1 + trade % 3) * 1000;
        const double price = 11.0 + trade;
        ok = strategy.stream_push_tick({time, static_cast<std::uint64_t>(trade + 1), price, 1.0})
            && strategy.stream_push_calculation(price, time);
    }
    ok = ok && strategy.stream_advance_time(start + 4 * minute) && strategy.stream_end(false);
    std::printf("%s|%s\n", strategy.last_error().c_str(), strategy.seen.c_str());
}
'''
# By the rule of the recordings above: what a bar has made stays for all its calculations.
LIVE = {
    "an object that each bar makes for a varip": (
        COUNTER + "varip Counter kept = na",
        "if barstate.isnew\n    kept := Counter.new()\nkept.n += 1",
        "kept.n",
        "1 1 1 2 3 4 1 2 3 4 ",
    ),
    # The second name comes below the change, so only the bar's next calculation has both.
    "an array that two varips name": (
        "varip array<int> kept = array.new<int>(1, 0)\nvarip array<int> also = na",
        "kept.set(0, kept.get(0) + 1)\nif barstate.isnew\n    also := kept",
        "10 * kept.get(0) + also.get(0)",
        "11 22 33 44 55 66 77 88 99 110 ",
    ),
}


@pytest.mark.parametrize("declaration, step, value, expected", LIVE.values(), ids=list(LIVE))
def test_a_live_bar_keeps_what_it_has_made(declaration, step, value, expected):
    script = SCRIPT.replace("calc_on_every_history_tick", "calc_on_every_tick")
    cpp = transpile(script.format(declaration=declaration, step=step, value=value))
    assert run_emitted_tu(cpp, LIVE_DRIVER, opt="-O0") == f"|{expected}\n"
