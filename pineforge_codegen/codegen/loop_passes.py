"""A loop over closed trades goes on behind the passes that it has made.

A script that adds up its closed trades on every bar reads all of them each time:
with 10,000 trades a run of a million bars makes thousands of millions of passes.
But a closed trade never changes, so most of them give what they gave before.

``kept_passes`` asks what the passes of a ``for`` loop read and what they write,
however the loop is written. They may read closed trades, the counter, variables
of the loop's own body, what is fixed for the whole run, and numbers, bools, texts
and colors from outside. They may write such variables and nothing else: no array,
no field, no drawing, no order, no line in the log. And nothing leaves the loop
before its end.

Such a pass depends on nothing else, so the program keeps what the passes have left
(``LOOP_PASSES_CPP``). The next time it compares all that they depended on: the
start, the step and the direction of the loop, the variables that it writes as they
are ahead of it, and each value from outside. If every one is the same, zeros with
their signs, the loop begins behind its last pass, and else at its start. The passes
are the same code in the same order, so each value stays what it was.

A trade that has yet to close reads as na or 0, and that changes. So the passes hold
for later trades only where each of them reads the trade of its own number, or one at
a written distance from it, and all of these had closed. Otherwise, and where a pass
reads the number of trades, they hold until the next trade closes.

What is kept belongs to the script's state: a calculation that is taken back takes it
along. A run that was saved and loaded begins with the first pass.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..analyzer.qualifiers import _is_fixed_member, _is_pure_call
from ..analyzer.value_bindings import ValueBindings
from ..ast_nodes import (
    Assignment, BinOp, BoolLiteral, BreakStmt, ColorLiteral, ContinueStmt, ExprStmt, ForStmt,
    FuncCall, Identifier, IfStmt, MemberAccess, NaLiteral, NumberLiteral, StringLiteral,
    SwitchStmt, Ternary, TupleAssign, UnaryOp, VarDecl, WhileStmt,
)
from ..limits import iter_ast_nodes, syntax_children
from ..signatures import CLOSED_TRADE_ACCESSOR_METHODS
from .lent_texts import kept_text


LOOP_PASSES_CPP = """// The passes that a loop over closed trades has made. Each of them depends on its number, on
// trades that have closed and on values that the loop finds outside, and writes plain variables
// only. A closed trade never changes. So a loop that begins as it did before goes on behind its
// passes, with what they have left.
template <typename Number, typename Outside, typename Written>
class @TYPE@ {
    struct Made {
        Number start, step, next;  // `next` would be the number of one more pass
        bool down;                 // the loop counts down
        bool lasting;              // the passes read no trade that had yet to close
        int closed;                // so many trades had closed
        Outside outside;
        Written before, behind;    // what the passes write: ahead of the first, behind the last

        Number last() const { return down ? next + step : next - step; }
    };
    Made* made_;
    int closed_;
    bool holds_;

