"""Pine operator overloads over semantic types, independent of C++ storage."""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache, reduce

from ..ast_nodes import ASTNode, FuncCall
from ..builtin_constants import constant_value, is_builtin_enum
from ..intrinsic_binding import deciding_arguments
from ..signatures import MEAN, NUMBER, FuncSig, IntrinsicFunc, Param
from ..symbols import PineType, TypeSpec, public_type_name


def reference_value_type(name: str | None) -> TypeSpec | None:
    """Semantic reference identity, independently of its emitted storage."""
    return (TypeSpec.udt(name) if name in {
        "line", "label", "box", "table", "linefill", "chart.point",
    } else None)


def _is_number(spec: TypeSpec | None) -> bool:
    return (spec is not None and spec.kind == "primitive"
            and spec.name in {"int", "int64", "float", "number"})


def _takes(parameter: Param, actual: TypeSpec) -> bool:
    if parameter.pine_type in (PineType.INT, PineType.FLOAT):
        return _is_number(actual)
    return actual == TypeSpec.primitive(parameter.pine_type.value)


def _form_result(form: FuncSig, sources: list[TypeSpec | None]) -> TypeSpec | None:
    """What one form gives, by the types of the arguments that decide it."""
    if form.returns_tuple:
        return None
    result = (reduce(join_value_types, sources) if sources and None not in sources
              else form.value_type)
    # A mean of ints is one to the type check, and still can hold a half.
    is_open = MEAN in (result, form.result) and result != TypeSpec.primitive("float")
    return NUMBER if is_open else result


def builtin_result(
    function: IntrinsicFunc | None, call: FuncCall,
    type_of: Callable[[ASTNode], TypeSpec | None] = lambda value: None,
) -> TypeSpec | None:
    """The type of a built-in function's value, as its signatures give it.

    Where an argument decides, ``type_of`` tells its type, and of several forms
    those count that take it. "number" is a proof for the operators, not a type
    that stores a value: the value is numeric, an int or a float. None is a
    type that stays open.
    """
    if function is None:
        return None
    results = []
    for form in function.signatures:
        sources = []
        for parameter, value in deciding_arguments(function, form, call):
            actual = None if value is None else type_of(value)
            if actual == TypeSpec.primitive("na"):
                actual = None
            if actual is not None and not _takes(parameter, actual):
                break
            sources.append(actual)
        else:
            results.append(_form_result(form, sources))
    if not results:
        results = [_form_result(form, []) for form in function.signatures]
    if all(result == results[0] for result in results):
        return results[0]
    return NUMBER if all(map(_is_number, results)) else None


# Each signature is (operand domains, result domain). "same" is one bound,
# nominal type variable: collections and objects can be selected, but that
# does not give them arithmetic or equality operators.
_NUMERIC_BINARY = ((("number", "number"), "number"),)
# Bold and italic together are written as a sum.
_TEXT_FORMAT = constant_value("text", "format_bold").type_spec
_EQUALITY = tuple(
    ((domain, domain), "bool")
    for domain in ("number", "bool", "string", "color", "line", "label", "enum")
)
OPERATOR_OVERLOADS = {
    (1, "+"): ((("number",), "number"),),
    (1, "-"): ((("number",), "number"),),
    (1, "not"): ((("bool",), "bool"),),
    (2, "+"): _NUMERIC_BINARY + (
        (("string", "string"), "string"), ((_TEXT_FORMAT, _TEXT_FORMAT), _TEXT_FORMAT)),
    (2, "-"): _NUMERIC_BINARY,
    (2, "*"): _NUMERIC_BINARY,
    (2, "/"): ((("number", "number"), "float"),),
    (2, "%"): _NUMERIC_BINARY,
    (2, "=="): _EQUALITY,
    (2, "!="): _EQUALITY,
    **{
        (2, op): ((("number", "number"), "bool"),)
        for op in ("<", "<=", ">", ">=")
    },
    **{
        (2, op): ((("bool", "bool"), "bool"),)
        for op in ("and", "or")
    },
    (3, "?:"): (
        (("bool", "number", "number"), "number"),
        (("bool", "same", "same"), "same"),
    ),
}


