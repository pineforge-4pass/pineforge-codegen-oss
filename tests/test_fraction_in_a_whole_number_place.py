"""A place for whole numbers keeps the fraction that is written to it.

TradingView gives int / int the kind int, and the run keeps the fraction.
Recorded there with 5 / 2: an element of an ``array<int>``, of a ``map`` and of
a ``matrix<int>``, an ``int`` field and an ``int`` parameter hold 2.5, and the
sum of such an array counts the halves. The eigenvalues of a ``matrix<int>`` go
into an ``array<int>`` and keep theirs. Every other row follows from the same
rule: a whole number that is handed on keeps what it holds. ``n`` is 5 on every
bar and is no constant, and the sum of each row stands beside it. The end of a
loop is such a place, too, though its counter holds whole numbers.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_first_value_with_a_fraction import _observed

PLACES = {
    # Recorded. 5 / 2 + 5 / 2, a variable's and a constant's
    "an_element_of_an_array": ("""
        sizes = array.new<int>()
        sizes.push(n / 2)
        sizes.push(5 / 2)
        observed = sizes.get(0) + sizes.get(1)
    """, 5),
    # Recorded. Three times 5 / 2
    "the_first_value_of_an_array": ("""
        sizes = array.new<int>(3, n / 2)
        observed = sizes.sum()
    """, 7.5),
    # Recorded. The written type decides, not the values: 5 / 2
    "an_array_made_of_its_values": ("""
        array<int> sizes = array.from(n / 2, 1)
        observed = sizes.get(0)
    """, 2.5),
    # The same in an object
    "an_array_in_an_object": ("""
        type Plan
            array<int> sizes
        plan = Plan.new(array.from(n / 2, 1))
        observed = plan.sizes.get(0)
    """, 2.5),
    # Recorded. 5 / 2
    "a_value_of_a_map": ("""
        sizes = map.new<string, int>()
        sizes.put("a", n / 2)
        observed = sizes.get("a")
    """, 2.5),
    # Recorded. 5 / 2
    "an_element_of_a_matrix": ("""
        sizes = matrix.new<int>(1, 1, n / 2)
        observed = sizes.get(0, 0)
    """, 2.5),
    # Recorded: str.tostring(values.get(0)) is -0.1622776602, 3 - sqrt(10)
    "an_eigenvalue_of_whole_numbers": ("""
        grid = matrix.new<int>(2, 2, 1)
        grid.set(0, 1, 2)
        grid.set(1, 0, 3)
        grid.set(1, 1, n)
        array<int> values = matrix.eigenvalues(grid)
        observed = str.tostring(values.get(0)) == "-0.1622776602" ? 1 : 0
    """, 1),
    # Recorded. 5 / 2
    "a_field_of_a_new_object": ("""
        type Plan
            int size
        plan = Plan.new(n / 2)
        observed = plan.size
    """, 2.5),
    # 5 / 2
    "a_field_divided_in_place": ("""
        type Plan
            int size
        plan = Plan.new(n)
        plan.size /= 2
        observed = plan.size
    """, 2.5),
    # Recorded for the parameter alone. 5 / 2 * 2
    "a_parameter_for_an_int": ("""
        twice(int k) => k * 2
        half = n / 2
        observed = twice(half)
    """, 5),
    # The value in front of a method's dot goes to its first parameter: 5 / 2
    "the_receiver_of_a_method": ("""
        method keep(int k) => k
        int half = n
        half /= 2
        observed = half.keep()
    """, 2.5),
    # The same in a function, whose call tells the type of that value: 5 / 2
    "the_receiver_of_a_method_in_a_function": ("""
        method keep(int k) => k
        kept(v) => v.keep()
        int half = n
        half /= 2
        observed = kept(half)
    """, 2.5),
    # A function hands on what nz gives: 5 / 2
    "a_value_through_nz": ("""
        half() => nz(n / 2)
        observed = half()
    """, 2.5),
    # On the second bar the parameter still holds the first bar's 5 / 2.
    "a_parameters_previous_value": ("""
        previous(int seed) => seed[1]
        observed = previous(n / 2)
    """, 2.5),
    # A copy has the same previous value: 5 / 2, so nz does not replace it.
    "the_previous_value_of_a_copy": ("""
        previous(int seed) =>
            int kept = seed
            nz(kept[1])
        observed = previous(n / 2)
    """, 2.5),
    # The requested function receives 5 / 2. The larger of 1 and 2.5 is 2.5.
    "a_function_in_a_request": ("""
        measure(int seed) => math.max(1, seed)
        value = request.security(syminfo.tickerid, timeframe.period, measure(n / 2))
        observed = value
    """, 2.5),
    # Both choices give 5 / 2. abs(-2.5) * 2 + 2.5 + 1 is 8.5, with remainder 0.5.
    "arithmetic_on_either_choice": ("""
        measure(int seed) =>
            part = seed > 0 ? seed : 0
            other = seed < 0 ? 0 : seed
            (math.abs(-part) * 2 + other + 1) % 2
        observed = measure(n / 2)
    """, 0.5),
    # The last iteration takes the else arm and the switch returns 5 / 2.
    "the_last_value_of_a_loop": ("""
        measure(int seed) =>
            for i = 0 to 1
                if i == 0
                    0
                else
                    switch
                        seed > 0 => seed
                        => 0
        observed = measure(n / 2)
    """, 2.5),
    # The mean of 5 and 0 is 2.5. The latest matching bar is the current one.
    "a_mean_passed_on_by_its_source": ("""
        measure(int seed) => fixnan(seed)
        parts = array.from(n, 0)
        held = measure(parts.avg())
        observed = ta.valuewhen(n > 0, held, 0)
    """, 2.5),
    # Recorded: 7 / 2 + 1, the same through math.abs(), and 5 / 2 + 1
    "a_quotient_given_to_a_parameter": ("""
        add(int k) => k + 1
        first = n + 2
        observed = add(first / 2) + add(math.abs(first / 2)) + add(5 / 2)
    """, 12.5),
    # 5 / 2, held by a variable and handed to another one
    "a_copy_of_half_a_field": ("""
        type Plan
            int size
        plan = Plan.new(n)
        half = plan.size / 2
        copied = half
        observed = copied
    """, 2.5),
    # The method gives 5. The sign and the copy keep the half in -(5 / 2).
    "a_copy_of_half_a_methods_result": ("""
        type Plan
            int size
        method count(Plan plan) => plan.size
        plan = Plan.new(n)
        half = -(plan.count() / 2)
        copied = half
        observed = copied
    """, -2.5),
    # 5 / 2
    "an_element_divided_in_a_variable": ("""
        type Plan
            array<int> sizes
        plan = Plan.new(array.from(n))
        size = plan.sizes.get(0)
        size /= 2
        observed = size
    """, 2.5),
    # 5 / 2
    "what_fixnan_goes_back_to": ("""
        observed = fixnan(n / 2)
    """, 2.5),
    # 5 / 2 + 1
    "a_part_of_a_tuple": ("""
        half = n / 2
        pair() => [half, 1]
        [part, one] = pair()
        observed = part + one
    """, 3.5),
    # 5 / 2 + 1
    "a_functions_value_as_a_part": ("""
        quotient() => n / 2
        pair() => [quotient(), 1]
        [part, one] = pair()
        observed = part + one
    """, 3.5),
    # 5 / 2 + 1
    "a_part_of_a_chosen_tuple": ("""
        [part, one] = if n > 3
            [n / 2, 1]
        else
            [3, 1]
        copied = part
        observed = copied + one
    """, 3.5),
    # 2.5 + 3.5 + 4.5, as recorded for a loop that starts at a parameter
    "a_loop_that_starts_at_a_field": ("""
        type Plan
            int size
        plan = Plan.new(n / 2)
        observed = 0.0
        for i = plan.size to plan.size + 2
            observed += i
    """, 10.5),
    # Recorded for both: 4 / 2 down to 0.5 counts 2 and 1. Two passes and two more
    "the_end_of_a_loop": ("""
        simple int given = 2
        const int written = 2
        observed = 0
        for i = 4 / given to 0.5
            observed += 1
        for i = 4 / written to 0.5
            observed += 1
    """, 4),
    # 4, 3, 2 and 1, then -4, -3, -2 and -1: 4 * 10 + 4
    "the_end_of_a_loop_in_both_directions": ("""
        down = 0
        for i = 4 to 0.5
            down += 1
        up = 0
        for i = -4 to -0.5
            up += 1
        observed = down * 10 + up
    """, 44),
    # 1.15 * 100 is 114.99999999999999, and 115 lies past it by less than 1e-10.
    # expectation corrected: 115 -> 116, because TradingView counts to 115
    "an_end_a_hair_below_a_whole_number": ("""
        observed = 0
        for i = 0 to 1.15 * 100
            observed += 1
    """, 116),
    # Recorded on TradingView: 3, 2, 1 and 0
    "an_end_a_hair_above_a_whole_number": ("""
        observed = 0
        for i = 3 to 5e-11
            observed += 1
    """, 4),
    # The end is 2.5 at 3, 2 at 2 and 1.5 at 1, where the loop stops: 3 and 2.
    # A loop that moves its end is left out unless something shows what it makes.
    "an_end_that_reads_its_counter": ("""
        observed = 0
        for i = 3 to i / 2 + 1
            observed += 1
        plot(observed)
    """, 2),
    # The first end, read with the counter at 0, gives the direction. A missing one
    # lies below the start, as in version 1.16.0: down over 3, 2 and 1.
    "a_first_end_that_is_missing": ("""
        observed = 0
        for i = 3 to (i == 0 ? na : 1)
            observed += 1
        plot(observed)
    """, 3),
    # The same two loops: 2 * 10 + 2
    "the_end_of_a_loop_in_a_request": ("""
        passes() =>
            plain = 0
            for i = 4 / 2 to 0.5
                plain += 1
            reading = 0
            for i = 3 to i / 2 + 1
                reading += 1
            plain * 10 + reading
        value = request.security(syminfo.tickerid, timeframe.period, passes())
        observed = value
    """, 22),
    # int() alone cuts: the second element is 2
    "an_int_beside_it": ("""
        sizes = array.new<int>()
        sizes.push(n / 2)
        sizes.push(int(n / 2))
        observed = sizes.get(1)
    """, 2),
}


# Each of these functions gives a float, which is no whole number with a fraction,
# so a list made of two of them holds floats. The bars close at 10.
FLOATS = {
    # 10 - 7.5
    "parameters_with_a_type": ("""
        less(float a, float b) => a - b
        x = less(close, 7.5)
        observed = array.from(x, x).max()
    """, 2.5),
    # (10 + 5) / 2
    "parameters_without_a_type": ("""
        middle(a, b) => (a + b) / 2
        x = middle(close, 5.0)
        observed = array.from(x, x).max()
    """, 7.5),
    # (10 + 5) / 2
    "fields_that_a_function_reads": ("""
        type Zone
            float top
            float bottom
        middle(Zone area) => (area.top + area.bottom) / 2
        zone = Zone.new(close, 5.0)
        x = middle(zone)
        observed = array.from(x, x).max()
    """, 7.5),
    # (10 - 5) / 2
    "half_of_what_a_method_gives": ("""
        type Zone
            float top
            float bottom
        method height(Zone area) => area.top - area.bottom
        zone = Zone.new(close, 5.0)
        x = zone.height() / 2
        observed = array.from(x, x).max()
    """, 2.5),
}


@pytest.mark.parametrize("name", tuple(PLACES))
def test_a_place_for_whole_numbers_keeps_a_fraction(name):
    body, expected = PLACES[name]
    assert _observed(body, name) == expected


@pytest.mark.parametrize("name", tuple(FLOATS))
def test_a_float_from_a_function_is_no_whole_number(name):
    body, expected = FLOATS[name]
    assert _observed(body, name) == expected


def test_only_a_quotient_with_a_possible_fraction_needs_a_wider_history():
    # 6 / 2 is exactly 3. The other input can be odd, so its half needs a double.
    cpp = transpile(
        '//@version=6\nstrategy("Previous halves")\n'
        'previous(int exact, int varying) => exact[1] + varying[1]\n'
        'plot(previous(6 / 2, bar_index / 2))\n')
    assert "const Series<int64_t>& exact, const Series<double>& varying" in cpp


def test_the_arrays_of_a_lower_timeframe_keep_a_fraction():
    # The bar closes at 5: 5 / 2 and 1.
    cpp = transpile(
        '//@version=6\nstrategy("Parts of a lower timeframe")\n'
        '[halves, ones] = request.security_lower_tf(syminfo.tickerid, "1", [int(close) / 2, 1])\n'
        "plot(halves.size() + ones.size())\n")
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    strategy.configure_security_evaluators();
    const pineforge::Bar bar{4.0, 5.0, 4.0, 5.0, 1.0, 1704067200000LL};
    strategy.evaluate_security(0, bar, true);
    std::cout << std::get<0>(strategy._req_sec_lower_tf_0).back() << ' '
              << std::get<1>(strategy._req_sec_lower_tf_0).back();
}
"""
    assert run_emitted_tu(
        cpp, driver, opt="-O2", label="parts of a lower timeframe").split() == ["2.5", "1"]
