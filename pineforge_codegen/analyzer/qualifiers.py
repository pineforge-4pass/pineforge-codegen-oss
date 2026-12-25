"""Qualifier evidence for bound call arguments, independent of storage.

Series<T> records history storage, not Pine's type qualifier. Declarations are
told apart by the identities of ValueBindings, so a shadowed name cannot change
another binding's proof. An unknown expression supplies no evidence for a new
refusal.
"""

from __future__ import annotations

import copy
from dataclasses import replace

from ..ast_nodes import (
    Assignment, BinOp, BoolLiteral, ColorLiteral, EnumDecl, ExprStmt,
    ForInStmt, ForStmt, FuncCall, FuncDef, Identifier, IfStmt, MemberAccess,
    MethodDef, NaLiteral, NumberLiteral, StrategyDecl, StringLiteral, Subscript, SwitchStmt,
    Ternary, TupleAssign, TupleLiteral, TypeDecl, UnaryOp, VarDecl, WhileStmt,
)
from ..binding_memo import BindingMemo
from ..diagnostic_codes import render_diagnostic
from ..errors import CompileError, Diagnostic, Level, Phase, SourceLocation
from ..intrinsic_binding import bound_parameters
from ..limits import iter_ast_nodes, syntax_children
from ..method_binding import MethodBindError, bind_method_call, inventory_method_signatures
from ..pine_spelling import expr_start, is_input_call, member_path
from ..security_contexts import ScriptIndex, _request_payload, asks_for_chart_bars, replace_nodes
from ..session_reads import _dropped_arguments
from ..signatures import (
    STRATEGY_FUNCTIONS, STRATEGY_RISK_FUNCTIONS, get_value_function,
)
from ..symbols import PineType
from .diagnostics import DiagnosticsHelper
from .tables import BUILTIN_VARS
from .value_bindings import ValueBindings, _declared_names


_CONST, _INPUT, _SIMPLE, _SERIES = range(4)
_RANKS = {"const": _CONST, "input": _INPUT, "simple": _SIMPLE, "series": _SERIES}
_NAMES = tuple(_RANKS)
_LITERALS = (NumberLiteral, StringLiteral, BoolLiteral, ColorLiteral, NaLiteral)
# Members fixed for the run (``syminfo.*``, ``timeframe.period``), and
# namespaces of constants.
_SIMPLE_MEMBER_NAMESPACES = frozenset({"syminfo", "timeframe"})
_CONST_MEMBER_NAMESPACES = frozenset({
    "barmerge", "color", "currency", "display", "extend", "font", "format",
    "location", "order", "position", "scale", "shape", "size", "text", "xloc",
    "yloc", "adjustment", "backadjustment", "settlement_as_close",
})
# Calls whose result is as fixed as their arguments.
_PURE_CALL_NAMESPACES = frozenset({"str", "ticker"})
_PURE_CALLS = frozenset({"int", "float", "bool", "string", "color", "na", "nz"})
_PURE_TIMEFRAME_CALLS = frozenset({"in_seconds", "from_seconds"})


def parameter_qualifier(function: str, name: str) -> str | None:
    """How fixed TradingView wants the argument ``name`` of the built-in
    ``function`` (``ta.linreg``), or None where it isn't known."""
    record = get_value_function(function)
    return next((parameter.qualifier
                 for signature in (record.signatures if record is not None else ())
                 for parameter in signature.params
                 if parameter.name == name and parameter.qualifier is not None), None)


def _fixed_arguments(function: str | None, call: FuncCall) -> list[list[tuple]]:
    """For each form of a built-in that ``call`` binds to, the arguments that
    TradingView wants to hold one value for the whole run."""
    def wants_fixed(parameter):
        return parameter.qualifier not in (None, "series")

    record = get_value_function(function) if function is not None else None
    if record is None or not any(
            wants_fixed(parameter) for form in record.signatures for parameter in form.params):
        return []
    return [[argument for argument in arguments if wants_fixed(argument[0])]
            for arguments in bound_parameters(record, call)]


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


