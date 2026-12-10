"""Preserve strategy.order entry comments in the engine's closed trades."""

from pineforge_codegen import transpile_full
from tests._compile import skip_if_no_engine_lib
from tests._e2e import build_strategy_library, closed_trades, engine_root


SOURCE = """//@version=6
strategy("Order comments")
if bar_index == 0 and strategy.position_size == 0
    strategy.order("M", strategy.long, 1, comment = "Market entry")
if bar_index == 2 and strategy.position_size > 0
    strategy.close("M")
if bar_index == 4 and strategy.position_size == 0
    strategy.order("N", strategy.long, 1)
if bar_index == 6 and strategy.position_size > 0
    strategy.close("N")
"""


def test_order_comment_emission():
    """Only the generated call with a supplied comment has the extra argument."""
    cpp = transpile_full(SOURCE)["cpp"]
    calls = [line.strip() for line in cpp.splitlines()
             if line.strip().startswith("strategy_order(")]
    assert len(calls) == 2, (
        f"NOT COMPARED: expected 2 strategy_order calls, got {len(calls)}: {calls}")
    assert calls[1] == (
        'strategy_order(std::string("N"), true, 1, na<double>(), na<double>(), "", 0);')
    assert calls[0] == (
        'strategy_order(std::string("M"), true, 1, na<double>(), na<double>(), "", 0, '
        'std::string("Market entry"));')


def test_order_comment_passes_the_support_check():
    """The support checker emits no diagnostic for the comment parameter."""
    diagnostics = transpile_full(SOURCE)["diagnostics"]
    assert not [d.message for d in diagnostics
                if d.message.startswith("strategy.order parameter 'comment' ")]


FORMATTED_SOURCE = """//@version=6
strategy("Order comments")
strategy.order("F", strategy.long, 1, comment = str.format("{0}", close))
"""


def test_order_formatted_comment_emission():
    # checks generated C++ only; it does not observe a platform result
    cpp = transpile_full(FORMATTED_SOURCE)["cpp"]
    calls = [line.strip() for line in cpp.splitlines()
             if line.strip().startswith("strategy_order(")]
    assert len(calls) == 1, (
        f"NOT COMPARED: expected 1 strategy_order call, got {len(calls)}: {calls}")
    assert "pine_str_format_tv(" in calls[0]
    assert "_PFTvFormatValue(" in calls[0]


REPLAY_SOURCE = """//@version=6
strategy("Order comments")
if bar_index == 0 and strategy.position_size == 0
    strategy.order("M", strategy.long, 1, comment = "Market entry")
if bar_index == 2 and strategy.position_size > 0
    strategy.close("M", comment = strategy.opentrades.entry_comment(0))
if bar_index == 4 and strategy.position_size == 0
    strategy.order("N", strategy.long, 1)
if bar_index == 6 and strategy.position_size > 0
    strategy.close("N", comment = strategy.opentrades.entry_comment(0))
"""


def test_order_entry_comments(tmp_path):
    """The engine replay carries the supplied entry comment into the close."""
    skip_if_no_engine_lib()
    build_strategy_library(transpile_full(REPLAY_SOURCE)["cpp"], tmp_path)
    feed = tmp_path / "bars.csv"
    rows = ["timestamp,open,high,low,close,volume"]
    for bar in range(10):
        time = 1704067200000 + bar * 300000
        rows.append(f"{time},100,101,99,100,10")
    feed.write_text("\n".join(rows) + "\n", encoding="utf-8")

    trades = closed_trades(engine_root(), tmp_path, feed,
                           syminfo_metadata={"mintick": 1})
    assert len(trades) == 2, (
        f"NOT COMPARED: expected 2 closed trades, got {len(trades)}: {trades}")
    ids = [trade["entry_id"] for trade in trades]
    assert ids == ["M", "N"], f"NOT COMPARED: expected entries ['M', 'N'], got {ids}"
    assert "exit_comment" in trades[0], (
        f"NOT COMPARED: expected exit_comment in M's trade, got fields {sorted(trades[0])}")
    assert trades[0]["exit_comment"] == "Market entry"
    # NOT COMPARED: N's comment; the path from adapter_.close to fill.comment is not shown.
