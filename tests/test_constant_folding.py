"""Numeric folding must never expose Python objects to Pine source."""

import builtins
import re

import pytest

from pineforge_codegen import Analyzer, CodeGen, Lexer, Parser, transpile, transpile_full
from pineforge_codegen.codegen import constant_fold
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp
from tests._numeric_expected import ROUND_WHOLE, int64_store


def _generator(body: str = "") -> CodeGen:
    source = '//@version=6\nstrategy("numeric folding")\n' + body
    ast = Parser(Lexer(source).tokenize(), source=source).parse()
    return CodeGen(Analyzer(ast).analyze())


def _fold(source, *, for_input_default=False):
    node = Parser(Lexer(source).tokenize(), source=source)._parse_expression()
    return constant_fold.fold_constant_expression(
        node, {}, {}, for_input_default=for_input_default,
    )


def test_constructor_remainder_uses_the_emitted_double_operands():
    integer = "(9007199254740993 % 2)"
    floating = "(9007199254740993.0 % 2.0)"
    gen = _generator()
    assert gen._resolve_known(integer) == gen._resolve_known(floating) == "0"
    assert _fold(integer) == _fold(floating) == (0.0, True)


def test_constructor_leaves_a_nonfinite_round_unfolded():
    expression = "math.round(1.25, 1025)"
    # Derived from the rule; the old value had no TradingView reading.
    assert _generator()._resolve_known(expression) == expression


def test_declaration_round_uses_the_same_precision_as_the_constructor():
    # Derived from the rule; the old value had no TradingView reading.
    assert _fold("math.round(number=1.25, precision=1025)") == (None, False)


def test_round_comparison_uses_the_generated_scale():
    # The fold proves only what the generated code computes.
    assert _fold("math.round(1.25, 1025) == 1.25") == (False, True)
    assert _fold("math.round(1.25, 1)") == (1.3, True)


def test_an_average_adds_one_number_after_the_other():
    # As the program does. Python's sum() has 0.6 here from 3.12 on, a third of which
    # is 0.19999999999999998.
    assert _fold("math.avg(0.1, 0.2, 0.3)") == (0.20000000000000004, True)


def test_round_without_precision_converts_the_number_to_double():
    assert _fold("math.round(9007199254740993)") == (9007199254740992, True)
    assert _fold("math.round(0.49999999999999994)") == (0, True)


@pytest.mark.parametrize("inner", ["math.round(-0.25)", "math.ceil(-0.25)", "math.floor(-0.0)"])
def test_rounding_inside_an_expression_preserves_negative_zero(inner):
    # One divided by a negative zero is minus infinity.
    assert _fold(f"1.0 / {inner} < 0") == (True, True)


@pytest.mark.parametrize("name", ["round", "floor", "ceil"])
def test_each_addition_after_rounding_uses_double_precision(name):
    # Each addition is halfway between doubles and rounds back to the even one.
    expression = f"math.{name}(math.{name}(9007199254740992.0) + 1 + 1)"
    value, proven = _fold(expression)
    assert proven and type(value) is int and value == 9007199254740992


def test_constructor_converts_only_the_final_integer_result():
    gen = _generator()
    assert gen._resolve_known("math.round(math.round(9007199254740992.0) + 1 + 1)") == "9007199254740992"
    assert gen._resolve_known("math.round(2.5)") == "3"


_COMPARISONS = (
    ("1.0 % 0.0 != 0", "close % zeroValue != 0", False),
    ("(1.0 / 0.0 + 1) > 0", "(close / zeroValue + 1) > 0", True),
    ("-(1.0 / 0.0) < 0", "-(close / zeroValue) < 0", True),
    ("int(1e30) != 0", "int(close * 1e30) != 0", True),
    # int() keeps an infinity, and neither == nor != holds for one.
    ("int(1.0 / 0.0) > 5", "int(close / zeroValue) > 5", True),
    ("int(1.0 / 0.0) != 5", "int(close / zeroValue) != 5", False),
    ("bool(0.0 / 0.0) == false", "bool(zeroValue / zeroValue) == false", True),
    ("math.max(1, 0.0 / 0.0) > 0", "math.max(1, zeroValue / zeroValue) > 0", False),
    ("math.min(1, 0.0 / 0.0) > 0", "math.min(1, zeroValue / zeroValue) > 0", False),
    ("math.sign(0.0 / 0.0) == 0", "math.sign(zeroValue / zeroValue) == 0", False),
    ("math.round(1.25, 1025) == 1.25", "math.round(close + 0.25, 1025) == 1.25", False),
    ("math.round(1.25, 1) == 1.3", "math.round(close + 0.25, 1) == 1.3", True),
    ("math.round(1.0 / 0.0, 2) > 0", "math.round(close / zeroValue, 2) > 0", True),
    ("1.0 / math.round(-0.25) < 0", "close / math.round(-close / 4) < 0", True),
)


@pytest.mark.parametrize("expression,expected", [
    (constant, expected) for constant, _, expected in _COMPARISONS
])
def test_constant_comparison_supplies_a_strategy_setting(expression, expected):
    source = f'//@version=6\nstrategy("Comparison", overlay={expression})\nplot(close)\n'
    assert transpile_full(source)["strategyParams"]["overlay"] is expected


def test_comparison_settings_match_live_bar_expressions():
    from tests._compile import run_emitted_tu
    from tests._series_sma_oracle import per_bar_driver, per_bar_rows

    source = '//@version=6\nstrategy("Comparison")\nzeroValue = close - close\n'
    members = []
    for i, (_, runtime, _) in enumerate(_COMPARISONS):
        source += f"bool observed{i} = {runtime}\n"
        members.append(f"observed{i}")
    driver = per_bar_driver(members, closes=(1.0,))
    output = run_emitted_tu(transpile(source + "plot(close)\n"), driver,
                            opt="-O0", label="numeric comparisons")
    observed, = per_bar_rows(output, width=len(members), bars=1)
    for actual, (constant, _, expected) in zip(observed, _COMPARISONS, strict=True):
        assert actual == expected, constant
        assert _fold(constant) == (expected, True), constant


