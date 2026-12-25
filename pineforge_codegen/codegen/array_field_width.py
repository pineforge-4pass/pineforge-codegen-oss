"""Keep connected Pine integer arrays in one C++ element type."""

from dataclasses import dataclass, field

from ..array_binding import DEFINED_ELEMENT, array_from_element_type, element_in_every_call
from ..ast_nodes import (
    Assignment, BinOp, ExprStmt, ForInStmt, ForStmt, FuncCall, FuncDef,
    Identifier, IfStmt, MemberAccess, MethodDef, Subscript, SwitchStmt,
    Ternary, TupleAssign, UnaryOp, VarDecl, WhileStmt,
)
from ..binding_memo import BindingMemo
from ..block_locals import decl_key
from ..collection_history import history_annotation
from ..signatures import method_result
from ..symbols import PineType, TypeSpec


@dataclass
class ArrayWidths:
    gen: object = None
    wide: set = field(default_factory=set)
    floating: set = field(default_factory=set)
    converted_requests: set = field(default_factory=set)
    nodes: dict = field(default_factory=dict)
    names: dict = field(default_factory=dict)
    specs: dict = field(default_factory=dict)
    name_specs: dict = field(default_factory=dict)
    bindings: dict = field(default_factory=dict)
    elements: dict = field(default_factory=dict)
    made_of: dict = field(default_factory=dict)  # ``_lists_by_call``

    def element_type(self, slots):
        slots = self._of_this_call(slots)
        if not self.wide.isdisjoint(slots):
            return "int64"
        if not self.floating.isdisjoint(slots):
            return "float"
        return None

    def _of_this_call(self, slots):
        """``slots`` without the lists that hold no whole numbers in the copy of
        a function that is being written: each call hands it a list of its own."""
        made = self.made_of.get(getattr(self.gen, "_param_specs_owner", None))
        if not made or getattr(self.gen, "_int_width_scan_depth", 0):
            return slots
        specs = self.gen._current_func_param_specs
        return set(slots).difference(*(
            lists for name, lists in made.items()
            if name in specs and not _int_array(specs[name], include_wide=True)))

    def widen(self, spec, slots):
        if _int_array(spec) and (element := self.element_type(slots)):
            return TypeSpec.array(TypeSpec.primitive(element))
        return spec


