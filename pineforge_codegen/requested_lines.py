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
lines above its new line alone, so it runs the expression once on each of its bars.
In a block the new line stands ahead of the whole statement, and the copy ahead of
the line with the request::

    pf_requested1 = add(box)
    for i = 0 to 1
        pf_turn1 = add(box)
        x := request.security(syminfo.tickerid, "60", pf_requested1)

So every pass has the one value of the requested bar, and the chart and each
request below work the expression out in every pass, and in an ``if`` where their
bar comes to the line, as TradingView does. The new line stands there for a loop
without a pass as well, such as one whose bound is ``na``, and nothing reads it
then. An arm of ``?:`` is no block: the chart
works the expression out there on every bar. Where it isn't known when TradingView
does so (``_Ways.by_line``), a request can't have such a copy, and the script is
refused. It gets a warning instead if each bar makes the list or the object anew and
the request has a line of its own (``RequestedRunEmitter.settle_chart_turns``).

TradingView refuses an expression that reads what a loop around the request gives, or
what a line above the request has changed in the loop, be it a variable, a field or what a
list holds, and so it is refused here (``loop_names_in_requests``). A variable that only a
line below the request writes has its value from ahead of the loop there, in every pass:
that is where the new line stands.

A request sees the lines above its own one in their order, with what other requests ask for
there. Where one of them worked something out before the next changed its source, only lines
of the request's own give that (``_worked_out_before_a_change``). Of
its own line it sees nothing: neither what the chart changes there, nor what a call on
the way to it is given, nor the request of another call, as in ``asks() + asks()``
(recorded). Those that a line writes out itself are one row, though, whatever their
timeframes: each bar of each of them works out what all of them ask for, in the order of
the line, and a function that is called there runs behind them (recorded). So the new
lines of the row stand ahead of all its copies, and the one for the function behind them.

In a block or a function the lines above the request are no lines of the script, but its
bars run them as well: the lines of the function or the block, and what other requests ask
for above it, also in the condition of an ``if`` around it, whether the bar comes to the
block or not (recorded; ``_Ways.shares``). A function made for the request holds them
(``security_contexts._RequestFunctions``). For the first of two requests in one line that
both ask for ``add(box)`` it is::

    request__pfreq1() =>
        pf_own1 = add(box)
        pf_turn2 = add(box)
        pf_own1
    pf_requested1 = request__pfreq1()

A function can't write a variable of the script. Where a line of the block does, the lines
stand ahead of the block instead, for this request alone (``_RequestFunctions.steps``)::

    if reached
        total := close
        x := request.security(syminfo.tickerid, "60", total * 2)

gives::

    total := close
    pf_requested1 = total * 2
    if reached
        total := close
        x := request.security(syminfo.tickerid, "60", pf_requested1)

A variable without ``var`` that a block has written above the request is no such line's
where the expression is only the call of a function which reads nothing else: it has the
chart's own value there, on every bar of the chart and in every pass of a loop (recorded).
So the call of the function stands in the request's place (``give_charts_values``). Whatever
else a function of the expression reads is the requested bar's, the past of such a variable
too (recorded), and for it the request runs the lines above it in its block as well.

What only another arm of an ``if`` or a ``switch`` writes never comes to a request, nor to one
in a function that an arm calls (recorded; ``_Ways.beside_an_arm``). The same goes for what a
line ahead of the block works out of such a variable, as in ``before = total``. What a line
above the request in its own arm writes, that one sees on the next requested bar, since each
of them runs the arm's line (``_Ways.behind_lines_above``).

In a function two declarations that ask for the same in the same words have one
request (recorded; ``_ask_once``).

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
another request of bars, still reads such a name, or reads what a loop, or the way to
the function that makes it, changes before it comes to the request, and the payload of
a request that another one makes. Where one of those two needs lines, or nothing else
translates the script, both get them (``PayloadNames.nested``)::

    x = request.security(syminfo.tickerid, "60", total + request.security(id, "D", kept[1]))

gives::

    pf_requested2 = kept[1]
    pf_requested1 = total + request.security(id, "D", pf_requested2)
    x = request.security(syminfo.tickerid, "60", pf_requested1)

A script that would be refused because a request changes a list or an object is translated
once more by one rule for the whole way to each request (``PayloadNames.whole_way``). On each
step of the way, in a block, in a loop or in a function, the request runs the lines above that
step, with what the requests in them ask for, and nothing else of the step. So where a function
around the call changes the thing itself::

    asks() => request.security(syminfo.tickerid, "60", add(box))
    outer() =>
        box.count += 10
        asks()
    x = outer()

the line of the request gives ``asks__pfreq2()``, as::

    asks__pfreq1() => add(box)
    asks__pfreq2() =>
        box.count += 10
        asks__pfreq1()

A line above that calls such a function, or holds such a request in a block, is taken without
the request: what that one asks to change, the chart's line for it does, and nobody reads what
it gives (``security_contexts._RequestFunctions._without_requests``). A request in the
expression itself gets a line of its own ahead of the statement first (``_ask_ahead``).
"""

from __future__ import annotations

from collections.abc import Iterator
import copy
from dataclasses import replace
from functools import cached_property
from itertools import takewhile

from .analyzer.tables import TA_TUPLE_ELEMENT_COUNTS
from .analyzer.value_bindings import ValueBindings
from .ast_nodes import (
    ELSE_IF_ANNOTATION, Assignment, BinOp, ExprStmt, ForInStmt, ForStmt, FuncCall, FuncDef,
    Identifier, IfStmt, MemberAccess, MethodDef, Program, Subscript, SwitchStmt, Ternary,
    TupleAssign, TupleLiteral, UnaryOp, VarDecl, WhileStmt,
)
from .diagnostic_codes import render_diagnostic
from .errors import Diagnostic, Level, Phase
from .limits import syntax_children
from .pine_spelling import expr_start, member_path
from .security_contexts import (
    CHART_TURN_ANNOTATION, DEAD_ANNOTATION, NEEDS_LINES_ANNOTATION, OBJECT_PARTS_ANNOTATION,
    OWN_LINES_ANNOTATION, REQUESTED_LINE_ANNOTATION, WRITTEN_PAYLOAD_ANNOTATION, PayloadNames,
    ScriptIndex, _callee_name, _context_arguments, _reached, _registers, _request_name,
    _request_payload, _RequestFunctions, _Unresolvable, _walk, chart_turn_of, mark_of_steps,
    replace_nodes, request_argument, request_key, resolve_barmerge_value, step_of, taken_names,
    written_array,
)
from .unread_results import _BLOCKS, _bodies
from .written_types import DRAWN_TYPES, _results, compact_type, element_type


def authored_payload(record: dict):
    """The expression of a request as the script wrote it, from the
    generator's record of the request."""
    written = record.get("own_lines")
    return record.get("expr_node") if written is None else written


def written_payload(request: FuncCall):
    """What ``request`` asks for as the script wrote it, also where the name of a
    line or a function made for it stands in that place by now."""
    asked = (request.annotations or {}).get(OWN_LINES_ANNOTATION, _request_payload(request))
    return (getattr(asked, "annotations", None) or {}).get(WRITTEN_PAYLOAD_ANNOTATION, asked)


def request_places(program: Program, method_bindings: dict | None = None) -> dict[int, int | None]:
    """``_Ways.requests`` of ``program``."""
    return _Ways(ScriptIndex(program, method_bindings)).requests()


def loop_names_in_requests(program: Program, traced=frozenset()) -> list[Diagnostic]:
    """A refusal of each request whose expression reads what a loop around it gives or has
    changed by then (``_names_of_loops``), as on TradingView (CE10052): a variable, a field, or
    what a list holds. What a call in a loop hands to the request in its function is a part of
    that expression (``_asked_values``). The refusal stands at the name, or at that call where
    the name is in its function. ``traced`` as in ``_reached``.

    What only a line below the request changes is no such thing. Nor is the change that a
    request asks for: each pass has the one value of the requested bar (recorded). It isn't
    recorded what TradingView says where the expression takes the whole list or object, or
    where the loop changes it under another name.

    Where only a function that the expression calls reads such a variable, without ``var``,
    TradingView gives it the chart's value in that pass. If the function reads nothing else and
    the request asks for nothing else, its call stands in the request's place by now
    (``give_charts_values``). No way of any other request leads there, so it is refused in words
    of its own, if it stands in the loop itself. TradingView refuses some of these as well, a
    ``var`` and a function beside a number (recorded)."""
    around: dict[int, list] = {}
    for loop in _walk(program):
        if isinstance(loop, (ForStmt, ForInStmt, WhileStmt)):
            for node in _walk(loop.body):
                if isinstance(node, FuncCall):
                    around.setdefault(id(node), []).append(loop)
    if not around or not any(map(_request_name, _walk(program))):
        return []
    prog = ScriptIndex(program, {})
    known: dict[int, set[tuple]] = {}
    for stmt in program.body:  # A function stands below those that it calls.
        if isinstance(stmt, (FuncDef, MethodDef)):
            known[id(stmt)] = _changed_paths(prog, stmt.body, known)
    given: dict[int, tuple[set, set]] = {}
    found: dict[int, Diagnostic] = {}
    for call, value in _asked_values(prog, traced):
        if id(call) not in around:
            continue
        if id(call) not in given:
            loops = around[id(call)]
            way = _lines_to(loops[0].body, call)
            above = [line for block, stmt in way for line in block[:_index_of(block, stmt)]]
            given[id(call)] = written_by(prog, above), _names_of_loops(
                prog, loops, above + _in_other_arms(way, ahead=True), known)
        written, names = given[id(call)]
        code, read = "PF-E3130", next(
            (part for path, part in _read_paths(prog, value) if path in names), None)
        if read is None and _request_name(call):
            code, read = "PF-E3133", next((part for part in _nodes_behind(prog, [value])
                                           if prog.refs.get(id(part)) in written), None)
        if read is None:
            continue
        message, hint = render_diagnostic(code, {"name": member_path(read)})
        place = expr_start(read if any(part is read for part in _walk(call)) else call)
        # The expression of another request can hold this one.
        found.setdefault(id(place), Diagnostic(
            level=Level.ERROR, phase=Phase.ANALYZER, location=place.loc,
            message=message, hint=hint))
    return list(found.values())


def _names_of_loops(prog: ScriptIndex, loops: list, above: list,
                    known: dict[int, set[tuple]]) -> set[tuple]:
    """What ``loops`` give or have changed at a call in them, each as its path (``_path``): a
    counter, what a ``for ... in`` takes out of its list, what the lines ``above`` the call in
    there change (``_changed_paths``), and what one of these lines declares out of any of them,
    ahead of the change too (recorded). Such a line stands in the call's block, in one around
    it, or in an arm of an ``if`` or a ``switch`` ahead of the call's own one (recorded)."""
    names = _changed_paths(prog, above, known) | {
        (name,) for loop in loops for name in prog.declared(loop)}
    # What a request gives is the same in every pass.
    asked = prog.ways()._asked
    declared = [
        ({(name,) for name in prog.declared(node)},
         {path for path, part in _read_paths(prog, node.value) if id(part) not in asked})
        for node in _walk(above) if isinstance(node, (TupleAssign, VarDecl))]
    before = -1
    while before < len(names):
        before = len(names)
        names = names.union(*(given for given, read in declared if not names.isdisjoint(read)))
    return names