def fixed_value_parts(body, bindings, writes, is_scalar_input, final_value=None):
    """A function that asks whether values hold from before the first bar,
    however they are made: does any part of them take a bar?

    It returns None when a part does, else the ids of the declarations the
    values are made of, and which of the declared names a script function or
    a block reads. Unlike qualifier diagnostics, it needs positive evidence
    for every part. Follow bound declarations, never a name or its default
    value. A written name takes a bar, unless ``final_value(read, binding)``
    gives the expression that the read holds on every bar.
    """
    enums = {stmt.name for stmt in body if isinstance(stmt, EnumDecl)}
    declarations = {
        id(stmt): stmt for stmt in body if isinstance(stmt, (VarDecl, TupleAssign))
    }
    callables = {}
    for stmt in body:
        if isinstance(stmt, (FuncDef, MethodDef)):
            callables.setdefault(stmt.name, []).append(stmt)

    def parts(values):
        # ``inner`` marks the parts of a function's body or a block, and
        # ``running`` holds the functions whose bodies are being asked, with
        # the written names whose values are: none is made of itself.
        pending = [(node, False) for node in values]
        dependencies, read_inside, walked, running = set(), set(), set(), set()
        while pending:
            node, inner = pending.pop()
            if node is None or isinstance(node, (Subscript, ForInStmt)):
                return None  # No value, an earlier bar's, or a collection's.
            if isinstance(node, Identifier):
                binding = bindings.get(id(node))
                if binding is None:
                    if node.name == "na" or ValueBindings.is_ctor_parameter(node):
                        continue  # The call's argument is a part of its own.
                    return None
                decl = declarations.get(binding[0])
                if decl is None:
                    continue  # A local: its declaration is a part of its own.
                if _is_series_declaration(decl) or binding in running:
                    return None
                value = decl.value
                if binding in writes:
                    value = final_value(node, binding) if final_value is not None else None
                    if value is None:
                        return None
                if inner:
                    read_inside.add(binding)
                if binding[0] not in dependencies:
                    dependencies.add(binding[0])
                    if binding in writes:
                        running.add(binding)
                        pending.append((decl, inner))  # Met again after its value.
                    pending.append((value, isinstance(value, (IfStmt, SwitchStmt))))
            elif isinstance(node, MemberAccess):
                if not _is_fixed_member(node, enums):
                    return None
            elif isinstance(node, FuncCall):
                if is_scalar_input(node):
                    continue
                callee, operands = node.callee, [*node.args, *node.kwargs.values()]
                name = callee.name if isinstance(callee, Identifier) else None
                if (isinstance(callee, MemberAccess)
                        and ValueBindings.namespace_name(callee.object) is None):
                    name = callee.member  # A method reads its receiver too.
                    operands.append(callee.object)
                if name not in callables and not _is_pure_call(callee):
                    return None
                pending.extend((part, inner) for part in operands)
                definitions = callables.get(name, ())
                for definition in definitions:
                    if id(definition) not in walked:
                        walked.add(id(definition))
                        running.add(id(definition))
                        pending.append((definition, inner))  # Met again after its body.
                        defaults = (definition.annotations or {}).get("param_defaults", ())
                        pending.extend((part, True) for part in (*defaults, *definition.body)
                                       if part is not None)
                    elif len(definitions) == 1 and id(definition) in running:
                        return None  # It calls itself: no call of it ends.
            elif isinstance(node, (FuncDef, MethodDef)):
                running.remove(id(node))
            elif isinstance(node, VarDecl) and (id(node), node.name) in running:
                running.remove((id(node), node.name))
            elif isinstance(node, VarDecl) and (
                    node.is_var or node.is_varip or _is_series_declaration(node)):
                return None  # A local kept from bar to bar.
            elif isinstance(node, Assignment):
                target = ValueBindings.write_declaration(node.target)
                if target is None or target[0] in declarations:
                    return None
                pending.append((node.value, inner))
            else:
                pending.extend((part, inner) for part in syntax_children(node))
        return dependencies, read_inside

    return parts


