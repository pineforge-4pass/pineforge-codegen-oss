"""What the value of a request comes from.

On the requested bars run the payload, the functions that it calls, and the
statements above the call that give the names in it their values. Here the
script says which these are: for each name the expressions it is given and the
calls that change what it holds, with whatever decides whether they run.

The writer of requests asks for the values of the strategy among them. The
position, the orders and the trades belong to the chart alone, so such a value
is reported wherever it stands (``_warn_of_the_strategy`` in security.py). What
TradingView refuses of them, the support checker refuses
(``StrategyReads.refused_in``).
"""

from __future__ import annotations

from collections.abc import Iterator

from ..analyzer.value_bindings import ValueBindings
from ..ast_nodes import (
    Assignment, BinOp, BreakStmt, ContinueStmt, ForInStmt, ForStmt, FuncCall, FuncDef,
    Identifier, IfStmt, MemberAccess, MethodDef, Subscript, SwitchStmt, Ternary, TupleAssign,
    VarDecl, WhileStmt,
)
from ..limits import syntax_children
from ..parser import short_circuits
from ..pine_spelling import member_path, name_span
from ..requested_lines import _Ways
from ..security_contexts import REQUEST_FUNCTION_ANNOTATION, ScriptIndex, request_key
from ..session_reads import builtin_variable
from ..signatures import TRADE_ACCESSOR_FUNCTIONS, get_value_function
from ..symbols import PineType
from .types import COLLECTION_MUTATING_METHODS

_LOOPS = (ForStmt, ForInStmt, WhileStmt)
# The functions whose value the strategy gives. That of a conversion
# (strategy.convert_to_account) follows from the rate of the bar's day alone.
_VALUES = {*TRADE_ACCESSOR_FUNCTIONS, "strategy.default_entry_qty"}
# TradingView refuses these in every argument of a request (CE10059): a value that
# is written there, and an order in a function that it calls (its words name both
# functions). For the strategy's other names no recording says so.
_REFUSED = frozenset({
    "strategy.position_size", "strategy.equity", "strategy.initial_capital",
    "strategy.entry", "strategy.order"})


class StrategyReads:
    """The values and the orders of the strategy that an expression comes to."""

    def __init__(self, prog: ScriptIndex) -> None:
        self.prog = prog
        self._known: dict[int, tuple[list, list]] = {}

    def _builtin_name(self, node) -> str | None:
        """The full name that ``node`` reads, or calls, in a namespace."""
        name = root = node.callee if isinstance(node, FuncCall) else node
        while isinstance(root, MemberAccess):
            root = root.object
        if (root is name or id(root) in self.prog.refs
                or ValueBindings.namespace_name(root) is None):
            return None
        return member_path(name)

    def _stands_in(self, root) -> tuple[list, list]:
        """The values and the orders of the strategy in ``root``, each with its
        name and whether it is an order, and what ``root`` leads to: the names
        that it reads, and the functions that it calls."""
        known = self._known.get(id(root))
        if known is not None:
            return known
        found: list[tuple] = []
        leads: list[tuple | str] = []
        pending = [root]
        while pending:
            node = pending.pop()
            if node is None:
                continue
            name = self._builtin_name(node)
            if name is not None:
                if isinstance(node, FuncCall):
                    order = _is_an_order(name)
                    if order or name in _VALUES:
                        found.append((node, name, order))
                    pending += (*node.args, *node.kwargs.values())
                elif name.startswith("strategy.") and builtin_variable(node) is not None:
                    found.append((node, name, False))
                continue
            if isinstance(node, Identifier) and id(node) in self.prog.refs:
                leads.append(self.prog.refs[id(node)])
            elif isinstance(node, FuncCall) and id(node) in self.prog.call_ids:
                leads.append(self.prog.call_target(node))
            pending += syntax_children(node)
        self._known[id(root)] = found, leads
        return found, leads

    def refused_in(self, argument) -> list[tuple]:
        """What TradingView refuses in ``argument`` of a request, as ``_stands_in``
        gives it, in the script's order: the values written there, and the orders
        in the functions that it calls. A name with several definitions is left
        out: which one is called isn't known before the analysis."""
        here, leads = self._stands_in(argument)
        found = [entry for entry in here if not entry[2]]
        seen = set(self.prog.overloaded)
        while leads:
            called = {lead for lead in leads if isinstance(lead, str)} - seen
            seen |= called
            leads = []
            for name in called:
                for stmt in self.prog.funcs[name].body:
                    inside, further = self._stands_in(stmt)
                    found += (entry for entry in inside if entry[2])
                    leads += further
        return sorted((entry for entry in found if entry[1] in _REFUSED),
                      key=lambda entry: request_key(name_span(entry[0])))


