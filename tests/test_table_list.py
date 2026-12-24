"""Tables stand in creation order, one per chart position.

The counts and missing handles follow TradingView's rules for replacing,
moving and deleting a table. Each column starts at bar zero.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile, transpile_full
from tests._compile import compile_cpp, run_emitted_tu
from tests._e2e import reference_codegen, transpile_json
from tests._legacy_cpp import SETTER_STATUS, without_host_class_read
from tests._number_format_cpp import with_number_formatter
from tests._saved_state import without_saved_state
from tests._series_sma_oracle import per_bar_driver, per_bar_rows


HEADER = '//@version=6\nstrategy("tables", overlay = true)\n'
LEFT, CENTER, RIGHT, BOTTOM = (
    f"table.new(position.{place}, 1, 1)"
    for place in ("top_left", "top_center", "top_right", "bottom_left"))


@pytest.mark.parametrize("script, expected", [
    # The first is the oldest. Deleting the last one twice removes it once.
    pytest.param(f"""var table a = na
var table b = na
var table c = na
if bar_index == 0
    a := {LEFT}
    b := {CENTER}
    c := {RIGHT}
if bar_index == 1
    table.delete(table.all.first())
if bar_index == 2
    c.delete()
    c.delete()
living = table.all.size()
gone = (na(a) ? 100 : 0) + (na(b) ? 10 : 0) + (na(c) ? 1 : 0)
""", {"living": (3, 2, 1, 1), "gone": (0, 100, 101, 101)}, id="made and deleted"),
    # The third table replaces the first. The second stays until deleted.
    pytest.param(f"""var table second = na
before = table.all.size()
if bar_index == 0
    {LEFT}
if bar_index == 1
    second := {RIGHT}
if bar_index == 2
    {LEFT}
if bar_index == 3
    table.delete(second)
living = table.all.size()
""", {"before": (0, 1, 2, 2), "living": (1, 2, 2, 1)}, id="one at a place"),
    # Making and moving both displace a table. Moving frees the old place.
    # Moving in place and deleting a displaced table change nothing.
    pytest.param(f"""var table first = na
var table second = na
var table third = na
if bar_index == 0
    first := {LEFT}
    second := {LEFT}
if bar_index == 1
    third := {RIGHT}
    third.set_position(position.top_left)
if bar_index == 2
    {RIGHT}
if bar_index == 3
    first.delete()
    table.set_position(third, position.top_left)
living = table.all.size()
gone = (na(first) ? 100 : 0) + (na(second) ? 10 : 0) + (na(third) ? 1 : 0)
""", {"living": (1, 1, 2, 2), "gone": (101, 110, 110, 110)}, id="moved"),
    # The loop visits the tables present at entry, even when it deletes them.
    pytest.param("""corner = bar_index == 0 ? position.top_left : bar_index == 1 ? position.top_center : position.top_right
if bar_index < 3
    table.new(corner, 1, 1)
visits = 0
for [i, one] in table.all
    visits += na(one) ? 0 : i + 1
    if bar_index == 3
        table.delete(one)
remaining = array.size(table.all)
""", {"visits": (1, 3, 6, 6), "remaining": (1, 2, 3, 0)}, id="walked"),
    # Each bar removes the oldest. The saved size stays put and its first
    # handle is missing. Clearing a separate copy leaves both lists alone.
    pytest.param(f"""if bar_index == 0
    {LEFT}
    {CENTER}
    {RIGHT}
    {BOTTOM}
kept = table.all
copied = array.copy(table.all)
table.delete(table.all.first())
copied.clear()
held = kept.size() * 10 + (na(kept.first()) ? 1 : 0)
emptied = copied.size()
living = table.all.size()
""", {"held": (41, 31, 21, 11), "emptied": (0, 0, 0, 0), "living": (3, 2, 1, 0)},
                 id="kept and copied"),
    # Changing the array leaves the tables alone. Making the argument to
    # push adds a third table.
    pytest.param(f"""var table a = {LEFT}
var table b = {RIGHT}
if bar_index == 1
    array.clear(table.all)
if bar_index == 2
    table.all.pop()
if bar_index == 3
    table.all.push({BOTTOM})
living = table.all.size()
gone = na(a) or na(b) ? 1 : 0
""", {"living": (2, 2, 2, 3), "gone": (0, 0, 0, 0)}, id="changed"),
    # The copy is made once, after the first bar's two tables.
    pytest.param(f"""{LEFT}
