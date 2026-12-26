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

An array of objects goes the same way, as a field of an object and by itself. Functions made
for the request list each field of theirs on the requested bars, and the chart puts the
objects together from these lists::

    hi__pfreq6(array<R> source__pfreq4) =>
        list__pfreq5 = array.new<float>()
        for one__pfreq1 in source__pfreq4
            list__pfreq5.push(na(one__pfreq1) ? na : one__pfreq1.hi)
        list__pfreq5

The objects of a list can hold arrays, matrices and maps, too. A list holds no list, so the
request gives the values of all these arrays one behind the other, and how many each object
has. The chart's function takes them from there in the same order::

    from__pfreq10 = 0
    for [at__pfreq7, there__pfreq8] in given__pfreq6
        first__pfreq11 = from__pfreq10
        values__pfreq12 = array.new<float>()
        while from__pfreq10 < first__pfreq11 + size__pfreq5.get(at__pfreq7)
            values__pfreq12.push(values__pfreq4.get(from__pfreq10))
            from__pfreq10 += 1

Of a matrix the request gives the values of its rows, and how many rows and columns there are,
of a map its keys and its values.

A request holds an array where the script can have ``na``. So one part more tells whether the
array of such a field is there::

    [values__pfreq2, values__pfreq3, given__pfreq4] = request.security(symbol, "60", ...)
    R.new(values__pfreq3 ? values__pfreq2 : na)

Which fields those are, only the C++ of the whole script tells: the script is translated once
more with their names (``ListsCanBeNa``). An array of objects by itself that can be ``na`` stays
as it is, since the chart would get an empty one (``LISTS_OBJECTS_ANNOTATION``).

What the script writes into an object of a request stays in it until the request's next
value, as on TradingView. So a script that changes an object or a list, or looks for one in
a list, keeps the object in a variable. A part more, the number of the value, tells it when
to make the next one::

    [hi__pfreq1, lo__pfreq2, given__pfreq3, number__pfreq4] =
         request.security(symbol, "60", [high, low, true, 1.0])
    var R kept__pfreq5 = na
    var float last__pfreq6 = 0.0
    if given__pfreq3 and not (last__pfreq6 == number__pfreq4)
        kept__pfreq5 := R.new(hi__pfreq1, lo__pfreq2)
        last__pfreq6 := number__pfreq4
    given__pfreq3 ? kept__pfreq5 : R.new(na, na)

Where that ``1.0`` stands the C++ of the requests counts the values that all of them give
(``VALUE_NUMBER``). No other script can tell whether it has the object of the bar before.

A line can ask for several symbols or timeframes in turn, as in a loop, and each of them keeps
its own object, as on TradingView. Then the two variables are maps, and one part more names
the bars that the object is from::

    from__pfreq5 = syminfo.tickerid + " " + timeframe.period  // on the requested bars
    if given__pfreq3 and not (last__pfreq7.get(from__pfreq5) == number__pfreq4)
        kept__pfreq6.put(from__pfreq5, R.new(hi__pfreq1, lo__pfreq2))
        last__pfreq7.put(from__pfreq5, number__pfreq4)
    given__pfreq3 ? kept__pfreq6.get(from__pfreq5) : R.new(na, na)

An array of objects by itself is kept in the same way, as the one field of an object that is
made for it, since a map holds no arrays::

    type Held__pfreq8
        array<R> values
    held__pfreq9 = given__pfreq3 ? kept__pfreq6 : Held__pfreq8.new(array.new<R>())
    held__pfreq9.values
