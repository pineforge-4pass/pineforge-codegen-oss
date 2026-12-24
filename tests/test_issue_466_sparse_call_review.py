"""#466: argument history and local state at a conditional helper call.

For ``x[k]`` of a bar-field argument, a written call's history keeps one
entry per requested bar. When the call does not run on a bar, that entry
retains the last argument. The checks below cover four cases:

* a ``ta.*`` site the evaluator computes where it opens still reads the
  requested-bar history of that argument, which must stay declared (F1);
* state a helper keeps on such a call -- a local read with history, a
  ``var`` -- advances with the call's completed runs (F2);
* every kind of request keeps one parameter entry per requested bar (F3; the
  values are in ``tests/test_conditional_calls_in_every_request.py``);
* a name the caller binds is never read as a bar field for its spelling (F4).

No value here is TradingView's. As in the #466 rows, the expectations are the
issue's call-site rule on a synthetic feed: there is no stored fixture and no
capture date.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

import pineforge_codegen.codegen.security as security_module
from pineforge_codegen.analyzer.contracts import FuncInfo
from pineforge_codegen import transpile
from pineforge_codegen.ast_nodes import FuncCall, Identifier, NumberLiteral, Subscript
from tests._checked_ta_cpp import with_pine_source_ta, without_ordered_na_predicate
from tests._compile import HISTORY_RUN, LIVE_RUN, compile_cpp, run_emitted_tu
from tests._e2e import reference_codegen, transpile_json
from tests._legacy_cpp import (
    legacy_request_clears, legacy_tickerid_cpp, without_open_sample_flags,
)
from tests._numeric_expected import (
    int64_store, integer_store, integer_to_double, prior_integer_casts,
)
from tests._reference_hunks import with_hunk
from tests.test_security_helper_local_var import _eval_body


_BASE = "9b17c40e074a1bcab7ec581b5e71f13b171deb42"
_START = 1_743_465_600_000
_BAR_MS = 15 * 60_000
_TAKEN = (0, 2, 7, 8, 12, 15)


# --- F1 ---------------------------------------------------------------------

_HOISTED_TA = {
    # The ta.sma site is reached twice (``v + v``): the evaluator computes it
    # once where it opens, not inside the conditional call.
    "reached-twice": """//@version=6
strategy("Hoisted argument history A")
f(float x) => ta.sma(x[1], 5)
twice(float v) => v + v
plot(request.security(syminfo.tickerid, "15", close > open ? twice(f(close)) : na))
""",
    # A multi-statement helper anywhere in the payload keeps every ta.* site
    # in that opening block.
    "beside-a-multi-statement-helper": """//@version=6
strategy("Hoisted argument history B")
f(float x) => ta.sma(x[1], 5)
g() =>
    a = high - low
    a
plot(request.security(syminfo.tickerid, "15", (close > open ? f(close) : na) + g()))
""",
}


@pytest.mark.parametrize("name", sorted(_HOISTED_TA))
def test_hoisted_ta_argument_history_is_declared(name):
    cpp = transpile(_HOISTED_TA[name])
    used = set(re.findall(r"\b_sec\d+_hist_\w+", cpp))
    assert used, "NOT COMPARED: the unit reads no requested bar-field history member"
    declared = set(re.findall(r"\bSeries<[^<>]+>\s+(_sec\d+_hist_\w+)", cpp))
    assert used <= declared, (
        f"read but never declared: {sorted(used - declared)}; declared {sorted(declared)}"
    )
    compile_cpp(cpp, label=f"hoisted ta argument history ({name})")


# --- F2 ---------------------------------------------------------------------

_STATE_DRIVER = r"""
#include <iomanip>
#include <iostream>
#include <vector>
struct Observer : GeneratedStrategy {
    void evaluate_security(int id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(id, bar, complete);
        if (id == 0)
            std::cout << bar.timestamp << ' ' << complete << ' ' << bar.close << ' '
                      << VALUES << '\n';
    }
};
int main() {
    Observer strategy;
    std::cout << std::setprecision(17);
    std::vector<Bar> bars = {BARS};
    if (!run_bars(strategy, bars.data(), bars.size(), "5", "5")) {
        std::cerr << strategy.last_error();
        return 1;
    }
    return 0;
}
"""

# name -> (script, the C++ the driver prints after the close, dense column?)
_CALL_STATE = {
    # The #466 row's own shape, its helper counting its runs through a local
    # read with history. The second call site runs on every requested bar.
    "local-series-counter": (
        """//@version=6
strategy("Requested call state")
calls(int x) =>
    float c = 0.0
    c := nz(c[1], 0.0) + 1.0
    x[1] > 0 ? c : c
