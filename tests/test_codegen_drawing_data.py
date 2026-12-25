"""Drawing-objects-as-data: full-feature lowering + compile probes.

Covers the line/box/label/linefill/chart.point surface that the public
corpus does not exercise (only ``line.new`` appears there). Transpile-level
assertions pin the emitted ``pf_*`` arena calls; the compile-gated probes
prove the generated C++ type-checks against ``pineforge/drawing.hpp``.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError, Level, Phase
from tests._compile import compile_cpp, run_emitted_tu, skip_if_no_compile_env


def _cpp(body: str, header: str = "") -> str:
    hdr = '//@version=6\nstrategy("t"' + (", " + header if header else "") + ")\n"
    return transpile(hdr + body + "\n")


# ---------------------------------------------------------------------------
# Non-drawing strategies stay byte-clean (no include, no arenas).
# ---------------------------------------------------------------------------
def test_non_drawing_strategy_has_no_drawing_machinery():
    cpp = _cpp("x = ta.ema(close, 9)\nplot(x)")
    assert "pineforge/drawing.hpp" not in cpp
    assert "DrawingArena" not in cpp
    assert "_pf_lines_" not in cpp


# ---------------------------------------------------------------------------
# line
# ---------------------------------------------------------------------------
def test_line_new_drops_visual_kwargs_keeps_geometry():
    cpp = _cpp(
        "ln = line.new(bar_index, close, bar_index + 1, open, "
        "xloc=xloc.bar_index, extend=extend.both, color=color.red, "
        "style=line.style_dashed, width=2)"
    )
    assert ("pf_line_new(_pf_lines_, (int64_t)(pine_bar_index()), (double)(current_bar_.close), "
            "(int64_t)((pine_bar_index() + 1)), (double)(current_bar_.open), "
            "XLoc::bar_index, true, true)") in cpp
    assert "color" not in cpp.split("pf_line_new")[1].split(";")[0]


def test_line_getters_setters_delete_copy():
    cpp = _cpp(
        "ln = line.new(bar_index, close, bar_index, close)\n"
        "y = ln.get_y2()\n"
        "x = ln.get_x1()\n"
        "ln.set_y2(close)\n"
        "ln.set_x2(bar_index)\n"
        "c = ln.copy()\n"
        "ln.delete()"
    )
    # getter return types drive the member decl; the arena call is the RHS.
    assert "double y" in cpp and "_pf_drawing_get(pf_line_get_y2, _pf_lines_, ln)" in cpp
    # expectation corrected: 64 bits -> a double for x, because a getter gives na for a line that
    # isn't there (docs/reference/known-codegen-quirks.md, 9).
    assert "double x = " in cpp and "_pf_drawing_get(pf_line_get_x1, _pf_lines_, ln)" in cpp
    assert "_pf_drawing_set(pf_line_set_y2, _pf_lines_, ln, (double)(current_bar_.close))" in cpp
    assert "_pf_drawing_set(pf_line_set_x2, _pf_lines_, ln, (int64_t)(pine_bar_index()))" in cpp
    assert "Line c" in cpp and "_pf_collect_lines_(pf_line_copy(_pf_lines_, ln))" in cpp
    assert "pf_line_delete(_pf_lines_, ln)" in cpp


# ---------------------------------------------------------------------------
# box
# ---------------------------------------------------------------------------
def test_box_new_and_getters():
    cpp = _cpp(
        "bx = box.new(bar_index, high, bar_index + 5, low, "
        "border_color=color.red, bgcolor=color.blue)\n"
        "t = box.get_top(bx)\n"
        "l = box.get_left(bx)\n"
        "box.set_bottom(bx, low)"
    )
    assert ("pf_box_new(_pf_boxes_, (int64_t)(pine_bar_index()), (double)(current_bar_.high), "
            "(int64_t)((pine_bar_index() + 5)), (double)(current_bar_.low), XLoc::bar_index)") in cpp
    assert "double t" in cpp and "_pf_drawing_get(pf_box_get_top, _pf_boxes_, bx)" in cpp
    # expectation corrected: 64 bits -> a double for l, because a getter gives na for a box that
    # isn't there (docs/reference/known-codegen-quirks.md, 9).
    assert "double l = " in cpp and "_pf_drawing_get(pf_box_get_left, _pf_boxes_, bx)" in cpp
    assert "_pf_drawing_set(pf_box_set_bottom, _pf_boxes_, bx, (double)(current_bar_.low))" in cpp


# ---------------------------------------------------------------------------
# label
# ---------------------------------------------------------------------------
def test_label_new_text_and_getters():
    cpp = _cpp(
        'lb = label.new(bar_index, close, "hi", yloc=yloc.abovebar, '
        "color=color.green, style=label.style_label_down)\n"
        "label.set_text(lb, \"bye\")\n"
        "s = lb.get_text()\n"
        "yy = lb.get_y()"
    )
    assert ('pf_label_new(_pf_labels_, (int64_t)(pine_bar_index()), (double)(current_bar_.close), '
            'std::string("hi"), XLoc::bar_index, YLoc::abovebar)') in cpp
    assert '_pf_drawing_set(pf_label_set_text, _pf_labels_, lb, std::string("bye"))' in cpp
    assert "std::string s" in cpp and "_pf_drawing_get(pf_label_get_text, _pf_labels_, lb)" in cpp
    assert "double yy" in cpp and "_pf_drawing_get(pf_label_get_y, _pf_labels_, lb)" in cpp


def test_point_label_uses_the_requested_coordinate():
    cpp = _cpp("""stamp = chart.point.from_time(time, high)
