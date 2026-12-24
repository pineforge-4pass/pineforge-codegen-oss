"""What the C++ leaves out or holds as zero is named at its place, and the script runs on.

Where a refusal of TradingView is recorded, the script is refused. The mark ``^`` stands in front of
each value or word that a message points at.
"""

import pytest

from pineforge_codegen import symbols, transpile, transpile_full
from pineforge_codegen.codegen.value_types import VALUE_TYPES
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu
from tests.test_joined_elements import _refused


HEAD = '//@version=6\nstrategy("Silent values")\n'
PLOTS = "p = plot(close)\nq = plot(open)\nlevel = hline(100)\n"
HELD = "type Held\n    float price\n    int size = 1\n"
CODES = {"PF-W2016", "PF-W2017", "PF-W2018", "PF-W2019"}


def _warnings(source: str, **options) -> list[tuple]:
    """Each warning of the four codes: its code, its message and its place."""
    return [(found.code, found.message, found.location.file, found.location.line,
             found.location.col)
            for found in transpile_full(source, **options)["diagnostics"] if found.code in CODES]


def _expected(marked: str, code: str, *messages: str) -> tuple[str, list[tuple]]:
    """The script without its marks, and a warning for each of them."""
    *marks, rest = marked.split("^")
    before, places = "", []
    for part in marks:
        before += part
        lines = before.split("\n")
        places.append((len(lines), len(lines[-1]) + 1))
    assert len(places) == len(messages)
    return before + rest, [(code, message, "<input>", line, column)
                           for message, (line, column) in zip(messages, places)]


def _values(source: str, *members: str, **options) -> set[tuple]:
    """The values of the script's variables, those of every bar."""
    output = run_emitted_tu(transpile(source, **options), oracle.per_bar_driver(members),
                            opt="-O0", label="silent values")
    return set(oracle.per_bar_rows(output, len(members)))


def _no_number(name: str, function: str = "plot") -> str:
    return f"'{name}' counts as 0 here, because {function}() gives no number."


# Recorded on TradingView for two variables, for ``na(p)`` and for a float that starts with
# ``plot(close)``.
@pytest.mark.parametrize("lines, code, message", [
    pytest.param("same = ^p == q", "PF-E2066", "Operator '==' cannot combine plot and plot.",
                 id="two-plots"),
    pytest.param("kept = p\nsame = ^kept == q", "PF-E2066",
                 "Operator '==' cannot combine plot and plot.", id="a-second-name"),
    pytest.param("missing = na(^p)", "PF-E2095",
                 "Cannot call 'na' with an argument of type plot for float parameter 'x'.",
                 id="na"),
    pytest.param("^float x = plot(close)", "PF-E2107",
                 'Cannot assign a value of the "plot" type to the "x" variable. The variable is '
                 'declared with the "float" type. Use a value such as 1.5.', id="in-a-float"),
])
def test_a_plot_is_refused_where_tradingview_refuses_it(lines, code, message):
    assert _refused(lines, HEAD + PLOTS) == (code, message)


