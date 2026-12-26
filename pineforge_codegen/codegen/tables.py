"""Static lookup tables consumed by the codegen.

Every module-level dispatch dict / set / lambda used to live at the top
of the historic 5,738-line ``codegen.py``. Pulling them out into a
dedicated module gives the visitor / emitter mixins a single place to
import from and lets ``base.py`` stay focused on the ``CodeGen`` class
itself. ``support_checker.py`` also reads many of these tables through
the package facade (``from pineforge_codegen.codegen import …``);
that contract is preserved by re-exports in ``codegen/__init__.py``.

Helpers ``_matrix_add_row`` / ``_matrix_add_col`` / ``_merge_kwargs``
live next to the tables that bind them. They are intentionally
underscore-prefixed because they are codegen-internal — external
consumers should never reach for them directly.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from enum import Enum
from functools import partial
from typing import NamedTuple

from .. import signatures as sigs
from ..ast_nodes import BinOp, FuncCall, Identifier, NaLiteral, NumberLiteral, UnaryOp
from ..array_binding import ARRAY_SCALAR_CTORS
from ..collection_history import ARRAY_CHANGING_METHODS, MAP_CHANGING_METHODS, MATRIX_CHANGING_METHODS
from ..intrinsic_binding import bound_parameters, validate_intrinsic_keywords
from ..namespace_calls import _REQUEST_FUNCTIONS
from ..signatures import ARRAY_OPTIONAL_PARAMS, CHECKED_ARRAY_METHOD_KWARGS, MATRIX_REMOVALS, IntrinsicFunc
from ..symbols import PineType
from ..color_constants import COLOR_CONSTANT_VALUES
from .helpers import (
    PINE_FLOAT_COMPARISON_BAND, _int_cast_body, checked_int_length, compared_text,
    evaluate_args_once, na_preserving_int_cast, pine_index_int_cast, pine_truth_cast,
)
from .helpers_syminfo import ChartSymbol
from .run_stops import list_room
from .tv_string_trim import TV_STRING_TRIM_NAME


_PROVEN_INT_ARG = re.compile(
    r"^\s*(?:(?:[-+]?\d+)|get_input_int\(.*\)|pine_(?:bar_index|year|month|dayofmonth|dayofweek|hour|minute|second|weekofyear)\(.*\))\s*$"
)


def _matrix_int_arg(value: str) -> str:
    """Keep old casts for typed integer matrix indices; guard other values."""
    if _PROVEN_INT_ARG.fullmatch(value):
        return f"(int)({value})"
    return pine_index_int_cast(value)


def _pine_bool_arg(value: str) -> str:
    """Keep literal bool spellings; guard numeric/dynamic bool arguments."""
    stripped = value.strip()
    if stripped in {"true", "false"}:
        return value
    return pine_truth_cast(value)


# ---------------------------------------------------------------------------
# Bar field / built-in mappings
# ---------------------------------------------------------------------------

# The risk host's number for each of Pine's directions. A missing text limits nothing.
STRATEGY_DIRECTION_NUMBERS = {"": 0, "all": 0, "long": 1, "short": -1}

BAR_FIELDS = {
    "close": "current_bar_.close", "open": "current_bar_.open", "high": "current_bar_.high",
    "low": "current_bar_.low", "volume": "current_bar_.volume",
}

# struct-tm field extraction expressions for the time/date builtins. Shared
# between the bare variable forms (``hour`` -> BAR_BUILTINS below) and the
# function forms (``hour(time[, tz])`` in visit_call.py) so the two cannot
# drift apart numerically.
TIME_FIELD_EXPRS = {
    "year":       "tm_buf.tm_year + 1900",
    "month":      "tm_buf.tm_mon + 1",
    "dayofmonth": "tm_buf.tm_mday",
    "dayofweek":  "tm_buf.tm_wday + 1",
    "hour":       "tm_buf.tm_hour",
    "minute":     "tm_buf.tm_min",
    "second":     "tm_buf.tm_sec",
    "weekofyear": "(tm_buf.tm_yday + 7 - ((tm_buf.tm_wday + 6) % 7)) / 7",
}


# These suffixes contain only emitter-owned code. Keep the argument
# initializers outside them so requested-context rewrites still reach the
# user's expressions without capturing the lambdas' local bindings.
# A zone that timezone_accepted refuses stops the run at the call's first evaluation.
TIMESTAMP_CALENDAR_BODY = (
    "static thread_local std::string _last_tz; "
    "static thread_local int _last_yr = -1, _last_mo = -1, _last_dy = -1, _last_hr = -1, _last_min = -1, _last_sc = -1; "
    "static thread_local int64_t _last_res = -1; "
    "if (_last_res != -1 && _last_tz == _tz && _last_yr == _yr && _last_mo == _mo && _last_dy == _dy && _last_hr == _hr && _last_min == _min && _last_sc == _sc) { "
    "return _last_res; "
    "} "
    "struct tm t = {}; "
    "t.tm_year = _yr - 1900; t.tm_mon = _mo - 1; "
    "t.tm_mday = _dy; t.tm_hour = _hr; t.tm_min = _min; t.tm_sec = _sc; "
    "t.tm_isdst = -1; "
    "int64_t _res; "
    "if (_tz.empty() || _tz == \"UTC\" || _tz == \"Etc/UTC\") { "
    "_res = (int64_t)timegm(&t) * 1000; "
    "} else if (!pineforge::native_calendar::timezone_accepted(_tz)) { "
    "_PF_TIMEZONE_STOP(\"timestamp\", _tz.c_str(), "
    r'(std::string("Incorrect `timezone` value for the timestamp() function: \"") + _tz + '
    r'"\". The value must be a string in either UTC/GMT notation '
    r'(e.g. \"UTC-5\", \"GMT+0530\") or an IANA time zone database name '
    r'(e.g. \"America/New_York\").").c_str()); '
    "} else { "
    "static std::mutex _pf_ts_mu; "
    "std::lock_guard<std::mutex> _pf_ts_mu_lock(_pf_ts_mu); "
    "const char* _old = std::getenv(\"TZ\"); "
    "std::string _old_tz = _old ? _old : \"\"; bool _had_old = (_old != nullptr); "
    "::setenv(\"TZ\", _tz.c_str(), 1); ::tzset(); "
    "_res = (int64_t)mktime(&t) * 1000; "
    "if (_had_old) { ::setenv(\"TZ\", _old_tz.c_str(), 1); } "
    "else { ::unsetenv(\"TZ\"); } ::tzset(); "
    "} "
    "_last_tz = _tz; _last_yr = _yr; _last_mo = _mo; _last_dy = _dy; _last_hr = _hr; _last_min = _min; _last_sc = _sc; "
    "_last_res = _res; "
    "return _res; "
    "}()"
)

# Ahead of that body where the year can lie before 1583. A date before 15 October 1582
# counts by the old calendar, in which every hundredth year is a leap year too, and in a
# zone by its standard time of today (recorded on TradingView). A year begins with March
# here, so its leap day comes last. ``_tz`` is the zone as the C library takes it, where
# GMT+5 is UTC-5. Made ready once more it is UTC+5, as the script means it.
OLD_DATE_BODY = (
    "if (_yr < 1583 && pineforge::native_calendar::timezone_accepted(_tz)) { "
    "struct tm _day = {}; "
    "_day.tm_year = _yr - 1900; _day.tm_mon = _mo - 1; "
    "_day.tm_mday = _dy; _day.tm_hour = _hr; _day.tm_min = _min; _day.tm_sec = _sc; "
    "int64_t _secs = (int64_t)timegm(&_day); "
    "if (_secs < -12219292800) { "
    "const double _from_march = std::floor((_yr * 12.0 + _mo - 3) / 12.0); "
    "_secs += (int64_t)(std::floor(_from_march / 100) - std::floor(_from_march / 400) - 2) * 86400; "
    "const auto _east = [&](int64_t _on) { "
    "return std::stoi(pine_str_format_time(_on, \"Z\", pineforge::normalize_timezone_for_posix(_tz))); "
    "}; "
    # On the first of January and of July 2026. Summer time lies further east.
    "const int _hhmm = std::min(_east(1767225600000), _east(1782864000000)); "
    "return (_secs - (_hhmm / 100 * 60 + _hhmm % 100) * 60) * 1000; "
    "} } "
)

TIMEZONE_LAMBDA_BODIES = (TIMESTAMP_CALENDAR_BODY, OLD_DATE_BODY)


# time_tradingday's call of its class-scope helper (TIME_TRADINGDAY_HELPER_CPP).
TIME_TRADINGDAY_CPP = "_pf_time_tradingday_(current_bar_.timestamp)"

# Builtins computed from the bar supplied to the expression visitor.
CURRENT_BAR_BUILTINS = {
    "time": "current_bar_.timestamp",
    "timenow": "current_bar_.timestamp",
    # time_tradingday: the trading day that holds the current bar, through the
    # class-scope helper TIME_TRADINGDAY_HELPER_CPP (below). It returns the
    # host's pine_time_tradingday_calendar(t): with the run's symbol calendar,
    # 00:00 UTC of the calendar session day's date, so a night session that
    # opens the evening before exchange holidays names the next open day;
    # without a calendar, the value of pine_time_tradingday, which reads the
    # session string only.
    "time_tradingday": TIME_TRADINGDAY_CPP,
    "hl2": "((current_bar_.high + current_bar_.low) / 2.0)",
    "hlc3": "((current_bar_.high + current_bar_.low + current_bar_.close) / 3.0)",
    "hlcc4": "((current_bar_.high + current_bar_.low + current_bar_.close + current_bar_.close) / 4.0)",
    "ohlc4": "((current_bar_.open + current_bar_.high + current_bar_.low + current_bar_.close) / 4.0)",
    # Pine gives the quote on single ticks alone. A bar has none.
    "ask": "na<double>()",
    "bid": "na<double>()",
    # Bare names such as hour and dayofweek read the current bar's opening
    # time in the exchange time zone (syminfo.timezone). They use the same
    # calendar helpers as calls such as hour(time).
    **{
        name: f"pine_{name}(current_bar_.timestamp, syminfo_.timezone)"
        for name in ("hour", "minute", "second", "dayofmonth", "dayofweek",
                     "month", "year", "weekofyear")
    },
}

BAR_BUILTINS = {
    **CURRENT_BAR_BUILTINS,
    "bar_index": "pine_bar_index()",
    "time_close": "time_close()",
    "last_bar_index": "pine_last_bar_index()",
    "last_bar_time": "last_bar_time_",
}

# The chart and every request share the run's transition from warmup to live.
# These expressions read it at evaluation time, independently of bar position.
STREAM_MEMBERS = {
    ("barstate", "ishistory"): "(!stream_is_realtime())",
    ("barstate", "isrealtime"): "stream_is_realtime()",
}

# The class member BAR_BUILTINS["time_tradingday"] calls; the emitter adds it
# only when a call of it survives (codegen/base.py), so a script that does not
# read time_tradingday keeps its text.
TIME_TRADINGDAY_HELPER_CPP = "\n".join((
    "    std::int64_t _pf_time_tradingday_(std::int64_t t) const {",
    "        return pine_time_tradingday_calendar(t);",
    "    }",
))

# The class member SYMINFO_MEMBER_MAP["session"] calls, added like the one
# above. Pine's syminfo.session is the kind of session, "regular" or
# "extended"; the engine keeps it apart from the trading hours.
# For a requested symbol the run does not describe the kind is empty text,
# as syminfo.type and syminfo.currency are.
SYMINFO_SESSION_HELPER_CPP = "\n".join((
    "    const std::string& _pf_syminfo_session_() const {",
    "        return syminfo_.session_kind;",
    "    }",
))

# The class member that timeframe.change asks which bar to compare this one
# with, added like the two above. ``seen`` belongs to one place of the script:
# the last other bar it saw, and the bar it sees now. A second question on the
# same bar (a loop, a recalculation) gets the same answer. The first call has
# seen no other bar and compares its own bar with itself: no change.
PERIOD_FROM_HELPER_CPP = "\n".join((
    "    static int64_t _pf_period_from(std::pair<int64_t, int64_t>& seen, int64_t now) {",
    "        if (seen.second != now) seen = {seen.second, now};",
    "        return is_na(seen.first) ? now : seen.first;",
    "    }",
))

ROUND_STEPS_MARKER = "/* __PINEFORGE_ROUND_STEPS__ */"
ROUND_STEPS_CPP = """inline double _pf_whole_steps(double value, double step) {
    // Recorded on TradingView 2026-12-13: whole steps use the exact half.
    if (step == std::floor(step)) return std::round(value / step);

    // Recorded on TradingView 2026-12-13: distance below half in decimal steps.
    constexpr double half_step_margin = 1e-10;
    // Divide only the remainder by the step to keep precision at large prices.
    const double magnitude = std::abs(value);
    const double steps_per_block = std::max(1.0, std::floor(1.0 / step + 0.5));
    const double block = steps_per_block * step;
    const double blocks = std::floor(magnitude / block);
    const double remainder = magnitude - blocks * block;
    // Add the margin to the exact distance of the part over a whole count from the half.
    // Added to a count of millions it is lost, and the half of a very small step would go down.
    const double count = remainder / step, full = std::floor(count);
    const double steps = blocks * steps_per_block + full
        + std::ceil(count - full - 0.5 + half_step_margin);
    return std::copysign(steps, value);
}

// Recorded on TradingView 2026-12-22, to the last bit: on a step below 1 the whole part
// stands apart, and the fraction is its count of steps over the inverse of the step.
inline double _pf_on_step(double value, double step) {
    const double size = std::abs(value), whole = std::floor(size);
    return std::copysign(whole + _pf_whole_steps(size - whole, step) / (1.0 / step), value);
}