both = chart.point.new(time, 3, low)
mark = label.new(stamp, "t", xloc = xloc.bar_time)
other = label.new(both, "x", xloc = xloc.bar_time, yloc = yloc.abovebar)
_pf_at = "a"
_pf_axis = "b"
pf_point_x = "c"
chosen = label.new(both, _pf_at + _pf_axis + pf_point_x, close > open ? xloc.bar_time : xloc.bar_index)
timeOnly = label.get_x(mark)
withIndex = other.get_x()
byChoice = chosen.get_x()
textOK = chosen.get_text() == "abc"
noIndex = na(label.get_x(label.new(stamp, "a")))
noIndexExplicit = na(label.get_x(label.new(stamp, "b", xloc = xloc.bar_index)))
byDefault = label.get_x(label.new(both, "c"))
byIndex = label.get_x(label.new(both, "d", xloc = xloc.bar_index))
twin = label.copy(mark)
label.set_xloc(mark, 4, xloc.bar_index)
moved = mark.get_x()
copied = twin.get_x()
label.set_point(twin, chart.point.new(time + 60000, 5, close))
nextTime = twin.get_x()
""")
    # A coordinate that can be missing is held in a double (docs/reference/known-codegen-quirks.md,
    # 9), so the driver prints with the digits that show each millisecond of a time.
    output = run_emitted_tu(cpp, r"""
#include <iostream>
int main() {
    std::cout.precision(17);
    for (double close : {3.0, 1.0}) {
        GeneratedStrategy s;
        Bar bar{2, 4, 0, close, 1, 1700000000000LL};
        s.run(&bar, 1);
        if (!s.last_error().empty()) return 1;
        std::cout << s.timeOnly << ' ' << s.withIndex << ' ' << s.byChoice << ' ' << s.textOK << ' '
                  << s.noIndex << ' ' << s.noIndexExplicit << ' ' << s.byDefault << ' '
                  << s.byIndex << ' ' << s.moved << ' ' << s.copied << ' ' << s.nextTime << '\n';
    }
}
""", opt="-O0", label="point label coordinates")
    # TradingView takes the selected field, even when that field is missing.
    # The three text variables still spell "abc". The copy keeps the time
    # axis when the original moves to bar 4.
    time = 1700000000000
    assert [list(map(int, row.split())) for row in output.splitlines()] == [
        [time, time, chosen, 1, 1, 1, 3, 3, 4, time, time + 60000]
        for chosen in (time, 3)
    ]


def test_entry_after_four_hours_from_a_point_label():
    cpp = _cpp("""var label mark = na
if dayofweek != dayofweek[1]
    chart.point p = chart.point.from_time(time, high)
    mark := label.new(p, "day", xloc = xloc.bar_time)
if not na(mark) and time - label.get_x(mark) > 4 * 60 * 60 * 1000 and close > open
    strategy.entry("Long", strategy.long)
""")
    # Hourly bars from 23:00 UTC. The label marks midnight, the rising bar
    # at 05:00 places the order, and the 06:00 open fills it.
    output = run_emitted_tu(cpp, r"""
#include <iostream>
struct Played : GeneratedStrategy {
    auto entries() const { return pyramid_entries_.size(); }
};
int main() {
    Bar bars[8];
    for (int i = 0; i < 8; ++i) {
        bars[i] = Bar{10, 12, 9, i == 6 ? 11.0 : 10.0, 1, 1704150000000LL + i * 3600000LL};
    }
    Played s;
    s.run(bars, 8);
    if (!s.last_error().empty()) return 1;
    std::cout << s.entries();
}
""", opt="-O0", label="entry after a point label")
    assert int(output) >= 1


@pytest.mark.parametrize("axis", ["", ", xloc = xloc.bar_index"], ids=["default", "index"])
def test_drawing_defaults_keep_their_cpp(axis):
    cpp = _cpp(f"""pt = chart.point.now(close)
mark = label.new(pt, "x"{axis})
points = array.from(chart.point.now(low), chart.point.now(high))
path = polyline.new(points)
missing = na(path)
seg = line.new(0, low, 1, high)
band = linefill.new(seg, line.new(0, high, 1, low), color.blue)
band.delete()
seg.delete()""")
    # The index overload needs no axis. Only reading a fill's lines needs
    # the extra storage for that kind of drawing.
    assert 'pf_label_new_pt(_pf_labels_, pt, std::string("x"), YLoc::price)' in cpp
    assert "_pf_linefills_{_PF_DRAWING_STANDING}" in cpp


def test_drawing_coordinates_keep_milliseconds_in_function_locals():
    # Each end has its own time, in milliseconds.
    body = """axis = xloc.bar_time
mark = label.new(time, close, xloc = axis)
label.set_x(mark, 1700000004000)
path = line.new(1700000001000, high, 1700000002000, low, xloc = axis)
zone = box.new(1700000003000, high, 1700000005000, low, xloc = axis)
"""
    # Compare each local with its setter or constructor, in both spellings.
    readings = []
    for kind, name, getter, expected in (
        ("label", "mark", "get_x", 1700000004000),
        ("line", "path", "get_x1", 1700000001000),
        ("line", "path", "get_x2", 1700000002000),
        ("box", "zone", "get_left", 1700000003000),
        ("box", "zone", "get_right", 1700000005000),
    ):
        for call in (f"{kind}.{getter}(id)", f"id.{getter}()"):
            index = len(readings)
            body += (f"read{index}({kind} id) =>\n    int x = {call}\n    x\n"
                     f"seen{index} = read{index}({name})\n")
            readings.append((call, expected))
    fields = "".join(f" << (long long)s.seen{i} << ' '" for i in range(len(readings)))
    output = run_emitted_tu(_cpp(body), r"""
