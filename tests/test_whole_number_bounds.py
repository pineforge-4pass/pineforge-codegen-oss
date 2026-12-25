"""A whole number is bounded by what it is, and what stays below 2 to the 53rd stays a whole number.

From there on TradingView rounds each sum, difference and product of whole numbers like one of two
floats (recorded). So a whole number that isn't known to stay below is a double in the C++, which is
slower. A bound that is too small would give a wrong number instead: 2 to the 53rd plus one is
9007199254740993 in an ``int64_t`` and 9007199254740992 on TradingView. The rows here take each kind
of bound to that border (``TypeInferer._int_range``, ``ReadConditions``).

The expected values are plain arithmetic, rounded to 53 bits from 2 to the 53rd on.
"""

import re

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu

HEAD = '//@version=6\nstrategy("Bounds of whole numbers")\n'
BORDER = 2 ** 53


def driver(members, typed=()) -> str:
    """A ``main`` that runs two bars, which open and close at 2 to the 53rd, and writes each of
    ``members`` as its C++ type does. ``typed`` has the settings as (title, value)."""
    settings = "".join(f'    strategy_set_input(&strategy, "{title}", "{value}");\n'
                       for title, value in typed)
    shown = "".join(f"    show(strategy.{member});\n" for member in members)
    return (
        "#include <iomanip>\n#include <iostream>\n#include <unistd.h>\n"
        "template <class T> void show(T value) {\n"
        '    if (is_na(value)) std::cout << "na\\n";\n'
        '    else std::cout << value << "\\n";\n'
        "}\n"
        "int main() {\n"
        "    alarm(30);  // A loop that doesn't end stops here, before its own minute.\n"
        "    GeneratedStrategy strategy;\n"
        f"{settings}"
        f"    const double price = {BORDER}.0;\n"
        "    Bar series[2] = {Bar{price, price, price, price, 1.0, 1704067200000LL},\n"
        "                     Bar{price, price, price, price, 1.0, 1704068100000LL}};\n"
        '    strategy.run(series, 2, "15", "15");\n'
        "    std::cout << std::setprecision(17);\n"
        f"{shown}"
        "    std::cout << strategy.last_error();\n"
        "}\n"
    )


# ``up`` is typed at the upper end of its range, ``down`` at the lower one.
PARTS = """\
up = input.int(1, "Up", minval = -7, maxval = 7)
down = input.int(1, "Down", minval = -7, maxval = 7)
pick = input.int(6, "Pick", options = [6, 9])
three = input.int(3, "Three", minval = 1, maxval = 3)
many = input.int(999, "Many", minval = 0, maxval = 999)
few = input.int(-999, "Few", minval = -999, maxval = 0)
unstated = input.int(1, "Unstated")
type Holder
    int n
holder = Holder.new(up)
holder.n := pick
same(int n) => n
[lower_part, upper_part] = if close > 0
    [down, pick]
else
    [up, 0]
int last_pass = 0
for i = 0 to up
    last_pass := i
int last_step = 0
for i = 0 to pick by 3
    last_step := i
numbers = array.from(3, 4)
"""
TYPED = (("Up", 7), ("Down", -7), ("Pick", 9), ("Unstated", 2147483647))
# A number with a bound -> the bound, which the number reaches in the run below.
REACHED = {
    "literal": ("3", 3),
    "setting": ("up", 7),
    "setting_below_zero": ("down", -7),
    "setting_without_ends": ("unstated", 2147483647),
    "choice": ("pick", 9),
    "sign": ("-down", 7),
    "sum": ("(up + pick)", 16),
    "difference": ("(up - down)", 14),
    "difference_below_zero": ("(down - up)", -14),
    "product": ("up * pick", 63),
    "product_below_zero": ("down * pick", -63),
    "quotient": ("int(pick / 3)", 3),
    "remainder": ("many % 10", 9),
    "remainder_below_zero": ("few % 10", -9),
    "smaller": ("math.min(up, 5)", 5),
    "smaller_below_zero": ("math.min(down, 5)", -7),
    "larger": ("math.max(up, 5)", 7),
    "larger_below_zero": ("math.max(down, -5)", -5),
    "distance_from_zero": ("math.abs(down)", 7),
    # 4.5 and -3.5.
    "rounded_up": ("int(math.ceil(pick / 2))", 5),
    "rounded_down": ("int(math.floor(down / 2))", -4),
    # 1.5 % 2 keeps its half, so it isn't one less than 2.
    "remainder_of_a_half": ("int(math.ceil(three / 2 % 2)) * 2", 4),
    "pass_of_a_loop": ("last_pass", 7),
    "step_of_a_loop": ("last_step", 9),
    "field": ("holder.n", 9),
    "result": ("same(up)", 7),
    "part_of_a_tuple": ("upper_part", 9),
    "part_of_a_tuple_below_zero": ("lower_part", -7),
}
# The same for numbers that no two bars take to their bound.
BY_NATURE = {
    "bar": ("bar_index", 2 ** 30 - 1),
    "size": ("array.size(numbers)", 2 ** 30 - 1),
    "place": ("numbers.indexof(3)", 2 ** 30 - 1),
    "element": ("numbers.get(0)", 2 ** 31 - 1),
    "trades": ("strategy.closedtrades", 2 ** 31 - 1),
    "part_of_a_date": ("hour", 2 ** 31 - 1),
    "length_of_a_text": ("str.length(syminfo.ticker)", 2 ** 31 - 1),
    "time": ("time", 2 ** 50),
}


