"""Replay the reported strategies and their Pine workarounds on the same bars."""

from textwrap import indent

import pytest

from tests._e2e import Build, assert_same_runs, execute_all, ok, skip_unless_e2e_env, trade_count
from tests._security_tapes import tape_feed


HEADER = """//@version=6
strategy("Scalar lowering", overlay = true, initial_capital = 10000, default_qty_type = strategy.fixed, default_qty_value = 0.1)
"""


@pytest.fixture(scope="module")
def chart(tmp_path_factory):
    engine = skip_unless_e2e_env()
    # The public ETH 15m window beginning 2025-04-01 00:00 UTC includes
    # both the daily 08:00 signal and the fixed midnight signal below.
    return engine, tape_feed(engine, tmp_path_factory.mktemp("scalar_lowering"))


def _assert_trades(runs, subject, control):
    reference = ok(runs, control)
    actual = ok(runs, subject)
    expected_count = trade_count(reference.trades["default"])
    actual_count = trade_count(actual.trades["default"])
    assert expected_count > 0, (
        f"NOT COMPARED: {control} closed {expected_count} trades, {subject} closed {actual_count}"
    )
    assert actual_count == expected_count, (
        f"NOT COMPARED: trade counts differ, {subject}={actual_count}, {control}={expected_count}"
    )
    # Compare every CSV row, including the date/time and price of both legs.
    assert_same_runs(actual, reference)


def test_compound_history_trades_match_named_series(chart, tmp_path):
    """#723: the previous comparison is from the preceding bar, even across a skip."""
    engine, feed = chart
    prefix = HEADER + "ma = ta.sma(close, 20)\n"
    orders = """if buy
    strategy.entry("Long", strategy.long)
if sell
    strategy.close("Long")
"""
    named = """below = close < ma
above = close > ma
buy = close > ma and below[1]
sell = close < ma and above[1]
"""
    cases = {
        "and": """buy = close > ma and (close < ma)[1]
sell = close < ma and (close > ma)[1]
""",
        "numeric": """buy = close > ma and (close - ma)[1] < 0
sell = close < ma and (close - ma)[1] > 0
""",
        "ternary": """buy = close > ma ? (close < ma)[1] : false
sell = close < ma ? (close > ma)[1] : false
""",
        "or": """buy = close > ma or (close > ma)[1]
sell = not buy
""",
    }
    builds = {name: Build(prefix + signals + orders) for name, signals in cases.items()}
    builds["named"] = Build(prefix + named + orders)
    builds["named_delta"] = Build(prefix + """delta = close - ma
buy = close > ma and delta[1] < 0
sell = close < ma and delta[1] > 0
""" + orders)
    builds["named_or"] = Build(prefix + """above = close > ma
buy = close > ma or above[1]
sell = not buy
""" + orders)
    runs = execute_all(engine, feed, tmp_path, builds)
    _assert_trades(runs, "and", "named")
    _assert_trades(runs, "numeric", "named_delta")
    _assert_trades(runs, "ternary", "named")
    _assert_trades(runs, "or", "named_or")


def test_both_ternary_histories_trade_like_named_series(chart, tmp_path):
    """#723: both arms read the preceding bar even when the selection flips."""
    engine, feed = chart
    prefix = HEADER + "ma = ta.sma(close, 20)\n"
    orders = """sell = not buy
if buy
    strategy.entry("Long", strategy.long)
if sell
    strategy.close("Long")
"""
    runs = execute_all(engine, feed, tmp_path, {
        "both_arms": Build(prefix + "buy = close > ma ? (close < ma)[1] : (open < ma)[1]\n" + orders),
        "named_arms": Build(prefix + """below = close < ma
obelow = open < ma
buy = close > ma ? below[1] : obelow[1]
""" + orders),
    })
    _assert_trades(runs, "both_arms", "named_arms")


def test_shadowing_selection_trades_match_bare_branches(chart, tmp_path):
    """#724: a branch-local level must reach the outer price used by the orders."""
    engine, feed = chart
    averages = "fast = ta.sma(close, 10)\nslow = ta.sma(close, 30)\n"
    orders = """if close > level
    strategy.entry("Long", strategy.long)
if close < level
    strategy.close("Long")
"""
    selections = {
        "if": """level = if fast > slow
    level = slow * 0.99
else
    level = slow * 1.01
""",
        "switch": """level = switch
    fast > slow => level = slow * 0.99
    => level = slow * 1.01
""",
    }
    builds = {}
    for name, selection in selections.items():
        for suffix, body in (("", selection), ("_control", selection.replace("level = slow", "slow"))):
            builds[name + suffix] = Build(HEADER + averages + body + orders)
            local = body.replace("fast", "f").replace("slow", "s")
            builds["pick_" + name + suffix] = Build(
                HEADER + "pick(f, s) =>\n" + indent(local, "    ") + "    level\n"
                + averages + "level = pick(fast, slow)\n" + orders
            )
    runs = execute_all(engine, feed, tmp_path, builds)
    for name in ("if", "switch", "pick_if", "pick_switch"):
        _assert_trades(runs, name, name + "_control")


def test_block_int_trades_match_inline_timestamps(chart, tmp_path):
    """#725: both wrappers and the literal must hit the entry and one-hour exit."""
    engine, feed = chart
    loop = """for i = 0 to 0
    int t0 = {value}
    if time == t0
        strategy.entry("Long", strategy.long)
    if time == t0 + 3600000
        strategy.close("Long")
"""
    calendar = ('timestamp("UTC", year(time, "UTC"), month(time, "UTC"), '
                'dayofmonth(time, "UTC"), hh, 0)')
    # Move the report's fixed instant onto the corpus feed. Both spellings
    # denote 2025-04-02 00:00 UTC, with another hour of bars for the close.
    iso = 'timestamp("2025-04-02T00:00:00Z")'
    runs = execute_all(engine, feed, tmp_path, {
        "calendar": Build(HEADER + f"day_open(int hh) =>\n    {calendar}\n"
                          + loop.format(value="day_open(8)")),
        "calendar_inline": Build(HEADER + loop.format(value=calendar.replace("hh", "8"))),
        "iso": Build(HEADER + f"start_ts() =>\n    {iso}\n" + loop.format(value="start_ts()")),
        "literal": Build(HEADER + loop.format(value="1743552000000")),
        "iso_inline": Build(HEADER + loop.format(value=iso)),
    })
    _assert_trades(runs, "calendar", "calendar_inline")
    _assert_trades(runs, "iso", "iso_inline")
    _assert_trades(runs, "literal", "iso_inline")
