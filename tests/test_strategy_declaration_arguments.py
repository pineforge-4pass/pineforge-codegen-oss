"""Strategy declaration constants bind once in the language's parameter order."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from pineforge_codegen import signatures, transpile, transpile_full
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.codegen.order_shapes import settings_echo
from pineforge_codegen.diagnostic_codes import render_diagnostic
from pineforge_codegen.errors import CompileError, Level, Phase
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests._compile import run_emitted_tu
from tests._list_memory import without_list_memory
from tests.test_order_shapes import RECEIPT_PATTERN, receipt
from tests.test_source_host_config_codegen import _constructor
from tests.test_strategy_capabilities import emitted_receipt


_ONE_ENTRY = """if bar_index % 20 == 5
    strategy.entry("L", strategy.long)
if bar_index % 20 == 15
    strategy.close("L")
observed_lots = strategy.opentrades
"""
_THREE_ENTRIES = """if bar_index % 20 == 5
    strategy.entry("A", strategy.long, qty=1)
    strategy.entry("B", strategy.long, qty=2)
    strategy.entry("C", strategy.long, qty=3)
if bar_index % 20 == 15
    strategy.close_all()
observed_lots = strategy.opentrades
"""

_DRIVER = r"""
#include <iomanip>
#include <iostream>

