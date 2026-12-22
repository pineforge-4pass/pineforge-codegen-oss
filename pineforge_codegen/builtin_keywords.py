"""Bind registered builtin keyword arguments to their parameter positions.

TradingView names the parameters ``nz(source, replacement)`` and
``fixnan(source)``, and evaluates a call's arguments in parameter order
whatever order they are written in (TradingView probes ``kw_names`` and
``kw_order``: ``nz(replacement = r(), source = s())`` runs ``s`` first).
The analyzer and the codegen read these calls by position, so a keyword
form reached them as a call without its source (``nz(source = x)`` and
``fixnan(source = x)`` raised IndexError) or with its replacement dropped
(``nz(x, replacement = y)`` read 0). The support checker refuses a call
whose arguments bind to none of TradingView's signatures; this pass then
rewrites every call that binds with its arguments in parameter order.
Registered math records with complete keyword sets use the same binding,
so their supplied expressions reach analysis and requested-helper emission
positionally, including both overloads of ``math.round``.

``timeframe.from_seconds`` also binds its required ``seconds`` argument here.
The calls whose single parameter is a timeframe or a trade number
(``timeframe.change``, ``timeframe.in_seconds``, the accessors of
``strategy.closedtrades`` and ``strategy.opentrades``) take the same route: the
lowering reads their argument by position, so a keyword spelling was read as a
call without its argument (the chart's timeframe, trade 0) and raised no
diagnostic. So does ``na``: the analyzer visits its argument by position, and a
``ta`` call it doesn't visit has no state to compute from.
So does ``matrix.new``, whose lowering read ``rows``, ``columns``
and ``initial_value`` by position (``matrix.new<float>(rows = 2, columns = 3)``
built a matrix with no rows and no columns); a count it skips takes its default
(0). The conversions ``int``, ``float``, ``bool`` and ``string`` also read
their sole argument by position. Bind ``x`` here so ``int(x = close)`` and
``int(close)`` reach the same type inference and conversion.

Records with verified keyword sets reject unknown names here. These
records are bound here only
(``keyword_bound_builtin``): the support checker's arity policy for them is
unchanged.
"""

from __future__ import annotations

from .analyzer.value_bindings import ValueBindings
from .ast_nodes import FuncCall, Identifier, MemberAccess, Program
from .finite_ta_length import _EXTREMA_NAMES
from .intrinsic_binding import bind_intrinsic_arguments
from .limits import iter_ast_nodes
from . import signatures as sigs

POSITIONAL_BUILTINS = {
    "nz": sigs.BUILTIN_FUNCTIONS["nz"],
    "fixnan": sigs.BUILTIN_FUNCTIONS["fixnan"],
    "timeframe.from_seconds": sigs.BUILTIN_FUNCTIONS["timeframe.from_seconds"],
}

# Calls whose lowering reads its arguments by position (see above).
KEYWORD_ONLY_BOUND_BUILTINS = {
    "na": sigs.BUILTIN_FUNCTIONS["na"],
    "int": sigs.BUILTIN_FUNCTIONS["int"],
    "float": sigs.BUILTIN_FUNCTIONS["float"],
    "bool": sigs.BUILTIN_FUNCTIONS["bool"],
    "string": sigs.BUILTIN_FUNCTIONS["string"],
    "timeframe.change": sigs.BUILTIN_FUNCTIONS["timeframe.change"],
    "timeframe.in_seconds": sigs.BUILTIN_FUNCTIONS["timeframe.in_seconds"],
    "matrix.new": sigs.MATRIX_NEW,
}


def positional_builtin(name: str) -> sigs.IntrinsicFunc | None:
    """Resolve the current registry record, including replaced math records."""
    if name in POSITIONAL_BUILTINS:
        return POSITIONAL_BUILTINS[name]
    namespace, separator, short_name = name.partition(".")
    if separator and namespace == "math":
        intrinsic = sigs.get_intrinsic(namespace, short_name)
        if intrinsic is not None and (intrinsic.keyword_names_verified or intrinsic.variadic):
            return intrinsic
    return None


def keyword_bound_builtin(name: str) -> sigs.IntrinsicFunc | None:
    """The record whose keyword arguments this pass binds: ``positional_builtin``'s
    and the one-parameter calls whose arity the support checker does not judge."""
    return (positional_builtin(name)
            or KEYWORD_ONLY_BOUND_BUILTINS.get(name)
            or sigs.TRADE_ACCESSOR_FUNCTIONS.get(name))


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
    """Give both window passes the source and length in signature order."""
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
