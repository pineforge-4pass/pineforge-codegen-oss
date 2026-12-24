"""A callable's history belongs to its declaration and written call path."""

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.analyzer.callable_history_names import authored_callable_text
from pineforge_codegen.codegen.helpers import cpp_code_only
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests.test_method_written_callsite_lifecycle import _driver
from tests.test_runtime_var_initialization import _compile_and_run


def _history_members(cpp):
    return set(re.findall(r"Series<double>\s+(\w+)(?:\{\d+\})?;", cpp))


def _written_history(cpp, value):
    return set(re.findall(
        rf"(\w+)\.(?:push|update)\(current_bar_\.{value}\);", cpp,
    ))


@pytest.mark.parametrize("local,other", [("x", "y"), ("sample", "previous")])
def test_same_named_callable_history_locals_match_renamed_control(local, other):
    def source(second):
        return f"""//@version=6
strategy("Local history")
closeChange() =>
    {local} = close
    {local} - {local}[1]
openChange() =>
    {second} = open
    {second} - {second}[1]
a = closeChange()
b = openChange()
plot(a)
plot(b)
"""

    cpp = cpp_code_only(transpile(source(local)))
    control = cpp_code_only(transpile(source(other)))
    close = _written_history(cpp, "close")
    opening = _written_history(cpp, "open")
    assert len(close) == len(opening) == 1
    assert close.isdisjoint(opening)
    assert close | opening <= _history_members(cpp)
    for member in close | opening:
        assert f"{member}[0]" in cpp
        assert f"{member}[1]" in cpp

    def normalize(text, histories):
        for value, placeholder in (("close", "CLOSE_HISTORY"), ("open", "OPEN_HISTORY")):
            for member in _written_history(text, value):
                histories[member] = placeholder
        # Compare the actual writes and reads, independent of private spelling.
        return [
            re.sub(r"\b\w+\b", lambda m: histories.get(m[0], m[0]), line.strip())
            for line in text.splitlines()
            if any(re.search(rf"\b{member}\b", line) for member in histories)
            and ("return " in line or re.search(r"\.(push|update)\(", line))
        ]

    assert normalize(cpp, {}) == normalize(control, {})


@pytest.mark.parametrize("name", ["x", "sample"])
def test_callable_history_shadow_keeps_global_and_initializer_binding(name):
    cpp = cpp_code_only(transpile(f"""//@version=6
strategy("Global and local history")
{name} = close
delta() =>
    {name} = {name} + open
    {name} - {name}[1]
a = delta()
prior = {name}[1]
if prior > a
    strategy.entry("L", strategy.long)
"""))
    members = _history_members(cpp)
    assert name in members
    local = next(member for member in members if "__pfhist" in member)
    assert local != name
    assert re.search(rf"{local}\.(?:push|update)\(\({name}\[0\] \+ current_bar_\.open\)\);", cpp)
    assert f"{local}[1]" in cpp
    assert f"{name}[1]" in cpp


@pytest.mark.parametrize("calls", [
    "a = first()\nb = first()\nc = second()\n",
    "wrapper() => first()\na = wrapper()\nb = wrapper()\nc = second()\n",
])
def test_declaration_histories_keep_distinct_call_site_clones(calls):
    cpp = cpp_code_only(transpile("""//@version=6
strategy("Call paths")
first() =>
    sample = close
    sample - sample[1]
second() =>
    sample = open
    sample - sample[1]
""" + calls))
    close = _written_history(cpp, "close")
    opening = _written_history(cpp, "open")
    assert len(close) == 2
    assert len(opening) == 1
    assert close.isdisjoint(opening)
    assert close | opening <= _history_members(cpp)
    for member in close | opening:
        assert f"{member}[1]" in cpp


def test_private_callable_history_storage_preserves_each_scalar_family():
    cpp = cpp_code_only(transpile("""//@version=6
strategy("Scalar history types")
number() =>
    sample = close
    nz(sample[1])
text() =>
    sample = str.tostring(open)
    sample[1]
a = number()
b = text()
"""))
    assert "Series<double> sample__pfhist1;" in cpp
    assert "Series<std::string> sample__pfhist2;" in cpp
    assert "sample__pfhist1[1]" in cpp
    assert "sample__pfhist2[1]" in cpp


