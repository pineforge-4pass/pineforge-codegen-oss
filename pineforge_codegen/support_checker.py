"""PineScript v6 support checker for PineForge.

Walks a parsed AST and rejects scripts that use language constructs, built-in
functions, variables, or `request.security` parameters that PineForge cannot
faithfully execute. Source-of-truth tables are imported from the transpiler's
own analyzer/codegen/signatures modules so the checker cannot drift.

Buckets:

* NO_DATA_REQUEST_FUNC, ABSENT_REQUEST_FUNCS - requests PineForge has no data
  for (``request.financial``, ``request.economic``, ...): the first read of a
  value that can reach a trade stops the run; one that reaches display and
  alert sinks only is lowered to na (``external_requests``).
  ``request.security`` on another symbol too.
* NO_DATA_TICKER_FUNC - ids of another type of chart (``ticker.renko``, ...).
  They warn, and are lowered as such a request is.
* DIVERGENT_VARS - built-in variables whose PineForge value diverges from
  TradingView. They are reported as WARNING (e.g. ``bar_index`` and
  ``last_bar_index`` depend on the fed data window, ``timenow`` is not
  wall-clock) — these often appear in visual or logging code that does not
  affect trade outcomes.
* request.security - only ``symbol`` / ``timeframe`` / ``expression`` allowed,
  symbol must be the current chart symbol (a helper parameter's through its
  call sites), or the value must reach display and alert sinks only.
* Declarations - only ``strategy(...)`` accepted; ``indicator(...)`` and
  ``library(...)`` rejected.
* Method receiver use is checked by the analyzer (PF-E5087), including when
  this support pass is disabled.
* Unknown ``ta.X`` / ``math.X`` / ``str.X`` / ``input.X`` calls (codegen would
  silently emit ``na`` / ``0`` / ``""`` stubs), in every ``switch`` arm too.
* Consumed if/switch values - mixed value and void arms are refused by
  ``check_selection_value_arms`` after analysis, using codegen's shared
  requested-value classifier; statement selections keep their existing policy.
"""

from __future__ import annotations

import re
from typing import Callable, Iterator

from .ast_nodes import (
    HISTORY_MEMBER_ANNOTATION,
    ASTNode,
    Program, StrategyDecl, ImportStmt, TypeField,
    VarDecl, Assignment, TupleAssign,
    IfStmt, ForStmt, ForInStmt, WhileStmt, SwitchStmt,
    FuncDef, ExprStmt,
    UnaryOp, Ternary, FuncCall, Subscript,
    Identifier, MemberAccess,
    NumberLiteral, StringLiteral, BoolLiteral, NaLiteral, ColorLiteral,
    TupleLiteral,
    TypeDecl, EnumDecl, MethodDef,
)
from .errors import SourceLocation, Diagnostic, CompileError, Level, Phase
from .array_binding import bind_array_constructor_arguments
from .binding_memo import BindingMemo
from .intrinsic_binding import (
    intrinsic_keyword_diagnostics, logged_in_order, numbered_names, signature_problem,
    signature_refusal,
)
from .library_inline import is_source_form
from .limits import iter_ast_nodes, syntax_children
from .builtin_constants import CONSTANT_GROUPS
from .diagnostic_codes import render_diagnostic
from .pine_spelling import expr_start, is_input_call, member_path, name_span
from .external_requests import (
    ABSENT_REQUEST_FUNCS, CHART_FALLBACK_ANNOTATION, CHART_LOWERING, CURRENCY_LOWERING,
    DRAWN_LOWERING, FEED_LOWERING, FOOTPRINT_COLUMN_ANNOTATION, LOWERING_ANNOTATION,
    NO_DATA_REQUEST_FUNCS, RECORDED_LOWERING, FootprintValues, TradeSlice,
    footprint_column, recorded_key, request_place, spell_call,
)
from .external_requests import _nodes as _walk_nodes
from .security_contexts import (
    SPARE_ANNOTATION, bind_ticker_new, chart_ticker_new, keeps_chart_id, ScriptIndex,
    _request_args, _request_currency, _request_name, _request_payload, can_be_ticker_alone,
    is_chart_symbol, resolve_barmerge_value, selection_values, ticker_symbol_arg,
)
from .session_reads import exit_alert_texts
from .builtin_constants import constant_value
from . import signatures as sigs
from .namespace_calls import NamespaceCalls
from .drawing_all import TABLE_CHANGES
from .tv_input_choices import INPUT_SOURCE_SERIES_IDS
from .written_types import WrittenTypes
from .analyzer import SKIP_FUNCS, TA_CLASS_MAP
from .codegen import (
    MATH_FUNC_MAP, STR_FUNC_MAP,
    ARRAY_METHODS, ARRAY_NEW_CTORS, MAP_METHODS, MATRIX_METHODS,
    SYMINFO_MEMBER_MAP, COLOR_CONST_MAP,
    SKIP_FUNC_NAMES, SKIP_NAMESPACES,
    BAR_BUILTINS, BAR_FIELDS,
)
from .codegen.request_sources import StrategyReads
from .codegen.value_types import VALUE_TYPES
from .codegen.drawing import (
    LINE_METHODS, LINE_NOOP, BOX_METHODS, BOX_NOOP,
    LABEL_METHODS, LABEL_NOOP, LINEFILL_METHODS, LINEFILL_NOOP,
)
from .codegen.constant_values import ConstantResolver, constant_number
from .color_constants import COLOR_PARAMETERS


# ---------------------------------------------------------------------------
# Rule tables
# ---------------------------------------------------------------------------

PINE_TF_SUFFIXES = ("D", "W", "M", "S")
# The functions beside the requests that stop the run at a text that is no timeframe.
TIMEFRAME_FUNCS = frozenset({"time", "time_close", "timeframe.change", "timeframe.in_seconds"})


def names_timeframe(text: str) -> bool:
    """Whether a text is a timeframe: a whole number of minutes, or one of the
    four units with or without a whole number before it. The number is 1 or more."""
    count = (text[:-1] or "1") if text.endswith(PINE_TF_SUFFIXES) else text
    return re.fullmatch("0*[1-9][0-9]*", count) is not None


# `ta.sum` is exposed by TA_CLASS_MAP only as a backing implementation for
# `math.sum`; it is not a real Pine identifier. Strip from supported set.
TA_PROPERTY_VARIABLES: frozenset[str] = frozenset(
    {"obv", "accdist", "nvi", "pvi", "pvt", "wad", "wvad", "iii"}
)
SUPPORTED_TA: frozenset[str] = frozenset(
    set(TA_CLASS_MAP) - {
        "sum", "vwap_bands", "vwap_anchored", "vwap_anchored_bands"
    } - set(TA_PROPERTY_VARIABLES) | {"tr", "pivot_point_levels"}
)
SUPPORTED_MATH: frozenset[str] = frozenset(
    set(MATH_FUNC_MAP) | set(sigs.MATH_CONSTANTS) | set(sigs.MATH_FUNCTIONS)
)
SUPPORTED_STR: frozenset[str] = frozenset(set(STR_FUNC_MAP) | {"format_time"})
SUPPORTED_INPUT: frozenset[str] = frozenset(sigs.INPUT_FUNCTIONS)
SUPPORTED_ARRAY: frozenset[str] = frozenset(ARRAY_METHODS) | ARRAY_NEW_CTORS | {"new", "from"}
SUPPORTED_MAP: frozenset[str] = frozenset(set(MAP_METHODS) | {"new"})
_SUPPORTED_MAP_KEY_TYPES = frozenset(
    {"string", *(name for name, value in VALUE_TYPES.items() if value.key)})
SUPPORTED_MATRIX: frozenset[str] = frozenset(set(MATRIX_METHODS) | {"new"})
SUPPORTED_SYMINFO: frozenset[str] = frozenset(SYMINFO_MEMBER_MAP)
# Geometry methods read or update a drawing's stored data. Visual setters in
# the *_NOOP sets produce a warning and have no visual effect. Reject unknown
# methods in the line, box, label and linefill namespaces.
SUPPORTED_LINE: frozenset[str] = frozenset(LINE_METHODS | LINE_NOOP | {"new"})
SUPPORTED_BOX: frozenset[str] = frozenset(BOX_METHODS | BOX_NOOP | {"new"})
SUPPORTED_LABEL: frozenset[str] = frozenset(LABEL_METHODS | LABEL_NOOP | {"new"})
SUPPORTED_LINEFILL: frozenset[str] = frozenset(LINEFILL_METHODS | LINEFILL_NOOP | {"new"})
SUPPORTED_CHART_POINT: frozenset[str] = frozenset(
    {"new", "now", "from_index", "from_time", "copy"}
)
# Visual no-op drawing setters (warn, don't reject) keyed by namespace.
_DRAWING_NOOP_BY_NS: dict[str, frozenset[str]] = {
    "line": LINE_NOOP, "box": BOX_NOOP, "label": LABEL_NOOP, "linefill": LINEFILL_NOOP,
}
_DRAWING_SUPPORTED_BY_NS: dict[str, frozenset[str]] = {
    "line": SUPPORTED_LINE, "box": SUPPORTED_BOX,
    "label": SUPPORTED_LABEL, "linefill": SUPPORTED_LINEFILL,
}
_DRAWING_TYPE_NAMES: frozenset[str] = frozenset({"line", "box", "label", "linefill"})
SUPPORTED_COLOR_CONST: frozenset[str] = frozenset(COLOR_CONST_MAP)
SUPPORTED_COLOR_FUNC: frozenset[str] = frozenset(COLOR_PARAMETERS)
SUPPORTED_TIMEFRAME_FUNC: frozenset[str] = frozenset({"change", "from_seconds", "in_seconds"})
SUPPORTED_RUNTIME_FUNC: frozenset[str] = frozenset({"error"})
# log.* helpers wired into pine_log_{info,warning,error} by codegen/visit_call.
SUPPORTED_LOG: frozenset[str] = frozenset({"info", "warning", "error"})

# Requests PineForge has no data for (``external_requests``): the run stops
# where a value that can reach a trade is read; one that reaches display and
# alert sinks only is lowered to na with a note. ``request.security`` on
# another symbol follows the same rule when it reads no feed, and so do the
# requests of ``ABSENT_REQUEST_FUNCS``; ``request.footprint`` as its whole
# expression reads the feed's delta column.
NO_DATA_REQUEST_FUNC: dict[str, str] = {
    "request.financial":         "External fundamentals data not available in PineForge.",
    "request.dividends":         "External corporate-action data not available in PineForge.",
    "request.earnings":          "External corporate-action data not available in PineForge.",
    "request.splits":            "External corporate-action data not available in PineForge.",
    "request.footprint":         "Footprint (bid/ask volume) data not available in PineForge.",
}
assert set(NO_DATA_REQUEST_FUNC) == {f"request.{n}" for n in NO_DATA_REQUEST_FUNCS}

# The ticker.* calls that name another type of chart, whose bars PineForge does
# not build: such an id is lowered as a request without data is.
# NOTE: ticker.heikinashi is handled contextually in _visit_FuncCall (allowed
# for the chart's own symbol — the engine applies the HA candle transform
# inside the same-symbol security eval — rejected for cross-symbol).
NO_DATA_TICKER_FUNC: dict[str, str] = {
    "ticker.renko":              (
        "Leave ticker.renko() out and ask for the symbol itself, as in "
        'request.security(syminfo.tickerid, "D", close); the values are then those of its '
        "ordinary bars."
    ),
    "ticker.kagi":               (
        "Leave ticker.kagi() out and ask for the symbol itself, as in "
        'request.security(syminfo.tickerid, "D", close); the values are then those of its '
        "ordinary bars."
    ),
    "ticker.linebreak":          (
        "Leave ticker.linebreak() out and ask for the symbol itself, as in "
        'request.security(syminfo.tickerid, "D", close); the values are then those of its '
        "ordinary bars."
    ),
    "ticker.pointfigure":        (
        "Leave ticker.pointfigure() out and ask for the symbol itself, as in "
        'request.security(syminfo.tickerid, "D", close); the values are then those of its '
        "ordinary bars."
    ),
    "ticker.modify":             (
        "Leave ticker.modify() out and ask for the symbol itself, as in "
        'request.security(syminfo.tickerid, "D", close); the values are then those of its '
        "ordinary bars."
    ),
}

# A request registers the symbol that ticker.inherit or ticker.standard is given
# unchanged.

# Built-in variables whose PineForge value diverges from TradingView semantics.
# They are reported as WARNING — many real strategies use bar_index / timenow in
# logging or visual logic that does not affect trade outcomes. The checker still
# flags divergence so users see the risk.
#
# NOTE: the bare ``time_close`` variable is NOT divergent — codegen lowers it to
# the engine's ``time_close()`` accessor, which returns the true bar-close
# timestamp (bar open + chart-timeframe duration via ``pine_time_close``),
# deterministic and TV-faithful. It was previously mis-listed here as a bar-open
# alias; that was stale. (The session-aware ``time_close(...)`` FUNCTION is a
# separate supported builtin handled in visit_call.)
DIVERGENT_VARS: dict[str, str] = {
    "bar_index":      "bar_index depends on the data window; PineForge and TradingView produce different values for the same script.",
    "last_bar_index": "last_bar_index is the final index of PineForge's fed data window; it can diverge from TradingView when the window does not cover the same chart history.",
    "timenow":        "timenow is aliased to the current bar timestamp in PineForge; it is not real wall-clock time.",
}

BARSTATE_APPROX_VARS: dict[str, str] = {
    "barstate.islast": (
        "In direct batch chart-scope evaluation, barstate.islast is true only "
        "on the final bar of PineForge's fed chart-data window. Inside a "
        "request.security() history index, PineForge currently selects the "
        "false branch; requested-context last-bar state is not modeled."
    ),
    "barstate.ishistory": "barstate.ishistory is always true in PineForge batch backtests.",
    "barstate.isrealtime": "barstate.isrealtime is always false in PineForge batch backtests.",
    "barstate.isnew": "barstate.isnew follows PineForge first-tick execution state.",
    "barstate.isconfirmed": "barstate.isconfirmed follows PineForge last-tick execution state.",
    "barstate.islastconfirmedhistory": (
        "In direct historical batch chart-scope evaluation, PineForge "
        "approximates barstate.islastconfirmedhistory as true only on the "
        "final bar of the fed chart-data window. Inside a request.security() "
        "history index, PineForge currently selects the false branch; "
        "TradingView's requested-context and realtime-boundary semantics are "
        "not modeled."
    ),
}

