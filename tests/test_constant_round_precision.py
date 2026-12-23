"""Constant rounding uses the scaled double; input reads still run on the bar.

The source of 250.13 and 250.12 is a TradingView recording of one script, the
same four numbers on every bar: ``math.round(250.12499999, 2)`` gives 250.13
written out and 250.13 where the constant is handed through a function of one
line, and 250.12 where the number is an input's or a bar's.
"""

import pytest

from pineforge_codegen import Analyzer, CodeGen, Lexer, Parser, transpile
from pineforge_codegen.codegen.constant_fold import fold_constant_expression, fold_numeric_expression


_HEADER = '//@version=6\nstrategy("Constant rounding")\n'


@pytest.mark.parametrize("arguments, expected", [
    ("250.12499999, 2", 250.13),
    ("-250.12499999, 2", -250.13),
    ("1.005, 2", 1.01),
    ("2.675, 2", 2.68),
    ("0.285, 2", 0.29),
    ("1.15 * 3, 1", 3.5),
    ("1.0450000000000002, 1", 1.1),
    ("1.0449999999999997, 1", 1.0),
    # The scaled double is just below 1.45 even though it prints as 1.45.
    ("0.145, 1", 0.1),
    ("1.23449951, 3", 1.235),
    ("1.23449949, 3", 1.234),
    ("0.01000000499999996, 8", 0.01000001),
    ("0.01000000499999994, 8", 0.01),
    ("-2.5, 0", -3.0),
    ("0.49999999999999994, 0", 0.0),
    ("-2.5", -3),
])
def test_scaled_double_in_declaration_and_constructor(arguments, expected):
    expression = f"math.round({arguments})"
    node = Parser(Lexer(expression).tokenize(), source=expression)._parse_expression()
    assert fold_constant_expression(node, {}, {}) == (expected, True)
    assert fold_numeric_expression(expression, {}) == expected


@pytest.mark.parametrize("prefix, expression", [
    ("", "math.round(250.12499999, 2)"),
    ("const float amount = 250.12499999\nconst int places = 2\n",
     "math.round(precision=places, number=amount)"),
    ("", "math.round(250.0 + 0.12499999, 1 + 1)"),
    ("identity(float x) => x\n", "math.round(identity(250.12499999), 2)"),
    ("snap(float x) => math.round(x, 2)\n", "snap(250.12499999)"),
    # Not recorded, derived from the function of one line: a constant stays a
    # constant through a function, however many lines the function has.
    ("snap(float x) =>\n    places = 2\n    math.round(x, places)\n", "snap(250.12499999)"),
    ("snap(float x) =>\n    if x > 0\n        math.round(x, 2)\n    else\n        x\n",
     "snap(250.12499999)"),
    ("snap(float x) => math.round(x, 2)\nouter(float x) =>\n    y = snap(x)\n    y\n",
     "outer(250.12499999)"),
])
def test_chart_emits_the_proven_value(prefix, expression):
    cpp = transpile(_HEADER + prefix + f"pf_result = {expression}\nplot(pf_result)\n")
    assert "pf_result = 250.13;" in cpp


@pytest.mark.parametrize("snap", [
    "snap(float x) => math.round(x, 2)\n",
    "snap(float x) =>\n    places = 2\n    math.round(x, places)\n",
])
def test_an_input_handed_to_a_function_is_no_constant(snap):
    cpp = transpile(_HEADER + "amount = input.float(250.12499999)\n" + snap
                    + "pf_result = snap(amount)\nplot(pf_result)\n")
    assert "::_pf_round_digits(" in cpp
    assert "250.13" not in cpp


def test_requested_expression_folds_a_constant_inside_bar_arithmetic():
    cpp = transpile(_HEADER + """pf_result = request.security(syminfo.tickerid, "60", close + math.round(250.12499999, 2))
plot(pf_result)
""")
    assert "250.13" in cpp
    assert "::_pf_round_digits(" not in cpp


@pytest.mark.parametrize("arguments", [
    "amount, 2", "250.12499999, places", "close, 2",
])
def test_unproven_operand_keeps_bar_rounding(arguments):
    cpp = transpile(_HEADER + f"""amount = input.float(250.12499999)
places = input.int(2)
pf_result = math.round({arguments})
plot(pf_result)
""")
    assert "pf_result = ::_pf_round_digits(" in cpp


def test_constructor_distinguishes_an_input_default_from_an_input_read():
    source = _HEADER + """amount = input.float(250.12499999)
initial = input.float(math.round(250.12499999, 2))
"""
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    gen = CodeGen(Analyzer(program).analyze())
    assert gen._resolve_known("initial") == "250.13"
    assert gen._resolve_known("math.round(amount, 2)") == "250.12"
    assert gen._resolve_known_through_inputs("math.round(input.float(250.12499999), 2)") == "250.12"


def test_constructor_binds_named_precision_before_caching_a_declaration():
    source = _HEADER + """const float amount = 250.12499999
rounded = math.round(amount, precision=2)
"""
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    gen = CodeGen(Analyzer(program).analyze())
    assert gen._resolve_known("rounded") == "250.13"
