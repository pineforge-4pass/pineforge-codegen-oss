"""A script may name its own things ``float``, ``int``, ``bool``, ``string`` or ``na``.

TradingView also accepts a function named ``strategy`` or ``indicator``.
It sometimes reads a constant named ``na`` as the missing value.
"""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.ast_nodes import Identifier, NaLiteral
from pineforge_codegen.errors import CompileError
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu


HEADER = '//@version=6\nstrategy("words as names")\nfloat total = 0.0\n'
WORDS = ("int", "float", "bool", "string")

# Each text is written once for every word, in one script; {n} is the word's
# place in the list. So a read that finds another word's value, a missing
# value or a built-in function changes the sum. Beside the text stands what
# one word adds on a bar.
PLACES = {
    "variable": (
        "{word} = close + {n}.5\n"
        "total += {word}\n",
        lambda bar, n: bar.close + n + 0.5),
    "variable with a type": (
        'string {word} = str.repeat("x", {n})\n'
        "total += str.length({word})\n",
        lambda bar, n: n),
    "var": (
        "var float {word} = {n}.5\n"
        "{word} += 1.0\n"
        "total += {word}\n",
        lambda bar, n: n + 0.5 + bar.count),
    "var without a type": (
        "var {word} = {n}.5\n"
        "{word} += 1.0\n"
        "total += {word}\n",
        lambda bar, n: n + 0.5 + bar.count),
    "varip": (
        "varip float {word} = {n}.5\n"
        "{word} += 1.0\n"
        "total += {word}\n",
        lambda bar, n: n + 0.5 + bar.count),
    "const": (
        "const float {word} = {n}.5\n"
        "total += close * {word}\n",
        lambda bar, n: bar.close * (n + 0.5)),
    "simple": (
        "simple float {word} = input.float({n}.5)\n"
        "total += close * {word}\n",
        lambda bar, n: bar.close * (n + 0.5)),
    "series and its earlier value": (
        "series float {word} = close + {n}.5\n"
        "total += nz({word}[1])\n",
        lambda bar, n: bar.previous_close + n + 0.5 if bar.count > 1 else 0.0),
    "part of a tuple": (
        "pair{n}(float price) => [price, price * {n}]\n"
        "[_, {word}] = pair{n}(close)\n"
        "total += {word}\n",
        lambda bar, n: bar.close * n),
    "function": (
        "{word}(float price) => price + {n}.5\n"
        "total += {word}(close)\n",
        lambda bar, n: bar.close + n + 0.5),
    "method": (
        "method {word}(float price) => price + {n}.5\n"
        "total += close.{word}()\n",
        lambda bar, n: bar.close + n + 0.5),
    "parameter": (
        "add{n}({word}) => {word} + {n}.5\n"
        "total += add{n}(close)\n",
        lambda bar, n: bar.close + n + 0.5),
    "parameter with a type": (
        "add{n}(float {word}) => {word} + {n}.5\n"
        "total += add{n}(close)\n",
        lambda bar, n: bar.close + n + 0.5),
    "parameter left to its default": (
        "add{n}({word} = {n}) => {word} * 2\n"
        "total += close + add{n}()\n",
        lambda bar, n: bar.close + n * 2),
    "parameter given by its name": (
        "add{n}(float {word} = 0.5) => {word} * {n}\n"
        "total += add{n}({word} = close)\n",
        lambda bar, n: bar.close * n),
    "parameter of a method": (
        "method add{n}(float price, float {word}) => price + {word} * {n}\n"
        "total += close.add{n}(open)\n",
        lambda bar, n: bar.close + bar.open * n),
    "receiver of a method": (
        "method add{n}(float {word}) => {word} + {n}.5\n"
        "total += close.add{n}()\n",
        lambda bar, n: bar.close + n + 0.5),
    "counter of a loop": (
        "for {word} = 1 to 2\n"
        "    total += close + {word} * {n}\n",
        lambda bar, n: 2 * bar.close + 3 * n),
    "element of a loop": (
        "for {word} in array.from(close, open)\n"
        "    total += {word} * {n}\n",
        lambda bar, n: (bar.close + bar.open) * n),
    "index of a loop": (
        "for [{word}, _] in array.from(close, open)\n"
        "    total += close + {word} * {n}\n",
        lambda bar, n: 2 * bar.close + n),
    "value of a loop": (
        "for [_, {word}] in array.from(close, open)\n"
        "    total += {word} * {n}\n",
        lambda bar, n: (bar.close + bar.open) * n),
    "field": (
        "type Quote{n}\n"
        "    float {word} = {n}.5\n"
        "left{n} = Quote{n}.new()\n"
        "given{n} = Quote{n}.new(close)\n"
        "total += left{n}.{word} + given{n}.{word}\n",
        lambda bar, n: n + 0.5 + bar.close),
    "member of an enum": (
        "enum Side{n}\n"
        "    other\n"
        '    {word} = "Title {n}"\n'
        "side{n} = Side{n}.{word}\n"
        "total += side{n} == Side{n}.other ? 100 : side{n} == Side{n}.{word} ? {n} : 0\n",
        lambda bar, n: n),
}


