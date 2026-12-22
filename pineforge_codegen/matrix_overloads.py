"""What the matrix functions give back, by the types of what they are given."""

from collections.abc import Callable

from .ast_nodes import ASTNode, FuncCall
from .symbols import TypeSpec


# The same elements in a new matrix.
_SAME_ELEMENTS = frozenset({"copy", "submatrix", "transpose", "concat"})
# A matrix of floats, whatever numbers it is made from.
_FLOAT_MATRICES = frozenset({"inv", "pinv", "eigenvectors"})
# Sums and products: whole numbers give whole numbers.
_ARITHMETIC = frozenset({"sum", "diff", "mult", "pow", "kron"})


def matrix_right_side(call: FuncCall, *, namespace: bool = False) -> ASTNode | None:
    """The second operand of ``matrix.sum(id1, id2)`` and its kin."""
    place = int(namespace)
    return call.args[place] if len(call.args) > place else call.kwargs.get("id2")


def is_number_type(spec: TypeSpec | None) -> bool:
    return (spec is not None and spec.kind == "primitive"
            and spec.name in ("int", "int64", "float"))


def matrix_result_spec(
    method: str, call: FuncCall, matrix: TypeSpec | None,
    type_of: Callable[[ASTNode], TypeSpec | None], *, namespace: bool = False,
) -> TypeSpec | None:
    """The type of a matrix call that gives a matrix, an array or an element.

    ``matrix`` is the type of its first matrix. None for any other result, a
    plain number or a bool among them."""
    if matrix is None or matrix.kind != "matrix":
        return None
    if method == "get":
        return matrix.element
    if method in ("row", "col"):
        return TypeSpec.array(matrix.element)
    if method == "eigenvalues":
        return TypeSpec.array(TypeSpec.primitive("float"))
    if method in _SAME_ELEMENTS:
        return matrix
    if method in _FLOAT_MATRICES:
        return TypeSpec.matrix(TypeSpec.primitive("float"))
    if method not in _ARITHMETIC:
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