def _path(prog: ScriptIndex, value) -> tuple | None:
    """The name in front of ``value`` with the fields behind it, as ``(own, "count")`` for
    ``own.count``. None where no name of the script stands there."""
    fields = []
    while isinstance(value, MemberAccess):
        fields.append(value.member)
        value = value.object
    name = prog.refs.get(id(value))
    return None if name is None else (name, *reversed(fields))


def _read_paths(prog: ScriptIndex, value) -> Iterator[tuple]:
    """What ``value`` reads itself, each as its path with the name or the field that stands
    there. What a list, a map or a matrix holds has the path of that with None behind it: a
    built-in call reads it of all that it is given."""
    for part in _walk(value):
        if (path := _path(prog, part)) is not None:
            yield path, part
        elif (isinstance(part, FuncCall) and not _request_name(part)
                and not _definitions(prog, part)):
            for held in (getattr(part.callee, "object", None), *part.args, *part.kwargs.values()):
                if (path := _path(prog, held)) is not None:
                    yield (*path, None), held


def _changed_paths(prog: ScriptIndex, lines, known: dict[int, set[tuple]]) -> set[tuple]:
    """What ``lines`` change, by the paths of ``_read_paths``: a variable, a field, what a list
    holds. A function that they call changes what its own lines do (``known``, by the id of its
    definition), with the argument in the place of its parameter. What a request asks for is no
    part of it."""
    from .function_overloads import _bind

    asked, changed = prog.ways()._asked, set()
    for node in _walk(lines):
        if id(node) in asked:
            continue
        if isinstance(node, Assignment):
            changed.add(_path(prog, node.target))
        elif (path := _path(prog, _written_into(prog, node))) is not None:
            changed.add((*path, None))
        for definition in _definitions(prog, node):
            given = _bind(definition, node) or {}
            for name, *inside in known.get(id(definition), ()):
                if name[0] == "global":
                    changed.add((name, *inside))
                elif name[0] == "param" and inside and (path := _path(
                        prog, given.get(definition.params.index(name[2])))) is not None:
                    changed.add((*path, *inside))
    return changed - {None}


def changed_in_loops(prog: ScriptIndex, request: FuncCall) -> set[tuple]:
    """The variables of the script that a loop around ``request`` writes, or one around a call
    on the way to it."""
    on_the_way = prog.ways().functions_to(prog.owner.get(id(request))) or ()
    leads = {id(request), *(id(call) for name in on_the_way for call in prog.calls[name])}
    return written_by(prog, [
        loop.body for loop in _walk(prog.program)
        if isinstance(loop, (ForStmt, ForInStmt, WhileStmt))
        and any(id(node) in leads for node in _walk(loop.body))])


def _asked_values(prog: ScriptIndex, traced) -> list[tuple]:
    """What the requests ask for that a line of the script reaches: each request with its
    expression, and each call of a function with what the expression of a request in it reads
    itself from outside of the function, an argument of the call or a variable that the
    script writes again."""
    from .function_overloads import _bind

    reached, made = {None, *_reached(prog, traced)}, _RequestFunctions(prog)
    asked, callers, seen = [], {}, set()
    for call in _walk(prog.program):
        if isinstance(call, FuncCall) and prog.owner.get(id(call)) in reached:
            if _request_name(call):
                asked.append((call, _request_payload(call)))
            for definition in _definitions(prog, call):
                callers.setdefault(prog.definition_key(definition), []).append(call)
    for call, value in asked:  # grows on the way
        owner = prog.owner.get(id(call))
        if (definition := prog.funcs.get(owner)) is None:
            continue  # A line of the script itself makes this call.
        try:
            lines = made._lines_around(owner, value)[0]
        except _Unresolvable:
            lines = ()  # They differ from pass to pass of a loop in the function.
        for part in _walk([*lines, value]):
            name = prog.refs.get(id(part), ("",))
            if (owner, name) in seen:
                continue
            seen.add((owner, name))
            if name[0] == "global" and name in prog.reassigned:
                asked += [(caller, part) for caller in callers.get(owner, ())]
            elif name[:2] == ("param", owner):
                place = definition.params.index(name[2])
                asked += [(caller, given) for caller in callers.get(owner, ())
                          if (given := (_bind(definition, caller) or {}).get(place)) is not None]
    return asked


def write_requested_lines(program: Program, payloads: PayloadNames,
                          method_bindings: dict | None = None) -> bool:
    """Write what the requests in ``payloads.runs`` ask for as lines of the
    script. Whether there was one to write.

    With ``payloads.nested`` such a line can make a request. No other request
    makes that one any more, so the next round writes what it asks for."""
    written = _write_lines(program, payloads, method_bindings)
    more = written and payloads.nested
    while more:
        more = _write_lines(program, payloads, method_bindings)
    return written


def _write_lines(program: Program, payloads: PayloadNames,
                 method_bindings: dict | None) -> bool:
    """Write the lines of the requests that no other request makes. Whether
    there was one to write."""
    if not payloads.runs:
        return False
    prog = ScriptIndex(program, method_bindings)
    prog.whole_way = payloads.whole_way
    ways = prog.ways()
    inner = _asked_by_requests(prog)
    # A function made for a request can make another one.
    payloads.asks_inside = payloads.asks_inside or bool(inner)
    fresh = names_after("pf_requested", taken_names(prog))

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
                    or not _can_be_a_line(prog, payload, payloads.nested)
                    or ways.changes_first(request, payload, on_the_way)):
                continue
            written, asked = _lines_for(prog, payload, fresh, request.loc)
            if owner is None:
                # What the bars of the request run of the turns there stands in its line already.
                # One in a function that is called there runs them all as lines above it.
                place = ahead_of_turns(program.body, place)
            lines.setdefault(place, []).extend(written)
            following |= on_the_way
            replace_nodes(request, {id(payload): asked})
            request.annotations = {**(request.annotations or {}), OWN_LINES_ANNOTATION: payload}
    if not lines:
        return False
    _put_ahead(prog, lines, following)
    return True


def _put_ahead(prog: ScriptIndex, lines: dict[int, list], following: set[str]) -> None:
    """Put ``lines`` ahead of the statements at their places, and each of the functions
    ``following``, which can read what they declare, behind those of the first statement that
    leads to it."""
    program, ways = prog.program, prog.ways()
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


def requests_with_a_turn(prog: ScriptIndex) -> list[tuple]:
    """The requests whose expression the chart works out too, since that
    changes something outside of it: ``(function, lines, statement, request)``,
    None for the function where a statement of the script makes the request.
    The statement stands in ``lines``, the innermost block (``_lines_to``).

    They are the requests of the lines that a bar comes to, in the script or in a
    function that such a line calls (``_Ways.by_line``), but for one whose
    expression makes a request itself. Whether another call of the function
    stands elsewhere makes no difference here (``_requests_without_a_turn``)."""
    inner, ways = _asked_by_requests(prog), prog.ways()
    found = []
    for owner, requests in prog.requests.items():
        for request in sorted(requests, key=request_key):
            payload = _request_payload(request)
            # ``_changes_outside`` also counts what only reads, and a copy.
            changes = _changes_outside if id(request) in ways.every_bar else _changed_names
            if (id(request) in inner or id(request) not in ways.by_line
                    or not changes(prog, payload)
                    or any(map(_request_name, _calls_in(prog, [payload])))):
                continue
            function = prog.funcs.get(owner)
            line = _lines_to((function or prog.program).body, request)[-1]
            found.append((function, *line, request))
    return found


def _lines_to(body: list, request: FuncCall) -> list[tuple]:
    """The statements on the way to ``request``: the one of ``body`` that makes
    it, then the one in a block of that, and so on down to the request's own line,
    each behind the list that it stands in."""
    def holds(part) -> bool:
        return any(node is request for node in _walk(part))

    way, block = [], body
    while block is not None:
        stmt = next(stmt for stmt in block if holds(stmt))
        way.append((block, stmt))
        block = next((arm for node in _walk(stmt) for arm in _arms(node) if holds(arm)), None)
    return way


def _in_other_arms(way: list[tuple], *, ahead: bool = False) -> list:
    """The lines in the arms of an ``if`` or a ``switch`` around the end of ``way``
    (``_lines_to``) that it doesn't lead through, with ``ahead`` those of the arms ahead of
    its own one."""
    found: list = []
    for (_block, around), (block, _stmt) in zip(way, way[1:]):
        arms = next(arms for node in _walk(around) for arms in [_arms(node)]
                    if any(arm is block for arm in arms))
        others = arms[:_index_of(arms, block)] if ahead else arms
        found += [line for arm in others if arm is not block for line in arm]
    return found


def _written_out(stmt) -> list[FuncCall]:
    """The requests that the line ``stmt`` writes out itself, in their order. A block
    in it has lines of its own."""
    in_blocks = {id(part) for node in _walk(stmt) for arm in _arms(node) for part in arm}
    found, pending = [], [stmt]
    while pending:
        node = pending.pop()
        if id(node) in in_blocks:
            continue
        if _request_name(node):
            found.append(node)
        else:
            pending.extend(syntax_children(node))
    return found


def _arms(node) -> list[list]:
    """The blocks of ``node``, none where it is no such statement. Those of an
    ``else if`` belong to the first ``if``, whose line holds all the conditions
    (recorded)."""
    if not isinstance(node, IfStmt):
        return _bodies(node) if isinstance(node, _BLOCKS) else []
    arms, follow = [node.body], node.else_body
    while len(follow) == 1 and (follow[0].annotations or {}).get(ELSE_IF_ANNOTATION):
        arms.append(follow[0].body)
        follow = follow[0].else_body
    return [arm for arm in (*arms, follow) if arm]


def requests_for_lines(prog: ScriptIndex) -> list[FuncCall]:
    """The requests that no evaluator can work out: one whose expression changes a list or
    an object outside of it, which would be the chart's; one whose bars run other lines
    around it (``_Ways.shares``) or above a call of its function (``_Ways.called_below``);
    one that reads a variable which another arm writes (``_Ways.beside_an_arm``);
    one that reads a name of a block of the script which more than its declaration gives its
    value: the class knows it as the chart's; one that reads what lines put into an array,
    a map or a matrix (``_reads_what_lines_fill``); and one that reads what a line worked out
    before a later one changed its source (``_worked_out_before_a_change``)."""
    turned = {id(request): request for *_line, request in requests_with_a_turn(prog)}
    return [*turned.values(), *(
        request for owner, requests in prog.requests.items() for request in requests
        if id(request) not in turned and (
            _changed_names(prog, _request_payload(request)) or id(request) in prog.ways().shares
            or id(request) in prog.ways().called_below
            or id(request) in prog.ways().beside_an_arm
            or owner is None and _reads_a_written_name(prog, _request_payload(request))
            or _reads_what_lines_fill(prog, owner, request)
            or _worked_out_before_a_change(prog, owner, request)))]