def test_private_history_names_avoid_authored_bases_and_clone_spellings():
    cpp = cpp_code_only(transpile("""//@version=6
strategy("Private names")
sample__pfhist1 = input.float(2.0)
sample__pfhist2_cs1 = input.float(3.0)
first() =>
    sample = close
    sample - sample[1]
second() =>
    sample = open
    sample - sample[1]
a = first()
b = first()
c = second()
plot(sample__pfhist1 + sample__pfhist2_cs1 + a + b + c)
"""))
    histories = _written_history(cpp, "close") | _written_history(cpp, "open")
    assert len(histories) >= 3
    assert histories.isdisjoint({"sample__pfhist1", "sample__pfhist2_cs1"})
    assert histories <= _history_members(cpp)


# Each declaration keeps a history of its own (docs/PUBLIC_CONTRACT.md). The
# driver's three bars open at 1, 2, 3 and close at 15, 25, 35; every expected
# value below is the one after the last bar.
_CELL = """//@version=6
strategy("Method history")
type Cell
    float value = 0.0
"""
_PRIOR = """method prior(Cell this) =>
    mark = this.value
    mark[1]
"""
# Functions and methods read the script's variable (recorded on TradingView:
# fixtures/lexical_scope/name_resolution, accept_outer_before_shadow and
# accept_method). 35 > 3, so it is 1.
_MARK = "mark = close > open ? 1.0 : 0.0\n"
_READ = """read() => mark
cell = Cell.new(close)
before = cell.prior()
seen = read()
plot(before + seen)
"""


def _mark_buffers(cpp):
    """The buffers the class keeps for a ``mark``, and what each one holds."""
    return {name: held for held, name in re.findall(
        r"Series<([^;]*)>\s+(mark\w*)(?:\{\d+\})?;", cpp_code_only(cpp))}


def _mark_histories(cpp):
    return set(_mark_buffers(cpp))


@pytest.mark.parametrize("source,histories,outputs,values", [
    # The cell held 25 one bar back.
    pytest.param(_CELL + _PRIOR + _MARK + _READ, {"mark__pfhist1"},
                 ["before", "seen"], "25.0 1.0\n", id="script-variable-below"),
    pytest.param(_CELL + _MARK + _PRIOR + _READ, {"mark__pfhist1"},
                 ["before", "seen"], "25.0 1.0\n", id="script-variable-above"),
    # The variable holds an object: the cell of one bar back holds 25.
    pytest.param(_CELL + """method prior(Cell this) =>
    mark = Cell.new(this.value)
    na(mark[1]) ? 0.0 : (mark[1]).value
""" + _MARK + _READ, {"mark__pfhist1"},
                 ["before", "seen"], "25.0 1.0\n", id="object"),
    # 35 - 25, and 70 - 50.
    pytest.param(_CELL + """method rise(Cell this) =>
    mark = this.value
    mark - mark[1]
method twice(Cell this) =>
    mark = this.value * 2
    mark - mark[1]
cell = Cell.new(close)
first = cell.rise()
second = cell.twice()
plot(first + second)
""", {"mark__pfhist1", "mark__pfhist2"},
                 ["first", "second"], "10.0 20.0\n", id="two-methods"),
    # The function's variable keeps its spelling: 3 - 2, and 35 - 25.
    pytest.param(_CELL + """openRise() =>
    mark = open
    mark - mark[1]
method rise(Cell this) =>
    mark = this.value
    mark - mark[1]
cell = Cell.new(close)
first = openRise()
second = cell.rise()
plot(first + second)
""", {"mark", "mark__pfhist1"},
                 ["first", "second"], "1.0 10.0\n", id="function-and-method"),
    # Each written call keeps a buffer of its own: 25, and 2.
    pytest.param(_CELL + _PRIOR + _MARK + """upper = Cell.new(close)
lower = Cell.new(open)
first = upper.prior()
second = lower.prior()
plot(first + second + mark)
""", {"mark__pfhist1", "mark__pfhist1_cs1"},
                 ["first", "second"], "25.0 2.0\n", id="two-objects"),
    # Nothing else is named mark, so the spelling stays.
    pytest.param(_CELL + _PRIOR + """cell = Cell.new(close)
before = cell.prior()
plot(before)
""", {"mark"}, ["before"], "25.0\n", id="not-shared"),
])
def test_shared_method_history_gets_a_name_of_its_own(source, histories, outputs, values):
    cpp = transpile(source)
    assert _mark_histories(cpp) == histories
    assert _compile_and_run(cpp + _driver(outputs, split_ohlc=True)) == values


