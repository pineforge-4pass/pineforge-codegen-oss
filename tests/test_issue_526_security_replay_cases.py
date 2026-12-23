"""Measure request.security replay cases, warnings, and unread controls (#526).

Each row mirrors tests/test_issue_520_requested_string_history.py on the same
five-group four-hour feed (hourly children closing at start, start + 1,
start + 2 and four-hour closes 7, 42, 316, 2024, 5).

1. The store above the request reads a name written inside a top-level for,
   while, switch or if. The request works out the lines above it, so that
   statement is replayed (#528) and the request reads the requested clock
   ([1, 2, 3]) with no PF-W2010 warning.
   A request in a function counts every line of the script, those below the
   function too. Statement replay leaves out a top-level for...in, a for...in
   nested in a top-level if, and a switch or an if used as a value. A request
   with such a writer runs the lines above its call on its own bars instead and
   reads the requested clock ([1, 2, 3]) as well, with no PF-W2010 or PF-W2012.
2. A tuple-declared name that joins the request of a function through the
   unread-declaration rule is blocked only when the request's replayed code
   reads its history (offset other than literal 0), keeping [5, 5, 5] instead
   of [0, 0, 0]. A chart-only history read does not block joining, so a store
   of the name with a chart a[1] still reads the requested clock ([1, 2, 3]).
3. The between-statements half of the unread rule prevents a tuple name read
   before its unconditional overwrite from joining ([4, 4, 4] instead of
   [3, 4, 5]).
4. Issue #530: a non-var scalar global declared before request.security and
   first reassigned only after the call (read directly or through a top-level
   copy, with a plain or loop writer after the call) replays only its
   declaration and reads the requested value without PF-W2011, matching
   TradingView (120 of 120 sampled bars on 2026-04-25 across all five shapes).
   Reassigning the source before the request replays both without warning.
   PF-W2011 remains for copies whose pre-call declaration cannot be emitted by
   statement replay (such as a tuple declaration).
"""

from __future__ import annotations

import pytest

from pineforge_codegen import diagnostics_catalog, transpile_full
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.diagnostic_codes import render
from pineforge_codegen.errors import Level
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests.test_issue_520_requested_string_history import (
    _four_hour_values_after_warmup,
)


def _replayed_names(source: str) -> list[tuple[str, ...]]:
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    return [call.mutable_globals for call in Analyzer(program).analyze().security_calls]


def _replay_warnings(source: str, code: str = "PF-W2010"):
    out = transpile_full(source)
    assert out["cpp"]
    return [d for d in out["diagnostics"] if d.code == code]


def _replay_blocker_warnings(source: str):
    return _replay_warnings(source, "PF-W2010")


# Case 1: a joining name written inside a top-level loop, switch or if. Where
# statement replay emits it, the store that reads it stands above the request.
# Where it doesn't, the request is in a function, which counts the store below
# it.
_SCRIPT_TOP_LEVEL_LOOP = """\
//@version=6
strategy("a joining name written inside a top-level loop")
string a = "seed"
for i = 0 to 0
    a := str.tostring(close)
var string held = ""
held := a
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
plot(v)
"""

_SCRIPT_TOP_LEVEL_SWITCH = """\
//@version=6
strategy("a joining name written inside a top-level switch")
string a = "seed"
switch 1
    1 => a := str.tostring(close)
var string held = ""
held := a
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
plot(v)
"""

_SCRIPT_TOP_LEVEL_WHILE = """\
//@version=6
strategy("a joining name written inside a top-level while")
string a = "seed"
int i = 0
while i < 1
    a := str.tostring(close)
    i += 1
var string held = ""
held := a
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
plot(v)
"""

_SCRIPT_TOP_LEVEL_FOR_IN = """\
//@version=6
strategy("a joining name written inside a top-level for...in loop")
string a = "seed"
for x in array.from(1)
    a := str.tostring(close)
var string held = ""
past() => request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
v = past()
plot(v)
"""

