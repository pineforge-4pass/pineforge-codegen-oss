"""Tests for the signatures registry and kwargs resolution across ALL intrinsic functions.

Every TradingView intrinsic function must have correct parameter names so that
kwargs can be properly resolved to positional args. These tests verify that
the full pipeline (parser -> analyzer -> codegen) handles kwargs correctly
for every registered intrinsic function.
"""

import json

import pytest
from tests._compile import run_emitted_tu
from tests._emitted_member_assertions import assert_int_member, assert_member_type
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.codegen import CodeGen
from pineforge_codegen import signatures as sigs
from pineforge_codegen import transpile
from pineforge_codegen import tv_input_choices as tv_in
from pineforge_codegen.errors import CompileError
from pineforge_codegen.symbols import PineType


def _generate(src: str) -> str:
    tokens = Lexer(src).tokenize()
    ast = Parser(tokens, source=src).parse()
    ctx = Analyzer(ast).analyze()
    return CodeGen(ctx).generate()


def _pine(body: str) -> str:
    """Wrap body in a minimal strategy script."""
    return f'//@version=6\nstrategy("T")\n{body}\n'


# ============================================================================
# Part 1: Signatures registry unit tests
# ============================================================================


class TestSignaturesRegistry:
    """Test the signatures module data structures and helpers."""

    def test_ta_functions_populated(self):
        assert len(sigs.TA_FUNCTIONS) > 20
        for name in ["sma", "ema", "rma", "rsi", "atr", "macd", "stoch",
                      "crossover", "crossunder", "highest", "lowest",
                      "supertrend", "dmi", "bb", "kc", "sar",
                      "linreg", "percentrank", "vwma", "mom", "roc",
                      "cci", "mfi", "rising", "falling", "change",
                      "stdev", "variance", "median", "cum",
                      "highestbars", "lowestbars", "wma", "hma",
                      "alma", "swma", "cog", "tsi", "wpr", "cmo",
                      "barssince", "valuewhen", "correlation",
                      "pivothigh", "pivotlow", "bbw", "kcw",
                      "percentile_nearest_rank", "percentile_linear_interpolation",
                      "max", "min", "rci"]:
            assert name in sigs.TA_FUNCTIONS, f"ta.{name} missing from TA_FUNCTIONS"

    def test_math_functions_populated(self):
        assert len(sigs.MATH_FUNCTIONS) > 15
        for name in ["abs", "ceil", "floor", "round", "sign",
                      "max", "min", "avg", "sum", "pow", "sqrt",
                      "exp", "log", "log10", "random",
                      "sin", "cos", "tan", "asin", "acos", "atan",
                      "todegrees", "toradians", "round_to_mintick"]:
            assert name in sigs.MATH_FUNCTIONS, f"math.{name} missing from MATH_FUNCTIONS"

    def test_strategy_functions_populated(self):
        for name in ["entry", "exit", "close", "close_all", "order",
                      "cancel", "cancel_all",
                      "convert_to_account", "convert_to_symbol", "default_entry_qty"]:
            assert name in sigs.STRATEGY_FUNCTIONS, f"strategy.{name} missing"

    def test_strategy_close_positional_order_matches_pine_v6(self):
        assert sigs.get_param_names("strategy", "close") == [
            "id", "comment", "qty", "qty_percent", "alert_message",
            "immediately", "disable_alert",
        ]
        assert sigs.get_param_names("strategy", "close_all") == [
            "comment", "alert_message", "immediately", "disable_alert",
        ]

    def test_str_functions_populated(self):
        for name in ["tostring", "tonumber", "format", "length",
                      "contains", "startswith", "endswith", "pos",
                      "substring", "replace", "replace_all",
                      "lower", "upper", "trim", "repeat", "match", "split"]:
            assert name in sigs.STR_FUNCTIONS, f"str.{name} missing"

    def test_builtin_functions_populated(self):
        for name in ["na", "nz", "fixnan", "timestamp",
                      "int", "float", "bool", "string",
                      "max_bars_back", "input"]:
            assert name in sigs.BUILTIN_FUNCTIONS, f"{name} missing from BUILTIN_FUNCTIONS"

    def test_plain_input_is_builtin_not_input_namespace(self):
        assert "input" in sigs.BUILTIN_FUNCTIONS
        assert "__default__" not in sigs.INPUT_FUNCTIONS

    def test_input_functions_populated(self):
        for name in ["int", "float", "bool", "string", "source",
                      "color", "timeframe", "session", "symbol",
                      "price", "time", "text_area", "enum"]:
            assert name in sigs.INPUT_FUNCTIONS, f"input.{name} missing"

    def test_map_functions_populated(self):
        for name in ["new", "put", "get", "remove", "contains", "size",
                      "clear", "keys", "values", "copy", "put_all"]:
            assert name in sigs.MAP_FUNCTIONS, f"map.{name} missing"

    def test_display_constants_registered(self):
        for name in ("all", "none", "pine_screener"):
            assert sigs.get_variable_type("display", name) != PineType.UNKNOWN

    def test_math_constants(self):
        assert "pi" in sigs.MATH_CONSTANTS
        assert "e" in sigs.MATH_CONSTANTS
        assert "phi" in sigs.MATH_CONSTANTS
        assert "rphi" in sigs.MATH_CONSTANTS
        assert abs(sigs.MATH_CONSTANTS["pi"] - 3.14159265) < 0.001

    def test_builtin_variables(self):
        for name in ["open", "high", "low", "close", "volume",
                      "hl2", "hlc3", "ohlc4", "bar_index", "time",
                      "na"]:
            assert name in sigs.BUILTIN_VARIABLES, f"{name} missing from BUILTIN_VARIABLES"

    def test_strategy_variables(self):
        for name in ["strategy.position_size", "strategy.equity",
                      "strategy.long", "strategy.short",
                      "strategy.percent_of_equity",
                      "strategy.commission.percent"]:
            assert name in sigs.STRATEGY_VARIABLES, f"{name} missing"

    def test_barstate_variables(self):
        for name in ["barstate.isfirst", "barstate.islast",
                      "barstate.ishistory", "barstate.isrealtime"]:
            assert name in sigs.BARSTATE_VARIABLES

    def test_syminfo_variables(self):
        for name in ["syminfo.ticker", "syminfo.mintick", "syminfo.currency"]:
            assert name in sigs.SYMINFO_VARIABLES

    def test_timeframe_variables(self):
        for name in ["timeframe.period", "timeframe.multiplier",
                      "timeframe.isintraday"]:
            assert name in sigs.TIMEFRAME_VARIABLES


