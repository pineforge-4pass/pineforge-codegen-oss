"""Source-host configuration, overrides, and dynamic risk setter emission."""

from __future__ import annotations

import itertools
import re
import subprocess

import pytest

from tests import _compile as compile_env
from tests._legacy_cpp import legacy_cpp, without_magnifier_number
from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError, Phase


_CONFIG_SOURCE = '''//@version=6
strategy("source host config", process_orders_on_close=true,
    calc_on_order_fills=true, initial_capital=123.0,
    default_qty_type=strategy.cash, default_qty_value=2.0, pyramiding=3,
    commission_type=strategy.commission.cash_per_contract,
    commission_value=4.0, slippage=5, margin_long=6.0, margin_short=7.0,
    close_entries_rule="ANY")
src = input.source(close, "source")
'''


def _constructor(cpp: str) -> str:
    start = cpp.index("    explicit GeneratedStrategy()")
    end = cpp.index("    void set_strategy_override", start)
    return cpp[start:end]


def _override(cpp: str) -> str:
    start = cpp.index("    void set_strategy_override")
    end = cpp.index("\n#ifndef PINEFORGE_HAS_SCRIPT_RUN_PREPARE_V1", start)
    return cpp[start:end]


def test_constructor_configures_the_source_host_once_in_legacy_write_order():
    constructor = _constructor(transpile(_CONFIG_SOURCE))
    expected = [
        "pineforge::source::PineStrategyConfig cfg{};",
        "cfg.process_orders_on_close = true;",
        "cfg.calc_on_order_fills = true;",
        "cfg.initial_capital = 123.0;",
        "cfg.default_qty_type = static_cast<int>(QtyType::CASH);",
        "cfg.default_qty_value = 2.0;",
        "cfg.pyramiding = 3;",
        "cfg.commission_type = static_cast<int>(CommissionType::CASH_PER_CONTRACT);",
        "cfg.commission_value = 4.0;",
        "cfg.slippage = 5;",
        "cfg.margin_long = 6.0;",
        "cfg.margin_short = 7.0;",
        "cfg.close_entries_rule_any = true;",
        "cfg.src_series_active = true;",
        "configure_pine_strategy(cfg);",
    ]
    assert [constructor.index(line) for line in expected] == sorted(
        constructor.index(line) for line in expected
    )
    assert constructor.count("configure_pine_strategy(cfg);") == 1

    for member in (
        "process_orders_on_close_",
        "calc_on_order_fills_",
        "initial_capital_",
        "default_qty_type_",
        "default_qty_value_",
        "pyramiding_",
        "commission_type_",
        "commission_value_",
        "slippage_",
        "margin_long_",
        "margin_short_",
        "close_entries_rule_any_",
        "_src_series_active_",
    ):
        assert f"{member} =" not in constructor


def test_runtime_overrides_use_the_source_host_adapter_entry_for_all_keys():
    override = _override(legacy_cpp(transpile(_CONFIG_SOURCE)))
    assert re.findall(r'key == "([^"]+)"', override) == [
        "initial_capital",
        "commission_value",
        "default_qty_value",
        "pyramiding",
        "slippage",
        "process_orders_on_close",
        "calc_on_order_fills",
        "close_entries_rule",
        "default_qty_type",
        "commission_type",
        "max_unfilled_orders",
    ]
    for field in (
        "initial_capital",
        "commission_value",
        "default_qty_value",
        "pyramiding",
        "slippage",
        "process_orders_on_close",
        "calc_on_order_fills",
        "close_entries_rule",
        "default_qty_type",
        "commission_type",
        "max_unfilled_orders",
    ):
        assert f"overrides.{field} =" in override
    assert override.count(
        "pineforge::source::PineStrategyHost::set_strategy_override(overrides);"
    ) == 1

    for member in (
        "initial_capital_",
        "commission_value_",
        "default_qty_value_",
        "pyramiding_",
        "slippage_",
        "process_orders_on_close_",
        "calc_on_order_fills_",
        "close_entries_rule_any_",
        "default_qty_type_",
        "commission_type_",
    ):
        assert f"{member} =" not in override


def _risk_setters(cpp: str) -> tuple[list[str], list[str]]:
    setup = cpp.index("    void prepare_script_run(")
    callback = cpp.index("    void on_source_bar(", setup)

    def calls(start):
        body = cpp[start:cpp.index("\n    }", start)]
        return [line.strip() for line in body.splitlines()
                if line.lstrip().startswith("set_pine_risk_")]

    return calls(setup), calls(callback)


