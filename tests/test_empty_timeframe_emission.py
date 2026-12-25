"""Timeframe argument typing and selection, with opt-in full-TU checks."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.diagnostic_codes import render_diagnostic
from pineforge_codegen.errors import CompileError, Level, Phase
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser


def engine_call(function, argument):
    if function == "change":
        return (
            "tf_change(_pf_period_from(_pf_period_1, current_bar_.timestamp), "
            "current_bar_.timestamp, "
            + argument + ", syminfo_.timezone, syminfo_.session)"
        )
    return "tf_to_seconds(" + argument + ")"


def selected_call(function, lowered):
    """The C++ of a call with a text that only the run knows."""
    # expectation corrected for in_seconds: tf_to_seconds() behind a test for an empty text -> a
    # function of the program that does both, because a text that is no timeframe stops the run
    # there in words of its own, as on TradingView (tests/test_timeframe_string_tu.py).
    if function == "in_seconds":
        return "::_pf_timeframe_seconds(" + lowered + ", script_tf_)"
    return (
        "((" + lowered + ").empty() ? "
        + engine_call(function, "script_tf_") + " : "
        + engine_call(function, lowered) + ")"
    )


@pytest.mark.parametrize("function", ["change", "in_seconds"])
@pytest.mark.parametrize("argument,lowered", [
    ('""', 'std::string("")'),
    ('"240"', 'std::string("240")'),
    ("frameChoice", "frameChoice"),
])
def test_empty_plain_argument_selects_chart_and_nonempty_selects_argument(function, argument, lowered):
    cpp = transpile(
        '//@version=6\nstrategy("Chart timeframe selection")\n'
        'frameChoice = input.timeframe("")\n'
        f"value = timeframe.{function}({argument})\n"
    )
    expected = selected_call(function, lowered)
    if (function, argument) == ("in_seconds", '"240"'):
        # A written timeframe is one in every run.
        expected = (
            "((" + lowered + ").empty() ? "
            + engine_call(function, "script_tf_") + " : "
            + engine_call(function, lowered) + ")"
        )
    assert expected in cpp


@pytest.mark.parametrize("function", ["change", "in_seconds"])
def test_call_argument_is_evaluated_once_before_chart_selection(function):
    cpp = transpile(
        '//@version=6\nstrategy("Chart timeframe selection")\n'
        'frameChoice = input.timeframe("")\n'
        'chosenFrame() => frameChoice\n'
        f"value = timeframe.{function}(chosenFrame())\n"
    )
    if function == "in_seconds":
        assert cpp.count(selected_call(function, "chosenFrame()")) == 1
        return
    assert "const std::string _pf_timeframe_arg = " in cpp
    selected = "(_pf_timeframe_arg.empty() ? script_tf_ : _pf_timeframe_arg)"
    assert engine_call(function, selected) in cpp
    assert cpp.count("const std::string _pf_timeframe_arg = (chosenFrame());") == 1


@pytest.mark.parametrize("function", ["change", "in_seconds"])
@pytest.mark.parametrize("named", [False, True], ids=["positional", "named"])
def test_na_argument_uses_string_missing_value_before_chart_selection(function, named):
    argument = "timeframe = na" if named else "na"
    cpp = transpile(
        '//@version=6\nstrategy("Missing timeframe")\n'
        f"value = timeframe.{function}({argument})\n"
    )
    assert selected_call(function, "na<std::string>()") in cpp
    assert "(na<double>()).empty()" not in cpp


@pytest.mark.parametrize("function", ["change", "in_seconds"])
@pytest.mark.parametrize("parameter", ["frameArg", "string frameArg"])
def test_helper_string_parameter_keeps_chart_selection(function, parameter):
    cpp = transpile(
        '//@version=6\nstrategy("Helper timeframe")\n'
        f"withFrame({parameter}) => timeframe.{function}(frameArg)\n"
        'value = withFrame("")\n'
    )
    assert selected_call(function, "frameArg") in cpp


@pytest.mark.parametrize("function", ["change", "in_seconds"])
@pytest.mark.parametrize("named", [False, True], ids=["positional", "named"])
@pytest.mark.parametrize("argument,pine_type", [
    ("0", "int"),
    ("17", "int"),
    ("-3", "int"),
    ("0.0", "float"),
    ("1.25", "float"),
    ("-2.5", "float"),
])
def test_numeric_timeframe_is_refused_during_analysis(function, named, argument, pine_type):
    supplied = f"timeframe = {argument}" if named else argument
    source = (
        '//@version=6\nstrategy("Numeric timeframe")\n'
        f"value = timeframe.{function}({supplied})\n"
    )
    ast = Parser(Lexer(source).tokenize(), source=source).parse()
    with pytest.raises(CompileError) as refused:
        Analyzer(ast).analyze()
    diagnostic, = refused.value.diagnostics
    assert diagnostic.level == Level.ERROR
    assert diagnostic.phase == Phase.ANALYZER
    assert diagnostic.code == "PF-E2095"
    assert diagnostic.args == {
        "function_name": f"timeframe.{function}",
        "name": "timeframe",
        "argument_type": pine_type,
        "parameter_type": "string",
    }
    assert diagnostic.message == (
        f"Cannot call 'timeframe.{function}' with an argument of type {pine_type} "
        "for string parameter 'timeframe'."
    )
    assert diagnostic.hint is None
    assert render_diagnostic(diagnostic.code, diagnostic.args) == (
        diagnostic.message, diagnostic.hint,
    )
    assert diagnostic.location.line == 3
    assert diagnostic.location.col == source.splitlines()[2].index(argument) + 1


@pytest.mark.parametrize("function", ["change", "in_seconds"])
@pytest.mark.parametrize("named", [False, True], ids=["positional", "named"])
@pytest.mark.parametrize("optimization", ["-O0", "-O2"])
def test_na_timeframe_full_translation_unit_compiles(function, named, optimization):
    from tests._compile import run_emitted_tu

    argument = "timeframe = na" if named else "na"
    cpp = transpile(
        '//@version=6\nstrategy("Missing timeframe compilation")\n'
        f"value = timeframe.{function}({argument})\n"
    )
    driver = r'''
#include <iostream>
#include <vector>
int main() {
    std::vector<pineforge::Bar> bars(4);
    for (std::size_t i = 0; i < bars.size(); ++i) {
        bars[i].open = bars[i].high = bars[i].low = bars[i].close = 100.0 + i;
        bars[i].volume = 1.0;
        bars[i].timestamp = 1704067200000LL + static_cast<long long>(i) * 3600000LL;
    }
    GeneratedStrategy strategy;
    strategy.run(bars.data(), bars.size(), "60", "60");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 1;
    }
    std::cout << "executed " << static_cast<double>(strategy.value) << "\n";
}
'''
    output = run_emitted_tu(
        cpp, driver, opt=optimization,
        label=f"timeframe.{function}({argument})",
    )
    # This row proves a real optimized build and execution. It records the
    # observed value without settling the separate TradingView na-value check.
    marker, observed = output.strip().split()
    assert marker == "executed"
    float(observed)
    print(f"timeframe.{function}({argument}) {optimization}: {output.strip()}")
