"""TA constructor lengths backed by immutable persistent literals.

Pine permits a top-level ``var int`` initialized from a literal to feed a TA
length when that binding is never reassigned.  The value is fixed for the
entire run, so it has the same constructor-sizing semantics as an ordinary
literal alias.  A script that also reads the binding's history does not
reassign it: the run's set-up works that length out.  A mutable binding, one
whose first value takes a bar and one that holds a float never size a
constructor.  A function whose length may change by bar reads such a binding
on every call; any other refuses it.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import Analyzer, CodeGen, transpile
from pineforge_codegen.ast_nodes import MethodDef, VarDecl
from pineforge_codegen.errors import CompileError, Level, Phase
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.library_inline import inline_libraries
from pineforge_codegen.parser import Parser
from tests import _series_sma_oracle as oracle
from tests._compile import compile_cpp, run_emitted_tu


def _constructor_initializers(cpp: str) -> str:
    match = re.search(r"explicit GeneratedStrategy\(\) : ([^\n]+)", cpp)
    assert match is not None, "generated strategy constructor not found"
    return match.group(1)


# The call the fences below are read through: ``ta.rma`` sizes its buffer in
# the constructor and has no series-length lowering (TradingView refuses a
# series length for it), so a length that is not fixed for the run is refused
# there. ``ta.pivothigh`` was this call until a series leftbars / rightbars
# was lowered per bar (tests/test_codegen_ta_dynamic_length.py), and
# ``ta.wma`` until a series length of it was lowered to its engine series
# class (tests/test_ta_series_length_classes.py): such a length is now read
# on every call instead of being refused.
_FENCED_CALL = "x = ta.rma(close, p)"


def _assert_parse_error_precedes_sma(source: str, *, expected_line: int) -> None:
    with pytest.raises(CompileError) as caught:
        transpile(source, filename="stable-var-parse-recovery.pine")

    assert len(caught.value.diagnostics) == 1
    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.phase is Phase.PARSER
    assert diagnostic.location.line == expected_line
    assert "Expected IDENT" in diagnostic.message


def _assert_method_declaration_does_not_fence_sma(source: str, control: str) -> None:
    # A method declaration used to close the whole-script admission (issue #422:
    # TradingView accepts both scripts and computes the 5-bar average, as
    # captured). It no longer does:
    # the literal length is folded exactly as in the script without the method.
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    assert (program.annotations or {}).get("parse_recovery_count", 0) == 0
    assert any(isinstance(node, MethodDef) for node in program.body)

    cpp = transpile(source, filename="stable-var-method-declaration.pine")
    twin = transpile(control, filename="stable-var-method-free-control.pine")
    pattern = r"_ta_sma_\d+\([^)]*\)"
    folded = re.search(pattern, _constructor_initializers(cpp))
    expected = re.search(pattern, _constructor_initializers(twin))
    assert folded is not None and expected is not None
    assert folded.group(0) == expected.group(0)
    compile_cpp(cpp, label="stable-var-method-declaration")


@pytest.mark.parametrize(
    "declaration",
    [
        "int pivotLength = 5",
        "var int pivotLength = 5",
    ],
)
def test_literal_alias_sizes_both_pivot_sides(declaration: str) -> None:
    source = f"""//@version=6
