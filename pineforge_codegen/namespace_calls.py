"""Whose function ``X.f(...)`` is when a script also has a value named X.

A variable or a parameter may be named like a built-in namespace or like one of
the script's own types. TradingView then still means the function of the
namespace or the type wherever that has one named f, ``math.abs(x)`` beside
``float math``. Any other name is a method of the value: ``math.twice()``.
"""

from __future__ import annotations

from functools import lru_cache

from . import signatures as sigs
from .ast_nodes import (
    ASTNode, BinOp, BoolLiteral, FuncCall, Identifier, MemberAccess, MethodDef, NumberLiteral,
    Program, StringLiteral, TypeDecl, UnaryOp,
)


# What a call must give the two functions of a type, ``cell.new`` and
# ``cell.copy``.
_TYPE_FUNCTIONS = {"new": 0, "copy": 1}
_REQUEST_FUNCTIONS = frozenset({
    "currency_rate", "dividends", "earnings", "economic", "financial", "footprint",
    "quandl", "security", "security_lower_tf", "seed", "splits",
})
_TICKER_FUNCTIONS = frozenset({
    "heikinashi", "inherit", "kagi", "linebreak", "modify", "new", "pointfigure",
    "renko", "standard",
})
# What a call must give the functions of a table, the table included.
_TABLE_FUNCTIONS = {
    "new": 0, "delete": 1, "cell": 3, "clear": 3, "merge_cells": 5,
    **dict.fromkeys((
        "set_bgcolor", "set_border_color", "set_border_width", "set_frame_color",
        "set_frame_width", "set_position",
    ), 2),
    **dict.fromkeys((
        "cell_set_bgcolor", "cell_set_height", "cell_set_text", "cell_set_text_color",
        "cell_set_text_font_family", "cell_set_text_formatting", "cell_set_text_halign",
        "cell_set_text_size", "cell_set_text_valign", "cell_set_tooltip", "cell_set_width",
    ), 4),
}


def _array_arguments(name: str) -> int:
    parameters = sigs.ARRAY_METHOD_PARAMETERS.get(name, ())
    record = sigs.ARRAY_FUNCTIONS.get(name)
    optional = {*sigs.ARRAY_OPTIONAL_PARAMS.get(name, ()),
                *(p.name for p in (record.primary.params if record else ())
                  if p.default is not None)}
    return sum(parameter not in optional for parameter in parameters)


@lru_cache(maxsize=None)
def _needed_arguments(namespace: str, name: str) -> int | None:
    """How many arguments a call of the function must give, None when the
    namespace has no function of that name.

    The number counts for functions of an array, a map, a matrix or a drawing,
    which are methods of such a value too. The others have no such second form
    and are given as 0.
    """
    from . import support_checker as known
    from .codegen.drawing import _DRAWING_METHOD_PARAMS
    from .codegen.tables import MATRIX_METHOD_KWARGS, MATRIX_OPTIONAL_PARAMS

    if namespace == "table":
        return _TABLE_FUNCTIONS.get(name)
    functions = {
        "array": known.SUPPORTED_ARRAY,
        "color": known.SUPPORTED_COLOR_FUNC,
        "input": known.SUPPORTED_INPUT,
        "log": known.SUPPORTED_LOG,
        "map": known.SUPPORTED_MAP,
        "math": known.SUPPORTED_MATH,
        "matrix": known.SUPPORTED_MATRIX,
        "polyline": ("new", "delete"),
        "request": _REQUEST_FUNCTIONS,
        "runtime": known.SUPPORTED_RUNTIME_FUNC,
        "str": known.SUPPORTED_STR,
        "strategy": sigs.STRATEGY_FUNCTIONS,
        "syminfo": sigs.SYMINFO_FUNCTIONS,
        "ta": known.SUPPORTED_TA,
        "ticker": _TICKER_FUNCTIONS,
        "timeframe": known.SUPPORTED_TIMEFRAME_FUNC,
        **known._DRAWING_SUPPORTED_BY_NS,
    }.get(namespace, ())
    if name not in functions:
        return None
    if name == "new":
        return 0
    if namespace == "array":
        return _array_arguments(name)
    if namespace == "map":
        return len(sigs.MAP_FUNCTIONS[name].param_names)
    if namespace == "matrix":
        optional = MATRIX_OPTIONAL_PARAMS.get(name, ())
        return 1 + sum(parameter not in optional
                       for parameter in MATRIX_METHOD_KWARGS.get(name, ()))
    if namespace == "polyline":
        return 1
    if namespace in known._DRAWING_SUPPORTED_BY_NS:
        # A setter that only changes the look takes the one new value.
        return 1 + len(_DRAWING_METHOD_PARAMS.get(
            (namespace, name), ("value",) if name.startswith("set_") else ()))
    return 0


# The converter tells the calls of these namespaces by their spelling.
_READ_BY_SPELLING = frozenset({
    "array", "box", "color", "input", "label", "line", "linefill", "log", "map",
    "math", "matrix", "request", "runtime", "str", "strategy", "ta", "ticker", "timeframe",
})


def needs_own_name(call: FuncCall) -> bool:
    """Whether a value named X takes a private name because its method would be
    read as a call of the namespace X: ``math.twice()``."""
    namespace = call.callee.object.name
    return (namespace in _READ_BY_SPELLING
            and _needed_arguments(namespace, call.callee.member) is None)


def _is_plain_value(argument: ASTNode) -> bool:
    """Whether an argument can be no array, map, matrix or drawing."""
    return (isinstance(argument, (BinOp, BoolLiteral, NumberLiteral, StringLiteral, UnaryOp))
            or isinstance(argument, MemberAccess)
            and isinstance(argument.object, Identifier) and argument.object.name == "order"
            and argument.member in ("ascending", "descending"))


class NamespaceCalls:
    """The calls of a script that a value of the same name does not take over."""

    def __init__(self, program: Program) -> None:
        self._types = {node.name for node in program.body if isinstance(node, TypeDecl)}
        self._methods = {node.name for node in program.body if isinstance(node, MethodDef)}

    def names_function(self, call: FuncCall) -> bool:
        """Whether ``X.f(...)`` is the function of the namespace or type X.

        TradingView refuses a call that leaves out an argument the function
        needs. Here it stays a method of the value: ``map.get("key")``,
        ``array.sort(order.descending)``, or ``math.abs()`` where the script
        has a method ``abs``.
        """
        callee = call.callee
        if not isinstance(callee, MemberAccess) or not isinstance(callee.object, Identifier):
            return False
        namespace, name = callee.object.name, callee.member
        needed = (_TYPE_FUNCTIONS.get(name) if namespace in self._types
                  else _needed_arguments(namespace, name))
        if needed is None or needed and call.args and _is_plain_value(call.args[0]):
            return False
        given = len(call.args) + len(call.kwargs)
        return given >= needed and (given > 0 or name not in self._methods)

    def uses_namespace(self, call: FuncCall, written: str | None = None) -> bool:
        """Whether ``X.f(...)`` calls a function that the built-in namespace X has.

        That is so for ``box.new(...)`` beside a type named ``box``, but not for
        ``order.new(...)`` of a type named ``order``: the namespace has no ``new``.
        ``written`` is the script's own spelling of X, if a type named so has a
        private name by now.
        """
        return (self.names_function(call)
                and _needed_arguments(written or call.callee.object.name,
                                      call.callee.member) is not None)
