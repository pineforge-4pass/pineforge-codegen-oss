"""Numeric comparisons with ``na`` in Pine.

Pine Script relational comparisons (``==`` ``!=`` ``<`` ``>`` ``<=`` ``>=``)
with an ``na`` operand evaluate *falsy*. The engine's na sentinels are
``INT_MIN`` for ``int``/``int64_t`` and NaN for ``double``:

* An ``int`` sentinel is a *finite* very-negative integer, so naive C++
  diverges from Pine on EVERY relational (ordered and equality alike).
* A ``double`` NaN already yields ``false`` under IEEE for
  ``==`` ``<`` ``>`` ``<=`` ``>=`` (matching Pine); the only diverging float
  cell is ``!=`` (IEEE ``NaN != x`` is true, Pine is falsy).

The codegen wraps every numeric relational involving a float in a single-
evaluation lambda. It rejects ``na`` operands and derives all six operators
from one magnitude-independent equality predicate:
``left == right or abs(left - right) <= 1e-10``. An integer that can be missing
is a ``double`` (docs/reference/known-codegen-quirks.md, 9) and is compared the
same way; two integers that are always there keep C++'s own operator. Boolean
and string equality remain native C++, and so does the arm of a ``switch``
unless one of the two numbers can have a fraction.

For example, if ``raw`` is ``na`` on the first bar, ``raw == 0`` is false.
The assignment ``lr := raw == 0 ? 1 : raw`` saves ``na`` in the persistent
``var int lr``. While ``lr`` is missing, ``lr == 1``, ``lr == -1`` and
``raw != lr`` are all false, even if ``raw`` later has a value.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile

from tests._checked_ta_cpp import with_long_comparisons
from tests._compile import compile_cpp, skip_if_no_compile_env


def _gen(body: str, *, libraries: dict[str, str] | None = None) -> str:
    """The C++ of ``body``, each comparison in the longer form that asks every
    question by itself (``test_float_comparison_forms.py`` holds it against the
    one that is written)."""
    return with_long_comparisons(transpile(
        '//@version=6\nstrategy("T")\n' + body + "\n", libraries=libraries,
    ))


# The na-aware wrapper's fingerprint in the emitted C++.
def _float_cmp(cpp: str, op: str) -> bool:
    """True iff a relational of doubles applies Pine's fixed-band comparator."""
    compare = {
        "==": "(_pfc_eq)",
        "!=": "(!_pfc_eq)",
        "<": "((_pfc_l < _pfc_r) && !_pfc_eq)",
        ">": "((_pfc_l > _pfc_r) && !_pfc_eq)",
        "<=": "((_pfc_l < _pfc_r) || _pfc_eq)",
        ">=": "((_pfc_l > _pfc_r) || _pfc_eq)",
    }[op]
    return (
        "_pna_l = (" in cpp
        and "!is_na(_pna_l) && !is_na(_pna_r)" in cpp
        and "std::fabs(_pfc_l - _pfc_r) <= 1e-10" in cpp
        and compare in cpp
    )


# ---------------------------------------------------------------------------
# Integer relationals: a missing number answers false to ALL SIX operators.
# `a`/`b` are `var int` variables that can be missing.
# expectation corrected, here and in each test below that has an int which can be missing: the
# wrapper of whole numbers -> that of floats, because such an int is held in a double
# (docs/reference/known-codegen-quirks.md, 9). Every answer is the old one.
# ---------------------------------------------------------------------------
_INT_PRELUDE = "var int a = na\nvar int b = na\n"


def test_int_eq_wraps():  # na == na / x == na
    cpp = _gen(_INT_PRELUDE + "x = a == b ? 1 : 0\nplot(x)")
    assert _float_cmp(cpp, "=="), cpp


def test_int_neq_wraps():  # x != na
    cpp = _gen(_INT_PRELUDE + "x = a != b ? 1 : 0\nplot(x)")
    assert _float_cmp(cpp, "!="), cpp


