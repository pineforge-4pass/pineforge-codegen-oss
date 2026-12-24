"""A value of any type stands wherever a value may stand.

An array, a map, a matrix, a tuple out of a function and a request each had a
list of the types that they take. A map refused a color, a drawing, a point and
an enum, and an enum as its key; a matrix refused a drawing, a point, an enum
and a type with a map in it; a tuple out of a function in a request refused a
color; ``request.security_lower_tf`` refused a text and a color alone.
"""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.symbols import TypeSpec
from tests._compile import compile_cpp, run_emitted_tu
from tests._series_sma_oracle import per_bar_driver

HEADER = (
    '//@version=6\nstrategy("every type in a collection")\n'
    "enum Choice\n    first\n    second\n"
    "type Cell\n    float v = 0.0\n"
)


def _seen(script: str, closes=(2.0,), minutes: int = 1) -> list[str]:
    """``seen`` on each bar."""
    return run_emitted_tu(
        transpile(HEADER + script),
        per_bar_driver(("seen",), closes=closes, minutes=minutes),
        opt="-O0", label="every type in a collection",
    ).splitlines()


# The type, two values of it, whether ``{v}`` is the second one, and what the
# four reads below give: 1 for the second value and 2 for the first.
KINDS = {
    "color": ("color", "color.red", "color.blue", "{v} == color.blue", "2121"),
    "line": ("line", "line.new(10, 1.0, 11, 1.0)", "line.new(20, 1.0, 21, 1.0)",
             "line.get_x1({v}) == 20", "2121"),
    "label": ("label", 'label.new(10, 1.0, "a")', 'label.new(20, 1.0, "b")',
              "label.get_x({v}) == 20", "2121"),
    "box": ("box", "box.new(10, 2.0, 11, 1.0)", "box.new(20, 2.0, 21, 1.0)",
            "box.get_left({v}) == 20", "2121"),
    # Two lines have one linefill, so the second one needs a line of its own.
    "linefill": ("linefill", "linefill.new(line10, line20, color.red)",
                 "linefill.new(line20, line.new(30, 1.0, 31, 1.0), color.red)",
                 "line.get_x1(linefill.get_line1({v})) == 20", "2121"),
    "chart.point": ("chart.point", "chart.point.from_index(10, 1.0)",
                    "chart.point.from_index(20, 2.0)", "{v}.price == 2.0", "2121"),
    # Nothing can be read out of a polyline: none of the four is missing.
    "polyline": ("polyline", "polyline.new(points)", "polyline.new(points)",
                 "na({v})", "2222"),
    "enum": ("Choice", "Choice.first", "Choice.second", "{v} == Choice.second", "2121"),
}


@pytest.mark.parametrize("kind", KINDS)
def test_a_map_and_a_matrix_hold_every_type(kind):
    name, first, second, question, shown = KINDS[kind]
    script = f"""line10 = line.new(10, 1.0, 11, 1.0)
line20 = line.new(20, 1.0, 21, 1.0)
points = array.new<chart.point>()
points.push(chart.point.from_index(10, 1.0))
points.push(chart.point.from_index(11, 2.0))
held = map.new<string, {name}>()
held.put("a", {first})
held.put("b", {second})
grid = matrix.new<{name}>(1, 2, {first})
grid.set(0, 1, {second})
one = held.get("a")
two = held.get("b")
three = grid.get(0, 0)
four = grid.get(0, 1)
seen = 0
"""
    for value in ("one", "two", "three", "four"):
        script += f"seen := seen * 10 + ({question.format(v=value)} ? 1 : 2)\n"
    assert _seen(script) == [shown]


def test_a_map_and_a_matrix_of_tables_keep_their_size():
    # Two keys in the map, three columns in the matrix.
    assert _seen("""panels = map.new<string, table>()
panels.put("a", table.new(position.top_left, 1, 1))
panels.put("b", table.new(position.top_right, 1, 1))
grid = matrix.new<table>(1, 3)
seen = panels.size() * 10 + grid.columns()
""") == ["23"]


def test_an_enum_is_a_key_of_a_map():
    # The loop adds 1.5 and ten times 2.5; 100 more for the keys themselves.
    assert _seen("""weights = map.new<Choice, float>()
weights.put(Choice.first, 1.5)
weights.put(Choice.second, 2.5)
total = 0.0
for [key, value] in weights
    total += key == Choice.second ? value * 10 : value
names = weights.keys()
seen = names.get(1) == Choice.second and weights.contains(Choice.first) ? total + 100 : 0.0
""") == ["126.5"]


