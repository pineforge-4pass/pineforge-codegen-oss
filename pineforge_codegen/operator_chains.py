"""The tree of a long chain at one precedence level, such as ``a / b * c / ...``.

A chain is worked out from the left, so its plain tree is as deep as the
chain is long. The passes recurse over that tree, and C++ compilers limit
nested brackets. Long chains are therefore stored as shallow trees: the
operands keep their order, and the operations between them are marked as
parts of one chain.

Names and effects can be read directly from the tree. Its groups are not
parentheses: arithmetic that rounds, division and remainder need the
``chain_operands`` one by one. Comparisons need them too: only the first
comparison has the original left operand, the others have a boolean.

An operation that is changed because it is worked out in another order than it
is written in (``left_grouping``) keeps the written one: ``as_written``.
"""

from __future__ import annotations

from dataclasses import replace

from .ast_nodes import ArgOrder, BinOp


# clang reads at most 256 nested brackets by default. The C++ of a tree that
# leans to the left opens at least one per operator; the rest of the 256 is for
# what stands around the chain and inside its operands.
MAX_LEFT_DEEP_OPERANDS = 200

COMPARISONS = frozenset({"==", "!=", "<", ">", "<=", ">="})

_CHAIN = "operator_chain"
_WHOLE = "whole"
_PART = "part"
_LEFT = "left"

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


def nesting_cost(node) -> int:
    """Only the root of a chain spends a level, in either tree shape."""
    return 0 if _mark(node) in (_PART, _LEFT) else 1


def chain_tree(operands, join):
    """The tree of ``operands``, a list of ``(operator before it, operand)``.

    ``join(left, operator, right)`` makes one operation. All operators have
    the same precedence. The first operand has no operator before it; the
    one given there is not read.
    """
    if len(operands) == 1:
        return operands[0][1]
    # A cast around the left side of / or % nests another pair of brackets.
    room = MAX_LEFT_DEEP_OPERANDS - len(operands)
    if room >= 0 and sum(op in ("/", "%") for op, _ in operands[1:]) <= room:
        tree = operands[0][1]
        for op, operand in operands[1:-1]:
            tree = _marked(join(tree, op, operand), _LEFT)
        return join(tree, *operands[-1])
    # Keep the last operation at the root. In x * (a / b * c), for example,
    # left_grouping needs to see the product, not a division inside it.
    groups = [(None, operands[0][1]), *operands[1:-1]]
    while len(groups) > 1:
        # Join neighbours, so every round halves the number of groups.
        joined = [
            (before, _marked(join(left, _TURNED[op] if before == "-" else op, right), _PART))
            for (before, left), (op, right) in zip(groups[::2], groups[1::2])
        ]
        if len(groups) % 2:
            joined.append(groups[-1])
        groups = joined
    return _marked(join(groups[0][1], *operands[-1]), _WHOLE)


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
