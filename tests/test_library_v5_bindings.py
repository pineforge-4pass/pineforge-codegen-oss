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
