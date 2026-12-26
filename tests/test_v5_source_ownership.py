"""Source checks belong to the syntax that produced a definition."""

from pathlib import Path
import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.analyzer.v6_forms import validate_v6_forms
from pineforge_codegen.analyzer.value_bindings import ValueBindings
from pineforge_codegen.ast_nodes import BoolLiteral, FuncDef, IfStmt, Program
from pineforge_codegen.codegen import CodeGen
from pineforge_codegen.errors import CompileError
from pineforge_codegen.intrinsic_binding import intrinsic_keyword_diagnostics
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.library_inline import inline_libraries
from pineforge_codegen.limits import iter_ast_nodes
from pineforge_codegen.method_binding import validate_call_argument_order
from pineforge_codegen.parser import Parser
from pineforge_codegen.signatures import STRATEGY_FUNCTIONS
from pineforge_codegen.symbols import PineType


LIB = "pftest/Rules/1"
HEADER = f'//@version=6\nstrategy("Rules")\nimport {LIB} as R\n'


def test_analyzer_has_no_version_reads():
    root = Path(__file__).resolve().parents[1] / "pineforge_codegen"
    reads = re.compile(r"\b(?:_?pine_version|pine_v5|_in_v5(?:_library_definition)?)\b|\.version\b")
    sites = (
        ("analyzer/base.py", "", None),
        ("analyzer/call_handlers.py", "def _handle_input_member_call(", "for arg in node.args:"),
        ("analyzer/v6_forms.py", "def validate_v6_forms(", "for name, location in notes.get("),
        ("analyzer/value_bindings.py", 'if scope.kind != "global":', "if isinstance(node, FuncDef):"),
        ("intrinsic_binding.py", '"PF-E5090",', "diagnostics.append(Diagnostic("),
        ("method_binding.py", "def validate_call_argument_order(", "positional = {id(argument)"),
    )
    found = []
    for path, start, stop in sites:
        text = (root / path).read_text(encoding="utf-8")
        first = text.index(start)
        end = text.index(stop, first) if stop else len(text)
        for match in reads.finditer(text, first, end):
            found.append((path, text.count("\n", 0, match.start()) + 1, match.group()))
    assert not found


def _linked(body, use):
    source = HEADER + use
    library = '//@version=5\nlibrary("Rules")\n' + body
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    return inline_libraries(program, source, libraries={LIB: library})


def _generate(body, use, *, lowered):
    program = _linked(body, use)
    stamps = []
    if lowered:
        for node, _ in iter_ast_nodes(program):
            if "pine_version" in (node.annotations or {}):
                stamps.append((node, node.annotations.pop("pine_version")))
    context = Analyzer(program).analyze()
    for node, stamp in stamps:
        node.annotations["pine_version"] = stamp
    return CodeGen(context).generate(), list(context.for_counter_types.values())


@pytest.mark.parametrize("body,use", [
    pytest.param(
        "bool empty = na\nexport f(bool b = na) =>\n"
        "    bool x = na\n    x := na\n    b ? empty : x\n",
        "plot(R.f(na) ? 1 : 0)\n", id="nullable-bindings",
    ),
    pytest.param(
        "pick(x) => close > open ? x : na\nexport f(bool b) => pick(b)\n",
        "plot(R.f(true) ? 1 : 0)\n", id="inferred-ternary",
    ),
    pytest.param(
        "export f(int n) =>\n    if n\n        true\n    else\n        na\n",
        "plot(R.f(1) ? 1 : 0)\n", id="numeric-if",
    ),
    pytest.param(
        "export f(int n) =>\n    int i = n\n    while i\n        i -= 1\n    not i\n",
        "plot(R.f(1) ? 1 : 0)\n", id="numeric-while",
    ),
    pytest.param(
        "export f() =>\n    switch\n        true => false\n        => na\n",
        "plot(R.f() ? 1 : 0)\n", id="nullable-switch",
    ),
    pytest.param(
        "type Flag\n    bool value\nexport f() =>\n    Flag flag = Flag.new(na)\n"
        "    flag.value := na\n    flag.value\n",
        "plot(R.f() ? 1 : 0)\n", id="field-write",
    ),
    pytest.param(
        "seed() => 7\nexport type T\n    int value = seed()\n",
        "item = R.T.new()\nplot(item.value)\n", id="field-default",
    ),
    pytest.param(
        "export f() =>\n    array<bool> a = array.new<bool>(1, na)\n"
        "    array.push(a, na)\n    array.size(a)\n",
        "plot(R.f())\n", id="collection",
    ),
    pytest.param(
        "export f(int n) => n + 1\n", "plot(R.f(1.5))\n", id="typed-call",
    ),
    pytest.param(
        "export f() => input.bool(defval=na)\n",
        "plot(R.f() ? 1 : 0)\n", id="nullable-input",
    ),
    pytest.param(
        "export f(float x) =>\n    tint = color.new(color.blue)\n    x\n",
        "plot(R.f(close))\n", id="authored-forms",
    ),
    pytest.param(
        "export f(float x) => ta.sma(length=3, x)\n",
        "plot(R.f(close))\n", id="written-order",
    ),
])
def test_lowered_source_contract(body, use):
    """Compare full emitted C++ before/after stripping analyzer stamps, not runtime values."""
    original, _ = _generate(body, use, lowered=False)
    translated, _ = _generate(body, use, lowered=True)
    assert translated == original