class TestIsIntrinsic:
    """Test is_intrinsic_function and the built-in variables' types."""

    def test_ta_intrinsics(self):
        for name in sigs.TA_FUNCTIONS:
            assert sigs.is_intrinsic_function("ta", name), f"ta.{name} not recognized"

    def test_math_intrinsics(self):
        for name in sigs.MATH_FUNCTIONS:
            assert sigs.is_intrinsic_function("math", name), f"math.{name} not recognized"

    def test_strategy_intrinsics(self):
        for name in sigs.STRATEGY_FUNCTIONS:
            assert sigs.is_intrinsic_function("strategy", name)

    def test_str_intrinsics(self):
        for name in sigs.STR_FUNCTIONS:
            assert sigs.is_intrinsic_function("str", name)

    def test_builtin_intrinsics(self):
        for name in sigs.BUILTIN_FUNCTIONS:
            assert sigs.is_intrinsic_function(None, name)

    def test_input_intrinsics(self):
        for name in sigs.INPUT_FUNCTIONS:
            assert sigs.is_intrinsic_function("input", name)

    def test_map_intrinsics(self):
        for name in sigs.MAP_FUNCTIONS:
            assert sigs.is_intrinsic_function("map", name), f"map.{name} not recognized"

    def test_user_defined_not_intrinsic(self):
        assert not sigs.is_intrinsic_function(None, "myFunc")
        assert not sigs.is_intrinsic_function("ta", "myCustomIndicator")
        assert not sigs.is_intrinsic_function("ta", "sum")
        assert not sigs.is_intrinsic_function(None, "calculateSignal")

    def test_builtin_variables_detected(self):
        for name in ("close", "open", "volume", "bar_index", "na"):
            assert sigs.get_variable_type(None, name) != PineType.UNKNOWN

    def test_strategy_variables_detected(self):
        for name in ("position_size", "long", "equity"):
            assert sigs.get_variable_type("strategy", name) != PineType.UNKNOWN

    def test_barstate_variables_detected(self):
        for name in ("isfirst", "ishistory"):
            assert sigs.get_variable_type("barstate", name) != PineType.UNKNOWN

    def test_user_defined_not_variable(self):
        for name in ("myVar", "signal"):
            assert sigs.get_variable_type(None, name) == PineType.UNKNOWN


# Session strings in the engine's docs/pages/native-engine.md, checked against
# native_calendar::parse_session below.
SESSION_TEXTS = {
    "": True,
    "24x7": True,
    "24x7:23456": True,
    "0930-1600": True,
    "0930-1600:23456": True,
    "0900-1130,1300-1500": True,
    "0900-1130, 1300-1500 :23456": True,
    "1700-1700:23456": True,
    "2200-0400": True,
    "0000-2400": True,
    ":23456": True,
    " 0930-1600 ": True,
    "bad": False,
    "0930": False,
    "0930-": False,
    "930-1600": False,
    "0930 - 1600": False,
    "0930-1660": False,
    "2400-1000": False,
    "9999-9999": False,
    "0930-1600,": False,
    "0930-1600:": False,
    "0930-1600:890": False,
    "0930-1600:0000000": False,
}


class TestTvInputChoices:
    """Compile-time TV choice sets for input.* validation."""

    def test_chart_series_subset_of_input_source_choices(self):
        for s in ("open", "high", "low", "close", "volume", "hl2", "hlc3", "ohlc4", "hlcc4"):
            assert s in tv_in.INPUT_SOURCE_SERIES_IDS, s

    def test_timeframe_helpers(self):
        assert tv_in.is_valid_timeframe_string("")
        assert tv_in.is_valid_timeframe_string("15")
        assert tv_in.is_valid_timeframe_string("25")
        assert tv_in.is_valid_timeframe_string("D")
        assert not tv_in.is_valid_timeframe_string("bogus!!!")
        # The rule of every other timeframe argument: a whole number from 1 on, or a unit.
        assert tv_in.is_valid_timeframe_string("S")
        for text in ("0", "0D", " "):
            assert not tv_in.is_valid_timeframe_string(text), text

    def test_session_helpers(self):
        assert {text: tv_in.is_plausible_session_string(text) for text in SESSION_TEXTS} == SESSION_TEXTS
        # resolve_session_tz reads these words as the symbol's own hours.
        assert tv_in.is_plausible_session_string("regular")
        assert tv_in.is_plausible_session_string("extended")

    def test_session_texts_are_those_the_engine_reads(self):
        texts = ", ".join(json.dumps(text) for text in SESSION_TEXTS)
        output = run_emitted_tu(transpile('//@version=6\nstrategy("Hours")\nplot(close)\n'), f'''
#include <pineforge/native_calendar.hpp>
#include <cstdio>
int main() {{
    for (const char* text : {{{texts}}})
        std::printf("%d", pineforge::native_calendar::parse_session(text, "UTC").has_value());
}}
''', opt="-O0")
        assert output == "".join(str(int(taken)) for taken in SESSION_TEXTS.values())


class TestGetParamNames:
    """Test get_param_names returns correct parameter names for every function."""

    def test_all_ta_have_param_names(self):
        for name, func in sigs.TA_FUNCTIONS.items():
            pnames = sigs.get_param_names("ta", name)
            assert pnames is not None, f"ta.{name} has no param names"
            assert len(pnames) == len(func.primary.params), \
                f"ta.{name}: param count mismatch {len(pnames)} vs {len(func.primary.params)}"

    def test_all_math_have_param_names(self):
        for name, func in sigs.MATH_FUNCTIONS.items():
            pnames = sigs.get_param_names("math", name)
            assert pnames is not None, f"math.{name} has no param names"

    def test_all_strategy_have_param_names(self):
        for name, func in sigs.STRATEGY_FUNCTIONS.items():
            pnames = sigs.get_param_names("strategy", name)
            assert pnames is not None, f"strategy.{name} has no param names"

    def test_all_str_have_param_names(self):
        for name, func in sigs.STR_FUNCTIONS.items():
            pnames = sigs.get_param_names("str", name)
            assert pnames is not None, f"str.{name} has no param names"

    def test_all_map_have_param_names(self):
        for name, func in sigs.MAP_FUNCTIONS.items():
            pnames = sigs.get_param_names("map", name)
            assert pnames is not None, f"map.{name} has no param names"

    @pytest.mark.parametrize("name", ["prefix", "ticker"])
    def test_syminfo_symbol_parameter(self, name):
        assert sigs.get_param_names("syminfo", name) == ["symbol"]

    def test_all_input_have_param_names(self):
        for name, func in sigs.INPUT_FUNCTIONS.items():
            pnames = sigs.get_param_names("input", name)
            assert pnames is not None, f"input.{name} has no param names"

    def test_all_builtin_have_param_names(self):
        for name, func in sigs.BUILTIN_FUNCTIONS.items():
            pnames = sigs.get_param_names(None, name)
            assert pnames is not None, f"{name} has no param names"

    def test_every_registry_function_is_intrinsic(self):
        """Every registered signature must be recognized by is_intrinsic_function."""
        pairs = [
            ("ta", sigs.TA_FUNCTIONS),
            ("math", sigs.MATH_FUNCTIONS),
            ("strategy", sigs.STRATEGY_FUNCTIONS),
            ("str", sigs.STR_FUNCTIONS),
            ("input", sigs.INPUT_FUNCTIONS),
            ("map", sigs.MAP_FUNCTIONS),
        ]
        for ns, funcs in pairs:
            for name in funcs:
                assert sigs.is_intrinsic_function(ns, name), f"{ns}.{name} not intrinsic"

        for name in sigs.BUILTIN_FUNCTIONS:
            assert sigs.is_intrinsic_function(None, name), f"builtin {name} not intrinsic"

    def test_unknown_returns_none(self):
        assert sigs.get_param_names("ta", "nonexistent") is None
        assert sigs.get_param_names("math", "nonexistent") is None
        assert sigs.get_param_names(None, "nonexistent") is None


