"""Regressions isolated from the Hungpixi MACD campaign strategy."""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp, skip_if_no_compile_env
from tests._numeric_expected import integer_to_double


PRELUDE = '//@version=6\nstrategy("t")\n'


def _registration_line(source: str) -> str:
    return next(
        line.strip()
        for line in transpile(source).splitlines()
        if "register_security_eval(" in line
    )


def test_security_timeframe_alias_from_switch_is_registration_expression():
    source = (
        PRELUDE
        + "HTF = switch timeframe.period\n"
        + '    "1" => "5"\n'
        + '    "5" => "15"\n'
        + '    => "60"\n'
        + "value = request.security(syminfo.tickerid, HTF, close)\n"
        + "plot(value)\n"
    )

    line = _registration_line(source)

    assert "/* unknown */" not in line
    assert "script_tf_" in line
    assert 'std::string("5")' in line
    assert 'std::string("15")' in line
    assert 'std::string("60")' in line


def test_security_timeframe_switch_without_default_falls_back_to_the_chart():
    """An unmatched switch yields na, with which TradingView's request.security
    reads the chart's timeframe (tests/test_e2e_popfix_tf_switch_no_default.py
    replays its tape)."""
    source = (
        PRELUDE
        + "HTF = switch timeframe.period\n"
        + '    "1" => "5"\n'
        + '    "5" => "15"\n'
        + "value = request.security(syminfo.tickerid, HTF, close)\n"
        + "plot(value)\n"
    )

    line = _registration_line(source)

    assert 'std::string("5")' in line and 'std::string("15")' in line
    assert line.count("script_tf_") >= 3  # two selectors and the fallback


def test_security_timeframe_switch_with_local_arm_matches_expression_arm():
    source = (
        PRELUDE
        + "HTF = switch timeframe.period\n"
        + '    "1" =>\n'
        + '        selected = "5"\n'
        + "        selected\n"
        + '    => "60"\n'
        + "value = request.security(syminfo.tickerid, HTF, close)\n"
        + "plot(value)\n"
    )

    # Substituting selected leaves the literal arm used by the expression twin.
    twin = source.replace('        selected = "5"\n        selected\n', '        "5"\n')
    assert _registration_line(source) == _registration_line(twin)


# A name that is only read holds the text that the engine lends (codegen/lent_texts.py).
def test_closed_trade_entry_id_local_is_a_text():
    source = (
        PRELUDE
        + "longCount = 0\n"
        + "if strategy.closedtrades > 0\n"
        + "    for i = 0 to strategy.closedtrades - 1\n"
        + "        entryId = strategy.closedtrades.entry_id(i)\n"
        + '        if entryId == "Long"\n'
        + "            longCount += 1\n"
        + "plot(longCount)\n"
    )

    cpp = transpile(source)

    assert "const auto entryId = closed_trade_entry_id_text(i);" in cpp
    assert "double entryId = " not in cpp


def test_trade_text_accessors_are_texts_without_retyping_numeric_accessors():
    source = (
        PRELUDE
        + "if strategy.closedtrades > 0\n"
        + "    for i = 0 to strategy.closedtrades - 1\n"
        + "        closedEntryId = strategy.closedtrades.entry_id(i)\n"
        + "        closedExitId = strategy.closedtrades.exit_id(i)\n"
        + "        closedEntryComment = strategy.closedtrades.entry_comment(i)\n"
        + "        closedExitComment = strategy.closedtrades.exit_comment(i)\n"
        + "        closedEntryBar = strategy.closedtrades.entry_bar_index(i)\n"
        + "        closedProfit = strategy.closedtrades.profit(i)\n"
        + "if strategy.opentrades > 0\n"
        + "    for i = 0 to strategy.opentrades - 1\n"
        + "        openEntryId = strategy.opentrades.entry_id(i)\n"
        + "        openEntryComment = strategy.opentrades.entry_comment(i)\n"
        + "plot(close)\n"
    )

    cpp = transpile(source)

    expected_texts = (
        "const auto closedEntryId = closed_trade_entry_id_text(i);",
        "const auto closedExitId = closed_trade_exit_id_text(i);",
        "const auto closedEntryComment = closed_trade_entry_comment_text(i);",
        "const auto closedExitComment = closed_trade_exit_comment_text(i);",
        "const auto openEntryId = open_trade_entry_id_text(i);",
        "const auto openEntryComment = open_trade_entry_comment_text(i);",
    )
    for declaration in expected_texts:
        assert declaration in cpp

    # Numeric accessors stay numbers. expectation corrected: "int closedEntryBar = ..." -> a
    # double that takes a missing bar over as na, because a trade that doesn't exist has no bar
    # and a number that can be missing is held as a double
    # (docs/reference/known-codegen-quirks.md, 9).
    bar = integer_to_double("closed_trade_entry_bar_index(i)")
    assert f"double closedEntryBar = ({bar}" in cpp
    assert "double closedProfit = closed_trade_profit(i);" in cpp


def test_hungpixi_shapes_compile_against_engine_headers():
    skip_if_no_compile_env()
    source = (
        PRELUDE
        + "HTF = switch timeframe.period\n"
        + '    "1" => "5"\n'
        + '    "5" => "15"\n'
        + '    => "60"\n'
        + "value = request.security(syminfo.tickerid, HTF, close)\n"
        + "if strategy.closedtrades > 0\n"
        + "    for i = 0 to strategy.closedtrades - 1\n"
        + "        entryId = strategy.closedtrades.entry_id(i)\n"
        + '        if entryId == "Long"\n'
        + "            value += 1\n"
        + "plot(value)\n"
    )

    compile_cpp(transpile(source), label="hungpixi-switch-tf-trade-id")