# Recorded on TradingView: a whole number has 53 bits there, so 9007199254740993 is equal to
# 9007199254740992, and that plus one less itself is 0.
@pytest.mark.parametrize("declaration, condition, expected", [
    ("int n = -math.floor(9223372036854775808.0)\n", "n == n", True),
    ("", "(true ? 9007199254740993 : na) == 9007199254740992", True),
    ("", "((true ? 9007199254740993 : 1 + 0) - 9007199254740992) == 0", True),
    ("float n = math.floor(9223372036854775808.0)\n", "n == n", True),
    ("int k = math.floor(9223372036854775808.0)\n",
     "(true ? 9007199254740993 : k) == 9007199254740992", True),
    ("", "(true ? 9007199254740993 : 1 + 0) == 9007199254740992", True),
    ("int n = 1 + 0\n", "(true ? 9007199254740993 : n) == 9007199254740992", True),
    # The difference is 9007199254740991.
    ("int n = 1 + 0\n", "(9007199254740993 - n) == 9007199254740992", False),
    ("int k = math.floor(9223372036854775808.0)\n", "k > 0", True),
    ("", "math.round(9007199254740992.0) == 9007199254740993", True),
], ids=["negated-global", "missing-arm", "integer-arithmetic",
        "float-member", "missing-integer-member", "float-comparison",
        "inlined-arm", "inlined-subtraction", "ordered-member", "native-comparison"])
def test_order_timing_uses_the_emitted_comparison(declaration, condition, expected):
    _check_order_timing(declaration, condition, expected)


def test_order_timing_ignores_a_parameter_named_like_the_ordered_global():
    # Only the global is ordered. It stops at the largest integer, 2**63 - 1.
    _check_order_timing(
        "int n = math.floor(9223372036854775808.0)\n", "n > 0", True,
        "identity(int n) => n\nplot(identity(1))\n",
    )


def test_header_comparison_does_not_widen_an_integer_used_for_equality():
    cpp = transpile('''//@version=6
int n = math.floor(9223372036854775808.0)
strategy("A", process_orders_on_close=n > 0)
plot(n == n ? 1 : 0)
''')
    assert "int64_t n = 0;" in cpp
    assert "cfg.process_orders_on_close = true;" in cpp


def test_header_arithmetic_reads_the_integer_the_chart_keeps():
    cpp = transpile('''//@version=6
int n = math.floor(9223372036854775808.0)
strategy("B", process_orders_on_close=(n + 0) > 0)
plot(n > 0 ? 1 : 0)
''')
    # "A number that can never be infinite is an ordinary whole number,
    # whoever reads it" (docs/reference/known-codegen-quirks.md, 9).
    assert "int64_t n = 0;" in cpp
    assert "cfg.process_orders_on_close = true;" in cpp


_SHADOW_BLOCK = 'if close > open\n    string n = "s"\n'
_GLOBAL_SELECTION = "(true ? 9007199254740993 : n) == 9007199254740992"


# The same recording: 9007199254740993 is read as 9007199254740992.
@pytest.mark.parametrize("block, condition, expected", [
    ("", _GLOBAL_SELECTION, True),
    (_SHADOW_BLOCK, _GLOBAL_SELECTION, True),
    # The difference is 9007199254740991.
    (_SHADOW_BLOCK, "(9007199254740993 - n) == 9007199254740992", False),
    # -1024 times that is -9223372036854774784.
    (_SHADOW_BLOCK, "((9007199254740993 - n) * -1024) == -9223372036854775808.0", False),
], ids=["inlined-float", "shadowed-float", "shadowed-subtraction", "shadowed-product"])
def test_order_timing_follows_the_bound_global_read(block, condition, expected):
    _check_order_timing("float n = 1 + 0\n", condition, expected, block)


@pytest.mark.parametrize("condition, expected", [
    ("(-4611686018427387904 * 2) == -9223372036854775808.0", True),
    ("((-4611686018427387904 * 2) + 0.0) == -9223372036854775808.0", True),
    ("(-4611686018427387904 * 2) / 2 == -4611686018427387904.0", True),
    ("bool(-4611686018427387904 * 2)", True),
    ("bool(-9223372036854775808.0)", True),
], ids=["direct-comparison", "floating-addition", "floating-division",
        "large-product-truth", "finite-double-truth"])
def test_order_timing_reads_a_product_past_64_bits_as_a_number(condition, expected):
    # Recorded on TradingView: twice 4611686018427387904 is 9223372036854776000 and four times is
    # 18446744073709552000. A whole number has no end there, and none of its values is missing.
    _check_order_timing("", condition, expected)


def _check_order_timing(declaration, condition, expected, block=""):
    source = (
        f'//@version=6\n{declaration}strategy("F", process_orders_on_close={condition})\n'
        f'{block}'
        f'plot({condition} ? 1 : 0)\n'
    )
    result = transpile_full(source)
    assert result["strategyParams"]["process_orders_on_close"] is expected
    assert ("cfg.process_orders_on_close = true;" in result["cpp"]) is expected


def test_missing_arm_uses_a_double_for_an_integer():
    # Derived from the rule; the old value had no TradingView reading.
    assert _fold("(true ? 9007199254740993 : na) == 9007199254740992") == (True, True)


def test_a_selected_integer_has_53_bits():
    # Recorded on TradingView: 9007199254740993 is equal to 9007199254740992.
    condition = "(true ? 9007199254740993 : math.round(0.0)) == 9007199254740992"
    assert _fold(condition) == (True, True)
    assert _fold(condition, for_input_default=True) == (True, True)
    assert _fold("true ? 9007199254740993 : math.round(0.0, 1)") == (9007199254740992.0, True)


def test_integer_selection_stores_only_the_chosen_arm():
    value, proven = _fold("false ? 1 : math.round(2.5)")
    assert proven and type(value) is int and value == 3
    assert _fold("(true ? math.ceil(9223372036854775808.0) : 1) > 0") == (True, True)
    assert _fold("false ? math.floor(1.0 / 0.0) : 7") == (7, True)


