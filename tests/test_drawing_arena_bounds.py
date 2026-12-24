"""Declared drawing-count range diagnostics and boundary coverage."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError


KIND_FIELDS = [
    pytest.param("max_lines_count", "LineRec", "line.new(bar_index, close, bar_index + 1, close)", id="line"),
    pytest.param("max_boxes_count", "BoxRec", "box.new(bar_index, high, bar_index + 1, low)", id="box"),
    pytest.param("max_labels_count", "LabelRec", 'label.new(bar_index, close, "x")', id="label"),
    pytest.param("max_polylines_count", "_PFPolylineRec",
                 "polyline.new(array.from(chart.point.from_index(bar_index, close)))", id="polyline"),
]


ARENAS = {"LineRec": "_pf_lines_", "BoxRec": "_pf_boxes_", "LabelRec": "_pf_labels_",
          "_PFPolylineRec": "_pf_polylines_"}


def _count_source(field, written, call, prefix=""):
    return f'//@version=6\n{prefix}strategy("declared count", {field}={written})\nobj = {call}\n'


@pytest.mark.parametrize("field, record, call", KIND_FIELDS)
def test_declared_count_at_the_native_boundary_is_emitted_unchanged(field, record, call):
    # The largest accepted count must remain accepted at the native boundary.
    transpile(_count_source(field, "2147483642", call))


@pytest.mark.parametrize("written", [
    "2147483643",     # one above the accepted boundary
    "2147483647",     # INT32_MAX itself
    "4294967297",     # wraps to 1 when narrowed to int32
    "4294967346",     # wraps to 50, the default
])
@pytest.mark.parametrize("field, record, call", KIND_FIELDS)
def test_declared_count_beyond_the_native_boundary_is_refused_at_its_literal(
    field, record, call, written
):
    source = _count_source(field, written, call)
    with pytest.raises(CompileError) as caught:
        transpile(source)
    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == "PF-E0036"
    assert diagnostic.message == "Numeric literal exceeds the generated C++ range."
    header = source.splitlines()[1]
    assert (diagnostic.location.line, diagnostic.location.col) == (2, header.index(written) + 1)


@pytest.mark.parametrize("field, record, call", KIND_FIELDS)
def test_a_declared_count_written_as_a_float_is_refused_where_it_stands(field, record, call):
    # 3e9 is a float spelling: a setting that takes a whole number refuses it before its size is asked about.
    source = _count_source(field, "3e9", call)
    with pytest.raises(CompileError) as caught:
        transpile(source)
    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == "PF-E1088"
    assert f"needs a whole number for '{field}'" in diagnostic.message
    header = source.splitlines()[1]
    assert (diagnostic.location.line, diagnostic.location.col) == (2, header.index("3e9") + 1)


@pytest.mark.parametrize("prefix, written", [
    pytest.param("const int N = 300\n", "N", id="name"),
    pytest.param("", "100 * 3", id="expression"),
])
@pytest.mark.parametrize("field, record, call", KIND_FIELDS)
def test_a_constant_count_sets_the_limit_its_literal_sets(field, record, call, prefix, written):
    # Three hundred, written as the literal, gives this same collector line.
    collector = f"_pf_collect_drawings(this->{ARENAS[record]}, 300, _pf_held,"
    assert collector in transpile(_count_source(field, "300", call))
    assert collector in transpile(_count_source(field, written, call, prefix))


@pytest.mark.parametrize("prefix, written", [
    pytest.param("const int N = 2147483643\n", "N", id="name"),
    pytest.param("", "2147483642 + 1", id="expression"),
])
@pytest.mark.parametrize("field, record, call", KIND_FIELDS)
def test_a_constant_count_beyond_the_native_boundary_is_refused_like_its_literal(
    field, record, call, prefix, written
):
    source = _count_source(field, written, call, prefix)
    with pytest.raises(CompileError) as caught:
        transpile(source)
    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == "PF-E0036"
    assert diagnostic.message == "Numeric literal exceeds the generated C++ range."
    # The argument's first token, as for the literal.
    line = 3 if prefix else 2
    column = source.splitlines()[line - 1].index(f"={written}") + 2
    assert (diagnostic.location.line, diagnostic.location.col) == (line, column)


@pytest.mark.parametrize("field, record, call", KIND_FIELDS)
def test_unused_oversized_count_without_drawings_is_not_refused(field, record, call):
    # No drawing declaration means no drawing arena should be emitted, but the
    # unused oversized count remains legal and must not raise.
    cpp = transpile(f'//@version=6\nstrategy("no drawings", {field}=4294967297)\nplot(close)\n')
    assert "DrawingArena<" not in cpp
