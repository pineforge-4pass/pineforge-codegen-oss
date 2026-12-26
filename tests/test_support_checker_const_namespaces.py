"""The namespaces that hold constants alone.

A constant is a value like any other: a variable can hold it, and a visual
call takes it as an argument. A member that the namespace does not have is an
undeclared identifier. ``alert.freq_*`` have TradingView's own texts ("all",
"once_per_bar", "once_per_bar_close"; tests/test_e2e_alert_freq_values.py).
``barmerge.*`` are numbers (on 1, off 0), and a request reads its gaps and
lookahead as the constants written.
"""
import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError

PRELUDE = '//@version=6\nstrategy("T")\n'


# ---------------------------------------------------------------------------
# A variable holds the constant
# ---------------------------------------------------------------------------

# TradingView accepts one constant of each family in a plain variable.
# Strings have the text that TradingView prints; the distinct style types use
# member keys.
@pytest.mark.parametrize("expr,expected", [
    ("extend.both", "b"),
    ("font.family_monospace", "monospace"),
    ("hline.style_dashed", "style_dashed"),
    ("location.belowbar", "BelowBar"),
    ("plot.linestyle_dotted", "linestyle_dotted"),
    ("plot.style_line", "style_line"),
    ("scale.right", "right"),
    ("shape.triangleup", "shape_triangle_up"),
    ("text.align_left", "left"),
    ("text.wrap_auto", "auto"),
    ("text.format_italic", "format_italic"),
    ("xloc.bar_index", "bi"),
    ("yloc.price", "pr"),
])
def test_const_namespace_free_expression_contract(expr, expected):
    cpp = transpile(PRELUDE + f"x = {expr}\n")
    assert f'x = std::string("{expected}");' in cpp


def test_no_arithmetic_takes_a_plot_style():
    # The style is no number: it has a type of its own.
    with pytest.raises(CompileError, match="plot_style"):
        transpile(PRELUDE + "x = plot.style_line + 1\n")


def test_const_namespace_reassignment():
    # TradingView accepts text.align_left as a string, including in a variable.
    src = PRELUDE + 'var s = "a"\ns := text.align_left\n'
    assert 's = std::string("left");' in transpile(src)


def test_plot_style_switch_keeps_the_orders():
    # TradingView accepts either arm and still runs both order calls.
    cpp = transpile(PRELUDE + """pick = input.bool(true)
style = switch pick
    true => plot.style_line
    => plot.style_line
plot(close, style = style)
if bar_index == 1
    strategy.entry("L", strategy.long)
if bar_index == 2
    strategy.close("L")
""")
    assert 'std::string("style_line")' in cpp
    assert "strategy_entry(" in cpp and "strategy_close(" in cpp


def test_plot_style_passes_through_a_parameter():
    # A Pine plot style keeps its type through the identity function.
    cpp = transpile(PRELUDE + """carry(value) => value
style = carry(plot.style_histogram)
plot(close, style = style)
""")
    assert 'carry(std::string("style_histogram"))' in cpp


def test_alignment_values_compare_as_strings():
    # The Pine reference gives the alignment constants type const string.
    cpp = transpile(PRELUDE + """same = text.align_left == text.align_left
different = text.align_left != text.align_right
""")
    # The spelling moved, no value did: a text that is only compared is a view.
    assert 'std::string_view("left") == std::string_view("left")' in cpp
    assert 'std::string_view("left") != std::string_view("right")' in cpp


def test_font_family_is_a_string_argument():
    # The reference gives font.family_monospace type const string. Check
    # the call, independently of the number of characters in the name.
    cpp = transpile(PRELUDE + "width = str.length(font.family_monospace)\n")
    assert 'width = _pf_u16_length(std::string("' in cpp


def test_alignment_has_one_value_in_every_switch_arm():
    # A case, the default and the comparison all read the same Pine string.
    cpp = transpile(PRELUDE + """side = switch
    close > open => text.align_left
    => text.align_left
same = side == text.align_left
""")
    assert 'std::string("align_left")' not in cpp
    assert 'side == std::string_view("left")' in cpp


@pytest.mark.parametrize("lines", [
    pytest.param("mark = label.new(bar_index, high)\nlabel.set_textalign(mark, text.align_left)\n",
                 id="setter-that-draws"),
    pytest.param("side = switch\n    close > open => text.align_left\n    => \"other\"\n"
                 "width = str.length(side)\n", id="read-at-run-time"),
])
def test_alignment_has_the_same_value_in_every_use(lines):
    # What reads the constant does not change what it is.
    assert 'std::string("align_left")' not in transpile(PRELUDE + lines)


@pytest.mark.parametrize("expr", ["text.align_sideways", "plot.style_unknown",
                                  "font.family_unknown", "location.middle"])
