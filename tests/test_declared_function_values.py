"""A drawing, an object or a collection declared in a body's last line is its value.

``Level l = Level.new(p)`` as the last statement of a function, or of an arm of
an ``if`` or a ``switch``, gives the same value as a bare ``l`` below it.
"""

import re

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_table_receiver_types import DRIVER, HEADER


LEVEL = "type Level\n    float price\n"
LINE = "line.new(bar_index, y, bar_index + 1, y)"
PRICE = "observed = line.get_price(made, bar_index)\n"


def _observe(body: str) -> str:
    return run_emitted_tu(
        transpile(HEADER + body), DRIVER, opt="-O0", label="declared function values",
    ).strip()


# The last bar has the high 106 and the close 103.
@pytest.mark.parametrize("body, expected", [
    pytest.param(f"make(float y) =>\n    line l = {LINE}\nmade = make(high)\n{PRICE}",
                 "106", id="drawing"),
    pytest.param("make() =>\n    box area = box.new(0, high, 1, low)\n"
                 "made = make()\nobserved = box.get_top(made)\n", "106", id="box"),
    pytest.param(f"{LEVEL}make(float p) =>\n    Level l = Level.new(p)\n"
                 "made = make(close)\nobserved = made.price\n", "103", id="object"),
    pytest.param("make() =>\n    a = array.from(close, high)\n"
                 "made = make()\nobserved = made.sum()\n", "209", id="array"),
    pytest.param("make() =>\n    int[] stamps = array.from(time)\n"
                 "made = make()\nobserved = made.get(0) == time\n", "1", id="array of times"),
    pytest.param("make() =>\n    map<string, float> m = map.new<string, float>()\n"
                 'made = make()\nmade.put("a", close)\nobserved = made.get("a")\n',
                 "103", id="map"),
    pytest.param("make() =>\n    m = matrix.new<float>(1, 1, close)\n"
                 "made = make()\nobserved = made.get(0, 0)\n", "103", id="matrix"),
    pytest.param(f"make(float y) =>\n    line l = na\n    l := {LINE}\nmade = make(high)\n{PRICE}",
                 "106", id="assignment"),
    pytest.param(f"{LEVEL}type Shelf\n    Level level\n"
                 "make(float p) =>\n    s = Shelf.new()\n    s.level := Level.new(p)\n"
                 "made = make(close)\nobserved = made.price\n", "103", id="field"),
    pytest.param(f"{LEVEL}method mark(Level this) =>\n"
                 '    label l = label.new(bar_index, this.price, "x")\n'
                 "level = Level.new(close)\nmade = level.mark()\nobserved = made.get_y()\n",
                 "103", id="method"),
    # A function that ends in the call of another one has the value of that call.
    pytest.param(f"{LEVEL}make(float p) =>\n    Level l = Level.new(p)\n"
                 "wrap(float p) =>\n    make(p)\nouter(float p) =>\n    wrap(p)\n"
                 "made = outer(close)\nobserved = made.price\n", "103", id="wrapper"),
])
def test_a_function_returns_what_its_last_line_declares(body, expected):
    assert _observe(body) == expected


# A table is no value in the C++: such a function runs and returns a number.
# There is one table for each of the three bars, because ``pop`` takes one away.
@pytest.mark.parametrize("pick", [
    pytest.param("pick() =>\n    table t = tables.get(0)\npick()\n", id="declaration"),
    pytest.param("pick() =>\n    table t = tables.get(0)\n    t := tables.pop()\npick()\n",
                 id="assignment"),
    pytest.param("pick() =>\n    tables.get(0)\npick()\n", id="value"),
    pytest.param("pick(string place) =>\n    table.new(place, 1, 1)\npick(position.top_left)\n",
                 id="constructor"),
])
def test_a_function_whose_last_line_is_a_table_runs(pick):
    assert _observe("var tables = array.new<table>(3, table.new(position.top_right, 1, 1))\n"
                    f"{pick}observed = close\n") == "103"


