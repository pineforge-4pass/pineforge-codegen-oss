"""A ``request.security`` payload reading a parameter of the helper that
holds the request.

The payload is evaluated on the requested bars, where the argument a
parameter is bound to is recomputed. The evaluator, a class method, never
bound such a parameter: ``nr(_s, _tf, _e) => request.security(_s, _tf,
_e[1], ...)`` read a member nothing pushed (``na`` on every bar,
talaeaelhussein-prop-scalper-v2-final booked no trade), a bare ``_v`` was
refused as an unknown variable, and ``f(3)`` and ``f(6)`` with
``ta.sma(close, len)`` shared one evaluator built from the first call's
length. ``security_contexts`` resolves each such parameter on every call
path, copies the requests once per distinct value and puts the value in the
parameter's place. What the analyzer's call-site clones already bind exactly
keeps its lowering, and so does a value the requested bars do not recompute
(a user call, a ``var`` global, a name the helper shadows), with a warning
where it reads ``na``. An ``input.source`` value is put in
(``tests/test_security_input_source.py``), and so are ``hl2`` and its family
and a global declared after the helper
(``tests/test_security_price_history_and_later_globals.py``).

TradingView's tapes of ``xa_payload_param`` and ``xa_payload_bare``
(``fixtures/xsym_tv``, BINANCE:ETHUSDT.P 15) spell every call's value on
each close.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import CompileError
from tests import _series_sma_oracle as oracle
from tests._compile import compile_cpp, run_emitted_tu
from tests._e2e import Build, skip_unless_e2e_env
from tests._security_tapes import mismatches, replay, source, tape_exits


XSYM_TV = Path(__file__).parent / "fixtures" / "xsym_tv"
PRELUDE = '//@version=6\nstrategy("T")\n'
TRADE = 'if x > close\n    strategy.entry("L", strategy.long)\n'
UNBOUND = "whose argument PineForge does not recompute on the requested bars: it reads na"


def _evaluators(cpp: str) -> list[str]:
    return [" ".join(body.split()) for body in re.findall(
        r"void _eval_security_\d+\(const Bar& bar, bool is_complete\) \{\n(.*?)\n    \}",
        cpp, re.S)]


def _registrations(cpp: str) -> list[str]:
    return re.findall(r"register_security_eval\((.*)\);", cpp)


def test_each_length_gets_its_own_request():
    cpp = transpile(PRELUDE + (
        'f(len) => request.security(syminfo.tickerid, "D", ta.sma(close, len))\n'
        'x = f(10) + f(20)\n') + TRADE)
    assert _registrations(cpp) == ['0, "D", input_tf_, false, false',
                                   '1, "D", input_tf_, false, false']
    assert re.search(r"_sec0__ta_sma_\w+\(10\)", cpp)
    assert re.search(r"_sec1__ta_sma_\w+\(20\)", cpp)


def test_series_history_reads_each_calls_argument():
    evaluators = _evaluators(transpile(PRELUDE + (
        'g(_e) => request.security(syminfo.tickerid, "D", _e[1])\n'
        'x = g(close) + g(open)\n') + TRADE))
    assert len(evaluators) == 2
    assert "_sec0_hist_close[0]" in evaluators[0]
    assert "_sec1_hist_open[0]" in evaluators[1]


def test_nested_no_repaint_helper_reads_each_global():
    # The talaeaelhussein shape: the series reaches the request through two
    # helpers, each call path with its own.
    cpp = transpile(PRELUDE + (
        'fast = ta.sma(close, 3)\nslow = ta.sma(close, 6)\n'
        'nr(_s, _tf, _e) => request.security(_s, _tf, _e[1], '
        'lookahead = barmerge.lookahead_on)\n'
        'reso(_x, _use, _r) => _use ? nr(syminfo.tickerid, _r, _x) : _x\n'
        'x = reso(fast, true, "60") - reso(slow, true, "60")\n') + TRADE)
    assert _registrations(cpp) == ['0, "60", input_tf_, true, false',
                                   '1, "60", input_tf_, true, false']
    evaluators = _evaluators(cpp)
    assert "_sec0__ta_sma_" in evaluators[0] and "_sec1__ta_sma_" in evaluators[1]
    assert not any("_e[1]" in e for e in evaluators)


@pytest.mark.parametrize("payload, lowered", [
    ("_v", "_req_sec_0 = ((bar.high + bar.low) / 2.0);"),
    ("_v * 2", "_req_sec_0 = (((bar.high + bar.low) / 2.0) * 2);"),
])
def test_bare_reads_used_to_be_unknown_variables(payload, lowered):
    evaluators = _evaluators(transpile(PRELUDE + (
        f'h(_v) => request.security(syminfo.tickerid, "60", {payload})\n'
        'x = h(hl2)\n') + TRADE))
    assert evaluators == [lowered]


@pytest.mark.parametrize("definition, arguments, first, second", [
    pytest.param(
        'fetch(float expr) => request.security_lower_tf(syminfo.tickerid, "15", expr)',
        "", "close", "open", id="fixed-context"),
    pytest.param(
        'fetch(sym, tf, expr) => request.security_lower_tf(sym, tf, expression = expr)',
        'syminfo.tickerid, "15", ', "high - low", "close", id="passed-context"),
])
def test_lower_timeframe_arguments_match_each_inline_list(definition, arguments, first, second):
    cpp = transpile(PRELUDE + f"""\
{definition}
firstList = fetch({arguments}{first})
secondList = fetch({arguments}{second})
firstInline = request.security_lower_tf(syminfo.tickerid, "15", {first})
secondInline = request.security_lower_tf(syminfo.tickerid, "15", {second})
plot(array.size(firstList) + array.size(secondList))
plot(array.size(firstInline) + array.size(secondInline))
""")
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    pf_bar_t quarters[] = {
        {10, 12,  9, 11, 1, 1704067200000LL},
        {11, 15, 10, 13, 1, 1704068100000LL},
        {13, 14, 12, 12, 1, 1704069000000LL},
        {12, 17, 11, 16, 1, 1704069900000LL},
    };
    Bar hour{10, 17, 9, 16, 4, 1704067200000LL};
    const int status = strategy_set_aux_security_feed(&strategy, quarters, 4, "15");
    if (status != 0) {
        std::cerr << "NOT COMPARED: expected feed status 0, got " << status;
        return 1;
    }
    strategy.run(&hour, 1, "60", "60");
    if (!strategy.last_error().empty()) {
        std::cerr << "NOT COMPARED: expected a completed hour, got " << strategy.last_error();
        return 2;
    }
    auto print = [](const auto& values) {
        for (double value : values) std::cout << value << ' ';
        std::cout << '\n';
    };
    print(strategy.firstList);
    print(strategy.secondList);
    print(strategy.firstInline);
    print(strategy.secondInline);
}
"""
    output = run_emitted_tu(cpp, driver, opt="-O0", label="lower timeframe arguments")
    rows = [list(map(float, line.split())) for line in output.splitlines()]
    # Four quarters in the hour above, in order. The ranges are 12-9, 15-10, 14-12, 17-11.
    expected = {"close": [11, 13, 12, 16], "open": [10, 11, 13, 12], "high - low": [3, 5, 2, 6]}
    assert rows[2:] == [expected[first], expected[second]], (
        f"NOT COMPARED: expected inline lists {[expected[first], expected[second]]}, got {rows[2:]}")
    assert rows[:2] == rows[2:]