_DIRECTION_HEADER = '//@version=6\nstrategy("first bar direction")\n'
_FIRST_ENTRY = 'if bar_index == 0\n    strategy.entry("F", strategy.{side}, qty = 2)\n'
_ALLOW_LONG = "strategy.risk.allow_entry_in(strategy.direction.long)\n"


@pytest.mark.parametrize("allowed,forbidden,value", [
    ("long", "short", 1),
    ("short", "long", -1),
])
def test_last_direction_rule_applies_before_the_first_entry(allowed, forbidden, value):
    cpp = transpile(
        _DIRECTION_HEADER + _FIRST_ENTRY.format(side=forbidden)
        + f"strategy.risk.allow_entry_in(strategy.direction.{allowed})\n"
    )
    setup, callback = _risk_setters(cpp)
    assert setup == [f"set_pine_risk_direction({value});"]
    assert callback == setup
    assert cpp.index("strategy_entry(", cpp.index("void on_source_bar(")) < cpp.rindex(callback[0])


def test_direction_setup_is_independent_of_statement_order():
    entry = _FIRST_ENTRY.format(side="short")
    first, _ = _risk_setters(transpile(_DIRECTION_HEADER + _ALLOW_LONG + entry))
    last, _ = _risk_setters(transpile(_DIRECTION_HEADER + entry + _ALLOW_LONG))
    assert first == last


def test_no_direction_rule_needs_no_setup():
    cpp = transpile(_DIRECTION_HEADER + _FIRST_ENTRY.format(side="short"))
    assert _risk_setters(cpp) == ([], [])


def test_position_dependent_direction_stays_in_the_callback_only():
    cpp = transpile(
        _DIRECTION_HEADER + _FIRST_ENTRY.format(side="short")
        + "strategy.risk.allow_entry_in(strategy.position_size > 0 ? "
        "strategy.direction.long : strategy.direction.all)\n"
    )
    setup, callback = _risk_setters(cpp)
    assert setup == []
    call, = callback
    assert call.startswith("set_pine_risk_direction(")
    assert "signed_position_size()" in call


@pytest.mark.parametrize("declarations,value", [
    ("", "math.round(input.float(2.5))"),
    ("", "strategy.initial_capital / 1000"),
    ("", "syminfo.mintick > 0 ? 2 : 1"),
    ("tight = input.bool(true)\nbase = input.int(4)\n", "tight ? int(base / 2) : base"),
    ("enum Mode\n    one\n    two\nmode = input.enum(Mode.two)\n", "mode == Mode.one ? 1 : 2"),
    ("", "syminfo.session == session.regular ? 2 : 1"),
    # A function's value is as fixed as its arguments and what it reads.
    ("cap_value() => 10\n", "cap_value()"),
    ("base = input.int(4)\nscaled(n) =>\n    total = 0\n    for i = 1 to n\n"
     "        total += i * base\n    total\n", "scaled(2)"),
    ("cap = switch input.string(\"low\")\n    \"low\" => 1\n    => 2\n", "cap"),
    ("limits(n) => [n, n * 10]\n[small, large] = limits(input.int(2))\n", "large"),
], ids=("pure-call", "initial-capital", "syminfo", "input-aliases", "enum-input",
        "session-name", "function", "function-with-a-loop", "switch", "tuple"))
def test_a_limit_known_before_the_run_is_set_in_its_setup(declarations, value):
    setup, callback = _risk_setters(transpile(
        _DIRECTION_HEADER + declarations + _FIRST_ENTRY.format(side="long")
        + f"strategy.risk.max_position_size({value})\n"
    ))
    for calls in (setup, callback):
        call, = calls
        assert call.startswith("set_pine_risk_max_position_size((double)(")


def test_a_function_in_the_setup_reads_the_script_variable_only_until_the_rules_are_set():
    cpp = transpile(
        _DIRECTION_HEADER
        + "base = input.int(4)\ntreble = base * 3\nshare(part) => treble / part\n"
        + "strategy.risk.max_position_size(share(2))\n"
    )
    (rule,), _ = _risk_setters(cpp)
    preparation = cpp.split("void prepare_script_run(", 1)[1].split("\n    }", 1)[0]
    reset, stored, reset_again = [
        line for line in preparation.splitlines() if "this->treble = " in line
    ]
    # Bar 0 finds the variable as it does without the rule.
    assert reset == reset_again != stored
    assert preparation.index(stored) < preparation.index(rule) < preparation.rindex(reset)