    static bool same(double a, double b) {
        return a == b ? std::signbit(a) == std::signbit(b) : a != a && b != b;
    }
    template <typename Value>
    static bool same(const Value& a, const Value& b) { return a == b; }
    template <typename... Values>
    static bool same(const std::tuple<Values...>& a, const std::tuple<Values...>& b) {
        return same(a, b, std::index_sequence_for<Values...>{});
    }
    template <typename Values, std::size_t... At>
    static bool same([[maybe_unused]] const Values& a, [[maybe_unused]] const Values& b,
                     std::index_sequence<At...>) {
        return (same(std::get<At>(a), std::get<At>(b)) && ...);
    }

public:
    // `makes(number)`: whether the loop makes the pass of this number now.
    template <typename Makes>
    @TYPE@(std::any& place, int closed, Number start, Number step, bool down, Makes makes,
           Outside outside, Written before)
        : made_(std::any_cast<Made>(&place)), closed_(closed) {
        holds_ = made_ && made_->next != start && made_->start == start && made_->step == step
            && made_->down == down && makes(made_->last())
            && (made_->lasting ? made_->closed <= closed : made_->closed == closed)
            && same(made_->outside, outside) && same(made_->before, before);
        if (holds_) return;
        Made none{start, step, start, down, false, closed, std::move(outside), before, before};
        if (made_) *made_ = std::move(none);
        else made_ = &place.emplace<Made>(std::move(none));
    }
    bool holds() const { return holds_; }
    Number next() const { return made_->next; }
    const Written& behind() const { return made_->behind; }
    // `distance`: the furthest trade that a pass reads lies so far behind the one of its own
    // number. Without it the passes hold for this many closed trades alone.
    void keep(Number next, Written behind, std::optional<int> distance = {}) {
        // A step that is missing leaves no number for one more pass.
        if (next == made_->next || is_na(next)) return;
        made_->next = next;
        made_->behind = std::move(behind);
        made_->closed = closed_;
        const std::int64_t furthest = made_->down ? made_->start : made_->last();
        made_->lasting = distance && furthest + *distance < closed_;
    }
};"""

# The C++ types of a plain variable: a number, a bool, a text or a color.
_PLAIN = frozenset({"double", "int", "int64_t", "bool", "std::string"})
_LITERALS = (NumberLiteral, StringLiteral, BoolLiteral, NaLiteral, ColorLiteral)


class _MadeAnew(Exception):
    """The passes read or write something else, so each bar makes them anew."""


@dataclass(frozen=True)
class KeptPasses:
    """What the C++ around a loop needs so that it can go on behind its passes."""

    type_name: str
    place: str  # where the program keeps them
    name: str
    next: str  # the local with the number of the next pass
    outside: tuple[str, ...]  # the values from outside that the passes read
    written: tuple[tuple[str, bool], ...]  # the variables they write, and whether each has a past
    distance: int | None  # see ``keep`` in the C++

    def _values(self) -> str:
        values = (f"{name}[0]" if past else name for name, past in self.written)
        return f"std::make_tuple({', '.join(values)})"

    def begin(self, pad: str, counter_type: str, counter: str, header: tuple[str, str, str],
              test: str) -> list[str]:
        """The lines ahead of the loop. ``test`` is what it asks before each pass."""
        lines = [
            f"{pad}{self.type_name} {self.name}({self.place}, ((int)trades_.size()), "
            f"{', '.join(header)}, [&]({counter_type} {counter}) {{ return {test}; }}, "
            f"std::make_tuple({', '.join(self.outside)}), {self._values()});",
            f"{pad}if ({self.name}.holds()) {{",
        ]
        for position, (name, past) in enumerate(self.written):
            value = f"std::get<{position}>({self.name}.behind())"
            lines.append(f"{pad}    {name}.update({value});" if past
                         else f"{pad}    {name} = {value};")
        return [*lines, f"{pad}}}", f"{pad}{counter_type} {self.next} = {self.name}.next();"]

    def end(self, pad: str) -> str:
        """The line behind the loop."""
        distance = "" if self.distance is None else f", {self.distance}"
        return f"{pad}{self.name}.keep({self.next}, {self._values()}{distance});"


def _counts_trades(node) -> bool:
    """``strategy.closedtrades``, read as a number."""
    return (isinstance(node, MemberAccess) and node.member == "closedtrades"
            and ValueBindings.namespace_name(node.object) == "strategy")


def _reads_a_trade(node) -> bool:
    """``strategy.closedtrades.profit(i)`` and its like."""
    return (isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
            and node.callee.member in CLOSED_TRADE_ACCESSOR_METHODS
            and _counts_trades(node.callee.object))


def _is_first_index(node) -> bool:
    """The number of the oldest trade. The run keeps them all, so it is always 0."""
    return (isinstance(node, MemberAccess) and node.member == "first_index"
            and _counts_trades(node.object))


def _written_distance(node) -> int | None:
    if _is_first_index(node):
        return 0
    if isinstance(node, NumberLiteral) and type(node.value) is int and node.value < 2 ** 31:
        return node.value
    return None


class _Passes:
    """A walk through the passes of a loop: what they read and what they write."""

    def __init__(self, owner, loop: ForStmt) -> None:
        self.owner, self.loop = owner, loop
        self.names = owner.ctx.written_decl_bindings
        self.inside = {id(node) for node, _depth in iter_ast_nodes(loop)
                       if isinstance(node, (VarDecl, TupleAssign, ForStmt))}
        self.read: dict[tuple, Identifier] = {}
        self.written: dict[tuple, Identifier] = {}
        self.distances: set[int] = set()
        self.by_count = False
        self.loops = 0  # the loops of the body that are open here
        self.block(loop.body)
        if not self.written:
            raise _MadeAnew
        self.end(loop.end)

    def end(self, node) -> None:
        """The end is read ahead of every pass. It may be any value that no pass
        changes and that takes no step when it is read."""
        if self.owner._changes_each_time(node) or any(
                isinstance(part, Identifier) and self.names.get(id(part)) in self.written
                # A function can read a variable that the passes write.
                or isinstance(part, FuncCall) and self.is_own(part)
                for part, _depth in iter_ast_nodes(node)):
            raise _MadeAnew

    def is_own(self, call: FuncCall) -> bool:
        """Whether a call can mean a function or a method of the script."""
        callee = call.callee
        return (callee.name in self.owner._func_info_map if isinstance(callee, Identifier)
                else not isinstance(callee, MemberAccess)
                or not (_reads_a_trade(call) or ValueBindings.namespace_name(callee.object)))

    def block(self, statements) -> None:
        for statement in statements:
            self.statement(statement)

    def inner_loop(self, body) -> None:
        self.loops += 1
        self.block(body)
        self.loops -= 1

    def statement(self, node) -> None:
        if isinstance(node, VarDecl):
            if (node.is_var or node.is_varip
                    or self.owner._decl_binding_is_series(id(node), node.name)):
                raise _MadeAnew
            self.value(node.value)
        elif isinstance(node, Assignment):
            self.value(node.value)
            self.write(node.target)
        elif isinstance(node, IfStmt):
            self.value(node.condition)
            self.block(node.body)
            self.block(node.else_body)
        elif isinstance(node, SwitchStmt):
            self.value(node.expr)
            for case, body in node.cases:
                self.value(case)
                self.block(body)
            self.block(node.default_body)
        elif isinstance(node, ForStmt):
            for part in (node.start, node.end, node.step):
                self.value(part)
            self.inner_loop(node.body)
        elif isinstance(node, WhileStmt):
            self.value(node.condition)
            self.inner_loop(node.body)
        elif isinstance(node, BreakStmt):
            if not self.loops:
                raise _MadeAnew
        elif isinstance(node, ExprStmt):
            self.value(node.expr)
        elif not isinstance(node, ContinueStmt):
            self.value(node)

    def write(self, target) -> None:
        binding = self.names.get(id(target)) if isinstance(target, Identifier) else None
        if binding is None or binding[0] == id(self.loop):
            raise _MadeAnew
        if binding[0] not in self.inside:
            declaration = self.owner._numeric_sources().declarations.get(binding[0])
            if not isinstance(declaration, VarDecl) or (
                    self.owner._type_for_decl(declaration) not in _PLAIN):
                raise _MadeAnew
            self.written.setdefault(binding, target)

    def value(self, node) -> None:
        if node is None or isinstance(node, _LITERALS):
            return
        if isinstance(node, Identifier):
            binding = self.names.get(id(node))
            if binding is None:
                if node.name != "na":
                    raise _MadeAnew  # a price, a time or the number of the bar
            elif binding[0] not in self.inside:
                if self.owner._infer_type(node) not in _PLAIN:
                    raise _MadeAnew
                self.read.setdefault(binding, node)
        elif isinstance(node, MemberAccess):
            if _counts_trades(node):
                self.by_count = True
            elif not (_is_first_index(node) or _is_fixed_member(node, self.owner._enum_defs)):
                raise _MadeAnew
        elif isinstance(node, FuncCall):
            self.call(node)
        elif isinstance(node, (BinOp, UnaryOp, Ternary)):
            for part in syntax_children(node):
                self.value(part)
        elif isinstance(node, (IfStmt, SwitchStmt, ForStmt, WhileStmt)):
            self.statement(node)
        else:
            raise _MadeAnew

    def call(self, node: FuncCall) -> None:
        given = [*node.args, *node.kwargs.values()]
        if _reads_a_trade(node):
            distance = self.distance(given[0]) if len(given) == 1 else None
            if distance is not None:
                self.distances.add(distance)
                return
            self.by_count = True
        elif (self.is_own(node) or not _is_pure_call(node.callee)
                or self.owner._infer_type(node) not in _PLAIN):
            raise _MadeAnew
        for part in given:
            self.value(part)

    def distance(self, index) -> int | None:
        """``d`` of a trade that is written as the loop's counter plus ``d``."""
        if isinstance(index, Identifier):
            binding = self.names.get(id(index))
            return 0 if binding is not None and binding[0] == id(self.loop) else None
        if not isinstance(index, BinOp) or index.op not in ("+", "-"):
            return None
        near, far = self.distance(index.left), _written_distance(index.right)
        if near is None and index.op == "+":
            near, far = self.distance(index.right), _written_distance(index.left)
        if near is None or far is None:
            return None
        return near + far if index.op == "+" else near - far


