"""Argument binding and result types for array calls."""

from __future__ import annotations

from collections.abc import Iterable
from typing import NoReturn

from . import signatures as sigs
from .ast_nodes import (
    ASTNode, FuncCall, FuncDef, MemberAccess, MethodDef, NaLiteral, Program, Subscript,
)
from .diagnostic_codes import render_diagnostic
from .errors import CompileError, Diagnostic, Level, Phase, SourceLocation
from .limits import iter_ast_nodes, syntax_children
from .pine_spelling import expr_start
from .symbols import SCALAR_TYPE_NAMES, PineType, TypeSpec


ARRAY_SCALAR_CTORS = {
    f"new_{name}": TypeSpec.array(TypeSpec.primitive(name)) for name in SCALAR_TYPE_NAMES
}
# The methods whose result needs storage of its own type: an array, an element or
# a string. The signatures tell the others too, but their existing numeric
# storage and bool adapters still apply.
ARRAY_TYPED_RESULTS = frozenset(
    method for method in sigs.ARRAY_METHOD_PARAMETERS
    if (result := sigs.method_result("array", method)) is not None
    and (result in (sigs.ELEMENT, sigs.SAME, TypeSpec.primitive("string"))
         or result.kind == "array")
)


def array_arguments(
    method: str, args: list[ASTNode], kwargs: dict[str, ASTNode],
) -> list[ASTNode] | None:
    """Bind a call with its receiver first; leave gaps to the existing binder."""
    names = sigs.ARRAY_METHOD_PARAMETERS.get(method)
    if names is None:
        return None
    count = len(args) + len(kwargs)
    supplied = names[len(args):count]
    if count > len(names) or kwargs.keys() != set(supplied):
        return None
    record = sigs.ARRAY_FUNCTIONS.get(method)
    optional = (sigs.ARRAY_OPTIONAL_PARAMS.get(method, {}) if record is None else
                {p.name for p in record.primary.params if p.default is not None})
    if any(name not in optional for name in names[count:]):
        return None
    return [*args, *(kwargs[name] for name in supplied)]


def bind_array_namespace_calls(program: Program) -> None:
    """Give analysis and request lowering the same nodes as a positional call."""
    from .analyzer.value_bindings import ValueBindings

    stack = [program]
    while stack:
        call = stack.pop()
        stack.extend(syntax_children(call))
        if isinstance(call, (FuncDef, MethodDef)):
            stack.extend(arg for arg in (call.annotations or {}).get("param_defaults", ())
                         if arg is not None)
        if not isinstance(call, FuncCall) or not call.kwargs:
            continue
        callee = call.callee
        if (not isinstance(callee, MemberAccess)
                or ValueBindings.namespace_name(callee.object) != "array"):
            continue
        bound = array_arguments(callee.member, call.args, call.kwargs)
        if bound is not None:
            call.args = bound
            call.kwargs = {}


class PresentReads(Exception):
    """The analyzer met reads ``a[0]`` in whose place ``a`` itself has to stand
    (``name_present_reads``): the translation starts over with them."""

    def __init__(self, reads: frozenset) -> None:
        super().__init__(reads)
        self.reads = reads


def read_key(read: Subscript) -> tuple | None:
    """A history read's identity across the passes of one translation: where it
    is written."""
    loc = read.loc
    return None if loc is None else (loc.file, loc.line, loc.col)


def name_present_reads(program: Program, reads: frozenset) -> None:
    """Write ``a`` for each ``a[0]`` that ``reads`` names (``read_key``).

    The past of an array, a matrix or a map is a copy that the script can't
    change (``collection_history``). At a zero offset there is no past:
    TradingView gives the collection itself (fixtures/array_history_tv,
    ahist_zero_push), so ``b = a[0]`` is a second name of it, as ``b = a`` is.
    """
    from .collection_history import literal_offset
    from .security_contexts import replace_nodes

    if not reads:
        return
    names = {
        id(node): node.object for node, _depth in iter_ast_nodes(program)
        if isinstance(node, Subscript) and literal_offset(node) == 0
        and read_key(node) in reads}
    # A choice in front of a mark, (c ? a[0] : b)[0], can hold another one.
    for tree in (program, *names.values()):
        replace_nodes(tree, names)


def array_from_element_type(
    arguments: Iterable[tuple[ASTNode, TypeSpec | None]],
) -> TypeSpec | None:
    """A bare na takes its peers' type; a cast of na has its own type."""
    elements = [spec for arg, spec in arguments if not isinstance(arg, NaLiteral)]
    if not elements:
        return TypeSpec.primitive("float")
    kinds = {spec.name if spec.kind == "primitive" else None
             for spec in elements if spec is not None}
    if kinds <= {"int", "int64", "float"}:
        if "float" in kinds:
            return TypeSpec.primitive("float")
        if "int64" in kinds and all(elements):
            return TypeSpec.primitive("int64")
    return elements[0]


# The elements that a list of decimals has no room for.
NOT_NUMBERS = frozenset(map(TypeSpec.primitive, ("bool", "string", "color")))

# On an ``array.from`` in the body of a function: the element type that the
# definition shows, before any call gives its parameters a type, and whether it
# leaves the type of a value in the list open.
DEFINED_ELEMENT = "defined_element"
OPEN_ELEMENT = "open_element"


def element_in_every_call(call: ASTNode, element: TypeSpec | None) -> TypeSpec | None:
    """The element of a written list, the same number type for every call.

    A list made of arguments without a written type holds decimals in the
    definition. It holds them in each copy of the function and in the variable
    that takes it as well: a decimal has room for a whole number.
    """
    defined = (call.annotations or {}).get(DEFINED_ELEMENT)
    if (element is not None and element.kind == "primitive"
            and element.name in ("int", "int64")
            and defined == TypeSpec.primitive("float")):
        return defined
    return element


def array_result_spec(method: str, receiver: TypeSpec | None) -> TypeSpec | None:
    if receiver is None or receiver.kind != "array" or method not in ARRAY_TYPED_RESULTS:
        return None
    return sigs.collection_result(receiver, method)


def array_value_type(method: str) -> PineType:
    """The type a method gives back, where it is the same for every array."""
    result = sigs.method_result("array", method)
    if result is None or result.kind != "primitive" or result == sigs.NUMBER:
        return PineType.UNKNOWN
    return PineType(result.name)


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
