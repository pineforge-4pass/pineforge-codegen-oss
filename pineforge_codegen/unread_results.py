"""Find the functions whose result no call of the script reads.

A function that ends in a declaration or an assignment has the value of that
variable or field. It gives an array, a map, a matrix or an object only when
some call reads the result: one that is called for its effect alone ends
without a copy.

A call reads the result unless it stands alone as a statement. A call that
stands alone as the last line of a function, or of an ``if``, a ``switch`` or a
loop that gives a value, is read where that value is.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator

from .ast_nodes import (
    Assignment, ASTNode, ExprStmt, ForInStmt, ForStmt, FuncCall, FuncDef,
    Identifier, IfStmt, MemberAccess, MethodDef, Program, SwitchStmt, VarDecl,
    WhileStmt,
)
from .errors import Phase
from .limits import TimeBudget, iter_ast_nodes
from .written_types import DRAWN_TYPES, compact_type


_UNREAD = "pf_result_unread"
_DEFINITIONS = (FuncDef, MethodDef)
_BLOCKS = (ForInStmt, ForStmt, IfStmt, SwitchStmt, WhileStmt)
# Types with built-in methods, whose names a script's own methods can share.
_BUILT_IN_OWNERS = DRAWN_TYPES | {"array", "map", "matrix"}


def result_is_unread(line: ASTNode) -> bool:
    """Whether ``line`` is the last one of a function whose result no call reads."""
    return bool((line.annotations or {}).get(_UNREAD))


def _bodies(node: ASTNode) -> list[list]:
    """The lists of statements in a program, a definition or a block."""
    if isinstance(node, SwitchStmt):
        bodies = [*(body for _, body in node.cases), node.default_body]
    elif isinstance(node, IfStmt):
        bodies = [node.body, node.else_body]
    else:
        bodies = [node.body]
    return [body for body in bodies if body]


def _last_values(node: ASTNode) -> Iterator[ASTNode]:
    """What a definition or a block can have as its value: the expression, the
    declaration or the assignment in each of its last lines."""
    pending = [node]
    while pending:
        node = pending.pop()
        if isinstance(node, ExprStmt):
            pending.append(node.expr)
        elif isinstance(node, (*_DEFINITIONS, *_BLOCKS)):
            pending.extend(body[-1] for body in _bodies(node))
        else:
            yield node


def _can_lack_value(node: ASTNode) -> bool:
    """Whether a definition or a block can end without a value, which is na: an
    ``if`` without ``else``, a ``switch`` without a default, a loop that makes
    no pass."""
    pending = [node]
    while pending:
        node = pending.pop()
        if isinstance(node, ExprStmt):
            pending.append(node.expr)
        elif isinstance(node, (*_DEFINITIONS, *_BLOCKS)):
            bodies = _bodies(node)
            written = (2 if isinstance(node, IfStmt)
                       else len(node.cases) + 1 if isinstance(node, SwitchStmt)
                       else 1 if isinstance(node, _DEFINITIONS) else None)
            if len(bodies) != written:
                return True
            pending.extend(body[-1] for body in bodies)
    return False


def _kind(written_type: str | None) -> str:
    """``array`` of ``array<int>``; the name of any other type."""
    return (compact_type(written_type) or "").partition("<")[0]


def _named(call: FuncCall, definitions: dict[str, list],
           receiver_type: Callable[[ASTNode], str | None]) -> list:
    """The script's functions and methods ``call`` can name."""
    callee = call.callee
    if isinstance(callee, Identifier):
        # A method can be called as a function of its receiver, too.
        return definitions.get(callee.name, [])
    if not isinstance(callee, MemberAccess):
        return []
    named = definitions.get(callee.member, [])
    owner = _kind(receiver_type(callee.object))
    methods = [node for node in named
               if isinstance(node, MethodDef) and _kind(node.type_name) == owner]
    # A receiver whose type is not known can have any of the methods.
    return methods if methods or owner in _BUILT_IN_OWNERS else named


def mark_unread_results(program: Program, traces: Iterable[ASTNode],
                        receiver_type: Callable[[ASTNode], str | None],
                        budget: TimeBudget | None = None) -> None:
    """Mark the last lines of the functions whose result no call reads.

    ``traces`` are the expressions a run records beside the script;
    ``receiver_type`` gives the written type of a method call's receiver, or
    None when the script does not show it.
    """
    from .analyzer.callable_history_names import AUTHORED_LOCAL_NAMES

    # A function named like a built-in one goes by a private name, but a trace
    # still spells it as the script does.
    authored = (program.annotations or {}).get(AUTHORED_LOCAL_NAMES, {})
    definitions: dict[str, list] = {}
    statements: set[int] = set()  # Also a call that is all of its statement.
    read: list[ASTNode] = []  # Calls, blocks and definitions with a reader.
    roots = [program, *traces]
    for root in roots:
        for node, _depth in iter_ast_nodes(root):  # Parents come first.
            if budget is not None:
                budget.check(node.loc, Phase.ANALYZER)
            if isinstance(node, (FuncCall, *_BLOCKS)) and id(node) not in statements:
                read.append(node)
            if isinstance(node, (Program, *_DEFINITIONS, *_BLOCKS)):
                statements.update(id(line) for body in _bodies(node) for line in body)
            elif isinstance(node, ExprStmt):
                statements.add(id(node.expr))
            if isinstance(node, _DEFINITIONS):
                for name in {node.name, authored.get(node.name, node.name)}:
                    definitions.setdefault(name, []).append(node)
                defaults = (node.annotations or {}).get("param_defaults") or ()
                roots.extend(value for value in defaults if value is not None)
    read_definitions: set[int] = set()
    while read:
        node = read.pop()
        if budget is not None:
            budget.check(node.loc, Phase.ANALYZER)
        if isinstance(node, FuncCall):
            for definition in _named(node, definitions, receiver_type):
                if id(definition) not in read_definitions:
                    read_definitions.add(id(definition))
                    read.append(definition)
        else:
            read.extend(value for value in _last_values(node) if isinstance(value, FuncCall))
    for group in definitions.values():
        for definition in group:
            unread = id(definition) not in read_definitions
            for line in _last_values(definition):
                if isinstance(line, (Assignment, VarDecl)) and result_is_unread(line) != unread:
                    line.annotations = {**(line.annotations or {}), _UNREAD: unread}
