"""What a request works out, written as lines of the script.

Whatever stands in a request is ordinary code of the script that runs on the
requested bars. So the value it asks for becomes a line of the script::

    x = request.security(syminfo.tickerid, "60", total * 2)

gives::

    pf_requested1 = total * 2
    x = request.security(syminfo.tickerid, "60", pf_requested1)

The writer of the chart's statements writes that line as it writes any other,
with the statements that lead to it, and ``codegen/requested_run.py`` runs
those lines on the requested bars. The chart never runs the new line.

TradingView works an expression out wherever its line runs: on the chart too,
and in each request below it. Where that changes a list or an object of the
script, a copy of the expression stands between the new line and the statement
(``write_chart_turns``)::

    pf_requested1 = add(box)
    pf_turn1 = add(box)
    x = request.security(syminfo.tickerid, "60", pf_requested1)

That copy is a line like any other. The request of its own expression sees the
lines above its new line alone, so it runs the expression once.

The line stands ahead of the statement that makes the request. For a request in
a function that is the first statement that leads to the function. The function
follows the line then, and so does every function on the way to it: each name
is declared ahead of its first read. Each part of a tuple has a line of its own.

A payload that takes a name of the function or the block around its request is a
call by then: a function made for it holds the lines above the request that the
name has its value from (``security_contexts._RequestFunctions``). And a function
that is called below different lines, as far as its request reads what they
write, has a copy for each such call (``security_contexts._placed_requests``).

A request keeps its payload where no line can stand for it: a payload that makes
a request itself, still reads such a name, or reads what the statement changes
before it comes to the request, and the payload of a request that another one
makes.
"""

from __future__ import annotations

import copy
from dataclasses import replace

from .analyzer.tables import TA_TUPLE_ELEMENT_COUNTS
from .analyzer.value_bindings import ValueBindings
from .ast_nodes import (
    Assignment, ExprStmt, ForInStmt, ForStmt, FuncCall, FuncDef, Identifier, IfStmt,
    MemberAccess, MethodDef, Program, Subscript, SwitchStmt, TupleAssign, TupleLiteral, VarDecl,
    WhileStmt,
)
from .limits import syntax_children
from .security_contexts import (
    CHART_TURN_ANNOTATION, DEAD_ANNOTATION, OBJECT_PARTS_ANNOTATION, OWN_LINES_ANNOTATION,
    REQUESTED_LINE_ANNOTATION, WRITTEN_PAYLOAD_ANNOTATION, PayloadNames, ScriptIndex,
    _request_name, _request_payload, _walk, chart_turn_of, replace_nodes, request_key, taken_names,
)


def authored_payload(record: dict):
    """The expression of a request as the script wrote it, from the
    generator's record of the request."""
    written = record.get("own_lines")
    return record.get("expr_node") if written is None else written


def request_places(program: Program, method_bindings: dict | None = None) -> dict[int, int | None]:
    """``_Ways.requests`` of ``program``."""
    return _Ways(ScriptIndex(program, method_bindings)).requests()


def write_requested_lines(program: Program, payloads: PayloadNames,
                          method_bindings: dict | None = None) -> bool:
    """Write what the requests in ``payloads.runs`` ask for as lines of the
    script. Whether there was one to write."""
    if not payloads.runs:
        return False
    prog = ScriptIndex(program, method_bindings)
    ways = _Ways(prog)
    inner = _asked_by_requests(prog)
    fresh = _names_after("pf_requested", prog)

    lines: dict[int, list] = {}
    following: set[str] = set()
    for owner, requests in prog.requests.items():
        for request in requests:
            notes = request.annotations or {}
            if (request_key(request) not in payloads.runs or id(request) in inner
                    or DEAD_ANNOTATION in notes or OWN_LINES_ANNOTATION in notes):
                continue
            payload = _request_payload(request)
            on_the_way = ways.functions_to(owner)
            place = ways.place(owner, request)
            if (payload is None or on_the_way is None or place is None
                    or not _can_be_a_line(prog, payload)
                    or ways.changes_first(request, payload, on_the_way)):
                continue
            written, asked = _lines_for(prog, payload, fresh, request.loc)
            # Its own turn on the chart stands behind the line.
            key = request_key(request)
            place = next((index for index, stmt in enumerate(program.body[:place])
                          if chart_turn_of(stmt) == key), place)
            lines.setdefault(place, []).extend(written)
            following |= on_the_way
            replace_nodes(request, {id(payload): asked})
            request.annotations = {**(request.annotations or {}), OWN_LINES_ANNOTATION: payload}
    if not lines:
        return False

    body = program.body
    moved = {id(prog.funcs[name]) for name in following}
    functions: dict[int, list] = {}
    for stmt in body:
        if id(stmt) in moved:
            place = ways.first.get(prog.definition_key(stmt), len(body))
            functions.setdefault(place, []).append(stmt)
    program.body = []
    for index, stmt in enumerate((*body, None)):
        program.body += lines.get(index, ())
        program.body += functions.get(index, ())
        if stmt is not None and id(stmt) not in moved:
            program.body.append(stmt)
    return True


