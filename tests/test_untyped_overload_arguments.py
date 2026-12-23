"""An overload sees the type passed through each call of an untyped helper."""

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.ast_nodes import FuncDef
from pineforge_codegen.function_overloads import _CallTypes, bind_scalar_overloads
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests._compile import run_emitted_tu
from tests.test_function_overload_resolution import HEADER, _driver


MARK = """mark(int i) => i * 1.0
mark(float f) => f + 10.0
"""


def _parse(body):
    source = HEADER + body
    return Parser(Lexer(source).tokenize(), source=source).parse()


def _run(body, fields, *, counts=(1,)):
    return run_emitted_tu(
        transpile(HEADER + body), _driver(fields, counts=counts),
        opt="-O0", label="arguments passed to overloads",
    )


def test_types_reach_the_overload_in_both_directions():
    program = bind_scalar_overloads(_parse(MARK + """same(value) => value
relay(arg) =>
    local = same(arg)
    local
check(n) => mark(relay(n))
other(unrelated) => unrelated
a = check(1)
b = check(2)
c = check(1.5)
d = other(1) + other(1.5)
"""))
    hints = {}
    for node in program.body:
        if isinstance(node, FuncDef):
            hints.setdefault(node.params[0], []).extend(node.annotations["param_type_hints"])
    # 1 and 2 share a body; 1.5 needs another all the way through the returned local.
    for name in ("n", "arg", "value"):
        assert len(hints[name]) == 2 and set(hints[name]) == {"float", "int"}
    assert hints["unrelated"] == [None]


def test_an_omitted_argument_takes_its_type_from_the_default():
    program = bind_scalar_overloads(_parse(MARK + """choose(float scale, x = 2) => mark(x) * scale
first = choose(scale = 1.5)
second = choose(2.5)
"""))
    # Both calls omit x. Its default is an int, and scale keeps its written type.
    [helper] = [node for node in program.body if isinstance(node, FuncDef) and node.name == "choose"]
    assert helper.annotations["param_type_hints"] == ["float", "int"]


def test_an_unused_caller_can_still_pass_a_different_type():
    body = MARK + """check(x) => mark(x)
unused(float x) => check(x)
a = check(2)
"""
    # The only call that runs hands mark the integer 2, with no extra 10.
    assert _run(body, ("a",)) == "2\n"


def test_returned_maps_keep_their_element_types_at_the_overload():
    body = """read(map<string, int> v) => v.get("key") + 1
read(map<string, float> v) => v.get("key") + 0.5
same(v) => v
whole = map.new<string, int>()
part = map.new<string, float>()
whole.put("key", 2)
part.put("key", 1.25)
first = read(same(whole))
second = read(same(part))
"""
    # The integer map gives 2+1; the float map gives 1.25+0.5.
    assert _run(body, ("first", "second")) == "3 1.75\n"


@pytest.mark.parametrize("reverse", [False, True], ids=["int-first", "float-first"])
@pytest.mark.parametrize("argument, expected", [
    ("2", "1\n"),    # 2 bars are within 3.
    ("0.7", "0\n"),  # 0.7 percent exceeds 0.5.
])
def test_entry_uses_the_only_type_passed_to_check(reverse, argument, expected):
    definitions = ["near(int bars) => bars <= 3\n", "near(float percent) => percent <= 0.5\n"]
    if reverse:
        definitions.reverse()
    body = "".join(definitions) + f"""check(x) => near(x)
enter = check({argument})
if enter
    strategy.entry("Long", strategy.long)
"""
    assert _run(body, ("enter",)) == expected


def test_many_whole_numbers_and_one_fraction():
    terms = [f"val({number})" for number in range(1, 70)] + ["val(70.5)"]
    body = MARK + "val(x) => mark(x)\ntotal = " + " + ".join(terms) + "\n"
    # 1 through 69 sum to 2415. Only 70.5 gets the extra 10.
    assert _run(body, ("total",)) == "2495.5\n"


def _tree(name, depth, leaf="mark(x)"):
    return f"{name}0(x) => {leaf}\n" + "".join(
        f"{name}{i}(x) => {name}{i - 1}(x) + {name}{i - 1}(x)\n"
        for i in range(1, depth + 1)
    )