@pytest.mark.parametrize("declarations,value", [
    ("", "close"),
    ("", "strategy.equity / close"),
    ("", "ta.sma(close, 5)"),
    ("", "bar_index + 1"),
    ("lots = 10\nlots := 20\n", "lots"),
    ("calls() =>\n    var n = 0\n    n += 1\n    n\n", "calls()"),
    ("half(v) => v / 2\n", "half(close)"),
    ("cap = switch\n    bar_index > 0 => 2\n    => 1\n", "cap"),
    ("", 'request.security(syminfo.tickerid, "1D", 10)'),
], ids=("price", "equity", "series-call", "bar-index", "reassigned", "function-state",
        "function-of-the-price", "switch-on-the-bar", "request"))
def test_a_limit_read_while_the_script_runs_starts_at_its_line(declarations, value):
    setup, callback = _risk_setters(transpile(
        _DIRECTION_HEADER + declarations + _FIRST_ENTRY.format(side="long")
        + f"strategy.risk.max_position_size({value})\n"
    ))
    assert setup == []
    assert len(callback) == 1


def test_setup_selects_each_direction_separately_through_input_aliases():
    cpp = transpile(
        _DIRECTION_HEADER
        + 'useShort = input.bool(false, "Short only")\n'
        + "useLong = not useShort\n"
        + "side = useLong ? strategy.direction.long : strategy.direction.short\n"
        + "strategy.risk.allow_entry_in(strategy.position_size > 0 ? side : strategy.direction.all)\n"
        + "strategy.risk.allow_entry_in(value = side)\n"
    )
    setup, callback = _risk_setters(cpp)
    assert len(setup) == 1
    assert len(callback) == 2
    assert "signed_position_size()" in callback[0]
    preparation = cpp.split("void prepare_script_run(", 1)[1].split("\n    }", 1)[0]
    assert "signed_position_size()" not in preparation
    assert preparation.index('get_input_bool("Short only",') < preparation.index(setup[0])


def test_risk_calls_use_explicit_source_host_setters_without_member_writes():
    cpp = transpile('''//@version=6
strategy("source host risk")
strategy.risk.allow_entry_in(strategy.direction.long)
strategy.risk.max_cons_loss_days(2)
strategy.risk.max_drawdown(3.0, strategy.percent_of_equity)
strategy.risk.max_drawdown(4.0, strategy.cash)
strategy.risk.max_intraday_loss(5.0, strategy.percent_of_equity)
strategy.risk.max_intraday_filled_orders(6)
strategy.risk.max_position_size(7.0)
''')
    setup, calls = _risk_setters(cpp)
    # TradingView holds a limit from the first bar, so every rule whose value
    # is known before the run is set in its setup too.
    assert setup == calls == [
        "set_pine_risk_direction(1);",
        "set_pine_risk_max_cons_loss_days((int)(2));",
        "set_pine_risk_max_drawdown((double)(3.0), true);",
        "set_pine_risk_max_drawdown((double)(4.0), false);",
        "set_pine_risk_max_intraday_loss((double)(5.0), true);",
        "set_pine_risk_max_intraday_filled_orders((int)(6));",
        "set_pine_risk_max_position_size((double)(7.0));",
    ]
    for member in (
        "risk_direction_",
        "risk_max_cons_loss_days_",
        "risk_max_drawdown_",
        "risk_max_drawdown_is_pct_",
        "risk_max_intraday_loss_",
        "risk_max_intraday_loss_is_pct_",
        "max_intraday_filled_orders_",
        "risk_max_position_size_",
    ):
        assert f"{member} =" not in cpp


def test_risk_direction_uses_the_pine_signed_encoding_for_all_values():
    cpp = transpile('''//@version=6
strategy("source host direction encoding")
strategy.risk.allow_entry_in(strategy.direction.short)
strategy.risk.allow_entry_in(strategy.direction.long)
strategy.risk.allow_entry_in(strategy.direction.all)
''')

    setup, calls = _risk_setters(cpp)
    assert setup == calls == [
        "set_pine_risk_direction(-1);",
        "set_pine_risk_direction(1);",
        "set_pine_risk_direction(0);",
    ]


