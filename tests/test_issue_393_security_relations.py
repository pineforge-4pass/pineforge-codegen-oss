"""Requested-context relations recorded on TradingView, checked in the emitted evaluator."""

import re

from pineforge_codegen import transpile
from tests._numeric_expected import integer_to_double
from tests.test_security_helper_local_var import _eval_body


def _requested(source: str) -> str:
    cpp = transpile('//@version=6\nstrategy("Requested relations")\n' + source)
    return _eval_body(cpp, 0, None)


def test_p2_2_copy_keeps_requested_close_history_and_only_earlier_writes():
    """Relation recorded on TradingView (requested-context reading): the copy keeps the requested close history, and only writes before the request take effect."""
    body = _requested("""\
float lateValue = close
snapshot = lateValue
float earlyValue = close
earlyValue += 2.0
[nowV, priorV, raisedV] = request.security(syminfo.tickerid, "60", [snapshot, snapshot[1], earlyValue], lookahead=barmerge.lookahead_on)
lateValue := open
plot(nowV + priorV + raisedV)
""")
    assert "_sec0_lateValue = bar.close;" in body
    assert "bar.open" not in body
    assert re.search(
        r"if \(security_series_slot_is_new\(0\)\) \{\s*"
        r"_sec0_snapshot\.push\(_sec0_lateValue\);\s*} else \{\s*"
        r"_sec0_snapshot\.update\(_sec0_lateValue\);", body
    )
    assert "_req_sec_0_0 = _sec0_snapshot[0];" in body
    assert "_req_sec_0_1 = _sec0_snapshot[1];" in body
    assert (body.index("_sec0_earlyValue = bar.close;")
            < body.index("_sec0_earlyValue += 2.0;")
            < body.index("_req_sec_0_2 = _sec0_earlyValue;"))


def test_p3_2a_skipped_update_holds_the_last_requested_index():
    """Relation recorded on TradingView (requested-context reading): a skipped update preserves the last stored requested bar index."""
    cpp = transpile("""\
//@version=6
strategy("Requested relations")
var int heldIndex = na
if close > open
    heldIndex := bar_index
[currentV, heldV] = request.security(syminfo.tickerid, "60", [bar_index, heldIndex], lookahead=barmerge.lookahead_on)
plot(currentV + heldV)
""")
    body = _eval_body(cpp, 0, None)
    assert "if (security_series_slot_is_new(0)) ++_sec0_bar_index_;" in body
    assert "pine_bar_index()" not in body
    # A skipped update keeps the last closed index, or na before the first
    # close. An update made while this bar is open cannot replace that index.
    restore = "if (_pf_closed_sec0_heldIndex) _sec0_heldIndex = *_pf_closed_sec0_heldIndex;"
    commit = "if (is_complete) _pf_closed_sec0_heldIndex.emplace(_sec0_heldIndex);"
    assert "else _sec0_heldIndex = na<double>();" in body
    # expectation corrected: the index as it is -> made a double, because the variable
    # can be missing (docs/reference/known-codegen-quirks.md, 9).
    index = integer_to_double("_sec0_bar_index_")
    write = f"_sec0_heldIndex = {index};"
    assert body.index(restore) < body.index(write) < body.index(commit)
    assert re.search(
        r"if \([^\n]*bar\.close[^\n]*bar\.open[^\n]*\) \{\s*" + re.escape(write) + r"\s*}", body
    )
    # The restore, the first value and the one conditional assignment.
    assert body.count("_sec0_heldIndex = ") == 3
    # expectation corrected: whole numbers that the chart checks for na -> doubles that the
    # request checks, because a part is missing before the first requested bar has closed
    # (docs/reference/known-codegen-quirks.md, 9).
    assert f"_req_sec_0_0 = {index};" in body
    assert f"_req_sec_0_1 = {integer_to_double('_sec0_heldIndex')};" in body
    assert "double _req_sec_0_0 = na<double>();" in cpp
    assert "double _req_sec_0_1 = na<double>();" in cpp
    assert "std::get<1>(_pf_raw)" not in cpp


def test_p3_2b_selected_and_later_reads_share_each_compound_write():
    """Relation recorded on TradingView (requested-context reading): the selected arm and the later read see the same value after each compound assignment."""
    body = _requested("""\
float balanceV = 100.0
chosenV = switch bar_index % 4
    0 =>
        balanceV += 7.0
        balanceV
    1 =>
        balanceV -= 7.0
        balanceV
    2 =>
        balanceV *= 3.0
        balanceV
    =>
        balanceV /= 4.0
        balanceV
[selectedV, laterV] = request.security(syminfo.tickerid, "60", [chosenV, balanceV], lookahead=barmerge.lookahead_on)
plot(selectedV + laterV)
""")
    assert "_sec0_balanceV = 100.0;" in body
    assert "_sec0_bar_index_" in body
    # Each arm reads back the enclosing cell immediately after changing it.
    # The second tuple element then reads that same cell outside the switch.
    writes = re.findall(
        r"(_sec0_balanceV [^;\n]+;)\s*__selection_value_\d+ = _sec0_balanceV;", body
    )
    assert writes == [
        "_sec0_balanceV += 7.0;",
        "_sec0_balanceV -= 7.0;",
        "_sec0_balanceV *= 3.0;",
        "_sec0_balanceV = ((double)(_sec0_balanceV) / (double)(4.0));",
    ]
    assert (body.index("_sec0_chosenV = ")
            < body.index(writes[0])
            < body.index("_req_sec_0_0 = _sec0_chosenV;")
            < body.index("_req_sec_0_1 = _sec0_balanceV;"))