def test_int_gt_wraps():  # x > na
    cpp = _gen(_INT_PRELUDE + "x = a > b ? 1 : 0\nplot(x)")
    assert _float_cmp(cpp, ">"), cpp


def test_int_lt_wraps():  # na < x
    cpp = _gen(_INT_PRELUDE + "x = a < b ? 1 : 0\nplot(x)")
    assert _float_cmp(cpp, "<"), cpp


def test_int_le_wraps():  # na <= x
    cpp = _gen(_INT_PRELUDE + "x = a <= b ? 1 : 0\nplot(x)")
    assert _float_cmp(cpp, "<="), cpp


def test_int_ge_wraps():  # x >= na
    cpp = _gen(_INT_PRELUDE + "x = a >= b ? 1 : 0\nplot(x)")
    assert _float_cmp(cpp, ">="), cpp


def test_int_compared_to_literal_wraps():
    """``locked_regime == 0`` — one operand a literal, the other an int that
    can be missing — still wraps."""
    cpp = _gen("var int lr = na\nx = lr == 0 ? 1 : 0\nplot(x)")
    assert _float_cmp(cpp, "=="), cpp


@pytest.mark.parametrize("op", ["<", ">", "<=", ">=", "==", "!="])
def test_comparison_before_a_fixed_write(op):
    # The declaration gives na at this read. The last write can supply a
    # length later in the script, but it cannot make this comparison true.
    order = f'if level {op} 5\n    strategy.entry("L", strategy.long)\n'
    cpp = _gen("int level = na\n" + order + "level := 3")
    assert _float_cmp(cpp, op), cpp
    assert "auto _pna_l = (level); auto _pna_r = (5);" in cpp

    # A number set just once needs only the same operator as the literal.
    fixed = _gen("const int level = 3\n" + order)
    assert f"if ((3 {op} 5)) {{" in fixed


@pytest.mark.parametrize("declaration, op, limit, literal", [
    ("int", "<", "5", "3"),
    ("var int", "!=", "5", "3"),
    ("float", "!=", "5", "3.0"),
    ("int", ">=", "-1", "3"),
])
def test_comparison_before_a_conditional_write(declaration, op, limit, literal):
    order = f'if level {op} {limit}\n    strategy.entry("L", strategy.long)\n'
    cpp = _gen(f"{declaration} level = na\n" + order + "if bar_index == 10\n    level := 3")
    # A skipped write can leave the number missing, whatever its type is.
    assert _float_cmp(cpp, op), cpp

    kind = "float" if declaration == "float" else "int"
    fixed = _gen(f"const {kind} level = {literal}\n" + order)
    if kind == "float" or limit == "-1":
        # The literal and the constant use the same full float comparison.
        direct = _gen(order.replace("level", literal))
        condition, = (line for line in direct.splitlines() if f"_pna_l = ({literal});" in line)
        assert condition in fixed.splitlines()
    else:
        assert f"if (({literal} {op} {limit})) {{" in fixed


@pytest.mark.parametrize("body", [
    "int level = na\nbelow() => level < 5\nanswer = below()\nlevel := 3",
    "below() =>\n    int level = na\n    result = level < 5\n"
    "    level := 3\n    result\nanswer = below()",
], ids=["global", "local"])
def test_function_reads_a_missing_number_before_its_last_write(body):
    # Both the global at the call and the local at the comparison are missing.
    cpp = _gen(body + '\nif answer\n    strategy.entry("L", strategy.long)')
    assert _float_cmp(cpp, "<"), cpp
    fixed = _gen("const int level = 3\nbelow() => level < 5\nplot(below() ? 1 : 0)")
    assert "(3 < 5)" in fixed


def test_float_read_before_a_whole_number_write_keeps_its_equality_band():
    # The number is a float at the comparison, even if its final value is 3.
    order = 'if level != 5\n    strategy.entry("L", strategy.long)\n'
    cpp = _gen("float level = na\n" + order + "level := 3")
    assert _float_cmp(cpp, "!="), cpp
    fixed = _gen("const float level = 3.0\n" + order)
    assert _float_cmp(fixed, "!=") and "auto _pna_l = (3.0);" in fixed


