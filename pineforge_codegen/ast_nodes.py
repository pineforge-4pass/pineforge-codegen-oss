"""AST node definitions for PineScript v6."""

from dataclasses import dataclass, field
from typing import Any

from pineforge_codegen.errors import SourceLocation
from pineforge_codegen.source_dialect import LoopRules, SourceDialect


# A MemberAccess (a field, or a method call's callee) written straight after a
# history reference, ``c[1].v`` / ``b[1].get_top()``: TradingView refuses it
# (CE10011 / CE10010) and takes ``(c[1]).v``, which parses to the same nodes.
# Set by the parser, refused by the support checker.
HISTORY_MEMBER_ANNOTATION = "pf_history_member"

# A Subscript written straight after another one, ``a[1][0]``: TradingView
# refuses it (CE10156) and takes ``(a[1])[0]``, which parses to the same nodes.
# Set by the parser, refused by the collection history checker.
SECOND_BRACKET_ANNOTATION = "pf_second_bracket"

# An IfStmt the script writes as ``else if``: it belongs to the ``if`` above
# it, one statement with it, while an ``if`` alone in an ``else`` block is a
# statement of its own. Both parse to an IfStmt in ``else_body``.
ELSE_IF_ANNOTATION = "pf_else_if"

# A loop behind ``=`` or ``:=``, whose value a variable takes. The parser sets it
# to None, and the analyzer to the TypeSpec of what the loop leaves, unless that
# is a number.
LOOP_VALUE_ANNOTATION = "pf_loop_value"


# ---------------------------------------------------------------------------
# Base class
# ---------------------------------------------------------------------------

@dataclass
class ASTNode:
    """Base class for all AST nodes.

    *loc* carries the source span that produced this node; it is always set by
    the new parser but defaults to None so that old code (Tasks 4-6 are still
    pending) does not immediately break.

    *annotations* is an open-ended dict used by later compiler phases (type
    inference, optimiser, etc.) to attach arbitrary metadata without touching
    the node definition.
    """
    loc: SourceLocation | None = field(default=None, compare=False)
    annotations: dict | None = field(default=None, compare=False)


class ArgOrder:
    """The written order of a call's positional and keyword arguments.

    It holds the same nodes as the call's ``args`` and ``kwargs``.  It is not a
    list, tuple or dict and has no ``__dict__``, so the generic AST walkers,
    which descend into those, do not visit every argument a second time: the
    second visit doubled the work at each nested call, and ``f(f(f(...)))``
    cost 2**depth.
    """

    __slots__ = ("nodes",)

    def __init__(self, nodes) -> None:
        self.nodes = tuple(nodes)

    def __iter__(self):
        return iter(self.nodes)

    def __len__(self) -> int:
        return len(self.nodes)

    def __getstate__(self):
        # Protocols 0 and 1 require explicit opt-in to pickling slots.
        return super().__getstate__()


# ---------------------------------------------------------------------------
# Top-level / structural nodes
# ---------------------------------------------------------------------------

@dataclass
class Program(ASTNode):
    body: list = field(default_factory=list)
    version: int | None = None
    dialect: SourceDialect | None = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        if self.dialect is None:
            self.dialect = SourceDialect.bind(self.version)


@dataclass
class StrategyDecl(ASTNode):
    args: list = field(default_factory=list)
    kwargs: dict = field(default_factory=dict)


@dataclass
class ImportStmt(ASTNode):
    """``import <user>/<name>/<version> [as <alias>]``.

    ``path`` is ``user/name/version``; ``user``, ``name``, ``version`` and
    ``alias`` stay None when the line does not have that form, and ``path``
    is then the line's tokens as written.
    """
    path: str = ""
    user: str | None = None
    name: str | None = None
    version: int | None = None
    alias: str | None = None


# ---------------------------------------------------------------------------
# Declaration / assignment nodes
# ---------------------------------------------------------------------------

@dataclass
class VarDecl(ASTNode):
    """Variable declaration: [var|varip] [type] name = value"""
    name: str = ""
    value: Any = None
    is_var: bool = False
    is_varip: bool = False
    type_hint: str | None = None


@dataclass
class Assignment(ASTNode):
    """Reassignment / compound assignment: target <op> value.

    *op* is one of:  ``:=``  ``+=``  ``-=``  ``*=``  ``/=``  ``%=``
    *target* is an expression (Identifier, Subscript, MemberAccess, …).
    """
    target: Any = None
    op: str = ":="
    value: Any = None


@dataclass
class TupleAssign(ASTNode):
    """[a, b, c] = expr"""
    names: list[str] = field(default_factory=list)
    value: Any = None


# ---------------------------------------------------------------------------
# Control-flow nodes
# ---------------------------------------------------------------------------

@dataclass
class IfStmt(ASTNode):
    condition: Any = None
    body: list = field(default_factory=list)
    else_body: list = field(default_factory=list)


