"""What a request reads is ordinary code of the script, run on the requested bars.

Whatever statement writes a script variable that a request reads, and whatever a
function that it calls consists of, runs on the requested bar as it runs on a
chart of that timeframe: with that bar's prices, and with variables, histories
and indicators of its own (``pineforge_codegen/requested_lines.py``,
``pineforge_codegen/codegen/requested_run.py``).

Recorded on TradingView with a request of an hour on a chart of 15 minutes: a
list of the script holds the requested bar's values, made on every bar, written
on every bar, or written on every third one (96 of 96 each); and a request sees
only the lines above its call, so a variable that is first written below it
keeps its first value there (57 of 57). An indicator in a loop takes one sample
for each requested bar, and a call that a bar skips keeps what it had
(``tests/test_requested_loop_state.py``, ``tests/test_requested_function_lines.py``).
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.codegen.requested_run import _function_name
from tests.test_requested_loop_state import HOUR_MS, HOURS as QUARTERS, _closed_and_open_runs
from tests.test_requests_in_functions import HEAD, HOURS, NA, _shown

# The hours close at 7, 3, 9, 4 and 10; open, high and low are the close. This
# is the close and the one before it, added.
SUMS = (NA, 10, 12, 13, 14)

# For each row lines of the script, and for each expression that is asked for
# its value at the end of each hour.
ROWS = {
    # Statements of the script.
    "a_walk_over_a_list": ("""
s = 0.0
for v in array.from(close, close[1])
    s := s + v
""", {"s": SUMS}),
    # The close and twice the one before it.
    "a_walk_with_an_index": ("""
s = 0.0
for [i, v] in array.from(close, close[1])
    s := s + v * (i + 1)
""", {"s": (NA, 17, 15, 22, 18)}),
    "the_past_of_a_tuples_name": ("""
two() => [close, close * 2.0]
[a, b] = two()
""", {"a[1]": (NA, 7, 3, 9, 4), "nz(b[1])": (0, 14, 6, 18, 8)}),
    # The hours above 5 add up: 7, 7 + 9 and 16 + 10.
    "a_var_in_a_block": ("""
s = 0.0
if close > 5.0
    var float held = 0.0
    held += close
    s := held
""", {"s": (7, 0, 16, 0, 26)}),
    # Twice the average of two closes is their sum.
    "an_indicator_in_a_loop": ("""
s = 0.0
for i = 1 to 2
    s := s + ta.sma(close, 2)
""", {"s": SUMS}),
    "an_indicator_of_a_blocks_name": ("""
s = 0.0
if close > 0.0
    x = close * 2.0
    s := ta.sma(x, 2)
""", {"s": SUMS}),
    "a_function_called_in_a_loop": ("""
back(n) => close[n]
s = 0.0
for i = 0 to 1
    s := s + back(i)
""", {"s": SUMS}),
    # The close before, where this one is above 5. Where a line reads ``t`` and the
    # request doesn't, TradingView refuses the script; where none does, a request runs
    # the write on its bars (tests/fixtures/request_replay_tv/README.md, R-B and R-F).
    "a_write_in_a_value": ("""
s = 0.0
t = if close > 5.0
    s := close[1]
    1.0
else
    0.0
""", {"s": (NA, 0, 3, 0, 4)}),
    "a_switch": ("""
var float n = 0.0
switch
    close > 5.0 =>
        n += 1.0
    =>
        n += 10.0
""", {"n": (1, 11, 12, 22, 23)}),
    "a_field": ("""
type Sum
    float total = 0.0
o = Sum.new()
for v in array.from(close, close[1])
    o.total := o.total + v
""", {"o.total": SUMS}),
    "a_source_that_the_user_chooses": ("""
src = input.source(close, "Source")
s = 0.0
for i = 0 to 1
    s := s + src[i]
""", {"s": SUMS}),
    # The averages are 5, 6, 6.5 and 7. The second list has the closes of the
    # last even and the last odd hour, the third one those of the hours 0 and 3.
    "lists": ("""
a = array.from(ta.sma(close, 2), close[1])
var b = array.new_float(2, 0.0)
array.set(b, bar_index % 2, close)
var c = array.new_float(1, 0.0)
if bar_index % 3 == 0
    array.set(c, 0, close)
