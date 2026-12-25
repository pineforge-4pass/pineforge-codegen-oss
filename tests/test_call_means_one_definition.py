"""A call means the definition above it that its arguments fit closest.

One rule (``function_overloads``) tells the definitions of a name apart, for the
script's functions, for methods and for what a script imports from a library.
Definitions of any one type: ``tests/test_function_overload_resolution.py``.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from pineforge_codegen.function_overloads import bind_scalar_overloads
from tests._compile import run_emitted_tu
from tests.test_function_overload_resolution import HEADER, SHOW, _driver
from tests.test_untyped_overload_arguments import _parse


IMPORT = "import examples/Kinds/1 as kinds\n"
ACCOUNT = """type Account
    float base
"""


def _libraries(definitions: str) -> dict[str, str]:
    return {"examples/Kinds/1": '//@version=6\nlibrary("Kinds")\n' + definitions}


def _observe(body: str, fields: tuple[str, ...], libraries=None) -> str:
    return run_emitted_tu(
        transpile(HEADER + body, libraries=libraries), _driver(fields),
        opt="-O0", label="definitions of one name",
    )


@pytest.mark.parametrize("body, fields, expected", [
    # Only the definitions above a call count: 2, and then 2+1000=1002.
    pytest.param(
        "probe(float v) => v\nabove = probe(2)\n"
        "probe(int v) => v + 1000\nbelow = probe(2)\n",
        ("above", "below"), "2 1002\n", id="call-between-the-definitions"),
    # The function without a type is worked out for a float and for an array: 12.5, 12.5+10=22.5.
    pytest.param(
        SHOW + "pass(v) => show(v)\na = pass(close)\nb = pass(array.from(close, open))\n",
        ("a", "b"), "12.5 22.5\n", id="one-function-for-two-types"),
    # A parameter without a type takes the float, which the text's definition does not.
    pytest.param(
        "kind(v) => 1\nkind(string v) => 2\nfirst = kind(close)\nsecond = kind(\"ab\")\n",
        ("first", "second"), "1 2\n", id="a-parameter-without-a-type"),
    # 7+100=107 for the literal; the bar's value goes to the series definition, 0+5+900=905.
    pytest.param(
        "pick(series int n) => n + 900\npick(simple int n) => n + 100\n"
        "fixed = pick(7)\nmoving = pick(bar_index + 5)\n",
        ("fixed", "moving"), "107 905\n", id="simple-below-series"),
    # Recorded on TradingView: each is closer for one argument, so the first is meant.
    pytest.param(
        "g(simple int a, series int b) => 1\ng(series int a, simple int b) => 2\n"
        "result = g(3, 4)\n",
        ("result",), "1\n", id="each-closer-for-one-argument"),
    # Recorded on TradingView: a bare na goes to the definition for a number.
    pytest.param(
        "kind(array<float> v) => 2\nkind(float v) => 1\n"
        "first = kind(na)\nsecond = kind(array.from(close))\n",
        ("first", "second"), "1 2\n", id="na-is-a-number-first"),
    # grow(account) is account.grow(): 12.5*2=25, and 10*3=30.
    pytest.param(
        ACCOUNT + "grow(float v) => v * 2\nmethod grow(Account this) => this.base * 3\n"
        "account = Account.new(open)\nfirst = grow(close)\nsecond = grow(account)\n",
        ("first", "second"), "25 30\n", id="a-function-and-a-method"),
    # The line starts at the low, 9+1=10; the text has four characters.
    pytest.param(
        "measure(float v) => v + 1\nmeasure(string v) => str.length(v)\n"
        "trend = line.new(bar_index, low, bar_index, high)\n"
        "first = measure(line.get_y1(trend))\nsecond = measure(\"abcd\")\n",
        ("first", "second"), "10 4\n", id="a-value-read-from-a-line"),
    # The positions 0 and 1 are ints, 100+101, the elements floats, 12.5+10: 223.5.
    pytest.param(
        "pick(int n) => n + 100\npick(float n) => n\ntotal = 0.0\n"
        "for [i, v] in array.from(close, open)\n    total += pick(i) + pick(v)\n",
        ("total",), "223.5\n", id="a-loops-position"),
    # A function gives the tuple that its last line declares (TradingView's tape
    # fixtures/w2_trio_tv, tail_tuple_decl): the int 7 and the float 7.5, 1*10+2=12.
    pytest.param(
        "kind(int v) => 1\nkind(float v) => 2\npair() => [7, 7.5]\n"
        "last() =>\n    [p, q] = pair()\n"
        "[t, u] = last()\ntotal = kind(t) * 10 + kind(u)\n",
        ("total",), "12\n", id="a-tuple-in-the-last-line"),
    # Recorded on TradingView: a method of the script's that takes two numbers leaves the call
    # with one to the built-in get. That gives the line's 7.
    pytest.param(
        "method get(array<line> items, int index, int offset) => array.get(items, index + offset)\n"
        "line.new(bar_index, 7, bar_index + 1, 7)\nsaved = line.all\n"
        "level = line.get_y1(saved.get(0))\n",
        ("level",), "7\n", id="the-built-in-method-for-one-argument-less"),
    # Both are called: 10+1000=1010 is the script's, 12.5 the built-in one's.
    pytest.param(
        "method get(array<float> this, int i, int step) => array.get(this, i + step) + 1000\n"
        "list = array.from(close, open)\nown = list.get(0, 1)\nplain = list.get(0)\n",
        ("own", "plain"), "1010 12.5\n", id="both-methods-of-one-name"),
    # A text is no place in an array: 2 numbers and 3 letters, 2*10+3+0.5=23.5, and the open for
    # the built-in one's 1.
    pytest.param(
        "method get(array<float> this, string name) =>\n"
        "    array.size(this) * 10 + str.length(name) + 0.5\n"
        "list = array.from(close, open)\nown = list.get(\"abc\")\nplain = list.get(1)\n",
        ("own", "plain"), "23.5 10\n", id="a-method-for-another-type"),
])
def test_a_call_in_a_script(body, fields, expected) -> None:
    assert _observe(body, fields) == expected


@pytest.mark.parametrize("definitions, body, fields, expected", [
    # 3+1=4; the text has four characters, 4+100=104.
    pytest.param(
        "export f(int n) => n + 1\nexport f(string s) => str.length(s) + 100\n",
        'a = kinds.f(3)\nb = kinds.f("abcd")\n', ("a", "b"), "4 104\n", id="by-type"),
    # The second definition calls the first with the four characters: 4+1=5.
    pytest.param(
        "export f(int n) => n + 1\nexport f(string s) => f(str.length(s))\n",
        'a = kinds.f("abcd")\n', ("a",), "5\n", id="one-definition-calls-the-other"),
    # The level holds the close 12.5; the open is a float, 10+1=11.
    pytest.param(
        "export type Level\n    float price\n"
        "export f(Level of) => of.price\nexport f(float v) => v + 1\n",
        "a = kinds.f(kinds.Level.new(close))\nb = kinds.f(open)\n",
        ("a", "b"), "12.5 11\n", id="a-type-of-the-library"),
    # What a function makes of an input fits a simple parameter
    # (tests/test_series_to_simple_parameter_refusal.py, series_helper_result): 7+100=107.
    pytest.param(
        "export pick(simple int n) => n + 100\nexport pick(series int n) => n + 900\n",
        "echo(int n) => n\na = kinds.pick(echo(input.int(7)))\n",
        ("a",), "107\n", id="by-the-qualifier-of-a-result"),
    # No call means the definition that reads another data source.
    pytest.param(
        'export f(int n) => n + 1\nexport f(string s) => request.seed("a", s, close)\n',
        "a = kinds.f(3)\n", ("a",), "4\n", id="beside-an-unsupported-definition"),
])
def test_a_call_of_a_library(definitions, body, fields, expected) -> None:
    assert _observe(IMPORT + body, fields, _libraries(definitions)) == expected


# expectation corrected: the parameter of the last definition -> of the first, because
# of several definitions that are as near the first in the script is meant.
@pytest.mark.parametrize("body, definitions, line, message", [
    pytest.param(
        SHOW + 'x = show("abcd")\n', "", 5,
        "Cannot call 'show' with an argument of type string for float parameter 'v'.",
        id="function"),
    pytest.param(
        ACCOUNT + "method add(Account this, float x) => this.base + x\n"
        "method add(Account this, array<float> xs) => this.base + xs.sum()\n"
        'account = Account.new(close)\nx = account.add("abcd")\n', "", 8,
        "Cannot call 'add' with an argument of type string for float parameter 'x'.",
        id="method"),
    # The refusal names the function and its parameter as the library does.
    pytest.param(
        IMPORT + "x = kinds.f(true)\n",
        "export f(int n) => n + 1\nexport f(string s) => str.length(s)\n", 4,
        "Cannot call 'f' with an argument of type bool for int parameter 'n'.",
        id="library-function"),
    # The definition that takes a text is the library's own.
    pytest.param(
        IMPORT + 'x = kinds.f("abcd")\n',
        "export f(int n) => n + 1\nf(string s) => str.length(s)\n", 4,
        "Cannot call 'f' with an argument of type string for int parameter 'n'.",
        id="not-exported"),
    # A single definition still requires the type it gives its parameter.
    pytest.param(
        'f(int n) => n + 1\nx = f("abcd")\n', "", 4,
        "Cannot call 'f' with an argument of type string for int parameter 'n'.",
        id="one-function"),
    pytest.param(
        ACCOUNT + "method add(Account this, float x) => this.base + x\n"
        'account = Account.new(close)\nx = account.add(x = "abcd")\n', "", 7,
        "Cannot call 'add' with an argument of type string for float parameter 'x'.",
        id="one-method"),
    pytest.param(
        'count(array<float> values) => values.size()\nx = count("abcd")\n', "", 4,
        "Cannot call 'count' with an argument of type string for array<float> parameter 'values'.",
        id="text-for-array"),
    # A number can stand for a bool in v5. Of the two texts, b comes first in the call.
    pytest.param(
        "f(bool enabled, int a, float b) => enabled ? a : b\n"
        'x = f(1, b = "first", a = "second")\n', "", 4,
        "Cannot call 'f' with an argument of type string for float parameter 'b'.",
        id="first-proven-mismatch"),
])
def test_a_call_that_no_definition_takes_is_refused_at_its_line(
    body, definitions, line, message,
) -> None:
    with pytest.raises(CompileError) as caught:
        transpile(HEADER + body, libraries=_libraries(definitions) if definitions else None)
    [refusal] = caught.value.diagnostics
    assert (refusal.code, refusal.location.line) == ("PF-E2095", line)
    assert refusal.message == message


@pytest.mark.parametrize("body, definitions", [
    pytest.param("f(int n) => n + 1\nx = f(na)\n", "", id="missing-int"),
    pytest.param("f(float n) => n + 1\nx = f(2)\n", "", id="int-for-float"),
    pytest.param("f(string s) => str.length(s)\nx = f(size.small)\n", "", id="size"),
    pytest.param(
        IMPORT + "x = kinds.f(kinds.Level.new(close))\n",
        "export type Level\n    float price\nexport f(Level of) => of.price\n",
        id="library-type"),
    pytest.param(
        "enum Choice\n    first\n    second\n"
        "f(Choice c) => c == Choice.first\nx = f(Choice.second)\n", "", id="enum"),
])
def test_a_single_definition_takes_compatible_values(body, definitions) -> None:
    transpile(HEADER + body, libraries=_libraries(definitions) if definitions else None)


@pytest.mark.parametrize("body", [
    "f(int n) => n + 1\nx = f(unresolved)\n",
    "f(bool b) => not b\nx = f(1)\n",
    "f(int n) => n + 1\nstyle = plot.style_line\nx = f(style)\n",
], ids=["unknown", "numeric-bool-in-v5", "built-in-enum"])
def test_call_binding_leaves_uncertain_or_version_dependent_types_to_the_analyzer(body) -> None:
    # Name resolution, numeric conversion and built-in enums have their own checks.
    bind_scalar_overloads(_parse(body))


@pytest.mark.parametrize("definitions, actual, choices", [
    # A value with no inferred type could be either a scalar or an array.
    pytest.param(SHOW, "show(missing)", "show(float) or show(array<float>)",
                 id="unknown-argument"),
    # nz gives a scalar, but its missing source cannot say which one.
    pytest.param("show(int v) => v\nshow(float v) => v\n", "show(nz(na))",
                 "show(int) or show(float)", id="unknown-scalar"),
    # abs preserves the kind of number it receives. Neither kind is known here.
    pytest.param("show(int v) => v\nshow(float v) => v\n", "show(math.abs(na))",
                 "show(int) or show(float)", id="unknown-number"),
    # The two receivers are still candidates when the receiver has no known type.
    pytest.param("method show(line v) => 1\nmethod show(box v) => 2\n",
                 "show(missing)", "show(line) or show(box)", id="unknown-receiver"),
])
def test_call_binding_needs_a_type_to_tell_definitions_apart(definitions, actual, choices):
    # Check binding before the analyzer checks the argument expression itself.
    with pytest.raises(CompileError) as caught:
        bind_scalar_overloads(_parse(definitions + f"result = {actual}\n"))
    [refusal] = caught.value.diagnostics
    assert refusal.code == "PF-E5112"
    assert f"can mean {choices}:" in refusal.message


# expectation corrected: the refusal PF-E5112 -> 11, because na fits a line and a box, neither
# type is narrower, and the definition written first is meant (docs/PUBLIC_CONTRACT.md).
def test_a_call_inside_a_used_library_function_means_the_first_definition():
    libraries = _libraries("""show(line v) => 1
