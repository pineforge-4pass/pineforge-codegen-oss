"""A recording's trades against ours, both ways.

A recording is the list of trades TradingView exported for one run of a
script. The three readers of recordings (``_security_tapes``,
``_tail_e_tapes``, ``_tv_tapes``) and the tests that read one themselves ask
one question here: up to the recording's last close, do we hold the trades
TradingView holds, all of them and no other, at the same times, on the same
side, at the same prices and in the same size?
"""

from __future__ import annotations

import csv
import datetime as dt
import json
from collections import Counter
from pathlib import Path
from zoneinfo import ZoneInfo

from tests._e2e import closed_trades
from tests._private_fixtures import private_fixture


TAPE_TZ = ZoneInfo("Asia/Taipei")  # the exporting account's chart timezone
RECORDED_SYMBOL = "BINANCE:ETHUSDT.P"  # of every recording that names no other one
# The export writes a price to the symbol's tick, two decimals at most, and a
# size as it was booked, in whole lots. Eight decimals take only binary noise
# off our size: one that is not cut to whole lots stays a difference.
PRICE_DECIMALS = 2
SIZE_DECIMALS = 8


class Rows(dict):
    """What a reader compares instant by instant, and in ``trades`` every
    trade behind it: two trades that close together leave only one row."""

    def __init__(self, rows: dict, trades: list[dict]):
        super().__init__(rows)
        self.trades = trades

    def only(self, keep) -> Rows:
        """The rows ``keep(key, signal)`` accepts, still with every trade."""
        return Rows({key: signal for key, signal in self.items() if keep(key, signal)},
                    self.trades)


def tape_trades(path: Path) -> list[dict]:
    """Every trade of a TradingView export, under the names ``closed_trades``
    gives ours. A position still open at the end of TradingView's range is
    written as a trade whose exit has no Signal: ``open_at_end``."""
    trades: dict[str, dict] = {}
    with path.open(encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            when = dt.datetime.strptime(row["Date and time"], "%Y-%m-%d %H:%M")
            ms = int(when.replace(tzinfo=TAPE_TZ).timestamp() * 1000)
            price, signal = float(row["Price USDT"]), row["Signal"]
            trade = trades.setdefault(row["Trade number"], {})
            trade.update(is_long=row["Type"].endswith("long"), qty=float(row["Size (qty)"]))
            if row["Type"].startswith("Entry"):
                trade.update(entry_time=ms, entry_price=price, entry_id=signal)
            else:
                trade.update(exit_time=ms, exit_price=price, exit_comment=signal,
                             open_at_end=not signal)
    return list(trades.values())


def symbol_facts(symbol: str = RECORDED_SYMBOL) -> dict[str, float]:
    """The ``qty_step`` and the ``mincontract`` of a recorded symbol. They lie
    beside the recordings and are found like them (``tests/_private_fixtures.py``)."""
    return json.loads(private_fixture("symbol_facts.json").read_text(encoding="utf-8"))[symbol]


def trades_in_lots(engine: Path, workdir: Path, feed: Path, params: dict | None = None,
                   syminfo_metadata: dict | None = None, **run_kwargs) -> list[dict]:
    """``closed_trades`` with the lot size of the recorded symbol, which
    TradingView cuts every size to. Without it an order for the whole equity
    is booked in a fraction that no recording holds. A run that is compared
    with no recording names a ``qty_step`` of its own."""
    metadata = dict(syminfo_metadata or {})
    if "qty_step" not in metadata:
        metadata["qty_step"] = symbol_facts()["qty_step"]
    return closed_trades(engine, workdir, feed, params, **run_kwargs, syminfo_metadata=metadata)


def _clock(ms: int) -> str:
    return f"{dt.datetime.fromtimestamp(ms / 1000, TAPE_TZ):%m-%d %H:%M}"


def trade_differences(tape: list[dict], ours: list[dict]) -> list[str]:
    """The trades only one side holds up to the recording's last close, oldest
    first, in the clock of the recording.

    Our price data often runs on after the recording ends, so a trade of ours
    that closes later is left out, and so is a position either side still held
    when its own data ended."""
    def closed(trades: list[dict]) -> list[dict]:
        return [trade for trade in trades if not trade.get("open_at_end")]

    last = max(trade["exit_time"] for trade in closed(tape))

    def seen(trade: dict) -> tuple:
        return (trade["entry_time"], trade["exit_time"], trade["is_long"],
                round(trade["entry_price"], PRICE_DECIMALS),
                round(trade["exit_price"], PRICE_DECIMALS),
                round(trade["qty"], SIZE_DECIMALS))

    def told(key: tuple, side: str) -> str:
        entry, close, is_long, entry_price, exit_price, size = key
        line = (f"only {side}: {'long' if is_long else 'short'} {_clock(entry)} -> "
                f"{_clock(close)} UTC+8, {entry_price} -> {exit_price}, size {size}")
        if side == "TradingView":
            return line
        later = [trade["entry_time"] for trade in tape if trade["entry_time"] > entry]
        return line + (f"; TradingView enters next at {_clock(min(later))}" if later
                       else "; TradingView enters no more")

    theirs = Counter(map(seen, closed(tape)))
    held = Counter(seen(trade) for trade in closed(ours) if trade["exit_time"] <= last)
    lines = [(key, "TradingView") for key in (theirs - held).elements()]
    lines += [(key, "ours") for key in (held - theirs).elements()]
    return [told(*line) for line in sorted(lines)]


def assert_same_trades(tape: list[dict], ours: list[dict]) -> None:
    """Fail with the first differences unless both sides hold the same trades."""
    differences = trade_differences(tape, ours)
    assert not differences, "\n".join(
        [f"{len(differences)} trades are on one side only:", *differences[:10]])
