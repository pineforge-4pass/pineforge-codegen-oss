"""A call of a function has the types of its own arguments, whoever makes it.

TradingView compiles a function without parameter types once for each mixture
of argument types (its recording: ``fixtures/silent2_tv/cgs2_untyped_params``).
What reaches it through another function, through a local or by a default
counts as well as what a script writes in the call.
"""

from __future__ import annotations

from itertools import permutations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import run_emitted_tu
from tests.test_common_type_of_choice_arms import DRIVER


HEADER = """//@version=6
strategy("Types of each call")
type Holder
    float v
"""

# Helpers, two calls and what these show. The last bar opens at 100 and closes
# at 98.
CALLS = {
    "through_a_function": (
        "{passed}(y) => {shown}(y)\n", "{shown}(5)", "{passed}(2.5)", "5,2.5"),
    "through_a_local": (
        "{passed}(y) =>\n    kept = y\n    {shown}(kept)\n",
        "{shown}(5)", "{passed}(2.5)", "5,2.5"),
    # 5 / 2 is 2.5 for whole numbers too.
    "with_a_quotient": (
        "{passed}(y) => {shown}(y / 2)\n", "{shown}(5)", "{passed}(5)", "5,2.5"),
    "with_a_condition": (
        "{passed}(y) => {shown}(y)\n", "{shown}(5)", "{passed}(close < open)", "5,true"),
    "by_a_default": (
        "{passed}(x, y = 2.5) => str.tostring(y)\n",
        "{passed}(1, 2)", "{passed}(1)", "2,2.5"),
    # Recorded on TradingView: a whole number has no room for the last digit of
    # 9007199254740993 either, so it isn't greater than the one before it.
    "with_a_large_number": (
        "{passed}(x) => str.tostring(x > 9007199254740992)\n",
        "{passed}(2.5)", "{passed}(9007199254740993)", "false,false"),
    # Both arms give the same, and 128 paths lead to the first helper.
    "on_many_paths": (
        "{passed}0(x) => {shown}(x)\n" + "".join(
            f"{{passed}}{k}(x) => close > 0 ? {{passed}}{k - 1}(x) : {{passed}}{k - 1}(x)\n"
            for k in range(1, 8)),
        "{passed}7(true)", "{passed}7(2.5)", "true,2.5"),
}


def _run(script: str, extra_flags: tuple[str, ...] = ()) -> list[str]:
    return run_emitted_tu(
        transpile(HEADER + script), DRIVER, opt="-O0", label="types of each call",
        extra_flags=extra_flags,
    ).split()


def test_each_call_hands_on_its_own_types():
    script, readings = "", []
    for name, (helpers, first, second, _shown) in CALLS.items():
        names = {"shown": f"shown_{name}", "passed": f"passed_{name}"}
        script += ("{shown}(x) => str.tostring(x)\n" + helpers).format(**names)
        readings.append(f'{first} + "," + {second}'.format(**names))
    seen = _run(script + "seen = " + ' + " " + '.join(readings) + "\n")
    assert dict(zip(CALLS, seen, strict=True)) == {
        name: shown for name, (*_calls, shown) in CALLS.items()}


# On the last bar the index is 3, and a quarter of the close is 24.5.
@pytest.mark.parametrize("lines", [
    pytest.param("    [same(x), 1]\n", id="at-once"),
    pytest.param("    kept = same(x)\n    [kept, 1]\n", id="by-its-name"),
])
def test_a_tuple_holds_what_another_function_gives_this_call(lines):
    seen = ' + " " + '.join(f"str.tostring({name})" for name in "abcdef")
    assert _run(f"""same(v) => v
up(x) =>
{lines}down(x) =>
{lines}flag(x) =>
{lines}[a, one] = up(bar_index)
[b, two] = up(close / 4)
[c, three] = down(close / 4)
[d, four] = down(bar_index)
[e, five] = flag(close < open)
[f, six] = flag(close / 4)
seen = {seen}
""") == ["3", "24.5", "24.5", "3", "true", "24.5"]


def test_a_var_of_a_function_holds_the_text_that_its_calls_give():
    # Each keeps the text of the first bar, for every written call its own.
    assert _run("""first(names) =>
    var kept = names.get(0)
    kept
passed(word) =>
    var held = word
    held
listed(word) =>
    var words = array.from(word)
    words.first()
one = first(array.from("one", "two"))
two = first(array.from("three"))
three = passed("four")
four = listed("five")
seen = one + " " + two + " " + three + " " + four
""") == ["one", "three", "four", "five"]


def test_a_text_that_its_calls_give_has_a_past():
    # The bar before the last one has the number 2.
    assert _run("""named(word) =>
    a = word
    a[1]
pair(word) => [word, 1]
of_a_tuple(word) =>
    [b, rest] = pair(word)
    b[1]
changed(word) =>
    var c = word
    c := word
    c[1]
count = str.tostring(bar_index)
seen = named(count) + " " + of_a_tuple("b" + count) + " " + changed("c" + count)
""") == ["2", "b2", "c2"]


@pytest.mark.parametrize("calls", [
    pytest.param(("1.5", '"a"'), id="number-first"),
    pytest.param(('"a"', "1.5"), id="text-first"),
])
@pytest.mark.parametrize("body", [
    pytest.param("var held = v\n    held\n", id="kept"),
    pytest.param("held = v\n    held[1]\n", id="with-a-past"),
    pytest.param("[held, rest] = pair(v)\n    held[1]\n", id="part-of-a-tuple-with-a-past"),
])
def test_a_text_and_a_number_do_not_fit_into_one_variable(body, calls):
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + "pair(v) => [v, 1]\nworked(v) =>\n    " + body
                  + "one = worked({})\ntwo = worked({})\n".format(*calls))
    [found] = refused.value.diagnostics
    assert (found.code, found.location.line) == ("PF-E2113", 7)
    assert found.message.startswith("'held' in 'worked' is a text in one call")


# The receiver is above 0 on every bar, so each method shows its argument.
TOSTRING = 'method shown(float this, x) => this > 0 ? str.tostring(x) : ""\n'


@pytest.mark.parametrize("script, shown", [
    pytest.param(TOSTRING + 'one = close.shown("a")\ntwo = close.shown(2.5)\n',
                 ["a", "2.5"], id="a-text-and-a-number"),
    pytest.param(TOSTRING + 'one = close.shown(close < open)\ntwo = close.shown(2.5)\n',
                 ["true", "2.5"], id="a-bool-and-a-number"),
    pytest.param('method length(float this, a) => this > 0 ? str.tostring(a.size()) : ""\n'
                 'one = close.length(array.from(1.0, 2.0))\n'
                 'two = close.length(array.from("a"))\n',
                 ["2", "1"], id="two-kinds-of-list"),
])
def test_each_method_call_hands_on_its_own_types(script, shown):
    assert _run(script + 'seen = one + " " + two\n') == shown


# On the last bar a quarter of the close is 24.5 and the index is 3. What a function
# rounds and the quotient of two whole numbers are ints by their type.
@pytest.mark.parametrize("call", ["x.shown()", "shown(x)"], ids=["with-a-dot", "without-a-dot"])
@pytest.mark.parametrize("kinds, values, shown", [
    pytest.param(["int"], ["math.floor(close / 4)", "bar_index / 2"], ["int:24", "int:1.5"],
                 id="one-method"),
    pytest.param(["int", "float"], ["math.floor(close / 4)", "close / 4", "bar_index / 2"],
                 ["int:24", "float:24.5", "int:1.5"], id="two-methods"),
])
def test_a_parameter_takes_the_method_for_the_type_that_each_call_hands_over(
        kinds, values, shown, call):
    methods = "".join(
        f'method shown({kind} this) => "{kind}:" + str.tostring(this)\n' for kind in kinds)
    calls = ' + " " + '.join(f"of({value})" for value in values)
    assert _run(f"{methods}of(x) => {call}\nseen = {calls}\n") == shown


@pytest.mark.parametrize("calls", [
    pytest.param("held = same(Holder.new(1.5))\nnumber = same(2.5)\n", id="object-first"),
    pytest.param("number = same(2.5)\nheld = same(Holder.new(1.5))\n", id="number-first"),
])
def test_an_object_and_a_number_go_through_one_function(calls):
    assert _run("same(x) => x\n" + calls
                + 'seen = str.tostring(held.v) + " " + str.tostring(number)\n',
                ) == ["1.5", "2.5"]


# How a script asks for the value that a function was given one bar before.
ASKED = {
    "directly": "asked{n}(x) => x[1]\n",
    "through-a-function": "before{n}(x) => x[1]\nasked{n}(x) => before{n}(x)\n",
    "through-two-functions": "before{n}(x) => x[1]\npassed{n}(x) => before{n}(x)\n"
                             "asked{n}(x) => passed{n}(x)\n",
}
# What it hands over beside a text, and the text of that on the bar before the last one.
BESIDE_A_TEXT = {
    "close": "98", "close / 4": "24.5", "2.5": "2.5", "bar_index": "2", "bar_index * 2": "4", "5": "5",
    "time + 1": "1743467400001", "close < open": "true", "true": "true",
}


