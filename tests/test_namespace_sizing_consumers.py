"""Sizing constants keep their Pine values through live emitted consumers."""

import re

import pytest

from pineforge_codegen import signatures as sigs, transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.codegen.helpers import CPP_TEMPORARY_NAMES
from pineforge_codegen.errors import CompileError, Level
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.symbols import PineType, TypeSpec


# Each constant's own text, as TradingView names it in the refusal of another
# text: Possible values: ["fixed", "cash_per_order", "percent_of_equity"].
SIZING_TEXTS = {
    "fixed": "fixed", "cash": "cash_per_order", "percent_of_equity": "percent_of_equity",
}
SIZING_MEMBERS = tuple(SIZING_TEXTS)
HEADER = '//@version=6\nstrategy("Sizing consumers")\n'


def _source_body(cpp):
    match = re.search(
        r"void on_source_bar\([^)]*\) override \{(.*?)\n    \}",
        cpp, re.DOTALL,
    )
    assert match is not None
    return match.group(1)


def _engine_call(argument):
    return (
        "tf_change(_pf_period_from(_pf_period_1, current_bar_.timestamp), "
        f"current_bar_.timestamp, {argument}, syminfo_.timezone, syminfo_.session)"
    )


def _live_timeframe_source(member, function, form):
    argument = f"strategy.{member}"
    declarations = ""
    supplied = f"timeframe = {argument}" if form == "named" else argument
    call = f"timeframe.{function}({supplied})"
    if form in ("helper", "named-helper"):
        supplied = "timeframe = frameArg" if form == "named-helper" else "frameArg"
        declarations = f"withFrame(frameArg) => timeframe.{function}({supplied})\n"
        call = f"withFrame({argument})"
    elif form == "alias":
        declarations = f"frameMode = {argument}\n"
        call = f"timeframe.{function}(frameMode)"
    elif form == "return":
        declarations = f"chosenFrame() => {argument}\n"
        call = f"timeframe.{function}(chosenFrame())"
    value = f"{call} ? 1 : 0" if function == "change" else call
    return (
        HEADER + declarations + f"sampleValue = {value}\n"
        "if sampleValue > 0\n"
        '    strategy.entry("L", strategy.long)\n'
    )


@pytest.mark.parametrize("member", SIZING_MEMBERS)
@pytest.mark.parametrize("function", ("change", "in_seconds"))
@pytest.mark.parametrize(
    "form", ("direct", "named", "helper", "named-helper", "alias", "return"),
)
def test_sizing_timeframe_arguments_reach_live_string_lowering(member, function, form):
    source = _live_timeframe_source(member, function, form)
    if form != "return":
        # expectation corrected: C++ that hands the text to the engine -> a refusal that names the
        # text, because no run can use it. TradingView stops at a text that is no timeframe:
        # "Cannot parse resolution 'fixed'. - Invalid format".
        with pytest.raises(CompileError) as refused:
            transpile(source)
        error, = [d for d in refused.value.diagnostics if d.level is Level.ERROR]
        # expectation corrected for in_seconds: PF-E1099 -> PF-E1100, because TradingView has
        # other words there.
        text = SIZING_TEXTS[member]
        assert (error.code, error.message) == (
            ("PF-E1100", f"Invalid value of the 'period' argument ('{text}') in the "
                         "'timeframe.in_seconds()' function.") if function == "in_seconds" else
            ("PF-E1099", f"Cannot parse resolution '{text}'. - Invalid format"))
        return
    # What a function gives is looked at on the bar: there the run stops with the same words.
    cpp = transpile(source)
    body = _source_body(cpp)
    assert re.search(r"\bsampleValue\s*=", body)
    assert re.search(r"if \([^;]*\bsampleValue\b", body)
    assert 'strategy_entry(std::string("L"), true' in body
    literal = f'std::string("{SIZING_TEXTS[member]}")'
    assert re.search(r"\bstd::string chosenFrame\(", cpp)
    assert f"return {literal};" in cpp
    if function == "in_seconds":
        # expectation corrected: the engine's tf_to_seconds() behind a test for an empty text ->
        # a function of the program that does both and has TradingView's words for the stop.
        assert "::_pf_timeframe_seconds(chosenFrame(), script_tf_)" in body
    else:
        assert "const std::string _pf_timeframe_arg = (chosenFrame());" in body
        assert _engine_call("(_pf_timeframe_arg.empty() ? script_tf_ : _pf_timeframe_arg)") in body
    assert not re.search(r"\(\s*(?:[+-]?\d+(?:\.\d*)?|true|false)\s*\)\.empty\(", cpp)


@pytest.mark.parametrize("member", SIZING_MEMBERS)
@pytest.mark.parametrize("consumer", ("concat", "equality", "selection", "collection"))
def test_sizing_strings_keep_their_type_in_other_live_consumers(member, consumer):
    if consumer == "concat":
        declaration = f'sampleName = "Sizing: " + strategy.{member}\n'
    elif consumer == "equality":
        declaration = (
            f'rightMode = input.string("{SIZING_TEXTS[member]}")\n'
            f'sampleName = strategy.{member} == rightMode ? "equal" : "different"\n'
        )
    elif consumer == "selection":
        declaration = (
            "chooseMode = input.bool(true)\n"
            f'sampleName = chooseMode ? strategy.{member} : "other"\n'
        )
    else:
        declaration = (
            f'modes = array.from(strategy.{member}, "other")\n'
            "sampleName = array.get(modes, input.int(0))\n"
        )
    cpp = transpile(
        HEADER + declaration + "if barstate.islast\n"
        "    strategy.entry(sampleName, strategy.long)\n"
    )
    body = _source_body(cpp)
    assert f'std::string("{SIZING_TEXTS[member]}")' in body
    assert "strategy_entry(sampleName, true" in body
    assert re.search(r"\bstd::string sampleName\b", cpp)
    if consumer == "collection":
        assert "std::vector<std::string>" in cpp


