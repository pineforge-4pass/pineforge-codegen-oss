"""TradingView's measured continuation rule for a counted loop's end."""

# TradingView's measured loop-end rule: a counter whose difference to the end is
# at most 1e-10 is still within the loop: 1.0 to 1e-10 by 0.25 reaches 0.0, and
# 1.0 to 1.0001e-10 by 0.25 doesn't. Also measured on TradingView at the 0.3 scale
# and at counter magnitudes of about 1, 1e3, 1e6 and 1e9; no magnitude-independent
# constant is claimed; not a constant TradingView publishes. A counter that holds
# whole numbers takes the same test, as measured: 0 to 1.15 * 100, whose end is
# 114.99999999999999, reaches 115, and 3 to 5e-11 reaches 0.
TV_FLOAT_STEP_END_CPP = "static constexpr double kTvFloatStepEnd = 1e-10;\n"


def for_continuation(end_cpp_type, var, end, step, down) -> str:
    if end_cpp_type == "double":
        return (
            f"({down} ? (({end} - {var}) <= ::kTvFloatStepEnd)"
            f" : (({var} - {end}) <= ::kTvFloatStepEnd))"
        )
    return f"({down} ? ({var} >= {end}) : ({var} <= {end}))"
