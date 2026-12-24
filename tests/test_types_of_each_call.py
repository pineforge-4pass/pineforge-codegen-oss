"""A call of a function has the types of its own arguments, whoever makes it.

TradingView compiles a function without parameter types once for each mixture
of argument types (its recording: ``fixtures/silent2_tv/cgs2_untyped_params``).
What reaches it through another function, through a local or by a default
counts as well as what a script writes in the call.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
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


def _run(script: str) -> list[str]:
    return run_emitted_tu(
        transpile(HEADER + script), DRIVER, opt="-O0", label="types of each call",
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


@pytest.mark.parametrize("calls", [
    pytest.param("held = same(Holder.new(1.5))\nnumber = same(2.5)\n", id="object-first"),
    pytest.param("number = same(2.5)\nheld = same(Holder.new(1.5))\n", id="number-first"),
])
def test_an_object_and_a_number_go_through_one_function(calls):
    assert _run("same(x) => x\n" + calls
                + 'seen = str.tostring(held.v) + " " + str.tostring(number)\n',
                ) == ["1.5", "2.5"]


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