def test_missing_integer_in_arithmetic_before_a_fixed_write():
    # The number is missing at the sum. A double holds its na, and one more than
    # that is na without a question (quirk 9 in docs/reference/known-codegen-quirks.md).
    cpp = _gen("int level = na\nnextLevel = level + 1\nlevel := 3\nplot(nextLevel)")
    assert "double level = 0.0;" in cpp
    assert "double nextLevel = 0.0;" in cpp
    assert "nextLevel = (level + 1);" in cpp


def test_int_compared_to_na_literal_wraps():
    """``someInt == na`` — the bare ``na`` lowers to ``na<double>()`` but the
    mixed inferred types route through the float comparator; both sentinels
    are still rejected before the equality result is returned."""
    # A v5 library retains direct-na comparisons under a v6 entry script.
    cpp = _gen(
        "import examples/Relations/1 as relations\nplot(relations.compare())",
        libraries={"examples/Relations/1": (
            '//@version=5\nlibrary("Relations")\n'
            "export compare() =>\n"
            "    var int lr = na\n"
            "    x = lr == na ? 1 : 0\n"
            "    x\n"
        )},
    )
    assert _float_cmp(cpp, "=="), cpp


# ---------------------------------------------------------------------------
# Float relationals — all six share one fixed absolute equality band. The same
# wrapper also preserves Pine's falsy-on-na rule for every operator.
# ---------------------------------------------------------------------------
def test_float_neq_wraps():
    cpp = _gen("float f = close\nfloat g = open\nx = f != g ? 1 : 0\nplot(x)")
    assert _float_cmp(cpp, "!="), cpp


def test_float_neq_na_literal_wraps():
    # The v5 numeric comparison keeps the same na-aware float wrapper.
    cpp = _gen(
        "import examples/Relations/1 as relations\nplot(relations.compare(close))",
        libraries={"examples/Relations/1": (
            '//@version=5\nlibrary("Relations")\n'
            "export compare(float f) =>\n"
            "    x = f != na ? 1 : 0\n"
            "    x\n"
        )},
    )
    assert _float_cmp(cpp, "!="), cpp


# ---------------------------------------------------------------------------
# The other five float operators use the same equality-band lowering.
# ---------------------------------------------------------------------------
def test_float_eq_uses_fixed_band():
    cpp = _gen("float f = close\nfloat g = open\nx = f == g ? 1 : 0\nplot(x)")
    assert _float_cmp(cpp, "=="), cpp


def test_float_lt_uses_fixed_band():
    cpp = _gen("float f = close\nfloat g = open\nx = f < g ? 1 : 0\nplot(x)")
    assert _float_cmp(cpp, "<"), cpp


def test_float_gt_uses_fixed_band():
    cpp = _gen("float f = close\nfloat g = open\nx = f > g ? 1 : 0\nplot(x)")
    assert _float_cmp(cpp, ">"), cpp


def test_float_ge_uses_fixed_band():
    cpp = _gen("float f = close\nfloat g = open\nx = f >= g ? 1 : 0\nplot(x)")
    assert _float_cmp(cpp, ">="), cpp


def test_float_le_uses_fixed_band():
    cpp = _gen("float f = close\nfloat g = open\nx = f <= g ? 1 : 0\nplot(x)")
    assert _float_cmp(cpp, "<="), cpp


def test_finn_ratio_boundary_uses_fixed_band():
    cpp = _gen(
        "float body = math.abs(close - open)\n"
        "float upper = high - math.max(close, open)\n"
        "float ratio = upper / body\n"
        "x = ratio >= 2.5 ? 1 : 0\nplot(x)"
    )
    assert _float_cmp(cpp, ">="), cpp


def test_mixed_float_int_comparison_uses_fixed_band():
    cpp = _gen("float f = close\nx = f >= 2 ? 1 : 0\nplot(x)")
    assert _float_cmp(cpp, ">="), cpp


