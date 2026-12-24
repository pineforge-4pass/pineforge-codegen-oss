"""Requested reads of a store inside an assigned selection.

See tests/fixtures/request_replay_tv/README.md (R-B) for the TradingView reading with `[2]`.
"""

import pytest

from pineforge_codegen import transpile_full
from tests.test_mixed_void_arm_selection import assert_located_refusal


def assert_holder_refusal(source, tv_code, line, col):
    diagnostic = assert_located_refusal(source, "PF-E5102", line, col)
    assert tv_code in diagnostic.message


@pytest.mark.parametrize("source", (
    pytest.param('''//@version=6
strategy("Requested history from one selection store")
var string txt = ""
var int n = 0
x = if close > open
    txt := str.tostring(close)
    1
else
    0
h() => str.length(txt[2]) + n
v = request.security(syminfo.tickerid, "240", h())
plot(v + x)
''', id="history-read"),
    pytest.param('''//@version=6
strategy("Requested current value from one selection store")
var string txt = ""
var int n = 0
x = if close > open
    txt := str.tostring(close)
    1
else
    0
h() => str.length(txt) + n
v = request.security(syminfo.tickerid, "240", h())
plot(v + x)
''', id="plain-read"),
))
def test_requested_read_of_one_selection_store_is_refused(source):
    assert_holder_refusal(source, "CE10098", 5, 1)


IN_BOTH_ARMS = """if close > open
    stored := close
    close - open
else
    stored := open
    open - close
"""


# TradingView runs a script whose request reads what the ``if`` gives as well, where the ``if``
# declares its variable with a type and both arms store (R-G). These forms aren't recorded, so
# the refusal speaks of PineForge alone.
@pytest.mark.parametrize("line, lines", (
    pytest.param(4, "chosen = " + IN_BOTH_ARMS, id="a declaration without a type"),
    pytest.param(5, "float chosen = 0.0\nchosen := " + IN_BOTH_ARMS, id="an assignment"),
    pytest.param(4, "float chosen = " + IN_BOTH_ARMS.replace("    stored := open\n", ""),
                 id="a store in one arm"),
    pytest.param(4, """float chosen = switch
    close > open =>
        stored := close
        close - open
    =>
        stored := open
        open - close
""", id="a switch"),
))
def test_a_request_for_a_store_and_the_value_needs_the_form_that_is_recorded(line, lines):
    diagnostic = assert_located_refusal(f'''//@version=6
strategy("Requested store and value of one selection")
float stored = na
{lines}[a, b] = request.security(syminfo.tickerid, "60", [stored, chosen])
plot(chosen)
''', "PF-E3129", line, 1)
    assert "TradingView" not in diagnostic.message


@pytest.mark.parametrize("source", (
    pytest.param('''//@version=6
strategy("Request reads the holder's variable only")
var string txt = ""
var int n = 0
x = if close > open
    txt := str.tostring(close)
    1
else
    0
n := if close < open
    txt := "down"
    n + 1
else
    n
h() => n
v = request.security(syminfo.tickerid, "240", h())
plot(v + x)
''', id="request-reads-only-holder"),
    pytest.param('''//@version=6
strategy("Script reads the stored string")
var string txt = ""
var int n = 0
x = if close > open
    txt := str.tostring(close)
    1
else
    0
n := if close < open
    txt := "down"
    n + 1
else
    n
h() => str.length(txt[2]) + n
v = h()
plot(v + x)
''', id="script-level-read"),
    pytest.param('''//@version=6
strategy("Store followed by an arm value")
var string t = ""
x = if close > open
    t := str.tostring(close)
    1
else
    0
plot(x)
''', id="selection-alone"),
    pytest.param('''//@version=6
strategy("Unused holders with rising and falling arms")
var string txt = ""
var int k = 0
k := if close > open
    txt := str.tostring(close)
    1
else
    0
x = if close < open
    txt := "down"
    1
else
    0
h() => str.length(txt[2])
v = request.security(syminfo.tickerid, "240", h())
plot(v)
''', id="unused-holders-on-price-direction"),
    pytest.param('''//@version=6
strategy("Unused holders with two string stores")
var string txt = ""
var int k = 0
k := if close > open
    txt := str.tostring(close)
    1
else
    0
x = if close == 42
    txt := "forty-two"
    1
else
    0
h() => str.length(txt[2])
v = request.security(syminfo.tickerid, "240", h())
plot(v)
''', id="unused-declaration-and-reassignment"),
    pytest.param('''//@version=6
strategy("Unused holder with one string store")
string txt = ""
x = if close > open
    txt := str.tostring(close)
    1
else
    0
h() => str.length(txt[2])
v = request.security(syminfo.tickerid, "240", h())
plot(v)
''', id="unused-declaration"),
))
def test_selection_store_control_compiles(source):
    result = transpile_full(source)
    assert result["cpp"]
    assert all(d.code != "PF-E5102" for d in result["diagnostics"])