""", {
        "array.get(a, 0) * 100.0 + array.get(a, 1)": (NA, 507, 603, 659, 704),
        "array.get(b, 0) * 100.0 + array.get(b, 1)": (700, 703, 903, 904, 1004),
        "array.get(c, 0)": (7, 7, 7, 4, 4)}),
    # Every close twice.
    "a_list_filled_in_a_loop": ("""
var seen = array.new_float()
for i = 0 to 1
    array.push(seen, close)
""", {"array.sum(seen)": (14, 20, 38, 46, 66)}),
    "a_list_a_bar_before": ("""
var a = array.new_float(1, 0.0)
array.set(a, 0, close)
""", {
        "bar_index > 0 ? array.get(a[1], 0) : -1.0": (-1, 7, 3, 9, 4),
        "bar_index > 0 ? (a[1]).size() : 0": (0, 1, 1, 1, 1)}),
    # The matrix that the hour before made.
    "a_matrix_a_bar_before": ("""
m = matrix.new<float>(1, 1, close)
""", {
        "bar_index > 0 ? matrix.get(m[1], 0, 0) : -1.0": (-1, 7, 3, 9, 4),
        "bar_index > 0 ? (m[1]).rows() : 0": (0, 1, 1, 1, 1)}),
    # The map as the hour before left it, with one key for each hour until then.
    "a_map_a_bar_before": ("""
var m = map.new<int, float>()
m.put(bar_index, close)
""", {
        "bar_index > 0 ? map.get(m[1], bar_index - 1) : -1.0": (-1, 7, 3, 9, 4),
        "bar_index > 0 ? (m[1]).size() : 0": (0, 1, 2, 3, 4)}),
    # The object that the name held an hour before, not the object as it is now.
    "an_object_a_bar_before": ("""
type Cell
    float v
c = Cell.new(v = close)
make() => Cell.new(v = close)
f() =>
    k = Cell.new(v = close)
    na(k[1]) ? 0.0 : (k[1]).v
""", {
        "na(c[1]) ? 0.0 : (c[1]).v": (0, 7, 3, 9, 4),
        "f()": (0, 7, 3, 9, 4),
        "na(make()[1]) ? 0.0 : 1.0": (0, 1, 1, 1, 1)}),
    # Three times the closes so far: 7, 10, 19, 23 and 33.
    "a_tuple_of_a_function_with_a_var": ("""
f() =>
    var float n = 0.0
    n += close
    [n, n * 2.0]
[a, b] = f()
""", {"a + b": (21, 30, 57, 69, 99)}),
    # The sums of the hour before, 7, 10, 19 and 23, twice.
    "a_variable_read_in_a_function_and_outside": ("""
var float v = 0.0
v += close
f() => v[1]
""", {"f() + v[1]": (NA, 14, 20, 38, 46)}),

    # Lines of a function.
    "a_functions_walk_over_a_list": ("""
f() =>
    s = 0.0
    for v in array.from(close, close[1])
        s += v
    s
""", {"f()": SUMS, "nz(f(), -1.0)": (-1, 10, 12, 13, 14)}),
    "a_functions_switch": ("""
f() =>
    s = 0.0
    switch
        close > 8.0 =>
            s := close[1]
        close > 5.0 =>
            s := 1.0
        =>
            s := -1.0
    s
""", {"f()": (1, -1, 3, -1, 4)}),
    "a_switch_whose_value_is_not_used": ("""
f(int mode) =>
    switch mode
        1 => 10.0
        => 20.0
    close
""", {"f(1)": HOURS}),
    # Twice the close before.
    "a_functions_past_in_one_that_is_called_twice": ("""
g() => close
f() => g()[1]
h() => nz(g()[1])
""", {"f() + f()": (NA, 14, 6, 18, 8), "h() + h()": (0, 14, 6, 18, 8)}),
    # The close and the one two hours before: 9 + 7, 4 + 3 and 10 + 9.
    "break_and_continue": ("""
f() =>
    s = 0.0
    for i = 0 to 3
        if i == 1
            continue
        if i == 3
            break
        s += close[i]
    s
""", {"f()": (NA, NA, 16, 7, 19)}),
    "a_call_as_a_line": ("""
