"""The parts of ``color.rgb`` where the call runs on the bars.

Recorded on TradingView, read back with color.r, color.g, color.b and color.t. The
fraction is cut in every part. Outside 0 to 255 a color of constants takes the nearer end,
also as the default of a color input (``tests/test_input_color_manifest.py``) and where a
function makes it of constants. With a part from the bars or an input TradingView lays red,
green, blue and the opacity one behind the other, eight bits for each, and cuts none of
them. So each keeps its last eight bits, and what a part has beyond them is set in the
parts behind it, too: with a green of -1 blue is 255 and the color opaque.
"""

from __future__ import annotations

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu

HEADER = """//@version=6
strategy("Parts of a color")
float unit = close > 0 ? 1.0 : 2.0
int three = bar_index < 0 ? 1 : 3
float none = unit > 5 ? 1.0 : na
wide = 300
below = -1
const float split = 256.5
setting = input.int(300)
changing = 300
if bar_index < 0
    changing := 1
made(int r, int g, float b) => color.rgb(r, g, b)
twice(int x) => x * 2
shade = color.black
if bar_index >= 0
    red = 300
    green = -1
    shade := color.rgb(red, green, 256.5)
"""

# What color.r, color.g, color.b and color.t read from each color.
COLORS = {
    # Numbers that the script writes.
    "color.rgb(-1, 256, 300)": (0, 255, 255, 0),
    "color.rgb(255.9, -0.5, 256.5)": (255, 0, 255, 0),
    "color.rgb(1000, 128.5, 0.99)": (255, 128, 0, 0),
    # Names that hold one, what is worked out of them, and a function that takes them.
    "color.rgb(wide, below, split)": (255, 0, 255, 0),
    "color.rgb(100 * 3, 1 - 2, 256 + 0.5)": (255, 0, 255, 0),
    "shade": (255, 0, 255, 0),
    "made(300, -1, 256.5)": (255, 0, 255, 0),
    # expectation corrected: a blue of 0 -> 255 behind a green of -1, because TradingView
    # doesn't cut a part that it puts together on the bars (recorded).
    "color.rgb(setting, -1, 256.5)": (44, 255, 255, 0),
    "color.rgb(300 * unit, -1, 256.5)": (44, 255, 255, 0),
    "color.rgb(300, -1, 256.5, 50 * unit)": (44, 255, 255, 0),
    "color.rgb(changing, below, split)": (44, 255, 255, 0),
    # Numbers that it works out, one of them at a time outside 0 to 255.
    "color.rgb(0.99 * unit, 128.5 * unit, 255.9 * unit)": (0, 128, 255, 0),
    "color.rgb(7, 256.5 * unit, 9)": (7, 0, 9, 0),
    "color.rgb(7, 9, 300 * unit)": (7, 9, 44, 0),
    "color.rgb(7, 9, -300 * unit)": (7, 9, 212, 0),
    "color.rgb(-0.5 * unit, 7, 9)": (0, 7, 9, 0),
    # A missing part is 0.
    "color.rgb(7, none, 9)": (7, 0, 9, 0),
    # By the same two rules, not recorded.
    "color.rgb(twice(150), 7, 9)": (255, 7, 9, 0),
    "made(setting, 8, 9)": (44, 9, 9, 0),
    "color.rgb(300 * unit, 8, 9, 50)": (44, 9, 9, 50),
    "color.rgb(7, 8, 512 * unit, 50)": (7, 8, 0, 49),
    "color.rgb(10000000000.0 * unit, 7, 9)": (0, 231, 11, 0),
    "color.rgb(100 * three, -three, 85 * three)": (44, 253, 255, 0),
    "color.rgb(300, 7.9, -300, 50)": (255, 7, 0, 50),
}


def test_a_constant_part_takes_the_nearer_end_and_one_from_the_bars_goes_on_behind():
    source = HEADER + "".join(
        f"c{n} = {color}\n" + "".join(f"{part}{n} = color.{part}(c{n})\n" for part in "rgbt")
        for n, color in enumerate(COLORS))
    members = [f"{part}{n}" for n in range(len(COLORS)) for part in "rgbt"]
    output = run_emitted_tu(
        transpile(source), oracle.per_bar_driver(members), opt="-O0", label="parts of a color")
    parts = iter(oracle.per_bar_rows(output, len(members))[-1])
    assert dict(zip(COLORS, zip(parts, parts, parts, parts))) == COLORS
