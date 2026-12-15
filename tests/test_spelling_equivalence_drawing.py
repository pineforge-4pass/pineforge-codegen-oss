"""Equivalent drawing and colour arguments must reach the same C++ operation."""

import re

from pineforge_codegen import transpile, transpile_full


HEADER = '//@version=6\nstrategy("drawing arguments")\n'
LINE = "ln = line.new(bar_index, low, bar_index + 1, high)\n"


def _rhs(expression, setup=""):
    cpp = transpile(HEADER + setup + f"observed = {expression}\n")
    return next(line.strip().removeprefix("observed = ") for line in cpp.splitlines()
                if line.strip().startswith("observed = "))


def _effects(result, body):
    cpp = transpile(
        HEADER + "var samples = array.new_float()\n"
        "recordSample(float v) =>\n"
        "    array.push(samples, v)\n"
        f"    {result}\n" + body + "\n"
    )
    return re.findall(r"\brecordSample(?:_cs\d+)?\(current_bar_\.\w+\)", cpp)


def test_692_line_namespace_width():
    positional = _effects("2", LINE + "line.set_width(ln, recordSample(close))")
    named = _effects("2", LINE + "line.set_width(ln, width=recordSample(close))")
    assert len(positional) == 1
    assert named == positional


def test_694_box_text():
    setup = "bx = box.new(bar_index, high, bar_index + 1, low)\n"
    positional = _effects('"note"', setup + "box.set_text(bx, recordSample(close))")
    named = _effects('"note"', setup + "box.set_text(text=recordSample(close), id=bx)")
    assert len(positional) == 1
    assert named == positional


def test_696_label_receiver_color():
    setup = "lb = label.new(bar_index, high)\n"
    positional = _effects("color.red", setup + "lb.set_color(recordSample(close))")
    named = _effects("color.red", setup + "lb.set_color(color=recordSample(close))")
    assert len(positional) == 1
    assert named == positional


def test_698_linefill_color():
    setup = LINE + "band = linefill.new(ln, line.copy(ln), color.green)\n"
    positional = _effects("color.blue", setup + "linefill.set_color(band, recordSample(close))")
    named = _effects("color.blue", setup + "linefill.set_color(band, color=recordSample(close))")
    assert len(positional) == 1
    assert named == positional


def test_1291_xloc_value():
    call = "box.new(time, high, time, low, xloc={})"
    direct = _rhs(call.format("xloc.bar_time"))
    alias = _rhs(call.format("axis"), "axis = xloc.bar_time\n")
    assert "XLoc::bar_time" in direct
    assert alias == direct


def test_1292_yloc_value():
    call = "label.new(bar_index, high, yloc={})"
    direct = _rhs(call.format("yloc.belowbar"))
    alias = _rhs(call.format("placement"), "placement = yloc.belowbar\n")
    assert "YLoc::belowbar" in direct
    assert alias == direct


def test_1293_extend_value():
    call = "line.new(bar_index, low, bar_index + 1, high, extend={})"
    direct = _rhs(call.format("extend.both"))
    alias = _rhs(call.format("direction"), "direction = extend.both\n")
    assert "true, true" in direct
    assert alias == direct


def test_650_plot_argument_effect():
    stored = _effects("v", "sample = recordSample(close)\nplot(sample)")
    inline = _effects("v", "plot(recordSample(close))")
    assert len(stored) == 1
    assert inline == stored


def test_172_gradient_value_diagnostics():
    def diagnostics(expr):
        result = transpile_full(HEADER + f"observed = {expr}\n")
        return [d.message for d in result["diagnostics"]]

    direct = diagnostics("color.blue")
    gradient = diagnostics("color.from_gradient(2, 0, 5, color.blue, color.blue)")
    assert gradient == direct


def test_1678_color_new_transparency():
    direct = _rhs("color.new(color.red, 35)")
    computed = _rhs("color.new(color.red, 7 * 5)")
    assert "pine_color::new_color(" in direct
    assert computed == direct


def test_1729_visual_member_string_parameter():
    # box.style_dashed is an uninventoried, zero-lowered visual member.
    setup = "echoStyle(string style) => style\n"
    positional = _rhs("echoStyle(box.style_dashed)", setup)
    named = _rhs("echoStyle(style=box.style_dashed)", setup)
    assert 'std::string("")' in positional
    assert named == positional


def test_1460_gradient_endpoint_value():
    direct = _rhs("color.orange")
    gradient = _rhs("color.from_gradient(close, 0, 100, color.orange, color.orange)")
    assert direct != "0;"
    assert gradient == direct


def test_1679_color_new_base_value():
    direct = _rhs("color.new(color.teal, 25)")
    alias = _rhs("color.new(tint, 25)", "tint = color.teal\n")
    assert "pine_color::new_color(" in direct
    assert alias == direct


def test_1740_color_rgb_transparency():
    direct = _rhs("color.rgb(1, 2, 3, 40)")
    computed = _rhs("color.rgb(1, 2, 3, transp=10 + 30)")
    assert "pine_color::new_color(" in direct
    assert computed == direct


def test_1460_gradient_na_endpoint_fades_the_other_colour():
    # Pine manual: the gradient "starts with no color at all" with na as bottom_color.
    # https://www.tradingview.com/pine-script-docs/visuals/colors/
    literal = _rhs("color.from_gradient(5, 0, 10, na, color.red)")
    held = _rhs("color.from_gradient(5, 0, 10, color.red, shade)", "color shade = na\n")
    assert "_pf_gradient_a = (na<int64_t>());" in literal
    assert "shade" in held
    # At either midpoint, keep red's RGB and interpolate alpha from/to zero.
    for rhs, missing, present in ((literal, "a", "b"), (held, "b", "a")):
        fade = (f"if (is_na(_pf_gradient_{missing})) "
                f"_pf_gradient_{missing} = _pf_gradient_{present} & 0xFFFFFF;")
        assert "return 0;" not in rhs
        assert rhs.index("if (_pf_gradient_v >=") < rhs.index(fade)
        assert rhs.index(fade) < rhs.index("_pf_shift < 32")
        assert "(_pf_to - _pf_from) * _pf_fraction" in rhs
        assert "return _pf_packed;" in rhs
