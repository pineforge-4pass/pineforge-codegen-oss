"""ta.* calls whose length (or supertrend factor) is neither a constant nor an
input: each lowering replays a TradingView fixture through transpile, compile and
run.

TradingView accepts a length the constructor cannot take. Its Pine qualifier
decides when the call reads it:

* a series length for ta.highest / ta.lowest / ta.highestbars /
  ta.lowestbars re-windows every call; all four window the last ``length``
  executions and offsets count chart bars (#458);
* a series length for ta.percentile_nearest_rank appends every call to its
  call site's ``pineforge::source::SeriesPercentileNearest`` buffer;
* ta.supertrend reads its factor once, on its first execution
  (``pineforge::source::PineSupertrend``);
* a simple length -- a syminfo preset -- answers exactly as the constant: on
  the chart it is worked out when the run is set up, for the class of a
  constant length; in a request the copy's first call takes it, where the
  symbol is the request's; an input-string ternary is input-derived and keeps
  its constructor (the request.security helpers row), with the same answer;
* a name a block shadows, or a value declared ``series``, is series; each
  request.security copy is lowered from the length its own call passes, and
  its ``timeframe.*`` reads the requested timeframe.

Each fixture under ``fixtures/ta_dynamic_length/<probe>/`` pairs the
synthetic ``strategy.pine`` beside it with its September fixture on
BINANCE:ETHUSDT.P 15 from 2025-04-01 (``metrics.json`` is its provenance).
Each entry id records its bar's values. The run starts the corpus 15m feed
on TradingView's first bar (2025-04-01 00:00 UTC), so bar indices align.
The September export is kept as dated history. We assert the December
newest-equal rule for tied offsets only when the calls in the window and
the call immediately before it all used lengths of 7 or less.
"""

from __future__ import annotations

import csv
import math
import re
import warnings
from decimal import Decimal
from pathlib import Path

import pytest

from tests._e2e import (
    Build, closed_trades, derive_chart_feed, execute_all, ok, skip_unless_e2e_env,
)
from tests._private_fixtures import fixture_path

FIXTURES = Path(__file__).parent / "fixtures" / "ta_dynamic_length"
PROBES = ("series_extremes", "supertrend_factor", "simple_length", "simple_window",
          "scoping_copies")
FIRST_BAR_MS = 1743465600000   # 2025-04-01 00:00 UTC, TradingView's bar 0
BARS = 320
MAX_MEASURED_TIE_LENGTH = 7


def _report_cell(text):
    print(text)
    warnings.warn(text, UserWarning, stacklevel=2)


def tv_signals(probe: str) -> dict[int, str]:
    """TradingView's entry Signal per recorded bar (the id's first field)."""
    with fixture_path(FIXTURES / probe / "tv_trades.csv").open(encoding="utf-8-sig") as file:
        rows = [row for row in csv.DictReader(file) if row["Type"].startswith("Entry")]
    return {int(row["Signal"].split("|")[0]): row["Signal"] for row in rows}


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("ta_dynamic_length")
    full_feed = derive_chart_feed(engine, base / "full_chart.csv")
    feed = base / "chart.csv"
    with full_feed.open() as inp, feed.open("w") as out:
        out.write(next(inp))
        kept = 0
        for line in inp:
            if int(line.split(",", 1)[0]) < FIRST_BAR_MS:
                continue
            out.write(line)
            kept += 1
            if kept == BARS:
                break
    builds = {probe: Build((FIXTURES / probe / "strategy.pine").read_text(encoding="utf-8"))
              for probe in PROBES}
    outcomes = execute_all(engine, feed, base, builds)
    return engine, feed, base, outcomes


def _newest_extreme(window, extreme):
    # Engine #1311, tests/test_issue_1224_conditional_extreme_call_site.cpp
    # :415-416 and :455-472: newest equal wins in the short-call windows,
    # measured on TradingView with owned scripts (2026-12-03) and (2026-12-05).
    price = extreme(value for _, value, _length in window)
    winners = [bar for bar, value, _length in window if value == price]
    return winners[-1], price, len(winners) > 1


def _long_call_in_or_before_window(seen, length):
    # One extra execution includes the preceding call even across a chart gap.
    for bar, _, used_length in reversed(seen[-(length + 1):]):
        if used_length > MAX_MEASURED_TIE_LENGTH:
            return bar, used_length
    return None


