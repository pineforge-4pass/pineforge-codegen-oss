"""A request needs data only if the script can reach its function."""

import math

import pytest

from pineforge_codegen import render_diagnostic, transpile, transpile_full
from pineforge_codegen.errors import CompileError, Level
from tests._e2e import build_strategy_library, chart_feed_head, skip_unless_e2e_env
from tests._requests import run, same


HEAD = '//@version=6\nstrategy("Uncalled requests")\n'
PLOT = 'plot(close)\n'
LIVE = (
    'value = request.security(syminfo.tickerid, "60", close)\n'
    'if value > close\n    strategy.entry("L", strategy.long)\n'
)
QUANDL = 'request.quandl("FRED/GDP", barmerge.gaps_off, 0)'
TEXT = 'request.security_lower_tf(syminfo.tickerid, "15", str.tostring(close))'
OTHER = TEXT.replace("syminfo.tickerid", '"OTHER:SYMBOL"')
# TradingView runs each source as if the uncalled definition were absent.
CASES = {
    "economic": ('request.economic("US", "GDP")', "PF-E1047"),
    "quandl": (QUANDL, "PF-E1026"),
    "seed": ('request.seed("source", "symbol", close)', "PF-E1027"),
    "security_lower_tf": (TEXT, "PF-E2037"),
}


@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("body", [PLOT, LIVE], ids=["alone", "beside-security"])
def test_uncalled_request_leaves_only_a_located_warning(name, body):
    call, code = CASES[name]
    result = transpile_full(HEAD + f"unused() => {call}\n" + body, filename="unused.pine")
    reference = transpile_full(HEAD + "\n" + body, filename="unused.pine")
    for key in ("cpp", "requests", "inputs"):
        assert result[key] == reference[key]
    [warning] = [d for d in result["diagnostics"] if d.code == "PF-W1556"]
    assert warning.level == Level.WARNING
    assert (warning.location.file, warning.location.line) == ("unused.pine", 3)
    assert warning.args["function"] == "unused"
    # The reason comes from the same diagnostic as a call that runs.
    args = {"element_label": "string"} if code == "PF-E2037" else {"full": f"request.{name}"}
    message, hint = render_diagnostic(code, args)
    assert message in warning.args["reason"]
    if hint:
        assert hint in warning.args["reason"]


@pytest.mark.parametrize("call", [QUANDL, TEXT], ids=["external", "text"])
def test_omit_the_uncalled_chain_but_keep_an_independent_helper(call):
    keep = ('ordinary() => request.security(syminfo.tickerid, "60", close)\n'
            'value = ordinary()\n')
    chain = f'a() => {call}\nb() => a()\n'
    expected = transpile(HEAD + keep + "\n\n" + PLOT)
    assert "ordinary" in expected
    assert transpile(HEAD + keep + chain + PLOT) == expected


def test_each_request_warns_at_its_own_line_even_in_a_shared_helper():
    source = (
        "readBoth() =>\n"
        f"    first = {QUANDL}\n"
        f"    labels = {TEXT}\n"
        "    first + array.size(labels)\n"
        "left() => readBoth()\n"
        "right() => readBoth()\n"
        "both() => left() + right()\n"
    )
    result = transpile_full(HEAD + source + LIVE)
    assert result["cpp"] == transpile(HEAD + "\n" * source.count("\n") + LIVE)
    # Both written requests would fail, regardless of the number of callers.
    assert sorted((d.location.line, d.args["function"]) for d in result["diagnostics"]
                  if d.code == "PF-W1556") == [(4, "readBoth"), (5, "readBoth")]


def test_a_request_of_another_symbol_is_left_out_as_well():
    result = transpile_full(HEAD + f"unused() => {OTHER}\n" + PLOT)
    assert result["cpp"] == transpile(HEAD + "\n" + PLOT)
    assert [d.location.line for d in result["diagnostics"] if d.code == "PF-W1556"] == [3]