def test_argument_uses_the_requested_bar_index():
    value = "bar_index % 2 == 0 ? float(na) : close"
    cpp = transpile(PRELUDE + (
        'fetch(float expr) => request.security(syminfo.tickerid, "D", expr)\n'
        f'actual = fetch({value})\n'
        f'reference = request.security(syminfo.tickerid, "D", {value})\n'
        'plot(actual + reference)\n'))
    closes = oracle.CLOSES[:6]
    driver = oracle.per_bar_driver(("actual", "reference"), closes=closes, minutes=720)
    output = run_emitted_tu(cpp, driver, opt="-O0", label="daily bar index argument")
    rows = oracle.per_bar_rows(output, 2, bars=len(closes))
    # Two chart bars per day. The first daily close has index 0, the next has index 1.
    reference = oracle.column(rows, 1)
    expected = [float("nan"), closes[3]]
    assert reference[1:4:2] == pytest.approx(expected, nan_ok=True), (
        f"NOT COMPARED: expected the first two daily closes to give {expected}, got {reference[1:4:2]}")
    assert oracle.column(rows) == pytest.approx(reference, nan_ok=True)


@pytest.mark.parametrize("simple_first", [True, False], ids=["simple-first", "series-first"])
def test_series_argument_leaves_the_simple_request_unused(simple_first):
    simple = 'fetch(simple float expr) => request.security(syminfo.tickerid, "D", expr)\n'
    series = 'fetch(series float expr) => expr * 2.0\n'
    cpp = transpile(PRELUDE + (simple + series if simple_first else series + simple)
                    + 'actual = fetch(close)\nplot(actual)\n')
    # No call reaches the request, so it has no expression to evaluate.
    assert not _evaluators(cpp)
    output = run_emitted_tu(cpp, oracle.per_bar_driver(("actual",)), opt="-O0",
                            label="series overload beside a simple request")
    # Only the series definition takes close. It doubles every chart close.
    values = oracle.column(oracle.per_bar_rows(output, 1))
    assert sum(values) == 2 * sum(oracle.CLOSES)


