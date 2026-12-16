"""color.from_gradient evaluates its arguments and returns a packed colour.

TradingView evaluates each
argument once per execution, in parameter order, whether written by
position or by keyword.

The tape of ``fixtures/open_items_tv/from_gradient_args`` (TradingView export)
spells each counting probe's lag behind ``bar_index + 1`` (0: once per
bar), by position and by keyword, and a helper's series stored on every
bar; the replay compares every exit comment.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._e2e import Build, execute_all, ok, skip_unless_e2e_env
from tests._tv_tapes import FIXTURES, exit_misses, tape, window_feed


def test_the_from_gradient_tape_replays(tmp_path):
    engine = skip_unless_e2e_env()
    feed = window_feed(engine, tmp_path)
    runs = execute_all(engine, feed, tmp_path, {
        "from_gradient_args": Build((FIXTURES / "from_gradient_args.pine").read_text())})
    ok(runs, "from_gradient_args")
    trades = tape("from_gradient_args")
    assert len(trades) == 7
    misses = exit_misses(engine, tmp_path / "from_gradient_args", feed, trades)
    assert not misses, misses[:3]


HEAD = ('//@version=6\nstrategy("from_gradient", overlay = true)\n'
        "f(float v) => v * 2\n")


def _assignment(body: str) -> str:
    cpp = transpile(HEAD + body + "\nif close > open\n    strategy.entry(\"L\", strategy.long)\n")
    return next(l.strip() for l in cpp.splitlines() if l.strip().startswith("c = "))


def test_plain_reads_supply_the_gradient_channels():
    line = _assignment("c = color.from_gradient(close, low, high, color.red, color.green)")
    for value in ("current_bar_.close", "current_bar_.low", "current_bar_.high",
                  "pine_color::red", "pine_color::green"):
        assert line.count(value) == 1
    assert "return _pf_packed;" in line


@pytest.mark.parametrize("call", [
    "color.from_gradient(f(close), f(low), f(high), color.red, color.green)",
    "color.from_gradient(top_value = f(high), value = f(close), bottom_value = f(low), "
    "bottom_color = color.red, top_color = color.green)",
])
def test_each_argument_runs_once_in_parameter_order(call):
    line = _assignment(f"c = {call}")
    assert line.count("f(current_bar_.") == 3
    assert (line.index("f(current_bar_.close)") < line.index("f(current_bar_.low)")
            < line.index("f(current_bar_.high)"))
    assert "return _pf_packed;" in line