@pytest.mark.parametrize("text_first", [True, False], ids=["text-first", "text-second"])
@pytest.mark.parametrize("text, before", [
    pytest.param('"a"', "a", id="written"),
    pytest.param('"b" + str.tostring(bar_index)', "b2", id="put-together"),
])
@pytest.mark.parametrize("asked", ASKED.values(), ids=ASKED)
def test_a_text_and_another_value_each_keep_their_kind_one_bar_back(
        asked, text, before, text_first):
    script, readings = "", []
    for n, value in enumerate(BESIDE_A_TEXT):
        calls = [f"word{n} = asked{n}({text})\n", f"value{n} = asked{n}({value})\n"]
        script += asked.format(n=n) + "".join(calls if text_first else reversed(calls))
        readings += [f"word{n}", f"str.tostring(value{n})"]
    seen = _run(script + "seen = " + ' + " " + '.join(readings) + "\n")
    assert dict(zip(BESIDE_A_TEXT, zip(seen[::2], seen[1::2]), strict=True)) == {
        value: (before, shown) for value, shown in BESIDE_A_TEXT.items()}


@pytest.mark.parametrize("script", [
    pytest.param("""word = before("a")
asked(x) => before(x)
value = asked(close / 4)
""", id="through-a-function-below-the-text"),
    pytest.param("""first = before(bar_index)
word = before("a")
value = before(close / 4)
""", id="behind-a-whole-number-too"),
    pytest.param("""asked(x) => close > 0 ? before(x) : na
word = asked("a")
value = asked(close / 4)
""", id="beside-na"),
    pytest.param("""asked(x) =>
    kept = before(x)
    kept
word = asked("a")
value = asked(close / 4)
""", id="by-its-name"),
    pytest.param("""asked(x) => [before(x), 1]
[word, one] = asked("a")
[value, two] = asked(close / 4)
""", id="in-a-tuple"),
    pytest.param("""word = before("a")
asked(x) =>
    var kept = before(x)
    kept := before(x)
    kept
value = asked(close / 4)
""", id="in-a-var"),
    # No bar lies nine bars back.
    pytest.param("""word = before("a")
asked(x) =>
    kept = before(x)
    na(kept[9]) ? kept : na
value = asked(close / 4)
""", id="in-a-variable-with-a-past"),
])
def test_a_decimal_behind_a_text_is_a_decimal_wherever_it_stands(script):
    assert _run("before(x) => x[1]\n" + script
                + 'seen = word + " " + str.tostring(value)\n') == ["a", "24.5"]


PUTS = "puts(list, v) =>\n    list.push(v)\n    list.size()\n"


@pytest.mark.parametrize("helper, first, second, shown", [
    pytest.param(PUTS, 'words = array.new<string>()\none = puts(words, "a")\n',
                 "numbers = array.from(3)\ntwo = puts(numbers, missing)\n",
                 "numbers.last()", id="put-after-a-text"),
    pytest.param(PUTS, "prices = array.new<float>()\none = puts(prices, 1.5)\n",
                 "numbers = array.from(3)\ntwo = puts(numbers, missing)\n",
                 "numbers.last()", id="put-after-a-float"),
    pytest.param("taken(list) => list.last()\n",
                 'words = array.from("a")\none = taken(words)\n',
                 "numbers = array.from(3, missing)\ntwo = taken(numbers)\n",
                 "two", id="taken-after-a-text"),
    pytest.param("walked(list) =>\n    kept = list.first()\n    for v in list\n"
                 "        kept := v\n    kept\n",
                 'words = array.from("a")\none = walked(words)\n',
                 "numbers = array.from(3, missing)\ntwo = walked(numbers)\n",
                 "two", id="walked-after-a-text"),
])
def test_a_missing_number_stays_missing_in_the_second_kind_of_list(helper, first, second, shown):
    # The last element is na, and one more than na is na: nz gives its 7.
    assert _run(f"{helper}int missing = na\n{first}{second}"
                f"seen = str.tostring(nz({shown} + 1, 7))\n") == ["7"]


@pytest.mark.parametrize("beside", [
    pytest.param('array.from("a")', id="a-list-of-texts"),
    pytest.param("array.from(close > open)", id="a-list-of-bools"),
    pytest.param("array.from(color.red)", id="a-list-of-colors"),
    pytest.param("array.from(Holder.new(1.5))", id="a-list-of-objects"),
])
@pytest.mark.parametrize("read", [
    pytest.param('sizes.get("b")', id="where-it-is-read"),
    pytest.param("held", id="through-a-variable"),
])
def test_a_missing_number_is_na_beside_a_list_of_another_kind(beside, read):
    # No key "b" was put, so its number is na, and one more than na is na: nz gives its 7.
    assert _run(f"""beside = {beside}
sizes = map.new<string, int>()
sizes.put("a", 1)
held = sizes.get("b")
seen = str.tostring(nz({read} + 1, 7))
""") == ["7"]


@pytest.mark.parametrize("body", [
    # The average keeps a value, so the function has a copy for each path.
    pytest.param("    average = ta.sma(close, 1)\n    array.from(x, x)\n", id="with-a-state"),
    pytest.param("    array.from(x, x)\n", id="without-a-state"),
    pytest.param("    made = array.from(x, x)\n    made\n", id="by-its-name"),
    # The first element alone has a written type.
    pytest.param("    array.from(int(x * 2), 0 * x)\n", id="beside-a-whole-number"),
])
def test_a_list_made_of_the_arguments_has_one_type_in_and_out(body):
    # 1 + 1 and 1.5 + 1.5; int(1 * 2) + 0 and int(1.5 * 2) + 0.
    assert _run(f"""listed(x) =>
{body}total(y) => str.tostring(array.sum(listed(y)))
kept = listed(1)
seen = total(1) + " " + total(1.5) + " " + str.tostring(array.sum(kept))
""") == ["2", "3", "2"]


def test_a_list_by_its_name_in_a_tuple_has_the_type_of_each_call():
    assert _run("""listed(x) =>
    made = array.from(x, x)
    [made, 1]
[words, a] = listed("a")
[flags, b] = listed(close < open)
[decimals, c] = listed(2.5)
seen = str.tostring(words) + " " + str.tostring(flags) + " " + str.tostring(decimals)
""") == "[a, a] [true, true] [2.5, 2.5]".split()


@pytest.mark.parametrize("body, counts, decimals", [
    pytest.param("    x = list.last()\n    x + 1\n", "9", "3.5", id="an-element"),
    pytest.param("    x = list.first()\n    y = list.last()\n    x * 10 + y\n",
                 "48", "37.5", id="two-elements"),
    pytest.param("    s = 0.0\n    for v in list\n        s += v\n    s\n",
                 "12", "6", id="a-loop"),
    pytest.param("    y = list.copy()\n    y.push(y.first())\n    y.sum()\n",
                 "16", "9.5", id="a-copy"),
])
def test_decimals_keep_their_fraction_after_a_list_the_script_counts_in(body, counts, decimals):
    # Four bars make 4 and 8 of the counted list, whose numbers have 64 bits.
    assert _run(f"""of_a_list(list) =>
{body}var counted = array.new<int>(2, 0)
counted.set(0, counted.get(0) + 1)
counted.set(1, counted.get(1) + 2)
a = of_a_list(counted)
b = of_a_list(counted.copy())
c = of_a_list(array.from(3.5, 2.5))
seen = str.tostring(a) + " " + str.tostring(b) + " " + str.tostring(c)
""") == [counts, counts, decimals]


@pytest.mark.parametrize("body", [
    pytest.param("    array.from(x, x)\n", id="as-the-value"),
    pytest.param("    made = array.from(x, x)\n    made\n", id="by-its-name"),
    pytest.param("    made = array.from(x, x)\n    other = made\n    other\n",
                 id="by-its-second-name"),
    pytest.param("    average = ta.sma(close, 1)\n    array.from(x, x)\n", id="with-a-state"),
])
def test_a_list_made_of_texts_or_bools_holds_them(body):
    assert _run(f"""listed(x) =>
{body}flagged(y) => array.from(y, y)
kept = listed("a")
flags = flagged(true)
seen = array.join(kept, "+") + " " + array.join(listed("b"), "+") + " " + str.tostring(array.get(flags, 1))
""") == ["a+a", "b+b", "true"]


def test_a_list_that_a_function_reads_itself_holds_what_each_call_hands_it():
    assert _run("""last_of(x) =>
    made = array.from(x, x)
    str.tostring(made.last())
seen = last_of(2.5) + " " + last_of("a") + " " + last_of(close < open) + " " + last_of(3)
""") == ["2.5", "a", "true", "3"]


def test_a_list_made_of_colors_holds_them():
    assert _run("""painted(z) => array.from(z, z)
tones = painted(color.red)
seen = str.tostring(array.get(tones, 1) == color.red)
""") == ["true"]


@pytest.mark.parametrize("store, counts, decimals, large", [
    pytest.param("y.set(2, y.get(1) * 2)", "16", "5", "4000000000", id="a-product"),
    pytest.param("y.push(y.get(1) * 2)", "16", "5", "4000000000", id="a-new-element"),
    pytest.param("y.set(2, y.get(1) + 1)", "9", "3.5", "2000000001", id="a-sum"),
])
def test_a_function_writes_what_it_works_out_into_its_copy_of_a_list(
        store, counts, decimals, large):
    script = f"""of_a_list(list) =>
    y = list.copy()
    {store}
    y.last()
a = of_a_list(array.from(7, 8, 9))
"""
    assert _run(script + "seen = str.tostring(a)\n") == [counts]
    assert _run(script + """b = of_a_list(array.from(0.25, 2.5, 1.5))
c = of_a_list(array.from(7, 2000000000, 9))
seen = str.tostring(a) + " " + str.tostring(b) + " " + str.tostring(c)
""") == [counts, decimals, large]


