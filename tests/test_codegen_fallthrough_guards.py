"""Defensive-guard regression tests for codegen silent fallthroughs (Phase B / F2.*).

Each codegen dispatch site below used to ``return "0"`` / ``return ""`` on an
unknown namespace member or collection method, silently emitting wrong C++ for
valid-looking Pine. These paths are all rejected upstream by
``support_checker`` (or, for the TA-name case, are reachable only via an
internal codegen invariant violation), so the guards are pure safety nets — but
they must *raise* loudly rather than emit garbage if they ever fire.

The constructs are unreachable from a transpile of valid Pine (the analyzer
rejects them first), so these tests construct the minimal AST nodes directly and
invoke the relevant codegen visit method, mirroring the analyzer unit tests.
"""

import pytest

from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.codegen import CodeGen
from pineforge_codegen.ast_nodes import (
    FuncCall,
    Identifier,
    MemberAccess,
)
from pineforge_codegen.diagnostic_codes import render_diagnostic
from pineforge_codegen.errors import CompileError, Level, Phase, SourceLocation


def _codegen() -> CodeGen:
    """Build a CodeGen bound to a minimal valid-strategy context.

    We need a real ``AnalyzerContext`` to instantiate ``CodeGen``; the synthetic
    AST nodes used below are then fed directly to individual visit methods,
    bypassing the analyzer (which would reject them upstream — that is exactly
    why the codegen guard is defensive).
    """
    src = '//@version=6\nstrategy("T")\nplot(close)\n'
    tokens = Lexer(src).tokenize()
    ast = Parser(tokens, source=src).parse()
    ctx = Analyzer(ast).analyze()
    return CodeGen(ctx)


GUARD_FILE = "guards.pine"


def _at(col: int) -> SourceLocation:
    """A position on line 3 of the script a synthetic node stands for."""
    return SourceLocation(file=GUARD_FILE, line=3, col=col, end_col=col + 1)


def _assert_located_refusal(visit, code: str, args: dict, at: SourceLocation) -> None:
    """``visit()`` refuses the construct with one located codegen error.

    The diagnostic is the catalog entry ``code`` rendered with ``args``, at
    the construct's first token, and no ValueError escapes."""
    try:
        visit()
    except CompileError as error:
        diagnostic, = error.diagnostics
    except ValueError as error:
        pytest.fail(f"a ValueError escaped: {error}")
    else:
        pytest.fail("no CompileError was raised")
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.CODEGEN
    assert diagnostic.code == code
    assert (diagnostic.message, diagnostic.hint) == render_diagnostic(code, args)
    location = diagnostic.location
    assert (location.file, location.line, location.col) == (at.file, at.line, at.col)


# --- F2.1: timeframe.<unknown> member access ---------------------------------


def test_unknown_timeframe_member_raises():
    cg = _codegen()
    # x = timeframe.bogus
    node = MemberAccess(
        object=Identifier(name="timeframe", loc=_at(5)), member="bogus", loc=_at(14),
    )
    _assert_located_refusal(
        lambda: cg._visit_member_access(node),
        "PF-E5036", {"name": "timeframe.bogus"}, _at(5),
    )


def test_known_timeframe_member_still_ok():
    """Sanity: a real timeframe member must NOT raise (guard is narrow)."""
    cg = _codegen()
    node = MemberAccess(object=Identifier(name="timeframe"), member="period")
    # expectation corrected: script_tf_ -> its text in version 6, because TradingView,
    # recorded, gives a single day, week or month its number.
    assert cg._visit_member_access(node) == "::_pf_period_text(script_tf_)"


# --- F2.2: syminfo.<unknown> member access -----------------------------------


def test_unknown_syminfo_member_raises():
    cg = _codegen()
    # x = syminfo.bogus
    node = MemberAccess(
        object=Identifier(name="syminfo", loc=_at(5)), member="bogus", loc=_at(12),
    )
    _assert_located_refusal(
        lambda: cg._visit_member_access(node),
        "PF-E1081", {"member": "bogus"}, _at(5),
    )


def test_known_syminfo_member_still_ok():
    cg = _codegen()
    node = MemberAccess(object=Identifier(name="syminfo"), member="mintick")
    # Should resolve to whatever SYMINFO_MEMBER_MAP maps mintick to, not raise.
    assert cg._visit_member_access(node)  # non-empty, no exception


# --- F2.3: strategy.<unknown>(...) call catch-all ----------------------------


def test_unknown_strategy_call_raises():
    cg = _codegen()
    # strategy.bogus()
    node = FuncCall(
        callee=MemberAccess(
            object=Identifier(name="strategy", loc=_at(1)), member="bogus", loc=_at(9),
        ),
        args=[],
        loc=_at(15),
    )
    _assert_located_refusal(
        lambda: cg._visit_strategy_call("bogus", node),
        "PF-E1045", {"name": "bogus"}, _at(1),
    )


# --- F2.4: bare barssince(...) -----------------------------------------------


def test_bare_barssince_call_raises():
    cg = _codegen()
    # x = barssince()
    node = FuncCall(callee=Identifier(name="barssince", loc=_at(5)), args=[], loc=_at(14))
    _assert_located_refusal(
        lambda: cg._visit_func_call(node),
        "PF-E1040", {}, _at(5),
    )


# --- F2.5: array / map unknown method ----------------------------------------


def _method_call(receiver: str) -> FuncCall:
    """``<receiver>.bogus()`` at the start of the line."""
    return FuncCall(
        callee=MemberAccess(
            object=Identifier(name=receiver, loc=_at(1)), member="bogus",
            loc=_at(len(receiver) + 2),
        ),
        args=[],
        loc=_at(len(receiver) + 7),
    )


# expectation corrected: a ValueError -> a refusal at its place, in both rows, because
# "an emitter fallback must raise an internal error that the translator turns into a
# located PF-E refusal" (CLAUDE.md, "Emission invariant").
def test_unknown_array_method_raises():
    cg = _codegen()
    _assert_located_refusal(
        lambda: cg._array_method_expr("arr", "bogus", [], node=_method_call("arr")),
        "PF-E1056", {"name": "bogus"}, _at(1),
    )


def test_unknown_map_method_raises():
    cg = _codegen()
    _assert_located_refusal(
        lambda: cg._map_param_method_expr("m", "bogus", [], None, _method_call("m")),
        "PF-E1057", {"name": "bogus"}, _at(1),
    )


# --- F2.6: malformed TA member name ------------------------------------------


class _FakeTASite:
    """Minimal stand-in for TACallSite carrying only the member_name field used
    by ``_ta_name_from_site``. A real site always follows the
    ``_ta_<name>_<n>`` convention; a shorter name is an internal-bug signal."""

    def __init__(self, member_name: str) -> None:
        self.member_name = member_name


def test_malformed_ta_member_name_raises():
    cg = _codegen()
    # "_ta".split("_") == ['', 'ta'] -> 2 parts -> malformed branch.
    with pytest.raises(ValueError, match=r"malformed TA member name"):
        cg._ta_name_from_site(_FakeTASite("_ta"))


def test_well_formed_ta_member_name_ok():
    cg = _codegen()
    assert cg._ta_name_from_site(_FakeTASite("_ta_rsi_1")) == "rsi"
    assert cg._ta_name_from_site(_FakeTASite("_ta_vwap_bands_2")) == "vwap_bands"
