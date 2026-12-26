"""The expression of a request reads a variable of the function that holds it.

``f() =>`` / ``twice = close * 2`` / ``request.security(..., "60", twice)``
asks for ``close * 2`` on the 60-minute bars. The function that computes a
request's expression is not ``f``, so the generated C++ has to work ``twice``
out there, by the lines of ``f`` above the request. The counter of a loop has no
one value for the request and is refused at its place.
"""

import pytest

from pineforge_codegen import CompileError, transpile
from tests._compile import run_emitted_tu
from tests.test_empty_symbol_request import DRIVER
from tests.test_security_series_timeframe import requested_body


HEADER = '//@version=6\nstrategy("variables of a function")\n'


def _ask(expression: str, timeframe: str = "15") -> str:
    return f'request.security(syminfo.tickerid, "{timeframe}", {expression})\n'


# The driver's three 15-minute bars start at midnight. They open at 100, 101
# and 102 and close at 101, 102 and 103; it prints ``observed`` after the last.
@pytest.mark.parametrize("body, expected", [
    # 103 * 2.
    pytest.param("f() =>\n    twice = close * 2\n    " + _ask("twice")
                 + "observed = f()\n", "206", id="value"),
    # 102 + 103. Pine takes a method only when its body reads the first parameter.
    pytest.param("method raised(float price) =>\n    both = price + close\n    " + _ask("both")
                 + "observed = open.raised()\n", "205", id="in a method"),
    # 102 * 2 + 1: each variable stands for what it holds.
    pytest.param("f() =>\n    twice = open * 2\n    more = twice + 1\n    " + _ask("more")
                 + "observed = f()\n", "205", id="through another variable"),
    # The argument is the open: 102 + 1.
    pytest.param("f(price) =>\n    more = price + 1\n    " + _ask("more")
                 + "observed = f(open)\n", "103", id="reads a parameter"),
    # 103 * 2 - 102 * 2.
    pytest.param("f() =>\n    twice = close * 2\n    step = twice - twice[1]\n    " + _ask("step")
                 + "observed = f()\n", "2", id="reads an earlier value"),
    # The three bars fill one bar of 45 minutes: the count is 1 there and 3 on
    # the chart. TradingView counts the requested bars; its recording is
    # replayed in test_e2e_security_bar_index.py.
    pytest.param("f() =>\n    count = bar_index + 1\n    " + _ask("count", "45")
                 + "observed = f()\n", "1", id="counts the requested bars"),
    # Every bar closes 1 above its open: (1 + 2) * 10. The function that asks
    # twice is asked for as well.
    pytest.param("f() =>\n    gain = " + _ask("close - open") + "    more = " + _ask("gain + 2")
                 + "    more * 10\nobserved = " + _ask("f()"), "30", id="holds a request"),
    # 103 * 2 + 1.
    pytest.param("f() =>\n    twice = close * 2\n    twice := twice + 1\n    " + _ask("twice")
                 + "observed = f()\n", "207", id="written again"),
    # 103 * 2.
    pytest.param("pair() => [close * 2, open]\nf() =>\n    [twice, first] = pair()\n    "
                 + _ask("twice") + "observed = f()\n", "206", id="element of a tuple"),
    # The highest close, 103, and the 1 of ``g`` after three more: 103 + 4. Each
    # function keeps a ``top`` of its own.
    pytest.param("f() =>\n    var float top = 0.0\n    top := math.max(top, close)\n    "
                 + _ask("top") + "g() =>\n    var float top = 1.0\n    top += 1\n    top\n"
                 "observed = f() + g()\n", "107", id="kept by two functions"),
    # The half hour that is over closes at 102, above 0. So k is 1 and not the 2 of the script,
    # and that is the close of the bar before.
    pytest.param("k = 2\nf(int k) => " + _ask("close[k]") + "g(string frame) => "
                 "f(request.security(syminfo.tickerid, frame, close) > 0 ? 1 : 2)\n"
                 'observed = g("30")\n', "102", id="an offset that another request decides"),
])
def test_a_request_reads_a_variable_of_its_function(body, expected):
    out = run_emitted_tu(transpile(HEADER + body), DRIVER.replace("SETUP", ""), opt="-O0",
                         label="variable of the requesting function")
    assert out.strip() == expected