def join_value_types(
    left: TypeSpec, right: TypeSpec, *, invariant: bool = False,
) -> TypeSpec | None:
    """Join values, retaining nominal identity and invariant type arguments."""
    if not invariant:
        if left == TypeSpec.primitive("na"):
            return None if right == TypeSpec.primitive("bool") else right
        if right == TypeSpec.primitive("na"):
            return None if left == TypeSpec.primitive("bool") else left
        if (left.kind == right.kind == "primitive"
                and left.name in {"int", "int64", "float", "number"}
                and right.name in {"int", "int64", "float", "number"}):
            return TypeSpec.primitive(
                "float" if "float" in {left.name, right.name}
                else "number" if "number" in {left.name, right.name} else "int",
            )
    if left.kind != right.kind:
        return None
    left_name = "int" if left.kind == "primitive" and left.name == "int64" else left.name
    right_name = "int" if right.kind == "primitive" and right.name == "int64" else right.name
    if left_name is not None and right_name is not None and left_name != right_name:
        return None
    arguments = {}
    for field in ("element", "key", "value"):
        first, second = getattr(left, field), getattr(right, field)
        if first is None or second is None:
            arguments[field] = first or second
        else:
            joined = join_value_types(first, second, invariant=True)
            if joined is None:
                return None
            arguments[field] = joined
    return TypeSpec(left.kind, name=left.name or right.name, **arguments)


# What TradingView refuses where a script itself declares a type, by the place
# and that type: values of these types. Each pair is recorded there, and only
# what is recorded stands here. That a bool is never na has refusals of its own.
REFUSED_VALUES = {
    # The first value of a variable, and one that it is given later.
    ("first value", "int"): frozenset({"float"}),
    ("first value", "float"): frozenset({"string"}),
    ("first value", "bool"): frozenset({"int", "float"}),
    ("later value", "int"): frozenset({"float"}),
    ("later value", "bool"): frozenset({"float"}),
    # A field in ``new()``, and one that is written later.
    ("new", "float"): frozenset({"bool"}),
    ("new", "bool"): frozenset({"int", "float"}),
    ("field", "float"): frozenset({"bool"}),
    ("field", "bool"): frozenset({"float"}),
    # A parameter of a function or a method.
    ("parameter", "int"): frozenset({"float"}),
    ("parameter", "bool"): frozenset({"int", "float"}),
}
# What C++ holds a value of a type in. It turns one number into another by
# itself, and a value of one of these kinds into none of another.
_HELD_AS = {
    **dict.fromkeys(("int", "float", "number", "bool", "color"), "number"),
    **dict.fromkeys(("array", "matrix", "map"), "collection"),
    **{name: name for name in ("string", "line", "box", "label", "linefill", "polyline")},
}


def is_refused_value(
    actual: str, declared: str, place: str | None = None, *, assigned: bool = False,
) -> bool:
    """Whether a value of the type ``actual`` is refused where ``declared`` is
    written. Both are named as in a script.

    What TradingView refuses comes first. What is not recorded is taken, except
    where no C++ can hold the value: a text is no number, a list is neither. A
    number that is ``assigned`` to a text that is there already compiles.

    The place "element" is that of a value in an array, a matrix or a map and
    of a map's key. TradingView asks for the type of the elements there
    (CE10123), and only an int for a float is another one that goes in.
    """
    # "number" is an int or a float: which one is open.
    numbers = {"int", "float", "number"}
    if place == "element":
        return actual not in (declared, "na") and (
            not {actual, declared} <= numbers or (actual, declared) == ("float", "int"))
    refused = REFUSED_VALUES.get((place, declared), frozenset())
    if actual in refused or actual == "number" and refused >= {"int", "float"}:
        return True
    held, wanted = (_HELD_AS.get(name.partition("<")[0]) for name in (actual, declared))
    if None in (held, wanted) or held == wanted:
        return False
    return not (assigned and (held, wanted) == ("number", "string"))