_SCRIPT_LOOP_NESTED_IN_IF = """\
//@version=6
strategy("a joining name written inside a for...in loop nested in a top-level if")
string a = "seed"
if close > open
    for x in array.from(1)
        a := str.tostring(close)
var string held = ""
past() => request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
v = past()
plot(v)
"""

_SCRIPT_TWO_REQUESTS_LOOP = """\
//@version=6
strategy("two requests blocked by the same loop writer")
string a = "seed"
for x in array.from(1)
    a := str.tostring(close)
var string held1 = ""
var string held2 = ""
past1() => request.security(syminfo.tickerid, "240", str.length(held1[2]))
past2() => request.security(syminfo.tickerid, "240", str.length(held2[2]))
held1 := a
held1 := a
held2 := a
v1 = past1()
v2 = past2()
plot(v1 + v2)
"""

_SCRIPT_SWITCH_EXPRESSION = """\
//@version=6
strategy("a joining name written inside a switch expression")
string a = "seed"
int r = switch 1
    1 =>
        a := str.tostring(close)
        1
    => 0
var string held = ""
past() => request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
v = past()
plot(v + r)
"""

_SCRIPT_IF_EXPRESSION = """\
//@version=6
strategy("a joining name written inside an if expression")
string a = "seed"
int r = if close > open
    a := str.tostring(close)
    1
else
    0
var string held = ""
past() => request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
v = past()
plot(v + r)
"""

_SCRIPT_TOP_LEVEL_IF = """\
//@version=6
strategy("a joining name written inside a top-level if")
string a = "seed"
if close > open
    a := str.tostring(close)
var string held = ""
held := a
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
plot(v)
"""


def test_joining_name_written_in_top_level_for_loop_replays_without_warning():
    assert _replayed_names(_SCRIPT_TOP_LEVEL_LOOP) == [("a", "held")]
    assert _replay_blocker_warnings(_SCRIPT_TOP_LEVEL_LOOP) == []
    values = _four_hour_values_after_warmup(_SCRIPT_TOP_LEVEL_LOOP)
    print(f"Top-level for loop read {values}")
    assert values == [1, 2, 3], (
        f"read {values}; top-level for replays on the requested clock ([1, 2, 3])"
    )


def test_joining_name_written_in_top_level_switch_replays_without_warning():
    assert _replayed_names(_SCRIPT_TOP_LEVEL_SWITCH) == [("a", "held")]
    assert _replay_blocker_warnings(_SCRIPT_TOP_LEVEL_SWITCH) == []
    values = _four_hour_values_after_warmup(_SCRIPT_TOP_LEVEL_SWITCH)
    print(f"Top-level switch read {values}")
    assert values == [1, 2, 3], (
        f"read {values}; top-level switch replays on the requested clock ([1, 2, 3])"
    )


def test_joining_name_written_in_top_level_while_loop_replays_without_warning():
    assert _replayed_names(_SCRIPT_TOP_LEVEL_WHILE) == [("a", "held", "i")]
    assert _replay_blocker_warnings(_SCRIPT_TOP_LEVEL_WHILE) == []
    values = _four_hour_values_after_warmup(_SCRIPT_TOP_LEVEL_WHILE)
    print(f"Top-level while loop read {values}")
    assert values == [1, 2, 3], (
        f"read {values}; top-level while replays on the requested clock ([1, 2, 3])"
    )


def test_pf_w2010_user_message_states_tradingview_divergence():
    entry = diagnostics_catalog()["codes"]["PF-W2010"]
    assert "may differ from TradingView''s" in entry["user_message"]
    assert "replaying" not in entry["user_message"]
    rendered = render(entry["user_message"], {"name": "a", "statement": "for...in"})
    assert rendered is not None and "may differ from TradingView's" in rendered


