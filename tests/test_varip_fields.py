"""A field declared ``varip`` keeps what was written to it.

Before a further calculation of the same bar TradingView takes every ``var``
back, and with it the fields of each object that is older than the bar. A
``varip`` is never taken back (``tests/test_varip_first_value.py`` holds the
recorded rows), and neither is a field declared with that word, whatever holds
its object. The rows below follow from those rules; none is recorded itself.
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_varip_first_value import CALCULATIONS, DRIVER, SCRIPT


COUNTER = "type Counter\n    int n = 0\n    varip int ticks = 0\n"
BOTH = ("kept.n += 1\nkept.ticks += 1", "kept.ticks * 100 + kept.n")
ROWS = {
    # Three bars of four calculations. On the first bar each of them gives the
    # var a new object. After that n is 2 and 3, and ticks counts on from 1.
    "in the object of a var": (
        "calc_on_every_history_tick",
        COUNTER + "var Counter kept = Counter.new()",
        *BOTH,
        "101 101 101 101 202 302 402 502 603 703 803 903 ",
    ),
    # Bar 1 places an order, bar 2 is calculated after its fill and at its close:
    # n is 1, 2, 2, 3 and ticks 1, 2, 3, 4.
    "after a fill": (
        "calc_on_order_fills",
        COUNTER + "var Counter kept = Counter.new()\n"
        'if bar_index == 0\n    strategy.entry("L", strategy.long)',
        *BOTH,
        "101 202 302 403 ",
    ),
    # The varip keeps its first object, which is old from bar 2 on.
    "in the object of a varip": (
        "calc_on_every_history_tick",
        "type Counter\n    varip int n = 0\nvarip Counter kept = Counter.new()",
        "kept.n += 1",
        "kept.n",
        "1 2 3 4 5 6 7 8 9 10 11 12 ",
    ),
    "a list": (
        "calc_on_every_history_tick",
        "type Holder\n    varip array<int> list\n"
        "var Holder kept = Holder.new(array.new<int>(1, 0))",
        "kept.list.set(0, kept.list.get(0) + 1)",
        "kept.list.get(0)",
        "1 1 1 1 2 3 4 5 6 7 8 9 ",
    ),
    # Each bar's second calculation makes an object that starts at a thousand
    # times its number, and every calculation adds one to the object it finds.
    # On the first bar the holder is a new one each time. After that the field
    # keeps the object, and the object stays as it is: it is younger than the bar.
    "an object made after the bar opened": (
        "calc_on_every_history_tick",
        "type Counter\n    int n = 0\n    varip Counter next = na\n"
        "var Counter holder = Counter.new()" + CALCULATIONS,
        "if nth == 2\n    holder.next := Counter.new(1000 * calls)\n"
        "Counter found = holder.next\nif not na(found)\n    found.n += 1",
        "na(found) ? 0 : found.n",
        "0 2001 0 0 0 6001 6002 6003 6004 10001 10002 10003 ",
    ),
}


@pytest.mark.parametrize(
    "setting, declaration, step, value, expected", ROWS.values(), ids=list(ROWS))
def test_a_varip_field_is_never_taken_back(setting, declaration, step, value, expected):
    script = SCRIPT.replace("calc_on_every_history_tick", setting)
    cpp = transpile(script.format(declaration=declaration, step=step, value=value))
    # The second run of the same strategy starts afresh.
    assert run_emitted_tu(cpp, DRIVER, opt="-O0").splitlines() == [f"|{expected}"] * 2
