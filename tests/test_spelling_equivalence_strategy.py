"""Strategy lowering depends on the values and operations of a script."""

import pytest

from pineforge_codegen import transpile_full
from tests.test_order_shapes import receipt


HEAD = '//@version=6\nstrategy("equivalent", process_orders_on_close=true)\n'


def test_row_238_empty_from_entry_value():
    def warnings(scope):
        result = transpile_full(
            HEAD + 'const string everyone = ""\n'
            + 'strategy.entry("L", strategy.long)\n'
            + f'strategy.exit("X", from_entry={scope}, limit=high)\n'
            + 'strategy.exit("X", "L", stop=low)\n'
        )
        assert result["cpp"]
        return [d.message for d in result["diagnostics"] if d.code == "PF-W2015"]

    direct = warnings('""')
    assert len(direct) == 1
    assert warnings("everyone") == direct


def test_row_716_immutable_price_finiteness():
    direct = receipt('strategy.entry("L", strategy.long, limit=close)')
    alias = receipt('c = close\nprice = c\nstrategy.entry("L", strategy.long, limit=price)')
    assert alias["calls"] == direct["calls"]
    assert direct["calls"][0]["limit"] == "never_na"