class Bar:
    def __init__(self, index):
        self.count = index + 1
        self.open, self.close = oracle.OPENS[index], oracle.CLOSES[index]
        self.previous_close = oracle.CLOSES[index - 1]


def _totals(source, label):
    output = run_emitted_tu(
        transpile(source), oracle.per_bar_driver(("total",)), opt="-O0", label=label)
    return oracle.column(oracle.per_bar_rows(output, 1))


@pytest.mark.parametrize("place", PLACES)
def test_the_word_names_what_the_script_declares(place):
    text, added = PLACES[place]
    words = WORDS + ("strategy", "indicator") if place == "function" else WORDS
    # str.repeat here has constant arguments, as does the omitted default.
    # The var and varip rows, on the other hand, change on every bar.
    if place not in ("const", "variable with a type", "parameter left to its default"):
        words += ("na",)
    source = HEADER + "".join(
        text.format(word=word, n=n) for n, word in enumerate(words, 1))

    assert _totals(source, place) == [
        sum(added(Bar(index), n) for n in range(1, len(words) + 1))
        for index in range(oracle.BARS)
    ]


def test_na_is_the_missing_value_outside_the_names_own_block():
    source = HEADER + (
        "half(float na) => na / 2.0\n"
        "float kept = na\n"
        "if close > open\n"
        "    na = half(close)\n"
        "    kept := na\n"
        "float after = na\n"
        "total := nz(kept, -1.0) + nz(after, 100.0)\n"
    )
    # Both outer initializers are missing. Only rising bars set kept.
    assert _totals(source, "na outside the block") == [
        100.0 + (close / 2 if close > open_ else -1.0)
        for open_, close in zip(oracle.OPENS, oracle.CLOSES)
    ]


def test_a_variable_named_na_keeps_its_history_and_the_call_still_checks_for_na():
    source = HEADER + (
        "na = close\n"
        "twice() => na * 2\n"
        "total := na(close) ? -1.0 : na / close + twice() / close + nz(na[1])\n"
    )
    # close is never missing or zero. The ratios are 1 and 2 on TradingView.
    assert _totals(source, "na and na()") == [
        1 + 2 + previous for previous in (0, *oracle.CLOSES[:-1])
    ]


def test_an_input_is_not_a_constant_argument():
    source = HEADER + (
        "amount = input.float(2.5)\n"
        "twice(na) => na * 2\n"
        "total := twice(amount)\n"
    )
    # TradingView reads the input on every call, including at its default.
    assert _totals(source, "input argument") == [2.5 * 2] * oracle.BARS


def test_na_member_keeps_its_enum_title():
    source = HEADER + (
        "enum Side\n"
        "    other\n"
        '    na = "none"\n'
        "pick = Side.na\n"
        'total := pick == Side.na and str.tostring(pick) == "none" ? 1.0 : 0.0\n'
    )
    # TradingView displays the member's title, not its name.
    assert _totals(source, "enum title") == [1.0] * oracle.BARS


def _assert_na_refusal(body, code, message):
    # The marker is on the declaration, even when a later call supplies the value.
    before, after = (HEADER + body).split("|")
    with pytest.raises(CompileError) as error:
        transpile(before + after)
    diagnostic, = error.value.diagnostics
    line = before.count("\n") + 1
    column = len(before.rsplit("\n", 1)[-1]) + 1
    loc = diagnostic.location
    assert (loc.line, loc.col, loc.end_col) == (line, column, column + len("na"))
    assert diagnostic.code == code
    assert diagnostic.message == message
    assert diagnostic.hint == "Give the variable another name, for example na_value."


def test_a_constant_named_na_can_be_drawn():
    source = HEADER + (
        "const float na = 2.0\n"
        "plot(close + na)\n"
        "total := close\n"
    )
    # TradingView runs a script with these first two lines.
    assert _totals(source, "drawn constant") == list(oracle.CLOSES)


@pytest.mark.parametrize("body", [
    # The declaration alone was refused here. It is taken now: see the test above.
    "|na = 2.5\ntotal := na\n",
    "|na = 2.5\nkept(float x = na) => x\ntotal := kept()\n",
    # The order would take its quantity from the constant.
    '|na = 2.5\nplot(na)\nstrategy.entry("r", strategy.long)\n',
    "factor = 2.5\nif close > open\n    float |na = factor * 2\n    total := na\n",
    "u(|na) => na * 2\ntotal := u(2.5)\n",
    "u(|na) => na * 2\nrelay(x) => u(x)\ntotal := relay(2.5)\n",
    "u(float |na) => na * 2\ntotal := u(na = 2.5)\n",
    "g(|na = 3) => na * 2\ntotal := g()\n",
    "k(float |na = 3.5) => nz(na, -1.0)\ntotal := k()\n",
    "method add(float x, float |na = 3.5) => x + na\ntotal := close.add()\n",
    "method twice(float |na) => na * 2\nprice = 2.5\ntotal := price.twice()\n",
])
def test_constant_named_na(body):
    # TradingView gives a missing product for g(), but the default itself for k().
    _assert_na_refusal(body, "PF-E2106", (
        "TradingView reads a constant named na as the missing value in some "
        "places and as its value in others."
    ))


