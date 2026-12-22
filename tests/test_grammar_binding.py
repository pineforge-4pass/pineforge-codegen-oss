"""Module entry, grammar handoff and binding in the defining library."""

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen import CodeGen
from pineforge_codegen.errors import CompileError
from pineforge_codegen.finite_ta_length import _all_bound_names
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.library_inline import inline_libraries
from pineforge_codegen.library_modules import parse_library_module
from pineforge_codegen.parser import Parser


PATH = "example/Rules/1"
CALLER = f'//@version=6\nstrategy("T")\nimport {PATH} as R\n'


def _library(version, body):
    return f'//@version={version}\nlibrary("Rules")\n{body}\n'


def _cpp(version, body, use):
    return transpile(CALLER + use + "\n", libraries={PATH: _library(version, body)})


def _body(cpp):
    """Compare the inlined function body only, excluding the caller and wrapper."""
    signature = re.search(r"\bRules_v1__f(?:_cs\d+)?\([^)]*\) \{", cpp)
    assert signature, "NOT COMPARED: expected Rules_v1__f, found no definition"
    return cpp[signature.end():].split("\n    }", 1)[0]


def _error(compile_source):
    with pytest.raises(CompileError) as caught:
        compile_source()
    diagnostic, = caught.value.diagnostics
    return diagnostic


def test_script_admission_precedes_body():
    """V5 when=true and its omission: compare the entire refusal, no emission."""
    def refusal(argument):
        source = ('//@version=5\nstrategy("T")\n'
                  f'strategy.entry("L", strategy.long{argument})\n')
        return _error(lambda: transpile(source))

    bare = refusal("")
    # TradingView's "To Pine Script version 6", Introduction: a v5
    # script needs conversion before the v6 keyword rules apply.
    assert bare.code == "PF-E2102"
    assert refusal(", when = true") == bare


def test_library_admission_precedes_body():
    """A support boundary precedes syntax; compare diagnostics, no emission."""
    def refusal(body):
        return _error(lambda: parse_library_module(PATH, _library(4, body)))

    bare = refusal("")
    assert bare.message == (
        f"library '{PATH}' has //@version=4; PineForge inlines v5 and v6 libraries only"
    )
    assert refusal("export f() => @") == bare


@pytest.mark.parametrize("version,name,number,color", [
    pytest.param(5, "π٢", "٢.0", "#abc", id="library"),
    pytest.param(6, "a2", "2.0", "#abcdef", id="script-grammar"),
])
def test_tokens_carry_module_grammar(version, name, number, color):
    """Compare version and AST, excluding source locations and emitted code."""
    source = _library(version, f"float {name} = {number}\nexport f() => {color}")
    tokens = Lexer(source, filename=PATH).tokenize()
    program = Parser(tokens, filename=PATH, library=True).parse()
    assert program.version == version
    assert program == parse_library_module(PATH, source).program


def test_switch_uses_token_grammar():
    """Omitting redundant source text must retain the located switch refusal."""
    source = _library(6, "export f() =>\n    switch true\n        => 1\n        false => 2")
    tokens = Lexer(source, filename=PATH).tokenize()
    expected = _error(lambda: parse_library_module(PATH, source))
    assert expected.code == "PF-E0045"
    assert _error(lambda: Parser(tokens, filename=PATH, library=True).parse()) == expected


def test_library_lowering_uses_its_grammar(monkeypatch):
    """A post-parse version label cannot change the bound division operation."""
    def quotient(version, expr):
        return _body(_cpp(version, "export f() => " + expr, "x = R.f()"))

    expected = quotient(6, "int(5 / 2)")
    assert quotient(5, "5 / 2") == expected
    module = parse_library_module(PATH, _library(5, "export f() => 5 / 2"))
    module.pine_version = 6
    monkeypatch.setattr("pineforge_codegen.library_inline.parse_library_module",
                        lambda *args, **kwargs: module)
    assert quotient(5, "5 / 2") == expected


def test_body_uses_bound_operations(monkeypatch):
    """Compare the emitted body before/after discarding source metadata."""
    def emit():
        return _body(_cpp(5, "export f(bool a, bool b) => a and b",
                          "x = R.f(close > open, high > low)"))

    expected = emit()
    assert "_pf_v5_l" in expected
    original = CodeGen._emit_func_def

    def without_version(self, fi, *args, **kwargs):
        if fi.node is not None and fi.node.annotations:
            fi.node.annotations.pop("pine_version", None)
        return original(self, fi, *args, **kwargs)

    monkeypatch.setattr(CodeGen, "_emit_func_def", without_version)
    assert emit() == expected


@pytest.mark.parametrize("version,red,teal,yellow", [
    pytest.param(5, "#FF5252", "#00897B", "#FFEB3B", id="older"),
    pytest.param(6, "#F23645", "#089981", "#FDD835", id="current"),
])
def test_library_colors_bind_like_literals(version, red, teal, yellow):
    """Compare emitted channel reads in the function, excluding caller code."""
    def channels(r, t, y, g):
        return _body(_cpp(version, f"export f() => color.r({r}) + color.g({t})"
                          f" + color.b({y}) + color.g({g})", "x = R.f()"))

    assert channels("color.red", "color.teal", "color.yellow", "color.green") == (
        channels(red, teal, yellow, "#4CAF50")
    )


def test_period_binding_at_module_and_function_scope():
    """Compare the calendar formatting expression, excluding storage and callers."""
    use = "x = str.length(R.f())"
    direct = _body(_cpp(5, "export f() => timeframe.period", use))
    stored = _cpp(5, "string P = timeframe.period\nexport f() => P", use)
    expression = re.search(r"^\s*return (.+);$", direct, re.MULTILINE)
    assert expression, "NOT COMPARED: expected a period return, found " + direct
    assert expression[1] in stored
    assert all(f"tf_is_{unit}(" in direct for unit in ("daily", "weekly", "monthly"))
    assert all(f'"{period}"' not in direct for period in ("1D", "1W", "1M"))


def test_finite_choice_names_ignore_library_period_metadata():
    source = CALLER + (
        "n = close > open ? 2 : 4\n"
        "peak = ta.highest(high, n)\n"
        "plot(peak + str.length(R.f()))\n"
    )
    libraries = {PATH: _library(5, "export f() => timeframe.period")}
    cpp = transpile(source, libraries=libraries)
    assert "pf_ta_length_choice_1_selected = n;" in cpp

    program = Parser(Lexer(source).tokenize()).parse()
    linked = inline_libraries(program, source, libraries=libraries)
    assert _all_bound_names(linked) == {"Rules_v1__f", "n", "peak"}