strategy("stable literal pivot lengths")
{declaration}
highPivot = ta.pivothigh(high, pivotLength, pivotLength)
lowPivot = ta.pivotlow(low, pivotLength, pivotLength)
"""

    cpp = transpile(source)
    initializers = _constructor_initializers(cpp)
    assert re.search(r"_ta_pivothigh_\d+\(5, 5\)", initializers)
    assert re.search(r"_ta_pivotlow_\d+\(5, 5\)", initializers)
    assert "ta::PivotHigh(1, 1)" not in cpp
    assert "ta::PivotLow(1, 1)" not in cpp
    compile_cpp(cpp, label=f"stable-var-pivots-{declaration.startswith('var')}")


@pytest.mark.parametrize(
    "prefix",
    [
        "x = ta.pivothigh(high, p, p)\n",
        "prior = p\nvar int p = 5\nx = ta.pivothigh(high, p, p)\n",
    ],
    ids=["ta-use", "ordinary-use"],
)
def test_literal_declaration_cannot_retroactively_authorize_earlier_use(
    prefix: str,
) -> None:
    if prefix.startswith("x ="):
        body = prefix + "var int p = 5\n"
        expected_col = 24
    else:
        body = prefix
        expected_col = 9
    source = '//@version=6\nstrategy("predecl")\n' + body

    # name_resolution/ref_top_global (CE10272): a later declaration cannot bind
    # the first authored read, including an argument to a TA constructor.
    filename = "stable-var-predecl.pine"
    with pytest.raises(CompileError) as caught:
        transpile(source, filename=filename)
    diagnostic, = caught.value.diagnostics
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.ANALYZER
    assert diagnostic.code == "PF-E2075"
    assert diagnostic.args == {"name": "p"}
    assert diagnostic.message == (
        "Variable 'p' is not declared in the current lexical scope before this use."
    )
    assert diagnostic.hint is None
    assert (
        diagnostic.location.file,
        diagnostic.location.line,
        diagnostic.location.col,
        diagnostic.location.end_col,
    ) == (filename, 3, expected_col, expected_col + 1)


@pytest.mark.parametrize(
    "hidden_history",
    [
        "prior = p[1]",
        "read(int prior = p[1]) => prior",
        # A variable is not a valid record field default (TradingView CE10133), so the
        # variable is read through the constructor instead.
        "type Sample\n    int prior = 0\nsample = Sample.new(prior = p)",
        "type Sample\n    int prior = 0\nsample = Sample.new(prior = p[1])",
        "enum Choice\n    First = p[1]",
        (
            "type Sample\n"
            "    int value = 0\n"
            "method read(Sample self, int prior = p[1]) => self, prior"
        ),
        "for i = p[1] to 2\n    plot(i)",
        "for i = 0 to p[1]\n    plot(i)",
        "for i = 0 to 2 by p[1]\n    plot(i)",
        "for item in array.from(p[1])\n    plot(item)",
        "// @pf-trace prior=p[1]",
        "history(int q = p) => q[1]\nprior = history()",
        "method history(int self) => self[1]\nprior = p.history()",
        "leaf(int r) => r[1]\nouter(int q) => leaf(q)\nprior = outer(p)",
        (
            "leaf(int s) => s[1]\n"
            "outer(int r) =>\n"
            "    int q = r\n"
            "    leaf(q)\n"
            "prior = outer(p)"
        ),
        (
            "method history(int self) => self[1]\n"
            "outer(int q) => q.history()\n"
            "prior = outer(p)"
        ),
        "identity(int q = p) => q\nprior = identity()",
        "history(int q) => q[1]\n// @pf-trace prior=history(p)",
    ],
    ids=[
        "ordinary-ast",
        "function-param-default-annotation",
        "type-field-plain-default",
        "type-field-default",
        "enum-member-value",
        "method-param-default-annotation",
        "for-start",
        "for-end",
        "for-step",
        "for-in-iterable",
        "post-analyzer-pf-trace",
        "default-param-transitive-history",
        "primitive-method-receiver-transitive-history",
        "nested-helper-transitive-history",
        "local-alias-sensitive-callee",
        "nested-method-receiver-transitive-history",
        "nonhistory-default-mask",
        "pf-trace-helper-transitive-history",
    ],
)
def test_literal_admission_follows_the_declarations_history_storage(
    hidden_history: str,
) -> None:
    source = (
        '//@version=6\nstrategy("hidden history")\nvar int p = 5\n'
        + hidden_history
        + f"\n{_FENCED_CALL}\n"
    )
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    ctx = Analyzer(program).analyze()
    declaration, = [s for s in ctx.ast.body if isinstance(s, VarDecl) and s.name == "p"]
    generator = CodeGen(ctx)
    if (id(declaration), "p") in ctx.series_decl_bindings:
        # A read of its history does not reassign the declaration, so the
        # length is fixed all the same ("when that binding is never
        # reassigned", at the top of this file). These calls were refused.
        length, = [s for s in ctx.ta_call_sites if s.class_name == "ta::RMA"]
        assert list(generator._ta_set_up_args(length)) == [0]
    else:
        # A history of a parameter or a name in metadata is not storage
        # for the global. Its constructor can read the literal directly.
        assert generator._resolve_ta_ctor_arg("p") == "5"


@pytest.mark.parametrize(
    "declaration",
    [
        "unused(int q) => q",
        "type Sample\n    int value = 0",
        "enum Choice\n    First",
    ],
    ids=["function", "type", "enum"],
)
def test_unrelated_declaration_keeps_the_literal_constructor(
    declaration: str,
) -> None:
    source = (
        '//@version=6\nstrategy("declaration fence")\nvar int p = 5\n'
        + declaration
        + f"\n{_FENCED_CALL}\n"
    )
    assert re.search(r"_ta_rma_\d+\(5\)", _constructor_initializers(transpile(source)))


def test_primitive_method_declaration_does_not_fence_narrow_literal_admission() -> None:
    source = '''//@version=6
strategy("parse recovery receiver mask")
method id(int self) => self
x = 1
y = x.id()
var int p = 5
z = ta.sma(close, p)
'''
    control = '''//@version=6
strategy("parse recovery receiver mask")
var int p = 5
z = ta.sma(close, p)
'''

    _assert_method_declaration_does_not_fence_sma(source, control)


def test_collection_method_declaration_does_not_fence_narrow_literal_admission() -> None:
    source = '''//@version=6
strategy("parse recovery builtin collision")
method push(array<int> self, int x) => array.unshift(self, x)
var array<int> a = array.new<int>()
a.push(1)
var int p = 5
z = ta.sma(close, p)
'''
    control = '''//@version=6
strategy("parse recovery builtin collision")
var int p = 5
z = ta.sma(close, p)
'''

    _assert_method_declaration_does_not_fence_sma(source, control)


# Recorded on TradingView: ``if`` cannot name a variable; ``int`` can.
@pytest.mark.parametrize(
    "bad_fragment",
    [
        "var if = 1",
        "if close > open\n    var if = 1",
    ],
    ids=["top-level", "nested-block"],
)
def test_any_unrelated_parse_error_precedes_literal_admission(
    bad_fragment: str,
) -> None:
    source = (
        '//@version=6\nstrategy("parse recovery fence")\n'
        + bad_fragment
        + "\nvar int p = 5\nz = ta.sma(close, p)\n"
    )
    expected_line = [line.strip() for line in source.splitlines()].index("var if = 1") + 1

    _assert_parse_error_precedes_sma(source, expected_line=expected_line)


def test_clean_direct_source_has_no_parse_recovery_annotation() -> None:
    source = '''//@version=6
strategy("lossless parse control")
var int p = 5
z = ta.sma(close, p)
'''
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    assert not program.annotations

    cpp = transpile(source)
    assert re.search(r"_ta_sma_\d+\(5\)", _constructor_initializers(cpp))
    compile_cpp(cpp, label="stable-var-lossless-parse-control")


@pytest.mark.parametrize(
    "push_call",
    [
        "array.push(a, p)",
        "a.push(p)",
    ],
    ids=["namespace", "known-array-receiver"],
)
def test_supported_array_calls_do_not_create_a_recovery_fence(
    push_call: str,
) -> None:
    source = f'''//@version=6
strategy("supported array control")
var int p = 5
var array<int> a = array.new<int>()
{push_call}
z = ta.sma(close, p)
'''
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    assert not program.annotations

    cpp = transpile(source)
    assert re.search(r"_ta_sma_\d+\(5\)", _constructor_initializers(cpp))
    compile_cpp(cpp, label=f"stable-var-array-{push_call.startswith('array.')}")


def test_recursive_callable_does_not_hide_the_global_literal() -> None:
    # Two functions of a script cannot call each other, but a version 5
    # library can hold two that do.
    library = '''//@version=5
library("Cycles")
export identity(q) => identity_next(q)
identity_next(q) => identity(q)
'''
    source = '''//@version=6
strategy("recursive callable control")
import examples/Cycles/1 as cycles
var int p = 5
unused = cycles.identity(p)
x = ta.sma(close, p)
'''

    program = Parser(Lexer(source).tokenize(), source=source).parse()
    program = inline_libraries(
        program, source, libraries={"examples/Cycles/1": library},
    )
    assert CodeGen(Analyzer(program).analyze())._resolve_ta_ctor_arg("p") == "5"


def test_immutable_helper_gets_the_bound_length() -> None:
    source = '''//@version=6
strategy("immutable helper parameter")
requested(int q) => ta.sma(close, q)
var int p = 5
observed = requested(p)
'''

    assert re.search(r"_ta_sma_\d+\(5\)", _constructor_initializers(transpile(source)))


@pytest.mark.parametrize(
    "reassignment",
    [
        "q := 7",
        "q := int(close)",
        "q += 7",
        "q -= 7",
        "q *= 7",
        "q /= 7",
        "q %= 7",
    ],
    ids=[
        "literal-reassignment",
        "series-reassignment",
        "add-compound-reassignment",
        "subtract-compound-reassignment",
        "multiply-compound-reassignment",
        "divide-compound-reassignment",
        "modulo-compound-reassignment",
    ],
)
def test_callable_ta_length_rejects_parameter_reassignment(
    reassignment: str,
) -> None:
    source = f'''//@version=6
strategy("reassigned helper parameter")
var int p = 5
requested(int q) =>
    {reassignment}
    ta.sma(close, q)
observed = requested(p)
'''

    with pytest.raises(CompileError) as caught:
        transpile(source, filename="reassigned-length.pine")

    assert len(caught.value.diagnostics) == 1
    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.code == "PF-E2059"
    assert diagnostic.message == "Function parameter 'q' cannot be reassigned."
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.ANALYZER
    assert diagnostic.location.file == "reassigned-length.pine"
    # The header, p and requested take four lines; four spaces precede q.
    assert (diagnostic.location.line, diagnostic.location.col) == (5, 5)


def _per_bar(cpp: str, members, label: str):
    return oracle.per_bar_rows(
        run_emitted_tu(cpp, oracle.per_bar_driver(members), opt="-O0", label=label),
        len(members))


@pytest.mark.parametrize("body,reference", [
    pytest.param(
        "float v = na\nif bar_index >= 0\n    m = 3\n    v := ta.ema(close, m)",
        "ta.ema(close, 3)", id="if-ema"),
    pytest.param(
        "average() =>\n    m = 3\n    ta.ema(close, m)\nv = average()",
        "ta.ema(close, 3)", id="function-ema"),
    pytest.param(
        "average() =>\n    float result = na\n    if bar_index >= 0\n"
        "        m = 3\n        result := ta.ema(close, m)\n    result\nv = average()",
        "ta.ema(close, 3)", id="function-if-ema"),
    pytest.param(
        "float v = na\nfor i = 1 to 3\n    m = 3\n    v := ta.sma(close, m)",
        "ta.sma(close, 3)", id="loop-sma"),
])
def test_block_length_matches_literal_on_every_bar(body, reference):
    # TradingView gives the same EMA as the literal 3 on every bar. The
    # loop's SMA also keeps one close per bar, including the two warmup bars.
    cpp = transpile(f'//@version=6\nstrategy("Local length")\n{body}\nexpected = {reference}\n')
    rows = _per_bar(cpp, ("v", "expected"), "local length")
    assert oracle.column(rows) == pytest.approx(oracle.column(rows, 1), nan_ok=True)


@pytest.mark.parametrize("slow", [
    pytest.param("    s = 7\n", id="all-local"),
    pytest.param("", id="input-and-local"),
])
def test_block_macd_lengths_match_literal_arguments(slow):
    # Each of the three slots takes its own value, including when the slow
    # input makes the strategy set the lengths again on the first bar.
    source = '//@version=6\nstrategy("Local MACD lengths")\n'
    if not slow:
        source += 's = input.int(7, "Slow")\n'
    source += (
        "float a = na\nfloat b = na\nfloat c = na\n"
        "if bar_index >= 0\n    f = 3\n" + slow + "    g = 2\n"
        "    [lineValue, signalValue, difference] = ta.macd(close, f, s, g)\n"
        "    a := lineValue\n    b := signalValue\n    c := difference\n"
        "[refLine, refSignal, refDifference] = ta.macd(close, 3, 7, 2)\n"
    )
    rows = _per_bar(transpile(source), ("a", "b", "c", "refLine", "refSignal", "refDifference"),
                    "local MACD lengths")
    for row in rows:
        assert row[:3] == pytest.approx(row[3:], nan_ok=True)


def test_requested_copy_uses_the_same_block_length():
    source = """//@version=6
