"""TradingView CE10036 (words of a setting), CE10039 (margins), CE10041 (slippage
bounds) and CE10042 (exit levels)."""

import pytest

from pineforge_codegen import transpile_full
from pineforge_codegen.diagnostic_codes import render_diagnostic
from pineforge_codegen.errors import CompileError, Level, Phase


def _assert_refusal(source, token, code, tv_code, args, *, check_support=True):
    with pytest.raises(CompileError) as failure:
        transpile_full(source, filename="strategy.pine", check_support=check_support)

    diagnostic, = failure.value.diagnostics
    assert diagnostic.phase == Phase.ANALYZER
    assert diagnostic.level == Level.ERROR
    assert diagnostic.code == code
    assert diagnostic.args == args
    if tv_code is not None:
        assert tv_code in diagnostic.message
    assert render_diagnostic(code, args) == (diagnostic.message, diagnostic.hint)
    start = source.rindex(token)
    location = diagnostic.location
    assert location.file == "strategy.pine"
    assert location.line == source.count("\n", 0, start) + 1
    assert location.col == start - source.rfind("\n", 0, start)
    assert location.end_col == location.col + len(token)
    return diagnostic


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


# Recorded on TradingView (captures mzln50 / mzsn50): CE10039 at compile
@pytest.mark.parametrize("name", ["margin_long", "margin_short"])
def test_negative_strategy_margin_is_refused(name):
    source = f'//@version=6\nstrategy("m", {name} = -50)\n'
    _assert_refusal(source, "-50", "PF-E5104", "CE10039", {"name": name})


def test_positional_margin_checks_the_folded_constant_at_its_use():
    source = (
        '//@version=6\nconst float MARGIN = 1.0 - 1.5\n'
        'strategy("m", "S", true, format.inherit, 2, scale.right, 0, false, '
        'false, 500, 0, strategy.fixed, 1, 1000000, currency.NONE, 0, '
        'strategy.commission.percent, 0, false, "FIFO", 100, MARGIN)\n'
    )
    _assert_refusal(source, "MARGIN", "PF-E5104", "CE10039", {"name": "margin_short"})


@pytest.mark.parametrize("margin", [0, 100])
def test_nonnegative_strategy_margin_is_accepted(margin):
    source = f'//@version=6\nstrategy("m", margin_long = {margin})\n'
    assert transpile_full(source)["strategyParams"]["margin_long"] == margin


# Recorded on TradingView with this sentence (CE10036): default_qty_type = "cash",
# and an unknown word for each of the other three. The values are its own lists.
@pytest.mark.parametrize("held", [False, True], ids=["in place", "in a variable"])
@pytest.mark.parametrize("name, possible", [
    ("default_qty_type", '["fixed", "cash_per_order", "percent_of_equity"]'),
    ("commission_type", '["percent", "cash_per_contract", "cash_per_order"]'),
    ("close_entries_rule", '["FIFO", "ANY"]'),
    ("format", '["inherit", "price", "volume", "percent"]'),
])
def test_a_text_that_no_constant_of_the_setting_holds_is_refused(name, possible, held):
    prefix, value = ('const string WORD = "cash"\n', "WORD") if held else ("", '"cash"')
    source = f'//@version=6\n{prefix}strategy("Word", {name} = {value})\n'
    diagnostic = _assert_refusal(
        source, value, "PF-E5110", None,
        {"word": "cash", "name": name, "possible": possible},
    )
    assert diagnostic.message == (
        f'Invalid value "cash" for "{name}" parameter of the "strategy()" function. '
        f"Possible values: {possible}"
    )


def _exit_source(arguments):
    suffix = f", {arguments}" if arguments else ""
    return f'//@version=6\nstrategy("Exit")\nstrategy.exit("x", "L"{suffix})\n'


# TradingView CE10042: neither a quantity nor a comment supplies an exit level.
@pytest.mark.parametrize(("arguments", "check_support", "name"), [
    pytest.param("", False, None, id="omitted-analyzer"),
    pytest.param("", True, None, id="omitted-default"),
    pytest.param("qty_percent = 50", True, None, id="a-percentage-alone"),
    pytest.param('qty = 1, comment = "out"', True, None, id="units-and-a-comment"),
    pytest.param("trail_points = 10", True, "trail_points", id="points-only"),
    pytest.param("trail_offset = 5", True, "trail_offset", id="offset-only"),
    pytest.param("qty = 1, trail_price = 10", True, "trail_price", id="price-with-qty"),
    pytest.param("trail_price = 10, trail_points = 5", True, None, id="missing-offset"),
])
def test_exit_requires_fixed_level_or_trailing_pair(arguments, check_support, name):
    source = _exit_source(arguments)
    diagnostic = _assert_refusal(
        source, name or "exit", "PF-E2094" if name else "PF-E2100",
        "CE10042", {"name": name} if name else {}, check_support=check_support,
    )
    assert '"profit", "limit", "loss", "stop"' in diagnostic.message
    assert '"trail_offset" and "trail_price" / "trail_points"' in diagnostic.message
    assert 'use "strategy.close"' in diagnostic.message


@pytest.mark.parametrize("body", [
    pytest.param('leave() =>\n    strategy.exit("x", "L")\n', id="in-a-function-that-nothing-calls"),
    pytest.param('if false\n    strategy.exit("x", "L")\n', id="behind-false"),
])
def test_an_exit_without_a_price_is_refused_wherever_it_stands(body):
    """TradingView compiles every written call, even one that never runs."""
    source = '//@version=6\nstrategy("Leave")\n' + body
    _assert_refusal(source, "exit", "PF-E2100", "CE10042", {})


@pytest.mark.parametrize("arguments", [
    pytest.param("profit = 10", id="profit"),
    pytest.param("limit = 10", id="limit"),
    pytest.param("loss = 5", id="loss"),
    pytest.param("stop = 5", id="stop"),
    pytest.param("trail_offset = 5, trail_price = 10", id="offset-price"),
    pytest.param("trail_points = 10, trail_offset = 5", id="points-offset"),
    pytest.param("stop = na", id="written-na"),
    pytest.param("limit = bar_index > 0 ? close : na", id="runtime-na"),
    pytest.param("trail_points = 10, loss = 5", id="points-with-loss"),
    pytest.param("1, 100, 5, trail_price = 10", id="price-with-positional-profit"),
])
def test_exit_accepts_supplied_levels(arguments):
    assert "strategy_exit(" in transpile_full(_exit_source(arguments))["cpp"]