def _reads_what_lines_fill(prog: ScriptIndex, owner: str | None, request: FuncCall) -> bool:
    """Whether a line of the script above ``request`` changes an array, a map or a matrix
    that its value comes from, and an evaluator doesn't repeat it. It repeats only what a
    line does to an array by the array's own name (``written_array``)."""
    ways, payload = prog.ways(), _request_payload(request)
    place = ways.place(owner, request)
    if payload is None or place is None:
        return False
    above = [prog.program.body[index] for index in ways.lines_above(place, [payload])]
    filled: set[tuple] = set()
    for line in above:
        if names := ways.filled_by(line):
            filled |= names - {("global", written_array(node)) for node in _walk(line)}
    return bool(filled) and any(
        (prog.type_of(prog.decls.get(name)) or "").startswith(("array<", "map<", "matrix<"))
        for name in filled & ways._names_behind([payload, *above])[1])


def _worked_out_before_a_change(prog: ScriptIndex, owner: str | None, request: FuncCall) -> bool:
    """Whether ``request`` reads what a line of the script worked out of a variable or a list
    before a later line above the request changed that, as ``twice`` here::

        twice = size * 2
        size := close
        x = request.security(syminfo.tickerid, "60", twice)

    A request runs the lines above it in their order. An evaluator works such a line out where
    something reads its value, so behind the change. It runs a line in its place only where that
    writes a variable again, keeps a ``var``, or is a plain copy of such a one."""
    ways, payload = prog.ways(), _request_payload(request)
    place = ways.place(owner, request)
    if payload is None or place is None:
        return False
    roots = ways.with_lines(request, payload)
    # The last place at which an evaluator reads each variable, and the next change of each.
    read_at = dict.fromkeys(ways._names_behind(roots)[1], place)
    changed_at: dict[tuple, int] = {}
    for index in sorted(ways.lines_above(place, roots), reverse=True):
        line, at = prog.program.body[index], index
        changed, read = ways._names_of(index)
        if not (_runs_in_its_place(prog, line) or prog.declared(line) <= prog.reassigned):
            at = max(read_at.get(name, index) for name in prog.declared(line))
            if any(changed_at.get(name, at) < at for name in read):
                return True
        changed_at.update(dict.fromkeys(changed, index))
        for name in read:
            read_at[name] = max(read_at.get(name, index), at)
    return False


def _runs_in_its_place(prog: ScriptIndex, line) -> bool:
    """Whether an evaluator runs ``line`` of the script in its place whatever else writes there:
    it declares nothing, or a ``var``, or a plain copy of a variable that can change."""
    if isinstance(line, TupleAssign):
        return False
    if not isinstance(line, VarDecl) or line.is_var or line.is_varip:
        return True
    return prog.is_plain(line.value) and prog.refs.get(id(line.value)) in prog.unstable


def _reads_a_written_name(prog: ScriptIndex, payload) -> bool:
    """Whether ``payload`` has its value from a name of its block that a line behind the
    declaration writes, or that a call, a loop or a tuple gives (``ScriptIndex.own_value``)."""
    seen: set[tuple] = set()
    pending = [payload]
    while pending:
        for name in prog.own_names(pending.pop()):
            if (binding := prog.refs[id(name)]) in seen:
                continue
            seen.add(binding)
            if (value := prog.own_value(name)[1]) is None:
                return True
            pending.append(value)
    return False


def write_chart_turns(program: Program, payloads: PayloadNames) -> None:
    """Write what the requests in ``payloads.runs`` ask for as lines that the
    chart runs, for each of ``requests_with_a_turn``. Such a line stands ahead
    of the statement that makes the request. ``payloads.turnless`` gets
    ``_requests_without_a_turn`` and ``_calls_below``, and ``payloads.unseen`` gets
    ``changes_unseen``."""
    if not any(map(_request_name, _walk(program))):
        return
    prog = ScriptIndex(program)
    if _ask_once(prog):
        prog = ScriptIndex(program)
    if payloads.whole_way and _ask_ahead(prog):
        prog = ScriptIndex(program)
    prog.whole_way = payloads.whole_way
    payloads.unseen = changes_unseen(prog, payloads.traced)
    turns = [turn for turn in (requests_with_a_turn(prog) if payloads.runs else ())
             if request_key(turn[-1]) in payloads.runs
             and not (payloads.every_bar_alone and id(turn[-1]) not in prog.ways().every_bar)]
    turned = {id(request) for *_line, request in turns}
    payloads.turnless = (_requests_without_a_turn(prog, turned, payloads.traced)
                         + _calls_below(prog, payloads.traced))
    payloads.turns_passed_by = not turned <= prog.ways().every_bar
    fresh = names_after("pf_turn", taken_names(prog))
    for function, lines, stmt, request in turns:
        at = _index_of(lines, stmt)
        lines[at:at] = _turns_of(prog, request, fresh)
        if function is not None:
            function.is_single_expr = False


def give_charts_values(program: Program) -> None:
    """Put the call of a function in the place of the request that asks for it, where the
    function only reads variables without ``var`` that a line in a block has written above the
    request. TradingView doesn't work such a variable out on the requested bars for a function
    that the expression calls: it has the value that the chart gives it there, on every bar of
    the chart, whichever market the request names (recorded, in the block that writes it, below
    that one, and in each pass of a loop that writes it). Any other variable is worked out on the
    requested bars for such a function, too: a ``var``, and one that no block above the request
    writes. So is all that a function reads which reads one of each kind, the number of the bar
    beside such a variable, or has several lines (all recorded). No bars of another market are
    needed for the chart's value, so this comes before a value of another market is looked for
    (``external_requests.lower_no_data_requests``), and before what a loop changes is refused in
    a request (``loop_names_in_requests``). Each condition is a limit of what is recorded. The
    same rule holds, not recorded, for a timeframe finer than the chart's and for a line of a
    loop below the request."""
    if not any(map(_request_name, _walk(program))):
        return
    prog = ScriptIndex(program)
    inner = _asked_by_requests(prog)

    def merges(request: FuncCall, name: str) -> str | None:
        """The constant of ``barmerge`` for ``name``, None where it isn't known."""
        given = request_argument(request, name)
        return f"{name}_off" if given is None else getattr(
            resolve_barmerge_value(prog, given, f"{name}_on", f"{name}_off"), "member", None)

    replace_nodes(program, {
        id(request): call for request in prog.requests.get(None, ())
        for call in [_request_payload(request)]
        if _request_name(request) == "security" and id(request) not in inner
        and merges(request, "gaps") == "gaps_off"
        and request_argument(request, "currency") is None
        and request_argument(request, "calc_bars_count") is None
        and _only_reads_what_a_block_writes(prog, request, call)})


def _only_reads_what_a_block_writes(prog: ScriptIndex, request: FuncCall, call) -> bool:
    """Whether ``call``, the expression of ``request``, is one of a function whose one
    expression reads a number, a bool, a text or a color of the script that a block above has
    written (``_a_block_has_written``), also in a second function that it calls, and beside it
    only what is known before the first bar. The past of the variable is the requested bar's on
    TradingView, and so is the variable beside the number of the bar (both recorded)."""
    if (value := _one_expression(prog, call)) is None:
        return False
    pending, seen, found = [value], {id(value)}, False
    while pending:
        part = pending.pop()
        name = prog.refs.get(id(part), ("",))
        if name[0] == "global" and name in prog.reassigned and prog.is_plain(prog.decls.get(name)):
            if not _a_block_has_written(prog, request, name):
                return False
            found = True
        elif isinstance(part, (BinOp, Ternary, UnaryOp)):
            pending.extend(syntax_children(part))
        elif (value := _one_expression(prog, part)) is not None:
            pending += [*part.args, *part.kwargs.values()]
            if id(value) not in seen:
                seen.add(id(value))
                pending.append(value)
        elif name[0] != "param" and not prog.registration_value(part):
            return False
    return found and all(map(prog.registration_value, (*call.args, *call.kwargs.values())))


def _a_block_has_written(prog: ScriptIndex, request: FuncCall, name: tuple) -> bool:
    """Whether the script's variable ``name`` has no ``var`` and a line in a block or a loop above
    ``request``, which a line of the script makes, writes it: in a statement above, above the
    request in its own block, or in a loop around it. It makes no difference whether a line
    outside of every block writes it again behind that one (recorded). What a block below the
    request writes doesn't count, nor what another arm of an ``if`` or a ``switch`` around it
    does (both recorded)."""
    declared, ways = prog.decls[name], prog.ways()
    if declared.is_var or declared.is_varip:
        return False
    place = ways.places[id(request)]
    home = [prog.program.body[place]]
    around = [loop.body for loop in _walk(home)
              if isinstance(loop, (ForStmt, ForInStmt, WhileStmt))
              and any(node is request for node in _walk(loop.body))]
    above = [line for block, stmt in _lines_to(home, request)
             for line in block[:_index_of(block, stmt)]]
    return ways.written_in_blocks.get(name, place) < place or name in written_by(
        prog, [*around, *above])


def _one_expression(prog: ScriptIndex, call):
    """The one expression of the function that ``call`` calls, None where it has other lines."""
    if id(call) not in prog.call_ids or prog.call_target(call) in prog.overloaded:
        return None
    body = prog.funcs[prog.call_target(call)].body
    return body[0].expr if len(body) == 1 and isinstance(body[0], ExprStmt) else None


def _ask_once(prog: ScriptIndex) -> bool:
    """Give one request to the declarations of a function, or of one block in it, that ask
    for the same in the same words, as TradingView does (recorded): the second one doesn't
    see what a line between them changes, and the chart works the expression out once. The
    request can be a part of what both say, as in ``nz(...)``, and they can be tuples
    (recorded). Whether there were such. Only a list or an object can tell the difference."""
    alike: list[tuple[list, list[tuple]]] = []
    blocks = {id(lines): lines for stmt in prog.program.body
              if isinstance(stmt, (FuncDef, MethodDef))
              for lines in (stmt.body, *(arm for node in _walk(stmt.body) for arm in _arms(node)))}
    for block in blocks.values():
        declared: dict[tuple, list[tuple]] = {}
        for line in block:
            if isinstance(line, TupleAssign) or (
                    isinstance(line, VarDecl) and not (line.is_var or line.is_varip)):
                written = _written_out(line)
                # Several in one line are a row, whose requests run each other's expressions.
                if len(written) == 1:
                    declared.setdefault(prog.argument_key(line.value), []).append((line, *written))
        alike += [(block, asked) for asked in declared.values()
                  if len(asked) > 1 and _names_a_thing(prog, _request_payload(asked[0][1]))]
    fresh = names_after("pf_asked", taken_names(prog)) if alike else None
    for block, asked in alike:
        line, request = asked[0]
        # A tuple is declared part by part, and any other value may stand inside of the line's.
        tuples = isinstance(line, TupleAssign) and line.value is request
        parts = [fresh() for _name in line.names] if tuples else []
        held = (TupleAssign(names=parts, value=request, loc=request.loc) if parts
                else VarDecl(name=fresh(), value=request, loc=request.loc))
        block.insert(_index_of(block, line), held)
        for line, request in asked:
            if parts:
                at = _index_of(block, line)
                block[at:at + 1] = [
                    VarDecl(name=name, value=Identifier(name=part, loc=request.loc), loc=line.loc)
                    for name, part in zip(line.names, parts) if name != "_"]
            else:
                replace_nodes(line, {id(request): Identifier(name=held.name, loc=request.loc)})
    return bool(alike)