class TestResolveOverload:
    """Test overload resolution picks correct signature."""

    def test_math_round_1arg(self):
        func = sigs.MATH_FUNCTIONS["round"]
        sig = sigs.resolve_overload(func, 1)
        assert sig.return_type == PineType.INT  # round(x) returns int

    def test_math_round_2arg(self):
        func = sigs.MATH_FUNCTIONS["round"]
        sig = sigs.resolve_overload(func, 2)
        assert sig.return_type == PineType.FLOAT  # round(x, precision) returns float

    def test_ta_highest_1arg(self):
        func = sigs.TA_FUNCTIONS["highest"]
        sig = sigs.resolve_overload(func, 1)
        assert len(sig.params) == 1  # highest(length) overload

    def test_ta_highest_2arg(self):
        func = sigs.TA_FUNCTIONS["highest"]
        sig = sigs.resolve_overload(func, 2)
        assert len(sig.params) == 2  # highest(source, length) overload

    def test_nz_1arg(self):
        func = sigs.BUILTIN_FUNCTIONS["nz"]
        sig = sigs.resolve_overload(func, 1)
        assert len(sig.params) == 1

    def test_nz_2arg(self):
        func = sigs.BUILTIN_FUNCTIONS["nz"]
        sig = sigs.resolve_overload(func, 2)
        assert len(sig.params) == 2

    def test_macd_returns_tuple(self):
        func = sigs.TA_FUNCTIONS["macd"]
        sig = sigs.resolve_overload(func, 4)
        assert sig.returns_tuple is True
        assert sig.tuple_count == 3

    def test_bb_returns_tuple(self):
        func = sigs.TA_FUNCTIONS["bb"]
        sig = sigs.resolve_overload(func, 3)
        assert sig.returns_tuple is True
        assert sig.tuple_count == 3


class TestMergeKwargsToPositional:
    """Test the merge_kwargs_to_positional helper."""

    def test_no_kwargs(self):
        func = sigs.TA_FUNCTIONS["sma"]
        sig = func.primary
        result = sigs.merge_kwargs_to_positional(sig, ["close_expr", "14"], {})
        assert result == ["close_expr", "14"]

    def test_kwargs_only(self):
        func = sigs.TA_FUNCTIONS["sma"]
        sig = func.primary
        result = sigs.merge_kwargs_to_positional(sig, [], {"source": "close_expr", "length": "14"})
        assert result == ["close_expr", "14"]

    def test_mixed_args_kwargs(self):
        func = sigs.TA_FUNCTIONS["sma"]
        sig = func.primary
        result = sigs.merge_kwargs_to_positional(sig, ["close_expr"], {"length": "14"})
        assert result == ["close_expr", "14"]

    def test_kwargs_override_position(self):
        func = sigs.STRATEGY_FUNCTIONS["entry"]
        sig = func.primary
        result = sigs.merge_kwargs_to_positional(
            sig, ["Long"], {"direction": "true", "stop": "100.0"}
        )
        assert result[0] == "Long"
        assert result[1] == "true"  # direction at position 1
        # stop is at position 4
        assert "100.0" in result


class TestGetReturnType:
    """Test return type inference from signatures."""

    def test_ta_sma_returns_float(self):
        assert sigs.get_return_type("ta", "sma") == PineType.FLOAT

    def test_ta_crossover_returns_bool(self):
        assert sigs.get_return_type("ta", "crossover") == PineType.BOOL

    def test_ta_macd_returns_float(self):
        # MACD returns tuple of floats, but the base return_type is FLOAT
        assert sigs.get_return_type("ta", "macd") == PineType.FLOAT

    def test_math_ceil_returns_int(self):
        assert sigs.get_return_type("math", "ceil") == PineType.INT

    def test_math_floor_returns_int(self):
        assert sigs.get_return_type("math", "floor") == PineType.INT

    def test_math_abs_returns_float(self):
        assert sigs.get_return_type("math", "abs") == PineType.FLOAT

    def test_strategy_entry_returns_void(self):
        assert sigs.get_return_type("strategy", "entry") == PineType.VOID

    def test_str_tostring_returns_string(self):
        assert sigs.get_return_type("str", "tostring") == PineType.STRING

    def test_str_length_returns_int(self):
        assert sigs.get_return_type("str", "length") == PineType.INT

    def test_str_contains_returns_bool(self):
        assert sigs.get_return_type("str", "contains") == PineType.BOOL

    def test_na_returns_bool(self):
        assert sigs.get_return_type(None, "na") == PineType.BOOL

    def test_nz_returns_float(self):
        assert sigs.get_return_type(None, "nz") == PineType.FLOAT

    def test_unknown_returns_unknown(self):
        assert sigs.get_return_type("ta", "nonexistent") == PineType.UNKNOWN
        assert sigs.get_return_type(None, "nonexistent") == PineType.UNKNOWN


# ============================================================================
# Part 2: End-to-end kwargs tests through full pipeline
# ============================================================================


