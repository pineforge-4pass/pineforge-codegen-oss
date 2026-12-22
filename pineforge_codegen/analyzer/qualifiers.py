"""Qualifier evidence for bound call arguments, independent of storage.

Series<T> records history storage, not Pine's type qualifier. Reuse the
library linker's fixed-expression inventories, with declaration identities
from ValueBindings so a shadowed name cannot change another binding's proof.
An unknown expression supplies no evidence for a new refusal.
"""

from __future__ import annotations

from dataclasses import replace

from ..ast_nodes import (
    Assignment, BinOp, BoolLiteral, ColorLiteral, EnumDecl, ExprStmt,
    ForInStmt, ForStmt, FuncCall, FuncDef, Identifier, IfStmt, MemberAccess,
    MethodDef, NaLiteral, NumberLiteral, StringLiteral, Subscript, SwitchStmt,
    Ternary, TupleAssign, TupleLiteral, TypeDecl, UnaryOp, VarDecl, WhileStmt,
)
from ..diagnostic_codes import render_diagnostic
from ..errors import CompileError, Diagnostic, Level, Phase, SourceLocation
from ..library_inline import (
    _CONST_MEMBER_NAMESPACES, _PURE_CALL_NAMESPACES, _PURE_CALLS,
    _PURE_TIMEFRAME_CALLS, _SIMPLE_MEMBER_NAMESPACES,
)
from ..limits import iter_ast_nodes, syntax_children
from ..method_binding import MethodBindError, bind_method_call, inventory_method_signatures
from ..pine_spelling import expr_start
from ..security_contexts import (
    ScriptIndex, _request_args, _request_payload, is_chart_symbol, replace_nodes,
)
from ..signatures import STRATEGY_FUNCTIONS
from .diagnostics import DiagnosticsHelper
from .tables import BUILTIN_VARS
from .value_bindings import ValueBindings, _declared_names


_CONST, _INPUT, _SIMPLE, _SERIES = range(4)
_RANKS = {"const": _CONST, "input": _INPUT, "simple": _SIMPLE, "series": _SERIES}
_NAMES = tuple(_RANKS)
_LITERALS = (NumberLiteral, StringLiteral, BoolLiteral, ColorLiteral, NaLiteral)

# Parameter order is the positional order; names also bind keyword arguments.
# allow_entry_in's Pine base type is string; this table checks qualifiers only.
_BUILTIN_PARAMETERS = {
    "strategy.risk.allow_entry_in": (("value", "simple"),),
}

# What each strategy.risk rule is set from: its value and, for the two loss
# limits, the unit of that value. The engine's setters take no alert_message.
_RISK_RULE_ARGUMENTS = {
    "allow_entry_in": ("value",),
    "max_cons_loss_days": ("count",),
    "max_drawdown": ("value", "type"),
    "max_intraday_filled_orders": ("count",),
    "max_intraday_loss": ("value", "type"),
    "max_position_size": ("contracts",),
}
# Namespaces whose members no bar changes: constants, and what the run fixes
# before its first bar. Of session's and strategy's members only a few are such.
_FIXED_NAMESPACES = (
    _CONST_MEMBER_NAMESPACES | _SIMPLE_MEMBER_NAMESPACES | {"chart", "math", "dayofweek"}
)
_FIXED_MEMBERS = {
    "session": {"regular", "extended"},
    "strategy": {"account_currency", "cash", "fixed", "initial_capital", "long",
                 "percent_of_equity", "short"},
}


def _join(values):
    known = [value for value in values if value is not None]
    return max(known) if known else None


def _is_fixed_member(node, enums):
    """``node`` reads a member that holds its value from before the first bar."""
    if isinstance(node.object, MemberAccess):
        return (node.object.member in {"commission", "direction", "oca"}
                and ValueBindings.namespace_name(node.object.object) == "strategy")
    namespace = ValueBindings.namespace_name(node.object)
    if namespace in _FIXED_MEMBERS:
        return node.member in _FIXED_MEMBERS[namespace]
    return namespace in _FIXED_NAMESPACES or namespace in enums


