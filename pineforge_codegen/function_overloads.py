"""Give provable scalar overloads distinct identities before helper lowering.

The final declaration keeps the source name, including for calls whose types
are unknown. Earlier declarations get stable names shared by every subsequent
pass. Groups with repeated base signatures, incomplete scalar hints, or calls
before the final declaration keep their established lookup.
"""

from __future__ import annotations

from bisect import bisect_left

from .analyzer import Analyzer
from .analyzer.tables import BUILTIN_VARS
from .analyzer.value_bindings import ValueBindings
from .ast_nodes import (
    ArgOrder, ASTNode, Assignment, ColorLiteral, ForInStmt, ForStmt, FuncCall,
    FuncDef, Identifier, IfStmt, MemberAccess, MethodDef, Program, SwitchStmt,
    TupleAssign, VarDecl, WhileStmt,
)
from .errors import Phase, SourceLocation
from .limits import TimeBudget, syntax_children
from .method_binding import (
    MethodBindError, bind_method_call, method_receiver_is_used, signature_from_method_def,
)
from .signatures import BUILTIN_FUNCTIONS
from .symbols import PineType, Symbol, SymbolTable
from .written_types import compact_type


_SCALAR_TYPES = {
    "float": PineType.FLOAT,
    "int": PineType.INT,
    "bool": PineType.BOOL,
    "string": PineType.STRING,
    "color": PineType.COLOR,
}


def _nodes(root: ASTNode):
    """Include parameter defaults, which are stored outside syntax children."""
    stack = [root]
    seen: set[int] = set()
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        yield node
        stack.extend(syntax_children(node))
        if isinstance(node, (FuncDef, MethodDef)):
            stack.extend(
                value for value in
                (node.annotations or {}).get("param_defaults", ())
                if isinstance(value, ASTNode)
            )


class _ScalarProof:
    """Lexical type facts using the analyzer's certain-type helpers only."""

    _STRING_RETURNING_STR_FUNCTIONS = Analyzer._STRING_RETURNING_STR_FUNCTIONS
    _is_certainly_string = Analyzer._is_certainly_string
    _builtin_constant_info = Analyzer._builtin_constant_info

    def __init__(self, program: Program, function_names: set[str]) -> None:
        self._symbols = SymbolTable()
        self._condition_reassigned_names = {
            node.target.name for node in _nodes(program)
            if isinstance(node, Assignment) and isinstance(node.target, Identifier)
        }
        self._function_names = function_names
        for name, pine_type in BUILTIN_VARS.items():
            self.define(name, pine_type, declared=True)

    def define(self, name: str, pine_type: PineType, *, declared=False) -> None:
        symbol = Symbol(
            name=name, pine_type=pine_type, is_series=False, is_var=False,
            is_const=False, const_value=None, scope=self._symbols.current_scope.name,
            loc=SourceLocation("<input>", 0, 0, 0),
        )
        symbol._pf_certain_type = pine_type
        symbol._pf_certain_declared = declared
        symbol._pf_certain_string = pine_type == PineType.STRING
        self._symbols.define(symbol)

    def _certain_scalar_type(self, node: ASTNode) -> PineType:
        if isinstance(node, ColorLiteral):
            return PineType.COLOR
        if isinstance(node, FuncCall):
            callee = node.callee
            if isinstance(callee, Identifier):
                if callee.name in self._function_names:
                    return PineType.UNKNOWN
                if callee.name == "color":
                    return PineType.COLOR
            elif isinstance(callee, MemberAccess):
                if not isinstance(callee.object, Identifier):
                    return PineType.UNKNOWN
                # Numeric math overloads can return int or float. Their legacy
                # broad float classification cannot prove an exact match.
                if callee.object.name != "str":
                    return PineType.UNKNOWN
                if self._symbols.resolve("str") is not None:
                    return PineType.UNKNOWN
                if self._is_certainly_string(node):
                    return PineType.STRING
        return Analyzer._certain_scalar_type(self, node)