"""

from __future__ import annotations

import copy
from itertools import count
from typing import NamedTuple

from .analyzer.value_bindings import ValueBindings
from .ast_nodes import (
    ASTNode, Assignment, BinOp, BoolLiteral, EnumDecl, ExprStmt, ForInStmt, FuncCall, FuncDef,
    Identifier, IfStmt, MemberAccess, MethodDef, NaLiteral, NumberLiteral, Program,
    StringLiteral, Ternary, TupleAssign, TupleLiteral, TypeDecl, TypeField, UnaryOp, VarDecl,
    WhileStmt,
)
from .block_locals import _names
from .requested_lines import _changed_names, _tuple_size, _written_into
from .security_contexts import (
    NEEDS_LINES_ANNOTATION, OBJECT_PARTS_ANNOTATION, PayloadNames, ScriptIndex, _LITERALS,
    _reached, _request_args, _request_name, _request_payload, _walk, replace_nodes,
    request_argument, request_key,
)
from .written_types import compact_type, element_type

# On the constructor that stands for the object of a request that has given
# none yet.
NOT_GIVEN_ANNOTATION = "pf_object_not_given"
# On a function that lists a field of the objects in the array it is given: None where a part of
# the request tells whether that array is there, else whether a field holds the array.
LISTS_OBJECTS_ANNOTATION = "pf_lists_objects"
# On the ``ignore_invalid_timeframe`` of a request of finer bars whose tuple holds the parts of
# one object: the script gets one array, and another request tells whether it is ``na``.
ONE_ARRAY_ANNOTATION = "pf_one_array"
# Among the types of an object's parts: the number of the value that the request gives.
VALUE_NUMBER = "the number of a value"

_PLAIN_FIELDS = frozenset({"int", "float", "bool", "string", "color"})
_POINT = "chart.point"
# What a parameter of a function made here is declared as, or the elements of a
# list. A number has its type from the call: a quotient of whole numbers keeps its
# fraction, and a list of times is wider than one of other whole numbers.
_HINTS = {kind: kind for kind in ("bool", "string", "color")}
# Types in types can have any number of fields. One with more stays as it is.
_MOST_FIELDS = 1000
_BODIES = ("body", "else_body", "default_body")
_LOOKS_FOR = frozenset({"includes", "indexof", "lastindexof"})


class ListsCanBeNa(Exception):
    """An object of a request can have ``na`` in place of an array. The translation that follows
    knows the ``fields`` of the script where that can be, each by its type and its name."""

    def __init__(self, fields: frozenset) -> None:
        super().__init__(fields)
        self.fields = fields


class _Collection(NamedTuple):
    """The collection that each object of a list has in one field. The chart gets the values of
    all of them in one list, those of an object behind those of the object before it."""

    kind: str  # its type
    lists: list  # what gives the chart that list; of a map first the one of the keys
    counts: list  # the parts with an object's number of values; of a matrix its rows and columns


def lower_requested_objects(program: Program, payloads: PayloadNames,
                            na_lists: frozenset = frozenset()) -> None:
    """Rewrite each request of an object (module docstring). One that needs lines
    of its own waits for the translation that gives it some (``payloads.runs``),
    and asks for that translation (``payloads.hiding``). ``na_lists`` are the
    fields with an array that can be ``na`` (``ListsCanBeNa``)."""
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
    reached, kept = _reached(index), _tells_objects_apart(index)
    # The functions and the types made here, each with the statement that it stands behind.
    functions: list[tuple] = []
    boxes: dict[str, TypeDecl] = {}

    def box_of(item: str) -> str:
        """The type of an object that holds nothing but an array of ``item``."""
        if item not in boxes:
            array = TypeField(type_name=f"array<{item}>", name="values")
            boxes[item] = TypeDecl(name=fresh("Held"), fields=[array])
        return boxes[item].name

    changed = False
    for body, stmt, request in found:
        if (owner := index.owner.get(id(request))) is not None and owner not in reached:
            continue
        listed = _request_name(request) == "security_lower_tf"
        payload = _request_payload(request)
        size = _tuple_size(index, payload)
        # The arrays of a tuple stop the run where the timeframe is too large, as ever.
        can_be_na = listed and not size and _can_be_no_list(request)
        again = _asked_again(index, request) if can_be_na else None
        if can_be_na and again is None:
            continue
        kinds = ([index.part_type_of(payload, at) for at in range(size)] if size
                 else [_built_type(payload, types) or index.type_of(payload)])
        # An evaluator gives an array of objects as it is, if it can work one out.
        in_lines = not listed and request_key(request) in payloads.runs
        kinds = [kind if kind in types or in_lines and listed_type(kind, types) else None
                 for kind in kinds]
        # The names that the script declares for the parts of a tuple.
        names = stmt.names if isinstance(stmt, TupleAssign) and stmt.value is request else None
        if not any(kinds) or names is not None and len(names) != len(kinds):
            continue
        if stmt is body[-1] and body is not program.body:
            names = None  # The value of a function or a block is this declaration's.
        how = {"finer": listed, "kept": kept, "box_of": box_of, "na_lists": na_lists,
               "several": not all(map(index.registration_value, _request_args(request)))}
        parts = _Parts(types, enums, fresh, names, request.loc, listed, **how)
        values = payload.elements if isinstance(payload, TupleLiteral) else [payload]
        shown = parts.take(values, kinds, made=True) if len(values) == len(kinds) else None
        # A function stands behind the types that it names.
        named = [listed_type(kind, types) or kind for kind in kinds if kind is not None]
        behind = next(item for item in reversed(program.body)
                      if isinstance(item, TypeDecl) and item.name in named)
        if shown is not None:
            asked = TupleLiteral(elements=parts.values, loc=payload.loc)
        else:
            parts = _Parts(types, enums, fresh, names, request.loc, listed, **how)
            held, params, given, lines = _held(index, payload, kinds, fresh)
            shown = parts.take(held, kinds, made=False)
            if shown is None:
                continue
            if request_key(request) not in payloads.runs:
                payloads.hiding.add(request_key(request))
                continue
            reader = FuncDef(
                name=fresh(named[0]), params=[name for name, _hint in params],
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
        asked.annotations = {OBJECT_PARTS_ANNOTATION: parts.own}
        replace_nodes(request, {id(payload): asked})
        functions += ((behind, function) for function in parts.functions)
        changed = True
        if names is not None:
            _declare_objects(index, body, stmt, kinds, shown, parts)
            continue
        if can_be_na:
            shown = [_na_with(again, fresh("asked"), shown[0], parts, request)]
        replace_nodes(stmt, {id(request): TupleLiteral(elements=shown, loc=request.loc)
                             if size else shown[0]})
        place = _place(body, stmt)
        body[place:place] = [
            TupleAssign(names=parts.names, value=request, loc=request.loc), *parts.keeping]
    if not changed:
        return
    for stmt in program.body:
        if isinstance(stmt, (FuncDef, MethodDef)) and len(stmt.body) > 1:
            stmt.is_single_expr = False
    functions += ((next(stmt for stmt in program.body if isinstance(stmt, TypeDecl)
                        and stmt.name == item), box) for item, box in boxes.items())
    for stmt, function in functions:
        program.body.insert(_place(program.body, stmt) + 1, function)


def _place(body: list, stmt) -> int:
    return next(at for at, item in enumerate(body) if item is stmt)


def _can_be_no_list(request: FuncCall) -> bool:
    """Whether a request of finer bars gives ``na`` instead of its array where
    its timeframe is too large."""
    ignores = request_argument(request, "ignore_invalid_timeframe")
    return ignores is not None and not (isinstance(ignores, BoolLiteral) and not ignores.value)


def _na_with(again: FuncCall, name: str, shown: FuncCall, parts: _Parts,
             request: FuncCall) -> Ternary:
    """``shown``, the chart's array of the objects that ``request`` gives, or ``na`` where the
    array of ``again`` is, which ``name`` holds. The lists of the parts are empty there."""
    loc, ignores = request.loc, request_argument(request, "ignore_invalid_timeframe")
    ignores.annotations = {**(ignores.annotations or {}), ONE_ARRAY_ANNOTATION: True}
    parts.keeping.append(VarDecl(name=name, value=again, loc=loc))
    return Ternary(condition=_is_na(Identifier(name=name, loc=loc)),
                   true_val=NaLiteral(loc=loc), false_val=shown, loc=loc)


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


def _tells_objects_apart(index: ScriptIndex) -> bool:
    """Whether the script can tell an object that it has kept from one that is made anew: it
    changes an object or a list, a map or a matrix, or looks for a value in a list."""
    return any(
        _written_into(index, node) is not None
        or isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
        and node.callee.member in _LOOKS_FOR for node in _walk(index.program))


def _declare_objects(index: ScriptIndex, body: list, stmt: TupleAssign, kinds: list,
                     shown: list, parts: _Parts) -> None:
    """Let the declaration ``stmt`` take the parts of its request. A line of its own
    behind it declares each object, ``shown``."""
    objects = [VarDecl(name=name, value=value, loc=stmt.loc)
               for name, kind, value in zip(stmt.names, kinds, shown)
               if kind is not None and name != "_"]
    declared = {index.decl_binding[id(stmt), made.name]: made for made in objects}
    for read in _walk(index.program):
        if isinstance(read, Identifier) and (made := declared.get(index.refs.get(id(read)))):
            ValueBindings.follow_declaration(read, id(made), made.name)
    stmt.names = parts.names
    place = _place(body, stmt) + 1
    body[place:place] = [*parts.keeping, *objects]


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
                 listed: bool, *, finer: bool = False, kept: bool = False,
                 several: bool = False, box_of=None, na_lists: frozenset = frozenset(),
                 above: tuple = ()) -> None:
        self._types = types
        self._enums = enums
        self._fresh = fresh
        # The types of the objects that hold the array whose objects these are.
        self._above = above
        # The fields with an array that can be ``na``, each by its type and its name.
        self._na_lists = na_lists
        # Gives the type of the object that holds an array of objects by itself.
        self._box_of = box_of
        self._declared = names
        self._loc = loc
        # Whether the chart gets a list for each part, and whether the request makes
        # it of finer bars.
        self._listed, self._finer = listed, finer
        # Whether the chart keeps an object until the next value, whether the line can ask for
        # more than one symbol and timeframe, and the lines behind the request that keep it.
        self._kept, self._several = kept, several
        self.keeping: list = []
        self.names: list[str] = []
        self.values: list = []
        # The places of those that are a part of an object, with their types.
        self.own: dict[int, str] = {}
        # The collections of listed objects, by the name that a pass of the chart's loop over
        # the objects gives each.
        self._collections: dict[str, _Collection] = {}
        # The functions that make lists of objects, or of a field of theirs, each ahead of
        # those that it calls.
        self.functions: list[FuncDef] = []

    def take(self, values: list, kinds: list, *, made: bool) -> list | None:
        """What the chart has for each of ``values``: a part, or the object made
        from its parts, or the array of such objects, where ``kinds`` names its type.
        ``made``: each object is the constructor itself, else a name on the requested
        bars. None when one of them can't be taken apart."""
        shown = []
        for at, (value, kind) in enumerate(zip(values, kinds)):
            if kind is None:
                name = self._declared[at] if self._declared else self._fresh("part")
                shown.append(self._part(name, value))
                continue
            if (item := listed_type(kind, self._types)) is not None:
                array = None if made else self._array_of(item, value, ())
                if array is None:
                    return None
                shown.append(self._keep_array(item, array) if self._kept else array)
                continue
            first = len(self.values)
            found = (self.objects(value) if made and _built_type(value, self._types)
                     else None if made else self.read((kind,), (value,)))
            if found is None:
                return None
            there = BoolLiteral(value=True, loc=value.loc) if made else _is_there(value)
            given = self._part(self._fresh("given"), there, "bool")
            if self._listed:
                shown.append(self._list_of(kind, found[0], range(first, len(self.values))))
                continue
            shown.append(Ternary(
                condition=given, false_val=found[1], loc=self._loc,
                true_val=self._keep(kind, given.name, found[0]) if self._kept else found[0]))
        return shown

    def _keep_array(self, item: str, array: FuncCall) -> MemberAccess:
        """The chart's read of ``array``, whose objects have the type ``item``: the one field of
        an object that is kept as any other. An array that can be ``na`` on the requested bars
        is refused (``LISTS_OBJECTS_ANNOTATION``), so each value has one."""
        loc, box, name = self._loc, self._box_of(item), self._fresh("held")
        given = self._part(self._fresh("given"), BoolLiteral(value=True, loc=loc), "bool")
        # On a bar without a value the chart reads an object like any other, with an empty array
        # in it: the array of one that is marked (``NOT_GIVEN_ANNOTATION``) can't be opened.
        made, empty = (_call(box, "new", loc, values) for values in (array, _new_array(item, loc)))
        kept = self._keep(box, given.name, made)
        self.keeping.append(VarDecl(name=name, loc=loc, value=Ternary(
            condition=given, true_val=kept, false_val=empty, loc=loc)))
        return MemberAccess(object=Identifier(name=name, loc=loc), member="values", loc=loc)

    def _keep(self, kind: str, given: str, made: FuncCall) -> ASTNode:
        """The chart's variable that holds the object ``made`` until the next value, or the
        map with one for each symbol and timeframe of the line."""
        loc = self._loc
        number = self._part(
            self._fresh("number"), NumberLiteral(value=1.0, loc=loc), VALUE_NUMBER).name
        kept, last = self._fresh("kept"), self._fresh("last")

        def read(name: str) -> Identifier:
            return Identifier(name=name, loc=loc)

        if self._several:
            bars = self._part(self._fresh("from"), _bars_asked_for(loc), "string").name
            begin = [VarDecl(name=name, value=_new_map("string", item, loc), is_var=True, loc=loc)
                     for name, item in ((kept, kind), (last, "float"))]
            held, before = (_call(name, "get", loc, read(bars)) for name in (kept, last))
            keep = [ExprStmt(expr=_call(name, "put", loc, read(bars), value), loc=loc)
                    for name, value in ((kept, made), (last, read(number)))]
        else:
            begin = [VarDecl(name=name, value=value, is_var=True, type_hint=item, loc=loc)
                     for name, value, item in (
                         (kept, NaLiteral(loc=loc), kind),
                         (last, NumberLiteral(value=0.0, loc=loc), "float"))]
            held, before = read(kept), read(last)
            keep = [Assignment(target=read(name), value=value, loc=loc)
                    for name, value in ((kept, made), (last, read(number)))]
        # The number of bars that were not asked for yet is ``na``, which equals nothing.
        same = BinOp(left=before, op="==", right=read(number), loc=loc)
        self.keeping += [*begin, IfStmt(
            condition=BinOp(left=read(given), op="and", loc=loc,
                            right=UnaryOp(op="not", operand=same, loc=loc)),
            body=keep, loc=loc)]
        return held

    def _part(self, name: str, value, kind: str | None = None) -> Identifier:
        """The chart's read of the part ``value``, known as ``name`` there. A
        part of an object has the type ``kind``."""
        if kind is not None:
            self.own[len(self.values)] = kind
        self.names.append(name)
        self.values.append(value)
        return Identifier(name=name, loc=value.loc)

    def _list_of(self, kind: str, made: FuncCall, places: range) -> FuncCall:
        """The list of the objects ``made`` of the finer bars or of an array there, put
        together from the lists of their parts at ``places``. The last of these tells for
        each place in the list whether it has an object."""
        loc, names = self._loc, [self.names[place] for place in places]
        lists = {name: self._fresh(name.rpartition("__pfreq")[0]) for name in names}
        at, there, one = map(self._fresh, ("at", "there", "one"))
        item = VarDecl(name=one, type_hint=kind, loc=loc, value=Ternary(
            condition=Identifier(name=there, loc=loc), true_val=made,
            false_val=NaLiteral(loc=loc), loc=loc))
        ahead, body = [], []
        for part in _walk(made):
            if isinstance(part, Identifier) and part.name in self._collections:
                begin, take = self._taken_in_turn(part.name, lists)
                ahead += begin
                body += take
        body.append(item)
        for line in body:
            replace_nodes(line, {
                id(part): _call(lists[part.name], "get", loc, Identifier(name=at, loc=loc))
                for part in _walk(line) if isinstance(part, Identifier) and part.name in lists})
        hints = [_HINTS.get(element_type(self.own[place]) or self.own[place]) for place in places]
        lister = self._lister(
            kind, {name: hint and f"array<{hint}>" for name, hint in zip(lists.values(), hints)},
            ForInStmt(vars=[at, there], iterable=Identifier(name=lists[names[-1]], loc=loc),
                      loc=loc, body=body),
            kind, Identifier(name=one, loc=loc), ahead=ahead)
        return FuncCall(callee=Identifier(name=lister.name, loc=loc),
                        args=[Identifier(name=name, loc=loc) for name in names], loc=loc)

    def _taken_in_turn(self, name: str, lists: dict[str, str]) -> tuple[list, list]:
        """The lines that give each object of a list its own collection, ``name``
        (``_Collection``): those ahead of the loop over the objects, and those in it.
        ``lists`` are the names of the lists of the parts in the function of the loop."""
        loc, held = self._loc, self._collections.pop(name)
        item = element_type(held.kind)

        def read(name: str) -> Identifier:
            return Identifier(name=name, loc=loc)

        def number(left, op: str, right) -> BinOp:
            return BinOp(left=left, op=op, right=right, loc=loc)

        place, first, sources = self._fresh("from"), self._fresh("first"), []
        ahead = [VarDecl(name=place, value=NumberLiteral(value=0, loc=loc), loc=loc)]
        for values in held.lists:
            if isinstance(values, Identifier):
                sources.append(lists[values.name])
                continue
            # The objects of all these arrays, which are made of lists of their own.
            for part in values.args:
                part.name = lists[part.name]
            sources.append(self._fresh("all"))
            ahead.append(VarDecl(name=sources[-1], value=values, loc=loc))
        taken = [_call(source, "get", loc, read(place)) for source in sources]
        # Each read of a part is a node of its own.
        size, *columns = map(copy.deepcopy, held.counts)
        if columns:
            rows, across = held.counts
            size = number(size, "*", *columns)
            made = _call("matrix", "new", loc, copy.deepcopy(rows), copy.deepcopy(across))
            made.callee.annotations = {"template_args": [item]}
            row, column = (number(number(read(place), "-", read(first)), op, copy.deepcopy(across))
                           for op in ("/", "%"))
            put = _call(name, "set", loc, FuncCall(callee=read("int"), args=[row], loc=loc),
                        column, *taken)
        elif held.kind.startswith("map<"):
            made, put = _new_map(_key_type(held.kind), item, loc), _call(name, "put", loc, *taken)
        else:
            made, put = _new_array(item, loc), _call(name, "push", loc, *taken)
        onward = Assignment(
            target=read(place), op="+=", value=NumberLiteral(value=1, loc=loc), loc=loc)
        return ahead, [
            VarDecl(name=first, value=read(place), loc=loc),
            VarDecl(name=name, value=made, loc=loc),
            WhileStmt(condition=number(read(place), "<", number(read(first), "+", size)),
                      body=[ExprStmt(expr=put, loc=loc), onward], loc=loc)]

    def _array_of(self, kind: str, value, holders: tuple, *, above: tuple = (),
                  can_be_na: bool = False) -> FuncCall | None:
        """The chart's array of the objects of the type ``kind`` that the array ``value``
        holds on the requested bars, empty where one of ``holders`` is ``na``, and where
        ``value`` itself is, if it ``can_be_na``. ``above`` are the types of ``holders``.
        None as in ``read``."""
        loc, above = self._loc, (*self._above, *above)
        if kind in above:
            return None
        listed = _Parts(self._types, self._enums, self._fresh, None, loc, True,
                        finer=self._finer, na_lists=self._na_lists, above=above)
        one = self._fresh("one")
        made = listed.take([Identifier(name=one, loc=loc)], [kind], made=False)
        if made is None:
            return None
        for place, (name, part) in enumerate(zip(listed.names, listed.values)):
            item, source = listed.own[place], self._fresh("source")
            inside = element_type(item)
            item = inside or item
            lister = self._lister(
                name.rpartition("__pfreq")[0], {source: f"array<{kind}>"},
                ForInStmt(var=one, iterable=Identifier(name=source, loc=loc), loc=loc, body=[]),
                item, part, spread=inside is not None)
            lister.annotations[LISTS_OBJECTS_ANNOTATION] = None if can_be_na else bool(holders)
            fields = FuncCall(callee=Identifier(name=lister.name, loc=loc),
                              args=[copy.deepcopy(value)], loc=loc)
            self._part(name, _unless_na(
                fields, _new_array(item, loc), (*holders, value) if can_be_na else holders),
                f"array<{item}>")
        self.functions += listed.functions
        return made[0]

    def _lister(self, stem: str, params: dict, loop: ForInStmt, kind: str, value, *,
                spread: bool = False, ahead: list | None = None) -> FuncDef:
        """A new function, with ``params`` and their types, that lists ``value``, which has
        the type ``kind``, at the end of each pass of ``loop``. ``spread``: it is an array of
        such values, and each of them goes into the list. ``ahead`` are lines ahead of the
        loop, which can call functions made before."""
        loc, made, body = self._loc, self._fresh("list"), loop.body
        if spread:
            each = self._fresh("each")
            inner = ForInStmt(var=each, iterable=value, loc=loc, body=[])
            body.append(inner)
            body, value = inner.body, Identifier(name=each, loc=loc)
        body.append(ExprStmt(expr=_call(made, "push", loc, value), loc=loc))
        lister = FuncDef(
            name=self._fresh(stem), params=list(params), loc=loc,
            body=[VarDecl(name=made, loc=loc, value=_new_array(kind, loc)), *(ahead or ()), loop,
                  ExprStmt(expr=Identifier(name=made, loc=loc), loc=loc)],
            annotations={"param_type_hints": list(params.values()),
                         "param_defaults": [None] * len(params)})
        self.functions.insert(0 if ahead else len(self.functions), lister)
        return lister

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
                # Lines on the requested bars count the values of a collection for a list.
                if (self._listed and element_type(compact_type(field.type_name)) is not None
                        or (call.callee.object.name, field.name) in self._na_lists
                        or not hands_over(field.type_name, self._enums, self._finer)):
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
        of the types ``kinds``. None when a field is neither a part of its own nor
        an object or an array of objects, when a type holds itself, or when there
        are too many."""
        given: dict[str, ASTNode] = {}
        missing: dict[str, ASTNode] = {}
        loc = self._loc
        for field in self._types[kinds[-1]]:
            name, kind, nothing = field.name, compact_type(field.type_name), _nothing(field, loc)
            value = MemberAccess(object=copy.deepcopy(holders[-1]), member=name, loc=loc)
            if len(self.values) >= _MOST_FIELDS:
                return None
            item, objects = listed_type(kind, self._types), None
            if item is not None or hands_over(kind, self._enums, self._finer):
                # The values of a matrix or a map don't tell whether it is there.
                in_turn = self._listed and element_type(kind) is not None
                can_be_na = ((kinds[-1], name) in self._na_lists
                             or in_turn and not kind.startswith("array<"))
                there = (*holders, value) if can_be_na else holders
                if item is not None:
                    objects = self._array_of(
                        item, value, holders, above=kinds, can_be_na=can_be_na)
                    if objects is None:
                        return None
                if in_turn:
                    shown = self._collection(name, kind, value, there, objects)
                elif objects is not None:
                    shown = objects
                else:
                    # A copy has the storage of any other array.
                    shown = self._field(
                        name, _call("array", "copy", loc, copy.deepcopy(value)) if can_be_na
                        else value, field.type_name, nothing, there)
                given[name] = (self._if_there(name, value, holders, shown) if can_be_na
                               else shown)
                missing[name] = nothing
                continue
            if kind not in self._types or kind in (*self._above, *kinds):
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
        return self._part(self._fresh(name), _unless_na(value, nothing, holders), kind)

    def _collection(self, name: str, kind: str, value, holders: tuple, objects) -> Identifier:
        """The chart's read of ``value``, a collection of the type ``kind`` in an object of a
        list (``_Collection``). It has no values where one of ``holders`` is ``na``, which can be
        ``value`` itself. ``objects`` is the chart's list of all objects in such arrays."""
        loc, item = self._loc, element_type(kind)

        def read(owner: str, method: str) -> FuncCall:
            return _call(owner, method, loc, copy.deepcopy(value))

        if kind.startswith("matrix<"):
            source, row = self._fresh("source"), self._fresh("row")
            lister = self._lister(
                name, {source: kind},
                ForInStmt(var=row, iterable=Identifier(name=source, loc=loc), loc=loc, body=[]),
                item, Identifier(name=row, loc=loc), spread=True)
            listed = [(name, item, FuncCall(callee=Identifier(name=lister.name, loc=loc),
                                            args=[copy.deepcopy(value)], loc=loc))]
            counted = [(method, read("matrix", method)) for method in ("rows", "columns")]
        elif kind.startswith("map<"):
            listed = [("keys", _key_type(kind), read("map", "keys")),
                      (name, item, read("map", "values"))]
            counted = [("size", read("map", "size"))]
        else:
            # A copy has the storage of any other array.
            listed = [] if objects is not None else [
                (name, item, read("array", "copy") if holders[-1] is value else value)]
            counted = [("size", read("array", "size"))]
        lists = [self._field(stem, values, f"array<{kept}>", _new_array(kept, loc), holders)
                 for stem, kept, values in listed]
        counts = [self._field(stem, number, "int", NumberLiteral(value=0, loc=loc), holders)
                  for stem, number in counted]
        shown = self._fresh(name)
        self._collections[shown] = _Collection(kind, lists or [objects], counts)
        return Identifier(name=shown, loc=loc)

    def _if_there(self, name: str, value, holders: tuple, shown) -> Ternary:
        """``shown``, the chart's array for the field ``value``, or ``na`` where that is ``na``
        on the requested bars."""
        loc = self._loc
        there = self._field(
            name, _is_there(value), "bool", BoolLiteral(value=False, loc=loc), holders)
        return Ternary(condition=there, true_val=shown, false_val=NaLiteral(loc=loc), loc=loc)


