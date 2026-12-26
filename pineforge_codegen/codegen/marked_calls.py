"""A history mark on a call or an expression, and the history of a variable.

Three sentences, all read off TradingView (tests/fixtures/call_memory). They
hold alike in the script's own scope, a function, a block and a loop's body:

* A history mark makes a call a variable of the block its statement stands in.
  ``ready and f(x)[1] > 0`` is written as if the script said ``tmp = f(x)``
  right before the statement and then ``ready and tmp[1] > 0``: ``f(x)`` is
  worked out whenever that block runs. An ``if`` with its ``else if`` parts is
  one statement, and so is a ``switch``. An expression with a mark,
  ``(a + b)[1]``, is treated the same.
* The history of a variable goes by the chart's bars, whatever block or
  function declares it. A bar that skips the declaration shows the value given
  last (na before the first), and a loop's body gives one value for each bar,
  the last one.
* A variable that holds one constant for the whole run is that constant wherever
  it is read, so ``c[1]`` is an expression with a mark. In a block it is na for
  the bars before the first that ran the block, and the constant from then on.

A marked call that its statement reaches in any case keeps its place in the
C++: the values are the same there. So does one in the condition of a
``while``, which every pass works out again. A collection always goes before
its statement: its history takes what it holds when the block ends.
"""

from __future__ import annotations

import re
from collections import Counter
from functools import cached_property

from ..ast_nodes import (
    ELSE_IF_ANNOTATION, BinOp, EnumDecl, ForInStmt, ForStmt, FuncDef, Identifier,
    IfStmt, ImportStmt, MemberAccess, MethodDef, StrategyDecl, Subscript, SwitchStmt,
    Ternary, TupleAssign, TypeDecl, VarDecl, WhileStmt,
)
from ..limits import iter_ast_nodes, syntax_children
from ..parser import short_circuits
from ..security_contexts import _request_name, _request_payload


_DECLARATIONS = (FuncDef, MethodDef, TypeDecl, EnumDecl, StrategyDecl, ImportStmt)

# Read in a function, these two add up the bars of the function's own calls.
# Every other variable of ``ta`` is the chart's there, too. Both are recorded on
# TradingView.
_SUMS_OF_A_FUNCTION = frozenset({"accdist", "vwap"})

# Every name in the C++: a history is read as ``name[...]`` or ``name.at(...)``.
_NAME = re.compile(r"\w+")


