"""Pine v5 rules inside an inlined v5 library (``library_v5``).

A library keeps its own ``//@version``, and a v6 script can import a v5 one.
``V5_RULES`` holds every difference TradingView's migration guide to v6 lists
and what PineForge does with it inside a v5 library body: lower it with v5's
rule, refuse the construct by the library's name, or nothing because it
cannot reach a library body's lowering. The implemented rules are pinned end
to end by ``tests/test_e2e_library_v5.py``; these tests pin each lowering and
each refusal. The libraries are synthetic, written here.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError, Level
from pineforge_codegen.library_v5 import V5_RULES
from tests._pine_libraries import library_sources

HEAD = '//@version=6\nstrategy("T")\nimport pftest/Five/1 as F\n'
TAIL = 'if na(x) or x > 0\n    strategy.entry("L", strategy.long)\n'


def _lib(body: str) -> dict[str, str]:
    return {"pftest/Five/1": '//@version=5\nlibrary("Five")\n' + body}


def _cpp(lib_body: str, call: str) -> str:
    return transpile(HEAD + call + TAIL, libraries=_lib(lib_body))


def _body(cpp: str, name: str) -> str:
    """The C++ body of inlined function ``name`` (its first call-site variant)."""
    match = re.search(rf"\b{re.escape(name)}(?:_cs\d+)?\([^)]*\) \{{", cpp)
    assert match, name
    return cpp[match.end():].split("\n    }")[0]


def _refusal(lib_body: str, call: str) -> str:
    with pytest.raises(CompileError) as err:
        transpile(HEAD + call + TAIL, libraries=_lib(lib_body))
    (diag,) = [d for d in err.value.diagnostics if d.level == Level.ERROR]
    assert diag.message.startswith("library 'pftest/Five/1' is //@version=5: "), diag.message
    assert diag.location.file == "pftest/Five/1"
    return diag.message


def test_every_implemented_rule_is_pinned_here():
    """``tests/test_official_surface.py`` locks ``V5_RULES`` to the migration
    guide's list; each implemented rule has a lowering test below."""
    implemented = {k for k, r in V5_RULES.items() if r.disposition == "implemented"}
    assert implemented == {
        "implicit-bool-cast", "lazy-and-or", "const-int-division",
        "timeframe-period-multiplier", "negative-array-index", "default-colors",
        "dynamic-for-boundary"}


# -- implemented ---------------------------------------------------------

@pytest.mark.parametrize("expr, lowered", [
    ("5 / 2", "int"), ("-7 / 2", "int"), ("C / 2", "int"), ("k / 2", "int"),
    ("math.max(5, 7) / 2", "int"), ("str.length(\"abc\") / 2", "int"),
    ("(true ? 5 : 7) / 2", "int"), ("int(7.9) / 2", "int"),
    ("m / 2", "fractional"), ("bar_index / 2", "fractional"),
    ("n / 2", "fractional"), ("nz(7) / 2", "fractional"), ("5.0 / 2", "fractional"),
])
def test_int_division_follows_v5_qualifiers(expr, lowered):
    body = ('int C = 5\n'
            f'export f(int n) =>\n    k = 9\n    var m = 7\n    m += 2\n    {expr}\n')
    cpp = _cpp(body, 'x = F.f(3)\n')
    ret = [line for line in _body(cpp, "Five_v1__f").splitlines() if "return" in line][-1]
    # int(a / b): the quotient narrowed back to an int (quirk 9's na-preserving
    # cast): the 32-bit one, or the 64-bit one when an operand is itself a
    # 64-bit int (``int(7.9)``, an int() of a float).
    narrowed = "(int)_pf_v" in ret or "(int64_t)_pf_v" in ret
    assert narrowed == (lowered == "int"), ret


def test_and_or_evaluate_both_operands_in_a_v5_body_only():
    body = 'export f(bool a, bool b) => a and b or a\n'
    cpp = _cpp(body, 'x = F.f(close > open, high > low) ? 1 : 0\n')
    assert "const bool _pf_v5_l" in cpp
    v6 = transpile('//@version=6\nstrategy("T")\nf(bool a, bool b) => a and b or a\n'
                   'x = f(close > open, high > low) ? 1 : 0\n' + TAIL)
    assert "_pf_v5_l" not in v6


