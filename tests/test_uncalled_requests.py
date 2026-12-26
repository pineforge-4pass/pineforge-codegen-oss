"""A request needs data only where a trade reads its value.

A function or a method that the script never calls reads nothing, so a request
in it never stops the script. The call still has to be valid Pine.
"""

import math

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import CompileError, Level
from tests._compile import compile_cpp
from tests._e2e import build_strategy_library, chart_feed_head, skip_unless_e2e_env
from tests._requests import run, same


HEAD = '//@version=6\nstrategy("Uncalled requests")\n'
PLOT = 'plot(close)\n'
LIVE = (
    'value = request.security(syminfo.tickerid, "60", close)\n'
    'if value > close\n    strategy.entry("L", strategy.long)\n'
)
ECONOMIC = 'request.economic("US", "GDP")'
QUANDL = 'request.quandl("FRED/GDP", barmerge.gaps_off, 0)'
# TradingView runs each source as if the uncalled definition were absent.
CASES = {
    "economic": ECONOMIC,
    "quandl": QUANDL,
    "seed": 'request.seed("source", "symbol", close)',
    "security_lower_tf": 'request.security_lower_tf(syminfo.tickerid, "15", str.tostring(close))',
}


def _notes(result) -> list[tuple]:
    """The notes that a request gives na, with their places."""
    return [(d.level, d.location.file, d.location.line) for d in result["diagnostics"]
            if d.code == "PF-W1532"]


@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("body", [PLOT, LIVE], ids=["alone", "beside-security"])
def test_uncalled_request_is_only_noted(name, body):
    result = transpile_full(HEAD + f"unused() => {CASES[name]}\n" + body, filename="unused.pine")
    # The chart's own symbol has bars, so nothing is missing for the texts of them.
    noted = [] if name == "security_lower_tf" else [(Level.NOTE, "unused.pine", 3)]
    assert _notes(result) == noted


def test_each_request_is_noted_at_its_own_line_even_in_a_shared_helper():
    source = (
        "readBoth() =>\n"
        f"    first = {QUANDL}\n"
        f"    second = {ECONOMIC}\n"
        "    first + second\n"
        "left() => readBoth()\n"
        "right() => readBoth()\n"
        "both() => left() + right()\n"
    )
    result = transpile_full(HEAD + source + LIVE)
    # Both written requests have no data, regardless of the number of callers.
    assert sorted(line for _, _, line in _notes(result)) == [4, 5]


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


def test_a_parameter_is_not_held_to_the_kind_of_the_built_in_with_its_name():
    result = transpile_full(HEAD + 'unused(close) => request.economic(close, "GDP")\n' + PLOT)
    assert [line for _, _, line in _notes(result)] == [3]


def test_invalid_call_in_an_uncalled_caller_is_not_hidden():
    with pytest.raises(CompileError) as caught:
        transpile(HEAD + f"a() => {QUANDL}\nb() => a() + request.foo(1)\n" + PLOT)
    assert any(d.code == "PF-E1047" and d.location.line == 4 for d in caught.value.diagnostics)


def test_a_method_that_no_line_calls_refuses_nothing():
    # A request that ran would need the object of the hour before.
    cpp = transpile(
        HEAD + "type T\n    float v\nT last = T.new(close)\n"
        'method never(float this) => this + request.security(syminfo.tickerid, "60", (last[1]).v)\n'
        + LIVE)
    compile_cpp(cpp, label="request in an uncalled method")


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
    values = trace(name, f"unused() => {CASES[name]}")
    assert values.keys() == reference.keys()
    for time, expected in reference.items():
        assert same(values[time], expected), (time, values[time], expected)