def _is_pure_call(callee):
    """The result of a built-in call is as fixed as its arguments."""
    if isinstance(callee, Identifier):
        return callee.name in _PURE_CALLS or callee.name == "timestamp"
    if not isinstance(callee, MemberAccess):
        return False
    namespace = ValueBindings.namespace_name(callee.object)
    if namespace == "math":
        return callee.member not in {"random", "sum"}
    if namespace == "timeframe":
        return callee.member in _PURE_TIMEFRAME_CALLS
    return namespace in _PURE_CALL_NAMESPACES or namespace in {"color", "syminfo"}


def _is_series_declaration(node):
    return (node.annotations or {}).get("qualifier") == "series"


def risk_rule_setup(body, bindings, writes, is_scalar_input, budget=None):
    """The risk rules to set before the first bar, with the declarations
    their values are made of, in source order, and which of the declared
    names a script function or a block reads.

    A rule whose value takes a bar begins at its line; every other rule holds
    from the first bar on. Unlike qualifier diagnostics, setup needs positive
    evidence for every operand. Follow bound declarations, never a name or
    its default value.
    """
    enums = {stmt.name for stmt in body if isinstance(stmt, EnumDecl)}
    declarations = {
        id(stmt): stmt for stmt in body if isinstance(stmt, (VarDecl, TupleAssign))
    }
    callables = {}
    for stmt in body:
        if isinstance(stmt, (FuncDef, MethodDef)):
            callables.setdefault(stmt.name, []).append(stmt)
    selected, shared = set(), set()
    for stmt in body:
        if not isinstance(stmt, ExprStmt) or not isinstance(stmt.expr, FuncCall):
            continue
        call = stmt.expr
        callee = call.callee
        if not (isinstance(callee, MemberAccess)
                and isinstance(callee.object, MemberAccess) and callee.object.member == "risk"
                and ValueBindings.namespace_name(callee.object.object) == "strategy"):
            continue
        names = _RISK_RULE_ARGUMENTS.get(callee.member)
        if names is None:
            continue
        if budget is not None:
            budget.check(stmt.loc, Phase.CODEGEN)
        # Without its value a rule proves nothing; the unit may be left out.
        pending = [call.args[0] if call.args else call.kwargs.get(names[0])]
        for index, name in enumerate(names[1:], 1):
            if index < len(call.args):
                pending.append(call.args[index])
            elif name in call.kwargs:
                pending.append(call.kwargs[name])
        # Ask each part of the value whether it takes a bar. ``inner`` marks
        # the parts of a function's body or a block.
        pending = [(node, False) for node in pending]
        dependencies, read_inside, walked = set(), set(), set()
        while pending:
            node, inner = pending.pop()
            if node is None or isinstance(node, (Subscript, ForInStmt)):
                break  # No value, an earlier bar's, or a collection's.
            if isinstance(node, Identifier):
                binding = bindings.get(id(node))
                if binding is None:
                    if node.name == "na" or ValueBindings.is_ctor_parameter(node):
                        continue  # The call's argument is a part of its own.
                    break
                decl = declarations.get(binding[0])
                if decl is None:
                    continue  # A local: its declaration is a part of its own.
                if binding in writes or _is_series_declaration(decl):
                    break
                if inner:
                    read_inside.add(binding)
                if binding[0] not in dependencies:
                    dependencies.add(binding[0])
                    pending.append((decl.value, isinstance(decl.value, (IfStmt, SwitchStmt))))
            elif isinstance(node, MemberAccess):
                if not _is_fixed_member(node, enums):
                    break
            elif isinstance(node, FuncCall):
                if is_scalar_input(node):
                    continue
                callee, parts = node.callee, [*node.args, *node.kwargs.values()]
                name = callee.name if isinstance(callee, Identifier) else None
                if (isinstance(callee, MemberAccess)
                        and ValueBindings.namespace_name(callee.object) is None):
                    name = callee.member  # A method reads its receiver too.
                    parts.append(callee.object)
                if name not in callables and not _is_pure_call(callee):
                    break
                pending.extend((part, inner) for part in parts)
                for definition in callables.get(name, ()):
                    if id(definition) not in walked:
                        walked.add(id(definition))
                        defaults = (definition.annotations or {}).get("param_defaults", ())
                        pending.extend((part, True) for part in (*defaults, *definition.body)
                                       if part is not None)
            elif isinstance(node, VarDecl) and (
                    node.is_var or node.is_varip or _is_series_declaration(node)):
                break  # A local kept from bar to bar.
            elif isinstance(node, Assignment):
                target = ValueBindings.write_declaration(node.target)
                if target is None or target[0] in declarations:
                    break
                pending.append((node.value, inner))
            else:
                pending.extend((part, inner) for part in syntax_children(node))
        else:
            selected.update(dependencies)
            selected.add(id(stmt))
            shared.update(read_inside)
    return [stmt for stmt in body if id(stmt) in selected], shared


