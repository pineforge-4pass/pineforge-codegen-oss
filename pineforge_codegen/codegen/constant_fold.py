"""Bounded numeric folding for constructor expressions, without Python execution.

``ast`` only parses syntax here. No expression-supplied object, attribute or
callable is resolved: even ``math.sin`` is a fixed spelling in a local table.
The numeric constructor folder rejects unsupported and non-finite expressions.
"""

from __future__ import annotations

import ast
import math
import operator
from collections.abc import Mapping
from dataclasses import dataclass

from ..ast_nodes import (
    BinOp, BoolLiteral, FuncCall, Identifier, MemberAccess, NaLiteral,
    NumberLiteral, StringLiteral, Ternary, UnaryOp,
)
from ..intrinsic_binding import validate_intrinsic_keywords
from ..limits import MAX_NESTING_DEPTH
from ..signatures import get_intrinsic, get_param_names, resolve_overload
from ..symbols import PineType


_BINARY = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: math.fmod,
}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _round_whole(value: float) -> float:
    """Match std::round without adding half to a value just below a tie."""
    fraction, whole = math.modf(value)
    if abs(fraction) >= 0.5:
        return whole + math.copysign(1.0, value)
    return whole


def _integral_double(operation, value: float) -> float:
    # Python floor and ceil return integers, losing the sign of zero.
    return math.copysign(operation(value), value) if math.isfinite(value) else value


def _whole_steps(value: float, step: float) -> float:
    if step == _integral_double(math.floor, step):
        return _round_whole(_float_arithmetic("/", value, step))

    # Divide only the remainder, in the same order as the generated helper.
    magnitude = abs(value)
    steps_per_block = max(1.0, _integral_double(math.floor, 1.0 / step + 0.5))
    block = steps_per_block * step
    blocks = _integral_double(math.floor, magnitude / block)
    remainder = magnitude - blocks * block
    half_step_margin = 1e-10
    steps = blocks * steps_per_block + _integral_double(
        math.ceil, remainder / step - 0.5 + half_step_margin,
    )
    return math.copysign(steps, value)


def _pine_round(value: int | float, precision: int | float | None = None):
    number = float(value)
    if precision is None:
        return _round_whole(number)
    digits = float(precision)
    if math.isnan(digits):
        return digits
    if not math.isfinite(number):
        return number
    try:
        scale = math.pow(10.0, digits)
    except OverflowError:
        scale = math.inf
    step = _float_arithmetic("/", 1.0, scale)
    return _float_arithmetic("/", _whole_steps(number, step), scale)


_FUNCTIONS = {
    "abs": abs,
    "round": _pine_round,
    "math.abs": abs,
    "math.round": _pine_round,
    # sqrt/ceil/floor previously took a failed import rewrite and did not
    # fold. Keep that domain unchanged: newly admitting sqrt under a numeric
    # fold, for example, can disagree with the existing C++ runtime round.
    "math.pow": math.pow,
    "math.exp": math.exp,
    "math.log": math.log,
    "math.log10": math.log10,
    "math.sin": math.sin,
    "math.cos": math.cos,
    "math.tan": math.tan,
    "math.asin": math.asin,
    "math.acos": math.acos,
    "math.atan": math.atan,
}
_CONSTANTS = {"math.pi": math.pi, "math.e": math.e}

# Folding is optional. Bound parser work, tree traversal and integer growth;
# rejection retains the original expression for the caller's existing guard.
_MAX_SOURCE_LENGTH = 8192
_MAX_NODES = 512
_MAX_DEPTH = 64
_MAX_INTEGER_BITS = 1024


def _numeric(value: object) -> int | float | bool:
    if type(value) is bool:
        return value
    if type(value) is int and value.bit_length() <= _MAX_INTEGER_BITS:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    raise ValueError("not a bounded numeric constant")


