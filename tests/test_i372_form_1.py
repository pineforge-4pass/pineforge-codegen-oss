"""History arguments keep the primitive family of their enclosing call."""

import json
import re

import pytest

from gate.glue import transpile_json
from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError, Level, Phase
from tests._compile import run_emitted_tu
from tests._e2e import (
    Build, assert_same_runs, chart_feed_head, execute_all, ok,
    reference_codegen, skip_unless_e2e_env, transpile_json as reference_transpile_json,
)
from tests._legacy_cpp import with_country_derivation
from tests._number_format_cpp import with_number_formatter
from tests._numeric_expected import without_missing_questions
from tests._reference_hunks import COVARIANCE_AA, with_hunk, with_the_engines_session_flag


LOCAL_SCRIPT = """//@version=6
strategy("untyped history parameter, local argument", overlay = true, initial_capital = 10000)
change(src) =>
    src - src[1]
wrapper(x) =>
    s = x
    change(s)
v = wrapper(close)
m = ta.sma(v, 20)
if ta.crossover(v, m)
    strategy.entry("Long", strategy.long, qty = 0.01)
if ta.crossunder(v, m)
    strategy.close("Long")
"""

LOCAL_CONTROL = """//@version=6
strategy("untyped history parameter, local argument", overlay = true, initial_capital = 10000)
change(float src) =>
    src - src[1]
wrapper(x) =>
    s = x
    change(s)
v = wrapper(close)
m = ta.sma(v, 20)
if ta.crossover(v, m)
    strategy.entry("Long", strategy.long, qty = 0.01)
if ta.crossunder(v, m)
    strategy.close("Long")
"""

BUILTIN_SCRIPT = """//@version=6
strategy("untyped history parameter, local argument", overlay = true, initial_capital = 10000)
change(src) =>
    src - src[1]
wrapper(x) =>
    change(ta.sma(x, 3))
v = wrapper(close)
m = ta.sma(v, 20)
if ta.crossover(v, m)
    strategy.entry("Long", strategy.long, qty = 0.01)
if ta.crossunder(v, m)
    strategy.close("Long")
"""

BUILTIN_CONTROL = """//@version=6
strategy("untyped history parameter, local argument", overlay = true, initial_capital = 10000)
change(float src) =>
    src - src[1]
wrapper(x) =>
    change(ta.sma(x, 3))
v = wrapper(close)
m = ta.sma(v, 20)
if ta.crossover(v, m)
    strategy.entry("Long", strategy.long, qty = 0.01)
if ta.crossunder(v, m)
    strategy.close("Long")
"""

USER_CALL_SCRIPT = """//@version=6
strategy("untyped history parameter, local argument", overlay = true, initial_capital = 10000)
change(src) =>
    src - src[1]
smooth(src) => ta.ema(src, 3)
wrapper(x) =>
    change(smooth(x))
v = wrapper(close)
m = ta.sma(v, 20)
if ta.crossover(v, m)
    strategy.entry("Long", strategy.long, qty = 0.01)
if ta.crossunder(v, m)
    strategy.close("Long")
"""

USER_CALL_CONTROL = """//@version=6
strategy("untyped history parameter, local argument", overlay = true, initial_capital = 10000)
change(float src) =>
    src - src[1]
smooth(src) => ta.ema(src, 3)
wrapper(x) =>
    change(smooth(x))
v = wrapper(close)
m = ta.sma(v, 20)
if ta.crossover(v, m)
    strategy.entry("Long", strategy.long, qty = 0.01)
if ta.crossunder(v, m)
    strategy.close("Long")
"""

TYPED_CALLER_CONTROL = """//@version=6
strategy("untyped history parameter, local argument", overlay = true, initial_capital = 10000)
change(src) =>
    src - src[1]
wrapper(float x) =>
    s = x
    change(s)
v = wrapper(close)
m = ta.sma(v, 20)
if ta.crossover(v, m)
    strategy.entry("Long", strategy.long, qty = 0.01)
if ta.crossunder(v, m)
    strategy.close("Long")
"""