class TestTAKwargs:
    """Test ta.* functions with kwargs through the full transpilation pipeline."""

    def test_ta_sma_kwargs(self):
        cpp = _generate(_pine('x = ta.sma(source=close, length=14)'))
        assert "pineforge::source::PineFixedSma" in cpp
        assert ".compute(" in cpp

    def test_ta_ema_kwargs(self):
        cpp = _generate(_pine('x = ta.ema(source=close, length=20)'))
        assert "pineforge::source::PineEma" in cpp

    def test_ta_rma_kwargs(self):
        cpp = _generate(_pine('x = ta.rma(source=close, length=14)'))
        assert "pineforge::source::PineFixedRma" in cpp

    def test_ta_wma_kwargs(self):
        cpp = _generate(_pine('x = ta.wma(source=close, length=14)'))
        assert "ta::WMA" in cpp

    def test_ta_hma_kwargs(self):
        cpp = _generate(_pine('x = ta.hma(source=close, length=14)'))
        assert "pineforge::source::PineFixedHma" in cpp

    def test_ta_rsi_kwargs(self):
        cpp = _generate(_pine('x = ta.rsi(source=close, length=14)'))
        assert "pineforge::source::PineFixedRsi" in cpp

    def test_ta_atr_kwargs(self):
        cpp = _generate(_pine('x = ta.atr(length=14)'))
        assert "pineforge::source::PineFixedAtr" in cpp

    def test_ta_stdev_kwargs(self):
        cpp = _generate(_pine('x = ta.stdev(source=close, length=20)'))
        assert "pineforge::source::PineFixedStdev" in cpp

    def test_ta_highest_kwargs(self):
        cpp = _generate(_pine('x = ta.highest(source=high, length=14)'))
        assert "pineforge::source::PineFixedHighest " in cpp

    def test_ta_lowest_kwargs(self):
        cpp = _generate(_pine('x = ta.lowest(source=low, length=14)'))
        assert "pineforge::source::PineFixedLowest " in cpp

    def test_ta_max_min_chart_kwargs(self):
        cpp = _generate(_pine('x = ta.max(source=high)\ny = ta.min(source=low)'))
        assert "ta::AllTimeMax" in cpp
        assert "ta::AllTimeMin" in cpp

    def test_ta_rci_kwargs(self):
        cpp = _generate(_pine('x = ta.rci(source=close, length=14)'))
        assert "pineforge::source::PineRci" in cpp

    def test_ta_change_kwargs(self):
        cpp = _generate(_pine('x = ta.change(source=close, length=1)'))
        assert "ta::Change" in cpp

    def test_ta_change_length_reaches_compute(self):
        # ta::Change's ctor only bounds the history; compute() takes the
        # lookback from its own argument (the E2E pins the values).
        cpp = _generate(_pine('x = ta.change(source=close, length=14)'))
        assert "_ta_change_1.compute(current_bar_.close, 14)" in cpp
        assert "_ta_change_1.recompute(current_bar_.close, 14)" in cpp

    def test_ta_crossover_kwargs(self):
        cpp = _generate(_pine('fast = ta.sma(close, 10)\nslow = ta.sma(close, 20)\nx = ta.crossover(source1=fast, source2=slow)'))
        assert "ta::Crossover" in cpp

    def test_ta_crossunder_kwargs(self):
        cpp = _generate(_pine('fast = ta.sma(close, 10)\nslow = ta.sma(close, 20)\nx = ta.crossunder(source1=fast, source2=slow)'))
        assert "ta::Crossunder" in cpp

    def test_ta_macd_kwargs(self):
        cpp = _generate(_pine('[m, s, h] = ta.macd(source=close, fastlen=12, slowlen=26, siglen=9)'))
        assert "pineforge::source::PineMacd" in cpp

    def test_ta_bb_kwargs(self):
        # TradingView names ta.bb's source ``series``; ``source=`` used to be
        # the registry's name and left compute() without its source.
        cpp = _generate(_pine('[mid, up, lo] = ta.bb(series=close, length=20, mult=2.0)'))
        assert "ta::BB" in cpp
        assert "_ta_bb_1.compute(current_bar_.close)" in cpp

    def test_ta_kc_kwargs(self):
        cpp = _generate(_pine('[mid, up, lo] = ta.kc(series=close, length=20, mult=1.5)'))
        assert "ta::KC" in cpp
        assert ("_ta_kc_1.compute(current_bar_.close, current_bar_.high, "
                "current_bar_.low, current_bar_.close)") in cpp

    def test_ta_kc_true_range_stays_out_of_compute(self):
        # ta::KC always averages the true range (the support checker admits
        # only useTrueRange = true); the flag must not reach compute().
        for spelling in ('ta.kc(close, 20, 1.5, true)',
                         'ta.kc(series=close, length=20, mult=1.5, useTrueRange=true)'):
            cpp = _generate(_pine(f'[mid, up, lo] = {spelling}'))
            assert ("_ta_kc_1.compute(current_bar_.close, current_bar_.high, "
                    "current_bar_.low, current_bar_.close)") in cpp, spelling

    def test_ta_alma_floor_stays_out_of_compute(self):
        # The constructor takes floor; the compute call gets the source alone.
        for spelling in ('ta.alma(close, 9, 0.85, 6.0, false)',
                         'ta.alma(series=close, length=9, offset=0.85, sigma=6.0, floor=false)'):
            cpp = _generate(_pine(f'x = {spelling}'))
            assert "_ta_alma_1(9, 0.85, 6, false)" in cpp, spelling
            assert "_ta_alma_1.compute(current_bar_.close)" in cpp, spelling

    def test_ta_highestbars_length_only_reads_high(self):
        for spelling, field in (('ta.highestbars(10)', 'high'), ('ta.lowestbars(length=10)', 'low')):
            cpp = _generate(_pine(f'x = {spelling}'))
            fn = spelling.split('(')[0].split('.')[1]
            assert f"_ta_{fn}_1(10)" in cpp, spelling
            assert f"_ta_{fn}_1.compute(current_bar_.{field})" in cpp, spelling

    def test_ta_supertrend_kwargs(self):
        cpp = _generate(_pine('[st, dir] = ta.supertrend(factor=3.0, atrPeriod=10)'))
        assert "pineforge::source::PineFixedSupertrend" in cpp

    def test_ta_dmi_kwargs(self):
        cpp = _generate(_pine('[dp, dm, adx] = ta.dmi(diLength=14, adxSmoothing=14)'))
        assert "pineforge::source::PineFixedDmi" in cpp

    def test_ta_sar_kwargs(self):
        cpp = _generate(_pine('x = ta.sar(start=0.02, inc=0.02, max=0.2)'))
        assert "pineforge::source::PineSar" in cpp
        assert "current_bar_.high, current_bar_.low, current_bar_.close" in cpp

    def test_ta_linreg_kwargs(self):
        cpp = _generate(_pine('x = ta.linreg(source=close, length=14, offset=0)'))
        assert "pineforge::source::PineFixedLinreg" in cpp

    def test_ta_percentrank_kwargs(self):
        cpp = _generate(_pine('x = ta.percentrank(source=close, length=14)'))
        assert "pineforge::source::PineFixedPercentrank" in cpp

    def test_ta_vwma_kwargs(self):
        cpp = _generate(_pine('x = ta.vwma(source=close, length=20)'))
        assert "pineforge::source::PineFixedVwma" in cpp

    def test_ta_mom_kwargs(self):
        cpp = _generate(_pine('x = ta.mom(source=close, length=10)'))
        assert "pineforge::source::PineMom" in cpp

    def test_ta_roc_kwargs(self):
        cpp = _generate(_pine('x = ta.roc(source=close, length=10)'))
        assert "pineforge::source::PineRoc" in cpp

    def test_ta_rising_kwargs(self):
        cpp = _generate(_pine('x = ta.rising(source=close, length=3)'))
        assert "ta::Rising" in cpp

    def test_ta_falling_kwargs(self):
        cpp = _generate(_pine('x = ta.falling(source=close, length=3)'))
        assert "ta::Falling" in cpp

    def test_ta_cci_kwargs(self):
        cpp = _generate(_pine('x = ta.cci(source=close, length=20)'))
        assert "pineforge::source::PineCci" in cpp

    def test_ta_cum_kwargs(self):
        cpp = _generate(_pine('x = ta.cum(source=volume)'))
        assert "ta::Cum" in cpp

    def test_ta_sum_is_invalid_use_math_sum(self):
        with pytest.raises(CompileError):
            _generate(_pine('x = ta.sum(source=close, length=14)'))

    def test_ta_variance_kwargs(self):
        cpp = _generate(_pine('x = ta.variance(source=close, length=14)'))
        assert "pineforge::source::PineFixedVariance" in cpp

    def test_ta_median_kwargs(self):
        cpp = _generate(_pine('x = ta.median(source=close, length=14)'))
        assert "ta::Median" in cpp

    def test_ta_highestbars_kwargs(self):
        cpp = _generate(_pine('x = ta.highestbars(source=high, length=14)'))
        assert "pineforge::source::PineFixedHighestBars" in cpp

    def test_ta_lowestbars_kwargs(self):
        cpp = _generate(_pine('x = ta.lowestbars(source=low, length=14)'))
        assert "pineforge::source::PineFixedLowestBars" in cpp

    def test_ta_mixed_positional_and_kwargs(self):
        """First arg positional, second as kwarg."""
        cpp = _generate(_pine('x = ta.sma(close, length=14)'))
        assert "pineforge::source::PineFixedSma" in cpp
        assert ".compute(" in cpp

    def test_ta_stoch_kwargs(self):
        cpp = _generate(_pine('x = ta.stoch(source=close, high=high, low=low, length=14)'))
        assert "pineforge::source::PineFixedStoch" in cpp


