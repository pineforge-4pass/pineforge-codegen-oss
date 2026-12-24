"""The rules of Pine v5 for the code of an inlined v5 library.

A library keeps its own ``//@version``: TradingView compiles it on its own,
and a v6 script can import a v5 one (``jdehorty/MLExtensions/2`` and
``jdehorty/KernelFunctions/2`` are v5). Where v5 and v6 read the same code
differently, the library's code is translated by v5's rules wherever it
stands: in a function, in a line outside the functions, in a field's default.
``V5_RULES`` enumerates every difference TradingView's migration guide to v6
lists ("Here are the changes that affect v5 scripts") and what PineForge does
with it there.

A rule is applied where what it asks is known. The parser binds what the words
alone tell (``dialects``). What the library's declarations show is lowered
when the library is linked (``lower_v5_modules``). What hangs on the arguments
of a call is marked there, and settled where a function is worked out for each
kind of them (``Kinds.inside``, ``function_overloads``). The third value of a
bool is kept once every call has its definition (``carry_missing_bools``).

The rules that TradingView's tape of a synthetic v5 script shows
(``tests/fixtures/xsym_lib_tv``) are replayed through a synthetic v5 library
holding the same code (``tests/test_e2e_library_v5.py``).
"""

from __future__ import annotations

import copy
from collections import defaultdict
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, field, replace

from . import signatures as sigs
from .ast_nodes import (
    ArgOrder, ASTNode, Assignment, BinOp, BoolLiteral, ColorLiteral, EnumDecl, ExprStmt,
    ForInStmt, ForStmt, FuncCall, FuncDef, Identifier, IfStmt, MemberAccess, MethodDef,
    NaLiteral, NumberLiteral, Program, StringLiteral, Subscript, SwitchStmt, Ternary,
    TupleAssign, TupleLiteral, TypeDecl, TypeField, UnaryOp, VarDecl, WhileStmt,
)
from .errors import (
    CompileError, Diagnostic, Level, Phase, SourceLocation, _reduce_exception,
)
from .lexer import Lexer
from .library_inline import LIBRARY_REFUSAL, is_source_form
from .library_modules import LibraryModule
from .limits import TimeBudget, child_field_names, iter_ast_nodes
from .parser import Parser
from .written_types import DRAWN_TYPES, WrittenTypes, _results, element_type


@dataclass(frozen=True)
class V5Rule:
    change: str        # the migration guide's wording
    disposition: str   # "implemented" | "refused" | "not applicable"
    how: str


# The migration guide's list, in its order (pine-script-docs
# migration-guides/to-pine-version-6, read 2026-09-28).
V5_RULES: dict[str, V5Rule] = {
    "implicit-bool-cast": V5Rule(
        "Values of the int and float types are no longer implicitly cast to bool.",
        "implemented",
        "the codegen's truthiness helper reads na and 0 as false in every "
        "bool context, which is v5's implicit cast"),
    "bool-na": V5Rule(
        "Boolean values can no longer be na, and the na(), nz(), and fixnan() "
        "functions no longer accept bool arguments.",
        "implemented",
        "a v5 bool na (a comparison with na, an na literal, a bool's history "
        "before the first bar, an if without else) reads as false wherever v5 "
        "casts it (conditions, not, and, or, ?:) and across the library "
        "boundary (TradingView's v6 caller reads it false); na(), nz(), "
        "fixnan() and str.tostring/str.format of a bool, and == / != with a "
        "bool operand, tell it from false: all that such a look reaches holds "
        "1, 0 or na. It is refused where it reaches an element of a "
        "collection, which holds two values"),
    "lazy-and-or": V5Rule(
        "The and and or operators now evaluate conditions lazily.",
        "implemented",
        "the logical operation bound by the parser evaluates both operands "
        "once, left to right, on the chart and in requests; ?: stays lazy"),
    "dynamic-requests": V5Rule(
        "All request.*() functions can now execute dynamically.",
        "implemented",
        "a request runs by v6's rules, which take every request that v5 does"),
    "const-int-division": V5Rule(
        "Division of two const int values can now return a fractional value.",
        "implemented",
        "a division of two const ints is truncated toward zero, int(a / b); "
        "a const is a literal, a const declaration or a variable never "
        "reassigned with a const value, arithmetic, ?:, int(), math.abs/"
        "max/min/round/floor/ceil and str.length of consts; a typed "
        "parameter, a reassigned variable, an input, nz(), a function's "
        "result or any series is not; an untyped parameter is what its call "
        "passes, so a function is worked out for each kind of arguments"),
    "when-parameter": V5Rule(
        "The when parameter is removed from all applicable strategy.*() functions.",
        "not applicable", "a library cannot call strategy.*()"),
    "default-margin": V5Rule(
        "The default long and short margin percentage for strategies is now 100.",
        "not applicable", "a strategy() declaration, never a library's"),
    "excess-orders": V5Rule(
        "Strategies now trim the oldest orders in their results instead of "
        "raising an error when they exceed the 9000 trade limit.",
        "not applicable", "the importing strategy's order book"),
    "exit-parameter-pairs": V5Rule(
        "The strategy.exit() command no longer ignores relative parameters "
        "... when the call also includes arguments for the related absolute "
        "parameters.",
        "not applicable", "a library cannot call strategy.exit()"),
    "literal-and-field-history": V5Rule(
        "The history-referencing operator [] can no longer reference the "
        "history of literal values or fields of user-defined types directly.",
        "implemented",
        "[] on a literal, a built-in constant or a user-defined type's field "
        "reads the history of an expression that gives the value; on a field "
        "that holds a collection it is refused, because PineForge keeps no "
        "history of an expression that gives one"),
    "repeated-parameters": V5Rule(
        "Function calls can no longer include more than one argument for the "
        "same parameter.",
        "implemented",
        "the parser keeps the first of several keyword arguments of one name"),
    "series-offset": V5Rule(
        "The offset parameter of plot() and other functions no longer accepts "
        "series values.",
        "not applicable", "plot() and its kin run at the global scope; a "
        "library's global code is never inlined"),
    "unique-type-na": V5Rule(
        "na values are no longer allowed in place of built-in constants of "
        "unique types.",
        "not applicable", "those parameters style plots and drawings, which "
        "the codegen drops"),
    "timeframe-period-multiplier": V5Rule(
        'The value of timeframe.period now always includes a multiplier '
        '(e.g., "1D" instead of "D").',
        "implemented",
        'timeframe.period reads "D", "W" and "M" for a 1D, 1W and 1M chart'),
    "negative-array-index": V5Rule(
        "Some array.*() functions now accept negative index arguments.",
        "implemented",
        "array get/set/insert/remove stop the run on a negative index "
        "(TradingView's v5 runtime error), where v6 counts from the end"),
    "mutable-const": V5Rule(
        "Some mutable variables are no longer erroneously marked as const.",
        "implemented",
        "a reassigned variable passed where a ta.*() or math.sum() length is "
        "stands for its first value, if that is a const; a reassigned "
        "variable is not const in a division (TradingView's tape: fractional)"),
    "transp-parameter": V5Rule(
        "The transp parameter is removed from all applicable functions.",
        "not applicable", "plot-style functions, global scope only"),
    "default-colors": V5Rule(
        "Some default colors and color constants have updated values.",
        "implemented",
        "color.red, color.teal and color.yellow keep their v5 values "
        "(#FF5252, #00897B, #FFEB3B); label.new's default text color is a "
        "drawing style the codegen drops"),
    "dynamic-for-boundary": V5Rule(
        "The for loop statement now evaluates its end boundary dynamically "
        "before every iteration.",
        "implemented",
        "the codegen evaluates a for loop's `to` once, before the first "
        "iteration"),
}