def risk_rule_setup(body, bindings, writes, is_scalar_input, budget=None):
    """The risk rules to set before the first bar, with the declarations
    their values are made of, in source order, and which of the declared
    names a script function or a block reads.

    A rule whose value takes a bar begins at its line; every other rule holds
    from the first bar on.
    """
    parts = fixed_value_parts(body, bindings, writes, is_scalar_input)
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
        record = STRATEGY_RISK_FUNCTIONS.get(callee.member)
        if record is None:
            continue
        if budget is not None:
            budget.check(stmt.loc, Phase.CODEGEN)
        # A rule is set from what its call can't leave out: its value and, for
        # the two loss limits, the unit. The engine takes no alert_message.
        forms = bound_parameters(record, call)
        if not forms:
            continue
        found = parts([value for parameter, value in forms[0] if parameter.default is None])
        if found is not None:
            dependencies, read_inside = found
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
    """Let an order read the script's ``na`` for each number it leaves out.

    TradingView does so: after ``na = close`` a plain ``strategy.entry("r",
    strategy.long)`` buys as many units as the close says, at that price.
    Do it, and check the declarations, before lowering can move an order or
    its arguments.
    """
    declarations = [
        binding
        for scope in bindings.scopes
        for binding in scope.declarations.get("na", ())
        if binding.kind in ("global", "local", "loop", "parameter")
    ]
    if not declarations:
        return
    qualifiers = ParameterQualifiers(
        bindings.program, bindings.declaration_bindings, filename, bindings.budget,
        infer_only=True,
    )
    locations = {}
    # A function's own variable reaches even the orders outside the function.
    reaching_out = []
    for binding in declarations:
        key = binding.declaration
        node = qualifiers.nodes.get(key)
        if isinstance(node, VarDecl):
            names = dict((node.annotations or {}).get("declaration_names", ()))
            locations[key] = names.get("na", node.loc)
            if binding.callable is not None:
                reaching_out.append(key)

    # A strategy call has no syntax node for an omitted argument. Look up
    # na at the position of its receiver, just like a written value there.
    orders = {
        id(call.callee.object): call
        for call in qualifiers.nodes.values()
        if isinstance(call, FuncCall) and bindings.call_namespace(call) == "strategy"
    }
    for receiver, scope, position, _ in list(bindings.uses):
        call = orders.get(id(receiver))
        if call is None:
            continue
        signature = STRATEGY_FUNCTIONS.get(call.callee.member)
        if signature is None or not signature.keyword_names_verified:
            continue
        # Texts and flags keep their defaults, and the share to close is 100.
        omitted = [
            parameter.name for parameter in signature.primary.params[len(call.args):]
            if parameter.pine_type == PineType.FLOAT and parameter.name != "qty_percent"
            and parameter.name not in call.kwargs
        ]
        if not omitted:
            continue
        binding = scope.resolve("na", position)
        if reaching_out and binding.declaration not in reaching_out:
            _refuse_na(
                "PF-E2105", locations[reaching_out[0]], function_name=signature.name,
                argument="quantity" if omitted[0] == "qty" else omitted[0].replace("_", " "),
            )
        if binding.kind != "builtin":
            for name in omitted:
                bindings.read_omitted_argument(call, name, binding, scope, position)

    constants = {}
    for key, location in locations.items():
        node = qualifiers.nodes[key]
        if (key, node.name) not in qualifiers.writes and qualifiers.never_changes(node):
            constants[key, node.name] = location
    if not constants:
        return
    # What is only drawn decides nothing, whichever of the two it reads.
    drawn = {
        id(part)
        for call in qualifiers.nodes.values() if isinstance(call, FuncCall)
        for argument in _dropped_arguments(call)
        for part, _ in iter_ast_nodes(argument)
    }
    read = {
        bindings.declaration_bindings.get(id(node))
        for node, *_ in bindings.uses if id(node) not in drawn
    }
    # The uses leave out the settings of strategy(), and what stands above it can be one.
    settings = max((stmt.loc.line for stmt in bindings.program.body
                    if isinstance(stmt, StrategyDecl)), default=0)
    for declaration, location in constants.items():
        if declaration in read or location.line < settings:
            _refuse_na("PF-E2106", location)


