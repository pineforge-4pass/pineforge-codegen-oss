"""A ``switch`` takes an arm when the two numbers are equal as in ``==``.

Recorded on TradingView: with ``term = input.float(0.1)`` a ``switch`` on ``term + 0.2`` takes the
arm 0.3, one that writes in its arms and one that gives a value. The sum is 0.30000000000000004.
"""

import pytest

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests.test_security_selection_blocks import registered_string
from tests.test_variables_named_like_namespaces import rows


HEAD = """//@version=6
strategy("A switch on decimals")
term = input.float(0.1, "Term")
"""


def test_an_arm_within_the_band_is_taken():
    source = HEAD + """three = input.int(3, "Whole number")
nearlyThree = (term + 0.2) * 10
int asValue = switch term + 0.2
    0.3 => 1
    => 2
int inArms = 0
switch term + 0.2
    0.3 => inArms := 1
    => inArms := 2
int wholeArm = switch nearlyThree
    3 => 1
    => 2
int wholeValue = switch three
    nearlyThree => 1
    => 2
var int firstValue = switch term + 0.2
    0.3 => 1
    => 2
pick(x) =>
    switch x
        3 => 1
        => 2
int inFunction = pick(nearlyThree)
int inLoop = 0
for i = 1 to 2
    switch term * i + 0.2
        0.3 => inLoop := inLoop + 1
"""
    # nearlyThree is 3.0000000000000004, and the second pass of the loop has 0.4.
    assert rows(source, "asValue", "inArms", "wholeArm", "wholeValue", "firstValue", "inFunction",
                "inLoop") == [(1,) * 7] * oracle.BARS


def test_an_arm_outside_the_band_and_a_missing_number_take_the_last_arm():
    source = HEAD + """float missing = na
int outside = switch term * 10 + 0.0000000004
    1.0 => 1
    => 2
int ofMissing = switch missing
    0.5 => 1
    missing => 3
    => 2
"""
    # TradingView takes the last arm for 1.0000000004 beside the arm 1.0, and nothing equals a
    # missing number in ``==``.
    assert rows(source, "outside", "ofMissing") == [(2, 2)] * oracle.BARS


@pytest.mark.parametrize("before, shown", [
    # 2 * 10 on a bar that closes above its open, 1 * 10 on any other.
    pytest.param("if close > open\n    shown := 2\n",
                 [20, 20, 10, 20, 10, 20, 10, 20, 20, 10, 20, 10, 20, 10, 20, 20, 10, 20],
                 id="behind-an-if"),
    pytest.param("", [10] * oracle.BARS, id="no-if-in-front"),
])
def test_a_last_arm_with_no_other_is_taken_on_every_bar(before, shown):
    # Recorded on TradingView: the arm is taken right behind an ``if`` that holds, too.
    source = f"{HEAD}int shown = 1\n{before}switch\n    => shown := shown * 10\n"
    assert rows(source, "shown") == [(value,) for value in shown]


@pytest.mark.parametrize("choice", [
    pytest.param('switch term + 0.2\n    0.3 => "60"\n    => "240"\n', id="one-line-arms"),
    pytest.param('if pick\n    total = term + 0.2\n    switch total\n'
                 '        0.3 => "60"\n        => "240"\nelse\n    "240"\n', id="lines-in-a-block"),
])
def test_a_request_takes_its_timeframe_from_such_an_arm(choice):
    source = (f"{HEAD}pick = input.bool(true)\nchosen = {choice}"
              "asked = request.security(syminfo.tickerid, chosen, close)\nplot(asked)\n")
    assert registered_string(transpile(source)) == "60"