# expectation corrected: 3, 4, 5 with a warning -> 1, 2, 3 without one, because
# such a request runs the lines above its call on its own bars.
@pytest.mark.parametrize("script, stores", [
    pytest.param(_SCRIPT_TOP_LEVEL_FOR_IN, ["held"], id="a-for-in-loop"),
    pytest.param(_SCRIPT_LOOP_NESTED_IN_IF, ["held"], id="a-for-in-loop-in-an-if"),
    pytest.param(_SCRIPT_TWO_REQUESTS_LOOP, ["held1", "held2"], id="two-requests"),
    pytest.param(_SCRIPT_SWITCH_EXPRESSION, ["held"], id="a-switch-that-gives-a-value"),
    pytest.param(_SCRIPT_IF_EXPRESSION, ["held"], id="an-if-that-gives-a-value"),
])
def test_a_writer_that_statement_replay_leaves_out_runs_on_the_requested_bars(script, stores):
    assert _replayed_names(script) == [(name,) for name in stores]
    for code in ("PF-W2010", "PF-W2012"):
        assert _replay_warnings(script, code) == []
    for sec_id, name in enumerate(stores):
        values = _four_hour_values_after_warmup(script, sec_id=sec_id)
        assert values == [1, 2, 3], f"{name} read {values}"


def test_joining_name_written_in_top_level_if_replays_without_warning():
    assert _replayed_names(_SCRIPT_TOP_LEVEL_IF) == [("a", "held")]
    assert _replay_blocker_warnings(_SCRIPT_TOP_LEVEL_IF) == []
    values = _four_hour_values_after_warmup(_SCRIPT_TOP_LEVEL_IF)
    print(f"Top-level if read {values}")
    assert values == [1, 2, 3], (
        f"read {values}; top-level if replays on the requested clock ([1, 2, 3])"
    )


# Case 2: a tuple-declared name that becomes a series.
_SCRIPT_TUPLE_SERIES_READ = """\
//@version=6
strategy("a tuple name that joins through the unread rule and is a series")
pair() => ["seed", 1]
[a, n] = pair()
a := "const"
var string held = ""
past() => request.security(syminfo.tickerid, "240", str.length(held[1]))
held := a[1]
v = past()
plot(v + n)
"""

_SCRIPT_TUPLE_SERIES_CHART_READ = """\
//@version=6
strategy("a tuple name that joins through the unread rule and is a series")
pair() => ["seed", 1]
[a, n] = pair()
a := "const"
var string held = ""
past() => request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
v = past()
plot(v + n + str.length(a[1]))
"""

_SCRIPT_TUPLE_SERIES_CHART_ONLY_DYNAMIC = """\
//@version=6
strategy("tuple name with a chart-only history read still replays")
pair() => ["seed", 1]
[a, n] = pair()
a := str.tostring(close)
var string held = ""
past() => request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
v = past()
plot(v + n + str.length(a[1]))
"""

_SCRIPT_TUPLE_NON_SERIES = """\
//@version=6
strategy("a tuple name that joins through the unread rule and is not a series")
pair() => ["seed", 1]
[a, n] = pair()
a := "const"
var string held = ""
past() => request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
v = past()
plot(v + n + str.length(a))
"""


def test_tuple_series_name_does_not_join_through_unread_and_keeps_history():
    assert _replayed_names(_SCRIPT_TUPLE_SERIES_READ) == [("held",)]
    assert _replay_blocker_warnings(_SCRIPT_TUPLE_SERIES_READ) == []
    values = _four_hour_values_after_warmup(_SCRIPT_TUPLE_SERIES_READ)
    print(f"Tuple series a[1] read {values}")
    assert values == [5, 5, 5], (
        f"read {values}; a is 'const' on every bar so a[1] has length 5; "
        "[0, 0, 0] is a series copy whose tuple declaration was skipped and "
        "never advanced"
    )


