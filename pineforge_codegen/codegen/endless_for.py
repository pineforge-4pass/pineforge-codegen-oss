"""Chart loops that nobody reads, and read loops proved to have no end."""

from __future__ import annotations

from collections import defaultdict
from math import isfinite

from ..analyzer.tables import BUILTIN_VARS
from ..analyzer.value_bindings import ValueBindings
from ..ast_nodes import (
    Assignment, BinOp, BreakStmt, ContinueStmt, ForInStmt, ForStmt,
    FuncCall, FuncDef, Identifier, IfStmt, MemberAccess, MethodDef, NaLiteral,
    NumberLiteral, Program, Subscript, SwitchStmt, TupleAssign, UnaryOp, VarDecl,
    WhileStmt,
)
from ..errors import Phase
from ..limits import TimeBudget, iter_ast_nodes, syntax_children
from ..loop_types import CountedLoop, counted_loops
from ..written_types import _results, compact_type
from .constant_fold import fold_constant_expression
from .tables import (
    ARRAY_JOURNAL_READ_METHODS, MAP_METHODS, MATH_FUNC_MAP, MATRIX_METHODS,
    STR_FUNC_MAP,
)
from .types import COLLECTION_MUTATING_METHODS


# Builtins without an effect. Orders, visual output, drawings, alerts and
# requests have one, and so has every call that is not listed.
_PURE_CALLS = frozenset({"na", "nz", "fixnan", "int", "float", "bool", "string"})
_PURE_METHODS = {
    "array": ARRAY_JOURNAL_READ_METHODS,
    "matrix": MATRIX_METHODS.keys() - COLLECTION_MUTATING_METHODS,
    "map": MAP_METHODS.keys() - COLLECTION_MUTATING_METHODS,
    "math": MATH_FUNC_MAP,
    "str": STR_FUNC_MAP,
}
_COLLECTIONS = frozenset({"array", "map", "matrix"})
# Stands among names for an effect that no name holds.
_ANYONE = (None, None)


def _affine(node, counter):
    """Return (a, c) for a*counter+c, using only literal arithmetic."""
    if isinstance(node, NumberLiteral):
        result = (0, node.value)
    elif isinstance(node, Identifier) and node.name == counter:
        result = (1, 0)
    elif isinstance(node, UnaryOp) and node.op in ("+", "-"):
        operand = _affine(node.operand, counter)
        if operand is None:
            return None
        result = operand if node.op == "+" else (-operand[0], -operand[1])
    elif isinstance(node, BinOp) and node.op in ("+", "-", "*", "/"):
        left = _affine(node.left, counter)
        right = _affine(node.right, counter)
        if left is None or right is None:
            return None
        a, c = left
        b, d = right
        if node.op == "+":
            result = (a + b, c + d)
        elif node.op == "-":
            result = (a - b, c - d)
        elif node.op == "*" and not (a and b):
            result = (a * d + b * c, c * d)
        elif node.op == "/" and b == 0 and d != 0:
            result = (a / d, c / d)
        else:
            return None
    else:
        return None
    return result if all(isfinite(value) for value in result) else None


def end_cannot_stop(node: ForStmt, operation: CountedLoop) -> bool:
    """Prove continuation for both possible initial counter readings.

    Direction is fixed by s versus the end read at counter zero; every
    subsequent end reads the new counter. Also checking the start counter
    is stricter than that measured rule: both directions must continue.
    """
    if not operation.refreshes_end:
        return False
    try:
        start = _affine(node.start, None)
        step = (0, 1) if node.step is None else _affine(node.step, None)
        end = _affine(node.end, node.var)
        if start is None or step is None or end is None or step[1] <= 0:
            return False
        a, c = end
        s = start[1]
        if a < 1:
            return False
        at_start = a * s + c
        if not isfinite(at_start):
            return False
        for initial_counter in (operation.direction_counter(s), s):
            descending = s > a * initial_counter + c
            if not (s >= at_start if descending else s <= at_start):
                return False
        return True
    except (ArithmeticError, ValueError):
        # Optional proof: overflow, division by zero and non-finite constants
        # must never change an existing loop's emission.
        return False


