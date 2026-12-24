"""Give overloads distinct identities before helper lowering.

A call means a definition above it whose parameters its arguments fit, by type
and by qualifier, and of several the first that no other one is narrower than.
A parameter without a type takes every value, so what it holds shows in the
call: a function is worked out once for every kind of arguments its calls pass.

Every later pass finds a callable by its name, so the names are told apart
before the first of them. The parser and the library linker run earlier and
never ask which of several definitions a call means.

The final declaration keeps the source name. Earlier declarations get stable
names shared by every subsequent pass, and so does a copy of a function whose
arguments reach an overload, whose own calls mean other definitions, or whose
arguments decide how version 5 reads a place of it (``library_v5.Kinds``).
"""

from __future__ import annotations

import copy
import re
from bisect import bisect_left
from collections.abc import Callable, Iterable
from contextlib import contextmanager

from .analyzer import TA_CLASS_MAP, Analyzer
from .analyzer.operators import builtin_result, is_refused_value
from .analyzer.qualifiers import _RANKS, _SERIES, _SIMPLE, FixedValues, _declared_qualifiers
from .analyzer.tables import BUILTIN_VARS
from .analyzer.value_bindings import ValueBindings
from .array_binding import array_result_spec
from .ast_nodes import (
    ArgOrder, ASTNode, BinOp, BoolLiteral, EnumDecl, ForInStmt, ForStmt, FuncCall,
    FuncDef, Identifier, IfStmt, MemberAccess, MethodDef, NaLiteral, Program, Subscript,
    SwitchStmt, TupleAssign, TupleLiteral, TypeDecl, UnaryOp, VarDecl, WhileStmt,
)
from .builtin_constants import TA_PROPERTY_INDICATORS, constant_value
from .codegen.drawing import _DRAWING_GETTER_RET, ALL_DRAWING_METHODS
from .codegen.tables import (
    ARRAY_METHODS, CHART_POINT_FIELDS, MAP_METHODS, MATRIX_METHODS, MATRIX_RETURNING_METHODS,
)
from .color_constants import COLOR_PARAMETERS
from .diagnostic_codes import render_diagnostic
from .errors import CompileError, Diagnostic, Level, Phase
from .input_defaults import plain_input_default
from .intrinsic_binding import deciding_arguments
from .library_inline import (
    CALLED_NAME, WRITTEN_PARAMETERS, drop_unmeant_definitions, is_source_form,
)
from .library_v5 import BY_CALL, Kinds, _keep_order, _like
from .limits import TimeBudget, syntax_children
from .matrix_overloads import matrix_right_side
from .method_binding import (
    MethodBindError, bind_method_call, method_receiver_is_used, signature_from_method_def,
)
from .pine_spelling import expr_start
from .signatures import (
    ARRAY_METHOD_PARAMETERS, BUILTIN_FUNCTIONS, DISPLAY_FUNCTIONS, KEY, MATH_CONSTANTS, MEAN,
    NAMESPACE_RESULTS, NUMBER, SYMINFO_WHOLE_NUMBERS, TRADE_ACCESSOR_FUNCTIONS, get_intrinsic,
    get_return_type, get_variable_type_spec, method_result, pine_collection_result,
    resolve_overload,
)
from .symbols import PineType, TypeSpec
from .written_types import (
    DRAWN_TYPES, WrittenTypes, _results, compact_type, element_type, text_argument,
)


_SCALAR_TYPES = {
    "float": PineType.FLOAT,
    "int": PineType.INT,
    "bool": PineType.BOOL,
    "string": PineType.STRING,
    "color": PineType.COLOR,
}
_PROOFS = {**_SCALAR_TYPES, "na": PineType.NA, "quotient": PineType.FLOAT}
_NUMBERS = frozenset({"int", "float", "number", "quotient"})
# The other types a value can go to: an int goes to a float, and a value known
# only as a number or as a plain value can have any of those types. A whole
# number divided by another is an int to the type check, and its value a float.
_OPEN_TYPES = {"int": _NUMBERS, "number": _NUMBERS, "quotient": {"int", "float"},
               "plain": _SCALAR_TYPES.keys()}
# How far a value is from another written type that takes it. A whole number
# divided by another counts as an int here. Knowing only that an argument
# is numeric gives neither int nor float an advantage.
_STEPS = {("int", "float"): 1, ("quotient", "float"): 1}
# Like a quotient, these results select int but can still go to a float
# parameter. An ordinary collection of ints cannot do that.
_WHOLE_COLLECTIONS = {}
for _kind in ("array", "matrix"):
    _actual, _whole, _stored = f"{_kind}<quotient>", f"{_kind}<int>", f"{_kind}<float>"
    _WHOLE_COLLECTIONS[_actual] = _whole
    _OPEN_TYPES[_actual] = {_whole, _stored}
    _STEPS[_actual, _stored] = 1
_LISTS = frozenset({"array", "map", "matrix"})
# A table is a number in C++, and only ``na()`` of a table asks which ones stand.
_TABLE = frozenset({"table"})
# Under this name a definition holds the type of the array, the matrix or the
# map that each parameter without a type gets, by its place. It isn't written
# in the script: a check of what is asks for ``param_type_hints``.
KNOWN_LISTS = "known_param_lists"
_OWNERS = DRAWN_TYPES | _LISTS
_BUILT_IN_METHODS = (
    ARRAY_METHODS.keys() | MAP_METHODS.keys() | MATRIX_METHODS.keys() | ALL_DRAWING_METHODS
)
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


def _holds_lists(program: Program) -> bool:
    """Whether a script asks for an array, a matrix, a map or a table at all."""
    return any(
        isinstance(node, MemberAccess)
        and (node.member in ("split", "security_lower_tf", "pivot_point_levels")
             or isinstance(node.object, Identifier) and node.object.name in _LISTS | _TABLE)
        for node in _nodes(program))


def _signature(definition: FuncDef | MethodDef) -> tuple[str | None, ...]:
    """The written type of each parameter, a method's receiver first."""
    hints = (definition.annotations or {}).get("param_type_hints") or ()
    written = [
        compact_type(hints[index]) if index < len(hints) else None
        for index in range(len(definition.params))
    ]
    if isinstance(definition, MethodDef) and written:
        written[0] = written[0] or compact_type(definition.type_name)
    return tuple(written)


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


def _holds_misfit(program: Program, definitions: list[FuncDef | MethodDef]) -> bool:
    """Whether a function of the script can't take a call of its name."""
    named: dict[str, list[FuncDef | MethodDef]] = {}
    for item in definitions:
        named.setdefault(_called_name(item), []).append(item)
    return any(
        isinstance(node, FuncCall) and isinstance(node.callee, Identifier)
        and any(_bind(item, node) is None for item in named.get(node.callee.name, ()))
        for node in _nodes(program))


def _with_defaults(definition: FuncDef | MethodDef,
                   values: dict[int, ASTNode]) -> dict[int, ASTNode | None]:
    """Fill omitted arguments only after a definition has been chosen."""
    defaults = (definition.annotations or {}).get("param_defaults") or ()
    return {**dict(enumerate(defaults)), **values}


def _fits(actual: str | None, declared: str | None) -> bool:
    """Whether a value can go to a parameter; a value of unknown type can."""
    if declared is None or actual in (None, declared):
        return True
    if actual == "na":
        return declared != "bool"  # A bool is never na.
    if actual.endswith("<?>"):
        return declared.startswith(actual[:-2])
    return declared in _OPEN_TYPES.get(actual, ())


