"""Forwarding of strategy(backtest_fill_limits_assumption=N) to PineStrategyConfig."""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import CompileError
from tests.test_source_host_config_codegen import _constructor
from tests.test_strategy_capabilities import emitted_receipt


def _source(declaration: str, prefix: str = "") -> str:
    return f"//@version=6\n{prefix}{declaration}\n"


@pytest.mark.parametrize(
    ("declaration", "prefix"),
    [
        pytest.param(
            'strategy("Fill limits", backtest_fill_limits_assumption=3)',
            "",
            id="literal",
        ),
        pytest.param(
            'strategy("Fill limits", backtest_fill_limits_assumption=TICKS)',
            "const int TICKS = 3\n",
            id="const-alias",
        ),
        pytest.param(
            'strategy("Fill limits", backtest_fill_limits_assumption=1 + 2)',
            "",
            id="const-expr",
        ),
        pytest.param(
            'strategy("Fill limits", backtest_fill_limits_assumption=6 / 2)',
            "",
            id="integral-float",
        ),
        pytest.param(
            'strategy("Fill limits", "FL", true, format.inherit, 2, '
            "scale.right, 0, false, false, 500, 3)",
            "",
            id="positional",
        ),
    ],
)
def test_positive_fill_limits_assumption_sets_config_value(declaration, prefix):
    source = _source(declaration, prefix=prefix)
    result = transpile_full(source)
    cpp = result["cpp"]
    assert "cfg.backtest_fill_limits_assumption = 3;" in _constructor(cpp)
    receipt = emitted_receipt(source)
    assert receipt["declarations"]["backtest_fill_limits_assumption"] == 3
    assert "backtest_fill_limits_assumption" not in receipt["unresolved"]


@pytest.mark.parametrize(
    "declaration",
    [
        pytest.param(
            'strategy("Fill limits", backtest_fill_limits_assumption=0)',
            id="literal-zero",
        ),
        pytest.param(
            'strategy("Fill limits", backtest_fill_limits_assumption=2 - 2)',
            id="expr-zero",
        ),
    ],
)
def test_zero_or_absent_fill_limits_assumption_emits_nothing_new(declaration):
    absent_source = _source('strategy("Fill limits")')
    zero_source = _source(declaration)
    absent_cpp = transpile(absent_source)
    zero_cpp = transpile(zero_source)
    assert "cfg.backtest_fill_limits_assumption" not in absent_cpp
    assert "cfg.backtest_fill_limits_assumption" not in zero_cpp
    assert zero_cpp == absent_cpp
    assert emitted_receipt(absent_source)["declarations"]["backtest_fill_limits_assumption"] == 0
    assert emitted_receipt(zero_source)["declarations"]["backtest_fill_limits_assumption"] == 0


# TradingView's compiler: 'Invalid value "-1" ... It must be between 0 and
# 1000000', and for a fraction 'An argument of "literal float" type was used but
# a "const int" is expected'.
@pytest.mark.parametrize(
    ("value", "reason"),
    [
        pytest.param("-1", "between 0 and 1000000", id="negative-one"),
        pytest.param("-3", "between 0 and 1000000", id="negative-three"),
        pytest.param("1.5", 'a "const int" is expected', id="non-integer-positive"),
        pytest.param("-0.5", 'a "const int" is expected', id="non-integer-negative"),
    ],
)
def test_negative_or_non_integer_fill_limits_assumption_is_refused(value, reason):
    with pytest.raises(CompileError) as refused:
        transpile(_source(
            f'strategy("Fill limits", backtest_fill_limits_assumption={value})'
        ))
    assert reason in str(refused.value)