# TradingView's entry has no argument qty_type. A risk rule's type is the kind
# a script hands to the host: only one of the three makes the limit a percent.
@pytest.mark.parametrize("member,percent",
                         (("fixed", "false"), ("percent_of_equity", "true"), ("cash", "false")))
def test_host_qty_boundary_preserves_codes_without_changing_pine_values(member, percent):
    cpp = transpile(
        HEADER + f"modeName = strategy.{member}\n"
        f"strategy.risk.max_drawdown(10, strategy.{member})\n"
        "strategy.entry(modeName, strategy.long)\n"
    )
    body = _source_body(cpp)
    assert f'modeName = std::string("{SIZING_TEXTS[member]}");' in body
    assert f"set_pine_risk_max_drawdown((double)(10), {percent});" in body
    assert sigs.get_variable_type("strategy", member) == PineType.STRING
    assert sigs.STRATEGY_VARIABLES[f"strategy.{member}"] == PineType.STRING
    assert sigs.get_variable_type_spec("strategy", member) == TypeSpec.primitive("string")


def test_computed_sizing_strings_convert_once_at_numeric_host_boundaries():
    source = (
        HEADER + "chooseMode = input.bool(true)\n"
        "chosenMode() => chooseMode ? strategy.cash : strategy.percent_of_equity\n"
        "strategy.risk.max_drawdown(10, chosenMode())\n"
        'strategy.entry("L", strategy.long)\n'
    )
    body = _source_body(transpile(source))
    assert body.count("const std::string _pf_word = (chosenMode());") == 1
    assert '_pf_word == std::string("cash_per_order")' in body
    assert '_pf_word == std::string("percent_of_equity")' in body
    assert "strategy_entry(" in body
    assert "set_pine_risk_max_drawdown(" in body


@pytest.mark.parametrize("namespace,member", (
    ("strategy", "long"), ("strategy", "short"),
    ("strategy.commission", "percent"),
    ("strategy.commission", "cash_per_contract"),
    ("strategy.commission", "cash_per_order"),
    ("strategy.oca", "none"), ("strategy.oca", "cancel"), ("strategy.oca", "reduce"),
    *(("display", member) for member in (
        "all", "none", "pane", "data_window", "status_line", "price_scale",
    )),
))
def test_legacy_constant_storage_is_not_a_semantic_operator_proof(namespace, member):
    assert sigs.get_variable_type(namespace, member) != PineType.UNKNOWN
    assert sigs.get_variable_type_spec(namespace, member) is None


@pytest.mark.parametrize("version", (5, 6))
def test_authored_namespace_receiver_keeps_its_field_type(version):
    if version == 5:
        libraries = {"pftest/SizingReceiver/1": (
            '//@version=5\nlibrary("SizingReceiver")\n'
            "export type Mode\n    int cash\n"
            "export readMode(Mode strategy) => strategy.cash\n"
        )}
        source = (
            HEADER + "import pftest/SizingReceiver/1 as L\n"
            "sampleValue = L.readMode(L.Mode.new(3))\n"
            'sizingText = "Sizing: " + strategy.cash\n'
            "if sampleValue > 0\n"
            '    strategy.entry("L", strategy.long)\n'
        )
        cpp = transpile(source, libraries=libraries)
    else:
        cpp = transpile(
            f'//@version={version}\nstrategy("Sizing receiver")\n'
            "type Mode\n    int cash\n"
            "readMode(Mode strategy) => strategy.cash\n"
            "sampleValue = readMode(Mode.new(3))\n"
            'sizingText = "Sizing: " + strategy.cash\n'
            "if sampleValue > 0\n"
            '    strategy.entry("L", strategy.long)\n'
        )
    body = _source_body(cpp)
    assert ".cash" in cpp
    assert re.search(r"sizingText\s*=.*cash", body)
    assert "strategy_entry(" in body


def test_computed_qty_type_temporary_is_reserved():
    source = (
        HEADER +
        'qtyMode = input.string("cash", options = ["cash", "percent_of_equity"])\n'
        "strategy.risk.max_drawdown(10, qtyMode)\n"
    )
    cpp = transpile(source)
    for name in ("_pf_word", "_pf_unit"):
        assert name in cpp
        assert name in CPP_TEMPORARY_NAMES


def test_ordinary_live_numeric_control_keeps_its_operands():
    body = _source_body(transpile(
        HEADER + "sampleValue = close + open\n"
        "if sampleValue > 0\n"
        '    strategy.entry("L", strategy.long)\n'
    ))
    assert "(current_bar_.close + current_bar_.open)" in body
    assert "sampleValue" in body
    assert "strategy_entry(" in body


@pytest.mark.parametrize("function", ("change", "in_seconds"))
def test_open_numeric_domain_is_not_reported_as_a_guessed_float(function):
    source = HEADER + f"value = timeframe.{function}(math.round(close))\n"
    ast = Parser(Lexer(source).tokenize(), source=source).parse()
    with pytest.raises(CompileError) as refused:
        Analyzer(ast).analyze()
    diagnostic, = refused.value.diagnostics
    assert diagnostic.code == "PF-E2095"
    assert diagnostic.args["argument_type"] == "number"
    assert str(TypeSpec.primitive("number")) == "number"