def test_risk_percent_flags_are_true_only_for_percent_of_equity():
    cpp = transpile('''//@version=6
strategy("source host percent flags")
strategy.risk.max_drawdown(10, strategy.percent_of_equity)
strategy.risk.max_drawdown(500, strategy.cash)
strategy.risk.max_intraday_loss(10, strategy.percent_of_equity)
strategy.risk.max_intraday_loss(500, strategy.cash)
''')

    setup, calls = _risk_setters(cpp)
    assert setup == calls == [
        "set_pine_risk_max_drawdown((double)(10), true);",
        "set_pine_risk_max_drawdown((double)(500), false);",
        "set_pine_risk_max_intraday_loss((double)(10), true);",
        "set_pine_risk_max_intraday_loss((double)(500), false);",
    ]


@pytest.mark.parametrize("risk_func", ("max_drawdown", "max_intraday_loss"))
@pytest.mark.parametrize("enum_member", ("percent_of_equity", "cash"))
@pytest.mark.parametrize(
    ("declaration", "type_argument", "value"),
    (
        ("", "type = strategy.{enum_member}", 11),
        ("t = strategy.{enum_member}\n", "t", 12),
        ("t = strategy.{enum_member}\n", "type = t", 13),
    ),
    ids=("A2-keyword", "A3-variable", "variable-keyword"),
)
def test_risk_type_argument_uses_the_supplied_enum(
    risk_func, enum_member, declaration, type_argument, value,
):
    source = (
        '//@version=6\nstrategy("source host risk type")\n'
        + declaration.format(enum_member=enum_member)
        + f"strategy.risk.{risk_func}({value}, "
        + type_argument.format(enum_member=enum_member)
        + ")\n"
    )
    setup, calls = _risk_setters(transpile(source))
    expected_flag = "true" if enum_member == "percent_of_equity" else "false"
    assert setup == calls == [
        f"set_pine_risk_{risk_func}((double)({value}), {expected_flag});"
    ]


@pytest.mark.parametrize("risk_func", ("max_drawdown", "max_intraday_loss"))
def test_risk_omitted_type_preserves_the_cash_flag(risk_func):
    cpp = transpile(
        '//@version=6\nstrategy("omitted risk type")\n'
        f"strategy.risk.{risk_func}(21)\n"
    )
    assert f"set_pine_risk_{risk_func}((double)(21), false);" in cpp


@pytest.mark.parametrize("risk_func", ("max_drawdown", "max_intraday_loss"))
@pytest.mark.parametrize("type_argument", ("t", "type = t"))
@pytest.mark.parametrize(
    ("initial", "assigned", "assigned_text", "assigned_value"),
    # TradingView's list of the size kinds gives strategy.cash the text "cash_per_order".
    (("cash", "percent_of_equity", "percent_of_equity", 1),
     ("percent_of_equity", "cash", "cash_per_order", 2)),
)
def test_risk_reassigned_type_reads_the_current_value(
    risk_func, type_argument, initial, assigned, assigned_text, assigned_value,
):
    cpp = transpile(
        '//@version=6\nstrategy("reassigned risk type")\n'
        f"t = strategy.{initial}\n"
        f"t := strategy.{assigned}\n"
        f"strategy.risk.{risk_func}(14, {type_argument})\n"
    )
    calls = [
        line.strip() for line in cpp.splitlines()
        if line.lstrip().startswith(f"set_pine_risk_{risk_func}(")
    ]
    assert len(calls) == 1
    # The flag must read t after its write, rather than use its initializer.
    conversion = (
        r"\(\[&\]\(\) -> int \{ const std::string _pf_qty_type = "
        r"\(t(?:\[0\])?\); "
        r'if \(_pf_qty_type == std::string\("fixed"\)\) return 0; '
        r'if \(_pf_qty_type == std::string\("percent_of_equity"\)\) return 1; '
        r'if \(_pf_qty_type == std::string\("cash_per_order"\)\) return 2; '
        # An unknown text stops the run with TradingView's sentence.
        + re.escape(
            r'throw std::invalid_argument("Invalid value \"" + _pf_qty_type + '
            rf'"\" for \"type\" parameter of the \"strategy.risk.{risk_func}()\" function. '
            r'Possible values: [\"fixed\", \"cash_per_order\", \"percent_of_equity\"]"); }())'
        )
    )
    assert re.fullmatch(
        rf"set_pine_risk_{risk_func}\(\(double\)\(14\), "
        rf"\(\({conversion}\) == static_cast<int>\(QtyType::PERCENT_OF_EQUITY\)\)\);",
        calls[0],
    )
    assert (
        f'if (_pf_qty_type == std::string("{assigned_text}")) return {assigned_value};'
        in calls[0]
    )
    write = re.search(
        rf'\bt(?:\.update\(std::string\("{assigned_text}"\)\)'
        rf'| = std::string\("{assigned_text}"\));', cpp,
    )
    assert write is not None
    assert write.start() < cpp.index(calls[0])


