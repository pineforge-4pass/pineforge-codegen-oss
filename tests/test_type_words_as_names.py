"""A script may name its own things ``float``, ``int``, ``bool`` or ``string``.

Recorded on TradingView: a strategy runs for each of these words in each place
below (a default, a title and ``var`` without a type for one or two of them).
So does one with a function named ``strategy`` or ``indicator``.
"""

import pytest

from pineforge_codegen import transpile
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


@pytest.mark.parametrize("place", PLACES)
def test_the_word_names_what_the_script_declares(place):
    text, added = PLACES[place]
    words = WORDS + ("strategy", "indicator") if place == "function" else WORDS
    source = HEADER + "".join(
        text.format(word=word, n=n) for n, word in enumerate(words, 1))

    output = run_emitted_tu(
        transpile(source), oracle.per_bar_driver(("total",)), opt="-O0", label=place)
    assert oracle.column(oracle.per_bar_rows(output, 1)) == [
        sum(added(Bar(index), n) for n in range(1, len(words) + 1))
        for index in range(oracle.BARS)
    ]