def test_shared_method_histories_of_a_time_and_a_bar_number_hold_all_their_bits():
    # A trade's time is in milliseconds since 1970, too large for 32 bits.
    cpp = cpp_code_only(transpile(_CELL + """method opened(Cell this) =>
    held = this.value
    mark = strategy.closedtrades.entry_time(0)
    mark[1]
method count(Cell this) =>
    held = this.value
    mark = bar_index
    mark[1]
cell = Cell.new(close)
plot(cell.opened() + cell.count())
"""))
    # expectation corrected: 64 bits -> a double for the time, because a trade that isn't there
    # has none (docs/reference/known-codegen-quirks.md, 9). The bar's number is always there.
    assert re.findall(r"Series<([^;]*)>\s+mark__pfhist\d+\b", cpp) == ["double", "int64_t"]


def test_shared_method_history_in_a_request_gets_a_name_of_its_own():
    written = transpile("""//@version=6
strategy("Method history in a request")
method prior(float self) =>
    mark = self
    mark[1]
mark = close > open ? 1.0 : 0.0
read() => mark
before = request.security(syminfo.tickerid, "60", close.prior())
seen = read()
plot(before + seen)
""")
    evaluator = written[
        written.index("void _eval_security_0("):written.index("void evaluate_security(")]
    # The method runs on the requested bar: its ``mark`` is that bar's close, and
    # the request reads what it was one requested bar back.
    own, = set(re.findall(r'"(_sec0_float_prior_\d+_mark__pfhist1)"', evaluator))
    assert re.search(rf'"{own}".*\.push\(bar\.close\);', evaluator)
    assert re.search(rf'_req_sec_0 = .*"{own}".*\[1\]', evaluator)
    cpp = cpp_code_only(written)
    assert _mark_histories(cpp) == {"mark__pfhist1"}
    # The script's variable is a plain value, which read() returns.
    assert "double mark = 0.0;" in cpp
    assert "return mark;" in cpp


def test_a_note_calls_a_private_history_by_its_written_name():
    source = _CELL + _PRIOR + _MARK + _READ
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    Analyzer(program).analyze()
    assert authored_callable_text(program, "mark__pfhist1[1]") == "mark[1]"


# Wherever a declaration stands, its history has a buffer of its own. It goes by
# the chart's bars, and a bar that skips the block shows the value given last
# (docs/PUBLIC_CONTRACT.md; test_variable_history_by_bars.py skips bars). This
# block runs once a bar.
@pytest.mark.parametrize("value,read,held,expected", [
    pytest.param("bar_index", "nz(mark[1])", "int64_t", "1.0", id="whole-number"),
    pytest.param("close", "nz(mark[1])", "double", "25.0", id="float"),
    # 25 is below 30, and 35 is not.
    pytest.param("close < 30", "mark[1] ? 1.0 : 0.0", "bool", "1.0", id="bool"),
    pytest.param("str.tostring(open)", "nz(str.tonumber(mark[1]))", "std::string",
                 "2.0", id="string"),
    # One bar back the close was 25, below 30. The red of that color is 0x19 = 25.
    pytest.param("close < 30 ? #190000 : #230000",
                 "na(mark[1]) ? 0.0 : color.r(mark[1])", "int64_t", "25.0",
                 id="color"),
    pytest.param("label.new(bar_index, close)",
                 "na(mark[1]) ? 0.0 : label.get_y(mark[1])", "Label", "25.0",
                 id="drawing"),
    pytest.param("Cell.new(close)", "na(mark[1]) ? 0.0 : (mark[1]).value",
                 "::pfudt::pf_safe_Cell", "25.0", id="object"),
])
def test_a_history_in_a_block_has_the_type_of_its_declaration(value, read, held, expected):
    cpp = transpile(_CELL + f"""inner() =>
    float kept = 0.0
    for i = 0 to 0
        mark = {value}
        kept := {read}
    kept
other() =>
    mark = open
    nz(mark[1])
one = inner()
two = other()
plot(one + two)
""")
    assert _mark_buffers(cpp) == {"mark__pfhist1": held, "mark__pfhist2": "double"}
    assert _compile_and_run(
        cpp + _driver(["one", "two"], split_ohlc=True)) == f"{expected} 2.0\n"