@pytest.mark.parametrize("body, counts, decimals", [
    pytest.param("    var y = list.copy()\n    y := list.copy()\n    y.get(1)\n",
                 "8", "3.5", id="a-list-it-keeps"),
    pytest.param("    y = list.copy()\n    z = y[1]\n    na(z) ? 0 : z.get(1)\n",
                 "6", "3.5", id="the-bar-before"),
    pytest.param("    y = list.copy()\n    x = y.get(1) * 2000000000\n    x\n",
                 "16000000000", "7000000000", id="a-large-product"),
])
def test_a_function_knows_its_list_before_a_call_hands_it_over(body, counts, decimals):
    # Four bars make 8 of the second number, and three make 6.
    assert _run(f"""of_a_list(list) =>
{body}var counted = array.new<int>(2, 0)
counted.set(0, counted.get(0) + 1)
counted.set(1, counted.get(1) + 2)
a = of_a_list(counted)
b = of_a_list(array.from(2.5, 3.5))
seen = str.tostring(a) + " " + str.tostring(b)
""") == [counts, decimals]


def test_a_missing_list_is_one_of_the_kind_that_the_other_calls_hand_over():
    assert _run("""total(list = na) => na(list) ? 0.0 : list.sum()
a = total(array.from(2.5, 3.5))
b = total()
seen = str.tostring(a) + " " + str.tostring(b)
""") == ["6", "0"]


@pytest.mark.parametrize("function, never, held, result", [
    pytest.param("second(m) =>\n    x = m.row(0).get(1)\n    x\nof(grid) => second(grid)\n",
                 "matrix.new<int>(1, 3, 8)", "held = matrix.new<float>(1, 3, 2.5)\n", "2.5",
                 id="a-matrix"),
    # Four bars make 4, 8 and 12 of the counted list.
    pytest.param("copied(l) => l.copy()\nof(list) =>\n    x = copied(list).get(1)\n    x\n",
                 "array.from(2.5, 3.5, 4.5)",
                 "var held = array.new<int>(3, 0)\nfor i = 0 to 2\n"
                 "    held.set(i, held.get(i) + i + 1)\n", "8", id="a-list"),
])
def test_a_body_that_nobody_calls_tells_no_types(function, never, held, result):
    assert _run(f"""{function}nobody() =>
    never = {never}
    of(never)
nobody_else() => nobody()
method nobody_either(float this) =>
    own = this
    never = {never}
    of(never)
{held}found = of(held)
seen = str.tostring(found)
""") == [result]


@pytest.mark.parametrize("order", [("1.5", "2"), ("2", "1.5")], ids="-".join)
@pytest.mark.parametrize("call", ["close.of(held, {})", "through(held, {})"],
                         ids=["from-the-script", "from-a-function"])
def test_a_method_has_a_body_for_each_kind_of_number(call, order):
    first, second = map(call.format, order)
    # 32 bits hold neither of the two, and only a decimal holds the half.
    results = {"1.5": "4500000001.5", "2": "6000000002"}
    assert _run(f"""method of(float this, list, k) =>
    own = this
    x = list.get(0) * k
    x
through(list, k) => close.of(list, k)
held = array.from(3000000001, 5)
a = {first}
b = {second}
seen = str.tostring(a) + " " + str.tostring(b)
""") == [results[k] for k in order]


# A list, a matrix and a map of 2.5 and 3.5, and one of each with what four bars
# count to, 4 and 8.
TWO_KINDS = """decimals_list = array.from(2.5, 3.5)
var counted_list = array.new<int>(2, 0)
counted_list.set(0, counted_list.get(0) + 1)
counted_list.set(1, counted_list.get(1) + 2)
decimals_matrix = matrix.new<float>(1, 2, 2.5)
decimals_matrix.set(0, 1, 3.5)
counted_matrix = matrix.new<int>(1, 2, 0)
counted_matrix.set(0, 0, counted_list.get(0))
counted_matrix.set(0, 1, counted_list.get(1))
decimals_map = map.new<string, float>()
decimals_map.put("a", 2.5)
decimals_map.put("b", 3.5)
counted_map = map.new<string, int>()
counted_map.put("a", counted_list.get(0))
counted_map.put("b", counted_list.get(1))
copied(l) => l.copy()
pair(l) => [l.copy(), l.size()]
in_a_row(m) =>
    x = m.row(0).get(1)
    x
row_of(m) => m.row(0)
"""

# name -> (what the function gets, its lines, what it gives for the decimals and for the counts)
READINGS = {
    "an_element": ("list", "    x = copied(held).get(1)\n    x + 1\n", "4.5", "9"),
    "each": ("list", "    s = 0.0\n    for v in copied(held)\n        s += v\n    s\n", "6", "12"),
    "joined": (
        "list", "    y = array.concat(held.copy(), held)\n    x = y.last()\n    x\n", "3.5", "8"),
    "given_anew": (
        "list", "    y = held.copy()\n    y := y.slice(1, 2)\n    x = y.first()\n    x\n",
        "3.5", "8"),
    "written_back": (
        "list", "    y = held.copy()\n    y.set(0, y.get(1) * 2)\n    y.get(0)\n", "7", "16"),
    "with_a_past": ("list", "    x = held.get(0)\n    nz(x[1]) + x\n", "5", "7"),
    "in_a_tuple": ("list", "    [y, n] = pair(held)\n    x = y.get(1)\n    x + n\n", "5.5", "10"),
    "in_a_block": (
        "list", "    s = 0.0\n    if held.size() > 1\n        [y, n] = pair(held)\n"
        "        x = y.get(1)\n        s := x + n\n    s\n", "5.5", "10"),
    "of_an_if": (
        "list", "    [y, n] = if held.size() > 5\n        [held.copy(), 1]\n    else\n"
        "        [held.slice(0, 2), 3]\n    x = y.get(1)\n    x + n\n", "6.5", "11"),
    # Each written call counts its own four bars.
    "with_a_count": ("list", "    var n = 0\n    n += 1\n    n * 10 + held.get(1)\n", "43.5", "48"),
    "a_window": ("list", "    y = held.slice(1, 2)\n    x = y.first()\n    x + 1\n", "4.5", "9"),
    "a_second_name": ("list", "    y = held\n    x = y.last()\n    x + 1\n", "4.5", "9"),
    "the_list_or_a_copy": (
        "list", "    y = if held.size() > 5\n        held\n    else\n        held.copy()\n"
        "    x = y.last()\n    x + 1\n", "4.5", "9"),
    "a_cell": ("matrix", "    x = held.get(0, 1)\n    x + 1\n", "4.5", "9"),
    "a_value": ("map", '    x = held.get("b")\n    x + 1\n', "4.5", "9"),
    "a_row": ("matrix", "    r = held.row(0)\n    x = r.get(1)\n    x\n", "3.5", "8"),
    "a_row_at_once": ("matrix", "    x = held.row(0).get(1)\n    x\n", "3.5", "8"),
    "a_column": ("matrix", "    r = held.col(1)\n    x = r.get(0)\n    x\n", "3.5", "8"),
    "a_longer_row": (
        "matrix", "    r = held.row(0)\n    r.push(r.get(1))\n    x = r.last()\n    x\n",
        "3.5", "8"),
    "two_rows": (
        "matrix", "    r = held.row(0)\n    r.concat(held.row(0))\n    x = r.get(3)\n    x\n",
        "3.5", "8"),
    "a_row_in_order": (
        "matrix", "    r = held.row(0)\n    r.sort()\n    x = r.first()\n    x\n", "2.5", "4"),
    "a_row_elsewhere": ("matrix", "    in_a_row(held)\n", "3.5", "8"),
    "the_values": ("map", "    x = held.values().get(1)\n    x\n", "3.5", "8"),
}


@pytest.mark.parametrize("order", [("decimals", "counted"), ("counted", "decimals")], ids="-".join)
def test_a_function_reads_each_kind_of_list_that_its_calls_hand_over(order):
    script = TWO_KINDS + "".join(
        f"read_{name}(held) =>\n{body}" for name, (_holder, body, *_shown) in READINGS.items())
    for kind in order:
        script += "".join(f"{kind}_{name} = read_{name}({kind}_{holder})\n"
                          for name, (holder, *_rest) in READINGS.items())
        # Given back as a list, and as a part of a tuple in a block of the script.
        script += (f"{kind}_row = row_of({kind}_matrix)\n{kind}_back = {kind}_row.get(1)\n"
                   f"{kind}_part = 0.0\nif close > 0\n    [{kind}_y, {kind}_n] = pair({kind}_list)\n"
                   f"    {kind}_x = {kind}_y.get(1)\n    {kind}_part := {kind}_x + {kind}_n\n")
    script += "once_more = read_with_a_count(decimals_list)\n"
    names = [f"{kind}_{name}" for kind in ("decimals", "counted")
             for name in (*READINGS, "back", "part")]
    seen = _run(script + "seen = " + ' + " " + '.join(
        f"str.tostring({name})" for name in (*names, "once_more")) + "\n")
    decimals, counts = zip(*(shown for _holder, _body, *shown in READINGS.values()))
    assert dict(zip((*names, "once_more"), seen, strict=True)) == dict(zip(
        (*names, "once_more"), (*decimals, "3.5", "5.5", *counts, "8", "10", "43.5"), strict=True))


