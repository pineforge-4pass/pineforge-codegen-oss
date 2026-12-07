"""A ``ta.highest`` / ``ta.lowest`` that an ``if`` block runs keeps its window
over its own executions, across a gap.

TradingView's current output takes such a call over the call's own last
``length`` executions: a bar on which the block does not run is not a slot of
the window. #458 measured that for a direct ``x := ta.func(src, length)`` in
the then-body of a top-level ``if``
(tests/test_issue_458_last_five_executions.py). The same holds where the call
is an operand of a store in an ``if`` nested in a block that runs only while a
position is open, the usual place of a trailing stop, and where the call is in
an arm of ``?:`` in such a block: only the chosen arm runs, so a bar on which
the block runs and chooses the other arm is no execution of the call either
(the ``if-ternary-arm`` rows).

The engine's fixed-length class, which every other site is declared with, is a
ring of ``length + 1`` slots addressed by ``bar_index``. When the call next
runs a multiple of ``length + 1`` bars after its previous execution, its write
lands on the slot that held that execution's sample and erases it, and the
window reads the samples of four older executions instead.

Each row runs one script on forty-five invented bars. The script is long on
bars 10 to 15 and on bars 32 to 37, and its block runs on the first five bars
of each stay: the second run starts eighteen bars after the last execution of
the first, three times ``length + 1``. The source is a function of the bar index only,
and its extreme of the first run is on that last execution, so the first four
executions after the gap answer it under the execution window and cannot
under the ring. Outside the block's bars the source holds a value beyond
every other, which a window that advanced on every bar would answer.

Every execution places an entry whose id spells the bar and the value the
script derived from the call, as #458's script does. The class is the
execution window of a conditional extreme, measured on TradingView with owned
scripts (2026-12-07): the ``nested-operand`` rows in twin form, the same
statement over a seeded source, and the ``if-ternary-arm`` rows verbatim. The
``direct-store`` rows are the control: the form #458 already lowers to the
execution window, on the same bars, with the same expected ids. The expected
ids are the last five executions of the invented source.
"""

from datetime import datetime, timezone

import pytest

from tests._compile import skip_if_no_engine_lib
from tests._e2e import build_strategy_library, closed_trades, engine_root, transpile_json


LENGTH = 5
BARS = 45
# The bars on which the block runs, while the script is long.
FIRST_RUN = (10, 11, 12, 13, 14)
SECOND_RUN = (32, 33, 34, 35, 36)
# The last execution before the gap: it holds the extreme of the first run.
EXTREME_BAR = FIRST_RUN[-1]
# The entry of each stay is placed one bar before its first bar and fills at
# that bar's open; the close is placed one bar after the block's last run.
ENTRY_BARS = (FIRST_RUN[0] - 1, SECOND_RUN[0] - 1)
CLOSE_BARS = (FIRST_RUN[-1] + 1, SECOND_RUN[-1] + 1)

_HEAD = f"""//@version=6
strategy("conditional extreme window", overlay = false, pyramiding = 7, use_bar_magnifier = false,
     default_qty_type = strategy.fixed, default_qty_value = 1,
     initial_capital = 1000000, margin_long = 100, margin_short = 100,
     process_orders_on_close = false, calc_on_order_fills = false, commission_value = 0, slippage = 0)
f(x) => na(x) ? "na" : str.tostring(x, "#.########")
int j = bar_index
bool armed = (j >= {FIRST_RUN[0]} and j <= {FIRST_RUN[-1]}) or (j >= {SECOND_RUN[0]} and j <= {SECOND_RUN[-1]})
"""
_ORDERS = f"""if j == {ENTRY_BARS[0]} or j == {ENTRY_BARS[1]}
    strategy.entry("open|" + str.tostring(j), strategy.long)
if j == {CLOSE_BARS[0]} or j == {CLOSE_BARS[1]}
    strategy.close_all(comment = "x")
"""
# The source on a bar the block runs, and the value it holds on every other
# bar.
_SOURCES = {
    "highest": f"float src = j == {EXTREME_BAR} ? 250.0 : (armed ? 200.0 + j : 900.0)\n",
    "lowest": f"float src = j == {EXTREME_BAR} ? 50.0 : (armed ? 300.0 - j : 10.0)\n",
}
# The call as an operand of a store, in an `if` nested in the block that runs
# only while the script is long.
_NESTED_OPERAND = {
    "highest": f"""if strategy.position_size > 0
    float trail = 1000000.0
    if armed
        trail := math.min(trail, ta.highest(src, {LENGTH}) + 0.25)
        strategy.entry("win|" + str.tostring(j) + "|" + f(trail), strategy.long)
""",
    "lowest": f"""if strategy.position_size > 0
    float trail = -1000000.0
    if armed
        trail := math.max(trail, ta.lowest(src, {LENGTH}) - 0.25)
        strategy.entry("win|" + str.tostring(j) + "|" + f(trail), strategy.long)
""",
}
# The control, the form #458 measured: a direct store in the then-body of a
# top-level `if`.
_DIRECT_STORE = {
    "highest": f"""float seen = na
if strategy.position_size > 0 and armed
    seen := ta.highest(src, {LENGTH})
    strategy.entry("win|" + str.tostring(j) + "|" + f(seen + 0.25), strategy.long)
""",
    "lowest": f"""float seen = na
if strategy.position_size > 0 and armed
    seen := ta.lowest(src, {LENGTH})
    strategy.entry("win|" + str.tostring(j) + "|" + f(seen - 0.25), strategy.long)
""",
}
# The call in an arm of `?:`, in a declaration of a block that runs while the
# script is long: only the chosen arm runs. The block also runs on the bar
# after each run, where the other arm is chosen: that bar is no execution of
# the call.
_IF_TERNARY_ARM = {
    "highest": f"""if strategy.position_size > 0
    float seen = armed ? ta.highest(src, {LENGTH}) : na
    if armed
        strategy.entry("win|" + str.tostring(j) + "|" + f(seen + 0.25), strategy.long)
""",
    "lowest": f"""if strategy.position_size > 0
    float seen = armed ? ta.lowest(src, {LENGTH}) : na
    if armed
        strategy.entry("win|" + str.tostring(j) + "|" + f(seen - 0.25), strategy.long)
""",
}
_SHAPES = {
    "nested-operand": _NESTED_OPERAND,
    "direct-store": _DIRECT_STORE,
    "if-ternary-arm": _IF_TERNARY_ARM,
}


