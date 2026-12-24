"""#495, #514, #518: requested string history across direct reads and stores.

A request works out the lines above it. A request in a function counts every
line of the script, those below the function too: where a test needs a store
that comes later than its request, the request stands in ``past()``.
"""

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests.test_issue_495_requested_string_history import _requested_values
from tests.test_issue_517_request_holder_refusal import assert_holder_refusal
from tests.test_security_helper_arg_history import _run_requested


@pytest.mark.parametrize("name", [
    "txt", "open", "high", "low", "close", "hl2", "hlc3", "hlcc4", "ohlc4", "volume",
])
def test_store_above_the_request_reads_its_own_four_hour_history(name):
    # A different request already has a string ring. The 240-minute evaluator
    # must sample the declaration itself, even though only a store above it reads it.
    source = f"""//@version=6
strategy("location of requested history")
string {name} = str.tostring(close)
h() =>
    previous = {name}[2]
    str.length(previous)
kept = request.security(syminfo.tickerid, "60", str.length({name}[1]))
var int held = 0
held := h()
v = request.security(syminfo.tickerid, "240", held)
plot(kept + v)
"""
    assert _requested_values(source, sec_id=1, minutes=240)[2:] == [1, 2, 3]


def test_builtin_in_later_store_reads_requested_history():
    # This site used to compile but str.length saw a six-digit chart close.
    source = """//@version=6
strategy("string history in a builtin in a later store")
string open = str.tostring(close)
h() => str.length(open[2])
kept = request.security(syminfo.tickerid, "60", str.length(open[1]))
var int held = 0
past() => request.security(syminfo.tickerid, "240", held)
held := h()
v = past()
plot(kept + v)
"""
    assert _requested_values(source, sec_id=1, minutes=240)[2:] == [1, 2, 3]


def test_store_above_the_request_reads_the_reassigned_string_not_its_initializer():
    # Only the store needs history. Replaying just the global's seed
    # would give length 1 every hour; chart history would see six-digit closes.
    source = """//@version=6
strategy("reassigned string history in a store above the request")
string open = "x"
if close != 42
    open := ">" + str.tostring(close)
h() =>
    previous = open[1]
    str.length(previous)
var int held = 0
held := h()
v = request.security(syminfo.tickerid, "60", held)
plot(v)
"""
    # After its possible store the first four strings are ">7", "x",
    # ">316", ">2024". Each value is observed on the following requested bar.
    assert _requested_values(source)[1:] == [2, 1, 4, 5]


def test_only_the_replayed_store_adds_its_dependencies():
    # `a` is already in the request as a current value. Once held's later
    # store runs, its guard (guardText), mutable read (chartOnly), and a's
    # later store dependency (counter) all join. The sibling store to `other`
    # and its read `b` stay outside.
    source = """//@version=6
strategy("string dependencies of replayed stores")
var string a = "seed"
guardText = str.tostring(low)
b = str.tostring(high)
var int counter = 0
var int chartOnly = 0
var int held = 0
var int other = 0
past() => request.security(syminfo.tickerid, "240", held + str.length(a))
w = request.security(syminfo.tickerid, "60", close)
counter += 1
a := str.tostring(counter)
if str.length(guardText[1]) > 0
    held := str.length(a[1]) + chartOnly
    other := str.length(b[1])
v = past()
plot(v + w + other)
"""
    ast = Parser(Lexer(source).tokenize(), source=source).parse()
    requests = Analyzer(ast).analyze().security_calls
    assert [call.mutable_globals for call in requests] == [
        ("a", "chartOnly", "counter", "guardText", "held"), (),
    ]


# Statement replay leaves out a for...in loop, and an if or a switch that gives a
# value. A request in a function that reads what one of them writes runs the
# lines above its call on its own bars instead.
# expectation corrected in the next three: the chart's history (lengths 5, 6, 7,
# with PF-W3013) -> that of the requested bars (1, 2, 3, without it), because the
# lines of a request now run on its own bars.
def test_later_store_reads_requested_history_through_a_top_level_for_in_loop():
    source = """//@version=6
strategy("existing loop-written string")
arr = array.from(0, 1)
string txt = ""
for i in arr
    txt := str.tostring(close + i)
h() => str.length(txt[2])
var int held = 0
past() => request.security(syminfo.tickerid, "240", held)
held := h()
v = past()
plot(v)
"""
    diagnostics = transpile_full(source)["diagnostics"]
    assert [d for d in diagnostics if d.code == "PF-W3013"] == []
    # The last write of a bar is close + 1: "8", "43" and "317".
    assert _four_hour_values_after_warmup(source) == [1, 2, 3]


