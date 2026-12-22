"""Give overloads distinct identities before helper lowering.

Definitions of one name are told apart by the types and qualifiers of their
required parameters. Calls compare the fit of each supplied argument, in
call order, so even a keyword that changes position compares like with like.

Every later pass finds a callable by its name, so the names are told apart
before the first of them. The parser and the library linker run earlier and
never ask which of the script's own definitions a call means.

The final declaration keeps the source name. Earlier declarations get stable
names shared by every subsequent pass. Where the types do not tell a call and
the script can convert all the same, the call keeps its established lookup.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Iterable
from typing import NoReturn

from .analyzer import TA_CLASS_MAP, Analyzer
from .analyzer.operators import fixed_builtin_result, source_builtin_result
from .analyzer.qualifiers import _RANKS, ParameterQualifiers, _declared_qualifiers
from .analyzer.tables import BUILTIN_VARS
from .analyzer.value_bindings import ValueBindings
from .array_binding import array_result_spec
from .ast_nodes import (
    ArgOrder, ASTNode, Assignment, BinOp, EnumDecl, ForInStmt, ForStmt, FuncCall,
    FuncDef, Identifier, IfStmt, MemberAccess, MethodDef, Program, Subscript, SwitchStmt,
    TupleAssign, TupleLiteral, TypeDecl, UnaryOp, VarDecl, WhileStmt,
)
from .errors import CompileError, Diagnostic, Level, Phase
from .limits import TimeBudget, syntax_children
from .loop_types import _INT, LoopTypeSources, _CounterQuery
from .method_binding import (
    MethodBindError, bind_method_call, method_receiver_is_used, signature_from_method_def,
)
from .signatures import ARRAY_METHOD_PARAMETERS, BUILTIN_FUNCTIONS, get_return_type
from .symbols import PineType, TypeSpec
from .written_types import WrittenTypes, _results, compact_type, element_type


_SCALAR_TYPES = {
    "float": PineType.FLOAT,
    "int": PineType.INT,
    "bool": PineType.BOOL,
    "string": PineType.STRING,
    "color": PineType.COLOR,
}
_PROOFS = {**_SCALAR_TYPES, "na": PineType.NA}
_NUMBERS = frozenset({"int", "float", "number"})
# The other types a value can go to: an int goes to a float, and a value known
# only as a number or as a plain value can have any of those types.
_OPEN_TYPES = {"int": _NUMBERS, "number": _NUMBERS, "plain": _SCALAR_TYPES.keys()}
# Each type in a written type such as ``map<string, chart.point>``; the word
# before ``<`` is the collection itself.
_TYPE_WORD = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*\b(?!\s*<)")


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


def _signature(definition: FuncDef | MethodDef) -> tuple[str | None, ...]:
    """The written type of each parameter, a method's receiver first."""
    hints = (definition.annotations or {}).get("param_type_hints") or ()
    return tuple(
        compact_type(hints[index]) if index < len(hints) else None
        for index in range(len(definition.params))
    )


def _qualifier_ranks(definition: FuncDef | MethodDef) -> tuple[int, ...]:
    written = _declared_qualifiers(definition)
    return tuple(_RANKS.get(written[i] if i < len(written) else None, _RANKS["series"])
                 for i in range(len(definition.params)))


def required_signature(definition: FuncDef | MethodDef) -> tuple[str, ...]:
    """Only required parameters distinguish declarations, even when untyped."""
    defaults = (definition.annotations or {}).get("param_defaults") or ()
    qualifiers = dict(enumerate(_declared_qualifiers(definition)))
    return tuple(
        f"{qualifiers.get(index) or ''}:{hint or ''}"
        for index, hint in enumerate(_signature(definition))
        if index >= len(defaults) or defaults[index] is None
    )


def _arguments(call: FuncCall) -> list[ASTNode]:
    """The positional values of a call, the receiver of a method call first."""
    callee = call.callee
    return [callee.object, *call.args] if isinstance(callee, MemberAccess) else call.args


def _bind(definition: FuncDef | MethodDef, call: FuncCall) -> dict[int, ASTNode] | None:
    """The value a call gives each parameter, None if the definition cannot take it."""
    names = definition.params
    values = dict(enumerate(_arguments(call)))
    for name, value in call.kwargs.items():
        if name not in names or names.index(name) in values:
            return None
        values[names.index(name)] = value
    defaults = (definition.annotations or {}).get("param_defaults") or ()
    omitted = [index for index in range(len(names)) if index not in values]
    if len(values) + len(omitted) > len(names) or any(
        index >= len(defaults) or defaults[index] is None for index in omitted
    ):
        return None
    return values


