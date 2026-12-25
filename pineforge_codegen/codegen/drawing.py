"""Translate Pine drawing calls into C++ operations on drawing handles.

``line.get_y2(ln)`` and ``ln.get_y2()`` read the same drawing, even when
the handle comes from an object field or an expression. Emit drawing
support only when ``self._uses_drawing`` is true, and a polyline handle
only when the script uses polylines.

Each drawing type has its own storage for geometry the script can read.
Visual settings such as color and width need no storage, but arguments
with side effects still run. Pine cannot read a polyline's geometry back,
so its storage only tracks whether it still exists.

``DrawingVisitor`` is mixed into ``CodeGen``; it owns no state of its own and
reads only attributes established by ``CodeGen.__init__`` (``_uses_drawing``,
``_udt_var_types``, ``_udt_param_udt``) and sibling mixins
(``_visit_expr``, ``_type_spec_from_expr``).
"""

from __future__ import annotations

import re

from .. import signatures as sigs
from ..analyzer.value_bindings import ValueBindings
from ..ast_nodes import FuncCall, Identifier, MemberAccess
from ..builtin_constants import CONSTANT_GROUPS
from ..errors import CodegenInvariantError
from ..limits import iter_ast_nodes
from ..symbols import PineType, method_receiver_type_name
from .helpers import _CPP_COMMENT_OR_LITERAL, evaluate_args_once
from .tables import (
    ARRAY_VOID_METHODS as _ARRAY_VOID_METHODS,
    CHART_POINT_FIELDS,
    DRAWING_ARENA,
    DRAWING_NS,
    DRAWING_TYPE_TO_CPP,
    MATRIX_VOID_METHODS as _MATRIX_VOID_METHODS,
    TABLE_PARAMS,
)

_MAP_VOID_METHODS = frozenset({"clear", "put_all"})

POLYLINE_HANDLE_CPP = """\
// A polyline is known by its number, like a line. No function reads its points
// or its looks back, so all that is kept of it is whether it still stands.
struct _PFPolyline {
    int32_t id = -1;
    bool is_na() const { return id < 0; }
    friend bool operator==(const _PFPolyline& _pf_left, const _PFPolyline& _pf_right) {
        return _pf_left.id == _pf_right.id;
    }
    friend bool operator!=(const _PFPolyline& _pf_left, const _PFPolyline& _pf_right) {
        return !(_pf_left == _pf_right);
    }
    PF_SAVED_INSIDE(_PFPolyline) {
        visit(self.id);
    }
};
struct _PFPolylineRec { bool alive = true; };
PF_SAVED(_PFPolylineRec, alive);
"""

TABLES_CPP = """\
// Table handles are numbers. Keep only standing tables, in creation order.
// A fresh number never revives a handle held in an earlier snapshot.
class _PFTables {
    struct Entry {
        double id;
        std::string place;
        PF_SAVED_INSIDE(Entry) {
            visit(self.id);
            visit(self.place);
        }
    };
    std::vector<Entry> standing_;
    double next_ = 0;
    PF_SAVED_INSIDE(_PFTables) {
        visit(self.standing_);
        visit(self.next_);
    }

    void vacate(const std::string& place, double keep = 0) {
        const auto _pf_at = std::find_if(standing_.begin(), standing_.end(),
            [&](const Entry& _pf_t) { return _pf_t.place == place && _pf_t.id != keep; });
        if (_pf_at != standing_.end()) standing_.erase(_pf_at);
    }
    auto find(double id) const {
        return std::find_if(standing_.begin(), standing_.end(),
            [&](const Entry& _pf_t) { return _pf_t.id == id; });
    }
public:
    const auto& order() const { return standing_; }
    bool missing(double id) const { return find(id) == standing_.end(); }
    double make(const std::string& place) {
        vacate(place);
        standing_.push_back({++next_, place});
        return next_;
    }
    double erase(double id) {
        const auto _pf_at = find(id);
        if (_pf_at != standing_.end()) standing_.erase(_pf_at);
        return 0.0;
    }
    double move(double id, const std::string& place) {
        const auto _pf_at = find(id);
        if (_pf_at == standing_.end()) return 0.0;
        standing_[_pf_at - standing_.cbegin()].place = place;
        vacate(place, id);
        return 0.0;
    }
};
"""

# A script can tell points with the same fields apart by writing a field or
# searching an array. Otherwise the engine's value type stands for a point.
POINT_HANDLE_CPP = """\
// A point whose fields the script changes: whoever holds it sees the change,
// a history and a copied object too. A drawing takes the fields as they are.
struct _PFPoint {
    struct Held {
        pineforge::ChartPoint fields;
        uint64_t kept_in = 0;
        PF_SAVED_INSIDE(Held) {
            visit(self.fields);
            // not saved: kept_in, it only tells one calculation from the next
        }
    };
    std::shared_ptr<Held> held;
    PF_SAVED_INSIDE(_PFPoint) {
        visit(self.held);
    }
    pineforge::ChartPoint now() const { return held ? held->fields : pineforge::ChartPoint{}; }
    operator pineforge::ChartPoint() const { return now(); }
    bool is_na() const { return pineforge::is_na(now()); }
};
// Makes the points and changes them. What a calculation changed is kept as it
// was before, for the calculation that is taken back.
class _PFPoints {
public:
    _PFPoint make(const pineforge::ChartPoint& fields) const {
        _PFPoint point;
        point.held = std::make_shared<_PFPoint::Held>();
        point.held->fields = fields;
        point.held->kept_in = calculation_;
        return point;
    }
    _PFPoint copy(const _PFPoint& point) const { return point.held ? make(point.now()) : point; }
    pineforge::ChartPoint& change(const _PFPoint& point) {
        if (!point.held) _PF_NA_STOP("udt_object", "UDT access on na or invalid object ID");
        if (point.held->kept_in != calculation_) {
            before_.emplace_back(point, point.held->fields);
            point.held->kept_in = calculation_;
        }
        return point.held->fields;
    }
    void begin() {
        before_.clear();
        ++calculation_;
    }
    void take_back() {
        for (auto& [point, fields] : before_) {
            point.held->fields = fields;
            point.held->kept_in = 0;
        }
        before_.clear();
    }
private:
    std::vector<std::pair<_PFPoint, pineforge::ChartPoint>> before_;
    uint64_t calculation_ = 0;
    PF_SAVED_INSIDE(_PFPoints) {
        // not saved: before_, the last calculation has been taken back or stays
        // not saved: calculation_, it only tells one calculation from the next
    }
};
"""

_POINT_VALUE_TYPE = re.compile(r"(?<![\w:])ChartPoint\b")


def lower_points(cpp: str) -> str:
    """``cpp`` with the handle in every place the value type of a point has."""
    pieces = []
    previous = 0
    for text in _CPP_COMMENT_OR_LITERAL.finditer(cpp):
        pieces.append(_POINT_VALUE_TYPE.sub("_PFPoint", cpp[previous:text.start()]))
        pieces.append(text.group())
        previous = text.end()
    pieces.append(_POINT_VALUE_TYPE.sub("_PFPoint", cpp[previous:]))
    return "".join(pieces)


_POLYLINE_PARAMS = {
    "new": (
        "points", "curved", "closed", "xloc", "line_color", "fill_color",
        "line_style", "line_width", "force_overlay",
    ),
    "delete": ("id",),
}

# Largest declared line, box or label count the native arena factory accepts: its int32
# domain minus the observed-slack it adds (drawing_bound_from_declared_count in
# pineforge/drawing.hpp: INT32_MAX - kDrawingObservedSlack, with the slack 5).
DRAWING_DECLARED_COUNT_MAX = 2**31 - 1 - 5

