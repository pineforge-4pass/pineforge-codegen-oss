"""A written list holds what its values are: whole numbers that only a built-in function
tells make a list of whole numbers, as on TradingView.

Every value without a known type made it a list of decimals. ``array.join`` wrote
``2025.0``, and a function that gave such a list back had no C++. How a join writes a whole
number and a decimal is recorded (``test_str_format_patterns.py``); which of the two a
built-in function gives stands in TradingView's reference and in ``signatures.py``.
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


HEAD = '//@version=6\nstrategy("Written lists")\nn = input.int(3, "N")\nr = math.round(close)\n'
# Four bars of a quarter of an hour from 2025-04-01 00:00 UTC on. The closes are 98.5, 99.5,
# 100.5 and 101.5, so on the last bar r is 102.
DRIVER = r"""
#include <iostream>
int main() {
    Bar bars[4];
    for (int i = 0; i < 4; ++i)
        bars[i] = Bar{100.0, 103.0, 97.0, 98.5 + i, 1.0, 1743465600000LL + i * 900000LL};
    GeneratedStrategy strategy;
    strategy.run(bars, 4, "15", "15");
    if (!strategy.last_error().empty()) { std::cout << strategy.last_error(); return 0; }
    std::cout << strategy.seen;
}
"""


def _run(body: str) -> str:
    return run_emitted_tu(transpile(HEAD + body), DRIVER, opt="-O0", label="written lists")


@pytest.mark.parametrize("values, shown", [
    pytest.param("year(time), month(time)", "2025,4", id="calendar"),
    pytest.param("r, math.floor(close), -math.ceil(close), r + 1", "102,101,-102,103",
                 id="rounded"),
    pytest.param('str.length("abc"), str.pos("abc", "c"), array.size(array.from(1, 2))', "3,2,2",
                 id="lengths"),
    pytest.param("nz(bar_index[1]), bar_index[1], bar_index", "2,2,3", id="earlier"),
    pytest.param("ta.barssince(close < 100), math.abs(n), math.max(n, 2)", "2,3,3",
                 id="of-its-argument"),
    pytest.param("close > 0 ? n : 4", "3", id="a-choice"),
    pytest.param("strategy.opentrades, strategy.closedtrades", "0,0", id="trades"),
    pytest.param("strategy.closedtrades.entry_bar_index(0), r", "NaN,102", id="of-a-trade"),
    # A time, and a rounded number that 32 bits don't hold, keep all their digits.
    pytest.param('time, timestamp("UTC", 2026, 1, 1, 0, 0)', "1743468300000,1767225600000",
                 id="times"),
    pytest.param("math.round(close * 1e9)", "101500000000", id="beyond-32-bits"),
    # A missing number is NaN and changes nothing of the others.
    pytest.param("na, r", "NaN,102", id="na-first"),
    pytest.param("r, na", "102,NaN", id="na-last"),
    pytest.param("ta.barssince(close > 1000)", "NaN", id="na-alone"),
    # One decimal makes a list of decimals.
    pytest.param("r, close", "102.0,101.5", id="beside-a-decimal"),
    pytest.param("math.round(close, 1), 1", "101.5,1.0", id="rounded-to-places"),
])
def test_a_join_writes_the_kind_of_the_values(values, shown):
    assert _run(f'named = array.from({values})\nseen = array.join(array.from({values}), ",") + " " '
                '+ array.join(named, ",") + " " + str.format("{0}", named)\n') == " ".join(
        [shown, shown, "[" + shown.replace(",", ", ") + "]"])


@pytest.mark.parametrize("read, shown", [
    ("l.get(0) / l.get(1)", "1.0099009901"),
    ("l.avg()", "100.6666666667"),
    ("l.median()", "101"),
    ("l.stdev()", "1.2472191289"),
    ("l.percentile_linear_interpolation(25)", "99.5"),
    ("l.sum()", "302"),
    ("l.indexof(math.floor(close))", "1"),
    ("l.max() - l.min()", "3"),
])
def test_what_is_worked_out_of_such_a_list(read, shown):
    # The list is 102, 101 and 99.
    assert _run(f"l = array.from(r, math.floor(close), 99)\nseen = str.tostring({read})\n") == shown


@pytest.mark.parametrize("body, shown", [
    pytest.param("l.push(bar_index)\nl.set(0, 7)\nl.unshift(math.ceil(close))\n", "102,7,3",
                 id="one-by-one"),
    pytest.param("l.concat(array.from(1, bar_index))\nl.sort()\n", "1,3,102", id="another-list"),
    pytest.param("l.push(int(na))\n", "102,NaN", id="a-missing-number"),
])
def test_what_goes_into_such_a_list_later(body, shown):
    assert _run(f'l = array.from(r)\n{body}seen = array.join(l, ",")\n') == shown


@pytest.mark.parametrize("body, shown", [
    pytest.param('seen = array.join(l.abs(), ",")\n', "102,3", id="joined"),
    pytest.param('seen = array.join(id = array.abs(l), separator = ",")\n', "102,3",
                 id="joined-by-names"),
    pytest.param('seen = str.format("{0}", l.abs())\n', "[102, 3]", id="in-a-pattern"),
    pytest.param('kept = l.abs()\nseen = kept.join(",") + str.format(" {0}", kept)\n',
                 "102,3 [102, 3]", id="by-a-name"),
    pytest.param('kept = l.abs()\nseen = array.join(kept.slice(0, 1), ",")\n', "102",
                 id="a-part-of-it"),
    pytest.param('sizes() => l.abs()\nseen = array.join(sizes(), ",")\n', "102,3",
                 id="out-of-a-function"),
    # A list of decimals keeps them, in the same function too.
    pytest.param('sizes(x) => array.join(x.abs(), ",")\nseen = sizes(l) + " " '
                 '+ sizes(array.from(-close, 2.0))\n', "102,3 101.5,2.0", id="of-an-argument"),
    pytest.param("type Held\n    array<int> sizes\nh = Held.new(l)\n"
                 'seen = array.join(h.sizes.abs(), ",")\n', "102,3", id="of-a-field"),
    pytest.param('l.push(-12345678)\nl.push(int(na))\nseen = array.join(l.abs(), ",")\n',
                 "102,3,12345678,NaN", id="long-and-missing"),
    pytest.param('l.clear()\nseen = str.format("{0}", l.abs())\n', "[]", id="empty"),
])
def test_abs_of_whole_numbers_is_written_like_them(body, shown):
    assert _run(f"l = array.from(-r, bar_index)\n{body}") == shown


@pytest.mark.parametrize("body, shown", [
    pytest.param('shown(x) => array.join(x, ",")\nseen = shown(l.abs())\n', "102,3", id="joined"),
    pytest.param('shown(x) => str.format("{0}", x)\nseen = shown(array.abs(l))\n', "[102, 3]",
                 id="in-a-pattern"),
    pytest.param('shown(x) =>\n    sizes = x.abs()\n    array.join(sizes, ",")\n'
                 'seen = shown(l)\n', "102,3", id="by-a-name-in-the-function"),
    pytest.param('inner(x) => array.join(x, ",")\nouter(x) => inner(x) + " " + inner(x.abs())\n'
                 'seen = outer(l)\n', "-102,3 102,3", id="through-two-functions"),
    pytest.param('sizes(x) => x.abs()\nseen = array.join(sizes(l), ",")\n', "102,3",
                 id="out-of-the-function"),
    pytest.param('listed(x, y) => array.from(x, y)\nseen = array.join(listed(r, n), ",")\n',
                 "102,3", id="a-list-of-the-arguments"),
    # A quarter of 102 is 25.5, and a list of whole numbers shows the whole part of it.
    pytest.param('listed(x, y) => array.from(x, y)\nseen = array.join(listed(r / 4, n), ",")\n',
                 "25,3", id="a-quotient-in-it"),
    # Decimals stay decimals, whatever another call gives.
    pytest.param('shown(x) => array.join(x, ",")\nother = shown(l.abs())\n'
                 'seen = shown(array.from(close, 2.0))\n', "101.5,2.0", id="decimals"),
])
def test_a_function_without_types_writes_the_whole_numbers_that_it_is_given(body, shown):
    # TradingView types such a function by each call (fixtures/silent2_tv, cgs2_untyped_params).
    # The C++ holds l.abs() and a list of the arguments as floats.
    assert _run(f"l = array.from(-r, bar_index)\n{body}") == shown


# Whole numbers that each bar works out, and two matrices of them: 1 2 / 3 5 and 2 0 / 0 3.
ONES = """int one = bar_index - bar_index + 1
square = matrix.new<int>(2, 2, one)
square.set(0, 1, one + 1)
square.set(1, 0, one + 2)
square.set(1, 1, one + 4)
steps = matrix.new<int>(2, 2, one - 1)
steps.set(0, 0, one + 1)
steps.set(1, 1, one + 2)
"""


@pytest.mark.parametrize("made, shown", [
    pytest.param("array.from(one, one + 2).standardize()", "-1,1", id="scores"),
    # The scores of 1, 2 and 4 are -1.069, -0.267 and 1.336.
    pytest.param("array.from(one, one + 1, one + 3).standardize()", "-1,0,1",
                 id="scores-with-fractions"),
    pytest.param("steps.eigenvalues()", "3,2", id="eigenvalues"),
    # It holds -5 and 2 but for the last digits, and both are a little nearer to 0.
    pytest.param("matrix.inv(square).row(0)", "-4,1", id="a-row-of-an-inverse"),
    pytest.param("array.from(one, (one + 2) / (one + 1))", "1,1", id="a-quotient"),
    # The column wasn't recorded. It holds the same -5 and a 3 of that kind.
    pytest.param("matrix.inv(square).col(0)", "-4,2", id="a-column-of-an-inverse"),
])
def test_a_list_of_whole_numbers_shows_the_whole_part_of_each(made, shown):
    # Recorded on TradingView.
    assert _run(f'{ONES}kept = {made}\nseen = array.join({made}, ",") + " " '
                '+ str.format("{0}", kept)\n') == f"{shown} [{shown.replace(',', ', ')}]"


@pytest.mark.parametrize("lines, shown", [
    pytest.param("l = array.from(r)\nl.push(r / 4)\nl.unshift(-r / 4)\n", "-25,102,25",
                 id="put-in-later"),
    pytest.param("part = r / 4\nl = array.from(part, r)\n", "25,102", id="by-a-name"),
    pytest.param("parts(int a, int b) => array.from(a / b, a)\nl = parts(r, 4)\n", "25,102",
                 id="out-of-a-function"),
    # One decimal makes a list of decimals, also one that a parameter takes for a float.
    pytest.param("l = array.from(r, r / 4.0)\n", "102.0,25.5", id="by-a-decimal"),
    pytest.param("parts(float a, int b) => array.from(a / b, a)\nl = parts(r, 4)\n",
                 "25.5,102.0", id="out-of-a-function-of-a-float"),
    # No recording tells the kind of this product. It keeps its fractions.
    pytest.param("l = matrix.mult(matrix.new<int>(1, 2, 3), 0.5).row(0)\n", "1.5,1.5",
                 id="whole-numbers-times-a-decimal"),
])
def test_a_fraction_shows_in_a_list_of_decimals_alone(lines, shown):
    # r is 102.
    assert _run(f'{lines}seen = l.join(",") + " " + str.format("{{0}}", l)\n') == (
        f"{shown} [{shown.replace(',', ', ')}]")


@pytest.mark.parametrize("body, shown", [
    pytest.param('given() => array.from(year(time), month(time))\n'
                 'seen = array.join(given(), ",")\n', "2025,4", id="out-of-a-function"),
    pytest.param('shown(l) => array.join(l, ",")\n'
                 'seen = shown(array.from(r)) + " " + shown(array.from(close))\n', "102 101.5",
                 id="into-a-function"),
    pytest.param("twice(array<int> l) => l.get(0) * 2\nseen = str.tostring(twice(array.from(r)))\n",
                 "204", id="into-a-typed-parameter"),
    pytest.param("rounded(x) =>\n    y = math.round(x)\n    array.from(y, y + 1)\n"
                 'seen = array.join(rounded(close), ",")\n', "102,103", id="of-a-local-name"),
    # The list of the first bar, whose close is 98.5.
    pytest.param('var first = array.from(r, bar_index)\nseen = array.join(first, ",")\n', "99,0",
                 id="in-a-var"),
    pytest.param("type Held\n    array<int> l\nh = Held.new(array.from(r))\n"
                 'seen = array.join(h.l, ",")\n', "102", id="in-a-field"),
    pytest.param("int first = array.from(r, 1).get(0)\nseen = str.tostring(first)\n", "102",
                 id="an-element-in-an-int"),
    pytest.param('seen = ""\nfor v in array.from(r, 2)\n    seen += str.tostring(v / 4) + " "\n',
                 "25.5 0.5 ", id="in-a-loop"),
    pytest.param("seen = request.security(syminfo.tickerid, timeframe.period, "
                 'array.join(array.from(math.round(close)), ","))\n', "102", id="inside-a-request"),
    pytest.param("l = request.security(syminfo.tickerid, timeframe.period, "
                 'array.from(math.round(close), bar_index))\nseen = array.join(l, ",")\n', "102,3",
                 id="out-of-a-request"),
])
def test_such_a_list_is_handed_on(body, shown):
    assert _run(body) == shown


@pytest.mark.parametrize("timeframe", ["15", "30"], ids=["the-charts", "a-longer-one"])
@pytest.mark.parametrize("lines, text, shown", [
    pytest.param("", 'array.join(array.from(close, open), ",")', "101.5,100.0", id="decimals"),
    pytest.param("", 'array.join(array.from(math.round(close), 2), ",")', "102,2",
                 id="whole-numbers"),
    pytest.param("", 'array.from(close, open).join("|")', "101.5|100.0", id="as-a-method"),
    pytest.param('said = array.join(array.from(close, open), ",")\n', "said", "101.5,100.0",
                 id="under-a-name"),
    pytest.param('said() => array.join(array.from(close, open), ",")\n', "said()", "101.5,100.0",
                 id="out-of-a-function"),
    pytest.param("", 'close > open ? array.join(array.from(close, 2), ",") : "none"', "101.5,2.0",
                 id="in-a-choice"),
    pytest.param("", "str.tostring(array.from(close, 2))", "[101.5, 2]", id="tostring"),
    pytest.param("", 'str.format("{0}", array.from(1, 2))', "[1, 2]", id="format"),
])
def test_a_request_gives_the_text_of_a_list_by_itself(timeframe, lines, text, shown):
    # The last bar ends the second half hour, which opened at 100 and closes at 101.5.
    asked = f'request.security(syminfo.tickerid, "{timeframe}", {text})'
    assert _run(f"{lines}seen = {asked}\n") == shown
