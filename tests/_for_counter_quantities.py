"""What the scripts of ``fixtures/for_counter_headers`` trade, worked out in Python.

``counted`` is the rule for the counter of a ``for`` loop (docs/reference/support-contracts.md). A
quantity below repeats the lines of its script with it, so it comes from the rule and from the script.
TradingView trades the same quantities. Its own are kept privately, and
``tests/test_e2e_for_counter_headers.py`` compares them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator


def counted(
    start: float,
    end: float | Callable[[float], float],
    step: float | Callable[[float], float] = 1,
) -> Iterator[float]:
    """The counter in each pass of ``for counter = start to end by step``.

    An end or a step that reads the counter is a function of it. The step is read once, with the
    counter at 0, and by the end that is read with it the loop goes up or down. Then the end is read
    again ahead of each pass. A pass is made while the counter is at most 1e-10 beyond the end. The
    counter is added up step by step, so it keeps the rounding of every sum.
    """
    end_at = end if callable(end) else lambda counter: end
    sign = 1 if start <= end_at(0) else -1
    stride = sign * (step(0) if callable(step) else step)
    counter = start
    while sign * (counter - end_at(counter)) <= 1e-10:
        yield counter
        counter += stride


def passes(start, end, step=1) -> int:
    return sum(1 for _ in counted(start, end, step))


def entry_bars(bars: int, first: int = 10, every: int = 7, held: int = 2) -> list[int]:
    """The bars of a chart on which a script buys, as far as the trade is closed on it, too.

    The script buys on the bar ``first`` and on each ``every``-th bar behind it, and it sells
    ``held`` bars later. An order is filled on the next bar.
    """
    return [bar for bar in range(bars)
            if bar >= first and (bar - first) % every == 0 and bar + held + 1 < bars]


# These buy on every eighth bar and sell on the next one.
EVERY_EIGHT_BARS = frozenset({
    "float_counter_large_step", "float_counter_small_step", "float_counter_large_step_short_end",
    "float_counter_mid_step_short_end", "fstep_a_param_start", "fstep_b_body_local_start",
    "fstep_c_array_bounds",
})


def _when(value: float, first: float, other: float) -> Callable[[float], float]:
    """``counter == value ? first : other`` in a header."""
    return lambda counter: first if counter == value else other


def _plus_one(start, end, step=1) -> float:
    """The sum of ``counter + 1``, which many of the scripts trade."""
    return sum(counter + 1 for counter in counted(start, end, step))


def _passes_with_an_end_that_the_body_lowers() -> int:
    limit, made = 3.0, 0
    for _ in counted(0, lambda counter: limit):
        limit -= 1.0
        made += 1
    return made


def _passes_with_a_step_that_the_body_raises() -> int:
    stride, made = 1, 0
    for _ in counted(0, 6, lambda counter: stride):
        stride += 1
        made += 1
    return made


# ``n / 2`` where the input ``n`` is 5.
HALF = 5 / 2

QUANTITIES: dict[str, float] = {
    # A variable keeps the fraction that is written into it, whatever its first value was.
    "reassign_int_hint": HALF,
    "reassign_plain_qty": HALF,
    "reassign_literal_qty": HALF,
    "callable_var_qty": HALF,
    "callable_local_qty": HALF,
    # A counter that starts at a fraction keeps it.
    "reassign_untyped": sum(counted(HALF, HALF + 2)),
    "reassign_typed": sum(counted(HALF, HALF + 2)),
    "helper_param": sum(counted(HALF, HALF + 2)),
    # The header reads the counter, over any other variable of its name.
    "end_reads_counter": _plus_one(0, _when(0, 1, 0)),
    "end_reads_counter_other": _plus_one(0, _when(0, 3, 1)),
    "step_reads_counter": _plus_one(0, 4, _when(0, 1, 2)),
    "end_reads_outer_value": _passes_with_an_end_that_the_body_lowers(),
    "step_reads_outer_int": _passes_with_a_step_that_the_body_raises(),
    "a1_shadow_end_outer_int": _plus_one(0, _when(0, 3, 1)),
    "a2_shadow_step_outer_int": _plus_one(0, 4, _when(0, 1, 2)),
    "a3_shadow_step_parameter": _plus_one(0, 4, _when(0, 1, 2)),
    "b1_end_counter_later_global": _plus_one(0, _when(0, 3, 1)),
    "sec1_end_counter_in_security": _plus_one(0, _when(0, 3, 1)),
    "z1_step_nonzero_start": _plus_one(2, 6, _when(2, 1, 2)),
    # A counter with a fraction, or one that goes by a fraction.
    "float_counter_float_step": passes(0.0, 1.0, 0.25),
    "float_counter_no_step": passes(0.0, 2.0),
    "float_counter_unit_step": _plus_one(0.0, 4.0, 1.0),
    "int_counter_float_end": _plus_one(0, 4.0, 1),
    # By the end at 0 the loop goes down (up), but at its start the end lies above (below) it.
    "first_end_read_start_two_down": 1.1 + _plus_one(2, _when(2, 3, 1)),
    "first_end_read_start_two_up": 1.1 + _plus_one(2, _when(2, 1, 3)),
    "float_counter_value": sum(counted(0.0, 1.0, 0.25)),
    "float_counter_tenth_step_to_one": passes(0.0, 1.0, 0.1),
    "float_counter_helper_value": sum(2 * x for x in counted(0.0, 1.0, 0.25)),
    # Three tenths add up to a little more than 0.3, and the last pass is made.
    "float_counter_tenth_step_to_three_tenths": passes(0.0, 0.3, 0.1),
    "float_counter_tenth_step_to_seven_tenths": passes(0.0, 0.7, 0.1),
    "float_counter_fifth_step_to_three_fifths": passes(0.0, 0.6, 0.2),
    "float_counter_end_between_steps": passes(0.0, 0.29, 0.1),
    "float_counter_three_tenths_step": passes(0.0, 0.9, 0.3),
    # These ends are short of the last value by more than 1e-10.
    "float_counter_end_short_by_ten_billionth": passes(0.0, 0.2999999999, 0.1),
    "float_counter_end_short_by_hundred_thousandth": passes(0.0, 0.29999, 0.1),
    "float_counter_end_short_by_thousandth": passes(0.0, 0.299, 0.1),
    "float_counter_nonzero_tenth_start": passes(0.1, 0.4, 0.1),
    "float_counter_descending_tenth_step": passes(1.0, 0.7, 0.1),
    "float_counter_approximate_third_step": passes(0.0, 1.0, 0.333333333333),
    # At this size the counter alone is off by more than 1e-10.
    "float_counter_large_magnitude": passes(1000000000.0, 1000000000.3, 0.1),
    "float_counter_large_step": 1 + passes(0.0, 2999999.0, 1000000.0) / 100,
    "float_counter_small_step": 1 + passes(0.0, 0.000003 - 0.000000000000000001, 0.000001) / 100,
    "float_counter_large_step_short_end": 1 + passes(0.0, 2999999.9999999, 1000000.0) / 100,
    "float_counter_mid_step_short_end": 1 + passes(0.0, 2999.9999999999, 1000.0) / 100,
    "fstep_a_param_start": 1 + passes(0.0, 1.0, 0.25) / 100,
    "fstep_b_body_local_start": 1 + sum(passes(0.25 * i, 1.0, 0.25) for i in counted(1, 2)) / 100,
    "fstep_c_array_bounds": 1 + passes(0.5, 1.5, 0.5) / 100,
    # A division keeps its fraction in a start and in an end.
    "division_start_no_step": 1 + sum(counted(5 / 2, 6)) / 100,
    "division_start_int_step": 1 + sum(counted(7 / 2, 9, 2)) / 100,
    "division_named_start": 1 + sum(counted(HALF, 6)) / 100,
    "division_end_only": 1 + sum(counted(0, 7 / 2)) / 100,
    "division_counter_value": [*counted(9 / 2, 5)][-1],
    "fractional_input": sum(counted(HALF, HALF + 2)),
    "fractional_descending": sum(counted(HALF, 0)),
    # An index loses its fraction.
    "fractional_array_index": sum(
        (10.0, 20.0, 30.0, 40.0, 50.0, 60.0)[int(i)] for i in counted(HALF, HALF + 2)),
    "counter_string": 1,
}

# The numerator of these changes from bar to bar.
BAR_QUANTITIES: dict[str, Callable[[int], float]] = {
    "reassign_series_qty": lambda bar: (5 if bar % 2 == 0 else 7) / 2,
    "fractional_series": lambda bar: sum(counted((5 + bar % 2) / 2, (5 + bar % 2) / 2 + 2)),
}

# ``counter_string`` buys once in each pass, under the counter's value with 18 places.
COUNTER_NAMES = [f"i={i:.18f}" for i in counted(HALF, HALF + 2)]
# The loop makes no pass, so its sum stays 0, and nothing is bought.
NO_ENTRIES = "first_end_read_start_two_zero_entries"
# The step is 0 or less where it is read, and the first bar stops the script.
STEP_STOPS = (
    "step_reads_counter_descending", "s1_step_neg_literal", "s2_step_zero_literal",
    "s3_step_neg_variable",
)
