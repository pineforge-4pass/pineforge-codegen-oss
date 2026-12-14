"""Pine counted loops include the end in either direction."""


def for_continuation(counter_cpp_type, var, end, down) -> str:
    if counter_cpp_type == "double":
        # TradingView stops on an undefined distance, including inf - inf.
        return (
            f"!std::isnan({var} - {end}) && "
            f"({down} ? ::_pf_float_ge({var}, {end})"
            f" : ::_pf_float_le({var}, {end}))"
        )
    return f"({down} ? ({var} >= {end}) : ({var} <= {end}))"