def test_a_setting_of_the_strategy_cannot_be_a_constant_named_na():
    with pytest.raises(CompileError) as error:
        transpile('//@version=6\nna = 5000.0\nstrategy("setting", initial_capital = na)\n'
                  "plot(close)\n")
    assert [found.code for found in error.value.diagnostics] == ["PF-E2106"]


# One unit is the default size here, as in the recorded scripts. A script that names none
# buys for its whole equity.
ONE_UNIT = HEADER.replace(
    '")', '", default_qty_type = strategy.fixed, default_qty_value = 1)')
# The close of the order's bar is 22, that of the next bar 19.
BUY_AND_CLOSE = (
    "if bar_index == 10\n"
    '    strategy.entry("r", strategy.long)\n'
    "if bar_index == 11\n"
    '    strategy.close("r")\n'
)
# Only the quantity is left out. The levels let the next bar's open fill it.
BUY = 'strategy.entry("r", strategy.long, limit = 44, stop = 11)\n'


@pytest.mark.parametrize(("body", "position"), [
    # TradingView buys as many units as the close of the order's bar says, and
    # then closes as many as the close of the next bar says.
    ("na = close\n" + BUY_AND_CLOSE, [0] * 11 + [22] + [3] * 6),
    ("pair() => [open, close]\n[_, na] = pair()\n" + BUY_AND_CLOSE,
     [0] * 11 + [22] + [3] * 6),
    # TradingView never fills these two: 2.5 is the order's limit, too, and
    # twice the high is its stop.
    ("na = input.float(2.5)\n" + BUY_AND_CLOSE, [0] * 18),
    ("enter(float na) =>\n"
     "    if bar_index == 10\n"
     '        strategy.entry("r", strategy.long)\n'
     "    na / 2\n"
     "half = enter(high * 2)\n",
     [0] * 18),
    ("if bar_index == 10\n    na = close\n    " + BUY, [0] * 11 + [22] * 7),
    ("enter() =>\n    na = close\n    " + BUY + "    na\nif bar_index == 10\n    enter()\n",
     [0] * 11 + [22] * 7),
    ("if bar_index == 10\n    for na = 2 to 2\n        " + BUY, [0] * 11 + [2] * 7),
    # A text is no quantity. This script always kept the order's default.
    ("pair() => [close, str.tostring(open)]\n[_, na] = pair()\n" + BUY_AND_CLOSE,
     [0] * 11 + [1] + [0] * 6),
])
def test_an_order_takes_the_numbers_it_leaves_out_from_the_visible_na(body, position):
    source = ONE_UNIT + body + "total := strategy.position_size\n"
    assert _totals(source, "an order beside na") == position


def test_an_order_only_sees_names_in_scope_at_the_call():
    source = ONE_UNIT + (
        "kept = 0.0\n"
        "for na = 1 to 3\n"
        "    kept += na\n"
        "if close > open\n"
        "    na = close\n"
        "    kept += na\n"
        + BUY_AND_CLOSE +
        "na = open\n"
        "total := strategy.position_size + na - open\n"
    )
    # TradingView buys one unit after such a loop.
    assert _totals(source, "an order outside the block") == [0] * 11 + [1] + [0] * 6


def test_a_functions_own_na_reaches_an_order_outside_the_function():
    # TradingView never filled an order below functions with such variables.
    _assert_na_refusal(
        "half(float price) =>\n"
        "    |na = price / 2.0\n"
        "    na\n"
        "total := half(close)\n"
        'strategy.entry("r", strategy.long, qty = 1)\n',
        "PF-E2105",
        "TradingView accepts the name na for a variable, but then reads that "
        "variable wherever strategy.entry leaves out an argument, such as the limit.",
    )


def test_inline_declarations_end_at_the_next_arm_or_statement():
    source = HEADER + (
        "half(x) => na = x / 2.0, na\n"
        "float before = na\n"
        "picked = switch\n"
        "    close > open => na = half(close), na\n"
        "    => float(na)\n"
        "float after = na\n"
    )
    # Each comma continues the same block. The default arm starts another.
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    half, before, picked, after = program.body[-4:]
    assert isinstance(half.body[-1].expr, Identifier)
    assert isinstance(before.value, NaLiteral)
    assert isinstance(picked.value.cases[0][1][-1].expr, Identifier)
    assert isinstance(picked.value.default_body[-1].expr.args[0], NaLiteral)
    assert isinstance(after.value, NaLiteral)
