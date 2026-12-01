"""#495, #514, #518: requested string history across direct reads and later stores."""

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests._compile import compile_cpp
from tests.test_issue_495_requested_string_history import _requested_values
from tests.test_security_helper_arg_history import _run_requested


@pytest.mark.parametrize("name", [
    "txt", "open", "high", "low", "close", "hl2", "hlc3", "hlcc4", "ohlc4", "volume",
])
def test_later_store_reads_its_own_four_hour_history(name):
    # A different request already has a string ring. The 240-minute evaluator
    # must sample the declaration itself, even though only its later store reads it.
    source = f"""//@version=6
strategy("location of requested history")
string {name} = str.tostring(close)
h() =>
    previous = {name}[2]
    str.length(previous)
kept = request.security(syminfo.tickerid, "60", str.length({name}[1]))
var int held = 0
v = request.security(syminfo.tickerid, "240", held)
held := h()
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
v = request.security(syminfo.tickerid, "240", held)
held := h()
plot(kept + v)
"""
    assert _requested_values(source, sec_id=1, minutes=240)[2:] == [1, 2, 3]


def test_later_store_reads_the_reassigned_string_not_its_initializer():
    # Only the later store needs history. Replaying just the global's seed
    # would give length 1 every hour; chart history would see six-digit closes.
    source = """//@version=6
strategy("reassigned string history in a later store")
string open = "x"
if close != 42
    open := ">" + str.tostring(close)
h() =>
    previous = open[1]
    str.length(previous)
var int held = 0
v = request.security(syminfo.tickerid, "60", held)
held := h()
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
v = request.security(syminfo.tickerid, "240", held + str.length(a))
w = request.security(syminfo.tickerid, "60", close)
counter += 1
a := str.tostring(counter)
if str.length(guardText[1]) > 0
    held := str.length(a[1]) + chartOnly
    other := str.length(b[1])
plot(v + w + other)
"""
    ast = Parser(Lexer(source).tokenize(), source=source).parse()
    requests = Analyzer(ast).analyze().security_calls
    assert [call.mutable_globals for call in requests] == [
        ("a", "chartOnly", "counter", "guardText", "held"), (),
    ]


def test_later_store_does_not_newly_require_replaying_a_top_level_for_in_loop():
    # This builtin already compiled using chart history. A request cannot
    # replay a for...in loop that writes txt; adding it as mutable would refuse.
    source = """//@version=6
strategy("existing loop-written string")
arr = array.from(0, 1)
string txt = ""
for i in arr
    txt := str.tostring(close + i)
h() => str.length(txt[2])
var int held = 0
v = request.security(syminfo.tickerid, "240", held)
held := h()
plot(v)
"""
    result = transpile_full(source, filename="loop.pine")
    compile_cpp(result["cpp"], label="later store with a for-in-written string")
    warnings = [(d.args, d.location.file, d.location.line, d.location.col)
                for d in result["diagnostics"] if d.code == "PF-W3013"]
    assert warnings == [({"object_name": "txt"}, "loop.pine", 7, 22)]