def _ask_ahead(prog: ScriptIndex) -> bool:
    """Give a request in the expression of another one a line of its own ahead of the first
    statement that leads to it, where that expression changes a list or an object: the chart
    works such an expression out as well, with a line that makes no request. A variable that
    holds a request is worked out on the bars of the request which reads it, as one inside of
    its expression is (recorded). Only for one that changes nothing, whose symbol and timeframe
    are known before the first bar, that no name of a function or a block has a part in, and
    that reads nothing which the script changes from that statement to the last one that leads
    to it. Whether there was one."""
    ways, fresh = prog.ways(), names_after("pf_asked", taken_names(prog))
    lines: dict[int, list] = {}
    following: set[str] = set()
    named: dict[int, Identifier] = {}
    inside: set[int] = set()  # what stands in one that has a line already
    asked = [_request_payload(request) for requests in prog.requests.values()
             for request in requests]
    for request in _calls_in(prog, [part for part in asked if _changed_names(prog, part)]):
        if _request_name(request) != "security" or id(request) in inside:
            continue
        owner = prog.owner.get(id(request))
        on_the_way, place = ways.functions_to(owner), ways.place(owner, request)
        parts = [*request.args, *request.kwargs.values()]
        if (on_the_way is None or place is None or prog.depends_on_scope(parts)
                or _changed_names(prog, parts) or _tuple_size(prog, _request_payload(request))
                or not all(_registers(prog, *given) for given in _context_arguments(request))):
            continue
        read = ways._names_behind(parts)[1]
        calls = [request, *(call for name in on_the_way for call in prog.calls[name])]
        last = max(ways.places.get(id(call), place) for call in calls)
        if any(not read.isdisjoint(ways._names_of(index)[0]) for index in range(place, last + 1)):
            continue
        inside.update(map(id, _walk(request)))
        line = VarDecl(name=fresh(), value=request, loc=request.loc)
        named[id(request)] = Identifier(name=line.name, loc=request.loc)
        lines.setdefault(place, []).append(line)
        following |= on_the_way
    if lines:
        replace_nodes(prog.program, named)
        _put_ahead(prog, lines, following)
    return bool(lines)


def ahead_of_turns(body: list, place: int) -> int:
    """The place of the first line with which the chart works out what a request in the
    statement ``place`` of ``body`` asks for, or ``place`` where there is none."""
    turned = _asked_in(body[place])
    return next((index for index, stmt in enumerate(body[:place])
                 if chart_turn_of(stmt) in turned), place)


def _asked_in(stmt) -> set[tuple]:
    """The requests that ``stmt`` makes itself, by ``request_key``."""
    return {request_key(node) for node in _walk(stmt) if _request_name(node)}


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


def _requests_without_a_turn(prog: ScriptIndex, turned: set[int], traced) -> list[tuple]:
    """The changes of a list or an object that the chart and a request can't
    both have as TradingView does: ``(request, name, whether the script makes
    what the name holds anew on each bar, place)``.

    A request changes something in its expression. The place is a call on the way to
    it that a bar doesn't make with its line (``_Ways.passed_by``), or the request
    itself if there is none and it isn't ``turned``. One that is turned isn't here for
    a thing that each bar makes anew. The third part is None for a request that itself
    changes nothing and whose bars run what others ask for, which does
    (``_Ways.shares``): with lines of its own it misses nothing."""
    reached, ways = {None, *_reached(prog, traced)}, prog.ways()
    found: dict[tuple, tuple] = {}
    for owner, requests in prog.requests.items():
        for request in requests if owner in reached else ():
            itself = _changed_names(prog, _request_payload(request))
            for place in ways.passed_by(owner) or ([] if id(request) in turned else [request]):
                for name in itself or ways.shares.get(id(request), ()):
                    declared = prog.decls.get(name)
                    written = name[-1] if declared is None else declared.name
                    found.setdefault((request_key(request), written, request_key(place)),
                                     (request, name, place, bool(itself)))
    turnless = []
    for key in sorted(found):
        request, name, place, itself = found[key]
        anew = _is_made_on_each_bar(prog, name, ways.stores) if itself else None
        if not (anew and id(request) in turned):
            turnless.append((request, key[1], anew, place))
    return turnless


def _calls_below(prog: ScriptIndex, traced) -> list[tuple]:
    """The same as ``_requests_without_a_turn`` for the requests that run lines above a call
    of their function (``_Ways.called_below``), with that call. The third part is None: with
    lines of its own such a request misses nothing. Where only a line ahead of the block reads
    what they change, the request does without them if it has to."""
    reached, ways = {None, *_reached(prog, traced)}, prog.ways()
    found = {(request_key(call), name): (request, name, None, call)
             for request, call, name, _where in ways.through_functions
             if name is not None and ways.called_below.get(id(request), {}).get(id(call))
             and prog.owner.get(id(request)) in reached}
    return [found[key] for key in sorted(found)]


def changes_unseen(prog: ScriptIndex, traced) -> list[tuple]:
    """Where a request may miss a line, since what TradingView gives isn't recorded, or since the
    request can't have it: ``(code, call, name, requests)``. The last are the keys of the
    requests that miss nothing with lines of their own, and None for one that may do so anyway.

    Of ``PF-W3020`` a function stands between the request and the line, which changes what it
    reads, and the call is in a loop, a block or an arm of the script with that line, or beside
    its arm (``_Ways.through_functions``). A request in a function that a block calls below the
    line has it, or the script is refused (``_calls_below``). Of ``PF-W3021`` the request itself
    stands in a loop and names a list or an object that a line above it there changes, or an
    object that a line below it does, there or behind the loop. What it reads out of such a one
    by the name in that line is refused by now (``loop_names_in_requests``). A line below a
    request never reaches it (recorded for a variable): of a variable and a list ``PF-W2014``
    tells that. The words of ``PF-W3020`` stand for both where nobody knows."""
    reached, ways = {None, *_reached(prog, traced)}, prog.ways()
    inner = _asked_by_requests(prog)

    def filled_around(request: FuncCall) -> set[tuple]:
        """What the request of a loop can miss of the lists and objects that it names."""
        loop = next((node for node in _walk(ways.home(request))
                     if isinstance(node, (ForStmt, ForInStmt, WhileStmt))
                     and any(part is request for part in _walk(node.body))), None)
        if loop is None:
            return set()
        way = [(block, _index_of(block, stmt)) for block, stmt in _lines_to(loop.body, request)]
        above = [line for block, index in way for line in block[:index]]
        below = [line for block, index in way for line in block[index + 1:]]
        if id(request) in ways.places:
            below += [stmt for stmt in prog.program.body[ways.places[id(request)] + 1:]
                      if not isinstance(stmt, (FuncDef, MethodDef))]
        above, below = (with_other_names(_changed_names(prog, lines, ways._asked), ways.other_names)
                        for lines in (above, below))
        return above | {name for name in below
                        if element_type(prog.type_of(prog.decls.get(name))) is None}

    found: dict[tuple, tuple] = {}
    told: set[int] = set()
    for request, call, name, where in ways.through_functions:
        known = where is not None and id(request) not in inner
        if name is None or prog.owner.get(id(request)) not in reached or (
                known and ways.called_below.get(id(request), {}).get(id(call))):
            continue
        *_warning, asking = found.setdefault(
            (request_key(call), name), ("PF-W3020", call, name, set()))
        asking.add(request_key(request) if known else None)
        if not known:
            told.add(id(request))
    for owner, requests in prog.requests.items():
        for request in requests if owner in reached else ():
            itself = set() if id(request) in told else ways._names_in(
                ways.with_lines(request, _request_payload(request)))[1]
            for name in itself & filled_around(request) if itself else ():
                found[request_key(request), name[-1]] = "PF-W3021", request, name[-1], {None}
    return [found[key] for key in sorted(found)]


def requests_without_lines(program: Program, payloads: PayloadNames) -> set[tuple]:
    """The requests that have no lines of their own and can't do without: one
    that is marked so, and one that has a turn on the chart, since an evaluator
    repeats the lines above its call and would run that turn too."""
    if not payloads.runs:
        return set()
    nodes = list(_walk(program))
    turns = {chart_turn_of(node) for node in nodes} - {None}
    return {request_key(node) for node in nodes
            if _request_name(node) and (
                request_key(node) in turns or NEEDS_LINES_ANNOTATION in (node.annotations or {}))
            and (node.annotations or {}).keys().isdisjoint((OWN_LINES_ANNOTATION, DEAD_ANNOTATION))}


def names_after(stem: str, taken: set[str]):
    """Gives a new name at each call, ``stem`` with a number, which ``taken`` then
    holds."""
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