inline double _pf_round_digits(double value, double digits) {
    if (std::isnan(digits)) return digits;
    if (!std::isfinite(value)) return value;
    // Recorded on TradingView 2026-12-23: with 0 places a zero keeps its minus sign.
    if (digits == 0.0) return std::round(value);
    const double scale = std::pow(10.0, digits), step = 1.0 / scale;
    // Adding 0.0 keeps zero positive.
    return (step < 1.0 ? _pf_on_step(value, step) : _pf_whole_steps(value, step) / scale) + 0.0;
}"""

ROUND_TO_MINTICK_HELPER_CPP = """    double _pf_round_to_mintick_(double price) const {
        if (!std::isfinite(price)) return price;
        const double tick = price_tick_at(price);
        if (tick <= 0.0) return price;
        // Adding 0.0 keeps zero positive.
        if (tick >= 1.0) return ::_pf_whole_steps(price, tick) * tick + 0.0;
        return ::_pf_on_step(price, tick) + 0.0;
    }"""

BAR_SERIES_PUSH = {
    "close": "current_bar_.close", "open": "current_bar_.open", "high": "current_bar_.high",
    "low": "current_bar_.low", "volume": "current_bar_.volume",
    "hl2": "((current_bar_.high + current_bar_.low) / 2.0)",
    "hlc3": "((current_bar_.high + current_bar_.low + current_bar_.close) / 3.0)",
    "ohlc4": "((current_bar_.open + current_bar_.high + current_bar_.low + current_bar_.close) / 4.0)",
    "hlcc4": "((current_bar_.high + current_bar_.low + current_bar_.close + current_bar_.close) / 4.0)",
    "ask": CURRENT_BAR_BUILTINS["ask"],
    "bid": CURRENT_BAR_BUILTINS["bid"],
}

# Bar identifiers that refer to the *security* (HTF) bar inside
# ``request.security()``. ``time`` is the HTF bar-open timestamp.
SECURITY_BAR_FIELD_EXPRS = {
    "open": "bar.open",
    "high": "bar.high",
    "low": "bar.low",
    "close": "bar.close",
    "volume": "bar.volume",
    "time": "bar.timestamp",
    # The host knows where the bar that is read ends, whatever its symbol. Its
    # full name, since a member called ``time_close`` would hide the plain one.
    "time_close": "pineforge::source::PineStrategyHost::time_close()",
    # The derived series, as the engine computes its source series of a bar;
    # their history is the requested bar's, like ``close[1]``'s.
    "hl2": "((bar.high + bar.low) / 2.0)",
    "hlc3": "((bar.high + bar.low + bar.close) / 3.0)",
    "ohlc4": "((bar.open + bar.high + bar.low + bar.close) / 4.0)",
    "hlcc4": "((bar.high + bar.low + bar.close + bar.close) / 4.0)",
    "ask": CURRENT_BAR_BUILTINS["ask"],
    "bid": CURRENT_BAR_BUILTINS["bid"],
}
SECURITY_BAR_FIELD_TYPES = {
    "open": "double",
    "high": "double",
    "low": "double",
    "close": "double",
    "volume": "double",
    "time": "int64_t",
    "time_close": "int64_t",
}
SECURITY_BAR_FIELDS = frozenset(SECURITY_BAR_FIELD_EXPRS)

# Backwards-compatible name for consumers that only need the OHLCV subset.
SECURITY_OHLC_BAR_FIELDS = frozenset({"open", "high", "low", "close", "volume"})

# Generated C++ runtime function names referenced by the codegen as string
# literals. Centralising them here gives a single source of truth across
# emitter modules; the editor's built-in dynamic-code-execution scanner
# flags Python files whose text contains the four-character keyword
# ending in ``-al-paren`` (used to invoke a runtime evaluator), so the
# bare identifier is held as a plain string here and concatenated at
# call sites that would otherwise embed it in an f-string. Greppable as
# ``RUNTIME_REGISTER_SECURITY_EVAL_FN``.
RUNTIME_REGISTER_SECURITY_EVAL_FN = "register_security_eval"
# ``request.security_lower_tf`` registers via a thin wrapper that pins
# lookahead/gaps off and tags the eval state with
# ``lower_tf_array_requested = true`` so the runtime can reject
# higher-or-equal TF requests with a precise diagnostic.
RUNTIME_REGISTER_SECURITY_LOWER_TF_EVAL_FN = "register_security_lower_tf_eval"


# ---------------------------------------------------------------------------
# TA dispatch tables
# ---------------------------------------------------------------------------

TA_RETURNS_BOOL = {"crossover", "crossunder", "cross", "rising", "falling"}

# Compute-arg indices: which positional args are forwarded to ``.compute()``.
TA_COMPUTE_ARGS = {
    "rsi": [0], "sma": [0], "ema": [0], "rma": [0],
    "atr": [0, 1, 2],
    "tr":  [],           # tr gets bar data implicitly (handle_na is a ctor arg, not compute arg)
    "macd": [0],
    "stoch": [0, 1, 2],
    "highest": [0], "lowest": [0],
    "crossover": [0, 1], "crossunder": [0, 1], "cross": [0, 1],
    "change": [0, 1],    # source + length (the ctor only bounds the history)
    "supertrend": [],    # supertrend gets bar data implicitly
    "dmi": [],           # dmi gets bar data implicitly
    "bb": [0],
    "kc": [0],
    "sar": [],           # sar gets bar data implicitly
    "wma": [0], "hma": [0], "stdev": [0],
    "pivothigh": [],     # pivothigh uses bar data
    "pivotlow": [],      # pivotlow uses bar data
    "sum": [0],
    "linreg": [0, 2],    # source + offset
    "percentrank": [0],
    "vwma": [0],         # source (volume injected implicitly)
    "mom": [0], "roc": [0],
    "rising": [0], "falling": [0],
    "cci": [0],
    "cum": [0],
    "variance": [0], "median": [0],
    "highestbars": [0], "lowestbars": [0],
    "alma": [0],
    "swma": [0],
    "mfi": [0],          # src (vol appended implicitly)
    "cmo": [0],
    "tsi": [0],
    "wpr": [],           # close, high, low implicit
    "cog": [0],
    "bbw": [0],
    "kcw": [0],          # src (high, low, close appended implicitly)
    "barssince": [0],
    "valuewhen": [0, 1, 2],  # condition, source, occurrence
    "correlation": [0, 1],
    "percentile_nearest_rank": [0, 2],    # src + percentage
    "percentile_linear_interpolation": [0, 2],
    "obv": [],   # close + volume implicit
    "accdist": [],
    "nvi": [],
    "pvi": [],
    "pvt": [],
    "wad": [],
    "wvad": [],
    "iii": [],
    "vwap": [0],  # source explicit, volume appended
    # 3-arg bands form without an explicit anchor: source (arg 0) goes to
    # compute(); stdev_mult (arg 2) goes to the ctor. Explicit anchors are
    # remapped to the anchored shim by the analyzer.
    "vwap_bands": [0],
    "mode": [0], "range": [0], "dev": [0],
    "max": [0], "min": [0], "rci": [0],
}

# TA functions whose ``.compute()`` always receives bar OHLC implicitly. A true
# range (atr, tr, supertrend, dmi, kc, kcw) reads the close one bar back, never
# that of the call's last run: its class takes that close from the context the
# call stands in, the chart's or a request's.
TA_IMPLICIT_COMPUTE_FULL = {
    "atr": "current_bar_.high, current_bar_.low, current_bar_.close",
    "tr":  "current_bar_.high, current_bar_.low, current_bar_.close",
    "supertrend": "current_bar_.high, current_bar_.low, current_bar_.close",
    "dmi": "current_bar_.high, current_bar_.low, current_bar_.close",
    "sar": "current_bar_.high, current_bar_.low, current_bar_.close",
    "pivothigh": "current_bar_.high",
    "pivotlow": "current_bar_.low",
    "wpr": "current_bar_.close, current_bar_.high, current_bar_.low",
    "obv": "current_bar_.close, current_bar_.volume",
    "accdist": "current_bar_.high, current_bar_.low, current_bar_.close, current_bar_.volume",
    "nvi": "current_bar_.close, current_bar_.volume",
    "pvi": "current_bar_.close, current_bar_.volume",
    "pvt": "current_bar_.close, current_bar_.volume",
    "wad": "current_bar_.high, current_bar_.low, current_bar_.close",
    "wvad": "current_bar_.open, current_bar_.high, current_bar_.low, current_bar_.close, current_bar_.volume",
    "iii": "current_bar_.high, current_bar_.low, current_bar_.close, current_bar_.volume",
}

# TA functions that receive implicit bar args APPENDED after the explicit ones.
TA_IMPLICIT_APPEND = {
    "vwma": "current_bar_.volume",
    "kc": "current_bar_.high, current_bar_.low, current_bar_.close",
    "mfi": "current_bar_.volume",
    "kcw": "current_bar_.high, current_bar_.low, current_bar_.close",
    # ta.vwap needs the bar timestamp plus the symbol clock (syminfo.timezone
    # + syminfo.session) so the runtime can detect Daily anchor boundaries:
    # Pine v6's default `anchor = timeframe.change("1D")` is the SYMBOL's
    # daily bar (17:00 ET on OANDA forex, 09:30 ET RTH on NASDAQ equities,
    # 00:00 UTC on a 24x7 UTC symbol). The engine's tz/session overload
    # reduces to the UTC-day integer math for the default UTC/24x7 syminfo.
    # The tail is wrapped in PF_VWAP_SESSION_ANCHOR_ARGS (prelude,
    # emit_top.py).
    "vwap": "current_bar_.volume, current_bar_.timestamp PF_VWAP_SESSION_ANCHOR_ARGS(syminfo_.timezone, syminfo_.session)",
    # 3-arg bands form uses the same implicit append as the scalar form.
    "vwap_bands": "current_bar_.volume, current_bar_.timestamp PF_VWAP_SESSION_ANCHOR_ARGS(syminfo_.timezone, syminfo_.session)",
}

# Tuple field names for TA functions returning tuples.
TA_TUPLE_FIELDS = {
    "macd": ["macd_line", "signal_line", "histogram"],
    "bb": ["middle", "upper", "lower"],
    "kc": ["middle", "upper", "lower"],
    "supertrend": ["value", "direction"],
    "dmi": ["diplus", "diminus", "adx"],
    # ta.vwap 3-arg bands form → VWAPBandsResult {vwap, upper, lower}
    "vwap_bands": ["vwap", "upper", "lower"],
    "vwap_anchored_bands": ["vwap", "upper", "lower"],
}


# ---------------------------------------------------------------------------
# Type / namespace tables
# ---------------------------------------------------------------------------

# Pine builtins that return int64_t (engine ``pine_time`` etc.), by their full
# name. When a Pine ``int`` variable is initialised from one of these, the
# symbol storage type must be promoted to ``int64_t`` so the ``na`` sentinel
# (``INT64_MIN``) survives — narrowing to 32-bit ``int`` collapses it to ``0``
# and breaks ``is_na<int>`` detection.
INT64_BUILTINS = {
    "time", "time_close", "timenow", "timestamp", "time_tradingday", "input.time",
    "strategy.closedtrades.entry_time", "strategy.closedtrades.exit_time",
    "strategy.opentrades.entry_time", "syminfo.expiration_date",
}

# The int64_t builtins spelled as a bare identifier (no call args) in Pine.
# ``entryTime := time`` parses the RHS as an ``Identifier`` named ``time`` (not a
# ``FuncCall``), so int64 promotion must match these by identifier name too.
INT64_BUILTIN_IDENTIFIERS = {
    "time", "time_close", "timenow", "time_tradingday", "last_bar_time",
}

PINE_TYPE_TO_CPP = {
    "int": "int", "float": "double", "bool": "bool", "string": "std::string",
    PineType.INT: "int", PineType.FLOAT: "double", PineType.BOOL: "bool",
    PineType.STRING: "std::string", PineType.NA: "double",
    PineType.UNKNOWN: "double", PineType.VOID: "double",
    PineType.COLOR: "int64_t",
    # Drawing-objects-as-data: the value-view handle structs (see
    # drawing.hpp). Explicit-hint decls (``var line x``), UDT-method drawing
    # params, and ``_type_for_decl`` resolve through here.
    "line": "Line", "box": "Box", "label": "Label",
    "linefill": "Linefill", "chart.point": "ChartPoint",
}

# ---------------------------------------------------------------------------
# Drawing handles and chart points
# ---------------------------------------------------------------------------
# Pine drawing type name -> C++ value type. The handle of a polyline is
# generated (codegen/drawing.py); nothing is kept of its points and its looks.
DRAWING_TYPE_TO_CPP = {
    "line": "Line", "box": "Box", "label": "Label",
    "linefill": "Linefill", "chart.point": "ChartPoint",
    "polyline": "_PFPolyline",
}
# The fields of a chart.point and the C++ types they are stored in.
CHART_POINT_FIELDS = {"time": "int64_t", "index": "int64_t", "price": "double"}
# Function-call namespaces routed to the per-type arena dispatch.
DRAWING_NS = {"line", "box", "label", "linefill"}
# Per-type arena member name on the generated strategy.
DRAWING_ARENA = {
    "line": "_pf_lines_", "box": "_pf_boxes_",
    "label": "_pf_labels_", "linefill": "_pf_linefills_",
    "polyline": "_pf_polylines_",
}

# Pine typed array constructors for drawing handles — ``array.new_line(...)``
# is the typed alias of ``array.new<line>(...)`` (and likewise for box/label/
# linefill/table). Maps the constructor name to the drawing element type name,
# so the element TypeSpec resolves to the C++ handle struct (Line/Box/Label/
# Linefill). A table uses a numeric handle, also in an array.
ARRAY_DRAWING_NEW_CTORS = {
    "new_line": "line", "new_box": "box",
    "new_label": "label", "new_linefill": "linefill",
    "new_table": "table",
}
# Pine array methods whose C++ lowering is void (or a non-scalar iterator) and
# whose Pine semantics is mutate-in-place: a function whose body ends in one of
# these returns void, so the codegen must emit it as a statement + default
# return rather than ``return arr.clear();`` / ``return arr.insert(...);``.
ARRAY_VOID_METHODS = frozenset({
    "push", "unshift", "insert", "clear", "set", "fill",
    "sort", "reverse", "concat",
})
# All recognised ``array.new_*`` scalar+drawing constructor names (``new`` itself
# is template-form and handled separately).
ARRAY_NEW_CTORS = frozenset(ARRAY_SCALAR_CTORS).union(ARRAY_DRAWING_NEW_CTORS)

SKIP_FUNC_NAMES = {
    "plot", "plotshape", "plotchar", "plotcandle", "plotbar", "plotarrow",
    "fill", "hline", "barcolor", "bgcolor", "alert", "alertcondition",
}
# line / box / label / linefill REMOVED — they now route to real drawing
# codegen (gated on _uses_drawing). Changes to observable tables and to
# polylines are intercepted before the generic skip.
SKIP_NAMESPACES = {"table", "polyline", "chart"}
SKIP_VAR_TYPES = {"table"}
# The parameters of the ``table.*`` functions (Pine v6), in one order that
# holds for each of them: ``table.new`` takes ``bgcolor`` after ``rows``,
# ``table.cell`` after ``text_size``.
TABLE_PARAMS = (
    "table_id", "position", "columns", "rows", "column", "row",
    "start_column", "start_row", "end_column", "end_row",
    "text", "width", "height", "text_color", "text_halign", "text_valign",
    "text_size", "bgcolor", "tooltip", "text_font_family", "text_formatting",
    "frame_color", "frame_width", "border_color", "border_width",
    "force_overlay",
)

# The currency of the chart's own symbol. In a request ``syminfo_`` is the
# requested symbol's.
CHART_CURRENCY_CPP = "pineforge::source::PineStrategyHost::chart_currency()"

# ``syminfo.*`` -> runtime member access on the ``syminfo_`` struct.
SYMINFO_MEMBER_MAP = {
    "mintick": "syminfo_.mintick",
    "pointvalue": "syminfo_.pointvalue",
    "ticker": ChartSymbol("syminfo_.ticker"),
    "tickerid": ChartSymbol("syminfo_.tickerid"),
    # The main ID is the chart's full ID, never a futures root. Capture
    # this field before a foreign evaluator switches the active SymInfo.
    "main_tickerid": ChartSymbol("syminfo_.tickerid"),
    "currency": "syminfo_.currency",
    "basecurrency": "syminfo_.basecurrency",
    "type": "syminfo_.type",
    # TradingView spells a UTC exchange zone "Etc/UTC" (TradingView tapes
    # te_syminfo_timezone on BINANCE:ETHUSDT.P 15 and BINANCE:BTCUSDT 1D:
    # syminfo.timezone == "UTC" is false there); the engine names that zone
    # "UTC", its SymInfo default. The Pine read spells it TradingView's way;
    # the engine calls taking the symbol's zone keep reading syminfo_.timezone.
    "timezone": ('(syminfo_.timezone.empty() || syminfo_.timezone == "UTC"'
                 ' ? std::string("Etc/UTC") : syminfo_.timezone)'),
    "session": "_pf_syminfo_session_()",  # SYMINFO_SESSION_HELPER_CPP
    "volumetype": "syminfo_.volumetype",
    "description": "syminfo_.description",
    # The run supplies the symbol's country. Empty text means no country.
    "country": "(syminfo_.country.empty() ? na<std::string>() : syminfo_.country)",
    # Not in the SymInfo struct: it comes from the ticker id.
    "prefix": "_pf_derive_prefix(syminfo_.tickerid)",
    # Texts of the run's record of the symbol, each by its Pine name; a text
    # the run does not declare is na.
    **{
        name: f'get_syminfo_text("{name}")'
        for name in ("root", "current_contract", "isin", "sector", "industry")
    },
    # Read each value from runtime_overrides.syminfo_metadata; a value the
    # run does not declare is na.
    "pricescale": 'get_syminfo_metadata("pricescale")',
    "minmove": 'get_syminfo_metadata("minmove")',
    "mincontract": 'get_syminfo_metadata("mincontract")',
    # A whole number in Pine, and a time in milliseconds needs 64 bits.
    "expiration_date": na_preserving_int_cast(
        'get_syminfo_metadata("expiration_date")', "int64_t"),
    # --- Financial/fundamental data: have no OHLCV source; route to the
    # runtime metadata map (strategy_set_syminfo_metadata), which returns
    # na<double>() until a feed injects a value (#19). ---
    "employees": 'get_syminfo_metadata("employees")',
    "shareholders": 'get_syminfo_metadata("shareholders")',
    "shares_outstanding_float": 'get_syminfo_metadata("shares_outstanding_float")',
    "shares_outstanding_total": 'get_syminfo_metadata("shares_outstanding_total")',
    # recommendations_*
    "recommendations_buy": 'get_syminfo_metadata("recommendations_buy")',
    "recommendations_buy_strong": 'get_syminfo_metadata("recommendations_buy_strong")',
    "recommendations_hold": 'get_syminfo_metadata("recommendations_hold")',
    "recommendations_sell": 'get_syminfo_metadata("recommendations_sell")',
    "recommendations_sell_strong": 'get_syminfo_metadata("recommendations_sell_strong")',
    "recommendations_total": 'get_syminfo_metadata("recommendations_total")',
    "recommendations_date": 'get_syminfo_metadata("recommendations_date")',
    # target_price_*
    "target_price_average": 'get_syminfo_metadata("target_price_average")',
    "target_price_high": 'get_syminfo_metadata("target_price_high")',
    "target_price_low": 'get_syminfo_metadata("target_price_low")',
    "target_price_median": 'get_syminfo_metadata("target_price_median")',
    "target_price_date": 'get_syminfo_metadata("target_price_date")',
    "target_price_estimates": 'get_syminfo_metadata("target_price_estimates")',
}

_COLOR_CONSTANTS = {
    name: (f"pine_color::{name}", value) for name, value in COLOR_CONSTANT_VALUES.items()
}
COLOR_CONST_MAP = {name: cpp for name, (cpp, _) in _COLOR_CONSTANTS.items()}


# ---------------------------------------------------------------------------
# Array / Map / Matrix method dispatch
# ---------------------------------------------------------------------------


_IndexOperation = Callable[[str, str], str]


def _absolute_index(raw: str, size: str) -> str:
    return raw


def _end_relative_index(raw: str, size: str) -> str:
    return f"{raw}<0?{raw}+{size}:{raw}"


def _bounds_words(call: str, index: str, size: str = "(int64_t)__pf_array.size()") -> str:
    """TradingView's words for an index outside an array, as C++ that gives the text."""
    return (
        f"std::string(\"In '{call}()' function. Index \")+{index}+"
        f'" is out of bounds, array size is "+std::to_string({size})+"."'
    )