def prepare_array_widths(gen):
    """Specialize an entire connected component, never convert its references.

    A field is keyed by its resolved record type, not its spelling. All
    instances share that layout. Copies need the same element type too, but
    this pass does not change their ownership or lifetime. Unconnected arrays
    containing only small integers retain their original C++. Declarations
    and their authored reads share a storage identity; spelling alone never
    connects two lexical arrays. Declaration, constructor, parameter, result,
    tuple and history types all consume this plan.
    """
    result = ArrayWidths(gen)
    # Type queries made by scalar provenance can see the growing answer.
    gen._array_widths = result
    fields = {
        (type_name, name)
        for type_name, specs in gen._udt_field_type_specs.items()
        for name, spec in specs.items()
        if _int_array(spec)
    }
    nodes = []
    declarations = {}
    declarations_by_id = {}
    declaration_keys = {}
    chosen_keys = {}  # of the names of a tuple that an ``if`` or a ``switch`` chooses
    block_declarations = {}
    parameter_keys = {
        (info.name, name)
        for info in gen.ctx.func_infos if info.node is not None
        for name in info.node.params
    }
    for stmt in gen.ctx.ast.body:
        if not isinstance(stmt, (FuncDef, MethodDef)):
            nodes.extend((child, None) for child in gen._walk_ast(stmt))
    for info in gen.ctx.func_infos:
        if info.node is not None:
            nodes.extend((child, info) for child in gen._walk_ast_list(info.node.body))
    if (not fields
            and not any(_int_array(spec, include_wide=True)
                        for spec in gen._collection_types.values())
            and not any(isinstance(node, FuncCall)
                        # A map gives its keys and its values, a matrix its rows.
                        and (gen._resolve_callee(node.callee)[1] in ("array", "map", "matrix")
                             or _integer_lower_tf_array(node)
                             or _integer_lower_tf_elements(node))
                        for node, _owner in nodes)):
        return result
    # The names of a request's tuple whose arrays hold whole numbers.
    lower_tf_names = set()
    for node, owner in nodes:
        if isinstance(node, VarDecl):
            key = (owner.name if owner else "", node.name)
            declarations[key] = node
            declaration_keys.setdefault(key, set()).add(
                ("declaration", id(node), node.name))
            declarations_by_id[id(node)] = (node, owner)
        elif isinstance(node, TupleAssign):
            declarations_by_id[id(node)] = (node, owner)
            lower_tf_names.update(
                ("declaration", id(node), node.names[index])
                for index in _integer_lower_tf_elements(node.value)
                if index < len(node.names))
            written = gen._tuple_literals(node.value, owner)[0]
            for index, name in enumerate(node.names):
                element = gen._tuple_element_value(node.value, index, owner)
                if name and name != "_" and (element is not None or written):
                    key = (owner.name if owner else "", name)
                    if element is not None:
                        declarations[key] = element
                    keys = declaration_keys if element is not None else chosen_keys
                    keys.setdefault(key, set()).add(("declaration", id(node), name))
        elif isinstance(node, (ForStmt, ForInStmt)):
            declarations_by_id[id(node)] = (node, owner)
        bodies = []
        if isinstance(node, (ForStmt, ForInStmt, WhileStmt)):
            bodies.append((id(node), node.body))
        elif isinstance(node, IfStmt):
            bodies.extend((id(body), body) for body in (node.body, node.else_body))
        elif isinstance(node, SwitchStmt):
            bodies.extend((id(body), body) for _condition, body in node.cases)
            bodies.append((id(node.default_body), node.default_body))
        for block_id, body in bodies:
            for child in body:
                if isinstance(child, VarDecl):
                    block_declarations[(block_id, child.name)] = child
    for key, chosen in chosen_keys.items():
        declaration_keys.setdefault(key, chosen)

    def binding(name, owner, expr=None):
        scope = owner.name if owner else ""
        resolved = gen.ctx.identifier_decl_bindings.get(id(expr))
        if resolved is not None and resolved[0] in declarations_by_id:
            return ("declaration", *resolved)
        if owner and name in owner.node.params:
            return "name", scope, name
        candidates = declaration_keys.get((scope, name), ())
        if len(candidates) == 1:
            return next(iter(candidates))
        return "name", "", name

    def declaration(expr, owner):
        resolved = gen.ctx.identifier_decl_bindings.get(id(expr))
        if resolved is not None and resolved[0] in declarations_by_id:
            decl, lexical_owner = declarations_by_id[resolved[0]]
            if isinstance(decl, TupleAssign):
                return part_of(decl, decl.names.index(expr.name), lexical_owner), lexical_owner
            return decl, lexical_owner
        scope = owner.name if owner else ""
        if owner and expr.name in owner.node.params:
            return None, owner
        if (scope, expr.name) in declarations:
            return declarations[(scope, expr.name)], owner
        return declarations.get(("", expr.name)), None

    def parts_of(node, index, owner):
        """What this part of a tuple declaration can be, each with its function."""
        return [(literal.elements[index], holder)
                for literal, holder in gen._tuple_literals(node.value, owner)[0]
                if index < len(literal.elements)]

    def part_of(node, index, owner):
        """The one that tells its type: of those that an ``if`` or a ``switch``
        chooses from, the first array of whole numbers."""
        part = gen._tuple_element_value(node.value, index, owner)
        return part or specs_by_binding.read(
            ("part", id(node), index), lambda: next(
                (part for part in parts_of(node, index, owner)
                 if _int_array(spec_of(*part), include_wide=True)), None))

    def called(callee):
        """The function and its namespace. The member names a method, also on
        a receiver that is itself a call, a selection or a history read."""
        fn, ns = gen._resolve_callee(callee)
        return fn or getattr(callee, "member", None), ns

    results = {}
    for (name, _copy), kind in gen.ctx.func_callsite_return_types.items():
        results.setdefault(name, set()).add(kind.value)

    def spec_of(expr, owner):
        if isinstance(expr, Identifier):
            name = binding(expr.name, owner, expr)
            if name in lower_tf_names:
                return TypeSpec.array(TypeSpec.primitive("int64"))
            decl, lexical_owner = declaration(expr, owner)
            if owner and decl is None and expr.name in owner.node.params:
                index = owner.node.params.index(expr.name)
                specs = owner.param_type_specs
                return _in_every_copy(
                    specs[index] if index < len(specs) else None,
                    {kind.value for kind in gen._given_types(owner.name, index)})
            if decl is not None:
                key = name, id(lexical_owner)
                return specs_by_binding.read(
                    key, lambda: declared_spec(decl, lexical_owner, expr.name))
        if isinstance(expr, UnaryOp):
            return (TypeSpec.primitive("bool") if expr.op == "not"
                    else spec_of(expr.operand, owner))
        if isinstance(expr, BinOp):
            if expr.op in {"==", "!=", "<", ">", "<=", ">=", "and", "or"}:
                return TypeSpec.primitive("bool")
            operands = [spec_of(arg, owner) for arg in (expr.left, expr.right)]
            if all(spec is not None and spec.kind == "primitive" for spec in operands):
                names = {spec.name for spec in operands}
                if names <= {"int", "int64", "float"}:
                    return TypeSpec.primitive(
                        "float" if expr.op == "/" or "float" in names
                        else "int64" if "int64" in names else "int")
                if expr.op == "+" and names == {"string"}:
                    return TypeSpec.primitive("string")
            return None
        if isinstance(expr, MemberAccess):
            if gen._expr_is_int64_builtin(expr):
                return TypeSpec.primitive("int")
            record = spec_of(expr.object, owner)
            if record is not None and record.kind == "udt":
                return gen._udt_field_type_specs.get(record.name, {}).get(expr.member)
            return None
        if isinstance(expr, Subscript):
            return spec_of(expr.object, owner)
        if isinstance(expr, FuncCall):
            fn, ns = called(expr.callee)
            if _integer_lower_tf_array(expr):
                return TypeSpec.array(TypeSpec.primitive("int"))
            if ns in gen._udt_defs and fn == "new":
                return TypeSpec.udt(ns)
            if isinstance(expr.callee, Identifier) and fn in {"int", "float", "bool", "string"}:
                return TypeSpec.primitive(fn)
            if gen._expr_is_int64_builtin(expr):
                return TypeSpec.primitive("int")
            if (fn, ns) == ("security", "request"):
                asked = spec_of(gen._security_payload_node(expr), owner)
                if _int_array(asked, include_wide=True):
                    return asked
            if ns == "array" and fn == "from" and expr.args:
                # Width planning can see only part of a lexical scope. Keep
                # the known elements so a later wide integer still seeds it.
                known = [(arg, spec) for arg in expr.args
                         if (spec := gen._listed_element_spec(
                             arg, spec_of(arg, owner)
                             or gen._array_from_element_spec(arg))) is not None]
                if known:
                    element = element_in_every_call(expr, array_from_element_type(known))
                    if owner and element == TypeSpec.primitive("float"):
                        # A copy that is given whole numbers alone cannot tell.
                        expr.annotations = {**(expr.annotations or {}), DEFINED_ELEMENT: element}
                    return TypeSpec.array(element)
            callees = gen._wide_callable_args(expr)
            if callees:
                info = callees[0][0]
                if _int_array(info.return_type_spec, include_wide=True):
                    # That of the first call. This one can give another list.
                    return gen._own_result_spec(info, expr) or info.return_type_spec
                first = info.return_type_spec or TypeSpec.primitive(info.return_type.value)
                if owner and _in_every_copy(first, results.get(info.name, ())) != first:
                    return TypeSpec.primitive("float")
                if info.return_type_spec is not None:
                    return info.return_type_spec
                if info.udt_return_type:
                    return TypeSpec.udt(info.udt_return_type)
            elif _int_array(places := method_result("array", fn)):
                # The places of a sorted array are whole numbers, whatever the
                # array holds. Its own type can be unknown to a scan.
                return places
            if fn in {"copy", "slice", "concat"} | gen._WIDE_ARRAY_ELEMENT_READS:
                receiver = None
                if ns == "array":
                    key = "id1" if fn == "concat" else "id"
                    receiver = expr.args[0] if expr.args else expr.kwargs.get(key)
                elif isinstance(expr.callee, MemberAccess):
                    receiver = expr.callee.object
                receiver_spec = spec_of(receiver, owner)
                if _int_array(receiver_spec, include_wide=True):
                    return (receiver_spec.element if fn in gen._WIDE_ARRAY_ELEMENT_READS
                            else receiver_spec)
            for info, _bound in gen._possible_callable_args(expr):
                if _int_array(info.return_type_spec, include_wide=True):
                    return info.return_type_spec
        spec = gen._type_spec_from_expr(expr) if expr is not None else None
        if spec is None and isinstance(expr, (Ternary, IfStmt, SwitchStmt)):
            # Every value of a selection is an array when one is.
            arm = spec_of(next(gen._chosen_values(expr), None), owner)
            return arm if _int_array(arm, include_wide=True) else None
        return spec

    def declared_spec(decl, owner, name):
        if isinstance(decl, tuple):
            return spec_of(*decl)
        if isinstance(decl, ForStmt):
            family = gen.ctx.for_counter_types.get(id(decl.start))
            return TypeSpec.primitive("float" if family == PineType.FLOAT else "int")
        if isinstance(decl, ForInStmt):
            iterable = spec_of(decl.iterable, owner)
            if iterable is not None and iterable.kind == "array":
                return (TypeSpec.primitive("int")
                        if decl.vars and name == decl.vars[0] else iterable.element)
            if iterable is not None and iterable.kind == "map" and decl.vars:
                return iterable.key if name == decl.vars[0] else gen._held_type_spec(iterable)
            if iterable is not None and iterable.kind == "matrix":
                return (TypeSpec.primitive("int") if decl.vars and name == decl.vars[0]
                        else TypeSpec.array(gen._held_type_spec(iterable)))
            return None
        return gen._type_spec_from_hint_name(decl.type_hint) or spec_of(decl.value, owner)

    def slots(expr, owner):
        if isinstance(expr, ExprStmt):
            return slots(expr.expr, owner)
        if isinstance(expr, Assignment):
            return slots(expr.target, owner)
        if isinstance(expr, VarDecl):
            spec = (gen._type_spec_from_hint_name(expr.type_hint)
                    or spec_of(expr.value, owner))
            return ({("declaration", id(expr), expr.name)}
                    if _int_array(spec, include_wide=True) else set())
        if isinstance(expr, Ternary):
            return slots(expr.true_val, owner) | slots(expr.false_val, owner)
        if isinstance(expr, IfStmt):
            return tail(expr.body, owner) | tail(expr.else_body, owner)
        if isinstance(expr, SwitchStmt):
            result = tail(expr.default_body, owner)
            for _condition, body in expr.cases:
                result |= tail(body, owner)
            return result
        if not _int_array(spec_of(expr, owner), include_wide=True):
            return set()
        if isinstance(expr, Identifier):
            return {binding(expr.name, owner, expr)}
        if isinstance(expr, MemberAccess):
            record = spec_of(expr.object, owner)
            if record is not None and (record.name, expr.member) in fields:
                return {("field", record.name, expr.member)}
        if isinstance(expr, Subscript):
            return slots(expr.object, owner)
        if isinstance(expr, FuncCall):
            result = {("expression", id(expr))}
            connect(result, {("return", info.name)
                             for info, _bound in gen._possible_callable_args(expr)})
            if called(expr.callee) == ("security", "request"):
                # The chart gets the very array that the request asks for.
                connect(result, slots(gen._security_payload_node(expr), owner))
            return result
        return set()

    def tail(body, owner):
        return slots(body[-1], owner) if body else set()

    graph = {}
    passed = {}  # a list -> what the calls give that it is handed to
    seeds = []
    requested = []
    integer_targets = {("field", *key) for key in fields}
    wide = result.wide
    wide.update(lower_tf_names)

    def connect(left, right):
        for a in left:
            graph.setdefault(a, set()).update(right)
        for b in right:
            graph.setdefault(b, set()).update(left)

    def propagate(storage):
        pending = list(storage)
        while pending:
            for adjacent in graph.get(pending.pop(), ()):
                if adjacent not in storage:
                    storage.add(adjacent)
                    pending.append(adjacent)

    # The declarations and their lexical owners belong to this scan. Width
    # propagation below can change the types a later scan would see.
    specs_by_binding = BindingMemo()
    with gen._int_width_scan():
        for node, owner in nodes:
            node_slots = slots(node, owner)
            result.nodes[id(node)] = node_slots
            if node_slots:
                # A newly identified array can expose a wider element to
                # the fallback type query. Scalar reads add no such facts.
                specs_by_binding.answers.clear()
                spec = (gen._type_spec_from_hint_name(node.type_hint)
                        or spec_of(node.value, owner)
                        if isinstance(node, VarDecl) else spec_of(node, owner))
                if _int_array(spec, include_wide=True):
                    result.specs[id(node)] = spec
                    if not _int_array(spec):
                        # The keys and the values of a map and the rows of a
                        # matrix have 64 bits, whatever is in them.
                        wide.update(node_slots)
                        integer_targets.update(node_slots)
                        specs_by_binding.answers.clear()
            if isinstance(node, VarDecl):
                if node.type_hint:
                    integer_targets.update(node_slots)
                scope = owner.name if owner else ""
                key = (scope, node.name)
                if (key not in parameter_keys
                        and len(declaration_keys.get(key, ())) == 1):
                    result.names[key] = node_slots
                    if id(node) in result.specs:
                        result.name_specs[key] = result.specs[id(node)]
                # Persistent callable/block variables have a separate member
                # spelling; their class layout must use the same width.
                meta = gen.ctx.var_member_metadata_by_node.get(id(node))
                if meta is not None:
                    result.names.setdefault(("", meta[1]), set()).update(node_slots)
                    if id(node) in result.specs:
                        result.name_specs[("", meta[1])] = result.specs[id(node)]
            if history_annotation(node) is not None or isinstance(node, Ternary):
                # What a marked choice can give is one variable, and C++ gives
                # both values of ``c ? a : b`` one type.
                connect(node_slots, node_slots)
            if isinstance(node, (VarDecl, Assignment)):
                connect(node_slots, slots(node.value, owner))
            elif isinstance(node, TupleAssign):
                for index, name in enumerate(node.names):
                    named = name and name != "_"
                    target = {("declaration", id(node), name) if named
                              else ("part", id(node), index)}
                    # C++ gives a part one type in all the tuples that an
                    # ``if`` or a ``switch`` chooses from.
                    for part in parts_of(node, index, owner):
                        connect(target, slots(*part))
                    element = part_of(node, index, owner) if named else None
                    if element is not None:
                        spec = spec_of(*element)
                        if _int_array(spec, include_wide=True):
                            result.bindings[(id(node), name)] = (spec, target)
                            key = (owner.name if owner else "", name)
                            if (key not in parameter_keys
                                    and declaration_keys.get(key) == target):
                                result.names[key] = target
                                result.name_specs[key] = spec
            if not isinstance(node, FuncCall):
                continue
            fn, ns = called(node.callee)
            for info, bound in gen._possible_callable_args(node):
                for index, actual in bound:
                    if index < len(info.param_type_specs) and _int_array(
                            info.param_type_specs[index], include_wide=True):
                        key = (info.name, info.node.params[index])
                        parameter = ("name", *key)
                        given = slots(actual, owner)
                        connect({parameter}, given)
                        for slot in given:
                            passed.setdefault(slot, set()).update(node_slots)
                        declared = gen.ctx.func_declared_param_type_specs.get(info.name, ())
                        if index < len(declared) and _int_array(declared[index]):
                            integer_targets.add(parameter)
                        if key not in declaration_keys:
                            result.names.setdefault(key, set()).add(parameter)
            if gen._wide_callable_args(node):
                continue
            if _integer_lower_tf_array(node):
                # The request evaluator and the chart call share the payload
                # node. Its intrabar writes feed the same array as the caller.
                payload = gen._security_payload_node(node)
                connect(node_slots, {("lower_tf", id(payload))})
                requested.append((node, payload, owner))
            if ns in gen._udt_defs and fn == "new":
                for index, field in enumerate(gen._udt_defs[ns]):
                    if (ns, field.name) not in fields:
                        continue
                    actual = (node.args[index] if index < len(node.args)
                              else node.kwargs.get(field.name, field.default))
                    connect({("field", ns, field.name)}, slots(actual, owner))
            receiver = None
            if ns == "array":
                key = "id1" if fn == "concat" else "id"
                receiver = node.args[0] if node.args else node.kwargs.get(key)
            elif isinstance(node.callee, MemberAccess):
                receiver = node.callee.object
            if fn in gen._WIDE_ARRAY_ELEMENT_READS:
                result.elements[id(node)] = slots(receiver, owner)
                specs_by_binding.answers.clear()
            if fn in gen._ARRAY_ELEMENT_WRITERS:
                functional, method = gen._ARRAY_ELEMENT_WRITERS[fn]
                index = functional if ns == "array" else method
                value = (node.args[index] if index < len(node.args)
                         else node.kwargs.get("value"))
                seeds.append((slots(receiver, owner), value, owner))
            if fn in {"copy", "slice", "concat"}:
                connect(node_slots, slots(receiver, owner))
                if fn == "concat":
                    index = 1 if ns == "array" else 0
                    other = (node.args[index] if index < len(node.args)
                             else node.kwargs.get("id2"))
                    connect(node_slots, slots(other, owner))
            if ns == "array" and fn in {"new", "new_int", "from"}:
                values = (node.args if fn == "from" else
                          [node.args[1] if len(node.args) > 1
                           else node.kwargs.get("initial_value")])
                # Finding the constructor's slots already inspected every value.
                seeds.extend((node_slots, value, owner) for value in values)
        for info in gen.ctx.func_infos:
            if info.node is not None and _int_array(info.return_type_spec, include_wide=True):
                connect({("return", info.name)}, tail(info.node.body, info))
        for type_name, decl_fields in gen._udt_defs.items():
            for field in decl_fields:
                if (type_name, field.name) in fields:
                    connect({("field", type_name, field.name)}, slots(field.default, None))

    # An element needs the same width as a scalar receiving that value.
    # Copies and parameters share the element type through the graph.
    with gen._int_width_scan():
        before = None
        while len(wide) != before:
            # Scalar reads and returns obtain their width from an array's
            # element, whose own can be known only now.
            gen._forget_int_widths()
            before = len(wide)
            for storage, value, owner in seeds:
                if storage and (
                        gen._widen_int_slot("int", value, owner) == "int64_t"
                        or value is not None and decl_key(value) in gen._wide_stores):
                    wide.update(storage)
            for _call, payload, owner in requested:
                if gen._requested_in_64_bits(payload, owner):
                    wide.add(("lower_tf", id(payload)))
            propagate(wide)

    # Pine integer arithmetic can feed a double accumulator. Once the
    # widths are known, let inferred arrays and their aliases use its type.
    for call, payload, _owner in requested:
        slot = ("lower_tf", id(payload))
        kind = (call.annotations or {}).get("lower_tf_element_pine_type")
        if gen._lower_tf_element_cpp_type(payload, kind) == "double":
            result.floating.add(slot)
        else:
            integer_targets.add(slot)
    propagate(result.floating)
    # An explicit integer array or another integer accumulator needs an
    # integer result. Convert at the read, keeping the accumulator intact.
    # The chart needs 64 bits: a present result can equal the int32 na.
    pinned = result.floating & integer_targets
    if pinned:
        propagate(pinned)
        result.converted_requests = {
            id(call) for call, payload, _owner in requested
            if ("lower_tf", id(payload)) in pinned
        }
        wide.update(slot for slot in pinned if slot[0] != "lower_tf")
        result.floating.difference_update(pinned)

    # Captured declarations are used directly for persistent member layout,
    # tuple inference and lexical overlays; specialize these private copies.
    # What has another type in another call gets it where that call is written.
    result.made_of = _lists_by_call(gen, nodes, graph, passed)
    by_call = {slot for made in result.made_of.values()
               for lists in made.values() for slot in lists}
    result.bindings = {
        key: result.widen(spec, storage)
        for key, (spec, storage) in result.bindings.items()
        if result.element_type(storage) and by_call.isdisjoint(storage)
    }
    for node_id, spec in gen._callable_collection_bindings.items():
        storage = result.nodes.get(node_id, ())
        if not by_call.isdisjoint(storage):
            continue
        if result.element_type(storage):
            spec = result.specs.get(node_id, spec)
        gen._callable_collection_bindings[node_id] = result.widen(spec, storage)
    for owner, specs in gen._func_collection_types.items():
        for name, spec in specs.items():
            storage = result.names.get((owner, name), ())
            if result.element_type(storage):
                spec = result.name_specs.get((owner, name), spec)
            specs[name] = result.widen(spec, storage)
    for block_id, specs in gen._block_collection_types.items():
        for name, spec in specs.items():
            decl = block_declarations.get((block_id, name))
            storage = result.nodes.get(id(decl), ())
            if not by_call.isdisjoint(storage):
                continue
            if result.element_type(storage):
                spec = result.specs.get(id(decl), spec)
            specs[name] = result.widen(spec, storage)
    # Chart blocks lack callable collection metadata. Open the same lexical
    # overlay for a widened local so its registry cannot escape into a later
    # sibling block that happens to reuse the spelling.
    for (block_id, name), decl in block_declarations.items():
        storage = result.nodes.get(id(decl), ())
        if result.element_type(storage) and by_call.isdisjoint(storage):
            gen._block_collection_types.setdefault(block_id, {})[name] = result.widen(
                result.specs[id(decl)], storage)
    gen._forget_int_widths()
    return result


