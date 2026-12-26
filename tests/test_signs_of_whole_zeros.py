"""The sign of a whole number's zero in the text of ``str.format`` and ``log.*``.

All numbers are made up. Which zero has a sign follows from the row "Sign of a
zero" in ``docs/reference/support-contracts.md``.
"""

import re

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


# On the only bar ``nothing`` is 0, ``under`` is -6, ``small`` and ``maybe`` are -0.25.
SCRIPT = '''//@version=6
strategy("Signs of whole zeros")
type Crate
    int count
up(float x) => math.ceil(x)
same(int n) => n
int nothing = bar_index - bar_index
int under = nothing - 6
float small = nothing - 0.25
float maybe = bar_index < 0 ? na : small
int cut = int(maybe)
int nearest = math.round(small)
int above = math.ceil(small)
int below = math.floor(-nothing)
int rest = under % 3
int copied = 0
copied := nearest
var int kept = 8
kept := math.ceil(small)
var int divided = 0
divided := under
divided %= 3
crate = Crate.new(math.round(small))
behind = array.from(4, under % 2)
front = array.from(under % 2, 4)
named = map.new<string, int>()
named.put("rest", under % 3)
string first = ""
for turn = -nothing to 1
    if first == ""
        first := str.format("{0}", turn)
'''
SIGNS = {
    # A rounded number below zero and a remainder, out of what holds them.
    "nearest": "-0",
    "above": "-0",
    "rest": "-0",
    "copied": "-0",
    "kept": "-0",
    "divided": "-0",
    "up(small)": "-0",
    "same(nearest)": "-0",
    "crate.count": "-0",
    "behind.get(1)": "-0",
    'named.get("rest")': "-0",
    "close > 0 ? rest : 7": "-0",
    "request.security(syminfo.tickerid, timeframe.period, math.round(small))": "-0",
    # math.floor and math.ceil hand a minus zero on, and dividing by one gives minus infinity.
    "below": "-0",
    "math.ceil(-nothing)": "-0",
    "1 / -nothing": "-∞",
    "1 / rest": "-∞",
    # A loop begins with what it starts from.
    "first": "-0",
    # A zero of int() is plain, so turning its sign makes a minus zero.
    "int(-nothing)": "0",
    "int(small)": "0",
    "int(maybe)": "0",
    "cut": "0",
    "-cut": "-0",
    # These make a plain zero, and str.tostring and array.join write no sign.
    "math.round(-nothing)": "0",
    "math.abs(rest)": "0",
    "math.max(rest, 0)": "0",
    "rest + 0": "0",
    "str.tostring(rest)": "0",
    'array.join(behind, "|")': "4|0",
    # Nor does the text of a whole array of whole numbers.
    "behind": "[4, 0]",
    # array.from begins with plain zeros: one in front of the first other number leaves them.
    "front.get(0)": "0",
}


def test_a_text_shows_the_sign_whatever_holds_the_number():
    cpp = transpile(SCRIPT + "".join(
        f'row{n} = str.format("{{0}}", {value})\n' for n, value in enumerate(SIGNS)))
    driver = r'''
#include <iostream>
int main() {
    Bar bars[] = {Bar{10, 12, 9, 11, 1, 1743465600000LL}};
    GeneratedStrategy strategy;
    strategy.run(bars, 1, "1", "1");
''' + "".join(f"    std::cout << strategy.row{n} << '\\n';\n" for n in range(len(SIGNS))) + "}\n"
    rows = run_emitted_tu(cpp, driver, opt="-O0", label="signs of whole zeros")
    assert dict(zip(SIGNS, rows.splitlines())) == SIGNS


@pytest.mark.parametrize("value, text, is_double", [
    ("math.round(bar_index / 4 - 1)", 'log.info("{0}", held)', True),
    ("(bar_index - 3) % 3", 'log.info("{0}", held)', True),
    # No minus zero can come of these two ...
    ("math.round(bar_index / 4)", 'log.info("{0}", held)', False),
    ("bar_index % 3", 'log.info("{0}", held)', False),
    # ... and these texts never show one.
    ("math.round(bar_index / 4 - 1)", 'log.info("{0}", math.round(held))', False),
    ("(bar_index - 3) % 3", "log.info(str.tostring(held))", False),
])
def test_only_a_number_whose_sign_a_text_shows_is_a_double(value, text, is_double):
    cpp = transpile('//@version=6\nstrategy("Whole numbers")\n'
                    f"int held = 0\nheld := {value}\n{text}\n")
    assert (re.search(r"^ *(\w+) held\b", cpp, re.M)[1] == "double") is is_double


def test_a_number_divided_by_a_zero_of_int_goes_to_plain_infinity():
    # The whole part of -0.25 is 0 without a sign, so 10 divided by it lies above 5. It is
    # held in a double here, because the number could be missing.
    cpp = transpile('//@version=6\nstrategy("Dividing by a zero of int")\n'
                    "float maybe = bar_index < 0 ? na : close - close - 0.25\n"
                    "int cut = int(maybe)\n"
                    "bool direct = 10 / int(maybe) > 5\nbool held = 10 / cut > 5\n")
    driver = r'''
#include <iostream>
int main() {
    Bar bars[] = {Bar{10, 12, 9, 11, 1, 1743465600000LL}};
    GeneratedStrategy strategy;
    strategy.run(bars, 1, "1", "1");
    std::cout << strategy.direct << strategy.held << '\n';
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O0", label="a zero of int") == "11\n"


@pytest.mark.parametrize("log", [
    pytest.param("", id="no text shows them"),
    pytest.param('log.info("{0} {1} {2}", turned, nearest, rest)\n', id="a text shows them"),
])
def test_a_line_for_the_log_changes_no_division(log):
    # Each divisor is a minus zero, so each quotient is minus infinity.
    cpp = transpile('//@version=6\nstrategy("Dividing by a minus zero")\n'
                    "int nothing = bar_index - bar_index\n"
                    "int turned = -nothing\n"
                    "int nearest = math.round(nothing - 0.25)\n"
                    "int rest = (nothing - 6) % 3\n"
                    "float quotient = 10\nquotient /= rest\n"
                    "bool bySign = 10 / -nothing < 0\nbool byName = 10 / turned < 0\n"
                    "bool byRounded = 10 / nearest < 0\nbool byRest = quotient < 0\n" + log)
    driver = r'''
#include <iostream>
int main() {
    Bar bars[] = {Bar{10, 12, 9, 11, 1, 1743465600000LL}};
    GeneratedStrategy strategy;
    strategy.run(bars, 1, "1", "1");
    std::cout << strategy.bySign << strategy.byName << strategy.byRounded << strategy.byRest
              << '\n';
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O0", label="divisions by a minus zero") == "1111\n"


@pytest.mark.parametrize("header, line, is_double", [
    ("-bar_index to 3", 'log.info("{0}", turn)', True),
    ("-bar_index to 3", "part := 10 / turn", True),
    # The sign of this counter doesn't count ...
    ("-bar_index to 3", "part := turn", False),
    # ... and these two never begin with a minus zero. No step makes one.
    ("bar_index to 3", 'log.info("{0}", turn)', False),
    ("0 to 3 by bar_index * -1", 'log.info("{0}", turn)', False),
])
def test_a_loop_counts_in_doubles_only_from_a_minus_zero_whose_sign_counts(
        header, line, is_double):
    cpp = transpile('//@version=6\nstrategy("Loops")\n'
                    f"float part = 0\nfor turn = {header}\n    {line}\n")
    assert (re.search(r"for \((\w+) turn = ", cpp)[1] == "double") is is_double