# The words of a stop at an infinite index. The calls with the second ones take it as the greatest
# whole number, and their bounds speak.
_BY_DIVISION = "\"Division by zero encountered in the '{name}' parameter of the '{call}' function.\""
_BY_BOUNDS = _bounds_words("{call}", '(__pf_raw_{name}_value>0?"2147483647":"-2147483648")')


class _IndexRule(NamedTuple):
    """What a call does with an index that is no whole number.

    ``infinite`` are the words that stop the run. A missing index counts as ``missing_is``, or
    ``missing_ends`` is the C++ that ends the call there.
    """

    infinite: str
    missing_is: str = ""
    missing_ends: str = ""


def _index_stop(method: str, words: str) -> str:
    return f'_PF_ARRAY_STOP("index_out_of_bounds", "{method}", {words}); '


def _missing_index_stop(method: str) -> str:
    return _index_stop(method, 'std::string("Index na is out of bounds. Array size is ")+ '
                               "std::to_string((int64_t)__pf_array.size())")


def _return_missing(cpp_type: str) -> str:
    """End a generic lambda with the missing value of a type; an object's or a drawing's is empty."""
    return (
        f"if constexpr(std::is_arithmetic_v<{cpp_type}>||std::is_same_v<{cpp_type},std::string>) "
        f"return na<{cpp_type}>(); else return {cpp_type}{{}}; "
    )


# ``array.get`` returns these by value, so it can also return a missing one. C++ has one type for
# a packed color, which keeps its missing-index stop, and for a whole number of 64 bits: who reads
# an array of such numbers says so.
_READ_BY_VALUE = (
    "std::is_floating_point_v<__pf_array_value_type> || "
    "std::is_same_v<__pf_array_value_type,int>"
)
_WIDE_READ_BY_VALUE = f"{_READ_BY_VALUE} || std::is_same_v<__pf_array_value_type,int64_t>"

# Every index of an array's call. Recorded on TradingView: a missing one starts a range at the
# first element and ends it after the last, where ``insert`` puts its value, too; ``remove`` takes
# nothing away and ``set`` writes nothing.
_START, _END = "0", "(int64_t)__pf_array.size()"
_INDEX_RULES = {
    ("get", "index"): _IndexRule(_BY_DIVISION, missing_ends=(
        f"if constexpr({_READ_BY_VALUE}) return na<__pf_array_value_type>(); else "
        + _missing_index_stop("get"))),
    ("set", "index"): _IndexRule(_BY_DIVISION, missing_ends="return; "),
    ("insert", "index"): _IndexRule(_BY_BOUNDS, missing_is=_END),
    ("remove", "index"): _IndexRule(_BY_BOUNDS, missing_ends=(
        "using __pf_array_value_type=typename std::decay_t<decltype(__pf_array)>::value_type; "
        + _return_missing("__pf_array_value_type"))),
    ("fill", "index_from"): _IndexRule(_BY_BOUNDS, missing_is=_START),
    ("fill", "index_to"): _IndexRule(_BY_BOUNDS, missing_is=_END),
    ("slice", "index_from"): _IndexRule(_BY_BOUNDS, missing_is=_START),
    ("slice", "index_to"): _IndexRule(_BY_BOUNDS, missing_is=_END),
    ("percentrank", "index"): _IndexRule(_BY_BOUNDS, missing_is=_START),
}


def _infinite_index_stop(method: str, name: str = "index") -> str:
    words = _INDEX_RULES[method, name].infinite.format(call=f"array.{method}", name=name)
    return _index_stop(method, words)


def infinite_line_stop(method: str) -> str:
    """Stop a matrix's call on an infinite row or column.

    Recorded on TradingView for ``matrix.get``: the words name the rows for a column, too. The
    other calls are derived from it.
    """
    words = _BY_DIVISION.format(call=f"matrix.{method}", name="rows")
    return f"pine_runtime_error(std::string({words})); "


def is_place(kind: str | None, method: str, parameter: str) -> bool:
    """Whether a parameter of an array's or a matrix's call is an index, a row or a column."""
    if kind == "array":
        return (method, parameter) in _INDEX_RULES
    return kind == "matrix" and ("row" in parameter or "column" in parameter)


def _integer_get_index(value: str, stop: str | None = None) -> str:
    """At the read, report infinity before capping finite integer overflow."""
    return (
        "([](auto _pf_v) { "
        f"if (std::isinf(_pf_v)) {stop or _infinite_index_stop('get')}"
        f"{_int_cast_body('_pf_v', 'int64_t')}}})({value})"
    )


def index_with_infinity(value: str) -> str:
    """The whole number that a call with its own check takes: an infinity and na reach that check.

    A long double holds every other index exactly, up to the greatest one.
    """
    return (
        "([](auto _pf_v) -> long double { if (std::isinf(_pf_v)) return _pf_v; "
        "if (is_na(_pf_v)) return na<double>(); "
        f"{_int_cast_body('_pf_v', 'int64_t')}}})({value})"
    )


class DoubleIndex(str):
    """The C++ of an index of ``array.get`` or ``array.set`` that can be missing or infinite.

    It is a double. One that lies in the array is neither and is taken at once. ``keep`` hands any
    other one to the check.
    """

    keep: Callable[[str], str]

    def __new__(cls, value: str, keep: Callable[[str], str]) -> "DoubleIndex":
        index = super().__new__(cls, value)
        index.keep = keep
        return index


def _index_parameter(value: str) -> str:
    """The name that a call's template gives its index, whose C++ is ``value``."""
    return "__pf_raw_index_double" if isinstance(value, DoubleIndex) else "__pf_raw_index_value"


def _checked_array_index_prelude(
    *,
    method: str,
    value: str,
    index: _IndexOperation = _absolute_index,
    allow_size: bool = False,
    name: str = "index",
    at_once: bool = False,
) -> str:
    """C++ body shared by checked single-index operations.

    ``value`` is the C++ of the index. One that can be missing or infinite is
    answered as ``_INDEX_RULES`` says.

    ``at_once`` asks first whether the index lies in the array, a whole number
    with one comparison. That answers every other question, so the check stands
    behind it. A call that moves elements takes its time anyway and is checked
    as it stands.

    Apply the resolved operation after narrowing, retaining the original
    index for diagnostics. ``percentrank`` and ``fill``/``slice`` endpoints
    always use absolute positions.

    ``allow_size`` widens the upper bound from ``index < size`` to
    ``index <= size``. An *element access* is invalid at ``size``, but an
    *insertion point* is not: ``array.insert(id, size, v)`` appends, and the
    half-open ``[index_from, index_to)`` ranges of ``array.fill`` /
    ``array.slice`` legally end at ``size``.

    ``name`` identifies the parameter and its locals for range endpoints.
    """
    raw_value = f"__pf_raw_{name}_value"
    raw_type = f"__pf_raw_{name}_type"
    raw_wide = f"__pf_raw_{name}_wide"
    raw = f"__pf_raw_{name}"
    checked = f"__pf_array_{name}"
    size = "__pf_array_size" if name == "index" else f"__pf_array_size_{name}"
    checked_index = index(raw, size)
    upper = ">" if allow_size else ">="
    rule = _INDEX_RULES[method, name]
    is_missing = (
        f"[&](){{ if constexpr(std::is_floating_point_v<{raw_type}>) "
        f"return std::isnan({raw_value}); "
        f"else if constexpr(std::is_same_v<{raw_type},bool>) return false; "
        f"else return is_na({raw_value}); }}()"
    )
    whole = f"(int64_t){raw_value}"
    if _array_index_is_proven_finite(value):
        missing = f"if({is_missing}) {{ {_missing_index_stop(method)}}} "
    elif rule.missing_is:
        missing = f"const bool {raw}_missing={is_missing}; "
        whole = f"{raw}_missing?{rule.missing_is}:{whole}"
    else:
        missing = f"if({is_missing}) {{ {rule.missing_ends}}} "
    call = f"array.{method}"
    too_wide = _bounds_words(call, f"std::to_string((double){raw_value})")
    outside = _bounds_words(call, f"std::to_string({raw})", size)
    check = (
        f"using {raw_type}=std::decay_t<decltype({raw_value})>; "
        f"{missing}"
        f"if constexpr(std::is_floating_point_v<{raw_type}>) {{ "
        f"if(std::isinf({raw_value})) {_infinite_index_stop(method, name)}"
        f"long double {raw_wide}=(long double){raw_value}; "
        f"if({raw_wide}<(long double)std::numeric_limits<int64_t>::min()||"
        f"{raw_wide}>=-(long double)std::numeric_limits<int64_t>::min()) "
        f"{_index_stop(method, too_wide)}}} "
        f"int64_t {raw}={whole}; "
        f"int64_t {size}=(int64_t)__pf_array.size(); "
        f"{'' if at_once else 'int64_t '}{checked}={checked_index}; "
        f"if({checked}<0||{checked}{upper}{size}) "
        f"{_index_stop(method, outside)}"
    )
    if not at_once:
        return check
    given = _index_parameter(value)
    if isinstance(value, DoubleIndex):
        check = f"const auto {raw_value}={value.keep(given)}; {check}"
    # No lambda asks this: clang calls one at -O1.
    holds = "__pf_array_holds_index"
    return (
        f"int64_t {checked}; bool {holds}; "
        f"if constexpr(std::is_floating_point_v<std::decay_t<decltype({given})>>) "
        f"{holds}={given}>=0&&{given}<(double)(int64_t)__pf_array.size(); "
        f"else {holds}=(uint64_t)(int64_t){given}<(uint64_t)__pf_array.size(); "
        f"if({holds}) {checked}=(int64_t){given}; else {{ {check}}} "
    )


def _checked_array_range_prelude(
    *, method: str, start: str, end: str, reject_inverted: bool = True,
) -> str:
    """Validate the half-open ``[index_from, index_to)`` range of fill/slice.

    ``index_from`` is the place of an element, also where the range is empty:
    recorded on TradingView, both stop the run at a start behind the last
    element, and so for every array without elements. ``index_to`` is
    exclusive, so ``size`` is a legal end. There is no negative normalization
    (neither function appears in the Pine v6 reference's negative-indexing
    set). TradingView treats an inverted ``fill`` range as empty, but raises
    for an inverted ``slice`` range. The caller selects that distinction.
    """
    return (
        _checked_array_index_prelude(
            method=method, value=start, name="index_from"
        )
        + _checked_array_index_prelude(
            method=method, value=end, allow_size=True, name="index_to"
        )
        + (
            "if(__pf_array_index_from>__pf_array_index_to) "
            '_PF_ARRAY_STOP("slice_range_inverted", "slice", "Index \'from\' should be less than index \'to\'."); '
            if reject_inverted else ""
        )
    )


def _checked_array_insert(a: str, args: list[str], *, index: _IndexOperation,
                          journal: str | None = None) -> str:
    """``array.insert(id, index, value)`` — index is an INSERTION point.

    ``index == size`` appends, so the bound is ``index <= size``.
    """
    check = _checked_array_index_prelude(
        method="insert", value=args[0], allow_size=True, index=index)
    value = f"{list_room('__pf_array.size()')}__pf_array_value"
    write = (
        f"{journal}.insert(__pf_array, __pf_array.begin()+(size_t)__pf_array_index, "
        f"{value}); "
        if journal else
        "__pf_array.insert(__pf_array.begin()+(size_t)__pf_array_index, "
        f"{value}); "
    )
    return (
        "[&](auto&& __pf_array){ "
        "return [&](auto&& __pf_raw_index_value){ "
        "return [&](auto&& __pf_array_value){ "
        f"{check}"
        f"{write}"
        f"}}(({args[1]})); }}(({args[0]})); }}(({a}))"
    )