def refuses_elements(declared: TypeSpec, actual: TypeSpec) -> bool:
    """Whether a collection of one type refuses the elements of another one, as
    a matrix those of an array that becomes its row."""
    return any(
        is_refused_value(public_type_name(given), public_type_name(wanted), "element")
        for wanted, given in (
            (declared.element, actual.element), (declared.key, actual.key),
            (declared.value, actual.value))
        if None not in (wanted, given))


# The operators of one script ask for the same few pairs of types.
@lru_cache(maxsize=1024)
def resolve_operator(
    op: str, operands: tuple[TypeSpec | None, ...],
) -> tuple[TypeSpec | None, int | None]:
    """Return a result type, or the first operand exhausting the overloads.

    None is an unresolved constraint, never a numeric default. Bare na can
    acquire a nullable domain; bool has no missing value in Pine v6. Direct
    equality with bare na has a separate syntax restriction in the analyzer.
    """
    # Legacy callable inference also uses non-value sentinels for a result
    # whose family is not established. They cannot constrain a value slot.
    operands = tuple(
        None if actual in {
            TypeSpec.primitive("unknown"), TypeSpec.primitive("void"),
        } else actual for actual in operands
    )
    if op not in {"==", "!="}:
        # Enum identities establish equality constraints; their other
        # operator contracts still have no proven domain here.
        operands = tuple(
            None if actual is not None and actual.kind == "enum"
            and not is_builtin_enum(actual) else actual
            for actual in operands
        )
    if op == "?:":
        condition, left, right = operands
        if condition is not None and condition != TypeSpec.primitive("bool"):
            return None, 0
        if left is None or right is None:
            return None, None
        # A packed color can be typed as a number. That does not prove an
        # incompatible selection, so leave the join open.
        names = {left.name, right.name}
        if (left.kind == right.kind == "primitive"
                and "color" in names and names <= {"color", "int", "int64", "float"}):
            return None, None
        if (left.kind == right.kind and left.kind in {"array", "matrix", "map"}
                and left != right):
            # Element compatibility belongs to the existing typed slot check;
            # the selection itself establishes no common collection type.
            return None, None
    candidates = [
        (domains, result, None, False)
        for domains, result in OPERATOR_OVERLOADS[(len(operands), op)]
    ]
    for index, actual in enumerate(operands):
        remaining = []
        for domains, result, bound, missing in candidates:
            domain = domains[index]
            if actual is None:
                # An open slot keeps its candidates, but cannot erase a
                # proven peer that fits no signature at its own position.
                remaining.append((domains, result, bound, missing))
                continue
            is_na = actual == TypeSpec.primitive("na")
            if domain in {"same", "enum"}:
                if domain == "enum" and actual.kind != "enum":
                    continue
                if is_na:
                    if bound != TypeSpec.primitive("bool"):
                        remaining.append((domains, result, bound, True))
                elif not (missing and actual == TypeSpec.primitive("bool")):
                    joined = actual if bound is None else join_value_types(bound, actual)
                    if joined is not None:
                        remaining.append((domains, result, joined, missing))
                continue
            if is_na:
                matches = domain != "bool"
            elif domain == "number":
                matches = actual.kind == "primitive" and actual.name in {
                    "int", "int64", "float", "number",
                }
            elif domain in {"line", "label"}:
                matches = actual == TypeSpec.udt(domain)
            elif isinstance(domain, TypeSpec):
                matches = actual == domain
            else:
                matches = actual == TypeSpec.primitive(domain)
            if matches:
                remaining.append((domains, result, bound, missing))
        if not remaining:
            return None, index
        candidates = remaining
    if any(actual is None for actual in operands):
        return None, None
    _domains, result, bound, _missing = candidates[0]
    if result == "same":
        return bound, None
    if isinstance(result, TypeSpec):
        return result, None
    if result == "number":
        numeric = [
            actual for actual in operands
            if actual is not None and actual.name != "bool"
        ]
        result = (
            "float" if any(t.name in {"float", "na"} for t in numeric)
            else "number" if any(t.name == "number" for t in numeric)
            else "int"
        )
    return TypeSpec.primitive(result), None