class _Bindings:
    """Lexical bindings and value/control dependencies, with no branch pruning."""

    def __init__(self, program, traces=(), budget=None):
        self.budget = budget
        self.chart_loops = []
        self.functions = defaultdict(list)
        self.methods = defaultdict(list)
        self.references = {}
        self.values = defaultdict(list)  # What a name is given, wherever it is.
        # The callable whose call a name ends with. A persistent name outlives it.
        self.owners = {_ANYONE: _ANYONE}
        self.answers = {}
        self.dependencies = defaultdict(set)
        self.effects = defaultdict(set)
        self.calls = []
        self.loops = []  # The loops around the visited node, innermost last.
        # A trace reads the finished bar, like a hidden plot in the last line.
        self._block([*program.body, *traces], (), owner=None)
        self.effects[None].update(map(id, traces))
        self._connect_calls()

    @staticmethod
    def _resolve(name, scopes):
        for scope in reversed(scopes):
            if name in scope:
                return scope[name]
        return (None, name)

    def _read(self, node, scopes):
        binding = self._resolve(node.name, scopes)
        self.references[id(node)] = binding
        self.dependencies[id(node)].add(binding)
        return binding

    def _inputs(self, key, nodes):
        inputs = {id(node) for node in nodes if node is not None}
        self.dependencies[key].update(inputs)
        return inputs

    def _block(self, statements, scopes, *, owner, guards=(), binders=None):
        local = dict(binders or {})
        scopes = (*scopes, local)
        deferred = []
        result = None
        for node in statements:
            if isinstance(node, (FuncDef, MethodDef)):
                deferred.append(node)
                registry = self.functions if isinstance(node, FuncDef) else self.methods
                registry[node.name].append(node)
            else:
                self._visit(node, scopes, owner=owner, guards=guards)
                result = node
        # A callable's dependencies become reachable through its calls only.
        # Its parameters/locals still shadow chart bindings in this scope walk.
        for node in deferred:
            # Defaults are stored as annotations, outside syntax_children.
            # Whatever reads the parameter reads its default.
            defaults = (node.annotations or {}).get("param_defaults", ())
            for name, default in zip(node.params, defaults):
                self._visit(default, scopes, owner=id(node))
                self._inputs((id(node), name), [default])
            params = {name: (id(node), name) for name in node.params}
            self.values.update((binding, []) for binding in params.values())
            returned = self._block(node.body, scopes, owner=id(node), binders=params)
            self._inputs(id(node), [returned])
        return result

    def _loop_body(self, node, scopes, headers, *, owner, guards, binders=None):
        """Visit a body that runs as often as headers, breaks and continues say."""
        passes = (id(node), None)
        self.dependencies[passes].update(headers)
        self.loops.append(passes)
        returned = self._block(
            node.body, scopes, owner=owner, guards=(*guards, passes), binders=binders,
        )
        self.loops.pop()
        self._inputs(id(node), [returned])

    def _visit(self, node, scopes, *, owner, guards=(), effect_root=None):
        if node is None:
            return
        key = id(node)
        if effect_root is None:
            effect_root = key
        self.dependencies[key].update(guards)
        if isinstance(node, (BreakStmt, ContinueStmt)):
            if self.loops:
                self.dependencies[self.loops[-1]].update(guards)
            return
        if isinstance(node, Identifier):
            self._read(node, scopes)
            return
        if isinstance(node, (VarDecl, TupleAssign)):
            self._visit(
                node.value, scopes, owner=owner, guards=guards,
                effect_root=effect_root,
            )
            self._inputs(key, [node.value])
            names = [node.name] if isinstance(node, VarDecl) else node.names
            bindings = {(id(node), name) for name in names}
            for binding in bindings:
                scopes[-1][binding[1]] = binding
                self.dependencies[binding].add(key)
                self.values[binding].append(node.value)
            if isinstance(node, VarDecl) and (node.is_var or node.is_varip):
                self.effects[owner].add(key)
            else:
                self.owners.update(dict.fromkeys(bindings, owner))
            return
        if isinstance(node, Assignment):
            self._visit(
                node.value, scopes, owner=owner, guards=guards,
                effect_root=effect_root,
            )
            self._inputs(key, [node.value])
            if isinstance(node.target, Identifier):
                binding = self._resolve(node.target.name, scopes)
                self.references[id(node.target)] = binding
                self.values[binding].append(node.value)
                self.dependencies[binding].add(key)
                if node.op != ":=":
                    self._read(node.target, scopes)
                    self._inputs(key, [node.target])
            else:
                self._visit(
                    node.target, scopes, owner=owner, guards=guards,
                    effect_root=effect_root,
                )
                self._inputs(key, [node.target])
                self.effects[owner].add(key)
            return
        if isinstance(node, ForStmt):
            if owner is None:
                self.chart_loops.append(node)
            counter_scope = (*scopes, {node.var: (id(node), node.var)})
            for expr, names in (
                (node.start, scopes), (node.end, counter_scope), (node.step, counter_scope),
            ):
                # An effect in a header needs the loop, and one in a header
                # that is read again happens on every pass.
                self._visit(
                    expr, names, owner=owner, guards=guards, effect_root=(key, None),
                )
            headers = self._inputs(key, [node.start, node.end, node.step])
            self.dependencies[(key, node.var)].add((key, None))
            self._loop_body(node, counter_scope, headers, owner=owner, guards=guards)
            return
        if isinstance(node, ForInStmt):
            self._visit(node.iterable, scopes, owner=owner, guards=guards)
            headers = self._inputs(key, [node.iterable])
            names = [node.var] if node.var else (node.vars or [])
            binders = {name: (id(node), name) for name in names}
            for binding in binders.values():
                self.dependencies[binding].update(headers)
                self.values[binding].append(node.iterable)
                self.owners[binding] = owner
            self._loop_body(
                node, scopes, headers, owner=owner, guards=guards, binders=binders,
            )
            return
        if isinstance(node, IfStmt):
            self._visit(node.condition, scopes, owner=owner, guards=guards)
            headers = self._inputs(key, [node.condition])
            for body in (node.body, node.else_body):
                returned = self._block(
                    body, scopes, owner=owner, guards=(*guards, *headers),
                )
                self._inputs(key, [returned])
            return
        if isinstance(node, SwitchStmt):
            conditions = [node.expr, *(condition for condition, _body in node.cases)]
            for condition in conditions:
                # A condition is read only when no earlier one was true.
                self._visit(
                    condition, scopes, owner=owner, guards=guards, effect_root=key,
                )
            headers = self._inputs(key, conditions)
            for body in [*(body for _condition, body in node.cases), node.default_body]:
                returned = self._block(
                    body, scopes, owner=owner, guards=(*guards, *headers),
                )
                self._inputs(key, [returned])
            return
        if isinstance(node, WhileStmt):
            self._visit(
                node.condition, scopes, owner=owner, guards=guards,
                effect_root=(key, None),
            )
            headers = self._inputs(key, [node.condition])
            self._loop_body(node, scopes, headers, owner=owner, guards=guards)
            return
        children = list(syntax_children(node))
        if isinstance(node, FuncCall):
            self.calls.append((node, owner, effect_root))
            if isinstance(node.callee, Identifier):
                # A direct callable name does not read a scalar binding;
                # a method receiver still does.
                children = [child for child in children if child is not node.callee]
        self._inputs(key, children)
        for child in children:
            self._visit(
                child, scopes, owner=owner, guards=guards,
                effect_root=effect_root,
            )

    def called_helpers(self, call):
        helpers = self.functions.get(_spelling(call.callee), ())
        if not helpers and isinstance(call.callee, MemberAccess):
            receiver = call.callee.object
            if (
                isinstance(receiver, Identifier) and receiver.name not in BUILTIN_VARS
                and self.references.get(id(receiver), (None, receiver.name))[0] is None
            ):
                return ()  # An unbound namespace is not a method receiver.
            # Without a typed method binding, keep every possible overload.
            helpers = self.methods.get(call.callee.member, ())
        return helpers

    def _called(self, call):
        """The script's callables that a call names, or else the namespace of
        the builtin: "" when the written types do not tell."""
        callee = call.callee
        helpers = self.functions.get(_spelling(callee), ())
        if helpers or not isinstance(callee, MemberAccess):
            return helpers, ""
        binding, _ = self.references.get(id(callee.object), (None, ""))
        namespace = ValueBindings.call_namespace(call, binding)
        if namespace in BUILTIN_VARS:
            # A number has no builtin methods, only those of the script.
            return self.called_helpers(call), ""
        if namespace is not None:
            return (), namespace
        written = ValueBindings.receiver_type(callee.object) or ""
        methods = [
            method for method in self.methods.get(callee.member, ())
            if compact_type(method.type_name) == written
        ]
        kind = written.partition("<")[0]
        return methods, kind if kind in _COLLECTIONS else ""

    def _receiver(self, call):
        """The collection that a builtin is called on, or is given first."""
        receiver = call.callee.object
        if (
            not isinstance(receiver, Identifier)
            or self.references.get(id(receiver), (None, ""))[0] is not None
        ):
            return receiver
        if call.args:
            return call.args[0]
        return call.kwargs.get("id", call.kwargs.get("id1", call.callee))

    def _through(self, question, call, helpers):
        """What the bodies of called helpers answer, in the caller's terms:
        the names that outlive the call, and the arguments."""
        names, arguments = set(), []
        for helper in helpers:
            key = question.__name__, id(helper)
            if key not in self.answers:
                self.answers[key] = {_ANYONE}  # For a helper that calls itself.
                self.answers[key] = question(helper.body)
            receiver = [call.callee.object] if isinstance(helper, MethodDef) else []
            given = {**dict(zip(helper.params, [*receiver, *call.args])), **call.kwargs}
            for name in self.answers[key]:
                if name[0] == id(helper):
                    arguments.append(given.get(name[1]))
                elif self.owners.get(name) != id(helper):
                    names.add(name)
        return names, arguments

    def _holders(self, *values):
        """The names that the collection in one of the values can come through.

        Whoever reads the collection reads one of them.
        """
        names, pending = set(), list(values)
        while pending:
            for node in _results(pending.pop()):
                if isinstance(node, (Identifier, VarDecl)):
                    name = self.references.get(id(node), (id(node), node.name))
                    if name not in self.values:
                        names.add(_ANYONE)
                    elif name not in names:
                        names.add(name)
                        pending.extend(self.values[name])
                elif isinstance(node, Subscript):
                    pending.append(node.object)
                elif isinstance(node, FuncCall):
                    helpers, namespace = self._called(node)
                    if helpers:
                        outer, arguments = self._through(self._holders, node, helpers)
                        names |= outer
                        pending.extend(arguments)
                    elif not namespace:
                        names.add(_ANYONE)
                    elif node.callee.member in ("concat", "slice"):
                        # Every other builtin makes a new collection.
                        pending.append(self._receiver(node))
                elif not isinstance(node, NaLiteral):
                    names.add(_ANYONE)
        return names

    def _changed(self, body):
        """The names that the body of a callable changes, with _ANYONE for any
        other effect."""
        names = set()
        for node in _body_nodes(body):
            if isinstance(node, FuncCall):
                names |= self._changes(node)
            elif isinstance(node, Assignment):
                # The target is a name of the script or a field.
                names.add(self.references.get(id(node.target), _ANYONE))
            elif isinstance(node, VarDecl) and (node.is_var or node.is_varip):
                names.add(_ANYONE)
        return names

    def _changes(self, call):
        """The names that a call changes, or whose collection it writes into,
        with _ANYONE for any other effect."""
        helpers, namespace = self._called(call)
        if helpers:
            names, arguments = self._through(self._changed, call, helpers)
            return names | self._holders(*arguments)
        member = getattr(call.callee, "member", None)
        if namespace in _COLLECTIONS and member in COLLECTION_MUTATING_METHODS:
            return self._holders(self._receiver(call))
        if _spelling(call.callee) in _PURE_CALLS or member in _PURE_METHODS.get(namespace, ()):
            return set()
        return {_ANYONE}

    def _connect_calls(self):
        for call, owner, effect_root in self.calls:
            if self.budget is not None:
                self.budget.check(call.loc, Phase.CODEGEN)
            # An effect reads its whole statement, even when the call is
            # nested beside an otherwise unused input. A write into a
            # collection counts only for whoever reads the collection.
            roots = (id(call), effect_root)
            for name in self._changes(call):
                self.dependencies[name].update(roots)
                if self.owners.get(name) != owner:
                    self.effects[owner].update(roots)
        for call, _owner, _effect_root in self.calls:
            for helper in self.called_helpers(call):
                self.dependencies[id(call)].add(id(helper))
                self.dependencies[id(call)].update(self.effects[id(helper)])

    def reached(self, roots):
        """Everything that the roots read, through any chain."""
        reached = set()
        pending = list(roots)
        while pending:
            value = pending.pop()
            if value not in reached:
                reached.add(value)
                pending.extend(self.dependencies.get(value, ()))
        return reached