@pytest.mark.parametrize("risk_func", ("max_drawdown", "max_intraday_loss"))
@pytest.mark.parametrize("keyword", ("", "type = "))
def test_risk_computed_type_emits_the_selection(risk_func, keyword):
    cpp = transpile(
        '//@version=6\nstrategy("computed risk type")\n'
        'use_percent = input.bool(true, "Use percent")\n'
        f"strategy.risk.{risk_func}(15, {keyword}"
        "use_percent ? strategy.percent_of_equity : strategy.cash)\n"
    )
    (setup,), (call,) = _risk_setters(cpp)
    for line in (setup, call):
        assert line.startswith(f"set_pine_risk_{risk_func}((double)(15), ")
        assert "? (1) : (2)" in line
        assert line.endswith(
            " == static_cast<int>(QtyType::PERCENT_OF_EQUITY)));"
        )
    assert "use_percent" in call
    # Before the first bar the input is read, not the script's own variable.
    assert "use_percent" not in setup
    preparation = cpp.split("void prepare_script_run(", 1)[1].split("\n    }", 1)[0]
    assert preparation.index('get_input_bool("Use percent",') < preparation.index(setup)


@pytest.mark.parametrize("risk_func", ("max_drawdown", "max_intraday_loss"))
def test_risk_type_alias_uses_its_lexical_declaration(risk_func):
    cpp = transpile(
        '//@version=6\nstrategy("shadowed risk type")\n'
        "t = strategy.cash\n"
        "if close > open\n"
        "    t = strategy.percent_of_equity\n"
        "    x = t\n"
        f"strategy.risk.{risk_func}(17, type = t)\n"
    )
    setup, calls = _risk_setters(cpp)
    assert setup == calls == [f"set_pine_risk_{risk_func}((double)(17), false);"]


@pytest.mark.parametrize("argument", ("{depth}", "num = {depth}"))
@pytest.mark.parametrize(
    ("declarations", "expected"),
    (
        ("const int DEPTH = 800\n", 800),
        ("const int BASE = 640\nconst int DEPTH = BASE + 160\n", 800),
        ("const int DEPTH = 1200\n", 1200),
    ),
    ids=("constant", "constant-expression", "larger-constant"),
)
def test_max_bars_back_const_depth_matches_literal(argument, declarations, expected):
    # Both forms request the same buffer, including beyond the engine's 500.
    for prefix, depth in (("", str(expected)), (declarations, "DEPTH")):
        cpp = transpile(
            '//@version=6\nstrategy("supplied history depth")\n'
            + prefix
            + f"max_bars_back(close, {argument.format(depth=depth)})\n"
            + "y = close[700]\nplot(y)\n"
        )
        assert f"Series<double> _s_close{{{expected}}};" in cpp


@pytest.mark.parametrize(
    ("body", "expected"),
    (
        (
            "decoy() =>\n"
            "    const int DEPTH = 1200\n"
            "    DEPTH\n"
            "max_bars_back(close, DEPTH)\n",
            800,
        ),
        (
            "if close > open\n"
            "    const int DEPTH = 1200\n"
            "    max_bars_back(close, DEPTH)\n",
            1200,
        ),
    ),
    ids=("out-of-scope-decoy", "local-shadow"),
)
def test_max_bars_back_const_depth_uses_the_lexical_binding(body, expected):
    cpp = transpile(
        '//@version=6\nstrategy("scoped history depth")\n'
        "const int DEPTH = 800\n"
        + body
        + "y = close[700]\nplot(y)\n"
    )
    assert f"Series<double> _s_close{{{expected}}};" in cpp


