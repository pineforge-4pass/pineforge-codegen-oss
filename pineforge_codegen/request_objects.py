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

Until then the object is ``na`` and its fields read ``na``, an array empty, as the
parts of a tuple do. Any other ``na`` object stops the run at such a read, so the second
constructor is marked (``NOT_GIVEN_ANNOTATION``): the emitter makes that
object ``na`` and keeps its fields readable (``codegen/base.py``).

Here the payload is the constructor itself. A field takes a plain value
(``int``, ``float``, ``bool``, ``string`` or ``color``), a ``chart.point``, an
array, a matrix or a map of these, a member of an enum, a literal, or an object made
the same way; a field left out takes its default, on the requested bars too. A
literal is the same on every bar and stays in the constructor.

Any other expression that gives an object, such as a variable, a function or a
choice, is worked out by lines of the script on the requested bars
(``requested_lines``). The object stays there, and a function made for the
request reads its fields::

    R__pfreq5(R held__pfreq1) => [na(held__pfreq1) ? na : held__pfreq1.hi,
         na(held__pfreq1) ? na : held__pfreq1.lo, not na(held__pfreq1)]
    [hi__pfreq2, lo__pfreq3, given__pfreq4] =
         request.security(symbol, "60", R__pfreq5(expression))

So an object that is ``na`` there is ``na`` on the chart, and so is one that a
field of it holds. A request that can't have such lines, one in a function that
nothing calls, and one of a type with another kind of field stays as it is. If a
line reaches it, the script is refused (``settle_requested_objects``).

In a tuple the parts of each object stand in its place::

    [r, c] = request.security(symbol, "60", [R.new(high, low), close])

gives::

    [hi__pfreq1, lo__pfreq2, given__pfreq3, c] =
         request.security(symbol, "60", [high, low, true, close])
    r = given__pfreq3 ? R.new(hi__pfreq1, lo__pfreq2) : R.new(na, na)

A tuple that a function of the script gives is taken apart by the function that
is made for the request.

``request.security_lower_tf`` gives a list for each part, and a function made
for the request puts the list of the objects together::

    R__pfreq11(hi__pfreq4, lo__pfreq5, given__pfreq6) =>
        list__pfreq10 = array.new<R>()
        for [at__pfreq7, there__pfreq8] in given__pfreq6
            R one__pfreq9 = there__pfreq8 ? R.new(hi__pfreq4.get(at__pfreq7),
                 lo__pfreq5.get(at__pfreq7)) : na
            list__pfreq10.push(one__pfreq9)
        list__pfreq10
