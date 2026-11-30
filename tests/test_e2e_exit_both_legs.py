"""Native end-to-end checks for strategy.exit with both tick and price legs."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests._e2e import (
    build_strategy_library,
    closed_trades,
    skip_unless_e2e_env,
    transpile_json,
)


START_MS = 1735689600000  # 2025-01-01 00:00 UTC.
BAR_MS = 60000


@pytest.fixture(scope="module")
def e2e_engine_root() -> Path:
    """Native coverage: skipped cleanly without the paired engine, like every e2e test."""
    return skip_unless_e2e_env()


def _write_bars(path: Path, bars: list[tuple[float, float, float, float]]) -> Path:
    with path.open("w", encoding="utf-8") as fh:
        fh.write("timestamp,open,high,low,close,volume\n")
        for bar_index, (open_, high, low, close) in enumerate(bars):
            timestamp = START_MS + bar_index * BAR_MS
            fh.write(f"{timestamp},{open_},{high},{low},{close},1000.0\n")
    return path


def _run_case(
    engine_root: Path,
    directory: Path,
    source: str,
    bars: list[tuple[float, float, float, float]],
) -> list[dict]:
    directory.mkdir()
    pine = directory / "strategy.pine"
    pine.write_text(source, encoding="utf-8")
    result = transpile_json(pine)
    assert result.get("ok"), result.get("diagnostics")
    build_strategy_library(result["cpp"], directory)
    feed = _write_bars(directory / "bars.csv", bars)
    return closed_trades(
        engine_root,
        directory,
        feed,
        syminfo_mintick=0.01,
        syminfo_pointvalue=1.0,
    )


LONG_STOP_PAIR = """\
//@version=6
strategy("long stop pair", default_qty_type=strategy.fixed, default_qty_value=1)
if bar_index == 0
    strategy.entry("E", strategy.long)
if strategy.position_size > 0
    strategy.exit("X", "E", loss=100, stop=strategy.position_avg_price - 300 * syminfo.mintick)
"""

SHORT_STOP_PAIR = """\
//@version=6
strategy("short stop pair", default_qty_type=strategy.fixed, default_qty_value=1)
if bar_index == 0
    strategy.entry("E", strategy.short)
if strategy.position_size < 0
    strategy.exit("X", "E", loss=100, stop=strategy.position_avg_price + 300 * syminfo.mintick)
"""

SHORT_TAKE_PROFIT_PAIR = """\
//@version=6
strategy("short take-profit pair", default_qty_type=strategy.fixed, default_qty_value=1)
if bar_index == 0
    strategy.entry("E", strategy.short)
if strategy.position_size < 0
    strategy.exit("X", "E", profit=100, limit=strategy.position_avg_price - 300 * syminfo.mintick)
"""

LONG_STOP_PRICE_NEARER_PAIR = """\
//@version=6
strategy("long stop price-nearer pair", default_qty_type=strategy.fixed, default_qty_value=1)
if bar_index == 0
    strategy.entry("E", strategy.long)
if strategy.position_size > 0
    strategy.exit("X", "E", loss=300, stop=strategy.position_avg_price - 100 * syminfo.mintick)
"""

LONG_TAKE_PROFIT_PAIR = """\
//@version=6
strategy("long take-profit pair", default_qty_type=strategy.fixed, default_qty_value=1)
if bar_index == 0
    strategy.entry("E", strategy.long)
if strategy.position_size > 0
    strategy.exit("X", "E", profit=100, limit=strategy.position_avg_price + 300 * syminfo.mintick)
"""

# Invented bars with syminfo.mintick = 0.01:
# Bar 0 queues the entry, bar 1 fills at open 100.0 and places the exit,
# bar 2 reaches the 100-tick-away level without reaching the 300-tick-away level,
# and bar 3 reaches the 300-tick-away level.
_DOWNWARD_BARS = [
    (100.0, 100.2, 99.8, 100.0),
    (100.0, 100.2, 99.8, 100.0),
    (99.6, 99.8, 98.5, 99.2),
    (99.0, 99.2, 96.5, 97.0),
    (97.0, 97.5, 96.8, 97.2),
]

_UPWARD_BARS = [
    (100.0, 100.2, 99.8, 100.0),
    (100.0, 100.2, 99.8, 100.0),
    (100.4, 101.5, 100.2, 100.8),
    (101.0, 103.5, 100.8, 103.0),
    (103.0, 103.2, 102.5, 102.8),
]

_UPWARD_GAP_BARS = [
    (100.0, 100.2, 99.8, 100.0),
    (100.0, 100.2, 99.8, 100.0),
    (101.5, 102.0, 101.2, 101.8),
    (101.8, 103.5, 101.6, 103.2),
    (103.2, 103.4, 103.0, 103.1),
]


@pytest.mark.parametrize(
    ("case_id", "source", "bars", "expected_exit_bar", "expected_exit_price"),
    [
        pytest.param("long_stop_pair", LONG_STOP_PAIR, _DOWNWARD_BARS, 2, 99.0, id="long-stop-pair"),
        pytest.param("short_stop_pair", SHORT_STOP_PAIR, _UPWARD_GAP_BARS, 2, 101.5, id="short-stop-pair"),
        pytest.param(
            "short_take_profit_pair",
            SHORT_TAKE_PROFIT_PAIR,
            _DOWNWARD_BARS,
            2,
            99.0,
            id="short-take-profit-pair",
        ),
        # Price-nearer mirror (long stop): entry fills on bar 1 open at 100.0;
        # stop = avg - 100 * 0.01 = 99.0 (price level, nearer) vs loss = 300 -> 97.0 (tick level);
        # bar 2 (open 99.6, low 98.5) reaches 99.0 without reaching 97.0 (bar 3 low 96.5),
        # so the exit fills on bar 2 at 99.0.
        pytest.param(
            "long_stop_price_nearer_pair",
            LONG_STOP_PRICE_NEARER_PAIR,
            _DOWNWARD_BARS,
            2,
            99.0,
            id="long-stop-price-nearer-pair",
        ),
        # Long take-profit pair (tick leg nearer): entry fills on bar 1 open at 100.0;
        # profit = 100 -> 101.0 (tick level, nearer) vs limit = avg + 300 * 0.01 = 103.0 (price level);
        # bar 2 (open 100.4, high 101.5) reaches 101.0 without reaching 103.0 (bar 3 high 103.5),
        # so the exit fills on bar 2 at 101.0.
        pytest.param(
            "long_take_profit_pair",
            LONG_TAKE_PROFIT_PAIR,
            _UPWARD_BARS,
            2,
            101.0,
            id="long-take-profit-pair",
        ),
    ],
)
def test_exit_pair_fills_nearer_tick_leg(
    e2e_engine_root, tmp_path, case_id, source, bars, expected_exit_bar, expected_exit_price,
):
    trades = _run_case(e2e_engine_root, tmp_path / case_id, source, bars)
    assert len(trades) == 1
    trade = trades[0]
    assert not trade.get("open_at_end")
    assert trade["entry_id"] == "E"
    assert trade["exit_id"] == "X"
    assert (trade["entry_time"] - START_MS) // BAR_MS == 1
    assert (trade["exit_time"] - START_MS) // BAR_MS == expected_exit_bar
    assert trade["exit_price"] == pytest.approx(expected_exit_price, abs=1e-9)