sample() =>
    sparse = close > open ? calls(time) : -2
    dense = calls(time)
    [nz(sparse, -1), nz(dense, -1)]
[s, d] = request.security(syminfo.tickerid, "15", sample(), lookahead=barmerge.lookahead_on)
plot(s)
plot(d)
""",
        "std::get<0>(_req_sec_0) << ' ' << std::get<1>(_req_sec_0)",
        True,
    ),
    # The review's script for F2, as written: a ``var`` counter in a helper
    # that a ternary arm of another helper calls. Recorded on TradingView: such
    # a counter counts only the requested bars that reach the call.
    "var-counter": (
        """//@version=6
strategy("F2")
cnt(int x) =>
    var int n = 0
    n += 1
    x[1] > 0 ? n : n
sample() => close > open ? cnt(time) : -2
plot(request.security(syminfo.tickerid, "15", sample(), lookahead=barmerge.lookahead_on))
""",
        "_req_sec_0",
        False,
    ),
    # The same conditional call reached through a global's initializer.
    "var-counter-through-global": (
        """//@version=6
strategy("Requested call state")
calls(int x) =>
    var float n = 0.0
    n += 1.0
    x[1] > 0 ? n : n
counted = close > open ? calls(time) : -2
v = request.security(syminfo.tickerid, "15", counted, lookahead=barmerge.lookahead_on)
plot(v)
""",
        "_req_sec_0",
        False,
    ),
}


@pytest.mark.parametrize("name", sorted(_CALL_STATE))
def test_helper_state_counts_completed_calls(name):
    # Three five-minute children per requested bar, with the first child
    # closing on the opposite side of open from the completed bar. On
    # historical lookahead_on requests each completed bucket evaluates once
    # with its final close without leaving an extra slot behind.
    source, values, has_dense = _CALL_STATE[name]
    times = [_START + i * _BAR_MS for i in range(16)]
    bars = [
        f"Bar{{10, 11, 9, {11 if take else 9}, 1, {timestamp + child * 300_000}LL}}"
        for i, timestamp in enumerate(times)
        for child, take in enumerate((i not in _TAKEN, i in _TAKEN, i in _TAKEN))
    ]
    output = run_emitted_tu(
        transpile(source),
        HISTORY_RUN + _STATE_DRIVER.replace("VALUES", values).replace("BARS", ",\n".join(bars)),
        opt="-O2", label=f"helper state on a conditional call ({name})",
    )
    rows = [line.split() for line in output.splitlines()]
    width = 5 if has_dense else 4
    assert all(len(row) == width and row[1] in ("0", "1") for row in rows), (
        f"NOT COMPARED: expected {width} columns with a completion flag; received {rows}"
    )
    completed = [int(t) for t, complete, *_ in rows if complete == "1"]
    assert completed == times, f"NOT COMPARED: completed opens {completed}, expected {times}"
    index = {t: i for i, t in enumerate(times)}
    observed = {int(t) for t, *_ in rows}
    assert observed == index.keys(), (
        f"NOT COMPARED: evaluator opens {sorted(observed)}, expected {times}"
    )
    completed_takes = [index[int(t)] for t, flag, close, *_ in rows
                       if flag == "1" and float(close) > 10]
    assert completed_takes == list(_TAKEN), (
        f"NOT COMPARED: requested bars that ran the helper at completion: "
        f"{completed_takes}, expected {_TAKEN}"
    )
    # As on TradingView (pineforge-engine#1142): on historical bars a lookahead_on request reads the
    # requested bucket's final value (regular chart and Deep Backtesting), so
    # each completed bucket is evaluated once with no provisional rows.
    assert all(flag == "1" for _, flag, *_ in rows), (
        f"NOT COMPARED: expected one completed evaluation per bucket, observed {rows}"
    )
    for timestamp, complete, close, sparse, *dense in rows:
        i = index[int(timestamp)]
        # A run sees the count its last completed run left, plus itself.
        completed_before = sum(j < i for j in _TAKEN)
        expected = completed_before + 1 if float(close) > 10 else -2
        assert float(sparse) == expected, (i, complete, close, sparse, expected)
        if has_dense:
            assert float(dense[0]) == i + 1, (i, complete, dense[0], i + 1)


@pytest.mark.parametrize("name", sorted(_CALL_STATE))
def test_helper_state_counts_completed_calls_with_provisional_evaluations(name):
    # In a live run with three 5m children per 15m bucket, untaken buckets run the conditional
    # call provisionally at child 0 (seeing completed_before + 1) and roll back
    # without committing; taken buckets run it at provisional child 1 and
    # completed child 2 (both seeing completed_before + 1 without double-
    # counting); the dense sibling sees i + 1 on all three children of bucket i.
    source, values, has_dense = _CALL_STATE[name]
    times = [_START + i * _BAR_MS for i in range(16)]
    bars = [
        f"Bar{{10, 11, 9, {11 if take else 9}, 1, {timestamp + child * 300_000}LL}}"
        for i, timestamp in enumerate(times)
        for child, take in enumerate((i not in _TAKEN, i in _TAKEN, i in _TAKEN))
    ]
    output = run_emitted_tu(
        transpile(source),
        LIVE_RUN + _STATE_DRIVER.replace("VALUES", values).replace("BARS", ",\n".join(bars)),
        opt="-O2", label=f"helper state on a conditional call with provisional runs ({name})",
    )
    rows = [line.split() for line in output.splitlines()]
    width = 5 if has_dense else 4
    assert all(len(row) == width and row[1] in ("0", "1") for row in rows), (
        f"NOT COMPARED: expected {width} columns with a completion flag; received {rows}"
    )
    completed = [int(t) for t, complete, *_ in rows if complete == "1"]
    assert completed == times, f"NOT COMPARED: completed opens {completed}, expected {times}"
    provisional = [int(t) for t, complete, *_ in rows if complete == "0"]
    expected_provisional = [t for t in times for _ in range(2)]
    assert provisional == expected_provisional, (
        f"NOT COMPARED: provisional opens {provisional}, expected {expected_provisional}"
    )
    index = {t: i for i, t in enumerate(times)}
    completed_takes = [index[int(t)] for t, flag, close, *_ in rows
                       if flag == "1" and float(close) > 10]
    assert completed_takes == list(_TAKEN), (
        f"NOT COMPARED: requested bars that ran the helper at completion: "
        f"{completed_takes}, expected {_TAKEN}"
    )
    provisional_takes = [index[int(t)] for t, flag, close, *_ in rows
                         if flag == "0" and float(close) > 10]
    assert provisional_takes == list(range(len(times))), (
        f"NOT COMPARED: requested bars that ran the helper provisionally: "
        f"{provisional_takes}, expected each bucket once"
    )
    for timestamp, complete, close, sparse, *dense in rows:
        i = index[int(timestamp)]
        completed_before = sum(j < i for j in _TAKEN)
        expected = completed_before + 1 if float(close) > 10 else -2
        assert float(sparse) == expected, (i, complete, close, sparse, expected)
        if has_dense:
            assert float(dense[0]) == i + 1, (i, complete, dense[0], i + 1)


def test_global_read_inside_a_conditional_call_is_lowered_around_it():
    # ``g`` is a statement of the requested context. The conditional call
    # reads it first; the other arm reads the same local, which only exists
    # there when the global's statements stay outside the call.
    cpp = transpile("""//@version=6
