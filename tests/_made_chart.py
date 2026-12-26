"""A made chart, and what a probe script says on it.

A probe script spells the values that it reads in the comment of every order that closes a trade.
Often the text follows from the script alone: from the bar's number, its time and numbers of its
own. Such a script can be held to its rule without a recording. This module runs it on made prices
and gives back each text under the number of the bar whose values it holds.

The bars have 15 minutes and begin on 2025-04-01 at 00:00 UTC, as the probes expect it. Their
prices come out of a small formula and are nobody's market. A bar opens where the one before it
closed, so an order for the whole equity never costs more than the equity.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests import _compile as compile_env
from tests._e2e import closed_trades, engine_root


START_MS = 1743465600000  # 2025-04-01 00:00 UTC
BAR_MS = 900_000
BARS = 240  # two days and a half
LOT = 0.001


def close(bar: int) -> int:
    """The made close of a bar: from 1000 to 1100, up and down."""
    return 1000 + bar * 37 % 101


def open_(bar: int) -> int:
    return close(bar - 1)


def high(bar: int) -> int:
    return max(open_(bar), close(bar)) + 1 + bar % 3


def low(bar: int) -> int:
    return min(open_(bar), close(bar)) - 1 - bar % 2


def engine_or_skip() -> Path:
    """The paired engine, or a skip. A made chart needs its library and its runner, no price file."""
    compile_env.skip_if_no_engine_lib()
    engine = engine_root()
    assert engine is not None
    if not (engine / "scripts" / "run_strategy.py").is_file():
        pytest.skip(f"engine checkout {engine} has no scripts/run_strategy.py")
    return engine


def write_chart(path: Path, bars: int = BARS, bar_ms: int = BAR_MS) -> Path:
    path.write_text("timestamp,open,high,low,close,volume\n" + "".join(
        f"{START_MS + bar * bar_ms},{open_(bar)},{high(bar)},{low(bar)},{close(bar)},"
        f"{10 + bar % 7}\n" for bar in range(bars)))
    return path


def bar_of(time_ms: int) -> int:
    """The number of the bar that opens at this time."""
    return (time_ms - START_MS) // BAR_MS


def made_trades(engine: Path, workdir: Path, chart: Path, facts: dict | None = None,
                **run_kwargs) -> list[dict]:
    """The trades that a built script has closed on the chart, in whole lots. ``facts`` are more
    numbers of the made symbol, beside its lot."""
    trades = closed_trades(engine, workdir, chart, **run_kwargs,
                           syminfo_metadata={"qty_step": LOT, **(facts or {})})
    return [trade for trade in trades if not trade.get("open_at_end")]


def closing_texts(engine: Path, workdir: Path, chart: Path, **run_kwargs) -> dict[int, str]:
    """The comment of each close under the number of the bar that placed it: the order is placed
    when that bar closes and filled when the next one opens."""
    return {bar_of(trade["exit_time"]) - 1: trade["exit_comment"]
            for trade in made_trades(engine, workdir, chart, **run_kwargs)}