STRATEGY_UNSUPPORTED_PARAMS: dict[str, set[str]] = {
    "entry": {"alert_message", "disable_alert"},
    "order": {"alert_message", "disable_alert"},
    # An exit's alert texts are part of its order: STRATEGY_EXIT_ALERT_TEXTS.
    "exit": {"disable_alert"},
    "close": {"alert_message", "disable_alert"},
    "close_all": {"alert_message", "disable_alert"},
}

# Alert delivery remains outside the backtest runtime contract. Keep these
# parameters warning-only so strategies that use webhook metadata still run;
# a follow-up must plumb alert events before codegen may claim support.

# strategy.closedtrades / strategy.opentrades accessor surfaces are NOT
# symmetric in Pine v6 (the sets and the reason live in ``signatures``, beside
# the keyword records of the same accessors). Splitting the whitelist makes the
# support checker reject typos like ``strategy.opentrades.exit_price(0)`` that
# previously slipped through into codegen and produced trade-accessor calls the
# runtime does not implement on the open-trades side.
CLOSED_TRADE_ACCESSOR_METHODS: frozenset[str] = sigs.CLOSED_TRADE_ACCESSOR_METHODS
OPEN_TRADE_ACCESSOR_METHODS: frozenset[str] = sigs.OPEN_TRADE_ACCESSOR_METHODS

# Bare casts retain their values: na() and channel reads can affect orders.
# Keep warning that visual output is not rendered.
COSMETIC_BARE_FUNCS: dict[str, str] = {
    "color": "color(...) cast preserves color values and na; PineForge does not render visual output.",
}

# Whole namespaces with NO codegen support. Any call into one of these
# fails to compile downstream. Reject loudly with a precise message so
# users don't see a cryptic C++ error referencing an undeclared
# namespace.
UNSUPPORTED_NAMESPACES: dict[str, str] = {
    "footprint":  "footprint.* (bid/ask volume rows) is not supported in PineForge batch backtests; it requires tick-level data the engine does not consume.",
    "volume_row": "volume_row.* is not supported in PineForge batch backtests; same reason as footprint.*.",
}

# Cosmetic / chart-only member reads with no backtest-logic effect. Warned
# (not rejected); codegen emits ``0`` for these members and no others (the
# analyzer types chart.* as COLOR, so the 0 lands in an int color slot and
# compiles cleanly).
COSMETIC_MEMBERS: dict[tuple[str, str], str] = {
    ("chart", "left_visible_bar_time"):  "chart.left_visible_bar_time has no meaning in a batch backtest (no viewport); emits 0.",
    ("chart", "right_visible_bar_time"): "chart.right_visible_bar_time has no meaning in a batch backtest (no viewport); emits 0.",
    ("chart", "bg_color"): "chart.bg_color has no meaning in a batch backtest (no chart theme); emits a default color.",
    ("chart", "fg_color"): "chart.fg_color has no meaning in a batch backtest (no chart theme); emits a default color.",
}

# Named values only. Calls have their own signatures. The emitter refuses a
# member that no group of builtin constants has.
_CONST_NAMESPACE_MEMBERS = {
    "color": SUPPORTED_COLOR_CONST,
}

# Namespaces whose variables (``earnings.future_eps``) read data that is not
# loaded. Their constants are values like any other.
UNSUPPORTED_NAMESPACE_VARS: dict[str, str] = {
    "dividends": "dividends.* is not available in PineForge — fundamental dividend data is not loaded.",
    "earnings":  "earnings.* is not available in PineForge — fundamental earnings data is not loaded.",
}

# request.security parameter rules.
# Codegen supports symbol/timeframe/expression plus gaps/lookahead (read in
# _eval_security_* emission and forwarded to register_security_eval).
# `currency` converts the requested bar's prices before the expression reads
# them, for any symbol (``_lower_currency``). `ignore_invalid_symbol`
# is registered with a request of another symbol that reads its pinned feed
# (na for a symbol its facts say is invalid); the chart's own symbol is always
# valid, where the flag changes nothing.
# Which arguments there are, and in which places, stands in ``signatures``.
SECURITY_PARAM_ORDER: tuple[str, ...] = tuple(
    sigs.REQUEST_VALUE_FUNCTIONS["security"].param_names)
SECURITY_ALLOWED_PARAMS: frozenset[str] = frozenset(SECURITY_PARAM_ORDER)
SECURITY_MAX_POSITIONAL: int = len(SECURITY_PARAM_ORDER)


def unused_request_argument(name: str, parameter: str) -> tuple[str, str]:
    """The warning for an argument of ``request.<name>`` that the run does not
    act on: said, not dropped without a word."""
    return render_diagnostic("PF-W1557", {"name": f"request.{name}", "parameter": parameter})


# The namespaces whose calls bind to their records in ``signatures`` before
# anything reads an argument. ``ta`` has a walk of its own, and the calls of an
# array, a map or a matrix are bound together with their receiver.
_BOUND_NAMESPACES = frozenset({
    "input", "math", "request", "str", "strategy", "strategy.risk", "syminfo",
})


def _declared_members(namespace: str) -> frozenset[str]:
    """The variables and constants that ``signatures`` has under a built-in name."""
    return frozenset(
        name.split(".")[1] for table in (
            sigs.BUILTIN_VARIABLES, sigs.STRATEGY_VARIABLES, sigs.BARSTATE_VARIABLES,
            sigs.SYMINFO_VARIABLES, sigs.TIMEFRAME_VARIABLES,
        ) for name in table if name.startswith(f"{namespace}.")
    )


# What Pine itself has under each of its names. A library can be imported
# under any of them: Pine's own member comes first, any other member is the
# library's. Compiling ``import TradingView/ta/7`` on TradingView
# links no library (``metaInfo.usedLibs`` stays empty) when the script names
# only built-in ``ta.*`` members, and links it for a library-only name such
# as ``ta.dema``: such an import is a no-op. Every
# other import stays refused.
BUILTIN_NAMESPACE_MEMBERS: dict[str, frozenset[str]] = {
    namespace: frozenset(members).union(CONSTANT_GROUPS.get(namespace, ()))
    for namespace, members in {
        **CONSTANT_GROUPS,
        "array": SUPPORTED_ARRAY,
        "barstate": _declared_members("barstate"),
        "box": SUPPORTED_BOX | {"all"},
        "chart": _declared_members("chart") | {
            "bg_color", "fg_color", "left_visible_bar_time", "point", "right_visible_bar_time",
        },
        "color": SUPPORTED_COLOR_CONST | SUPPORTED_COLOR_FUNC,
        "dividends": {"future_amount", "future_ex_date", "future_pay_date", "gross", "net"},
        "earnings": {
            "actual", "estimate", "future_eps", "future_period_end_time", "future_revenue",
            "future_time", "standardized",
        },
        "font": {"family_default", "family_monospace"},
        "footprint": {
            "buy_volume", "delta", "get_row_by_price", "poc", "rows", "sell_volume",
            "total_volume", "vah", "val",
        },
        "hline": {"style_dashed", "style_dotted", "style_solid"},
        "input": SUPPORTED_INPUT,
        "label": SUPPORTED_LABEL | {"all"},
        "line": SUPPORTED_LINE | {"all"},
        "linefill": SUPPORTED_LINEFILL | {"all"},
        "location": {"abovebar", "absolute", "belowbar", "bottom", "top"},
        "log": SUPPORTED_LOG,
        "map": SUPPORTED_MAP,
        "math": frozenset(sigs.MATH_FUNCTIONS).union(sigs.MATH_CONSTANTS),
        "matrix": SUPPORTED_MATRIX,
        "plot": {
            "linestyle_dashed", "linestyle_dotted", "linestyle_solid", "style_area",
            "style_areabr", "style_circles", "style_columns", "style_cross", "style_histogram",
            "style_line", "style_linebr", "style_stepline", "style_stepline_diamond",
            "style_steplinebr",
        },
        "polyline": {"all", "delete", "new"},
        "request": {
            "currency_rate", "dividends", "earnings", "economic", "financial", "footprint",
            "quandl", "security", "security_lower_tf", "seed", "splits",
        },
        "runtime": SUPPORTED_RUNTIME_FUNC,
        "scale": {"left", "none", "right"},
        "session": sigs.SESSION_FLAG_MEMBERS | {"extended", "regular"},
        "splits": {"denominator", "numerator"},
        "str": sigs.STR_FUNCTIONS,
        "strategy": _declared_members("strategy").union(sigs.STRATEGY_FUNCTIONS, {"risk"}),
        "syminfo": SUPPORTED_SYMINFO | _declared_members("syminfo"),
        "ta": TA_PROPERTY_VARIABLES.union(sigs.TA_FUNCTIONS),
        "table": {
            "all", "cell", "cell_set_bgcolor", "cell_set_height", "cell_set_text",
            "cell_set_text_color", "cell_set_text_font_family", "cell_set_text_formatting",
            "cell_set_text_halign", "cell_set_text_size", "cell_set_text_valign",
            "cell_set_tooltip", "cell_set_width", "clear", "delete", "merge_cells", "new",
            "set_bgcolor", "set_border_color", "set_border_width", "set_frame_color",
            "set_frame_width", "set_position",
        },
        "text": {
            "align_bottom", "align_center", "align_left", "align_right", "align_top",
            "format_bold", "format_italic", "format_none", "wrap_auto", "wrap_none",
        },
        "ticker": {
            "heikinashi", "inherit", "kagi", "linebreak", "modify", "new", "pointfigure",
            "renko", "standard",
        },
        "timeframe": SUPPORTED_TIMEFRAME_FUNC | _declared_members("timeframe"),
        "volume_row": {
            "buy_volume", "delta", "down_price", "has_buy_imbalance", "has_sell_imbalance",
            "sell_volume", "total_volume", "up_price",
        },
    }.items()
}


def import_spelling(node: ImportStmt) -> str:
    """The import as the refusal names it: ``user/name/version [as alias]``."""
    return f"{node.path} as {node.alias}" if node.alias else node.path


def _import_diagnostic(node: ImportStmt) -> tuple[str, str | None]:
    """A reason from the library resolver takes precedence over publisher advice."""
    path = import_spelling(node)
    reason = (node.annotations or {}).get("unresolved_reason")
    if reason:
        return render_diagnostic("PF-E2041", {"import_path": path, "reason": reason})
    if node.user == "TradingView":
        return render_diagnostic("PF-E2108", {
            "library_name": node.name, "import_path": path, "prefix": node.alias or node.name,
        })
    return render_diagnostic("PF-E2040", {"import_path": path})


def import_refusal(node: ImportStmt) -> str:
    return _import_diagnostic(node)[0]


def import_refusal_hint(node: ImportStmt) -> str | None:
    return _import_diagnostic(node)[1]


def import_is_builtin_namespace_no_op(program: Program, node: ImportStmt) -> bool:
    """``node`` imports a library under the name of a built-in namespace
    (its alias, else its own name) and every member the script names through
    that alias -- in a call, a read or a type -- is one of the namespace's
    built-ins, so the library is never linked."""
    alias = node.alias or node.name
    members = BUILTIN_NAMESPACE_MEMBERS.get(alias or "")
    if node.version is None or members is None:
        return False
    named = re.compile(rf"(?<![\w.]){re.escape(alias)}\.(\w+)")

    def type_names(value) -> list[str]:
        if isinstance(value, str):
            return [value]
        if isinstance(value, (list, tuple)):
            return [item for item in value if isinstance(item, str)]
        return []

    stack: list = [program]
    while stack:
        item = stack.pop()
        if isinstance(item, (list, tuple)):
            stack.extend(item)
            continue
        if isinstance(item, dict):
            stack.extend(item.values())
            continue
        if not isinstance(item, (ASTNode, TypeField)):
            continue
        if (isinstance(item, MemberAccess) and isinstance(item.object, Identifier)
                and item.object.name == alias and item.member not in members):
            return False
        hints = [getattr(item, "type_hint", None), getattr(item, "type_name", None)]
        notes = getattr(item, "annotations", None) or {}
        hints += [notes.get("param_type_hints"), notes.get("template_args")]
        for hint in hints:
            for text in type_names(hint):
                if any(m not in members for m in named.findall(text)):
                    return False
        for key, value in vars(item).items():
            if key not in ("loc", "annotations"):
                stack.append(value)
    return True


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _loc(node: ASTNode | None, fallback_file: str) -> SourceLocation:
    if node is not None and getattr(node, "loc", None) is not None:
        return node.loc
    return SourceLocation(file=fallback_file, line=1, col=1, end_col=1)


def _security_gaps_lookahead(node: FuncCall) -> tuple[ASTNode | None, ASTNode | None]:
    """A ``request.security`` call's gaps and lookahead arguments, positional
    or keyword (None where it leaves one out)."""
    gaps = node.kwargs.get("gaps")
    if gaps is None and len(node.args) > 3:
        gaps = node.args[3]
    lookahead = node.kwargs.get("lookahead")
    if lookahead is None and len(node.args) > 4:
        lookahead = node.args[4]
    return gaps, lookahead


def _qualified_name(callee: ASTNode) -> tuple[str | None, str | None]:
    """Return (namespace, function_name) for a call's callee, or (None, None)."""
    if isinstance(callee, Identifier):
        return None, callee.name
    if isinstance(callee, MemberAccess):
        obj = callee.object
        # Single-level: ns.func
        if isinstance(obj, Identifier):
            return obj.name, callee.member
        # Multi-level: foo.bar.baz - flatten left side
        if isinstance(obj, MemberAccess):
            left_ns, left_name = _qualified_name(obj)
            if left_ns is None and left_name is not None:
                return left_name, callee.member
            if left_ns is not None and left_name is not None:
                return f"{left_ns}.{left_name}", callee.member
    return None, None


def _resolve_member_chain(node: ASTNode) -> str | None:
    """Flatten a MemberAccess/Identifier chain into a dotted name."""
    if isinstance(node, Identifier):
        return node.name
    if isinstance(node, MemberAccess):
        left = _resolve_member_chain(node.object)
        if left is None:
            return None
        return f"{left}.{node.member}"
    return None


# ---------------------------------------------------------------------------
# Checker
# ---------------------------------------------------------------------------