show(box v) => 2
export read(int n) => n + show(na)
""")
    # Both definitions are visible to read under the name used in the library: 10+1=11.
    assert _observe(IMPORT + "result = kinds.read(10)\n", ("result",), libraries) == "11\n"


def test_collection_history_keeps_the_type_that_selects_the_definition():
    # A past value is the collection as it was, not an element of it.
    body = SHOW + "values = array.from(close)\nresult = show(values[1])\n"
    program = bind_scalar_overloads(_parse(body))
    assert program.body[-1].value.callee.name == "show"  # The array definition is last.


@pytest.mark.parametrize("first, second, argument", [
    # The math constants are floats, and the days of the week are ints.
    ("int", "float", "math.pi"),
    ("float", "int", "dayofweek.monday"),
    # The built-in indicator has a float result even when read without a call.
    ("int", "float", "ta.vwap"),
    # A color component is a float, and a ticker identifier is a string.
    ("int", "float", "color.r(color.blue)"),
    ("float", "string", "ticker.standard(syminfo.tickerid)"),
    # A point stores its price as a float and its position as an int.
    ("int", "float", "chart.point.now(close).price"),
    ("float", "int", "chart.point.now(close).index"),
    # As in the analyzer's array.from rule, a division stores a fraction.
    ("array<int>", "array<float>", "array.from(3 / 2)"),
])
def test_a_known_value_breaks_the_tie(first, second, argument):
    body = f"show({first} v) => 1\nshow({second} v) => 2\nresult = show({argument})\n"
    program = bind_scalar_overloads(_parse(body))
    # The last definition keeps the written name; the first is renamed.
    assert program.body[-1].value.callee.name == "show"


def test_the_start_of_a_loop_tells_the_type_of_its_counter():
    # The counter starts at an int. A float end does not change it.
    program = bind_scalar_overloads(_parse("""show(float v) => 1
show(int v) => 2
for i = 0 to 2.5
    result = show(i)
"""))
    assert program.body[-1].body[0].value.callee.name == "show"  # The int definition.