def test_float_band_is_overflow_safe_and_preserves_infinities():
    cpp = _gen("float f = close\nx = f == 1e300 ? 1 : 0\nplot(x)")
    assert _float_cmp(cpp, "=="), cpp
    assert "if (!(std::isfinite(_pfc_l) && std::isfinite(_pfc_r))) return false;" in cpp, cpp
    assert "_pfc_l *" not in cpp, cpp


def test_float_relational_evaluates_stateful_operand_once():
    cpp = _gen("x = math.random(0, 1, 7) >= 0.5 ? 1 : 0\nplot(x)")
    assert _float_cmp(cpp, ">="), cpp
    # A draw is a call of ``math::RandomStream::draw`` (the engine's ``math.hpp``).
    assert cpp.count("_pf_random_streams[0].draw(") == 1, cpp


def test_numeric_literal_comparison_is_naive():
    """Two compile-time constants can never be na — stay naive, no churn."""
    cpp = _gen("x = 3 > 2 ? 1 : 0\nplot(x)")
    assert "_pna_" not in cpp, cpp


def test_bool_and_or_unaffected():
    """``and``/``or`` are boolean logic, never fixed-band relationals."""
    cpp = _gen("bool p = true\nbool q = false\n"
               "x = p and q ? 1 : 0\nplot(x)")
    assert "_pna_" not in cpp, cpp
    assert "_pfc_eq" not in cpp, cpp
    assert "&&" in cpp, cpp


def test_string_equality_does_not_use_float_band():
    cpp = _gen('string a = "a"\nstring b = "b"\nx = a == b ? 1 : 0\nplot(x)')
    assert "_pfc_eq" not in cpp, cpp
    # A text that is only compared is a view (codegen/helpers.py, compared_text).
    assert 'std::string_view("a") == std::string_view("b")' in cpp, cpp


# ---------------------------------------------------------------------------
# A switch on a number with a fraction takes an arm as == does.
# expectation corrected, in the four tests on a float below: C++'s own == -> the fixed band,
# because TradingView takes the arm 0.3 for 0.1 + 0.2 (recorded; tests/test_switch_on_decimals.py
# runs it). The source of the old rows, the default arm for 1.0000000004 beside the arm 1.0, holds
# for both: these two are 4e-10 apart, outside the band.
# ---------------------------------------------------------------------------
def _takes_by_the_band(cpp: str, arm: str) -> bool:
    return (f"([&]{{ auto _pna_l = (__switch_val_0); auto _pna_r = ({arm}); " in cpp
            and _float_cmp(cpp, "=="))


def test_float_keyed_switch_expression_uses_fixed_band():
    cpp = _gen(
        "float f = close\n"
        "int x = switch f\n"
        "    1.0000000004 => 1\n"
        "    => 0\n"
        "plot(x)"
    )
    assert "auto __switch_val_" in cpp, cpp
    assert _takes_by_the_band(cpp, "1.0000000004"), cpp


def test_float_keyed_switch_multiple_cases_use_fixed_band():
    cpp = _gen(
        "float f = close\n"
        "int x = switch f\n"
        "    1.0000000004 => 1\n"
        "    2.0 => 2\n"
        "    => 0\n"
        "plot(x)"
    )
    assert _takes_by_the_band(cpp, "1.0000000004"), cpp
    assert _takes_by_the_band(cpp, "2.0"), cpp


def test_float_keyed_switch_statement_uses_fixed_band():
    cpp = _gen(
        "float f = close\n"
        "int x = 0\n"
        "switch f\n"
        "    1.0000000004 =>\n"
        "        x := 1\n"
        "plot(x)"
    )
    assert "auto __switch_val_" in cpp, cpp
    assert _takes_by_the_band(cpp, "1.0000000004"), cpp


