"""The comparisons that hold where the script reads a name.

In the body of ``while next <= end`` the name ``next`` is no larger than ``end``
until a line writes it again. So ``next + step`` has an end, although the lines
that write ``next`` show none. ``TypeInferer._int_range`` asks here for what
bounds a read.

What a condition says of a name doesn't hold

- behind the next write of the name, also one in an arm of an ``if`` or a
  ``switch`` or in an inner loop, and nowhere in a loop that writes the name
  anywhere: its next round comes through the first line again. Only the
  condition of a ``while`` is asked anew before each round. A function can't
  write a variable of the script, so a call ends nothing;
- in a history read: ``name[1]`` is the value of another bar;
- in the arguments of a function that can ask for them elsewhere or later: one
  of the script, an indicator, a request (``in_place``).

A comparison with a missing side is false. So one that is true says something of
both sides, and one that is false says something only beside a number written
out. The name itself can be missing there, too.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from ..ast_nodes import (
    Assignment, ASTNode, BinOp, ExprStmt, ForInStmt, ForStmt, FuncCall, Identifier, IfStmt,
    NumberLiteral, Subscript, SwitchStmt, Ternary, TupleAssign, UnaryOp, VarDecl, WhileStmt,
)
from ..limits import iter_ast_nodes, syntax_children


_LOOPS = (ForStmt, ForInStmt, WhileStmt)
_BLOCKS = (IfStmt, SwitchStmt, *_LOOPS)
# A comparison read from its right side, and one that is false.
_TURNED = {"<": ">", "<=": ">=", ">": "<", ">=": "<=", "==": "==", "!=": "!="}
_DENIED = {"<": ">=", "<=": ">", ">": "<=", ">=": "<", "!=": "=="}
_BOUNDS = frozenset({"<", "<=", ">", ">=", "=="})


class ReadConditions:
    """``bodies`` are the lists of lines that run one after the other: the
    script's own and that of each function. ``declaration_of(name)`` tells what
    an ``Identifier`` names, None where that isn't known."""

    def __init__(self, bodies: Iterable[list],
                 declaration_of: Callable[[Identifier], tuple | None],
                 in_place: Callable[[FuncCall], bool]) -> None:
        self._declaration_of = declaration_of
        self._in_place = in_place
        # The id of a read -> the read, so that its id stays its own, and what
        # holds there. While a body is walked, what holds at a line is kept by
        # name: the declaration it is about and its comparisons.
        self._at: dict[int, tuple[Identifier, tuple]] = {}
        for body in bodies:
            self._lines(body, {})

    def at(self, read: Identifier) -> tuple:
        """The comparisons that hold at ``read``, each as its operator and the
        other side: ``("<=", end)``."""
        return self._at.get(id(read), (None, ()))[1]

    def _lines(self, lines: list, held: dict) -> dict:
        for line in lines:
            held = self._line(line, held)
        return held

    def _line(self, node: ASTNode, held: dict) -> dict:
        """Walk a line, or a block that gives a value. Gives what holds behind it."""
        if isinstance(node, ExprStmt):
            return self._value(node.expr, held)
        if isinstance(node, (VarDecl, Assignment, TupleAssign)):
            held = self._value(node.value, held)
            if isinstance(node, Assignment):
                # ``x += y`` reads ``x`` before it writes it.
                self._value(node.target, held if node.op not in (":=", "=") else {})
            return _without(held, _written(node))
        if isinstance(node, IfStmt):
            held = self._value(node.condition, held)
            return _common([
                self._lines(node.body, self._given(node.condition, True, held)),
                self._lines(node.else_body, self._given(node.condition, False, held))])
        if isinstance(node, SwitchStmt):
            held = self._value(node.expr, held)
            ends = []
            for label, lines in node.cases:
                held = self._value(label, held)
                ends.append(self._lines(
                    lines, self._given(label, True, held) if node.expr is None else held))
            return _common([*ends, self._lines(node.default_body, held)])
        if isinstance(node, _LOOPS):
            return self._loop(node, held)
        return self._value(node, held)

    def _loop(self, node, held: dict) -> dict:
        if isinstance(node, ForStmt):
            # The start is worked out once, before the first round.
            self._value(node.start, held)
        held = inside = _without(held, _written(node))
        if isinstance(node, ForStmt):
            self._value(node.end, held)
            self._value(node.step, held)
        elif isinstance(node, ForInStmt):
            self._value(node.iterable, held)
        else:
            self._value(node.condition, held)
            inside = self._given(node.condition, True, held)
        self._lines(node.body, inside)
        return held

    def _value(self, node: ASTNode | None, held: dict) -> dict:
        """Walk an expression. Gives what holds behind it."""
        if node is None:
            return held
        if isinstance(node, _BLOCKS):
            return self._line(node, held)
        if _has_block(node):
            # It can write what the rest of the expression reads.
            for part, _depth in iter_ast_nodes(node):
                if isinstance(part, Identifier):
                    self._note(part, {})
            return _without(held, _written(node))
        pending = [(node, held)]
        while pending:
            part, held_there = pending.pop()
            if isinstance(part, Identifier):
                self._note(part, held_there)
            elif isinstance(part, Ternary):
                pending += [
                    (part.condition, held_there),
                    (part.true_val, self._given(part.condition, True, held_there)),
                    (part.false_val, self._given(part.condition, False, held_there))]
            else:
                if isinstance(part, Subscript) or (
                        isinstance(part, FuncCall) and not self._in_place(part)):
                    held_there = {}
                pending += [(child, held_there) for child in syntax_children(part)]
        return held

    def _note(self, read: Identifier, held: dict) -> None:
        declaration, found = held.get(read.name, (None, ()))
        if found and self._declaration_of(read) != declaration:
            found = ()
        if id(read) in self._at:
            # One node can stand in two places of the tree.
            found = _in_both(self._at[id(read)][1], found)
        self._at[id(read)] = read, found

    def _given(self, condition: ASTNode, is_true: bool, held: dict) -> dict:
        """``held`` and what ``condition`` says where it is true, or false."""
        said = {}
        pending = [] if _has_block(condition) else [(condition, is_true)]
        while pending:
            node, is_true = pending.pop()
            if isinstance(node, UnaryOp) and node.op == "not":
                pending.append((node.operand, not is_true))
            elif isinstance(node, BinOp) and node.op == ("and" if is_true else "or"):
                pending += [(node.left, is_true), (node.right, is_true)]
            elif isinstance(node, BinOp) and node.op in _TURNED:
                for name, op, other in ((node.left, node.op, node.right),
                                        (node.right, _TURNED[node.op], node.left)):
                    if not is_true:
                        op = _DENIED.get(op) if _is_written_out(other) else None
                    if (isinstance(name, Identifier) and op in _BOUNDS
                            and (declaration := self._declaration_of(name)) is not None):
                        said.setdefault(name.name, (declaration, []))[1].append((op, other))
        if not said:
            return held
        held = dict(held)
        for name, (declaration, found) in said.items():
            before, known = held.get(name, (None, ()))
            held[name] = declaration, (*(known if before == declaration else ()), *found)
        return held


