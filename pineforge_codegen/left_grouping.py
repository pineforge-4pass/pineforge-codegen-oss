"""Group sums and products from the left, the way TradingView works them out.

On the right side of a ``+`` a sum or a difference drops its parentheses, and
on the right side of a ``*`` a product does: ``x + (y - z)`` is
``(x + y) - z`` and ``x * (y * z)`` is ``(x * y) * z``. Every other pair keeps
them. An operation of two constants is worked out first and stays one value:
``x + (1 + 1)`` adds 2. So does one of names that are set again, where the script
shows their value (``constant_places``). What ``nz()`` gives is never a constant
(``_BAR_FUNCTIONS``). ``float(...)`` around a value that is a float already leaves
no trace.

The parser groups from the left, so a sum on the right side of a sum can only
come from parentheses. The groups inside a long chain are not written ones:
its operands follow each other (``operator_chains``). This pass changes the
tree before the analysis reads it; the parts keep their written order. Whole
numbers and text have the same value in either grouping and stay as written.
What is changed keeps the operation that the script wrote: refusals speak of
that one.
"""

from __future__ import annotations

from itertools import takewhile

from . import signatures as sigs
from .analyzer.qualifiers import _CONST, _SIMPLE, ParameterQualifiers
from .analyzer.value_bindings import ValueBindings
from .ast_nodes import (
    Assignment, BinOp, FuncCall, FuncDef, Identifier, MemberAccess, MethodDef,
    StrategyDecl, Ternary, VarDecl,
)
from .errors import Phase
from .limits import iter_ast_nodes
from .loop_types import _FLOAT, _INT, LoopTypeSources, _CounterQuery
from .operator_chains import (
    WRITTEN, chain_operands, chain_tree, is_chain_part, is_long_chain, keep_written,
    turn_into,
)
from .symbols import PineType


# The operations that lose their parentheses after each operator.
_JOINED = {"+": ("+", "-"), "*": ("*",)}

_GROUPING = "pf_grouping"
_ONE_VALUE = "one_value"  # an operation of two constants
_NO_TRACE = "no_trace"  # float(...) around a float
_PART_BY_PART = "part_by_part"  # a field update that takes its parts one by one

# What a node made here takes over from the one it stands for.
_ORIGIN = ("lowered_from", "source_dialect", WRITTEN)

# TradingView leaves these to the bar, given constants alone too (recorded 2026-12-23).
_BAR_FUNCTIONS = frozenset({
    "math.avg", "math.round_to_mintick", "na", "nz", "str.format", "str.replace_all",
})


def _mark(node):
    return (node.annotations or {}).get(_GROUPING)


def _set_mark(node, mark):
    node.annotations = {**(node.annotations or {}), _GROUPING: mark}


def keep_together(node):
    """Leave ``node``, an operation that ``constant_places`` worked out, one value."""
    _set_mark(node, _ONE_VALUE)


def _at(source, node):
    """Give ``node`` the place and the origin of ``source``."""
    node.loc = source.loc
    node.annotations = {
        key: value for key, value in (source.annotations or {}).items() if key in _ORIGIN
    } or None
    return node


def _float_argument(node):
    """The value inside ``float(...)``; ``None`` for any other expression."""
    if (isinstance(node, FuncCall) and isinstance(node.callee, Identifier)
            and node.callee.name == "float"):
        values = [*node.args, *node.kwargs.values()]
        if len(values) == 1:
            return values[0]
    return None


def _right_side(node):
    """The operator of an operation or an update, and the value after it."""
    if isinstance(node, BinOp):
        return node.op, node.right
    if isinstance(node, Assignment) and node.op in ("+=", "*="):
        return node.op[0], node.value
    return None, None


def _has_parentheses(node):
    """Whether a value after an operator of ``node`` is a group of its own."""
    if is_chain_part(node):
        return False
    sides = chain_operands(node)[1:] if is_long_chain(node) else [_right_side(node)]
    for op, value in sides:
        while (inner := _float_argument(value)) is not None:
            value = inner
        if isinstance(value, BinOp) and value.op in _JOINED.get(op, ()):
            return True
    return False


def _chain_at(source, operands):
    """The chain of ``operands`` at the place of ``source``."""
    return chain_tree(operands, lambda left, op, right: _at(
        source, BinOp(left=left, op=op, right=right)))


def _parts(op, value):
    """The values that follow ``op`` one by one, each with its own operator."""
    parts = []
    pending = [(op, value)]
    while pending:
        op, value = pending.pop()
        inner = value
        while inner is not None and _mark(inner) == _NO_TRACE:
            inner = _float_argument(inner)
        if (isinstance(inner, BinOp) and inner.op in _JOINED.get(op, ())
                and _mark(inner) != _ONE_VALUE):
            operands = chain_operands(inner)
            while operands[-1][0] in _JOINED[op]:
                pending.append(operands.pop())
            if len(operands) == 1:
                pending.append((op, operands[0][1]))
            else:
                # Only trailing factors come out of a product. Everything
                # through its last division or remainder stays together.
                parts.append((op, _chain_at(inner, operands)))
        else:
            parts.append((op, value))
    return parts


def update_parts(node: Assignment):
    """The parts a field update adds or multiplies one by one, if it does."""
    return _parts(*_right_side(node)) if _mark(node) == _PART_BY_PART else []


class _Constants(ParameterQualifiers):
    """What TradingView works out before the run, which isn't all that never changes."""

    def _infer(self, node, environment):
        rank = super()._infer(node, environment)
        if (rank == _CONST and isinstance(node, FuncCall)
                and self.builtin_name(node) in _BAR_FUNCTIONS):
            return _SIMPLE
        return rank


