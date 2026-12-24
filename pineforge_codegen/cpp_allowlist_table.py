"""The preprocessor lines the generated-C++ checker accepts (cpp_allowlist.py).

A new ``#include`` in ``codegen/emit_top.py`` or ``codegen/map_keys.py``, a new
``#define`` in ``codegen/emit_top.py`` or ``codegen/run_stops.py`` and a new
``#error`` in ``codegen/emit_top.py`` must be added here too:
``tests/test_cpp_allowlist.py`` compares these tables with those files.
"""

INCLUDE_NAMES: tuple[str, ...] = (
    "algorithm",
    "array",
    "charconv",
    "chrono",
    "cmath",
    "cstdint",
    "cstdlib",
    "deque",
    "exception",
    "functional",
    "iomanip",
    "limits",
    "locale",
    "memory",
    "mutex",
    "numeric",
    "optional",
    "pineforge/checked_settings.hpp",
    "pineforge/color.hpp",
    "pineforge/drawing.hpp",
    "pineforge/generic_matrix.hpp",
    "pineforge/log.hpp",
    "pineforge/map.hpp",
    "pineforge/math.hpp",
    "pineforge/matrix.hpp",
    "pineforge/na.hpp",
    "pineforge/run_failure.hpp",
    "pineforge/series.hpp",
    "pineforge/session_time.hpp",
    "pineforge/source/pine_math.hpp",
    "pineforge/source/pine_policy_support.hpp",
    "pineforge/source/pine_strategy_host.hpp",
    "pineforge/source/pine_ta_cci.hpp",
    "pineforge/source/pine_ta_flat_range.hpp",
    "pineforge/source/pine_ta_length.hpp",
    "pineforge/source/pine_ta_series_ma.hpp",
    "pineforge/source/pine_ta_series_osc.hpp",
    "pineforge/source/pine_ta_series_stats.hpp",
    "pineforge/str_utils.hpp",
    "pineforge/ta.hpp",
    "regex",
    "sstream",
    "stdexcept",
    "string",
    "system_error",
    "tuple",
    "type_traits",
    "unordered_map",
    "utility",
    "vector",
)

DEFINE_LINES: tuple[str, ...] = (
    '#define PF_PINE_TIME_SESSION_DAY_ARGS(tz, sess) , tz, sess',
    '#define PF_VWAP_SESSION_ANCHOR_ARGS(tz, sess) , tz, sess',
    '#define _PF_ARRAY_STOP(reason, method, english) ::pineforge::pine_array_stop(reason, method, std::string(english).c_str())',
    '#define _PF_COLLECTION_STOP(reason, object, english) ::pineforge::pine_collection_stop(object, reason, english)',
    '#define _PF_ENGINE_INVARIANT(english, legacy_type) ::pineforge::pine_engine_invariant(english)',
    '#define _PF_INVARIANT_AT(container, index) _pf_invariant_at(container, index)',
    '#define _PF_LIMIT_STOP(limit, max, english) ::pineforge::pine_limit_stop(limit, max, english)',
    '#define _PF_LIST_MOST this->pineforge::source::PineStrategyHost::array_elements_limit()',
    '#define _PF_LIST_ROOM(...) ::_PFListRoom(__VA_ARGS__, _PF_LIST_MOST) =',
    '#define _PF_NA_STOP(object, english) ::pineforge::pine_na_stop(object, english)',
    '#define _PF_NO_DATA_STOP(function, call, line, english) ::pineforge::pine_no_data_stop(function, call, line, english)',
    '#define _PF_OTHER_SYMBOL_STOP(function, symbol, call, line, english) ::pineforge::pine_other_symbol_stop(function, symbol, call, line, english)',
    '#define _PF_SETTING_FAILURE(strategy, entrypoint, message, reason) (strategy)->_pf_record_setting_failure(entrypoint, message, [] { return reason ? ::pineforge::RunFailureInfo(::pineforge::RunFailureCode::setting_rejected, {{"entrypoint", entrypoint}, {"reason", reason}}) : ::pineforge::RunFailureInfo(::pineforge::RunFailureCode::setting_rejected, {{"entrypoint", entrypoint}}); })',
    '#define _PF_STRING_STOP(reason, english) ::pineforge::pine_string_stop(reason, english)',
    '#define _PF_TIMEZONE_STOP(function, zone, english) ::pineforge::pine_timezone_stop(function, zone, english)',
    '#define _PF_UNSUPPORTED_STOP(reason, line, english) ::pineforge::pine_unsupported_stop(reason, line, english)',
)

ERROR_LINES: tuple[str, ...] = (
    '#error "compile this file with the pineforge-engine of the same release as the pineforge-codegen that wrote it"',
)
