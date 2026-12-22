"""The work for a long chain of one operator grows with the chain's length.

Reading the whole script, or a whole function, again for each operation of a
chain makes a chain that is twice as long four times as slow. These rows count
the calls of Python functions, not the seconds, so a slow machine changes
nothing.
"""

from __future__ import annotations

import cProfile

import pytest

from pineforge_codegen import transpile
from tests.test_long_operator_chains import HEAD, NAMES, ROWS, STATEMENTS


def _calls(script: str) -> int:
    """How many calls it takes to convert ``script``."""
    profile = cProfile.Profile(builtins=False)
    profile.runcall(transpile, script)
    return sum(entry.callcount for entry in profile.getstats())


@pytest.mark.parametrize("before,operand,after", [
    pytest.param("px = close * 2\nresult = ", "px", "", id="floats"),
    pytest.param("n = int(close)\nresult = ", "n", "", id="whole_numbers"),
    pytest.param("f(int k) =>\n    int m = k + 1\n    ", "m", "\nresult = f(bar_index)",
                 id="whole_numbers_in_a_function"),
    pytest.param('px = close * 2\nresult = request.security(syminfo.tickerid, "60", ', "px", ")",
                 id="floats_in_a_request"),
])
def test_a_chain_of_twice_the_length_takes_about_twice_the_work(before, operand, after):
    short, long = (
        _calls(f"{HEAD}{before}{' + '.join([operand] * count)}{after}\n")
        for count in (1000, 2000)
    )
    assert long < 3 * short


def test_a_script_of_many_long_chains_converts_within_the_time_limit():
    transpile(
        NAMES
        + "".join(f"{name}_row = {expression}\n" for name, expression, _ in ROWS)
        + "".join(statements for _, statements, _ in STATEMENTS)
    )
