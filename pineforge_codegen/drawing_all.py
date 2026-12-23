"""The lists of drawings: ``line.all`` and its kin.

Each reading gives a new array of the drawings that stand, oldest first. It is
held, handed on, searched and changed like every other array: a change of it
reaches neither the drawings nor the next reading.
"""

from dataclasses import replace

from .ast_nodes import FuncCall, Identifier, MemberAccess
from .symbols import TypeSpec


DRAWING_ALL_KINDS = frozenset({"line", "box", "label", "linefill", "polyline"})
# These look at the drawings that stand and make no array for it.
DRAWING_ALL_READS = frozenset({"size", "first", "last", "get"})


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