def test_numeric_expression_arm_gives_the_conditional_a_double_destination():
    # The sum makes the conditional a double even when the other arm is chosen.
    condition = "(true ? math.ceil(9223372036854775808.0) : 1 + 0) > 0"
    source = f'//@version=6\nstrategy("Conditional", overlay={condition})\nplot(close)\n'
    assert transpile_full(source)["strategyParams"]["overlay"] is True
    assert _fold(condition, for_input_default=True) == (True, True)


@pytest.mark.parametrize("kind", ["int", "float"])
def test_negated_floor_uses_the_global_member_type(kind):
    source = f'''//@version=6
{kind} n = -math.floor(9223372036854775808.0)
strategy("Negated floor", overlay=n == n)
plot(n == n ? 1 : 0)
'''
    # Derived from the rule; the old value had no TradingView reading.
    assert transpile_full(source)["strategyParams"]["overlay"] is True


def test_negated_round_remains_the_default_argument_of_the_integer_getter():
    cpp = transpile('''//@version=6
strategy("Input default")
amount = input.int(-math.round(9223372036854775808.0), "Amount")
plot(amount)
''')
    # Recorded on TradingView: a whole number has 64 bits, not 32.
    default = int64_store(f"(-{ROUND_WHOLE}(9.223372036854776e+18))")
    assert f'amount = get_input_int64("Amount", {default});' in cpp


@pytest.mark.parametrize("number, present", [
    ("9223372036854775808.0", True),
    ("-9223372036854775808.0", False),
    ("9223372036854774784.0", True),
])
def test_folded_integer_declaration_uses_the_stored_value(number, present):
    source = f'''//@version=6
int n = math.floor({number})
strategy("Integer store", overlay=n == n)
plot(n == n ? 1 : 0)
'''
    assert transpile_full(source)["strategyParams"]["overlay"] is present


def test_constructor_bounds_overflow_and_keeps_representable_integer_results():
    gen = _generator()
    outside = "math.round(9223372036854775808.0)"
    assert gen._resolve_known(outside) == "9223372036854775807"
    inside = "math.round(9223372036854774784.0)"
    assert gen._resolve_known(inside) == "9223372036854774784"
    value, proven = _fold(inside)
    assert proven and type(value) is int and value == 9223372036854774784


def test_selection_has_the_same_type_in_and_out_of_comparisons():
    value, proven = _fold("true ? 9007199254740993 : 0.0")
    assert proven and type(value) is float
    assert value == float(9007199254740993)


def test_constant_string_length_is_not_source_length():
    from pineforge_codegen.limits import MAX_SOURCE_CHARS

    source = 'prefix + "!"'
    node = Parser(Lexer(source).tokenize(), source=source)._parse_expression()
    prefix = "a" * MAX_SOURCE_CHARS
    value, proven = constant_fold.fold_constant_expression(node, {"prefix": prefix}, {})
    assert proven and value == prefix + "!"


def test_input_proof_uses_the_bound_keyword_argument():
    assert _fold("math.sign(number=1) > 0", for_input_default=True) == (True, True)


def test_overflowing_input_cast_preserves_sign_and_missingness():
    assert _fold("int(1e30)", for_input_default=True) == (2**63 - 1, True)
    assert _fold("int(-1e30)", for_input_default=True) == (1 - 2**63, True)
    assert _fold("int(1e30) != 0", for_input_default=True) == (True, True)
    assert _fold("int(0.0 / 0.0)", for_input_default=True) == (constant_fold.MISSING_INT64, True)


def test_declaration_division_uses_the_same_operands_as_comparison():
    quotient = "9007199254740995 / 3"
    assert _fold(quotient) == (3002399751580332.0, True)
    assert _fold(f"{quotient} == 3002399751580332.0") == (True, True)


@pytest.mark.parametrize("prefix", [
    "var int n = 3\nn := 5\n",
    "var int n = 1 + 2\nx = if true\n    n := 5\n",
    "var int n = timeframe.in_seconds()\nx = if true\n    n := 5\n",
    "method ident(int self) => self\nvar int n = 3\nx = if true\n    n := 5\n",
])
def test_written_persistent_length_does_not_need_a_constructor_setup(prefix):
    gen = _generator(prefix + "sample = ta.sma(close, n)\n")
    [average] = [site for site in gen.ctx.ta_call_sites if site.class_name == "ta::SMA"]
    # Neither the constructor nor the set-up of the run works the length out.
    assert gen._ta_set_up_args(average) == {}
    assert "n" not in gen._stable_var_ctor_literals


@pytest.mark.parametrize("body", [
    "if close > open\n    int n = 1\n    prior = n\nvar int n = 5\n",
    "var int n = 5\nif close > open\n    int n = 1\n    prior = (n + close)[1]\n",
    "var int n = 5\nfor n = 1 to 2\n    prior = n\n",
])
def test_literal_length_ignores_reads_of_another_declaration(body):
    gen = _generator(body + "sample = ta.ema(close, n)\n")
    assert gen._resolve_ta_ctor_arg("n") == "5"


@pytest.mark.parametrize("setup", [
    "n = int(close)\nn := 5",
    "n = 5\nn := 5",
])
def test_unconditional_assignment_supplies_the_final_length(setup):
    # TradingView allows a series length for SMA, even when n once held a price.
    gen = _generator(setup + "\nsample = ta.sma(close, n)\n")
    assert gen._resolve_ta_ctor_arg("n") == "5"


def test_length_read_before_its_write_sizes_the_indicator_with_that_value():
    cpp = transpile('//@version=6\nstrategy("length before its write")\n'
                    "int n = 5\na = ta.sma(close, n)\nn := 9\nplot(a)\n")
    sizes = re.findall(r"\b_ta_sma\w*\((\d+)\)", cpp)
    assert sizes and set(sizes) == {"5"}, sizes


