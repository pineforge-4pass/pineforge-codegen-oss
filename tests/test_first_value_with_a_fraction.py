"""The first value of a whole number counts as the writes after it do.

TradingView gives int / int the kind int, and the run keeps the fraction:
``n = 5`` with ``n /= 2``, ``int n = 5`` with it and ``n := n / 2`` are recorded
there, taken and 2.5. So is ``int x = matrix.avg(m)``: ``x + 1`` is 3.75 for a
mean of 2.75. ``n`` is 5 on every bar below and is no constant, and the sum of
each row stands beside it.
"""

from __future__ import annotations

from textwrap import dedent

import pytest

from pineforge_codegen import transpile
from tests import _compile as compile_env


DRIVER = r'''
#include <cassert>
#include <iostream>
int main() {
    Bar bars[] = {
        {10.0, 10.0, 10.0, 10.0, 1.0, 60000},
        {10.0, 10.0, 10.0, 10.0, 1.0, 120000},
    };
    GeneratedStrategy strategy;
    strategy.run(bars, 2, "1", "1");
    assert(strategy.last_error().empty());
    std::cout << strategy.observed;
}
'''


def _script(body: str) -> str:
    return (
        '//@version=6\nstrategy("First value", currency=currency.NONE)\n'
        'n = close > 0 ? 5 : 1\n'
        + dedent(body).lstrip()
    )


# A variable that starts with a quotient or a mean, and a copy of one.
FIRST_VALUES = {
    # 5 / 2
    "a_copy": ("""
        half = n / 2
        observed = half
    """, 2.5),
    # 5 / 2
    "a_persistent_one": ("""
        var int half = n / 2
        observed = half
    """, 2.5),
    # 5 / 2
    "a_functions_own": ("""
        measure() =>
            int half = n / 2
            half
        observed = measure()
    """, 2.5),
    # 5 / 2, the first of the two values
    "one_of_two_values": ("""
        half = n / 2
        observed = n > 3 ? half : 3
    """, 2.5),
    # 5 / 2 of the first bar, read on the second
    "the_bar_before": ("""
        half = n / 2
        observed = nz(half[1])
    """, 2.5),
    # 5 / 2: the 3 is never written
    "beside_a_whole_number_in_a_block": ("""
        half = n / 2
        if n < 3
            half := 3
        observed = half
    """, 2.5),
    # (5 + 2 + 2 + 2) / 4 + 1
    "the_mean_of_a_matrix": ("""
        counts = matrix.new<int>(2, 2, 2)
        matrix.set(counts, 0, 0, 5)
        int mean = matrix.avg(counts)
        observed = mean + 1
    """, 3.75),
    # 5 / 2, worked out for the requested bar
    "a_blocks_own_in_a_request": ("""
        chosen = if close > 0
            int half = n / 2
            half
        else
            0
        observed = request.security(syminfo.tickerid, timeframe.period, chosen)
    """, 2.5),
}

# A call goes by the type that is declared, whatever the variable holds.
CHECKED_AS_AN_INT = {
    # 2.5 + 2
    "a_function_for_an_int": ("""
        whole(int k) => math.floor(k)
        int s = n
        s /= 2
        observed = s + whole(s)
    """, 4.5),
    # 2.5 + 2
    "a_method_for_an_int": ("""
        method whole(int k) => math.floor(k)
        int s = n
        s /= 2
        observed = s + s.whole()
    """, 4.5),
    # 2.5 + 1
    "a_method_for_an_int_beside_one_for_a_float": ("""
        method kind(int k) => k > 0 ? 1.0 : 0.0
        method kind(float k) => k > 0 ? 2.0 : 0.0
        int s = n
        s /= 2
        observed = s + s.kind()
    """, 3.5),
    # 2.5 and the length of a list of 2: a length takes the whole number
    "a_method_for_an_int_that_gives_a_list": ("""
        method ones(int k) => array.new<int>(k, 1)
        measure() =>
            int half = n / 2
            row = half.ones()
            half + row.size()
        observed = measure()
    """, 4.5),
}


def _observed(body: str, name: str) -> float:
    # The helper owns the skip when the engine is not there.
    return float(compile_env.run_emitted_tu(
        transpile(_script(body)), DRIVER, opt="-O2", label=name,
    ))


@pytest.mark.parametrize("name", tuple(FIRST_VALUES))
def test_a_first_value_keeps_its_fraction(name):
    body, expected = FIRST_VALUES[name]
    assert _observed(body, name) == expected


@pytest.mark.parametrize("name", tuple(CHECKED_AS_AN_INT))
def test_a_variable_with_a_fraction_is_still_checked_as_an_int(name):
    body, expected = CHECKED_AS_AN_INT[name]
    assert _observed(body, name) == expected
