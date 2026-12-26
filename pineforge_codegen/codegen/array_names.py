"""Whether a change of an array misses one of the names that hold it.

On TradingView a variable, a field, an argument and a result hold an array by
its name: after ``b = a`` a ``b.push(1)`` is seen under ``a`` too. The C++ holds
an array as a value and copies it. No script can tell the difference as long as
no array is changed while the C++ has a copy of it under a second name.

``arrays_have_names`` follows the lines of a script in the order in which they
run and looks for such a change. A script that has one gets a storage in which a
copy is one more name (array_slice.py). Every other script keeps its C++.

A variable is known by its declaration, a field by its name in every object.
Each bar begins with an array of its own under every name (recorded for
tests/fixtures/silent2_tv, cgs2_udt_array_fields), so only what one bar does
counts. A bar that is calculated several times is still one bar: a varip, and an
object that one holds, stay from each calculation to the next with their names.
"""

from __future__ import annotations

from ..analyzer.value_bindings import ValueBindings
from ..array_binding import array_result_spec
from ..ast_nodes import (
    Assignment, BinOp, BreakStmt, ContinueStmt, EnumDecl, ExprStmt, ForInStmt, ForStmt,
    FuncCall, FuncDef, Identifier, IfStmt, ImportStmt, MemberAccess, MethodDef, StrategyDecl,
    Subscript, SwitchStmt, Ternary, TupleAssign, TupleLiteral, TypeDecl, VarDecl, WhileStmt,
)
from ..collection_history import history_annotation, literal_offset
from ..errors import Phase
from ..limits import iter_ast_nodes, syntax_children
from ..symbols import TypeSpec
from .types import COLLECTION_MUTATING_METHODS


# How the C++ has the array of a name: the name's own place, which ``=`` copies,
# a value that shares the elements with it, or a copy.
PLACE, SHARED, COPY = "place", "shared", "copy"

# The first part of a field's key, where a variable's has its declaration.
_FIELD = "field"

# The first part of the key of a name that has ended, while two parts of a tuple
# still share the array it had.
_ENDED = "ended"

# A script whose calls take more walks than this gets the storage unasked.
_MOST_WALKS = 5_000

# What a method gives back asks whether it is an array, not of what.
_ANY_ARRAY = TypeSpec.array(TypeSpec.primitive("float"))

_DEFINITIONS = (EnumDecl, FuncDef, ImportStmt, MethodDef, StrategyDecl, TypeDecl)


class _Missed(Exception):
    """A change of an array that a copy under another name would not see."""


def _joined(*states):
    """The names that share an array after one of several roads."""
    found = {}
    for state in states:
        for pair, copied in state.items():
            found[pair] = copied or found.get(pair, False)
    return found


def _without(state, gone):
    return {pair: copied for pair, copied in state.items() if pair.isdisjoint(gone)}


def _parts(value):
    """The names a value has its array from, or those of all parts of a tuple."""
    for part in value if isinstance(value, tuple) else (value,):
        yield from part or ()


def _one_of(values, place=False):
    """The value that is one of ``values``. The C++ copies the array of a name
    into it, but a ``?:`` between names alone gives the ``place`` of one."""
    tuples = [value for value in values if isinstance(value, tuple)]
    if tuples:
        return tuple(_one_of(parts) for parts in zip(*tuples))
    arrays = [value for value in values if value is not None]
    if not arrays:
        return None
    place = place and all(
        value and all(kind is PLACE for _, kind in value) for value in values)
    return frozenset((name, COPY if kind is PLACE and not place else kind)
                     for value in arrays for name, kind in value)


def _declared(lines):
    """The names that end with the block ``lines``."""
    for line in lines:
        if isinstance(line, VarDecl) and not (line.is_var or line.is_varip):
            yield id(line), line.name
        elif isinstance(line, TupleAssign):
            yield from ((id(line), name) for name in line.names)