def test_chart_history_in_the_choice_does_not_supply_the_requested_value():
    cpp = transpile(HEADER + """reading() =>
    int shift = bar_index % 11
    span = shift > shift[1] ? "180" : "300"
    request.security(syminfo.tickerid, span, shift + 2)
value = reading()
if value > 8
    strategy.entry("Long", strategy.long)
""")
    # Only the choice reads the chart's history. Each expression counts
    # its own bars, as if it had been written directly in the request.
    for site in (0, 1):
        body = requested_body(cpp, site)
        assert f"_sec{site}_bar_index_" in body and "shift" not in body


def test_chosen_timeframe_counts_requested_bars_inside_a_function():
    source = HEADER + """reading(string span) =>
    int shift = bar_index % 11
    request.security(syminfo.tickerid, span, shift + 2)
span = volume > volume[1] ? "180" : "300"
value = reading(span)
if value > 8
    strategy.entry("Long", strategy.long)
"""
    # Volume rises and falls on alternate bars. Run long enough for both
    # requested bar counts to wrap around at eleven.
    driver = r"""
#include <iostream>
struct Chart : GeneratedStrategy {
    void on_source_bar(const pineforge::Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::cout << span << ' ' << value << '\n';
    }
};
int main() {
    Chart strategy;
    pineforge::Bar bars[240];
    for (int i = 0; i < 240; ++i)
        bars[i] = {100, 102, 99, 101, 10.0 + i % 2, 1704067200000LL + i * 900000LL};
    strategy.run(bars, 240, "15", "15");
    if (!strategy.last_error().empty()) throw std::runtime_error(strategy.last_error());
}
"""
    def rows(script):
        out = run_emitted_tu(transpile(script), driver, opt="-O0", label="chosen timeframe")
        result = [line.split() for line in out.splitlines()]
        assert len(result) == 240, f"NOT COMPARED: expected 240 chart bars, got {len(result)}"
        return result

    actual = rows(source)
    expected = rows(source.replace("shift + 2", "bar_index % 11 + 2"))
    assert [span for span, _ in expected] == ["300", "180"] * 120
    assert len({value for _, value in expected}) > 2
    assert actual == expected


# TradingView refuses a loop's own variable in the expression of a request (recorded on
# 2026-12-24, CE10052): "Cannot use loop variables or mutable variables from a loop's local scope
# as "expression" arguments in "request.*()" calls."
# A variable of the script with the counter's name does not stand for it.
@pytest.mark.parametrize("above", ["", "i = 2\n", "i = input.int(2)\n"])
@pytest.mark.parametrize("expression", ["close * i", "close[i]"])
def test_the_counter_of_a_loop_is_refused_at_its_place(above, expression):
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + above + "observed = 0.0\nfor i = 1 to 3\n    observed += "
                  + _ask(expression))
    [found] = refused.value.diagnostics
    # expectation corrected: "the payload reads 'i' on the chart's bar" -> PF-E3130, because the
    # refusal says now that TradingView refuses it as well, and what to write instead.
    assert (found.code, found.args, found.location.line) == (
        "PF-E3130", {"name": "i"}, 5 + above.count("\n"))


@pytest.mark.parametrize("loop, name", [
    pytest.param("for part in array.from(1.0, 2.0)\n    observed += " + _ask("close * part"),
                 "part", id="an element"),
    pytest.param("for [at, part] in array.from(1.0, 2.0)\n    observed += " + _ask("close * at"),
                 "at", id="an index"),
    pytest.param("for i = 1 to 3\n    observed += " + _ask(_ask("close * i").strip()),
                 "i", id="in a request inside another one"),
    # Only the run knows which timeframe comes, so the request opens where its line is reached.
    pytest.param('for [at, frame] in array.from("15", "30")\n    observed += '
                 "request.security(syminfo.tickerid, frame, close * at)\n",
                 "at", id="beside a timeframe of the same loop"),
])
def test_every_variable_of_a_loop_is_refused_in_a_request(loop, name):
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + "observed = 0.0\n" + loop)
    [found] = refused.value.diagnostics
    assert (found.code, found.args, found.location.line) == ("PF-E3130", {"name": name}, 5)


