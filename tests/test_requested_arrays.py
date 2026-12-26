"""An array out of ``request.security`` is ``na`` where the request has no value.

As on TradingView, on hours that a chart of 15 minutes asks for: the array is ``na`` on the
first three bars of the run and has its values from the fourth one on, and with gaps only every
fourth bar has one, for numbers and for objects of a type alike. The C++ held an empty array
there, which is never ``na``
(``pineforge_codegen/requested_arrays.py``).
"""

import pytest

import pineforge_codegen
from pineforge_codegen import transpile
from tests.test_request_object_payload import _observe


HEADER = '//@version=6\nstrategy("Requested arrays")\n'
ASKED = 'request.security(syminfo.tickerid, "60", array.from(high, low))\n'
LEVELS = "levels = " + ASKED


# The chart has eight bars of 15 minutes. The first hour, over on the fourth bar, has the high 17
# and the low 9, the second one 22 and 13; they close at 16 and 14. For each row lines of a
# script, what the chart reads, and its value on each bar.
@pytest.mark.parametrize("lines, reading, expected", [
    pytest.param(
        LEVELS, "na(levels) ? -1.0 : levels.get(0) * 100 + levels.get(1)",
        "-1 -1 -1 1709 1709 1709 1709 2213", id="ahead of the first value"),
    pytest.param(
        LEVELS.replace("low))", "low), gaps = barmerge.gaps_on)"),
        "na(levels) ? -1.0 : levels.get(0)", "-1 -1 -1 17 -1 -1 -1 22", id="between two values"),
    # One that is there and empty isn't missing.
    pytest.param(
        'array<int> none = request.security(syminfo.tickerid, "60", array.new<int>())\n',
        "na(none) ? -1.0 : none.size()", "-1 -1 -1 0 0 0 0 0", id="an empty one"),
    pytest.param(
        '[levels, c] = request.security(syminfo.tickerid, "60", [array.from(high, low), close])\n',
        "na(levels) ? -1.0 : levels.get(0) * 100 + c", "-1 -1 -1 1716 1716 1716 1716 2214",
        id="a part of a tuple"),
    # The array that a function keeps on the requested bars: one level more in each hour.
    pytest.param(
        "keep() =>\n    var kept = array.new<float>()\n    kept.push(high)\n    kept\n"
        'levels = request.security(syminfo.tickerid, "60", keep())\n',
        "na(levels) ? -1.0 : levels.size() * 100 + levels.last()",
        "-1 -1 -1 117 117 117 117 222", id="kept by a function"),
])
def test_a_requested_array_is_na_where_the_request_has_no_value(lines, reading, expected):
    assert _observe(lines + f"actual = {reading}\n") == expected


@pytest.mark.parametrize("lines, asking", [
    pytest.param("", "na(" + ASKED.strip() + ")", id="the request itself"),
    pytest.param(LEVELS + "same = levels\n", "na(same)", id="another name"),
    pytest.param("missing(array<float> a) => na(a)\n" + LEVELS, "missing(levels)",
                 id="a parameter"),
    pytest.param("pull() => " + ASKED + "levels = pull()\n", "na(levels)", id="a function"),
    pytest.param(
        'pull(string period) =>\n    array<float> found = request.security('
        'syminfo.tickerid, period, array.from(high, low))\n    found\nlevels = pull("60")\n',
        "na(levels)", id="a function with a timeframe"),
    pytest.param("var array<float> levels = na\nlevels := " + ASKED, "na(levels)",
                 id="a variable that is written again"),
    pytest.param("type Box\n    array<float> levels\nbox = Box.new(" + ASKED.strip() + ")\n",
                 "na(box.levels)", id="a field"),
])
def test_na_answers_the_same_in_every_way_to_ask(lines, asking):
    assert _observe(lines + f"actual = {asking} ? 1 : 0\n") == "1 1 1 0 0 0 0 0"


def test_na_of_a_bar_before_tells_of_that_bar():
    assert _observe(LEVELS + "actual = na(levels[1]) ? 1 : 0\n") == "1 1 1 1 0 0 0 0"


def test_a_requested_array_without_a_value_can_be_read_as_an_empty_one():
    # The chart begins at its first bar here, where TradingView's can have an hour from before.
    # So the script runs on, also with a line that reads the array without asking first. A
    # hundred where it is na, its size, and ten times the size that it had on the bar before.
    assert _observe(
        LEVELS + "earlier = bar_index == 0 ? 0 : (levels[1]).size()\n"
        "actual = (na(levels) ? 100 : 0) + levels.size() + earlier * 10\n"
    ) == "100 100 100 2 22 22 22 22"


@pytest.mark.parametrize("lines", [
    pytest.param(LEVELS + "plot(levels.size())\n", id="never asked"),
    pytest.param(LEVELS + "price = levels.size() > 0 ? close : na\nplot(na(price) ? 0 : 1)\n",
                 id="asked of a price"),
    pytest.param(LEVELS + "array<float> other = na\nplot(na(other) ? levels.size() : 1)\n",
                 id="asked of another array"),
    pytest.param('parts = request.security_lower_tf(syminfo.tickerid, "5", high)\n'
                 "plot(na(parts) ? 0 : 1)\n", id="bars of a shorter timeframe"),
])
def test_every_other_script_keeps_its_cpp(monkeypatch, lines):
    cpp = transpile(HEADER + lines)
    monkeypatch.setattr(
        pineforge_codegen, "tell_missing_arrays", lambda program: None, raising=False)
    assert transpile(HEADER + lines) == cpp
