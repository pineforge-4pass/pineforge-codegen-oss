"""The arguments of a script function that is called inside a request.

TradingView works the arguments of a call out in the order of the function's
parameter list, before the body and once each, also when the call names them
in another order. The argument of a parameter that the body never mentions is
not worked out (``docs/reference/known-codegen-quirks.md``, quirk 19). A
request that changes an array runs the lines above it for itself, on its own
bars and with an array of its own. Where it can't, it writes the function's
body out in place, and an argument that changes something is worked out ahead
of the text that reads it.

Every expected value below follows from that rule. The prices and the array
values are made up.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


_FUNCTIONS = '''//@version=6
strategy("Arguments inside a request")
f(x, y) => 10 * x + y + x
pair(x, y) => 10 * x + y
second(y, x) => x + x
halves(x, y) => x / 2 + y / 2 + x
keep(x, y) => x ? 10 : y ? 1 : 0
twice(v) => v + v
nested(x, y) => 100 * twice(x) + y
steps(x, y) =>
    s = x + x
    s + y
'''
_ARRAYS = '''q = array.from(1, 2, 3, 4)
flags = array.from(true, false)
'''


def _ask(payload: str, more: str = "") -> str:
    return f'request.security(syminfo.tickerid, "60", {payload}{more})'


def _asked(payload: str, more: str = "") -> str:
    """The line that asks for ``payload``, and for the size of q after it."""
    return f"[v, left] = {_ask(f'[{payload}, q.size()]', more)}\n"


# (name, lines, v, left). q holds 1, 2, 3, 4 and flags holds true, false on each
# requested bar, ahead of the lines: the first pop gives 4, the next one 3.
_ROWS = (
    # x = 4 and y = 3: 40 + 3 + 4.
    ("by-position", _asked("f(q.pop(), q.pop())"), 47, 2),
    # The call names them the other way round; x still comes first.
    ("by-name", _asked("f(y = q.pop(), x = q.pop())"), 47, 2),
    # 47, then x = 2 and y = 1: 20 + 1 + 2 = 23.
    ("two-calls", _asked("f(q.pop(), q.pop()) + f(q.pop(), q.pop())"), 70, 0),
    # The operand on the left first: 4, then x = 3 and y = 2: 30 + 2 + 3.
    ("after-an-operand", _asked("q.pop() + f(q.pop(), q.pop())"), 39, 1),
    # x = 4 and y = 3; the inner function gets x: 100 * (4 + 4) + 3.
    ("passed-on", _asked("nested(q.pop(), q.pop())"), 803, 2),
    # The body never mentions y, so x takes the first pop: 4 + 4.
    ("unread", _asked("second(q.pop(), q.pop())"), 8, 3),
    # A function that pops, as an argument: x = 4 and y = 3.
    ("through-a-function", "taken() => q.pop()\n" + _asked("f(taken(), taken())"), 47, 2),
    # x is the size before the pop: 40 + 4 + 4.
    ("read-before-the-change", _asked("f(q.size(), q.pop())"), 48, 3),
    # The same through a variable: 10 * 4 + 4.
    ("variable-before-the-change",
     "size_now = q.size()\n" + _asked("pair(size_now, q.pop())"), 44, 3),
    # And if the parameter has the name of that variable.
    ("variable-of-the-same-name", "own(size_now, y) => 10 * size_now + y\nsize_now = q.size()\n"
     + _asked("own(size_now, q.pop())"), 44, 3),
    # The body itself pops, after x = 4 was read: 10 * 4 + 4.
    ("change-in-the-body", "tail(x) => 10 * q.pop() + x\n" + _asked("tail(q.size())"), 44, 3),
    # From the other end, x = 1 and y = 2: 10 + 2 + 1.
    ("shift", _asked("f(q.shift(), q.shift())"), 13, 2),
    # x keeps the 1 that the shift takes away: 10 + 1 + 1.
    ("first-then-shift", _asked("f(q.first(), q.shift())"), 12, 3),
    # The same for a bool: x is true, so 10.
    ("bool-then-shift", _asked("keep(flags.first(), flags.shift())"), 10, 4),
    # A division of whole numbers keeps its fraction: 2 + 1.5 + 4.
    ("division", _asked("halves(q.pop(), q.pop())"), 7.5, 2),
    # Several statements: s = 4 + 4, then 8 + 3.
    ("several-statements", _asked("steps(q.pop(), q.pop())"), 11, 2),
    # That value through a variable, read twice: 11 + 11.
    ("read-twice", "both = steps(q.pop(), q.pop())\n" + _asked("both + both"), 22, 2),
    # An arm that is not taken pops nothing.
    ("arm-not-taken", _asked("q.size() > 9 ? f(q.pop(), q.pop()) : 0"), 0, 4),
    ("statements-not-taken", _asked("q.size() > 9 ? steps(q.pop(), q.pop()) : 0"), 0, 4),
    # The other two ways to ask: 47 again.
    ("lookahead", _asked("f(q.pop(), q.pop())", ", lookahead = barmerge.lookahead_on"), 47, 2),
    ("lower-timeframe", '[values, sizes] = request.security_lower_tf(syminfo.tickerid, "1", '
     "[f(q.pop(), q.pop()), q.size()])\nv = values.last()\nleft = sizes.last()\n", 47, 2),
)

# Eight hours of minutes on a chart of 15 minutes.
_DRIVER = r'''
#include <iostream>
#include <vector>
int main() {
    std::vector<Bar> bars;
    for (int i = 0; i < 480; ++i)
        bars.push_back(Bar{100.0, 101.0, 99.0, 100.0, 1.0, 1704067200000LL + i * 60000LL});
    GeneratedStrategy strategy;
    strategy.run(bars.data(), static_cast<int>(bars.size()), "1", "15");
    if (strategy.last_error().empty())
        std::cout << strategy.v << ' ' << strategy.left;
    else
        std::cout << strategy.last_error();
}
'''

# A request that takes from an array the script fills with fixed numbers still takes
# from the chart's. That one is empty until the chart's first bar has run, and these
# two are worked out before it: the run stops with an error. TradingView gives the
# numbers of the row. They hold here as soon as such a request has an array of its own.
_STOPS = {
    "lookahead": "Cannot use pop() if array is empty.",
    "lower-timeframe": "Cannot use pop() if array is empty.",
}


@pytest.mark.parametrize("name, lines, value, left", _ROWS, ids=[row[0] for row in _ROWS])
def test_each_argument_is_worked_out_once_ahead_of_the_body(name, lines, value, left):
    # Each row is a program of its own: a run that stops hides no other row.
    shown = run_emitted_tu(
        transpile(_FUNCTIONS + _ARRAYS + lines + "plot(v + left)\n"), _DRIVER,
        opt="-O0", label=f"requested call arguments, {name}")
    assert shown == _STOPS.get(name, f"{value} {left}")


def _evaluators(cpp: str) -> list[str]:
    return re.findall(
        r"void _eval_security_\d+\(const Bar& bar, bool is_complete\) \{\n(.*?)\n    \}",
        cpp, re.S)


def _locals(evaluator: str) -> list[str]:
    return re.findall(r"const auto (_pf_sec\d+_argument_\d+_value) = ", evaluator)


# A request in a loop has no lines of its own, for a pass of the loop changes the array ahead of the
# next one. Its evaluator writes the function's body out in place.
_LOOP = "total = 0.0\nfor i = 0 to 1\n    total += {}\nplot(total)\n"


@pytest.mark.parametrize("requests, count", (
    ("ask(tf) => request.security(syminfo.tickerid, tf, f(q.pop(), q.pop()))\n"
     + _LOOP.format('ask("60") + ask("240")'), 2),
    (_LOOP.format(_ask("f(q.pop(), q.pop())")), 1),
), ids=("function-called-from-two-places", "request-in-a-loop"))
def test_each_evaluator_holds_its_own_arguments(requests, count):
    evaluators = _evaluators(transpile(_FUNCTIONS + _ARRAYS + requests))
    assert len(evaluators) == count
    for index, evaluator in enumerate(evaluators):
        held = _locals(evaluator)
        assert len(set(held)) == len(held) == 2
        assert all(name.startswith(f"_pf_sec{index}_") for name in held)
        assert evaluator.count("pop_back()") == 2


def test_an_indicator_in_the_body_reads_the_held_argument():
    """A ``ta.*`` call of the body is computed where the evaluator opens, ahead
    of the text of the body. Both read the one value of the argument."""
    evaluator, = _evaluators(transpile(
        _FUNCTIONS + _ARRAYS + "later(x, y) => 100 * ta.sma(y, 1) + x\n"
        + _LOOP.format(_ask("later(q.pop(), q.pop())"))))
    x, y = _locals(evaluator)
    assert evaluator.count("pop_back()") == 2
    computed, = (line for line in evaluator.splitlines() if ".compute(" in line)
    result, = (line for line in evaluator.splitlines() if "_req_sec_0 = " in line)
    assert y in computed and x not in computed
    assert x in result and y not in result


def test_an_indicator_gets_the_value_of_the_right_argument():
    # Each bar fills the arrays anew, and the next one's requests pop them. a:
    # one pop for x = 4, 100 * 4 + 4. b: x = 4, then y = 3, 100 * 3 + 4. c: the
    # body counts what the pop of x = 4 leaves, 100 * 3 + 4.
    source = '''//@version=6
strategy("Indicator over an argument")
a = array.from(1, 2, 3, 4)
b = array.from(1, 2, 3, 4)
c = array.from(1, 2, 3, 4)
smooth(x) => 100 * ta.sma(x, 1) + x
later(x, y) => 100 * ta.sma(y, 1) + x
left(x) => 100 * ta.sma(c.size(), 1) + x
one = request.security(syminfo.tickerid, timeframe.period, smooth(a.size() > 0 ? a.pop() : 0))
two = request.security(syminfo.tickerid, timeframe.period, later(b.size() > 0 ? b.pop() : 0, b.size() > 0 ? b.pop() : 0))
three = request.security(syminfo.tickerid, timeframe.period, left(c.size() > 0 ? c.pop() : 0))
plot(one + two + three)
'''
    driver = r'''
#include <iostream>
int main() {
    Bar bars[3];
    for (int i = 0; i < 3; ++i)
        bars[i] = Bar{100.0, 101.0, 99.0, 100.0, 1.0, 1704067200000LL + i * 900000LL};
    GeneratedStrategy strategy;
    strategy.run(bars, 3, "15", "15");
    std::cout << strategy.last_error() << strategy.one << ' ' << strategy.two << ' '
              << strategy.three << '\n';
}
'''
    assert run_emitted_tu(
        transpile(source), driver, opt="-O0", label="indicator over an argument",
    ) == "404 304 304\n"


@pytest.mark.parametrize("payload", (
    "f(close, open)",
    "nested(high - low, close[1])",
    # Reading an array changes nothing.
    "f(q.size(), q.last())",
))
def test_a_call_without_an_effect_keeps_its_arguments_in_place(payload):
    evaluator, = _evaluators(transpile(_FUNCTIONS + _ARRAYS + f"plot({_ask(payload)})\n"))
    assert not _locals(evaluator)