fill(array<float> a) =>
    array.push(a, nz(close[1]))
    array.size(a)
f() =>
    a = array.new_float()
    array.push(a, close)
    fill(a)
    array.sum(a)
""", {"f()": (7, 10, 12, 13, 14)}),
    "a_functions_var_in_a_block": ("""
f() =>
    s = 0.0
    if close > 5.0
        var float held = 0.0
        held += close
        s := held
    s
""", {"f()": (7, 0, 16, 0, 26)}),
    # The closes so far.
    "a_var_that_holds_an_object": ("""
type Sum
    float total = 0.0
f() =>
    var o = Sum.new()
    o.total := o.total + close
    o.total
""", {"f()": (7, 10, 19, 23, 33)}),
    "a_varip": ("""
f() =>
    varip float s = 0.0
    s += close
    s
""", {"f()": (7, 10, 19, 23, 33)}),
    # Four times the close before.
    "an_argument_left_out": ("""
f(float v, float k = 2.0) =>
    s = 0.0
    for i = 0 to 1
        s += v * k
    s
""", {"f(close[1])": (NA, 28, 12, 36, 16)}),
    "a_function_in_a_loops_condition": ("""
two() =>
    int n = 1
    n += 1
    n
f() =>
    s = 0.0
    i = 0
    while i < two()
        s += close[i]
        i += 1
    s
""", {"f()": SUMS}),
    # Above 5 one more than the close before.
    "an_arm_of_two_lines": ("""
f() =>
    switch
        close > 5.0 =>
            x = close[1]
            x + 1.0
        => 0.0
""", {"f()": (NA, 0, 4, 0, 5)}),
    "a_method": ("""
method walk(float price) =>
    s = 0.0
    for v in array.from(price, close[1])
        s += v
    s
""", {"close.walk()": SUMS}),

    # The past of a function's parameter. Behind the ``if`` it is what the call
    # got last before this hour; with an offset that moves it is the close of
    # the hours 0, 0, 2, 2 and 4.
    "a_parameters_past": ("""
f(x) => x[1]
g(x) => x[bar_index % 2]
h(d) =>
    r = 0.0
    if d > 5.0
        r := f(d)
    r
""", {
        "h(close * 1.0)": (NA, 0, 7, 0, 9),
        "g(close * 1.0)": (7, 7, 9, 9, 10),
        "str.tonumber(f(str.tostring(close)))": (NA, 7, 3, 9, 4),
        "f(close > 5.0) ? 1.0 : 0.0": (0, 1, 0, 1, 0)}),
    # A line above the request reads a kept object.
    "a_kept_object_in_an_if": ("""
type Weights
    float factor
var Weights weights = Weights.new(2.0)
float held = 0.0
if close > 5.0
    held := close * weights.factor
""", {"held": (14, 0, 18, 0, 20)}),
    "a_kept_object_in_a_loop": ("""
type Weights
    float factor
var Weights weights = Weights.new(2.0)
float held = 0.0
for i = 0 to 1
    held += close * weights.factor
""", {"held": (28, 12, 36, 16, 40)}),
}


def _requests(name: str) -> tuple[str, dict[str, tuple]]:
    """The script of a row, and the values of the variables with its requests."""
    lines, asked = ROWS[name]
    values = {f"p{number}": expected for number, expected in enumerate(asked.values())}
    return lines + "".join(
        f'{variable} = request.security(syminfo.tickerid, "60", {expression})\n'
        for variable, expression in zip(values, asked)), values


def _at_the_hours_ends(source: str, names) -> dict[str, list[float]]:
    # The chart shows an hour's value from the hour's last quarter on.
    bars = _shown(source, list(names), HOURS, parts=4, chart="15")
    return dict(zip(names, map(list, zip(*bars[3::4]))))


@pytest.mark.parametrize("name", list(ROWS))
def test_a_request_runs_the_lines_that_lead_to_what_it_reads(name):
    source, expected = _requests(name)
    assert _at_the_hours_ends(source, expected) == {
        variable: pytest.approx(list(values), nan_ok=True)
        for variable, values in expected.items()}


@pytest.mark.parametrize("name", list(ROWS))
def test_nothing_that_a_request_reads_stays_the_charts(name):
    diagnostics = transpile_full(HEAD + _requests(name)[0])["diagnostics"]
    assert not [d.message for d in diagnostics if "request.security" in d.message]


# Requests that give a text: the lines, what is asked for, and the text of each hour.
TEXTS = {
    # Recorded on TradingView with an hour asked for from 15 minutes. The function is
    # called from a given hour on, here the third one. Its first call finds no constant
    # before it, and the next ones do.
    "a_call_that_reads_the_past_of_a_constant": ("""