# The kinds of a line in the body of a function.
_LINES = (Assignment, ExprStmt, ForInStmt, ForStmt, IfStmt, SwitchStmt, TupleAssign, VarDecl,
          WhileStmt)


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
        self._above: dict[tuple, tuple[frozenset[int], frozenset[tuple]]] = {}
        self._changes: dict[int, set[tuple]] = {}
        self._own_changes: dict[int, set[tuple]] = {}
        self._asked_by: dict[int, set[tuple]] = {}

    def lines_above(self, place: int, roots, asked: tuple | None = None) -> frozenset[int]:
        """The statements of the script ahead of ``place`` that lead to what
        ``roots`` and the functions they call read: they declare or write such
        a variable, or change what it holds, also under another name. A line that
        one request alone runs (``step_of``) is among them for the request
        ``asked`` only."""
        return self._led_from(place, self._names_behind(roots)[1], asked)[0]

    def _led_from(self, place: int, names: set[tuple],
                  asked: tuple | None = None) -> tuple[frozenset[int], frozenset[tuple]]:
        """``lines_above`` for the variables ``names`` of the script, and all that these lines
        read, with ``names``."""
        key = place, frozenset(names), asked
        if key not in self._above:
            wanted, taken = set(names), set()
            more = True
            while more:
                more = False
                for index in reversed(range(place)):
                    changed, read = self._names_of(index)
                    if (index not in taken and not wanted.isdisjoint(changed)
                            and step_of(self.prog.program.body[index]) in (None, asked)):
                        taken.add(index)
                        wanted |= read
                        more = True
            self._above[key] = frozenset(taken), frozenset(wanted)
        return self._above[key]

    def behind_lines_above(self, step: FuncCall, names: set[tuple]) -> frozenset[tuple]:
        """What the script's statement with the request or the call ``step`` changes of that from
        which the lines ahead of it work ``names`` out: such a line sees the change on the next
        bar. Without what a loop around ``step`` changes: nobody has recorded what TradingView
        does there."""
        place = self.places[id(step)]
        found = (self._led_from(place, names)[1] - names) & self._names_of(place)[0]
        for node in _walk(self.prog.program.body[place]) if found else ():
            if isinstance(node, (ForStmt, ForInStmt, WhileStmt)) and any(
                    part is step for part in _walk(node.body)):
                found -= self.changed_by(node)
        return found

    def _names_of(self, index: int) -> tuple[set, set]:
        """``_names_behind`` of a top-level statement, with each name of a list or an
        object that it changes (``filled_by``)."""
        if index not in self._statements:
            prog, stmt = self.prog, self.prog.program.body[index]
            changed, read = ((set(), set()) if isinstance(stmt, (FuncDef, MethodDef))
                             else self._names_behind(stmt))
            if not all(prog.is_plain(prog.decls.get(name)) for name in changed):
                changed |= self.filled_by(stmt)
            self._statements[index] = changed, read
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
                      start: int | None = None, top: FuncCall | None = None, steps=()) -> bool:
        """Whether the way to ``request`` can change a variable of the script
        that ``payload`` reads: a line ahead of the way would miss it. The way
        starts at the statement ``start``, for a request in a function at its call ``top``,
        for what a function made for the request holds
        (``security_contexts._RequestFunctions``), or at any that leads to it.
        A line that such a function takes along, or that stands ahead of the way for this
        request alone, is no part of the way: in a function only where every bar makes
        the request and so runs that line. ``steps`` are lines that will stand ahead of the
        way so. Nor is a turn that it takes along, with what is asked for there, nor what a
        statement of the script writes out itself: its turns stand above it. And the request
        doesn't see what others in another arm of an ``if`` or a ``switch`` ask for, in the
        script no line there at all, nor what they ask for below it in a loop: every pass has
        the one value of the requested bar (recorded). A request in a function that is called
        in an arm of the script has no variable from the others either (recorded). Nor does it
        see which variables are written below it there (``_written_below``)."""
        prog = self.prog
        if start is None and id(request) in self.shares:
            return True  # Neither a function nor the script holds the lines that it has to run.
        if prog.whole_way:
            return self._misses_a_change(request, payload, on_the_way)
        in_script = id(request) in self.places
        mark = mark_of_steps(payload, request_key(request))
        steps = [*steps, *(stmt for stmt in prog.program.body if step_of(stmt) == mark)]
        # With the lines above its call in a block a request is as one that stands there itself.
        in_block = in_script or bool(steps) or mark != request_key(request)
        behind = _nodes_behind(prog, [payload, *steps])
        read = {prog.refs[id(node)] for node in behind
                if prog.refs.get(id(node), ("",))[0] == "global"}
        if not read:
            return False
        along = {request_key(node) for node in behind if isinstance(node, _LINES)} - {()}
        every_bar = in_script or id(request) in self._on_every_bar
        known = {request_key(request), *map(chart_turn_of, behind)} - {None}
        leads = {id(request), *(id(call) for name in on_the_way for call in prog.calls[name])}
        used = ([self.places[call] for call in leads if call in self.places]
                if start is None else [start])
        regions = [prog.program.body[min(used):max(used) + 1],
                   *(prog.funcs[name].body for name in on_the_way)]
        written_out = {id(node) for stmt in regions[0] if not isinstance(stmt, (FuncDef, MethodDef))
                       for asked in _written_out(stmt) for node in _walk(_request_payload(asked))}
        # In a loop around several calls on the way each of them is a request in every pass.
        function = prog.funcs.get(prog.owner.get(id(request)))
        once = all(len(prog.calls[name]) == 1 for name in on_the_way)
        changed: set[tuple] = set()
        for region in regions:
            itself = (self.itself(request, known) if once or function is not None
                      and region is function.body else frozenset())
            above, in_arms, below = _ahead(
                prog, region, leads if top is None or region is not regions[0] else {id(top)},
                request)
            taken = along if every_bar or region is regions[0] else ()
            above = [part for part in above
                     if chart_turn_of(part) not in known and request_key(part) not in taken]
            changed |= _changed(prog, _nodes_behind(prog, above, itself | written_out | below))
            if not (in_block and region is regions[0]):
                beside = _changed(prog, _nodes_behind(prog, in_arms, self._asked))
                changed |= beside if region is not regions[0] else {
                    name for name in beside if not prog.is_plain(prog.decls.get(name))}
        return not read.isdisjoint(changed)

    def _misses_a_change(self, request: FuncCall, payload, on_the_way: set[str]) -> bool:
        """``changes_first`` where a request runs the lines above each step of the way to it
        (``ScriptIndex.whole_way``). A line of the way that it has a copy of is nothing it
        misses, in a function only where every bar comes to all steps, or where the line
        changes nothing but what its requests ask for. In a loop around a step no request sees
        what another one asks for, but in a line above it there: every pass has the one value
        of the requested bar (recorded). The lines that another request alone runs are no part
        of the way, nor is a variable's value from another arm of the script (recorded)."""
        prog, body, key = self.prog, self.prog.program.body, request_key(request)
        mark = mark_of_steps(payload, key)
        steps = [stmt for stmt in body if step_of(stmt) == mark]
        in_block = id(request) in self.places or bool(steps) or mark != key
        behind = _nodes_behind(prog, [payload, *steps])
        read = with_other_names(
            {prog.refs[id(node)] for node in behind if id(node) in prog.refs}, self.other_names)
        held = {request_key(node) for node in behind if isinstance(node, _LINES)} - {()}
        turned = {key, *map(chart_turn_of, behind)} - {None}
        calls = [call for name in on_the_way for call in prog.calls[name]]
        leads = {id(request), *map(id, calls)}
        every_bar = id(request) in self.places or self._on_every_bar.issuperset(map(id, calls))
        places = [self.places[call] for call in leads if call in self.places]
        used = [place for place in places if not _is_requested(body[place])] or places
        script = [stmt for stmt in body[min(used):max(used) + 1] if not _is_requested(stmt)]
        changed: set[tuple] = set()
        for region in (script, *(prog.funcs[name].body for name in on_the_way)):
            lines, loops, in_arms, asked, below = _steps_in(prog, region, leads, request)
            changed |= self._given_in([line for line in lines if not (
                chart_turn_of(line) in turned or request_key(line) in held and (
                    region is script or every_bar or not self.own_changes(line)))], self._payloads)
            changed |= self._given_in(asked) | self._given_in(loops, self._asked | below)
            if not (in_block and region is script):
                beside = self._given_in(in_arms, self._asked)
                changed |= beside if region is not script else {
                    name for name in beside if not prog.is_plain(prog.decls.get(name))}
        return not read.isdisjoint(with_other_names(changed, self.other_names))

    def _given_in(self, roots: list, left_out=frozenset()) -> set[tuple]:
        """The names that get another value in ``roots`` or in a function that they call, and
        those whose list or object holds something else then, but by the nodes whose ids are
        ``left_out``."""
        refs = self.prog.refs
        return _changed_names(self.prog, roots, left_out) | {
            refs[id(node.target)] for node in _nodes_behind(self.prog, roots, left_out)
            if _writes_a_variable(node) and id(node.target) in refs}

    @cached_property
    def _asked(self) -> frozenset[int]:
        """The ids of the nodes of what the requests ask for, and of their turns on
        the chart."""
        return frozenset(_asked_nodes(self.prog.program))

    @cached_property
    def _payloads(self) -> frozenset[int]:
        """The ids of the nodes of what the requests ask for, without those turns."""
        return frozenset(nodes_asked_for(self.prog.program))

    def own_changes(self, line) -> set[tuple]:
        """The names of the lists and objects that ``line`` changes, each name of such a one,
        without what a request asks for there or in a function that it calls."""
        if (names := self._own_changes.get(id(line))) is None:
            names = self._own_changes[id(line)] = with_other_names(
                _changed_names(self.prog, line, self._asked), self.other_names)
        return names

    def asked_by(self, line) -> set[tuple]:
        """The names of those that only the requests there ask to change."""
        if (names := self._asked_by.get(id(line))) is None:
            names = self._asked_by[id(line)] = with_other_names(
                _changed_names(self.prog, line), self.other_names) - self.own_changes(line)
        return names

    def home(self, request: FuncCall) -> list:
        """The lines of the function that makes ``request``, or the one statement of the
        script that does."""
        prog = self.prog
        if (place := self.places.get(id(request))) is not None:
            return [prog.program.body[place]]
        owner = prog.owner.get(id(request))
        if owner in prog.funcs and owner not in prog.overloaded:
            return prog.funcs[owner].body
        return next(stmt.body for stmt in prog.program.body
                    if isinstance(stmt, (FuncDef, MethodDef))
                    and any(node is request for node in _walk(stmt.body)))

    def itself(self, request: FuncCall, known: set[tuple]) -> frozenset[int]:
        """The ids of the nodes of what ``request`` and the others around it ask for,
        each with its turn on the chart, but for those above it that aren't among
        ``known``."""
        home = self.home(request)
        way = _lines_to(home, request)
        above = {request_key(node) for block, stmt in way for line in block[:_index_of(block, stmt)]
                 for node in _walk(line) if _request_name(node)}
        above |= {request_key(asked) for _block, stmt in way[:-1] for asked in _written_out(stmt)}
        return frozenset(_asked_nodes(home, above - known))

    @cached_property
    def shares(self) -> dict[int, set[tuple]]:
        """The requests whose bars run more than the lines of the script above them and
        their own expression, as TradingView's do (recorded), by their ids, each with the
        names of the lists and objects that the others ask to change. A request runs what
        ``_asked_around`` gives, and each line above it that changes what it reads: in its
        block of the script, and in a function that every bar runs. Of the others only one
        that names a list or an object can tell. A function that is made for a request
        holds these lines already, or the script does (``step_of``). In a block it can name
        what they change itself, a function that it calls reads a variable (recorded), or a line
        ahead of the block reads it on the next bar (``behind_lines_above``). Nobody knows it
        for a list or an object that such a function reads, nor for a call that can have the
        chart's own value (``_charts_alone``). With ``ScriptIndex.whole_way`` a line above that
        calls a function with such a request asks for it as well, and one with a block that
        holds it."""
        prog, found = self.prog, {}
        inner = _asked_by_requests(prog)
        a_bar_later = {id(request) for request, call, name, where in self.through_functions
                       if call is request and name is None and where == "above"}
        for owner, requests in prog.requests.items():
            changes = {id(request): names for request in requests if id(request) not in inner
                       and (names := _changed_names(prog, _request_payload(request)))}
            if owner not in prog.funcs and owner is not None and (
                    not changes or len(requests) < 2):
                continue
            for request in requests:
                payload = _request_payload(request)
                if (id(request) in inner or payload is None
                        or WRITTEN_PAYLOAD_ANNOTATION in (payload.annotations or {})):
                    continue
                way = _lines_to(self.home(request), request)
                names = set().union(*(changes.get(id(asked), ()) for asked in _asked_around(way)
                                      if asked is not request))
                own_lines = (len(way) > 1 if owner is None
                             else owner in prog.funcs and id(request) in self._on_every_bar)
                above = [line for block, stmt in way for line in block[:_index_of(block, stmt)]]
                if prog.whole_way:
                    names = names.union(*(self.asked_by(line) for line in above
                                          if chart_turn_of(line) is None))
                if not names and not own_lines:
                    continue
                asked = [payload, *_lines_giving(prog, above, payload)]
                read = self._names_behind(asked)[1] if own_lines else set()
                if owner is None and read:
                    itself, alone = self._names_in(asked)[1], self._charts_alone(request)
                    read = {name for name in read if name in itself
                            or not alone and prog.is_plain(prog.decls.get(name))}
                if names and _names_a_thing(prog, asked) or id(request) in a_bar_later or any(
                        chart_turn_of(line) is None and not read.isdisjoint(self.changed_by(line))
                        for line in (above if read else ())):
                    found[id(request)] = names
        return found

    def _charts_alone(self, request: FuncCall) -> bool:
        """Whether a line of the script makes ``request``, and its expression is only the call of
        a function that has the chart's own value in a plain request (``give_charts_values``)."""
        return id(request) in self.places and _only_reads_what_a_block_writes(
            self.prog, request, _request_payload(request))

    def with_lines(self, call: FuncCall, asked) -> list:
        """``asked``, written where ``call`` is made, with the lines above it there that give
        it a name of the function or the block."""
        above = [line for block, stmt in _lines_to(self.home(call), call)
                 for line in block[:_index_of(block, stmt)]]
        return [asked, *_lines_giving(self.prog, above, asked)]

    @cached_property
    def called_below(self) -> dict[int, dict[int, bool]]:
        """The requests in functions that a block of the script calls below a line which
        changes what they read there, by their ids, each with the ids of these calls, and
        whether such a line changes that itself or only what a line ahead of the block reads.
        TradingView's request runs such a line on each of its bars, whatever the condition of
        the block says there, as if it stood in the block itself (recorded). The function made
        for this call holds the line, or the script does for it alone (``step_of``)."""
        found, inner = {}, _asked_by_requests(self.prog)
        for request, call, name, where in self.through_functions:
            if where == "above" and call is not request and id(request) not in inner:
                calls = found.setdefault(id(request), {})
                calls[id(call)] = calls.get(id(call), False) or name is not None
        return found

    @cached_property
    def beside_an_arm(self) -> set[int]:
        """The ids of the requests that read a variable, by its name, through a function or through
        a line ahead of the block, which another arm of an ``if`` or a ``switch`` of the script
        writes, one around the request or around a call of its function. TradingView's request
        never runs that line (recorded). An evaluator repeats it where the condition holds on the
        requested bar."""
        prog, inner = self.prog, _asked_by_requests(self.prog)
        found = {id(request) for request, _call, _name, where in self.through_functions
                 if where == "beside"}
        for request in prog.requests.get(None, ()):
            payload = _request_payload(request)
            if payload is None or WRITTEN_PAYLOAD_ANNOTATION in (payload.annotations or {}):
                continue
            beside = written_by(prog, _in_other_arms(_lines_to(self.home(request), request)))
            if beside and not beside.isdisjoint(
                    self._names_in(self.with_lines(request, payload))[1]):
                found.add(id(request))
        return found - inner

    @cached_property
    def through_functions(self) -> list[tuple]:
        """Where a function stands between a line of the script and a request that reads what
        the line changes, with both in one block, in two arms of one ``if`` or ``switch``, or
        in one loop: ``(request, call, name, where)``. The call is the one there. It calls the
        function that makes the request, or it is the request, which calls a function that reads
        the variable.

        ``where`` is what TradingView does with the line, as far as that is recorded. It is
        ``"above"`` if the line stands above the call in its block, also ahead of a loop around
        the call: the request runs it on each of its bars. So it is for what ``_run_above`` gives
        with ``ScriptIndex.whole_way``. It is ``"beside"`` if only another arm writes a
        variable: the request never runs that. It is None where nobody knows it: for a
        line of a loop, for a request in a function whose expression calls another one that
        reads the variable, for a list or an object that another arm changes, or that a
        function of the expression reads, and for a call that has the chart's own value in a
        plain request (``give_charts_values``), but gaps, a currency or a count of bars beside
        it here. A request whose lines are made already is none of them.

        The name is None where a line of the script ahead of the block stands between the two,
        with a function or without one: it works out what the request reads, from what the block
        changes (``behind_lines_above``). So a line ``"above"`` the call reaches the request with
        the next bar, and one ``"beside"`` it never does."""
        prog, found = self.prog, []

        def names_in(asked: list) -> set[tuple]:
            """The variables of the script that ``asked`` reads and the parameters, each with
            whether only a function that it calls reads it."""
            itself = self._names_in(asked)[1] | {
                prog.refs[id(name)] for name in prog.scope_names(asked, ("param",))}
            return {(name, name not in itself)
                    for name in itself | self._names_behind(asked)[1]}

        def changed_in(lines: list, left_out=frozenset()) -> set[tuple]:
            """What ``lines`` change, without what a request asks for."""
            filled = _changed_names(prog, lines, self._asked) if lines else set()
            return written_by(prog, lines, left_out) | (
                filled and with_other_names(filled, self.other_names))

        def changed_around(call: FuncCall) -> tuple[set[tuple], set[tuple], set[tuple]]:
            """What the lines above ``call`` in its block of the script change, ahead of a loop
            around it, what those in another arm of an ``if`` or a ``switch`` of the script
            around it do, and what any line of such a loop does. A variable that the loop writes
            below the call alone has its value from ahead of the loop (recorded for a request
            that stands there itself)."""
            home = self.home(call)
            loops = [node for node in _walk(home)
                     if isinstance(node, (ForStmt, ForInStmt, WhileStmt))
                     and any(part is call for part in _walk(node.body))]
            way = _lines_to(home, call) if id(call) in self.places else []
            above = [line for block, stmt in takewhile(
                        lambda step: all(step[0] is not loop.body for loop in loops), way[1:])
                     for line in block[:_index_of(block, stmt)]]
            below = set().union(*(_written_below(loop, {id(call)}) for loop in loops))
            return changed_in(above), changed_in(_in_other_arms(way)), changed_in(
                [line for loop in loops for line in loop.body], below)

        def look(request: FuncCall, call: FuncCall, names: set[tuple]) -> None:
            above, beside, in_loop = changed_around(call) if names else (set(), set(), set())
            as_named = call is request and not self._charts_alone(request)
            for name, behind in sorted(names):
                if (name[0] != "global" or name not in above | beside | in_loop
                        or behind and (name, False) in names):
                    continue
                plain = prog.is_plain(prog.decls.get(name))
                where = ("above" if name in above
                         else "beside" if plain and name not in in_loop else None)
                found.append((request, call, name[-1],
                              where if not behind or plain and as_named else None))
            if prog.whole_way and call is not request:
                found.extend(
                    (request, call, name, "above") for name in self._run_above(call, names))

        def look_ahead(request: FuncCall, call: FuncCall, names: set[tuple]) -> None:
            """The same for what a line of the script ahead of the block works ``names`` out of."""
            if not names or id(call) not in self.places:
                return
            unknown = call is not request or self._charts_alone(request)
            more = self.behind_lines_above(call, {
                name for name, behind in names if not (behind and unknown)})
            if not (more := more - {name for name, _behind in names}):
                return
            above, beside, _in_loop = changed_around(call)
            if not more.isdisjoint(above):
                found.append((request, call, None, "above"))
            elif any(prog.is_plain(prog.decls.get(name)) for name in more & beside):
                found.append((request, call, None, "beside"))

        for owner, requests in prog.requests.items():
            for request in requests:
                payload = _request_payload(request)
                if payload is None or WRITTEN_PAYLOAD_ANNOTATION in (payload.annotations or {}):
                    continue
                names = names_in(self.with_lines(request, payload))
                look_ahead(request, request, names)
                # No function stands between a line and what the request names itself.
                look(request, request, {(name, behind) for name, behind in names if behind})
                known: dict[int, tuple[FuncCall, set[tuple]]] = {}
                pending = [(request, names)] if names else []
                while pending:
                    call, names = pending.pop()
                    function = prog.owner.get(id(call))
                    if function in prog.overloaded:
                        continue
                    for outer in prog.calls.get(function, ()):
                        given = [prog.param_arg(function, outer, name[2])
                                 for name, _behind in sorted(names)
                                 if name[:2] == ("param", function)]
                        more = {(name, behind) for name, behind in names if name[0] == "global"} | (
                            names_in(self.with_lines(outer, given)) if given else set())
                        before = known.get(id(outer), (outer, set()))[1]
                        if not more <= before:
                            known[id(outer)] = outer, before | more
                            pending.append(known[id(outer)])
                for outer, names in known.values():
                    look(request, outer, names)
                    look_ahead(request, outer, names)
        return found

    def _run_above(self, call: FuncCall, names: set[tuple]) -> list[str]:
        """Those of ``names``, which a request behind ``call`` reads (``through_functions``),
        whose list or object a line above the call changes that the request runs with
        ``ScriptIndex.whole_way``: a line of a function that every bar calls, and any other one
        whose requests ask for the change."""
        every_bar = id(call) not in self.places and id(call) in self._on_every_bar
        changed: set[tuple] = set()
        for block, stmt in _lines_to(self.home(call), call):
            for line in block[:_index_of(block, stmt)]:
                changed |= self.asked_by(line) | (self.own_changes(line) if every_bar else set())
        return sorted({name[-1] for name, _behind in names if not changed.isdisjoint(
            with_other_names({name}, self.other_names))})

    def changed_by(self, line) -> set[tuple]:
        """``filled_by``, with the script's variables that ``line`` writes."""
        return self.filled_by(line) | written_by(self.prog, line)

    def filled_by(self, line) -> set[tuple]:
        """The names of the script's lists and objects that ``line`` changes, each name of
        such a one, but for what the requests that it makes itself ask for: their turns on
        the chart do that."""
        if id(line) not in self._changes:
            # Most lines can't change one: the names that they could change are at hand.
            filled = self._names_behind(line)[0] and _changed_names(
                self.prog, line, nodes_asked_for(line))
            self._changes[id(line)] = {
                name for name in filled and with_other_names(filled, self.other_names)
                if name[0] == "global"}
        return self._changes[id(line)]

    @cached_property
    def written_in_blocks(self) -> dict[tuple, int]:
        """The place of the first statement that writes a variable of the script in a block or a
        loop, also in the value that it gives another one, by the variable's name."""
        found: dict[tuple, int] = {}
        for index, stmt in enumerate(self.prog.program.body):
            for name in written_by(self.prog, stmt, {id(stmt)}):
                found.setdefault(name, index)
        return found

    @cached_property
    def other_names(self) -> dict[tuple, set[tuple]]:
        """``shared_by`` for the whole script."""
        return shared_by(self.prog, _walk(self.prog.program))

    @cached_property
    def stores(self) -> list[tuple]:
        """The ``_stores`` of the whole script."""
        return [store for node in _walk(self.prog.program) for store in _stores(self.prog, node)]

    @cached_property
    def _on_every_bar(self) -> frozenset[int]:
        """The ids of the calls that every bar makes."""
        return frozenset(map(id, self.prog.calls_every_run_makes()))

    @cached_property
    def every_bar(self) -> set[int]:
        """The ids of the calls that every bar makes, also in every pass of a counted
        loop."""
        made = self.prog.calls_every_run_makes(passes=(ForStmt,))
        return {id(call) for call in made} - self._once

    @cached_property
    def by_line(self) -> set[int]:
        """The ids of the calls of which it is known when TradingView works them out, in
        the script and in the functions that such a call leads to. A function runs
        where the bar comes to its call. The expression of a request is worked out with
        its line, also in an arm of ``?:``, behind ``and``, in the condition of an
        ``else if``, in a later case of a ``switch`` and in the first value of a ``var``
        that the bar doesn't come to (recorded). It isn't known for a function that
        gives a ``var`` its first value."""
        prog = self.prog
        reached: set[str | None] = {None}
        fresh = reached
        while fresh:
            fresh = {name for name, calls in prog.calls.items()
                     if name not in reached and name not in prog.overloaded
                     and any(prog.owner.get(id(call)) in reached and id(call) not in self._once
                             for call in calls)}
            reached |= fresh
        asked = {id(request) for held in prog.requests.values() for request in held}
        return {call for call, owner in prog.owner.items()
                if owner in reached and (call in asked or call not in self._once)}

    @cached_property
    def _once(self) -> set[int]:
        """The ids of what stands in the first value of a ``var``: it is worked out
        on one bar alone."""
        return {id(node) for stmt in _walk(self.prog.program) if isinstance(stmt, VarDecl)
                and (stmt.is_var or stmt.is_varip) for node in _walk(stmt.value)}

    def passed_by(self, owner: str | None) -> list[FuncCall]:
        """The calls on the way to a request of the function ``owner`` that aren't
        ``by_line``. One in a function that no line is known to call isn't among
        them: the calls of that function tell, or nobody, as before the analysis
        for a method."""
        prog, found = self.prog, []
        pending, seen = [owner], set()
        while pending:
            name = pending.pop()
            if name in seen or name not in prog.funcs or name in prog.overloaded:
                continue
            seen.add(name)
            for call in prog.calls[name]:
                caller = prog.owner.get(id(call))
                pending.append(caller)
                if id(call) not in self.by_line and (caller is None or (
                        caller in prog.funcs and caller not in prog.overloaded
                        and any(id(one) in self.by_line for one in prog.calls[caller]))):
                    found.append(call)
        return found