TYPED_LOCAL_CONTROL = """//@version=6
strategy("untyped history parameter, local argument", overlay = true, initial_capital = 10000)
change(src) =>
    src - src[1]
wrapper(x) =>
    float s = x
    change(s)
v = wrapper(close)
m = ta.sma(v, 20)
if ta.crossover(v, m)
    strategy.entry("Long", strategy.long, qty = 0.01)
if ta.crossunder(v, m)
    strategy.close("Long")
"""

GLOBAL_CONTROL = """//@version=6
strategy("untyped history parameter, local argument", overlay = true, initial_capital = 10000)
change(src) =>
    src - src[1]
s = close
v = change(s)
m = ta.sma(v, 20)
if ta.crossover(v, m)
    strategy.entry("Long", strategy.long, qty = 0.01)
if ta.crossunder(v, m)
    strategy.close("Long")
"""

PAIRS = [
    pytest.param(LOCAL_SCRIPT, LOCAL_CONTROL, id="local"),
    pytest.param(BUILTIN_SCRIPT, BUILTIN_CONTROL, id="builtin"),
    pytest.param(USER_CALL_SCRIPT, USER_CALL_CONTROL, id="user_call"),
]


@pytest.mark.parametrize("script,control", PAIRS)
def test_derived_history_arguments_match_explicit_types(script, control):
    """A derived float history argument emits the complete typed control."""
    assert transpile(script) == transpile(control)


def _renamed(source):
    """Rename every authored function, parameter and variable consistently."""
    names = {
        "change": "difference", "src": "sample", "wrapper": "relay",
        "x": "value", "s": "saved", "v": "observed", "m": "average",
        "smooth": "filtered",
    }
    return re.sub(
        r"\b(?:change|src|wrapper|x|s|v|m|smooth)\b",
        lambda match: names[match.group()], source,
    )


@pytest.mark.parametrize("script,control", PAIRS)
def test_renamed_history_arguments_match_explicit_types(script, control):
    """All three derivations infer types independently of authored names."""
    assert transpile(_renamed(script)) == transpile(_renamed(control))


@pytest.mark.parametrize(
    "argument,primitive,history_expression",
    [
        pytest.param("bar_index", "int", "src - src[1]", id="int"),
        pytest.param("close > open", "bool", "src != src[1]", id="bool"),
    ],
)
def test_local_argument_preserves_primitive_family(
    argument, primitive, history_expression,
):
    """An immutable alias preserves int and bool without float coercion."""
    source = """//@version=6
strategy("primitive local history")
change(src) =>
    src - src[1]
wrapper(x) =>
    s = x
    change(s)
v = wrapper(close)
"""
    source = source.replace("src - src[1]", history_expression).replace(
        "wrapper(close)", f"wrapper({argument})",
    )
    control = source.replace("change(src)", f"change({primitive} src)")
    assert transpile(_renamed(source)) == transpile(_renamed(control))


@pytest.mark.parametrize("average", ["ema", "rma", "wma"])
def test_moving_average_arguments_share_fixed_result_inference(average):
    """Registered moving averages all infer the declared float family."""
    source = BUILTIN_SCRIPT.replace("ta.sma(x, 3)", f"ta.{average}(x, 3)")
    control = BUILTIN_CONTROL.replace("ta.sma(x, 3)", f"ta.{average}(x, 3)")
    assert transpile(_renamed(source)) == transpile(_renamed(control))


