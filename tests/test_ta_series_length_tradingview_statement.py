"""A series TA length is read on every call where TradingView compiles it, and refused in plain words where it does not.

PineForge sizes a ta.* indicator buffer from a length that is constant or
derived from an input. A series length (a loop counter, a value computed per
bar) goes to the function's engine series class on every call: the first test
below runs such a ta.sma and reads each bar's mean. The other functions and
the places a call can stand in (a request.security, a function that receives
the length, a script-level var, a loop) are in
tests/test_ta_series_length_classes.py, tests/test_ta_series_sma_binding.py,
tests/test_codegen_ta_stable_var_literal.py and
tests/test_codegen_ta_dynamic_length.py.
When the analyzer cannot tell whether a length varies and the generator
cannot use it, the refusal names the class and makes no claim about TradingView.
"""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu

PLAIN_CODE = "PF-E5009"
HINT = "Use a literal, an input.*() value, or arithmetic over those for TA lengths."
REASON = (
    "it is neither a compile-time constant nor derived from an input, so "
    "PineForge cannot size the indicator buffer."
)


def _bar_source(call: str) -> str:
    return (
        '//@version=6\nstrategy("Series length")\n'
        'n = bar_index % 7 + 1\n'
        f'float out = {call}\n'
        'plot(out)\n'
    )


def _refusal(source: str):
    with pytest.raises(CompileError) as caught:
        transpile(source)
    assert len(caught.value.diagnostics) == 1
    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.hint == HINT
    return diagnostic


def _per_bar(cpp: str, members, label: str):
    return oracle.per_bar_rows(
        run_emitted_tu(cpp, oracle.per_bar_driver(members), opt="-O0", label=label),
        len(members))


# ``n = bar_index % 7 + 1`` is 1 .. 7, 1 .. 7, 1 .. 4 over the eighteen bars
# of tests/_series_sma_oracle.py. Bar b has b + 1 closes, never fewer than n,
# so no bar is na. A row is (n, the sum of the last n closes): the first seven
# windows start at bar 0, the next seven at bar 7 and the last four at bar 14.
CHART_WINDOWS = (
    (1, 10), (2, 22), (3, 33), (4, 48), (5, 62), (6, 80), (7, 93),
    (1, 17), (2, 37), (3, 53), (4, 75), (5, 94), (6, 119), (7, 140),
    (1, 24), (2, 52), (3, 75), (4, 102),
)


def test_a_chart_series_sma_length_averages_each_bars_own_window():
    # The script bytes of the former refusal case, unchanged.
    source = _bar_source("ta.sma(close, n)")
    # The table first, against constant-length calls on the same bars.
    reference = _per_bar(
        transpile(oracle.EVERY_BAR_REFERENCE), oracle.EVERY_BAR_MEMBERS,
        "constant_length_reference")
    oracle.assert_per_bar(
        oracle.scheduled(reference, CHART_WINDOWS), CHART_WINDOWS,
        "ta.sma(close, <constant n>)")
    observed = _per_bar(transpile(source), ("out",), "chart_series_sma")
    oracle.assert_per_bar(
        oracle.column(observed), CHART_WINDOWS, "ta.sma(close, n)")


@pytest.mark.parametrize("function, class_name", [
    ("ta.ema", "ta::EMA"),
    ("ta.rsi", "ta::RSI"),
], ids=["ema", "rsi"])
def test_a_function_without_a_recorded_result_keeps_the_plain_wording(
        function, class_name):
    # The analyzer has no qualifier for strategy.equity. The generator still
    # cannot size a buffer from it.
    argument = "int(strategy.equity)"
    diagnostic = _refusal(_bar_source(f"{function}(close, {argument})"))
    assert diagnostic.code == PLAIN_CODE
    assert diagnostic.message == (
        f"Unsupported TA constructor length '{argument}' for {class_name}: {REASON}")
    assert "TradingView accepts" not in diagnostic.message