def test_literal_declaration_written_later_takes_the_value_at_the_call():
    gen = _generator("int n = 5\nsample = ta.sma(close, n)\nn := 9\n")
    # Its final value is cached; a call before the write takes the value at its line.
    assert gen._known_vars["n"] == 9 and "n" in gen._derived_input_expr
    site, = gen.ctx.ta_call_sites
    assert gen._ta_ctor_arg_at_line(site.ctor_nodes[0]) == "5"


def test_a_copy_keeps_the_value_that_its_source_has_at_that_line():
    gen = _generator("int n = 5\nint m = 1\nm := n\nn := 9\nx = m\n")
    assert gen._known_vars["m"] == 5


def test_trace_written_before_a_later_write_reads_the_value_after_the_body():
    cpp = transpile('//@version=6\nstrategy("trace before a later write")\n'
                    "int n = 5\n// @pf-trace observed=n\nn := 9\nplot(n)\n")
    trace, = [line.strip() for line in cpp.splitlines()
              if 'trace(std::string("observed")' in line]
    # The trace runs after the body, so it never sees the value before the write.
    assert not re.search(r"\b5\b", trace), trace


# A foreign request used only for display is replaced by na before analysis.
_TRADE_ON_REQUEST = 'if x > 0\n    strategy.entry("L", strategy.long)\n'


def _assert_requested_sma_size(cpp, length):
    sizes = re.findall(r"\b_sec\d+__ta_sma\w*\((\d+)\)", cpp)
    assert sizes and set(sizes) == {str(length)}, sizes
    rebuilt = re.findall(r"^\s*_sec\d+__ta_sma\w* = [\w:<>]+\((.*)\);$", cpp, re.M)
    assert all(args == str(length) for args in rebuilt), rebuilt


def test_requested_copy_read_before_a_later_write_is_sized_with_that_value():
    cpp = transpile('//@version=6\nstrategy("requested length before its write")\n'
                    'int n = 5\nx = request.security("SYNTH:OTHER", "60", ta.sma(close, n))\n'
                    "n := 9\nplot(x)\n" + _TRADE_ON_REQUEST)
    _assert_requested_sma_size(cpp, 5)


def test_requested_copy_in_a_function_reads_the_length_at_the_call():
    cpp = transpile('//@version=6\nstrategy("requested length at the call")\n'
                    'int n = 5\nf() => request.security("SYNTH:OTHER", "60", ta.sma(close, n))\n'
                    "x = f()\nn := 9\n" + _TRADE_ON_REQUEST)
    _assert_requested_sma_size(cpp, 5)


def test_requested_copy_in_a_wrapped_function_reads_the_length_at_the_outer_calls():
    cpp = transpile('//@version=6\nstrategy("requested length through a wrapper")\n'
                    'int n = 5\nf() => request.security("SYNTH:OTHER", "60", ta.sma(close, n))\n'
                    "g() => f()\nx = g() + g()\nn := 9\n" + _TRADE_ON_REQUEST)
    _assert_requested_sma_size(cpp, 5)


_ASK_SMA = 'request.security("SYNTH:OTHER", "60", ta.sma(close, n))'


@pytest.mark.parametrize("body, arguments", [
    # expectation corrected: refused -> 5 and 9, because each call has a request of its own.
    (f"f() => {_ASK_SMA}\nfirst = f()\nn := 9\nx = first + f()\n", ["5", "9"]),
    (f"f() => {_ASK_SMA}\nfirst = f()\nn := 7\nsecond = f()\nn := 9\nx = first + second + f()\n",
     ["5", "7", "9"]),
    (f"f() => {_ASK_SMA}\ng() => f()\nfirst = g()\nn := 9\nx = first + g()\n", ["5", "9"]),
    (f"f() => {_ASK_SMA.replace('sma', 'ema')}\nfirst = f()\nn := 9\nx = first + f()\n",
     ["5", "9"]),
    ("bool biased = true\n"
     f"f() => {_ASK_SMA.replace('sma(close, n)', 'stdev(close, n, biased)')}\n"
     "first = f()\nn := 9\nbiased := false\nx = first + f()\n", ["5, true", "9, false"]),
    (f"method above(float price) => {_ASK_SMA} - price\n"
     "first = close.above()\nn := 9\nx = first + open.above()\n", ["5", "9"]),
], ids=["two-calls", "a-call-between-the-writes", "through-a-wrapper", "an-ema", "a-flag-as-well",
        "a-method"])
def test_requested_copy_in_a_function_has_the_length_of_each_call(body, arguments):
    cpp = transpile('//@version=6\nstrategy("requested length of each call")\nint n = 5\n'
                    + body + _TRADE_ON_REQUEST)
    # Each request with what its indicator is built from, and built from again.
    built = re.findall(r"\b_sec(\d+)__ta_\w+\(([^()]*)\)", cpp)
    built += re.findall(r"^\s*_sec(\d+)__ta_\w+ = [\w:<>]+\((.*)\);$", cpp, re.M)
    assert set(built) == {(str(request), text) for request, text in enumerate(arguments)}, built


def test_requested_copy_in_an_uncalled_function_needs_no_length():
    cpp = transpile('//@version=6\nstrategy("requested length in an uncalled function")\n'
                    'int n = 5\nf() => request.security("SYNTH:OTHER", "60", ta.sma(close, n))\n'
                    "n := 9\nx = close - n\n" + _TRADE_ON_REQUEST)
    assert not re.findall(r"\b_sec\d+__ta_sma", cpp)


def test_requested_copy_in_a_lower_timeframe_array_reads_the_length_at_the_request():
    cpp = transpile('//@version=6\nstrategy("lower timeframe length")\n'
                    'int n = 5\nsamples = request.security_lower_tf("SYNTH:OTHER", "1", ta.sma(close, n))\n'
                    "n := 9\nx = array.size(samples) > 0 ? array.get(samples, 0) : na\n"
                    + _TRADE_ON_REQUEST)
    _assert_requested_sma_size(cpp, 5)


