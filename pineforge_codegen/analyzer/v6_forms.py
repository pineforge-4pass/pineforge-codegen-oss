"""Validate version-specific forms before analysis discards authored syntax."""

from __future__ import annotations

from ..ast_nodes import (
    ASTNode, FuncCall, FuncDef, Identifier, MemberAccess, MethodDef,
    Program, StringLiteral, VarDecl,
)
from ..diagnostic_codes import render_diagnostic
from ..errors import CompileError, Diagnostic, Level, Phase, SourceLocation
from ..library_inline import is_source_form
from ..limits import TimeBudget, syntax_children
from ..pine_spelling import expr_start


def _refuse(code: str, node: ASTNode, filename: str,
            location: SourceLocation | None = None) -> None:
    message, hint = render_diagnostic(code, {})
    raise CompileError([Diagnostic(
        level=Level.ERROR,
        phase=Phase.ANALYZER,
        location=location or node.loc or SourceLocation(filename, 1, 1, 1),
        message=message,
        hint=hint,
    )])


def _callee_name(node: FuncCall) -> str | None:
    callee = node.callee
    if isinstance(callee, Identifier):
        return callee.name
    if isinstance(callee, MemberAccess) and isinstance(callee.object, Identifier):
        return f"{callee.object.name}.{callee.member}"
    return None


def _check_call(node: FuncCall, filename: str) -> None:
    """The default of a date input is a constant. A timestamp() with a time zone
    and numbers isn't one."""
    if _callee_name(node) != "input.time":
        return
    default = node.kwargs.get("defval", node.args[0] if node.args else None)
    if (isinstance(default, FuncCall)
            and _callee_name(default) == "timestamp"
            and len(default.args) + len(default.kwargs) > 1
            and ("timezone" in default.kwargs
                 or (default.args and isinstance(default.args[0], StringLiteral)))):
        _refuse("PF-E2090", expr_start(default), filename)


def validate_v6_forms(program: Program, filename: str,
                      budget: TimeBudget | None = None) -> None:
    """Inspect every written value, including ignored visual arguments."""
    if not is_source_form(program):
        return
    stack = [program]
    while stack:
        node = stack.pop()
        if budget is not None:
            budget.check(node.loc, Phase.ANALYZER)
        if not is_source_form(node):
            continue
        notes = node.annotations or {}
        if isinstance(node, (VarDecl, FuncDef, MethodDef)):
            for name, location in notes.get("declaration_names", ()):
                if name == "range":
                    _refuse("PF-E2092", node, filename, location)
        if isinstance(node, FuncCall):
            _check_call(node, filename)
        stack.extend(syntax_children(node))
        if isinstance(node, (FuncDef, MethodDef)):
            # Parameter defaults live in annotations rather than syntax fields.
            stack.extend(
                value for value in notes.get("param_defaults", ())
                if isinstance(value, ASTNode)
            )