def _fits(actual: str | None, declared: str | None) -> bool:
    """Whether a value can go to a parameter; a value of unknown type can."""
    if declared is None or actual in (None, "na", declared):
        return True
    if actual.endswith("<?>"):
        return declared.startswith(actual[:-2])
    return declared in _OPEN_TYPES.get(actual, ())


def _match_ranks(definition, values, pairs):
    """Compare types first, then qualifiers, for each supplied argument."""
    qualifiers = dict(enumerate(_declared_qualifiers(definition)))
    # _bind inserts values in call order, even for reordered keywords.
    ranks = []
    for index, (actual, declared) in zip(values, pairs):
        # An exact match beats widening an int, which beats no written type.
        conversion = 0 if actual == declared else 1 if declared is not None else 2
        qualifier = _RANKS.get(qualifiers.get(index), _RANKS["series"])
        ranks.append((conversion, qualifier))
    return tuple(ranks)


def _joined(types: Iterable[str | None]) -> str | None:
    """The type of a value that is one of several, which share a type or are numbers."""
    seen = set(types)
    told = seen - {"na"}
    exact = told - {None, "int", "number", "plain"}
    if exact:
        return exact.pop() if len(exact) == 1 else None
    if told & _NUMBERS:
        return "int" if told == {"int"} else "number"
    if told:
        return "plain" if told == {"plain"} else None
    return "na" if seen else None


