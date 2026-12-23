"""Bind registered builtin keyword arguments to their parameter positions.

TradingView names the parameters ``nz(source, replacement)`` and
``fixnan(source)``, and evaluates a call's arguments in parameter order
whatever order they are written in (TradingView probes ``kw_names`` and
``kw_order``: ``nz(replacement = r(), source = s())`` runs ``s`` first).
The analyzer and the codegen read these calls by position, so a keyword
form reached them as a call without its source (``nz(source = x)`` and
``fixnan(source = x)`` raised IndexError), with its replacement dropped
(``nz(x, replacement = y)`` read 0) or as a plain C++ cast (``int(x = v)`` of a
missing value). The support checker refuses a call whose arguments bind to none
of TradingView's signatures; this pass then rewrites every call that binds with
its arguments in parameter order.

It takes every built-in without a namespace, the functions of ``math`` and
``timeframe``, the accessors of ``strategy.closedtrades`` and
``strategy.opentrades``, and ``matrix.new``. A parameter that a call skips takes
its declared default (``matrix.new<float>(columns = 4)`` has no rows). The few
built-ins whose lowering asks for each argument by its name keep them
(``_READ_BY_NAME``), and so do the namespaces that aren't named here.
"""

from __future__ import annotations

from .analyzer.value_bindings import ValueBindings
from .ast_nodes import FuncCall, Identifier, MemberAccess, Program
from .intrinsic_binding import bind_intrinsic_arguments
from .limits import iter_ast_nodes
from . import signatures as sigs

# An input's title is told apart from none, and the forms of the others put one
# name at different places.
_READ_BY_NAME = frozenset({"input", "time", "time_close", "timestamp"})

# The window calls whose source and length are read by position.
_EXTREMA_NAMES = frozenset({"highest", "lowest"})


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


def bind_builtin_keywords(program: Program, *, filename: str | None = None) -> Program:
    for node, _depth in iter_ast_nodes(program):
        if not isinstance(node, FuncCall):
            continue
        if (isinstance(node.callee, MemberAccess) and node.callee.member in _EXTREMA_NAMES
                and ValueBindings.namespace_name(node.callee.object) == "ta"):
            _bind_value_extreme(node)
            continue
        if not node.kwargs:
            continue
        name = _dotted_name(node.callee)
        if name is None:
            continue
        func = keyword_bound_builtin(name)
        if func is None:
            continue
        bind_intrinsic_arguments(node, func, filename=filename)
    return program