class TestMathKwargs:
    """Test math kwargs through direct Analyzer/CodeGen clients."""

    def test_math_abs_kwargs(self):
        assert _generate(_pine('x = math.abs(number=close-open)')) == \
            _generate(_pine('x = math.abs(close-open)'))

    def test_math_max_kwargs(self):
        with pytest.raises(CompileError) as caught:
            _generate(_pine('x = math.max(x=close, y=open)'))
        diagnostic, = caught.value.diagnostics
        assert diagnostic.code == "PF-E5089"
        assert "variable number of arguments" in diagnostic.message

    def test_math_min_kwargs(self):
        with pytest.raises(CompileError) as caught:
            _generate(_pine('x = math.min(x=close, y=open)'))
        diagnostic, = caught.value.diagnostics
        assert diagnostic.code == "PF-E5089"
        assert "variable number of arguments" in diagnostic.message

    def test_math_ceil_kwargs(self):
        assert _generate(_pine('x = math.ceil(number=close-open)')) == \
            _generate(_pine('x = math.ceil(close-open)'))

    def test_math_floor_kwargs(self):
        assert _generate(_pine('x = math.floor(number=close-open)')) == \
            _generate(_pine('x = math.floor(close-open)'))

    def test_math_round_1arg_kwargs(self):
        assert _generate(_pine('x = math.round(number=close-open)')) == \
            _generate(_pine('x = math.round(close-open)'))

    def test_math_round_2arg_kwargs(self):
        assert _generate(_pine('x = math.round(precision=2, number=close-open)')) == \
            _generate(_pine('x = math.round(close-open, 2)'))

    def test_math_sqrt_kwargs(self):
        assert _generate(_pine('x = math.sqrt(number=close)')) == \
            _generate(_pine('x = math.sqrt(close)'))

    def test_math_pow_kwargs(self):
        cpp = _generate(_pine('x = math.pow(base=2.0, exponent=3.0)'))
        assert "std::pow" in cpp

    def test_math_log_kwargs(self):
        assert _generate(_pine('x = math.log(number=close)')) == \
            _generate(_pine('x = math.log(close)'))

    def test_math_log10_kwargs(self):
        assert _generate(_pine('x = math.log10(number=close)')) == \
            _generate(_pine('x = math.log10(close)'))

    def test_math_exp_kwargs(self):
        assert _generate(_pine('x = math.exp(number=close-open)')) == \
            _generate(_pine('x = math.exp(close-open)'))

    def test_math_sin_kwargs(self):
        assert _generate(_pine('x = math.sin(angle=close-open)')) == \
            _generate(_pine('x = math.sin(close-open)'))

    def test_math_cos_kwargs(self):
        assert _generate(_pine('x = math.cos(angle=close-open)')) == \
            _generate(_pine('x = math.cos(close-open)'))

    def test_math_tan_kwargs(self):
        assert _generate(_pine('x = math.tan(angle=close-open)')) == \
            _generate(_pine('x = math.tan(close-open)'))

    def test_math_asin_kwargs(self):
        assert _generate(_pine('x = math.asin(angle=(close-open)/close)')) == \
            _generate(_pine('x = math.asin((close-open)/close)'))

    def test_math_acos_kwargs(self):
        assert _generate(_pine('x = math.acos(angle=(close-open)/close)')) == \
            _generate(_pine('x = math.acos((close-open)/close)'))

    def test_math_atan_kwargs(self):
        assert _generate(_pine('x = math.atan(angle=close-open)')) == \
            _generate(_pine('x = math.atan(close-open)'))

    def test_math_sign_kwargs(self):
        assert _generate(_pine('x = math.sign(number=close-open)')) == \
            _generate(_pine('x = math.sign(close-open)'))

    def test_math_todegrees_kwargs(self):
        assert _generate(_pine('x = math.todegrees(radians=close-open)')) == \
            _generate(_pine('x = math.todegrees(close-open)'))

    def test_math_toradians_kwargs(self):
        assert _generate(_pine('x = math.toradians(degrees=close-open)')) == \
            _generate(_pine('x = math.toradians(close-open)'))

    @pytest.mark.parametrize("short_name,accepted", (
        pytest.param("abs", "number", id="abs"),
        pytest.param("ceil", "number", id="ceil"),
        pytest.param("floor", "number", id="floor"),
        pytest.param("round", "number, precision", id="round"),
        pytest.param("round_to_mintick", "number", id="round_to_mintick"),
        pytest.param("sign", "number", id="sign"),
        pytest.param("sqrt", "number", id="sqrt"),
        pytest.param("exp", "number", id="exp"),
        pytest.param("log", "number", id="log"),
        pytest.param("log10", "number", id="log10"),
        pytest.param("sin", "angle", id="sin"),
        pytest.param("cos", "angle", id="cos"),
        pytest.param("tan", "angle", id="tan"),
        pytest.param("asin", "angle", id="asin"),
        pytest.param("acos", "angle", id="acos"),
        pytest.param("atan", "angle", id="atan"),
        pytest.param("todegrees", "radians", id="todegrees"),
        pytest.param("toradians", "degrees", id="toradians"),
    ))
    def test_math_wrong_unary_keyword_is_refused(self, short_name, accepted):
        source = _pine(f'x = math.{short_name}(x=close-open)')
        with pytest.raises(CompileError) as caught:
            _generate(source)
        diagnostic, = caught.value.diagnostics
        assert diagnostic.code == "PF-E5090"
        assert diagnostic.args == {"function": f"math.{short_name}", "name": "x",
                                   "accepted": accepted}
        assert diagnostic.message == (
            f"math.{short_name}: unknown keyword argument 'x'; accepted keyword names: {accepted}."
        )
        assert diagnostic.hint == f"Use these parameter names for math.{short_name}: {accepted}."
        col = source.splitlines()[2].index("(x=") + 2
        assert (diagnostic.location.line, diagnostic.location.col,
                diagnostic.location.end_col) == (3, col, col + 1)

    def test_math_avg_kwargs(self):
        with pytest.raises(CompileError) as caught:
            _generate(_pine('x = math.avg(x=close, y=open)'))
        diagnostic, = caught.value.diagnostics
        assert diagnostic.code == "PF-E5089"
        assert "variable number of arguments" in diagnostic.message

    def test_math_avg_three_kwargs(self):
        with pytest.raises(CompileError) as caught:
            _generate(_pine('x = math.avg(x=close, y=open, z=high)'))
        diagnostic, = caught.value.diagnostics
        assert diagnostic.code == "PF-E5089"
        assert "variable number of arguments" in diagnostic.message

    @pytest.mark.parametrize("short_name", ("max", "min", "avg"))
    def test_math_variadic_candidate_names_are_refused(self, short_name):
        source = _pine(f'x = math.{short_name}(number0=close, number1=open)')
        with pytest.raises(CompileError) as caught:
            _generate(source)
        diagnostic, = caught.value.diagnostics
        assert diagnostic.code == "PF-E5089"
        assert diagnostic.args == {"function": f"math.{short_name}"}
        assert diagnostic.message == (
            f"math.{short_name}: TradingView refuses keyword arguments "
            "for functions with a variable number of arguments."
        )
        assert diagnostic.hint == f"Pass every argument to math.{short_name} positionally."
        col = source.splitlines()[2].index("number0") + 1
        assert (diagnostic.location.line, diagnostic.location.col,
                diagnostic.location.end_col) == (3, col, col + len("number0"))

    def test_math_round_to_mintick_kwargs(self):
        assert _generate(_pine('x = math.round_to_mintick(number=close-open)')) == \
            _generate(_pine('x = math.round_to_mintick(close-open)'))

    def test_math_sum_kwargs_redirects_to_ta(self):
        """math.sum(source, length) should use the engine's rolling window."""
        cpp = _generate(_pine('x = math.sum(source=close, length=14)'))
        assert "pineforge::source::PineFixedMathSum" in cpp


