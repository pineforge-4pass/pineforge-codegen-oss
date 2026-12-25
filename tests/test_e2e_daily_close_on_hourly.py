"""Daily lookahead on TradingView's BINANCE:BTCUSDT hourly chart (#501).

The CSV contains Binance public spot klines from data.binance.vision: the
January and February 2024 BTCUSDT-1h monthly archives and the first bar of
the March 1 daily archive. Keep the UTC open time and source OHLCV decimals.
A day closes with its last hour. TradingView gives that close from the first
hour of the day on, and with ``close[1]`` the one of the day before (measured
with owned scripts, 2026-11-28).
"""

import csv
from pathlib import Path

import pytest

from pineforge_codegen import transpile
from tests._compile import skip_if_no_engine_lib
from tests._e2e import build_strategy_library, engine_root, run_strategy


FEED = Path(__file__).parent / "fixtures" / "binance_btcusdt_1h_2024_jan_feb.csv"
HOUR = 3_600_000
JAN_1 = 1_704_067_200_000  # 00:00 UTC
MAR_1 = 1_709_251_200_000  # 00:00 UTC


@pytest.fixture(scope="module")
def chart_windows(tmp_path_factory):
    with FEED.open(encoding="ascii", newline="") as stream:
        reader = csv.reader(stream)
        header = next(reader)
        rows = list(reader)
    assert header == ["timestamp", "open", "high", "low", "close", "volume"]
    stamps = [int(row[0]) for row in rows]
    assert stamps == list(range(JAN_1, MAR_1 + HOUR, HOUR))
    closes = [float(row[4]) for row in rows]
    assert any(a < b for a, b in zip(closes, closes[1:]))
    assert any(a > b for a, b in zip(closes, closes[1:]))
    assert any(len(set(row[1:5])) == 4 for row in rows)

    # Jan 1 noon to Jan 3 noon, inclusive. Neither recorded midnight is in
    # this cut; its callbacks can be checked without inventing a daily price.
    cut = slice(12, 61)
    partial = tmp_path_factory.mktemp("hourly") / "partial.csv"
    with partial.open("w", encoding="ascii", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        writer.writerows(rows[cut])
    return ((FEED, stamps), (partial, stamps[cut]))


@pytest.mark.parametrize(("expression", "opening_bar", "closing_bar"), [
    pytest.param("close", JAN_1, JAN_1 + 23 * HOUR, id="current-day-close"),
    pytest.param("close[1]", MAR_1, MAR_1 - HOUR, id="previous-day-close"),
])
def test_daily_close_on_hourly_chart(expression, opening_bar, closing_bar, chart_windows,
                                     tmp_path, monkeypatch):
    skip_if_no_engine_lib()
    engine = engine_root()
    assert engine is not None
    if not (engine / "scripts" / "run_strategy.py").is_file():
        pytest.skip(f"engine checkout {engine} has no scripts/run_strategy.py")

    with FEED.open(encoding="ascii", newline="") as stream:
        closes = {int(row["timestamp"]): float(row["close"]) for row in csv.DictReader(stream)}

    monkeypatch.setenv("TZ", "Asia/Taipei")
    source = ('//@version=6\nstrategy("Daily close on hourly bars")\n'
              f'daily = request.security(syminfo.tickerid, "D", {expression}, '
              'lookahead = barmerge.lookahead_on)\n'
              'plot(daily)\n// @pf-trace daily=daily\n')
    build_strategy_library(transpile(source), tmp_path)
    settings = {"input_tf": "60", "script_tf": "60",
                "runtime_overrides": {"session": "24x7", "timezone": "UTC"}}
    for feed, stamps in chart_windows:
        _, trace, _ = run_strategy(engine, tmp_path, feed, settings, feed.stem, trace=True)
        daily = [r for r in trace if r["name"] == "daily"]
        assert [r["timestamp"] for r in daily] == stamps
        if feed == FEED:
            assert daily[stamps.index(opening_bar)]["value"] == closes[closing_bar]
        if expression == "close":
            # Both windows retain Jan 1's last hour. Its hourly bars share
            # one published close, even when the window begins at noon.
            jan_1 = [r["value"] for r in daily if r["timestamp"] < JAN_1 + 24 * HOUR]
            assert jan_1[0] is not None and all(value == jan_1[0] for value in jan_1)
