"""Where recent codegen rules meet each other and existing main rules
(composition checks).

- An integer ``+ - *`` whose value 32 bits may not hold is computed in 64
  bits (``_int_range``), whether a ``%`` or ``/`` reads it or not, an
  ``array.get`` operand among them.
- The requested-global history rule keeps the history of a global a ``request.security`` payload
  reads at an offset on the requested bars, typed from the global: it is
  typed as the same expression read inline is (an operator expression's is a
  double, whose na reads na), and a global holding a 64-bit integer (wide arithmetic
  rule, or an epoch) keeps it in a double; the global's ``int`` wrapped it.
  It lowers a global bound to a user call once per evaluator: a read
  outside the helper block its locals were emitted in lowers it again (it
  named locals out of scope, where main compiled).
- The requested-helper loop rule runs a ``request.security`` helper's ``for`` loop on the
  requested bar: its counter is a counted loop's binder for the 64-bit arithmetic
  rule, as on the chart (a helper-bound name was left 32-bit), and a helper
  parameter or a global that the loop reads keeps the value that it had ahead
  of the loop: the call behind it (``h(ta.sma(close, 3), n)``) runs once, not
  once per iteration.
- A ``ta.change`` / ``mom`` / ``roc`` in a top-level if block moves when the
  block runs and compares with its source a number of chart bars ago, held on
  the bars that skip the block, and a call with a history mark is a variable
  of the block its statement stands in, worked out before the statement: an if
  whose head reads such a history below a lazy ``and`` and whose body calls
  ``ta.roc`` takes both rules, as do a value-form if and a nested if whose
  heads call a function reading its own call's history below a lazy ``and``,
  and a ternary whose head reads one beside a lazy ``ta.change``.

TradingView's tapes of ``fixtures/cgint7_tv`` spell every value on every
sampled bar; all three replay whole.
"""

from __future__ import annotations

import csv
import datetime as dt
import math
import re
from pathlib import Path

import pytest

from pineforge_codegen import transpile
from tests._compile import compile_cpp
from tests._e2e import Build, skip_unless_e2e_env
from tests._private_fixtures import fixture_path
from tests._security_tapes import TAPE_TZ, replay, source, tape_exits
from tests._tail_e_tapes import BAR_MS, DAY_MS, START_MS, build, engine_rows, feed, mismatches
from tests._tape_trades import Rows, assert_same_trades, tape_trades
from tests.test_security_helper_arg_history import _assert_completed, _run_requested

FIXTURES = Path(__file__).parent / "fixtures" / "cgint7_tv"
PRODUCTS = "cgint7_int_products"
LAZY = "cgint7_lazy"
LOOPS = "cgint7_loop_products"
FIELDS = ("pm", "ag", "w", "r", "dv", "dd", "zz", "fl", "p", "q2", "pr")
LOOP_FIELDS = ("s", "w", "q", "v")
HEAD = '//@version=6\nstrategy("composition probe")\n'