@pytest.mark.parametrize(
    "expression,primitive",
    [
        pytest.param("ta.highestbars(value, 3)", "int", id="int"),
        pytest.param("ta.crossover(value, open)", "bool", id="bool"),
        pytest.param("math.sqrt(value)", "float", id="math"),
        # Each was refused (PF-E2016) while its result stood in the signature
        # and in no list beside it.
        pytest.param("ta.cum(value)", "float", id="total"),
        pytest.param("ta.mom(value, 3)", "float", id="difference"),
        pytest.param("ta.highest(value, 3)", "float", id="highest"),
        pytest.param("ta.percentile_nearest_rank(value, 3, 50)", "float", id="percentile"),
        pytest.param("math.sum(value, 3)", "float", id="sum"),
        pytest.param("math.avg(value, open)", "float", id="average"),
        # The form with a precision gives a float, and that of ta.vwap with a
        # multiplier a tuple. Each of these calls binds to one form.
        pytest.param("math.round(value)", "int", id="rounded"),
        pytest.param("math.round(value, 1)", "float", id="rounded_to_a_digit"),
        pytest.param("ta.vwap(value)", "float", id="vwap"),
    ],
)
def test_fixed_builtin_arguments_keep_their_registered_family(
    expression, primitive,
):
    """Fixed builtin results retain their semantic primitive family."""
    source = (
        '//@version=6\nstrategy("fixed builtin history")\n'
        "previous(sample) => sample[1]\n"
        f"relay(value) => previous({expression})\n"
        "observed = relay(close)\n"
    )
    control = source.replace(
        "previous(sample)", f"previous({primitive} sample)",
    )
    assert transpile(source) == transpile(control)


@pytest.mark.parametrize(
    "expression,argument,primitive",
    [
        pytest.param("value[1]", "bar_index", "int", id="inherited_int"),
        pytest.param("value[1]", "close > open", "bool", id="inherited_bool"),
    ],
)
def test_user_call_arguments_keep_the_proven_variant_return(
    expression, argument, primitive,
):
    """A nested stateful call contributes the family its body proves."""
    source = (
        '//@version=6\nstrategy("nested primitive history")\n'
        "previous(sample) => sample[1]\n"
        f"measured(value) => {expression}\n"
        "relay(value) => previous(measured(value))\n"
        f"observed = relay({argument})\n"
    )
    control = source.replace(
        "previous(sample)", f"previous({primitive} sample)",
    )
    assert transpile(source) == transpile(control)


def test_nested_history_result_waits_for_its_local_argument():
    """A nested variant resolves its local input before supplying a result."""
    source = """//@version=6
strategy("nested local history")
previous(sample) => sample[1]
measured(value) => value[1]
relay(value) =>
    saved = value
    previous(measured(saved))
observed = relay(bar_index)
plot(observed)
"""
    control = source.replace("previous(sample)", "previous(int sample)")
    assert transpile(source) == transpile(control)


def test_nested_fixed_builtin_does_not_retype_an_unrelated_function():
    """Body proof leaves an unrelated variant's stored return unchanged."""
    source = """//@version=6
strategy("frac")
frac(x) => x - math.floor(x)
g = frac(4)
h = frac(close)
plot(g + h)
"""
    # Two call sites, as in the accepted silent2_tv/cgs2_untyped_params.pine: the
    # definition-wide return type is float, and the integer variant keeps it.
    # expectation corrected: int64_t -> double for ``x`` where 4 is handed on, because one
    # parameter has one kind of number, and a price has a fraction
    # (docs/reference/known-codegen-quirks.md, 9).
    cpp = transpile(source)
    assert "    double frac_cs0(double x) {" in cpp
    assert "    double frac_cs1(double x) {" in cpp
    assert "int64_t frac_cs0(" not in cpp


def test_chained_local_initializers_follow_declaration_bindings():
    """A second immutable alias follows the first alias's variant type."""
    source = LOCAL_SCRIPT.replace("    s = x\n", "    first = x\n    s = first\n")
    control = LOCAL_CONTROL.replace("    s = x\n", "    first = x\n    s = first\n")
    assert transpile(source) == transpile(control)


def _assert_refusal(source, message, line, column, *, filename="typing.pine"):
    """Pin the whole refusal and its authored source position."""
    with pytest.raises(
        CompileError,
        match="^" + re.escape(f"{filename}:{line}:{column}: {message}") + "$",
    ) as caught:
        transpile(source, filename=filename)
    (diagnostic,) = caught.value.diagnostics
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.ANALYZER
    assert diagnostic.message == message
    assert diagnostic.location.file == filename
    assert (diagnostic.location.line, diagnostic.location.col) == (line, column)


