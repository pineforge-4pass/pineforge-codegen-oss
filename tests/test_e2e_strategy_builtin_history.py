"""A strategy variable's history agrees with the history of its scalar value."""

import math

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import skip_if_no_engine_lib
from tests._e2e import Build, engine_root, execute, same


BARS = 40
OPEN_TRADES = """//@version=6
strategy("history read: opentrades", overlay = true, pyramiding = 2, default_qty_type = strategy.fixed, default_qty_value = 1)
if bar_index == 5
    strategy.entry("A", strategy.long)
if bar_index == 8
    strategy.entry("B", strategy.long)
if bar_index == 15
    strategy.close_all()
cur = strategy.opentrades
hist = strategy.opentrades[1]
mismatch = bar_index > 0 and (na(hist) or hist != cur[1])
plot(mismatch ? 1 : 0, "mismatch")
plot(hist, "hist")
plot(cur[1], "ref")
// @pf-trace mismatch=mismatch ? 1 : 0
// @pf-trace hist=hist
// @pf-trace ref=cur[1]
"""

AVERAGE_PRICE = """//@version=6
strategy("history read: position_avg_price", overlay = true, default_qty_type = strategy.fixed, default_qty_value = 1)
if bar_index == 5
    strategy.entry("A", strategy.long)
if bar_index == 12
    strategy.close("A")
if bar_index == 20
    strategy.entry("A", strategy.long)
if bar_index == 25
    strategy.close("A")
cur = strategy.position_avg_price
hist = strategy.position_avg_price[1]
ref = cur[1]
mismatch = bar_index > 0 and (na(ref) ? not na(hist) : (na(hist) or hist != ref))
plot(mismatch ? 1 : 0, "mismatch")
plot(hist, "hist")
plot(ref, "ref")
// @pf-trace mismatch=mismatch ? 1 : 0
// @pf-trace hist=hist
// @pf-trace ref=ref
"""

NUMERIC_MEMBERS = (
    "position_size", "position_avg_price", "opentrades", "closedtrades",
    "wintrades", "losstrades", "eventrades", "equity", "initial_capital",
    "netprofit", "netprofit_percent", "openprofit", "openprofit_percent",
    "grossprofit", "grossloss", "grossprofit_percent", "grossloss_percent",
    "max_contracts_held_all", "max_contracts_held_long",
    "max_contracts_held_short", "max_drawdown", "max_drawdown_percent",
    "max_runup", "max_runup_percent", "avg_trade", "avg_trade_percent",
    "avg_winning_trade", "avg_losing_trade", "avg_winning_trade_percent",
    "avg_losing_trade_percent", "margin_liquidation_price",
)

ORDERS = """//@version=6
strategy("history read: numeric strategy variables", pyramiding = 2,
    initial_capital = 100, default_qty_type = strategy.fixed,
    default_qty_value = 1, margin_long = 25, margin_short = 25,
    process_orders_on_close = false, calc_on_order_fills = false)
if bar_index == 5
    strategy.entry("A", strategy.long)
if bar_index == 8
    strategy.entry("B", strategy.long)
if bar_index == 15
    strategy.close_all()
if bar_index == 17
    strategy.entry("C", strategy.short)
if bar_index == 21
    strategy.close("C")
if bar_index == 23
    strategy.entry("D", strategy.long)
if bar_index == 27
    strategy.close("D")
"""


def _read(member):
    return f"""cur_{member} = strategy.{member}
hist_{member} = strategy.{member}[1]
ref_{member} = cur_{member}[1]
mismatch_{member} = bar_index > 0 and (na(ref_{member}) ? not na(hist_{member}) : (na(hist_{member}) or hist_{member} != ref_{member}))
plot(mismatch_{member} ? 1 : 0, "{member}")
// @pf-trace mismatch_{member}=mismatch_{member} ? 1 : 0
// @pf-trace hist_{member}=hist_{member}
// @pf-trace ref_{member}=ref_{member}
"""


def _run(tmp_path, source):
    skip_if_no_engine_lib()
    engine = engine_root()
    assert engine is not None
    runner = engine / "scripts" / "run_strategy.py"
    if not runner.is_file():
        pytest.skip(f"NOT COMPARED: expected {runner} to be a file, got missing")
    feed = tmp_path / "bars.csv"
    rows = ["timestamp,open,high,low,close,volume\n"]
    for bar in range(BARS):
        # Gentle drift with equal opens for the last entry and exit.
        price = 100.0 + (min(bar, 23) + max(bar - 28, 0)) * 0.25
        stamp = 1_704_067_200_000 + bar * 900_000
        rows.append(f"{stamp},{price},{price + 0.5},{price - 0.5},{price + 0.125},1000\n")
    feed.write_text("".join(rows), encoding="utf-8")
    outcome = execute(engine, feed, tmp_path / "run", Build(source, trace=True))
    assert outcome.error is None, (
        f"NOT COMPARED: expected a successful run, got {outcome.error}"
    )
    return outcome.traces["default"]


def _series(records, name):
    rows = [row for row in records if row["name"] == name]
    bars = [row["bar_index"] for row in rows]
    expected = list(range(BARS))
    assert bars == expected, (
        f"NOT COMPARED: {name} expected {BARS} bars {expected}, "
        f"got {len(bars)} bars {bars}"
    )
    return [row["value"] for row in rows]


def _display(value):
    return "na" if math.isnan(value) else f"{value:g}"


def _first_mismatch(records, member, *, suffix="", witnesses=()):
    mismatch = _series(records, f"mismatch{suffix}")
    hist = _series(records, f"hist{suffix}")
    ref = _series(records, f"ref{suffix}")
    for bar, expected in witnesses:
        assert same(ref[bar], expected), (
            f"NOT COMPARED: {member} bar {bar} expected ref {_display(expected)}, "
            f"got {_display(ref[bar])}"
        )
    for bar, value in enumerate(mismatch):
        if value != 0:
            return f"{member} bar {bar}: hist {_display(hist[bar])} where ref {_display(ref[bar])}"
    return None


def test_open_trades_history_counts_both_open_trades(tmp_path):
    records = _run(tmp_path, OPEN_TRADES)
    first = _first_mismatch(records, "opentrades", witnesses=((10, 2),))
    assert first is None, first


def test_average_price_history_keeps_flat_and_held_values(tmp_path):
    records = _run(tmp_path, AVERAGE_PRICE)
    nan = float("nan")
    first = _first_mismatch(
        records, "position_avg_price",
        witnesses=((1, nan), (7, 101.5), (14, nan), (22, 105.25), (27, nan)),
    )
    assert first is None, first


def test_numeric_strategy_history_matches_scalar_history(tmp_path):
    records = _run(tmp_path, ORDERS + "".join(map(_read, NUMERIC_MEMBERS)))
    problems = [
        first for member in NUMERIC_MEMBERS
        if (first := _first_mismatch(records, member, suffix=f"_{member}")) is not None
    ]
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("statement, column", [
    ("log.info(strategy.no_such_variable)", 10),
    ("previous = strategy.no_such_variable[1]", 12),
])
def test_a_variable_that_strategy_does_not_have_is_refused(statement, column):
    # expectation corrected: both compile -> each is refused at the name, because TradingView
    # has no such variable and nothing is made up for it ("Never emit a placeholder",
    # CLAUDE.md, "Emission invariant").
    with pytest.raises(CompileError) as caught:
        transpile(f'//@version=6\nstrategy("Unknown strategy variable")\n{statement}\n')
    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == "PF-E5105"
    assert (diagnostic.location.line, diagnostic.location.col) == (3, column)