@pytest.mark.parametrize("keyword", ("", "num = "))
@pytest.mark.parametrize(
    ("prefix", "depth", "indent"),
    (
        ("", "0", ""),
        ("", "-800", ""),
        ("const int DEPTH = 0\n", "DEPTH", ""),
        ("const int DEPTH = -800\n", "DEPTH", ""),
        ('DEPTH = input.int(800, "Depth")\n', "DEPTH", ""),
        ("DEPTH = 800\nDEPTH := 1200\n", "DEPTH", ""),
        ("const int DEPTH = 800\n", "bar_index + DEPTH", ""),
        (
            "const int DEPTH = 800\n"
            "if close > open\n"
            "    int DEPTH = bar_index\n",
            "DEPTH",
            "    ",
        ),
    ),
    ids=(
        "zero", "negative", "const-zero", "const-negative",
        "input", "reassigned", "series-expression", "dynamic-shadow",
    ),
)
def test_max_bars_back_unsupported_depth_has_a_located_diagnostic(
    keyword, prefix, depth, indent,
):
    call = f"{indent}max_bars_back(close, {keyword}{depth})"
    source = (
        '//@version=6\nstrategy("unsupported history depth")\n'
        + prefix + call + "\ny = close[700]\nplot(y)\n"
    )
    with pytest.raises(CompileError) as caught:
        transpile(source)
    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == "PF-E5093"
    assert diagnostic.phase == Phase.CODEGEN
    assert diagnostic.message == (
        "max_bars_back(): num must resolve to a positive compile-time integer."
    )
    assert diagnostic.args == {}
    assert (diagnostic.location.line, diagnostic.location.col) == (
        source.splitlines().index(call) + 1,
        call.index(depth, call.index(",")) + 1,
    )


_MAGNIFIER_SOURCE = '''//@version=6
strategy("magnifier"{declaration})
if close > open
    strategy.entry("L", strategy.long)
'''
_MAGNIFIER_EXPORT = (
    "    int strategy_declares_bar_magnifier(void) {\n"
    "        return 1;\n"
    "    }\n"
    "}\n"
)


def test_a_declared_bar_magnifier_is_exported_to_the_host():
    """tests/test_e2e_bar_magnifier_flag.py replays the TradingView tapes."""
    cpp = transpile(_MAGNIFIER_SOURCE.format(declaration=", use_bar_magnifier=true"))
    extern_c = cpp[cpp.index('extern "C" {'):]
    assert extern_c.endswith(_MAGNIFIER_EXPORT)


def test_no_export_unless_the_magnifier_is_declared_true():
    omitted = transpile(_MAGNIFIER_SOURCE.format(declaration=""))
    declared_off = transpile(_MAGNIFIER_SOURCE.format(declaration=", use_bar_magnifier=false"))
    assert "strategy_declares_bar_magnifier" not in omitted
    assert declared_off == omitted.replace(
        'strategy("magnifier")', 'strategy("magnifier", use_bar_magnifier=false)')


def test_an_earlier_constant_enables_the_bar_magnifier_export():
    from pineforge_codegen import transpile_full

    result = transpile_full(
        "//@version=6\n"
        "const bool MAGNIFY = true\n"
        + _MAGNIFIER_SOURCE.format(declaration=", use_bar_magnifier=MAGNIFY")
        .removeprefix("//@version=6\n"))
    # The earlier MAGNIFY constant is true, so the host receives the magnifier export.
    assert result["strategyParams"]["use_bar_magnifier"] is True
    extern_c = result["cpp"][result["cpp"].index('extern "C" {'):]
    assert extern_c.endswith(_MAGNIFIER_EXPORT)
    messages = [d.message for d in result["diagnostics"]]
    assert not any("not a literal bool" in m and "without one" in m for m in messages), messages


# A host that records which run(...) the exported functions call. Number is the
# type of its magnifier switch: int in an engine with the mark, otherwise bool.
_MAGNIFIER_MARK = "PINEFORGE_HAS_BAR_MAGNIFIER_NOT_GIVEN_V1"
_RECORDING_HOST = '''#include <exception>
#include <iostream>
#include <string>
struct Bar {};
struct ReportC {};
enum class MagnifierDistribution { UNIFORM, COSINE, TRIANGLE, ENDPOINTS };
template <class Number>
struct RecordingHost {
    std::string call;
    void run(const Bar*, int) { call = "run(bars, n)"; }
    void run(const Bar*, int, const std::string& input_tf, const std::string& script_tf,
             Number bar_magnifier, int samples, MagnifierDistribution distribution) {
        call = input_tf + "|" + script_tf + "|" + std::to_string(bar_magnifier) + "|"
             + std::to_string(samples) + "|" + std::to_string(static_cast<int>(distribution));
    }
    bool _pf_refuse_failed_setting(ReportC*) { return false; }
    void fill_report(ReportC*) {}
    void _pf_record_failure(const char*, const std::exception&) {}
    void _pf_record_failure(const char*, const char*) {}
};
'''
_SHORT_CALL = "run(bars, n)"
_TIMEFRAMES = (("", ""), ("15", ""), ("", "240"))
_each_timeframe = pytest.mark.parametrize(
    "timeframes", _TIMEFRAMES, ids=("no-timeframe", "input-timeframe", "script-timeframe"))