@pytest.mark.parametrize("left,op,cpp_op", [("false", "and", "&&"), ("true", "or", "||")])
def test_v5_logical_evaluation_is_independent_of_unrelated_requests(left, op, cpp_op):
    body = f"export f(bool b) => {left} {op} b\n"
    call = "x = F.f(close > open) ? 1 : 0\n"
    plain = _body(_cpp(body, call), "Five_v1__f")
    # Even a decisive left operand must not skip the read of b.
    assert re.search(
        rf"const bool (\w+) = \({left}\); const bool (\w+) = \(\w+\); "
        rf"return \1 {re.escape(cpp_op)} \2;", plain,
    )
    unrelated = 'other = request.security(syminfo.tickerid, "60", close)\nplot(other)\n'
    assert _body(_cpp(body, call + unrelated), "Five_v1__f") == plain


@pytest.mark.parametrize("left,op,right,cpp_op", [
    ("false", "and", "true", "&&"),
    ("true", "or", "false", "||"),
])
def test_logical_default_keeps_its_evaluation_at_a_v6_call(left, op, right, cpp_op):
    # The caller supplies the omitted argument, but the library wrote it.
    body = f"export f(bool b = {left} {op} {right}) => b ? 1 : 0\n"
    source = HEAD + "x = F.f()\n" + TAIL
    eager = transpile(source, libraries=_lib(body))
    lazy = transpile(source, libraries={
        "pftest/Five/1": '//@version=6\nlibrary("Five")\n' + body,
    })
    assert f"({left} {cpp_op} {right})" in lazy
    # Both values must be evaluated, in order, before the C++ operator.
    assert re.search(
        rf"const bool (\w+) = \({left}\); const bool (\w+) = \({right}\); "
        rf"return \1 {re.escape(cpp_op)} \2;", eager,
    )


def test_eager_logical_history_writes_after_the_left_operand():
    body = ("twice(float v) => v * 2.0\n"
            "export f(bool take, float v) => take and twice(v)[1] > v\n")
    cpp = _cpp(body, "x = F.f(close > open, close) ? 1 : 0\n")
    # There is no skipped path to compensate for. The write belongs inside
    # the second operand, after the first value and before combining them.
    assert re.search(
        r"const bool (\w+) = [^;]+; const bool (\w+) = .*\.push\(.*return \1 && \2;",
        cpp,
    )


@pytest.mark.parametrize("version", [5, 6])
def test_library_ternary_samples_local_history_before_selection(version):
    library = (f'//@version={version}\nlibrary("Five")\n'
               "initial(float v) =>\n"
               "    var float sample = v\n"
               "    sample\n"
               "export f(bool take, float v) => take ? initial(v)[1] : 0.0\n")
    cpp = transpile(HEAD + "x = F.f(close > open, close)\n" + TAIL,
                    libraries={"pftest/Five/1": library})
    # The ternary selects the read. The first sample must be captured even
    # if the first execution takes the other arm.
    assert re.search(
        r"(\w+)\.push\(\w+\(.*\)\);\n.*\1\.update\(.*\);\n"
        r"\s*return .*\?.*\1\[", cpp,
    )


def test_a_for_loops_end_is_fixed_in_a_v5_body():
    body = 'export f(int n) =>\n    int it = 0\n    for i = 0 to n\n        it += 1\n    it\n'
    cpp = _cpp(body, 'x = F.f(3)\n')
    loop = [line for line in _body(cpp, "Five_v1__f").splitlines() if "for (int" in line]
    assert loop and all("_for_end_" not in line.split(";")[-1] for line in loop), loop