def kept_passes(owner, loop: ForStmt, number: int) -> KeptPasses | None:
    """How ``loop``, the ``number``th one of the program, goes on behind the passes
    that it has made. None for a loop that makes all of them each time: also for one
    inside another loop, which can find something else in each pass of that one, and
    for one that a request works out on its own bars."""
    if (owner._open_loops or owner._counted_loop(loop).cpp_type != "int"
            or owner._security_fallback_frame is not None or owner._security_payload_depth
            or getattr(owner, "_security_selection_context", None) is not None
            or not any(_reads_a_trade(node) for statement in loop.body
                       for node, _depth in iter_ast_nodes(statement))):
        return None
    try:
        passes = _Passes(owner, loop)
    except _MadeAnew:
        return None
    outside = [
        kept_text(owner, node, owner._visit_expr(node))
        for binding, node in passes.read.items()
        if binding not in passes.written and owner._inline_scalar_value(node) is None]
    written = []
    for target in passes.written.values():
        name = owner._safe_name(target.name)
        name = owner._active_var_remap.get(name, name)
        written.append((name, owner._binding_is_series(target.name, name)))
    index = owner._kept_loop_count
    owner._kept_loop_count += 1
    return KeptPasses(
        type_name=f"::{owner._loop_passes_type()}",
        place=f"this->{owner._kept_passes_member()}[{index}]",
        name=f"_for_passes_{number}", next=f"_for_next_{number}",
        outside=tuple(outside), written=tuple(written),
        distance=None if passes.by_count else max(passes.distances))