#include <iostream>
int main() {
    GeneratedStrategy s;
    Bar bar{1, 2, 0, 1, 1, 1700000000000LL};
    s.run(&bar, 1);
    if (!s.last_error().empty()) return 1;
    std::cout @FIELDS@;
}
""".replace("@FIELDS@", fields), opt="-O0", label="drawing coordinates")
    for (call, expected), actual in zip(readings, output.split(), strict=True):
        assert int(actual) == expected, call


# ---------------------------------------------------------------------------
# chart.point + line-from-points + linefill
# ---------------------------------------------------------------------------
def test_chart_point_and_line_pts_and_linefill():
    cpp = _cpp(
        "p1 = chart.point.now(close)\n"
        "p2 = chart.point.from_index(bar_index + 3, high)\n"
        "ln1 = line.new(p1, p2)\n"
        "ln2 = line.new(bar_index, low, bar_index + 3, low)\n"
        "lf = linefill.new(ln1, ln2, color.new(color.red, 80))\n"
        "g = linefill.get_line1(lf)"
    )
    assert "ChartPoint{ .index=(int64_t)(pine_bar_index()), .time=(int64_t)current_bar_.timestamp, .price=(current_bar_.close) }" in cpp
    assert "ChartPoint{ .index=(int64_t)((pine_bar_index() + 3)), .time=na<int64_t>(), .price=(current_bar_.high) }" in cpp
    assert "pf_line_new_pts(_pf_lines_, p1, p2, XLoc::bar_index)" in cpp
    # linefill drops the color arg.
    assert "pf_linefill_new(_pf_linefills_, ln1, ln2)" in cpp
    # Only a missing ID has no record. A deleted fill still names its lines.
    assert "Line g" in cpp and "pf_linefill_get_line1(_pf_linefills_, _pf_fill)" in cpp


def _fill_readings(body, *names):
    fields = " << ' ' << ".join(f"s.{name}" for name in names)
    output = run_emitted_tu(_cpp(body), r"""
#include <iostream>
int main() {
    GeneratedStrategy s;
    Bar bar{5, 7, 2, 6, 1, 0};
    s.run(&bar, 1);
    if (!s.last_error().empty()) return 1;
    std::cout << @FIELDS@;
}
""".replace("@FIELDS@", fields), opt="-O0", label="linefill readings")
    return output.split()


def test_deleted_fill_still_asks_for_both_lines():
    readings = _fill_readings("""type Holder
    linefill band
a = line.new(0, high, 1, high)
b = line.new(0, low, 1, low)
band = linefill.new(a, b, color.blue)
bands = array.new<linefill>()
bands.push(band)
held = Holder.new(band)
linefill.delete(band)
gone = na(band)
missingFirst = na(linefill.get_line1(band))
missingSecond = na(band.get_line2())
fromArray = line.get_y1(linefill.get_line1(bands.shift()))
fromField = line.get_y1(held.band.get_line2())
""", "gone", "missingFirst", "missingSecond", "fromArray", "fromField")
    # TradingView removes the fill, but both lines still exist. The array
    # and field name the same pair, at the bar's high and low respectively.
    assert readings == ["1", "0", "0", "7", "2"]


def test_deleting_a_line_leaves_the_other_fill_edge_readable():
    readings = _fill_readings("""a = line.new(0, high, 1, high)
b = line.new(0, low, 1, low)
band = linefill.new(a, b, color.blue)
line.delete(a)
firstLine = band.get_line1()
firstGone = na(firstLine) and na(line.get_y1(firstLine))
secondPrice = line.get_y1(linefill.get_line2(band))
linefill.delete(band)
stillGone = na(line.get_y1(band.get_line1()))
stillThere = line.get_y1(band.get_line2())
""", "firstGone", "secondPrice", "stillGone", "stillThere")
    # Only the line at the low survives. Deleting the fill too cannot
    # bring the first line back or take away the second one's price.
    assert readings == ["1", "2", "1", "2"]


def test_missing_fill_has_no_line_and_execution_continues():
    readings = _fill_readings("""missing = na(linefill.get_line1(na))
after = close
""", "missing", "after")
    # No fill was created. Its line is na and the next statement reads the close.
    assert readings == ["1", "6"]


def test_deleted_polyline_aliases_and_rollback():
    cpp = _cpp("""type Holder
    polyline path
points = array.from(chart.point.from_index(0, low), chart.point.from_index(1, high))
var polyline older = polyline.new(points)
var polyline path = polyline.new(points)
var polyline twin = path
var held = Holder.new(path)
var paths = array.new<polyline>()
var polyline other = polyline.new(points)
var bool eraseNext = false
wasMissing = na(twin)
if eraseNext
    paths.push(path)
    paths.push(twin)
    paths.push(other)
    polyline.delete(paths.shift())
else
    eraseNext := true
gone = na(path) and na(twin) and na(held.path) and na(paths.first())
if eraseNext and gone
    twin.delete()
kept = paths.size() == 2 and not na(older) and not na(paths.last())
""")
    output = run_emitted_tu(cpp, r"""
