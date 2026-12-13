"""A literal strategy.exit ID used for both one entry and all entries."""

import pytest

from pineforge_codegen import transpile_full
from pineforge_codegen.errors import Level


CODE = "PF-W2015"
PREAMBLE = """\
//@version=6
strategy("Same exit id, two forms", overlay = true)
if ta.crossover(ta.sma(close, 10), ta.sma(close, 30))
    strategy.entry("Long", strategy.long)
"""


def _warnings(body):
    out = transpile_full(PREAMBLE + body, filename="exits.pine")
    assert out["cpp"]
    assert not any(d.level == Level.ERROR for d in out["diagnostics"])
    return [d for d in out["diagnostics"] if d.code == CODE]


@pytest.mark.parametrize("body", [
    pytest.param(
        'strategy.exit("Exit", from_entry = "Long", profit = 100, loss = 50)\n'
        'strategy.exit("Exit", profit = 200)\n',
        id="keyword",
    ),
    pytest.param(
        'strategy.exit("Exit", "Long", profit = 100)\n'
        'strategy.exit("Exit", profit = 200)\n',
        id="positional",
    ),
    pytest.param(
        'strategy.exit("Exit", from_entry = "", profit = 100)\n'
        'strategy.exit("Exit", from_entry = "Long", profit = 200)\n',
        id="empty-default",
    ),
])
def test_mixed_from_entry_warns_once(body):
    [warning] = _warnings(body)
    assert warning.level == Level.WARNING
    assert 'ID "Exit"' in warning.message
    assert "lines 5 and 6" in warning.message
    assert "with and without from_entry" in warning.message
    assert "results may differ from TradingView" in warning.message
    assert '"Known differences from TradingView" in the 2.0.0 release notes' in warning.message


def test_each_mixed_id_lists_all_its_calls():
    warnings = _warnings(
        'strategy.exit(id = "A", profit = 100)\n'
        'strategy.exit("B", "Long", profit = 100)\n'
        'if close > open\n'
        '    strategy.exit("A", from_entry = "Long", profit = 200)\n'
        'strategy.exit("B", profit = 200)\n'
        'strategy.exit("A", profit = 300)\n'
    )
    assert [d.args for d in warnings] == [
        {"id": "A", "lines": "5, 8 and 10"},
        {"id": "B", "lines": "6 and 9"},
    ]


@pytest.mark.parametrize("body", [
    pytest.param(
        'strategy.exit("Exit", "Long", profit = 100)\n'
        'strategy.exit("Exit", from_entry = "Long", profit = 200)\n',
        id="both-with",
    ),
    pytest.param(
        'strategy.exit("Exit", profit = 100)\n'
        'strategy.exit("Exit", profit = 200)\n',
        id="both-without",
    ),
    pytest.param(
        'strategy.exit("Exit", "", profit = 100)\n'
        'strategy.exit("Exit", profit = 200)\n',
        id="empty-and-omitted",
    ),
    pytest.param(
        'strategy.exit("First", "Long", profit = 100)\n'
        'strategy.exit("Second", profit = 200)\n',
        id="different-ids",
    ),
    pytest.param(
        'exitId = "Exit"\n'
        'strategy.exit(exitId, "Long", profit = 100)\n'
        'strategy.exit(exitId, profit = 200)\n',
        id="variable-id",
    ),
    pytest.param(
        'strategy.exit("Ex" + "it", "Long", profit = 100)\n'
        'strategy.exit("Exit", profit = 200)\n',
        id="expression-id",
    ),
])
def test_no_mixed_literal_id(body):
    assert _warnings(body) == []