class TestInputKwargs:
    """input.* and plain input() through transpile."""

    def test_plain_input_int(self):
        cpp = _generate(_pine('x = input(14, "len")'))
        assert "14" in cpp

    def test_input_int_title_defval_kwargs(self):
        cpp = _generate(_pine('x = input.int(title="Len", defval=20)'))
        assert "20" in cpp

    def test_input_int_with_display_kwarg(self):
        cpp = _generate(_pine('x = input.int(5, "t", display=display.none)'))
        assert "5" in cpp

    def test_input_price_defval(self):
        # expectation corrected: the close of the first bar -> a constant, because an input has
        # one value for the whole run. TradingView's reference wants a const number here, and
        # a default that follows the bars is refused (PF-E5117).
        cpp = _generate(_pine('x = input.price(42.5, "p")'))
        assert 'get_input_double("p", 42.5)' in cpp

    def test_display_none_emits_int(self):
        cpp = _generate(_pine('x = display.none'))
        assert_int_member(cpp, "x")
        body = cpp.split("void on_source_bar(", 1)[1].split("\n    }", 1)[0]
        assert "x = 0;" in (line.strip() for line in body.splitlines())


class TestStrategyKwargs:
    """Test strategy.* functions with kwargs through the full transpilation pipeline."""

    def test_strategy_entry_all_kwargs(self):
        cpp = _generate(_pine('strategy.entry(id="Long", direction=strategy.long)'))
        assert "strategy_entry(" in cpp
        assert '"Long"' in cpp

    def test_strategy_entry_with_stop_kwarg(self):
        cpp = _generate(_pine('strategy.entry(id="L", direction=strategy.long, stop=100.0)'))
        assert "strategy_entry(" in cpp
        assert "100" in cpp

    def test_strategy_entry_with_limit_kwarg(self):
        cpp = _generate(_pine('strategy.entry(id="L", direction=strategy.long, limit=95.0)'))
        assert "strategy_entry(" in cpp
        assert "95" in cpp

    def test_strategy_close_kwargs(self):
        cpp = _generate(_pine('strategy.close(id="Long")'))
        assert "strategy_close(" in cpp

    def test_strategy_exit_kwargs_limit_stop(self):
        cpp = _generate(_pine('strategy.exit(id="X", from_entry="Long", limit=110.0, stop=90.0)'))
        assert "strategy_exit(" in cpp
        assert "110" in cpp
        assert "90" in cpp

    def test_strategy_exit_kwargs_profit_loss(self):
        cpp = _generate(_pine('strategy.exit(id="X", from_entry="Long", profit=100, loss=50)'))
        assert "strategy_exit(" in cpp

    def test_strategy_exit_kwargs_trail(self):
        cpp = _generate(_pine('strategy.exit(id="X", from_entry="L", trail_points=50.0, trail_offset=20.0)'))
        assert "strategy_exit(" in cpp
        assert "50" in cpp

    def test_strategy_exit_alert_and_disable_kwargs(self):
        """Pine v6 exit(..., alert_profit, alert_loss, alert_trailing, disable_alert)."""
        cpp = _generate(_pine(
            'strategy.exit(id="X", from_entry="L", limit=110.0, disable_alert=true, alert_profit="ap")'
        ))
        # The engine's docs/order-machine.md: an exit's order is made with its
        # price, units, comment and alert text. So the call hands the text over.
        assert "strategy_exit_with_leg_comments(" in cpp

    def test_strategy_order_kwargs(self):
        cpp = _generate(_pine('strategy.order(id="O", direction=strategy.long, qty=10)'))
        assert "strategy_order(" in cpp

    def test_strategy_cancel_kwargs(self):
        cpp = _generate(_pine('strategy.cancel(id="O")'))
        assert "strategy_cancel(" in cpp

    def test_strategy_close_all(self):
        cpp = _generate(_pine('strategy.close_all()'))
        # pine_strategy_host.hpp: strategy_close_all(comment, immediately)
        assert 'strategy_close_all("", false);' in cpp

    def test_strategy_cancel_all(self):
        cpp = _generate(_pine('strategy.cancel_all()'))
        assert "strategy_cancel_all()" in cpp

    def test_strategy_entry_mixed_positional_kwargs(self):
        """First two positional, rest kwargs."""
        cpp = _generate(_pine('strategy.entry("L", strategy.long, stop=100.0)'))
        assert "strategy_entry(" in cpp
        assert "100" in cpp