@pytest.mark.parametrize("lines, messages", [
    # expectation corrected: == -> !=, and the first value of a float -> a later one, because
    # TradingView refuses these (CE10123, CE10173), above.
    pytest.param("other = ^p != ^q\n", [_no_number("p"), _no_number("q")], id="two-plots"),
    pytest.param("float x = 1.0\nx := ^p\n", [_no_number("p")], id="later-in-a-float"),
    pytest.param("leftAlone() =>\n    ^p == ^q\n", [_no_number("p"), _no_number("q")],
                 id="in-a-function-that-nothing-calls"),
    pytest.param("other = hline(50)\nsame = ^level == ^other\n",
                 [_no_number("level", "hline"), _no_number("other", "hline")],
                 id="two-lines-of-hline"),
    pytest.param("x = ^p + 1\n", [_no_number("p")], id="a-sum"),
    pytest.param("x = -^p\n", [_no_number("p")], id="a-sign"),
    pytest.param("x = close > ^level\n", [_no_number("level", "hline")], id="a-line-of-hline"),
    pytest.param("x = ^plot(close) + 1\n", [_no_number("plot()")], id="without-a-name"),
    pytest.param("kept = p\nx = ^kept * 2\n", [_no_number("kept")], id="a-second-name"),
    pytest.param("f(v) => ^v + 1\nx = f(p)\n", [_no_number("v")], id="in-a-function"),
    pytest.param("f(float v) => v + 1\nx = f(^p)\n", [_no_number("p")], id="for-a-float"),
    pytest.param("x = 1.0\nx += ^p\n", [_no_number("p")], id="added-later"),
    pytest.param("x = math.max(^p, 1)\n", [_no_number("p")], id="in-math"),
    pytest.param("x = ta.sma(^p, 3)\n", [_no_number("p")], id="in-an-indicator"),
    pytest.param("x = close > open ? ^p : 1.0\n", [_no_number("p")], id="beside-a-number"),
])
def test_a_plot_that_is_read_as_a_number_is_named(lines, messages):
    source, expected = _expected(HEAD + PLOTS + lines, "PF-W2016", *messages)
    assert _warnings(source) == expected


@pytest.mark.parametrize("lines", [
    pytest.param(PLOTS + "fill(p, q)\n", id="fill"),
    pytest.param(PLOTS + "kept = p\nfill(kept, q, color.new(color.red, close > open ? 50 : 90))\n",
                 id="fill-by-a-second-name"),
    # expectation corrected: na(p) stands in a function that nothing calls, because TradingView
    # refuses it elsewhere (CE10123), above.
    pytest.param(PLOTS + "leftAlone() => na(p)\n", id="na-in-a-function-that-nothing-calls"),
    pytest.param(PLOTS + "f(p) => p + 1\nx = f(2)\n", id="a-parameter-of-that-name"),
    pytest.param(PLOTS + "if close > open\n    p = 1.0\n    log.info(str.tostring(p + 1))\n",
                 id="a-variable-of-a-block"),
    pytest.param("plot(a, b) => a + b\nx = plot(1, 2) + 1\n", id="a-function-of-the-script"),
])
def test_a_plot_that_is_drawn_gets_no_warning(lines):
    assert _warnings(HEAD + lines) == []


@pytest.mark.parametrize("call, messages", [
    pytest.param("Held.new(1, 2, ^3, ^4)", [
        "Held.new: too many positional arguments (expected 2, got 4). This value is not used."] * 2,
        id="behind-the-last-field"),
    pytest.param("Held.new(1, amount = ^2)", [
        "Held.new: unknown keyword argument 'amount'. This value is not used."],
        id="no-such-field"),
    pytest.param("Held.new(^1, price = 2)", [
        "Held.new: argument 'price' passed both positionally and by keyword. "
        "This value is not used."], id="one-field-twice"),
])
def test_a_value_that_no_field_takes_is_named_in_a_function_that_nothing_calls(call, messages):
    # expectation corrected: a warning -> a refusal where the script reaches the call, as recorded
    # on TradingView (CE10115); tests/test_own_call_arguments.py has the refusals.
    source, expected = _expected(
        HEAD + HELD + f"leftAlone() =>\n    held = {call}\n    held.price\n", "PF-W2017", *messages)
    assert _warnings(source) == expected


@pytest.mark.parametrize("call", ["Held.new()", "Held.new(1)", "Held.new(size = 2, price = 1)"])
def test_a_constructor_can_leave_fields_out(call):
    assert _warnings(HEAD + HELD + f"held = {call}\n") == []