#include <iostream>
int main() {
    GeneratedStrategy s;
    Bar bar{1, 2, 0, 1, 1, 0};
    s.run(&bar, 1);
    if (!s.last_error().empty()) return 1;
    s.snapshot_script_state();
    for (int i = 0; i < 2; ++i) {
        s.on_source_bar(bar);
        std::cout << s.wasMissing << s.gone << s.kept << '\n';
        s.restore_script_state();
    }
}
""", opt="-O0", label="polyline rollback")
    # Each execution starts live, loses all aliases and shifts just one ID.
    assert output.splitlines() == ["011", "011"]


# ---------------------------------------------------------------------------
# max_*_count from the strategy() header drives the collectors (the arenas
# themselves never evict; tests/test_e2e_drawing_lifetime.py pins the rule).
# ---------------------------------------------------------------------------
def test_arena_caps_from_header():
    cpp = _cpp(
        "ln = line.new(bar_index, close, bar_index, close)\n"
        "bx = box.new(bar_index, high, bar_index, low)\n"
        'lb = label.new(bar_index, close, "x")\n'
        "lf = linefill.new(ln, line.new(bar_index, open, bar_index, open), color.red)",
        header="max_lines_count=300, max_boxes_count=100, max_labels_count=200",
    )
    for arena, rec in (("_pf_lines_", "LineRec"), ("_pf_boxes_", "BoxRec"),
                       ("_pf_labels_", "LabelRec"), ("_pf_linefills_", "LinefillRec")):
        assert f"DrawingArena<{rec}> {arena}{{_PF_DRAWING_STANDING}};" in cpp
    # Recorded on TradingView (2026-12-23): linefills go by the count of lines.
    for arena, keep in (("_pf_lines_", 300), ("_pf_boxes_", 100), ("_pf_labels_", 200),
                        ("_pf_linefills_", 300)):
        assert f"if ((int)this->{arena}.order().size() >= {keep + 6}) {{" in cpp
        assert f"_pf_collect_drawings(this->{arena}, {keep}, _pf_held," in cpp


@pytest.mark.parametrize("read", ("line.copy(ln)", "bx.copy()", "label.copy(lb)",
                                  "linefill.get_line1(lf)", "lf.get_line2()", None))
def test_only_a_kind_read_after_deletion_keeps_its_records(read):
    """Copies and a fill's line getters read records even after deletion."""
    cpp = _cpp(
        "ln = line.new(bar_index, close, bar_index, close)\n"
        "bx = box.new(bar_index, high, bar_index, low)\n"
        'lb = label.new(bar_index, close, "pf_line_copy( pf_box_copy( pf_label_copy( pf_linefill_get_line1(")\n'
        "lf = linefill.new(ln, line.new(bar_index, open, bar_index, open), color.red)\n"
        "line.delete(ln)\n"
        + (f"twin = {read}\n" if read else "")
    )
    for calls, arena, rec in (
        (("line.copy(ln)",), "_pf_lines_", "LineRec"),
        (("bx.copy()",), "_pf_boxes_", "BoxRec"),
        (("label.copy(lb)",), "_pf_labels_", "LabelRec"),
        (("linefill.get_line1(lf)", "lf.get_line2()"), "_pf_linefills_", "LinefillRec"),
    ):
        form = "_PF_DRAWING_UNBOUNDED" if read in calls else "_PF_DRAWING_STANDING"
        assert f"DrawingArena<{rec}> {arena}{{{form}}};" in cpp
        # The reset at the start of a run makes the same arena.
        assert f"this->{arena} = decltype(this->{arena}){{{form}}};" in cpp
    compile_cpp(cpp, label=f"arenas with {read}")


def test_var_handle_na_default_no_ctor_init():
    """``var line x = na`` -> a plain ``Line x;`` member (na = id -1); the
    constructor must NOT emit ``x(na<double>())`` against the handle struct."""
    cpp = _cpp("var line x = na\nx := line.new(bar_index, close, bar_index, close)")
    assert "Line x;" in cpp
    assert "x(na<double>())" not in cpp


def test_drawing_handle_ternary_na_uses_exact_handle_types():
    """A drawing constructor selected against ``na`` is target-typed.

    Without both TypeSpec propagation and typed arm lowering, the declaration
    becomes ``double`` and C++ sees incompatible ``Handle``/``double`` arms.
    Cover every real drawing handle type while leaving visual-only types out.
    """
    cpp = _cpp(
        "cond = close > open\n"
        "ln1 = cond ? line.new(bar_index, close, bar_index + 1, close) : na\n"
        "ln2 = line.new(bar_index, open, bar_index + 1, open)\n"
        "bx = cond ? box.new(bar_index, high, bar_index + 1, low) : na\n"
        'lb = cond ? label.new(bar_index, close, "x") : na\n'
        "lf = cond ? linefill.new(ln1, ln2, color.red) : na\n"
        "pt = cond ? chart.point.now(close) : na"
    )
    for cpp_type, name in (
        ("Line", "ln1"),
        ("Box", "bx"),
        ("Label", "lb"),
        ("Linefill", "lf"),
        ("ChartPoint", "pt"),
    ):
        assert f"{cpp_type} {name} =" in cpp
        assert f": ({cpp_type}{{}})" in cpp
        assert f"double {name} =" not in cpp
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-ternary-all-handles")


def test_drawing_handle_ternary_na_reverse_arm_and_reassignment_compile():
    src = '''//@version=6
strategy("drawing ternary na")
cond = close > open
reverse = cond ? na : label.new(bar_index, close, "reverse")
var label reassigned = na
reassigned := cond ? label.new(bar_index, high, "next") : na
if not na(reverse) and not na(reassigned)
    strategy.entry("L", strategy.long)
'''
    cpp = transpile(src)
    assert "Label reverse =" in cpp
    assert "(Label{}) : (_pf_collect_labels_(pf_label_new" in cpp
    assert "reassigned = ((cond) ? (_pf_collect_labels_(pf_label_new" in cpp
    assert ": (Label{}))" in cpp
    assert "double reverse =" not in cpp
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-ternary-na")


def test_drawing_handle_ternary_na_respects_shadowed_scalar_local():
    cpp = _cpp(
        "var line x = na\n"
        "f() =>\n"
        "    float x = close > open ? close : na\n"
        "    x := close > open ? open : na\n"
        "    x\n"
        "value = f()"
    )
    function_body = cpp.split("double f() {", 1)[1].split("    }", 1)[0]
    assert "double x = ((" in function_body
    assert "x = ((" in function_body
    assert "Line{}" not in function_body
    assert function_body.count("na<double>()") == 2
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-ternary-shadowed-scalar")


