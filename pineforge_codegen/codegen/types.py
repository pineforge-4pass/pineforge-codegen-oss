"""Type inference + collection-type lowering for the codegen.

The historic ``codegen.py`` had ~15 methods scattered across the file
that all answered one question: "given this Pine expression / hint /
declaration, what C++ type should we emit?" This mixin collects them
in one place. ``CodeGen`` mixes ``TypeInferer`` in alongside
``NamingHelper`` and the future visitor mixins.

Mixin contract — host class must provide the following attributes:

- ``self.ctx`` (``AnalyzerContext``): symbol table source.
- ``self._udt_defs`` (``dict``): UDT name -> field info.
- ``self._udt_var_types`` (``dict[str, str]``): variable name -> UDT name.
- ``self._udt_field_type_specs`` (``dict[str, dict[str, TypeSpec]]``).
- ``self._collection_types`` (``dict[str, TypeSpec]``).
- ``self._matrix_specs`` (``dict[str, TypeSpec]``).
- ``self._known_vars`` (``dict[str, Any]``): compile-time-known values.
- ``self._enum_defs`` (``dict[str, list[str]]``).
- ``self._current_func_param_types`` (``dict[str, str]``).
- ``self._func_info_map`` (``dict[str, FuncInfo]``).

And the following methods (expected to come from sibling mixins):

- ``self._resolve_callee`` (``NamingHelper``).
- ``self._codegen_error`` (``CodeGen.base``).
- ``self._get_ta_site`` / ``self._ta_name_from_site`` (TA helper, currently
  on ``CodeGen.base`` — will move into a ``TaSiteHelper`` mixin in a
  later refactor step).

The mixin avoids importing from ``base.py`` to stay free of cycles; all
tables it needs come from ``codegen/tables.py``.
"""

from __future__ import annotations

import contextlib
import re
from contextvars import ContextVar
from dataclasses import replace
from functools import partial
from typing import NamedTuple

from . import graph_journal
from .map_keys import KEY_ARGUMENT, codec, encoded_key_type

from ..ast_nodes import (
    LOOP_VALUE_ANNOTATION,
    ASTNode, Assignment, BinOp, BoolLiteral, ColorLiteral, ExprStmt,
    ForInStmt, ForStmt, FuncCall, FuncDef,
    Identifier, IfStmt,
    MemberAccess, MethodDef, NaLiteral, NumberLiteral, StringLiteral, SwitchStmt,
    Subscript, Ternary, TupleAssign, TupleLiteral, UnaryOp, VarDecl, WhileStmt,
)
from ..analyzer.value_bindings import ValueBindings
from ..collection_history import has_history_concat, history_annotation
from ..cpp_names import cpp_identifier_fragment
from ..diagnostic_codes import render_diagnostic
from ..errors import CodegenInvariantError, CompileError, Phase
from ..external_requests import UNPINNED_ANNOTATION
from ..binding_memo import BindingMemo
from ..intrinsic_binding import deciding_arguments
from ..limits import iter_ast_nodes
from ..builtin_constants import (
    BUILTIN_ENUM_STORAGE, CONSTANT_GROUPS, BuiltinConstant, constant_value, is_builtin_enum,
)
from ..loop_types import (
    FLOAT_REASSIGNMENT, Continuation, CountedLoop, LoopTypeSources, argument_value_query,
    argument_value_spec, counted_loop, for_counter_type, for_in_element_spec,
    has_float_argument_value, listed_element_spec, pine_type_query, shows_whole_numbers,
)
from ..matrix_overloads import MATRIX_ARITHMETIC, is_number_type, matrix_result_spec
from ..pine_spelling import expr_start, member_path
from ..reference_casts import na_reference_cast_kind
from ..security_contexts import OBJECT_PARTS_ANNOTATION, requested_whole
from ..session_reads import builtin_variable, is_builtin_history
from ..symbols import (
    SCALAR_TYPE_NAMES,
    PineType,
    TypeSpec,
    method_receiver_type_name,
    public_type_name,
    unify_type_specs,
)
from ..unread_results import _can_lack_value, _last_values, result_is_unread
from .drawing import DRAWING_X_GETTERS
from .helpers import (
    NA_PRESERVING_INT_TYPES,
    evaluate_args_once,
    int64_array,
    na_preserving_int_cast,
    number_array,
    operator_cpp_type,
    pine_truth_cast,
    requested_string_global,
    ternary_cpp_type,
    whole_operation,
)
from .. import signatures as sigs
from ..array_binding import (
    ARRAY_SCALAR_CTORS, ARRAY_TYPED_RESULTS, NOT_NUMBERS, array_from_element_type,
    array_result_spec, bind_array_constructor_arguments, element_in_every_call,
)
from .memory_sites import note_list, note_list_method
from .read_conditions import ReadConditions
from .value_types import ENUM_ELEMENT, VALUE_TYPES
from .tables import (
    ARRAY_ARGS_READ_REPEATEDLY,
    ARRAY_DRAWING_NEW_CTORS,
    ARRAY_INDEX_METHODS,
    ARRAY_METHODS,
    ARRAY_NEW_CTORS,
    MATRIX_METHODS,
    BAR_BUILTINS,
    BAR_FIELDS,
    CHART_POINT_FIELDS,
    COLOR_CONST_MAP,
    DRAWING_ARENA,
    DRAWING_ARRAY_SEARCHES,
    DRAWING_NS,
    DRAWING_TYPE_TO_CPP,
    ELEMENT_READS,
    ELEMENT_WRITES,
    FLOAT_ARRAY_SEARCHES,
    POINT_ARRAY_SEARCHES,
    POINT_VALUE_ARRAY_SEARCHES,
    RECORD_ARRAY_SEARCHES,
    MATRIX_NUMERIC_ONLY,
    PINE_TYPE_TO_CPP,
    PLACE_METHODS,
    TA_RETURNS_BOOL,
    TA_TUPLE_FIELDS,
    _absolute_index,
    _end_relative_index,
    _matrix_functional_receiver,
    checked_array_slice,
    is_place,
    ARRAY_JOURNAL_DELTA_METHODS,
    ARRAY_JOURNAL_FULL_METHODS,
    journal_array_method,
    matrix_column,
    matrix_get_or_na,
    matrix_removed_line,
    matrix_of,
    matrix_times_array,
)


# Collection (array / map / matrix) methods that MUTATE the receiver in place.
# Used by the BUG-2 collection-lvalue-alias path to decide whether a local
# bound to an existing collection lvalue must alias (mutated) or may value-copy
# (read-only). A method missing here only costs the alias optimization; a
# non-mutating method accidentally present would alias a read-only local, which
# is still correct (reads through a reference equal reads through a copy).
COLLECTION_MUTATING_METHODS = frozenset({
    # array
    "push", "unshift", "insert", "remove", "pop", "shift", "clear",
    "set", "fill", "sort", "reverse", "concat",
    # map
    "put", "put_all",
    # matrix
    "add_row", "add_col", "remove_row", "remove_col", "reshape",
    "swap_rows", "swap_columns",
})


# The arrays that the engine itself makes. The keys and the values of a map come
# as a sequence that reads the map's store, the others as a ``std::vector``.
_ENGINE_ARRAYS = {
    ("map", "keys"): "sequence", ("map", "values"): "sequence",
    ("matrix", "row"): "vector", ("matrix", "col"): "vector",
    ("matrix", "remove_row"): "vector", ("matrix", "remove_col"): "vector",
    ("matrix", "eigenvalues"): "vector", ("ta", "pivot_point_levels"): "vector",
}
_ENGINE_ARRAY_NAMES = frozenset(name for _holder, name in _ENGINE_ARRAYS)

# The array methods that change their array, or sort a copy of it.
_NEEDS_THE_WHOLE_ARRAY = COLLECTION_MUTATING_METHODS | {
    "median", "percentile_linear_interpolation", "percentile_nearest_rank"}

# The C++ types of which one turns into the other where it is stored.
_CPP_NUMBERS = frozenset({"double", "int", "int64_t", "bool"})
_COLLECTIONS = frozenset({"array", "map", "matrix"})
# The arrays and matrices that TradingView types by the elements they are made of
# and that we keep as floats: absolute values, scores, an inverse and its like.
_TYPED_BY_ELEMENTS = frozenset(
    name for kind in ("array", "matrix") for name in sigs.COLLECTION_RESULTS[kind]
    if getattr(sigs.pine_collection_result(kind, name, sigs.ELEMENT), "kind", None) in _COLLECTIONS)


# Binary operators whose emitted C++ result is a ``bool``, never a number.
# Pine's ``and``/``or`` lower to ``&&``/``||`` and the relational operators go
# through the na-aware comparison lambda, which returns ``bool``.
_BOOL_RESULT_BINOPS = frozenset({
    "==", "!=", "<", ">", "<=", ">=", "and", "or", "&&", "||",
})


class FunctionCopy(NamedTuple):
    """One copy of a function without types: the function's name, the number of
    the copy and, for each parameter, whether it is given a number there, None
    where nobody knows."""

    name: str
    index: int | None
    numbers: tuple[bool | None, ...]


def scalar_literal_cpp_type(node):
    """C++ type of a literal, including the double used for a bare na."""
    if isinstance(node, NumberLiteral):
        return known_scalar_cpp_type(node.value)
    if isinstance(node, BoolLiteral):
        return "bool"
    if isinstance(node, ColorLiteral):
        return "int64_t"
    if isinstance(node, StringLiteral):
        return "std::string"
    if isinstance(node, NaLiteral):
        return "double"
    return None


def known_scalar_pine_type(value):
    """The primitive type of a literal substituted for a known scalar read."""
    if isinstance(value, bool):
        return PineType.BOOL
    if isinstance(value, str):
        return PineType.STRING
    if isinstance(value, int):
        return PineType.INT
    if isinstance(value, float):
        return PineType.FLOAT
    return None


def known_scalar_cpp_type(value):
    """The C++ type of a value the script states (``number_cpp``)."""
    if type(value) is int and abs(value) >= 1 << 53:
        return "double"
    return PINE_TYPE_TO_CPP.get(known_scalar_pine_type(value))


_selection_na = ContextVar("selection_na", default=None)


@contextlib.contextmanager
def selection_queries():
    """Share syntax facts between constant folding and emission of one tree."""
    token = _selection_na.set({})
    try:
        yield
    finally:
        _selection_na.reset(token)


def ternary_target_cpp_type(links, infer_type, emits_double, *, index_int_target=None):
    """Return the arm conversion the visitor emits, or None for native operands."""
    node = links[0]
    if TypeInferer._selection_contains_na(node):
        return infer_type(node)
    # Each intermediate false arm is the next link. Without na it can
    # contribute a double only through its own arms (checked below anyway) or
    # because the link itself is stored as a double to retain infinity.
    for link in links:
        if link is not node and index_int_target is not None and index_int_target(link):
            return infer_type(node)
        if emits_double(link.true_val):
            return infer_type(node)
    if emits_double(links[-1].false_val):
        return infer_type(node)
    # What the second link can be beyond its arms covers every link behind it.
    if len(links) > 1 and emits_double(links[1]):
        return infer_type(node)
    return None


def emitted_operator_is_double(node, emits_double, infer_type):
    """Follow native operand types when the operator needs no wide lowering."""
    if isinstance(node, UnaryOp):
        return node.op not in ("not", "!") and emits_double(node.operand)
    if isinstance(node, BinOp):
        if node.op in _BOOL_RESULT_BINOPS:
            return False
        if node.op in ("/", "%"):
            return True
        return emits_double(node.left) or emits_double(node.right)
    # A conditional can narrow a double arm before an enclosing operator reads it.
    return ternary_target_cpp_type((node,), infer_type, emits_double) == "double"


def intrinsic_cpp_types(namespace, name, arity):
    """The intrinsic's member type and the type of its inline expression."""
    declared = sigs.get_return_type(namespace, name, arity)
    cpp_type = PINE_TYPE_TO_CPP.get(declared, "double")
    if (namespace, name) in TypeInferer._DOUBLE_EMITTING_INT_CALLS:
        return ("int64_t" if declared == PineType.INT else cpp_type), "double"
    return cpp_type, cpp_type


NA_SCALAR_CPP = frozenset((*NA_PRESERVING_INT_TYPES, "double"))


def uses_float_comparator(left_type, right_type):
    """Choose the double comparison after the operands have been evaluated."""
    return (left_type in NA_SCALAR_CPP and right_type in NA_SCALAR_CPP
            and "double" in (left_type, right_type))


def comparison_has_double_operand(left, right, emits_double):
    """A native C++ comparison promotes the other number to double as well."""
    return emits_double(left) or emits_double(right)


class _TernaryQuery:
    """Type answers shared only by directly nested arms of one expression."""

    def __init__(self, root, owner):
        self.widths = getattr(owner, "_index_int_widths", None)
        self.stores = getattr(owner, "_index_int_stores", None)
        self.links = {}
        self.specs: dict[int, tuple[TypeSpec | None, bool]] = {}
        self.types: dict[int, str] = {}
        self.doubles: dict[tuple[int, bool], bool] = {}
        self.double_arms: dict[int, bool] = {}
        pending = [root]
        while pending:
            link = pending.pop()
            if id(link) in self.links:
                continue
            self.links[id(link)] = link
            for arm in (link.true_val, link.false_val):
                if isinstance(arm, Ternary):
                    pending.append(arm)

    def covers(self, node, owner):
        # The same syntax can be read with ordinary or call-specific widths.
        return (id(node) in self.links
                and self.widths is getattr(owner, "_index_int_widths", None)
                and self.stores is getattr(owner, "_index_int_stores", None))


class TypeInferer:
    """Type-spec / C++-type inference helpers shared across visitor mixins.

    Mixed into ``CodeGen``; not intended to be instantiated standalone."""

    # The constants the ``ta.*`` length being written reads, each with its C++
    # type (``CodeGen._lower_reset_expr_via_visitor``). No script name is one.
    _length_constants: dict[str, str] = {}

    # Whether a scan takes an array of numbers in the type of its declaration,
    # which doesn't tell how wide they are in C++ (``_collection_spec``).
    _any_width_counts = False

    _ternary_query: _TernaryQuery | None = None

    @contextlib.contextmanager
    def _ternary_scope(self, node):
        # A condition, call or other independent expression has its own
        # scope. A later rendering of this tree can have different bindings.
        previous = self._ternary_query
        if previous is None or not previous.covers(node, self):
            self._ternary_query = _TernaryQuery(node, self)
        try:
            yield self._ternary_query
        finally:
            self._ternary_query = previous

    # A type query without a script has no known global declarations.
    _known_declarations = frozenset()

    # Whether a name whose value is known counts as what its slot holds
    # (``_stands_in_a_double``).
    _known_as_stored = False

    # ------------------------------------------------------------------
    # Hint-name + spec helpers
    # ------------------------------------------------------------------

    def _template_args_from_call(self, node: FuncCall) -> list[str]:
        """Pull ``<T>`` template-style hints off a ``FuncCall`` callee.

        The parser stores ``<T>`` annotations on the ``callee`` node; this
        helper normalizes them by stripping whitespace so call-sites can
        compare strings directly."""
        callee = node.callee
        ann = getattr(callee, "annotations", None) or {}
        return [str(x).replace(" ", "") for x in (ann.get("template_args") or [])]

    def _type_spec_from_hint_name(self, name: str | None) -> TypeSpec | None:
        """Parse a Pine type-hint string (e.g. ``array<float>``) into a TypeSpec."""
        if not name:
            return None
        name = name.strip().replace(" ", "")
        if name in SCALAR_TYPE_NAMES:
            return TypeSpec.primitive(name)
        if name.startswith("array<") and name.endswith(">"):
            inner = name[len("array<"):-1]
            return TypeSpec.array(self._named_element_spec(inner))
        if name.startswith("matrix<") and name.endswith(">"):
            inner = name[len("matrix<"):-1]
            return TypeSpec.matrix(self._named_element_spec(inner))
        if name.startswith("map<") and name.endswith(">"):
            inner = name[len("map<"):-1]
            depth = 0
            split = None
            for i, ch in enumerate(inner):
                if ch == "<":
                    depth += 1
                elif ch == ">":
                    depth -= 1
                elif ch == "," and depth == 0:
                    split = i
                    break
            if split is not None:
                return TypeSpec.map(self._named_element_spec(inner[:split]),
                                    self._named_element_spec(inner[split + 1:]))
        if name in self._udt_defs:
            return TypeSpec.udt(name)
        # A drawing type such as line is built in, so it has no entry in
        # _udt_defs. Keep its name in the type so reads use the right handle.
        if name in DRAWING_TYPE_TO_CPP and name not in self._enum_defs:
            return TypeSpec.udt(name)
        return None

    def _named_element_spec(self, name: str) -> TypeSpec:
        """The type written as a collection's element. An enum is read as a
        ``udt`` of its name, one named like a type of Pine as the enum it is."""
        spec = self._type_spec_from_hint_name(name)
        if spec is not None:
            return spec
        return (TypeSpec("enum", name=name) if name in VALUE_TYPES and name in self._enum_defs
                else TypeSpec.udt(name))

    _INT64_SPECS = {
        TypeSpec.primitive("int"): TypeSpec.primitive("int64"),
        TypeSpec.array(TypeSpec.primitive("int")): TypeSpec.array(TypeSpec.primitive("int64")),
    }

    def _in_64_bits(self, spec: TypeSpec | None) -> TypeSpec | None:
        """``spec`` with 64 bits for a whole number, or for those in an array."""
        return self._INT64_SPECS.get(spec, spec)

    def _held_type_spec(self, spec: TypeSpec) -> TypeSpec | None:
        """What a collection holds: an element, or a map's value. A map and a
        matrix keep a whole number in 64 bits, as Pine does. The elements of
        an array have the width of what is stored in them
        (``array_field_width.py``)."""
        if spec.kind == "array":
            return spec.element
        return self._in_64_bits(spec.value if spec.kind == "map" else spec.element)

    def _type_spec_to_cpp(self, spec: TypeSpec | None) -> str:
        """Render a TypeSpec as the equivalent C++ declaration string."""
        if spec is None:
            return "double"
        if is_builtin_enum(spec):
            return PINE_TYPE_TO_CPP[BUILTIN_ENUM_STORAGE[spec.name]]
        if spec == TypeSpec.primitive("int64"):
            return "int64_t"
        if spec.kind in ("primitive", "udt"):
            # A type of Pine comes before a type of the script.
            value = VALUE_TYPES.get(spec.name or "float")
            if value is not None:
                return value.cpp
            return (self._udt_handle_cpp_type(spec.name)
                    if spec.kind == "udt" and spec.name in self._udt_defs
                    else ENUM_ELEMENT.cpp)
        if spec.kind == "array":
            return f"std::vector<{self._element_cpp_type(spec.element)}>"
        if spec.kind == "map":
            key = "std::string" if encoded_key_type(spec) else self._type_spec_to_cpp(spec.key)
            if (spec.value is not None and spec.value.kind == "udt"
                    and (spec.value.name in self._udt_defs
                         or spec.value.name in DRAWING_TYPE_TO_CPP)):
                self._map_object_values.add(spec.value.name)
            return f"PineMap<{key}, {self._element_cpp_type(self._held_type_spec(spec))}>"
        if spec.kind == "matrix":
            elem = self._element_cpp_type(self._held_type_spec(spec))
            if spec.element.kind == "primitive" and elem == "double":
                return "PineMatrix"
            return f"PineGenericMatrix<{elem}>"
        return "double"

    def _element_is_double(self, spec: TypeSpec | None) -> bool:
        """Whether an element of this type is a whole number that the arrays,
        the maps and the matrices of the script hold as a double
        (``_plan_index_int_reads``)."""
        return (spec is not None and spec.kind == "primitive" and spec.name in ("int", "int64")
                and self._ELEMENT in getattr(self, "_index_int_widths", ()))

    def _element_cpp_type(self, spec: TypeSpec | None) -> str:
        """The storage of an element of an array or a matrix, or of a map's value."""
        return "double" if self._element_is_double(spec) else self._type_spec_to_cpp(spec)

    def _array_element_int_cpp_type(self, target) -> str | None:
        """The type of the whole number that ``a[1] := x`` writes into the
        array ``a``, None for any other target."""
        if not isinstance(target, Subscript) or not isinstance(target.object, Identifier):
            return None
        spec = self._collection_spec_for_name(target.object.name)
        if spec is None or spec.kind != "array":
            return None
        cpp_type = self._element_cpp_type(spec.element)
        return cpp_type if cpp_type in NA_PRESERVING_INT_TYPES else None

    def _map_key_type(self, spec: TypeSpec | None) -> str | None:
        """The type in which a map takes and gives back its keys, which it
        holds as text; None for a map of strings."""
        key_type = encoded_key_type(spec)
        return "double" if key_type and self._element_is_double(spec.key) else key_type

    _UDT_NAMESPACE = "pfudt"

    def _udt_handle_cpp_type(self, type_name: str) -> str:
        """Give each Pine object its own type outside the engine namespace."""
        return f"::{self._UDT_NAMESPACE}::pf_safe_{type_name}"

    def _udt_record_cpp_type(self, type_name: str) -> str:
        """Generated backing-record type for one user-defined object type."""
        allocated = getattr(self, "_udt_record_cpp_names", {}).get(type_name)
        if allocated is not None:
            return allocated
        return f"_PFUdtRecord_{cpp_identifier_fragment(type_name)}"

    def _udt_arena_member_name(self, type_name: str) -> str:
        """Per-strategy arena member owning one user-defined object's records."""
        names = getattr(self, "_udt_arena_member_names", {})
        if type_name in names:
            return names[type_name]
        # Only the arena spelling needs the shared class member escape.
        bound = getattr(self, "_safe_name_bound", set())
        already_bound = type_name in bound
        bound.add(type_name)
        try:
            return f"_pf_udt_{self._safe_name(type_name)}"
        finally:
            if not already_bound:
                bound.remove(type_name)

    def _udt_arena_cpp_type(self, type_name: str) -> str:
        """Generated arena specialization for one user-defined object type."""
        return (
            f"{getattr(self, '_udt_arena_template_cpp_name', '_PFUdtArena')}<"
            f"{self._udt_handle_cpp_type(type_name)}, "
            f"{self._udt_record_cpp_type(type_name)}>"
        )

    def _checkpoint_traits_cpp_type(self) -> str:
        """Collision-safe generated checkpoint trait template name."""
        return getattr(
            self, "_checkpoint_traits_cpp_name", "_PFCheckpointTraits"
        )

    def _udt_array_field_cpp(self, spec: TypeSpec | None,
                             type_name: str, name: str) -> str | None:
        """The record storage type of a UDT array field.

        Bar-local types keep ``_PFArrayField<T>``. Proven direct retained
        bindings, and types whose objects the script copies, use the
        creation-bar handle; other fields retain vectors."""
        if spec is None or spec.kind != "array" or spec.element is None:
            return None
        if (type_name, name) in self._array_ids.fields:
            spec = self._array_widths.widen(spec, {("field", type_name, name)})
            return f"_PFArrayHistoryValue<{self._type_spec_to_cpp(spec)}>"
        retained = getattr(self, "_retained_alias_plan", None)
        if retained is not None and type_name in retained.types:
            return retained.field_cpp(self, spec)
        if type_name not in self._udt_bar_local_types():
            return None
        return f"_PFArrayField<{self._element_cpp_type(spec.element)}>"

    def _udt_array_fields(self, type_name: str) -> list[tuple[str, str]]:
        """The array fields a user type stores as handles, each with its
        storage type (``_udt_array_field_cpp``)."""
        omitted = self._udt_omitted_fields.get(type_name, ())
        return [
            (name, field_cpp)
            for name, spec in self._udt_field_type_specs.get(type_name, {}).items()
            if name not in omitted
            and (field_cpp := self._udt_array_field_cpp(
                self._array_widths.widen(spec, {("field", type_name, name)}),
                type_name, name)) is not None
        ]

    def _udt_has_array_fields(self) -> bool:
        """Whether any emitted UDT record holds a ``_PFArrayField``."""
        return any(
            (type_name, name) not in self._array_ids.fields
            and self._udt_array_field_cpp(spec, type_name, name) is not None
            for type_name, specs in self._udt_field_type_specs.items()
            if type_name in self._udt_defs
            and type_name in self._udt_bar_local_types()
            for name, spec in specs.items()
            if name not in self._udt_omitted_fields.get(type_name, set())
        )

    def _udt_array_field_target(self, node) -> str | None:
        """The ``_PFArrayField<T>`` type of the UDT field ``node`` reads, when
        it is one, else None."""
        if not isinstance(node, MemberAccess) or self._is_omitted_udt_field(node):
            return None
        owner_spec = self._type_spec_from_expr(node.object)
        if (owner_spec is None or owner_spec.kind != "udt"
                or owner_spec.name not in self._udt_defs):
            return None
        return self._udt_array_field_cpp(
            self._type_spec_from_expr(node),
            owner_spec.name, node.member)

    # Builtin namespaces whose calls never return a user object.
    _NO_USER_OBJECT_NAMESPACES = frozenset({
        "ta", "math", "str", "color", "input", "timeframe", "syminfo",
        "strategy", "table", "line", "label", "box", "linefill", "polyline",
        "chart", "session", "ticker", "log", "runtime", "alert",
    })

    _PRIMITIVE_RESULTS = frozenset({
        PineType.INT, PineType.FLOAT, PineType.BOOL, PineType.STRING,
        PineType.COLOR,
    })

    def _may_hold_user_object(self, expr, memo=None) -> bool:
        """Whether ``expr`` can evaluate to a user-defined object: not a
        literal, an operator's result, a builtin that returns a primitive or
        a drawing, or a user function whose result is one of those (its UDT
        or drawing result, a primitive result type, else what its last
        expression can hold: ``pick(o) => o`` can return an object)."""
        if expr is None or isinstance(expr, (
                NumberLiteral, StringLiteral, BoolLiteral, ColorLiteral,
                NaLiteral, UnaryOp, BinOp)):
            return False
        if memo is None:
            memo = BindingMemo()
        if isinstance(expr, FuncCall):
            func_name, namespace = self._resolve_callee(expr.callee)
            if namespace is None and func_name in self._func_info_map:
                info = self._func_info_map[func_name]
                returned = getattr(info, "udt_return_type", None)
                if returned is not None:
                    return returned in self._udt_defs
                if getattr(info, "return_type", None) in self._PRIMITIVE_RESULTS:
                    return False
                body = getattr(getattr(info, "node", None), "body", None) or ()
                if not body:
                    return True
                terminal = body[-1]
                if isinstance(terminal, ExprStmt):
                    terminal = terminal.expr
                return memo.read(func_name, lambda: self._may_hold_user_object(terminal, memo),
                                 cycle=True)
            return namespace not in self._NO_USER_OBJECT_NAMESPACES
        if isinstance(expr, Ternary):
            return (self._may_hold_user_object(expr.true_val, memo)
                    or self._may_hold_user_object(expr.false_val, memo))
        return True

    def _udt_bar_local_types(self) -> set[str]:
        """User types none of whose objects outlives the bar that creates it.

        In ``tests/fixtures/silent2_tv/cgs2_udt_array_fields.pine``, a push
        through ``h.xs`` on the current bar changes ``a``. On TradingView,
        an object saved on the first bar still sees just that bar's one
        element. An object used only on its creation bar can therefore
        share the array. For other objects, keep a copy unless the binding
        is known to allow sharing across bars. A type escapes
        its bar when a ``var`` / ``varip`` declaration can hold one, a
        collection's element type or another type's field is it, a history
        read reads one, or a ``var`` declaration of a type this cannot tell
        exists. Cached."""
        cached = getattr(self, "_udt_bar_local_cache", None)
        if cached is not None:
            return cached
        types = set(self._udt_defs)
        self._udt_bar_local_cache = set()
        escaping: set[str] = set()

        def udt_of_hint(hint) -> set[str]:
            if not hint:
                return set()
            return {name for name in types
                    if re.search(rf"(?<![A-Za-z0-9_.]){re.escape(name)}(?![A-Za-z0-9_])",
                                 str(hint))}

        def udt_of_spec(spec) -> set[str]:
            found = set()
            pending = [spec]
            while pending:
                current = pending.pop()
                if current is None:
                    continue
                if current.kind == "udt" and current.name in types:
                    found.add(current.name)
                pending.extend((current.element, current.key, current.value))
            return found

        for type_name, fields in self._udt_defs.items():
            for field in fields or ():
                escaping |= udt_of_hint(getattr(field, "type_name", None))
        ast = getattr(self.ctx, "ast", None)
        for node in self._walk_ast(ast):
            if isinstance(node, VarDecl):
                hint = str(node.type_hint or "")
                if any(mark in hint for mark in ("<", "[")):
                    # A collection of objects keeps them past their bar.
                    escaping |= udt_of_hint(hint)
                if not (node.is_var or node.is_varip):
                    continue
                if hint:
                    escaping |= udt_of_hint(hint)
                    continue
                try:
                    spec = self._type_spec_from_expr(node.value)
                except Exception as exc:  # an unresolvable value may hold any type
                    if getattr(exc, "limit", False):
                        raise
                    spec = None
                if spec is None and isinstance(node.value, FuncCall):
                    func_name, namespace = self._resolve_callee(node.value.callee)
                    info = (self._func_info_map.get(func_name)
                            if namespace is None else None)
                    returned = getattr(info, "udt_return_type", None)
                    if returned in types:
                        escaping.add(returned)
                        continue
                if spec is None and self._may_hold_user_object(node.value):
                    return self._udt_bar_local_cache
                escaping |= udt_of_spec(spec)
            elif isinstance(node, FuncCall):
                func_name, namespace = self._resolve_callee(node.callee)
                if namespace in ("array", "map", "matrix") or func_name in (
                        "push", "unshift", "insert", "set", "fill", "put"):
                    for template in self._template_args_from_call(node) or ():
                        escaping |= udt_of_hint(template)
                    for arg in [*node.args, *node.kwargs.values()]:
                        try:
                            escaping |= udt_of_spec(self._type_spec_from_expr(arg))
                        except Exception as exc:
                            if getattr(exc, "limit", False):
                                raise
                            continue
            elif isinstance(node, Subscript):
                try:
                    escaping |= udt_of_spec(self._type_spec_from_expr(node.object))
                except Exception as exc:
                    if getattr(exc, "limit", False):
                        raise
                    continue
        self._udt_bar_local_cache = types - escaping
        return self._udt_bar_local_cache

    def _stable_var_array_names(self) -> set[str]:
        """Retained arrays need a unique script name and no reassignments."""
        ast = getattr(self.ctx, "ast", None)
        top_level_vars = {
            stmt.name for stmt in getattr(ast, "body", None) or ()
            if isinstance(stmt, VarDecl) and stmt.is_var and not stmt.is_varip
        }
        declarations: dict[str, int] = {}
        rebound: set[str] = set()
        for node in self._walk_ast(ast):
            if isinstance(node, VarDecl):
                declarations[node.name] = declarations.get(node.name, 0) + 1
            elif (isinstance(node, Assignment)
                    and isinstance(node.target, Identifier)):
                rebound.add(node.target.name)
        names = set()
        for name in top_level_vars:
            # Declared once in the whole program, so no local shadows it.
            if declarations.get(name) != 1 or name in rebound:
                continue
            spec = self._collection_spec_for_name_raw(name)
            if spec is not None and spec.kind == "array":
                names.add(name)
        return names

    def _udt_array_field_value(self, field_cpp: str, value_node, value_cpp: str) -> str:
        """Alias the stable script array bound at this read, else take its value.

        A retained field reads its live source until the creation bar ends,
        then holds its own copy.
        """
        # Target-typed wide-array na can already look like an empty vector in
        # value_cpp. Preserve the authored missing ID before wrapping a value.
        if isinstance(value_node, NaLiteral) or value_cpp == "na<double>()":
            return f"{field_cpp}()"
        if field_cpp.startswith("_PFArrayHistoryValue<"):
            return f"{field_cpp}({value_cpp})"
        name = value_node.name if isinstance(value_node, Identifier) else None
        alias = f"{field_cpp}::alias"
        retained = getattr(self, "_retained_alias_plan", None)
        if retained and field_cpp.startswith(retained.cpp_name + "<"):
            if name in retained.sources:
                return retained.binding(self, name)
            if field_cpp not in retained.copies:
                raise CodegenInvariantError(value_node)
            alias = f"{retained.copies[field_cpp]}.pending"
        if self._reads_lasting_array(value_node):
            return f"{alias}({value_cpp})"
        return f"{field_cpp}({value_cpp})"

    def _reads_lasting_array(self, node) -> bool:
        """Whether ``node`` names a ``var`` array of the script that never takes
        another array: its storage stays where it is for the whole run."""
        decl = self.ctx.identifier_binding_nodes.get(id(node))
        return (id(decl) in self._direct_program_var_decl_nodes
                and decl.is_var and not decl.is_varip
                and (id(decl), decl.name) not in self._writes_by_decl)

    def _udt_direct_array_fields(self, type_name: str) -> tuple[str, ...]:
        """Direct array-valued fields a copy of the object cannot share.

        Maps, matrices, nested UDTs and bar-local array fields hold handles,
        so an outer record copy is shallow. An object and its copy share a
        retained array field until the bar ends, which needs the storage of
        the copied types (``_copied_types``).
        """
        if type_name in self._copied_types:
            return ()
        retained = getattr(self, "_retained_alias_plan", None)
        return tuple(
            field_name
            for field_name, spec in self._udt_field_type_specs.get(
                type_name, {}
            ).items()
            if spec is not None and spec.kind == "array"
            and ((type_name, field_name) in self._array_ids.fields
                 or self._udt_array_field_cpp(spec, type_name, field_name) is None
                 or (retained is not None and type_name in retained.types))
        )

    def _reject_unsupported_udt_copy(self, type_name: str, node) -> None:
        """Note a copy that needs another storage of its type's arrays.

        A request evaluator falls back to the chart when its expression is
        refused, so the refusal waits for the end of the generation."""
        fields = self._udt_direct_array_fields(type_name)
        if not fields:
            return
        rendered = ", ".join(fields)
        self._refused_copies.setdefault(type_name, self._codegen_error_diagnostic(
            node,
            f"{type_name}.copy() is unsupported because direct array field(s) "
            f"{rendered} still use value storage",
            hint=(
                "Move the array outside the UDT and store a supported shared-ID "
                "map/matrix or nested UDT handle until array fields gain handle "
                "identity."
            ),
        ))

    @staticmethod
    def _is_nullable_collection_cpp_type(cpp_type: str | None) -> bool:
        """Whether ``cpp_type`` has a default-constructed Pine ``na`` ID.

        Plain array vectors lack a null ID; an array history handle has one.
        """
        return bool(
            cpp_type
            and (
                cpp_type.startswith("PineMap<")
                or cpp_type.startswith("_PFArrayHistoryValue<")
                or cpp_type == "PineMatrix"
                or cpp_type.startswith("PineGenericMatrix<")
            )
        )

    def _default_for_type(self, cpp_type: str) -> str:
        """Default initialiser for a primitive C++ type (matches Pine ``na``)."""
        if cpp_type == "std::string":
            return 'std::string("")'
        if cpp_type == "bool":
            return "false"
        if cpp_type in ("int", "int64_t"):
            return "0"
        if (cpp_type in DRAWING_TYPE_TO_CPP.values()
                or cpp_type in getattr(self, "_udt_names_by_cpp_type", ())):
            return f"{cpp_type}{{}}"
        if cpp_type.startswith("std::vector") or cpp_type.startswith("PineMap"):
            return f"{cpp_type}()"
        if self._is_nullable_collection_cpp_type(cpp_type):
            return f"{cpp_type}{{}}"
        if cpp_type.startswith("std::tuple<"):
            return self._tuple_default_expr(self._tuple_slot_types(cpp_type))
        return "0.0"

    def _is_enum_spec(self, spec: TypeSpec | None) -> bool:
        """Whether ``spec`` is an enum of the script. A type that is read from
        its written name is a ``udt`` here."""
        return (spec is not None and spec.kind in ("enum", "udt")
                and spec.name in getattr(self, "_enum_defs", ()))

    def _default_for_spec(self, spec: TypeSpec | None) -> str:
        """Default initialiser for a TypeSpec; vector/map specs get ``T()``.

        A user type brace-inits its struct name when the type is declared in
        this translation unit (an imported type is inlined before codegen).
        An undeclared name is not a C++ type and falls back to its slot's
        default.
        """
        if self._is_enum_spec(spec):
            # Not the first member, and not the integer sentinel, which a
            # double does not carry.
            return ENUM_ELEMENT.missing
        if spec is not None and spec.kind == "udt" and spec.name:
            if spec.name in VALUE_TYPES:
                return VALUE_TYPES[spec.name].missing
            if spec.name in getattr(self, "_udt_defs", ()):
                return f"{self._udt_handle_cpp_type(spec.name)}{{}}"
            return self._default_for_type(self._type_spec_to_cpp(spec))
        cpp_type = self._type_spec_to_cpp(spec)
        if cpp_type.startswith("std::vector") or cpp_type.startswith("PineMap"):
            return f"{cpp_type}()"
        if self._is_nullable_collection_cpp_type(cpp_type):
            return f"{cpp_type}{{}}"
        return self._default_for_type(cpp_type)

    def _collection_spec_for_name(self, name: str) -> TypeSpec | None:
        """``_collection_spec_for_name_raw`` with the wide-int element applied
        (``_widen_array_spec_for_name``): an ``array<int>`` that stores epoch
        milliseconds resolves as ``std::vector<int64_t>`` everywhere it is
        read, declared or passed."""
        return self._widen_array_spec_for_name(
            name, self._collection_spec_for_name_raw(name)
        )

    def _collection_spec_of(self, name: Identifier) -> TypeSpec | None:
        """``_collection_spec_for_name`` of a name where it is read: in a
        request a parameter holds the collection it was given, whatever the
        function calls it."""
        held = self._security_name_spec(name) if self._security_names else None
        return self._collection_spec_for_name(name.name) if held is None else held

    # Element-returning reads of an array, a map or a matrix whose result
    # carries the receiver's wide provenance (``_expr_returns_wide_int``).
    # ``put`` gives the value a map had before.
    _WIDE_ARRAY_ELEMENT_READS = frozenset({
        "get", "first", "last", "pop", "shift", "remove", "max", "min", "put",
    })
    # Writers whose VALUE argument decides whether an int array is wide:
    # name -> (functional-form value index, method-form value index).
    _ARRAY_ELEMENT_WRITERS = {
        "push": (1, 0), "unshift": (1, 0), "set": (2, 1), "insert": (2, 1),
        "fill": (1, 0),
    }

    @staticmethod
    def _int_fits_int32(value: int) -> bool:
        return -(1 << 31) <= value < (1 << 31)

    def _rewritten_int_literal(self, node: BinOp) -> int | None:
        """The chart replaces a whole integer tree before visiting its operands."""
        value = self._pure_int_literal_value(node)
        return None if value is None or self._int_fits_int32(value) else value

    def _pure_int_literal_value(self, node, names: bool = True,
                                global_scope: bool = False) -> int | None:
        """Value of an expression built only from int literals, the
        int constants ``_visit_ident`` inlines as literals (``names``), and
        ``+ - *`` / unary minus, else ``None``.

        A product of small literals can overflow a 32-bit C++ ``int``.
        For example, 90 days in milliseconds is 7 776 000 000. Named
        constants count too: with ``const int MS = 7200000``, TradingView
        gives 2 880 000 000 for ``400 * MS``
        (``tests/fixtures/silent_tv/cgs_int64_const.pine``).

        Evaluate the expression in Python so the caller can emit a 64-bit
        literal or a double when the value exceeds the 32-bit range.
        ``global_scope`` resolves names at the script's top level.
        """
        if isinstance(node, NumberLiteral):
            return node.value if isinstance(node.value, int) and not isinstance(node.value, bool) else None
        if isinstance(node, Identifier):
            if not names:
                return None
            return (self._global_int_constant(node) if global_scope
                    else self._inlined_int_constant(node))
        if isinstance(node, UnaryOp) and node.op == "-":
            inner = self._pure_int_literal_value(node.operand, names, global_scope)
            return -inner if inner is not None else None
        if isinstance(node, BinOp) and node.op in ("+", "-", "*"):
            left = self._pure_int_literal_value(node.left, names, global_scope)
            if left is None:
                return None
            right = self._pure_int_literal_value(node.right, names, global_scope)
            if right is None:
                return None
            try:
                return whole_operation(node.op, left, right)
            except OverflowError:
                return None  # No double holds it.
        return None

    def _scalar_read_values(self, node: Identifier):
        """Return the standalone literal and the operand for a whole integer tree.

        A shadowed scalar reads its member. Only the bound outer declaration
        can still supply the cached number for an exact integer expression.
        """
        name = node.name
        known = getattr(self, "_known_vars", {})
        if (name not in known
                or name in getattr(self, "_input_backed_vars", ())
                or self._known_var_is_lexically_shadowed(name)
                or id(node) in getattr(self, "_outer_var_init_reads", ())):
            return None, None
        binding = self.ctx.identifier_decl_bindings.get(id(node))
        outer = self._primitive_block_shadow_globals.get(name)
        if outer is not None and binding != (id(outer), name):
            return None, None
        value = known[name]
        # A read takes the value its variable holds when its line runs. A
        # written declaration's known value replaces a read only when it is
        # the value at that line on every path and on every bar; otherwise the
        # read is its member. The cached final value still sizes TA
        # constructors.
        if binding in getattr(self, "_writes_by_decl", ()):
            value = self._written_value_at(node, binding, value)
            if value is None:
                return None, None
        shadowed = binding is not None and binding[0] in self.ctx.primitive_block_shadow_types
        return (None if shadowed else value), value

    def _written_value_at(self, node: Identifier, binding, final):
        """The value a written declaration's read ``node`` is emitted as, or
        None for its member.

        The initializer must be a proven stable value that the writes change;
        a final value equal to it keeps the member read. Otherwise the read
        takes the value at its line (``_value_at_line``).
        """
        declaration = self.ctx.identifier_binding_nodes.get(id(node))
        initial = declaration.value if isinstance(declaration, VarDecl) else None
        if (initial is None or not self._expr_is_stable(initial)
                or self._arith_expr_to_str(initial) is None):
            return None
        from .constant_values import constant_number

        if constant_number(self, self.ctx.ast, initial) == final:
            return None
        return self._value_at_line(node, binding, final)

    def _value_at_line(self, node, binding, final):
        """The value the written declaration ``binding`` holds when the line
        of ``node`` runs, on every path and every bar, or None.

        A final value is cached only when every write is a top-level store or
        sits in top-level ``if`` blocks, so no loop repeats a write. A read in
        a callable runs where it is called. A top-level read before every write
        sees the initializer's constant when the declaration runs on each bar;
        a read after every write sees the final value when the last write is
        unconditional.
        """
        placed = self._writes_around(node, binding)
        if placed is None:
            return None
        return self._value_between_writes(placed, final)

    def _value_between_writes(self, placed, final):
        """The value of a read already placed by ``_writes_around``."""
        from .constant_values import constant_number

        declaration, before, after = placed
        if not before:
            if declaration.is_var or declaration.is_varip:
                return None
            return constant_number(self, self.ctx.ast, declaration.value)
        if not after and before[-1][1] is None:
            return final
        return None

    def _value_held_at(self, node, binding):
        """The expression whose value the written top-level name ``binding``
        holds on every path when the line of ``node`` runs, or None: that of
        the last write above it, if nothing decides whether that write runs;
        without a write above it, the declaration's."""
        placed = self._writes_around(node, binding)
        if placed is None:
            return None
        declaration, before, _ = placed
        if not before:
            return None if declaration.is_var or declaration.is_varip else declaration.value
        write, controls = before[-1]
        return write.value if controls is None and write.op == ":=" else None

    def _writes_around(self, node, binding, *, declaration=None):
        """The declaration of ``binding`` with its writes that run before the
        line of the top-level read ``node`` and those that run after it, each
        as ``(write, controls)`` in source order; None when the read or a
        write cannot be placed. A read in a callable runs where it is called,
        so it is not placed. A caller placing a bound argument at the
        enclosing request supplies the argument's declaration separately."""
        if declaration is None:
            declaration = self.ctx.identifier_binding_nodes.get(id(node))
        if (not isinstance(declaration, VarDecl) or declaration.value is None
                or getattr(node, "loc", None) is None):
            declaration = self._written_declaration(binding)
        if declaration is None or getattr(node, "loc", None) is None:
            return None
        budget = getattr(self, "_budget", None)
        if budget is not None:
            budget.check(node.loc, Phase.CODEGEN)
        sources = self._ta_write_sources()
        writes = [sources.get(write_id) for write_id in self._writes_by_decl[binding]]
        if not writes or any(write is None or write[0].loc is None for write in writes):
            return None
        writes.sort(key=lambda write: (write[0].loc.line, write[0].loc.col))
        if id(node) in self._trace_read_ids():
            # A trace runs after the script's body, whatever line its comment
            # is on: after every write.
            return declaration, writes, []
        at = (node.loc.line, node.loc.col)
        enclosing = self._enclosing_statement(node)
        if enclosing is None or isinstance(enclosing, (FuncDef, MethodDef)):
            return None
        before = [write for write in writes if (write[0].loc.line, write[0].loc.col) < at]
        after = [write for write in writes if (write[0].loc.line, write[0].loc.col) > at]
        if len(before) + len(after) != len(writes):
            return None
        return declaration, before, after

    def _enclosing_statement(self, node):
        """The top-level statement whose source holds ``node``, or None. Of
        the copies of a function it is the one that ``node`` is a part of."""
        if getattr(node, "loc", None) is None:
            return None
        at = (node.loc.line, node.loc.col)
        copies, holders = self._function_copies()
        enclosing = None
        for stmt in self.ctx.ast.body or ():
            if stmt.loc is None or id(stmt) in copies:
                continue
            if (stmt.loc.line, stmt.loc.col) > at:
                break
            enclosing = stmt
        holder = holders.get(id(node))
        if holder is not None and enclosing is not None and (
                (holder.loc.line, holder.loc.col) == (enclosing.loc.line, enclosing.loc.col)):
            return holder
        return enclosing

    def _function_copies(self) -> tuple[set[int], dict[int, ASTNode]]:
        """The functions that share one place in the source, as a function and
        its copies do: the ids of all but the first at each place, and by the
        id of each node in them the one that holds it."""
        cached = self.__dict__.get("_function_copies_cache")
        if cached is None:
            places: dict[tuple, list] = {}
            for stmt in self.ctx.ast.body or ():
                if isinstance(stmt, (FuncDef, MethodDef)) and stmt.loc is not None:
                    place = (stmt.loc.file, stmt.loc.line, stmt.loc.col)
                    places.setdefault(place, []).append(stmt)
            shared = [stmts for stmts in places.values() if len(stmts) > 1]
            cached = (
                {id(stmt) for stmts in shared for stmt in stmts[1:]},
                {id(part): stmt for stmts in shared for stmt in stmts
                 for part, _ in iter_ast_nodes(stmt)})
            self.__dict__["_function_copies_cache"] = cached
        return cached

    def _trace_read_ids(self) -> frozenset:
        """The nodes of the trace pragmas' expressions."""
        cached = self.__dict__.get("_trace_read_ids_cache")
        if cached is None:
            cached = frozenset(
                id(part)
                for pragma in getattr(self.ctx, "pf_trace_pragmas", None) or ()
                for part, _ in iter_ast_nodes(pragma.expr_node))
            self.__dict__["_trace_read_ids_cache"] = cached
        return cached

    def _written_declaration(self, binding):
        """The top-level declaration a write inventory key names, or None."""
        for stmt in self.ctx.ast.body or ():
            if isinstance(stmt, VarDecl) and (id(stmt), stmt.name) == binding:
                return stmt if stmt.value is not None else None
        return None

    def _inlined_int_constant(self, node: Identifier) -> int | None:
        """The exact integer available to a literal tree in this scope."""
        if node.annotations and UNPINNED_ANNOTATION in node.annotations:
            return None
        if getattr(self, "_security_fallback_frame", None) is not None:
            return None
        name = node.name
        if name == "na" or name in getattr(self, "_pending_decl_outer_alias", {}):
            return None
        if (name in getattr(self, "_current_func_series_params", ())
                or name in getattr(self, "_current_func_param_types", ())
                or name in BAR_FIELDS or name in BAR_BUILTINS):
            return None
        _, value = self._scalar_read_values(node)
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value

    def _global_int_constant(self, node: Identifier) -> int | None:
        """The int constant a top-level name is inlined as (``_known_vars``,
        not an input, a bar field or a built-in), read at the top level.
        A written declaration supplies the value it holds at this read's line."""
        name = node.name
        if name == "na" or name in BAR_FIELDS or name in BAR_BUILTINS:
            return None
        known = getattr(self, "_known_vars", {})
        if name not in known or name in getattr(self, "_input_backed_vars", ()):
            return None
        value = known[name]
        binding = self.ctx.identifier_decl_bindings.get(id(node))
        if binding in getattr(self, "_writes_by_decl", ()):
            value = self._value_at_line(node, binding, value)
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value

    def _literal_overflows_int32(self, node, names: bool = False) -> bool:
        value = self._pure_int_literal_value(node, names)
        return value is not None and not self._int_fits_int32(value)

    def _visible_global_int_decl(self, name: str) -> VarDecl | None:
        """A synthetic member read can see a global past a sibling block."""
        if (self._known_var_is_lexically_shadowed(name)
                or name in getattr(self, "_current_func_param_types", ())
                or name in getattr(self, "_current_func_series_params", ())
                or name in getattr(self, "_current_func_locals", ())
                or name in getattr(self, "_current_func_local_types", ())):
            return None
        decl = getattr(self.ctx.symbols.resolve(name), "_pf_decl_node", None)
        return decl if id(decl) in self._direct_program_var_decl_nodes else None

    # C++ text of an ``int`` expression built from decimal literals only.
    _INT_LITERAL_CPP = re.compile(r"[\s()0-9+\-*]+")

    @classmethod
    def _int32_literal_cpp_value(cls, cpp: str) -> int | None:
        """Exact value of C++ text built from decimal literals, ``+ - *`` and
        parentheses that C++ evaluates in ``int`` (every literal and every
        partial result fits int32), else None."""
        if not cls._INT_LITERAL_CPP.fullmatch(cpp or ""):
            return None
        import ast as _ast
        try:
            tree = _ast.parse(cpp.strip(), mode="eval")
        except SyntaxError:
            return None

        def value(node):
            if isinstance(node, _ast.Constant) and type(node.value) is int:
                result = node.value
            elif isinstance(node, _ast.UnaryOp) and isinstance(node.op, (_ast.USub, _ast.UAdd)):
                inner = value(node.operand)
                if inner is None:
                    return None
                result = -inner if isinstance(node.op, _ast.USub) else inner
            elif isinstance(node, _ast.BinOp) and isinstance(
                    node.op, (_ast.Add, _ast.Sub, _ast.Mult)):
                left, right = value(node.left), value(node.right)
                if left is None or right is None:
                    return None
                result = (left + right if isinstance(node.op, _ast.Add)
                          else left - right if isinstance(node.op, _ast.Sub)
                          else left * right)
            else:
                return None
            return result if cls._int_fits_int32(result) else None

        return value(tree.body)

    def _fold_int32_overflow_cpp(self, op: str, left_cpp: str, right_cpp: str) -> str | None:
        """``left op right`` as a 64-bit literal when both sides are C++
        ``int`` literal arithmetic whose result leaves int32 (Pine's
        ``int`` is wider; C++ would overflow), else None. The emitted text
        is what decides: a name inlined as its literal, a global expanded
        into its declaration or a helper parameter bound to a literal all
        read as literals here."""
        if op not in ("+", "-", "*"):
            return None
        left = self._int32_literal_cpp_value(left_cpp)
        if left is None:
            return None
        right = self._int32_literal_cpp_value(right_cpp)
        if right is None:
            return None
        result = whole_operation(op, left, right)
        if self._int_fits_int32(result):
            return None
        return f"static_cast<int64_t>({result}LL)"

    # The whole numbers a C++ ``int`` holds (the smallest one means na), those
    # no rounding to 53 bits ends at, and those an ``int64_t`` holds. A time
    # in milliseconds takes 50 bits until the year 37000.
    _INT32_RANGE = 1 - (1 << 31), (1 << 31) - 1
    _TIME_RANGE = -(1 << 50), 1 << 50
    _EXACT_RANGE = 1 - (1 << 53), (1 << 53) - 1
    _INT64_RANGE = 1 - (1 << 63), (1 << 63) - 1

    # No run counts to a thousand million one by one: that many bars, a second
    # apart, take thirty years, a loop has to end in time, and a collection
    # ends long before.
    _MOST_COUNTED = (1 << 30) - 1

    @classmethod
    def _fits_int32(cls, found) -> bool:
        low, high = cls._INT32_RANGE
        return found is not None and low <= found[0] and found[1] <= high

    def _int_range(self, node, owner_info=None) -> tuple[int, int] | None:
        """The smallest and the largest value the whole number ``node`` can
        have, None when it is no whole number or nothing is known of it.

        This is the one question behind the C++ type of a whole number. Pine's
        ``int`` is wider than C++'s: ``days * 86400000`` over
        ``days = input.int(30)`` is 2592000000 on TradingView, and
        ``bar_index * 7200000`` exceeds the signed 32-bit range at index 299
        (``tests/fixtures/silent2_tv/cgs2_int64_products.pine``).
        Use a C++ ``int`` if every possible value fits. Otherwise use
        ``int64_t`` for magnitudes below 2^53 and a double beyond that,
        as on TradingView (``_leaves_exact_range``). ``_INT64_RANGE``
        also covers values that might exceed 64 bits.

        What the engine hands over in an ``int`` can be any number of 32 bits,
        and a time counts with ``_TIME_RANGE``. All else of 64 bits counts
        with ``_EXACT_RANGE``, a float made whole too: an ``int64_t`` holds
        each one exactly, and every sum with it is a double. A variable has
        the values written to it, a field of an own type those written to it,
        a parameter those its calls give it, a function those its last lines
        leave, and a name of a tuple those of each tuple it can come from.
        One read of a name has those that the conditions around it leave.
        Their C++ type is chosen from this answer and isn't asked here.

        A quotient of whole numbers counts among them and keeps its fraction,
        so the two ends bound a number that needn't be whole.

        ``owner_info`` is the function ``node`` stands in. Each node is worked
        out once and kept, so the answer is the same whoever asks.
        """
        if owner_info is None and isinstance(node, (Identifier, FuncCall, MemberAccess)):
            # A request asks without knowing the function.
            self._int_binding_inventory()
            owner_info = self._int_value_owners.get(id(node))
        key = id(node), id(owner_info)
        if key not in self._int_ranges:
            outer, self._int_range_reads = self._int_range_reads, set()
            try:
                with self._int_width_scan():
                    if not self._open_int_ranges:
                        # Both scans ask for the ranges of the whole script, so
                        # they are done before that of a variable is begun.
                        self._wide_int_provenance()
                        self._wide_udt_int_fields()
                    found = self._work_out_int_range(node, owner_info)
                if found is not None:
                    low, high = self._INT64_RANGE
                    found = min(max(found[0], low), high), max(min(found[1], high), low)
                if key not in self._int_ranges:
                    # What a variable writes to itself was worked out on the way.
                    self._keep_int_range(key, node, found)
            finally:
                self._int_range_reads = outer
        return self._kept_int_range(key)

    def _keep_int_range(self, key, node, found) -> None:
        """Keep ``found`` with the places it rests on that are still being
        worked out. What nothing is known of rests on none."""
        rests_on = frozenset(() if found is None else self._int_range_reads)
        for place in rests_on:
            self._int_range_users.setdefault(place, []).append(key)
        if self._open_int_ranges:
            self._int_range_drafts.append(key)
        # The node is kept too, so that its id stays its own.
        self._int_ranges[key] = node, found, rests_on

    def _kept_int_range(self, key) -> tuple[int, int] | None:
        """What was kept; whoever asks rests on the same open places."""
        _node, found, rests_on = self._int_ranges[key]
        self._int_range_reads |= rests_on & self._open_int_ranges
        return found

    def _forget_int_ranges(self, place) -> None:
        """Forget what rests on ``place``, and what rests on that in turn. What
        cannot become more stays."""
        changed = [place]
        while changed:
            place = changed.pop()
            for key in self._int_range_users.pop(place, ()):
                if (key in self._int_ranges and place in self._int_ranges[key][2]
                        and self._int_ranges[key][1] != self._INT64_RANGE):
                    del self._int_ranges[key]
                    self._smaller_int_ranges.pop(key, None)
                    changed.append(key)

    def _work_out_int_range(self, node, owner_info) -> tuple[int, int] | None:
        within = partial(self._int_range, owner_info=owner_info)
        if node is None:
            return None
        if self._is_na_expr(node):
            return 0, 0
        if isinstance(node, NumberLiteral):
            return (node.value, node.value) if type(node.value) is int else None
        if (isinstance(node, BoolLiteral) or isinstance(node, UnaryOp) and node.op == "not"
                or isinstance(node, BinOp) and node.op in _BOOL_RESULT_BINOPS):
            return 0, 1
        if isinstance(node, UnaryOp):
            found = within(node.operand)
            return (-found[1], -found[0]) if found is not None and node.op == "-" else found
        if isinstance(node, BinOp):
            left, right = within(node.left), within(node.right)
            if left is None or right is None:
                return None
            if node.op in ("/", "%"):
                return self._int_range_of_division(node, left, right)
            left, right = map(self._with_open_ends, (left, right))
            work_out = partial(whole_operation, node.op)
            if node.op == "*":
                ends = [work_out(a, b) for a in left for b in right]
                return min(ends), max(ends)
            ends = right if node.op == "+" else right[::-1]
            found = work_out(left[0], ends[0]), work_out(left[1], ends[1])
            if (not self._fits_int32(found)
                    and self._fits_int32(left) and self._fits_int32(right)
                    and any(-1 <= low and high <= 1 for low, high in (left, right))):
                if self._int_range_reads:
                    self._int_counts[id(node)] = node
                if id(node) in self._int_counts:
                    # ``n := n + 1`` counts, and so does ``n := n + (won ? 1
                    # : 0)``. It takes two thousand million steps to leave 32
                    # bits, more than a chart has bars.
                    return self._INT32_RANGE
            return found
        if isinstance(node, Ternary):
            return self._joined_int_range((within(node.true_val), within(node.false_val)))
        if isinstance(node, (IfStmt, SwitchStmt, ForStmt, ForInStmt, WhileStmt)):
            return self._joined_int_range(within(value) for value in _last_values(node))
        if isinstance(node, VarDecl):
            return None if node.type_hint == "float" else within(node.value)
        if isinstance(node, Assignment):
            return within(self._assigned_value(node))
        if isinstance(node, Subscript):
            # A value of the past is one the expression had.
            return within(node.object)
        if isinstance(node, Identifier):
            return self._int_range_where_read(
                node, owner_info, self._int_range_of_name(node, owner_info))
        if isinstance(node, MemberAccess):
            return self._int_range_of_member(node, owner_info)
        if isinstance(node, FuncCall):
            return self._int_range_of_call(node, owner_info)
        return None

    @classmethod
    def _with_open_ends(cls, found) -> tuple[int, int]:
        """``found`` as a side of a sum, a difference or a product. An end of
        ``_EXACT_RANGE`` stands for a number of 64 bits of which nothing is
        known, and it isn't known either when something is taken from it."""
        (low, high), (lowest, highest) = cls._EXACT_RANGE, cls._INT64_RANGE
        return lowest if found[0] <= low else found[0], highest if found[1] >= high else found[1]

    def _int_range_of_division(self, node: BinOp, left, right) -> tuple[int, int]:
        """``_int_range`` of ``a / b`` and of ``a % b``, whose sides have the
        ranges ``left`` and ``right``.

        A quotient isn't larger than ``a`` divided by the least size of ``b``.
        That is 1 for a whole number that can be 0. For one with a fraction it
        is unknown, and so is the quotient. A remainder has the sign of ``a``,
        isn't larger than ``a`` and is smaller than ``b``: by one at least where
        both are whole. A size that nothing is known of, an end of
        ``_EXACT_RANGE`` or one beyond, stays so when it is divided."""
        known_below = self._EXACT_RANGE[1]
        size = max(-left[0], left[1])
        if node.op == "%":
            most = max(-right[0], right[1], 1)
            if most < known_below and not (self._may_hold_fraction(node.left)
                                           or self._may_hold_fraction(node.right)):
                most -= 1
            size = min(size, most)
            return 0 if left[0] >= 0 else -size, 0 if left[1] <= 0 else size
        least = max(right[0], -right[1])
        if least < 1:
            if self._may_hold_fraction(node.right):
                return self._EXACT_RANGE
            least = 1
        if size < known_below:
            size = -(-size // least)
        return 0 if left[0] >= 0 and right[0] >= 0 else -size, size

    def _int_range_where_read(self, node: Identifier, owner_info, found):
        """``found``, what the name ``node`` can be anywhere, cut to what the
        conditions around this read leave of it (``ReadConditions``): in
        ``while next <= end`` the sum ``next + step`` is at most the largest
        ``end`` and ``step`` together.

        ``<`` counts like ``<=``, and a small end counts one further: numbers
        with a fraction are equal to a comparison when they lie less than 1e-10
        apart, so ``next`` can lie past ``end`` by that much. From 2 to the 20th
        on two floats that aren't equal lie further apart, and the end is exact.
        One that stands for an unknown number stays open. A condition is left
        out while its other side rests on a place that is still being worked out:
        that place can be the name itself. A read that no run can reach keeps
        ``found``."""
        if found is None:
            return None
        low, high = found
        for op, other in self._read_conditions().at(node):
            outer, self._int_range_reads = self._int_range_reads, set()
            said = self._int_range(other, owner_info)
            is_open, self._int_range_reads = bool(self._int_range_reads), outer
            if said is None or is_open:
                continue
            least, most = (
                end if 1 << 20 <= abs(end) < self._EXACT_RANGE[1] else end + further
                for end, further in zip(said, (-1, 1)))
            if op in (">", ">=", "=="):
                low = max(low, least)
            if op in ("<", "<=", "=="):
                high = min(high, most)
        return (low, high) if low <= high else found

    def _read_conditions(self) -> ReadConditions:
        """What the conditions of the script say at each read of a name."""
        conditions = getattr(self, "_read_conditions_cache", None)
        if conditions is None:
            bodies = [[line for line in self.ctx.ast.body
                       if not isinstance(line, (FuncDef, MethodDef))]]
            bodies.extend(info.node.body for info in self.ctx.func_infos
                          if info.node is not None)
            conditions = self._read_conditions_cache = ReadConditions(
                bodies,
                lambda name: (self.ctx.written_decl_bindings.get(id(name))
                              or self._assignment_binding(name)),
                self._works_out_in_place)
        return conditions

    def _works_out_in_place(self, call: FuncCall) -> bool:
        """Whether the C++ of ``call`` works its arguments out where it stands:
        arithmetic, a conversion, a text, a new object of the script and what an
        array, a map or a matrix does. The setting of an indicator is worked out
        before the first bar, a request asks for its expression on other bars,
        and a script function can hand an argument on to one of these."""
        if self._wide_callable_args(call):
            return False
        name, namespace = self._resolve_callee(call.callee)
        if namespace is None and isinstance(call.callee, Identifier):
            return name in ("int", "float", "bool", "string", "nz", "na")
        if namespace in self._udt_defs:
            return name == "new"
        return (namespace == "math" and name != "sum" or namespace == "str"
                or self._collection_call(call) is not None)

    @staticmethod
    def _joined_int_range(ranges) -> tuple[int, int] | None:
        """The range all of ``ranges`` lie in, None when one is not known."""
        found = list(ranges)
        if not found or None in found:
            return None
        return min(low for low, _high in found), max(high for _low, high in found)

    def _int_range_or_held(self, value, owner, held) -> tuple[int, int] | None:
        """``_int_range``. A value nothing is known of counts with ``held``,
        all a whole number of its type can be, or with 64 bits where it is
        made of a time."""
        found = self._int_range(value, owner)
        if found is None and held is not None:
            return (self._EXACT_RANGE
                    if self._expr_returns_wide_int(value, owner, set()) else held)
        return found

    def _int_range_of_values(self, place, values, held=None, rounds=3) -> tuple[int, int] | None:
        """The range of what is written to ``place``, a variable, a field, a
        parameter or a function's result: ``values`` with their functions.
        ``held`` is None for a place that holds no whole number.

        While it is worked out, a value made of the place itself counts with a
        guess: the whole range of 32 bits, then what was found with that. A
        value that goes a step further each time (``t := t + 3600000``) takes
        no more than ``_MOST_COUNTED`` of them, the third guess. Where that is
        too small as well, or leaves ``_EXACT_RANGE``, it is ``_INT64_RANGE``.
        What rests on a guess that was too small is forgotten. Where one was
        too large, the outermost place is worked out once more with all that it
        asked, and what was found is the first guess now, at most ``rounds``
        times. So the others count with the smaller number, whoever asked
        first."""
        if place in self._int_ranges:
            return self._kept_int_range(place)
        first = None, self._first_int_guesses.get(place, self._INT32_RANGE)
        if place in self._open_int_ranges:
            self._int_range_reads.add(place)
            return self._int_guesses.get(place, first)[1]
        self._open_int_ranges.add(place)
        outer, again = self._int_range_reads, True
        try:
            while again:
                again, self._int_range_reads = False, set()
                found = self._joined_int_range(
                    self._int_range_or_held(value, owner, held)
                    for value, owner in values) if values else held
                # The step a guess was made with, None for one made without.
                step, (low, high) = self._int_guesses.get(place, first)
                if found is None or place not in self._int_range_reads:
                    # What is found doesn't count with the guess, but a part of
                    # it can: ``rest`` in ``rest := int(close - rest)``.
                    if found is None or found[0] < low or high < found[1]:
                        self._forget_int_ranges(place)
                    break
                self._int_range_reads.remove(place)
                down, up = max(low - found[0], 0), max(found[1] - high, 0)
                if place == self._ELEMENT:
                    # A read of one counts with the same size on both sides of
                    # zero, and so does each step (``_int_range_of_elements``).
                    down = up = max(down, up)
                if not (down or up):
                    if found != (low, high):
                        self._smaller_int_ranges[place] = found
                    break
                if step is not None and down <= step[0] and up <= step[1]:
                    found = low, high
                    break
                self._forget_int_ranges(place)
                again = True
                if place in self._int_guesses:
                    far = low - self._MOST_COUNTED * down, high + self._MOST_COUNTED * up
                    again = (step is None and self._EXACT_RANGE[0] <= far[0]
                             and far[1] <= self._EXACT_RANGE[1])
                    step, found = (down, up), far if again else self._INT64_RANGE
                self._int_guesses[place] = step, found
            self._keep_int_range(place, None, found)
        finally:
            self._open_int_ranges.remove(place)
            self._int_range_reads = outer
        if not self._open_int_ranges:
            # Two variables that hand a number to each other would prove an old
            # guess to each other. The next question makes its own.
            self._int_guesses.clear()
            smaller, self._smaller_int_ranges = self._smaller_int_ranges, {}
            drafts, self._int_range_drafts = self._int_range_drafts, []
            if smaller and rounds:
                for key in drafts:
                    self._int_ranges.pop(key, None)
                self._first_int_guesses.update(smaller)
                return self._int_range_of_values(place, values, held, rounds - 1)
            self._first_int_guesses.clear()
        return self._kept_int_range(place)

    def _int_range_of_name(self, node: Identifier, owner_info) -> tuple[int, int] | None:
        """``_int_range`` of a variable, a parameter, a loop's variable or a
        built-in name."""
        if node.name in self._length_constants:
            return self._int_range_of_type(self._length_constants[node.name])
        binding = self._int_value_binding(node, owner_info)
        if binding is not None:
            declaration, values = binding
        elif node.name in getattr(getattr(owner_info, "node", None), "params", ()):
            declaration, values = (id(owner_info.node), node.name), ()
        elif self._expr_is_int64_builtin(node):
            return self._TIME_RANGE
        elif node.name in ("bar_index", "last_bar_index"):
            return 0, self._MOST_COUNTED
        else:
            return (self._INT32_RANGE if sigs.get_variable_type(None, node.name) == PineType.INT
                    else None)
        written = (self.ctx.identifier_binding_nodes.get(id(node))
                   or self._numeric_sources().declarations.get(declaration[0]))
        declared = self._declared_type_spec(node)
        if (declared == TypeSpec.primitive("color")
                or isinstance(written, VarDecl) and written.type_hint == "float"):
            # C++ keeps a color in a whole number, but it is none.
            return None
        held = self._int_range_of_type(
            self._type_spec_to_cpp(declared) if declared is not None else None)
        if isinstance(written, ForStmt):
            if self.ctx.for_counter_types.get(id(written.start)) == PineType.FLOAT:
                return None
            return self._int_range_of_counter(written, owner_info)
        if isinstance(written, ForInStmt):
            if self._loop_gives_64_bits(node, written):
                return self._int_range_of_elements()
        elif isinstance(written, TupleAssign):
            # The name has the values of each tuple it can come from. Their C++
            # type isn't asked: it is chosen from this answer.
            owner = None if id(written) in self._direct_program_tuple_decl_nodes else owner_info
            tuples, others = self._tuple_literals(written.value, owner)
            if (self._UNKNOWN_VALUE, None) in others:
                # A part that no line writes out is an indicator's float or an array.
                return None
            index = written.names.index(node.name)
            values = [*((part.elements[index], holder) for part, holder in tuples
                        if index < len(part.elements)), *values]
        elif not values:
            info = next((info for info in (owner_info, *self.ctx.func_infos)
                         if id(getattr(info, "node", None)) == declaration[0]), None)
            if info is None:
                return None
            index = info.node.params.index(node.name)
            if not self._param_is_integer_scalar(info, index):
                # The history of a parameter keeps whole numbers of 64 bits.
                if (node.name not in self.ctx.func_series_vars.get(info.name, ())
                        or self._series_param_element_cpp_type(info, index) != "int64_t"):
                    return None
                held = self._EXACT_RANGE
            elif (PineType.INT if held is None else PineType.FLOAT) in self._given_types(
                    info.name, index):
                # The first call hands over another kind of number than a copy
                # of the function gets. ``int()`` of a decimal can take 64 bits.
                held = self._INT32_RANGE[0] - 1, self._INT32_RANGE[1] + 1
            values = [(value, caller) for value, caller, _written in
                      self._int_boundary_inputs()[0].get((info.name, index), ())]
        return self._int_range_of_values(("value", declaration), values, held)

    def _given_types(self, function: str, index: int) -> set[PineType]:
        """The types a parameter has in the copies of its function."""
        given = getattr(self, "_types_of_params", None)
        if given is None:
            given = self._types_of_params = {}
            for (name, _copy), types in self.ctx.func_callsite_param_types.items():
                for place, kind in enumerate(types):
                    given.setdefault((name, place), set()).add(kind)
        return given.get((function, index), set())

    def _is_own_history(self, name: str) -> bool:
        """Whether ``name`` is a variable that a function or a method declares
        and reads the past of: no parameter, and no variable of the script."""
        own = getattr(self, "_own_histories", None)
        if own is None:
            own = self._own_histories = frozenset().union(
                *self._func_local_series_names.values()) - self._direct_program_binding_names
        return name in own

    def _loop_gives_64_bits(self, node: Identifier, loop: ForInStmt) -> bool:
        """Whether ``node``, a name of ``loop``, holds whole numbers of 64
        bits. A loop hands on the elements of an array, the keys and the
        values of a map or, as arrays, the rows of a matrix."""
        declared = self._declared_type_spec(node)
        return (declared == TypeSpec.primitive("int64")
                or (node.name == (loop.vars or [loop.var])[-1]
                    and (declared is None or declared.kind == "primitive")
                    and self._holds_wide_elements(loop.iterable)))

    def _int_range_of_counter(self, loop: ForStmt, owner_info) -> tuple[int, int]:
        """``_int_range`` of a counted loop's variable. It goes from the start
        to the end and no further; its step has to fit its type, too. A float
        of which nothing is known can lie anywhere, also as an end."""
        held = self._INT32_RANGE
        start = self._int_range_or_held(loop.start, owner_info, held)
        if self._may_hold_fraction(loop.end):
            held = self._EXACT_RANGE
        found = self._int_range_of_values(
            ("value", (id(loop), loop.var)),
            [(part, owner_info) for part in (loop.start, loop.end, loop.step)
             if part is not None], held)
        far = self._MOST_COUNTED
        if -far <= start[0] and start[1] <= far and self._goes_by_one(loop, owner_info):
            return max(found[0], start[0] - far), min(found[1], start[1] + far)
        return found

    def _goes_by_one(self, loop: ForStmt, owner_info) -> bool:
        """Whether each pass of ``loop`` moves its variable by one. A step made
        of that variable asks this again while it is worked out: it isn't known."""
        asked = "step", id(loop)
        if loop.step is None or asked in self._open_int_ranges:
            return loop.step is None
        self._open_int_ranges.add(asked)
        try:
            return self._int_range(loop.step, owner_info) == (1, 1)
        finally:
            self._open_int_ranges.remove(asked)

    def _counts_in_64_bits(self, loop: ForStmt, owner_info) -> bool:
        """Whether the variable of a counted loop over whole numbers needs 64
        bits in C++: 32 aren't known to hold each number from the start to the
        end and the one behind the last pass, which no pass reads. A loop that
        steps out of its type goes on from below zero and never ends.

        That number lies at most one step past the end. A loop that goes by
        one from near zero never gets as far as a large end. A version 5 loop
        takes the size of its step, and 1 for 0."""
        low, high = self._int_range_of_counter(loop, owner_info)
        first, last = self._int_range(loop.end, owner_info) or self._INT64_RANGE
        back, forth = (1, 1) if loop.step is None else (
            self._int_range(loop.step, owner_info) or self._INT64_RANGE)
        step = max(-back, forth, 1)
        return not (self._fits_int32((low, high)) and self._fits_int32(
            (max(low, first) - step, min(high, last) + step)))

    def _counted_loop_cpp_types(self, loop: ForStmt) -> tuple[str, str]:
        """The C++ type of a counted loop's variable, with its start and its
        step, and that of an end that is a whole number."""
        counter = self._counted_loop(loop).cpp_type
        if counter == "double":
            return counter, counter
        owner = self._func_info_map.get(getattr(self, "_active_func_name", "") or "")
        if self._counts_in_64_bits(loop, owner):
            return "int64_t", "int64_t"
        end = self._int_range_or_held(loop.end, owner, self._INT32_RANGE)
        return counter, counter if self._fits_int32(end) else "int64_t"

    def _loop_end_cpp_type(self, loop: ForStmt, whole: str, is_double) -> str:
        """The C++ type of a counted loop's end, ``whole`` for a whole number.

        The end keeps its fraction whatever the counter holds: ``4 / 2 to 0.5``
        counts 2 and 1. A version 5 library cuts it. An end that can neither
        have a fraction nor be infinite is a whole number, whatever its C++ is:
        that of ``array.size(a) - 1`` is a double. ``is_double`` answers for
        the end's C++ and is asked where the counter is bound, which the end
        can read."""
        owner = self._func_info_map.get(getattr(self, "_active_func_name", "") or "")
        return ("double" if loop.rules.counter_type is None and is_double(loop.end)
                and self._can_be(self._INFINITE | self._FRACTION, loop.end, owner)
                else whole)

    def _coerce_loop_slot(self, cpp: str, node, cpp_type: str, *,
                          value_is_double: bool | None = None) -> str:
        """``_coerce_int_slot`` for the start, the end or the step of a counted
        loop. A calculation is kept in a double even where its result is known
        from the settings, and is a whole number then: a cast is enough. So it
        is on the way into 64 bits for each whole number that is there."""
        held = self._coerce_int_slot(cpp, node, cpp_type, value_is_double=value_is_double)
        if held != cpp:
            there = cpp_type == "int64_t" and self._loop_slot_is_there(node, cpp_type)
            return f"({cpp_type}){cpp}" if there else held
        if (cpp_type not in NA_PRESERVING_INT_TYPES
                or self._INTEGRAL_CPP_TEXT.match(cpp)
                or not any(isinstance(part, Identifier)
                           and part.name in self._known_declarations
                           and self._slot_scalar_cpp_type(self._storage_name(part)) == "double"
                           for part, _depth in iter_ast_nodes(node))):
            return held
        return f"({cpp_type}){cpp}"

    def _loop_slot_is_there(self, node, cpp_type: str) -> bool:
        """Whether ``node``, the start, the end or the step of a counted loop,
        always is a whole number with room in ``cpp_type``: a cast is enough
        for it, and no pass asks whether it is missing."""
        owner = self._func_info_map.get(getattr(self, "_active_func_name", "") or "")
        room, found = self._int_range_of_type(cpp_type), self._int_range(node, owner)
        return (room is not None and found is not None
                and room[0] <= found[0] and found[1] <= room[1]
                and not self._can_be(self._NOT_WHOLE, node, owner))

    def _int_range_of_type(self, cpp_type: str | None) -> tuple[int, int] | None:
        """What a whole number of this C++ type counts with, None for other types."""
        return {"int": self._INT32_RANGE, "int64_t": self._EXACT_RANGE}.get(cpp_type)

    def _int_range_of_member(self, node: MemberAccess, owner_info) -> tuple[int, int] | None:
        """``_int_range`` of a field of an object or of a built-in member."""
        type_name = self._udt_receiver_type_name(node.object, owner_info)
        if type_name is None:
            if self._expr_is_int64_builtin(node):
                return self._TIME_RANGE
            namespace, _, name = member_path(node).rpartition(".")
            return (self._INT32_RANGE if sigs.get_variable_type(namespace, name) == PineType.INT
                    else None)
        field = type_name, node.member
        if (self._udt_field_type_specs.get(type_name) or {}).get(
                node.member) != TypeSpec.primitive("int"):
            return self._TIME_RANGE if field == ("chart.point", "time") else None
        writes = getattr(self, "_udt_int_field_writes", None)
        if writes is None:
            # Asked while the writes are still being collected.
            return self._EXACT_RANGE
        # A field nothing is written to is na.
        return self._int_range_of_values(
            ("field", *field), writes.get(field) or [(NaLiteral(), None)], self._INT32_RANGE)

    def _int_range_of_call(self, node: FuncCall, owner_info) -> tuple[int, int] | None:
        """``_int_range`` of a call."""
        within = partial(self._int_range, owner_info=owner_info)
        func_name, namespace = self._resolve_callee(node.callee)
        if (namespace, func_name) == ("request", "security"):
            return within(self._security_payload_node(node))
        called = [info for info, _bound in self._wide_callable_args(node)]
        if called:
            # A function has the values its last lines leave, whoever calls it.
            # One that gives a whole number here can give another call a float.
            # Where it does both here, by the copies of the function around it,
            # 32 bits may not hold the float.
            results = []
            for info in called:
                given = self._result_types(info, node, owner_info)
                held = (None if PineType.INT not in given
                        else self._INT32_RANGE if len(given) == 1 else self._EXACT_RANGE)
                results.append(self._int_range_of_values(
                    ("result", id(info.node), held),
                    [(value, info) for value in _last_values(info.node)], held))
            return self._joined_int_range(results)
        if (namespace, func_name) == (None, "int"):
            found = self._joined_int_range(
                [(0, 0), *map(within, (*node.args, *node.kwargs.values()))])
            return found or self._EXACT_RANGE
        if self._input_scalar_family(node, func_name, namespace) == "int":
            return self._int_range_of_input(node, func_name, namespace)
        if self._expr_is_int64_builtin(node) or self._reads_drawn_time(node):
            return self._TIME_RANGE
        if getattr(node.callee, "member", None) in DRAWING_X_GETTERS:
            # The number of a bar: the script places no drawing by time.
            return -self._MOST_COUNTED, self._MOST_COUNTED
        if self._is_int_valued_math_call(node):
            # Rounded either way, a number stays between two whole ones. One
            # without such a bound counts like any float made whole.
            low, high = self._EXACT_RANGE
            found = within(node.args[0])
            return (found if found is not None and low <= found[0] and found[1] <= high
                    else self._EXACT_RANGE)
        function = sigs.get_intrinsic(namespace, func_name)
        form = None if function is None else sigs.resolve_overload(
            function, len(node.args) + len(node.kwargs))
        if form is not None and form.type_of:
            given = [within(value) for _, value in deciding_arguments(function, form, node)]
            if namespace == "math" and func_name in ("min", "max") and None not in given:
                # Missing where one of them is.
                pick = min if func_name == "min" else max
                return pick(low for low, _high in given), pick(high for _low, high in given)
            # Its result is one of these arguments, or made of their values.
            # ``nz`` gives 0 for a missing one.
            found = self._joined_int_range([(0, 0), *given])
            if found is None:
                return None
            if func_name == "abs":
                return 0, max(-found[0], found[1])
            if func_name in ("change", "range"):
                # How far two of the values lie apart.
                return found[0] - found[1], found[1] - found[0]
            return found
        return self._int_range_of_reading(node, func_name, namespace, owner_info)

    @staticmethod
    def _collection_read_receiver(call: FuncCall):
        """What a method of an array, a map or a matrix is called on, if this
        is one: the first argument of ``array.get(a, 0)``, the name before the
        dot of ``a.get(0)``."""
        if not isinstance(call.callee, MemberAccess):
            return None
        if ValueBindings.namespace_name(call.callee.object) in ("array", "map", "matrix"):
            return call.args[0] if call.args else call.kwargs.get("id")
        return call.callee.object

    def _int_range_of_reading(self, node: FuncCall, func_name, namespace,
                              owner_info) -> tuple[int, int] | None:
        """``_int_range`` of what a collection or the engine hands over."""
        if self._is_color_value(node) or (namespace, func_name) == ("input", "color"):
            # C++ keeps a color in a whole number, but it is none.
            return None
        holder = None
        receiver = self._collection_read_receiver(node)
        if receiver is not None:
            specs = {}
            if owner_info is not None and owner_info.node is not None:
                specs.update(zip(owner_info.node.params, owner_info.param_type_specs or ()))
                specs.update(self._func_collection_types.get(owner_info.name, {}))
            holder = self._map_effect_type_spec(receiver, specs)
        if holder is not None and holder.kind in ("array", "map", "matrix"):
            result = sigs.method_result(holder.kind, func_name)
            if result == TypeSpec.primitive("int"):
                # How many there are, or the place of one: -1 where there is none.
                return -1, self._MOST_COUNTED
            held = self._held_type_spec(holder)
            if func_name in self._WIDE_ARRAY_ELEMENT_READS:
                if not is_number_type(held):
                    return None
                if (held == TypeSpec.primitive("int64")
                        or holder.kind == "array" and self._holds_wide_elements(receiver)):
                    return self._int_range_of_elements()
                return self._int_range_of_type(self._type_spec_to_cpp(held))
            if (result in (sigs.NUMBER, sigs.MEAN)
                    and held in (TypeSpec.primitive("int"), TypeSpec.primitive("int64"))):
                # A sum of elements, or another number made of them.
                return self._EXACT_RANGE
        found = self._int_range_of_type(self._infer_type(node))
        if found is None and sigs.get_return_type(
                namespace, func_name, len(node.args)) == PineType.INT:
            found = self._INT32_RANGE
        return found

    def _int_range_of_elements(self) -> tuple[int, int]:
        """What an element of 64 bits counts with: any number of 32 bits, and
        any that is written to one. All elements have one place (``_ELEMENT``)."""
        values = getattr(self, "_element_values", None)
        if values is None:
            # The writes aren't known, or a matrix was calculated.
            return self._EXACT_RANGE
        found = self._int_range_of_values(self._ELEMENT, values, self._INT32_RANGE)
        size = max(-found[0], found[1], self._INT32_RANGE[1])
        return -size, size

    def _int_range_of_input(self, call: FuncCall, func_name, namespace) -> tuple[int, int]:
        """What a setting can be: its default and its ``options``, or its
        default and all from ``minval`` to ``maxval``. An end that isn't
        stated is the end of 32 bits: the engine stops a run on a typed number
        beyond the C++ type of its input. Where the default or the other end
        needs 64 bits, the input takes any number of 64 bits, and this end counts
        with ``_EXACT_RANGE``."""
        names, values = self._merged_args(call, func_name, namespace)
        given = {**dict(zip(names or (), values)), **call.kwargs}

        def known(node):
            if node is None:
                return None
            # An input is a top-level declaration: a named constant is read
            # there, whichever callable is being emitted.
            value = self._pure_int_literal_value(node, global_scope=True)
            return (value, value) if value is not None else self._int_range(node)

        options = getattr(given.get("options"), "elements", None)
        stated = [known(given.get("minval")), known(given.get("maxval"))]
        if options:
            ends = [known(option) or self._INT32_RANGE for option in options]
        else:
            ends = [end or (limit, limit) for end, limit in zip(stated, self._INT32_RANGE)]
        found = self._joined_int_range([known(given.get("defval")) or ends[0], *ends])
        if options or self._fits_int32(found):
            return found
        low, high = self._EXACT_RANGE
        return (found[0] if stated[0] else min(low, found[0]),
                found[1] if stated[1] else max(high, found[1]))

    def _may_leave_int32(self, node, owner_info=None) -> bool:
        """Whether ``node`` is a whole number 32 bits may not hold."""
        found = self._int_range(node, owner_info)
        return found is not None and not self._fits_int32(found)

    def _held_in_64_bits(self, node, owner_info) -> bool:
        """Whether 32 bits may not hold what the C++ of ``node`` holds. That of
        a name holds all that the name can be, however little of it a condition
        leaves where it is read."""
        if self._may_leave_int32(node, owner_info):
            return True
        if not isinstance(node, Identifier):
            return False
        loop = self.ctx.identifier_binding_nodes.get(id(node))
        counts = (isinstance(loop, ForStmt)
                  and self.ctx.for_counter_types.get(id(loop.start)) != PineType.FLOAT)
        if not counts and not self._read_conditions().at(node):
            return False
        owner_info = owner_info or self._int_value_owners.get(id(node))
        with self._int_width_scan():
            if counts:
                return self._counts_in_64_bits(loop, owner_info)
            found = self._int_range_of_name(node, owner_info)
        return found is not None and not self._fits_int32(found)

    def _int_arith_leaves_int32(self, node, owner_info=None) -> bool:
        """Whether ``node`` is a ``+ - *`` of two whole numbers known to fit
        in 32 bits whose own value may not. C++ would work it out in 32 bits,
        so it is written in 64 (``_wide_int_operand``)."""
        return (isinstance(node, BinOp) and node.op in ("+", "-", "*")
                and self._may_leave_int32(node, owner_info)
                and self._fits_int32(self._int_range(node.left, owner_info))
                and self._fits_int32(self._int_range(node.right, owner_info)))

    def _mean_adds_doubles(self, numbers) -> bool:
        """Whether ``math.avg`` adds these as doubles: more than two of them,
        or two whole numbers whose sum 32 bits may not hold."""
        if len(numbers) != 2:
            return True
        owner = self._func_info_map.get(getattr(self, "_active_func_name", "") or "")
        return self._int_arith_leaves_int32(
            BinOp(left=numbers[0], op="+", right=numbers[1]), owner)

    def _leaves_exact_range(self, node, owner_info=None) -> bool:
        """Whether ``node`` is a whole number that isn't known to stay below 2
        to the 53rd. TradingView's whole numbers are doubles, recorded with
        ``seed := (seed * 1103515245 + 12345) % 2147483648``: every sum, every
        difference and every product is rounded to 53 bits, and none ends at
        64. Below that border a double and a whole number of C++ are equal, so
        a number that is known to stay there keeps its C++ type. Any other is
        written as a double, and so are the places it is stored in
        (``_plan_index_int_reads``)."""
        found = self._int_range(node, owner_info)
        low, high = self._EXACT_RANGE
        return found is not None and not (low <= found[0] and found[1] <= high)

    def _int_operation_is_double(self, node) -> bool:
        """Whether ``node`` is a ``+ - *`` of whole numbers that is worked out
        in binary64 (``_leaves_exact_range``), or a sign or a product whose
        zero keeps its minus sign (``_plan_minus_zeros``). A remainder and a
        rounded number can have that zero, too, but are doubles as they are
        written."""
        if id(node) in self._minus_zeros:
            return isinstance(node, (UnaryOp, BinOp)) and node.op != "%"
        if not isinstance(node, BinOp) or node.op not in ("+", "-", "*"):
            return False
        owner = self._func_info_map.get(getattr(self, "_active_func_name", "") or "")
        return self._leaves_exact_range(node, owner)

    def _wide_int_operand(self, node, left: str, right: str, is_double) -> str:
        """``left``, the C++ of the first operand of ``node``, in 64 bits where
        both are written in 32 and the value may not fit in them.
        ``is_double(side)`` says that a side is written as a double. Whole
        numbers written out are folded (``_fold_int32_overflow_cpp``)."""
        owner = self._func_info_map.get(getattr(self, "_active_func_name", "") or "")
        if (self._int_arith_leaves_int32(node, owner)
                and self._fold_int32_overflow_cpp(node.op, left, right) is None
                and not any(is_double(side) or self._infer_type(side) == "int64_t"
                            for side in (node.left, node.right))):
            return f"static_cast<int64_t>({left})"
        return left

    def _assigned_value(self, node: Assignment):
        """What the assignment ``node`` stores: ``x + y`` for ``x += y``."""
        if node.op in (":=", "="):
            return node.value
        operations = self.__dict__.setdefault("_assigned_operations", {})
        if id(node) not in operations:
            operations[id(node)] = node, BinOp(
                left=node.target, op=node.op[0], right=node.value, loc=node.loc)
        return operations[id(node)][1]

    @contextlib.contextmanager
    def _int_width_scan(self):
        """The scope of a whole-script width cache computation: names resolve
        against the scanned code's owner, not the callable being emitted."""
        self._int_width_scan_depth = getattr(self, "_int_width_scan_depth", 0) + 1
        try:
            yield
        finally:
            self._int_width_scan_depth -= 1

    def _forget_int_widths(self) -> None:
        """Forget the widths worked out so far: the storage they rest on has
        grown."""
        for name in ("_wide_int_provenance_cache", "_wide_udt_int_field_cache"):
            self.__dict__.pop(name, None)
        self._int_ranges = {}

    @contextlib.contextmanager
    def _unplanned_int_widths(self):
        """The scope of width questions asked before the script's slots have
        their types. The cached answers stay as they were: the type of a
        tuple's name is not known yet (``_plain_member_types``). The ranges
        are asked again: what an element can be is known only then."""
        names = ("_wide_int_provenance_cache", "_wide_udt_int_field_cache")
        saved = {name: self.__dict__.get(name) for name in names}
        self._int_ranges, self._int_range_users = {}, {}
        yield
        self.__dict__.update(saved)
        self._int_ranges, self._int_range_users = {}, {}

    def _is_fixed_number(self, node) -> bool:
        """A read of a constant, not an input default or a later assignment."""
        return (isinstance(node, Identifier)
                and node.name in self._known_declarations
                and node.name not in self._input_backed_vars
                and not self._known_var_is_lexically_shadowed(node.name))

    def _integer_na_operand(self, node) -> bool:
        """Whether the C++ of ``node`` is a whole number that a mark stands
        in for where it is missing. Only a color is one, and a value that is a
        color in another call of its function. Every other number that can be
        missing is a double (``_missing_number``)."""
        if (node is None
                # Pine bools can occupy legacy numeric storage. That storage
                # does not give them an integer missing-value sentinel.
                or self._text_type(node) not in ("int", "int64_t", "double")
                or self._emitted_value_is_double(node)):
            return False
        owner = self._func_info_map.get(getattr(self, "_active_func_name", "") or "")
        return self._can_be(self._NO_NUMBER, node, owner)

    def _is_array_namespace(self, node, name: str = "array") -> bool:
        """Whether this ``array`` (or ``name``) names the built-in namespace, not a value."""
        bindings = self.ctx.identifier_decl_bindings
        return (node.name == name and bindings.get(id(node)) is None
                and ValueBindings.declaration_of(node) is None)

    @staticmethod
    def _tuple_slot_types(cpp_type: str | None) -> list[str]:
        """Split an emitted tuple's element types, retaining nested templates."""
        if not cpp_type or not cpp_type.startswith("std::tuple<"):
            return []
        result, start, depth = [], len("std::tuple<"), 0
        for index in range(start, len(cpp_type) - 1):
            token = cpp_type[index]
            if token == "<":
                depth += 1
            elif token == ">":
                depth -= 1
            elif token == "," and depth == 0:
                result.append(cpp_type[start:index].strip())
                start = index + 1
        result.append(cpp_type[start:-1].strip())
        return result

    @staticmethod
    def _int_boundary_body_calls(body):
        """Full syntax calls and whether the partition still proves their owner.

        Bodies are partitioned by callable before this walk. A nested callable
        is not owned by that partition: retain its calls as unproved actuals,
        rather than borrowing an enclosing parameter or guessing global scope.
        """
        for stmt in body:
            unproved_depth = None
            for node, depth in iter_ast_nodes(stmt):
                if unproved_depth is not None and depth <= unproved_depth:
                    unproved_depth = None
                if isinstance(node, (FuncDef, MethodDef)):
                    if unproved_depth is None:
                        unproved_depth = depth
                elif isinstance(node, FuncCall):
                    yield node, unproved_depth is None

    def _int_boundary_inputs(self):
        """Actuals and array writes, keyed by parameter or declaration identity."""
        cached = getattr(self, "_int_boundary_inputs_cache", None)
        if cached is not None:
            return cached
        parameters, arrays = {}, {}
        bodies = [(None, [stmt for stmt in self.ctx.ast.body
                          if not isinstance(stmt, (FuncDef, MethodDef))], True)]
        bodies.extend((info, info.node.body, True) for info in self.ctx.func_infos
                      if info.node is not None)
        # Defaults are syntax stored in annotations, outside iter_ast_nodes.
        # Include nested and unanalyzed callables, and synthetic analyzed copies.
        roots = [self.ctx.ast, *(info.node for info in self.ctx.func_infos
                                if info.node is not None)]
        defaults, seen_defaults = [], set()
        while roots:
            for node, _depth in iter_ast_nodes(roots.pop()):
                if not isinstance(node, (FuncDef, MethodDef)):
                    continue
                for default in (node.annotations or {}).get("param_defaults", ()):
                    if (isinstance(default, ASTNode)
                            and id(default) not in seen_defaults):
                        seen_defaults.add(id(default))
                        defaults.append(default)
                        roots.append(default)
        # A body partition does not prove a default's binding owner. Record
        # unknown actuals rather than borrow an enclosing callable or global.
        bodies.append((None, defaults, False))
        for owner, body, partition_proved in bodies:
            for call, owner_proved in self._int_boundary_body_calls(body):
                owner_proved = owner_proved and partition_proved
                for info, bound in self._possible_callable_args(call):
                    for index, value in bound:
                        if isinstance(call.callee, MemberAccess):
                            # A method's receiver occupies parameter zero;
                            # its written arguments start at parameter one.
                            # Keep their integer provenance just as for a
                            # plain call, including keyword-bound actuals.
                            written = (
                                index == 0 or index - 1 < len(call.args)
                                or info.node.params[index] in call.kwargs)
                        else:
                            written = (
                                index < len(call.args)
                                or info.node.params[index] in call.kwargs)
                        parameters.setdefault((info.name, index), []).append(
                            (value, owner, written) if owner_proved
                            else (None, None, written))
                pair = self._array_receiver_and_value(call)
                if pair is None:
                    continue
                _name, namespace = self._resolve_callee(call.callee)
                receiver = (
                    (call.args[0] if call.args else call.kwargs.get("id"))
                    if namespace == "array" else call.callee.object)
                if owner_proved:
                    binding = self._int_value_binding(receiver, owner)
                else:
                    # Only an exact declaration receipt can identify a write
                    # across an unproved owner. Its value proves no width or
                    # presence; do not resolve it in the enclosing scope.
                    declaration = self.ctx.identifier_decl_bindings.get(id(receiver))
                    binding = (declaration, ()) if declaration is not None else None
                if binding is not None:
                    arrays.setdefault(binding[0], []).append(
                        (pair[1], owner) if owner_proved else (None, None))
        self._int_boundary_inputs_cache = parameters, arrays
        return parameters, arrays

    def _wide_value_arithmetic_cpp(self, node, left, right):
        """A sum, a difference or a product of two C++ integers that may
        leave 53 bits (``_int_operation_is_double``), worked out as TradingView
        does: 9007199254741009 - 9007199254740992 gives 16 there, not 17. An
        integer na never becomes finite."""
        return (f"[&]() -> double {{ auto _pf_wide_l = ({left}); "
                f"auto _pf_wide_r = ({right}); "
                f"return (is_na(_pf_wide_l) || is_na(_pf_wide_r)) "
                f"? na<double>() : (static_cast<double>(_pf_wide_l) {node.op} "
                f"static_cast<double>(_pf_wide_r)); }}()")

    def _holds_na_aware_wide_double(self, expr) -> bool:
        """Whether ``expr`` holds such a double-valued operation: an integer
        store of it narrows na-preserving (quirk 9), not implicitly."""
        return expr is not None and any(
            self._int_operation_is_double(sub) for sub, _depth in iter_ast_nodes(expr))

    def _holds_wide_int_constant(self, expr) -> bool:
        """Whether ``expr`` is, or selects, an int constant past int32
        (``3000000000``, ``c ? 0 : 400 * 7200000``): the slot holding its
        value -- a tuple element, a function's or method's result -- is
        ``int64_t``. Only that slot: the width does not travel through the
        spelling-keyed provenance (``_wide_int_provenance``)."""
        if isinstance(expr, ExprStmt):
            expr = expr.expr
        if isinstance(expr, NumberLiteral):
            return (type(expr.value) is int
                    and not self._int_fits_int32(expr.value))
        if isinstance(expr, (BinOp, UnaryOp)):
            return self._literal_overflows_int32(expr)
        if isinstance(expr, Ternary):
            return (self._holds_wide_int_constant(expr.true_val)
                    or self._holds_wide_int_constant(expr.false_val))
        return False

    def _narrow_int_store(self, cpp_val: str, value_node) -> str:
        """``cpp_val`` as it is stored into a 32-bit ``int`` element of an array.

        A 64-bit constant or provenance narrows na-preserving (quirk 9), and so
        does an int the emission holds as a ``double`` (``_emitted_value_is_double``:
        an int that can be na is declared one, its NaN being the na). None
        may cross implicitly: a double NaN converted to ``int`` is undefined
        (``na_preserving_int_cast``: 0 on aarch64, 0 or INT_MIN on x86-64 by
        optimization level) and the 64-bit na becomes 0, where Pine stores na.
        Every other value keeps its spelling, so a store of a present int is
        byte for byte what it was."""
        cpp_val = self._index_int_in_slot(value_node, cpp_val)
        if (self._holds_wide_int_constant(value_node)
                or self._expr_returns_wide_int(value_node, None, set(), None)):
            return na_preserving_int_cast(cpp_val, "int")
        return self._coerce_raw_slot(cpp_val, value_node, "int")

    def _nz_default_is_double(self, node) -> bool:
        """Whether only the 0.0 of an ``nz(x)`` makes ``node`` a C++ double.

        ``nz(x)`` of a whole number is written with that default, and an
        ``int`` slot narrows the value by itself. Braces don't.
        """
        if self._emitted_value_is_double(node):
            return False
        if isinstance(node, (UnaryOp, BinOp, Ternary)):
            return emitted_operator_is_double(
                node, self._nz_default_is_double, self._infer_type)
        return (isinstance(node, FuncCall) and len(node.args) == 1
                and self._resolve_callee(node.callee) == ("nz", None))

    def _widen_int_slot(self, cpp_type: str, expr, owner_info=None) -> str:
        """``int64_t`` for an ``int`` slot ``expr`` gives a 64-bit value."""
        if cpp_type == "int" and (
                self._holds_wide_int_constant(expr)
                or self._expr_returns_wide_int(expr, owner_info, set(), None)):
            return "int64_t"
        return cpp_type

    def _udt_receiver_type_name(self, receiver, owner_info=None) -> str | None:
        """The user type of a field read's receiver: a method's own receiver
        parameter by its declared type, anything else by its TypeSpec."""
        owner_node = getattr(owner_info, "node", None)
        if (owner_node is not None
                and isinstance(receiver, Identifier)
                and receiver.name in owner_node.params):
            specs = list(getattr(owner_info, "param_type_specs", ()) or ())
            index = owner_node.params.index(receiver.name)
            return (method_receiver_type_name(
                        specs[index] if index < len(specs) else None)
                    or (getattr(owner_info, "udt_type_name", None)
                        if index == 0 else None))
        # The width of a field is asked for by the scans of the script and by
        # the emission of a function or a loop. Both type its receiver as a
        # scan does, by declaration. None tells that this can't be resolved.
        spec = self._scanned_type_spec(receiver)
        if spec is not None and spec.kind == "udt":
            return spec.name
        return None

    def _may_be_field(self, node: MemberAccess, owner, field: tuple[str, str]) -> bool:
        """Whether ``node`` can be ``field``, a type's name and a field's. The
        second name of a parameter without a type has no type to go by: it can
        be an object of each type with such a field."""
        return field[1] == node.member and (
            self.ctx.field_receiver_types.get(id(node))
            or self._udt_receiver_type_name(node.object, owner)) in (None, field[0])

    def _scanned_type_spec(self, node) -> TypeSpec | None:
        """The type of ``node`` outside of the function and the loop it stands
        in, None when it can't be resolved there."""
        try:
            with self._int_width_scan():
                return self._type_spec_from_expr(node)
        except Exception as exc:
            if getattr(exc, "limit", False):
                raise
            return None

    def _declared_type_spec(self, node: Identifier) -> TypeSpec | None:
        """The type the analyzer gave the declaration ``node`` reads: a
        variable, a name of a tuple or a loop, or a parameter. None when it
        gave none, or several."""
        return self._declared_types().get(
            self._assignment_binding(node) or self._field_owner_binding(node))

    def _declared_types(self) -> dict[tuple, TypeSpec | None]:
        """The types of ``_declared_type_spec`` by declaration and name."""
        specs = getattr(self, "_declared_type_specs", None)
        if specs is None:
            specs = self._declared_type_specs = {}
            declared = [
                ((getattr(sym, "_pf_decl_node_id", None),
                  getattr(sym, "_pf_decl_binding_name", spelling)), sym.type_spec)
                for scope in self.ctx.symbols.all_scopes
                for spelling, sym in scope.symbols.items()
            ]
            for info in self.ctx.func_infos:
                declared.extend(zip(self._parameter_keys(info), info.param_type_specs))
            for key, spec in declared:
                if key[0] is not None and spec is not None:
                    specs[key] = spec if specs.get(key, spec) == spec else None
        return specs

    @staticmethod
    def _parameter_keys(info) -> list[tuple[str, str]]:
        """The keys of a function's parameters in ``_declared_types``: each is
        known by the scope of its function, or of its method ``Type.name``."""
        scope = (f"method_{'_'.join(info.name.rsplit('.', 1))}"
                 if "." in info.name else f"func_{info.name}")
        return [(scope, name) for name in getattr(info.node, "params", ())]

    def _parameter_collections(self) -> dict[tuple, tuple[TypeSpec, ...]]:
        """All types that the calls hand a parameter, by its key in
        ``_declared_types``, where they are several and an array, a map or a
        matrix is among them. The analyzer keeps that of the first call."""
        found = getattr(self, "_parameter_collection_types", None)
        if found is None:
            found = self._parameter_collection_types = {}
            ctx, handed = self.ctx, {}
            calls = [(name, specs)
                     for (name, _site), specs in ctx.func_callsite_param_specs.items()]
            for (_owner, _types, call), specs in ctx.func_value_call_edges.items():
                name, _site = ctx.func_call_cs_map.get(
                    call, (ctx.func_inherited_call_names.get(call), None))
                calls.append((name, specs))
            for name, specs in calls:
                for index, spec in enumerate(specs):
                    if spec is not None:
                        handed.setdefault((name, index), {})[spec] = None
            for info in ctx.func_infos:
                for index, key in enumerate(self._parameter_keys(info)):
                    types = tuple(handed.get((info.name, index), ()))
                    if len(types) > 1 and any(
                            spec.kind in ("array", "map", "matrix") for spec in types):
                        found[key] = types
        return found

    def _wide_udt_int_fields(self) -> set[tuple[str, str]]:
        """``(type, field)`` of the UDT ``int`` fields holding a 64-bit value:
        a default or a write (``T.new(...)``, ``obj.field := v``) that is a
        constant past int32 or a wide value (``_expr_returns_wide_int``).
        The field is ``int64_t`` storage already; its reads carry the width
        (``method big(U this) => this.v * 2`` over ``int v = 3000000000``
        is 6000000000 on TradingView). Iterated to a fixpoint and cached."""
        cached = getattr(self, "_wide_udt_int_field_cache", None)
        if cached is not None:
            return cached
        fields: set[tuple[str, str]] = set()
        self._wide_udt_int_field_cache = fields
        udt_defs = getattr(self, "_udt_defs", {}) or {}
        int_fields = {
            (type_name, field.name): index
            for type_name, decl_fields in udt_defs.items()
            for index, field in enumerate(decl_fields or ())
            if getattr(field, "type_name", "") == "int"
        }
        if not int_fields:
            return fields
        writes: list = []
        for (type_name, name), index in int_fields.items():
            default = udt_defs[type_name][index].default
            if (type_name, name) in self._udt_implicit_na_fields:
                # All omissions supply the same value, in any caller's scope.
                default = NaLiteral()
            if default is not None:
                writes.append(((type_name, name), default, None))

        def collect(node, owner) -> None:
            if (isinstance(node, FuncCall)
                    and isinstance(node.callee, MemberAccess)
                    and isinstance(node.callee.object, Identifier)
                    and node.callee.member == "new"
                    and node.callee.object.name in udt_defs):
                type_name = node.callee.object.name
                names = [f.name for f in udt_defs[type_name] or ()]
                bound = list(zip(names, node.args))
                bound += [(key, value) for key, value in node.kwargs.items()
                          if key in names]
                for name, value in bound:
                    if (type_name, name) in int_fields:
                        writes.append(((type_name, name), value, owner))
            elif (isinstance(node, Assignment)
                    and isinstance(node.target, MemberAccess)):
                writes.extend((field, self._assigned_value(node), owner) for field in int_fields
                              if self._may_be_field(node.target, owner, field))

        for info in getattr(self.ctx, "func_infos", ()):
            node = getattr(info, "node", None)
            if node is not None:
                for child in self._walk_ast_list(node.body):
                    collect(child, info)
        ast = getattr(self.ctx, "ast", None)
        for stmt in getattr(ast, "body", None) or ():
            if isinstance(stmt, (FuncDef, MethodDef)):
                continue
            for child in self._walk_ast(stmt):
                collect(child, None)
        # The same by field, for each question about one (``_int_range_of_member``).
        self._udt_int_field_writes = {}
        for field, value, owner in writes:
            self._udt_int_field_writes.setdefault(field, []).append((value, owner))
        self._wide_udt_int_field_scanning = True
        try:
            changed = True
            with self._int_width_scan():
                while changed:
                    changed = False
                    for key, value, owner in writes:
                        if key not in fields and (
                                self._holds_wide_int_constant(value)
                                or self._expr_returns_wide_int(value, owner, set(), None)):
                            fields.add(key)
                            changed = True
        finally:
            self._wide_udt_int_field_scanning = False
        return fields

    def _array_receiver_and_value(self, call):
        """``(receiver_name, value_node)`` of an element-writing array call in
        either form (``array.push(a, v)`` / ``a.push(v)``), else ``None``."""
        if not isinstance(call, FuncCall):
            return None
        func_name, namespace = self._resolve_callee(call.callee)
        if func_name not in self._ARRAY_ELEMENT_WRITERS:
            return None
        functional_idx, method_idx = self._ARRAY_ELEMENT_WRITERS[func_name]
        if namespace == "array":
            receiver = call.args[0] if call.args else call.kwargs.get("id")
            value = (call.args[functional_idx]
                     if len(call.args) > functional_idx
                     else call.kwargs.get("value"))
        elif (isinstance(call.callee, MemberAccess)
              and isinstance(call.callee.object, Identifier)):
            receiver = call.callee.object
            value = (call.args[method_idx]
                     if len(call.args) > method_idx
                     else call.kwargs.get("value"))
        else:
            return None
        if not isinstance(receiver, Identifier) or value is None:
            return None
        return receiver.name, value

    def _wide_int_array_names(self) -> set[str]:
        """Names of int arrays that hold a wide integer: one that receives an
        epoch-millisecond value (``time``, ``time_close``, ``timestamp(...)``,
        a wide callable result, ...) through ``array.push`` / ``unshift`` /
        ``set`` / ``insert`` / ``fill``, or is built by ``array.new_int`` /
        ``array.new<int>`` / ``array.from`` from one. Their element type is
        ``int64_t`` (TypeSpec primitive ``int64``): Pine's ``int`` holds the
        epoch, ``std::vector<int>`` truncates it. Cached on the instance.

        The fallback for reads without a planned declaration uses the same
        element width as the connected storage plan."""
        cached = getattr(self, "_wide_int_array_cache", None)
        if cached is not None:
            return cached
        # The scan below asks ``_expr_returns_wide_int``, whose receiver typing
        # resolves collection specs through ``_collection_spec_for_name`` and so
        # back here: publish the (growing) set first so the recursion reads the
        # partial answer instead of re-entering, then iterate to the fixpoint so
        # an array filled from another wide array's elements widens too.
        names: set[str] = set()
        self._wide_int_array_cache = names

        def scan(nodes, owner_info):
            for child in nodes:
                if isinstance(child, FuncCall):
                    pair = self._array_receiver_and_value(child)
                    if (pair is not None
                            and self._widen_int_slot("int", pair[1], owner_info) == "int64_t"):
                        names.add(pair[0])
                    continue
                target = None
                value = None
                if isinstance(child, VarDecl):
                    target, value = child.name, child.value
                elif (isinstance(child, Assignment)
                      and isinstance(child.target, Identifier)):
                    target, value = child.target.name, child.value
                if target is None or not isinstance(value, FuncCall):
                    continue
                fn, ns = self._resolve_callee(value.callee)
                if ns != "array":
                    continue
                candidates = []
                if fn in ("new_int", "new"):
                    if fn == "new":
                        targs = (self._template_args_from_call(value)
                                 if hasattr(value, "annotations") else [])
                        if not targs or targs[0] != "int":
                            continue
                    if len(value.args) > 1:
                        candidates.append(value.args[1])
                    if "initial_value" in value.kwargs:
                        candidates.append(value.kwargs["initial_value"])
                elif fn == "from":
                    candidates = list(value.args)
                if any(self._widen_int_slot("int", c, owner_info) == "int64_t"
                       for c in candidates):
                    names.add(target)

        ast = getattr(self.ctx, "ast", None)
        with self._int_width_scan():
            for _round in range(8):
                before = len(names)
                if ast is not None:
                    scan(self._walk_ast(ast), None)
                for info in getattr(self.ctx, "func_infos", ()):
                    node = getattr(info, "node", None)
                    if node is not None:
                        scan(self._walk_ast_list(node.body), info)
                if len(names) == before:
                    break
                self._int_ranges = {}
        return names

    def _holds_wide_elements(self, holder) -> bool:
        """Whether ``holder`` is an array, a map or a matrix that holds whole
        numbers of 64 bits."""
        plan = getattr(self, "_array_widths", None)
        if plan is not None and not plan.wide.isdisjoint(
                plan.nodes.get(id(holder), ())):
            return True
        with self._int_width_scan():
            # The names of another function have the types of their declarations.
            spec = self._type_spec_from_expr(holder)
        return ((spec is not None and spec.kind in ("array", "map", "matrix")
                 and self._held_type_spec(spec) == TypeSpec.primitive("int64"))
                or (isinstance(holder, Identifier)
                    and (plan is None or id(holder) not in plan.nodes)
                    and holder.name in self._wide_int_array_names()))

    def _widen_array_spec_for_name(self, name, spec):
        """Use the storage chosen for a Pine int array, including request results."""
        plan = getattr(self, "_array_widths", None)
        owner = getattr(self, "_active_func_name", None) or ""
        storage = plan.names.get((owner, name), ()) if plan is not None else ()
        if plan is not None:
            if plan.element_type(storage):
                # The plan resolves Pine integer expressions before lexical
                # loop scopes unwind; a captured float fallback is not a
                # competing element type for that same constructor.
                spec = plan.name_specs.get((owner, name), spec)
            return plan.widen(spec, storage)
        if (spec is None or spec.kind != "array" or spec.element is None
                or spec.element.kind != "primitive"
                or spec.element.name != "int"):
            return spec
        if name in self._wide_int_array_names():
            return TypeSpec.array(TypeSpec.primitive("int64"))
        return spec

    def _array_param_spec(self, info, index, spec):
        plan = getattr(self, "_array_widths", None)
        if plan is None or info.node is None or index >= len(info.node.params):
            return spec
        return plan.widen(spec, {("name", info.name, info.node.params[index])})

    def _copy_param_specs(self, name):
        """The argument types of the body ``name``, if one path of calls alone
        runs it; those of the others go by their written call."""
        return self._func_instances.get(name, {}).get("param_specs")

    def _called_param_specs(self, call):
        """The same for the body that ``call`` runs."""
        return self._copy_param_specs(
            self._instance_dispatch.get((self._current_instance_name, id(call))))

    def _call_param_spec(self, info, index, site, given=None):
        """The type of parameter ``index`` in the body that call ``site`` runs
        (``given``: as in ``_copy_param_specs``). An untyped one has the type
        which that call hands over; numbers of two types are told apart by
        ``func_callsite_param_types``."""
        specs = getattr(info, "param_type_specs", ()) or ()
        declared = self.ctx.func_declared_param_type_specs.get(info.name, ())
        if given is None:
            given = self.ctx.func_callsite_param_specs.get((info.name, site), ())
        own = given[index] if index < len(given) else None
        learned = specs[index] if index < len(specs) else None
        kinds = self.ctx.func_callsite_param_types.get((info.name, site), ())
        if own is None and index < len(kinds) and kinds[index].value in SCALAR_TYPE_NAMES:
            # An argument that is worked out in the call.
            own = TypeSpec.primitive(kinds[index].value)
        if (own is not None and (index >= len(declared) or declared[index] is None)
                and any(spec is not None
                        and (spec.kind != "primitive"
                             or spec.name in ("string", "bool", "color"))
                        for spec in (own, learned))):
            return own
        return learned

    def _own_result_spec(self, info, call):
        """The type of the result that ``call`` has for itself, else None."""
        if info is None:
            return None
        copy = self._func_instances.get(
            self._instance_dispatch.get((self._current_instance_name, id(call))), {})
        return copy.get("return_spec") or getattr(
            self.ctx, "func_callsite_return_specs", {},
        ).get((info.name, self._callable_target_callsite_idx(info, call)))

    def _array_return_spec(self, info):
        spec = getattr(info, "return_type_spec", None)
        plan = getattr(self, "_array_widths", None)
        return (plan.widen(spec, {("return", info.name)})
                if plan is not None else spec)

    def _collection_spec_for_name_raw(self, name: str) -> TypeSpec | None:
        """Resolve collection metadata with lexical precedence.

        Source-ordered callable locals shadow loop bindings and parameters once
        their declaration has executed; before that point, loop/parameter
        bindings shadow top-level/on_bar state. The process-wide raw-name maps
        are retained for top-level compatibility, but no callable may infer a
        collection kind from a same-named sibling callable.
        """
        local_specs = getattr(self, "_current_func_collection_specs", {})
        if name in local_specs:
            return local_specs[name]
        # A scalar/UDT local still shadows a same-named top-level collection.
        # Returning None is semantically different from "not found locally": it
        # prevents legacy global kind registries from resurrecting the hidden
        # binding during member dispatch or alias analysis.
        if name in getattr(self, "_current_func_collection_shadows", set()):
            return None
        loop_specs = getattr(self, "_current_loop_var_specs", None)
        if loop_specs and name in loop_specs:
            return loop_specs[name]
        if name in getattr(self, "_current_loop_vars", set()):
            return None
        param_specs = getattr(self, "_current_func_param_specs", {})
        if name in param_specs:
            param_spec = param_specs[name]
            # Keep the established unresolved/untyped-parameter compatibility
            # route: scalar TypeSpecs inferred only from a call site did not
            # historically mask a same-named top-level collection registry.
            # Declared scalar/UDT parameters do shadow it, while inferred or
            # declared collection parameters always carry their exact kind.
            if (param_spec.kind in {"array", "map", "matrix", "udt"}
                    or name in getattr(
                        self, "_current_func_declared_param_names", set()
                    )):
                return param_spec
        # During callable emission this is the copy-on-write lexical overlay;
        # outside a callable it is the live top-level registry, including
        # aliases discovered by codegen after construction.
        return self._collection_types.get(name)

    def _collection_name_is_lexically_shadowed(self, name: str) -> bool:
        """Whether ``name`` is bound in the active callable/block scope.

        A ``None`` collection lookup alone cannot distinguish a real scalar or
        UDT tombstone from an absent name.  Callers that otherwise fall back to
        the analyzer's popped symbol table use this predicate to avoid
        resurrecting a hidden top-level collection. Untyped parameters retain
        their established compatibility path and are intentionally not tested
        here.
        """
        if name in getattr(self, "_current_loop_vars", set()):
            return True
        if name in getattr(self, "_current_func_collection_specs", {}):
            return True
        return name in getattr(self, "_current_func_collection_shadows", set())

    def _activate_callable_collection_binding(
        self, name: str, spec: TypeSpec | None
    ) -> None:
        """Install one callable-local binding after its declaration RHS.

        Every raw kind marker is removed first. A collection installs its exact
        TypeSpec; a scalar/UDT leaves a tombstone in the lexical shadow set.
        Function and block entry already established copy-on-write state, so
        this mutation is restored at the appropriate lexical boundary.
        """
        self._array_vars.discard(name)
        self._map_vars.discard(name)
        self._matrix_specs.pop(name, None)
        self._current_func_collection_specs.pop(name, None)
        self._collection_types.pop(name, None)
        self._current_func_collection_shadows.add(name)
        if spec is None or spec.kind not in {"array", "map", "matrix"}:
            return
        self._current_func_collection_specs[name] = spec
        self._collection_types[name] = spec
        if spec.kind == "array":
            self._array_vars.add(name)
        elif spec.kind == "map":
            self._map_vars.add(name)
        else:
            self._matrix_specs[name] = spec

    def _collection_receiver_expr(self, name: str) -> str:
        """C++ receiver for an active collection identifier."""
        pending = getattr(self, "_pending_decl_outer_alias", {})
        if name in pending:
            return pending[name]
        safe = self._safe_name(name)
        owner = getattr(self, "_active_func_name", None)
        exact = (
            self._func_var_storage_name(owner, name)
            if owner is not None
            else name
        )
        # Once an exact callable-local collection declaration has become
        # lexically active, its per-written-callsite variant must read the
        # same cloned member that its declaration-site initializer wrote.
        # Before the declaration, ``_current_func_collection_specs`` has no
        # entry, so an inherited same-named global still resolves normally.
        if (
            name in getattr(self, "_current_func_collection_specs", {})
            and safe in self._active_var_remap
        ):
            return self._active_var_remap[safe]
        # Preserve byte-identical output for every non-qualified callable.  A
        # qualified persistent array becomes visible through the raw lexical
        # spelling only after its VarDecl installs this active remap.
        if exact != name:
            return self._active_var_remap.get(safe, safe)
        # A plain var alias that holds a retained binding reads through the
        # handle, as its identifier lowering does (visit_expr._visit_ident).
        retained = getattr(self, "_retained_alias_plan", None)
        if (retained and name in retained.aliases
                and not self._known_var_is_lexically_shadowed(name)):
            return f"(*{safe})"
        return safe

    def _array_spec_for_name(self, name: str) -> TypeSpec:
        """Spec for ``array<...>`` variable ``name`` (falls back to array<float>)."""
        spec = self._collection_spec_for_name(name)
        if spec is not None and spec.kind == "array":
            return spec
        return TypeSpec.array(TypeSpec.primitive("float"))

    def _map_spec_for_name(self, name: str) -> TypeSpec:
        """Spec for ``map<...>`` variable ``name`` (falls back to map<string, float>)."""
        spec = self._collection_spec_for_name(name)
        if spec is not None and spec.kind == "map":
            return spec
        return TypeSpec.map(TypeSpec.primitive("string"), TypeSpec.primitive("float"))

    def _array_from_element_spec(self, node) -> TypeSpec | None:
        """Exact scalar element spec used only by ``array.from`` lowering.

        This intentionally does not make BinOp TypeSpecs globally visible:
        doing so changes unrelated float-band comparator output.  Collection
        construction needs the narrower fact so its vector type agrees with
        the analyzer-captured declaration type, including lexical loop binders.
        A primitive user-function result may have only the coarse ``PineType``
        slot populated; recover that exact scalar here rather than silently
        defaulting ``array.from(string_udf())`` to ``std::vector<double>``.
        """
        if isinstance(node, UnaryOp):
            if node.op == "not":
                return TypeSpec.primitive("bool")
            operand = self._array_from_element_spec(node.operand)
            if operand is not None and operand.kind == "primitive" and operand.name in ("int", "int64", "float"):
                return operand
            return None
        if isinstance(node, BinOp):
            left = self._array_from_element_spec(node.left)
            right = self._array_from_element_spec(node.right)
            if node.op in ("==", "!=", ">", "<", ">=", "<=", "and", "or"):
                return TypeSpec.primitive("bool")
            if (left is not None and right is not None
                    and left.kind == "primitive" and right.kind == "primitive"):
                if left.name == "string" or right.name == "string":
                    return TypeSpec.primitive("string")
                if node.op == "/" or left.name == "float" or right.name == "float":
                    return TypeSpec.primitive("float")
                if left.name in ("int", "int64") and right.name in ("int", "int64"):
                    if "int64" in (left.name, right.name):
                        return TypeSpec.primitive("int64")
                    return TypeSpec.primitive("int")
            return None
        if isinstance(node, FuncCall):
            func_name, namespace = self._resolve_callee(node.callee)
            if namespace is None and func_name in {"int", "float", "bool", "string"}:
                return TypeSpec.primitive(func_name)
            # An input of a bool, a text or a color, also ``input("a")``.
            asked = self._input_scalar_family(node, func_name, namespace)
            if asked is not None and (own := TypeSpec.primitive(asked)) in NOT_NUMBERS:
                return own
        if self._is_color_value(node):
            # A color is a packed-ARGB ``int64_t``: ``array.from(color.red,
            # color.new(c, 50))`` is ``std::vector<int64_t>``, which a
            # ``double`` vector cannot be braced from.
            return TypeSpec.primitive("color")
        value = self._value_of_own_variable(node)
        if value is not node:
            own = self._array_from_element_spec(value)
            if own is not None and own.kind == "primitive" and not is_number_type(own):
                return own
        spec = self._type_spec_from_expr(node)
        if spec is not None:
            return spec
        if isinstance(node, Identifier):
            # What this copy of the function was given for a parameter without
            # a type. A list of numbers has one type in every copy, whatever
            # each is given (``element_in_every_call``). A request writes the
            # lines of the function with what its own call gives.
            given = getattr(self, "_current_func_param_specs", {}).get(node.name)
            if given is None and getattr(self, "_security_names", ()):
                given = self._security_given_element(node)
            if given is not None and given.kind == "primitive" and not is_number_type(given):
                return given
            # The global UDT registry masks primitive names after member
            # planning. A temporary array (e.g. a function return) has no
            # target declaration to restore the element type at emission.
            binding = self.ctx.identifier_decl_bindings.get(id(node))
            symbol = self.ctx.symbols.resolve(node.name)
            if (binding is not None and getattr(symbol, "_pf_decl_node_id", None) == binding[0]
                    and symbol.pine_type.value in SCALAR_TYPE_NAMES):
                return TypeSpec.primitive(symbol.pine_type.value)
        if isinstance(node, FuncCall):
            func_name, namespace = self._resolve_callee(node.callee)
            # Scalar builtin results need not carry a TypeSpec. Recover a
            # known string result here so array construction cannot fall back
            # to a numeric vector; other expression typing stays unchanged.
            if (namespace is not None and func_name is not None
                    and sigs.get_return_type(
                        namespace, func_name, len(node.args)
                    ) == PineType.STRING):
                return TypeSpec.primitive("string")
            if namespace is None:
                func_info = self._func_info_map.get(func_name)
                pine_type = None if func_info is None else (
                    self._callsite_callable_return_pine_type(
                        func_info, self._callable_target_callsite_idx(func_info, node)))
                primitive_name = {
                    PineType.INT: "int",
                    PineType.FLOAT: "float",
                    PineType.BOOL: "bool",
                    PineType.STRING: "string",
                    PineType.COLOR: "color",
                }.get(pine_type)
                if primitive_name is not None:
                    return TypeSpec.primitive(primitive_name)
        if getattr(self, "_active_func_name", None) is None:
            # The analyzer names the lists in the copies of a function. A
            # request writes the lines of a function without a copy: there the
            # past of a value has its kind, and a choice that of its arms.
            parts = ([node.object] if isinstance(node, Subscript)
                     else self._chosen_values(node)
                     if isinstance(node, (Ternary, IfStmt, SwitchStmt)) else ())
            for part in parts:
                own = self._array_from_element_spec(part)
                if own in NOT_NUMBERS:
                    return own
        return None

    def _listed_element_spec(self, node, found: TypeSpec | None) -> TypeSpec | None:
        """The type of ``node`` in a written list, by the same question that the
        analyzer asks."""
        return listed_element_spec(
            node, found, self._numeric_sources(), self.ctx.identifier_decl_bindings)

    def _shows_whole_numbers(self, node) -> bool:
        """Whether ``node``, a list that we keep as floats, is written as whole
        numbers, like ``array.from(1, 3 / 2)``."""
        return shows_whole_numbers(
            node, self._numeric_sources(), self.ctx.written_decl_bindings,
            lambda read, _names: self._written_spec(read),
            getattr(self, "_current_func_param_specs", {}))

    def _value_of_own_variable(self, node):
        """What a variable of the function that is being written was declared
        with, through further ones: it has the kind that this value has in the
        copy. Any other node is the answer itself."""
        for _ in range(64):
            if not isinstance(node, Identifier) or not (
                    node.name in getattr(self, "_current_func_local_types", ())
                    or getattr(self, "_security_names", ())):
                break
            declaration = self.ctx.identifier_binding_nodes.get(id(node))
            if not isinstance(declaration, VarDecl) or declaration.type_hint:
                break
            node = declaration.value
        return node

    def _is_color_value(self, node, _depth: int = 0) -> bool:
        """Whether ``node`` is a color value: a literal, a ``color.*``
        constant, a ``color.new`` / ``rgb`` / ``from_gradient`` call, the cast
        ``color(x)``, a conditional selecting one, or a script variable
        declared ``color`` or bound to one (``c1 = color.new(...)``, which the
        analyzer types float)."""
        if _depth > 16 or node is None:
            return False
        if isinstance(node, ColorLiteral):
            return True
        if isinstance(node, MemberAccess):
            return (ValueBindings.namespace_name(node.object) == "color"
                    and node.member in COLOR_CONST_MAP)
        if isinstance(node, FuncCall):
            if isinstance(node.callee, Identifier):
                return node.callee.name == "color" and "color" not in self._func_names
            func_name, namespace = self._resolve_callee(node.callee)
            return namespace == "color" and func_name in (
                "new", "rgb", "from_gradient")
        if isinstance(node, Ternary):
            return (self._is_color_value(node.true_val, _depth + 1)
                    or self._is_color_value(node.false_val, _depth + 1))
        if isinstance(node, Identifier):
            slot = self._slot_scalar_cpp_type(self._storage_name(node))
            if slot is not None and slot != "int64_t":
                return False
            # array.from is typed during aggregate registration, before
            # member layout. Follow the bound declaration, never the last
            # initializer of another block with the same spelling.
            decl = self.ctx.identifier_binding_nodes.get(id(node))
            if isinstance(decl, VarDecl):
                if decl.type_hint:
                    return decl.type_hint == "color"
                return self._is_color_value(decl.value, _depth + 1)
            if slot is None:
                return False
            sym = self._variable_symbol(node.name)
            if sym is not None and sym.pine_type == PineType.COLOR:
                return True
            if (node.name in getattr(self, "_current_func_local_types", {})
                    or node.name in getattr(self, "_current_func_param_types", {})):
                return False
            value = getattr(self.ctx, "global_expr_map", {}).get(node.name)
            return self._is_color_value(value, _depth + 1)
        return False

    @staticmethod
    def _selection_terminal_expr(body: list[ASTNode] | None) -> ASTNode | None:
        """Return one if/switch branch's value expression, if present."""
        if not body:
            return None
        terminal = body[-1]
        return terminal.expr if isinstance(terminal, ExprStmt) else terminal

    @staticmethod
    def _selection_node_is_na(node: ASTNode | None) -> bool:
        """Whether a selection arm is explicit or implicit Pine ``na``."""
        return (
            node is None
            or isinstance(node, NaLiteral)
            or (isinstance(node, Identifier) and node.name == "na")
        )

    @classmethod
    def _selection_contains_na(cls, node: ASTNode | None) -> bool:
        """Whether a selected value has a bare or implicit ``na`` arm."""
        if cls._selection_node_is_na(node):
            return True
        if isinstance(node, Ternary):
            cache = _selection_na.get()
            if cache is not None and id(node) in cache:
                return cache[id(node)][1]
            nullable = (cls._selection_contains_na(node.true_val)
                        or cls._selection_contains_na(node.false_val))
            if cache is not None:
                # Hold temporary trees alive: a rewritten copy has its own arms.
                cache[id(node)] = (node, nullable)
            return nullable
        if isinstance(node, IfStmt):
            return any(cls._selection_contains_na(cls._selection_terminal_expr(body))
                       for body in (node.body, node.else_body))
        if isinstance(node, SwitchStmt):
            return (
                any(cls._selection_contains_na(cls._selection_terminal_expr(body))
                    for _, body in node.cases)
                or cls._selection_contains_na(
                    cls._selection_terminal_expr(node.default_body)
                )
            )
        return False

    @classmethod
    def _selection_contains_bare_na(cls, node: ASTNode) -> bool:
        """Find explicit missing arms while retaining implicit block defaults."""
        pending = [node]
        while pending:
            arm = pending.pop()
            if isinstance(arm, Ternary):
                pending.extend((arm.true_val, arm.false_val))
            elif isinstance(arm, IfStmt):
                pending.extend(cls._selection_terminal_expr(body)
                               for body in (arm.body, arm.else_body) if body)
            elif isinstance(arm, SwitchStmt):
                pending.extend(cls._selection_terminal_expr(body)
                               for _, body in arm.cases if body)
                if arm.default_body:
                    pending.append(cls._selection_terminal_expr(arm.default_body))
            elif arm is not None and cls._selection_node_is_na(arm):
                return True
        return False

    def _selection_result_cpp_type(self, node: ASTNode, spec: TypeSpec) -> str:
        """Use the ternary's NaN-capable storage for every int-or-na selection."""
        if (spec.kind == "primitive" and spec.name in {"int", "int64"}
                and self._selection_contains_bare_na(node)):
            return "double"
        return self._type_spec_to_cpp(spec)

    def _selection_type_spec(
        self,
        branches: list[tuple[ASTNode | None, TypeSpec | None]],
        *,
        nullable: bool | None = None,
    ) -> TypeSpec | None:
        """Keep the exact joins of collections, drawings, objects, strings and
        built-in enums; extend other families only around ``na``."""
        if nullable is None:
            nullable = any(self._selection_contains_na(node) for node, _ in branches)
        result: TypeSpec | None = None
        for node, spec in branches:
            if self._selection_node_is_na(node):
                continue
            if nullable and spec is None and isinstance(node, Identifier):
                # Scalar UDT tombstones can hide an integer global/parameter
                # from structured inference. Its emitted type still proves
                # the arm's family; retain it for _selection_result_cpp_type.
                if self._infer_type(node) == "int":
                    spec = TypeSpec.primitive("int")
            if (nullable and spec is None
                    and isinstance(node, (ColorLiteral, MemberAccess, FuncCall))
                    and self._is_color_value(node)):
                spec = TypeSpec.primitive("color")
            if spec is None:
                return None
            if (not nullable and self._handle_spec(spec) is None
                    and spec != TypeSpec.primitive("string")
                    and not is_builtin_enum(spec)):
                return None
            result = (
                spec
                if result is None
                else self._joined_arm_spec(result, spec)
            )
            if result is None:
                return None
        return result

    def _joined_arm_spec(self, left: TypeSpec | None,
                         right: TypeSpec | None) -> TypeSpec | None:
        """The type two arms of a selection share. Whole numbers of 32 and of
        64 bits are one type of Pine; together they take 64, in arrays too."""
        if left != right:
            left, right = self._in_64_bits(left), self._in_64_bits(right)
        return unify_type_specs(left, right)

    def _handle_spec(self, spec: TypeSpec | None) -> TypeSpec | None:
        """``spec`` when it is a collection, a drawing or an object of the
        script's own type; None for a scalar, a string, an enum and a type
        without a C++ value."""
        if spec is None:
            return None
        if spec.kind in {"array", "map", "matrix"}:
            return spec
        if spec.kind == "udt" and (spec.name in DRAWING_TYPE_TO_CPP
                                   or spec.name in self._udt_defs):
            return spec
        return None

    def _left_value_spec(self, stmt: VarDecl | Assignment) -> TypeSpec | None:
        """The collection, drawing or object a body's last statement leaves:
        the analyzer's rule (``TypeHelper._left_value_spec``) with the types
        the emitter gives the same names."""
        spec = None
        if isinstance(stmt, VarDecl):
            spec = (self._type_spec_from_hint_name(stmt.type_hint) if stmt.type_hint
                    else self._type_spec_from_expr(stmt.value))
        elif isinstance(stmt.target, (Identifier, MemberAccess)):
            spec = (self._type_spec_from_expr(stmt.target)
                    or self._type_spec_from_expr(stmt.value))
        handle = self._handle_spec(spec)
        if (handle is not None and handle.name not in DRAWING_TYPE_TO_CPP
                and result_is_unread(stmt)):
            return None
        return handle

    def _ternary_type_specs(
        self, value: Ternary,
    ) -> dict[int, tuple[TypeSpec | None, bool]]:
        """Derive arm specs and nullability once in the current lexical context."""
        # Keep results within this query: a later query on the same AST can
        # have different parameter, local or callable return types.
        query = self._ternary_query
        specs = query.specs if query is not None and query.covers(value, self) else {}
        pending = [(value, False)]
        while pending:
            node, ready = pending.pop()
            if id(node) in specs:
                continue
            if isinstance(node, Ternary):
                if not ready:
                    pending.append((node, True))
                    pending.append((node.false_val, False))
                    pending.append((node.true_val, False))
                    continue
                true_spec, true_na = specs[id(node.true_val)]
                false_spec, false_na = specs[id(node.false_val)]
                nullable = true_na or false_na
                spec = self._type_spec_from_expr(
                    node, _ternary_arms=(true_spec, false_spec, nullable),
                )
            else:
                spec = self._type_spec_from_expr(node)
                nullable = self._selection_contains_na(node)
            specs[id(node)] = (spec, nullable)
        return specs

    def _is_callable_var_string(
        self, node: Identifier, binding: tuple[int, str] | None,
    ) -> bool:
        """Recover a persistent string's type from its exact declaration.

        Callable ``var`` and ``varip`` values live in strategy members, so
        their declarations bypass the local C++ type map.
        """
        # Namespace spellings can bypass the analyzer's read visitor. Only a
        # missing entry permits fallback; a recorded None is authoritative.
        if binding is None and id(node) not in self.ctx.identifier_decl_bindings:
            binding = ValueBindings.declaration_of(node)
        if binding is None:
            return False
        member = self.ctx.var_member_metadata_by_node.get(binding[0])
        if member is None:
            return False
        _, _, pine_type, _, is_callable_scoped = member
        return is_callable_scoped and pine_type == PineType.STRING

    def _type_spec_from_expr(
        self,
        node,
        *,
        _ternary_arms: tuple[TypeSpec | None, TypeSpec | None, bool] | None = None,
    ) -> TypeSpec | None:
        spec = self._type_spec_from_expr_raw(node, _ternary_arms=_ternary_arms)
        plan = getattr(self, "_array_widths", None)
        if plan is None:
            return spec
        if element := plan.element_type(plan.elements.get(id(node), ())):
            return TypeSpec.primitive(element)
        storage = plan.nodes.get(id(node), ())
        if plan.element_type(storage):
            # Outside the callable's emission scope, an array-valued tuple
            # element still needs the type resolved in its lexical owner.
            return plan.widen(plan.specs.get(id(node), spec), storage)
        return spec

    def _type_spec_from_expr_raw(
        self,
        node,
        *,
        _ternary_arms: tuple[TypeSpec | None, TypeSpec | None, bool] | None = None,
    ) -> TypeSpec | None:
        """Best-effort TypeSpec inference for an expression node.

        Returns ``None`` when the node's type cannot be narrowed beyond
        the runtime default (most callers fall back to ``double``)."""
        from ..drawing_all import drawing_all_result_spec
        drawing_spec = drawing_all_result_spec(node, getattr(self, "_func_info_map", ()))
        if drawing_spec is not None:
            return drawing_spec
        budget = getattr(self, "_budget", None)
        if budget is not None:
            # A method chain re-infers each receiver more than once, so this
            # recursion can outgrow the visitor checkpoints.
            self._budget_visit_count += 1
            if self._budget_visit_count % 128 == 0:
                budget.check(getattr(node, "loc", None), Phase.CODEGEN)
        if isinstance(node, NumberLiteral):
            return TypeSpec.primitive("float" if isinstance(node.value, float) else "int")
        if isinstance(node, BoolLiteral):
            return TypeSpec.primitive("bool")
        if isinstance(node, StringLiteral):
            return TypeSpec.primitive("string")
        if isinstance(node, Identifier):
            if ValueBindings.names_namespace(node):
                return None
            # A bare emitter without an analysis context has no block shadows.
            shadow_ctx = getattr(self, "ctx", None)
            binding = (
                shadow_ctx.identifier_decl_bindings.get(id(node))
                if shadow_ctx is not None else None
            )
            if shadow_ctx is not None and self._is_callable_var_string(node, binding):
                return TypeSpec.primitive("string")
            primitive_type = (
                shadow_ctx.primitive_block_shadow_types.get(binding[0])
                if binding is not None else None
            )
            if primitive_type is not None:
                return TypeSpec.primitive(primitive_type.value)
            if shadow_ctx is not None and getattr(self, "_int_width_scan_depth", 0):
                # A scan stands in no function and no loop. An object, an array
                # of objects, a map and a matrix have the type of their
                # declaration, and any other array where its width in C++ does
                # not matter.
                declared = self._declared_type_spec(node)
                if declared is not None and (
                        declared.kind in ("map", "matrix")
                        or (declared.element or declared).kind == "udt"
                        or self._any_width_counts and declared.kind == "array"):
                    return declared
            # An active lexical UDT/drawing binding must beat a same-spelled
            # top-level primitive or collection.  This is intentionally the
            # exact lexical prefix of _identifier_udt_binding(), not its raw-
            # name fallback: method receivers such as ``line ln`` otherwise
            # inherit an unrelated global ``ln`` before dispatch is resolved.
            lexical_drawing = getattr(self, "_lexical_drawing_types", {})
            drawing_cpp = lexical_drawing.get(node.name)
            if drawing_cpp is not None:
                for pine_name, cpp_name in DRAWING_TYPE_TO_CPP.items():
                    if cpp_name == drawing_cpp:
                        return TypeSpec.udt(pine_name)
            lexical_udts = getattr(self, "_lexical_udt_types", {})
            lexical_udt = lexical_udts.get(node.name)
            if lexical_udt in self._udt_defs:
                return TypeSpec.udt(lexical_udt)
            if getattr(self, "_security_names", ()):
                own = self._own_cpp_type(node, self.ctx.symbols.resolve(node.name))
                if own in ("bool", "int", "int64_t", "double", "std::string"):
                    return TypeSpec.primitive({
                        "double": "float", "int64_t": "int64", "std::string": "string",
                    }.get(own, own))
            collection_spec = self._collection_spec_of(node)
            # This resolver also carries exact primitive loop/parameter/global
            # metadata despite its historical name.  Preserve those scalar
            # families here (notably bool for array.from); only arbitrary UDTs
            # need the collision-safe lexical resolver below.
            if (collection_spec is not None
                    and collection_spec.kind != "udt"):
                return collection_spec
            found_udt_binding, exact_udt = self._identifier_udt_binding(
                node.name
            )
            if found_udt_binding:
                if exact_udt is not None:
                    return TypeSpec.udt(exact_udt)
                local_cpp = (self._index_int_width(node)
                             or getattr(self, "_current_func_local_types", {}).get(node.name))
                local_prim = {
                    "int": "int",
                    "int64_t": "int64",
                    "double": "float",
                    "bool": "bool",
                    "std::string": "string",
                }.get(local_cpp)
                if local_prim is not None:
                    return TypeSpec.primitive(local_prim)
                return None
            if self._collection_name_is_lexically_shadowed(node.name):
                local_cpp = (self._index_int_width(node)
                             or getattr(self, "_current_func_local_types", {}).get(node.name))
                local_prim = {
                    "int": "int",
                    "int64_t": "int64",
                    "double": "float",
                    "bool": "bool",
                    "std::string": "string",
                }.get(local_cpp)
                if local_prim is not None:
                    return TypeSpec.primitive(local_prim)
                return None
            sym = self.ctx.symbols.resolve(node.name)
            if sym is not None:
                if getattr(sym, "type_spec", None) is not None:
                    return sym.type_spec
                primitive_name = {
                    PineType.INT: "int",
                    PineType.FLOAT: "float",
                    PineType.BOOL: "bool",
                    PineType.STRING: "string",
                    PineType.COLOR: "color",
                }.get(sym.pine_type)
                if primitive_name is not None:
                    return TypeSpec.primitive(primitive_name)
            return None
        if isinstance(node, Subscript):
            # History access preserves the drawing-handle and user-object
            # type: ``c[1]`` is the reference ``c`` held one bar back
            # (fixtures/udt_history_tv).
            receiver_spec = self._type_spec_from_expr(node.object)
            if (receiver_spec is not None
                    and receiver_spec.kind == "udt"
                    and (receiver_spec.name in DRAWING_TYPE_TO_CPP
                         or receiver_spec.name in self._udt_defs)):
                return receiver_spec
            annotation = history_annotation(node)
            if annotation is not None:
                # A collection's history is a collection of its
                # type (pineforge_codegen/collection_history.py), the
                # analyzer's when no declaration registered one yet.
                if (receiver_spec is not None
                        and receiver_spec.kind in ("array", "matrix", "map")):
                    return receiver_spec
                return annotation["spec"]
            return None
        if isinstance(node, Ternary):
            if _ternary_arms is None:
                return self._ternary_type_specs(node)[id(node)][0]
            true_spec, false_spec, nullable = _ternary_arms
            selection_spec = self._selection_type_spec([
                (node.true_val, true_spec),
                (node.false_val, false_spec),
            ], nullable=nullable)
            if selection_spec is None:
                return self._joined_arm_spec(true_spec, false_spec)
            return selection_spec
        if isinstance(node, (IfStmt, SwitchStmt)):
            bodies = ([node.body, node.else_body] if isinstance(node, IfStmt)
                      else [*(body for _case, body in node.cases), node.default_body])
            arms = [self._selection_terminal_expr(body) for body in bodies]
            return self._selection_type_spec(
                [(arm, self._type_spec_from_expr(arm)) for arm in arms])
        if isinstance(node, (ForStmt, ForInStmt, WhileStmt)):
            return (node.annotations or {}).get(LOOP_VALUE_ANNOTATION)
        if isinstance(node, (VarDecl, Assignment)):
            return self._left_value_spec(node)
        if isinstance(node, MemberAccess):
            owner = self._type_spec_from_expr(node.object)
            ns = ValueBindings.namespace_name(node.object, owner_spec=owner)
            if ns is None and owner is not None and owner.kind == "udt" and owner.name:
                spec = (self._udt_field_type_specs.get(owner.name) or {}).get(node.member)
                plan = getattr(self, "_array_widths", None)
                return (plan.widen(spec, {("field", owner.name, node.member)})
                        if plan is not None else spec)
            if ns is not None and self._builtin_sizing_constant(node) is not None:
                return TypeSpec.primitive("string")
            constant = self._builtin_constant(node)
            # The width of a whole number follows the place that takes it.
            if constant is not None and isinstance(constant.value, str):
                return constant.type_spec
            return None
        if isinstance(node, FuncCall):
            func_name, namespace = self._resolve_callee(node.callee)
            if namespace == "request" and func_name == "security":
                payload = self._type_spec_from_expr(self._security_payload_node(node))
                if requested_whole(payload):
                    return payload
            if (namespace == "request" and func_name == "security_lower_tf"
                    and not (node.annotations or {}).get("lower_tf_tuple_element_types")
                    and getattr(self, "_array_widths", None) is not None):
                kind = (node.annotations or {}).get("lower_tf_element_pine_type")
                element = self._lower_tf_element_cpp_type(
                    self._security_payload_node(node), kind)
                name = "color" if kind == PineType.COLOR else {
                    "double": "float", "int64_t": "int64", "std::string": "string",
                }.get(element, element)
                return TypeSpec.array(TypeSpec.primitive(name))
            result = sigs.NAMESPACE_RESULTS.get((namespace, func_name))
            if (result is not None and isinstance(node.callee.object, Identifier)
                    and not ValueBindings.has_value_binding(node.callee.object)):
                return TypeSpec.primitive(result.value)
            if (namespace is None and func_name in ("line", "box")
                    and len(node.args) == 1 and not node.kwargs
                    and self._is_na_expr(node.args[0])):
                return TypeSpec.udt(func_name)
            if namespace is None:
                func_info = self._func_info_map.get(func_name)
                exact = self._own_result_spec(func_info, node)
                if exact is not None:
                    return exact
                return_spec = (self._array_return_spec(func_info)
                               if func_info is not None else None)
                if return_spec is not None:
                    return return_spec
                udt_return = getattr(func_info, "udt_return_type", None)
                if (udt_return in DRAWING_TYPE_TO_CPP
                        or udt_return in self._udt_defs):
                    return TypeSpec.udt(udt_return)
            if isinstance(node.callee, MemberAccess):
                # Use the same overload as the call, even when the receiver
                # has no TypeSpec of its own, as in (close - open).read().
                recv_spec, method_info = self._typed_user_method_info(
                    node.callee.object, node.callee.member)
                if method_info is not None:
                    return_spec = (self._own_result_spec(method_info, node)
                                   or self._array_return_spec(method_info))
                    if return_spec is not None:
                        return return_spec
                    udt_return = getattr(
                        method_info, "udt_return_type", None
                    )
                    if (
                        udt_return in DRAWING_TYPE_TO_CPP
                        or udt_return in self._udt_defs
                    ):
                        return TypeSpec.udt(udt_return)
                    call_site_idx = self._callable_target_callsite_idx(
                        method_info,
                        node,
                    )
                    return_pine_type = (
                        self._callsite_callable_return_pine_type(
                            method_info,
                            call_site_idx,
                        )
                    )
                    primitive_name = {
                        PineType.INT: "int",
                        PineType.FLOAT: "float",
                        PineType.BOOL: "bool",
                        PineType.STRING: "string",
                        PineType.COLOR: "color",
                    }.get(return_pine_type)
                    return (
                        TypeSpec.primitive(primitive_name)
                        if primitive_name is not None
                        else None
                    )
                if (
                    recv_spec is not None
                    and recv_spec.kind == "udt"
                    and recv_spec.name in self._udt_defs
                    and node.callee.member == "copy"
                ):
                    return recv_spec
            targs = self._template_args_from_call(node)
            # Creating or copying a drawing returns a handle of its own type.
            # linefill.get_line1 and linefill.get_line2 return line handles.
            if (func_name not in getattr(self, "_func_info_map", {})
                    and (cast_kind := na_reference_cast_kind(node))):
                return TypeSpec.udt(cast_kind)
            if namespace == "polyline" and func_name == "new":
                return TypeSpec.udt("polyline")
            # ``line.all.copy()`` is a method of the array ``line.all``.
            if namespace in DRAWING_NS and isinstance(node.callee.object, Identifier):
                if func_name in ("new", "copy"):
                    return TypeSpec.udt(namespace)
                if namespace == "linefill" and func_name in ("get_line1", "get_line2"):
                    return TypeSpec.udt("line")
            if self._is_chart_point_callee(node.callee):
                return TypeSpec.udt("chart.point")
            if namespace in ("str", "ta"):
                function = sigs.get_intrinsic(namespace, func_name)
                result = None if function is None else function.primary.result
                if result is not None and result.kind == "array":
                    return result
            if namespace == "matrix" and func_name == "new":
                return self._type_spec_from_hint_name(
                    f"matrix<{targs[0] if targs else 'float'}>")
            if namespace == "array" and func_name in ARRAY_SCALAR_CTORS:
                return ARRAY_SCALAR_CTORS[func_name]
            if namespace == "array" and func_name in ARRAY_DRAWING_NEW_CTORS:
                return TypeSpec.array(TypeSpec.udt(ARRAY_DRAWING_NEW_CTORS[func_name]))
            if namespace == "array" and func_name in ("new", "from"):
                if targs:
                    return TypeSpec.array(self._named_element_spec(targs[0]))
                if func_name == "from" and node.args:
                    own = getattr(self, "_callable_collection_bindings", {}).get(id(node))
                    if own is not None:
                        # What this copy of the function was given makes it one
                        # of bools, texts or colors.
                        return own
                    element = element_in_every_call(node, array_from_element_type(
                        (arg, self._listed_element_spec(arg, self._array_from_element_spec(arg)))
                        for arg in node.args
                    ))
                    return TypeSpec.array(element or TypeSpec.primitive("float"))
                return TypeSpec.array(TypeSpec.primitive("float"))
            if namespace == "array" and func_name in ARRAY_TYPED_RESULTS:
                receiver_key = "id1" if func_name == "concat" else "id"
                receiver_node = node.args[0] if node.args else node.kwargs.get(receiver_key)
                result = array_result_spec(func_name, self._type_spec_from_expr(receiver_node))
                if result is not None:
                    return result
            if namespace == "matrix":
                result = self._matrix_call_spec(
                    func_name, node,
                    self._type_spec_from_expr(_matrix_functional_receiver(func_name, node)),
                    namespace=True)
                if result is not None:
                    return result
            if namespace == "map" and func_name == "new":
                key, value = targs if len(targs) == 2 else ("string", "float")
                return self._type_spec_from_hint_name(f"map<{key},{value}>")
            if namespace == "map":
                receiver_node = node.args[0] if node.args else node.kwargs.get("id")
                receiver_spec = self._type_spec_from_expr(receiver_node)
                if receiver_spec is not None and receiver_spec.kind == "map":
                    result = self._map_call_spec(func_name, receiver_spec)
                    if result is not None:
                        return result
            if namespace in self._udt_defs and func_name in {"new", "copy"}:
                return TypeSpec.udt(namespace)
            if isinstance(node.callee, MemberAccess):
                member_name = node.callee.member
                if (result := array_result_spec(member_name, recv_spec)) is not None:
                    return result
                if recv_spec is not None and recv_spec.kind == "map":
                    result = self._map_call_spec(member_name, recv_spec)
                    if result is not None:
                        return result
                # The member names the method. ``_resolve_callee`` reports none
                # when the receiver is itself a call, a selection or a history
                # read.
                result = self._matrix_call_spec(member_name, node, recv_spec)
                if result is not None:
                    return result
                # Drawing method-form: ``a.copy()`` -> same handle type;
                # ``lf.get_line1()`` -> line. (L-N6 alias-vs-copy typing.)
                if (recv_spec is not None and recv_spec.kind == "udt"
                        and recv_spec.name in DRAWING_TYPE_TO_CPP):
                    if member_name == "copy":
                        return recv_spec
                    if recv_spec.name == "linefill" and member_name in ("get_line1", "get_line2"):
                        return TypeSpec.udt("line")
        return None

    def _identifier_udt_binding(
        self, name: str
    ) -> tuple[bool, str | None]:
        """Return ``(binding_known, exact_udt_or_none)`` for ``name``.

        ``ctx.udt_var_types`` is a legacy raw-name registry: a declaration in
        an unrelated callable can overwrite the type of a same-named global.
        Every correctness-sensitive consumer must prefer the active lexical
        binding (including scalar tombstones), then exact parameter/local and
        direct-program metadata, before consulting that registry.
        """
        known_udts = set(self._udt_defs) | set(DRAWING_TYPE_TO_CPP)

        lexical_drawing = getattr(self, "_lexical_drawing_types", {})
        if name in lexical_drawing and lexical_drawing[name] is not None:
            cpp_type = lexical_drawing[name]
            for pine_name, candidate_cpp in DRAWING_TYPE_TO_CPP.items():
                if candidate_cpp == cpp_type:
                    return True, pine_name

        lexical = getattr(self, "_lexical_udt_types", {})
        if name in lexical:
            candidate = lexical[name]
            return True, candidate if candidate in known_udts else None

        param_specs = getattr(self, "_current_func_param_specs", {})
        param_spec = param_specs.get(name) or param_specs.get(
            self._safe_name(name)
        )
        if (param_spec is not None
                and param_spec.kind == "udt"
                and param_spec.name in known_udts):
            return True, param_spec.name
        param_types = getattr(self, "_current_func_param_types", {})
        if name in param_types or self._safe_name(name) in param_types:
            return True, None

        local_types = getattr(self, "_current_func_local_types", {})
        if name in local_types:
            local_cpp = local_types[name]
            candidate = local_cpp.removesuffix("&").removesuffix("*")
            return True, self._udt_names_by_cpp_type.get(candidate)

        param_udts = getattr(self, "_udt_param_udt", {})
        candidate = param_udts.get(name) or param_udts.get(
            self._safe_name(name)
        )
        if candidate in known_udts:
            return True, candidate

        global_types = getattr(self, "_global_udt_types", {})
        if name in global_types:
            candidate = global_types[name]
            return True, candidate if candidate in known_udts else None

        member_resolver = getattr(self, "_member_udt_type", None)
        candidate = (
            member_resolver(name)
            if callable(member_resolver)
            else self._udt_var_types.get(name)
        )
        if candidate is not None:
            return True, candidate if candidate in known_udts else None
        return False, None

    def _identifier_udt_type(self, name: str) -> str | None:
        """Exact UDT type for ``name``; scalar tombstones return ``None``."""
        _found, udt_type = self._identifier_udt_binding(name)
        return udt_type

    # ------------------------------------------------------------------
    # Method lowering for collection types (used by visit_call paths)
    # ------------------------------------------------------------------

    def _matrix_method_expr(self, receiver, method, arguments, argument_nodes, node):
        functional = (isinstance(node.callee, MemberAccess)
                      and isinstance(node.callee.object, Identifier)
                      and node.callee.object.name == "matrix")
        receiver_node = (_matrix_functional_receiver(method, node)
                         if functional else node.callee.object)
        receiver = self._checked_matrix_history_receiver(receiver, receiver_node)
        target = graph_journal.receiver(self, receiver, "matrix", method, node)
        if method in sigs.MATRIX_REMOVALS and getattr(self, "_discarded_expr", None) is not node:
            spec = self._type_spec_from_expr(node)
            if spec is not None:
                note_list(self, node, self._type_spec_to_cpp(spec), None)
            return matrix_removed_line(target, method, arguments, journaled=target != receiver)
        receiver = target
        if method in ("add_row", "add_col") and len(arguments) == 2 and arguments[0] is None:
            # Only ``array_id`` is written (``m.add_row(array_id = a)``): the
            # call is the array-only form, which appends it.
            arguments = [arguments[1]]
            argument_nodes = [argument_nodes[1]]
        if method in ("add_row", "add_col") and len(arguments) < 2:
            argument_spec = (self._type_spec_from_expr(argument_nodes[0])
                             if argument_nodes else None)
            # An index-only call: the argument is a number whose spec the
            # analysis knows, or one it cannot type that reads as a number
            # (a call, an input, ``bar_index % 2``): the generated lambda then
            # tells an index from an array by the argument's C++ type.
            typed_index = not arguments or (
                argument_spec is not None and argument_spec.kind == "primitive")
            untyped_number = (argument_spec is None and bool(arguments)
                              and self._infer_type(argument_nodes[0]) in ("double", "int", "int64_t"))
            receiver_spec = self._type_spec_from_expr(receiver_node)
            if ((typed_index or untyped_number) and receiver_spec is not None
                    and receiver_spec.element is not None):
                element_spec = self._held_type_spec(receiver_spec)
                element_cpp = self._element_cpp_type(element_spec)
                count = "columns" if method == "add_row" else "rows"
                append = "rows" if method == "add_row" else "columns"
                note_list(self, node, f"std::vector<{element_cpp}>", None)
                values = (f"std::vector<{element_cpp}>((size_t)_pf_matrix_target.{count}(), "
                          f"{self._collection_element_expr(element_spec, NaLiteral())})")
                if untyped_number:
                    inserted = MATRIX_METHODS[method]("_pf_matrix_target", ["_pf_matrix_arg", values])
                    appended = MATRIX_METHODS[method]("_pf_matrix_target", [
                        self._matrix_line_store(node, "_pf_matrix_arg", None, element_spec)])
                    return (
                        "[&](auto&& _pf_matrix_target, auto&& _pf_matrix_arg) { "
                        "if constexpr (std::is_arithmetic_v<std::decay_t<decltype(_pf_matrix_arg)>>) { "
                        f"{inserted}; }} else {{ {appended}; }} }}({receiver}, {arguments[0]})")
                index = arguments[0] if arguments else f"_pf_matrix_target.{append}()"
                mutation = MATRIX_METHODS[method]("_pf_matrix_target", [index, values])
                return f"[&](auto&& _pf_matrix_target) {{ {mutation}; }}({receiver})"
        if method in ("add_row", "add_col") and arguments:
            receiver_spec = self._type_spec_from_expr(receiver_node)
            if receiver_spec is not None:
                self._refuse_as_line(method, receiver_spec, argument_nodes[-1])
                arguments = [*arguments[:-1], self._matrix_line_store(
                    node, arguments[-1], self._type_spec_from_expr(argument_nodes[-1]),
                    self._held_type_spec(receiver_spec))]
        if method in MATRIX_NUMERIC_ONLY:
            receiver = self._matrix_as_floats(receiver, receiver_node)
        if method in ("sum", "diff", "mult", "kron", "concat") and argument_nodes:
            self._refuse_as_second_matrix(method, receiver_node, argument_nodes[0])
        if (method == "concat" and argument_nodes
                and self._type_spec_to_cpp(self._type_spec_from_expr(receiver_node)) == "PineMatrix"):
            # Whole numbers become decimals below decimals.
            arguments = [self._matrix_as_floats(arguments[0], argument_nodes[0]), *arguments[1:]]
        if method in ("sum", "diff", "mult", "kron") and argument_nodes:
            right = argument_nodes[0]
            other_spec = self._type_spec_from_expr(right)
            if method == "kron" or (other_spec is not None and other_spec.kind == "matrix"):
                arguments = [self._matrix_as_floats(arguments[0], right), *arguments[1:]]
            elif other_spec is not None and other_spec.kind == "array":
                result = self._type_spec_from_expr(node)
                if result is None:
                    name = method
                    self._codegen_error(
                        node, f"matrix.{name}(...) is not implemented in PineForge runtime.")
                if len(arguments) != 1:
                    raise IndexError(f"matrix.{method}")
                array = arguments[0]
                if self._uses_nullable_array_ids():
                    array = f"_pf_array_id({array})"
                if method == "mult":
                    return matrix_times_array(
                        receiver, array, self._element_cpp_type(result.element))
                arguments = [matrix_column(array)]
            elif len(arguments) == 1 and (
                    is_number_type(other_spec)
                    or (other_spec is None and self._infer_type(right) in ("double", "int", "int64_t"))):
                # The engine works in doubles.
                arguments = [self._coerce_double_slot(arguments[0], right)]
                if method in ("diff", "mult"):
                    operation = "-=" if method == "diff" else "*="
                    return self._matrix_as_result(
                        "([](const auto& _pf_matrix_left, const auto _pf_matrix_right) { "
                        "auto _pf_matrix_result = _pf_matrix_left.copy(); "
                        f"_pf_matrix_result.data().array() {operation} _pf_matrix_right; "
                        "return _pf_matrix_result; "
                        f"}}({receiver}, {arguments[0]}))", node)
        if method == "get" and any(map(self._emitted_value_is_double, argument_nodes)):
            return matrix_get_or_na(receiver, arguments)
        value = MATRIX_METHODS[method](receiver, arguments)
        return self._matrix_as_result(value, node) if method in MATRIX_NUMERIC_ONLY else value

    def _refuse_as_second_matrix(self, method: str, matrix, operand) -> None:
        """A joined matrix needs the elements of the first one, or whole numbers
        for decimals. A sum, a difference and a product need a matrix of numbers
        or, but for ``kron``, a number; ``mult`` takes an array of numbers, too.
        The C++ takes nothing else either."""
        first = self._type_spec_from_expr(matrix)
        given = self._type_spec_from_expr(operand)
        if given is None:
            return
        if given.kind == "matrix" and method == "concat":
            self._refuse_other_elements("matrix.concat", first, operand)
            return
        if given.kind == "matrix" or given.kind == "array" and method == "mult":
            taken = is_number_type(given.element)
        elif method == "sum":
            # A bool and the member of an enum are numbers in the C++.
            taken = self._type_spec_to_cpp(given) in _CPP_NUMBERS
        else:
            taken = method in ("diff", "mult") and is_number_type(given)
        if not taken:
            self._refuse_argument(
                f"matrix.{method}", "id2", public_type_name(first) or "matrix<float>", operand)

    def _refuse_as_line(self, method: str, matrix: TypeSpec, operand) -> None:
        """A row or a column is an array with the elements of its matrix. A
        matrix of whole numbers takes an array of any numbers, and one of
        decimals an array of whole ones (``_matrix_line_store``)."""
        given = self._type_spec_from_expr(operand)
        if given is not None and given.kind != "array":
            self._refuse_argument(
                f"matrix.{method}", "array_id",
                public_type_name(TypeSpec.array(matrix.element)), operand)
        else:
            self._refuse_other_elements(
                f"matrix.{method}", matrix, operand,
                numbers=(is_number_type(matrix.element)
                         and self._element_cpp_type(self._held_type_spec(matrix)) == "int64_t"))

    def _refuse_as_second_array(self, method: str, first: TypeSpec | None, operand) -> None:
        """``array.concat`` stores the elements of its second array in the first,
        and ``array.covariance`` works out numbers from both."""
        given = self._type_spec_from_expr(operand)
        if given is None:
            return
        if given.kind == "array" and method == "concat":
            self._refuse_other_elements("array.concat", first, operand, numbers=True)
        elif given.kind != "array" or self._element_cpp_type(given.element) not in _CPP_NUMBERS:
            taken = public_type_name(first) if method == "concat" else None
            self._refuse_argument(f"array.{method}", "id2", taken or "array<float>", operand)

    def _second_array_expr(self, method: str, first: TypeSpec | None, operand) -> str:
        """The second array of a call. ``array.concat`` stores its elements in
        the first one. Decimals whose type the analyzer could not prove can go
        among whole numbers there, and C++ alone makes a number of a missing
        one."""
        self._refuse_as_second_array(method, first, operand)
        value, given = self._visit_expr(operand), self._type_spec_from_expr(operand)
        if method != "concat" or first is None or given is None:
            return value
        held, stored = (self._element_cpp_type(spec.element) for spec in (first, given))
        if held not in NA_PRESERVING_INT_TYPES or stored != "double":
            return value
        if self._uses_nullable_array_ids():
            value = f"_pf_array_id({value})"
        note_list(self, operand, f"std::vector<{held}>", 0, "joined")
        return number_array(value, held)

    def _refuse_as_second_map(self, first: TypeSpec | None, operand) -> None:
        """``map.put_all`` stores the values of a second map in the first one."""
        given = self._type_spec_from_expr(operand)
        if None in (first, given):
            return
        if given.kind == "map":
            self._refuse_other_elements("map.put_all", first, operand)
        else:
            self._refuse_argument("map.put_all", "id2", public_type_name(first), operand)

    def _refuse_as_sought(self, method: str, array: TypeSpec | None, operand) -> None:
        """A binary search in an array of numbers looks for a number. An array
        without numbers is refused by itself."""
        given = self._type_spec_from_expr(operand)
        if (given is not None and self._type_spec_to_cpp(given) not in _CPP_NUMBERS
                and (array is None or self._element_cpp_type(array.element) in _CPP_NUMBERS)):
            self._refuse_argument(f"array.{method}", "val", "float", operand)

    def _refuse_other_elements(self, function_name: str, first: TypeSpec | None, operand,
                               *, numbers: bool = False) -> None:
        """The elements of the matrix or the array ``operand``, or the values
        of a map, are stored in ``first``, so both need one element type in the
        C++. Whole numbers become decimals among decimals, though not in a map.
        ``numbers`` tells that any number turns into another there."""
        given = self._type_spec_from_expr(operand)
        if None in (first, given) or self._held_type_spec(first) is None:
            return
        held, stored = (self._element_cpp_type(self._held_type_spec(spec)) for spec in (first, given))
        if held == stored or numbers and {held, stored} <= _CPP_NUMBERS:
            return
        if held == "double" and is_number_type(first.element) and is_number_type(given.element):
            return
        self._codegen_error(expr_start(operand), *render_diagnostic("PF-E2115", {
            "function_name": function_name,
            "second_type": public_type_name(given),
            "first_type": public_type_name(first),
        }))

    def _other_collection(self, held: TypeSpec | None, value,
                          made=()) -> tuple[ASTNode, TypeSpec] | None:
        """The first array, matrix or map that ``value`` can give and a place
        for ``held`` can't take, with its type. It would go there as it is, and
        C++ turns none into one of another type. ``made`` are the calls whose
        new collection has the type of the place."""
        if held is None or held.kind not in _COLLECTIONS:
            return None
        inner = ({id(part) for part in self._walk_ast(value) if isinstance(part, VarDecl)}
                 if isinstance(value, (IfStmt, SwitchStmt)) else ())
        for chosen in self._chosen_values(value):
            if id(chosen) in made:
                continue
            given = self._chosen_collection(chosen, inner)
            if (given is not None and given.kind in _COLLECTIONS
                    and public_type_name(given) != public_type_name(held)
                    and self._type_spec_to_cpp(given) != self._type_spec_to_cpp(held)):
                return chosen, given
        return None

    def _chosen_collection(self, chosen, inner) -> TypeSpec | None:
        """The type of a value that a choice can give. ``inner`` are the
        declarations in the lines of an ``if`` or a ``switch``, which are not
        written yet: such a declaration tells the type of its name, and a call
        that reads the name has none."""
        read = ([self._history_declaration(part) for part in self._walk_ast(chosen)
                 if isinstance(part, Identifier)] if inner else ())
        if any(binding is not None and binding[0] in inner for binding in read):
            return self._declared_types().get(read[0]) if isinstance(chosen, Identifier) else None
        return self._type_spec_from_expr(chosen)

    def _refuse_stored(self, held: TypeSpec | None, value, made=()) -> None:
        """Refuse an array, a matrix or a map that a variable or a field for
        ``held`` can't store."""
        found = self._other_collection(held, value, made)
        if found is not None:
            stored, given = found
            self._codegen_error(expr_start(stored), *render_diagnostic("PF-E2117", {
                "given_type": public_type_name(given),
                "written_type": public_type_name(held),
            }))

    def _new_collection_kind(self, value) -> str | None:
        """``array``, ``matrix`` or ``map`` where ``value`` is the call that
        makes a new one, None for any other value."""
        if not isinstance(value, FuncCall):
            return None
        function, kind = self._resolve_callee(value.callee)
        makes = ARRAY_NEW_CTORS | {"new", "from"} if kind == "array" else {"new"}
        return kind if kind in _COLLECTIONS and function in makes else None

    def _declared_collection(self, node: VarDecl) -> TypeSpec | None:
        """The type by which the C++ holds the array, the matrix or the map in
        the variable that ``node`` declares: the written one, or that of its
        first value where none is written.

        Some variables have the type of their first value though another one is
        written (``_visit_var_decl``). In a function it is a new collection of
        another kind. In the script's own lines it is a new array in the place
        of a map, and the matrix that a call ``matrix.f(...)`` gives a variable
        which gets no other value; in a loop there, where the variable is a
        local, it is any such matrix and any new collection. A ``var`` and a
        line of a request have the written type always.

        A second name that a function changes is a reference to the first one.
        It has the written type here all the same: what the function stores by
        the written type would go into elements of the other one."""
        nullable = self._array_ids.bindings.get((id(node), node.name))
        if nullable is not None:
            return self._copy_array_spec(node, nullable)
        given = self._type_spec_from_expr(node.value)
        written = self._type_spec_from_hint_name(node.type_hint) if node.type_hint else None
        if written is None:
            written = given
        elif (given is not None and given.kind in _COLLECTIONS
                and not (node.is_var or node.is_varip or self._security_names)):
            made = self._new_collection_kind(node.value)
            a_matrix = (given.kind == "matrix" and isinstance(node.value, FuncCall)
                        and self._resolve_callee(node.value.callee)[1] == "matrix")
            if getattr(self, "_active_func_name", None) is not None:
                by_value = made not in (None, written.kind)
            elif (id(node), node.name) in self._plain_member_types:
                by_value = ((made, written.kind) == ("array", "map")
                            or a_matrix and node.name in self.ctx.global_expr_map)
            else:
                by_value = a_matrix or made == "map" or (
                    made == "array" and written.kind != "array")
            if by_value:
                written = given
        plan = getattr(self, "_array_widths", None)
        return written if plan is None else plan.widen(written, plan.nodes.get(id(node), ()))

    def _made_as_written(self, node: VarDecl, held: TypeSpec) -> set[int]:
        """The calls in the declaration ``node`` whose new collection gets the
        elements of ``held``, whatever is put into it: a call that is the whole
        value, but for a matrix or a map only in a function, and in the choices
        of a ``var`` each ``array.from``."""
        kept = node.is_var or node.is_varip
        made = self._new_collection_kind(node.value)
        if made == held.kind and (made == "array" or not (
                kept or self._security_names
                or getattr(self, "_active_func_name", None) is None)):
            return {id(node.value)}
        if not kept or held.kind != "array":
            return set()
        return {id(chosen) for chosen in self._chosen_values(node.value)
                if isinstance(chosen, FuncCall)
                and self._resolve_callee(chosen.callee) == ("from", "array")}

    def _refuse_stored_collection(self, stmt: VarDecl | Assignment) -> None:
        """Refuse ``stmt`` where it gives a variable or a field an array, a
        matrix or a map that its type in the C++ can't hold."""
        if isinstance(stmt, VarDecl):
            written = self._type_spec_from_hint_name(stmt.type_hint) if stmt.type_hint else None
            if written is not None and written.kind in _COLLECTIONS:
                held = self._declared_collection(stmt)
                self._refuse_stored(held, stmt.value, self._made_as_written(stmt, held))
            return
        held = self._type_spec_from_expr(stmt.target) if stmt.op == ":=" else None
        if held is None or held.kind not in _COLLECTIONS:
            return
        if (isinstance(stmt.target, Identifier) and not self._security_names
                and getattr(self, "_active_func_name", None) is None):
            # A variable of the script is known by the type of its last value.
            binding = self._history_declaration(stmt.target)
            declared = self._numeric_sources().declarations.get(binding[0]) if binding else None
            held = self._declared_collection(declared) if isinstance(declared, VarDecl) else None
        self._refuse_stored(held, stmt.value)

    def _refuse_argument(self, function_name: str, name: str, taken: str, operand) -> None:
        """Refuse a value of another type than ``taken``. One that reads as a
        number can also be a name whose type isn't known; a literal can't."""
        given = self._type_spec_from_expr(operand)
        if is_number_type(given) and not isinstance(operand, NumberLiteral):
            return
        self._codegen_error(expr_start(operand), *render_diagnostic("PF-E2095", {
            "function_name": function_name,
            "argument_type": public_type_name(given),
            "parameter_type": taken,
            "name": name,
        }))

    def _matrix_operand_spec(self, node) -> TypeSpec | None:
        """The type of the second operand of a matrix sum or product, as the
        analyzer reads it."""
        return self._type_spec_from_expr(node) or argument_value_spec(
            node, self._numeric_sources(), self.ctx.identifier_decl_bindings)

    def _matrix_call_spec(self, method, node, matrix, *, namespace=False) -> TypeSpec | None:
        """``matrix_result_spec``: the whole numbers that come out of a matrix
        have 64 bits, as they have in it."""
        return self._in_64_bits(matrix_result_spec(
            method, node, matrix, self._matrix_operand_spec, namespace=namespace))

    def _map_call_spec(self, method: str, spec: TypeSpec) -> TypeSpec | None:
        """What a map's method gives, its values with the width they have in it."""
        if sigs.method_result("map", method) == sigs.SAME:
            return spec
        return sigs.collection_result(
            TypeSpec.map(spec.key, self._held_type_spec(spec)), method)

    def _matrix_line_store(self, node, line: str, line_spec: TypeSpec | None,
                           element_spec: TypeSpec | None) -> str:
        """An array that a matrix takes as a row or a column, in the matrix's
        element type: it may hold its whole numbers in 32 bits, and they become
        decimals in a matrix of decimals."""
        if self._uses_nullable_array_ids():
            line = f"_pf_array_id({line})"
        held = self._element_cpp_type(element_spec)
        if element_spec == TypeSpec.primitive("int64") and held != "double":
            copied = line_spec != TypeSpec.array(element_spec)
        else:
            copied = (held == "double" and line_spec is not None
                      and self._element_cpp_type(line_spec.element) in NA_PRESERVING_INT_TYPES)
        if not copied:
            return line
        note_list(self, node, f"std::vector<{held}>", 0, "line")
        return number_array(line, held)

    def _matrix_as_floats(self, value: str, node) -> str:
        """``value``, with a matrix of whole numbers copied into a matrix of
        floats, as the engine's number functions and a joined matrix of floats
        read it."""
        spec = self._type_spec_from_expr(node)
        if (spec is None or spec.kind != "matrix" or not is_number_type(spec.element)
                or self._type_spec_to_cpp(spec) == "PineMatrix"):
            return value
        return matrix_of("PineMatrix", "double", value)

    def _matrix_as_result(self, value: str, node) -> str:
        """``value``, the engine's matrix of floats, as the matrix that the call
        ``node`` gives: a sum or a product of whole numbers is whole."""
        spec = self._type_spec_from_expr(node)
        if (spec is None or spec.kind != "matrix" or not is_number_type(spec.element)
                or self._type_spec_to_cpp(spec) == "PineMatrix"):
            return value
        return matrix_of(self._type_spec_to_cpp(spec),
                         self._type_spec_to_cpp(self._held_type_spec(spec)), value)

    def _engine_array(self, node) -> str | None:
        """How the engine gives the array ``node`` (``_ENGINE_ARRAYS``), None for
        an array that the generated C++ makes or holds itself."""
        if isinstance(node, Ternary):
            kind = self._engine_array(node.true_val)
            return kind if kind == self._engine_array(node.false_val) else None
        callee = getattr(node, "callee", None)
        if not isinstance(callee, MemberAccess) or callee.member not in _ENGINE_ARRAY_NAMES:
            return None
        spec, written = self._typed_user_method_info(callee.object, callee.member)
        if written is not None:
            return None
        return (_ENGINE_ARRAYS.get((getattr(spec, "kind", None), callee.member))
                or _ENGINE_ARRAYS.get(
                    (ValueBindings.namespace_name(callee.object), callee.member)))

    def _script_array(self, node, cpp: str) -> str:
        """``cpp``, the value of ``node``, in the C++ type of the script's own
        arrays: a ``T&`` takes no other, and neither does the other value of a
        ``?:``. With a slice or a concat that type is no ``std::vector``
        (``array_slice.py``)."""
        kind = self._engine_array(node)
        if kind is None or (kind == "vector"
                            and not getattr(self, "_uses_array_slice_views", False)):
            return cpp
        spec = self._type_spec_from_expr(node)
        if spec is None or spec.kind != "array":
            return cpp
        return f"{self._type_spec_to_cpp(spec)}({cpp})"

    def _array_for_method(self, node, method: str) -> str:
        """The C++ of the array ``node`` for ``method``. The keys and the values
        of a map are read where they are, as far as the method only reads."""
        cpp = self._visit_expr(node)
        if method in _NEEDS_THE_WHOLE_ARRAY and self._engine_array(node) == "sequence":
            return self._script_array(node, cpp)
        return cpp

    def _reads_same_list_twice(self, node: ASTNode | None) -> bool:
        """Whether reading the list of this call again finds the same list and
        changes nothing: a name, a field, or an entry of another collection."""
        callee = getattr(node, "callee", None)
        if not isinstance(callee, MemberAccess):
            return False
        receiver = callee.object
        if isinstance(receiver, Identifier) and receiver.name == "array":
            receiver = node.args[0] if node.args else node.kwargs.get("id")
        user_methods = self._wide_method_call_bindings()
        return not any(
            isinstance(part, FuncCall) and (
                id(part) in user_methods
                or not isinstance(part.callee, MemberAccess)
                or part.callee.member not in ("get", "first", "last", "size"))
            for part in self._walk_ast(receiver)
        )

    def _array_receiver_once_expr(
        self, array_expr: str, args: list[str], lower_receiver,
        reread: bool = False,
    ) -> str:
        """Lower an array method without duplicating its receiver evaluation.

        ``ARRAY_METHODS`` is intentionally a compact table of expression
        templates.  Many templates need the receiver more than once (for
        example ``begin()`` + ``end()``).  Substituting a temporary-producing
        receiver directly into those slots creates distinct objects, so the
        resulting iterator range is invalid.  Render first with a fresh token;
        when the template uses it repeatedly and the real receiver is not a
        plain identifier lvalue, bind it to one lambda-local forwarding
        reference and render every use through that binding.  The lambda's
        deduced ``auto`` return copies scalar results before a temporary
        receiver dies; mutations still reach lvalue arrays through the
        forwarding reference. Without slice storage, single-use and
        plain-identifier lowerings remain byte-for-byte unchanged. Slice
        storage always establishes the receiver before staged call arguments
        and materializes bool reads before temporary receiver destruction.
        ``reread`` marks a receiver that may stand in the text twice.
        """
        counter = getattr(self, "_array_receiver_counter", 0)
        occupied = "\n".join((array_expr, *args))
        while True:
            receiver = f"__pf_array_receiver_{counter}"
            counter += 1
            if receiver not in occupied:
                break
        self._array_receiver_counter = counter

        lowered = lower_receiver(receiver)
        if (not getattr(self, "_uses_array_slice_views", False)
                and (reread or lowered.count(receiver) <= 1 or array_expr.isidentifier())):
            return lower_receiver(array_expr)
        return (
            f"[&]() {{ auto&& {receiver} = ({array_expr}); "
            f"return {lowered}; }}()"
        )

    def _rejoin_string_units(self, value: str) -> str:
        if getattr(self, "_may_split_utf16", False):
            self._uses_tv_string_units = True
            return f"::_pf_u16_rejoin({value})"
        return value

    def _operations_of(self, node: ASTNode | None):
        """The operations of the version that wrote ``node``: a library's line
        outside its functions stands among the script's own."""
        dialect = (getattr(node, "annotations", None) or {}).get("source_dialect")
        return self._body_ops if dialect is None else dialect.grammar.operations

    def _array_operation(self, method: str, node: ASTNode | None):
        """Bind the Pine code's index rule before choosing how to record a write."""
        indexed = ARRAY_INDEX_METHODS.get(method)
        if indexed is not None:
            index = (_absolute_index if self._operations_of(node).array_index == "nonnegative"
                     else _end_relative_index)
            operation = partial(indexed, index=index)
        else:
            operation = ARRAY_METHODS[method]

        adapter = self._array_write_adapter(node, method)
        if adapter is None:
            return operation
        if indexed is not None:
            return partial(operation, journal=adapter)
        return lambda recv, args: journal_array_method(recv, method, args, adapter)

    def _array_method_expr(
        self, array_expr: str, method: str, args: list[str],
        spec: TypeSpec | None = None, node: ASTNode | None = None,
    ) -> str:
        """Lower ``arr.method(...)`` to its C++ form, validating numeric requirements."""
        note_list_method(self, node, method, args, self._type_spec_to_cpp(
            spec or TypeSpec.array(TypeSpec.primitive("float"))))
        checked_concat = method == "concat" and has_history_concat(node)
        if self._uses_nullable_array_ids() or checked_concat:
            array_expr = (f"({array_expr})._pf_concat_target(this->bar_index_)" if checked_concat
                          else f"_pf_array_id({array_expr})")
            if method in ("covariance", "concat") and args:
                args = [f"_pf_array_id({args[0]})", *args[1:]]
        if method == "concat":
            if len(args) != 1:
                self._codegen_error(node, f"array.{method}: wrong number of arguments")
            if getattr(self, "_slice_concat_cpp", None) is not None:
                return (
                    f"::{self._slice_concat_cpp}(({array_expr}), "
                    f"[&]() -> decltype(auto) {{ return ({args[0]}); }}, _PF_LIST_MOST)"
                )
        spec = spec or TypeSpec.array(TypeSpec.primitive("float"))
        arr_cpp_type = self._type_spec_to_cpp(spec)
        elem_cpp = self._type_spec_to_cpp(spec.element) if spec.element is not None else "double"
        if method == "copy":
            lower_receiver = (
                (lambda recv: f"{self._slice_copy_cpp}({recv})")
                if getattr(self, "_uses_array_slice_views", False) else
                (lambda recv: f"{arr_cpp_type}({recv})")
            )
        elif method == "slice":
            # Endpoint checks and argument evaluation order stay in the
            # shared helper. Storage lowering covers the whole translation
            # unit so the window survives callable and record boundaries.
            lower_receiver = lambda recv: checked_array_slice(
                recv, args, result_type=arr_cpp_type,
                view_function=self._slice_view_cpp,
            )
        elif method == "join" and elem_cpp == "std::string":
            join_args = list(args) or ['std::string("")']
            result = self._rejoin_string_units("__pf_r.done()")
            lower_receiver = lambda recv: evaluate_args_once(
                join_args, ARRAY_ARGS_READ_REPEATEDLY["join"],
                lambda a: f"[&](){{ ::_PFText __pf_r; for(size_t __pf_i=0;__pf_i<{recv}.size();__pf_i++){{ if(__pf_i>0)__pf_r+={a[0]}; __pf_r+={recv}[__pf_i]; }} return {result}; }}()",
                "_pf_array_a",
            )
        else:
            numeric_only = {
                "sum", "avg", "min", "max", "range", "stdev", "variance", "median",
                "mode", "percentile_linear_interpolation", "percentile_nearest_rank",
                "percentrank", "abs", "standardize", "covariance", "binary_search",
                "binary_search_leftmost", "binary_search_rightmost", "sort_indices",
            }
            if (method in numeric_only and elem_cpp not in ("double", "int", "int64_t")
                    and not (method == "sort_indices" and elem_cpp == "std::string")):
                self._codegen_error(
                    None,
                    f"array.{method} requires a numeric array",
                    hint="Use numeric arrays for aggregate/statistical array functions.",
                )
            # A drawing or an object has no order, no text and no truth value.
            element_type = {"sort": "float", "join": "string",
                            "every": "bool", "some": "bool"}.get(method)
            if (element_type is not None and spec.element is not None
                    and spec.element.kind == "udt"):
                self._codegen_error(node, *render_diagnostic("PF-E2095", {
                    "function_name": f"array.{method}",
                    "argument_type": public_type_name(spec),
                    "parameter_type": f"array<{element_type}>",
                    "name": "id",
                }))
            if method not in ARRAY_METHODS:
                # Every call asks the table before it comes here. One that
                # doesn't is refused at its place.
                self._codegen_error(expr_start(node), *render_diagnostic(
                    "PF-E1056", {"name": method}))
            # Pine evaluates call arguments before entering the array
            # calculation, even when an empty receiver makes the result ``na``.
            # The empty guards in these methods must therefore consume a
            # one-evaluation binding rather than leaving the original argument
            # expression after the guard.  Build the binding into
            # ``lower_receiver`` so a temporary receiver is still evaluated
            # first by ``_array_receiver_once_expr``.
            eager_scalar_arg_methods = {
                "stdev": (0,),
                "variance": (0,),
                "percentile_linear_interpolation": (0,),
                "percentile_nearest_rank": (0,),
            }
            slice_storage = getattr(self, "_uses_array_slice_views", False)
            eager_indices = eager_scalar_arg_methods.get(method, ())
            if slice_storage and method in {
                "unshift", "fill", "includes", "indexof", "lastindexof",
                "binary_search", "binary_search_leftmost", "binary_search_rightmost",
                "sort", "concat", "covariance",
            }:
                # No iterator may be obtained before a call argument that
                # can resize/rebind its source. The outer receiver binding
                # above precedes these source-ordered argument bindings.
                eager_indices = range(len(args))
            elif (len(args) == 1 and method in ("unshift", "fill")
                    and isinstance(node, FuncCall)):
                # These two write the array's iterators beside the value. A
                # script function that makes the value can change the array.
                value = node.kwargs.get("value", node.args[-1] if node.args else None)
                if (value is not None and self._expr_has_ordered_effect(value)
                        and self._expr_contains_user_call(value)):
                    eager_indices = (0,)
            bound_args = list(args)
            arg_bindings: list[tuple[str, str, str]] = []
            occupied = "\n".join((array_expr, *args))
            counter = getattr(self, "_array_arg_counter", 0)
            for arg_index in eager_indices:
                if arg_index >= len(args):
                    continue
                while True:
                    token = f"__pf_array_arg_{counter}"
                    counter += 1
                    if token not in occupied:
                        break
                bound_args[arg_index] = token
                binding_type = "auto"
                if slice_storage and method in {"concat", "covariance"}:
                    binding_type = "auto&&"
                elif (slice_storage and elem_cpp == "bool" and arg_index == 0
                      and method in {"unshift", "fill", "includes", "indexof", "lastindexof"}):
                    # Materialize vector<bool>'s proxy before later arguments
                    # can change the backing allocation.
                    binding_type = "bool"
                arg_bindings.append((token, args[arg_index], binding_type))
            self._array_arg_counter = counter

            operation = self._array_operation(method, node)
            if spec.element is not None and spec.element.name in DRAWING_ARENA:
                operation = DRAWING_ARRAY_SEARCHES.get(method, operation)
            elif method in POINT_ARRAY_SEARCHES and spec.element == TypeSpec.udt("chart.point"):
                if self._points_have_names:
                    operation = POINT_ARRAY_SEARCHES[method]
                else:
                    self.needs_point_names = True
                    operation = POINT_VALUE_ARRAY_SEARCHES[method]
            elif (spec.element is not None and spec.element.kind == "udt"
                  and spec.element.name in self._udt_defs):
                operation = RECORD_ARRAY_SEARCHES.get(method, operation)
            elif elem_cpp == "double":
                operation = FLOAT_ARRAY_SEARCHES.get(method, operation)
            if method == "sort_indices":
                index_cpp = self._element_cpp_type(TypeSpec.primitive("int"))
                note_list(self, node, f"std::vector<{index_cpp}>", 0)
                operation = partial(operation, element=index_cpp)
            elif method == "join" and (
                    self._element_is_double(spec.element)
                    or elem_cpp == "double" and self._joins_whole_numbers(node, spec)):
                operation = partial(operation, whole=True)
            elif method == "join" and elem_cpp == "double":
                operation = partial(operation, write=(
                    "::_pf_tv_item<const int>"
                    if self._shows_whole_numbers(self._joined_list(node)) else "::_pf_tv_plain"))
            elif method == "get" and elem_cpp == "int64_t" and is_number_type(spec.element):
                operation = partial(operation, wide_numbers=True)

            def lower_receiver(recv: str) -> str:
                lowered = evaluate_args_once(
                    bound_args, ARRAY_ARGS_READ_REPEATEDLY.get(method, ()),
                    lambda a: operation(recv, a), "_pf_array_a",
                )
                if (getattr(self, "_uses_array_slice_views", False)
                        and method in {
                            "median", "percentile_linear_interpolation",
                            "percentile_nearest_rank",
                        }):
                    # These calculations sort a private working array.
                    # An implicit view copy would sort the source elements.
                    lowered = lowered.replace(
                        f"auto __pf_c={recv};",
                        f"auto __pf_c={self._slice_copy_cpp}({recv});",
                    )
                for token, original, binding_type in reversed(arg_bindings):
                    lowered = (
                        f"[&](){{ {binding_type} {token}=({original}); "
                        f"return {lowered}; }}()"
                    )
                return lowered

        if (elem_cpp == "bool" and method in {"get", "first", "last"}
                and (getattr(self, "_uses_array_slice_views", False)
                     or getattr(self, "_security_fallback_frame", None) is not None)):
            # The receiver-once scope, or a requested function that is run on
            # the spot, can own the bool array. Convert its proxy while that
            # scope still owns the backing allocation.
            read_receiver = lower_receiver
            lower_receiver = lambda recv: f"bool({read_receiver(recv)})"
        try:
            # The size check of a push reads its list once more.
            lowered = self._array_receiver_once_expr(
                array_expr, args, lower_receiver,
                reread=method == "push" and self._reads_same_list_twice(node))
            if (method == "sort_indices" and self._holds_wide_elements(node)
                    and not self._element_is_double(TypeSpec.primitive("int64"))):
                # Places have 32 bits; this array is kept with 64-bit numbers.
                note_list(self, node, "std::vector<int64_t>", 0)
                return int64_array(lowered)
            return lowered
        except IndexError:
            self._codegen_error(node, f"array.{method}: wrong number of arguments")

    def _map_method_expr(
        self, map_expr: str, method: str, args: list[str], spec: TypeSpec | None = None,
        node: ASTNode | None = None,
    ) -> str:
        """Lower a Pine map operation to the ordered, alias-preserving runtime.

        ``PineMap`` owns all missing-value, insertion-order and explicit-copy
        semantics.  Keeping this lowering as a direct method delegation also
        guarantees that each receiver and argument expression occurs exactly
        once; the typed-parameter lane may still wrap arguments to impose
        Pine's source evaluation order.
        """
        key_type = self._map_key_type(spec)
        if key_type and method == "keys":
            return f"{codec(self, key_type)}::keys({map_expr}.keys())"
        if key_type and method in KEY_ARGUMENT:
            args = [f"{codec(self, key_type)}::encode({args[0]})", *args[1:]]
        if method == "put":
            return f"{map_expr}.put({args[0]}, {args[1]})"
        if method == "get":
            return f"{map_expr}.get({args[0]})"
        if method == "remove":
            return f"{map_expr}.remove({args[0]})"
        if method == "contains":
            return f"{map_expr}.contains({args[0]})"
        if method == "size":
            return f"{map_expr}.size()"
        if method == "clear":
            return f"{map_expr}.clear()"
        if method == "keys":
            return f"{map_expr}.keys()"
        if method == "values":
            return f"{map_expr}.values()"
        if method == "copy":
            return f"{map_expr}.copy()"
        if method == "put_all":
            return f"{map_expr}.put_all({args[0]})"
        self._codegen_error(expr_start(node), *render_diagnostic(
            "PF-E1057", {"name": method}))

    # ------------------------------------------------------------------
    # Whole-expression / declaration-level inference
    # ------------------------------------------------------------------

    def _numeric_na_bindings(self):
        """Inventory declarations for nullable global and persistent storage."""
        cached = getattr(self, "_numeric_na_bindings_cache", None)
        if cached is not None:
            return cached
        bindings = {}
        declarations = {}
        declaration_scopes = {
            (sym.name, sym.loc.file, sym.loc.line, sym.loc.col): sym.scope
            for scope in self.ctx.symbols.all_scopes
            for sym in scope.symbols.values()
            if sym.loc is not None
        }
        for owner, body in [
            ("", [stmt for stmt in self.ctx.ast.body
                  if not isinstance(stmt, (FuncDef, MethodDef))]),
            *((name, fi.node.body) for name, fi in self._func_info_map.items()
              if fi.node is not None),
        ]:
            for stmt in body:
                for node, _depth in iter_ast_nodes(stmt):
                    if isinstance(node, VarDecl):
                        declarations[id(node)] = (node, owner)
                        scope = (
                            declaration_scopes.get((
                                node.name, node.loc.file, node.loc.line, node.loc.col,
                            ))
                            if node.loc is not None else None
                        )
                        bindings.setdefault((owner, node.name), []).append((node, scope))
        self._numeric_na_declarations = declarations
        self._numeric_na_bindings_cache = bindings
        return self._numeric_na_bindings_cache

    def _numeric_na_value(self, node, owner: str = "", seen=None) -> bool:
        """Follow nullable numeric selections without crossing callable boundaries."""
        if node is None:
            return False
        seen = set() if seen is None else seen
        key = (owner, id(node))
        if key in seen:
            return False
        seen.add(key)
        if isinstance(node, Ternary):
            return (self._is_na_expr(node.true_val)
                    or self._is_na_expr(node.false_val)
                    or self._numeric_na_value(node.true_val, owner, seen)
                    or self._numeric_na_value(node.false_val, owner, seen))
        if isinstance(node, (ExprStmt, VarDecl)):
            if (isinstance(node, VarDecl) and (node.is_var or node.is_varip)
                    and node.type_hint != "int"):
                return False
            value = node.expr if isinstance(node, ExprStmt) else node.value
            return self._numeric_na_value(value, owner, seen)
        if isinstance(node, Assignment):
            return self._numeric_na_value(node.target, owner, seen)
        if isinstance(node, (ForStmt, ForInStmt, WhileStmt)):
            return self._numeric_na_value(
                self._selection_terminal_expr(node.body), owner, seen,
            )
        if isinstance(node, IfStmt):
            return self._selection_contains_bare_na(node) or any(self._numeric_na_value(
                self._selection_terminal_expr(body), owner, seen,
            ) for body in (node.body, node.else_body) if body)
        if isinstance(node, SwitchStmt):
            return self._selection_contains_bare_na(node) or any(self._numeric_na_value(
                self._selection_terminal_expr(body), owner, seen,
            ) for body in [*(body for _case, body in node.cases),
                           node.default_body] if body)
        if isinstance(node, BinOp) and node.op in {"+", "-", "*", "/", "%"}:
            return (self._numeric_na_value(node.left, owner, seen)
                    or self._numeric_na_value(node.right, owner, seen))
        if isinstance(node, UnaryOp) and node.op in {"+", "-"}:
            return self._numeric_na_value(node.operand, owner, seen)
        if isinstance(node, Subscript):
            return self._numeric_na_value(node.object, owner, seen)
        if isinstance(node, Identifier):
            bindings = self._numeric_na_bindings()
            binding_scope = self.ctx.identifier_binding_scopes.get(id(node))
            fi = self._func_info_map.get(owner)
            parameter_scope = (
                f"method_{fi.udt_type_name}_{fi.node.name}"
                if fi is not None and getattr(fi, "is_udt_method", False)
                else f"func_{fi.node.name}" if fi is not None else None
            )
            if (fi is not None and node.name in fi.node.params
                    and binding_scope in (None, parameter_scope)):
                return False
            scope = (
                owner if binding_scope != "global" and (owner, node.name) in bindings
                else ""
            )
            values = [
                value for value in bindings.get((scope, node.name), ())
                if binding_scope in (None, value[1])
            ]
            # A raw name shared by multiple lexical bindings is not proof
            # that this identifier reads the nullable declaration.
            return (len(values) == 1
                    and self._numeric_na_value(values[0][0], scope, seen))
        return False

    def _numeric_na_global(self, name: str, seen=None) -> bool:
        """Recognize a declared nullable int and the globals bound to it."""
        seen = set() if seen is None else seen
        if name in seen:
            return False
        seen.add(name)
        if self._numeric_na_member(name):
            return True
        value = getattr(self.ctx, "global_expr_map", {}).get(name)
        if self._global_hint_names().get(name) == "int" and self._numeric_na_value(value):
            return True
        return self._numeric_na_global_value(value, seen)

    def _numeric_na_global_value(self, value, seen) -> bool:
        """Follow changed global storage without widening untyped ternaries."""
        if isinstance(value, Identifier):
            return self._numeric_na_global(value.name, seen)
        if isinstance(value, (IfStmt, SwitchStmt)):
            spec = self._type_spec_from_expr(value)
            return (spec is not None and spec.kind == "primitive"
                    and spec.name in {"int", "int64"}
                    and self._selection_contains_bare_na(value))
        if isinstance(value, Ternary):
            return any(self._numeric_na_global_value(arm, seen)
                       for arm in (value.true_val, value.false_val))
        if isinstance(value, BinOp) and value.op in {"+", "-", "*", "/", "%"}:
            return any(self._numeric_na_global_value(arm, seen)
                       for arm in (value.left, value.right))
        if isinstance(value, UnaryOp) and value.op in {"+", "-"}:
            return self._numeric_na_global_value(value.operand, seen)
        if isinstance(value, Subscript):
            return self._numeric_na_global_value(value.object, seen)
        return False

    def _numeric_na_member(self, name: str) -> bool:
        """Resolve persistent storage by declaration identity, including clones."""
        info = getattr(self, "_runtime_scalar_var_init_by_member", {}).get(name)
        if info is None or info["ptype"] != PineType.INT:
            return False
        self._numeric_na_bindings()
        declaration = self._numeric_na_declarations.get(info["node_id"])
        return (declaration is not None
                and (declaration[0].type_hint == "int"
                     or (isinstance(declaration[0].value, (IfStmt, SwitchStmt))
                         and self._selection_contains_bare_na(declaration[0].value)))
                and self._numeric_na_value(
                    declaration[0].value, declaration[1],
                ))

    def _persistent_scalar_cpp_type(self, name, ptype, declaration=None) -> str:
        """Use the same integer width for a member, its clones and its seed."""
        return self._index_int_type(
            self._ordinary_persistent_type(name, ptype, declaration),
            getattr(self, "_index_int_members", {}).get(name))

    def _ordinary_persistent_type(self, name, ptype, declaration=None) -> str:
        cpp_type = PINE_TYPE_TO_CPP.get(ptype, "double")
        if cpp_type == "int" and (
                self._numeric_na_member(name)
                or self._is_int64_builtin_init(
                    declaration.name if declaration is not None else name, declaration)):
            cpp_type = "int64_t"
        return cpp_type

    def _type_for_decl(self, node: VarDecl) -> str:
        with self._ordinary_int_reads():
            cpp = self._ordinary_decl_type(node)
        if cpp.endswith("&") and (
                isinstance(node.value, (IfStmt, SwitchStmt))
                or (id(node), node.name) in self._writes_by_decl
                or self._collection_lvalue_selection_spec(node.value) is None):
            # An array parameter is a reference to the caller's array. A name that is
            # given its array later, or another one, has a place of its own, and so has
            # a choice in which one of the arrays is new.
            cpp = cpp.removesuffix("&")
        return self._index_int_type(cpp, (id(node), node.name))

    def _made_collection_type(self, value, spec: TypeSpec | None) -> str | None:
        """The C++ type of ``value``, whose type is ``spec``, where it is the name
        of an array, a map or a matrix that a function or a loop makes, or a choice
        of such names. ``_infer_type`` doesn't know what these make: it takes the
        name for a number, or for the script's variable of that name. None for any
        other value."""
        if spec is None or spec.kind not in {"array", "map", "matrix"}:
            return None
        own, told = self._type_spec_to_cpp(spec), self._infer_type(value)
        unknown = told in (*NA_SCALAR_CPP, "bool", "std::string") or any(
            isinstance(name, Identifier) and name.name in self._current_func_collection_specs
            and name.name not in self._current_func_local_types
            for name in self._chosen_values(value))
        return own if unknown and told.removesuffix("&") != own else None

    def _ordinary_decl_type(self, node: VarDecl) -> str:
        """Determine the C++ type for a ``VarDecl``: explicit hint, then symbol, then RHS inference."""
        local_type = self._nullable_local_array_type(node)
        if local_type:
            return local_type
        if (node.annotations or {}).get(FLOAT_REASSIGNMENT):
            return "double"
        if isinstance(node.value, (IfStmt, SwitchStmt)):
            spec = self._type_spec_from_expr(node.value)
            if (spec is not None and spec.kind == "primitive"
                    and spec.name in {"int", "int64"}
                    and self._selection_contains_bare_na(node.value)):
                return self._selection_result_cpp_type(node.value, spec)
        plan = getattr(self, "_array_widths", None)
        if plan is not None:
            spec = plan.specs.get(id(node)) or (
                self._type_spec_from_hint_name(node.type_hint)
                or self._type_spec_from_expr(node.value))
            wide_spec = plan.widen(spec, plan.nodes.get(id(node), ()))
            if wide_spec != spec:
                return self._type_spec_to_cpp(wide_spec)
            if (getattr(self, "_security_names", ()) and spec is not None
                    and spec.kind == "array" and isinstance(node.value, (Identifier, Ternary))):
                # What follows doesn't know the arrays of a function that a request runs.
                return self._type_spec_to_cpp(spec)
        if (not node.type_hint and not getattr(self, "_security_names", ())
                and isinstance(node.value, (Identifier, Ternary, IfStmt, SwitchStmt))):
            # Another name for something that the function or the loop has made. In a
            # function a name can hide an array of the script: the analyzer tells
            # them apart, and a name that it knows no type of is no such thing.
            made = self._made_collection_type(
                node.value,
                self._local_collection_spec(node) if id(node) in self._callable_collection_bindings
                else self._type_spec_from_expr(node.value))
            if made is not None:
                return made
        if (node.type_hint == "int"
                and not getattr(self, "_active_func_name", None)
                and self._numeric_na_value(node.value)):
            return "double"
        def promote_wide_int(cpp_type: str) -> str:
            if cpp_type != "int":
                return cpp_type
            owner = self._func_info_map.get(
                getattr(self, "_active_func_name", "") or ""
            )
            if self._expr_returns_wide_int(
                node.value,
                owner,
                set(),
                getattr(self, "_active_call_site_idx", None),
            ) or self._is_int64_builtin_init(node.name, node):
                return "int64_t"
            return cpp_type

        if node.type_hint:
            spec = self._type_spec_from_hint_name(node.type_hint)
            if spec is not None:
                return promote_wide_int(self._type_spec_to_cpp(spec))
            return promote_wide_int(
                PINE_TYPE_TO_CPP.get(node.type_hint, "double")
            )
        primitive_type = self.ctx.primitive_block_shadow_types.get(id(node))
        if primitive_type is not None:
            return promote_wide_int(PINE_TYPE_TO_CPP[primitive_type])
        # The analyzer records exact callable-local collection bindings before
        # its lexical scopes are popped.  In particular, an inferred local
        # such as ``selected = cond ? na : global_map`` has a map TypeSpec even
        # though generic C++ expression inference sees ``na`` as ``double``.
        # Consume nullable map/matrix forms here. Arrays still lack a runtime
        # null-ID representation and retain their established inference path.
        captured = self._callable_collection_bindings.get(id(node))
        if captured is not None and captured.kind in {"map", "matrix"}:
            return self._type_spec_to_cpp(captured)
        # Drawing handle local (L-N6): a hintless local whose RHS resolves to a
        # drawing udt must declare as the handle struct, not the analyzer's
        # scalar default. Covers ``ln = arr.get(i)``, alias ``b = a``, field read
        # ``lvl.ln``, and ``c = a.copy()``. Also records _udt_var_types so later
        # uses (``ln.set_x2(...)`` / ``ln.slope()``) resolve to the drawing udt.
        if getattr(self, "_uses_drawing", False):
            rhs_spec = self._type_spec_from_expr(node.value)
            if (rhs_spec is not None and rhs_spec.kind == "udt"
                    and rhs_spec.name in DRAWING_TYPE_TO_CPP):
                self._udt_var_types.setdefault(node.name, rhs_spec.name)
                return DRAWING_TYPE_TO_CPP[rhs_spec.name]
            # Scalar drawing getter local (get_text -> std::string, etc.).
            if isinstance(node.value, FuncCall):
                _dret = self._drawing_call_return_cpp(node.value)
                if _dret is not None:
                    return _dret
        local = self._builtin_local_symbol(node)
        if local is not None:
            if local.type_spec is not None:
                return promote_wide_int(self._type_spec_to_cpp(local.type_spec))
            if local.pine_type not in (PineType.UNKNOWN, PineType.VOID):
                return promote_wide_int(PINE_TYPE_TO_CPP[local.pine_type])
        # Analyzer scopes are popped before codegen, so ctx.symbols.resolve may
        # find a same-named global instead of this active callable's plain
        # local.  The local binding is known from the emitted body inventory;
        # infer it from its own RHS rather than borrowing the global's PineType.
        if node.name in getattr(self, "_current_func_locals", set()):
            return promote_wide_int(self._infer_type(node.value))
        sym = self.ctx.symbols.resolve(node.name)
        own = self._own_cpp_type(node, sym)
        if own is not None:
            return promote_wide_int(own)
        if sym is not None:
            inferred = self._infer_type(node.value)
            if inferred.startswith("std::vector<"):
                return inferred
            cpp_type = PINE_TYPE_TO_CPP.get(sym.pine_type, "double")
            if cpp_type != "double" or sym.pine_type != PineType.UNKNOWN:
                return promote_wide_int(cpp_type)
        return promote_wide_int(self._infer_type(node.value))

    def _apart_member(self, name: str) -> tuple[VarDecl, PineType] | None:
        """The declaration and the type behind the member ``name`` of a
        variable that another one shares its written name with."""
        apart = getattr(self, "_apart_members", None)
        if apart is None:
            apart = self._apart_members = {
                member: (decl, ptype)
                for decl, member, ptype, _init, _callable
                in self.ctx.var_member_metadata_by_node.values()
                if member != decl.name
            }
        return apart.get(name)

    def _series_type_for(self, name: str) -> str:
        cpp = self._ordinary_series_type(name)
        key = getattr(self, "_index_int_series", {}).get(name)
        return self._index_int_type(cpp, key) if key else cpp

    def _ordinary_series_type(self, name: str) -> str:
        """C++ element type for a series variable's history buffer."""
        from .tables import INT64_BUILTIN_IDENTIFIERS, INT64_BUILTINS
        if name in getattr(self.ctx, "requested_string_history_globals", {}):
            return "std::string"
        # A bare int64 bar builtin used as a history series (``time[1]``) needs an
        # int64_t buffer: epoch-ms overflow int32 and the na sentinel would be
        # misdetected. ``_is_int64_builtin_init`` only matches user vars whose
        # init RHS is such a builtin, so also match the builtin name directly.
        if name in INT64_BUILTINS:
            return "int64_t"
        apart = self._apart_member(name)
        if apart is not None:
            # As under a written name that nothing else shares.
            decl, ptype = apart
            return (self._ordinary_persistent_type(name, ptype, decl)
                    if ptype in (PineType.INT, PineType.STRING) else "double")
        if self._numeric_na_member(name):
            return "int64_t"
        handle = self._series_handle_cpp_type(name)
        if handle is not None:
            return handle
        unknown = (None, PineType.UNKNOWN, PineType.NA, PineType.VOID)
        local = self._callable_series_local_symbol(name)
        if (local is not None and local.pine_type in unknown
                and getattr(self, "_active_func_name", None)):
            # The function that is written declares it, and no type is known.
            # Its member holds decimals (below), also where the script has a
            # variable of this name.
            return "double"
        sym = self._variable_symbol(name)
        keeper = self._history_declaration_symbol(name)
        if (keeper is not None and sym is not None and sym is not keeper
                and sym.pine_type != keeper.pine_type):
            # The script's variable of this name holds another type: it is
            # not the variable whose history is read.
            sym = None
        elif self._numeric_na_global(name):
            return "int64_t" if sym is not None and sym.pine_type == PineType.INT else "double"
        if sym is None and keeper is not None:
            private = name in self._private_history_names
            if private or (local is None and keeper.pine_type == PineType.STRING):
                local = keeper
            # Whole numbers stay 64 bits wide, as a callable's are under a
            # name that nothing else shares.
            if private and keeper.pine_type != PineType.INT:
                sym = keeper
        local_decl = getattr(local, "_pf_decl_node", None)
        width_sym = sym if sym is not None else local
        if local is not None and local.pine_type == PineType.INT and (
                sym is None or sym is local or not getattr(sym, "is_series", False)):
            width_sym = local
        else:
            local_decl = None
        # Only integer locals need the declaration-specific width lookup.
        # Other families keep the established symbol lookup and double fallback:
        # a decimal that holds a time is read as a double, from a block too.
        typed = width_sym if width_sym is not None else keeper
        kind = typed.pine_type if typed is not None else None
        if (kind in (PineType.FLOAT, PineType.BOOL, PineType.STRING)
                or kind in unknown and self._is_own_history(name)):
            # No width to look for. A function's variable without a known type
            # has a member of decimals, so all that is written to it is one,
            # and a whole number that is missing stays missing. The first
            # buffer still fills the table of wide names, while no function is
            # being emitted.
            self._wide_int_provenance()
        elif self._is_int64_builtin_init(name, local_decl):
            if local is not None and local.pine_type == PineType.FLOAT:
                return "double"
            return "int64_t"
        if sym is not None:
            # ``last_bar_time`` is a time as long as the script declares no variable of that name.
            if name in INT64_BUILTIN_IDENTIFIERS and getattr(sym, "_pf_decl_node_id", None) is None:
                return "int64_t"
            return PINE_TYPE_TO_CPP.get(sym.pine_type, "double")
        if local is not None and local.pine_type == PineType.INT:
            if local_decl is not None and (local_decl.is_var or local_decl.is_varip):
                return self._ordinary_persistent_type(name, PineType.INT, local_decl)
            return "int64_t"
        if local is not None and local.pine_type == PineType.STRING:
            # A function's or a block's string whose history is read
            # (``tag[1]``) is a string series, as a global one is: its member
            # was a series of doubles, and every push of a string into it
            # failed to compile.
            return "std::string"
        return "double"

    def _series_handle_type_name(self, name: str) -> str | None:
        """The user-defined or drawing type (``Cell``, ``box``) of the
        history-read variable ``name``, else None. Such a variable holds a
        reference, and its history the references it held: ``(c[1]).v`` reads
        the object ``c`` held one bar back as it is now (fixtures/
        udt_history_tv; Pine v6 User Manual, "Type system": value vs.
        reference types). The declaration that keeps the history decides.
        Where none does (a parameter), or several do, every scope's
        history-read variable of that spelling must hold the same type; any
        other variable keeps the buffer it always had. Cached per name."""
        cache = self.__dict__.setdefault("_series_handle_type_cache", {})
        if name in cache:
            return cache[name]
        found: set[str] = set()
        keeper = self._history_declaration_symbol(name)
        for sym in ([keeper] if keeper is not None else [
                scope.symbols.get(name) for scope in self.ctx.symbols.all_scopes]):
            if sym is None or not getattr(sym, "is_series", False):
                continue
            spec = getattr(sym, "type_spec", None)
            if (spec is None or spec.kind != "udt"
                    or not (spec.name in DRAWING_TYPE_TO_CPP
                            or spec.name in self._udt_defs)):
                found = set()
                break
            found.add(spec.name)
        cache[name] = next(iter(found)) if len(found) == 1 else None
        return cache[name]

    def _series_handle_cpp_type(self, name: str) -> str | None:
        """The handle such a variable stores per bar (``Series<Cell>``,
        ``Series<Box>``; a na reference is the handle's ``T{}``), else
        None (``_series_handle_type_name``)."""
        udt = self._series_handle_type_name(name)
        if udt is None:
            return None
        return self._type_spec_to_cpp(TypeSpec.udt(udt))

    def _builtin_local_symbol(self, node):
        """Recover a builtin-shadowing declaration from its own callable scope."""
        if node.name not in sigs.BUILTIN_VARIABLES:
            return None
        declaration = (
            node if isinstance(node, VarDecl)
            else self.ctx.identifier_binding_nodes.get(id(node))
        )
        if declaration is None:
            return None
        symbols = getattr(self, "_builtin_local_symbols", None)
        if symbols is None:
            symbols = self._builtin_local_symbols = {}
            for scope in self.ctx.symbols.all_scopes:
                owner = scope
                while (owner is not None
                       and not owner.name.startswith(("func_", "method_"))):
                    owner = owner.parent
                if owner is None:
                    continue
                for symbol in scope.symbols.values():
                    declared = getattr(symbol, "_pf_decl_node", None)
                    if (symbol.name in sigs.BUILTIN_VARIABLES
                            and isinstance(declared, VarDecl)):
                        symbols[id(declared)] = symbol
        return symbols.get(id(declaration))

    def _own_cpp_type(self, node, script) -> str | None:
        """The C++ type of a function's own name (a variable that ``node``
        declares, or a name that it reads), where the type of ``script``, the
        script's variable of that name, can't hold its value. Else None."""
        if script is None:
            return None
        decl = (node if isinstance(node, VarDecl)
                else self.ctx.identifier_binding_nodes.get(id(node)))
        own = self.ctx.callable_name_types.get(id(decl if isinstance(decl, VarDecl) else node))
        if own is None:
            return None
        if isinstance(decl, ForStmt):
            own = self._counted_loop(decl).counter_type, None
        slot, held = (
            self._type_spec_to_cpp(spec) if spec is not None else PINE_TYPE_TO_CPP[kind]
            for kind, spec in ((script.pine_type, script.type_spec), own))
        numbers = ("bool", "int", "int64_t", "double")
        given = own == (PineType.UNKNOWN, None)
        if given:
            # A parameter without a type, or a local made from one.
            held = self._security_given_type(node)
        if slot == held or slot in numbers and held in numbers[:numbers.index(slot)]:
            return None
        if given and held != "std::string":
            # A number is a float there, as under a name that nothing else has.
            return "double" if held in numbers else None
        return held

    def _variable_symbol(self, name: str):
        """The symbol the variable ``name`` resolves to.

        The symbol table keeps one name per scope, and a user function is
        defined in the global scope under its name, typed by what it
        returns. A function-local variable of the same spelling -- the
        ``float f`` series of another function beside ``f(x) =>
        str.tostring(x)`` -- resolved there once the analyzer had left its
        scope. Inside a function the variable is that function's own
        symbol; outside one, a series is the symbol of the function that
        keeps it (``func_series_vars``).
        """
        sym = self.ctx.symbols.resolve(name)
        if name not in getattr(self, "_func_names", ()):
            return sym
        active = getattr(self, "_active_func_name", None)
        if active:
            scope_names = {f"func_{active}"}
        else:
            scope_names = {
                f"func_{owner}"
                for owner, names in getattr(self.ctx, "func_series_vars", {}).items()
                if name in names
            }
        for scope in self.ctx.symbols.all_scopes:
            if scope.name in scope_names and name in scope.symbols:
                return scope.symbols[name]
        return sym

    def _history_declaration_symbol(self, name: str):
        """The symbol of the one declaration that keeps a history under
        ``name``, in whatever scope it stands: the script, a block, a loop's
        body, a callable, a tuple. None when none does, or several do. A
        ``var`` with a member of its own (``_apart_member``) isn't in the way
        of another variable of its name. A loop's own variable keeps no
        history."""
        keepers = getattr(self, "_history_keepers", None)
        if keepers is None:
            exact = getattr(self.ctx, "series_decl_bindings", None) or ()
            found: dict[str, dict] = {}
            for scope in self.ctx.symbols.all_scopes:
                for spelling, sym in scope.symbols.items():
                    key = (getattr(sym, "_pf_decl_node_id", None),
                           getattr(sym, "_pf_decl_binding_name", spelling))
                    if key in exact and not isinstance(
                            getattr(sym, "_pf_decl_node", None), (ForStmt, ForInStmt)):
                        found.setdefault(spelling, {})[key] = sym
            apart = {(node_id, decl.name) for node_id, (decl, member, *_rest)
                     in self.ctx.var_member_metadata_by_node.items() if member != decl.name}
            keepers = self._history_keepers = {}
            for spelling, symbols in found.items():
                if len(symbols) > 1:
                    symbols = {key: sym for key, sym in symbols.items() if key not in apart}
                if len(symbols) == 1:
                    [keepers[spelling]] = symbols.values()
        return keepers.get(name)

    def _callable_series_local_symbol(self, name: str):
        """The symbol of the function-local series ``name``: the one every
        function or method keeping it as a series (``func_series_vars``)
        declares with a VarDecl, else None when they disagree or none does.

        The same inventory holds history parameters, which have no local
        declaration. Their analyzer type must not replace the established
        na-aware fallback for a plain local initialized from ``param[k]``.
        """
        scope_names = {
            # A method ``Type.name`` scopes its body as ``method_Type_name``.
            f"method_{owner.replace('.', '_', 1)}" if "." in owner
            else f"func_{owner}"
            for owner, names in getattr(self.ctx, "func_series_vars", {}).items()
            if name in names
            and (not getattr(self, "_active_func_name", None)
                 or owner == self._active_func_name)
        }
        found = [
            scope.symbols[name]
            for scope in self.ctx.symbols.all_scopes
            if scope.name in scope_names and name in scope.symbols
            and isinstance(getattr(scope.symbols[name], "_pf_decl_node", None), VarDecl)
        ]
        if any(s.is_series for s in found):
            # A block's variable of the name that keeps no history has no say.
            found = [s for s in found if s.is_series]
        if not found or any(s.pine_type != found[0].pine_type for s in found):
            return None
        return found[0]

    def _series_param_element_cpp_type(
        self,
        func_info,
        index: int,
        call_site_idx: int | None = None,
        given=None,
    ) -> str:
        """Canonical element type for one history-referenced UDF parameter.

        A Pine parameter used as ``src[n]`` is a typed time series, not an
        implicitly-float series.  The old emitter hard-coded every such
        parameter as ``Series<double>``.  That happened to work for price
        sources, but rejected real ``series int``/``series bool`` bindings and
        let synthetic-expression bridges conceal the same mismatch by
        converting their values to double.

        Pine ``int`` also carries epoch-millisecond builtins such as ``time``.
        Use the codegen's existing wide integer representation at this
        callable boundary so one declared ``int`` parameter can safely accept
        both ``bar_index`` and timestamp values without narrowing.  Scalar
        integer values are widened when a synthetic bridge is required.
        ``given``: as in ``_call_param_spec``.
        """
        declared_specs = list(
            getattr(self.ctx, "func_declared_param_type_specs", {}).get(
                func_info.name, ()
            )
        )
        declared_spec = (
            declared_specs[index] if index < len(declared_specs) else None
        )
        # A parameter holding a user-defined object or a drawing keeps the
        # references its call passed (``_series_handle_cpp_type``).
        for candidate in (
            declared_spec, self._call_param_spec(func_info, index, call_site_idx, given),
        ):
            if (candidate is not None and candidate.kind == "udt"
                    and (candidate.name in DRAWING_TYPE_TO_CPP
                         or candidate.name in self._udt_defs)):
                return self._type_spec_to_cpp(candidate)
        # The caller's buffer and the parameter must agree on how to store the
        # previous value: it can be missing or keep the half of 5 / 2.
        node = func_info.node
        key = (id(node), node.params[index]) if node and index < len(node.params) else None
        integer = "double" if key in self._index_int_widths else "int64_t"
        # A declared type is authoritative across every written call. Only a
        # truly untyped slot may consult the per-callsite specialization map.
        spec = declared_spec
        if spec is not None and spec.kind == "primitive":
            if spec.name in ("int", "int64"):
                return integer
            if spec.name == "bool":
                return "bool"
            if spec.name == "color":
                return "int64_t"
            if spec.name == "float":
                return "double"
            if spec.name == "string":
                return "std::string"

        if call_site_idx is not None:
            variant = getattr(
                self.ctx, "func_callsite_param_types", {}
            ).get((func_info.name, call_site_idx))
            pine_type = (
                variant[index]
                if variant is not None and index < len(variant)
                else PineType.UNKNOWN
            )
            if pine_type == PineType.INT:
                return integer
            if pine_type == PineType.BOOL:
                return "bool"
            if pine_type == PineType.COLOR:
                return "int64_t"
            if pine_type == PineType.FLOAT:
                return "double"
            if pine_type == PineType.STRING:
                return "std::string"

        specs = list(getattr(func_info, "param_type_specs", ()) or ())
        spec = specs[index] if index < len(specs) else None
        if spec is not None and spec.kind == "primitive":
            if spec.name in ("int", "int64"):
                return integer
            if spec.name == "bool":
                return "bool"
            if spec.name == "color":
                return "int64_t"
            if spec.name == "float":
                return "double"
            if spec.name == "string":
                return "std::string"
        param_types = list(getattr(func_info, "param_types", ()) or ())
        pine_type = param_types[index] if index < len(param_types) else None
        if pine_type == PineType.INT:
            return integer
        if pine_type == PineType.BOOL:
            return "bool"
        if pine_type == PineType.COLOR:
            return "int64_t"
        if pine_type == PineType.STRING:
            return "std::string"
        return "double"

    def _callsite_callable_return_pine_type(
        self, func_info, call_site_idx: int | None
    ):
        if call_site_idx is not None:
            variant = getattr(
                self.ctx, "func_callsite_return_types", {}
            ).get((func_info.name, call_site_idx))
            if variant is not None and variant != PineType.UNKNOWN:
                return variant
        return getattr(func_info, "return_type", PineType.UNKNOWN)

    def _result_types(self, func_info, call: FuncCall, owner) -> set[PineType]:
        """What ``call`` of this function gives, in every copy of ``owner``,
        the function it stands in. Another call of the same function can give
        a number of the other type, or a color."""
        written = self.ctx.func_call_cs_map.get(id(call), (None, None))[1]
        copies = self.ctx.func_call_site_counts.get(owner.name, 0) if owner is not None else 0
        by_type = self.ctx.func_call_type_indices
        called = {by_type.get((owner.name, copy, id(call)), copy if written is None else written)
                  for copy in range(copies)}
        return {self._callsite_callable_return_pine_type(func_info, index)
                for index in called or {written}}

    def _func_int_return_uses_wide_history(
        self,
        func_info,
        seen: set[tuple] | None = None,
        call_site_idx: int | None = None,
    ) -> bool:
        """Whether an integer callable must preserve the ``int64_t`` family.

        History-referenced ``int`` parameters are one source of wide values,
        but not the only one.  A parameterless helper can capture ``time[1]``
        directly, and an otherwise-pure wrapper can return that helper.  The
        analyzer's Pine-level return type is intentionally just ``INT`` in all
        of those cases, so follow the terminal expression/call chain here to
        prevent the C++ callable boundary from narrowing epoch milliseconds.

        A callable that isn't typed an integer returns a double, which holds
        the time in ``nz(time[1])`` or ``c ? na : time``. It goes on doing so,
        but the walk of a value (``seen``) follows it: the slot may be an int.
        """
        return_type = self._callsite_callable_return_pine_type(
            func_info, call_site_idx)
        if return_type != PineType.INT and (
                seen is None
                or return_type in (PineType.BOOL, PineType.STRING, PineType.COLOR)):
            return False
        node = getattr(func_info, "node", None)
        if node is None:
            return False

        if seen is None:
            seen = set()
        func_name = getattr(func_info, "name", "")
        key = ("callable", func_name, call_site_idx)
        if key in seen:
            return False
        seen.add(key)

        series_names = self.ctx.func_series_vars.get(func_info.name, set())
        if return_type == PineType.INT and any(
            param in series_names
            and self._series_param_element_cpp_type(
                func_info, index, call_site_idx
            )
                == "int64_t"
            for index, param in enumerate(node.params)
        ):
            return True

        if not node.body:
            return False
        terminal = node.body[-1]
        if isinstance(terminal, ExprStmt):
            terminal = terminal.expr
        return self._holds_wide_int_constant(terminal) or self._expr_returns_wide_int(
            terminal, func_info, seen, call_site_idx
        )

    _NON_INTEGER_BINOPS = frozenset({
        "/", "==", "!=", "<", ">", "<=", ">=", "and", "or",
    })

    def _assignment_binding(self, target: Identifier) -> tuple[int, str] | None:
        # Assignment destinations need not have been visited as reads.
        return (self.ctx.identifier_decl_bindings.get(id(target))
                or ValueBindings.write_declaration(target))

    def _int_binding_inventory(self):
        """Collect sources and scoped names in one pass."""
        cached = getattr(self, "_int_value_bindings_cache", None)
        if cached is None:
            values, names, writes = {}, {}, []
            # The function each name, call and member in a function stands in.
            self._int_value_owners: dict[int, object] = {}
            bodies = [(None, [stmt for stmt in self.ctx.ast.body
                              if not isinstance(stmt, (FuncDef, MethodDef))])]
            bodies.extend((info, info.node.body) for info in self.ctx.func_infos
                          if info.node is not None)
            for lexical_owner, body in bodies:
                scope = lexical_owner.name if lexical_owner is not None else ""
                for node in (part for stmt in body for part, _ in iter_ast_nodes(stmt)):
                    if isinstance(node, VarDecl):
                        key = (id(node), node.name)
                        values[key] = [(node.value, lexical_owner)]
                        names.setdefault((scope, node.name), set()).add(key)
                        meta = self.ctx.var_member_metadata_by_node.get(id(node))
                        if meta is not None:
                            names.setdefault(("", meta[1]), set()).add(key)
                    elif isinstance(node, TupleAssign):
                        for index, name in enumerate(node.names):
                            if not name or name == "_":
                                continue
                            value = self._tuple_element_value(
                                node.value, index, lexical_owner)
                            key = (id(node), name)
                            values[key] = [value] if value is not None else []
                            names.setdefault((scope, name), set()).add(key)
                    elif (isinstance(node, Assignment)
                          and isinstance(node.target, Identifier)):
                        writes.append((node, lexical_owner))
                    elif (lexical_owner is not None
                          and isinstance(node, (Identifier, FuncCall, MemberAccess))):
                        self._int_value_owners[id(node)] = lexical_owner
            for node, lexical_owner in writes:
                key = self._assignment_binding(node.target)
                if key is None:
                    scope = lexical_owner.name if lexical_owner is not None else ""
                    if (lexical_owner is not None
                            and node.target.name in lexical_owner.node.params):
                        continue
                    candidates = names.get((scope, node.target.name), ())
                    if not candidates and scope:
                        candidates = names.get(("", node.target.name), ())
                    key = next(iter(candidates)) if len(candidates) == 1 else None
                if key in values:
                    values[key].append((self._assigned_value(node), lexical_owner))
            # Membership widens only this slot. The value distinguishes a
            # wide script initializer from a local or a later wide write.
            self._wide_constant_bindings: dict[tuple[int, str], bool] = {}
            for key, sources in values.items():
                if key[0] in self._direct_program_var_decl_nodes:
                    initial = self._pure_int_literal_value(sources[0][0], global_scope=True)
                    if initial is not None and not self._int_fits_int32(initial):
                        self._wide_constant_bindings[key] = True
                        continue
                if any(self._holds_wide_int_constant(value) for value, _ in sources):
                    self._wide_constant_bindings[key] = False
            cached = self._int_value_bindings_cache = values, names
        return cached

    def _int_value_binding(self, expr, owner, decl=None):
        """The declaration and writes of this value, in their lexical owners.

        Authored identifiers use the analyzer's declaration identity. A
        synthetic member/local read may use an unambiguous name within its
        owner, but never a different callable's declaration of that name.
        """
        values, names = self._int_binding_inventory()
        key = ((id(decl), expr.name) if decl is not None
               else self._assignment_binding(expr))
        if key is not None:
            if (owner is not None and expr.name in owner.node.params
                    and key == (id(owner.node), expr.name)):
                # Parameter declarations have no local initializer/write
                # list. Let callers consult their actual-argument provenance.
                return None
            return key, values.get(key, ())
        if decl is None and id(expr) in self.ctx.identifier_decl_bindings:
            return None
        scope = owner.name if owner is not None else ""
        if owner is not None and expr.name in owner.node.params:
            return None
        candidates = names.get((scope, expr.name), ())
        if not candidates and scope:
            candidates = names.get(("", expr.name), ())
        if len(candidates) == 1:
            key = next(iter(candidates))
            return key, values[key]
        return None

    def _expr_returns_wide_int(
        self,
        expr,
        owner_info,
        seen: set[tuple],
        call_site_idx: int | None = None,
    ) -> bool:
        """Whether a slot for ``expr`` needs 64 bits: 32 don't hold every
        number it can be (``_int_range``), or its C++ has 64 already. A map
        gives an ``int64_t``, however small its numbers are.

        ``seen`` holds what was asked. Owner and return specialization
        determine successors. One yes among the parts makes the answer yes,
        so all that a question with the answer no has asked is no. The next
        question can go on with that set until a name, a parameter or a field
        is added, which can turn a no into a yes (``_wide_int_provenance``).
        """
        if expr is None:
            return False
        if isinstance(expr, NumberLiteral):
            # A literal can also reach a store through a cast or an operand.
            return self._holds_wide_int_constant(expr)
        # Statement values can synthesize short-lived Identifier objects. The
        # keys of a name are stable even if Python reuses ids.
        owner_name = getattr(owner_info, "name", "")
        binding = None
        if not isinstance(expr, Identifier):
            key = ("expr", id(expr), owner_name, call_site_idx)
        elif (binding := self._int_value_binding(expr, owner_info)) is not None:
            key = ("binding", binding[0], call_site_idx)
        else:
            key = ("name", expr.name, owner_name)
        if key in seen:
            return False
        seen.add(key)
        if self._held_in_64_bits(expr, owner_info):
            return True
        if isinstance(expr, (Assignment, VarDecl)):
            # A value-producing write leaves its stored value. Follow both
            # sides: field provenance may still be growing while a callable
            # parameter has already become wide in the outer fixpoint.
            target = self._statement_value_node(expr)
            return (
                self._expr_returns_wide_int(
                    target, owner_info, seen, call_site_idx)
                or self._expr_returns_wide_int(
                    expr.value, owner_info, seen, call_site_idx)
            )
        if isinstance(expr, Subscript):
            return self._expr_returns_wide_int(
                expr.object, owner_info, seen, call_site_idx
            )
        if isinstance(expr, Identifier):
            loop = self.ctx.identifier_binding_nodes.get(id(expr))
            if isinstance(loop, ForInStmt):
                return self._loop_gives_64_bits(expr, loop)
            if isinstance(loop, ForStmt):
                # The type of a counter is chosen from where its loop goes
                # alone (``_counts_in_64_bits``).
                return False
            if binding is not None:
                declaration, values = binding
                # A read carries the width of its own initializer and writes,
                # including a literal that has no built-in source.
                if declaration in self._wide_constant_bindings:
                    return True
                tuple_binding = self._direct_program_tuple_bindings.get(expr.name)
                if (tuple_binding is not None
                        and declaration == (id(tuple_binding[0]), expr.name)
                        and (self._plain_member_types.get(declaration)
                             or self._tuple_member_source_type(*tuple_binding)) == "int64_t"):
                    # A later Pine consumer reads this exact member's width,
                    # including a selected tuple or a typed method result.
                    return True
                return any(self._expr_returns_wide_int(
                    value, lexical_owner, seen, call_site_idx)
                    for value, lexical_owner in values)
            node = getattr(owner_info, "node", None)
            if node is not None and expr.name in node.params:
                return (owner_info.name, node.params.index(expr.name)) in (
                    self._wide_int_provenance()[1])
            return expr.name in self._wide_int_provenance()[0]
        if isinstance(expr, MemberAccess):
            # A UDT ``int`` field is ``int64_t`` storage; a read of one some
            # write fills with a wide value keeps it (``_wide_udt_int_fields``).
            return any(self._may_be_field(expr, owner_info, field)
                       for field in self._wide_udt_int_fields())
        if isinstance(expr, FuncCall):
            func_name, namespace = self._resolve_callee(expr.callee)
            if namespace == "request" and func_name == "security":
                # The requested bar's value of the payload keeps its
                # provenance: ``request.security(t, "60", time)`` is an epoch.
                return self._expr_returns_wide_int(
                    self._security_payload_node(expr), owner_info, seen, call_site_idx
                )
            if (func_name in self._WIDE_ARRAY_ELEMENT_READS
                    and self._holds_wide_elements(self._collection_read_receiver(expr))):
                # What an array, a map or a matrix holds in 64 bits has them
                # where it goes, too.
                return True
            if self._is_int_valued_math_call(expr):
                # Its slot has 64 bits however small the number is (``_infer_type``).
                return True
            if namespace is None and func_name in {
                "int",
                "float",
                "nz",
                "fixnan",
            }:
                # Casts and Pine's missing-value wrappers preserve the wide
                # integer provenance needed by an int destination. ``nz`` may
                # obtain it from either the source or replacement argument.
                return any(
                    self._expr_returns_wide_int(
                        arg, owner_info, seen, call_site_idx
                    )
                    for arg in expr.args
                )
            if namespace == "math" and func_name in {"abs", "max", "min"}:
                return any(
                    self._expr_returns_wide_int(
                        arg, owner_info, seen, call_site_idx
                    )
                    for arg in expr.args
                )
            source = self._source_argument(expr, func_name, namespace)
            if source is not None:
                # ``ta.valuewhen(c, time, 0)`` is a time, and ``ta.change`` of
                # one can be as large.
                return self._expr_returns_wide_int(
                    source, owner_info, seen, call_site_idx
                )

            resolved_methods = self._wide_method_call_bindings().get(id(expr), ())
            if resolved_methods:
                return any(
                    self._func_int_return_uses_wide_history(
                        info, seen, call_site_idx=call_site_idx)
                    for info, _binding in resolved_methods
                )
            callee_info = None
            if namespace is None and func_name:
                callee_info = self._func_info_map.get(func_name)
            elif isinstance(expr.callee, MemberAccess):
                receiver = expr.callee.object
                owner_node = getattr(owner_info, "node", None)
                if (
                    getattr(owner_info, "is_udt_method", False)
                    and owner_node is not None
                    and owner_node.params
                    and isinstance(receiver, Identifier)
                    and receiver.name == owner_node.params[0]
                ):
                    receiver_specs = list(
                        getattr(owner_info, "param_type_specs", ()) or ()
                    )
                    receiver_name = method_receiver_type_name(
                        receiver_specs[0] if receiver_specs else None
                    ) or getattr(owner_info, "udt_type_name", None)
                    if receiver_name is not None:
                        callee_info = self._func_info_map.get(
                            f"{receiver_name}.{expr.callee.member}"
                        )
                if callee_info is None:
                    _, callee_info = self._typed_user_method_info(
                        receiver, expr.callee.member)
            if callee_info is None:
                return False
            if callee_info.name in self.ctx.func_copies_by_type:
                # The copy that this call runs where this copy of its caller
                # writes it.
                own = self.ctx.func_call_cs_map.get(id(expr), (None, call_site_idx))[1]
                call_site_idx = self.ctx.func_call_type_indices.get(
                    (getattr(owner_info, "name", None), call_site_idx, id(expr)), own)
            return self._func_int_return_uses_wide_history(
                callee_info,
                seen,
                call_site_idx=call_site_idx,
            )
        if isinstance(expr, BinOp):
            if expr.op in self._NON_INTEGER_BINOPS:
                # C++ works out a quotient in a double and a comparison in a
                # bool, whatever the operands carry.
                return False
            return (
                self._expr_returns_wide_int(
                    expr.left, owner_info, seen, call_site_idx
                )
                or self._expr_returns_wide_int(
                    expr.right, owner_info, seen, call_site_idx
                )
            )
        if isinstance(expr, UnaryOp):
            if expr.op == "not":
                return False
            return self._expr_returns_wide_int(
                expr.operand, owner_info, seen, call_site_idx
            )
        if isinstance(expr, Ternary):
            return (
                self._expr_returns_wide_int(
                    expr.true_val, owner_info, seen, call_site_idx
                )
                or self._expr_returns_wide_int(
                    expr.false_val, owner_info, seen, call_site_idx
                )
            )
        if isinstance(expr, (IfStmt, SwitchStmt, ForStmt, ForInStmt, WhileStmt)):
            return any(
                self._expr_returns_wide_int(
                    value, owner_info, seen, call_site_idx
                )
                for value in _last_values(expr)
            )
        return False

    @staticmethod
    def _source_argument(call: FuncCall, func_name, namespace):
        """The ``source`` of a ``ta.*`` or ``math.*`` call whose result is one
        of its values or made of them. A count of bars and a bool are not."""
        record = sigs.get_intrinsic(namespace, func_name) if namespace in ("ta", "math") else None
        if (record is None or record.primary.return_type != PineType.FLOAT
                or "source" not in record.param_names):
            return None
        index = record.param_names.index("source")
        return call.args[index] if index < len(call.args) else call.kwargs.get("source")

    def _reads_drawn_time(self, call: FuncCall) -> bool:
        """Whether ``call`` reads the x of a drawing where that can be a time.

        An x is the number of a bar unless the script places drawings by time.
        The getter's name decides, not the type of its receiver: an array and
        a value stored into it are asked about from different scopes, and both
        have to get the same answer.
        """
        if (not isinstance(call.callee, MemberAccess)
                or call.callee.member not in DRAWING_X_GETTERS):
            return False
        by_time = getattr(self, "_drawings_by_time", None)
        if by_time is None:
            from ..analyzer.callable_history_names import _syntax_with_defaults
            value = CONSTANT_GROUPS["xloc"]["bar_time"]
            by_time = self._drawings_by_time = any(
                member_path(node) == "xloc.bar_time" if isinstance(node, MemberAccess)
                else isinstance(node, StringLiteral) and node.value == value
                for node in _syntax_with_defaults(self.ctx.ast))
        return by_time

    def _expr_is_int64_builtin(self, expr) -> bool:
        """True if ``expr`` is a top-level int64-returning Pine builtin: either a
        call to one of ``INT64_BUILTINS`` (``time(...)``, ``input.time(...)``,
        ``strategy.closedtrades.entry_time(...)``, …), or a value Pine exposes
        without a call: a bare ``Identifier`` spelled like ``time`` /
        ``time_close`` / ``last_bar_time``, or ``syminfo.expiration_date``."""
        from .tables import INT64_BUILTINS, INT64_BUILTIN_IDENTIFIERS
        if expr is None:
            return False
        if isinstance(expr, FuncCall):
            func_name, namespace = self._resolve_callee(expr.callee)
            if namespace is not None:
                func_name = member_path(expr.callee)
            return func_name in INT64_BUILTINS
        if isinstance(expr, Identifier):
            return expr.name in INT64_BUILTIN_IDENTIFIERS
        if isinstance(expr, MemberAccess):
            return (ValueBindings.namespace_name(expr.object) is not None
                    and member_path(expr) in INT64_BUILTINS)
        return False

    def _fixnan_site_cpp_type(self, site) -> str:
        """Storage type for one fixnan previous-value slot.

        ``PineType.INT`` does not distinguish ordinary counters from epoch
        milliseconds, but fixnan stores the exact prior value. Inspect the
        authored argument's wide provenance so the state member cannot narrow
        ``time[1]`` before an otherwise-int64 local receives it. A number has
        no value before the first one comes, so its slot is a double.
        """
        cpp_type = PINE_TYPE_TO_CPP.get(site.pine_type, "double")
        if site.pine_type != PineType.INT:
            return cpp_type
        node = getattr(site, "node", None)
        args = getattr(node, "args", ()) if node is not None else ()
        owner_info = self._func_info_map.get(
            getattr(site, "owner_func", None) or ""
        )
        if (args and getattr(self, "_numbers_are_planned", False)
                and not self._can_be(self._NO_NUMBER, args[0], owner_info)):
            return "double"
        if args and self._expr_returns_wide_int(
            args[0], owner_info, set(), None
        ):
            return "int64_t"
        return cpp_type

    def _wide_int_provenance(self) -> tuple[set[str], set[tuple[str, int]]]:
        """Names, and integer callable parameters, that carry an epoch.

        A name is wide when its declaration or any ``:=``/``=`` gives it a
        value ``_expr_returns_wide_int`` traces to a wide source; an integer
        parameter (declared ``int``, or untyped) is wide when a written call
        passes it one. A wide name or parameter is itself a wide source, so
        the width travels through copies: ``int sel = switch k => E2`` over
        ``const int E2 = timestamp(...)``, ``copy := first`` over
        ``first := time``, and ``f(int t)`` called as ``f(time)``. Pine
        ``int`` keeps the whole timestamp in each case, as TradingView shows
        in ``tests/fixtures/krunerr_tv/int64_provenance.pine``. Use ``int64_t``
        for both the timestamp and its ``na`` sentinel. Repeat until no more
        names or parameters need widening, then cache the result.

        The set includes script names and generated persistent members. Reads
        resolve declarations through ``_int_value_binding`` so another
        callable's local cannot widen this slot.
        """
        cached = getattr(self, "_wide_int_provenance_cache", None)
        if cached is not None:
            return cached
        names: set[str] = set()
        params: set[tuple[str, int]] = set()
        # Published before the scan: a lookup made while the fixpoint runs
        # reads the sets as they grow instead of starting a second scan.
        self._wide_int_provenance_cache = names, params
        bindings: list = []
        calls: list = []

        def collect(node, owner) -> None:
            if isinstance(node, VarDecl) and node.value is not None:
                if owner is None:
                    bindings.append((node.name, node.value, owner))
                metadata = self.ctx.var_member_metadata_by_node.get(id(node))
                if metadata is not None and (
                        owner is not None or metadata[1] != node.name):
                    bindings.append((metadata[1], node.value, owner))
            elif (isinstance(node, Assignment)
                    and isinstance(node.target, Identifier)):
                if owner is None:
                    bindings.append((node.target.name, self._assigned_value(node), owner))
            elif isinstance(node, TupleAssign):
                # ``[t0, t1] = request.security(sym, tf, f())``: each name is
                # bound to the element its tuple evaluates.
                for index, name in enumerate(node.names):
                    element = (
                        self._tuple_element_value(node.value, index, owner)
                        if name and name != "_" else None
                    )
                    if element is not None and owner is None:
                        bindings.append((name, *element))
            elif isinstance(node, FuncCall):
                calls.extend((callee, bound, owner)
                             for callee, bound in self._possible_callable_args(node))

        # Callable bodies resolve their locals and parameters against their
        # lexical owner; everything outside them is global.
        for info in getattr(self.ctx, "func_infos", ()):
            node = getattr(info, "node", None)
            if node is None:
                continue
            for child in self._walk_ast_list(node.body):
                collect(child, info)
        ast = getattr(self.ctx, "ast", None)
        for stmt in getattr(ast, "body", None) or ():
            if isinstance(stmt, (FuncDef, MethodDef)):
                continue
            for child in self._walk_ast(stmt):
                collect(child, None)

        changed = True
        with self._int_width_scan():
            while changed:
                changed = False
                # One set for all questions until a name or a parameter is
                # added: each of a thousand ``r += x`` reads ``r``, and so all
                # that is written to it.
                seen: set[tuple] = set()
                for name, value, owner in bindings:
                    if name not in names and self._expr_returns_wide_int(
                            value, owner, seen, None):
                        names.add(name)
                        changed, seen = True, set()
                for callee, bound, owner in calls:
                    for index, arg in bound:
                        key = (callee.name, index)
                        if (key not in params
                                and self._param_is_integer_scalar(callee, index)
                                and (self._expr_returns_wide_int(
                                    arg, owner, seen, None)
                                     or self._holds_wide_int_constant(arg))):
                            params.add(key)
                            changed, seen = True, set()
                if changed:
                    # A value nothing is known of follows the parameters
                    # (``_int_range_or_held``).
                    self._int_ranges = {}
                if changed and not getattr(
                        self, "_wide_udt_int_field_scanning", False):
                    # A field scan may have run before these call parameters
                    # became wide. Its reads participate in the next round.
                    self.__dict__.pop("_wide_udt_int_field_cache", None)
        return names, params

    def _wide_method_call_bindings(self):
        """Analyzed receiver calls, independent of the current emission scope."""
        cached = getattr(self, "_wide_method_bindings_cache", None)
        if cached is not None:
            return cached
        bindings = {}
        for (node_id, name), bound in getattr(
                self.ctx, "method_call_bindings", {}).items():
            info = self._func_info_map.get(name)
            if info is not None and getattr(info, "is_udt_method", False):
                bindings.setdefault(node_id, []).append((info, bound))
        self._wide_method_bindings_cache = bindings
        return bindings

    def _wide_callable_args(self, call):
        """Callable identity and actuals in full parameter-slot order."""
        methods = self._wide_method_call_bindings().get(id(call), ())
        if methods and isinstance(call.callee, MemberAccess):
            return [
                (info, [(0, call.callee.object),
                        *enumerate(binding.args_by_param, start=1)])
                for info, binding in methods
            ]
        if not isinstance(call.callee, Identifier):
            return []
        info = self._func_info_map.get(call.callee.name)
        if info is None or info.node is None:
            return []
        names = list(info.node.params or ())
        defaults = self._user_call_args_with_defaults(info.name, call)
        if defaults is not None:
            return [(info, list(enumerate(defaults)))]
        bound = list(enumerate(call.args))
        bound += [(names.index(key), arg) for key, arg in call.kwargs.items()
                  if key in names]
        return [(info, bound)]

    def _possible_callable_args(self, call):
        """``_wide_callable_args``, also of a method call that no binding
        settles: the type of its receiver is open where it is written, and the
        copy of the function around it tells which method runs. It is a call
        of each one it can mean. It can be a method of a collection, too."""
        found = self._wide_callable_args(call)
        targets = () if found else self.ctx.method_call_targets.get(id(call), ())
        for name in sorted(targets):
            info = self._func_info_map.get(name)
            if info is None or info.node is None:
                continue
            try:
                binding = self._bind_typed_method_args(info, call)
            except CompileError:
                continue  # Its parameters don't take what is written here.
            found.append((info, [(0, call.callee.object),
                                 *enumerate(binding.args_by_param, start=1)]))
        return found

    def _callees_of_a_number(self, call):
        """``_possible_callable_args`` for who reads the result as a number:
        of several methods those that can give one, all if none can."""
        found = self._possible_callable_args(call)
        return [callee for callee in found if not callee[0].returns_tuple
                and callee[0].return_type not in (
                    PineType.BOOL, PineType.STRING, PineType.COLOR)] or found

    @staticmethod
    def _security_payload_node(call: FuncCall):
        """The expression argument of a ``request.security`` call."""
        if len(call.args) > 2:
            return call.args[2]
        return call.kwargs.get("expression")

    def _request_gives_object(self, call: FuncCall) -> bool:
        """Whether the request's tuple holds an object's fields (``request_objects``)."""
        payload = self._security_payload_node(call)
        return OBJECT_PARTS_ANNOTATION in (getattr(payload, "annotations", None) or {})

    def _tuple_element_value(self, value, index: int, owner, depth: int = 0):
        """``(expression, lexical owner)`` element ``index`` of a tuple value
        evaluates: a tuple literal's element, through a ``request.security``
        payload and a user function's final tuple; None otherwise."""
        if depth > 32:
            return None
        if isinstance(value, TupleLiteral):
            if index < len(value.elements):
                return value.elements[index], owner
            return None
        if not isinstance(value, FuncCall):
            return None
        func_name, namespace = self._resolve_callee(value.callee)
        if namespace == "request" and func_name == "security":
            return self._tuple_element_value(
                self._security_payload_node(value), index, owner, depth + 1)
        info = self._func_info_map.get(func_name) if namespace is None else None
        node = getattr(info, "node", None)
        if node is None or not node.body:
            return None
        terminal = node.body[-1]
        if isinstance(terminal, ExprStmt):
            terminal = terminal.expr
        return self._tuple_element_value(terminal, index, info, depth + 1)

    def _tuple_literals(self, value, owner, called=None) -> tuple[list, list]:
        """The tuples in brackets a tuple value can be, with their functions:
        that of each arm, of a request's expression and of the last line of a
        script function or of each method a call can mean. And what each part
        can be besides: na where a request or an arm without a tuple gives
        none, and ``_UNKNOWN_VALUE`` where an indicator gives a tuple of its
        own or no binding settles the method. ``called`` gives the copy of a
        function that a call runs, for whoever asks with copies."""
        found, others, seen, pending = [], {}, set(), [(value, owner)]
        while pending:
            value, owner = pending.pop()
            if _can_lack_value(value):
                others[id(self._NO_VALUE)] = self._NO_VALUE, None
            for part in _last_values(value):
                if part is None or id(part) in seen:
                    continue
                seen.add(id(part))
                if self._budget is not None:
                    self._budget.check(getattr(part, "loc", None), Phase.CODEGEN)
                if isinstance(part, TupleLiteral):
                    found.append((part, owner))
                    continue
                sources, known = [], False
                if isinstance(part, TupleAssign):
                    # ``[p, q] = pair(v)`` last hands the parts on.
                    sources, known = [(part.value, owner)], True
                elif isinstance(part, FuncCall):
                    sources = [(info.node, info if called is None else called(info, part, owner))
                               for info, _args in self._possible_callable_args(part)]
                    known = bool(self._wide_callable_args(part))
                    callee = self._resolve_callee(part.callee)
                    if callee == ("security", "request"):
                        sources, known = [(self._security_payload_node(part), owner)], True
                        others[id(self._NO_VALUE)] = self._NO_VALUE, None
                    elif callee == ("security_lower_tf", "request"):
                        others[id(self._OTHER_VALUE)] = self._OTHER_VALUE, None  # arrays
                        continue
                if not known:
                    others[id(self._UNKNOWN_VALUE)] = self._UNKNOWN_VALUE, None
                pending.extend(sources)
        return found, list(others.values())

    def _param_is_integer_scalar(self, fi, index: int) -> bool:
        """Whether parameter ``index`` of ``fi`` is a scalar integer slot:
        declared ``int`` or untyped, not a history parameter (those are
        ``Series<int64_t>`` already). An int method receiver is eligible too."""
        node = getattr(fi, "node", None)
        if node is None or index >= len(node.params or ()):
            return False
        if getattr(fi, "is_udt_method", False) and index == 0:
            specs = getattr(fi, "param_type_specs", ())
            return (bool(specs) and specs[0] is not None
                    and specs[0].kind == "primitive" and specs[0].name == "int")
        if node.params[index] in self.ctx.func_series_vars.get(fi.name, set()):
            return False
        declared = list(
            getattr(self.ctx, "func_declared_param_type_specs", {}).get(
                fi.name, ()
            )
        )
        spec = declared[index] if index < len(declared) else None
        if spec is None:
            return True
        return spec.kind == "primitive" and spec.name == "int"

    def _wide_declared_int_param(self, fi, index: int, cpp_type: str) -> str:
        """``int64_t`` for a declared ``int`` parameter a call feeds an epoch
        (``_wide_int_provenance``), else ``cpp_type`` unchanged."""
        if cpp_type == "int" and (fi.name, index) in self._wide_int_provenance()[1]:
            return "int64_t"
        return cpp_type

    def _is_int64_builtin_init(self, name: str, decl=None) -> bool:
        """True if ``name``'s initializer OR any ``:=``/``=`` reassignment has an
        RHS that is a top-level int64-returning builtin (``time``, ``time_close``,
        ``timenow``, ``timestamp``, ``time_tradingday``). The Pine type system
        collapses these to ``int`` but the engine encodes the ``na`` sentinel
        (and the full epoch-ms value, which overflows int32) in 64 bits, so
        storing into ``int`` silently corrupts both the value and na detection.
        A reassignment like ``var int entryTime = na`` then ``entryTime := time``
        must promote even though the *initializer* alone is ``na``, and so
        must every name a copy of such a value reaches
        (``_wide_int_provenance``).
        """
        owner = (self._func_info_map.get(
            getattr(self, "_active_func_name", "") or "")
            if not getattr(self, "_int_width_scan_depth", 0) else None)
        read = Identifier(name=name)
        binding = self._int_value_binding(read, owner, decl)
        if binding is None:
            if owner is not None and name in owner.node.params:
                return (owner.name, owner.node.params.index(name)) in (
                    self._wide_int_provenance()[1])
            visible = self._visible_global_int_decl(name)
            if visible is not None:
                binding = self._int_value_binding(read, owner, visible)
        if binding is not None:
            key, values = binding
            seen = {("binding", key, None)}
            return key in self._wide_constant_bindings or any(
                self._expr_returns_wide_int(value, lexical_owner, seen, None)
                for value, lexical_owner in values)
        if self._expr_is_int64_builtin(self.ctx.var_member_init_exprs.get(name)):
            return True
        return name in self._wide_int_provenance()[0]

    # ------------------------------------------------------------------
    # na-preserving double -> int narrowing
    # ------------------------------------------------------------------

    # Pine functions whose declared return type is ``int`` but whose C++
    # lowering is a ``double``-valued expression, so the Pine-facing type is
    # not enough to decide whether a narrowing happens.
    _DOUBLE_EMITTING_INT_CALLS = {
        ("math", "round"), ("math", "floor"), ("math", "ceil"),
    }

    def _is_int_valued_math_call(self, node) -> bool:
        """``math.floor`` / ``ceil`` / ``round`` of one value: Pine types the
        result ``int`` (64-bit), the lowering computes it as a ``double`` and
        narrows it where it is stored (``_DOUBLE_EMITTING_INT_CALLS``). The
        two-argument ``math.round(x, precision)`` is a float and is not one."""
        if not isinstance(node, FuncCall):
            return False
        func_name, namespace = self._resolve_callee(node.callee)
        return ((namespace, func_name) in self._DOUBLE_EMITTING_INT_CALLS
                and len(node.args) == 1 and not node.kwargs)

    def _int_cast_cpp_type(self, node: FuncCall) -> str:
        """The C++ type of the cast ``int(x)`` where it is emitted: a float can
        lie outside 32 bits, whoever made it."""
        owner = self._func_info_map.get(getattr(self, "_active_func_name", "") or "")
        return "int" if self._fits_int32(self._int_range(node.args[0], owner)) else "int64_t"

    # Built-ins whose lowering is an integer-valued engine expression, in
    # either the bare-variable or the call form: ``pine_bar_index()`` and the
    # ``pine_<field>()`` calendar helpers return ``int``, the epoch-ms readings
    # return ``int64_t``. ``_infer_type`` reports ``double`` for all of them
    # (they are ``BAR_BUILTINS``), which would wrap an already-integral value.
    _INTEGRAL_BUILTINS = frozenset({
        "bar_index", "last_bar_index",
        "year", "month", "dayofmonth", "dayofweek",
        "hour", "minute", "second", "weekofyear",
        "time", "timenow", "time_close", "last_bar_time", "time_tradingday",
    })

    # ``strategy.closedtrades`` / ``strategy.opentrades`` read the trade-book
    # sizes, emitted as ``((int)trades_.size())``.
    _INTEGRAL_STRATEGY_MEMBERS = frozenset({"closedtrades", "opentrades"})

    # Only an integer literal is width-independent. An integer ``na`` value,
    # input read, or prior guarded cast can still lose its sentinel when it
    # crosses into the other integer width, so those must be checked again.
    _INTEGRAL_CPP_TEXT = re.compile(
        r"^\s*(?:\(\s*)*[-+]?(?:0[xX][0-9a-fA-F]+|\d+)(?:LL|ULL|L|U)?"
        r"(?:\s*\))*\s*$"
    )

    def _numeric_sources(self) -> LoopTypeSources:
        """The script's declarations, for the queries of ``loop_types``."""
        sources = getattr(self, "_loop_type_sources", None)
        if sources is None:
            sources = self._loop_type_sources = LoopTypeSources(self.ctx.ast)
        return sources

    def _for_counter_cpp_type(self, start, *, step=None) -> str:
        """Choose counter storage with the dedicated source-evidence query."""
        counter_type = for_counter_type(
            start, self._numeric_sources(),
            self.ctx.identifier_decl_bindings, self.ctx.identifier_binding_scopes,
            step=step,
        )
        return "double" if counter_type == PineType.FLOAT else "int"

    def _emitted_value_is_double(self, node) -> bool:
        """True when the C++ expression emitted for ``node`` has type ``double``.

        This is deliberately *not* ``_infer_type(node) == "double"``.
        ``_infer_type`` answers "what type does this slot hold", which for
        ``math.round(x)`` is Pine's ``int`` even though the emission is
        ``std::round(x)``, a ``double`` — and which falls back to ``double``
        for any shape it cannot resolve, including integer arithmetic. Only
        this function's answer decides whether a value reaching an integer
        slot needs the na-preserving cast.
        """
        if self._index_int_target(node):
            return True
        if (width := self._index_int_read_type(node)) is not None:
            return width == "double"
        if node is None:
            return False
        literal = scalar_literal_cpp_type(node)
        if literal is not None:
            return literal == "double"
        if (getattr(self, "_security_fallback_frame", None) is not None
                and self._security_writes_double(node)):
            return True
        if isinstance(node, Subscript) and isinstance(node.object, Identifier):
            # A history read keeps the series' element type.
            base = node.object.name
            if base in getattr(self.ctx, "requested_string_history_globals", {}):
                if requested_string_global(self.ctx, node.object):
                    return False
                if base in self.ctx.series_bar_fields:
                    return True
            parameters = getattr(self, "_current_func_series_param_types", {})
            if base in parameters:
                return parameters[base] == "double"
            if base in self._INTEGRAL_BUILTINS:
                return False
            if base in self.ctx.series_vars or base in self.ctx.series_bar_fields:
                return self._series_type_for(self._storage_name(node.object)) == "double"
        if isinstance(node, MemberAccess) and isinstance(node.object, Identifier):
            # color.* lowers to a packed-ARGB integer constant; session.*
            # lowers to a ``pine_session_*`` predicate (bool).
            namespace = ValueBindings.namespace_name(node.object)
            if namespace in ("color", "session"):
                return False
            if (namespace == "strategy"
                    and node.member in self._INTEGRAL_STRATEGY_MEMBERS):
                return False
        if isinstance(node, Ternary):
            with self._ternary_scope(node) as query:
                key = id(node), self._known_as_stored
                if key not in query.doubles:
                    query.doubles[key] = emitted_operator_is_double(
                        node, self._emitted_value_is_double, self._infer_type)
                return query.doubles[key]
        if isinstance(node, (UnaryOp, BinOp)):
            return self._int_operation_is_double(node) or emitted_operator_is_double(
                node, self._emitted_value_is_double, self._infer_type)
        if isinstance(node, Identifier):
            name = self._storage_name(node)
            tuple_type = (
                getattr(self, "_tuple_binding_cpp_types_by_name", {}).get(name)
                if (node.annotations or {}).get("tuple_builtin_binding") else None
            )
            if tuple_type is not None:
                return tuple_type == "double"
            if name in getattr(self, "_current_loop_vars", set()):
                spec = getattr(self, "_current_loop_var_specs", {}).get(name)
                return spec is not None and spec.kind == "primitive" and spec.name == "float"
            if (name in self._INTEGRAL_BUILTINS and self._reads_builtin_variable(node)
                    and name not in self._current_func_param_types):
                return False
            # Builtins, constants and parameters are resolved precisely by
            # ``_infer_type``; a user variable's *storage* is what the read
            # emits, and that can be a double where the Pine type is an int
            # (a hoisted global is declared from its initializer).
            if not (name in BAR_FIELDS or name in BAR_BUILTINS
                    or name in self._known_declarations
                    and not (self._known_as_stored
                             and self._scalar_read_values(node)[0] is None)
                    or name in getattr(
                        self, "_current_func_series_param_types", {})
                    or name in self._current_func_param_types):
                declared = self._slot_scalar_cpp_type(name)
                if declared == "double" and self._identifier_reads_series(node):
                    # The value stands in the variable's past, which keeps a
                    # whole number as one, and in no plain slot.
                    return (self._infer_type(node) == "double"
                            or self._series_type_for(name) == "double")
                if declared is not None:
                    return declared == "double"
        if isinstance(node, FuncCall):
            func_name, namespace = self._resolve_callee(node.callee)
            if func_name in {"min", "max"}:
                receiver = None
                if namespace == "array":
                    receiver = node.args[0] if node.args else node.kwargs.get("id")
                elif isinstance(node.callee, MemberAccess):
                    receiver = node.callee.object
                spec = self._type_spec_from_expr(receiver)
                if spec is not None and spec.kind == "array":
                    # The empty-array arm of these templates is na<double>().
                    return True
            if (namespace, func_name) in self._DOUBLE_EMITTING_INT_CALLS:
                arity = len(node.args) + len(node.kwargs or {})
                return intrinsic_cpp_types(namespace, func_name, arity)[1] == "double"
            if namespace is None and func_name in ("int", "bool"):
                # Already spelled as an explicit, na-preserving cast.
                return False
            if namespace is None and func_name == "nz" and node.args:
                # ``nz(x)`` keeps the replaced value's type. ``nz(x, y)`` is
                # C++'s common type of both.
                return any(map(self._emitted_value_is_double, node.args[:2]))
            if namespace == "timeframe" and func_name == "in_seconds":
                return False
            if namespace == "session":
                return False
            if namespace is None and func_name in self._INTEGRAL_BUILTINS:
                # ``year(t)`` / ``hour(t, tz)`` lower to the same integer
                # ``pine_<field>()`` helpers as their bare-variable forms.
                return False
            if namespace == "color":
                # Every color.* lowering is an integer (packed ARGB, or a
                # channel read).
                return False
            if namespace == "ta":
                # Every ta.* call site lowers to a ta:: class
                # ``compute()``/``recompute()``, which returns a double even
                # where Pine's type is an int (``ta.highestbars``,
                # ``ta.barssince``, ...).
                return func_name not in TA_RETURNS_BOOL
        return self._infer_type(node) == "double"

    def _stands_in_a_double(self, node) -> bool:
        """``_emitted_value_is_double``, also for a whole number that is worked
        out from inputs or constants (``k = length * 2``). Its value is known,
        and a calculation or a comparison is the same with either type. But the
        read takes it out of its slot, a double like that of every calculation,
        so a place for whole numbers has to convert it."""
        if self._emitted_value_is_double(node):
            return True
        before, self._known_as_stored = self._known_as_stored, True
        try:
            return self._emitted_value_is_double(node)
        finally:
            self._known_as_stored = before

    def _lexical_tuple_cpp_type(self, expr) -> str | None:
        """The storage of this exact lexical tuple element, including writes.

        A same-spelled Program member cannot type a local tuple consumer.
        Authored binding metadata also covers assignment targets, which the
        analyzer's expression visitor need not have visited.
        """
        if not isinstance(expr, Identifier):
            return None
        # A visited read's current-tree binding wins, including an explicit
        # None. Unvisited assignment targets retain the lexical annotation.
        binding = (
            self.ctx.identifier_decl_bindings[id(expr)]
            if id(expr) in self.ctx.identifier_decl_bindings
            else ValueBindings.declaration_of(expr)
        )
        if binding is None:
            return None
        declaration, name = binding
        node = self._tuple_decl_nodes.get(declaration)
        if (node is None
                or declaration in self._direct_program_tuple_decl_nodes
                or self._decl_binding_is_series(declaration, name)):
            return None
        # Direct TA tuples keep their established type contracts.
        if self._get_ta_site(node.value) is not None:
            return None
        active = self.__dict__.setdefault("_lexical_tuple_type_queries", set())
        if declaration in active:
            return None
        active.add(declaration)
        try:
            index = node.names.index(name)
            if (isinstance(node.value, FuncCall)
                    and self._resolve_callee(node.value.callee)
                    == ("security", "request")
                    and not self._request_gives_object(node.value)):
                return (
                    "int64_t" if self._requested_tuple_epoch_value(node.value, index)
                    else None
                )
            types = self._tuple_binding_cpp_types(node)
            return types[index] if index < len(types) else None
        finally:
            active.remove(declaration)

    def _tuple_member_source_type(self, node: TupleAssign, index: int) -> str | None:
        """Element type supplied to the planner by a direct tuple producer.

        Requested arrays use the payload element's storage. Requested
        scalars and TA tuples use the analyzer's member family instead.
        """
        if self._get_ta_site(node.value) is not None:
            return None
        if (isinstance(node.value, FuncCall)
                and self._resolve_callee(node.value.callee)
                == ("security", "request")):
            payload = self._security_payload_node(node.value)
            if payload is None:
                return None
            element = self._tuple_element_value(payload, index, None)
            # Resolve helper-local bindings in the callee's scope, never
            # against a global collection with the local's spelling.
            if (element is not None and self.ctx.identifier_binding_scopes.get(
                    id(element[0]), "global") == "global"):
                cpp_type = self._infer_cpp_type_for_security_elem(element[0])
            else:
                types = self._tuple_binding_cpp_types(
                    TupleAssign(names=node.names, value=payload)
                )
                cpp_type = types[index] if index < len(types) else None
            return cpp_type if cpp_type and cpp_type.startswith("std::vector<") else None
        active = self.__dict__.setdefault("_global_tuple_type_queries", set())
        if id(node) in active:
            return None
        active.add(id(node))
        try:
            types = self._tuple_binding_cpp_types(node)
            return types[index] if index < len(types) else None
        finally:
            active.remove(id(node))

    def _storage_name(self, node: Identifier) -> str:
        """The name that finds the storage of a number, a bool or a text.

        A variable that keeps its value between bars is found through its
        declaration: another one can be spelled the same, and then its member
        has a name of its own. Everything else goes by the written name."""
        members = getattr(
            getattr(self, "ctx", None), "var_member_metadata_by_node", None)
        binding = self._assignment_binding(node) if members else None
        member = members.get(binding[0]) if binding else None
        if member is None or member[2].value not in SCALAR_TYPE_NAMES:
            return node.name
        spec = self.ctx.var_member_type_specs_by_node.get(binding[0])
        return member[1] if spec is None or spec.kind == "primitive" else node.name

    def _newest_value_cpp(self, node: Identifier, cpp: str) -> str:
        """``cpp``, the newest value in the past of the variable ``node``, as
        everything that reads the name takes it.

        A function's own whole number counts as a float there, but its past
        keeps whole numbers. It is handed over as a float, a missing one as na.
        """
        if (self._asked_of_itself(node, self._emitted_value_is_double)
                and self._series_type_for(self._storage_name(node))
                in NA_PRESERVING_INT_TYPES):
            return f"({self._coerce_double_slot(cpp, None)})"
        return cpp

    def _slot_scalar_cpp_type(self, name: str) -> str | None:
        """Resolve a lexical scalar, persistent member or planned plain slot."""
        local = getattr(self, "_current_func_local_types", {}).get(name)
        if local is not None:
            return local
        param = getattr(self, "_current_func_param_types", {}).get(name)
        if param is not None:
            return param
        drawing_cpp_type = self._drawing_target_cpp_type(name, None)
        if drawing_cpp_type is not None:
            # The coarse PineType of an ID is not numeric storage. In
            # particular a tuple's drawing value must never enter a double
            # conversion merely because the destination is a var member.
            return drawing_cpp_type
        for vname, ptype, _init in self.ctx.var_members:
            if vname == name:
                # A walk over the writes itself calls this lookup. Do
                # not traverse a persistent variable's writes again here.
                if self._numeric_na_member(name):
                    return "int64_t"
                return PINE_TYPE_TO_CPP.get(ptype, "double")
        return self._plain_member_types.get((None, name))

    def _scalar_store_cpp_type(self, name: str) -> str | None:
        """Plain slots already include width; persistent slots have a separate layout."""
        cpp = self._slot_scalar_cpp_type(name)
        if (name in self._var_names
                and name not in self._current_func_local_types
                and name not in self._current_func_param_types):
            if cpp == "int":
                return self._persistent_scalar_cpp_type(name, PineType.INT)
            return self._index_int_type(
                cpp, getattr(self, "_index_int_members", {}).get(name))
        return cpp

    # ------------------------------------------------------------------
    # A Pine int TradingView holds as +-Infinity
    # ------------------------------------------------------------------

    NONFINITE_INT_ORDERING_OPS = frozenset({"<", ">", "<=", ">="})
    # The place of a ``?:`` or an ``int(...)`` that is read where it stands or
    # written to a float.
    _INDEX_INT_SPOT = (None, "value")
    # All whole numbers in the arrays, the matrices and the maps of a script,
    # their keys too, have one place, and all floats there have another: an
    # array has many names, and any of them can write to it.
    _ELEMENT = (None, "element")
    _FLOAT_ELEMENT = (None, "float element")
    _ELEMENT_PLACES = {"int": _ELEMENT, "int64": _ELEMENT, "float": _FLOAT_ELEMENT}

    def _index_int_type(self, cpp, key):
        """The storage of a place whose whole numbers C++ can't hold as whole
        numbers (``_plan_index_int_reads``): a double. A place that holds a
        float, always or in one of a function's calls, stays as it is, and so
        do its reads."""
        widths = getattr(self, "_index_int_widths", {})
        if key not in widths:
            return cpp
        if cpp in NA_PRESERVING_INT_TYPES:
            widths[key] = cpp
            return "double"
        widths[key] = "int64_t" if key in self._index_int_whole else None
        return cpp

    @contextlib.contextmanager
    def _ordinary_int_reads(self):
        """The type of a place goes by the whole numbers written to it, not by
        the double each of them is written as."""
        if not getattr(self, "_numbers_are_planned", False):
            yield
            return
        doubles, stores = self._index_int_doubles, self._index_int_stores
        self._index_int_doubles, self._index_int_stores = False, {}
        try:
            yield
        finally:
            self._index_int_doubles, self._index_int_stores = doubles, stores

    @contextlib.contextmanager
    def _called_int_widths(self, fi, call):
        """The parameters of ``fi`` have the types of this call, for a
        question about the function that is asked where it is called."""
        widths = getattr(self, "_index_int_widths", {})
        self._index_int_widths = dict(widths)
        try:
            for index, name in enumerate(fi.node.params if widths else ()):
                site = self._callable_target_callsite_idx(fi, call)
                self._index_int_type(
                    self._func_param_int_cpp_type(fi, index, site), (id(fi.node), name))
            yield
        finally:
            self._index_int_widths = widths

    def _index_int_key(self, node):
        """The place the variable, parameter or field ``node`` names, None for
        any other."""
        key = self._index_int_reads.get(id(node))
        if key is None and isinstance(node, MemberAccess) and node.member in self._index_int_fields:
            spec = self._type_spec_from_expr(node.object)
            key = (spec.name, node.member) if spec is not None and spec.kind == "udt" else None
        return key

    def _index_int_width(self, node):
        """The whole-number type of the variable, parameter or field ``node``
        names when it is such a place, else None."""
        widths = getattr(self, "_index_int_widths", None)
        return widths.get(self._index_int_key(node)) if widths else None

    def _index_int_read_type(self, node):
        """``double`` for a read of such a number, or of another one that can
        be missing (``_missing_number``), its whole-number type where the type
        of a place is asked for, None for other nodes."""
        width = self._kept_int_width(node)
        if width is not None:
            return "double" if self._index_int_doubles else width
        return "double" if self._missing_number(node) else None

    def _kept_int_width(self, node):
        """The whole-number type of the number ``node`` reads out of such a
        place, None for other nodes."""
        if not getattr(self, "_index_int_widths", None):
            return None
        if isinstance(node, Subscript) and not isinstance(node.object, Identifier):
            # The history of a value has the type of the value.
            return self._kept_int_width(node.object)
        if self._index_int_stores.get(id(node)) == self._INDEX_INT_SPOT:
            return "int64_t"
        # A copy of a call keeps the node of its callee.
        if isinstance(node, FuncCall) and id(node.callee) in self._element_reads:
            return ("int64_t" if self._element_is_double(self._type_spec_from_expr(node))
                    else None)
        if isinstance(node, FuncCall):
            callee = id(node.callee)
            if callee not in self._index_int_calls:
                return None
            # The function can return a float in this call.
            self._index_int_calls.remove(callee)
            try:
                with self._ordinary_int_reads():
                    width = self._infer_type(node)
            finally:
                self._index_int_calls.add(callee)
            return width if width in NA_PRESERVING_INT_TYPES else None
        return self._index_int_width(node.object if isinstance(node, Subscript) else node)

    def _missing_number(self, node) -> bool:
        """Whether ``node`` reads a number that can be missing: an earlier
        value, what a built-in or a function gives, a name. Whoever reads it
        takes a double, na where it is missing."""
        if (not getattr(self, "_numbers_are_planned", False) or not self._index_int_doubles
                or not isinstance(node, (Identifier, MemberAccess, Subscript, FuncCall))
                or id(node) in self._asked_numbers):
            return False
        if id(node) not in self._missing_numbers:
            owner = self._func_info_map.get(getattr(self, "_active_func_name", "") or "")
            self._missing_numbers[id(node)] = (
                self._can_be(self._MISSING | self._INFINITE, node, owner)
                and (None if self._can_be(self._NO_NUMBER, node, owner) else True))
        missing = self._missing_numbers[id(node)]
        if missing is None:
            missing = self._is_number_here(node)
        return missing and self._asked_of_itself(
            node, self._infer_type) in NA_SCALAR_CPP

    def _is_number_here(self, node) -> bool:
        """Whether ``node`` is a number in the copy of the function that is
        being written, or that the call in a request runs: nothing it is made
        of is a color, a bool or a text there. ``_can_be`` asks all calls of a
        function together, and another one can hand over such a value."""
        known = self._numbers_here
        pending = [(node, self._copy_here(), None)]
        came = {}  # As in ``_can_be``, which keeps the values too.
        while pending:
            value, copy, above = pending.pop()
            key = id(value), copy
            if value is None or key in came:
                continue
            came[key] = above
            if key not in known:
                self._number_nodes[id(value)] = value
                if self._budget is not None:
                    self._budget.check(getattr(value, "loc", None), Phase.CODEGEN)
                parts = self._number_parts_in(value, copy)
                if parts is not None:
                    pending.extend((*part, key) for part in parts)
                    continue
            elif known[key]:
                continue
            while key is not None:
                known[key] = False
                key = came[key]
            return False
        known.update(dict.fromkeys(came, True))
        return True

    def _copy_here(self) -> FunctionCopy | None:
        """The copy whose lines are being written, None for the script's own."""
        if self._security_names:
            return self._security_given_copy(self._security_names)
        info = self._func_info_map.get(getattr(self, "_active_func_name", "") or "")
        if info is None or info.node is None:
            return None
        alone = self._func_instances.get(self._current_instance_name, {})
        index = self._active_call_site_idx
        return self._copy_given(
            info, alone.get("type_call_site_idx") if index is None else index,
            alone.get("param_specs"))

    def _copy_given(self, info, index: int | None, given=None) -> FunctionCopy:
        """The copy ``index`` of ``info`` with the kinds that its call hands
        over (``given``: as in ``_call_param_spec``)."""
        kinds = self.ctx.func_callsite_param_types.get((info.name, index), ())
        several = self.ctx.func_call_site_counts.get(info.name, 0) > 1

        def is_number(place: int) -> bool | None:
            if place < len(kinds) and kinds[place].value in SCALAR_TYPE_NAMES:
                return kinds[place] in (PineType.INT, PineType.FLOAT)
            spec = (None if index is None and several
                    else self._call_param_spec(info, place, index, given))
            return None if spec is None else is_number_type(spec)

        return FunctionCopy(info.name, index, tuple(map(is_number, range(len(info.node.params)))))

    def _copy_called(self, info, call: FuncCall, copy: FunctionCopy | None) -> FunctionCopy:
        """The copy of ``info`` that ``call`` runs where it stands in ``copy``."""
        name, written = self.ctx.func_call_cs_map.get(id(call), (None, None))
        index = written if name == info.name else None
        if copy is not None:
            index = self.ctx.func_call_type_indices.get(
                (copy.name, copy.index, id(call)), copy.index if index is None else index)
        return self._copy_given(info, index)

    def _number_parts_in(self, value, copy: FunctionCopy | None) -> list | None:
        """The values that ``value`` is made of, each with the copy that it
        stands in. None for one that is itself a color, a bool or a text in
        ``copy``. A parameter whose kind nobody knows is made of the arguments
        of all calls."""
        owner = self._int_value_owners.get(
            id(value), self._func_info_map.get(copy.name) if copy is not None else None)
        if owner is None:
            copy = None
        elif copy is None or copy.name != owner.name:
            copy = self._copy_given(owner, None)
        if isinstance(value, Identifier):
            binding = self._int_value_binding(value, owner)
            if binding is None and copy is not None and value.name in owner.node.params:
                number = copy.numbers[owner.node.params.index(value.name)]
                if number is not None:
                    return [] if number else None
            made = binding and (self.ctx.identifier_binding_nodes.get(id(value))
                                or self._numeric_sources().declarations.get(binding[0][0]))
            if isinstance(made, TupleAssign):
                place = made.names.index(value.name)
                tuples, _others = self._tuple_literals(made.value, copy, self._copy_called)
                return [(literal.elements[place], holder) for literal, holder in tuples
                        if place < len(literal.elements)]
        elif isinstance(value, FuncCall) and (called := self._callees_of_a_number(value)):
            return [(part, self._copy_called(info, value, copy))
                    for info, _bound in called for part in _last_values(info.node)]
        itself, parts = self._whole_number_parts(value, owner, self._NO_NUMBER)
        if itself & self._NO_NUMBER:
            return None
        return [(part, None if holder is None else copy if copy is not None
                 and holder.name == copy.name else self._copy_given(holder, None))
                for part, holder, wanted in parts if wanted]

    def _asked_of_itself(self, node, question):
        """``question(node)`` for the value as C++ has it, before a number
        that can be missing is handed on as a double."""
        self._asked_numbers.add(id(node))
        try:
            return question(node)
        finally:
            self._asked_numbers.discard(id(node))

    def _missing_in_cpp(self, node, emits_double=None) -> bool:
        """Whether the C++ of ``node`` is a whole number that can be missing.
        ``emits_double`` is ``_emitted_value_is_double`` where it is written."""
        return self._missing_number(node) and not self._asked_of_itself(
            node, emits_double or self._emitted_value_is_double)

    def _missing_number_cpp(self, node, cpp: str) -> str:
        """``cpp``, the value of ``node``, as whoever reads it takes it: a
        whole number of C++ that can be missing becomes a double, na where it
        is (``_missing_number``)."""
        if not self._missing_in_cpp(node):
            return cpp
        return f"({self._coerce_double_slot(cpp, None)})"

    def _index_int_target(self, node):
        """Whether this value is written to such a place, as a double."""
        widths = getattr(self, "_index_int_widths", None)
        return (bool(widths) and id(node) not in self._asked_numbers
                and widths.get(self._index_int_stores.get(id(node))) is not None)

    def _index_int_makes_double(self, node):
        """Whether the value of ``node`` is a double only because such a
        number, or one that can be missing, is read in it."""
        if (not getattr(self, "_numbers_are_planned", False)
                or not self._emitted_value_is_double(node)):
            return False
        with self._ordinary_int_reads():
            return not self._emitted_value_is_double(node)

    def _index_int_place(self, node):
        """The place this value is written to when it keeps an infinity, else
        None: for any other place and for a value read where it stands."""
        key = getattr(self, "_index_int_stores", {}).get(id(node), self._INDEX_INT_SPOT)
        if key == self._INDEX_INT_SPOT or key not in self._index_int_widths:
            return None
        return key

    def _index_int_in_slot(self, node, cpp):
        """``cpp`` for a slot that keeps whole numbers alone: a part of a
        tuple, an element of an array or a matrix, a key or a value of a map
        that is never infinite, a parameter that takes something that is no
        number as well and the offset of a history read. An infinity that such
        a number brings is na there."""
        if self._index_int_place(node) is not None or not self._index_int_makes_double(node):
            return cpp
        with self._ordinary_int_reads():
            width = self._infer_type(node)
        # A calculation is done in 64 bits.
        return "({})".format(
            na_preserving_int_cast(cpp, "int" if width == "int" else "int64_t"))

    def _int_in_double(self, node, emits_double=None) -> bool:
        """Whether ``node`` is an ``int(x)`` of a float that goes to such a
        place: the float without its fraction, which can still be infinite."""
        return (self._index_int_target(node) and isinstance(node, FuncCall)
                and len(node.args) == 1 and not node.kwargs
                and self._resolve_callee(node.callee) == ("int", None)
                and (emits_double or self._emitted_value_is_double)(node.args[0]))

    def _double_in_cpp(self, node) -> bool:
        """Whether the C++ of ``node`` is a double by itself. A value that
        goes to such a place counts as one everywhere, and C++ converts it.
        So does ``math.abs(n)``, but ``std::abs`` gives the type of ``n``."""
        if (id(node) in self._whole_headers or self._int_in_double(node)
                or self._missing_in_cpp(node)):
            return True
        if isinstance(node, BinOp) and node.op in ("+", "-", "*"):
            return (self._int_operation_is_double(node)
                    or any(map(self._double_in_cpp, (node.left, node.right))))
        if not self._asked_of_itself(node, self._emitted_value_is_double):
            return False
        # These have the type of what they are made of.
        if isinstance(node, UnaryOp):
            if id(node) in self._minus_zeros:
                return True
            parts = (node.operand,)
        elif isinstance(node, Ternary):
            # Each link of a chain is asked, and asks all the links behind it.
            with self._ternary_scope(node) as query:
                if id(node) not in query.double_arms:
                    query.double_arms[id(node)] = any(
                        map(self._double_in_cpp, (node.true_val, node.false_val)))
                return query.double_arms[id(node)]
        elif isinstance(node, FuncCall) and self._resolve_callee(node.callee) in (
                ("abs", "math"), ("nz", None)):
            parts = (*node.args[:2], *node.kwargs.values())
        else:
            return True
        return any(map(self._double_in_cpp, parts))

    def _index_int_expr(self, node, render, ordinary, emits_double=None):
        """The C++ of a value that goes to such a place: the value as it is
        read. A whole number of C++ that is left can't be missing."""
        if self._int_in_double(node, emits_double):
            # Truncate the operand here, but only a read may stop on infinity.
            value = render(node.args[0])
            if self._int_cast_cpp_type(node) == "int64_t":
                value = self._float_within_int64(value)
            # ``int(-0.4)`` is a plain zero (recorded), and adding 0.0 makes one.
            value = f"(std::trunc({value}) + 0.0)"
        else:
            value = ordinary(node)
        if id(node) not in self._whole_headers:
            return value
        # An infinity is missing here, as it is in a whole number of C++.
        return ("([](double _pf_v) { return std::isfinite(_pf_v) "
                f"? std::trunc(_pf_v) : na<double>(); }})({value})")

    @staticmethod
    def _float_within_int64(cpp):
        """The float ``cpp`` as ``int()`` takes it: no further than 2 to the
        63rd, but an infinity stays one. The lower end itself stands for na."""
        return (
            "([](double _pf_v) { return std::isfinite(_pf_v) "
            "? std::clamp(_pf_v, -9223372036854774784.0, 9223372036854775808.0) : _pf_v; "
            f"}})({cpp})"
        )

    def _index_int_update(self, target, op, value, current, value_cpp):
        """``x -= y`` on such a number stores ``x - y``. ``current`` is the
        text of the stored one."""
        return (self._compound_assign_rhs(
                    current, op, value_cpp, target, value, series_type="double")
                or f"({current} {op[0]} {value_cpp})")

    def _counted_loop(self, node: ForStmt) -> CountedLoop:
        """The analyzed loop. A whole-number counter that can be infinite or
        have a fraction counts like a float."""
        operation = counted_loop(node)
        if getattr(self, "_index_int_widths", {}).get((id(node), node.var)) is None:
            return operation
        return replace(operation, continuation=Continuation.SIGNED_DISTANCE)

    def _collection_call(self, call):
        """The receiver and the other arguments of a method of an array, a map
        or a matrix, in either way of writing it; None for any other call."""
        from .id_sites import BUILTIN_NAMESPACES

        if not isinstance(call.callee, MemberAccess) or self._wide_callable_args(call):
            return None
        receiver = call.callee.object
        namespace = ValueBindings.namespace_name(receiver)
        if namespace in ("array", "map", "matrix"):
            return _matrix_functional_receiver(call.callee.member, call), call.args[1:]
        return None if namespace in BUILTIN_NAMESPACES else (receiver, call.args)

    def _collection_spec(self, node) -> TypeSpec | None:
        """The type of an array, a map or a matrix, None when it isn't known.
        An untyped parameter has that of the first call."""
        if isinstance(node, Identifier):
            return self._declared_type_spec(node)
        spec = self._scanned_type_spec(node)
        if spec is None:
            # It can be a copy of an array that a function declares.
            outer, self._any_width_counts = self._any_width_counts, True
            try:
                spec = self._scanned_type_spec(node)
            finally:
                self._any_width_counts = outer
        return spec

    def _collection_specs(self, node) -> tuple[TypeSpec | None, ...]:
        """``_collection_spec`` for whoever has to count with every call: all
        types of a parameter that calls hand several, and of a list that a
        function makes of what it is given."""
        place = id(node)
        if isinstance(node, Identifier):
            binding = self._assignment_binding(node) or self._field_owner_binding(node)
            if several := self._parameter_collections().get(binding):
                return several
            place = binding[0]
        return (self._collection_spec(node), *self._lists_of_copies().get(place, ()))

    def _lists_of_copies(self) -> dict[int, tuple[TypeSpec, ...]]:
        """The types that a list has in the copies of a function, where they are
        others than in the definition: by its ``array.from`` or by the
        declaration that takes it."""
        found = getattr(self, "_copied_list_types", None)
        if found is None:
            held = {}
            for lists in self.ctx.func_callsite_array_specs.values():
                for place, spec in lists.items():
                    held.setdefault(place, {})[spec] = None
            found = self._copied_list_types = {place: (*specs,) for place, specs in held.items()}
        return found

    def _element_spec(self, collection) -> TypeSpec | None:
        """The type of the elements of an array or a matrix, or of a map's
        values, None when it isn't known."""
        return self._element_of(self._collection_spec(collection))

    @staticmethod
    def _element_of(spec: TypeSpec | None) -> TypeSpec | None:
        """``_element_spec`` for the type of the collection."""
        if spec is None:
            return None
        return spec.value if spec.kind == "map" else spec.element

    def _written_spec(self, node) -> TypeSpec | None:
        """The type a script writes for a field, a variable or a collection,
        or for what a map holds. None when it isn't known."""
        if isinstance(node, MemberAccess):
            # The analyzer knows the object of a function and of a loop, too.
            owner = self.ctx.field_receiver_types.get(id(node))
            spec = self._udt_field_type_specs.get(owner, {}).get(node.member)
            if spec is not None:
                return spec
        return self._collection_spec(node)

    def _element_place(self, spec: TypeSpec | None):
        """The place of the elements of this type, None for anything but a
        number."""
        if spec is None or spec.kind != "primitive":
            return None
        return self._ELEMENT_PLACES.get(spec.name)

    def _plan_index_int_reads(self):
        """Find each place whose whole numbers C++ can't hold as whole numbers.

        A variable, a parameter, a function's result, a field, a part of a
        tuple and the counter of a loop is one when a value written to it can
        be missing, infinite or a fraction (``_can_be``) or isn't known to
        stay below 2 to the 53rd (``_leaves_exact_range``), whoever reads it.
        It is stored as a double, and every read takes the stored number as it
        is: it calculates and compares like a float. The whole numbers in all
        arrays, matrices and maps, their keys too, are one such place
        together, with the names that ``for ... in`` gives them. A ``?:`` that
        can be infinite and an ``int(...)`` that can be any of them is such a
        number where it stands. ``_checked_indexes`` keeps the indexes, rows
        and columns that can be infinite or missing: an infinite one stops the
        script.
        """
        # Until the end of this walk each type is the ordinary one.
        self._index_int_widths, self._numbers_are_planned = {}, False
        self._minus_zeros = {}
        shown = []  # where the sign of a zero counts: a text that shows it, a divisor
        self._int_binding_inventory()
        written = {}  # a place -> the values written to it and their functions
        # See ``_whole_number_parts``. A whole number can be put among floats,
        # and built-ins make arrays of floats, too.
        writes = {self._ELEMENT: [], self._FLOAT_ELEMENT: [
            (self._ELEMENT, None), (self._UNKNOWN_VALUE, None)]}
        self._number_writes, self._number_kinds, self._number_nodes = writes, {}, {}
        self._missing_numbers, self._numbers_here = {}, {}
        reads, calls, forms, updates, indexes = {}, {}, [], [], []
        declarations, parameters, results, histories = {}, {}, {}, {}
        typed = {}  # a variable or a part of a tuple -> the nodes that give its type
        links = []  # places that have one type
        fixed = set()
        made = []  # each ``array.from`` with its function
        given = []  # what goes to a place for arrays or matrices (``give``)
        by_elements = False  # whether one of ``_TYPED_BY_ELEMENTS`` is made of whole numbers
        loops = {}  # the name a loop gives an element -> the element's place
        counters = set()  # the counters that are whole numbers
        headers = {}  # the start and the step of each of them -> the loop
        element_reads = set()
        calculated = False  # whether an array or a matrix of whole numbers is
        fields = {(type_name, field.name): field
                  for type_name, members in self._udt_defs.items() for field in members or ()
                  if field.type_name in ("int", "float")}
        field_names = {name for _type, name in fields}
        sources, bindings = self._numeric_sources(), self.ctx.identifier_decl_bindings
        value_type = argument_value_query(
            sources, bindings, self.ctx.identifier_binding_scopes)
        whole, real, missing = map(TypeSpec.primitive, ("int", "float", "na"))

        def write(key, values, owner):
            for value in values:
                if value is not None:
                    written.setdefault(key, []).append((value, owner))
                    if key in fields or key in writes:
                        writes.setdefault(key, []).append((value, owner))

        def last_values(node):
            """The values of a definition or a block, na where it can end
            without one."""
            return (*_last_values(node), self._NO_VALUE if _can_lack_value(node) else None)

        def first_element(sizes, value):
            """What the elements of a new array or matrix are: na where no
            value is given, nothing where it starts empty."""
            empty = any(size is None or isinstance(size, NumberLiteral) and not size.value
                        for size in sizes)
            return self._NO_VALUE if value is None and not empty else value

        def write_element(value, owner, spec):
            """``value`` goes into an element of this type; one of an unknown
            type can be a whole number."""
            kept = self._ELEMENT if spec is None else self._element_place(spec)
            if kept is not None:
                writes[kept].append((value, owner))

        def give(value, spec, declared=None, own=()):
            """``value`` goes to a variable, a field or a parameter of this
            type. ``declared`` is a variable without a written type, ``own``
            are the calls whose new collection gets the type of the place."""
            if spec is not None and spec.kind in ("array", "matrix"):
                given.extend((chosen, spec, declared) for chosen in self._chosen_values(value)
                             if id(chosen) not in own)

        def kind_of(argument):
            """``array``, ``matrix`` or ``primitive``, None when not known."""
            return getattr(self._collection_spec(argument), "kind", None)

        def place(node, owner):
            """The variable, the parameter or the number field a node names."""
            if isinstance(node, MemberAccess):
                if node.member not in field_names:
                    return None
                # The bare name of a local or of a loop's variable does not
                # tell its type here, outside of its scope.
                key = (self.ctx.field_receiver_types.get(id(node))
                       or self._udt_receiver_type_name(node.object, owner)), node.member
                return key if key in fields else None
            key = self.ctx.identifier_decl_bindings.get(id(node)) or ValueBindings.declaration_of(node)
            if (key is None and owner is not None and node.name in owner.node.params
                    and self.ctx.identifier_binding_scopes.get(id(node)) != "global"):
                key = (id(owner.node), node.name)
            return key

        def elements(literals, index):
            """The element that each of these tuples has here, by its place."""
            return {(id(literal), index): (literal.elements[index], holder)
                    for literal, holder in literals if index < len(literal.elements)}

        for key, field in fields.items():
            write(key, (field.default,), None)
        for key in fields.keys() & self._udt_implicit_na_fields:
            write(key, (self._NO_VALUE,), None)
        bodies = [(fi, fi.node.body) for fi in self.ctx.func_infos if fi.node is not None]
        for fi, _body in bodies:
            results[id(fi.node), None] = fi
            write((id(fi.node), None), last_values(fi.node), fi)
        # The chart comes last: a history buffer goes by the chart's variable.
        bodies.append((None, [
            *(s for s in self.ctx.ast.body if not isinstance(s, (FuncDef, MethodDef))),
            *(trace.expr_node for trace in self.ctx.pf_trace_pragmas or ())]))
        for owner, body in bodies:
            for node in (part for stmt in body for part, _ in iter_ast_nodes(stmt)):
                if getattr(node, "op", None) in ("/", "/="):
                    # A divisor counts like a number that a text shows.
                    shown.append((node.right if isinstance(node, BinOp) else node.value, owner))
                if isinstance(node, VarDecl):
                    if node.type_hint in (None, "int", "float"):
                        key = (id(node), node.name)
                        declarations[key] = node
                        typed[key] = [node]
                        write(key, last_values(node.value), owner)
                        if (self._decl_binding_is_series(*key)
                                and id(node) not in self.ctx.var_member_metadata_by_node):
                            histories.setdefault(node.name, set()).add(key)
                    elif spec := self._type_spec_from_hint_name(node.type_hint):
                        give(node.value, spec, own=self._made_as_written(node, spec))
                elif isinstance(node, TupleLiteral):
                    for index, element in enumerate(node.elements):
                        typed[id(node), index] = [element]
                        write((id(node), index), (element,), owner)
                elif isinstance(node, TupleAssign):
                    # Its value can be one of several tuples.
                    literals, others = self._tuple_literals(node.value, owner)
                    for index, name in enumerate(node.names):
                        taken = elements(literals, index)
                        links.append(set(taken))
                        if not name or name == "_":
                            continue
                        key = (id(node), name)
                        declarations[key] = node
                        if (self._UNKNOWN_VALUE, None) not in others:
                            typed[key] = [element for element, _holder in taken.values()]
                        links[-1].add(key)
                        written.setdefault(key, []).extend(others)
                        writes.setdefault(key, []).extend((*taken.values(), *others))
                        if self._decl_binding_is_series(*key):
                            histories.setdefault(name, set()).add(key)
                elif isinstance(node, ForInStmt):
                    iterables = self._collection_specs(node.iterable)
                    for iterable in iterables:
                        if iterable is not None and iterable.kind == "map":
                            names = zip(node.vars or (), (iterable.key, iterable.value))
                        else:
                            # The last name is the element, one before it the index.
                            names = [((node.vars or [node.var])[-1],
                                      for_in_element_spec(iterable))]
                            if iterable is not None and len(node.vars or ()) == 2:
                                writes.setdefault((id(node), node.vars[0]), [])
                        for name, spec in names:
                            key = (id(node), name)
                            if len(iterables) == 1:
                                spec = self._declared_types().get(key) or spec
                            declarations[key] = node
                            kept = self._element_place(spec)
                            if loops.get(key) != self._ELEMENT:
                                loops[key] = kept
                            writes.setdefault(key, []).append((kept or (
                                self._UNKNOWN_VALUE if spec is None else self._OTHER_VALUE), None))
                elif isinstance(node, ForStmt):
                    # The counter holds the start, and each pass adds the step.
                    key = (id(node), node.var)
                    declarations[key] = node
                    writes[key] = []
                    write(key, (node.start, node.step), owner)
                    if counted_loop(node).cpp_type == "int":
                        counters.add(key)
                        headers.update({id(node.start): node, id(node.step): node})
                elif isinstance(node, Assignment):
                    target = node.target
                    key = (self._assignment_binding(target) if isinstance(target, Identifier)
                           else place(target, owner) if isinstance(target, MemberAccess) else None)
                    if node.op == ":=":
                        give(node.value, self._written_spec(target), declarations.get(key))
                    if key not in declarations and key not in fields:
                        continue
                    reads[id(target)] = key
                    if node.op == ":=":
                        write(key, last_values(node.value), owner)
                    else:
                        # ``x -= y`` writes ``x - y``.
                        update = self._assigned_value(node)
                        updates.append((key, update, owner))
                        writes.setdefault(key, []).append((update, owner))
                elif isinstance(node, (Identifier, MemberAccess)):
                    key = place(node, owner)
                    if key is not None:
                        reads[id(node)] = key
                        if key in fields:
                            writes[id(node)] = writes.setdefault(key, [])
                elif isinstance(node, Ternary):
                    # An arm that is a double makes the whole selection one.
                    forms.append((node, owner, self._INFINITE))
                elif isinstance(node, Subscript) and self._is_int_valued_math_call(node.object):
                    # C++ rounds to a double, but the buffer goes by the type.
                    forms.append((node.object, owner, self._INFINITE))
                elif isinstance(node, FuncCall):
                    name, namespace = self._resolve_callee(node.callee)
                    member = getattr(node.callee, "member", None)
                    settled = self._wide_callable_args(node)
                    given_back = [(id(fi.node), None)
                                  for fi, _args in self._callees_of_a_number(node)]
                    if given_back:
                        calls[id(node.callee)] = given_back[0]
                    if len(given_back) > 1:
                        # The copy around the call tells which one runs.
                        links.append(set(given_back))
                    for fi, args in self._possible_callable_args(node):
                        params, past = fi.node.params, self.ctx.func_series_vars.get(fi.name, ())
                        specs = self.ctx.func_declared_param_type_specs.get(fi.name) or ()
                        for index, arg in args:
                            if index < len(params) and self._takes_number(fi, index):
                                key = (id(fi.node), params[index])
                                parameters[key] = fi, index
                                if len(settled) == 1:
                                    write(key, (arg,), owner)
                                    continue
                                # The argument goes to one of several places, so none
                                # is its own: it is converted where it is handed over.
                                updates.append((key, arg, owner))
                                if index >= len(specs) or specs[index] is None:
                                    writes.setdefault(key, []).append((arg, owner))
                                if isinstance(arg, Identifier) and params[index] in past:
                                    # The method can take the buffer of a variable.
                                    links.append({key, place(arg, owner)} - {None})
                            elif index < len(specs):
                                give(arg, specs[index])
                    if member in PLACE_METHODS:
                        indexes.extend((arg, owner) for arg in (*node.args, *node.kwargs.values()))
                    if settled:
                        continue
                    if (name, namespace) in self._SIGN_SHOWING_CALLS:
                        shown.extend((arg, owner) for arg in (*node.args, *node.kwargs.values()))
                    if (member in MATRIX_ARITHMETIC and
                            self._element_place(self._element_spec(node)) == self._ELEMENT):
                        calculated = True
                    if member == "eigenvalues" and (found := self._collection_call(node)):
                        # Those of whole numbers have their type in Pine and
                        # are floats, like the elements of an inverse.
                        for spec in map(self._element_of, self._collection_specs(found[0])):
                            if self._element_place(spec) == self._ELEMENT:
                                write_element(self._FLOAT_ELEMENT, None, spec)
                                calculated = True
                    if member in _TYPED_BY_ELEMENTS and (found := self._collection_call(node)):
                        by_elements |= self._ELEMENT in map(
                            self._element_place,
                            map(self._element_of, self._collection_specs(found[0])))
                    if ((name, namespace) == ("int", None) and len(node.args) == 1
                            and not node.kwargs):
                        forms.append((node, owner, self._NOT_WHOLE))
                    elif name == "new" and namespace in self._udt_defs:
                        names = [field.name for field in self._udt_defs[namespace] or ()]
                        specs = self._udt_field_type_specs.get(namespace) or {}
                        for member, value in (*zip(names, node.args), *node.kwargs.items()):
                            give(value, specs.get(member))
                            if (namespace, member) in fields:
                                write((namespace, member), (value,), owner)
                    elif (name, namespace) == ("security_lower_tf", "request"):
                        # Its values fill an array, each part of a tuple one of its own.
                        payload = self._security_payload_node(node)
                        notes = node.annotations or {}
                        kinds = notes.get("lower_tf_tuple_element_types")
                        if kinds:
                            literals, _others = self._tuple_literals(payload, owner)
                            filled = [elements(literals, index) for index in range(len(kinds))]
                            links.extend(map(set, filled))
                        else:
                            kinds = (notes.get("lower_tf_element_pine_type"),)
                            filled = [{None: (payload, owner)}]
                        for kind, parts in zip(kinds, filled):
                            spec = (None if kind in (None, PineType.UNKNOWN)
                                    else TypeSpec.primitive(kind.value))
                            for part, holder in parts.values():
                                write_element(part, holder, spec)
                    elif namespace == "array" and (name == "new" or name in ARRAY_SCALAR_CTORS):
                        size, value = bind_array_constructor_arguments(node, name)
                        write_element(first_element((size,), value), owner,
                                      self._element_spec(node))
                    elif (name, namespace) == ("new", "matrix"):
                        rows, columns, value = (
                            node.args[index] if index < len(node.args) else node.kwargs.get(given)
                            for index, given in enumerate(("rows", "columns", "initial_value")))
                        write_element(first_element((rows, columns), value), owner,
                                      self._element_spec(node))
                    elif (name, namespace) == ("from", "array"):
                        made.append((node, owner))
                    elif member in ELEMENT_READS | ELEMENT_WRITES | KEY_ARGUMENT and (
                            found := self._collection_call(node)) is not None:
                        collection, arguments = found
                        specs = self._collection_specs(collection)
                        if member in KEY_ARGUMENT:
                            # A key it is asked for is compared with those it has.
                            for spec in specs:
                                if spec is not None and spec.kind == "map":
                                    write_element(
                                        node.kwargs.get("key", arguments[0] if arguments else None),
                                        owner, spec.key)
                        if member in ELEMENT_READS:
                            element_reads.add(id(node.callee))
                        if member in ELEMENT_WRITES:
                            value = node.kwargs.get("value", node.kwargs.get("id2"))
                            if value is None and arguments:
                                value = arguments[0 if member == "fill" else -1]
                            # What another matrix or an array brings is an element already.
                            if (member not in MATRIX_ARITHMETIC
                                    or kind_of(value) in (None, "primitive")):
                                for spec in specs:
                                    write_element(value, owner, self._element_of(spec))
                    elif (member in ("add_row", "add_col") and "array_id" not in node.kwargs
                            and (found := self._collection_call(node)) is not None
                            and all(kind_of(argument) == "primitive" for argument in found[1])):
                        # A row or a column that no array fills holds na.
                        for spec in self._collection_specs(found[0]):
                            write_element(self._NO_VALUE, None, self._element_of(spec))

        def written_type(node, _names):
            """The type a script writes for what ``node`` reads."""
            field = fields.get(reads.get(id(node)))
            return (self._written_spec(node) if field is None
                    else TypeSpec.primitive(field.type_name))

        pine_type = pine_type_query(sources, bindings, written_type)
        for node, owner in made:
            # One float among them makes all of them floats. ``n / 2`` is none:
            # a list of whole numbers takes this one, whatever the C++ holds.
            kinds = [pine_type(argument) for argument in node.args]
            floats = real in kinds or None in kinds and real in map(value_type, node.args)
            for argument in node.args:
                write_element(argument, owner, real if floats else None)
        for value, spec, declared in given:
            # The absolute values and the inverse of whole numbers have their type
            # in Pine and are floats here. Where one of these and whole numbers
            # share a place, the elements of all whole numbers become floats. A
            # value without a known type can be one, if the script makes any.
            taken = pine_type(declared) or spec
            if taken not in (TypeSpec.array(whole), TypeSpec.matrix(whole)):
                continue
            kept = {self._element_place(element)
                    for element in (spec.element, self._element_spec(value))}
            if kept == {self._ELEMENT, self._FLOAT_ELEMENT} and (
                    pine_type(value) or (taken if by_elements else None)) == taken:
                write_element(self._FLOAT_ELEMENT, None, whole)
                calculated = True

        # No line of the script writes the elements that are calculated.
        self._element_values = None if calculated else writes[self._ELEMENT]
        self._int_ranges, self._int_range_users = {}, {}
        self._plan_minus_zeros(shown)
        signed = self._MINUS_ZERO if self._minus_zeros else 0

        def is_double(value, owner, kinds=self._NOT_WHOLE):
            kinds |= signed
            if id(value) in headers:
                kinds &= self._counter_takes(headers[id(value)], value)
            return self._can_be(kinds, value, owner) or self._leaves_exact_range(value, owner)

        # Every read of an element asks for one of these: their answers first.
        for kept in (self._ELEMENT, self._FLOAT_ELEMENT):
            for kinds in (self._INFINITE, self._INFINITE | self._MISSING, self._NOT_WHOLE):
                self._can_be(kinds, kept, None)
        live = {key for key, values in written.items()
                if any(is_double(value, owner) for value, owner in values)}
        live.update(key for key, update, owner in updates if is_double(update, owner))
        whole_loops = {key for key, kept in loops.items() if kept == self._ELEMENT}
        held = (any(is_double(value, owner) for value, owner in writes[self._ELEMENT])
                or not live.isdisjoint(whole_loops))
        # One buffer keeps the history of every variable of a name.
        links.extend(histories.values())
        # A color is a whole number in C++, too, and stays one.
        fixed.update(
            key for key in live.union(*links)
            if any(self._can_be(self._NO_NUMBER, value, owner)
                   for value, owner in (*written.get(key, ()), *writes.get(key, ()))))
        spread = None
        while spread != (len(live), len(fixed)):
            spread = len(live), len(fixed)
            for keys in links:
                for found in (live, fixed):
                    if not found.isdisjoint(keys):
                        found |= keys
        places = live - fixed
        if held:
            # The name a loop gives an element is stored like the element.
            places.update(loops)
        spots = [node for node, owner, kinds in forms if is_double(node, owner, kinds)]
        self._checked_indexes = {
            id(node) for node, owner in indexes
            if self._can_be(self._INFINITE | self._MISSING, node, owner)}

        def is_whole(nodes):
            kinds = [kind for kind in map(value_type, nodes) if kind != missing]
            return bool(kinds) and all(kind == whole for kind in kinds)

        # The declarations in their order: each answer is kept for the next.
        whole_names = {key for key, nodes in typed.items() if is_whole(nodes)}
        self._index_int_whole = (whole_names | whole_loops | counters) & places

        def width(key):
            if key in parameters:
                known_int = self._func_param_int_cpp_type(*parameters[key], None) in NA_PRESERVING_INT_TYPES
            elif key in results:
                known_int = (self._callsite_callable_return_pine_type(results[key], None)
                             == PineType.INT)
            elif key in fields:
                known_int = fields[key].type_name == "int"
            else:
                known_int = key in self._index_int_whole
            return "int64_t" if known_int else None

        widths = {key: width(key) for key in places}
        self._index_int_stores = stores = {
            id(value): key for key in places for value, _owner in written.get(key, ())}
        # The header of a version 5 library's loop loses its fractions, whatever
        # its counter holds. In version 6 a start or a step with a fraction
        # keeps it, and so does every end (``_loop_end_cpp_type``).
        self._whole_headers = set()
        for key in counters & places:
            loop = declarations[key]
            if loop.rules.counter_type == PineType.INT:
                stores[id(loop.end)] = key
                self._whole_headers.update(
                    id(part) for part in (loop.start, loop.end, loop.step) if part is not None)
        self._index_int_reads = {read: key for read, key in reads.items() if key in places}
        self._index_int_calls = {callee for callee, key in calls.items() if key in places}
        self._index_int_fields = {key[1] for key in fields if widths.get(key)}
        self._index_int_members, self._index_int_series = {}, {}
        for key, decl in declarations.items():
            if key not in places:
                continue
            meta = self.ctx.var_member_metadata_by_node.get(id(decl))
            name = key[1] if meta is None else meta[1]
            if meta is not None:
                self._index_int_members[name] = key
            if self._decl_binding_is_series(*key):
                self._index_int_series[name] = key
        for node in spots:
            if widths.get(stores.get(id(node))) is None and value_type(node) == whole:
                stores[id(node)] = self._INDEX_INT_SPOT
                widths[self._INDEX_INT_SPOT] = "int64_t"
        if held:
            widths[self._ELEMENT] = "int64_t"
            self._element_reads = element_reads
        self._index_int_widths, self._numbers_are_planned = widths, True

    def _plan_minus_zeros(self, shown) -> None:
        """Find what gives a zero whose minus sign counts. ``shown`` are the
        values of ``str.format`` and ``log.*()``, which show it, and all divisors,
        with their functions: one divided by a minus zero is minus infinity.

        A whole number of TradingView is a double: ``str.format("{0}", -n)`` is
        -0 where ``n`` is 0, and so is a name for ``math.round(x - 0.4)`` where
        ``x`` is 0 (recorded). In C++ only a double has that zero, so such a
        sign or product is worked out as one, and each place that holds it on
        its way there is a double, too (``_MINUS_ZERO``). All other whole numbers
        stay what they are."""
        from .constant_values import constant_number

        pending, came = list(shown), set()
        while pending:
            value, owner = pending.pop()
            key = id(value), id(owner)
            if value is None or key in came:
                continue
            came.add(key)
            if self._budget is not None:
                self._budget.check(getattr(value, "loc", None), Phase.CODEGEN)
            if (isinstance(value, FuncCall) and self._callees_of_a_number(value)
                    and constant_number(self, self.ctx.ast, value, "round") is not None):
                # What a function of the script makes of constants is one, too.
                continue
            if self._makes_minus_zero(value, owner):
                self._minus_zeros[id(value)] = value
            _itself, parts = self._whole_number_parts(value, owner, self._MINUS_ZERO)
            pending.extend((part, holder) for part, holder, wanted in parts if wanted)

    def _makes_minus_zero(self, value, owner) -> bool:
        """Whether ``value`` makes a minus zero of numbers that have none: the
        sign of a whole one that can be 0, a product of one that can be 0 with
        one below it, the rest of one below 0, or a rounded float that can lie
        below 0 or bring such a zero itself. A constant has no sign (recorded)."""
        from .constant_values import constant_number

        owner = self._int_value_owners.get(id(value), owner)
        found = False
        if isinstance(value, UnaryOp) and value.op == "-":
            size = self._int_range(value.operand, owner)
            found = size is not None and size[0] <= 0 <= size[1]
        elif isinstance(value, BinOp) and value.op == "*":
            sides = self._int_range(value.left, owner), self._int_range(value.right, owner)
            found = None not in sides and any(
                zero[0] <= 0 <= zero[1] and below[0] < 0
                for zero, below in (sides, sides[::-1]))
        elif isinstance(value, BinOp) and value.op == "%":
            size = self._int_range(value.left, owner)
            found = size is not None and size[0] < 0
        elif isinstance(value, FuncCall):
            name, namespace = self._resolve_callee(value.callee)
            given = (*value.args, *value.kwargs.values())
            if (namespace, name) in self._DOUBLE_EMITTING_INT_CALLS and len(given) == 1:
                size = self._int_range(given[0], owner)
                found = (size is None or size[0] < 0) and self._can_be(
                    self._FRACTION, given[0], owner)
        return found and constant_number(self, self.ctx.ast, value) is None

    # The calls whose text shows the sign of a zero.
    _SIGN_SHOWING_CALLS = frozenset({
        ("format", "str"), ("info", "log"), ("warning", "log"), ("error", "log")})
    # What a value can be beside a finite whole number (``_can_be``). The fourth
    # is no number at all: a text, a bool, a color, a member of an enum. The
    # last is a zero whose minus sign counts (``_plan_minus_zeros``).
    _INFINITE, _MISSING, _FRACTION, _NO_NUMBER, _MINUS_ZERO = 1, 2, 4, 8, 16
    _NOT_WHOLE = _INFINITE | _MISSING | _FRACTION
    # What no line of the script writes: na, where a block ends without a value
    # or an object is made without a field, a value of an unknown source and an
    # element that is no number.
    _NO_VALUE = NaLiteral()
    _UNKNOWN_VALUE = (None, "unknown")
    _OTHER_VALUE = (None, "other")
    _UNWRITTEN_KINDS = {_UNKNOWN_VALUE: _MISSING | _FRACTION, _OTHER_VALUE: _NO_NUMBER}
    # Functions that can leave the finite range on finite arguments, and
    # built-ins that hand an infinity on. Any other one counts as finite.
    _INFINITE_MATH = frozenset({"exp", "log", "log10", "pow"})
    _INFINITY_KEEPING_CALLS = frozenset({
        "math.avg", "math.round_to_mintick", "math.sqrt", "math.todegrees",
        "math.toradians", "ta.change", "ta.valuewhen",
    })
    # The parts of a date: na of na, and a whole number of every other argument.
    _DATE_CALLS = frozenset({
        "year", "month", "dayofmonth", "dayofweek",
        "hour", "minute", "second", "weekofyear",
    })

    def _can_be(self, wanted: int, value, owner) -> bool:
        """Whether ``value``, in the function ``owner``, can be one of these
        kinds, by itself or through a value it is made of
        (``_whole_number_parts``). Whoever asks for a missing number asks for
        an infinite one, too: the difference of two infinities is na."""
        known = self._number_kinds
        self._int_binding_inventory()  # It has the function each name stands in.
        # The value stays with its answers: no other one gets its id.
        self._number_nodes[id(value)] = value
        pending = [(value, owner, wanted, None)]
        came = {}  # a question -> the one it is a part of
        while pending:
            value, owner, wanted, above = pending.pop()
            key = (id(value), id(owner), wanted)
            if value is None or not wanted or key in came:
                continue
            came[key] = above
            if key not in known:
                if self._budget is not None:
                    self._budget.check(getattr(value, "loc", None), Phase.CODEGEN)
                itself, parts = self._whole_number_parts(value, owner, wanted)
                if not itself & wanted:
                    pending.extend((*part, key) for part in parts)
                    continue
            elif not known[key]:
                continue
            while key is not None:
                known[key] = True
                key = came[key]
            return True
        known.update(dict.fromkeys(came, False))
        return False

    def _whole_number_parts(self, value, owner, wanted):
        """What ``value`` can be by itself beside a finite whole number, and
        the values it is made of: each with the function it stands in and with
        what of ``wanted`` it hands on.

        A quotient has a fraction, and by anything but a fixed number other
        than zero it can be infinite or na. Signs, sums, products, selected
        arms, names and fields through all their writes, elements through all
        that is written to one, parameters through all their arguments and
        results of script functions are what their parts are. An earlier value
        can be missing.

        ``_number_writes`` has what the inventory of names leaves out: what is
        written to an element, by its place, which stands for a value here, to
        the name of a loop or of a tuple, and to a field, by the field and by
        each node that reads it.
        """
        from .constant_values import constant_number

        if isinstance(value, partial):
            return value(wanted)  # A place that is read (``_read_place``).
        # A request asks without knowing the function a name stands in.
        owner = self._int_value_owners.get(id(value), owner)

        def handed(*values, kinds=wanted):
            return [(part, owner, kinds) for part in values]

        if isinstance(value, tuple):
            if value in self._UNWRITTEN_KINDS:
                return self._UNWRITTEN_KINDS[value], ()
            # The arguments of ``array.from("a")`` are among these writes, but a
            # list of numbers holds numbers alone.
            return 0, [(*written, wanted & ~self._NO_NUMBER)
                       for written in self._number_writes[value]]
        if isinstance(value, NaLiteral):
            return self._MISSING, ()
        if isinstance(value, NumberLiteral):
            return self._FRACTION if value.value % 1 else 0, ()
        if isinstance(value, (BoolLiteral, ColorLiteral, StringLiteral, TupleLiteral)):
            return self._NO_NUMBER, ()
        minus = self._MINUS_ZERO if id(value) in self._minus_zeros else 0
        if isinstance(value, BinOp):
            if value.op in _BOOL_RESULT_BINOPS:
                return self._NO_NUMBER, ()
            if value.op not in ("/", "%"):
                return minus, handed(value.left, value.right)
            divisor = constant_number(self, self.ctx.ast, value.right)
            if value.op == "%":
                # The rest of an infinity is na, never infinite.
                return minus if divisor else minus | self._MISSING, handed(
                    value.left, value.right,
                    kinds=wanted if wanted & self._MISSING else wanted & ~self._INFINITE)
            if not divisor:
                # A minus zero turns the sign of the infinity that it gives.
                return self._NOT_WHOLE, handed(
                    value.left, value.right, kinds=wanted & self._MINUS_ZERO)
            fixed = constant_number(self, self.ctx.ast, value)
            if fixed is not None:
                return self._FRACTION if fixed % 1 else 0, ()
            return self._FRACTION, handed(value.left)
        if isinstance(value, UnaryOp):
            return ((minus, handed(value.operand)) if value.op in ("+", "-")
                    else (self._NO_NUMBER, ()))
        if isinstance(value, Ternary):
            return 0, handed(value.true_val, value.false_val)
        if isinstance(value, (IfStmt, SwitchStmt, ForStmt, ForInStmt, WhileStmt)):
            return self._MISSING if _can_lack_value(value) else 0, handed(*_last_values(value))
        if isinstance(value, Assignment):
            return 0, [*handed(self._assigned_value(value)),
                       *handed(value.target, kinds=wanted & self._NO_NUMBER)]
        if isinstance(value, VarDecl):
            key = id(value), value.name
            return self._named_number_parts(
                key, self._int_binding_inventory()[0].get(key, ()), value, wanted)
        if isinstance(value, Subscript):
            newest = isinstance(value.index, NumberLiteral) and value.index.value == 0
            return 0 if newest else self._MISSING, handed(value.object)
        if isinstance(value, Identifier):
            if value.name in self._length_constants:
                # It has the type its value is written in already.
                return 0, ()
            binding = self._int_value_binding(value, owner)
            if binding is not None:
                declaration = (self.ctx.identifier_binding_nodes.get(id(value))
                               or self._numeric_sources().declarations.get(binding[0][0]))
                return 0, handed(self._read_place(
                    (*binding[0], id(declaration)), self._named_number_parts,
                    *binding, declaration))
            if owner is not None and value.name in owner.node.params:
                index = owner.node.params.index(value.name)
                return 0, handed(self._read_place(
                    (id(owner), index), self._parameter_number_parts, owner, index))
            return self._built_in_kinds(
                value.name, sigs.get_variable_type_spec(None, value.name)), ()
        if isinstance(value, MemberAccess):
            return self._member_number_parts(value, owner, wanted)
        if isinstance(value, FuncCall):
            return self._called_number_parts(value, owner, wanted)
        return self._MISSING | self._FRACTION, ()

    def _read_place(self, key, parts, *of):
        """A variable, a parameter or a field as one value that all its reads
        are made of: its writes are gone through once, not once for each read.
        ``parts`` gives them, asked with ``of`` and with what is wanted."""
        return self._number_nodes.setdefault(key, partial(parts, *of))

    def _named_number_parts(self, key, values, declaration, wanted):
        """``_whole_number_parts`` of a variable: ``values`` are its writes in
        the inventory of names."""
        written = self._number_writes.get(key)
        if not values and written is None:
            return self._MISSING | self._FRACTION, ()
        hint = declaration.type_hint if isinstance(declaration, VarDecl) else None
        takes = {}
        if isinstance(declaration, ForStmt):
            takes = {id(part): self._counter_takes(declaration, part)
                     for part in (declaration.start, declaration.step)}
        return 0 if hint in (None, "int", "float") else self._NO_NUMBER, [
            (value, owner, wanted & takes.get(id(value), wanted))
            for value, owner in (*values, *(written or ()))]

    def _counter_takes(self, loop: ForStmt, part) -> int:
        """What the counter of a loop can be by ``part``, its start or its
        step. It is never missing: a loop from na makes no pass, and one by na
        only the first. A minus zero that it starts from is its first number
        (recorded), and no step makes one. In a library of version 5 it is
        always a whole number, so the header loses its fractions."""
        if loop.rules.counter_type == PineType.INT:
            return self._INFINITE
        signed = self._MINUS_ZERO if part is loop.start else 0
        return self._INFINITE | self._FRACTION | signed

    def _parameter_number_parts(self, info, index, wanted):
        """``_whole_number_parts`` of a parameter: the arguments of all calls.
        One with a written number type takes numbers alone, whatever a call
        that can mean several methods brings."""
        if not self._takes_number(info, index):
            return self._NO_NUMBER, ()
        declared = self.ctx.func_declared_param_type_specs.get(info.name) or ()
        if index < len(declared) and declared[index] is not None:
            wanted &= ~self._NO_NUMBER
        arguments = [(argument, caller, wanted) for argument, caller, _written
                     in self._int_boundary_inputs()[0].get((info.name, index), ())]
        known = arguments and all(argument is not None for argument, *_rest in arguments)
        return 0 if known else self._MISSING | self._FRACTION, arguments

    def _takes_number(self, info, index) -> bool:
        """Whether a parameter can hold a number: no other type is written."""
        declared = self.ctx.func_declared_param_type_specs.get(info.name) or ()
        spec = declared[index] if index < len(declared) else None
        return spec is None or is_number_type(spec)

    def _member_number_parts(self, node: MemberAccess, owner, wanted):
        """``_whole_number_parts`` of a constant, a built-in or a field."""
        writes = self._number_writes
        namespace = ValueBindings.namespace_name(node.object)
        if id(node) not in writes and namespace is not None:
            if namespace in self._enum_defs or self._is_color_value(node):
                return self._NO_NUMBER, ()
            constant = self._builtin_constant(node)
            if constant is not None:
                return 0 if is_number_type(constant.type_spec) else self._NO_NUMBER, ()
            built_in = sigs.get_variable_type_spec(namespace, node.member)
            if built_in is not None:
                return self._built_in_kinds(f"{namespace}.{node.member}", built_in), ()
        key = id(node)
        if key not in writes:
            key = (self.ctx.field_receiver_types.get(id(node))
                   or self._udt_receiver_type_name(node.object, owner)), node.member
        if key in writes:
            values = writes[key]
            return 0, [(self._read_place((id(values),), self._field_number_parts, values),
                        owner, wanted)]
        return self._built_in_kinds(
            "", self._udt_field_type_specs.get(key[0], {}).get(node.member)), ()

    @staticmethod
    def _field_number_parts(values, wanted):
        """``_whole_number_parts`` of a field: ``values`` are its writes."""
        return 0, [(*written, wanted) for written in values]

    def _built_in_kinds(self, path: str, result: TypeSpec | None) -> int:
        """What a built-in can be that gives this type, None for an unknown
        one. ``path`` is its name in ``signatures.NEVER_NA``."""
        if result is not None and not is_number_type(result):
            return self._NO_NUMBER
        whole = result is not None and result.name != "float"
        return ((0 if path in sigs.NEVER_NA else self._MISSING)
                | (0 if whole else self._FRACTION))

    def _kinds_without_signature(self, call: FuncCall) -> int:
        """What a call can be when no signature tells what it gives: no number
        where its type is known and another one, as of ``array.from``, of a
        product of matrices and of a new object."""
        # Whether its elements can be missing isn't asked here.
        with self._ordinary_int_reads():
            spec = self._scanned_type_spec(call)
        return (self._NO_NUMBER if spec is not None and not is_number_type(spec)
                or self._is_color_value(call) else self._MISSING | self._FRACTION)

    def _called_number_parts(self, call: FuncCall, owner, wanted):
        """``_whole_number_parts`` of a call."""
        from .constant_values import constant_number
        from .settled_texts import date_text_argument, date_texts

        def handed(*values, kinds=wanted):
            return [(part, owner, kinds) for part in values]

        callees = self._callees_of_a_number(call)
        if callees:
            if wanted & self._NO_NUMBER and all(
                    self._result_types(info, call, owner) == {PineType.INT}
                    for info, _bound in callees):
                wanted &= ~self._NO_NUMBER
            itself = self._MISSING if any(_can_lack_value(info.node) for info, _ in callees) else 0
            if not self._wide_callable_args(call):
                # Nobody knows what a method of a collection gives here.
                itself |= self._UNWRITTEN_KINDS[self._UNKNOWN_VALUE]
            return itself, [(part, info, wanted) for info, _bound in callees
                            for part in _last_values(info.node)]
        name, namespace = self._resolve_callee(call.callee)
        arguments = (*call.args, *call.kwargs.values())
        # What makes an argument give na, for a function that can say it of
        # nothing else.
        lacking = self._MISSING | self._INFINITE if wanted & self._MISSING else 0
        if (name, namespace) == ("security", "request"):
            return self._MISSING, handed(
                self._security_payload_node(call), kinds=wanted & ~self._MISSING)
        if (name, namespace) == ("security_lower_tf", "request"):
            return self._NO_NUMBER, ()  # an array, which its signature can't say
        found = self._collection_call(call)
        specs = [spec for spec in (self._collection_specs(found[0]) if found is not None else ())
                 if spec is not None and spec.kind in sigs.COLLECTION_RESULTS]
        if specs:
            itself, parts, method = 0, [], call.callee.member
            for spec in specs:
                place = (self._element_place(self._element_of(spec))
                         if method in ELEMENT_READS else None)
                if place is None:
                    given = sigs.collection_result(spec, method)
                    itself |= (self._kinds_without_signature(call) if given is None
                               else self._built_in_kinds(f"{spec.kind}.{method}()", given))
                    continue
                result = sigs.method_result(spec.kind, method)
                # A key that a map doesn't have gives na, and so do an empty array
                # and a missing index, row or column.
                if spec.kind == "map" or result != sigs.ELEMENT:
                    itself |= self._MISSING
                if result == sigs.MEAN:
                    itself |= self._FRACTION
                places = (value for parameter, value in call.kwargs.items()
                          if is_place(spec.kind, method, parameter))
                parts += [(place, None, wanted), *handed(*found[1], *places, kinds=lacking)]
            return itself, parts
        signed = wanted & self._MINUS_ZERO
        if namespace == "math":
            rounded = self._MINUS_ZERO if id(call) in self._minus_zeros else 0
            if name == "round" and len(arguments) == 1:
                # A minus zero that it is given loses its sign, but not in the
                # other two (recorded).
                return rounded, handed(*arguments, kinds=lacking)
            if name in ("floor", "ceil"):
                return rounded, handed(*arguments, kinds=wanted & ~self._FRACTION)
            if name == "abs":
                return 0, handed(*arguments, kinds=wanted & ~self._MINUS_ZERO)
            if name in ("max", "min"):
                return 0, handed(*arguments)
            if name in self._INFINITE_MATH:
                fixed = constant_number(self, self.ctx.ast, call)
                return (self._NOT_WHOLE if fixed is None
                        else self._FRACTION if fixed % 1 else 0), ()
        if namespace is None:
            if name in ("int", "float"):
                # ``int(-0.4)`` is 0 without a sign (recorded).
                return 0, handed(*arguments, kinds=wanted & ~(self._FRACTION | self._MINUS_ZERO)
                                 if name == "int" else wanted)
            if name == "nz":
                source = call.args[0] if call.args else call.kwargs.get("source")
                return 0, [
                    *handed(source, kinds=wanted & (self._FRACTION | self._NO_NUMBER) | signed),
                    *handed(*call.args[1:], call.kwargs.get("replacement"))]
            if date_text_argument(call) is not None:
                return self._MISSING if date_texts(call)[1] else 0, ()
            if name in self._DATE_CALLS:
                return 0, handed(*arguments, kinds=lacking)
            if name == "color":
                return self._NO_NUMBER, ()
        family = self._input_scalar_family(call, name, namespace)
        if family in ("int", "time"):
            # An input that nobody sets is its default.
            return 0, handed(self._get_input_default(call), kinds=wanted & self._MISSING)
        path = (f"input.{family}" if family is not None
                else name if namespace is None else member_path(call.callee))
        function = sigs.get_value_function(path) if path else None
        if f"{path}()" in sigs.NEVER_NA:
            return 0, ()
        if function is None:
            return self._kinds_without_signature(call), ()
        parts = handed(*arguments, kinds=wanted & self._INFINITE
                       if path in self._INFINITY_KEEPING_CALLS
                       else signed if path == "math.sign" else 0)
        form = sigs.resolve_overload(function, len(arguments))
        if not form.type_of:
            return self._built_in_kinds(f"{path}()", form.value_type), parts
        # It gives back a value it is given, or na before there is one.
        deciding = (value for _parameter, value in deciding_arguments(function, form, call))
        return (self._MISSING | (self._FRACTION if form.result == sigs.MEAN else 0),
                parts + handed(*deciding, kinds=wanted & (self._FRACTION | self._NO_NUMBER) | signed))

    def _global_hint_names(self) -> dict[str, str]:
        """Index direct declarations once; a block hint belongs only to its binding."""
        hints = getattr(self, "_global_hint_names_cache", None)
        if hints is None:
            hints = self._global_hint_names_cache = {
                stmt.name: stmt.type_hint for stmt in self.ctx.ast.body
                if isinstance(stmt, VarDecl) and stmt.type_hint
            }
        return hints

    def _global_color_hint(self, name: str) -> bool:
        return self._global_hint_names().get(name) == "color"

    def _global_bool_hint(self, name: str) -> bool:
        return self._global_hint_names().get(name) == "bool"

    def _global_string_hint(self, name: str) -> bool:
        return self._global_hint_names().get(name) == "string"

    def _global_float_na_selection(
        self, name: str, ptype: PineType, decl: VarDecl | None = None,
    ) -> bool:
        """Explicit floats and nullable float selections retain double storage."""
        expr = (decl.value if decl is not None
                else getattr(self.ctx, "global_expr_map", {}).get(name))
        return (ptype == PineType.FLOAT
                and (self._global_hint_names().get(name) == "float"
                     or (isinstance(expr, Ternary) and self._selection_contains_na(expr))))

    def _int_slot_cpp_type(self, name: str | None,
                           declared: str | None = None) -> str | None:
        """The numeric destination family of a scalar or series write.

        ``declared`` short-circuits the lookup for an emitter that already
        knows the storage type it is about to spell (a local declaration).
        """
        if declared is not None:
            resolved = declared
        elif name is None:
            return None
        else:
            resolved = self._scalar_store_cpp_type(name)
        return resolved if resolved in (*NA_PRESERVING_INT_TYPES, "bool", "double") else None

    def _func_param_int_cpp_type(self, fi, index: int,
                                 call_site_idx: int | None) -> str | None:
        """The numeric C++ family of scalar parameter ``index`` of ``fi``.

        Mirrors the parameter-type branches of ``emit_top._emit_func_def`` in
        the same order, keeping integer and float outcomes. A value crossing
        into an integer parameter narrows, and Pine's ``color`` is
        one of them (the engine packs a color as an integer). History
        parameters become ``const Series<T>&`` and are not a narrowing slot.
        """
        node = getattr(fi, "node", None)
        if node is None or index >= len(node.params or ()):
            return None
        param = node.params[index]
        if getattr(fi, "is_udt_method", False) and index == 0:
            specs = getattr(fi, "param_type_specs", ())
            if not (specs and specs[0] is not None
                    and specs[0].kind == "primitive" and specs[0].name == "int"):
                return None
        if param in self.ctx.func_series_vars.get(fi.name, set()):
            return None
        declared = list(
            getattr(self.ctx, "func_declared_param_type_specs", {}).get(
                fi.name, ()
            )
        )
        variant = (
            getattr(self.ctx, "func_callsite_param_types", {}).get(
                (fi.name, call_site_idx), ()
            )
            if call_site_idx is not None
            else ()
        )
        numeric = (*NA_PRESERVING_INT_TYPES, "double")
        if (index >= len(declared) or declared[index] is None) and index < len(variant):
            own = {
                PineType.INT: "int64_t",
                PineType.COLOR: "int64_t",
                PineType.FLOAT: "double",
            }
            if variant[index] in (*own, PineType.BOOL, PineType.STRING):
                return own.get(variant[index])
            # ``c ? na : 7`` has no type in its call. The parameter has the
            # one that another call has shown, and where that is a whole
            # number, a missing one has to stay missing on its way in.
            numeric = NA_PRESERVING_INT_TYPES
        specs = getattr(fi, "param_type_specs", []) or []
        if index < len(specs) and specs[index] is not None:
            cpp_t = self._wide_declared_int_param(
                fi, index, self._type_spec_to_cpp(specs[index]))
            return cpp_t if cpp_t in numeric else None
        if index < len(fi.param_types):
            cpp_t = self._wide_declared_int_param(
                fi, index, PINE_TYPE_TO_CPP.get(fi.param_types[index], "double"))
            return cpp_t if cpp_t in numeric else None
        return None

    def _func_param_is_bool(self, fi, index: int,
                            call_site_idx: int | None = None) -> bool:
        """Whether one emitted user-function parameter is Pine ``bool``."""
        node = getattr(fi, "node", None)
        if node is None or index >= len(node.params or ()):
            return False
        declared = list(
            getattr(self.ctx, "func_declared_param_type_specs", {}).get(
                fi.name, ()
            )
        )
        if index < len(declared) and declared[index] is not None:
            spec = declared[index]
            return spec.kind == "primitive" and spec.name == "bool"
        variant = (
            getattr(self.ctx, "func_callsite_param_types", {}).get(
                (fi.name, call_site_idx), ()
            )
            if call_site_idx is not None
            else ()
        )
        if index < len(variant):
            return variant[index] == PineType.BOOL
        specs = getattr(fi, "param_type_specs", []) or []
        if index < len(specs) and specs[index] is not None:
            spec = specs[index]
            return spec.kind == "primitive" and spec.name == "bool"
        return index < len(fi.param_types) and fi.param_types[index] == PineType.BOOL

    def _is_point_field(self, node) -> bool:
        """Whether ``node`` reads or writes a field of a chart.point."""
        if not isinstance(node, MemberAccess) or node.member not in CHART_POINT_FIELDS:
            return False
        owner = self._type_spec_from_expr(node.object)
        return (
            (owner is not None and owner.name == "chart.point")
            or self._infer_type(node.object) == "ChartPoint"
            or (isinstance(node.object, Identifier)
                and getattr(self, "_tuple_binding_cpp_types_by_name", {}).get(
                    node.object.name) == "ChartPoint")
        )

    def _udt_field_cpp_type(self, target_node) -> str | None:
        """The C++ type of a field of an object, or of a chart.point that the
        script changes; ``None`` for anything else."""
        if not isinstance(target_node, MemberAccess):
            return None
        if self._points_have_names and self._is_point_field(target_node):
            return CHART_POINT_FIELDS[target_node.member]
        owner = self._type_spec_from_expr(target_node.object)
        if owner is None or owner.kind != "udt" or not owner.name:
            return None
        spec = (self._udt_field_type_specs.get(owner.name) or {}).get(
            target_node.member
        )
        return self._type_spec_to_cpp(spec) if spec is not None else None

    def _udt_field_int_cpp_type(self, target_node) -> str | None:
        """Integer C++ type of a UDT field write target, else ``None``.

        Mirrors the record layout in ``base.generate``, which widens a Pine
        ``int`` field to ``int64_t`` so epoch values and the na sentinel fit.
        """
        cpp_type = self._udt_field_cpp_type(target_node)
        if cpp_type == "int":
            cpp_type = "int64_t"
        return cpp_type if cpp_type in (*NA_PRESERVING_INT_TYPES, "bool") else None

    def _udt_field_is_string(self, target_node) -> bool:
        """Whether a UDT field write target is a ``string`` field (a C++
        ``std::string``)."""
        return self._udt_field_cpp_type(target_node) == "std::string"

    def _udt_field_is_double(self, target_node) -> bool:
        """Whether a UDT field write target is a ``float`` field (a C++
        ``double``)."""
        return self._udt_field_cpp_type(target_node) == "double"

    def _coerce_int_slot(self, cpp_val: str, node, target_cpp_type: str | None,
                         *, value_is_double: bool | None = None) -> str:
        """Route a value into a numeric destination without losing ``na``.

        A double NaN cannot be narrowed implicitly, and an integer na
        sentinel cannot cross into the other integer width without losing
        its sentinel. Same-width integral slots keep their established C++
        spelling; width changes check the original source value first.
        ``value_is_double`` overrides the AST judgement for emitters that
        build their own expression text.
        """
        if self._index_int_target(node):
            # It was made a double where it is written.
            value_is_double = True
        if target_cpp_type == "double":
            if (value_is_double is True
                    or (node is not None and not self._integer_na_operand(node))):
                return cpp_val
            return self._coerce_double_slot(cpp_val, node)
        if target_cpp_type == "bool":
            return self._coerce_bool_expr(cpp_val, node)
        if target_cpp_type not in NA_PRESERVING_INT_TYPES:
            return cpp_val
        selection = getattr(self, "_security_selection_context", None)
        if (selection is not None and target_cpp_type == "int"
                and selection["types"].get(cpp_val) == "int64_t"):
            # The requested selection reads its own series, even when the
            # chart symbol for that declaration has narrower storage.
            return na_preserving_int_cast(cpp_val, target_cpp_type)
        if cpp_val in {"na<double>()", "na<int>()", "na<int64_t>()"}:
            # A bare na needs no round trip through the source width.
            return f"na<{target_cpp_type}>()"
        if self._INTEGRAL_CPP_TEXT.match(cpp_val):
            return cpp_val
        if ((target_cpp_type == "int" and cpp_val.startswith("get_input_int("))
                or (target_cpp_type == "int64_t"
                    and cpp_val.startswith("get_input_int64("))):
            # Engine ABI declarations return exactly these widths, and their
            # integer na sentinel already matches the destination slot.
            return cpp_val
        if (target_cpp_type == "int" and node is not None and self._security_names
                and self._security_reads_kept_integer(node, self._security_names)):
            # The same for the variables that a requested function keeps: C++
            # would cut a missing one to 0.
            return na_preserving_int_cast(cpp_val, target_cpp_type)
        if value_is_double is None:
            value_is_double = self._emitted_value_is_double(node)
        if value_is_double:
            return na_preserving_int_cast(cpp_val, target_cpp_type)
        if node is None:
            return cpp_val
        source_cpp_type = self._infer_type(node)
        owner = self._func_info_map.get(
            getattr(self, "_active_func_name", "") or "")
        if (isinstance(node, MemberAccess)
                and self._expr_returns_wide_int(node, owner, set(), None)):
            source_cpp_type = self._udt_field_int_cpp_type(node) or source_cpp_type
        if isinstance(node, Identifier):
            declaration = self.ctx.identifier_binding_nodes.get(id(node))
            if ((isinstance(declaration, VarDecl)
                 and self._is_int64_builtin_init(node.name, declaration))
                    or (declaration is None
                        and id(node) not in self.ctx.identifier_decl_bindings
                        and self._is_int64_builtin_init(node.name))):
                source_cpp_type = "int64_t"
        if (source_cpp_type in NA_PRESERVING_INT_TYPES
                and source_cpp_type != target_cpp_type):
            return na_preserving_int_cast(cpp_val, target_cpp_type)
        return cpp_val

    def _coerce_raw_slot(self, cpp_val: str, node, target_cpp_type: str | None) -> str:
        """``_coerce_int_slot`` for a place that takes the text as it is: C++
        would turn a double into its whole number without a word, and each
        machine makes another number of a missing one."""
        whole = target_cpp_type in NA_PRESERVING_INT_TYPES
        return self._coerce_int_slot(
            cpp_val, node, target_cpp_type,
            value_is_double=whole and self._stands_in_a_double(node) or None)

    def _coerce_double_slot(self, cpp_val: str, node) -> str:
        """Route a value into a ``double`` while preserving integer ``na``.

        A designated initializer (a user-defined record's ``float`` field:
        ``Cell.new(v = bar_index)``) cannot narrow a non-constant ``int`` or
        ``int64_t`` there, which did not compile; TradingView holds the
        number, an integer na as na (fixtures/array_history_tv uctor_float).
        Packed colors in a nullable ternary still need an integer-na conversion.
        A double, an integer literal or an expression of literals (a constant
        a double holds exactly narrows) and a bare na keep their spelling."""
        if node is not None:
            if self._text_type(node) == "bool":
                # Direct callers include braced float-field initializers,
                # which need an explicit conversion even for a finite bool.
                return f"(double)({self._bool_text_condition(node, cpp_val)})"
            if self._infer_type(node) not in ("int", "int64_t", "double"):
                return cpp_val
        constant = self._pure_int_literal_value(node)
        # Integral selections such as packed colors retain a typed sentinel;
        # ordinary nullable numeric ternaries already emit a floating NaN.
        nullable_int_selection = (
            isinstance(node, Ternary)
            and self._selection_contains_na(node)
            and self._infer_type(node) in NA_PRESERVING_INT_TYPES
        )
        if (self._INTEGRAL_CPP_TEXT.match(cpp_val)
                or (constant is not None and abs(constant) <= 2 ** 53)
                or (not nullable_int_selection
                    and self._double_in_cpp(node))):
            return cpp_val
        return self._double_cpp(cpp_val)

    def _double_cpp(self, cpp_val: str) -> str:
        """``cpp_val`` as a C++ double, whatever number it is there: na for a
        missing one."""
        if self._INTEGRAL_CPP_TEXT.match(cpp_val):
            return f"(double)({cpp_val})"
        if cpp_val in {"na<double>()", "na<int>()", "na<int64_t>()"}:
            return "na<double>()"
        occupied = set(re.findall(r"\b[A-Za-z_]\w*\b", cpp_val))
        temporary = "_pf_w"
        while temporary in occupied:
            temporary += "_"
        # A bool (TradingView refuses one here: CE10123, CE10173) is 1 or 0,
        # never na, whatever is_na() of a bool resolves to.
        return (f"[&](){{ auto {temporary} = ({cpp_val}); "
                f"if constexpr (std::is_floating_point_v<decltype({temporary})> "
                f"|| std::is_same_v<decltype({temporary}), bool>) "
                f"return (double){temporary}; "
                f"else return is_na({temporary}) ? na<double>() : (double){temporary}; }}()")

    def _coerce_int_slot_with_cast(
        self, cpp_val: str, node, target_cpp_type: str
    ) -> str:
        """Preserve an explicit integral cast when no Na conversion is needed.

        A few public textual contracts intentionally show the destination cast
        (drawing ABI coordinates and security history offsets).  Keep that
        spelling for values already proven integral; double-valued expressions
        still take `_coerce_int_slot`'s na-preserving lambda.
        """
        rendered = self._coerce_int_slot(cpp_val, node, target_cpp_type)
        if (rendered == cpp_val
                and (self._INTEGRAL_CPP_TEXT.match(cpp_val)
                     or not self._emitted_value_is_double(node))):
            return f"({target_cpp_type})({cpp_val})"
        return rendered

    def _coerce_bool_expr(self, cpp_val: str, node=None) -> str:
        """Lower a Pine scalar used in a boolean context.

        Pine treats ``na`` as false when a numeric expression is consumed by
        ``if``, a ternary, ``and``/``or``, or a boolean parameter.  A C++
        conversion does not: NaN and the integer ``na`` sentinel are both
        truthy.  Keep compile-time literals and expressions already typed as
        ``bool`` byte-identical; every other numeric scalar goes through the
        one single-evaluation runtime helper.

        The helper deliberately does not reject an unresolved shape.  The
        analyzer has already admitted the expression, and preserving its
        existing lowering with a warning is preferable to introducing a new
        refusal for a population script.
        """
        # Text-only helper paths (notably security registration) do not carry
        # an AST node from which to prove the scalar type.  Keep their
        # established spelling; the typed chart/security visitors pass the
        # original node and take the exact path below.
        if node is None:
            return cpp_val
        if cpp_val.strip() in {"true", "false", "na<bool>()"}:
            return cpp_val
        if cpp_val.strip() in {
            "is_first_tick()", "is_last_tick_", "barstate_islast_",
            "tf_change(prev_bar_timestamp_, current_bar_.timestamp)",
        }:
            return cpp_val
        if isinstance(node, FuncCall):
            func_name, namespace = self._resolve_callee(node.callee)
            if namespace == "timeframe" and func_name == "change":
                return cpp_val
            if namespace == "session":
                return cpp_val
        if (isinstance(node, MemberAccess)
                and isinstance(node.object, Identifier)
                and node.object.name in {
                    "barstate", "chart", "session", "timeframe"
                }
                and self._infer_type(node) == "bool"):
            return cpp_val
        inferred = self._infer_type(node)
        if inferred == "bool":
            return cpp_val
        if inferred not in {"double", "int", "int64_t"}:
            # Non-numeric values cannot carry Pine's numeric na sentinel. The
            # ordinary C++ conversion is the established fallback for handles
            # and other engine values.
            return cpp_val
        if isinstance(node, (NumberLiteral, BoolLiteral, ColorLiteral)):
            return cpp_val
        if self._is_fixed_number(node):
            return cpp_val
        return pine_truth_cast(cpp_val)

    def _compares_a_bool_kept_as_number(self, left, right) -> bool:
        """Whether ``left`` and ``right`` are bools of the script of which C++
        keeps one as a number: what an indicator gave on an earlier bar, what a
        request brings. The number can be missing, and a bool that isn't there
        is false, so a comparison takes both sides as a condition does
        (``_coerce_bool_expr``)."""
        if (self._body_ops.boolean != "two_state"
                or self._is_na_expr(left) or self._is_na_expr(right)):
            return False
        kinds = {self._infer_type(left), self._infer_type(right)}
        if "bool" in kinds or not kinds <= NA_SCALAR_CPP:
            return "bool" in kinds and not kinds.isdisjoint(NA_SCALAR_CPP)
        # Two numbers of C++: only what can be no number can be a bool.
        owner = self._func_info_map.get(getattr(self, "_active_func_name", "") or "")
        return getattr(self, "_numbers_are_planned", False) and all(
            self._can_be(self._NO_NUMBER, side, owner) and self._text_type(side) == "bool"
            for side in (left, right))

    def _na_reassign_cpp_type(self, name: str) -> str | None:
        """Declared scalar C++ type of a ``:=`` reassignment target ``name``, so a
        bare-``na`` RHS (``x := na``) can be spelled ``na<T>()`` matching the
        member/local type instead of the default ``na<double>()``.

        Assigning a double quiet-NaN into an ``int``/``int64_t``/``bool`` member is
        undefined behaviour (NaN->int is unspecified; on ARM64 it saturates to 0,
        which is not the ``na<T>()`` sentinel) and defeats ``is_na<T>()``.
        Use the same storage lookup as a present value.
        """
        # Maps and matrices use their default-constructed null ID for Pine
        # ``na``. Arrays still lack a nullable runtime representation.
        collection_spec = self._collection_spec_for_name(name)
        if (collection_spec is not None
                and collection_spec.kind in {"map", "matrix"}):
            return self._type_spec_to_cpp(collection_spec)
        if ((collection_spec is not None
                and collection_spec.kind == "array")
                or self._identifier_udt_type(name) is not None):
            return None
        cpp_type = self._scalar_store_cpp_type(name)
        # Only the retypeable scalar types are meaningful; ``double`` already
        # lowers to ``na<double>()`` and everything else is left untouched.
        if cpp_type in ("int", "int64_t", "bool", "std::string"):
            return cpp_type
        return None

    # ------------------------------------------------------------------
    # BUG 2: collection (array / map / matrix) lvalue aliasing
    # ------------------------------------------------------------------

    def _collection_lvalue_spec(self, expr, spec_of=None):
        """If ``expr`` is a bare ``Identifier`` naming an array/map/matrix
        var/global member, return its ``TypeSpec``; else ``None``. Pine
        collections are reference types, so a local bound to such an lvalue and
        then mutated through must ALIAS it, not value-copy. ``spec_of`` gives
        the type of a name while its function is not being written."""
        if isinstance(expr, MemberAccess):
            spec = self._type_spec_from_expr(expr) if spec_of is None else None
            if (spec is not None and spec.kind == "array"
                    and spec.element == TypeSpec.primitive("int64")):
                # A timestamp field passed through a local is still the
                # same vector. Copy/slice calls retain their separate path.
                return spec
            return None
        if not isinstance(expr, Identifier):
            return None
        spec = (self._collection_spec_for_name(expr.name) if spec_of is None
                else spec_of(expr))
        if spec is not None and spec.kind in ("array", "map", "matrix"):
            return spec
        return None

    def _collection_lvalue_selection_spec(self, expr, spec_of=None):
        """``TypeSpec`` if ``expr`` is a collection lvalue OR a ternary/switch
        whose every selectable branch is a collection lvalue of the SAME C++
        type; ``None`` otherwise (so ``array.new(...)`` ctors, copies, function
        returns, and mixed selections keep value-copy semantics). Mirrors
        the former UDT alias-selection path."""
        direct = self._collection_lvalue_spec(expr, spec_of)
        if direct is not None:
            return direct
        branches: list = []
        if isinstance(expr, Ternary):
            branches = [expr.true_val, expr.false_val]
        elif isinstance(expr, SwitchStmt):
            for _case_expr, stmts in (expr.cases or []):
                if not stmts:
                    return None
                last = stmts[-1]
                branches.append(last.expr if isinstance(last, ExprStmt) else last)
            if expr.default_body:
                last = expr.default_body[-1]
                branches.append(last.expr if isinstance(last, ExprStmt) else last)
        else:
            return None
        if not branches:
            return None
        specs = [self._collection_lvalue_spec(b, spec_of) for b in branches]
        if any(s is None for s in specs):
            return None
        cpp_types = {self._type_spec_to_cpp(s) for s in specs}
        if len(cpp_types) == 1:
            return specs[0]
        return None

    def _collection_local_must_alias(self, node, body=None) -> bool:
        """True when the local ``node`` declares an alias of an existing
        collection lvalue that is later MUTATED in the enclosing function body
        (``local.push/unshift/insert/remove/set/clear/pop/...``). A purely-read
        local needn't alias; a local REASSIGNED to a different value can't be a
        C++ reference, so it bails to value-copy (returns ``False``). ``body``
        is that of the function being written unless it is given."""
        if body is None:
            body = getattr(self, "_current_func_body", None)
        binding = (id(node), node.name)
        if body is None or binding in self._writes_by_decl:
            return False
        for stmt in self._walk_ast_list(body):
            if (isinstance(stmt, FuncCall)
                    and isinstance(stmt.callee, MemberAccess)
                    and isinstance(stmt.callee.object, Identifier)
                    and stmt.callee.member in COLLECTION_MUTATING_METHODS
                    and self.ctx.identifier_decl_bindings.get(
                        id(stmt.callee.object), ValueBindings.declaration_of(stmt.callee.object)
                    ) == binding):
                return True
        return False

    def _walk_ast_list(self, stmts):
        """Yield every node within a list of statements (depth-first)."""
        for s in stmts:
            yield from self._walk_ast(s)

    def _may_hold_fraction(self, node) -> bool:
        """Whether ``node`` can have a fraction although its kind is a whole
        number: ``n / 2`` keeps the half of an odd ``n``, under a name, too."""
        return has_float_argument_value(
            node, self._numeric_sources(), self.ctx.identifier_decl_bindings)

    def _requested_in_64_bits(self, node, owner) -> bool:
        """Whether a request hands over the whole number ``node`` as an
        ``int64_t``: 32 bits may not hold it, as every time, and it has no
        fraction."""
        return not self._may_hold_fraction(node) and not self._fits_int32(
            self._int_range_or_held(node, owner, self._INT32_RANGE))

    def _security_tuple_epoch_element(self, item: dict, index: int) -> bool:
        """Whether a position of a written request tuple has a whole number 32
        bits may not hold, as every time is."""
        payload = item.get("expr_node")
        if (item.get("is_lower_tf_array") or not item.get("returns_tuple")
                or not isinstance(payload, TupleLiteral)
                or index >= len(payload.elements)):
            return False
        if (self._request_part_kind(item, index) != PineType.INT
                or self._index_int_place(payload.elements[index]) is not None):
            return False
        return self._requested_in_64_bits(
            payload.elements[index], self._func_info_map.get(item.get("containing_func", "")))

    @staticmethod
    def _request_part_kind(item: dict, index: int) -> PineType | None:
        """The kind of a part of a written request tuple, as the analyzer read it."""
        kinds = item.get("tuple_element_types", ()) or (
            item["expr_node"].annotations or {}).get("pf_tuple_element_types", ())
        return kinds[index] if index < len(kinds) else None

    def _request_part_cpp_type(self, item: dict, index: int) -> str:
        """The C++ type that holds a part of a written request tuple. A bool is
        held as one, also where C++ would take its value for a number, as that of
        ``barstate.isconfirmed``: a number that is missing counts as true."""
        if self._security_tuple_epoch_element(item, index):
            return "int64_t"
        cpp_type = self._infer_cpp_type_for_security_elem(item["expr_node"].elements[index])
        if cpp_type == "double" and self._request_part_kind(item, index) == PineType.BOOL:
            return "bool"
        return cpp_type

    def _request_part_reads_as_float(
        self, item: dict, index: int, cpp_type: str | None,
    ) -> bool:
        """Whether the chart reads a part of a written request tuple, held as
        ``cpp_type``, as a float: any whole number but a time or a color. An
        object takes its parts as they are held."""
        notes = item["expr_node"].annotations or {}
        return (cpp_type in NA_PRESERVING_INT_TYPES
                and index not in notes.get(OBJECT_PARTS_ANNOTATION, ())
                and not self._security_tuple_epoch_element(item, index)
                and self._type_spec_from_expr(item["expr_node"].elements[index])
                != TypeSpec.primitive("color"))

    def _tuple_held_as(self, value_cpp: str, types: list[str | None]) -> str:
        """``value_cpp``, a tuple, with the number at each marked position as
        a value of that C++ type, a double, a whole one or a bool: a missing
        one is na there, and false as a bool."""
        if not any(types):
            return value_cpp

        def held(part: str, cpp_type: str | None) -> str:
            if cpp_type is None:
                return part
            if cpp_type == "bool":
                return pine_truth_cast(part)
            return (self._coerce_double_slot(part, None) if cpp_type == "double"
                    else na_preserving_int_cast(part, cpp_type))

        parts = ", ".join(
            held(f"std::get<{index}>(_pf_raw)", cpp_type)
            for index, cpp_type in enumerate(types))
        return (f"([&]() {{ auto _pf_raw = ({value_cpp}); "
                f"return std::make_tuple({parts}); }}())")

    def _request_parts_in_doubles(self, item: dict, value_cpp: str) -> str:
        """The parts that a request of a written tuple gives, as the chart
        reads them."""
        payload = item["expr_node"]
        if not isinstance(payload, TupleLiteral):
            return value_cpp
        return self._tuple_held_as(value_cpp, [
            "double" if self._request_part_reads_as_float(
                item, index, self._request_part_cpp_types.get((item["sec_id"], index)))
            else None
            for index in range(len(payload.elements))])

    def _requested_tuple_epoch_value(self, value, index: int, depth: int = 0) -> bool:
        """Whether a tuple position forwards such a number of a written request."""
        if isinstance(value, ExprStmt):
            value = value.expr
        elif isinstance(value, TupleAssign):
            value = value.value
        if depth > 32 or not isinstance(value, FuncCall):
            return False
        if self._resolve_callee(value.callee) == ("security", "request"):
            item = self._security_call_for_request(value)
            return item is not None and self._security_tuple_epoch_element(item, index)
        info = self._tuple_call_info(value)
        node = getattr(info, "node", None)
        if (node is None or not node.body
                or not getattr(info, "returns_tuple", False)):
            return False
        return self._requested_tuple_epoch_value(node.body[-1], index, depth + 1)

    def _infer_cpp_type_for_security_elem(self, node) -> str:
        """C++ type for one element of the ``request.security(..., expr, ...)`` payload.

        Resolve identifiers and calls through their full type specs. The
        scalar family alone cannot distinguish a float from an array of
        floats, even when the declaration has an exact element type.

        The trailing ``_infer_type`` call lets boolean-producing
        expressions (``close > open``, ``a and b``) and arithmetic
        expressions land on the right C++ scalar type when used as the
        ``request.security_lower_tf`` payload — without it the
        per-sub-bar accumulator vector would always default to
        ``std::vector<double>`` regardless of the source expression."""
        with self._ordinary_int_reads():
            spec = (self._type_spec_from_expr(node)
                    if isinstance(node, (FuncCall, Identifier)) else None)
            if spec is not None:
                cpp_type = self._type_spec_to_cpp(spec)
            else:
                cpp_type = self._infer_type(node)
                if (cpp_type not in ("bool", "int", "double", "std::string")
                        and not cpp_type.startswith("std::vector")):
                    # A choice can give a map, a matrix or a point, too.
                    chosen = self._type_spec_from_expr(node)
                    cpp_type = (self._type_spec_to_cpp(chosen) if requested_whole(chosen)
                                else "double")
        if cpp_type in NA_PRESERVING_INT_TYPES and self._may_hold_fraction(node):
            cpp_type = "double"
        return self._index_int_type(cpp_type, self._index_int_place(node))

    def _builtin_sizing_constant(self, node):
        """Resolve registered constants only through an unshadowed namespace."""
        if not (isinstance(node, MemberAccess)
                and isinstance(node.object, Identifier)):
            return None
        receiver = node.object
        name = receiver.name
        constant = sigs.get_sizing_constant(name, node.member)
        if constant is None:
            return None
        if (self.ctx.identifier_decl_bindings.get(id(receiver)) is not None
                or ValueBindings.declaration_of(receiver) is not None
                or name in self._current_func_param_types
                or name in self._current_func_locals
                or name in self._current_loop_vars
                or name in self._udt_defs
                or name in self._enum_defs):
            return None
        return constant

    def _builtin_constant(self, node) -> BuiltinConstant | None:
        """The constant a member read names: ``size.small``, ``strategy.oca.none``.

        A value, a type or an enum of the script hides the builtin constants of
        the same name.
        """
        if not isinstance(node, MemberAccess):
            return None
        receiver, member = node.object, node.member
        if isinstance(receiver, MemberAccess):
            receiver, member = receiver.object, f"{receiver.member}.{member}"
        if not isinstance(receiver, Identifier):
            return None
        group = ValueBindings.namespace_name(
            receiver, owner_spec=self._type_spec_from_expr(receiver))
        if group is None or group in self._udt_defs or group in self._enum_defs:
            return None
        return constant_value(group, member)

    def _text_type(self, node) -> str:
        """Pine bool provenance is consumed only by explicit text conversion."""
        if self._body_ops.boolean == "two_state":
            from .bool_text import BoolTextTypes
            query = getattr(self, "_bool_text_types", None)
            if query is None:
                query = self._bool_text_types = BoolTextTypes(
                    self.ctx, self._type_spec_from_hint_name,
                    getattr(self, "_budget", None),
                )
            if query.is_bool(
                node, getattr(self, "_active_func_name", None),
                getattr(self, "_active_call_site_idx", None),
            ):
                return "bool"
        return self._infer_type(node)

    def _contains_bool_text(self, node) -> bool:
        if node is None or self._body_ops.boolean == "nullable":
            return False
        self._text_type(node)
        return self._bool_text_types.contains_conversion(
            node, getattr(self, "_active_func_name", None),
            getattr(self, "_active_call_site_idx", None),
        )

    def _has_bool_text(self) -> bool:
        if self._body_ops.boolean == "nullable":
            return False
        cached = getattr(self, "_program_has_bool_text", None)
        if cached is None:
            cached = self._program_has_bool_text = self._contains_bool_text(self.ctx.ast)
        return cached

    def _bool_text_storage_type(self, node) -> str:
        """The emitted value's type at a text boundary, leaving storage alone."""
        if isinstance(node, Identifier):
            name = node.name
            series_param = self._current_func_series_param_types.get(name)
            if series_param is not None:
                return series_param
            param = self._current_func_param_types.get(name)
            if param is not None:
                return param
            if self._identifier_reads_series(node):
                return self._series_type_for(self._storage_name(node))
            local = self._current_func_local_types.get(name)
            if local is not None:
                return local
            if name not in self._current_func_locals:
                # Hoisted globals use the initializer's emitted type, which
                # can differ from the analyzer's compatibility PineType.
                slot = self._slot_scalar_cpp_type(self._storage_name(node))
                if slot is not None:
                    return slot
        return self._infer_type(node)

    def _bool_text_condition(self, node, value: str) -> str:
        """Read a legacy bool slot as a value, without changing that slot."""
        storage = self._bool_text_storage_type(node)
        if storage == "bool":
            return value
        if storage != "std::string":
            return self._coerce_bool_expr(value, node)
        return evaluate_args_once(
            [value], {0},
            lambda args: f"(!({args[0]}).empty() && ({args[0]})[0] != '\\0')",
            "_pf_text_bool_",
        )

    def _legacy_bool_string_value(self, node, value: str) -> str:
        """Carry a bool across a legacy string parameter or return boundary."""
        if (self._bool_text_storage_type(node) != "std::string"
                and self._has_bool_text() and self._text_type(node) == "bool"):
            return f"std::string(1, static_cast<char>({self._coerce_bool_expr(value, node)}))"
        return value

    def _infer_type(
        self,
        node,
        *,
        _ternary_types: dict[int, tuple[TypeSpec | None, bool]] | None = None,
    ) -> str:
        """Infer the C++ type for an expression node — workhorse used everywhere.

        Falls through a layered set of checks: operators first (a long chain
        asks for each of them many times), then literals, then
        identifiers (bar fields, known-constants, function params,
        symbol-table lookup), then function calls (built-in dispatch,
        UDT methods, TA sites, intrinsic signatures), then
        ternaries / if / switch expressions. Returns the string
        ``"double"`` as the safe fallback when no narrower type can be
        determined."""
        if isinstance(node, (BinOp, UnaryOp)):
            return operator_cpp_type(node, self._infer_type)
        if getattr(self, "_security_names", ()) and self._security_holds_text(node):
            # What follows knows the names of the chart alone.
            return "std::string"
        if (width := self._index_int_read_type(node)) is not None:
            return width
        plan = getattr(self, "_array_widths", None)
        if plan is not None and plan.element_type(plan.nodes.get(id(node), ())):
            spec = self._type_spec_from_expr(node)
            if spec is not None and spec.kind == "array":
                return self._type_spec_to_cpp(spec)
        if isinstance(node, Subscript) and history_annotation(node) is not None:
            # An array's or a matrix's history is a collection of its type
            # (collection_history.py): a loop's local bound to it is one.
            spec = self._type_spec_from_expr(node)
            if spec is not None:
                return self._type_spec_to_cpp(spec)
        if isinstance(node, Subscript) and isinstance(node.object, Identifier):
            name = node.object.name
            if name in getattr(self.ctx, "requested_string_history_globals", {}):
                if requested_string_global(self.ctx, node.object):
                    return "std::string"
                if name in self.ctx.series_bar_fields:
                    # The price and the script series can both have [] reads
                    # when the script uses the price before its declaration.
                    return "double"
            local = self._builtin_local_symbol(node.object)
            if local is not None:
                return self._type_for_decl(local._pf_decl_node)
            given = getattr(self, "_current_func_series_param_types", {}).get(name)
            if given not in (None, "double", "int", "int64_t", "bool"):
                # The past of a text or an object that the function is given.
                return given
            if name in self.ctx.series_vars:
                return self._series_type_for(self._storage_name(node.object))
            if name in self.ctx.series_bar_fields:
                return "double"
        if (isinstance(node, Subscript)
                and isinstance(node.object, (FuncCall, Ternary, MemberAccess))):
            # The history of an expression whose value is an object or a
            # drawing is a reference of its type (``_history_value_cpp_type``).
            reference = self._reference_cpp_type(node.object)
            if reference is not None:
                return reference
        if isinstance(node, Subscript) and isinstance(node.object, FuncCall):
            # A callable-result history read keeps the callable's scalar
            # family. Collection subscripts follow separate element-type paths.
            return self._infer_type(node.object)
        if (is_builtin_history(node) and self._builtin_history_type(
                builtin_variable(node.object)) == "std::string"
                or isinstance(node, Subscript)
                and isinstance(node.object, (BinOp, Ternary))
                and self._infer_type(node.object) == "std::string"):
            # The history of a text is a text.
            return "std::string"
        literal = scalar_literal_cpp_type(node)
        if literal is not None:
            return literal
        if isinstance(node, Identifier):
            if node.name in self._length_constants:
                return self._length_constants[node.name]
            lexical_tuple_type = self._lexical_tuple_cpp_type(node)
            if lexical_tuple_type is not None:
                return lexical_tuple_type
            if requested_string_global(self.ctx, node):
                return "std::string"
            local = self._builtin_local_symbol(node)
            if local is not None:
                return self._type_for_decl(local._pf_decl_node)
            binding = self.ctx.identifier_decl_bindings.get(id(node))
            if self._is_callable_var_string(node, binding):
                return "std::string"
            if (binding is not None
                    and binding[0] in self.ctx.primitive_block_shadow_types):
                declaration = self.ctx.identifier_binding_nodes.get(id(node))
                if isinstance(declaration, VarDecl):
                    return self._type_for_decl(declaration)
            tuple_binding = (node.annotations or {}).get("tuple_builtin_binding")
            tuple_type = (
                getattr(self, "_tuple_binding_cpp_types_by_name", {}).get(node.name)
                if tuple_binding else None
            )
            if tuple_type is not None:
                return tuple_type
            if self._reads_builtin_variable(node):
                if node.name in ("time", "time_close", "timenow"):
                    return "int64_t"
                return "double"
            if node.name in BAR_FIELDS:
                return "double"
            name = self._storage_name(node)
            if getattr(self, "_security_names", ()):
                # A request writes the lines of a function outside of it.
                own = self._own_cpp_type(node, self._variable_symbol(name))
                if own is not None:
                    return own
            if (name in self._known_declarations
                    and not self._known_var_is_lexically_shadowed(name)):
                known_type = known_scalar_cpp_type(self._known_vars[name])
                if known_type is not None:
                    return known_type
            if name in getattr(
                self, "_current_func_series_param_types", {}
            ):
                return self._current_func_series_param_types[name]
            if name in self._current_func_param_types:
                return self._current_func_param_types[name]
            if name in getattr(self, "_current_func_local_types", {}):
                return self._current_func_local_types[name]
            if name in getattr(self, "_current_loop_vars", set()):
                if name in self._current_counted_loop_vars:
                    # Scalar aliases of a counted binder keep their established
                    # double storage; the operand proof knows the binder is int.
                    return "double"
                spec = getattr(self, "_current_loop_var_specs", {}).get(name)
                if spec is not None:
                    return self._type_spec_to_cpp(spec)
                return "double"
            sym = self._variable_symbol(name)
            if sym is None and name != node.name:
                # The second of two blocks keeps its ``var`` in a member that no scope
                # knows by name. The member has the type of its declaration.
                held = self._slot_scalar_cpp_type(name)
                if held is not None:
                    return held
            if (sym is not None and sym.pine_type == PineType.INT
                    and (name not in getattr(self, "_current_func_locals", ())
                         or self.ctx.identifier_binding_scopes.get(id(node)) == "global")):
                if self._numeric_na_member(name):
                    return "int64_t"
                if sym.scope == "global" and self._numeric_na_global(name):
                    if binding is not None and self._decl_binding_is_series(*binding):
                        return "int64_t"
                    # A direct alias is declared from the source slot, not
                    # from the nullable selection that originally fed it.
                    value = self.ctx.global_expr_map.get(name)
                    if isinstance(value, (Identifier, Subscript)):
                        return self._infer_type(value)
                    return "double"
            if sym is not None and getattr(sym, "type_spec", None) is not None:
                return self._type_spec_to_cpp(sym.type_spec)
            if sym is not None and sym.pine_type != PineType.UNKNOWN:
                return PINE_TYPE_TO_CPP.get(sym.pine_type, "double")
            return "double"
        if isinstance(node, FuncCall):
            func_name, namespace = self._resolve_callee(node.callee)
            if (func_name not in getattr(self, "_func_info_map", {})
                    and (cast_kind := na_reference_cast_kind(node))):
                return self._type_spec_to_cpp(TypeSpec.udt(cast_kind))
            if namespace == "polyline" and func_name == "new":
                return DRAWING_TYPE_TO_CPP["polyline"]
            if namespace == "color":
                return "int64_t" if func_name in {"new", "rgb", "from_gradient"} else "int"
            if func_name == "color" and self._is_color_value(node):
                # In a double a missing color would be a number.
                return "int64_t"
            if (namespace == "request" and func_name == "security"
                    and (held := self._security_call_cpp_type(node)) != "double"):
                return held
            # A reading of a trade has a record of its own, beside the flat
            # namespace tables. A whole number of a trade that doesn't exist
            # is the integer na, and only an integer type is checked for it:
            # the double fallback would keep it as a finite number.
            record = sigs.TRADE_ACCESSOR_FUNCTIONS.get(member_path(node.callee))
            if record is not None:
                if self._expr_is_int64_builtin(node):
                    return "int64_t"
                return PINE_TYPE_TO_CPP[record.primary.return_type]
            # Drawing scalar getter return type (get_text -> std::string,
            # get_x* -> int64_t, get_y*/get_price/get_top/get_bottom -> double).
            if getattr(self, "_uses_drawing", False):
                _dret = self._drawing_call_return_cpp(node)
                if _dret is not None:
                    return _dret
            if func_name in ("time", "time_close", "timestamp") and namespace is None:
                return "int64_t"
            if func_name == "fixnan" and namespace is None:
                # Both branches return the carry slot. Inferring double here
                # would turn its initial integer na into a finite number.
                site = self._fixnan_site_map.get(id(node))
                if site is not None and site.pine_type == PineType.INT:
                    return self._fixnan_site_cpp_type(site)
            if self._is_int_valued_math_call(node):
                # ``math.floor(x)`` and its kin are 64-bit ints in Pine: the
                # slot that stores one is ``int64_t``, narrowed from the
                # ``double`` the lowering computes with the range-checked cast.
                return intrinsic_cpp_types(namespace, func_name, len(node.args))[0]
            if func_name == "int" and namespace is None and node.args:
                # The slots it feeds have the width of the cast (visit_call)
                # and never narrow it again.
                return self._int_cast_cpp_type(node)
            if func_name == "na":
                return "bool"
            if namespace is None and func_name == "input":
                return self._generic_input_cpp_type(node)
            if namespace == "input":
                if func_name in ("string", "timeframe", "session", "symbol", "text_area"):
                    return "std::string"
                if func_name == "bool":
                    return "bool"
                if func_name == "int":
                    return self._GETTER_CPP_TYPE[
                        self._input_getter_for_call(node, func_name, namespace)]
                # ``input.time`` returns an epoch-MS timestamp and ``input.color``
                # a packed ARGB int — both use the ``get_input_int64`` getter
                # (input.py), so their storage must be ``int64_t`` or the value
                # truncates under int32 (e.g. a date-window bound flips sign and
                # the guard is permanently false).
                if func_name in ("color", "time"):
                    return "int64_t"
                return "double"
            if namespace == "str":
                if func_name == "split":
                    return "std::vector<std::string>"
                if func_name in ("contains", "startswith", "endswith"):
                    return "bool"
                if func_name == "tonumber":
                    return "double"
                if func_name in ("length", "pos"):
                    return "int"
                return "std::string"
            if namespace == "ta" and func_name == "pivot_point_levels":
                return "std::vector<double>"
            if isinstance(node.callee, MemberAccess):
                member_name = func_name or node.callee.member
                # Keep expression storage aligned with call emission. The
                # call visitor resolves scalar receivers through its fallback
                # when a global binding's UDT tombstone hides its primitive.
                _recv_spec, fi_u = self._typed_user_method_info(
                    node.callee.object,
                    member_name,
                )
                if fi_u is not None:
                    call_site_idx = self._callable_target_callsite_idx(
                        fi_u, node
                    )
                    if self._func_int_return_uses_wide_history(
                        fi_u, call_site_idx=call_site_idx
                    ):
                        return "int64_t"
                    return_spec = self._own_result_spec(fi_u, node) or getattr(
                        fi_u, "return_type_spec", None)
                    if return_spec is not None:
                        return self._type_spec_to_cpp(return_spec)
                    return PINE_TYPE_TO_CPP.get(
                        self._callsite_callable_return_pine_type(
                            fi_u, call_site_idx
                        ),
                        "double",
                    )
            if namespace is None and func_name in self._func_info_map:
                fi_u = self._func_info_map[func_name]
                call_site_idx = self._callable_target_callsite_idx(fi_u, node)
                if self._func_int_return_uses_wide_history(
                    fi_u, call_site_idx=call_site_idx
                ):
                    return "int64_t"
            spec = self._type_spec_from_expr(node)
            if spec is not None:
                return self._type_spec_to_cpp(spec)
            if namespace in self._udt_defs and func_name == "new":
                return self._udt_handle_cpp_type(namespace)
            if namespace is None and func_name in self._func_info_map:
                fi_u = self._func_info_map[func_name]
                return PINE_TYPE_TO_CPP.get(
                    self._callsite_callable_return_pine_type(
                        fi_u,
                        self._callable_target_callsite_idx(fi_u, node),
                    ),
                    "double",
                )
            site = self._get_ta_site(node)
            if site is not None:
                ta_name = self._ta_name_from_site(site)
                return "bool" if ta_name in TA_RETURNS_BOOL else "double"
            if func_name and sigs.is_intrinsic_function(namespace, func_name):
                ret = sigs.get_return_type(namespace, func_name, len(node.args))
                return PINE_TYPE_TO_CPP.get(ret, "double")
        if isinstance(node, MemberAccess):
            owner = self._type_spec_from_expr(node.object)
            ename = ValueBindings.namespace_name(node.object, owner_spec=owner)
            if ename is None and owner is not None and owner.kind == "udt":
                spec = self._type_spec_from_expr(node)
                if spec is not None:
                    return self._type_spec_to_cpp(spec)
            constant = self._builtin_constant(node)
            if constant is not None and isinstance(constant.value, str):
                return "std::string"
            if ename == "color":
                return "int64_t"
            if ename in self._enum_defs and node.member in self._enum_defs[ename]:
                return "int"
            # These settings and display masks have integer storage.
            if ename in ("backadjustment", "settlement_as_close", "display"):
                return "int"
            if ename == "strategy" and node.member in ("account_currency", "position_entry_name"):
                return "std::string"
            if ename == "timeframe":
                if node.member in ("period", "main_period"):
                    return "std::string"
                if node.member == "multiplier":
                    return "int"
                return "bool"
            # Chart predicates are emitted as C++ bool literals.
            if ename == "chart" and node.member in (
                    "is_standard", "is_heikinashi", "is_kagi", "is_linebreak",
                    "is_pnf", "is_range", "is_renko"):
                return "bool"
            # A fact of the symbol has its Pine type; a time is 64 bits wide.
            if ename == "syminfo":
                if self._expr_is_int64_builtin(node):
                    return "int64_t"
                from .. import signatures as _pf_sigs
                sym_key = f"syminfo.{node.member}"
                if sym_key in _pf_sigs.SYMINFO_VARIABLES:
                    return PINE_TYPE_TO_CPP.get(_pf_sigs.SYMINFO_VARIABLES[sym_key], "double")
            if ename is not None:
                spec = self._type_spec_from_expr(node)
                if spec is not None:
                    return self._type_spec_to_cpp(spec)
        if isinstance(node, Ternary):
            query = self._ternary_query
            if query is not None and not query.covers(node, self):
                query = None
            if query is not None and id(node) in query.types:
                return query.types[id(node)]
            if _ternary_types is None:
                _ternary_types = self._ternary_type_specs(node)
            # Recursive arm queries share only this selection's lexical context.
            ternary_spec, nullable = _ternary_types[id(node)]
            if (ternary_spec is not None
                    and (nullable
                         or (ternary_spec.kind == "udt"
                             and ternary_spec.name in DRAWING_TYPE_TO_CPP))):
                cpp_type = self._selection_result_cpp_type(node, ternary_spec)
                if cpp_type == "int" and "int64_t" in (
                    self._infer_type(
                        node.true_val, _ternary_types=_ternary_types,
                    ),
                    self._infer_type(
                        node.false_val, _ternary_types=_ternary_types,
                    ),
                ):
                    cpp_type = "int64_t"
            else:
                tt = self._infer_type(
                    node.true_val, _ternary_types=_ternary_types,
                )
                ft = self._infer_type(
                    node.false_val, _ternary_types=_ternary_types,
                )
                cpp_type = ternary_cpp_type(tt, ft)
            if query is not None:
                query.types[id(node)] = cpp_type
            return cpp_type
        # Block-as-expression cases: read the type of the last statement of
        # the first branch / case; matches Pine semantics for ``x = if...``.
        if isinstance(node, IfStmt):
            block_spec = self._type_spec_from_expr(node)
            if (block_spec is not None
                    and (self._selection_contains_na(node)
                         or (block_spec.kind == "udt"
                             and block_spec.name in DRAWING_TYPE_TO_CPP))):
                cpp_type = self._selection_result_cpp_type(node, block_spec)
                if cpp_type == "int" and any(
                    self._infer_type(self._selection_terminal_expr(body)) == "int64_t"
                    for body in (node.body, node.else_body) if body
                ):
                    return "int64_t"
                return cpp_type
            return self._selection_slot_type(node, node.body)
        if isinstance(node, SwitchStmt):
            if self._selection_contains_na(node):
                block_spec = self._type_spec_from_expr(node)
                if block_spec is not None:
                    cpp_type = self._selection_result_cpp_type(node, block_spec)
                    if cpp_type == "int" and any(
                        self._infer_type(self._selection_terminal_expr(body)) == "int64_t"
                        for body in [*(body for _, body in node.cases),
                                     node.default_body] if body
                    ):
                        return "int64_t"
                    return cpp_type
            return self._selection_slot_type(node, node.cases[0][1] if node.cases else None)
        return "double"

    def _selection_slot_type(self, node: IfStmt | SwitchStmt, first_body) -> str:
        """The type of an if/switch as a value: the common type of its arms.

        A whole number beside a decimal makes a double, as in ``?:``, and so
        does one beside a bare na or a loop that can end without a value.
        """
        cpp_type = self._first_arm_cpp_type(first_body)
        # A value can lead back here through the name this selection sets.
        active = self.__dict__.setdefault("_selection_slot_queries", set())
        if cpp_type not in NA_PRESERVING_INT_TYPES or id(node) in active:
            return cpp_type
        active.add(id(node))
        try:
            (first, _kind), *others = self._selection_leaf_arms(node)
            missing = False
            for arm, kind in others:
                loop = isinstance(arm, (ForStmt, ForInStmt, WhileStmt))
                if loop and kind == PineType.FLOAT:
                    return "double"
                if loop or self._selection_node_is_na(arm):
                    missing = True
                    continue
                held = self._infer_type(arm)
                double = held == "double" and self._emitted_value_is_double(arm)
                # A name of the arm's own block has no slot yet and reads as a
                # double here. Beside a color it is a color, no decimal.
                if ((kind == PineType.FLOAT or (double and kind == PineType.UNKNOWN))
                        and not self._is_color_value(first)):
                    return "double"
                if held == "int64_t":
                    cpp_type = held
            return "double" if missing and not self._is_color_value(first) else cpp_type
        finally:
            active.remove(id(node))

    @classmethod
    def _selection_leaf_arms(
        cls, node: IfStmt | SwitchStmt,
    ) -> list[tuple[ASTNode, PineType]]:
        """The values an if/switch can leave, in the order of its arms, each
        with the type the analyzer proved for it, else UNKNOWN."""
        leaves = []
        pending = [(node, PineType.UNKNOWN)]
        while pending:
            arm, kind = pending.pop()
            if isinstance(arm, IfStmt):
                bodies = [arm.body, arm.else_body]
            elif isinstance(arm, SwitchStmt):
                bodies = [*(body for _case, body in arm.cases), arm.default_body]
            else:
                # A declaration or an assignment leaves the value it stores.
                leaves.append((
                    arm.value if isinstance(arm, (VarDecl, Assignment)) else arm, kind))
                continue
            values = [cls._selection_terminal_expr(body) for body in bodies if body]
            kinds = (arm.annotations or {}).get("pf_arm_types", ())
            if len(kinds) != len(values):
                kinds = [PineType.UNKNOWN] * len(values)
            pending.extend(reversed(list(zip(values, kinds))))
        return leaves

    @classmethod
    def _chosen_values(cls, node: ASTNode):
        """The values but ``na`` that a ``?:``, an ``if`` or a ``switch`` can
        give, in their order."""
        pending = [node]
        while pending:
            current = pending.pop()
            if isinstance(current, Ternary):
                pending.extend((current.false_val, current.true_val))
            elif isinstance(current, (IfStmt, SwitchStmt)):
                pending.extend(
                    arm for arm, _kind in reversed(cls._selection_leaf_arms(current)))
            elif not cls._selection_node_is_na(current):
                yield current

    def _arm_of_another_type(self, node) -> tuple[ASTNode, str, str] | None:
        """The first arm of an if/switch whose value no variable can hold beside
        that of the arms before it, with their type and its own: a list, a map,
        a matrix or an object beside a number, a text or a bool, or beside one
        of the other three. An arm whose type nothing proves is left alone."""
        before = None
        for arm, kind in self._selection_leaf_arms(node):
            spec = self._handle_spec(
                self._declared_type_spec(arm) if isinstance(arm, Identifier)
                else self._type_spec_from_expr(arm))
            if (kind.value in SCALAR_TYPE_NAMES) == (spec is not None):
                continue  # Neither of the two tells its type, or they differ.
            family, name = ((spec.kind, public_type_name(spec)) if spec is not None
                            else ("scalar", kind.value))
            if before is None:
                before = family, name
            elif before[0] != family:
                return arm, before[1], name
        return None

    def _first_arm_cpp_type(self, body: list[ASTNode] | None) -> str:
        """The type of the value the first arm of an if/switch leaves."""
        last = body[-1] if body else None
        if isinstance(last, (IfStmt, SwitchStmt)):
            return self._infer_type(last)
        if isinstance(last, (ForStmt, ForInStmt, WhileStmt)):
            # A number shares a double with the na of a loop that never runs.
            held = self._first_arm_cpp_type(last.body)
            return held if held == "std::string" else "double"
        if isinstance(last, (ExprStmt, VarDecl, Assignment)):
            held = self._tail_value_cpp_type(last)
            if isinstance(last, ExprStmt) and held != "std::string":
                return self._infer_type(last.expr)
            return held or "double"
        return "double"

    def _tuple_element_has_float_arithmetic(self, expr) -> bool:
        """Whether division forces a tuple element's numeric result to float.

        Unlike ``_infer_type``'s double fallback for integer arithmetic, a
        division and its numeric consumers require floating storage. Follow
        value operands only: casts, calls and boolean results have their own
        type boundaries, and a selection's condition does not type its value.
        """
        pending = [expr]
        while pending:
            node = pending.pop()
            if isinstance(node, BinOp):
                if node.op == "/":
                    return True
                if node.op in ("+", "-", "*", "%"):
                    pending.extend((node.left, node.right))
            elif isinstance(node, UnaryOp) and node.op in ("+", "-"):
                pending.append(node.operand)
            elif isinstance(node, Ternary):
                pending.extend((node.true_val, node.false_val))
            elif isinstance(node, Subscript):
                pending.append(node.object)
        return False

    def _tuple_literal_element_cpp_type(
        self, literal: TupleLiteral, index: int,
        local_types: dict[tuple[int, str], str], owner_info,
    ) -> str:
        """An analyzed tuple element, preserving local and variant storage."""
        expr = literal.elements[index]
        array_id = self._array_history_value_expr_cpp_type(expr)
        if array_id is not None:
            return array_id
        binding = self._assignment_binding(expr) if isinstance(expr, Identifier) else None
        if binding in local_types:
            cpp_type = local_types[binding]
        else:
            with self._ordinary_int_reads():
                cpp_type = self._infer_type(expr)
            element_types = (literal.annotations or {}).get(
                "pf_tuple_element_types", ()
            )
            owner = getattr(owner_info, "node", None)
            hints = (getattr(owner, "annotations", None) or {}).get(
                "param_type_hints", ()
            )
            untyped = {
                name for position, name in enumerate(getattr(owner, "params", ()))
                if position >= len(hints) or not hints[position]
            }
            variant_read = any(
                isinstance(child, Identifier) and child.name in untyped
                for child in self._walk_ast(expr)
            )
            # The analyzer names a kind for numbers, bools, texts and colors
            # alone: a list of drawings or a drawing is a float to it. What
            # C++ holds as something else than one of these has its type.
            if (cpp_type in (*NA_SCALAR_CPP, "bool", "std::string")
                    and not variant_read and index < len(element_types)
                    and element_types[index] in (
                        PineType.INT, PineType.FLOAT, PineType.BOOL,
                        PineType.STRING, PineType.COLOR,
                    )):
                annotated_type = PINE_TYPE_TO_CPP[element_types[index]]
                # Pine's scalar family carries no integer width, and some
                # integer-returning builtins still have a coarse FLOAT family
                # in analysis. Do not replace an established wide integer
                # representation with either int or double at the tuple
                # boundary. A coarse INT family also cannot narrow a
                # floating arithmetic result, nor that of a call which keeps
                # the fraction of an int; integer-only arithmetic keeps
                # its analyzed family despite _infer_type's double fallback.
                # Bool/string/color metadata still refines its respective
                # family.
                preserve_float = (
                    cpp_type == "double" and annotated_type == "int"
                    and (self._tuple_element_has_float_arithmetic(expr)
                         or self._may_hold_fraction(expr))
                )
                if (not preserve_float
                        and (cpp_type != "int64_t"
                             or annotated_type not in ("int", "double"))):
                    cpp_type = annotated_type
            made = (self.ctx.identifier_binding_nodes.get(id(expr))
                    if isinstance(expr, Identifier) else None)
            if isinstance(made, VarDecl) and not getattr(self, "_security_names", ()):
                cpp_type = self._made_collection_type(
                    expr, self._local_collection_spec(made)
                    if id(made) in self._callable_collection_bindings
                    else self._declared_type_spec(expr)) or cpp_type
        # A tuple holds the value itself, as the result of a function does:
        # a reference would outlive a list that is made for the call.
        return self._index_int_type(
            self._widen_int_slot(cpp_type.removesuffix("&"), expr, owner_info),
            self._index_int_place(expr))

    def _infer_tuple_types(self, func_node: FuncDef, count: int) -> list[str]:
        """Infer the C++ type of each element returned by a tuple-returning function.

        Builds a lightweight type map of the function's declarations
        (including ones nested inside if/for/switch blocks) so identifiers
        referenced inside the final ``[a, b, c]`` literal resolve precisely:
        a block can declare another variable of the same name.
        An explicit type hint wins (``string tag = na`` -> ``std::string``,
        not the ``double`` implied by ``na``); otherwise the initializer
        expression is inferred. Falls back to ``_infer_type`` when no local
        declaration matches."""
        if not func_node.body:
            return ["double"] * count

        owner_info = next(
            (info for info in self._func_info_map.values()
             if getattr(info, "node", None) is func_node), None)
        local_types: dict[tuple[int, str], str] = {}
        for stmt in self._walk_ast(func_node):
            if isinstance(stmt, VarDecl) and stmt.value is not None and stmt.name:
                declared = (id(stmt), stmt.name)
                if (stmt.annotations or {}).get(FLOAT_REASSIGNMENT):
                    local_types[declared] = "double"
                    continue
                captured = self._callable_collection_bindings.get(id(stmt))
                if (captured is not None
                        and captured.kind in {"array", "map", "matrix"}):
                    local_types[declared] = self._type_spec_to_cpp(captured)
                    continue
                if stmt.type_hint:
                    spec = self._type_spec_from_hint_name(stmt.type_hint)
                    if spec is not None:
                        local_types[declared] = self._type_spec_to_cpp(spec)
                        continue
                with self._ordinary_int_reads():
                    local_types[declared] = self._infer_type(stmt.value)
            elif (isinstance(stmt, TupleAssign)
                    and isinstance(stmt.value, (IfStmt, SwitchStmt))):
                with self._ordinary_int_reads():
                    selected = self._infer_selection_tuple_types(
                        stmt.value, len(stmt.names), local_types, owner_info
                    )
                for name, cpp_t in zip(stmt.names, selected):
                    if name != "_":
                        local_types[(id(stmt), name)] = cpp_t

        return self._tuple_value_types(
            func_node.body[-1], count, local_types, owner_info)

    def _tuple_value_types(
        self, value, count: int, local_types: dict[tuple[int, str], str] | None = None,
        owner_info=None,
    ) -> list[str]:
        """The C++ types of the members of a value made of several values.

        The one answer for every place such a value comes from (the
        analyzer's ``_tuple_shape``): written as ``[a, b]``, chosen by an
        ``if`` or a ``switch``, given by a call, or left by the tuple
        declaration or the loop that ends a body. The names of a declaration
        hold what its value gives.
        """
        value = self._value_left_by(value)
        if isinstance(value, TupleAssign):
            value = value.value
        if isinstance(value, TupleLiteral) and len(value.elements) == count:
            return [
                self._tuple_literal_element_cpp_type(
                    value, index, local_types or {}, owner_info
                )
                for index in range(count)
            ]
        if isinstance(value, (IfStmt, SwitchStmt)):
            return self._infer_selection_tuple_types(
                value, count, local_types, owner_info
            )
        if isinstance(value, FuncCall):
            return self._called_tuple_types(value, count)
        return ["double"] * count

    @staticmethod
    def _value_left_by(stmt):
        """The node whose value a statement leaves: an expression's own, and
        for a loop that of the last line of its body."""
        while isinstance(stmt, (ForStmt, ForInStmt, WhileStmt)) and stmt.body:
            stmt = stmt.body[-1]
        return stmt.expr if isinstance(stmt, ExprStmt) else stmt

    def _tuple_value_size(self, value) -> int:
        """How many values a statement or an expression leaves; 0 for one,
        and for an ``if`` or a ``switch``, whose arms say it."""
        value = self._value_left_by(value)
        if isinstance(value, TupleLiteral):
            return len(value.elements)
        if isinstance(value, TupleAssign):
            return 0 if "_" in value.names else len(value.names)
        if not isinstance(value, FuncCall):
            return 0
        parts = (value.annotations or {}).get("lower_tf_tuple_element_types", ())
        if parts:
            return len(parts)
        site = self._get_ta_site(value)
        if site is not None:
            return len(self._tuple_record_fields(value) or ())
        if self._resolve_callee(value.callee) == ("security", "request"):
            item = self._security_call_for_request(value)
            return item["tuple_size"] if item is not None and item["returns_tuple"] else 0
        info = self._tuple_call_info(value)
        return info.tuple_element_count if info is not None and info.returns_tuple else 0

    def _tuple_record_site(self, value):
        """The ``ta.*`` call whose result record ``value`` is, else None.

        Such a call gives a record with named fields, and so do a request of
        it and a function or a method that ends in one of these. Every other
        value made of several values is a ``std::tuple``.
        """
        if isinstance(value, ExprStmt):
            value = value.expr
        if not isinstance(value, FuncCall):
            return None
        site = self._get_ta_site(value)
        if site is None and self._resolve_callee(value.callee) == ("security", "request"):
            item = self._security_call_for_request(value)
            site = self._get_ta_site(item["expr_node"]) if item is not None else None
        if site is not None:
            return site if site.returns_tuple else None
        info = self._tuple_call_info(value)
        if info is None or info.node is None or not info.returns_tuple:
            return None
        return self._tuple_record_site(info.node.body[-1])

    def _tuple_record_fields(self, value) -> list[str] | None:
        """The names of the fields of such a record; None for a ``std::tuple``."""
        site = self._tuple_record_site(value)
        return None if site is None else TA_TUPLE_FIELDS[self._ta_name_from_site(site)]

    def _called_tuple_types(self, call: FuncCall, count: int) -> list[str]:
        """The C++ types of the members of what a call gives, as they lie
        there: a function's or a method's in the copy that this call runs."""
        lower_types = (call.annotations or {}).get("lower_tf_tuple_element_types", ())
        if lower_types:
            return [
                f"std::vector<{ctype}>"
                for ctype in self._lower_tf_tuple_cpp_types(lower_types)
            ]
        if self._resolve_callee(call.callee) == ("security", "request"):
            # As the value read gives it (``_request_parts_in_doubles`` or
            # ``_req_sec_N``).
            item = self._security_call_for_request(call)
            if item is None or not item.get("returns_tuple"):
                return ["double"] * count
            payload = item["expr_node"]
            if isinstance(payload, TupleLiteral):
                parts = []
                for index in range(len(payload.elements)):
                    # Read the same fields as _request_parts_in_doubles. Only
                    # during layout do we still have to infer their types.
                    held = self._request_part_cpp_types.get((item["sec_id"], index))
                    if held is None:
                        held = self._request_part_cpp_type(item, index)
                    parts.append("double" if self._request_part_reads_as_float(
                        item, index, held) else held)
                return parts
            return self._security_tuple_element_cpp_types(
                count, item.get("tuple_element_types", ()))
        fi = self._tuple_call_info(call)
        if (fi is None or fi.node is None
                or not getattr(fi, "returns_tuple", False)):
            return ["double"] * count
        dispatch = self._instance_dispatch.get((self._current_instance_name, id(call)))
        call_site = self._callable_target_callsite_idx(fi, call)
        # Two arms that call one function ask for it once, so a chain of such
        # functions is not walked again for each of its paths.
        answers = self._called_tuple_answers
        outermost = answers is None
        if outermost:
            answers = self._called_tuple_answers = {}
        key = (fi.name, dispatch, call_site)
        try:
            if key not in answers:
                with self._callee_type_scope(fi, call, dispatch, call_site):
                    answers[key] = self._infer_tuple_types(fi.node, count)
            return answers[key]
        finally:
            if outermost:
                self._called_tuple_answers = None

    def _types_in_copy(self, fi, call_site, given) -> dict[str, object]:
        """The attributes that hold the types of the parameters, and of the
        lists made of them, while the copy ``call_site`` of ``fi`` is written
        (``given``: as in ``_copy_param_specs``)."""
        declared = self.ctx.func_declared_param_type_specs.get(fi.name, ())
        variant = self.ctx.func_callsite_param_types.get((fi.name, call_site), ())
        param_types = {}
        param_specs = {}
        series_types = {}
        series_params = self.ctx.func_series_vars.get(fi.name, set())
        for index, name in enumerate(fi.node.params):
            spec = self._call_param_spec(fi, index, call_site, given)
            if name in series_params:
                cpp_type = self._series_param_element_cpp_type(
                    fi, index, call_site, given
                )
                series_types[name] = cpp_type
            elif ((index >= len(declared) or declared[index] is None)
                  and index < len(variant)
                  and variant[index] in (
                      PineType.INT, PineType.FLOAT, PineType.BOOL,
                      PineType.STRING, PineType.COLOR,
                  )):
                cpp_type = {
                    PineType.INT: "int64_t", PineType.FLOAT: "double",
                    PineType.BOOL: "bool", PineType.STRING: "std::string",
                    PineType.COLOR: "int64_t",
                }[variant[index]]
            elif spec is not None:
                cpp_type = self._type_spec_to_cpp(
                    self._array_param_spec(fi, index, spec)
                )
                cpp_type = self._wide_declared_int_param(fi, index, cpp_type)
            else:
                cpp_type = PINE_TYPE_TO_CPP.get(
                    fi.param_types[index]
                    if index < len(fi.param_types) else PineType.UNKNOWN,
                    "double",
                )
                cpp_type = self._wide_declared_int_param(fi, index, cpp_type)
            param_types[name] = cpp_type
            if spec is not None:
                param_specs[name] = spec
        inside = {
            "_current_func_param_types": param_types,
            "_current_func_param_specs": param_specs,
            "_param_specs_owner": fi.name,
            "_current_func_series_param_types": series_types,
            "_current_func_local_types": {},
            "_active_func_name": fi.name,
        }
        if own_arrays := self.ctx.func_callsite_array_specs.get((fi.name, call_site)):
            inside["_callable_collection_bindings"] = {
                **self._callable_collection_bindings, **own_arrays}
        return inside

    @contextlib.contextmanager
    def _callee_type_scope(self, fi, call: FuncCall, dispatch, call_site):
        """Ask for types inside ``fi`` where it is called.

        Member layout queries run outside the callee's emission scope. Use
        the same declared/call-site parameter families as its emitted
        variant, then restore the caller's lexical context.
        """
        inside = self._types_in_copy(fi, call_site, self._copy_param_specs(dispatch))
        # The arrays that its lines make have the types of this copy, too.
        own_arrays = self.ctx.func_callsite_array_specs.get((fi.name, call_site))
        if own_arrays:
            inside["_callable_collection_bindings"] = {
                **self._callable_collection_bindings, **own_arrays}
        with self._called_int_widths(fi, call):
            # The calls inside find their own copies as this copy does.
            inside["_current_instance_name"] = (
                dispatch if dispatch is not None or call_site is None
                else self._func_variant_name(fi.name, call_site))
            inside["_active_call_site_idx"] = call_site if dispatch is None else None
            saved = {attr: getattr(self, attr, None) for attr in inside}
            try:
                for attr, value in inside.items():
                    setattr(self, attr, value)
                yield
            finally:
                for attr, value in saved.items():
                    setattr(self, attr, value)

    def _infer_selection_tuple_types(
        self, node, count: int, local_types: dict[tuple[int, str], str] | None = None,
        owner_info=None,
    ) -> list[str]:
        """C++ element types of a tuple-valued if/switch.

        Each arm ends in a value of ``count`` values or in a nested selection
        (the analyzer's ``_chosen_tuple_shape``). Arms agreeing on a position
        keep that type; integer arms retain their widest integer width, other
        numeric arms that differ widen to ``double``; any other disagreement
        keeps the first arm's type.
        """
        local_types = local_types or {}
        if owner_info is None:
            owner_info = self._func_info_map.get(
                getattr(self, "_active_func_name", None)
            )
        if isinstance(node, IfStmt):
            arms = [node.body] + ([node.else_body] if node.else_body else [])
        elif isinstance(node, SwitchStmt):
            arms = [body for _case, body in node.cases]
            if node.default_body:
                arms.append(node.default_body)
        else:
            return ["double"] * count
        per_arm: list[list[str]] = []
        for body in arms:
            if not body:
                continue
            value = self._value_left_by(body[-1])
            if (isinstance(value, (IfStmt, SwitchStmt))
                    or self._tuple_value_size(value) == count):
                per_arm.append(self._tuple_value_types(
                    value, count, local_types, owner_info))
        if not per_arm:
            return ["double"] * count
        result: list[str] = []
        for position in range(count):
            found = [types[position] for types in per_arm]
            if len(set(found)) == 1:
                result.append(found[0])
            elif set(found) <= {"int", "int64_t"}:
                result.append("int64_t")
            elif set(found) <= {"double", "int", "int64_t"}:
                result.append("double")
            else:
                result.append(found[0])
        return result

    def _tuple_default_expr(self, types: list[str]) -> str:
        """``std::tuple<...>`` of na elements: a tuple selection no arm of
        which runs yields na in every position."""
        values = [
            f"na<{cpp_t}>()"
            if cpp_t in ("double", "int", "int64_t", "bool", "std::string")
            else self._default_for_type(cpp_t)
            for cpp_t in types
        ]
        return f"std::tuple<{', '.join(types)}>({', '.join(values)})"
