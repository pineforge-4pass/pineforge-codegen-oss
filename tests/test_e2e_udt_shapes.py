"""Objects of a user-defined type in a map, in a matrix and in a field.

Three synthetic scripts (``fixtures/udt_shapes_tv``) hold objects of a
user-defined type where no fixture held them before: as the values of a
``map<string, T>`` and a ``map<int, T>`` (``ushape_map_values``), as the
elements of a ``matrix<T>`` (``ushape_matrix_elements``), and as a field
typed as another user-defined type inside a ``var`` object
(``ushape_nested_field``). Each script stores its objects, gets them back,
updates a field through the object it got and reads the fields again; each
close's comment spells what the script read on that bar, for a later
TradingView capture.

The map and matrix fixtures check typed handles; the nested field fixture
checks reads through both arenas. A separate pair of scripts compares map
bindings and record fields across fill recalculations on synthetic bars.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pineforge_codegen import transpile
from tests._compile import compile_cpp, skip_if_no_engine_lib
from tests._e2e import (
    Build, build_strategy_library, chart_feed_head, closed_trades, engine_root,
    execute_all, ok, skip_unless_e2e_env,
)
from tests._security_tapes import source

FIXTURES = Path(__file__).parent / "fixtures" / "udt_shapes_tv"
MATRIX_ELEMENTS = "ushape_matrix_elements"
NESTED_FIELD = "ushape_nested_field"
RUNS = (MATRIX_ELEMENTS, NESTED_FIELD)


def test_record_map_fixture_transpiles():
    cpp = transpile(source("ushape_map_values", FIXTURES))
    assert "PineMap<std::string, ::pfudt::pf_safe_Slot> byName;" in cpp
    assert "PineMap<std::string, ::pfudt::pf_safe_Slot> byId;" in cpp
    compile_cpp(cpp, label="record map fixture")


_FILLS = '''//@version=6
strategy("Record rollback", calc_on_order_fills = true)
varip int executions = 0
executions += 1
'''

_RECORD_STATE = '''
type Cell
    int marks
var map<string, Cell> slots = map.new<string, Cell>()
if barstate.isfirst
    slots.put("left", Cell.new(0))
    slots.put("right", Cell.new(7))
    slots.put("active", slots.get("left"))
    slots.put("other", slots.get("right"))
held = slots.get("active")
held.marks += bar_index + 1
observed = slots.get("left").marks - slots.get("right").marks
slots.put("active", slots.get("other"))
slots.put("other", held)
'''

_PRIMITIVE_STATE = '''
var slots = map.new<string, int>()
var marks = map.new<int, int>()
if barstate.isfirst
    slots.put("left", 0)
    slots.put("right", 1)
    slots.put("active", slots.get("left"))
    slots.put("other", slots.get("right"))
    marks.put(0, 0)
    marks.put(1, 7)
held = slots.get("active")
marks.put(held, marks.get(held) + bar_index + 1)
observed = marks.get(slots.get("left")) - marks.get(slots.get("right"))
slots.put("active", slots.get("other"))
slots.put("other", held)
'''

_ORDERS = '''
if bar_index % 4 == 1 and strategy.position_size == 0
    strategy.entry("hold", strategy.long, qty = 1)
if strategy.position_size > 0
    note = str.tostring(observed) + ":" + str.tostring(executions - bar_index - 1)
    strategy.close("hold", comment = note)
'''


def test_fill_recalculation_restores_map_bindings_and_record_fields(tmp_path):
    programs = {"objects": _RECORD_STATE, "primitive": _PRIMITIVE_STATE}
    cpp = {name: transpile(_FILLS + body + _ORDERS) for name, body in programs.items()}
    skip_if_no_engine_lib()
    feed = tmp_path / "bars.csv"
    rows = ["timestamp,open,high,low,close,volume"]
    for i in range(24):
        price = 23 + i % 3
        rows.append(f"{1800000000000 + i * 60000},{price},{price + 2},{price - 2},{price + 1},10")
    feed.write_text("\n".join(rows) + "\n", encoding="utf-8")
    trades = {}
    for name, unit in cpp.items():
        work = tmp_path / name
        work.mkdir()
        build_strategy_library(unit, work)
        trades[name] = closed_trades(engine_root(), work, feed, input_tf="1", script_tf="1")

    actual, control = trades["objects"], trades["primitive"]
    assert len(actual) == len(control) and len(control) > 1, (
        f"NOT COMPARED: closed trades: objects={len(actual)}, primitive={len(control)}")
    for name, run in trades.items():
        comments = [trade["exit_comment"].split(":") for trade in run]
        assert all(len(pair) == 2 for pair in comments), (
            f"NOT COMPARED: expected state:extra-executions in {name}, got {comments}")
        assert any(int(pair[1]) > 0 for pair in comments), (
            f"NOT COMPARED: expected a fill recalculation in {name}, got {comments}")
        assert len({pair[0] for pair in comments}) > 1, (
            f"NOT COMPARED: expected changing field values in {name}, got {comments}")
    assert actual == control


def test_udt_matrix_elements_lower_to_arena_handles():
    cpp = transpile(source(MATRIX_ELEMENTS, FIXTURES))
    # new: a matrix of handles, each element starting as the type's na.
    assert "PineGenericMatrix<::pfudt::pf_safe_Cell>::new_(2, 2, ::pfudt::pf_safe_Cell{})" in cpp
    # set: the element is the handle a new record returns.
    assert ("grid.set((int)(0), (int)(0), _pf_udt_Cell.create("
            "_PFUdtRecord_Cell{.hits = 0.0, .level = 0.0}))") in cpp
    # A field update through the object a get returned writes the record
    # the element names, by += and by :=.
    assert "_pf_udt_Cell.get(corner).hits += 1.0;" in cpp
    assert "_pf_udt_Cell.get(other).hits = " in cpp
    # Field reads through the object got and straight off a get.
    assert "_pf_udt_Cell.read(seen).hits" in cpp
    assert "_pf_udt_Cell.read(grid.get((int)(1), (int)(1))).hits" in cpp
    compile_cpp(cpp, label=MATRIX_ELEMENTS)


def test_udt_nested_field_lowers_through_both_arenas():
    cpp = transpile(source(NESTED_FIELD, FIXTURES))
    # The outer record holds the inner object's handle.
    assert "::pfudt::pf_safe_Inner inner = ::pfudt::pf_safe_Inner{};" in cpp
    # A nested new builds the inner record first and stores its handle.
    assert ("_pf_udt_Outer.create(_PFUdtRecord_Outer{.inner = "
            "_pf_udt_Inner.create(_PFUdtRecord_Inner{.hits = 0.0, "
            ".level = 0.0}), .count = 0.0})") in cpp
    # nest.inner.hits := ...: both lookups write, the outer one to reach
    # the inner handle and the inner one to update its record.
    assert "_pf_udt_Inner.get(_pf_udt_Outer.get(nest).inner).hits = " in cpp
    assert "_pf_udt_Inner.read(_pf_udt_Outer.read(nest).inner).hits" in cpp
    # A name bound to nest.inner holds the same handle.
    assert "_pf_udt_Inner.get(held).level = " in cpp
    # nest.inner := Inner.new(...) rebinds the field to a new record.
    assert ("_pf_udt_Outer.get(nest).inner = _pf_udt_Inner.create("
            "_PFUdtRecord_Inner{.hits = 100.0, .level = 0.0});") in cpp
    compile_cpp(cpp, label=NESTED_FIELD)


@pytest.fixture(scope="module")
def shape_runs(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("udt_shapes")
    feed = chart_feed_head(engine, base, 16)
    return execute_all(engine, feed, base, {
        name: Build(source(name, FIXTURES)) for name in RUNS})


@pytest.mark.parametrize("name", RUNS)
def test_udt_shape_fixture_builds_and_runs(shape_runs, name):
    ok(shape_runs, name)
