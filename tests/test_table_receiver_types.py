"""A method call belongs to the type of its receiver, whatever its name.

A table has no C++ value, so its methods are dropped. Another value that shares
a table's name, or the name of a drawing namespace, keeps its own methods.
"""

import pytest

from pineforge_codegen import transpile, transpile_full
from tests._compile import run_emitted_tu


HEADER = '//@version=6\nstrategy("table receivers")\n'
DRIVER = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    pineforge::Bar bars[] = {
        {100.0, 104.0, 99.0, 101.0, 10.0, 1743466500000LL},
        {101.0, 105.0, 98.0, 102.0, 11.0, 1743467400000LL},
        {102.0, 106.0, 97.0, 103.0, 12.0, 1743468300000LL},
    };
    strategy.run(bars, 3);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 2;
    }
    std::cout << strategy.observed << '\n';
}
'''

# ``t`` is a table in ``show`` and an array everywhere else.
SHARED_NAME = '''show(table t) =>
    t.cell(0, 0, "x")
var t = array.from(1.0, 2.0)
'''
NAMESPACE_NAMES = ("size", "position", "chart", "display", "table", "polyline")
NAMESAKES = (
    "".join(f"var {name} = array.new<float>()\n{name}.push(close)\n" for name in NAMESPACE_NAMES)
    + "observed = " + " + ".join(f"{name}.size()" for name in NAMESPACE_NAMES) + "\n"
)


def _observe(body: str) -> str:
    return run_emitted_tu(
        transpile(HEADER + body), DRIVER, opt="-O0", label="table receivers",
    ).strip()


@pytest.mark.parametrize("body, expected", [
    # TradingView accepts the typed declaration and reads a missing table
    # in each spelling, including across a function call.
    pytest.param("table value = table(na)\nobserved = na(value)\n", "1", id="typed"),
    pytest.param("value = table(x = na)\nobserved = na(value)\n", "1", id="named"),
    pytest.param("observe(table value) => na(value) ? 11 : 12\n"
                 "observed = observe(table(na))\n", "11", id="argument"),
    pytest.param("make() => table(na)\nvalue = make()\nobserved = na(value)\n",
                 "1", id="result"),
])
def test_a_missing_table_stays_missing(body, expected):
    assert _observe(body) == expected


def test_a_table_is_missing_until_it_is_created():
    # One digit per bar: missing on the first, made on the second, kept on the third.
    assert _observe("""var table t = na
if bar_index == 1
    t := table.new(position.top_right, 1, 1)
var observed = 0
observed := observed * 10 + (na(t) ? 1 : 0)
""") == "100"


def test_na_of_a_numeric_namesake_leaves_the_table_inert():
    source = HEADER + """missing(float panel) => na(panel)
var table panel = na
observed = missing(close)
"""
    # The helper tests a price. A purely visual assignment emits no C++.
    assignment = "panel := table.new(position.top_right, 1, 1)\n"
    assert transpile(source + assignment) == transpile(source)


def test_a_table_constructor_supplies_the_selected_value():
    # The first bar selects the missing table. Each later bar makes one.
    assert _observe("""choose(bool create) =>
    if create
        table.new(position.top_right, 1, 1)
    else
        table(na)
value = choose(bar_index > 0)
var observed = 0
observed := observed * 10 + (na(value) ? 1 : 0)
""") == "100"


def test_a_missing_table_survives_storage():
    # Both slots start missing. Filling just the field leaves the array missing.
    assert _observe("""type Board
    table panel
board = Board.new()
panels = array.new<table>(1)
empty = na(board.panel) and na(panels.get(0))
board.panel := table.new(position.top_right, 1, 1)
observed = empty and not na(board.panel) and na(panels.get(0))
""") == "1"


@pytest.mark.parametrize("use, expected", [
    pytest.param("t.push(close)\nobserved = t.size() + 0\n", "5", id="statement"),
    pytest.param("observed = t.size()\n", "2", id="declaration"),
    pytest.param("var observed = 0\nobserved := t.size()\n", "2", id="assignment"),
    pytest.param("held(array<float> t) => t.size()\nobserved = held(t)\n", "2",
                 id="function result"),
    pytest.param("observed = if close > 0\n    t.size()\nelse\n    0\n", "2", id="arm"),
])
def test_an_array_that_shares_a_tables_name_keeps_its_methods(use, expected):
    assert _observe(SHARED_NAME + use) == expected


def test_methods_on_a_table_and_on_an_array_share_a_receiver_name():
    # The last two closes: 102 + 103.
    assert _observe('''method row(table this, int r) => this.cell(0, r, "x")