def test_requested_copy_through_a_global_reads_the_length_at_the_indicator_call():
    cpp = transpile('//@version=6\nstrategy("requested chart indicator")\n'
                    'int n = 5\nsample = ta.sma(close, n)\nn := 9\n'
                    'x = request.security("SYNTH:OTHER", "60", sample)\n' + _TRADE_ON_REQUEST)
    # expectation corrected: an average made for the request -> the script's own line, which the
    # request runs, because a line that was worked out before a later one changes its source needs
    # that order. The average of that line has the length at the call, 5, as before.
    assert set(re.findall(r"\b_ta_sma\w*\((\d+)\)", cpp)) == {"5"}
    assert re.search(
        r"_pf_requested_lines_0_\(\) \{\s+sample = \(history_advances_new_bar\(\) \? "
        r"_ta_sma_1\.compute\(current_bar_\.close\)", cpp)


def test_requested_copy_between_writes_reads_the_last_unconditional_length():
    cpp = transpile('//@version=6\nstrategy("requested length between writes")\n'
                    'int n = 5\nn := 7\nx = request.security("SYNTH:OTHER", "60", ta.sma(close, n))\n'
                    "n := 9\nplot(x)\n" + _TRADE_ON_REQUEST)
    _assert_requested_sma_size(cpp, 7)


def test_a_length_that_an_if_writes_above_the_request_is_worked_out_on_the_requested_bars():
    source = ('//@version=6\nstrategy("requested length between writes")\n'
              'int n = 5\nif close > open\n    n := 7\n'
              'x = request.security("SYNTH:OTHER", "60", ta.sma(close, n))\n'
              "n := 9\nplot(x)\n" + _TRADE_ON_REQUEST)
    # expectation corrected: refused -> a length of 5 or 7, because the request runs the lines
    # above it on each requested bar. The line below it doesn't count.
    assert re.search(
        r"n = 5;\s+if \(.*\) \{\s+n = 7;\s+\}\s+pf_requested1 = \(history_advances_new_bar\(\) \? "
        r"_ta_sma_1\.compute\(current_bar_\.close, pineforge::source::ta_number\(n\)\)",
        transpile(source))


def test_requested_copy_after_every_write_keeps_the_final_length():
    cpp = transpile('//@version=6\nstrategy("requested length after every write")\n'
                    'int n = 5\nn := 9\nx = request.security("SYNTH:OTHER", "60", ta.sma(close, n))\n'
                    "plot(x)\n" + _TRADE_ON_REQUEST)
    _assert_requested_sma_size(cpp, 9)


def _sma_calls(cpp):
    return [line for line in cpp.splitlines() if re.search(r"\b_ta_sma\w*\.compute\(", line)]


def test_length_after_a_bar_dependent_write_is_read_by_the_call():
    cpp = transpile('//@version=6\nstrategy("length after a bar-dependent write")\n'
                    "int n = 5\nif close > open\n    n := 9\na = ta.sma(close, n)\nplot(a)\n")
    # No constructor or reset sizes the indicator; the call passes the length it reads.
    assert re.findall(r"\b_ta_sma\w*\((\d+)\)", cpp) == []
    assert not re.search(r"^\s*_ta_sma\w* = ", cpp, re.M)
    calls = _sma_calls(cpp)
    assert calls and all("ta_number(n)" in call for call in calls), calls


def test_length_read_between_writes_is_bound_at_the_call():
    cpp = transpile('//@version=6\nstrategy("length between writes")\n'
                    "int n = 5\nn := 7\na = ta.sma(close, n)\nn := 9\nplot(a)\n")
    # The final value is not the value at the call's line.
    assert re.findall(r"\b_ta_sma\w*\((\d+)\)", cpp) == []
    assert not re.search(r"^\s*_ta_sma\w* = ", cpp, re.M)
    calls = _sma_calls(cpp)
    assert calls and all(re.search(r"PineFixedSma\(pineforge::source::simple_ta_length\(\(n\),", call)
                         for call in calls), calls


def test_function_length_called_before_a_later_write_is_read_by_the_call():
    cpp = transpile('//@version=6\nstrategy("function length before a later write")\n'
                    "int n = 5\nf() => ta.sma(close, n)\na = f()\nn := 9\nplot(a)\n")
    # The call runs where n is 5: the final value 9 neither sizes nor rebuilds the indicator.
    assert "9" not in re.findall(r"\b_ta_sma\w*\((\d+)\)", cpp)
    assert not re.search(r"^\s*_ta_sma\w* = [\w:<>]+\(9\);$", cpp, re.M)
    calls = _sma_calls(cpp)
    assert calls and all(re.search(r"simple_ta_length\(\(n\),|ta_number\(n\)", call)
                         for call in calls), calls


def test_function_length_called_after_every_write_keeps_the_final_value():
    cpp = transpile('//@version=6\nstrategy("function length after every write")\n'
                    "int n = 5\nn := 9\nf() => ta.sma(close, n)\na = f()\nplot(a)\n")
    # Every call runs after the write, so the final value is the value at each call.
    sizes = re.findall(r"\b_ta_sma\w*\((\d+)\)", cpp)
    assert sizes and set(sizes) == {"9"}, sizes


# TradingView requires a simple EMA length. A bar number proves that the
# length is a series; a counter alone still reaches the generator.
_SERIES_LENGTH = "'ta.ema' with a series argument for simple parameter 'length'"


@pytest.mark.parametrize("first, length, message", [
    ("1", "n + bar_index", _SERIES_LENGTH),
    ("1", "n + counted()", "Unsupported TA constructor length"),
    ("bar_index", "n + 1", _SERIES_LENGTH),
    ("bar_index", "n", _SERIES_LENGTH),
    ("counted()", "n", "Unsupported TA constructor length"),
], ids=["a-bar-number", "a-running-count", "the-name-itself", "the-name-alone",
        "a-name-that-counts"])
