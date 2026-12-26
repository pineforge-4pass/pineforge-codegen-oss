"""The texts that reach a ``timestamp(text)`` or a ``str.trim``, as far as the
script decides them.

TradingView works such a text out before the first bar. It follows names,
joined texts, choices by a constant, the script's own functions with their
parameters, and tuples, whatever types and qualifiers the script declares.
A text that hangs on a bar, an input, a name written again, a list, a field of
an object or ``str.format`` is read on the bar, by the strict reader of
``date_text.py``.

``str.trim`` takes more kinds of spaces away from a text of the first sort than
from one of the second (``tv_string_trim.py``).
"""

from __future__ import annotations

from dataclasses import replace

from ..ast_nodes import (
    BinOp, BoolLiteral, ExprStmt, FuncCall, Identifier, IfStmt, NaLiteral,
    NumberLiteral, StringLiteral, SwitchStmt, Ternary, TupleAssign,
    TupleLiteral, UnaryOp, VarDecl,
)
from ..errors import Phase
from ..limits import MAX_NESTING_DEPTH, iter_ast_nodes
from ..operator_chains import chain_operands
from ..pine_spelling import member_path
from .constant_fold import fold_constant_expression
from .constant_values import ConstantResolver


CHANGES = object()  # what the script alone does not decide
_ANNOTATION = "pf_date_texts"
_FIXED_TRIM = "pf_trims_a_fixed_text"
_LONGEST_TEXT = 4096
_MOST_ARGUMENT_SETS = 64
_MOST_RESULTS = 1024


def date_text_argument(node):
    """The one argument of ``timestamp(text)``, None for every other node."""
    if not (isinstance(node, FuncCall) and isinstance(node.callee, Identifier)
            and node.callee.name == "timestamp"):
        return None
    arguments = [*node.args, *node.kwargs.values()]
    return arguments[0] if len(arguments) == 1 else None


def date_texts(call) -> tuple[tuple[str, ...], bool]:
    """The settled texts of a ``timestamp(text)``, and whether another can come."""
    noted = (call.annotations or {}).get(_ANNOTATION)
    if noted is not None:
        return noted
    argument = date_text_argument(call)
    return ((argument.value,), False) if isinstance(argument, StringLiteral) else ((), True)


def settle_date_texts(owner, program) -> None:
    """Note at each ``timestamp(text)`` of the program what ``date_texts`` answers."""
    calls = [
        (node, argument) for node, _ in iter_ast_nodes(program)
        if (argument := date_text_argument(node)) is not None
        and not isinstance(argument, StringLiteral)
    ]
    if not calls:
        return
    settled = SettledTexts(ConstantResolver.for_program(owner, program))
    for call, argument in calls:
        call.annotations = {**(call.annotations or {}),
                            _ANNOTATION: settled.texts(call, argument)}


def trims_a_fixed_text(call) -> bool:
    """Whether a ``str.trim`` reads a text that the script alone decides."""
    return (call.annotations or {}).get(_FIXED_TRIM, True)


def settle_trimmed_texts(owner, program) -> None:
    """Note at each ``str.trim`` of the program what ``trims_a_fixed_text`` answers."""
    calls = [
        (node, arguments[0]) for node, _ in iter_ast_nodes(program)
        if isinstance(node, FuncCall) and member_path(node.callee) == "str.trim"
        and len(arguments := [*node.args, *node.kwargs.values()]) == 1
        and not isinstance(arguments[0], StringLiteral)
    ]
    if not calls:
        return
    settled = SettledTexts(ConstantResolver.for_program(owner, program))
    for call, argument in calls:
        texts, another = settled.texts(call, argument)
        call.annotations = {**(call.annotations or {}),
                            _FIXED_TRIM: bool(texts) and not another}


