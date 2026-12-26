"""Two reads of a name should not double the work below it."""

import subprocess
import sys
from pathlib import Path

import pytest

from pineforge_codegen import _generate, _parse_bounded, transpile, transpile_full
from pineforge_codegen.analyzer import FuncInfo
from pineforge_codegen.ast_nodes import FuncCall, FuncDef, Identifier
from pineforge_codegen.support_checker import SupportChecker


HEAD = '//@version=6\nstrategy("chain")\n'
CHOICE = "close > open ? {0} : {0}"
ORDER = 'if v > close\n    strategy.entry("entry", strategy.long)\n'


def _names(name, first, step, count=30):
    return f"{name}1 = {first}\n" + "".join(
        f"{name}{i} = {step.format(f'{name}{i - 1}')}\n" for i in range(2, count + 1)
    )


def _helpers(step):
    return HEAD + "f1(x) => x + 1\n" + "".join(
        f"f{i}(x) => {step.format(f'f{i - 1}(x)')}\n" for i in range(2, 31)
    ) + "g(a, b) => a + b\nplot(g(f30(close), 1))\n"


def _inspect_helpers(step):
    # Emit one call per level. Give the walk both calls, without asking the
    # emitter to write out all the paths through them.
    gen, _, cpp, _, _ = _generate(_helpers("{0}"), True, "<input>")
    assert cpp
    tree, _, _ = _parse_bounded(_helpers(step), "<input>")
    gen._func_info_map = {
        node.name: FuncInfo(node.name, [], None, node)
        for node in tree.body if isinstance(node, FuncDef)
    }
    call = FuncCall(callee=Identifier(name="f30"), args=[Identifier(name="close")])
    assert "f30" in gen._func_info_map
    if step == CHOICE:
        # With no declared return type, both arms lead to the sum in f1.
        assert not gen._may_hold_user_object(call)
    else:
        # No function in the chain touches a map.
        assert not gen._expr_contains_map_operation(call)


def _short_request():
    names = _names("s", "syminfo.tickerid", CHOICE, 4)
    expanded = "syminfo.tickerid"
    for _ in range(3):
        expanded = CHOICE.format(f"({expanded})")

    def request(symbol):
        # Each choice takes the chart's symbol in both arms. The request
        # must register the same bars and compute the same value on them.
        cpp = transpile(HEAD + names + f'v = request.security({symbol}, "60", close)\n' + ORDER)
        registration, = (line for line in cpp.splitlines()
                         if line.lstrip().startswith("register_security_eval("))
        start = cpp.index("void _eval_security_0(")
        return registration, cpp[start:cpp.index("\n    }\n", start)]

    assert request("s4") == request(expanded)


def _symbol_cycle():
    body = ('a = syminfo.tickerid\nb = a\na := b\n'
            'c = close > open ? a : "OTHER"\n'
            'plot(request.security(a, "60", close))\n'
            'plot(request.security(b, "60", close))\n'
            'plot(request.security(c, "60", close))\n')
    tree, _, _ = _parse_bounded(HEAD + body, "<input>")
    check = SupportChecker(tree)
    check.check()
    a, b, c = (stmt.expr.args[0].args[0] for stmt in tree.body[-3:])
    # While checking a, b leads back to a and has no answer of its own.
    # Asked directly, both have the chart initializer. Only c can vary.
    assert check._is_current_symbol_expr(a, require_all_paths=True) is True
    assert check._is_current_symbol_expr(b, require_all_paths=True) is True
    assert check._is_current_symbol_expr(c, require_all_paths=True) is False
    assert check._is_current_symbol_expr(c) is True


def _convert(case):
    if case == "short":
        return _short_request()
    if case == "cycle":
        return _symbol_cycle()
    if case in ("maps", "objects"):
        return _inspect_helpers(CHOICE if case == "objects" else "{0} + {0}")
    libraries = None
    if case == "chart":
        body = _names("s", "syminfo.tickerid", CHOICE) + 'plot(request.security(s30, "D", close))\n'
    elif case == "length":
        body = (_names("n", "input.float(1.0)", "{0} + {0}")
                + "x = ta.highest(high, n30 > 5 ? 5 : 10)\nplot(x)\n")
    elif case == "overload":
        libraries = {"examples/Choices/1": (
            '//@version=6\nlibrary("Choices")\n'
            'export size(simple string s) => str.length(s) + 1\n'
            'export size(series string s) => str.length(s) + 2\n'
        )}
        body = ("import examples/Choices/1 as choices\n"
                + _names("s", "syminfo.tickerid", CHOICE) + "plot(choices.size(s30))\n")
    elif case == "array":
        body = "a = array.new_int(1)\n" + _names("x", "close", "{0} + {0}") + "plot(x30)\n"
    elif case == "selection":
        body = (_names("x", "close", CHOICE)
                + "y = if close > open\n    x30\nelse\n    0.0\nplot(y)\n")
    elif case == "history":
        body = ('g(n) => request.security(syminfo.tickerid, "D", close[n])\n'
                + _names("b", "barstate.isrealtime", "{0} and {0}")
                + "v = g(b30 ? 1 : 0)\nplot(v)\n")
    elif case == "fields":
        body = "type T1\n    float v\n" + "".join(
            f"type T{i}\n    T{i - 1} a\n    T{i - 1} b\n" for i in range(2, 31)
        ) + "x = T30.new()\n"
    elif case == "timeframe":
        body = (_names("t", '"1"', "{0} + {0}")
                + 'v = request.security("OTHER", t30, close)\n' + ORDER)
    elif case == "symbol":
        body = (_names("s", '"OTHER"', CHOICE)
                + 'v = request.security(s30, "D", close)\n' + ORDER)
    elif case == "fixed_symbol":
        body = ('pick = input.bool(true, "Pick")\n'
                + _names("s", '"OTHER"', "pick ? {0} : {0}")
                + 'v = request.security(s30, "D", close)\n' + ORDER)
        result = transpile_full(HEAD + body)
        assert result["cpp"]
        # Both arms name the same feed. Discovery sees one input, however
        # often its value is used to choose an arm.
        request, = result["requests"]
        assert request["symbol"]["value"] == "OTHER"
        assert request["symbol"]["inputs"] == ["Pick"]
        return
    else:
        raise AssertionError(case)
    assert transpile(HEAD + body, libraries=libraries)


@pytest.mark.parametrize("case", [
    "chart", "length", "overload", "array", "selection", "history", "maps",
    "fields", "timeframe", "symbol", "fixed_symbol", "objects", "short", "cycle",
])
def test_chain(case):
    result = subprocess.run(
        [sys.executable, "-c",
         "import sys; from tests.test_chains_that_double import _convert; _convert(sys.argv[1])",
         case],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stderr
