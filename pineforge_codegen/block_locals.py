"""Declarations in the script's top-level blocks that cannot share a member.

The codegen initially holds declarations of the script's top level -- direct
ones and ones inside top-level ``if`` / loop / ``switch`` blocks -- in one
class member per name. Pine scopes a block's declaration to its block, so two
blocks may declare one name with types one member cannot hold: a counter
``k = 0`` in one block and a string in another. Even equal types need
distinct members when an inner block can overwrite a live outer binding.
A block's ``var`` / ``varip`` also needs separate storage from a plain
declaration in a sibling block,
which would overwrite its persistent value. The codegen selects declarations
that need their own member
(``CodeGen.block_locals_needing_names``, by ``decl_key``); ``transpile()``
gives each of them, and every read of it in its block, a name of its own
(``k__pfblk1``) and runs again (``pineforge_codegen._generate``). Scripts
whose declarations share their members keep their C++ byte for byte.
"""

from __future__ import annotations

from .ast_nodes import (
    ASTNode, ArgOrder, Assignment, ExprStmt, ForInStmt, ForStmt, FuncCall,
    Identifier, IfStmt, Program, SwitchStmt, TupleAssign, VarDecl, WhileStmt,
)
from .limits import iter_ast_nodes
from .namespace_calls import NamespaceCalls

_BLOCKS = (IfStmt, ForStmt, ForInStmt, WhileStmt, SwitchStmt)


def decl_key(node: VarDecl) -> tuple | None:
    """A declaration's identity across the passes of one transpile: where
    it is written."""
    loc = node.loc
    return None if loc is None else (loc.file, loc.line, loc.col)


def block_declarations(body: list):
    """Direct declarations and those in statement blocks, in source order.

    This walk stops at initializers. The member planner and renamer also
    descend into expressions, whose blocks can write members of their own.
    """
    for decl, block in _block_declarations(body):
        yield decl, block is not None


def _block_declarations(body: list):
    for stmt in body:
        yield from _declarations(stmt, None)


def _declarations(node, block: tuple[int, ...] | None):
    if isinstance(node, VarDecl):
        yield node, block
        return
    if isinstance(node, IfStmt):
        bodies = (node.body, node.else_body)
    elif isinstance(node, (ForStmt, ForInStmt, WhileStmt)):
        bodies = (node.body,)
    elif isinstance(node, SwitchStmt):
        bodies = [body for _value, body in node.cases] + [node.default_body]
    else:
        return
    for body in bodies:
        owner = (*block, id(body)) if block else (id(body),)
        for stmt in body:
            yield from _declarations(stmt, owner)


def overlapping_member_keys(body: list, writers: set[int]) -> set[tuple]:
    """Separate a nested store while another binding of its member is live.

    A declaration becomes live after its initializer. Each arm owns its
    declarations, including when the selection itself occurs in a value.
    Lexical C++ locals and loop binders do not touch the member or end
    the enclosing member's lifetime.
    """
    walk = _MemberLifetimes(writers)
    walk.block(body, {})
    return walk.needing


def persistent_plain_block_keys(body: list) -> frozenset:
    """Persistent declarations sharing a name with a plain sibling block.

    The last block on a path owns the declaration. A plain declaration
    shadowing an enclosing persistent one alone does not select either one.
    Direct script declarations, including tuple bindings, keep their route.
    """
    decls = list(_block_declarations(body))
    direct = {decl.name for decl, block in decls if block is None}
    for stmt in body:
        if isinstance(stmt, TupleAssign):
            direct.update(stmt.names)
    # Keep the blocks containing *every* plain declaration of each name.
    # A persistent sibling has at least one plain writer outside its block,
    # even when both paths start in the same arm of an outer if.
    enclosing: dict[str, set[int]] = {}
    for decl, block in decls:
        if block is not None and not (decl.is_var or decl.is_varip):
            if decl.name in enclosing:
                enclosing[decl.name].intersection_update(block)
            else:
                enclosing[decl.name] = set(block)
    needing: set = set()
    earlier_plain: set[str] = set()
    for decl, block in decls:
        if block is None or decl.name in direct:
            continue
        if not (decl.is_var or decl.is_varip):
            earlier_plain.add(decl.name)
            continue
        # A block above this line cannot shadow a declaration made here.
        if decl.name in earlier_plain or (
                decl.name in enclosing and block[-1] not in enclosing[decl.name]):
            key = decl_key(decl)
            if key is not None:
                needing.add(key)
    return frozenset(needing)


def rename_block_locals(program: Program, keys: frozenset) -> None:
    """Give each top-level block declaration ``keys`` names a name of its own,
    and every read of it in its block (a nested block's declaration of the
    same name, or a loop variable of it, shadows it there)."""
    if not keys:
        return
    renamer = _Renamer(program, keys)
    renamer.block(program.body, {})