@pytest.mark.parametrize("above, below", [
    pytest.param("", "", id="of the script"),
    pytest.param("f() =>\n", "    observed\nseen = f()\n", id="in a function"),
])
def test_a_local_worked_out_from_the_counter_is_refused_as_the_counter_is(above, below):
    # Each pass declares it once. TradingView refuses it, too (recorded on 2026-12-24, CE10052).
    loop = ("observed = 0.0\nfor i = 1 to 3\n    scaled = close * i\n    twice = scaled * 2\n"
            "    observed += " + _ask("twice"))
    if above:
        loop = "".join(f"    {line}\n" for line in loop.splitlines())
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + above + loop + below)
    [found] = refused.value.diagnostics
    assert (found.code, found.args, found.location.line) == (
        "PF-E3130", {"name": "twice"}, 7 + above.count("\n"))


# The lines of a loop above a request that reads ``name``. TradingView refuses what they change as
# it refuses the counter (recorded on 2026-12-24, CE10052, but for the while loop).
@pytest.mark.parametrize("above, name", [
    pytest.param("    v := close * turn\n", "v", id="a value from the counter"),
    pytest.param("    v += close\n", "v", id="a sum"),
    pytest.param("    if close > 0\n        v += close\n", "v", id="in an if"),
    pytest.param("    for step = 1 to 2\n        v += close\n", "v", id="in an inner loop"),
    pytest.param("    v += close\n    mine = v * 1.0\n", "mine", id="through a name of the pass"),
    pytest.param("    mine = close\n    mine += close\n", "mine", id="a name of the pass itself"),
    # expectation corrected: "the payload reads 'mine' on the chart's bar" -> PF-E3130, because
    # TradingView refuses the name that takes its value ahead of the change, too.
    pytest.param("    mine = v + close\n    v += close\n", "mine",
                 id="a name with its value from ahead of the change"),
    pytest.param("    while v < 9\n        v += 1\n", "v", id="in a while loop"),
])
@pytest.mark.parametrize("head, tail", [
    pytest.param("", "", id="of the script"),
    pytest.param("f() =>\n", "    observed\nseen = f()\n", id="of a function"),
])
def test_what_a_loop_changes_above_a_request_is_refused_in_it(above, name, head, tail):
    # expectation corrected: "the payload reads 'total' on the chart's bar" -> PF-E3130 for a sum
    # of a function, because TradingView's answer is recorded by now.
    lines = f"v = 0.0\nobserved = 0.0\nfor turn = 1 to 2\n{above}    observed += {_ask(name)}"
    if head:
        lines = "".join(f"    {line}\n" for line in lines.splitlines())
    lines = head + lines + tail
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + lines)
    [found] = refused.value.diagnostics
    assert (found.code, found.args) == ("PF-E3130", {"name": name})
    assert "request.security" in (HEADER + lines).splitlines()[found.location.line - 1]


@pytest.mark.parametrize("head, tail", [
    pytest.param("", "", id="of the script"),
    pytest.param("f() =>\n", "    observed\nseen = f()\n", id="of a function"),
])
def test_what_an_arm_ahead_of_a_request_changes_in_a_loop_is_refused_in_it(head, tail):
    # expectation corrected: "request.security mutable global rebinding does not support top-level
    # loops" -> PF-E3130, because TradingView refuses this as it refuses a change in the request's
    # own block (recorded for a function).
    lines = ("v = close\nobserved = 0.0\nfor turn = 1 to 2\n    if turn == 1\n        v += close\n"
             "    else\n        observed := " + _ask("v"))
    if head:
        lines = "".join(f"    {line}\n" for line in lines.splitlines())
    lines = head + lines + tail
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + lines)
    [found] = refused.value.diagnostics
    assert (found.code, found.args) == ("PF-E3130", {"name": "v"})
    assert "request.security" in (HEADER + lines).splitlines()[found.location.line - 1]