class StatementWalk:
    """What one run of a body reaches, and what stands before each statement.

    ``reached``: the ids of the nodes that every run of the body works out
    exactly once. ``before``: the marked reads whose calls are written before a
    statement, by the statement's id. ``initial``: the nodes of a ``var``'s
    first value, which is worked out once in a run of the script. ``in_blocks``:
    the reads of a past that stand in a block of the body.
    ``collections``: the marked reads of an array, a matrix or a map.
    """

    def __init__(self, marked=(), collections=frozenset()):
        self.reached: set[int] = set()
        self.before: dict[int, set[int]] = {}
        self.initial: set[int] = set()
        self.in_blocks: list[Subscript] = []
        self._marked = marked
        self._collections = collections
        self._in_place: set[int] = set()
        self._every = True
        self._statement = None

    def body(self, statements, every: bool = True) -> None:
        """One block. ``every``: each run of the block around it runs it."""
        outer = self._every, self._statement
        self._every = self._every and every
        for statement in statements:
            if not isinstance(statement, _DECLARATIONS):
                self._statement = statement
                self._visit(statement, True)
        self._every, self._statement = outer

    def _visit(self, node, certain: bool) -> None:
        """``certain``: each run of the statement works ``node`` out."""
        if certain and self._every:
            self.reached.add(id(node))
        self._note_past(node)
        if isinstance(node, VarDecl) and (node.is_var or node.is_varip):
            for part, _depth in iter_ast_nodes(node):
                self.initial.add(id(part))
                self._requested(part)
                self._note_past(part)
        elif isinstance(node, IfStmt):
            self._visit(node.condition, certain)
            self.body(node.body, False)
            follow = node.else_body
            if (len(follow) == 1 and isinstance(follow[0], IfStmt)
                    and (follow[0].annotations or {}).get(ELSE_IF_ANNOTATION)):
                self._visit(follow[0], False)
            else:
                self.body(follow, False)
        elif isinstance(node, SwitchStmt):
            if node.expr is not None:
                self._visit(node.expr, certain)
            for index, (value, body) in enumerate(node.cases):
                if value is not None:
                    self._visit(value, certain and index == 0)
                self.body(body, False)
            self.body(node.default_body, False)
        elif isinstance(node, ForStmt):
            self._visit(node.start, certain)
            for bound in (node.end, node.step):
                if bound is not None:
                    self._keep_in_place(bound, node.var)
                    self._visit(bound, False)
            self.body(node.body, False)
        elif isinstance(node, ForInStmt):
            self._visit(node.iterable, certain)
            self.body(node.body, False)
        elif isinstance(node, WhileStmt):
            self._keep_in_place(node.condition)
            self._visit(node.condition, False)
            self.body(node.body, False)
        elif isinstance(node, BinOp) and short_circuits(node):
            self._visit(node.left, certain)
            self._visit(node.right, False)
        elif isinstance(node, Ternary):
            self._visit(node.condition, certain)
            self._visit(node.true_val, False)
            self._visit(node.false_val, False)
        elif (not certain or id(node) in self._collections) and self._moves(node):
            self.before.setdefault(id(self._statement), set()).add(id(node))
            if self._every:
                self.reached.add(id(node))
            self._visit(node.object, True)
            self._visit(node.index, False)
        else:
            payload = self._requested(node)
            for child in syntax_children(node):
                if child is not payload:
                    self._visit(child, certain)

    def _note_past(self, node) -> None:
        if isinstance(node, Subscript) and not self._every:
            self.in_blocks.append(node)

    def _moves(self, node) -> bool:
        return (isinstance(node, Subscript) and id(node) in self._marked
                and id(node) not in self._in_place)

    def _keep_in_place(self, header, counter: str | None = None) -> None:
        """A loop's condition is worked out again on every pass, and so is a
        bound that reads the loop's own counter."""
        for read, _depth in iter_ast_nodes(header):
            if id(read) in self._marked and (counter is None or any(
                    isinstance(part, Identifier) and part.name == counter
                    for part, _depth in iter_ast_nodes(read))):
                self._in_place.add(id(read))

    def _requested(self, node):
        """What a request works out on its own bars: the chart's rule for the
        place of a call doesn't touch it."""
        if _request_name(node) not in ("security", "security_lower_tf"):
            return None
        payload = _request_payload(node)
        if payload is not None:
            self.reached.update(id(part) for part, _depth in iter_ast_nodes(payload))
        return payload


class MarkedStatement(list):
    """The lines of one statement, and the marked calls that go before it."""

    def __init__(self, node, pad: str):
        super().__init__()
        self.node = node
        self.pad = pad
        self.writes: dict[str, list[str]] = {}

    def close(self) -> None:
        """Put the calls in, except for those whose read was left out of the
        C++ (an argument of a drawing that keeps no such value)."""
        read = set(_NAME.findall("\n".join(self)))
        kept: list[list[str]] = []
        for member, lines in reversed(self.writes.items()):
            if member in read:
                kept.append(lines)
                read.update(_NAME.findall("\n".join(lines)))
        if kept:
            self[:0] = [
                f"{self.pad}// A call with a history mark is a variable of this block.",
                *(line for lines in reversed(kept) for line in lines),
            ]


def _led_to(edges) -> frozenset:
    """Every copy of a function that ``edges`` lead to from the script's own
    scope (None), which is one of them."""
    follow: dict = {}
    for caller, target in edges:
        follow.setdefault(caller, []).append(target)
    found = {None}
    pending = [None]
    while pending:
        for target in follow.get(pending.pop(), ()):
            if target not in found:
                found.add(target)
                pending.append(target)
    return frozenset(found)


