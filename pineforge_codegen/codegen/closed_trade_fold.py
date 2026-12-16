"""Recognise closed-trade reductions whose settled prefix can be reused.

Planning reads syntax and lexical bindings. Unproved scans keep their ordinary loop, and
names are mapped only after all of a candidate's proof checks have passed.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite

from ..analyzer.value_bindings import ValueBindings
from ..ast_nodes import (
    ASTNode, Assignment, BinOp, EnumDecl, ForInStmt, ForStmt, FuncCall,
    FuncDef, Identifier, IfStmt, ImportStmt, MemberAccess, MethodDef,
    NumberLiteral, Program, Subscript, TupleAssign, TypeDecl,
    UnaryOp, VarDecl,
)
from ..limits import MAX_NESTING_DEPTH, syntax_children
from ..signatures import (
    CLOSED_TRADE_ACCESSOR_METHODS, TRADE_ACCESSOR_FUNCTIONS,
    merge_kwargs_to_positional, trade_accessor_type,
)
from ..symbols import PineType
from .constant_values import ConstantResolver
from .tables import PINE_TYPE_TO_CPP


__all__ = ("FoldPlan", "plan_closed_trade_folds")

_NUMERIC = (PineType.INT, PineType.FLOAT)
_NUMBER_COMPARISONS = frozenset({">", ">=", "<", "<=", "==", "!="})


@dataclass(frozen=True)
class FoldPlan:
    """One direct top-level guard and its closed-trade loop."""

    index: int
    for_node_id: int
    accumulators: tuple[tuple[str, str], ...]
    locals: tuple[tuple[str, str, str], ...]
    stem: str

    # The private slot owns the lookup key's node without changing the record's
    # public fields, constructor, equality or ordering.
    __slots__ = (
        "index", "for_node_id", "accumulators", "locals", "stem", "_for_node",
    )


def _number(node: object) -> bool:
    return (
        isinstance(node, NumberLiteral)
        and (
            type(node.value) is int
            or (type(node.value) is float and isfinite(node.value))
        )
    )


def closed_trade_count(node: object) -> bool:
    return (
        isinstance(node, MemberAccess)
        and node.member == "closedtrades"
        and ValueBindings.namespace_name(node.object) == "strategy"
    )


def closed_trade_accessor(node: object) -> str | None:
    """Identify a registered closed row getter independently of its arguments."""
    if not isinstance(node, FuncCall) or not isinstance(node.callee, MemberAccess):
        return None
    member = node.callee.member
    if not closed_trade_count(node.callee.object) or member not in CLOSED_TRADE_ACCESSOR_METHODS:
        return None
    return member


def _request_call(node: object) -> bool:
    if not isinstance(node, FuncCall):
        return False
    callee = node.callee
    while isinstance(callee, MemberAccess):
        callee = callee.object
    return isinstance(callee, Identifier) and callee.name == "request"


class _ProgramIndex:
    """Name facts collected once, including callable parameter defaults."""

    def __init__(self, program: Program) -> None:
        self.bindings: dict[str, set[int]] = defaultdict(set)
        self.writes: dict[str, set[int]] = defaultdict(set)
        self.reads: Counter[str] = Counter()
        self.first_use: dict[str, int] = {}
        self.remote_reads: set[str] = set()
        self.history_reads: set[str] = set()
        self.names: set[str] = set()
        self.ambiguous_namespace = False
        self.declarations = {
            stmt.name: (position, stmt)
            for position, stmt in enumerate(program.body)
            if isinstance(stmt, VarDecl)
        }

        pending = [
            (stmt, position, None, False, False)
            for position, stmt in enumerate(program.body)
        ]
        while pending:
            node, position, parent, remote, history = pending.pop()
            if not isinstance(node, ASTNode):
                continue
            for attr in ("name", "var", "member", "alias"):
                name = getattr(node, attr, None)
                if isinstance(name, str):
                    self.names.add(name)
            for attr in ("names", "vars", "params", "members"):
                names = getattr(node, attr, None)
                if isinstance(names, (list, tuple)):
                    self.names.update(name for name in names if isinstance(name, str))
            if isinstance(node, FuncCall):
                self.names.update(node.kwargs)

            if isinstance(node, Identifier):
                self.reads[node.name] += 1
                self.first_use[node.name] = min(
                    position, self.first_use.get(node.name, position),
                )
                if remote:
                    self.remote_reads.add(node.name)
                if history:
                    self.history_reads.add(node.name)
                if node.name == "strategy" and not (
                    isinstance(parent, MemberAccess) and parent.object is node
                ):
                    self.ambiguous_namespace = True
            elif isinstance(node, VarDecl):
                self.bindings[node.name].add(id(node))
            elif isinstance(node, TupleAssign):
                for name in node.names:
                    self.bindings[name].add(id(node))
            elif isinstance(node, (FuncDef, MethodDef)):
                self.bindings[node.name].add(id(node))
                for name in node.params:
                    self.bindings[name].add(id(node))
            elif isinstance(node, ForStmt):
                self.bindings[node.var].add(id(node))
            elif isinstance(node, ForInStmt):
                for name in node.vars or ([node.var] if node.var else ()):
                    self.bindings[name].add(id(node))
            elif isinstance(node, ImportStmt):
                if node.alias:
                    self.bindings[node.alias].add(id(node))
            elif isinstance(node, (TypeDecl, EnumDecl)):
                self.bindings[node.name].add(id(node))
                if isinstance(node, TypeDecl):
                    self.names.update(field.name for field in node.fields)
                else:
                    self.names.update(node.members)

            if isinstance(node, Assignment):
                target = node.target
                while isinstance(target, (MemberAccess, Subscript)):
                    target = target.object
                if isinstance(target, Identifier):
                    self.writes[target.name].add(id(node))

            remote = remote or isinstance(node, (FuncDef, MethodDef)) or _request_call(node)
            pending.extend(
                (
                    child, position, node, remote,
                    history or (isinstance(node, Subscript) and child is node.object),
                )
                for child in syntax_children(node)
            )
            # Defaults are source expressions stored outside the syntax fields.
            # Other annotations may alias arguments or point back into the AST.
            if isinstance(node, (FuncDef, MethodDef)):
                pending.extend(
                    (default, position, node, True, False)
                    for default in ((node.annotations or {}).get("param_defaults") or ())
                    if isinstance(default, ASTNode)
                )

    def blocked(self) -> bool:
        return self.ambiguous_namespace or bool(self.bindings.get("strategy"))

    def stems(self):
        """Reserve whole families once, including the cursor and row locals."""
        taken = {match[0] for name in self.names if (match := re.match(r"_pf_ctf\d+_", name))}
        serial = 0
        while True:
            stem = f"_pf_ctf{serial}_"
            serial += 1
            if stem not in taken:
                yield stem


class _Bounds:
    """Prove integral affine bounds a*N + b, where N is the ledger size."""

    # The emitted cursor and count use int. Every intermediate expression
    # must fit that nonmissing range, not only the simplified result.
    _MAX_COUNT = (1 << 31) - 1

    def __init__(self, values: ConstantResolver):
        self.values = values
        self.terms: dict[int, tuple[int, int] | None] = {}

    def term(self, node, depth=0) -> tuple[int, int] | None:
        if depth > MAX_NESTING_DEPTH:
            return None
        node = self.values.immutable_source(node)
        key = id(node)
        if key not in self.terms:
            self.terms[key] = None  # an initializer cannot depend on itself
            term = self._term(node, depth)
            if term is not None:
                slope, offset = term
                if max(abs(offset), abs(slope * self._MAX_COUNT + offset)) <= self._MAX_COUNT:
                    self.terms[key] = term
        return self.terms[key]

    def _term(self, node, depth):
        if closed_trade_count(node):
            return 1, 0
        if isinstance(node, (UnaryOp, BinOp)) and node.op in ("+", "-"):
            sign = 1 if node.op == "+" else -1
            if isinstance(node, UnaryOp):
                left, right = (0, 0), self.term(node.operand, depth + 1)
            else:
                left = self.term(node.left, depth + 1)
                right = self.term(node.right, depth + 1)
            if left is None or right is None:
                return None
            return left[0] + sign * right[0], left[1] + sign * right[1]
        proof = self.values.expression(node)
        if proof is not None and proof.pine_type in _NUMERIC:
            value = proof.value
            if type(value) is int or (isfinite(value) and value.is_integer()):
                return 0, int(value)
        return None

    def positive_count(self, condition) -> bool:
        condition = self.values.immutable_source(condition)
        if not isinstance(condition, BinOp) or condition.op not in _NUMBER_COMPARISONS:
            return False
        left, right = self.term(condition.left), self.term(condition.right)
        if left is None or right is None:
            return False
        slope, offset = left[0] - right[0], left[1] - right[1]
        if condition.op == "!=":
            return slope != 0 and offset == 0
        if condition.op == "==":
            return False
        if condition.op in ("<", "<="):
            slope, offset = -slope, -offset
        # On integers the first true value is 1 for strict, 0 for inclusive.
        # Crossing it between N=0 and N=1 also proves a positive slope.
        threshold = int(condition.op in ("<", ">"))
        return offset < threshold <= offset + slope

    def full_scan(self, guard: IfStmt, loop: ForStmt) -> bool:
        return (self.positive_count(guard.condition)
                and self.term(loop.start) == (0, 0)
                and self.term(loop.end) == (1, -1)
                and (loop.step is None or self.term(loop.step) == (0, 1)))


class _Body:
    def __init__(self, loop: ForStmt, values: ConstantResolver) -> None:
        self.counter = loop.var
        self.values = values
        self.visible: dict[str, str] = {}
        self.locals: dict[str, tuple[VarDecl, str]] = {}
        self.reads: Counter[str] = Counter()
        self.updates: dict[str, set[int]] = defaultdict(set)
        self.counter_reads = 0

    def row_read(self, node) -> str | None:
        if isinstance(node, Identifier) and node.name in self.visible:
            self.reads[node.name] += 1
            return self.visible[node.name]
        member = closed_trade_accessor(node)
        if member is None:
            return None
        signature = TRADE_ACCESSOR_FUNCTIONS[f"strategy.closedtrades.{member}"].primary
        args = merge_kwargs_to_positional(signature, node.args, node.kwargs)
        if (len(node.args) + len(node.kwargs) != 1 or len(args) != 1
                or not isinstance(args[0], Identifier) or args[0].name != self.counter):
            return None
        self.counter_reads += 1
        return member

    def operand(self, node) -> PineType | None:
        """A row step may depend only on this row and fixed values."""
        member = self.row_read(node)
        if member is not None:
            return trade_accessor_type(member)
        proof = self.values.expression(self.values.immutable_source(node))
        return proof.pine_type if proof is not None else None

    def comparison(self, node) -> bool:
        if not isinstance(node, BinOp) or node.op not in _NUMBER_COMPARISONS:
            return False
        left, right = self.operand(node.left), self.operand(node.right)
        if left == right == PineType.STRING:
            return node.op in ("==", "!=")
        return left in _NUMERIC and right in _NUMERIC


def _match_body(loop: ForStmt, values: ConstantResolver) -> _Body | None:
    result = _Body(loop, values)
    # Scope exits remove only that scope's declarations; nested guards never
    # copy the environment or expose a conditional local to a later sibling.
    frames = [(iter(loop.body), [])]
    while frames:
        statements, declared_here = frames[-1]
        try:
            stmt = next(statements)
        except StopIteration:
            for name in declared_here:
                del result.visible[name]
            frames.pop()
            continue
        if isinstance(stmt, VarDecl):
            accessor = result.row_read(stmt.value)
            if (
                accessor is None
                or stmt.is_var
                or stmt.is_varip
                or stmt.name in result.locals
                or stmt.name == loop.var
                or stmt.type_hint not in (None, trade_accessor_type(accessor).value)
            ):
                return None
            result.locals[stmt.name] = (stmt, accessor)
            result.visible[stmt.name] = accessor
            declared_here.append(stmt.name)
        elif isinstance(stmt, IfStmt):
            if stmt.else_body or not stmt.body or not result.comparison(stmt.condition):
                return None
            frames.append((iter(stmt.body), []))
        elif isinstance(stmt, Assignment):
            if (
                stmt.op != "+="
                or not isinstance(stmt.target, Identifier)
                or stmt.target.name in result.locals
                or stmt.target.name == loop.var
            ):
                return None
            if result.operand(stmt.value) not in _NUMERIC:
                return None
            result.updates[stmt.target.name].add(id(stmt))
        else:
            return None
    return result if result.updates else None


def _literal_accumulator(node: VarDecl) -> bool:
    return (
        not node.is_var
        and not node.is_varip
        and node.type_hint in (None, "int", "float")
        and (
            _number(node.value)
            or (
                isinstance(node.value, UnaryOp)
                and node.value.op == "-"
                and _number(node.value.operand)
            )
        )
    )


def plan_closed_trade_folds(
    program: Program, safe_name: Callable[[str], str],
) -> tuple[FoldPlan, ...]:
    """Return proved folds numbered in source order without changing syntax.

    Each accumulator belongs to one loop, so disjoint folds keep independent
    cursors and prefix values.
    """
    if not isinstance(program, Program):
        return ()
    candidates = [
        (position, guard, guard.body[0])
        for position, guard in enumerate(program.body)
        if isinstance(guard, IfStmt) and not guard.else_body
        and len(guard.body) == 1 and isinstance(guard.body[0], ForStmt)
    ]
    if not candidates:
        return ()
    index = _ProgramIndex(program)
    if index.blocked():
        return ()
    values = ConstantResolver(program)
    bounds = _Bounds(values)
    stems = index.stems()
    plans = []
    for position, guard, loop in candidates:
        if not bounds.full_scan(guard, loop):
            continue
        body = _match_body(loop, values)
        if body is None:
            continue
        if (
            index.bindings.get(loop.var) != {id(loop)}
            or index.writes.get(loop.var)
            or index.reads[loop.var] != body.counter_reads
        ):
            continue
        if any(
            index.bindings.get(name) != {id(declaration)}
            or index.writes.get(name)
            or index.reads[name] != body.reads[name]
            for name, (declaration, _accessor_name) in body.locals.items()
        ):
            continue

        declarations = []
        for name, updates in body.updates.items():
            entry = index.declarations.get(name)
            if entry is None:
                break
            declaration_position, declaration = entry
            if (
                declaration_position >= position
                or not _literal_accumulator(declaration)
                or index.bindings.get(name) != {id(declaration)}
                or index.writes.get(name) != updates
                or index.first_use.get(name, declaration_position) < declaration_position
                or name in index.remote_reads
                or name in index.history_reads
            ):
                break
            declarations.append((declaration_position, name))
        else:
            declarations.sort(key=lambda entry: entry[0])
            plan = FoldPlan(
                index=len(plans),
                for_node_id=id(loop),
                accumulators=tuple(
                    (name, safe_name(name)) for _position, name in declarations
                ),
                locals=tuple(
                    (name, accessor, PINE_TYPE_TO_CPP[trade_accessor_type(accessor)])
                    for name, (_declaration, accessor) in body.locals.items()
                ),
                stem=next(stems),
            )
            object.__setattr__(plan, "_for_node", loop)
            plans.append(plan)
    return tuple(plans)
