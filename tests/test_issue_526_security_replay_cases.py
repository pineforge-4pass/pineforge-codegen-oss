"""Measure the three request.security replay cases and unread-gap control from #526.

Each row mirrors tests/test_issue_520_requested_string_history.py on the same
five-group four-hour feed (hourly children closing at start, start + 1,
start + 2 and four-hour closes 7, 42, 316, 2024, 5).

1. A joining name written inside a top-level loop or switch cannot be emitted
   by statement replay, so the request reads the chart value ([3, 4, 5]) and
   now emits compile-time warning PF-W2010 naming the variable and statement
   and noting that the requested value may differ from TradingView's.
   A top-level if replays the name without warning ([1, 2, 3]).
2. A tuple-declared name that becomes a series must not join through the
   unread-declaration rule, because skipping the tuple declaration leaves the
   request's series copy unadvanced (so a[1] inside the request stays na / "").
   A non-series tuple name still joins through the unread rule.
3. The between-statements half of the unread rule prevents a tuple name read
   before its unconditional overwrite from joining ([4, 4, 4] instead of
   [3, 4, 5]).
4. A call-seen store reading a name first reassigned after the request keeps
   its call-time boundary and reads the chart value, matching a direct read of
   that name; reassigning the source before the call replays both.
"""

from __future__ import annotations

from pineforge_codegen import diagnostics_catalog, transpile_full
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.errors import Level
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests.test_issue_520_requested_string_history import (
    _four_hour_values_after_warmup,
)


def _replayed_names(source: str) -> list[tuple[str, ...]]:
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    return [call.mutable_globals for call in Analyzer(program).analyze().security_calls]


def _replay_blocker_warnings(source: str):
    out = transpile_full(source)
    assert out["cpp"]
    return [d for d in out["diagnostics"] if d.code == "PF-W2010"]


# Case 2: a joining name written inside a top-level loop or switch.
_SCRIPT_TOP_LEVEL_LOOP = """\
//@version=6
strategy("a joining name written inside a top-level loop")
string a = "seed"
for i = 0 to 0
    a := str.tostring(close)
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
plot(v)
"""

_SCRIPT_TOP_LEVEL_SWITCH = """\
//@version=6
strategy("a joining name written inside a top-level switch")
string a = "seed"
switch 1
    1 => a := str.tostring(close)
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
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
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
plot(v)
"""

_SCRIPT_TOP_LEVEL_IF = """\
//@version=6
strategy("a joining name written inside a top-level if")
string a = "seed"
if close > open
    a := str.tostring(close)
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
plot(v)
"""


def test_joining_name_written_in_top_level_for_loop_warns_and_reads_chart_value():
    assert _replayed_names(_SCRIPT_TOP_LEVEL_LOOP) == [("held",)]
    warnings = _replay_blocker_warnings(_SCRIPT_TOP_LEVEL_LOOP)
    assert len(warnings) == 1, warnings
    warning = warnings[0]
    assert warning.level == Level.WARNING
    assert warning.args == {"name": "a", "statement": "for"}
    assert "for" in warning.message
    assert "differ from TradingView's" in warning.message
    assert warning.location is not None and warning.location.line == 4
    values = _four_hour_values_after_warmup(_SCRIPT_TOP_LEVEL_LOOP)
    print(f"Top-level for loop read {values}")
    assert values == [3, 4, 5], (
        f"read {values}; top-level for cannot be replayed so held's store reads "
        "the previous chart bar's a ([3, 4, 5])"
    )


def test_joining_name_written_in_top_level_switch_warns_and_reads_chart_value():
    assert _replayed_names(_SCRIPT_TOP_LEVEL_SWITCH) == [("held",)]
    warnings = _replay_blocker_warnings(_SCRIPT_TOP_LEVEL_SWITCH)
    assert len(warnings) == 1, warnings
    warning = warnings[0]
    assert warning.level == Level.WARNING
    assert warning.args == {"name": "a", "statement": "switch"}
    assert "switch" in warning.message
    assert "differ from TradingView's" in warning.message
    assert warning.location is not None and warning.location.line == 4
    values = _four_hour_values_after_warmup(_SCRIPT_TOP_LEVEL_SWITCH)
    print(f"Top-level switch read {values}")
    assert values == [3, 4, 5], (
        f"read {values}; top-level switch cannot be replayed so held's store "
        "reads the previous chart bar's a ([3, 4, 5])"
    )