def hands_over(type_name: str, enums, finer: bool) -> bool:
    """Whether a request can give a value of this type as a part of a tuple, or many of them
    in arrays (``_Collection``): also a member of one of the script's ``enums``. The arrays
    that ``finer`` bars fill hold no points, and a number for such a member, which is no key
    of a map."""
    kind = compact_type(type_name)
    held = _PLAIN_FIELDS if finer else {*_PLAIN_FIELDS, _POINT}
    return kind in held or kind in enums or element_type(kind) in held and not (
        finer and kind.startswith("map<") and _key_type(kind) not in _PLAIN_FIELDS)


def listed_type(type_name: str | None, types) -> str | None:
    """The type of the script whose objects an array of this type holds."""
    kind = compact_type(type_name)
    item = element_type(kind)
    return item if item in types and kind.startswith("array<") else None


def field_left(types: dict, enums, kind: str, can_be_na, finer: bool,
               above: tuple = ()) -> tuple | None:
    """The first field that a request can't hand over, of the type ``kind`` or of an
    object in it, also of one in an array: the names that lead to it, the field, and
    whether its type alone doesn't say it, since ``can_be_na(type, field)``. An object in
    one of its own type, ``above`` it, is such a field."""
    above = (*above, kind)
    for field in types[kind]:
        missing = can_be_na(kind, field)
        item = listed_type(field.type_name, types)
        inside = item or field.type_name
        if not missing and inside in types and inside not in above:
            left = field_left(types, enums, inside, can_be_na, finer, above)
            if left is not None:
                return f"{field.name}.{left[0]}", *left[1:]
        elif missing or not hands_over(field.type_name, enums, finer):
            return field.name, field, missing and (
                item is not None or hands_over(field.type_name, enums, finer))
    return None