# Lists of 2.5 and 3.5 and of 4 and 8. The numbers of the written one have 32 bits, and those
# of the counted one 64.
THREE_LISTS = """decimals_list = array.from(2.5, 3.5)
written_list = array.from(4, 8)
var counted_list = array.new<int>(2, 0)
counted_list.set(0, counted_list.get(0) + 1)
counted_list.set(1, counted_list.get(1) + 2)
copied(l) => l.copy()
renamed(l) =>
    y = l.copy()
    y
ends(l) => [l.first(), l.last()]
one_more(l) =>
    x = l.last()
    x + 1
method more(float this, l) =>
    x = l.last()
    this > 0 ? x + 1 : 0
"""
# name -> (the lines of a function, what they give for the decimals and for the whole numbers)
KEPT_OF_A_LIST = {
    "four_numbers": (
        "    x = held.min()\n    y = held.max()\n    z = held.sum()\n    w = held.avg()\n"
        "    x + 10 * y + 100 * z + 1000 * w\n", "3637.5", "7284"),
    "by_the_long_name": ("    x = array.get(held, 1)\n    x * 2\n", "7", "16"),
    "taken_off": ("    x = held.copy().pop()\n    x + 1\n", "4.5", "9"),
    "found_again": ("    x = held.last()\n    held.indexof(x)\n", "1", "1"),
    "in_a_var": ("    var x = 0.0\n    x := held.last()\n    x + 1\n", "4.5", "9"),
    "one_of_two": (
        "    x = held.size() > 5 ? held.first() : held.last()\n    x + 1\n", "4.5", "9"),
    "out_of_a_tuple": ("    [x, y] = ends(held)\n    x * 10 + y\n", "28.5", "48"),
    "in_order": (
        "    y = held.copy()\n    y.sort(order.descending)\n    y.first() + 1\n", "4.5", "9"),
    "in_a_loop": (
        "    s = 0.0\n    for v in held\n        x = v\n        s := x\n    s + 1\n", "4.5", "9"),
    "with_its_place": (
        "    s = 0.0\n    for [i, v] in held\n        s += i * v\n    s\n", "3.5", "8"),
    "by_another_function": ("    one_more(held)\n", "4.5", "9"),
    "by_another_function_out_of_a_copy": (
        "    y = held.copy()\n    one_more(y)\n", "4.5", "9"),
    "beside_an_indicator": (
        "    e = ta.sma(close, 1)\n    x = held.last()\n    e > 0 ? x + 1 : 0\n", "4.5", "9"),
}


@pytest.mark.parametrize("window", [
    pytest.param("", id="without-a-window"),
    # One window gives every list of the script another C++ type.
    pytest.param("part = array.from(1, 2).slice(0, 1)\n", id="beside-a-window"),
])
@pytest.mark.parametrize("order", [
    ("decimals", "written"), ("written", "decimals"),
    ("decimals", "counted"), ("counted", "decimals"),
], ids="-".join)
def test_a_function_keeps_the_kind_of_what_it_takes_out_of_each_list(order, window):
    script = window + THREE_LISTS + "".join(
        f"keep_{name}(held) =>\n{body}" for name, (body, *_shown) in KEPT_OF_A_LIST.items())
    shown = {name: values for name, (_body, *values) in KEPT_OF_A_LIST.items()}
    # By a method, and given back: read at once, under a name, and under a name there and here.
    shown |= {"method": ("4.5", "9"), "once": ("3.5", "8"), "back": ("3.5", "8"),
              "again": ("3.5", "8")}
    for kind in order:
        given = f"{kind}_list"
        script += "".join(f"{kind}_{name} = keep_{name}({given})\n" for name in KEPT_OF_A_LIST)
        script += (f"{kind}_method = close.more({given})\n{kind}_once = copied({given}).last()\n"
                   f"{kind}_copy = copied({given})\n{kind}_back = {kind}_copy.last()\n"
                   f"{kind}_other = renamed({given})\n{kind}_again = {kind}_other.last()\n")
    expected = {f"{kind}_{name}": values[kind != "decimals"]
                for kind in order for name, values in shown.items()}
    seen = _run(script + "seen = " + ' + " " + '.join(
        f"str.tostring({name})" for name in expected) + "\n")
    assert dict(zip(expected, seen, strict=True)) == expected


# Four bars make 4 and 8 of the counted list, whose numbers have 64 bits.
TWO_LISTS = """pair(l) => [l.copy(), l.size()]
decimals = array.from(3.5, 2.5)
var counted = array.new<int>(2, 0)
counted.set(0, counted.get(0) + 1)
counted.set(1, counted.get(1) + 2)
"""
ORDERS = pytest.mark.parametrize(
    "order", [("decimals", "counted"), ("counted", "decimals")], ids="-".join)
# How two blocks can stand, and how deep the lines of each. Both make a list
# under the same name, one of decimals and one of whole numbers.
TWO_BLOCKS = {
    "two_ifs": ("if close > 0\n{}if close > 0\n{}", 1, 1),
    "if_and_else": ("for i = 0 to 1\n    if i == 0\n{}    else\n{}", 2, 2),
    "two_loops": ("for i = 1 to 1\n{}for i = 1 to 1\n{}", 1, 1),
    "two_arms": ("for i = 0 to 1\n    switch i\n        0 =>\n{}        =>\n{}", 3, 3),
    "one_in_the_other": ("if close > 0\n{}    if close > 0\n{}", 1, 2),
    "below_the_script": ("{}if close > 0\n{}", 0, 1),
}
# The ways to make the list and its size.
MADE = {
    "tuple": ("[tuple_y, tuple_n] = pair({})",),
    "copy": ("copy_y = {}.copy()", "copy_n = copy_y.size()"),
}
MADE_NAMES = [f"{way}_{given}" for given in ("decimals", "counted") for way in MADE]


def _block(given: str, depth: int) -> str:
    lines = [line for way, made in MADE.items() for line in (
        *(line.format(given) for line in made),
        f"{way}_x = {way}_y.get(1)",
        f"{way}_{given} := ({way}_x + {way}_y.last()) / 2 + {way}_n")]
    return "".join("    " * depth + line + "\n" for line in lines)


@ORDERS
@pytest.mark.parametrize("blocks, first, second", TWO_BLOCKS.values(), ids=TWO_BLOCKS)
def test_a_name_in_two_blocks_is_the_list_of_its_own_block(blocks, first, second, order):
    zeros = "".join(f"{name} = 0.0\n" for name in MADE_NAMES)
    lines = blocks.format(_block(order[0], first), _block(order[1], second))
    seen = ' + " " + '.join(f"str.tostring({name})" for name in MADE_NAMES)
    # The second number of each list and its size, which is 2.
    assert _run(TWO_LISTS + zeros + lines + f"seen = {seen}\n") == ["4.5", "4.5", "10", "10"]


def test_two_blocks_with_one_kind_of_list_keep_the_name():
    zeros = "".join(f"{name} = 0.0\n" for name in MADE_NAMES)
    lines = TWO_BLOCKS["two_ifs"][0].format(_block("decimals", 1), _block("decimals", 1))
    assert "__pfblk" not in transpile(HEADER + TWO_LISTS + zeros + lines)


LIST_LINES = "held = decimals.copy()", "a := (held.get(1) + held.last()) / 2"
OTHER_LINES = {
    "object": ("held = Holder.new(8)", "b := held.v"),
    "map": ("held = map.new<string, float>()", 'held.put("a", 8)', 'b := held.get("a")'),
}


@pytest.mark.parametrize("list_first", [True, False], ids=["list-first", "list-last"])
@pytest.mark.parametrize("blocks", ["if_and_else", "two_loops", "two_arms"])
@pytest.mark.parametrize("other", OTHER_LINES.values(), ids=OTHER_LINES)
def test_a_name_in_two_blocks_is_a_list_and_another_value(other, blocks, list_first):
    text, *depths = TWO_BLOCKS[blocks]
    parts = (LIST_LINES, other) if list_first else (other, LIST_LINES)
    lines = text.format(*(
        "".join("    " * depth + line + "\n" for line in part)
        for depth, part in zip(depths, parts)))
    # The second number of the list, and what the other value holds.
    assert _run(TWO_LISTS + "a = 0.0\nb = 0.0\n" + lines
                + 'seen = str.tostring(a) + " " + str.tostring(b)\n') == ["2.5", "8"]


def test_a_refusal_shows_the_name_that_two_blocks_have():
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + "for i = 1 to 1\n    held = array.from(3.5)\n    x = held.last()\n"
                  "for i = 1 to 1\n    held = Holder.new(8)\n    x = held.last()\n")
    # The list has a last element. An object, six lines below the header, has none.
    assert refused.value.diagnostics[0].location.line == HEADER.count("\n") + 6
    assert "Unknown call 'held.last(...)'" in str(refused.value)