# Builtin calls Pine types as void, each lowering to a void C++ statement. A
# user function or selection arm ending in one returns no value, so it must be
# emitted as a statement, never as ``return strategy_exit(...)``.
_VOID_BUILTIN_CALLS = frozenset({
    ("strategy", "entry"), ("strategy", "order"), ("strategy", "exit"),
    ("strategy", "close"), ("strategy", "close_all"),
    ("strategy", "cancel"), ("strategy", "cancel_all"),
    ("log", "info"), ("log", "warning"), ("log", "error"),
    ("runtime", "error"),
})
# The same for a collection, by its kind. ``array.concat`` gives its array.
_VOID_COLLECTION_METHODS = {
    "array": _ARRAY_VOID_METHODS - {"concat"},
    "map": _MAP_VOID_METHODS,
    "matrix": _MATRIX_VOID_METHODS,
}
# Built-ins that take each of their arguments as a value.
_VALUE_NAMESPACES = frozenset({
    "array", "log", "map", "math", "matrix", "runtime", "str", "ta"})
_VALUE_FUNCTIONS = frozenset({"bool", "fixnan", "float", "int", "na", "nz", "string"})

# TradingView's drawing lifetime, emitted once per drawing TU after
# ``using namespace pineforge;``. The engine's arena keeps a deleted record
# readable and evicts at exactly the cap; TradingView does neither (drawing
# lifetime tapes, tests/fixtures/drawing_lifetime). The generated arenas are
# therefore unbounded (``_PF_DRAWING_UNBOUNDED``). Every getter and setter of
# a line, a box, a label or a polyline goes through the liveness check below,
# and ``_pf_collect_<kind>s_`` (a member of the strategy, which knows its
# variables) runs the collection. Only ``copy()`` and the two getters of a
# linefill read a deleted record. A kind that the script reads in no such way
# gets an arena without them (``_PF_DRAWING_STANDING``), so a script that
# draws anew on every bar needs room for what stands, not for all it drew. The
# record of a polyline is one byte, which stays.
DRAWING_LIFETIME_CPP = """\
// TradingView's drawing lifetime. A deleted or collected drawing reads like a
// na handle: every getter returns na, every setter does nothing and na() is
// true. A new line, box or label that makes its kind's live count reach
// max_<kind>_count + 6 deletes the oldest drawings of that kind that no var,
// varip or history-read variable holds, until max_<kind>_count remain; one
// held only by an array, a map, an object field, a local or a plain non-var
// variable is collectable. Linefills are never collected.
constexpr int _PF_DRAWING_UNBOUNDED = 2147483647;
// Unbounded as well, and nothing is kept of a deleted drawing.
constexpr StandingDrawings _PF_DRAWING_STANDING{};
template <class T> struct _PFDrawingArg { using type = T; };
template <class R, class Rec, class H, class... A>
inline R _pf_drawing_get(R (*get)(DrawingArena<Rec>&, H, A...),
                         typename _PFDrawingArg<DrawingArena<Rec>&>::type arena,
                         typename _PFDrawingArg<H>::type h,
                         typename _PFDrawingArg<A>::type... args) {
    return arena.alive(h.id) ? get(arena, h, args...) : na<R>();
}
template <class Rec, class H, class... A>
inline void _pf_drawing_set(void (*set)(DrawingArena<Rec>&, H, A...),
                            typename _PFDrawingArg<DrawingArena<Rec>&>::type arena,
                            typename _PFDrawingArg<H>::type h,
                            typename _PFDrawingArg<A>::type... args) {
    if (arena.alive(h.id)) set(arena, h, args...);
}
template <class Rec, class H>
inline bool _pf_drawing_na(const DrawingArena<Rec>& arena, H h) {
    return !arena.alive(h.id);
}
template <class Rec>
inline void _pf_collect_drawings(DrawingArena<Rec>& arena, int keep,
                                 const int32_t* pins, std::size_t pin_count) {
    const std::size_t excess = arena.order().size() - static_cast<std::size_t>(keep);
    std::vector<int32_t> doomed;
    for (int32_t id : arena.order()) {
        if (doomed.size() == excess) break;
        if (std::find(pins, pins + pin_count, id) == pins + pin_count) doomed.push_back(id);
    }
    for (int32_t id : doomed) arena.erase(id);
}
"""

# What a linefill and its two lines have to do with each other, for a script
# that makes one. ``filled`` is the member ``_pf_filled_line_``: with it a new
# line, the usual case, costs one comparison and no search.
LINEFILL_CPP = """\
// Two lines have one linefill, whichever of them is named first: a second call
// for them gives the one that stands. filled is the youngest line that has had
// one, so a pair with a younger line has none.
inline Linefill _pf_one_linefill(DrawingArena<LinefillRec>& fills, Linefill made, int& filled) {
    const int line1 = pf_linefill_get_line1(fills, made).id;
    const int line2 = pf_linefill_get_line2(fills, made).id;
    const int older = std::min(line1, line2), younger = std::max(line1, line2);
    if (younger > filled) {
        filled = younger;
        return made;
    }
    for (int32_t id : fills.order()) {
        const int one = pf_linefill_get_line1(fills, Linefill{id}).id;
        const int two = pf_linefill_get_line2(fills, Linefill{id}).id;
        if (id != made.id && std::min(one, two) == older && std::max(one, two) == younger) {
            fills.erase(made.id);
            return Linefill{id};
        }
    }
    return made;
}
// A line that the script deletes takes its linefills along. One that goes by the
// count of lines leaves them.
inline void _pf_delete_line(DrawingArena<LineRec>& lines, DrawingArena<LinefillRec>& fills,
                            Line line) {
    if (!lines.alive(line.id)) return;
    pf_line_delete(lines, line);
    std::vector<int32_t> doomed;
    for (int32_t id : fills.order()) {
        const Linefill fill{id};
        if (pf_linefill_get_line1(fills, fill).id == line.id
                || pf_linefill_get_line2(fills, fill).id == line.id) doomed.push_back(id);
    }
    for (int32_t id : doomed) fills.erase(id);
}
"""

# Drawing kinds TradingView collects, with their member collector.
DRAWING_COLLECTED = {
    "line": "_pf_collect_lines_",
    "box": "_pf_collect_boxes_",
    "label": "_pf_collect_labels_",
    "linefill": "_pf_collect_linefills_",
    "polyline": "_pf_collect_polylines_",
}
# TradingView keeps up to max_<kind>_count + 5 live drawings of a kind.
DRAWING_COLLECTION_SLACK = 6

# ---------------------------------------------------------------------------
# The constructors' parameters in their places, from the table of signatures.
# Only the GEOMETRY names are consumed downstream; every other (visual) name is
# merged-and-dropped. Two overloads each: scalar coords, then chart.point.
# ---------------------------------------------------------------------------
def _constructor_forms(name: str) -> list[list[str]]:
    return [[parameter.name for parameter in form.params]
            for form in sigs.DISPLAY_FUNCTIONS[name].signatures]


_LINE_CTOR, _LINE_CTOR_PTS = _constructor_forms("line.new")
_BOX_CTOR, _BOX_CTOR_PTS = _constructor_forms("box.new")
_LABEL_CTOR, _LABEL_CTOR_PTS = _constructor_forms("label.new")
_LINEFILL_CTOR, = _constructor_forms("linefill.new")
# Each overload, keyed by (type, built from chart points): its parameters and
# those whose value reaches the arena.
_DRAWING_CTORS = {
    ("line", False): (_LINE_CTOR, {"x1", "y1", "x2", "y2", "xloc", "extend"}),
    ("line", True): (_LINE_CTOR_PTS, {"first_point", "second_point", "xloc"}),
    ("box", False): (_BOX_CTOR, {"left", "top", "right", "bottom", "xloc"}),
    ("box", True): (_BOX_CTOR_PTS, {"top_left", "bottom_right", "xloc"}),
    ("label", False): (_LABEL_CTOR, {"x", "y", "text", "xloc", "yloc"}),
    ("label", True): (_LABEL_CTOR_PTS, {"point", "text", "xloc", "yloc"}),
    ("linefill", False): (_LINEFILL_CTOR, {"line1", "line2"}),
}


# ---------------------------------------------------------------------------
# Method classification per type. GEOMETRY methods emit real arena calls;
# *_NOOP visual setters emit pf_noop (args evaluated + discarded).
# ---------------------------------------------------------------------------
LINE_METHODS = frozenset({
    "get_x1", "get_x2", "get_y1", "get_y2", "get_price",
    "set_x1", "set_x2", "set_y1", "set_y2", "set_xy1", "set_xy2",
    "set_first_point", "set_second_point", "set_xloc", "copy", "delete",
})
LINE_NOOP = frozenset({"set_color", "set_style", "set_width", "set_extend"})

