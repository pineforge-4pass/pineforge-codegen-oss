"""Bind registered builtin keyword arguments to their parameter positions.

TradingView evaluates arguments in parameter order. In
``nz(replacement = r(), source = s())``, ``s()`` runs first because the
signature is ``nz(source, replacement)``. See ``kw_names.pine`` and
``kw_order.pine`` in ``tests/fixtures/open_items_tv``.

The support checker rejects calls that match no signature. This pass puts
the arguments of valid calls in parameter order so the analyzer and code
generator can read them by position.

It takes every built-in without a namespace, the functions of ``math``,
``timeframe`` and ``log``, ``str.format``, the accessors of
``strategy.closedtrades`` and ``strategy.opentrades``, and ``matrix.new``. A
parameter that a call skips takes its declared default
(``matrix.new<float>(columns = 4)`` has no rows). The few built-ins whose
lowering asks for each argument by its name keep them (``_READ_BY_NAME``), and
so do the namespaces that aren't named here.
"""

from __future__ import annotations

from .analyzer.value_bindings import ValueBindings
from .ast_nodes import FuncCall, FuncDef, Identifier, MemberAccess, MethodDef, Program
from .intrinsic_binding import bind_intrinsic_arguments, bound_parameters, logged_in_order
from .limits import iter_ast_nodes
from . import signatures as sigs

# An input's title is told apart from none, and the forms of the others put one
# name at different places.
_READ_BY_NAME = frozenset({"input", "time", "time_close", "timestamp"})

# The window calls whose source and length are read by position.
_EXTREMA_NAMES = frozenset({"highest", "lowest"})

# The calls that write any number of values into a text.
_TEXT_CALLS = frozenset({
    ("str", "format"), ("log", "info"), ("log", "warning"), ("log", "error")})


def keyword_bound_builtin(name: str) -> sigs.IntrinsicFunc | None:
    """The record of the table whose keyword arguments this pass binds."""
    if name in _READ_BY_NAME:
        return None
    if name == sigs.MATRIX_NEW.name:
        return sigs.MATRIX_NEW
    namespace, _, short_name = name.partition(".")
    if namespace == "math":
        return sigs.get_intrinsic(namespace, short_name)
    return sigs.get_intrinsic(None, name)


def _dotted_name(callee) -> str | None:
    """``a``, ``a.b`` or ``a.b.c`` for a callee written as plain names, else None."""
    members: list[str] = []
    while isinstance(callee, MemberAccess):
        members.append(callee.member)
        callee = callee.object
    if not isinstance(callee, Identifier):
        return None
    return ".".join([callee.name, *reversed(members)])


def _bind_value_extreme(call: FuncCall) -> None:
    """Give the window pass the source and length in signature order."""
    name = call.callee.member
    intrinsic = sigs.TA_FUNCTIONS[name]
    signature = sigs.resolve_overload(intrinsic, len(call.args) + len(call.kwargs))
    names = [param.name for param in signature.params]
    if (len(call.args) > len(names)
            or set(call.kwargs) != set(names[len(call.args):])):
        return  # Leave malformed calls to the usual diagnostics.
    values = dict(zip(names, call.args))
    values.update(call.kwargs)
    values.setdefault("source", Identifier(name=sigs.TA_DEFAULT_SOURCE[name], loc=call.loc))
    call.args = [values[param.name] for param in intrinsic.primary.params]
    call.kwargs = {}


def _bind_logged_values(call: FuncCall) -> None:
    """Put a text and the values for its places, ``arg0`` and ``arg1``, behind
    each other, as a call without names has them. With another name, or with a
    gap in front of one, the text stands as it is written, without them."""
    values = logged_in_order(call)
    if values is not None:
        call.args, call.kwargs = values, {}


def _keyword_calls(root):
    for node, _depth in iter_ast_nodes(root):
        if not isinstance(node, FuncCall):
            continue
        if (isinstance(node.callee, MemberAccess) and node.callee.member in _EXTREMA_NAMES
                and ValueBindings.namespace_name(node.callee.object) == "ta"):
            _bind_value_extreme(node)
            continue
        if not node.kwargs:
            continue
        if (isinstance(node.callee, MemberAccess)
                and (ValueBindings.namespace_name(node.callee.object),
                     node.callee.member) in _TEXT_CALLS):
            _bind_logged_values(node)
            continue
        name = _dotted_name(node.callee)
        if name is None:
            continue
        func = keyword_bound_builtin(name)
        if func is not None:
            yield node, func


def bind_builtin_keywords(program: Program, *, filename: str | None = None) -> Program:
    for node, func in _keyword_calls(program):
        bind_intrinsic_arguments(node, func, filename=filename)

    # Parameter defaults live in annotations, outside the ordinary syntax walk.
    # Put valid arguments in their slots without diagnosing unused defaults.
    for definition in program.body:
        if not isinstance(definition, (FuncDef, MethodDef)):
            continue
        for default in (definition.annotations or {}).get("param_defaults", ()):
            if default is None:
                continue
            for node, func in _keyword_calls(default):
                if not func.variadic and bound_parameters(func, node):
                    bind_intrinsic_arguments(node, func, filename=filename)
    return program
