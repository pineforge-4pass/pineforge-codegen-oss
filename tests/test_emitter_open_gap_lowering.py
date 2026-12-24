"""A script function with a visual name still supplies its return value."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer.tables import SKIP_FUNCS
from pineforge_codegen.codegen.tables import SKIP_FUNC_NAMES
from pineforge_codegen.errors import CompileError
from tests._compile import skip_if_no_engine_lib
from tests._e2e import build_strategy_library, closed_trades, engine_root


# Visual spellings for which the analyzer can bind a bare script function.
NAMES = sorted(SKIP_FUNC_NAMES - SKIP_FUNCS)
HEADER = '//@version=6\nstrategy("Function value")\n'


def _source(name, call):
    return (
        HEADER
        + f"{name}(float amount) => amount + 1.0\n"
        + f"float direct = {call}\n"
        + f"float quantity = 1.0 + {call}\n"
        + 'if bar_index % 4 == 0 and direct > 0\n'
        + '    strategy.entry("entry", strategy.long, qty = quantity)\n'
        + 'if bar_index % 4 == 2\n'
        + '    strategy.close("entry")\n'
    )


@pytest.mark.parametrize("name", NAMES)
def test_bound_function_supplies_the_direct_and_nested_value(name):
    call = f"{name}(3.0)"
    # The declared function gets a private name; the built-in keeps its own.
    bound = f"pf_user_{call}"
    # The analyzer visits this statement before registering the definition. The built-in
    # is held to its arguments: a bar needs four prices.
    prices = "open, high, low, close" if name == "plotbar" else "close"
    source = _source(name, call).replace(HEADER, HEADER + f"{name}({prices})\n", 1)
    cpp = transpile(source)
    assert f"{name}(current_bar_.close)" not in cpp
    assert f"direct = {bound};" in cpp
    assert f"quantity = (1.0 + {bound});" in cpp


def test_array_element_before_the_definition_keeps_the_builtin():
    name = NAMES[0]
    # A name means the built-in until the script's own definition.
    source = (
        HEADER
        + f"readValue() => array.get(array.from({name}()), 0)\n"
        + f'{name}() => "bound"\n'
        + "observed = readValue()\n"
    )
    # expectation corrected: converted without a call of the script's function -> refused,
    # because the built-in is held to its arguments, and TradingView asks for a series here.
    with pytest.raises(CompileError, match=f"{name} is missing its argument 'series'"):
        transpile(source)


def test_array_element_after_the_definition_uses_the_declared_function():
    name = NAMES[0]
    source = (
        HEADER
        + f'{name}() => "bound"\n'
        + f"readValue() => array.get(array.from({name}()), 0)\n"
        + "observed = readValue()\n"
    )
    assert f"std::vector<std::string>{{pf_user_{name}()}}" in transpile(source)


def test_bound_function_trades_match_its_literal_value(tmp_path):
    skip_if_no_engine_lib()
    engine = engine_root()
    name = NAMES[0]
    feed = tmp_path / "bars.csv"
    rows = ["timestamp,open,high,low,close,volume"]
    for i in range(12):
        price = 20 + i
        rows.append(f"{(30000000 + i) * 60000},{price},{price + 2},{price - 1},{price + 1},10")
    feed.write_text("\n".join(rows) + "\n", encoding="utf-8")

    trades = {}
    for label, value in (("call", f"{name}(3.0)"), ("literal", "4.0")):
        work = tmp_path / label
        work.mkdir()
        build_strategy_library(transpile(_source(name, value)), work)
        trades[label] = closed_trades(
            engine, work, feed, input_tf="1", script_tf="1",
            syminfo_strings={"tickerid": "AAA:XXX"},
        )
    actual, expected = trades["call"], trades["literal"]
    assert len(actual) == len(expected) and len(expected) > 0, (
        f"NOT COMPARED: closed trades: call={len(actual)}, literal={len(expected)}"
    )
    assert actual == expected