class SupportChecker:
    """AST walker that produces Diagnostic objects for unsupported features."""

    # These fields read the run's record of the symbol and are na where it has none.
    _SYMINFO_RUN_FACT_FIELDS: frozenset[str] = frozenset(
        member
        for member, emission in SYMINFO_MEMBER_MAP.items()
        if "get_syminfo_" in emission
    )

    def __init__(self, ast: Program, filename: str = "<input>",
                 given_up=frozenset()) -> None:
        from .function_overloads import separate_builtin_functions

        separate_builtin_functions(ast)
        self._ast = ast
        self._filename = filename
        # The requests that are lowered like one without data, each by its
        # place (external_requests.OpenedRequests).
        self._given_up = given_up
        self._diagnostics: list[Diagnostic] = []
        # Names defined locally so we don't flag them as unknown built-ins.
        self._user_types: set[str] = set()
        self._user_enums: dict[str, frozenset[str]] = {}
        self._user_methods: set[str] = set()
        # Bare functions visible at the current top-level statement.
        self._user_funcs: set[str] = set()
        # Only names keep a past (analyzer/base.py::_visit_Subscript). The past
        # of a drawing in an object's field (``p.a[1]``), which TradingView
        # refuses too (CE10290), would otherwise silently read the current
        # bar's. Track enough lightweight declaration information to reject it
        # before codegen.
        self._udt_drawing_fields: dict[str, set[str]] = {}
        self._var_udt_types: dict[str, str] = {}
        # Each type's field names, for a read of an object whose name is a
        # built-in namespace's, too (_visit_MemberAccess).
        self._udt_field_names: dict[str, frozenset[str]] = {}
        # The ids of another type of chart (``NO_DATA_TICKER_FUNC``).
        self._ids_without_data: list[FuncCall] = []
        # request.footprint calls that are the whole expression of a request
        # of another symbol reading its feed (_lower_foreign_request).
        self._feed_footprints: set[int] = set()
        # Inside a request.security call's arguments (its expression).
        self._security_payload_depth: int = 0
        self._footprints: FootprintValues | bool | None = None
        # Built on the first request with no data: which values reach a trade.
        self._trade_slice: TradeSlice | None = None
        # The helpers a request expression calls (_in_request_expression).
        self._payload_funcs: set[str] | None = None
        # The nodes whose earlier values a subscript reads (_past_is_read).
        self._past_parts: set[int] | None = None
        # Built on the first request: what it takes from the strategy, and what
        # of that is refused already, by place and name (_refuse_the_strategy).
        self._strategy_reads: StrategyReads | None = None
        self._refused_reads: set[tuple] = set()
        # id()s of Identifier/MemberAccess nodes that are the *callee* of a
        # FuncCall. A divergent built-in NAME used as a call target (e.g. the
        # session-aware ``time_close("D")`` function, which is distinct from the
        # bare ``time_close`` variable) must NOT be flagged as a divergent
        # variable read. Populated as _visit_FuncCall descends into children.
        self._callee_node_ids: set[int] = set()
        # Declaration value of each scalar variable (``name = <expr>``), so the
        # request.security symbol check can resolve an aliased symbol through
        # its definition — e.g. ``haTicker = ticker.heikinashi(syminfo.tickerid)``
        # then ``request.security(haTicker, ...)``, or ``reqSym = cond ? other :
        # syminfo.tickerid``. First binding wins (closest to declaration).
        self._scalar_defs: dict[str, ASTNode] = {}
        # EVERY reassignment value bound to a scalar name (``name := <expr>``
        # and the compound forms). A declaration alone does not pin the value a
        # ``request.security`` symbol argument actually carries: the engine is
        # registered with no symbol at all, so an accepted-but-divergent rebind
        # silently backtests the CHART feed. Collected in a whole-AST pre-pass
        # (below) as well as during the visit, so a rebind that lexically
        # FOLLOWS the request.security call cannot slip past.
        self._scalar_rebinds: dict[str, list[ASTNode]] = {}
        self._scalar_rebind_ids: set[int] = set()
        # request.security needs lexical bindings rather than bare names: a
        # function-local `sym := ...` cannot change an unrelated global `sym`.
        # Indexed before the visit so rebinds after a security call count too.
        self._security_symbol_refs: dict[int, object] = {}
        self._security_symbol_defs: dict[object, ASTNode] = {}
        self._security_symbol_rebinds: dict[object, list[ASTNode]] = {}
        self._symbol_answers = BindingMemo()
        self._namespace_calls = NamespaceCalls(ast)
        # User functions by node id, and every call of each by name, so a
        # request.security symbol that is a helper parameter resolves through
        # the arguments of the helper's calls.
        self._user_func_defs: dict[int, FuncDef] = {}
        self._user_func_calls: dict[str, list[FuncCall]] = {}
        self._overloaded_user_funcs: set[str] = set()

    # -- Public API --

    def check(self) -> list[Diagnostic]:
        # Refuse invalid math keywords before declaration folding or unrelated
        # request/visual diagnostics. Keep check() a diagnostic-returning API,
        # and check unused bodies and unselected arms as well.
        keyword_diagnostics = []
        for node, _depth in iter_ast_nodes(self._ast):
            if not isinstance(node, FuncCall) or not node.kwargs:
                continue
            namespace, name = _qualified_name(node.callee)
            if namespace == "math":
                keyword_diagnostics.extend(intrinsic_keyword_diagnostics(
                    sigs.get_intrinsic(namespace, name), node.kwargs,
                    filename=self._filename,
                ))
        if keyword_diagnostics:
            return keyword_diagnostics
        self._index_security_symbol_bindings()
        self._written_types = WrittenTypes(self._ast, self._declaration_of)
        self._collect_user_definitions(self._ast)
        self._collect_user_calls()
        self._collect_scalar_rebinds(self._ast)
        for stmt in self._statements_with_visible_functions(self._ast):
            # The ordinary child walk skips defaults in annotations and
            # TypeField records. Check just their namespace reads here.
            if isinstance(stmt, (FuncDef, MethodDef)):
                for default in (stmt.annotations or {}).get("param_defaults") or ():
                    self._check_default_members(default)
            elif isinstance(stmt, TypeDecl):
                for field in stmt.fields:
                    self._check_default_members(field.default)
            self._visit(stmt)
        self._check_written_timeframes()
        # Every request has its lowering now, which the way of a ticker id asks.
        for call in self._ids_without_data:
            if self._trade_slice is None:
                self._trade_slice = TradeSlice(self._ast)
            shown_only = self._trade_slice.reason(call) is None
            call.annotations = {**(call.annotations or {}),
                                LOWERING_ANNOTATION: "inert" if shown_only else "unpinned"}
        return self._diagnostics

    def check_or_raise(self) -> None:
        diags = self.check()
        errors = [d for d in diags if d.level == Level.ERROR]
        if errors:
            raise CompileError(diags)

    # -- Setup --

    def _record_scalar_rebind(self, node: Assignment) -> None:
        """Remember ``name := <expr>`` (and the compound forms) by name.

        A compound op (``+=``, ``*=``, …) records its right-hand operand, which
        is never a current-symbol expression — so a string-built symbol is
        rejected by the same rule that rejects a plain divergent ``:=``.
        """
        target = node.target
        if not isinstance(target, Identifier) or node.value is None:
            return
        # A set, not a scan of the list: a name reassigned k times would
        # otherwise cost k**2.
        if id(node.value) not in self._scalar_rebind_ids:
            self._scalar_rebind_ids.add(id(node.value))
            self._scalar_rebinds.setdefault(target.name, []).append(node.value)

    def _collect_scalar_rebinds(self, node: ASTNode) -> None:
        """Pre-pass: collect every scalar rebind anywhere in the AST.

        The visit walks top-level statements in source order, so a rebind that
        FOLLOWS a ``request.security`` call would otherwise never be seen by
        that call's symbol check. Collecting up front is strictly fail-closed:
        it can only add rejections, never remove one.
        """
        if isinstance(node, Assignment):
            self._record_scalar_rebind(node)
        for value in vars(node).values():
            if isinstance(value, ASTNode):
                self._collect_scalar_rebinds(value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, ASTNode):
                        self._collect_scalar_rebinds(item)
            elif isinstance(value, dict):
                for item in value.values():
                    if isinstance(item, ASTNode):
                        self._collect_scalar_rebinds(item)

    def _collect_user_calls(self) -> None:
        """Index the user functions and every call of each, anywhere."""
        names: dict[str, int] = {}
        for stmt in self._ast.body:
            if isinstance(stmt, FuncDef):
                self._user_func_defs[id(stmt)] = stmt
                names[stmt.name] = names.get(stmt.name, 0) + 1
        self._overloaded_user_funcs = {n for n, count in names.items() if count > 1}
        stack: list = [self._ast]
        while stack:
            item = stack.pop()
            if isinstance(item, (list, tuple)):
                stack.extend(item)
                continue
            if isinstance(item, dict):
                stack.extend(item.values())
                continue
            if not isinstance(item, ASTNode):
                continue
            if (isinstance(item, FuncCall) and isinstance(item.callee, Identifier)
                    and item.callee.name in names):
                self._user_func_calls.setdefault(item.callee.name, []).append(item)
            stack.extend(value for key, value in vars(item).items()
                         if key not in ("loc", "annotations"))

    def _index_security_symbol_bindings(self) -> None:
        """Bind symbol reads and every ``:=`` to their lexical declaration.

        Declarations in a function, branch or loop body shadow outer names;
        reassignments without a local declaration resolve outwards. The
        whole-block index keeps later rebinds visible to an earlier security
        call, matching the existing conservative check.
        """
        def resolve(name: str, scopes: tuple[dict[str, object], ...]) -> object | None:
            for scope in reversed(scopes):
                if name in scope:
                    return scope[name]
            return None

        def walk_value(value: object, scopes: tuple[dict[str, object], ...]) -> None:
            if isinstance(value, ASTNode):
                walk(value, scopes)
            elif isinstance(value, (list, tuple)):
                for item in value:
                    walk_value(item, scopes)
            elif isinstance(value, dict):
                for item in value.values():
                    walk_value(item, scopes)

        def block(statements: list, scopes: tuple[dict[str, object], ...],
                  binders: dict[str, object] | None = None) -> None:
            scope = dict(binders or {})
            for stmt in statements:
                if isinstance(stmt, VarDecl) and stmt.name:
                    binding = id(stmt)
                    scope.setdefault(stmt.name, binding)
                    if stmt.value is not None:
                        self._security_symbol_defs[binding] = stmt.value
                elif isinstance(stmt, TupleAssign):
                    for name in stmt.names:
                        scope.setdefault(name, ("tuple", id(stmt), name))
            nested = (*scopes, scope)
            for stmt in statements:
                walk_value(stmt, nested)

        def walk(node: ASTNode, scopes: tuple[dict[str, object], ...]) -> None:
            if isinstance(node, Identifier):
                binding = resolve(node.name, scopes)
                if binding is not None:
                    self._security_symbol_refs[id(node)] = binding
                return
            if isinstance(node, Assignment):
                if isinstance(node.target, Identifier) and node.value is not None:
                    binding = resolve(node.target.name, scopes)
                    if binding is not None:
                        self._security_symbol_rebinds.setdefault(binding, []).append(node.value)
                walk_value(node.target, scopes)
                walk_value(node.value, scopes)
                return
            if isinstance(node, (FuncDef, MethodDef)):
                params = {name: ("param", id(node), name) for name in node.params}
                block(node.body, scopes, params)
                return
            if isinstance(node, IfStmt):
                walk_value(node.condition, scopes)
                block(node.body, scopes)
                block(node.else_body, scopes)
                return
            if isinstance(node, ForStmt):
                for value in (node.start, node.end, node.step):
                    walk_value(value, scopes)
                block(node.body, scopes, {node.var: ("loop", id(node), node.var)})
                return
            if isinstance(node, ForInStmt):
                walk_value(node.iterable, scopes)
                names = [node.var] if node.var else list(node.vars or ())
                block(node.body, scopes, {
                    name: ("loop", id(node), name) for name in names
                })
                return
            if isinstance(node, WhileStmt):
                walk_value(node.condition, scopes)
                block(node.body, scopes)
                return
            if isinstance(node, SwitchStmt):
                walk_value(node.expr, scopes)
                for case_expr, body in node.cases:
                    walk_value(case_expr, scopes)
                    block(body, scopes)
                block(node.default_body, scopes)
                return
            for value in vars(node).values():
                walk_value(value, scopes)

        block(self._ast.body, ())

    def _statements_with_visible_functions(self, ast: Program) -> Iterator[ASTNode]:
        # Analyzer._visit_Program visits in source order, and _visit_FuncDef
        # registers each function before visiting its body.
        self._user_funcs.clear()
        for stmt in ast.body:
            if isinstance(stmt, FuncDef):
                self._user_funcs.add(stmt.name)
            yield stmt

    def _collect_user_definitions(self, ast: Program) -> None:
        for stmt in self._statements_with_visible_functions(ast):
            if isinstance(stmt, TypeDecl):
                self._user_types.add(stmt.name)
                self._udt_field_names[stmt.name] = frozenset(field.name for field in stmt.fields)
                drawing_fields = {
                    field.name
                    for field in stmt.fields
                    if self._type_name_contains_drawing(field.type_name)
                }
                if drawing_fields:
                    self._udt_drawing_fields[stmt.name] = drawing_fields
            elif isinstance(stmt, EnumDecl):
                self._user_enums[stmt.name] = frozenset(stmt.members)
            elif isinstance(stmt, MethodDef):
                self._user_methods.add(stmt.name)

        # Constructor checks alone are insufficient: a typed ``na``
        # declaration, UDT field, or unused callable parameter can introduce
        # the same unsupported runtime shape without ever calling map.new() or
        # matrix.new().  Validate every declared type boundary so unsupported
        # shapes fail with a Pine source diagnostic instead of a generated-C++
        # static_assert.
        for stmt in ast.body:
            if isinstance(stmt, TypeDecl):
                for field in stmt.fields:
                    self._validate_declared_type_hint(
                        stmt,
                        field.type_name,
                        context=f"field '{stmt.name}.{field.name}'",
                    )
            elif isinstance(stmt, (FuncDef, MethodDef)):
                hints = (
                    (getattr(stmt, "annotations", None) or {})
                    .get("param_type_hints")
                    or []
                )
                for index, param_name in enumerate(stmt.params):
                    hint = hints[index] if index < len(hints) else None
                    if hint:
                        self._validate_declared_type_hint(
                            stmt,
                            hint,
                            context=f"parameter '{param_name}'",
                        )

    @staticmethod
    def _split_declared_type_args(text: str) -> list[str]:
        """Split ``K,V`` while preserving nested generic arguments."""
        args: list[str] = []
        current: list[str] = []
        depth = 0
        for char in text:
            if char == "<":
                depth += 1
            elif char == ">":
                depth -= 1
            if char == "," and depth == 0:
                args.append("".join(current))
                current = []
            else:
                current.append(char)
        if current:
            args.append("".join(current))
        return args

    def _refuse_map_function(self, node: ASTNode, name: str) -> None:
        self._err(node, f"map.{name}(...) is not implemented in PineForge runtime.")

    def _check_map_key(self, node: ASTNode, parts: list[str]) -> None:
        if (parts and parts[0] not in _SUPPORTED_MAP_KEY_TYPES
                and parts[0] not in self._user_enums):
            name = f"new<{', '.join(parts)}>"
            self._refuse_map_function(node, name)

    def _is_value_type(self, name: str) -> bool:
        """Whether ``name`` is the type of one value, which an array, a map
        and a matrix hold alike. A collection of values is none."""
        return (name in VALUE_TYPES or name in self._user_types
                or name in self._user_enums)

    def _validate_declared_type_hint(
        self,
        node: ASTNode,
        type_name: str | None,
        *,
        context: str,
    ) -> None:
        """Fail closed for runtime collection limits at every type boundary."""
        if not type_name:
            return
        compact = str(type_name).replace(" ", "")
        if compact.endswith("[]"):
            compact = f"array<{compact[:-2]}>"

        if compact.startswith("map<") and compact.endswith(">"):
            parts = self._split_declared_type_args(compact[4:-1])
            if len(parts) != 2:
                return
            self._check_map_key(node, parts)
            value_type = parts[1]
            if not self._is_value_type(value_type):
                self._err(
                    node,
                    f"{context}: the value type of a map must be a type of Pine or of the "
                    "script, and not another collection.",
                )
            return

        if compact.startswith("matrix<") and compact.endswith(">"):
            element_type = compact[len("matrix<"):-1]
            if "<" in element_type:
                self._err(
                    node,
                    f"matrix<{element_type}>: nested collection element types "
                    "not supported in v1.",
                )
                return

        # Arrays are recursively checkpointed and may contain valid maps, but
        # the nested map still has the same key/value boundary.
        if compact.startswith("array<") and compact.endswith(">"):
            self._validate_declared_type_hint(
                node,
                compact[len("array<"):-1],
                context=context,
            )

    def _declaration_of(self, node: Identifier) -> tuple[int, str] | None:
        """The declaration a read is bound to, in ``WrittenTypes``' form."""
        binding = self._security_symbol_refs.get(id(node))
        if isinstance(binding, tuple):
            return binding[1:]
        return None if binding is None else (binding, node.name)

    def _calls_visual_namespace(self, callee: ASTNode) -> bool:
        """``table.cell`` and the like: a function of a visual namespace, not
        a method of the script's own value of that name."""
        if not (isinstance(callee, MemberAccess) and isinstance(callee.object, Identifier)
                and callee.object.name in SKIP_NAMESPACES
                and id(callee.object) not in self._security_symbol_refs):
            return False
        if callee.object.name == "table" and callee.member in TABLE_CHANGES:
            if self._trade_slice is None:
                self._trade_slice = TradeSlice(self._ast)
            return not self._trade_slice.observes_tables
        return True

    def _starts_at_script_name(self, callee: ASTNode | None) -> bool:
        """The callee starts at a value or a type of the script, which hides
        the built-in namespace of the same name (``log.twice()`` with
        ``log = close``)."""
        while isinstance(callee, MemberAccess):
            callee = callee.object
        return isinstance(callee, Identifier) and (
            id(callee) in self._security_symbol_refs
            or callee.name in self._user_types or callee.name in self._user_enums)

    def _visual_name_binds_user_function(self, callee: ASTNode) -> bool:
        # Analyzer._visit_FuncCall handles SKIP_FUNCS before looking up a
        # bare name in the definitions visited so far.
        return (isinstance(callee, Identifier)
                and callee.name not in SKIP_FUNCS
                and callee.name in self._user_funcs)

    @staticmethod
    def _type_name_contains_drawing(type_name: str | None) -> bool:
        if not type_name:
            return False
        compact = str(type_name).replace(" ", "")
        if compact.endswith("[]"):
            compact = f"array<{compact[:-2]}>"
        if compact in _DRAWING_TYPE_NAMES:
            return True
        return any(f"<{drawing}>" in compact for drawing in _DRAWING_TYPE_NAMES)

    def _is_current_bar_subscript(self, node: Subscript) -> bool:
        return constant_number(self, self._ast, node.index) == 0

    # -- Diagnostic emission --

    def _err(self, node: ASTNode | None, message: str, hint: str | None = None) -> None:
        """Refuse the form at ``node``, wherever it stands."""
        self._diagnostics.append(Diagnostic(
            level=Level.ERROR,
            phase=Phase.ANALYZER,
            location=_loc(node, self._filename),
            message=message,
            hint=hint,
        ))

    def _warn(self, node: ASTNode | None, message: str, hint: str | None = None) -> None:
        self._diagnostics.append(Diagnostic(
            level=Level.WARNING,
            phase=Phase.ANALYZER,
            location=_loc(node, self._filename),
            message=message,
            hint=hint,
        ))

    def _note(self, node: ASTNode | None, message: str, hint: str | None = None) -> None:
        self._diagnostics.append(Diagnostic(
            level=Level.NOTE,
            phase=Phase.ANALYZER,
            location=_loc(node, self._filename),
            message=message,
            hint=hint,
        ))

    def _reject_if_in(
        self,
        table: dict,
        key,
        node: ASTNode,
        msg_fmt: Callable[[object, str], str],
        hint: str | None = None,
    ) -> bool:
        """Look ``key`` up in ``table``; if present, emit an error built from
        ``msg_fmt(key, table[key])``, visit children, and return True. Otherwise
        return False so the caller can fall through to later checks.

        Consolidates the near-identical lookup+emit blocks that dispatch the
        UNSUPPORTED_* tables in _visit_FuncCall / _visit_MemberAccess.
        """
        if key not in table:
            return False
        self._err(node, msg_fmt(key, table[key]), hint=hint)
        self._visit_children(node)
        return True

    # -- Visitor dispatch --

    def _visit(self, node: ASTNode | None) -> None:
        if node is None:
            return
        method = getattr(self, f"_visit_{type(node).__name__}", None)
        if method is not None:
            method(node)
            return
        self._visit_children(node)

    def _visit_children(self, node: ASTNode) -> None:
        for value in vars(node).values():
            if isinstance(value, ASTNode):
                self._visit(value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, ASTNode):
                        self._visit(item)
            elif isinstance(value, dict):
                for item in value.values():
                    if isinstance(item, ASTNode):
                        self._visit(item)

    # -- Specific visitors --

    @staticmethod
    def _param_is_provided(node: FuncCall, namespace: str | None, func_name: str, param_name: str) -> bool:
        if param_name in node.kwargs:
            return True
        param_names = sigs.get_param_names(namespace, func_name) or []
        try:
            idx = param_names.index(param_name)
        except ValueError:
            return False
        return idx < len(node.args)

    @staticmethod
    def _is_color_constant_or_builder(expr: ASTNode) -> bool:
        """True when ``expr`` is a Pine color literal/builder safe to feed
        into the codegen's packed-int input route.

        Accepts:
          * ``color.<const>``  (e.g. ``color.red``)
          * ``color.new(...)`` / ``color.rgb(...)`` builder calls
          * ``ColorLiteral``   (#rrggbb syntax)
        """
        if isinstance(expr, ColorLiteral):
            return True
        if isinstance(expr, MemberAccess) and isinstance(expr.object, Identifier):
            if expr.object.name == "color":
                return True
        if isinstance(expr, FuncCall):
            ns, name = _qualified_name(expr.callee)
            if ns == "color" and name in ("new", "rgb"):
                return True
        return False

    def _constants(self) -> ConstantResolver:
        resolver = getattr(self, "_constant_default_resolver", None)
        if resolver is None:
            resolver = self._constant_default_resolver = ConstantResolver(self._ast)
        return resolver

    def _check_input_color_defval(self, node: FuncCall) -> None:
        """input.color: reject defvals that aren't a color constant/builder."""
        defval = node.args[0] if node.args else node.kwargs.get("defval")
        if not self._is_color_constant_or_builder(defval):
            if self._constants().input_default(node) is not None:
                return
            self._err(
                node,
                "input.color(...) defval must be a color constant "
                "(color.red, ...), a color literal (#rrggbb), or a "
                "color.new(...) / color.rgb(...) builder. Arbitrary "
                "expressions are not supported: the engine has no color "
                "helper, so codegen routes input.color through the int "
                "getter — any non-color defval would silently store a "
                "numeric value with no color encoding.",
                hint="Replace the defval with color.<name> or color.new(...).",
            )

    def _check_input_source_defval(self, node: FuncCall) -> None:
        """input.source: reject defvals that aren't a native chart series.

        PineForge restricts input.source strictly to native OHLCV series
        (open/high/low/close/volume/hl2/hlc3/ohlc4/hlcc4) — the engine's
        runtime override (get_input_source) can only resolve to those base
        series. User series, computed expressions, and indicator outputs
        have no resolvable backing series; without this guard codegen would
        bind to the close fallback, silently using the wrong series."""
        defval = node.args[0] if node.args else node.kwargs.get("defval")
        if not (isinstance(defval, Identifier)
                and defval.name in INPUT_SOURCE_SERIES_IDS):
            self._err(
                node,
                "input.source(...) defval must be a native chart series "
                "(open, high, low, close, volume, hl2, hlc3, ohlc4, hlcc4). "
                "User series, computed expressions, and indicator outputs "
                "are not supported: input.source is restricted to native "
                "OHLCV series.",
                hint="Use one of: close, open, high, low, hl2, hlc3, ohlc4.",
            )

    def _visit_StrategyDecl(self, node: StrategyDecl) -> None:
        kind = (node.annotations or {}).get("decl_kind", "strategy")
        if kind != "strategy":
            self._err(
                node,
                f"{kind}() declarations are not supported; PineForge runs strategies only.",
                hint="Replace the declaration with strategy(...) and add explicit entry/exit calls.",
            )
        self._visit_children(node)

    def _visit_ImportStmt(self, node: ImportStmt) -> None:
        if not import_is_builtin_namespace_no_op(self._ast, node):
            self._err(node, import_refusal(node), hint=import_refusal_hint(node))

    def _visit_VarDecl(self, node: VarDecl) -> None:
        self._check_tuple_literal_value(node.value)
        if node.name and node.value is not None:
            self._scalar_defs.setdefault(node.name, node.value)
        if node.type_hint in self._user_types:
            self._var_udt_types[node.name] = node.type_hint
        elif isinstance(node.value, FuncCall):
            ns, name = _qualified_name(node.value.callee)
            if name == "new" and ns in self._user_types:
                self._var_udt_types[node.name] = ns
        decl_hint = str(node.type_hint).replace(" ", "") if node.type_hint else None
        if decl_hint:
            self._validate_declared_type_hint(
                node,
                decl_hint,
                context=f"variable '{node.name}'",
            )
        # ``varip`` is supported: a historical bar executes once, so it keeps
        # its value like ``var``, and codegen leaves it out of the
        # calc_on_order_fills rollback (``_varip_state_member_names``).
        self._visit_children(node)

    def _visit_Assignment(self, node: Assignment) -> None:
        if isinstance(node.target, TupleLiteral):
            # ``[p, q] := f()`` reached the C++ as an assignment to a
            # temporary tuple, a silent no-op. TradingView rejects it
            # ("Syntax error at input ':='", CE10156): a tuple is declared
            # with ``=`` only.
            self._err(
                node,
                f"Tuple reassignment [..] {node.op} is not Pine syntax: "
                "TradingView declares a tuple with '=' and has no tuple "
                "reassignment.",
                hint="Declare new names with [a, b] = f(), then reassign "
                     "each variable on its own line.",
            )
            self._visit_children(node)
            return
        self._check_tuple_literal_value(node.value)
        # ``_scalar_defs`` records only the DECLARATION, so a later ``:=``
        # rebind used to be invisible to the request.security symbol check.
        # (``check`` also pre-collects these; recording here keeps the visit
        # self-consistent for any caller that drives visitors directly.)
        self._record_scalar_rebind(node)
        self._visit_children(node)

    def _check_tuple_literal_value(self, value) -> None:
        """Refuse a tuple literal or a ternary of tuples as a declaration's
        or reassignment's value.

        TradingView takes a tuple literal only as a function's or an
        if/switch arm's value and as a request.security expression:
        ``[a, b] = [close, open]`` and ``t = [close, open]`` are "Syntax
        error at input '['" (CE10156), ``[a, b] = c ? [x, y] : [y, x]`` is
        "Ternary operations cannot return tuples" (TradingView compile check). The
        tuple declarations reached the C++ as a dropped statement ("/*
        unsupported tuple assignment */", their names left at 0), the plain
        declaration a tuple assigned to a double.
        """
        if isinstance(value, TupleLiteral):
            self._err(
                value,
                "A tuple literal [..] cannot be a variable's value: TradingView "
                "rejects it here (Syntax error at input '[', CE10156). A tuple "
                "is only a function's or an if/switch arm's value or a "
                "request.security expression.",
                hint="Declare each variable on its own line (a = x, b = y), or "
                     "return the tuple from a function: f() => [x, y], then "
                     "[a, b] = f().",
            )
        elif isinstance(value, Ternary) and self._ternary_yields_tuple(value):
            self._err(
                value,
                "A ternary cannot return a tuple: TradingView rejects "
                "[a, b] = c ? [..] : [..] (\"Ternary operations cannot return "
                "tuples\").",
                hint="Select the tuple with an if or switch: [a, b] = if c, "
                     "each arm ending in its tuple.",
            )

    @classmethod
    def _ternary_yields_tuple(cls, node) -> bool:
        return any(
            isinstance(arm, TupleLiteral)
            or (isinstance(arm, Ternary) and cls._ternary_yields_tuple(arm))
            for arm in (node.true_val, node.false_val)
        )

    def _visit_TupleAssign(self, node: TupleAssign) -> None:
        self._check_tuple_literal_value(node.value)
        if isinstance(node.value, FuncCall):
            ns, name = _qualified_name(node.value.callee)
            if ns == "ta" and name == "stoch":
                self._err(
                    node.value,
                    "ta.stoch(...) returns a single series in PineForge; tuple destructuring is not supported.",
                    hint="Use k = ta.stoch(...) and compute smoothing separately if needed.",
                )
        self._visit_children(node)

    def _visit_Subscript(self, node: Subscript) -> None:
        # Best-effort defensive guard. This is not a full expression type
        # checker; it catches the known dangerous surface (UDT vars with
        # drawing fields) without trying to prove every nested or
        # parameter-passed UDT expression. A proven zero is current-bar in Pine and
        # safe to leave to codegen's existing current-value behavior.
        if isinstance(node.object, MemberAccess) and isinstance(node.object.object, Identifier):
            var_name = node.object.object.name
            udt_name = self._var_udt_types.get(var_name)
            if (udt_name is not None and node.object.member in self._udt_drawing_fields.get(udt_name, set())
                    and not self._is_current_bar_subscript(node)):
                self._err(
                    node,
                    "History references on UDT drawing fields are not supported in PineForge.",
                    hint=(
                        f"{var_name}.{node.object.member}[...] would be read as the current-bar field, "
                        "not prior-bar history. Copy the field to a bare drawing variable first, "
                        "or remove the history reference."
                    ),
                )
        self._visit_children(node)

    def _refuse_history_member(self, node: MemberAccess) -> None:
        """A field read or a method call written straight after the
        history-referencing operator: TradingView refuses ``c[1].v``
        ("User variable identifiers should not contain '.'", CE10011) and
        ``b[1].get_top()`` (CE10010), and takes the history reference in
        parentheses, ``(c[1]).v``, which reads the field of the object the
        variable held (fixtures/udt_history_tv)."""
        history = node.object
        receiver = "x[k]"
        if (isinstance(history, Subscript)
                and isinstance(history.object, Identifier)
                and isinstance(history.index, (NumberLiteral, Identifier))):
            index = (history.index.name if isinstance(history.index, Identifier)
                     else history.index.value)
            receiver = f"{history.object.name}[{index}]"
        if id(node) in self._callee_node_ids:
            self._err(
                node,
                f"{receiver}.{node.member}(): TradingView refuses a method "
                "call straight after the history-referencing operator "
                "(CE10010; CE10011 after an array's or a matrix's history).",
                hint=f"Call the method on the history reference in "
                     f"parentheses: ({receiver}).{node.member}().",
            )
            return
        self._err(
            node,
            f"{receiver}.{node.member}: TradingView refuses a field read "
            "straight after the history-referencing operator (CE10011: "
            "\"User variable identifiers should not contain '.'\").",
            hint=f"Read the field of the history reference in parentheses: "
                 f"({receiver}).{node.member}.",
        )

    def _visit_FuncCall(self, node: FuncCall) -> None:
        ns, name = _qualified_name(node.callee)

        # Mark the callee so the generic child-walk does not treat a divergent
        # built-in *function* name (e.g. ``time_close("D")``) as a divergent
        # *variable* read. The call's own semantics are validated here.
        if node.callee is not None:
            self._callee_node_ids.add(id(node.callee))

        if ns is None and name is None:
            self._visit_children(node)
            return

        full = f"{ns}.{name}" if ns else name
        if ns == "request" and not self._starts_at_script_name(node.callee):
            self._refuse_the_strategy(node)
        keyword_diagnostics = intrinsic_keyword_diagnostics(
            sigs.get_intrinsic(ns, name) or sigs.get_intrinsic(None, full), node.kwargs,
            filename=self._filename, dialect=self._ast.dialect,
        )
        self._diagnostics.extend(keyword_diagnostics)
        if keyword_diagnostics:
            self._visit_children(node)
            return

        # The footprint another symbol's feed carries: the column of the
        # request.security whose whole expression this is.
        if id(node) in self._feed_footprints:
            node.annotations = {**(node.annotations or {}),
                                FOOTPRINT_COLUMN_ANNOTATION: footprint_column(node)}
            self._visit_children(node)
            return

        # A request PineForge has no data for: na when its value reaches
        # display sinks only, else its recorded series, or a deferred
        # refusal when no key names it.
        if ns == "request" and name in NO_DATA_REQUEST_FUNCS:
            if name == "footprint":
                self._lower_no_data_request(node, node, NO_DATA_REQUEST_FUNC[full])
            else:
                self._lower_recorded_request(node, NO_DATA_REQUEST_FUNC[full])
            self._visit_children(node)
            return

        # A footprint value is its delta (external_requests.read_footprint_deltas):
        # every other member is refused by name.
        footprint = self._footprint_member(node)
        if footprint is not None:
            if footprint != "delta":
                self._err(
                    node, f"footprint.{footprint}(...) is not supported.",
                    hint=("PineForge reads a footprint's delta() only: the "
                          "fp_delta_<ticks>_<va> column of the feed a requests manifest pins "
                          "for the symbol requested."))
            # Derived from the general path (no special case); no TradingView reading; internal: no visible output
            self._visit(node.callee.object)
            for arg in (*node.args, *node.kwargs.values()):
                self._visit(arg)
            return

        # ``X.f(...)`` of the script's own value or type X is a method of it: no
        # rule for a built-in function holds. Beside ``float math`` the call
        # ``math.abs(math)`` still means the function of the namespace.
        if (ns is not None and self._starts_at_script_name(node.callee) and not (
                self._namespace_calls.names_function(node)
                and node.callee.object.name not in self._user_types
                and node.callee.object.name not in self._user_enums)):
            self._visit_children(node)
            return

        # The chart's own id with no data setting is the id as it was.
        if full == "ticker.modify" and keeps_chart_id(self._request_value_index(), node):
            self._visit_children(node)
            return

        # A namespace has a fixed set of functions. A call of any other name is
        # refused below.
        if full in NO_DATA_TICKER_FUNC:
            self._warn(node, f"{full}(...) is not supported.", hint=NO_DATA_TICKER_FUNC[full])
            self._ids_without_data.append(node)
            self._visit_children(node)
            return

        if full == "ticker.new":
            from .method_binding import MethodBindError
            try:
                bind_ticker_new(node)
            except MethodBindError as exc:
                self._err(node, str(exc))
            self._visit_children(node)
            return

        # Heikin-Ashi: supported for the chart's OWN symbol only. The engine
        # applies the HA candle transform inside the same-symbol security eval
        # (request.security(ticker.heikinashi(syminfo.tickerid), ...)); a
        # cross-symbol HA construction (an alternate symbol's candles) is not.
        if full == "ticker.heikinashi":
            arg0 = node.args[0] if node.args else node.kwargs.get("symbol")
            if arg0 is None or not self._is_current_symbol_expr(arg0):
                self._err(
                    node,
                    "ticker.heikinashi(...) is supported only for the chart's own symbol.",
                    hint=(
                        "Pass syminfo.tickerid: PineForge applies the Heikin-Ashi candle "
                        "transform to the chart symbol inside request.security, but cannot "
                        "load an alternate symbol's HA candles."
                    ),
                )
            self._visit_children(node)
            return

        # A script value hides a namespace only at its own uses. Check the
        # call here even if a plot or table will discard its result. Some
        # members, such as syminfo.prefix, have both a value and a function.
        record = self._signature_record(node)
        if record is not None:
            if not self._check_builtin_arguments(node, record):
                self._visit_children(node)
                return
            if numbered_names(record, node) and logged_in_order(node) is None:
                self._warn(expr_start(node), *render_diagnostic("PF-W1558", {"name": full}))
        elif (full in sigs.SYMINFO_VARIABLES
              or (ns == "math" and name in sigs.MATH_CONSTANTS)):
            self._err(name_span(node), *render_diagnostic("PF-E5108", {"name": full}))
            self._visit_children(node)
            return

        # The other requests without data ask for a symbol of their own.
        if ns == "request" and name in ABSENT_REQUEST_FUNCS:
            self._lower_no_data_request(
                node, node,
                "PineForge backtests load the chart's symbol only "
                "(syminfo.tickerid).")
            self._visit_children(node)
            return

        # Bare color casts preserve values while retaining the visual warning.
        if ns is None and name in COSMETIC_BARE_FUNCS:
            self._warn(node, COSMETIC_BARE_FUNCS[name])
            self._visit_children(node)
            return

        # Whole-namespace rejections (e.g. footprint.*, volume_row.*).
        if ns is not None and self._reject_if_in(
            UNSUPPORTED_NAMESPACES,
            ns,
            node,
            lambda k, v: f"{full}: {v}",
            hint="Remove the call or replace it with native OHLCV-based logic.",
        ):
            return

        # Bare barssince() — codegen emits 0 (broken).
        if ns is None and name == "library":
            self._err(
                node,
                "library() declarations are not supported; PineForge runs strategies only.",
                hint="Use strategy(...) and inline or pre-expand library code before uploading.",
            )
            self._visit_children(node)
            return

        # Bare barssince() — codegen emits 0 (broken).
        if ns is None and name == "barssince":
            self._err(
                node,
                "Bare barssince(...) is broken in PineForge codegen.",
                hint="Use ta.barssince(...) instead.",
            )
            self._visit_children(node)
            return

        # ta.sum — not a real Pine identifier.
        if ns == "ta" and name == "sum":
            self._err(
                node,
                "ta.sum is not a PineScript v6 function.",
                hint="Use math.sum(...) instead.",
            )
            self._visit_children(node)
            return

        if ns == "ta" and name in TA_PROPERTY_VARIABLES:
            self._err(
                node,
                f"ta.{name} is a PineScript v6 variable, not a function.",
                hint=f"Use ta.{name} without parentheses.",
            )
            self._visit_children(node)
            return

        if ns == "strategy.closedtrades":
            if name not in CLOSED_TRADE_ACCESSOR_METHODS:
                self._err(node, f"{full}(...) is not implemented in PineForge runtime.")
                self._visit_children(node)
                return
        if ns == "strategy.opentrades":
            if name not in OPEN_TRADE_ACCESSOR_METHODS:
                hint = None
                if name in CLOSED_TRADE_ACCESSOR_METHODS:
                    hint = (
                        f"strategy.opentrades has no '{name}' accessor in Pine v6 "
                        f"(it only exists on strategy.closedtrades)."
                    )
                self._err(node, f"{full}(...) is not implemented in PineForge runtime.", hint=hint)
                self._visit_children(node)
                return

        if ns == "strategy" and name not in sigs.STRATEGY_FUNCTIONS:
            self._err(node, f"strategy.{name}(...) is not implemented in PineForge runtime.")
            self._visit_children(node)
            return

        # request.security strictness.
        if full == "request.security":
            self._check_request_security(node)
            self._security_payload_depth += 1
            try:
                self._visit_children(node)
            finally:
                self._security_payload_depth -= 1
            return
        # request.security_lower_tf — analyzer/codegen handle parameter validation
        # and element-type rejection (UDT/color/string).
        if full == "request.security_lower_tf":
            self._check_request_symbol(node)
            self._lower_currency(node)
            self._visit_children(node)
            return
        if ns == "request" and name in sigs.REQUEST_FUNCTIONS:
            # The host rate and currency pair are known only when evaluated.
            self._visit_children(node)
            return
        if ns == "request":
            self._err(
                node,
                f"{full}(...) is not supported. Only request.security(...) and request.security_lower_tf(...) are available in PineForge.",
                hint="External request feeds and other request.* variants are intentionally unavailable.",
            )
            self._visit_children(node)
            return

        # strategy.risk.* is partially supported by codegen/runtime for common
        # risk limits. Warn because TradingView risk semantics are broad and
        # not every edge case is modeled exactly.
        if ns == "strategy.risk":
            self._warn(
                node,
                f"strategy.risk.{name}(...) has partial PineForge runtime support.",
                hint="Verify risk behavior against PineForge results; unsupported risk edge cases may diverge from TradingView.",
            )
            self._visit_children(node)
            return

        if ns == "strategy" and name in STRATEGY_UNSUPPORTED_PARAMS:
            for param_name in sorted(STRATEGY_UNSUPPORTED_PARAMS[name]):
                if self._param_is_provided(node, "strategy", name, param_name):
                    warn_node = node.kwargs.get(param_name, node)
                    self._warn(
                        warn_node,
                        f"strategy.{name} parameter '{param_name}' is not supported by PineForge and is ignored.",
                    )
        if ns == "strategy" and name == "exit":
            for param_name, text in exit_alert_texts(node).items():
                self._warn(
                    text,
                    f"strategy.exit parameter '{param_name}' sends no alert in PineForge, but its text is part of the order, as the comment is.",
                )

        # Unknown functions. Codegen refuses them too.
        if ns == "ta" and name not in SUPPORTED_TA:
            self._err(node, f"ta.{name}(...) is not implemented in PineForge runtime.")
            self._visit_children(node)
            return
        if ns == "ta":
            self._check_ta_arguments(node, name)
        if ns == "math" and name not in SUPPORTED_MATH:
            self._err(node, f"math.{name}(...) is not implemented in PineForge runtime.")
            self._visit_children(node)
            return
        if ns == "str" and name not in SUPPORTED_STR:
            self._err(node, f"str.{name}(...) is not implemented in PineForge runtime.")
            self._visit_children(node)
            return
        if ns == "input" and name not in SUPPORTED_INPUT:
            self._err(node, f"input.{name}(...) is not implemented in PineForge runtime.")
            self._visit_children(node)
            return
        if ns == "input" and name == "color":
            # The engine has no get_input_color helper; codegen routes
            # input.color through get_input_int with the defval emitted as
            # a packed RGBA int. That is only meaningful when the defval
            # itself is a color literal or builder. An arbitrary int/identifier
            # would silently bind a numeric value with no color encoding,
            # producing wrong-colored UI (or worse, ambiguous state if the
            # value is ever passed back to a color-aware sink).
            self._check_input_color_defval(node)
        if ns == "input" and name == "source":
            # input.source is restricted to native OHLCV series — the engine
            # can only resolve a runtime override to a native base series.
            self._check_input_source_defval(node)
        if ns == "timeframe" and name not in SUPPORTED_TIMEFRAME_FUNC:
            self._err(node, f"timeframe.{name}(...) is not implemented in PineForge runtime.")
            self._visit_children(node)
            return
        if ns == "color" and name not in SUPPORTED_COLOR_FUNC:
            self._err(node, f"color.{name}(...) is not implemented in PineForge runtime.")
            self._visit_children(node)
            return
        if ns == "runtime" and name not in SUPPORTED_RUNTIME_FUNC:
            self._err(node, f"runtime.{name}(...) is not implemented in PineForge runtime.")
            self._visit_children(node)
            return
        if ns == "log" and name not in SUPPORTED_LOG:
            self._err(node, f"log.{name}(...) is not implemented in PineForge runtime.")
            self._visit_children(node)
            return
        if ns == "array" and name not in SUPPORTED_ARRAY:
            self._err(node, f"array.{name}(...) is not implemented in PineForge runtime.")
            self._visit_children(node)
            return
        if ns == "array" and (name == "new" or name in ARRAY_NEW_CTORS):
            bind_array_constructor_arguments(node, name)
        if ns == "array" and name in ("new", "from"):
            # The element type names a C++ type in the emitted default
            # initialiser; it must be a Pine type, never arbitrary text.
            targs = (getattr(node.callee, "annotations", None) or {}).get("template_args") or []
            targs = [str(t).replace(" ", "") for t in targs]
            if targs:
                t = targs[0]
                if "<" not in t and ">" not in t and not self._is_value_type(t):
                    self._err(node, *render_diagnostic("PF-E5105", {"name": t}))
                    self._visit_children(node)
                    return
        if ns == "map" and name not in SUPPORTED_MAP:
            self._refuse_map_function(node, name)
            self._visit_children(node)
            return
        if ns == "map" and name == "new":
            targs = (getattr(node.callee, "annotations", None) or {}).get("template_args") or []
            targs = [str(t).replace(" ", "") for t in targs]
            self._check_map_key(node, targs)
            if len(targs) > 1 and not self._is_value_type(targs[1]):
                self._err(
                    node, "The value type of a map must be a type of Pine or of the script, "
                    "and not another collection.")
        if ns == "matrix" and name == "new":
            targs = (getattr(node.callee, "annotations", None) or {}).get("template_args") or []
            targs = [str(t).replace(" ", "") for t in targs]
            if targs:
                t = targs[0]
                if "<" in t:
                    self._err(node, f"matrix<{t}>: nested collection element types not supported in v1.")
                    self._visit_children(node)
                    return
                if not self._is_value_type(t):
                    self._err(
                        node, f"matrix<{t}>: the element type must be a type of Pine or of the script.",
                        hint="Check how the type is spelled, or declare it with `type`.")
                    self._visit_children(node)
                    return
        if ns == "matrix" and name not in SUPPORTED_MATRIX:
            self._err(node, f"matrix.{name}(...) is not implemented in PineForge runtime.")
            self._visit_children(node)
            return

        # Drawing-objects-as-data (line/box/label/linefill). Geometry methods
        # are REAL data; *_NOOP visual setters are accepted no-ops (warned);
        # any OTHER drawing method rejects loudly. NOTE: user methods on a
        # drawing var (``ln.slope()``) have ns="ln" (the receiver), NOT a
        # DRAWING_NS, so they are never gated here.
        if ns in _DRAWING_SUPPORTED_BY_NS:
            if name not in _DRAWING_SUPPORTED_BY_NS[ns]:
                self._err(node, f"{ns}.{name}(...) is not implemented in PineForge runtime.")
                self._visit_children(node)
                return
            if name in _DRAWING_NOOP_BY_NS[ns]:
                self._warn(
                    node,
                    f"{ns}.{name}(...) is a visual no-op in PineForge backtests "
                    f"(drawing geometry is data; color/style/size are dropped).",
                )
            self._visit_children(node)
            return
        if ns == "chart.point":
            if name not in SUPPORTED_CHART_POINT:
                self._err(node, f"chart.point.{name}(...) is not implemented in PineForge runtime.")
            self._visit_children(node)
            return

        # Drawing / charting / alert namespaces — codegen drops silently. Note,
        # don't error: many strategies include these for the TradingView UI.
        if (ns is None and name in SKIP_FUNC_NAMES
                and not self._visual_name_binds_user_function(node.callee)):
            self._note(
                node,
                f"{name}(...) has no effect in PineForge backtests (visual only).",
            )
        elif self._calls_visual_namespace(node.callee):
            self._note(
                node,
                f"{full}(...) has no effect in PineForge backtests (visual only).",
            )

        self._visit_children(node)

    def _visit_Identifier(self, node: Identifier) -> None:
        # ``export`` is a Pine v6 library keyword the lexer treats as a plain
        # identifier. Library scripts already reject at library(); a stray
        # ``export`` in a strategy script would otherwise only die at the
        # codegen unknown-read guard with a generic message.
        if node.name == "export":
            self._err(
                node,
                "'export' is a Pine library keyword; PineForge runs "
                "strategies only and does not support exported "
                "functions/types.",
                hint="Remove the 'export' keyword (and inline any library "
                     "code into the strategy script).",
            )
            return
        if node.name in DIVERGENT_VARS and id(node) not in self._callee_node_ids:
            self._warn(
                node,
                f"{node.name} diverges from TradingView semantics in PineForge.",
                hint=DIVERGENT_VARS[node.name],
            )

    def _visit_SwitchStmt(self, node: SwitchStmt) -> None:
        """Visit a switch: its selector, every arm's condition and block, and
        its default block. ``cases`` holds ``(condition, block)`` tuples,
        which the generic child walk does not enter. A form in an arm is
        judged as it is anywhere else."""
        self._visit(node.expr)
        for case_expr, body in node.cases:
            self._visit(case_expr)
            for stmt in body:
                self._visit(stmt)
        for stmt in node.default_body:
            self._visit(stmt)

    def _check_default_members(self, default: ASTNode | None) -> None:
        if default is None:
            return
        for node, _ in iter_ast_nodes(default):
            if isinstance(node, FuncCall):
                self._callee_node_ids.add(id(node.callee))
                if isinstance(node.callee, Identifier) or not self._starts_at_script_name(node.callee):
                    record = self._signature_record(node)
                    if record is not None:
                        self._check_builtin_arguments(node, record)
            elif isinstance(node, MemberAccess):
                self._check_constant_member(node)

    def _check_constant_member(self, node: MemberAccess) -> bool:
        """Handle a named constant or its miss."""
        if not isinstance(node.object, Identifier):
            return False
        namespace = node.object.name
        members = _CONST_NAMESPACE_MEMBERS.get(namespace)
        if members is None:
            return False
        if node.member in members:
            return True
        if (id(node) in self._callee_node_ids
                or id(node.object) in self._security_symbol_refs
                or node.member in self._user_enums.get(namespace, ())):
            return False
        self._err(
            expr_start(node),
            *render_diagnostic("PF-E5036", {"name": _resolve_member_chain(node)}),
        )
        return True

    def _visit_MemberAccess(self, node: MemberAccess) -> None:
        if (node.annotations or {}).get(HISTORY_MEMBER_ANNOTATION):
            self._refuse_history_member(node)
        # A field of a script object is not a namespace member. A scalar or
        # drawing of the same name can still sit beside the built-in values.
        if (isinstance(node.object, Identifier)
                and id(node) not in self._callee_node_ids
                and id(node.object) in self._security_symbol_refs
                and node.member in self._udt_field_names.get(
                    self._written_types.type_of(node.object), ()
                )):
            self._visit_children(node)
            return
        chain = _resolve_member_chain(node)
        if (
            chain is not None
            and chain in DIVERGENT_VARS
            and id(node) not in self._callee_node_ids
        ):
            self._warn(
                node,
                f"{chain} diverges from TradingView semantics in PineForge.",
                hint=DIVERGENT_VARS[chain],
            )
        if chain in BARSTATE_APPROX_VARS and id(node.object) not in self._security_symbol_refs:
            self._warn(
                node,
                f"{chain} is approximated in PineForge.",
                hint=BARSTATE_APPROX_VARS[chain],
            )
        # Whole-namespace rejections via member access (e.g. footprint.SomeType).
        if isinstance(node.object, Identifier) and self._reject_if_in(
            UNSUPPORTED_NAMESPACES,
            node.object.name,
            node,
            lambda k, v: f"{k}.{node.member}: {v}",
        ):
            return
        # Cosmetic / chart-only member reads (chart.fg_color/bg_color/visible
        # bar times). No backtest-logic effect; warn and let codegen emit the
        # benign default ``0``.
        if (
            isinstance(node.object, Identifier)
            and (node.object.name, node.member) in COSMETIC_MEMBERS
        ):
            self._warn(
                node,
                f"{node.object.name}.{node.member}: "
                f"{COSMETIC_MEMBERS[(node.object.name, node.member)]}",
            )
            self._visit_children(node)
            return
        # Namespace-wide variable rejections (e.g. dividends.*, earnings.*). A
        # constant is no variable, and a name of the script no namespace.
        if (isinstance(node.object, Identifier) and not self._starts_at_script_name(node)
                and constant_value(node.object.name, node.member) is None
                and self._reject_if_in(
                    UNSUPPORTED_NAMESPACE_VARS,
                    node.object.name,
                    node,
                    lambda k, v: f"{k}.{node.member}: {v}",
                )):
            return
        if self._check_constant_member(node):
            self._visit_children(node)
            return
        if (isinstance(node.object, Identifier) and node.object.name == "syminfo"
                and id(node.object) not in self._security_symbol_refs):
            if node.member not in SUPPORTED_SYMINFO:
                self._err(node, f"syminfo.{node.member} is not implemented in PineForge runtime.")
            elif node.member in self._SYMINFO_RUN_FACT_FIELDS:
                self._warn(
                    node,
                    f"syminfo.{node.member} is na unless the run declares a value for "
                    f'"{node.member}" in its symbol metadata.',
                )
        self._visit_children(node)

    # -- request.security parameter rules --

    def _refuse_the_strategy(self, node: FuncCall) -> None:
        """TradingView takes no value of the strategy in any argument of a
        request, and no function there that places an order (CE10059)."""
        if self._strategy_reads is None:
            self._strategy_reads = StrategyReads(self._request_value_index())
        for argument in (*node.args, *node.kwargs.values()):
            for read, name, order in self._strategy_reads.refused_in(argument):
                # The order stands in the function. TradingView names the argument.
                at = expr_start(argument) if order else name_span(read)
                # A request inside this one is asked for itself, too.
                told = request_place(at.loc), name
                if told not in self._refused_reads:
                    self._refused_reads.add(told)
                    self._err(at, *render_diagnostic("PF-E2120", {"name": name}))

    def _check_request_security(self, node: FuncCall) -> None:
        """Validate request.security: symbol/timeframe/expression/gaps/lookahead.

        Gaps and lookahead take simple values of their respective barmerge
        groups, whether registration or the request itself computes them.
        """
        self._check_request_symbol(node)
        self._lower_currency(node)

        # Gaps / lookahead value check (positional or kwarg). A request
        # that reads no data (lowered above) never reads them.
        reads_data = (node.annotations or {}).get(LOWERING_ANNOTATION) not in (
            "inert", "unpinned")
        gaps_node, lookahead_node = _security_gaps_lookahead(node)
        if reads_data and not self._is_barmerge_value(gaps_node, "gaps"):
            self._err(gaps_node, *render_diagnostic("PF-E1084", {}))

        if reads_data and not self._is_barmerge_value(lookahead_node, "lookahead"):
            self._err(lookahead_node, *render_diagnostic("PF-E1085", {}))
        if self._lookahead_can_be_on(lookahead_node):
            # lookahead_on is supported by codegen + engine: base.py forwards
            # the flag into _security_eval_info, emit_top.py registers it via
            # register_security_eval(..., lookahead_on=true), and the engine
            # (engine_security.cpp) dispatches the partial HTF eval and gates
            # the per-bucket series slot on it. The completed-HTF value becomes
            # visible from the HTF bucket's first chart bar (TV's forward-look).
            # We emit a WARNING (not ERROR) because lookahead_on is inherently
            # data-sensitive: with a 0-offset HTF expression it exposes the
            # in-progress bucket's value (TV's documented repaint), whereas the
            # safe non-repainting idiom pairs it with a [1] offset
            # (e.g. close[1]) to read only completed prior buckets.
            self._warn(
                lookahead_node,
                "request.security lookahead_on changes HTF timing: the completed "
                "higher-timeframe value is exposed from the bucket's first chart "
                "bar. PineForge emits this (engine-supported) but results differ "
                "from lookahead_off and, with a 0-offset HTF expression, repaint "
                "future data.",
                hint="The safe non-repainting form pairs lookahead_on with a [1] offset (e.g. close[1]) to read only completed prior HTF bars.",
            )

    def _lower_currency(self, node: FuncCall) -> None:
        """A request of the chart's own symbol in a currency. A requested bar
        has no price in it where the run has no rate: that is na where the
        value is only drawn, and a read that can reach a trade stops the run
        (``CURRENCY_LOWERING``). Any other request is lowered by its symbol."""
        if (_request_currency(node) is None or _request_payload(node) is None
                or LOWERING_ANNOTATION in (node.annotations or {})):
            return
        if self._trade_slice is None:
            self._trade_slice = TradeSlice(self._ast)
        reaches_trade = self._trade_slice.reason(node) is not None
        if request_place(node.loc) in self._given_up:
            # Only the run knows the currency, and the expression cannot run on
            # bars opened then.
            self._warn(_request_currency(node),
                       *unused_request_argument(node.callee.member, "currency"))
            lowering = "unpinned" if reaches_trade else "inert"
        elif reaches_trade:
            lowering = CURRENCY_LOWERING
        else:
            return
        node.annotations = {**(node.annotations or {}), LOWERING_ANNOTATION: lowering}

    def _lower_no_data_request(self, node: FuncCall, at: ASTNode, why: str,
                               reason: str | None | object = ...) -> None:
        """A request PineForge has no data for: lowered to na, with a
        note, when its value reaches display and alert sinks only; else a
        deferred refusal whose first read stops the run
        (``external_requests``). ``reason`` is the trade slice's, when the
        caller has it."""
        if self._trade_slice is None:
            self._trade_slice = TradeSlice(self._ast)
        if reason is ...:
            reason = self._trade_slice.reason(node)
        lowering = "inert" if reason is None else "unpinned"
        node.annotations = {**(node.annotations or {}), LOWERING_ANNOTATION: lowering}
        if reason is None:
            self._note(
                at,
                f"{spell_call(node)}: value reaches only display/alert sinks; "
                "lowered to na; trades are unaffected.",
                hint=f"{why} The value it lowers to reaches alerts, plots and tables only.",
            )
        else:
            self._warn(
                at,
                f"{spell_call(node)}: no data is pinned for this request; the run "
                "stops with an error where its value is read.",
                hint=f"{why} Its value can reach a trade: {reason}.",
            )

    def _lower_foreign_request(self, node: FuncCall, symbol_node: ASTNode) -> None:
        """A request whose symbol is not the chart's on every path. It reads
        the feed the probe's requests manifest pins for the symbol the run
        gives it (``FEED_LOWERING``), its first read stopping the run where
        none is installed. No feed serves one whose value reaches display and
        alert sinks only, or whose expression cannot run on another symbol's
        bars: where its symbol can be the chart's, that one still reads the
        chart (``DRAWN_LOWERING``, ``CHART_LOWERING``), and any other request
        is na or a deferred refusal, one ``OpenedRequests`` gave up too."""
        if self._trade_slice is None:
            self._trade_slice = TradeSlice(self._ast)
        reason = self._trade_slice.reason(node)
        given_up = request_place(node.loc) in self._given_up
        if given_up:
            blocker = "its expression can run on bars chosen during the run"
        else:
            blocker = None if reason is None else self._foreign_feed_blocker(node)
        can_be_chart = self._is_current_symbol_expr(symbol_node)
        others, notes = True, {}
        if can_be_chart is False and reason is None and not given_up:
            can_be_chart, others, notes = self._drawn_symbol(node, symbol_node)
        # A method's callers are not bound yet. Keep the chart lookup for
        # such a symbol instead of replacing its value with na before analysis.
        if can_be_chart is not False and not given_up and (reason is None or blocker is not None):
            node.annotations = {**(node.annotations or {}), **notes, LOWERING_ANNOTATION: (
                DRAWN_LOWERING if reason is None else CHART_LOWERING)}
            if not others:
                return
            self._warn(
                symbol_node,
                f"{spell_call(node)}: this request can select another symbol, and PineForge has no "
                "bars of it for this request. With that symbol a value that is only drawn is na, and "
                "any other read of it stops the run.",
                hint="Every reachable symbol value must resolve to syminfo.tickerid for exact results.",
            )
            return
        if reason is None or blocker is not None:
            self._lower_no_data_request(
                node, symbol_node,
                "PineForge backtests load the chart's symbol only "
                "(syminfo.tickerid)"
                + (f", and reads another symbol's feed only when {blocker}." if blocker
                   else "."),
                reason=reason)
            return
        self._mark_feed(node)
        if not can_be_chart:
            self._warn(
                symbol_node,
                f"{spell_call(node)}: another symbol's bars, read from the feed the requests "
                "manifest pins for it; with none installed, the run stops with an error where "
                "its value is read.",
                hint=("PineForge runs the expression on that symbol's own bars (history, ta.* "
                      "and syminfo.* in its context) and merges them by time as TradingView "
                      "does; a symbol equal to the chart's reads the chart."),
            )
            return
        node.annotations = {**node.annotations, CHART_FALLBACK_ANNOTATION: True}
        reads = ("a footprint reads the feed the requests manifest pins for each symbol, the "
                 "chart's too (the chart's bars carry no footprint)"
                 if footprint_column(_request_payload(node)) is not None else
                 "the chart's reads the chart and another symbol's the feed the requests "
                 "manifest pins for it")
        self._warn(
            symbol_node,
            f"{spell_call(node)}: its symbol can select another symbol: registered by the "
            f"string the run computes, {reads}; with none installed, the run stops with an "
            "error where its value is read.",
            hint=("It read the chart's bars for every symbol: another symbol's value never "
                  "comes from the chart."),
        )

    def _mark_feed(self, node: FuncCall) -> None:
        node.annotations = {**(node.annotations or {}), LOWERING_ANNOTATION: FEED_LOWERING}
        payload = node.args[2] if len(node.args) > 2 else node.kwargs.get("expression")
        if footprint_column(payload) is not None:
            self._feed_footprints.add(id(payload))

    def _lower_recorded_request(self, node: FuncCall, why: str) -> None:
        """``request.earnings`` / ``dividends`` / ``splits`` / ``financial``.
        Its value reaches display and alert sinks only: na, as before.
        Otherwise it reads the series TradingView returned per chart bar,
        which the probe's requests manifest records under the request's key
        (``RECORDED_LOWERING``), its reads stopping the run when no series
        is installed; a spelling no key names keeps the deferred refusal. So
        does an earlier value of it that a request's expression reads: only
        that of a variable is recorded there, but for a dividend."""
        if self._trade_slice is None:
            self._trade_slice = TradeSlice(self._ast)
        reason = self._trade_slice.reason(node)
        parts, blocker = recorded_key(node) if reason is not None else (None, None)
        if (reason is not None and blocker is None and parts["fn"] != "dividends"
                and self._in_request_expression(node) and self._past_is_read(node)):
            blocker = "a variable of the script holds it and the earlier value is read from that"
        if reason is None or blocker is not None:
            self._lower_no_data_request(
                node, node, why + (f" A recorded series is read when {blocker}." if blocker
                                   else ""),
                reason=reason)
            return
        node.annotations = {**(node.annotations or {}), LOWERING_ANNOTATION: RECORDED_LOWERING}
        key = (f"{parts['fn']}|<its symbol>|{parts['field']}|{parts['period']}|"
               f"gaps_{parts['gaps']}|lookahead_{parts['lookahead']}")
        self._warn(
            node,
            f"{spell_call(node)}: TradingView's values per chart bar, read from the series the "
            f"requests manifest records under {key}; with none installed, the run stops "
            "with an error where its value is read.",
            hint=("PineForge replays the values TradingView returned on the chart's own bars "
                  "(chart_open_ms,value). If the recording has no value for a bar, "
                  "the request returns na for that bar."),
        )

    def _footprint_member(self, node: FuncCall) -> str | None:
        """The member ``node`` calls on a footprint value (``fp.delta()``,
        ``footprint.poc(fp)``), else None."""
        if not isinstance(node.callee, MemberAccess):
            return None
        if self._footprints is None:
            # Most scripts name no footprint: index none for them.
            mentions = any(
                (isinstance(n, Identifier) and n.name == "footprint")
                or (isinstance(n, MemberAccess) and n.member == "footprint")
                or (isinstance(n, VarDecl) and str(n.type_hint or "").strip() == "footprint")
                for n in _walk_nodes(self._ast))
            if not mentions:
                self._footprints = False
            else:
                if self._trade_slice is None:
                    self._trade_slice = TradeSlice(self._ast)
                self._footprints = FootprintValues(self._trade_slice.index)
        if self._footprints is False:
            return None
        read = self._footprints.member(node)
        return read[0] if read is not None else None

    def _foreign_feed_blocker(self, node: FuncCall) -> str | None:
        """Why the request's expression cannot run on another symbol's bars.
        A symbol or timeframe that only the run knows is no reason
        (``security_contexts``), and neither is another ``request.security``
        around it or in it: that one runs on this one's bars."""
        lower = node.callee.member == "security_lower_tf"
        gaps, lookahead = (None, None) if lower else _security_gaps_lookahead(node)
        if not (self._is_barmerge_value(gaps, "gaps")
                and self._is_barmerge_value(lookahead, "lookahead")):
            return "its gaps and lookahead are barmerge constants"
        payload = node.args[2] if len(node.args) > 2 else node.kwargs.get("expression")
        if isinstance(payload, FuncCall) and _qualified_name(payload.callee) == (
                "request", "footprint"):
            # The feed's footprint column: its name spells the literal ticks
            # per row and value-area percent. A request that is set up before
            # the run alone reads it.
            if self._in_request_expression(node):
                return "its request.footprint is outside another request's expression"
            if footprint_column(payload) is None:
                return ("its request.footprint states ticks_per_row and va_percent as "
                        "literal whole numbers")
            return None
        funcs = self._trade_slice.index.funcs
        helpers = self._helpers_called(payload)
        for inner in _walk_nodes([payload, *(funcs[name] for name in helpers)]):
            namespace, name = (_qualified_name(inner.callee) if isinstance(inner, FuncCall)
                               else (None, None))
            if namespace == "request" and name not in ("security", "security_lower_tf"):
                return ("its expression holds no request but request.security and "
                        "request.security_lower_tf")
        return None

    def _helpers_called(self, value) -> set[str]:
        """The helpers ``value`` calls, directly or through further helpers."""
        index = self._trade_slice.index

        def callees(item) -> set[str]:
            return {n.callee.name for n in _walk_nodes(item)
                    if isinstance(n, FuncCall) and id(n) in index.call_ids}

        found: set[str] = set()
        pending = callees(value)
        while pending:
            name = pending.pop()
            if name not in found:
                found.add(name)
                pending |= callees(index.funcs[name]) - found
        return found

    def _in_request_expression(self, node: FuncCall) -> bool:
        """``node`` is evaluated inside a request's expression: written in it
        (a request's arguments are its only children the checker visits
        under ``_security_payload_depth``), or in a helper that expression
        calls, whose body runs inside the request's evaluator."""
        if self._security_payload_depth:
            return True
        if self._trade_slice is None:
            self._trade_slice = TradeSlice(self._ast)
        index = self._trade_slice.index
        if self._payload_funcs is None:
            self._payload_funcs = self._helpers_called([
                request.args[2] if len(request.args) > 2 else request.kwargs.get("expression")
                for requests in index.requests.values() for request in requests])
        return index.owner.get(id(node)) in self._payload_funcs

    def _past_is_read(self, node: FuncCall) -> bool:
        """Whether a subscript reads an earlier value that ``node`` has a part
        in: written under it, or behind a name or a call there. The value of a
        ``request.security()`` around ``node`` has a past of its own."""
        if self._past_parts is None:
            index = self._trade_slice.index
            parts: set[int] = set()
            pending = [read.object for read in _walk_nodes(self._ast)
                       if isinstance(read, Subscript)]
            while pending:
                part = pending.pop()
                if id(part) in parts or _request_name(part) is not None:
                    continue
                parts.add(id(part))
                pending += syntax_children(part)
                if id(part) in index.refs or id(part) in index.call_ids:
                    pending += index.taken_values(part)
            self._past_parts = parts
        return id(node) in self._past_parts

    # -- ta.* call arguments --

    @staticmethod
    def _ta_signature_text(name: str) -> str:
        """TradingView's signature(s) of ``ta.<name>``, optional parameters
        with their defaults."""
        def spell(sig) -> str:
            parts = []
            for p in sig.params:
                if p.default is None:
                    parts.append(p.name)
                elif isinstance(p.default, bool):
                    parts.append(f"{p.name} = {'true' if p.default else 'false'}")
                else:
                    parts.append(f"{p.name} = {p.default}")
            return f"ta.{name}({', '.join(parts)})"
        return " or ".join(spell(sig) for sig in sigs.TA_FUNCTIONS[name].signatures)

    def _signature_record(self, node: FuncCall) -> sigs.IntrinsicFunc | None:
        """The signature record for a built-in call, after resolving its receiver."""
        ns, name = _qualified_name(node.callee)
        shown = sigs.DISPLAY_FUNCTIONS.get(f"{ns}.{name}" if ns else name)
        if shown is not None:
            # These functions had other arguments in older versions. What a
            # library of such a version draws moves no trade: it isn't asked.
            if not is_source_form(node) or self._visual_name_binds_user_function(node.callee):
                return None
            return shown
        if ns is None:
            return sigs.BUILTIN_FUNCTIONS.get(name)
        if (ns, name) == ("request", "security_lower_tf"):
            return sigs.SECURITY_LOWER_TF
        if ns == "request" and name in sigs.UNSERVED_REQUESTS:
            return sigs.UNSERVED_REQUESTS[name]
        if ns in _BOUND_NAMESPACES:
            return sigs.get_intrinsic(ns, name)
        return sigs.get_intrinsic(None, f"{ns}.{name}")

    def _check_builtin_arguments(self, node: FuncCall, func: sigs.IntrinsicFunc) -> bool:
        """Bind a call to the signatures of its record in the table, as
        TradingView does. Returns True when the arguments bind."""
        problem = signature_problem(func, node)
        if problem is None:
            return True
        name, spelled = func.name, problem.spelled
        message = signature_refusal(problem)
        self._err(
            expr_start(problem.at if problem.at is not None else node),
            f"{name} {message} (TradingView: {spelled}).",
            hint="Go by the brackets at the end of the message: they show TradingView's list of "
                 "arguments, or its own words.",
        )
        return False

    def _check_ta_arguments(self, node: FuncCall, name: str) -> bool:
        """Refuse a ``ta.*`` call whose arguments bind to none of TradingView's
        signatures (``signatures.TA_FUNCTIONS``), as TradingView does.

        The analyzer routes the arguments by position, each to a constructor or
        ``compute()`` slot. An argument that binds to no parameter used to be
        dropped (a misspelt or foreign keyword, a keyword given after the same
        positional), shifted into the next constructor slot (a keyword skipping
        a required parameter: ``ta.alma(close, 9, sigma=4)`` built
        ``ALMA(9, 4)``) or passed to a ``compute()`` overload that does not
        exist (one too many, or a missing required one): a silently wrong
        indicator or a C++ compile failure. Returns True when they bind.
        """
        func = sigs.TA_FUNCTIONS.get(name)
        if func is None:
            return True
        if name == "vwap" and not node.args and not node.kwargs:
            # ``ta.vwap()`` reads like the bare ``ta.vwap`` property (the VWAP
            # of hlc3), which is what it has always compiled to.
            return True
        problem = signature_problem(func, node)
        if problem is None:
            return True
        message = problem.message
        self._err(
            expr_start(problem.at if problem.at is not None else node),
            f"ta.{name} {message} (TradingView: {self._ta_signature_text(name)}).",
            hint="Use the parameters of TradingView's signature.",
        )
        return False

    def _request_value_index(self) -> ScriptIndex:
        index = getattr(self, "_barmerge_index", None)
        if index is None:
            index = self._barmerge_index = ScriptIndex(self._ast)
        return index

    def _is_barmerge_value(self, node: ASTNode | None, family: str) -> bool:
        return (node is None or self._resolve_barmerge_value(node, family) is not None
                or bool(self._request_value_index().simple_merge_members(node, family)))

    def _resolve_barmerge_value(self, node: ASTNode | None, family: str):
        if node is None:
            return None
        return resolve_barmerge_value(
            self._request_value_index(), node, f"{family}_on", f"{family}_off")

    def _lookahead_can_be_on(self, node: ASTNode | None) -> bool:
        """Inspect the resolved selection, or the results the caller can supply."""
        if node is None:
            return False
        selection = self._resolve_barmerge_value(node, "lookahead")
        if selection is None:
            return "lookahead_on" in self._request_value_index().simple_merge_members(
                node, "lookahead")
        pending = [selection]
        while pending:
            value = pending.pop()
            if isinstance(value, Ternary):
                # resolve_barmerge_value already expanded immutable aliases.
                if isinstance(value.condition, BoolLiteral):
                    pending.append(value.true_val if value.condition.value else value.false_val)
                else:
                    pending.extend((value.true_val, value.false_val))
            elif isinstance(value, MemberAccess) and value.member == "lookahead_on":
                return True
        return False

    @staticmethod
    def _all_name_the_chart(values) -> bool | None:
        """Whether every value is the chart's symbol. None, a name inside its
        own rewrite, says nothing: the name's other values decide."""
        values = set(values)
        return False if False in values else True if True in values else None

    def _drawn_symbol(self, node: FuncCall, symbol_node: ASTNode) -> tuple[bool, bool, dict]:
        """What comes as the symbol of the drawn request ``node`` where the
        script doesn't write the chart's there: whether the chart's can come
        out of a name, a function or a field of an object, whether another one
        can come too, and the note that the script can do without the request.
        na and an empty text are the chart's, as recorded on TradingView. The
        chart's bars carry no footprint."""
        symbols = self._request_value_index().taken_values(symbol_node, fields=True)
        if not symbols or footprint_column(_request_payload(node)) is not None:
            return False, True, {}
        others = not all(isinstance(value, NaLiteral)
                         or self._is_current_symbol_expr(value, require_all_paths=True)
                         for value in symbols)
        # What a method is given can be the chart's: its callers are not bound yet.
        if others and not any(isinstance(value, NaLiteral)
                              or self._is_current_symbol_expr(value) is not False
                              for value in symbols):
            return False, True, {}
        return True, others, {SPARE_ANNOTATION: True}

    def _is_empty_symbol(self, value: ASTNode) -> bool:
        """Whether a symbol is an empty text, or an input that starts as one."""
        if is_input_call(value):
            default = value.args[0] if value.args else value.kwargs.get("defval")
            value = self._request_value_index().immutable_source(default)
        return isinstance(value, StringLiteral) and value.value == ""

    def _is_current_symbol_expr(
        self, node: ASTNode, *, require_all_paths: bool = False,
    ) -> bool | None:
        if is_chart_symbol(node) and (
                isinstance(node, StringLiteral)
                or id(node.object) not in self._security_symbol_refs):
            return True
        # An input that starts empty can be the chart's symbol: the run may set
        # another one, so it is not the chart's on every path.
        if is_input_call(node):
            return not require_all_paths and self._is_empty_symbol(node)
        # ticker.inherit(from_tickerid, symbol) / ticker.standard(symbol) are
        # passthrough of their symbol (ticker_symbol_arg: inherit names it
        # second), and ticker.heikinashi(symbol) is the chart's OWN symbol with
        # a causal Heikin-Ashi candle transform (the engine applies it inside
        # the security eval via register_security_eval's heikinashi flag — no
        # alternate symbol is loaded). All allow a current-symbol symbol
        # argument; a non-current one is genuine cross-symbol construction and
        # still falls through.
        if isinstance(node, FuncCall):
            ns, fname = _qualified_name(node.callee)
            # The chart's own id with no data setting is the id as it was.
            if (ns == "ticker" and fname == "modify"
                    and keeps_chart_id(self._request_value_index(), node)):
                return True
            if ns == "ticker" and fname in ("inherit", "standard", "heikinashi"):
                symbol = ticker_symbol_arg(node)
                if symbol is not None:
                    return self._is_current_symbol_expr(
                        symbol, require_all_paths=require_all_paths)
            if chart_ticker_new(self._request_value_index(), node):
                # A data setting can ask for other bars than the chart's.
                return not require_all_paths or len(node.args) + len(node.kwargs) == 2
        # Preserve admission for a working script with an unreachable alternate
        # branch; the all-paths pass diagnoses a possibly wrong feed.
        if isinstance(node, Ternary):
            safe = [self._is_current_symbol_expr(arm, require_all_paths=require_all_paths)
                    for arm in (node.true_val, node.false_val)]
            return True if True in safe and not require_all_paths else self._all_name_the_chart(safe)
        # ``if`` and ``switch`` name the chart's symbol when every arm does.
        if isinstance(node, (IfStmt, SwitchStmt)):
            return self._all_name_the_chart(
                value is not None and self._is_current_symbol_expr(
                    value, require_all_paths=require_all_paths)
                for value in selection_values(node))
        # Def-use: resolve a bare identifier through its declaration value so an
        # aliased symbol is accepted (``haTicker = ticker.heikinashi(...)`` then
        # ``request.security(haTicker, ...)``). Every ``:=`` rebind of the name
        # must resolve to the chart symbol too: the declaration alone does not
        # pin the value the call actually receives. Binding-cycle-guarded.
        if isinstance(node, Identifier):
            binding = self._security_symbol_refs.get(id(node))
            if binding is None:
                return False

            def current():
                if isinstance(binding, tuple) and binding[0] == "param":
                    return self._param_is_current_symbol(binding, require_all_paths)
                definition = self._security_symbol_defs.get(binding)
                if definition is None:
                    return False
                return self._all_name_the_chart(
                    self._is_current_symbol_expr(value, require_all_paths=require_all_paths)
                    for value in (definition, *self._security_symbol_rebinds.get(binding, ())))

            return self._symbol_answers.read((binding, require_all_paths), current)
        return False

    def _param_is_current_symbol(
        self, binding: tuple, require_all_paths: bool,
    ) -> bool | None:
        """A helper parameter is the chart's symbol when the argument every
        call of the helper binds to it is, read in the caller's scope --
        through further helpers' parameters too. A helper nothing calls
        never runs. A method parameter cannot prove the symbol is always the
        chart's, but until dispatch it may still be the chart's."""
        _, func_id, name = binding
        fdef = self._user_func_defs.get(func_id)
        if fdef is None:
            return False if require_all_paths else None
        if fdef.name in self._overloaded_user_funcs:
            return False
        index = fdef.params.index(name)
        defaults = (fdef.annotations or {}).get("param_defaults") or []
        result: bool | None = True
        for call in self._user_func_calls.get(fdef.name, ()):
            arg = call.kwargs.get(name)
            if arg is None and index < len(call.args):
                arg = call.args[index]
            if arg is None and index < len(defaults):
                arg = defaults[index]
            if arg is None:
                return False
            current = self._is_current_symbol_expr(arg, require_all_paths=require_all_paths)
            if current is False:
                return False
            if current is None:
                result = None
        return result

    # -- Pine timeframe-literal validation --

    def _check_timeframe_text(self, timeframe: str | None, at: ASTNode, call: FuncCall) -> None:
        """Refuse a fixed text that is no timeframe in the words with which
        TradingView stops the run at ``call``. A text the run works out is
        None here, and an empty one is the chart's timeframe."""
        if not timeframe or names_timeframe(timeframe):
            return
        message = f"Cannot parse resolution '{timeframe}'. - Invalid format"
        if _request_name(call):
            function = call.callee.member
            message = (f"Invalid value of the 'timeframe' argument ('{timeframe}') "
                       f"in the '{function}' function.")
        elif _resolve_member_chain(call.callee) == "timeframe.in_seconds":
            message = (f"Invalid value of the 'period' argument ('{timeframe}') "
                       "in the 'timeframe.in_seconds()' function.")
        self._err(at, message, hint=(
            'Write a whole number of minutes, 1 or more ("240" for four hours), '
            "or S, D, W or M, alone or after such a number."))

    def _check_written_timeframes(self) -> None:
        """Check the timeframe the script writes for a request, for ``time()``
        and for the functions beside it, where every run makes the call. Any
        other call can be passed by; the run that makes it stops there. The
        codegen checks a request's text that does not stand in the call."""
        index = self._request_value_index()
        for call in index.calls_every_run_makes():
            if id(call) in index.call_ids or self._starts_at_script_name(call.callee):
                continue
            if _request_name(call):
                argument = _request_args(call)[1]
                if isinstance(argument, StringLiteral):
                    self._check_timeframe_text(argument.value, argument, call)
            elif _resolve_member_chain(call.callee) in TIMEFRAME_FUNCS:
                argument = call.args[0] if call.args else call.kwargs.get("timeframe")
                self._check_timeframe_text(
                    self._constants().held_text(index.immutable_source(argument)), argument, call)

    def _check_request_symbol(self, node: FuncCall) -> None:
        """Scalar and array requests use the same decision about whose bars to read."""
        symbol_node = node.args[0] if node.args else node.kwargs.get("symbol")
        # Keep incomplete calls intact for the analyzer's argument diagnostic.
        if symbol_node is None or _request_payload(node) is None:
            return
        if not self._is_current_symbol_expr(symbol_node, require_all_paths=True):
            self._lower_foreign_request(node, symbol_node)
        if can_be_ticker_alone(self._request_value_index(), symbol_node):
            self._warn(expr_start(symbol_node), *render_diagnostic("PF-W2020", {}))


