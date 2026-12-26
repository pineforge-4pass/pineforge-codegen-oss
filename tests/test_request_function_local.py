"""A request in a function reads its local on the requested bars."""

from pineforge_codegen import transpile
from tests.test_issue_520_requested_string_history import _run_requested


_HEADER = '//@version=6\nstrategy("Request a local value")\n'
_MORE = """\
more(float x) =>
    float y = x
    float r = request.security(syminfo.tickerid, "60", y)
    y := y + 100
    r
"""
_COUNT = """\
v := v + 1
c = more(v)
plot(c)
"""


def _hours(script: str, sec_id: int = 0) -> list[float]:
    rows = _run_requested(transpile(_HEADER + script), sec_id=sec_id)["chart15"]
    complete = [row for row in rows if row.complete]
    # Four 15-minute bars make an hour. The feed closes each group at 3, 6, ...
    actual = [(row.timestamp, row.close) for row in complete]
    expected = [(hour * 3_600_000, 3 * (hour + 1)) for hour in range(5)]
    assert actual == expected, f"NOT COMPARED: completed hours {actual}, expected {expected}"
    return [row.value for row in complete]


def test_local_reads_the_argument_at_the_call():
    # TradingView: the counter has advanced once per hour before more(v).
    # The later addition to y does not reach the request.
    assert _hours("var float v = 0\n" + _MORE + _COUNT) == [1, 2, 3, 4, 5]


def test_local_hides_a_global_with_the_same_name():
    # The same hourly counter, even though the outer y is 100 times the close.
    script = "var float v = 0\ny = close * 100\n" + _MORE + _COUNT
    assert _hours(script) == [1, 2, 3, 4, 5]


def test_local_replays_only_the_writes_above_the_request():
    script = """\
more(float x) =>
    float y = x
    y := y + 1
    y := y + 1
    float r = request.security(syminfo.tickerid, "60", y)
    y := y + 100
    r
plot(more(close))
"""
    # Each hourly close plus both increments above the request.
    assert _hours(script) == [5, 8, 11, 14, 17]


def test_each_call_supplies_its_own_local():
    script = _MORE + "a = more(close)\nb = more(open)\nplot(a + b)\n"
    # The feed's hourly closes and first child opens, respectively.
    assert _hours(script, 0) == [3, 6, 9, 12, 15]
    assert _hours(script, 1) == [1, 3, 5, 7, 9]
