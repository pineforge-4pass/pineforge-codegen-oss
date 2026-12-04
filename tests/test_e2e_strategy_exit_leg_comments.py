"""Read strategy.exit signals from the engine's closed trades."""

from functools import cache
from itertools import pairwise

import pytest

from pineforge_codegen import transpile_full
from tests._compile import skip_if_no_engine_lib
from tests._e2e import build_strategy_library, closed_trades, engine_root


LONG = """//@version=6
strategy("Long exits", pyramiding=1)
if bar_index == 0 or bar_index == 4 or bar_index == 8
    strategy.entry("E", strategy.long, qty=1)
if bar_index == 1 or bar_index == 5
    strategy.exit("Bracket", "E", limit=105, stop=95, comment_profit="TP", comment_loss="SL")
if bar_index == 9
    strategy.exit("Trail", "E", trail_price=104, trail_offset=2, comment_trailing="TR")
"""

SHORT = """//@version=6
strategy("Short exits", pyramiding=3)
if bar_index == 0 or bar_index == 4 or bar_index == 8
    strategy.entry("E", strategy.short, qty=3)
if bar_index == 1 or bar_index == 5
    strategy.exit("Bracket", "E", limit=94, stop=106, comment="Exit"{leg})
if bar_index == 9
    strategy.exit("Trail", "E", trail_price=96, trail_offset=2, comment="Exit"{leg})
"""
SHORT_LOSS = SHORT.format(leg=', comment_loss="Short stop"')
SHORT_PLAIN = SHORT.format(leg="")


@pytest.mark.parametrize("source", [LONG, SHORT_LOSS], ids=["long", "short"])
def test_exit_leg_comments_pass_the_support_check(source):
    # measured on TradingView with owned scripts (2026-12-04)
    diagnostics = transpile_full(source)["diagnostics"]
    assert not [d.message for d in diagnostics if d.message.startswith("strategy.exit parameter ")]


@pytest.fixture(scope="module")
def library(tmp_path_factory):
    skip_if_no_engine_lib()

    @cache
    def build(source):
        work = tmp_path_factory.mktemp("exit_strategy")
        build_strategy_library(transpile_full(source)["cpp"], work)
        return work

    return build


@pytest.fixture(scope="module", params=[False, True], ids=["chart", "magnified"])
def replay(request, tmp_path_factory, library):
    feed = tmp_path_factory.mktemp("exit_comments") / "bars.csv"
    # Entries fill at 100. Only the upper bracket level is reached on bar 2
    # and only the lower on bar 6. The final rise and fall, then fall and
    # rise, activate and cross the respective long and short trailing stops.
    closes = (100, 100, 110, 100, 100, 100, 90, 100, 100, 100, 110, 100, 90, 100, 100)
    parts = 5 if request.param else 1
    rows = ["timestamp,open,high,low,close,volume"]
    for bar, (start, end) in enumerate(pairwise((100, *closes))):
        prices = [start + (end - start) * i // parts for i in range(parts + 1)]
        for i, (o, c) in enumerate(pairwise(prices)):
            time = 1704067200000 + bar * 300000 + i * (300000 // parts)
            rows.append(f"{time},{o},{max(o, c)},{min(o, c)},{c},{10 // parts}")
    feed.write_text("\n".join(rows) + "\n", encoding="utf-8")
    options = dict(input_tf="1", script_tf="5", bar_magnifier=True) if request.param else {}

    @cache
    def run(source, tick):
        trades = closed_trades(engine_root(), library(source), feed,
                               syminfo_metadata={"mintick": tick}, **options)
        assert len(trades) == 3, (
            f"NOT COMPARED: expected 3 closed trades, got {len(trades)}: {trades}")
        return trades

    return run


def test_profit_and_loss_signals(replay):
    # measured on TradingView with owned scripts (2026-12-04)
    profit, loss, _ = replay(LONG, 1)
    assert [(t["exit_price"], t["exit_comment"]) for t in (profit, loss)] == [
        (105, "TP"), (95, "SL")]


def test_trailing_signal(replay):
    # measured on TradingView with owned scripts (2026-12-04)
    _, _, trail = replay(LONG, 1)
    assert (trail["exit_id"], trail["exit_comment"]) == ("Trail", "TR")


def test_one_leg_comment_changes_only_its_fill(replay):
    # measured on TradingView with owned scripts (2026-12-04)
    loss, profit, trail = replay(SHORT_PLAIN, 0.5)
    assert replay(SHORT_LOSS, 0.5) == [dict(loss, exit_comment="Short stop"), profit, trail]


def test_exit_without_leg_comments_keeps_its_trade_signals(replay):
    # measured on TradingView with owned scripts (2026-12-04)
    loss, profit, trail = replay(SHORT_PLAIN, 0.5)
    assert [(t["exit_price"], t["exit_comment"]) for t in (loss, profit)] == [
        (106, "Exit"), (94, "Exit")]
    assert (trail["exit_id"], trail["exit_comment"]) == ("Trail", "Exit")