def _has_built_in_method(kind: str | None, name: str) -> bool:
    """Whether a type itself has a built-in method of this name: ``put`` is one
    of a map and none of a table."""
    owner = (kind or "").partition("<")[0]
    lists = {"array": ARRAY_METHODS, "map": MAP_METHODS, "matrix": MATRIX_METHODS}
    if owner in lists:
        return name in lists[owner]
    return owner in DRAWN_TYPES and f"{owner}.{name}" in DISPLAY_FUNCTIONS


def _known_argument_type(kind: str | None) -> bool:
    """A scalar, drawing or collection whose type we can name as written."""
    if kind in _SCALAR_TYPES or kind in DRAWN_TYPES or kind in _WHOLE_COLLECTIONS:
        return True
    if not element_type(kind) or "?" in kind:
        return False
    # A library's private type name or an enum's storage type is not proof.
    return all(word in _SCALAR_TYPES or word in DRAWN_TYPES
               for word in _TYPE_WORD.findall(kind))


def _misfit(actual: str | None, declared: str | None) -> bool:
    """A poor match for ranking need not prove that the call is wrong."""
    if _fits(actual, declared):
        return False
    # The analyzer checks a float passed to an int. Pine v5 also lets a
    # number stand for a bool.
    if actual in _NUMBERS and (declared in _NUMBERS or declared == "bool"):
        return False
    return _known_argument_type(actual) and _known_argument_type(declared)


def _is_no_cpp_argument(actual: str | None, declared: str | None) -> bool:
    """Whether no C++ takes the argument, a text for a number for example."""
    if actual is None or declared is None:
        return False
    return is_refused_value("int" if actual == "quotient" else actual, declared)


def _step(actual: str | None, declared: str | None, is_bare: bool = False) -> int | None:
    """How far a value is from a parameter, None if the parameter can't take it.
    ``is_bare`` is the word ``na`` itself, which has no type of its own."""
    if declared is None:
        return 2  # It takes a value of any type.
    if is_bare:
        # Any plain value first, a bool as well, then a list, a drawing or an object.
        return 0 if declared in _SCALAR_TYPES else 1
    if not _fits(actual, declared):
        return None
    if actual == "na":
        return 0 if declared in _NUMBERS else 1  # A name that holds na is a number first.
    return _STEPS.get((actual, declared), 0)


def _is_within(one: tuple, other: tuple) -> bool:
    """Whether one of two parameters for the same argument is at least as
    narrow as the other, in its type and in its qualifier.

    The word ``na`` tells nothing of its type: an int is narrower than a float
    for it, and other types that fit it equally well don't compare.
    """
    (step, limit, declared, is_bare), (other_step, other_limit, other_type, _) = one, other
    if (is_bare and step == other_step
            and declared != other_type and (declared, other_type) != ("int", "float")):
        return False
    return step <= other_step and limit <= other_limit


def _limits(definition: FuncDef | MethodDef) -> tuple[int | None, ...]:
    """The highest qualifier each parameter takes, None where none is written."""
    written = [_RANKS.get(item) for item in _declared_qualifiers(definition)]
    return tuple(written[index] if index < len(written) else None
                 for index in range(len(definition.params)))


def _key_type(text: str) -> str | None:
    """The type of a map's keys."""
    key, comma, _ = text.partition("<")[2].partition(",")
    return key if comma else None


def _library(statement: ASTNode) -> str | None:
    """The library a statement comes from, None for the script's own."""
    return (statement.annotations or {}).get("library")


def _called_name(definition: FuncDef | MethodDef) -> str:
    """The name by which calls spell a definition."""
    return (definition.annotations or {}).get(CALLED_NAME, definition.name)


def _written_name(definition: FuncDef | MethodDef) -> str:
    """The name of a definition in the source."""
    written = (definition.annotations or {}).get("declaration_names")
    return written[0][0] if written else definition.name


def _joined(types: Iterable[str | None]) -> str | None:
    """The type of a value that is one of several, which share a type or are numbers."""
    seen = set(types)
    told = seen - {"na"}
    exact = told - {None, "int", "number", "plain", "quotient"}
    if exact:
        return exact.pop() if len(exact) == 1 else None
    if told & _NUMBERS:
        return (told.pop() if len(told) == 1
                else "quotient" if told == {"int", "quotient"} else "number")
    if told:
        return "plain" if told == {"plain"} else None
    return "na" if seen else None


def _worked_out(result: TypeSpec, numbers: str) -> str:
    """The type of a ``NUMBER`` or a ``MEAN`` that is made from ``numbers``."""
    return "quotient" if result == MEAN and numbers == "int" else numbers


def _collection_of(kind: str, element: str | None) -> str:
    """The type of an array or a matrix that is made of values of a type."""
    if element == "quotient":
        return f"{kind}<float>"  # The collection holds the fractional value.
    unknown = (None, "na", "number", "plain")
    return f"{kind}<{'?' if element in unknown else element}>"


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
        self._infer(program)

    def _infer(self, program: Program) -> None:
        # The type given to a parameter without one, by function and name.
        self._given: dict[tuple[int, str], str] = {}
        for _ in range(len(self._functions) + 2):
            self._walk(program)
            given = self._given_types()
            if given == self._given:
                break
            self._given = given

    def _declares_type(self, name: str) -> bool:
        return name in self._enums or name in self._fields

    # -- The walk ---------------------------------------------------------

    def _walk(self, program: Program) -> None:
        self._known, self._calls = {}, {}
        self._bindings = {}
        self._scopes: list[dict[str, int]] = [{}]
        for statement in program.body:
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
        if isinstance(node, Identifier):
            scope = next((scope for scope in reversed(self._scopes) if node.name in scope), None)
            if scope is not None:
                self._bindings[id(node)] = scope[node.name], node.name
        elif isinstance(node, (FuncDef, MethodDef)):
            for value in (node.annotations or {}).get("param_defaults") or ():
                self._visit(value)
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
            for child in reversed(list(syntax_children(node))):
                self._visit(child)
        self._settle(node)

    def _settle(self, node: ASTNode) -> None:
        """Note the type of a value whose parts are known."""
        found = self._expression_type(node)
        self._known[id(node)] = None if found in ("", "?") else found

    def _given_types(self) -> dict[tuple[int, str], str]:
        """What the script's calls give each parameter without a type."""
        given = {}
        for name, definitions in self._functions.items():
            if len(definitions) > 1:
                continue
            [definition] = definitions
            bound = []
            for call in self._calls.get(name, ()):
                if isinstance(call.callee, Identifier):
                    values = _bind(definition, call)
                    bound.append({} if values is None else _with_defaults(definition, values))
            for index, written in enumerate(_signature(definition)):
                types = {self.type_of(values.get(index)) for values in bound} - {"na"}
                if len(types) > 1 and types <= _NUMBERS:
                    types = {"number"}  # The one parameter takes an int and a float.
                if written is None and len(types) == 1 and None not in types:
                    given[id(definition), definition.params[index]] = types.pop()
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
            operands = {self.type_of(node.left), self.type_of(node.right)}
            if node.op == "/" or "float" in operands:
                return "float"
            # A sum can be one of texts.
            numeric = node.op != "+" or operands & _NUMBERS
            return "number" if numeric else "plain"
        if isinstance(node, Subscript):
            # A collection's history holds past collections, not their elements.
            return self.type_of(node.object)
        if isinstance(node, MemberAccess):
            namespace = self._namespace(node.object)
            if namespace in self._enums:
                return namespace
            if namespace and not self._declares_type(namespace):
                if (namespace == "math" and node.member in MATH_CONSTANTS
                        or namespace == "ta" and node.member in TA_PROPERTY_INDICATORS):
                    return "float"
                constant = constant_value(namespace, node.member)
                if constant is not None and constant.type_spec.kind == "primitive":
                    return constant.type_spec.name
            if self.type_of(node.object) == "chart.point" and node.member in CHART_POINT_FIELDS:
                return "int" if CHART_POINT_FIELDS[node.member] == "int64_t" else "float"
            return super()._expression_type(node) or ("plain" if namespace else None)
        return _joined(self.type_of(part) for part in _results(node) if part is not node)

    def _declaration_type(self, node: ASTNode | None, value: str | int | None) -> str | None:
        if isinstance(node, ForStmt):
            # The start gives the counter its type, independently of the end.
            start = self.type_of(node.start)
            return start if start in _NUMBERS else "number"
        if isinstance(node, (FuncDef, MethodDef)) and value is None:
            return _joined(map(self.type_of, _results(node.body)))
        # A variable keeps the type of its first value.
        return super()._declaration_type(node, value)

    def _parameter_type(self, node: FuncDef | MethodDef, index: int) -> str | None:
        return _signature(node)[index] or self._given.get((id(node), node.params[index]))

    def _item_type(self, value, index: int) -> str | None:
        types = []
        for node in _results(value):
            if isinstance(node, TupleLiteral):
                types += map(self.type_of, node.elements[index:index + 1])
            elif isinstance(node, TupleAssign):
                # The last line of a body: it gives what its names hold.
                types.append(self._item_type(node.value, index))
            elif isinstance(node, FuncCall):
                payload = self._payload(node)
                finer = self._payload(node, "security_lower_tf")
                if self._definitions(node):
                    types.append(self._result_type(node, index))
                elif payload is not None:
                    types.append(self._item_type(payload, index))
                elif finer is not None:
                    types.append(_collection_of("array", self._item_type(finer, index)))
                else:
                    types.append(self.type_of(node))
        return _joined(types)

    def _result_type(self, call: FuncCall, item: int | None) -> str | None:
        """The type a script function gives for a call, or one item of its tuple."""
        results = {self._declared(id(found), item) for found in self._definitions(call)}
        return results.pop() if len(results) == 1 else None

    def _call_type(self, call: FuncCall) -> str | None:
        if self._definitions(call):
            return self._result_type(call, None)
        callee, count = call.callee, len(call.args) + len(call.kwargs)
        if isinstance(callee, Identifier):
            if callee.name == "input":
                default = self.type_of(plain_input_default(call))
                if default not in (None, "na", "plain"):
                    return default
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
        if namespace == "color" and member in COLOR_PARAMETERS:
            return "float"  # Color constructors were handled above; these read components.
        if namespace is not None:
            fixed = NAMESPACE_RESULTS.get((namespace, member))
            if fixed is not None:
                return fixed.value
            result = builtin_result(get_intrinsic(namespace, member), call)
            if result is not None and result.kind == "primitive":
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
        return _collection_of(kind, _joined(map(self.type_of, call.args)))