class _CallTypes(WrittenTypes):
    """The types that the script's declarations and the analyzer's rules prove.

    Each value is typed where it stands, so a read follows the declaration
    visible there. What a parameter without a type holds shows in the calls
    further down: the walk is repeated until they show nothing new.

    Beside a written type, a value is ``number`` or ``plain`` when it can have
    any type of that kind, and ``array<?>`` when its elements are not known.
    None is a value of unknown type.
    """

    _builtin_constant_info = Analyzer._builtin_constant_info

    def __init__(self, program: Program, budget: TimeBudget | None) -> None:
        # The base class asks for names before the first walk has bound any.
        self._bindings: dict[int, tuple[int, str]] = {}
        super().__init__(program, lambda read: self._bindings.get(id(read)))
        self._budget = budget
        self._visits = 0
        self._enums = {node.name for node in program.body if isinstance(node, EnumDecl)}
        self._reassigned = {
            node.target.name for node in _nodes(program)
            if isinstance(node, Assignment) and isinstance(node.target, Identifier)
        }
        # The types given to a parameter without one, by function and name.
        self._given: dict[tuple[int, str], set[str]] = {}
        self._ranks: ParameterQualifiers | None = None
        self._numeric: _CounterQuery | None = None
        for _ in range(len(self._functions) + 2):
            self._walk(program)
            given = self._given_types()
            if self._ranks is not None and given == self._given:
                break
            self._given = given
            # A name is bound alike in every walk: the first one has them all.
            self._ranks = self._ranks or ParameterQualifiers(
                program, self._bindings, "", budget, infer_only=True)
            self._numeric = self._numeric or _CounterQuery(
                LoopTypeSources(program), self._bindings, {})

    # -- The walk ---------------------------------------------------------

    def _walk(self, program: Program) -> None:
        self._known, self._calls = {}, {}
        self._bindings = {}
        self._scopes: list[dict[str, int]] = [{}]
        # Where a call stands: its statement, the callable around it, and
        # whether it is inside of another call.
        self.places: dict[int, tuple[int, str | None, bool]] = {}
        for index, statement in enumerate(program.body):
            self._place = index, None, False
            self._visit(statement)

    def _declare(self, node: ASTNode, names: Iterable[str | None]) -> None:
        self._declarations[id(node)] = node
        self._scopes[-1].update({name: id(node) for name in names if name is not None})

    def _block(self, body: list[ASTNode], node: ASTNode | None = None, names=()) -> None:
        self._scopes.append({})
        if node is not None:
            self._declare(node, names)
        for statement in body:
            self._visit(statement)
        self._scopes.pop()

    def _visit(self, node: ASTNode | None) -> None:
        if node is None:
            return
        self._visits += 1
        if self._budget is not None and self._visits % 256 == 0:
            self._budget.check(node.loc, phase=Phase.ANALYZER)
        place = index, owner, _ = self._place
        if isinstance(node, Identifier):
            scope = next((scope for scope in reversed(self._scopes) if node.name in scope), None)
            if scope is not None:
                self._bindings[id(node)] = scope[node.name], node.name
        elif isinstance(node, (FuncDef, MethodDef)):
            name = f"{node.type_name}.{node.name}" if isinstance(node, MethodDef) else node.name
            self._place = index, name, True
            for value in (node.annotations or {}).get("param_defaults") or ():
                self._visit(value)
            self._place = index, name, False
            self._block(node.body, node, node.params)
        elif isinstance(node, VarDecl):
            self._visit(node.value)
            self._declare(node, [node.name])
        elif isinstance(node, TupleAssign):
            self._visit(node.value)
            self._declare(node, node.names)
        elif isinstance(node, IfStmt):
            self._visit(node.condition)
            self._block(node.body)
            self._block(node.else_body)
        elif isinstance(node, WhileStmt):
            self._visit(node.condition)
            self._block(node.body)
        elif isinstance(node, ForStmt):
            for part in (node.start, node.end, node.step):
                self._visit(part)
            self._block(node.body, node, [node.var])
        elif isinstance(node, ForInStmt):
            self._visit(node.iterable)
            self._block(node.body, node, node.vars or [node.var])
        elif isinstance(node, SwitchStmt):
            self._visit(node.expr)
            for value, body in node.cases:
                self._visit(value)
                self._block(body)
            self._block(node.default_body)
        else:
            if isinstance(node, FuncCall):
                callee = node.callee
                name = callee.member if isinstance(callee, MemberAccess) else (
                    callee.name if isinstance(callee, Identifier) else "")
                self._calls.setdefault(name, []).append(node)
                self.places[id(node)] = place
                self._place = index, owner, True
            for child in reversed(list(syntax_children(node))):
                self._visit(child)
        self._place = place
        found = self._expression_type(node)
        self._known[id(node)] = None if found in ("", "?") else found

    def _given_types(self) -> dict[tuple[int, str], set[str]]:
        """What the script's calls give each parameter without a type."""
        single = {name: definitions[0] for name, definitions in self._functions.items()
                  if len(definitions) == 1}
        called: dict[str | None, set[str]] = {}
        for name in single:
            for call in self.calls(None, name):
                _, owner, inside = self.places[id(call)]
                if not inside:
                    called.setdefault(owner, set()).add(name)
        # The callables whose bodies the script's own statements run.
        self._reached, pending = {None}, [None]
        while pending:
            new = called.get(pending.pop(), set()) - self._reached
            self._reached |= new
            pending += new
        given = {}
        for name, definition in single.items():
            calls = self.calls(None, name)
            bound = [_bind(definition, call) or {} for call in calls]
            for index, written in enumerate(_signature(definition)):
                types = {self.type_of(values.get(index)) for values in bound} - {"na"}
                if written is not None or not types or None in types:
                    continue
                if types <= _NUMBERS:
                    types = {"number"}  # The one parameter takes an int and a float.
                if len(types) == 1 or all(map(self._is_emitted, calls)):
                    given[id(definition), definition.params[index]] = types
        return given

    # -- The types --------------------------------------------------------

    def type_of(self, node: ASTNode | None) -> str | None:
        """The type found when the walk passed the value."""
        return self._known.get(id(node))

    def _certain_scalar_type(self, node: ASTNode) -> PineType:
        """The type of an operand, for the analyzer's rule about its expression."""
        return _PROOFS.get(self.type_of(node), PineType.UNKNOWN)

    def _expression_type(self, node: ASTNode) -> str | None:
        if isinstance(node, Identifier) and id(node) not in self._bindings:
            found = BUILTIN_VARS.get(node.name, PineType.UNKNOWN)
            return None if found == PineType.UNKNOWN else found.value
        if isinstance(node, (Identifier, VarDecl, FuncCall)):
            return super()._expression_type(node)
        if Analyzer._is_certainly_color(node):
            return "color"
        found = Analyzer._certain_scalar_type(self, node)
        if found != PineType.UNKNOWN:
            return found.value
        if isinstance(node, UnaryOp):
            return "number"
        if isinstance(node, BinOp):
            if node.op == "/":
                return "float"
            # A sum can be one of texts.
            numeric = node.op != "+" or {
                self.type_of(node.left), self.type_of(node.right)} & _NUMBERS
            return "number" if numeric else "plain"
        if isinstance(node, Subscript):
            # An earlier value has the same type, an earlier state of a
            # collection has rules of its own.
            found = self.type_of(node.object)
            return None if element_type(found) else found
        if isinstance(node, MemberAccess):
            namespace = self._namespace(node.object)
            if namespace in self._enums:
                return namespace
            return super()._expression_type(node) or ("plain" if namespace else None)
        return _joined(self.type_of(part) for part in _results(node) if part is not node)

    def _declaration_type(self, node: ASTNode | None, value: str | int | None) -> str | None:
        if isinstance(node, ForStmt):
            parts = {self.type_of(part) for part in (node.start, node.end, node.step)
                     if part is not None}
            return "int" if parts == {"int"} else "number"
        if isinstance(node, (FuncDef, MethodDef)) and value is None:
            return _joined(map(self.type_of, _results(node.body)))
        found = super()._declaration_type(node, value)
        if (isinstance(node, VarDecl) and not node.type_hint
                and node.name in self._reassigned and found in _NUMBERS):
            return "number"  # The first value does not show the later ones.
        return found

    def _parameter_type(self, node: FuncDef | MethodDef, index: int) -> str | None:
        given = self._given.get((id(node), node.params[index]), ())
        return _signature(node)[index] or (next(iter(given)) if len(given) == 1 else None)

    def _item_type(self, value, index: int) -> str | None:
        types = []
        for node in _results(value):
            if isinstance(node, TupleLiteral):
                types += map(self.type_of, node.elements[index:index + 1])
            elif isinstance(node, FuncCall):
                definitions, payload = self._definitions(node), self._payload(node)
                if len(definitions) == 1:
                    types.append(self._declared(id(definitions[0]), index))
                elif payload is not None:
                    types.append(self._item_type(payload, index))
                else:
                    types.append(self.type_of(node))
        return _joined(types)

    def _payload(self, call: FuncCall) -> ASTNode | None:
        """The expression ``request.security`` evaluates."""
        callee = call.callee
        if (isinstance(callee, MemberAccess) and callee.member == "security"
                and self._namespace(callee.object) == "request"):
            return call.kwargs.get("expression", *call.args[2:3])
        return None

    def _call_type(self, call: FuncCall) -> str | None:
        definitions = self._definitions(call)
        if definitions:
            results = {self._declared(id(item), None) for item in definitions}
            return results.pop() if len(results) == 1 else None
        callee, count = call.callee, len(call.args) + len(call.kwargs)
        if isinstance(callee, Identifier):
            found = Analyzer._certain_scalar_type(self, call)
            if found != PineType.UNKNOWN or callee.name == "color":
                return "color" if callee.name == "color" else found.value
            # The table gives ``nz(x)`` as a float, whatever ``x`` is.
            if get_return_type(None, callee.name, count) in _SCALAR_TYPES.values():
                return "plain"
            return super()._call_type(call)
        if not isinstance(callee, MemberAccess):
            return None
        payload = self._payload(call)
        if payload is not None:
            return self.type_of(payload)
        if Analyzer._is_certainly_color(call):
            return "color"
        owner, member = callee.object, callee.member
        if isinstance(owner, MemberAccess) and self._namespace(owner.object) == "chart":
            return "chart.point"
        namespace = self._namespace(owner)
        result = (fixed_builtin_result(namespace, member, count)
                  or source_builtin_result(namespace, member, ()))
        if result is not None:
            return result.name
        if namespace == "ta" and member in TA_CLASS_MAP:
            return "plain"
        if namespace is None and any(name == member for _, name in self._methods):
            return None  # Perhaps the script's own method.
        found = super()._call_type(call)
        receiver = "array<?>" if namespace == "array" else self.type_of(owner) or ""
        if found is None and member in ARRAY_METHOD_PARAMETERS and receiver.startswith("array<"):
            result = array_result_spec(member, TypeSpec.array(TypeSpec.udt("?")))
            return "plain" if result is None else str(result)
        return found

    def _collection_type(self, kind: str, call: FuncCall) -> str | None:
        if call.callee.member != "from":
            return super()._collection_type(kind, call) or f"{kind}<?>"
        element = _joined(map(self.type_of, call.args))
        return f"{kind}<{'?' if element in (None, 'na', 'number', 'plain') else element}>"

    # -- The calls --------------------------------------------------------

    def _argument_type(self, value: ASTNode) -> str | None:
        """As in loop headers, int / int checks as int even when it has a fraction."""
        actual = self.type_of(value)
        if (actual == "float" and self._numeric is not None
                and self._numeric.infer(value) == _INT):
            return "int"
        return actual

    def calls(self, receiver: str | None, name: str) -> list[FuncCall]:
        """The calls that can mean a function, or a method of that receiver."""
        calls = self._calls.get(name, ())
        if receiver is None:
            return [call for call in calls if isinstance(call.callee, Identifier)]
        found = []
        for call in calls:
            first = next(iter(_arguments(call)), None)
            actual = self.type_of(first)
            if (actual is None and isinstance(call.callee, MemberAccess)
                    and self._namespace(first) is not None):
                continue  # A function of a built-in namespace.
            if _fits(actual, receiver):
                found.append(call)
        return found

    def _definitions(self, call: FuncCall) -> list:
        """Pick the best fit, keeping an unresolved call open for its old lookup."""
        definitions = super()._definitions(call)
        if len(definitions) < 2:
            return definitions
        argument_type = (self._argument_type if isinstance(definitions[0], FuncDef)
                         else self.type_of)
        actuals = [argument_type(arg) for arg in (*_arguments(call), *call.kwargs.values())]
        fitting = []
        for definition in definitions:
            values = _bind(definition, call)
            if values is not None:
                written = _signature(definition)
                pairs = [(actual, written[index]) for actual, index in zip(actuals, values)]
                if all(_fits(*pair) for pair in pairs) and self._accepts(definition, values):
                    fitting.append((definition, values, pairs))
        candidates = [definition for definition, _, _ in fitting]
        if len(candidates) < 2:
            return candidates
        if any(actual in (None, "na", "number", "plain") or "?" in actual for actual in actuals):
            # A bare na used to match any written type. Keep a unique exact
            # match on the other arguments, but never rank an unknown value.
            if any(declared is None for _, _, pairs in fitting for _, declared in pairs):
                return candidates
            exact = [definition for definition, _, pairs in fitting
                     if all(actual in ("na", declared) for actual, declared in pairs)]
            return exact if len(exact) == 1 else candidates

        # A winner must be best on every argument and strictly better than
        # each rival on at least one. Otherwise use the first fit in the script.
        ranks = [_match_ranks(*item) for item in fitting]
        best = tuple(map(min, zip(*ranks)))
        winner = ranks.index(best) if ranks.count(best) == 1 else 0
        return [candidates[winner]]

    def _accepts(self, definition: FuncDef | MethodDef, values: dict[int, ASTNode]) -> bool:
        """Whether no value is proven to exceed the qualifier of its parameter."""
        limits = dict(enumerate(map(_RANKS.get, _declared_qualifiers(definition))))
        return self._ranks is None or all(
            limits.get(index) is None or (self._ranks.infer(value, {}) or 0) <= limits[index]
            for index, value in values.items()
        )

    def overloads_for(self, call: FuncCall) -> list:
        """Break an equal-type tie with the weakest qualifiers the arguments fit."""
        fitting = self._definitions(call)
        if len(fitting) < 2 or len(set(map(_signature, fitting))) != 1:
            return fitting
        # _definitions has eliminated disallowed qualifiers. An unknown
        # argument is not evidence that it fits the weaker declaration.
        if self._ranks is None or any(self._ranks.infer(arg, {}) is None
                                      for arg in (*call.args, *call.kwargs.values())):
            return fitting
        ranks = [sum(_qualifier_ranks(item)) for item in fitting]
        best = min(ranks)
        return [item for item, rank in zip(fitting, ranks) if rank == best]

    def _is_emitted(self, call: FuncCall) -> bool:
        """Whether the call is surely written as C++. One the script does not
        reach is left out; an argument of another call or a table may be."""
        _, owner, inside = self.places[id(call)]
        return not inside and owner in self._reached and self.type_of(call) != "table"

    def cannot_compile(self, call: FuncCall, definition: FuncDef) -> bool:
        """Whether the C++ of a call surely does not take this definition."""
        values = _bind(definition, call)
        if values is None or not self._is_emitted(call):
            return False
        declared = _signature(definition)
        return any(
            self._stored_apart(actual, declared[index])
            for index, value in values.items()
            for actual in self._given.get(self._bindings.get(id(value)), (self.type_of(value),))
        )

    def _stored_apart(self, actual: str | None, declared: str) -> bool:
        """Whether C++ has no conversion between the values of two types."""
        if actual in (None, "na"):
            return False
        one, other = self._stored(actual), self._stored(declared)
        if "?" in one + other:
            one, other = one.partition("<")[0], other.partition("<")[0]
        return one != other

    def _stored(self, text: str) -> str:
        """A type by its C++ storage: plain values, tables and enums convert
        into each other, and as elements bools, colors and enums can be ints."""
        if text in _PROOFS or text in _OPEN_TYPES or text in self._enums or text == "table":
            return ""
        elements = {**dict.fromkeys((*self._enums, "bool", "color"), "int"), "table": "?"}
        return re.sub(r"[\w.]+", lambda word: elements.get(word[0], word[0]), text)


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


