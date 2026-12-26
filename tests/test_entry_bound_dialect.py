"""Module entry determines the dialect of syntax used in later phases."""

from dataclasses import replace

import pytest

from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.analyzer.v6_forms import validate_v6_forms
from pineforge_codegen.ast_nodes import BoolLiteral, ForStmt, FuncDef, IfStmt
from pineforge_codegen.codegen import CodeGen
from pineforge_codegen.errors import CompileError
from pineforge_codegen.intrinsic_binding import intrinsic_keyword_diagnostics
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.library_inline import (
    definition_dialect, inline_libraries, require_main_script,
)
from pineforge_codegen.loop_types import (
    BoundEvaluation, LoopTypeSources, StepRule, counted_loop, counted_loops,
    for_counter_type,
)
from pineforge_codegen.method_binding import validate_call_argument_order
from pineforge_codegen.parser import Parser
from pineforge_codegen.signatures import STRATEGY_FUNCTIONS
from pineforge_codegen.support_checker import check_support_or_raise
from pineforge_codegen.symbols import PineType


MAIN = '//@version=6\nstrategy("Entry")\n'
WALK = "example/Walk/1"


def _parse(source):
    return Parser(Lexer(source).tokenize(), source=source).parse()


def _edit_directive(program, line):
    program.version = _parse(line + "\n").version


def _linked():
    source = MAIN + f"import {WALK} as W\nn = W.walk()\n" + (
        "for j = 0.5 to 2.5 by 1\n    n += 1\nplot(n)\n"
    )
    library = """//@version=5
library("Walk")
export walk() =>
    int hits = 0
    for i = 0.5 to 2.5 by 1
        hits += 1
    hits
"""
    program = inline_libraries(_parse(source), source, libraries={WALK: library})
    owner, = (stmt for stmt in program.body if isinstance(stmt, FuncDef))
    return program, owner


@pytest.mark.parametrize("expr,validate,code", [
    # expectation corrected: color.new(color.blue), PF-E2088 -> input.time(), PF-E2090,
    # because this check no longer asks for the transparency: a call that lacks an argument
    # is refused with PF-E1088, whatever it calls.
    ('input.time(timestamp("UTC", 2023, 1, 1, 0, 0))', validate_v6_forms, "PF-E2090"),
    ("ta.sma(length=3, close)", validate_call_argument_order, "PF-E2074"),
])
def test_program_validators_use_entry_dialect(expr, validate, code):
    program = _parse(MAIN + f"x = {expr}\n")
    _edit_directive(program, "//@version=5")
    with pytest.raises(CompileError) as caught:
        validate(program, filename="entry.pine")
    assert [d.code for d in caught.value.diagnostics] == [code]


def test_visitor_keeps_the_defining_dialect():
    program, owner = _linked()
    entry = definition_dialect(program, None)
    imported = definition_dialect(program, owner)
    assert imported is not entry
    _edit_directive(program, "//@version=4")
    owner.annotations["pine_version"] = 6
    assert definition_dialect(program, owner) is imported
    assert definition_dialect(program, None) is entry


# TradingView's "To Pine Script version 6", Introduction: the original
# directive determines whether the editor can convert directly to v6.
@pytest.mark.parametrize("directive,replacement,code", [
    ("", "//@version=5", "PF-E2104"),
    ("//@version=4", "", "PF-E2103"),
    ("//@version=5", "//@version=6", "PF-E2102"),
])
def test_main_refusal_preserves_original_directive(directive, replacement, code):
    program = _parse(directive + '\nstrategy("Entry")\n')

    def refusal():
        with pytest.raises(CompileError) as caught:
            require_main_script(program, "entry.pine")
        diagnostic, = caught.value.diagnostics
        return diagnostic.code, diagnostic.message, diagnostic.hint, diagnostic.location

    original = refusal()
    assert original[0] == code
    _edit_directive(program, replacement)
    assert refusal() == original


def test_support_migration_uses_entry_dialect():
    program = _parse(MAIN + 'strategy.entry("L", strategy.long, when = true)\n')
    _edit_directive(program, "//@version=5")
    with pytest.raises(CompileError) as caught:
        check_support_or_raise(program, filename="entry.pine")
    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == "PF-E2081"
    assert diagnostic.location.file == "entry.pine"


def test_direct_codegen_migration_uses_entry_dialect():
    program = _parse(MAIN + "strategy.cancel_all(when = true)\n")
    context = Analyzer(program).analyze()
    _edit_directive(program, "//@version=5")
    with pytest.raises(CompileError) as caught:
        CodeGen(context).generate()
    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == "PF-E2081"


def test_migration_belongs_to_the_signature():
    order = replace(STRATEGY_FUNCTIONS["entry"], name="strategy.renamed")
    diagnostic, = intrinsic_keyword_diagnostics(
        order, {"when": BoolLiteral(value=True)}, pine_version=6,
    )
    assert diagnostic.code == "PF-E2081"


@pytest.mark.parametrize("depth", [0, 1, 4, 12])
def test_nested_loop_uses_its_own_schedule(depth):
    program, owner = _linked()
    imported, = (node for node in owner.body if isinstance(node, ForStmt))
    authored, = (node for node in program.body if isinstance(node, ForStmt))
    body = [imported]
    for _ in range(depth):
        body = [IfStmt(condition=BoolLiteral(value=True), body=body)]
    authored.body = body
    program.body = [authored]
    _edit_directive(program, "//@version=4")
    operations = {id(loop): op for loop, op in counted_loops(program)}
    outer, inner = operations[id(authored)], operations[id(imported)]
    assert (outer.counter_type, outer.bound, outer.step) == (
        PineType.FLOAT, BoundEvaluation.EACH_TEST, StepRule.REQUIRE_POSITIVE,
    )
    assert (inner.counter_type, inner.bound, inner.step) == (
        PineType.INT, BoundEvaluation.ON_ENTRY, StepRule.MAGNITUDE,
    )


def test_counter_query_reuses_the_bound_loop():
    program = _parse(MAIN + "int n = 0\nfor i = 0.5 to 2.5 - i\n    n += 1\nplot(n)\n")
    (loop, provisional), = counted_loops(program)
    assert not provisional.binds_header
    Analyzer(program).analyze()
    original = counted_loop(loop)
    assert original.binds_header
    _edit_directive(program, "//@version=5")
    sources = LoopTypeSources(program)
    assert for_counter_type(loop.start, sources, {}, {}) is PineType.FLOAT
    assert sources.bound_loops[id(loop.start)] is original


def test_analysis_binds_imported_counter_and_schedule_together():
    program, owner = _linked()
    imported, = (node for node in owner.body if isinstance(node, ForStmt))
    owner.annotations["pine_version"] = 6
    context = Analyzer(program).analyze()
    operation = counted_loop(imported)
    assert context.for_counter_types[id(imported.start)] is operation.counter_type
    assert (operation.counter_type, operation.bound, operation.step) == (
        PineType.INT, BoundEvaluation.ON_ENTRY, StepRule.MAGNITUDE,
    )