class _Run:
    """The script's own statements, or a function worked out for what one call passes."""

    def __init__(self, definition: FuncDef | MethodDef | None = None,
                 types: tuple[str | None, ...] = (),
                 ranks: dict[tuple[int, str], int] | None = None) -> None:
        self.definition = definition
        self.types = types  # Of the parameters, in their order.
        # The qualifiers of the parameters by their binding, and the run itself.
        self.environment = {} if definition is None else {**(ranks or {}), None: self}
        self.rank = _SERIES  # The qualifier of the result.
        self.kinds: Kinds | None = None  # What version 5 knows of the parameters.
        # By id(): the places of version 5 code that hold consts in this run,
        # and those that look at a bool.
        self.settled: dict[int, ASTNode] = {}
        self.looks: list[int] = []
        self.known: dict[object, str | None] = {}
        self.local: set[int] = set()  # The declarations inside.
        # By id(): a call inside, the definition it means and that one's run.
        self.calls: dict[int, tuple[FuncCall, FuncDef | MethodDef | None, _Run | None]] = {}
        # By id(): a call inside of a method on a number, and the method's type.
        self.numbers: dict[int, str] = {}
        # By id(): a call inside that makes the text of an enum's member, and the enum.
        self.titles: list[tuple[int, str]] = []
        self.refusals: dict[int, Diagnostic] = {}  # By call, in this run.
        # A parameter that passes a value on to an overload needs its type
        # even when the calls inside this body all mean the same thing.
        self.hints: tuple[str, ...] | None = None
        self.shape: int | None = None


class _Qualifiers(FixedValues):
    """The qualifier of a value in one run of the function that holds it."""

    def __init__(self, program: Program, bindings: dict[int, tuple[int, str]],
                 script: _Run, budget: TimeBudget | None) -> None:
        super().__init__(program, bindings, "", budget)
        self._script = script

    def _infer(self, node: ASTNode, environment: dict) -> int:
        run = environment.get(None, self._script)
        binding = self.bindings.get(id(node)) if isinstance(node, Identifier) else None
        if binding is not None:
            if run is not self._script and binding[0] not in run.local:
                return self.infer(node, {})  # The script's own value.
            declaration = self.nodes.get(binding[0])
            if isinstance(declaration, VarDecl) and (declaration.is_var or declaration.is_varip):
                return _SERIES
        elif isinstance(node, FuncCall):
            found = run.calls.get(id(node)) or self._script.calls.get(id(node))
            if found is not None and found[2] is not None:
                return found[2].rank
        return super()._infer(node, environment)