table.new(bar_index == 0 ? position.top_center : position.top_right, 1, 1)
var before = table.all.copy()
held = before.size()
living = table.all.size()
""", {"held": (2, 2, 2, 2), "living": (2, 3, 3, 3)}, id="a lasting copy"),
    # The older one goes on the third bar and the other one moves up.
    pytest.param(f"""var table a = {LEFT}
var table b = {RIGHT}
if bar_index == 2
    table.delete(a)
place = table.all.indexof(b)
holds = array.includes(table.all, a) ? 1 : 0
""", {"place": (1, 1, 0, 0), "holds": (1, 1, 0, 0)}, id="searched"),
    # Made by a function, kept in an object and deleted through its field.
    pytest.param("""type Panel
    table view
make(string place) => table.new(place, 1, 1)
var Panel panel = Panel.new(na)
if bar_index == 1
    panel.view := make(position.top_right)
if bar_index == 3
    table.delete(panel.view)
shown = na(panel.view) ? 0 : 1
living = table.all.size()
""", {"shown": (0, 1, 1, 0), "living": (0, 1, 1, 0)}, id="in an object"),
    # The selected arm makes the table and consumes one column count. Both
    # calls use the same position.
    pytest.param("""var queue = array.from(1, 2, 3, 4)
table panel = if bar_index > 1
    table.new(position.top_left, queue.shift(), 1)
else
    na
shown = na(panel) ? 0 : 1
waiting = queue.size()
living = table.all.size()
""", {"shown": (0, 0, 1, 1), "waiting": (4, 4, 3, 2), "living": (0, 0, 1, 1)},
                 id="made in an arm"),
])
def test_the_list_holds_the_tables_there_are_now(script, expected):
    driver = per_bar_driver(tuple(expected), closes=(10, 11, 12, 13))
    output = run_emitted_tu(transpile(HEADER + script), driver, opt="-O0", label="table list")
    assert per_bar_rows(output, len(expected), 4) == list(zip(*expected.values()))


def test_a_copy_and_a_saved_list_survive_different_changes():
    # TradingView: emptying a copy leaves two tables. Deleting each handle
    # changes the next count, but the saved list still has both entries.
    source = HEADER + f"""{LEFT}
{RIGHT}
saved = table.all
copied = saved.copy()
before = copied.size()
copied.clear()
empty = copied.size()
standing = table.all.size()
table.delete(saved.first())
held = saved.size()
missing = na(saved.first()) ? 1 : 0
after = table.all.size()
table.delete(saved.first())
again = table.all.size()
table.delete(saved.last())
none_left = table.all.size()
{LEFT}
later = table.all.size()
"""
    names = ("before", "empty", "standing", "held", "missing", "after", "again", "none_left", "later")
    driver = per_bar_driver(names, closes=(10,))
    output = run_emitted_tu(transpile(source), driver, opt="-O0", label="table snapshots")
    assert per_bar_rows(output, len(names), 1) == [(2, 0, 2, 2, 1, 1, 1, 0, 1)]


@pytest.mark.parametrize("script, expected", [
    # Only the first bar finds a missing table. No list is read.
    pytest.param(f"""var table t = na
var int count = 0
if na(t)
    t := {LEFT}
    count += 1
""", {"count": (1, 1, 1, 1, 1)}, id="make once"),
    # A handle alone can observe displacement, deletion and recreation.
    pytest.param(f"""var table t = {LEFT}
var table u = {RIGHT}
if bar_index == 1
    table.set_position(table_id = u, position = position.top_left)
if bar_index == 2
    u.delete()
if bar_index == 3
    t := {LEFT}
if bar_index == 4
    {LEFT}
gone = (na(t) ? 10 : 0) + (na(u) ? 1 : 0)
""", {"gone": (0, 10, 11, 1, 11)}, id="missing without a list"),
    # The price is there on every bar, whatever tables stand.
    pytest.param(f"""missing(v) => na(v) ? 1 : 0
var table t = {LEFT}
if bar_index == 1
    t.delete()
gone = missing(t) * 10 + missing(close)
""", {"gone": (0, 10, 10, 10, 10)}, id="one function for a table and a price"),
    # The second bar deletes the table, the third one draws the line.
    pytest.param(f"""missing(v) => na(v) ? 1 : 0
var table t = {LEFT}
var line ln = na
if bar_index == 1
    t.delete()
if bar_index == 2
    ln := line.new(bar_index, low, bar_index, high)
gone = missing(t) * 10 + missing(ln)
""", {"gone": (1, 11, 10, 10, 10)}, id="one function for a table and a line"),
    # Clearing the cells leaves the table at its position.
    pytest.param(f"""var table t = {LEFT}