def test_p3_2c_only_reached_branches_advance_their_requested_emas():
    """Relation recorded on TradingView (requested-context reading): a conditional branch advances its EMA only when the branch runs."""
    body = _requested("""\
float guardedV = -1.0
if close > open
    guardedV := ta.ema(close, 3)
float biasV = 0.0
biasV := 100.0
[plainV, updatedV, biasedV, controlV] = request.security(syminfo.tickerid, "60",
     [close > open ? ta.ema(close, 3) : -1.0, guardedV,
      close > open ? ta.ema(close, 3) + biasV : -1.0, ta.ema(close, 3)],
     lookahead=barmerge.lookahead_on)
plot(plainV + updatedV + biasedV + controlV)
""")
    # The unconditional control is the only site allowed to advance before
    # the guard. Both the new-slot and recompute paths stay inside each arm.
    assert re.search(
        r"if \([^\n]*bar\.close[^\n]*bar\.open[^\n]*\) \{\s*"
        r"_sec0_guardedV = [^;]*\.compute\(bar\.close\)[^;]*\.recompute\(bar\.close\)[^;]*;\s*}",
        body,
    )
    assert "_req_sec_0_1 = _sec0_guardedV;" in body
    assert "_sec0_biasV = 100.0;" in body
    for slot in (0, 2):
        result = body.split(f"_req_sec_0_{slot} = ", 1)[1].split("\n", 1)[0]
        arm = result.split(" ? ", 1)[1].rsplit(" : ", 1)[0]
        assert ".compute(bar.close)" in arm and ".recompute(bar.close)" in arm
        assert ("_sec0_biasV" in arm) == (slot == 2)
    eager = re.findall(r"auto (_secval_\w+) = [^;]*\.compute\(bar\.close\)", body)
    assert len(eager) == 1, body
    assert f"_req_sec_0_3 = {eager[0]};" in body


def test_requested_ema_uses_the_mutable_reads_of_each_helper_binding():
    """Each call of a helper reads what it is given, whatever name its parameter has."""
    # expectation corrected: both calls in an arm of ``?:``, the one over the ``var`` worked out
    # ahead of it on every bar -> both calls without an arm, because an arm advances its EMA only
    # when it runs (recorded on TradingView, the test above). With the arms the request has the
    # script's own lines by now (tests/test_requested_function_lines.py).
    body = _requested("""\
smooth(heldV) => ta.ema(heldV, 3)
var float heldV = 0.0
heldV += close
float freshV = open
freshV += 1.0
[firstV, secondV] = request.security(syminfo.tickerid, "60", [smooth(heldV), smooth(freshV)])
plot(firstV + secondV)
""")
    # The parameter shadows heldV. Only the first argument reads that global.
    for slot, given in enumerate(("_sec0_heldV", "_sec0_freshV")):
        eager = re.findall(rf"auto (_secval_\w+) = [^;]*\.compute\({given}\)", body)
        assert len(eager) == 1, body
        assert eager[0] in body.split(f"_req_sec_0_{slot} = ", 1)[1].split("\n", 1)[0]


def test_requested_loop_keeps_only_the_repeatable_ema_eager():
    """Recorded on TradingView (loop reading): a helper EMA in a loop takes one update per requested hour."""
    body = _requested("""\
smooth(src) => ta.ema(src, 3)
float totalV = 0.0
for i = 0 to 2
    if i == 1 and close > open
        totalV := smooth(close)
        break
    totalV += smooth(open)
var float heldV = 0.0
heldV := totalV
[priorV, sideV] = request.security(syminfo.tickerid, "60",
     [heldV, close > open ? ta.ema(high, 3) : -1.0])
plot(priorV + sideV)
""")
    # The store reads what the loop writes, so the request repeats the loop.
    # The first call exits the loop; the other can run again and must reuse
    # one sample.
    before, loop = body.split("for (", 1)
    eager = re.findall(r"auto (_secval_\w+) = [^;]*\.compute\(bar\.open\)", before)
    assert len(eager) == 1, body
    assert f"_sec0_totalV += {eager[0]};" in loop
    assert ".compute(bar.open)" not in loop
    assert re.search(
        r"_sec0_totalV = [^;]*\.compute\(bar\.close\)[^;]*\.recompute\(bar\.close\)[^;]*;\s*break;",
        loop,
    )
    side = loop.split("_req_sec_0_1 = ", 1)[1].split("\n", 1)[0]
    assert ".compute(bar.high)" in side and ".recompute(bar.high)" in side