def _length_from_row(_bar, fields):
    return int(fields[1]) if fields is not None else 0


def _apply_execution_windows(expected, feed, windows):
    # November #458 supplies the sparse extrema from the April OHLC. For
    # every-bar extrema, keep the recorded price and change only a measured tie.
    with feed.open() as stream:
        bars = list(csv.DictReader(stream))
    stamps = [int(row["timestamp"]) for row in bars]
    wanted = [FIRST_BAR_MS + b * 900_000 for b in range(BARS)]
    assert stamps == wanted, f"NOT COMPARED: chart grid; expected={wanted}, native={stamps}"
    not_asserted = {}
    moved = []
    for value_columns, offset_columns, source, length_at, preserve_values in windows:
        seen = []
        extreme = min if source == "low" else max
        for b, row in enumerate(bars):
            fields = expected[b].split("|") if b in expected else None
            length = length_at(b, fields)  # zero denotes an unreached site
            if not length:
                continue
            seen.append((b, Decimal(row[source]), length))
            if b not in expected:
                continue
            window = seen[-length:]
            winner, price, tied = _newest_extreme(window, extreme)
            value = "na" if b + 1 < length else format(price.normalize(), "f")

            def replace(column, derived):
                archived = fields[column]
                if archived != derived:
                    moved.append((
                        b, column, window[0][0], window[-1][0], length,
                        archived, derived))
                fields[column] = derived

            if preserve_values:
                if tied and b + 1 >= length:
                    for column in value_columns:
                        assert fields[column] == value, (
                            f"NOT COMPARED: bar {b}, column {column}: "
                            f"September value {fields[column]} != "
                            f"feed extreme {value}")
            else:
                for column in value_columns:
                    replace(column, value)

            long_call = _long_call_in_or_before_window(seen, length) if tied else None
            if long_call is not None:
                long_bar, long_length = long_call
                where = "in" if long_bar >= window[0][0] else "immediately before"
                for column in offset_columns:
                    not_asserted[(b, column)] = (tied, long_length)
                    _report_cell(
                        f"NOT COMPARED: bar {b}, column {column}, "
                        f"window {window[0][0]}..{b} (length {length}): "
                        f"tied extreme; call {where} the window at bar {long_bar} "
                        f"used length {long_length} > {MAX_MEASURED_TIE_LENGTH}")
            elif b + 1 < length:
                if not preserve_values:
                    for column in offset_columns:
                        replace(column, "na")
            elif tied or not preserve_values:
                offset = str(winner - b)
                for column in offset_columns:
                    replace(column, offset)
            expected[b] = "|".join(fields)
    for (bar, column), (tied, long_length) in not_asserted.items():
        assert tied and long_length > MAX_MEASURED_TIE_LENGTH, (
            f"NOT COMPARED: invalid exclusion at bar {bar}, column {column}: "
            f"tied={tied}, call length={long_length}, limit={MAX_MEASURED_TIE_LENGTH}")
    return not_asserted, moved


def replay(runs, probe: str, windows=()) -> tuple[str, int]:
    """The fixture's C++ and number of engine entry IDs compared, bar by bar."""
    engine, feed, base, outcomes = runs
    outcome = ok(outcomes, probe)
    trades = closed_trades(engine, base / probe, feed)
    engine_ids = {int(t["entry_id"].split("|")[0]): t["entry_id"] for t in trades}
    expected = tv_signals(probe)
    not_asserted = {}
    moved = []
    if windows:
        not_asserted, moved = _apply_execution_windows(expected, feed, windows)
        for bar, column, first, last, length, archived, derived in moved:
            _report_cell(
                f"MOVED: {probe}, bar {bar}, column {column}, "
                f"window {first}..{last} (length {length}), "
                f"September value {archived}, derived value {derived}")
    compared = 0
    for bar in sorted(expected):
        if bar not in engine_ids:
            # The last recorded entry stays open at the end of the fed range.
            assert bar == max(expected), f"{probe}: no engine entry on bar {bar}"
            continue
        engine_fields = engine_ids[bar].split("|")
        expected_fields = expected[bar].split("|")
        assert len(engine_fields) == len(expected_fields), (
            f"{probe} bar {bar}: field count differs\n"
            f"  engine      {engine_ids[bar]}\n"
            f"  expected    {expected[bar]}")
        for column, (engine_value, expected_value) in enumerate(
                zip(engine_fields, expected_fields)):
            if (bar, column) in not_asserted:
                continue
            assert engine_value == expected_value, (
                f"{probe} bar {bar} column {column}:\n"
                f"  engine      {engine_value}\n"
                f"  expected    {expected_value}")
        compared += 1
    assert compared >= len(expected) - 1
    return outcome.transpiled["cpp"], compared