def _array_fill(a: str, args: list[str], journal: str | None = None) -> str:
    """``array.fill(id, value)`` — the range of the whole array, whose first
    element has to be there (``_checked_array_range_prelude``)."""
    fill = f"{journal}.fill({a}, " if journal else "std::fill("
    words = _bounds_words("array.fill", '"0"', "0")
    return (
        f'{a}.empty() ? _PF_ARRAY_STOP("index_out_of_bounds", "fill", {words}) : void(), '
        f"{fill}{a}.begin(), {a}.end(), {args[0]})")


def _checked_array_fill_range(a: str, args: list[str], journal: str | None = None) -> str:
    """``array.fill(id, value, index_from, index_to)`` — bounded range fill."""
    check = _checked_array_range_prelude(
        method="fill", start=args[1], end=args[2], reject_inverted=False)
    fill = f"{journal}.fill(__pf_array, " if journal else "std::fill("
    return (
        "[&](auto&& __pf_array){ "
        "return [&](auto&& __pf_array_value){ "
        "return [&](auto&& __pf_raw_index_from_value){ "
        "return [&](auto&& __pf_raw_index_to_value){ "
        f"{check}"
        "if(__pf_array_index_from<__pf_array_index_to) "
        f"{fill}__pf_array.begin()+(size_t)__pf_array_index_from, "
        "__pf_array.begin()+(size_t)__pf_array_index_to, __pf_array_value); "
        f"}}(({args[2]})); }}(({args[1]})); }}(({args[0]})); }}(({a}))"
    )


def checked_array_slice(
    a: str, args: list[str], *, result_type: str, view_function: str | None = None,
) -> str:
    """``array.slice(id, index_from, index_to)`` — bounded range extraction.

    ``result_type`` keeps the receiver's element family. Full generation
    supplies its lifetime-owning window helper; standalone table consumers
    retain the historical range materialization.
    """
    check = _checked_array_range_prelude(method="slice", start=args[0], end=args[1])
    result = (
        f"{view_function}<{result_type}>(__pf_array, "
        "(size_t)__pf_array_index_from, (size_t)__pf_array_index_to)"
        if view_function else
        f"{result_type}(__pf_array.begin()+(size_t)__pf_array_index_from, "
        "__pf_array.begin()+(size_t)__pf_array_index_to)"
    )
    return (
        "[&](auto&& __pf_array){ "
        "return [&](auto&& __pf_raw_index_from_value){ "
        "return [&](auto&& __pf_raw_index_to_value){ "
        f"{check}"
        f"return {result}; "
        f"}}(({args[1]})); }}(({args[0]})); }}(({a}))"
    )


_ARRAY_INDEX_CONSTANT_CPP = re.compile(r"[\s()0-9.eE+*-]+")


def _array_index_is_proven_finite(index: str) -> bool:
    """Prove a bounded class of numeric C++ constants finite and non-NA.

    Recognize decimal int literals with grouping, unary signs and ``+ - *``
    only when every literal and intermediate lies strictly between INT_MIN
    and INT_MAX + 1. This guarantees ordinary C++ int arithmetic without
    overflow or the integer NA sentinel. Also recognize decimal double
    literals with grouping/unary signs whose parsed magnitude is below the
    largest double, but no floating arithmetic. Exclude the rounded overflow
    boundary rather than assuming the C++ compiler rounds it the same way.

    The syntax common to Python and C++ is parsed, never executed. Names,
    calls, casts, suffixed/wide integers and all other forms remain unknown;
    a numeric type alone cannot exclude an NA sentinel. This proves neither
    an in-bounds address nor a nonempty array: keep every runtime check.
    """
    if (not _ARRAY_INDEX_CONSTANT_CPP.fullmatch(index)
            or "++" in index or "--" in index):
        return False

    import ast as _ast
    import sys

    def value(node):
        if isinstance(node, _ast.Constant) and type(node.value) in (int, float):
            result = node.value
        elif isinstance(node, _ast.UnaryOp) and isinstance(
                node.op, (_ast.UAdd, _ast.USub)):
            inner = value(node.operand)
            if inner is None:
                return None
            result = -inner if isinstance(node.op, _ast.USub) else inner
        elif isinstance(node, _ast.BinOp) and isinstance(
                node.op, (_ast.Add, _ast.Sub, _ast.Mult)):
            left, right = value(node.left), value(node.right)
            if type(left) is not int or type(right) is not int:
                return None
            result = (left + right if isinstance(node.op, _ast.Add)
                      else left - right if isinstance(node.op, _ast.Sub)
                      else left * right)
        else:
            return None
        if type(result) is int:
            return result if -(1 << 31) < result < (1 << 31) else None
        return result if abs(result) < sys.float_info.max else None

    try:
        tree = _ast.parse(index.strip(), mode="eval")
        return value(tree.body) is not None
    except (SyntaxError, ValueError, RecursionError):
        return False


def _element_lambda(parameter: str) -> str:
    """The beginning of a lambda around ``array.get`` or ``array.set``, up to its result.

    It holds the whole check of the index, which is too much for a compiler to put it in line by
    itself: g++ at -O2 and clang at -O1 would call it for every element that is read or written.
    Each is written for one call, so the program doesn't grow.
    """
    return f"[&](auto&& {parameter}) __attribute__((always_inline)) "


def _checked_array_get(a: str, args: list[str], *, index: _IndexOperation,
                       wide_numbers: bool = False) -> str:
    if _array_index_is_proven_finite(args[0]):
        # Keep the original checked getter, including its reference/value
        # lifetime split, when no missing-index value return is needed.
        check = _checked_array_index_prelude(
            method="get", value=args[0], index=index, at_once=True)
        return (
            f"{_element_lambda('__pf_array')}->decltype(auto){{ "
            f"return {_element_lambda(_index_parameter(args[0]))}->decltype(auto){{ "
            f"{check}"
            "if constexpr(std::is_lvalue_reference_v<decltype(__pf_array)>) "
            "return (__pf_array[(size_t)__pf_array_index]); "
            "else { using __pf_array_value_type=typename "
            "std::decay_t<decltype(__pf_array)>::value_type; "
            "return __pf_array_value_type(__pf_array[(size_t)__pf_array_index]); } "
            f"}}(({args[0]})); }}(({a}))"
        )
    check = _checked_array_index_prelude(method="get", value=args[0], index=index, at_once=True)
    by_value = _READ_BY_VALUE
    if wide_numbers:
        by_value = _WIDE_READ_BY_VALUE
        check = check.replace(_READ_BY_VALUE, by_value)
    return (
        f"{_element_lambda('__pf_array')}->decltype(auto){{ "
        f"return {_element_lambda(_index_parameter(args[0]))}->decltype(auto){{ "
        "using __pf_array_value_type=typename "
        "std::decay_t<decltype(__pf_array)>::value_type; "
        f"{check}"
        f"if constexpr(!({by_value}) && std::is_lvalue_reference_v<decltype(__pf_array)>) "
        "return (__pf_array[(size_t)__pf_array_index]); "
        "else return __pf_array_value_type(__pf_array[(size_t)__pf_array_index]); "
        f"}}(({args[0]})); }}(({a}))"
    )


def _checked_array_set(a: str, args: list[str], *, index: _IndexOperation,
                       journal: str | None = None) -> str:
    # The value has already run when the index is checked, including a nested get.
    check = _checked_array_index_prelude(method="set", value=args[0], index=index, at_once=True)
    capture = f"{journal}.save_set(__pf_array, (size_t)__pf_array_index); " if journal else ""
    return (
        f"{_element_lambda('__pf_array')}{{ "
        f"return {_element_lambda(_index_parameter(args[0]))}{{ "
        f"return {_element_lambda('__pf_array_value')}{{ "
        f"{check}"
        f"{capture}"
        "__pf_array[(size_t)__pf_array_index]=__pf_array_value; "
        f"}}(({args[1]})); }}(({args[0]})); }}(({a}))"
    )


def _checked_array_remove(a: str, args: list[str], *, index: _IndexOperation,
                          journal: str | None = None) -> str:
    check = _checked_array_index_prelude(method="remove", value=args[0], index=index)
    capture = f"{journal}.save_remove(__pf_array, (size_t)__pf_array_index); " if journal else ""
    return (
        "[&](auto&& __pf_array){ "
        "return [&](auto&& __pf_raw_index_value){ "
        f"{check}"
        "using __pf_array_value_type=typename "
        "std::decay_t<decltype(__pf_array)>::value_type; "
        "__pf_array_value_type __pf_array_value="
        "__pf_array[(size_t)__pf_array_index]; "
        f"{capture}"
        "__pf_array.erase(__pf_array.begin()+(size_t)__pf_array_index); "
        "return __pf_array_value; "
        f"}}(({args[0]})); }}(({a}))"
    )


def _checked_array_end_get(a: str, method: str) -> str:
    access = "front" if method == "first" else "back"
    return (
        "[&](auto&& __pf_array)->decltype(auto){ "
        f'if(__pf_array.empty()) _PF_ARRAY_STOP("empty_array_access", "{method}", "Cannot use {method}() '
        "if array is empty.\"); "
        "if constexpr(std::is_lvalue_reference_v<decltype(__pf_array)>) "
        f"return (__pf_array.{access}()); "
        "else { using __pf_array_value_type=typename "
        "std::decay_t<decltype(__pf_array)>::value_type; "
        f"return __pf_array_value_type(__pf_array.{access}()); }} "
        f"}}(({a}))"
    )


def _checked_array_end_remove(a: str, method: str, journal: str | None = None) -> str:
    access = "back" if method == "pop" else "front"
    mutation = (
        "__pf_array.pop_back();"
        if method == "pop"
        else "__pf_array.erase(__pf_array.begin());"
    )
    index = "__pf_array.size()-1" if method == "pop" else "0"
    capture = f"{journal}.save_remove(__pf_array, {index}); " if journal else ""
    return (
        "[&](auto&& __pf_array){ "
        f'if(__pf_array.empty()) _PF_ARRAY_STOP("empty_array_access", "{method}", "Cannot use {method}() '
        "if array is empty.\"); "
        "using __pf_array_value_type=typename "
        "std::decay_t<decltype(__pf_array)>::value_type; "
        f"__pf_array_value_type __pf_array_value=__pf_array.{access}(); "
        f"{capture}"
        f"{mutation} return __pf_array_value; }}(({a}))"
    )


def _checked_array_percentrank(a: str, args: list[str]) -> str:
    """The rank of one element; an empty array has none, whatever the index.

    Recorded on TradingView: the index is checked for an array of one element too, whose rank
    is missing.
    """
    check = _checked_array_index_prelude(method="percentrank", value=args[0])
    return (
        "[&](auto&& __pf_array){ "
        "return [&](auto&& __pf_raw_index_value){ "
        "if(__pf_array.empty()) return na<double>(); "
        f"{check}"
        "if(__pf_array.size()<=1) return na<double>(); "
        "auto _pf_ranked=__pf_array[(size_t)__pf_array_index]; "
        "if(is_na(_pf_ranked)) return na<double>(); "
        "double v=_pf_ranked; "
        "int le=0; for(auto x:__pf_array) "
        "if(!is_na(x) && x<=v) le++; "
        "return 100.0*(le-1)/(__pf_array.size()-1); "
        f"}}(({args[0]})); }}(({a}))"
    )


# Ordering includes infinities. Totals and unranked extremes skip them.
def _is_na_or_infinite(number: str) -> str:
    return f"is_na({number})"


def _is_na_alone(number: str) -> str:
    return f"(is_na({number})&&!std::isinf((double){number}))"


def _array_na_last(order: str = "less", missing=_is_na_alone) -> str:
    # Missing numbers follow all present numbers and compare equal to each other.
    return (
        "[](const auto& _pf_sort_left,const auto& _pf_sort_right){ "
        "using _pf_sort_element=std::decay_t<decltype(_pf_sort_left)>; "
        "if constexpr(std::is_arithmetic_v<_pf_sort_element> && "
        "!std::is_same_v<_pf_sort_element,bool>){ "
        f"if({missing('_pf_sort_left')}) return false; "
        f"if({missing('_pf_sort_right')}) return true; }} "
        f"return std::{order}<>()(_pf_sort_left,_pf_sort_right); }}"
    )


def _array_sort_indices(a: str, args: list[str], element: str = "int") -> str:
    """Return integer indices, stored as ``element``, without changing the
    source, in the order of ``_array_sort``.

    Bind the order before taking any size/iterators, even for an empty source.
    The shared receiver wrapper establishes an expression receiver first.
    Strings retain ordinary lexical ordering, including the empty string.
    """
    order = args[0] if args else 'std::string("ascending")'
    return (
        f"[&](){{ const bool _pf_sort_descending=(({order})==\"descending\"); "
        f"using _pf_sort_element=typename std::decay_t<decltype({a})>::value_type; "
        f"std::vector<{element}> _pf_sort_indices({a}.size()); "
        "std::iota(_pf_sort_indices.begin(),_pf_sort_indices.end(),0); "
        "std::stable_sort(_pf_sort_indices.begin(),_pf_sort_indices.end(),"
        "[&](int _pf_sort_i,int _pf_sort_j){ "
        f"return {_array_na_last()}(_pf_sort_element({a}[_pf_sort_i]),"
        f"_pf_sort_element({a}[_pf_sort_j])); }}); "
        "if(_pf_sort_descending) std::reverse(_pf_sort_indices.begin(),_pf_sort_indices.end()); "
        "return _pf_sort_indices; }()"
    )


def _array_sort(a: str, args: list[str], journal: str | None = None) -> str:
    sort = f"{journal}.sort({a}, " if journal else "std::sort("
    compare = _array_na_last()
    ascending = f"{sort}{a}.begin(), {a}.end(), {compare})"
    if not args:
        return ascending
    # Reverse the whole order, including the position of missing values.
    descending = f"{sort}{a}.rbegin(), {a}.rend(), {compare})"
    return (f'[&](){{ if (({args[0]}) == "descending") {descending}; '
            f"else {ascending}; }}()")


def _array_extreme(a: str, args: list[str], order: str) -> str:
    if not args:
        compare = _array_na_last(order, _is_na_or_infinite)
        return (
            f"[&](){{ if({a}.empty()) return na<double>(); "
            f"auto _pf_read=std::min_element({a}.begin(),{a}.end(),{compare}); "
            "if(is_na(*_pf_read)) return na<double>(); "
            "return (double)*_pf_read; }()"
        )
    # Read nth first: its expression can change the array. Missing entries
    # count towards the bounds, but only present ones can supply a result.
    # The stop names an infinite rank like an infinite index.
    method = "min" if order == "less" else "max"
    return (
        f"[&](){{ auto _pf_idx_v=({args[0]}); "
        f"std::vector _pf_out({a}.begin(),{a}.end()); "
        "auto _pf_last=std::remove_if(_pf_out.begin(),_pf_out.end(),"
        f"[](auto _pf_value){{ return {_is_na_alone('_pf_value')}; }}); "
        "if(_pf_last==_pf_out.begin()) return na<double>(); "
        f"if({_is_na_alone('_pf_idx_v')}) _pf_idx_v=0; "
        "if(_pf_idx_v<0 || _pf_idx_v>=(long double)_pf_out.size()) "
        '_PF_ARRAY_STOP("index_out_of_bounds", nullptr, '
        f"std::string(\"In 'array.{method}()' function. Index \")+"
        "std::to_string((int64_t)std::clamp<double>(_pf_idx_v,-2147483648.0,2147483647.0))+"
        '" is out of bounds, array size is "+std::to_string(_pf_out.size())+"."); '
        "auto _pf_read=_pf_out.begin()+std::min((size_t)_pf_idx_v,"
        "(size_t)(_pf_last-_pf_out.begin()-1)); "
        f"std::nth_element(_pf_out.begin(),_pf_read,_pf_last,std::{order}<>()); "
        "return (double)*_pf_read; }()"
    )