def _declared_qualifiers(definition):
    notes = definition.annotations or {}
    return notes.get("param_qualifiers") or notes.get("method_param_qualifiers", ())


def _refuse_na(code: str, location: SourceLocation, **arguments: str) -> None:
    message, hint = render_diagnostic(code, arguments)
    raise CompileError([Diagnostic(
        level=Level.ERROR, phase=Phase.ANALYZER, location=location,
        message=message, hint=hint,
    )])


def check_na_declarations(bindings: ValueBindings, filename: str) -> None:
    """Check authored declarations before lowering can move an order or its arguments."""
    declarations = [
        binding.declaration
        for scope in bindings.scopes
        for binding in scope.declarations.get("na", ())
        if binding.kind in ("global", "local", "parameter")
    ]
    if not declarations:
        return
    qualifiers = ParameterQualifiers(
        bindings.program, bindings.declaration_bindings, filename, bindings.budget,
        infer_only=True,
    )
    locations = {}
    for key in declarations:
        node = qualifiers.nodes.get(key)
        if node is None:
            continue
        notes = node.annotations or {}
        if isinstance(node, (FuncDef, MethodDef)):
            if "na_parameter" in notes:
                locations[key] = notes["na_parameter"][1]
        elif isinstance(node, VarDecl):
            # A tuple could always have a part named na, beside an order too.
            # Such a script goes on being converted.
            locations[key] = dict(notes.get("declaration_names", ())).get("na", node.loc)

    # A strategy call has no syntax node for an omitted argument. Look up
    # na at the position of its receiver, just like a written value there.
    orders = {
        id(call.callee.object): call
        for call in qualifiers.nodes.values()
        if isinstance(call, FuncCall) and bindings.call_namespace(call) == "strategy"
    }
    for receiver, scope, position, _ in bindings.uses:
        call = orders.get(id(receiver))
        if call is None:
            continue
        signature = STRATEGY_FUNCTIONS.get(call.callee.member)
        if signature is None or not signature.keyword_names_verified:
            continue
        binding = scope.resolve("na", position)
        if binding is None or binding.declaration not in locations:
            continue
        for name in signature.param_names[len(call.args):]:
            if name not in call.kwargs:
                _refuse_na(
                    "PF-E2105", locations[binding.declaration], function_name=signature.name,
                    argument="quantity" if name == "qty" else name.replace("_", " "),
                )

    for key, location in locations.items():
        node = qualifiers.nodes[key]
        if (isinstance(node, VarDecl) and (key, node.name) not in qualifiers.writes
                and qualifiers.never_changes(node)):
            _refuse_na("PF-E2106", location)


def assignment_controls(body):
    """Map each write to the branch and loop inputs that decide whether it runs."""
    result = {}

    def visit(statements, controls):
        for node in statements:
            if isinstance(node, Assignment):
                result[id(node)] = controls
            elif isinstance(node, IfStmt):
                branch = (*controls, node.condition)
                visit(node.body, branch)
                visit(node.else_body, branch)
            elif isinstance(node, SwitchStmt):
                branch = (*controls, node.expr, *(expr for expr, _ in node.cases))
                for _, arm in node.cases:
                    visit(arm, branch)
                visit(node.default_body, branch)
            elif isinstance(node, (ForStmt, WhileStmt, ForInStmt)):
                conditions = (
                    (node.start, node.end, node.step) if isinstance(node, ForStmt)
                    else (node.condition,) if isinstance(node, WhileStmt)
                    else (node.iterable,)
                )
                visit(node.body, (*controls, *conditions))
            elif isinstance(node, (FuncDef, MethodDef)):
                visit(node.body, ())

    visit(body, ())
    return result