def test_a_length_that_changes_by_bar_is_refused_before_a_later_write(first, length, message):
    # docs/reference/support-contracts.md, the row on lengths: a call above the
    # write takes the length of its own line, once if it "is the same on every
    # bar". These aren't, and ta.ema takes no other: the 5 comes too late.
    with pytest.raises(CompileError) as caught:
        transpile('//@version=6\nstrategy("a length that changes")\n'
                  "counted() =>\n    var int bars = 0\n    bars += 1\n    bars\n"
                  f"int n = {first}\nx = ta.ema(close, {length})\nn := 5\nplot(x)\n")
    assert message in str(caught.value)


def test_length_read_before_a_selected_write_sizes_and_resets_with_that_value():
    cpp = transpile('//@version=6\nstrategy("length before a selected write")\n'
                    "int n = 5\na = ta.sma(close, n)\nif timeframe.isdaily\n    n := 9\nplot(a)\n")
    sizes = re.findall(r"\b_ta_sma\w*\((\d+)\)", cpp)
    assert sizes and set(sizes) == {"5"}, sizes
    rebuilt = re.findall(r"^\s*_ta_sma\w* = [\w:<>]+\((.*)\);$", cpp, re.M)
    assert all(args == "5" for args in rebuilt), rebuilt


def test_offset_read_between_writes_is_checked_when_it_runs():
    cpp = transpile('//@version=6\nstrategy("offset between writes")\n'
                    "int n = 1\nn := 2\nx = close[n]\nn := 3\nplot(x)\n")
    # The value at the read is not the final one, so the offset is not a proven constant.
    assert re.search(r"auto _pf_idx_v = \([^;]*\bn\b[^;]*\);", cpp), cpp


def test_top_level_width_reads_a_written_name_at_its_line():
    gen = _generator("int n = 5\nbig = n * 1000000000\nn := 1\n")
    assert gen._is_int64_builtin_init("big")


def _bar_store(cpp, name):
    """The right-hand side of the one store of ``name`` in the bar body."""
    stores = re.findall(rf"^ +{name} = (.+);$", cpp, re.M)
    assert len(stores) == 1, stores
    return stores[0]


def test_read_before_a_later_write_takes_the_value_of_its_line():
    formed = _bar_store(transpile(
        '//@version=6\nstrategy("read before a later write")\n'
        "int n = 300\nc = n > 100\nn := 60\n"), "c")
    # c is formed while n holds 300: from the literal, from the member, or folded.
    assert not re.search(r"\b60\b", formed), formed
    assert formed == "true" or re.search(r"\b(300|n)\b", formed), formed


def test_numeric_truth_conversion_before_a_fixed_write():
    # Test the conversion itself: Pine v6 does not allow an implicit
    # conversion in a bool declaration. A missing number converts to false.
    gen = _generator("int level = na\nint current = level\nlevel := 3\n")
    read = gen.ctx.ast.body[-2].value
    converted = gen._coerce_bool_expr("level", read)
    assert "auto _pf_bool_v = (level);" in converted
    assert "is_na(_pf_bool_v) ? false : (_pf_bool_v != 0)" in converted


def test_unstable_initializer_reads_the_member_after_its_write():
    formed = _bar_store(transpile(
        '//@version=6\nstrategy("unstable initializer")\n'
        "n = int(close)\nn := 5\nx = n + 1\n"), "x")
    assert re.search(r"\bn\b", formed), formed
    assert not re.search(r"\b5\b", formed), formed


def test_member_name_is_not_a_read_of_an_input():
    gen = _generator('max = input.int(7, "Other")\nn = math.max(2, 3)\n')
    assert "n" not in gen._input_backed_vars


def test_scalar_initializer_reads_the_binding_visible_in_its_block():
    gen = _generator('''n = input.int(7, "Length")
var int outerSeed = n
if close > open
    int n = 3
    var int innerSeed = n
''')
    initializers = gen.ctx.var_member_init_exprs
    assert gen._scalar_var_init_depends_on_runtime_input(initializers["outerSeed"])
    assert not gen._scalar_var_init_depends_on_runtime_input(initializers["innerSeed"])
    assert "innerSeed = n;" in gen.generate()


def test_matrix_initializer_is_inferred_beside_a_scalar_with_the_same_name():
    gen = _generator("""if close > open
    grid = matrix.new<int>(2, 2, 1)
else
    grid = 1
""")
    assert gen._matrix_specs["grid"].element.name == "int"


@pytest.mark.parametrize("text", ["array.new", "array.from"])
def test_constructor_words_in_a_string_do_not_make_an_array(text):
    cpp = transpile(f'''//@version=6
strategy("String storage")
var string labelText = "{text}"
plot(str.length(labelText))
''')
    assert "std::string labelText" in cpp


def test_shadowed_name_does_not_hide_a_math_member():
    gen = _generator('n = input.int(7, "Length")\n')
    gen._lexical_known_var_tombstones = {"max"}
    reset = gen._runtime_ctor_arg_for_reset("math.max(n, 2)")
    assert reset is not None and 'get_input_int("Length", 7)' in reset


@pytest.mark.parametrize("variable", ["math", "multiplier"])
def test_bare_names_must_be_stable_even_when_spelled_like_builtins(variable):
    gen = _generator(f'n = input.int(3, "Length")\n{variable} = bar_index % 2\n')
    assert gen._runtime_ctor_arg_for_reset(f"n + {variable}") is None


def test_a_math_call_alone_needs_no_reset_for_an_unrelated_input():
    gen = _generator('max = input.int(7, "Other")\n')
    assert gen._runtime_ctor_arg_for_reset("math.max(2, 3)") is None


def test_unfolded_persistent_length_runs_like_its_literal():
    from tests._compile import run_emitted_tu
    from tests._series_sma_oracle import per_bar_driver, per_bar_rows

    cpp = transpile('''//@version=6
strategy("Stable length")
max = input.int(7)
var int n = math.max(2, 3)
z = ta.ema(close, n)
control = ta.ema(close, 3)
plot(z)
''')
    closes = (10, 13, 14, 19, 12, 15)
    driver = per_bar_driver(("n", "z", "control"), inputs=(("max", "11"),), closes=closes)
    output = run_emitted_tu(cpp, driver, opt="-O0", label="persistent EMA length")
    rows = per_bar_rows(output, width=3, bars=len(closes))
    assert all(length == 3 for length, _, _ in rows)
    assert len({control for _, _, control in rows[2:]}) > 1
    for _, actual, control in rows[2:]:
        assert actual == control