# Built-in namespaces whose members are constants.
_CONSTANT_NAMESPACES = frozenset({
    "color", "shape", "location", "size", "position", "text", "xloc", "yloc",
    "extend", "plot", "hline", "display", "format", "order", "currency",
    "dayofweek", "barmerge", "font", "scale", "alert", "adjustment",
    "backadjustment", "settlement_as_close", "label", "line", "strategy",
})
_LITERALS = (NumberLiteral, StringLiteral, BoolLiteral, ColorLiteral)

_INT_BUILTIN_VARS = frozenset({
    "bar_index", "last_bar_index", "time", "time_close", "timenow",
    "time_tradingday", "year", "month", "weekofyear", "dayofmonth",
    "dayofweek", "hour", "minute", "second",
})

# The built-in functions that tell a missing bool from false, and those of them
# that write it as text.
_TEXTS = frozenset({
    "string", "str.tostring", "str.format", "log.info", "log.warning", "log.error",
})
_LOOKS = _TEXTS | {"na", "nz", "fixnan"}
# The built-in functions that hand on a value they are given, or its change: the
# place and the name of the argument.
_HANDED_ON = {
    "nz": ((0, "source"), (1, "replacement")),
    "fixnan": ((0, "source"),),
    "bool": ((0, "x"),),
    "ta.change": ((0, "source"),),
    "ta.valuewhen": ((1, "source"),),
    "request.security": ((2, "expression"),),
}
_COMPARISONS = {"==": "equal", "!=": "unequal", "<": "less", "<=": "at_most",
                ">": "more", ">=": "at_least"}

# On a place of a function that its calls decide: "quotient" for a division
# that can be one of whole numbers, "length" for a length that can stand for
# its first value. On the function itself: that it has such a place, or looks
# at what can be a bool.
BY_CALL = "v5_by_call"


class _Refusal(Exception):
    __reduce__ = _reduce_exception

    def __init__(self, node: ASTNode | None, message: str) -> None:
        super().__init__(message)
        self.node = node


# -- The tree ----------------------------------------------------------------

def _is_na(node) -> bool:
    return isinstance(node, NaLiteral) or isinstance(node, Identifier) and node.name == "na"


def _has_missing_bools(node: ASTNode) -> bool:
    """Whether a bool can be missing in the version that ``node`` is written in."""
    dialect = (node.annotations or {}).get("source_dialect")
    return dialect is not None and dialect.grammar.operations.boolean == "nullable"


def _written_type(definition: FuncDef | MethodDef, index: int) -> str | None:
    """The type written for a parameter; the receiver of a method has one."""
    hints = (definition.annotations or {}).get("param_type_hints") or ()
    written = hints[index] if index < len(hints) else None
    return written or (
        definition.type_name if isinstance(definition, MethodDef) and index == 0 else None)


def _like(node: ASTNode, stands_for: ASTNode) -> ASTNode:
    """Give a new node the place and the origin of the one it stands for."""
    node.loc = stands_for.loc
    node.annotations = {
        key: value for key, value in (stands_for.annotations or {}).items()
        if key in ("lowered_from", "source_dialect")
    } or None
    return node


def _keep_order(call: FuncCall, before: list[ASTNode]) -> None:
    """Note changed arguments in the order in which the call spells them."""
    order = (call.annotations or {}).get("call_arg_order")
    if isinstance(order, ArgOrder):
        after = dict(zip(map(id, before), (*call.args, *call.kwargs.values())))
        call.annotations = {**call.annotations, "call_arg_order": ArgOrder(
            after.get(id(value), value) for value in order)}