@pytest.mark.parametrize("name, value, missing", [
    pytest.param("string", '"a"', "na", id="text"),
    pytest.param("color", "color.red", "na", id="color"),
    pytest.param("Cell", "Cell.new(1.0)", "na", id="own-type"),
    pytest.param("Choice", "Choice.second", "na", id="enum"),
    pytest.param("Choice", "Choice.second", "unset", id="variable-of-an-enum"),
])
def test_a_missing_value_is_missing_in_every_collection(name, value, missing):
    # One digit each: a key that is not there, the map, the matrix, the array.
    assert _seen(f"""Choice unset = na
held = map.new<string, {name}>()
held.put("k", {missing})
grid = matrix.new<{name}>(1, 1, {value})
grid.set(0, 0, {missing})
row = array.new<{name}>(1, {value})
row.set(0, {missing})
seen = na(held.get("gone")) ? 1000 : 0
seen += na(held.get("k")) ? 100 : 0
seen += na(grid.get(0, 0)) ? 10 : 0
seen += na(row.get(0)) ? 1 : 0
""") == ["1111"]


def test_a_matrix_holds_objects_with_a_map():
    # Each of two bars adds 3 to the count in the one object of the matrix.
    assert _seen("""type Holder
    map<string, int> counts
var holders = matrix.new<Holder>(1, 1, Holder.new(map.new<string, int>()))
kept = holders.get(0, 0)
kept.counts.put("n", nz(kept.counts.get("n")) + 3)
seen = kept.counts.get("n")
""", closes=(2.0, 3.0)) == ["3", "6"]


DRESSED = """dressed() =>
    [close, close > 5 ? color.red : color.blue, close > 5 ? color.new(color.green, 50) : na]
"""
# 1 for blue, 2 for red and 9 for a missing color.
TONE = "{v} == color.blue ? 1 : {v} == color.red ? 2 : na({v}) ? 9 : 0"
SHADE = "na(shade) ? 1 : shade == color.new(color.green, 50) ? 2 : 0"


def test_a_request_gives_the_colors_of_a_function():
    """Hourly bars, read at noon, when the chart has the day before. The days
    close at 4 and 9; at noon of the first there is no day yet."""
    seen = _seen(DRESSED + f"""ask() =>
    [p, c, s] = request.security(syminfo.tickerid, "D", dressed())
    {TONE.format(v="c")}
[price, tone, shade] = request.security(syminfo.tickerid, "D", dressed())
alone = request.security(syminfo.tickerid, "D", close > 5 ? color.red : color.blue)
seen = ({TONE.format(v="tone")}) * 1000 + ({SHADE}) * 100
seen += ask() * 10 + ({TONE.format(v="alone")})
""", closes=(4,) * 47 + (9,) + (4,) * 13, minutes=60)
    assert [seen[noon] for noon in (12, 36, 60)] == ["9199", "1111", "2222"]


ASKED = f"[price, tone, shade] = dressed()\n@({TONE.format(v='tone')}) * 10 + ({SHADE})\n"


@pytest.mark.parametrize("script", [
    pytest.param(ASKED.replace("@", "seen = "), id="script"),
    pytest.param("ask() =>\n    " + ASKED.replace("@", "    ") + "seen = ask()\n", id="function"),
])
def test_a_color_in_a_tuple_is_a_color(script):
    # The first bar closes at 9 and has both colors, the second at 4 has blue.
    assert _seen(DRESSED + script, closes=(9.0, 4.0)) == ["22", "11"]


@pytest.mark.parametrize("payload, element", [
    pytest.param('close > open ? "up" : na', "string", id="text"),
    pytest.param("close > open ? color.green : na", "color", id="color"),
    pytest.param("color.new(color.green, 50)", "color", id="made-color"),
])
def test_a_lower_timeframe_gives_one_value_of_any_type(payload, element):
    source = HEADER + f"""found = request.security_lower_tf(syminfo.tickerid, "1", {payload})
{element} newest = found.size() > 0 ? found.last() : na
plot(na(newest) ? 0 : 1)
"""
    context = Analyzer(Parser(Lexer(source).tokenize(), source=source).parse()).analyze()
    assert context.collection_types["found"] == TypeSpec.array(TypeSpec.primitive(element))
    compile_cpp(transpile(source, check_support=True), label="lower timeframe, one value")