def test_drawing_handle_ternary_na_function_return_and_global_var_compile():
    src = '''//@version=6
strategy("drawing ternary return")
cond = close > open
makeLabel() => cond ? label.new(bar_index, close, "returned") : na
var label globalLabel = cond ? label.new(bar_index, close, "initial") : na
globalLabel := cond ? makeLabel() : na
if not na(globalLabel)
    strategy.entry("L", strategy.long)
'''
    cpp = transpile(src)
    assert "Label makeLabel(" in cpp
    assert "return ((cond) ? (_pf_collect_labels_(pf_label_new" in cpp
    assert ": (Label{}));" in cpp
    assert "globalLabel = ((cond) ? (makeLabel()) : (Label{}));" in cpp
    cond_pos = cpp.index("cond = ([&]{")
    init_pos = cpp.index("if (!_pf_var_init_globalLabel) {")
    init_end = cpp.index("_pf_var_init_globalLabel = true;", init_pos)
    init_block = cpp[init_pos:init_end]
    assert cond_pos < init_pos
    assert "globalLabel = ((cond) ? (_pf_collect_labels_(pf_label_new" in init_block
    assert 'std::string("initial")' in init_block
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-ternary-return-global")


def test_drawing_handle_udf_arm_and_tuple_element_compile():
    src = '''//@version=6
strategy("drawing ternary udf and tuple")
cond = close > open
makeLine() => line.new(bar_index, close, bar_index + 1, close)
makePair() => [cond ? makeLine() : na, makeLine()]
h = cond ? makeLine() : na
[a, b] = makePair()
if not na(h) and not na(a) and not na(b)
    strategy.entry("L", strategy.long)
'''
    cpp = transpile(src)
    assert "Line makeLine(" in cpp
    assert "std::tuple<Line, Line> makePair(" in cpp
    # A tuple's values are worked out from left to right (recorded on
    # TradingView, 2026-12-22), so the first line is made before the second.
    assert re.search(
        r"\[&\]\(auto (\w+)\)\{ return \[&\]\(auto&& (\w+)\)\{ "
        r"return std::make_tuple\(\1, \2\); \}\(\(makeLine\(\)\)\); \}"
        + re.escape("((((cond) ? (makeLine()) : (Line{}))))"), cpp), cpp
    assert "Line h = Line{};" in cpp
    assert "h = ((cond) ? (makeLine()) : (Line{}));" in cpp
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-ternary-udf-tuple")


def test_drawing_handle_ternary_rejects_parameter_reassignment():
    src = '''//@version=6
strategy("drawing ternary parameter")
cond = close > open
update(line h) =>
    h := cond ? line.new(bar_index, close, bar_index + 1, close) : na
    h
var line globalLine = na
globalLine := update(globalLine)
if not na(globalLine)
    strategy.entry("L", strategy.long)
'''
    with pytest.raises(CompileError) as caught:
        transpile(src, filename="drawing-parameter.pine")
    assert len(caught.value.diagnostics) == 1
    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.code == "PF-E2059"
    assert diagnostic.message == "Function parameter 'h' cannot be reassigned."
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.ANALYZER
    assert diagnostic.location.file == "drawing-parameter.pine"
    # Four source lines precede the write; four spaces put h at column 5.
    assert (diagnostic.location.line, diagnostic.location.col) == (5, 5)


def test_drawing_handle_ternary_na_local_reassignment_compile():
    src = '''//@version=6
strategy("drawing ternary parameter")
cond = close > open
update(line initial) =>
    line h = initial
    h := cond ? line.new(bar_index, close, bar_index + 1, close) : na
    h
var line globalLine = na
globalLine := update(globalLine)
if not na(globalLine)
    strategy.entry("L", strategy.long)
'''
    cpp = transpile(src)
    body = cpp.split("Line update(Line initial) {", 1)[1].split("    }", 1)[0]
    assert "h = ((cond) ? (_pf_collect_lines_(pf_line_new" in body
    assert ": (Line{}));" in body
    assert "na<double>()" not in body
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-ternary-parameter")


def test_drawing_handle_ternary_na_function_var_reassignment_compile():
    src = '''//@version=6
strategy("drawing ternary function var")
cond = close > open
make() =>
    var line h = na
    h := cond ? line.new(bar_index, close, bar_index + 1, close) : na
    h
result = make()
if not na(result)
    strategy.entry("L", strategy.long)
'''
    cpp = transpile(src)
    body = cpp.split("Line make_cs0() {", 1)[1].split("    }", 1)[0]
    assert "h = ((cond) ? (_pf_collect_lines_(pf_line_new" in body
    assert ": (Line{}));" in body
    assert "na<double>()" not in body
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-ternary-function-var")


def test_function_drawing_var_initializes_at_declaration_after_prior_local():
    src = '''//@version=6
strategy("function drawing declaration init")
make() =>
    bool cond = close > open
    var line h = cond ? line.new(bar_index, close, bar_index + 1, close) : na
    h
result = make()
'''
    cpp = transpile(src)
    body = cpp.split("Line make_cs0() {", 1)[1].split("    }", 1)[0]
    cond_pos = body.index("bool cond =")
    guard_pos = body.index("if (!this->_pf_var_init_h) {")
    assert cond_pos < guard_pos
    assert "h = ((cond) ? (_pf_collect_lines_(pf_line_new" in body
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-function-declaration-init")


def test_conditional_function_drawing_var_keeps_lazy_first_entry_guard():
    src = '''//@version=6
strategy("conditional function drawing init")
make(bool cond) =>
    if cond
        var line h = line.new(bar_index, close, bar_index + 1, close)
    0.0
value = make(close > open)
'''
    cpp = transpile(src)
    body = cpp.split("double make_cs0(bool cond) {", 1)[1].split(
        "        return 0.0;", 1
    )[0]
    branch_pos = body.index("if (cond) {")
    guard_pos = body.index("if (!this->_pf_var_init_h) {")
    assert branch_pos < guard_pos
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-function-conditional-init")


