"""What becomes of loops that never end, and finite/scope controls."""

import re
from pathlib import Path
from textwrap import dedent


FIXTURES = Path(__file__).parent / "fixtures" / "endless_for"
BASELINE = FIXTURES / "prior_cpp_baseline.json"
# Nobody reads what these loops make. They are left out, and the script trades as if it had none.
OMITTED_RUNS = (
    "dead_counter_with_break", "dead_counter", "dead_counter_plus_one", "dead_nonzero_start", "dead_chain",
)
# The loop stands in a function that the chart never runs.
FUNCTION_RUNS = ("uncalled_function_loop", "function_called_in_dead_branch")
RUNS = (*OMITTED_RUNS, *FUNCTION_RUNS)
# Something reads the result, if only on one bar or in a branch never taken: the first bar stops the script.
STOPS = (
    "live_counter", "live_counter_plus_one", "live_nonzero_start", "live_single_bar_read",
    "live_untaken_branch_read",
)
# ``for i = 0 to n`` with ``n += 1`` in its body, first unread, then read.
MOVING_END_RUNS = (
    "moving_end_unread", "moving_end_one_variable", "moving_end_chain", "moving_end_dropped_call",
    "moving_end_call_in_update", "moving_end_array",
)
MOVING_END_STOPS = ("moving_end_hidden_plot", "moving_end_order_comment")


def source(body, tail="plot(acc)\n"):
    return (
        '//@version=6\nstrategy("Loop bounds", currency=currency.NONE)\n'
        + dedent(body).lstrip() + tail
    )


LIVE_REACHABILITY_CONTROLS = {
    "chain_to_order": source("""
        float acc = 0.0
        for walkIndex = 0 to walkIndex
            acc += 1
        float chained = acc + 1
    """, 'strategy.entry("L", strategy.long, qty=chained)\n'),
    "condition_to_order": source("""
        float acc = 0.0
        for walkIndex = 0 to walkIndex
            acc += 1
        float chained = acc + 1
        if chained > 0
            strategy.entry("L", strategy.long, qty=1)
    """, ""),
}


CONTROLS = {
    "fixed_end": source("""
        float acc = 0.0
        for walkIndex = 0 to 10
            acc += 1
    """),
    "changing_ternary": source("""
        float acc = 0.0
        for walkIndex = 0 to (walkIndex == 0 ? 3 : 1)
            acc += walkIndex + 1
    """),
    "slope_below_one": source("""
        float acc = 0.0
        for walkIndex = 0 to walkIndex / 2 + 5
            acc += 1
    """),
    "first_read_disagreement": source("""
        float acc = 0.0
        for walkIndex = -20 to walkIndex - 5
            acc += 1
    """),
    "reachable_break": source("""
        float acc = 0.0
        for walkIndex = 0 to walkIndex
            acc += 1
            if acc > 1000
                break
    """),
    "function": source("""
        measure() =>
            float subtotal = 0.0
            for walkIndex = 0 to walkIndex
                subtotal += 1
            subtotal
        float acc = measure()
    """),
    "method": source("""
        method measure(float sampleValue) =>
            float subtotal = sampleValue
            for walkIndex = 0 to walkIndex
                subtotal += 1
            subtotal
        float initialValue = 0.0
        float acc = initialValue.measure()
    """),
    "security_helper": source("""
        measure() =>
            float subtotal = 0.0
            for walkIndex = 0 to walkIndex
                subtotal += 1
            subtotal
        float acc = request.security(syminfo.tickerid, timeframe.period, measure())
    """),
    "variable_coefficient": source("""
        slope = input.float(1.0)
        float acc = 0.0
        for walkIndex = 0 to slope * walkIndex
            acc += 1
    """),
    "variable_start": source("""
        first = input.int(0)
        float acc = 0.0
        for walkIndex = first to walkIndex
            acc += 1
    """),
    "variable_step": source("""
        stride = input.int(1)
        float acc = 0.0
        for walkIndex = 0 to walkIndex by stride
            acc += 1
    """),
    "nonpositive_step": source("""
        float acc = 0.0
        for walkIndex = 0 to walkIndex by 0
            acc += 1
    """),
    "runtime_error": source("""
        float acc = 0.0
        for walkIndex = 0 to walkIndex
            runtime.error("Stopped by the body")
            acc += 1
    """),
}
# expectation corrected: 32 bits -> 64 for these, because an end that is the counter itself bounds
# no loop. One by ones from near zero keeps its 32: no run makes that many passes.
COUNTED_IN_64_BITS = {"variable_start", "variable_step", "nonpositive_step"}


LATER_LOOP_TARGETS = {
    "later_finite_loop_live": "acc",
    "later_finite_loop_dead": "unusedTotal",
}
LATER_LOOP_SOURCES = {
    name: source(
        "float acc = 0.0\n"
        "float unusedTotal = 0.0\n"
        "for counterValue = 0 to counterValue\n"
        f"    {target} += 1\n"
        "for controlIndex = 0 to 10\n"
        "    acc += controlIndex\n",
    )
    for name, target in LATER_LOOP_TARGETS.items()
}

# Freeze the exact inputs shared by the comparison tests and baseline capture.
BASELINE_SOURCES = {
    **{
        name: (FIXTURES / f"{name}.pine").read_text(encoding="utf-8")
        for name in FUNCTION_RUNS
    },
    **CONTROLS,
    **LATER_LOOP_SOURCES,
}

# Keep the whole later loop, including its saved bounds, step and indentation.
LATER_FINITE_LOOP = re.compile(
    r"^(?P<indent>[ \t]*)int _for_start_1 = [^\n]*;\n"
    r".*?^(?P=indent)for \(int controlIndex = [^\n]*\) \{\n"
    r"[ \t]+acc \+= controlIndex;\n"
    r"(?P=indent)\}\n",
    re.MULTILINE | re.DOTALL,
)