class TestMathSumAsTA:
    """Verify math.sum is treated as a rolling TA call, not std::accumulate."""

    def test_math_sum_positional(self):
        cpp = _generate(_pine('x = math.sum(close, 14)'))
        assert "pineforge::source::PineFixedMathSum" in cpp
        assert ".compute(" in cpp
        assert "std::accumulate" not in cpp

    def test_math_sum_kwargs(self):
        cpp = _generate(_pine('x = math.sum(source=close, length=14)'))
        assert "pineforge::source::PineFixedMathSum" in cpp


class TestUserFunctionKwargs:
    """Test user-defined function calls with kwargs."""

    def test_user_func_kwargs(self):
        src = _pine('f(a, b) =>\n    a + b\nx = f(a=1, b=2)')
        cpp = _generate(src)
        assert "f(" in cpp
        assert "1" in cpp
        assert "2" in cpp

    def test_user_func_mixed(self):
        src = _pine('f(a, b, c) =>\n    a + b + c\nx = f(1, c=3, b=2)')
        cpp = _generate(src)
        assert "f(" in cpp


# ============================================================================
# Part 3: Signature consistency checks
# ============================================================================


class TestSignatureConsistency:
    """Verify that every registered function has consistent param/return data."""

    def test_every_ta_func_has_at_least_one_param_or_is_special(self):
        # No-arg TA indicators used as properties (ta.obv, ta.accdist, etc.)
        _TA_NO_PARAM = {"obv", "accdist", "nvi", "pvi", "pvt", "wad", "wvad", "iii"}
        for name, func in sigs.TA_FUNCTIONS.items():
            sig = func.primary
            if name in _TA_NO_PARAM:
                continue
            # All TA functions should have at least one param
            # (some like wpr have only length, some like cum have only source)
            assert len(sig.params) >= 1, f"ta.{name} has 0 params"

    def test_every_math_func_has_at_least_one_param(self):
        for name, func in sigs.MATH_FUNCTIONS.items():
            sig = func.primary
            assert len(sig.params) >= 1, f"math.{name} has 0 params"

    def test_strategy_funcs_return_void(self):
        _FLOAT_RETURNS = {"convert_to_account", "convert_to_symbol", "default_entry_qty"}
        for name, func in sigs.STRATEGY_FUNCTIONS.items():
            if name in _FLOAT_RETURNS:
                assert func.primary.return_type == PineType.FLOAT, \
                    f"strategy.{name} should return FLOAT"
                continue
            assert func.primary.return_type == PineType.VOID, \
                f"strategy.{name} should return VOID"

    def test_str_funcs_return_types(self):
        """str.* functions that return strings should have STRING return type."""
        string_returns = {"tostring", "format", "format_time", "substring",
                          "replace", "replace_all", "lower", "upper", "trim",
                          "repeat", "match", "split"}
        for name in string_returns:
            if name in sigs.STR_FUNCTIONS:
                ret = sigs.get_return_type("str", name)
                assert ret == PineType.STRING, f"str.{name} should return STRING, got {ret}"

    def test_ta_tuple_funcs(self):
        """TA functions that return tuples should be marked correctly."""
        tuple_funcs = {"macd": 3, "bb": 3, "kc": 3, "supertrend": 2, "dmi": 3}
        for name, count in tuple_funcs.items():
            func = sigs.TA_FUNCTIONS[name]
            sig = func.primary
            assert sig.returns_tuple is True, f"ta.{name} should return tuple"
            assert sig.tuple_count == count, \
                f"ta.{name} should have {count} tuple elements, got {sig.tuple_count}"

    def test_overloaded_functions(self):
        """Functions with multiple overloads should have > 1 signature."""
        assert len(sigs.MATH_FUNCTIONS["round"].signatures) == 2
        assert len(sigs.MATH_FUNCTIONS["max"].signatures) >= 2
        assert len(sigs.MATH_FUNCTIONS["min"].signatures) >= 2
        assert len(sigs.TA_FUNCTIONS["highest"].signatures) == 2
        assert len(sigs.TA_FUNCTIONS["lowest"].signatures) == 2
        assert len(sigs.BUILTIN_FUNCTIONS["nz"].signatures) == 2
        assert len(sigs.TA_FUNCTIONS["pivothigh"].signatures) == 2
        assert len(sigs.TA_FUNCTIONS["pivotlow"].signatures) == 2

    def test_default_source_mapping(self):
        """TA functions with implicit default source must be in TA_DEFAULT_SOURCE."""
        assert sigs.TA_DEFAULT_SOURCE["highest"] == "high"
        assert sigs.TA_DEFAULT_SOURCE["lowest"] == "low"
        assert sigs.TA_DEFAULT_SOURCE["pivothigh"] == "high"
        assert sigs.TA_DEFAULT_SOURCE["pivotlow"] == "low"

    def test_param_names_unique_within_signature(self):
        """No duplicate parameter names within a single signature."""
        all_funcs = [
            ("ta", sigs.TA_FUNCTIONS),
            ("math", sigs.MATH_FUNCTIONS),
            ("strategy", sigs.STRATEGY_FUNCTIONS),
            ("str", sigs.STR_FUNCTIONS),
            ("input", sigs.INPUT_FUNCTIONS),
            ("map", sigs.MAP_FUNCTIONS),
            ("builtin", sigs.BUILTIN_FUNCTIONS),
        ]
        for ns, funcs in all_funcs:
            for name, func in funcs.items():
                for i, sig in enumerate(func.signatures):
                    pnames = [p.name for p in sig.params]
                    assert len(pnames) == len(set(pnames)), \
                        f"{ns}.{name} overload {i} has duplicate param names: {pnames}"


