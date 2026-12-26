"""Source-selected retention, independent of the number of executed bars."""

from ..analyzer.value_bindings import ValueBindings
from ..ast_nodes import (
    BinOp, BoolLiteral, FuncCall, FuncDef, Identifier, IfStmt, MethodDef, NaLiteral,
    NumberLiteral, Subscript, SwitchStmt, Ternary, UnaryOp, WhileStmt,
)
from ..collection_history import history_annotation
from ..errors import CompileError, Diagnostic, Level, Phase, SourceLocation
from ..limits import syntax_children
from ..session_reads import _dropped_arguments
from ..symbols import PineType
from .constant_fold import takes_arm
from .constant_values import ConstantResolver
from .tables import BAR_SERIES_PUSH


# How many bars back TradingView keeps a series for an offset that a script
# works out while it runs: its own price series and the time, and any other.
PRICE_HISTORY_LIMIT = 10000
HISTORY_LIMIT = 5000
# What the runtime keeps when a declaration names no number.
LEGACY_HISTORY_CAPACITY = 500
MAX_HISTORY_OFFSET = 10_000


def history_limit(name):
    """The limit of the built-in series ``name``, or of a script's own (None)."""
    return PRICE_HISTORY_LIMIT if name == "time" or name in BAR_SERIES_PUSH else HISTORY_LIMIT


def validate_codegen_options(history_capacity, drawing_capacity, loop_timeout_ms, filename,
                             expansion_limit=None):
    for option, value, minimum in (
        ("history_capacity", history_capacity, 2),
        ("drawing_capacity", drawing_capacity, 1),
        ("loop_timeout_ms", loop_timeout_ms, 1),
        ("expansion_limit", expansion_limit, 1),
    ):
        if value is not None and (type(value) is not int or value < minimum):
            raise CompileError([Diagnostic(
                level=Level.ERROR, phase=Phase.CODEGEN,
                location=SourceLocation(filename, 1, 1, 1),
                message=f"Codegen option {option} must be an integer of at least {minimum}, or None.",
            )])
    if loop_timeout_ms is not None and loop_timeout_ms > 2**31 - 1:
        raise CompileError([Diagnostic(
            level=Level.ERROR, phase=Phase.CODEGEN,
            location=SourceLocation(filename, 1, 1, 1),
            message="Numeric literal exceeds the generated C++ range.",
        )])


def literal_history_offset(index):
    """Truncate literal numeric offsets as the native history index does."""
    if isinstance(index, UnaryOp) and index.op == "-":
        value = literal_history_offset(index.operand)
        return -value if value is not None else None
    if isinstance(index, NumberLiteral):
        value = index.value
        if type(value) is int:
            return value
        if type(value) is float and value == value and abs(value) != float("inf"):
            return int(value)
    if isinstance(index, BoolLiteral):
        return int(index.value)
    return None


def capacity_nodes(roots, children_of=syntax_children):
    """Walk syntax once, excluding arguments that never execute."""
    stack = list(reversed(roots))
    while stack:
        node = stack.pop()
        yield node
        children = list(children_of(node))
        if isinstance(node, FuncCall):
            dropped = {id(value) for value in _dropped_arguments(node)}
            children = [child for child in children if id(child) not in dropped]
        elif children_of is syntax_children and isinstance(node, (FuncDef, MethodDef)):
            # A parameter's default value runs where a call leaves it out.
            children += [default for default in (node.annotations or {}).get("param_defaults", ())
                         if default is not None]
        stack.extend(children)