def test_series_length_extremes_rewindow_every_call(runs):
    # The September offsets at bars 159-165 match neither tie rule cleanly and
    # are left for the re-check in pineforge-4pass/pineforge-engine#1298.
    # g and gb use the last N executions; offsets count chart bars back to the
    # extreme, as in test_bar_distance_offsets.
    cpp, compared = replay(runs, "series_extremes", (
        ((2,), (4,), "low", _length_from_row, True),
        ((3,), (5,), "high", _length_from_row, True),
        ((7,), (8,), "high",
         lambda b, _: (b - 30) % 12 + 1
         if b >= 30 and (b - 30) % 12 < 8 else 0, False),
    ))
    assert "#include <pineforge/source/pine_ta_length.hpp>" in cpp
    for cls in ("SeriesLowest", "SeriesHighest", "SeriesLowestBars", "SeriesHighestBars"):
        assert f"pineforge::source::{cls} " in cpp, cls
    assert "pineforge::source::ta_number(" in cpp
    print(f"series extremes: compared {compared} entry IDs")


def test_supertrend_reads_its_first_factor(runs):
    cpp, compared = replay(runs, "supertrend_factor")
    assert "pineforge::source::PineSupertrend " in cpp
    # The input-backed atrPeriod stays an override-aware read, the series
    # factor is passed on the bar.
    assert "ta_number(effectiveMult)" in cpp
    print(f"supertrend series factor: {compared}/{compared} bars equal TradingView")


def test_simple_length_is_the_constant(runs):
    cpp, compared = replay(runs, "simple_length")
    # The text moved with the rule, no value did: on the chart no length waits
    # for the call's first execution any more.
    for cls in ("pineforge::source::PineFixedRsi", "pineforge::source::PineFixedRma",
                "pineforge::source::PineFixedAtr"):
        assert re.search(rf"(_ta_\w+) = {cls}\(_pf_ta_arg0\1\);", cpp), cls
    # ``lenP`` is an input.string choice: input-derived, its EMA keeps the
    # constructor and is reset from the input (the request.security helpers
    # row), with the same trades.
    assert "= pineforge::source::PineEma(" in cpp
    # The request.security copy's length reads the symbol, which is the
    # requested context's (docs/reference/support-contracts.md, "Requests of
    # other symbols"): the copy's own first call builds it. Inputs are read
    # through their override-aware getters.
    assert re.findall(r"FirstCallBound<pineforge::source::(\w+)> (\w+?)_\d+;", cpp) == [
        ("PineFixedRsi", "_sec0__ta_rsi")]
    assert 'get_input_string("Preset"' in cpp
    print(f"simple lengths: {compared}/{compared} bars equal TradingView")


def test_simple_window_length_reads_the_execution_window(runs):
    # SW3 pins both length forms to the same values and bar distances.
    cpp, compared = replay(runs, "simple_window", (
        ((2, 3), (), "low", lambda b, _: 5 if b % 9 < 2 else 0, False),
        ((), (4, 5), "high", lambda b, _: 5 if b % 9 < 2 else 0, False),
    ))
    # The text moved with the rule, no value did: the simple length used to wait
    # for the call's first execution.
    for cls in ("Lowest", "HighestBars"):
        assert f"pineforge::source::PineFixed{cls} " in cpp, cls
        assert f"pineforge::source::Series{cls} " in cpp, cls
    print(f"simple vs series window: compared {compared} entry IDs")


def test_scopes_and_request_security_copies(runs):
    # A length shadowed in a block, a simple value declared ``series``, one
    # helper reached from two payloads (simple and series lengths),
    # ``timeframe.*`` in a payload's length (the requested timeframe) and a
    # callable's request.security cloned per call site. sh and sq are chart
    # extrema inside if bodies; the five requested-context columns are not.
    cpp, compared = replay(runs, "scoping_copies", (
        ((1,), (), "high", lambda b, _: b % 7 + 1 if b % 3 else 0, False),
        ((2,), (), "low", lambda b, _: 4 if b % 9 < 2 else 0, False),
    ))
    assert "pineforge::source::SeriesHighest " in cpp
    assert "pineforge::source::SeriesLowest " in cpp
    assert 'tf_multiplier("60")' in cpp
    print(f"scopes and request.security copies: compared {compared} entry IDs")


