"""Resolve authored value uses by lexical scope and declaration position.

The type analyzer and emitter keep inventories of storage names. Those
inventories cannot establish whether a declaration is visible at a Pine use.
Keep the authored binding on the read itself so a copied request argument
retains its call-site environment.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from ..ast_nodes import (
    ArgOrder, ASTNode, Assignment, BinOp, EnumDecl, ForInStmt, ForStmt, FuncCall, FuncDef,
    Identifier, IfStmt, MemberAccess, MethodDef, NumberLiteral, Program, StrategyDecl, Subscript,
    SwitchStmt, Ternary, TupleAssign, TypeDecl, UnaryOp, VarDecl, WhileStmt,
)
from ..builtin_constants import is_namespace_value
from ..diagnostic_codes import render_diagnostic
from ..errors import CompileError, Diagnostic, Level, Phase
from ..library_inline import is_source_form
from ..limits import TimeBudget, iter_ast_nodes, syntax_children
from ..namespace_calls import NamespaceCalls, needs_own_name
from ..pine_spelling import expr_start
from ..security_contexts import GLOBAL_ANNOTATION
from ..written_types import WrittenTypes, format_arguments, text_argument
from .callable_history_names import _SCRIPT_NAMES_SEPARATED, AUTHORED_LOCAL_NAMES
from .diagnostics import DiagnosticsHelper
from .tables import BUILTIN_VARS


_VALUE_USE = "pf_authored_value_use"
_WRITE_DECL = "pf_write_declaration"
_RECEIVER_TYPE = "pf_receiver_type"
_TEXT_ENUM = "pf_text_enum"
_FORMAT_ENUM = "pf_format_enum"
_NAMESPACE_CALL = "pf_namespace_call"
_USED_NAMESPACES = "pf_used_namespaces"
_OMITTED_ARGUMENT = "pf_omitted_argument"
# The risk rules of a strategy are written in global scope only.
_GLOBAL_ONLY_CALLS = frozenset({
    "strategy.risk.allow_entry_in",
    "strategy.risk.max_cons_loss_days",
    "strategy.risk.max_drawdown",
    "strategy.risk.max_intraday_filled_orders",
    "strategy.risk.max_intraday_loss",
    "strategy.risk.max_position_size",
})


@dataclass(frozen=True)
class BindingInfo:
    """Describe an identifier's binding kind and declaring callable."""

    kind: str
    callable: str | None


@dataclass(frozen=True)
class _Binding:
    name: str
    declaration: int
    position: int
    kind: str
    callable: str | None = None
    # What a history read of the name reads (``ValueBindings.history_kind``).
    history: str | None = None


@dataclass(frozen=True)
class _ValueUse:
    binding: _Binding | None
    refusal: str | None = None
    # The name stands for a value by itself: no ``math`` of ``math.pi``.
    alone: bool = False


@dataclass
class _Scope:
    parent: _Scope | None
    kind: str
    callable: str | None = None
    declarations: dict[str, list[_Binding]] = field(default_factory=dict)

    def resolve(self, name: str, position: int) -> _Binding | None:
        scope = self
        while scope is not None:
            # Field labels are inventoried for default diagnostics, but are
            # never values available to another field's initializer.
            if scope.kind != "fields":
                for binding in reversed(scope.declarations.get(name, ())):
                    if binding.position < position:
                        return binding
            scope = scope.parent
        return None

    def enclosing(self, kind: str) -> _Scope | None:
        scope = self
        while scope is not None:
            if scope.kind == kind:
                return scope
            scope = scope.parent
        return None

    def inside(self, kind: str) -> bool:
        return self.enclosing(kind) is not None

    def declared_around(self, name: str) -> bool:
        """Whether the script gives the name to a variable around this scope."""
        scope = self.parent
        while scope is not None and scope.kind != "builtin":
            if name in scope.declarations:
                return True
            scope = scope.parent
        return False


def _declared_names(node: ASTNode):
    if isinstance(node, (FuncDef, MethodDef)):
        return tuple(node.params)
    if isinstance(node, VarDecl):
        return (node.name,)
    if isinstance(node, TupleAssign):
        return tuple(name for name in node.names if name != "_")
    if isinstance(node, ForStmt):
        return (node.var,)
    if isinstance(node, ForInStmt):
        return tuple(name for name in (node.vars or [node.var]) if name and name != "_")
    return ()


def callables_left_alone(program: Program) -> list[FuncDef | MethodDef]:
    """The functions and the methods that no line of the script reaches."""
    definitions: dict[str, list[FuncDef | MethodDef]] = {}
    pending = []
    for statement in program.body:
        if isinstance(statement, (FuncDef, MethodDef)):
            definitions.setdefault(statement.name, []).append(statement)
        else:
            pending.append(statement)
    while pending:
        for node, _ in iter_ast_nodes(pending.pop()):
            if isinstance(node, FuncCall):
                callee = node.callee
                name = callee.name if isinstance(callee, Identifier) else getattr(
                    callee, "member", None)
                pending += definitions.pop(name, ())
    return [definition for left in definitions.values() for definition in left]


def _is_written_quotient(value: ASTNode | None) -> bool:
    """Whether ``value`` is the quotient of two written numbers, as ``5 / 2``
    and ``-1.0 / 7.0`` are."""
    def number(part: ASTNode) -> bool:
        return isinstance(part, NumberLiteral) or (
            isinstance(part, UnaryOp) and part.op in ("-", "+") and number(part.operand))

    return (isinstance(value, BinOp) and value.op == "/"
            and number(value.left) and number(value.right))


