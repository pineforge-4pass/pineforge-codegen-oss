"""Argument binding and result types for array calls."""

from __future__ import annotations

from typing import NoReturn

from . import signatures as sigs
from .ast_nodes import ASTNode, FuncCall
from .diagnostic_codes import render_diagnostic
from .errors import CompileError, Diagnostic, Level, Phase, SourceLocation
from .pine_spelling import expr_start
from .symbols import TypeSpec


_ARRAY_NEW_RESULT_ELEMENTS = {"abs": "float", "standardize": "float", "sort_indices": "int"}
_ARRAY_SAME_TYPE_RESULTS = frozenset({"copy", "slice", "concat"})
_ARRAY_ELEMENT_RESULTS = frozenset({"get", "first", "last", "pop", "shift", "remove"})
ARRAY_TYPED_RESULTS = (
    _ARRAY_NEW_RESULT_ELEMENTS.keys() | _ARRAY_SAME_TYPE_RESULTS | _ARRAY_ELEMENT_RESULTS
)


def array_result_spec(method: str, receiver: TypeSpec | None) -> TypeSpec | None:
    if receiver is None or receiver.kind != "array":
        return None
    if method in _ARRAY_SAME_TYPE_RESULTS:
        return receiver
    if method in _ARRAY_ELEMENT_RESULTS:
        return receiver.element
    if element := _ARRAY_NEW_RESULT_ELEMENTS.get(method):
        return TypeSpec.array(TypeSpec.primitive(element))
    return None


def _error(node: ASTNode, message: str) -> NoReturn:
    location = expr_start(node).loc or SourceLocation("<input>", 1, 1, 1)
    raise CompileError([Diagnostic(
        level=Level.ERROR, phase=Phase.CODEGEN, location=location, message=message,
    )])


def bind_array_constructor_arguments(
    node: FuncCall, method: str,
) -> tuple[ASTNode | None, ...]:
    """Return supplied arguments in parameter order, with holes left as None.

    Written order is syntax provenance only: refusing a positional after a
    keyword belongs to the generic argument-order rule. Valid constructor
    arguments are evaluated in formal order.
    Defaults and element typing belong to the existing constructor lowering.
    """
    names = sigs.ARRAY_NEW_PARAMETERS
    key = f"array.{method}"
    names_count = len(names)
    args_count = len(node.args)
    if args_count > names_count:
        _error(
            node.args[names_count],
            render_diagnostic("PF-E2026", {
                "key": key, "names_count": names_count, "args_count": args_count,
            })[0],
        )
    bound = dict(zip(names, node.args))
    for name, arg in node.kwargs.items():
        if name not in names:
            _error(arg, render_diagnostic("PF-E2027", {"key": key, "name": name})[0])
        if name in bound:
            _error(arg, render_diagnostic("PF-E2024", {"key": key, "name": name})[0])
        bound[name] = arg
    return tuple(bound.get(name) for name in names)
