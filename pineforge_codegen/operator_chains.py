"""The tree of a long chain of one operator, such as ``a + b + c + ...``.

A chain is worked out from the left, so its plain tree is as deep as the
chain is long. The passes recurse over that tree, and C++ compilers limit
nested brackets. A chain of more than ``MAX_LEFT_DEEP_OPERANDS`` operands is
therefore stored as a shallow tree: the operands keep their order, and the
operations between them are marked as parts of one chain.

Whatever asks for types, names or effects reads that tree like one written
with brackets, and whole numbers, text, ``and`` and ``or`` have the same value
in it. Floats round after every step, so what works them out has to take the
``chain_operands`` one by one.

An operation that is changed because it is worked out in another order than it
is written in (``left_grouping``) keeps the written one: ``as_written``.
"""

from __future__ import annotations

from dataclasses import replace

from .ast_nodes import ArgOrder, BinOp


# clang reads at most 256 nested brackets by default. The C++ of a tree that
# leans to the left opens one for each operator; the rest of the 256 is for
# what stands around the chain and inside its operands.
MAX_LEFT_DEEP_OPERANDS = 200

_CHAIN = "operator_chain"
_WHOLE = "whole"
_PART = "part"

# Inside a group that follows a minus the signs turn round.
_TURNED = {"+": "-", "-": "+"}

# On an operation that was changed: the one the script wrote in its place.
WRITTEN = "written_operation"


class _Written(ArgOrder):
    """An operation that the tree no longer has.

    It is held like the order of a call's arguments, so no walk over the tree
    finds it."""

    __slots__ = ()


def _mark(node):
    return (node.annotations or {}).get(_CHAIN) if isinstance(node, BinOp) else None


def _marked(node, mark):
    node.annotations = {**(node.annotations or {}), _CHAIN: mark}
    return node


def is_long_chain(node) -> bool:
    """Whether ``node`` is a whole chain that is stored as a shallow tree."""
    return _mark(node) == _WHOLE


def is_chain_part(node) -> bool:
    """Whether ``node`` is a group inside such a chain, which nobody wrote."""
    return _mark(node) == _PART


def chain_tree(operands, join):
    """The tree of ``operands``, a list of ``(operator before it, operand)``.

    ``join(left, operator, right)`` makes one operation. The operators are any
    of ``+`` and ``-``, or all the same one of ``*``, ``and`` and ``or``. The
    first operand has no operator before it; the one given there is not read.
    """
    if len(operands) <= MAX_LEFT_DEEP_OPERANDS:
        tree = operands[0][1]
        for op, operand in operands[1:]:
            tree = join(tree, op, operand)
        return tree
    groups = [(None, operands[0][1]), *operands[1:]]
    while len(groups) > 1:
        # Join neighbours, so every round halves the number of groups.
        joined = [
            (before, _marked(join(left, _TURNED[op] if before == "-" else op, right), _PART))
            for (before, left), (op, right) in zip(groups[::2], groups[1::2])
        ]
        if len(groups) % 2:
            joined.append(groups[-1])
        groups = joined
    return _marked(groups[0][1], _WHOLE)


def turn_into(node, tree):
    """Make ``node`` the operation that ``tree`` is, where it stands."""
    node.left, node.op, node.right = tree.left, tree.op, tree.right
    if _mark(node) != _mark(tree):
        _marked(node, _mark(tree))


def keep_written(node):
    """Note on ``node``, which is about to change, what the script wrote there."""
    notes = node.annotations or {}
    if WRITTEN not in notes:
        node.annotations = {**notes, WRITTEN: _Written([replace(node)])}


def as_written(node):
    """``node`` as the script wrote it: itself, unless it was changed."""
    written = (node.annotations or {}).get(WRITTEN)
    return node if written is None else written.nodes[0]


def written_operations(node):
    """The operations the script wrote in the place of a changed ``node``, each
    after those on its two sides."""
    written = as_written(node)
    operations, pending = [], [] if written is node else [written]
    while pending:
        operation = pending.pop()
        operations.append(operation)
        pending.extend(as_written(side) for side in (operation.left, operation.right)
                       if isinstance(side, BinOp))
    return operations[::-1]


def chain_operands(chain):
    """The operands of a chain in written order, each with its operator.

    An operation that is no long chain has its two sides."""
    operands = []
    pending = [(None, chain)]
    while pending:
        before, node = pending.pop()
        if node is chain or is_chain_part(node):
            pending.append((_TURNED[node.op] if before == "-" else node.op, node.right))
            pending.append((before, node.left))
        else:
            operands.append((before, node))
    return operands
