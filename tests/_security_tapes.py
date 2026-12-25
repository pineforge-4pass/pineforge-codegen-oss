"""Replays of the ``request.security`` helper TradingView tapes (``fixtures/security2_tv``).

Each probe closes its position with a comment spelling the values it read on
that bar, so a tape's exit Signals are TradingView's values. A replay runs
the probe end to end (``tests/_e2e.py``: the glue's ``transpile_json``, the
built runtime, the engine's runner) on the corpus BINANCE:ETHUSDT.P 15m feed
cut to the tapes' range, starting on the tapes' first chart bar, and pairs
every tape exit with the engine trade exiting at the same instant. The trades
themselves are compared both ways (``tests/_tape_trades.py``). Most probes
order the whole equity, so every replay runs with the symbol's lot size.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from tests._e2e import Build, derive_chart_feed, execute_all, ok
from tests._private_fixtures import fixture_path
from tests._tape_trades import TAPE_TZ, Rows, tape_trades, trade_differences, trades_in_lots


FIXTURES = Path(__file__).parent / "fixtures" / "security2_tv"
# The tapes' first chart bar (TradingView's requested and returned range
# starts at 2025-04-01 00:00 UTC) and an end past their last exit.
START_MS = 1743465600000
END_MS = 1744092000000


def source(name: str, fixtures: Path = FIXTURES) -> str:
    return (fixtures / f"{name}.pine").read_text(encoding="utf-8")


def _exits(trades: list[dict]) -> Rows:
    return Rows({t["exit_time"]: t["exit_comment"] for t in trades}, trades)


def tape_exits(name: str, fixtures: Path = FIXTURES,
               tape: str | None = None) -> Rows:
    """Exit instant (UTC ms) -> Signal of every trade on a probe's tape:
    ``<name>_tv_trades.csv``, or the file ``tape`` of a probe that was
    recorded again on another week."""
    return _exits(tape_trades(fixture_path(fixtures / (tape or f"{name}_tv_trades.csv"))))


def engine_exits(engine: Path, workdir: Path, feed: Path, params: dict | None = None,
                 **run_kwargs) -> Rows:
    """Exit instant -> exit comment of every trade of a built probe's run."""
    return _exits(trades_in_lots(engine, workdir, feed, params, **run_kwargs))


def tape_feed(engine: Path, base: Path, start_ms: int = START_MS,
              end_ms: int = END_MS) -> Path:
    """The corpus 15m chart feed over ``[start_ms, end_ms)``: the tapes' range,
    unless a probe names its own."""
    full = derive_chart_feed(engine, base / "full_chart.csv")
    feed = base / "tape_chart.csv"
    with full.open() as inp, feed.open("w") as out:
        out.write(next(inp))
        for line in inp:
            if start_ms <= int(line.split(",", 1)[0]) < end_ms:
                out.write(line)
    return feed


def replay(engine: Path, base: Path, builds: dict[str, Build],
           params: dict[str, dict] | None = None,
           feed: Path | None = None, **run_kwargs) -> dict[str, Rows]:
    """Run each build on the tape feed, or on ``feed`` when a probe cut its
    own: its exit comments by exit instant, under ``params[key]`` (input
    overrides by title) when given."""
    if feed is None:
        feed = tape_feed(engine, base)
    runs = execute_all(engine, feed, base, builds)
    exits: dict[str, Rows] = {}
    for key in builds:
        ok(runs, key)
        exits[key] = engine_exits(engine, base / key, feed, (params or {}).get(key), **run_kwargs)
    return exits


def mismatches(tape: Rows, engine: Rows) -> list[str]:
    """Trades only the tape or only the engine holds, then tape exits whose
    Signal the engine does not reproduce at that instant."""
    return trade_differences(tape.trades, engine.trades) + [
        f"{dt.datetime.fromtimestamp(ms / 1000, TAPE_TZ):%m-%d %H:%M} "
        f"tv {signal!r} engine {engine.get(ms)!r}"
        for ms, signal in sorted(tape.items()) if engine.get(ms) != signal
    ]
