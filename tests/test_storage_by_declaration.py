"""A variable keeps what is written to it when another one has its name.

``int s = 5`` with ``s := s / 2`` holds 2.5: TradingView's recorded quantity of
that form (``reassign_int_hint`` in fixtures/for_counter_headers). The rows
below give the name to a second variable, beside the first or below it, or
write the quotient with another operator. ``n`` is 5 everywhere, and the sum of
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
        '//@version=6\nstrategy("One name twice", currency=currency.NONE)\n'
        'n = input.int(5, "Numerator")\n'
        + dedent(body).lstrip()
    )


# The quotient of one variable, beside another one of its name.
NAMESAKES = {
    # 2.5 + 5 * 2
    "a_function_has_the_name_too": ("""
        int s = n
        s := s / 2
        double_it(int x) =>
            int s = x
            s * 2
        observed = s + double_it(n)
    """, 12.5),
    # 5 + 2.5
    "a_function_divides_its_own": ("""
        int s = n
        measure() =>
            int s = n
            s := s / 2
            s
        observed = s + measure()
    """, 7.5),
    # 5 + 2.5, and the function's variable lives from bar to bar
    "a_function_divides_its_persistent_one": ("""
        int s = n
        measure(int seed) =>
            var int s = seed
            s := seed
            s := s / 2
            s
        observed = s + measure(n)
    """, 7.5),
    # 5 + 2.5
    "a_block_divides_its_own": ("""
        measure() =>
            int s = n
            float half = 0.0
            if n > 0
                int s = n
                s := s / 2
                half := s
            s + half
        observed = measure()
    """, 7.5),
    # 2.5 + 4
    "a_parameter_has_the_name_too": ("""
        int s = n
        s := s / 2
        same(int s) => s
        observed = s + same(4)
    """, 6.5),
    # 5 / 2 + 5 / 4
    "two_functions_divide_their_own": ("""
        half() =>
            int s = n
            s := s / 2
            s
        quarter() =>
            int s = n
            s := s / 4
            s
        observed = half() + quarter()
    """, 3.75),
}

# Every operator writes, not only ``:=``.
OPERATORS = {
    "divide": ("""
        int s = n
        s /= 2
        observed = s
    """, 2.5),
    "divide_in_a_function": ("""
        measure() =>
            int s = n
            s /= 2
            s
        observed = measure()
    """, 2.5),
    "divide_a_persistent_one": ("""
        var int s = n
        s := n
        s /= 2
        observed = s
    """, 2.5),
    # 5 + 2.5
    "add_a_quotient": ("""
        int s = n
        s += n / 2
        observed = s
    """, 7.5),
}

# Two variables whose written types differ. Each is stored and read as its own.
TYPED_PAIRS = {
    # 5 + 2.5
    "a_float_beside_the_scripts_int": ("""
        int s = n
        measure() =>
            var float s = 0.0
            s := n / 2
            s
        observed = s + measure()
    """, 7.5),
    # 5 + 1.5
    "a_missing_float_beside_the_scripts_int": ("""
        int s = n
        measure() =>
            var float s = 0.0
            s := na
            nz(s, 1.5)
        observed = s + measure()
    """, 6.5),
    # 0.5 + 4
    "a_missing_int_beside_the_scripts_float": ("""
        float s = 0.5
        measure() =>
            var int s = na
            float copy = s
            nz(copy, 4.0)
        observed = s + measure()
    """, 4.5),
    # 3 + 4
    "a_missing_int_beside_another_functions": ("""
        seed() =>
            var int s = 3
            s
        empty() =>
            var int s = na
            float copy = s
            nz(copy, 4.0)
        observed = seed() + empty()
    """, 7.0),
    # On the second bar: 4, the number of the object before, and the 2 signs of "5!"
    "a_text_with_a_past_beside_the_scripts_object": ("""
        type Reading
            float number
        Reading s = Reading.new(bar_index + 4.0)
        measure() =>
            var string s = "5"
            s += "!"
            str.length(s[1])
        observed = measure() + (na(s[1]) ? 0.0 : (s[1]).number)
    """, 6.0),
    # On the second bar: 5 of the script's, 2.5 and 2.5 of the function's
    "a_float_history_beside_the_scripts_int": ("""
        int s = n
        measure() =>
            var float s = 0.0
            s := n / 2
            nz(s[1]) + s
        observed = nz(s[1]) + measure()
    """, 10.0),
    # On the second bar: 4, the number of the object before, and the 2 signs of "5!"
    "an_object_with_a_past_beside_the_scripts_text": ("""
        type Reading
            float number
        before(Reading s) => na(s[1]) ? 0.0 : (s[1]).number
        string s = str.tostring(n)
        observed = before(Reading.new(bar_index + 4.0)) + str.length(s[1] + "!")
    """, 6.0),
    # 5 + 2.5
    "a_float_in_the_next_block": ("""
        float observed = 0.0
        if n > 0
            var int s = n
            observed += s
        if n > 1
            var float s = 0.0
            s := n / 2
            observed += s
    """, 7.5),
    # 1.5 / 2: the block's whole number is gone after the block
    "a_float_after_a_block_with_an_int": ("""
        measure() =>
            float s = 1.5
            if n > 0
                int s = 3
                s := s + 1
            s := s / 2
            s
        observed = measure()
    """, 0.75),
    # 1.5 + 3
    "a_float_in_a_tuple_after_a_block_with_an_int": ("""
        pair(bool on) =>
            float s = 1.5
            float extra = 0.0
            if on
                int s = 3
                extra := s
            [s, extra]
        [first, second] = pair(n > 0)
        observed = first + second
    """, 4.5),
}

# One variable below another of its name. The inner one has a value of its own,
# and the outer one still has its value after the inner one's block.
NESTED_PAIRS = {
    # 10, and one more on each of the two bars
    "a_persistent_one_below_a_parameter": ("""
        keep(int s) =>
            float kept = 0.0
            if s > 0
                var int s = 10
                s += 1
                kept := s
            kept
        observed = keep(n)
    """, 12.0),
    # 1 + 12
    "a_persistent_one_below_the_functions_own": ("""
        keep() =>
            int s = 1
            float kept = 0.0
            if n > 0
                var int s = 10
                s += 1
                kept := s
            s + kept
        observed = keep()
    """, 13.0),
    # 10, and one more on each of two turns on each of the two bars
    "a_persistent_one_below_a_loops_counter": ("""
        walk() =>
            float total = 0.0
            for s = 1 to 2
                if n > 0
                    var int s = 10
                    s += 1
                    total := s
            total
        observed = walk()
    """, 14.0),
    # 10 + 10, as on TradingView: the counter goes on by itself
    "a_number_with_the_name_of_its_loops_counter": ("""
        float observed = 0.0
        for s = 1 to 2
            float s = 10.0
            observed += s
    """, 20.0),
    # 12 + 3
    "a_persistent_one_below_a_blocks_own": ("""
        float observed = 0.0
        if n > 0
            float s = 3.0
            if n > 1
                var float s = 10.0
                s += 1
                observed := s
            observed += s
    """, 15.0),
    # 3: the 50 belongs to the inner one
    "a_number_below_a_persistent_one": ("""
        float observed = 0.0
        if n > 0
            var float s = 3.0
            if n > 1
                float s = n * 10.0
                observed := s
            observed := s
    """, 3.0),
    # 3 + 4
    "a_number_below_an_element_of_a_tuple": ("""
        pair() => [3.0, 4.0]
        float observed = 0.0
        if n > 0
            [s, other] = pair()
            if n > 1
                float s = 50.0
                observed := s
            observed := s + other
    """, 7.0),
    # The copy has the type of the inner one, not the parameter's
    "a_float_below_a_parameter_with_an_int": ("""
        keep(int s) =>
            float half = 0.0
            if s > 0
                float s = 1.5
                copy = s
                half := copy
            half
        observed = keep(n)
    """, 1.5),
    # The line is drawn at 1 + 1, and the parameter is 1
    "a_line_below_a_parameter": ("""
        keep(float level) =>
            float seen = 0.0
            if level > 0
                var line level = line.new(bar_index, level + 1, bar_index + 1, level + 1)
                seen := line.get_y1(level)
            seen + level
        observed = keep(1.0)
    """, 3.0),
    # 4 + 3
    "a_line_below_a_number": ("""
        float observed = 0.0
        if n > 0
            float s = 3.0
            if n > 1
                var line s = na
                if na(s)
                    s := line.new(bar_index, 4.0, bar_index + 1, 4.0)
                observed := line.get_y1(s)
            observed += s
    """, 7.0),
    # 2.5 + 1
    "a_number_below_a_line": ("""
        keep() =>
            var line s = line.new(bar_index, 1.0, bar_index + 1, 1.0)
            float half = 0.0
            if n > 0
                float s = 2.5
                half := s
            half + line.get_y1(s)
        observed = keep()
    """, 3.5),
    # 2.5 + 2.5 * 2: the inner one's value reads the outer one, as in
    # fixtures/lexical_scope/name_resolution/accept_initializer_outer.pine
    "a_value_that_reads_the_outer_one": ("""
        float s = n / 2
        measure() =>
            float s = s * 2
            s
        observed = s + measure()
    """, 7.5),
}

# A block, or an arm of a choice, gives the name to a variable of another type.
# Behind it the name is the variable further out again, with its own type.
BEHIND_A_BLOCK = {
    # 1.5 of the script's
    "a_function_gives_the_scripts_float": ("""
        float s = 1.5
        measure() =>
            float half = 0.0
            if n > 0
                int s = 3
                half := s
            s
        observed = measure()
    """, 1.5),
    # The same, with a whole number in both arms
    "a_function_gives_the_scripts_float_behind_two_arms": ("""
        float s = 1.5
        measure() =>
            float half = 0.0
            if n > 9
                int s = 3
                half := s
            else
                int s = 4
                half := s
            s
        observed = measure()
    """, 1.5),
    # 1.5 of the function's own + 2 + 4 letters of the block's
    "a_function_gives_its_own_float_behind_a_tuple_of_words": ("""
        words() => ["up", "down"]
        measure() =>
            float s = 1.5
            float letters = 0.0
            if n > 0
                [s, t] = words()
                letters := str.length(s) + str.length(t)
            s + letters
        observed = measure()
    """, 7.5),
    # 10 + 0 of the bar before + 3
    "a_function_reads_the_scripts_history": ("""
        float s = close + bar_index
        measure() =>
            float seen = 0.0
            if n > 0
                int s = 3
                seen := s
            nz(s[1]) + seen
        observed = measure()
    """, 13.0),
    # 3 + 1: the script's own is a yes or no
    "a_function_asks_the_scripts_bool": ("""
        bool s = n > 0
        measure() =>
            float seen = 0.0
            if n > 1
                int s = 3
                seen := s
            if s
                seen += 1
            seen
        observed = measure()
    """, 4.0),
    # 3: the arm gives its own number, not the script's yes or no
    "an_arm_gives_its_own_number_beside_na": ("""
        bool s = n > 0
        float chosen = if s
            int s = 3
            s
        else
            na
        observed = chosen
    """, 3.0),
    # 4 * 1.5 + 4 letters of the script's
    "both_arms_give_their_own_numbers": ("""
        string s = "word"
        chosen = if n > 9
            int s = 3
            s
        else
            int s = 4
            s
        observed = chosen * 1.5 + str.length(s)
    """, 10.0),
    # 2 letters: the next arm's word leaves the number of this one alone
    "two_arms_give_one_name_two_types": ("""
        measure(int k) =>
            switch k
                1 =>
                    int part = 7
                    part
                5 =>
                    string part = "up"
                    str.length(part)
                => 0
        observed = measure(n)
    """, 2.0),
}


def _observed(body: str, name: str) -> float:
    # The helper owns the skip when the engine is not there.
    return float(compile_env.run_emitted_tu(
        transpile(_script(body)), DRIVER, opt="-O2", label=name,
    ))


@pytest.mark.parametrize("name", tuple(NAMESAKES))
def test_a_quotient_keeps_its_fraction_beside_a_namesake(name):
    body, expected = NAMESAKES[name]
    assert _observed(body, name) == expected


@pytest.mark.parametrize("name", tuple(OPERATORS))
def test_a_quotient_keeps_its_fraction_with_every_operator(name):
    body, expected = OPERATORS[name]
    assert _observed(body, name) == expected


@pytest.mark.parametrize("name", tuple(TYPED_PAIRS))
def test_two_types_under_one_name_keep_their_values(name):
    body, expected = TYPED_PAIRS[name]
    assert _observed(body, name) == expected


@pytest.mark.parametrize("name", tuple(NESTED_PAIRS))
def test_a_variable_below_its_namesake_has_a_value_of_its_own(name):
    body, expected = NESTED_PAIRS[name]
    assert _observed(body, name) == expected


@pytest.mark.parametrize("name", tuple(BEHIND_A_BLOCK))
def test_behind_a_block_the_name_is_the_variable_further_out(name):
    body, expected = BEHIND_A_BLOCK[name]
    assert _observed(body, name) == expected