def requests_with_a_turn(prog: ScriptIndex) -> list[tuple]:
    """The requests whose expression the chart works out too, since that
    changes something outside of it: ``(function, statement, request)``, None
    for the function where a statement of the script makes the request.

    A request that a bar can pass by, or make more than once, is none of them:
    what TradingView does there isn't recorded. Nor is one in the first value
    of a ``var``, or one whose expression makes a request itself."""
    inner = _asked_by_requests(prog)
    on_every_bar = {id(call) for call in prog.calls_every_run_makes()}
    found = []
    for owner, requests in prog.requests.items():
        for request in sorted(requests, key=request_key):
            payload = _request_payload(request)
            if (id(request) in inner or id(request) not in on_every_bar
                    or not _changes_outside(prog, payload)
                    or any(map(_request_name, _calls_in(prog, [payload])))):
                continue
            function = prog.funcs.get(owner)
            stmt = next(stmt for stmt in (function or prog.program).body
                        if any(node is request for node in _walk(stmt)))
            if not (isinstance(stmt, VarDecl) and (stmt.is_var or stmt.is_varip)):
                found.append((function, stmt, request))
    return found


def write_chart_turns(program: Program, payloads: PayloadNames) -> None:
    """Write what the requests in ``payloads.runs`` ask for as lines that the
    chart runs, for each of ``requests_with_a_turn``. Such a line stands ahead
    of the statement that makes the request."""
    if not payloads.runs:
        return
    prog = ScriptIndex(program)
    fresh = _names_after("pf_turn", prog)
    for function, stmt, request in requests_with_a_turn(prog):
        if request_key(request) not in payloads.runs:
            continue
        body = (function or program).body
        at = next(index for index, item in enumerate(body) if item is stmt)
        body[at:at] = _turns_of(prog, request, fresh)
        if function is not None:
            function.is_single_expr = False


def _turns_of(prog: ScriptIndex, request: FuncCall, fresh) -> list:
    """The lines with which the chart works out the parts of ``request``'s
    expression that change something outside of them."""
    payload = _request_payload(request)
    turns = []
    for part in payload.elements if isinstance(payload, TupleLiteral) else [payload]:
        if not _changes_outside(prog, part):
            continue
        value, size = copy.deepcopy(part), _tuple_size(prog, part)
        kept = {"loc": part.loc or request.loc,
                "annotations": {CHART_TURN_ANNOTATION: request_key(request)}}
        turns.append(TupleAssign(names=[fresh() for _place in range(size)], value=value, **kept)
                     if size else VarDecl(name=fresh(), value=value, **kept))
    return turns


def turns_without_lines(program: Program, payloads: PayloadNames) -> set[tuple]:
    """The requests that have a turn on the chart but no lines of their own:
    an evaluator, which repeats the lines above its call, would run it too."""
    if not payloads.runs:
        return set()
    nodes = list(_walk(program))
    turns = {chart_turn_of(node) for node in nodes} - {None}
    return {request_key(node) for node in nodes
            if _request_name(node) and request_key(node) in turns
            and (node.annotations or {}).keys().isdisjoint((OWN_LINES_ANNOTATION, DEAD_ANNOTATION))}


def _names_after(stem: str, prog: ScriptIndex):
    """Gives a new name of the script at each call: ``stem`` with a number."""
    taken = taken_names(prog)

    def fresh() -> str:
        number = 1
        while (name := f"{stem}{number}") in taken:
            number += 1
        taken.add(name)
        return name

    return fresh


def _asked_by_requests(prog: ScriptIndex) -> set[int]:
    """The ids of the requests that the expression of another one makes."""
    asked_for = _calls_in(prog, [_request_payload(request) for requests in prog.requests.values()
                                 for request in requests])
    return {id(call) for call in asked_for if _request_name(call)}


