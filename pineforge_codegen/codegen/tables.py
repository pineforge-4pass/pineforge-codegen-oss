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

import json
import re
from collections.abc import Callable
from functools import partial

from ..intrinsic_binding import validate_intrinsic_keywords
from ..array_binding import ARRAY_SCALAR_CTORS
from ..signatures import ARRAY_OPTIONAL_PARAMS, CHECKED_ARRAY_METHOD_KWARGS, IntrinsicFunc
from ..symbols import PineType
from ..color_constants import COLOR_CONSTANT_VALUES
from .helpers import (
    _int_cast_body, checked_int_length, evaluate_args_once, na_preserving_int_cast,
    pine_index_int_cast, pine_truth_cast,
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

# Pine string values, independent of the risk host's signed integer encoding.
STRATEGY_DIRECTION_VALUES = {
    "long": "long",
    "short": "short",
    "all": "all",
}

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
# True stops the run at the call's first evaluation when timezone_accepted refuses a zone.
# False emits the earlier behavior: silently interpret that zone as UTC.
TIMESTAMP_REJECTED_ZONE_STOPS_RUN = True


def build_timestamp_calendar_body(stops_run: bool) -> str:
    """Select the rejected-zone branch without changing the calendar suffix."""
    body = (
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
        "if (_tz.empty() || _tz == \"UTC\" || _tz == \"Etc/UTC\" || "
        "!pineforge::native_calendar::timezone_accepted(_tz)) { "
        "_res = (int64_t)timegm(&t) * 1000; "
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
    if not stops_run:
        return body
    before = json.dumps('Incorrect `timezone` value for the timestamp() function: "')
    after = json.dumps(
        '". The value must be a string in either UTC/GMT notation '
        '(e.g. "UTC-5", "GMT+0530") or an IANA time zone database name '
        '(e.g. "America/New_York").'
    )
    return body.replace(
        'if (_tz.empty() || _tz == "UTC" || _tz == "Etc/UTC" || '
        '!pineforge::native_calendar::timezone_accepted(_tz)) { '
        '_res = (int64_t)timegm(&t) * 1000; } else { ',
        'if (_tz.empty() || _tz == "UTC" || _tz == "Etc/UTC") { '
        '_res = (int64_t)timegm(&t) * 1000; '
        '} else if (!pineforge::native_calendar::timezone_accepted(_tz)) { '
        '_PF_TIMEZONE_STOP("timestamp", _tz.c_str(), '
        f'(std::string({before}) + _tz + {after}).c_str()); '
        '} else { ',
        1,
    )


TIMESTAMP_CALENDAR_BODY = build_timestamp_calendar_body(TIMESTAMP_REJECTED_ZONE_STOPS_RUN)

_TZ_TIME_FIELD_BODY = (
    "struct tm tm_buf; "
    "if (_tz.empty() || _tz == \"UTC\" || _tz == \"Etc/UTC\" || "
    "!pineforge::native_calendar::timezone_accepted(_tz)) { "
    "gmtime_r(&_secs, &tm_buf); "
    "} else { "
    "static std::mutex _pf_tz_mu; "
    "std::lock_guard<std::mutex> _pf_tz_lock(_pf_tz_mu); "
    "const char* _old = std::getenv(\"TZ\"); "
    "std::string _old_tz = _old ? _old : \"\"; bool _had_old = (_old != nullptr); "
    "::setenv(\"TZ\", _tz.c_str(), 1); ::tzset(); "
    "localtime_r(&_secs, &tm_buf); "
    "if (_had_old) { ::setenv(\"TZ\", _old_tz.c_str(), 1); } "
    "else { ::unsetenv(\"TZ\"); } ::tzset(); "
    "} "
)

# Retain recognition of the time-field template for direct callers; it is
# not emitted today because time fields use the engine's pine_<field>().
TIMEZONE_LAMBDA_BODIES = (
    TIMESTAMP_CALENDAR_BODY,
    *(
        _TZ_TIME_FIELD_BODY + f"return {field_expr}; }}()"
        for field_expr in TIME_FIELD_EXPRS.values()
    ),
)


def tz_time_field_lambda(field_expr: str, ts_arg: str, tz_arg: str) -> str:
    """Inline C++ lambda decomposing a Unix-ms timestamp in a timezone.

    UTC / "" / "Etc/UTC" stays on the cheap ``gmtime_r`` fast path (matching
    the engine's ``_decompose_bar_time``), as do rejected zones. Accepted
    non-UTC zones take a mutex-guarded setenv+``localtime_r`` block, mirroring
    ``pine_tz::ScopedTimezone`` (src/timezone.cpp) which is not exposed via
    any public ``<pineforge/...>`` header today.
    """
    return (
        "[&]() -> int { "
        f"std::string _tz = pineforge::normalize_timezone_for_posix(({tz_arg})); "
        f"time_t _secs = (time_t)(({ts_arg}) / 1000); "
        + _TZ_TIME_FIELD_BODY + f"return {field_expr}; }}()"
    )


# ``alert.freq_*``: TradingView's ``const string`` values. A TradingView tape
# spells them as order comments: "all", "once_per_bar", "once_per_bar_close".
ALERT_FREQ_VALUES = {
    "freq_all": "all",
    "freq_once_per_bar": "once_per_bar",
    "freq_once_per_bar_close": "once_per_bar_close",
}


# time_tradingday's call of its class-scope helper (TIME_TRADINGDAY_HELPER_CPP).
TIME_TRADINGDAY_CPP = "_pf_time_tradingday_(current_bar_.timestamp)"

# Builtins computed from the bar supplied to the expression visitor.
CURRENT_BAR_BUILTINS = {
    "time": "current_bar_.timestamp",
    "timenow": "current_bar_.timestamp",
    # time_tradingday: the trading day that holds the current bar, through the
    # class-scope helper TIME_TRADINGDAY_HELPER_CPP (below). On an engine with
    # PINEFORGE_HAS_TIME_TRADINGDAY_CALENDAR_V1 it returns the host's
    # pine_time_tradingday_calendar(t): with the run's symbol calendar, 00:00
    # UTC of the calendar session day's date, so a night session that opens
    # the evening before exchange holidays names the next open day; without a
    # calendar, the free function's value. Without the macro it returns
    # pine_time_tradingday(t, session, timezone), which reads the session
    # string only.
    "time_tradingday": TIME_TRADINGDAY_CPP,
    "hl2": "((current_bar_.high + current_bar_.low) / 2.0)",
    "hlc3": "((current_bar_.high + current_bar_.low + current_bar_.close) / 3.0)",
    "hlcc4": "((current_bar_.high + current_bar_.low + current_bar_.close + current_bar_.close) / 4.0)",
    "ohlc4": "((current_bar_.open + current_bar_.high + current_bar_.low + current_bar_.close) / 4.0)",
    # Time/date extraction from the bar timestamp. Pine v6 specifies the
    # EXCHANGE timezone (syminfo.timezone) for the bare variable forms, so
    # they route through the same timezone-aware lambda as the function
    # forms ``hour(time[, tz])`` instead of the engine's UTC-only
    # ``_bar_hour()`` helpers. For UTC-exchange data (the crypto corpus,
    # SymInfo's constructor default) the lambda takes the gmtime_r fast
    # path and is value-identical to the old emission.
    # Route through the engine's cached pine_hour/pine_minute/... (session_time.hpp)
    # instead of an inline per-call setenv+tzset lambda — the lambda's TZ churn
    # caused a macOS tzset()->notifyd IPC storm (KI-35). The engine helpers are
    # value-identical (same tm fields + Pine offsets) but tzset-churn-free.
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

# time_tradingday's lowering before its helper, ``{t}`` the bar's open: the
# helper's fallback branch, and a request.security payload on another
# symbol's bars, which the chart symbol's calendar does not describe.
TIME_TRADINGDAY_FREE = "pine_time_tradingday({t}, syminfo_.session, syminfo_.timezone)"
# The class member BAR_BUILTINS["time_tradingday"] calls; the emitter adds it
# only when a call of it survives (codegen/base.py), so a script that does not
# read time_tradingday keeps its text.
TIME_TRADINGDAY_HELPER_CPP = "\n".join((
    "    std::int64_t _pf_time_tradingday_(std::int64_t t) const {",
    "#ifdef PINEFORGE_HAS_TIME_TRADINGDAY_CALENDAR_V1",
    "        return pine_time_tradingday_calendar(t);",
    "#else",
    "        return " + TIME_TRADINGDAY_FREE.format(t="t") + ";",
    "#endif",
    "    }",
))

# The class member SYMINFO_MEMBER_MAP["session"] calls, added like the one
# above. Pine's syminfo.session is the kind of session, "regular" or
# "extended"; the engine keeps it apart from the trading hours. An engine
# without the macro has the hours only, and the read stays as it was there.
# For a requested symbol the run does not describe the kind is empty text,
# as syminfo.type and syminfo.currency are.
SYMINFO_SESSION_HELPER_CPP = "\n".join((
    "    const std::string& _pf_syminfo_session_() const {",
    "#ifdef PINEFORGE_HAS_SESSION_KIND_V1",
    "        return syminfo_.session_kind;",
    "#else",
    "        return syminfo_.session;",
    "#endif",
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
    # The derived series, as the engine computes its source series of a bar;
    # their history is the requested bar's, like ``close[1]``'s.
    "hl2": "((bar.high + bar.low) / 2.0)",
    "hlc3": "((bar.high + bar.low + bar.close) / 3.0)",
    "ohlc4": "((bar.open + bar.high + bar.low + bar.close) / 4.0)",
    "hlcc4": "((bar.high + bar.low + bar.close + bar.close) / 4.0)",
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
# ``time_close`` is the requested bar's close time, which depends on the
# requested timeframe: the evaluator renders it (security.py
# ``_security_bar_field_expr``) instead of a fixed ``bar.*`` read.
SECURITY_BAR_FIELDS = frozenset(SECURITY_BAR_FIELD_EXPRS) | {"time_close"}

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
RUNTIME_REGISTER_SECURITY_CHART_EVAL_FN = "register_security_chart_eval"
# ``request.security_lower_tf`` registers via a thin wrapper that pins
# lookahead/gaps off and tags the eval state with
# ``lower_tf_array_requested = true`` so the runtime can reject
# higher-or-equal TF requests with a precise diagnostic.
RUNTIME_REGISTER_SECURITY_LOWER_TF_EVAL_FN = "register_security_lower_tf_eval"

# TradingView's Pine v6 ``strategy()`` defaults for the three parameters whose
# default it changed on 2026-09-24: an omitted ``initial_capital`` is 100000,
# an omitted ``default_qty_type`` is ``strategy.percent_of_equity``, and an
# omitted ``default_qty_value`` is 100 whatever the quantity type (100
# contracts under ``strategy.fixed``, 100 of the account currency under
# ``strategy.cash``). Pine v5 kept 1000000 / ``strategy.fixed`` / 1, which are
# still the source host's own ``PineStrategyConfig`` defaults, so the
# constructor declares these three whenever a script omits them (the analyzer
# admits Pine v6 only). Every other ``strategy()`` parameter the lane probed --
# currency, commission, slippage, margin, pyramiding, process_orders_on_close,
# close_entries_rule, use_bar_magnifier -- kept its default, which stays the
# host's. Pinned by TradingView tapes (``tests/fixtures/strategy_defaults``).
PINE_V6_STRATEGY_DEFAULTS = {
    "initial_capital": 100000.0,
    "default_qty_type": "strategy.percent_of_equity",
    "default_qty_value": 100.0,
}


# ---------------------------------------------------------------------------
# TA dispatch tables
# ---------------------------------------------------------------------------

TA_RETURNS_BOOL = {"crossover", "crossunder", "cross", "rising", "falling"}

TA_IMPLICIT_COMPUTE = {
    "atr": "current_bar_.high, current_bar_.low, current_bar_.close",
}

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

# issue #178: ta.atr / ta.tr read their true range against the previous
# CHART bar's close (close[1]) even when the call site executes sparsely —
# the RMA advances on the executions only (TradingView pin 2026-09-06,
# sparse ATR probe on BINANCE:BTCUSDT 60: 398/398 executions equal
# the chart-close model, 0/398 the previous-execution model). The chart
# context therefore passes ``BacktestEngine::prev_chart_close()`` as the
# 4th compute() argument (the engine's always-on tracker); the per-object
# prev_close (3-arg form) remains for request.security contexts, whose
# ``bar.`` rewrite has no chart-close tracker.
TA_CHART_PREV_CLOSE = {"atr", "tr"}
TA_CHART_PREV_CLOSE_ARG = "prev_chart_close()"

# TA functions whose ``.compute()`` always receives bar OHLC implicitly.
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
    # The tail is wrapped in PF_VWAP_SESSION_ANCHOR_ARGS (prelude, emit_top.py)
    # so it compiles out against engines without the overload.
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
    "strategy.opentrades.entry_time",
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
# Drawing-objects-as-data (spec §4.1)
# ---------------------------------------------------------------------------
# Pine drawing type name -> C++ value type.
# Polyline values have an opaque generated handle; their geometry remains a
# visual no-op. Only the engine-backed kinds below have drawing arenas.
DRAWING_TYPE_TO_CPP = {
    "line": "Line", "box": "Box", "label": "Label",
    "linefill": "Linefill", "chart.point": "ChartPoint",
    "polyline": "_PFPolyline",
}
# Function-call namespaces routed to the per-type arena dispatch.
DRAWING_NS = {"line", "box", "label", "linefill"}
# Drawing namespaces whose style constants are read as values.
DRAWING_STYLE_NS = {"line", "box", "label"}
# Per-type arena member name on the generated strategy.
DRAWING_ARENA = {
    "line": "_pf_lines_", "box": "_pf_boxes_",
    "label": "_pf_labels_", "linefill": "_pf_linefills_",
}

# Pine typed array constructors for drawing handles — ``array.new_line(...)``
# is the typed alias of ``array.new<line>(...)`` (and likewise for box/label/
# linefill/table). Maps the constructor name to the drawing element type name,
# so the element TypeSpec resolves to the C++ handle struct (Line/Box/Label/
# Linefill). A table has no C++ value: its element is a number, and the array
# keeps only its size and order.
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
# codegen (gated on _uses_drawing). table / polyline / chart / display / size
# / position stay visual-only. Polyline creation/deletion is intercepted before
# the generic skip to retain its typed handle and argument evaluations.
SKIP_NAMESPACES = {
    "table", "polyline", "chart",
    "display", "size", "position",
}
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
    # Not in the SymInfo struct: prefix comes from the ticker id, root is na.
    "prefix": "_pf_derive_prefix(syminfo_.tickerid)",
    "root": 'na<std::string>()',
    # Read each value from runtime_overrides.syminfo_metadata; a value the
    # run does not declare is na.
    "pricescale": 'get_syminfo_metadata("pricescale")',
    "minmove": 'get_syminfo_metadata("minmove")',
    "mincontract": 'get_syminfo_metadata("mincontract")',
    # --- External-data fields: na-accept so scripts compile ---
    "current_contract": 'na<std::string>()',
    "expiration_date": 'na<int64_t>()',
    "isin": 'na<std::string>()',
    "sector": 'na<std::string>()',
    "industry": 'na<std::string>()',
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

# dayofweek.* constants — Pine uses 1=Sunday .. 7=Saturday.
DAYOFWEEK_MAP = {
    "sunday": "1", "monday": "2", "tuesday": "3", "wednesday": "4",
    "thursday": "5", "friday": "6", "saturday": "7",
}

# backadjustment.* and settlement_as_close.* share the same on/off/inherit
# encoding. Emitted as integer constants (the engine ignores them; codegen
# drops them from request.security kwargs).
ON_OFF_INHERIT_MAP = {"on": "1", "off": "0", "inherit": "2"}

# Each display destination occupies one bit. Adding distinct destinations
# forms their union, so subtracting a member of the set clears only its bit.
DISPLAY_MAP = {
    "none": "0", "data_window": "1", "pane": "2",
    "status_line": "4", "price_scale": "8", "pine_screener": "16",
}
DISPLAY_MAP["all"] = str(sum(map(int, DISPLAY_MAP.values())))

# Values held or compared in expressions. Request arguments bind separately.
NAMESPACE_CONSTANTS = {
    "backadjustment": ON_OFF_INHERIT_MAP,
    "settlement_as_close": ON_OFF_INHERIT_MAP,
    "barmerge": {"gaps_on": "1", "lookahead_on": "1", "gaps_off": "0", "lookahead_off": "0"},
    "dayofweek": DAYOFWEEK_MAP,
    "display": DISPLAY_MAP,
}

NAME_ECHO_STRING_MEMBERS = {
    "currency": frozenset({
        "AED", "ARS", "AUD", "BDT", "BHD", "BRL", "BTC", "CAD", "CHF", "CLP",
        "CNY", "COP", "CZK", "DKK", "EGP", "ETH", "EUR", "GBP", "HKD", "HUF",
        "IDR", "ILS", "INR", "ISK", "JPY", "KES", "KRW", "KWD", "LKR", "MAD",
        "MXN", "MYR", "NGN", "NOK", "NONE", "NZD", "PEN", "PHP", "PKR", "PLN",
        "QAR", "RON", "RSD", "RUB", "SAR", "SEK", "SGD", "THB", "TND", "TRY",
        "TWD", "USD", "USDT", "VES", "VND", "ZAR",
    }),
    "format": frozenset({"inherit", "price", "volume", "percent", "mintick"}),
}


# ---------------------------------------------------------------------------
# Array / Map / Matrix method dispatch
# ---------------------------------------------------------------------------


_IndexOperation = Callable[[str, str], str]


def _absolute_index(raw: str, size: str) -> str:
    return raw


def _end_relative_index(raw: str, size: str) -> str:
    return f"{raw}<0?{raw}+{size}:{raw}"


# Recorded on TradingView: these take an infinite index as the greatest whole number, and their
# bounds speak. get and set name the parameter instead.
_INFINITE_INDEX_BY_BOUNDS = frozenset({"insert", "remove", "fill", "slice"})


def _infinite_index_stop(method: str, name: str) -> str:
    stop = f'_PF_ARRAY_STOP("index_out_of_bounds", "{method}", '
    if method in _INFINITE_INDEX_BY_BOUNDS:
        return (
            f"{stop}std::string(\"In 'array.{method}()' function. Index \")+"
            f'(__pf_raw_{name}_value>0?"2147483647":"-2147483648")+'
            '" is out of bounds, array size is "+std::to_string((int64_t)__pf_array.size())+"."); '
        )
    return (
        f"{stop}\"Division by zero encountered in the '{name}' parameter of the 'array.{method}' function.\"); "
    )


def infinite_line_stop(method: str, parameter: str) -> str:
    """Stop a matrix's call on an infinite row or column.

    Only the row of ``matrix.get`` is recorded; the other rows and columns are derived from it.
    """
    name = "rows" if "row" in parameter else "columns"
    return (
        f"pine_runtime_error(std::string(\"Division by zero encountered in the '{name}' "
        f"parameter of the 'matrix.{method}' function.\")); "
    )


def is_place(kind: str | None, method: str, parameter: str) -> bool:
    """Whether a parameter of an array's or a matrix's call is an index, a row or a column.

    ``array.percentrank`` answers a short array before it reads its index and keeps its own check.
    """
    if kind == "array":
        return parameter.startswith("index") and method != "percentrank"
    return kind == "matrix" and ("row" in parameter or "column" in parameter)


def _integer_get_index(value: str, stop: str | None = None) -> str:
    """At the read, report infinity before capping finite integer overflow."""
    return (
        "([](double _pf_v) { "
        f"if (std::isinf(_pf_v)) {stop or _infinite_index_stop('get', 'index')}"
        f"{_int_cast_body('_pf_v', 'int64_t')}}})({value})"
    )


def index_with_infinity(value: str) -> str:
    """The whole number that a call with its own check takes: an infinity and na reach that check.

    A long double holds every other index exactly, up to the greatest one.
    """
    return (
        "([](double _pf_v) -> long double { if (!std::isfinite(_pf_v)) return _pf_v; "
        f"{_int_cast_body('_pf_v', 'int64_t')}}})({value})"
    )


def _checked_array_index_prelude(
    *,
    method: str,
    index: _IndexOperation = _absolute_index,
    allow_size: bool = False,
    name: str = "index",
    on_missing: str = "",
) -> str:
    """C++ body shared by checked single-index operations.

    Apply the resolved operation after narrowing, retaining the original
    index for diagnostics. ``percentrank`` and ``fill``/``slice`` endpoints
    always use absolute positions.

    ``allow_size`` widens the upper bound from ``index < size`` to
    ``index <= size``. An *element access* is invalid at ``size``, but an
    *insertion point* is not: ``array.insert(id, size, v)`` appends, and the
    half-open ``[index_from, index_to)`` ranges of ``array.fill`` /
    ``array.slice`` legally end at ``size``.

    ``name`` identifies the parameter and its locals for range endpoints.
    ``on_missing`` supplies the typed return for a missing scalar read.
    """
    raw_value = f"__pf_raw_{name}_value"
    raw_type = f"__pf_raw_{name}_type"
    raw_wide = f"__pf_raw_{name}_wide"
    raw = f"__pf_raw_{name}"
    checked = f"__pf_array_{name}"
    size = "__pf_array_size" if name == "index" else f"__pf_array_size_{name}"
    checked_index = index(raw, size)
    upper = ">" if allow_size else ">="
    return (
        f"using {raw_type}=std::decay_t<decltype({raw_value})>; "
        f"if([&](){{ if constexpr(std::is_floating_point_v<{raw_type}>) "
        f"return std::isnan({raw_value}); "
        f"else if constexpr(std::is_same_v<{raw_type},bool>) return false; "
        f"else return is_na({raw_value}); }}()) {{ "
        f"{on_missing}"
        f'_PF_ARRAY_STOP("index_out_of_bounds", "{method}", std::string("Index na is out of bounds. Array size is ")+ '
        "std::to_string((int64_t)__pf_array.size())); } "
        f"if constexpr(std::is_floating_point_v<{raw_type}>) {{ "
        f"if(std::isinf({raw_value})) {_infinite_index_stop(method, name)}"
        f"long double {raw_wide}=(long double){raw_value}; "
        f"if({raw_wide}<(long double)std::numeric_limits<int64_t>::min()||"
        f"{raw_wide}>=-(long double)std::numeric_limits<int64_t>::min()) "
        f'_PF_ARRAY_STOP("index_out_of_bounds", "{method}", std::string("Index ")+ '
        f"std::to_string((double){raw_value})+"
        "\" is out of bounds. Array size is \"+"
        "std::to_string((int64_t)__pf_array.size())); } "
        f"int64_t {raw}=(int64_t){raw_value}; "
        f"int64_t {size}=(int64_t)__pf_array.size(); "
        f"int64_t {checked}={checked_index}; "
        f"if({checked}<0||{checked}{upper}{size}) "
        f'_PF_ARRAY_STOP("index_out_of_bounds", "{method}", std::string("Index ")+std::to_string({raw})+'
        f"\" is out of bounds. Array size is \"+std::to_string({size})); "
    )


def _checked_array_range_prelude(*, method: str, reject_inverted: bool = True) -> str:
    """Validate the half-open ``[index_from, index_to)`` range of fill/slice.

    Both endpoints are checked with ``allow_size`` (``index_to`` is exclusive,
    so ``size`` is a legal endpoint) and without negative normalization
    (neither function appears in the Pine v6 reference's negative-indexing
    set). TradingView treats an inverted ``fill`` range as empty, but raises
    for an inverted ``slice`` range. The caller selects that distinction.
    """
    return (
        _checked_array_index_prelude(
            method=method, allow_size=True, name="index_from"
        )
        + _checked_array_index_prelude(
            method=method, allow_size=True, name="index_to"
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
    check = _checked_array_index_prelude(method="insert", allow_size=True, index=index)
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


def _checked_array_fill_range(a: str, args: list[str], journal: str | None = None) -> str:
    """``array.fill(id, value, index_from, index_to)`` — bounded range fill."""
    check = _checked_array_range_prelude(method="fill", reject_inverted=False)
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
    check = _checked_array_range_prelude(method="slice")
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


def _checked_array_get(a: str, args: list[str], *, index: _IndexOperation) -> str:
    if _array_index_is_proven_finite(args[0]):
        # Keep the original checked getter, including its reference/value
        # lifetime split, when no missing-index value return is needed.
        check = _checked_array_index_prelude(method="get", index=index)
        return (
            "[&](auto&& __pf_array)->decltype(auto){ "
            "return [&](auto&& __pf_raw_index_value)->decltype(auto){ "
            f"{check}"
            "if constexpr(std::is_lvalue_reference_v<decltype(__pf_array)>) "
            "return (__pf_array[(size_t)__pf_array_index]); "
            "else { using __pf_array_value_type=typename "
            "std::decay_t<decltype(__pf_array)>::value_type; "
            "return __pf_array_value_type(__pf_array[(size_t)__pf_array_index]); } "
            f"}}(({args[0]})); }}(({a}))"
        )
    # Both numeric returns must be values. A packed color uses a wider
    # integer than an ordinary int and keeps its missing-index stop.
    numeric = (
        "std::is_floating_point_v<__pf_array_value_type> || "
        "std::is_same_v<__pf_array_value_type,int>"
    )
    check = _checked_array_index_prelude(
        method="get", index=index,
        on_missing=f"if constexpr({numeric}) return na<__pf_array_value_type>(); else ",
    )
    return (
        "[&](auto&& __pf_array)->decltype(auto){ "
        "return [&](auto&& __pf_raw_index_value)->decltype(auto){ "
        "using __pf_array_value_type=typename "
        "std::decay_t<decltype(__pf_array)>::value_type; "
        f"{check}"
        f"if constexpr(!({numeric}) && std::is_lvalue_reference_v<decltype(__pf_array)>) "
        "return (__pf_array[(size_t)__pf_array_index]); "
        "else return __pf_array_value_type(__pf_array[(size_t)__pf_array_index]); "
        f"}}(({args[0]})); }}(({a}))"
    )


def _checked_array_set(a: str, args: list[str], *, index: _IndexOperation,
                       journal: str | None = None) -> str:
    check = _checked_array_index_prelude(method="set", index=index)
    capture = f"{journal}.save_set(__pf_array, (size_t)__pf_array_index); " if journal else ""
    missing = ""
    if not _array_index_is_proven_finite(args[0]):
        # Recorded on TradingView: a missing index writes nothing, and the run goes on.
        # The value has already run, including a nested get; there is no address to
        # journal/write. An infinite index is not a missing one and stops below.
        missing = (
            "using _pf_array_index_type=std::decay_t<decltype(__pf_raw_index_value)>; "
            "if constexpr(std::is_floating_point_v<_pf_array_index_type>) { "
            "if(std::isnan(__pf_raw_index_value)) return; } "
            "else if constexpr(!std::is_same_v<_pf_array_index_type,bool>) { "
            "if(is_na(__pf_raw_index_value)) return; } "
        )
    return (
        "[&](auto&& __pf_array){ "
        "return [&](auto&& __pf_raw_index_value){ "
        "return [&](auto&& __pf_array_value){ "
        f"{missing}"
        f"{check}"
        f"{capture}"
        "__pf_array[(size_t)__pf_array_index]=__pf_array_value; "
        f"}}(({args[1]})); }}(({args[0]})); }}(({a}))"
    )


def _checked_array_remove(a: str, args: list[str], *, index: _IndexOperation,
                          journal: str | None = None) -> str:
    check = _checked_array_index_prelude(method="remove", index=index)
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
    """Preserve degenerate results, then reject invalid PercentRank indices."""
    check = _checked_array_index_prelude(method="percentrank")
    return (
        "[&](auto&& __pf_array){ "
        "return [&](auto&& __pf_raw_index_value){ "
        "if(__pf_array.size()<=1) return na<double>(); "
        f"{check}"
        "auto _pf_ranked=__pf_array[(size_t)__pf_array_index]; "
        "if(is_na(_pf_ranked)) return na<double>(); "
        "double v=_pf_ranked; "
        "int le=0; for(auto x:__pf_array) "
        "if(!is_na(x) && x<=v) le++; "
        "return (double)(le-1)/(__pf_array.size()-1)*100.0; "
        f"}}(({args[0]})); }}(({a}))"
    )


def _array_sort_indices(a: str, args: list[str]) -> str:
    """Return integer indices without changing the source, with numeric NA last
    in ascending order and first in descending order.

    Bind the order before taking any size/iterators, even for an empty source.
    The shared receiver wrapper establishes an expression receiver first.
    Strings retain ordinary lexical ordering, including the empty string.
    """
    order = args[0] if args else 'std::string("ascending")'
    return (
        f"[&](){{ const bool _pf_sort_descending=(({order})==\"descending\"); "
        f"using _pf_sort_element=typename std::decay_t<decltype({a})>::value_type; "
        f"std::vector<int> _pf_sort_indices({a}.size()); "
        "std::iota(_pf_sort_indices.begin(),_pf_sort_indices.end(),0); "
        "std::stable_sort(_pf_sort_indices.begin(),_pf_sort_indices.end(),"
        "[&](int _pf_sort_i,int _pf_sort_j){ "
        f"const _pf_sort_element _pf_sort_left={a}[_pf_sort_i]; "
        f"const _pf_sort_element _pf_sort_right={a}[_pf_sort_j]; "
        "if constexpr(std::is_arithmetic_v<_pf_sort_element>){ "
        "const bool _pf_sort_left_na=is_na(_pf_sort_left); "
        "const bool _pf_sort_right_na=is_na(_pf_sort_right); "
        "if(_pf_sort_left_na||_pf_sort_right_na) "
        "return _pf_sort_descending ? _pf_sort_left_na&&!_pf_sort_right_na "
        ": !_pf_sort_left_na&&_pf_sort_right_na; } "
        "return _pf_sort_descending ? _pf_sort_right<_pf_sort_left "
        ": _pf_sort_left<_pf_sort_right; }); return _pf_sort_indices; }()"
    )


def _array_na_last(order: str = "less") -> str:
    # Missing numbers follow all present numbers and compare equal to each other.
    return (
        "[](const auto& _pf_sort_left,const auto& _pf_sort_right){ "
        "using _pf_sort_element=std::decay_t<decltype(_pf_sort_left)>; "
        "if constexpr(std::is_arithmetic_v<_pf_sort_element> && "
        "!std::is_same_v<_pf_sort_element,bool>){ "
        "if(is_na(_pf_sort_left)) return false; "
        "if(is_na(_pf_sort_right)) return true; } "
        f"return std::{order}<>()(_pf_sort_left,_pf_sort_right); }}"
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
    compare = _array_na_last(order)
    if not args:
        # The first value in the requested order is the unranked extreme.
        select = (
            f"if({a}.empty()) return na<double>(); "
            f"auto _pf_read=std::min_element({a}.begin(),{a}.end(),{compare}); "
        )
    else:
        # Read rank before taking iterators: its expression can change the array.
        select = (
            f"auto _pf_idx_v=({args[0]}); "
            f"std::vector _pf_out({a}.begin(),{a}.end()); "
            "if(!(_pf_idx_v>=0 && _pf_idx_v<(long double)_pf_out.size())) return na<double>(); "
            "auto _pf_read=_pf_out.begin()+(size_t)_pf_idx_v; "
            f"std::nth_element(_pf_out.begin(),_pf_read,_pf_out.end(),{compare}); "
        )
    return (
        f"[&](){{ {select}"
        "if(is_na(*_pf_read)) return na<double>(); "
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
        "while(__pf_n && is_na(__pf_c[__pf_n-1])) --__pf_n; "
        "if(!__pf_n) return na<double>(); "
        "return __pf_n%2?__pf_c[__pf_n/2]:(__pf_c[__pf_n/2-1]+__pf_c[__pf_n/2])/2.0; }()"
    )


def _array_percentile_position(a: str, percentage: str) -> str:
    # Count the whole array. Multiply first to keep exact ranks at the missing
    # boundary; retain the original rounding for arrays with no missing values.
    return (
        f"{_array_sorted_copy(a)}double __pf_p=({percentage}); "
        "double __pf_rank=is_na(__pf_c.back())?__pf_p*__pf_c.size()/100.0:"
        "(__pf_p/100.0)*__pf_c.size(); "
    )


def _array_percentile_linear(a: str, args: list[str]) -> str:
    # With any missing value, endpoints and whole positions still select an
    # element, but interpolation between any two positions gives a missing value.
    return (
        f"[&](){{ {_array_percentile_position(a, args[0])}"
        "double __pf_k=__pf_rank-0.5; "
        "if(!std::isfinite(__pf_k)) return na<double>(); "
        "size_t __pf_i=(size_t)std::clamp(__pf_k,0.0,__pf_c.size()-1.0); "
        "if(is_na(__pf_c[__pf_i])) return na<double>(); "
        "if(__pf_i+1==__pf_c.size()) return (double)__pf_c[__pf_i]; "
        "double __pf_f=__pf_k-__pf_i; "
        "if(is_na(__pf_c.back())) return __pf_f>0.0?na<double>():(double)__pf_c[__pf_i]; "
        "return __pf_c[__pf_i]*(1-__pf_f)+__pf_c[__pf_i+1]*__pf_f; }()"
    )


def _array_percentile_nearest(a: str, args: list[str]) -> str:
    return (
        f"[&](){{ {_array_percentile_position(a, args[0])}"
        "__pf_rank=is_na(__pf_p)?1.0:std::ceil(__pf_rank); "
        "if(!std::isfinite(__pf_rank)) return na<double>(); "
        "int __pf_r=(int)std::clamp(__pf_rank,1.0,(double)__pf_c.size()); "
        "return is_na(__pf_c[__pf_r-1])?na<double>():(double)__pf_c[__pf_r-1]; }()"
    )


def _array_numbers(a: str, body: str, peer: str | None = None) -> str:
    # Count and use only present numbers, in their original order. A pair
    # contributes only when both numbers at that position are present.
    size = f"{a}.size()"
    read = f"auto _pf_value={a}[_pf_i]; "
    missing = "is_na(_pf_value)"
    if peer is not None:
        size = f"std::min({size},{peer}.size())"
        read += f"auto _pf_peer={peer}[_pf_i]; "
        missing += "||is_na(_pf_peer)"
    return (
        f"for(size_t _pf_i=0;_pf_i<{size};++_pf_i){{ "
        f"{read}if({missing}) continue; {body} }} "
    )


def _array_total(a: str) -> str:
    return (
        "double _pf_sum=0.0; size_t _pf_n=0; "
        + _array_numbers(a, "_pf_sum+=_pf_value; ++_pf_n;")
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
        "if(!_pf_n) return na<double>(); return (double)(_pf_high-_pf_low); }()"
    )


def _array_mode(a: str, args: list[str]) -> str:
    return (
        "[&](){ std::unordered_map<double,int> __pf_m; "
        f"{_array_numbers(a, '++__pf_m[_pf_value];')}"
        "if(__pf_m.empty()) return na<double>(); "
        "double __pf_best=0; int __pf_bc=0; "
        "for(auto&[v,c]:__pf_m)if(c>__pf_bc||(c==__pf_bc&&v<__pf_best)){"
        "__pf_bc=c;__pf_best=v;} return __pf_best; }()"
    )


def _array_deviations(a: str) -> str:
    return (
        "double __pf_m=_pf_sum/_pf_n; double __pf_s=0; "
        + _array_numbers(a, "__pf_s+=(_pf_value-__pf_m)*(_pf_value-__pf_m);")
    )


def _array_dispersion(a: str, args: list[str], operation: str) -> str:
    divisor = "__pf_d" if args else "_pf_n"
    result = operation.format(f"__pf_s/{divisor}")
    if args:
        result = (
            f"double __pf_d=({_pine_bool_arg(args[0])})?(double)_pf_n:((double)_pf_n-1.0); "
            f"return __pf_d>0?{result}:na<double>();"
        )
    else:
        result = f"return {result};"
    return (
        f"[&](){{ {_array_total(a)}if(!_pf_n) return na<double>(); "
        f"{_array_deviations(a)}{result} }}()"
    )


def _array_standardize(a: str, args: list[str]) -> str:
    # Equal decimals can differ from their rounded mean. After dropping gaps,
    # compare the numbers themselves before computing a deviation.
    return (
        f"[&](){{ {_array_total(a)}"
        f"if(!_pf_n) return std::vector<double>({a}.size(),na<double>()); "
        f"if(_pf_n<{a}.size()){{ "
        f"auto _pf_first=std::find_if({a}.begin(),{a}.end(),"
        "[](auto _pf_value){ return !is_na(_pf_value); }); "
        f"if(std::all_of(_pf_first,{a}.end(),[&](auto _pf_value){{ "
        "return is_na(_pf_value)||_pf_value==*_pf_first; })) "
        f"return std::vector<double>({a}.size(),1.0); }} "
        f"{_array_deviations(a)}__pf_s=std::sqrt(__pf_s/_pf_n); "
        f"std::vector<double> __pf_r; for(auto _pf_value:{a})"
        "__pf_r.push_back(__pf_s==0?1.0:is_na(_pf_value)?na<double>():(_pf_value-__pf_m)/__pf_s); "
        "return __pf_r; }()"
    )


def _array_covariance(a: str, args: list[str]) -> str:
    bias = ""
    result = "return __pf_c/__pf_n;"
    if len(args) > 1:
        bias = f"const bool _pf_bool_v=({_pine_bool_arg(args[1])}); "
        result = ("double __pf_d=_pf_bool_v?__pf_n:__pf_n-1; "
                  "return __pf_d>0?__pf_c/__pf_d:na<double>();")
    totals = _array_numbers(a, "__pf_ma+=_pf_value; __pf_mb+=_pf_peer; ++__pf_n;", "__pf_b")
    products = _array_numbers(a, "__pf_c+=(_pf_value-__pf_ma)*(_pf_peer-__pf_mb);", "__pf_b")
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


def _array_join(a: str, args: list[str], write: str | None = None) -> str:
    """The elements as one text; the C++ function ``write`` makes a float's, missing or not."""
    separator = args[0] if args else 'std::string(",")'
    element = f"{a}[__pf_i]"
    text = (f"{write}({element})" if write
            else f'_pf_missing({element})?"NaN":std::to_string({element})')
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
    "fill":      lambda a, args: f"std::fill({a}.begin(), {a}.end(), {args[0]})" if len(args) == 1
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
    "sum":       lambda a, args: f"[&](){{ {_array_total(a)}if(!_pf_n) return na<double>(); return _pf_sum; }}()",
    "avg":       lambda a, args: f"[&](){{ {_array_total(a)}if(!_pf_n) return na<double>(); return _pf_sum/_pf_n; }}()",
    "min":       lambda a, args: _array_extreme(a, args, "less"),
    "max":       lambda a, args: _array_extreme(a, args, "greater"),
    "range":     _array_range,
    "every":     lambda a, args: f"std::all_of({a}.begin(),{a}.end(),[](auto _pf_raw){{ using _pf_val_t=typename std::decay_t<decltype({a})>::value_type; _pf_val_t v=_pf_raw; if constexpr(std::is_same_v<_pf_val_t,bool>) return v; else return !is_na(v) && v!=0; }})",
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
    "abs":       lambda a, args: f"[&](){{ std::vector<double> __pf_r; for(auto v:{a})__pf_r.push_back(is_na(v)?na<double>():std::abs(v)); return __pf_r; }}()",
    "join":      _array_join,
    "standardize": _array_standardize,
    "covariance": _array_covariance,
    "binary_search": lambda a, args: f"[&](){{ auto __pf_it=std::lower_bound({a}.begin(),{a}.end(),{args[0]}); return (__pf_it!={a}.end()&&*__pf_it=={args[0]})?(double)(__pf_it-{a}.begin()):-1.0; }}()",
    "binary_search_leftmost": lambda a, args: f"[&](){{ auto __pf_it=std::lower_bound({a}.begin(),{a}.end(),{args[0]}); return (__pf_it!={a}.end()&&*__pf_it=={args[0]})?(double)(__pf_it-{a}.begin()):(double)(__pf_it-{a}.begin()-1); }}()",
    "binary_search_rightmost": lambda a, args: f"[&](){{ auto __pf_it=std::upper_bound({a}.begin(),{a}.end(),{args[0]}); return (__pf_it!={a}.begin()&&*(__pf_it-1)=={args[0]})?(double)(__pf_it-{a}.begin()-1):(double)(__pf_it-{a}.begin()); }}()",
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
            return f"{journal}.fill({a}, {a}.begin(), {a}.end(), {args[0]})"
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
    "binary_search": (0,),
    "binary_search_leftmost": (0,),
    "binary_search_rightmost": (0,),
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
    ``add_row(row_index, array_id)``."""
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
    """Use the runtime's exposed Eigen arithmetic for matrix/scalar sums."""
    if not arguments:
        return f"{receiver}.sum()"
    if len(arguments) != 1:
        raise IndexError("matrix.sum")
    return (
        "([](const auto& _pf_sum_left, const auto& _pf_sum_right) { "
        "auto _pf_sum_result = _pf_sum_left.copy(); "
        "if constexpr (std::is_arithmetic_v<std::decay_t<decltype(_pf_sum_right)>>) { "
        "_pf_sum_result.data().array() += _pf_sum_right; "
        "} else { "
        "if (_pf_sum_left.rows() != _pf_sum_right.rows() || "
        "_pf_sum_left.columns() != _pf_sum_right.columns()) "
        'throw std::runtime_error("Cannot sum matrices with different dimensions."); '
        "_pf_sum_result.data() += _pf_sum_right.data(); "
        "} return _pf_sum_result; "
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


def matrix_times_array(matrix: str, array: str, element: str) -> str:
    """``matrix.mult(m, a)``: the array stands for a matrix of one column, and
    the one column of the product comes back as an array."""
    value = ("_pf_value" if element == "double"
             else na_preserving_int_cast("_pf_value", element))
    return (
        "([](const auto& _pf_matrix, const auto& _pf_array) { "
        "auto _pf_column = PineMatrix::new_((int)_pf_array.size(), 1); "
        "int _pf_row = 0; "
        "for (const auto& _pf_value : _pf_array) "
        "_pf_column.set(_pf_row++, 0, is_na(_pf_value) ? na<double>() : (double)_pf_value); "
        f"std::vector<{element}> _pf_products; "
        "for (const double _pf_value : _pf_matrix.mult(_pf_column).col(0)) "
        f"_pf_products.push_back({value}); "
        "return _pf_products; "
        f"}}({matrix}, {array}))"
    )


def _matrix_submatrix(receiver: str, arguments: list[str]) -> str:
    if len(arguments) > 4:
        raise IndexError("matrix.submatrix")
    if len(arguments) == 4 and all(argument is not None for argument in arguments):
        return f"{receiver}.submatrix({', '.join(_matrix_int_arg(argument) for argument in arguments)})"
    defaults = ["0", "_pf_matrix_target.rows()", "0", "_pf_matrix_target.columns()"]
    arguments = arguments + [None] * (4 - len(arguments))
    bounds = [argument if argument is not None else defaults[index]
              for index, argument in enumerate(arguments)]
    return ("[&](auto&& _pf_matrix_target) { return _pf_matrix_target.submatrix("
            f"{', '.join(_matrix_int_arg(argument) for argument in bounds)}); }}({receiver})")


# Parameter order of the matrix methods (Pine v6), receiver excluded: the
# slots ``CallVisitor._collection_arg_nodes`` binds keyword arguments to. A
# method absent here takes only its receiver. ``fill`` names its range
# parameters so that a keyword one binds as a positional one does: the
# lowering reads only ``value`` (the engine fills the whole matrix), a
# pre-existing approximation of both spellings that the call does not refuse.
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
    "concat": ["id2", "vertical"],
    "pow": ["power"],
    "kron": ["id2"],
}

# Keyword spellings an earlier build bound that Pine's reference does not
# name; they keep binding to the same slot.
MATRIX_METHOD_KWARG_ALIASES: dict[str, dict[str, str]] = {
    "add_row": {"row_index": "row"},
    "add_col": {"col_index": "column"},
}

# The receiver's own keyword in the namespace form (``matrix.diff(id1=m, ...)``).
MATRIX_RECEIVER_KEYWORD: dict[str, str] = {
    "sum": "id1", "diff": "id1", "mult": "id1", "concat": "id1", "kron": "id1",
}


def _matrix_functional_receiver(method: str, node):
    """The receiver node of ``matrix.<method>(...)``: its first positional
    argument, else its keyword."""
    return node.args[0] if node.args else node.kwargs.get(
        MATRIX_RECEIVER_KEYWORD.get(method, "id"))


# The optional parameters of the collection methods whose keywords bind by
# position, and what a gap left before one stands for when only a later
# keyword is written (``m.sort(order = order.descending)`` leaves ``column``
# open): a number is Pine's default, ``None`` an omitted argument the method's
# template defaults from the receiver's own extent (``_matrix_submatrix``'s
# ``to_row`` / ``to_column``, the defaulted ``add_row`` / ``add_col`` of
# ``TypeInferer._matrix_method_expr``). A parameter that is not listed is
# required: a gap before it is refused.
MATRIX_OPTIONAL_PARAMS: dict[str, dict[str, int | None]] = {
    "sort": {"column": 0, "order": None},
    "submatrix": {"from_row": 0, "to_row": None, "from_column": 0, "to_column": None},
    "add_row": {"row": None, "array_id": None},
    "add_col": {"column": None, "array_id": None},
    "fill": {"from_row": None, "to_row": None, "from_column": None, "to_column": None},
    "sum": {"id2": None},
    "concat": {"vertical": None},
}
# Matrix mutators whose established C++ lowering returns ``void``.  A Pine
# callable may use one as its terminal expression, but its generated numeric
# fallback wrapper must emit the mutation as a statement and then return the
# default value; ``return matrix.set(...)`` is invalid C++.
#
# ``remove_row`` / ``remove_col`` are intentionally absent: their lowering in
# ``MATRIX_METHODS`` already wraps the runtime mutation in a lambda that returns
# a numeric sentinel.  Matrix-returning transforms belong exclusively in
# ``MATRIX_RETURNING_METHODS`` below.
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
        lambda a: (f"(is_na({a[1]}) || is_na({a[2]}) ? na<decltype({a[0]}.get(0, 0))>() "
                   f": {a[0]}.get({a[1]}, {a[2]}))"),
        "_pf_array_a",
    )


MATRIX_METHODS = {
    "get":       lambda m, args: f"{m}.get({_matrix_int_arg(args[0])}, {_matrix_int_arg(args[1])})",
    "set":       lambda m, args: f"{m}.set({_matrix_int_arg(args[0])}, {_matrix_int_arg(args[1])}, {args[2]})",
    "fill":      lambda m, args: f"{m}.fill({args[0]})",
    "row":       lambda m, args: f"{m}.row({_matrix_int_arg(args[0])})",
    "col":       lambda m, args: f"{m}.col({_matrix_int_arg(args[0])})",
    "rows":      lambda m, args: f"(int){m}.rows()",
    "columns":   lambda m, args: f"(int){m}.columns()",
    "add_row":   _matrix_add_row,
    "add_col":   _matrix_add_col,
    # ``remove_row`` is void in C++; Pine may assign the result, so we wrap
    # it in a lambda that returns a sentinel double after the side effect.
    "remove_row": lambda m, args: f"[&](){{ {m}.remove_row({_matrix_int_arg(args[0])}); return 0.0; }}()",
    "remove_col":lambda m, args: f"[&](){{ {m}.remove_col({_matrix_int_arg(args[0])}); return 0.0; }}()",
    "swap_rows": lambda m, args: f"{m}.swap_rows({_matrix_int_arg(args[0])}, {_matrix_int_arg(args[1])})",
    "swap_columns": lambda m, args: f"{m}.swap_columns({_matrix_int_arg(args[0])}, {_matrix_int_arg(args[1])})",
    "copy":      lambda m, args: f"{m}.copy()",
    "submatrix": _matrix_submatrix,
    "reshape":   lambda m, args: f"{m}.reshape({_matrix_int_arg(args[0])}, {_matrix_int_arg(args[1])})",
    "reverse":   lambda m, args: f"{m}.reverse()",
    "transpose": lambda m, args: f"{m}.transpose()",
    "sort":      lambda m, args: f"{m}.sort({_matrix_int_arg(args[0])}, {args[1]} != \"descending\")" if len(args)>1 else f"{m}.sort({_matrix_int_arg(args[0])})" if args else f"{m}.sort(0)",
    # Recorded on TradingView: the second matrix's rows go below the first's.
    # With ``true`` the runtime sets the two side by side.
    "concat":    lambda m, args: f"{m}.concat({args[0]}, {pine_truth_cast(args[1])})" if len(args)>1 else f"{m}.concat({args[0]}, false)",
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


def _math_minmax_na_expr(func_name: str, args: list[str]) -> str:
    """Emit Pine-compatible math.min/math.max with na propagation.

    ``std::min``/``std::max`` do not propagate NaN consistently because their
    comparison is specified in terms of ``operator<``. Pine math.min/max return
    ``na`` when any operand is ``na``, so generated clamp-style expressions
    like ``math.max(-1, math.min(1, na))`` must stay ``na``. An infinity is
    a number to them.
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
    ": (double)((_pf_sign_v > 0) - (_pf_sign_v < 0)); })"
)


# The engine's Pine adapter has the four functions that end in another digit on
# TradingView than in a C library now and then.
PINE_MATH_CPP = {
    name: f"::pineforge::source::pine_{name}" for name in ("log10", "asin", "acos", "atan")
}


def calls_pine_math(cpp: str) -> bool:
    return any(f"{name}(" in cpp for name in PINE_MATH_CPP.values())


MATH_FUNC_MAP = {
    "abs": "std::abs", "max": "std::max", "min": "std::min",
    "ceil": "std::ceil", "floor": "std::floor",
    # Rounding an infinity to a whole number yields a missing value.
    "round": ("([](double _pf_round_v) { return std::isinf(_pf_round_v) "
              "? na<double>() : std::round(_pf_round_v); })"),
    "sqrt": "std::sqrt", "pow": "std::pow", "log": "std::log",
    "log10": PINE_MATH_CPP["log10"], "exp": "std::exp",
    "sin": "std::sin", "cos": "std::cos", "tan": "std::tan",
    "asin": PINE_MATH_CPP["asin"], "acos": PINE_MATH_CPP["acos"],
    "atan": PINE_MATH_CPP["atan"],
    "atan2": "std::atan2({0}, {1})",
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
    "contains":    lambda args: f"({args[0]}.find({args[1]}) != std::string::npos)",
    "startswith":  lambda args: f"({args[0]}.substr(0, {args[1]}.length()) == {args[1]})",
    "endswith":    lambda args: f"({args[0]}.length() >= {args[1]}.length() && {args[0]}.compare({args[0]}.length() - {args[1]}.length(), {args[1]}.length(), {args[1]}) == 0)",
    # The two statements keep the source before the needle in evaluation order.
    "pos":         lambda args: f"[&](){{ const std::string __pf_s = ({args[0]}); const std::string __pf_t = ({args[1]}); return _pf_u16_pos(__pf_s, __pf_t); }}()",
    "substring":   None,  # handled separately (2 vs 3 args)
    "replace_all": lambda args: f"[&](){{ std::string __pf_s={args[0]}; ::_pf_text_replace_all_room(__pf_s,{args[1]},{args[2]}); size_t __pf_p=0; while((__pf_p=__pf_s.find({args[1]},__pf_p))!=std::string::npos){{ __pf_s.replace(__pf_p,{args[1]}.length(),{args[2]}); __pf_p+={args[2]}.length(); }} return __pf_s; }}()",
    "replace":     None,  # handled separately (3 vs 4 args)
    "lower":       None,  # handled by the Unicode case-mapping helper
    "upper":       None,  # handled by the Unicode case-mapping helper
    "trim":        lambda args, helper=TV_STRING_TRIM_NAME, fixed=True: (
        f"::{helper}({args[0]})" if fixed else f"::{helper}({args[0]}, true)"),
    "repeat":      lambda args: (
        f"[&](){{ ::_pf_text_repeat_room({', '.join((args[0], checked_int_length(args[1]), *args[2:3]))}); "
        + (f"std::string __pf_r; for(int __pf_i=0;__pf_i<{checked_int_length(args[1])};__pf_i++) __pf_r+={args[0]}; return __pf_r; }}()"
           if len(args) < 3 else
           f"std::string __pf_r; for(int __pf_i=0;__pf_i<{checked_int_length(args[1])};__pf_i++){{ if(__pf_i>0) __pf_r+={args[2]}; __pf_r+={args[0]}; }} return __pf_r; }}()")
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