def at_the_border(bounded) -> str:
    """For each number three sums that its bound takes to 2 to the 53rd less one, to 2 to the 53rd
    and one further, away from zero."""
    lines = [PARTS]
    for name, (number, bound) in bounded.items():
        side = 1 if bound > 0 else -1
        for place, border in (("below", BORDER - 1), ("on", BORDER), ("past", BORDER + 1)):
            lines.append(f"var int {name}_{place} = 0\n"
                         f"{name}_{place} := {side * border - bound} + {number}\n")
    return HEAD + "".join(lines)


def test_a_sum_is_a_double_from_the_border_on():
    bounded = {**REACHED, **BY_NATURE}
    cpp = transpile(at_the_border(bounded))
    types = {name: tuple(re.search(rf"^ *(\w+) {name}_{place};$", cpp, re.M)[1]
                         for place in ("below", "on", "past"))
             for name in bounded}
    assert types == dict.fromkeys(bounded, ("int64_t", "double", "double"))


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_a_sum_past_the_border_is_rounded(opt: str):
    expected = {}
    for name, (_number, bound) in REACHED.items():
        side = 1 if bound > 0 else -1
        expected |= {f"{name}_below": side * (BORDER - 1), f"{name}_on": side * BORDER,
                     f"{name}_past": side * BORDER}
    out = run_emitted_tu(transpile(at_the_border(REACHED)), driver(expected, TYPED), opt=opt,
                         label="bounds of whole numbers")
    assert dict(zip(expected, map(int, out.split()), strict=True)) == expected


# Below ``if x < 10`` the number ``x`` is small, but not where it has been written since, not on
# another bar and not where the condition says nothing of it. ``far`` is 2 to the 53rd: with one
# more it stays there.
NOT_SAID = """\
far = int(close)
up = input.int(7, "Up", minval = -7, maxval = 7)
one = input.int(1, "One")
day = input.int(1700000000000, "Day")

int a = 0
var int in_the_next_pass = 0
if a < 10
    for i = 1 to 2
        in_the_next_pass := a + 1
        a := far

int b = 0
var int behind_an_if = 0
if b < 10
    if close > 0
        b := far
    behind_an_if := b + 1

int c = 0
var int behind_a_switch = 0
if c < 10
    switch
        close > 0 =>
            c := far
    behind_a_switch := c + 1

int d = 0
var int behind_a_loop = 0
while d < 10
    for i = 1 to 2
        d := far
    behind_a_loop := d + 1

int e = far
var int inside_the_block = 0
var int behind_the_block = 0
if e < 10
    inside_the_block := e + 1
behind_the_block := e + 1

int f = bar_index == 0 ? far : 0
var int on_the_last_bar = 0
if f < 10
    on_the_last_bar := f[1] + 1

int limit = close > 0 ? na : 10
var int beside_a_missing_end = 0
beside_a_missing_end := far > limit ? 0 : far + 1

var int g = na
if close < 0
    g := far
var int missing_itself = 0
missing_itself := g > 10 or g < -10 ? 0 : g + 1

var int one_of_two = 0
one_of_two := far < 10 or close > 0 ? far + 1 : 0
var int not_both = 0
not_both := not (far < 10 and close < 0) ? far + 1 : 0

tiny = one / 20000000000
var int just_past_the_end = 0
just_past_the_end := tiny >= 0 and tiny <= 0 ? 9007199254740990 + int(tiny * 4503599627370496) : 0

var int divided_by_a_half = 0
divided_by_a_half := 9007199254740979 + int(up / (1 / 2))
larger = far * 2048
var int part_of_a_larger_one = 0
part_of_a_larger_one := int(larger / 2048) + 1
var int past_the_default = 0
past_the_default := day + 2
"""
NOT_SAID_VALUES = {
    "in_the_next_pass": BORDER,
    "behind_an_if": BORDER,
    "behind_a_switch": BORDER,
    "behind_a_loop": BORDER,
    "inside_the_block": 0,
    "behind_the_block": BORDER,
    "on_the_last_bar": BORDER,
    # A comparison with a missing side is false, so a false one says nothing of the other side ...
    "beside_a_missing_end": BORDER,
    # ... and doesn't say that the number is there.
    "missing_itself": "na",
    "one_of_two": BORDER,
    "not_both": BORDER,
    # 5e-11 counts as equal to 0, and 5e-11 * 4503599627370496 is 225179.98. The sum
    # 9007199254966169 lies between two floats.
    "just_past_the_end": 9007199254966168,
    "divided_by_a_half": BORDER,  # 9007199254740979 + 7 / 0.5
    "part_of_a_larger_one": BORDER,  # 18446744073709551616 / 2048 + 1
    # Any number of 64 bits can be typed where the default needs them: 9007199254740991 + 2.
    "past_the_default": BORDER,
}


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_a_condition_bounds_only_what_it_speaks_of(opt: str):
    out = run_emitted_tu(
        transpile(HEAD + NOT_SAID), driver(NOT_SAID_VALUES, [("Day", BORDER - 1)]), opt=opt,
        label="conditions of whole numbers")
    assert dict(zip(NOT_SAID_VALUES, out.split(), strict=True)) == {
        name: str(value) for name, value in NOT_SAID_VALUES.items()}