@pytest.mark.parametrize("lines", [
    pytest.param("^foo x = 1.0\n", id="a-variable"),
    # expectation corrected: array<foo> -> foo[], because TradingView refuses array<foo> (CE10149,
    # tests/test_undeclared_types.py). The older spelling of the type is not recorded.
    pytest.param("count(^foo[] xs) => xs.size()\nn = count(array.new<float>(2, 1.0))\n",
                 id="a-parameter"),
    pytest.param("type Kept\n    ^foo[] xs\nkept = Kept.new(array.new<float>(2, 1.0))\n",
                 id="a-field"),
    # No value is checked by the word, neither one that goes into the list nor another list.
    pytest.param("count(^foo[] xs) =>\n    xs.push(2.0)\n    xs.concat(array.from(3.0))\n"
                 "    xs.size()\nn = count(array.new<float>(2, 1.0))\n",
                 id="what-goes-into-a-list"),
])
def test_a_type_that_nobody_declares_is_named(lines):
    source, expected = _expected(
        HEAD + lines, "PF-W2018",
        "Neither Pine nor the script has a type 'foo'. A variable or a parameter takes the type "
        "of its value instead, and a field or an element is a number.")
    assert _warnings(source) == expected


def test_a_type_of_the_script_or_of_a_library_gets_no_warning():
    source = HEAD + (
        "import example/Shapes/1 as shapes\n"
        "type Kept\n    float n\nenum Side\n    up\n    down\n"
        "Kept kept = Kept.new(1)\nSide side = Side.up\nshapes.Frame frame = shapes.make()\n")
    libraries = {"example/Shapes/1": (
        '//@version=6\nlibrary("Shapes")\n'
        "export type Frame\n    float n = 1.0\nexport make() => Frame.new()\n")}
    assert _warnings(source, libraries=libraries) == []


def test_a_type_can_be_declared_below_its_use():
    program = Parser(Lexer(HEAD + (
        "count(array<Kept> xs, Side side) => xs.size()\n"
        "type Kept\n    float n\nenum Side\n    up\n    down\n")).tokenize()).parse()
    assert symbols.UNDECLARED_TYPES not in (program.annotations or {})


def test_an_enum_below_its_use_is_a_type_that_values_are_checked_by():
    assert _refused("count(array<Side> xs) => xs.size()\nn = count(^array.new<float>(2, 1.0))\n"
                    "enum Side\n    up\n    down", HEAD) == (
        "PF-E2095",
        "Cannot call 'count' with an argument of type array<float> for array<Side> parameter 'xs'.")


def test_every_type_of_a_value_can_be_written():
    assert VALUE_TYPES.keys() <= symbols.TYPE_WORDS


COLORS = "import local/Colors/1 as colors\n"


def _library(color: str) -> dict[str, str]:
    return {"local/Colors/1":
            f'//@version=5\nlibrary("Colors")\nexport tint() => {color}\n'}


@pytest.mark.parametrize("color, named", [
    ("#abc", "#abc"), ("color.new(color.red)", "color.new()")])
def test_a_color_without_its_parts_is_named_where_a_part_is_read(color, named):
    reads = HEAD + COLORS + (
        "float redPart = color.r(colors.tint())\nfloat clearPart = color.t(colors.tint())\n")
    # "export tint() => " is seventeen columns wide.
    assert _warnings(reads, libraries=_library(color)) == [(
        "PF-W2019",
        f"PineForge cannot read the color '{named}'. color.r(), color.g() and color.b() give 0 "
        "for it, and color.t() gives 100.", "local/Colors/1", 3, 18)]
    draws = HEAD + COLORS + "plot(close, color = colors.tint())\n"
    assert _warnings(draws, libraries=_library(color)) == []
    # What PineForge holds; it is not measured on TradingView.
    assert _values(reads, "redPart", "clearPart", libraries=_library(color)) == {(0, 100)}


def test_a_color_that_is_written_in_full_gets_no_warning():
    source = HEAD + COLORS + "redPart = color.r(colors.tint())\n"
    assert _warnings(source, libraries=_library("#aabbcc")) == []


def test_the_script_gets_what_the_warnings_say():
    # What PineForge holds; none of it is measured on TradingView.
    # expectation corrected: Held.new(7, 2, 3) is out, and p == q -> p >= q, because TradingView
    # refuses these (CE10115, CE10123).
    source = HEAD + PLOTS + (
        "float oneMore = p + 1\nint noLess = p >= q ? 1 : 0\n"
        "foo written = 2.5\nfloat doubled = written * 2\n")
    assert _values(source, "oneMore", "noLess", "doubled") == {(1, 1, 5)}