def invalid_tf_literal(tf_str: str, fn_label: str) -> tuple[str, str] | None:
    """``(message, hint)`` refusing ``tf_str`` as the timeframe of
    ``fn_label`` (``request.security`` / ``request.security_lower_tf``), or
    None when it is a Pine timeframe. The codegen refuses a timeframe string
    it resolves from a constant or a helper parameter with the same text."""
    if names_timeframe(tf_str):
        return None
    return render_diagnostic("PF-E1098", {
        "timeframe": tf_str, "function": fn_label.removeprefix("request.")})


# ---------------------------------------------------------------------------
# Convenience entry point
# ---------------------------------------------------------------------------

def check_selection_value_arms(
    ast: Program, *, is_void: Callable, function_node: Callable,
    gives_nothing: Callable, uses_every_argument: Callable,
    arm_of_another_type: Callable, error: Callable, budget=None,
) -> None:
    """Check the arms of selections used for their values, and calls that have none.

    This part of support checking runs after analysis so it can reuse the
    request emitter's binding-aware void decision and resolved user callables.
    A callable's terminal value is consumed only through a consumed call.
    Declarations and reassignments always consume their right-hand side.
    A variable declaration or ``:=`` reassignment refuses a selection whose
    present arms are all void, and one that gives a list in one arm and a number
    in another.

    A built-in that gives nothing is refused where its value is needed. It can
    stand alone: on a line of its own, at the end of a function or an arm, and
    as an argument that is worked out and dropped.
    """

    checked_functions = set()

    def nothing(node):
        if isinstance(node, Ternary):
            return nothing(node.true_val) and nothing(node.false_val)
        return isinstance(node, FuncCall) and gives_nothing(node)

    def function(definition, consumed):
        key = (id(definition), consumed)
        if key in checked_functions:
            return
        checked_functions.add(key)
        block(definition.body, consumed, dict.fromkeys(definition.params))

    def block(body, consumed, bindings):
        local = dict(bindings)
        for index, stmt in enumerate(body):
            walk(stmt, consumed and index == len(body) - 1, local)
            if isinstance(stmt, VarDecl):
                local[stmt.name] = stmt.value
            elif isinstance(stmt, Assignment) and isinstance(stmt.target, Identifier):
                local[stmt.target.name] = stmt.value
            elif isinstance(stmt, TupleAssign):
                local.update(dict.fromkeys(stmt.names))

    def walk(node, consumed, bindings, *, all_void_code=None, alone=False):
        if isinstance(node, ASTNode) and budget is not None:
            budget.check(node.loc, Phase.CODEGEN)
        if isinstance(node, (FuncDef, MethodDef)):
            function(node, False)
        elif isinstance(node, ExprStmt):
            walk(node.expr, consumed, bindings, alone=True)
        elif isinstance(node, (VarDecl, Assignment, TupleAssign)):
            value_code = None
            if isinstance(node, VarDecl):
                value_code = "PF-E5100"
            elif isinstance(node, Assignment) and node.op == ":=":
                value_code = "PF-E5101"
            # The names of a tuple take no such call: they keep their default.
            walk(node.value, True, bindings, all_void_code=value_code,
                 alone=isinstance(node, TupleAssign))
            if value_code is not None and isinstance(node.value, (IfStmt, SwitchStmt)):
                found = arm_of_another_type(node.value)
                if found is not None:
                    arm, first_type, own_type = found
                    message, hint = render_diagnostic(
                        "PF-E2063", {"first_type": first_type, "certain_type": own_type})
                    error(expr_start(arm), message, hint=hint)
            if isinstance(node, Assignment):
                walk(node.target, True, bindings)
        elif isinstance(node, (IfStmt, SwitchStmt)):
            if isinstance(node, IfStmt):
                walk(node.condition, True, bindings)
                arms = [node.body, node.else_body]
                kind = "if"
            else:
                walk(node.expr, True, bindings)
                for condition, _ in node.cases:
                    walk(condition, True, bindings)
                arms = [body for _, body in node.cases] + [node.default_body]
                kind = "switch"
            for body in arms:
                block(body, consumed, bindings)
            if consumed:
                kinds = {is_void(body, bindings) for body in arms if body}
                if kinds == {False, True}:
                    message, hint = render_diagnostic("PF-E5088", {"kind": kind})
                    error(node, message, hint=hint)
                elif all_void_code is not None and kinds == {True}:
                    message, hint = render_diagnostic(all_void_code, {"kind": kind})
                    error(node, message, hint=hint)
        elif isinstance(node, (ForStmt, ForInStmt, WhileStmt)):
            local = dict(bindings)
            if isinstance(node, ForStmt):
                walk(node.start, True, bindings)
                local[node.var] = None
                walk(node.end, True, local)
                walk(node.step, True, local)
            elif isinstance(node, ForInStmt):
                walk(node.iterable, True, bindings)
                local.update(dict.fromkeys(node.vars or [node.var]))
            else:
                walk(node.condition, True, bindings)
            block(node.body, consumed, local)
        elif isinstance(node, FuncCall):
            if not alone and gives_nothing(node):
                message, hint = render_diagnostic(
                    "PF-E2150", {"name": member_path(node.callee)})
                error(name_span(node), message, hint=hint)
            walk(node.callee, True, bindings)
            can_drop = not uses_every_argument(node)
            for argument in (*node.args, *node.kwargs.values()):
                walk(argument, True, bindings, alone=can_drop)
            definition = function_node(node)
            if definition is not None:
                function(definition, consumed)
        elif isinstance(node, Ternary):
            walk(node.condition, True, bindings)
            # A line of its own can choose between two calls that give nothing.
            both = alone and nothing(node)
            walk(node.true_val, True, bindings, alone=both)
            walk(node.false_val, True, bindings, alone=both)
        elif isinstance(node, ASTNode):
            for name, child in vars(node).items():
                if name not in ("loc", "annotations"):
                    walk(child, True, bindings)
        elif isinstance(node, (list, tuple)):
            for child in node:
                walk(child, consumed, bindings)
        elif isinstance(node, dict):
            for child in node.values():
                walk(child, consumed, bindings)

    block(ast.body, False, {})


def check_support(ast: Program, filename: str = "<input>",
                  given_up=frozenset()) -> list[Diagnostic]:
    return SupportChecker(ast, filename=filename, given_up=given_up).check()


def check_support_or_raise(ast: Program, filename: str = "<input>") -> None:
    SupportChecker(ast, filename=filename).check_or_raise()