@pytest.mark.parametrize("lines, value, arm", [
    pytest.param("int mode = 1\n", "mode", "1", id="a-whole-number"),
    pytest.param("", "bar_index % 3", "1", id="calculated-whole-numbers"),
    pytest.param("int mode = bar_index[1]\n", "mode", "1", id="a-whole-number-that-can-be-missing"),
    pytest.param('string mode = "A"\n', "mode", '"A"', id="a-text"),
    pytest.param("bool mode = close > open\n", "mode", "true", id="a-bool"),
    pytest.param("color mode = close > open ? color.red : color.blue\n", "mode", "color.red",
                 id="a-color"),
    pytest.param("enum Mode\n    up\n    down\nMode mode = Mode.up\n", "mode", "Mode.up",
                 id="an-enum"),
])
def test_switches_without_a_fraction_stay_exact(lines, value, arm):
    cpp = _gen(f"{lines}int x = switch {value}\n    {arm} => 1\n    => 0\nplot(x)")
    assert "if (__switch_val_0 == " in cpp, cpp
    assert "auto _pna_l = (__switch_val_0)" not in cpp, cpp


def test_float_keyed_switch_evaluates_discriminator_once():
    cpp = _gen(
        "int x = switch math.random(0, 1, 7)\n"
        "    0.5 => 1\n"
        "    => 0\n"
        "plot(x)"
    )
    assert _takes_by_the_band(cpp, "0.5"), cpp
    # A draw is a call of ``math::RandomStream::draw`` (the engine's ``math.hpp``).
    assert cpp.count("_pf_random_streams[0].draw(") == 1, cpp


# ---------------------------------------------------------------------------
# request.security is a SECOND relational emission site — must be covered.
# ---------------------------------------------------------------------------
def test_security_int_relational_wraps():
    cpp = _gen('var int r = na\n'
               'htf = request.security(syminfo.tickerid, "D", r == 0 ? 1 : 2)\n'
               'plot(htf)')
    assert _float_cmp(cpp, "=="), cpp


def test_security_double_ordered_uses_float_band():
    cpp = _gen('htf = request.security(syminfo.tickerid, "D", '
               'ta.change(close) > 0 ? 1 : 0)\nplot(htf)')
    assert _float_cmp(cpp, ">"), cpp


# ---------------------------------------------------------------------------
# The first bar sets lr to na, so every later comparison with lr is false.
# ---------------------------------------------------------------------------
def test_concord_latch_shape_end_to_end():
    src = (
        "int trend = na\n"           # trend[1] on bar 0 is na
        "int raw = trend\n"
        "var int lr = 0\n"
        "if barstate.isfirst\n"
        "    lr := raw == 0 ? 1 : raw\n"   # na == 0 falsy -> latches raw (na)
        "var int cb = 0\n"
        "cb := raw != lr ? cb + 1 : 0\n"   # na-aware != feeds the reset branch
        "up = lr == 1\n"                   # falsy forever once lr is na
        "dn = lr == -1\n"
        "x = up ? 1 : (dn ? -1 : 0)\n"
        "plot(x)"
    )
    cpp = _gen(src)
    # The isfirst latch condition, the cb reset != and both lr==±1 reads
    # must all be na-aware.
    assert _float_cmp(cpp, "=="), cpp
    assert _float_cmp(cpp, "!="), cpp
    # There must be several wrapped comparisons (latch, cb, up, dn).
    assert cpp.count("_pna_l = (") >= 4, cpp


# ---------------------------------------------------------------------------
# The emitted lambda must actually compile against the engine headers
# (is_na resolves via `using namespace pineforge;`; auto temps deduce int/double).
# ---------------------------------------------------------------------------
def test_na_relational_compiles():
    skip_if_no_compile_env()
    cpp = transpile(
        '//@version=6\nstrategy("T")\nvar int a = na\nvar int b = na\nfloat f = close\n'
        "x = (a == b) or (a < b) or (a != b) or (f != f) ? 1 : 0\nplot(x)\n"
    )
    assert "_pna_l = (" in cpp
    assert with_long_comparisons(cpp) != cpp
    compile_cpp(cpp, label="ki71_na_relational")