def test_tuple_series_chart_read_still_joins_through_unread():
    assert _replayed_names(_SCRIPT_TUPLE_SERIES_CHART_READ) == [("a", "held")]
    assert _replay_blocker_warnings(_SCRIPT_TUPLE_SERIES_CHART_READ) == []
    values = _four_hour_values_after_warmup(_SCRIPT_TUPLE_SERIES_CHART_READ)
    print(f"Tuple series chart a[1] read {values}")
    assert values == [5, 5, 5]


def test_s1_tuple_form_with_chart_side_history_reads_requested_values():
    assert _replayed_names(_SCRIPT_TUPLE_SERIES_CHART_ONLY_DYNAMIC) == [("a", "held")]
    assert _replay_blocker_warnings(_SCRIPT_TUPLE_SERIES_CHART_ONLY_DYNAMIC) == []
    values = _four_hour_values_after_warmup(_SCRIPT_TUPLE_SERIES_CHART_ONLY_DYNAMIC)
    print(f"Tuple chart-only a[1] with dynamic close read {values}")
    assert values == [1, 2, 3], (
        f"read {values}; chart-only a[1] does not read history inside the "
        "request, so a still joins and held[2] reads the requested clock "
        "([1, 2, 3]); [3, 4, 5] regresses #520"
    )


def test_tuple_non_series_name_still_joins_through_unread():
    assert _replayed_names(_SCRIPT_TUPLE_NON_SERIES) == [("a", "held")]
    assert _replay_blocker_warnings(_SCRIPT_TUPLE_NON_SERIES) == []
    values = _four_hour_values_after_warmup(_SCRIPT_TUPLE_NON_SERIES)
    print(f"Tuple non-series read {values}")
    assert values == [5, 5, 5]


# Case 3: the between-statements half of the unread rule.
_SCRIPT_TUPLE_READ_BEFORE_OVERWRITE = """\
//@version=6
strategy("later store reads a tuple name read before its overwrite")
pair() => ["seed", 1]
[a, n] = pair()
var string early = ""
early := a
a := str.tostring(close)
var string held = ""
past() => request.security(syminfo.tickerid, "240", str.length(held[2]))
held := early
v = past()
plot(v + n)
"""


def test_tuple_name_read_between_declaration_and_overwrite_stays_outside():
    assert _replayed_names(_SCRIPT_TUPLE_READ_BEFORE_OVERWRITE) == [("held",)]
    assert _replay_blocker_warnings(_SCRIPT_TUPLE_READ_BEFORE_OVERWRITE) == []
    values = _four_hour_values_after_warmup(_SCRIPT_TUPLE_READ_BEFORE_OVERWRITE)
    print(f"Tuple read before overwrite read {values}")
    assert values == [4, 4, 4], (
        f"read {values}; early receives 'seed' (length 4) before a is "
        "overwritten; [3, 4, 5] means a and early wrongly joined without "
        "checking reads between the declaration and the overwrite"
    )


# Issue #530: a non-var scalar global read by request.security (directly or
# through a top-level copy) whose first reassignment appears after the request
# reads the requested value without PF-W2011; a writer after the call never
# reaches the requested read (TradingView: 120 of 120 sampled bars on
# 2026-04-25 across all five shapes).
_SCRIPT_CALL_SEEN_LATE_REASSIGN_PLAIN = """\
//@version=6
strategy("scalar copy whose source is reassigned after the request (#530)")
float acc = close
accAlias = acc
htf = request.security(syminfo.tickerid, "240", accAlias)
acc += 1
plot(htf)
"""

_SCRIPT_CALL_SEEN_LATE_REASSIGN_LOOP = """\
//@version=6
strategy("t")
float acc = close
accAlias = acc
htf = request.security(syminfo.tickerid, "240", accAlias)
for i = 0 to 1
    acc += 1
plot(htf)
"""

_SCRIPT_CALL_SEEN_BEFORE_REASSIGN = """\
//@version=6
strategy("a copy whose source is reassigned before the call")
float acc = close
accAlias = acc
acc += 1
htf = request.security(syminfo.tickerid, "240", accAlias)
plot(htf)
"""


