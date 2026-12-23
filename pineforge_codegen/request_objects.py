"""Objects of the script's own types that a request gives.

``request.security(symbol, "60", R.new(ta.highest(high, 20), low))`` gives one
object for each requested bar: its fields are worked out on the requested
bars, and the chart reads them. ``lower_requested_objects`` turns it into a
request of the fields and makes the object on the chart::

    [hi__pfreq1, lo__pfreq2, given__pfreq3] =
         request.security(symbol, "60", [ta.highest(high, 20), low, true])
    given__pfreq3 ? R.new(hi__pfreq1, lo__pfreq2) : R.new(na, na)

The declaration stands before the statement that holds the request, and the
selection in the request's place. The last part tells whether a value has
come: the fields of an object that has come can be ``na`` too.

Until then the object is ``na`` and its fields read ``na``, as the parts of a
tuple do. Any other ``na`` object stops the run at such a read, so the second
constructor is marked (``NOT_GIVEN_ANNOTATION``): the emitter makes that
object ``na`` and keeps its fields readable (``codegen/base.py``).

The payload is the constructor itself. A field takes a plain value (``int``,
``float``, ``bool``, ``string`` or ``color``), a literal, or an object made
the same way; a field left out takes its default, on the requested bars too.
A literal is the same on every bar and stays in the constructor. A request
with any other payload, or in a function nothing calls, stays as it is.
"""

from __future__ import annotations

import copy
from itertools import count

from .analyzer.value_bindings import ValueBindings
from .ast_nodes import (
    ASTNode, BoolLiteral, FuncCall, FuncDef, Identifier, MemberAccess, MethodDef,
    NaLiteral, Program, Ternary, TupleAssign, TupleLiteral, TypeDecl,
)
from .block_locals import _names
from .security_contexts import (
    OBJECT_PARTS_ANNOTATION, ScriptIndex, _LITERALS, _reached, _request_name,
    _request_payload, _walk, replace_nodes,
)

# On the constructor that stands for the object of a request that has given
# none yet.
NOT_GIVEN_ANNOTATION = "pf_object_not_given"

_PLAIN_FIELDS = frozenset({"int", "float", "bool", "string", "color"})
_BODIES = ("body", "else_body", "default_body")


def lower_requested_objects(program: Program) -> None:
    """Rewrite each ``request.security`` of an object (module docstring)."""
    types = {stmt.name: stmt.fields for stmt in program.body if isinstance(stmt, TypeDecl)}
    found = [(body, stmt, request) for body, stmt, request in _requests(program.body)
             if _request_name(request) == "security"
             and _built_type(_request_payload(request), types)] if types else []
    if not found:
        return
    taken, numbers = _names(program), count(1)

    def fresh(name: str) -> str:
        new = f"{name}__pfreq{next(numbers)}"
        while new in taken:
            new = f"{name}__pfreq{next(numbers)}"
        taken.add(new)
        return new

    runs = _running(program)
    objects: dict[int, ASTNode] = {}
    declarations = []
    for body, stmt, request in found:
        if not runs(request):
            continue
        payload, loc = _request_payload(request), request.loc
        parts = _Parts(types, fresh)
        made = parts.objects(payload)
        if made is None:
            continue
        given = fresh("given")
        replace_nodes(request, {id(payload): TupleLiteral(
            elements=[*parts.values, BoolLiteral(value=True, loc=payload.loc)],
            loc=payload.loc, annotations={OBJECT_PARTS_ANNOTATION: True})})
        objects[id(request)] = Ternary(
            condition=Identifier(name=given, loc=loc),
            true_val=made[0], false_val=made[1], loc=loc)
        declarations.append((body, stmt, TupleAssign(
            names=[*parts.names, given], value=request, loc=loc)))
    if not objects:
        return
    replace_nodes(program, objects)
    for body, stmt, declaration in declarations:
        body.insert(next(at for at, item in enumerate(body) if item is stmt), declaration)
    for stmt in program.body:
        if isinstance(stmt, (FuncDef, MethodDef)) and len(stmt.body) > 1:
            stmt.is_single_expr = False