@pytest.mark.parametrize("calls", [
    f"a() => {OTHER}\nx = a()\n",
    # The outer request reads no data, so its expression is never emitted.
    f'a() => {TEXT}\nx = request.security("OTHER:SYMBOL", "60", array.size(a()))\n',
], ids=["another-symbol", "inside-another-request"])
def test_a_called_function_keeps_its_error_when_no_data_is_read(calls):
    with pytest.raises(CompileError) as caught:
        transpile(HEAD + calls + PLOT)
    assert any(d.code == "PF-E2037" and d.location.line == 3 for d in caught.value.diagnostics)


@pytest.mark.parametrize("name", CASES)
def test_called_chain_keeps_the_error_at_the_request(name):
    call, code = CASES[name]
    with pytest.raises(CompileError) as caught:
        transpile(HEAD + f'a() => {call}\nb() => a()\nx = b()\n' + PLOT)
    assert any(d.code == code and d.location.line == 3 for d in caught.value.diagnostics)


@pytest.mark.parametrize("call", [
    "request.foo(1)",
    "request.quandl(nonsense = 1)",
    'request.quandl("code", barmerge.gaps_off, "first")',
    'request.economic(1, "GDP")',
    'request.seed("source", 1, close)',
    'request.security_lower_tf(syminfo.tickerid, "15", "text", nonsense = true)',
])
def test_uncalled_request_must_still_be_valid_pine(call):
    with pytest.raises(CompileError) as caught:
        transpile(HEAD + f"unused() => {call}\n" + PLOT)
    assert any(d.level == Level.ERROR and d.location.line == 3 for d in caught.value.diagnostics)


def test_invalid_call_in_an_uncalled_caller_is_not_hidden():
    with pytest.raises(CompileError) as caught:
        transpile(HEAD + f"a() => {QUANDL}\nb() => a() + request.foo(1)\n" + PLOT)
    assert any(d.code == "PF-E1047" and d.location.line == 4 for d in caught.value.diagnostics)


@pytest.mark.parametrize("caller", ["", "v = close.readData()\n"], ids=["uncalled", "called"])
@pytest.mark.parametrize("call", [QUANDL, TEXT], ids=["external", "text"])
@pytest.mark.parametrize("indirect", [False, True], ids=["direct", "through-helper"])
def test_a_method_is_a_root_even_without_a_call(call, caller, indirect):
    helper = f"readIt() => {call}\n" if indirect else ""
    body = "readIt()" if indirect else call
    if call == TEXT:
        body = f"array.size({body})"
    with pytest.raises(CompileError) as caught:
        transpile(HEAD + helper + f"method readData(float x) => x + {body}\n" + caller + PLOT)
    code = "PF-E2037" if call == TEXT else "PF-E1026"
    assert any(d.code == code and d.location.line == 3 for d in caught.value.diagnostics)


@pytest.fixture(scope="module")
def live_reference(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("uncalled")
    feed = chart_feed_head(engine, base, 120)

    def trace(name, definition):
        work = base / name
        work.mkdir()
        source = "// @pf-trace pf_value=value\n" + HEAD + definition + "\n" + LIVE
        (work / "strategy.pine").write_text(source, encoding="utf-8")
        build_strategy_library(transpile(source), work)
        result = run(engine, work, feed, None)
        assert result.ok, result.error
        assert len(result.trace) == 120
        return {t: row["pf_value"] for t, row in result.trace.items()}

    reference = trace("reference", "")
    assert len({v for v in reference.values() if math.isfinite(v)}) > 1
    return trace, reference


@pytest.mark.parametrize("name", CASES)
def test_live_security_values_match_the_script_without_the_function(name, live_reference):
    trace, reference = live_reference
    values = trace(name, f"unused() => {CASES[name][0]}")
    assert values.keys() == reference.keys()
    for time, expected in reference.items():
        assert same(values[time], expected), (time, values[time], expected)