def assignment_controls(body):
    """Map each write to the branch and loop inputs that decide whether it runs."""
    result = {}

    def visit(statements, controls):
        for node in statements:
            if isinstance(node, Assignment):
                result[id(node)] = controls
            if isinstance(node, (VarDecl, TupleAssign, Assignment)):
                # A block that gives a value runs its lines like any other block.
                visit((node.value,), controls)
            elif isinstance(node, IfStmt):
                branch = (*controls, node.condition)
                visit(node.body, branch)
                visit(node.else_body, branch)
            elif isinstance(node, SwitchStmt):
                # An arm waits for the conditions up to its own only.
                branch = (*controls, node.expr)
                for condition, arm in node.cases:
                    branch = (*branch, condition)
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
            and any(_fixed_arguments(self.builtin_name(node), node))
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
        """Refuse a value that changes from bar to bar where the built-in wants
        one for the whole run. One form that takes the call is enough."""
        if not self.active:
            return
        function_name = self.builtin_name(call)
        changing = None
        for arguments in _fixed_arguments(function_name, call):
            changing = next((
                argument for argument in arguments
                if self.infer(argument[1], environment if environment is not None else {}) == _SERIES
            ), None)
            if changing is None:
                return
        if changing is not None:
            parameter, value = changing
            self._check_argument(
                function_name, parameter.name, parameter.qualifier, value, _SERIES)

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
                # What a library's method returns is not proven here. Its
                # explicit argument contracts above are still checked.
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

    def requested_constants(self, value):
        """The requests of a constant that ``value`` is made of, by their ids,
        each with the constant it asks for. The names of a requested tuple of
        constants are among them, each with its part."""
        found, seen, pending = {}, set(), [value]
        while pending:
            node = pending.pop()
            if node is None or id(node) in seen:
                continue
            seen.add(id(node))
            binding = self.bindings.get(id(node)) if isinstance(node, Identifier) else None
            if binding is not None:
                declaration = self.nodes.get(binding[0])
                part = self._requested_part(declaration, binding)
                if part is not None:
                    found[id(node)] = part
                    continue
                if isinstance(declaration, (VarDecl, TupleAssign)):
                    pending.append(declaration.value)
                for write in self.writes.get(binding, ()):
                    pending.extend((write.value, *self.controls.get(id(write), ())))
            elif isinstance(node, FuncCall):
                if self.builtin_name(node) == "request.security":
                    payload = _request_payload(node)
                    if not isinstance(payload, TupleLiteral) and self.never_changes(payload):
                        found[id(node)] = payload
                        continue
                elif isinstance(node.callee, Identifier):
                    for definition in self.functions.get(node.callee.name, ()):
                        pending.extend(definition.body)
            pending.extend(syntax_children(node))
        return found

    def _requested_part(self, declaration, binding):
        """The constant that a name of a requested tuple stands for."""
        if (not isinstance(declaration, TupleAssign) or binding in self.writes
                or not isinstance(declaration.value, FuncCall)
                or self.builtin_name(declaration.value) != "request.security"):
            return None
        payload = _request_payload(declaration.value)
        index = declaration.names.index(binding[1])
        if (not isinstance(payload, TupleLiteral) or index >= len(payload.elements)
                or not self.never_changes(payload)):
            return None
        part = payload.elements[index]
        # The part goes where the name is read. A name in it means the same
        # there if the script declares that name only once.
        names = {node.name for node, _ in iter_ast_nodes(part)
                 if self.bindings.get(id(node)) is not None}
        declared = [name for node in self.nodes.values()
                    for name in _declared_names(node) if name in names]
        return copy.deepcopy(part) if len(declared) == len(names) else None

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
        """Whether a request asks for the chart's own symbol and timeframe."""
        if self.index is None:
            self.index = ScriptIndex(self.program)
        return asks_for_chart_bars(self.index, node)

    def _receiver_hint(self, node, memo=None):
        """Only source-proven receiver types; unresolved methods stay unknown."""
        if node is None:
            return None
        if memo is None:
            memo = BindingMemo()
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
                return declaration.type_hint or memo.read(
                    binding, lambda: self._receiver_hint(declaration.value, memo))
        if isinstance(node, MemberAccess):
            owner = self._receiver_hint(node.object, memo)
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
                    elements = {self._receiver_hint(arg, memo) for arg in node.args}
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


