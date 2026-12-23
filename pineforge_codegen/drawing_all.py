"""The lists of drawings: ``line.all`` and its kin.

Each reading gives a new array of the drawings that stand, oldest first. It is
held, handed on, searched and changed like every other array: a change of it
reaches neither the drawings nor the next reading.
"""

from collections.abc import Callable, Iterable
from dataclasses import replace

from .ast_nodes import ASTNode, FuncCall, Identifier, MemberAccess, Program
from .symbols import TypeSpec
from .written_types import DRAWN_TYPES, WrittenTypes


DRAWING_ALL_KINDS = DRAWN_TYPES
# These look at the drawings that stand and make no array for it.
DRAWING_ALL_READS = frozenset({"size", "first", "last", "get"})
# These calls can change the tables a script sees, even without drawing cells.
TABLE_CHANGES = frozenset({"new", "delete", "set_position"})


def observed_table_types(
    program: Program,
    nodes: Iterable[ASTNode],
    declaration_of: Callable[[Identifier], tuple[int, str] | None],
) -> WrittenTypes | None:
    """Keep table identities for a list, a presence test or a handle search.

    A table and a price both travel as numbers. Ask the Pine binding which
    one is being tested, including parameters, aliases and function results.
    """
    types = None
    for node in nodes:
        if drawing_all_kind(node) == "table" and declaration_of(node.object) is None:
            return types or WrittenTypes(program, declaration_of)
        if not isinstance(node, FuncCall):
            continue
        callee = node.callee
        if isinstance(callee, Identifier) and callee.name == "na":
            arg = node.args[0] if node.args else node.kwargs.get("x")
            wanted = "table"
        elif (isinstance(callee, MemberAccess)
              and callee.member in ("indexof", "lastindexof", "includes")):
            arg = callee.object
            if isinstance(arg, Identifier) and arg.name == "array" and declaration_of(arg) is None:
                arg = node.args[0] if node.args else node.kwargs.get("id")
            wanted = "array<table>"
        else:
            continue
        if types is None:
            types = WrittenTypes(program, declaration_of)
        if types.type_of(arg) == wanted:
            return types
    return None


def drawing_all_kind(node):
    """The kind of the drawings that ``node`` lists, None for another value."""
    if (isinstance(node, MemberAccess) and node.member == "all"
            and isinstance(node.object, Identifier)
            and node.object.name in DRAWING_ALL_KINDS):
        from .analyzer.value_bindings import ValueBindings
        return ValueBindings.namespace_name(node.object)
    return None


def drawing_all_read(node, methods):
    """``(kind, method, call)`` of a call that looks at the drawings that stand,
    the call without the receiver of the namespace form. None for another call,
    and for a method of that name among the script's own ``methods``."""
    if (not isinstance(node, FuncCall) or not isinstance(node.callee, MemberAccess)
            or node.callee.member not in DRAWING_ALL_READS):
        return None
    receiver, method = node.callee.object, node.callee.member
    kind = drawing_all_kind(receiver)
    if kind is not None:
        if f"array<{kind}>.{method}" in methods:
            return None
        return kind, method, node
    from .analyzer.value_bindings import ValueBindings
    if ValueBindings.namespace_name(receiver) != "array":
        return None
    kind = drawing_all_kind(node.args[0] if node.args else node.kwargs.get("id"))
    if kind is None:
        return None
    return kind, method, replace(
        node, args=node.args[1:],
        kwargs={name: value for name, value in node.kwargs.items()
                if name != "id" or node.args})


def drawing_all_result_spec(node, methods=()):
    """The type of a list of drawings or of what ``drawing_all_read`` reads,
    None for another value."""
    kind = drawing_all_kind(node)
    if kind is not None:
        return TypeSpec.array(TypeSpec.udt(kind))
    read = drawing_all_read(node, methods)
    if read is None:
        return None
    kind, method, _call = read
    return TypeSpec.primitive("int") if method == "size" else TypeSpec.udt(kind)