@pytest.mark.parametrize("shown, first, second, result", [
    pytest.param("x * 2", "0.25", "whole", "0.5 3000000000", id="twice-the-number"),
    pytest.param("math.round(x * x * x / 1e24)", "0.5", "whole", "0 3375", id="a-third-power"),
    pytest.param("int(x)", "whole", "whole * 2.5", "1500000000 3750000000", id="a-cut-decimal"),
    # A cut stops at 2 to the 63rd, also where the quotient could be infinite.
    pytest.param("int(x) > 1e19 ? 1 : 0", "whole", "whole * 1e18 / close", "0 0",
                 id="a-cut-past-64-bits"),
])
def test_a_large_whole_number_and_a_decimal_go_through_one_function(shown, first, second, result):
    # The number itself fits in 32 bits, what the function makes of it does not.
    assert _run(f"""of(x) => {shown}
whole = (bar_index % 2 + 1) * 750000000
a = of({first})
b = of({second})
seen = str.tostring(a) + " " + str.tostring(b)
""") == result.split()


# Four whole numbers that are missing on the bar before the last one, and a decimal. The last
# bar has 3 after nothing, and 0.75 after 0.5. Nothing says that the last three of the four fit
# in 32 bits. They are variables, since a choice that begins with na isn't known as a whole
# number in a call. And the decimal isn't bar_index / 4, which is known to fit in 32 bits.
NUMBERS = """int whole = bar_index == 2 ? na : bar_index
int large = bar_index == 2 ? na : bar_index * 100 - bar_index * 99
cut = int(bar_index == 2 ? na : bar_index * 1.0)
rounded = math.round(bar_index == 2 ? na : bar_index * 1.0)
decimal = bar_index * 0.25
"""
ORDERS = pytest.mark.parametrize("order", [
    ("whole", "decimal"), ("decimal", "whole"), ("large",), ("cut",), ("rounded",),
    ("cut", "decimal"), ("decimal", "cut"),
], ids="-".join)

# The lines of a function, and what it shows for a whole number and for the decimal.
KEPT = {
    "in_a_name": ("{y} = x\n    {y} + nz({y}[1], 7)", "10", "1.25"),
    "an_answer": ("{y} = same(x)\n    {y} + nz({y}[1], 7)", "10", "1.25"),
    "out_of_a_tuple": ("[{y}, one] = pair(x)\n    {y} + nz({y}[1], 7)", "10", "1.25"),
    "in_a_var": ("var {y} = x\n    {y} := x\n    {y} + nz({y}[1], 7)", "10", "1.25"),
    "in_a_var_that_grows": ("var {y} = x\n    {y} += nz(x)\n    {y} - {y}[1]", "3", "0.75"),
    "in_an_if": ("s = 0.0\n    if close > 0\n        {y} = x\n"
                 "        s := {y} + nz({y}[1], 7)\n    s", "10", "1.25"),
    "in_a_for": ("var {y} = x\n    for i = 0 to 0\n        {y} := x\n    {y} + nz({y}[1], 7)",
                 "10", "1.25"),
    "in_a_while": ("var {y} = x\n    more = true\n    while more\n        {y} := x\n"
                   "        more := false\n    {y} + nz({y}[1], 7)", "10", "1.25"),
    "as_a_bool": ("{y} = x\n    {y} > nz({y}[1], 7)", "false", "true"),
    "as_a_text": ("{y} = x\n    str.tostring({y}[1])", "NaN", "0.5"),
}


@pytest.mark.parametrize("asked", [
    "{}", 'request.security(syminfo.tickerid, "15", {})',
], ids=["on-the-chart", "in-a-request"])
@ORDERS
def test_a_function_keeps_the_past_of_both_kinds_of_numbers(order, asked):
    script, readings = NUMBERS + "same(v) => v\npair(v) => [v, 1]\n", []
    for name, (body, *_shown) in KEPT.items():
        script += f"{name}(x) =>\n    {body.format(y='y_' + name)}\n"
        for kind in order:
            readings.append(f"str.tostring({asked.format(f'{name}({kind})')})")
    seen = _run(script + "seen = " + ' + " " + '.join(readings) + "\n")
    size = len(order)
    assert {name: seen[size * at:size * (at + 1)] for at, name in enumerate(KEPT)} == {
        name: [decimal if kind == "decimal" else whole for kind in order]
        for name, (_body, whole, decimal) in KEPT.items()}


@ORDERS
def test_a_function_that_gives_a_tuple_or_nothing_keeps_them_too(order):
    calls = "".join(
        f"note({kind}, {place})\n[text{place}, number{place}] = both({kind})\n"
        for place, kind in enumerate(order))
    readings = [f'text{place} + "," + str.tostring(number{place}) + "," '
                f"+ str.tostring(noted.get({place}))" for place in range(len(order))]
    assert _run(NUMBERS + f"""var noted = array.new<float>(2, 0)
note(x, place) =>
    y = x
    noted.set(place, y + nz(y[1], 7))
both(x) =>
    z = x
    [str.tostring(z[1]), z + nz(z[1], 7)]
{calls}seen = {' + " " + '.join(readings)}
""") == ["0.5,1.25,1.25" if kind == "decimal" else "NaN,10,10" for kind in order]


@ORDERS
def test_a_function_hands_the_past_of_its_variable_on(order):
    readings = ' + " " + '.join(f"str.tostring(of({kind}))" for kind in order)
    assert _run(NUMBERS + f"""before(v) => nz(v[1], 7)
of(x) =>
    y = x
    y + before(y)
seen = {readings}
""") == ["1.25" if kind == "decimal" else "10" for kind in order]


@pytest.mark.parametrize("first", ["time", "input.bool(true)"], ids=["a-time", "a-bool"])
def test_a_missing_whole_number_stays_missing_beside_another_value(first):
    # The bar before the last one has a time of its own; `late` and `whole` are missing there.
    assert _run(NUMBERS + f"""of(x) =>
    y = x
    str.tostring(y[1])
int late = bar_index == 2 ? na : time
first = of({first})
seen = of(time) + " " + of(late) + " " + of(whole)
""") == ["1743467400000", "NaN", "NaN"]


@pytest.mark.parametrize("line", ["y = x", "var y = x\n    y := x"], ids=["a-name", "a-var"])
@pytest.mark.parametrize("script, one_before", [
    pytest.param("y = of(large)", "NaN", id="the-answer"),
    pytest.param("var int y = 0\ny += 2", "6", id="a-counter"),
    pytest.param("y = bar_index / 2", "1", id="a-decimal"),
])
def test_the_script_has_a_variable_with_the_name_of_the_functions_own(script, one_before, line):
    assert _run(NUMBERS + f"""of(x) =>
    {line}
    y + nz(y[1], 7)
{script}
seen = str.tostring(of(large)) + " " + str.tostring(y[1])
""") == ["10", one_before]


@pytest.mark.parametrize("line", ["tone = {}", "var tone = color.red\n    tone := {}"],
                         ids=["a-name", "a-var"])
def test_a_color_of_a_function_has_the_name_of_one_of_the_script(line):
    # On the bar before the last one the function has blue and the script green.
    own = line.format("x == 2 ? color.blue : color.red")
    assert _run(f"""of(x) =>
    {own}
    tone[1] == color.blue
tone = bar_index == 2 ? color.green : color.red
seen = str.tostring(of(bar_index)) + " " + str.tostring(tone[1] == color.green)
""") == ["true", "true"]


REQUEST = 'request.security(syminfo.tickerid, "15", {})'
TWICE = "of(x) =>\n    y = x\n    y := y * 2\n    y\n"


# A number that is written from itself has no known end, and a quotient can be infinite. The last
# bar has the index 3, closes at 98 and has a volume of 1.
@pytest.mark.parametrize("function, first, result", [
    pytest.param(TWICE, REQUEST.format("of(bar_index + 1)"), "8 0.5", id="written-again"),
    pytest.param("of(x) =>\n    s = 0 * x\n    for i = 0 to 1\n        s += x\n    s\n",
                 REQUEST.format("of(bar_index + 1)"), "8 0.5", id="a-sum-in-turn"),
    pytest.param(TWICE, "of(bar_index + 1)", "8 0.5", id="first-on-the-chart"),
    pytest.param(TWICE.replace("of", "inner") + "of(x) => inner(x)\n",
                 REQUEST.format("of(bar_index + 1)"), "8 0.5", id="through-a-function"),
    pytest.param("inner(x) => x * 2\nof(x) =>\n    y = inner(x)\n    y\n",
                 REQUEST.format("of(bar_index + 1)"), "8 0.5", id="into-a-name"),
    pytest.param("of(x) => x * 2\n", REQUEST.format("of(int(close / volume))"), "196 0.5",
                 id="a-quotient"),
    pytest.param("of(x) => ta.highest(x * 2, 1)\n", REQUEST.format("of(int(close / volume))"),
                 "196 0.5", id="into-an-indicator"),
])
def test_a_request_gives_a_function_the_types_of_its_own_call(function, first, result):
    # The first call hands over a whole number, the second one a decimal.
    assert _run(f"""{function}a = {first}
b = {REQUEST.format("of(0.25)")}
seen = str.tostring(a) + " " + str.tostring(b)
""") == result.split()