class _Binder:
    def __init__(self, program: Program, groups: dict[str, list[FuncDef]],
                 identities: dict[int, str], budget: TimeBudget | None) -> None:
        self.groups = groups
        self.identities = identities
        self.budget = budget
        self.visits = 0
        self.proof = _ScalarProof(program, {
            node.name for node in _nodes(program)
            if isinstance(node, (FuncDef, MethodDef))
        })
        self.default_types: dict[int, tuple[PineType, ...]] = {}
        self.parameter_slots = {
            id(definition): {name: index for index, name in enumerate(definition.params)}
            for definitions in groups.values() for definition in definitions
        }

    def _select(self, call: FuncCall, definitions: list[FuncDef]) -> None:
        matches: list[FuncDef] = []
        actual_types = {
            id(value): self.proof._certain_scalar_type(value)
            for value in (*call.args, *call.kwargs.values())
        }
        for definition in definitions:
            names = definition.params
            if len(call.args) > len(names):
                continue
            bound = dict(enumerate(call.args))
            slots = self.parameter_slots[id(definition)]
            for name, value in call.kwargs.items():
                if name not in slots or slots[name] in bound:
                    break
                bound[slots[name]] = value
            else:
                defaults = (definition.annotations or {}).get("param_defaults", ())
                if any(
                    index not in bound
                    and (index >= len(defaults) or defaults[index] is None)
                    for index in range(len(names))
                ):
                    continue
                types = [
                    actual_types[id(bound[index])]
                    if index in bound else self.default_types[id(definition)][index]
                    for index in range(len(names))
                ]
                # No inferred return type, bare na, or partially typed call is
                # enough evidence to replace the final declaration's lookup.
                if any(value not in _SCALAR_TYPES.values() for value in types):
                    return
                hints = (definition.annotations or {})["param_type_hints"]
                if types == [_SCALAR_TYPES[hint] for hint in hints]:
                    matches.append(definition)
        if len(matches) == 1:
            call.callee.name = self.identities[id(matches[0])]

    def _block(self, body: list[ASTNode], bindings=()) -> None:
        self.proof._symbols.enter_scope("overload_block")
        try:
            for name, pine_type in bindings:
                self.proof.define(name, pine_type, declared=True)
            for statement in body:
                self.visit(statement)
        finally:
            self.proof._symbols.exit_scope()

    def visit(self, node: ASTNode | None) -> None:
        if node is None:
            return
        self.visits += 1
        if self.budget is not None and self.visits % 256 == 0:
            self.budget.check(node.loc, phase=Phase.ANALYZER)
        if isinstance(node, (FuncDef, MethodDef)):
            defaults = (node.annotations or {}).get("param_defaults", ())
            for value in defaults:
                self.visit(value)
            self.default_types[id(node)] = tuple(
                self.proof._certain_scalar_type(value)
                if value is not None else PineType.UNKNOWN
                for value in defaults
            )
            hints = (node.annotations or {}).get("param_type_hints", ())
            bindings = [
                (name, _SCALAR_TYPES.get(hints[index], PineType.UNKNOWN)
                 if index < len(hints) else PineType.UNKNOWN)
                for index, name in enumerate(node.params)
            ]
            self._block(node.body, bindings)
        elif isinstance(node, VarDecl):
            self.visit(node.value)
            declared = node.type_hint in _SCALAR_TYPES
            pine_type = (
                _SCALAR_TYPES[node.type_hint] if declared
                else self.proof._certain_scalar_type(node.value)
            )
            self.proof.define(node.name, pine_type, declared=declared)
        elif isinstance(node, TupleAssign):
            self.visit(node.value)
            for name in node.names:
                self.proof.define(name, PineType.UNKNOWN)
        elif isinstance(node, IfStmt):
            self.visit(node.condition)
            self._block(node.body)
            self._block(node.else_body)
        elif isinstance(node, WhileStmt):
            self.visit(node.condition)
            self._block(node.body)
        elif isinstance(node, ForStmt):
            self.visit(node.start)
            self.visit(node.end)
            self.visit(node.step)
            self._block(node.body, [(node.var, PineType.UNKNOWN)])
        elif isinstance(node, ForInStmt):
            self.visit(node.iterable)
            self._block(node.body, [
                (name, PineType.UNKNOWN) for name in (node.vars or [node.var])
                if name is not None
            ])
        elif isinstance(node, SwitchStmt):
            self.visit(node.expr)
            for value, body in node.cases:
                self.visit(value)
                self._block(body)
            self._block(node.default_body)
        elif isinstance(node, FuncCall):
            for value in node.args:
                self.visit(value)
            for value in node.kwargs.values():
                self.visit(value)
            if isinstance(node.callee, Identifier):
                definitions = self.groups.get(node.callee.name)
                if definitions is not None:
                    self._select(node, definitions)
            else:
                self.visit(node.callee)
        else:
            for child in syntax_children(node):
                self.visit(child)


