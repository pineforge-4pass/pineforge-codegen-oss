"""What the matrix functions give back, by the types of what they are given."""

from collections.abc import Callable

from .ast_nodes import ASTNode, FuncCall
from .signatures import MEAN, NUMBER, collection_result, method_result
from .symbols import TypeSpec


# Sums and products: whole numbers give whole numbers.
MATRIX_ARITHMETIC = frozenset({"sum", "diff", "mult", "pow", "kron"})


def matrix_right_side(call: FuncCall, *, namespace: bool = False) -> ASTNode | None:
    """The second operand of ``matrix.sum(id1, id2)`` and its kin."""
    place = int(namespace)
    return call.args[place] if len(call.args) > place else call.kwargs.get("id2")


def is_number_type(spec: TypeSpec | None) -> bool:
    return (spec is not None and spec.kind == "primitive"
            and spec.name in ("int", "int64", "float"))


def matrix_number_spec(method: str, matrix: TypeSpec | None) -> TypeSpec | None:
    """The type of a matrix call that gives one number, None for any other.

    ``avg`` of whole numbers is an int by its type. The number itself can
    still be a fraction."""
    if matrix is None or matrix.kind != "matrix" or not is_number_type(matrix.element):
        return None
    result = method_result("matrix", method)
    if result in (NUMBER, MEAN):
        return matrix.element
    return result if is_number_type(result) else None


def matrix_result_spec(
    method: str, call: FuncCall, matrix: TypeSpec | None,
    type_of: Callable[[ASTNode], TypeSpec | None], *, namespace: bool = False,
) -> TypeSpec | None:
    """The type of a matrix call that gives a matrix, an array or an element.

    ``matrix`` is the type of its first matrix. None for any other result, a
    plain number or a bool among them."""
    if matrix is None or matrix.kind != "matrix":
        return None
    result = method_result("matrix", method)
    if result is not None:
        return None if result.kind == "primitive" else collection_result(matrix, method)
    if method not in MATRIX_ARITHMETIC:
        return None
    right = matrix_right_side(call, namespace=namespace) if method != "pow" else None
    if method == "sum" and right is None:
        return None  # The sum of the elements.
    other = type_of(right) if right is not None else None
    whole = matrix.element == TypeSpec.primitive("int") and (
        method == "pow"
        or (other is not None and (other.element or other).name in ("int", "int64")))
    element = TypeSpec.primitive("int" if whole else "float")
    if method == "mult" and other is not None and other.kind == "array":
        return TypeSpec.array(element)
    return TypeSpec.matrix(element)