def test_joining_name_written_in_top_level_while_loop_warns_and_reads_chart_value():
    assert _replayed_names(_SCRIPT_TOP_LEVEL_WHILE) == [("held",)]
    warnings = _replay_blocker_warnings(_SCRIPT_TOP_LEVEL_WHILE)
    assert len(warnings) == 1, warnings
    warning = warnings[0]
    assert warning.level == Level.WARNING
    assert warning.args == {"name": "a", "statement": "while"}
    assert "while" in warning.message
    assert "differ from TradingView's" in warning.message
    assert (
        "differ from TradingView's"
        in diagnostics_catalog()["codes"]["PF-W2010"]["explanation"]
    )
    assert warning.location is not None and warning.location.line == 5
    values = _four_hour_values_after_warmup(_SCRIPT_TOP_LEVEL_WHILE)
    print(f"Top-level while loop read {values}")
    assert values == [3, 4, 5], (
        f"read {values}; top-level while cannot be replayed so held's store "
        "reads the previous chart bar's a ([3, 4, 5])"
    )


def test_joining_name_written_in_top_level_if_replays_without_warning():
    assert _replayed_names(_SCRIPT_TOP_LEVEL_IF) == [("a", "held")]
    assert _replay_blocker_warnings(_SCRIPT_TOP_LEVEL_IF) == []
    values = _four_hour_values_after_warmup(_SCRIPT_TOP_LEVEL_IF)
    print(f"Top-level if read {values}")
    assert values == [1, 2, 3], (
        f"read {values}; top-level if replays on the requested clock ([1, 2, 3])"
    )


# Case 3: a tuple-declared name that becomes a series.
_SCRIPT_TUPLE_SERIES_READ = """\
//@version=6
strategy("a tuple name that joins through the unread rule and is a series")
pair() => ["seed", 1]
[a, n] = pair()
a := "const"
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[1]))
held := a[1]
plot(v + n)
"""

_SCRIPT_TUPLE_SERIES_CHART_READ = """\
//@version=6
strategy("a tuple name that joins through the unread rule and is a series")
pair() => ["seed", 1]
[a, n] = pair()
a := "const"
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
plot(v + n + str.length(a[1]))
"""

_SCRIPT_TUPLE_NON_SERIES = """\
//@version=6
strategy("a tuple name that joins through the unread rule and is not a series")
pair() => ["seed", 1]
[a, n] = pair()
a := "const"
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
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


def test_tuple_series_chart_read_does_not_join_through_unread():
    assert _replayed_names(_SCRIPT_TUPLE_SERIES_CHART_READ) == [("held",)]
    assert _replay_blocker_warnings(_SCRIPT_TUPLE_SERIES_CHART_READ) == []
    values = _four_hour_values_after_warmup(_SCRIPT_TUPLE_SERIES_CHART_READ)
    print(f"Tuple series chart a[1] read {values}")
    assert values == [5, 5, 5]


def test_tuple_non_series_name_still_joins_through_unread():
    assert _replayed_names(_SCRIPT_TUPLE_NON_SERIES) == [("a", "held")]
    assert _replay_blocker_warnings(_SCRIPT_TUPLE_NON_SERIES) == []
    values = _four_hour_values_after_warmup(_SCRIPT_TUPLE_NON_SERIES)
    print(f"Tuple non-series read {values}")
    assert values == [5, 5, 5]


# Case 4: the between-statements half of the unread rule.
_SCRIPT_TUPLE_READ_BEFORE_OVERWRITE = """\
//@version=6
strategy("later store reads a tuple name read before its overwrite")
pair() => ["seed", 1]
[a, n] = pair()
var string early = ""
early := a
a := str.tostring(close)
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := early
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


# Case 1: call-seen store reading a name first reassigned after the call.
_SCRIPT_CALL_SEEN_LATE_REASSIGN = """\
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


def test_call_seen_store_keeps_call_time_boundary_for_later_reassignment():
    assert _replayed_names(_SCRIPT_CALL_SEEN_LATE_REASSIGN) == [("accAlias",)]
    assert _replay_blocker_warnings(_SCRIPT_CALL_SEEN_LATE_REASSIGN) == []
    values = _four_hour_values_after_warmup(_SCRIPT_CALL_SEEN_LATE_REASSIGN)
    print(f"Call-seen store with post-call reassignment read {values}")
    assert values == [10004.0, 100004.0, 1000004.0], (
        f"read {values}; call-seen store keeps the call-time boundary and "
        "reads the chart's acc left by the third hourly bar of each group"
    )


def test_call_seen_store_replays_source_reassigned_before_the_call():
    assert _replayed_names(_SCRIPT_CALL_SEEN_BEFORE_REASSIGN) == [("acc", "accAlias")]
    assert _replay_blocker_warnings(_SCRIPT_CALL_SEEN_BEFORE_REASSIGN) == []
    values = _four_hour_values_after_warmup(_SCRIPT_CALL_SEEN_BEFORE_REASSIGN)
    print(f"Call-seen store with pre-call reassignment read {values}")
    assert values == [316.0, 2024.0, 5.0], (
        f"read {values}; source reassigned before the call replays on the "
        "requested four-hour close ([316, 2024, 5])"
    )