def separate_builtin_types(program: Program, budget: TimeBudget | None = None) -> None:
    """Name a type apart from the built-in namespace it is spelled like.

    From its declaration on, the script's ``type line`` is meant wherever a
    type is written, by ``line.new(...)`` and by ``line.copy(object)``. Any
    other member stays the namespace's: ``math.abs(x)`` beside ``type math``,
    ``array.new<float>()`` beside ``type array``.
    """
    from .analyzer.base import _BUILTIN_NAMESPACE_NAMES
    from .analyzer.callable_history_names import AUTHORED_LOCAL_NAMES

    # Pine keeps the word ``text`` for itself; no type may have it.
    namespaces = _BUILTIN_NAMESPACE_NAMES - {"text"}
    if not any(isinstance(stmt, TypeDecl) and stmt.name in namespaces
               for stmt in program.body):
        return
    allocate = _identity_allocator(program)
    visible: dict[str, str] = {}

    def written(hint):
        return hint and _TYPE_WORD.sub(lambda word: visible.get(word[0], word[0]), hint)

    for statement in program.body:
        if isinstance(statement, TypeDecl) and statement.name in namespaces:
            name = statement.name
            if name not in visible:
                visible[name] = allocate(f"pf_type_{name}")
            statement.name = visible[name]
        # A library never sees the types of the script that imports it.
        if not visible or (statement.annotations or {}).get("library"):
            continue
        for node in _nodes(statement):
            if budget is not None:
                budget.check(node.loc, phase=Phase.ANALYZER)
            notes = node.annotations or {}
            for key in ("param_type_hints", "template_args"):
                if key in notes:
                    notes[key] = [written(hint) for hint in notes[key]]
            if isinstance(node, VarDecl):
                node.type_hint = written(node.type_hint)
            elif isinstance(node, MethodDef):
                node.type_name = written(node.type_name)
            elif isinstance(node, TypeDecl):
                for item in node.fields:
                    item.type_name = written(item.type_name)
            elif isinstance(node, FuncCall):
                callee = node.callee
                if (isinstance(callee, MemberAccess) and isinstance(callee.object, Identifier)
                        and (callee.member == "new"
                             and not (callee.annotations or {}).get("template_args")
                             or callee.member == "copy" and (node.args or node.kwargs))):
                    callee.object.name = visible.get(callee.object.name, callee.object.name)
    program.annotations = {
        **(program.annotations or {}),
        AUTHORED_LOCAL_NAMES: {
            **(program.annotations or {}).get(AUTHORED_LOCAL_NAMES, {}),
            **{private: name for name, private in visible.items()},
        },
    }