def _assert_nested_history(source, family, expected):
    cpp = transpile(source)
    assert re.search(rf"\b{family} previous_\w+\(const Series<{family}>& sample\)", cpp)
    driver = r"""
#include <iostream>
int main() {
    Bar bars[] = {
        Bar{10.0, 12.0, 9.0, 11.25, 1.0, 1700000000000LL},
        Bar{20.0, 21.0, 18.0, 19.75, 1.0, 1700000060000LL},
        Bar{30.0, 32.0, 29.0, 31.50, 1.0, 1700000120000LL},
        Bar{40.0, 41.0, 38.0, 38.25, 1.0, 1700000180000LL},
    };
    auto show = [](auto value) {
        if (is_na(value)) std::cout << "na";
        else std::cout << value;
    };
    for (int count = 1; count <= 4; ++count) {
        GeneratedStrategy strategy;
        strategy.run(bars, count);
        show(strategy.a);
        std::cout << " ";
        show(strategy.b);
        std::cout << "\n";
    }
}
"""
    assert run_emitted_tu(cpp, driver, opt="-O0").splitlines() == expected


@pytest.mark.parametrize(
    "body,argument,plot_expression,family,expected",
    [
        # The old refusals described missing type inference. These pairs
        # follow Pine's rules: only the first call goes through previous().
        # With a true condition, occurrence zero gives the current source.
        # A whole number that can be missing, or that another call gives as a
        # float, is stored as a double (docs/reference/known-codegen-quirks.md, 9).
        pytest.param(
            "ta.valuewhen(true, value, 0)", "bar_index", "a + b", "double",
            ["na 11.25", "0 19.75", "1 31.5", "2 38.25"],
            id="valuewhen_int",
        ),
        # In Pine v6 the missing previous bool is false, then each bar
        # reads the previous close > open while the other call gives close.
        pytest.param(
            "ta.valuewhen(true, value, 0)", "close > open", "a ? b : 0.0", "bool",
            ["0 11.25", "1 19.75", "0 31.5", "1 38.25"],
            id="valuewhen_bool",
        ),
        # The first difference is missing. Later indices rise by one;
        # each close is subtracted from the next.
        pytest.param(
            "ta.change(value)", "bar_index", "a + b", "double",
            ["na na", "na 8.5", "1 11.75", "1 6.75"], id="change_int",
        ),
        # nz replaces the first missing input with zero. The outer [1]
        # delays that zero and each subsequent index by one more bar.
        pytest.param(
            "nz(value[1])", "bar_index", "a + b", "double",
            ["na 0", "0 11.25", "0 19.75", "1 31.5"], id="nz_int",
        ),
    ],
)
def test_nested_builtin_history_keeps_each_calls_type(
    body, argument, plot_expression, family, expected,
):
    source = (
        '//@version=6\nstrategy("nested history")\n'
        "previous(sample) => sample[1]\n"
        f"held(value) => {body}\n"
        "relay(value) => previous(held(value))\n"
        f"a = relay({argument})\n"
        "b = held(close)\n"
        f"plot({plot_expression})\n"
    )
    _assert_nested_history(source, family, expected)


def test_integer_na_selection_keeps_the_located_refusal():
    """An integer selection with na keeps its unresolved body inference."""
    source = """//@version=6
strategy("nested unproven")
previous(sample) => sample[1]
held(value) => bar_index > 0 ? value : na
relay(value) => previous(held(value))
a = relay(bar_index)
b = held(close)
plot(a + b)
"""
    _assert_refusal(
        source,
        "Cannot infer the per-callsite primitive type of history parameter "
        "'sample' in callable 'previous' variant cs0; declare its type explicitly.",
        3, 1, filename="<input>",
    )