@pytest.mark.parametrize("asked", ["{}", REQUEST], ids=["on-the-chart", "in-a-request"])
def test_the_past_of_an_answer_keeps_the_type_that_its_own_copy_gives(asked):
    # Of the bar before: 6 and 0.5.
    assert _run(f"""inner(x) => x * 2
of(x) => inner(x) - nz(inner(x)[1])
a = {asked.format("of(bar_index + 1)")}
b = {asked.format("of(0.25)")}
seen = str.tostring(a) + " " + str.tostring(b)
""") == ["2", "0"]


TEXT = '"b" + str.tostring(bar_index)'


# On the bar before the last one the close is 98, below the open, and the index is 2.
@pytest.mark.parametrize("answer, read, first, second, shown", [
    pytest.param("x", "inner(x)[1]", "close < open", "close / 4", ["true", "24.5"],
                 id="bool-and-decimal"),
    pytest.param("x", "inner(x)[1]", "close < open", "bar_index", ["true", "2"],
                 id="bool-and-whole-number"),
    pytest.param("x", "inner(x)[1]", "bar_index", TEXT, ["2", "b2"], id="whole-number-and-text"),
    pytest.param("x", "inner(x)[1]", TEXT, "close / 4", ["b2", "24.5"], id="text-and-decimal"),
    pytest.param("x > 3 ? x : na", "inner(x)[1]", "bar_index", "close / 4", ["NaN", "24.5"],
                 id="nothing-and-decimal"),
    pytest.param("x", "inner(x)[1] == inner(x)", "color.red", "close / 4", ["true", "true"],
                 id="color-and-decimal"),
])
def test_the_past_of_an_answer_is_of_the_kind_that_its_own_copy_gives(
        answer, read, first, second, shown):
    assert _run(f"""inner(x) => {answer}
of(x) => str.tostring({read})
a = of({first})
b = of({second})
seen = a + " " + b
""") == shown


def _in_both_orders(lines: str, one: str, other: str, helper: str = "") -> list[str]:
    """What a function of these lines gives for ``one`` and then for ``other``,
    and what a second function gives for ``other`` and then for ``one``."""
    return _run(f"""{helper}up(x) =>
    {lines}
down(x) =>
    {lines}
a = up({one})
b = up({other})
c = down({other})
d = down({one})
seen = a + " " + b + " " + c + " " + d
""")


# The past of its parameter gives a function a copy for each call.
@pytest.mark.parametrize("made, given, shown", [
    pytest.param("array.from(x, x)", "close / 4", "24.5,24.5", id="a-decimal"),
    pytest.param("array.from(x, x)", "true", "true,true", id="a-bool"),
    pytest.param("array.from(x, x)", TEXT, "b3,b2", id="a-text"),
    pytest.param("array.from(inner(x), inner(x))", TEXT, "b3,b2", id="a-text-out-of-a-function"),
])
def test_a_list_holds_what_each_copy_gets_beside_a_whole_number(made, given, shown):
    lines = f'str.tostring(array.get({made}, 1)) + "," + str.tostring(x[1])'
    assert _in_both_orders(lines, "bar_index", given, "inner(v) => v\n") == [
        "3,2", shown, shown, "3,2"]


def test_a_color_and_a_decimal_each_make_a_list_of_their_own():
    lines = "str.tostring(array.get(array.from(x, x), 1) == x[1])"
    assert _in_both_orders(lines, "color.red", "close / 4") == ["true"] * 4


# No bar lies nine bars back.
PAST = "(close > 0 ? x : x)[9]"


@pytest.mark.parametrize("helper, lines, shown", [
    pytest.param("", f'str.tostring({PAST} + 0.5) + "," + str.tostring(nz({PAST}, 7)) + "," '
                 f'+ str.tostring(na({PAST})) + "," + str.tostring({PAST})',
                 "NaN,7,true,NaN", id="at-once"),
    pytest.param("", f"y = if bar_index > 9\n        x[2]\n    else\n        {PAST}\n"
                 "    str.tostring(y[1])", "NaN", id="in-a-variable-with-a-past"),
    pytest.param("inner(v) => (close > 0 ? v : v)[9]\n", "str.tostring(inner(x) + 0.5)", "NaN",
                 id="through-a-function"),
])
def test_the_past_of_a_choice_is_missing_before_the_first_bar_in_every_copy(helper, lines, shown):
    assert _in_both_orders(lines, "5000000000 + bar_index", "close", helper) == [shown] * 4


def test_the_past_of_a_choice_between_bools_is_false_before_the_first_bar():
    assert _in_both_orders(f"str.tostring({PAST})", "close < open", "close") == [
        "false", "NaN", "NaN", "false"]


def test_the_past_of_a_choice_between_bools_is_compared_as_a_bool():
    # The last bar closes below its open.
    assert _in_both_orders(f"str.tostring({PAST} == x)", "close > open", "close / 4") == [
        "true", "false", "false", "true"]


# What a call hands over, and the text of it on the bar before the last one.
ONE_BAR_BACK = {
    "bool": ("close < open", "true"),
    "decimal": ("close / 4", "24.5"),
    "number": ("bar_index", "2"),
    "missing": ("whole", "NaN"),
    "text": (TEXT, "b2"),
}


@pytest.mark.parametrize("kinds", [
    ("text",), ("text", "bool"), ("bool", "text"), ("text", "decimal"), ("decimal", "text"),
    ("text", "number"), ("number", "text"), ("decimal", "missing"), ("missing", "text"),
], ids="-".join)
def test_the_past_of_a_choice_is_of_the_kind_that_each_copy_gets(kinds):
    # The first choice takes its first arm on every bar, and the second one its second arm.
    calls = ' + " " + '.join(f"of({ONE_BAR_BACK[kind][0]})" for kind in kinds)
    assert _run(NUMBERS + f"""of(x) =>
    str.tostring((close > 0 ? x : x)[1]) + "," + str.tostring((close < 0 ? x : x)[1])
seen = {calls}
""") == [",".join([ONE_BAR_BACK[kind][1]] * 2) for kind in kinds]


def test_the_past_of_a_text_that_is_put_together_is_a_text():
    assert _run(f'seen = str.tostring(("a" + {TEXT})[1])\n') == ["ab2"]


# A past that its statement can skip is written in a line of its own, ahead of the statement.
@pytest.mark.parametrize("used", ["{}", "x != 5 ? {} : -1"], ids=["always", "behind-a-question"])
@pytest.mark.parametrize("past, decimal", [
    pytest.param("(close > 0 ? x : x)[1]", "0.5", id="a-choice"),
    pytest.param("inner(x)[1]", "0.5", id="an-answer"),
    pytest.param("math.round(x)[1]", "1", id="a-rounded-number"),
])
def test_a_whole_number_that_was_missing_one_bar_back_is_missing(past, decimal, used):
    assert _run(NUMBERS + f"""inner(v) => v
of(x) => {used.format(f"nz({past}, 7)")}
seen = str.tostring(of(decimal)) + " " + str.tostring(of(whole))
""") == [decimal, "7"]


@pytest.mark.parametrize("kinds", [
    ("bool", "decimal"), ("bool", "missing"), ("decimal", "bool"), ("text", "decimal"),
], ids="-".join)
def test_a_request_gives_a_second_function_the_kind_of_its_own_call(kinds):
    calls = ' + " " + '.join(
        REQUEST.format(f"of({ONE_BAR_BACK[kind][0]})") for kind in kinds)
    assert _run(NUMBERS + f"""inner(v) => v
of(x) => str.tostring(inner(x)[1])
seen = {calls}
""") == [ONE_BAR_BACK[kind][1] for kind in kinds]


# What a call hands over, how a script shows it, and the text of that on the last bar.
HANDED_OVER = {
    "bool": ("close < open", "str.tostring({})", "true"),
    "decimal": ("close / 4", "str.tostring({})", "24.5"),
    "number": ("bar_index", "str.tostring({})", "3"),
    "text": (TEXT, "{}", "b3"),
    "color": ("close > 0 ? color.red : color.blue", "str.tostring({} == color.red)", "true"),
    "no color": ("no_color", "str.tostring(na({}))", "true"),
}
# What the calls of one function hand over, and the type that a script can write for it.
KINDS_OF_CALLS = {
    ("bool", "decimal"): "", ("number", "decimal"): "float",
    ("text", "number"): "", ("color", "no color"): "color",
    ("bool",): "", ("text",): "", ("color",): "color",
}
# How a function puts its x into a list, a matrix or a map, and how that is read.
# ``same`` is another function that gives its value back.
PUT_INTO = {
    "a-list": ("array.from(x, x)", "array.get({}, 1)"),
    "a-list-of-what-another-gives": ("array.from(same(x), same(x))", "array.get({}, 1)"),
    "a-list-of-its-own-name": ("\n    kept = x\n    array.from(kept, kept)", "array.get({}, 1)"),
    "a-list-by-its-name": ("\n    kept = array.from(x, x)\n    kept", "array.get({}, 1)"),
    "a-list-in-a-tuple": ("[array.from(x, x), 1]", "array.get({}, 1)"),
    "a-list-of-what-another-gives-in-a-tuple": (
        "[array.from(same(x), same(x)), 1]", "array.get({}, 1)"),
    "a-list-of-a-written-type": ("array.new<{}>(2, x)", "array.get({}, 1)"),
    "a-matrix": ("matrix.new<{}>(1, 2, x)", "matrix.get({}, 0, 1)"),
    "a-map": ('\n    kept = map.new<string, {}>()\n    kept.put("k", x)\n    kept', 'map.get({}, "k")'),
}