strategy("Requested local length")
float v = na
if bar_index >= 0
    m = 3
    v := request.security(syminfo.tickerid, "60", ta.ema(close, m))
"""
    # Both copies read the same local declaration m = 3.
    initializers = _constructor_initializers(transpile(source))
    assert re.search(r"\b_ta_ema_\d+\(3\)", initializers)
    assert re.search(r"_sec\d+__ta_ema_\d+\(3\)", initializers)


def test_reassigned_block_length_is_not_its_initializer():
    # Reassignment makes m a series even with a literal. TradingView requires
    # a simple length for ta.ema and points to the argument that breaks the rule.
    # expectation corrected: "Unsupported TA constructor length 'm' for ta::EMA" -> that
    # refusal, because how fixed an argument must be is checked before the C++ is written.
    source = """//@version=6
strategy("Reassigned length")
float v = na
if bar_index >= 0
    m = 3
    m := 5
    v := ta.ema(close, m)
"""
    with pytest.raises(CompileError) as caught:
        transpile(source)
    error, = [d for d in caught.value.diagnostics if d.level is Level.ERROR]
    assert error.message == "Cannot call 'ta.ema' with a series argument for simple parameter 'length'."
    assert (error.location.line, error.location.col) == (7, source.splitlines()[6].index("m)") + 1)


# What ``requested(p)`` answers under each rebinding of ``q`` below, on the
# eighteen bars of tests/_series_sma_oracle.py: the constant-length reference
# that shares the call's clock, its member, how its rows give the column, and
# the table. A row is (window length, sum of the values in the window), with
# no sum where the call answers na. No table is the call site's literal: a
# window of ``p`` = 5 first answers where five values are held, and averages
# five of them.
REBOUND_LENGTHS = {
    # ``for q = 1 to 3`` calls ta.sma three times on every bar, and each call
    # is given the bar's close. The call keeps one sample per bar, the input
    # of the bar's last call, so the value kept, the third call's (q = 3), is
    # the mean of the last three bars' closes: na on the first two bars, then
    # 10 + 12 + 11 = 33 over 3, 12 + 11 + 15 = 38 over 3, and so on.
    "loop-binder": (
        oracle.LOOP_REFERENCE, ("picked",), lambda rows, table: oracle.column(rows),
        ((3, None), (3, None), (3, 33), (3, 38), (3, 40), (3, 47),
         (3, 45), (3, 48), (3, 50), (3, 53), (3, 58), (3, 57),
         (3, 66), (3, 65), (3, 70), (3, 73), (3, 75), (3, 78)),
    ),
    # ``int q = 7`` inside ``if close > open``: the call runs on the rising
    # bars only (0, 1, 3, 5, 7, 8, 10, 12, 14, 15, 17) and is given their
    # closes (10, 12, 15, 18, 17, 20, 22, 25, 24, 28, 27). The seventh of them
    # is bar 10; every other bar leaves ``out`` na.
    "block-local": (
        oracle.RISING_BAR_REFERENCE, ("gated",), lambda rows, table: oracle.column(rows),
        ((7, None), (7, None), (7, None), (7, None), (7, None), (7, None),
         (7, None), (7, None), (7, None), (7, None), (7, 114), (7, None),
         (7, 129), (7, None), (7, 141), (7, 154), (7, None), (7, 163)),
    ),
}


@pytest.mark.parametrize(
    "helper_body",
    [
        (
            "    float out = na\n"
            "    for q = 1 to 3\n"
            "        out := ta.sma(close, q)\n"
            "    out"
        ),
        (
            "    float out = na\n"
            "    if close > open\n"
            "        int q = 7\n"
            "        out := ta.sma(close, q)\n"
            "    out"
        ),
        "    [q, z] = if true\n        [7, 8]\n    else\n        [8, 7]\n    ta.sma(close, q)",
    ],
    ids=["loop-binder", "block-local", "tuple-binder"],
)
def test_callable_parameter_rebinding_fences_literal_specialization(
    helper_body: str, request: pytest.FixtureRequest,
) -> None:
    source = (
        '//@version=6\nstrategy("rebound helper parameter")\n'
        "var int p = 5\n"
        "requested(int q) =>\n"
        + helper_body
        + "\nobserved = requested(p)\n"
    )

    case = request.node.callspec.id
    if case == "tuple-binder":
        with pytest.raises(CompileError) as caught:
            transpile(source, filename="tuple-binder.pine")

        [diagnostic] = caught.value.diagnostics
        # TradingView refuses the second declaration, too (CE10095).
        assert diagnostic.code == "PF-E2140"
        assert diagnostic.message == (
            '"q" is already defined in this scope. Use another name, '
            "or write := to change the value of an existing variable.")
        assert diagnostic.level is Level.ERROR
        assert diagnostic.phase is Phase.ANALYZER
        assert diagnostic.location.file == "tuple-binder.pine"
        assert (diagnostic.location.line, diagnostic.location.col) == (5, 5)
        return

    reference, members, column, windows = REBOUND_LENGTHS[case]
    # The table first, against a constant-length call on the same clock.
    fixed = _per_bar(transpile(reference), members, f"constant_length_{case}")
    oracle.assert_per_bar(
        column(fixed, windows), windows, "the constant-length reference")

    observed = _per_bar(transpile(source), ("observed",), f"rebound_{case}")
    oracle.assert_per_bar(oracle.column(observed), windows, "requested(p)")


# TradingView requires a simple length for ta.rma. A price makes a length
# series, while a float literal still reaches the constructor check.
_SERIES_LENGTH = "'ta.rma' with a series argument for simple parameter 'length'"


@pytest.mark.parametrize(
    "binding, message",
    [
        ("var int pivotLength = 5\npivotLength := close > open ? 6 : 7", _SERIES_LENGTH),
        ("var int pivotLength = int(close)", _SERIES_LENGTH),
        ("var pivotLength = 5.0", "Unsupported TA constructor length"),
        ("var float pivotLength = 5", "Unsupported TA constructor length"),
    ],
    ids=[
        "reassigned",
        "dynamic-initializer",
        "inferred-float-literal",
        "declared-float",
    ],
)
def test_nonimmutable_persistent_lengths_remain_rejected(binding: str, message: str) -> None:
    # ``ta.rma``: a constructor-sized call with no series-length lowering
    # (``_FENCED_CALL``). The binding keeps its spelling.
    source = f"""//@version=6