class _Ways:
    """How the statements of the script lead to its functions."""

    def __init__(self, prog: ScriptIndex) -> None:
        self.prog = prog
        self.places = {
            id(node): index for index, stmt in enumerate(prog.program.body)
            if not isinstance(stmt, (FuncDef, MethodDef))
            for node in _walk(stmt) if isinstance(node, FuncCall)}
        self.callers = {name: {prog.owner.get(id(call)) for call in calls}
                        for name, calls in prog.calls.items()}
        called: dict[str, set[str]] = {}
        for name, callers in self.callers.items():
            for caller in callers:
                if caller is not None:
                    called.setdefault(caller, set()).add(name)
        # The first top-level statement that leads to each function.
        self.first: dict[str, int] = {}
        pending = [(self.places[id(call)], name) for name, calls in prog.calls.items()
                   for call in calls if id(call) in self.places]
        while pending:
            index, name = pending.pop()
            if index < self.first.get(name, len(prog.program.body)):
                self.first[name] = index
                pending.extend((index, callee) for callee in called.get(name, ()))
        # What each statement and each function of the script changes and reads.
        self._statements: dict[int, tuple[set, set]] = {}
        self._functions: dict[str, tuple[set, set, set]] = {}
        self._above: dict[tuple, frozenset[int]] = {}

    def lines_above(self, place: int, roots) -> frozenset[int]:
        """The statements of the script ahead of ``place`` that lead to what
        ``roots`` and the functions they call read: they declare or write such
        a variable, or change what it holds."""
        wanted = self._names_behind(roots)[1]
        key = place, frozenset(wanted)
        if key not in self._above:
            taken: set[int] = set()
            more = True
            while more:
                more = False
                for index in reversed(range(place)):
                    changed, read = self._names_of(index)
                    if index not in taken and not wanted.isdisjoint(changed):
                        taken.add(index)
                        wanted |= read
                        more = True
            self._above[key] = frozenset(taken)
        return self._above[key]

    def _names_of(self, index: int) -> tuple[set, set]:
        """``_names_behind`` of a top-level statement."""
        if index not in self._statements:
            stmt = self.prog.program.body[index]
            self._statements[index] = ((set(), set()) if isinstance(stmt, (FuncDef, MethodDef))
                                       else self._names_behind(stmt))
        return self._statements[index]

    def _names_behind(self, roots) -> tuple[set, set]:
        """The variables of the script that ``roots`` and the functions they
        lead to change, and those that they read."""
        changed, read, called = self._names_in(roots)
        seen = set(called)
        while called:
            name = called.pop()
            if name not in self._functions:
                self._functions[name] = self._names_in(self.prog.funcs[name].body)
            inner_changed, inner_read, inner_called = self._functions[name]
            changed |= inner_changed
            read |= inner_read
            called |= inner_called - seen
            seen |= inner_called
        return changed, read

    def _names_in(self, roots) -> tuple[set, set, set]:
        """The variables of the script that ``roots`` change and read, and the
        functions they call."""
        prog, nodes = self.prog, list(_walk(roots))
        changed = _changed(prog, nodes).union(*map(prog.declared, nodes))
        read = {prog.refs[id(node)] for node in nodes if id(node) in prog.refs}
        return ({name for name in changed if name[0] == "global"},
                {name for name in read if name[0] == "global"},
                {prog.call_target(node) for node in nodes if id(node) in prog.call_ids})

    def functions_to(self, owner: str | None) -> set[str] | None:
        """``owner`` and every function that leads to it. None where one of
        them is not known: a method before the analysis has told its calls
        apart, or a name with several definitions."""
        found: set[str] = set()
        pending = [] if owner is None else [owner]
        while pending:
            name = pending.pop()
            if name in found:
                continue
            if name not in self.prog.funcs or name in self.prog.overloaded:
                return None
            found.add(name)
            pending.extend(caller for caller in self.callers[name] if caller is not None)
        return found

    def place(self, owner: str | None, request: FuncCall) -> int | None:
        """The statement ahead of which the lines of ``request`` stand."""
        return self.places.get(id(request)) if owner is None else self.first.get(owner)

    def requests(self) -> dict[int, int | None]:
        """The top-level statement that makes each request, the first one for a
        request in a function, by the id of the request's payload."""
        return {id(_request_payload(request)): self.place(owner, request)
                for owner, requests in self.prog.requests.items() for request in requests}

    def changes_first(self, request: FuncCall, payload, on_the_way: set[str],
                      start: int | None = None) -> bool:
        """Whether the way to ``request`` can change a variable of the script
        that ``payload`` reads: a line ahead of the way would miss it. The way
        starts at the statement ``start``, or at any that leads to it. The
        request's own turn on the chart is no part of it."""
        prog, own = self.prog, request_key(request)
        read = {prog.refs[id(node)] for node in _nodes_behind(prog, [payload])
                if prog.refs.get(id(node), ("",))[0] == "global"}
        if not read:
            return False
        leads = {id(request), *(id(call) for name in on_the_way for call in prog.calls[name])}
        used = ([self.places[call] for call in leads if call in self.places]
                if start is None else [start])
        regions = [prog.program.body[min(used):max(used) + 1],
                   *(prog.funcs[name].body for name in on_the_way)]
        return any(not read.isdisjoint(_changed(prog, _nodes_behind(prog, [
                       part for part in _ahead(region, leads) if chart_turn_of(part) != own])))
                   for region in regions)


