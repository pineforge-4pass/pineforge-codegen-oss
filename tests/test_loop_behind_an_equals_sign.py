"""``x = for i = 0 to 3`` gives x what the last line of the loop left.

Pine writes a loop behind ``=`` and ``:=`` as it writes an ``if`` there. The value is
the one that TradingView's recorded scripts show for a loop at the end of a function
(``test_e2e_function_tail_value.py``): the last line's, from the last pass that reached
that line, and ``na`` where none did.
"""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import run_emitted_tu
from tests._series_sma_oracle import per_bar_driver

HEADER = """//@version=6
strategy("a loop behind an equals sign")
type Cell
    float v
"""

# The second and last bar closes at 5, the first one at 2.
CLOSES = (2.0, 5.0)

NUMBERS = """passes = for i = 1 to 3
    i * 10
stopped = for i = 1 to 5
    if i == 3
        break
    i * 10
skipped = for i = 1 to 3
    if i == 3
        continue
    i * 10
walked = for price in array.from(1.0, 4.0, 2.0)
    price * 2
placed = for [index, price] in array.from(5.0, 7.0)
    index * 100 + price
count = 0
counted = while count < 4
    count += 1
    count * 2
never = while bar_index < 0
    1.0
nested = for i = 1 to 2
    for j = 1 to 3
        i * 10 + j
"""
NUMBER_READS = {
    "passes": "30",  # 3 * 10
    "stopped": "20",  # the second pass, 2 * 10
    "skipped": "20",
    "walked": "4",  # 2.0 * 2
    "placed": "107",  # 1 * 100 + 7
    "counted": "8",  # 4 * 2
    "na(never) ? 1 : 0": "1",
    "nested": "23",  # 2 * 10 + 3
}

NAMES = """int whole = for i = 1 to 3
    i * 2
float part = for i = 1 to 3
    i / 2.0
written = 0.0
written := for i = 1 to 3
    i * 100.0
var once = for i = 1 to 3
    i * close
twice = for i = 1 to 2
    i * close
inside(int n) =>
    best = for i = 1 to n
        i * 3
    best + 1
"""
NAME_READS = {
    "whole": "6",  # 3 * 2
    "part": "1.5",  # 3 / 2
    "written": "300",
    "once": "6",  # 3 * 2, from the first bar
    "twice[1]": "4",  # 2 * 2, from the bar before
    "inside(4)": "13",  # 4 * 3 + 1
}

TUPLES = """[one, two] = for i = 1 to 3
    [i * 1.5, i * 2]
[_, last] = for price in array.from(6.0, 8.0)
    half = price / 2
    [price, half]
"""
TUPLE_READS = {
    "one": "4.5",  # 3 * 1.5
    "two": "6",  # 3 * 2
    "last": "4",  # 8 / 2
}

WORDS = """word = for i = 1 to 2
    "pass" + str.tostring(i)
found = for price in array.from(1.0, 2.0)
    price == 2.0
"""
WORD_READS = {
    'word == "pass2" ? 1 : 0': "1",
    'str.tostring(found) == "true" ? 1 : 0': "1",
}

OBJECTS = """mark = for i = 10 to 12
    line.new(i, 1.0, i + 1, 1.0)
named = for i = 20 to 22
    one = line.new(i, 1.0, i + 1, 1.0)
    one
cell = for i = 1 to 3
    Cell.new(i * 1.5)
"""
OBJECT_READS = {
    "line.get_x1(mark)": "12",
    "line.get_x1(named)": "22",
    "cell.v": "4.5",  # 3 * 1.5
}

LISTS = """list = for i = 1 to 3
    array.from(i * 1.0, i * 2.0)
"""
LIST_READS = {"list.get(1)": "6"}  # 3 * 2


@pytest.mark.parametrize("script, reads", [
    pytest.param(NUMBERS, NUMBER_READS, id="numbers"),
    pytest.param(NAMES, NAME_READS, id="names"),
    pytest.param(TUPLES, TUPLE_READS, id="tuples"),
    pytest.param(WORDS, WORD_READS, id="text-and-yes-or-no"),
    pytest.param(OBJECTS, OBJECT_READS, id="drawings-and-objects"),
    pytest.param(LISTS, LIST_READS, id="lists"),
])
def test_a_variable_takes_what_the_loop_left(script, reads):
    names = [f"seen{place}" for place in range(len(reads))]
    script += "".join(f"{name} = {read}\n" for name, read in zip(names, reads))
    output = run_emitted_tu(
        transpile(HEADER + script), per_bar_driver(names, closes=CLOSES),
        opt="-O0", label="a loop behind an equals sign")
    assert dict(zip(reads, output.splitlines()[-1].split(), strict=True)) == reads


@pytest.mark.parametrize("script, line, col", [
    pytest.param('x = for i = 0 to 2\n    log.info("a")\n', 5, 5, id="nothing-left"),
    pytest.param("x = close > 0 ? for i = 0 to 2\n    i\n", 5, 17, id="inside-a-choice"),
])
def test_a_loop_without_a_value_or_a_place_stays_refused(script, line, col):
    with pytest.raises(CompileError) as caught:
        transpile(HEADER + script)
    diagnostic, = caught.value.diagnostics
    assert (diagnostic.code, diagnostic.args) == (
        "PF-E0037", {"token_type": "FOR", "token": "for"})
    assert (diagnostic.location.line, diagnostic.location.col) == (line, col)