def test_valuewhen_result_reaches_a_second_history_argument():
    source = """//@version=6
strategy("nested argument proof")
previous(sample) => sample[1]
held(value) => ta.valuewhen(true, value, 0)
measured(value) => value[1]
relay(value) => previous(measured(held(value)))
a = relay(bar_index)
b = held(close)
plot(a + b)
"""
    # The old refusal was an inference gap. Pine's valuewhen gives the
    # current source here; the two [1] reads delay only the index twice.
    # An earlier value can be missing, so it is stored as a double
    # (docs/reference/known-codegen-quirks.md, 9).
    _assert_nested_history(
        source, "double", ["na 11.25", "na 19.75", "0 31.5", "1 38.25"],
    )


def test_local_declared_in_two_scopes_keeps_the_located_refusal():
    """A repeated local name supplies no new declaration-bound type proof."""
    source = """//@version=6
strategy("scoped local history")
previous(sample) => sample[1]
relay(value) =>
    if value > 0
        saved = value
        previous(saved)
    else
        saved = value
        saved
observed = relay(bar_index)
plot(observed)
"""
    _assert_refusal(
        source,
        "Cannot infer the per-callsite primitive type of history parameter "
        "'sample' in callable 'previous' variant cs0; declare its type explicitly.",
        3, 1, filename="<input>",
    )


@pytest.mark.parametrize(
    "preamble,body,primitive",
    [
        pytest.param(
            "",
            "    total = 0\n"
            "    for index = 0 to 2\n"
            "        total += previous(index)\n"
            "    total + value\n",
            "int", id="for_counter",
        ),
        pytest.param(
            "",
            "    total = 0\n"
            "    for item in array.from(0, 1, 2)\n"
            "        total += previous(item)\n"
            "    total + value\n",
            "int", id="for_in_element",
        ),
        pytest.param(
            "",
            "    float saved = bar_index\n"
            "    previous(saved)\n",
            "float", id="widened_local",
        ),
        pytest.param(
            "", "    previous(input.int(2))\n", "int", id="input_result",
        ),
        pytest.param(
            "", "    previous(str.length(str.tostring(value)))\n", "int",
            id="string_length",
        ),
    ],
)
def test_lexically_typed_arguments_match_their_explicit_controls(
    preamble, body, primitive,
):
    """Known lexical families survive exclusions from local alias inference."""
    source = (
        '//@version=6\nstrategy("lexical argument history")\n'
        "previous(sample) => sample[1]\n"
        + preamble
        + "relay(value) =>\n"
        + body
        + "observed = relay(bar_index)\nplot(observed)\n"
    )
    control = source.replace(
        "previous(sample)", f"previous({primitive} sample)",
    )
    assert transpile(source) == transpile(control)


@pytest.mark.parametrize(
    "declaration",
    [
        pytest.param("    saved = value\n    saved := value\n", id="reassigned"),
        pytest.param("    var saved = value\n", id="persistent"),
        pytest.param("    varip saved = value\n", id="intrabar_persistent"),
    ],
)
def test_unsafe_local_arguments_keep_the_located_refusal(declaration):
    """A reassigned or persistent alias supplies no new primitive proof."""
    source = (
        '//@version=6\nstrategy("unsafe local history")\n'
        "previous(sample) => sample[1]\n"
        "relay(value) =>\n"
        + declaration
        + "    previous(saved)\nobserved = relay(close)\n"
    )
    _assert_refusal(
        source,
        "Cannot infer the per-callsite primitive type of history parameter "
        "'sample' in callable 'previous' variant cs0; declare its type explicitly.",
        3, 1,
    )


@pytest.mark.parametrize(
    "expression,argument,family",
    [
        # The former math.abs refusal was an inference gap. Pine keeps
        # the source type for abs and fixnan, and widens mixed numbers.
        pytest.param("math.abs(value)", "close", "double", id="polymorphic_builtin"),
        # fixnan gives na before there is a value, and a whole number that can be
        # missing is stored as a double (docs/reference/known-codegen-quirks.md, 9).
        pytest.param("fixnan(value[1])", "bar_index", "double", id="fixnan"),
        pytest.param("nz(value[1], 0.5)", "bar_index", "double", id="replacement"),
        pytest.param("math.max(0, math.min(value, 2.5))", "bar_index", "double", id="mixed"),
    ],
)
def test_builtin_history_argument_uses_the_types_of_its_inputs(expression, argument, family):
    source = (
        '//@version=6\nstrategy("history of a built-in result")\n'
        "previous(sample) => sample[1]\n"
        f"relay(value) => previous({expression})\n"
        f"observed = relay({argument})\n"
    )
    cpp = transpile(source)
    assert re.search(rf"\b{family} previous_\w+\(const Series<{family}>& sample\)", cpp)