# Each of the two is read in its own line, beside a price, of which nothing is known. ``half`` is a
# float that starts at 100000000000, and ``rest`` has 64 bits.
IN_ITS_OWN_LINE = """\
same(int n) => n
var half = 10e10
half := close < 0 ? close : int(half) / 2
var int rest = 0
rest := int(close - same(rest))
"""
IN_ITS_OWN_LINE_VALUES = {
    "half": "25000000000",  # half of 50000000000
    "rest": "0",  # 9007199254740992 less that number, which the first bar left
}


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_a_number_has_its_own_bound_in_the_line_that_writes_it(opt: str):
    out = run_emitted_tu(
        transpile(HEAD + IN_ITS_OWN_LINE), driver(IN_ITS_OWN_LINE_VALUES), opt=opt,
        label="numbers read in their own line")
    assert dict(zip(IN_ITS_OWN_LINE_VALUES, out.split(), strict=True)) == IN_ITS_OWN_LINE_VALUES


# A loop steps past its end once. Behind the last pass of each of these, going up or down, lies a
# number that 32 bits don't hold: in 32 the counter would go on from the other side of zero until
# the loop's time limit stops the run. First number, end and step.
LAST_STEPS = {
    "goes_up": (0, 2000000000, 500000000),
    "goes_down": (0, -2000000000, 500000000),
    "one_up": (2147483645, 2147483647, 1),
    "one_down": (-2147483645, -2147483647, 1),
}
# Where a loop takes its end from: what stands before it, the end, and what stands in it. The last
# one asks for its end before every pass.
ENDS = {
    "written": ("", "{last}", ""),
    "setting": ('{name}_end = input.int({last}, "{name}")\n', "{name}_end", ""),
    "moved": ("int {name}_end = {last}\n", "{name}_end", "    {name}_end := {last}\n"),
}


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
@pytest.mark.parametrize("form", ENDS)
def test_a_loop_ends_where_the_next_step_leaves_32_bits(form: str, opt: str):
    before, end, inside = ENDS[form]
    # An object and an array take the counter where C++ refuses to narrow a number.
    script, expected = HEAD + "type Held\n    int n\n", []
    for name, (first, last, step) in LAST_STEPS.items():
        script += (before + "{name} = 0\n{name}_last = 0\nfor i = {first} to " + end + " by {step}\n"
                   "    held = Held.new(i)\n    {name}_last := held.n\n"
                   "    {name} += array.from(i, 1).get(0)\n" + inside).format(
                       name=name, first=first, last=last, step=step)
        way = 1 if first <= last else -1
        passes = range(first, last + way, way * step)
        expected += [str(sum(passes)), str(passes[-1])]
    members = [member for name in LAST_STEPS for member in (name, f"{name}_last")]
    out = run_emitted_tu(transpile(script), driver(members), opt=opt, label=f"last steps, {form}")
    assert out.split() == expected


def test_a_counter_has_32_bits_as_long_as_they_hold_the_step_behind_the_end():
    for step, kind in ((147483647, "int"), (147483648, "int64_t")):
        cpp = transpile(HEAD + f"n = 0\nfor i = 0 to 2000000000 by {step}\n    n += 1\n")
        assert re.search(rf"\bfor \({kind} i = ", cpp), step


def test_a_price_as_an_end_bounds_no_loop():
    # 9007199254740992 / 1000000 lies between the fifth number and the sixth.
    cpp = transpile(HEAD + "last = 0\nfor i = 0 to close / 1000000 by 2000000000\n    last := i\n")
    assert run_emitted_tu(cpp, driver(["last"]), opt="-O2", label="a price as an end") == (
        "8000000000\n")