def test_title_containing_a_comment_opener_keeps_the_input_getter():
    gen = _generator()
    reset = gen._runtime_ctor_arg_for_reset('input.int(3, "/* )") + 2')
    assert reset is not None and 'get_input_int("/* )", 3)' in reset


@pytest.mark.parametrize("body", [
    'anchor = true\nlevels(bool anchor) => ta.pivot_point_levels("Classic", anchor)\n'
    'p = levels(close > open)\n',
    'kind = "Classic"\nlevels(simple string kind) => ta.pivot_point_levels(kind, true)\n'
    'p = levels("Traditional")\n',
])
def test_pivot_parameters_are_not_literals_from_a_different_scope(body):
    gen = _generator(body)
    assert any(site.class_name == "_PFPivotPointLevels" for site in gen.ctx.ta_call_sites)


@pytest.mark.parametrize("expression", [
    "round(abs.__class__.__base__.__subclasses__().__len__())",
    "abs.__class__",
    "math.__dict__",
    "math.sin.__call__(0)",
    "math.pi.__class__",
    "round.__call__(7)",
    "math.sin(0).__class__",
    "abs(abs)",
    "(lambda: 7)()",
    "(1, 7)[1]",
    "[7][0]",
    "([x for x in (1, 2)])",
    "({'value': 7})",
    "('7')",
    "round(*(7,))",
    "round(number=7)",
    "(saved := 7)",
    "sum([1, 2])",
])
def test_python_object_grammar_is_not_constant_folded(expression: str) -> None:
    assert _generator()._resolve_known(expression) == expression


def test_attribute_escape_is_rejected_through_public_transpile() -> None:
    source = '''//@version=6
strategy("reject object introspection")
value = ta.sma(close, round(abs.__class__.__base__.__subclasses__().__len__()))
'''
    with pytest.raises(CompileError) as error:
        transpile(source, filename="object-introspection.pine")
    assert "object-introspection.pine:3:" in str(error.value)


def test_folding_does_not_invoke_python_expression_execution(monkeypatch) -> None:
    gen = _generator()
    calls = []

    def forbidden(*args, **kwargs):
        calls.append(args)
        raise AssertionError("Python expression execution must not be used")

    with monkeypatch.context() as patch:
        patch.setattr(builtins, "eval", forbidden)
        folded = gen._resolve_known("math.abs(-7) + round(2.5)")
        refused = gen._resolve_known("round(abs.__class__.__name__)")
    assert calls == []
    # The sum is 7 + 3, using the captured TradingView result math.round(2.5) = 3.
    assert folded == "10"
    assert refused == "round(abs.__class__.__name__)"


@pytest.mark.parametrize(("expression", "expected"), [
    ("length / 2", "8"),
    ("(length - 4) / (2 + 1)", "4"),
    ("+length + -2", "14"),
    ("(length % 3)", "1"),
    ("abs(-length)", "16"),
    ("math.abs(-length)", "16"),
    ("round(length / 3)", "5"),
    ("math.round(length / 3)", "5"),
    # TradingView capture: math.round(2.5) is 3.
    ("round(2.5)", "3"),
    ("math.round(math.pow(2, 60))", "1152921504606846976"),
    ("math.round(math.pow(2, 60)) % 7 + 1", "2"),
    ("math.pow(2, 3)", "8"),
    ("math.sin(math.pi / 2)", "1"),
    ("math.log(1) + math.exp(0)", "1"),
])
def test_existing_numeric_folds_are_preserved(expression: str, expected: str) -> None:
    gen = _generator()
    gen._known_vars["length"] = 16
    assert gen._resolve_known(expression) == expected


@pytest.mark.parametrize("expression", [
    "math.round(math.sqrt(length))",
    "math.ceil(length / 3)",
    "math.floor(length / 3)",
])
def test_previously_unfolded_math_keeps_its_existing_fallback(expression: str) -> None:
    gen = _generator()
    gen._known_vars["length"] = 16
    assert gen._resolve_known(expression) == expression


def test_new_math_domain_does_not_disagree_with_runtime_rounding() -> None:
    # The old folder did not admit sqrt: its import rewrite failed. Adding it
    # here would newly fold round(sqrt(6.25)) to Python's 2, while runtime C++
    # std::round computes 3. The folder still declines it; the length is a
    # simple one, so the run-time C++ works it out when the run is set up --
    # 3, as Pine's math.round rounds a tie up -- and it used to be refused
    # instead. (The text moved with the rule, no value did: the C++ used to
    # stand at the call, for its first execution.)
    source = '''//@version=6
strategy("keep existing math domain")
value = ta.sma(close, math.round(math.sqrt(6.25)))
'''
    cpp = transpile(source)
    assert "PineFixedSma(2)" not in cpp
    # A new run gives every declared member its default back and then sets the
    # length up, so the member is written twice and the second value holds. The line that
    # puts a run's state back is no part of that.
    default, length = re.findall(
        r"^ +this->_pf_ta_arg0_ta_sma_1 = (?!_pf_script_state_checkpoint_)(.*);$", cpp, re.M)
    assert default == "1"
    assert f"{ROUND_WHOLE}(std::sqrt(6.25))" in length
    assert "_ta_sma_1 = pineforge::source::PineFixedSma(_pf_ta_arg0_ta_sma_1);" in cpp


@pytest.mark.parametrize("name", ["round", "math.round"])
@pytest.mark.parametrize("precision", [-1000000000, -1024, 1024, 1000000000])
def test_round_with_a_zero_or_infinite_scale_keeps_the_expression(name, precision) -> None:
    expression = f"{name}(1, {precision})"
    # Derived from the rule; the old value had no TradingView reading.
    assert _generator()._resolve_known(expression) == expression
    assert _fold(f"{expression} == 1") == (False, True)