int main() {
    Bar bars[] = {
        {100, 100, 100, 100, 1, 60000LL},
        {100, 100, 100, 100, 1, 120000LL},
        {100, 100, 100, 100, 1, 180000LL},
        {100, 100, 100, 100, 1, 240000LL},
        {100, 100, 100, 100, 1, 300000LL},
        {100, 100, 100, 100, 1, 360000LL},
        {100, 100, 100, 100, 1, 420000LL},
        {100, 100, 100, 100, 1, 480000LL},
        {100, 100, 100, 100, 1, 540000LL},
        {100, 100, 100, 100, 1, 600000LL},
        {100, 100, 100, 100, 1, 660000LL},
        {100, 100, 100, 100, 1, 720000LL},
        {100, 100, 100, 100, 1, 780000LL},
        {100, 100, 100, 100, 1, 840000LL},
        {100, 100, 100, 100, 1, 900000LL},
        {100, 100, 100, 100, 1, 960000LL},
        {100, 100, 100, 100, 1, 1020000LL},
    };
    GeneratedStrategy partial;
    partial.run(bars, 7, "1", "1");
    if (!partial.last_error().empty()) {
        std::cerr << partial.last_error();
        return 1;
    }
    std::cout << std::setprecision(17) << partial.observed_lots << ' '
              << partial.live_position_size() << '\n';
    void* strategy = strategy_create(nullptr);
    ReportC report{};
    run_backtest_full(strategy, bars, 17, "1", "1", 0, 4, 1, &report);
    const char* error = strategy_get_last_error(strategy);
    if (error && *error) {
        std::cerr << error;
        return 2;
    }
    for (int i = 0; i < report.trades_len; ++i) {
        const auto& trade = report.trades[i];
        std::cout << trade.qty << ' ' << trade.entry_price << ' '
                  << trade.exit_price << ' ' << trade.entry_bar_index << ' '
                  << trade.exit_bar_index << '\n';
    }
    report_free(&report);
    strategy_free(strategy);
}
"""


def _source(declaration: str, body: str = _ONE_ENTRY, prefix: str = "") -> str:
    return f"//@version=6\n{prefix}{declaration}\n{body}"


def _analyze(source: str):
    program = Parser(Lexer(source, filename="settings.pine").tokenize(),
                     source=source).parse()
    return Analyzer(program, filename="settings.pine").analyze()


def test_strategy_defaults_cover_the_declaration_once():
    params = signatures.STRATEGY_DECLARATION.primary.params
    # Only the title is required. Even an inherited value has an omission rule.
    assert [p.name for p in params if p.default is None] == ["title"]
    assert not [p.name for p in params if p.default is signatures.NA]
    assert list(signatures.STRATEGY_PARAMS_BY_NAME) == [p.name for p in params]
    for param in params:
        assert signatures.STRATEGY_PARAMS_BY_NAME[param.name] is param


def test_omitted_quantity_type_reaches_constructor_and_order_shapes(monkeypatch):
    params = signatures.STRATEGY_DECLARATION.primary.params
    quantity = next(p for p in params if p.name == "default_qty_type")
    monkeypatch.setattr(quantity, "default", "strategy.cash")
    source = _source('strategy("x")', body="")
    # The host calls this enum CASH and the order receipt calls it cash.
    assert "cfg.default_qty_type = static_cast<int>(QtyType::CASH);" in _constructor(transpile(source))
    assert receipt("", source)["settings"]["default_qty_type"] == "cash"
    # With no constructor writes to echo, the receipt still uses the same setting.
    assert settings_echo(())[0]["default_qty_type"] == "cash"


def test_omitted_close_processing_reaches_both_receipts(monkeypatch):
    params = signatures.STRATEGY_DECLARATION.primary.params
    close = next(p for p in params if p.name == "process_orders_on_close")
    monkeypatch.setattr(close, "default", True)
    source = _source('strategy("x")', body="")
    assert emitted_receipt(source)["declarations"]["process_orders_on_close"] is True
    assert receipt("", source)["process_orders_on_close"] is True


def test_bare_strategy_receipts():
    result = transpile_full(_source('strategy("x")', body=""))
    # Only the title was supplied, even though the constructor needs sizing defaults.
    assert result["strategyParams"] == {"title": "x"}
    documents = re.findall(RECEIPT_PATTERN, without_list_memory(result["cpp"]))
    assert len(documents) == 4, f"NOT COMPARED: expected 4 embedded receipts, got {len(documents)}"
    # The original capabilities receipt includes the two chart timeframe fields.
    assert json.loads(documents[0]) == (
        '{"declarations":{"backtest_fill_limits_assumption":0,"calc_on_every_history_tick":false,'
        '"calc_on_every_tick":false,"calc_on_order_fills":false,"currency":"currency.NONE",'
        '"dynamic_requests":true,"fill_orders_on_standard_ohlc":false,"process_orders_on_close":false,'
        '"timeframe":"","timeframe_gaps":true,"use_bar_magnifier":false},"requests":[],'
        '"requirements":{"auxiliary_security_feeds":false,"fx_curve":false,'
        '"historical_probe_overrides":false,"intrabar_persistence":false,"native_security_feeds":false,'
        '"recorded_series":false},"unresolved":[],"version":1}'
    )
    # The standard host reads and settings in test_order_shapes, with no order sites.
    # expectation corrected: three names more, "BacktestEngine", "load_script_state" and
    # "save_script_state", for the reasons that stand in test_order_shapes.
    assert json.loads(documents[2]) == (
        '{"calls":[],"entry_ids":{"long":0,"multi_site":0,"shared":0,"short":0},'
        '"host_reads":["BacktestEngine","commit_script_state","config_","configure_pine_strategy",'
        '"fill_report","inputs_","last_error","last_error_","load_script_state","on_source_bar",'
        '"override_","prepare_script_run","restore_script_state","run","save_script_state",'
        '"set_input","set_magnifier_volume_weighted","set_strategy_override",'
        '"set_trade_history_streamable","snapshot_script_state"],'
        '"process_orders_on_close":false,"settings":{"close_entries_rule":"FIFO",'
        '"commission_type":"percent","commission_value":0.0,"default_qty_type":"percent_of_equity",'
        '"default_qty_value":100.0,"initial_capital":100000.0,"margin_long":100.0,'
        '"margin_short":100.0,"pyramiding":1,"slippage":0},"unmodeled":[],"version":1}'
    )


def _run(cpp: str, *, distinct_prices: bool = False):
    driver = _DRIVER
    if distinct_prices:
        driver = driver.replace(
            "{100, 100, 100, 100, 1, 360000LL}",
            "{100, 110, 100, 110, 1, 360000LL}",
        ).replace(
            "{100, 100, 100, 100, 1, 420000LL}",
            "{130, 130, 130, 130, 1, 420000LL}",
        ).replace(
            "{100, 100, 100, 100, 1, 960000LL}",
            "{100, 150, 100, 150, 1, 960000LL}",
        ).replace(
            "{100, 100, 100, 100, 1, 1020000LL}",
            "{170, 170, 170, 170, 1, 1020000LL}",
        )
    output = run_emitted_tu(cpp, driver, opt="-O0", label="declaration arguments")
    rows = [tuple(float(word) for word in line.split()) for line in output.splitlines()]
    return rows[0], rows[1:]


@pytest.mark.parametrize("form", ["literal", "name"])
def test_default_quantity_name_configures_every_entry(form):
    prefix = "const int LOTS = 3\n" if form == "name" else ""
    value = "LOTS" if form == "name" else "3"
    source = _source(
        'strategy("Fixed quantity", initial_capital=1000000, '
        f"default_qty_type=strategy.fixed, default_qty_value={value})",
        prefix=prefix,
    )
    cpp = transpile(source)
    # One fixed lot of size 3 opens on bar 6 and closes on bar 16 at the flat price 100.
    assert "cfg.default_qty_value = 3.0;" in _constructor(cpp)
    assert receipt("", source)["settings"]["default_qty_value"] == 3.0
    opened, trades = _run(cpp)
    assert opened == (1.0, 3.0)
    assert trades == [(3.0, 100.0, 100.0, 6.0, 16.0)]


@pytest.mark.parametrize("value", ["true", "not false"], ids=["literal", "expression"])
def test_close_processing_expression_uses_signal_closes(value):
    body = _ONE_ENTRY.replace(
        'strategy.entry("L", strategy.long)',
        'strategy.entry("L", strategy.long, qty=1 + bar_index % 3)',
    )
    source = _source(
        f'strategy("Close processing", initial_capital=1000000, process_orders_on_close={value})',
        body,
    )
    cpp = transpile(source)
    # Close processing fills on bars 5 and 15 at 110 and 150; 1 + 5 % 3 = 3.
    assert "cfg.process_orders_on_close = true;" in _constructor(cpp)
    assert receipt("", source)["process_orders_on_close"] is True
    assert emitted_receipt(source)["declarations"]["process_orders_on_close"] is True
    opened, trades = _run(cpp, distinct_prices=True)
    assert opened == (1.0, 3.0)
    assert trades == [(3.0, 110.0, 150.0, 5.0, 15.0)]


@pytest.mark.parametrize("value", ["3", "2 + 1"], ids=["literal", "expression"])
def test_pyramiding_expression_keeps_three_open_lots(value):
    source = _source(
        f'strategy("Multiple entries", initial_capital=1000000, pyramiding={value})',
        _THREE_ENTRIES,
    )
    cpp = transpile(source)
    # Three allowed entries leave three lots with total size 1 + 2 + 3 = 6.
    assert "cfg.pyramiding = 3;" in _constructor(cpp)
    assert receipt("", source)["settings"]["pyramiding"] == 3
    opened, trades = _run(cpp)
    assert opened == (3.0, 6.0)
    assert trades == [
        (1.0, 100.0, 100.0, 6.0, 16.0),  # A fills one bar after each signal, with quantity 1.
        (2.0, 100.0, 100.0, 6.0, 16.0),  # B uses the same flat fills, with quantity 2.
        (3.0, 100.0, 100.0, 6.0, 16.0),  # C uses the same flat fills, with quantity 3.
    ]


@pytest.mark.parametrize("form", ["named", "positional"])
def test_seventh_positional_argument_is_pyramiding(form):
    declaration = (
        'strategy("Positional entries", initial_capital=1000000, pyramiding=3)'
        if form == "named" else
        'strategy("Positional entries", "Entries", true, format.inherit, 2, '
        "scale.right, 3, initial_capital=1000000)"
    )
    source = _source(declaration, _THREE_ENTRIES)
    cpp = transpile(source)
    # Position seven is pyramiding=3, admitting all three differently named lots.
    assert "cfg.pyramiding = 3;" in _constructor(cpp)
    opened, trades = _run(cpp)
    assert opened == (3.0, 6.0)
    assert trades == [
        (1.0, 100.0, 100.0, 6.0, 16.0),  # A fills at the next opens, with quantity 1.
        (2.0, 100.0, 100.0, 6.0, 16.0),  # B fills at the next opens, with quantity 2.
        (3.0, 100.0, 100.0, 6.0, 16.0),  # C fills at the next opens, with quantity 3.
    ]


@pytest.mark.parametrize("form", ["named", "positional"])
def test_positional_sizing_uses_one_percent_of_declared_capital(form):
    declaration = (
        'strategy("Equity quantity", default_qty_type=strategy.percent_of_equity, '
        "default_qty_value=1, initial_capital=1000000)"
        if form == "named" else
        'strategy("Equity quantity", "Equity", true, format.inherit, 2, scale.right, '
        "0, false, false, 0, 0, strategy.percent_of_equity, 1, 1000000)"
    )
    source = _source(declaration)
    cpp = transpile(source)
    constructor = _constructor(cpp)
    # 1,000,000 * 1 / 100 / 100 = 100 contracts; next-open fills are on bars 6 and 16.
    assert "cfg.initial_capital = 1000000.0;" in constructor
    assert "cfg.default_qty_type = static_cast<int>(QtyType::PERCENT_OF_EQUITY);" in constructor
    assert "cfg.default_qty_value = 1.0;" in constructor
    assert receipt("", source)["settings"]["default_qty_value"] == 1.0
    opened, trades = _run(cpp)
    assert opened == (1.0, 100.0)
    assert trades == [(100.0, 100.0, 100.0, 6.0, 16.0)]


# Each row gives the same constant as a literal, an earlier name and an expression.
_SETTINGS = [
    ("title", '"Constant settings"', '"Constant " + "settings"', "Constant settings"),  # Concatenate two strings.
    ("shorttitle", '"Short"', 'true ? "Short" : "Other"', "Short"),  # Select the true string arm.
    ("overlay", "true", "not false", True),  # Negating false gives true.
    ("format", "format.price", "true ? format.price : format.inherit", "format.price"),  # Select price formatting.
    ("precision", "4", "2 * 2", 4),  # Two times two is four.
    ("scale", "scale.left", "false ? scale.right : scale.left", "scale.left"),  # Select the false arm.
    ("pyramiding", "4", "1 + 3", 4),  # One plus three admits four entries.
    ("calc_on_order_fills", "true", "2 > 1", True),  # Two exceeds one.
    ("calc_on_every_tick", "true", "not false", True),  # Negating false gives true.
    ("max_bars_back", "700", "350 * 2", 700),  # Two windows of 350 need 700 slots.
    ("backtest_fill_limits_assumption", "2", "7 % 5", 2),  # Seven divided by five leaves two.
    ("default_qty_type", "strategy.cash", "true ? strategy.cash : strategy.fixed", "strategy.cash"),  # Select cash sizing.
    ("default_qty_value", "7.5", "15.0 / 2", 7.5),  # Fifteen divided by two is 7.5.
    ("initial_capital", "800000", "400000 * 2", 800000),  # Two contributions of 400,000.
    ("currency", "currency.EUR", "true ? currency.EUR : currency.USD", "currency.EUR"),  # Select the euro account.
    ("slippage", "4", "9 - 5", 4),  # Nine minus five is four ticks.
    ("commission_type", "strategy.commission.cash_per_order",
     "true ? strategy.commission.cash_per_order : strategy.commission.percent",
     "strategy.commission.cash_per_order"),  # Select the per-order commission.
    ("commission_value", "1.25", "5.0 / 4", 1.25),  # Five divided by four is 1.25.
    ("process_orders_on_close", "true", "not false", True),  # Negating false gives true.
    ("close_entries_rule", '"ANY"', '2 == 2 ? "ANY" : "FIFO"', "ANY"),  # Equality selects ANY.
    ("margin_long", "25", "100 / 4", 25),  # A quarter of 100 is 25.
    ("margin_short", "50", "100 - 50", 50),  # Half of 100 is 50.
    ("explicit_plot_zorder", "true", "false or true", True),  # One true operand makes or true.
    ("max_lines_count", "60", "30 * 2", 60),  # Thirty pairs are sixty lines.
    ("max_labels_count", "70", "35 * 2", 70),  # Thirty-five pairs are seventy labels.
    ("max_boxes_count", "80", "40 * 2", 80),  # Forty pairs are eighty boxes.
    ("calc_bars_count", "600", "300 * 2", 600),  # Two groups of 300 bars.
    ("risk_free_rate", "3.5", "7.0 / 2", 3.5),  # Seven divided by two is 3.5.
    ("use_bar_magnifier", "true", "not false", True),  # Negating false enables the magnifier.
    ("fill_orders_on_standard_ohlc", "true", "true and not false", True),  # Both operands are true.
    ("max_polylines_count", "20", "10 + 10", 20),  # Ten plus ten is twenty.
    ("dynamic_requests", "false", "1 > 2", False),  # One does not exceed two.
    ("behind_chart", "false", "not true", False),  # Negating true gives false.
    ("calc_on_every_history_tick", "true", "1 <= 2", True),  # One is at most two.
]

# Positions are written independently of the compiler's declaration table.
_POSITIONAL = [
    '"Defaults"', '"Default"', "true", "format.inherit", "2", "scale.right",
    "0", "false", "false", "500", "0", "strategy.fixed", "1", "1000000",
    "currency.NONE", "0", "strategy.commission.percent", "0", "false", '"FIFO"',
    "100", "100", "false", "50", "50", "50", "0", "2", "false", "false",
    "50", "true", "true", "false",
]

_CONFIG = {
    "pyramiding": "cfg.pyramiding = 4;",  # The constant permits four concurrent entries.
    "calc_on_order_fills": "cfg.calc_on_order_fills = true;",  # A true flag enables fill recalculation.
    "backtest_fill_limits_assumption": "cfg.backtest_fill_limits_assumption = 2;",  # Two ticks beyond the limit.
    "default_qty_type": "cfg.default_qty_type = static_cast<int>(QtyType::CASH);",  # Cash uses the cash enum.
    "default_qty_value": "cfg.default_qty_value = 7.5;",  # The declaration supplies 7.5 currency units.
    "initial_capital": "cfg.initial_capital = 800000.0;",  # Capital is stored as a double.
    "slippage": "cfg.slippage = 4;",  # Slippage is four integral ticks.
    "commission_type": "cfg.commission_type = static_cast<int>(CommissionType::CASH_PER_ORDER);",  # Per-order cash uses its enum.
    "commission_value": "cfg.commission_value = 1.25;",  # Commission is 1.25 per order.
    "process_orders_on_close": "cfg.process_orders_on_close = true;",  # A true flag enables close processing.
    "close_entries_rule": "cfg.close_entries_rule_any = true;",  # ANY enables the non-FIFO rule.
    "margin_long": "cfg.margin_long = 25.0;",  # Long margin is twenty-five percent.
    "margin_short": "cfg.margin_short = 50.0;",  # Short margin is fifty percent.
    "calc_on_every_history_tick": "cfg.calc_on_every_history_tick = true;",  # A true flag runs each history tick.
}


@pytest.mark.parametrize("form", ["literal", "name", "expression", "positional"])
@pytest.mark.parametrize("position,setting", list(enumerate(_SETTINGS)),
                         ids=[row[0] for row in _SETTINGS])
def test_all_settings_share_constant_binding(position, setting, form):
    name, literal, expression, expected = setting
    prefix = ""
    value = literal
    if form == "name":
        prefix = f"const SETTING = {literal}\n"
        value = "SETTING"
    elif form == "expression":
        value = expression
    if form == "positional":
        arguments = _POSITIONAL[:position] + [literal]
        declaration = f"strategy({', '.join(arguments)})"
    else:
        arguments = f"{name}={value}" if name == "title" else f'"Settings", {name}={value}'
        declaration = f"strategy({arguments})"
    result = transpile_full(_source(declaration, body="", prefix=prefix))
    assert result["strategyParams"][name] == expected
    if name in _CONFIG:
        assert _CONFIG[name] in _constructor(result["cpp"])
    if form == "name":
        direct = transpile_full(_source(declaration.replace("SETTING", literal), body=""))
        assert result["strategyParams"] == direct["strategyParams"]
        assert _constructor(result["cpp"]) == _constructor(direct["cpp"])
    # Earlier names and expressions are proven constants, so metadata has no unresolved setting.
    capabilities = emitted_receipt(_source(declaration, body="", prefix=prefix))
    assert name not in capabilities["unresolved"]
    if name in capabilities["declarations"]:
        assert capabilities["declarations"][name] == expected


@pytest.mark.parametrize("setting, value", [
    ("commission_type", "0"),  # Host enum numbers are not Pine commission words.
    ("default_qty_type", "false"),
    ("close_entries_rule", "1"),
    ("currency", "42"),
    ("scale", '"left"'),  # Only a scale constant has Pine's scale type.
    ("shorttitle", "scale.left"),
    ("format", "plot.style_line"),  # Comparing a style does not give it a text value.
    ("pyramiding", "strategy.cash"),
    ("commission_value", "true"),  # A bool must not turn into a fee of 1.0.
    ("process_orders_on_close", "1"),
])
def test_a_constant_of_the_wrong_type_cannot_silently_default(setting, value):
    line = f"    {setting}=chosen)"
    source = _source(f'strategy("Settings",\n{line}', body="", prefix=f"chosen = {value}\n")
    with pytest.raises(CompileError) as caught:
        transpile(source)
    diagnostic, = caught.value.diagnostics
    # The signature error belongs to the read on the fourth line, not the initializer.
    assert diagnostic.code == "PF-E2095"
    assert diagnostic.args["name"] == setting
    assert (diagnostic.location.line, diagnostic.location.col) == (4, line.index("chosen") + 1)


@pytest.mark.parametrize("argument", ["na", "missing", "true ? missing : strategy.commission.percent"])
def test_a_missing_commission_word_is_not_an_omitted_setting(argument):
    source = _source(
        f'strategy("Commission", commission_type=\n    {argument})',
        body="", prefix="const string missing = na\n",
    )
    with pytest.raises(CompileError) as caught:
        transpile(source)
    diagnostic, = caught.value.diagnostics
    # No selected value can supply the setting. Its first token follows four spaces.
    assert diagnostic.code == "PF-E5082"
    assert diagnostic.args == {"name": "commission_type"}
    assert (diagnostic.location.line, diagnostic.location.col) == (4, 5)


@pytest.mark.parametrize("expression", [
    'plot.style_line == "style_line"',
    "plot.style_line == hline.style_solid",
])
def test_a_setting_cannot_compare_styles_by_their_storage_text(expression):
    # A style only compares with a value of its own Pine type.
    with pytest.raises(CompileError, match="overlay"):
        transpile(_source(f'strategy("Styles", overlay={expression})', body=""))


@pytest.mark.parametrize("name", [row[0] for row in _SETTINGS])
@pytest.mark.parametrize("form", ["series", "input", "persistent", "qualified", "reassigned"])
def test_nonconstant_settings_are_located_errors(name, form):
    prefix, value, suffix = "", "close", ""
    if form == "input":
        prefix, value = "value = input.int(2)\n", "value"
    elif form == "persistent":
        prefix, value = "var int value = 2\n", "value"
    elif form == "qualified":
        prefix, value = "series int value = 2\n", "value"
    elif form == "reassigned":
        prefix, value, suffix = "value = 2\n", "value", "value := 3\n"
    arguments = f"{name}={value}" if name == "title" else f'"Nonconstant", {name}={value}'
    source = _source(f"strategy({arguments})", body=suffix, prefix=prefix)
    with pytest.raises(CompileError) as error:
        transpile(source, filename="nonconstant.pine")
    diagnostic = error.value.diagnostics[0]
    # The setting argument follows one directive and any one-line declaration.
    assert diagnostic.location.line == (2 if form == "series" else 3)
    assert diagnostic.location.file == "nonconstant.pine"
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.ANALYZER
    assert name in diagnostic.message and "constant" in diagnostic.message
    assert diagnostic.code == "PF-E5082"
    assert diagnostic.args == {"name": name}


@pytest.mark.parametrize("position", [
    4,   # Precision is the fifth positional parameter.
    5,   # Scale is the sixth positional parameter.
    7,   # Fill recalculation is the eighth positional parameter.
    11,  # Quantity type is the twelfth positional parameter.
    12,  # Quantity value is the thirteenth positional parameter.
    13,  # Initial capital is the fourteenth positional parameter.
    15,  # Slippage is the sixteenth positional parameter.
    16,  # Commission type is the seventeenth positional parameter.
    17,  # Commission value is the eighteenth positional parameter.
])
def test_positional_series_arguments_are_located_errors(position):
    arguments = ", ".join(_POSITIONAL[:position])
    source = f"//@version=6\nstrategy(\n    {arguments},\n    close)\n"
    with pytest.raises(CompileError, match="constant") as error:
        transpile(source, filename="positional.pine")
    # The series argument starts on its own fourth line at column five.
    diagnostic = error.value.diagnostics[0]
    assert diagnostic.location.line == 4
    assert diagnostic.location.col == 5
    assert diagnostic.location.file == "positional.pine"


def test_named_series_error_points_at_the_argument_value():
    source = '//@version=6\nstrategy("Arguments",\n    pyramiding=close)\n'
    with pytest.raises(CompileError, match="constant") as error:
        transpile(source, filename="named.pine")
    # Four spaces, ten letters and '=' put close at column sixteen on line three.
    diagnostic = error.value.diagnostics[0]
    assert diagnostic.location.line == 3
    assert diagnostic.location.col == 16
    assert diagnostic.location.file == "named.pine"


@pytest.mark.parametrize("expression", [
    "true ? 3 : close",
    "false and close > open",
    "true or bar_index > 0",
    "strategy.equity",
    "unknown_name",
])
def test_constant_selection_never_hides_a_series_dependency(expression):
    with pytest.raises(CompileError, match="constant"):
        transpile(_source(f'strategy("Dependencies", pyramiding={expression})', body=""))


@pytest.mark.parametrize("path", ("public", "unchecked", "direct"))
@pytest.mark.parametrize("name,value,expected", [
    ("default_qty_value", "8 / 2", 4.0),  # Pine v6 divides constant integers as floating point.
    ("precision", "int(8 / 2)", 4),  # The explicit integer cast restores an integer constant.
    ("pyramiding", "math.max(2, 5)", 5),  # The larger of two and five is five.
    ("default_qty_value", "math.avg(2, 6)", 4.0),  # The mean of two and six is four.
    ("precision", "math.round(2.5)", 3),  # Pine rounds a positive half upward.
    ("precision", "math.round(number=2.5)", 3),  # The declared number parameter keeps the half-up result.
    ("precision", "math.floor(3.75)", 3),  # Floor takes the greatest integer at most 3.75.
    ("overlay", "not (1 < 2)", False),  # One is less than two, so its negation is false.
    ("precision", "false ? int(1 / 0) : 4", 4),  # The constant condition leaves the invalid arm unevaluated.
])
def test_constant_operators_use_pine_values(name, value, expected, path):
    source = _source(f'strategy("Constant operators", {name}={value})', body="")
    if path == "direct":
        parameters = _analyze(source).strategy_params
    else:
        parameters = transpile_full(source, check_support=path == "public")["strategyParams"]
    assert parameters[name] == expected
    assert type(parameters[name]) is type(expected)


@pytest.mark.parametrize("path", ("public", "unchecked", "direct"))
@pytest.mark.parametrize("placement", ("header", "alias", "unselected"))
@pytest.mark.parametrize("setting,expression,keyword,code,arguments", [
    pytest.param(
        "pyramiding", "math.max(y=5, x=2)", "y", "PF-E5089",
        {"function": "math.max"}, id="variadic-max-y-x",
    ),
    pytest.param(
        "precision", "math.round(x=2.5)", "x", "PF-E5090",
        {"function": "math.round", "name": "x", "accepted": "number, precision"},
        id="fixed-round-x",
    ),
])
def test_math_keywords_in_declaration_constants_are_located_refusals(
    setting, expression, keyword, code, arguments, path, placement,
):
    # Preserve the exact TV-invalid expressions that used to be positive rows.
    prefix, value = "", expression
    if placement == "alias":
        prefix, value = f"pf_header_value = {expression}\n", "pf_header_value"
    elif placement == "unselected":
        value = f"true ? 7 : {expression}"
    source = _source(f'strategy("Constant operators", {setting}={value})',
                     body="", prefix=prefix)
    with pytest.raises(CompileError) as caught:
        if path == "direct":
            _analyze(source)
        else:
            transpile(source, filename="settings.pine", check_support=path == "public")
    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == code
    assert diagnostic.args == arguments
    assert (diagnostic.message, diagnostic.hint) == render_diagnostic(code, arguments)
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.ANALYZER
    start = source.index(expression) + expression.index(f"{keyword}=")
    line = source.count("\n", 0, start) + 1
    col = start - source.rfind("\n", 0, start)
    assert diagnostic.location.file == "settings.pine"
    assert (diagnostic.location.line, diagnostic.location.col,
            diagnostic.location.end_col) == (line, col, col + len(keyword))


def test_earlier_constant_aliases_resolve_in_source_order():
    source = _source(
        'strategy("Aliases", default_qty_type=strategy.fixed, default_qty_value=TOTAL)',
        prefix="const int BASE = 2\nconst int TOTAL = BASE * 2 + 1\n",
    )
    # Twice two plus one is five contracts.
    assert "cfg.default_qty_value = 5.0;" in _constructor(transpile(source))


@pytest.mark.parametrize("declaration", [
    "const string kind = strategy.commission.percent\n",
    "const bool usePercent = plot.style_line != plot.style_area\n"
    "kind = usePercent ? strategy.commission.percent : strategy.commission.cash_per_order\n",
], ids=["typed", "conditional"])
def test_a_word_can_supply_a_setting_and_select_another_setting(declaration):
    named = _source(
        'strategy("Aliases", default_qty_type=unit, commission_type=kind, '
        'process_orders_on_close=kind == strategy.commission.percent)',
        prefix=(
            "const string firstUnit = strategy.cash\n"
            "const string nextUnit = firstUnit\n"
            "unit = nextUnit\n" + declaration
        ),
    )
    # The two styles differ, so the conditional also selects percent. The aliases hold cash.
    direct = _source(
        'strategy("Aliases", default_qty_type=strategy.cash, '
        'commission_type=strategy.commission.percent, process_orders_on_close=true)',
    )
    actual, expected = map(transpile_full, (named, direct))
    assert actual["strategyParams"] == expected["strategyParams"]
    constructor = _constructor(actual["cpp"])
    assert constructor == _constructor(expected["cpp"])
    assert "cfg.commission_type = static_cast<int>(CommissionType::PERCENT);" in constructor
    assert "cfg.process_orders_on_close = true;" in constructor


def test_commission_from_a_string_constant_has_the_same_net_profit():
    body = """if bar_index % 10 == 0
    strategy.entry("Long", strategy.long)
