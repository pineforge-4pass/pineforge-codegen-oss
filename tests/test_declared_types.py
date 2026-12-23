"""A value is held against the type that a script declares for its place.

``RECORDED`` holds what TradingView refuses, each pair recorded there, and is
the whole table that the converter goes by. ``TAKEN`` holds what TradingView
takes. A pair that no recording answers is taken as in version 1.16.0
(``NOT_RECORDED``), unless no C++ can hold the value (``WITHOUT_CPP``). A value
whose type is not known where it stands is left alone.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer.operators import REFUSED_VALUES
from pineforge_codegen.errors import CompileError, Level, Phase
from tests._compile import compile_cpp


HEADER = '//@version=6\nstrategy("Declared types")\n'

VALUES = {
    "int": "1", "float": "1.5", "bool": "true", "string": '"a"', "color": "color.red",
}

# How a script writes each place of the table: the lines up to the value, those
# behind it, and the name that a refusal gives the place. {0} is the declared
# type, {1} a value that has it.
FORMS = {
    "first value": ("first value", "{0} x = ", "\n", "x"),
    "later value": ("later value", "{0} x = {1}\nx := ", "\n", "x"),
    "field": ("field", "type Slots\n    {0} n\nx = Slots.new()\nx.n := ", "\n", "n"),
    "new": ("new", "type Slots\n    {0} n\nx = Slots.new(", ")\n", "Slots.new"),
    "new, by name": ("new", "type Slots\n    {0} n\nx = Slots.new(n = ", ")\n", "Slots.new"),
    # A field of an enum in front of it does not shift its place.
    "new, behind an enum": (
        "new", "enum Side\n    buy\ntype Slots\n    Side side\n    {0} n\n"
        "x = Slots.new(Side.buy, ", ")\n", "Slots.new"),
    "parameter": ("parameter", "f({0} n) => 1\nx = f(", ")\n", "f"),
    "parameter, by name": ("parameter", "f({0} n) => 1\nx = f(n = ", ")\n", "f"),
    "parameter of a method": (
        "parameter", "type Own\n    int k\nmethod f(Own self, {0} n) => self.k\nown = Own.new()\n"
        "x = own.f(", ")\n", "f"),
}

# The place, the type declared there, the type of the value, the value, and what
# TradingView calls the refusal.
RECORDED = [
    ("first value", "int", "float", "close", "CE10173"),
    ("first value", "float", "string", '"1"', "CE10173"),
    ("first value", "bool", "int", "math.round(close)", "CE10173"),
    ("first value", "bool", "float", "ta.sma(close, 2)", "CE10173"),
    ("later value", "int", "float", "close", "CE10173"),
    ("later value", "bool", "float", "close", "CE10083"),
    ("field", "float", "bool", "close > open", "CE10173"),
    ("field", "bool", "float", "close", "CE10083"),
    ("new", "float", "bool", "close > open", "CE10123"),
    ("new", "bool", "int", "1", "CE10123"),
    ("new", "bool", "float", "close", "CE10123"),
    ("parameter", "int", "float", "close", "CE10123"),
    ("parameter", "bool", "int", "1", "CE10123"),
    ("parameter", "bool", "float", "close", "CE10123"),
]

# A value of the declared type, made from x.
CONVERTED = {
    ("int", "float"): "int(x)", ("float", "string"): 'str.tonumber("1")',
    ("float", "bool"): "x ? 1 : 0", ("bool", "int"): "x != 0", ("bool", "float"): "x != 0",
}


def _around(form: str, declared: str) -> tuple[str, str]:
    _place, head, tail, _name = FORMS[form]
    return HEADER + head.format(declared, VALUES[declared]), tail


def _refusal(source: str):
    with pytest.raises(CompileError) as caught:
        transpile(source)
    (diagnostic,) = caught.value.diagnostics
    assert (diagnostic.level, diagnostic.phase) == (Level.ERROR, Phase.ANALYZER)
    return diagnostic


def _words(form: str, declared: str, given: str, value: str) -> tuple[str, str]:
    """The code of a refusal and its text."""
    place, _head, _tail, name = FORMS[form]
    if place not in ("new", "parameter"):
        # A value that stands in the script itself is a literal one.
        actual = f"literal {given}" if value.startswith('"') else given
        return "PF-E2107", (
            f'Cannot assign a value of the "{actual}" type to the "{name}" variable. '
            f'The variable is declared with the "{declared}" type. '
            f'Use a value such as {CONVERTED[declared, given]}.')
    if place == "parameter" and declared == "int":
        called = "Own.f" if form == "parameter of a method" else name
        return "PF-E2073", f"Cannot call '{called}' with a float argument for int parameter 'n'."
    return "PF-E2095", (
        f"Cannot call '{name}' with an argument of type {given} for {declared} parameter 'n'.")


@pytest.mark.parametrize("form, declared, given, value", [
    pytest.param(form, declared, given, value, id=f"{form}: {given} for {declared}")
    for form, (place, *_) in FORMS.items()
    for recorded_at, declared, given, value, _code in RECORDED if recorded_at == place
])
def test_what_tradingview_refuses_is_refused_where_it_stands(form, declared, given, value) -> None:
    head, tail = _around(form, declared)
    diagnostic = _refusal(head + value + tail)
    assert (diagnostic.code, diagnostic.message) == _words(form, declared, given, value)
    # A variable's or a field's at the start of its line, an argument's at the argument.
    column = 1 if diagnostic.code == "PF-E2107" else len(head) - head.rfind("\n")
    assert (diagnostic.location.line, diagnostic.location.col) == (head.count("\n") + 1, column)


def test_nothing_is_refused_without_a_recording() -> None:
    assert sorted((place, declared, given) for place, declared, given, _, _ in RECORDED) == sorted(
        (place, declared, given)
        for (place, declared), refused in REFUSED_VALUES.items() for given in refused)


# Recorded: an int is taken for a float, na for each type but bool, and the
# quotient of two ints for an int, which then holds 2.5. So are math.abs() of
# such a quotient and math.max() of an int and na.
TAKEN = [
    *((form, declared, VALUES[declared]) for form in FORMS for declared in VALUES),
    *((form, "float", "1") for form in FORMS),
    *((form, "int", "5 / 2") for form in FORMS),
    *((form, declared, "na") for form in FORMS for declared in VALUES if declared != "bool"),
    ("parameter", "int", "math.abs(7 / 2)"),
    ("parameter", "int", "math.max(7, na)"),
]

# No recording answers these.
NOT_RECORDED = [
    ("first value", "float", "close > open"),
    ("first value", "int", "color.red"),
    ("first value", "color", "1"),
    ("first value", "string", "1"),
    ("later value", "bool", "1"),
    ("later value", "string", "close > open"),
    ("field", "bool", "1"),
    ("field", "int", "1.5"),
    ("field", "string", "1"),
    ("new", "int", "1.5"),
    ("parameter", "float", "close > open"),
    ("parameter", "int", "true"),
]


@pytest.mark.parametrize("form, declared, value", TAKEN + NOT_RECORDED)
def test_every_other_value_is_taken(form, declared, value) -> None:
    head, tail = _around(form, declared)
    assert transpile(head + value + tail)


@pytest.mark.parametrize("body", [
    pytest.param("f(bool n = 1) => n\nx = f()\n", id="default_of_a_parameter"),
    pytest.param("type Slots\n    bool n = 1\nx = Slots.new()\n", id="default_of_a_field"),
    pytest.param("type Slots\n    int n = 1.5\nx = Slots.new()\n", id="decimal_for_an_int_field"),
    pytest.param("x = if close > open\n    true\nelse\n    1\n", id="bool_and_int_in_an_if"),
    pytest.param("x = false\nx := if close > open\n    true\nelse\n    close\n",
                 id="bool_and_float_in_a_later_if"),
])
def test_a_default_and_a_choice_are_taken_as_before(body) -> None:
    transpile(HEADER + body)


def test_what_no_recording_answers_still_compiles() -> None:
    compile_cpp(transpile(HEADER + (
        "half(float n) => n / 2\n"
        "float up = close > open\n"
        "int rising = close > open\n"
        "color shade = 1\n"
        "string text = 1\n"
        "bool flag = false\n"
        "flag := 1\n"
        "plot(up + rising + half(close > open) + str.length(text) + (flag ? 1 : 0),"
        " color = shade)\n"
    )), label="values that no recording answers")


@pytest.mark.parametrize("body, line, code, given, declared", [
    pytest.param('int x = "1"\n', 3, "PF-E2107", "literal string", "int", id="text_for_an_int"),
    pytest.param('bool x = "true"\n', 3, "PF-E2107", "literal string", "bool",
                 id="text_for_a_bool"),
    pytest.param('color x = "red"\n', 3, "PF-E2107", "literal string", "color",
                 id="text_for_a_color"),
    pytest.param('float x = 1.5\nx := "1"\n', 4, "PF-E2107", "literal string", "float",
                 id="text_for_a_float_later"),
    pytest.param("f() =>\n    string x = 1\n    x\nplot(str.length(f()))\n", 4, "PF-E2107",
                 "literal int", "string", id="number_for_a_text_in_a_function"),
    pytest.param("if close > open\n    string x = close\n    y = str.length(x)\n", 4, "PF-E2107",
                 "float", "string", id="number_for_a_text_in_a_block"),
    pytest.param("f(string n) => n\nx = f(1)\n", 4, "PF-E2095", "int", "string",
                 id="number_for_a_text_parameter"),
    pytest.param("type Slots\n    string n\nx = Slots.new(true)\n", 5, "PF-E2095", "bool",
                 "string", id="bool_for_a_text_field"),
    pytest.param("f(string n = 1) => n\nx = f()\n", 3, "PF-E2093", "int", "string",
                 id="number_as_a_text_default"),
    pytest.param("type Slots\n    string n = 1\nx = Slots.new()\n", 4, "PF-E2093", "int",
                 "string", id="number_as_a_text_fields_default"),
    pytest.param("float x = array.from(1.0)\n", 3, "PF-E2107", "array<float>", "float",
                 id="list_for_a_number"),
])
def test_what_no_cpp_can_hold_is_refused(body, line, code, given, declared) -> None:
    diagnostic = _refusal(HEADER + body)
    assert (diagnostic.code, diagnostic.location.line) == (code, line)
    assert {given, declared} <= set(diagnostic.args.values())


def test_a_function_is_checked_with_the_types_of_a_call() -> None:
    diagnostic = _refusal(
        HEADER + "f(v) =>\n    string x = v\n    str.length(x)\nplot(f(close))\n")
    assert diagnostic.args == {
        "actual": "float", "name": "x", "declared": "string", "example": "str.tostring(x)"}
    # The second line of the function, behind its indentation.
    assert (diagnostic.location.line, diagnostic.location.col) == (4, 5)


@pytest.mark.parametrize("body, given, declared, example", [
    # What has no conversion gets a value of the declared type.
    pytest.param("float x = label.new(bar_index, close)\n", "label", "float", "1.5",
                 id="a_drawing_for_a_number"),
    pytest.param("line x = close\n", "float", "line", "na", id="a_number_for_a_drawing"),
])
def test_the_refusal_proposes_a_value_that_fits(body, given, declared, example) -> None:
    assert _refusal(HEADER + body).args == {
        "actual": given, "name": "x", "declared": declared, "example": example}


@pytest.mark.parametrize("body", [
    pytest.param(
        "seen = 0.0\n"
        "if close > open\n"
        '    own = "a"\n'
        "    seen := str.length(own)\n"
        "else\n"
        "    own = 1.5\n"
        "    float x = own\n"
        "    seen := x\n"
        "plot(seen)\n",
        id="one_name_in_two_blocks"),
    # Behind the blocks the name is the function's own number again.
    pytest.param(
        "f(v) =>\n"
        "    own = v\n"
        "    seen = 0.0\n"
        "    if close > open\n"
        '        string own = "a"\n'
        "        seen := str.length(own)\n"
        "    else\n"
        '        string own = "bc"\n'
        "        seen := str.length(own)\n"
        "    own + seen\n"
        "plot(f(close))\n",
        id="a_name_hidden_in_every_arm"),
    pytest.param(
        "type Holder\n"
        "    float v\n"
        "same(v) => v\n"
        "held = same(Holder.new(1.5))\n"
        "float x = same(2.5)\n"
        "plot(held.v + x)\n",
        id="another_call_gives_an_object"),
    # The script's own method counts, not array.avg().
    pytest.param(
        "method avg(float self) => self > 0 ? 1 : 2\nint x = close.avg()\nplot(x)\n",
        id="a_method_named_like_a_built_in_one"),
    # The quotient of two ints is an int, also for the function that is given it.
    pytest.param(
        "frame(v) => timeframe.from_seconds(v)\nplot(str.length(frame(120 / 2)))\n",
        id="a_quotient_handed_on"),
    # So is each number of a list of ints, also where we keep it as a decimal.
    pytest.param(
        "f(n) =>\n    sizes = array.from(n, 3)\n    int x = sizes.get(0)\n    x\n"
        "plot(f(10))\n",
        id="a_list_of_a_functions_arguments"),
    pytest.param(
        "f(sizes) =>\n    int x = sizes.get(0)\n    x\nplot(f(array.from(5 / 2, 3)))\n",
        id="a_list_of_quotients_handed_on"),
    # Recorded: the determinant of a matrix of ints is an int, its inverse is
    # a matrix of ints, abs() of a list of ints is one, too, and percentrank()
    # of one gives an int.
    pytest.param(
        "counts = matrix.new<int>(1, 1, 2)\n"
        "back = matrix.inv(counts)\n"
        "sizes = array.from(-1, 2)\n"
        "whole = sizes.abs()\n"
        "int x = matrix.det(counts) + back.get(0, 0) + whole.get(0)\n"
        "x := sizes.percentrank(0)\n"
        "plot(x)\n",
        id="what_a_matrix_and_a_list_of_ints_give"),
    # n is what one() gives, here a float: the int written to it is no proof.
    pytest.param(
        "one(v) => v\nf(v) =>\n    n = one(v)\n    n := 1\n    n := 1.5\n    n\n"
        "plot(f(close))\n",
        id="an_int_written_to_an_open_type"),
    # The na belongs to the table, not to the bool behind it.
    pytest.param(
        "type Panel\n    table grid\n    bool shown\n"
        "panel = Panel.new(na, true)\nplot(panel.shown ? 1 : 0)\n",
        id="a_table_before_a_bool"),
    # Recorded: this number of the symbol is an int. We keep it as a decimal,
    # and still it is no float step of a counter that starts at an int.
    pytest.param(
        "n = 0\nfor i = 0 to 10 by syminfo.minmove\n    n := i\nplot(n)\n",
        id="an_int_of_the_symbol_as_a_step"),
])
def test_a_type_is_read_where_the_value_stands(body) -> None:
    assert transpile(HEADER + body)


@pytest.mark.parametrize("value, value_type", [
    # The types that TradingView names for these values, recorded.
    ("nz(bar_index, 0.5)", "float"),
    ("syminfo.minmove", "int"),
    ("syminfo.target_price_estimates", "float"),
])
def test_the_refusal_names_the_type_of_the_value(value, value_type) -> None:
    assert _refusal(HEADER + f"bool x = {value}\n").args["actual"] == value_type


def test_a_version_5_library_keeps_its_casts() -> None:
    # Version 5 casts a number to a bool by itself.
    library = (
        '//@version=5\nlibrary("Casts")\n'
        "export on(float v) =>\n    bool x = v\n    x ? 1 : 2\n"
    )
    assert transpile(
        HEADER + "import local/Casts/1 as casts\nplot(casts.on(close))\n",
        libraries={"local/Casts/1": library},
    )
