"""A choice between texts in a request gives what the chart's gives.

A ``switch`` or an ``if`` of which no arm runs is na, for a text as for a number.
``request.security`` runs the same lines on its bars. The prices are made up.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_requested_arm_not_taken import _DRIVER
from tests.test_requests_in_functions import _shown

# Each function gives a text for 1 and none for 2. Next to it stands how long that text is.
FUNCTIONS = {
    "a_case_with_lines": ("""named(int k) =>
    switch k
        1 =>
            word = "long"
            word + "er"
        3 => "short"
""", 6),
    "without_a_selector": ("""named(int k) =>
    switch
        k == 1 =>
            word = "yes"
            word
""", 3),
    "a_choice_in_a_case": ("""named(int k) =>
    switch
        k < 3 =>
            switch k
                1 =>
                    word = "deep"
                    word
        => "other"
""", 4),
    "a_text_that_is_handed_in": ("""whole(int k, string s) =>
    switch k
        1 =>
            both = s + "!"
            both
named(int k) => whole(k, "ab")
""", 3),
    "cases_of_one_line": ("""named(int k) =>
    switch k
        1 => "one"
        3 => "three"
""", 3),
    "an_if_without_an_else": ("""named(int k) =>
    if k == 1
        word = "if"
        word
""", 2),
}
# Ten are added for a text that is na.
LETTERS = "str.length(named(1)) + (na(named(2)) ? 10.0 : 0.0)"


@pytest.mark.parametrize("name", list(FUNCTIONS))
def test_a_text_is_missing_where_no_arm_runs(name):
    source, length = FUNCTIONS[name]
    row = ("    row(0, [](GeneratedStrategy& strategy) "
           "{ return static_cast<double>(strategy._req_sec_0); });\n")
    held = run_emitted_tu(
        transpile('//@version=6\nstrategy("A text of a request")\n' + source
                  + f'v = request.security(syminfo.tickerid, "60", {LETTERS})\nplot(v)\n'),
        _DRIVER.replace("@ROWS@", row), opt="-O0", label=f"a text of a request, {name}")
    assert held.split() == [str(length + 10)]


@pytest.mark.parametrize("name", list(FUNCTIONS))
def test_the_chart_gives_the_same(name):
    source, length = FUNCTIONS[name]
    bars = _shown(source + f"letters = {LETTERS}\n", ["letters"], (50.0, 51.0), parts=1, chart="15")
    assert bars == [[length + 10], [length + 10]]