BOX_METHODS = frozenset({
    "get_left", "get_right", "get_top", "get_bottom",
    "set_left", "set_right", "set_top", "set_bottom",
    "set_lefttop", "set_rightbottom",
    "set_top_left_point", "set_bottom_right_point", "set_xloc",
    "copy", "delete",
})
BOX_NOOP = frozenset({
    "set_border_color", "set_border_width", "set_border_style", "set_bgcolor",
    "set_extend", "set_text", "set_text_color", "set_text_size",
    "set_text_halign", "set_text_valign", "set_text_font_family",
    "set_text_wrap", "set_text_formatting",
})

LABEL_METHODS = frozenset({
    "get_x", "get_y", "get_text",
    "set_x", "set_y", "set_xy", "set_point", "set_xloc", "set_yloc",
    "set_text", "copy", "delete",
})
LABEL_NOOP = frozenset({
    "set_color", "set_style", "set_textcolor", "set_size", "set_textalign",
    "set_tooltip", "set_text_font_family", "set_text_formatting",
})

LINEFILL_METHODS = frozenset({"get_line1", "get_line2", "delete"})
LINEFILL_NOOP = frozenset({"set_color"})

# The parameters a geometry method takes after its handle ``id``, in Pine's
# order. A method without an entry takes the handle alone.
_DRAWING_METHOD_PARAMS = {
    ("line", "get_price"): ("x",),
    ("line", "set_x1"): ("x",), ("line", "set_x2"): ("x",),
    ("line", "set_y1"): ("y",), ("line", "set_y2"): ("y",),
    ("line", "set_xy1"): ("x", "y"), ("line", "set_xy2"): ("x", "y"),
    ("line", "set_first_point"): ("point",),
    ("line", "set_second_point"): ("point",),
    ("line", "set_xloc"): ("x1", "x2", "xloc"),
    ("box", "set_left"): ("left",), ("box", "set_right"): ("right",),
    ("box", "set_top"): ("top",), ("box", "set_bottom"): ("bottom",),
    ("box", "set_lefttop"): ("left", "top"),
    ("box", "set_rightbottom"): ("right", "bottom"),
    ("box", "set_top_left_point"): ("point",),
    ("box", "set_bottom_right_point"): ("point",),
    ("box", "set_xloc"): ("left", "right", "xloc"),
    ("label", "set_x"): ("x",), ("label", "set_y"): ("y",),
    ("label", "set_xy"): ("x", "y"), ("label", "set_point"): ("point",),
    ("label", "set_xloc"): ("x", "xloc"), ("label", "set_yloc"): ("yloc",),
    ("label", "set_text"): ("text",),
}

# Scalar getter -> C++ return type. (linefill.get_line1/2 return a Line handle,
# typed via _type_spec_from_expr -> udt, not here.) x-coords are int64_t,
# y-coords/prices double, label text std::string.
_DRAWING_GETTER_RET = {
    ("line", "get_x1"): "int64_t", ("line", "get_x2"): "int64_t",
    ("line", "get_y1"): "double", ("line", "get_y2"): "double",
    ("line", "get_price"): "double",
    ("box", "get_left"): "int64_t", ("box", "get_right"): "int64_t",
    ("box", "get_top"): "double", ("box", "get_bottom"): "double",
    ("label", "get_x"): "int64_t", ("label", "get_y"): "double",
    ("label", "get_text"): "std::string",
}

# The getters of an x-coord: the number of a bar, or a time.
DRAWING_X_GETTERS = frozenset(
    method for (_dtype, method), cpp_type in _DRAWING_GETTER_RET.items()
    if cpp_type == "int64_t"
)

# Per-type lookup (geometry, noop) used by the dispatcher and support_checker.
DRAWING_METHODS_BY_TYPE = {
    "line": (LINE_METHODS, LINE_NOOP),
    "box": (BOX_METHODS, BOX_NOOP),
    "label": (LABEL_METHODS, LABEL_NOOP),
    "linefill": (LINEFILL_METHODS, LINEFILL_NOOP),
}

# Only these built-in methods can take a drawing as their receiver.
# Constructors such as line.new use the namespace, so leave new out to
# keep Type.new available for user-defined types. A method such as
# ln.slope() still resolves to the script's own definition.
ALL_DRAWING_METHODS = (
    LINE_METHODS | LINE_NOOP | BOX_METHODS | BOX_NOOP
    | LABEL_METHODS | LABEL_NOOP | LINEFILL_METHODS | LINEFILL_NOOP
)