def _computes(value) -> bool:
    """Whether ``value`` can differ from bar to bar: a constant stays where it is."""
    return any(isinstance(node, (Identifier, FuncCall)) for node in _walk(value))


def _can_be_a_line(prog: ScriptIndex, payload) -> bool:
    if not _computes(payload) or prog.depends_on_scope(payload):
        return False
    if any(isinstance(call.callee, MemberAccess)
           and ValueBindings.namespace_name(call.callee.object) == "request"
           for call in _calls_in(prog, [payload])):
        return False
    for node in _walk(payload):
        if not isinstance(node, FuncCall):
            continue
        if id(node) in prog.call_ids:
            if prog.call_target(node) in prog.overloaded:
                return False
        elif (isinstance(node.callee, MemberAccess)
              and ValueBindings.namespace_name(node.callee.object) is None
              and any(isinstance(stmt, MethodDef) and stmt.name == node.callee.member
                      for stmt in prog.program.body)):
            # Only the analysis tells which method this is, and what it gives.
            return False
    return True


def _nodes_behind(prog: ScriptIndex, roots: list) -> list:
    """The nodes of ``roots`` and of every function that they lead to."""
    nodes: list = []
    seen: set[str] = set()
    pending = list(roots)
    while pending:
        for node in _walk(pending.pop()):
            nodes.append(node)
            if id(node) in prog.call_ids and (name := prog.call_target(node)) not in seen:
                seen.add(name)
                pending.append(prog.funcs[name].body)
    return nodes


def _calls_in(prog: ScriptIndex, roots: list) -> list[FuncCall]:
    """The calls that ``roots`` make, themselves or in a function they call."""
    return [node for node in _nodes_behind(prog, roots) if isinstance(node, FuncCall)]


def _ahead(region: list, leads: set[int]) -> list:
    """The parts of the statements ``region`` that can run before the last of
    the calls ``leads`` in them: what is written before it, without the
    statements it stands in, and the whole of a loop around it."""
    region = [stmt for stmt in region if not isinstance(stmt, (FuncDef, MethodDef))]
    ahead: list = []
    while region:
        inner = next((part for part in reversed(region)
                      if any(id(node) in leads for node in _walk(part))), None)
        if inner is None:
            break
        ahead += region[:next(index for index, part in enumerate(region) if part is inner)]
        if isinstance(inner, (ForStmt, ForInStmt, WhileStmt)):
            ahead.append(inner)
            break
        if id(inner) in leads:
            break
        region = list(syntax_children(inner))[::-1]
    return ahead


def _changed_by(prog: ScriptIndex, node) -> list[Identifier]:
    """The names of what ``node`` itself can change: the target of an
    assignment, and each value that a call can write into. A question to a
    list, such as its size, changes nothing."""
    from .codegen.requested_run import _ANY_READ_METHOD

    if isinstance(node, Assignment):
        held = [node.target]
    elif isinstance(node, FuncCall):
        space = (ValueBindings.namespace_name(node.callee.object)
                 if isinstance(node.callee, MemberAccess) else "")
        if id(node) not in prog.call_ids and (
                space not in (None, "array", "map", "matrix")
                or node.callee.member in _ANY_READ_METHOD and prog.is_plain(node)):
            return []
        held = [*node.args, *node.kwargs.values()]
        if space is None:
            held.append(node.callee.object)
    else:
        return []
    return [name for value in held if isinstance(name := _holder(value), Identifier)]


def _holder(value):
    """What holds ``value``: the name in front of its fields and indexes."""
    while isinstance(value, (MemberAccess, Subscript)):
        value = value.object
    return value


