"""#458: all four conditional lengths and the three controls of one script.

Its sources and its gate read the time alone, so the name of every order follows from the rule: in
a block that runs on some bars only, ``ta.lowest`` and ``ta.highest`` go over the last five runs of
the block. TradingView gave the orders the same names.
"""

from datetime import datetime, timezone
from pathlib import Path

import pytest

from tests._compile import skip_if_no_engine_lib
from tests._e2e import build_strategy_library, closed_trades, engine_root, transpile_json
from tests._private_fixtures import fixture_path


FIXTURE = Path(__file__).parent / "fixtures" / "issue_458"


def names_by_the_rule() -> list[str]:
    """``tag|bar|lowest|highest`` of the seven orders on each of the block's ten bars."""
    block = [j for j in range(9, 49) if j % 9 in (0, 2)]

    def low(j: int) -> int:
        return 100 + j if j in block else 20 + 5 * j % 13

    def high(j: int) -> int:
        return 300 - j if j in block else 400 + 5 * j % 13

    names = []
    for run, j in enumerate(block):
        # This bar alone, the last five bars, and the last five runs of the block: once as the
        # script keeps them itself, and once for each way to write the length.
        seen = {"src": [j], "bar": range(j - 4, j + 1)} | dict.fromkeys(
            ("exe", "lit", "inp", "ser", "sim"), block[max(0, run - 4):run + 1])
        names += [f"{tag}|{j}|{min(map(low, bars))}|{max(map(high, bars))}"
                  for tag, bars in seen.items()]
    return sorted(names)


def test_the_recorded_names_follow_the_rule():
    recorded = fixture_path(FIXTURE / "tv-458-ids.txt").read_text(encoding="ascii").splitlines()
    assert recorded == names_by_the_rule()


def test_last_five_executions(tmp_path):
    skip_if_no_engine_lib()
    engine = engine_root()
    assert engine is not None
    if not (engine / "scripts" / "run_strategy.py").is_file():
        pytest.skip(f"engine checkout {engine} has no scripts/run_strategy.py")

    result = transpile_json(FIXTURE / "probe-458.pine")
    assert result["ok"], result.get("diagnostics")
    build_strategy_library(result["cpp"], tmp_path)

    # The two sources and the gate use time only. Supply the fixture's 96
    # chart bars and a positive tick. All seven orders fit at this price.
    start = int(datetime(2026, 11, 16, tzinfo=timezone.utc).timestamp()) * 1000
    feed = tmp_path / "chart.csv"
    with feed.open("w", encoding="ascii") as bars:
        bars.write("timestamp,open,high,low,close,volume\n")
        for j in range(96):
            bars.write(f"{start + j * 900_000},100,101,99,100,1000\n")
    trades = closed_trades(engine, tmp_path, feed, syminfo_metadata={"mintick": 0.01})
    actual = sorted(trade["entry_id"] for trade in trades)
    expected = names_by_the_rule()
    assert len(actual) == len(expected) == 70, (
        f"NOT COMPARED: expected 70 entries; rule={len(expected)}, native={len(actual)}"
    )
    rule_keys = [entry.rsplit("|", 2)[0] for entry in expected]
    native_keys = [entry.rsplit("|", 2)[0] for entry in actual]
    assert native_keys == rule_keys, (
        f"NOT COMPARED: entry tags or offsets differ; rule={rule_keys}, native={native_keys}"
    )
    assert actual == expected
