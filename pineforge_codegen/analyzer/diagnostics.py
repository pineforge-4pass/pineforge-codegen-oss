"""Error / warning emission and diagnostic-string helpers for the analyzer.

The historic ``analyzer.py`` had a small cluster of helpers that
all dealt with one concern: turning a problem the analyzer noticed
into a ``Diagnostic`` (warning) or ``CompileError`` (fatal), with
useful source locations and rough printable forms of expressions.
This mixin collects them in one place. ``Analyzer`` mixes
``DiagnosticsHelper`` in alongside the other analyzer mixins.

Mixin contract -- host class must provide the following attributes:

- ``self._diagnostics`` (``list[Diagnostic]``): warning sink that
  ``_warn`` appends to. Errors are raised as ``CompileError`` and
  do not pass through this list.
- ``self._filename`` (``str``): file name used as the fallback
  ``SourceLocation`` when a caller does not pass one.
- ``self._symbols`` (``SymbolTable``): consulted by
  ``_warn_if_unknown_source_id`` to skip the warning when the
  identifier is a user-defined series variable.

The mixin avoids importing from ``base.py`` to stay free of import
cycles. ``BAR_FIELDS`` and ``tv_input_choices`` come from sibling
modules, mirroring how the host class consumes them.
"""

from __future__ import annotations

from ..ast_nodes import (
    ASTNode, BinOp, BoolLiteral, FuncCall, Identifier, MemberAccess,
    NaLiteral, NumberLiteral, StringLiteral, Subscript, Ternary, TupleLiteral,
    UnaryOp,
)
from ..dialects import unit_period_source
from ..errors import CompileError, Diagnostic, Level, Phase, SourceLocation
from ..operator_chains import as_written, chain_operands
from ..pine_spelling import input_binding_names, is_input_call, pine_string_literal
from .. import tv_input_choices as tv_in
from .tables import BAR_FIELDS


class DiagnosticsHelper:
    """Diagnostic emission + location + expression-stringification helpers.

    Mixed into ``Analyzer``; not meant to be instantiated standalone.
    The methods here are the only path the analyzer uses to record a
    warning or raise a compile error, so keeping them together makes
    the diagnostic surface easy to audit.
    """

    def _error(self, message: str, loc: SourceLocation | None = None,
               hint: str | None = None) -> None:
        """Raise a compile error."""
        if loc is None:
            loc = SourceLocation(file=self._filename, line=1, col=1, end_col=1)
        diag = Diagnostic(
            level=Level.ERROR,
            phase=Phase.ANALYZER,
            location=loc,
            message=message,
            hint=hint,
        )
        raise CompileError([diag])

    def _warn(self, message: str, loc: SourceLocation | None = None) -> None:
        """Record a warning diagnostic."""
        if loc is None:
            loc = SourceLocation(file=self._filename, line=1, col=1, end_col=1)
        diag = Diagnostic(
            level=Level.WARNING,
            phase=Phase.ANALYZER,
            location=loc,
            message=message,
        )
        self._diagnostics.append(diag)

    def _input_diag_loc(self, node: FuncCall, expr: ASTNode | None) -> SourceLocation:
        if expr is not None and getattr(expr, "loc", None):
            return expr.loc
        if node.loc:
            return node.loc
        return SourceLocation(file=self._filename, line=1, col=1, end_col=1)

    def _warn_if_unknown_source_id(
        self, name: str, expr: ASTNode, node: FuncCall,
    ) -> None:
        if name in tv_in.INPUT_SOURCE_SERIES_IDS or name in BAR_FIELDS:
            return
        sym = self._symbols.resolve(name)
        if sym is not None and getattr(sym, "is_series", False):
            return
        loc = self._input_diag_loc(node, expr)
        self._warn(
            f"input defval '{name}' is not a known chart series (open, high, low, close, …); "
            "verify spelling or use a series variable.",
            loc,
        )

    # Non-atomic node kinds whose serialized infix form must be parenthesized
    # when used as an operand, so the string re-parses to the SAME tree. A TA
    # ctor-arg string produced here is later re-parsed and lowered by the
    # codegen (``_runtime_ctor_arg_for_reset``); a flattened ``(a - b) / c``
    # would otherwise silently reassociate under C++ precedence.
    _NONATOMIC_EXPR_NODES = (BinOp, UnaryOp, Ternary)

    def _input_binding_name(self, node: FuncCall) -> str | None:
        """The declared name an untitled global-scope input call is keyed by
        (``pine_spelling.input_binding_names``), or None. Every input takes its
        title as argument #2 or ``title=``."""
        if len(node.args) > 1 or "title" in node.kwargs:
            return None
        names = getattr(self, "_input_binding_names_cache", None)
        if names is None:
            names = input_binding_names(self._ast.body)
            self._input_binding_names_cache = names
        return names.get(id(node))

    # Set while a message quotes an expression (``_quote``).
    _quoting = False

    def _quote(self, node: ASTNode) -> str:
        """``node`` for a message: ``_expr_to_str`` with every operation as the
        script wrote it, not as it is worked out (``left_grouping``)."""
        self._quoting = True
        try:
            return self._expr_to_str(node)
        finally:
            self._quoting = False

    def _operand_to_str(self, node: ASTNode) -> str:
        s = self._expr_to_str(node)
        if isinstance(node, self._NONATOMIC_EXPR_NODES):
            return f"({s})"
        return s

    def _expr_to_str(self, node: ASTNode) -> str:
        """Convert an expression node to a string that re-parses to the same
        tree (grouping preserved for non-atomic operands)."""
        if isinstance(node, NumberLiteral):
            return str(node.value)
        if isinstance(node, StringLiteral):
            return pine_string_literal(node.value)
        if isinstance(node, BoolLiteral):
            return "true" if node.value else "false"
        if isinstance(node, NaLiteral):
            return "na"
        if isinstance(node, Identifier):
            return node.name
        if isinstance(node, MemberAccess):
            return (unit_period_source(node)
                    or f"{self._expr_to_str(node.object)}.{node.member}")
        if isinstance(node, BinOp):
            (_, first), *rest = chain_operands(as_written(node) if self._quoting else node)
            return self._operand_to_str(first) + "".join(
                f" {op} {self._operand_to_str(operand)}" for op, operand in rest)
        if isinstance(node, UnaryOp):
            operand = self._operand_to_str(node.operand)
            return f"{node.op} {operand}" if node.op == "not" else f"{node.op}{operand}"
        if isinstance(node, FuncCall):
            args = [self._expr_to_str(a) for a in node.args]
            if is_input_call(node):
                # The codegen reads an inline input's title, defval and bounds
                # back from this spelling; without its keyword arguments
                # ``input.int(defval=9, title="fast")`` would become
                # ``input.int()``. An untitled call a declaration names (a
                # ``var`` initializer's) is keyed by that name, spelled title=.
                args += [f"{k}={self._expr_to_str(v)}" for k, v in node.kwargs.items()]
                bound = self._input_binding_name(node)
                if bound is not None:
                    args.append(f"title={pine_string_literal(bound)}")
            callee_str = self._expr_to_str(node.callee)
            return f"{callee_str}({', '.join(args)})"
        if isinstance(node, TupleLiteral):
            return "[" + ", ".join(self._expr_to_str(e) for e in node.elements) + "]"
        if isinstance(node, Subscript):
            return f"{self._expr_to_str(node.object)}[{self._expr_to_str(node.index)}]"
        if isinstance(node, Ternary):
            return f"{self._operand_to_str(node.condition)} ? {self._operand_to_str(node.true_val)} : {self._operand_to_str(node.false_val)}"
        return "<?>"