class RequestSources(StrategyReads):
    """What gives each name of the script its value, or changes what it holds."""

    def __init__(self, prog: ScriptIndex) -> None:
        super().__init__(prog)
        # For each name the top-level statement that runs a write, and the
        # nodes that the write comes from.
        self._given: dict[tuple, list[tuple[int, tuple]]] = {}
        # The parameters of a function, and the variables of the script, whose
        # content it changes.
        self._changes: dict[str, set[tuple]] = {}
        ways = _Ways(prog)
        # The statement that makes each request, by the id of its payload.
        self.places = ways.requests()
        calls: list[tuple] = []
        first = ways.first
        for place, stmt in enumerate(prog.program.body):
            owner = None
            if isinstance(stmt, (FuncDef, MethodDef)):
                owner = prog.definition_key(stmt)
                if owner not in first:
                    continue
                place = first[owner]
            pending: list[tuple] = [(stmt, ())]
            while pending:
                node, around = pending.pop()
                if isinstance(node, FuncCall) and id(node) in prog.call_ids:
                    calls.append((node, owner, place, around))
                for name, nodes, content in self._writes(node):
                    if content and owner is not None and name[0] in ("param", "global"):
                        self._changes.setdefault(owner, set()).add(name)
                    self._give(name, owner, place, (*nodes, *around))
                pending += ((part, (*around, *asked)) for part, asked in _parts(node))
        grown = True
        while grown:
            grown = False
            for call, owner, _place, _around in calls:
                if owner is not None:
                    changes = self._changes.setdefault(owner, set())
                    more = {name for name in self._changed_by(call)
                            if name[0] in ("param", "global")} - changes
                    changes |= more
                    grown = grown or bool(more)
        for call, owner, place, around in calls:
            for name in self._changed_by(call):
                self._give(name, owner, place, (call, *around))

    def _give(self, name: tuple, owner: str | None, place: int, nodes: tuple) -> None:
        # What a function does to a variable of the script counts at its calls.
        if owner is None or name[0] != "global":
            self._given.setdefault(name, []).append((place, nodes))

    def _writes(self, node) -> Iterator[tuple[tuple, tuple, bool]]:
        """The names that ``node`` itself writes, each with the nodes it comes
        from, and whether that goes into the content of what the name holds."""
        written: list[tuple] = []
        if isinstance(node, (VarDecl, TupleAssign)):
            names = node.names if isinstance(node, TupleAssign) else [node.name]
            written = [(self.prog.decl_binding.get((id(node), name)), (node.value,), False)
                       for name in names]
        elif isinstance(node, ForStmt):
            written = [(("bound", id(node), node.var), (node.start, node.end, node.step), False)]
        elif isinstance(node, ForInStmt):
            written = [(("bound", id(node), name), (node.iterable,), False)
                       for name in ([node.var] if node.var else node.vars or ())]
        elif isinstance(node, Assignment):
            written = [(self._held(node.target), (node.value,),
                        not isinstance(node.target, Identifier))]
        elif (isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
              and id(node) not in self.prog.call_ids
              and (node.callee.member in COLLECTION_MUTATING_METHODS
                   or node.callee.member.startswith("set_"))):
            changed = node.callee.object
            if self._builtin_name(node) is not None:
                # array.push(list, value)
                changed = next(iter((*node.args, *node.kwargs.values())), None)
            written = [(self._held(changed), (node,), True)]
        return (entry for entry in written if entry[0] is not None)

    def _held(self, value) -> tuple | None:
        """The name that holds ``value``, or what ``value`` is a part of."""
        while isinstance(value, (MemberAccess, Subscript)):
            value = value.object
        return self.prog.refs.get(id(value))

    def _changed_by(self, call: FuncCall) -> list[tuple]:
        """The names whose content a call of a function of the script changes."""
        target = self.prog.call_target(call)
        changed = [
            name if name[0] == "global" else self._held(self.prog.param_arg(target, call, name[2]))
            for name in sorted(self._changes.get(target, ()))]
        return [name for name in changed if name is not None]

    def of_the_strategy(self, payload, before: int | None) -> list[tuple]:
        """The values and the orders of the strategy in all that runs for
        ``payload``, as ``_stands_in`` gives them. The statement ``before``
        makes the request, and a request sees only the lines above its call.
        None leaves the statements out, those too that a function made for the
        request holds ahead of its value: what ``payload`` itself calls."""
        found: list[tuple] = []
        # The names, the functions, and the ids of the nodes that are done.
        seen: set[tuple | str | int] = set()
        pending = [payload]
        while pending:
            root = pending.pop()
            if id(root) in seen:
                continue
            seen.add(id(root))
            here, leads = self._stands_in(root)
            found += here
            for lead in leads:
                if lead in seen:
                    continue
                seen.add(lead)
                if isinstance(lead, str):
                    function = self.prog.funcs[lead]
                    made = REQUEST_FUNCTION_ANNOTATION in (function.annotations or {})
                    pending += function.body[-1:] if made and before is None else function.body
                    continue
                if before is None:
                    continue
                pending += (node for place, nodes in self._given.get(lead, ()) if place <= before
                            for node in nodes)
                if lead[0] == "param" and lead[1] not in seen:
                    # A parameter of the function around the request.
                    pending += (self.prog.param_arg(lead[1], call, lead[2])
                                for call in self.prog.calls.get(lead[1], ()))
        return found