def test_only_the_fixed_argument_selects_the_simple_request():
    cpp = transpile(PRELUDE + (
        'fetch(simple float expr) => request.security(syminfo.tickerid, "1", expr)\n'
        'fetch(series float expr) => expr * 2.0\n'
        'fixed = fetch(expr = 7.0)\nmoving = fetch(close)\nplot(fixed + moving)\n'))
    driver = oracle.per_bar_driver(("fixed", "moving"))
    output = run_emitted_tu(cpp, driver, opt="-O0", label="qualified request arguments")
    # The literal fits simple and stays 7. The close needs series and is doubled.
    assert oracle.per_bar_rows(output, 2) == [(7, 2 * close) for close in oracle.CLOSES]


@pytest.mark.parametrize("body", [
    # A user call: every earlier build refuses its history on the requested bars.
    'u() => ta.sma(close, 5)\n'
    'g(_e) => request.security(syminfo.tickerid, "D", _e[1])\nx = g(u())\n',
    # A var global.
    'var float lvl = 0.0\nlvl := close\n'
    'g(_e) => request.security(syminfo.tickerid, "D", _e[1])\nx = g(lvl)\n',
    # The helper declares the name the argument reads.
    'x0 = ta.sma(close, 3)\n'
    'g(_e) =>\n    x0 = 1.0\n    request.security(syminfo.tickerid, "D", _e[1]) + x0\n'
    'x = g(x0)\n',
    # History of a literal, na, or another history read does not compile.
    'g(_e) => request.security(syminfo.tickerid, "D", _e[1])\nx = g(1.5)\n',
    'g(_e) => request.security(syminfo.tickerid, "D", _e[1])\nx = g(na)\n',
    'g(_e) => request.security(syminfo.tickerid, "D", _e[1])\nx = g(close[1])\n',
    'prev = close[1]\n'
    'g(_e) => request.security(syminfo.tickerid, "D", _e[1])\nx = g(prev)\n',
    'g(_e) => request.security(syminfo.tickerid, "D", _e[1])\nx = g(ta.sma(close, 5)[1])\n',
    # A global holding a math call (one holding an operator expression is
    # put in: tests/test_security_global_history.py).
    'am = math.abs(close - open)\n'
    'g(_e) => request.security(syminfo.tickerid, "D", _e[1])\nx = g(am)\n',
    # A value doubling through twenty nested helpers.
    'g(_e) => request.security(syminfo.tickerid, "D", _e[1])\n'
    + "".join(f'h{i}(x) => {"g" if i == 1 else f"h{i - 1}"}(x + x)\n' for i in range(1, 21))
    + 'x = h20(close)\n',
])
def test_value_not_recomputed_keeps_its_lowering_and_warns(body):
    result = transpile_full(PRELUDE + body + TRADE)
    assert _evaluators(result["cpp"]) == ["_req_sec_0 = _e[1];"]
    assert "__pfctx" not in result["cpp"]
    assert any(d.message.endswith(UNBOUND) for d in result["diagnostics"])