seventh = 1.0 / 7.0
ofConstant() => na(seventh[1]) ? "-" : "n"
""", 'time >= timestamp("01 Jan 1970 02:00 +0000") ? ofConstant() : "."',
        (".", ".", "-", "n", "n")),
    "a_walk_over_a_list_of_texts": ("""
said = ""
for letter in array.from("a", "b")
    said := said + (close > 5.0 ? letter : "-")
""", "said", ("ab", "--", "ab", "--", "ab")),
    # The whole list that the hour before left, by itself and out of a choice, and in a
    # function, which reads the past of its parameter.
    "a_list_a_bar_before": ("""
a = array.from(close, bar_index)
""", 'bar_index > 0 ? str.tostring(a[1]) : "."', (".", "[7, 0]", "[3, 1]", "[9, 2]", "[4, 3]")),
    "a_choice_a_bar_before": ("""
a = array.from(close)
b = array.from(-close)
""", 'bar_index > 0 ? str.tostring((close > 5.0 ? a : b)[1]) : "."',
        (".", "[7]", "[-3]", "[9]", "[-4]")),
    "a_parameter_a_bar_before": ("""
a = array.from(close)
shown(array<float> v) => na(v[1]) ? "." : str.tostring(v[1])
""", "shown(a)", (".", "[7]", "[3]", "[9]", "[4]")),
}


@pytest.mark.parametrize("name", list(TEXTS))
def test_a_request_that_gives_a_text_runs_its_lines_too(name):
    lines, expression, texts = TEXTS[name]
    choices = list(dict.fromkeys(texts))
    source = (lines + f'given = request.security(syminfo.tickerid, "60", {expression})\np = '
              + "".join(f'given == "{text}" ? {place} : ' for place, text in enumerate(choices))
              + "-1\n")
    assert _at_the_hours_ends(source, ["p"]) == {"p": [choices.index(text) for text in texts]}
    diagnostics = transpile_full(HEAD + source)["diagnostics"]
    assert not [d.message for d in diagnostics if "request.security" in d.message]


# The lines, what is asked for, and the sum of the list that each hour gives. The chart's
# own list would hold a value for each quarter.
@pytest.mark.parametrize("lines, expression, sums", [
    # Each close twice: 14, and 6, 18, 8 and 20 more.
    pytest.param("""
var samples = array.new<float>()
for i = 1 to 2
    samples.push(close)
""", "samples", (14, 20, 38, 46, 66), id="that a loop fills"),
    # A close above 5 as it is, another one as 1: 7, and 1, 9, 1 and 10 more.
    pytest.param("""
made(float v) =>
    var list = array.new<float>()
    switch
        v > 5.0 => list.push(v)
        => list.push(1.0)
    list
""", "made(close)", (7, 8, 17, 18, 28), id="that a function keeps"),
    # Each close twice. The declaration alone holds it once.
    pytest.param("""
samples = array.from(close)
again = samples
again.push(close)
""", "samples", (14, 6, 18, 8, 20), id="that a line fills by another name"),
    pytest.param("""
fill(array<float> list) =>
    list.push(close)
    0
samples = array.from(close)
fill(samples)
""", "samples", (14, 6, 18, 8, 20), id="that a function fills"),
    # The close, the open and the close again. An hour has one price.
    pytest.param("""
samples = array.from(close)
samples.push(open)
again = samples
again.push(close)
""", "samples", (21, 9, 27, 12, 30), id="that lines fill by both names"),
])
def test_a_request_that_gives_a_list_runs_its_lines_too(lines, expression, sums):
    source = (lines + f'given = request.security(syminfo.tickerid, "60", {expression})\n'
              + "p = given.sum()\n")
    assert _at_the_hours_ends(source, ["p"]) == {"p": list(sums)}


IN_BOTH_ARMS = """if close > open
    stored := close
    close - open
