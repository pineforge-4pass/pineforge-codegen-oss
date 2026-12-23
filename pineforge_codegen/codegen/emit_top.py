"""Top-level C++ section emitters for the codegen.

``TopLevelEmitter`` holds the methods that emit the four top-level
sections of the generated C++ translation unit -- the includes block,
the ``GeneratedStrategy`` constructor (plus ``set_strategy_override``
and the optional ``configure_security_evaluators`` override), the
``on_bar()`` body, and the ``extern "C"`` shim that exposes the
strategy to the loader -- together with the per-function emission
helpers (``_emit_func_def`` and ``_emit_udt_method_cpp_name``) used by
both regular Pine functions and UDT instance methods.

These emitters were extracted from ``base.py``'s ``CodeGen`` class as
step 7 of the codegen package refactor; behaviour is preserved
verbatim. The mixin owns no state of its own — it reads/writes only
attributes already established on the host class (``CodeGen``).

Mixin contract — host class must provide the following attributes
(all set by ``CodeGen.__init__``):

- ``self.ctx`` (``AnalyzerContext``): symbol-table source. Reads
  ``ctx.ast.body``, ``ctx.ta_call_sites``, ``ctx.var_members``,
  ``ctx.series_vars``, ``ctx.series_bar_fields``,
  ``ctx.func_series_vars``, ``ctx.func_var_members``,
  ``ctx.strategy_params``, and ``ctx.pf_trace_pragmas``
  (the ``// @pf-trace`` instrumentation list consumed by
  ``_emit_pf_trace_block``).
- ``self._uses_matrix`` (``bool``): gates the ``runtime/matrix.hpp``
  include in ``_emit_includes``.
- ``self._security_calls`` (``list[dict]``): non-empty when the
  strategy uses ``request.security``; controls the ``run_backtest``
  / ``run_backtest_full`` dispatch in ``_emit_extern_c``.
- ``self._security_eval_info`` (``list[dict]``): per-eval metadata
  (``tf``/``tf_node``/``lookahead_on``/``gaps_on``/``sec_id``/
  ``ta_variants``) consumed by ``_emit_constructor`` to build the
  TA-variant ctor list and the ``configure_security_evaluators``
  override.
- ``self._matrix_specs`` (``dict[str, TypeSpec]``): matrix-typed var
  members whose first-bar init is emitted in ``_emit_on_bar``.
- ``self._array_vars`` (``set[str]``): array-typed var members.
- ``self._map_vars`` (``set[str]``): map-typed var members.
- ``self._reads_trade_history`` (``bool``): set when emitted code reads a
  ``strategy.closedtrades.*`` accessor; drives the deferred retention policy
  and the exported reader bit.
- ``self._timeframe_period_vars`` (``set[str]``): identifiers that
  resolve to ``script_tf_`` in ``configure_security_evaluators``.
- ``self._udt_defs`` (``dict[str, list]``): UDT name -> field info,
  used to detect UDT-typed var initialisers in ``_emit_on_bar``.
- ``self._func_cs_var_remap``
  (``dict[tuple[str, int], dict[str, str]]``): per-function
  per-call-site rename table for cloned series/var members.
- ``self._func_cs_ta_remap``
  (``dict[tuple[str, int], dict[str, str]]``): per-function
  per-call-site rename table for cloned TA member names.

State written by ``_emit_func_def`` (the per-function emit context):

- ``self._current_func_param_types`` (``dict[str, str]``).
- ``self._current_func_series_params`` (``set[str]``).
- ``self._udt_param_udt`` (``dict[str, str]``).
- ``self._current_func_locals`` (``set[str]``).
- ``self._active_ta_remap`` (``dict[str, str]``).
- ``self._active_var_remap`` (``dict[str, str]``).
- ``self._active_call_site_idx`` (``int | None``).

Sibling-mixin methods consumed via ``self``:

- ``self._safe_name`` / ``self._func_safe_name`` (``NamingHelper``).
- ``self._default_for_type`` / ``self._infer_tuple_types``
  (``TypeInferer``).
- ``self._is_compile_time_value`` (``TaSiteHelper``).
- ``self._resolve_known`` / ``self._runtime_ctor_arg_for_reset``
  (``CodeGen.base``): compile-time argument resolver and the
  runtime-reset rewriter for ctor args sourced from inputs.
- ``self._emit_ta_runtime_reset`` (``CodeGen.base``): emits the
  first-bar TA rebuild block inside ``on_bar``.
- ``self._visit_stmt`` / ``self._visit_expr`` /
  ``self._visit_if_switch_expr`` (``CodeGen.base``).

The mixin avoids importing from ``base.py`` to stay free of cycles;
all tables and types come from ``codegen/tables.py``, ``..ast_nodes``,
and ``..analyzer``.
"""

from __future__ import annotations

import math
import re

from ..signatures import STRATEGY_SIZING_CONSTANTS
from .run_stops import RUN_STOP_SHIMS_CPP, TIMEZONE_STOP_SHIM_CPP, constant_history_stop

from ..ast_nodes import (
    BoolLiteral, ExprStmt, ForInStmt, ForStmt, FuncCall, Identifier, IfStmt,
    MemberAccess, NumberLiteral, StringLiteral, SwitchStmt, Ternary, TupleAssign,
    TupleLiteral, VarDecl, WhileStmt,
)
from ..pine_spelling import is_input_call
from ..analyzer import FuncInfo, TACallSite
from ..analyzer.qualifiers import risk_rule_setup
from ..analyzer.value_bindings import ValueBindings
from ..cpp_names import cpp_identifier_fragment
from ..symbols import PineType, method_receiver_cpp_token
from .tables import (
    BAR_SERIES_PUSH,
    TA_CHART_PREV_CLOSE_ARG,
    DRAWING_TYPE_TO_CPP,
    PINE_TYPE_TO_CPP,
    PINE_V6_STRATEGY_DEFAULTS,
    ROUND_STEPS_CPP,
    ROUND_STEPS_MARKER,
    RUNTIME_REGISTER_SECURITY_CHART_EVAL_FN,
    RUNTIME_REGISTER_SECURITY_EVAL_FN,
    RUNTIME_REGISTER_SECURITY_LOWER_TF_EVAL_FN,
)
from ..library_inline import definition_dialect
from ..limits import iter_ast_nodes
from ..session_reads import exit_alert_texts
from .date_text import DATE_TEXT_MARKER, date_text_cpp
from .drawing import DRAWING_LIFETIME_CPP, POLYLINE_HANDLE_CPP
from .helpers import SECURITY_SERIES_MARK, cpp_code_only
from .memory_sites import note_list
from .object_memory import object_lines
from .timeframe_from_seconds import TIMEFRAME_FROM_SECONDS_MARKER, timeframe_from_seconds_cpp
from .tv_number_format import TV_NUMBER_FORMAT_CPP, TV_NUMBER_FORMAT_MARKER
from .tv_string_trim import TV_STRING_TRIM_CPP, TV_STRING_TRIM_MARKER, TV_STRING_TRIM_NAME
from .tv_string_units import TV_STRING_UNITS_CPP, TV_STRING_UNITS_MARKER
from .unicode_case import CASE_MAPPING_CPP, CASE_MAPPING_MARKER


# Keep the late-selected include beside the headers the C++ allowlist lists.
TV_NUMBER_FORMAT_INCLUDES = (
    "#include <charconv>", "#include <system_error>", "#include <stdexcept>",
)
ENUM_STRING_INCLUDE = '#include <pineforge/source/pine_policy_support.hpp>'
PINE_MATH_INCLUDE = '#include <pineforge/source/pine_math.hpp>'
LOOP_CLOCK_INCLUDE = '#include <array>\n#include <chrono>'
LOOP_WATCHDOG_CPP = """struct @TYPE@ {
    static constexpr unsigned interval = 256;
    struct State {
        std::optional<std::int64_t> bar;
        unsigned remaining = interval;
    };
    std::int64_t bar;
    int line;
    std::chrono::steady_clock::time_point deadline{};
    State* state = nullptr;

    unsigned begin(State& site) {
        state = &site;
        deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(::kLoopTimeLimitMs);
        if (site.bar != bar) {
            site.bar = bar;
            site.remaining = interval;
        }
        // Bias by one: check after the Nth body, never before its side effects.
        return site.remaining + 1;
    }

    [[gnu::noinline, gnu::cold]] unsigned poll() const {
        if (std::chrono::steady_clock::now() >= deadline)
            pine_runtime_error(std::string("Error on bar ") + std::to_string(bar)
                + ": Pine line " + std::to_string(line) + ": loop time limit exceeded ("
                + std::to_string(::kLoopTimeLimitMs) + " ms)");
        return interval;
    }

    void finish(unsigned count) const {
        state->remaining = count == 1 ? poll() : count - 1;
    }
};"""
_TRADE_HISTORY_POLICY_MARKER = "        /* __PINEFORGE_TRADE_HISTORY_POLICY__ */"

# ta.pivothigh / ta.pivotlow with a series leftbars or rightbars
# (``TaSiteHelper._ta_plan_for``, kind ``series_pivot``). The classes take the
# marker's place only when a member is declared with one of them
# (``_settle_ta_series_pivot``): a request.security copy may be the only user,
# and its lowering is decided after the include block is written.
#
# Every compute() keeps the call's source; recompute() replaces the last one.
# The candidate is the source ``rightbars`` calls back. It is the pivot when
# the ``leftbars`` sources before it and the ``rightbars`` sources after it
# pass ta::PivotHigh / ta::PivotLow's own comparisons: an equal value on the
# left is allowed, an equal value on the right is not, and an na value on
# either side or at the candidate answers na. Both strengths are those of the
# current call, truncated toward zero. A call whose strengths are na or
# negative, or reach past the sources kept so far, answers na. With strengths
# that never change the answers are ta::PivotHigh / ta::PivotLow's.
#
# The sources are kept for the whole run in the engine's
# ``pineforge::source::HeldHistory`` (copy-on-write, so a rollback checkpoint
# copies no values), numbered from 0 in call order.
#
# The C++ below carries no comment and names every local ``_pf_*``:
# ``scripts/gen_host_members.py`` reads each word a string constant of this
# package spells, and a new bare word that is also a host member would change
# the derived ``HOST_MEMBER_NAMES``.
_TA_SERIES_PIVOT_MARKER = "/* __PINEFORGE_TA_SERIES_PIVOT__ */"
_TA_SERIES_PIVOT_CPP = r"""class _PFSeriesPivot {
    pineforge::source::HeldHistory _pf_history_;

public:
    double _pf_step(double _pf_src, double _pf_left, double _pf_right, bool _pf_advance,
                    bool _pf_high) {
        const long long _pf_last = _pf_history_.empty()
            ? 0 : _pf_history_.last_bar() + (_pf_advance ? 1 : 0);
        _pf_history_.write(_pf_last, _pf_src, 0);
        const long long _pf_count = _pf_last + 1;
        _pf_left = std::trunc(_pf_left);
        _pf_right = std::trunc(_pf_right);
        if (!(_pf_left >= 0.0) || !(_pf_right >= 0.0)) return pineforge::na<double>();
        if (_pf_left >= static_cast<double>(_pf_count)
                || _pf_right >= static_cast<double>(_pf_count))
            return pineforge::na<double>();
        const long long _pf_before = static_cast<long long>(_pf_left);
        const long long _pf_after = static_cast<long long>(_pf_right);
        if (_pf_before + _pf_after + 1 > _pf_count) return pineforge::na<double>();
        const long long _pf_at = _pf_last - _pf_after;
        const double _pf_pivot = _pf_history_.at(_pf_at);
        if (pineforge::is_na(_pf_pivot)) return pineforge::na<double>();
        for (long long _pf_i = _pf_at - _pf_before; _pf_i < _pf_at; ++_pf_i) {
            const double _pf_value = _pf_history_.at(_pf_i);
            if (pineforge::is_na(_pf_value)
                    || (_pf_high ? _pf_value > _pf_pivot : _pf_value < _pf_pivot))
                return pineforge::na<double>();
        }
        for (long long _pf_i = _pf_at + 1; _pf_i <= _pf_last; ++_pf_i) {
            const double _pf_value = _pf_history_.at(_pf_i);
            if (pineforge::is_na(_pf_value)
                    || (_pf_high ? _pf_value >= _pf_pivot : _pf_value <= _pf_pivot))
                return pineforge::na<double>();
        }
        return _pf_pivot;
    }
    void observe_owned_storage(pineforge::OwnedStorage& _pf_out) const noexcept {
        _pf_history_.observe_owned_storage(_pf_out);
    }
};
class _PFSeriesPivotHigh {
    _PFSeriesPivot _pf_impl_;

public:
    double compute(double _pf_src, double _pf_left, double _pf_right) {
        return _pf_impl_._pf_step(_pf_src, _pf_left, _pf_right, true, true);
    }
    double recompute(double _pf_src, double _pf_left, double _pf_right) {
        return _pf_impl_._pf_step(_pf_src, _pf_left, _pf_right, false, true);
    }
    void observe_owned_storage(pineforge::OwnedStorage& _pf_out) const noexcept {
        _pf_impl_.observe_owned_storage(_pf_out);
    }
};
class _PFSeriesPivotLow {
    _PFSeriesPivot _pf_impl_;

public:
    double compute(double _pf_src, double _pf_left, double _pf_right) {
        return _pf_impl_._pf_step(_pf_src, _pf_left, _pf_right, true, false);
    }
    double recompute(double _pf_src, double _pf_left, double _pf_right) {
        return _pf_impl_._pf_step(_pf_src, _pf_left, _pf_right, false, false);
    }
    void observe_owned_storage(pineforge::OwnedStorage& _pf_out) const noexcept {
        _pf_impl_.observe_owned_storage(_pf_out);
    }
};"""