def _rows(name: str) -> Rows:
    """``(kind, fill instant UTC ms) -> Signal`` of every row of a tape,
    ``kind`` "E" for an entry and "X" for a close."""
    rows = {}
    path = fixture_path(FIXTURES / f"{name}_tv_trades.csv")
    with path.open(encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            if not row["Signal"]:
                continue  # the range-end close of a position left open
            ms = int(dt.datetime.strptime(row["Date and time"], "%Y-%m-%d %H:%M")
                     .replace(tzinfo=TAPE_TZ).timestamp() * 1000)
            rows[("E" if row["Type"].startswith("Entry") else "X", ms)] = row["Signal"]
    return Rows(rows, tape_trades(path))


@pytest.fixture(scope="module")
def tapes() -> dict[str, Rows]:
    return {name: tape_exits(name, FIXTURES) for name in (PRODUCTS, LOOPS)}


@pytest.fixture(scope="module")
def replays(tapes, tmp_path_factory) -> dict[str, Rows]:
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("compositions")
    return replay(engine, base, {name: Build(source(name, FIXTURES)) for name in tapes})


def _field_differences(tape: Rows, fields: tuple, exits: Rows) -> dict[str, set]:
    """Per field, the (TradingView, engine) pairs that differ; up to the
    tape's last exit the engine holds exactly the tape's trades."""
    assert len(tape) == 312
    assert_same_trades(tape.trades, exits.trades)
    differ: dict[str, set] = {}
    for ms, signal in tape.items():
        tv_fields, pf_fields = signal.split("|"), exits[ms].split("|")
        assert len(tv_fields) == len(pf_fields) == len(fields), (signal, exits[ms])
        for field, tv, pf in zip(fields, tv_fields, pf_fields):
            if tv != pf:
                differ.setdefault(field, set()).add((tv, pf))
    return differ


def test_the_int_products_tape_replays(tapes, replays):
    tape = tapes[PRODUCTS]
    differ = _field_differences(tape, FIELDS, replays[PRODUCTS])
    assert not differ, {name: sorted(v)[:3] for name, v in differ.items()}
    last = max(tape)
    # The tape's values leave int32 (w, p) and na stays na (zz).
    first = tape[min(tape)].split("|")
    assert int(first[FIELDS.index("w")]) > 2**31 and first[FIELDS.index("zz")] == "NaN"
    assert int(tape[last].split("|")[FIELDS.index("p")]) > 2**31


def test_a_product_has_one_form_whoever_reads_it():
    cpp = transpile(HEAD + 'var int n = 400\nn += 1\nr = (n * 3600000) % 1000000007\n'
                    'var st = array.new_int(1, 42)\nv = (array.get(st, 0) * 48271) % 2147483647\n'
                    'w = n * 3600000\nq = (n * 3) / 2\nx = r + v + w + q\n'
                    'if x > 0\n    strategy.entry("L", strategy.long)\n')
    lines = {line.strip().split(" = ", 1)[0]: line.strip() for line in cpp.splitlines()
             if line.strip()[:2] in ("r ", "v ", "w ", "q ")}
    # The 64-bit product, under the % and without one. Neither side can be
    # missing, so it is plain (docs/reference/known-codegen-quirks.md, 9).
    for name in ("r", "w"):
        assert "(static_cast<int64_t>(n) * 3600000)" in lines[name]
    # The same for an array element, and under a division.
    assert "(static_cast<int64_t>([&](auto&& __pf_array)" in lines["v"]
    assert ") * 48271)" in lines["v"]
    assert "(static_cast<int64_t>(n) * 3)" in lines["q"]


def _history_series(decl: str, read: str = "g[1]") -> str:
    cpp = transpile(HEAD + decl + f'p = request.security(syminfo.tickerid, "60", {read})\n'
                    'if p > 0\n    strategy.entry("L", strategy.long)\n')
    (line,) = [ln.strip() for ln in cpp.splitlines() if "_sec0_expr_hist_0;" in ln
               and ln.strip().startswith("Series<")]
    return line


def test_a_payload_global_history_is_a_double():
    double, integer = "Series<double> _sec0_expr_hist_0;", "Series<int64_t> _sec0_expr_hist_0;"
    assert _history_series("g = bar_index * 86400000\n") == double
    assert _history_series("var int k = 0\nk += 1\ng = k * 86400000\n") == double
    # An int global's history is a double too: its na reads na (a
    # Series<int> read na<int>() as -2147483648 on the first requested bar),
    # as an operator expression's read inline does.
    assert _history_series("g = bar_index * 3\n") == double
    assert _history_series("f() => bar_index * 3\ng = f()\n") == double
    assert _history_series("", "(bar_index * 3)[1]") == double
    # An inline call's history has the type of the function's result, 64 bits
    # here (a product past 32 bits is whole in a request on TradingView, too).
    assert _history_series("f() => bar_index * 3\n", "f()[1]") == integer


SM = "sm(len) =>\n    a = ta.sma(close, len)\n    a * 1\nrng = sm(5)\n"
METHOD_SM = ("method sm(float x, int len) => ta.sma(x, len) * 1\n"
             "f() =>\n    a = close.sm(5)\n    a * 1\nrng = f()\n")


def _pick(decl: str, body: str) -> str:
    return (HEAD + decl + "pick(c) =>\n    float s = 0.0\n" + body
            + 'p = request.security(syminfo.tickerid, "240", pick(close > open))\n'
            'if p > 0\n    strategy.entry("L", strategy.long)\n')


@pytest.mark.parametrize("decl", [SM, METHOD_SM])
def test_a_stateful_global_read_with_history_is_lowered_where_it_runs_once(decl):
    """A history read on the requested clock and a read in another block
    that runs on the same bar would lower the call twice, its SMA advancing
    twice a bar. As a line of the script it runs once."""
    pine = _pick(decl, "    if c\n        s := rng\n    s + rng[1]\n")
    cpp = transpile(pine.replace("sm(5)", "sm(2)").replace('"240"', '"60"'))
    # Every hour closes above its open. The averages of two closes are 4.5, 7.5,
    # 10.5 and 13.5 from the second hour on.
    _assert_completed(_run_requested(cpp)["chart15"], [math.nan, math.nan, 12, 18, 24])


@pytest.mark.parametrize("decl", [SM, METHOD_SM])
def test_a_stateful_global_whose_history_an_arm_reads_is_worked_out_ahead(decl):
    # TradingView works a payload's global out on every requested bar
    # (test_security_global_history.py), so its SMA advances once there,
    # whether the arm runs or not. The values are in
    # test_requested_history_behind_a_condition.py.
    cpp = transpile(_pick(decl, "    if c\n        s := rng[1]\n    s + rng\n"))
    evaluator = cpp[cpp.index("void _eval_security_0("):cpp.index("void evaluate_security(")]
    assert evaluator.count(".compute(") == 1, evaluator
    compile_cpp(cpp, label="stateful global whose history an arm reads")


@pytest.mark.parametrize("body", [
    # A read under a builtin keeps the chart's series, as on main.
    "    if c\n        s := rng\n    s + rng + nz(rng[1])\n",
    "    if c\n        s := rng\n    s + rng + (na(rng[1]) ? 1.0 : 0.0)\n",
    # Two arms of one if never run on the same bar.
    "    if c\n        s := rng[1]\n    else\n        s := rng\n    s\n",
])
def test_a_stateful_global_lowered_twice_where_main_compiled_or_never_twice_a_bar(body):
    compile_cpp(transpile(_pick(SM, body)), label="stateful global lowered twice")


@pytest.mark.parametrize("payload", [
    "nz(g[1], 0) / 2",
    "k(nz(g[1], 0))",
])
def test_a_history_read_under_a_builtin_is_divided_as_a_fraction(payload):
    """The payload's ``/`` divides in floating point (a double mark on the int
    history made it C++ integer division)."""
    cpp = transpile(HEAD + "f() => bar_index * 3\ng = f()\nk(x) => x / 2\n"
                    f'p = request.security(syminfo.tickerid, "60", {payload})\n'
                    'if p > 0\n    strategy.entry("L", strategy.long)\n')
    # g is 0, 3, 6, 9 and 12 on the five hours.
    _assert_completed(_run_requested(cpp)["chart15"], [0, 0, 1.5, 3, 4.5])


def test_a_string_global_history_on_the_requested_clock():
    cpp = transpile(HEAD + "f() => str.tostring(bar_index)\ng = f()\n"
                    'p = request.security(syminfo.tickerid, "60", g[1])\n'
                    'if str.length(p) > 1\n    strategy.entry("L", strategy.long)\n')
    rows = _run_requested(cpp, text_result=True)["chart15"]
    assert [row.value for row in rows if row.complete] == ["", "0", "1", "2", "3"]


def test_an_int_slot_narrows_a_global_history_na_preserving():
    cpp = transpile(HEAD + "f() => bar_index * 3\ng = f()\n"
                    "h() =>\n    int x = g[1]\n    na(x) ? -1 : x\n"
                    'p = request.security(syminfo.tickerid, "60", h())\n'
                    '[a, b] = request.security(syminfo.tickerid, "60", [g[1], close])\n'
                    'if p > 0 and a > 0\n    strategy.entry("L", strategy.long)\n')
    # bar_index * 3 can pass 32 bits: it is worked out in 64, as on TradingView.
    # expectation corrected: slots of int64_t with na<int64_t>() -> double with na<double>(),
    # because the value of the bar before is missing on the first bar, and a number that can be
    # missing is a double (quirk 9 in docs/reference/known-codegen-quirks.md).
    local = [ln for ln in cpp.splitlines() if "double _sec0_h_1_x = " in ln]
    element = [ln for ln in cpp.splitlines() if "_req_sec_1_0 = [&]" in ln]
    assert len(local) == len(element) == 1
    for sec_id, line in enumerate((*local, *element)):
        assert "is_na(_pf_w) ? na<double>()" in line
        assert f"(static_cast<int64_t>(_sec{sec_id}_bar_index_) * 3)" in line
    compile_cpp(cpp, label="int slots of a global history")


def test_a_shared_payload_global_read_outside_its_block_compiles():
    """The requested-global rule lowers a global bound to a user call once per evaluator; its
    first read inside a helper's if branch emitted the call's locals there,
    and the read outside it named them out of scope (main compiled it)."""
    cpp = transpile(HEAD + "rangeOf(len) =>\n    hi = ta.highest(high, len)\n"
                    "    lo = ta.lowest(low, len)\n    hi - lo\nrng = rangeOf(20)\n"
                    "pick(up) =>\n    float out = 0.0\n    if up\n        out := rng\n    out\n"
                    'p = request.security(syminfo.tickerid, "240", pick(close > open) + rng)\n'
                    'if p > 0\n    strategy.entry("L", strategy.long)\n')
    compile_cpp(cpp, label="shared global read outside its block")


@pytest.mark.parametrize("decl, helper, call, values", [
    # Four rounds of twice the close and 1. The closes are 3, 6, 9, 12 and 15.
    ("sm(x) =>\n    a = x * 2\n    a + 1\ncs = sm(close)\n",
     "h(n) =>\n    float s = 0.0\n    for i = 0 to n\n        s += cs\n    s\n",
     "h(3)", (28, 52, 76, 100, 124)),
    # The averages are 6, 9 and 12 from the third hour on.
    ("",
     "h(v, n) =>\n    float s = 0.0\n    for i = 0 to n\n        s += v\n    s\n",
     "h(ta.sma(close, 3), 3)", (math.nan, math.nan, 24, 36, 48)),
    # Each hour closes at its high and adds its volume of 4.
    ("",
     "h(v, n) =>\n    float s = 0.0\n    for i = 0 to n\n        s += v\n    s\n",
     "h(ta.accdist, 3)", (16, 32, 48, 64, 80)),
    # The average and 1, and the block's own 1.
    ("sm(x) =>\n    a = ta.sma(x, 3)\n    a + 1\ncs = sm(close)\n",
     "h(n) =>\n    float s = 0.0\n    for i = 0 to n\n        s += cs\n        cs = 1.0\n"
     "        s += cs\n    s\n",
     "h(3)", (math.nan, math.nan, 32, 44, 56)),
    # A block's local ends at its block, and an initializer reads the
    # enclosing name.
    ("sm(x) =>\n    a = ta.sma(x, 3)\n    a + 1\ncs = sm(close)\n",
     "h(n) =>\n    float s = 0.0\n    for i = 0 to n\n        if i > 100\n            cs = 1.0\n"
     "            s += cs\n        s += cs\n    s\n",
     "h(3)", (math.nan, math.nan, 28, 40, 52)),
    ("",
     "h(v, n) =>\n    float s = 0.0\n    for i = 0 to n\n        v = v + 0.0\n        s += v\n    s\n",
     "h(ta.sma(close, 3), 3)", (math.nan, math.nan, 24, 36, 48)),
])
def test_a_helper_loop_reads_a_name_with_state_behind_it(decl, helper, call, values):
    cpp = transpile(HEAD + decl + helper
                    + f'p = request.security(syminfo.tickerid, "60", {call})\n'
                    'if p > 0\n    strategy.entry("L", strategy.long)\n')
    _assert_completed(_run_requested(cpp)["chart15"], values)


@pytest.mark.parametrize("decl, call", [
    ("g = close * 2\n", "h(open, 3)"),
    # A global's own TA sites are computed once, before the payload.
    ("g = ta.sma(close, 3)\n", "h(open, 3)"),
    ("g = ta.obv\n", "h(open, 3)"),
    ("g = ta.sma(close, 3)\n", "h(g, 3)"),
])
def test_a_helper_loop_reads_globals_computed_before_it(decl, call):
    cpp = transpile(HEAD + decl
                    + "h(src, n) =>\n    float s = 0.0\n    for i = 0 to n\n        s += g + src\n    s\n"
                    + f'p = request.security(syminfo.tickerid, "60", {call})\n'
                    'if p > 0\n    strategy.entry("L", strategy.long)\n')
    compile_cpp(cpp, label="a global computed before a helper loop")


def test_a_payload_loops_counter_product_has_64_bits():
    # As the chart's has.
    cpp = transpile(source(LOOPS, FIXTURES))
    assert "_sec0_h_1_s += (static_cast<int64_t>(_sec0_h_3_i) * 86400000);" in cpp


def test_the_loop_products_tape_replays(tapes, replays):
    tape = tapes[LOOPS]
    differ = _field_differences(tape, LOOP_FIELDS, replays[LOOPS])
    assert not differ, {name: sorted(v)[:3] for name, v in differ.items()}
    assert max(int(signal.split("|")[0]) for signal in tape.values()) > 2**31


def test_the_lazy_tape_replays(tmp_path):
    engine = skip_unless_e2e_env()
    tape = _rows(LAZY)
    assert len(tape) == 384
    chart = feed(engine, tmp_path, START_MS + 4 * DAY_MS + BAR_MS)
    rows, _ = engine_rows(engine, build(tmp_path, LAZY, source(LAZY, FIXTURES)), chart)
    missed = mismatches(tape, rows)
    assert not missed, f"{len(missed)} of {len(tape)} rows differ:\n" + "\n".join(missed[:5])
    # Both rules decide values on the tape: r and c are set (the head's
    # t(bar_index)[1] is bar_index - 1 on every third bar), the nested if ran.
    signals = [signal.split("|") for signal in tape.values()]
    assert any(fields[1] != "na" for fields in signals)
    assert int(signals[-1][-1]) >= 3


def test_the_lazy_compositions_take_both_rules():
    cpp = transpile(source(LAZY, FIXTURES))
    # The change / mom / roc calls of the if blocks (r, c, v, m) and the ternary
    # arm's ta.change (b) move in their place, never before the run.
    moving = re.findall(r"^    \S+ (_ta_(?:change|mom|roc)_\d+);$", cpp, re.M)
    assert len(moving) == 5
    # expectation corrected: compute(close) -> compute(close, length) for ta.change,
    # because its constructor only bounds history. The fixture uses 2 for c and 3 for b.
    changes = [member for member in moving if member.startswith("_ta_change_")]
    lengths = dict(zip(changes, (2, 3), strict=True))
    for member in moving:
        length = f", {lengths[member]}" if member in lengths else ""
        assert f"{member}.compute(current_bar_.close{length})" in cpp, member
        assert f"_precalc_{member}" not in cpp, member
    # Marked calls: the if head's, the ternary's and isNew's (once per body, in
    # both of its per-call-site variants) stand before their statements.
    assert cpp.count("// A call with a history mark is a variable of this block.") == 4