def test_later_store_keeps_chart_history_for_if_with_for_in_loop():
    source = """//@version=6
strategy("store in an if with a for-in loop")
arr = array.from(0, 1)
string txt = ""
if close > open
    for i in arr
        txt := str.tostring(close + i)
h() => str.length(txt[2])
var int held = 0
v = request.security(syminfo.tickerid, "240", held)
held := h()
plot(v)
"""
    assert _four_hour_values_after_warmup(source) == [5, 6, 7]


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
v = request.security(syminfo.tickerid, "240", held)
held := h()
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
v = request.security(syminfo.tickerid, "240", held)
held := h()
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
v = request.security(syminfo.tickerid, "240", held)
held := h()
plot(v)
""", id="value-writes-plain-global"),
])
def test_later_store_keeps_chart_history_for_selection_value(source):
    assert _four_hour_values_after_warmup(source) == [5, 6, 7]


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
def test_direct_read_keeps_chart_history_for_selection_value(source):
    # The request's own expression reads txt[2]. Replaying txt without the
    # store its holder keeps would leave it empty: length 0 in every slot.
    assert _four_hour_values_after_warmup(source) == [5, 6, 7]


def test_direct_read_of_derived_string_keeps_chart_history_for_selection_value():
    # The request reads copy[2], and copy is computed from txt. Replaying
    # copy from a txt that never receives the store its holder keeps reads
    # "!" alone: length 1 in every slot. The requested clock gives 2, 3, 4.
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
    assert _four_hour_values_after_warmup(source) == [6, 7, 8]


def test_direct_read_of_string_from_tuple_declaration_keeps_chart_history():
    # The request reads copy[2]; copy is computed from a, which a tuple
    # declaration takes from pair(txt). Replaying copy from a txt that never
    # receives the store its holder keeps reads "!?" alone: length 2 in every
    # slot. The requested clock gives 3, 4, 5.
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
    values = _four_hour_values_after_warmup(source)
    assert values == [7, 8, 9], (
        f"read {values}; a pass is chart history [7, 8, 9] "
        "(the requested clock reads [3, 4, 5]; a txt that never gets its store, [2, 2, 2])"
    )


def test_direct_read_of_string_stored_from_block_local_keeps_chart_history():
    # The request reads txt[2]; txt's store, inside a top-level if block,
    # takes the block-local loc, which is computed from u. Replaying txt from
    # a u that never receives the store its holder keeps reads "!" alone:
    # length 1 in every slot. The requested clock gives 2, 3, 4.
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
    values = _four_hour_values_after_warmup(source)
    assert values == [6, 7, 8], (
        f"read {values}; a pass is chart history [6, 7, 8] "
        "(the requested clock reads [2, 3, 4]; a u that never gets its store, [1, 1, 1])"
    )


def test_direct_read_keeps_chart_history_when_a_second_store_never_replays():
    # #514 item 1: the request reads txt[2]. One store to txt sits inside the
    # value of k's store, a statement the request replays; the other sits
    # inside the value of the plain holder x, which the request passes over.
    # Replaying with the first store alone gives [1, 2, 3]; the safe fallback
    # keeps chart history [5, 6, 7] (requested clock with both stores is
    # [1, 9, 3], tracked under #517).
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
    values = _four_hour_values_after_warmup(source)
    assert values == [5, 6, 7], (
        f"read {values}; a pass is the chart-history fallback [5, 6, 7]; "
        "requested-clock support for both stores is tracked under #517 "
        "(both stores on the requested clock read [1, 9, 3]; "
        "a txt that gets the replayed store alone reads [1, 2, 3])"
    )


def test_direct_read_keeps_the_request_copy_when_the_request_reads_the_storing_name():
    # The request reads both txt[2] and n. The close store to txt sits inside
    # the value of the plain holder x (passed over); the "down" store sits
    # inside the value of n's store, which the request replays because it
    # reads n itself, and a replayed value may only write a string the request
    # holds. So txt stays in the request and receives "down" but not close.
    # On the requested clock slots 0..3 rise and slot 4 falls, so txt is ""
    # at slots 0..2 and n is 0, 0, 1 at slots 2..4 (known non-TradingView
    # value tracked under #517; both stores on the requested clock give [1, 2, 4]).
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
    values = _four_hour_values_after_warmup(source)
    assert values == [0, 0, 1], (
        f"read {values}; pinned known non-TradingView value (#517), "
        "the request's own txt and n, [0, 0, 1] "
        "(the requested clock with both stores reads [1, 2, 4]; "
        "chart history for txt with the requested n, [5, 6, 8])"
    )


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
v = request.security(syminfo.tickerid, "240", held)
held := a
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
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := txt.shout()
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


def test_direct_read_of_string_from_method_reading_a_global_keeps_chart_history():
    # #518: the request reads copy[2]; copy is the result of the method call
    # txt.shout(), whose body reads the global u. The only store to u sits
    # inside the value of the plain holder x, which the request passes over,
    # so u cannot be replayed and copy keeps chart history. On a rising
    # chart child copy is "!" and the close's digits: lengths 6, 7, 8 in
    # groups 2, 3, 4. Replaying copy without u would read the previous chart
    # bar's u ("102", "1002", "10002"): lengths 4, 5, 6.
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
    values = _four_hour_values_after_warmup(source)
    assert values == [6, 7, 8], (
        f"read {values}; a pass is chart history [6, 7, 8] "
        "(the requested clock reads [2, 3, 4]; a copy replayed by calling the method "
        "on the chart, with the u the previous chart bar left, [4, 5, 6]; "
        "a u that never gets its store, [1, 1, 1])"
    )


def test_blocked_request_reads_chart_string_even_when_another_request_samples_it():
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
v = request.security(syminfo.tickerid, "240", held)
held := h()
plot(hourly + v)
"""
    # The tens digit measures txt alone. The preceding rising chart child
    # wrote "up" to u, contributing 2 in each group.
    assert _four_hour_values_after_warmup(source, sec_id=1) == [52, 62, 72]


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