class _BlockWalk:
    """Visit declarations after their RHS and restore the parent at block exit."""

    def block(self, stmts: list, visible: dict, binders=()) -> None:
        names = dict(visible)
        for bound in binders:
            self.hide(bound, names)
        for stmt in stmts:
            self.stmt(stmt, names)

    def stmt(self, stmt, names: dict) -> None:
        if isinstance(stmt, VarDecl):
            self.expr(stmt.value, names)
            self.declare(stmt, names)
        elif isinstance(stmt, TupleAssign):
            self.expr(stmt.value, names)
            for bound in stmt.names:
                self.hide(bound, names)
        elif isinstance(stmt, Assignment):
            self.expr(stmt.target, names)
            self.expr(stmt.value, names)
        elif isinstance(stmt, ExprStmt):
            self.expr(stmt.expr, names)
        elif isinstance(stmt, _BLOCKS):
            self.block_node(stmt, names)

    def block_node(self, node, names: dict) -> None:
        if isinstance(node, IfStmt):
            self.expr(node.condition, names)
            self.block(node.body, names)
            self.block(node.else_body, names)
        elif isinstance(node, ForStmt):
            for part in (node.start, node.end, node.step):
                self.expr(part, names)
            self.block(node.body, names, (node.var,))
        elif isinstance(node, ForInStmt):
            self.expr(node.iterable, names)
            self.block(node.body, names, (node.var, *(node.vars or ())))
        elif isinstance(node, WhileStmt):
            self.expr(node.condition, names)
            self.block(node.body, names)
        elif isinstance(node, SwitchStmt):
            self.expr(node.expr, names)
            for value, body in node.cases:
                self.expr(value, names)
                self.block(body, names)
            self.block(node.default_body, names)

    def expr(self, node, names: dict) -> None:
        # A selection can introduce the first binding that needs a new name
        # even when there is no renamed variable visible on entry.
        if node is None:
            return
        if isinstance(node, (list, tuple)):
            for item in node:
                self.expr(item, names)
            return
        if not isinstance(node, ASTNode):
            return
        if isinstance(node, Identifier):
            self.read(node, names)
            return
        if isinstance(node, _BLOCKS):
            self.block_node(node, names)
            return
        for key, value in vars(node).items():
            if key in ("loc", "annotations"):
                continue
            if key == "callee" and isinstance(node, FuncCall) and isinstance(value, Identifier):
                continue  # a function's name, not a variable's
            if isinstance(value, dict):
                self.expr(list(value.values()), names)
            elif isinstance(value, (ASTNode, list, tuple)):
                self.expr(value, names)


class _MemberLifetimes(_BlockWalk):
    def __init__(self, writers: set[int]) -> None:
        self.writers = writers
        self.needing: set[tuple] = set()

    def declare(self, stmt, live):
        if id(stmt) not in self.writers:
            return
        if stmt.name in live and (key := decl_key(stmt)) is not None:
            self.needing.add(key)
        live[stmt.name] = stmt

    def hide(self, name, live):
        # A lexical binder hides the name but cannot free the member.
        pass

    def read(self, node, live):
        pass


class _Renamer(_BlockWalk):
    def __init__(self, program: Program, keys: frozenset) -> None:
        self._keys = keys
        self._taken = _names(program)
        self._next = 0
        # ``math`` in ``math.abs(x)`` is the namespace beside a variable math.
        calls = NamespaceCalls(program)
        self._namespaces = {
            id(node.callee.object) for node, _depth in iter_ast_nodes(program)
            if isinstance(node, FuncCall) and calls.names_function(node)
        }

    def _alloc(self, name: str) -> str:
        while True:
            self._next += 1
            new = f"{name}__pfblk{self._next}"
            if new not in self._taken:
                self._taken.add(new)
                return new

    def declare(self, stmt, names):
        if decl_key(stmt) in self._keys:
            new = self._alloc(stmt.name)
            names[stmt.name] = new
            stmt.name = new
        else:
            self.hide(stmt.name, names)

    def hide(self, name, names):
        names.pop(name, None)

    def read(self, node, names):
        if id(node) not in self._namespaces:
            node.name = names.get(node.name, node.name)


def _names(root) -> set[str]:
    """Every identifier and declared name ``root`` spells."""
    found: set[str] = set()
    stack = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, (list, tuple)):
            stack.extend(node)
        elif isinstance(node, dict):
            stack.extend(node.values())
        elif isinstance(node, ArgOrder):
            continue
        elif isinstance(node, ASTNode):
            for key, value in vars(node).items():
                if key in ("loc", "annotations"):
                    continue
                if isinstance(value, str) and key in ("name", "var"):
                    found.add(value)
                elif key in ("params", "names", "vars") and isinstance(value, list):
                    found.update(v for v in value if isinstance(v, str))
                else:
                    stack.append(value)
    return found
