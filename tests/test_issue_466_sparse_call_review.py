"""#466 review: what a conditional helper call's own clock must keep working.

The first #466 change gave ``x[k]`` of a bar-field argument the clock of its
written call when that call is conditional. Its review named four defects;
each test here has one of them as its target:

* a ``ta.*`` site the evaluator computes where it opens still reads the
  requested-bar history of that argument, which must stay declared (F1);
* state a helper keeps on such a call -- a local read with history, a
  ``var`` -- advances with the call's completed runs (F2);
* ``request.security`` keeps one parameter entry per requested bar; the
  other request kinds retain their earlier history (F3);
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
from pineforge_codegen import transpile
from pineforge_codegen.ast_nodes import FuncCall, Identifier, NumberLiteral, Subscript
from pineforge_codegen.errors import CompileError
from tests._compile import (
    compile_cpp,
    historical_security_lookahead_projection_setup,
    run_emitted_tu,
)
from tests._e2e import reference_codegen, transpile_json
from tests._number_format_cpp import NumberFormatCase, with_number_formatter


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
LOOKAHEAD_PROJECTION_DECLS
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
    LOOKAHEAD_PROJECTION_SETUP
    std::cout << std::setprecision(17);
    std::vector<Bar> bars = {BARS};
    strategy.run(bars.data(), bars.size(), "5", "5");
    if (!strategy.last_error().empty()) {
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
    # A ``var`` counter. Under ``sample()``'s ternary the declaration is
    # refused ("inside conditional control flow",
    # tests/test_security_helper_local_var.py); a global's initializer is
    # the spelling that reaches the same conditional call.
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
        _STATE_DRIVER.replace("LOOKAHEAD_PROJECTION_DECLS", "")
        .replace("LOOKAHEAD_PROJECTION_SETUP", "")
        .replace("VALUES", values)
        .replace("BARS", ",\n".join(bars)),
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
        f"NOT COMPARED: completed calls {completed_takes}, expected {_TAKEN}"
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
    # Derivation under explicit historical_security_lookahead_projection=0 on
    # three 5m children per 15m bucket: untaken buckets run the conditional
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
    decls, setup = historical_security_lookahead_projection_setup(False)
    output = run_emitted_tu(
        transpile(source),
        _STATE_DRIVER.replace("LOOKAHEAD_PROJECTION_DECLS", decls)
        .replace("LOOKAHEAD_PROJECTION_SETUP", setup)
        .replace("VALUES", values)
        .replace("BARS", ",\n".join(bars)),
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
        f"NOT COMPARED: completed calls {completed_takes}, expected {_TAKEN}"
    )
    provisional_takes = [index[int(t)] for t, flag, close, *_ in rows
                         if flag == "0" and float(close) > 10]
    assert provisional_takes == list(range(len(times))), (
        f"NOT COMPARED: provisional calls {provisional_takes}, expected one per bucket"
    )
    for timestamp, complete, close, sparse, *dense in rows:
        i = index[int(timestamp)]
        completed_before = sum(j < i for j in _TAKEN)
        expected = completed_before + 1 if float(close) > 10 else -2
        assert float(sparse) == expected, (i, complete, close, sparse, expected)
        if has_dense:
            assert float(dense[0]) == i + 1, (i, complete, dense[0], i + 1)


def test_var_counter_under_the_conditional_call_keeps_its_refusal():
    # The review's script for F2, as written. Its ``var`` sits in a helper a
    # ternary arm calls, which was refused before #466 and still is: the
    # ``var`` row above reaches the conditional call through a global.
    with pytest.raises(CompileError, match="inside conditional control flow"):
        transpile("""//@version=6
strategy("F2")
cnt(int x) =>
    var int n = 0
    n += 1
    x[1] > 0 ? n : n
sample() => close > open ? cnt(time) : -2
plot(request.security(syminfo.tickerid, "15", sample(), lookahead=barmerge.lookahead_on))
""")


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
    """Element types of the call-clock rings discovery registers for
    ``lag(argument)``'s ``x[1]``, the call being conditional."""
    call = FuncCall(callee=Identifier(name="lag"), args=[argument])
    frame = security_module._SecurityHelperArgumentFrame(
        {"x": argument}, tuple(caller_frames), call=call)
    emitter = security_module.SecurityEmitter()
    emitter.ctx = SimpleNamespace(identifier_binding_scopes={})
    emitter._security_calls = [{"sec_id": 0, **request_flags}]
    emitter._security_arg_history_sec = 0
    emitter._security_arg_history_discovering = True
    emitter._security_lazy_call_ids = {id(call)}
    emitter._security_sparse_arg_histories = {}
    emitter._security_sparse_call_paths = {}
    read = Subscript(object=Identifier(name="x"), index=NumberLiteral(value=1))
    registered = emitter._security_register_sparse_argument(
        read, argument, (*caller_frames, frame))
    types = [cell.completed_type
             for cell in emitter._security_sparse_arg_histories.get(0, {}).values()]
    assert registered == bool(types), (
        f"NOT COMPARED: registration answered {registered}, rings {types}"
    )
    return types