def _spelling(node):
    if isinstance(node, Identifier):
        return node.name
    if isinstance(node, MemberAccess):
        owner = _spelling(node.object)
        return f"{owner}.{node.member}" if owner else None
    return None


def _body_nodes(body):
    for statement in body:
        for node, _depth in iter_ast_nodes(statement):
            yield node


def _expanded_body_nodes(body, bindings):
    """Include called helpers when checking for an existing run stop."""
    pending = [body]
    seen = set()
    while pending:
        for node in _body_nodes(pending.pop()):
            yield node
            if isinstance(node, FuncCall):
                for helper in bindings.called_helpers(node):
                    if id(helper) not in seen:
                        seen.add(id(helper))
                        pending.append(helper.body)


def _reachable_nodes(body):
    """Prune only proved constant branches for the break check."""
    for node in body:
        yield node
        if isinstance(node, IfStmt):
            yield from _body_nodes([node.condition])
            constant, proven = fold_constant_expression(node.condition, {}, {})
            if proven and type(constant) is bool:
                yield from _reachable_nodes(node.body if constant else node.else_body)
            else:
                yield from _reachable_nodes(node.body)
                yield from _reachable_nodes(node.else_body)
        elif isinstance(node, (ForStmt, ForInStmt, WhileStmt)):
            if isinstance(node, WhileStmt):
                constant, proven = fold_constant_expression(node.condition, {}, {})
                if proven and constant is False:
                    continue
            yield from _reachable_nodes(node.body)
        elif isinstance(node, SwitchStmt):
            for _condition, statements in node.cases:
                yield from _reachable_nodes(statements)
            yield from _reachable_nodes(node.default_body)
        else:
            for child in syntax_children(node):
                yield from _reachable_nodes([child])
        if isinstance(node, (BreakStmt, ContinueStmt)):
            break


