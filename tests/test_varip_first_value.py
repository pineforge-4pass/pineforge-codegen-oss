"""A ``varip`` gets its first value once in a run.

With ``calc_on_every_history_tick = true`` a bar of the past is calculated four
times. Before each further calculation TradingView takes every ``var`` back to
its value at the bar's open. On the first bar that is no value at all, so the
``var`` gets its first value again. A ``varip`` is never taken back: it keeps
what the calculation before put in, on the first bar like on any other.

An object goes back with the bar too, even one that a ``varip`` holds. An object
made after the bar opened has nothing to go back to: it stays as it is.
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
    # Every further calculation of the first bar gives the var another object.
    "a varip that starts with the object of a var": (
        COUNTER + "var Counter made = Counter.new(0)\nvarip Counter kept = made",
        "made.n += 1",
        "kept.n",
        "1 " * 12,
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