@pytest.mark.parametrize("depth, expected", [(4, "16 184\n"), (5, "32 368\n")])
def test_doubling_a_call_does_not_double_the_number_of_bodies(depth, expected):
    body = MARK + _tree("branch", depth) + f"a = branch{depth}(1)\nb = branch{depth}(1.5)\n"
    cpp = transpile(HEADER + body)
    # Each level doubles 1 and 1.5+10, with one body for each argument type.
    bodies = re.findall(r"^    \w+ (?:pf_overload_)?branch(\d+)\w*\(\w+ x\) \{$", cpp, re.M)
    assert sorted(map(int, bodies)) == [i for i in range(depth + 1) for _ in range(2)]
    assert run_emitted_tu(
        cpp, _driver(("a", "b")), opt="-O0", label="doubling calls of an overload",
    ) == expected


def test_two_trees_share_the_overloads():
    body = MARK + _tree("left", 4) + _tree("right", 4) + """a = left4(1) + left4(1.5)
b = right4(1) + right4(1.5)
"""
    # Both sums are 16 * (1 + 11.5).
    assert _run(body, ("a", "b")) == "200 200\n"


def test_an_overload_beside_a_tree_of_plain_calls():
    body = MARK + _tree("plain", 4, "x * 1.0") + """root(x) => plain4(x) + plain4(x) + mark(x)
a = root(1) - 32
b = root(1.5) - 48
"""
    # Subtracting 32 times the argument leaves just mark(1) and mark(1.5).
    assert _run(body, ("a", "b")) == "1 11.5\n"


def test_scalar_and_array_passed_into_and_returned_to_an_overload():
    body = """show(float v) => 1
show(array<float> v) => 2
pass(v) => show(v)
same(v) => v
held = array.from(1.5)
a = pass(1.5)
b = pass(held)
c = show(same(1.5))
d = show(same(held))
"""
    # Both routes pass a float (1) and then an array of floats (2).
    assert _run(body, ("a", "b", "c", "d")) == "1 2 1 2\n"


def test_each_written_call_keeps_its_own_total_and_average():
    body = MARK + """track(x) =>
    var float total = 0.0
    total += mark(x)
    ta.ema(total, 2)
steps = bar_index + 1
a = track(1) - ta.ema(steps * 1.0, 2)
b = track(3) - ta.ema(steps * 3.0, 2)
c = track(1.5) - ta.ema(steps * 11.5, 2)
"""
    # The three totals grow by 1, 3 and 11.5 per bar. Compare each EMA with
    # the same series calculated directly, including two calls of the int body.
    assert _run(body, ("a", "b", "c"), counts=(2,)) == "0 0 0\n"


def test_generic_inputs_select_the_definition_of_the_default():
    body = """kind(int i) => "int"
kind(float f) => "float"
kind(bool b) => "bool"
kind(string s) => "string"
kind(color c) => "color"
length = input(3, "Length")
signedValue = input(-1, "Signed")
fraction = input(1.5, "Fraction")
enabled = input(true, "Enabled")
word = input("a", "Word")
tint = input(title="Tint", defval=color.blue)
price = input(close, "Price")
a = kind(length)
b = kind(signedValue)
c = kind(fraction)
d = kind(enabled)
e = kind(word)
f = kind(tint)
g = kind(price)
"""
    # The default determines the type, including a signed int and a float source.
    assert _run(body, ("a", "b", "c", "d", "e", "f", "g")) == (
        "int int float bool string color float\n"
    )


def test_the_type_reader_keeps_a_single_numeric_type_through_a_helper():
    program = _parse("""whole(x) => x
part(x) => x
a = whole(input(title="Signed", defval=-1))
b = part(input(1.5))
""")
    types = _CallTypes(program, None)
    # Each helper receives only one type, so its result is that type too.
    assert [types.type_of(node) for node in program.body[-2:]] == ["int", "float"]


def test_an_unrelated_helper_keeps_its_literal_emission():
    other = "other(x) => x * 2\na = other(1) + other(1.5)\n"
    source = HEADER + MARK + other + "b = mark(2)\n"
    # Only the first overload and its call need a new name.
    explicit = HEADER + """pf_overload_mark_1(int i) => i * 1.0
mark(float f) => f + 10.0
""" + other + "b = pf_overload_mark_1(2)\n"
    assert transpile(source) == transpile(explicit)
