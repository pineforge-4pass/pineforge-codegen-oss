"""Lexical qualifiers in Pine v5 library lowering."""

from pineforge_codegen.ast_nodes import BinOp, FuncCall, Identifier, VarDecl
from pineforge_codegen.library_modules import parse_library_module
from pineforge_codegen.library_v5 import lower_v5_modules


def _library(body):
    return parse_library_module(
        "pftest/Bindings/1", '//@version=5\nlibrary("Bindings")\n' + body,
    )


def _assert_truncated(expr):
    assert isinstance(expr, FuncCall)
    assert isinstance(expr.callee, Identifier) and expr.callee.name == "int"
    quotient, = expr.args
    assert isinstance(quotient, BinOp) and quotient.op == "/"


def test_for_in_value_uses_the_loop_body_declaration():
    lib = _library(
        "export half(array<int> values) =>\n"
        "    for item in values\n"
        "        n = 5\n"
        "        n / 2\n"
    )
    func, = lib.functions["half"]
    loop, = func.body
    # Exercise the lowering's value slot directly: the parser only accepts
    # for-in as a statement. Both positions have the same body scope.
    func.body = [VarDecl(name="result", value=loop)]
    lower_v5_modules([(lib, [func], {})], lib.path)
    _assert_truncated(loop.body[-1].expr)


def _lower(body):
    lib = _library("export half(bool take) =>\n" + body)
    func, = lib.functions["half"]
    lower_v5_modules([(lib, [func], {})], lib.path)
    return func.body


def test_tuple_in_a_child_block_does_not_bind_the_outer_dividend():
    body = _lower(
        "    n = 5\n"
        "    if take\n"
        "        [n, _] = ta.supertrend(2.0, 3)\n"
        "    n / 2\n"
    )
    _assert_truncated(body[-1].expr)


def test_only_the_written_branch_has_a_fractional_quotient():
    branch, = _lower(
        "    if take\n"
        "        n = 5\n"
        "        n += 2\n"
        "        n / 2\n"
        "    else\n"
        "        n = 5\n"
        "        n / 2\n"
    )
    assert isinstance(branch.body[-1].expr, BinOp)
    _assert_truncated(branch.else_body[-1].expr)


def test_sibling_constants_each_have_a_known_qualifier():
    branch, = _lower(
        "    if take\n"
        "        n = 5\n"
        "        n / 2\n"
        "    else\n"
        "        n = 7\n"
        "        n / 2\n"
    )
    _assert_truncated(branch.body[-1].expr)
    _assert_truncated(branch.else_body[-1].expr)


def test_sibling_type_hints_belong_to_their_own_dividends():
    branch, = _lower(
        "    if take\n"
        "        float n = 5\n"
        "        n / 2\n"
        "    else\n"
        "        int n = 5\n"
        "        n / 2\n"
    )
    assert isinstance(branch.body[-1].expr, BinOp)
    _assert_truncated(branch.else_body[-1].expr)


def test_writing_a_child_local_does_not_change_the_outer_average_length():
    body = _lower(
        "    n = 5\n"
        "    if take\n"
        "        n = 3\n"
        "        n += 1\n"
        "    ta.sma(close, n)\n"
    )
    average = body[-1].expr
    assert isinstance(average, FuncCall) and average.callee.member == "sma"
    assert average.args[1].name == body[0].name