@pytest.mark.parametrize(
    "body",
    [
        # Without a known input, abs proves only that the result is numeric.
        pytest.param("    previous(math.abs(transformed(value)))\n", id="open_number"),
        pytest.param(
            "    saved = transformed(value)\n    previous(saved)\n",
            id="unknown_initializer",
        ),
    ],
)
def test_unknown_argument_families_keep_the_located_refusal(body):
    """An unresolved pure call cannot supply a history element type."""
    source = (
        '//@version=6\nstrategy("unknown primitive history")\n'
        "previous(sample) => sample[1]\n"
        "transformed(value) => value\n"
        "relay(value) =>\n"
        + body
        + "observed = relay(close)\n"
    )
    _assert_refusal(
        source,
        "Cannot infer the per-callsite primitive type of history parameter "
        "'sample' in callable 'previous' variant cs0; declare its type explicitly.",
        3, 1,
    )


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("relay(value) => previous(value)\n", id="direct"),
        pytest.param(
            "relay(value) =>\n    saved = value\n    previous(saved)\n",
            id="local",
        ),
    ],
)
def test_forwarded_histories_have_a_copy_each(body):
    """Direct forwarding and local aliases read the history of their own call."""
    source = (
        '//@version=6\nstrategy("primitive profile collision")\n'
        "previous(sample) => sample[1]\n"
        + body
        + "other(value) => previous(value)\n"
        "integer = relay(bar_index)\n"
        "decimal = relay(close)\n"
        "timestamp = other(time)\n"
    )
    cpp = transpile(source)
    # expectation corrected: int64_t -> double for ``sample`` where a bar number or a time is
    # handed on, because one parameter has one kind of number, and a price has a fraction
    # (docs/reference/known-codegen-quirks.md, 9). The parameter of ``other`` takes a time
    # alone and stays a whole number.
    copies = set()
    for wrapper in ("relay_cs0", "relay_cs1", "other_cs0"):
        body_cpp = cpp.split(f" {wrapper}(", 1)[1].split("\n    }", 1)[0]
        call = re.search(r"\b(previous_\w+)\(\(\[&\]\(\) -> const Series<(\w+)>&", body_cpp)
        assert call and call[2] == "double", body_cpp
        assert f"double {call[1]}(const Series<double>& sample)" in cpp
        copies.add(call[1])
    assert len(copies) == 3
    assert "double other_cs0(const Series<int64_t>& value)" in cpp


FORWARDED_SESSION_SCRIPT = """//@version=6
strategy("session history", overlay=true)
f(v) =>
    s = str.tostring(close > open, session.ispremarket[1] ? "a" : "b")
    aa = array.new<float>(3, 1.0)
    cv = aa.covariance(aa, session.ismarket[1])
    v
g(y) => f(y)
a = g(1)
b = g(1.5)
c = f(2)
x = a + b + c > 0
if x
    strategy.entry("L", strategy.long)
"""


def test_forwarded_session_calls_have_a_body_each():
    """Follow the float call through its wrapper to the actual helper body."""
    result = json.loads(transpile_json(FORWARDED_SESSION_SCRIPT))
    assert result["ok"], result["diagnostics"]
    assert not [d for d in result["diagnostics"]
                if d["code"] in {"PF-E2015", "PF-W2001", "PF-W2002"}]
    cpp = result["cpp"]
    variants = dict(re.findall(r"\b(f_\w+)\((\w+) v\) \{", cpp))
    # expectation corrected: int64_t for the bodies that get 1 and 2 -> double for all three,
    # because one parameter has one kind of number, and 1.5 has a fraction
    # (docs/reference/known-codegen-quirks.md, 9).
    assert list(variants.values()) == ["double"] * 3, variants
    wrapper = re.search(r"\bb = (g_\w+)\(1\.5\);", cpp)
    assert wrapper
    forwarded = re.search(
        rf"double {wrapper[1]}\(double y\) \{{\s*return (f_\w+)\(y\);", cpp,
    )
    assert forwarded
    assert variants[forwarded[1]] == "double"
    assert f"double {forwarded[1]}(double v)" in cpp