else
    stored := open
    open - close
"""
BOTH = '[p, q] = request.security(syminfo.tickerid, "60", [stored, chosen])\n'


# The hours go from 3 to 7, 8 to 3, 5 to 9, 11 to 4 and 5 to 10: the higher end is stored,
# and the distance is the value. A quarter has one price, so the chart's own distance is 0.
@pytest.mark.parametrize("lines", [
    # Recorded on TradingView (tests/fixtures/request_replay_tv/README.md, R-G).
    pytest.param("float stored = na\nfloat chosen = " + IN_BOTH_ARMS + BOTH, id="a declaration"),
    pytest.param("float stored = na\nfloat chosen = " + IN_BOTH_ARMS + """both() => [stored, chosen]
[p, q] = request.security(syminfo.tickerid, "60", both())
""", id="in a function"),
    # The price is written as a text here.
    pytest.param("""string said = ""
float chosen = if close > open
    said := str.tostring(close)
    close - open
else
    said := str.tostring(open)
    open - close
[p, q] = request.security(syminfo.tickerid, "60", [str.tonumber(said), chosen])
""", id="a text"),
])
def test_one_request_reads_what_an_arm_stores_and_what_the_selection_gives(lines):
    bars = _shown(lines, ["p", "q", "chosen"], [price for hour in QUARTERS for price in hour],
                  parts=1, chart="15")
    assert bars[3::4] == [[7, 4, 0], [8, 5, 0], [9, 4, 0], [11, 7, 0], [10, 5, 0]]


def test_a_request_sees_only_the_lines_above_its_call():
    # The closes so far, never doubled; the first value, for ever; and each close.
    source = """
var float sum = 0.0
var float first = -1.0
sum := sum + close
last = array.from(close)
p = request.security(syminfo.tickerid, "60", sum)
q = request.security(syminfo.tickerid, "60", first)
r = request.security(syminfo.tickerid, "60", array.get(last, 0))
sum := sum * 2.0
first := close
array.set(last, 0, -1.0)
"""
    assert _at_the_hours_ends(source, ["p", "q", "r"]) == {
        "p": pytest.approx([7, 10, 19, 23, 33]), "q": pytest.approx([-1] * 5),
        "r": pytest.approx(HOURS)}


@pytest.mark.parametrize("beside", ["", """
method never(float this) =>
    [a, b] = g()
    this + a + b
"""], ids=["alone", "beside-a-method-that-no-line-calls"])
def test_a_request_in_a_function_reads_the_scripts_own_lines(beside):
    # A tuple with the sum and with the number of closes in it.
    source = f"""
s = 0.0
n = 0
for v in array.from(close, close[1])
    s := s + v
    n := n + 1
g() => request.security(syminfo.tickerid, "60", [s, n])
{beside}[p, q] = g()
"""
    assert _at_the_hours_ends(source, ["p", "q"]) == {
        "p": pytest.approx(list(SUMS), nan_ok=True), "q": pytest.approx([2] * 5)}


def test_a_list_can_be_asked_for_its_size_ahead_of_the_request():
    # The averages of the closes so far: 7, 10 / 2, 19 / 3, 23 / 4 and 33 / 5.
    # The chart has four closes at the end of the first hour.
    source = """
var seen = array.new<float>()
seen.push(close)
p = seen.size() > 1 ? request.security(syminfo.tickerid, "60", seen.avg()) : na
"""
    assert _at_the_hours_ends(source, ["p"]) == {
        "p": pytest.approx([7, 5, 19 / 3, 5.75, 6.6])}


def test_the_chart_keeps_its_own_values_and_places_its_own_orders():
    # At the end of an hour the chart's last two closes are the same. A quarter
    # has a volume of 1 and an hour one of 4: only the requested bars come to
    # the order, and an order is the chart's to place.
    source = """
s = 0.0
for v in array.from(close, close[1])
    s := s + v
    if volume > 1.0
        strategy.entry("L", strategy.long)