def _spelling(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if (isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "math"):
        return f"math.{node.attr}"
    raise ValueError("not an allowed numeric spelling")


def fold_numeric_expression(
    expression: str, known_values: Mapping[str, object],
) -> int | float | bool | None:
    """Return a numeric constant, or None when the syntax cannot be folded.

    Names resolve only to caller-provided primitive numbers. Calls resolve
    only to the fixed functions above and accept positional numeric arguments.
    Attribute chains, indexing, containers, comprehensions, lambda expressions,
    arbitrary call targets and keyword/unpacked arguments are never evaluated.
    """
    if len(expression) > _MAX_SOURCE_LENGTH:
        return None

    def visit(node: ast.AST, depth: int = 0) -> int | float | bool:
        if depth > _MAX_DEPTH:
            raise ValueError("numeric expression is too deep")
        if isinstance(node, ast.Constant):
            return _numeric(node.value)
        if isinstance(node, ast.Name):
            return _numeric(known_values[node.id])
        if isinstance(node, ast.Attribute):
            return _CONSTANTS[_spelling(node)]
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
            return _numeric(_UNARY[type(node.op)](visit(node.operand, depth + 1)))
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            return _numeric(_BINARY[type(node.op)](
                visit(node.left, depth + 1), visit(node.right, depth + 1),
            ))
        if isinstance(node, ast.Call) and not node.keywords:
            spelling = _spelling(node.func)
            function = _FUNCTIONS[spelling]
            args = [visit(arg, depth + 1) for arg in node.args]
            return _numeric(function(*args))
        raise ValueError("not numeric expression syntax")

    try:
        tree = ast.parse(expression, mode="eval")
        if sum(1 for _ in ast.walk(tree)) > _MAX_NODES:
            return None
        return _folded_result(tree.body, visit(tree.body))
    except (SyntaxError, ValueError, TypeError, KeyError, ArithmeticError,
            RecursionError):
        return None


@dataclass(frozen=True)
class NamedConstant:
    """Keep a declaration enum's spelling beside its Pine value."""

    spelling: str
    value: str | int


_COMPARISONS = {
    "==": operator.eq, "!=": operator.ne, "<": operator.lt,
    "<=": operator.le, ">": operator.gt, ">=": operator.ge,
}
_FLOAT_ARITHMETIC = {"+": operator.add, "-": operator.sub, "*": operator.mul}
PINE_FLOAT_COMPARISON_BAND = 1e-10
# A proved missing value from the wide narrowing cast, distinct from an
# ordinary integer with the same magnitude or an unproved expression.
MISSING_INT64 = object()
_INT32_MIN = -(1 << 31)
_INT64_MIN = -(1 << 63)


def _compare(op, left, right):
    # Keep this in step with _emit_float_relational and the engine's
    # ta_compare_band.hpp. Missing operands make even != false.
    if (left is None or right is None
            or left is MISSING_INT64 or right is MISSING_INT64):
        return False
    if (type(left) in (int, float) and type(right) in (int, float)
            and (type(left) is float or type(right) is float)):
        left, right = float(left), float(right)
        if not (math.isfinite(left) and math.isfinite(right)):
            # IEEE orders infinities by sign and makes every NaN order false.
            return op not in ("==", "!=") and _COMPARISONS[op](left, right)
        if abs(left - right) <= PINE_FLOAT_COMPARISON_BAND:
            return op in ("==", "<=", ">=")
    return _COMPARISONS[op](left, right)


def _float_arithmetic(op, left, right):
    left, right = float(left), float(right)
    if op == "/":
        if right != 0:
            return left / right
        if left == 0 or math.isnan(left):
            return math.nan
        sign = math.copysign(1.0, left) * math.copysign(1.0, right)
        return math.copysign(math.inf, sign)
    if op == "%":
        # Native fmod returns a missing number on a domain error.
        try:
            return math.fmod(left, right)
        except ValueError:
            return math.nan
    return _FLOAT_ARITHMETIC[op](left, right)


_ROUNDING_FUNCTIONS = {
    "round": _pine_round,
    "math.round": _pine_round,
    "math.ceil": lambda value: _integral_double(math.ceil, value),
    "math.floor": lambda value: _integral_double(math.floor, value),
}
_DECLARATION_FUNCTIONS = {
    "int": int, "float": float, "bool": bool,
    "math.min": min, "math.max": max,
    "math.sqrt": math.sqrt,
    "math.sign": lambda value: (value > 0) - (value < 0),
    "math.avg": lambda values: sum(values) / len(values),
    "math.atan2": math.atan2,
    "math.todegrees": math.degrees, "math.toradians": math.radians,
}
_CONSTANT_CALLS = _FUNCTIONS.keys() | _DECLARATION_FUNCTIONS.keys() | _ROUNDING_FUNCTIONS.keys()
NON_CONSTANT = object()


def _pine_spelling(node) -> str:
    if isinstance(node, Identifier):
        return node.name
    if isinstance(node, MemberAccess):
        return f"{_pine_spelling(node.object)}.{node.member}"
    raise ValueError("not a constant spelling")


def _call_result_type(node) -> PineType:
    """Use the same overload for a stored call and for a conditional arm."""
    if isinstance(node, ast.Call):
        spelling, arity = _spelling(node.func), len(node.args)
    else:
        spelling, arity = _pine_spelling(node.callee), len(node.args) + len(node.kwargs)
    namespace, _, name = spelling.rpartition(".")
    # Bare numeric aliases use the math registry; casts have their own entries.
    intrinsic = get_intrinsic(namespace or None, name) or get_intrinsic("math", name)
    return resolve_overload(intrinsic, arity).return_type


def _integer_slot(value, missing):
    """Narrow a double as the wide store does. Its minimum represents na."""
    if type(value) is not float:
        return value
    return int(value) if _INT64_MIN < value < -_INT64_MIN else missing


def _folded_result(node, value, missing=None):
    """Keep the emitted double until the complete call reaches its Pine slot."""
    if type(value) is not float:
        return value
    _numeric(value)
    if isinstance(node, (ast.Call, FuncCall)) and _call_result_type(node) == PineType.INT:
        return _integer_slot(value, missing)
    return value


def _constant_arguments(call):
    if not call.kwargs:
        return call.args
    spelling = _pine_spelling(call.callee)
    namespace, _, name = spelling.rpartition(".")
    if namespace == "math":
        validate_intrinsic_keywords(get_intrinsic(namespace, name), call.kwargs)
    names = get_param_names(namespace or None, name)
    if names is None or len(call.args) > len(names):
        raise ValueError("not a constant call signature")
    bound = dict(zip(names, call.args))
    for name, argument in call.kwargs.items():
        if name not in names or name in bound:
            raise ValueError("not a constant argument binding")
        bound[name] = argument
    last = max(names.index(name) for name in bound)
    return [bound[name] for name in names[:last + 1]]


def fold_constant_expression(node, known_values: Mapping[str, object],
                             named_constants: Mapping[str, object], *,
                             for_input_default: bool = False):
    """Fold a Pine constant, returning (value, proven).

    All dependencies must be constant, even in an unselected arm. Evaluation
    then follows Pine's lazy boolean and conditional operators. Inputs and
    declarations share argument binding and numeric evaluation. Keep IEEE
    intermediates until the consuming operation decides their meaning. A
    standalone floating result must still be finite.
    NON_CONSTANT bindings shadow builtins without becoming constant values.

    A bare input also needs the proof to agree with the emitted expression.
    Keep those restrictions local: other consumers use this folder for
    semantic constants and may not execute the expression at run time.
    """
    # A typed input proof carries the integer's missingness across bindings.
    missing_int = MISSING_INT64 if for_input_default else None

    def check_integer(value):
        # A raw minimum can be a sentinel or an ordinary integer depending
        # on its C++ width. Narrowing a double proves the width of the slot.
        if type(value) is int and (value == _INT32_MIN or not _INT64_MIN < value < -_INT64_MIN):
            raise ValueError("integer carrier is not proven")
        return value

    def constant(expr, depth=0):
        if depth > MAX_NESTING_DEPTH:
            return False
        if isinstance(expr, NumberLiteral):
            if for_input_default:
                check_integer(expr.value)
            return True
        if isinstance(expr, (StringLiteral, BoolLiteral, NaLiteral)):
            return True
        if isinstance(expr, Identifier):
            return known_values.get(expr.name, NON_CONSTANT) is not NON_CONSTANT
        if isinstance(expr, MemberAccess):
            spelling = _pine_spelling(expr)
            return spelling.split(".", 1)[0] not in known_values and (
                spelling in named_constants or spelling in _CONSTANTS)
        if isinstance(expr, UnaryOp):
            return expr.op in ("+", "-", "not") and constant(expr.operand, depth + 1)
        if isinstance(expr, BinOp):
            return expr.op in ("+", "-", "*", "/", "%", "and", "or", *_COMPARISONS) and (
                constant(expr.left, depth + 1) and constant(expr.right, depth + 1))
        if isinstance(expr, Ternary):
            return (constant(expr.condition, depth + 1)
                    and constant(expr.true_val, depth + 1)
                    and constant(expr.false_val, depth + 1))
        if isinstance(expr, FuncCall):
            spelling = _pine_spelling(expr.callee)
            if spelling not in _CONSTANT_CALLS or spelling.split(".", 1)[0] in known_values:
                return False
            args = _constant_arguments(expr)
            if for_input_default and spelling in ("math.min", "math.max") and len(args) < 2:
                return False
            return all(constant(arg, depth + 1) for arg in args)
        return False

    def primitive(value):
        return value.value if isinstance(value, NamedConstant) else value

    def boolean(expr):
        value = primitive(visit(expr))
        if type(value) is not bool:
            raise ValueError("not a constant bool")
        return value

    def numeric(value):
        value = primitive(value)
        if type(value) is float:
            return value
        if type(value) is not int:
            raise ValueError("not a constant number")
        return _numeric(value)

    # Keep type inspection separate from evaluation so an unselected arm
    # contributes its numeric type without being evaluated. Memoize by
    # syntax identity so a chain of nested selections is still linear.
    float_types = {}

    def has_float_type(expr):
        key = id(expr)
        if key not in float_types:
            float_types[key] = infer_float_type(expr)
        return float_types[key]

    def infer_float_type(expr):
        if isinstance(expr, NumberLiteral):
            return type(expr.value) is float
        if isinstance(expr, (Identifier, MemberAccess)):
            return type(primitive(visit(expr))) is float
        if isinstance(expr, UnaryOp):
            return expr.op in ("+", "-") and has_float_type(expr.operand)
        if isinstance(expr, BinOp):
            return expr.op in ("/", "%") or (expr.op in ("+", "-", "*") and (
                has_float_type(expr.left) or has_float_type(expr.right)))
        if isinstance(expr, Ternary):
            return has_float_type(expr.true_val) or has_float_type(expr.false_val)
        if isinstance(expr, FuncCall):
            return _call_result_type(expr) == PineType.FLOAT
        return False

    def visit(expr, *, comparison_operand=False):
        if isinstance(expr, (NumberLiteral, StringLiteral, BoolLiteral)):
            return expr.value
        if isinstance(expr, NaLiteral):
            return None
        if isinstance(expr, Identifier):
            return known_values[expr.name]
        if isinstance(expr, MemberAccess):
            spelling = _pine_spelling(expr)
            return named_constants[spelling] if spelling in named_constants else _CONSTANTS[spelling]
        if isinstance(expr, UnaryOp):
            if expr.op == "not":
                return not boolean(expr.operand)
            operand = visit(expr.operand, comparison_operand=comparison_operand)
            if operand is None:
                return None
            value = numeric(operand)
            result = -value if expr.op == "-" else +value
        elif isinstance(expr, Ternary):
            arm = expr.true_val if boolean(expr.condition) else expr.false_val
            value = visit(arm, comparison_operand=comparison_operand)
            if not has_float_type(expr):
                return _integer_slot(value, missing_int)
            if value is MISSING_INT64:
                # The selected carrier changes here. Its missingness
                # depends on the coercion performed at this emission site.
                raise ValueError("missing integer in a float selection")
            return float(value) if type(value) is int else value
        elif isinstance(expr, BinOp):
            if expr.op == "and":
                return boolean(expr.left) and boolean(expr.right)
            if expr.op == "or":
                return boolean(expr.left) or boolean(expr.right)
            comparing = expr.op in _COMPARISONS
            operand = comparing or comparison_operand
            left = primitive(visit(expr.left, comparison_operand=operand))
            right = primitive(visit(expr.right, comparison_operand=operand))
            if comparing:
                if for_input_default:
                    lt = int if left is MISSING_INT64 else type(left)
                    rt = int if right is MISSING_INT64 else type(right)
                    if lt is not rt and not (lt in (int, float) and rt in (int, float)):
                        raise ValueError("comparison operand types are not proven")
                    if isinstance(left, str) and expr.op not in ("==", "!="):
                        raise ValueError("string order is not proven")
                return _compare(expr.op, left, right)
            if for_input_default and (left is MISSING_INT64 or right is MISSING_INT64):
                raise ValueError("arithmetic on a missing integer")
            if left is None or right is None:
                return None
            if expr.op == "+" and isinstance(left, str) and isinstance(right, str):
                return left + right
            left, right = numeric(left), numeric(right)
            # As in emitted arithmetic, promote before dividing or taking a
            # remainder. A relation can observe the resulting infinity.
            if expr.op in ("/", "%") or float in (type(left), type(right)):
                return _float_arithmetic(expr.op, left, right)
            result = fold_numeric_expression(f"left {expr.op} right", {"left": left, "right": right})
        elif isinstance(expr, FuncCall):
            spelling = _pine_spelling(expr.callee)
            values = [
                primitive(visit(arg, comparison_operand=comparison_operand))
                for arg in _constant_arguments(expr)
            ]
            if spelling == "int" and len(values) == 1 and type(values[0]) is float:
                return _integer_slot(values[0], missing_int)
            if spelling in _ROUNDING_FUNCTIONS:
                args = [math.nan if value is None or value is MISSING_INT64 else float(numeric(value))
                        for value in values]
                return _ROUNDING_FUNCTIONS[spelling](*args)
            if spelling == "bool" and len(values) == 1:
                value, = values
                if value is None or value is MISSING_INT64:
                    return False
                if comparison_operand and type(value) is float:
                    return not math.isnan(value) and value != 0
                return bool(_numeric(value))
            if any(value is None for value in values):
                return None
            if (comparison_operand and spelling == "float" and len(values) == 1
                    and type(values[0]) is float):
                return values[0]
            if ((comparison_operand or for_input_default)
                    and values and spelling in ("math.min", "math.max", "math.sign")):
                args = [float(numeric(value)) for value in values]
                if any(math.isnan(value) for value in args):
                    return math.nan
                if spelling == "math.sign" and len(args) == 1:
                    return float(_DECLARATION_FUNCTIONS[spelling](args[0]))
                if spelling != "math.sign":
                    return _DECLARATION_FUNCTIONS[spelling](args)
            args = [numeric(value) for value in values]
            if spelling in _DECLARATION_FUNCTIONS:
                if spelling in ("math.min", "math.max", "math.avg"):
                    if not args:
                        raise ValueError("missing constant arguments")
                    return _numeric(_DECLARATION_FUNCTIONS[spelling](args))
                return _numeric(_DECLARATION_FUNCTIONS[spelling](*args))
            bindings = {f"arg{index}": value for index, value in enumerate(args)}
            result = fold_numeric_expression(f"{spelling}({','.join(bindings)})", bindings)
        else:
            raise ValueError("not a constant expression")
        if result is None:
            raise ValueError("not a bounded constant expression")
        return check_integer(result) if for_input_default else result

    try:
        if constant(node):
            return _folded_result(node, visit(node), missing_int), True
    except (ValueError, TypeError, KeyError, ArithmeticError, RecursionError):
        pass
    return None, False