@pytest.mark.parametrize("first,second,direct", [
    pytest.param("1", "3", "2", id="int"),
    pytest.param("1.25", "1.5", "2.25", id="float"),
])
def test_one_forwarded_family_keeps_complete_cpp(first, second, direct, tmp_path):
    """A shared call with one argument family keeps its exact translation."""
    source = (FORWARDED_SESSION_SCRIPT
              .replace("g(1)", f"g({first})")
              .replace("g(1.5)", f"g({second})")
              .replace("f(2)", f"f({direct})"))
    base = reference_codegen("ef9ff8924bf0bf0e8b542bbce287371653f1a508")
    assert base is not None, "NOT COMPARED: base generator unavailable"
    pine = tmp_path / "strategy.pine"
    pine.write_text(source, encoding="utf-8")
    before = reference_transpile_json(pine, root=base)
    assert before["ok"], before["diagnostics"]
    # The number formatter is today's; the stops it gained are recorded on
    # TradingView. Derived, not measured: covariance over complete pairs in the
    # three copies of the helper.
    expected = with_hunk(with_number_formatter(before["cpp"], base), COVARIANCE_AA, 3)
    # expectation corrected: the script's own session test -> the engine's flag, because the
    # engine answers for every bar. Two flags, pushed or updated in each copy of the helper.
    expected = with_the_engines_session_flag(expected, 12)
    # expectation corrected: a sum that asks whether its numbers are missing -> the plain sum,
    # because these are always there (docs/reference/known-codegen-quirks.md, 9).
    expected = without_missing_questions(expected)
    assert with_country_derivation(transpile(source)) == expected


@pytest.mark.parametrize(
    "control",
    [
        pytest.param(LOCAL_CONTROL, id="typed_history"),
        pytest.param(BUILTIN_CONTROL, id="typed_builtin_history"),
        pytest.param(USER_CALL_CONTROL, id="typed_user_call_history"),
        pytest.param(TYPED_CALLER_CONTROL, id="typed_caller"),
        pytest.param(TYPED_LOCAL_CONTROL, id="typed_local"),
        pytest.param(GLOBAL_CONTROL, id="global_argument"),
        pytest.param(
            '//@version=6\nstrategy("settled history profile")\n'
            "previous(sample) => sample[1]\n"
            "relay(float value) => previous(ta.crossover(value, open))\n"
            "observed = relay(close)\n",
            id="settled_profile",
        ),
    ],
)
def test_previously_accepted_controls_still_translate(control):
    """An explicit type or a top-level argument remains accepted."""
    assert "class GeneratedStrategy" in transpile(control)


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    """Build both inferred strategies and controls on one shared feed."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("derived_history")
    feed = chart_feed_head(engine, base, 600)
    traces = "// @pf-trace v=v\n// @pf-trace m=m\n"
    return execute_all(
        engine, feed, base,
        {
            "local": Build(LOCAL_SCRIPT + traces, trace=True),
            "local_control": Build(LOCAL_CONTROL + traces, trace=True),
            "user_call": Build(USER_CALL_SCRIPT + traces, trace=True),
            "user_call_control": Build(USER_CALL_CONTROL + traces, trace=True),
        },
    )


@pytest.mark.parametrize("name", ["local", "user_call"])
def test_inferred_history_runs_like_its_explicit_control(name, runs):
    """The inferred local and nested-call strategies replay like their controls."""
    subject = ok(runs, name)
    reference = ok(runs, name + "_control")
    assert subject.trades
    assert reference.trades
    assert_same_runs(subject, reference)