def rewrite(value, change: Callable[[ASTNode], ASTNode]):
    """Put what ``change`` makes of every node below ``value``, and of itself,
    in its place, the inner ones first. The bare name of a called function is
    no value and stays."""
    if isinstance(value, list):
        value[:] = [rewrite(item, change) for item in value]
    elif isinstance(value, tuple):
        return tuple(rewrite(item, change) for item in value)
    elif isinstance(value, dict):
        value.update({key: rewrite(item, change) for key, item in value.items()})
    elif isinstance(value, TypeField):
        value.default = rewrite(value.default, change)
    elif isinstance(value, ASTNode):
        defaults = (value.annotations or {}).get("param_defaults")
        if defaults:
            defaults = [rewrite(item, change) for item in defaults]
            value.annotations = {**value.annotations, "param_defaults": defaults}
        arguments = ([*value.args, *value.kwargs.values()]
                     if isinstance(value, FuncCall) else [])
        for name in child_field_names(type(value)):
            part = getattr(value, name)
            if name != "callee" or not isinstance(part, Identifier):
                setattr(value, name, rewrite(part, change))
        if arguments:
            _keep_order(value, arguments)
        return change(value)
    return value


# -- What version 5 takes for a const ----------------------------------------

# A const, no const, or what a parameter without a type decides.
C, N, U = "const", "nonconst", "unknown"


def _combine(*qualifiers: str) -> str:
    return N if N in qualifiers else U if U in qualifiers else C


def _kind_of_hint(hint) -> str:
    return hint if hint in ("int", "float", "bool", "string") else "?"


def _whole_quotient(node: BinOp) -> FuncCall:
    """v5 divides two const ints as integers, truncating toward zero
    (TradingView: -7 / 2 = -3, 7 / -2 = -3); int() of v6's fractional
    quotient is that."""
    return _like(FuncCall(callee=_like(Identifier(name="int"), node), args=[node]), node)