@dataclass
class ForStmt(ASTNode):
    """for var = start to end [by step]"""
    var: str = ""
    start: Any = None
    end: Any = None
    step: Any | None = None
    body: list = field(default_factory=list)
    rules: LoopRules = field(default_factory=LoopRules, compare=False, repr=False)


@dataclass
class ForInStmt(ASTNode):
    """for x in iterable  /  for [a, b] in iterable"""
    var: str | None = None          # single variable name, or None if destructured
    vars: list[str] | None = None   # destructured variable names [a, b]
    iterable: ASTNode | None = None
    body: list = field(default_factory=list)


@dataclass
class WhileStmt(ASTNode):
    condition: Any = None
    body: list = field(default_factory=list)


@dataclass
class SwitchStmt(ASTNode):
    expr: Any | None = None
    cases: list = field(default_factory=list)   # list of (expr|None, body_stmts)
    default_body: list = field(default_factory=list)


@dataclass
class BreakStmt(ASTNode):
    pass


@dataclass
class ContinueStmt(ASTNode):
    pass


# ---------------------------------------------------------------------------
# Function definition
# ---------------------------------------------------------------------------

@dataclass
class FuncDef(ASTNode):
    name: str = ""
    params: list[str] = field(default_factory=list)
    body: list = field(default_factory=list)
    is_single_expr: bool = False


# ---------------------------------------------------------------------------
# Expression wrapper (statement context)
# ---------------------------------------------------------------------------

@dataclass
class ExprStmt(ASTNode):
    expr: Any = None


# ---------------------------------------------------------------------------
# Expression nodes
# ---------------------------------------------------------------------------

@dataclass
class BinOp(ASTNode):
    """Binary operation.  Field order: left, op, right."""
    left: Any = None
    op: str = ""
    right: Any = None


@dataclass
class UnaryOp(ASTNode):
    op: str = ""
    operand: Any = None


@dataclass
class Ternary(ASTNode):
    condition: Any = None
    true_val: Any = None
    false_val: Any = None


@dataclass
class FuncCall(ASTNode):
    """Function / method call.

    *callee* is an expression node — typically an Identifier (``foo``) or a
    MemberAccess (``strategy.entry``).  The old ``name`` + ``namespace`` split
    is replaced by a single expression so that arbitrary call targets are
    representable.
    """
    callee: Any = None
    args: list = field(default_factory=list)
    kwargs: dict = field(default_factory=dict)


@dataclass
class Subscript(ASTNode):
    """History referencing / index access: expr[offset]"""
    object: Any = None
    index: Any = None


@dataclass
class Identifier(ASTNode):
    name: str = ""


@dataclass
class MemberAccess(ASTNode):
    object: Any = None
    member: str = ""


@dataclass
class TypeAnnotation(ASTNode):
    """Type name used as an expression node (e.g. in cast syntax)."""
    type_name: str = ""


# ---------------------------------------------------------------------------
# Literal nodes
# ---------------------------------------------------------------------------

@dataclass
class NumberLiteral(ASTNode):
    value: int | float = 0


@dataclass
class StringLiteral(ASTNode):
    value: str = ""


@dataclass
class BoolLiteral(ASTNode):
    value: bool = False


@dataclass
class NaLiteral(ASTNode):
    pass


@dataclass
class ColorLiteral(ASTNode):
    """Hex colour literal: ``#rrggbb`` or ``#rrggbbaa``."""
    value: str = ""


@dataclass
class TupleLiteral(ASTNode):
    """[a, b, c] tuple literal used in function returns."""
    elements: list = field(default_factory=list)


# ---------------------------------------------------------------------------
# User-Defined Type (UDT) nodes
# ---------------------------------------------------------------------------

@dataclass
class TypeField:
    """One field in a type declaration: [varip] type name [= default]"""
    type_name: str = ""
    name: str = ""
    default: ASTNode | None = None
    is_varip: bool = False

@dataclass
class TypeDecl(ASTNode):
    """type MyType\n    float field = default"""
    name: str = ""
    fields: list = field(default_factory=list)  # list of TypeField

@dataclass
class EnumDecl(ASTNode):
    """User-defined enum (derived type). Members are ordered; optional RHS per field.

    TradingView allows `member = <expr>` so field “payload” (titles, IANA strings, …)
    is separate from the member’s ordinal — the language type is still the enum, not
    the RHS type.
    """
    name: str = ""
    members: list = field(default_factory=list)  # list of str (declaration order)
    member_values: dict[str, ASTNode] = field(default_factory=dict)

@dataclass
class MethodDef(ASTNode):
    """method myMethod(self, param) => body"""
    name: str = ""
    type_name: str = ""       # the type this method belongs to
    params: list = field(default_factory=list)  # list of str (first is self)
    body: list = field(default_factory=list)
    is_single_expr: bool = False