def _index_of(items: list, item) -> int:
    """The place of ``item`` itself in ``items``: another one can be equal to it."""
    return next(index for index, other in enumerate(items) if other is item)


def nodes_asked_for(line) -> set[int]:
    """The ids of the nodes of what the requests that ``line`` makes itself ask for."""
    return {id(node) for part in _walk(line) if _request_name(part)
            for node in _walk(_request_payload(part))}


def _asked_nodes(root, but=frozenset()) -> Iterator[int]:
    """The ids of the nodes of what the requests in ``root`` ask for, and of their
    turns on the chart, but for those of the requests ``but``."""
    for part in _walk(root):
        asked = _request_name(part) is not None
        key = request_key(part) if asked else chart_turn_of(part)
        if key is not None and key not in but:
            yield from map(id, _walk(_request_payload(part) if asked else part))


def _asked_around(way: list[tuple]) -> list[FuncCall]:
    """The requests whose expressions the bars of the request at the end of ``way`` work
    out, with its own one. ``way`` leads to it from its function, or from the statement of
    the script (``_lines_to``). They are the requests that the lines above it write out
    there, those in the condition of a block around it, whether the bar comes to that
    block or not, and all that its own line writes out, whatever the bars and the settings
    of each. All of this is recorded."""
    return [asked for block, stmt in way for line in block[:_index_of(block, stmt) + 1]
            for asked in _written_out(line)]


