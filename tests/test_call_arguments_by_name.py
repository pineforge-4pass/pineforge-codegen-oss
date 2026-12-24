"""A call computes the same value however its arguments are written."""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_table_receiver_types import DRIVER, HEADER


LINE = "var ln = line.new(0, 10.0, 10, 20.0)\n"
BOX = "var bx = box.new(0, 10.0, 1, 5.0)\n"
LABEL = 'var lb = label.new(0, 1.0, "a")\n'


@pytest.mark.parametrize("body, expected", [
    pytest.param(LINE + "observed = line.get_price(id = ln, x = bar_index)\n", "12",
                 id="every argument"),
    pytest.param(LINE + "observed = line.get_price(ln, x = bar_index)\n", "12",
                 id="handle in place"),
    pytest.param(LINE + "line.set_y1(id = ln, y = close)\nobserved = line.get_y1(id = ln)\n",
                 "103", id="setter"),
    pytest.param(LINE + "ln.set_xy1(y = close, x = bar_index)\n"
                 "observed = ln.get_y1() * 10 + ln.get_x1()\n", "1032", id="method"),
    # The second endpoint moves to (2, 103) on the last bar.
    pytest.param(LINE + "line.set_xy2(id = ln, y = close, x = bar_index)\n"
                 "observed = line.get_y2(ln) * 10 + line.get_x2(ln)\n", "1032", id="end"),
    # The top is the second coordinate of BOX.
    pytest.param(BOX + "observed = box.get_top(id = bx)\n", "10", id="top"),
    pytest.param(BOX + "box.set_rightbottom(id = bx, bottom = close, right = 7)\n"
                 "observed = box.get_bottom(id = bx) + box.get_right(id = bx)\n", "110",
                 id="box"),
    pytest.param(LABEL + "label.set_xy(lb, y = close, x = 4)\n"
                 "observed = label.get_y(id = lb) + label.get_x(id = lb)\n", "107",
                 id="label"),
    pytest.param("first = line.new(0, close, 1, close)\nsecond = line.copy(id = first)\n"
                 "line.set_y1(id = first, y = 0.0)\nobserved = line.get_y1(second)\n", "103",
                 id="copy"),
    pytest.param("ln = line.new(0, close, 1, close)\nline.delete(id = ln)\n"
                 "observed = na(line.get_y1(ln)) ? 1 : 0\n", "1", id="delete"),
    pytest.param("upper = line.new(0, close, 1, close)\nlower = line.new(0, 0.0, 1, 0.0)\n"
                 "band = linefill.new(upper, lower, color.red)\n"
                 "observed = line.get_y1(linefill.get_line1(id = band))\n", "103",
                 id="linefill"),
])
def test_a_drawing_call_takes_its_arguments_by_name(body, expected):
    assert run_emitted_tu(
        transpile(HEADER + body), DRIVER, opt="-O0", label="drawing arguments",
    ).strip() == expected


def test_a_chart_point_is_copied_by_name():
    body = ("point = chart.point.from_index(bar_index, close)\n"
            "same = chart.point.copy(id = point)\nobserved = same.price\n")
    assert run_emitted_tu(
        transpile(HEADER + body), DRIVER, opt="-O0", label="chart point copy",
    ).strip() == "103"


def test_na_reads_an_indicator_given_by_name():
    # Two bars fill the average, so the third bar has a value.
    body = "observed = na(x = ta.sma(close, 2)) ? 1 : 0\n"
    assert run_emitted_tu(
        transpile(HEADER + body), DRIVER, opt="-O0", label="na argument",
    ).strip() == "0"