def test_lowered_counter():
    """Compare emitted C++ and analyzed counter family, not loop execution."""
    body = ("export f() =>\n    int hits = 0\n    for i = 0.0 to 1.0 by 1\n"
            "        hits += 1\n    hits\n")
    original, before = _generate(body, "plot(R.f())\n", lowered=False)
    translated, after = _generate(body, "plot(R.f())\n", lowered=True)
    assert before == after == [PineType.INT]
    assert translated == original


def test_source_checks_resume_in_untranslated_import():
    other = "pftest/Current/1"
    source = HEADER + f"import {other} as C\nplot(R.f() ? 1 : 0)\nplot(C.f() ? 1 : 0)\n"
    body = "export f() =>\n    bool x = na\n    x\n"
    libraries = {
        LIB: '//@version=5\nlibrary("Rules")\n' + body,
        other: '//@version=6\nlibrary("Current")\n' + body,
    }
    with pytest.raises(CompileError) as caught:
        transpile(source, libraries=libraries)
    diagnostic, = caught.value.diagnostics
    assert (diagnostic.code, diagnostic.location.file) == ("PF-E2042", other)


@pytest.mark.parametrize("body,validate,code", [
    # expectation corrected: color.new(color.blue), PF-E2088 -> input.time(), PF-E2090,
    # because this check no longer asks for the transparency: a call that lacks an argument
    # is refused with PF-E1088, whatever it calls.
    pytest.param('input.time(timestamp("UTC", 2023, 1, 1, 0, 0))', validate_v6_forms, "PF-E2090",
                 id="forms"),
    pytest.param("ta.sma(length=3, close)", validate_call_argument_order, "PF-E2074", id="order"),
])
def test_raw_source_eligibility(body, validate, code):
    def check(version):
        source = f'//@version={version}\nstrategy("Raw")\nx = {body}\n'
        validate(Parser(Lexer(source).tokenize(), source=source).parse(), filename="raw.pine")

    check(5)
    with pytest.raises(CompileError) as caught:
        check(6)
    assert [d.code for d in caught.value.diagnostics] == [code]


def test_local_callable_uses_its_own_origin():
    linked = _linked("export f() => true\n", "plot(R.f() ? 1 : 0)\n")
    definition, = (stmt for stmt in linked.body if isinstance(stmt, FuncDef))
    definition.annotations.pop("pine_version", None)

    def resolve(local):
        block = IfStmt(condition=BoolLiteral(value=True), body=[local])
        ValueBindings(Program(version=6, body=[block]), "local.pine").resolve()

    resolve(definition)
    with pytest.raises(CompileError, match="cannot be defined inside a local block"):
        resolve(FuncDef(name="local", loc=definition.loc))


def test_order_advice_requires_authored_keyword():
    linked = _linked("export f() => true\n", "plot(R.f() ? 1 : 0)\n")
    translated, = (node for node, _ in iter_ast_nodes(linked) if isinstance(node, BoolLiteral))
    authored = BoolLiteral(value=True, loc=translated.loc)

    def code(value, **context):
        diagnostic, = intrinsic_keyword_diagnostics(
            STRATEGY_FUNCTIONS["entry"], {"when": value}, **context,
        )
        return diagnostic.code

    assert code(authored, pine_version=6) == "PF-E2081"
    assert code(translated, pine_version=6) == "PF-E2027"
    assert code(authored, pine_version=5) == "PF-E2027"
    assert code(authored) == "PF-E2027"