class ParameterQualifiers(DiagnosticsHelper):
    """Read-only qualifier queries shared by user and builtin contracts."""

    def __init__(self, program, bindings, filename, budget=None, *, infer_only=False):
        self._filename = filename
        self.budget = budget
        self.bindings = bindings
        self.active = not infer_only and (any(
            "na_parameter" in (node.annotations or {})
            or any(q in {"simple", "const"} for q in _declared_qualifiers(node))
            for node in program.body if isinstance(node, (FuncDef, MethodDef))
        ) or any(
            isinstance(node, FuncCall)
            and self.builtin_name(node) in _BUILTIN_PARAMETERS
            for node, _ in iter_ast_nodes(program)
        ))
        if not self.active and not infer_only:
            return
        self.program = program
        self.index = None
        self.nodes = {id(node): node for node, _ in iter_ast_nodes(program)}
        self.functions = {}
        self.methods = inventory_method_signatures(program)
        self.types = {}
        self.enums = set()
        self.writes = {}
        self.controls = assignment_controls(program.body)
        self.calls = {}
        self.expressions = {}
        self.fixed = {}
        self.returns = {}
        for node in self.nodes.values():
            if isinstance(node, FuncDef):
                self.functions.setdefault(node.name, []).append(node)
            elif isinstance(node, EnumDecl):
                self.enums.add(node.name)
            elif isinstance(node, TypeDecl):
                self.types[node.name] = {field.name: field.type_name for field in node.fields}
            elif isinstance(node, Assignment) and isinstance(node.target, Identifier):
                binding = bindings.get(id(node.target))
                if binding is not None:
                    self.writes.setdefault(binding, []).append(node)
            if isinstance(node, (FuncDef, MethodDef)):
                self.calls[id(node)] = [
                    child for child, _ in iter_ast_nodes(node)
                    if isinstance(child, FuncCall)
                ]

    def check(self, definition, values, function_name):
        if self.active:
            self._call(definition, values, function_name, {})

    def builtin_name(self, call: FuncCall) -> str | None:
        """Resolve a dotted call name only when its root is not a user value."""
        parts = []
        root = call.callee
        while isinstance(root, MemberAccess):
            parts.append(root.member)
            root = root.object
        if isinstance(root, Identifier) and self.bindings.get(id(root)) is None:
            return ".".join((root.name, *reversed(parts)))
        return None

    def check_builtin(self, call, environment=None):
        if not self.active:
            return
        function_name = self.builtin_name(call)
        for index, (name, qualifier) in enumerate(
            _BUILTIN_PARAMETERS.get(function_name, ())
        ):
            value = call.args[index] if index < len(call.args) else call.kwargs.get(name)
            self._check_argument(
                function_name, name, qualifier, value,
                self.infer(value, environment if environment is not None else {}),
            )

    def _check_argument(self, function_name, name, qualifier, value, rank):
        required = _RANKS.get(qualifier)
        if required is not None and rank is not None and rank > required:
            argument_qualifier = _NAMES[rank]
            parameter_qualifier = qualifier
            self._error(
                f"Cannot call '{function_name}' with a {argument_qualifier} "
                f"argument for {parameter_qualifier} parameter '{name}'.",
                expr_start(value).loc or value.loc,
            )

    @staticmethod
    def _bound(definition, call):
        defaults = (definition.annotations or {}).get("param_defaults", ())
        values = [
            defaults[index] if index < len(defaults) else None
            for index in range(len(definition.params))
        ]
        for index, arg in enumerate(call.args[:len(values)]):
            values[index] = arg
        for name, value in call.kwargs.items():
            if name in definition.params:
                values[definition.params.index(name)] = value
        return values

    def _call(self, definition, values, function_name, environment):
        notes = definition.annotations or {}
        if notes.get("scalar_overload_fallback"):
            return None
        ranks = [self.infer(value, environment) for value in values]
        qualifiers = list(_declared_qualifiers(definition))
        qualifiers += [None] * (len(definition.params) - len(qualifiers))
        if self.active:
            if "na_parameter" in notes:
                index, location = notes["na_parameter"]
                # These are the actuals after receiver, keyword and default
                # binding. A written argument replaces even a constant default.
                if (index < len(values) and ranks[index] == _CONST
                        and self.never_changes(values[index], environment)):
                    _refuse_na("PF-E2106", location)
            for name, qualifier, value, rank in zip(
                definition.params, qualifiers, values, ranks,
            ):
                self._check_argument(function_name, name, qualifier, value, rank)
        effective = tuple(
            _RANKS.get(qualifier, rank)
            for qualifier, rank in zip(qualifiers, ranks)
        )
        key = (id(definition), effective)
        if key not in self.returns:
            self.returns[key] = None  # Break recursive call paths.
            local = {
                (id(definition), name): rank
                for name, rank in zip(definition.params, effective)
            }
            for call in self.calls.get(id(definition), ()):
                self.infer(call, local)
            result = self.infer(definition.body[-1], local) if definition.body else None
            if isinstance(definition, MethodDef) and notes.get("library"):
                # Linked methods retain the linker's existing qualifier-only
                # overload selection, which cannot prove their authored
                # return qualifier. Their explicit argument contracts above
                # are still checked.
                result = None
            # User functions return simple or series, including on literals.
            self.returns[key] = max(_SIMPLE, result) if result is not None else None
        return self.returns[key]

    def infer(self, node, environment):
        if node is None:
            return None
        key = (id(node), tuple(environment.items()))
        if key not in self.expressions:
            self.expressions[key] = None  # Break cyclic initializers/writes.
            if self.budget is not None:
                self.budget.check(node.loc, Phase.ANALYZER)
            self.expressions[key] = self._infer(node, environment)
        return self.expressions[key]

    def is_simple_or_series(self, expression):
        """Positive qualifier evidence at a chart site, excluding const and input."""
        return self.infer(expression, {}) in (_SIMPLE, _SERIES)

    def is_constant(self, expression):
        return self.infer(expression, {}) == _CONST

    def never_changes(self, expression, environment=None):
        """Whether ``expression`` is const for certain: every value it is made
        of is known to be const, and no name in it is written again."""
        # The same helper can forward a constant at one call and a series
        # at another. Only results independent of its arguments are shared.
        fixed = {} if environment else self.fixed
        environment = environment or {}
        pending = [expression]
        seen = set()
        while pending:
            node = pending.pop()
            if id(node) in seen or fixed.get(id(node)):
                continue
            seen.add(id(node))
            binding = self.bindings.get(id(node)) if isinstance(node, Identifier) else None
            declaration = self.nodes.get(binding[0]) if binding is not None else None
            if (fixed.get(id(node)) is False or self.infer(node, environment) != _CONST
                    or binding in self.writes or isinstance(declaration, ForStmt)):
                fixed[id(expression)] = False
                return False
            if isinstance(declaration, (VarDecl, TupleAssign)):
                pending.append(declaration.value)
            elif isinstance(node, FuncCall):
                pending.extend((*node.args, *node.kwargs.values()))
            elif not isinstance(node, (Identifier, MemberAccess)):
                pending.extend(syntax_children(node))
        fixed.update(dict.fromkeys(seen, True))
        return True

    def _is_chart_member(self, node, namespace, member):
        """``namespace.member`` with the namespace no script binding shadows."""
        return (
            isinstance(node, MemberAccess) and node.member == member
            and isinstance(node.object, Identifier)
            and node.object.name == namespace
            and self.bindings.get(id(node.object)) is None
        )

    def _is_direction_constant(self, node):
        """``strategy.direction.long``, ``.short`` or ``.all``."""
        return (
            isinstance(node, MemberAccess)
            and node.member in {"long", "short", "all"}
            and self._is_chart_member(node.object, "strategy", "direction")
        )

    def _is_own_request(self, node):
        """Whether a request asks for the chart's own symbol and timeframe,
        written on the spot, under a name or through a helper's parameter."""
        if self.index is None:
            self.index = ScriptIndex(self.program)
        symbol, timeframe = map(self.index.immutable_source, _request_args(node))
        # An empty text names the chart's own, too.
        return is_chart_symbol(symbol) and (
            (isinstance(timeframe, StringLiteral) and timeframe.value == "")
            or self._is_chart_member(timeframe, "timeframe", "period")
        )

    def _receiver_hint(self, node, seen=frozenset()):
        """Only source-proven receiver types; unresolved methods stay unknown."""
        if node is None or id(node) in seen:
            return None
        seen = seen | {id(node)}
        if isinstance(node, Identifier):
            binding = self.bindings.get(id(node))
            if binding is None:
                builtin = BUILTIN_VARS.get(node.name)
                return builtin.value if builtin is not None else None
            declaration = self.nodes.get(binding[0])
            if isinstance(declaration, (FuncDef, MethodDef)):
                hints = (declaration.annotations or {}).get("param_type_hints", ())
                index = declaration.params.index(binding[1])
                return hints[index] if index < len(hints) else None
            if isinstance(declaration, VarDecl):
                return declaration.type_hint or self._receiver_hint(declaration.value, seen)
        if isinstance(node, MemberAccess):
            owner = self._receiver_hint(node.object, seen)
            return self.types.get(owner, {}).get(node.member)
        if isinstance(node, NumberLiteral):
            return "float" if isinstance(node.value, float) else "int"
        if isinstance(node, StringLiteral):
            return "string"
        if isinstance(node, BoolLiteral):
            return "bool"
        if isinstance(node, FuncCall):
            callee = node.callee
            if isinstance(callee, Identifier) and callee.name in _PURE_CALLS:
                return callee.name if callee.name in {"int", "float", "bool", "string", "color"} else None
            if isinstance(callee, MemberAccess) and isinstance(callee.object, Identifier):
                namespace = callee.object.name
                if callee.member == "new" and namespace in self.types:
                    return namespace
                if namespace == "array" and callee.member == "from" and node.args:
                    hints = (callee.annotations or {}).get("template_args", ())
                    if hints:
                        return f"array<{hints[0]}>"
                    elements = {self._receiver_hint(arg, seen) for arg in node.args}
                    element = (
                        next(iter(elements)) if len(elements) == 1
                        else "float" if elements <= {"int", "float"} else None
                    )
                    return f"array<{element}>" if element is not None else None
                if namespace in {"array", "matrix", "map"} and callee.member == "new":
                    hints = (callee.annotations or {}).get("template_args", ())
                    return f"{namespace}<{','.join(hints)}>" if hints else None
        return None

    def _infer(self, node, environment):
        rank = lambda value: self.infer(value, environment)
        if isinstance(node, _LITERALS):
            return _CONST
        if isinstance(node, Identifier):
            binding = self.bindings.get(id(node))
            if binding is not None:
                if binding in environment:
                    return environment[binding]
                declaration = self.nodes.get(binding[0])
                if isinstance(declaration, (FuncDef, MethodDef)):
                    qualifiers = _declared_qualifiers(declaration)
                    index = declaration.params.index(binding[1])
                    return _RANKS.get(qualifiers[index]) if index < len(qualifiers) else None
                if isinstance(declaration, ForStmt):
                    return _join(map(rank, (
                        declaration.start, declaration.end, declaration.step,
                    )))
                if isinstance(declaration, ForInStmt):
                    return _SERIES
                if declaration is not None:
                    values = [rank(declaration)]
                    for write in self.writes.get(binding, ()):
                        values.append(rank(write.value))
                        values.extend(rank(control) for control in self.controls.get(id(write), ()))
                    return _join(values)
                return None
            return _SERIES if node.name in BUILTIN_VARS and node.name != "na" else None
        if isinstance(node, VarDecl):
            declared = _RANKS.get((node.annotations or {}).get("qualifier"))
            return _join((declared, rank(node.value)))
        if isinstance(node, TupleAssign):
            return rank(node.value)  # Pine gives all tuple elements one qualifier.
        if isinstance(node, (ExprStmt, Assignment)):
            return rank(node.expr if isinstance(node, ExprStmt) else node.value)
        if isinstance(node, MemberAccess):
            if self._is_direction_constant(node):
                return _CONST
            obj = node.object
            if isinstance(obj, Identifier) and self.bindings.get(id(obj)) is None:
                if (
                    obj.name in _CONST_MEMBER_NAMESPACES or obj.name in self.enums
                    or obj.name in {"math", "dayofweek"}
                ):
                    return _CONST
                if obj.name in _SIMPLE_MEMBER_NAMESPACES or obj.name == "chart":
                    return _SIMPLE
                if obj.name == "session":
                    # Session names are constant strings; the flags vary by bar.
                    return _CONST if node.member in {"regular", "extended"} else _SERIES
                if obj.name in {"barstate", "ta"}:
                    return _SERIES
                return None
            # Only a source-proven object field supplies series evidence.
            owner = self._receiver_hint(obj)
            return _SERIES if owner in self.types else None
        if isinstance(node, Subscript):
            return _SERIES
        if isinstance(node, BinOp):
            return _join((rank(node.left), rank(node.right)))
        if isinstance(node, UnaryOp):
            return rank(node.operand)
        if isinstance(node, Ternary):
            return _join(map(rank, (node.condition, node.true_val, node.false_val)))
        if isinstance(node, TupleLiteral):
            return _join(map(rank, node.elements))
        if isinstance(node, IfStmt):
            tails = [body[-1] for body in (node.body, node.else_body) if body]
            return _join(map(rank, [node.condition, *tails]))
        if isinstance(node, SwitchStmt):
            parts = [node.expr]
            for expression, body in node.cases:
                parts.extend((expression, body[-1] if body else None))
            if node.default_body:
                parts.append(node.default_body[-1])
            return _join(map(rank, parts))
        if isinstance(node, (ForStmt, WhileStmt, ForInStmt)):
            controls = (
                (node.start, node.end, node.step) if isinstance(node, ForStmt)
                else (node.condition,) if isinstance(node, WhileStmt)
                else (node.iterable,)
            )
            return _join(map(rank, (*controls, node.body[-1] if node.body else None)))
        if isinstance(node, FuncCall):
            self.check_builtin(node, environment)
            callee = node.callee
            if isinstance(callee, Identifier):
                definitions = self.functions.get(callee.name, ())
                if len(definitions) == 1:
                    definition = definitions[0]
                    return self._call(
                        definition, self._bound(definition, node), callee.name, environment,
                    )
                if callee.name == "input":
                    return _INPUT
                if callee.name in _PURE_CALLS or callee.name == "fixnan":
                    return _join(map(rank, [*node.args, *node.kwargs.values()]))
                if callee.name in BUILTIN_VARS:
                    return _SERIES
                if callee.name == "timestamp":
                    return _join(map(rank, [*node.args, *node.kwargs.values()]))
                return None
            if isinstance(callee, MemberAccess):
                obj, member = callee.object, callee.member
                receiver_hint = self._receiver_hint(obj)
                signature = self.methods.get(f"{receiver_hint}.{member}")
                if signature is not None and signature.declaration is not None:
                    try:
                        arguments = bind_method_call(signature, node).args_by_param
                    except MethodBindError:
                        return None  # The analyzer owns argument-binding diagnostics.
                    return self._call(
                        signature.declaration, [obj, *arguments], signature.key, environment,
                    )
                namespace = (
                    obj.name if isinstance(obj, Identifier)
                    and self.bindings.get(id(obj)) is None else None
                )
                if namespace == "input":
                    return _SERIES if member == "source" else _INPUT
                if (namespace == "request" and member == "security"
                        and self._is_own_request(node)
                        and self.never_changes(_request_payload(node))):
                    # A constant stays one; TradingView takes everything else
                    # that comes out of a request as a series.
                    return _CONST
                if namespace in {"array", "matrix", "map", "ta", "request"}:
                    return _SERIES
                if namespace == "math" and member in {"random", "sum"}:
                    return _SERIES
                if (
                    namespace in _PURE_CALL_NAMESPACES
                    or namespace in {"math", "color"}
                    or (namespace == "timeframe" and member in _PURE_TIMEFRAME_CALLS)
                ):
                    return _join(map(rank, [*node.args, *node.kwargs.values()]))
                if namespace in {"time", "time_close"}:
                    return _SERIES
                if namespace is None and receiver_hint is not None and (
                    receiver_hint.startswith(("array<", "matrix<", "map<"))
                    or receiver_hint in {"line", "label", "box", "table", "linefill", "polyline"}
                ):
                    # Builtin collection/drawing receiver calls return series.
                    return _SERIES
        return None