strategy("Global read in a conditional call")
scaled(float v) =>
    a = v * 2
    a
g = scaled(close)
f(float x) => x[1] + g
plot(request.security(syminfo.tickerid, "15", close > open ? f(close) : g))
""")
    body = cpp[cpp.index("void _eval_security_0("):]
    declared = re.search(r"\b\w+ (_sec0_scaled_\d+_a) = ", body)
    assert declared is not None, "NOT COMPARED: the global's helper local is not declared"
    assert "_req_sec_0 = " in body, "NOT COMPARED: the evaluator assigns no result"
    assert declared.start() < body.index("_req_sec_0 = "), (
        f"{declared.group(1)} is declared inside the payload expression, "
        "out of reach of its other reads"
    )
    compile_cpp(cpp, label="global read inside a conditional helper call")


# --- F3 and F4 --------------------------------------------------------------

def _registered_ring_types(request_flags, argument, caller_frames=()):
    """Types of argument histories with one entry per requested bar for a
    conditional ``lag(argument)`` that reads ``x[1]``."""
    call = FuncCall(callee=Identifier(name="lag"), args=[argument])
    frame = security_module._SecurityHelperArgumentFrame(
        {"x": argument}, tuple(caller_frames),
        FuncInfo(name="lag", param_types=[], return_type=None), call=call)
    emitter = security_module.SecurityEmitter()
    emitter.ctx = SimpleNamespace(identifier_binding_scopes={})
    emitter._security_calls = [{"sec_id": 0, **request_flags}]
    emitter._security_arg_history_sec = 0
    emitter._security_arg_history_discovering = True
    emitter._security_lazy_call_ids = {id(call)}
    emitter._security_sparse_arg_histories = {}
    emitter._security_sparse_call_paths = {}
    emitter._ask_bars = lambda offset, *series: None
    read = Subscript(object=Identifier(name="x"), index=NumberLiteral(value=1))
    registered = emitter._security_register_sparse_argument(
        read, argument, (*caller_frames, frame))
    types = [cell.completed_type
             for cell in emitter._security_sparse_arg_histories.get(0, {}).values()]
    assert registered == bool(types), (
        f"NOT COMPARED: registration answered {registered}, rings {types}"
    )
    return types


@pytest.mark.parametrize("flags", [
    {}, {"is_lower_tf_array": True}, {"foreign": True}, {"heikinashi": True},
    {"runtime_context": True},
])
def test_every_request_keeps_a_parameter_entry_per_requested_bar(flags):
    assert _registered_ring_types(flags, Identifier(name="close")) == ["double"]


def _same_outcome_as_base(source, tmp_path, base=_BASE, *, adjust_reference=None):
    reference = reference_codegen(base)
    assert reference is not None, f"NOT COMPARED: base {base} unavailable; head has source"
    path = tmp_path / "script.pine"
    path.write_text(source, encoding="utf-8")
    before = transpile_json(path, root=reference)
    after = transpile_json(path)
    if adjust_reference is not None:
        assert before["ok"], before.get("diagnostics")
        before["cpp"] = adjust_reference(before["cpp"], reference)
    if "cpp" in after:
        after["cpp"] = without_ordered_na_predicate(legacy_tickerid_cpp(after["cpp"]))
        after["cpp"] = legacy_request_clears(after["cpp"], before["cpp"])
        after["cpp"] = without_open_sample_flags(after["cpp"])
    assert after == before, (
        f"head ok={after['ok']}, base ok={before['ok']}; "
        f"head diagnostics {after['diagnostics']}, base diagnostics {before['diagnostics']}"
    )
    return before


def test_daily_called_average_passed_to_a_conditional_reader_keeps_its_cpp(tmp_path):
    source = """//@version=6