class DrawingVisitor:
    """Drawing-objects-as-data emit helpers. Mixed into ``CodeGen``."""

    def _emit_table_change(self, node: FuncCall) -> str:
        """Bind position and handle in both namespace and method calls."""
        member = node.callee.member
        if member == "new":
            place = node.args[0] if node.args else node.kwargs.get("position")
            self._require_arguments("table.new", node, ("position",), (place,))
            return self._call_keeping_effects(
                node, TABLE_PARAMS,
                [arg for arg in (*node.args, *node.kwargs.values()) if arg is not place],
                lambda: f"_pf_tables_.make({self._visit_expr(place)})")

        table, args = node.callee.object, node.args
        if not ValueBindings.is_table(table):
            table = args[0] if args else node.kwargs.get("table_id")
            self._require_arguments(f"table.{member}", node, ("table_id",), (table,))
            args = args[1:]
        if member == "delete":
            return f"_pf_tables_.erase({self._visit_expr(table)})"
        place = args[0] if args else node.kwargs.get("position")
        self._require_arguments("table.set_position", node, ("position",), (place,))

        def move():
            return f"_pf_tables_.move({self._visit_expr(table)}, {self._visit_expr(place)})"

        return self._staged_parts_expr(node, [table, place], move) or move()

    @staticmethod
    def _drawing_list_storage(kind):
        """The live order, the array's element type and the ID within a row."""
        if kind == "table":
            return "_pf_tables_.order()", "double", ".id"
        return f"{DRAWING_ARENA[kind]}.order()", DRAWING_TYPE_TO_CPP[kind], ""

    def _emit_drawing_all_snapshot(self, kind):
        # Copy IDs, not records. Deleting a drawing cannot invalidate iteration
        # over this array, and a setter still writes through the handle.
        order, handle, field = self._drawing_list_storage(kind)
        return (
            f"([&]() {{ std::vector<{handle}> __pf_snapshot; "
            f"for (auto __pf_id : {order}) "
            f"__pf_snapshot.push_back({handle}{{__pf_id{field}}}); "
            f"return __pf_snapshot; }}())"
        )

    def _emit_drawing_all_read(self, node):
        from ..drawing_all import drawing_all_read
        call = drawing_all_read(node, self._func_info_map)
        if call is None:
            return None
        kind, method, arguments = call
        args = self._array_method_arg_nodes(method, arguments)
        if len(args) != (method == "get") or None in args or (
                method != "get" and arguments.kwargs):
            return None  # The call of an array says what is wrong with it.
        if any(isinstance(part, FuncCall)
               and drawing_all_read(part, self._func_info_map) is None
               and self._may_have_effects(part)
               for arg in args for part in self._walk_ast(arg)):
            # The list is read before the index, which can make or delete a
            # drawing: the call of an array takes its copy first.
            return None
        # The live order contains only drawings still standing, oldest first.
        # Each read borrows it afresh, so delete/collection is visible to the
        # next read. Every other use of the list takes a separate snapshot.
        order, handle, field = self._drawing_list_storage(kind)
        if method == "size":
            return f"static_cast<int>({order}.size())"
        operation = self._array_operation(method, node)
        read = operation(order, [self._visit_expr(arg) for arg in args])
        return f"{handle}{{{read}{field}}}"

    # ------------------------------------------------------------------
    # Enum / extend lowering helpers
    # ------------------------------------------------------------------
    def _drawing_option(self, node, default):
        if node is None:
            return default
        resolver = self._visual_constants()
        source = resolver.stable_source(node)
        proof = resolver.expression(source)
        if proof is not None and proof.pine_type == PineType.STRING and not self._may_have_effects(source):
            return proof.value
        return None

    def _lower_location(self, node, namespace, enum, default, cpp=None) -> str:
        """Convert a string value to the arena enum at the point of use."""
        values = CONSTANT_GROUPS[namespace]
        known = self._drawing_option(node, values[default])
        if known is not None:
            member = next((name for name, value in values.items() if value == known), default)
            return f"{enum}::{member}"

        def convert(args):
            result = f"{enum}::{default}"
            for name, value in values.items():
                if name != default:
                    result = f'(({args[0]}) == "{value}" ? {enum}::{name} : {result})'
            return result

        return evaluate_args_once([cpp if cpp is not None else self._visit_expr(node)],
                                  [0], convert, "_pf_str_a")

    def _lower_xloc(self, node, cpp=None) -> str:
        return self._lower_location(node, "xloc", "XLoc", "bar_index", cpp)

    def _lower_yloc(self, node, cpp=None) -> str:
        return self._lower_location(node, "yloc", "YLoc", "price", cpp)

    def _lower_extend(self, node, arena, geometry) -> str:
        """Split one extension value into the two flags of pf_line_new."""
        values = CONSTANT_GROUPS["extend"]
        known = self._drawing_option(node, values["none"])

        def allocate(args):
            def enabled(side):
                if known is not None:
                    return str(known in (values[side], values["both"])).lower()
                return f'({args[-1]} == "{values[side]}" || {args[-1]} == "{values["both"]}")'

            return (f"pf_line_new({arena}, {', '.join(args[:len(geometry)])}, "
                    f"{enabled('left')}, {enabled('right')})")

        if known is not None:
            return allocate(geometry)
        return evaluate_args_once([*geometry, self._visit_expr(node)], [len(geometry)],
                                  allocate, "_pf_str_a")

    @staticmethod
    def _is_chart_point_callee(callee) -> bool:
        """True for ``chart.point.<member>(...)`` callees."""
        return (
            isinstance(callee, MemberAccess)
            and isinstance(callee.object, MemberAccess)
            and isinstance(callee.object.object, Identifier)
            and callee.object.object.name == "chart"
            and callee.object.member == "point"
        )

    # ------------------------------------------------------------------
    # Constructor (CREATE) lowering
    # ------------------------------------------------------------------
    @staticmethod
    def _merge_drawing_args(node: FuncCall, param_names: list[str]) -> dict:
        """Map positional args + kwargs onto ``param_names`` -> {name: node}."""
        vals: dict = {}
        for i, a in enumerate(node.args):
            if i < len(param_names):
                vals[param_names[i]] = a
        for k, v in node.kwargs.items():
            vals[k] = v
        return vals

    def _drawing_ctor_is_points(self, node: FuncCall) -> bool:
        """Pick the chart.point overload when the first geometry arg is a
        ChartPoint (inferred TypeSpec udt('chart.point')) or a point kwarg is
        supplied."""
        for k in ("first_point", "top_left", "point"):
            if k in node.kwargs:
                return True
        if node.args:
            spec = self._type_spec_from_expr(node.args[0])
            if spec is not None and spec.kind == "udt" and spec.name == "chart.point":
                return True
        return False

    def _drawing_ctor_parameters(self, dtype: str, node: FuncCall) -> list[str]:
        """The parameter list of the ``<dtype>.new`` overload ``node`` calls."""
        if dtype == "linefill":
            return _LINEFILL_CTOR
        scalar, points = {
            "line": (_LINE_CTOR, _LINE_CTOR_PTS),
            "box": (_BOX_CTOR, _BOX_CTOR_PTS),
            "label": (_LABEL_CTOR, _LABEL_CTOR_PTS),
        }[dtype]
        return points if self._drawing_ctor_is_points(node) else scalar

    @staticmethod
    def _collected(dtype: str, handle: str) -> str:
        """A new drawing passes through the collector of its kind."""
        return f"{DRAWING_COLLECTED[dtype]}({handle})"

    def _emit_drawing_ctor(self, dtype: str, node: FuncCall) -> str:
        from_points = dtype != "linefill" and self._drawing_ctor_is_points(node)
        params, read = _DRAWING_CTORS[dtype, from_points]
        unread = [arg for name, arg in self._merge_drawing_args(node, params).items()
                  if name not in read]
        return self._call_keeping_effects(
            node, params, unread,
            lambda: self._collected(dtype, self._emit_drawing_alloc(dtype, node)))

    def _emit_polyline_call(self, method: str, node: FuncCall, receiver=None) -> str:
        """A new polyline, or the end of one, with every argument worked out once.

        Its points and its looks are dropped. Binding by parameter order still
        matters: they can call user functions or mutate collections, and
        delete's receiver can itself shift an array.
        """
        params = _POLYLINE_PARAMS.get(method)
        if params is None:
            self._refuse_unknown_function(node)
        args = ([receiver] if receiver is not None else []) + list(node.args)
        if (len(args) > len(params)
                or any(name not in params or name in params[:len(args)]
                       for name in node.kwargs)):
            raise CodegenInvariantError(node)
        values = dict(zip(params, args))
        values.update(node.kwargs)
        if params[0] not in values:
            raise CodegenInvariantError(node)
        arena, handle = DRAWING_ARENA["polyline"], DRAWING_TYPE_TO_CPP["polyline"]
        if method == "delete":
            value = self._visit_rhs_value(values["id"], target_cpp_type=handle)
            return f"{arena}.erase(({value}).id)"
        statements = " ".join(
            f"static_cast<void>({self._visit_expr(values[name])});"
            for name in params if name in values
        )
        created = self._collected("polyline", f"{handle}{{{arena}.alloc({handle}Rec{{}})}}")
        return f"([&]() {{ {statements} return {created}; }}())"

    def _emit_drawing_alloc(self, dtype: str, node: FuncCall) -> str:
        arena = DRAWING_ARENA[dtype]
        if dtype == "linefill":
            vals = self._merge_drawing_args(node, _LINEFILL_CTOR)
            l1 = self._visit_expr(vals["line1"]) if vals.get("line1") is not None else "Line{}"
            l2 = self._visit_expr(vals["line2"]) if vals.get("line2") is not None else "Line{}"
            return f"pf_linefill_new({arena}, {l1}, {l2})"

        use_pts = self._drawing_ctor_is_points(node)

        if dtype == "line":
            vals = self._merge_drawing_args(node, _LINE_CTOR_PTS if use_pts else _LINE_CTOR)
            xloc = self._lower_xloc(vals.get("xloc"))
            if use_pts:
                p1 = self._visit_expr(vals.get("first_point"))
                p2 = self._visit_expr(vals.get("second_point"))
                return f"pf_line_new_pts({arena}, {p1}, {p2}, {xloc})"
            x1 = self._visit_expr(vals.get("x1"))
            y1 = self._visit_expr(vals.get("y1"))
            x2 = self._visit_expr(vals.get("x2"))
            y2 = self._visit_expr(vals.get("y2"))
            x1 = self._coerce_int_slot_with_cast(x1, vals.get("x1"), "int64_t")
            x2 = self._coerce_int_slot_with_cast(x2, vals.get("x2"), "int64_t")
            y1 = self._coerce_int_slot(y1, vals.get("y1"), "double")
            y2 = self._coerce_int_slot(y2, vals.get("y2"), "double")
            return self._lower_extend(vals.get("extend"), arena, [
                x1, f"(double)({y1})", x2, f"(double)({y2})", xloc,
            ])

        if dtype == "box":
            vals = self._merge_drawing_args(node, _BOX_CTOR_PTS if use_pts else _BOX_CTOR)
            xloc = self._lower_xloc(vals.get("xloc"))
            if use_pts:
                tl = self._visit_expr(vals.get("top_left"))
                br = self._visit_expr(vals.get("bottom_right"))
                return f"pf_box_new_pts({arena}, {tl}, {br}, {xloc})"
            left = self._visit_expr(vals.get("left"))
            top = self._visit_expr(vals.get("top"))
            right = self._visit_expr(vals.get("right"))
            bottom = self._visit_expr(vals.get("bottom"))
            left = self._coerce_int_slot_with_cast(left, vals.get("left"), "int64_t")
            right = self._coerce_int_slot_with_cast(right, vals.get("right"), "int64_t")
            top = self._coerce_int_slot(top, vals.get("top"), "double")
            bottom = self._coerce_int_slot(bottom, vals.get("bottom"), "double")
            return (f"pf_box_new({arena}, {left}, (double)({top}), "
                    f"{right}, (double)({bottom}), {xloc})")

        if dtype == "label":
            vals = self._merge_drawing_args(node, _LABEL_CTOR_PTS if use_pts else _LABEL_CTOR)
            yloc = self._lower_yloc(vals.get("yloc"))
            text = (self._visit_expr(vals["text"]) if vals.get("text") is not None
                    else 'std::string("")')
            if use_pts:
                pt = self._visit_expr(vals.get("point"))
                xloc = self._lower_xloc(vals.get("xloc"))
                if xloc == "XLoc::bar_index":
                    return f"pf_label_new_pt({arena}, {pt}, {text}, {yloc})"
                # Read the point and axis once. The text and yloc expressions
                # inside the lambda must still see the script's own names.
                at = self._generated_helper_name(("label", "point"), "_pf_at")
                axis = self._generated_helper_name(("label", "axis"), "_pf_axis")
                point_x = ("::pineforge::pf_point_x" if "pf_point_x" in self._safe_name_bound
                           else "pf_point_x")
                return (
                    f"[&](const ChartPoint& {at}, XLoc {axis}) {{ "
                    f"return pf_label_new({arena}, {point_x}({at}, {axis}), "
                    f"{at}.price, {text}, {axis}, {yloc}); }}({pt}, {xloc})"
                )
            x = self._visit_expr(vals.get("x"))
            y = self._visit_expr(vals.get("y"))
            xloc = self._lower_xloc(vals.get("xloc"))
            x = self._coerce_int_slot_with_cast(x, vals.get("x"), "int64_t")
            y = self._coerce_int_slot(y, vals.get("y"), "double")
            return (f"pf_label_new({arena}, {x}, (double)({y}), "
                    f"{text}, {xloc}, {yloc})")

        raise CodegenInvariantError(node)

    # ------------------------------------------------------------------
    # chart.point — inline aggregate literals (no arena)
    # ------------------------------------------------------------------
    # A field write or an array search can ask for a second translation with
    # point handles (``POINT_HANDLE_CPP``).
    _points_have_names = False
    needs_point_names = False

    def _new_point(self, fields: str) -> str:
        """The C++ of a new chart.point with these fields."""
        if self._points_have_names:
            return f"this->_pf_points_.make(pineforge::ChartPoint{{ {fields} }})"
        return f"ChartPoint{{ {fields} }}"

    def _point_field(self, node: MemberAccess, point: str) -> str:
        """The C++ of the field ``node`` of the chart.point ``point``."""
        written = getattr(self, "_udt_assignment_target", None) is node
        if not self._points_have_names:
            self.needs_point_names |= written
            field = f"{point}.{node.member}"
        elif written:
            field = f"this->_pf_points_.change({point}).{node.member}"
        else:
            field = f"{point}.now().{node.member}"
        if written or CHART_POINT_FIELDS[node.member] == "double":
            return field
        # A point can lack its bar or its time. Both are kept in 64 bits and
        # read as a double, so the missing one has to be a double's na.
        return (f"[&](){{ const int64_t _pf_field = {field}; "
                "return is_na(_pf_field) ? na<double>() : (double)_pf_field; }()")

    def _emit_chart_point(self, func_name: str, node: FuncCall, receiver=None) -> str:
        if func_name == "copy":
            source = (receiver if receiver is not None
                      else self._merge_drawing_args(node, ["id"]).get("id"))
            self._require_arguments("chart.point.copy", node, ("id",), (source,))
            if self._points_have_names:
                point = self._visit_rhs_value(source, target_cpp_type="ChartPoint")
                return f"this->_pf_points_.copy({point})"
            return f"ChartPoint({self._visit_expr(source)})"
        if func_name == "now":
            vals = self._merge_drawing_args(node, ["price"])
            price = (self._visit_expr(vals["price"]) if vals.get("price") is not None
                     else "current_bar_.close")
            if vals.get("price") is not None:
                price = self._coerce_int_slot(price, vals["price"], "double")
            # The expression of a request has a bar_index of its own.
            frame, index = self._security_fallback_frame, "pine_bar_index()"
            if frame is not None and frame["args"][0] in self._security_bar_index_secs:
                index = self._security_bar_index_member(frame["args"][0])
            return self._new_point(
                f".index=(int64_t)({index}), "
                f".time=(int64_t)current_bar_.timestamp, .price=({price})")
        if func_name == "from_index":
            vals = self._merge_drawing_args(node, ["index", "price"])
            idx = self._visit_expr(vals.get("index"))
            price = self._visit_expr(vals.get("price"))
            idx = self._coerce_int_slot_with_cast(idx, vals.get("index"), "int64_t")
            price = self._coerce_int_slot(price, vals.get("price"), "double")
            return self._new_point(f".index={idx}, .time=na<int64_t>(), .price=({price})")
        if func_name == "from_time":
            vals = self._merge_drawing_args(node, ["time", "price"])
            tm = self._visit_expr(vals.get("time"))
            price = self._visit_expr(vals.get("price"))
            tm = self._coerce_int_slot_with_cast(tm, vals.get("time"), "int64_t")
            price = self._coerce_int_slot(price, vals.get("price"), "double")
            return self._new_point(f".index=na<int64_t>(), .time={tm}, .price=({price})")
        if func_name == "new":
            vals = self._merge_drawing_args(node, ["time", "index", "price"])
            tm = self._visit_expr(vals.get("time"))
            idx = self._visit_expr(vals.get("index"))
            price = self._visit_expr(vals.get("price"))
            idx = self._coerce_int_slot_with_cast(idx, vals.get("index"), "int64_t")
            tm = self._coerce_int_slot_with_cast(tm, vals.get("time"), "int64_t")
            price = self._coerce_int_slot(price, vals.get("price"), "double")
            return self._new_point(f".index={idx}, .time={tm}, .price=({price})")
        self._refuse_unknown_function(node)

    # ------------------------------------------------------------------
    # Namespace-functional + method-form dispatch
    # ------------------------------------------------------------------
    def _emit_drawing_namespace_call(self, namespace: str, func_name: str, node: FuncCall) -> str:
        """``line.new(...)`` / ``line.get_y2(ln)`` / ``linefill.new(l1,l2,c)`` …"""
        if func_name == "new":
            return self._emit_drawing_ctor(namespace, node)
        return self._emit_drawing_method(namespace, func_name, node)

    def _emit_drawing_method(self, dtype: str, method: str, node: FuncCall, receiver=None) -> str:
        """Bind the handle from the receiver or the namespace call's id slot."""
        if dtype == "polyline":
            return self._emit_polyline_call(method, node, receiver=receiver)
        if dtype == "chart.point":
            return self._emit_chart_point(method, node, receiver=receiver)
        arena = DRAWING_ARENA[dtype]
        geometry, noop = DRAWING_METHODS_BY_TYPE[dtype]
        if method not in geometry and method not in noop:
            self._refuse_unknown_function(node)
        arg_nodes = node.args
        if method in noop:
            # Every visual setter has just one value after id. Once id is
            # bound, the remaining keyword occupies that same value slot.
            named = self._merge_drawing_args(node, ["id"] if receiver is None else [])
            if receiver is None:
                receiver = named.pop("id", None)
                if receiver is None:
                    self._require_arguments(f"{dtype}.{method}", node, ("id",), ())
                arg_nodes = node.args[1:]
            operands = [receiver, *arg_nodes, *named.values()]
            return self._ordered_user_call_expr(
                "pf_noop", operands, [self._visit_expr(arg) for arg in operands],
                force_stage=self._may_have_effects(receiver),
            )
        params = ("id", *_DRAWING_METHOD_PARAMS.get((dtype, method), ()))
        bound = self._merge_drawing_args(node, params if receiver is None else params[1:])
        if receiver is not None:
            bound["id"] = receiver
        operands = [bound.get(name) for name in params]
        self._require_arguments(f"{dtype}.{method}", node, params, operands)
        receiver, *arg_nodes = operands
        if dtype == "linefill":
            return self._emit_linefill_method(method, arena, receiver)
        recv = self._visit_expr(receiver)
        av = [self._visit_expr(a) for a in arg_nodes]
        emit = {"line": self._emit_line_method, "box": self._emit_box_method,
                "label": self._emit_label_method}[dtype]
        lowered = emit(method, arena, recv, av, arg_nodes)
        if lowered is None:
            raise CodegenInvariantError(node)
        return lowered

    # Getters and setters reach the arena through ``_pf_drawing_get`` /
    # ``_pf_drawing_set`` (DRAWING_LIFETIME_CPP): a deleted, collected or na
    # handle reads na and ignores the write. Every argument is still evaluated.
    @staticmethod
    def _live_get(fn: str, a: str, r: str, *args: str) -> str:
        extra = "".join(", " + x for x in args)
        return f"_pf_drawing_get({fn}, {a}, {r}{extra})"

    @staticmethod
    def _live_set(fn: str, a: str, r: str, *args: str) -> str:
        extra = "".join(", " + x for x in args)
        return f"_pf_drawing_set({fn}, {a}, {r}{extra})"

    def _emit_line_method(self, m, a, r, av, raw) -> str | None:
        get, put = self._live_get, self._live_set
        if m in ("get_x1", "get_x2", "get_y1", "get_y2"):
            return get(f"pf_line_{m}", a, r)
        if m == "get_price":
            return get("pf_line_get_price", a, r, self._coerce_int_slot_with_cast(av[0], raw[0], 'int64_t'))
        if m in ("set_x1", "set_x2"):
            return put(f"pf_line_{m}", a, r, self._coerce_int_slot_with_cast(av[0], raw[0], 'int64_t'))
        if m in ("set_y1", "set_y2"):
            y = self._coerce_int_slot(av[0], raw[0], "double")
            return put(f"pf_line_{m}", a, r, f"(double)({y})")
        if m in ("set_xy1", "set_xy2"):
            y = self._coerce_int_slot(av[1], raw[1], "double")
            return put(f"pf_line_{m}", a, r, self._coerce_int_slot_with_cast(av[0], raw[0], 'int64_t'), f"(double)({y})")
        if m in ("set_first_point", "set_second_point"):
            return put(f"pf_line_{m}", a, r, av[0])
        if m == "set_xloc":
            return put("pf_line_set_xloc", a, r, self._coerce_int_slot_with_cast(av[0], raw[0], 'int64_t'), self._coerce_int_slot_with_cast(av[1], raw[1], 'int64_t'), self._lower_xloc(raw[2], av[2]))
        if m == "copy":
            return self._collected("line", f"pf_line_copy({a}, {r})")
        if m == "delete":
            if self._makes_linefills:
                return f"_pf_delete_line({a}, {DRAWING_ARENA['linefill']}, {r})"
            return f"pf_line_delete({a}, {r})"
        return None

    def _emit_box_method(self, m, a, r, av, raw) -> str | None:
        get, put = self._live_get, self._live_set
        if m in ("get_left", "get_right", "get_top", "get_bottom"):
            return get(f"pf_box_{m}", a, r)
        if m in ("set_left", "set_right"):
            return put(f"pf_box_{m}", a, r, self._coerce_int_slot_with_cast(av[0], raw[0], 'int64_t'))
        if m in ("set_top", "set_bottom"):
            y = self._coerce_int_slot(av[0], raw[0], "double")
            return put(f"pf_box_{m}", a, r, f"(double)({y})")
        if m in ("set_lefttop", "set_rightbottom"):
            y = self._coerce_int_slot(av[1], raw[1], "double")
            return put(f"pf_box_{m}", a, r, self._coerce_int_slot_with_cast(av[0], raw[0], 'int64_t'), f"(double)({y})")
        if m in ("set_top_left_point", "set_bottom_right_point"):
            return put(f"pf_box_{m}", a, r, av[0])
        if m == "set_xloc":
            return put("pf_box_set_xloc", a, r, self._coerce_int_slot_with_cast(av[0], raw[0], 'int64_t'), self._coerce_int_slot_with_cast(av[1], raw[1], 'int64_t'), self._lower_xloc(raw[2], av[2]))
        if m == "copy":
            return self._collected("box", f"pf_box_copy({a}, {r})")
        if m == "delete":
            return f"pf_box_delete({a}, {r})"
        return None

    def _emit_label_method(self, m, a, r, av, raw) -> str | None:
        get, put = self._live_get, self._live_set
        if m in ("get_x", "get_y", "get_text"):
            return get(f"pf_label_{m}", a, r)
        if m == "set_x":
            return put("pf_label_set_x", a, r, self._coerce_int_slot_with_cast(av[0], raw[0], 'int64_t'))
        if m == "set_y":
            y = self._coerce_int_slot(av[0], raw[0], "double")
            return put("pf_label_set_y", a, r, f"(double)({y})")
        if m == "set_xy":
            y = self._coerce_int_slot(av[1], raw[1], "double")
            return put("pf_label_set_xy", a, r, self._coerce_int_slot_with_cast(av[0], raw[0], 'int64_t'), f"(double)({y})")
        if m == "set_point":
            return put("pf_label_set_point", a, r, av[0])
        if m == "set_xloc":
            return put("pf_label_set_xloc", a, r, self._coerce_int_slot_with_cast(av[0], raw[0], 'int64_t'), self._lower_xloc(raw[1], av[1]))
        if m == "set_yloc":
            return put("pf_label_set_yloc", a, r, self._lower_yloc(raw[0], av[0]))
        if m == "set_text":
            return put("pf_label_set_text", a, r, av[0])
        if m == "copy":
            return self._collected("label", f"pf_label_copy({a}, {r})")
        if m == "delete":
            return f"pf_label_delete({a}, {r})"
        return None

    def _emit_linefill_method(self, method, arena, receiver) -> str:
        if method == "delete":
            return f"pf_linefill_delete({arena}, {self._visit_expr(receiver)})"
        # A deleted fill still has a record. A missing fill has none, and
        # the lines themselves have their own liveness checks.
        fill = self._visit_rhs_value(receiver, target_cpp_type=DRAWING_TYPE_TO_CPP["linefill"])
        return (
            f"[&](Linefill _pf_fill) {{ return _pf_fill.id < 0 || _pf_fill.id >= {arena}.size() "
            f"? Line{{}} : pf_linefill_{method}({arena}, _pf_fill); }}({fill})"
        )

    def _drawing_call_return_cpp(self, node: FuncCall) -> str | None:
        """C++ scalar return type for a drawing GETTER call, else None.

        Covers both the namespace-functional form (``label.get_text(lb)``) and
        the method form (``lb.get_text()``). Used by ``_infer_type`` /
        ``_type_for_decl`` so the receiving local declares as the right scalar
        (an int64_t x-coord, a double y-coord, or a std::string label text)
        instead of the analyzer's default double.
        """
        callee = node.callee
        if not isinstance(callee, MemberAccess):
            return None
        return _DRAWING_GETTER_RET.get((self._drawing_type_called(callee), callee.member))

    def _drawing_type_called(self, callee: MemberAccess) -> str | None:
        """The drawing type whose function or method ``callee`` is, else None.
        A value can have the name of a namespace (``f(label polyline)``): its
        own type decides, as when the call is written."""
        kinds = (*DRAWING_NS, "polyline")
        namespace = ValueBindings.unbound_qualifier(callee)
        if namespace not in kinds:
            spec = self._type_spec_from_expr(callee.object)
            if (spec is not None and spec.kind == "udt"
                    and spec.name in DRAWING_TYPE_TO_CPP):
                return spec.name
            _name, namespace = self._resolve_callee(callee)
        return namespace if namespace in kinds else None

    def _drawing_call_is_void(self, node) -> bool:
        """True if ``node`` is a drawing call that lowers to a VOID C++
        expression (setters, ``delete``, visual-noop) — i.e. it cannot be used
        as a return value / RHS. Constructors (``new``), ``copy`` and getters
        return a value. Used by UDF last-expression lowering so a function whose
        final statement is e.g. ``label.set_text(lb, ...)`` emits it as a
        statement instead of ``return pf_label_set_text(...);``.
        """
        if not isinstance(node, FuncCall) or not isinstance(node.callee, MemberAccess):
            return False
        method = node.callee.member
        dtype = self._drawing_type_called(node.callee)
        if dtype is None:
            return False
        if dtype == "polyline":
            return method == "delete"
        if method in ("new", "copy") or method.startswith("get_"):
            return False                      # a handle, or what a getter reads
        geometry, noop = DRAWING_METHODS_BY_TYPE.get(dtype, (frozenset(), frozenset()))
        # any other recognised drawing method is a setter / delete / visual-noop
        return method in geometry or method in noop

    def _call_is_void(self, node) -> bool:
        """True if ``node`` is a call that lowers to a VOID (or non-scalar) C++
        expression and so cannot be used as a function's return value / RHS.

        Covers drawing setters/delete/visual-noop (delegated to
        ``_drawing_call_is_void``), the Pine array MUTATOR methods whose C++
        lowering is void / an iterator (``array.push/insert/clear/set/fill/
        sort/reverse/concat/unshift``), matrix mutators whose runtime lowering
        returns void, and terminal map ``clear``/``put_all`` calls. A function
        ending in one of these calls must emit it as a statement with a default
        return, never ``return <void-expression>;``.
        """
        if not isinstance(node, FuncCall) or not isinstance(node.callee, MemberAccess):
            return False
        method = node.callee.member
        direct_spec = self._type_spec_from_expr(node.callee.object)
        direct_receiver_name = method_receiver_type_name(direct_spec)
        direct_method_info = (
            getattr(self, "_func_info_map", {}).get(
                f"{direct_receiver_name}.{method}"
            )
            if direct_receiver_name is not None
            else None
        )
        # Exact typed user methods have dispatch precedence over every builtin
        # family. Resolve that once before drawing/array/matrix/map terminal
        # classification, including when a parameter named after a namespace
        # (for example ``array`` or ``label``) is the authored receiver.
        if direct_method_info is not None and getattr(
            direct_method_info, "is_udt_method", False
        ):
            return False

        if self._drawing_call_is_void(node):
            return True
        receiver = node.callee.object
        if (isinstance(receiver, Identifier)
                and (receiver.name, method) in _VOID_BUILTIN_CALLS):
            return True
        if (isinstance(receiver, MemberAccess)
                and isinstance(receiver.object, Identifier)
                and receiver.object.name == "strategy"
                and receiver.member == "risk"):
            # strategy.risk.* setters are statements (see _visit_stmt).
            return True
        _fn, ns = self._resolve_callee(node.callee)

        if method in _MATRIX_VOID_METHODS:
            # Resolve the exact matrix receiver for both established spellings:
            # ``matrix.set(id, ...)`` and ``id.set(...)``.
            functional_namespace = ns == "matrix" and (
                direct_spec is None or direct_spec.kind != "matrix"
            )
            recv_spec = direct_spec
            if functional_namespace:
                recv_spec = (
                    self._type_spec_from_expr(node.args[0])
                    if node.args
                    else None
                )
            if recv_spec is not None and recv_spec.kind == "matrix":
                return True

        if method in _ARRAY_VOID_METHODS:
            # array.<method>(arr, ...) namespace form OR arr.<method>(...)
            # method form on a std::vector receiver.
            if ns == "array":
                return True
            if direct_spec is not None and direct_spec.kind == "array":
                return True

        if method not in _MAP_VOID_METHODS:
            return False
        param_names = sigs.get_param_names("map", method)
        if param_names is None:
            return False

        def fits(names) -> bool:
            # A valid named binding has the same void result as its positional
            # twin. Leave malformed bindings to the map emitter's diagnostics.
            given = [*names[:len(node.args)], *node.kwargs]
            return len(node.args) <= len(names) and sorted(given) == sorted(names)

        if ns == "map" and fits(param_names):
            return True
        recv_spec = direct_spec
        if (isinstance(receiver, Identifier)
                and not self._collection_name_is_lexically_shadowed(receiver.name)):
            # A parameter hides a variable of its name; a local hides both.
            recv_spec = (getattr(self, "_current_func_param_specs", {}).get(receiver.name)
                         or direct_spec)
        return recv_spec is not None and recv_spec.kind == "map" and fits(param_names[1:])

    def _gives_nothing(self, node: FuncCall) -> bool:
        """Whether ``node`` calls a built-in that gives nothing, in C++ neither.

        ``_call_is_void`` tells how a function or an arm ends. This one can be
        asked outside the function that holds the call: a receiver has the type
        of its declaration. ``array.concat`` gives its array.
        """
        if not isinstance(node.callee, MemberAccess) or id(node) in self._wide_method_call_bindings():
            return False
        receiver, method = node.callee.object, node.callee.member
        _name, kind = self._effect_builtin_callee(node)
        if kind is None:
            spec = (self._declared_type_spec(receiver) if isinstance(receiver, Identifier)
                    else self._type_spec_from_expr(receiver))
            if spec is not None:
                kind = spec.name if spec.kind == "udt" else spec.kind
        if kind in self._udt_defs:
            return False
        if kind in DRAWING_METHODS_BY_TYPE:
            geometry, noop = DRAWING_METHODS_BY_TYPE[kind]
            return (method in geometry or method in noop) and (
                method != "copy" and not method.startswith("get_"))
        return ((kind, method) in _VOID_BUILTIN_CALLS
                or method in _VOID_COLLECTION_METHODS.get(kind, ()))

    def _uses_every_argument(self, node: FuncCall) -> bool:
        """Whether every argument of ``node`` becomes a value in the C++. A plot,
        an order or a function that never reads a parameter can drop one."""
        name, namespace = self._effect_builtin_callee(node)
        if namespace is not None:
            return namespace in _VALUE_NAMESPACES
        if name is not None:
            return name in _VALUE_FUNCTIONS
        info = self._tuple_call_info(node)
        return (info is not None and info.node is not None
                and not self._unread_parameters(info))

    # ------------------------------------------------------------------
    # Drawing lifetime: na(), the collection and its pins
    # ------------------------------------------------------------------
    def _drawing_na_expr(self, arg) -> str | None:
        """``na(<a drawing>)`` asks the arena, which knows a deleted or
        collected one; ``is_na`` sees only a na handle."""
        tables = self._observed_table_types
        if tables is not None and tables.type_of(arg) == "table":
            return f"_pf_tables_.missing({self._visit_expr(arg)})"
        if not getattr(self, "_uses_drawing", False):
            return None
        spec = self._type_spec_from_expr(arg)
        if spec is None or spec.kind != "udt" or spec.name not in DRAWING_ARENA:
            return None
        return f"_pf_drawing_na({DRAWING_ARENA[spec.name]}, {self._visit_expr(arg)})"

    _DRAWING_PIN_DECL = re.compile(
        r"^    (?:Series<({0})>|({0})) (\w+)\b".format(
            "|".join(map(DRAWING_TYPE_TO_CPP.get, DRAWING_COLLECTED))))

    @classmethod
    def _drawing_pin_members(cls, declarations: list[str]) -> dict[str, list[str]]:
        """The current value of every drawing-typed pinning variable, per kind.

        ``declarations`` are the generated member lines of the ``var`` /
        ``varip`` variables (global, block and callable, with their
        per-call-site and fresh clones) and of the non-var variables whose
        history is read. TradingView keeps a drawing one of them holds. A
        drawing held only by an array, an object field, a local or a plain
        non-var variable is collectable, as is one a ``var`` held before it
        was reassigned (tests/fixtures/drawing_lifetime ``w9dg-pin-*``).
        """
        kinds = {DRAWING_TYPE_TO_CPP[kind]: kind for kind in DRAWING_COLLECTED}
        pins: dict[str, list[str]] = {kind: [] for kind in kinds.values()}
        for line in declarations:
            match = cls._DRAWING_PIN_DECL.match(line)
            if match is None:
                continue
            series, plain, name = match.groups()
            current = f"this->{name}[0]" if series else f"this->{name}"
            pins[kinds[series or plain]].append(f"{current}.id")
        return pins

    def _emit_drawing_collectors(self, lines: list[str]) -> None:
        """One collector per collected kind: a new drawing passes through it,
        and the one that makes the kind's live count reach its
        max_<kind>_count + 6 deletes the oldest drawings no pinning variable
        (``_drawing_pin_members``) holds. Two lines have one linefill
        (``LINEFILL_CPP``)."""
        pins = getattr(self, "_drawing_pins", None) or {}
        capacity = self._drawing_capacity
        for dtype, keep in self._drawing_caps.items():
            collector = DRAWING_COLLECTED[dtype]
            handle = DRAWING_TYPE_TO_CPP[dtype]
            arena = DRAWING_ARENA[dtype]
            held = ", ".join(["_pf_new.id", *pins.get(dtype, ())])
            lines.append(f"    {handle} {collector}({handle} _pf_new) {{")
            if dtype == "linefill":
                lines.append(
                    f"        _pf_new = _pf_one_linefill(this->{arena}, _pf_new, this->_pf_filled_line_);")
            lines.extend([
                f"        if ((int)this->{arena}.order().size() >= {keep + DRAWING_COLLECTION_SLACK}) {{",
                f"            const int32_t _pf_held[] = {{{held}}};",
                f"            _pf_collect_drawings(this->{arena}, {keep}, _pf_held,",
                "                                 sizeof(_pf_held) / sizeof(_pf_held[0]));",
                "        }",
            ])
            if capacity is not None:
                english = self._cpp_string_escape(
                    f"The script keeps more than {capacity} live drawings of one type; "
                    "the configured drawing capacity is exceeded."
                )
                lines.append(
                    f"        if ((int)this->{arena}.order().size() > {capacity}) "
                    f'_PF_LIMIT_STOP("live_drawings", {capacity}LL, "{english}");'
                )
            lines.extend([
                "        return _pf_new;",
                "    }",
            ])

    # ------------------------------------------------------------------
    # _uses_drawing detection + arena caps and forms
    # ------------------------------------------------------------------
    def _settle_drawing_arenas(self, lines: list[str], class_code: str) -> None:
        """Keep deleted drawings of a kind where the emitted code reads one.

        ``copy()`` of a deleted drawing copies what it was, and a deleted
        linefill still names its two lines. The arenas are declared, and made
        anew for each run, before the bodies that may hold such a call are
        emitted.
        """
        if not self._uses_drawing:
            return
        for kind in DRAWING_COLLECTED:
            reader = "get_line[12]" if kind == "linefill" else "copy"
            arena = DRAWING_ARENA[kind]
            # Our own functions read the lines of a linefill that stands.
            if not re.search(rf"\bpf_{kind}_{reader}\({arena}\b", class_code):
                continue
            places = [
                index for index, line in enumerate(lines)
                if line.endswith(f" {arena}{{_PF_DRAWING_STANDING}};")
                or line.endswith(f"decltype(this->{arena}){{_PF_DRAWING_STANDING}};")
            ]
            if len(places) != 2:  # pragma: no cover - generation invariant
                raise AssertionError(
                    f"generated class lost the member or the reset of its {kind} arena")
            for index in places:
                lines[index] = lines[index].replace(
                    "_PF_DRAWING_STANDING", "_PF_DRAWING_UNBOUNDED")

    def _spec_mentions_drawing(self, spec, kinds=None) -> bool:
        kinds = DRAWING_TYPE_TO_CPP if kinds is None else kinds
        if spec is None:
            return False
        if spec.kind == "udt" and spec.name in kinds:
            return True
        if spec.kind == "array":
            return self._spec_mentions_drawing(spec.element, kinds)
        if spec.kind == "map":
            return (self._spec_mentions_drawing(spec.key, kinds)
                    or self._spec_mentions_drawing(spec.value, kinds))
        if spec.kind == "matrix":
            return self._spec_mentions_drawing(spec.element, kinds)
        return False

    def _drawing_nodes(self) -> list:
        """Every node that can draw, in a tuple and in the head of a loop too.
        The default value of a parameter stands in the notes of its function, a
        traced expression beside the script."""
        def below(roots):
            return [node for root in roots if root is not None
                    for node, _depth in iter_ast_nodes(root)]

        nodes = below((self.ctx.ast, *(
            pragma.expr_node for pragma in self.ctx.pf_trace_pragmas or ())))
        return nodes + below(
            default for node in nodes
            for default in (node.annotations or {}).get("param_defaults") or ())

    def _detect_drawing_usage(self, kinds=None) -> bool:
        """Whether declarations or calls require any of the given handle kinds.

        Unused typed parameters count as well: their type is written.
        """
        kinds = DRAWING_TYPE_TO_CPP if kinds is None else kinds
        for t in self._udt_var_types.values():
            if t in kinds:
                return True
        for spec in self._collection_types.values():
            if self._spec_mentions_drawing(spec, kinds):
                return True
        for specs in self._func_collection_types.values():
            for spec in specs.values():
                if self._spec_mentions_drawing(spec, kinds):
                    return True
        for specs in self._block_collection_types.values():
            for spec in specs.values():
                if self._spec_mentions_drawing(spec, kinds):
                    return True
        for fields in self._udt_field_type_specs.values():
            for spec in fields.values():
                if self._spec_mentions_drawing(spec, kinds):
                    return True
        for _tname, _fields in self._udt_defs.items():
            for f in _fields:
                if self._spec_mentions_drawing(
                    self._type_spec_from_hint_name(f.type_name), kinds,
                ):
                    return True
        from ..drawing_all import drawing_all_kind
        for node in self._drawing_nodes():
            if drawing_all_kind(node) in kinds:
                return True
            hint = getattr(node, "type_hint", None)
            if hint and self._spec_mentions_drawing(
                self._type_spec_from_hint_name(hint), kinds,
            ):
                return True
            for hint in ((getattr(node, "annotations", None) or {}).get(
                "param_type_hints",
            ) or ()):
                if hint and self._spec_mentions_drawing(
                    self._type_spec_from_hint_name(hint), kinds,
                ):
                    return True
            if isinstance(node, FuncCall):
                for hint in self._template_args_from_call(node):
                    if self._spec_mentions_drawing(
                        self._type_spec_from_hint_name(hint), kinds,
                    ):
                        return True
                _fn, ns = self._resolve_callee(node.callee)
                if ns in kinds:
                    return True
                if (isinstance(node.callee, Identifier)
                        and node.callee.name in kinds):
                    return True
                if ("chart.point" in kinds
                        and self._is_chart_point_callee(node.callee)):
                    return True
        return False

    def _compute_drawing_caps(self) -> dict:
        """How many drawings of each collected kind a collection leaves: the count
        in the strategy() header, or its default. Linefills go by the count of
        lines. A script that makes none of them, or has no polyline, needs no collector."""
        from ..ast_nodes import StrategyDecl
        from ..pine_spelling import expr_start
        from .strategy_declaration import strategy_arguments
        header_field = {"line": "max_lines_count", "box": "max_boxes_count",
                        "label": "max_labels_count"}
        if self._makes_linefills:
            header_field["linefill"] = "max_lines_count"
        if self._uses_polyline:
            header_field["polyline"] = "max_polylines_count"
        caps = {key: sigs.STRATEGY_PARAMS_BY_NAME[field].default
                for key, field in header_field.items()}
        for node in self._walk_ast(self.ctx.ast):
            if isinstance(node, StrategyDecl):
                arguments = strategy_arguments(node)
                for key, field in header_field.items():
                    # The declaration's binding has folded a name or an expression.
                    v = self.ctx.strategy_params.get(field)
                    if type(v) is not int:
                        continue
                    if v > DRAWING_DECLARED_COUNT_MAX:
                        # The native factory takes the count as an int32 and refuses more than
                        # DRAWING_DECLARED_COUNT_MAX; a larger written value would wrap when it
                        # is printed into the call, so it is refused here instead of narrowed.
                        self._codegen_error(expr_start(arguments.get(field)),
                                            "Numeric literal exceeds the generated C++ range.")
                    if v > 0:
                        caps[key] = v
        return caps
