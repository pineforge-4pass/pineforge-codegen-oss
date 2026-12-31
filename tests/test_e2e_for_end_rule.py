"""A loop by a fraction makes its last pass while the counter is at most 1e-10 beyond the end.

The ends below lie on the last value of the counter, short of it or behind it by a little. How many
passes that makes is worked out by the rule (``tests/_for_counter_quantities.py``), with the rounding
that the counter picks up on its way. TradingView makes as many; its own counts are kept privately.
"""

import csv
import json

import pytest

from tests._e2e import Build, chart_feed_head, execute_all, ok, skip_unless_e2e_env
from tests._for_counter_quantities import entry_bars, passes
from tests._private_fixtures import private_fixture


# Start, step and ends. Every end is named by its own digits.
LOOPS = (
    # Three tenths add up to 0.30000000000000004, so an end of 0.2999999999 is short of it by a little more
    # than 1e-10, and one of 0.29999999990001 by a little less.
    ("0.0", "0.1", """
        0.30000000001 0.30000000000001 0.2999999999999998 0.2999999999999995 0.299999999999999
        0.299999999999995 0.29999999999999 0.29999999999995 0.2999999999999 0.2999999999995
        0.299999999999 0.299999999995 0.29999999999 0.29999999998 0.299999999955 0.29999999995
        0.299999999945 0.29999999994 0.299999999935 0.29999999993 0.299999999925 0.29999999992
        0.299999999915 0.29999999991 0.299999999905 0.299999999904 0.299999999903 0.299999999901
        0.2999999999008 0.2999999999005 0.2999999999003 0.2999999999002 0.29999999990010007
        0.29999999990005 0.29999999990001 0.2999999999 0.29999999990 0.299999999899995
        0.299999999895 0.29999999989 0.29999999985
    """),
    ("1.0", "0.1", "1.29999999994 1.29999999992 1.2999999999 1.29999999988"),
    ("1000.0", "0.1", "1000.29999999994 1000.29999999992 1000.2999999999 1000.29999999988"),
    # A counter of this size is rounded to steps of about 1e-10. The three tenths give 1000000.2999999999.
    ("1000000.0", "0.1", """
        1000000.30000000001 1000000.29999999999 1000000.29999999994 1000000.29999999992
        1000000.2999999999 1000000.29999999988
    """),
    # Here the rounding alone is more than 1e-10: the counter jumps over the end.
    ("1000000000.0", "0.1", "1000000000.300000001 1000000000.299999999 1000000000.2999999"),
    ("0.0", "0.07", "0.28 0.27999999999"),
    ("0.0", "0.15", "0.6 0.59999999999"),
    ("0.0", "0.45", "1.35 1.3499999999999"),
    ("0.0", "0.142857142857", "1.0"),
    ("0.0", "0.333333333333", "1.0"),
    # Down.
    ("1.0", "0.1", "0.7 0.70000000004 0.70000000006 0.70000000008 0.70000000011"),
    # These counters are exact, and so is the distance to an end of 1e-10.
    ("-1.0", "0.25", "-1e-10 -1.0001e-10"),
    ("1.0", "0.25", "1e-10 1.0001e-10"),
)
HEADS = [(start, end, step) for start, step, ends in LOOPS for end in ends.split()]
FEED_BARS = 1443
SOURCE = """//@version=6
strategy("Loop end", initial_capital = 1000000, currency = currency.NONE)
float acc = 0.0
for x = {} to {} by {}
    acc += 1
if bar_index > 6 and bar_index % 7 == 3
    strategy.entry("L", strategy.long, qty = acc)
if bar_index > 6 and bar_index % 7 == 5
    strategy.close("L")
"""


def _name(head) -> str:
    return "{} to {} by {}".format(*head)


def _passes(head) -> int:
    return passes(*map(float, head))


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("for_end_rule")
    feed = chart_feed_head(engine, base, FEED_BARS)
    return execute_all(engine, feed, base, {_name(head): Build(SOURCE.format(*head)) for head in HEADS})


@pytest.mark.parametrize("head", HEADS, ids=_name)
def test_float_loop_end_matches_tradingview(runs, head):
    outcome = ok(runs, _name(head))
    rows = csv.DictReader(outcome.trades["default"].decode("utf-8-sig").splitlines())
    quantities = [float(row["Qty"]) for row in rows if row["Type"].startswith("Entry")]
    assert quantities == [_passes(head)] * len(entry_bars(FEED_BARS))


def test_tradingview_makes_as_many_passes():
    recorded = private_fixture("for_counter_headers/c2_end_rule_tapes.json").read_text(encoding="utf-8")
    theirs = {(row["start"], row["end"], row["step"]): row["tv_count"] for row in json.loads(recorded)["tapes"]}
    assert {head: _passes(head) for head in HEADS} == theirs