def write_requested_constants(program, filename, budget=None):
    """Write the constant in the place of each ``request.security`` of one,
    and of each name of a requested tuple of them, that an argument with one
    value for the whole run is made of.

    TradingView takes such an argument whatever the symbol and the timeframe
    of the request, and the rule it sets holds from the first order on. The
    request itself has no value where the bars of the other symbol are missing.
    """
    calls = [node for node, _ in iter_ast_nodes(program)
             if isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)]
    if not any(call.callee.member == "security" for call in calls) or not any(
            any(_fixed_arguments(member_path(call.callee), call)) for call in calls):
        return
    names = ValueBindings(program, filename, budget)
    try:
        names.resolve()
        qualifiers = ParameterQualifiers(
            program, names.declaration_bindings, filename, budget, infer_only=True)
    except CompileError:
        return  # The passes that follow refuse the script, in their own order.
    swaps = {}
    for call in qualifiers.nodes.values():
        if isinstance(call, FuncCall):
            for arguments in _fixed_arguments(qualifiers.builtin_name(call), call):
                for _, value in arguments:
                    swaps.update(qualifiers.requested_constants(value))
    if swaps:
        replace_nodes(program, swaps)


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


class MergeQualifiers(FixedValues):
    """The qualifier of a merge setting where its request is written."""

    def __init__(self, index: ScriptIndex):
        names = ValueBindings(index.program, "<input>")
        names.resolve()
        super().__init__(index.program, names.declaration_bindings, "<input>")
        self.index = index

    def result_call(self, call):
        """The returned expression and the arguments of this particular call."""
        if isinstance(call.callee, Identifier):
            definitions = self.functions.get(call.callee.name, ())
            if len(definitions) != 1:
                return None
            definition = definitions[0]
            arguments = self._bound(definition, call)
        elif isinstance(call.callee, MemberAccess):
            receiver = call.callee.object
            method = self.methods.get(f"{self._receiver_hint(receiver)}.{call.callee.member}")
            if method is None or method.declaration is None:
                return None
            definition = method.declaration
            try:
                arguments = [receiver, *bind_method_call(method, call).args_by_param]
            except MethodBindError:
                return None
        else:
            return None
        return definition, arguments

    def _infer(self, node, environment):
        if isinstance(node, FuncCall):
            if isinstance(node.callee, Identifier) and id(node.callee) in self.index.refs:
                return _SERIES
            # A generic input gets its qualifier from its default: input(close)
            # is a source. A named scalar input also needs a fixed default.
            if is_input_call(node):
                default = node.args[0] if node.args else node.kwargs.get("defval")
                if (self.builtin_name(node) is None or default is None
                        or not self.is_fixed(default, environment)):
                    return _SERIES
        if isinstance(node, Identifier):
            binding = self.bindings.get(id(node))
            if binding and binding not in environment and binding not in self.writes:
                definition = self.nodes.get(binding[0])
                if isinstance(definition, (FuncDef, MethodDef)):
                    # Outside a call, an unqualified parameter takes the
                    # strongest qualifier supplied by any of its callers.
                    declared = dict(zip(definition.params, _declared_qualifiers(definition)))
                    if not declared.get(node.name):
                        key = self.index.refs.get(id(node))
                        values = self.index._held_values(key) if key is not None else None
                        if values:
                            ranks = [self.infer(value, {}) for value in values]
                            return _SERIES if None in ranks else max(ranks)
        return super()._infer(node, environment)