class ValueBindings(DiagnosticsHelper):
    """Resolve reads, receivers and writes, and validate built-in call scope.

    A declaration is visible only at later positions in its own scope and
    descendant scopes. Inventorying the whole tree lets diagnostics retain
    their established wording; it never makes an inaccessible binding visible.
    Frozen use annotations contain no scope/tree references, so lowering can
    copy them without copying the lexical environment.
    """

    @staticmethod
    def copy_history_parameter(read: Subscript) -> str | None:
        """The scalar formal copied by this history read's local declaration."""
        return (read.annotations or {}).get("copy_history_parameter")

    @staticmethod
    def copied_history_parameters(func: FuncDef | MethodDef) -> tuple[str, ...]:
        return (func.annotations or {}).get("copied_history_parameters", ())

    @staticmethod
    def history_kind(read: Subscript) -> tuple[str, Identifier] | None:
        """What a history read reads, and the name that decides it, where
        TradingView may hold no history values: a loop's own variable, the
        first one in an operation, a local of a loop's body or a parameter."""
        pending = [read.object]
        while pending:
            node = pending.pop()
            if isinstance(node, (BinOp, UnaryOp, Ternary)):
                pending.extend(syntax_children(node))
                continue
            use = (node.annotations or {}).get(_VALUE_USE)
            binding = use.binding if isinstance(use, _ValueUse) else None
            if binding is None or binding.history is None:
                continue
            if node is read.object:
                return binding.history, node
            if binding.kind == "loop":
                return "operation", node
        return None

    def __init__(self, program: Program, filename: str,
                 budget: TimeBudget | None = None) -> None:
        self.program = program
        self._filename = filename
        self.budget = budget
        self.position = 0
        self.scopes: list[_Scope] = []
        self.uses: list[tuple[Identifier, _Scope, int, str]] = []
        self.calls: list[tuple[FuncCall, _Scope]] = []
        self.receivers: list[ASTNode] = []
        # The calls by the qualifier they start with: ``math`` of ``math.abs(x)``.
        self._qualified_calls: dict[int, FuncCall] = {}
        # The members by the same qualifier: ``pi`` of ``math.pi``.
        self._qualified_members: dict[int, str] = {}
        # The values whose method would be read as a namespace's function:
        # ``math`` of ``math.twice()``.
        self.namespace_like_receivers: dict[int, str] = {}
        self._local_global_only_calls: dict[int, str] = {}
        self.callable_declarations: dict[str, int] = {}
        self.call_owners: dict[int, str] = {}
        self._callable_key: str | None = None
        self._loop_depth = 0
        self.written_declarations: set[tuple[int, str]] = set()
        # Current-tree identities for numeric source queries. Authored-use
        # annotations can retain pre-lowering identities through a copy.
        self.declaration_bindings: dict[int, tuple[int, str] | None] = {}

    def _scope(self, parent: _Scope | None, kind: str,
               callable_name: str | None = None) -> _Scope:
        if callable_name is None and parent is not None:
            callable_name = parent.callable
        scope = _Scope(parent, kind, callable=callable_name)
        self.scopes.append(scope)
        return scope

    def _declare(self, scope: _Scope, name: str, node: ASTNode, kind: str,
                 history: str | None = None) -> None:
        if name == "_":
            return
        self.position += 1
        scope.declarations.setdefault(name, []).append(
            _Binding(name, id(node), self.position, kind, scope.callable, history),
        )

    def binding_of(self, node: Identifier) -> BindingInfo | None:
        """Return the kind and declaring callable recorded on this identifier."""
        use = (node.annotations or {}).get(_VALUE_USE)
        if not isinstance(use, _ValueUse) or use.binding is None:
            return None
        return BindingInfo(use.binding.kind, use.binding.callable)

    @staticmethod
    def has_value_binding(node: Identifier) -> bool:
        """Whether a namespace-shaped receiver names an authored value."""
        use = (node.annotations or {}).get(_VALUE_USE)
        return isinstance(use, _ValueUse) and use.binding is not None

    @staticmethod
    def is_no_value(node: Identifier) -> bool:
        """Whether a value is read by a name that neither the script nor Pine
        has given to one: ``strategy`` in ``x = strategy``."""
        use = (node.annotations or {}).get(_VALUE_USE)
        return isinstance(use, _ValueUse) and use.binding is None and use.alone

    @staticmethod
    def receiver_name(node: Identifier) -> str:
        """The bound value's storage name, including a renamed loop element."""
        use = (node.annotations or {}).get(_VALUE_USE)
        if isinstance(use, _ValueUse) and use.binding is not None:
            return use.binding.name
        return node.name

    @staticmethod
    def unbound_qualifier(callee) -> str | None:
        """A qualifier proven to have no value at the written call site.

        Synthetic receivers without a lexical lookup still need type dispatch.
        """
        if isinstance(callee, MemberAccess) and isinstance(callee.object, Identifier):
            use = (callee.object.annotations or {}).get(_VALUE_USE)
            if isinstance(use, _ValueUse) and use.binding is None:
                return callee.object.name
        return None

    @staticmethod
    def names_namespace(node) -> bool:
        """Whether a call's qualifier is a namespace or a type although the
        script declares a value of its name. What an inventory holds under
        that name is then not what the call starts with."""
        return bool((getattr(node, "annotations", None) or {}).get(_NAMESPACE_CALL))

    @staticmethod
    def bind_fieldless_receiver(receiver: Identifier, spec) -> None:
        """Keep the type known to have no fields after its lexical scope ends."""
        receiver.annotations = {**(receiver.annotations or {}), "fieldless_member_type": spec}

    @staticmethod
    def bind_collection_method(call: FuncCall, namespace: str) -> None:
        """Retain the intrinsic's owner after the receiver's scope ends."""
        call.annotations = {**(call.annotations or {}), "collection_method_namespace": namespace}

    @staticmethod
    def call_namespace(call: FuncCall, binding=None) -> str | None:
        """The builtin owner of a member call, in either calling convention."""
        if not isinstance(call.callee, MemberAccess):
            return None
        namespace = (call.annotations or {}).get("collection_method_namespace")
        if namespace is not None:
            return namespace
        receiver = call.callee.object
        if binding is not None or (receiver.annotations or {}).get(GLOBAL_ANNOTATION):
            return None
        return ValueBindings.namespace_name(receiver)

    @property
    def used_namespaces(self) -> frozenset[str]:
        """The namespaces the script uses although it has a value of their name."""
        return (self.program.annotations or {}).get(_USED_NAMESPACES, frozenset())

    def _find_used_namespaces(self, calls: NamespaceCalls, values: set[str]) -> frozenset[str]:
        """The namespaces with a function that is called or a constant or variable
        that is read, anywhere in the script. A library's own uses don't count."""
        used = set()
        # A type named like a namespace has a private name by now.
        written = (self.program.annotations or {}).get(AUTHORED_LOCAL_NAMES, {})
        for node, scope, position, role in self.uses:
            name = written.get(node.name, node.name)
            if (role != "qualifier" or name not in values
                    or scope.enclosing("global") is not self.global_scope):
                continue
            call = self._qualified_calls.get(id(node))
            if call is not None:
                found = calls.uses_namespace(call, name)
            else:
                # ``size.small`` of a parameter ``size`` is a field of its value.
                binding = scope.resolve(node.name, position)
                found = ((binding is None or binding.kind != "parameter")
                         and is_namespace_value(name, self._qualified_members[id(node)]))
            if found:
                used.add(name)
        # The walk leaves out the settings of strategy().
        for statement in self.program.body:
            if not isinstance(statement, StrategyDecl):
                continue
            for node, _ in iter_ast_nodes(statement):
                if isinstance(node, FuncCall) and calls.uses_namespace(node):
                    used.add(node.callee.object.name)
                elif (isinstance(node, MemberAccess) and isinstance(node.object, Identifier)
                        and is_namespace_value(node.object.name, node.member)):
                    used.add(node.object.name)
        return frozenset(used)

    @staticmethod
    def namespace_name(receiver, *, symbol=None, owner_spec=None) -> str | None:
        """Return the qualifier's spelling only if this read can name a namespace."""
        if not isinstance(receiver, Identifier):
            return None
        notes = receiver.annotations or {}
        fieldless = notes.get("fieldless_member_type")
        if ((owner_spec is not None and owner_spec.kind != "udt")
                or (fieldless is not None and (owner_spec is None or owner_spec == fieldless))):
            return receiver.name
        use = notes.get(_VALUE_USE)
        if isinstance(use, _ValueUse):
            binding = use.binding
            # A copied use keeps its original scope. A qualifier deliberately
            # left behind when its variable was renamed still names the builtin.
            if (binding is not None and binding.kind != "builtin"
                    and binding.name == receiver.name):
                return None
        elif (getattr(symbol, "_pf_decl_node_id", None) is not None
              or getattr(symbol, "_pf_parameter_owner", None) is not None
              or (owner_spec is not None and owner_spec.kind == "udt")):
            # A synthetic read can still have a resolved symbol or receiver type.
            return None
        return receiver.name

    @staticmethod
    def receiver_type(receiver) -> str | None:
        """The written type of a method call's receiver, None when not known."""
        return (getattr(receiver, "annotations", None) or {}).get(_RECEIVER_TYPE)

    @staticmethod
    def text_enum(call: FuncCall) -> str | None:
        """The enum whose member ``str.tostring`` makes a text of: its title,
        in whatever way the script writes the member. None for any other value."""
        return (call.annotations or {}).get(_TEXT_ENUM)

    @staticmethod
    def format_enum(value: ASTNode) -> str | None:
        """The enum that a value given to ``str.format`` is a member of, None
        for any other value."""
        return (value.annotations or {}).get(_FORMAT_ENUM)

    @staticmethod
    def is_table(receiver) -> bool:
        """Whether the receiver of a method call is a table, or the value that
        an order reads for an argument it leaves out."""
        return ValueBindings.receiver_type(receiver) == "table"

    @staticmethod
    def is_table_receiver(receiver) -> bool:
        """Whether a call on ``receiver`` is a table's own method or a function
        of the ``table`` namespace: a table has no C++ value."""
        return (ValueBindings.is_table(receiver)
                or ValueBindings.namespace_name(receiver) == "table")

    @staticmethod
    def declaration_of(node: Identifier) -> tuple[int, str] | None:
        """Read an authored variable declaration without visiting its use."""
        use = (node.annotations or {}).get(_VALUE_USE)
        if (not isinstance(use, _ValueUse) or use.binding is None
                or use.binding.kind not in ("global", "local")):
            return None
        return use.binding.declaration, use.binding.name

    def ctor_binding(self, node: Identifier) -> tuple[int, str] | None:
        """Use the current declaration unless this actual came from a caller."""
        if (node.annotations or {}).get(GLOBAL_ANNOTATION):
            # A payload actual was copied into the helper. Its caller bound
            # it already; a formal or local here cannot substitute for it.
            return self.declaration_of(node)
        return self.declaration_bindings.get(id(node))

    def read_omitted_argument(self, call: FuncCall, name: str, binding: _Binding,
                              scope: _Scope, position: int) -> None:
        """Let ``call`` read ``binding`` for the argument ``name`` it leaves
        out, like an argument written there."""
        read = Identifier(name=binding.name, loc=call.loc, annotations={
            _VALUE_USE: _ValueUse(binding), _OMITTED_ARGUMENT: True,
        })
        call.kwargs = {**call.kwargs, name: read}
        notes = call.annotations or {}
        order = notes.get("call_arg_order")
        if isinstance(order, ArgOrder):
            call.annotations = {**notes, "call_arg_order": ArgOrder([*order, read])}
        self.uses.append((read, scope, position, "value"))
        self.declaration_bindings[id(read)] = (binding.declaration, binding.name)
        self.receivers.append(read)

    @staticmethod
    def is_omitted_argument(node) -> bool:
        """Whether the script leaves this argument out (``read_omitted_argument``)."""
        return _OMITTED_ARGUMENT in (node.annotations or {})

    @staticmethod
    def is_ctor_parameter(node: Identifier) -> bool:
        use = (node.annotations or {}).get(_VALUE_USE)
        return (isinstance(use, _ValueUse) and use.binding is not None
                and use.binding.kind == "parameter")

    @staticmethod
    def write_declaration(node: Identifier) -> tuple[int, str] | None:
        return (node.annotations or {}).get(_WRITE_DECL)

    def bind_parameter_copy_history(self) -> None:
        """An immutable local copying a numeric parameter shares its history.

        Only a declaration executed on every invocation is an alias. A
        declaration inside another branch, a conversion, or a reassigned
        local needs storage of its own. Resolve by declaration, so shadowing
        either name cannot redirect a history read.
        """
        positions = None
        for func in self.program.body:
            if not isinstance(func, FuncDef):
                continue
            hints = dict(zip(func.params, (func.annotations or {}).get("param_type_hints", ())))
            aliases = {}
            for stmt in func.body:
                if (not isinstance(stmt, VarDecl) or stmt.is_var or stmt.is_varip
                        or not isinstance(stmt.value, Identifier)):
                    continue
                actual = stmt.value
                key = id(stmt), stmt.name
                param = id(func), actual.name
                if (self.declaration_bindings.get(id(actual)) == param
                        and hints.get(actual.name) in ("float", "int")
                        and (not stmt.type_hint or stmt.type_hint == hints[actual.name])
                        and key not in self.written_declarations
                        and param not in self.written_declarations):
                    aliases[key] = actual
            if not aliases:
                continue
            # Share an existing series, but keep a scalar parameter scalar.
            indexed = set()
            copied_parameters = set()
            copies = []
            for read, _ in iter_ast_nodes(func):
                if not isinstance(read, Subscript) or not isinstance(read.object, Identifier):
                    continue
                key = self.declaration_bindings.get(id(read.object))
                if key in aliases:
                    copies.append((read, aliases[key]))
                elif key is not None and key[0] == id(func):
                    indexed.add(key[1])
            for read, actual in copies:
                receiver = read.object
                # Keep the source location of the read. The binder must
                # still see the formal, not a later declaration of its name.
                if positions is None:
                    positions = {id(node): (scope, pos) for node, scope, pos, _ in self.uses}
                scope, position = positions[id(receiver)]
                binding = scope.resolve(actual.name, position)
                if binding is not None and binding.declaration == id(func):
                    if actual.name in indexed:
                        read.object = replace(actual, loc=receiver.loc)
                        self.declaration_bindings[id(read.object)] = (id(func), actual.name)
                    else:
                        # A skipped call holds the last argument. Retain its
                        # identity without imposing a series on every caller.
                        read.annotations = {
                            **(read.annotations or {}), "copy_history_parameter": actual.name,
                        }
                        copied_parameters.add(actual.name)
            if copied_parameters:
                func.annotations = {
                    **(func.annotations or {}),
                    "copied_history_parameters": tuple(
                        p for p in func.params if p in copied_parameters),
                }

    def _record_write(self, node: Identifier, key: tuple[int, str]) -> None:
        self.written_declarations.add(key)
        node.annotations = {**(node.annotations or {}), _WRITE_DECL: key}

    @staticmethod
    def writes_by_declaration(program: Program) -> dict[tuple[int, str], set[int]]:
        """Every authored assignment, including writes inside expression blocks."""
        writes: dict[tuple[int, str], set[int]] = {}
        for node, _ in iter_ast_nodes(program):
            if isinstance(node, Assignment) and isinstance(node.target, Identifier):
                binding = ValueBindings.write_declaration(node.target)
                if binding is not None:
                    writes.setdefault(binding, set()).add(id(node))
        return writes

    def _check_declared_once(self, scope: _Scope, name: str, node: ASTNode) -> None:
        """One scope gives a name to one variable: TradingView refuses the
        second (CE10095). A function's parameters belong to the scope of its
        body. The body of a loop may give the name of the loop's own variable
        to one of its own."""
        if (is_source_form(self.program) and is_source_form(node)
                and any(item.kind != "loop" for item in scope.declarations.get(name, ()))):
            self._error(
                f'"{name}" is already defined in this scope. Use another name, '
                "or write := to change the value of an existing variable.", node.loc)

    def _check_shadowed_built_ins(self) -> None:
        """TradingView refuses a variable with the name of a built-in one that a
        line above has read (CE10190).

        That is recorded where both stand among the script's own lines. It isn't
        for a read in a function or a block, for a variable of a block or of a
        tuple, for a parameter, and for a read in the variable's own first value:
        there each name keeps meaning what can be seen from its place."""
        if (not is_source_form(self.program)
                or _SCRIPT_NAMES_SEPARATED in (self.program.annotations or {})):
            return  # The names are no longer those that the script wrote.
        declarations = {
            stmt.name: stmt for stmt in self.program.body
            if isinstance(stmt, VarDecl) and stmt.name in BUILTIN_VARS}
        read: dict[str, set[int]] = {}
        for node, scope, _position, role in self.uses if declarations else ():
            if (role == "value" and scope is self.global_scope
                    and self.declaration_bindings[id(node)] is None):
                read.setdefault(node.name, set()).add(id(node))
        diagnostics = []
        for name, stmt in declarations.items():
            own = {id(part) for part, _ in iter_ast_nodes(stmt)}
            if read.get(name, own) <= own:
                continue
            message, hint = render_diagnostic("PF-E2116", {"name": name})
            diagnostics.append(Diagnostic(
                level=Level.ERROR, phase=Phase.ANALYZER, location=stmt.loc,
                message=message, hint=hint,
            ))
        if diagnostics:
            raise CompileError(diagnostics)

    def below_a_namesake(self) -> set[tuple[int, str]]:
        """The declarations that stand below a parameter, a local or a loop's
        variable of their name, in a callable or in a block of the script."""
        return {
            (item.declaration, name)
            for scope in self.scopes
            for name, declarations in scope.declarations.items()
            for item in declarations
            if getattr(scope.resolve(name, item.position), "kind", None)
            in ("parameter", "local", "loop")
        }

    def block_namesakes(self) -> set[tuple[int, str]]:
        """A block's declarations whose name a scope around the block declares
        too, above the block or below it."""
        return {
            (item.declaration, name)
            for scope in self.scopes if scope.kind == "block"
            for name, declarations in scope.declarations.items()
            if scope.declared_around(name)
            for item in declarations
        }

    def reads_a_namesake(self) -> set[tuple[int, str]]:
        """The plain declarations whose own value reads the variable of their
        name further out, as ``x = x * 2`` does."""
        reading = set()
        for node, _ in iter_ast_nodes(self.program):
            if (not isinstance(node, VarDecl) or node.value is None
                    or node.is_var or node.is_varip):
                continue
            if self.budget is not None:
                self.budget.check(node.loc, Phase.ANALYZER)
            inside = [part for part, _ in iter_ast_nodes(node.value)]
            read = {self.ctor_binding(part) for part in inside if isinstance(part, Identifier)}
            # A declaration in the value itself is not further out.
            own = {(id(part), node.name) for part in inside}
            if any(key[1] == node.name for key in read - own - {None}):
                reading.add((id(node), node.name))
        return reading

    def hiding_a_default(self) -> set[tuple[int, str]]:
        """The parameters, locals and loop variables that have the name of a
        variable which a default reads, where a call in their scope leaves
        that argument out.

        A default reads the names around the function it belongs to. The C++
        writes it into the call, where the caller's variable would answer."""
        # By name, each definition's parameters with what their defaults read.
        callables: dict[str, list[list[tuple[str, set[str]]]]] = {}

        def left_out(call: FuncCall) -> set[str]:
            dotted = isinstance(call.callee, MemberAccess)
            name = getattr(call.callee, "member" if dotted else "name", None)
            return {read for parameters in callables.get(name, ())
                    for parameter, names in parameters[dotted + len(call.args):]
                    if parameter not in call.kwargs for read in names}

        for stmt in self.program.body:
            if not isinstance(stmt, (FuncDef, MethodDef)):
                continue
            parameters = []
            for parameter, default in zip(
                    stmt.params, (stmt.annotations or {}).get("param_defaults", ())):
                names = set()
                for node, _ in iter_ast_nodes(default) if default is not None else ():
                    if isinstance(node, Identifier) and self.has_value_binding(node):
                        names.add(node.name)
                    elif isinstance(node, FuncCall):
                        names |= left_out(node)
                parameters.append((parameter, names))
            callables.setdefault(stmt.name, []).append(parameters)
        hiding = set()
        for call, scope in self.calls:
            if self.budget is not None:
                self.budget.check(call.loc, Phase.ANALYZER)
            names = left_out(call)
            while names and scope.kind != "global":
                hiding.update((item.declaration, name) for name in names
                              for item in scope.declarations.get(name, ()))
                scope = scope.parent
        return hiding

    def check_use(self, node: Identifier) -> None:
        use = (node.annotations or {}).get(_VALUE_USE)
        if (not isinstance(use, _ValueUse) or use.binding is not None
                or use.refusal is None):
            return
        if use.refusal == "write":
            self._error(f"Undefined variable: '{node.name}'", node.loc)
        if use.refusal == "late_global":
            self._error(
                f"Global variable '{node.name}' is read before its declaration "
                "in a function.",
                node.loc,
            )
        if use.refusal == "outside":
            self._error(
                f"Block-local variable '{node.name}' is read outside its block.",
                node.loc,
            )
        self._error(
            f"Variable '{node.name}' is not declared in the current lexical scope before this use.",
            node.loc,
        )

    def rename_declarations(self, names: dict[tuple[int, str], str], *,
                            value_receivers: set[int] | None = None) -> None:
        """Rename only uses resolved to these exact current-tree declarations.

        Keep copied authored-use metadata consistent for the next analysis.
        Initializers and earlier global reads retain their exact bindings;
        parameter uses change only when their declaring callable is selected.
        When separating script variables, only the qualifiers in
        ``value_receivers`` follow the declaration. A namespace constant
        such as ``dayofweek.monday`` keeps its spelling.
        """
        for node, _scope, _position, role in self.uses:
            # An argument copied into a helper keeps its caller's declaration.
            key = self.ctor_binding(node)
            if key not in names:
                continue
            if self.budget is not None:
                self.budget.check(node.loc, Phase.ANALYZER)
            spelling = names[key]
            if (role != "qualifier" or value_receivers is None
                    or id(node) in value_receivers):
                node.name = spelling
            self.declaration_bindings[id(node)] = (key[0], spelling)
            if role == "write":
                self.written_declarations.discard(key)
                self._record_write(node, (key[0], spelling))
            self.follow_declaration(node, key[0], spelling)

    @staticmethod
    def follow_declaration(node: Identifier, declaration: int, name: str) -> None:
        """Let the authored use that ``node`` keeps name the declaration it
        belongs to now: one that got another name, or the copy of one."""
        use = (node.annotations or {}).get(_VALUE_USE)
        if isinstance(use, _ValueUse) and use.binding is not None:
            node.annotations[_VALUE_USE] = replace(
                use, binding=replace(use.binding, name=name, declaration=declaration))

    def _missing(self, name: str, scope: _Scope, position: int,
                 role: str) -> str | None:
        # These distinctions choose an existing diagnostic, not visibility.
        # Every caller has already failed the same _Scope.resolve lookup.
        if role == "write":
            return "write"
        if role == "qualifier":
            # An unavailable value leaves the namespace/type handler in charge.
            return None
        fields = scope.enclosing("fields")
        declarations = [
            binding for owner in self.scopes
            if owner.kind != "builtin"
            and (owner.kind != "fields" or owner is fields)
            for binding in owner.declarations.get(name, ())
        ]
        if not declarations:
            # Wholly unknown values/type qualifiers keep the analyzer's and
            # emitter's existing fallback, warning or specialized diagnostic.
            # The measured scope rule concerns an authored declaration that
            # is unavailable at this use.
            return None
        if scope.inside("default"):
            return "unbound"
        globals_ = self.global_scope.declarations.get(name, ())
        if scope.inside("callable") and any(b.position > position for b in globals_):
            return "late_global"
        # Retain PF-E2054 for inaccessible loop binders, including a use before
        # their loop, and PF-E2075 for a later ordinary declaration.
        if any(binding.kind == "loop" for binding in declarations):
            return "outside"
        if any(binding.position > position for binding in declarations):
            return "unbound"
        return "outside"

    def resolve(self) -> None:
        from .v6_forms import validate_v6_forms
        validate_v6_forms(self.program, self._filename, self.budget)
        # Import after Analyzer has loaded; reuse its namespace inventory.
        from .base import _BUILTIN_NAMESPACE_NAMES

        # Keep qualifiers until declarations are known: a visible value binds
        # normally, and a missing value leaves namespace/type handling intact.
        self.namespaces = _BUILTIN_NAMESPACE_NAMES | {
            node.name for node, _ in iter_ast_nodes(self.program)
            if isinstance(node, (TypeDecl, EnumDecl))
        }
        self.builtins = self._scope(None, "builtin")
        self.builtins.declarations = {
            name: [_Binding(name, 0, 0, "builtin")]
            for name in BUILTIN_VARS
        }
        # The linker gives every imported global a unique spelling. The
        # script can read those globals, but its own declarations must not
        # capture a builtin in a definition inserted after them.
        linked = self._scope(self.builtins, "global")
        self.global_scope = self._scope(linked, "global")
        for stmt in self.program.body:
            scope = linked if (stmt.annotations or {}).get("library") else self.global_scope
            self._visit(stmt, scope)
        calls = NamespaceCalls(self.program)
        values = {name for scope in self.scopes if scope.kind not in ("builtin", "fields")
                  for name in scope.declarations}
        if (not values.isdisjoint(_BUILTIN_NAMESPACE_NAMES)
                and _USED_NAMESPACES not in (self.program.annotations or {})):
            # Read from the tree as written: later passes add calls and private
            # names of their own.
            self.program.annotations = {
                **(self.program.annotations or {}),
                _USED_NAMESPACES: self._find_used_namespaces(calls, values),
            }
        for node, scope, position, role in self.uses:
            if self.budget is not None:
                self.budget.check(node.loc, Phase.ANALYZER)
            binding = scope.resolve(node.name, position)
            if (role == "qualifier" and node.name in values
                    and (call := self._qualified_calls.get(id(node))) is not None):
                binding = self._qualifier_binding(node, binding, calls, call)
                if (binding is None and needs_own_name(call)
                        and not calls.names_function(call)):
                    # Neither the namespace nor a type of this name has such a
                    # function: ``math.twice()`` above the declaration of
                    # ``math``.
                    role = "read"
            self.declaration_bindings[id(node)] = (
                (binding.declaration, binding.name)
                if binding is not None and binding.kind != "builtin" else None
            )
            if role == "write" and binding is not None:
                self._record_write(node, (binding.declaration, binding.name))
            origin = (node.annotations or {}).get(_VALUE_USE)
            if not isinstance(origin, _ValueUse):
                # Check the written scope once. Lowering can copy an authored
                # argument into a different scope without moving its Pine call.
                function_name = self._local_global_only_calls.get(id(node))
                if function_name is not None and binding is None:
                    self._error(f"Cannot use '{function_name}' in local scope.", node.loc)
                if (role == "write" and binding is not None and binding.kind == "global"
                        and scope.inside("callable")):
                    self._error(
                        f"Cannot modify global variable '{node.name}' in function", node.loc)
                origin = _ValueUse(
                    binding,
                    None if binding is not None else self._missing(
                        node.name, scope, position, role,
                    ),
                    role == "value",
                )
                node.annotations = {**(node.annotations or {}), _VALUE_USE: origin}
            self.check_use(node)
        self._check_shadowed_built_ins()
        self._check_defaults()
        from .qualifiers import check_na_declarations
        check_na_declarations(self, self._filename)
        # Only a script with an enum can make a text of a member of one.
        texts = self.calls if any(
            isinstance(node, EnumDecl) for node in self.program.body) else ()
        if self.receivers or texts:
            types = WrittenTypes(self.program, self.ctor_binding)
            for receiver in self.receivers:
                if self.budget is not None:
                    self.budget.check(receiver.loc, Phase.ANALYZER)
                receiver.annotations = {
                    **(receiver.annotations or {}), _RECEIVER_TYPE: types.type_of(receiver),
                }
            for call, _scope in texts:
                value = text_argument(call)
                noted = [] if value is None else [(call, _TEXT_ENUM, value)]
                noted += [(value, _FORMAT_ENUM, value) for value in format_arguments(call)]
                for holder, note, value in noted:
                    if self.budget is not None:
                        self.budget.check(call.loc, Phase.ANALYZER)
                    enum = types.enum_of(value)
                    # A call that was copied can show less than where it was written.
                    if enum is not None:
                        holder.annotations = {**(holder.annotations or {}), note: enum}

    def _check_defaults(self) -> None:
        """TradingView refuses a variable of the script as the default of a
        parameter (CE10132), and the quotient of two written numbers as that of
        a parameter or a field (CE10134).

        A ``const`` variable, a call and any other calculation, ``1 + 2`` too,
        are taken as before, and so are ``na`` beside a variable of that name
        and every default of a function that nothing calls: nothing is recorded
        for them. The names are read here, before a constant can take the place
        of one."""
        if (not is_source_form(self.program)
                or _SCRIPT_NAMES_SEPARATED in (self.program.annotations or {})):
            return
        constants = {id(stmt) for stmt in self.program.body if isinstance(stmt, VarDecl)
                     and (stmt.annotations or {}).get("qualifier") == "const"}
        left_alone = {id(stmt) for stmt in callables_left_alone(self.program)}
        for stmt in self.program.body:
            notes = stmt.annotations or {}
            if "library" in notes or id(stmt) in left_alone:
                continue
            # A field's variable is refused with its calls, where its type is read.
            is_type = isinstance(stmt, TypeDecl)
            for default in ([field.default for field in stmt.fields] if is_type
                            else notes.get("param_defaults", ())):
                binding = (self.declaration_bindings.get(id(default))
                           if isinstance(default, Identifier) and default.name != "na"
                           and not is_type else None)
                if (binding is not None and binding[0] not in constants
                        or _is_written_quotient(default)):
                    self._error(
                        "The default value cannot be a function, variable or calculation.",
                        expr_start(default).loc or default.loc)

    def _qualifier_binding(self, node: Identifier, binding: _Binding | None,
                           calls: NamespaceCalls, call: FuncCall) -> _Binding | None:
        """The value a call's qualifier names, None for the namespace or type.
        A copied call keeps what it meant where it was written."""
        written = (node.annotations or {}).get(_VALUE_USE)
        if isinstance(written, _ValueUse):
            if written.binding is None:
                binding = None
        else:
            if calls.names_function(call):
                binding = None
            if binding is None:
                node.annotations = {**(node.annotations or {}), _NAMESPACE_CALL: True}
        if binding is not None and needs_own_name(call):
            self.namespace_like_receivers[id(node)] = node.name
        return binding

    def _record_local_namespace_call(self, callee: ASTNode) -> None:
        members = []
        root = callee
        while isinstance(root, MemberAccess):
            members.append(root.member)
            root = root.object
        if isinstance(root, Identifier):
            name = ".".join((root.name, *reversed(members)))
            if name in _GLOBAL_ONLY_CALLS:
                self._local_global_only_calls[id(root)] = name

    def _body(self, body: list, scope: _Scope) -> None:
        for stmt in body:
            self._visit(stmt, scope)

    def _block(self, body: list, parent: _Scope) -> None:
        self._body(body, self._scope(parent, "block"))

    def _loop_body(self, body: list, scope: _Scope) -> None:
        self._loop_depth += 1
        self._body(body, scope)
        self._loop_depth -= 1

    def _default(self, value: ASTNode | None, parent: _Scope) -> None:
        # Defaults keep main's handling of preceding globals. Parameters and
        # fields do not introduce value bindings in the default's environment.
        if value is not None:
            self._visit(value, self._scope(parent, "default"))

    def _visit(self, node: ASTNode | None, scope: _Scope) -> None:
        if node is None:
            return
        self.position += 1
        if self.budget is not None:
            self.budget.check(node.loc, Phase.ANALYZER)
        if isinstance(node, Identifier):
            self.uses.append((node, scope, self.position, "value"))
        elif isinstance(node, StrategyDecl):
            # Strategy settings have their own source-ordered constant
            # resolver and diagnostics; they are not runtime value reads.
            return
        elif isinstance(node, (FuncDef, MethodDef)):
            if scope.kind != "global":
                if not is_source_form(node):
                    return
                # Preserve the structural definition errors ahead of value
                # resolution in a body that cannot legally be a callable.
                if isinstance(node, FuncDef):
                    if scope.inside("callable"):
                        self._error(
                            f"Function '{node.name}' cannot be defined inside a function.",
                            node.loc,
                        )
                    self._error(
                        f"Function '{node.name}' cannot be defined inside a local block.",
                        node.loc,
                    )
                return
            for value in (node.annotations or {}).get("param_defaults", ()):
                self._default(value, scope)
            local = self._scope(scope, "callable", node.name)
            key = f"{node.type_name}.{node.name}" if isinstance(node, MethodDef) else node.name
            self.callable_declarations[key] = id(node)
            for name in node.params:
                self._declare(local, name, node, "parameter", "parameter")
            self._callable_key = key
            self._body(node.body, local)
            self._callable_key = None
        elif isinstance(node, TypeDecl):
            fields = self._scope(scope, "fields")
            for item in node.fields:
                self._default(item.default, fields)
                self._declare(fields, item.name, node, "field")
        elif isinstance(node, (VarDecl, TupleAssign)):
            self._visit(node.value, scope)
            for name in _declared_names(node):
                self._check_declared_once(scope, name, node)
                self._declare(
                    scope, name, node, "global" if scope.kind == "global" else "local",
                    "loop local" if self._loop_depth else None,
                )
        elif isinstance(node, Assignment):
            # Locate the first offending authored use, including a write to a
            # declaration whose storage survived its lexical scope.
            if isinstance(node.target, Identifier):
                self.position += 1
                self.uses.append((node.target, scope, self.position, "write"))
            else:
                self._visit(node.target, scope)
            self._visit(node.value, scope)
        elif isinstance(node, IfStmt):
            self._visit(node.condition, scope)
            self._block(node.body, scope)
            self._block(node.else_body, scope)
        elif isinstance(node, ForStmt):
            self._visit(node.start, scope)
            local = self._scope(scope, "block")
            for name in _declared_names(node):
                self._declare(local, name, node, "loop", "counter")
            self._visit(node.end, local)
            self._visit(node.step, local)
            self._loop_body(node.body, local)
        elif isinstance(node, ForInStmt):
            self._visit(node.iterable, scope)
            local = self._scope(scope, "block")
            for name in _declared_names(node):
                self._declare(local, name, node, "loop", "pair" if node.vars else "element")
            self._loop_body(node.body, local)
        elif isinstance(node, WhileStmt):
            self._visit(node.condition, scope)
            self._loop_body(node.body, self._scope(scope, "block"))
        elif isinstance(node, SwitchStmt):
            self._visit(node.expr, scope)
            for expr, body in node.cases:
                self._visit(expr, scope)
                self._block(body, scope)
            self._block(node.default_body, scope)
        elif isinstance(node, FuncCall):
            self.calls.append((node, scope))
            if self._callable_key is not None:
                self.call_owners[id(node)] = self._callable_key
            # A bare callee is a callable label, not a value-variable read.
            if not isinstance(node.callee, Identifier):
                if scope.kind != "global":
                    self._record_local_namespace_call(node.callee)
                if isinstance(node.callee, MemberAccess):
                    self._qualified_calls[id(node.callee.object)] = node
                self._visit(node.callee, scope)
                # Like a read, a receiver copied into another scope keeps
                # the type it had where it was written.
                if (isinstance(node.callee, MemberAccess)
                        and _RECEIVER_TYPE not in (node.callee.object.annotations or {})):
                    self.receivers.append(node.callee.object)
            order = (node.annotations or {}).get("call_arg_order")
            for arg in order if order is not None else [*node.args, *node.kwargs.values()]:
                self._visit(arg, scope)
        elif isinstance(node, MemberAccess):
            if (isinstance(node.object, Identifier)
                    and node.object.name in self.namespaces):
                self.position += 1
                self._qualified_members[id(node.object)] = node.member
                self.uses.append((node.object, scope, self.position, "qualifier"))
            else:
                self._visit(node.object, scope)
        else:
            for child in reversed(list(syntax_children(node))):
                self._visit(child, scope)
