"""Keyword-named first arguments for strategy.risk.* setters."""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile


def _risk_setter_lines(call: str) -> list[str]:
    cpp = transpile(
        '//@version=6\n'
        'strategy("risk keyword binding")\n'
        f"{call}\n"
    )
    return [
        line.strip()
        for line in cpp.splitlines()
        if line.lstrip().startswith("set_pine_risk_")
    ]


@pytest.mark.parametrize(
    ("positional", "named", "expected_prefix", "count"),
    [
        (
            "strategy.risk.allow_entry_in(strategy.direction.long)",
            "strategy.risk.allow_entry_in(value = strategy.direction.long)",
            "set_pine_risk_direction(", 2,  # setup and callback
        ),
        (
            "strategy.risk.max_cons_loss_days(2)",
            "strategy.risk.max_cons_loss_days(count = 2)",
            "set_pine_risk_max_cons_loss_days(", 2,
        ),
        (
            "strategy.risk.max_intraday_filled_orders(6)",
            "strategy.risk.max_intraday_filled_orders(count = 6)",
            "set_pine_risk_max_intraday_filled_orders(", 2,
        ),
        (
            "strategy.risk.max_position_size(7.0)",
            "strategy.risk.max_position_size(contracts = 7.0)",
            "set_pine_risk_max_position_size(", 2,
        ),
        (
            "strategy.risk.max_drawdown(3.0, strategy.cash)",
            "strategy.risk.max_drawdown(value = 3.0, type = strategy.cash)",
            "set_pine_risk_max_drawdown(", 2,
        ),
        (
            "strategy.risk.max_intraday_loss(5.0, strategy.cash)",
            "strategy.risk.max_intraday_loss(value = 5.0, type = strategy.cash)",
            "set_pine_risk_max_intraday_loss(", 2,
        ),
    ],
    ids=[
        "allow_entry_in",
        "max_cons_loss_days",
        "max_intraday_filled_orders",
        "max_position_size",
        "max_drawdown",
        "max_intraday_loss",
    ],
)
def test_risk_first_argument_by_name_matches_positional(
    positional: str, named: str, expected_prefix: str, count: int
) -> None:
    positional_lines = _risk_setter_lines(positional)
    named_lines = _risk_setter_lines(named)
    assert len(positional_lines) == count
    assert all(line.startswith(expected_prefix) for line in positional_lines)
    assert named_lines == positional_lines


@pytest.mark.parametrize("risk_func", ("max_drawdown", "max_intraday_loss"))
@pytest.mark.parametrize("enum_member", ("percent_of_equity", "cash"))
def test_risk_value_and_type_by_name_matches_positional(
    risk_func: str, enum_member: str
) -> None:
    positional = f"strategy.risk.{risk_func}(10.0, strategy.{enum_member})"
    named = f"strategy.risk.{risk_func}(value = 10.0, type = strategy.{enum_member})"
    positional_lines = _risk_setter_lines(positional)
    named_lines = _risk_setter_lines(named)
    assert len(positional_lines) == 2  # setup and callback
    assert all(line.startswith(f"set_pine_risk_{risk_func}(") for line in positional_lines)
    assert named_lines == positional_lines