class _Meanings(_CallTypes):
    """The definition that each call of a program means.

    A function is worked out once for each kind of arguments its calls pass:
    by their types and, where a qualifier can tell two definitions apart, by
    their qualifiers too. So every value has one type in one run, and a
    parameter without a type holds what the call passes.
    """

    def _infer(self, program: Program) -> None:
        from .analyzer.callable_history_names import AUTHORED_LOCAL_NAMES

        self._run = self._script = _Run()
        self._ranks: _Qualifiers | None = None
        self._walk(program)  # Binds the names.
        self._program, self._here = program, 0
        self._homes: dict[int, int] = {}
        self._named: dict[str, list[FuncDef | MethodDef]] = {}
        for index, statement in enumerate(program.body):
            if isinstance(statement, (FuncDef, MethodDef)):
                self._homes[id(statement)] = index
                self._named.setdefault(_called_name(statement), []).append(statement)
        self._int_methods = {
            name for name, group in self._named.items()
            if any(isinstance(item, MethodDef) and _signature(item)[0] == "int" for item in group)}
        self._by_rank = any(
            limit is not None and limit < _SERIES
            for group in self._named.values() if len(group) > 1
            for definition in group for limit in _limits(definition))
        self._by_kind = any(BY_CALL in (definition.annotations or {})
                            for group in self._named.values() for definition in group)
        authored = (program.annotations or {}).get(AUTHORED_LOCAL_NAMES, {})
        # The built-in functions of which the script has namesakes, by their names.
        self._namesakes = {name: authored[name] for name in self._named if name in authored}
        # By id(): a call that means the built-in one in some run, and both names.
        self.left: dict[int, tuple[str, str]] = {}
        # By id(): the methods whose name would hide the built-in one from a call.
        self.hiding: set[int] = set()
        self._ranks = _Qualifiers(program, self._bindings, self._script, self._budget)
        self._script.kinds = Kinds(self._bindings, self._ranks.nodes, self._ranks.writes)
        self._runs: dict[tuple, _Run] = {}
        self._read: set[int] = set()  # The definitions that have a run.
        self._active: dict[int, _Run] = {}
        self._finished: list[_Run] = []
        self._known, self._scopes = self._script.known, [{}]
        for index, statement in enumerate(program.body):
            self._here = index
            self._visit(statement)
        started = {key[0] for key in self._runs}
        for group in self._named.values():
            for definition in group:
                if id(definition) not in started:
                    self._start(definition, {})  # Nothing calls it.

    def runs(self) -> list[_Run]:
        """The run of the script's own statements and all runs of its functions."""
        return [self._script, *self._runs.values()]

    def reached(self) -> list[_Run]:
        """The run of the script's own statements and those its calls lead to."""
        found: dict[int, _Run] = {}
        pending = [self._script]
        for run in pending:
            if id(run) not in found:
                found[id(run)] = run
                pending += [inner for _, _, inner in run.calls.values() if inner is not None]
        return list(found.values())

    def _overload_helpers(self, reached: list[_Run]) -> set[int]:
        """Follow arguments of overloaded functions back through the values
        they read. A call can name different definitions in different runs."""
        overloads = {
            name for name, group in self._named.items()
            if sum(isinstance(item, FuncDef) for item in group) > 1
        }
        if not overloads:
            return set()
        arguments: dict[tuple[int, str], list[ASTNode]] = {}
        results: dict[int, dict[int, FuncDef]] = {}
        pending: list[ASTNode | None] = []
        for run in reached:
            for call, item, _ in run.calls.values():
                if not isinstance(item, FuncDef):
                    continue
                targets = results.setdefault(id(call), {})
                if id(item) in targets:
                    continue
                targets[id(item)] = item
                if _called_name(item) in overloads:
                    pending.extend(call.args)
                    pending.extend(call.kwargs.values())
                written = _signature(item)
                if None in written and (values := _bind(item, call)) is not None:
                    for index, value in _with_defaults(item, values).items():
                        if written[index] is None and value is not None:
                            binding = id(item), item.params[index]
                            arguments.setdefault(binding, []).append(value)

        helpers: set[int] = set()
        seen: set[int] = set()
        while pending:
            node = pending.pop()
            if node is None or id(node) in seen:
                continue
            seen.add(id(node))
            if self._budget is not None and len(seen) % 256 == 0:
                self._budget.check(node.loc, phase=Phase.ANALYZER)
            if isinstance(node, Identifier):
                binding = self._bindings.get(id(node))
                if binding is None:
                    continue
                if binding in arguments:
                    helpers.add(binding[0])
                    pending.extend(arguments.pop(binding))
                declaration = self._declarations.get(binding[0])
                if isinstance(declaration, (VarDecl, TupleAssign)):
                    pending.append(declaration.value)
                elif isinstance(declaration, ForInStmt):
                    pending.append(declaration.iterable)
                elif isinstance(declaration, ForStmt):
                    pending.extend((declaration.start, declaration.end, declaration.step))
            elif isinstance(node, FuncCall) and id(node) in results:
                pending.extend(results[id(node)].values())
            elif isinstance(node, FuncDef):
                if None in _signature(node):
                    helpers.add(id(node))
                pending.extend(_results(node.body))
            else:
                pending.extend(syntax_children(node))
        return helpers

    def _holds(self, kind: str | None, wanted: frozenset[str],
               inside: tuple[str, ...] = ()) -> bool:
        """Whether a value of a type is one of the ``wanted``, or an object with
        one of these in it."""
        return kind is not None and kind not in inside and (
            kind.partition("<")[0] in wanted
            or any(self._holds(field, wanted, (*inside, kind))
                   for field in self._fields.get(kind, {}).values()))

    def _lists(self) -> Callable[[_Run], tuple[str | None, ...]]:
        """The type that each parameter without a type has in a run, where it
        holds an array, a matrix, a map or a table, and None for every other
        one. That of a method has the kind of its number as well: a function
        gets a body for whole numbers and one for decimals later, a method
        doesn't. A missing value is one of the first kind that the parameter
        gets. So is a value of no known type in a body that nobody calls, and
        one beside a table."""
        first: dict[tuple[int, int], str] = {}
        reached = {id(run): run for run in self.reached()[1:]}

        def told(run: _Run, kind: str | None) -> str | None:
            number = isinstance(run.definition, MethodDef) and kind in _NUMBERS
            return kind if number or self._holds(kind, _LISTS | _TABLE) else None

        def joins_first(run: _Run, kind: str | None, other: str | None) -> bool:
            return kind == "na" or kind is None and (
                id(run) not in reached
                or self._holds(other, _TABLE) and not self._holds(other, _LISTS))

        for run in (*reached.values(), *self._runs.values()):
            for index, kind in enumerate(run.types):
                if told(run, kind) is not None:
                    first.setdefault((id(run.definition), index), kind)

        def lists(run: _Run) -> tuple[str | None, ...]:
            kinds = ((kind, first.get((id(run.definition), index)))
                     for index, (kind, written) in enumerate(
                         zip(run.types, _signature(run.definition))) if written is None)
            return tuple(other if joins_first(run, kind, other) else told(run, kind)
                         for kind, other in kinds)

        return lists

    def lists_differ(self) -> bool:
        """Whether two calls give a parameter without a type arrays, matrices or
        maps of two types, or one of these or a table and something else, or
        give that of a method a whole number and a decimal."""
        lists, kinds = self._lists(), {}
        return any(kinds.setdefault(id(run.definition), found) != found
                   for run in self.reached()[1:] for found in (lists(run),))

    def titles_differ(self) -> bool:
        """Whether a function makes texts of the members of one enum for a call,
        and of another enum or of something else for the next. A text looks up
        the titles of one enum."""
        titles = {}
        return any(titles.setdefault(id(run.definition), run.titles) != run.titles
                   for run in self.reached()[1:])

    def note_numbers(self) -> None:
        """``_note_number`` where a function has one body for all its calls: they
        have to mean the same method."""
        told: dict[int, tuple[FuncCall, FuncDef | MethodDef | None, set[str | None]]] = {}
        for run in self.reached():
            for call, item, _ in run.calls.values():
                told.setdefault(id(call), (call, item, set()))[2].add(run.numbers.get(id(call)))
        for call, item, kinds in told.values():
            if len(kinds) == 1 and None not in kinds:
                _note_number(call, item, *kinds)

    def _can_run(self) -> dict[int, _Run]:
        """By id(): the runs that the script's own statements lead to."""
        named: dict[str, list[_Run]] = {}
        for run in self._runs.values():
            named.setdefault(_called_name(run.definition), []).append(run)
        found: dict[int, _Run] = {}
        pending = [self._script]
        for run in pending:
            if id(run) not in found:
                found[id(run)] = run
                for call, _, inner in run.calls.values():
                    # A call that means none for sure can mean each of its name.
                    name = getattr(call.callee, "member", getattr(call.callee, "name", None))
                    pending += named.get(name, ()) if inner is None else (inner,)
        return found

    def _fits_none(self, call: FuncCall) -> bool:
        """Whether a call names functions or methods of the script and gives
        none of them one value for each parameter."""
        callee = call.callee
        name = getattr(callee, "member", getattr(callee, "name", None))
        group = self._named.get(name, [])
        if isinstance(callee, MemberAccess):
            owner = self.type_of(callee.object)
            group = [] if owner is None or _has_built_in_method(owner, name) else [
                item for item in group
                if isinstance(item, MethodDef) and _fits(owner, _signature(item)[0])]
        return (bool(group) and id(call) not in self.left
                and all(_bind(item, call) is None for item in group))

    def misfits(self) -> set[int]:
        """By id(): the definitions that the script never reaches and in which
        a call fits no function or method of its name, and those that call one
        of these. TradingView runs a script as if they were absent."""
        live = {id(run.definition) for run in self._can_run().values()}
        idle = [run for run in self._runs.values() if id(run.definition) not in live]
        found: set[int] = set()
        for run in idle:
            with self._inside(run):
                if any(item is None and self._fits_none(call)
                       for call, item, _ in run.calls.values()):
                    found.add(id(run.definition))
        more = found
        while more:
            more = {id(run.definition) for run in idle
                    if any(id(item) in found for _, item, _ in run.calls.values())} - found
            found = found | more
        return found

    def unused(self) -> set[int]:
        """By id(): the definitions that the script never reaches, if one of
        them hands a function that it does reach an array, a matrix or a map of
        another type than the script, or a table where the script doesn't. The
        later passes read them all, and what a function holds would go by the
        first call, which never runs."""
        used = self._can_run()
        lists, handed = self._lists(), {}
        for run in [*used.values()][1:]:
            handed.setdefault(id(run.definition), set()).add(lists(run))
        if all(id(run) in used or lists(run) in handed.get(id(run.definition), (lists(run),))
               for run in self._runs.values()):
            return set()
        return {id(run.definition) for run in self._runs.values()}.difference(handed)

    def known_lists(self) -> dict[int, list[str | None]]:
        """By id(run): the array, the matrix or the map that each parameter
        without a type holds in it, by its place. A later pass reads a body
        before the calls that tell it. The numbers of an ``array<quotient>``
        are floats and its type says ints, so that one stays unknown."""
        lists, found = self._lists(), {}
        for run in self._runs.values():
            kinds = iter(lists(run))
            told = [next(kinds) if written is None else None
                    for written in _signature(run.definition)]
            told = [kind if kind is not None and kind.partition("<")[0] in _LISTS
                    and "?" not in kind and "quotient" not in kind else None for kind in told]
            if any(told):
                found[id(run)] = told
        return found

    def variants(self) -> dict[int, dict[int | None, _Run]]:
        """Keep one body per distinct signature, choice of calls and v5 reading,
        and one for each type of the arrays, matrices and maps it gets and for
        each enum whose members it makes texts of."""
        reached = self.reached()
        helpers = self._overload_helpers(reached)
        lists = self._lists()
        shapes: dict[tuple, int] = {}
        # A callee finishes first. Its choice of body is part of its caller's.
        for run in self._finished:
            if id(run.definition) in helpers and all(
                    kind not in (None, "na", "number", "plain", "quotient") and "?" not in kind
                    for kind in run.types):
                run.hints = tuple(_WHOLE_COLLECTIONS.get(kind, kind) for kind in run.types)
            meant = tuple((id(found), inner.shape) for _, found, inner in run.calls.values()
                          if inner is not None)
            key = (id(run.definition), run.hints, meant, tuple(run.settled), tuple(run.looks),
                   lists(run), tuple(run.titles))
            run.shape = shapes.setdefault(key, len(shapes))

        found: dict[int, dict[int | None, _Run]] = {}
        for run in reached[1:]:
            found.setdefault(id(run.definition), {}).setdefault(run.shape, run)
        for run in self._runs.values():
            kept = found.setdefault(id(run.definition), {run.shape: run})
            if run.shape not in kept:
                # A call in an unused body names the first copy. It must
                # still be allowed to pass a different type to that copy.
                first = next(iter(kept.values()))
                if first.types != run.types:
                    first.hints = None
        return found

    # -- The runs ---------------------------------------------------------

    def _visit(self, node: ASTNode | None) -> None:
        if self._ranks is None or id(node) not in self._homes:
            super()._visit(node)
            return
        for value in (node.annotations or {}).get("param_defaults") or ():
            self._visit(value)
        if None not in _signature(node) and not (self._by_rank and None in _limits(node)):
            self._start(node, {})  # Its calls show nothing more.

    def _declare(self, node: ASTNode, names: Iterable[str | None]) -> None:
        super()._declare(node, names)
        self._run.local.add(id(node))

    def _settle(self, node: ASTNode) -> None:
        if self._ranks is None:
            return
        if isinstance(node, FuncCall):
            self._leave_to_built_in(node)
            definition = self._meant(node)
            values = {} if definition is None else _bind(definition, node) or {}
            run = None if definition is None else self._start(definition, values)
            self._run.calls[id(node)] = node, definition, run
            around = self._run.definition
            if (around is not None and None in _signature(around)
                    and isinstance(definition, MethodDef)
                    and _called_name(definition) in self._int_methods
                    and self.type_of(values.get(0)) in ("int", "quotient", "float")):
                self._run.numbers[id(node)] = _signature(definition)[0]
            if self._enums and (enum := self.type_of(text_argument(node))) in self._enums:
                self._run.titles.append((id(node), enum))
        kinds = self._run.kinds
        if kinds.takes(node):
            self._run.settled[id(node)] = node
        if any(self.type_of(value) == "bool" for value in kinds.looked_at(node)):
            self._run.looks.append(id(node))
        super()._settle(node)

    def _start(self, definition: FuncDef | MethodDef, values: dict[int, ASTNode]) -> _Run:
        """The run of a function for the values that a call gives it."""
        values = _with_defaults(definition, values)
        types = tuple(written or self.type_of(values.get(index))
                      for index, written in enumerate(_signature(definition)))
        ranks = {
            (id(definition), name): self._rank(values.get(index)) if limit is None else limit
            for index, (name, limit) in enumerate(zip(definition.params, _limits(definition)))
        } if self._by_rank else {}
        kinds = self._run.kinds.inside(definition, values if self._by_kind else {})
        key = id(definition), types, tuple(ranks.values()), tuple(kinds.passed.values())
        # A function that calls itself has a refusal of its own.
        run = self._runs.get(key) or self._active.get(id(definition))
        if run is None:
            if self._budget is not None and id(definition) in self._read:
                # Each further run reads the body again, and can write it again.
                self._budget.expand(
                    self._budget.size(definition), definition.loc, Phase.ANALYZER,
                    self._namesakes.get(definition.name, definition.name))
            self._read.add(id(definition))
            run = self._runs[key] = self._active[id(definition)] = _Run(definition, types, ranks)
            run.kinds = kinds
            self._work_out(run)
            del self._active[id(definition)]
        return run

    def _work_out(self, run: _Run) -> None:
        definition = run.definition
        scopes, here = self._scopes, self._here
        self._scopes, self._here = [{}], self._homes[id(definition)]
        with self._inside(run):
            self._block(definition.body, definition, definition.params)
            if self._by_rank and definition.body:
                run.rank = max(_SIMPLE, self._rank(definition.body[-1]))
        self._scopes, self._here = scopes, here
        self._finished.append(run)

    @contextmanager
    def _inside(self, run: _Run):
        outer = self._run, self._known
        self._run, self._known = run, run.known
        yield
        self._run, self._known = outer

    def _rank(self, value: ASTNode | None) -> int:
        found = self._ranks.infer(value, self._run.environment)
        return _SERIES if found is None else found

    # -- The types --------------------------------------------------------

    def type_of(self, node: ASTNode | None) -> str | None:
        known = self._run.known if id(node) in self._run.known else self._script.known
        return known.get(id(node))

    def _declared(self, declaration: int, value: str | int | None) -> str | None:
        if declaration in self._run.local:
            return super()._declared(declaration, value)
        with self._inside(self._script):
            return super()._declared(declaration, value)

    def _parameter_type(self, node: FuncDef | MethodDef, index: int) -> str | None:
        return self._run.types[index] if node is self._run.definition else _signature(node)[index]

    def _declaration_type(self, node: ASTNode | None, value: str | int | None) -> str | None:
        if isinstance(node, ForInStmt) and node.vars and value != node.vars[-1]:
            owner = self.type_of(node.iterable) or ""
            return "int" if owner.startswith(("array<", "matrix<")) else _key_type(owner)
        return super()._declaration_type(node, value)

    def _definitions(self, call: FuncCall) -> list:
        definition = self._meaning(call)[1]
        return [] if definition is None else [definition]

    def _meaning(self, call: FuncCall):
        return (self._run.calls.get(id(call)) or self._script.calls.get(id(call))
                or (call, None, None))

    def _result_type(self, call: FuncCall, item: int | None) -> str | None:
        run = self._meaning(call)[2]
        with self._inside(run):
            return self._declared(id(run.definition), item)

    def _expression_type(self, node: ASTNode) -> str | None:
        parts = []
        if id(node) in self._run.settled:
            return "int"  # A whole quotient, or a length.
        if isinstance(node, MemberAccess):
            # The text that stores a built-in enum does not make it a
            # string argument. Leave its own type check to the analyzer.
            constant = self._builtin_constant_info(node)
            if constant is not None and constant.type_spec.kind == "enum":
                return "plain"
            namespace = self._namespace(node.object)
            if namespace and f"{namespace}.{node.member}" in SYMINFO_WHOLE_NUMBERS:
                return "int"
            spec = get_variable_type_spec(namespace, node.member) if namespace else None
            if spec is not None and spec.name in _SCALAR_TYPES:
                return spec.name
        elif isinstance(node, BinOp) and node.op in ("+", "-", "*", "/", "%"):
            parts = [node.left, node.right]
        elif isinstance(node, UnaryOp) and node.op != "not":
            parts = [node.operand]
        elif isinstance(node, Subscript):
            parts = [node.object]
        kinds = {self.type_of(part) for part in parts}
        if kinds and kinds <= {"int", "quotient"} and (
                "quotient" in kinds or isinstance(node, BinOp) and node.op == "/"):
            return "quotient"
        return super()._expression_type(node)

    def _call_type(self, call: FuncCall) -> str | None:
        if self._definitions(call):
            return self._result_type(call, None)
        found = self._built_in_type(call)
        if found is None and isinstance(call.callee, MemberAccess) and self.type_of(
                call.callee.object) is not None:
            # A method of the script's would be known: it is a built-in one.
            found = WrittenTypes._call_type(self, call)
        return found or super()._call_type(call)

    def _built_in_type(self, call: FuncCall) -> str | None:
        """The type of a built-in function's result, where its arguments tell it."""
        name = self._ranks.builtin_name(call) or ""
        namespace, _, member = name.rpartition(".")
        if name == "input" or self._payload(call) is not None:
            return None  # The base class tells these.
        if name == "request.security_lower_tf":
            return _collection_of(
                "array", self.type_of(self._payload(call, "security_lower_tf")))
        if isinstance(call.callee, MemberAccess):
            found = self._collection_result(call, namespace)
            if found is not None or namespace in ("array", "map", "matrix"):
                return found
        function = get_intrinsic(namespace or None, member) or get_intrinsic(None, name)
        if function is None:
            return None
        form = resolve_overload(function, len(call.args) + len(call.kwargs))
        if not form.type_of:
            return None if form.value_type is None else str(form.value_type)
        kind = _joined(self.type_of(value)
                       for _, value in deciding_arguments(function, form, call))
        if form.result is None:
            return None if kind in ("na", "plain") else kind
        # It takes nothing but numbers.
        return _worked_out(form.result, kind) if kind in _NUMBERS else "number"

    def _collection_result(self, call: FuncCall, namespace: str) -> str | None:
        """What ``x.size()`` or ``array.size(x)`` tells beside the element itself."""
        member, value = call.callee.member, call.callee.object
        if namespace in _OWNERS:
            value = call.args[0] if call.args else call.kwargs.get("id")
        owner = self.type_of(value) or namespace
        kind, _, inner = owner.partition("<")
        if (kind, member) in _DRAWING_GETTER_RET:
            return {"int64_t": "int", "double": "float"}.get(
                _DRAWING_GETTER_RET[kind, member], "string")
        if kind == "linefill" and member in ("get_line1", "get_line2"):
            return "line"
        element = element_type(owner)
        if element in ("int", "float", "quotient"):
            result = pine_collection_result(kind, member, TypeSpec.primitive(element))
            if result is not None:
                if result.element is not None and element == "int":
                    return f"{result.kind}<quotient>"
                return str(result)
        result = method_result(kind, member)
        if result is None:
            # What the arithmetic of a matrix gives is a matrix, and only a
            # matrix times an array is an array.
            if kind != "matrix" or not inner or member not in MATRIX_RETURNING_METHODS:
                return None
            if member == "mult":
                right = self.type_of(matrix_right_side(call, namespace=namespace in _OWNERS))
                if right is None:
                    return None
                if right.startswith("array<"):
                    elements = {element, element_type(right)}
                    return ("array<?>" if "?" in elements
                            else "array<int>" if elements == {"int"} else "array<float>")
            return owner
        if result == TypeSpec.array(KEY):
            return f"array<{_key_type(owner) or '?'}>"
        if result in (NUMBER, MEAN):
            return _worked_out(result, element) if element in _NUMBERS else None
        # The base class reads an element's type out of the owner's.
        return str(result) if (result.element or result).kind == "primitive" else None

    # -- The choice -------------------------------------------------------

    def _leave_to_built_in(self, call: FuncCall) -> None:
        """Name the built-in function in a call that no function of the script's
        with that name takes: ``nz(close)`` beside ``nz(string s)``.

        No built-in function of a bare name takes a collection or an object, so
        a call that passes one stays the script's, with the refusal it has.
        """
        callee = call.callee
        if not isinstance(callee, Identifier):
            return
        own, built_in = self.left.get(id(call)) or (callee.name, self._namesakes.get(callee.name))
        if built_in is None:
            return
        callee.name = own  # In another run the same line can pass a text.
        plain = {None, "na", "number", "plain", "quotient", *_SCALAR_TYPES}
        given = (*call.args, *call.kwargs.values())
        if (all(self.type_of(value) in plain for value in given)
                and not any(self._takes(item, call) for item in self._named[own])):
            self.left[id(call)] = own, built_in
            callee.name = built_in

    def _takes(self, item: FuncDef | MethodDef, call: FuncCall) -> bool:
        """Whether a definition has a parameter for every argument of a call."""
        def fits(value: ASTNode, declared: str | None) -> bool:
            kind = self.type_of(value)
            # Version 5 takes a number or na for a bool as well.
            return _fits(kind, declared) or declared == "bool" and kind in {"na", *_NUMBERS}

        values, written = _bind(item, call), _signature(item)
        return values is not None and all(
            fits(value, written[index]) for index, value in values.items())

    def _meant(self, call: FuncCall) -> FuncDef | MethodDef | None:
        """The definition above a call that the call means."""
        callee, home = call.callee, self._program.body[self._here]
        dotted = isinstance(callee, MemberAccess)
        if dotted and not self._is_built_in(call):
            name, built_in = callee.member, _BUILT_IN_METHODS
            group = self._named.get(name, [])
            found = [item for item in group if isinstance(item, MethodDef)]
        elif isinstance(callee, Identifier):
            name, built_in = callee.name, BUILTIN_FUNCTIONS
            found = group = self._named.get(name, [])
        else:
            return None
        # A library shows what it exports, and a method only after a dot.
        found = [item for item in found if _library(item) == _library(home)
                 or (item.annotations or {}).get("exported")
                 and (dotted or isinstance(item, FuncDef))]
        shown = found
        if found:
            above = [item for item in found if self._homes[id(item)] < self._here]
            if not above and any(item is home for item in found):
                return home  # It calls itself.
            if above or _library(home) is None:
                found = above
        # A method takes the values of its own type alone.
        choices = [(item, values) for item in found
                   if (values := _bind(item, call)) is not None
                   and (isinstance(item, FuncDef)
                        or _fits(self.type_of(values[0]), _signature(item)[0]))]
        if name in built_in:
            # An unknown receiver could still be calling the built-in.
            choices = [(item, values) for item, values in choices
                       if isinstance(item, FuncDef) or self.type_of(values[0]) is not None]
        if not choices:
            if dotted and name in built_in:
                self._note_hiding(call, shown)
            return None
        ranked = [(self._distance(item, values), item, values) for item, values in choices]
        nearest = min(distance[:2] for distance, _, _ in ranked)
        ranked = [choice for choice in ranked if choice[0][:2] == nearest]
        # The script's own method comes before one of a library that is as close.
        ranked.sort(key=lambda choice: _library(choice[1]) != _library(home))

        def covers(one: tuple, other: tuple) -> bool:
            return all(map(_is_within, one[0][2], other[0][2]))

        # A definition is out where another one is as narrow for every argument
        # and narrower for one. Of those that are left the first is meant.
        chosen = next(choice for choice in ranked if not any(
            covers(other, choice) and not covers(choice, other) for other in ranked))
        distance, item, values = chosen
        if distance[0] and _library(home) is None:
            if (dotted and name in built_in
                    and _has_built_in_method(self.type_of(values.get(0)), name)):
                self._note_hiding(call, shown)
                return None  # The built-in method of that name.
            # The analyzer holds the arguments of a single definition against
            # what TradingView refuses. Only what no C++ takes stops here.
            self._refuse_misfit(
                call, item, values, _misfit if len(group) > 1 else _is_no_cpp_argument)
        elif not distance[0] and len(ranked) > 1:
            self._refuse_untold(call, [
                other[1:] for other in ranked if covers(chosen, other) and covers(other, chosen)])
        if len(group) == 1:
            return item
        written = _signature(item)
        for index, value in values.items():
            # It fits, although a check of single definitions can read a float there.
            if written[index] == "int" and self.type_of(value) == "quotient":
                item.annotations = {**(item.annotations or {}), "scalar_overload_fallback": True}
        return item

    def _note_hiding(self, call: FuncCall, methods: list[MethodDef]) -> None:
        """Note the methods of the script that can't take a call of the built-in
        method with their name: ``saved.get(0)`` beside
        ``method get(array<line> items, int index, int offset)``.

        The later passes go by the type of the receiver and by the name, so such
        a method would hide the built-in one from the call.
        """
        owner = self.type_of(call.callee.object)
        if not _has_built_in_method(owner, call.callee.member):
            return
        for method in methods:
            written, values = _signature(method), _bind(method, call)
            if _fits(owner, written[0]) and (values is None or any(
                    _misfit(self.type_of(value), written[index])
                    for index, value in values.items())):
                self.hiding.add(id(method))

    def _is_built_in(self, call: FuncCall) -> bool:
        """Whether a dotted call names a function of a built-in namespace."""
        owner, name = call.callee.object, self._ranks.builtin_name(call)
        if isinstance(owner, MemberAccess):
            return name is not None and (
                name in TRADE_ACCESSOR_FUNCTIONS
                or name.startswith(("chart.point.", "strategy.risk.")))
        return self.type_of(owner) is None and self._namespace(owner) is not None

    def _distance(self, item: FuncDef | MethodDef, values: dict[int, ASTNode]) -> tuple:
        """How far arguments are from parameters; the smallest is the closest.

        The arguments that do not fit by type come first, then whether one
        exceeds the qualifier of its parameter. Last comes each argument by
        itself, in the order of the call: how far its type is, how weak the
        qualifier of its parameter is, the type of that one, and whether the
        argument is the word ``na`` (``_is_within``).
        """
        written, limits = _signature(item), _limits(item)
        steps = [_step(self.type_of(value), written[index], isinstance(value, NaLiteral))
                 for index, value in values.items()]
        exceeds = self._by_rank and any(
            limits[index] is not None and self._rank(value) > limits[index]
            for index, value in values.items())
        return steps.count(None), exceeds, tuple(
            (3 if step is None else step, _SERIES if limits[index] is None else limits[index],
             written[index], isinstance(value, NaLiteral))
            for step, (index, value) in zip(steps, values.items()))

    def _refuse_misfit(
            self, call: FuncCall, item: FuncDef | MethodDef, values: dict[int, ASTNode],
            is_wrong: Callable[[str | None, str | None], bool]) -> None:
        """Name the first argument that the nearest definition does not take."""
        written = _signature(item)
        index = next((index for index, value in values.items()
                      if is_wrong(self.type_of(value), written[index])), None)
        if index is None:
            return
        actual = self.type_of(values[index])
        actual = _WHOLE_COLLECTIONS.get(actual, actual)
        self._refuse(call, *render_diagnostic("PF-E2095", {
            "function_name": _written_name(item),
            "argument_type": {"quotient": "int", "plain": "unknown"}.get(actual, actual),
            "parameter_type": written[index],
            "name": (item.annotations or {}).get(WRITTEN_PARAMETERS, item.params)[index],
        }))

    def _refuse_untold(
            self, call: FuncCall,
            tied: list[tuple[FuncDef | MethodDef, dict[int, ASTNode]]]) -> None:
        """An argument that fits different types equally well cannot tell them apart."""
        if len(tied) < 2:
            return
        if len({_parameters(item) for item, _ in tied}) < len(tied):
            return  # Duplicate declarations have their own diagnostic.
        # _bind keeps call order even when a named argument changes position.
        # Omitted parameters do not say anything about the supplied values.
        signatures, supplied = [], set()
        for item, values in tied:
            written = _signature(item)
            signatures.append(written)
            supplied.add(tuple(written[index] for index in values))
        if len(supplied) < 2:
            return
        name = _written_name(tied[0][0])
        listed = " or ".join(
            f"{name}({', '.join(kind or 'any' for kind in signature)})"
            for signature in signatures)
        self._refuse(call, *render_diagnostic("PF-E5112", {"name": name, "listed": listed}))

    def _refuse(self, call: FuncCall, message: str, hint: str | None) -> None:
        self._run.refusals.setdefault(id(call), Diagnostic(
            level=Level.ERROR, phase=Phase.ANALYZER,
            location=expr_start(call).loc or call.callee.loc, message=message, hint=hint,
        ))

    def refusals(self) -> list[Diagnostic]:
        """The refusals of the calls that the script reaches."""
        found: dict[int, Diagnostic] = {}
        for run in self.reached():
            for call, refusal in run.refusals.items():
                found.setdefault(call, refusal)
        return sorted(found.values(), key=lambda item: (item.location.line, item.location.col))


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
            # What a call passes can still show that it means the built-in one.
            statement.annotations = {
                **(statement.annotations or {}), CALLED_NAME: statement.name}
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
    name, and refused where a table has none. A definition that repeats the
    parameters of another one, or never reads its receiver, keeps the checks
    of a method.
    """
    from .analyzer.callable_history_names import AUTHORED_LOCAL_NAMES

    authored = (program.annotations or {}).get(AUTHORED_LOCAL_NAMES, {})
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
    names = {name: allocate(f"pf_table_{authored.get(name, name)}") for name in signatures}
    for node in _nodes(program):
        if budget is not None:
            budget.check(node.loc, phase=Phase.ANALYZER)
        callee = node.callee if isinstance(node, FuncCall) else None
        if (not isinstance(callee, MemberAccess) or callee.member not in names
                or not ValueBindings.is_table(callee.object)):
            continue
        try:
            bind_method_call(signatures[callee.member], node)
        except MethodBindError as error:
            if f"table.{callee.member}" in DISPLAY_FUNCTIONS:
                continue
            raise CompileError([Diagnostic(
                level=Level.ERROR, phase=Phase.ANALYZER, location=node.loc,
                message=str(error))]) from error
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
            **authored,
            **{private: f"table.{authored.get(name, name)}" for name, private in names.items()},
        },
    }


def _spell(call: FuncCall, definition: FuncDef | MethodDef, name: str) -> None:
    """Write a call so that it names the definition it means."""
    callee = call.callee
    if isinstance(callee, MemberAccess):
        callee.member = name
    elif isinstance(definition, MethodDef) and call.args:
        # The bare name could be a function's as well: ``f(x)`` is ``x.f()``.
        receiver, *call.args = call.args
        call.callee = MemberAccess(object=receiver, member=name, loc=callee.loc)
        order = (call.annotations or {}).get("call_arg_order")
        if isinstance(order, ArgOrder):
            call.annotations["call_arg_order"] = ArgOrder(
                value for value in order if value is not receiver)
    else:
        callee.name = name


def _note_number(call: FuncCall, method: MethodDef, kind: str) -> None:
    """Keep on a number the type of the method that is called on it. In a
    function the calls of that function tell it, and the later passes can hold a
    whole number like ``math.floor(x)`` as a double."""
    receiver = _bind(method, call)[0]
    receiver.annotations = {
        **(receiver.annotations or {}), "scalar_method_receiver": TypeSpec.primitive(kind)}


def _settle_bools(call: FuncCall, definition: FuncDef | MethodDef) -> None:
    """Write false for the word na where the choice of ``definition`` makes it a
    bool, which is never missing."""
    written = _signature(definition)
    bools = {id(value) for index, value in (_bind(definition, call) or {}).items()
             if written[index] == "bool" and isinstance(value, NaLiteral)}
    if not bools:
        return
    before, count = [*call.args, *call.kwargs.values()], len(call.args)
    after = [_like(BoolLiteral(), value) if id(value) in bools else value for value in before]
    call.args, call.kwargs = after[:count], dict(zip(call.kwargs, after[count:]))
    _keep_order(call, before)


def _parameters(definition: FuncDef | MethodDef) -> object:
    """What tells a definition from another one of its name. Of a function only
    the parameters that every call must give count."""
    if not isinstance(definition, MethodDef):
        return _library(definition), required_signature(definition)
    written = _signature(definition)
    if None in written:
        return id(definition)
    return _library(definition), written, _limits(definition)


def bind_scalar_overloads(program: Program, *,
                          budget: TimeBudget | None = None) -> Program:
    """Check calls and give each definition of a repeated name a name of its own.

    A function whose own calls mean other definitions for other arguments, or
    that version 5 reads in another way for them, is written once for each of
    them. So is one whose calls give a parameter without a type arrays,
    matrices or maps of two types, or a table and something else, or that makes
    texts of the members of two enums: the later passes plan what a body holds for
    a definition and not for each of its calls. A method is also written once for
    whole numbers and once for decimals. If one of the types comes only
    from a body that nobody calls, the bodies that nobody calls are left out.
    Such a body is left out as well if a call in it fits no definition.
    Functions with the same required parameters share a name, and so do methods
    with the same parameters, which leaves them the refusal they have. A method
    gives up a name that a call means as the built-in one's.
    """
    from .analyzer.callable_history_names import AUTHORED_LOCAL_NAMES

    separate_builtin_functions(program, budget)
    definitions = [item for item in program.body if isinstance(item, (FuncDef, MethodDef))]
    needs_names = (len({item.name for item in definitions}) < len(definitions)
                   or any({CALLED_NAME, BY_CALL} & (item.annotations or {}).keys()
                          for item in definitions))
    has_types = any(any(_signature(item)) for item in definitions)
    has_enums = any(isinstance(item, EnumDecl) for item in program.body)
    if not needs_names and not has_types and not (definitions and (
            has_enums or _holds_lists(program) or _holds_misfit(program, definitions))):
        return program

    meanings = _Meanings(program, budget)
    refusals = meanings.refusals() if needs_names or has_types else ()
    if refusals:
        raise CompileError(refusals)
    if unused := meanings.unused() | meanings.misfits():
        # What they call is checked by now, and they never run.
        program.body = [item for item in program.body if id(item) not in unused]
        definitions = [item for item in definitions if id(item) not in unused]
        meanings = _Meanings(program, budget)
    known = meanings.known_lists()

    def note_lists(run: _Run, body: FuncDef | MethodDef) -> None:
        if id(run) in known:
            body.annotations = {**(body.annotations or {}), KNOWN_LISTS: known[id(run)]}

    if not (needs_names or meanings.hiding
            or meanings.lists_differ() or meanings.titles_differ()):
        for run in meanings.reached()[1:]:
            note_lists(run, run.definition)
        meanings.note_numbers()
        return program
    for item in definitions:
        # From here on a call spells the name that its definition has.
        (item.annotations or {}).pop(CALLED_NAME, None)

    # The names of each definition, by the shape of its runs.
    variants = meanings.variants()
    allocate = _identity_allocator(program)
    names: dict[int, dict[int | None, str]] = {}
    private: dict[str, str] = {}
    groups: dict[tuple[str | None, str], list[FuncDef | MethodDef]] = {}
    for item in definitions:
        receiver = _signature(item)[0] if isinstance(item, MethodDef) else None
        groups.setdefault((receiver, item.name), []).append(item)
    # The definitions that share their name with another one.
    chosen = {id(item) for group in groups.values() if len(group) > 1 for item in group}
    for (_, name), group in groups.items():
        hides = any(id(item) in meanings.hiding for item in group)
        own = {} if hides else {_parameters(group[-1]): name}
        for ordinal, item in enumerate(group, 1):
            key = _parameters(item)
            if key not in own:
                own[key] = allocate(f"pf_overload_{name}_{ordinal}")
                private[own[key]] = name
            first, *others = variants[id(item)]
            names[id(item)] = {first: own[key]}
            for shape in others:
                names[id(item)][shape] = allocate(f"pf_overload_{name}_{len(group)}")
                private[names[id(item)][shape]] = name

    def spell(run: _Run, copies: dict[int, ASTNode] | None = None) -> None:
        if run.hints is not None:
            target = run.definition if copies is None else copies[id(run.definition)]
            target.annotations = {**(target.annotations or {}), "param_type_hints": list(run.hints)}
        for call, item, inner in run.calls.values():
            if item is not None:
                known = names[id(item)]
                # A run that the script doesn't reach has no name of its own.
                name = known.get(inner.shape) or next(iter(known.values()))
                written = call if copies is None else copies[id(call)]
                if id(item) in chosen and is_source_form(item):
                    _settle_bools(written, item)
                _spell(written, item, name)
                if id(call) in run.numbers:
                    _note_number(written, item, run.numbers[id(call)])
            elif id(call) in meanings.left:
                written = call if copies is None else copies[id(call)]
                written.callee.name = meanings.left[id(call)][1]

    spell(meanings.reached()[0])  # The script's own statements.
    body = []
    for statement in program.body:
        runs = [*variants.get(id(statement), {}).values()]
        for run in runs[1:]:
            copies: dict[int, ASTNode] = {}
            clone = copy.deepcopy(statement, copies)
            clone.name = names[id(statement)][run.shape]
            spell(run, copies)
            note_lists(run, clone)
            run.kinds.settle(clone, {id(copies[key]): node for key, node in run.settled.items()})
            body.append(clone)
        if runs:
            statement.name = names[id(statement)][runs[0].shape]
            spell(runs[0])
            note_lists(runs[0], statement)
            runs[0].kinds.settle(statement, runs[0].settled)
        body.append(statement)
    program.body = body
    if private:
        # A name that is kept stands for its definition in a trace as well.
        authored = (program.annotations or {}).get(AUTHORED_LOCAL_NAMES, {})
        kept = {name: authored.get(name, name) for name in private.values()}
        program.annotations = {
            **(program.annotations or {}),
            AUTHORED_LOCAL_NAMES: {
                **authored, **kept,
                **{identity: kept[name] for identity, name in private.items()},
            },
        }
    if any(map(_library, definitions)):
        drop_unmeant_definitions(program)
    return program
