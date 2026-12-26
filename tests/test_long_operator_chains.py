"""A chain of one operator is not nested, however long it is.

It is worked out from the left, and floats round after every step. ``p`` is
1e16, where neighbouring doubles are 2 apart: ``p + 1`` and ``p - 1`` lie halfway
and fall back to ``p``, ``p + 3`` goes up to ``p + 4``, and ``p + 4 - 1`` goes
back up to ``p + 4``. So a thousand ones that are added to ``p`` one by one
leave ``p``, and a sum that adds up some of the ones first comes out higher.
The wanted values below follow from this.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.ast_nodes import BinOp
from pineforge_codegen.codegen.constant_fold import fold_constant_expression
from pineforge_codegen.errors import CompileError
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.limits import MAX_NESTING_DEPTH, check_ast_depth
from pineforge_codegen.parser import Parser
from tests._compile import compile_cpp, run_emitted_tu
from tests.test_right_nested_arithmetic import DRIVER


# Up to this many operands a plain sum nests a bracket for each operator.
NESTED = 200

HEAD = '//@version=6\nstrategy("Long chains")\n'

PARTS = HEAD + "px = close * 2\nup = close > open\n"


def _bracket_depth(line: str) -> int:
    depth = deepest = 0
    for char in line:
        depth += (char in "([{") - (char in ")]}")
        deepest = max(deepest, depth)
    return deepest


@pytest.mark.parametrize("chain", [
    pytest.param("px" + " + px" * 512, id="513_terms"),
    pytest.param("px" + " + px - px" * 5000, id="10001_terms"),
    pytest.param("px" + " - px" * 599, id="differences"),
    pytest.param("px" + " * px" * 1999, id="2000_factors"),
    pytest.param("px" + " / px" * 599, id="quotients"),
    pytest.param("px" + " % px" * 599, id="remainders"),
    # The double casts nest a second pair of brackets at each step.
    pytest.param("px" + " / px % px" * 99, id="cast_brackets"),
    pytest.param("px" + " * px / px % px" * 300, id="mixed_factors"),
    # The first comparison takes numbers. Each later one takes bools.
    pytest.param("close == open" + " == up" * 598, id="equality"),
    pytest.param("close != open" + " != up" * 598, id="inequality"),
    pytest.param('request.security(syminfo.tickerid, "60", close'
                 + " / 2 % 3" * 300 + " == open" + " != true" * 600
                 + " ? 1.0 : 0.0)", id="requested_comparison"),
    pytest.param("up" + " and up" * 1999, id="2000_times_and"),
    pytest.param("up" + " or up" * 1999, id="2000_times_or"),
])
def test_the_length_of_a_chain_has_no_limit(chain):
    cpp = transpile(PARTS + f"result = {chain}\n")
    # clang reads at most 256 nested brackets.
    assert max(map(_bracket_depth, cpp.splitlines())) < 256
    compile_cpp(cpp, label="a long chain")


@pytest.mark.parametrize("op", ["==", "!=", "<", "<=", ">", ">="])
def test_a_long_comparison_reports_the_same_bad_operand_as_a_short_one(op):
    # The second operator sees a bool on the left and a number on the right.
    # In particular it cannot compare the third and fourth numbers as a pair.
    def refusal(count):
        with pytest.raises(CompileError) as caught:
            transpile(HEAD + "result = close" + f" {op} 1.0" * count + "\n")
        error = caught.value.diagnostics[0]
        return error.code, error.message, error.location

    assert refusal(599) == refusal(2)


@pytest.mark.parametrize("expression,expected", [
    # 96 / 2 = 48, 48 / 4 = 12, 12 / 3 = 4. Dividing by one leaves four.
    ("96 / 2 / 4 / 3" + " / 1" * 600, 4.0),
    # -23 % 7 = -2. Larger divisors keep the dividend and its sign.
    ("-23 % 7 % 5 % 3" + " % 4" * 600, -2.0),
    # Each group multiplies 2 by 6, divides by 2 and takes 6 % 4 = 2.
    ("2" + " * 6 / 2 % 4" * 300, 2.0),
])
def test_a_long_quotient_or_remainder_folds_from_the_left(expression, expected):
    script = HEAD + f"x = {expression}\n"
    chain = Parser(Lexer(script).tokenize()).parse().body[-1].value
    assert fold_constant_expression(chain, {}, {}) == (expected, True)


@pytest.mark.parametrize("operator", ["/", "%"])
def test_only_trailing_factors_leave_a_group(operator):
    # As for a short product, x * (y / z * w) means (x * (y / z)) * w.
    # Moving x inside the division can change rounding, or even overflow.
    group = "px" + f" {operator} px" * 600
    assert transpile(PARTS + f"result = px * ({group} * px)\n") == transpile(
        PARTS + f"result = px * ({group}) * px\n")


@pytest.mark.parametrize("count", [3, NESTED, NESTED + 1, 601])
def test_a_chain_spends_one_level_at_the_depth_boundary(count):
    # Program, declaration, one sum and its deepest operand
    # account for four nodes. Each unary sign adds one real level.
    def parse(signs):
        expression = "- " * signs + " + ".join(["px"] * count)
        return Parser(Lexer(PARTS + f"result = {expression}\n").tokenize()).parse()

    check_ast_depth(parse(MAX_NESTING_DEPTH - 4), "chain.pine")
    with pytest.raises(CompileError, match="AST nesting depth exceeds"):
        check_ast_depth(parse(MAX_NESTING_DEPTH - 3), "chain.pine")


def test_brackets_around_a_long_chain_still_count():
    depth = MAX_NESTING_DEPTH + 1
    chain = "px" + " + px" * 600
    with pytest.raises(CompileError) as caught:
        transpile(PARTS + f"result = {'(' * depth}{chain}{')' * depth}\n")
    assert caught.value.diagnostics[0].message == (
        f"Delimiter nesting depth exceeds {MAX_NESTING_DEPTH} levels.")


def test_a_short_chain_keeps_its_nested_spelling():
    nested = "px"
    for _ in range(NESTED - 1):
        nested = f"({nested} + px)"
    chain = " + ".join(["px"] * NESTED)
    assert f"result = {nested};" in transpile(PARTS + f"result = {chain}\n")


def test_a_long_chain_of_floats_takes_a_statement_for_each_operand():
    chain = "px" + " + px" * NESTED
    steps = " _pf_chain = (_pf_chain + px);" * NESTED
    assert (
        f"result = ([&]() -> double {{ double _pf_chain = px;{steps} return _pf_chain; }}());"
    ) in transpile(PARTS + f"result = {chain}\n")


def test_comparisons_use_the_first_result_then_each_boolean_in_order():
    # The first operands are numbers; alternating the later operators makes
    # their order visible even though the right operand is always the same.
    chain = "close == open" + " != up == up" * 300
    steps = " _pf_chain = (_pf_chain != up); _pf_chain = (_pf_chain == up);" * 300
    cpp = transpile(PARTS + f"result = {chain}\n")
    assert "bool _pf_chain = " in cpp
    assert f"{steps} return _pf_chain;" in cpp


# The running script gets a constant with 16 places (tests/test_constant_places.py).
# With one operand less, the chain is a short one once its constants are one number.
@pytest.mark.parametrize("more", [NESTED, NESTED - 1])
@pytest.mark.parametrize("constants,number,operand", [
    # 0.30000000000000004
    pytest.param("0.1 + 0.2", "0.3", " + px", id="a_sum"),
    # 0.14285714285714285
    pytest.param("1.0 / 7.0", "0.1428571428571428", " * px", id="a_quotient"),
    # 0.42857142857142855. Only this end is rounded: 0.1428571428571428 * 3.0 is
    # 0.4285714285714284.
    pytest.param("1.0 / 7.0 * 3.0", "0.4285714285714285", " * px", id="three_constants"),
])
def test_the_constants_ahead_of_a_long_chain_are_one_number(constants, number, operand, more):
    assert transpile(PARTS + f"result = {constants}{operand * more}\n") == transpile(
        PARTS + f"result = {number}{operand * more}\n")


def test_a_function_that_is_given_constants_takes_those_of_a_long_chain_whole():
    # 1.0 / 7.0 * 7.0 is 1. The body has 0.1428571428571428 for what waits for the bar,
    # and that times 7.0 is 0.9999999999999996.
    part = "part(float x, float y) => 1.0 / 7.0 * x" + " * y" * NESTED + "\n"
    assert transpile(PARTS + part + "result = part(7.0, 1.0)\n") == transpile(
        PARTS + part + "result = 1.0\n")


def _whole_value(node) -> int:
    if not isinstance(node, BinOp):
        return node
    left, right = _whole_value(node.left), _whole_value(node.right)
    return left + right if node.op == "+" else left - right


@pytest.mark.parametrize("count", [201, 202, 256, 257, 1000])
def test_the_shallow_tree_keeps_the_operands_and_the_whole_value(count):
    from pineforge_codegen.operator_chains import chain_operands, chain_tree

    operands = [(None, 0)]
    operands += [("-" if number % 3 else "+", number) for number in range(1, count)]
    tree = chain_tree(operands, lambda left, op, right: BinOp(left=left, op=op, right=right))
    assert chain_operands(tree) == operands
    assert _whole_value(tree) == sum(
        -number if op == "-" else number for op, number in operands)


def test_a_chain_of_constants_is_folded_from_the_left():
    script = HEAD + "x = 1e16" + " + 1.0" * 299 + "\n"
    chain = Parser(Lexer(script).tokenize()).parse().body[-1].value
    assert fold_constant_expression(chain, {}, {}) == (1e16, True)


NAMES = HEAD + f"""type Cell
    float held = 0.0
