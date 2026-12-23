"""Pine v6: matrix.remove_row and matrix.remove_col return the cells they remove."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests._compile import run_emitted_tu
from tests.test_requested_loop_state import HOURS, _request_run


HEADER = '//@version=6\nstrategy("Removed cells")\n'
DRIVER = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bars[] = {{1, 4, 1, 3, 10, 0}, {3, 8, 2, 6, 10, 900000}};
    strategy.run(bars, 2, "15", "15");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    std::cout << strategy.observed << '\n';
}
"""


@pytest.mark.parametrize("element", ["float", "int", "bool", "string", "color", "line", "Cell"])
def test_removed_cells_have_the_same_array_type_as_the_originals(element):
    source = HEADER + f"""type Cell
    int value
m = matrix.new<{element}>(2, 2)
before = m.row(0)
gone = m.remove_row(0)
column = matrix.remove_col(m, 0)
"""
    types = Analyzer(Parser(Lexer(source).tokenize(), source=source).parse()).analyze().collection_types
    assert types["before"].kind == "array"
    assert types["before"].element == types["m"].element
    assert types["gone"] == types["column"] == types["before"]


@pytest.mark.parametrize("element, fill, other, read", [
    ("float", "1.0", "close", "gone.max() == before.max() and array.sum(gone) == before.sum()"),
    ("int", "1", "5000000000", "gone.get(1) == before.get(1) and gone.get(1) > 2147483647"),
    ("string", '"first"', '"second"', "gone.get(1) == before.get(1)"),
    ("Cell", "Cell.new(1)", "Cell.new(2)", "kept.value == original.value"),
])
def test_removing_the_last_row_returns_what_row_read(element, fill, other, read):
    # The reference manual defines the result as the row before removal.
    body = "type Cell\n    int value\n" if element == "Cell" else ""
    body += f"""m = matrix.new<{element}>(1, 2, {fill})
m.set(0, 1, {other})
before = m.row(0)
gone = m.remove_row(0)
"""
    if element == "Cell":
        body += "kept = gone.get(1)\noriginal = before.get(1)\n"
    body += f"observed = m.rows() == 0 and gone.size() == before.size() and {read}\n"
    assert run_emitted_tu(transpile(HEADER + body), DRIVER, opt="-O0", label=element) == "1\n"


def test_each_call_returns_its_own_column_in_row_order():
    body = """take(matrix<float> m) => matrix.remove_col(id=m, column=0)
total(array<float> cells) =>
    float result = 0.0
    for x in cells
        result += x
    result
m = matrix.new<float>(2, 2, close)
m.set(1, 0, open)
m.set(0, 1, high)
left = m.col(0)
right = m.col(1)
first = take(m)
second = take(m)
observed = m.columns() == 0 and first.get(1) == left.get(1) and total(first) == left.sum() and total(second) == right.sum()
"""
    assert run_emitted_tu(transpile(HEADER + body), DRIVER, opt="-O0", label="two columns") == "1\n"


def test_receiver_and_index_run_once_in_order():
    body = """var calls = array.new<int>()
make() =>
    calls.push(1)
    matrix.new<float>(1, 1, close)
place() =>
    calls.push(2)
    0
gone = matrix.remove_row(make(), place())
observed = calls.size() == 4 and calls.get(2) == 1 and calls.get(3) == 2 and gone.get(0) == close
"""
    # Two calls on each of the driver's two bars, receiver before index.
    assert run_emitted_tu(transpile(HEADER + body), DRIVER, opt="-O0", label="call order") == "1\n"


def test_removal_keeps_the_previous_matrix():
    body = """m = matrix.new<float>(2, 1, close)
m.set(0, 0, open)
gone = m.remove_row(0)
observed = bar_index > 0 and (m[1]).get(0, 0) == close[1] and gone.get(0) == open
"""
    # The row left on the previous bar holds its close.
    assert run_emitted_tu(transpile(HEADER + body), DRIVER, opt="-O0", label="matrix history") == "1\n"


@pytest.mark.parametrize("element, value, offset", [
    ("float", "close", 0),
    ("int", "5000000000 + int(close)", 5000000000),
])
def test_removed_column_uses_the_requested_bars(element, value, offset):
    source = HEADER + f"""part() =>
    m = matrix.new<{element}>(2, 2, 0)
    m.set(1, 0, {value})
    gone = matrix.remove_col(m, 0)
    float(gone.get(1)) - {offset}.0 + m.columns()
row = request.security(syminfo.tickerid, "60", part(), lookahead=barmerge.lookahead_on)
plot(row)
"""
    lines = _request_run(source, "closed", "column on requested bars").splitlines()
    # The removed cell holds the hour's close and one column remains.
    assert [float(value) for _, _, complete, _, value in map(str.split, lines)
            if complete == "1"] == [hour[-1] + 1 for hour in HOURS]


def test_standalone_removals_do_not_read_the_cells():
    cpp = transpile(HEADER + """m = matrix.new<float>(2, 2)
m.remove_row(0)
matrix.remove_col(m, 0)
""")
    assert "m.remove_row((int)(0));" in cpp and "m.remove_col((int)(0));" in cpp
    assert ".row(" not in cpp and ".col(" not in cpp


def test_bad_index_keeps_the_removal_error():
    source = HEADER + """m = matrix.new<float>(1, 1, close)
if close > 1
    gone = m.remove_row(1)
    plotSize = gone.size()
else
    m.remove_row(1)
"""
    driver = r"""
#include <iostream>
int main() {
    for (double close : {1.0, 2.0}) {
        GeneratedStrategy strategy;
        Bar bar{close, close, close, close, 1, 0};
        strategy.run(&bar, 1);
        std::cout << strategy.last_error() << '\n';
    }
}
"""
    direct, used = run_emitted_tu(transpile(source), driver, opt="-O0", label="bad row").splitlines()
    assert direct and used == direct