def test_v5_colors_and_timeframe_period():
    body = ('export r() => color.r(color.red) + color.g(color.teal) + color.b(color.yellow)\n'
            'export tf() => timeframe.period\n')
    cpp = _cpp(body, 'x = F.r()\ns = F.tf()\nplot(x)\nif s == "D"\n    strategy.entry("S", strategy.short)\n')
    assert "0xffFF5252LL" in cpp and "0xff00897BLL" in cpp and "0xffFFEB3BLL" in cpp
    period = _body(cpp, "Five_v1__tf")
    assert all(f"tf_is_{unit}(" in period for unit in ("daily", "weekly", "monthly"))
    assert all(f'"{literal}"' not in period for literal in ("1D", "1W", "1M"))


def test_a_v5_top_level_constant_and_field_default_keep_v5_colors():
    body = ('color TEAL = color.new(color.teal, 50)\n'
            'export type P\n    color c = color.red\n'
            'export f() => color.g(TEAL) + color.r(P.new().c)\n')
    cpp = _cpp(body, 'x = F.f()\n')
    assert "00897B" in cpp and "FF5252" in cpp


def test_a_negative_array_index_is_an_error_in_a_v5_body():
    cpp = _cpp('export at(array<int> a, int i) => array.get(a, i)\n',
               'x = F.at(array.from(1, 2, 3), -1)\n')
    body_cpp = _body(cpp, "Five_v1__at")
    assert "__pf_array_index" in body_cpp and "__pf_raw_index<0?" not in body_cpp


def test_a_bool_na_reads_as_false_where_v5_casts_it():
    body = ('export f(float v) =>\n    bool b = v > 1\n    bool n = na\n'
            '    (not b ? 1 : 0) + (n and true ? 1 : 0) + (n or false ? 1 : 0)\n')
    assert "Five_v1__f" in _cpp(body, 'x = F.f(na)\n')


def test_imported_copy_reads_the_parameters_history():
    cpp = _cpp(
        'export lag(float source) =>\n'
        '    saved = source\n'
        '    source[1] - saved[2]\n',
        'x = F.lag(close)\n',
    )
    # Both offsets must index the same argument, not a second local series.
    assert re.search(r"return [^\n]*\b(\w+)\[1\][^\n]*\b\1\[2\]", cpp)


def test_imported_quotient_keeps_its_value_at_an_untyped_call():
    cpp = _cpp(
        'keep(value) => value\n'
        'export half(int n) =>\n'
        '    portion = n / 2\n'
        '    keep(portion)\n',
        'x = F.half(bar_index)\n',
    )
    # Only the identity helper returns its argument directly.
    assert re.search(r"\bdouble \w+\(double (\w+)\) \{\s*return \1;", cpp)


@pytest.mark.parametrize("actual", [
    "array.get(array.from(1.25, 2.75), 0)",
    "array.median(array.from(1, 2))",
])
def test_imported_array_result_does_not_take_another_calls_int_slot(actual):
    cpp = _cpp(
        'keep(value) => value\n'
        'export total() =>\n'
        '    first = keep(1)\n'
        f'    first + keep({actual})\n',
        'x = F.total()\n',
    )
    assert re.search(r"\bdouble \w+\(double (\w+)\) \{\s*return \1;", cpp)


def test_imported_int_element_keeps_an_integer_return_type():
    cpp = _cpp(
        'keep(value) => value\n'
        'export element() => keep(array.get(array.from(3, 7), 0))\n',
        'x = F.element()\n',
    )
    assert re.search(r"\b(?:int|int64_t) \w+\((?:int|int64_t) (\w+)\) \{\s*return \1;", cpp)


def test_imported_fractional_write_widens_only_the_nonconstant_quotient():
    cpp = _cpp(
        'export half(int n) =>\n'
        '    int part = n\n'
        '    part := n / 2\n'
        '    part\n'
        'export whole() =>\n'
        '    int part = 0\n'
        '    part := 5 / 2\n'
        '    part\n',
        'x = F.half(bar_index)\ntruncated = F.whole()\nplot(truncated)\n',
    )
    assert re.search(r"\bdouble x\b", cpp)
    assert re.search(r"\b(?:int|int64_t) truncated\b", cpp)