def separate_builtin_functions(program: Program, budget: TimeBudget | None = None) -> None:
    """Bind bare calls before any pass interprets a built-in spelling."""
    from .analyzer.callable_history_names import AUTHORED_LOCAL_NAMES
    from .codegen.tables import SKIP_FUNC_NAMES

    separate_builtin_types(program, budget)
    bare = (BUILTIN_FUNCTIONS.keys() | SKIP_FUNC_NAMES | _SCALAR_TYPES.keys()
            | {"barssince", "strategy", "indicator"})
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


def _refuse_untold(program: Program, private: str,
                   calls: list[tuple[FuncCall, list[FuncDef]]]) -> NoReturn:
    """Name the definitions a call can mean, by the types of their parameters."""
    from .analyzer.callable_history_names import AUTHORED_LOCAL_NAMES

    name = (program.annotations or {}).get(AUTHORED_LOCAL_NAMES, {}).get(private, private)
    diagnostics = []
    for call, definitions in calls:
        listed = [f"{name}({', '.join(_signature(item))})" for item in definitions]
        diagnostics.append(Diagnostic(
            level=Level.ERROR, phase=Phase.ANALYZER, location=call.callee.loc,
            message=f"The call of '{name}' can mean {' or '.join(listed)}: "
                    "the types of its arguments do not tell which.",
            hint="Write the type of the variable or parameter the call passes.",
        ))
    raise CompileError(diagnostics)


