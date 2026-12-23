"""A place for whole numbers keeps the fraction that is written to it.

TradingView gives int / int the kind int, and the run keeps the fraction.
Recorded there with 5 / 2: an element of an ``array<int>``, of a ``map`` and of
a ``matrix<int>``, an ``int`` field and an ``int`` parameter hold 2.5, and the
sum of such an array counts the halves. Every other row follows from the same
rule: a whole number that is handed on keeps what it holds. ``n`` is 5 on every
bar and is no constant, and the sum of each row stands beside it.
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
    # int() alone cuts: the second element is 2
    "an_int_beside_it": ("""
        sizes = array.new<int>()
        sizes.push(n / 2)
        sizes.push(int(n / 2))
        observed = sizes.get(1)
    """, 2),
}


@pytest.mark.parametrize("name", tuple(PLACES))
def test_a_place_for_whole_numbers_keeps_a_fraction(name):
    body, expected = PLACES[name]
    assert _observed(body, name) == expected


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
