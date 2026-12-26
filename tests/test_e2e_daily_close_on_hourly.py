"""Daily lookahead on an hourly chart (#501), on made prices (tests/_made_chart.py).

A day closes with its last hour. TradingView gives that close from the first
hour of the day on, and with ``close[1]`` the one of the day before (measured
with owned scripts, 2026-11-28).
"""

import math

import pytest

from pineforge_codegen import transpile
from tests._e2e import build_strategy_library, run_strategy
from tests._made_chart import START_MS, close, engine_or_skip, write_chart


HOUR = 3_600_000
HOURS = 60 * 24 + 1  # sixty days and the first hour of the next one
NOONS = range(12, 61)  # from noon of the first day to noon of the third


@pytest.fixture(scope="module")
def charts(tmp_path_factory):
    """The whole chart, and one that begins and ends in the middle of a day."""
    whole = write_chart(tmp_path_factory.mktemp("hourly") / "whole.csv", HOURS, HOUR)
    header, *rows = whole.read_text().splitlines(keepends=True)
    partial = whole.with_name("partial.csv")
    partial.write_text(header + "".join(rows[NOONS.start:NOONS.stop]))
    return (whole, range(HOURS)), (partial, NOONS)


@pytest.mark.parametrize(("expression", "days_back"), [
    pytest.param("close", 0, id="current-day-close"),
    pytest.param("close[1]", 1, id="previous-day-close"),
])
def test_daily_close_on_hourly_chart(expression, days_back, charts, tmp_path, monkeypatch):
    engine = engine_or_skip()
    monkeypatch.setenv("TZ", "Asia/Taipei")
    source = ('//@version=6\nstrategy("Daily close on hourly bars")\n'
              f'daily = request.security(syminfo.tickerid, "D", {expression}, '
              'lookahead = barmerge.lookahead_on)\n'
              'plot(daily)\n// @pf-trace daily=daily\n')
    build_strategy_library(transpile(source), tmp_path)
    settings = {"input_tf": "60", "script_tf": "60",
                "runtime_overrides": {"session": "24x7", "timezone": "UTC"}}
    for feed, hours in charts:
        _, trace, _ = run_strategy(engine, tmp_path, feed, settings, feed.stem, trace=True)
        shown = {(row["timestamp"] - START_MS) // HOUR: row["value"]
                 for row in trace if row["name"] == "daily"}
        assert list(shown) == list(hours)

        # A day closes with its last hour that the chart has. Nothing is known of the day before the chart.
        closes = {hour // 24: float(close(hour)) for hour in hours}
        wanted = {hour: closes.get(hour // 24 - days_back) for hour in hours}
        assert {hour: None if math.isnan(value) else value for hour, value in shown.items()} == wanted