strategy("One average each day")
prior(float x) => nz(ta.sma(x, 2)[1], -1)
showValue(float v) => close > open ? v + v : -9
out = request.security(syminfo.tickerid, "D", showValue(prior(high)))
plot(out)
"""
    before = _same_outcome_as_base(source, tmp_path, "1936fd649445612e4f6993b6309aade38c1c17c1")
    assert before["ok"] and before["cpp"], f"NOT COMPARED: expected generated C++, got {before}"


def test_a_caller_binding_is_not_a_bar_field_by_its_spelling():
    # ``wrapped(close)`` binding a parameter spelled ``time``, then
    # ``lag(time)``: the argument is the caller's float, not the bar's time.
    assert _registered_ring_types({}, Identifier(name="time")) == ["int64_t"], (
        "NOT COMPARED: the requested bar's own time registered no int64_t ring"
    )
    outer = FuncCall(callee=Identifier(name="wrapped"), args=[Identifier(name="close")])
    caller = security_module._SecurityHelperArgumentFrame(
        {"time": outer.args[0]}, (),
        FuncInfo(name="wrapped", param_types=[], return_type=None), call=outer)
    # Its past is what the call was given, whatever that is
    # (tests/fixtures/function_global_history/README.md).
    assert _registered_ring_types({}, Identifier(name="time"), (caller,)) == ["double"]


def test_a_parameter_spelled_time_has_the_past_of_what_its_call_was_given():
    # The review's script for F4. ``lag`` reads the closes that ``wrapped``
    # was given (tests/fixtures/function_global_history/README.md), as it does
    # where the parameter has a name of its own.
    named, plain = (_eval_body(transpile("""//@version=6