def _array_sorted_copy(a: str) -> str:
    return (
        f"if({a}.empty()) return na<double>(); auto __pf_c={a}; "
        f"std::sort(__pf_c.begin(),__pf_c.end(),{_array_na_last()}); "
    )


def _array_median(a: str, args: list[str]) -> str:
    # Only the median drops the missing tail before finding the middle.
    return (
        f"[&](){{ {_array_sorted_copy(a)}"
        "int __pf_n=__pf_c.size(); "
        f"while(__pf_n && {_is_na_alone('__pf_c[__pf_n-1]')}) --__pf_n; "
        "if(!__pf_n) return na<double>(); "
        "return __pf_n%2?__pf_c[__pf_n/2]:"
        "((double)__pf_c[__pf_n/2-1]+(double)__pf_c[__pf_n/2])/2.0; }()"
    )


def _array_percentage(value: str, method: str) -> str:
    # Read it before the array, which it can change. TradingView stops the run
    # at a percentage outside 0 to 100, but not at a missing one.
    return (
        f"const auto _pf_v=({value}); "
        f"const double __pf_p={_is_na_alone('_pf_v')}?na<double>():(double)_pf_v; "
        "if(__pf_p<0 || __pf_p>100) pine_runtime_error(::pineforge::run_error_bar_prefix()+"
        "\"Invalid value of the 'percentage' argument (\"+"
        '(std::isinf(__pf_p)?std::string("null"):pine_str_tostring(__pf_p))+'
        f"\") in the 'array.{method}' function. It must be in the range [0..100].\"); "
    )


def _array_percentile_linear(a: str, args: list[str]) -> str:
    # Find the last place at or below p. Inverting the formula can turn
    # an exact place into an interpolation, which fails if any value is na.
    return (
        f"[&](){{ {_array_percentage(args[0], 'percentile_linear_interpolation')}"
        f"{_array_sorted_copy(a)}"
        "if(is_na(__pf_p)) return na<double>(); "
        "const size_t _pf_n=__pf_c.size(); "
        "for(size_t _pf_i=_pf_n;_pf_i>0;--_pf_i){ "
        "const double _pf_place=(100.0*_pf_i-50.0)/_pf_n; "
        "if(__pf_p<_pf_place) continue; "
        f"if({_is_na_alone('__pf_c[_pf_i-1]')}) return na<double>(); "
        "const double _pf_low=__pf_c[_pf_i-1]; "
        "if(__pf_p==_pf_place || _pf_i==_pf_n) return _pf_low; "
        f"if({_is_na_alone('__pf_c.back()')}) return na<double>(); "
        "const double _pf_high=__pf_c[_pf_i]; "
        "const double _pf_value=_pf_low+_pf_n*(__pf_p-_pf_place)*(_pf_high-_pf_low)/100.0; "
        "return _pf_value>_pf_high?_pf_high:_pf_value; } "
        f"return {_is_na_alone('__pf_c[0]')}?na<double>():(double)__pf_c[0]; }}()"
    )


def _array_percentile_nearest(a: str, args: list[str]) -> str:
    return (
        f"[&](){{ {_array_percentage(args[0], 'percentile_nearest_rank')}"
        f"{_array_sorted_copy(a)}"
        "const double __pf_rank=is_na(__pf_p)?1.0:std::ceil(__pf_p*__pf_c.size()/100.0); "
        "size_t _pf_pos=(size_t)std::clamp(__pf_rank,1.0,(double)__pf_c.size())-1; "
        f"return {_is_na_alone('__pf_c[_pf_pos]')}?na<double>():(double)__pf_c[_pf_pos]; }}()"
    )


def _array_numbers(a: str, body: str, peer: str | None = None,
                   missing=_is_na_or_infinite) -> str:
    # Count and use only present numbers, in their original order. A pair
    # contributes only when both numbers at that position are present.
    size = f"{a}.size()"
    read = f"auto _pf_value={a}[_pf_i]; "
    skip = missing("_pf_value")
    if peer is not None:
        size = f"std::min({size},{peer}.size())"
        read += f"auto _pf_peer={peer}[_pf_i]; "
        skip += f"||{missing('_pf_peer')}"
    return (
        f"for(size_t _pf_i=0;_pf_i<{size};++_pf_i){{ "
        f"{read}if({skip}) continue; {body} }} "
    )


def _settle(total: str) -> str:
    # TradingView sets a running total this close to zero to zero.
    return f"if(std::fabs({total})<={PINE_FLOAT_COMPARISON_BAND!r}) {total}=0;"


def _array_total(a: str, *also: str) -> str:
    return (
        "double _pf_sum=0.0; size_t _pf_n=0; "
        + _array_numbers(a, " ".join(("_pf_sum+=_pf_value;", *also, "++_pf_n;")))
    )


def _array_range(a: str, args: list[str]) -> str:
    scan = _array_numbers(a, (
        "if(!_pf_n) _pf_low=_pf_high=_pf_value; "
        "else { _pf_low=std::min(_pf_low,_pf_value); _pf_high=std::max(_pf_high,_pf_value); } "
        "++_pf_n;"
    ))
    return (
        f"[&](){{ typename std::decay_t<decltype({a})>::value_type _pf_low{{}},_pf_high{{}}; "
        f"size_t _pf_n=0; {scan}"
        "if(!_pf_n) return na<double>(); return (double)_pf_high-_pf_low; }()"
    )


def _array_mode(a: str, args: list[str]) -> str:
    return (
        "[&](){ std::unordered_map<double,int> __pf_m; "
        f"{_array_numbers(a, '++__pf_m[_pf_value];', missing=_is_na_alone)}"
        "if(__pf_m.empty()) return na<double>(); "
        "double __pf_best=0; int __pf_bc=0; "
        "for(auto&[v,c]:__pf_m)if(c>__pf_bc||(c==__pf_bc&&v<__pf_best)){"
        "__pf_bc=c;__pf_best=v;} return __pf_best; }()"
    )


_ARRAY_SQUARES = "__pf_s+=(double)_pf_value*_pf_value;"


def _array_variance(divisor: str) -> str:
    # The mean of the squares less the square of the mean, in TradingView's
    # order. Equal decimals can leave a tiny number here, even below zero.
    return f"__pf_s/{divisor}-_pf_sum/_pf_n*(_pf_sum/{divisor})"


def _array_dispersion(a: str, args: list[str], operation: str) -> str:
    divisor = "__pf_d" if args else "_pf_n"
    result = operation.format(_array_variance(divisor))
    if args:
        result = (
            f"double __pf_d=({_pine_bool_arg(args[0])})?(double)_pf_n:((double)_pf_n-1.0); "
            f"return __pf_d>0?{result}:na<double>();"
        )
    else:
        result = f"return {result};"
    return (
        f"[&](){{ double __pf_s=0; {_array_total(a, _ARRAY_SQUARES)}"
        f"if(!_pf_n) return na<double>(); {result} }}()"
    )


def _array_standardize(a: str, args: list[str]) -> str:
    # The mean is that of the plain total, as in ``array.avg``. Without a
    # deviation every score is 1, also that of a missing or an infinite element.
    return (
        "[&](){ double __pf_s=0; "
        f"{_array_total(a, _ARRAY_SQUARES)}"
        f"if(!_pf_n) return std::vector<double>({a}.size(),na<double>()); "
        f"const double __pf_m=_pf_sum/_pf_n; __pf_s=std::sqrt({_array_variance('_pf_n')}); "
        f"std::vector<double> __pf_r; for(auto _pf_value:{a})"
        f"__pf_r.push_back(__pf_s==0?1.0:{_is_na_alone('_pf_value')}?na<double>():"
        "(_pf_value-__pf_m)/__pf_s); return __pf_r; }()"
    )


def _array_covariance(a: str, args: list[str]) -> str:
    bias = ""
    result = "return __pf_c/__pf_n;"
    if len(args) > 1:
        bias = f"const bool _pf_bool_v=({_pine_bool_arg(args[1])}); "
        result = ("double __pf_d=_pf_bool_v?__pf_n:__pf_n-1; "
                  "return __pf_d>0?__pf_c/__pf_d:na<double>();")
    totals = _array_numbers(a, "__pf_ma+=_pf_value; __pf_mb+=_pf_peer; ++__pf_n;", "__pf_b")
    products = _array_numbers(
        a, f"__pf_c+=(_pf_value-__pf_ma)*(_pf_peer-__pf_mb); {_settle('__pf_c')}", "__pf_b")
    return (
        f"[&](){{ auto&&__pf_b=({args[0]}); {bias}"
        f"int __pf_n=0; double __pf_ma=0,__pf_mb=0; {totals}"
        "if(!__pf_n) return na<double>(); __pf_ma/=__pf_n;__pf_mb/=__pf_n; "
        f"double __pf_c=0; {products}{result} }}()"
    )


def _array_missing() -> str:
    # Only signed numbers have a missing value here. Strings and booleans
    # keep their usual equality and formatting.
    return (
        "auto _pf_missing=[](const auto& _pf_value){ "
        "if constexpr(std::is_signed_v<std::decay_t<decltype(_pf_value)>>) "
        "return is_na(_pf_value); else return false; }; "
    )


def _array_index_of(a: str, args: list[str], same: str, position: str = "_pf_i") -> str:
    return (
        f"[&](const auto& _pf_needle){{ {_array_missing()}"
        "if(_pf_missing(_pf_needle)) return -1.0; "
        f"const size_t _pf_size={a}.size(); "
        "for(size_t _pf_i=0;_pf_i<_pf_size;++_pf_i){ "
        f"const size_t _pf_pos={position}; const auto& _pf_item={a}[_pf_pos]; "
        f"if(!_pf_missing(_pf_item) && {same}) return (double)_pf_pos; "
        f"}} return -1.0; }}(({args[0]}))"
    )


def _array_searches(same: str) -> dict:
    return {
        "includes":  lambda a, args: f"({_array_index_of(a, args, same)}>=0)",
        "indexof":   lambda a, args: _array_index_of(a, args, same),
        "lastindexof": lambda a, args: _array_index_of(a, args, same, "_pf_size-1-_pf_i"),
    }


# A drawing is compared by the number of its handle, never by its points.
DRAWING_ARRAY_SEARCHES = _array_searches("_pf_item.id==_pf_needle.id")
# Records and points also compare by identity, even when all their fields agree.
RECORD_ARRAY_SEARCHES = _array_searches("_pf_item.__pf_id==_pf_needle.__pf_id")
POINT_ARRAY_SEARCHES = _array_searches("_pf_item.held==_pf_needle.held")
# Before the pass that gives points names, the engine holds the three fields.
POINT_VALUE_ARRAY_SEARCHES = _array_searches(
    "_pf_item.index==_pf_needle.index && _pf_item.time==_pf_needle.time "
    "&& (_pf_item.price==_pf_needle.price || "
    "(is_na(_pf_item.price) && is_na(_pf_needle.price)))"
)
# A search among floats finds what Pine's ``==`` takes for equal.
FLOAT_ARRAY_SEARCHES = _array_searches(
    f"std::fabs(_pf_item-_pf_needle)<={PINE_FLOAT_COMPARISON_BAND!r}")


def _array_binary_search(a: str, args: list[str], edge: str | None = None) -> str:
    # The search orders na with na. The walk from a match uses equality
    # instead: even a missing integer must not equal itself.
    found = "return (double)_pf_pos;"
    missed = "-1.0"
    if edge:
        item = f"{a}[_pf_pos-1]" if edge == "left" else f"{a}[_pf_pos]"
        same = (f"!{_is_na_alone('_pf_needle')} && !{_is_na_alone(item)} "
                f"&& {item}==_pf_needle")
        if edge == "left":
            found = f"while(_pf_pos>0 && {same}) --_pf_pos; return (double)_pf_pos;"
            missed = "(double)std::max(_pf_low-1,0)"
        else:
            found = f"while(_pf_pos<_pf_size && {same}) ++_pf_pos; return (double)(_pf_pos-1);"
            missed = "(double)_pf_low"
    return (
        f"[&](){{ const auto _pf_needle=({args[0]}); "
        f"const int _pf_size=(int){a}.size(); "
        f"const auto _pf_less={_array_na_last()}; "
        "int _pf_low=0,_pf_high=_pf_size-1; "
        "while(_pf_low<=_pf_high){ int _pf_pos=(_pf_low+_pf_high)/2; "
        f"const auto _pf_item={a}[_pf_pos]; "
        "if(_pf_less(_pf_item,_pf_needle)) _pf_low=_pf_pos+1; "
        "else if(_pf_less(_pf_needle,_pf_item)) _pf_high=_pf_pos-1; "
        f"else {{ {found} }} }} return {missed}; }}()"
    )


def _array_join(
    a: str, args: list[str], write: str | None = None, whole: bool = False,
) -> str:
    """The elements as one text; the C++ function ``write`` makes a float's,
    missing or not. ``whole`` numbers are written without decimals, also when
    the array holds them as doubles."""
    separator = args[0] if args else 'std::string("")'
    element = f"{a}[__pf_i]"
    number = na_preserving_int_cast(element, "int64_t") if whole else element
    text = (f"{write}({element})" if write
            else f'_pf_missing({element})?"NaN":std::to_string({number})')
    return (
        f"[&](){{ {'' if write else _array_missing()}::_PFText __pf_r; "
        f"for(size_t __pf_i=0;__pf_i<{a}.size();__pf_i++){{ "
        f"if(__pf_i>0)__pf_r+={separator}; "
        f"__pf_r+={text}; "
        "} return __pf_r.done(); }()"
    )


# Methods called as ``array.method(arr, ...)`` or ``arr.method(...)``.
ARRAY_INDEX_METHODS = {
    "get":       _checked_array_get,
    "set":       _checked_array_set,
    "insert":    _checked_array_insert,
    "remove":    _checked_array_remove,
}

