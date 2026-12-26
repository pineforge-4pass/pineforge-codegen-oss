"""Special numeric operands in folded Pine comparisons."""

from pineforge_codegen.ast_nodes import BinOp, FuncCall, Identifier, NumberLiteral
from pineforge_codegen.codegen.constant_fold import fold_constant_expression


def test_folded_relations_on_missing_and_infinite_operands():
    ops = ("==", "!=", "<", "<=", ">", ">=")
    equal = (False, False, False, True, False, True)
    less = (False, False, True, True, False, False)
    greater = (False, False, False, False, True, True)
    unordered = (False,) * len(ops)
    positive_inf = float("inf")
    negative_inf = -positive_inf
    # == and !=: #607 and engine #1500. Neither holds for non-finite floats.
    # Ordered columns: unchanged by this PR, not measured
    for a, b, expected in (
        (float("nan"), 1.0, unordered),
        (1, float("nan"), unordered),
        (None, 1, unordered),
        (1.0, None, unordered),
        (positive_inf, positive_inf, equal),
        (negative_inf, negative_inf, equal),
        (negative_inf, positive_inf, less),
        (positive_inf, 1, greater),
        (0.0, negative_inf, greater),
    ):
        assert [fold_constant_expression(
            BinOp(op=op, left=Identifier(name="a"), right=Identifier(name="b")),
            {"a": a, "b": b}, {},
        ) for op in ops] == [(value, True) for value in expected], (a, b)


def test_nonfinite_arithmetic_and_missing_casts_at_a_comparison():
    def number(value):
        return NumberLiteral(value=value)

    infinity = BinOp(op="/", left=number(1.0), right=number(0.0))
    nan = BinOp(op="/", left=number(0.0), right=number(0.0))
    overflow = BinOp(op="*", left=number(-1e308), right=number(1e308))
    infinite_int = FuncCall(callee=Identifier(name="int"), args=[infinity])
    missing_int = FuncCall(callee=Identifier(name="int"), args=[nan])
    minimum = number(float(-2**63))
    sentinel = FuncCall(callee=Identifier(name="int"), args=[minimum])
    # An integer cast keeps an infinity, and neither == nor != holds for one
    # (recorded; quirk 9 in docs/reference/known-codegen-quirks.md). NaN and
    # the reserved minimum stay missing, so neither comparison holds.
    for op, left, right, expected in (
        ("==", infinity, infinity, False),
        ("!=", nan, number(1), False),
        ("<", overflow, number(-1), True),  # unchanged by this PR, not measured
        ("!=", infinite_int, number(1.0), False),
        ("!=", missing_int, number(1.0), False),
        ("==", sentinel, minimum, False),
    ):
        assert fold_constant_expression(
            BinOp(op=op, left=left, right=right), {}, {},
        ) == (expected, True)