p = request.security(syminfo.tickerid, "60", s)
q = s
r = strategy.opentrades
"""
    assert _at_the_hours_ends(source, ["p", "q", "r"]) == {
        "p": pytest.approx(list(SUMS), nan_ok=True),
        "q": pytest.approx([14, 6, 18, 8, 20]), "r": pytest.approx([0] * 5)}


@pytest.mark.parametrize("trace", ["a.get(0)", "more()"], ids=["reads-the-list", "changes-it"])
def test_the_chart_alone_records_a_trace(trace):
    # The request runs the lines above it that lead to the list. A trace is none of
    # them, also where it changes that list: it stands once, in the chart's calculation.
    cpp = transpile(HEAD + f"""
var a = array.new_float(1, 0.0)
a.set(0, close)
more() =>
    a.push(close)
    a.size()
before = na(a[1]) ? -1.0 : (a[1]).get(0)
p = request.security(syminfo.tickerid, "60", array.get(a[1], 0))
plot(p + before)
// @pf-trace kept={trace}
""")
    assert "_pf_requested_lines_0_();" in cpp
    assert cpp.count("if (trace_enabled_)") == 1


def test_a_requested_function_takes_from_a_list_of_the_requests_and_from_the_charts():
    # Each hour takes the next of thirty values from the list of the requested bars,
    # and each chart bar one from the chart's.
    # expectation corrected: the chart's list keeps all its values -> it loses one a bar,
    # because TradingView works the expression of a request out on the chart, too
    # (recorded; test_a_requests_expression_runs_wherever_its_line_runs has the numbers).
    source = f"""
var hist = array.from({", ".join(map(str, range(1, 31)))})
f() =>
    x = array.pop(hist)
    x
p = request.security(syminfo.tickerid, "60", f())
q = array.size(hist) + array.last(hist) / 100.0
"""
    assert _at_the_hours_ends(source, ["p", "q"]) == {
        "p": pytest.approx([30, 29, 28, 27, 26]),
        "q": pytest.approx([26.26, 22.22, 18.18, 14.14, 10.10])}


# For each row lines of the script, the expression, and its value on each
# quarter of the five hours of ``tests/test_requested_loop_state.py``.
OPEN_HOURS = {
    # Each hour adds its close and 1 to what the hour before left: 0, 8, 12, 22
    # and 27.
    "a_var": ("""
var float total = 0.0
for v in array.from(close, 1.0)
    total := total + v
""", "total", (4, 10, 6, 8, 17, 13, 11, 12, 18, 21, 23, 22, 34, 28, 29, 27, 33, 36, 39, 38)),
    # The same in the price of a point.
    "a_point": ("""
var mark = chart.point.from_index(0, 0.0)
for v in array.from(close, 1.0)
    mark.price := mark.price + v
""", "mark.price",
                (4, 10, 6, 8, 17, 13, 11, 12, 18, 21, 23, 22, 34, 28, 29, 27, 33, 36, 39, 38)),
    # Each hour adds its close twice to 0, 14, 20, 38 and 46.
    "a_list": ("""
var seen = array.new_float()
for i = 0 to 1
    array.push(seen, close)
""", "array.sum(seen)",
               (6, 18, 10, 14, 30, 22, 18, 20, 30, 36, 40, 38, 60, 48, 50, 46, 56, 62, 68, 66)),
    # A close of 4.5 or less gives what the hour before left: nothing, 7, 7, 9 and 9.
    "what_fixnan_keeps": (
        "", "nz(fixnan(close > 4.5 ? close : na), -1)",
        (-1, 9, 5, 7, 8, 7, 7, 7, 5, 8, 10, 9, 11, 5, 6, 9, 5, 8, 11, 10)),
}


@pytest.mark.parametrize("name", list(OPEN_HOURS))
def test_an_open_hour_starts_each_time_from_what_the_hour_before_left(name):
    lines, expression, expected = OPEN_HOURS[name]
    output = _closed_and_open_runs(
        HEAD + lines + f'row = request.security(syminfo.tickerid, "60", {expression}, '
        "lookahead = barmerge.lookahead_on)\nplot(row)\n", f"{name} in an open hour")
    values = {"closed": [], "open": []}
    for line in output.splitlines():
        run, timestamp, closed, _close, value = line.split()
        if run == "open" or closed == "1":
            values[run].append((int(timestamp) // HOUR_MS, float(value)))
    assert values["open"] == [
        (index // 4, pytest.approx(value)) for index, value in enumerate(expected)]
    assert values["closed"] == [
        (hour, pytest.approx(value)) for hour, value in enumerate(expected[3::4])]


@pytest.mark.parametrize("closes, source, expected", [
    # The half hours close at 8, 7, 9 and 2, the hours at 7 and 2. Above 5 that is 8, 7, 9
    # and 9 for the ones, 7 and 7 for the others. Every second bar asks for the hour.
    ((1, 8, 1, 7, 1, 9, 1, 2), """