def _is_an_order(name: str) -> bool:
    """Whether the function ``name`` places or cancels orders, or sets a rule
    for them: of the strategy's functions these are the ones without a value."""
    function = get_value_function(name) if name.startswith("strategy.") else None
    return function is not None and function.primary.return_type == PineType.VOID


def _parts(node) -> Iterator[tuple]:
    """The nodes right below ``node``, each with what decides whether it runs."""
    if isinstance(node, SwitchStmt):
        asked: tuple = (node.expr,)
        parts = [(node.expr, ())]
        for case, body in node.cases:
            parts.append((case, asked))
            # An arm waits for the conditions up to its own.
            asked = (*asked, case)
            parts += ((part, asked) for part in body)
        parts += ((part, asked) for part in node.default_body)
        return ((part, asked) for part, asked in parts if part is not None)
    asked = ()
    if isinstance(node, (IfStmt, Ternary, WhileStmt)):
        asked = (node.condition,)
    elif isinstance(node, ForStmt):
        asked = (node.start, node.end, node.step)
    elif isinstance(node, ForInStmt):
        asked = (node.iterable,)
    elif isinstance(node, BinOp) and short_circuits(node):
        asked = (node.left,)
    if isinstance(node, _LOOPS):
        asked = (*asked, *_ways_out(node))
    return ((part, asked) for part in syntax_children(node))


def _ways_out(loop) -> list:
    """What decides whether ``loop`` leaves a pass, or itself, early."""
    found: list = []
    pending: list[tuple] = [(stmt, ()) for stmt in loop.body]
    while pending:
        node, around = pending.pop()
        if isinstance(node, (BreakStmt, ContinueStmt)):
            found += around
        elif not isinstance(node, _LOOPS):
            pending += ((part, (*around, *asked)) for part, asked in _parts(node))
    return found