_OTHER_REQUEST_KINDS = ("is_lower_tf_array", "foreign", "heikinashi", "runtime_context")


@pytest.mark.parametrize("kind", _OTHER_REQUEST_KINDS)
def test_only_standard_request_security_keeps_a_parameter_entry_per_requested_bar(kind):
    actual = _registered_ring_types({}, Identifier(name="close"))
    assert actual == ["double"], (
        f"NOT COMPARED: expected one double series for requested-bar entries, got {actual}"
    )
    assert _registered_ring_types({kind: True}, Identifier(name="close")) == []


_KIND_REQUESTS = {
    "is_lower_tf_array": ('v = request.security_lower_tf(syminfo.tickerid, "1", sample())\n'
                          "plot(array.size(v))\n"),
    "foreign": 'v = request.security("PF:A", "60", sample())\nplot(v)\n',
    "heikinashi": ('v = request.security(ticker.heikinashi(syminfo.tickerid), "15", sample())\n'
                   "plot(v)\n"),
    "runtime_context": NumberFormatCase(
        'chosen = bar_index >= 0 ? "D" : str.tostring(bar_index)\n'
        "v = request.security(syminfo.tickerid, chosen, sample())\nplot(v)\n"),
}


def _with_runtime_call_history(cpp):
    """Add the two written calls to the expected runtime evaluator and its state."""
    rings = ("_sec0_call_hist_0", "_sec0_call_hist_1")
    members = (*rings, "_sec0_call_open_0", "_sec0_call_open_1")
    last = "_sec0_hist_open"

    def replace(old, new):
        nonlocal cpp
        count = cpp.count(old)
        assert count == 1, f"NOT COMPARED: expected one {old!r}, got {count}"
        cpp = cpp.replace(old, new, 1)

    def following(old, lines):
        replace(old, "\n".join((old, *lines)))

    following(f"    Series<double> {last};", [
        f"    Series<double> {n};" if n in rings else f"    bool {n} = false;" for n in members])
    for form, added in (
        ("        decltype(GeneratedStrategy::{0}) {0};", members),
        ("            pineforge::observe_owned_storage(out, {0});", members),
        ("            {0},", members),
        ("                {0}.clear();", rings),
    ):
        following(form.format(last), [form.format(n) for n in added])
    copy = "{0}(owner_value->{0})"
    replace(copy.format(last), ", ".join(copy.format(n) for n in (last, *members)))
    following(f"        this->{last} = decltype(this->{last}){{}};", [
        f"        this->{n} = decltype(this->{n}){{}};" if n in rings else f"        this->{n} = false;"
        for n in members])

    # The result, close and open occupy slots 0, 1 and 2 before the new members.
    def shift_slot(match):
        index = int(match[2])
        return match[1] + str(index + len(members)) if index > 2 else match[0]

    cpp = re.sub(r"((?:decltype\(GeneratedStrategy::\w+\) |_pf_script_state_checkpoint_->)_pf_value_)(\d+)",
                 shift_slot, cpp)
    following(f"        decltype(GeneratedStrategy::{last}) _pf_value_2;", [
        f"        decltype(GeneratedStrategy::{n}) _pf_value_{i};" for i, n in enumerate(members, 3)])

    following("    void _eval_security_0(_RuntimeSec0& _pf_state, const Bar& bar, bool is_complete) {", [
        f"        double {r}_next = na<double>(); bool {r}_set = false;" for r in rings])
    for i, (field, r) in enumerate(zip(("close", "open"), rings, strict=True)):
        replace(f"_pf_state._sec0_hist_{field}[0]", "([&]() {\n"
                f"        const double _pf_arg_{i} = bar.{field};\n"
                f"        {r}_next = _pf_arg_{i}; {r}_set = true;\n"
                f"return _pf_state.{r}[0]; }}())")
    following("            _pf_state._sec0_hist_open.push(bar.open);\n        }", [
        "        if (is_complete) {",
        *(f"            _pf_state.{r}.push({r}_set ? {r}_next : (_pf_state.{r}[0]));" for r in rings),
        "        }",
    ])
    return cpp