@dataclass(frozen=True)
class Kinds:
    """The kind of a value and whether version 5 takes it for a const.

    ``of`` gives (kind, qualifier), the kind int, float, bool, string, color,
    na or ? (TradingView's tape of xc_v5_lib, ``tests/fixtures/xsym_lib_tv``).
    """

    uses: Mapping[int, tuple[int, str] | None]  # By id() of a read: what it is bound to.
    declarations: Mapping[int, ASTNode]  # By id().
    written: Collection[tuple[int, str]]  # What is assigned again.
    # What a call gives the parameters without a type.
    passed: Mapping[tuple[int, str], tuple[str, str]] = field(default_factory=dict)
    first: bool = False  # Read what is assigned again at its first value.
    # What is found for the variables.
    _known: dict = field(default_factory=dict, init=False, repr=False, compare=False)

    def of(self, expr) -> tuple[str, str]:
        if isinstance(expr, NumberLiteral):
            return ("int" if isinstance(expr.value, int) else "float"), C
        if isinstance(expr, NaLiteral):
            return "na", C
        if isinstance(expr, BoolLiteral):
            return "bool", C
        if isinstance(expr, StringLiteral):
            return "string", C
        if isinstance(expr, ColorLiteral):
            return "color", C
        if isinstance(expr, Identifier):
            return self._identifier(expr)
        if isinstance(expr, UnaryOp):
            kind, qualifier = self.of(expr.operand)
            return ("bool" if expr.op == "not" else kind), qualifier
        if isinstance(expr, BinOp):
            (left, first), (right, second) = self.of(expr.left), self.of(expr.right)
            qualifier = _combine(first, second)
            if expr.op in ("and", "or", "==", "!=", "<", ">", "<=", ">="):
                return "bool", qualifier
            if expr.op == "/":
                if left == right == "int":
                    # The script that calls the library has v6's fractions.
                    whole = qualifier == C and not is_source_form(expr)
                    return ("int" if whole else "float"), qualifier
                return ("float" if "float" in (left, right) else "?"), qualifier
            if left == right and left in ("int", "float", "string"):
                return left, qualifier
            return ("float" if {left, right} <= {"int", "float"} else "?"), qualifier
        if isinstance(expr, Ternary):
            (_, first), (left, second), (right, third) = (
                self.of(expr.condition), self.of(expr.true_val), self.of(expr.false_val))
            qualifier = _combine(first, second, third)
            if left == right:
                return left, qualifier
            return ("float" if {left, right} <= {"int", "float"} else "?"), qualifier
        if isinstance(expr, FuncCall):
            return self._call(expr)
        if isinstance(expr, Subscript):
            return self.of(expr.object)[0], N
        return "?", N

    def _identifier(self, expr: Identifier) -> tuple[str, str]:
        binding = self.uses.get(id(expr))
        if binding is None:
            if expr.name == "na":
                return "na", C
            return ("int" if expr.name in _INT_BUILTIN_VARS else "?"), N
        declaration = self.declarations.get(binding[0])
        if isinstance(declaration, (FuncDef, MethodDef)):
            hint = _written_type(declaration, declaration.params.index(binding[1]))
            # A typed parameter is simple or series even for a literal.
            # In tests/fixtures/xsym_lib_tv/xc_v5_lib.pine, typedDiv(5, 5, 5)
            # gives 2.5 for each division by 2. An untyped parameter takes
            # its argument's qualifier. As recorded on TradingView, dividing
            # it by 2 gives 2 for the literal 5 and 0.5 for bar_index on bar 1.
            return (_kind_of_hint(hint), N) if hint else self.passed.get(binding, ("?", U))
        if not isinstance(declaration, VarDecl):
            return "?", N
        if binding in self.written and not self.first:
            return _kind_of_hint(declaration.type_hint), N
        if binding not in self._known:
            kind, qualifier = self.of(declaration.value)
            hint = declaration.type_hint
            self._known[binding] = (_kind_of_hint(hint) if hint else kind), qualifier
        return self._known[binding]

    def _call(self, call: FuncCall) -> tuple[str, str]:
        callee = call.callee
        values = [self.of(value) for value in (*call.args, *call.kwargs.values())]
        qualifier = _combine(*(found for _, found in values))
        if isinstance(callee, Identifier):
            if callee.name in ("int", "float", "bool", "string"):
                return callee.name, qualifier
            if callee.name == "na":
                return "bool", qualifier
            # TradingView: nz(7) / 2 divides as 3.5.
            return (values[0][0] if callee.name == "nz" and values else "?"), N
        namespace = self.namespace(callee.object) if isinstance(callee, MemberAccess) else None
        if namespace == "math":
            if callee.member == "abs" and values:
                return values[0][0], qualifier
            if callee.member in ("max", "min"):
                whole = {kind for kind, _ in values} == {"int"}
                return ("int" if whole else "float"), qualifier
            whole = callee.member in ("round", "floor", "ceil") and len(values) == 1
            return ("int" if whole else "float"), qualifier
        if namespace == "str" and callee.member == "length":
            return "int", qualifier
        return "?", N

    def namespace(self, node) -> str | None:
        """The name of a qualifier that is no value of the library."""
        if isinstance(node, Identifier) and self.uses.get(id(node)) is None:
            return node.name
        return None

    def builtin_name(self, call: FuncCall) -> str | None:
        """The name of the built-in function a call spells, None for a method's."""
        callee = call.callee
        if isinstance(callee, Identifier):
            return callee.name
        namespace = self.namespace(callee.object) if isinstance(callee, MemberAccess) else None
        return namespace and f"{namespace}.{callee.member}"

    def looked_at(self, node: ASTNode) -> list[ASTNode]:
        """The values of which ``node``, in version 5's code, tells a missing
        one from every other: na(b), b == false, str.tostring(b)."""
        if _has_missing_bools(node):
            if isinstance(node, BinOp) and node.op in ("==", "!="):
                return [node.left, node.right]
            if isinstance(node, FuncCall) and self.builtin_name(node) in _LOOKS:
                return [*node.args, *node.kwargs.values()]
        return []

    def inside(self, definition: FuncDef | MethodDef,
               values: Mapping[int, ASTNode | None]) -> Kinds:
        """What is known in a function that a call from here enters with
        ``values``: a parameter without a type is a const where the call
        passes one."""
        return replace(self, passed={
            (id(definition), name): self.of(values[index])
            for index, name in enumerate(definition.params)
            if values.get(index) is not None and _written_type(definition, index) is None
        })

    def takes(self, node: ASTNode) -> bool:
        """Whether a place that was left to the calls holds consts here."""
        place = (node.annotations or {}).get(BY_CALL)
        if place == "quotient":
            return self.of(node.left) == self.of(node.right) == ("int", C)
        return place == "length" and replace(self, first=True).of(node)[1] == C

    def settle(self, root: ASTNode, places: Mapping[int, ASTNode]) -> None:
        """Write version 5's reading of the places below ``root`` that hold
        consts here: by id() of a place the node that was marked, which is
        the place itself or what it is a copy of."""
        lengths = {key: self.at_first(node) for key, node in places.items()
                   if node.annotations[BY_CALL] == "length"}
        if places:
            rewrite(root, lambda node: lengths.get(id(node)) or (
                _whole_quotient(node) if id(node) in places else node))

    def at_first(self, value: ASTNode) -> ASTNode:
        """A copy of ``value`` with the first value of all that is assigned again."""
        copies: dict[int, ASTNode] = {}
        copied = copy.deepcopy(value, copies)
        first, quotients = {}, set()
        for node, _ in iter_ast_nodes(value):
            binding = self.uses.get(id(node)) if isinstance(node, Identifier) else None
            if binding in self.written:
                first[id(copies[id(node)])] = self.at_first(self.declarations[binding[0]].value)
            elif isinstance(node, BinOp) and node.op == "/" and self.takes(node):
                quotients.add(id(copies[id(node)]))
        return rewrite(copied, lambda node: first.get(id(node)) or (
            _whole_quotient(node) if id(node) in quotients else node))


# -- What the library's declarations show ------------------------------------

class _Module:
    """What the reachable definitions of one v5 library declare."""

    def __init__(self, lib: LibraryModule, definitions: list, names: dict[str, str],
                 linked: list[ASTNode]) -> None:
        from .analyzer.value_bindings import ValueBindings

        self.lib = lib
        # Only reachable definitions have been linked. The linker can give
        # sibling locals the same spelling, so use the analyzer's binding keys.
        program = replace(lib.program, body=definitions)
        bindings = ValueBindings(program, lib.path)
        bindings.resolve()
        # Global assignments are not inlined. Their targets still have the
        # original spelling used by the module's declaration inventory.
        written = bindings.written_declarations
        assigned = {stmt.target.name for stmt in lib.program.body
                    if isinstance(stmt, Assignment) and isinstance(stmt.target, Identifier)}
        written.update((id(lib.globals[name]), names.get(name, name))
                       for name in assigned & lib.globals.keys())
        self.kinds = Kinds(bindings.declaration_bindings,
                           {id(node): node for node, _ in iter_ast_nodes(program)}, written)
        # A type can come from a library that this one imports.
        self.types = WrittenTypes(replace(lib.program, body=linked),
                                  lambda read: self.kinds.uses.get(id(read)))
        self.objects = DRAWN_TYPES | {"chart.point"} | {
            node.name for node in linked if isinstance(node, TypeDecl)}
        self.constants = _CONSTANT_NAMESPACES - {"strategy"} | {"math"} | {
            node.name for node in linked if isinstance(node, EnumDecl)}


