"""``ask`` and ``bid`` are prices like the others, and no bar has them.

Pine gives the quote on single ticks alone. A script that reads it runs, and
on every bar it reads na: plain, some bars back, in a function, in an indicator
and in a request.
"""

import math

import pytest

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu


CLOSES = (10, 12, 11)
NA = math.nan
HEADER = ('//@version=6\nstrategy("quote of a bar")\n'
          "past(float price) => price[1]\n")


@pytest.mark.parametrize("body,expected", [
    pytest.param(
        "spread = ask - bid\n"
        "before = bid[1]\n"
        "handed = past(ask)\n"
        "average = ta.sma(bid, 2)\n"
        "requested = request.security(syminfo.tickerid, timeframe.period, ask)\n",
        {name: (NA, NA, NA)
         for name in ("spread", "before", "handed", "average", "requested")},
        id="no-quote"),
    pytest.param(
        "filled = nz(ask, close)\n"
        "tight = ask - bid < 1 ? 1 : 0\n"
        "asked = request.security(syminfo.tickerid, timeframe.period, nz(bid[1], close))\n",
        {"filled": CLOSES, "tight": (0, 0, 0), "asked": CLOSES}, id="replaced"),
    # A script may give its own values these names: 11 - 9 = 13 - 11 = 12 - 10 = 2.
    pytest.param(
        "ask = close + 1\nbid = close - 1\n"
        "spread = ask - bid\n"
        "before = bid[1]\n"
        "handed = past(ask)\n",
        {"spread": (2, 2, 2), "before": (NA, 9, 11), "handed": (NA, 11, 13)},
        id="variables-of-the-script"),
])
def test_a_bar_has_no_quote(body, expected):
    output = run_emitted_tu(
        transpile(HEADER + body), oracle.per_bar_driver(tuple(expected), closes=CLOSES),
        opt="-O0", label="quote of a bar")
    rows = oracle.per_bar_rows(output, len(expected), len(CLOSES))
    for index, (name, values) in enumerate(expected.items()):
        assert oracle.column(rows, index) == pytest.approx(values, nan_ok=True), name