def _script(family, shape):
    return _HEAD + _SOURCES[family] + _ORDERS + _SHAPES[shape][family]


def _source(family, bar):
    """The script's source on a bar the block runs."""
    if family == "highest":
        return 250.0 if bar == EXTREME_BAR else 200.0 + bar
    return 50.0 if bar == EXTREME_BAR else 300.0 - bar


def _expected_ids(family):
    """The entry of each stay, and for every execution the extreme of the
    call's last LENGTH executions with the script's offset."""
    extreme, offset = (max, 0.25) if family == "highest" else (min, -0.25)
    executions = [*FIRST_RUN, *SECOND_RUN]
    ids = [f"open|{bar}" for bar in ENTRY_BARS]
    for count, bar in enumerate(executions, start=1):
        window = executions[max(0, count - LENGTH):count]
        value = extreme(_source(family, executed) for executed in window) + offset
        ids.append(f"win|{bar}|{value:.2f}")
    return sorted(ids)


@pytest.mark.parametrize("family", ["highest", "lowest"])
@pytest.mark.parametrize("shape", list(_SHAPES))
def test_window_counts_the_call_executions_across_a_gap(tmp_path, shape, family):
    skip_if_no_engine_lib()
    engine = engine_root()
    assert engine is not None
    if not (engine / "scripts" / "run_strategy.py").is_file():
        pytest.skip(f"engine checkout {engine} has no scripts/run_strategy.py")

    gap = SECOND_RUN[0] - EXTREME_BAR
    assert gap % (LENGTH + 1) == 0, (
        f"NOT COMPARED: the gap is not a multiple of length + 1; gap={gap}, length={LENGTH}"
    )

    pine = tmp_path / "script.pine"
    pine.write_text(_script(family, shape), encoding="ascii")
    result = transpile_json(pine)
    assert result["ok"], result.get("diagnostics")
    build_strategy_library(result["cpp"], tmp_path)

    # The source, the gate and the orders use the bar index only. Supply
    # forty-five bars of one price and a positive tick; every order fits.
    start = int(datetime(2026, 11, 16, tzinfo=timezone.utc).timestamp()) * 1000
    feed = tmp_path / "chart.csv"
    with feed.open("w", encoding="ascii") as bars:
        bars.write("timestamp,open,high,low,close,volume\n")
        for bar in range(BARS):
            bars.write(f"{start + bar * 900_000},100,101,99,100,1000\n")
    trades = closed_trades(engine, tmp_path, feed, syminfo_metadata={"mintick": 0.01})
    actual = sorted(trade["entry_id"] for trade in trades)
    expected = _expected_ids(family)
    assert len(actual) == len(expected) == 12, (
        f"NOT COMPARED: expected 12 entries; expected={len(expected)}, native={len(actual)}"
    )
    # The block ran on the designed bars: the premise of the comparison.
    expected_keys = [entry.rsplit("|", 1)[0] if entry.startswith("win|") else entry
                     for entry in expected]
    native_keys = [entry.rsplit("|", 1)[0] if entry.startswith("win|") else entry
                   for entry in actual]
    assert native_keys == expected_keys, (
        f"NOT COMPARED: entry tags or bars differ; expected={expected_keys}, native={native_keys}"
    )
    differences = [
        f"last {LENGTH} executions={wanted}  native={got}"
        for wanted, got in zip(expected, actual, strict=True) if wanted != got
    ]
    assert not differences, (
        f"{len(differences)}/{len(expected)} ids differ (win|bar|value):\n"
        + "\n".join(differences)
    )