def _unless_na(value, nothing, holders: tuple):
    """``value``, and ``nothing`` where one of ``holders`` is ``na``."""
    for holder in reversed(holders):
        value = Ternary(condition=_is_na(holder), true_val=copy.deepcopy(nothing),
                        false_val=value, loc=holder.loc)
    return value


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
        return _new_array(element_type(kind), loc)
    return BoolLiteral(value=False, loc=loc) if kind == "bool" else NaLiteral(loc=loc)


def _new_array(kind: str, loc) -> FuncCall:
    """An empty array for values of the type ``kind``."""
    made = _call("array", "new", loc)
    made.callee.annotations = {"template_args": [kind]}
    return made


def _new_map(key: str, kind: str, loc) -> FuncCall:
    """An empty map from keys of the type ``key`` to values of the type ``kind``."""
    made = _call("map", "new", loc)
    made.callee.annotations = {"template_args": [key, kind]}
    return made


def _key_type(kind: str) -> str:
    """The type of the keys of a map of the type ``kind``."""
    return kind[len("map<"):].partition(",")[0]


def _bars_asked_for(loc) -> BinOp:
    """The symbol and the timeframe of the bars that this is worked out on, as one text."""
    symbol, timeframe = (
        MemberAccess(object=Identifier(name=owner, loc=loc), member=name, loc=loc)
        for owner, name in (("syminfo", "tickerid"), ("timeframe", "period")))
    apart = BinOp(left=symbol, op="+", right=StringLiteral(value=" ", loc=loc), loc=loc)
    return BinOp(left=apart, op="+", right=timeframe, loc=loc)


def _call(owner: str, method: str, loc, *args) -> FuncCall:
    return FuncCall(callee=MemberAccess(object=Identifier(name=owner, loc=loc), member=method,
                                        loc=loc), args=list(args), loc=loc)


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