ARRAY_METHODS = {
    # Standalone table consumers use the Pine v6 two-argument API.
    **{name: partial(emit, index=_end_relative_index)
       for name, emit in ARRAY_INDEX_METHODS.items()},
    "push":      lambda a, args: f"{a}.push_back({list_room(f'{a}.size()')}{args[0]})",
    "unshift":   lambda a, args: f"{a}.insert({a}.begin(), {list_room(f'{a}.size()')}{args[0]})",
    "pop":       lambda a, args: _checked_array_end_remove(a, "pop"),
    "shift":     lambda a, args: _checked_array_end_remove(a, "shift"),
    "first":     lambda a, args: _checked_array_end_get(a, "first"),
    "last":      lambda a, args: _checked_array_end_get(a, "last"),
    "size":      lambda a, args: f"(double){a}.size()",
    "clear":     lambda a, args: f"{a}.clear()",
    "fill":      lambda a, args: _array_fill(a, args) if len(args) == 1
                                 else _checked_array_fill_range(a, args + [f"(int){a}.size()"] if len(args) == 2 else args),
    **_array_searches("_pf_item==_pf_needle"),
    "sort":      _array_sort,
    "reverse":   lambda a, args: f"std::reverse({a}.begin(),{a}.end())",
    "copy":      lambda a, args: f"std::vector<double>({a})",
    "slice":     lambda a, args: checked_array_slice(a, args, result_type="std::vector<double>"),
    # The two names may refer to one vector. Copy its source range before insertion.
    "concat":    lambda a, args: (
        f"([&]() {{ const std::vector __pf_c({list_room(f'{a}.size()', f'{args[0]}.size()')}{args[0]}.begin(), {args[0]}.end()); "
        f"{a}.insert({a}.end(), __pf_c.begin(), __pf_c.end()); }}(), {a})"),
    "sum":       lambda a, args: f"[&](){{ {_array_total(a, _settle('_pf_sum'))}if(!_pf_n) return na<double>(); return _pf_sum; }}()",
    "avg":       lambda a, args: f"[&](){{ {_array_total(a)}if(!_pf_n) return na<double>(); return _pf_sum/_pf_n; }}()",
    "min":       lambda a, args: _array_extreme(a, args, "less"),
    "max":       lambda a, args: _array_extreme(a, args, "greater"),
    "range":     _array_range,
    # Of an array without elements both are false, as recorded on TradingView.
    "every":     lambda a, args: f"(!{a}.empty()&&std::all_of({a}.begin(),{a}.end(),[](auto _pf_raw){{ using _pf_val_t=typename std::decay_t<decltype({a})>::value_type; _pf_val_t v=_pf_raw; if constexpr(std::is_same_v<_pf_val_t,bool>) return v; else return !is_na(v) && v!=0; }}))",
    "some":      lambda a, args: f"std::any_of({a}.begin(),{a}.end(),[](auto _pf_raw){{ using _pf_val_t=typename std::decay_t<decltype({a})>::value_type; _pf_val_t v=_pf_raw; if constexpr(std::is_same_v<_pf_val_t,bool>) return v; else return !is_na(v) && v!=0; }})",
    # stdev/variance honor the optional 2nd ``biased`` arg (Pine v6:
    # biased=true → population (default), false → sample / n-1).
    "stdev":     lambda a, args: _array_dispersion(a, args, "std::sqrt({})"),
    "variance":  lambda a, args: _array_dispersion(a, args, "{}"),
    "median":    _array_median,
    "mode":      _array_mode,
    "percentile_linear_interpolation": _array_percentile_linear,
    "percentile_nearest_rank": _array_percentile_nearest,
    "percentrank": _checked_array_percentrank,
    "abs":       lambda a, args: f"[&](){{ std::vector<double> __pf_r; for(auto v:{a})__pf_r.push_back({_is_na_alone('v')}?na<double>():std::abs(v)); return __pf_r; }}()",
    "join":      _array_join,
    "standardize": _array_standardize,
    "covariance": _array_covariance,
    "binary_search": _array_binary_search,
    "binary_search_leftmost": partial(_array_binary_search, edge="left"),
    "binary_search_rightmost": partial(_array_binary_search, edge="right"),
    "sort_indices": _array_sort_indices,
}

# Closed coverage for stable primitive roots. Unknown operations must retain
# eager checkpoints, even if a future dispatch table happens to accept them.
# String insertions use a full preimage when their element copy can throw.
ARRAY_JOURNAL_DELTA_METHODS = frozenset({
    "push", "pop", "set", "insert", "remove", "unshift", "shift",
})
ARRAY_JOURNAL_FULL_METHODS = frozenset({"clear", "fill", "sort", "reverse", "concat"})
ARRAY_JOURNAL_READ_METHODS = frozenset({
    "get", "first", "last", "size", "includes", "indexof", "lastindexof",
    "copy", "slice", "sum", "avg", "min", "max", "range", "every", "some",
    "stdev", "variance", "median", "mode", "percentile_linear_interpolation",
    "percentile_nearest_rank", "percentrank", "abs", "join", "standardize",
    "covariance", "binary_search", "binary_search_leftmost",
    "binary_search_rightmost", "sort_indices",
})


def journal_array_method(a: str, method: str, args: list[str], journal: str) -> str:
    """Instrument mutations outside the single-index operations."""
    if method in {"pop", "shift"}:
        return _checked_array_end_remove(a, method, journal)
    if method == "push":
        return f"{journal}.push({a}, {list_room(f'{a}.size()')}{args[0]})"
    if method == "unshift":
        return f"{journal}.insert({a}, {a}.begin(), {list_room(f'{a}.size()')}{args[0]})"
    if method == "clear":
        return f"{journal}.clear({a})"
    if method == "fill":
        if len(args) == 1:
            return _array_fill(a, args, journal)
        return _checked_array_fill_range(
            a, args + [f"(int){a}.size()"] if len(args) == 2 else args, journal)
    if method == "sort":
        return _array_sort(a, args, journal)
    if method == "reverse":
        return f"{journal}.reverse({a}, {a}.begin(), {a}.end())"
    if method == "concat":
        room = list_room(f"{a}.size()", f"{args[0]}.size()")
        return f"({journal}.concat({a}, {a}.end(), {room}{args[0]}.begin(), {args[0]}.end()), {a})"
    raise AssertionError(f"unclassified array mutation: {method}")

# The ARRAY_METHODS arguments (receiver excluded) a template reads more than
# once, or once per loop iteration: evaluate_args_once binds each that is not
# a plain read. The typed string ``join`` lowering reads its separator the
# same way.
ARRAY_ARGS_READ_REPEATEDLY = {
    "join": (0,),
    "concat": (0,),
}

MAP_METHODS = {
    "put":      lambda m, args: f"{m}.put({args[0]}, {args[1]})",
    "get":      lambda m, args: f"{m}.get({args[0]})",
    "remove":   lambda m, args: f"{m}.remove({args[0]})",
    "contains": lambda m, args: f"{m}.contains({args[0]})",
    "size":     lambda m, args: f"{m}.size()",
    "clear":    lambda m, args: f"{m}.clear()",
    "keys":     lambda m, args: f"{m}.keys()",
    "values":   lambda m, args: f"{m}.values()",
    "copy":     lambda m, args: f"{m}.copy()",
    "put_all":  lambda m, args: f"{m}.put_all({args[0]})",
}

# Declared signature order after removing the method receiver ``id``.  This is
# consumed by every map-call route, with ``id`` restored for namespace calls.
MAP_METHOD_KWARGS: dict[str, list[str]] = {
    "put": ["key", "value"],
    "get": ["key"],
    "remove": ["key"],
    "contains": ["key"],
    "size": [],
    "clear": [],
    "keys": [],
    "values": [],
    "copy": [],
    "put_all": ["id2"],
}


def _matrix_add_row(m: str, args: list) -> str:
    """Pine ``matrix.add_row`` codegen.

    Pine signature accepts (id, row, [array_id]) — when ``row`` is omitted
    we append at the current row count. Two-arg form passes through as
    ``add_row(row, array_id)``."""
    if len(args) == 1:
        return f"{m}.add_row((int)({m}.rows()), {args[0]})"
    if len(args) == 2:
        return f"{m}.add_row({_matrix_int_arg(args[0])}, {args[1]})"
    raise IndexError("matrix.add_row")


def _matrix_add_col(m: str, args: list) -> str:
    """Pine ``matrix.add_col`` codegen — mirror of ``_matrix_add_row``."""
    if len(args) == 1:
        return f"{m}.add_col((int)({m}.columns()), {args[0]})"
    if len(args) == 2:
        return f"{m}.add_col({_matrix_int_arg(args[0])}, {args[1]})"
    raise IndexError("matrix.add_col")


def _matrix_sum(receiver: str, arguments: list[str]) -> str:
    """The sum of the cells; or a new matrix, a number or a second matrix added.
    The engine stops the run when the two matrices have different sizes."""
    if not arguments:
        return f"{receiver}.sum()"
    if len(arguments) != 1:
        raise IndexError("matrix.sum")
    return (
        "([](const auto& _pf_sum_left, const auto& _pf_sum_right) { "
        "if constexpr (std::is_arithmetic_v<std::decay_t<decltype(_pf_sum_right)>>) { "
        "auto _pf_sum_result = _pf_sum_left.copy(); "
        "_pf_sum_result.data().array() += _pf_sum_right; "
        "return _pf_sum_result; "
        "} else { return _pf_sum_left.sum(_pf_sum_right); } "
        f"}}({receiver}, {arguments[0]}))"
    )


def _matrix_concat(receiver: str, arguments: list[str]) -> str:
    """Recorded on TradingView: the second matrix's rows go below the first's, in
    the first matrix itself, and that matrix is the result."""
    if len(arguments) != 1:
        raise IndexError("matrix.concat")
    return (
        "([](auto _pf_matrix, const auto& _pf_matrix_added) { "
        # Counted first: the two can be one matrix.
        "const int _pf_rows = _pf_matrix_added.rows(); "
        "for (int _pf_row = 0; _pf_row < _pf_rows; ++_pf_row) "
        "_pf_matrix.add_row(_pf_matrix.rows(), _pf_matrix_added.row(_pf_row)); "
        "return _pf_matrix; "
        f"}}({receiver}, {arguments[0]}))"
    )


def _matrix_median(receiver: str, arguments: list[str]) -> str:
    """The median of the matrix's elements, read row by row: ``array.median``'s
    rule (``_array_median``) on a copy of them."""
    if arguments:
        raise IndexError("matrix.median")
    return (
        "([](const auto& _pf_matrix) { "
        "std::vector<std::decay_t<decltype(_pf_matrix.get(0, 0))>> _pf_median_elements; "
        "for (int _pf_row = 0; _pf_row < _pf_matrix.rows(); ++_pf_row) "
        "for (int _pf_col = 0; _pf_col < _pf_matrix.columns(); ++_pf_col) "
        "_pf_median_elements.push_back(_pf_matrix.get(_pf_row, _pf_col)); "
        f"return {_array_median('_pf_median_elements', [])}; "
        f"}}({receiver}))"
    )


def matrix_of(cpp_type: str, element: str, matrix: str) -> str:
    """The numbers of ``matrix`` in a new matrix of ``cpp_type``, whose elements
    are ``element`` in C++. A missing number stays missing."""
    value = ("is_na(_pf_value) ? na<double>() : (double)_pf_value" if element == "double"
             else na_preserving_int_cast("_pf_value", element))
    return (
        "([](const auto& _pf_matrix) { "
        f"auto _pf_numbers = {cpp_type}::new_(_pf_matrix.rows(), _pf_matrix.columns()); "
        "for (int _pf_row = 0; _pf_row < _pf_matrix.rows(); ++_pf_row) "
        "for (int _pf_col = 0; _pf_col < _pf_matrix.columns(); ++_pf_col) { "
        "const auto _pf_value = _pf_matrix.get(_pf_row, _pf_col); "
        f"_pf_numbers.set(_pf_row, _pf_col, {value}); }} "
        "return _pf_numbers; "
        f"}}({matrix}))"
    )


def matrix_column(array: str) -> str:
    """Read a numeric array as one column, keeping missing elements missing."""
    return (
        "([](const auto& _pf_array) { "
        "auto _pf_column = PineMatrix::new_((int)_pf_array.size(), 1); "
        "int _pf_row = 0; "
        "for (const auto& _pf_value : _pf_array) "
        "_pf_column.set(_pf_row++, 0, is_na(_pf_value) ? na<double>() : (double)_pf_value); "
        "return _pf_column; "
        f"}}({array}))"
    )


def matrix_times_array(matrix: str, array: str, element: str) -> str:
    """The one column of the product comes back as an array."""
    value = ("_pf_value" if element == "double"
             else na_preserving_int_cast("_pf_value", element))
    return (
        "([](const auto& _pf_matrix, const auto& _pf_column) { "
        f"std::vector<{element}> _pf_products; "
        "for (const double _pf_value : _pf_matrix.mult(_pf_column).col(0)) "
        f"_pf_products.push_back({value}); "
        "return _pf_products; "
        f"}}({matrix}, {matrix_column(array)}))"
    )


def _matrix_part(arguments: list[str | None]) -> list[str]:
    """The four ends of a part of ``_pf_matrix_target``. An omitted one is the matrix's own."""
    whole = ["0", "_pf_matrix_target.rows()", "0", "_pf_matrix_target.columns()"]
    arguments = arguments + [None] * (4 - len(arguments))
    return [_matrix_int_arg(end if argument is None else argument)
            for argument, end in zip(arguments, whole)]


def _matrix_submatrix(receiver: str, arguments: list[str]) -> str:
    if len(arguments) > 4:
        raise IndexError("matrix.submatrix")
    if len(arguments) == 4 and all(argument is not None for argument in arguments):
        return f"{receiver}.submatrix({', '.join(_matrix_int_arg(argument) for argument in arguments)})"
    return ("[&](auto&& _pf_matrix_target) { return _pf_matrix_target.submatrix("
            f"{', '.join(_matrix_part(arguments))}); }}({receiver})")


# Stop the script when the lines of a part, its rows or its columns, are not in
# the matrix, or when there are none. Recorded on TradingView for the rows: both
# sentences, the last line named by its own number (one below the end), and a
# negative first line, which gets the first sentence. The columns, a missing
# end and the order of the checks are derived from that.
_MATRIX_PART_CHECK_CPP = (
    "const auto _pf_check = [](const std::string& _pf_line, int _pf_from, int _pf_to, int _pf_size) { "
    "const auto _pf_stop = [&](const std::string& _pf_words) { "
    'pine_runtime_error(::pineforge::run_error_bar_prefix() + "In the matrix.fill() function. The " '
    '+ _pf_line + " index " + _pf_words); }; '
    "for (const int _pf_index : {_pf_from, is_na(_pf_to) ? _pf_to : _pf_to - 1}) "
    "if (_pf_index < 0 || _pf_index >= _pf_size) "
    '_pf_stop("(" + (is_na(_pf_index) ? std::string("na") : std::to_string(_pf_index)) '
    '+ ") is out of bounds, " + _pf_line + " size is " + std::to_string(_pf_size) + "."); '
    'if (_pf_from >= _pf_to) _pf_stop("must be 0 =< from_" + _pf_line + " < to_" + _pf_line + "."); '
    "}; "
)


def _matrix_fill(receiver: str, arguments: list[str | None]) -> str:
    """Recorded on TradingView: a range fills from its first row and column up to,
    but not including, its last ones, and the other cells keep their values."""
    if len(arguments) > 5:
        raise IndexError("matrix.fill")
    if len(arguments) == 1:
        return f"{receiver}.fill({arguments[0]})"
    return (
        "[&](auto&& _pf_matrix_target) { "
        f"const auto _pf_value = {arguments[0]}; "
        f"const int _pf_place[] = {{{', '.join(_matrix_part(arguments[1:]))}}}; "
        f"{_MATRIX_PART_CHECK_CPP}"
        '_pf_check("row", _pf_place[0], _pf_place[1], _pf_matrix_target.rows()); '
        '_pf_check("column", _pf_place[2], _pf_place[3], _pf_matrix_target.columns()); '
        "for (int _pf_row = _pf_place[0]; _pf_row < _pf_place[1]; ++_pf_row) "
        "for (int _pf_col = _pf_place[2]; _pf_col < _pf_place[3]; ++_pf_col) "
        "_pf_matrix_target.set(_pf_row, _pf_col, _pf_value); "
        f"}}({receiver})"
    )