_PAIR = """pair() => [close, open]
left() =>
    [mark, _] = pair()
    mark[1]
"""
_RIGHT = """right() =>
    mark = open
    mark[1]
"""


# close is above open on all three bars, so a block below that condition runs
# once a bar.
@pytest.mark.parametrize("source,buffers,outputs,values", [
    # 25 and 2.
    pytest.param("""left() =>
    float seen = na
    if close > open
        mark = close
        seen := mark[1]
    seen
right() =>
    float seen = na
    if close > open
        mark = open
        seen := mark[1]
    seen
one = left()
two = right()
plot(one + two)
""", {"mark__pfhist1": "double", "mark__pfhist2": "double"},
                 ["one", "two"], "25.0 2.0\n", id="blocks-of-two-functions"),
    # The first arm runs on the first bar and on the third: one bar back its
    # variable still holds 15. The other arm runs once, so its variable has
    # nothing one bar back.
    pytest.param("""var float one = 0.0
var float two = 0.0
if bar_index % 2 == 0
    mark = close
    one := nz(mark[1])
else
    mark = open
    two := nz(mark[1], 7.0)
plot(one + two)
""", {"mark__pfhist1": "double", "mark__pfhist2": "double"},
                 ["one", "two"], "15.0 7.0\n", id="two-arms-of-an-if"),
    # The same two arms as a function's value.
    pytest.param("""pick() =>
    switch
        bar_index % 2 == 0 =>
            mark = close
            nz(mark[1])
        =>
            mark = open
            nz(mark[1])
one = pick()
plot(one)
""", {"mark__pfhist1": "double", "mark__pfhist2": "double"},
                 ["one"], "15.0\n", id="two-arms-of-a-switch"),
    # 25 * 100 + 2.
    pytest.param("""walk() =>
    float seen = 0.0
    for i = 0 to 0
        mark = close
        seen := nz(mark[1])
    mark = open
    seen * 100 + mark[1]
one = walk()
plot(one)
""", {"mark__pfhist1": "double", "mark__pfhist2": "double"},
                 ["one"], "2502.0\n", id="loop-body-and-below-it"),
    pytest.param(_PAIR + _RIGHT + """one = left()
two = right()
plot(one + two)
""", {"mark__pfhist1": "double", "mark__pfhist2": "double"},
                 ["one", "two"], "25.0 2.0\n", id="tuple"),
    # A parameter keeps the written name. 25 * 100, and the block's 2 * 2.
    pytest.param("""blend(float mark) =>
    float seen = 0.0
    if close > open
        mark = open * 2
        seen := nz(mark[1])
    mark[1] * 100 + seen
one = blend(close)
plot(one)
""", {"mark": "double", "mark__pfhist1": "double"},
                 ["one"], "2504.0\n", id="parameter-and-block"),
    pytest.param("""left(float mark) => mark[1]
""" + _RIGHT + """one = left(close)
two = right()
plot(one + two)
""", {"mark": "double", "mark__pfhist1": "double"},
                 ["one", "two"], "25.0 2.0\n", id="parameter-and-function"),
    # Beside a method's variable the block's keeps the written name.
    pytest.param("""method prior(Cell this) =>
    float seen = na
    if this.value > 0
        mark = this.value
        seen := mark[1]
    seen
cell = Cell.new(close)
one = cell.prior()
var float two = 0.0
if close > open
    mark = open
    two := nz(mark[1])
plot(one + two)
""", {"mark": "double", "mark__pfhist1": "double"},
                 ["one", "two"], "25.0 2.0\n", id="method-and-block"),
    # The outer variable has no history: 25 * 100, and the 3 of this bar.
    pytest.param("""walk() =>
    mark = open
    float seen = 0.0
    if close > open
        mark = close
        seen := nz(mark[1])
    seen * 100 + mark
one = walk()
plot(one)
""", {"mark__pfhist1": "double"},
                 ["one"], "2503.0\n", id="block-below-a-plain-variable"),
    # The second block's has none: 25, and the 3 of this bar.
    pytest.param("""var float one = 0.0
var float two = 0.0
if close > open
    mark = close
    one := nz(mark[1])
if close > open
    mark = open
    two := mark
plot(one + two)
""", {"mark__pfhist1": "double"},
                 ["one", "two"], "25.0 3.0\n", id="block-beside-a-plain-variable"),
    # The block's text does not make the function's numbers a text.
    pytest.param("""left() =>
    mark = close
    mark[1]
one = left()
var string note = ""
if close > open
    mark = str.tostring(open)
    note := mark
plot(one)
""", {"mark": "double"}, ["one"], "25.0\n", id="function-beside-a-text"),
    # Below its loop the function reads the script's variable: 35 * 2, and
    # 25 * 2 one bar back.
    # expectation corrected here and in the next row: a buffer for the loop's own variable
    # -> none, because TradingView refuses to read its past (test_loop_variable_scope.py).
    pytest.param("""mark = close * 2
walk() =>
    float total = 0.0
    for mark in array.from(close, open)
        total += mark
    mark
one = walk()
two = mark[1]
plot(one + two)
""", {"mark": "double"}, ["one", "two"], "70.0 50.0\n", id="loop-variable"),
    # The sum of 1 and 2, one bar back, stays beside the loop.
    pytest.param("""var float mark = 0.0
mark += open
float total = 0.0
for mark in array.from(close, low)
    total += mark
one = mark[1]
plot(one + total)
""", {"mark": "double"}, ["one"], "3.0\n", id="loop-variable-beside-a-var"),
    # Two written calls have two buffers: 25 and 2, and the block's 2 * 10.
    pytest.param("""prior(float value) =>
    float seen = na
    if value > 0
        mark = value
        seen := mark[1]
    seen
one = prior(close)
two = prior(open)
var float three = 0.0
if close > open
    mark = low * 10
    three := nz(mark[1])
plot(one + two + three)
""", {"mark__pfhist1": "double", "mark__pfhist1_cs1": "double", "mark__pfhist2": "double"},
                 ["one", "two", "three"], "25.0 2.0 20.0\n", id="two-written-calls"),
    # 25, and the 3 the block's map holds.
    pytest.param("""var float two = 0.0
if close > open
    mark = map.new<string, float>()
    mark.put("now", open)
    two := mark.get("now")
""" + _PAIR + """one = left()
plot(one + two)
""", {"mark__pfhist1": "double"}, ["one", "two"], "25.0 3.0\n", id="tuple-beside-a-map"),
    # Nothing else is named mark, so the name stays.
    pytest.param("""var float one = 0.0
for i = 0 to 0
    mark = str.tostring(open)
    one := nz(str.tonumber(mark[1]))
plot(one)
""", {"mark": "std::string"}, ["one"], "2.0\n", id="text-in-a-loop"),
])
def test_each_declaration_keeps_a_history_of_its_own(source, buffers, outputs, values):
    cpp = transpile(_CELL + source)
    assert _mark_buffers(cpp) == buffers
    assert _compile_and_run(cpp + _driver(outputs, split_ohlc=True)) == values