def test_later_store_reads_requested_history_for_if_with_for_in_loop():
    source = """//@version=6
strategy("store in an if with a for-in loop")
arr = array.from(0, 1)
string txt = ""
if close > open
    for i in arr
        txt := str.tostring(close + i)
h() => str.length(txt[2])
var int held = 0
past() => request.security(syminfo.tickerid, "240", held)
held := h()
v = past()
plot(v)
"""
    assert _four_hour_values_after_warmup(source) == [1, 2, 3]


@pytest.mark.parametrize("source", [
    pytest.param("""//@version=6
strategy("store in an if expression")
string txt = ""
x = if close > open
    txt := str.tostring(close)
    1
else
    0
h() => str.length(txt[2])
var int held = 0
past() => request.security(syminfo.tickerid, "240", held)
held := h()
v = past()
plot(v + x)
""", id="store-in-if-value"),
    pytest.param("""//@version=6
strategy("store in a switch expression")
string txt = ""
x = switch
    close > open =>
        txt := str.tostring(close)
        1
    => 0
h() => str.length(txt[2])
var int held = 0
past() => request.security(syminfo.tickerid, "240", held)
held := h()
v = past()
plot(v + x)
""", id="store-in-switch-value"),
    pytest.param("""//@version=6
strategy("string from an if that writes a plain global")
float last = na
string txt = ""
txt := if close > open
    last := close
    str.tostring(close)
else
    ""
h() => str.length(txt[2])
var int held = 0
past() => request.security(syminfo.tickerid, "240", held)
held := h()
v = past()
plot(v)
""", id="value-writes-plain-global"),
])
def test_later_store_reads_requested_history_for_selection_value(source):
    assert _four_hour_values_after_warmup(source) == [1, 2, 3]


@pytest.mark.parametrize("source", [
    pytest.param("""//@version=6
strategy("direct read, store in an if expression")
string txt = ""
x = if close > open
    txt := str.tostring(close)
    1
else
    0
h() => str.length(txt[2])
v = request.security(syminfo.tickerid, "240", h())
plot(v + x)
""", id="store-in-if-value"),
    pytest.param("""//@version=6
strategy("direct read, store in a switch expression")
string txt = ""
x = switch
    close > open =>
        txt := str.tostring(close)
        1
    => 0
h() => str.length(txt[2])
v = request.security(syminfo.tickerid, "240", h())
plot(v + x)
""", id="store-in-switch-value"),
])
def test_direct_read_of_selection_store_is_refused(source):
    # expectation corrected (TradingView refuses: CE10098, measured 12-01 on the related forms in tests/fixtures/request_replay_tv/README.md, R-B)
    assert_holder_refusal(source, "CE10098", 4, 1)


def test_direct_read_of_derived_string_from_selection_store_is_refused():
    # expectation corrected (TradingView refuses: CE10098, measured 12-01 on the related forms in tests/fixtures/request_replay_tv/README.md, R-B)
    source = """//@version=6
strategy("direct read of a derived string, store in an if expression")
string txt = ""
x = if close > open
    txt := str.tostring(close)
    1
else
    0
string copy = txt + "!"
h() => str.length(copy[2])
v = request.security(syminfo.tickerid, "240", h())
plot(v + x)
"""
    assert_holder_refusal(source, "CE10098", 4, 1)


def test_direct_read_of_string_from_tuple_declaration_is_refused():
    # expectation corrected (TradingView refuses: CE10098, measured 12-01 on the related forms in tests/fixtures/request_replay_tv/README.md, R-B)
    source = """//@version=6
strategy("direct read of a string derived through a tuple declaration")
string txt = ""
x = if close > open
    txt := str.tostring(close)
    1
else
    0
pair(string s) => [s + "!", 1]
[a, n] = pair(txt)
string copy = a + "?"
h() => str.length(copy[2])
v = request.security(syminfo.tickerid, "240", h())
plot(v + x + n)
"""
    assert_holder_refusal(source, "CE10098", 4, 1)


def test_direct_read_of_string_stored_from_block_local_is_refused():
    # expectation corrected (TradingView refuses: CE10098, measured 12-01 on the related forms in tests/fixtures/request_replay_tv/README.md, R-B)
    source = """//@version=6
strategy("direct read of a string stored from a block-local")
string u = ""
x = if close > open
    u := str.tostring(close)
    1
else
    0
string txt = ""
if close != 0
    string loc = u + "!"
    txt := loc
h() => str.length(txt[2])
v = request.security(syminfo.tickerid, "240", h())
plot(v + x)
"""
    assert_holder_refusal(source, "CE10098", 4, 1)