@pytest.mark.parametrize("way", ["directly", "through-a-function", "in-a-request"])
@pytest.mark.parametrize("lines, read", PUT_INTO.values(), ids=PUT_INTO)
def test_what_a_function_puts_its_value_into_has_the_kind_of_each_call(lines, read, way):
    written = {calls: hint for calls, hint in KINDS_OF_CALLS.items() if hint or "{}" not in lines}
    # A script without any text as well: a text in one call has more of the
    # types of all the others looked at.
    without = {calls: hint for calls, hint in written.items() if "text" not in calls}
    for kinds_of_calls in (written, without) if without != written else (written,):
        _check_kinds(kinds_of_calls, lines, read, way)


def _check_kinds(kinds_of_calls, lines, read, way):
    script, shown, texts = "color no_color = na\n", [], {}
    for calls, written in kinds_of_calls.items():
        for kinds in dict.fromkeys((calls, calls[::-1])):
            function, same = f"made{len(shown)}", f"same{len(shown)}"
            if "same" in lines:
                script += f"{same}(y) => y\n"
            script += f"{function}(x) => {lines.format(written).replace('same', same)}\n"
            if way == "through-a-function":
                script += f"passed_{function}(y) => {function}(y)\n"
                function = f"passed_{function}"
            for kind in kinds:
                value, show, texts[f"{'-'.join(kinds)}: {kind}"] = HANDED_OVER[kind]
                call, got = f"{function}({value})", f"got{len(shown)}"
                if way != "in-a-request":
                    asked, found = call, read.format(got)
                elif lines.startswith("["):
                    asked, found = REQUEST.format(call), read.format(got)
                else:
                    asked, found = REQUEST.format(read.format(call)), got
                name = f"[{got}, one{len(shown)}]" if lines.startswith("[") else got
                script += f"{name} = {asked}\n"
                shown.append(show.format(found))
    seen = _run(script + "seen = " + ' + " " + '.join(shown) + "\n")
    assert dict(zip(texts, seen, strict=True)) == texts


# What a call hands over, how a script shows it, and the text of that on the bar before the
# last one and on the last one.
LISTED = {
    "bool": ("bar_index == 2", "str.tostring({})", {"before": "true", "now": "false"}),
    "text": (TEXT, "{}", {"before": "b2", "now": "b3"}),
    "color": ("bar_index == 2 ? color.red : color.blue", "str.tostring({} == color.red)",
              {"before": "true", "now": "false"}),
    "decimal": ("bar_index * 0.25", "str.tostring({})", {"before": "0.5", "now": "0.75"}),
}
ON_THE_CHART = ("directly", "through-a-function")
EVERYWHERE = (*ON_THE_CHART, "in-a-request")
# The list of two values that a function makes of its x, what the two are, what its calls can
# hand over and where they stand. A bool is never na. What a function reads the past of under
# a name of its own has one type in all of its copies. And a request keeps no past of a bool, a
# text or a color that is worked out in the call.
LISTS = {
    "the-past": (
        "array.from(x[1], x)", ("before", "now"), tuple(LISTED), ON_THE_CHART),
    "nothing-but-the-past": (
        "array.from(x[1], x[1])", ("before", "before"), tuple(LISTED), ON_THE_CHART),
    "the-past-in-a-tuple": (
        "[array.from(x[1], x), 1]", ("before", "now"), tuple(LISTED), ON_THE_CHART),
    "the-past-of-a-name": (
        "\n    kept = x\n    array.from(kept[1], kept)", ("before", "now"),
        ("bool", "text", "color"), ON_THE_CHART),
    # Each copy of the function keeps a list of its own, with the type of that copy.
    "the-past-in-a-list-that-it-keeps": (
        "\n    var kept = array.from(x)\n    kept.unshift(x)\n    kept", ("now", "before"),
        tuple(LISTED), ON_THE_CHART),
    "a-choice-of-the-past": (
        "array.from(close > 0 ? x[1] : x, x)", ("before", "now"), tuple(LISTED), ON_THE_CHART),
    "a-choice": (
        "array.from(close > 0 ? x : na, x)", ("now", "now"),
        ("text", "color", "decimal"), EVERYWHERE),
    "a-choice-that-gives-na": (
        "array.from(close < 0 ? x : na, x)", ("na", "now"),
        ("text", "color", "decimal"), EVERYWHERE),
    "a-choice-behind-a-method": (
        "array.from(close.rises() ? x : na, x)", ("now", "now"),
        ("text", "color", "decimal"), ON_THE_CHART),
    "a-choice-under-a-name": (
        "\n    kept = if close > 0\n        x\n    else\n        na\n    array.from(kept, kept)",
        ("now", "now"), ("text", "color", "decimal"), EVERYWHERE),
}


@pytest.mark.parametrize("lines, places, kinds, ways", LISTS.values(), ids=LISTS)
def test_a_list_of_the_past_or_of_a_choice_has_the_kind_of_each_call(lines, places, kinds, ways):
    # Each kind alone and beside a decimal, and all of it in a script without a text too.
    for handed_over in (kinds, tuple(kind for kind in kinds if kind != "text")):
        calls = [order for kind in handed_over if kind != "decimal"
                 for order in ((kind,), (kind, "decimal"), ("decimal", kind))
                 if set(order) <= set(handed_over)]
        _check_lists(lines, places, [(way, order) for way in ways for order in calls])


def _check_lists(lines, places, calls):
    script, shown, texts = "method rises(float this) => this > 0\n", [], []
    for way, order in calls:
        function = f"made{len(shown)}"
        script += f"{function}(x) => {lines}\n"
        if way == "through-a-function":
            script += f"passed_{function}(y) => {function}(y)\n"
            function = f"passed_{function}"
        for kind in order:
            value, show, held = LISTED[kind]
            call, got = f"{function}({value})", f"got{len(shown)}"
            reads = [f"array.get({got}, {place})" for place in range(2)]
            if way == "in-a-request":
                for place in range(2):
                    asked = REQUEST.format(f"array.get({call}, {place})")
                    script += f"{got}_{place} = {asked}\n"
                    reads[place] = f"{got}_{place}"
            else:
                name = f"[{got}, one{len(shown)}]" if lines.startswith("[") else got
                script += f"{name} = {call}\n"
            for read, place in zip(reads, places):
                shown.append(("str.tostring(na({}))" if place == "na" else show).format(read))
                texts.append((way, order, kind, place, held.get(place, "true")))
    seen = _run(script + "seen = " + ' + " " + '.join(shown) + "\n")
    assert [(*what[:-1], text) for what, text in zip(texts, seen, strict=True)] == texts


def test_a_text_and_its_past_make_a_list_that_no_variable_takes():
    assert _run(f"""word = {TEXT}
seen = array.join(array.from(word[1], word), "+")
""") == ["b2+b3"]


@pytest.mark.parametrize("made, seen", [
    pytest.param('array.join(array.from(input("a", "Word"), "b"), "+")', "a+b", id="text"),
    pytest.param('str.tostring(array.from(input(true, "On"), false).first())', "true", id="bool"),
])
def test_a_list_that_no_variable_takes_has_the_kind_of_an_input(made, seen):
    assert _run(f"seen = {made}\n") == [seen]


# What a call hands over, and what holds for it on the last bar. A choice that begins with na
# does not show that it is a whole number.
GIVEN = {
    "count": ("bar_index", "{} == 3"),
    "time": ("close < 0 ? na : time", "{} == time"),
    "whole": ("close < 0 ? na : 7", "{} == 7"),
    "missing": ("close > 0 ? na : 7", "na({})"),
    "decimal": ("close / 4", "{} == 24.5"),
    "bool": ("close < open", 'str.tostring({}) == "true"'),
    "text": (TEXT, '{} == "b3"'),
    "color": ("color.red", "{} == color.red"),
    "half": ("2.5", "{} == 2.5"),
    "colorless": ("close > 0 ? na : color.red", "na({})"),
}
EVERY_ORDER = [order for order in permutations(GIVEN, 2)
               if {"half", "colorless"}.isdisjoint(order)]
WITH_A_TIME = [order for order in EVERY_ORDER if "time" in order]
# The first call and the second can show two different types to the third.
OF_THREE = list(permutations(("half", "time", "text", "colorless"), 3))
CALL = "{f}({v})"
LIST = "    made = array.from(x, x)\n"
# The average keeps a value, so each written call has a copy of the function.
STATE = "    average = ta.sma(close, 1)\n"
INSIDE = "in_{f}(x) =>\n" + LIST + STATE + "    x\n{f}(x) => in_{f}(x)\n"