def _lines_giving(prog: ScriptIndex, above: list, value) -> list:
    """Those of the lines ``above`` that give a name of the function or the block which
    ``value`` reads, or which one of these lines does."""
    wanted, taken = {prog.refs[id(name)] for name in prog.scope_names(value)}, []
    for line in reversed(above) if wanted else ():
        if not wanted.isdisjoint(prog.declared(line) | _changed(prog, _walk(line))):
            taken.append(line)
            wanted.update(prog.refs[id(name)] for name in prog.scope_names(line))
    return taken


def _names_a_thing(prog: ScriptIndex, asked) -> bool:
    """Whether what a request asks for, itself or in a function that it calls, names a
    list or an object that lives outside of it."""
    around = {prog.refs.get(id(node)) for node in _walk(asked)}
    return any(
        isinstance(node, Identifier) and (name := prog.refs.get(id(node))) is not None
        and (name[0] == "global" or name in around) and not prog.is_plain(node)
        for node in _nodes_behind(prog, [asked]))


def _computes(value) -> bool:
    """Whether ``value`` can differ from bar to bar: a constant stays where it is."""
    return any(isinstance(node, (Identifier, FuncCall)) for node in _walk(value))


def _can_be_a_line(prog: ScriptIndex, payload, nested: bool) -> bool:
    if not _computes(payload) or prog.depends_on_scope(payload):
        return False
    # A recorded series and a currency's rate have no bars of their own: a line finds their value
    # by the time of its bar.
    if not nested and any(map(_request_name, _calls_in(prog, [payload]))):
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


def _nodes_behind(prog: ScriptIndex, roots: list, left_out=frozenset()) -> list:
    """The nodes of ``roots`` and of every function that they lead to, but none
    whose id is in ``left_out``."""
    nodes: list = []
    seen: set[str] = set()
    pending = list(roots)
    while pending:
        for node in _walk(pending.pop()):
            if id(node) in left_out:
                continue
            nodes.append(node)
            if id(node) in prog.call_ids and (name := prog.call_target(node)) not in seen:
                seen.add(name)
                pending.append(prog.funcs[name].body)
    return nodes


def _calls_in(prog: ScriptIndex, roots: list) -> list[FuncCall]:
    """The calls that ``roots`` make, themselves or in a function they call."""
    return [node for node in _nodes_behind(prog, roots) if isinstance(node, FuncCall)]


def _ahead(prog: ScriptIndex, region: list, leads: set[int],
           request: FuncCall) -> tuple[list, list, set[int]]:
    """What ``region`` can run before the last of the calls ``leads`` in it: the lines
    above that one in its block and in those around it, what the requests in the
    condition of such a block ask for, and the whole of a loop around it. Apart from
    these the lines in another arm of an ``if`` or a ``switch`` around it, and
    ``_written_below`` of that loop. What else the line of the call works out, or such a
    condition, is left out: no request sees it (recorded). The turns for the line of
    ``request`` itself stand in its row (``_Ways.shares``)."""
    def holds(part) -> bool:
        return any(id(node) in leads for node in _walk(part))

    def in_condition(stmt) -> list:
        """What the requests ask for that ``stmt`` makes outside of its blocks, itself or in
        a function."""
        in_blocks = {id(node) for part in _walk(stmt) for arm in _arms(part) for node in _walk(arm)}
        return [_request_payload(node) for node in _nodes_behind(prog, [stmt], in_blocks)
                if _request_name(node)]

    above: list = []
    in_arms: list = []
    below: set[int] = set()
    block = [stmt for stmt in region if not isinstance(stmt, (FuncDef, MethodDef))]
    while (stmt := next(filter(holds, reversed(block)), None)) is not None:
        before = block[:_index_of(block, stmt)]
        around = next((node for node in _walk(stmt) if any(map(holds, _arms(node)))), None)
        if around is None:
            in_row = _asked_in(stmt) if any(node is request for node in _walk(stmt)) else ()
            above += [part for part in before if chart_turn_of(part) not in in_row]
            break
        above += before
        if isinstance(around, (ForStmt, ForInStmt, WhileStmt)):
            above.append(around)
            below = _written_below(around, leads)
            break
        above += in_condition(stmt)
        block = [arm for arm in _arms(around) if holds(arm)][-1]
        in_arms += [part for arm in _arms(around) if arm is not block for part in arm]
    return above, in_arms, below


def _steps_in(prog: ScriptIndex, region: list, leads: set[int], request: FuncCall) -> tuple:
    """``_ahead`` for ``ScriptIndex.whole_way``, where a loop around the last of the calls
    ``leads`` is a step like any other: the lines of ``region`` above that call, in its block
    and in those around it, the loops among these, the lines in other arms, what a function
    asks for that the head of such a block calls, and ``_written_below`` of the loops. What a
    head asks for itself stands above the block, in the chart's line for it."""
    def holds(part) -> bool:
        return any(id(node) in leads for node in _walk(part))

    lines: list = []
    loops: list = []
    in_arms: list = []
    asked: list = []
    below: set[int] = set()
    block = [stmt for stmt in region if not isinstance(stmt, (FuncDef, MethodDef))]
    while (stmt := next(filter(holds, reversed(block)), None)) is not None:
        before = block[:_index_of(block, stmt)]
        around = next((node for node in _walk(stmt) if any(map(holds, _arms(node)))), None)
        if around is None:
            in_row = _asked_in(stmt) if any(node is request for node in _walk(stmt)) else ()
            lines += [part for part in before if chart_turn_of(part) not in in_row]
            break
        lines += before
        if isinstance(around, (ForStmt, ForInStmt, WhileStmt)):
            loops.append(around)
            below |= _written_below(around, leads)
        in_blocks = {id(node) for part in _walk(stmt) for arm in _arms(part) for node in _walk(arm)}
        written = {id(node) for node in _written_out(stmt)}
        for node in _nodes_behind(prog, [stmt], in_blocks):
            if chart_turn_of(node) is not None:
                asked.append(node)
            elif _request_name(node) and id(node) not in written:
                asked.append(_request_payload(node))
        block = [arm for arm in _arms(around) if holds(arm)][-1]
        in_arms += [part for arm in _arms(around) if arm is not block for part in arm]
    return lines, loops, in_arms, asked, below