def test_direct_read_from_two_holders_is_refused_at_first_reassignment():
    # expectation corrected (TradingView refuses: CE10173, measured 12-01 on the related forms in tests/fixtures/request_replay_tv/README.md, R-B)
    # #514 item 1, #517: the request reads a name stored in both holders.
    source = """//@version=6
strategy("direct read, one store in a replayed value and one in a holder")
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
plot(v + x + k)
"""
    assert_holder_refusal(source, "CE10173", 5, 1)


def test_direct_read_of_store_in_replayed_and_unreplayed_values_is_refused():
    # expectation corrected (TradingView refuses: CE10098, measured 12-01 on the related forms in tests/fixtures/request_replay_tv/README.md, R-B)
    # #517: the request reads both txt[2] and n.
    source = """//@version=6
strategy("two stores, one inside a replayed value")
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
v = request.security(syminfo.tickerid, "240", h())
plot(v + x)
"""
    assert_holder_refusal(source, "CE10098", 5, 1)


def test_direct_read_of_string_from_overwritten_tuple_name_reads_requested_history():
    # #514 item 2: the request reads copy[2]; copy is computed from a, a name
    # of a tuple declaration that an unconditional store overwrites on every
    # bar. The request never replays the declaration and never needs to: the
    # store always replaces its value. On the requested clock a is "7", "42",
    # "316", so copy[2] has lengths 2, 3, 4.
    source = """//@version=6
strategy("direct read of a string derived from an overwritten tuple name")
pair() => ["seed", 1]
[a, n] = pair()
a := str.tostring(close)
string copy = a + "!"
h() => str.length(copy[2])
v = request.security(syminfo.tickerid, "240", h())
plot(v + n)
"""
    values = _four_hour_values_after_warmup(source)
    assert values == [2, 3, 4], (
        f"read {values}; a pass is the requested clock [2, 3, 4] "
        "(chart history reads [6, 7, 8]; the declaration's value, never overwritten, [5, 5, 5])"
    )


def test_later_store_reads_requested_history_through_a_tuple_name():
    # #514 item 3: held's later store reads a, a name of a tuple declaration
    # whose value reads txt[2] inside pair(). The request replays that store,
    # so the history reached through a is the requested one: txt is "7", "42",
    # "316" on the requested clock, lengths 1, 2, 3.
    source = """//@version=6
strategy("later store reads a tuple name whose value reads string history")
string txt = str.tostring(close)
pair() => [str.length(txt[2]), 1]
[a, n] = pair()
var int held = 0
past() => request.security(syminfo.tickerid, "240", held)
held := a
v = past()
plot(v + n)
"""
    values = _four_hour_values_after_warmup(source)
    assert values == [1, 2, 3], (
        f"read {values}; a pass is the requested clock [1, 2, 3] "
        "(chart history reads [5, 6, 7])"
    )


def test_method_reading_global_in_later_store_replays_requested_clock():
    # #518: held's later store calls txt.shout(), whose method body reads the
    # reassigned global u. Following user method bodies in the dependency walks
    # brings u into the replay set so held reads the requested bar's u ("!7",
    # "!42", "!316": lengths 2, 3, 4) rather than the chart's previous-bar u
    # ("!102", "!1002", "!10002": lengths 4, 5, 6).
    source = """//@version=6
strategy("later store calls a method reading a reassigned global")
string u = "seed"
u := str.tostring(close)
method shout(string s) => s + u
string txt = "!"
var string held = ""
past() => request.security(syminfo.tickerid, "240", str.length(held[2]))
held := txt.shout()
v = past()
plot(v)
"""
    ast = Parser(Lexer(source).tokenize(), source=source).parse()
    requests = Analyzer(ast).analyze().security_calls
    assert [call.mutable_globals for call in requests] == [("held", "u")]
    values = _four_hour_values_after_warmup(source)
    assert values == [2, 3, 4], (
        f"read {values}; a pass is the requested clock [2, 3, 4] "
        "(chart previous-bar u reads [4, 5, 6])"
    )


def test_direct_read_of_string_from_method_reading_reassigned_global_replays_requested_clock():
    # #518: copy is computed by txt.shout(), whose method body reads the
    # reassigned global u. Both copy and u join the replay so copy[2] reads
    # the requested clock ("!7", "!42", "!316": lengths 2, 3, 4).
    source = """//@version=6
strategy("direct read of a string from a method reading a reassigned global")
string u = "seed"
u := str.tostring(close)
method shout(string s) => s + u
string txt = "!"
string copy = txt.shout()
h() => str.length(copy[2])
v = request.security(syminfo.tickerid, "240", h())
plot(v)
"""
    ast = Parser(Lexer(source).tokenize(), source=source).parse()
    requests = Analyzer(ast).analyze().security_calls
    assert [call.mutable_globals for call in requests] == [("copy", "u")]
    values = _four_hour_values_after_warmup(source)
    assert values == [2, 3, 4], (
        f"read {values}; a pass is the requested clock [2, 3, 4] "
        "(chart history reads [6, 7, 8]; un-replayed u reads [4, 5, 6])"
    )