class _Parts:
    """The parts one request hands over, and the objects made from them."""

    def __init__(self, types: dict, fresh) -> None:
        self._types = types
        self._fresh = fresh
        self.names: list[str] = []
        self.values: list = []

    def objects(self, call: FuncCall) -> tuple[FuncCall, FuncCall] | None:
        """The object ``call`` makes, built from the parts, and the one that
        stands for it before the first value. None when a field takes a value
        that is neither plain, nor a literal, nor such an object."""
        fields = self._types[call.callee.object.name]
        written = dict(zip((field.name for field in fields), call.args))
        written.update(call.kwargs)
        if (len(call.args) > len(fields)
                or written.keys() - {field.name for field in fields}):
            return None
        given: dict[str, ASTNode] = {}
        missing: dict[str, ASTNode] = {}
        for field in fields:
            value = written.get(field.name)
            if value is None:
                value = copy.deepcopy(field.default)
            plain = field.type_name in _PLAIN_FIELDS
            if _built_type(value, self._types):
                inner = self.objects(value)
                if inner is None:
                    return None
                given[field.name], missing[field.name] = inner
                continue
            if value is None and plain:
                value = _nothing(field, call.loc)
            if value is None:
                continue
            if not isinstance(value, _LITERALS):
                if not plain:
                    return None
                self.names.append(self._fresh(field.name))
                self.values.append(value)
                value = Identifier(name=self.names[-1], loc=value.loc)
            given[field.name] = value
            missing[field.name] = _nothing(field, call.loc)
        return (FuncCall(callee=call.callee, kwargs=given, loc=call.loc),
                FuncCall(callee=copy.deepcopy(call.callee), kwargs=missing, loc=call.loc,
                         annotations={NOT_GIVEN_ANNOTATION: True}))


def _nothing(field, loc) -> ASTNode:
    """What a field without a value reads: a bool is never ``na``."""
    return BoolLiteral(value=False, loc=loc) if field.type_name == "bool" else NaLiteral(loc=loc)


def _built_type(value, types: dict) -> str | None:
    """The type of the script whose constructor ``value`` calls."""
    callee = value.callee if isinstance(value, FuncCall) else None
    if not isinstance(callee, MemberAccess) or callee.member != "new":
        return None
    name = ValueBindings.namespace_name(callee.object)
    return name if name in types else None


def _requests(body: list):
    """``(statements, statement, request)`` for every request under ``body``,
    with the innermost statement that holds it. A request in the arguments of
    another one is part of that one."""
    for stmt in body:
        yield from _held(stmt, body, stmt)


def _held(value, body: list, stmt):
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from _held(item, body, stmt)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _held(item, body, stmt)
    elif isinstance(value, ASTNode):
        if _request_name(value) is not None:
            yield body, stmt, value
            return
        for key, item in vars(value).items():
            if key in _BODIES:
                yield from _requests(item)
            elif key == "cases":
                for case, arm in item:
                    yield from _held(case, body, stmt)
                    yield from _requests(arm)
            elif key not in ("loc", "annotations"):
                yield from _held(item, body, stmt)


def _running(program: Program):
    """Whether the script can reach a request. Which method a call means is
    known only after the analysis, so every method of a called name counts."""
    index = ScriptIndex(program)
    reached = _reached(index)
    called = {node.callee.member if isinstance(node.callee, MemberAccess)
              else getattr(node.callee, "name", None)
              for node in _walk(program.body) if isinstance(node, FuncCall)}

    def runs(request: FuncCall) -> bool:
        owner = index.owner.get(id(request))
        if owner is None or owner in reached:
            return True
        return owner not in index.funcs and owner.removeprefix("method ") in called

    return runs