def _is_requested(stmt) -> bool:
    """Whether ``stmt`` is a line that requests alone run."""
    return REQUESTED_LINE_ANNOTATION in (getattr(stmt, "annotations", None) or {})


def _written_below(loop, leads: set[int]) -> set[int]:
    """The ids of the assignments that give a variable another value in the body of ``loop``,
    in the lines below the last one of ``leads`` there, in its block and in those around it.
    In every pass a request has such a variable as the lines above the request leave it
    (recorded). Any other write counts, one in the line of the request itself too, or in
    another arm of an ``if`` or a ``switch`` around it, and so does all that is done to a
    list or an object."""
    last = next((node for node in reversed(list(_walk(loop.body))) if id(node) in leads), None)
    way = [] if last is None else _lines_to(loop.body, last)
    return {id(node) for block, stmt in way for node in _walk(block[_index_of(block, stmt) + 1:])
            if _writes_a_variable(node)}


def _writes_a_variable(node) -> bool:
    """Whether ``node`` itself gives a variable another value. A write into a field
    changes the object that the variable holds."""
    return isinstance(node, Assignment) and isinstance(node.target, Identifier)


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


def shared_by(prog: ScriptIndex, nodes) -> dict[tuple, set[tuple]]:
    """For each name that one of ``nodes`` gives a list or an object to, the names that
    know it already."""
    known: dict[tuple, set[tuple]] = {}
    for node in nodes:
        for names, given in _stores(prog, node):
            for name in names:
                known.setdefault(name, set()).update(_shared_names(prog, given))
    return known


def with_other_names(changed: set[tuple], known: dict[tuple, set[tuple]]) -> set[tuple]:
    """``changed``, with the other names of what these names hold (``shared_by``): what is
    put into the one is in the other, too."""
    changed, pending = set(changed), list(changed)
    while pending:
        more = known.get(pending.pop(), set()) - changed
        changed |= more
        pending += more
    return changed


def written_by(prog: ScriptIndex, line, left_out=frozenset()) -> set[tuple]:
    """The variables of the script that get another value in ``line``, but by the nodes whose
    ids are ``left_out``. A function can't do that."""
    return {name for node in _walk(line) if _writes_a_variable(node) and id(node) not in left_out
            and (name := prog.refs.get(id(node.target), ("",)))[0] == "global"}


def given_names(prog: ScriptIndex, line) -> set[tuple]:
    """The names that ``line`` declares, and those that it gives another value, also in a
    block of its own."""
    return prog.declared(line) | {
        prog.refs[id(node.target)] for node in _walk(line)
        if _writes_a_variable(node) and id(node.target) in prog.refs}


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
    return (any(name[0] == "global" or name in around for name in changed)
            or bool(_changed_names(prog, value)))


def _changed_names(prog: ScriptIndex, value, left_out=frozenset()) -> set[tuple]:
    """The names outside of ``value`` whose list or object holds something else
    once ``value`` is worked out, but for the nodes whose ids are ``left_out``.
    ``_changes_outside`` also counts a call that only reads such a thing or
    copies it, and a drawing: a turn on the chart costs nothing there. This one
    tells them apart."""
    nodes, entered, pending = [], set(), [value]
    while pending:
        for node in _walk(pending.pop()):
            if id(node) in left_out:
                continue
            nodes.append(node)
            for definition in _definitions(prog, node):
                if id(definition) not in entered:
                    entered.add(id(definition))
                    pending.append(definition.body)
    changed = {name for node in nodes for name in _shared_names(prog, _written_into(prog, node))}
    if not changed:
        return changed
    changed = with_other_names(changed, shared_by(prog, nodes))
    around = {prog.refs.get(id(node)) for node in _walk(value)}
    return {name for name in changed if name[0] == "global" or name in around}


def _definitions(prog: ScriptIndex, call) -> list:
    """The functions and methods of the script that ``call`` can mean, any that
    can take its receiver where the analysis hasn't told them apart yet."""
    from .function_overloads import _fits

    if not isinstance(call, FuncCall):
        return []
    if id(call) in prog.call_ids and prog.call_target(call) not in prog.overloaded:
        return [prog.funcs[prog.call_target(call)]]
    named = prog.named.get(_callee_name(call), ())
    dotted = isinstance(call.callee, MemberAccess)
    if not named or dotted and ValueBindings.namespace_name(call.callee.object) is not None:
        return []
    receiver = prog.type_of(call.callee.object if dotted else next(iter(call.args), None))
    return [stmt for stmt in named if not dotted and isinstance(stmt, FuncDef)
            or isinstance(stmt, MethodDef) and _fits(receiver, compact_type(stmt.type_name))]


def _written_into(prog: ScriptIndex, node):
    """What ``node`` itself writes into: the object of a field, or the list that
    a built-in call changes. None where it writes into neither."""
    from .codegen.requested_run import _CHANGING_METHODS

    if isinstance(node, Assignment):
        return getattr(node.target, "object", None)
    if (not isinstance(node, FuncCall) or not isinstance(node.callee, MemberAccess)
            or node.callee.member not in _CHANGING_METHODS or _definitions(prog, node)):
        return None
    space = ValueBindings.namespace_name(node.callee.object)
    if space is None:
        return node.callee.object
    if space not in ("array", "map", "matrix"):
        return None
    return node.args[0] if node.args else node.kwargs.get("id", node.kwargs.get("id1"))


def _stores(prog: ScriptIndex, node) -> list[tuple]:
    """``(names, value)`` for each place where ``node`` puts a value: what the
    value knows, the names know from then on."""
    from .function_overloads import _bind

    if isinstance(node, (VarDecl, TupleAssign)):
        return [(prog.declared(node), node.value)]
    if isinstance(node, ForInStmt):
        return [(prog.declared(node), node.iterable)]
    if isinstance(node, Assignment):
        return [(_shared_names(prog, node.target), node.value)]
    if not isinstance(node, FuncCall):
        return []
    into = _shared_names(prog, _written_into(prog, node))
    stores = [(into, value) for value in (*node.args, *node.kwargs.values()) if into]
    for definition in _definitions(prog, node):
        key = prog.definition_key(definition)
        owner = key if key in prog.funcs else definition.name
        stores += [({("param", owner, definition.params[index])}, value)
                   for index, value in (_bind(definition, node) or {}).items()]
    return stores


def _shared_names(prog: ScriptIndex, value) -> set[tuple]:
    """The names that know the list or the object that ``value`` is, or one that
    it holds. Nobody can change a plain value, and a drawing is no part of it."""
    names: set[tuple | None] = set()
    seen: set[int] = set()
    pending = [value]
    while pending:
        for node in _results(pending.pop()):
            if id(node) in seen or prog.is_plain(node) or prog.type_of(node) in DRAWN_TYPES:
                continue
            seen.add(id(node))
            if isinstance(node, Identifier):
                names.add(prog.refs.get(id(node)))
            elif isinstance(node, (MemberAccess, Subscript)):
                pending.append(node.object)
            elif isinstance(node, (VarDecl, TupleAssign)):
                pending.append(node.value)
            elif isinstance(node, TupleLiteral):
                pending += node.elements
            elif definitions := _definitions(prog, node):
                pending += [definition.body for definition in definitions]
            elif (isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
                    and not _request_name(node) and not _makes_apart(prog, node)):
                pending += [node.callee.object, *node.args, *node.kwargs.values()]
    return names - {None}


def _makes_apart(prog: ScriptIndex, call: FuncCall) -> bool:
    """Whether what the built-in ``call`` gives is new and shares nothing with
    what it is made from. ``slice`` cuts a window out of a list, ``concat`` gives
    the first list, and ``get`` an object as it stands in there."""
    method = call.callee.member
    new = method in ("copy", "new") or element_type(prog.type_of(call)) is not None
    return new and method not in ("slice", "concat") and prog.holds_plain(call)


def _is_made_on_each_bar(prog: ScriptIndex, name: tuple, stores: list[tuple]) -> bool:
    """Whether the script makes the list or the object of ``name`` anew on each
    bar: neither the name nor one behind it keeps its value from the bar before.
    ``stores`` are the ``_stores`` of the whole script."""
    seen, pending = {name}, [name]
    while pending:
        name = pending.pop()
        declared = prog.decls.get(name)
        if declared is not None and (declared.is_var or declared.is_varip):
            return False
        for names, value in stores:
            if name in names:
                behind = _shared_names(prog, value) - seen
                seen |= behind
                pending += behind
    return True


def _lines_for(prog: ScriptIndex, payload, fresh, loc,
               mark: str | None = REQUESTED_LINE_ANNOTATION) -> tuple[list, object]:
    """The lines that work ``payload`` out, and what the request asks for now.
    A constant part of a tuple stays in the request as it is written. ``mark`` is
    the annotation of the lines."""
    lines = []

    def named(value):
        name, at = fresh(), value.loc or loc
        lines.append(VarDecl(name=name, value=value, loc=at, annotations=mark and {mark: True}))
        return Identifier(name=name, loc=at)

    if isinstance(payload, TupleLiteral):
        parts = [named(part) if _computes(part) else part for part in payload.elements]
        return lines, replace(payload, elements=parts,
                              annotations=dict(payload.annotations or {}) or None)
    size = _tuple_size(prog, payload, through_requests=True)
    if not size:
        asked = named(payload)
        return lines, asked
    at, notes = payload.loc or loc, payload.annotations or {}
    # The call of a made function knows the tuple that the script wrote.
    written = notes.get(WRITTEN_PAYLOAD_ANNOTATION)
    parts = written.elements if isinstance(written, TupleLiteral) else [payload] * size
    parts = [Identifier(name=fresh(), loc=at) if _computes(part) else part for part in parts]
    names = [part.name if isinstance(part, Identifier) else "_" for part in parts]
    lines.append(TupleAssign(names=names, value=payload, loc=at, annotations=mark and {mark: True}))
    own = notes.get(OBJECT_PARTS_ANNOTATION)
    kept = None if own is None else {OBJECT_PARTS_ANNOTATION: own}
    return lines, TupleLiteral(elements=parts, loc=at, annotations=kept)


def _tuple_size(prog: ScriptIndex, value, *, through_requests: bool = False) -> int:
    """How many parts ``value`` has, 0 for a value that is no tuple. With
    ``through_requests`` a request has those of its expression."""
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
        elif through_requests and _request_name(value):
            pending.append(_request_payload(value))
        elif (isinstance(value, FuncCall) and isinstance(value.callee, MemberAccess)
              and ValueBindings.namespace_name(value.callee.object) == "ta"):
            if value.callee.member == "vwap":
                # With a width it gives its two bands too.
                return 3 if len(value.args) > 2 or "stdev_mult" in value.kwargs else 0
            return TA_TUPLE_ELEMENT_COUNTS.get(value.callee.member, 0)
        pending.extend(body[-1] for body in bodies if body)
    return 0