def _text_of(value):
    """A value as ``string`` and ``str.tostring`` write it. A float has formats
    of its own, so it stays with the run."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value) if isinstance(value, int) else CHANGES


def _replaced(source, target, replacement, occurrence=0):
    parts = source.split(target)
    if not 0 <= occurrence < len(parts) - 1:
        return source
    return (target.join(parts[:occurrence + 1]) + replacement
            + target.join(parts[occurrence + 1:]))


# An empty target raises ValueError in ``split``: such a text is read on the bar.
_TEXT_CALLS = {
    "string": lambda x: _text_of(x),
    "str.tostring": _text_of,
    "str.replace": _replaced,
    "str.replace_all": lambda source, target, replacement: (
        replacement.join(source.split(target))),
}


def _literal(value):
    if value is None:
        return NaLiteral()
    if isinstance(value, bool):
        return BoolLiteral(value=value)
    return StringLiteral(value=value) if isinstance(value, str) else NumberLiteral(value=value)


def _folded(node):
    value, proven = fold_constant_expression(node, {}, {})
    return value if proven else CHANGES


def _joined(left, op, right):
    if left is CHANGES or right is CHANGES:
        return CHANGES
    if op == "+" and isinstance(left, str) and isinstance(right, str):
        return left + right if len(left) + len(right) <= _LONGEST_TEXT else CHANGES
    return _folded(BinOp(left=_literal(left), op=op, right=_literal(right)))


class SettledTexts:
    """Values that stand before the first bar, followed through a whole script.

    A scope maps the bindings of a function to their values: its parameters
    from the start, its other names as they are asked for. The names outside of
    functions share one scope.
    """

    def __init__(self, resolver) -> None:
        self.index = resolver.index
        self.order = resolver.order
        self.declared = resolver.declaration_counts
        self.budget = resolver.budget
        self.depth = 0
        self.top: dict = {}
        self.scopes: dict[str, list[dict]] = {}
        self.results: dict[tuple, object] = {}
        # A part of a tuple: its declaration and its place there.
        self.parts = {
            self.index.decl_binding.get((id(node), name)): (node, place)
            for node, _ in iter_ast_nodes(self.index.program)
            if isinstance(node, TupleAssign)
            for place, name in enumerate(node.names)
        }

    def texts(self, call, argument) -> tuple[tuple[str, ...], bool]:
        """The settled texts of ``argument``, and whether another can come."""
        values = [self.value(argument, scope)
                  for scope in self._scopes_of(self.index.owner.get(id(call)))]
        settled = dict.fromkeys(value for value in values if isinstance(value, str))
        return tuple(settled), any(not isinstance(value, str) for value in values)

    def _scopes_of(self, function) -> list[dict]:
        """One scope for each set of arguments that ``function`` is called with."""
        if function is None:
            return [self.top]
        if function not in self.scopes:
            # Without a call that can be followed nothing is known of them.
            self.scopes[function] = [{}]
            found: dict[str | None, dict] = {}
            for scope in self._argument_sets(function):
                if len(found) == _MOST_ARGUMENT_SETS:
                    found[None] = {}
                    break
                found.setdefault(repr([*scope.values()]), scope)
            if found:
                self.scopes[function] = [*found.values()]
        return self.scopes[function]

    def _argument_sets(self, function):
        if function in self.index.overloaded:
            return
        for call in self.index.calls.get(function, ()):
            for outer in self._scopes_of(self.index.owner.get(id(call))):
                yield self._bound(function, call, outer)

    def _bound(self, function, call, outer) -> dict:
        scope = {}
        for name in self.index.funcs[function].params:
            argument = self.index.param_arg(function, call, name)
            scope["param", function, name] = (
                CHANGES if argument is None else self.value(argument, outer))
        return scope

    def value(self, node, scope):
        """What ``node`` stands for in ``scope``, or ``CHANGES``."""
        self.budget.check(None, Phase.CODEGEN)
        if self.depth > MAX_NESTING_DEPTH:
            return CHANGES
        self.depth += 1
        try:
            return self._value(node, scope)
        finally:
            self.depth -= 1

    def _value(self, node, scope):
        if isinstance(node, (StringLiteral, NumberLiteral, BoolLiteral)):
            return node.value
        if isinstance(node, NaLiteral):
            return None
        if isinstance(node, Identifier):
            return self._name(node, scope)
        if isinstance(node, FuncCall):
            return self._call(node, scope)
        if isinstance(node, TupleLiteral):
            return tuple(self.value(part, scope) for part in node.elements)
        if isinstance(node, UnaryOp):
            value = self.value(node.operand, scope)
            return value if value is CHANGES else _folded(replace(node, operand=_literal(value)))
        if isinstance(node, BinOp):
            (_, first), *rest = chain_operands(node)
            total = self.value(first, scope)
            for op, part in rest:
                total = _joined(total, op, self.value(part, scope))
            return total
        if isinstance(node, (Ternary, IfStmt)):
            chosen = self.value(node.condition, scope)
            if not isinstance(chosen, bool):
                return CHANGES
            if isinstance(node, Ternary):
                return self.value(node.true_val if chosen else node.false_val, scope)
            return self._last(node.body if chosen else node.else_body, scope)
        if isinstance(node, SwitchStmt):
            subject = True if node.expr is None else self.value(node.expr, scope)
            for case, body in node.cases:
                chosen = _joined(subject, "==", self.value(case, scope))
                if not isinstance(chosen, bool):
                    return CHANGES
                if chosen:
                    return self._last(body, scope)
            return self._last(node.default_body, scope)
        return CHANGES

    def _last(self, body, scope):
        """The value of a block is that of its last line."""
        last = body[-1] if body else None
        if isinstance(last, ExprStmt):
            last = last.expr
        elif isinstance(last, VarDecl):
            last = last.value
        return self.value(last, scope)

    def _name(self, node, scope):
        binding = self.index.refs.get(id(node))
        if binding is None or binding in self.index.reassigned:
            return CHANGES
        # Two declarations in one block, or one with the name of a parameter.
        if self.declared[binding] > (0 if binding[0] == "param" else 1):
            return CHANGES
        if binding[0] == "global":
            scope = self.top
        if binding not in scope:
            scope[binding] = CHANGES  # while its own value is worked out
            scope[binding] = self._declared(binding, node, scope)
        return scope[binding]

    def _declared(self, binding, node, scope):
        declaration, place = self.index.decls.get(binding), None
        if declaration is None:
            declaration, place = self.parts.get(binding, (None, None))
        if (declaration is None or getattr(declaration, "is_varip", False)
                or self.order.get(id(declaration), len(self.order))
                >= self.order.get(id(node), -1)):
            return CHANGES
        value = self.value(declaration.value, scope)
        if place is None:
            return value
        return value[place] if isinstance(value, tuple) and place < len(value) else CHANGES

    def _call(self, node, scope):
        if id(node) in self.index.call_ids:
            return self._result(self.index.call_target(node), node, scope)
        arguments = [self.value(part, scope) for part in node.args]
        named = {name: self.value(part, scope) for name, part in node.kwargs.items()}
        if any(value is CHANGES for value in (*arguments, *named.values())):
            return CHANGES
        text_call = _TEXT_CALLS.get(member_path(node.callee))
        if text_call is None:
            return _folded(replace(
                node, args=[*map(_literal, arguments)],
                kwargs={name: _literal(value) for name, value in named.items()}))
        try:
            return text_call(*arguments, **named)
        except (AttributeError, TypeError, ValueError):
            return CHANGES

    def _result(self, function, call, scope):
        """The result of a function of the script, worked out once for each
        set of arguments, however many call paths lead there."""
        if function in self.index.overloaded:
            return CHANGES
        inner = self._bound(function, call, scope)
        key = function, repr([*inner.values()])
        if key not in self.results:
            if len(self.results) == _MOST_RESULTS:
                return CHANGES
            self.results[key] = CHANGES
            self.results[key] = self._last(self.index.funcs[function].body, inner)
        return self.results[key]