if bar_index % 10 == 5
    strategy.close("Long")
observed_net = strategy.netprofit
observed_trades = strategy.closedtrades
"""
    driver = r"""
#include <iomanip>
#include <iostream>
int main() {
    Bar bars[8];
    for (int i = 0; i < 8; ++i)
        bars[i] = {100, 100, 100, 100, 1, (i + 1) * 60000LL};
    GeneratedStrategy strategy;
    strategy.run(bars, 8, "1", "1");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    std::cout << strategy.observed_trades << ' ' << std::setprecision(17) << strategy.observed_net;
}
"""

    def profit(settings, prefix="", check=""):
        source = _source(f'strategy("Constant settings"{settings})', body + check, prefix)
        output = run_emitted_tu(transpile(source), driver, opt="-O0", label="commission")
        count, net = output.split()
        assert int(count) > 0, f"NOT COMPARED: expected a closed trade, got {count}"
        return float(net)

    named = profit(
        ", commission_type=kind, commission_value=0.1",
        "const string kind = strategy.commission.percent\n",
        'if not (kind == strategy.commission.percent)\n    runtime.error("Commission changed")\n',
    )
    direct = profit(", commission_type=strategy.commission.percent, commission_value=0.1")
    # With flat prices the commission alone reduces the profit of the round trip.
    free = profit("")
    assert named == direct < free


@pytest.mark.parametrize("declaration,fragment", [
    ('strategy("Duplicate", title="Again")', "both positionally and by keyword"),
    ('strategy("Duplicate", "Short", shorttitle="Again")', "both positionally and by keyword"),
    ('strategy("Duplicate", pyramiding=2, pyramiding=3)', "duplicate keyword argument"),
    ("strategy(" + ", ".join(_POSITIONAL + ["false"]) + ")", "too many positional arguments"),
])
def test_declaration_binding_rejects_duplicate_and_excess_arguments(declaration, fragment):
    # A parameter has one slot, and the complete signature has no extra positional slot.
    with pytest.raises(CompileError) as error:
        transpile(_source(declaration, body=""))
    assert fragment in str(error.value)


def test_strategy_declaration_diagnostics_are_extracted():
    from tests.test_call_argument_order import MESSAGE

    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, str(root / "scripts" / "gen_diagnostics_catalog.py"), "--list"],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    extracted = {line.split(" || ", 1)[0] for line in result.stdout.splitlines()}
    expected = {
        f"error {MESSAGE}",
        "error strategy(): too many positional arguments (expected {expected_count}, got {actual_count})",  # Counts stay named.
        "error strategy(): argument ''{name}'' passed both positionally and by keyword",  # ICU escapes both quotes.
        "error strategy(): setting ''{name}'' must be a compile-time constant",  # Only the setting name varies.
    }
    assert expected <= extracted


@pytest.mark.parametrize("declaration, code, message, arguments, line, column", [
    ('strategy("Constants",\n    pyramiding=close)', "PF-E5082",
     "strategy(): setting 'pyramiding' must be a compile-time constant",
     {"name": "pyramiding"}, 3, 16),  # Four spaces and pyramiding= put close at column sixteen.
    ('strategy("Duplicate",\n    title="Again")', "PF-E5081",
     "strategy(): argument 'title' passed both positionally and by keyword",
     {"name": "title"}, 3, 11),  # Four spaces and title= put the duplicate value at column eleven.
    ("strategy(\n    " + ",\n    ".join(_POSITIONAL + ["false"]) + "\n)", "PF-E5080",
     "strategy(): too many positional arguments (expected 34, got 35)",
     {"expected_count": 34, "actual_count": 35}, 37, 5),  # After 34 slots, the extra value is on line 37.
])
def test_declaration_diagnostics_keep_codes_arguments_and_locations(
    declaration, code, message, arguments, line, column,
):
    with pytest.raises(CompileError) as error:
        transpile(_source(declaration, body=""), filename="settings.pine")
    diagnostic, = error.value.diagnostics
    assert diagnostic.code == code
    assert diagnostic.args == arguments
    assert diagnostic.message == message
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.ANALYZER
    assert diagnostic.location.file == "settings.pine"
    assert (diagnostic.location.line, diagnostic.location.col) == (line, column)


@pytest.mark.parametrize("body, journal, token", [
    ("var a = array.from(2, 5)\na.push(7)\n", "_pf_array_journal",
     "{&this->a, _pf_next_generation}"),  # A direct array append enrolls its stable root.
    ('var m = map.new<string, int>()\nm.put("a", 2)\n', "_pf_graph_journal",
     "{&this->m, _pf_next_generation}"),  # A direct map write enrolls its stable root.
])
def test_true_constant_expression_enables_collection_journals(body, journal, token):
    result = transpile_full(_source(
        'strategy("Fill recalculation", calc_on_order_fills=1 == 1)', body=body,
    ))
    # One equals one, enabling fill recalculation and a journal token for the collection.
    assert result["strategyParams"]["calc_on_order_fills"] is True
    assert "cfg.calc_on_order_fills = true;" in _constructor(result["cpp"])
    assert journal in result["cpp"]
    assert token in result["cpp"]


@pytest.mark.parametrize("value", ["true", "not false", "ENABLED"])
def test_magnifier_export_uses_the_resolved_boolean(value):
    prefix = "const bool ENABLED = true\n" if value == "ENABLED" else ""
    source = _source(f'strategy("Magnification", use_bar_magnifier={value})',
                     body="", prefix=prefix)
    # Every spelling is true, so each advertises the same magnifier requirement.
    assert "int strategy_declares_bar_magnifier(void)" in transpile(source)


@pytest.mark.parametrize("value", ["700", "350 * 2", "DEPTH"])
def test_history_capacity_uses_the_resolved_constant(value):
    prefix = "const int DEPTH = 700\n" if value == "DEPTH" else ""
    source = _source(
        f'strategy("History capacity", max_bars_back={value})',
        body="previous = close[1]\n", prefix=prefix,
    )
    # The declaration requests 700 slots for the history buffer.
    assert "{700}" in transpile(source)


def test_scale_constant_carriers_need_no_runtime_initializer():
    source = _source(
        'strategy("Scale constant", scale=SIDE, initial_capital=1000000, '
        "default_qty_type=strategy.fixed, default_qty_value=1)",
        prefix="const SIDE = scale.left\n",
    )
    cpp = transpile(source)
    # The scale is left; fixed size 1 opens on bar 6 and closes on bar 16 at price 100.
    assert transpile_full(source)["strategyParams"]["scale"] == "scale.left"
    assert "scale" not in emitted_receipt(source)["unresolved"]
    opened, trades = _run(cpp)
    assert opened == (1.0, 1.0)
    assert trades == [(1.0, 100.0, 100.0, 6.0, 16.0)]


def test_scale_constant_can_also_be_read_after_the_declaration():
    # TradingView lets the same scale supply the setting and a variable.
    source = _source(
        'strategy("Scale usage", scale=SIDE)', body="observed = SIDE\n",
        prefix="const SIDE = scale.left\n",
    )
    result = transpile_full(source)
    assert result["strategyParams"]["scale"] == "scale.left"
    assert "observed = SIDE;" in result["cpp"]


def test_scale_constant_is_not_a_quantity():
    source = _source(
        'strategy("Scale usage", scale=SIDE)',
        body='consume(x) =>\n    strategy.entry("L", strategy.long, qty=x)\nunused = consume(SIDE)\n',
        prefix="const SIDE = scale.left\n",
    )
    # Pine's qty parameter requires a number; a scale has its own type.
    with pytest.raises(CompileError, match="scale_type as float.*qty"):
        transpile(source)


# TradingView's refusal of another text names the texts of the sizing constants:
# "fixed", "cash_per_order" (strategy.cash) and "percent_of_equity".
@pytest.mark.parametrize("value", [
    'strategy.cash + ""',
    'true ? "cash_per_order" : "fixed"',
    "MODE",
])
def test_computed_enum_strings_reach_the_sizing_enum(value):
    prefix = 'const string MODE = "cash_per_order"\n' if value == "MODE" else ""
    source = _source(
        f'strategy("Cash sizing", default_qty_type={value}, default_qty_value=500)',
        body="", prefix=prefix,
    )
    # Every expression selects cash sizing rather than contracts or equity percent.
    assert "cfg.default_qty_type = static_cast<int>(QtyType::CASH);" in _constructor(transpile(source))


@pytest.mark.parametrize("held", [False, True], ids=["in place", "in a variable"])
@pytest.mark.parametrize("name, word, constant", [
    ("default_qty_type", "fixed", "strategy.fixed"),
    ("default_qty_type", "percent_of_equity", "strategy.percent_of_equity"),
    # TradingView, for a word it doesn't know: 'Possible values: ["fixed",
    # "cash_per_order", "percent_of_equity"]' (CE10036).
    ("default_qty_type", "cash_per_order", "strategy.cash"),
    ("commission_type", "percent", "strategy.commission.percent"),
    ("commission_type", "cash_per_order", "strategy.commission.cash_per_order"),
    ("commission_type", "cash_per_contract", "strategy.commission.cash_per_contract"),
    ("currency", "EUR", "currency.EUR"),
    ("currency", "NONE", "currency.NONE"),
    ("format", "percent", "format.percent"),
])
def test_a_setting_word_is_its_constant(name, word, constant, held):
    prefix = f'const string WORD = "{word}"\n' if held else ""
    written, named = (
        transpile_full(_source(f'strategy("Setting words", {name}={value})', prefix=prefix))
        for value in ("WORD" if held else f'"{word}"', constant)
    )
    # The constant holds the word, so the two declarations are one strategy.
    assert written["strategyParams"] == named["strategyParams"]
    assert written["cpp"] == named["cpp"]


@pytest.mark.parametrize("value", ['"E" + "UR"', 'true ? "EUR" : "USD"', "WORD"])
def test_computed_currency_words_reach_the_engine_as_their_constant(value):
    prefix = 'const string WORD = "EUR"\n' if value == "WORD" else ""
    source = _source(f'strategy("Account", currency={value})', body="", prefix=prefix)
    # The engine compares this spelling with the currency of the chart's symbol.
    assert emitted_receipt(source)["declarations"]["currency"] == "currency.EUR"


def test_a_cash_size_written_as_a_text_is_an_amount_of_money():
    source = _source(
        'strategy("Cash size", initial_capital=1000000, default_qty_type="cash_per_order", '
        "default_qty_value=500)",
    )
    # 500 of the account's money at the flat price 100 buys 500 / 100 = 5 units, not 500.
    opened, trades = _run(transpile(source))
    assert opened == (1.0, 5.0)
    assert trades == [(5.0, 100.0, 100.0, 6.0, 16.0)]