@pytest.mark.parametrize("body", [
    's = close\n'
    'g(_e) => request.security(syminfo.tickerid, "D", _e[1])\nx = g(ta.sma(float(s), 3))\n',
    'src = ta.sma(close, 5)\n'
    'h(_v) => request.security(syminfo.tickerid, "60", _v)\nx = h(nz(src))\n',
])
def test_globals_in_value_arguments_use_requested_bars(body):
    evaluator, = _evaluators(transpile(PRELUDE + body + TRADE))
    assert "_sec0__ta_sma_" in evaluator and "bar.close" in evaluator


def test_disjoint_block_does_not_capture_a_payload_argument():
    cpp = transpile(PRELUDE + (
        'src = ta.sma(close, 3)\n'
        'f(p) =>\n    if close > open\n        src = high\n        log.info(str.tostring(src))\n'
        '    request.security(syminfo.tickerid, "D", p[1])\nx = f(src)\n') + TRADE)
    evaluator, = _evaluators(cpp)
    assert "_sec0__ta_sma_" in evaluator


def test_each_call_sites_length_under_differing_timeframes():
    # The analyzer's call-site clones for differing timeframes built every
    # clone from the first call's length.
    cpp = transpile(PRELUDE + (
        'f(tf, len) => request.security(syminfo.tickerid, tf, ta.sma(close, len))\n'
        'x = f("60", 3) + f("240", 6)\n') + TRADE)
    assert _registrations(cpp) == ['0, "60", input_tf_, false, false',
                                   '1, "240", input_tf_, false, false']
    assert re.search(r"_sec0__ta_sma_\w+\(3\)", cpp)
    assert re.search(r"_sec1__ta_sma_\w+\(6\)", cpp)


def test_one_value_at_every_call_keeps_the_analyzers_lowering():
    cpp = transpile(PRELUDE + (
        'f(len) => request.security(syminfo.tickerid, "D", ta.sma(close, len))\n'
        'x = f(10) + f(10)\n') + TRADE)
    assert "__pfctx" not in cpp
    assert _registrations(cpp) == ['0, "D", input_tf_, false, false']


def test_untitled_inputs_keep_their_declarations_keys():
    cpp = transpile(PRELUDE + (
        'f(len) => request.security(syminfo.tickerid, "60", ta.sma(close, len))\n'
        'lenA = f(input.int(3))\nlenB = f(input.int(6))\nx = lenA - lenB\n') + TRADE)
    assert re.search(r'_sec0__ta_sma_\w+ = pineforge::source::PineFixedSma\(get_input_int\("lenA", 3\)\)', cpp)
    assert re.search(r'_sec1__ta_sma_\w+ = pineforge::source::PineFixedSma\(get_input_int\("lenB", 6\)\)', cpp)