"""

from __future__ import annotations

import copy
from itertools import count

from .analyzer.value_bindings import ValueBindings
from .ast_nodes import (
    ASTNode, BoolLiteral, EnumDecl, ExprStmt, ForInStmt, FuncCall, FuncDef, Identifier,
    MemberAccess, MethodDef, NaLiteral, Program, Ternary, TupleAssign, TupleLiteral, TypeDecl,
    UnaryOp, VarDecl,
)
from .block_locals import _names
from .requested_lines import _tuple_size
from .security_contexts import (
    NEEDS_LINES_ANNOTATION, OBJECT_PARTS_ANNOTATION, PayloadNames, ScriptIndex, _LITERALS,
    _reached, _request_name, _request_payload, _walk, replace_nodes, request_argument, request_key,
)
from .written_types import compact_type, element_type

# On the constructor that stands for the object of a request that has given
# none yet.
NOT_GIVEN_ANNOTATION = "pf_object_not_given"

_PLAIN_FIELDS = frozenset({"int", "float", "bool", "string", "color"})
_POINT = "chart.point"
# What a parameter of a function made here is declared as, or the elements of a
# list. A number has its type from the call: a quotient of whole numbers keeps its
# fraction, and a list of times is wider than one of other whole numbers.
_HINTS = {kind: kind for kind in ("bool", "string", "color")}
# Types in types can have any number of fields. One with more stays as it is.
_MOST_FIELDS = 1000
_BODIES = ("body", "else_body", "default_body")


def lower_requested_objects(program: Program, payloads: PayloadNames) -> None:
    """Rewrite each request of an object (module docstring). One that needs lines
    of its own waits for the translation that gives it some (``payloads.runs``),
    and asks for that translation (``payloads.hiding``)."""
    types = {stmt.name: stmt.fields for stmt in program.body if isinstance(stmt, TypeDecl)}
    found = list(_requests(program.body)) if types else []
    if not found:
        return
    taken, numbers = _names(program), count(1)

    def fresh(name: str) -> str:
        new = f"{name}__pfreq{next(numbers)}"
        while new in taken:
            new = f"{name}__pfreq{next(numbers)}"
        taken.add(new)
        return new

    enums = {stmt.name for stmt in program.body if isinstance(stmt, EnumDecl)}
    index = ScriptIndex(program)
    reached = _reached(index)
    # The functions made here, each with the statement that it stands behind.
    functions: list[tuple] = []
    changed = False
    for body, stmt, request in found:
        if (owner := index.owner.get(id(request))) is not None and owner not in reached:
            continue
        listed = _request_name(request) == "security_lower_tf"
        if listed and _can_be_no_list(request):
            continue
        payload = _request_payload(request)
        size = _tuple_size(index, payload)
        kinds = ([index.part_type_of(payload, at) for at in range(size)] if size
                 else [_built_type(payload, types) or index.type_of(payload)])
        kinds = [kind if kind in types else None for kind in kinds]
        # The names that the script declares for the parts of a tuple.
        names = stmt.names if isinstance(stmt, TupleAssign) and stmt.value is request else None
        if not any(kinds) or names is not None and len(names) != len(kinds):
            continue
        if stmt is body[-1] and body is not program.body:
            names = None  # The value of a function or a block is this declaration's.
        parts = _Parts(types, enums, fresh, names, request.loc, listed)
        values = payload.elements if isinstance(payload, TupleLiteral) else [payload]
        shown = parts.take(values, kinds, made=True) if len(values) == len(kinds) else None
        # A function stands behind the types that it names.
        behind = next(item for item in reversed(program.body)
                      if isinstance(item, TypeDecl) and item.name in kinds)
        if shown is not None:
            asked = TupleLiteral(elements=parts.values, loc=payload.loc)
        else:
            parts = _Parts(types, enums, fresh, names, request.loc, listed)
            held, params, given, lines = _held(index, payload, kinds, fresh)
            shown = parts.take(held, kinds, made=False)
            if shown is None:
                continue
            if request_key(request) not in payloads.runs:
                payloads.hiding.add(request_key(request))
                continue
            reader = FuncDef(
                name=fresh(next(filter(None, kinds))), params=[name for name, _hint in params],
                body=[*lines, ExprStmt(expr=TupleLiteral(elements=parts.values, loc=payload.loc),
                                       loc=payload.loc)],
                is_single_expr=not lines, loc=payload.loc,
                annotations={"param_type_hints": [hint for _name, hint in params],
                             "param_defaults": [None] * len(params)})
            # A function of the script that gives the tuple stands below its types.
            functions.append((
                index.funcs[index.call_target(payload)] if lines else behind, reader))
            asked = FuncCall(callee=Identifier(name=reader.name, loc=payload.loc), args=given,
                             loc=payload.loc)
            request.annotations = {**(request.annotations or {}), NEEDS_LINES_ANNOTATION: True}
        asked.annotations = {OBJECT_PARTS_ANNOTATION: frozenset(parts.own)}
        replace_nodes(request, {id(payload): asked})
        functions += ((behind, function) for function in parts.functions)
        changed = True
        if names is not None:
            _declare_objects(index, body, stmt, kinds, shown, parts.names)
            continue
        replace_nodes(stmt, {id(request): TupleLiteral(elements=shown, loc=request.loc)
                             if size else shown[0]})
        body.insert(_place(body, stmt), TupleAssign(
            names=parts.names, value=request, loc=request.loc))
    if not changed:
        return
    for stmt in program.body:
        if isinstance(stmt, (FuncDef, MethodDef)) and len(stmt.body) > 1:
            stmt.is_single_expr = False
    for stmt, function in functions:
        program.body.insert(_place(program.body, stmt) + 1, function)


def _place(body: list, stmt) -> int:
    return next(at for at, item in enumerate(body) if item is stmt)


def _can_be_no_list(request: FuncCall) -> bool:
    """Whether a request of finer bars gives ``na`` instead of its lists where
    its timeframe is too large. The lists of a tuple don't tell that."""
    ignores = request_argument(request, "ignore_invalid_timeframe")
    return ignores is not None and not (isinstance(ignores, BoolLiteral) and not ignores.value)