def _length_parameters(namespace: str | None, member: str) -> set[int | str]:
    """The positions and the names of the lengths of an indicator."""
    if (namespace, member) == ("math", "sum"):
        return {1, "length"}
    function = sigs.TA_FUNCTIONS.get(member) if namespace == "ta" else None
    return {
        key for signature in (function.signatures if function is not None else ())
        for index, parameter in enumerate(signature.params)
        if parameter.pine_type == sigs.I for key in (index, parameter.name)
    }


class _Lowering:
    """The v5 lowering of one inlined definition."""

    def __init__(self, module: _Module, definition: ASTNode) -> None:
        self._module, self._definition = module, definition
        self._kinds = module.kinds
        self._takes_any = isinstance(definition, (FuncDef, MethodDef)) and any(
            _written_type(definition, index) is None for index in range(len(definition.params)))

    def lower(self) -> None:
        rewrite(self._definition, self._change)

    def _change(self, node: ASTNode) -> ASTNode:
        # The source module stays on translated syntax, even when copied into a caller.
        lib = self._module.lib
        node.annotations = dict(node.annotations or {}, lowered_from=lib.path,
                                source_dialect=lib.program.dialect)
        if self._takes_any and self._kinds.looked_at(node):
            self._ask_calls()
        if isinstance(node, Subscript):
            return self._history(node)
        if isinstance(node, BinOp) and node.op == "/":
            return self._division(node)
        if isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess):
            self._keep_first_lengths(node)
        return node

    def _ask_calls(self) -> None:
        self._definition.annotations = {**(self._definition.annotations or {}), BY_CALL: True}

    def _leave_to_calls(self, node: ASTNode, place: str) -> None:
        node.annotations = {**(node.annotations or {}), BY_CALL: place}
        self._ask_calls()

    def _division(self, node: BinOp) -> ASTNode:
        (left, first), (right, second) = self._kinds.of(node.left), self._kinds.of(node.right)
        qualifier = _combine(first, second)
        if left == right == "int" and qualifier == C:
            return _whole_quotient(node)
        if qualifier == U and not {left, right} & {"float", "na"}:
            self._leave_to_calls(node, "quotient")
        return node

    def _history(self, node: Subscript) -> ASTNode:
        """v6 keeps the history of an expression, so what has none of its own
        there is read through one: ``(true ? 6 : 6)[1]``."""
        value = node.object
        if _is_na(value):
            return value
        if isinstance(value, MemberAccess):
            held = self._module.types.type_of(value)
            namespace = self._kinds.namespace(value.object)
            if namespace is not None:
                if namespace not in self._module.constants or held is not None:
                    return node  # A variable, such as label.all.
            elif element_type(held) is not None:
                raise _Refusal(node, "[] on a field that holds a collection reads its "
                                     "history, which v5 allows and PineForge does not keep")
            elif held in self._module.objects:
                return node
        elif not isinstance(value, _LITERALS):
            return node
        node.object = _like(Ternary(
            condition=_like(BoolLiteral(value=True), value), true_val=value,
            false_val=copy.deepcopy(value)), value)
        return node

    def _keep_first_lengths(self, call: FuncCall) -> None:
        """v5 marks a variable const by its first value and runs an indicator
        at that one, whatever is assigned later."""
        lengths = _length_parameters(
            self._kinds.namespace(call.callee.object), call.callee.member)
        first = {}
        for key, value in (*enumerate(call.args), *call.kwargs.items()):
            if key not in lengths or not any(
                    isinstance(node, Identifier)
                    and self._kinds.uses.get(id(node)) in self._kinds.written
                    for node, _ in iter_ast_nodes(value)):
                continue
            qualifier = replace(self._kinds, first=True).of(value)[1]
            if qualifier == C:
                first[id(value)] = self._kinds.at_first(value)
            elif qualifier == U:
                self._leave_to_calls(value, "length")
        if first:
            before = [*call.args, *call.kwargs.values()]
            call.args = [first.get(id(value), value) for value in call.args]
            call.kwargs = {name: first.get(id(value), value)
                           for name, value in call.kwargs.items()}
            _keep_order(call, before)


def lower_v5_modules(modules: list[tuple[LibraryModule, list, dict[str, str]]],
                     filename: str, *, defer_refusals: bool = False) -> None:
    """Lower the reachable definitions of every v5 module in ``modules``
    (library, its inlined definitions in source order, its top-level renames)
    with v5's rules, refusing by the library's name what PineForge does not
    implement. ``defer_refusals`` leaves a refusal on its definition, for as
    long as it isn't known whether a call means that one."""
    linked = [node for _, definitions, _ in modules for node in definitions]
    for lib, definitions, names in modules:
        if is_source_form(lib.program):
            continue
        module = _Module(lib, definitions, names, linked)
        for node in definitions:
            if LIBRARY_REFUSAL in (node.annotations or {}):
                continue
            try:
                _Lowering(module, node).lower()
            except _Refusal as exc:
                loc = getattr(exc.node, "loc", None) or SourceLocation(
                    file=lib.path, line=1, col=1, end_col=1)
                refusal = Diagnostic(
                    level=Level.ERROR, phase=Phase.PARSER, location=loc,
                    message=f"library '{lib.path}' is //@version=5: {exc}",
                )
                if not defer_refusals:
                    raise CompileError([refusal]) from None
                node.annotations = {**(node.annotations or {}), LIBRARY_REFUSAL: refusal}