@pytest.mark.parametrize(
    "body",
    (
        """f(float h, bool cond) =>
    before = h
    if cond
        var line h = line.new(bar_index, h, bar_index + 1, h)
        line.delete(h)
    before
a = f(close, close > open)
b = f(open, close < open)""",
        """f(bool cond) =>
    float h = close
    if cond
        var line h = line.new(bar_index, h, bar_index + 1, h)
        line.delete(h)
    h
value = f(close > open)""",
        """f(bool cond) =>
    line h = line.new(bar_index, close, bar_index + 1, close)
    if cond
        var line h = line.copy(h)
        line.delete(h)
    h
value = f(close > open)""",
        """f(float h, bool cond) =>
    result = if cond
        var line h = line.new(bar_index, h, bar_index + 1, h)
        h
    else
        na
    result
value = f(close, close > open)""",
    ),
)
def test_callable_persistent_drawing_below_a_namesake_has_a_name_of_its_own(body):
    # As a float's or a map's (docs/PUBLIC_CONTRACT.md). The value of such a
    # line is read in tests/test_storage_by_declaration.py.
    cpp = _cpp(body)
    assert re.search(r"^    Line h__pfhist1;$", cpp, re.M)
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-below-a-namesake")


def test_later_scalar_local_is_not_poisoned_by_nested_drawing_binding():
    src = '''//@version=6
strategy("later local source order")
f(bool cond) =>
    if cond
        var line h = line.new(bar_index, close, bar_index + 1, close)
        line.delete(h)
    float h = close
    h
value = f(close > open)
'''
    cpp = transpile(src)
    assert "double f_cs0(bool cond)" in cpp
    assert "double h = current_bar_.close;" in cpp
    assert "return h;" in cpp
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-later-scalar-source-order")


def test_drawing_results_of_function_branches():
    cpp = _cpp("""edge(linefill band, bool upper) =>
    if upper
        band.get_line1()
    else
        band.get_line2()
byName(linefill band, bool upper) =>
    if upper
        linefill.get_line1(band)
    else
        linefill.get_line2(band)
bySwitch(linefill band, bool upper) =>
    switch
        upper => band.get_line1()
        => band.get_line2()
byChoice(linefill band, bool upper) => upper ? band.get_line1() : band.get_line2()
makeLine(bool upper) =>
    if upper
        line.new(0, high, 1, high)
    else
        line.new(0, low, 1, low)
makeLabel(bool upper) =>
    if upper
        label.new(0, high)
    else
        label.new(0, low)
makeBox(bool upper) =>
    if upper
        box.new(0, high, 1, close)
    else
        box.new(0, close, 1, low)
makeBand(line a, line b, bool upper) =>
    if upper
        linefill.new(a, b, color.blue)
    else
        linefill.new(b, a, color.red)
a = line.new(0, high, 1, high)
b = line.new(0, low, 1, low)
band = linefill.new(a, b, color.blue)
upper = close > open
expected = upper ? high : low
methodOK = line.get_y1(edge(band, upper)) == expected
nameOK = line.get_y1(byName(band, upper)) == expected
switchOK = line.get_y1(bySwitch(band, upper)) == expected
choiceOK = line.get_y1(byChoice(band, upper)) == expected
lineOK = line.get_y1(makeLine(upper)) == expected
labelOK = label.get_y(makeLabel(upper)) == expected
boxOK = box.get_top(makeBox(upper)) == (upper ? high : close)
fillOK = line.get_y1(linefill.get_line1(makeBand(makeLine(true), makeLine(false), upper))) == expected
""")
    output = run_emitted_tu(cpp, r"""
#include <iostream>
int main() {
    for (double close : {3.0, 1.0}) {
        GeneratedStrategy s;
        Bar bar{2, 4, 0, close, 1, 0};
        s.run(&bar, 1);
        if (!s.last_error().empty()) return 1;
        std::cout << s.methodOK << s.nameOK << s.switchOK << s.choiceOK
                  << s.lineOK << s.labelOK << s.boxOK << s.fillOK << '\n';
    }
}
""", opt="-O0", label="drawing branch results")
    # Each call must give the drawing from the chosen arm on both bars.
    assert output.splitlines() == ["11111111", "11111111"]


def test_break_above_a_returned_line_opens_a_trade():
    cpp = transpile("""//@version=6
strategy("Break of a band")
edge(linefill band, bool upper) =>
    if upper
        band.get_line1()
    else
        band.get_line2()
var line top = na
var line low1 = na
if bar_index % 20 == 0
    top := line.new(bar_index, ta.highest(20)[1], bar_index + 1, ta.highest(20)[1])
    low1 := line.new(bar_index, ta.lowest(20)[1], bar_index + 1, ta.lowest(20)[1])
var linefill band = na
if bar_index % 20 == 0
    band := linefill.new(top, low1, color.new(color.blue, 80))
if close > line.get_y1(edge(band, true))
    strategy.entry("Long", strategy.long)
""")
    # Even counting only calls every twentieth bar, the window is full.
    # The next close beats the previous high of 10. The following open fills it.
    output = run_emitted_tu(cpp, r"""
#include <iostream>
struct Played : GeneratedStrategy {
    auto entries() const { return pyramid_entries_.size(); }
};
int main() {
    Bar bars[423];
    for (int i = 0; i < 423; ++i) {
        double price = i < 421 ? 10.0 : 12.0;
        bars[i] = Bar{price, price, 9.0, price, 1, 1700000000000LL + 60000LL * i};
    }
    Played s;
    s.run(bars, 423);
    if (!s.last_error().empty()) return 1;
    std::cout << s.entries();
}
""", opt="-O0", label="break above a line")
    assert int(output) >= 1


