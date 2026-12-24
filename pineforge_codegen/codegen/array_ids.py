"""Select storage for array IDs, by binding rather than by spelling."""

from collections import defaultdict
from dataclasses import dataclass, field

from ..ast_nodes import (
    Assignment, FuncCall, Identifier, IfStmt, MemberAccess, NaLiteral, SwitchStmt, Ternary,
    TupleLiteral, VarDecl,
)
from ..collection_history import history_annotation, literal_offset
from ..errors import Phase
from ..limits import iter_ast_nodes
from ..symbols import TypeSpec


@dataclass
class ArrayIDs:
    bindings: dict[tuple[int, str], TypeSpec] = field(default_factory=dict)
    members: dict[str, TypeSpec] = field(default_factory=dict)
    parameters: dict[tuple[str, int], TypeSpec] = field(default_factory=dict)
    returns: dict[str, TypeSpec] = field(default_factory=dict)
    fields: set[tuple[str, str]] = field(default_factory=set)
    expressions: dict[int, TypeSpec] = field(default_factory=dict)
    references: bool = False

    def __bool__(self):
        return bool(self.bindings or self.parameters or self.returns or self.fields
                    or self.expressions)


def _request_can_be_na(node) -> bool:
    """A request for an array gives na where its timeframe is too large, if it asks for that."""
    return bool((getattr(node, "annotations", None) or {}).get("lower_tf_can_be_na"))