@pytest.mark.parametrize(("expression", "expected"), [
    ("round(125, -1)", "130"),
    ("round(135, -1)", "140"),
    # TradingView capture: math.round(1.25, 1) is 1.3.
    ("math.round(1.25, 1)", "1.3"),
    ("math.round(1.2499999999995, 1)", "1.3"),
])
def test_round_uses_whole_and_fractional_steps(expression: str, expected: str) -> None:
    assert _generator()._resolve_known(expression) == expected


def test_round_result_type_depends_on_presence_of_precision() -> None:
    whole = constant_fold.fold_numeric_expression("math.round(2.5)", {})
    assert type(whole) is int and whole == 3
    result = constant_fold.fold_numeric_expression("math.round(2.5, 0)", {})
    assert isinstance(result, float) and result == 3.0


def test_rounded_float_input_default_keeps_float_text() -> None:
    gen = _generator('amount = input.float(math.round(2.5, 0), "Amount")\n')
    assert gen._resolve_known("amount") == "3.0"


@pytest.mark.parametrize("expression", [
    "unknown + 1",
    "1 / 0",
    "math.sqrt(-1)",
    "math.exp(10000)",
    "math.pow(1e308, 2)",
    "math.factorial(1000000000)",
    "(1e309)",
    "2 ** 1000000000",
    "1 << 1000000000",
    "9" * 1000 + " + 1",
    "1 + " * 2000 + "1",
    "abs(" * 80 + "1" + ")" * 80,
    " + ".join(["1"] * 200),
])
def test_invalid_or_unbounded_fold_preserves_original_expression(expression: str) -> None:
    assert _generator()._resolve_known(expression) == expression


def test_known_names_are_bound_as_numeric_values_not_rewritten(monkeypatch) -> None:
    gen = _generator()
    gen._known_vars.update({"length": 16, "length2": 4, "e": 9, "abs": 8})
    assert gen._resolve_known("length / length2") == "4"
    assert gen._resolve_known("math.abs(-length)") == "16"
    assert gen._resolve_known("math.log(math.e)") == "1"
    # Derived from the rule; the old value had no TradingView reading.
    assert gen._resolve_known("abs(7)") == "7"
    assert gen._resolve_known("abs(-abs)") == "8"
    monkeypatch.setattr(gen, "_known_var_is_lexically_shadowed", lambda name: name == "length")
    assert gen._resolve_known("length / length2") == "length / length2"


def test_known_non_numeric_objects_are_never_coerced() -> None:
    class NonNumeric:
        def __add__(self, other):
            pytest.fail("constant folding called an object-supplied operator")

    gen = _generator()
    gen._known_vars["value"] = NonNumeric()
    assert gen._resolve_known("value + 1") == "value + 1"
    gen._known_vars["value"] = "16"
    assert gen._resolve_known("value + 1") == "value + 1"


def test_folded_math_ta_lengths_compile_and_keep_runtime_input_reads() -> None:
    cpp = transpile('''//@version=6
strategy("bounded numeric constructors")
length = input.int(16, "Length")
rounded = math.round(length / 3)
first = ta.sma(close, rounded)
second = ta.sma(close, math.abs(-6))
third = ta.sma(close, math.pow(5, 1))
fourth = ta.sma(close, math.abs(-8) / 2)
fifth = ta.sma(close, math.pow(2, 3))
''')
    constructor = next(line for line in cpp.splitlines() if "explicit GeneratedStrategy()" in line)
    assert re.findall(r"_ta_sma_\d+\((\d+)\)", constructor) == ["5", "6", "5", "4", "8"]
    reset = next(
        line for line in cpp.splitlines()
        if "_ta_sma_1 = pineforge::source::PineFixedSma" in line
    )
    assert 'get_input_int("Length", 16)' in reset
    assert "std::round" in reset
    compile_cpp(cpp, label="safe-numeric-constructors")


def test_unfolded_math_keeps_existing_input_reset_and_compiles() -> None:
    cpp = transpile('''//@version=6
strategy("existing runtime math domain")
length = input.int(16, "Length")
root = math.round(math.sqrt(length))
first = ta.sma(close, root)
second = ta.sma(close, math.ceil(length / 3))
third = ta.sma(close, math.floor(length / 3))
''')
    constructor = next(line for line in cpp.splitlines() if "explicit GeneratedStrategy()" in line)
    assert re.findall(r"_ta_sma_\d+\((\d+)\)", constructor) == ["1", "1", "1"]
    resets = [
        line for line in cpp.splitlines()
        if "= pineforge::source::PineFixedSma" in line
    ]
    assert any('get_input_int("Length", 16)' in line and "std::sqrt" in line for line in resets)
    assert any('get_input_int("Length", 16)' in line and "std::ceil" in line for line in resets)
    assert any('get_input_int("Length", 16)' in line and "std::floor" in line for line in resets)
    compile_cpp(cpp, label="existing-unfolded-math-input-resets")


def test_negative_round_ties_match_in_constant_and_runtime_expressions():
    from tests._compile import run_emitted_tu
    from tests._series_sma_oracle import per_bar_driver, per_bar_rows

    # TradingView rounds both negative ties away from zero.
    cases = [(-2.5, -3), (-0.5, -1)]
    for value, expected in cases:
        assert _fold(f"math.round({value})") == (expected, True)

    cpp = transpile('''//@version=6
strategy("Negative rounding ties")
sampleValue = -close
roundedValue = math.round(sampleValue)
plot(roundedValue)
''')
    driver = per_bar_driver(
        ("sampleValue", "roundedValue"), closes=tuple(-value for value, _ in cases),
    )
    output = run_emitted_tu(cpp, driver, opt="-O0", label="negative rounding ties")
    assert per_bar_rows(output, width=2, bars=len(cases)) == cases