# -- The third value of a bool -----------------------------------------------

def _blocks(value) -> Iterator[list[ASTNode]]:
    """Every block whose last line gives ``value``."""
    if isinstance(value, IfStmt):
        found = [value.body, value.else_body]
    elif isinstance(value, SwitchStmt):
        found = [*(body for _, body in value.cases), value.default_body]
    elif isinstance(value, (ForStmt, ForInStmt, WhileStmt)):
        found = [value.body]
    else:
        found = [value] if isinstance(value, list) else []
    for block in filter(None, found):
        yield block
        yield from _blocks(block[-1])


class _MissingBools:
    """The third value of version 5's bools, kept where its code asks for it.

    A look at a bool tells a missing one from false. Every variable, parameter,
    function's result, item of a tuple and field of a type that it reaches
    holds 1, 0 or na, and any other read of one asks whether it is 1. An
    element of a collection holds two values: a look that reaches one stays as
    it is, and the emitter refuses it.

    A place is the declaration, the function or the type by id(), and the name
    in it: None for a function's result, a number for an item of its tuple.
    """

    def __init__(self, program: Program, budget: TimeBudget | None) -> None:
        from .function_overloads import (
            _NUMBERS, _bind, _identity_allocator, _Meanings, _nodes,
        )

        self._program, self._budget, self._numbers = program, budget, _NUMBERS
        self._allocate = _identity_allocator(program)
        self._nodes = {id(node): node for node in _nodes(program)}
        runs = _Meanings(program, budget).runs()
        self._kinds = runs[0].kinds
        # By id(): the types of a value in the runs, the definition a call means.
        self._types: dict[object, set[str | None]] = defaultdict(set)
        self._means: dict[int, FuncDef | MethodDef] = {}
        # By name: the types of objects, and the methods and the fields that are
        # named on a value of unknown type.
        self._objects = {node.name: node for node in program.body if isinstance(node, TypeDecl)}
        self._untold_methods: set[str | None] = set()
        self._untold_fields: set[str] = set()
        for run in runs:
            for key, kind in run.known.items():
                self._types[key].add(kind)
            for call, definition, _ in run.calls.values():
                if definition is not None:
                    self._means[id(call)] = definition
                elif self._kinds.builtin_name(call) is None:
                    self._untold_methods.add(getattr(call.callee, "member", None))
        # The values that a place is given, and what takes a function's tuple.
        self._given: dict[tuple | None, list[ASTNode]] = defaultdict(list)
        self._takers: dict[int, list[ASTNode]] = defaultdict(list)
        # By id(): what isn't read, the declaration or the target that a line
        # writes and the name of what is called.
        called = {id(node.callee) for node in self._nodes.values() if isinstance(node, FuncCall)}
        self._targets, owners = {*called}, {None, *self._objects}
        for call, definition in self._means.items():
            for index, value in (_bind(definition, self._nodes[call]) or {}).items():
                self._given[id(definition), definition.params[index]].append(value)
        for node in self._nodes.values():
            if isinstance(node, (VarDecl, Assignment)):
                target = node.target if isinstance(node, Assignment) else node
                self._targets.add(id(target))
                self._given[self._place(target)].append(node.value)
            elif isinstance(node, (TupleAssign, FuncDef, MethodDef)):
                defaults = (node.annotations or {}).get("param_defaults") or ()
                for name, default in zip(getattr(node, "params", ()), defaults):
                    if default is not None:
                        self._given[id(node), name].append(default)
                for definition in self._sources(
                        node.value if isinstance(node, TupleAssign) else node.body):
                    self._takers[id(definition)].append(node)
            elif isinstance(node, TypeDecl):
                for item in node.fields:
                    if item.default is not None:
                        self._given[id(node), item.name].append(item.default)
            elif isinstance(node, FuncCall):
                made, _, member = (self._kinds.builtin_name(node) or "").rpartition(".")
                declared = self._objects.get(made) if member == "new" else None
                if declared is not None:
                    names = [item.name for item in declared.fields]
                    for name, value in (*zip(names, node.args), *node.kwargs.items()):
                        self._given[id(declared), name].append(value)
            elif (isinstance(node, MemberAccess) and id(node) not in called
                    and self._place(node) is None and self._kinds_of(node.object) & owners
                    and self._kinds.namespace(node.object) is None):
                self._untold_fields.add(node.member)
        # The places that hold 1, 0 or na, in the order in which they are found.
        self._places: dict[tuple, None] = {}
        # By id(): the values that hold one of these three, those that are used
        # as they are, those that are written as text, and what makes one of
        # the three of a bool or a number.
        self._held: set[int] = set()
        self._wanted: set[int] = set()
        self._texts: set[int] = set()
        self._make: dict[int, Callable[[ASTNode], ASTNode]] = {}
        self._helpers: dict[str, FuncDef] = {}  # The functions that do it.

    def apply(self) -> None:
        looks = []
        for node in self._nodes.values():
            values = self._kinds.looked_at(node)
            if any(map(self._is_asked, values)):
                looks.append((node, values))
        if not looks:
            return
        for node, values in looks:
            if self._budget is not None:
                self._budget.check(node.loc, phase=Phase.ANALYZER)
            self._look(node, values)
        for node in self._nodes.values():
            if self._reads_three(node) and id(node) not in self._targets:
                self._held.add(id(node))
                if isinstance(node, Subscript):
                    self._wanted.add(id(node.object))
        self._write_types()
        self._end_in_reads()
        rewrite(self._program, self._change)
        body = self._program.body
        first = next(index for index, line in enumerate(body) if not is_source_form(line))
        body[first:first] = self._helpers.values()

    # -- What a look reaches ----------------------------------------------

    def _kinds_of(self, *nodes: ASTNode) -> set[str | None]:
        """The types that values have in the runs of the function around them."""
        return set().union(*(self._types.get(id(node), {None}) for node in nodes))

    def _is_asked(self, value: ASTNode) -> bool:
        """Whether a look at ``value`` is one at a bool that can be missing: a
        built-in flag never is."""
        return self._kinds_of(value) == {"bool"} and (
            not isinstance(value, MemberAccess) or self._place(value) is not None)

    def _place(self, node: ASTNode) -> tuple | None:
        """The place that ``node`` reads or writes."""
        if id(node) in self._means:
            return id(self._means[id(node)]), None
        if isinstance(node, VarDecl):
            return id(node), node.name
        if isinstance(node, MemberAccess):
            owner, *others = self._kinds_of(node.object)
            declared = None if others else self._objects.get(owner)
            known = declared is not None and any(
                item.name == node.member for item in declared.fields)
            return (id(declared), node.member) if known else None
        return self._kinds.uses.get(id(node))

    def _reads_three(self, node: ASTNode) -> bool:
        if isinstance(node, Subscript):
            return self._reads_three(node.object)
        return self._place(node) in self._places

    def _handed_on(self, node: FuncCall | TupleAssign) -> list[ASTNode]:
        """The arguments that a built-in function makes its result of. The last
        line of a block that declares a tuple gives the one it is given."""
        if isinstance(node, TupleAssign):
            return [node.value]
        found = [node.kwargs.get(name, *node.args[index:index + 1])
                 for index, name in _HANDED_ON.get(self._kinds.builtin_name(node), ())]
        return [value for value in found if value is not None]

    def _sources(self, value) -> Iterator[FuncDef | MethodDef]:
        """The script's functions whose result ``value`` can be."""
        for node in _results(value):
            if id(node) in self._means:
                yield self._means[id(node)]
            elif isinstance(node, (FuncCall, TupleAssign)):
                for handed in self._handed_on(node):
                    yield from self._sources(handed)

    def _items(self, value, index: int) -> list | None:
        """The values and places that one item of a tuple can come from."""
        found = []
        for node in _results(value):
            handed = (self._handed_on(node)
                      if isinstance(node, (FuncCall, TupleAssign)) else [])
            if id(node) in self._means:
                found.append((id(self._means[id(node)]), index))
            elif isinstance(node, TupleLiteral):
                found += node.elements[index:index + 1]
            elif len(handed) == 1 and (inner := self._items(handed[0], index)) is not None:
                found += inner
            else:
                return None
        return found

    def _stored(self, place: tuple) -> list | None:
        """The values and places that share what ``place`` holds, None if they
        are not all known."""
        node, name = self._nodes[place[0]], place[1]
        if isinstance(node, VarDecl):
            return self._given[place]
        if isinstance(node, TypeDecl):
            return None if name in self._untold_fields else self._given[place]
        if isinstance(node, TupleAssign):
            items = self._items(node.value, node.names.index(name))
            return None if items is None else items + self._given[place]
        if (not isinstance(node, (FuncDef, MethodDef))
                or isinstance(node, MethodDef) and node.name in self._untold_methods):
            return None
        if name is None:
            return [*_results(node.body)]
        if isinstance(name, str):
            return self._given[place]
        items = self._items(node.body, name)
        if items is None:
            return None
        for taker in self._takers[id(node)]:
            if isinstance(taker, TupleAssign):
                items += [(id(taker), taken) for taken in taker.names[name:name + 1]
                          if taken != "_"]
            else:
                items.append((id(taker), name))
        return items

    def _form(self, node: ASTNode) -> tuple[list, Callable[[ASTNode], ASTNode] | None] | None:
        """What has to hold 1, 0 or na for ``node`` to hold them, and what makes
        one of them of it. None if ``node`` can't, or its type isn't known."""
        if isinstance(node, (Ternary, IfStmt, SwitchStmt, ForStmt, ForInStmt, WhileStmt)):
            return [*_results(node)], None
        missing, kinds, place = (
            _has_missing_bools(node), self._kinds_of(node), self._place(node))
        if id(node) in self._targets:
            # The last line of a block gives the variable that it writes.
            return ([place], None) if kinds == {"bool"} and place is not None else None
        if _is_na(node):
            return ([], None) if missing else None
        if missing and kinds <= self._numbers:
            return [], self._cast
        if kinds != {"bool"}:
            return None
        if not missing:
            return [], self._told
        if place is not None:
            return [place], None
        if isinstance(node, Subscript):
            return [node.object], None
        if isinstance(node, BinOp) and node.op in _COMPARISONS:
            sides = [node.left, node.right]
            kinds = self._kinds_of(*sides) - {"na"}
            if node.op not in ("==", "!=") or kinds <= self._numbers:
                return [], self._compare
            if kinds <= self._numbers | {"bool"}:
                return sides, self._compare
            return None if kinds & {None, "plain"} else ([], self._told)
        if isinstance(node, MemberAccess) and self._kinds.namespace(node.object) is None:
            return None
        if isinstance(node, FuncCall):
            handed = self._handed_on(node)
            if handed:
                # The change of two such numbers is 1, 0, -1 or na.
                return handed, {"bool": self._argument, "ta.change": self._cast}.get(
                    self._kinds.builtin_name(node))
            member = getattr(node.callee, "member", None)
            if any(sigs.method_result(kind, member) == sigs.ELEMENT
                   for kind in sigs.COLLECTION_RESULTS):
                return None
        return [], self._told

    def _reach(self, values: list) -> bool:
        """Have ``values`` and all that they come from hold 1, 0 or na. If one
        of these can't, all stay as they are."""
        pending, places, wanted, make = [*values], {}, set(), {}
        while pending:
            item = pending.pop()
            if isinstance(item, tuple):
                if item in places or item in self._places:
                    continue
                places[item] = None
                found = self._stored(item)
            elif id(item) in wanted:
                continue
            else:
                wanted.add(id(item))
                found, makes = self._form(item) or (None, None)
                if makes is not None:
                    make[id(item)] = makes
            if found is None:
                return False
            pending += found
        self._places.update(places)
        self._wanted |= wanted
        self._make.update(make)
        return True

    def _look(self, node: ASTNode, values: list[ASTNode]) -> None:
        name = self._kinds.builtin_name(node) if isinstance(node, FuncCall) else None
        if name in _TEXTS:
            self._texts.update(id(value) for value in values
                               if self._is_asked(value) and self._reach([value]))
        elif self._reach(values):
            if name is None:
                self._make[id(node)] = self._compare
            if name != "na":
                self._held.add(id(node))

    # -- What is written --------------------------------------------------

    def _end_in_reads(self) -> None:
        """A block gives the variable that its last line writes. Where that is a
        place and a bool is asked for, have the block read it as one."""
        for node in self._nodes.values():
            for block in _blocks(node.body if isinstance(node, (FuncDef, MethodDef))
                                 else getattr(node, "value", None)):
                line = block[-1]
                target = line.target if isinstance(line, Assignment) else line
                if (id(target) not in self._targets or id(target) in self._wanted
                        or self._place(target) not in self._places):
                    continue
                name = getattr(target, "name", None)
                if name is None:
                    # The object of a field is worked out once: read the value.
                    name = self._allocate("pf_v5_value")
                    value = VarDecl(name=name, value=line.value, type_hint="float")
                    block.insert(-1, _like(value, line))
                    line.value = _like(Identifier(name=name), line)
                read = _like(Identifier(name=name), line)
                block.append(_like(ExprStmt(expr=self._is_one(read)), line))

    def _write_types(self) -> None:
        """Declare the places as the numbers that they hold."""
        from .function_overloads import _spell

        for declared, name in self._places:
            node = self._nodes[declared]
            if isinstance(node, VarDecl):
                node.type_hint = node.type_hint and "float"
            elif isinstance(node, TypeDecl):
                for item in node.fields:
                    item.type_name = "float" if item.name == name else item.type_name
            elif isinstance(node, (FuncDef, MethodDef)) and isinstance(name, str):
                index, hints = node.params.index(name), [*node.annotations["param_type_hints"]]
                hints[index] = hints[index] and "float"
                node.annotations = {**node.annotations, "param_type_hints": hints}
                if isinstance(node, MethodDef) and index == 0:
                    # A method of that name can stand on a float already.
                    node.type_name = "float"
                    node.name = self._allocate(f"pf_v5_{node.name}")
                    for call, definition in self._means.items():
                        if definition is node:
                            _spell(self._nodes[call], node, node.name)

    def _change(self, node: ASTNode) -> ASTNode:
        key = id(node)
        made = self._make[key](node) if key in self._make else node
        if key in self._texts:
            return self._called(
                node, "text", '(float a) => na(a) ? "NaN" : a == 1.0 ? "true" : "false"', made)
        return self._is_one(made) if key in self._held and key not in self._wanted else made

    def _number(self, at: ASTNode, value: bool) -> NumberLiteral:
        return _like(NumberLiteral(value=float(value)), at)

    def _is_one(self, node: ASTNode) -> BinOp:
        return _like(BinOp(left=node, op="==", right=self._number(node, True)), node)

    def _told(self, node: ASTNode) -> ASTNode:
        """A bool that is never missing."""
        if isinstance(node, BoolLiteral):
            return self._number(node, node.value)
        return _like(Ternary(
            condition=self._is_one(node) if id(node) in self._held else node,
            true_val=self._number(node, True), false_val=self._number(node, False)), node)

    def _cast(self, node: ASTNode) -> ASTNode:
        """A number where a bool is asked for."""
        return self._called(
            node, "truth", "(float a) => na(a) ? na : bool(a) ? 1.0 : 0.0", node)

    def _compare(self, node: BinOp) -> ASTNode:
        """A comparison, missing where one of its sides is."""
        return self._called(
            node, _COMPARISONS[node.op],
            f"(float a, float b) => na(a) or na(b) ? na : a {node.op} b ? 1.0 : 0.0",
            node.left, node.right)

    def _argument(self, call: FuncCall) -> ASTNode:
        return [*call.args, *call.kwargs.values()][0]

    def _called(self, at: ASTNode, name: str, function: str, *values: ASTNode) -> FuncCall:
        """A call of ``function``, which the script gets once."""
        if name not in self._helpers:
            text = f"//@version=6\n{self._allocate('pf_v5_' + name)}{function}\n"
            [self._helpers[name]] = Parser(Lexer(text).tokenize()).parse().body
            for node, _ in iter_ast_nodes(self._helpers[name]):
                node.loc = at.loc
        callee = _like(Identifier(name=self._helpers[name].name), at)
        return _like(FuncCall(callee=callee, args=[*values]), at)


def carry_missing_bools(program: Program, budget: TimeBudget | None = None) -> None:
    """Keep the third value of version 5's bools where its code asks for it.

    Every call has to name the definition it means by now, because a function
    is changed for all its calls."""
    from .function_overloads import _nodes

    kinds = Kinds({}, {}, ())
    if any(kinds.looked_at(node) for line in program.body if not is_source_form(line)
           for node in _nodes(line)):
        _MissingBools(program, budget).apply()
