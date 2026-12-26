"""Numeric source evidence shared by reassignment storage and counted loops."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto

from .ast_nodes import (
    Assignment, BinOp, BoolLiteral, ExprStmt, ForStmt, FuncCall, FuncDef, Identifier,
    IfStmt, MemberAccess, MethodDef, NaLiteral, NumberLiteral, Subscript,
    SwitchStmt, Ternary, TupleAssign, TupleLiteral, UnaryOp, VarDecl,
)
from .limits import iter_ast_nodes
from .errors import CompileError, Diagnostic, Level, Phase
from .intrinsic_binding import deciding_arguments
from .matrix_overloads import MATRIX_ARITHMETIC, matrix_number_spec, matrix_result_spec
from .pine_spelling import member_path
from .source_dialect import BoundEvaluation, Continuation, LoopRules, StepRule
from .symbols import PineType, TypeSpec, method_receiver_type_name
from . import signatures as sigs


_INT = TypeSpec.primitive("int")
_FLOAT = TypeSpec.primitive("float")
_BOOL = TypeSpec.primitive("bool")
_NA = TypeSpec.primitive("na")
FLOAT_REASSIGNMENT = "pf_float_reassignment"
_COUNTED_LOOP = "pf_counted_loop"


class HeaderUse(Enum):
    INDEPENDENT = auto()
    STEP_ONLY = auto()
    END = auto()


@dataclass(frozen=True, slots=True)
class CountedLoop:
    """A typed counter and the schedule for reading its header operands."""

    continuation: Continuation
    bound: BoundEvaluation
    step: StepRule
    header_use: HeaderUse
    # The script counts in whole numbers. A counter that can be infinite is held
    # in a double and counts like a float all the same.
    whole: bool = False

    @property
    def counter_type(self) -> PineType:
        return self.continuation.value

    @property
    def cpp_type(self) -> str:
        return "double" if self.counter_type == PineType.FLOAT else "int"

    @property
    def refreshes_end(self) -> bool:
        return self.bound is BoundEvaluation.EACH_TEST

    @property
    def binds_header(self) -> bool:
        return self.header_use is not HeaderUse.INDEPENDENT

    def direction_counter(self, start):
        """Counter visible to the initial end and step, before the first test."""
        return 0 if self.refreshes_end else start


def counted_loop(node: ForStmt) -> CountedLoop:
    """Read the analysis result, including on a copy of a typed body."""
    return node.annotations[_COUNTED_LOOP]


def _header_use(node, bindings):
    """Only reads bound to this declaration see the new counter."""
    counter = (id(node), node.var)
    for expression, use in ((node.end, HeaderUse.END), (node.step, HeaderUse.STEP_ONLY)):
        if expression is not None and any(
            isinstance(part, Identifier) and bindings.get(id(part)) == counter
            for part, _depth in iter_ast_nodes(expression)
        ):
            return use
    return HeaderUse.INDEPENDENT


def for_in_element_spec(iterable: TypeSpec | None) -> TypeSpec | None:
    if iterable is None or iterable.element is None:
        return None
    if iterable.kind == "array":
        return iterable.element
    if iterable.kind == "matrix":
        return TypeSpec.array(iterable.element)
    return None


def _hint_spec(hint):
    hint = (hint or "").replace(" ", "")
    if hint in {"int", "float"}:
        return _FLOAT if hint == "float" else _INT
    if hint.startswith("matrix<") and hint.endswith(">"):
        element = _hint_spec(hint[7:-1])
        return TypeSpec.matrix(element) if element is not None else None
    if hint.endswith("[]"):
        element = _hint_spec(hint[:-2])
    elif hint.startswith("array<") and hint.endswith(">"):
        element = _hint_spec(hint[6:-1])
    else:
        return None
    return TypeSpec.array(element) if element is not None else None


def _checked_spec(spec):
    """The type TradingView checks: a whole number that we keep wide is an int."""
    return _INT if spec == TypeSpec.primitive("int64") else spec


def _terminal(body):
    node = body[-1] if body else None
    return node.expr if isinstance(node, ExprStmt) else node


def _given(definition, call):
    """What a call gives each parameter, by name: its default where the call
    leaves it out. None for a call with a dot, which never means a function."""
    from .analyzer.callable_history_names import authored_callable_parameters

    args = call.args
    if isinstance(call.callee, MemberAccess):
        if not isinstance(definition, MethodDef):
            return None
        args = [call.callee.object, *args]
    defaults = (definition.annotations or {}).get("param_defaults", ())
    given = {}
    for index, keyword in enumerate(authored_callable_parameters(definition)):
        name = definition.params[index]
        given[name] = (
            args[index] if index < len(args) else
            call.kwargs.get(name, call.kwargs.get(
                keyword, defaults[index] if index < len(defaults) else None)))
    return given


def _join(specs):
    specs = [spec for spec in specs if spec != _NA]
    if any(spec == _FLOAT for spec in specs):
        return _FLOAT
    if specs and all(spec == _INT for spec in specs):
        return _INT
    if specs and specs[0] is not None and all(spec == specs[0] for spec in specs):
        return specs[0]
    return None


def _written_value(node):
    """What a variable holds after a write: ``n /= 2`` writes ``n / 2``."""
    if node.op == ":=":
        return node.value
    return BinOp(left=node.target, op=node.op[:-1], right=node.value, loc=node.loc)


def _is_whole_syminfo_number(node):
    """Whether a value is an int of the symbol that we keep as a float."""
    return (isinstance(node, MemberAccess) and isinstance(node.object, Identifier)
            and f"{node.object.name}.{node.member}" in sigs.SYMINFO_WHOLE_NUMBERS)


def _is_number(node):
    """Whether a value is a number as the script writes it, signed or not."""
    while isinstance(node, UnaryOp) and node.op in {"+", "-"}:
        node = node.operand
    return isinstance(node, NumberLiteral)


class LoopTypeSources:
    """Syntax inventory and numeric proofs; no C++ or analyzer fallback types."""

    def __init__(self, ast):
        from .analyzer.value_bindings import ValueBindings

        self.declarations = {}
        self.functions = {}
        self.methods = set()  # the names of the script's own methods
        self.calls = {}  # all written calls, including those after the loop
        self._starts = None
        self.written_parameters = {}  # declared hints by parameter binding
        self.parameter_hints = {}  # numeric types for reads with only a scope
        # Every write to a variable: its target and the value it leaves there.
        self.writes = []
        # The declarations a write is bound to, by identity.
        self.written = set()
        # Those that only a mean of ints gives a fraction, by identity.
        self.means = set()
        self.loop_headers: dict[int, ForStmt] = {}
        self.bound_loops: dict[int, LoopRules | CountedLoop] = {}
        # The function around a call, by the call, and around a loop, by its start.
        self.around = {}
        self._queries = None  # those of ``queries_of``, for one set of bindings
        for node, _depth in iter_ast_nodes(ast):
            if isinstance(node, Assignment) and isinstance(node.target, Identifier):
                self.writes.append((node.target, _written_value(node)))
                binding = ValueBindings.write_declaration(node.target)
                if binding is not None:
                    self.written.add(binding[0])
            if isinstance(node, (VarDecl, TupleAssign, ForStmt, FuncDef, MethodDef)):
                self.declarations[id(node)] = node
            if isinstance(node, FuncCall):
                callee = node.callee
                if isinstance(callee, Identifier):
                    self.calls.setdefault(callee.name, []).append(node)
                elif (isinstance(callee, MemberAccess)
                      and ValueBindings.unbound_qualifier(callee) is None):
                    self.calls.setdefault(callee.member, []).append(node)
            if isinstance(node, ForStmt):
                self.loop_headers[id(node.start)] = node
                self.bound_loops[id(node.start)] = (
                    (node.annotations or {}).get(_COUNTED_LOOP, node.rules)
                )
            if isinstance(node, (FuncDef, MethodDef)):
                if isinstance(node, MethodDef):
                    self.methods.add(node.name)
                    scope = f"method_{node.type_name}_{node.name}"
                else:
                    self.functions.setdefault(node.name, []).append(node)
                    scope = f"func_{node.name}"
                hints = (node.annotations or {}).get("param_type_hints", ())
                for index, name in enumerate(node.params):
                    hint = hints[index] if index < len(hints) else None
                    self.written_parameters[id(node), name] = hint
                    self.parameter_hints.setdefault((scope, name), []).append(_hint_spec(hint))
                for part, _depth in iter_ast_nodes(node):
                    if isinstance(part, (ForStmt, FuncCall)):
                        part = part.start if isinstance(part, ForStmt) else part
                        self.around[id(part)] = node

    def start_type(self, start, bindings):
        """The checked type of a start, shared by all copies of the loop."""
        if self._starts is None or self._starts.bindings is not bindings:
            self._starts = _LoopStartQuery(self, bindings)
        return self._starts.infer(start)

    def queries_of(self, function, bindings):
        """A type query for each way that the script reaches a function, with
        what the calls give its parameters without a type: TradingView types
        the body once for every one of them. The script's own lines, for which
        ``function`` is None, have one, and a body that nobody calls has none."""
        if self._queries is None or self._queries[0] is not bindings:
            self._queries = bindings, {id(None): {(): _PineTypeQuery(self, bindings)}}
        known = self._queries[1]
        if id(function) not in known:
            # Noted before its calls are read, for one that calls itself.
            found = known[id(function)] = {}
            names = [name for name in function.params
                     if not self.written_parameters[id(function), name]]
            for call in self.calls.get(function.name, ()):
                given = _given(function, call)
                if given is None:
                    continue
                for caller in self.queries_of(self.around.get(id(call)), bindings):
                    if (isinstance(function, MethodDef) and function.type_name
                            != caller.receiver_type(given[function.params[0]])):
                        continue
                    types = tuple(caller.infer(given[name]) for name in names)
                    if types not in found:
                        query = found[types] = _PineTypeQuery(self, bindings)
                        query.passed = {
                            (id(function), name): kind for name, kind in zip(names, types)}
        return list(known[id(function)].values())

    def float_step_by_a_call(self, start, step, bindings):
        """Whether a call gives the loop of its function an int start and a
        float step. One call can forbid what another one allows."""
        function = self.around.get(id(start))
        return function is not None and step is not None and any(
            query.infer(start) == _INT and query.infer(step) == _FLOAT
            for query in self.queries_of(function, bindings))

    def widen_reassignments(self, bindings, *, budget=None):
        """Join fractional writes before any read or storage snapshot.

        A variable holds what is written to it, whichever operator writes it,
        and its first value is one of the writes: ``half = n / 2`` is an int
        that keeps its half, and so does a copy of it. Each write counts for
        the declaration it is bound to, never for another one of the same
        name. Return the declarations that keep a fraction, by identity.
        """
        candidates = {}
        # The inventory starts at the script's end. From its beginning on,
        # each value finds the variables that it reads already typed.
        for key, node in reversed(self.declarations.items()):
            if not isinstance(node, VarDecl):
                continue
            if node.annotations:
                node.annotations.pop(FLOAT_REASSIGNMENT, None)
            candidates[key] = [] if _is_number(node.value) else [node.value]
        for target, written in self.writes:
            binding = bindings.get(id(target))
            if binding is not None and binding[0] in candidates:
                candidates[binding[0]].append(written)
        check = _CounterQuery(self, bindings, {})
        candidates = {
            key: values for key, values in candidates.items()
            if values and check.declaration(self.declarations[key]) == _INT
        }
        # Widened storage can carry a fraction to another variable.
        # Publish a round together, then discard its declaration/constant memo.
        # What only a mean of ints widens comes last.
        fractional = set()
        means = False
        while candidates:
            query = _ArgumentValueQuery if means else _NumericValueQuery
            value_type = query(_CounterQuery(self, bindings, {})).infer
            widened = []
            for key, values in candidates.items():
                if budget is not None:
                    budget.check(self.declarations[key].loc, Phase.ANALYZER)
                if any(value_type(value) == _FLOAT for value in values):
                    widened.append(key)
            if not widened:
                if means:
                    break
                means = True
                continue
            for key in widened:
                node = self.declarations[key]
                node.annotations = {
                    **(node.annotations or {}), FLOAT_REASSIGNMENT: True,
                }
                del candidates[key]
            fractional.update(widened)
            if means:
                self.means.update(widened)
        return fractional


class _CounterQuery:
    # Fractional reassignment changes values, not the declared check type.
    _use_reassignment_values = False
    # The types it tells of what a built-in function gives and of a past value.
    _told = (_INT, _FLOAT)

    def __init__(self, sources, bindings, scopes):
        self.sources = sources
        self.bindings = bindings
        self.scopes = scopes
        self.passed = {}  # what one call gives the parameters, by their bindings
        # All declaration routes, including Identifier -> VarDecl, share this
        # query-local memo. A provisional unknown also breaks source cycles.
        self.declaration_specs = {}
        self._value_query = None

    def declaration(self, node):
        key = id(node)
        if key not in self.declaration_specs:
            self.declaration_specs[key] = None
            if isinstance(node, VarDecl):
                spec = (
                    _FLOAT if (
                        self._use_reassignment_values
                        and (node.annotations or {}).get(FLOAT_REASSIGNMENT)
                    ) else
                    _hint_spec(node.type_hint) if node.type_hint else
                    self.infer(node.value)
                )
            elif isinstance(node, TupleAssign):
                spec = (self.infer(node.value)
                        if isinstance(node.value, (FuncCall, TupleLiteral)) else None)
            elif isinstance(node, ForStmt):
                # An enclosing loop is already typed. Only a header still
                # being bound needs the provisional numeric query.
                counter = self.sources.bound_loops[id(node.start)].counter_type
                spec = (TypeSpec.primitive(counter.value)
                        if counter is not None else self.counter_spec(node.start, node.step))
            elif isinstance(node, (FuncDef, MethodDef)):
                spec = self.infer(_terminal(node.body))
            else:
                spec = None
            self.declaration_specs[key] = spec
        return self.declaration_specs[key]

    def value_spec(self, node):
        if self._value_query is None:
            self._value_query = _NumericValueQuery(self)
        return self._value_query.infer(node)

    def counter_spec(self, start, step, *, counter_name=None, step_location=None):
        check_spec = self.infer(start)
        step_spec = self.infer(step)
        # TradingView checks int/int division as int even though its value
        # can be fractional. Keep that check separate from counter storage.
        # An int that we keep as a float, syminfo.minmove, is no float step.
        # What stays open here can get its type from a call.
        if counter_name is not None and (
                check_spec == _INT and step_spec == _FLOAT
                and has_float_type(step, self.sources, self.bindings)
                or None in (check_spec, step_spec)
                and self.sources.float_step_by_a_call(start, step, self.bindings)):
            step_type, counter_type = "float", "int"
            raise CompileError([Diagnostic(
                level=Level.ERROR,
                phase=Phase.ANALYZER,
                location=step_location or step.loc,
                message=(
                    f"The step of a 'for' loop has type {step_type}, "
                    f"but counter '{counter_name}' has type {counter_type}."
                ),
                hint="Use an int step or a float counter.",
            )])
        value_spec = self.value_spec(start)
        # A start the declaration leaves open can get its type from a call.
        # A float step still suffices when the start stays unknown.
        if value_spec == _FLOAT:
            return _FLOAT
        if check_spec in (None, _NA):
            if step_spec == _FLOAT or self.sources.start_type(start, self.bindings) == _FLOAT:
                return _FLOAT
        return _INT

    def infer(self, node):
        if isinstance(node, NumberLiteral):
            return _FLOAT if isinstance(node.value, float) else _INT
        if isinstance(node, NaLiteral):
            return _NA
        if isinstance(node, VarDecl):
            return self.declaration(node)
        if isinstance(node, Identifier):
            binding = self.bindings.get(id(node))
            if binding is not None:
                if binding in self.sources.written_parameters:
                    hint = self.sources.written_parameters[binding]
                    return _hint_spec(hint) if hint else self.passed.get(binding)
                declaration = self.sources.declarations.get(binding[0])
                spec = self.declaration(declaration)
                if isinstance(declaration, TupleAssign):
                    index = declaration.names.index(binding[1])
                    return spec[index] if isinstance(spec, tuple) and index < len(spec) else None
                return spec
            scope = self.scopes.get(id(node))
            hints = self.sources.parameter_hints.get((scope, node.name))
            if hints:
                # An untyped parameter stays unknown even if call-site
                # analysis happens to store a FLOAT for it.
                return hints[0] if all(hint == hints[0] for hint in hints) else None
            # Analyzer builtins occupy the global scope without a source
            # declaration. Authored globals and local shadows resolved above.
            if scope in (None, "global"):
                family = sigs.BUILTIN_VARIABLES.get(node.name)
                if family == PineType.FLOAT:
                    return _FLOAT
                if family == PineType.INT:
                    return _INT
            return None
        if isinstance(node, UnaryOp) and node.op in {"+", "-"}:
            return self.infer(node.operand)
        if isinstance(node, BinOp) and node.op in {"+", "-", "*", "/", "%"}:
            return _join([self.infer(node.left), self.infer(node.right)])
        if isinstance(node, Subscript):
            spec = self.infer(node.object)
            return spec if spec in self._told else None
        if isinstance(node, Ternary):
            return _join([self.infer(node.true_val), self.infer(node.false_val)])
        if isinstance(node, IfStmt):
            return _join([
                self.infer(_terminal(node.body)),
                self.infer(_terminal(node.else_body)),
            ])
        if isinstance(node, SwitchStmt):
            return _join([
                *(self.infer(_terminal(body)) for _case, body in node.cases),
                self.infer(_terminal(node.default_body)),
            ])
        if isinstance(node, TupleLiteral):
            return tuple(self.infer(element) for element in node.elements)
        if isinstance(node, MemberAccess) and isinstance(node.object, Identifier):
            name = f"{node.object.name}.{node.member}"
            for variables in (
                sigs.BUILTIN_VARIABLES, sigs.SYMINFO_VARIABLES,
                sigs.STRATEGY_VARIABLES, sigs.TIMEFRAME_VARIABLES,
            ):
                family = variables.get(name)
                if family == PineType.FLOAT:
                    return _FLOAT
                if family == PineType.INT:
                    return _INT
            return None
        if isinstance(node, FuncCall):
            return self.call(node)
        return None

    def call(self, node):
        namespace = None
        if isinstance(node.callee, Identifier):
            name = node.callee.name
            definitions = self.sources.functions.get(name)
            if definitions:
                specs = [self.declaration(definition) for definition in definitions]
                return specs[0] if all(spec == specs[0] for spec in specs) else None
        elif isinstance(node.callee, MemberAccess):
            name = node.callee.member
            receiver = node.callee.object
            if isinstance(receiver, Identifier):
                namespace = receiver.name
            held = self.infer(receiver)
            if isinstance(held, TypeSpec) and held.kind in ("array", "matrix"):
                return self.collection_result(held.kind, name, node, held)
        else:
            return None

        def argument(index, keyword):
            return node.args[index] if index < len(node.args) else node.kwargs.get(keyword)

        if namespace == "request" and name == "security":
            return self.infer(argument(2, "expression"))
        if namespace == "array":
            if name in {"new_float", "new_int"}:
                return TypeSpec.array(_FLOAT if name == "new_float" else _INT)
            if name == "new":
                hints = (node.callee.annotations or {}).get("template_args", ())
                element = _hint_spec(hints[0]) if hints else None
                return TypeSpec.array(element) if element is not None else None
            if name == "from":
                element = _join([self.infer(arg) for arg in node.args])
                return TypeSpec.array(element) if element in (_INT, _FLOAT) else None
            return self.collection_result("array", name, node, self.infer(argument(0, "id")))
        if namespace == "matrix":
            if name == "new":
                hints = (node.callee.annotations or {}).get("template_args", ())
                return _hint_spec(f"matrix<{hints[0]}>") if hints else None
            first = argument(0, "id") or argument(0, "id1")
            return self.collection_result("matrix", name, node, self.infer(first), namespace=True)
        function = sigs.get_intrinsic(namespace, name)
        if function is None:
            return None
        form = sigs.resolve_overload(function, len(node.args) + len(node.kwargs))
        if form.type_of:
            spec = _join([self.infer(value) for _, value
                          in deciding_arguments(function, form, node)])
            return self.mean(spec) if form.result == sigs.MEAN else spec
        if form.returns_tuple or form.value_type not in self._told:
            return None
        return form.value_type

    def collection_result(self, kind, name, call, spec, *, namespace=False):
        if kind == "matrix":
            return self.matrix_result(name, call, spec, namespace=namespace)
        result = sigs.method_result("array", name)
        if result in (_INT, _FLOAT):
            return result
        if not isinstance(spec, TypeSpec) or spec.kind != "array":
            return None
        if result == sigs.SAME:
            return spec
        if result == sigs.MEAN:
            return self.mean(spec.element)
        return spec.element if result in (sigs.ELEMENT, sigs.NUMBER) else None

    @staticmethod
    def mean(spec):
        """The type of a mean: that of ints is an int to the type check."""
        return spec

    def matrix_result(self, name, call, matrix, *, namespace=False):
        def type_of(operand):
            spec = self.infer(operand)
            return spec if isinstance(spec, TypeSpec) else None

        if not isinstance(matrix, TypeSpec):
            return None
        number = matrix_number_spec(name, matrix)
        if number is None:
            return matrix_result_spec(name, call, matrix, type_of, namespace=namespace)
        return self.mean(number) if sigs.method_result("matrix", name) == sigs.MEAN else number


class _PineTypeQuery(_CounterQuery):
    """The type TradingView gives a number, for a refusal that rests on it.

    A loop's counter has the type of its start, also where it holds a fraction,
    and what a method of the script gives stays open, whatever built-in one has
    its name. ``declared(node, names)`` answers for a field and for what a map
    holds, whose types a script writes, and ``names`` holds the types that a
    written call gives the names of the function around the value.
    """

    def __init__(self, sources, bindings, declared=None, names=None):
        super().__init__(sources, bindings, {})
        self._declared = declared
        self._names = names

    def declaration(self, node):
        # The names of a call are not those of another declaration, and in
        # another function an object of that name can have another type.
        before = self._declared, self._names
        self._names = None
        if isinstance(node, (FuncDef, MethodDef)):
            self._declared = None
        try:
            if isinstance(node, ForStmt) and id(node) not in self.declaration_specs:
                self.declaration_specs[id(node)] = self.infer(node.start)
            return super().declaration(node)
        finally:
            self._declared, self._names = before

    def infer(self, node):
        if isinstance(node, Identifier):
            given = (self._names or {}).get(node.name)
            if isinstance(given, TypeSpec):
                return _checked_spec(given)
        if _is_whole_syminfo_number(node):
            return _INT
        spec = super().infer(node)
        if spec is not None:
            return _checked_spec(spec)
        if self._declared is not None and (
                isinstance(node, MemberAccess)
                or isinstance(node, FuncCall) and self._reads_a_map(node)):
            return _checked_spec(self._declared(node, self._names))
        return None

    def receiver_type(self, receiver):
        """The type whose method a call on a value means, None when not known."""
        from .analyzer.value_bindings import ValueBindings

        spec = self.infer(receiver)
        return (method_receiver_type_name(spec) if isinstance(spec, TypeSpec)
                else ValueBindings.receiver_type(receiver))

    def _reads_a_map(self, node):
        """Whether a call takes a value out of a map. What is known of another
        collection can be how we keep it."""
        callee = node.callee
        if not isinstance(callee, MemberAccess) or callee.member not in {"get", "remove"}:
            return False
        receiver = callee.object
        if (isinstance(receiver, Identifier) and receiver.name == "map"
                and self.bindings.get(id(receiver)) is None):
            receiver = node.args[0] if node.args else node.kwargs.get("id")
        held = self._declared(receiver, self._names) if receiver is not None else None
        return held is not None and held.kind == "map"

    def call(self, node):
        callee = node.callee
        if (isinstance(callee, MemberAccess) and callee.member in self.sources.methods
                and (not isinstance(callee.object, Identifier)
                     or self.bindings.get(id(callee.object)) is not None)):
            return None
        return super().call(node)

    def collection_result(self, kind, name, call, spec, *, namespace=False):
        element = spec.element if isinstance(spec, TypeSpec) and spec.kind == kind else None
        result = sigs.pine_collection_result(kind, name, element or sigs.ELEMENT)
        if result is not None:
            # An unknown element gives no evidence for a refusal.
            return result if element is not None else None
        result = super().collection_result(kind, name, call, spec, namespace=namespace)
        # For matrix arithmetic the second operand tells the shape. Keep the
        # first matrix's element type for the check even if the result is wider.
        if (kind == "matrix" and name in MATRIX_ARITHMETIC and result is not None
                and result.element == _FLOAT):
            return TypeSpec(result.kind, element=element)
        return result

    def _arguments(self, definition, name):
        """What the calls give a parameter without a written type."""
        index = definition.params.index(name)
        hints = (definition.annotations or {}).get("param_type_hints", ())
        if index < len(hints) and hints[index]:
            return  # A written type outside the numeric query stays unknown.
        for call in self.sources.calls.get(definition.name, ()):
            given = _given(definition, call)
            if given is None:
                continue
            if isinstance(definition, MethodDef):
                owner = self.receiver_type(given[definition.params[0]])
                if owner is not None and owner != definition.type_name:
                    continue
            yield given[name]


class _LoopStartQuery(_PineTypeQuery):
    """Only a proven float argument widens an untyped start. A call passing
    an int does not declare an int parameter or make a float step invalid."""

    def infer(self, node):
        spec = super().infer(node)
        if spec is not None or not isinstance(node, Identifier):
            return spec
        binding = self.bindings.get(id(node))
        definition = self.sources.declarations.get(binding[0]) if binding else None
        if not isinstance(definition, (FuncDef, MethodDef)):
            return None
        # Like a variable, a parameter can be reached by several paths. Leave
        # it open while following arguments that may lead back to it.
        if binding not in self.declaration_specs:
            self.declaration_specs[binding] = None
            for argument in self._arguments(definition, binding[1]):
                if self.infer(argument) == _FLOAT:
                    self.declaration_specs[binding] = _FLOAT
                    break
        return self.declaration_specs[binding]


class _NumericValueQuery(_CounterQuery):
    """One value query for storage and counters, including integral proofs."""

    _use_reassignment_values = True

    def __init__(self, check_query):
        super().__init__(check_query.sources, check_query.bindings, check_query.scopes)
        self.check_query = check_query
        self.integer_constants = {}

    def _integer_constant(self, node):
        """Prove an integer using only immutable literal arithmetic."""
        key = id(node)
        if key in self.integer_constants:
            return self.integer_constants[key]
        # Memoize failures too; a provisional failure breaks alias cycles.
        self.integer_constants[key] = None
        value = None
        if isinstance(node, NumberLiteral) and type(node.value) is int:
            value = node.value
        elif isinstance(node, Identifier):
            binding = self.bindings.get(key)
            declaration = self.sources.declarations.get(binding[0]) if binding else None
            if (isinstance(declaration, VarDecl)
                    and not declaration.is_var and not declaration.is_varip
                    and binding[0] not in self.sources.written
                    and declaration.type_hint in (None, "int")
                    and (declaration.annotations or {}).get("qualifier") in (None, "const")):
                value = self._integer_constant(declaration.value)
        elif isinstance(node, UnaryOp) and node.op in {"+", "-"}:
            operand = self._integer_constant(node.operand)
            if operand is not None:
                value = -operand if node.op == "-" else operand
        elif isinstance(node, BinOp) and node.op in {"+", "-", "*", "/", "%"}:
            left = self._integer_constant(node.left)
            right = self._integer_constant(node.right)
            if left is not None and right is not None:
                if node.op == "+":
                    value = left + right
                elif node.op == "-":
                    value = left - right
                elif node.op == "*":
                    value = left * right
                elif right != 0:
                    if node.op == "/" and left % right == 0:
                        value = left // right
                    elif node.op == "%":
                        remainder = abs(left) % abs(right)
                        value = -remainder if left < 0 else remainder
        if value is not None and value.bit_length() > 1024:
            # Far outside a Pine number, and squares double its length each time.
            value = None
        self.integer_constants[key] = value
        return value

    def infer(self, node):
        if isinstance(node, BinOp) and node.op == "/":
            return _INT if self._integer_constant(node) is not None else _FLOAT
        return super().infer(node)

    def counter_spec(self, start, step, **kwargs):
        # A referenced loop counter must use the same check/storage decision
        # as analysis, including the original check type of its step.
        return self.check_query.counter_spec(start, step, **kwargs)


def pine_type_query(sources, bindings, declared=None, names=None):
    """The types TradingView gives the numbers of one script: ``2.0`` is a float,
    ``61 / 2`` an int that keeps its half. ``None`` where the type is open. It
    keeps the type of each declaration it has read."""
    return _PineTypeQuery(sources, bindings, declared, names).infer


def checked_type_query(sources, bindings):
    """The types ``widen_reassignments`` goes by: a variable that they give an
    int is a float in the C++ once a fraction is written to it. ``None`` for a
    field, for what a map holds and for what a method of the script gives."""
    return _CounterQuery(sources, bindings, {}).infer


def has_float_type(node, sources, bindings):
    """Whether TradingView types the expression float: ``2.0`` is one and
    ``6 / 2`` is none, whatever number either of them holds."""
    return pine_type_query(sources, bindings)(node) == _FLOAT


def has_int_type(node, sources, bindings, passed):
    """Whether TradingView types the expression int: ``61 / 2`` is one and
    keeps its half. ``passed`` holds the types that a written call passes to
    the parameters of the function around it."""
    query = _CounterQuery(sources, bindings, {})
    query.passed = {name: _checked_spec(spec) for name, spec in (passed or {}).items()}
    return query.infer(node) == _INT


def has_fractional_int_value(node, sources, bindings):
    """Whether an int check type carries a positively float value."""
    query = _CounterQuery(sources, bindings, {})
    return query.infer(node) == _INT and query.value_spec(node) == _FLOAT


class _ArgumentValueQuery(_NumericValueQuery):
    """The value a written call passes or a variable takes: a mean of ints
    keeps its fraction."""

    @staticmethod
    def mean(spec):
        return _FLOAT if spec == _INT else spec


def argument_value_query(sources, bindings, scopes):
    """``argument_value_spec`` for many values of one script. It keeps the
    type of each declaration it has read, and reads declared parameters."""
    return _ArgumentValueQuery(_CounterQuery(sources, bindings, scopes)).infer


def argument_value_spec(node, sources, bindings):
    """The type of the value a written argument passes; ``None`` if unproven."""
    return argument_value_query(sources, bindings, {})(node)


def has_float_argument_value(node, sources, bindings):
    """Whether source evidence proves a float value; unknown is not float."""
    return argument_value_spec(node, sources, bindings) == _FLOAT


class _ListedValueQuery(_ArgumentValueQuery):
    """The value that an array holds: a number, or a bool as well."""

    _told = (_INT, _FLOAT, _BOOL)

    def infer(self, node):
        if (isinstance(node, BoolLiteral)
                or isinstance(node, UnaryOp) and node.op == "not"
                or isinstance(node, BinOp) and node.op not in {"+", "-", "*", "/", "%"}):
            return _BOOL
        return _INT if _is_whole_syminfo_number(node) else super().infer(node)

    def call(self, node):
        spec = super().call(node)
        if spec is None and isinstance(node.callee, MemberAccess):
            # A value of a trade is read by a name of three parts.
            getter = sigs.TRADE_ACCESSOR_FUNCTIONS.get(member_path(node.callee))
            if getter is not None and getter.primary.value_type in self._told:
                return getter.primary.value_type
        return spec


def listed_value_spec(node, sources, bindings):
    """The type of a value that goes into an array: int, float or bool, one for
    each part of a tuple. ``None`` if unproven."""
    return _ListedValueQuery(_CounterQuery(sources, bindings, {})).infer(node)


def listed_element_spec(node, found, sources, bindings):
    """The type of a value in a written list, where ``found`` is what is known of
    it so far. That is a float, or nothing, also for a whole number and a bool
    that only a built-in function tells, and for a name that holds one."""
    if found not in (None, _FLOAT):
        return found
    written = listed_value_spec(node, sources, bindings)
    return written if written in (_INT, _BOOL) else found


class _ShownListQuery(_PineTypeQuery, _ListedValueQuery):
    """The numbers of a list by their type on TradingView, which the text of the
    list goes by. The quotient of two whole numbers is one there, and so is what
    ``array.abs()`` or ``matrix.inv()`` makes of them, where our C++ has floats."""

    _use_reassignment_values = False

    def __init__(self, sources, bindings, declared, names):
        _ListedValueQuery.__init__(self, _CounterQuery(sources, bindings, {}))
        self._declared, self._names = declared, names

    def infer(self, node):
        if isinstance(node, BinOp) and node.op == "/":
            return _join([self.infer(node.left), self.infer(node.right)])
        return self._whole_by_calls(node) or super().infer(node)

    def _whole_by_calls(self, node):
        """The type of a parameter without a written one, where every call gives
        it whole numbers. A copy of its function only knows how we keep them."""
        binding = self.bindings.get(id(node)) if isinstance(node, Identifier) else None
        definition = self.sources.declarations.get(binding[0]) if binding else None
        if not isinstance(definition, (FuncDef, MethodDef)):
            return None
        if binding not in self.declaration_specs:
            # Left open meanwhile, as in ``_LoopStartQuery``. The names of the
            # copy are not those of its callers.
            self.declaration_specs[binding] = None
            names, self._names = self._names, None
            given = _join([self.infer(value) for value in self._arguments(definition, binding[1])])
            self._names = names
            if _INT in (given, _checked_spec(getattr(given, "element", None))):
                self.declaration_specs[binding] = given
        return self.declaration_specs[binding]

    def collection_result(self, kind, name, call, spec, *, namespace=False):
        if kind == "matrix" and name in MATRIX_ARITHMETIC:
            # A decimal on the other side makes decimals of whole numbers.
            return self.matrix_result(name, call, spec, namespace=namespace)
        return super().collection_result(kind, name, call, spec, namespace=namespace)


def shows_whole_numbers(node, sources, bindings, declared, names):
    """Whether a list that we keep as floats is written as whole numbers.
    ``bindings`` has the parameters of functions too. ``declared`` and ``names``
    are those of ``_PineTypeQuery``."""
    spec = _ShownListQuery(sources, bindings, declared, names).infer(node)
    return (isinstance(spec, TypeSpec) and spec.kind == "array"
            and _checked_spec(spec.element) == _INT)


class _CheckedValueQuery(_NumericValueQuery):
    """The value with each mean of ints as the int that a call checks."""

    def declaration(self, node):
        return _INT if id(node) in self.sources.means else super().declaration(node)


def has_mean_of_ints(node, sources, bindings):
    """Whether nothing but a mean of ints makes the value a float. To the type
    check of a call it is an int, as in ``math.max(ta.median(bar_index, 2), 1)``."""
    query = _CheckedValueQuery(_CounterQuery(sources, bindings, {}))
    return query.infer(node) == _INT and has_float_argument_value(node, sources, bindings)


def _loop_operation(
    start, sources, bindings, scopes, *, step=None,
    counter_name=None, step_location=None,
) -> CountedLoop:
    """Complete the defining loop's rules with lexical evidence."""
    rules = sources.bound_loops[id(start)]
    if isinstance(rules, CountedLoop):
        return rules
    node = sources.loop_headers[id(start)]
    continuation = rules.continuation
    if continuation is None:
        spec = _CounterQuery(sources, bindings, scopes).counter_spec(
            start, step, counter_name=counter_name, step_location=step_location,
        )
        continuation = Continuation.SIGNED_DISTANCE if spec == _FLOAT else Continuation.INCLUSIVE
    operation = CountedLoop(
        continuation, rules.bound, StepRule.UNIT if step is None else rules.explicit_step,
        _header_use(node, bindings), whole=continuation is Continuation.INCLUSIVE,
    )
    sources.bound_loops[id(start)] = operation
    return operation


def for_counter_type(
    start, sources, bindings, scopes, *, step=None,
    counter_name=None, step_location=None,
):
    """Publish the lexically bound operation for all copies of this loop."""
    operation = _loop_operation(
        start, sources, bindings, scopes, step=step,
        counter_name=counter_name, step_location=step_location,
    )
    node = sources.loop_headers[id(start)]
    node.annotations = {**(node.annotations or {}), _COUNTED_LOOP: operation}
    return operation.counter_type


def counted_loops(program):
    """Yield translated loops, also supporting the planner's syntax-only input."""
    sources = None
    for node, _depth in iter_ast_nodes(program):
        if not isinstance(node, ForStmt):
            continue
        operation = (node.annotations or {}).get(_COUNTED_LOOP)
        if operation is None:
            # A parsed tree has no lexical evidence or named-step validation.
            if sources is None:
                sources = LoopTypeSources(program)
            operation = _loop_operation(node.start, sources, {}, {}, step=node.step)
        yield node, operation