def _changed(prog: ScriptIndex, nodes) -> set[tuple]:
    """The names whose value ``nodes`` can change. A call changes the content
    of a collection or an object, never a plain value."""
    return {prog.refs[id(name)] for node in nodes for name in _changed_by(prog, node)
            if id(name) in prog.refs and (isinstance(node, Assignment) or not prog.is_plain(name))}


def _changes_outside(prog: ScriptIndex, value) -> bool:
    """Whether working ``value`` out changes what a collection or an object
    holds that a name outside of it knows. What a function does to its
    parameter it does to the argument; what it keeps for itself no other line
    can see."""
    nodes = _nodes_behind(prog, [value])
    calls = [node for node in nodes if id(node) in prog.call_ids]
    changed = _changed(prog, [
        node for node in nodes if id(node) not in prog.call_ids
        and not (isinstance(node, Assignment) and isinstance(node.target, Identifier))])
    known = -1
    while known < len(changed):
        known = len(changed)
        changed |= {
            prog.refs[id(held)] for call in calls for function in [prog.call_target(call)]
            for param in prog.funcs[function].params if ("param", function, param) in changed
            for held in [_holder(prog.param_arg(function, call, param))] if id(held) in prog.refs}
    around = {prog.refs.get(id(node)) for node in _walk(value)}
    return any(name[0] == "global" or name in around for name in changed)


def _lines_for(prog: ScriptIndex, payload, fresh, loc) -> tuple[list, object]:
    """The lines that work ``payload`` out, and what the request asks for now.
    A constant part of a tuple stays in the request as it is written."""
    lines = []

    def named(value):
        name, at = fresh(), value.loc or loc
        lines.append(VarDecl(name=name, value=value, loc=at,
                             annotations={REQUESTED_LINE_ANNOTATION: True}))
        return Identifier(name=name, loc=at)

    if isinstance(payload, TupleLiteral):
        parts = [named(part) if _computes(part) else part for part in payload.elements]
        return lines, replace(payload, elements=parts,
                              annotations=dict(payload.annotations or {}) or None)
    size = _tuple_size(prog, payload)
    if not size:
        asked = named(payload)
        return lines, asked
    at, notes = payload.loc or loc, payload.annotations or {}
    # The call of a made function knows the tuple that the script wrote.
    written = notes.get(WRITTEN_PAYLOAD_ANNOTATION)
    parts = written.elements if isinstance(written, TupleLiteral) else [payload] * size
    parts = [Identifier(name=fresh(), loc=at) if _computes(part) else part for part in parts]
    names = [part.name if isinstance(part, Identifier) else "_" for part in parts]
    lines.append(TupleAssign(names=names, value=payload, loc=at,
                             annotations={REQUESTED_LINE_ANNOTATION: True}))
    kept = {OBJECT_PARTS_ANNOTATION: True} if OBJECT_PARTS_ANNOTATION in notes else None
    return lines, TupleLiteral(elements=parts, loc=at, annotations=kept)


def _tuple_size(prog: ScriptIndex, value) -> int:
    """How many parts ``value`` has, 0 for a value that is no tuple."""
    seen: set[str] = set()
    pending = [value]
    while pending:
        value = pending.pop()
        if isinstance(value, ExprStmt):
            value = value.expr
        elif isinstance(value, (VarDecl, Assignment)):
            value = value.value
        if isinstance(value, TupleLiteral):
            return len(value.elements)
        if isinstance(value, TupleAssign):
            return len(value.names)
        bodies = []
        if isinstance(value, IfStmt):
            bodies = [value.body, value.else_body]
        elif isinstance(value, SwitchStmt):
            bodies = [*(body for _case, body in value.cases), value.default_body]
        elif isinstance(value, (ForStmt, ForInStmt, WhileStmt)):
            bodies = [value.body]
        elif isinstance(value, FuncCall) and id(value) in prog.call_ids:
            name = prog.call_target(value)
            if name not in seen:
                seen.add(name)
                bodies = [prog.funcs[name].body]
        elif (isinstance(value, FuncCall) and isinstance(value.callee, MemberAccess)
              and ValueBindings.namespace_name(value.callee.object) == "ta"):
            if value.callee.member == "vwap":
                # With a width it gives its two bands too.
                return 3 if len(value.args) > 2 or "stdev_mult" in value.kwargs else 0
            return TA_TUPLE_ELEMENT_COUNTS.get(value.callee.member, 0)
        pending.extend(body[-1] for body in bodies if body)
    return 0