one = close * 0 + 1
three = close * 0 + 3
p = one * 1e16
big = one * {2.0 ** 600!r}
small = one * {2.0 ** -600!r}
n = int(three)
gap = int(close[100])
word = str.tostring(n)
up = close > 0
down = close < 0
"""

# (name, expression, wanted value)
ROWS = [
    ("sum", "(p" + " + one" * 1999 + ") - p", 0.0),
    ("difference", "(p" + " - one" * 1999 + ") - p", 0.0),
    # Each of the 1,000 pairs goes up by 4.
    ("both_signs", "(p" + " + three - one" * 1000 + ") - p", 4000.0),
    # 2**600, 1, 2**-600, 1 and so on. small * small alone is 0, and big * big
    # is past the largest double.
    ("product", "one" + " * big * small * small * big" * 500, 1.0),
    ("in_a_request", "request.security(syminfo.tickerid, timeframe.period, p"
     + " + one" * 1999 + ") - p", 0.0),
    # 3 + 1000 * (3 - 1)
    ("whole_numbers", "n" + " + n - 1" * 1000, 2003.0),
    ("a_missing_whole_number", "na(p + gap" + " + one" * 600 + ") ? 1.0 : 0.0", 1.0),
    # Every word is the text "3".
    ("text", "str.length(word" + " + word" * 599 + ")", 600.0),
    ("all_true", "up" + " and up" * 1999 + " ? 1.0 : 0.0", 1.0),
    ("one_false", "up" + " and up" * 1998 + " and down ? 1.0 : 0.0", 0.0),
    ("one_true", "down" + " or down" * 1998 + " or up ? 1.0 : 0.0", 1.0),
    # After a plus the parentheses drop, so p takes each one by itself.
    ("a_group_inside", "(p" + " + one" * 300 + " + (one + one)" + " + one" * 300 + ") - p", 0.0),
    ("a_long_group", "(p + (one" + " + one" * 599 + ")) - p", 0.0),
    # 1 + 1 is one value. p + 2 is a double, and the next one goes up to p + 4.
    ("a_long_group_with_two_constants", "(p + (1 + 1" + " + one" * 600 + ")) - p", 4.0),
    # After a minus they stay.
    ("a_long_group_after_a_minus", "(p - (one" + " + one" * 599 + ")) - p", -600.0),
]

# (name, statements that set it, wanted value)
STATEMENTS = [
    # The numbers of both_signs, one by one.
    ("a_loop", "float walked = p\nfor k = 1 to 1000\n    walked += three\n    walked -= one\n"
     "a_loop = walked - p\n", 4000.0),
    ("plus_equals", "float added = p\nadded += one" + " + one" * 599
     + "\nplus_equals = added - p\n", 0.0),
    ("field", "cell = Cell.new(p)\ncell.held += one" + " + one" * 599
     + "\nfield = cell.held - p\n", 0.0),
]


@pytest.fixture(scope="module")
def values():
    """Every row's value on the last of five equal bars, from one run."""
    script = NAMES + "".join(f"{name}_row = {expression}\n" for name, expression, _ in ROWS)
    script += "".join(statements for _, statements, _ in STATEMENTS)
    names = [f"{name}_row" for name, _, _ in ROWS] + [name for name, _, _ in STATEMENTS]
    prints = "\n".join(
        f'    std::printf("{name} %.17g\\n", static_cast<double>(strategy.{name}));'
        for name in names
    )
    out = run_emitted_tu(
        transpile(script), DRIVER.replace("PRINTS", prints), opt="-O2", label="long chains",
    )
    return {name: float(value) for name, value in map(str.split, out.splitlines())}


@pytest.mark.parametrize("name,wanted", [
    pytest.param(f"{name}_row", wanted, id=name) for name, _, wanted in ROWS
] + [
    pytest.param(name, wanted, id=name) for name, _, wanted in STATEMENTS
])
def test_value(values, name, wanted):
    assert values[name] == wanted