def _identity_allocator(program: Program):
    """Reserve authored names and the suffix families used for call sites."""
    occupied: set[str] = set()
    for node in _nodes(program):
        name = getattr(node, "name", None)
        if isinstance(name, str):
            occupied.add(name)
        occupied.update(getattr(node, "params", ()))
        if isinstance(node, TupleAssign):
            occupied.update(node.names)
        if isinstance(node, ForStmt):
            occupied.add(node.var)
        if isinstance(node, ForInStmt):
            occupied.update(node.vars or ([node.var] if node.var else []))
    ordered_names = sorted(occupied)

    def allocate(stem: str) -> str:
        identity = stem
        suffix = 2
        while True:
            family = identity + "_"
            index = bisect_left(ordered_names, family)
            if (identity not in occupied and
                    (index == len(ordered_names) or not ordered_names[index].startswith(family))):
                occupied.add(identity)
                return identity
            identity = f"{stem}_{suffix}"
            suffix += 1

    return allocate


def bind_visible_calls(root, visible, budget):
    for node in _nodes(root):
        if budget is not None:
            budget.check(node.loc, phase=Phase.ANALYZER)
        if isinstance(node, FuncCall) and isinstance(node.callee, Identifier):
            node.callee.name = visible.get(node.callee.name, node.callee.name)


def separate_builtin_functions(program: Program, budget: TimeBudget | None = None) -> None:
    """Bind bare calls before any pass interprets a built-in spelling."""
    from .analyzer.callable_history_names import AUTHORED_LOCAL_NAMES
    from .codegen.tables import SKIP_FUNC_NAMES

    bare = BUILTIN_FUNCTIONS.keys() | SKIP_FUNC_NAMES | _SCALAR_TYPES.keys() | {"barssince"}
    if not any(isinstance(stmt, FuncDef) and stmt.name in bare for stmt in program.body):
        return
    allocate = _identity_allocator(program)
    visible = {}
    for statement in program.body:
        # A definition is visible in its own body, so recursion and repeated
        # signatures still reach the ordinary declaration checks.
        if isinstance(statement, FuncDef) and statement.name in bare:
            name = statement.name
            if name not in visible:
                visible[name] = allocate(f"pf_user_{name}")
            statement.name = visible[name]
        bind_visible_calls(statement, visible, budget)
    program.annotations = {
        **(program.annotations or {}),
        AUTHORED_LOCAL_NAMES: {
            **(program.annotations or {}).get(AUTHORED_LOCAL_NAMES, {}),
            **{private: name for name, private in visible.items()},
        },
    }