def plan_array_ids(gen):
    """Follow values across selections, calls and writes, never through elements.

    Types can be learned at either end of a binding. Missingness only travels
    in the direction of the assignment: a live array handed to a nullable
    parameter can keep its ordinary storage. The array name pass takes care
    of sharing when the callee writes through that name.
    """
    result = ArrayIDs()
    nodes = [part for part, _ in iter_ast_nodes(gen.ctx.ast)]
    result.references = any((history_annotation(node) or {}).get("use") == "reference"
                            or _request_can_be_na(node) for node in nodes)
    if not (result.references or gen._udt_field_type_specs or any(
            isinstance(node, NaLiteral)
            or isinstance(node, Identifier) and node.name == "na"
            or isinstance(node, IfStmt) and not node.else_body
            or isinstance(node, SwitchStmt) and not node.default_body
            or (node.annotations or {}).get("param_defaults")
            for node in nodes)):
        return result
    values, _ = gen._int_binding_inventory()
    specs = {}
    receivers = defaultdict(list)
    sources = defaultdict(list)
    needed = set()
    params = {}
    returns = {}
    records = {}
    choices = {}

    def remember(slot, spec):
        if spec is not None and spec.kind == "array":
            specs.setdefault(slot, spec)

    for node in nodes:
        if isinstance(node, VarDecl):
            if gen._budget is not None:
                gen._budget.check(node.loc, Phase.CODEGEN)
            key = id(node), node.name
            spec = (gen._type_spec_from_hint_name(node.type_hint)
                    or gen.ctx.var_member_type_specs_by_node.get(id(node))
                    or gen._callable_collection_bindings.get(id(node))
                    or gen._array_widths.specs.get(id(node)))
            if spec is None and id(node) in gen._direct_program_var_decl_nodes:
                spec = gen._collection_types.get(node.name)
            if spec is None:
                spec = gen._declared_types().get(key)
            remember(key, gen._array_widths.widen(
                spec, gen._array_widths.nodes.get(id(node), ())))
    for info in gen.ctx.func_infos:
        if info.node is None:
            continue
        for index, name in enumerate(info.node.params):
            slot = id(info.node), name
            params[slot] = info.name, index
            if index < len(info.param_type_specs):
                remember(slot, gen._array_param_spec(info, index, info.param_type_specs[index]))
        slot = ("return", info.name)
        returns[slot] = info
        remember(slot, gen._array_return_spec(info))
    for record, fields in gen._udt_field_type_specs.items():
        for name, spec in fields.items():
            if spec is not None and spec.kind == "array":
                slot = ("field", record, name)
                records[slot] = record, name
                remember(slot, gen._array_widths.widen(spec, {slot}))

    def field_slot(node, owner):
        obj = node.object
        holder = gen._declared_type_spec(obj) if isinstance(obj, Identifier) else None
        if (owner is not None and isinstance(obj, Identifier)
                and obj.name in owner.node.params and not gen._history_declaration(obj)):
            index = owner.node.params.index(obj.name)
            if index < len(owner.param_type_specs):
                holder = owner.param_type_specs[index]
        if holder is None:
            holder = gen._type_spec_from_expr(obj)
        if holder is not None and holder.kind == "udt":
            key = ("field", holder.name, node.member)
            if key in records:
                return key
        return None

    def source_slot(node, owner):
        if isinstance(node, Identifier):
            bound = gen.ctx.written_decl_bindings.get(id(node)) or gen._history_declaration(node)
            if bound is not None:
                return bound
            if owner is not None and node.name in owner.node.params:
                return id(owner.node), node.name
            binding = gen._int_value_binding(node, owner)
            if binding:
                return binding[0]
        elif isinstance(node, MemberAccess) and records:
            return field_slot(node, owner)
        elif isinstance(node, VarDecl):
            return id(node), node.name
        elif isinstance(node, Assignment):
            return source_slot(node.target, owner)
        return None

    def connect(origin, target):
        receivers[origin].append(target)
        sources[target].append(origin)

    def give(target, value, owner):
        if gen._budget is not None:
            gen._budget.check(getattr(value, "loc", None), Phase.CODEGEN)
        if gen._selection_node_is_na(value):
            needed.add(target)
            return
        annotation = history_annotation(value)
        if annotation and annotation["use"] == "reference":
            needed.add(target)
            remember(target, annotation["spec"])
            return
        if annotation and annotation["use"] == "copy" and literal_offset(value) == 0:
            # ``(a[0])[1]``: ``a[0]`` is the array of ``a``, missing where that is.
            give(target, value.object, owner)
            return
        if isinstance(value, FuncCall):
            if _request_can_be_na(value):
                needed.add(target)
            calls = gen._wide_callable_args(value)
            if calls:
                for info, _ in calls:
                    connect(("return", info.name), target)
            elif target not in specs:
                remember(target, gen._type_spec_from_expr(value))
            return
        if isinstance(value, (Ternary, IfStmt, SwitchStmt)):
            origin = ("choice", id(value))
            choices[origin] = value
        else:
            origin = source_slot(value, owner)
        if origin is not None:
            connect(origin, target)

    marked = set()
    for variable in gen._callable_histories:
        if variable.marked is not None and variable.kind == "array":
            key = variable.decl_node_id, variable.name
            marked.add(key)
            remember(key, variable.spec)
            give(key, variable.marked.object, gen._func_info_map.get(variable.owner))
    for key, writes in values.items():
        for value, owner in writes:
            give(key, value, owner)
    for key, info in returns.items():
        if info.node.body and not info.returns_tuple:
            give(key, gen._selection_terminal_expr(info.node.body), info)
    for node in nodes:
        owner = gen._int_value_owners.get(id(node))
        if isinstance(node, Ternary):
            choices["choice", id(node)] = node
        elif isinstance(node, TupleLiteral):
            for element in node.elements:
                give(("part", id(element)), element, gen._int_value_owners.get(id(element)))
        if isinstance(node, FuncCall):
            for arg in (*node.args, *node.kwargs.values(), getattr(node.callee, "object", None)):
                if isinstance(arg, (IfStmt, SwitchStmt)):
                    choices["choice", id(arg)] = arg
            for info, actuals in gen._wide_callable_args(node):
                for index, arg in actuals:
                    if arg is not None and index < len(info.node.params):
                        give((id(info.node), info.node.params[index]), arg, owner)
            if records and isinstance(node.callee, MemberAccess):
                fn, ns = gen._resolve_callee(node.callee)
                if fn == "new" and ns in gen._udt_defs:
                    for index, member in enumerate(gen._udt_defs[ns]):
                        key = ("field", ns, member.name)
                        arg = (node.args[index] if index < len(node.args)
                               else node.kwargs.get(member.name, member.default))
                        if key in records:
                            # An omitted reference field with no default starts as na.
                            give(key, arg, owner)
        elif isinstance(node, Assignment) and isinstance(node.target, MemberAccess):
            owner = gen._int_value_owners.get(id(node.target))
            if records and (key := field_slot(node.target, owner)) is not None:
                give(key, node.value, owner)

    # Only an if/switch read as a value can supply an implicit na. In
    # particular, "if condition: x := array.from(...)" does not clear x.
    visited = set()
    while choices:
        slot, node = choices.popitem()
        if slot in visited:
            continue
        visited.add(slot)
        if isinstance(node, Ternary):
            arms = (node.true_val, node.false_val)
        else:
            bodies = ((node.body, node.else_body) if isinstance(node, IfStmt)
                      else [*(body for _, body in node.cases), node.default_body])
            arms = (gen._selection_terminal_expr(body) for body in bodies)
        for arm in arms:
            give(slot, arm, gen._int_value_owners.get(id(arm)))

    pending = list(needed)
    while pending:
        for target in receivers.get(pending.pop(), ()):
            if target not in needed:
                needed.add(target)
                pending.append(target)

    # Resolve untyped slots from their neighbours, in declaration order.
    # Do not follow a function body again for each path to it.
    pending = list(specs)
    for key in pending:
        for other in (*receivers.get(key, ()), *sources.get(key, ())):
            if other in needed and other not in specs:
                specs[other] = specs[key]
                pending.append(other)
    for key, spec in specs.items():
        if key not in needed:
            continue
        if key in params:
            result.parameters[params[key]] = spec
        elif key in returns:
            result.returns[key[1]] = spec
        elif key in records:
            result.fields.add(records[key])
        elif key[0] in ("choice", "part"):
            result.expressions[key[1]] = spec
        elif key in values or key in marked:
            result.bindings[key] = spec
            meta = gen.ctx.var_member_metadata_by_node.get(key[0])
            if meta is not None:
                result.members[meta[1]] = spec
            elif (key not in marked and key[0] not in gen._callable_collection_binding_owners
                  and gen._writes_plain_member(*key)):
                result.members[key[1]] = spec
    return result