class LeftGrouping:
    """The change of one script's tree; ``used`` once there was one to make."""

    def __init__(self):
        self.used = False

    def apply(self, program, pragmas, filename, budget):
        traces = [pragma.expr_node for pragma in pragmas or ()]
        roots = [program, *traces]
        for node, _depth in iter_ast_nodes(program):
            if isinstance(node, (FuncDef, MethodDef)):
                defaults = (node.annotations or {}).get("param_defaults", ())
                roots.extend(value for value in defaults if value is not None)
        nodes = [node for root in roots for node, _depth in iter_ast_nodes(root)]
        if not any(map(_has_parentheses, nodes)):
            return
        self.used = True
        self._read_script(program, traces, nodes, filename, budget)
        # Parents come before their children: walk back to work from the inside.
        for node in reversed(nodes):
            budget.check(node.loc, Phase.ANALYZER)
            inside_float = _float_argument(node)
            if inside_float is not None:
                if self.types.infer(inside_float) == _FLOAT:
                    _set_mark(node, _NO_TRACE)
            elif isinstance(node, BinOp) and not is_chain_part(node):
                if _mark(node) == _ONE_VALUE:
                    continue
                if (node.op in ("+", "-", "*") and self.constants.never_changes(node.left)
                        and self.constants.never_changes(node.right)):
                    _set_mark(node, _ONE_VALUE)
                else:
                    if is_long_chain(node) and node.op in ("+", "-", "*"):
                        self._join_first_constants(node)
                    self._turn(node)
            elif isinstance(node, Assignment):
                self._turn_update(node)

    def _read_script(self, program, traces, nodes, filename, budget):
        """What the source says of its names: their types, and what is const."""
        names = ValueBindings(program, filename, budget)
        names.resolve()
        self.bindings = names.declaration_bindings
        # The resolver leaves out strategy(...) and the traces. Both read the
        # script's own top level.
        script = {node.name: (id(node), node.name)
                  for node in program.body if isinstance(node, VarDecl)}
        declarations = [node for node in program.body if isinstance(node, StrategyDecl)]
        for root in (*declarations, *traces):
            for node, _depth in iter_ast_nodes(root):
                if isinstance(node, Identifier) and node.name in script:
                    self.bindings[id(node)] = script[node.name]
        self.sources = LoopTypeSources(program)
        self.types = _CounterQuery(self.sources, self.bindings, {})
        self.constants = _Constants(
            program, self.bindings, filename, budget, infer_only=True,
        )
        # In source order each declaration rests on known ones, so a long
        # chain of names is not followed down at once.
        for node in nodes:
            if isinstance(node, VarDecl):
                budget.check(node.loc, Phase.ANALYZER)
                self.types.infer(node)
                self.types.value_spec(node)
                self.constants.never_changes(node.value)

    def _join_first_constants(self, node):
        """The constants that a long chain begins with are one value."""
        operands = chain_operands(node)
        constants = list(takewhile(
            lambda operand: self.constants.never_changes(operand[1]), operands))
        if len(constants) > 1:
            keep_written(node)
            value = _chain_at(node, constants)
            _set_mark(value, _ONE_VALUE)
            turn_into(node, _chain_at(node, [(None, value), *operands[len(constants):]]))

    def _turn(self, node):
        """Hang the parts of the right side onto the left one by one."""
        first, *rest = chain_operands(node)
        parts = [part for op, value in rest for part in _parts(op, value)]
        if len(parts) == len(rest) or self._same_either_way(node):
            return False
        keep_written(node)
        turn_into(node, _chain_at(node, [first, *parts]))
        return True

    def _turn_update(self, node):
        """``v += y + z`` is ``v := (v + y) + z``.

        A field keeps its update. Its object can be the result of a call, and
        only the emitter can work that out once."""
        op, value = _right_side(node)
        if len(_parts(op, value)) < 2:
            return
        if not isinstance(node.target, Identifier):
            _set_mark(node, _PART_BY_PART)
        elif self.types.infer(node.target) != _INT:
            read = _at(node.target, Identifier(name=node.target.name))
            self.bindings[id(read)] = self.bindings.get(id(node.target))
            value = _at(node.target, BinOp(left=read, op=op, right=value))
            if self._turn(value):
                keep_written(node)
                node.op, node.value = ":=", value

    def _same_either_way(self, node):
        """Whether the source shows that ``node`` is a whole number or text."""
        kind = self.types.value_spec(node)
        return kind == _INT or (kind is None and self._is_text(node))

    def _is_text(self, node):
        pending = [node]
        seen = set()
        while pending:
            part = pending.pop()
            if id(part) in seen:
                continue
            seen.add(id(part))
            if isinstance(part, BinOp):
                if part.op == "+":
                    pending.extend((part.left, part.right))
                continue
            if isinstance(part, Ternary):
                pending.extend((part.true_val, part.false_val))
                continue
            name = part.callee if isinstance(part, FuncCall) else part
            if isinstance(name, MemberAccess) and isinstance(name.object, Identifier):
                lookup = sigs.get_variable_type if name is part else sigs.get_return_type
                if lookup(name.object.name, name.member) == PineType.STRING:
                    return True
            if self.constants._receiver_hint(part) == "string":
                return True
            binding = self.bindings.get(id(part))
            declaration = self.sources.declarations.get(binding[0]) if binding else None
            if isinstance(declaration, VarDecl) and declaration.type_hint is None:
                pending.append(declaration.value)
        return False