def bind_scalar_overloads(program: Program, *,
                          budget: TimeBudget | None = None) -> Program:
    """Resolve overloads before passes that look up a callable by name.

    Keep duplicate required signatures together for the analyzer. Leave early
    calls to the existing source-order checks. An unresolved method group
    keeps its names so the generated C++ can select a method.

    A function call the types do not tell is refused when the name's lookup
    surely fails to compile, and else keeps that lookup.
    """
    separate_builtin_functions(program, budget)
    positions = {id(statement): index for index, statement in enumerate(program.body)}
    groups: dict[tuple[str | None, str], list[FuncDef | MethodDef]] = {}
    for statement in program.body:
        if isinstance(statement, (FuncDef, MethodDef)):
            receiver = compact_type(getattr(statement, "type_name", None))
            groups.setdefault((receiver, statement.name), []).append(statement)
    groups = {
        (receiver, name): definitions for (receiver, name), definitions in groups.items()
        if len(definitions) > 1
        and (receiver is None or (None, name) not in groups)
        and len(set(map(required_signature, definitions))) == len(definitions)
    }
    if not groups:
        return program

    types = _CallTypes(program, budget)
    allocate = _identity_allocator(program)
    identities: list[tuple[FuncDef | MethodDef, str]] = []
    bound: list[tuple[FuncCall, FuncDef | MethodDef]] = []
    for (receiver, name), definitions in groups.items():
        final = definitions[-1]
        calls = [(call, types.overloads_for(call)) for call in types.calls(receiver, name)]
        if any(id(item) not in positions for _, fitting in calls for item in fitting):
            continue  # A definition inside of a block has its own refusal.
        told = [(call, fitting[0]) for call, fitting in calls if len(fitting) == 1]
        untold = [(call, fitting or definitions) for call, fitting in calls if len(fitting) != 1]
        early = any(types.places[id(call)][0] <= positions[id(final)] for call, _ in calls)
        signatures = [_signature(item) for item in definitions]
        plain = receiver is None and all(
            written is None or written in _SCALAR_TYPES
            for signature in signatures for written in signature
        )
        # Only distinct, fully written types supplied a compile-time mismatch
        # proof before. An inferred parameter has no fixed C++ storage here.
        if (untold and receiver is None and not plain
                and len({s for s in signatures if None not in s}) == len(definitions)):
            # An early call can leave the name to any of the definitions.
            if all(any(types.cannot_compile(call, item) for call, _ in calls)
                   for item in (definitions if early else [final])):
                _refuse_untold(program, name, untold)
        if ((plain and early) or (untold and (early or receiver is not None))
                or any(positions[id(item)] >= types.places[id(call)][0] for call, item in told)):
            continue
        if plain or untold:
            # Calls without a selection still use the final name. Its
            # signature alone cannot prove a mismatch for the original group.
            final.annotations = {
                **(final.annotations or {}), "scalar_overload_fallback": True,
            }
        for ordinal, definition in enumerate(definitions[:-1], 1):
            identities.append((definition, allocate(f"pf_overload_{name}_{ordinal}")))
        bound += told
    for definition, identity in identities:
        definition.name = identity
    for call, definition in bound:
        # Selection is complete. Where an int parameter took a quotient,
        # let the existing per-call value inference carry the fraction.
        # A written int here would reject the argument or truncate it.
        if isinstance(definition, FuncDef):
            hints = (definition.annotations or {}).get("param_type_hints", ())
            for index, value in (_bind(definition, call) or {}).items():
                if index < len(hints) and hints[index] == "int" and types.type_of(value) == "float":
                    hints[index] = None
        if isinstance(call.callee, MemberAccess):
            call.callee.member = definition.name
        else:
            call.callee.name = definition.name
    return program