def _declare_objects(index: ScriptIndex, body: list, stmt: TupleAssign, kinds: list,
                     shown: list, names: list) -> None:
    """Let the declaration ``stmt`` take the parts of its request, ``names``. A
    line of its own behind it declares each object, ``shown``."""
    objects = [VarDecl(name=name, value=value, loc=stmt.loc)
               for name, kind, value in zip(stmt.names, kinds, shown)
               if kind is not None and name != "_"]
    declared = {index.decl_binding[id(stmt), made.name]: made for made in objects}
    for read in _walk(index.program):
        if isinstance(read, Identifier) and (made := declared.get(index.refs.get(id(read)))):
            ValueBindings.follow_declaration(read, id(made), made.name)
    stmt.names = names
    place = _place(body, stmt) + 1
    body[place:place] = objects


def _held(index: ScriptIndex, payload, kinds: list, fresh) -> tuple[list, list, list, list]:
    """What the function made for a request of ``payload`` begins with: what it
    knows each value by, its parameters with their types, what these are given,
    and a line that calls the function of the script that gives the tuple."""
    loc = payload.loc
    values = payload.elements if isinstance(payload, TupleLiteral) else [payload]
    if len(values) == len(kinds):
        held = [value if isinstance(value, _LITERALS)
                else Identifier(name=fresh("held"), loc=value.loc) for value in values]
        params = [(name.name, kind or _HINTS.get(index.type_of(value)))
                  for name, kind, value in zip(held, kinds, values) if name is not value]
        return held, params, [value for name, value in zip(held, values) if name is not value], []
    # The arguments are worked out in the order of the function's parameters.
    order = {name: at for at, name in enumerate(index.funcs[index.call_target(payload)].params)}
    named = dict(sorted(payload.kwargs.items(), key=lambda item: order.get(item[0], len(order))))
    given = [*payload.args, *named.values()]
    params = [fresh("held") for _value in given]
    reads = [Identifier(name=name, loc=loc) for name in params]
    call = FuncCall(callee=copy.deepcopy(payload.callee), args=reads[:len(payload.args)],
                    kwargs=dict(zip(named, reads[len(payload.args):])), loc=loc)
    held = [Identifier(name=fresh("held"), loc=loc) for _kind in kinds]
    return (held, [(name, None) for name in params], given,
            [TupleAssign(names=[name.name for name in held], value=call, loc=loc)])