def bind_table_methods(program: Program, budget: TimeBudget | None = None) -> None:
    """Make a method on a table the function it is.

    A table has no C++ value on which a method could be dispatched, so
    ``panel.row(0)`` calls a function whose first parameter is the table. A
    call the script's method cannot take is the table's own method of that
    name. A repeated definition, or one that never reads its receiver, keeps
    the checks of a method.
    """
    from .analyzer.callable_history_names import AUTHORED_LOCAL_NAMES

    definitions: dict[str, list[MethodDef]] = {}
    for statement in program.body:
        if isinstance(statement, MethodDef) and compact_type(statement.type_name) == "table":
            definitions.setdefault(statement.name, []).append(statement)
    signatures = {
        name: signature_from_method_def(methods[0]) for name, methods in definitions.items()
        if len(methods) == 1 and method_receiver_is_used(methods[0])
    }
    if not signatures:
        return
    allocate = _identity_allocator(program)
    names = {name: allocate(f"pf_table_{name}") for name in signatures}
    for node in _nodes(program):
        if budget is not None:
            budget.check(node.loc, phase=Phase.ANALYZER)
        callee = node.callee if isinstance(node, FuncCall) else None
        if (not isinstance(callee, MemberAccess) or callee.member not in names
                or not ValueBindings.is_table(callee.object)):
            continue
        try:
            bind_method_call(signatures[callee.member], node)
        except MethodBindError:
            continue
        receiver = callee.object
        node.callee = Identifier(name=names[callee.member], loc=callee.loc)
        node.args = [receiver, *node.args]
        order = (node.annotations or {}).get("call_arg_order")
        if isinstance(order, ArgOrder):
            node.annotations["call_arg_order"] = ArgOrder([receiver, *order])
    for index, statement in enumerate(program.body):
        if (isinstance(statement, MethodDef) and statement.name in names
                and compact_type(statement.type_name) == "table"):
            program.body[index] = FuncDef(
                name=names[statement.name], params=statement.params, body=statement.body,
                is_single_expr=statement.is_single_expr, loc=statement.loc,
                annotations=statement.annotations,
            )
    program.annotations = {
        **(program.annotations or {}),
        AUTHORED_LOCAL_NAMES: {
            **(program.annotations or {}).get(AUTHORED_LOCAL_NAMES, {}),
            **{private: f"table.{name}" for name, private in names.items()},
        },
    }


def bind_scalar_overloads(program: Program, *,
                          budget: TimeBudget | None = None) -> Program:
    """Resolve complete, distinct scalar signatures before name-keyed passes.

    Forward and recursive groups retain the previous behavior: every call must
    occur in a statement after the group's final definition. Qualifier-only
    distinctions and duplicate signatures also stay on their original path,
    including the existing duplicate-signature diagnostic.
    """
    separate_builtin_functions(program, budget)
    groups: dict[str, list[FuncDef]] = {}
    last_definition: dict[str, int] = {}
    for index, statement in enumerate(program.body):
        if isinstance(statement, FuncDef):
            groups.setdefault(statement.name, []).append(statement)
            last_definition[statement.name] = index
    groups = {
        name: definitions for name, definitions in groups.items()
        if len(definitions) > 1
        and all(
            len((definition.annotations or {}).get("param_type_hints", ()))
            == len(definition.params)
            and all(hint in _SCALAR_TYPES for hint in
                    (definition.annotations or {}).get("param_type_hints", ()))
            for definition in definitions
        )
        and len({
            tuple((definition.annotations or {})["param_type_hints"])
            for definition in definitions
        }) == len(definitions)
    }
    if not groups:
        return program
    for index, statement in enumerate(program.body):
        for node in _nodes(statement):
            if (isinstance(node, FuncCall) and isinstance(node.callee, Identifier)
                    and node.callee.name in groups
                    and index <= last_definition[node.callee.name]):
                groups.pop(node.callee.name)
            elif (isinstance(node, FuncDef) and node is not statement
                  and node.name in groups):
                groups.pop(node.name)
    if not groups:
        return program

    allocate = _identity_allocator(program)
    identities: dict[int, str] = {}
    for name, definitions in groups.items():
        for ordinal, definition in enumerate(definitions[:-1], 1):
            identities[id(definition)] = allocate(f"pf_overload_{name}_{ordinal}")
        identities[id(definitions[-1])] = name
    binder = _Binder(program, groups, identities, budget)
    for statement in program.body:
        binder.visit(statement)
    for definitions in groups.values():
        # Calls without an exact selection still use the final name. Its
        # signature alone cannot prove a mismatch for the original group.
        fallback = definitions[-1]
        fallback.annotations = {
            **(fallback.annotations or {}), "scalar_overload_fallback": True,
        }
        for definition in definitions:
            definition.name = identities[id(definition)]
    return program
