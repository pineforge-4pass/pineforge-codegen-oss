"""Replay of the exit-comment tapes in ``fixtures/open_items_tv``.

Each synthetic probe there opens a trade every six hours and spells the
values under test in its exit comment; TradingView exported the trades
on BINANCE:ETHUSDT.P 15 from 2025-04-01. ``tape``
reads an export (its ``Date and time`` column is the exporting account's
chart timezone, Asia/Taipei), ``window_feed`` cuts the corpus ETH 15m feed
to TradingView's run window, so a series' history and a ``var``'s first bar
agree bar for bar, and ``exit_misses`` lists every trade only one side holds
(``tests/_tape_trades.py``) and every tape trade whose engine twin (the trade
entered at the same time) exits at another time or with another comment. Two
probes order the whole equity, so every replay runs with the symbol's lot
size.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from tests._e2e import derive_chart_feed
from tests._private_fixtures import fixture_path
from tests._tape_trades import Rows, tape_trades, trade_differences, trades_in_lots


FIXTURES = Path(__file__).parent / "fixtures" / "open_items_tv"
WINDOW_START_MS = int(dt.datetime(2025, 4, 1, tzinfo=dt.timezone.utc).timestamp() * 1000)
WINDOW_END_MS = int(dt.datetime(2025, 4, 4, tzinfo=dt.timezone.utc).timestamp() * 1000)


def tape(name: str) -> list[dict]:
    """Every tape trade, with ``"entry"`` and ``"exit"`` as ``(ms, signal)``
    beside the fields of ``tape_trades``."""
    return [{**trade, "entry": (trade["entry_time"], trade["entry_id"]),
             "exit": (trade["exit_time"], trade["exit_comment"])}
            for trade in tape_trades(fixture_path(FIXTURES / f"{name}_tv_trades.csv"))]


def window_feed(engine: Path, base: Path) -> Path:
    full = derive_chart_feed(engine, base / "full_chart.csv")
    feed = base / "window.csv"
    with full.open() as inp, feed.open("w") as out:
        out.write(next(inp))
        for line in inp:
            ts = int(line.split(",", 1)[0])
            if WINDOW_START_MS <= ts < WINDOW_END_MS:
                out.write(line)
    return feed


def exit_misses(engine: Path, workdir: Path, feed: Path, trades: list[dict]) -> list[str]:
    ours = trades_in_lots(engine, workdir, feed)
    by_entry = {t["entry_time"]: t for t in ours}
    misses = trade_differences(trades, ours)
    for trade in trades:
        twin = by_entry.get(trade["entry"][0])
        got = None if twin is None else (twin["exit_time"], twin["exit_comment"])
        if got != trade["exit"]:
            misses.append(f"tape {trade['exit']}, engine {got}")
    return misses


def exits_by_time(name: str) -> Rows:
    """Exit instant (UTC ms) -> Signal of every trade on a tape; for the
    request.security probes, replayed by ``tests._security_tapes.replay``."""
    trades = tape(name)
    return Rows({trade["exit"][0]: trade["exit"][1] for trade in trades}, trades)
