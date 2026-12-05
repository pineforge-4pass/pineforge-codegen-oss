"""A timeframe built from two ternaries on one condition runs on a 15-minute chart.

``str.tostring(cond ? 1 : 240) + (cond ? "D" : "")`` is "1D" or "240" on every
bar. Each row runs one script on the engine over a synthetic 15-minute feed
built here. A declared "1" stops the run before the first bar, because it is
finer than the chart's timeframe. Once the run starts, the request with the
computed timeframe must equal the same choice written out over requests with
the literal timeframes "1D" and "240" on every bar. The rows also hold that
the condition takes both sides and that the two literal streams differ, so a
request that stayed on one stream cannot pass.

On TradingView a timeframe chosen per bar from "1D" and "240" reads the same
request bar_index and ta.cum values as the fixed "1D" and "240" requests:
measured on TradingView with owned scripts (2026-12-05).
"""

from __future__ import annotations

import pytest

from tests import _e2e
from tests._compile import skip_if_no_engine_lib
from tests._e2e import Build, execute_all, ok, same

# Eight days of 15-minute bars, so "1D" and "240" both complete many bars.
BARS = 96 * 8
HEADER = '//@version=6\nstrategy("Repeated timeframe condition")\n'
FIXED = (
    'x1d = request.security(syminfo.tickerid, "1D", bar_index)\n'
    'x240 = request.security(syminfo.tickerid, "240", bar_index)\n'
    'y1d = request.security(syminfo.tickerid, "1D", ta.cum(1.0))\n'
    'y240 = request.security(syminfo.tickerid, "240", ta.cum(1.0))\n'
)

ROWS = {
    # The condition reads a plain integer series.
    "series-condition": (
        "int c = bar_index\n"
        'tf = str.tostring(c % 2 == 0 ? 1 : 240) + (c % 2 == 0 ? "D" : "")\n'
        "x = request.security(syminfo.tickerid, tf, bar_index)\n"
        "y = request.security(syminfo.tickerid, tf, ta.cum(1.0))\n"
        + FIXED
        + "pick = c % 2 == 0 ? 1 : 0\n",
        (("x", "x1d", "x240"), ("y", "y1d", "y240")),
    ),
    # The condition reads a var counter that += reassigns; an if-expression
    # making the same choice runs next to it.
    "var-counter-condition": (
        "var int cnt = 0\n"
        "cnt += 1\n"
        'string tfPair = str.tostring(cnt % 2 == 0 ? 1 : 240) + (cnt % 2 == 0 ? "D" : "")\n'
        "string tfIf = if cnt % 2 == 0\n"
        '    "1D"\n'
        "else\n"
        '    "240"\n'
        "x = request.security(syminfo.tickerid, tfPair, bar_index)\n"
        "y = request.security(syminfo.tickerid, tfPair, ta.cum(1.0))\n"
        "xi = request.security(syminfo.tickerid, tfIf, bar_index)\n"
        "yi = request.security(syminfo.tickerid, tfIf, ta.cum(1.0))\n"
        + FIXED
        + "pick = cnt % 2 == 0 ? 1 : 0\n",
        (("x", "x1d", "x240"), ("y", "y1d", "y240"),
         ("xi", "x1d", "x240"), ("yi", "y1d", "y240")),
    ),
}


def _feed(path):
    rows = ["timestamp,open,high,low,close,volume\n"]
    for bar in range(BARS):
        stamp = 1_704_067_200_000 + bar * 900_000
        close = 100.0 + bar * 7 % 23
        rows.append(f"{stamp},{close - 0.5},{close + 1},{close - 1},{close},1000\n")
    path.write_text("".join(rows), encoding="utf-8")
    return path


def _source(body, triples):
    names = ["pick", *dict.fromkeys(name for triple in triples for name in triple)]
    return HEADER + body + "".join(f"// @pf-trace {name}={name}\n" for name in names)


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    skip_if_no_engine_lib()
    root = _e2e.engine_root()
    assert root is not None
    if not (root / "scripts" / "run_strategy.py").is_file():
        pytest.skip(f"engine checkout {root} has no scripts/run_strategy.py")
    base = tmp_path_factory.mktemp("repeated_timeframe_condition")
    feed = _feed(base / "chart.csv")
    return execute_all(root, feed, base / "runs", {
        name: Build(_source(body, triples), trace=True,
                    overrides={"input_tf": "15", "script_tf": "15"})
        for name, (body, triples) in ROWS.items()})


def _columns(outcome):
    columns = {}
    for record in outcome.traces["override"]:
        columns.setdefault(record["name"], {})[record["bar_index"]] = record["value"]
    return columns


@pytest.mark.parametrize("row", ROWS)
def test_the_computed_timeframe_reads_the_stream_of_the_written_out_choice(runs, row):
    # ok() fails the row when the engine refused the run before its first bar.
    columns = _columns(ok(runs, row))
    pick = columns["pick"]
    assert sorted(pick) == list(range(BARS))
    for name, daily, four_hour in ROWS[row][1]:
        for column in (name, daily, four_hour):
            assert sorted(columns[column]) == list(range(BARS)), column
        chosen = {bar: (columns[daily] if pick[bar] == 1.0 else columns[four_hour])[bar]
                  for bar in range(BARS)}
        wrong = [(bar, columns[name][bar], chosen[bar]) for bar in range(BARS)
                 if not same(columns[name][bar], chosen[bar])]
        assert not wrong, (f"[{row}] {name}: {len(wrong)} of {BARS} bars differ from "
                           f"the written-out choice; first {wrong[:3]}")


@pytest.mark.parametrize("row", ROWS)
def test_the_rows_cannot_pass_on_one_stream(runs, row):
    columns = _columns(ok(runs, row))
    picks = list(columns["pick"].values())
    assert picks.count(1.0) >= BARS // 4 and picks.count(0.0) >= BARS // 4, (
        picks.count(1.0), picks.count(0.0))
    for _name, daily, four_hour in ROWS[row][1]:
        apart = [bar for bar in range(BARS)
                 if not same(columns[daily][bar], columns[four_hour][bar])]
        assert len(apart) >= BARS // 4, (daily, four_hour, len(apart))