def test_copy_reads_the_requested_value_before_the_later_write():
    # Issue #530 (TradingView reading: 120 of 120 sampled bars on 2026-04-25
    # read the requested close; a writer after the call never reaches the
    # requested read, for both plain and loop writers).
    for label, script in (
        ("plain", _SCRIPT_CALL_SEEN_LATE_REASSIGN_PLAIN),
        ("loop", _SCRIPT_CALL_SEEN_LATE_REASSIGN_LOOP),
    ):
        assert _replayed_names(script) == [("acc", "accAlias")]
        assert _replay_blocker_warnings(script) == []
        assert _replay_warnings(script, "PF-W2011") == []
        values = _four_hour_values_after_warmup(script)
        print(f"Issue #530 ({label} post-call writer) read {values}")
        assert values == [316.0, 2024.0, 5.0], (
            f"read {values}; #530 expects the requested four-hour close "
            "[316.0, 2024.0, 5.0] rather than the chart's post-writer value"
        )


def test_call_seen_store_replays_source_reassigned_before_the_call():
    assert _replayed_names(_SCRIPT_CALL_SEEN_BEFORE_REASSIGN) == [("acc", "accAlias")]
    assert _replay_blocker_warnings(_SCRIPT_CALL_SEEN_BEFORE_REASSIGN) == []
    assert _replay_warnings(_SCRIPT_CALL_SEEN_BEFORE_REASSIGN, "PF-W2011") == []
    assert _replay_warnings(_SCRIPT_CALL_SEEN_BEFORE_REASSIGN, "PF-W2014") == []
    values = _four_hour_values_after_warmup(_SCRIPT_CALL_SEEN_BEFORE_REASSIGN)
    print(f"Call-seen store with pre-call reassignment read {values}")
    assert values == [316.0, 2024.0, 5.0], (
        f"read {values}; source reassigned before the call replays on the "
        "requested four-hour close ([316, 2024, 5])"
    )


# Issue #530: all five post-call and pre-call writer shapes. On TradingView
# (BINANCE:ETHUSDT.P, 60-minute chart, requests on 240), 24 of 24 sampled bars
# on 2026-04-25 for each shape (120 of 120 total) satisfy h == r (the requested
# close); a writer after the call never reaches the requested read.
_POST_CALL_WRITER_HEADER = """\
//@version=6
strategy("{name}", overlay = false, pyramiding = 0,
     default_qty_type = strategy.fixed, default_qty_value = 1,
     initial_capital = 1000000, commission_type = strategy.commission.percent,
     commission_value = 0, slippage = 0, process_orders_on_close = false,
     calc_on_every_tick = false, use_bar_magnifier = false)
"""

_POST_CALL_WRITER_TAIL = """\
r = request.security(syminfo.tickerid, "240", close)
tStart = timestamp("UTC", 2026, 4, 25, 0, 0)
tEnd = tStart + 24 * 3600000
inWin = time >= tStart and time < tEnd
var string prevId = ""
var int seq = 0
if inWin
    if prevId != ""
        strategy.close(prevId, comment = "t=" + str.tostring(time))
    currId = "b" + str.tostring(seq)
    cmt1 = "h=" + str.tostring(htf, "#.##########") + ";r=" + str.tostring(r, "#.##########")
    cmt2 = ";c=" + str.tostring(close, "#.##########") + ";a=" + str.tostring(acc, "#.##########") + ";t=" + str.tostring(time)
    if seq % 2 == 0
        strategy.entry(currId, strategy.long, comment = cmt1 + cmt2)
    else
        strategy.entry(currId, strategy.short, comment = cmt1 + cmt2)
    prevId := currId
    seq += 1
else if time >= tEnd and strategy.position_size != 0
    strategy.close_all(comment = "window-end")
"""