class _Parts:
    """The parts one request hands over, and the objects made from them."""

    def __init__(self, types: dict, enums: set, fresh, names: list | None, loc,
                 listed: bool) -> None:
        self._types = types
        self._enums = enums
        self._fresh = fresh
        self._declared = names
        self._loc = loc
        # Whether the request gives a list for each part.
        self._listed = listed
        self.names: list[str] = []
        self.values: list = []
        # The places of those that are a part of an object, with their types.
        self.own: dict[int, str] = {}
        # The functions that make lists of objects.
        self.functions: list[FuncDef] = []

    def take(self, values: list, kinds: list, *, made: bool) -> list | None:
        """What the chart has for each of ``values``: a part, or the object made
        from its parts, where ``kinds`` names its type. ``made``: each object is
        the constructor itself, else a name on the requested bars. None when
        one of them can't be taken apart."""
        shown = []
        for at, (value, kind) in enumerate(zip(values, kinds)):
            if kind is None:
                name = self._declared[at] if self._declared else self._fresh("part")
                shown.append(self._part(name, value))
                continue
            first = len(self.values)
            found = (self.objects(value) if made and _built_type(value, self._types)
                     else None if made else self.read((kind,), (value,)))
            if found is None:
                return None
            there = BoolLiteral(value=True, loc=value.loc) if made else _is_there(value)
            given = self._part(self._fresh("given"), there, "bool")
            shown.append(
                self._list_of(kind, found[0], range(first, len(self.values))) if self._listed
                else Ternary(condition=given, true_val=found[0], false_val=found[1],
                             loc=self._loc))
        return shown

    def _part(self, name: str, value, kind: str | None = None) -> Identifier:
        """The chart's read of the part ``value``, known as ``name`` there. A
        part of an object has the type ``kind``."""
        if kind is not None:
            self.own[len(self.values)] = kind
        self.names.append(name)
        self.values.append(value)
        return Identifier(name=name, loc=value.loc)

    def _list_of(self, kind: str, made: FuncCall, places: range) -> FuncCall:
        """The list of the objects ``made`` of the finer bars, put together from
        the lists of their parts at ``places``. The last of these tells for each
        bar whether it has an object."""
        loc, names = self._loc, [self.names[place] for place in places]
        lists = {name: self._fresh(name.rpartition("__pfreq")[0]) for name in names}
        at, there, one, all_of_them = map(self._fresh, ("at", "there", "one", "list"))

        def read(name: str) -> Identifier:
            return Identifier(name=name, loc=loc)

        def call(owner: str, method: str, *args, notes=None) -> FuncCall:
            return FuncCall(callee=MemberAccess(
                object=read(owner), member=method, loc=loc, annotations=notes),
                args=list(args), loc=loc)

        item = VarDecl(name=one, type_hint=kind, loc=loc, value=Ternary(
            condition=read(there), true_val=made, false_val=NaLiteral(loc=loc), loc=loc))
        replace_nodes(item, {
            id(part): call(lists[part.name], "get", read(at)) for part in _walk(made)
            if isinstance(part, Identifier) and part.name in lists})
        hints = [_HINTS.get(self.own[place]) for place in places]
        self.functions.append(FuncDef(
            name=self._fresh(kind), params=list(lists.values()), loc=loc,
            body=[
                VarDecl(name=all_of_them, loc=loc, value=call(
                    "array", "new", notes={"template_args": [kind]})),
                ForInStmt(vars=[at, there], iterable=read(lists[names[-1]]), loc=loc, body=[
                    item, ExprStmt(expr=call(all_of_them, "push", read(one)), loc=loc)]),
                ExprStmt(expr=read(all_of_them), loc=loc)],
            annotations={
                "param_type_hints": [hint and f"array<{hint}>" for hint in hints],
                "param_defaults": [None] * len(hints)}))
        return FuncCall(callee=read(self.functions[-1].name), args=[read(name) for name in names],
                        loc=loc)

    def objects(self, call: FuncCall) -> tuple[FuncCall, FuncCall] | None:
        """The object ``call`` makes, built from the parts, and the one that
        stands for it before the first value. None when a field takes a value
        that is neither a part of its own, nor a literal, nor such an object."""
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
            if _built_type(value, self._types):
                inner = self.objects(value)
                if inner is None:
                    return None
                given[field.name], missing[field.name] = inner
                continue
            if value is None and field.type_name in _PLAIN_FIELDS:
                value = _nothing(field, call.loc)
            if value is None:
                continue
            if not isinstance(value, _LITERALS):
                if not hands_over(field.type_name, self._enums, self._listed):
                    return None
                value = self._part(self._fresh(field.name), value, field.type_name)
            given[field.name] = value
            missing[field.name] = _nothing(field, call.loc)
        return (FuncCall(callee=call.callee, kwargs=given, loc=call.loc),
                FuncCall(callee=copy.deepcopy(call.callee), kwargs=missing, loc=call.loc,
                         annotations={NOT_GIVEN_ANNOTATION: True}))

    def read(self, kinds: tuple, holders: tuple) -> tuple[FuncCall, FuncCall] | None:
        """``objects`` for an object that the requested bars hold: the last of
        ``holders``, each of which is a field of the one before it, of the last
        of the types ``kinds``. None when a field is neither a part of its own
        nor an object, when a type holds itself, or when there are too many."""
        given: dict[str, ASTNode] = {}
        missing: dict[str, ASTNode] = {}
        loc = self._loc
        for field in self._types[kinds[-1]]:
            name, nothing = field.name, _nothing(field, loc)
            value = MemberAccess(object=copy.deepcopy(holders[-1]), member=name, loc=loc)
            if len(self.values) == _MOST_FIELDS:
                return None
            if hands_over(field.type_name, self._enums, self._listed):
                given[name] = self._field(name, value, field.type_name, nothing, holders)
                missing[name] = nothing
                continue
            if field.type_name not in self._types or field.type_name in kinds:
                return None
            there = self._field(
                name, _is_there(value), "bool", BoolLiteral(value=False, loc=loc), holders)
            inner = self.read((*kinds, field.type_name), (*holders, value))
            if inner is None:
                return None
            given[name] = Ternary(condition=there, true_val=inner[0], false_val=nothing, loc=loc)
            missing[name] = inner[1]
        made = [FuncCall(callee=MemberAccess(object=Identifier(name=kinds[-1], loc=loc),
                                             member="new", loc=loc), kwargs=fields, loc=loc)
                for fields in (given, missing)]
        made[1].annotations = {NOT_GIVEN_ANNOTATION: True}
        return made[0], made[1]

    def _field(self, name: str, value, kind: str, nothing, holders: tuple) -> Identifier:
        """The chart's read of ``value``, a field of the last of ``holders`` with
        the type ``kind``: ``nothing`` where one of them is ``na``."""
        for holder in reversed(holders):
            value = Ternary(condition=_is_na(holder), true_val=copy.deepcopy(nothing),
                            false_val=value, loc=holder.loc)
        return self._part(self._fresh(name), value, kind)