# The sums of the opens are 1, 3 and 6, so one bar back stands nothing, 1, 3.
_SUM_IN_A_BLOCK = """if close > open
    var float mark = 0.0
    mark += open
    seen := seen * 100 + nz(mark[1])
"""
_SUM_IN_A_METHOD = """method total(Cell this) =>
    var float mark = 0.0
    mark += this.value
    mark[1]
cell = Cell.new(open)
prior = cell.total()
seen := seen * 100 + nz(prior)
"""
_SUM_IN_A_FUNCTIONS_BLOCK = """total(float step) =>
    float prior = na
    if step > 0
        var float mark = 0.0
        mark += step
        prior := mark[1]
    prior
one = total(open)
seen := seen * 100 + nz(one)
"""
_MAP = """var mark = map.new<string, float>()
mark.put("held", 7.0)
two = mark.get("held")
plot(two)
"""


# A ``var`` keeps a history of its own too (docs/PUBLIC_CONTRACT.md). ``seen``
# holds what every one of the three bars reads one bar back, two digits a bar:
# 103 is 00, 01 and 03.
@pytest.mark.parametrize("source,buffers,outputs,values", [
    pytest.param("mark = close\n" + _SUM_IN_A_BLOCK + "plot(mark)\n",
                 {"mark__pfhist1": "double"}, ["seen", "mark"], "103.0 35.0\n",
                 id="block-over-a-variable"),
    # The script's own sums are 11, 13 and 16.
    pytest.param("var float mark = 10.0\nmark += open\n" + _SUM_IN_A_BLOCK
                 + "two = mark[1]\nplot(two)\n",
                 {"mark": "double", "mark__pfhist1": "double"},
                 ["seen", "two"], "103.0 13.0\n", id="block-over-a-var"),
    # The text is 1, 11 and 111: 00, 01 and 11.
    pytest.param("""mark = close
if close > open
    var string mark = ""
    mark += "1"
    seen := seen * 100 + nz(str.tonumber(mark[1]))
plot(mark)
""", {"mark__pfhist1": "std::string"}, ["seen", "mark"], "111.0 35.0\n",
                 id="text-in-a-block"),
    # The second written call sums the closes, 15, 40 and 75, in a copy of its own.
    pytest.param("mark = close\n" + _SUM_IN_A_FUNCTIONS_BLOCK
                 + "two = total(close)\nplot(two + mark)\n",
                 {"mark__pfhist1": "double", "mark__pfhist1_cs1": "double"},
                 ["seen", "two", "mark"], "103.0 40.0 35.0\n",
                 id="block-of-a-function"),
    pytest.param("mark = close\n" + _SUM_IN_A_METHOD + "plot(mark)\n",
                 {"mark__pfhist1": "double"}, ["seen", "mark"], "103.0 35.0\n",
                 id="method-over-a-variable"),
    pytest.param(_MAP + _SUM_IN_A_BLOCK, {"mark__pfhist1": "double"},
                 ["seen", "two"], "103.0 7.0\n", id="block-over-a-map"),
    pytest.param(_MAP + _SUM_IN_A_METHOD, {"mark__pfhist1": "double"},
                 ["seen", "two"], "103.0 7.0\n", id="method-over-a-map"),
    pytest.param(_SUM_IN_A_FUNCTIONS_BLOCK + _MAP, {"mark__pfhist1": "double"},
                 ["seen", "two"], "103.0 7.0\n", id="block-of-a-function-above-a-map"),
    # A parameter keeps the written name, and the map gives way. One bar back
    # the close was nothing, 15 and 25; the map holds the open.
    pytest.param("""prior(float mark) => mark[1]
keep(float now) =>
    var mark = map.new<string, float>()
    mark.put("held", now)
    mark.get("held")
one = prior(close)
two = keep(open)
seen := seen * 100 + nz(one)
plot(two)
""", {"mark": "double"}, ["seen", "two"], "1525.0 3.0\n", id="parameter-beside-a-map"),
    pytest.param("""prior(float mark) => mark[1]
method keep(Cell this) =>
    var mark = map.new<string, float>()
    mark.put("held", this.value)
    mark.get("held")
cell = Cell.new(open)
one = prior(close)
two = cell.keep()
seen := seen * 100 + nz(one)
plot(two)
""", {"mark": "double"}, ["seen", "two"], "1525.0 3.0\n",
                 id="parameter-beside-a-map-of-a-method"),
])
def test_a_var_keeps_a_history_of_its_own(source, buffers, outputs, values):
    cpp = transpile(_CELL + "var float seen = 0.0\n" + source)
    assert _mark_buffers(cpp) == buffers
    assert _compile_and_run(cpp + _driver(outputs, split_ohlc=True)) == values


