"""Measured compile agreement: declarations own a scope and a start position."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import FrozenInstanceError, fields
from pathlib import Path

import pytest

from gate.glue import transpile_json
from pineforge_codegen import render_diagnostic, transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.analyzer.value_bindings import BindingInfo, ValueBindings
from pineforge_codegen.ast_nodes import Identifier
from pineforge_codegen.errors import CompileError, Level, Phase
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests._checked_ta_cpp import without_nonfinite_float_forms, without_ordered_na_predicate
from tests._compile import compile_cpp
from tests._e2e import reference_codegen, transpile_json as reference_transpile_json
from tests._legacy_cpp import (
    ENTRY_AND_CLOSE_FORMS, legacy_close_sites, with_country_derivation, with_order_forms,
    with_range_loops, with_update_sums_in_parentheses, without_loop_watchdog,
    without_map_key_checks, without_udt_namespace,
)
from tests._numeric_expected import prior_array_index_checks, without_missing_questions
from tests._private_fixtures import private_fixture


FIXTURES = Path(__file__).parent / "fixtures" / "lexical_scope"
CASES = json.loads((FIXTURES / "cases.json").read_text())
REFUSED = CASES["refused"]
ACCEPTED = CASES["accepted"]
HEADER = '//@version=6\nstrategy("lexical scope", currency=currency.NONE)\n'


def _analyze(source: str, *, filename: str):
    tokens = Lexer(source, filename=filename).tokenize()
    ast = Parser(tokens, source=source, filename=filename).parse()
    return Analyzer(ast, filename=filename).analyze()


def test_binding_of_reads_annotations_without_side_effects():
    local_context = _analyze(
        HEADER
        + "if true\n"
        "    float localValue = math.abs(close)\n"
        "    outside = localValue\n"
        "readLocal(float argument) =>\n"
        "    if true\n"
        "        float localValue = argument\n"
        "        inside = localValue\n"
        "    argument\n",
        filename="local_bindings.pine",
    )
    outside_block, function = local_context.ast.body[1:]
    outside_decl, outside_read = outside_block.body
    inside_decl, inside_read = function.body[0].body
    local_reads = [
        # Each if body declares its own local; only one is inside the function.
        (outside_read.value, BindingInfo("local", None)),
        (inside_read.value, BindingInfo("local", function.name)),
        # The parameter list declares the argument used in the nested block.
        (inside_decl.value, BindingInfo("parameter", function.name)),
        # close is a Pine builtin, and math is a namespace rather than a value.
        (outside_decl.value.args[0], BindingInfo("builtin", None)),
        (outside_decl.value.callee.object, None),
        # A fresh identifier with a declared name was never part of the walk.
        (Identifier(name=outside_decl.name), None),
    ]

    loop_context = _analyze(
        HEADER
        + "for counter = 0 to 1\n"
        "    outside = counter\n"
        "readCounter(float argument) =>\n"
        "    for counter = 0 to 1\n"
        "        inside = counter\n"
        "    argument\n",
        filename="loop_bindings.pine",
    )
    outside_loop, function = loop_context.ast.body[1:]
    inside_loop = function.body[0]
    loop_reads = [
        # The for headers declare counters outside and inside the function.
        (outside_loop.body[0].value, BindingInfo("loop", None)),
        (inside_loop.body[0].value, BindingInfo("loop", function.name)),
    ]

    global_context = _analyze(
        HEADER
        + "float sharedValue = close\n"
        "outside = sharedValue\n"
        "readShared() => sharedValue\n"
        "method readSharedMethod(float receiver) =>\n"
        "    float localValue = receiver\n"
        "    localValue + sharedValue\n",
        filename="global_bindings.pine",
    )
    global_decl, outside_read, function, method = global_context.ast.body[1:]
    method_decl, method_result = method.body
    global_reads = [
        # The script declares sharedValue, even where a function or method reads it.
        (outside_read.value, BindingInfo("global", None)),
        (function.body[0].expr, BindingInfo("global", None)),
        (method_result.expr.right, BindingInfo("global", None)),
        # The method declares its local and its receiver parameter.
        (method_result.expr.left, BindingInfo("local", method.name)),
        (method_decl.value, BindingInfo("parameter", method.name)),
        (global_decl.value, BindingInfo("builtin", None)),
    ]

    assert [item.name for item in fields(BindingInfo)] == ["kind", "callable"]
    for context, reads in [
        (local_context, local_reads),
        (loop_context, loop_reads),
        (global_context, global_reads),
    ]:
        # A new reader has no resolved scopes and must use the existing annotations.
        bindings = ValueBindings(context.ast, context.filename)
        diagnostics_before = deepcopy(context.diagnostics)
        for identifier, expected in reads:
            assert isinstance(identifier, Identifier)
            annotations = identifier.annotations
            annotations_before = deepcopy(annotations)
            first = bindings.binding_of(identifier)
            assert first == expected
            assert bindings.binding_of(identifier) == first
            if first is not None:
                with pytest.raises(FrozenInstanceError):
                    first.kind = first.kind
            assert identifier.annotations is annotations
            assert identifier.annotations == annotations_before
            assert context.diagnostics == diagnostics_before


def _without_support(source: str, *, filename: str):
    return transpile(source, filename=filename, check_support=False)


def _assert_refusal(action, source, filename, name, code, line, col):
    with pytest.raises(CompileError) as caught:
        action(source, filename=filename)
    diagnostic, = caught.value.diagnostics
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.ANALYZER
    assert diagnostic.code == code
    assert diagnostic.args == {"name": name}
    location = diagnostic.location
    assert location.file == filename
    assert (location.line, location.col, location.end_col) == (line, col, col + len(name))
    assert source.splitlines()[line - 1][col - 1:location.end_col - 1] == name
    assert render_diagnostic(diagnostic.code, diagnostic.args) == (
        diagnostic.message, diagnostic.hint,
    )


@pytest.mark.parametrize("case", REFUSED, ids=lambda case: case["probe"])
@pytest.mark.parametrize("action", [transpile, _without_support, _analyze])
def test_measured_refusal_points_to_first_inaccessible_use(case, action):
    filename = case["probe"] + ".pine"
    source = (FIXTURES / filename).read_text()
    _assert_refusal(
        action, source, filename, case["name"], case["code"], case["line"], case["col"],
    )


def test_tradingview_refuses_the_same_scripts():
    # Its own answers are kept privately: a code for each script that it refuses.
    theirs = json.loads(private_fixture("lexical_scope/verdicts.json").read_text(encoding="utf-8"))
    assert [case["probe"] for case in theirs["refused"] if case["tv_code"]] == [
        case["probe"] for case in REFUSED]
    assert theirs["accepted"] == ACCEPTED


@pytest.fixture(scope="module")
def accepted_cpp_baseline():
    path = FIXTURES / "accepted_cpp.json"
    assert path.is_file(), (
        "Missing fixed-main C++ hashes. They were captured by transpiling the "
        "accepted sources with archived main (never with the code under test); "
        "recapture them the same way."
    )
    baseline = json.loads(path.read_text())
    assert baseline["schema"] == "pineforge-scope-cpp-baseline/v1"
    assert baseline["base_commit"] == CASES["base_commit"]
    assert set(baseline["probes"]) == set(ACCEPTED)
    return baseline["probes"]


# Main's C++ for these two accepted scripts (a loop counter read inside its own
# end or step expression) does not compile, and the counted-loop lowering that
# declares the counter before its end and step fixes it on purpose, so their
# C++ differs from main's. Their native compile is checked below and they run
# in test_e2e_for_counter_headers.py; every other accepted script keeps main's C++.
CPP_CHANGED_BY_HEADER_COUNTER_LOWERING = frozenset({
    "block_scope/open_counter_header_end",
    "block_scope/open_counter_header_step",
})

# Main's C++ for this accepted script declares ``double lateValue = (lateValue +
# 1.0)``, which reads itself before it has a value. The function's own variable
# has a name of its own now, so its value reads the script's variable and the
# C++ differs from main's on purpose. Its native compile is checked below, and
# the value in tests/test_storage_by_declaration.py.
CPP_CHANGED_BY_OWN_NAME = frozenset({
    "name_resolution/accept_initializer_outer",
})

# Main's C++ for this accepted script reads the bar's close where the script
# reads its block's own ``float close = 1.0``: inside the block
# ``signalValue := close + outerValue`` was lowered to ``current_bar_.close +
# outerValue`` (issue #423; a name of ``BAR_FIELDS`` was lowered to the bar's
# field before any declaration outside a function was consulted). The block's
# variable is now read there, so the C++ differs from main's on purpose. Its
# native compile is checked below, and the value the script computes in
# tests/test_issue_423_shadowed_builtin_value.py
# (test_scope_fixture_reads_its_block_local_close).
CPP_CHANGED_BY_SCRIPT_VARIABLE_BINDING = frozenset({
    "block_scope/accept_outer_restore",
})
# Derived from the rule; the old value had no TradingView reading.
CPP_CHANGED_BY_REQUEST_HISTORY = frozenset({
    "name_resolution/accept_payload_global",
})
# This script declares a function named ``second``, which is also a built-in.
# The declared function gets a private name, so a call after the definition
# reaches it and a call before the definition still means the built-in.
CPP_CHANGED_BY_PRIVATE_FUNCTION_NAME = frozenset({
    "name_resolution/accept_separate_functions",
})
CPP_WITH_OWN_PINS = (CPP_CHANGED_BY_SCRIPT_VARIABLE_BINDING | CPP_CHANGED_BY_REQUEST_HISTORY
                     | CPP_CHANGED_BY_PRIVATE_FUNCTION_NAME)

# Main asks before each sum of whole numbers whether one is missing. In these scripts every
# one is always there: a counter, a written 1 that falls by one, the size of a list. So the
# sums ask nothing now (docs/reference/known-codegen-quirks.md, 9), and all of the C++ is
# compared with main's without these questions. Beside a script stand the whole numbers that
# it changes with ``+=``.
CPP_WITHOUT_QUESTIONS_FOR_NA = {
    "block_scope/accept_blocks_and_siblings": (),
    "block_scope/accept_counter_capture": (),
    "block_scope/accept_function_blocks": (),
    "block_scope/accept_loop_results": (),
    "name_resolution/accept_loops": ("counter",),
}
# A commit of main whose converter still asks. Its text gives the stored checksums, too.
MAIN_WITH_THE_QUESTIONS = "07489943d1e2cd6ca18eccc6fbbe494476e67526"

# The C++ this code generator emits for those scripts, pinned by hash as
# main's is for the others: ``{"schema": "pineforge-scope-cpp-changed/v1",
# "probes": {<probe>: {"source_sha256": ..., "cpp_sha256": ...}}}``.
CHANGED_CPP_PINS = FIXTURES / "changed_cpp.json"


def _projected_cpp(probe, source):
    return _as_the_stored_text(transpile(source, filename=probe + ".pine"), source)


def _as_the_stored_text(cpp, source):
    cpp = without_udt_namespace(cpp, source)
    cpp = without_ordered_na_predicate(cpp)
    projected = without_nonfinite_float_forms(without_loop_watchdog(cpp))
    # Derived, not measured: the captured array uses the same checked index as a local.
    projected = prior_array_index_checks(projected)
    # derived from the rule; the old value had no TradingView reading
    projected = legacy_close_sites(projected, source)
    # The stored checksums are of text whose receipt listed order forms. Every
    # probe places one entry with a quantity and one market close.
    projected = with_order_forms(with_country_derivation(projected), ENTRY_AND_CLOSE_FORMS)
    # TradingView adds the parts of ``total += item + index`` one by one.
    projected = with_update_sums_in_parentheses(projected, source)
    # expectation corrected: unchecked -> checked map loop, because a change of
    # keys must stop the loop before it takes another pair (test_map_changed_in_its_loop.py).
    projected = without_map_key_checks(projected)
    # A loop over an array asks for its size in each pass (issue #827).
    return with_range_loops(projected)


def _projected_cpp_sha256(probe, source):
    return hashlib.sha256(_projected_cpp(probe, source).encode()).hexdigest()


@pytest.mark.parametrize(
    "probe", [probe for probe in ACCEPTED
              if probe not in CPP_CHANGED_BY_HEADER_COUNTER_LOWERING
              and probe not in CPP_CHANGED_BY_OWN_NAME
              and probe not in CPP_WITH_OWN_PINS])
def test_measured_acceptance_keeps_fixed_main_cpp(probe, accepted_cpp_baseline):
    source = (FIXTURES / (probe + ".pine")).read_text()
    expected = accepted_cpp_baseline[probe]
    assert hashlib.sha256(source.encode()).hexdigest() == expected["source_sha256"]
    if probe in CPP_WITHOUT_QUESTIONS_FOR_NA:
        main = reference_codegen(MAIN_WITH_THE_QUESTIONS)
        assert main is not None, f"NOT COMPARED: {MAIN_WITH_THE_QUESTIONS} is unavailable"
        before = reference_transpile_json(FIXTURES / (probe + ".pine"), main)
        assert before["ok"], before
        older = _as_the_stored_text(before["cpp"], source)
        assert hashlib.sha256(older.encode()).hexdigest() == expected["cpp_sha256"], (
            f"NOT COMPARED: {MAIN_WITH_THE_QUESTIONS} gives another C++ than the stored one")
        assert _projected_cpp(probe, source) == without_missing_questions(
            older, *CPP_WITHOUT_QUESTIONS_FOR_NA[probe])
        return
    assert _projected_cpp_sha256(probe, source) == expected["cpp_sha256"], probe


@pytest.mark.parametrize("probe", sorted(CPP_WITH_OWN_PINS))
def test_acceptance_changed_on_purpose_keeps_its_own_pinned_cpp(probe, accepted_cpp_baseline):
    # A script whose C++ differs from main's on purpose is still pinned byte
    # for byte, to this code generator's own C++ for it, so a later change of
    # that C++ is seen as one of the other scripts' is.
    source = (FIXTURES / (probe + ".pine")).read_text()
    main = accepted_cpp_baseline[probe]
    assert hashlib.sha256(source.encode()).hexdigest() == main["source_sha256"]
    if probe in CPP_CHANGED_BY_SCRIPT_VARIABLE_BINDING:
        cpp = transpile(source, filename=probe + ".pine")
        projected = without_nonfinite_float_forms(without_loop_watchdog(cpp))
        projected = legacy_close_sites(projected, source)
        projected = with_order_forms(with_country_derivation(projected), ENTRY_AND_CLOSE_FORMS)
        actual = hashlib.sha256(projected.encode()).hexdigest()
    else:
        actual = _projected_cpp_sha256(probe, source)
    # Were the C++ main's again, the script would belong in the pin above.
    assert actual != main["cpp_sha256"], probe
    pins = (json.loads(CHANGED_CPP_PINS.read_text())["probes"]
            if CHANGED_CPP_PINS.is_file() else {})
    pinned = pins.get(probe)
    if pinned is None:
        pytest.fail(
            f"NOT COMPARED: {CHANGED_CPP_PINS.name} pins no C++ for {probe}. "
            f"This checkout emits sha256 {actual}; main's is {main['cpp_sha256']}."
        )
    assert pinned["source_sha256"] == main["source_sha256"], probe
    assert actual == pinned["cpp_sha256"], probe


@pytest.mark.parametrize("probe", ACCEPTED)
def test_measured_acceptance_still_compiles(probe):
    source = (FIXTURES / (probe + ".pine")).read_text()
    compile_cpp(transpile(source, filename=probe + ".pine"), label=probe)


def test_missing_binding_in_json_has_the_authored_span():
    source = (FIXTURES / "name_resolution/ref_self_initializer.pine").read_text()
    result = json.loads(transpile_json(source))
    assert result["ok"] is False
    assert "cpp" not in result
    diagnostic, = result["diagnostics"]
    assert diagnostic["code"] == "PF-E2075"
    assert diagnostic["args"] == {"name": "lateValue"}
    assert (diagnostic["line"], diagnostic["col"], diagnostic["endCol"]) == (5, 23, 32)


@pytest.mark.parametrize("body,name,line,col", [
    ("if false\n    result = unseen\n    float unseen = close\n", "unseen", 4, 14),
    ("unused() =>\n    result = unseen\n    float unseen = close\n    result\n",
     "unseen", 4, 14),
    ("value = value + 1\n", "value", 3, 9),
    ("[left, right] = if true\n    [left, open]\nelse\n    [close, open]\n",
     "left", 4, 6),
    ("float total = 0\nwhile unseen > 0\n    int unseen = 0\n",
     "unseen", 4, 7),
])
def test_visibility_also_checks_dead_code_and_initializers(body, name, line, col):
    _assert_refusal(
        transpile, HEADER + body, "extra.pine", name, "PF-E2075", line, col,
    )


def test_iterable_is_resolved_before_its_binder():
    _assert_refusal(
        transpile, HEADER + "for item in array.from(item)\n    observed = item\n",
        "iterable.pine", "item", "PF-E2054", 3, 24,
    )


@pytest.mark.parametrize("body", [
    "read(float value = available) => value\nfloat available = close\nout = read()\n",
    "type Reading\n    float value = available\nfloat available = close\n",
    "read(float earlier, float value = earlier) => value\nout = read(close)\n",
    "read(float value = value) => value\nout = read()\n",
    "type Reading\n    float earlier = 1\n    float value = earlier\n",
    "type Reading\n    float value = value\n",
    "method read(float self, float value = self) => value\nout = close.read()\n",
])
def test_defaults_do_not_bind_later_globals_parameters_or_fields(body):
    with pytest.raises(CompileError) as caught:
        transpile(HEADER + body)
    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == "PF-E2075"
    assert diagnostic.location is not None


@pytest.mark.parametrize("body", [
    "read(color value = color.red) => value\nout = read()\n",
    "type Reading\n    color value = color.red\nreading = Reading.new()\n",
    "float total = 0\nint cursor = 2\nfor cursor = cursor to cursor + 1 by 1\n"
    "    total += cursor\n",
    "float total = 0\nfor cursor = 0 to 1\n    for cursor = cursor to cursor + 1\n"
    "        total += cursor\n    total += cursor\n",
])
def test_builtin_defaults_and_visible_outer_header_bindings_stay_accepted(body):
    assert "class GeneratedStrategy" in transpile(HEADER + body)


@pytest.mark.parametrize("target", ["absent", "absent.value", "absent[1]"])
def test_an_expired_assignment_target_is_checked_before_its_value(target):
    source = (
        HEADER + "if false\n    float absent = close\n"
        + target + " := otherMissing\n"
    )
    with pytest.raises(CompileError) as caught:
        transpile(source)
    diagnostic, = caught.value.diagnostics
    assert diagnostic.args == {"name": "absent"}
    assert (diagnostic.location.line, diagnostic.location.col) == (5, 1)
    assert diagnostic.code == ("PF-E2020" if target == "absent" else "PF-E2054")


def test_expired_receiver_is_a_value_read_at_its_own_span():
    _assert_refusal(
        transpile, HEADER + "if true\n    missingReceiver = array.from(close)\n"
        "result = missingReceiver.size()\n", "receiver.pine",
        "missingReceiver", "PF-E2054", 5, 10,
    )