_SCRIPT_COPY_READ_LOOP_WRITER_AFTER = _POST_CALL_WRITER_HEADER.format(
    name="copy read, loop writer after the call"
) + """\
float acc = close
accAlias = acc
htf = request.security(syminfo.tickerid, "240", accAlias)
for i = 0 to 1
    acc += 1
""" + _POST_CALL_WRITER_TAIL

_SCRIPT_COPY_READ_PLAIN_WRITER_AFTER = _POST_CALL_WRITER_HEADER.format(
    name="copy read, plain writer after the call"
) + """\
float acc = close
accAlias = acc
htf = request.security(syminfo.tickerid, "240", accAlias)
acc += 1
""" + _POST_CALL_WRITER_TAIL

_SCRIPT_DIRECT_READ_LOOP_WRITER_AFTER = _POST_CALL_WRITER_HEADER.format(
    name="direct read, loop writer after the call"
) + """\
float acc = close
htf = request.security(syminfo.tickerid, "240", acc)
for i = 0 to 1
    acc += 1
""" + _POST_CALL_WRITER_TAIL

_SCRIPT_DIRECT_READ_PLAIN_WRITER_AFTER = _POST_CALL_WRITER_HEADER.format(
    name="direct read, plain writer after the call"
) + """\
float acc = close
htf = request.security(syminfo.tickerid, "240", acc)
acc += 1
""" + _POST_CALL_WRITER_TAIL

_SCRIPT_COPY_READ_WRITER_BEFORE = _POST_CALL_WRITER_HEADER.format(
    name="copy read, writer before the call"
) + """\
float acc = close
accAlias = acc
acc += 1
htf = request.security(syminfo.tickerid, "240", accAlias)
""" + _POST_CALL_WRITER_TAIL


@pytest.mark.parametrize("source, statement, start", (
    pytest.param(_SCRIPT_COPY_READ_PLAIN_WRITER_AFTER, "assignment", "acc +=", id="copy-plain"),
    pytest.param(_SCRIPT_COPY_READ_LOOP_WRITER_AFTER, "for loop", "for i", id="copy-loop"),
    pytest.param(_SCRIPT_DIRECT_READ_PLAIN_WRITER_AFTER, "assignment", "acc +=", id="direct-plain"),
    pytest.param(_SCRIPT_DIRECT_READ_LOOP_WRITER_AFTER, "for loop", "for i", id="direct-loop"),
))
def test_request_warning_names_the_later_writer(source, statement, start):
    lines = source.splitlines()
    request = next(i for i, line in enumerate(lines, 1) if line.startswith("htf ="))
    writer = next(i for i, line in enumerate(lines, 1) if line.startswith(start))
    warnings = _replay_warnings(source, "PF-W2014")
    assert len(warnings) == 1, (statement, warnings)
    warning, = warnings
    assert warning.level == Level.WARNING
    assert (warning.location.line, warning.location.col) == (writer, 1)
    assert warning.args == {"line": request, "name": "acc", "statement": statement}
    expected = f"request.security on line {request} reads 'acc' before this {statement} writes it."
    assert warning.message == render(warning.user_message, warning.args) == expected


def _assert_issue_530_shape_reads_requested_close(
    label: str, script: str, expected_replayed: tuple[str, ...],
) -> None:
    assert _replayed_names(script) == [expected_replayed, ()]
    assert _replay_blocker_warnings(script) == []
    assert _replay_warnings(script, "PF-W2011") == []
    assert _replay_warnings(script, "PF-W2012") == []
    htf_values = _four_hour_values_after_warmup(script, sec_id=0)
    close_values = _four_hour_values_after_warmup(script, sec_id=1)
    print(f"Issue #530 ({label}) read htf={htf_values}, r={close_values}")
    assert close_values == [316.0, 2024.0, 5.0]
    assert htf_values == close_values, (
        f"{label} read {htf_values}, expected requested close {close_values} "
        "(#530: TradingView returns h == r on 24/24 sampled bars per shape)"
    )