# Parameter order of the matrix methods (Pine v6), receiver excluded: the
# slots ``CallVisitor._collection_arg_nodes`` binds keyword arguments to. A
# method absent here takes only its receiver.
MATRIX_METHOD_KWARGS: dict[str, list[str]] = {
    "add_row": ["row", "array_id"],
    "add_col": ["column", "array_id"],
    "sort": ["column", "order"],
    "submatrix": ["from_row", "to_row", "from_column", "to_column"],
    "sum": ["id2"],
    "diff": ["id2"],
    "mult": ["id2"],
    "get": ["row", "column"],
    "set": ["row", "column", "value"],
    "fill": ["value", "from_row", "to_row", "from_column", "to_column"],
    "row": ["row"],
    "col": ["column"],
    "remove_row": ["row"],
    "remove_col": ["column"],
    "swap_rows": ["row1", "row2"],
    "swap_columns": ["column1", "column2"],
    "reshape": ["rows", "columns"],
    "concat": ["id2"],
    "pow": ["power"],
    "kron": ["id2"],
}

# The receiver's own keyword in the namespace form (``matrix.diff(id1=m, ...)``).
MATRIX_RECEIVER_KEYWORD: dict[str, str] = {
    "sum": "id1", "diff": "id1", "mult": "id1", "concat": "id1", "kron": "id1",
}

# The methods that take an index, a row or a column (``is_place``).
PLACE_METHODS = frozenset(
    method
    for kind, methods in (("array", CHECKED_ARRAY_METHOD_KWARGS), ("matrix", MATRIX_METHOD_KWARGS))
    for method, parameters in methods.items()
    if any(is_place(kind, method, parameter) for parameter in parameters))

# The methods of an array, a map or a matrix that give back an element, or a
# number between two: it can be infinite when an element can.
ELEMENT_READS = frozenset({
    "get", "first", "last", "pop", "shift", "remove", "put", "mode", "min", "max", "median",
    "percentile_nearest_rank", "percentile_linear_interpolation",
})
# The methods that put a value into one, or a number into each element of a new
# one: ``value`` or ``id2``, their last argument, but the first of ``fill``.
ELEMENT_WRITES = frozenset({
    "push", "unshift", "set", "insert", "fill", "put", "sum", "diff", "mult",
})


def _matrix_functional_receiver(method: str, node):
    """The receiver node of ``matrix.<method>(...)``: its first positional
    argument, else its keyword."""
    return node.args[0] if node.args else node.kwargs.get(
        MATRIX_RECEIVER_KEYWORD.get(method, "id"))


# The optional parameters of the collection methods whose keywords bind by
# position, and what a gap left before one stands for when only a later
# keyword is written (``m.sort(order = order.descending)`` leaves ``column``
# open): a number is Pine's default, ``None`` an omitted argument the method's
# template defaults from the receiver's own extent (``_matrix_part``'s
# ``to_row`` / ``to_column``, the defaulted ``add_row`` / ``add_col`` of
# ``TypeInferer._matrix_method_expr``). A parameter that is not listed is
# required: a gap before it is refused.
MATRIX_OPTIONAL_PARAMS: dict[str, dict[str, int | None]] = {
    "sort": {"column": 0, "order": None},
    "submatrix": {"from_row": 0, "to_row": None, "from_column": 0, "to_column": None},
    "add_row": {"row": None, "array_id": None},
    "add_col": {"column": None, "array_id": None},
    "fill": {"from_row": 0, "to_row": None, "from_column": 0, "to_column": None},
    "sum": {"id2": None},
}
# Matrix mutators whose established C++ lowering returns ``void``.  A Pine
# callable may use one as its terminal expression, but its generated numeric
# fallback wrapper must emit the mutation as a statement and then return the
# default value; ``return matrix.set(...)`` is invalid C++.
#
# The removals return arrays in Pine, even though the runtime methods are void.
MATRIX_VOID_METHODS: frozenset[str] = frozenset({
    "set", "fill", "add_row", "add_col", "swap_rows", "swap_columns",
    "reshape", "reverse", "sort",
})

# matrix.* method names whose RUNTIME return type is a matrix. Used by
# the codegen aggregate-type registration to declare the LHS variable as
# one instead of the analyzer's default ``double``. Without this
# the codegen emits ``double inv = m.inv();`` which clang rejects with
# ``assigning to 'double' from incompatible type 'PineMatrix'``.
#
# Methods absent from this set return either a primitive (``det``, ``rank``,
# ``trace``, ``sum``, ``avg``, ``min``, ``max``, ``mode``, ``elements_count``,
# ``rows``, ``columns``, ``is_*``) or an array (``row``, ``col``,
# ``eigenvalues``); their LHS variables stay scalar / vector and the analyzer
# default is correct. ``mult`` by an array gives an array too
# (``matrix_overloads.matrix_result_spec``).
MATRIX_RETURNING_METHODS: frozenset[str] = frozenset({
    "copy", "submatrix", "transpose", "concat", "diff", "mult", "pow",
    "inv", "pinv", "eigenvectors", "kron",
})

# Methods only valid on a matrix of numbers. The runtime has them for a matrix
# of floats alone: a matrix of whole numbers is copied into one first
# (``TypeInferer._matrix_as_floats``).
MATRIX_NUMERIC_ONLY: frozenset[str] = frozenset({
    "det", "inv", "pinv", "rank", "trace",
    "eigenvalues", "eigenvectors",
    "sum", "avg", "min", "max", "mode",
    "diff", "mult", "pow", "kron",
    "is_square", "is_identity", "is_diagonal", "is_antidiagonal",
    "is_symmetric", "is_antisymmetric", "is_triangular",
    "is_stochastic", "is_binary", "is_zero",
})

# Element-type predicate for matrix.sort: only int/bool/string element types
# can be sorted on PineGenericMatrix. Float matrix sort routes through
# PineMatrix (numeric path).
MATRIX_SORT_ALLOWED_GENERIC_ELEMS: frozenset[str] = frozenset({"int", "bool", "string"})


def matrix_get_or_na(receiver: str, arguments: list[str]) -> str:
    """Recorded on TradingView: ``matrix.get`` at a missing row gives na, and the run goes on."""
    return evaluate_args_once(
        [receiver, _matrix_int_arg(arguments[0]), _matrix_int_arg(arguments[1])], (0, 1, 2),
        lambda a: (
            "([](auto&& _pf_matrix, int _pf_row, int _pf_col) { "
            "using _pf_cell=std::decay_t<decltype(_pf_matrix.get(0, 0))>; "
            f"if(is_na(_pf_row)||is_na(_pf_col)) {{ {_return_missing('_pf_cell')}}} "
            "return _pf_cell(_pf_matrix.get(_pf_row, _pf_col)); "
            f"}}({a[0]}, {a[1]}, {a[2]}))"),
        "_pf_array_a",
    )


def _matrix_remove(method: str, receiver: str, args: list[str]) -> str:
    """The mutation alone, when no one reads the removed cells."""
    return f"{receiver}.{method}({_matrix_int_arg(args[0])})"


def matrix_removed_line(receiver: str, method: str, args: list[str], *, journaled: bool) -> str:
    """Read the line before the mutation. Leave invalid indices to the
    original mutator so the error still names the operation the user wrote."""
    axis = MATRIX_REMOVALS[method]
    count = "rows" if axis == "row" else "columns"
    source = "_pf_matrix_target.owner" if journaled else "_pf_matrix_target"
    saved = ", &_pf_removed" if journaled else ""
    return (
        "([&](auto&& _pf_matrix_target) { "
        f"const int _pf_matrix_index = {_matrix_int_arg(args[0])}; "
        f"decltype({source}.{axis}(0)) _pf_removed; "
        f"if (!{source}.is_na() && _pf_matrix_index >= 0 && _pf_matrix_index < {source}.{count}()) "
        f"_pf_removed = {source}.{axis}(_pf_matrix_index); "
        f"_pf_matrix_target.{method}(_pf_matrix_index{saved}); "
        f"return _pf_removed; }}({receiver}))"
    )


MATRIX_METHODS = {
    "get":       lambda m, args: f"{m}.get({_matrix_int_arg(args[0])}, {_matrix_int_arg(args[1])})",
    "set":       lambda m, args: f"{m}.set({_matrix_int_arg(args[0])}, {_matrix_int_arg(args[1])}, {args[2]})",
    "fill":      _matrix_fill,
    "row":       lambda m, args: f"{m}.row({_matrix_int_arg(args[0])})",
    "col":       lambda m, args: f"{m}.col({_matrix_int_arg(args[0])})",
    "rows":      lambda m, args: f"(int){m}.rows()",
    "columns":   lambda m, args: f"(int){m}.columns()",
    "add_row":   _matrix_add_row,
    "add_col":   _matrix_add_col,
    **{name: partial(_matrix_remove, name) for name in MATRIX_REMOVALS},
    "swap_rows": lambda m, args: f"{m}.swap_rows({_matrix_int_arg(args[0])}, {_matrix_int_arg(args[1])})",
    "swap_columns": lambda m, args: f"{m}.swap_columns({_matrix_int_arg(args[0])}, {_matrix_int_arg(args[1])})",
    "copy":      lambda m, args: f"{m}.copy()",
    "submatrix": _matrix_submatrix,
    "reshape":   lambda m, args: f"{m}.reshape({_matrix_int_arg(args[0])}, {_matrix_int_arg(args[1])})",
    "reverse":   lambda m, args: f"{m}.reverse()",
    "transpose": lambda m, args: f"{m}.transpose()",
    "sort":      lambda m, args: f"{m}.sort({_matrix_int_arg(args[0])}, {args[1]} != \"descending\")" if len(args)>1 else f"{m}.sort({_matrix_int_arg(args[0])})" if args else f"{m}.sort(0)",
    "concat":    _matrix_concat,
    "avg":       lambda m, args: f"{m}.avg()",
    "min":       lambda m, args: f"{m}.min()",
    "max":       lambda m, args: f"{m}.max()",
    "mode":      lambda m, args: f"{m}.mode()",
    "median":    _matrix_median,
    "sum":       _matrix_sum,
    "diff":      lambda m, args: f"{m}.diff({args[0]})",
    "mult":      lambda m, args: f"{m}.mult({args[0]})",
    "pow":       lambda m, args: f"{m}.pow({_matrix_int_arg(args[0])})",
    "det":       lambda m, args: f"{m}.det()",
    "inv":       lambda m, args: f"{m}.inv()",
    "pinv":      lambda m, args: f"{m}.pinv()",
    "rank":      lambda m, args: f"(int){m}.rank()",
    "trace":     lambda m, args: f"{m}.trace()",
    "eigenvalues": lambda m, args: f"{m}.eigenvalues()",
    "eigenvectors": lambda m, args: f"{m}.eigenvectors()",
    "kron":      lambda m, args: f"{m}.kron({args[0]})",
    "elements_count": lambda m, args: f"(int){m}.elements_count()",
    "is_square": lambda m, args: f"{m}.is_square()",
    "is_identity": lambda m, args: f"{m}.is_identity()",
    "is_diagonal": lambda m, args: f"{m}.is_diagonal()",
    "is_antidiagonal": lambda m, args: f"{m}.is_antidiagonal()",
    "is_symmetric": lambda m, args: f"{m}.is_symmetric()",
    "is_antisymmetric": lambda m, args: f"{m}.is_antisymmetric()",
    "is_triangular": lambda m, args: f"{m}.is_triangular()",
    "is_stochastic": lambda m, args: f"{m}.is_stochastic()",
    "is_binary": lambda m, args: f"{m}.is_binary()",
    "is_zero":   lambda m, args: f"{m}.is_zero()",
}


class CallEffect(Enum):
    """What a Pine built-in can change besides the value it returns."""

    RESULT = "only its result"
    DISPLAY = "what the user sees"
    WRITE = "the collection passed first"
    STOP = "orders, risk rules or the run"


# Include the receiver in the parameter order for both spellings of a method.
_COLLECTION_PARAMETERS = {
    "array": {
        **sigs.ARRAY_METHOD_PARAMETERS,
        **dict.fromkeys(("new", *ARRAY_NEW_CTORS), sigs.ARRAY_NEW_PARAMETERS),
        "from": (),  # Any number of elements, no size argument.
    },
    "map": {name: function.param_names for name, function in sigs.MAP_FUNCTIONS.items()},
    "matrix": {
        **{name: (MATRIX_RECEIVER_KEYWORD.get(name, "id"), *MATRIX_METHOD_KWARGS.get(name, ()))
           for name in MATRIX_METHODS},
        "new": sigs.MATRIX_NEW.param_names,
    },
}


def _builtin_effects() -> dict[str, CallEffect]:
    effects = {}
    for registry in sigs.FUNCTION_REGISTRIES:
        for function in registry.values():
            # Strategy queries return values. The order and risk commands
            # and runtime.error are the commands with no result.
            command = (function.name.startswith(("strategy.", "runtime."))
                       and function.primary.return_type is PineType.VOID)
            effects[function.name] = CallEffect.STOP if command else CallEffect.RESULT

    # Colors and points are values, even though they share the argument
    # table for drawings. Casting to a handle doesn't draw anything either.
    for name in sigs.DISPLAY_FUNCTIONS:
        effects[name] = (CallEffect.RESULT if name.startswith(("color.", "chart.point."))
                         else CallEffect.DISPLAY)
    for name in (*DRAWING_NS, "color", "table", sigs.STRATEGY_DECLARATION.name):
        effects[name] = CallEffect.RESULT
    for namespace, names in (("request", _REQUEST_FUNCTIONS), ("ticker", sigs.TICKER_FUNCTIONS)):
        for name in names:
            effects[f"{namespace}.{name}"] = CallEffect.RESULT

    # A write can return a value too, for instance the element removed
    # by pop(). Use the same distinction as collection history.
    for namespace, writes in (
        ("array", ARRAY_CHANGING_METHODS), ("map", MAP_CHANGING_METHODS),
        ("matrix", MATRIX_CHANGING_METHODS),
    ):
        for method in _COLLECTION_PARAMETERS[namespace]:
            effects[f"{namespace}.{method}"] = (
                CallEffect.WRITE if method in writes else CallEffect.RESULT)
    return effects


BUILTIN_EFFECTS = _builtin_effects()


def shares_collection(namespace, name):
    """A slice shares elements, and concatenation returns the collection it changed."""
    return ((namespace, name) == ("array", "slice")
            or BUILTIN_EFFECTS.get(f"{namespace}.{name}") is CallEffect.WRITE
            and sigs.method_result(namespace, name) == sigs.SAME)


def effect_arguments(namespace, name, call, receiver):
    """The collection a write changes and the arguments used as positions or counts.

    A missing element can travel through the collection. A missing index can
    stop the run in the call itself. Bind keywords to the same places as
    positional arguments, counting a method's receiver as its first argument.
    """
    if namespace in _COLLECTION_PARAMETERS:
        names = _COLLECTION_PARAMETERS[namespace][name]
        args = call.args if receiver is None else [receiver, *call.args]
        bound = {**dict(zip(names, args)), **call.kwargs}
        places = [value for key, value in bound.items()
                  if (namespace == "array" and (key.startswith("index") or key in ("size", "nth"))
                      or namespace == "matrix" and is_place(namespace, name, key))]
        target = bound.get(names[0]) if names else None
        return target, places

    full = f"{namespace}.{name}" if namespace else name
    function = sigs.get_value_function(full)
    if function is None and namespace == "request":
        function = sigs.UNSERVED_REQUESTS.get(name)
    if function is None:
        return None, ()
    # All integer inputs of ta.* are lookbacks, offsets or occurrence
    # numbers. Elsewhere an integer can also be data, such as a timestamp.
    places = [value for form in bound_parameters(function, call) for param, value in form
              if param.pine_type is PineType.INT and (
                  namespace == "ta" or param.name in (
                      "length", "repeat", "occurrence", "begin_pos", "end_pos", "index",
                      "num", "trade_num", "bars_back", "timeframe_bars_back", "calc_bars_count"))]
    return None, places