# ``part`` is missing, and where it is read a comparison leaves 0 to 11 of it. Its C++ has 64 bits
# all the same, because the other tuple gives a large number: it has to stay missing wherever it goes.
MISSING_PART = """\
type Holder
    int n
passed(int n) => n
given_back() =>
    [part, other] = if close < 0
        [bar_index * 100000, 1]
    else
        [na, 2]
    part > 10 ? 0 : part
var int in_a_local = 0
var int in_an_argument = 0
var int in_an_element = 0
var int in_a_field = 0
var int in_a_result = 0
var int passes_to_it = 0
in_a_result := given_back()
if close > 0
    [part, other] = if close < 0
        [bar_index * 100000, 1]
    else
        [na, 2]
    if part > 10
        passes_to_it := 100
    else
        int kept = part
        in_a_local := kept
        in_an_argument := passed(part)
        numbers = array.new_int()
        numbers.push(part)
        in_an_element := numbers.get(0)
        holder = Holder.new(0)
        holder.n := part
        in_a_field := holder.n
        for i = 0 to part
            passes_to_it += 1
"""
MISSING_PART_VALUES = {
    "in_a_local": "na",
    "in_an_argument": "na",
    "in_an_element": "na",
    "in_a_field": "na",
    "in_a_result": "na",
    # A loop whose end is missing makes no pass.
    "passes_to_it": "0",
}


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_a_missing_number_stays_missing_behind_a_comparison(opt: str):
    out = run_emitted_tu(transpile(HEAD + MISSING_PART), driver(MISSING_PART_VALUES), opt=opt,
                         label="a missing part of a tuple")
    assert dict(zip(MISSING_PART_VALUES, out.split(), strict=True)) == MISSING_PART_VALUES


# No line that writes ``n`` or ``length`` shows an end: the conditions do. The half of a number that
# nobody knows is a whole number like that one.
@pytest.mark.parametrize("body, declaration", [
    pytest.param(
        "n = int(close)\nvar int o0 = 0\no0 := int(n / 2)\n", "int64_t o0;", id="half"),
    pytest.param(
        "n = int(close)\nvar int o0 = 0\nif n >= 0 and n < 100\n    o0 := n * 1000000\n",
        "int64_t o0;", id="block"),
    pytest.param(
        "n = int(close)\nvar int o0 = 0\no0 := n > 100 or n < 0 ? 0 : n * 1000000\n",
        "int64_t o0;", id="other-arm"),
    # All elements of a script share one bound, and beside the lengths and the times it counts.
    pytest.param(
        'first = input.int(5, "First")\nlast = input.int(50, "Last")\nstep = input.int(5, "Step")\n'
        "var lengths = array.new_int()\nvar waits = array.new_int()\n"
        "longest = math.max(first, last)\nint length = math.min(first, last)\n"
        "while length <= longest and lengths.size() < 20\n"
        "    lengths.push(length)\n    waits.push(0)\n    length += math.max(1, step)\n"
        "for i = 0 to lengths.size() - 1\n"
        "    bars = waits.get(i) + 1\n    waits.set(i, bars)\n",
        "std::vector<int64_t> lengths;", id="loop"),
    pytest.param(
        "var times = array.new_int()\nvar hits = array.new_int(1, 0)\n"
        "times.push(time)\nhits.set(0, hits.get(0) + 1)\n",
        "std::vector<int64_t> times;", id="times-and-counts"),
])
def test_what_stays_below_the_border_stays_a_whole_number(body: str, declaration: str):
    lines = [line.strip() for line in transpile(HEAD + body).splitlines()]
    assert declaration in lines


# ``first`` is 3000000000. It is kept in a double, like every calculation: with the ends of the first
# setting it takes no more than 64 bits, and without them nothing bounds it.
@pytest.mark.parametrize("ends, counter", [(", minval = 1, maxval = 5", "int64_t"), ("", "double")])
@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_a_loop_starts_and_steps_with_a_calculation(ends: str, counter: str, opt: str):
    cpp = transpile(HEAD + (
        f'n = input.int(3, "N"{ends})\nfirst = n * 1000000000\nlast = 0\nsteps = 0\n'
        "for i = first to first + 2\n    last := i\n"
        "for i = 0 to 3 * first by first\n    steps += i\n"))
    assert re.findall(r"\bfor \((\w+) i = ", cpp) == [counter] * 2
    out = run_emitted_tu(cpp, driver(["last", "steps"]), opt=opt, label="a calculated start")
    # The steps are 0, 3000000000, 6000000000 and 9000000000.
    assert out.split() == ["3000000002", "18000000000"]