def test_direct_read_of_method_result_from_selection_store_is_refused():
    # expectation corrected (TradingView refuses: CE10098, measured 12-01 on the related forms in tests/fixtures/request_replay_tv/README.md, R-B)
    # #518: the method reads u, whose only store is in the holder.
    source = """//@version=6
strategy("direct read of a string derived through a method that reads a global")
string u = ""
x = if close > open
    u := str.tostring(close)
    1
else
    0
method shout(string s) => s + u
string txt = "!"
string copy = txt.shout()
h() => str.length(copy[2])
v = request.security(syminfo.tickerid, "240", h())
plot(v + x)
"""
    assert_holder_refusal(source, "CE10098", 4, 1)


def test_request_reads_its_own_string_beside_another_request_that_samples_it():
    source = """//@version=6
strategy("two strings on a blocked request")
arr = array.from(1)
string txt = str.tostring(close)
string u = ""
if close > open
    for _i in arr
        u := "up"
hourly = request.security(syminfo.tickerid, "60", str.length(txt[1]))
h() => 10 * str.length(txt[2]) + str.length(u[1])
var int held = 0
past() => request.security(syminfo.tickerid, "240", held)
held := h()
v = past()
plot(hourly + v)
"""
    # The tens digit measures txt alone, two four-hour bars back: "7", "42" and
    # "316". The four-hour bar before rose each time and wrote "up" to u, which
    # contributes 2.
    # expectation corrected: 52, 62, 72 -> 12, 22, 32, the past of the chart's
    # bars -> that of the requested ones, as above.
    assert _four_hour_values_after_warmup(source, sec_id=1) == [12, 22, 32]


def _four_hour_values_after_warmup(source, *, sec_id=0):
    # The first three hourly children rise and write strings of the same
    # length. At the four-hour close, chart txt[2] therefore has that length.
    groups = tuple(
        (start, start + 1, start + 2, final)
        for start, final in ((100, 7), (1000, 42), (10000, 316), (100000, 2024), (1000000, 5))
    )
    rows = _run_requested(transpile(source), {"chart60": (60, groups)},
                          group_minutes=240, sec_id=sec_id)
    completed = [row for row in rows["chart60"] if row.complete]
    actual = [(row.timestamp, row.close) for row in completed]
    expected = [(slot * 240 * 60_000, group[-1]) for slot, group in enumerate(groups)]
    assert actual == expected, f"NOT COMPARED: completed bars {actual}, expected {expected}"
    # In contrast, txt[2] on the requested clock would see closes 7, 42, 316
    # and return lengths 1, 2, 3 in these same three slots.
    return [row.value for row in completed[2:]]


def test_first_requested_missing_string_length_matches_chart_na():
    source = """//@version=6
strategy("first requested missing string")
f_cls(string s) =>
    int n = str.length(s)
    na(n) ? -1 : n
h() =>
    int k = int(time / 3600000) % 3
    string txt = k == 0 ? "a" : k == 1 ? "bb" : "ccc"
    string prev = txt[1]
    int cls = na(prev) ? f_cls(prev) : 1000 + f_cls(prev)
    var int firstCls = na
    if na(firstCls)
        firstCls := cls
    firstCls
string none = na
int a = f_cls(none)
int chartFieldA = a + 2
int c = request.security(syminfo.tickerid, "60", h())
plot(chartFieldA + c)
"""
    # The first hour closes after three earlier chart bars have evaluated A.
    # Add 2 to A so an unwritten chart member cannot stand in for 0.
    rows = _run_requested(
        transpile(source), text_result=True,
        value_expression='std::to_string(chartFieldA) + " " + std::to_string(_req_sec_0)',
    )["chart15"]
    first = [row for row in rows if row.complete and row.timestamp == 0]
    bars = [(row.timestamp, row.close) for row in first]
    assert bars == [(0, 3)], f"NOT COMPARED: first completed hour {bars}, expected [(0, 3)]"
    fields = first[0].value.split()
    assert len(fields) == 2, f"NOT COMPARED: expected fields A and C, got {fields}"
    chart_field, requested_length = map(float, fields)
    assert chart_field == 2  # Field A: str.length(none) == 0.
    assert requested_length == 0  # Field C, slot 0 of the requested evaluator.