def _lists_by_call(gen, nodes, graph, passed):
    """Function -> its parameter -> the lists it makes of that one, which is
    among them, for each parameter that gets whole numbers in one call and
    another list in the next."""
    ctx, handed = gen.ctx, {}
    for (name, _site), specs in ctx.func_callsite_param_specs.items():
        handed.setdefault(name, []).append(specs)
    for (_owner, _types, call), specs in ctx.func_value_call_edges.items():
        name = ctx.func_call_cs_map.get(
            call, (ctx.func_inherited_call_names.get(call),))[0]
        handed.setdefault(name, []).append(specs)
    written_in = {id(node): owner.name for node, owner in nodes if owner is not None}
    result = {}
    for info in ctx.func_infos:
        for index, name in enumerate(info.node.params if info.node is not None else ()):
            parameter = ("name", info.name, name)
            if parameter not in graph or all(
                    specs[index] is None or _int_array(specs[index], include_wide=True)
                    for specs in handed.get(info.name, ()) if index < len(specs)):
                continue
            lists = result.setdefault(info.name, {})[name] = {parameter}
            pending = [parameter]
            while pending:
                slot = pending.pop()
                for other in graph.get(slot, set()) | passed.get(slot, set()):
                    if other not in lists and written_in.get(other[1]) == info.name:
                        lists.add(other)
                        pending.append(other)
    return result


