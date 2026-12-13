"""TradingView CE10041 (slippage bounds) and CE10042 (a lone trailing level)."""

import pytest

from pineforge_codegen import transpile_full
from pineforge_codegen.diagnostic_codes import render_diagnostic
from pineforge_codegen.errors import CompileError, Level, Phase


def _assert_refusal(source, token, code, tv_code, args):
    # Located analyzer errors and catalog round trips: test_issue_565_negative_literal_qty.py:18.
    with pytest.raises(CompileError) as failure:
        transpile_full(source, filename="strategy.pine")

    diagnostic, = failure.value.diagnostics
    assert diagnostic.phase == Phase.ANALYZER
    assert diagnostic.level == Level.ERROR
    assert diagnostic.code == code
    assert diagnostic.args == args
    assert tv_code in diagnostic.message
    assert render_diagnostic(code, args) == (diagnostic.message, diagnostic.hint)
    start = source.rindex(token)
    location = diagnostic.location
    assert location.file == "strategy.pine"
    assert location.line == source.count("\n", 0, start) + 1
    assert location.col == start - source.rfind("\n", 0, start)
    assert location.end_col == location.col + len(token)


@pytest.mark.parametrize("slippage", ["-1", "1000001"])
def test_slippage_outside_inclusive_range(slippage):
    source = f'//@version=6\nstrategy("Slippage", slippage = {slippage})\n'
    _assert_refusal(source, slippage, "PF-E5103", "CE10041", {})


def test_positional_slippage_checks_the_folded_constant_at_its_use():
    # Slippage is slot 16; the prefix follows test_strategy_declaration_arguments.py:262.
    source = (
        '//@version=6\nconst int TICKS = 1000000 + 1\n'
        'strategy("Slippage", "S", true, format.inherit, 2, scale.right, 0, false, '
        'false, 500, 0, strategy.fixed, 1, 1000000, currency.NONE, TICKS)\n'
    )
    _assert_refusal(source, "TICKS", "PF-E5103", "CE10041", {})


@pytest.mark.parametrize("slippage", [0, 1_000_000])
def test_slippage_accepts_both_endpoints(slippage):
    source = f'//@version=6\nstrategy("Slippage", slippage = {slippage})\n'
    # The declared value survives in metadata: test_strategy_declaration_arguments.py:306.
    assert transpile_full(source)["strategyParams"]["slippage"] == slippage


_EXIT = '//@version=6\nstrategy("Exit")\nstrategy.exit("X", "L", {arguments})\n'


@pytest.mark.parametrize("name", ["trail_points", "trail_price", "trail_offset"])
def test_single_trailing_parameter_is_not_an_exit(name):
    source = _EXIT.format(arguments=f"qty = 1, {name} = 10")
    _assert_refusal(source, name, "PF-E2094", "CE10042", {"name": name})


@pytest.mark.parametrize("arguments", [
    "trail_points = 10, loss = 5",
    "1, 100, 5, trail_price = 10",  # Positional profit: pineforge_codegen/signatures.py:364.
    "trail_price = 10, trail_points = 5",  # CE10042 is limited to one trailing argument.
])
def test_another_exit_level_allows_trailing_parameter(arguments):
    # Accepted exits emit a host call: test_signatures.py:843.
    assert "strategy_exit(" in transpile_full(_EXIT.format(arguments=arguments))["cpp"]