def _same_outcome_as_base(source, tmp_path, base=_BASE, *, kind=None, uses_number_formatter=False):
    reference = reference_codegen(base)
    assert reference is not None, f"NOT COMPARED: base {base} unavailable; head has source"
    path = tmp_path / "script.pine"
    path.write_text(source, encoding="utf-8")
    before = transpile_json(path, root=reference)
    after = transpile_json(path)
    if uses_number_formatter:
        assert before["ok"], before.get("diagnostics")
        before["cpp"] = with_number_formatter(before["cpp"], reference)
    # Expectation moved: a timeframe chosen per bar is a series timeframe, so its runtime template now marks its cursor (2026-12-03).
    if kind == "runtime_context":
        assert before["ok"] and after["ok"], (
            f"NOT COMPARED: expected two successful translations; base={before['ok']} "
            f"{before['diagnostics']}, head={after['ok']} {after['diagnostics']}"
        )
        mark = "cursor.series_selected_timeframe = true;"
        counts = tuple(sum(line.strip() == mark for line in cpp.splitlines())
                       for cpp in (before["cpp"], after["cpp"]))
        assert counts == (0, 1), f"NOT COMPARED: expected (base, head) marks (0, 1), got {counts}"
        empty = re.search(
            r"^        _RuntimeSec0\([^\n]*\)\n            : [^\n]+ \{\}$",
            before["cpp"], re.MULTILINE)
        assert empty is not None, (
            "NOT COMPARED: expected an empty _RuntimeSec0 constructor in base, found none"
        )
        marked = empty[0].removesuffix(" {}") + f" {{\n            {mark}\n        }}"
        # Expectation moved: a function called inside a request whose timeframe is chosen per bar keeps its own history per call (2026-12-03).
        expected = _with_runtime_call_history(before["cpp"].replace(empty[0], marked, 1))
        assert after == {**before, "cpp": expected}
        return before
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


@pytest.mark.parametrize("kind", _OTHER_REQUEST_KINDS)
def test_other_request_kinds_keep_the_base_outcome(kind, tmp_path):
    # The whole answer of the base for a conditional helper call in each
    # other kind of request: its C++, or its refusal, byte for byte.
    request = _KIND_REQUESTS[kind]
    _same_outcome_as_base(
        '//@version=6\nstrategy("Other request kinds")\n'
        "lag(float x) => x[1]\n"
        "sample() => close > open ? lag(close) : lag(open)\n"
        + request, tmp_path, kind=kind, uses_number_formatter=isinstance(request, NumberFormatCase))


def test_a_caller_binding_is_not_a_bar_field_by_its_spelling():
    # ``wrapped(close)`` binding a parameter spelled ``time``, then
    # ``lag(time)``: the argument is the caller's float, not the bar's time.
    assert _registered_ring_types({}, Identifier(name="time")) == ["int64_t"], (
        "NOT COMPARED: the requested bar's own time registered no int64_t ring"
    )
    outer = FuncCall(callee=Identifier(name="wrapped"), args=[Identifier(name="close")])
    caller = security_module._SecurityHelperArgumentFrame(
        {"time": outer.args[0]}, (), call=outer)
    assert _registered_ring_types({}, Identifier(name="time"), (caller,)) == []


def test_parameter_spelled_time_keeps_the_base_outcome(tmp_path):
    # The review's script for F4. The analyzer gives a callable's parameter
    # spelled like a builtin a private name before codegen, so this compares
    # what that leaves: the base's answer, whatever it is.
    _same_outcome_as_base("""//@version=6
strategy("Caller parameter spelled time")
lag(float x) => x[1]
wrapped(float time) => lag(time)
sample() => close > open ? wrapped(close) : na
plot(request.security(syminfo.tickerid, "15", sample()))
""", tmp_path)


# --- Byte control -----------------------------------------------------------

def test_dense_helper_state_keeps_base_cpp(tmp_path):
    # ``dir`` has a literal seed, even though its later stores read the bar.
    # Keep the entire base result for this concordance shape.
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
""", tmp_path)
    assert before["ok"] and before["cpp"], f"NOT COMPARED: base produced no C++: {before}"
    assert "security_series_slot_is_new(0)" in before["cpp"], (
        "NOT COMPARED: the control lowers no requested-bar slot"
    )
