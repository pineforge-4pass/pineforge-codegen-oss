"""Pine timeframe conversion, shared by emission and timeframe inventories."""

import math

_SECOND_STEPS = (1, 5, 10, 15, 30)
_MINUTE = 60
_DAY = 86_400
_WEEK = 604_800
_MONTH = 2_628_003
_CAP = 31_536_000


def _from_seconds_rule(*, at_most, below, at_least, multiple_of, fixed, period):
    """TradingView 2026-11-28 and 2026-12-14: first matching period wins. A
    quotient of whole numbers keeps its fraction (2026-12-23): 86399.5 seconds
    are less than a day, and no whole number of weeks or months."""
    for step in _SECOND_STEPS:
        yield at_most(step), fixed(f"{step}S")
    yield below(_DAY), period(_MINUTE, "")
    yield at_least(_CAP), fixed("12M")
    yield multiple_of(_MONTH), period(_MONTH, "M")
    yield multiple_of(_WEEK), period(_WEEK, "W")
    yield None, period(_DAY, "D")


def timeframe_from_seconds(seconds: int | float) -> str:
    """Return the timeframe string for a present count of seconds."""
    rules = _from_seconds_rule(
        at_most=lambda limit: seconds <= limit,
        below=lambda limit: seconds < limit,
        at_least=lambda limit: seconds >= limit,
        multiple_of=lambda unit: seconds % unit == 0,
        fixed=lambda value: value,
        period=lambda unit, suffix: f"{math.ceil(seconds / unit)}{suffix}",
    )
    return next(result for condition, result in rules if condition is None or condition)


TIMEFRAME_FROM_SECONDS_NAME = "_pf_timeframe_from_seconds"
TIMEFRAME_FROM_SECONDS_MARKER = "/* __PINEFORGE_TIMEFRAME_FROM_SECONDS__ */"


def timeframe_from_seconds_cpp(name: str) -> str:
    """Emit the conversion for an argument computed in the strategy."""
    rules = _from_seconds_rule(
        at_most=lambda limit: f"_pf_seconds <= {limit}",
        below=lambda limit: f"_pf_seconds < {limit}",
        at_least=lambda limit: f"_pf_seconds >= {limit}",
        multiple_of=lambda unit: f"std::fmod(_pf_seconds, {unit}) == 0",
        fixed=lambda value: f'"{value}"',
        period=lambda unit, suffix: f'_pf_period({unit}, "{suffix}")',
    )
    branches = "\n".join(
        f"    if ({condition}) return {result};" if condition is not None
        else f"    return {result};"
        for condition, result in rules
    )
    return f"""static inline std::string {name}(double _pf_seconds) {{
    if (is_na(_pf_seconds)) return "0D";
    const auto _pf_period = [_pf_seconds](int _pf_unit, const char* _pf_suffix) {{
        return std::to_string((int64_t)std::ceil(_pf_seconds / _pf_unit)) + _pf_suffix;
    }};
{branches}
}}"""


TIMEFRAME_SECONDS_NAME = "_pf_timeframe_seconds"


def timeframe_seconds_cpp(name: str) -> str:
    """Emit ``timeframe.in_seconds()`` for a text that only the run knows. An empty
    one is the chart's own timeframe. One that is no timeframe stops the run, on
    TradingView in words of its own (recorded): ``time()`` has others."""
    return f"""static inline int {name}(const std::string& _pf_timeframe,
                                        const std::string& _pf_chart) {{
    if (::pineforge::internal::names_timeframe(_pf_timeframe))
        return ::pineforge::tf_to_seconds(_pf_timeframe.empty() ? _pf_chart : _pf_timeframe);
    throw ::pineforge::coded<std::runtime_error>(
        ::pineforge::RunFailureCode::pine_invalid_argument,
        {{{{"argument", "period"}}, {{"function", "timeframe.in_seconds"}},
          {{"rule", "unparseable"}}}},
        ::pineforge::run_error_bar_prefix() + "Invalid value of the 'period' argument ('"
            + _pf_timeframe + "') in the 'timeframe.in_seconds()' function.");
}}"""
