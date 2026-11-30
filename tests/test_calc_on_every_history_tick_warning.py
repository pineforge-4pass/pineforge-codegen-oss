"""Support warning for strategy(..., calc_on_every_history_tick = true) (#550)."""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile_full
from pineforge_codegen.diagnostic_codes import render_diagnostic
from pineforge_codegen.errors import Level, Phase, SourceLocation


EXPECTED_CODE = "PF-W1554"
EXPECTED_MESSAGE = (
    "strategy(...) setting 'calc_on_every_history_tick = true' is not emulated "
    "by PineForge; the backtest runs once per bar"
)
EXPECTED_USER_MESSAGE = (
    "PineForge does not emulate calc_on_every_history_tick = true; "
    "the backtest runs once per bar."
)
ENTRY_BODY = 'if close > open\n    strategy.entry("L", strategy.long)\n'


def _history_tick_warnings(diagnostics):
    return [
        d for d in diagnostics
        if d.code == EXPECTED_CODE or "calc_on_every_history_tick" in d.message
    ]


def _assert_history_tick_warning(warning, *, filename: str):
    assert warning.code == EXPECTED_CODE
    assert warning.level == Level.WARNING
    assert warning.phase == Phase.ANALYZER
    assert warning.message == EXPECTED_MESSAGE
    assert warning.hint is None
    assert warning.args == {}
    assert warning.user_message == EXPECTED_USER_MESSAGE
    assert render_diagnostic(EXPECTED_CODE, warning.args) == (EXPECTED_MESSAGE, None)
    assert isinstance(warning.location, SourceLocation)
    assert warning.location.file == filename


def test_calc_on_every_history_tick_true_warns_at_argument():
    source = (
        '//@version=6\n'
        'strategy("History ticks", calc_on_every_history_tick = true)\n'
        + ENTRY_BODY
    )
    out = transpile_full(source, filename="history_ticks.pine")
    assert out["cpp"]
    diagnostics = out["diagnostics"]
    assert not any(d.level == Level.ERROR for d in diagnostics)
    warnings = _history_tick_warnings(diagnostics)
    assert len(warnings) == 1, [(d.code, d.message) for d in diagnostics]
    warning = warnings[0]
    _assert_history_tick_warning(warning, filename="history_ticks.pine")
    line2 = source.splitlines()[1]
    assert warning.location.line == 2
    assert warning.location.col == line2.index("true") + 1
    assert line2[warning.location.col - 1:].startswith("true")


def test_calc_on_every_history_tick_true_multiline_locates_argument_line():
    source = (
        '//@version=6\n'
        'strategy("History ticks",\n'
        '    overlay = true,\n'
        '    calc_on_every_history_tick = true)\n'
        + ENTRY_BODY
    )
    out = transpile_full(source, filename="multiline_history_ticks.pine")
    assert out["cpp"]
    diagnostics = out["diagnostics"]
    assert not any(d.level == Level.ERROR for d in diagnostics)
    warnings = _history_tick_warnings(diagnostics)
    assert len(warnings) == 1, [(d.code, d.message) for d in diagnostics]
    warning = warnings[0]
    _assert_history_tick_warning(warning, filename="multiline_history_ticks.pine")
    line4 = source.splitlines()[3]
    assert warning.location.line == 4
    assert warning.location.col == line4.index("true") + 1
    assert line4[warning.location.col - 1:].startswith("true")


@pytest.mark.parametrize("source, expected_line, token", [
    pytest.param(
        '//@version=6\n'
        'enable = true\n'
        'strategy("Const var", calc_on_every_history_tick = enable)\n'
        + ENTRY_BODY,
        3,
        "enable",
        id="constant-variable",
    ),
    pytest.param(
        '//@version=6\n'
        'strategy("Const expr", calc_on_every_history_tick = not false)\n'
        + ENTRY_BODY,
        2,
        "not false",
        id="constant-expression",
    ),
])
def test_calc_on_every_history_tick_constant_true_warns(source, expected_line, token):
    out = transpile_full(source, filename="const_history_ticks.pine")
    assert out["cpp"]
    diagnostics = out["diagnostics"]
    assert not any(d.level == Level.ERROR for d in diagnostics)
    warnings = _history_tick_warnings(diagnostics)
    assert len(warnings) == 1, [(d.code, d.message) for d in diagnostics]
    warning = warnings[0]
    _assert_history_tick_warning(warning, filename="const_history_ticks.pine")
    line_text = source.splitlines()[expected_line - 1]
    assert warning.location.line == expected_line
    assert warning.location.col > line_text.index("calc_on_every_history_tick") + 1
    if token == "enable":
        assert line_text[warning.location.col - 1:].startswith("enable")


@pytest.mark.parametrize("source", [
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
])
def test_calc_on_every_history_tick_false_and_absent_raise_no_warning(source):
    out = transpile_full(source, filename="control_history_ticks.pine")
    assert out["cpp"]
    diagnostics = out["diagnostics"]
    assert not any(d.level == Level.ERROR for d in diagnostics)
    assert _history_tick_warnings(diagnostics) == []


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
    out = transpile_full(source, filename="existing_settings.pine")
    assert out["cpp"]
    diagnostics = out["diagnostics"]
    assert not any(d.level == Level.ERROR for d in diagnostics)
    assert _history_tick_warnings(diagnostics) == []
    if expect_coof:
        assert "cfg.calc_on_order_fills = true;" in out["cpp"]


def test_calc_on_every_history_tick_with_calc_on_order_fills_warns_and_keeps_coof():
    source = (
        '//@version=6\n'
        'strategy("Combined", calc_on_order_fills = true, calc_on_every_history_tick = true)\n'
        + ENTRY_BODY
    )
    out = transpile_full(source, filename="combined_settings.pine")
    assert out["cpp"]
    assert "cfg.calc_on_order_fills = true;" in out["cpp"]
    diagnostics = out["diagnostics"]
    assert not any(d.level == Level.ERROR for d in diagnostics)
    warnings = _history_tick_warnings(diagnostics)
    assert len(warnings) == 1, [(d.code, d.message) for d in diagnostics]
    warning = warnings[0]
    _assert_history_tick_warning(warning, filename="combined_settings.pine")
    line2 = source.splitlines()[1]
    assert warning.location.line == 2
    assert warning.location.col == line2.rindex("true") + 1


_EARLIER_POSITIONALS = [
    '"Defaults"', '"Default"', "true", "format.inherit", "2", "scale.right", "0", "false",
    "false", "500", "0", "strategy.fixed", "1", "1000000", "currency.NONE", "0",
    "strategy.commission.percent", "0", "false", '"FIFO"', "100", "100", "false", "50",
    "50", "50", "0", "2", "false", "false", "50", "true", "true",
]


def test_calc_on_every_history_tick_positional_true_warns_at_argument():
    line2 = f'strategy({", ".join(_EARLIER_POSITIONALS + ["true"])})'
    out = transpile_full('//@version=6\n' + line2 + '\n' + ENTRY_BODY, filename="positional.pine")
    assert out["cpp"]
    assert not any(d.level == Level.ERROR for d in out["diagnostics"])
    warnings = _history_tick_warnings(out["diagnostics"])
    assert len(warnings) == 1, [(d.code, d.message) for d in out["diagnostics"]]
    _assert_history_tick_warning(warnings[0], filename="positional.pine")
    assert (warnings[0].location.line, warnings[0].location.col) == (2, line2.rindex("true") + 1)