def test_function_terminal_drawing_if_accepts_explicit_na_arm():
    src = '''//@version=6
strategy("block if drawing na")
make(bool cond) =>
    if cond
        label.new(bar_index, close, "x")
    else
        na
result = make(close > open)
'''
    cpp = transpile(src)
    assert "Label make(bool cond)" in cpp
    assert "_func_ret = Label{};" in cpp
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-terminal-explicit-na")


def test_block_valued_drawing_if_propagates_through_wrappers_and_fresh_clone():
    src = '''//@version=6
strategy("block drawing fresh return")
cond = close > open
leg(int size, bool arm) =>
    peak = ta.highest(size)
    result = if arm
        var line l = arm ? na : line.new(bar_index, peak, bar_index + 1, peak)
        old = l[1]
        l
    else
        na
    result
f_get(int len, bool arm) => leg(len, arm)
g_get(int len, bool arm) => leg(len, arm)
a = f_get(10, cond)
b = f_get(20, not cond)
c = g_get(30, cond)
'''
    cpp = transpile(src)
    assert "Line leg_cs0(int size, bool arm)" in cpp
    assert "Line leg_cs1(int size, bool arm)" in cpp
    assert "Line leg__ni1(int size, bool arm)" in cpp
    assert "Series<Line> l__ni1;" in cpp
    assert "l__ni1.push(l__ni1[0])" in cpp
    assert "l__ni1.update(l__ni1[0])" in cpp
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-block-return-fresh-clone")


def test_drawing_handle_ternary_na_cross_type_shadow_in_both_orders_compile():
    sources = (
        '''//@version=6
strategy("drawing shadow global first")
cond = close > open
var line x = na
make() =>
    label x = cond ? label.new(bar_index, close, "local") : na
    x
result = make()
''',
        '''//@version=6
strategy("drawing shadow function first")
cond = close > open
make() =>
    label x = cond ? label.new(bar_index, close, "local") : na
    x
var line x = na
result = make()
''',
    )
    for index, src in enumerate(sources):
        cpp = transpile(src)
        body = cpp.split("Label make() {", 1)[1].split("    }", 1)[0]
        assert "Label x = ((cond) ? (_pf_collect_labels_(pf_label_new" in body
        assert ": (Label{}));" in body
        assert "Line{}" not in body
        skip_if_no_compile_env()
        compile_cpp(cpp, label=f"drawing-ternary-cross-shadow-{index}")


def test_sibling_persistent_drawing_members_keep_exact_renamed_types():
    src = '''//@version=6
strategy("sibling drawing vars")
cond = close > open
if cond
    var label x = label.new(bar_index, high, "upper")
if not cond
    var label x = label.new(bar_index, low, "lower")
'''
    cpp = transpile(src)
    assert "Label x;" in cpp
    assert "Label x__blk1;" in cpp
    assert "double x__blk1" not in cpp
    assert "_pf_var_init_x__blk1" in cpp
    assert "x__blk1 = _pf_collect_labels_(pf_label_new" in cpp
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-sibling-persistent-members")


def test_only_history_read_sibling_becomes_exact_handle_series():
    src = '''//@version=6
strategy("sibling exact drawing series")
cond = close > open
if cond
    var line x = line.new(bar_index, high, bar_index + 1, high)
if not cond
    var label x = label.new(bar_index, low, "lower")
    prior = x[1]
'''
    cpp = transpile(src)
    assert "Line x;" in cpp
    assert "Series<Label> x__blk1;" in cpp
    assert "Series<Line> x;" not in cpp
    assert "prior = x__blk1[1];" in cpp
    assert "x__blk1.update(_pf_collect_labels_(pf_label_new" in cpp
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-sibling-exact-series")


def test_later_local_drawing_decl_does_not_preshadow_a_global_line():
    src = '''//@version=6
strategy("drawing source order shadow")
cond = close > open
var line x = na
x := cond ? line.new(bar_index, close, bar_index + 1, close) : na
f() =>
    line.set_y2(x, close)
    label x = cond ? label.new(bar_index, close, "local") : na
    0.0
v = f()
'''
    cpp = transpile(src)
    body = cpp.split("double f() {", 1)[1].split("    }", 1)[0]
    assert "x = ((cond) ? (_pf_collect_lines_(pf_line_new" in cpp
    assert ": (Line{}));" in cpp
    assert "_pf_drawing_set(pf_line_set_y2, _pf_lines_, x, (double)(current_bar_.close))" in body
    assert "Label x = ((cond) ? (_pf_collect_labels_(pf_label_new" in body
    assert ": (Label{}));" in body
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-source-order-shadow")


# Each persistent declaration of a name has storage of its own
# (docs/PUBLIC_CONTRACT.md), a drawing's too.
def test_cross_callable_persistent_drawings_of_one_name_keep_their_types():
    src = '''//@version=6
strategy("drawing callable member collision")
cond = close > open
makeLine() =>
    var line h = cond ? line.new(bar_index, close, bar_index + 1, close) : na
    h
makeLabel() =>
    var label h = cond ? label.new(bar_index, close, "label") : na
    h
a = makeLine()
b = makeLabel()
'''
    cpp = transpile(src)
    assert "Line makeLine_cs0()" in cpp
    assert "Label makeLabel_cs0()" in cpp
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-callable-namesakes")


def test_global_scalar_and_persistent_drawing_keep_their_types():
    src = '''//@version=6
strategy("drawing global member collision")
float x = close
f() =>
    var label x = na
    x
value = f()
'''
    cpp = transpile(src)
    assert "    double x = 0.0;" in cpp
    assert "Label f_cs0()" in cpp
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-beside-a-global-scalar")