class CapacityPolicy:
    """CodeGen mixin for the capacities supplied to owning constructors."""

    def _prepare_history_capacities(self):
        """Note how far back the script reads each of its series."""
        # The converter itself reads the chart's prices one bar back.
        self._asked_bars = dict.fromkeys(BAR_SERIES_PUSH, 2)
        resolver = None
        excessive = {}
        roots = [self.ctx.ast]
        roots.extend(
            pragma.expr_node for pragma in (self.ctx.pf_trace_pragmas or [])
            if pragma.expr_node is not None
        )
        for node in capacity_nodes(roots):
            if self._budget is not None:
                self._budget.check(node.loc, phase=Phase.CODEGEN)
            if not isinstance(node, Subscript):
                continue
            receiver = node.object
            limit = HISTORY_LIMIT
            annotation = history_annotation(node)
            if annotation is not None:
                # Iteration uses the live collection; its written offset is
                # never evaluated as a historical read.
                if annotation["use"] == "loop":
                    continue
                series = (id(self._collection_history_of(annotation)),)
            else:
                spec = self._type_spec_from_expr(receiver)
                if spec is not None and spec.kind in ("array", "matrix", "map"):
                    continue
                series = (ValueBindings.copy_history_parameter(node),
                          getattr(receiver, "name", None) or getattr(receiver, "member", None))
                if (isinstance(receiver, Identifier)
                        and ValueBindings.declaration_of(receiver) is None
                        and not ValueBindings.is_ctor_parameter(receiver)):
                    limit = history_limit(receiver.name)
            offset = literal_history_offset(node.index)
            if offset is None and not isinstance(node.index, NaLiteral):
                if resolver is None:
                    resolver = ConstantResolver(self.ctx.ast, self._budget)
                proof = (resolver.expression(node.index)
                         if id(node.index) in resolver.order else None)
                if proof is not None and proof.pine_type in (
                        PineType.INT, PineType.FLOAT, PineType.BOOL):
                    value = proof.value
                    if type(value) in (int, bool):
                        offset = int(value)
                    elif value == value and abs(value) != float("inf"):
                        offset = int(value)
            if offset is not None:
                self._check_history_capacity_offset(offset, node.index)
            if not isinstance(node.index, NaLiteral):
                self._ask_bars(offset, id(node), *series, limit=limit)
                # An immutable name can prove a bad offset even without an
                # explicit `const`. Keep that proof out of the history's size.
                if offset is None and id(node.index) in resolver.order:
                    value = resolver.numeric_value(node.index, contract="number")
                    if (value is not None and value == value
                            and abs(value) != float("inf")):
                        offset = int(value)
            if offset is not None and offset > MAX_HISTORY_OFFSET:
                excessive[id(node)] = offset
        self._excess_history_offset = (
            self._reachable_history_offset(roots, excessive, resolver) if excessive else None
        )
        # A function can be handed the caller's own series, and reads that one
        # as far back as its parameter.
        deeper = True
        while deeper:
            deeper = False
            for given, parameter in self._handed_series:
                bars = self._asked_bars.get(parameter, 0)
                if bars > self._asked_bars.get(given, 0):
                    self._asked_bars[given] = bars
                    deeper = True
        # A persistent variable can have a member name of its own.
        for declaration, member, *_rest in self.ctx.var_member_metadata_by_node.values():
            bars = self._asked_bars.get(declaration.name, 0)
            if bars > self._asked_bars.get(member, 0):
                self._asked_bars[member] = bars
        self._deepest_read = max(self._asked_bars.values())
        # Series accepts int; never emit an implicit narrowing conversion for
        # a Python integer outside that constructor's representable domain.
        if self._history_capacity is not None and self._history_capacity > 2**31 - 1:
            capacity = self._history_capacity
            self._codegen_error(
                None,
                f"history_capacity={capacity} cannot be represented by the native Series constructor.",
            )
        if self._drawing_capacity is not None and self._drawing_capacity > 2**63 - 1:
            capacity = self._drawing_capacity
            self._codegen_error(
                None,
                f"drawing_capacity={capacity} cannot be represented by the native int64 limit argument.",
            )

    def _reachable_history_offset(self, roots, excessive, resolver):
        """Find the first excessive read that can run, even on a later bar.

        Retention considers all declarations. A stop must instead follow calls
        from the script and exclude arms that a constant condition rules out.
        """
        visited = set()

        def constant(expr):
            nonlocal resolver
            if resolver is None:
                resolver = ConstantResolver(self.ctx.ast, self._budget)
            if id(expr) not in resolver.order:
                return None
            proof = resolver._scalar(expr, 0, contract="number")
            return proof.value if proof is not None else None

        def children(node):
            # Like syntax_children, yield in reverse for the walk's stack.
            if isinstance(node, (FuncDef, MethodDef)):
                return
            if isinstance(node, FuncCall):
                for info, _ in self._wide_callable_args(node):
                    if info.node is not None and id(info.node) not in visited:
                        visited.add(id(info.node))
                        yield from reversed(info.node.body)
            elif isinstance(node, (IfStmt, WhileStmt, Ternary)):
                choice = constant(node.condition)
                if type(choice) is bool:
                    if isinstance(node, Ternary):
                        yield node.true_val if choice else node.false_val
                    elif choice:
                        yield from reversed(node.body)
                    elif isinstance(node, IfStmt):
                        yield from reversed(node.else_body)
                    return
            elif isinstance(node, BinOp) and node.op in ("and", "or"):
                left = constant(node.left)
                if (node.op == "and" and left is False) or (node.op == "or" and left is True):
                    return
            elif isinstance(node, SwitchStmt):
                selector = True if node.expr is None else constant(node.expr)
                if selector is not None:
                    possible = []
                    for case, body in node.cases:
                        value = constant(case)
                        if value is None:
                            possible.append(case)
                            possible.extend(body)
                        elif takes_arm(selector, value):
                            possible.extend(body)
                            break
                    else:
                        possible.extend(node.default_body)
                    yield from reversed(possible)
                    return
            yield from syntax_children(node)

        for node in capacity_nodes(roots, children):
            if self._budget is not None:
                self._budget.check(node.loc, phase=Phase.CODEGEN)
            if id(node) in excessive:
                return excessive[id(node)]
        return None

    def _check_history_capacity_offset(self, offset, node):
        capacity = self._history_capacity
        if capacity is not None and offset is not None and offset >= capacity:
            self._codegen_error(
                node,
                f"History offset {offset} cannot fit history_capacity={capacity}.",
            )

    def _ask_bars(self, offset, *series, limit=HISTORY_LIMIT):
        """Note a read ``offset`` bars back, None where the script works the
        offset out while it runs. ``series`` is what the series is known by: a
        name, the id of a read or of a collection's history, or in a request
        its number and one of these."""
        if offset is None:
            offset = limit
        # A capacity never makes an invalid index valid.
        if 0 <= offset <= 10000:
            for key in series:
                self._asked_bars[key] = max(offset + 1, self._asked_bars.get(key, 0))

    def _bars_kept(self, *series) -> int:
        """How many bars of a series the script can ask for, the current one
        included. One that no read names keeps as many as the deepest read of
        the script asks for."""
        asked = [self._asked_bars[key] for key in series if key in self._asked_bars]
        return max(asked, default=self._deepest_read)

    def _resolved_history_capacity(self, *series) -> int | None:
        """The slots of a series, None where the runtime's own are enough. The
        operator's number replaces what the reads ask for; ``max_bars_back``
        only adds to either."""
        directive = self._max_bars_back_cap
        if self._history_capacity is not None:
            return max(self._history_capacity, directive or 0)
        bars = self._bars_kept(*series)
        if directive is None and bars <= LEGACY_HISTORY_CAPACITY:
            return None
        return max(bars, directive or 0)