@pytest.mark.parametrize("body", [
    # A payload parameter's request, the Heikin-Ashi alias declared after it.
    'f(string sym, int len) => request.security(sym, "60", ta.sma(close, len))\n'
    'haSym = ticker.heikinashi(syminfo.tickerid)\nx = f(haSym, 3) + f(haSym, 6)\n',
    'f(string sym, float _e) => request.security(sym, "60", _e[1])\n'
    'haSym = ticker.heikinashi(syminfo.tickerid)\nx = f(haSym, close)\n',
    # A symbol resolved through helpers, the alias declared after them.
    'g(sym) => request.security(sym, "60", close)\nh(sym) => g(sym)\n'
    'haSym = ticker.heikinashi(syminfo.tickerid)\nx = h(haSym)\n',
])
def test_heikin_ashi_alias_declared_after_the_helper(body):
    registrations = _registrations(transpile(PRELUDE + body + TRADE))
    assert registrations and all(r.endswith(", true") for r in registrations)


@pytest.mark.parametrize("helper, request_name, body", [
    # A global under a builtin the builder renders on the chart's terms.
    ("h", "security", 'gs1 = ta.sma(close, 3)\n'
     'h(_v) => request.security(syminfo.tickerid, "60", nz(_v))\nx = h(gs1)\n'),
    # A tuple payload: a helper returning one does not compile.
    ("h", "security", 'h(_v) => request.security(syminfo.tickerid, "D", [_v, _v * 2])\n'
     '[p, q] = h(close)\nx = p - q\n'),
    # A caller's local holding an if expression.
    ("g", "security", 'g(_v) => request.security(syminfo.tickerid, "60", _v)\n'
     'h(x) =>\n    y = if x > 0\n        close\n    else\n        open\n    g(y)\n'
     'x = h(close - open)\n'),
    # A value that changes after its declaration cannot be substituted.
    ("pull", "security_lower_tf", 'var float level = 0.0\nlevel := close\n'
     'pull(float _v) => request.security_lower_tf(syminfo.tickerid, "15", _v)\n'
     'parts = pull(level)\nx = array.size(parts)\n'),
])
def test_unbound_request_argument_names_its_parameter_and_helper(helper, request_name, body):
    with pytest.raises(CompileError) as caught:
        transpile(PRELUDE + body + TRADE)
    # The helper declares _v. Only its argument is unavailable on the requested bars.
    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.code == "PF-E3112"
    assert f"parameter '_v' of '{helper}'" in diagnostic.message
    assert f"Write the expression directly in request.{request_name}" in diagnostic.message


def test_proven_overloaded_helper_carrying_a_context_resolves():
    cpp = transpile(PRELUDE + (
        'g(tf) => request.security(syminfo.tickerid, tf, close)\n'
        'h(string tf) => g(tf)\nh(string tf, float y) => y\nx = h("60")\n') + TRADE)
    # The string call selects the first overload and specializes its request to the literal timeframe.
    assert "pf_overload_h_1" in cpp
    assert 'register_security_eval(0, "60", input_tf_, false, false);' in cpp


@pytest.mark.parametrize("body, read", [
    # PineCoders' non-repainting helper, symbol and timeframe as parameters.
    ('f(_symbol, _res, _src) => request.security(_symbol, _res, _src[1], '
     'lookahead = barmerge.lookahead_on)\nx = f(syminfo.tickerid, "D", close)\n',
     "_sec0_hist_close[0]"),
    ('tfi = input.timeframe("60", "TF")\n'
     'f(string tf, float _e) => request.security(syminfo.tickerid, tf, _e[1])\n'
     'x = f(tfi, close)\n', "_sec0_hist_close[0]"),
    ('f(string sym, float _e) => request.security(sym, "60", _e)\n'
     'x = f(syminfo.tickerid, close)\n', "bar.close"),
])
def test_symbol_and_timeframe_parameters_beside_the_payload_compile(body, read):
    cpp = transpile(PRELUDE + body + TRADE)
    assert read in _evaluators(cpp)[0]
    compile_cpp(cpp, label="payload beside symbol/timeframe parameters")