class _Walk:
    """One bar of a script, with the names that share an array on the way."""

    def __init__(self, gen):
        self.gen = gen
        self.fields = {
            name for specs in gen._udt_field_type_specs.values()
            for name, spec in specs.items() if spec is not None and spec.kind == "array"}
        # Two names of one array: whether the C++ has a copy under one of them.
        self.shared = {}
        # The definition that declares the parameters of each method. The function
        # that the analyzer makes of a method is a node of its own.
        self.methods = {f"{line.type_name}.{line.name}": id(line)
                        for line in gen.ctx.ast.body if isinstance(line, MethodDef)}
        # The names that were given an array, for those whose type is not known.
        self.arrays = set()
        # The ``var`` names of functions: each call of one has an array of its own.
        self.lasting = set()
        # The ``varip`` names, which no further calculation of the bar takes back.
        self.staying = set()
        # The C++ references of the running function, each with what it refers to.
        self.references = frozenset()
        # What a call was given so far while its other arguments are worked out.
        self.waiting = []
        # The names at each ``break`` and ``continue`` of the running loop.
        self.leaving = []
        # What the marked expressions of the running block gave.
        self.marked = set()
        # The lines of the running function, None outside of functions.
        self.body = None
        # What a call of a function gives and leaves, by what it begins with.
        self.calls = {}
        # The built-in calls that were asked about, with whether each makes an array.
        self.makes = {}
        # Whether an array can stay when its bar is calculated again.
        self.varip_arrays = gen._varip_holds_arrays()

    # The names of an array ------------------------------------------------

    def _holder(self, node):
        """The variable ``node`` names, by its declaration, else None."""
        if not isinstance(node, Identifier):
            return None
        return (self.gen.ctx.written_decl_bindings.get(id(node))
                or ValueBindings.declaration_of(node))

    def _spec(self, node):
        """The type the emitter knows the variable ``node`` by, else None."""
        gen, holder = self.gen, self._holder(node)
        if holder is None:
            return None
        if holder[0] in gen._callable_collection_bindings:
            return gen._callable_collection_bindings[holder[0]]
        if holder[0] in gen._direct_program_var_decl_nodes:
            return gen._collection_spec_for_name(node.name)
        return gen._declared_type_spec(node)

    def _names(self, holder):
        """The other names of the array of ``holder``, each with whether the C++
        has a copy between them. A field is another name of itself where two
        objects hold the array."""
        return [(next(iter(pair - {holder}), holder), copied)
                for pair, copied in self.shared.items() if holder in pair]

    def _bind(self, holder, value, *, keeps=False, reference=False):
        """``holder`` takes the array ``value``. One that ``keeps`` may still hold
        the array it had, in another object or for another call."""
        found = {}
        for source, kind in value or ():
            copied = kind is COPY or kind is PLACE and not reference
            for name, apart in ((source, False), *self._names(source)):
                if name != holder or holder[0] == _FIELD and (copied or apart):
                    pair = frozenset((holder, name))
                    found[pair] = copied or apart or found.get(pair, False)
        if value is not None:
            self.arrays.add(holder)
        self.shared = _joined(
            self.shared if keeps else _without(self.shared, {holder}), found)

    def _write(self, value):
        """A change of the array ``value``: every name of it has to see it."""
        for holder, kind in value:
            names = self._names(holder)
            reached = {holder, *(name for name, _ in names)}
            if (kind is COPY or any(copied for _, copied in names)
                    or any(name in reached and given is COPY
                           for waiting in self.waiting for name, given in _parts(waiting))):
                raise _Missed

    def _replace(self, holder):
        """``holder`` is given another array: a C++ reference to it would follow."""
        if any(name == holder for _, name in self.references):
            raise _Missed

    def _outlive(self, value, gone):
        """``value`` once the names ``gone`` have ended: the others that hold it."""
        if not value:
            return value
        kept = set()
        for holder, kind in value:
            if holder not in gone:
                kept.add((holder, kind))
                continue
            kept.update((name, COPY if copied else kind)
                        for name, copied in self._names(holder) if name not in gone)
        return frozenset(kept)

    def _outlive_together(self, parts, gone):
        """The ``parts`` of a tuple once the names ``gone`` have ended. Two parts
        that share an array under such a name go on sharing it."""
        ended = [{name for holder, _ in part or ()
                  for name in (holder, *(other for other, _ in self._names(holder)))
                  if name in gone} for part in parts]
        kept = []
        for index, part in enumerate(parts):
            others = set().union(*ended[:index], *ended[index + 1:])
            kept.append(part and self._outlive(part, gone).union(
                ((_ENDED, name), COPY) for name in ended[index] & others))
        return tuple(kept)

    def _refers(self, line):
        """Whether the C++ of the declaration ``line`` refers to the array of a
        name instead of copying it."""
        gen = self.gen
        if (id(line), line.name) in gen._array_ids.bindings:
            return False
        if line.is_var or line.is_varip:
            return (id(line) in gen._direct_program_var_decl_nodes
                    and line.name in gen._retained_alias_plan.aliases)
        return (self.body is not None
                and gen._collection_lvalue_selection_spec(line.value, self._spec) is not None
                and gen._collection_local_must_alias(line, self.body))

    def _take(self, field, value, node):
        """The field ``field`` of an object takes the array ``value`` of ``node``."""
        if field not in self.fields:
            return
        gen = self.gen
        refers = gen._reads_lasting_array(node) and all(
            (type_name, field) not in gen._array_ids.fields
            and gen._udt_array_field_cpp(specs[field], type_name, field) is not None
            for type_name, specs in gen._udt_field_type_specs.items()
            if specs.get(field) is not None and specs[field].kind == "array")
        self._bind((_FIELD, field), value, keeps=True, reference=refers)

    # The order in which the lines run --------------------------------------

    def run(self, node):
        """Work ``node`` out. Gives the names that its array is from, each with
        how the C++ has it; the parts of a tuple; None for any other value."""
        if node is None or isinstance(node, _DEFINITIONS):
            return None
        visit = _VISITS.get(type(node))
        if visit is not None:
            return visit(self, node)
        self._values(reversed(list(syntax_children(node))))
        return None

    def _values(self, nodes):
        """The values of ``nodes``, one worked out after the other."""
        values, before = [], len(self.waiting)
        for node in nodes:
            values.append(self.run(node))
            self.waiting.append(values[-1])
        del self.waiting[before:]
        return values

    def _either(self, *roads):
        """The values of ``roads``, of which a bar takes one."""
        start, ends, values = self.shared, [], []
        for road in roads:
            self.shared = start
            values.append(road())
            ends.append(self.shared)
        self.shared = _joined(*ends)
        return values

    def _block(self, lines, ending=()):
        """The value of the last of ``lines``. The names that they declare end
        with them, and so do those in ``ending``."""
        outer, value = self.references, None
        marked, self.marked = self.marked, set()
        for line in lines:
            value = self.run(line)
        gone = {*ending, *_declared(lines), *self.marked}
        self.marked = marked
        outlive = self._outlive_together if isinstance(value, tuple) else self._outlive
        value = outlive(value, gone)
        self.shared = _without(self.shared, gone)
        self.leaving = [_without(state, gone) for state in self.leaving]
        self.references = outer
        return value

    def _loop(self, lines):
        """``lines`` not at all, once, or as often as it changes anything."""
        outer, self.leaving, values = self.leaving, [], []
        while True:
            start = self.shared
            values.append(self._block(lines))
            self.shared = _joined(start, self.shared, *self.leaving)
            if self.shared == start:
                break
            self._check_time()
        self.leaving = outer
        return _one_of(values)

    def _check_time(self, location=None):
        if self.gen._budget is not None:
            self.gen._budget.check(location, Phase.CODEGEN)

    # The lines and the values ----------------------------------------------

    def _name(self, node):
        holder, spec = self._holder(node), self._spec(node)
        held = holder in self.arrays if spec is None else spec.kind == "array"
        return frozenset({(holder, PLACE)}) if holder is not None and held else None

    def _member(self, node):
        if isinstance(node.object, Identifier) and self._holder(node.object) is None:
            return frozenset() if node.member == "all" else None  # A list of drawings.
        self.run(node.object)
        return frozenset({((_FIELD, node.member), PLACE)}) if node.member in self.fields else None

    def _past(self, node):
        value, _ = self._values([node.object, node.index])
        offset = literal_offset(node)
        if value is None or offset == 0:
            return value
        gen, annotation = self.gen, history_annotation(node) or {}
        kept = gen._collection_history_of(annotation)
        if kept is not None and kept.marked is not None:
            # ``(c ? a : b)[1]`` is written as if a variable of the block took the
            # choice. The C++ copies one that can be missing.
            holder = id(node), kept.name
            self.marked.add(holder)
            self._bind(holder, value,
                       reference=id(node.object) not in gen._array_ids.expressions)
        # The past is a copy that nothing changes. But an offset that the script
        # works out can be zero, and then the C++ copies the array itself.
        given = annotation.get("use") in ("copy", "reference")
        return frozenset((name, COPY) for name, _ in _parts(value) if offset is None and given)

    def _choice(self, node):
        self.run(node.condition)
        return _one_of(self._either(lambda: self.run(node.true_val),
                                    lambda: self.run(node.false_val)), place=True)

    def _binary(self, node):
        if node.op in ("and", "or"):
            self.run(node.left)
            self._either(lambda: self.run(node.right), lambda: None)
        else:
            self._values([node.left, node.right])

    def _tuple(self, node):
        return tuple(self._values(node.elements))

    def _expression(self, node):
        return self.run(node.expr)

    def _declaration(self, node):
        holder, value = (id(node), node.name), self.run(node.value)
        lasts = node.is_var or node.is_varip
        if lasts and self.body is not None:
            self.lasting.add(holder)
        if node.is_varip:
            self.staying.add(holder)
        refers = self._refers(node)
        if refers:
            self.references |= {(holder, name) for name, kind in _parts(value) if kind is PLACE}
        self._bind(holder, value, keeps=lasts, reference=refers)
        return None if value is None else frozenset({(holder, PLACE)})

    def _tuple_declaration(self, node):
        value = self.run(node.value)
        parts = value if isinstance(value, tuple) else [value] * len(node.names)
        for name, part in zip(node.names, parts):
            if name != "_":
                self._bind((id(node), name), part)
        self.shared = _without(self.shared, {name for name, _ in _parts(value)
                                             if name[0] == _ENDED})
        return value

    def _assignment(self, node):
        target = node.target
        if isinstance(target, MemberAccess):
            _, value = self._values([target.object, node.value])
            self._replace((_FIELD, target.member))
            self._take(target.member, value, node.value)
            return None if value is None else frozenset({((_FIELD, target.member), PLACE)})
        holder, value = self._holder(target), self.run(node.value)
        if holder is None:
            return value
        self._replace(holder)
        self._bind(holder, value, keeps=holder in self.lasting)
        return None if value is None else frozenset({(holder, PLACE)})

    def _if(self, node):
        self.run(node.condition)
        return _one_of(self._either(lambda: self._block(node.body),
                                    lambda: self._block(node.else_body or ())))

    def _switch(self, node):
        self._values([node.expr, *(case for case, _ in node.cases)])
        bodies = [*(body for _, body in node.cases), node.default_body or ()]
        return _one_of(self._either(*(lambda body=body: self._block(body) for body in bodies)))

    def _for(self, node):
        self.run(node.start)
        return self._loop([node.end, node.step, *node.body])

    def _for_in(self, node):
        array, outer = self.run(node.iterable), self.references
        self.references |= {((id(node), node.var), name) for name, kind in _parts(array)
                            if kind is PLACE}
        self.waiting.append(array)
        value = self._loop(node.body)
        self.waiting.pop()
        self.references = outer
        return value

    def _while(self, node):
        return self._loop([node.condition, *node.body])

    def _leave(self, node):
        self.leaving.append(self.shared)

    def _call(self, node):
        gen, callee = self.gen, node.callee
        targets = gen._wide_callable_args(node)
        if targets:
            return _one_of(self._either(*(
                lambda info=info, bound=bound: self._function(info, bound)
                for info, bound in targets)))
        given = [*node.args, *node.kwargs.values()]
        if not isinstance(callee, MemberAccess):
            self._values(given)
            return None
        owner, member = callee.object, callee.member
        namespace = (owner.name if isinstance(owner, Identifier)
                     and self._holder(owner) is None else None)
        if namespace == "request":
            return self._request(node, given)
        if member == "new" and namespace in gen._udt_defs:
            names = [field.name for field in gen._udt_defs[namespace] or ()]
            fields = [*names[:len(node.args)], *node.kwargs]
            for field, value, actual in zip(fields, self._values(given), given):
                self._take(field, value, actual)
            return None
        values = self._values(given if namespace else [owner, *given])
        receiver = values[0] if values else None
        if receiver is None:
            return frozenset() if self._makes_array(node) else None
        if member in COLLECTION_MUTATING_METHODS:
            self._write(receiver)
        if member in ("concat", "slice"):
            shares = gen._uses_array_slice_views
            if member == "slice" and shares and self.varip_arrays:
                # What stays must not share its elements with a window that goes back
                # then, or the other way round. Only names tell the two apart.
                raise _Missed
            return frozenset((name, SHARED if shares and kind is not COPY else COPY)
                             for name, kind in receiver)
        made = array_result_spec(member, _ANY_ARRAY)
        return frozenset() if made is not None and made.kind == "array" else None

    def _makes_array(self, node):
        """Whether a built-in call without an array of its own gives a new one:
        ``array.from``, ``str.split``, a row of a matrix, the keys of a map."""
        if id(node) not in self.makes:
            try:
                spec = self.gen._type_spec_from_expr(node)
            except Exception as error:  # The emitter reports it at its place.
                if getattr(error, "limit", False):
                    raise
                spec = None
            self.makes[id(node)] = spec is not None and spec.kind == "array"
        return self.makes[id(node)]

    def _request(self, node, given):
        """A request has bars of its own, which share no array with the chart's.
        It holds the array that it gives until its next value, so it is one of
        the names. The arrays of a finer timeframe are new on every bar."""
        outer = self.shared, self.waiting
        self.shared, self.waiting = {}, []
        values = self._values(given)
        self.shared, self.waiting = outer
        if node.callee.member == "security_lower_tf":
            arrays = (node.annotations or {}).get("lower_tf_tuple_element_types")
            return (frozenset(),) * len(arrays) if arrays else frozenset()
        payload = self.gen._security_payload_node(node)
        for value, actual in zip(values, given):
            if actual is payload and isinstance(value, tuple):
                return tuple(None if part is None else frozenset({((id(node), index), PLACE)})
                             for index, part in enumerate(value))
        return frozenset({((id(node), 0), PLACE)}) if self._makes_array(node) else None

    def _function(self, info, bound):
        """The call of ``info`` with the arguments ``bound``."""
        gen, node = self.gen, info.node
        values = self._values([actual for _, actual in bound])
        names = [(self.methods.get(info.name, id(node)), name) for name in node.params]
        series = gen.ctx.func_series_vars.get(info.name, ())
        outer = self.references, self.body
        for (index, _), value in zip(bound, values):
            if index >= len(names):
                continue
            # An array parameter is a C++ reference, unless the function reads
            # its past or it can be missing.
            refers = (names[index][1] not in series
                      and (info.name, index) not in gen._array_ids.parameters)
            if refers:
                self.references |= {(names[index], name) for name, kind in _parts(value)
                                    if kind is PLACE and name[0] == _FIELD}
            self._bind(names[index], value, reference=refers)
        begins = (id(node), frozenset(self.shared.items()), self.references,
                  tuple(value is not None for value in values),
                  frozenset(part for value in self.waiting for part in _parts(value)
                            if part[1] is COPY))
        if begins not in self.calls:
            if len(self.calls) >= _MOST_WALKS:
                raise _Missed
            self._check_time(node.loc)
            self.calls[begins] = self.shared, None  # For a call of itself.
            self.body = node.body
            value = _one_of([self._block(node.body, names)])
            self.calls[begins] = self.shared, value
        self.shared, value = self.calls[begins]
        self.references, self.body = outer
        return value