def test_global_drawing_and_persistent_scalar_get_distinct_storage():
    src = '''//@version=6
strategy("drawing global member isolation")
line x = line.new(bar_index, close, bar_index + 1, close)
f() =>
    var float x = 1.0
    x
value = f()
'''
    cpp = transpile(src)

    assert "    Line x = Line{};" in cpp
    assert "    double _pfv_1_x__f = na<double>();" in cpp
    assert "_pfv_1_x__f = 1.0;" in cpp
    assert "x = _pf_collect_lines_(pf_line_new(" in cpp
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-global-persistent-scalar-isolation")


def test_sibling_scalar_does_not_poison_function_var_drawing_target():
    src = '''//@version=6
strategy("sibling scalar and drawing var")
cond = close > open
f() =>
    if cond
        float h = close
    if not cond
        var line h = na
        h := cond ? line.new(bar_index, close, bar_index + 1, close) : na
    0.0
v = f()
'''
    cpp = transpile(src)
    body = cpp.split("double f_cs0() {", 1)[1].split("return 0.0;", 1)[0]
    assert "double h = current_bar_.close;" in body
    assert "h = ((cond) ? (_pf_collect_lines_(pf_line_new" in body
    assert ": (Line{}));" in body
    assert "na<double>()" not in body
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-sibling-scalar-function-var")


def test_history_drawing_var_initializes_typed_and_in_source_order():
    src = '''//@version=6
strategy("drawing history init")
cond = close > open
var label x = cond ? label.new(bar_index, close, "initial") : na
if not na(x[1])
    strategy.entry("L", strategy.long)
'''
    cpp = transpile(src)
    assert "Series<Label> x;" in cpp
    assert "x.push(Label{});" in cpp
    cond_pos = cpp.index("cond = ([&]{")
    init_pos = cpp.index("if (!_pf_var_init_x) {")
    init_end = cpp.index("_pf_var_init_x = true;", init_pos)
    init_block = cpp[init_pos:init_end]
    assert cond_pos < init_pos
    assert "x.update(((cond) ? (_pf_collect_labels_(pf_label_new" in init_block
    assert ": (Label{})));" in init_block
    assert "x.push(cond ? label.new" not in cpp
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-history-var-init")


def test_function_history_drawing_var_clones_keep_series_handle_type():
    src = '''//@version=6
strategy("function drawing history clones")
cond = close > open
make() =>
    var line h = cond ? line.new(bar_index, close, bar_index + 1, close) : na
    prior = h[1]
    h
a = make()
b = make()
'''
    cpp = transpile(src)
    assert "Series<Line> h;" in cpp
    assert "Series<Line> h_cs1;" in cpp
    assert "Series<double> h" not in cpp
    assert "Line make_cs0()" in cpp
    assert "Line make_cs1()" in cpp
    assert "h.update(((cond) ? (_pf_collect_lines_(pf_line_new" in cpp
    assert "h_cs1.update(((cond) ? (_pf_collect_lines_(pf_line_new" in cpp
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-function-history-clones")


def test_context_sensitive_fresh_drawing_series_advances_history():
    src = '''//@version=6
strategy("nested drawing fresh variants")
cond = close > open
leg(int size, bool arm) =>
    peak = ta.highest(size)
    if arm
        var line l = cond ? line.new(bar_index, peak, bar_index + 1, peak) : na
        old = l[1]
    peak
f_get(int len, bool arm) => leg(len, arm)
g_get(int len, bool arm) => leg(len, arm)
a = f_get(10, cond)
b = f_get(20, not cond)
c = g_get(30, cond)
'''
    cpp = transpile(src)
    assert "Series<Line> l__ni1;" in cpp
    assert "bool _pf_var_init_l__ni1 = false;" in cpp
    assert "if (!this->_pf_var_init_l__ni1)" in cpp
    assert "l__ni1.update(((cond) ? (_pf_collect_lines_(pf_line_new" in cpp
    assert "l__ni1.push(l__ni1[0])" in cpp
    assert "l__ni1.update(l__ni1[0])" in cpp
    skip_if_no_compile_env()
    compile_cpp(cpp, label="drawing-fresh-series-history")


def test_numeric_ternary_na_remains_double():
    cpp = _cpp("cond = close > open\nvalue = cond ? close : na")
    assert "double value =" in cpp
    assert "na<double>()" in cpp


# ---------------------------------------------------------------------------
# Compile-gated full-feature probe.
# ---------------------------------------------------------------------------
_FULL_PROBE = '''//@version=6
strategy("drawing full probe", overlay=true, max_lines_count=300, max_boxes_count=100, max_labels_count=200)
var box bx = na
if bar_index == 10
    bx := box.new(bar_index, high, bar_index + 5, low, border_color=color.red)
if not na(bx)
    box.set_top(bx, high)
    box.set_rightbottom(bx, bar_index, low)
    if box.get_top(bx) - box.get_bottom(bx) > 0 and box.get_left(bx) > 0
        strategy.entry("L", strategy.long)
var label lb = na
lb := label.new(bar_index, close, "hi", xloc=xloc.bar_index, yloc=yloc.abovebar, style=label.style_label_down, color=color.green)
label.set_text(lb, "bye")
label.set_y(lb, close)
ly = label.get_y(lb)
lt = label.get_text(lb)
p1 = chart.point.now(close)
p2 = chart.point.from_index(bar_index + 3, high)
ln1 = line.new(p1, p2)
ln2 = line.new(bar_index, low, bar_index + 3, low)
lf = linefill.new(ln1, ln2, color.new(color.red, 80))
g1 = linefill.get_line1(lf)
px = line.get_price(ln2, bar_index + 1)
if px > 0
    strategy.close("L")
'''


def test_full_drawing_feature_compiles():
    skip_if_no_compile_env()
    compile_cpp(transpile(_FULL_PROBE), label="drawing-full-probe")
