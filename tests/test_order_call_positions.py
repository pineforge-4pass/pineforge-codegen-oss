"""An argument of an order call written by position is TradingView's parameter there.

TradingView's compiler was given a color at each place of each call, and its
refusal names the parameter that stands there. A strategy that writes its exits
by position and one that writes them by name also fill alike there. The order is
spelled out below and not read from the converter's table, which it checks.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import signatures as sigs
from pineforge_codegen import transpile
from pineforge_codegen.symbols import PineType


_HEADER = '//@version=6\nstrategy("Order calls by position", overlay = true)\n'

_OPENING = (
    ("id", '"L"'), ("direction", "strategy.long"), ("qty", "1"), ("limit", "90"),
    ("stop", "110"), ("oca_name", '"G"'), ("oca_type", "strategy.oca.cancel"),
    ("comment", '"c"'), ("alert_message", '"a"'), ("disable_alert", "false"),
)

# The parameters in TradingView's order. The values of one call all differ, so two
# parameters that change places change the C++.
_PARAMETERS = {
    "entry": _OPENING,
    "order": _OPENING,
    "exit": (
        ("id", '"x"'), ("from_entry", '"L"'), ("qty", "1"), ("qty_percent", "50"),
        ("profit", "10"), ("limit", "120"), ("loss", "20"), ("stop", "80"),
        ("trail_price", "130"), ("trail_points", "30"), ("trail_offset", "40"),
        ("oca_name", '"G"'), ("comment", '"c"'), ("comment_profit", '"cp"'),
        ("comment_loss", '"cl"'), ("comment_trailing", '"ct"'), ("alert_message", '"am"'),
        ("alert_profit", '"ap"'), ("alert_loss", '"al"'), ("alert_trailing", '"at"'),
        ("disable_alert", "false"),
    ),
    "close": (
        ("id", '"L"'), ("comment", '"c"'), ("qty", "1"), ("qty_percent", "50"),
        ("alert_message", '"a"'), ("immediately", "true"), ("disable_alert", "false"),
    ),
    "close_all": (
        ("comment", '"c"'), ("alert_message", '"a"'), ("immediately", "true"),
        ("disable_alert", "false"),
    ),
    "cancel": (("id", '"L"'),),
}


def _cpp(function: str, arguments: str) -> str:
    return transpile(f"{_HEADER}strategy.{function}({arguments})\n")


@pytest.mark.parametrize("function", _PARAMETERS)
def test_every_place_is_the_parameter_tradingview_has_there(function):
    """The first arguments by position and the rest by name are the call by name."""
    parameters = _PARAMETERS[function]
    names = [f"{name} = {value}" for name, value in parameters]
    by_name = _cpp(function, ", ".join(names))
    for place, (name, _value) in enumerate(parameters, start=1):
        by_place = [value for _name, value in parameters[:place]]
        written = _cpp(function, ", ".join(by_place + names[place:]))
        assert written == by_name, f"place {place} of strategy.{function}() is not {name}"


@pytest.mark.parametrize("by_place, by_name", (
    pytest.param(
        '"x", "L", 1, 100, 10, 120, 20, 80',
        'id = "x", from_entry = "L", qty = 1, qty_percent = 100, '
        "profit = 10, limit = 120, loss = 20, stop = 80",
        id="all-four-prices"),
    pytest.param(
        '"x", "L", 1, 100, na, strategy.position_avg_price * 1.01',
        'id = "x", from_entry = "L", qty = 1, qty_percent = 100, '
        "profit = na, limit = strategy.position_avg_price * 1.01",
        id="a-limit-in-the-sixth-place"),
    pytest.param(
        '"x", "L", 1, 100, na, na, 50',
        'id = "x", from_entry = "L", qty = 1, qty_percent = 100, '
        "profit = na, limit = na, loss = 50",
        id="a-loss-in-the-seventh-place"),
    pytest.param(
        '"x", "L", 1, 100, na, 120, loss = 20',
        'id = "x", from_entry = "L", qty = 1, qty_percent = 100, '
        "profit = na, limit = 120, loss = 20",
        id="a-limit-by-place-and-a-loss-by-name"),
))
def test_an_exit_written_by_position_keeps_its_prices(by_place, by_name):
    """A limit is a price and a loss is a number of ticks; they changed places."""
    assert _cpp("exit", by_place) == _cpp("exit", by_name)


# The signatures give these numbers a default of na. Keep a price or tick
# level on each exit even when the argument under test is profit itself.
_OPTIONAL_NUMBERS = [
    (function, parameter.name)
    for function in ("exit", "close")
    for parameter in sigs.STRATEGY_FUNCTIONS[function].primary.params
    if parameter.pine_type is PineType.FLOAT and parameter.default is PineType.NA
]


@pytest.mark.parametrize("function, name", _OPTIONAL_NUMBERS)
def test_an_optional_number_left_out_is_na(function, name):
    """No number of our own stands in for one that the script leaves out."""
    call = '"L"' if function == "close" else (
        '"x", "L", loss = 20' if name == "profit" else '"x", "L", profit = 10')
    assert _cpp(function, call) == _cpp(function, f"{call}, {name} = na")
