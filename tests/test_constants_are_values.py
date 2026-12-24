"""A builtin constant stands wherever a value of its type may stand.

The run has three bars: the first and the third close above their open, the
second below. Each row prints the length of ``held`` and ``held`` after a run of
one, two and three bars. A constant whose text no recording gives is compared
with itself, so no row depends on such a text.
"""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import run_emitted_tu
from tests.test_builtin_style_values import HEADER, STRING_DRIVER


UP_DOWN_UP = "4:true\n5:false\n4:true\n"
ALWAYS = "4:true\n" * 3


@pytest.mark.parametrize("body,expected", [
    pytest.param(
        "place = close > open ? location.abovebar : location.belowbar\n"
        "held = str.tostring(place == location.abovebar)\n", UP_DOWN_UP, id="ternary"),
    pytest.param(
        "face = switch\n    close > open => font.family_monospace\n"
        "    => font.family_default\n"
        "held = str.tostring(face == font.family_monospace)\n", UP_DOWN_UP, id="switch"),
    pytest.param(
        "echo(x) => x\nheld = str.tostring(echo(text.align_left) == text.align_left)\n",
        ALWAYS, id="parameter"),
    pytest.param(
        "style = close > open ? plot.style_line : plot.style_area\n"
        "held = str.tostring(style == plot.style_line)\n", UP_DOWN_UP, id="plot-style"),
    pytest.param(
        "style = hline.style_dotted\n"
        "held = str.tostring(style == hline.style_dotted and scale.right != scale.left)\n",
        ALWAYS, id="hline-style-and-scale"),
    # The reference adds the two for a text that is bold and italic.
    pytest.param(
        "both = text.format_bold + text.format_italic\n"
        "held = str.tostring(both != text.format_bold and both != text.format_none)\n",
        ALWAYS, id="sum-of-text-formats"),
    pytest.param(
        "places = array.from(location.top, location.bottom)\n"
        "held = str.tostring(places.get(1) == location.bottom)\n", ALWAYS, id="array"),
    # "small" has 5 letters, "small:true" has 10.
    pytest.param(
        "type Mark\n    string grade = size.small\n    string place\n"
        "mark = Mark.new(place = location.absolute)\n"
        'held = mark.grade + ":" + str.tostring(mark.place == location.absolute)\n',
        "10:small:true\n" * 3, id="field"),
    pytest.param(
        "grade() =>\n    if close > open\n        size.large\n    else\n        size.small\n"
        "held = grade()\n", "5:large\n5:small\n5:large\n", id="arm-of-a-function"),
    pytest.param(
        "corner() =>\n    position.top_right\nheld = corner()\n",
        "9:top_right\n" * 3, id="last-line-of-a-function"),
    # The table is not drawn, and its arguments are worked out all the same: each
    # bar takes one of the three elements, so 2, 1 and 0 are left.
    pytest.param(
        "var queue = array.from(3, 2, 1)\nvar panel = table.new(position.top_right, 1, 1)\n"
        "note(int number, string side, string face) =>\n"
        "    table.cell(panel, 0, 0, str.tostring(number), text_halign = side)\n"
        '    label.new(bar_index, high, side == text.align_left ? "l" : "r", style = face)\n'
        "    str.tostring(queue.size())\n"
        "held = note(queue.pop(), close > open ? text.align_left : text.align_right,\n"
        "     label.style_none)\n",
        "1:2\n1:1\n1:0\n", id="helper-that-draws-and-computes"),
    # display.all is 1 + 2 + 4 + 8 + 16 = 31 and display.none is 0.
    pytest.param(
        "shown = if close > open\n    display.all\nelse\n    display.none\n"
        "held = str.tostring(shown == display.all)\n", UP_DOWN_UP, id="number-in-an-arm"),
    # TradingView names this text when it refuses another commission type.
    pytest.param(
        "held = strategy.commission.cash_per_order\n",
        "14:cash_per_order\n" * 3, id="commission"),
    pytest.param(
        "figure = close > open ? earnings.actual : earnings.estimate\n"
        "held = str.tostring(figure == earnings.actual)\n", UP_DOWN_UP,
        id="field-of-a-request"),
])
def test_a_constant_is_held_where_a_value_is(body, expected):
    assert run_emitted_tu(transpile(HEADER + body), STRING_DRIVER, opt="-O0",
                          label="constant held as a value") == expected


@pytest.mark.parametrize("names,text", [
    ("extend.none extend.left extend.right extend.both", "n/l/r/b"),
    ("xloc.bar_index xloc.bar_time yloc.price yloc.abovebar yloc.belowbar", "bi/bt/pr/ab/bl"),
    ("location.abovebar location.belowbar location.top location.bottom location.absolute",
     "AboveBar/BelowBar/Top/Bottom/Absolute"),
])
def test_a_drawing_constant_prints_as_on_tradingview(names, text):
    # Recorded there: a script joined the constants to one text and printed it.
    body = "held = " + ' + "/" + '.join(names.split()) + "\n"
    assert run_emitted_tu(transpile(HEADER + body), STRING_DRIVER, opt="-O0",
                          label="text of a drawing constant") == f"{len(text)}:{text}\n" * 3


def test_an_enum_of_the_script_hides_the_constants_of_its_name():
    body = ("enum size\n    small\n    big\nsize chosen = size.small\n"
            "held = str.tostring(chosen == size.small)\n")
    assert run_emitted_tu(transpile(HEADER + body), STRING_DRIVER, opt="-O0",
                          label="enum named like a group of constants") == ALWAYS


def test_an_array_of_the_script_hides_the_constants_of_its_name():
    body = ('splits = str.split("small,big", ",")\nearnings = array.from(2.5, 1.5, 0.5)\n'
            "held = splits.get(0) + str.tostring(earnings.size())\n")
    assert run_emitted_tu(transpile(HEADER + body), STRING_DRIVER, opt="-O0",
                          label="array named like a group of constants") == "6:small3\n" * 3


@pytest.mark.parametrize("body,name", [
    ("string held = plot.style_line\n", "plot_style"),
    ('held = hline.style_solid == "style_solid"\n', "hline_style"),
    ("held = str.length(scale.left)\n", "scale_type"),
    ("held = plot.style_line == plot.linestyle_solid\n", "plot_line_style"),
], ids=["declaration", "comparison", "function", "another-own-type"])
def test_a_constant_of_an_own_type_is_no_text(body, name):
    with pytest.raises(CompileError, match=name):
        transpile(HEADER + body)