def test_imported_return_propagates_the_argument_qualifier():
    libraries = _lib('export forward(int n) =>\n    local = n\n    local\n')
    caller = HEAD + 'keep(simple int amount) => amount\n'
    with pytest.raises(CompileError) as caught:
        transpile(caller + 'x = keep(F.forward(bar_index))\n' + TAIL, libraries=libraries)
    (error,) = [d for d in caught.value.diagnostics if d.level == Level.ERROR]
    assert error.code == "PF-E2080"
    assert error.args["argument_qualifier"] == "series"
    assert error.args["parameter_qualifier"] == "simple"
    assert error.location.line == 5

    cpp = transpile(caller + 'x = keep(F.forward(7))\n' + TAIL, libraries=libraries)
    assert re.search(r"\b(?:int|int64_t) x\b", cpp)


@pytest.mark.parametrize("version", [5, 6])
def test_imported_method_does_not_shadow_a_bare_builtin(version):
    library = (
        f'//@version={version}\nlibrary("Five")\n'
        'export method plot(float price) => price + 1\n'
    )
    with pytest.raises(CompileError) as caught:
        transpile(HEAD + 'x = F.plot(close)\nplot(x, linewidth = 0)\n' + TAIL,
                  libraries={"pftest/Five/1": library})
    (error,) = [d for d in caught.value.diagnostics if d.level == Level.ERROR]
    assert error.code == "PF-E2091"
    assert error.location.line == 5


def test_imported_clock_history_is_not_the_callers_variable():
    source = (
        '//@version=6\nstrategy("Clock")\n'
        'hour = bar_index + 40\n'
        'import pftest/Five/1 as F\n'
        'x = F.previous() + hour\n'
    )
    cpp = transpile(source + TAIL, libraries=_lib('export previous() => hour[1]\n'))
    # The library reads the exchange clock. Its buffer has just one writer.
    (clock,) = re.findall(r"\b(\w+)\.push\(pine_hour\(", cpp)
    assert f"{clock}[1]" in cpp
    assert len(re.findall(rf"\b{re.escape(clock)}\.push\(", cpp)) == 1


def test_imported_sizing_string_is_not_the_callers_record_field():
    source = (
        '//@version=6\nstrategy("Sizing")\n'
        'import pftest/Five/1 as F\n'
        'type Mode\n    int cash\n'
        'readAmount(Mode strategy) =>\n'
        '    caption = F.mode()\n'
        '    amount = strategy.cash\n'
        '    log.info(caption)\n'
        '    amount\n'
        'cashAmount = readAmount(Mode.new(3))\n'
        'plot(cashAmount, title = "Amount")\n'
    )
    cpp = transpile(source, libraries=_lib('export mode() => strategy.cash\n'))
    # TradingView's list of the size kinds gives the constant's own text, "cash_per_order".
    assert re.search(r'std::string \w+\(\) \{\s*return std::string\("cash_per_order"\);', cpp)
    assert re.search(r"\bamount\s*=.*\.cash\b", cpp)


# -- refused ------------------------------------------------------------

@pytest.mark.parametrize("body, call, fragment", [
    ('half(x) => x / 2\nexport f() => half(5)\n', 'x = F.f()\n',
     "depends on its call"),
    ('export f() => request.security(syminfo.tickerid, "60", close)\n', 'x = F.f()\n',
     "request.security() in a v5 library"),
    ('export f() => 6[1]\n', 'x = F.f()\n', "[] on a literal"),
    ('export f() => color.red[1]\n', 'x = F.f()\n', "[] on a built-in constant"),
    ('export type P\n    float v\nexport f(P p) => p.v[1]\n', 'x = F.f(F.P.new(close))\n',
     "a user-defined type's field"),
    ('export f() =>\n    var n = 5\n    n += 1\n    ta.ema(close, n)\n', 'x = F.f()\n',
     "a reassigned variable passed as ta.ema()'s length"),
    ('bool G = close > open and high > low\nexport f() => G ? 1 : 0\n', 'x = F.f()\n',
     "'and' in a top-level declaration"),
    ('int L = array.get(array.from(1, 2), -1)\nexport f() => L\n', 'x = F.f()\n',
     "array.get() in a top-level declaration"),
    ('export type P\n    bool b = 1 == 1\nexport f() => P.new().b ? 1 : 0\n', 'x = F.f()\n',
     "'==' in a field's default"),
])
def test_what_v5_reads_differently_is_refused_by_name(body, call, fragment):
    assert fragment in _refusal(body, call)


