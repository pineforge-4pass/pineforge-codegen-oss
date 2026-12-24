"""An argument that changes something runs, also where its value has no use.

A table has no C++ value, a drawing keeps its place but no colour or tooltip,
and an order has no alert. The values of such arguments are dropped, never what
their calls do.
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_table_receiver_types import DRIVER, HEADER


# Three bars take three of the four values, if every bar runs the argument.
QUEUE = "var queue = array.from(5.0, 6.0, 7.0, 8.0)\n"
PANEL = "var panel = table.new(position.top_right, 1, 1)\n"
TEXT = "str.tostring(queue.shift())"
COUNT = "int(queue.shift())"
BOARD = "type Board\n    table grid\n    int rows\n"
COPY_PRICE = "line.get_y1(original.copy())"


def _observe(body: str) -> str:
    return run_emitted_tu(
        transpile(HEADER + body), DRIVER, opt="-O0", label="unread arguments",
    ).strip()


@pytest.mark.parametrize("use", [
    pytest.param(PANEL + f"table.cell(panel, 0, 0, str.tostring({COPY_PRICE}))\n", id="table"),
    pytest.param(f"box.new(0, high, 1, low, text = str.tostring({COPY_PRICE}))\n", id="box text"),
    pytest.param(f'strategy.entry("L", strategy.long, alert_message = str.tostring({COPY_PRICE}))\n',
                 id="order"),
    pytest.param(f"plot({COPY_PRICE})\n", id="plot"),
])
def test_a_drawing_copy_survives_an_unread_argument(use):
    # One original and one copy on each of the three bars.
    body = f"var original = line.new(0, 10.0, 1, 11.0)\n{use}observed = line.all.size()\n"
    assert _observe(body) == "4"


def test_a_copy_of_a_line_read_from_a_fill_still_draws():
    # Two lines bound the fill. Each cell update adds one copy of its upper line.
    assert _observe(PANEL + """var upper = line.new(0, 10.0, 1, 11.0)
