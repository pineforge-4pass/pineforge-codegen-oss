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

TradingView compiles all three. An object is a handle into its type's
record arena: the matrix holds handles, the outer record holds the inner
object's handle, and a field update through a handle writes the record it
names (``_pf_udt_T.get``), so every holder of the handle sees it. Those two
scripts transpile, compile and run here. The support checker refuses the
map values at each ``map.new`` call (PF-E1059): PineForge's map subset
holds only float, int, bool and string values.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError, Level, Phase
from tests._compile import compile_cpp
from tests._e2e import (
    Build, chart_feed_head, execute_all, ok, skip_unless_e2e_env,
)
from tests._security_tapes import source

FIXTURES = Path(__file__).parent / "fixtures" / "udt_shapes_tv"
MAP_VALUES = "ushape_map_values"
MATRIX_ELEMENTS = "ushape_matrix_elements"
NESTED_FIELD = "ushape_nested_field"
# The two scripts PineForge lowers; the map values script is refused.
RUNS = (MATRIX_ELEMENTS, NESTED_FIELD)


def test_udt_map_values_refused_at_each_map_new():
    """TradingView compiles this shape: a ``map<string, Slot>`` and a
    ``map<int, Slot>`` whose values are objects of a user-defined type,
    put, got back, updated through the object got and read. PineForge's
    support checker refuses it before analysis, once per ``map.new`` call,
    located at the call's opening parenthesis: its map subset holds only
    float, int, bool and string values. This pins the refusal as it
    stands until map values of a user-defined type are lowered."""
    with pytest.raises(CompileError) as caught:
        transpile(source(MAP_VALUES, FIXTURES), filename="map-values.pine")
    errors = [diagnostic for diagnostic in caught.value.diagnostics
              if diagnostic.level is Level.ERROR]
    assert [(diagnostic.code, diagnostic.location.line,
             diagnostic.location.col) for diagnostic in errors] == [
        # var byName = map.new<string, Slot>()
        ("PF-E1059", 13, 35),
        # var byId = map.new<int, Slot>()
        ("PF-E1059", 14, 30),
    ]
    for diagnostic in errors:
        assert diagnostic.message == (
            "map values must be primitive in PineForge's supported map subset.")
        assert diagnostic.phase is Phase.ANALYZER
        assert diagnostic.location.file == "map-values.pine"


def test_udt_matrix_elements_lower_to_arena_handles():
    cpp = transpile(source(MATRIX_ELEMENTS, FIXTURES))
    # new: a matrix of handles, each element starting as the type's na.
    assert "PineGenericMatrix<Cell>::new_(2, 2, Cell{})" in cpp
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
    assert "Inner inner = Inner{};" in cpp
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