# What a loop changes in a list or an object above a request. For each row the lines ahead of the
# loop, those above the request in it, what is added up there, and the name at which it is refused.
# TradingView refuses the first two rows as it refuses a variable that the loop changes (CE10052).
# expectation corrected: a value with a warning (PF-W3021, in the last row PF-W3020), or a refusal
# in other words -> PF-E3130, because of that.
@pytest.mark.parametrize("ahead, change, added, name", [
    pytest.param("kept = array.new<int>()\n", "kept.push(turn)", _ask("kept.size()"), "kept",
                 id="a list"),
    pytest.param("type Box\n    int count = 0\nvar Box own = Box.new()\n", "own.count += 1",
                 _ask("own.count"), "own.count", id="a field"),
    pytest.param("kept = map.new<string, int>()\n", 'kept.put("a", turn)', _ask('kept.get("a")'),
                 "kept", id="a map"),
    pytest.param("kept = matrix.new<int>(1, 1, 0)\n", "matrix.set(kept, 0, 0, turn)",
                 _ask("matrix.get(kept, 0, 0)"), "kept", id="a matrix"),
    pytest.param("type Box\n    array<int> parts\nvar Box own = Box.new(array.new<int>())\n",
                 "own.parts.push(turn)", _ask("own.parts.size()"), "own.parts",
                 id="a list in a field"),
    pytest.param("kept = array.new<int>()\nfills(array<int> list) =>\n    list.push(1)\n"
                 "    list.size()\n", "fills(kept)", _ask("kept.size()"), "kept",
                 id="a list that a function fills"),
    pytest.param("kept = array.new<int>()\n", "size = kept.size()\n    kept.push(turn)",
                 _ask("size"), "size", id="a number that was taken out of a list"),
    pytest.param("kept = array.new<int>()\nasks(int x) => " + _ask("x"), "kept.push(turn)",
                 "asks(kept.size())\n", "kept", id="handed to a function that asks for it"),
])
def test_what_a_loop_changes_in_a_list_or_an_object_is_refused_in_a_request(
        ahead, change, added, name):
    lines = f"{ahead}observed = 0.0\nfor turn = 1 to 2\n    {change}\n    observed += {added}"
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + lines)
    [found] = refused.value.diagnostics
    assert (found.code, found.args, found.location.line, found.location.col) == (
        "PF-E3130", {"name": name}, (HEADER + lines).count("\n"),
        lines.splitlines()[-1].rindex(name) + 1)


# A call in the loop is refused as its function's request would be there, on TradingView too
# (recorded on 2026-12-24 for the first three rows, CE10052): at the variable that the call hands
# to the request, or at the call where the request reads the variable itself.
@pytest.mark.parametrize("asks, call, name, place", [
    pytest.param("asks(float x) => " + _ask("x"), "asks(v)", "v", "v)", id="a sum"),
    pytest.param("asks() => " + _ask("v"), "asks()", "v", "asks", id="read by the function"),
    pytest.param("asks(float x) => " + _ask("x"), "asks(close * turn)", "turn", "turn)",
                 id="the counter"),
    pytest.param("asks(float x) =>\n    more = x + 1\n    " + _ask("more")
                 + "hands(float y) => asks(y)\n", "hands(v)", "v", "v)",
                 id="through two functions"),
    pytest.param("asks() => " + _ask("v") + "hands() => asks()\n", "hands()", "v", "hands",
                 id="read by a function behind another one"),
    pytest.param("method asks(float x) => " + _ask("x"), "v.asks()", "v", "v.", id="a method"),
])
def test_what_a_loop_changes_is_refused_where_a_call_takes_it_to_a_request(
        asks, call, name, place):
    lines = (f"v = 0.0\n{asks}observed = 0.0\nfor turn = 1 to 2\n    v += close\n"
             f"    observed += {call}\n")
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + lines)
    [found] = refused.value.diagnostics
    assert (found.code, found.args, found.location.line, found.location.col) == (
        "PF-E3130", {"name": name}, (HEADER + lines).count("\n"),
        lines.splitlines()[-1].rindex(place) + 1)


