"""Frontend selection happens at construction; risk limits stay statements.

Only transpilation and C++ compile-only checks run here. Native lifecycle and
real C metadata forwarding are tested by the engine's literal C++ fixtures.
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import compile_cpp


_SOURCES = [
    '//@version=6\nstrategy("empty")\nplot(close)\n',
    '//@version=6\nstrategy("ta")\nx = ta.sma(close, 3)\nplot(x)\n',
    '''//@version=6
strategy("cap declaration")
limit = input.int(2)
strategy.risk.max_intraday_filled_orders(limit)
strategy.entry("E", strategy.long)
''',
    '''//@version=6
strategy("ordered cap declarations")
strategy.risk.max_intraday_filled_orders(3)
strategy.risk.max_intraday_filled_orders(4)
strategy.risk.max_intraday_filled_orders(3)
''',
]


@pytest.mark.parametrize("source", _SOURCES)
def test_constructor_explicitly_selects_pines_order_rules(source):
    cpp = transpile(source)
    constructor = cpp.split("explicit GeneratedStrategy()", 1)[1].split(
        "void set_strategy_override", 1
    )[0]
    assert "enable_pine_intraday_cap" not in cpp
    assert cpp.count("attach_pine_execution_adapter();") == 1
    assert (
        "        pineforge::source::PineStrategyHost::attach_pine_execution_adapter();\n"
    ) in constructor
    assert "max_intraday_filled_orders_ =" not in constructor
    compile_cpp(cpp, label="pine-cap-explicit-constructor")


def test_risk_limit_is_still_in_on_bar_after_constructor():
    cpp = transpile(_SOURCES[2])
    select = cpp.index("attach_pine_execution_adapter();")
    on_bar = cpp.index("void on_source_bar(")
    statement = cpp.index("set_pine_risk_max_intraday_filled_orders((int)(limit));")
    assert select < on_bar < statement
    # The second call sets the limit before the first bar.
    assert cpp.count("set_pine_risk_max_intraday_filled_orders(") == 2


def test_multiple_risk_limits_keep_source_order_and_do_not_reset_attachment():
    cpp = transpile(_SOURCES[3])
    statements = [
        line.strip() for line in cpp.splitlines()
        if "set_pine_risk_max_intraday_filled_orders(" in line
    ]
    # Once before the first bar and once in on_bar.
    assert statements == [
        "set_pine_risk_max_intraday_filled_orders((int)(3));",
        "set_pine_risk_max_intraday_filled_orders((int)(4));",
        "set_pine_risk_max_intraday_filled_orders((int)(3));",
    ] * 2
    assert cpp.count("attach_pine_execution_adapter();") == 1


def test_method_name_shadow():
    source = """//@version=6
strategy("execution method shadow")
attach_pine_execution_adapter = input.int(2)
strategy.risk.max_intraday_filled_orders(attach_pine_execution_adapter)
"""
    cpp = transpile(source)
    assert "pineforge::source::PineStrategyHost::attach_pine_execution_adapter();" in cpp
    compile_cpp(cpp, label="pine-execution-method-shadow")


def test_execution_attachment_is_before_metadata_and_not_in_script_reset():
    cpp = transpile(_SOURCES[0])
    constructor = cpp.split("explicit GeneratedStrategy()", 1)[1].split(
        "void set_strategy_override", 1)[0]
    assert "attach_pine_execution_adapter();" in constructor
    assert cpp.count("attach_pine_execution_adapter();") == 1
    assert "set_syminfo_metadata(" not in constructor
    # Runtime metadata is supplied by the host after strategy_create returns.
    # A converter release works with one engine release only (CLAUDE.md, invariant 1).
    assert "*out = new GeneratedStrategy();" in cpp