def test_issue_530_copy_read_loop_writer_after_call_reads_requested_close():
    # Issue #530: copy read in the request, loop writer after the call
    # (TradingView, BINANCE:ETHUSDT.P, 60-minute chart, requests on 240,
    # 2026-04-25, 24/24 sampled bars read the requested close).
    _assert_issue_530_shape_reads_requested_close(
        "copy read, loop writer after the call",
        _SCRIPT_COPY_READ_LOOP_WRITER_AFTER,
        ("acc", "accAlias"),
    )


def test_issue_530_copy_read_plain_writer_after_call_reads_requested_close():
    # Issue #530: copy read in the request, plain writer after the call
    # (TradingView, BINANCE:ETHUSDT.P, 60-minute chart, requests on 240,
    # 2026-04-25, 24/24 sampled bars read the requested close).
    _assert_issue_530_shape_reads_requested_close(
        "copy read, plain writer after the call",
        _SCRIPT_COPY_READ_PLAIN_WRITER_AFTER,
        ("acc", "accAlias"),
    )


def test_issue_530_direct_read_loop_writer_after_call_reads_requested_close():
    # Issue #530: direct read in the request, loop writer after the call
    # (TradingView, BINANCE:ETHUSDT.P, 60-minute chart, requests on 240,
    # 2026-04-25, 24/24 sampled bars read the requested close).
    _assert_issue_530_shape_reads_requested_close(
        "direct read, loop writer after the call",
        _SCRIPT_DIRECT_READ_LOOP_WRITER_AFTER,
        ("acc",),
    )


def test_issue_530_direct_read_plain_writer_after_call_reads_requested_close():
    # Issue #530: direct read in the request, plain writer after the call
    # (TradingView, BINANCE:ETHUSDT.P, 60-minute chart, requests on 240,
    # 2026-04-25, 24/24 sampled bars read the requested close).
    _assert_issue_530_shape_reads_requested_close(
        "direct read, plain writer after the call",
        _SCRIPT_DIRECT_READ_PLAIN_WRITER_AFTER,
        ("acc",),
    )


def test_issue_530_copy_read_writer_before_call_reads_requested_close():
    # Issue #530, writer before the call (same value): copy read in the
    # request (TradingView, BINANCE:ETHUSDT.P, 60-minute chart, requests on
    # 240, 2026-04-25, 24/24 sampled bars read the requested close).
    _assert_issue_530_shape_reads_requested_close(
        "copy read, writer before the call",
        _SCRIPT_COPY_READ_WRITER_BEFORE,
        ("acc", "accAlias"),
    )


_SCRIPT_TUPLE_DECL_COPY_LATE_REASSIGN = """\
//@version=6
strategy("tuple-declared source copied before a post-call reassignment")
pair() => [close, open]
[acc, other] = pair()
accAlias = acc
htf = request.security(syminfo.tickerid, "240", accAlias)
acc += 1
plot(htf + other)
"""


def test_tuple_declared_source_copied_before_post_call_reassignment_still_warns_pf_w2011():
    # Statement replay cannot emit a tuple declaration, so PF-W2011 remains
    # active when a copy's post-call-reassigned source is tuple-declared.
    assert _replayed_names(_SCRIPT_TUPLE_DECL_COPY_LATE_REASSIGN) == [("accAlias",)]
    warnings = _replay_warnings(_SCRIPT_TUPLE_DECL_COPY_LATE_REASSIGN, "PF-W2011")
    assert len(warnings) == 1, warnings
    warning = warnings[0]
    assert warning.level == Level.WARNING
    assert warning.args == {"source": "acc"}
    assert "differ from TradingView's" in warning.message
    rendered = render(warning.user_message, warning.args)
    assert rendered is not None and "may differ from TradingView's" in rendered
    assert warning.location is not None and warning.location.line == 6