method add(array<float> this, float v) =>
    if this.size() > 1
        this.shift()
    this.push(v)
var panel = table.new(position.top_right, 1, 1)
var values = array.new<float>()
values.add(close)
panel.row(0)
observed = values.sum()
''') == "205"


def test_a_scripts_method_on_a_table_runs():
    assert _observe('''var rows = array.new<int>()
method row(table this, int r) =>
    rows.push(r)
    this.cell(0, r, "x")
var panel = table.new(position.top_right, 1, 1)
panel.row(7)
observed = rows.sum()
''') == "21"


def test_arrays_named_like_a_namespace_keep_their_methods():
    assert _observe(NAMESAKES) == "18"


def test_an_object_parameter_named_like_a_namespace_keeps_its_methods():
    assert _observe('''type Book
    array<float> fills
    float last
method update(Book this, float v) =>
    this.last := v
track(Book position, float v) =>
    position.update(v)
    position.fills.push(v)
var book = Book.new(array.new<float>(), 0.0)
track(book, close)
observed = book.fills.size() * 1000 + book.last
''') == "3103"


def test_an_array_named_like_a_namespace_draws_nothing():
    notes = transpile_full(HEADER + NAMESAKES)["diagnostics"]
    assert not [note.message for note in notes if note.code == "PF-W1508"]


@pytest.mark.parametrize("use", [
    pytest.param("type Board\n    table grid\n    int rows\n"
                 "var board = Board.new(rows = 2)\nboard.grid := panel\n"
                 'board.grid.cell(0, 0, "x")\nobserved = board.rows\n', id="field"),
    pytest.param('other = panel\nother.cell(0, 0, "x")\nobserved = 2\n', id="alias"),
])
def test_a_table_is_known_by_its_type_not_by_its_declaration(use):
    panel = "var table panel = table.new(position.top_right, 1, 1)\n"
    assert _observe(panel + use) == "2"


@pytest.mark.parametrize("body, expected", [
    pytest.param('show(table t) => t.cell(0, 0, "x")\n'
                 "var panel = table.new(position.top_right, 1, 1)\n"
                 "show(panel)\nobserved = close\n", "103", id="table"),
    # The first point of the line stands at the high of the last bar.
    pytest.param("method top(line this) => this.get_y1()\n"
                 "mark = line.new(bar_index, high, bar_index, low)\n"
                 "observed = mark.top()\n", "106", id="line"),
])
def test_a_method_call_is_the_whole_body_of_a_function(body, expected):
    assert _observe(body) == expected


def test_a_method_on_a_shared_name_still_takes_visual_constants():
    # ``this`` is a box as well, and ``position`` a namespace: both calls add
    # the close (306 in three bars). The box adds the last high, 106.
    assert _observe('''type Note
    float total
method topOf(box this) =>
    na(this) ? 0.0 : this.get_top()
method add(Note this, float v, string side) =>
    this.total += v
    this.total
method addLeft(Note this, float v) =>
    this.add(v, text.align_left)
    this.total
addRight(Note position, float v) =>
    position.add(v, text.align_right)
    position.total
var note = Note.new(0.0)
note.addLeft(close)
addRight(note, close)
area = box.new(bar_index, high, bar_index + 1, low)
observed = note.total + area.topOf()
''') == "718"


def test_a_helper_that_nobody_calls_still_converts():
    # No call that runs gives the parameters a type, and nothing runs the bodies.
    assert _observe('''var panel = table.new(position.top_right, 1, 1)
var line trend = na
note(panel, txt) => panel.cell(0, 0, txt, text_halign = text.align_left)
noteAll(board) => note(board, "x")
extended(trend) => trend.set_extend(extend.both)
observed = close
''') == "103"


def test_the_methods_of_a_table_stay_dropped():
    source = HEADER + '''method row(table this, int r) => this.cell(0, r, "x")
show(table t) =>
    t.cell(0, 0, "x")
    t.merge_cells(0, 0, 0, 0)
var table panel = table.new(position.top_right, 1, 1)
panel.cell(0, 0, "x")
panel.set_bgcolor(color.red)
panel.row(0)
show(panel)
observed = close
'''
    # The constructor has its note; a dropped method adds none.
    assert [note.message for note in transpile_full(source)["diagnostics"]
            if note.code == "PF-W1508"] == [
        "table.new(...) has no effect in PineForge backtests (visual only).",
    ]
    cpp = transpile(source)
    assert ".cell(" not in cpp and "merge_cells" not in cpp and "set_bgcolor" not in cpp
    assert run_emitted_tu(cpp, DRIVER, opt="-O0", label="dropped table methods").strip() == "103"
