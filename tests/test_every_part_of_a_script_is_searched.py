"""The emitter's searches visit every part of a script: also the parts of a tuple, the start, the
end and the step of a ``for`` and the list of a ``for ... in``.

A search that passed over them took a wrong decision without a word: a list was filled before the
number that its loop counts to was calculated, a second name of a list stood for a copy, and an
object of an earlier bar showed the list of this bar.
"""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.helpers import NamingHelper
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.limits import iter_ast_nodes
from pineforge_codegen.parser import Parser
from tests._compile import run_emitted_tu
from tests._series_sma_oracle import per_bar_driver, per_bar_rows

HEAD = '//@version=6\nstrategy("Every part of a script")\n'

EVERY_KIND = HEAD + """\
enum Side
    up = "Up"
    down
type Held
    int count = 3
    array<int> list
method size(Held this, int more = 1) => this.count + more
pair(x) => [x + 1, x[1]]
var kept = array.from(1, 2)
held = Held.new(list = kept)
held.count += 1
for i = held.size() to kept.size() + 1 by math.max(1, 2)
    kept.push(i)
for [place, value] in kept.copy()
    if value > place
        break
    else
        continue
while kept.size() > 3
    kept.pop()
[one, two] = switch
    close > open and not na(close) => pair(-close)
    => [close, open]
three = close > open ? one : two
"""


def test_the_walk_reaches_every_node():
    program = Parser(Lexer(EVERY_KIND).tokenize(), source=EVERY_KIND).parse()
    walked = {id(node) for node in NamingHelper()._walk_ast(program)}
    passed_over = [node for node, _depth in iter_ast_nodes(program) if id(node) not in walked]
    assert passed_over == []


# name -> (the lines, what ``got`` is on the third bar)
SEARCHES = {
    # The list is made on the first bar, where n is 3.
    "a-loop-counts-to-a-number-of-the-lines-above": ("""\
n = bar_index + 3
made() =>
    xs = array.new<int>()
    for i = 1 to n
        xs.push(i)
    xs
var list = made()
got = list.size()
""", 3),
    # base has 3 elements, one goes, and the copy is made of the 2 that are left.
    "a-list-changed-in-a-tuple": ("""\
var base = array.from(1, 2, 3)
[last, one] = if close > 0
    [base.pop(), 1]
else
    [base.pop(), 2]
var later = base.copy()
got = later.size()
base.push(4)
""", 2),
    # Each bar adds an element, and the function takes one out: 3 stay.
    "a-second-name-of-a-list-in-a-tuple": ("""\
var base = array.from(1, 2, 3)
take(array<int> given) =>
    xs = given
    [xs.pop(), 1]
base.push(2)
[last, one] = take(base)
got = base.size()
""", 3),
    # The object of the second bar holds the 2 elements of that bar.
    "an-earlier-object-in-a-tuple": ("""\
type Held
    array<int> list
var live = array.new<int>()
live.push(bar_index)
held = Held.new(live)
[before, one] = if bar_index > 0
    [held[1], 1]
else
    [held, 1]
got = before.list.size()
""", 2),
}


@pytest.mark.parametrize("name", SEARCHES)
def test_a_search_sees_what_stands_in_a_tuple_or_a_loops_header(name):
    lines, expected = SEARCHES[name]
    out = run_emitted_tu(
        transpile(HEAD + lines), per_bar_driver(("got",), closes=(10, 11, 12)), opt="-O0",
        label=f"a search: {name}")
    assert per_bar_rows(out, 1, bars=3)[-1] == (expected,)