def test_an_input_with_a_private_history_keeps_its_written_key():
    # TradingView gives an input without a title the name of its variable.
    cpp = transpile(_CELL + """held() =>
    mark = input.float(1.5)
    mark[1]
method scaled(Cell this) =>
    mark = input.float(1.5)
    this.value * mark[1]
""" + _RIGHT + """cell = Cell.new(close)
one = held()
two = right()
three = cell.scaled()
plot(one + two + three)
""")
    assert _mark_histories(cpp) == {"mark__pfhist1", "mark__pfhist2", "mark__pfhist3"}
    assert set(re.findall(r'get_input_double\("(\w+)",', cpp)) == {"mark"}
    # 1.5, 2 and 35 * 1.5.
    assert _compile_and_run(
        cpp + _driver(["one", "two", "three"], split_ohlc=True)) == "1.5 2.0 52.5\n"


def test_a_constant_of_a_namespace_stays_below_a_private_history_of_its_name():
    cpp = transpile(_CELL + """left() =>
    size = close
    size[1] + str.length(size.small)
right() =>
    size = open
    size[1]
one = left()
two = right()
plot(one + two)
""")
    assert {"size__pfhist1", "size__pfhist2"} <= _history_members(cpp)
    # 25 and the five letters of "small", and 2.
    assert _compile_and_run(cpp + _driver(["one", "two"], split_ohlc=True)) == "30.0 2.0\n"