_VISITS = {
    Assignment: _Walk._assignment,
    BinOp: _Walk._binary,
    BreakStmt: _Walk._leave,
    ContinueStmt: _Walk._leave,
    ExprStmt: _Walk._expression,
    ForInStmt: _Walk._for_in,
    ForStmt: _Walk._for,
    FuncCall: _Walk._call,
    Identifier: _Walk._name,
    IfStmt: _Walk._if,
    MemberAccess: _Walk._member,
    Subscript: _Walk._past,
    SwitchStmt: _Walk._switch,
    Ternary: _Walk._choice,
    TupleAssign: _Walk._tuple_declaration,
    TupleLiteral: _Walk._tuple,
    VarDecl: _Walk._declaration,
    WhileStmt: _Walk._while,
}


def can_replace_arrays(gen, lines) -> bool:
    """Whether ``lines`` can give a name another array, by themselves or in a
    function of the script."""
    for line in lines:
        for node, _ in iter_ast_nodes(line):
            if isinstance(node, FuncCall) and gen._wide_callable_args(node):
                return True
            if isinstance(node, Assignment) and node.op == ":=":
                spec = gen._type_spec_from_expr(node.target)
                if spec is not None and spec.kind == "array":
                    return True
    return False


def _changes_array(node, fields) -> bool:
    """Whether ``node`` changes a collection, gives a field another array, or is
    a loop that gives a name it goes over another value."""
    if isinstance(node, FuncCall):
        return (isinstance(node.callee, MemberAccess)
                and node.callee.member in COLLECTION_MUTATING_METHODS)
    if isinstance(node, Assignment):
        return isinstance(node.target, MemberAccess) and node.target.member in fields
    if not isinstance(node, ForInStmt):
        return False
    names = {part.name for part, _ in iter_ast_nodes(node.iterable)
             if isinstance(part, Identifier)}
    return any(isinstance(part, Assignment) and isinstance(part.target, Identifier)
               and part.target.name in names
               for line in node.body for part, _ in iter_ast_nodes(line))


def arrays_have_names(gen) -> bool:
    """Whether a copy of an array has to be one more name of it in the C++ of
    this script, because a change of the array would miss the copy."""
    # A copied object gives each nullable field a second name. These fields
    # use the array's own bar boundary instead of the retained field manager.
    if any(record in gen._copied_types for record, _ in gen._array_ids.fields):
        return True
    walk = _Walk(gen)
    if not any(_changes_array(node, walk.fields) for node, _ in iter_ast_nodes(gen.ctx.ast)):
        return False
    # The emitter works this out for itself once it knows every name.
    bar_local = getattr(gen, "_udt_bar_local_cache", None)
    try:
        while True:
            before, walk.references = walk.shared, frozenset()
            for line in gen.ctx.ast.body:
                walk.run(line)
            if not gen._varip_holds_arrays():
                return False
            # The bar's next calculation begins with the names that stay.
            walk.shared = _joined(before, {
                pair: copied for pair, copied in walk.shared.items()
                if all(name in walk.staying or name[0] == _FIELD for name in pair)})
            if walk.shared == before:
                return False
            walk._check_time()
    except (_Missed, RecursionError):
        return True
    finally:
        gen._udt_bar_local_cache = bar_local