strategy("persistent length guard")
{binding}
average = ta.rma(close, pivotLength)
"""

    with pytest.raises(CompileError) as caught:
        transpile(source)
    assert message in str(caught.value)


def test_same_spelled_callable_var_does_not_capture_global_literal() -> None:
    source = """//@version=6
strategy("persistent length shadow guard")
var int pivotLength = 5
readAverage() =>
    var int pivotLength = 7
    ta.rma(close, pivotLength)
average = readAverage()
"""

    with pytest.raises(CompileError, match="Unsupported TA constructor length"):
        transpile(source)


def test_same_spelled_block_local_does_not_capture_global_literal() -> None:
    source = """//@version=6
strategy("persistent block length shadow guard")
var int pivotLength = 5
if close > open
    int pivotLength = int(close)
    average = ta.rma(close, pivotLength)
"""

    with pytest.raises(CompileError) as caught:
        transpile(source)
    assert _SERIES_LENGTH in str(caught.value)


def test_same_spelled_loop_binder_does_not_capture_global_literal() -> None:
    source = """//@version=6
strategy("persistent loop length shadow guard")
var int pivotLength = 5
for pivotLength = 1 to int(close)
    average = ta.rma(close, pivotLength)
"""

    with pytest.raises(CompileError) as caught:
        transpile(source)
    assert _SERIES_LENGTH in str(caught.value)


@pytest.mark.parametrize(
    "request_call",
    [
        'request.security(syminfo.tickerid, "60", ta.sma(close, L))',
        'request.security_lower_tf(syminfo.tickerid, "1", ta.sma(close, L))',
    ],
    ids=["direct", "lower-tf"],
)
def test_requested_context_admits_only_proven_stable_var_literal_ctor(
    request_call: str,
) -> None:
    source = (
        '//@version=6\nstrategy("requested stable literal")\n'
        + "var int L = 5\n"
        + f"requested = {request_call}\n"
    )

    cpp = transpile(source)
    initializers = _constructor_initializers(cpp)
    assert re.search(r"_ta_sma_\d+\(5\)", initializers)
    assert re.search(r"_sec\d+__ta_sma_\d+\(5\)", initializers)
    assert "PineFixedSma(1)" not in cpp
    assert not re.search(r"_ta_sma_\d+\(1\)", cpp)
    assert not re.search(r"_sec\d+__ta_sma_\d+\(1\)", cpp)
    compile_cpp(
        cpp,
        label=(
            "stable-var-requested-"
            f"{request_call.startswith('request.security_lower_tf')}"
        ),
    )


def test_requested_helper_gets_the_bound_length() -> None:
    source = '''//@version=6
strategy("requested stable literal helper fence")
requestedSma(src, length) => ta.sma(src, length)
var int L = 5
requested = request.security(
    syminfo.tickerid, "60", requestedSma(close, L))
'''

    assert re.search(r"_ta_sma_\d+\(5\)", _constructor_initializers(transpile(source)))


def test_requested_global_literal_is_not_a_functions_parameter() -> None:
    source = '''//@version=6
strategy("Requested global")
shadow(int L) => L
var int L = 5
requested = request.security(syminfo.tickerid, "60", ta.sma(close, L))
'''
    assert re.search(r"_sec\d+__ta_sma_\d+\(5\)", _constructor_initializers(transpile(source)))


# The length the request reads on each of the eighteen bars, and the sum of that
# many closes; None while there are fewer.
REQUESTED_WINDOWS = {
    # 6 on a rising bar, 7 on a falling one.
    "reassigned": (
        (6, None), (6, None), (7, None), (6, None), (7, None), (6, 80),
        (7, 93), (6, 88), (6, 97), (7, 113), (6, 106), (7, 125),
        (6, 119), (7, 140), (6, 127), (6, 139), (7, 162), (6, 148)),
    "history": (
        (5, None), (5, None), (5, None), (5, None), (5, 62), (5, 70),
        (5, 71), (5, 77), (5, 82), (5, 84), (5, 88), (5, 94),
        (5, 102), (5, 103), (5, 111), (5, 117), (5, 121), (5, 123)),
}


@pytest.mark.parametrize(
    "boundary",
    [
        "var int L = 5\nL := close > open ? 6 : 7",
        "var int L = 5\nprior = L[1]",
    ],
    ids=["reassigned", "history"],
)
def test_requested_context_reads_an_unadmitted_literal_on_every_bar(
    boundary: str, request: pytest.FixtureRequest,
) -> None:
    # The request has the chart's own timeframe, so its bars are the chart's.
    # Recorded on TradingView: a length in a request counts the requested
    # bars, and one kept in a ``var`` is the one set on the same bar.
    source = f'''//@version=6
strategy("requested persistent length")
{boundary}
float requested = request.security(syminfo.tickerid, "1", ta.sma(close, L))
'''

    cpp = transpile(source)
    # No constructor takes the declaration's literal. The reset of the copy
    # works out the length that nothing writes again.
    assert not re.search(r"_ta_sma_\d+\(5\)", cpp)

    case = request.node.callspec.id
    windows = REQUESTED_WINDOWS[case]
    fixed = _per_bar(
        transpile(oracle.EVERY_BAR_REFERENCE), oracle.EVERY_BAR_MEMBERS,
        "constant_length_reference")
    oracle.assert_per_bar(
        oracle.scheduled(fixed, windows), windows, "ta.sma(close, <constant>)")
    observed = _per_bar(cpp, ("requested",), f"requested_{case}")
    oracle.assert_per_bar(oracle.column(observed), windows, "the request")


def test_input_backed_parameter_keeps_override_aware_reset() -> None:
    source = """//@version=6
strategy("input parameter boundary")
readPivot(int length) =>
    ta.pivothigh(high, length, length)
pivotLength = input.int(5, "Pivot Length", minval=1)
highPivot = readPivot(pivotLength)
"""

    cpp = transpile(source)
    initializers = _constructor_initializers(cpp)
    assert re.search(r"_ta_pivothigh_\d+\(5, 5\)", initializers)
    assert (
        'ta::PivotHigh(get_input_int("Pivot Length", 5), '
        'get_input_int("Pivot Length", 5))'
    ) in cpp
    compile_cpp(cpp, label="stable-var-input-parameter-boundary")


def test_literal_parameter_keeps_existing_static_constructor_path() -> None:
    source = """//@version=6
strategy("literal parameter boundary")
readPivot(int length) =>
    ta.pivotlow(low, length, length)
lowPivot = readPivot(5)
"""

    cpp = transpile(source)
    assert re.search(
        r"_ta_pivotlow_\d+\(5, 5\)", _constructor_initializers(cpp)
    )
    assert "get_input_int(" not in cpp
    compile_cpp(cpp, label="stable-var-literal-parameter-boundary")