strategy("Caller parameter spelled time")
lag(float x) => x[1]
wrapped(float NAME) => lag(NAME)
sample() => close > open ? wrapped(close) : na
plot(request.security(syminfo.tickerid, "15", sample()))
""".replace("NAME", name)), 0, None) for name in ("time", "aa"))
    assert named == plain
    assert re.search(r"const double _pf_arg_0 = \(?bar\.close\)?;", named), named


# --- Byte control -----------------------------------------------------------

def _with_integer_helper_state(cpp, _reference):
    """Add the integer store to the historical C++ and keep all other bytes pinned."""
    floats = "_security_helper_series_"
    integers = "_security_helper_series_int_"
    slot, = re.findall(rf"decltype\(GeneratedStrategy::{floats}\) _pf_value_(\d+);", cpp)
    slot = int(slot)

    # The new map follows the floating map in the checkpoint and its snapshot.
    def shift_slot(match):
        index = int(match[1])
        return f"_pf_value_{index + 1}" if index > slot else match[0]

    cpp = re.sub(r"\b_pf_value_(\d+)\b", shift_slot, cpp)
    for template in (
        "    std::unordered_map<std::string, Series<{element}>> {name};",
        "        decltype(GeneratedStrategy::{name}) _pf_value_{index};",
        "            {name},",
        "        this->{name} = decltype(this->{name}){{}};",
    ):
        original = template.format(element="double", name=floats, index=slot)
        added = template.format(element="int64_t", name=integers, index=slot + 1)
        assert cpp.count(original) == 1, original
        cpp = cpp.replace(original, original + "\n" + added)

    # Only the persistent integer and its seed move; both bands stay double.
    key, = re.findall(rf'{floats}\["(\w+)@var_seed"\]\.push\(0\);', cpp)
    for suffix in ("", "@var_seed"):
        subscript = f'["{key}{suffix}"]'
        cpp = cpp.replace(floats + subscript, integers + subscript)

    # expectation corrected: nz() reads the earlier direction as it lies in the series -> as a
    # double, because an earlier value can be missing. So what it gives enters a place of
    # whole numbers by a store: on the chart the whole choice, in the request each arm for
    # itself (docs/reference/known-codegen-quirks.md, 9).
    rhs, = re.findall(r"^        dir\.update\((\(.*\))\);$", cpp, re.M)
    read = rhs.replace("(dir[1])", f"(({integer_to_double('dir[1]')}))")
    today = prior_integer_casts(integer_store(read))
    cpp = with_hunk(cpp, (f" dir.update({rhs});", f" dir.update({today});"), 1)

    held = f'{integers}["{key}"]'
    rhs, = re.findall(rf"{re.escape(held)}\.update\((\(.*\))\);", cpp)
    up, _, rest = rhs.partition(" ? (1) : (")
    down, _, kept = rest.removesuffix("))").partition(" ? ((-1)) : (")
    kept = kept.removesuffix("))").replace(
        f"({held}[1])", f"({integer_to_double(f'{held}[1]')})")
    down = f"{down} ? ((-1)) : ({int64_store(kept)}))"
    today = prior_integer_casts(int64_store(f"{up} ? (1) : ({int64_store(down)}))"))
    cpp = with_hunk(cpp, (f"{held}.update({rhs});", f"{held}.update({today});"), 1)

    # expectation corrected: a whole number -> a double for the first part, because the chart
    # has none before the first requested bar has closed (the same page). The request hands
    # on both parts as doubles.
    cpp = with_hunk(cpp, ("std::tuple<int, double> f_alma_sig_cs0(",
                          "std::tuple<double, double> f_alma_sig_cs0("), 1)
    first, second = f"{held}[0]", "_sec0_f_alma_sig_1_alma"
    doubles = f"{integer_to_double(integer_to_double(first))}, {integer_to_double(second)}"
    return with_hunk(cpp, (f" _req_sec_0 = std::make_tuple({first}, {second});",
                           f" _req_sec_0 = std::make_tuple({doubles});"), 1)


def test_dense_helper_state_keeps_base_cpp(tmp_path):
    # The requested ``var int dir`` needs integer history even with a literal seed.
    # ta.alma and ta.stdev are built from the types that check their length.
    before = _same_outcome_as_base("""//@version=6
strategy("Dense helper state")
int almaLen = 9
int sdLen = 9
float almaFactor = 1.5

f_alma_sig(float src) =>
    float alma = ta.alma(src, almaLen, 0.85, 4.0)
    float dev = ta.stdev(src, sdLen)
    float upper = alma + almaFactor * dev
    float lower = alma - almaFactor * dev
    float prevUpper = nz(upper[1], upper)
    float prevLower = nz(lower[1], lower)
    upper := upper < prevUpper or src[1] > prevUpper ? upper : prevUpper
    lower := lower > prevLower or src[1] < prevLower ? lower : prevLower
    var int dir = 0
    dir := src > upper ? 1 : src < lower ? -1 : nz(dir[1], 0)
    [dir, alma]

[sig15, alma15] = request.security(syminfo.tickerid, "15", f_alma_sig(close[1]), lookahead=barmerge.lookahead_off)
plot(sig15 + alma15)
""", tmp_path, adjust_reference=lambda cpp, base: with_pine_source_ta(
        _with_integer_helper_state(cpp, base)))
    assert before["ok"] and before["cpp"], f"NOT COMPARED: base produced no C++: {before}"
    assert "security_series_slot_is_new(0)" in before["cpp"], (
        "NOT COMPARED: the control lowers no requested-bar slot"
    )
