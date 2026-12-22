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


def _mark_histories(cpp):
    return set(re.findall(r"Series<[^;]*>\s+(mark\w*)(?:\{\d+\})?;", cpp_code_only(cpp)))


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


def test_shared_method_history_of_whole_numbers_stays_64_bits_wide():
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
    assert re.findall(r"Series<([^;]*)>\s+mark__pfhist\d+\b", cpp) == ["int64_t"] * 2


def test_shared_method_history_in_a_request_gets_a_name_of_its_own():
    cpp = cpp_code_only(transpile("""//@version=6
strategy("Method history in a request")
method prior(float self) =>
    mark = self
    mark[1]
mark = close > open ? 1.0 : 0.0
read() => mark
before = request.security(syminfo.tickerid, "60", close.prior())
seen = read()
plot(before + seen)
"""))
    evaluator = cpp[cpp.index("void _eval_security_0("):cpp.index("void evaluate_security(")]
    assert re.search(r"_req_sec_0 = _udt_float_prior(_cs\d+)?\(bar\.close\);", evaluator)
    assert _mark_histories(cpp) == {"mark__pfhist1"}
    # The script's variable is a plain value, which read() returns.
    assert "double mark = 0.0;" in cpp
    assert "return mark;" in cpp


def test_a_note_calls_a_private_history_by_its_written_name():
    source = _CELL + _PRIOR + _MARK + _READ
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    Analyzer(program).analyze()
    assert authored_callable_text(program, "mark__pfhist1[1]") == "mark[1]"