var lower = line.new(0, 8.0, 1, 9.0)
var band = linefill.new(upper, lower, color.blue)
table.cell(panel, 0, 0, str.tostring(line.get_y1(linefill.get_line1(band).copy())))
observed = line.all.size()
""") == "5"


@pytest.mark.parametrize("call, left", [
    pytest.param(f"table.cell(panel, 0, 0, {TEXT})\n", "1", id="function"),
    pytest.param("table.cell(panel, 0, 0, str.tostring(array.shift(queue)))\n", "1",
                 id="array function"),
    pytest.param(f"panel.cell(0, 0, {TEXT})\n", "1", id="method"),
    pytest.param(f"show(table t) =>\n    t.clear(0, 0)\n    t.cell(0, 0, {TEXT})\nshow(panel)\n",
                 "1", id="last line"),
    pytest.param(f"show(table t, bool up) =>\n    if up\n        t.cell(0, 0, {TEXT})\n"
                 "show(panel, close > 0)\n", "1", id="arm"),
    pytest.param(f"other = table.new(position.top_right, 1, {COUNT})\n", "1", id="declaration"),
    pytest.param(f"var table other = table.new(position.top_right, 1, {COUNT})\n", "3",
                 id="var declaration"),
    pytest.param(f"{BOARD}board = Board.new(rows = 2)\n"
                 f"board.grid := table.new(position.top_right, 1, {COUNT})\n", "1", id="field"),
    pytest.param(f"{BOARD}board = Board.new(table.new(position.top_right, 1, {COUNT}), 2)\n",
                 "1", id="constructor"),
    pytest.param("made() =>\n    queue.shift()\n    table.new(position.top_right, 1, 1)\n"
                 'made().cell(0, 0, "x")\n', "1", id="receiver"),
    # The closes are 101, 102 and 103. That an arm runs its argument is
    # recorded on TradingView, for a declaration.
    pytest.param(f"table other = if close > 101\n    table.new(position.top_right, 1, {COUNT})\n",
                 "2", id="arm of a declaration"),
    pytest.param(f"panel := switch\n    close > 102 => table.new(position.top_right, 1, {COUNT})\n"
                 "    => na\n", "3", id="arm of an assignment"),
    pytest.param(f"{BOARD}board = Board.new(rows = 2)\nboard.grid := if close > 101\n"
                 f"    table.new(position.top_right, 1, {COUNT})\n", "2", id="arm for a field"),
])
def test_a_table_call_runs_its_arguments(call, left):
    assert _observe(QUEUE + PANEL + call + "observed = queue.size()\n") == left


@pytest.mark.parametrize("declared, missing", [
    pytest.param("table other = if close > 101\n    table.new(position.top_right, 1, 1)\n", "1",
                 id="on each bar"),
    pytest.param("var table other = if close > 100\n    table.new(position.top_right, 1, 1)\n", "0",
                 id="once"),
    pytest.param("var table other = if close > 101\n    table.new(position.top_right, 1, 1)\n", "3",
                 id="once and no arm"),
])
def test_na_tells_whether_an_arm_made_the_table(declared, missing):
    # Bars without a table, of the three with the closes 101, 102 and 103.
    count = "var missing = 0\nif na(other)\n    missing += 1\nobserved = missing\n"
    assert _observe(declared + count) == missing


def test_an_object_takes_a_table():
    assert _observe(f"{BOARD}{PANEL}board = Board.new(panel, 2)\nobserved = board.rows\n") == "2"


@pytest.mark.parametrize("call", [
    pytest.param(f'label.new(bar_index, high, "x", tooltip = {TEXT})\n', id="label"),
    pytest.param("line.new(0, low, 1, high, style = queue.shift() > 0 ? "
                 "line.style_dashed : line.style_solid)\n", id="line style"),
    pytest.param("label.new(bar_index, high, size = queue.shift() > 0 ? "
                 "size.small : size.large)\n", id="label size"),
    pytest.param(f"box.new(0, high, 1, low, text = {TEXT})\n", id="box text"),
    pytest.param(f"line.new(bar_index, low, bar_index, high, width = {COUNT})\n", id="line"),
    pytest.param(f"box.new(bar_index, high, bar_index, low, border_width = {COUNT})\n", id="box"),
    pytest.param("linefill.new(line.new(0, low, 1, low), line.new(0, high, 1, high), "
                 "color = color.new(color.red, queue.shift()))\n", id="linefill"),
    pytest.param(f"label.new(chart.point.now(high), tooltip = {TEXT})\n", id="label at a point"),
])
def test_a_drawing_runs_its_style_arguments(call):
    assert _observe(QUEUE + call + "observed = queue.size()\n") == "1"


@pytest.mark.parametrize("call", [
    pytest.param(f'strategy.entry("L", strategy.long, alert_message = {TEXT})\n', id="entry"),
    pytest.param(f'strategy.order("L", strategy.long, alert_message = {TEXT})\n', id="order"),
    pytest.param(f'strategy.exit("X", "L", limit = high, alert_profit = {TEXT})\n', id="exit"),
    pytest.param(f'strategy.close("L", alert_message = {TEXT})\n', id="close"),
    pytest.param(f"strategy.close_all(alert_message = {TEXT})\n", id="close_all"),
])
def test_an_order_runs_its_alert_arguments(call):
    assert _observe(QUEUE + call + "observed = queue.size()\n") == "1"


@pytest.mark.parametrize("body, expected", [
    # The label stands at the value the queue starts with on the third bar.
    pytest.param(f'{QUEUE}mark = label.new(bar_index, queue.first(), "x", tooltip = {TEXT})\n'
                 "observed = mark.get_y()\n", "7", id="drawing"),
    # The first bar enters with its first name and writes the second one.
    pytest.param('var names = array.from("a", "b", "c", "d", "e", "f")\n'
                 "strategy.entry(names.shift(), strategy.long, alert_message = names.shift())\n"
                 "observed = strategy.position_entry_name\n", "a", id="order"),
    # The name comes before the alert, in whatever order the script writes them.
    pytest.param('var names = array.from("a", "b", "c", "d", "e", "f")\n'
                 "strategy.entry(alert_message = names.shift(), id = names.shift(), "
                 "direction = strategy.long)\n"
                 "observed = strategy.position_entry_name\n", "a", id="order by name"),
    pytest.param("var seen = array.new_string()\n"
                 "note(string s) =>\n    seen.push(s)\n    s\n"
                 f'{PANEL}table.cell(panel, 0, 0, tooltip = note("tip"), text = note("text"))\n'
                 "observed = seen.first()\n", "text", id="table by name"),
])
def test_arguments_run_in_the_order_of_the_parameters(body, expected):
    assert _observe(body) == expected
