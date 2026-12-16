"""Strategy lowering depends on the values and operations of a script."""

import re
from textwrap import indent

import pytest

from pineforge_codegen import transpile, transpile_full
from tests.test_order_shapes import receipt
from tests.test_strategy_capabilities import emitted_confirmed_receipt


HEAD = '//@version=6\nstrategy("equivalent", process_orders_on_close=true)\n'
PROFIT = "p = strategy.closedtrades.profit(i)\ntotal += p\n"


def _scan(body=PROFIT, *, prefix="", guard="strategy.closedtrades > 0",
          start="0", end="strategy.closedtrades - 1"):
    return transpile(
        HEAD + prefix + "float total = 0.0\n"
        + f"if {guard}\n    for i = {start} to {end}\n"
        + indent(body, "        ") + "plot(total)\n"
    )


def _steps(cpp):
    return re.findall(r"auto (\w+)step = \[&\]\(", cpp)


def _same_fold(first, second):
    # The settled prefix has one row step, shared by the prefix and tail.
    assert _steps(first) == _steps(second) == ["_pf_ctf0_"]


def test_row_14_closed_trade_accessor_inventory():
    # Adding an unused row read cannot change the count reduction.
    count = "total += 1\n"
    _same_fold(_scan(count), _scan("fee = strategy.closedtrades.commission(i)\n" + count))


@pytest.mark.parametrize("name", ["_pf_ctfUnrelated", "_pf_ctf0_step"])
def test_row_17_fold_temporary_hygiene(name):
    ordinary = _scan(prefix="other = close\n")
    renamed = _scan(prefix=f"{name} = close\n")
    assert len(_steps(ordinary)) == len(_steps(renamed)) == 1
    assert _steps(renamed)[0] + "step" != name


@pytest.mark.parametrize("guard", ["strategy.closedtrades >= 1", "0 < strategy.closedtrades"])
def test_row_18_positive_count_guard(guard):
    _same_fold(_scan(), _scan(guard=guard))


def test_row_19_constant_lower_bound():
    _same_fold(_scan(), _scan(prefix="const int first = 2 - 2\n", start="first"))


def test_row_20_last_closed_trade_bound():
    _same_fold(_scan(), _scan(prefix="const int offset = -1\n", end="offset + strategy.closedtrades"))


def test_row_21_row_local_comparison():
    body = "p = strategy.closedtrades.profit(i)\nif p > 0\n    total += p\n"
    _same_fold(_scan(body), _scan(body.replace("> 0", "> floorValue"),
                                 prefix="const float floorValue = 0.0\n"))


def test_row_22_direct_row_comparison():
    body = 'if strategy.closedtrades.entry_id(i) == "L"\n    total += 1\n'
    _same_fold(_scan(body), _scan(body.replace('"L"', "wanted"), prefix='wanted = "L"\n'))


def test_row_24_direct_row_addend():
    _same_fold(_scan(), _scan("total += strategy.closedtrades.profit(i)\n"))


def _comparison(expression, prefix=""):
    cpp = transpile(HEAD + prefix + f"result = {expression}\n")
    result, = (rhs for rhs in re.findall(r"\bresult = ([^;\n]+);", cpp)
               if "==" in rhs or "_equals(" in rhs)
    return result


def test_row_847_closed_trade_text_value():
    direct = _comparison('strategy.closedtrades.entry_id(0) == "L"')
    alias = _comparison("wanted == strategy.closedtrades.entry_id(0)", 'const string wanted = "L"\n')
    assert alias == direct
    assert "closed_trade_entry_id_equals(" in direct


def test_row_1517_stored_closed_trade_result():
    direct = _comparison('strategy.closedtrades.exit_comment(0) == "done"')
    stored = _comparison('note == "done"', "note = strategy.closedtrades.exit_comment(0)\n")
    assert stored == direct
    assert "closed_trade_exit_comment_equals(" in direct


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


@pytest.mark.parametrize("call, defaults, shape", [
    ('strategy.entry("L", strategy.long', ', comment=""', "entry:market"),
    ('strategy.entry("L", strategy.long', ', comment=emptyText', "entry:market"),
    ('strategy.entry("L", strategy.long', ', qty=na, limit=na, stop=na', "entry:market"),
    ('strategy.exit("X", stop=low', ', qty_percent=100', "exit:stop"),
    ('strategy.close_all(', '""', "close:market"),
])
def test_row_722_bound_default_order_arguments(call, defaults, shape):
    prefix = HEAD + 'const string emptyText = ""\n' + call
    direct = emitted_confirmed_receipt(prefix + ")")
    explicit = emitted_confirmed_receipt(prefix + defaults + ")")
    assert explicit == direct
    assert direct["orders"] == [shape]
