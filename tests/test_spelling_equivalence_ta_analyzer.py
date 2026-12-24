"""TA argument equivalence: one call however its arguments are spelled."""

from pineforge_codegen import _generate, transpile
from tests.test_codegen_ta_finite_choice_length import _series_call


HEADER = '//@version=6\nstrategy("TA spelling")\n'


def _site(body):
    # Compare the analyzer output of the full translation: the emitter has
    # additional eligibility checks that can hide an incorrect static proof.
    _, ctx, _, _, _ = _generate(HEADER + body, check_support=True, filename="ta.pine")
    assert len(ctx.ta_call_sites) == 1, (
        f"NOT COMPARED: expected 1 TA site, got {len(ctx.ta_call_sites)}"
    )
    return ctx.ta_call_sites[0]


def _window(body):
    site = _site(body + "\nplot(result)\n")
    return site.compute_args[0].name, site.ctor_args


def test_row_232_highestbars_implicit_source_in_then_store():
    prefix = "simple int span = 5\nvar int result = na\nif close > open\n    result := "
    explicit = _window(prefix + "ta.highestbars(high, span)")
    implicit = _window(prefix + "ta.highestbars(span)")
    assert explicit == implicit == ("high", ["span"])


def test_row_234_highestbars_nested_in_conditional_block():
    prefix = "simple int span = 5\nvar int result = na\n"
    store = "result := ta.highestbars(high, span)"
    direct = _window(prefix + "if close > open and volume > 0\n    " + store)
    nested = _window(prefix + "if close > open\n    if volume > 0\n        " + store)
    assert direct == nested == ("high", ["span"])


def test_row_235_conditional_extreme_named_default_source():
    prefix = "float result = na\nif close > open\n    sample = "
    suffix = "\n    result := sample"
    explicit = _window(prefix + "ta.lowest(source=low, length=5)" + suffix)
    positional = _window(prefix + "ta.lowest(low, 5)" + suffix)
    implicit = _window(prefix + "ta.lowest(length=5)" + suffix)
    # Every spelling is one call: the one-argument form reads high or low.
    assert explicit == positional == implicit == ("low", ["5"])


def test_row_9_pivot_constant_expressions():
    def prior_bar(args):
        cpp = transpile(HEADER + f"levels = ta.pivot_point_levels({args})\n")
        return "_s_high[1], _s_low[1], _s_close[1]" in cpp

    literal = prior_bar('"Classic", true')
    folded = prior_bar('developing=2 < 1, anchor=not false, type="Clas" + "sic"')
    assert literal == folded is True


def _length_call(body):
    # The engine header pine_ta_length.hpp: "A series length re-windows every
    # call: SeriesHighest, SeriesLowest, ...". One window reads the length.
    return _series_call(transpile(HEADER + body + "\nplot(result)\n"), "Lowest")


def test_row_286_integer_input_selector_annotation():
    body = 'threshold = input.int(10, "Threshold")\nresult = ta.lowest(low, close > threshold ? 2 : 5)'
    assert _length_call(body) == _length_call("int " + body)


def test_row_236_atr_keyword_length_in_selector():
    def call(arg):
        return _length_call(f"result = ta.lowest(low, ta.atr({arg}) > 1.0 ? 2 : 5)")

    assert call("14") == call("length=14")


def test_row_237_extreme_source_alias():
    prefix = "src = low\nn = close > open ? 2 : 5\nresult = "
    direct = _length_call(prefix + "ta.lowest(low, n)")
    alias = _length_call(prefix + "ta.lowest(src, n)")
    assert "pineforge::source::ta_number(n)" in direct
    assert "pineforge::source::ta_number(n)" in alias


def _static(source, declarations=""):
    return _site(declarations + f"result = ta.sma({source}, 3)\nplot(result)\n").is_static


def test_row_246_derived_bar_source():
    expanded = _static("(high + low + close + close) / 4.0")
    assert expanded == _static("hlcc4") is True


def test_row_243_renamed_non_input_symbol():
    def proof(name):
        return _static(name, f"{name} = strategy.position_size\n")

    assert proof("sample") == proof("inputSample") is False


def test_row_244_renamed_member_owner():
    def proof(name):
        declarations = f"type Reading\n    float price\n{name} = Reading.new(close)\n"
        return _static(f"{name}.price", declarations)

    assert proof("reading") == proof("inputReading") is False


def test_row_247_keyword_operand_in_static_call():
    positional = _static("str.length(str.tostring(strategy.position_size))")
    keyword = _static("str.length(str.tostring(value=strategy.position_size))")
    assert positional == keyword is False
