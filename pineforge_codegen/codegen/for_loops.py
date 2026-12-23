"""TradingView's measured continuation rule for floating counted loops."""

# TradingView's measured loop-end rule: a counter whose difference to the end is
# at most 1e-10 is still within the loop: 1.0 to 1e-10 by 0.25 reaches 0.0, and
# 1.0 to 1.0001e-10 by 0.25 doesn't. Also measured on TradingView at the 0.3 scale
# and at counter magnitudes of about 1, 1e3, 1e6 and 1e9; no magnitude-independent
# constant is claimed; not a constant TradingView publishes. It belongs to float
# counters. One that holds whole numbers is compared plainly with its end, which
# keeps its fraction: 4 / 2 to 0.5 counts 2 and 1, as measured.
TV_FLOAT_STEP_END_CPP = "static constexpr double kTvFloatStepEnd = 1e-10;\n"


def for_continuation(counter_cpp_type, var, end, step, down) -> str:
    if counter_cpp_type == "double":
        return (
            f"({down} ? (({end} - {var}) <= ::kTvFloatStepEnd)"
            f" : (({var} - {end}) <= ::kTvFloatStepEnd))"
        )
    return f"({down} ? ({var} >= {end}) : ({var} <= {end}))"
