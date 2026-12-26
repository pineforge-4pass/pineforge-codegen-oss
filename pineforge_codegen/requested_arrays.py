"""Whether ``request.security`` has given its array yet.

On TradingView an array out of a request is ``na`` where the request has no value: ahead of
the first one, and with ``gaps_on`` on each bar without a new one (recorded). So a script asks
for that before it reads the array. The C++ holds an empty array there, and an array that is
there is never ``na``. ``tell_missing_arrays`` asks the request a second time, for ``true``::

    levels = request.security(syminfo.tickerid, "60", array.from(high, low))
    if not na(levels)

becomes::

    pf_part1 = request.security(syminfo.tickerid, "60", array.from(high, low))
    bool pf_given1 = request.security(syminfo.tickerid, "60", true)
    levels = pf_given1 ? pf_part1 : na
    if not na(levels)

The second request is false until there is a value, as any ``bool`` out of a request is. The
first one stays as the script wrote it, and all else is what the C++ does for any variable that
is an array or ``na``. Only that one ``na`` is marked (``ARRAY_NOT_GIVEN_ANNOTATION``): it
reads as an empty array and stops no run (``codegen/collection_history.py``). The chart begins
at its first bar here, so its first bars can be without a value that TradingView's chart has.

This is done for the arrays that a ``na()`` of the script asks for, by their own names or
through others, a function, a parameter, a tuple, a field, or a bar before. Every other request
keeps its C++. A method that asks isn't followed: nothing tells yet which one a call means.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

from .ast_nodes import (
    BoolLiteral, FuncCall, FuncDef, Identifier, MemberAccess, MethodDef, NaLiteral, Program,
    Ternary, TupleAssign, TupleLiteral, VarDecl,
)
from .request_objects import _declare_objects, _requests
from .requested_lines import _changed_names, _index_of, _tuple_size, names_after
from .security_contexts import (
    ScriptIndex, _request_name, _request_payload, _walk, replace_nodes, taken_names,
)

# On the ``na`` that stands for an array which a request has not given yet.
ARRAY_NOT_GIVEN_ANNOTATION = "pf_array_not_given"


def tell_missing_arrays(program: Program) -> None:
    """Let each requested array that the script asks ``na()`` of be ``na`` where the request
    has no value (module docstring)."""
    if not any(_request_name(node) == "security" for node in _walk(program)):
        return
    index = ScriptIndex(program)
    arrays = {id(request): places for _body, _stmt, request in _requests(program.body)
              if _request_name(request) == "security"
              and any(places := _places_of_arrays(index, _request_payload(request)))}
    asked = _asked_for_na(index) if arrays else set()
    taken = taken_names(index)
    new_part, new_given = names_after("pf_part", taken), names_after("pf_given", taken)
    changed = False
    for body, stmt, request in list(_requests(program.body)):
        waits = [is_array and (id(request), at) in asked
                 for at, is_array in enumerate(arrays.get(id(request), ()))]
        again = _asked_again(index, request) if any(waits) else None
        if again is None:
            continue
        loc, given, size = request.loc, new_given(), _tuple_size(index, _request_payload(request))
        # The names that the script declares for the parts of a tuple. A declaration that is the
        # value of a function or a block has none that anything reads.
        names = (stmt.names if isinstance(stmt, TupleAssign) and stmt.value is request
                 and not (stmt is body[-1] and body is not program.body) else [None] * len(waits))
        if len(names) != len(waits):
            continue
        parts = [new_part() if name is None or wait else name for name, wait in zip(names, waits)]
        shown = [_given_or_na(given, part, loc) if wait else Identifier(name=part, loc=loc)
                 for part, wait in zip(parts, waits)]
        asks = VarDecl(name=given, value=again, type_hint="bool", loc=loc)
        changed = True
        if names[0] is not None:
            _declare_objects(index, body, stmt, [wait or None for wait in waits], shown,
                             SimpleNamespace(names=parts, keeping=[asks]))
            continue
        replace_nodes(stmt, {
            id(request): TupleLiteral(elements=shown, loc=loc) if size else shown[0]})
        place = _index_of(body, stmt)
        body[place:place] = [
            TupleAssign(names=parts, value=request, loc=loc) if size
            else VarDecl(name=parts[0], value=request, loc=loc), asks]
    for stmt in program.body if changed else ():
        if isinstance(stmt, (FuncDef, MethodDef)) and len(stmt.body) > 1:
            stmt.is_single_expr = False


def _given_or_na(given: str, part: str, loc) -> Ternary:
    return Ternary(
        condition=Identifier(name=given, loc=loc), true_val=Identifier(name=part, loc=loc),
        false_val=NaLiteral(loc=loc, annotations={ARRAY_NOT_GIVEN_ANNOTATION: True}), loc=loc)


def _places_of_arrays(index: ScriptIndex, payload) -> list[bool]:
    """Whether each part of what a request asks for is an array; one part for a value by
    itself."""
    size = _tuple_size(index, payload)
    if not size:
        return [_is_array(index, payload)]
    tuples = [value for value in index.taken_values(payload) if isinstance(value, TupleLiteral)]
    return [any(_is_array(index, value.elements[at]) for value in tuples) for at in range(size)]


def _is_array(index: ScriptIndex, value) -> bool:
    return any((index.type_of(each) or "").startswith("array<") or _makes_array(each)
               for each in (value, *index.taken_values(value)))


def _makes_array(value) -> bool:
    """Whether ``value`` is ``array.from(...)`` or a constructor of an array. The type of a
    price in it isn't known yet."""
    callee = value.callee if isinstance(value, FuncCall) else None
    return (isinstance(callee, MemberAccess) and isinstance(callee.object, Identifier)
            and callee.object.name == "array"
            and (callee.member == "from" or callee.member.startswith("new")))