@pytest.mark.parametrize("definition, calls, orders", [
    pytest.param("{f}(x) => x\n", (CALL, CALL), EVERY_ORDER, id="at-once"),
    pytest.param("{f}(x) =>\n" + LIST + "    x\n", (CALL, CALL), WITH_A_TIME, id="beside-a-list"),
    pytest.param("{f}(x) =>\n" + STATE + "    x\n", (CALL, CALL), WITH_A_TIME,
                 id="beside-an-indicator"),
    pytest.param("{f}(x) =>\n" + LIST + STATE + "    x\n", (CALL, CALL), EVERY_ORDER,
                 id="beside-both"),
    pytest.param("{f}(x) =>\n" + LIST + STATE + "    kept = x\n    kept\n", (CALL, CALL),
                 WITH_A_TIME, id="by-a-second-name"),
    pytest.param("{f}(x) =>\n" + LIST + STATE + "    [x, 1]\n", (CALL, CALL), WITH_A_TIME,
                 id="in-a-tuple"),
    pytest.param(INSIDE, (CALL, CALL), WITH_A_TIME, id="through-a-function"),
    pytest.param(INSIDE, ("in_" + CALL, CALL), WITH_A_TIME, id="through-a-function-in-one-call"),
    pytest.param("method {f}(float this, x) =>\n    own = this\n" + LIST + STATE + "    x\n",
                 ("close." + CALL, "close." + CALL), WITH_A_TIME, id="as-a-method"),
    pytest.param("{f}(x) =>\n" + LIST + STATE + "    x\n",
                 (REQUEST.format(CALL), REQUEST.format(CALL)), WITH_A_TIME, id="in-a-request"),
    pytest.param("{f}(x) => x\n", (CALL,) * 3, OF_THREE, id="three-at-once"),
    pytest.param("{f}(x) =>\n" + LIST + "    first = made.get(0)\n    first\n", (CALL,) * 3,
                 OF_THREE, id="three-out-of-a-list"),
    pytest.param("{f}(x) =>\n    first = array.get(array.from(x, x), 0)\n    first\n", (CALL,) * 3,
                 OF_THREE, id="three-out-of-a-list-without-a-name"),
    pytest.param("{f}(x) =>\n    [one, given] = if close > 0\n        [1, x]\n    else\n"
                 "        [2, x]\n    given\n", (CALL, CALL), WITH_A_TIME,
                 id="out-of-the-tuple-of-an-if"),
    pytest.param("{f}(x) =>\n    [one, given] = switch\n        close > 0 => [1, x]\n"
                 "        => [2, x]\n    given\n", (CALL, CALL), WITH_A_TIME,
                 id="out-of-the-tuple-of-a-switch"),
])
def test_a_function_gives_every_call_back_what_it_hands_over(definition, calls, orders):
    # A text in one call has more of the types of all the others looked at, so the orders without
    # one have a script of their own.
    for has_a_text in (False, True):
        script, wrong = "", []
        for n, order in enumerate(orders):
            if ("text" in order) != has_a_text:
                continue
            script += definition.format(f=f"given{n}")
            for kind, call in zip(order, calls):
                value, holds = GIVEN[kind]
                got = f"{kind}{n}"
                name = f"[{got}, one_{got}]" if "[x" in definition else got
                script += f"{name} = {call.format(f=f'given{n}', v=value)}\nas_{got} = {got}\n"
                wrong.append(f'({holds.format("as_" + got)} ? "" : " {"-".join(order)}:{kind}")')
        assert _run(script + f'seen = "wrong:" + {" + ".join(wrong)}\n') == ["wrong:"]


@pytest.mark.parametrize("word, shown", [
    pytest.param('"a"', "a", id="written"), pytest.param(TEXT, "b3", id="put-together"),
])
@pytest.mark.parametrize("lines, name", [
    pytest.param("[x, 1]", "[first, one]", id="in-a-tuple"),
    pytest.param("\n    [one, given] = if close > 0\n        [1, x]\n    else\n        [2, x]\n"
                 "    given", "first", id="out-of-the-tuple-of-an-if"),
])
@pytest.mark.parametrize("behind", ["", "outer(x) => of(x)\n"], ids=["at-once", "through-a-function"])
def test_a_second_name_takes_the_text_that_a_function_gives_back(
        behind, lines, name, word, shown):
    called = "outer" if behind else "of"
    script = (f"of(x) => {lines}\n{behind}{name} = {called}({word})\n"
              "second = first\nseen = second\n")
    assert _run(script) == [shown]


# How a function reads what its x was four bars ago, and the names for what it gives back. The
# last of the four bars has no such bar.
LOST = {
    "by-itself": ("x[4]", "{0}"),
    "in-a-tuple": ("[x[4], x]", "[{0}, now_{0}]"),
    "in-a-choice": ("[close > 0 ? x[4] : x, x]", "[{0}, now_{0}]"),
    "in-the-tuple-of-an-if": (
        "\n    [now, lost] = if close > 0\n        [x, x[4]]\n    else\n        [x, x]\n    lost",
        "{0}"),
    "by-a-name": ("\n    lost = x[4]\n    [lost, x]", "[{0}, now_{0}]"),
}


@pytest.mark.parametrize("lines, names", LOST.values(), ids=LOST)
def test_a_missing_whole_number_is_na_whatever_another_call_hands_over(lines, names):
    # The calls without a text have a script of their own, as above.
    for others in (("bool", "color", "half"), ("text",)):
        script, wrong = "", []
        for order in (order for kind in others for order in permutations((kind, "count"))):
            function = "_".join(order)
            script += f"{function}(x) => {lines}\n"
            for kind in order:
                got = names.format(f"{kind}_of_{function}")
                script += f"{got} = {function}({GIVEN[kind][0]})\n"
            # One more than na is na; one more than the mark for it in C++ is a number.
            wrong.append(f'(na(count_of_{function} + 1) ? "" : " {function}")')
        assert _run(script + f'seen = "wrong:" + {" + ".join(wrong)}\n') == ["wrong:"]


def test_a_missing_color_is_na_in_a_tuple():
    assert _run("""pair(x) => [x[4], x]
[lost, red] = pair(color.red)
[none, last] = pair(bar_index)
seen = str.tostring(na(lost)) + " " + str.tostring(red == color.red)
""") == ["true", "true"]


# Where a function has a bool from whose past it reads. In the last one it is a bool in every
# call of the function, in the others where the function is given one.
KEPT_BOOLS = {
    "out-of-a-list": "made = array.from(x, x)\n    kept = made.last()\n    [kept, kept[4]]",
    "out-of-a-list-that-it-keeps":
        "var made = array.from(x, x)\n    made.push(x)\n    kept = array.get(made, 0)\n"
        "    [1, kept[4]]",
    "out-of-a-list-with-itself":
        "varip kept = x\n    kept := array.get(array.from(x, kept), 0)\n    [1, kept[4]]",
    "out-of-a-switch":
        "kept = switch\n        close > open => x\n        high > 12.0 => x[2]\n        => x\n"
        "    [1, kept[4]]",
    "out-of-a-tuple": "[kept, one] = pair(close < open)\n    [x, kept[4]]",
}


@pytest.mark.parametrize("lines", KEPT_BOOLS.values(), ids=KEPT_BOOLS)
def test_a_bool_from_before_the_first_bar_is_false_in_a_tuple(lines):
    # Beside a number, C++ keeps the past of the bool as a number too.
    script, shown = "pair(x) => [x, 1]\n", []
    for n, order in enumerate(permutations(("bool", "count"))):
        script += f"of{n}(x) =>\n    {lines}\n"
        for kind in order:
            script += f"[now_{kind}{n}, {kind}{n}] = of{n}({GIVEN[kind][0]})\n"
        shown.append(f'(bool{n} ? "true" : "false")')
    assert _run(script + "seen = " + ' + " " + '.join(shown) + "\n") == ["false", "false"]


@pytest.mark.parametrize("order", permutations(("close > open", "4294967297")),
                         ids=["bool-first", "bool-second"])
def test_a_missing_whole_number_is_na_in_a_request_beside_a_bool(order):
    # A request keeps the past of a constant for each call that hands one over.
    calls = "".join(f"{'count' if value.isdigit() else 'flag'} = {REQUEST.format(f'of({value})')}\n"
                    for value in order)
    assert _run(f"""of(x) =>
    var kept = x[4]
    kept := x[4]
    lost = if close > open
        array.get(array.from(kept, kept), 1)
    else
        kept[1]
    lost[1]
{calls}seen = str.tostring(count + 1) + " " + (flag ? "true" : "false")
""") == ["NaN", "false"]


def test_a_request_keeps_the_kind_that_each_call_hands_over():
    # Only the call with a color keeps whole numbers of C++: a list of numbers has decimals.
    assert _run(f"""of(x) =>
    now = x
    var kept = array.get(array.from(now, x), 1)
    kept := now[1]
    "k"
decimal = {REQUEST.format("of(close * 0.5)")}
painted = {REQUEST.format("of(bar_index % 3 == 0 ? na : color.red)")}
whole = {REQUEST.format("of(7)")}
seen = decimal + " " + painted + " " + whole
""") == ["k", "k", "k"]


@pytest.mark.parametrize("first, second, shown", [
    pytest.param("bar_index", "close > 0 ? na : 7", ["3", "NaN"], id="behind-a-whole-number"),
    pytest.param("close > 0 ? na : 7", "5", ["NaN", "5"], id="before-a-whole-number"),
])
def test_no_missing_number_becomes_a_whole_one_of_the_cpp(first, second, shown):
    # C++ leaves open what a NaN becomes there: 0 on ARM machines and by luck the mark for na on
    # Intel. With these switches the program stops at it on both.
    assert _run(f"""of(x) =>
    average = ta.sma(close, 1)
    x
one = of({first})
two = of({second})
seen = str.tostring(one) + " " + str.tostring(two)
""", ("-fsanitize=float-cast-overflow", "-fno-sanitize-recover=float-cast-overflow")) == shown