def timestamp_array_fields(gen):
    """Resolved field layouts specialized by the shared storage plan."""
    return {(slot[1], slot[2]) for slot in gen._array_widths.wide
            if slot[0] == "field"}


def _in_every_copy(first, kinds):
    """``first``, the type that the first call of a function hands over or gets
    back. Where the calls have a whole number and something else (``kinds``),
    no list of whole numbers can be made of it: each copy of the function makes
    a list of its own, and decimals have room for whole numbers."""
    if "int" in kinds and not {"float", "bool", "string", "color"}.isdisjoint(kinds):
        return TypeSpec.primitive("float")
    return first


def _int_array(spec, include_wide=False):
    return (spec is not None and spec.kind == "array"
            and spec.element is not None and spec.element.kind == "primitive"
            and (spec.element.name == "int"
                 or (include_wide and spec.element.name == "int64")))


def _integer_lower_tf_array(call):
    annotations = call.annotations or {}
    return (annotations.get("lower_tf_element_pine_type") == PineType.INT
            and not annotations.get("lower_tf_tuple_element_types"))


def _integer_lower_tf_elements(call):
    """The places of a request's tuple whose arrays hold whole numbers."""
    types = (call.annotations or {}).get("lower_tf_tuple_element_types", ())
    return [index for index, kind in enumerate(types) if kind == PineType.INT]