class MarkedCallEmitter:
    """CodeGen mixin: where a marked call is written, and how a bar that skips
    a declaration keeps its history."""

    def _chart_call_edges(self) -> list[tuple]:
        """The calls the chart's own code makes. What a request works out on
        its own bars doesn't count."""
        requested = self._requested_context_inline_node_ids
        return [edge for edge in self._live_call_edges if edge[1] not in requested]

    def _prepare_chart_copies(self) -> None:
        self._called_copies = {
            (caller, call): target
            for caller, call, target, sure in self._live_call_edges if sure}
        self._chart_copies = _led_to(
            (caller, target) for caller, _call, target, _sure in self._chart_call_edges())

    @cached_property
    def _constants_read_in_blocks(self) -> set[int]:
        """The ids of the reads ``c[1]`` in a block, where ``c`` holds one
        constant for the whole run. Outside of a block the variable's own
        history gives the same as an expression's."""
        walk = StatementWalk()
        walk.body(self.ctx.ast.body)
        for info in self.ctx.func_infos:
            if info.node is not None:
                walk.body(info.node.body)
        return {id(read) for read in walk.in_blocks if self._holds_one_constant(read.object)}

    def _holds_one_constant(self, value) -> bool:
        """Whether ``value`` is a variable that is given a constant and is
        never written again. A ``var`` can be one, too."""
        binding = (self.ctx.written_decl_bindings.get(id(value))
                   if isinstance(value, Identifier) else None)
        return (binding is not None
                and isinstance(self._fixed_values.nodes.get(binding[0]), (VarDecl, TupleAssign))
                and self._fixed_values.never_changes(value))

    def _prepare_marked_calls(self) -> None:
        """Walk the script once its histories have their members."""
        requested = self._requested_context_inline_node_ids
        collections = {
            variable.decl_node_id for variable in self._callable_histories
            if variable.marked is not None and variable.capacity != 1}
        self._statement_walk = walk = StatementWalk(collections.union(
            key[1] for key in self._inline_history_member_by_key
            if key[0] == "hist_call" and key[1] not in requested
        ), collections)
        walk.body(self.ctx.ast.body)
        for info in self.ctx.func_infos:
            if info.node is not None:
                walk.body(info.node.body)

        # A copy runs on every bar, once, when one call leads to it and every
        # run of that call's own body reaches the call.
        edges = self._chart_call_edges()
        arrivals = Counter(target for _caller, _call, target, _sure in edges)
        self._every_bar_copies = _led_to(
            (caller, target) for caller, call, target, sure in edges
            if sure and call in walk.reached and arrivals[target] == 1)

        for (kind, node_id, *_rest, context), member in self._inline_history_member_by_key.items():
            if kind != "hist_call" or node_id in requested:
                continue
            copy = self._copy_name(self._marked_call_owners[node_id], context)
            if self._history_is_carried(node_id, copy):
                # The start of the bar opens the slot, so no marker is needed.
                del self._inline_history_bar_members[member]

        self._ta_variables = {
            site.member_name: site for index, site in enumerate(self.ctx.ta_call_sites)
            if index not in self._dead_ta_indices and self._bar_start_moves(site)
        }

    def _bar_start_moves(self, site) -> bool:
        """Whether ``site`` is a variable of the chart such as ``ta.obv`` that
        a bar can leave out, or read more than once."""
        if (not isinstance(site.node, MemberAccess)
                or id(site.node) in self._requested_context_inline_node_ids
                or (site.owner_func is not None and site.node.member in _SUMS_OF_A_FUNCTION)):
            return False
        copies = [None] if site.owner_func is None else [
            name for name, copy in self._func_instances.items()
            if copy["fname"] == site.owner_func and name in self._chart_copies
            and site.member_name in copy["ta_remap"].values()
        ]
        every_bar = (id(site.node) in self._statement_walk.reached and len(copies) == 1
                     and copies[0] in self._every_bar_copies)
        return bool(copies) and not every_bar

    def _copy_name(self, owner: str | None, context: str | None) -> str | None:
        """The name one copy of the function ``owner`` is written under, None
        for the script's own scope."""
        if context is not None or owner is None:
            return context
        return self._func_cpp_base_name(owner)

    def _history_copy(self) -> str | None:
        """The copy whose body is being written."""
        return self._copy_name(
            getattr(self, "_active_func_name", None), self._current_instance_name)

    def _series_argument_kind(self, func_info, call,
                              owner: str | None, context: str | None) -> str:
        """The kind of member that keeps an argument of ``call`` whose
        parameter the called body reads with history: ``udf_series_arg`` on
        the chart, where it goes by the chart's bars, and ``series_arg`` where
        a request works the call out."""
        if id(call) in self._requested_context_inline_node_ids:
            return "series_arg"
        if getattr(func_info, "is_udt_method", False):
            on_chart = self._copy_name(owner, context) in self._chart_copies
        else:
            on_chart = (owner, context) not in self._requested_context_only_inline_contexts
        return "udf_series_arg" if on_chart else "series_arg"

    def _history_is_carried(self, node_id: int, copy: str | None) -> bool:
        """Whether a bar can skip the declaration or the marked call
        ``node_id`` in ``copy``, or run it more than once."""
        walk = self._statement_walk
        return (copy in self._chart_copies
                and node_id not in walk.initial
                and not (node_id in walk.reached and copy in self._every_bar_copies))

    def _carry_history(self, member: str) -> None:
        """Let every bar start with the value ``member`` was given last."""
        self._carried_histories[member] = None

    def _emit_history_value(self, carried: bool, lines: list[str], pad: str,
                            member: str, value: str) -> None:
        """One value of a variable, or of a marked call, with a history."""
        if carried:
            self._carry_history(member)
            lines.append(f"{pad}{member}.update({value});")
        else:
            self._emit_history_series_write(lines, pad, member, value)

    def _emit_declared_history(self, node, lines: list[str], pad: str,
                               member: str, value: str) -> None:
        """The value the declaration ``node`` gives a variable whose history
        the script reads."""
        carried = self._history_is_carried(id(node), self._history_copy())
        self._emit_history_value(carried, lines, pad, member, value)

    def _statements(self, body, lines: list[str], indent: int):
        """The statements of a block, each with the list its lines go to.

        A statement with marked calls to write before it gets a list of its
        own, which is added to ``lines`` once it is written: a caller has to go
        on to the end of the block.
        """
        for node in body:
            reads = self._marked_reads_before(node)
            if not reads:
                yield node, lines
                continue
            statement = MarkedStatement(node, "    " * indent)
            self._marked_call_statements.update(dict.fromkeys(reads, statement))
            try:
                yield node, statement
            finally:
                for read in reads:
                    del self._marked_call_statements[read]
            statement.close()
            lines.extend(statement)

    def _marked_reads_before(self, node):
        if (self._history_copy() not in self._chart_copies
                or self._security_fallback_frame is not None
                or self._security_payload_depth
                or getattr(self, "_security_selection_context", None) is not None):
            return ()
        return self._statement_walk.before.get(id(node), ())

    def _marked_call_cpp(self, read: Subscript, member: str, cpp_type: str,
                         value: str, index: str) -> str:
        """Read ``member`` at ``index``, after ``value`` was written to it: in a
        line before the statement, or right here."""
        if cpp_type in ("int", "int64_t", "double"):
            # Arithmetic over whole numbers gives an integer na, and
            # ``math.round(x)``, a whole number, is a float in the C++.
            value = self._coerce_int_slot(value, read.object, cpp_type)
        statement = self._marked_call_statements.get(id(read))
        if statement is None:
            return (
                f"([&]() -> {cpp_type} {{ "
                f"{cpp_type} _hv = ({value}); "
                f"{self._inline_history_write_cpp(member, '_hv')}"
                f"return {member}[{index}]; }}())"
            )
        if member not in statement.writes:
            statement.writes[member] = lines = []
            self._emit_history_value(
                member not in self._inline_history_bar_members, lines, statement.pad,
                member, self._marked_field_cpp(read.object, value))
        return f"{member}[{index}]"

    def _constant_past_cpp(self, read: Subscript, offset: str) -> str | None:
        """The past of a constant that is read in a block, written as that of
        an expression there. None for every other read."""
        member = self._inline_history_member_by_key.get(
            ("hist_call", id(read), self._current_instance_name))
        if (member is None or not isinstance(read.object, Identifier)
                or self._security_fallback_frame is not None or self._security_payload_depth):
            return None
        cpp_type = next(info["cpp_type"] for info in self._inline_history_members
                        if info["member_name"] == member)
        return self._marked_call_cpp(
            read, member, cpp_type, self._visit_expr(read.object),
            self._history_offset_cpp(offset, read.index))

    def _marked_field_cpp(self, marked, value: str) -> str:
        """A field of an object that is na is na before the statement: a guard
        in the statement can no longer keep the read from stopping the run."""
        handle = self._reference_cpp_type(marked) if isinstance(marked, MemberAccess) else None
        if handle is None or self._reference_cpp_type(marked.object) is None:
            return value
        return f"(is_na({self._visit_expr(marked.object)}) ? {handle}{{}} : {handle}({value}))"