table.clear(t, 0, 0)
living = table.all.size()
missing = na(t) ? 1 : 0
""", {"living": (1, 1, 1, 1, 1), "missing": (0, 0, 0, 0, 0)}, id="clear cells"),
    # A visual call still evaluates its receiver exactly once per bar.
    pytest.param(f"""type Board
    table grid
    int calls
next(Board b) =>
    b.calls += 1
    b
var board = Board.new({LEFT}, 0)
next(board).grid.cell(0, 0, "x")
calls = board.calls
""", {"calls": (1, 2, 3, 4, 5)}, id="receiver of a field"),
])
def test_table_observations_across_five_bars(script, expected):
    driver = per_bar_driver(tuple(expected), closes=(10, 11, 12, 13, 14))
    output = run_emitted_tu(transpile(HEADER + script), driver, opt="-O0", label="table state")
    assert per_bar_rows(output, len(expected), 5) == list(zip(*expected.values()))


def test_a_script_method_wins_over_a_direct_read():
    # The method adds ten to the count. The built-in gets the actual two.
    source = HEADER + f"""method size(array<table> xs) => array.size(xs) + 10
{LEFT}
{RIGHT}
custom = table.all.size()
actual = array.size(table.all)
oldest = table.all.get(0)
table.delete(table.all.last())
remaining = na(oldest) ? 0 : array.size(table.all)
"""
    driver = per_bar_driver(("custom", "actual", "remaining"), closes=(10,))
    output = run_emitted_tu(transpile(source), driver, opt="-O0", label="table method")
    assert per_bar_rows(output, 3, 1) == [(12, 2, 1)]


def test_a_presence_check_precedes_a_later_argument_that_replaces_the_table():
    # Pine evaluates arguments in parameter order. The old handle is present
    # at the first argument, the new one inside the function.
    source = HEADER + f"""pair(bool was_missing, table made) =>
    (was_missing ? 10 : 0) + (na(made) ? 1 : 0)
old = {LEFT}
both = pair(na(old), {LEFT})
gone = na(old) ? 1 : 0
"""
    driver = per_bar_driver(("both", "gone"), closes=(10,))
    output = run_emitted_tu(transpile(source), driver, opt="-O0", label="table arguments")
    assert per_bar_rows(output, 2, 1) == [(0, 1)]


def test_only_cell_changes_are_visual_when_the_list_is_read():
    source = HEADER + f"""var table panel = {LEFT}
table.set_position(panel, position.top_center)
table.cell(panel, 0, 0, "x")
table.delete(panel)
living = table.all.size()
"""
    # Only the cell's appearance has no effect on the script's data.
    notes = transpile_full(source)["diagnostics"]
    assert [note.message for note in notes if note.code == "PF-W1508"] == [
        "table.cell(...) has no effect in PineForge backtests (visual only)."]


def test_request_payload_can_read_a_count_and_a_presence_test():
    # The request returns scalars, never a table or an array of tables.
    source = HEADER + f"""var table panel = {LEFT}
[count, missing] = request.security(syminfo.tickerid, "60", [table.all.size(), na(panel)])
if count > 0 and not missing
    strategy.entry("L", strategy.long)
"""
    compile_cpp(transpile(source), label="table observations in a request")


def test_display_only_table_keeps_the_same_cpp(tmp_path):
    # Compare the whole translation with the version before table lists.
    reference = reference_codegen("0d6ba3c780f29d1b7369adaa1f0547069b2a0727")
    assert reference is not None, "Restore the base commit for byte comparison."
    source = HEADER + f"""var table panel = {LEFT}
panel.cell(0, 0, str.tostring(close))
table.delete(panel)
observed = close
"""
    path = tmp_path / "strategy.pine"
    path.write_text(source, encoding="utf-8")
    before = transpile_json(path, root=reference, order_forms=True)
    assert before["ok"], before["diagnostics"]
    after = transpile_json(path, order_forms=True)
    assert after["ok"], after["diagnostics"]
    # The text that writes numbers is the converter's own of today in both: its rows stand in
    # test_tv_number_format_rounding.py and test_str_format_patterns.py.
    expected = with_number_formatter(before["cpp"], reference)
    # expectation corrected: the whole text -> the text without what a live run saves of the
    # script, because that changes nothing it computes (tests/_saved_state.py).
    # expectation corrected: the receipt's whole list -> the list without the host class,
    # because it is written from the headers now and names the class itself.
    after_cpp = without_host_class_read(without_saved_state(after["cpp"]))
    assert after_cpp.replace(SETTER_STATUS, "", 1) == expected