@pytest.mark.parametrize("check_support", [True, False])
def test_unknown_drawing_constant_is_not_a_value(expr, check_support):
    with pytest.raises(CompileError, match=expr):
        transpile(PRELUDE + f"x = {expr}\n", check_support=check_support)


@pytest.mark.parametrize("expr, value", [
    ("barmerge.gaps_on", "1"),
    ("barmerge.lookahead_off", "0"),
])
def test_barmerge_free_expression_has_its_value(expr, value):
    """A barmerge constant is a value a script may hold and compare
    (TradingView/Request/3's ``var gapStrategy = gaps ? barmerge.gaps_on :
    barmerge.gaps_off``; ``fixtures/tail_f_tv/barmerge_values``).
    A request's gaps and lookahead still read the constant as written."""
    cpp = transpile(PRELUDE + f"x = {expr}\n")
    assert f"x = {value};" in cpp


@pytest.mark.parametrize("name", [
    "barmerge.gaps_maybe", "alert.freq_never", "plot.style_wavy", "text.align_middle",
])
def test_an_unknown_member_is_an_undeclared_identifier(name):
    with pytest.raises(CompileError) as refused:
        transpile(PRELUDE + f"x = {name}\n")
    diagnostic, = refused.value.diagnostics
    assert (diagnostic.code, diagnostic.message) == (
        "PF-E5105", f'Undeclared identifier "{name}"')


def test_alert_freq_free_expression_has_its_value():
    cpp = transpile(PRELUDE + "x = alert.freq_once_per_bar\n")
    assert 'std::string("once_per_bar")' in cpp


@pytest.mark.parametrize("member", ["bg_color", "fg_color"])
def test_chart_colors_warn_not_rejected(member):
    # Cosmetic chart-theme reads: no backtest-logic effect. Transpile (no-op),
    # not rejected; codegen emits a default color.
    transpile(PRELUDE + f"c = chart.{member}\n")


# ---------------------------------------------------------------------------
# Argument-context uses must keep transpiling
# ---------------------------------------------------------------------------

def test_plot_with_style_constant_still_transpiles():
    transpile(PRELUDE + "plot(close, style=plot.style_line)\n")


def test_plotshape_with_constants_still_transpiles():
    transpile(
        PRELUDE
        + "plotshape(close > open, style=shape.triangleup, "
        "location=location.belowbar, size=size.small)\n"
    )


def test_hline_with_style_constant_still_transpiles():
    transpile(PRELUDE + "hline(50, linestyle=hline.style_dashed)\n")


def test_label_new_with_text_constants_still_transpiles():
    transpile(
        PRELUDE
        + 'label.new(bar_index, high, "x", xloc=xloc.bar_index, '
        "yloc=yloc.price, textalign=text.align_left)\n"
    )


def test_alert_with_freq_constant_still_transpiles():
    transpile(PRELUDE + 'alert("msg", alert.freq_once_per_bar)\n')


def test_strategy_decl_with_scale_constant_still_transpiles():
    transpile('//@version=6\nstrategy("T", scale=scale.right)\nplot(close)\n')


def test_request_security_barmerge_kwargs_still_transpile():
    src = PRELUDE + (
        'htf = request.security(syminfo.tickerid, "60", close, '
        "gaps=barmerge.gaps_off, lookahead=barmerge.lookahead_off)\n"
    )
    transpile(src)


def test_request_security_lookahead_on_now_supported():
    # lookahead_on is engine-supported: it transpiles (no CompileError) and
    # registers the HTF request with the lookahead flag set true. The per-kwarg
    # value-shape validation still rejects non-barmerge values (see
    # test_request_security_bad_gaps_still_rejected).
    src = PRELUDE + (
        'htf = request.security(syminfo.tickerid, "60", close, '
        "lookahead=barmerge.lookahead_on)\n"
    )
    out = transpile(src)
    assert "input_tf_, true, false)" in out


def test_request_security_bad_gaps_still_rejected():
    src = PRELUDE + (
        'htf = request.security(syminfo.tickerid, "60", close, gaps=close)\n'
    )
    with pytest.raises(CompileError, match="gaps"):
        transpile(src)


# ---------------------------------------------------------------------------
# export keyword (A6)
# ---------------------------------------------------------------------------

def test_export_in_expression_rejected():
    with pytest.raises(CompileError, match="export"):
        transpile(PRELUDE + "x = export + 1\n")


def test_export_function_definition_rejected():
    src = PRELUDE + "export f(float x) =>\n    x * 2\nplot(close)\n"
    with pytest.raises(CompileError, match="export") as caught:
        transpile(src)
    assert caught.value.diagnostics[0].location.line == 3
    assert caught.value.diagnostics[0].location.col == 1
