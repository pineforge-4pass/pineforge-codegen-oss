"""A function's local history must not advance the script's history."""

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.helpers import cpp_code_only
from tests._compile import run_emitted_tu
from tests._series_sma_oracle import per_bar_driver, per_bar_rows


_HEADER = '//@version=6\nstrategy("Separate histories")\n'
_SCRIPT = "int tick = bar_index % 3\n"
_FUNCTION = """previousTime() =>
    int {local} = time
    {local}[1]
"""
_CALL = "difference = previousTime() - time[1]\n"
_READ = "prior = tick[1]\n"
_INSIDE = """int prior = na
if bar_index > 0
    prior := tick[1]
"""


def _sources(body):
    for local in ("stamp", "tick"):
        yield _HEADER + body.format(local=local) + "plot(prior)\n"


def _rows(source, members, bars=5):
    driver = per_bar_driver(members, closes=(1,) * bars)
    output = run_emitted_tu(transpile(source), driver, opt="-O0", label=source)
    return per_bar_rows(output, len(members), bars)


def test_one_write_per_bar_to_the_script_history():
    # One declaration on the chart, one push site even when the function
    # also declares a tick. Recalculations replace that same slot.
    for source in _sources(_SCRIPT + _FUNCTION + _CALL + _INSIDE):
        cpp = cpp_code_only(transpile(source))
        assert len(re.findall(r"\btick\.push\(", cpp)) == 1
        assert len(re.findall(r"\btick\.update\(", cpp)) == 1
        assert "tick[1]" in cpp


@pytest.mark.parametrize("body", [
    pytest.param(_SCRIPT + _FUNCTION + _CALL + _INSIDE, id="if"),
    pytest.param(_SCRIPT + _FUNCTION + _INSIDE + _CALL, id="if-before-call"),
    pytest.param(_SCRIPT + _FUNCTION + _CALL + _READ, id="top-level"),
    pytest.param(_SCRIPT + _FUNCTION + _READ + _CALL, id="top-level-before-call"),
    pytest.param("var int tick = 0\ntick := bar_index % 3\n" + _FUNCTION + _CALL + _INSIDE,
                 id="script-var"),
    pytest.param(_SCRIPT + """previousTime() =>
    var int {local} = na
    {local} := time
    {local}[1]
""" + _CALL + _INSIDE, id="function-var"),
    pytest.param(_SCRIPT + """previousTime() =>
    int result = na
    if close > 0
        var int {local} = time
        {local} := time
        result := {local}[1]
    result
""" + _CALL + _INSIDE, id="function-block-var"),
])
def test_script_and_function_read_their_own_previous_bar(body):
    # On bars 1 through 4 the chart cycles through 1, 2, 0, 1. Its previous
    # values are 0, 1, 2, 0. The function's previous time equals time[1].
    for source in _sources(body):
        rows = _rows(source, ("tick", "prior", "difference"))
        assert rows[1:] == [(1, 0, 0), (2, 1, 0), (0, 2, 0), (1, 0, 0)], source


def test_a_call_on_either_side_of_the_read():
    # Both calls see the previous bar's time. The second adds a millisecond.
    body = _SCRIPT + """previousTime(int offset) =>
    int {local} = time + offset
    {local}[1]
earlier = previousTime(0) - time[1]
prior = tick[1]
later = previousTime(1) - time[1]
"""
    for source in _sources(body):
        rows = _rows(source, ("prior", "earlier", "later"))
        assert rows[1:] == [(0, 0, 1), (1, 0, 1), (2, 0, 1), (0, 0, 1)], source


@pytest.mark.parametrize("before", [True, False])
def test_request_reads_the_previous_requested_bar(before):
    read = 'prior = request.security(syminfo.tickerid, "2", tick[1])\n'
    for source in _sources(_SCRIPT + _FUNCTION + (_CALL + read if before else read + _CALL)):
        # Two one-minute bars per requested bar. At the closes of requested
        # bars 1 through 4 the previous requested indices are 0, 1, 2, 3.
        rows = _rows(source, ("prior", "difference"), bars=10)
        assert rows[3::2] == [(0, 0), (1, 0), (2, 0), (0, 0)], source


def test_a_shared_spelling_does_not_change_the_history_type():
    # The last bar's index is 4, so [1] refers to index 3 in each expression.
    # Convert text only after reading it, and observe the missing int with na().
    body = """string word = str.tostring(bar_index + 1)
number() =>
    float word{suffix} = bar_index - 0.5
    word{suffix}[1]
textValue() =>
    string item = str.tostring(bar_index)
    item[1]
realValue() =>
    float item{suffix} = bar_index + 0.5
    item{suffix}[1]
var int missing = na
amount() =>
    float missing{suffix} = bar_index + 1.5
    missing{suffix}[1]
int whole = bar_index % 2
digits() =>
    string whole{suffix} = str.tostring(bar_index + 2)
    whole{suffix}[1]
a = str.tonumber(word[1])
b = number()
c = str.tonumber(textValue())
d = realValue()
e = na(missing[1])
f = amount()
g = whole[1]
h = str.tonumber(digits())
plot(a)
"""
    for suffix in ("Local", ""):
        source = _HEADER + body.format(suffix=suffix)
        assert _rows(source, tuple("abcdefgh"))[-1] == (4, 2.5, 3, 3.5, 1, 4.5, 1, 5), source