def _has_block(node: ASTNode) -> bool:
    """Whether a pass has put lines into the expression ``node``."""
    return any(isinstance(part, _BLOCKS) for part, _depth in iter_ast_nodes(node))


def _is_written_out(node: ASTNode) -> bool:
    """A number that the script writes, which is never missing."""
    if isinstance(node, UnaryOp) and node.op in ("+", "-"):
        node = node.operand
    return isinstance(node, NumberLiteral)


def _written(root: ASTNode) -> set[str]:
    """The names that a line or a block writes, by spelling: another variable of
    the same name only ends more than it has to."""
    names = set()
    for node, _depth in iter_ast_nodes(root):
        if isinstance(node, VarDecl):
            names.add(node.name)
        elif isinstance(node, Assignment) and isinstance(node.target, Identifier):
            names.add(node.target.name)
        elif isinstance(node, TupleAssign):
            names.update(node.names)
        elif isinstance(node, ForStmt):
            names.add(node.var)
        elif isinstance(node, ForInStmt):
            names.update(node.vars or [node.var])
    return names


def _without(held: dict, names: set[str]) -> dict:
    if names.isdisjoint(held):
        return held
    return {name: found for name, found in held.items() if name not in names}


def _in_both(found: tuple, others: tuple) -> tuple:
    return tuple((op, side) for op, side in found
                 if any(op == other_op and side is other for other_op, other in others))


def _common(ends: list[dict]) -> dict:
    """What holds behind arms of which one has run."""
    first, *others = ends
    kept = {}
    for name, (declaration, found) in first.items():
        for other in others:
            other_declaration, other_found = other.get(name, (None, ()))
            found = _in_both(found, other_found) if other_declaration == declaration else ()
        if found:
            kept[name] = declaration, found
    return kept