@pytest.mark.parametrize("body, expected", [
    # ``make`` runs twice on each bar: the third bar joins 5 and 6.
    pytest.param("make() =>\n    count.set(0, count.get(0) + 1)\n    a = array.from(count.get(0))\n"
                 "observed = array.concat(make(), make()).first()\n", "5", id="joined"),
    # ``flags`` runs before ``place``: true stands second, and that is the place.
    pytest.param("flags() =>\n    count.set(0, count.get(0) + 1)\n"
                 "    array.from(false, count.get(0) % 2 == 1)\n"
                 "place() =>\n    count.set(0, count.get(0) + 1)\n    1 - count.get(0) % 2\n"
                 "observed = bool(array.get(flags(), place()))\n", "1", id="element"),
])
def test_an_array_a_function_has_just_made_can_be_joined_and_read(body, expected):
    # Only the call holds this array, so what is read from it has to be a value.
    body = f"var count = array.from(0)\n{body}"
    assert "__pf_call_arg_" not in transpile(HEADER + body)
    assert _observe(body) == expected


@pytest.mark.parametrize("body, expected", [
    pytest.param('make(bool up) =>\n    if up\n        label l = label.new(bar_index, high, "x")\n'
                 "made = make(close > 0)\nobserved = label.get_y(made)\n", "106", id="if"),
    # On the last bar the chosen fill starts with the upper line, at 106.
    pytest.param("make() =>\n"
                 "    upper = line.new(0, high, 1, high)\n"
                 "    lower = line.new(0, low, 1, low)\n"
                 "    switch\n"
                 "        close > 102 =>\n"
                 "            linefill band = linefill.new(upper, lower, color.blue)\n"
                 "        =>\n"
                 "            linefill band = linefill.new(lower, upper, color.red)\n"
                 "made = make()\nobserved = line.get_y1(linefill.get_line1(made))\n",
                 "106", id="switch linefill"),
    pytest.param(f"{LEVEL}make(float p) =>\n    switch\n        p > 102 =>\n"
                 "            Level l = Level.new(p)\n        =>\n"
                 "            Level l = Level.new(-p)\n"
                 "made = make(close)\nobserved = made.price\n", "103", id="switch"),
    pytest.param("float[] made = if close > 0\n    float[] a = array.from(close, high)\n"
                 "else\n    float[] a = array.from(low)\nobserved = made.sum()\n",
                 "209", id="variable"),
    # The arm's own ``a`` hides the variable that takes the value.
    pytest.param("make(bool up) =>\n    float[] a = if up\n"
                 "        float[] a = array.from(close, high)\n    a\n"
                 "made = make(close > 0)\nobserved = made.sum()\n", "209", id="same name"),
    # Set once, on the first bar: 101 + 104.
    pytest.param("make(bool up) =>\n    var float[] a = if up\n"
                 "        float[] b = array.from(close, high)\n    a.sum()\n"
                 "observed = make(close > 0)\n", "205", id="var"),
])
def test_an_arm_has_the_value_its_last_line_declares(body, expected):
    assert _observe(body) == expected


BOOK = """type Book
    array<int> stamps
method reset(Book self) =>
    self.stamps := array.new<int>()
wipe(Book book) =>
    book.reset()
var b = Book.new(array.from(1, 2))
"""


@pytest.mark.parametrize("calls, read", [
    pytest.param("b.reset()\n", False, id="alone"),
    pytest.param("for i = 0 to 1\n    b.reset()\n", False, id="alone in a loop"),
    pytest.param("if close > open\n    b.reset()\n", False, id="alone in an arm"),
    pytest.param("wipe(b)\n", False, id="wrapper alone"),
    pytest.param("b.reset()\nx = b.reset()\n", True, id="one of two"),
    pytest.param("x = wipe(b)\n", True, id="wrapper read"),
    pytest.param("int[] x = if close > open\n    b.reset()\nelse\n    array.new<int>()\n",
                 True, id="arm of a value"),
])
def test_an_array_is_copied_out_of_a_function_only_when_a_call_reads_it(calls, read):
    cpp = transpile(HEADER + BOOK + calls)
    (returned, body), = re.findall(
        r"\n    (\S+) _udt_Book_reset\([^\n]*\) \{\n(.*?)\n    \}\n", cpp, re.S)
    last_line = body.splitlines()[-1].strip()
    assert (returned, last_line) == (
        ("std::vector<int>", "return _pf_udt_Book.get(self).stamps;") if read
        else ("double", "return 0.0;"))


def test_an_arm_that_leaves_a_drawing_still_runs_beside_one_that_leaves_none():
    # 99 from the first bar, then 105 and 106.
    assert _observe(f"""var seen = array.new<float>()
draw(float y) =>
    seen.push(y)
    line l = {LINE}
act(bool up) =>
    if up
        draw(high)
    else
        seen.push(low)
act(close > 101)
observed = seen.sum()
""") == "310"
