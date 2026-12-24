"""A request in ``array.from()`` is one request, as it is with a name of its own.

The list has the type of what stands in it. That question must not make a
second request of the same call: the script would be refused.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from tests.test_request_reads_another_request import QUARTERS
from tests.test_requests_in_functions import HEAD, _shown

HOUR = 'request.security(syminfo.tickerid, "60", {})'

# For each row a script and what ``p`` shows at the end of each hour. The hours
# open at 1, 5, 9 and 13 and close at 4, 8, 12 and 16.
ROWS = {
    "two_prices": (
        f"levels = array.from({HOUR.format('close')}, {HOUR.format('open')})\n"
        "p = levels.get(0) * 100 + levels.get(1)\n",
        [401, 805, 1209, 1613]),
    "a_bool": (
        f"rises = array.from({HOUR.format('close > open')})\np = rises.get(0) ? 1 : 0\n",
        [1, 1, 1, 1]),
    "in_a_built_in_call": (
        f"levels = array.from(nz({HOUR.format('close')}))\np = levels.get(0)\n",
        [4, 8, 12, 16]),
    "in_a_function": (
        f"last_hour() =>\n    levels = array.from({HOUR.format('close')})\n"
        "    levels.get(0)\np = last_hour()\n",
        [4, 8, 12, 16]),
}


@pytest.mark.parametrize("name", list(ROWS))
def test_a_request_in_a_list_is_made_once(name):
    source, _hours = ROWS[name]
    cpp = transpile(HEAD + source + "plot(p)\n")
    made = set(re.findall(r"void _eval_security_(\d+)\(", cpp))
    assert len(made) == source.count("request.security(")


@pytest.mark.parametrize("name", list(ROWS))
def test_a_request_in_a_list_shows_the_requested_value(name):
    source, hours = ROWS[name]
    bars = _shown(source, ["p"], QUARTERS, parts=1, chart="15")
    assert [p for p, in bars[3::4]] == hours