class _RequestedConstants(ParameterQualifiers):
    """Takes a request for a constant as that constant, whichever symbol and
    timeframe it names, and a name of a requested tuple of constants as its
    part. ``constants`` holds each by the node in whose place it goes."""

    def __init__(self, program, bindings, filename, budget=None):
        super().__init__(program, bindings, filename, budget, infer_only=True)
        self.constants = {}

    def _infer(self, node, environment):
        constant = (self._tuple_part(node) if isinstance(node, Identifier)
                    else self._requested(node))
        if constant is None or isinstance(constant, TupleLiteral):
            return super()._infer(node, environment)
        self.constants[id(node)] = constant
        return _CONST

    def _requested(self, node):
        """What a request asks for, if it is a constant or a tuple of them."""
        if isinstance(node, FuncCall) and self.builtin_name(node) == "request.security":
            value = _request_payload(node)
            if self.never_changes(value):
                return value
        return None

    def _tuple_part(self, read):
        """The constant that a name of a requested tuple stands for."""
        binding = self.bindings.get(id(read))
        declaration = self.nodes.get(binding[0]) if binding is not None else None
        if not isinstance(declaration, TupleAssign) or binding in self.writes:
            return None
        value, index = self._requested(declaration.value), declaration.names.index(binding[1])
        if not isinstance(value, TupleLiteral) or index >= len(value.elements):
            return None
        part = value.elements[index]
        # The part goes where its name is read. A name in it means the same
        # there if the script declares that name only once.
        names = {node.name for node, _ in iter_ast_nodes(part)
                 if self.bindings.get(id(node)) is not None}
        declared = [name for node in self.nodes.values()
                    for name in _declared_names(node) if name in names]
        return part if len(declared) == len(names) else None


