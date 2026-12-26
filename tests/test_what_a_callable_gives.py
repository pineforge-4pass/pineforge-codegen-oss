"""A function or a method gives what its last line gives, whatever that line is.

One value or several: written there, chosen by an ``if`` or a ``switch``, given
by another function, a method, a request or a ``ta.*`` function, left by a
declaration or by a loop. A method answers as a function does.
"""

from __future__ import annotations

from textwrap import indent

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_common_type_of_choice_arms import DRIVER


# The driver's bars close at 102, 102, 98 and 98. An average over one bar is
# the value itself, and its deviation is 0, so both bands lie on it.
HEADER = """//@version=6
strategy("What a callable gives")
type Holder
    float v
pair(float v) => [v + 1, v > 100 ? 1 : 2]
bands(float v) => ta.bb(v, 1, 2)
method both(Holder this) => [this.v + 1, this.v > 100 ? 1 : 2]
held = Holder.new(close)
"""

# Each of them gives v + 1, then 1 above 100 and 2 below it.
TWO_VALUES = {
    "written": "[v + 1, v > 100 ? 1 : 2]\n",
    "chosen": """if v > 100
    [v + 1, 1]
else
    [v + 1, 2]
""",
    "chosen_with_a_call": """switch
    v > 100 => [103.0, 1]
    => pair(v)
""",
    "function": "pair(v)\n",
    "method": "inner = Holder.new(v)\ninner.both()\n",
    "request": "request.security(syminfo.tickerid, timeframe.period, "
               "[close + 1, close > 100 ? 1 : 2])\n",
    "declared": "[p, q] = pair(v)\n",
    "declared_from_a_method": "inner = Holder.new(v)\n[p, q] = inner.both()\n",
    "declared_from_a_choice": """[p, q] = if v > 100
    pair(v)
else
    [99.0, 2]
""",
    "loop": """for i = 0 to 1
    [v + i, v > 100 ? 1 : 2]
""",
}

# Each of them gives v three times.
THREE_VALUES = {
    "ta": "ta.bb(v, 1, 2)\n",
    "ta_in_a_function": "bands(v)\n",
    "ta_in_a_request": "request.security(syminfo.tickerid, timeframe.period, "
                       "ta.bb(close, 1, 2))\n",
    "ta_declared": "[p, q, r] = bands(v)\n",
    "ta_beside_others": """if v > 100
    ta.bb(v, 1, 2)
else if v < 0
    [na, na, na]
else
    [v, v, v]
""",
}


def _run(script: str) -> list[str]:
    return run_emitted_tu(
        transpile(HEADER + script), DRIVER, opt="-O0", label="what a callable gives",
    ).split()


@pytest.mark.parametrize("definition, call", [
    pytest.param("{name}(float v) =>\n{lines}", "{name}(close)", id="function"),
    pytest.param("method {name}(Holder this) =>\n    float v = this.v\n{lines}",
                 "held.{name}()", id="method"),
])
@pytest.mark.parametrize("last_lines, size, shown", [
    pytest.param(TWO_VALUES, 2, "103,1,99,2", id="two-values"),
    pytest.param(THREE_VALUES, 3, "102,102,102,98,98,98", id="ta-result"),
])
def test_every_last_line_gives_its_values(definition, call, last_lines, size, shown):
    # Read on the last bar: three bars back the close was 102, one bar back 98.
    script, readings = "", []
    for last_line, lines in last_lines.items():
        name = f"gives_{last_line}"
        names = [f"{name}_{place}" for place in range(size)]
        script += definition.format(name=name, lines=indent(lines, "    "))
        script += f"[{', '.join(names)}] = {call.format(name=name)}\n"
        readings.append(' + "," + '.join(
            f"str.tostring({item}[{back}])" for back in (3, 1) for item in names))
    seen = _run(script + "seen = " + ' + " " + '.join(readings) + "\n")
    assert dict(zip(last_lines, seen, strict=True)) == dict.fromkeys(last_lines, shown)


def test_a_request_gives_what_the_callable_in_it_gives():
    # The bar before the last closed at 98: twice that is 196, one more 99.
    assert _run("""method twice(float this) => [this * 2, this > 100 ? 1 : 2]
declared(float v) =>
    [p, q] = pair(v)
source = close * 1.0
[a, b] = request.security(syminfo.tickerid, timeframe.period, source.twice())
[c, d] = request.security(syminfo.tickerid, timeframe.period, declared(close))
[e, f, g] = request.security(syminfo.tickerid, timeframe.period, bands(close))
[middle, upper, lower] = bands(close)
above = request.security(syminfo.tickerid, timeframe.period, upper + 1)
first = str.tostring(a[1]) + " " + str.tostring(b[1])
second = str.tostring(c[1]) + " " + str.tostring(d[1])
third = str.tostring(e[1]) + " " + str.tostring(f[1]) + " " + str.tostring(g[1])
seen = first + " " + second + " " + third + " " + str.tostring(above[1])
""") == ["196", "2", "99", "2", "98", "98", "98", "99"]


def test_a_value_read_from_a_list_or_a_map_keeps_its_type():
    assert _run("""method opening(array<string> this) => this.get(0)
method amount(map<string, int> this, string name) => this.get(name)
named(array<string> list) =>
    word = list.get(1)
words = array.from("first", "second")
counts = map.new<string, int>()
counts.put("kept", 3)
known = str.tostring(counts.amount("kept"))
unknown = na(counts.amount("none")) ? "missing" : "number"
seen = words.opening() + " " + named(words) + " " + known + " " + unknown
""") == ["first", "second", "3", "missing"]


def test_a_function_gives_the_text_of_a_label():
    assert _run("""caption(label mark) => mark.get_text()
titled(label mark) => label.get_text(mark)
method words(label this) =>
    this.get_text()
mark = label.new(bar_index, high, "yes")
seen = caption(mark) + " " + titled(mark) + " " + mark.words()
""") == ["yes", "yes", "yes"]


def test_a_loop_gives_the_text_of_its_last_pass():
    # The last bar closes at 98, and two passes add 2 to it.
    assert _run("""joined(int n) =>
    digits = ""
    for i = 1 to n
        digits += str.tostring(i)
read(array<string> list) =>
    for i = 0 to 1
        list.get(i)
named(int n) =>
    for i = 1 to n
        part = "p" + str.tostring(i)
        part
method counted(Holder this, int n) =>
    i = 0
    while i < n
        i += 1
        str.tostring(this.v + i)
chosen(float v) =>
    word = if v > 0
        for i = 1 to 2
            "pass" + str.tostring(i)
    else
        "none"
    word
one = joined(3) + " " + read(array.from("a", "b")) + " " + named(2)
seen = one + " " + held.counted(2) + " " + chosen(close)
""") == ["123", "b", "p2", "100", "pass2"]


def test_a_text_declared_in_the_first_arm_stays_a_text():
    assert _run("""titled(float v) =>
    first = if v < 100
        word = "under"
    else
        "over"
    second = if v < 100
        word = "below"
        word
    else
        "above"
    first + " " + second
seen = titled(close)
""") == ["under", "below"]


def test_a_chosen_text_and_a_chosen_list_keep_their_types():
    assert _run("""labelled(float v) =>
    if v > 100
        ["up", array.from(v, 1.0)]
    else
        ["down", array.from(v)]
[word, list] = labelled(close)
var string seen = ""
seen := seen + word + str.tostring(list.size()) + " "
""") == ["up2", "up2", "down1", "down1"]