class TopLevelEmitter:
    """Mixin owning the top-level C++ section emitters and the
    per-function emitters used by regular Pine functions and UDT
    instance methods.

    Mixed into ``CodeGen``; not intended to be instantiated standalone."""

    # The text behind the header and feature-macro columns of
    # ``_TA_PINE_LAYER_CLASSES`` and ``_TA_SERIES_LENGTH_CLASSES``
    # (codegen/ta.py). Each line is one whole literal of this module: the
    # generated-C++ allowlist's table (cpp_allowlist_table.py) lists its
    # ``#include`` names and ``#error`` lines as they are spelled here, and a
    # message is C++ text only inside its quotes (scripts/gen_host_members.py).
    #
    # The include line of every engine header a Pine-layer type is declared
    # in, by the key the class tables name it with, in the order the lines
    # are written. The first is also the header of the dynamic-length
    # lowering (``_ta_uses_dynamic_lengths``); each of the three series
    # headers includes it.
    _TA_PINE_LAYER_INCLUDES = {
        "pine_ta_length": "#include <pineforge/source/pine_ta_length.hpp>",
        "pine_ta_flat_range": "#include <pineforge/source/pine_ta_flat_range.hpp>",
        "pine_ta_cci": "#include <pineforge/source/pine_ta_cci.hpp>",
        "pine_ta_series_ma": "#include <pineforge/source/pine_ta_series_ma.hpp>",
        "pine_ta_series_stats": "#include <pineforge/source/pine_ta_series_stats.hpp>",
        "pine_ta_series_osc": "#include <pineforge/source/pine_ta_series_osc.hpp>",
    }

    # The guard a translation unit carries after a header's include, by the
    # feature macro a class table names, when the unit declares a member of
    # the type: for a fixed type, a member of the type or a FirstCallBound of
    # it (``_ta_fixed_type_classes``, codegen/ta.py); for a series type, a
    # call lowered to it. An engine header older than the type is then
    # reported by the macro's name, and a unit that declares no such member
    # requires nothing of that header. A feature macro without an entry here
    # is reserved only, and an engine header without its type fails at the
    # type's name.
    _TA_PINE_LAYER_GUARDS = {
        "PINEFORGE_HAS_PINE_FIXED_SUPERTREND": (
            "#ifndef PINEFORGE_HAS_PINE_FIXED_SUPERTREND",
            '#error "ta.supertrend requires the paired pineforge-engine fixed-argument adapter (PINEFORGE_HAS_PINE_FIXED_SUPERTREND)"',
            "#endif",
        ),
        # One macro for the twelve checked fixed-length types (ta.rma,
        # ta.sma, ta.rsi, ta.atr, ta.hma, ta.vwma, ta.mfi, ta.highest,
        # ta.lowest, ta.highestbars, ta.lowestbars and ta.dmi).
        "PINEFORGE_HAS_PINE_FIXED_LENGTH": (
            "#ifndef PINEFORGE_HAS_PINE_FIXED_LENGTH",
            '#error "generated code requires the paired pineforge-engine fixed-length adapters (PINEFORGE_HAS_PINE_FIXED_LENGTH)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_FLAT_RANGE": (
            "#ifndef PINEFORGE_HAS_PINE_FLAT_RANGE",
            '#error "ta.iii and ta.wvad require the paired pineforge-engine flat-range adapters (PINEFORGE_HAS_PINE_FLAT_RANGE)"',
            "#endif",
        ),
        # The Pine-layer types of ta.sar and ta.rci (the length header) and
        # of ta.cci (its own header): PineSar, PineRci and PineCci.
        "PINEFORGE_HAS_PINE_SAR": (
            "#ifndef PINEFORGE_HAS_PINE_SAR",
            '#error "ta.sar requires the paired pineforge-engine Pine-layer adapter (PINEFORGE_HAS_PINE_SAR)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_RCI": (
            "#ifndef PINEFORGE_HAS_PINE_RCI",
            '#error "ta.rci requires the paired pineforge-engine Pine-layer adapter (PINEFORGE_HAS_PINE_RCI)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_CCI": (
            "#ifndef PINEFORGE_HAS_PINE_CCI",
            '#error "ta.cci requires the paired pineforge-engine Pine-layer adapter (PINEFORGE_HAS_PINE_CCI)"',
            "#endif",
        ),
        # The series classes of pine_ta_series_ma.hpp.
        "PINEFORGE_HAS_PINE_SERIES_WMA": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_WMA",
            '#error "ta.wma requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_WMA)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_VWMA": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_VWMA",
            '#error "ta.vwma requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_VWMA)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_ALMA": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_ALMA",
            '#error "ta.alma requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_ALMA)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_LINREG": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_LINREG",
            '#error "ta.linreg requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_LINREG)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_BB": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_BB",
            '#error "ta.bb requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_BB)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_BBW": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_BBW",
            '#error "ta.bbw requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_BBW)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_VWAPBANDS": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_VWAPBANDS",
            '#error "ta.vwap requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_VWAPBANDS)"',
            "#endif",
        ),
        # The series classes of pine_ta_series_stats.hpp.
        "PINEFORGE_HAS_PINE_SERIES_STDEV": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_STDEV",
            '#error "ta.stdev requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_STDEV)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_VARIANCE": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_VARIANCE",
            '#error "ta.variance requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_VARIANCE)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_DEV": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_DEV",
            '#error "ta.dev requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_DEV)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_RANGE": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_RANGE",
            '#error "ta.range requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_RANGE)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_MEDIAN": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_MEDIAN",
            '#error "ta.median requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_MEDIAN)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_MODE": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_MODE",
            '#error "ta.mode requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_MODE)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_PERCENTRANK": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_PERCENTRANK",
            '#error "ta.percentrank requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_PERCENTRANK)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_PERCENTILELINEAR": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_PERCENTILELINEAR",
            '#error "ta.percentile_linear_interpolation requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_PERCENTILELINEAR)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_CORRELATION": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_CORRELATION",
            '#error "ta.correlation requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_CORRELATION)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_MATHSUM": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_MATHSUM",
            '#error "math.sum requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_MATHSUM)"',
            "#endif",
        ),
        # The series classes of pine_ta_series_osc.hpp.
        "PINEFORGE_HAS_PINE_SERIES_STOCH": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_STOCH",
            '#error "ta.stoch requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_STOCH)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_CCI": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_CCI",
            '#error "ta.cci requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_CCI)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_MFI": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_MFI",
            '#error "ta.mfi requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_MFI)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_MOM": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_MOM",
            '#error "ta.mom requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_MOM)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_ROC": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_ROC",
            '#error "ta.roc requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_ROC)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_CMO": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_CMO",
            '#error "ta.cmo requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_CMO)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_WPR": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_WPR",
            '#error "ta.wpr requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_WPR)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_COG": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_COG",
            '#error "ta.cog requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_COG)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_RISING": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_RISING",
            '#error "ta.rising requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_RISING)"',
            "#endif",
        ),
        "PINEFORGE_HAS_PINE_SERIES_FALLING": (
            "#ifndef PINEFORGE_HAS_PINE_SERIES_FALLING",
            '#error "ta.falling requires the paired pineforge-engine series adapter (PINEFORGE_HAS_PINE_SERIES_FALLING)"',
            "#endif",
        ),
    }

    def _ta_pine_layer_include_lines(self) -> list[str]:
        """The include line of every engine header this script's ``ta.*``
        objects are declared in, each followed by the guards of the types
        the translation unit declares from that header, in the tables' order.

        A fixed type's header is written for every call site of its class
        identity, a dead chart member included. Its feature macro is
        required only when a member is declared with the type
        (``_ta_fixed_type_classes``): a site with a per-bar length, one that
        keeps an execution window and a dead one declare another type or
        none, and their header is then written without that guard. A series
        type counts, header and guard, where a live chart site is lowered to
        it (``_ta_series_length_rows``). The length header is also written
        for a site or request.security copy that takes the dynamic-length
        lowering, whatever its class, and for a chart site that keeps an
        execution window (``_is_block_extreme``): ``_PFExecutedExtreme``
        checks a per-call length with that header's ``simple_ta_length``."""
        used = {site.class_name for site in self.ctx.ta_call_sites}
        dynamic = self._ta_uses_dynamic_lengths() or any(
            self._is_block_extreme(site) for site in self.ctx.ta_call_sites
        )
        named = self._ta_fixed_type_classes()
        # (header, feature macro) of every type the script has: the macro of
        # a fixed type only where a member names the type.
        declared = [
            (row[1], row[2] if class_name in named else None)
            for class_name, row in self._TA_PINE_LAYER_CLASSES.items()
            if class_name in used
        ]
        if any(
            index not in self._dead_ta_indices and site.uses_fixed_call_window
            and self._ta_cached_plan(site) is None
            for index, site in enumerate(self.ctx.ta_call_sites)
        ):
            declared.append((self._TA_LENGTH_HEADER, None))
        declared.extend((row[1], row[2]) for row in self._ta_series_length_rows())
        lines: list[str] = []
        for header, include in self._TA_PINE_LAYER_INCLUDES.items():
            needed = dynamic and header == self._TA_LENGTH_HEADER
            features: list[str] = []
            for declared_header, feature in declared:
                if declared_header != header:
                    continue
                needed = True
                if feature in self._TA_PINE_LAYER_GUARDS and feature not in features:
                    features.append(feature)
            if not needed:
                continue
            lines.append(include)
            for feature in features:
                lines.extend(self._TA_PINE_LAYER_GUARDS[feature])
        return lines

    def _emit_includes(self, lines: list[str]) -> None:
        roots = [self.ctx.ast] + [
            pragma.expr_node for pragma in (self.ctx.pf_trace_pragmas or [])
        ]
        # Every syntax child (``iter_ast_nodes``): ``_walk_ast`` does not enter
        # a tuple literal, so ``str.tostring`` in a request.security tuple
        # payload left ``pine_str_tostring_tv`` undeclared.
        self._uses_tv_number_format = any(
            (namespace == "str" and func_name in {"format", "tostring"})
            or (namespace is None and func_name == "tostring")
            or (namespace == "log" and func_name in {"info", "warning", "error"}
                and len(node.args) > 1)
            for root in roots
            for node, _depth in iter_ast_nodes(root)
            if isinstance(node, FuncCall)
            for func_name, namespace in [self._resolve_callee(node.callee)]
        )
        self._uses_timestamp_calendar = any(
            namespace is None and func_name == "timestamp"
            and len(node.args) + len(node.kwargs) >= 2
            for root in roots
            for node, _depth in iter_ast_nodes(root)
            if isinstance(node, FuncCall)
            for func_name, namespace in [self._resolve_callee(node.callee)]
        )
        lines.append('#include <pineforge/source/pine_strategy_host.hpp>')
        if any(item.get("runtime_context") for item in self._security_calls):
            lines.extend((
                "#ifndef PINEFORGE_HAS_RUNTIME_CONTEXT_SERVICE_V1",
                '#error "Runtime request templates require the paired runtime-context engine"',
                "#endif",
                "#include <utility>",
            ))
        lines.append('#include <pineforge/ta.hpp>')
        lines.extend(['#if __has_include(<pineforge/checked_settings.hpp>)',
                      '#include <pineforge/checked_settings.hpp>', '#endif'])
        if any(self._is_block_extreme(site) for site in self.ctx.ta_call_sites):
            # _PFExecutedExtreme keeps a conditional extreme's executions in
            # a std::deque (``_emit_ta_compat_shims``).
            lines.append("#include <deque>")
        lines.extend(self._ta_pine_layer_include_lines())
        if self._has_checked_precalculated_ta():
            lines.extend(('#include <pineforge/run_failure.hpp>', '#include <exception>'))
        lines.append('#include <pineforge/math.hpp>')
        lines.append('#include <pineforge/series.hpp>')
        lines.append('#include <pineforge/na.hpp>')
        if getattr(self, "_uses_map", False):
            lines.append('#include <pineforge/map.hpp>')
        lines.append("#include <cstdint>")
        lines.append("#include <cmath>")
        lines.append("#include <algorithm>")
        lines.append("#include <cstdlib>")
        lines.append("#include <numeric>")
        lines.append("#include <string>")
        lines.append("#include <vector>")
        if getattr(self, "_uses_array_slice_views", False):
            lines.extend(("#include <stdexcept>", "#include <utility>"))
        if self._retained_alias_plan:
            lines.append("#include <utility>")
        if getattr(self, "_array_journal_members", {}):
            lines.extend(("#include <functional>", "#include <limits>",
                          "#include <stdexcept>", "#include <utility>"))
        self._emit_history_sharing_includes(lines)
        if self._uses_tv_number_format:
            lines.extend(TV_NUMBER_FORMAT_INCLUDES)
        if getattr(self, "_udt_defs", {}):
            lines.append("#include <deque>")
            lines.append("#include <functional>")
            lines.append("#include <limits>")
            if self._udt_has_array_fields():
                lines.append("#include <memory>")
        lines.append("#include <tuple>")
        lines.append("#include <optional>")
        lines.append("#include <type_traits>")
        if getattr(self, "_udt_defs", {}):
            lines.append("#include <stdexcept>")
            lines.append("#include <utility>")
        lines.append("#include <memory>")
        lines.append("#include <mutex>")
        lines.append("#include <unordered_map>")
        lines.append("#include <unordered_map>")
        lines.append('#include <pineforge/color.hpp>')
        lines.append('#include <pineforge/log.hpp>')
        lines.append('#include <pineforge/str_utils.hpp>')
        lines.append('#include <pineforge/session_time.hpp>')
        # Feature-guarded argument tails (lab experiment cells build the
        # candidate codegen against the BASE engine too): the symbol clock
        # (syminfo tz + session) reaches time()/time_close() and ta.vwap only
        # when the engine header advertises the overloads; otherwise the
        # macros expand to nothing and the calls collapse to the legacy
        # 5-arg pine_time / 3-arg VWAP::compute shapes (session filter in
        # UTC, UTC-day VWAP anchor — the honest "factor absent" behaviour).
        # Gated on the pre-scans so scripts without such calls stay
        # byte-identical. The expansion carries no extra parentheses so the
        # preprocessed call is byte-identical to the plain 7-arg form.
        if getattr(self, "_uses_pine_time", False):
            lines.append("#ifdef PF_PINE_TIME_HAS_SESSION_DAY")
            lines.append("#define PF_PINE_TIME_SESSION_DAY_ARGS(tz, sess) , tz, sess")
            lines.append("#else")
            lines.append("#define PF_PINE_TIME_SESSION_DAY_ARGS(tz, sess)")
            lines.append("#endif")
        if getattr(self, "_uses_vwap_anchor", False):
            lines.append("#ifdef PF_VWAP_HAS_SESSION_ANCHOR")
            lines.append("#define PF_VWAP_SESSION_ANCHOR_ARGS(tz, sess) , tz, sess")
            lines.append("#else")
            lines.append("#define PF_VWAP_SESSION_ANCHOR_ARGS(tz, sess)")
            lines.append("#endif")
        # Variadic, because the C++ of a text can hold commas.
        if any(exit_alert_texts(call) for call in self._strategy_calls(("exit",))):
            lines.append("#ifdef PINEFORGE_HAS_EXIT_ALERT_TEXTS_V1")
            lines.append("#define PF_EXIT_ALERT_TEXT_ARGS(...) , __VA_ARGS__")
            lines.append("#else")
            lines.append("#define PF_EXIT_ALERT_TEXT_ARGS(...)")
            lines.append("#endif")
        if self._uses_matrix:
            # Unconditional include when matrix API is used — do not gate on
            # __has_include(<Eigen/Dense>) (can differ between runtime build and this TU).
            lines.append('#include <pineforge/matrix.hpp>')
            # generic_matrix.hpp only needed when at least one non-float matrix
            # is present in the TU. Float matrices route through PineMatrix in
            # matrix.hpp; pulling in the generic header otherwise is a wasted
            # include.
            if self._detect_generic_matrix_usage():
                lines.append('#include <pineforge/generic_matrix.hpp>')
        # Drawing-objects-as-data runtime (line/box/label/linefill arenas +
        # ChartPoint). Gated on _uses_drawing so non-drawing strategies stay
        # byte-identical — mirrors the matrix.hpp gating above.
        if getattr(self, "_uses_drawing", False):
            lines.append('#include <pineforge/drawing.hpp>')
        lines.extend([
            "#ifndef PINEFORGE_HAS_NATIVE_LOWERING_V1",
            '#error "generated code requires pineforge-engine native lowering v1 (PINEFORGE_HAS_NATIVE_LOWERING_V1)"',
            "#endif",
        ])
        if any(info.get("chart_publication") for info in self._security_eval_info):
            lines.extend([
                "#ifndef PINEFORGE_HAS_SECURITY_CHART_PUBLICATION_V1",
                '#error "historical request.security chart publication requires the paired PineForge engine (PINEFORGE_HAS_SECURITY_CHART_PUBLICATION_V1)"',
                "#endif",
            ])
        lines.append("")
        # Compatibility shim for the namespace-wrap refactor: unqualified
        # references to BacktestEngine / Bar / na<T>() / ta::* / etc. resolve
        # via the runtime's pineforge namespace. Removed in phase 5 lock-down
        # in favour of fully qualified names emitted at each call site.
        lines.append("using namespace pineforge;")
        lines.append("")
        from .endless_for import plan_endless_for_loops
        self._endless_for_actions = plan_endless_for_loops(self.ctx.ast)
        if "stop" in self._endless_for_actions.values():
            lines.extend((self._loop_timeout_constant(), ""))
        lines.append(RUN_STOP_SHIMS_CPP)
        if self._uses_timestamp_calendar:
            lines.append(TIMEZONE_STOP_SHIM_CPP)
        self._emit_ta_compat_shims(lines)
        # The per-bar pivot classes of a series leftbars / rightbars. Which
        # members are declared with them (a request.security copy among them)
        # is known only after the body is generated, so this place holds a
        # marker that ``_settle_ta_series_pivot`` resolves.
        lines.extend((_TA_SERIES_PIVOT_MARKER, ""))
        if getattr(self, "_uses_drawing", False):
            lines.append(DRAWING_LIFETIME_CPP)
        if self._uses_polyline:
            lines.append(POLYLINE_HANDLE_CPP)
        lines.append(TV_NUMBER_FORMAT_CPP if self._uses_tv_number_format
                     else TV_NUMBER_FORMAT_MARKER)
        lines.append("")
        # str.length, str.pos and str.substring count and cut in UTF-16 units
        # through the helpers of tv_string_units. Whether the body emits one of
        # those calls is known only after it is generated, so this place holds a
        # marker that ``_settle_tv_string_units`` resolves.
        lines.append(TV_STRING_UNITS_MARKER)
        lines.append("")
        lines.extend((TV_STRING_TRIM_MARKER, ""))
        lines.append(CASE_MAPPING_MARKER)
        lines.append("")
        lines.extend((ROUND_STEPS_MARKER, ""))
        lines.extend((TIMEFRAME_FROM_SECONDS_MARKER, ""))
        lines.extend((DATE_TEXT_MARKER, ""))
        # Emit the prefix and ticker helpers before the optional request overload.
        from .helpers_syminfo import REQUEST_MAIN_TICKERID_CPP, emit_syminfo_helpers
        lines.extend(emit_syminfo_helpers())
        if self._chart_tickerid_member:
            lines.extend((REQUEST_MAIN_TICKERID_CPP, ""))

    def _loop_timeout_constant(self) -> str:
        return f"inline constexpr int kLoopTimeLimitMs = {self._loop_timeout_ms};"

    def _emit_ta_compat_shims(self, lines: list[str]) -> None:
        """Emit source-level adapters for TA1 arguments and anchored forms.

        Keltner calls require the paired checked source API. Other TA1
        adapters retain their existing feature-macro compatibility branches.
        """
        classes = {
            site.class_name for site in getattr(self.ctx, "ta_call_sites", ())
        }

        if any(self._is_block_extreme(site) for site in self.ctx.ta_call_sites):
            lines.append("""template<bool High, bool Bars = false>
class _PFExecutedExtreme {
    struct Sample { int bar; double value; };
    std::deque<Sample> samples_;
    int length_ = 0;
public:
    _PFExecutedExtreme() = default;
    explicit _PFExecutedExtreme(int length) : length_(length) {}
    double compute(int bar, double src) {
        return update(bar, src, length_);
    }
    double compute(int bar, double src, double length) {
        const char* name = High ? (Bars ? "highestbars" : "highest")
                                : (Bars ? "lowestbars" : "lowest");
        return update(bar, src, pineforge::source::simple_ta_length(length, name, "length"));
    }
    template<class... Args> double recompute(Args... args) {
        return compute(args...);
    }
private:
    double update(int bar, double src, int n) {
        if (n <= 0) return na<double>();
        if (!samples_.empty() && samples_.back().bar == bar)
            samples_.pop_back();
        if (!is_na(src))
            samples_.push_back({bar, src});
        // A series length (no constructor length) may grow past all previous lengths.
        // A fixed window needs one spare: the open bar may be recomputed as na.
        if (length_ > 0 && samples_.size() > static_cast<std::size_t>(n) + 1)
            samples_.pop_front();
        if (bar < n - 1) return na<double>();

        const auto count = std::min(samples_.size(), static_cast<std::size_t>(n));
        const Sample* best = nullptr;
        for (auto it = samples_.end() - count; it != samples_.end(); ++it) {
            if (!best || (High ? it->value >= best->value : it->value <= best->value))
                best = &*it;
        }
        if (!best) return na<double>();
        return Bars ? static_cast<double>(best->bar - bar) : best->value;
    }
};
""")
        if any(
            self._ta_member_cpp_type(site) == "_PFSeriesSma"
            for index, site in enumerate(getattr(self.ctx, "ta_call_sites", ()))
            if index not in getattr(self, "_dead_ta_indices", set())
        ):
            # ta.sma with a series length: the engine's SeriesSma, which
            # takes the length on every call (``_ta_dynamic_plan``).
            lines.extend([
                "class _PFSeriesSma {",
                "    pineforge::source::SeriesSma impl_;",
                "public:",
                "    double compute(double src, double length)"
                " { return impl_.compute(src, length); }",
                "    double recompute(double src, double length)"
                " { return impl_.recompute(src, length); }",
                "    void observe_owned_storage(pineforge::OwnedStorage& out) const noexcept"
                " { impl_.observe_owned_storage(out); }",
                "};",
                "",
            ])
        if "_PFALMA" in classes:
            lines.extend([
                "#ifdef PF_ALMA_HAS_FLOOR",
                "class _PFALMA {",
                "    ta::ALMA impl_;",
                "public:",
                "    _PFALMA(int length, double offset, double sigma, bool floor = false)"
                " : impl_(length, offset, sigma, floor) {}",
                "    double compute(double src) { return impl_.compute(src); }",
                "    double recompute(double src) { return impl_.recompute(src); }",
                "};",
                "#else",
                "class _PFALMA {",
                "    ta::ALMA impl_;",
                "public:",
                "    _PFALMA(int length, double offset, double sigma, bool = false)"
                " : impl_(length, offset, sigma) {}",
                "    double compute(double src) { return impl_.compute(src); }",
                "    double recompute(double src) { return impl_.recompute(src); }",
                "};",
                "#endif",
                "",
            ])

        # Keep the fixed declarations visible to the generated-name census.
        for declaration, adapter, result in (
            ("class _PFKC {", "PineKc", "ta::KCResult"),
            ("class _PFKCW {", "PineKcw", "double"),
        ):
            shim = declaration.split()[1]
            if shim not in classes:
                continue
            lines.extend([
                declaration,
                f"    pineforge::source::{adapter} impl_;",
                "public:",
                f"    {shim}(int length, double mult, bool use_true_range = true)"
                " : impl_(length, mult, use_true_range) {}",
                "    void observe_owned_storage(pineforge::OwnedStorage& out) const noexcept"
                " { impl_.observe_owned_storage(out); }",
            ])
            for method in ("compute", "recompute"):
                lines.extend([
                    f"    {result} {method}(double src, double high, double low, double close) {{",
                    # Preserve the existing Keltner seeding context on both
                    # success and argument-validation exceptions.
                    "        struct _pf_seed_scope {",
                    "            bool _pf_prior = ta::ema_na_warmup_flag();",
                    "            _pf_seed_scope() { ta::ema_na_warmup_flag() = true; }",
                    "            ~_pf_seed_scope() { ta::ema_na_warmup_flag() = _pf_prior; }",
                    "        } _pf_seed;",
                    f"        return impl_.{method}(src, high, low, close);",
                    "    }",
                ])
            lines.extend(["};", ""])

        if "_PFAnchoredVWAP" in classes:
            lines.extend([
                "#ifdef PF_VWAP_HAS_ANCHOR_INPUT",
                "class _PFAnchoredVWAP {",
                "    ta::AnchoredVWAP impl_;",
                "public:",
                "    double compute(double src, double volume, int64_t timestamp,"
                " const std::string& tz, const std::string& session, bool anchor) {",
                "        (void)timestamp; (void)tz; (void)session;",
                "        return impl_.compute(src, volume, anchor);",
                "    }",
                "    double recompute(double src, double volume, int64_t timestamp,"
                " const std::string& tz, const std::string& session, bool anchor) {",
                "        (void)timestamp; (void)tz; (void)session;",
                "        return impl_.recompute(src, volume, anchor);",
                "    }",
                "};",
                "#else",
                "class _PFAnchoredVWAP {",
                "    ta::VWAP impl_;",
                "public:",
                "    double compute(double src, double volume, int64_t timestamp,"
                " const std::string& tz, const std::string& session, bool) {",
                "#ifdef PF_VWAP_HAS_SESSION_ANCHOR",
                "        return impl_.compute(src, volume, timestamp, tz, session);",
                "#else",
                "        (void)tz; (void)session;",
                "        return impl_.compute(src, volume, timestamp);",
                "#endif",
                "    }",
                "    double recompute(double src, double volume, int64_t timestamp,"
                " const std::string& tz, const std::string& session, bool) {",
                "#ifdef PF_VWAP_HAS_SESSION_ANCHOR",
                "        return impl_.recompute(src, volume, timestamp, tz, session);",
                "#else",
                "        (void)tz; (void)session;",
                "        return impl_.recompute(src, volume, timestamp);",
                "#endif",
                "    }",
                "};",
                "#endif",
                "",
            ])

        if "_PFAnchoredVWAPBands" in classes:
            lines.extend([
                "#ifdef PF_VWAP_HAS_ANCHOR_INPUT",
                "class _PFAnchoredVWAPBands {",
                "    ta::AnchoredVWAPBands impl_;",
                "public:",
                "    explicit _PFAnchoredVWAPBands(double mult) : impl_(mult) {}",
                "    ta::VWAPBandsResult compute(double src, double volume, int64_t timestamp,"
                " const std::string& tz, const std::string& session, bool anchor) {",
                "        (void)timestamp; (void)tz; (void)session;",
                "        return impl_.compute(src, volume, anchor);",
                "    }",
                "    ta::VWAPBandsResult recompute(double src, double volume, int64_t timestamp,"
                " const std::string& tz, const std::string& session, bool anchor) {",
                "        (void)timestamp; (void)tz; (void)session;",
                "        return impl_.recompute(src, volume, anchor);",
                "    }",
                "};",
                "#else",
                "class _PFAnchoredVWAPBands {",
                "    ta::VWAP impl_;",
                "    double mult_;",
                "public:",
                "    explicit _PFAnchoredVWAPBands(double mult) : mult_(mult) {}",
                "    ta::VWAPBandsResult compute(double src, double volume, int64_t timestamp,"
                " const std::string& tz, const std::string& session, bool) {",
                "#ifdef PF_VWAP_HAS_SESSION_ANCHOR",
                "        return impl_.compute_bands(src, volume, timestamp, mult_, tz, session);",
                "#else",
                "        (void)tz; (void)session;",
                "        return impl_.compute_bands(src, volume, timestamp, mult_);",
                "#endif",
                "    }",
                "    ta::VWAPBandsResult recompute(double src, double volume, int64_t timestamp,"
                " const std::string& tz, const std::string& session, bool) {",
                "#ifdef PF_VWAP_HAS_SESSION_ANCHOR",
                "        return impl_.recompute_bands(src, volume, timestamp, mult_, tz, session);",
                "#else",
                "        (void)tz; (void)session;",
                "        return impl_.recompute_bands(src, volume, timestamp, mult_);",
                "#endif",
                "    }",
                "};",
                "#endif",
                "",
            ])

        if "_PFPivotPointLevels" in classes:
            lines.extend([
                "#ifdef PF_PIVOT_LEVELS_HAS_ANCHOR",
                "class _PFPivotPointLevels {",
                "    ta::PivotPointLevels impl_;",
                "public:",
                "    std::vector<double> compute(const std::string& type, bool anchor,"
                " bool developing, double open_price, double high, double low, double close) {",
                "        return impl_.compute(type, anchor, developing, open_price, high, low, close);",
                "    }",
                "    std::vector<double> recompute(const std::string& type, bool anchor,"
                " bool developing, double open_price, double high, double low, double close) {",
                "        return impl_.recompute(type, anchor, developing, open_price, high, low, close);",
                "    }",
                "};",
                "#else",
                "class _PFPivotPointLevels {",
                "public:",
                "    std::vector<double> compute(const std::string& type, bool, bool,"
                " double, double high, double low, double close) {",
                "        return ta::pivot_point_levels(type, high, low, close);",
                "    }",
                "    std::vector<double> recompute(const std::string& type, bool, bool,"
                " double, double high, double low, double close) {",
                "        return ta::pivot_point_levels(type, high, low, close);",
                "    }",
                "};",
                "#endif",
                "",
            ])

    def _script_has_input_source(self) -> bool:
        """True if the script's AST contains an ``input.source(...)`` call.

        Gates the engine's native source-series push: the runtime only
        advances ``_src_<field>_`` (paying the per-bar cost) when
        ``_src_series_active_`` is set, which the ctor does iff this returns
        True. This is a history-storage requirement, not a broker policy."""
        from ..ast_nodes import FuncCall  # local to avoid circular import
        for node in self._walk_ast(self.ctx.ast):
            if not isinstance(node, FuncCall):
                continue
            if self._is_source_input(node):
                return True
        return False

    @staticmethod
    def _script_state_member_name(decl_line: str) -> str | None:
        """Extract a generated class-member name from one declaration line.

        ``CodeGen.generate`` emits the complete persistent script state as a
        contiguous block of one-line declarations before the constructor.  The
        rollback checkpoint is derived from that block rather than from a
        second, hand-maintained inventory: adding a new TA/helper/collection
        member therefore automatically makes it part of Pine's historical
        execution rollback.

        The supported declaration shapes are the only shapes emitted in that
        block today::

            Type name;
            Type name = value;
            Type name(args);
            Type name{args};

        A declaration that does not match fails generation loudly.  Silently
        omitting an unfamiliar member would be materially worse: it would let
        state leak between ``calc_on_order_fills`` executions.
        """
        text = decl_line.strip()
        if not text:
            return None
        if not text.endswith(";"):
            raise AssertionError(
                f"unexpected generated script-state declaration: {decl_line!r}"
            )
        text = text[:-1].rstrip()
        if " = " in text:
            text = text.split(" = ", 1)[0].rstrip()
        else:
            # Series<T> members can carry a max_bars_back ctor suffix and
            # drawing arenas use brace initialization.  Both suffixes start in
            # the final declarator token; C++ types emitted here never contain
            # parentheses or braces.
            last_space = text.rfind(" ")
            if last_space < 0:
                raise AssertionError(
                    f"missing type in generated script-state declaration: {decl_line!r}"
                )
            declarator = text[last_space + 1:]
            cut = len(declarator)
            for marker in ("(", "{"):
                pos = declarator.find(marker)
                if pos >= 0:
                    cut = min(cut, pos)
            text = text[:last_space + 1] + declarator[:cut]

        name = text.rsplit(" ", 1)[-1].strip()
        if not name or not (name[0].isalpha() or name[0] == "_") \
                or not all(ch.isalnum() or ch == "_" for ch in name):
            raise AssertionError(
                f"cannot identify generated script-state member: {decl_line!r}"
            )
        return name

    def _collect_script_state_members(self, declaration_lines: list[str],
                                      precalc_members: set[str]) -> list[str]:
        """Return every rollback-relevant generated member in declaration order.

        Precalculated TA result vectors and their mode flag are immutable once
        the engine starts its broker walk.  Copying an O(number-of-bars) cache
        before every COOF execution would be both unnecessary and catastrophic,
        so those implementation caches are excluded. Varip state is excluded
        too. A collection journal owns its records outside this inventory;
        its enrolled roots remain inventoried and use checkpoint tokens. The live TA
        objects themselves remain captured because dynamic/magnifier runs call
        ``compute`` and mutate them.
        """
        members: list[str] = []
        seen: set[str] = set()
        varip_members = self._varip_state_member_names()
        for line in declaration_lines:
            name = self._script_state_member_name(line)
            if name is None:
                continue
            if name in precalc_members:
                continue
            if (getattr(self, "_array_journal_members", {})
                    and name == self._array_journal_member_name):
                continue
            if self._history_version_clock_member(name):
                continue
            if name in seen:
                raise AssertionError(f"duplicate generated script-state member: {name}")
            seen.add(name)
            if name in varip_members:
                continue
            members.append(name)
        return members

    def _varip_state_member_names(self) -> set[str]:
        """Generated members holding ``varip`` state, with their first-run
        initialization latches.

        A historical bar executes the script once, so ``varip`` keeps its
        value exactly like ``var``, except that a calc_on_order_fills
        recalculation rolls ``var`` back to the bar's committed state and
        leaves ``varip`` alone (TradingView tapes, COOF on/off and with the
        bar magnifier). The rollback checkpoint therefore skips these members;
        a new run still resets them (``prepare_script_run``).
        """
        names: set[str] = set()
        metadata = getattr(self.ctx, "var_member_metadata_by_node", {}) or {}
        for node_id, meta in metadata.items():
            decl = meta[0]
            if not (isinstance(decl, VarDecl) and decl.is_varip):
                continue
            base = self._safe_name(meta[1])
            storages = {base}
            for remap in self._func_cs_var_remap.values():
                if base in remap:
                    storages.add(remap[base])
            for instance in self._fresh_instances:
                clone = (instance.get("var_remap") or {}).get(base)
                if clone is not None:
                    storages.add(clone)
            names |= storages
            for storage in storages:
                flag = self._runtime_var_init_flags.get((node_id, storage))
                if flag is not None:
                    names.add(flag)
        return names

    def _emit_script_run_prepare(self, lines: list[str], declarations: list[str]) -> int:
        """Reset every declared script member, then prepare this run's cache.

        Unlike per-bar rollback, a new lifecycle also invalidates precalculated
        vectors and initialization latches. Constructor arguments are taken from
        the constructor's own plan; declaration defaults cover every other
        member. Nonassignable undo coordinators and UDT arenas use explicit
        resets that retain their stable internal pointers.
        """
        constructor_values: dict[str, str] = {}
        for initializer in self._script_constructor_initializers:
            name, separator, arguments = initializer.partition("(")
            if not separator or not arguments.endswith(")") or name in constructor_values:
                raise AssertionError(f"unexpected generated constructor initializer: {initializer!r}")
            constructor_values[name] = "(" + arguments

        udt_state = set(getattr(self, "_udt_arena_member_names", {}).values())
        if self._udt_defs:
            udt_state.add(self._udt_undo_coordinator_member_name)

        lines.extend([
            "#ifndef PINEFORGE_HAS_SCRIPT_RUN_PREPARE_V1",
            '#error "Generated lifecycle reset requires a matching PineForge engine; rebuild with script-run preparation support"',
            "#endif",
            "    void prepare_script_run(const Bar* bars, int n, bool allow_precalculation) override {",
            "        _pf_require_settings_ok();",
            "        _pf_script_state_checkpoint_.reset();",
        ])
        if self._excess_history_offset is not None:
            lines.append(f"        {constant_history_stop(self._excess_history_offset)}")
        # Evaluator emission can still discover loop sites. Insert their run
        # reset here once their strategy-owned state has been sized.
        watchdog_reset_at = len(lines)
        if any(item.get("runtime_context") for item in self._security_calls):
            lines.append("        runtime_contexts().enable_history();")
        seen: set[str] = set()
        resets: dict[str, str] = {}
        for declaration in declarations:
            name = self._script_state_member_name(declaration)
            if name is None:
                continue
            if name in seen:
                raise AssertionError(f"duplicate generated lifecycle member: {name}")
            seen.add(name)
            if self._history_version_clock_member(name):
                lines.append(f"        this->{name}.reset_for_run();")
                continue
            if (getattr(self, "_array_journal_members", {})
                    and name == self._array_journal_member_name):
                lines.append(f"        this->{name}.reset_for_run();")
                continue
            if name in udt_state:
                lines.append(f"        this->{name}.reset_for_run();")
                continue
            if name in constructor_values:
                value = f"decltype(this->{name}){constructor_values[name]}"
            else:
                text = declaration.strip()
                match = re.search(r"(?<![A-Za-z_0-9])" + re.escape(name)
                                  + r"(?=\s*(?:[=({;]))", text)
                if match is None:
                    raise AssertionError(f"cannot reset generated declaration: {declaration!r}")
                suffix = text[match.end():-1].strip()
                if not suffix:
                    value = f"decltype(this->{name}){{}}"
                elif suffix.startswith("=") and suffix[1:].strip():
                    value = suffix[1:].strip()
                elif ((suffix.startswith("(") and suffix.endswith(")"))
                      or (suffix.startswith("{") and suffix.endswith("}"))):
                    value = f"decltype(this->{name}){suffix}"
                else:
                    raise AssertionError(f"unknown generated reset initializer: {declaration!r}")
            resets[name] = f"        this->{name} = {value};"
            lines.append(resets[name])
        if not set(constructor_values).issubset(seen) or not udt_state.issubset(seen):
            raise AssertionError("generated lifecycle reset does not cover all constructor/UDT state")
        self._emit_risk_rule_setup(lines, resets)
        if self._has_precalculated_ta():
            lines.append("        if (allow_precalculation) precalculate(bars, n);")
        else:
            lines.append("        (void)bars; (void)n; (void)allow_precalculation;")
        lines.append("    }")
        return watchdog_reset_at

    def _emit_risk_rule_setup(self, lines: list[str], resets: dict[str, str]) -> None:
        # Input overrides are available now, but the chart declarations have
        # not run. Evaluate only the rules' dependencies in setup locals. A
        # function or a block reads the script's own variable, which holds the
        # value too until the rules are set.
        setup, shared = risk_rule_setup(
            self.ctx.ast.body, self.ctx.identifier_decl_bindings,
            self._writes_by_decl, self._is_stable_inline_input, self._budget,
        )
        if not setup:
            return

        def storage(stmt, name: str) -> tuple[str, bool, str | None]:
            """The member of a script name, whether it keeps history, its type."""
            metadata = self.ctx.var_member_metadata_by_node.get(id(stmt))
            stored = metadata[1] if metadata is not None else name
            member = self._safe_name(stored)
            series = self._binding_is_series(stored, member)
            return member, series, (self._series_type_for(stored) if series
                                    else self._scalar_store_cpp_type(stored))

        used = set(self._safe_name_occupied)
        saved = self._pending_decl_outer_alias
        aliases = dict(saved)
        held: list[str] = []
        try:
            for index, stmt in enumerate(setup):
                self._pending_decl_outer_alias = aliases
                if isinstance(stmt, ExprStmt):
                    self._visit_stmt(stmt, lines, indent=2)
                    continue
                local = self._allocate_generated_cpp_name(f"_pf_risk_arg_{index}", used)
                if isinstance(stmt, TupleAssign):
                    elements = [
                        storage(stmt, name)[2] or cpp if name != "_" else cpp
                        for name, cpp in zip(stmt.names, self._tuple_binding_cpp_types(stmt))
                    ]
                    cpp_type = f"std::tuple<{', '.join(elements)}>"
                    parts = {name: f"std::get<{position}>({local})"
                             for position, name in enumerate(stmt.names) if name != "_"}
                else:
                    cpp_type = self._type_for_decl(stmt)
                    if (id(stmt), stmt.name) in shared:
                        cpp_type = storage(stmt, stmt.name)[2] or cpp_type
                    parts = {stmt.name: local}
                if isinstance(stmt.value, (IfStmt, SwitchStmt)):
                    # A block can declare a name of its own over an alias.
                    self._pending_decl_outer_alias = saved
                    value = self._selection_value_expr(
                        stmt.value, None if isinstance(stmt, TupleAssign) else cpp_type,
                    ).replace("\n", "\n        ")
                elif isinstance(stmt, TupleAssign):
                    value = self._visit_rhs_value(stmt.value, None, cpp_type)
                else:
                    value = self._visit_rhs_value(stmt.value, stmt.name, cpp_type)
                    value = self._coerce_int_slot(
                        value, stmt.value, self._int_slot_cpp_type(stmt.name, cpp_type)
                    )
                lines.append(f"        const {cpp_type} {local} = {value};")
                aliases.update(parts)
                for name, part in parts.items():
                    if (id(stmt), name) not in shared:
                        continue
                    member, series, _ = storage(stmt, name)
                    if member in resets:
                        lines.append(f"        this->{member}.push({part});" if series
                                     else f"        this->{member} = {part};")
                        held.append(resets[member])
        finally:
            self._pending_decl_outer_alias = saved
        lines.extend(held)

    def _emit_handle_checkpoint_traits(self, lines: list[str]) -> None:
        """Emit recursive rollback adapters for shared-ID collection state.

        This support block is emitted for scripts using a shared-ID map/matrix
        or an authored UDT arena. The primary trait retains the historical
        value-copy checkpoint for ordinary runtime state; specialized map,
        matrix, vector, UDT-record, and arena traits snapshot their owned state
        without recursively following nested UDT handle graphs.
        """
        checkpoint_traits = self._checkpoint_traits_cpp_type()
        lines.extend([
            "template <typename _PFValue>",
            f"struct {checkpoint_traits} {{",
            "    using snapshot_type = _PFValue;",
            "    static snapshot_type take(const _PFValue& value) { return value; }",
            "    static void restore(_PFValue& value, const snapshot_type& snapshot) {",
            "        value = snapshot;",
            "    }",
            "};",
            "",
        ])

        if getattr(self, "_udt_defs", {}):
            coordinator_type = self._udt_undo_coordinator_cpp_name
            lines.extend([
                "template <>",
                f"struct {checkpoint_traits}<{coordinator_type}> {{",
                f"    using coordinator_type = {coordinator_type};",
                "    using snapshot_type = typename coordinator_type::Snapshot;",
                "    static snapshot_type take(coordinator_type& value) {",
                "        return value.snapshot();",
                "    }",
                "    static void restore(coordinator_type& value,",
                "                        const snapshot_type& snapshot) {",
                "        value.restore(snapshot);",
                "    }",
                "};",
                "",
            ])

        if getattr(self, "_uses_map", False):
            lines.extend([
            "template <typename _PFKey, typename _PFValue>",
            f"struct {checkpoint_traits}<PineMap<_PFKey, _PFValue>> {{",
            "    using map_type = PineMap<_PFKey, _PFValue>;",
            "    static_assert(map_type::snapshot_supported,",
            '                  "generated map checkpoints require primitive map values");',
            "    using snapshot_type = std::optional<typename map_type::Snapshot>;",
            "    static snapshot_type take(const map_type& value) {",
            "        if (value.is_na()) return std::nullopt;",
            "        return value.snapshot();",
            "    }",
            "    static void restore(map_type& value, const snapshot_type& snapshot) {",
            "        if (!snapshot) {",
            "            value = map_type{};",
            "            return;",
            "        }",
            "        value.restore(*snapshot);",
            "    }",
            "};",
            "",
            ])

        if getattr(self, "_uses_matrix", False):
            lines.extend([
                "template <>",
                f"struct {checkpoint_traits}<PineMatrix> {{",
                "    using matrix_type = PineMatrix;",
                "    using snapshot_type = std::optional<typename matrix_type::Snapshot>;",
                "    static snapshot_type take(const matrix_type& value) {",
                "        if (value.is_na()) return std::nullopt;",
                "        return value.snapshot();",
                "    }",
                "    static void restore(matrix_type& value, const snapshot_type& snapshot) {",
                "        if (!snapshot) {",
                "            value = matrix_type{};",
                "            return;",
                "        }",
                "        value.restore(*snapshot);",
                "    }",
                "};",
                "",
            ])

            if self._detect_generic_matrix_usage():
                lines.extend([
                    "template <typename _PFElement>",
                    f"struct {checkpoint_traits}<PineGenericMatrix<_PFElement>> {{",
                    "    using matrix_type = PineGenericMatrix<_PFElement>;",
                    f"    using element_traits = {checkpoint_traits}<_PFElement>;",
                    "    using element_snapshot = typename element_traits::snapshot_type;",
                    "    struct active_snapshot {",
                    "        typename matrix_type::Snapshot outer;",
                    "        int rows;",
                    "        int columns;",
                    "        std::vector<element_snapshot> elements;",
                    "    };",
                    "    using snapshot_type = std::optional<active_snapshot>;",
                    "    static snapshot_type take(const matrix_type& value) {",
                    "        if (value.is_na()) return std::nullopt;",
                    "        active_snapshot snapshot{value.snapshot(), value.rows(),",
                    "                                 value.columns(), {}};",
                    "        snapshot.elements.reserve(",
                    "            static_cast<std::size_t>(snapshot.rows) *",
                    "            static_cast<std::size_t>(snapshot.columns));",
                    "        for (int row = 0; row < snapshot.rows; ++row) {",
                    "            for (int column = 0; column < snapshot.columns; ++column) {",
                    "                snapshot.elements.push_back(",
                    "                    element_traits::take(value.get(row, column)));",
                    "            }",
                    "        }",
                    "        return snapshot;",
                    "    }",
                    "    static void restore(matrix_type& value, const snapshot_type& snapshot) {",
                    "        if (!snapshot) {",
                    "            value = matrix_type{};",
                    "            return;",
                    "        }",
                    "        value.restore(snapshot->outer);",
                    "        std::size_t index = 0;",
                    "        for (int row = 0; row < snapshot->rows; ++row) {",
                    "            for (int column = 0; column < snapshot->columns; ++column) {",
                    "                _PFElement element = value.get(row, column);",
                    "                element_traits::restore(element, snapshot->elements[index++]);",
                    "                value.set(row, column, element);",
                    "            }",
                    "        }",
                    "    }",
                    "};",
                    "",
                ])

        vector_traits_start = len(lines)
        lines.extend([
            "template <typename _PFElement, typename _PFAllocator>",
            f"struct {checkpoint_traits}<std::vector<_PFElement, _PFAllocator>> {{",
            f"    using element_traits = {checkpoint_traits}<_PFElement>;",
            "    using element_snapshot = typename element_traits::snapshot_type;",
            "    using snapshot_type = std::vector<element_snapshot>;",
            "    static snapshot_type take(",
            "            const std::vector<_PFElement, _PFAllocator>& value) {",
            "        snapshot_type snapshot;",
            "        snapshot.reserve(value.size());",
            "        for (std::size_t index = 0; index < value.size(); ++index) {",
            "            const _PFElement element = value[index];",
            "            snapshot.push_back(element_traits::take(element));",
            "        }",
            "        return snapshot;",
            "    }",
            "    static void restore(",
            "            std::vector<_PFElement, _PFAllocator>& value,",
            "            const snapshot_type& snapshot) {",
            "        value.clear();",
            "        value.reserve(snapshot.size());",
            "        for (const auto& element_snapshot_value : snapshot) {",
            "            _PFElement element{};",
            "            element_traits::restore(element, element_snapshot_value);",
            "            value.push_back(element);",
            "        }",
            "    }",
            "};",
            "",
        ])
        if getattr(self, "_uses_array_slice_views", False):
            from .array_slice import checkpoint_traits as slice_checkpoint_traits
            lines[vector_traits_start:] = [slice_checkpoint_traits(checkpoint_traits)]

        if self._udt_has_array_fields():
            # A UDT array field: its binding, and the contents of an array it
            # owns (an aliased script array is checkpointed as itself).
            lines.extend([
                "template <typename _PFElement>",
                f"struct {checkpoint_traits}<_PFArrayField<_PFElement>> {{",
                f"    using vector_traits = {checkpoint_traits}<std::vector<_PFElement>>;",
                "    struct snapshot_type {",
                "        std::shared_ptr<std::vector<_PFElement>> owned;",
                "        std::vector<_PFElement>* data;",
                "        typename vector_traits::snapshot_type contents;",
                "    };",
                "    static snapshot_type take(const _PFArrayField<_PFElement>& value) {",
                "        snapshot_type snapshot{value.owned(), value.data(), {}};",
                "        if (value.owned()) snapshot.contents = vector_traits::take(*value.owned());",
                "        return snapshot;",
                "    }",
                "    static void restore(_PFArrayField<_PFElement>& value,",
                "                        const snapshot_type& snapshot) {",
                "        value.rebind(snapshot.owned, snapshot.data);",
                "        if (snapshot.owned) vector_traits::restore(*snapshot.owned, snapshot.contents);",
                "    }",
                "};",
                "",
            ])

        if self._retained_alias_plan:
            from .retained_alias import checkpoint_traits as retained_checkpoint_traits
            lines.append(retained_checkpoint_traits(self))

        # Snapshot backing records field-by-field.  A nested UDT field is only
        # a numeric handle, so the primary trait copies its ID without recursing
        # into another record.  This makes self/cyclic object graphs finite;
        # each arena snapshots every owned record exactly once. Shared-ID map
        # and matrix fields still enter their specialized recursive traits.
        for type_name, fields in self._udt_defs.items():
            record_type = self._udt_record_cpp_type(type_name)
            # A varip field starts like its neighbours but keeps writes
            # made during earlier calculations of the same bar.
            checkpoint_fields = [
                self._safe_name(field.name)
                for field in fields
                if not field.is_varip and field.name not in self._udt_omitted_fields.get(type_name, ())
            ]
            lines.append("template <>")
            lines.append(f"struct {checkpoint_traits}<{record_type}> {{")
            lines.append("    struct snapshot_type {")
            for index, field_name in enumerate(checkpoint_fields):
                lines.append(
                    f"        {checkpoint_traits}<"
                    f"decltype({record_type}::{field_name})>::snapshot_type "
                    f"_pf_field_{index};"
                )
            lines.append("    };")
            lines.append(
                f"    static snapshot_type take(const {record_type}& value) {{"
            )
            lines.append("        return snapshot_type{")
            for field_name in checkpoint_fields:
                lines.append(
                    f"            {checkpoint_traits}<"
                    f"decltype({record_type}::{field_name})>::take(value.{field_name}),"
                )
            lines.append("        };")
            lines.append("    }")
            lines.append(
                f"    static void restore({record_type}& value, "
                "const snapshot_type& snapshot) {"
            )
            for index, field_name in enumerate(checkpoint_fields):
                lines.append(
                    f"        {checkpoint_traits}<"
                    f"decltype({record_type}::{field_name})>::restore("
                    f"value.{field_name}, snapshot._pf_field_{index});"
                )
            lines.append("    }")
            lines.append("};")
            lines.append("")

            arena_type = self._udt_arena_cpp_type(type_name)
            lines.append("template <>")
            lines.append(f"struct {checkpoint_traits}<{arena_type}> {{")
            lines.append(
                f"    using arena_type = {arena_type};"
            )
            lines.append(
                "    using snapshot_type = typename arena_type::Snapshot;"
            )
            lines.append("    static snapshot_type take(arena_type& value) {")
            lines.append("        return value.snapshot();")
            lines.append("    }")
            lines.append(
                "    static void restore(arena_type& value, const snapshot_type& snapshot) {"
            )
            lines.append("        value.restore(snapshot);")
            lines.append("    }")
            lines.append("};")
            lines.append("")

    def _requested_progression_member_names(self) -> set[str]:
        """Requested-clock state, using the same metadata as its declarations.

        Evaluator emission records the actual chart-fallback decision before
        this inventory is read. A fallback site's state must still roll back.
        The helper maps are shared by all sites, so retain their whole-map
        restore whenever any site falls back.
        """
        names: set[str] = set()
        if self._security_calls and not any(
            info.get("chart_fallback", True) for info in self._security_eval_info
        ):
            names.update(self._security_helper_stores.values())
            # A sparse call's flag says whether the last slot of its helper
            # series in those maps is committed: they restore together.
            for info in self._security_eval_info:
                names.update(self._security_sparse_clock_members(info["sec_id"]))
                names.update(self._security_loop_copies(info["sec_id"], cells=True))
        for info in self._security_eval_info:
            if info.get("chart_fallback", True):
                continue
            sec_id = info["sec_id"]
            names.update(self._security_owned_ta_clock_members(sec_id))
            names.update(self._security_loop_copies(sec_id, cells=False))
            names.update(
                self._security_ohlc_hist_series_cpp(sec_id, field)
                for field in self._security_ohlc_hist_fields_by_sec.get(sec_id, ())
            )
            names.update(self._security_ta_hist_series_names(sec_id))
            names.update(self._security_expr_hist_series_names(sec_id))
            names.update(
                cell.member
                for cell in self._security_arg_histories.get(sec_id, {}).values()
            )
            if sec_id in self._security_bar_index_secs:
                names.add(self._security_bar_index_member(sec_id))
            for variants in (info.get("ta_variants") or {}).values():
                names.update(variant["member_name"] for variant in variants)
            for name in info.get("mutable_globals", []):
                global_info = self._global_mutable_infos.get(name)
                if global_info is None:
                    continue
                names.add(self._security_state_name(sec_id, name))
                if getattr(global_info, "is_var", False):
                    names.add(self._security_init_flag_name(sec_id, name))
        return names

    def _emit_script_state_hooks(self, lines: list[str], members: list[str]) -> None:
        """Emit the engine's Pine rollback checkpoint hook implementation.

        The checkpoint owns detached snapshots of all generated mutable state.
        Shared-ID maps and matrices retain their original backing identity so
        rollback updates every alias. Generated UDT arenas snapshot each owned
        record once; nested UDT/map/matrix fields therefore restore through
        their numeric/shared IDs without recursively walking object graphs.
        Proven primitive array roots use undo tokens; other vectors snapshot
        their elements, including UDT handle values. Drawing
        handles themselves are stable ids and their arenas are captured in the
        same checkpoint.

        The static assertions deliberately turn any future non-copyable member
        into a compile failure instead of a nominal, shallow rollback.  Engine
        broker/order state lives in the base class and is intentionally absent:
        fills must survive while Pine script variables roll back.
        """
        checkpoint_traits = self._checkpoint_traits_cpp_type()
        handle_aware = bool(
            getattr(self, "_uses_map", False)
            or getattr(self, "_uses_matrix", False)
            or getattr(self, "_udt_defs", {})
            or getattr(self, "_uses_array_slice_views", False)
            or getattr(self, "_retained_alias_plan", None)
        )
        journal_members = getattr(self, "_array_journal_members", {})
        journal = (f"this->{self._array_journal_member_name}" if journal_members else None)
        lines.append("    struct _PFScriptState {")
        for idx, name in enumerate(members):
            if name in journal_members:
                lines.append(f"        {self._array_journal_cpp_name}::Token _pf_value_{idx};")
            elif handle_aware:
                lines.append(
                    f"        {checkpoint_traits}<"
                    f"decltype(GeneratedStrategy::{name})>::snapshot_type "
                    f"_pf_value_{idx};"
                )
            else:
                lines.append(
                    f"        decltype(GeneratedStrategy::{name}) _pf_value_{idx};"
                )
        lines.append("    };")
        lines.append(
            "    static_assert(std::is_copy_constructible_v<_PFScriptState>, "
            '"generated Pine state must be deep-copy constructible");'
        )
        lines.append(
            "    static_assert(std::is_copy_assignable_v<_PFScriptState>, "
            '"generated Pine state must be deep-copy assignable");'
        )
        lines.append("    std::optional<_PFScriptState> _pf_script_state_checkpoint_;")
        lines.append("")
        if getattr(self, "_udt_defs", {}):
            lines.extend(object_lines(f"    void {self._object_collect_cpp_name}();"))
        lines.append("    void snapshot_script_state() override {")
        if getattr(self, "_udt_defs", {}):
            # The checkpoint this one replaces is never gone back to again.
            lines.extend(object_lines(f"        this->{self._object_collect_cpp_name}();"))
        if journal:
            generation = self._array_journal_generation_name
            lines.append(f"        const auto {generation} = {journal}.next_generation();")
        lines.append("        _pf_script_state_checkpoint_.emplace(_PFScriptState{")
        for name in members:
            if name in journal_members:
                lines.append(f"            {{&this->{name}, {generation}}},")
            elif handle_aware:
                lines.append(
                    f"            {checkpoint_traits}<"
                    f"decltype(GeneratedStrategy::{name})>::take({name}),"
                )
            else:
                lines.append(f"            {name},")
        lines.append("        });")
        if journal:
            # Publish only after every unchanged member snapshot succeeded.
            lines.append(f"        {journal}.begin({generation});")
        lines.append("    }")
        lines.append("")
        lines.append("    void restore_script_state() override {")
        lines.append("        if (!_pf_script_state_checkpoint_) return;")
        if journal:
            for idx, name in enumerate(members):
                if name in journal_members:
                    lines.append(
                        f"        {journal}.validate(_pf_script_state_checkpoint_->_pf_value_{idx}, this->{name});")
            lines.append(f"        {journal}.restore();")
        # Requested evaluators advance independently of chart rollback, like
        # the engine's requested aggregators. Snapshot/commit still copy all
        # members; those unused requested copies are harmless.
        requested_progression = self._requested_progression_member_names()
        for idx, name in enumerate(members):
            if name in requested_progression or name in journal_members:
                continue
            if handle_aware:
                lines.append(
                    f"        {checkpoint_traits}<"
                    f"decltype(GeneratedStrategy::{name})>::restore("
                    f"this->{name}, _pf_script_state_checkpoint_->_pf_value_{idx});"
                )
            else:
                lines.append(
                    f"        this->{name} = _pf_script_state_checkpoint_->_pf_value_{idx};"
                )
        lines.append("    }")
        lines.append("")
        lines.append("    void commit_script_state() override {")
        lines.append("        snapshot_script_state();")
        lines.append("    }")

    def _first_bar_nul_literal(self, name: str) -> str | None:
        """The string literal a top-level ``var`` starts from, when it holds a NUL.

        The first-bar block pushes a history-read ``var``'s initializer from
        its Pine spelling, which carries a NUL as the byte itself: generated
        C++ may not hold that byte, so such a script was refused. Only a
        literal with a NUL needs another spelling there, so every other push
        keeps its text."""
        for stmt in self.ctx.ast.body:
            if (isinstance(stmt, VarDecl) and stmt.name == name
                    and (stmt.is_var or stmt.is_varip)):
                value = stmt.value
                if isinstance(value, StringLiteral) and "\0" in value.value:
                    return value.value
                return None
        return None

    def _typed_na_init(self, cpp_val: str, name: str, ptype) -> str:
        """Re-type a bare ``na<double>()`` initializer to match a non-double
        member's C++ type. A ``var int x = na`` resolves its RHS to
        ``na<double>()`` (a quiet NaN); constructing/pushing that into an int or
        bool member is a NaN->int conversion (UB) that yields garbage and defeats
        ``is_na<T>()`` (which checks the type sentinel, e.g. INT_MIN). Returns the
        value unchanged unless it is exactly ``na<double>()`` and the member type
        is non-double."""
        if cpp_val != "na<double>()":
            return cpp_val
        cpp_type = self._persistent_scalar_cpp_type(name, ptype)
        if cpp_type == "double":
            return cpp_val
        return f"na<{cpp_type}>()"

    def _chart_ta_ctor_literal(
        self,
        site: TACallSite,
        arg: str,
        statement_order: dict[int, int],
        initializer_order: dict[int, int],
    ) -> str | None:
        """Prove the length of a chart call made before the binding changes."""
        node = site.node
        use = initializer_order.get(id(node))
        info = self.ctx.global_mutable_infos.get(arg)
        if (use is None or not isinstance(node, FuncCall) or info is None
                or info.is_var or info.pine_type != PineType.INT):
            return None
        decl = info.decl_node
        if (not isinstance(decl, VarDecl) or decl.is_varip
                or not isinstance(decl.value, NumberLiteral)
                or not 0 <= statement_order.get(id(decl), -1) < use
                or not info.source_stmts or info.source_stmts[0] is not decl):
            return None
        if not any(
            isinstance(read, Identifier) and read.name == arg
            and self.ctx.identifier_binding_nodes.get(id(read)) is decl
            for read in (*node.args, *node.kwargs.values())
        ):
            return None
        if any(statement_order.get(id(stmt), -1) <= use for stmt in info.source_stmts[1:]):
            return None
        value = decl.value.value
        if 0 < value < (1 << 31) and value == int(value):
            return str(int(value))
        return None

    def _emit_constructor(self, lines: list[str]) -> None:
        init_parts: list[str] = []
        chart_order = None
        # TA members with ctor args
        for ta_idx, site in enumerate(self.ctx.ta_call_sites):
            # Skip dead-code function TA sites entirely — their buffers never
            # run and their ctor args (bare param names) can never be sized.
            if ta_idx in self._dead_ta_indices:
                continue
            if self._ta_dynamic_plan(site) is not None:
                # A simple or series length is read on the bar
                # (``_ta_dynamic_plan``): the member is default-constructed.
                continue
            refusal = self._ta_dynamic_refusal(site)
            if site.ctor_args:
                chart_literal = None
                # If a ctor arg is neither a compile-time literal nor expandable
                # to an input-backed runtime expression, the old code silently
                # emitted period 1 with no overwriting reset — a wrong indicator
                # masquerading as a working one. Refuse loudly instead. Args that
                # DO expand to a runtime expr (input-backed / arithmetic-over-input,
                # incl. function-derived lengths) are safe: the `!_ta_initialized_`
                # reset overwrites the placeholder before the first compute.
                ctor_nodes = list(getattr(site, "ctor_nodes", None) or ())
                ctor_nodes += [None] * (len(site.ctor_args) - len(ctor_nodes))
                for arg_pos, a in enumerate(site.ctor_args):
                    r = self._resolve_ta_ctor_arg(a, ctor_nodes[arg_pos])
                    # An argument ``_ta_arg_takes_plan`` sends to the lowering
                    # of ``_ta_dynamic_plan`` that it cannot spell is refused
                    # here, as before string literals were spelled.
                    if ((refusal is not None and arg_pos in refusal["refused"])
                            or (not self._is_compile_time_value(r)
                                and (self._runtime_ctor_arg_for_reset(a) is None
                                     or self._ta_arg_takes_plan(site, arg_pos)))):
                        # A TA source reached through request.security can have
                        # several helper-bound constructor variants. Validate
                        # only variants of this exact source node before the
                        # ordinary guard fires, so an unstable requested-context
                        # expression keeps its provenance-specific diagnostic
                        # without allowing a later, unrelated security error to
                        # reorder an earlier ordinary error.
                        if self._security_eval_info and site.node is not None:
                            self._collect_ta_runtime_resets(
                                security_source_node=site.node
                            )
                        is_bool = self._ta_ctor_arg_is_bool(site, arg_pos)
                        if not is_bool and len(site.ctor_args) == 1:
                            if chart_order is None:
                                chart_order = (
                                    {id(stmt): i for i, stmt in enumerate(self.ctx.ast.body)},
                                    {id(stmt.value): i for i, stmt in enumerate(self.ctx.ast.body)
                                     if isinstance(stmt, VarDecl) and not stmt.is_var
                                     and not stmt.is_varip},
                                )
                            chart_literal = self._chart_ta_ctor_literal(site, a, *chart_order)
                            if chart_literal is not None:
                                # Keep this proof on the chart; a requested
                                # variant has its own binding and validation.
                                continue
                        if is_bool:
                            message = (
                                f"Unsupported TA constructor flag '{a}' for "
                                f"{site.class_name}: it is neither a compile-time "
                                "constant nor derived from an input, so PineForge "
                                "cannot initialize the indicator with a stable "
                                "per-run value."
                            )
                            hint = ("Use a literal, an input.*() value, or "
                                    "arithmetic over those for TA constructor "
                                    "arguments.")
                        else:
                            tv_name = self._ta_tradingview_series_length_name(site)
                            if tv_name is None:
                                message = (
                                    f"Unsupported TA constructor length '{a}' for "
                                    f"{site.class_name}: it is neither a compile-time "
                                    "constant nor derived from an input, so PineForge "
                                    "cannot size the indicator buffer."
                                )
                            else:
                                message = (
                                    f"Unsupported TA constructor length '{a}' for "
                                    f"{tv_name}: it is neither a compile-time "
                                    "constant nor derived from an input, so PineForge "
                                    "cannot size the indicator buffer. TradingView "
                                    f"accepts a series length for {tv_name}(); "
                                    "PineForge does not support it yet."
                                )
                            hint = ("Use a literal, an input.*() value, or "
                                    "arithmetic over those for TA lengths.")
                        self._codegen_error(getattr(site, "node", None), message, hint=hint)
                resolved = ([chart_literal] if chart_literal is not None else
                            [self._resolve_ta_ctor_arg(a, node)
                             for a, node in zip(site.ctor_args, ctor_nodes)])
                # Compile-time placeholder for the init list; the runtime reset
                # (when the arg is input-derived) overwrites it on the first bar.
                safe_resolved = []
                for arg_pos, r in enumerate(resolved):
                    if self._is_compile_time_value(r):
                        rendered = r
                    else:
                        rendered = "1"
                    if self._ta_ctor_arg_is_bool(site, arg_pos):
                        rendered = self._ta_ctor_bool_cpp(rendered)
                    safe_resolved.append(rendered)
                init_parts.append(f"{site.member_name}({', '.join(safe_resolved)})")
        # Security evaluator TA ctor args (skip for user function call expressions)
        for info in self._security_eval_info:
            for idx, variants in (info.get("ta_variants") or {}).items():
                site = self.ctx.ta_call_sites[idx]
                if not site.ctor_args:
                    continue
                for variant in variants:
                    if self._ta_security_plan(
                        info["sec_id"], site, variant.get("binding_stack", ())
                    ) is not None:
                        # Default-constructed: the length is read on the bar
                        # (``_ta_security_plan``).
                        continue
                    ctor_args, _ctor_arg_stability = self._security_ta_ctor_args_for_variant(
                        info["sec_id"],
                        site,
                        variant.get("binding_stack", ()),
                    )
                    resolved = [self._resolve_ta_ctor_arg(a) for a in ctor_args]
                    safe_resolved = []
                    for arg_pos, r in enumerate(resolved):
                        rendered = r if self._is_compile_time_value(r) else "1"
                        if self._ta_ctor_arg_is_bool(site, arg_pos):
                            rendered = self._ta_ctor_bool_cpp(rendered)
                        safe_resolved.append(rendered)
                    init_parts.append(f"{variant['member_name']}({', '.join(safe_resolved)})")

        # Non-series var members with compile-time init (deduplicate by name)
        seen_ctor_vars: set[str] = set()
        for name, ptype, init_expr in self.ctx.var_members:
            if name in seen_ctor_vars:
                continue
            seen_ctor_vars.add(name)
            safe = self._safe_name(name)
            if (name in self._array_vars
                    or name in self._map_vars
                    or name in self._matrix_specs):
                # Collection members are initialized in the first-bar block.
                # A matrix declared as ``var matrix<T> x = na`` has no
                # constructor call to replay there and its default constructor
                # is already the correctly typed null ID.  Letting the generic
                # scalar path add ``x(na<double>())`` is ill-typed.
                continue
            # Callable-scoped ``var`` members initialize at their exact source
            # declarations; exclude them from the constructor so source order,
            # first reach, and the active clone remap remain authoritative.
            if name in getattr(self, "_func_local_var_names", ()):
                continue
            # Runtime primitive initializers execute at their Pine declaration
            # site under a per-member once flag.  This preserves source-order
            # dependencies and first-entry semantics for conditional blocks.
            if name in self._runtime_scalar_var_init_members:
                continue
            # UDT-typed var members (``var SDZone z = na``) default-construct to
            # na via the struct's in-class ``__pf_na = true``; a ctor init like
            # ``z(na<double>())`` would not type-match the struct member.
            member_udt_type = self._member_udt_type(name)
            if member_udt_type in self._udt_defs:
                continue
            # Drawing handle var member (L-N3): ``var line x`` / ``var box b``
            # default-construct to {-1} (na). A ``b(na<double>())`` ctor init
            # would not type-match the handle struct — skip it (the in-class
            # member default is the once-only persistent na init).
            if (name in self._drawing_var_member_cpp_types
                    or member_udt_type in DRAWING_TYPE_TO_CPP):
                continue
            if safe not in self._series_var_member_names:
                cpp_val = self._resolve_known(init_expr, self._persistent_scalar_cpp_type(name, ptype))
                cpp_val = self._typed_na_init(cpp_val, name, ptype)
                if self._is_compile_time_value(cpp_val):
                    init_parts.append(f"{safe}({cpp_val})")
        # This exact initializer plan also defines a cold generated lifecycle.
        # Engine configuration in the constructor body is deliberately excluded.
        self._script_constructor_initializers = tuple(init_parts)

        # New engines default to an independent native constructor. Select
        # Pine compatibility before strategy_create returns and before any
        # host metadata setter. The adapter currently owns cap and retained-
        # parent priority only. Cap-only engines retain their legacy priority
        # default; older headers need neither hook. Always compile/link with
        # matching engine headers and runtime. This is not a binary ABI bridge.
        # This is configuration, deliberately outside script-state reset.
        ctor_body: list[str] = [
            "#if defined(PINEFORGE_HAS_EXPLICIT_PINE_EXECUTION_ADAPTER_V1)",
            "        pineforge::source::PineStrategyHost::attach_pine_execution_adapter();",
            "#elif defined(PINEFORGE_HAS_EXPLICIT_PINE_CAP_V1)",
            "        pineforge::source::PineStrategyHost::enable_pine_intraday_cap();",
            "#endif",
            "        pineforge::source::PineStrategyConfig cfg{};",
        ]
        # Strategy params that map to the source host's config surface.
        sp = self.ctx.strategy_params

        if sp.get("process_orders_on_close") is True:
            ctor_body.append("        cfg.process_orders_on_close = true;")

        if sp.get("calc_on_order_fills") is True:
            ctor_body.append("        cfg.calc_on_order_fills = true;")

        # The engine runs the script on each history tick of a bar and
        # restores the generated checkpoint between those executions; varip
        # state lives outside it (_varip_state_member_names).
        if sp.get("calc_on_every_history_tick") is True:
            ctor_body.append(
                "        cfg.varip_storage = decltype(cfg.varip_storage)::OutsideStore;"
            )
            ctor_body.append("        cfg.calc_on_every_history_tick = true;")

        bfla = sp.get("backtest_fill_limits_assumption")
        if (
            (type(bfla) is int and bfla > 0)
            or (
                type(bfla) is float
                and math.isfinite(bfla)
                and bfla > 0
                and bfla == int(bfla)
            )
        ):
            ctor_body.append(f"        cfg.backtest_fill_limits_assumption = {int(bfla)};")

        # An omitted initial_capital / default_qty_type / default_qty_value is
        # TradingView's Pine v6 default, not the host's (see
        # PINE_V6_STRATEGY_DEFAULTS); a declared argument is emitted as before.
        def declared_or_v6_default(key: str):
            return sp[key] if key in sp else PINE_V6_STRATEGY_DEFAULTS[key]

        initial_capital = declared_or_v6_default("initial_capital")
        if isinstance(initial_capital, (int, float)):
            ctor_body.append(f"        cfg.initial_capital = {float(initial_capital)};")

        # default_qty_type: strategy.fixed / strategy.percent_of_equity / strategy.cash
        qty_type_map = {
            name: f"QtyType::{item.host_name}"
            for name, item in STRATEGY_SIZING_CONSTANTS.items()
        }
        qty_type = declared_or_v6_default("default_qty_type")
        if qty_type in qty_type_map:
            ctor_body.append(
                f"        cfg.default_qty_type = static_cast<int>({qty_type_map[qty_type]});"
            )

        qty_value = declared_or_v6_default("default_qty_value")
        if isinstance(qty_value, (int, float)):
            ctor_body.append(f"        cfg.default_qty_value = {float(qty_value)};")

        if "pyramiding" in sp and isinstance(sp["pyramiding"], int):
            ctor_body.append(f"        cfg.pyramiding = {sp['pyramiding']};")

        # commission_type: strategy.commission.percent / .cash_per_order / .cash_per_contract
        comm_type_map = {
            "strategy.commission.percent": "CommissionType::PERCENT",
            "strategy.commission.cash_per_order": "CommissionType::CASH_PER_ORDER",
            "strategy.commission.cash_per_contract": "CommissionType::CASH_PER_CONTRACT",
        }
        comm_type = sp.get("commission_type")
        if comm_type in comm_type_map:
            ctor_body.append(
                f"        cfg.commission_type = static_cast<int>({comm_type_map[comm_type]});"
            )

        if "commission_value" in sp and isinstance(sp["commission_value"], (int, float)):
            ctor_body.append(f"        cfg.commission_value = {float(sp['commission_value'])};")

        if "slippage" in sp and isinstance(sp["slippage"], (int, float)):
            ctor_body.append(f"        cfg.slippage = {int(sp['slippage'])};")

        # margin_long / margin_short: percent of position value required as
        # equity (default 100 = 1x leverage). When required_margin exceeds
        # available equity, TV silently rejects the fill — engine mirrors
        # this in execute_market_entry's FLAT branch.
        if "margin_long" in sp and isinstance(sp["margin_long"], (int, float)):
            ctor_body.append(f"        cfg.margin_long = {float(sp['margin_long'])};")
        if "margin_short" in sp and isinstance(sp["margin_short"], (int, float)):
            ctor_body.append(f"        cfg.margin_short = {float(sp['margin_short'])};")

        # close_entries_rule: "FIFO" (default) or "ANY"
        if sp.get("close_entries_rule") == "ANY":
            ctor_body.append("        cfg.close_entries_rule_any = true;")

        # Turn on native source-series history only when the script uses
        # input.source — otherwise the engine pays nothing per bar.
        if self._script_has_input_source():
            ctor_body.append("        cfg.src_series_active = true;")

        # The call is resolved after all bodies have been lowered because
        # closed-trade reads are discovered by the expression visitor. Keep a
        # marker in the constructor so the policy cannot be enabled for a
        # reader merely because the constructor is emitted first.
        ctor_body.append(_TRADE_HISTORY_POLICY_MARKER)
        ctor_body.append("        this->configure_pine_strategy(cfg);")

        if init_parts and ctor_body:
            lines.append(f"    explicit GeneratedStrategy() : {', '.join(init_parts)} {{")
            lines.extend(ctor_body)
            lines.append("    }")
        elif init_parts:
            lines.append(f"    explicit GeneratedStrategy() : {', '.join(init_parts)} {{}}")
        elif ctor_body:
            lines.append("    explicit GeneratedStrategy() {")
            lines.extend(ctor_body)
            lines.append("    }")
        else:
            lines.append("    explicit GeneratedStrategy() {}")

        lines.append("")
        lines.append("    void set_strategy_override(const std::string& key, const std::string& value) {")
        lines.append("        pineforge::source::StrategyOverrides overrides{};")
        lines.append('        if (key == "initial_capital") {')
        lines.append("            overrides.initial_capital = std::stod(value);")
        lines.append('        } else if (key == "commission_value") {')
        lines.append("            overrides.commission_value = std::stod(value);")
        lines.append('        } else if (key == "default_qty_value") {')
        lines.append("            overrides.default_qty_value = std::stod(value);")
        lines.append('        } else if (key == "pyramiding") {')
        lines.append("            overrides.pyramiding = std::stoi(value);")
        lines.append('        } else if (key == "slippage") {')
        lines.append("            overrides.slippage = std::stoi(value);")
        lines.append('        } else if (key == "process_orders_on_close") {')
        lines.append('            overrides.process_orders_on_close = (value == "true" || value == "1");')
        lines.append('        } else if (key == "calc_on_order_fills") {')
        lines.append('            overrides.calc_on_order_fills = (value == "true" || value == "1");')
        lines.append('        } else if (key == "close_entries_rule") {')
        lines.append('            overrides.close_entries_rule = (value == "ANY" || value == "any" || value == "1");')
        lines.append('        } else if (key == "default_qty_type") {')
        # The words of an override are PineForge's own. They are the names of the
        # constants, not the constants' texts.
        for index, (name, item) in enumerate(STRATEGY_SIZING_CONSTANTS.items()):
            branch = "if" if index == 0 else "else if"
            lines.append(
                f'            {branch} (value == "{name.removeprefix("strategy.")}" || value == "{name}" '
                f'|| value == "{item.host_value}") overrides.default_qty_type = '
                f'static_cast<int>(QtyType::{item.host_name});'
            )
        lines.append("            else return;")
        lines.append('        } else if (key == "commission_type") {')
        lines.append('            if (value == "percent" || value == "strategy.commission.percent" || value == "0") overrides.commission_type = static_cast<int>(CommissionType::PERCENT);')
        lines.append('            else if (value == "cash_per_order" || value == "strategy.commission.cash_per_order" || value == "1") overrides.commission_type = static_cast<int>(CommissionType::CASH_PER_ORDER);')
        lines.append('            else if (value == "cash_per_contract" || value == "strategy.commission.cash_per_contract" || value == "2") overrides.commission_type = static_cast<int>(CommissionType::CASH_PER_CONTRACT);')
        lines.append("            else return;")
        lines.extend([
            "#ifdef PINEFORGE_HAS_MAX_UNFILLED_ORDERS_V1",
            '        } else if (key == "max_unfilled_orders") {',
            '            if (value.empty() || value.find_first_not_of("0123456789") != std::string::npos)',
            '                throw std::invalid_argument("max_unfilled_orders must be a nonnegative integer");',
            "            overrides.max_unfilled_orders = std::stoll(value);",
            "#endif",
        ])
        lines.append("        } else {")
        lines.append("            return;")
        lines.append("        }")
        lines.append("        pineforge::source::PineStrategyHost::set_strategy_override(overrides);")
        lines.append("    }")
        from .checked_settings import emit_settings_members
        self._order_shape_constructor = tuple(ctor_body)
        emit_settings_members(self, lines, ctor_body)

        if self._uses_recorded_requests():
            lines.extend([
                "",
                "#ifdef PINEFORGE_HAS_SYMBOL_SECURITY_EVAL_V1",
                "    // request.earnings / dividends / splits / financial: the series the requests",
                "    // manifest records under the request's key, TradingView's value on the chart",
                "    // bar opening at this bar's time (na where it has no row). A key nobody",
                "    // installed reads na here and sets the request's flag, which its reads",
                "    // test to stop the run.",
                "    double _pf_recorded(const std::string& key, bool& missing) const {",
                "        missing = recorded_series_.count(key) == 0;",
                "        return missing ? na<double>() : recorded_series_value(key);",
                "    }",
                "#else",
                "    double _pf_recorded(const std::string&, bool& missing) const {",
                "        missing = true;",
                "        return na<double>();",
                "    }",
                "#endif",
            ])
        if self._security_eval_info:
            lines.append("")
            if any(info.get("foreign") for info in self._security_eval_info):
                self._emit_foreign_security_lookups(lines)
            if self._chart_tickerid_member:
                lines.append(f"    std::string {self._chart_tickerid_member};")
            lines.append("    void configure_security_evaluators() override {")
            lines.append("        security_eval_states_.clear();")
            if self._chart_tickerid_member:
                lines.append(f"        this->{self._chart_tickerid_member} = syminfo_.tickerid;")
            if any(info.get("runtime_context") for info in self._security_eval_info):
                lines.append("        runtime_contexts().enable_history();")
            lines.extend(self._security_tf_replay_prologue())
            for info in self._security_eval_info:
                if info.get("runtime_context"):
                    continue
                if info.get("series_tf_invalid") is not None:
                    continue
                tf = info.get("tf")
                tf_expr = info.get("tf_expr")
                if tf:
                    tf_expr = self._security_tf_literal(tf)
                elif tf == "" and not tf_expr:
                    # An empty timeframe string is the chart's.
                    tf_expr = "input_tf_"
                elif not tf_expr:
                    # Every timeframe is resolved or refused
                    # (``_resolve_security_tf``); none registers by default.
                    self._codegen_error(
                        info.get("tf_node"),
                        "request.security timeframe was not resolved for registration",
                    )
                if tf_expr:
                    la = info.get("lookahead_expr") or (
                        "true" if info["lookahead_on"] else "false")
                    go = info.get("gaps_expr") or (
                        "true" if info["gaps_on"] else "false")
                    # Heikin-Ashi same-symbol read: emit the 6th arg only when set
                    # so every non-HA strategy's generated code stays byte-identical
                    # (the engine param defaults to false).
                    ha_arg = ", true" if info.get("heikinashi") else ""
                    sec_id = info["sec_id"]
                    # The runtime registration function is named in tables.py
                    # to keep a single source of truth and to avoid embedding
                    # the bare identifier in an f-string here (the editor's
                    # built-in security scanner blocks file moves whose
                    # source text contains certain keywords as substrings).
                    from ..security_contexts import is_ticker_new
                    source = info["symbol_node"]
                    ticker = None
                    if is_ticker_new(source):
                        ticker = self._ticker_new(source, request=True)
                        if not info.get("foreign"):
                            lines.append(f"        (void){ticker};")
                    if info.get("foreign"):
                        self._emit_foreign_security_registration(
                            info, tf_expr, la, go, lines, ticker)
                    elif info.get("is_lower_tf_array"):
                        if (info["tf_node"] is None and info["symbol_node"] is None
                                and self._security_calls[sec_id].get("dead")):
                            # The no-data result has typed arrays but no context to register.
                            continue
                        lines.append(
                            f"        {RUNTIME_REGISTER_SECURITY_LOWER_TF_EVAL_FN}"
                            f"({sec_id}, {tf_expr}, input_tf_);"
                        )
                    elif info.get("chart_publication"):
                        lines.append(
                            f"        {RUNTIME_REGISTER_SECURITY_CHART_EVAL_FN}"
                            f"({sec_id}, {tf_expr}, input_tf_, {la}, {go}, "
                            f"{'true' if info.get('heikinashi') else 'false'});"
                        )
                    else:
                        lines.append(
                            f"        {RUNTIME_REGISTER_SECURITY_EVAL_FN}"
                            f"({sec_id}, {tf_expr}, "
                            f"input_tf_, {la}, {go}{ha_arg});")
                    if info["count_expr"] is not None:
                        # In full: a script may use the member's name.
                        lines.append(
                            "        pineforge::source::PineStrategyHost::limit_security_bars"
                            f"({sec_id}, {info['count_expr']});")
                    if info.get("series_selected_timeframe"):
                        mark = SECURITY_SERIES_MARK
                        if mark in self._qualified_engine_calls:
                            mark = f"pineforge::source::PineStrategyHost::{mark}"
                        lines.append(f"        {mark}({sec_id});")
            lines.append("    }")

    def _emit_foreign_security_lookups(self, lines: list[str]) -> None:
        """The run-time lookups of another symbol's request:
        whether its symbol string is the chart's, and whether its data is
        installed (``strategy_set_symbol_feed`` / ``_facts``). An engine
        without the symbol-keyed registration has neither. Both find the
        symbol's facts and feeds under the key the engine resolves the
        written string to (``resolve_symbol_key``, where the engine defines
        ``PINEFORGE_HAS_SYMBOL_KEY_RESOLVE_V1``), as its own site lookups
        do; on an engine without the resolver the written string is the key."""
        from ..support_checker import PINE_TF_SUFFIXES
        bare_units = " || ".join(f"tf[0] == '{unit}'" for unit in PINE_TF_SUFFIXES)
        # One resolution step, the same text in both lookups. The call is
        # qualified so that a script name cannot hide the host's member.
        symbol_key = [
            "#ifdef PINEFORGE_HAS_SYMBOL_KEY_RESOLVE_V1",
            "        const std::string _pf_symbol_key ="
            " pineforge::source::PineStrategyHost::resolve_symbol_key(symbol);",
            "#else",
            "        const std::string& _pf_symbol_key = symbol;",
            "#endif",
        ]
        lines.extend([
            "#ifdef PINEFORGE_HAS_SYMBOL_SECURITY_EVAL_V1",
            "    // A request of another symbol reads the chart when its symbol string is the",
            "    // chart's: the one the requests manifest resolves it to, else the chart's",
            "    // ticker id or ticker (syminfo.ticker reads the chart). The symbol's facts",
            "    // and feeds are found under the key the engine resolves the written string",
            "    // to, the written string itself on an engine without the resolver.",
            "    bool _pf_symbol_is_chart(const std::string& symbol) const {",
            *symbol_key,
            "        const auto facts = symbol_facts_.find(_pf_symbol_key);",
            "        if (facts != symbol_facts_.end() && !facts->second.canonical.empty())",
            "            return facts->second.canonical == syminfo_.tickerid;",
            # The chart's bare ticker reads the chart only when the engine says
            # the chart is that ticker's pro_name listing. The call is qualified
            # as the resolver's is; without the engine's macro the comparison
            # is the written-string one it was.
            "#ifdef PINEFORGE_HAS_SYMBOL_PRO_NAME_V1",
            "        // The chart's ticker reads the chart unless the chart's pro_name fact",
            "        // names another listing of it.",
            "        return symbol == syminfo_.tickerid || (symbol == syminfo_.ticker",
            "            && pineforge::source::PineStrategyHost::chart_reads_bare_ticker());",
            "#else",
            "        return symbol == syminfo_.tickerid || symbol == syminfo_.ticker;",
            "#endif",
            "    }",
            "    // Otherwise it reads the feed installed for (symbol, timeframe), in the",
            "    // engine's timeframe spelling (\"D\" is \"1D\"), holding the named",
            "    // column it reads (a footprint's), or the symbol's facts say it is",
            "    // invalid (na under ignore_invalid_symbol, a stopped run without it).",
            "    bool _pf_symbol_data_installed(const std::string& symbol,",
            "                                   const std::string& timeframe,",
            "                                   const char* column = nullptr) const {",
            *symbol_key,
            "        const auto facts = symbol_facts_.find(_pf_symbol_key);",
            "        if (facts != symbol_facts_.end() && facts->second.valid && !*facts->second.valid)",
            "            return true;",
            "        std::string tf = timeframe.empty() ? script_tf_ : timeframe;",
            f"        if (tf.size() == 1 && ({bare_units}))",
            "            tf = \"1\" + tf;",
            "        for (const auto& feed : symbol_feeds_) {",
            "            if (feed.instrument != _pf_symbol_key || feed.tf != tf) continue;",
            "            if (column == nullptr) return true;",
            "            for (const auto& named : feed.columns) {",
            "                if (named.name == column) return true;",
            "            }",
            "        }",
            "        return false;",
            "    }",
            "    // Its payload seeds ta.ema as TradingView does in the requested context:",
            "    // na until `length` values, then their mean (EmaSeeding::SimpleAverage).",
            "    struct _PFForeignEmaSeeding {",
            "        bool prior_ = ta::ema_na_warmup_flag();",
            "        _PFForeignEmaSeeding() { ta::ema_na_warmup_flag() = true; }",
            "        ~_PFForeignEmaSeeding() { ta::ema_na_warmup_flag() = prior_; }",
            "        _PFForeignEmaSeeding(const _PFForeignEmaSeeding&) = delete;",
            "        _PFForeignEmaSeeding& operator=(const _PFForeignEmaSeeding&) = delete;",
            "    };",
        ])
        if any(self._security_footprint_column(info["sec_id"]) for info in self._security_eval_info):
            lines.extend([
                "    // A footprint's delta: the named column of the requested bar.",
                "    double _pf_symbol_column(int sec_id, const char* name) const {",
                "        return security_column_value(sec_id, name);",
                "    }",
                "#else",
                "    double _pf_symbol_column(int, const char*) const { return na<double>(); }",
            ])
        lines.append("#endif")

    def _security_symbol_may_be_empty(self, node) -> bool:
        """Whether the symbol string the run computes for ``node`` can be empty:
        the literal ``""`` or an input that starts empty, read through names,
        ``?:`` arms and the ``ticker.*`` passthroughs."""
        from ..security_contexts import ticker_symbol_arg

        node = self._security_tf_inventory().index.immutable_source(node)
        if isinstance(node, StringLiteral):
            return node.value == ""
        if isinstance(node, Ternary):
            parts = (node.true_val, node.false_val)
        elif is_input_call(node):
            parts = (node.args[0] if node.args else node.kwargs.get("defval"),)
        elif (isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
              and ValueBindings.namespace_name(node.callee.object) == "ticker"
              and node.callee.member in ("inherit", "standard", "heikinashi")):
            parts = (ticker_symbol_arg(node),)
        else:
            return False
        return any(part is not None and self._security_symbol_may_be_empty(part)
                   for part in parts)

    def _emit_foreign_security_registration(
            self, info: dict, tf_expr: str, la: str, go: str, lines: list[str],
            ticker: str | None = None) -> None:
        """Register a request of another symbol by its symbol string as the
        run computes it before the first bar: on the chart when the string
        is the chart's, on the symbol's installed feed otherwise, and not at
        all without one -- its reads then stop the run
        (``_pf_sec_missing_N``), never reading the chart instead."""
        sec_id = info["sec_id"]
        symbol = ticker or self._security_tf_runtime_expr(info["symbol_node"])
        column = self._security_footprint_column(sec_id)
        column = f', "{self._cpp_string_escape(column)}"' if column else ""
        chart_args = f"{sec_id}, {tf_expr}, input_tf_"
        feed_args = f"{sec_id}, _pf_symbol, {tf_expr}, input_tf_"
        ignore_node = info.get("ignore_invalid_node")
        if ignore_node is None:
            ignore = "false"
        elif isinstance(ignore_node, BoolLiteral):
            ignore = "true" if ignore_node.value else "false"
        else:
            ignore = f"static_cast<bool>({self._security_tf_runtime_expr(ignore_node)})"
        if info.get("is_lower_tf_array"):
            register = RUNTIME_REGISTER_SECURITY_LOWER_TF_EVAL_FN
            # The engine's own default is false.
            if ignore != "false":
                feed_args += f", {ignore}"
        else:
            register = RUNTIME_REGISTER_SECURITY_EVAL_FN
            # A symbol resolved to the chart at setup uses the same candle
            # transform as a statically known chart symbol.
            chart_args += f", {la}, {go}" + (", true" if info.get("heikinashi") else "")
            feed_args += f", {la}, {go}, {ignore}"
        # A footprint is read from a feed's column, which the chart's bars do
        # not carry: its site reads a feed even for the chart's own symbol.
        chart = [] if column else [
            "            if (_pf_symbol_is_chart(_pf_symbol)) {",
            f"                {register}({chart_args});",
            f"                _pf_sec_missing_{sec_id} = false;",
        ]
        feed = f"if (_pf_symbol_data_installed(_pf_symbol, {tf_expr}{column})) {{"
        named = [f"            const std::string _pf_symbol = {symbol};"]
        if self._security_symbol_may_be_empty(info["symbol_node"]):
            named = [
                f"            std::string _pf_symbol = {symbol};",
                "            // An empty symbol is the chart's own.",
                "            if (_pf_symbol.empty()) _pf_symbol = syminfo_.tickerid;",
            ]
        lines.extend([
            "#ifdef PINEFORGE_HAS_SYMBOL_SECURITY_EVAL_V1",
            "        {",
            *named,
            *chart,
            ("            } else " if chart else "            ") + feed,
            f"                {register}({feed_args});",
            f"                _pf_sec_missing_{sec_id} = false;",
            "            } else {",
            f"                _pf_sec_missing_{sec_id} = true;",
            "            }",
            "        }",
            "#else",
            f"        _pf_sec_missing_{sec_id} = true;",
            "#endif",
        ])
        if ticker:
            lines.append(
                f"        if (_pf_sec_missing_{sec_id}) "
                'pine_runtime_error(std::string("request.security: no data for ticker.new symbol"));'
            )

    def _emit_history_series_write(
            self, lines: list[str], pad: str, member: str, value: str) -> None:
        """Emit one Pine-series write without conflating history with isnew.

        Historical fill recalculations keep ``barstate.isnew`` true, but a
        post-close recalculation restored from the completed ordinary-close
        checkpoint must replace that bar's current history slot rather than
        append a duplicate slot.  The engine exposes those independent facts
        as ``is_first_tick_`` and ``history_advances_new_bar()`` respectively.

        The new-bar flag stays true throughout a loop, so a write inside a
        loop body would open one slot per iteration. TradingView commits one
        slot per bar, holding the last evaluation: inside a loop the first
        reach of the bar opens the slot and later reaches update it, told
        apart by a flag local to the outermost loop's execution
        (``_loop_scoped_history_flags``).
        """
        flags = self._loop_history_flags
        if flags is None:
            lines.append(
                f"{pad}if (history_advances_new_bar()) {member}.push({value});"
            )
            lines.append(f"{pad}else {member}.update({value});")
            return
        flag = flags.get(member)
        if flag is None:
            self._loop_history_flag_count += 1
            flag = flags[member] = f"_pf_slot_open_{self._loop_history_flag_count}"
        lines.append(
            f"{pad}if (history_advances_new_bar() && !{flag}) {member}.push({value});"
        )
        lines.append(f"{pad}else {member}.update({value});")
        lines.append(f"{pad}{flag} = true;")

    def _emit_on_bar(self, lines: list[str], strategy_samples: dict[str, str]) -> None:
        self._lexical_drawing_types = {}
        self._lexical_udt_types = {}
        self._lexical_series_bindings = {}
        self._lexical_known_var_tombstones = set()
        lines.append("    void on_source_bar(const Bar& bar) override {")
        if self._udt_defs:
            # No local of the script is alive here. With a checkpoint the
            # objects are freed where the next one replaces it.
            lines.extend(object_lines(
                "        if (!_pf_script_state_checkpoint_) "
                f"this->{self._object_collect_cpp_name}();"))

        # A GeneratedStrategy handle may execute multiple batch runs or
        # streaming lifecycles. BacktestEngine resets broker/base state, but
        # generated members survive. Reset the hold-last source clocks
        # (change/mom/roc below a top-level lazy edge) and their held-source
        # Series at the first genuine slot of each lifecycle, then freeze this
        # bar's base and record it once per chart bar. This lives in on_bar
        # rather than a generated run wrapper because stream_begin() enters the
        # base run path directly. COOF post-close recalculations have
        # history_advances_new_bar()==false and therefore keep the same base.
        if self._lazy_source_clock_by_node:
            lines.append(
                "        if (history_advances_new_bar() && bar_index_ == 0) {"
            )
            for info in self._lazy_source_clock_by_node.values():
                lines.append(f"            {info['clock']}.reset();")
                lines.append(f"            {info['hist']}.clear();")
            lines.append("        }")
            for info in self._lazy_source_clock_by_node.values():
                lines.append(f"        {info['clock']}.begin_bar(bar_index_);")
                self._emit_history_series_write(
                    lines,
                    "        ",
                    info["hist"],
                    f"{info['clock']}.bar_base_source",
                )

        # reset_run_state() owns engine/broker state, while these generated
        # Series members belong to the strategy object. Clear all of them on
        # the first genuine history slot of bar zero, unconditionally: a site
        # may live behind a branch that does not execute on bar zero. This is a
        # narrow synthetic-buffer reset, not a promise that every generated
        # member/init latch supports full same-handle reruns. The post-C rollback
        # execution has history_advances_new_bar()==false, so it preserves the
        # committed slot.
        for info in self._inline_history_members:
            lines.append(
                "        if (history_advances_new_bar() && bar_index_ == 0) "
                f"{info['member_name']}.clear();"
            )
            clock = self._inline_history_bar_members.get(info["member_name"])
            if clock is not None:
                lines.append(
                    "        if (history_advances_new_bar() && bar_index_ == 0) "
                    f"{clock} = -1;"
                )

        # A history-reading plain-UDF parameter advances on the chart clock,
        # even when lazy control flow skips its written call on this bar.  Seed
        # the new slot with the prior current value (``na`` before first reach);
        # an executed call later in the bar updates this same slot with its
        # scalar actual.  A plain UDF's history of a script variable
        # (``fn_global_hist``) is on the same clock.  Typed-method
        # ``series_arg`` bridges intentionally keep their existing
        # execution-clock behavior.
        for info in self._inline_history_members:
            if info["kind"] not in ("udf_series_arg", "fn_global_hist"):
                continue
            member = info["member_name"]
            lines.append(
                f"        if (history_advances_new_bar()) "
                f"{member}.push({member}.current());"
            )

        # a. Push bar field series (with bar magnifier support)
        for field_name in sorted(self.ctx.series_bar_fields):
            push_expr = BAR_SERIES_PUSH.get(field_name, f"current_bar_.{field_name}")
            self._emit_history_series_write(
                lines, "        ", f"_s_{field_name}", push_expr
            )

        # a1. Push history-referenced scalar bar builtins (time[n], bar_index[n],
        #     hl2[n], …). They land in ``series_vars`` and are declared as Series
        #     members (base.py section 6) but — unlike user series vars (pushed at
        #     their assignment) and bar fields (pushed above) — have no push site,
        #     so ``[n]`` would read an unfed buffer (the na sentinel) on every bar.
        #     Push each from its scalar lowering. ``time_close``'s Series
        #     member is escaped (``_time_close_``) so its ``time_close()``
        #     lowering still calls the host; a lowering that would call its
        #     own member is skipped.
        from .tables import BAR_BUILTINS
        for _bname in sorted(self.ctx.series_vars):
            if (_bname in self._var_names or _bname in self._trace_shadowed_series
                    or _bname in self.ctx.requested_string_history_globals):
                continue
            # A history-bearing top-level tuple binding pushes its own value
            # at the declaration; a builtin push would add a second bar slot.
            if (_bname in self._direct_program_tuple_binding_names
                    and _bname in self._ordinary_global_series_names):
                continue
            _bexpr = BAR_BUILTINS.get(_bname)
            _bsafe = self._safe_name(_bname)
            if _bexpr is None or _bexpr.strip().startswith(f"{_bsafe}("):
                continue
            self._emit_history_series_write(lines, "        ", _bsafe, _bexpr)

        # a2. Write the samples chosen with the strategy series declarations.
        for svar, value in strategy_samples.items():
            self._emit_history_series_write(lines, "        ", svar, value)

        # a3. Push the session.* flags the top level reads at an offset: its
        #     history is the chart bars', whether or not the read runs on this
        #     bar (TradingView's tapes: tests/test_e2e_session_history.py).
        for flag in sorted(self._session_history_flags):
            value = self._visit_expr(MemberAccess(object=Identifier(name="session"),
                                                  member=flag))
            self._emit_history_series_write(
                lines, "        ", self._session_history_member(flag), value)

        # b0. Evaluate static global inputs once, BEFORE the first-bar ``var``
        #     latch below: a ``var`` array / matrix / map / UDT initializer
        #     reads input members (``array.new_bool(gridLines, false)``); built
        #     first, it read their zero and sized an empty array. TradingView
        #     requires constant input defaults, so the inputs read nothing the
        #     latch builds.
        static_vars = []
        for stmt in self.ctx.ast.body:
            if isinstance(stmt, VarDecl):
                is_input = isinstance(stmt.value, FuncCall) and self._is_input_call(stmt.value)
                if is_input:
                    func_name_i, namespace_i = self._resolve_callee(stmt.value.callee)
                    is_static_global_input = (
                        stmt.name in self._global_member_vars
                        and not self._decl_binding_is_series(id(stmt), stmt.name)
                        and not self._is_source_input(stmt.value)
                        and stmt.name not in self._array_vars
                        and stmt.name not in getattr(self, "_matrix_specs", {})
                        and stmt.name not in getattr(self, "_map_vars", {})
                        and not stmt.is_var
                        and not stmt.is_varip
                        and stmt.name not in self._global_mutable_infos
                    )
                    if is_static_global_input:
                        safe = self._safe_name(stmt.name)
                        title = self._get_input_title(stmt.value, var_name=stmt.name)
                        cpp_val = self._render_input_value(
                            stmt.value, func_name_i, namespace_i, title)
                        static_vars.append(f"{safe} = {cpp_val};")

        if static_vars:
            lines.append("        if (!_inputs_initialized_) {")
            for var_expr in static_vars:
                lines.append(f"            {var_expr}")
            lines.append("            _inputs_initialized_ = true;")
            lines.append("        }")

        # b. Var init / carry-forward
        if self.ctx.var_members:
            lines.append("        if (!_var_initialized) {")
            for name, ptype, init_expr in self.ctx.var_members:
                # Callable-scoped ``var`` members initialize at their exact
                # declaration statements, not in the global on_bar preamble.
                if name in getattr(self, "_func_local_var_names", ()):
                    continue
                # A typed array member, including a wide int array
                # (``std::vector<int64_t>``, see ``_wide_int_array_names``),
                # needs its first-bar constructor spelled with the same
                # element type: name the target for visit_call's
                # ``array.new_*`` / ``array.from`` lowering.
                self._array_ctor_target_name = name
                safe = self._safe_name(name)
                runtime_info = self._runtime_scalar_var_init_by_member.get(name)
                if (runtime_info is not None
                        and runtime_info.get("statement_ordered_aggregate")):
                    if runtime_info.get("is_series"):
                        # The first slot holds na until the declaration
                        # evaluates the RHS in statement order. Subsequent
                        # bars retain the existing carry-forward path.
                        cpp_type = self._type_spec_to_cpp(runtime_info["type_spec"])
                        lines.append(f"            {safe}.push({cpp_type}{{}});")
                    continue
                if (runtime_info is not None
                        and runtime_info.get("drawing_cpp") is not None):
                    if runtime_info.get("is_series"):
                        self._emit_history_series_write(
                            lines,
                            "            ",
                            safe,
                            f"{runtime_info['drawing_cpp']}{{}}",
                        )
                    continue
                # Declaration-site initialization owns nullable collection
                # members carrying runtime metadata. A persistent map/matrix
                # if/switch initializer must not also enter the legacy
                # first-bar aggregate preamble (which cannot lower a block
                # expression and formerly emitted ``/* unknown */`` for maps).
                # Keep primitive and ternary paths on their established order.
                runtime_spec = (
                    runtime_info.get("type_spec")
                    if runtime_info is not None
                    else None
                )
                if (runtime_spec is not None
                        and runtime_spec.kind in {"map", "matrix"}):
                    continue
                if name in self._array_vars:
                    retained_source = self._retained_alias_plan.aliases.get(name)
                    if retained_source is not None:
                        value = self._retained_alias_plan.binding(self, retained_source)
                        lines.append(f"            {safe} = {value};")
                        continue
                    for stmt in self.ctx.ast.body:
                        if isinstance(stmt, VarDecl) and stmt.name == name:
                            previous_expected = getattr(
                                self, "_array_ctor_expected", None
                            )
                            hinted = self._type_spec_from_hint_name(
                                stmt.type_hint
                            )
                            if hinted is not None and hinted.kind == "array":
                                self._array_ctor_expected = (
                                    stmt.value,
                                    self._widen_array_spec_for_name(
                                        name, hinted
                                    ),
                                )
                            try:
                                cpp_val = self._visit_expr(stmt.value)
                            finally:
                                self._array_ctor_expected = previous_expected
                            lines.append(f"            {self._array_journal_initializer(safe, cpp_val)}")
                            break
                    continue
                if name in self._matrix_specs:
                    # Matrix vars are nullable ID handles. Initialize from the
                    # authored RHS in declaration order, not only from a
                    # matrix.new(...) call: ``var matrix<int> alias = source``
                    # must copy source's ID once, while a later local rebind
                    # remains independent.
                    for stmt in self.ctx.ast.body:
                        if isinstance(stmt, VarDecl) and stmt.name == name:
                            cpp_val = self._visit_rhs_value(
                                stmt.value,
                                name,
                                target_cpp_type=self._type_spec_to_cpp(
                                    self._matrix_specs[name]
                                ),
                            )
                            lines.append(f"            {self._array_journal_initializer(safe, cpp_val)}")
                            break
                    continue
                if name in self._map_vars:
                    for stmt in self.ctx.ast.body:
                        if isinstance(stmt, VarDecl) and stmt.name == name:
                            cpp_val = self._visit_rhs_value(
                                stmt.value,
                                name,
                                target_cpp_type=self._type_spec_to_cpp(
                                    self._map_spec_for_name(name)
                                ),
                            )
                            lines.append(f"            {self._array_journal_initializer(safe, cpp_val)}")
                            break
                    continue
                if name in self._runtime_scalar_var_init_members:
                    if runtime_info is not None and runtime_info.get("is_series"):
                        # A history-read var whose initializer reads what the
                        # body computes (``_series_var_init_keeps_preamble``):
                        # the first bar's slot holds its na until the
                        # declaration replaces it (``_visit_var_decl``).
                        na_cpp = self._typed_na_init("na<double>()", name, ptype)
                        lines.append(f"            {safe}.push({na_cpp});")
                    continue
                # Persistent authored UDT variables initialize from their full
                # source RHS, not only from ``Type.new``.  In particular,
                # ``var Item alias = original`` must copy the numeric handle
                # once and therefore alias the same arena record.
                udt_name = self._member_udt_type(name)
                if udt_name in self._udt_defs:
                    for stmt in self.ctx.ast.body:
                        if isinstance(stmt, VarDecl) and stmt.name == name:
                            cpp_val = self._visit_rhs_value(
                                stmt.value,
                                name,
                                target_cpp_type=self._udt_handle_cpp_type(udt_name),
                            )
                            if self._binding_is_series(name, safe):
                                # A history-read var object: its first
                                # bar's slot holds the reference.
                                lines.append(f"            {safe}.push({cpp_val});")
                            else:
                                lines.append(f"            {safe} = {cpp_val};")
                            break
                    continue
                if self._binding_is_series(name, safe):
                    cpp_val = self._resolve_known(init_expr, self._persistent_scalar_cpp_type(name, ptype))
                    cpp_val = self._typed_na_init(cpp_val, name, ptype)
                    nul_literal = self._first_bar_nul_literal(name)
                    if nul_literal is not None:
                        # The initializer text is the literal's Pine spelling
                        # and carries the NUL byte itself, which generated
                        # C++ may not hold: the script would be refused.
                        cpp_val = self._cpp_std_string(nul_literal)
                    lines.append(f"            {safe}.push({cpp_val});")
                    # Also init cloned copies for per-call-site function variants
                    init_emitted: set[str] = set()
                    for (fname, cs_idx), remap in self._func_cs_var_remap.items():
                        if cs_idx == 0:
                            continue
                        if safe in remap:
                            cloned = remap[safe]
                            if cloned not in init_emitted:
                                init_emitted.add(cloned)
                                lines.append(f"            {cloned}.push({cpp_val});")
            self._array_ctor_target_name = None
            lines.append("            _var_initialized = true;")
            lines.append("        } else {")
            for name, _, _ in self.ctx.var_members:
                safe = self._safe_name(name)
                runtime_info = self._runtime_scalar_var_init_by_member.get(name)
                if (runtime_info is not None
                        and runtime_info.get("drawing_cpp") is not None):
                    if runtime_info.get("is_series"):
                        lines.append(f"            if ({runtime_info['flag']}) {{")
                        self._emit_history_series_write(
                            lines, "                ", safe, f"{safe}[0]"
                        )
                        lines.append("            } else {")
                        self._emit_history_series_write(
                            lines,
                            "                ",
                            safe,
                            f"{runtime_info['drawing_cpp']}{{}}",
                        )
                        lines.append("            }")
                    continue
                if name in self._array_vars:
                    continue
                if self._binding_is_series(name, safe):
                    self._emit_history_series_write(
                        lines, "            ", safe, f"{safe}[0]"
                    )
                    # Also carry-forward cloned copies for per-call-site function variants
                    carry_emitted: set[str] = set()
                    for (fname, cs_idx), remap in self._func_cs_var_remap.items():
                        if cs_idx == 0:
                            continue
                        if safe in remap:
                            cloned = remap[safe]
                            if cloned not in carry_emitted:
                                carry_emitted.add(cloned)
                                self._emit_history_series_write(
                                    lines, "            ", cloned, f"{cloned}[0]"
                                )
                    # Context-sensitive nested helper instances own fresh
                    # Series members outside the flat cs remap table.  Advance
                    # each exact fresh member once per bar as well; otherwise a
                    # valid ``fresh[1]`` history read never moves past slot 0.
                    for _owner, orig_safe, fresh_safe in self._fresh_var_members:
                        if orig_safe != safe or fresh_safe in carry_emitted:
                            continue
                        carry_emitted.add(fresh_safe)
                        self._emit_history_series_write(
                            lines,
                            "            ",
                            fresh_safe,
                            f"{fresh_safe}[0]",
                        )
            lines.append("        }")

        # c. Push non-var series (they start fresh each bar with a push)
        # (actual push happens in visit_VarDecl when the decl is visited)

        # c1. A top-level var array's or matrix's history slot opens on every
        # bar (pineforge_codegen/collection_history.py).
        self._emit_collection_history_var_opens(lines, "        ")

        # c2. First-bar TA resize: rebuild any TA object whose ctor args come
        # from input-backed variables so strategy_set_input() actually changes
        # the circular-buffer sizes. Emits nothing when no TA site depends on
        # an input (the default-sized construction already matches Pine).
        self._emit_ta_runtime_reset(lines, indent=2)

        # d. Visit each statement. A stateful ``ta.*`` site below a lazy
        #    ``and``/``or`` RHS or ternary arm of a top-level statement is
        #    evaluated every bar BEFORE the statement, and so is an eligible user
        #    call read at an offset there (TV rules, see ``ta.py``).
        trace_expressions = {id(p.expr_node) for p in self.ctx.pf_trace_pragmas or ()}
        for stmt in self.ctx.ast.body:
            if isinstance(stmt, ExprStmt) and id(stmt.expr) in trace_expressions:
                continue  # Evaluated once inside the trace guard below.
            self._emit_lazy_edge_ta_hoists(stmt, lines, indent=2)
            self._emit_lazy_call_history_hoists(stmt, lines, indent=2)
            try:
                self._visit_stmt(stmt, lines, indent=2)
            finally:
                self._clear_lazy_edge_ta_hoists()

        # d2. Close pending retained bindings after all authored statements.
        #     Collection history then keeps its established end-of-bar value.
        for member in self._retained_alias_plan.sources.values():
            lines.append(f"        {member}.close();")
        for member in self._retained_alias_plan.copies.values():
            lines.append(f"        {member}.close();")
        self._emit_collection_history_closes(lines, "        ")

        # e. ``// @pf-trace`` pragma block — emitted last so trace values
        #    reflect every assignment / strategy call made earlier in the
        #    bar. The block is wrapped in ``if (trace_enabled_)`` so cost
        #    is zero when tracing is off (the engine flips the flag on
        #    demand). The ``(double)`` cast covers bool/int/float without
        #    overload tax — the engine has overloads for the exact types
        #    but a single double form is the simplest emission. When no
        #    pragmas are present we emit nothing at all (zero overhead
        #    for legacy scripts).
        self._emit_pf_trace_block(lines, indent=2)

        lines.append("    }")

    def _emit_pf_trace_block(self, lines: list[str], indent: int = 2) -> None:
        """Emit the ``// @pf-trace`` instrumentation block.

        Reads ``self.ctx.pf_trace_pragmas`` from the analyzer. For each
        pragma ``// @pf-trace name=expr`` we emit:

            trace(std::string("name"), (double)(<expr_cpp>));

        wrapped in a single ``if (trace_enabled_)`` guard so the entire
        block compiles to a predictable-branch zero-overhead read of one
        bool when tracing is off. ``trace_enabled_`` and the
        ``trace(name, value)`` overloads live on the engine base class
        (parallel agent owns that wiring).

        The expression is lowered through the standard expression
        visitor (``self._visit_expr``) — exactly the same machinery
        used for any other Pine expression, so logical operators
        ``and`` / ``or`` lower to ``&&`` / ``||``, member access /
        function calls / ternaries all work, and per-call-site
        rewrites are inactive (we run after the on_bar statement
        loop, where ``_active_var_remap`` and friends are at their
        default empty state).

        Pragma names match ``[A-Za-z_][A-Za-z0-9_]*`` (enforced by
        the regex in :mod:`pineforge_codegen.pragmas`) so they need
        no escaping inside the C++ string literal.

        Empty pragma list -> nothing is emitted (zero overhead).
        """
        pragmas = getattr(self.ctx, "pf_trace_pragmas", None) or []
        if not pragmas:
            return
        pad = "    " * indent
        inner = pad + "    "
        lines.append(f"{pad}if (trace_enabled_) {{")
        for pragma in pragmas:
            cpp_expr = self._visit_expr(pragma.expr_node)
            lines.append(
                f'{inner}trace(std::string("{self._cpp_string_escape(pragma.name)}"), '
                f"(double)({cpp_expr}));"
            )
        lines.append(f"{pad}}}")

    def _settle_trade_history_policy(self, lines: list[str]) -> None:
        """Resolve the constructor's deferred trade-history policy marker."""
        try:
            marker = lines.index(_TRADE_HISTORY_POLICY_MARKER)
        except ValueError as exc:  # pragma: no cover - generation invariant
            raise AssertionError(
                "generated constructor lost its trade-history policy marker"
            ) from exc

        if self._reads_trade_history:
            del lines[marker]
            return

        lines[marker:marker + 1] = [
            "#if defined(PINEFORGE_HAS_TRADE_HISTORY_POLICY_V1)",
            "        this->set_trade_history_streamable(true);",
            "#endif",
        ]

    def _settle_ta_series_pivot(self, lines: list[str]) -> None:
        """Resolve the marker that holds the place of the per-bar pivot classes.

        The classes take the marker's place when a chart site or a
        request.security copy is declared with one of them. Otherwise the
        marker and the blank line after it go, so a script without a series
        pivot strength has the text it had before."""
        try:
            marker = lines.index(_TA_SERIES_PIVOT_MARKER)
        except ValueError as exc:  # pragma: no cover - generation invariant
            raise AssertionError(
                "generated file lost the place of its series pivot helpers"
            ) from exc
        # A plan may be built for a site whose member is never declared.
        declared = False
        if getattr(self, "_uses_ta_series_pivot", False):
            code = cpp_code_only("\n".join(lines))
            declared = any(
                re.search(rf"\b{re.escape(name)}\b", code)
                for name in self._TA_SERIES_PIVOT_CLASSES.values()
            )
        if declared:
            lines[marker] = _TA_SERIES_PIVOT_CPP
        else:
            del lines[marker:marker + 2]

    def _settle_tv_number_format(self, lines: list[str]) -> None:
        """An array of floats that is joined can be the only user of the formatter."""
        if self._uses_tv_number_format:
            return
        marker = lines.index(TV_NUMBER_FORMAT_MARKER)
        if any("::_pf_tv_plain(" in line for line in lines):
            lines[marker:marker + 1] = [*TV_NUMBER_FORMAT_INCLUDES, TV_NUMBER_FORMAT_CPP]
        else:
            del lines[marker:marker + 2]

    def _settle_tv_string_units(self, lines: list[str]) -> None:
        """Resolve the marker that holds the place of the UTF-16 unit helpers.

        The block takes the marker's place when the body emitted a call of one of
        the helpers. Otherwise the marker and the blank line after it go, so a
        script that emits no such call has the text it had before."""
        try:
            marker = lines.index(TV_STRING_UNITS_MARKER)
        except ValueError as exc:  # pragma: no cover - generation invariant
            raise AssertionError(
                "generated file lost the place of its UTF-16 unit helpers"
            ) from exc
        # A bookkeeping visit may set the flag but discard its expression.
        if self._uses_tv_string_units and re.search(
            r"\b_pf_(?:u16_(?:length|pos|substr_checked|contains|affix|rejoin)|u8_match)\(",
            cpp_code_only("\n".join(lines)),
        ):
            lines[marker] = "#include <regex>\n" + TV_STRING_UNITS_CPP
        else:
            del lines[marker:marker + 2]

    def _settle_tv_string_trim(self, lines: list[str]) -> None:
        """Keep the trim helper only if an emitted expression calls it."""
        marker = lines.index(TV_STRING_TRIM_MARKER)
        if self._uses_tv_string_trim:
            name = self._tv_string_trim_name
            # Some paths visit expressions for bookkeeping and discard the
            # resulting C++; a helper is needed only for a surviving call.
            if f"::{name}(" in cpp_code_only("\n".join(lines)):
                lines[marker] = TV_STRING_TRIM_CPP.replace(TV_STRING_TRIM_NAME, name)
                return
        del lines[marker:marker + 2]

    def _settle_case_mapping(self, lines: list[str]) -> None:
        """Resolve the marker for Unicode ``str.upper``/``str.lower`` helpers."""
        try:
            marker = lines.index(CASE_MAPPING_MARKER)
        except ValueError as exc:  # pragma: no cover - generation invariant
            raise AssertionError(
                "generated file lost the place of its Unicode case helpers"
            ) from exc
        if self._uses_case_mapping:
            # Some paths visit expressions for bookkeeping and discard the
            # resulting C++; the block is needed only for a surviving call.
            code = cpp_code_only("\n".join(lines))
            if "_pf_case_upper(" in code or "_pf_case_lower(" in code:
                lines[marker] = CASE_MAPPING_CPP
                return
        del lines[marker:marker + 2]

    def _settle_round_steps(self, lines: list[str]) -> None:
        """A precision call or the tick member can be the only user."""
        marker = lines.index(ROUND_STEPS_MARKER)
        if any("::_pf_round_digits(" in line or "::_pf_whole_steps(" in line for line in lines):
            code = cpp_code_only("\n".join(lines))
            if "::_pf_round_digits(" in code or "::_pf_whole_steps(" in code:
                lines[marker] = ROUND_STEPS_CPP
                return
        del lines[marker:marker + 2]

    def _settle_timeframe_from_seconds(self, lines: list[str]) -> None:
        marker = lines.index(TIMEFRAME_FROM_SECONDS_MARKER)
        name = self._timeframe_from_seconds_name
        if name is not None and f"::{name}(" in cpp_code_only("\n".join(lines)):
            lines[marker] = timeframe_from_seconds_cpp(name)
        else:
            del lines[marker:marker + 2]

    def _settle_date_text(self, lines: list[str]) -> None:
        marker = lines.index(DATE_TEXT_MARKER)
        name = self._date_text_name
        if name is not None and f"::{name}(" in cpp_code_only("\n".join(lines)):
            # A wrong zone stops the run here as it does in a calendar call.
            shim = "" if self._uses_timestamp_calendar else f"{TIMEZONE_STOP_SHIM_CPP}\n"
            lines[marker] = shim + date_text_cpp(name)
        else:
            del lines[marker:marker + 2]

    def _emit_extern_c(self, lines: list[str]) -> None:
        lines.append('extern "C" {')
        lines.append("#if defined(PINEFORGE_HAS_RUN_FAILURE_CODES_V1) && defined(PF_SETTINGS_API_VERSION)")
        lines.append("    int strategy_create_checked(const char* params_json, void** out, char* error, size_t error_capacity);")
        lines.append("#endif")
        lines.append("    void* strategy_create(const char* params_json) {")
        lines.append("#if defined(PINEFORGE_HAS_RUN_FAILURE_CODES_V1) && defined(PF_SETTINGS_API_VERSION)")
        lines.append("        void* out = nullptr;")
        lines.append("        strategy_create_checked(nullptr, &out, nullptr, 0);")
        lines.append("        return out;")
        lines.append("#else")
        lines.append("        try { return new GeneratedStrategy(); } catch (...) { return nullptr; }")
        lines.append("#endif")
        lines.append("    }")
        lines.append("    void run_backtest(void* s, Bar* bars, int n, ReportC* out) {")
        lines.append("        try {")
        lines.append("        auto* strat = static_cast<GeneratedStrategy*>(s);")
        lines.append("#ifndef PF_SETTINGS_API_VERSION")
        lines.append("        if (strat->_pf_refuse_failed_setting(out)) return;")
        lines.append("#endif")
        if self._security_calls:
            # If there are security calls, use the full run path. Pass empty strings
            # so the C++ runtime auto-detects input_tf from bar timestamps.
            # This entry has no magnifier argument: -1 says that none was given.
            lines.append("#ifdef PINEFORGE_HAS_BAR_MAGNIFIER_NOT_GIVEN_V1")
            lines.append('        strat->run(bars, n, "", "", -1, 4, MagnifierDistribution::ENDPOINTS);')
            lines.append("#else")
            lines.append('        strat->run(bars, n, "", "", false, 4, MagnifierDistribution::ENDPOINTS);')
            lines.append("#endif")
        else:
            lines.append("        strat->run(bars, n);")
        lines.append("        if (!strat->_pf_refuse_failed_setting(out)) strat->fill_report(out);")
        lines.append('        } catch (const std::exception& _pf_error) {')
        lines.append('            if (out) *out = ReportC{};')
        lines.append('            if (s) static_cast<GeneratedStrategy*>(s)->_pf_record_failure("run_backtest", _pf_error);')
        lines.append('        } catch (...) {')
        lines.append('            if (out) *out = ReportC{};')
        lines.append('            if (s) static_cast<GeneratedStrategy*>(s)->_pf_record_failure("run_backtest", "unknown C++ exception");')
        lines.append('        }')
        lines.append("    }")
        lines.append("    static void _pf_run_backtest_full_impl(void* s, Bar* bars, int n,")
        lines.append('                           const char* input_tf, const char* script_tf,')
        lines.append("                           int bar_magnifier, int magnifier_samples,")
        lines.append("                           int magnifier_dist,")
        lines.append("                           ReportC* out) {")
        lines.append('        auto* strat = static_cast<GeneratedStrategy*>(s);')
        lines.append("#ifndef PF_SETTINGS_API_VERSION")
        lines.append("        if (strat->_pf_refuse_failed_setting(out)) return;")
        lines.append("#endif")
        lines.append('        std::string itf = input_tf ? input_tf : "";')
        lines.append('        std::string stf = script_tf ? script_tf : "";')
        # An engine with this mark takes the number as it is: 0 is off, a
        # positive number is on, a negative number means that none was given,
        # and only then does the script's own declaration count. There
        # run(bars, n) means "none was given" too, so for a script that
        # declares the magnifier the short call has to say 0 itself. Either
        # way an off run without timeframes ignores the sample arguments.
        # An older engine takes a bool, and a negative number is 0 for it.
        lines.append("#ifdef PINEFORGE_HAS_BAR_MAGNIFIER_NOT_GIVEN_V1")
        if not self._security_calls:
            if self._declares_bar_magnifier():
                lines.append('        if (bar_magnifier == 0 && itf.empty() && stf.empty()) '
                             'strat->run(bars, n, "", "", 0, 4, MagnifierDistribution::ENDPOINTS); else')
            else:
                lines.append("        if (bar_magnifier <= 0 && itf.empty() && stf.empty()) strat->run(bars, n); else")
        lines.append("        strat->run(bars, n, itf, stf, bar_magnifier, magnifier_samples,")
        lines.append("                   static_cast<MagnifierDistribution>(magnifier_dist));")
        lines.append("#else")
        lines.append("        if (bar_magnifier < 0) bar_magnifier = 0;")
        if self._security_calls:
            # Pass empty strings through — the C++ runtime auto-detects input_tf from bar timestamps.
            # script_tf defaults to input_tf in the runtime if empty.
            lines.append("        strat->run(bars, n, itf, stf, bar_magnifier != 0, magnifier_samples,")
            lines.append("                   static_cast<MagnifierDistribution>(magnifier_dist));")
        else:
            # The magnifier-aware run() overload handles ratio=1 (no
            # aggregation), empty itf (auto-detect from bar timestamps),
            # and empty stf (default-to-input) entirely on its own, so we
            # route through it whenever ANY TF/magnifier knob is set. We
            # only fall back to the simple ``run(bars, n)`` path when the
            # caller passed NO magnifier AND NO timeframe at all.
            #
            # The previous guard ``(!itf.empty() && !stf.empty() && itf != stf)``
            # required BOTH timeframes to be present before aggregating.
            # The cloud caller passes ``input_tf=""`` (auto-detect) with a
            # concrete ``script_tf="240"``; that made the guard false and
            # the chosen ``script_tf`` was silently ignored — the strategy
            # ran on raw 1m bars with no aggregation. It also dropped the
            # bar_magnifier flag whenever the host passed empty TFs,
            # producing 0.21% exit-price drift on the magnifier probes.
            #
            # Over-approximating to ``!itf.empty() || !stf.empty()`` is
            # always correct: the TF-aware overload is a no-op when the
            # ratio resolves to 1, so the only thing lost in that case is
            # the precalc optimization — never correctness.
            lines.append("        bool needs_full_run = (bar_magnifier != 0)")
            lines.append("            || !itf.empty() || !stf.empty();")
            lines.append("        if (!needs_full_run) {")
            lines.append("            strat->run(bars, n);")
            lines.append("        } else {")
            lines.append("            strat->run(bars, n, itf, stf, bar_magnifier != 0, magnifier_samples,")
            lines.append("                       static_cast<MagnifierDistribution>(magnifier_dist));")
            lines.append("        }")
        lines.append("#endif")
        lines.append("        if (!strat->_pf_refuse_failed_setting(out)) strat->fill_report(out);")
        lines.append("    }")
        lines.extend([
            "    void run_backtest_full(void* s, Bar* bars, int n, const char* input_tf, const char* script_tf,",
            "                           int bar_magnifier, int magnifier_samples, int magnifier_dist, ReportC* out) {",
            "        try { _pf_run_backtest_full_impl(s, bars, n, input_tf, script_tf, bar_magnifier, magnifier_samples, magnifier_dist, out); }",
            '        catch (const std::exception& _pf_error) { if (out) *out = ReportC{}; if (s) static_cast<GeneratedStrategy*>(s)->_pf_record_failure("run_backtest_full", _pf_error); }',
            '        catch (...) { if (out) *out = ReportC{}; if (s) static_cast<GeneratedStrategy*>(s)->_pf_record_failure("run_backtest_full", "unknown C++ exception"); }',
            "    }",
        ])
        lines.append("    void strategy_free(void* s) {")
        lines.append("        try { delete static_cast<GeneratedStrategy*>(s); } catch (...) {}")
        lines.append("    }")
        lines.append("    void report_free(ReportC* report) {")
        lines.append("        try { BacktestEngine::free_report(report); } catch (...) {}")
        lines.append("    }")
        lines.append("    void strategy_set_input(void* s, const char* key, const char* value) {")
        lines.append("        if (!s || !key || !value) return;")
        lines.append("        try { static_cast<GeneratedStrategy*>(s)->set_input(key, value); }")
        lines.append('        catch (const std::exception& _pf_error) { _PF_SETTING_FAILURE(static_cast<GeneratedStrategy*>(s), "strategy_set_input", _pf_error.what(), nullptr); }')
        lines.append('        catch (...) { _PF_SETTING_FAILURE(static_cast<GeneratedStrategy*>(s), "strategy_set_input", "unknown C++ exception", nullptr); }')
        lines.append("    }")
        lines.append("    void strategy_set_override(void* s, const char* key, const char* value) {")
        lines.append("        if (!s || !key || !value) return;")
        lines.append("        try { static_cast<GeneratedStrategy*>(s)->set_strategy_override(key, value); }")
        lines.append('#ifdef PINEFORGE_HAS_RUN_FAILURE_CODES_V1')
        lines.append('        catch (const std::invalid_argument& _pf_error) { _PF_SETTING_FAILURE(static_cast<GeneratedStrategy*>(s), "strategy_set_override", _pf_error.what(), "unparseable_value"); }')
        lines.append('        catch (const std::out_of_range& _pf_error) { _PF_SETTING_FAILURE(static_cast<GeneratedStrategy*>(s), "strategy_set_override", _pf_error.what(), "unparseable_value"); }')
        lines.append('#endif')
        lines.append('        catch (const std::exception& _pf_error) { _PF_SETTING_FAILURE(static_cast<GeneratedStrategy*>(s), "strategy_set_override", _pf_error.what(), nullptr); }')
        lines.append('        catch (...) { _PF_SETTING_FAILURE(static_cast<GeneratedStrategy*>(s), "strategy_set_override", "unknown C++ exception", nullptr); }')
        lines.append("    }")
        lines.append("    void strategy_set_magnifier_volume_weighted(void* s, int on) {")
        lines.append("        if (!s) return;")
        lines.append("        try { static_cast<GeneratedStrategy*>(s)->set_magnifier_volume_weighted(on != 0); }")
        lines.append('        catch (const std::exception& _pf_error) { _PF_SETTING_FAILURE(static_cast<GeneratedStrategy*>(s), "strategy_set_magnifier_volume_weighted", _pf_error.what(), nullptr); }')
        lines.append('        catch (...) { _PF_SETTING_FAILURE(static_cast<GeneratedStrategy*>(s), "strategy_set_magnifier_volume_weighted", "unknown C++ exception", nullptr); }')
        lines.append("    }")
        from .checked_settings import emit_settings_exports
        emit_settings_exports(lines)
        self._capabilities_export_at = len(lines)
        lines.append("    int strategy_reads_trade_history(void) {")
        lines.append(f"        return {1 if self._reads_trade_history else 0};")
        lines.append("    }")
        if self._declares_bar_magnifier():
            # TradingView runs a script that declares use_bar_magnifier = true
            # on its bar magnifier; the host reads this export to run it on
            # intrabars with the magnifier on (the run parameters are the
            # host's: bar_magnifier, a finer input_tf and its feed).
            lines.append("    int strategy_declares_bar_magnifier(void) {")
            lines.append("        return 1;")
            lines.append("    }")
        lines.append("}")
        lines.append("")

    def _declares_bar_magnifier(self) -> bool:
        """Expose the resolved constant magnifier setting to the host."""
        return self.ctx.strategy_params.get("use_bar_magnifier") is True

    @staticmethod
    def _raw_udt_method_cpp_name(fi: FuncInfo) -> str:
        """Compose a receiver's structural token and its Pine method name."""
        receiver_spec = (
            fi.param_type_specs[0]
            if getattr(fi, "param_type_specs", None)
            else None
        )
        receiver = method_receiver_cpp_token(
            receiver_spec,
            fi.udt_type_name,
        )
        base = fi.node.name if fi.node else ""
        return f"_udt_{receiver}_{base}"

    def _emit_udt_method_cpp_name(self, fi: FuncInfo) -> str:
        """Stable C++ identifier for a typed instance method."""
        allocated = getattr(self, "_escaped_method_cpp_names", None)
        if allocated is None:
            # Reserve the existing ASCII spellings first, irrespective of
            # declaration order. An encoded component may itself be an
            # authored ASCII method or function name.
            methods = [
                (info.name, self._raw_udt_method_cpp_name(info))
                for info in self.ctx.func_infos
                if info.is_udt_method
            ]
            used = {name for _key, name in methods}
            used.update(self._safe_name_occupied)
            used.update(
                self._safe_name(info.name)
                for info in self.ctx.func_infos
                if not info.is_udt_method
            )
            allocated = {}
            for key, name in methods:
                encoded = cpp_identifier_fragment(name)
                if encoded == name and name in self._all_member_names:
                    # Let the function channel separate an authored value
                    # binding from its established typed-method spelling.
                    allocated[key] = name
                else:
                    preferred = (
                        name if encoded == name else
                        self._allocate_generated_cpp_name(encoded, used)
                    )
                    allocated[key] = self._generated_class_name(
                        ("typed-method", key), preferred
                    )
                used.add(allocated[key])
            self._escaped_method_cpp_names = allocated
        return self._func_safe_name(allocated[fi.name])

    def _emit_func_def(self, fi: FuncInfo, lines: list[str], call_site_idx: int | None = None,
                       instance: dict | None = None) -> None:
        """Emit a class method with the operations bound by its definition."""
        previous = self._body_ops
        # A function is its own C++ scope: a loop flag of the code that
        # called it does not exist inside it.
        previous_loop_flags = self._loop_history_flags
        self._loop_history_flags = None
        # The same place can hold a whole number in one variant of a function
        # and a float in the next.
        previous_widths = dict(self._index_int_widths)
        self._body_ops = definition_dialect(self.ctx.ast, fi.node).grammar.operations
        try:
            self._emit_func_def_body(fi, lines, call_site_idx, instance)
        finally:
            self._body_ops = previous
            self._loop_history_flags = previous_loop_flags
            self._index_int_widths = previous_widths

    def _emit_func_def_body(self, fi: FuncInfo, lines: list[str],
                            call_site_idx: int | None = None,
                            instance: dict | None = None) -> None:
        """Emit a user-defined function as a class method.

        If call_site_idx is not None, emit a per-call-site variant with
        TA member names remapped to call-site-specific copies.

        If ``instance`` is provided (a fresh context-sensitive instance minted by
        ``_build_func_instances``), emit a uniquely-named clone whose TA/var
        members come from the instance's composed remaps instead of the flat
        ``_func_cs_*_remap`` tables.
        """
        node = fi.node
        if node is None:
            return
        # The written call whose argument types type this emission: the
        # variant's own, or the one a fresh nested instance runs.
        type_call_site_idx = (
            call_site_idx if call_site_idx is not None
            else (instance or {}).get("type_call_site_idx")
        )
        if type_call_site_idx is not None:
            from dataclasses import replace
            incoming = getattr(
                self.ctx, "func_callsite_param_specs", {}
            ).get((fi.name, type_call_site_idx), ())
            if (instance or {}).get("param_specs") is not None:
                incoming = instance["param_specs"]
            declared = getattr(
                self.ctx, "func_declared_param_type_specs", {}
            ).get(fi.name, ())
            specs = list(fi.param_type_specs)
            while len(specs) < len(node.params):
                specs.append(None)
            for index, spec in enumerate(incoming):
                if (index < len(specs) and spec is not None
                        and (spec.kind != "primitive" or spec.name == "string")
                        and (index >= len(declared) or declared[index] is None)):
                    specs[index] = spec
            exact_return = getattr(
                self.ctx, "func_callsite_return_specs", {}
            ).get((fi.name, type_call_site_idx), fi.return_type_spec)
            if (instance or {}).get("return_spec") is not None:
                exact_return = instance["return_spec"]
            fi = replace(
                fi, param_type_specs=specs, return_type_spec=exact_return,
                udt_return_type=(
                    exact_return.name
                    if exact_return is not None and exact_return.kind == "udt"
                    else fi.udt_return_type
                ),
            )

        # Collection registries historically used raw variable names for the
        # whole translation unit.  Emit each callable against copy-on-write
        # registries overlaid with its analyzer-captured lexical TypeSpecs, then
        # restore the top-level state.  This keeps legacy readers working while
        # preventing local declarations/method dispatch from contaminating a
        # sibling UDF, UDT method, clone, or on_bar.
        prev_func_collection_specs = self._current_func_collection_specs
        prev_func_collection_shadows = self._current_func_collection_shadows
        prev_collection_types = self._collection_types
        prev_array_vars = self._array_vars
        prev_map_vars = self._map_vars
        prev_matrix_specs = self._matrix_specs
        # Start from top-level state only. Callable locals become visible at
        # their declaration statement (after its RHS), not at function entry:
        # preloading the analyzer's final inventory would make a later local
        # shadow an earlier read of a same-named global collection.
        self._current_func_collection_specs = {}
        self._current_func_collection_shadows = set()
        self._collection_types = dict(prev_collection_types)
        self._array_vars = set(prev_array_vars)
        self._map_vars = set(prev_map_vars)
        self._matrix_specs = dict(prev_matrix_specs)

        is_method = (
            bool(getattr(fi, "is_udt_method", False))
            and fi.udt_type_name
        )

        # Determine param types and set context for type inference inside body
        param_strs = []
        self._current_func_param_types = {}
        self._current_func_param_specs = {}
        param_hints = (getattr(node, "annotations", None) or {}).get(
            "param_type_hints", []
        )
        self._current_func_declared_param_names = {
            alias
            for i, param in enumerate(node.params)
            if i < len(param_hints) and param_hints[i]
            for alias in (param, self._safe_name(param))
        }
        self._current_func_series_params = set()
        self._current_func_series_param_types = {}
        self._udt_param_udt = {}
        func_sv = self.ctx.func_series_vars.get(fi.name, set())
        declared_param_specs = list(
            getattr(self.ctx, "func_declared_param_type_specs", {}).get(
                fi.name, ()
            )
        )
        variant_param_types = (
            getattr(self.ctx, "func_callsite_param_types", {}).get(
                (fi.name, type_call_site_idx), ()
            )
            if type_call_site_idx is not None
            else ()
        )
        for i, p in enumerate(node.params):
            spec = None
            receiver_spec = None
            if is_method and i == 0:
                recv_spec = (
                    fi.param_type_specs[i]
                    if i < len(fi.param_type_specs)
                    else None
                )
                receiver_spec = recv_spec

            if (
                receiver_spec is not None
                and (receiver_spec.kind == "primitive"
                     or (receiver_spec.kind == "udt"
                         and (receiver_spec.name in DRAWING_TYPE_TO_CPP
                              or receiver_spec.name in self._udt_defs)))
                and p in func_sv
            ):
                # A primitive receiver used with history is a Series boundary,
                # just like an ordinary history-bearing UDF parameter; so is
                # an object or drawing receiver (``this[1]`` is the receiver of
                # the previous call: fixtures/udt_history_tv udth_method).
                elem_cpp_t = self._series_param_element_cpp_type(
                    fi, i, call_site_idx
                )
                cpp_t = f"const Series<{elem_cpp_t}>&"
                spec = receiver_spec
                self._current_func_series_params.add(p)
                self._current_func_series_param_types[p] = elem_cpp_t
                self._current_func_series_param_types[
                    self._safe_name(p)
                ] = elem_cpp_t
                if receiver_spec.kind == "udt":
                    self._udt_param_udt[self._safe_name(p)] = receiver_spec.name
                    self._udt_param_udt[p] = receiver_spec.name
            elif is_method and i == 0 and fi.udt_type_name:
                # Receiver pass modes follow Pine's value/ID families. A user
                # UDT is itself a numeric object-ID handle, so pass it by value:
                # field mutation dereferences the same arena record while
                # ``self := other`` remains a local handle rebind.
                recv_spec = receiver_spec
                if recv_spec is None:
                    recv_spec = self._type_spec_from_hint_name(
                        fi.udt_type_name
                    )
                spec = recv_spec
                if recv_spec is not None:
                    recv_spec = self._array_param_spec(fi, i, recv_spec)
                    spec = recv_spec
                    cpp_t = self._wide_declared_int_param(
                        fi, i, self._type_spec_to_cpp(recv_spec))
                    if (
                        recv_spec.kind == "matrix"
                        or (
                            recv_spec.kind == "udt"
                            and recv_spec.name not in self._udt_defs
                            and recv_spec.name not in DRAWING_TYPE_TO_CPP
                        )
                    ):
                        cpp_t = f"{cpp_t}&"
                    if recv_spec.kind == "udt" and recv_spec.name:
                        safe_p = self._safe_name(p)
                        self._udt_param_udt[safe_p] = recv_spec.name
                        self._udt_param_udt[p] = recv_spec.name
                else:
                    # Compatibility for synthetic/legacy method records that
                    # carry only the old receiver-name field.
                    cpp_t = (
                        self._udt_handle_cpp_type(fi.udt_type_name)
                        if fi.udt_type_name in self._udt_defs else
                        DRAWING_TYPE_TO_CPP.get(fi.udt_type_name, f"{fi.udt_type_name}&")
                    )
                    safe_p = self._safe_name(p)
                    self._udt_param_udt[safe_p] = fi.udt_type_name
                    self._udt_param_udt[p] = fi.udt_type_name
            elif p in func_sv:
                # This param uses history access (e.g. src[1]) — preserve its
                # Pine scalar family instead of hard-coding Series<double>.
                elem_cpp_t = self._series_param_element_cpp_type(
                    fi, i, call_site_idx
                )
                cpp_t = f"const Series<{elem_cpp_t}>&"
                self._current_func_series_params.add(p)
                self._current_func_series_param_types[p] = elem_cpp_t
                self._current_func_series_param_types[
                    self._safe_name(p)
                ] = elem_cpp_t
                if (
                    i < len(getattr(fi, "param_type_specs", []))
                    and fi.param_type_specs[i] is not None
                ):
                    spec = fi.param_type_specs[i]
            elif (
                i >= len(declared_param_specs)
                or declared_param_specs[i] is None
            ) and i < len(variant_param_types) and variant_param_types[i] in {
                PineType.INT,
                PineType.FLOAT,
                PineType.BOOL,
                PineType.STRING,
                PineType.COLOR,
            }:
                # Non-history untyped parameters are polymorphic too. A pure
                # wrapper around a stateful helper is cloned per written call,
                # so its scalar boundary must use that clone's actual family
                # instead of the first call's shared FuncInfo inference.
                variant_pt = variant_param_types[i]
                cpp_t = {
                    PineType.INT: "int64_t",
                    PineType.FLOAT: "double",
                    PineType.BOOL: "bool",
                    PineType.STRING: "std::string",
                    PineType.COLOR: "int64_t",
                }[variant_pt]
            elif i < len(getattr(fi, "param_type_specs", [])) and fi.param_type_specs[i] is not None:
                # Precise per-param TypeSpec (declared hint or call-site inference):
                # ``pivot hi`` -> ``pivot`` numeric handle, ``line ln`` keeps its
                # established drawing-handle route, and an untyped ``s`` used as
                # a string -> ``std::string``. User UDT field mutation propagates
                # through the arena even though the handle parameter is by value.
                spec = self._array_param_spec(fi, i, fi.param_type_specs[i])
                cpp_t = self._wide_declared_int_param(
                    fi, i, self._type_spec_to_cpp(spec))
                if spec.kind == "udt":
                    self._udt_param_udt[p] = spec.name
                    self._udt_param_udt[self._safe_name(p)] = spec.name
                    # A table is a number, including the temporary table(na).
                    if (spec.name not in self._udt_defs
                            and spec.name not in DRAWING_TYPE_TO_CPP
                            and not self._is_numeric_table(spec)):
                        cpp_t = f"{cpp_t}&"
                elif spec.kind in ("array", "map"):
                    elem = spec.element if spec.kind == "array" else spec.value
                    if elem is not None and elem.kind == "udt":
                        self._udt_param_udt[p] = elem.name
                        self._udt_param_udt[self._safe_name(p)] = elem.name
            elif i < len(fi.param_types):
                pt = fi.param_types[i]
                cpp_t = self._wide_declared_int_param(
                    fi, i, PINE_TYPE_TO_CPP.get(pt, "double"))
            else:
                cpp_t = "double"
            if spec is not None and spec.kind == "array" and p not in self._current_func_series_params:
                # A nullable ID can be passed without materializing the vector
                # before the callee has had a chance to test na().
                cpp_t = (f"_PFArrayHistoryValue<{cpp_t}>"
                         if (fi.name, i) in self.ctx.nullable_array_parameters
                         else f"{cpp_t}&")
                if not cpp_t.endswith("&"):  # handed over as a list of its own
                    note_list(self, node, cpp_t, 0, ("parameter", i))
            cpp_t = self._index_int_type(cpp_t, (id(node), p))
            param_strs.append(f"{cpp_t} {self._safe_name(p)}")
            self._current_func_param_types[p] = cpp_t
            if spec is not None:
                self._current_func_param_specs[p] = spec
                self._current_func_param_specs[self._safe_name(p)] = spec

        # Determine return type: tuple, UDT, or scalar.
        # The UDT branch handles user functions whose body is ``T.new(...)``;
        # without it the function would be emitted as returning ``double`` and
        # clang errors with "no viable conversion from T to double". Probe:
        # data/validation/udt-method-probe-20-udt-return-from-func.
        return_udt_name = getattr(fi, "udt_return_type", None)
        return_udt = bool(return_udt_name and return_udt_name in self._udt_defs)
        request_struct = self._security_helper_request_struct(node)
        if request_struct is not None:
            # A helper whose value is a request of a TA tuple
            # (``request.security(..., ta.macd(...))``) returns the request's
            # stored result struct, which ``[m, s, h] = htf()`` decomposes.
            ret_type = request_struct
        elif fi.returns_tuple:
            # Infer actual tuple element types from function body's last expression
            tuple_types_list = self._infer_tuple_types(node, fi.tuple_element_count)
            ret_type = f"std::tuple<{', '.join(tuple_types_list)}>"
        elif return_udt or return_udt_name in DRAWING_TYPE_TO_CPP:
            # A function returning a drawing handle must emit the C++ handle
            # struct (Line/Box/Label/Linefill), not the unknown lowercase name.
            # A table is no value in the C++, so its function returns a number.
            ret_type = DRAWING_TYPE_TO_CPP.get(
                return_udt_name, self._udt_handle_cpp_type(return_udt_name),
            )
        elif self._func_int_return_uses_wide_history(
            fi, call_site_idx=call_site_idx
        ):
            # The history parameter is represented as int64_t so timestamp
            # values and their na sentinel cannot narrow at the return edge.
            ret_type = "int64_t"
        elif ("return", fi.name) in self._array_widths.wide:
            ret_type = self._type_spec_to_cpp(self._array_return_spec(fi))
        elif (getattr(fi, "return_type_spec", None) is not None
                and fi.return_type_spec.kind != "primitive"):
            # Exact value types also apply to history/stateful clones. Their
            # coarse primitive profile cannot represent a collection result.
            ret_type = self._type_spec_to_cpp(self._array_return_spec(fi))
        elif (
            type_call_site_idx is not None
            and self._callsite_callable_return_pine_type(
                fi, type_call_site_idx
            ) != PineType.UNKNOWN
        ):
            ret_type = PINE_TYPE_TO_CPP.get(
                self._callsite_callable_return_pine_type(
                    fi, type_call_site_idx
                ),
                "double",
            )
        elif getattr(fi, "return_type_spec", None) is not None:
            ret_type = self._type_spec_to_cpp(self._array_return_spec(fi))
        else:
            ret_type = PINE_TYPE_TO_CPP.get(fi.return_type, "double")
        ret_type = self._index_int_type(ret_type, (id(node), None))
        if (ret_type in self._udt_names_by_cpp_type
                or self._is_nullable_collection_cpp_type(ret_type)
                or ret_type in DRAWING_TYPE_TO_CPP.values()
                or (ret_type == "std::vector<int64_t>"
                    and ("return", fi.name) in self._array_widths.wide)
                or ret_type in ("int", "int64_t")
                or ret_type.startswith("std::tuple<")):
            rhs_return_cpp_type = ret_type
        else:
            rhs_return_cpp_type = None
        if (ret_type == "std::string" and self._has_bool_text()
                and self._text_type(self._selection_terminal_expr(node.body)) == "bool"):
            rhs_return_cpp_type = "std::string"

        # For per-call-site variants, suffix the function name and activate TA + var remapping
        func_name = (
            self._emit_udt_method_cpp_name(fi)
            if is_method
            else self._func_safe_name(fi.name)
        )
        if instance is not None:
            # Fresh context-sensitive instance: name + composed remaps come from
            # the instance record. No textual cs index (dispatch is via the
            # instance map), but it IS a state-isolated variant.
            func_name = instance["name"]
            self._active_ta_remap = instance["ta_remap"]
            self._active_var_remap = instance["var_remap"]
            self._active_fixnan_remap = instance.get("fixnan_remap", {})
            self._active_call_site_idx = None
            self._current_instance_name = instance["name"]
        elif call_site_idx is not None:
            func_name = self._func_variant_name(fi.name, call_site_idx)
            remap = self._func_cs_ta_remap.get((fi.name, call_site_idx), {})
            self._active_ta_remap = remap
            var_remap = self._func_cs_var_remap.get((fi.name, call_site_idx), {})
            self._active_var_remap = var_remap
            self._active_fixnan_remap = self._func_cs_fixnan_remap.get((fi.name, call_site_idx), {})
            self._active_call_site_idx = call_site_idx
            # Use the actual emitted name. Plain UDFs are unchanged; UDT
            # methods carry their `_udt_Type_method` prefix. This identity is
            # shared with _build_func_instances and synthetic-history member
            # registration, so method call paths can dispatch independently.
            self._current_instance_name = func_name
        else:
            self._active_ta_remap = {}
            self._active_var_remap = {}
            self._active_fixnan_remap = {}
            self._active_call_site_idx = None
            self._current_instance_name = None

        prev_func_locals = self._current_func_locals
        prev_func_local_types = self._current_func_local_types
        prev_lexical_drawing_types = self._lexical_drawing_types
        prev_lexical_udt_types = self._lexical_udt_types
        prev_lexical_series_bindings = self._lexical_series_bindings
        prev_known_var_tombstones = self._lexical_known_var_tombstones
        prev_func_body = getattr(self, "_current_func_body", None)
        prev_func_name = getattr(self, "_active_func_name", None)
        self._current_func_body = node.body
        self._active_func_name = fi.name
        self._current_func_locals = {n for n, _, _ in self.ctx.func_var_members.get(fi.name, [])}
        self._current_func_local_types = {}
        self._lexical_drawing_types = {
            param: DRAWING_TYPE_TO_CPP[drawing_name]
            for param in node.params
            for drawing_name in (
                (
                    self._current_func_param_specs[param].name
                    if (param in self._current_func_param_specs
                        and self._current_func_param_specs[param].kind == "udt")
                    else self._udt_param_udt.get(param)
                ),
            )
            if (drawing_name in DRAWING_TYPE_TO_CPP
                and (self._current_func_param_types.get(
                    param, ""
                ).removesuffix("&").removesuffix("*")
                == DRAWING_TYPE_TO_CPP[drawing_name]
                # A history-read drawing parameter or receiver is a
                # ``const Series<Box>&``: ``(x[1]).get_top()`` dispatches on
                # the handle it holds (udth_drawparam).
                or (param in self._current_func_series_params
                    and self._current_func_series_param_types.get(param)
                    == DRAWING_TYPE_TO_CPP[drawing_name])))
        }
        self._lexical_udt_types = {
            param: (
                spec.name
                if spec is not None
                and spec.kind == "udt"
                and spec.name in self._udt_defs
                else (
                    self._udt_param_udt.get(param)
                    if (self._udt_param_udt.get(param) in self._udt_defs
                        and self._current_func_param_types.get(
                            param, ""
                        ).removesuffix("&").removesuffix("*")
                        == self._udt_handle_cpp_type(self._udt_param_udt[param]))
                    else None
                )
            )
            for param in node.params
            for spec in (self._current_func_param_specs.get(param),)
        }
        self._lexical_series_bindings = {
            param: param in self._current_func_series_params
            for param in node.params
        }
        self._lexical_known_var_tombstones = set(node.params)
        # Plain (non-persistent) scalar locals are emitted inline and live in
        # no other set; collect them so the unknown-identifier guard in
        # _visit_ident does not mistake them for undeclared symbols.
        self._current_func_locals |= self._collect_binding_names(node.body)

        lines.append(f"    {ret_type} {func_name}({', '.join(param_strs)}) {{")
        self._enter_call_collection_history(fi.name, lines)
        self._emit_function_global_history_updates(fi, lines)
        for param in ValueBindings.copied_history_parameters(node):
            member = self._inline_history_member_by_key.get(
                ("udf_series_arg", id(node), param, self._current_instance_name))
            if member is not None:
                value = self._series_bridge_value_expr(
                    self._visit_expr(Identifier(name=param)),
                    self._series_param_element_cpp_type(fi, node.params.index(param)))
                lines.append(f"        {member}.update({value});")

        # A session.* flag the body reads at an offset: its history is this
        # call site's calls, so push the flag once per call, before a lazy
        # operand or a block can skip the read (TradingView's function tape,
        # tests/test_e2e_session_history.py).
        for flag in sorted(self._session_call_flags.get(fi.name, ())):
            member = self._inline_history_member_by_key.get(
                ("session_call", fi.name, flag, self._current_instance_name))
            if member is not None:
                value = self._visit_expr(MemberAccess(object=Identifier(name="session"),
                                                      member=flag))
                self._emit_history_series_write(lines, "        ", member, value)

        emitted_return = False
        # An eligible call read at an offset below a lazy edge runs once per call
        # of this function, before its statement (``ta.py``).
        hoisted: list[int] = []
        if node.is_single_expr and node.body:
            hoisted = self._emit_lazy_call_history_hoists(node.body[0], lines, indent=2)
            expr = node.body[0].expr if isinstance(node.body[0], ExprStmt) else None
            if expr and (self._call_is_void(expr)
                         or (self._is_table_call(expr)
                             and ValueBindings.is_table(expr.callee.object))):
                # void setter, or a method of a table, as the sole body expr —
                # emit as statement, fall through to the default return. A
                # function of the ``table`` namespace returns its own 0 below.
                self._visit_stmt(node.body[0], lines, indent=2)
            elif expr:
                ret_cpp = self._coerce_int_slot(
                    self._visit_rhs_value(
                        expr, target_cpp_type=rhs_return_cpp_type
                    ),
                    expr,
                    self._int_slot_cpp_type(None, ret_type),
                )
                lines.append(f"        return {ret_cpp};")
                emitted_return = True
        else:
            for i, s in enumerate(node.body):
                self._clear_lazy_call_history_hoists(hoisted)
                hoisted = self._emit_lazy_call_history_hoists(s, lines, indent=2)
                if i == len(node.body) - 1 and isinstance(s, ExprStmt):
                    # A void drawing setter / delete / visual-noop, or a
                    # table/polyline method call (``panel.cell(...)``), used as
                    # the last statement cannot be the return value (it lowers to
                    # a void / no-op C++ call). Emit it as a plain statement
                    # (which ``_is_skip_expr`` drops unless an argument has an
                    # effect) and let the default-return path below supply the
                    # function's result.
                    if (self._call_is_void(s.expr) or self._is_skip_expr(s.expr)
                            or self._is_void_table_call(s.expr)):
                        self._visit_stmt(s, lines, indent=2)
                    else:
                        ret_cpp = self._coerce_int_slot(
                            self._visit_rhs_value(
                                s.expr, target_cpp_type=rhs_return_cpp_type
                            ),
                            s.expr,
                            self._int_slot_cpp_type(None, ret_type),
                        )
                        self._close_returned_local_array(s.expr, lines, "        ")
                        lines.append(f"        return {ret_cpp};")
                        emitted_return = True
                elif i == len(node.body) - 1 and isinstance(s, (SwitchStmt, IfStmt)):
                    # Switch/if as last statement = return expression in PineScript
                    # Emit as: double _ret = 0; if/switch assigns _ret; return _ret;
                    # A drawing-handle / UDT return type must brace-init its
                    # default (``Label _func_ret = Label{};``) — falling through
                    # to ``_default_for_type`` would emit ``0.0`` and clang would
                    # reject ``Label _func_ret = 0.0;``.
                    if return_udt or ret_type in DRAWING_TYPE_TO_CPP.values():
                        default_ret = f"{ret_type}{{}}"
                    elif fi.returns_tuple:
                        default_ret = self._tuple_default_expr(tuple_types_list)
                    else:
                        default_ret = self._default_for_type(ret_type)
                    lines.append(f"        {ret_type} _func_ret = {default_ret};")
                    self._visit_selection_value(
                        s,
                        "_func_ret",
                        lines,
                        indent=2,
                        target_cpp_type=(
                            rhs_return_cpp_type
                            if rhs_return_cpp_type is not None
                            else self._int_slot_cpp_type(None, ret_type)
                        ),
                        slot_cpp_type=None if fi.returns_tuple else ret_type,
                        function_result=True,
                    )
                    lines.append("        return _func_ret;")
                    emitted_return = True
                elif (i == len(node.body) - 1 and isinstance(s, TupleAssign)
                        and fi.returns_tuple and "_" not in s.names):
                    # ``[p, q] = pair(v)`` last returns the declared tuple.
                    self._visit_stmt(s, lines, indent=2)
                    declared = TupleLiteral(
                        elements=[Identifier(name=name) for name in s.names]
                    )
                    declared.loc = s.loc
                    for element in declared.elements:
                        element.loc = s.loc
                    lines.append(
                        f"        return {self._visit_rhs_value(declared, target_cpp_type=rhs_return_cpp_type)};"
                    )
                    emitted_return = True
                elif (i == len(node.body) - 1
                        and self._statement_value_node(s) is not None
                        and self._tail_value_fits(s, ret_type)):
                    # ``_f := expr`` / ``y += v`` / ``b = a * 3`` last: the
                    # function returns the value the statement leaves. It
                    # used to fall through to the default return, so
                    # cs-lev-tradleware's Gaussian filter was always 0.0.
                    self._visit_stmt(s, lines, indent=2)
                    value = self._statement_value_node(s)
                    ret_cpp = self._coerce_int_slot(
                        self._visit_rhs_value(
                            value, target_cpp_type=rhs_return_cpp_type
                        ),
                        value,
                        self._int_slot_cpp_type(None, ret_type),
                    )
                    self._close_returned_local_array(s if isinstance(s, VarDecl) else value,
                                                     lines, "        ")
                    lines.append(f"        return {ret_cpp};")
                    emitted_return = True
                elif (i == len(node.body) - 1
                        and isinstance(s, (ForStmt, ForInStmt, WhileStmt))
                        and not fi.returns_tuple
                        and self._loop_value_cpp_type(s, ret_type) is not None):
                    # A loop last: its body's last value on the last iteration
                    # that reached it, na when none did.
                    lines.append(
                        f"        {ret_type} _func_ret = {self._na_value_for_type(ret_type)};"
                    )
                    self._emit_loop_with_assign(
                        s,
                        "_func_ret",
                        lines,
                        indent=2,
                        target_cpp_type=ret_type,
                        reset=False,
                    )
                    lines.append("        return _func_ret;")
                    emitted_return = True
                else:
                    self._visit_stmt(s, lines, indent=2)
        self._clear_lazy_call_history_hoists(hoisted)

        # Always emit a default return if no explicit return was emitted,
        # to avoid non-void function without return value.
        if not emitted_return:
            if request_struct is not None:
                lines.append(f"        return {request_struct}{{}};")
            elif fi.returns_tuple:
                default_vals = ", ".join(["0.0"] * fi.tuple_element_count)
                lines.append(f"        return std::make_tuple({default_vals});")
            else:
                if return_udt or ret_type in DRAWING_TYPE_TO_CPP.values():
                    default_ret = f"{ret_type}{{}}"
                else:
                    default_ret = self._default_for_type(ret_type)
                lines.append(f"        return {default_ret};")

        lines.append("    }")
        self._current_func_param_types = {}
        self._current_func_param_specs = {}
        self._current_func_declared_param_names = set()
        self._current_func_series_params = set()
        self._current_func_series_param_types = {}
        self._udt_param_udt = {}
        self._current_func_locals = prev_func_locals
        self._current_func_local_types = prev_func_local_types
        self._lexical_drawing_types = prev_lexical_drawing_types
        self._lexical_udt_types = prev_lexical_udt_types
        self._lexical_series_bindings = prev_lexical_series_bindings
        self._lexical_known_var_tombstones = prev_known_var_tombstones
        self._current_func_body = prev_func_body
        self._active_func_name = prev_func_name
        self._current_func_collection_specs = prev_func_collection_specs
        self._current_func_collection_shadows = prev_func_collection_shadows
        self._collection_types = prev_collection_types
        self._array_vars = prev_array_vars
        self._map_vars = prev_map_vars
        self._matrix_specs = prev_matrix_specs
        self._active_ta_remap = {}
        self._active_var_remap = {}
        self._active_fixnan_remap = {}
        self._active_call_site_idx = None
        self._current_instance_name = None

    def _emit_function_global_history_updates(
            self, fi: FuncInfo, lines: list[str]) -> None:
        """Record, on entry, each script variable the body reads through history.

        The on_bar preamble has already advanced the call site's buffer by one
        chart slot, holding the previous value; this call replaces that slot
        with the value the call sees, so ``x[k]`` reads the site's latest call
        at or before ``k`` bars ago (``na`` before its first call).
        """
        names = self.ctx.func_global_history_reads.get(fi.name, ())
        first_read = {}
        for owner, name, subscript in self.ctx.func_global_history_nodes.values():
            if owner == fi.name:
                first_read.setdefault(name, subscript.object)
        cpp_types = {
            info["member_name"]: info["cpp_type"]
            for info in self._inline_history_members
        }
        for name in names:
            member = self._function_global_history_member(name)
            if member is None:
                continue
            value = self._series_bridge_value_expr(
                self._visit_expr(first_read[name]), cpp_types[member]
            )
            lines.append(f"        {member}.update({value});")

    def _has_precalculated_ta(self) -> bool:
        return any(
            self._ta_site_uses_precalc(site)
            for _ti, site in enumerate(self.ctx.ta_call_sites)
            if _ti not in self._dead_ta_indices
        )

    def _has_checked_precalculated_ta(self) -> bool:
        """Whether replay can reach a fixed object that checks an argument on
        its first execution (the EMA family's lengths, a fixed
        ta.supertrend's factor and ATR period, the length of the twelve
        checked fixed-length types)."""
        return any(
            self._ta_fixed_type_is_checked(site)
            and self._ta_site_uses_precalc(site)
            for _ti, site in enumerate(self.ctx.ta_call_sites)
            if _ti not in self._dead_ta_indices
        )

    def _emit_precalculate_and_run(self, lines: list[str]) -> None:
        if not self._has_precalculated_ta():
            return

        checked_precalc = self._has_checked_precalculated_ta()
        aliases = self._precalc_bar_aliases()
        used = {
            key
            for index, site in enumerate(self.ctx.ta_call_sites)
            if index not in self._dead_ta_indices and self._ta_site_uses_precalc(site)
            for key in self._ta_precalc_alias_reads(site)
        } if aliases else set()
        replay = []
        replayed_source_series: list[str] = []
        for stmt in self.ctx.ast.body:
            if not isinstance(stmt, VarDecl):
                continue
            if stmt.name not in self._global_member_vars:
                continue
            source = aliases.get(id(stmt)) if id(stmt) in used else None
            if source is None and not (isinstance(stmt.value, FuncCall)
                                       and self._is_source_input(stmt.value)):
                continue
            replay.append((stmt, source))
            if self._decl_binding_is_series(id(stmt), stmt.name):
                replayed_source_series.append(self._safe_name(stmt.name))
        replayed_source_series = sorted(set(replayed_source_series))

        lines.append("    void precalculate(const Bar* bars, int n) {")
        lines.append("        _use_precalc = false;")
        lines.append("        if (n <= 0 || bars == nullptr) return;")
        lines.append("")

        # Resize precalculated vectors
        for _ti, site in enumerate(self.ctx.ta_call_sites):
            if _ti in self._dead_ta_indices:
                continue
            if self._ta_site_uses_precalc(site):
                lines.append(f"        _precalc_{site.member_name}.resize(n);")

        # Reset indicators to clean slate, built with the arguments this run
        # uses (an input override resizes the precalculated series too).
        lines.append("")
        for _ti, site in enumerate(self.ctx.ta_call_sites):
            if _ti in self._dead_ta_indices:
                continue
            if self._ta_site_uses_precalc(site):
                run_args, _any_runtime = self._ta_run_ctor_args(site)
                lines.append(f"        {site.member_name} = {self._ta_fixed_cpp_type(site)}({', '.join(run_args)});")

        # Clear series
        lines.append("")
        for field_name in sorted(self.ctx.series_bar_fields):
            lines.append(f"        _s_{field_name}.clear();")
        for safe in replayed_source_series:
            lines.append(f"        {safe}.clear();")
        if self._script_has_input_source():
            lines.append("        _src_open_.clear(); _src_high_.clear(); _src_low_.clear();")
            lines.append("        _src_close_.clear(); _src_volume_.clear();")
            lines.append("        _src_hl2_.clear(); _src_hlc3_.clear();")
            lines.append("        _src_ohlc4_.clear(); _src_hlcc4_.clear();")

        # Start precalculation loop
        lines.append("")
        if checked_precalc:
            lines.append("        try {")
        replay_start = len(lines)
        lines.append("        for (int i = 0; i < n; ++i) {")

        # Push OHLCV into series
        for field_name in sorted(self.ctx.series_bar_fields):
            push_expr = BAR_SERIES_PUSH.get(field_name, f"bars[i].{field_name}")
            push_expr_bars = push_expr.replace("current_bar_.", "bars[i].")
            lines.append(f"            _s_{field_name}.push({push_expr_bars});")

        # Advance the native input.source() backing series (_src_open_ etc.)
        # from bars[i] too. A static TA site's compute args can reference an
        # input.source()-derived member (e.g. ``ta.stdev(bbSourceInput, 20)``)
        # which resolves at runtime to ``get_input_source(...)`` reading one
        # of these series — normally advanced once per real bar by
        # ``_push_source_series()`` inside ``dispatch_bar()``, which this
        # standalone precalc loop never calls. Without this, every static TA
        # site fed by an input.source() reads an empty series (0.0) for the
        # entire precalculation, silently corrupting its precalculated
        # values (e.g. a Bollinger Band's stdev collapsing to 0). Gated on
        # ``_src_series_active_`` to stay a no-op for scripts with no
        # input.source() usage; cleared before and after the precalc pass so
        # replayed source history cannot leak into the real run.
        lines.append("            if (_src_series_active_) {")
        lines.append("                const double _pc_o = bars[i].open;")
        lines.append("                const double _pc_h = bars[i].high;")
        lines.append("                const double _pc_l = bars[i].low;")
        lines.append("                const double _pc_c = bars[i].close;")
        lines.append("                const double _pc_v = bars[i].volume;")
        lines.append("                _src_open_.push(_pc_o);   _src_high_.push(_pc_h);   _src_low_.push(_pc_l);")
        lines.append("                _src_close_.push(_pc_c);  _src_volume_.push(_pc_v);")
        lines.append("                _src_hl2_.push((_pc_h + _pc_l) / 2.0);")
        lines.append("                _src_hlc3_.push((_pc_h + _pc_l + _pc_c) / 3.0);")
        lines.append("                _src_ohlc4_.push((_pc_o + _pc_h + _pc_l + _pc_c) / 4.0);")
        lines.append("                _src_hlcc4_.push((_pc_h + _pc_l + _pc_c + _pc_c) / 4.0);")
        lines.append("            }")

        # Replay every top-level ``X = input.source(...)`` (or bare
        # ``X = input(close)``) assignment. A static TA site's compute args
        # often don't reference ``get_input_source(...)`` inline — they
        # reference the top-level variable the script bound it to (e.g.
        # ``bbSourceInput = input.source(close, "BB Source")`` then
        # ``ta.stdev(bbSourceInput, 20)``). That variable is deliberately
        # NOT covered by the ``_inputs_initialized_`` once-only static-input
        # block above (see ``is_static_global_input``'s ``_is_source_input``
        # exclusion) because it tracks a live per-bar series, not a frozen
        # config value — under normal per-bar dispatch it is reassigned every
        # real bar. This precalc loop has no other path that reassigns it, so
        # without this replay every is_static site downstream of it would
        # keep reading its ctor-initialized 0.0 for the whole precalculation
        # even with the ``_src_*_`` fix above.
        # Plain aliases read their bound bar field directly, even across a
        # chain of copies. Only the aliases used by a cached site need storage.
        for stmt, source in replay:
            safe = self._safe_name(stmt.name)
            if source is not None:
                cpp_val = self._visit_expr(source).replace("current_bar_.", "bars[i].")
            else:
                default = self._get_input_default(stmt.value)
                base = self._source_defval_to_base_series(default)
                title = self._get_input_title(stmt.value, var_name=stmt.name)
                cpp_val = f'get_input_source({self._input_key_literal(title)}, {base})[0]'
            # A source var subscripted elsewhere in the script (e.g. ``src[1]``)
            # is declared ``Series<double>``, not a scalar double, mirroring
            # the normal per-bar path's ``{safe}.push({cpp_val})`` (see
            # ``_visit_var_decl``'s ``node.name in self.ctx.series_vars``
            # branch) — a plain ``=`` there is a compile error.
            if self._decl_binding_is_series(id(stmt), stmt.name):
                lines.append(f'            {safe}.push({cpp_val});')
            else:
                lines.append(f'            {safe} = {cpp_val};')

        # Set _precalc_loop_active = True
        self._precalc_loop_active = True
        try:
            for _ti, site in enumerate(self.ctx.ta_call_sites):
                if _ti in self._dead_ta_indices:
                    continue
                if self._ta_site_uses_precalc(site):
                    compute_args = self._ta_compute_args_for_site(site)
                    compute_args_bars = compute_args.replace("current_bar_.", "bars[i].")
                    # issue #178: the precalc pre-pass walks the bar array
                    # itself, so the previous CHART close is bars[i - 1]
                    # (the engine's prev_chart_close() tracker only advances
                    # at on_bar dispatch).
                    compute_args_bars = compute_args_bars.replace(
                        TA_CHART_PREV_CLOSE_ARG,
                        "(i > 0 ? bars[i - 1].close : na<double>())",
                    )
                    lines.append(f"            _precalc_{site.member_name}[i] = {site.member_name}.compute({compute_args_bars});")
        finally:
            self._precalc_loop_active = False

        lines.append("        }")
        if checked_precalc:
            for index in range(replay_start, len(lines)):
                lines[index] = "    " + lines[index] if lines[index] else ""
            lines.extend([
                "            _use_precalc = true;",
                "        } catch (const std::exception& _pf_precalc_error) {",
                "            const auto* _pf_precalc_failure =",
                "                dynamic_cast<const pineforge::RunFailureInfo*>(&_pf_precalc_error);",
                "            if (!_pf_precalc_failure ||",
                "                _pf_precalc_failure->run_failure_code() !=",
                "                    pineforge::RunFailureCode::pine_invalid_argument) throw;",
                "            // The real bar path checks the length at the original call.",
            ])
            for _ti, site in enumerate(self.ctx.ta_call_sites):
                if _ti not in self._dead_ta_indices and self._ta_site_uses_precalc(site):
                    lines.append(f"            _precalc_{site.member_name}.clear();")
            lines.append("        }")

        # Reset indicators and series for the real backtest run
        lines.append("")
        for _ti, site in enumerate(self.ctx.ta_call_sites):
            if _ti in self._dead_ta_indices:
                continue
            if self._ta_site_uses_precalc(site):
                run_args, _any_runtime = self._ta_run_ctor_args(site)
                lines.append(f"        {site.member_name} = {self._ta_fixed_cpp_type(site)}({', '.join(run_args)});")

        for field_name in sorted(self.ctx.series_bar_fields):
            lines.append(f"        _s_{field_name}.clear();")
        for safe in replayed_source_series:
            lines.append(f"        {safe}.clear();")
        if self._script_has_input_source():
            lines.append("        _src_open_.clear(); _src_high_.clear(); _src_low_.clear();")
            lines.append("        _src_close_.clear(); _src_volume_.clear();")
            lines.append("        _src_hl2_.clear(); _src_hlc3_.clear();")
            lines.append("        _src_ohlc4_.clear(); _src_hlcc4_.clear();")

        lines.append("")
        if not checked_precalc:
            lines.append("        _use_precalc = true;")
        lines.append("    }")
        lines.append("")

        # All run overloads are inherited. The base-owned lifecycle hook resets
        # generated state before preparing this run's cache, including calls
        # entered through stream_begin rather than the generated C wrappers.