wanted = bar_index % 2 == 0 ? "30" : "60"
seen = request.security(syminfo.tickerid, wanted, fixnan(close > 5 ? close : na))
""", (NA, NA, 8, 7, 7, 7, 9, 7)),
    # The chart's own last value is 9 when the second hour ends, the hour's is 7.
    ((8, 1, 1, 7, 9, 1, 1, 2), """
kept(float x) => fixnan(x)
mine = kept(close > 5 ? close : na)
plot(mine)
seen = request.security(syminfo.tickerid, "60", kept(close > 5 ? close : na))
""", (NA, NA, NA, 7, 7, 7, 7, 7)),
], ids=["two-timeframes", "the-chart-beside-it"])
def test_fixnan_keeps_a_value_for_each_timeframe(closes, source, expected):
    bars = _shown(source, ["seen"], closes, parts=1, chart="15")
    assert [seen for [seen] in bars] == pytest.approx(list(expected), nan_ok=True)


def test_a_request_that_needs_no_lines_has_none():
    # The evaluator of the request works all of this out by itself.
    cpp = transpile(HEAD + """
var float v = 0.0
v += close
if close > open
    v := v - 1.0
f(float x) => x - x[1]
p = request.security(syminfo.tickerid, "60", ta.sma(close, 2) + v + f(close))
plot(p)
""")
    assert "_pf_requested_" not in cpp


@pytest.mark.parametrize("stop", [
    'runtime.error("No bar of the chart has this volume.")', "a.set(5, close)",
], ids=["an-error-of-the-script", "an-index-out-of-bounds"])
def test_a_request_does_not_run_the_lines_of_a_list_that_it_does_not_read(stop):
    # The script reads the past of its list. The request only counts its own bars, so
    # it needs none of the lines above it. An hour, whose volume is 4, would come to the
    # stop there; a quarter has a volume of 1.
    source = f"""
var a = array.new_float(1, 0.0)
a.set(0, close)
if volume > 1.0
    a.clear()
    {stop}
before = na(a[1]) ? -1.0 : (a[1]).get(0)
plot(before)
counts() =>
    var int n = 0
    n += 1
    n
p = request.security(syminfo.tickerid, "60", counts())
"""
    assert "_pf_requested_lines_" not in transpile(HEAD + source + "plot(p)\n")
    assert _at_the_hours_ends(source, ["p"]) == {"p": pytest.approx([1, 2, 3, 4, 5])}


@pytest.mark.parametrize("line, name", [
    ("    double own(double x) {", "own"),
    ("    static decltype(auto) own(int x) {", "own"),
    ("    std::vector<decltype(a)> own() const { return b; }", "own"),
    ("    decltype(std::make_tuple(std::declval<A&>().x, std::declval<A&>().y)) own() {", "own"),
    ("    std::function<double(int)> own(int x) {", "own"),
    ("    _PFCollectionHistory<decltype(a)> kept{4};", None),
], ids=["a-plain-type", "a-type-with-a-bracket", "on-one-line", "brackets-in-brackets",
        "the-type-of-a-function", "a-member"])
def test_a_function_of_the_class_goes_by_its_own_name(line, name):
    # The first bracket can belong to the type. A member is no function.
    assert _function_name(line) == name


def test_the_function_of_a_request_that_the_script_picks_goes_by_its_own_name():
    # The type of this function is written out, with every value of the request.
    cpp = transpile(HEAD + """
chosen = close > open ? str.tostring(75) : str.tostring(bar_index)
[first, last] = request.security(syminfo.tickerid, chosen, [open, close])
plot(first + last)
""")
    heads = re.findall(r"^ {4}\S.* _runtime_request_\d+\(.*\{$", cpp, re.MULTILINE)
    assert [_function_name(head) for head in heads] == ["_runtime_request_0"]