def hands_over(type_name: str, enums, listed: bool) -> bool:
    """Whether a request can give a value of this type as a part of a tuple: also a
    member of one of the script's ``enums``. One that gives a list for each part
    (``listed``) gives no points and no lists of lists."""
    kind = compact_type(type_name)
    return kind in _PLAIN_FIELDS or kind in enums or not listed and (
        kind == _POINT or element_type(kind) in {*_PLAIN_FIELDS, _POINT})


def field_left(types: dict, kind: str, taken, above: tuple = ()) -> tuple | None:
    """The first field for which ``taken(type, field)`` is false, of the type
    ``kind`` or of an object in it, behind the names that lead to it. An object
    in one of its own type, ``above`` it, is asked for like any other field."""
    above = (*above, kind)
    for field in types[kind]:
        if field.type_name in types and field.type_name not in above:
            inner = field_left(types, field.type_name, taken, above)
            if inner is not None:
                return f"{field.name}.{inner[0]}", inner[1]
        elif not taken(kind, field):
            return field.name, field
    return None


def _is_na(value) -> FuncCall:
    """Whether ``value`` is ``na``: of a copy, since each read is a node of its own."""
    return FuncCall(callee=Identifier(name="na", loc=value.loc), args=[copy.deepcopy(value)],
                    loc=value.loc)


def _is_there(value) -> UnaryOp:
    return UnaryOp(op="not", operand=_is_na(value), loc=value.loc)


def _nothing(field, loc) -> ASTNode:
    """What ``field`` reads without a value, as a tuple's part does: a bool is never
    ``na``, and a list is empty. One that can be ``na`` takes another storage, in
    which the requested bars could not hand it over."""
    kind = compact_type(field.type_name)
    if kind.startswith("array<"):
        return FuncCall(loc=loc, callee=MemberAccess(
            object=Identifier(name="array", loc=loc), member="new", loc=loc,
            annotations={"template_args": [element_type(kind)]}))
    return BoolLiteral(value=False, loc=loc) if kind == "bool" else NaLiteral(loc=loc)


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
        yield from _held_requests(stmt, body, stmt)


def _held_requests(value, body: list, stmt):
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from _held_requests(item, body, stmt)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _held_requests(item, body, stmt)
    elif isinstance(value, ASTNode):
        if _request_name(value) is not None:
            yield body, stmt, value
            return
        for key, item in vars(value).items():
            if key in _BODIES:
                yield from _requests(item)
            elif key == "cases":
                for case, arm in item:
                    yield from _held_requests(case, body, stmt)
                    yield from _requests(arm)
            elif key not in ("loc", "annotations"):
                yield from _held_requests(item, body, stmt)