SYNTHETIC_BARS = 240

PERCENTILE_LOOP = """//@version=6
strategy("series percentile loop")
length = input.int(20, "Length")
float acc = 0.0
for len = 2 to 4
    acc += ta.percentile_nearest_rank(close, len, 50)
// @pf-trace acc=acc
plot(acc)
"""

PERCENTILE_CONTROL = """//@version=6
strategy("series percentile control")
p2 = ta.percentile_nearest_rank(close, 2, 50)
p3 = ta.percentile_nearest_rank(close, 3, 50)
p4 = ta.percentile_nearest_rank(close, 4, 50)
acc = p2 + p3 + p4
// @pf-trace acc=acc
plot(acc)
"""


def nearest_rank(vals: list[float], pct: float) -> float:
    ordered = sorted(vals)
    rank = max(1, math.ceil(pct / 100.0 * len(ordered)))
    return ordered[rank - 1]


def _synthetic_closes() -> list[float]:
    return [
        100.0 + ((bar * 37) % 97) + (bar % 7) * 0.125
        for bar in range(SYNTHETIC_BARS)
    ]


def _write_synthetic_feed(path: Path, closes: list[float]) -> None:
    rows = ["timestamp,open,high,low,close,volume\n"]
    for bar, close in enumerate(closes):
        timestamp = 1_704_067_200_000 + bar * 900_000
        rows.append(
            f"{timestamp},{close - 0.5},{close + 1.0},{close - 1.0},{close},1000\n"
        )
    path.write_text("".join(rows), encoding="utf-8")


def _loop_model(closes: list[float]) -> list[float]:
    buffer: list[float] = []
    expected: list[float] = []
    for src in closes:
        acc = 0.0
        for length in (2, 3, 4):
            buffer.append(src)
            if len(buffer) < length:
                acc = math.nan
            elif not math.isnan(acc):
                acc += nearest_rank(buffer[-length:], 50)
        expected.append(acc)
    return expected


def _control_model(closes: list[float]) -> list[float]:
    buffers = {length: [] for length in (2, 3, 4)}
    expected: list[float] = []
    for src in closes:
        values = []
        for length, buffer in buffers.items():
            buffer.append(src)
            values.append(
                nearest_rank(buffer[-length:], 50)
                if len(buffer) >= length else math.nan
            )
        expected.append(sum(values) if all(math.isfinite(v) for v in values)
                       else math.nan)
    return expected


def _trace_column(outcome, name: str) -> list[float]:
    records = [record for record in outcome.traces["default"]
               if record["name"] == name]
    assert [record["bar_index"] for record in records] == list(range(SYNTHETIC_BARS))
    return [record["value"] for record in records]


def _assert_trace_matches(got: list[float], expected: list[float]) -> None:
    assert len(got) == len(expected) == SYNTHETIC_BARS
    for bar, (actual, want) in enumerate(zip(got, expected)):
        if math.isnan(want):
            assert math.isnan(actual), (bar, actual, want)
        else:
            assert math.isfinite(actual)
            assert actual == want, (bar, actual, want)


def test_series_percentile_loop_matches_independent_model(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("series_percentile")
    closes = _synthetic_closes()
    feed = base / "synthetic.csv"
    _write_synthetic_feed(feed, closes)
    runs = execute_all(engine, feed, base, {
        "loop": Build(PERCENTILE_LOOP, trace=True),
        "control": Build(PERCENTILE_CONTROL, trace=True),
    })

    loop = ok(runs, "loop")
    control = ok(runs, "control")
    assert "pineforge::source::SeriesPercentileNearest " in loop.transpiled["cpp"]
    _assert_trace_matches(_trace_column(loop, "acc"), _loop_model(closes))
    _assert_trace_matches(_trace_column(control, "acc"), _control_model(closes))

    loop_values = _trace_column(loop, "acc")
    control_values = _trace_column(control, "acc")
    assert next(bar for bar, value in enumerate(loop_values)
                if math.isfinite(value)) == 1
    assert next(bar for bar, value in enumerate(control_values)
                if math.isfinite(value)) == 3