@pytest.mark.parametrize("declare", ["src = close\n", "var float src = close\nsrc := open\n"])
def test_warning_names_a_global_of_the_parameters_name(declare):
    result = transpile_full(PRELUDE + declare + (
        'y = src[3]\n'
        'f(src) => request.security(syminfo.tickerid, "D", src[1])\n'
        'x = f(src) + y * 0\n') + TRADE)
    assert any(d.message.endswith("it reads the global 'src' instead")
               for d in result["diagnostics"])


def test_helper_copies_warn_once_under_the_helpers_name():
    result = transpile_full(PRELUDE + (
        'g(tf, _e) => request.security(syminfo.tickerid, tf, _e[1])\n'
        'h(tf, _e) => g(tf, _e)\nx = h("60", close[1]) + h("D", close[1])\n') + TRADE)
    warned = [d.message for d in result["diagnostics"] if d.message.endswith(UNBOUND)]
    assert len(warned) == 1 and "parameter of 'g'" in warned[0]


def test_proven_overloaded_payload_helper_resolves_its_length():
    cpp = transpile(PRELUDE + (
        'g(int n) => request.security(syminfo.tickerid, "D", ta.sma(close, n))\n'
        'g(float a, float b) => a * b\nx = g(5) + g(close, open)\n') + TRADE)
    # The integer call selects the length-bearing overload, so its literal length sizes the requested SMA.
    assert "pf_overload_g_1" in cpp
    assert "_sec0__ta_sma_" in cpp


def test_proven_overloaded_payload_value_rebinds_requested_history():
    body = (
        'g(float _e) => request.security(syminfo.tickerid, "D", _e[1])\n'
        'h(float x) => g(x)\nh(float x, float y) => x * y\nx = h(close)\n'
    )
    result = transpile_full(PRELUDE + body + TRADE)
    # The selected float overload passes close into the requested evaluator, which reads one requested bar of history.
    assert _evaluators(result["cpp"]) == [
        "_req_sec_0 = _sec0_hist_close[0]; if (is_complete) { _sec0_hist_close.push(bar.close); }"
    ]
    assert not any(d.message.endswith(UNBOUND) for d in result["diagnostics"])


def test_a_helper_nothing_reaches_does_not_warn():
    result = transpile_full(PRELUDE + (
        'g(float _e) => request.security(syminfo.tickerid, "60", _e[1])\n'
        'h(float y) => g(y)\nx = close\n') + TRADE)
    assert _registrations(result["cpp"]) == ['0, input_tf_, input_tf_, false, false']
    assert not any(d.message.endswith(UNBOUND) for d in result["diagnostics"])


@pytest.mark.parametrize("name, sample", [
    # The close exiting at 20:00 UTC on 2025-04-01. a/b: the 3- and 6-hour
    # SMA one requested bar back; c/d: the 4-hour SMA of 3 bars, and of 6,
    # not yet warm; e/o: the hourly close and open one requested bar back.
    # The call sites of each helper read different values.
    ("xa_payload_param", "1912.3533|1901.4283|1896.1633|na|1907.5|1914.56"),
    # p/q: the hourly hl2 and open; u/w: the 4-hour SMA of the high minus the
    # high over 3 bars, and of the low over 6, not yet warm.
    ("xa_payload_bare", "1906.25|1907.49|-9.35|na"),
])
def test_payload_parameters_replay_tradingview_tape(tmp_path_factory, name, sample):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp(name)
    exits = replay(engine, base, {"probe": Build(source(name, XSYM_TV))})
    tape = tape_exits(name, XSYM_TV)
    assert len(tape) == 265
    assert tape[1743537600000] == sample
    missed = mismatches(tape, exits["probe"])
    assert not missed, "\n".join(missed[:10])
    print(f"{name}: {len(tape)} of {len(tape)} exit Signals equal TradingView's")