@pytest.mark.parametrize("expr, what", [
    ("na(b) ? 1 : 0", "na()"),
    ("nz(b, true) ? 1 : 0", "nz()"),
    ("b == false ? 1 : 0", "'=='"),
    ("b != true ? 1 : 0", "'!='"),
    ("str.length(str.tostring(b))", "str.tostring()"),
])
def test_an_observer_of_the_v5_bool_na_is_refused(expr, what):
    body = f'export f(float v) =>\n    bool b = v > 1\n    {expr}\n'
    with pytest.raises(CompileError) as err:
        transpile(HEAD + 'x = F.f(close)\n' + TAIL, libraries=_lib(body))
    messages = [d.message for d in err.value.diagnostics if d.level == Level.ERROR]
    assert any(f"{what} of a bool reads v5's third bool state" in m for m in messages), messages


def test_a_repeated_keyword_argument_is_refused_in_the_library():
    body = 'export f() => math.round(number = 2.5, number = 3.5)\n'
    with pytest.raises(CompileError) as err:
        transpile(HEAD + 'x = F.f()\n' + TAIL, libraries=_lib(body))
    (diag,) = [d for d in err.value.diagnostics if d.level == Level.ERROR]
    assert diag.location.file == "pftest/Five/1"
    assert "duplicate keyword argument 'number'" in diag.message


# Derived from the rule; the old value had no TradingView reading.
@pytest.mark.parametrize("version", (5, 6))
@pytest.mark.parametrize("declaration,call", [
    ("export f(float v) => v * 2", "F.f(close)"),
    ("export method scaled(float v, int factor) => v * factor", "close.scaled(factor = 2)"),
])
def test_imported_helper_doubles_the_requested_close(version, declaration, call):
    from tests.test_security_series_timeframe import registrations, requested_body

    libraries = {"pftest/Five/1": f'//@version={version}\nlibrary("Five")\n{declaration}\n'}
    cpp = transpile(HEAD + f'x = request.security(syminfo.tickerid, "60", {call})\n' + TAIL,
                    libraries=libraries)
    (request,) = registrations(cpp)
    site, timeframe, _ = request.split(", ", 2)
    assert timeframe == '"60"'
    assert "bar.close * 2" in requested_body(cpp, int(site))


@pytest.mark.parametrize("operator", ["and", "or"])
@pytest.mark.parametrize("version, eager", [(5, True), (6, False)])
def test_requested_helper_evaluates_the_right_operand_eagerly_in_v5(operator, version, eager):
    from tests.test_security_series_timeframe import requested_body

    libraries = {"pftest/Five/1": (
        f'//@version={version}\nlibrary("Five")\n'
        f'export f(float v) => (v > open {operator} ta.sma(v, 5) > v) ? 1 : 0\n'
    )}
    cpp = transpile(HEAD + 'x = request.security(syminfo.tickerid, "60", F.f(close))\n' + TAIL,
                    libraries=libraries)
    body = requested_body(cpp, 0)
    # An eager average is computed before the selection that reads it.
    average = body.index(".compute(bar.close)")
    selection = body.index("bar.open")
    assert (average < selection) == eager


def test_the_fixture_v5_library_inlines():
    cpp = transpile(HEAD.replace("pftest/Five/1 as F", "pftest/V5Rules/1 as R")
                    + 'x = R.divs(close)\nplot(close)\nif x != ""\n    strategy.entry("L", strategy.long)\n',
                    libraries=library_sources("pftest/V5Rules/1"))
    assert "V5Rules_v1__divs" in cpp