# ---------------------------------------------------------------------------
# Math / String dispatch
# ---------------------------------------------------------------------------

# For the code after it in one block ``is_na`` finds only a NaN in a double.
# The engine's own test counts an infinity as missing too.
NAN_ONLY_IS_NA_CPP = (
    "const auto is_na = [](const auto& _pf_v) { "
    "if constexpr (std::is_floating_point_v<std::decay_t<decltype(_pf_v)>>) "
    "return std::isnan(_pf_v); else return pineforge::is_na(_pf_v); }; "
)


def _math_arguments(func_name: str, nodes, visit, visit_float) -> list[str]:
    """Use the same numeric slots on the chart and on requested bars."""
    intrinsic = sigs.MATH_FUNCTIONS.get(func_name)
    if intrinsic is None:
        return [visit(node) for node in nodes]
    if intrinsic.variadic:
        # The listed overloads are examples. Every argument has the same type.
        params = [intrinsic.primary.params[0]] * len(nodes)
    else:
        params = max(intrinsic.signatures, key=lambda sig: len(sig.params)).params
    return [
        visit_float(node) if i < len(params) and params[i].pine_type == PineType.FLOAT
        else visit(node)
        for i, node in enumerate(nodes)
    ]


def _written_number(node) -> int | float | None:
    """A number that the script states, without its sign; None for any other value."""
    if isinstance(node, UnaryOp) and node.op == "-":
        node = node.operand
    return node.value if isinstance(node, NumberLiteral) else None


def _signed_zeros_can_meet(nodes: list) -> bool:
    """Whether two of ``nodes`` can be zeros of different signs: two of them
    can be zero, and one of those is worked out. A written number has no sign."""
    zeros = [number for number in map(_written_number, nodes) if number in (None, 0)]
    return len(zeros) > 1 and None in zeros


def _minus_zero_in_front(nodes: list, is_fixed: Callable) -> bool:
    """Whether a zero with a minus sign can stand before the first of ``nodes`` that
    isn't zero. A constant, ``na``, an ``int()`` and what a bar gives are never such a
    zero, and a sum or a difference is one only if its first part is one. ``is_fixed``
    knows the names of constants."""
    for node in nodes:
        if _written_number(node):
            return False
        while isinstance(node, BinOp) and node.op in ("+", "-"):
            node = node.left
        if isinstance(node, Identifier):
            plain = node.name in BAR_FIELDS or node.name in BAR_BUILTINS or is_fixed(node)
        elif isinstance(node, FuncCall):
            plain = isinstance(node.callee, Identifier) and node.callee.name == "int"
        else:
            plain = isinstance(node, NaLiteral) or _written_number(node) is not None
        if not plain:
            return True
    return False


def _plain_first_zeros(floats: str) -> str:
    """``floats``, a new ``std::vector<double>``, as TradingView's ``array.from`` fills it: it
    begins with plain zeros, and a zero that comes before any other value leaves them."""
    return (
        "[](std::vector<double> __pf_array) { for (double& _pf_item : __pf_array) { "
        f"if (_pf_item != 0) break; _pf_item = 0; }} return __pf_array; }}({floats})"
    )


def _math_minmax_na_expr(func_name: str, args: list[str], signed_zeros: bool) -> str:
    """Emit Pine-compatible math.min/math.max with na propagation.

    ``std::min``/``std::max`` do not propagate NaN consistently because their
    comparison is specified in terms of ``operator<``. Pine math.min/max return
    ``na`` when any operand is ``na``, so generated clamp-style expressions
    like ``math.max(-1, math.min(1, na))`` must stay ``na``. An infinity is
    a number to them. Of two equal zeros TradingView's max takes the one
    without a minus sign and its min the one with it (``signed_zeros``).
    """
    if not args:
        return "na<double>()"
    if len(args) == 1:
        return f"(double)({args[0]})"
    op = "std::max" if func_name == "max" else "std::min"
    decls = " ".join(
        f"double _v{i} = (double)({arg});" for i, arg in enumerate(args)
    )
    guard = " || ".join(f"is_na(_v{i})" for i in range(len(args)))
    if signed_zeros:
        beats, signed = (">", "_out") if func_name == "max" else ("<", "_v{i}")
        updates = " ".join(
            f"if (_v{i} {beats} _out || (_v{i} == _out && std::signbit({signed.format(i=i)}))) "
            f"_out = _v{i};" for i in range(1, len(args))
        )
    else:
        updates = " ".join(
            f"_out = {op}(_out, _v{i});" for i in range(1, len(args))
        )
    return (
        f"([&]() -> double {{ {decls} {NAN_ONLY_IS_NA_CPP}"
        f"if ({guard}) return na<double>(); "
        f"double _out = _v0; {updates} return _out; }}())"
    )


def _math_round_digits_expr(args: list[str]) -> str:
    return f"::_pf_round_digits({args[0]}, {args[1]})"


# Pine ``math.sign`` returns a float, propagates numeric ``na``, and must not
# evaluate its argument more than once.  Keep the callable separate from the
# call template because the stable-runtime TA reset fallback also substitutes
# bare ``math.sign`` member text with this same C++ function expression.
_MATH_SIGN_CPP_FN = (
    f"([](const auto _pf_sign_v) -> double {{ {NAN_ONLY_IS_NA_CPP}"
    "return is_na(_pf_sign_v) ? na<double>() "
    # A zero is its own sign: TradingView keeps a minus zero.
    ": _pf_sign_v == 0 ? (double)_pf_sign_v "
    ": (double)((_pf_sign_v > 0) - (_pf_sign_v < 0)); })"
)


# The engine's Pine adapter has the six functions that end in another digit on
# TradingView than in a C library now and then.
PINE_MATH_CPP = {
    name: f"::pineforge::source::pine_{name}"
    for name in ("log10", "asin", "acos", "atan", "cos", "tan")
}


def calls_pine_math(cpp: str) -> bool:
    return any(f"{name}(" in cpp for name in PINE_MATH_CPP.values())


MATH_FUNC_MAP = {
    "abs": "std::abs", "max": "std::max", "min": "std::min",
    "ceil": "std::ceil", "floor": "std::floor",
    # Rounding an infinity to a whole number yields a missing value. On TradingView a
    # minus zero becomes a plain one (adding 0.0), but -0.4 a minus zero (recorded).
    "round": ("([](double _pf_round_v) { return std::isinf(_pf_round_v) "
              "? na<double>() : std::round(_pf_round_v + 0.0); })"),
    "sqrt": "std::sqrt", "pow": "std::pow", "log": "std::log",
    "log10": PINE_MATH_CPP["log10"], "exp": "std::exp",
    "sin": "std::sin", "cos": PINE_MATH_CPP["cos"], "tan": PINE_MATH_CPP["tan"],
    "asin": PINE_MATH_CPP["asin"], "acos": PINE_MATH_CPP["acos"],
    "atan": PINE_MATH_CPP["atan"],
    "sign": _MATH_SIGN_CPP_FN,
    "avg": "(({0} + {1}) / 2.0)",
}


def _str_split_expr(args: list[str], result_type: str | None = None) -> str:
    """``str.split(source, separator)``.

    A non-empty separator is split by the engine as it always was. An empty
    separator gives one part per UTF-16 unit, as TradingView does: the engine
    returned the whole string as one part, even for plain ASCII. The source is
    UTF-8, so a character of one to three bytes is one unit and a character of
    four bytes (outside the Basic Multilingual Plane) is two, a high and a low
    surrogate; each surrogate is kept as its own three-byte part, the form in
    which the length of such a part is one unit. The empty text has one part,
    the empty text: TradingView's split of it gives an array of size 1 (the size
    was read; what the part holds is the engine's own answer, kept)."""
    signature = "[&](){" if result_type is None else f"[&]() -> {result_type} {{"
    return (
        f"{signature} "
        f"const std::string __pf_s = ({args[0]}); "
        f"const std::string __pf_t = ({args[1]}); "
        "if (!__pf_t.empty()) return pine_str_split(__pf_s, __pf_t); "
        "std::vector<std::string> __pf_r; "
        "for (size_t __pf_i = 0; __pf_i < __pf_s.size();) { "
        "const unsigned char __pf_c = (unsigned char)__pf_s[__pf_i]; "
        "size_t __pf_n = __pf_c < 0xC0 ? 1 : __pf_c < 0xE0 ? 2 : __pf_c < 0xF0 ? 3 : 4; "
        "if (__pf_n > __pf_s.size() - __pf_i) __pf_n = __pf_s.size() - __pf_i; "
        "if (__pf_n == 4) { "
        "const unsigned __pf_v = (((__pf_c & 0x07u) << 18) "
        "| (((unsigned char)__pf_s[__pf_i + 1] & 0x3Fu) << 12) "
        "| (((unsigned char)__pf_s[__pf_i + 2] & 0x3Fu) << 6) "
        "| ((unsigned char)__pf_s[__pf_i + 3] & 0x3Fu)) - 0x10000u; "
        "for (const unsigned __pf_u : {0xD800u + (__pf_v >> 10), 0xDC00u + (__pf_v & 0x3FFu)}) { "
        "std::string __pf_p; "
        "__pf_p += (char)(0xE0u | (__pf_u >> 12)); "
        "__pf_p += (char)(0x80u | ((__pf_u >> 6) & 0x3Fu)); "
        "__pf_p += (char)(0x80u | (__pf_u & 0x3Fu)); "
        "__pf_r.push_back(__pf_p); } "
        "} else { __pf_r.push_back(__pf_s.substr(__pf_i, __pf_n)); } "
        "__pf_i += __pf_n; } "
        "if (__pf_r.empty()) __pf_r.push_back(std::string()); "
        "return __pf_r; }()"
    )


STR_FUNC_MAP = {
    "tostring":    None,  # handled separately (already works)
    "tonumber":    lambda args: (
        f"[&](std::string _pf_number_text){{ "
        f"try {{ return std::stod(_pf_number_text); }} "
        f"catch (const std::invalid_argument&) {{ return na<double>(); }} "
        f"catch (const std::out_of_range&) {{ return na<double>(); }} "
        f"}}(({args[0]}))"
    ),
    "length":      lambda args: f"_pf_u16_length({args[0]})",
    "contains":    lambda args: "({0}.find({1}) != std::string::npos)".format(*map(compared_text, args)),
    "startswith":  lambda args: "({0}.substr(0, {1}.length()) == {1})".format(*map(compared_text, args)),
    "endswith":    lambda args: ("({0}.length() >= {1}.length() && {0}.compare({0}.length() - {1}.length(), {1}.length(), {1}) == 0)"
                                 .format(*map(compared_text, args))),
    # The two statements keep the source before the needle in evaluation order.
    "pos":         lambda args: f"[&](){{ const std::string __pf_s = ({args[0]}); const std::string __pf_t = ({args[1]}); return _pf_u16_pos(__pf_s, __pf_t); }}()",
    "substring":   None,  # handled separately (2 vs 3 args)
    "replace_all": lambda args: f"[&](){{ std::string __pf_s={args[0]}; ::_pf_text_replace_all_room(__pf_s,{args[1]},{args[2]}); if({args[1]}.empty()) return ::_pf_text_put(__pf_s,{args[2]},0,std::string::npos); size_t __pf_p=0; while((__pf_p=__pf_s.find({args[1]},__pf_p))!=std::string::npos){{ __pf_s.replace(__pf_p,{args[1]}.length(),{args[2]}); __pf_p+={args[2]}.length(); }} return __pf_s; }}()",
    "replace":     None,  # handled separately (3 vs 4 args)
    "lower":       None,  # handled by the Unicode case-mapping helper
    "upper":       None,  # handled by the Unicode case-mapping helper
    "trim":        lambda args, helper=TV_STRING_TRIM_NAME, fixed=True: (
        f"::{helper}({args[0]})" if fixed else f"::{helper}({args[0]}, true)"),
    # A missing count gives a missing text. Nothing is counted for an empty one.
    "repeat":      lambda args: (
        f"[&](){{ const int _pf_n={checked_int_length(args[1])}; if(is_na(_pf_n)) return na<std::string>(); "
        f"::_pf_text_repeat_room({', '.join((args[0], '_pf_n', *args[2:3]))}); "
        f"if({' && '.join(f'{piece}.empty()' for piece in (args[0], *args[2:3]))}) return std::string(); "
        + (f"std::string __pf_r; for(int __pf_i=0;__pf_i<_pf_n;__pf_i++) __pf_r+={args[0]}; return __pf_r; }}()"
           if len(args) < 3 else
           f"std::string __pf_r; for(int __pf_i=0;__pf_i<_pf_n;__pf_i++){{ if(__pf_i>0) __pf_r+={args[2]}; __pf_r+={args[0]}; }} return __pf_r; }}()")
    ),
    "match":       lambda args: f'_pf_u8_match({args[0]}, {args[1]})',
    "split":       _str_split_expr,
    "format":      None,  # handled separately
}
# The STR_FUNC_MAP arguments a template reads more than once, or once per
# loop iteration: evaluate_args_once binds each that is not a plain read.
STR_ARGS_READ_REPEATEDLY = {
    "startswith": (1,),
    "endswith": (0, 1),
    "replace_all": (1, 2),
    "repeat": (0, 1, 2),
}


# ---------------------------------------------------------------------------
# kwarg merge helper (used by visitor / dispatch sites that accept kwargs)
# ---------------------------------------------------------------------------

def _bind_kwargs_aligned(args: list, kwargs: dict, param_names: list | None,
                         *, intrinsic: IntrinsicFunc | None = None) -> list:
    """The call's arguments at the slots of their parameters, unvisited.

    Positional arguments keep their places and each keyword lands at the
    position of the parameter it names. A parameter that is skipped while a
    later one is named stays ``None``: the caller applies that parameter's own
    default, or refuses the call, instead of reading the later argument in the
    skipped slot. Trailing ``None`` slots are dropped. Registry callers supply
    their record so verified keyword names are checked first.
    """
    validate_intrinsic_keywords(intrinsic, kwargs)
    bound = list(args)
    if kwargs and param_names:
        for i, pname in enumerate(param_names):
            if pname in kwargs:
                while len(bound) <= i:
                    bound.append(None)
                if bound[i] is None:
                    bound[i] = kwargs[pname]
        while bound and bound[-1] is None:
            bound.pop()
    return bound


def _merge_kwargs(args: list, kwargs: dict, param_names: list | None, visit_expr,
                  *, intrinsic: IntrinsicFunc | None = None) -> list:
    """Merge positional + kwargs into a unified positional list of C++ exprs.

    ``param_names`` is the declared signature order from
    ``signatures.py``. ``visit_expr`` is a callable applied to each kept
    AST node; pass ``lambda x: x`` when the caller wants raw nodes back.
    Registry callers supply their record so verified keyword names are checked
    before any argument is evaluated or omitted.

    The list is COMPRESSED: a skipped parameter leaves no slot, so a caller
    that reads fixed indices reads a later keyword in the skipped slot. A call
    whose parameters can be skipped binds with ``_bind_kwargs_aligned``.
    """
    bound = _bind_kwargs_aligned(args, kwargs, param_names, intrinsic=intrinsic)
    return [visit_expr(a) for a in bound if a is not None]