# ---------------------------------------------------------------------------
# G2 sprint: SYMINFO_VARIABLES additions
# ---------------------------------------------------------------------------

class TestG2SyminfoVariables:
    """Verify G2 sprint additions to SYMINFO_VARIABLES."""

    def test_critical_fix_fields_present(self):
        """syminfo.prefix/root/pricescale/minmove were silently emitting 0;
        all four are typed fields in SYMINFO_VARIABLES."""
        for field in ("syminfo.prefix", "syminfo.root", "syminfo.pricescale", "syminfo.minmove"):
            assert field in sigs.SYMINFO_VARIABLES, f"{field} missing from SYMINFO_VARIABLES"

    def test_external_data_fields_present(self):
        for field in (
            "syminfo.mincontract", "syminfo.current_contract", "syminfo.expiration_date",
            "syminfo.isin", "syminfo.sector", "syminfo.industry",
        ):
            assert field in sigs.SYMINFO_VARIABLES, f"{field} missing from SYMINFO_VARIABLES"

    def test_low_tier_na_fields_present(self):
        for field in (
            "syminfo.employees", "syminfo.shareholders",
            "syminfo.shares_outstanding_float", "syminfo.shares_outstanding_total",
            "syminfo.recommendations_buy", "syminfo.recommendations_hold",
            "syminfo.recommendations_sell",
            "syminfo.target_price_average", "syminfo.target_price_high",
        ):
            assert field in sigs.SYMINFO_VARIABLES, f"{field} missing from SYMINFO_VARIABLES"

    def test_derivation_fields_present(self):
        assert "syminfo.main_tickerid" in sigs.SYMINFO_VARIABLES
        assert "syminfo.country" in sigs.SYMINFO_VARIABLES

    def test_field_types_correct(self):
        from pineforge_codegen.symbols import PineType
        S, F, I = PineType.STRING, PineType.FLOAT, PineType.INT
        assert sigs.SYMINFO_VARIABLES["syminfo.prefix"] == S
        assert sigs.SYMINFO_VARIABLES["syminfo.root"] == S
        assert sigs.SYMINFO_VARIABLES["syminfo.pricescale"] == F
        assert sigs.SYMINFO_VARIABLES["syminfo.minmove"] == F
        assert sigs.SYMINFO_VARIABLES["syminfo.expiration_date"] == I
        assert sigs.SYMINFO_VARIABLES["syminfo.sector"] == S
        assert sigs.SYMINFO_VARIABLES["syminfo.main_tickerid"] == S
        assert sigs.SYMINFO_VARIABLES["syminfo.country"] == S


class TestG2CodegenHelpers:
    """Verify codegen output for G2 new features."""

    def _generate(self, body: str) -> str:
        from pineforge_codegen import transpile
        return transpile(f'//@version=6\nstrategy("T")\n{body}\n')

    def test_backadjustment_on_emits_int(self):
        # The analyzer's setting-namespace rows define INT member storage.
        cpp = self._generate('back_on = backadjustment.on\n')
        assert_int_member(cpp, "back_on")

    def test_backadjustment_off_emits_int(self):
        cpp = self._generate('back_off = backadjustment.off\n')
        assert_int_member(cpp, "back_off")

    def test_backadjustment_inherit_emits_int(self):
        cpp = self._generate('back_inherit = backadjustment.inherit\n')
        assert_int_member(cpp, "back_inherit")

    def test_settlement_as_close_on_emits_int(self):
        cpp = self._generate('settlement_on = settlement_as_close.on\n')
        assert_int_member(cpp, "settlement_on")

    def test_settlement_as_close_off_emits_int(self):
        cpp = self._generate('settlement_off = settlement_as_close.off\n')
        assert_int_member(cpp, "settlement_off")

    def test_adjustment_dividends_emits_string(self):
        cpp = self._generate('adjust_dividends = adjustment.dividends\n')
        assert_member_type(cpp, "adjust_dividends", "std::string")

    def test_adjustment_splits_emits_string(self):
        cpp = self._generate('adjust_splits = adjustment.splits\n')
        assert_member_type(cpp, "adjust_splits", "std::string")

    def test_syminfo_prefix_emits_derivation(self):
        cpp = self._generate('x = syminfo.prefix\n')
        assert '_pf_derive_prefix(syminfo_.tickerid)' in cpp

    def test_syminfo_pricescale_reads_the_run_metadata(self):
        cpp = self._generate('x = syminfo.pricescale\n')
        assert 'get_syminfo_metadata("pricescale")' in cpp

    def test_syminfo_shares_outstanding_routes_to_metadata(self):
        # Financial fields are injectable at runtime (#19); reads resolve
        # through the metadata map, which returns na until a feed injects.
        cpp = self._generate('x = syminfo.shares_outstanding_total\n')
        assert 'get_syminfo_metadata("shares_outstanding_total")' in cpp

    def test_syminfo_target_price_routes_to_metadata(self):
        cpp = self._generate('x = syminfo.target_price_average\n')
        assert 'get_syminfo_metadata("target_price_average")' in cpp

    def test_syminfo_main_tickerid_reads_chart_metadata(self):
        cpp = self._generate('x = syminfo.main_tickerid\n')
        assert 'x = syminfo_.tickerid;' in cpp

    def test_syminfo_country_reads_symbol_text(self):
        cpp = self._generate('x = syminfo.country\n')
        assert 'syminfo_.country' in cpp

    def test_derivation_helpers_emitted_in_output(self):
        """The prefix is the one part of a symbol that is derived from its ID."""
        cpp = self._generate('x = close\n')
        assert '_pf_derive_prefix' in cpp
        assert '_pf_derive_main_tickerid' not in cpp
        assert '_pf_derive_country' not in cpp