@pytest.mark.parametrize("called", [
    pytest.param("held() => v * 1.0\n", id="by the function"),
    pytest.param("inner() => v\nheld() => inner() * 1.0\n", id="behind a second function"),
])
def test_a_function_reads_what_a_loop_has_changed_with_the_charts_value_of_each_pass(called):
    # expectation corrected: PF-E3133 -> the value, because TradingView gives the chart's value in
    # each pass. The hour is open for all three bars and has given nothing yet: 103 of the first
    # pass and 206 of the second one come from the chart.
    out = run_emitted_tu(transpile(
        HEADER + "v = 0.0\n" + called + "observed = 0.0\nfor turn = 1 to 2\n    v += close\n"
        "    observed += " + _ask("held()", "60")),
        DRIVER.replace("SETUP", ""), opt="-O0", label="a request that reads a loop's variable")
    assert out.strip() == "309"


@pytest.mark.parametrize("called", [
    pytest.param("held() => v * close\n", id="in one expression"),
    pytest.param("held() =>\n    price = close\n    v * price\n", id="in a line of its own"),
])
def test_what_a_loop_changes_is_refused_in_other_words_where_a_function_reads_a_price_beside_it(
        called):
    # It isn't recorded which bar TradingView takes the price from.
    lines = ("v = 0.0\n" + called + "observed = 0.0\nfor turn = 1 to 2\n    v += close\n"
             "    observed += " + _ask("held()"))
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + lines)
    [found] = refused.value.diagnostics
    assert (found.code, found.args, found.location.line, found.location.col) == (
        "PF-E3133", {"name": "v"}, (HEADER + lines).count("\n"), len("    observed += ") + 1)


def test_a_var_that_a_loop_changes_is_refused_where_only_a_called_function_reads_it():
    # TradingView refuses it, too (CE10052), as if the request named the variable itself. Without
    # ``var`` the same function has the chart's value of each pass.
    lines = ("var v = 0.0\nheld() => v\nobserved = 0.0\nfor turn = 1 to 2\n    v += close\n"
             "    observed += " + _ask("held()"))
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + lines)
    [found] = refused.value.diagnostics
    assert (found.code, found.args, found.location.line) == (
        "PF-E3133", {"name": "v"}, (HEADER + lines).count("\n"))


def test_a_function_whose_request_calls_a_reader_of_what_a_loop_changes_runs_as_before():
    # No recording yet. Each of the two passes gets what the loop has left on the bar before: twice
    # its close of 102.
    out = run_emitted_tu(transpile(
        HEADER + "v = 0.0\nheld() => v * 1.0\nasks() => " + _ask("held()")
        + "observed = 0.0\nfor turn = 1 to 2\n    v += close\n    observed += asks()\n"),
        DRIVER.replace("SETUP", ""), opt="-O0", label="a reader of what a loop changes")
    assert out.strip() == "408"


def test_a_field_that_a_function_writes_in_the_loop_above_a_request_is_refused_in_it():
    # Recorded on TradingView on 2026-12-24, for an object that the script keeps: CE10052 at its
    # name.
    lines = ("type Box\n    int count = 0\nvar Box own = Box.new()\nadd(Box box) =>\n"
             "    box.count += 1\n    box.count\nobserved = 0\nfor turn = 0 to 1\n    add(own)\n"
             "    observed := " + _ask("own.count"))
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + lines)
    [found] = refused.value.diagnostics
    assert (found.code, found.args, found.location.line, found.location.col) == (
        "PF-E3130", {"name": "own.count"}, (HEADER + lines).count("\n"),
        lines.splitlines()[-1].index("own.count") + 1)


def test_a_parameter_without_a_value_is_refused_beside_a_variable_of_its_name():
    # The argument makes a request, and a parameter decides what that one asks for.
    # expectation corrected: a function hands it in -> a method does, whose line calls another
    # method. Such a function gives the value now ("an offset that another request decides" above).
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + "k = 2\nasked(int k) => " + _ask("close[k]")
                  + "method back(float price) => price > 0 ? 1 : 2\n"
                  "method hands(string frame) =>\n"
                  "    price = request.security(syminfo.tickerid, frame, close)\n"
                  '    asked(price.back())\nhalf = "30"\nobserved = half.hands()\n')
    [found] = refused.value.diagnostics
    assert found.location.line == 4
    assert found.message.startswith(
        "PineForge cannot evaluate the argument for parameter 'k' of 'asked' on the requested bars")
