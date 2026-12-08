"""strategy(..., calc_on_every_history_tick = true) raises no support warning.

The generated strategy asks the engine to run the script on each history tick
of a bar (#598), so the "not emulated" warning of #550 (PF-W1554) is no longer
raised for any spelling of the setting. The code stays in the catalog: a code
is never removed (``tests/test_diagnostic_codes.py``).
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile_full
from pineforge_codegen.errors import Level


RETIRED_CODE = "PF-W1554"
ENTRY_BODY = 'if close > open\n    strategy.entry("L", strategy.long)\n'

_EARLIER_POSITIONALS = [
    '"Defaults"', '"Default"', "true", "format.inherit", "2", "scale.right", "0", "false",
    "false", "500", "0", "strategy.fixed", "1", "1000000", "currency.NONE", "0",
    "strategy.commission.percent", "0", "false", '"FIFO"', "100", "100", "false", "50",
    "50", "50", "0", "2", "false", "false", "50", "true", "true",
]

# Every spelling of a true setting the declaration folds; the codegen contract
# (tests/test_calc_on_every_history_tick_codegen.py) reads the same rows.
DECLARED_TRUE = [
    pytest.param(
        '//@version=6\n'
        'strategy("History ticks", calc_on_every_history_tick = true)\n'
        + ENTRY_BODY,
        id="keyword",
    ),
    pytest.param(
        '//@version=6\n'
        'strategy("History ticks",\n'
        '    overlay = true,\n'
        '    calc_on_every_history_tick = true)\n'
        + ENTRY_BODY,
        id="multiline-keyword",
    ),
    pytest.param(
        '//@version=6\n'
        'enable = true\n'
        'strategy("Const var", calc_on_every_history_tick = enable)\n'
        + ENTRY_BODY,
        id="constant-variable",
    ),
    pytest.param(
        '//@version=6\n'
        'strategy("Const expr", calc_on_every_history_tick = not false)\n'
        + ENTRY_BODY,
        id="constant-expression",
    ),
    pytest.param(
        '//@version=6\n'
        f'strategy({", ".join(_EARLIER_POSITIONALS + ["true"])})\n'
        + ENTRY_BODY,
        id="positional",
    ),
]

DECLARED_FALSE_OR_ABSENT = [
    pytest.param(
        '//@version=6\nstrategy("Control")\n' + ENTRY_BODY,
        id="absent",
    ),
    pytest.param(
        '//@version=6\nstrategy("Control", calc_on_every_history_tick = false)\n' + ENTRY_BODY,
        id="literal-false",
    ),
    pytest.param(
        '//@version=6\nenable = false\nstrategy("Control", calc_on_every_history_tick = enable)\n'
        + ENTRY_BODY,
        id="constant-false",
    ),
]


def _history_tick_warnings(diagnostics):
    return [
        d for d in diagnostics
        if d.code == RETIRED_CODE or "calc_on_every_history_tick" in d.message
    ]


def _transpile_without_history_tick_warning(source, *, filename):
    out = transpile_full(source, filename=filename)
    assert out["cpp"]
    diagnostics = out["diagnostics"]
    assert not any(d.level == Level.ERROR for d in diagnostics)
    assert _history_tick_warnings(diagnostics) == [], [(d.code, d.message) for d in diagnostics]
    return out


@pytest.mark.parametrize("source", DECLARED_TRUE)
def test_calc_on_every_history_tick_true_raises_no_warning(source):
    _transpile_without_history_tick_warning(source, filename="history_ticks.pine")


@pytest.mark.parametrize("source", DECLARED_FALSE_OR_ABSENT)
def test_calc_on_every_history_tick_false_and_absent_raise_no_warning(source):
    _transpile_without_history_tick_warning(source, filename="control_history_ticks.pine")


@pytest.mark.parametrize("header, expect_coof", [
    pytest.param(", calc_on_every_tick = true", False, id="calc-on-every-tick"),
    pytest.param(", calc_on_order_fills = true", True, id="calc-on-order-fills"),
    pytest.param(
        ", calc_on_every_tick = true, calc_on_order_fills = true",
        True,
        id="both-existing-settings",
    ),
])
def test_calc_on_every_tick_and_calc_on_order_fills_controls_do_not_warn(header, expect_coof):
    source = f'//@version=6\nstrategy("Existing settings"{header})\n' + ENTRY_BODY
    out = _transpile_without_history_tick_warning(source, filename="existing_settings.pine")
    if expect_coof:
        assert "cfg.calc_on_order_fills = true;" in out["cpp"]


def test_calc_on_every_history_tick_with_calc_on_order_fills_keeps_coof_without_warning():
    source = (
        '//@version=6\n'
        'strategy("Combined", calc_on_order_fills = true, calc_on_every_history_tick = true)\n'
        + ENTRY_BODY
    )
    out = _transpile_without_history_tick_warning(source, filename="combined_settings.pine")
    assert "cfg.calc_on_order_fills = true;" in out["cpp"]