def settle_requested_direction(program, bindings, filename, budget=None):
    """Where the value of ``strategy.risk.allow_entry_in`` comes from a request
    for a constant, put the constant in the place of the request, or of the
    name that the script gave a part of a requested tuple.

    TradingView takes such a value, and the rule holds from the first bar on.
    In a run a request has no value until a bar of its timeframe closes, and
    none at all without bars of its symbol.
    """
    rules = [stmt.expr for stmt in program.body
             if isinstance(stmt, ExprStmt) and isinstance(stmt.expr, FuncCall)
             and isinstance(stmt.expr.callee, MemberAccess)
             and stmt.expr.callee.member == "allow_entry_in"]
    if not rules:
        return
    qualifiers = _RequestedConstants(program, bindings, filename, budget)
    for rule in rules:
        qualifiers.infer(rule.args[0] if rule.args else rule.kwargs.get("value"), {})
    for place, constant in qualifiers.constants.items():
        replace_nodes(program, {place: constant})


class FixedValues(ParameterQualifiers):
    """Which values stand before the first bar: a constant, an input, what the
    symbol gives, and what is made of these alone.

    A name that is written again and the counter of a loop do not, nor does
    anything that can't be told.
    """

    def __init__(self, program, bindings, filename, budget=None):
        super().__init__(program, bindings, filename, budget, infer_only=True)

    def is_fixed(self, value, parameters):
        """``parameters`` is what ``parameters()`` gives for the function that
        ``value`` stands in, and empty outside of one."""
        return self.infer(value, parameters) < _SERIES

    def parameters(self, name, call, caller):
        """The qualifiers that one call gives the parameters of the script
        function ``name``. ``caller`` holds those of the function around it."""
        method = self.methods.get(name)
        definition = method.declaration if method is not None else self.functions[name][0]
        if isinstance(call.callee, MemberAccess):
            call = replace(call, args=[call.callee.object, *call.args])
        declared = dict(zip(definition.params, _declared_qualifiers(definition)))
        return {
            (id(definition), parameter): _RANKS.get(
                declared.get(parameter),
                _SERIES if value is None else self.infer(value, caller),
            )
            for parameter, value in zip(definition.params, self._bound(definition, call))
        }

    def _infer(self, node, environment):
        if isinstance(node, Identifier):
            binding = self.bindings.get(id(node))
            if binding is not None and (
                    binding in self.writes or isinstance(self.nodes.get(binding[0]), ForStmt)):
                return _SERIES
        rank = super()._infer(node, environment)
        return _SERIES if rank is None else rank