def _asked_for_na(index: ScriptIndex) -> set[tuple]:
    """The requests that a ``na()`` of the script can ask for, by their ids, each with the
    place of the part of a tuple that it is, 0 for a value by itself."""
    parts = {binding: (stmt.value, at) for stmt in _walk(index.program)
             if isinstance(stmt, TupleAssign) for at, name in enumerate(stmt.names)
             if (binding := index.decl_binding.get((id(stmt), name))) is not None}
    values = [value for call in _walk(index.program)
              if isinstance(call, FuncCall) and isinstance(call.callee, Identifier)
              and call.callee.name == "na" and id(call) not in index.call_ids
              for value in (*call.args, *call.kwargs.values())]
    asked, tuples, pending = set(), set(), [(values, 0)]
    for nodes, place in pending:  # grows on the way
        for value, taken in index._way(nodes, True):
            if taken is not None:
                continue
            if _request_name(value) is not None:
                asked.add((id(value), place))
            elif isinstance(value, Identifier) and (
                    part := parts.pop(index.refs.get(id(value)), None)) is not None:
                pending.append(([part[0]], part[1]))
            elif isinstance(value, TupleLiteral) and (id(value), place) not in tuples:
                tuples.add((id(value), place))
                pending.append((value.elements[place:place + 1], 0))
    return asked


def _asked_again(index: ScriptIndex, request: FuncCall) -> FuncCall | None:
    """``request`` for ``true`` instead of its expression. None where working out its other
    arguments a second time would change a list or an object of the script."""
    payload = _request_payload(request)
    others = [value for value in (*request.args, *request.kwargs.values()) if value is not payload]
    if _changed_names(index, others):
        return None
    again = copy.deepcopy(request)
    replace_nodes(again, {
        id(_request_payload(again)): BoolLiteral(value=True, loc=payload.loc)})
    # Requests are told apart by their places in the script.
    again.loc = others[0].loc or request.loc
    return again