_each_request = pytest.mark.parametrize(
    "has_request", (False, True), ids=("no-request", "request"))
_each_declaration = pytest.mark.parametrize(
    "declared", (False, True), ids=("undeclared", "declared"))


def _full_call(timeframes, number, samples=7, distribution=1):
    return "|".join(map(str, (*timeframes, number, samples, distribution)))


def _run_exports(declared: bool, has_request: bool) -> str:
    """run_backtest and run_backtest_full of one script, as emitted."""
    pine = _MAGNIFIER_SOURCE.format(declaration=", use_bar_magnifier=true" if declared else "")
    if has_request:
        pine = pine.replace(
            "if close > open",
            'daily = request.security(syminfo.tickerid, "D", close)\nif close > daily')
    cpp = transpile(pine)
    return cpp[cpp.index("    void run_backtest(void* s,"):
               cpp.index("    void strategy_free(void* s)")]


@pytest.fixture(scope="module")
def recorded_calls(tmp_path_factory):
    """The run(...) that each export makes, for every script, engine and number."""
    if compile_env._COMPILER is None:
        pytest.skip("C++ compiler unavailable")
    program = [_RECORDING_HOST]
    main = []
    keys = []
    for declared, has_request in itertools.product((False, True), repeat=2):
        emitted = _run_exports(declared, has_request)
        for engine, directive, number_type, exports in (
            ("with mark", "define", "int", emitted),
            ("without mark", "undef", "bool", emitted),
            ("with mark, earlier text", "define", "int", without_magnifier_number(emitted)),
        ):
            scope = f"exports_{len(program)}"
            program.append(
                f"#{directive} {_MAGNIFIER_MARK}\n"
                f"namespace {scope} {{\n"
                f"struct GeneratedStrategy : RecordingHost<{number_type}> {{}};\n"
                f"{exports}}}\n")
            calls = {"run_backtest": "run_backtest(&host, nullptr, 0, nullptr)"}
            for timeframes, number in itertools.product(_TIMEFRAMES, (0, 1, -1)):
                input_tf, script_tf = timeframes
                calls[timeframes, number] = (
                    f'run_backtest_full(&host, nullptr, 0, "{input_tf}", "{script_tf}", '
                    f"{number}, 7, 1, nullptr)")
            for key, call in calls.items():
                keys.append((engine, declared, has_request, key))
                main.append(f"    {{ {scope}::GeneratedStrategy host; {scope}::{call}; "
                            "std::cout << host.call << '\\n'; }\n")
    directory = tmp_path_factory.mktemp("magnifier_number")
    source = directory / "exports.cpp"
    binary = directory / "exports"
    source.write_text("".join([*program, "int main() {\n", *main, "}\n"]), encoding="utf-8")
    build = subprocess.run(
        [compile_env._COMPILER, "-std=c++17", "-O0", str(source), "-o", str(binary)],
        capture_output=True, text=True)
    assert build.returncode == 0, build.stderr[:4000]
    run = subprocess.run([str(binary)], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    return dict(zip(keys, run.stdout.splitlines(), strict=True))


@_each_timeframe
@_each_request
@_each_declaration
def test_an_engine_with_the_mark_gets_the_magnifier_number_itself(
    recorded_calls, declared, has_request, timeframes,
):
    # pineforge.h: "0: off. Positive: on. Negative: as the script declares, else off."
    expected = {number: _full_call(timeframes, number) for number in (0, 1, -1)}
    if timeframes == ("", "") and not has_request:
        if declared:
            # run(bars, n) gives no number, so there the declaration would count.
            expected[0] = _full_call(timeframes, 0, samples=4, distribution=3)
        else:
            expected[0] = expected[-1] = _SHORT_CALL
    assert {number: recorded_calls["with mark", declared, has_request, (timeframes, number)]
            for number in expected} == expected


@_each_timeframe
@_each_request
@_each_declaration
def test_an_engine_without_the_mark_never_gets_a_negative_magnifier_number(
    recorded_calls, declared, has_request, timeframes,
):
    # Its switch is a bool, which would take a negative number as on.
    expected = {0: _full_call(timeframes, 0), 1: _full_call(timeframes, 1),
                -1: _full_call(timeframes, 0)}
    if timeframes == ("", "") and not has_request:
        expected[0] = expected[-1] = _SHORT_CALL
    assert {number: recorded_calls["without mark", declared, has_request, (timeframes, number)]
            for number in expected} == expected


@_each_timeframe
@_each_request
@_each_declaration
def test_earlier_exports_hand_their_switch_to_an_engine_with_the_mark(
    recorded_calls, declared, has_request, timeframes,
):
    # Such text still compiles there, and its false and true arrive as 0 and 1.
    expected = {number: _full_call(timeframes, number) for number in (0, 1)}
    if timeframes == ("", "") and not has_request:
        # No number is given here. That is off, unless the script declares the
        # magnifier; such a script has to be generated again for this engine.
        expected[0] = _SHORT_CALL
    assert {number: recorded_calls[
                "with mark, earlier text", declared, has_request, (timeframes, number)]
            for number in expected} == expected


@_each_declaration
@pytest.mark.parametrize(("engine", "number"), (("with mark", -1), ("without mark", 0)))
def test_run_backtest_gives_no_magnifier_number(recorded_calls, engine, number, declared):
    # It has no such argument. A full run says so with -1, or with an older engine's default.
    assert recorded_calls[engine, declared, False, "run_backtest"] == _SHORT_CALL
    assert recorded_calls[engine, declared, True, "run_backtest"] == _full_call(
        ("", ""), number, samples=4, distribution=3)


@_each_request
def test_the_declaration_changes_only_the_added_magnifier_lines(has_request):
    # Comparisons with earlier text take these lines out (tests/_legacy_cpp.py).
    undeclared, declared = (without_magnifier_number(_run_exports(flag, has_request))
                            for flag in (False, True))
    assert declared == undeclared
    assert _MAGNIFIER_MARK not in undeclared


def test_the_checked_run_hands_the_same_magnifier_number_on():
    cpp = transpile(_MAGNIFIER_SOURCE.format(declaration=""))
    checked = cpp[cpp.index("    int run_backtest_full_checked("):]
    call = checked[checked.index("_pf_run_backtest_full_impl("):].partition(";")[0]
    assert call == ("_pf_run_backtest_full_impl(s, bars, n, input_tf, script_tf, "
                    "bar_magnifier, magnifier_samples, magnifier_dist, out)")


# TradingView's Pine v6 defaults for an omitted initial_capital,
# default_qty_type and default_qty_value (tests/fixtures/strategy_defaults):
# the constructor declares them, because the source host's own
# PineStrategyConfig defaults are the pre-2026-09-24 values.
_V6_CAPITAL = "cfg.initial_capital = 100000.0;"
_V6_PERCENT = "cfg.default_qty_type = static_cast<int>(QtyType::PERCENT_OF_EQUITY);"
_V6_VALUE = "cfg.default_qty_value = 100.0;"


def _sizing_lines(declaration: str) -> list[str]:
    constructor = _constructor(transpile(f'//@version=6\n{declaration}\n'))
    return [line.strip() for line in constructor.splitlines()
            if line.strip().startswith(("cfg.initial_capital", "cfg.default_qty_"))]


def test_an_omitted_capital_and_quantity_are_tradingviews_v6_defaults():
    assert _sizing_lines('strategy("omits all three")') == [
        _V6_CAPITAL, _V6_PERCENT, _V6_VALUE]


def test_each_omitted_parameter_takes_its_own_v6_default():
    # Only the omitted parameter is defaulted; a declared one is emitted as is.
    assert _sizing_lines('strategy("x", initial_capital=5000)') == [
        "cfg.initial_capital = 5000.0;", _V6_PERCENT, _V6_VALUE]
    # default_qty_value is 100 whatever the type: 100 contracts, or 100 cash.
    assert _sizing_lines('strategy("x", default_qty_type=strategy.fixed)') == [
        _V6_CAPITAL, "cfg.default_qty_type = static_cast<int>(QtyType::FIXED);", _V6_VALUE]
    assert _sizing_lines('strategy("x", default_qty_type=strategy.cash)') == [
        _V6_CAPITAL, "cfg.default_qty_type = static_cast<int>(QtyType::CASH);", _V6_VALUE]
    # An omitted type sizes the declared value as a percent of equity.
    assert _sizing_lines('strategy("x", default_qty_value=1)') == [
        _V6_CAPITAL, _V6_PERCENT, "cfg.default_qty_value = 1.0;"]


def test_a_declaration_of_all_three_is_emitted_exactly_as_declared():
    assert _sizing_lines('strategy("x", initial_capital=1000000, '
                         'default_qty_type=strategy.fixed, default_qty_value=1)') == [
        "cfg.initial_capital = 1000000.0;",
        "cfg.default_qty_type = static_cast<int>(QtyType::FIXED);",
        "cfg.default_qty_value = 1.0;",
    ]
