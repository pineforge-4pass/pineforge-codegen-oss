"""Compile-time diagnostics for strategy quantity and position size literals."""

import pytest

from pineforge_codegen import transpile_full
from pineforge_codegen.diagnostic_codes import render_diagnostic
from pineforge_codegen.errors import CompileError, Level, Phase


_SOURCE = (
    '//@version=6\n'
    'strategy("Entry quantity")\n'
    'strategy.entry("L", strategy.long, qty = {qty})\n'
)
_FILENAME = "entry_quantity.pine"


def test_negative_literal_quantity_is_refused_at_literal():
    source = _SOURCE.format(qty="-1")
    with pytest.raises(CompileError) as failure:
        transpile_full(source, filename=_FILENAME)

    diagnostic, = failure.value.diagnostics
    assert diagnostic.code == "PF-E2098"
    assert diagnostic.phase == Phase.ANALYZER
    assert diagnostic.level == Level.ERROR
    assert diagnostic.message == (
        'strategy.entry() cannot have a negative "qty" value (TradingView CE10039).'
    )
    assert diagnostic.args == {}
    assert render_diagnostic(diagnostic.code, diagnostic.args) == (diagnostic.message, None)

    location = diagnostic.location
    assert (location.file, location.line) == (_FILENAME, 3)
    line = source.splitlines()[2]
    assert location.col == line.index("-1") + 1
    assert line[location.col - 1:location.end_col - 1] == "-1"


@pytest.mark.parametrize("qty", [
    pytest.param("1", id="positive"),
    pytest.param("0", id="zero"),
    pytest.param("1e-9", id="tiny-positive"),
])
def test_nonnegative_literal_quantity_compiles(qty):
    result = transpile_full(_SOURCE.format(qty=qty), filename=_FILENAME)
    assert result["cpp"]
    assert not any(diagnostic.level == Level.ERROR for diagnostic in result["diagnostics"])


def test_computed_negative_quantity_compiles():
    source = ('//@version=6\nstrategy("Entry quantity")\n'
              'q = bar_index > 0 ? -1.0 : 1.0\n'
              'strategy.entry("L", strategy.long, qty = q)\n')
    result = transpile_full(source, filename=_FILENAME)
    assert result["cpp"]
    assert not any(diagnostic.level == Level.ERROR for diagnostic in result["diagnostics"])


@pytest.mark.parametrize(("argument", "literal"), [
    pytest.param("-1", "-1", id="positional"),
    pytest.param("contracts = -2.5", "-2.5", id="named"),
])
def test_negative_literal_contracts_are_refused_at_literal(argument, literal):
    call = f"strategy.risk.max_position_size({argument})"
    source = f'//@version=6\nstrategy("Position size")\n{call}\n'
    with pytest.raises(CompileError) as failure:
        transpile_full(source)

    diagnostic, = failure.value.diagnostics
    assert diagnostic.code == "PF-E2099"
    assert diagnostic.phase == Phase.ANALYZER
    assert diagnostic.level == Level.ERROR
    assert diagnostic.message == (
        'strategy.risk.max_position_size() cannot have a negative "contracts" value '
        '(TradingView CE10039).'
    )
    assert diagnostic.args == {}
    assert render_diagnostic(diagnostic.code, diagnostic.args) == (diagnostic.message, None)
    location = diagnostic.location
    assert location.line == 3
    assert call[location.col - 1:location.end_col - 1] == literal


@pytest.mark.parametrize("argument", [
    pytest.param("1", id="positive"),
    pytest.param("0", id="zero"),
    pytest.param("cap", id="variable"),
])
def test_nonnegative_or_variable_contracts_compile(argument):
    source = ('//@version=6\nstrategy("Position size")\n'
              'cap = input.int(-1)\n'
              f'strategy.risk.max_position_size({argument})\n')
    result = transpile_full(source)
    assert result["cpp"]
    assert not any(diagnostic.level == Level.ERROR for diagnostic in result["diagnostics"])