def test_requested_counted_loop_can_prove_one_visit_from_its_stride():
    """Recorded on TradingView (loop reading): the descending range visits only its first index."""
    body = _requested("""\
smooth(src) => ta.ema(src, 3)
float pickedV = 0.0
for i = 4 to 3 by 2
    if close > open
        pickedV := smooth(low)
var float heldV = 0.0
heldV := pickedV
priorV = request.security(syminfo.tickerid, "60", heldV)
plot(priorV)
""")
    assert "auto _secval_" not in body
    assert re.search(
        r"_sec0_pickedV = [^;]*\.compute\(bar\.low\)[^;]*\.recompute\(bar\.low\)[^;]*;",
        body.split("for (", 1)[1],
    )


def test_forwarded_parameter_history_guards_only_its_requested_ema():
    """Derived from the laziness rule (no TradingView reading)"""
    # The EMA over the ``var`` stands in no arm: an arm advances its EMA only when it runs, and
    # with one the request has the script's own lines (tests/test_requested_function_lines.py).
    body = _requested("""\
history(float src) => src[1]
outer(float src) => history(src) > open ? ta.ema(src, 3) : -1.0
var float heldV = 0.0
heldV += close
[firstV, secondV] = request.security(syminfo.tickerid, "60", [outer(close), ta.ema(heldV, 3)])
plot(firstV + secondV)
""")
    # Forwarding src through two helpers still reads the completed close.
    first = body.split("_req_sec_0_0 = ", 1)[1].split("\n", 1)[0]
    assert first.index("_sec0_hist_close[0]") < first.index(".compute(bar.close)")
    assert ".recompute(bar.close)" in first
    assert "_sec0_hist_close.push(bar.close);" in body
    eager = re.findall(r"auto (_secval_\w+) = [^;]*\.compute\(_sec0_heldV\)", body)
    assert len(eager) == 1, body
    assert eager[0] in body.split("_req_sec_0_1 = ", 1)[1].split("\n", 1)[0]


def test_guarded_nested_calls_to_the_same_helper_are_independently_lazy():
    """Derived from recorded relation P3-2c (machine play): ta.ema in a conditional branch is lazy.

    Derived from the laziness rule (no TradingView reading) for this nesting.
    """
    body = _requested("""\
u(float src) => ta.ema(src, 3)
v = request.security(syminfo.tickerid, "60", close > open ? u(u(close)) : -1.0)
plot(v)
""")
    assert "auto _secval_" not in body
    arm = body.split("_req_sec_0 = ", 1)[1].split(" ? ", 1)[1]
    outer, inner = re.findall(r"(\w+)\.compute\(", arm)[:2]
    assert outer != inner
    assert f"{inner}.compute(bar.close)" in arm
    assert f"{inner}.recompute(bar.close)" in arm
    assert f"{outer}.recompute(" in arm


def test_revisiting_a_wrappers_written_call_keeps_the_outer_ema_guarded():
    """Derived from P3-2c's laziness rule (no TradingView reading for this nesting)."""
    body = _requested("""\
u(float src) => ta.ema(src, 3)
wrap(float x) => u(x)
v = request.security(syminfo.tickerid, "60", close > open ? wrap(wrap(close)) : -1.0)
plot(v)
""")
    # Both expansions of wrap enter the same written u(x). Stopping the
    # second walk must not move the outer EMA ahead of the ternary.
    before, result = body.split("_req_sec_0 = ", 1)
    assert ".compute(" not in before
    arm = result.split(" ? ", 1)[1].rsplit(" : ", 1)[0]
    assert ".compute(" in arm and ".recompute(" in arm


def test_requested_loop_samples_a_guarded_call_on_its_first_actual_visit():
    """Derived from recorded relation P3-2c (machine play): ta.ema in a conditional branch is lazy.

    Recorded on TradingView (loop reading): every visit in one requested hour returns the same EMA value.
    """
    body = _requested("""\
smooth(src) => ta.ema(src, 3)
float totalV = 0.0
for i = 0 to (close > open ? 3 : 0)
    if i > 0
        totalV += smooth(high)
var float heldV = 0.0
heldV := totalV
priorV = request.security(syminfo.tickerid, "60", heldV)
plot(priorV)
""")
    # The branch can be skipped on every iteration. Storage lives outside
    # the loop, but neither the argument nor the EMA runs before the guard.
    before, loop = body.split("for (", 1)
    assert ".compute(bar.high)" not in before
    sample, = re.findall(r"std::optional<double> (\w+_sample);", before)
    assert re.search(
        rf"_sec0_totalV \+= .*?if \(!{sample}\) \{{\s*{sample} = "
        rf"[^;]*\.compute\(bar\.high\)[^;]*\.recompute\(bar\.high\);\s*}}"
        rf"\s*return \*{sample};",
        loop, re.S,
    )