def _may_move_its_end(loop):
    """A quick look that spares most scripts the graph: the end reads the
    counter, a call's answer or a name that the body assigns."""
    end = list(_body_nodes([loop.end]))
    names = {node.name for node in end if isinstance(node, Identifier)}
    return loop.var in names or any(isinstance(node, FuncCall) for node in end) or any(
        isinstance(node, Assignment) and isinstance(node.target, Identifier)
        and node.target.name in names
        for node in _body_nodes(loop.body)
    )


def plan_endless_for_loops(
    program: Program, traces=(), budget: TimeBudget | None = None,
) -> dict[int, str]:
    """Return chart loop actions ('omit' or 'stop'), keyed only for lookup.

    One question decides: does anything shown or traded read what the loop
    makes? TradingView leaves an unread loop out, whatever its body does, and
    runs a read one, even for a hidden plot, a late bar or a branch that is
    never taken (the recordings in tests/fixtures/endless_for). A persistent
    declaration, a write into a field and a call that no table lists count as
    read: no recording shows them. ``traces`` are the expressions a run
    records beside the script. A loop that cannot move its own end ends by
    itself and stays.
    """
    loops = {
        id(node): operation for node, operation in counted_loops(program)
        if operation.refreshes_end and _may_move_its_end(node)
    }
    if not loops:
        return {}
    bindings = _Bindings(program, traces, budget)
    read = bindings.reached(bindings.effects[None])
    actions = {}
    for loop in bindings.chart_loops:
        if id(loop) not in loops:
            continue
        if budget is not None:
            budget.check(loop.loc, Phase.CODEGEN)
        passes = (id(loop), None)
        if passes not in read:
            if passes in bindings.reached([id(loop.end)]):
                actions[id(loop)] = "omit"
        elif (
            end_cannot_stop(loop, loops[id(loop)])
            # A reassigned counter invalidates the monotonic proof.
            and (id(loop), loop.var) not in bindings.values
            # Do not replace a body-provided error, even through a helper.
            and not any(
                isinstance(node, FuncCall) and _spelling(node.callee) == "runtime.error"
                for node in _expanded_body_nodes(loop.body, bindings)
            )
            and not any(isinstance(node, BreakStmt) for node in _reachable_nodes(loop.body))
        ):
            actions[id(loop)] = "stop"
    return actions
