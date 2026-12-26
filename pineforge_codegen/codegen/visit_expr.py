"""Expression-level visitors for the codegen.

``ExprVisitor`` holds the expression-level visitors. ``_visit_expr`` is
the central dispatcher that inspects the AST node kind and either emits
a literal directly (numbers, strings, booleans, ``na``, color literals)
or delegates to one of the kind-specific handlers:

* ``_visit_ident`` — identifier resolution (parameters, ``BAR_FIELDS`` /
  ``BAR_BUILTINS`` builtins, known constants, series-var current value
  reads, per-call-site var remapping).
* ``_visit_member_access`` — namespace member access for ``strategy`` /
  ``math`` / ``ta`` / ``timeframe`` / ``barstate`` / ``syminfo`` /
  ``display`` / ``color``, nested ``strategy.*.*`` (oca / direction /
  commission / closedtrades / opentrades), enum member access, and the
  fallback path for UDT-style member access on known variables.
* ``_visit_binop`` — binary operators (with the Pine ``and`` / ``or``
  -> ``&&`` / ``||`` rewrite and ``%`` -> ``std::fmod``).
* ``_visit_unaryop`` — unary ``not`` -> ``!`` plus pass-through of
  numeric unary operators.
* ``_visit_subscript`` — array/series ``[k]`` history access (function
  parameters, bar-field series, user series-vars, ``strategy.*[k]``
  history shadow series, generic fallback).

These visitors were extracted from ``base.py``'s ``CodeGen`` class as
step 9 of the codegen package refactor; behaviour is preserved
verbatim. The mixin owns no state of its own — it reads/writes only
attributes already established on the host class (``CodeGen``).

Mixin contract — host class must provide the following attributes
(all set by ``CodeGen.__init__`` or other mixins):

- ``self.ctx`` (``AnalyzerContext``): exact declaration bindings for
  authored reads and the symbol table for script-scope declarations.
- ``self._known_vars`` (``dict[str, bool|int|float|str]``): inlined
  literal constants; consulted by ``_visit_ident``.
- ``self._input_backed_vars`` (``set[str]``): names backed by
  ``input.*`` calls — these are NOT inlined even when in
  ``_known_vars`` because ``strategy_set_input()`` can override them
  at runtime.
- ``self._lexical_series_bindings`` (``dict[str, bool]``): storage of
  each visible declaration, including scalar entries that hide a series.
- ``self._global_member_vars`` (``set[str]``): non-``var`` global
  declarations emitted as class members.
- ``self._current_func_locals`` (``set[str]``): function-local names
  emitted in the current function body.
- ``self._current_func_param_types`` (``dict[str, ...]``): parameter
  name → type for the function currently being emitted; used by
  ``_visit_ident``, ``_visit_member_access`` and ``_visit_subscript``
  to treat parameters as plain locals (never series-member reads).
- ``self._current_func_series_params`` (``set[str]``): subset of the
  current function's parameters that are series-typed; treated as
  ``Series<T>`` so ``src`` becomes ``src[0]`` and ``src[k]`` stays
  ``src[k]``.
- ``self._current_loop_vars`` (``set[str]``): for-in iterator names;
  used by ``_visit_member_access`` to distinguish iterator member
  access from enum constants.
- ``self._active_var_remap`` (``dict[str, str]``): per-call-site
  rename map for cloned function-local var/series names; applied in
  ``_visit_ident`` / ``_visit_member_access`` / ``_visit_subscript``.
- ``self._enum_defs`` (``dict[str, dict[str, ...]]``): enum name →
  member map; ``_visit_member_access`` consults it before falling
  through to the generic ``Identifier.member`` path.
- ``self._strategy_series_vars`` (``dict[str, MemberAccess]``):
  ``strategy.<member>[k]`` buffer names and their scalar source reads.

Sibling-mixin methods consumed via ``self``:

- ``NamingHelper`` (``codegen/helpers.py``): ``_safe_name``.
- ``CodeGen.base``: ``_visit_func_call`` (still on the host class —
  the call-dispatch helpers and ``_visit_func_call`` itself are
  extracted in step 10 of the refactor).

The mixin avoids importing from ``base.py`` to stay free of cycles;
all tables it needs come from ``codegen/tables.py`` and all AST
classes from ``..ast_nodes``.
"""

from __future__ import annotations

import re

from . import constant_fold
from .constant_fold import NON_CONSTANT, fold_constant_expression
from .constant_values import constant_number
from .run_stops import (
    checked_history_offset, history_index_literal, history_offset_guard,
    missing_offset_as_zero, request_stop,
)
from .capacities import literal_history_offset

from .. import signatures as sigs
from ..diagnostic_codes import render_diagnostic
from ..analyzer.value_bindings import ValueBindings
from ..collection_history import history_annotation
from ..dialects import PeriodFormat
from ..drawing_all import TABLE_CHANGES, drawing_all_kind, drawing_all_result_spec
from ..errors import CodegenInvariantError, CompileError, Phase
from ..operator_chains import COMPARISONS, chain_operands, is_chain_part, is_long_chain
from ..parser import short_circuits
from ..pine_spelling import expr_start, member_path, name_span
from ..session_reads import builtin_variable
from ..external_requests import UNPINNED_ANNOTATION, unread_id
from ..security_contexts import PAYLOAD_PARAMETER, chart_turn_of
from ..ast_nodes import (
    ASTNode,
    Assignment,
    BinOp,
    BoolLiteral,
    ColorLiteral,
    ExprStmt,
    ForInStmt,
    ForStmt,
    FuncCall,
    Identifier,
    IfStmt,
    MemberAccess,
    NaLiteral,
    NumberLiteral,
    StrategyDecl,
    StringLiteral,
    Subscript,
    SwitchStmt,
    Ternary,
    TupleLiteral,
    UnaryOp,
    VarDecl,
    WhileStmt,
)
from .strategy_declaration import DECLARATION_CONSTANTS, NamedConstant
from .color_constants import color_literal_to_int64 as _color_literal_to_int64
from .drawing import ALL_DRAWING_METHODS
from .helpers import (
    compared_text, cpp_is_number, na_preserving_int_cast, number_cpp,
    pine_index_int_cast, requested_string_global, unary_sign_cpp,
)
from .id_sites import BUILTIN_NAMESPACES
from .lent_texts import kept_text, lends_text
from .memory_sites import note_list, note_list_call
from .period_text import PERIOD_TEXT_NAME
from .types import (
    COLLECTION_MUTATING_METHODS, NA_SCALAR_CPP, comparison_has_double_operand, ternary_target_cpp_type,
    uses_float_comparator,
)
from .tables import (
    BAR_BUILTINS,
    BAR_FIELDS,
    BAR_SERIES_PUSH,
    CHART_CURRENCY_CPP,
    COLOR_CONST_MAP,
    DRAWING_TYPE_TO_CPP,
    STREAM_MEMBERS,
    SYMINFO_MEMBER_MAP,
    TA_COMPUTE_ARGS,
    TA_IMPLICIT_COMPUTE_FULL,
)


# Builtin namespace prefixes (``format.mintick``, ``barmerge.gaps_on``, …). Such
# a name read alone is not flagged as an unknown variable. Mirrors the namespace
# list in ``analyzer/base.py::_visit_Identifier``.
_BUILTIN_NAMESPACE_NAMES: frozenset[str] = frozenset({
    "strategy", "ta", "input", "math", "str", "color", "display", "syminfo",
    "timeframe", "plot", "alert", "barstate", "position", "shape", "location",
    "size", "currency", "order", "format", "text", "extend", "xloc", "yloc",
    "label", "line", "box", "table", "ticker", "request", "runtime", "chart",
    "barmerge", "adjustment", "earnings", "dividends", "splits", "session",
    "scale", "font", "hline", "backadjustment", "settlement_as_close",
    "dayofweek", "array", "matrix", "map", "polyline", "linefill",
})


# KI-71/KI-73: Pine relational comparisons (``==`` ``!=`` ``<`` ``>``
# ``<=`` ``>=``) with an ``na`` operand evaluate *falsy*. Pine also treats
# finite float operands at most 1e-10 apart as equal, independent of their
# magnitude. Naive C++ relationals honour neither rule completely, so numeric
# comparisons route through the shared lowering below.
_RELATIONAL_OPS = COMPARISONS

# C++ scalar types carrying a detectable ``na`` sentinel via ``is_na``:
# ``double`` -> NaN (IEEE), ``int``/``int64_t`` -> ``numeric_limits<T>::min()``.
# Only these route through the na-aware relational lowering — ``is_na`` has no
# overload for ``bool``/``std::string``/vector/UDT-value operands, and Pine's
# na-bool is engine-indistinguishable from ``false`` (na<bool>() == false).
_NA_SCALAR_CPP = NA_SCALAR_CPP

# What a binary operand no effect of the other operand can change is built
# from (``_binop_operand_is_order_free``): literals and variables, these
# calls, and operators over them.
_ORDER_FREE_LITERALS = (
    NumberLiteral, StringLiteral, BoolLiteral, NaLiteral, ColorLiteral,
)
_ORDER_FREE_CALL_NAMESPACES = frozenset({"str", "math", "color", "ta"})
_ORDER_FREE_CALLS = frozenset({"nz", "na", "int", "float", "bool", "string"})
# Builtin calls with an effect whose order is observable
# (``_expr_has_ordered_effect``): an order, a log line, a script stop.
_ORDERED_EFFECT_CALLS: frozenset[tuple[str, str]] = frozenset({
    ("strategy", "entry"), ("strategy", "order"), ("strategy", "exit"),
    ("strategy", "close"), ("strategy", "close_all"),
    ("strategy", "cancel"), ("strategy", "cancel_all"),
    ("log", "info"), ("log", "warning"), ("log", "error"),
    ("runtime", "error"),
})
# Apart from getters, drawing functions and their method forms create,
# copy, change or delete a drawing.
_DRAWING_EFFECT_NAMESPACES = frozenset({
    "label", "line", "box", "table", "polyline", "linefill",
})
_DRAWING_EFFECT_METHODS = frozenset({"delete", "cell", "merge_cells"})


def _ast_children(node):
    """The AST nodes directly under ``node``: its fields, lists, tuples (a
    ``switch`` case) and dicts (keyword arguments), not its annotations."""
    for name, value in vars(node).items():
        if name not in ("loc", "annotations"):
            yield from _ast_nodes_in(value)


def _ast_nodes_in(value):
    if isinstance(value, ASTNode):
        yield value
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _ast_nodes_in(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _ast_nodes_in(item)


class _HeldParts:
    """The parts of one call or tuple that are worked out ahead of it
    (``ExprVisitor._staged_parts_expr``)."""

    def __init__(self, owner: ASTNode, parts: list) -> None:
        self.owner = owner
        self.parts = {id(part): part for part in parts}
        # What the lowering has asked for: part id -> (name, C++ text).
        self.texts: dict[int, tuple[str, str]] = {}


class ExprVisitor:
    """Expression-level visitor methods shared across the codegen.

    Mixed into ``CodeGen``; not intended to be instantiated standalone.
    See the module docstring for the full host-class state contract."""

    # The arguments the call being rendered reads through a local:
    # ``{id(argument): [local, C++ or None before its first read]}``
    # (``_call_keeping_effects``).
    _held_arguments: dict[int, list] | None = None

    # ------------------------------------------------------------------
    # Expression visitors
    # ------------------------------------------------------------------

    # The parts held for the call or the tuple being lowered, or None.
    _held_parts: _HeldParts | None = None

    def _visit_expr(self, node: ASTNode | None) -> str:
        if node is None:
            raise CodegenInvariantError(node)
        if self._holds_part(node):
            return self._held_part(node, self._visit_expr)
        if self._held_arguments and id(node) in self._held_arguments:
            return self._held_argument(node, self._visit_expr)
        if self._budget is not None:
            self._budget_visit_count += 1
            if self._budget_visit_count % 128 == 0:
                self._budget.check(node.loc, Phase.CODEGEN)
        if node.annotations and UNPINNED_ANNOTATION in node.annotations:
            return self._unpinned_read(node)
        if self._security_fallback_frame is not None:
            delegated = self._security_fallback_delegate(node)
            if delegated is not None:
                return delegated
        if not self._index_int_target(node):
            return self._read_expr(node)
        # A request can bring a whole number that is missing only there.
        read = self._read_expr if self._security_fallback_frame is None else (
            lambda value: self._double_cpp(self._read_expr(value)))
        return self._index_int_expr(node, self._visit_expr, read)

    def _read_expr(self, node):
        """The C++ of ``node`` as whoever reads it takes it."""
        cpp = self._ordinary_expr(node)
        # A field that is written to stays the field itself, and nobody reads
        # what a call gives that is a statement of its own.
        return (cpp if node is getattr(self, "_udt_assignment_target", None)
                or node is getattr(self, "_discarded_expr", None)
                else self._missing_number_cpp(node, cpp))

    def _ordinary_expr(self, node):
        if isinstance(node, NumberLiteral):
            return number_cpp(node.value)
        if isinstance(node, StringLiteral):
            return self._cpp_std_string(node.value)
        if isinstance(node, BoolLiteral):
            return "true" if node.value else "false"
        if isinstance(node, NaLiteral):
            return "na<double>()"
        if isinstance(node, ColorLiteral):
            return _color_literal_to_int64(node.value)
        if isinstance(node, Identifier):
            return self._visit_ident(node)
        if isinstance(node, MemberAccess):
            return self._visit_member_access(node)
        if isinstance(node, BinOp):
            return self._visit_binop(node)
        if isinstance(node, UnaryOp):
            return self._visit_unaryop(node)
        if isinstance(node, Ternary):
            return self._visit_ternary(node)
        if isinstance(node, FuncCall):
            return note_list_call(self, node, self._visit_func_call(node))
        if isinstance(node, Subscript):
            return self._visit_subscript(node)
        if isinstance(node, TupleLiteral):
            staged = self._staged_parts_expr(
                node, node.elements, lambda: self._ordinary_expr(node))
            if staged is not None:
                return staged
            elems = ", ".join(
                self._tuple_literal_element(element) for element in node.elements)
            return f"std::make_tuple({elems})"
        if isinstance(node, (IfStmt, SwitchStmt)):
            return self._selection_value_expr(node)
        raise CodegenInvariantError(node)

    def _selection_value_expr(
        self, node: IfStmt | SwitchStmt, target_cpp_type: str | None = None,
    ) -> str:
        """Materialize an admitted block value with the typed statement emitter.

        The lambda preserves branch laziness and evaluates a switch selector
        once. Its target supplies the same typed missing value as a declaration.
        """
        cpp_type, initial = self._selection_expression_slot(node)
        target_cpp_type = target_cpp_type or self._array_history_value_expr_cpp_type(node)
        if target_cpp_type is not None:
            cpp_type = target_cpp_type
            initial = self._na_value_for_type(cpp_type)
        note_list(self, node, cpp_type, 0)
        target = f"__selection_value_{self._switch_counter}"
        self._switch_counter += 1
        lines = [
            f"([&]() -> {cpp_type} {{",
            f"    {cpp_type} {target} = {initial};",
        ]
        frame = self._security_fallback_frame
        saved_args = None
        if getattr(self, "_security_selection_context", None) is not None and frame is not None:
            # An inlined helper's statements must sit inside this lambda.
            saved_args = frame["args"]
            frame["args"] = saved_args[:6] + (lines,)
        try:
            self._visit_selection_value(
                node, target, lines, 1,
                target_cpp_type=cpp_type, slot_cpp_type=cpp_type,
            )
        finally:
            if saved_args is not None:
                frame["args"] = saved_args
        lines.extend((f"    return {target};", "}())"))
        return "\n".join(lines)

    def _selection_expression_slot(self, node) -> tuple[str, str]:
        """The actual result type and missing value of a materialized block."""
        pending = [node]
        types = []
        while pending:
            value = pending.pop()
            if value is None or self._selection_node_is_na(value):
                continue
            if isinstance(value, IfStmt):
                pending.extend(self._selection_terminal_expr(body)
                               for body in (value.body, value.else_body))
                continue
            if isinstance(value, SwitchStmt):
                pending.extend(self._selection_terminal_expr(body)
                               for _, body in value.cases)
                pending.append(self._selection_terminal_expr(value.default_body))
                continue
            if isinstance(value, (ForStmt, ForInStmt, WhileStmt)):
                pending.append(self._selection_terminal_expr(value.body))
                continue
            size = self._tuple_value_size(value)
            if size:
                elements = self._tuple_value_types(node, size)
                return (f"std::tuple<{', '.join(elements)}>",
                        self._tuple_default_expr(elements))
            if self._index_int_target(value):
                types.append("double")
                continue
            spec = self._type_spec_from_expr(value)
            types.append(self._type_spec_to_cpp(spec)
                         if spec is not None and spec.kind != "primitive"
                         else self._tail_value_cpp_type(
                             value if isinstance(value, (Assignment, VarDecl))
                             else ExprStmt(expr=value))
                         or self._infer_type(value))
        if types and set(types) <= {"int", "int64_t", "double"}:
            cpp_type = ("double" if "double" in types else
                        "int64_t" if "int64_t" in types else "int")
            if cpp_type in ("int", "int64_t") and self._selection_contains_bare_na(node):
                spec = self._type_spec_from_expr(node)
                if (spec is not None
                        and self._selection_result_cpp_type(node, spec) == "double"):
                    cpp_type = "double"
        else:
            cpp_type = types[0] if types else self._infer_type(node)
        initial = (self._na_value_for_type(cpp_type)
                   if cpp_type in self._UNMATCHED_NA_SLOTS else f"{cpp_type}{{}}")
        return cpp_type, initial

    # A ``?:`` chain continued in its false arms (``a ? x : b ? y : z``) of at
    # least this many links is emitted without the per-link brackets: they add
    # three bracket levels per link and clang stops at 256
    # (``-fbracket-depth``).  C++'s conditional operator is right-associative,
    # so ``a ? x : b ? y : z`` reads ``a ? x : (b ? y : z)``.  Shorter chains
    # keep their historical spelling byte for byte.
    _FLAT_TERNARY_CHAIN = 32

    def _visit_ternary(self, node: Ternary, integer_target: str | None = None) -> str:
        with self._ternary_scope(node):
            return self._render_ternary(node, integer_target)

    def _render_ternary(self, node: Ternary, integer_target: str | None) -> str:
        links = [node]
        while isinstance(links[-1].false_val, Ternary):
            links.append(links[-1].false_val)
        string_na = self._ternary_string_na(links)
        ternary_cpp_type = integer_target or ternary_target_cpp_type(
            links, self._infer_type, self._emitted_value_is_double,
            index_int_target=self._index_int_target,
        )
        array_history_type = self._array_history_value_expr_cpp_type(node)
        note_list(self, node, array_history_type, 0)
        if len(links) < self._FLAT_TERNARY_CHAIN:
            c = self._coerce_bool_expr(
                self._visit_expr(node.condition), node.condition
            )
            t = self._ternary_arm(
                node.true_val, string_na, ternary_cpp_type
            )
            f = self._ternary_arm(
                node.false_val, string_na, ternary_cpp_type
            )
            if array_history_type is not None:
                t = (self._missing_array(array_history_type, node.true_val)
                     if self._is_na_expr(node.true_val) else f"{array_history_type}({t})")
                f = (self._missing_array(array_history_type, node.false_val)
                     if self._is_na_expr(node.false_val) else f"{array_history_type}({f})")
            return f"(({c}) ? ({t}) : ({f}))"
        arms = []
        for link in links:
            c = self._coerce_bool_expr(
                self._visit_expr(link.condition), link.condition
            )
            t = self._ternary_arm(
                link.true_val, string_na, ternary_cpp_type
            )
            if array_history_type is not None:
                t = (self._missing_array(array_history_type, link.true_val)
                     if self._is_na_expr(link.true_val) else f"{array_history_type}({t})")
            arms.append(f"({c}) ? ({t}) : ")
        tail = self._ternary_arm(
            links[-1].false_val, string_na, ternary_cpp_type
        )
        if array_history_type is not None:
            tail = (self._missing_array(array_history_type, links[-1].false_val)
                    if self._is_na_expr(links[-1].false_val) else f"{array_history_type}({tail})")
        return f"({''.join(arms)}({tail}))"

    def _ternary_string_na(self, links: list[Ternary]) -> bool:
        """A ``?:`` chain whose every value arm but a bare ``na`` is a
        string: its ``na`` arm is the string na (``cond ? "BUY" : na``, as
        libraries return a signal). It used to emit ``na<double>()`` beside a
        ``std::string``, which does not compile."""
        arms = [link.true_val for link in links] + [links[-1].false_val]
        values = [arm for arm in arms if not self._is_na_expr(arm)]
        if len(values) == len(arms) or not values:
            return False
        return all(self._infer_type(arm) == "std::string" for arm in values)

    def _ternary_arm(
        self,
        arm,
        string_na: bool,
        target_cpp_type: str | None = None,
    ) -> str:
        if target_cpp_type is not None and self._is_na_expr(arm):
            return self._visit_rhs_value(
                arm,
                target_cpp_type=target_cpp_type,
            )
        if (target_cpp_type in ("double", "int64_t")
                and isinstance(arm, Ternary)
                and self._selection_contains_na(arm)):
            return self._visit_rhs_value(arm, target_cpp_type=target_cpp_type)
        if string_na and self._is_na_expr(arm):
            return self._visit_rhs_value(arm, target_cpp_type="std::string")
        rendered = self._visit_expr(arm)
        if target_cpp_type in ("double", "int64_t"):
            return self._coerce_int_slot(rendered, arm, target_cpp_type)
        if getattr(self, "_uses_array_slice_views", False):
            return self._script_array(arm, rendered)
        return rendered

    # ------------------------------------------------------------------
    # Target-typed RHS lowering (drawing handles are C++ structs, not doubles)
    # ------------------------------------------------------------------

    def _is_na_expr(self, node) -> bool:
        """True for a bare ``na`` (keyword NaLiteral or ``na`` identifier)."""
        return (isinstance(node, NaLiteral)
                or (isinstance(node, Identifier) and node.name == "na"))

    def _drawing_target_cpp_type(
        self,
        target_name: str | None,
        target_cpp_type: str | None,
        *,
        target_node=None,
    ) -> str | None:
        """Resolve a drawing target without leaking a shadowed global type.

        An explicit contextual type always wins.  For reassignments, where the
        caller may not have one, consult function-local and parameter types
        before the analyzer's flat global drawing registry.  A same-named
        scalar local/parameter must therefore block the global fallback.
        """
        if target_cpp_type is not None:
            return (
                target_cpp_type
                if target_cpp_type in DRAWING_TYPE_TO_CPP.values()
                else None
            )
        if target_node is not None:
            spec = self._type_spec_from_expr(target_node)
            if (spec is not None and spec.kind == "udt"
                    and spec.name in DRAWING_TYPE_TO_CPP):
                return DRAWING_TYPE_TO_CPP[spec.name]
        if not target_name:
            return None
        if target_name in self._lexical_drawing_types:
            return self._lexical_drawing_types[target_name]
        param_spec = getattr(self, "_current_func_param_specs", {}).get(
            target_name
        )
        if (param_spec is not None
                and param_spec.kind == "udt"
                and param_spec.name in DRAWING_TYPE_TO_CPP):
            return DRAWING_TYPE_TO_CPP[param_spec.name]
        for scoped_types in (
            getattr(self, "_current_func_local_types", {}),
            getattr(self, "_current_func_param_types", {}),
        ):
            if target_name in scoped_types:
                scoped_type = scoped_types[target_name].removesuffix("&")
                return (
                    scoped_type
                    if scoped_type in DRAWING_TYPE_TO_CPP.values()
                    else None
                )
        # Only declarations already emitted into the current lexical path may
        # shadow a global.  Scanning the whole future function body makes a
        # later local declaration pre-shadow earlier statements.  Exact
        # top-level types are captured separately because the analyzer's flat
        # raw-name registry can be overwritten by a same-named local.
        return getattr(self, "_global_drawing_cpp_types", {}).get(target_name)

    def _udt_target_cpp_type(
        self,
        *,
        target_name: str | None = None,
        target_node=None,
        type_hint: str | None = None,
    ) -> str | None:
        """Return the exact authored UDT type for a contextual RHS target.

        Pine's bare ``na`` is target typed.  Arbitrary UDTs represent their na
        ID with a default-constructed ``T{}``, just as generated drawing
        handles do, but the drawing-only registry cannot safely answer for
        same-spelled ordinary UDT declarations in sibling blocks/functions.
        Prefer explicit/node context, then the source-ordered lexical map, and
        consult legacy raw-name metadata only when no lexical binding exists.
        """
        spec = self._type_spec_from_hint_name(type_hint) if type_hint else None
        if spec is None and target_node is not None:
            spec = self._type_spec_from_expr(target_node)
        if spec is not None and spec.kind == "udt" and spec.name in self._udt_defs:
            return self._udt_handle_cpp_type(spec.name)
        if not target_name:
            return None
        udt_name = self._identifier_udt_type(target_name)
        return self._udt_handle_cpp_type(udt_name) if udt_name in self._udt_defs else None

    def _tuple_literal_element(self, element) -> str:
        """One element of a tuple literal, as ``std::make_tuple`` takes it: a
        drawing handle element is lowered against its own handle type."""
        element_spec = self._type_spec_from_expr(element)
        element_target = None
        if (element_spec is not None
                and element_spec.kind == "udt"
                and element_spec.name in DRAWING_TYPE_TO_CPP):
            element_target = self._type_spec_to_cpp(element_spec)
        value = self._index_int_in_slot(
            element, self._visit_rhs_value(element, target_cpp_type=element_target))
        if self._is_bool_in_a_number(element):
            return self._coerce_bool_expr(value, element)
        # A function of the script can have the name of one that gives a text on.
        if lends_text(self, element) and self._infer_type(element) == "std::string":
            return kept_text(self, element, value)
        return value

    def _is_bool_in_a_number(self, element) -> bool:
        """Whether a part of a tuple is a bool of the script that C++ keeps in
        a number, as the past of what a function takes out of a list. Before
        the first bar that number is missing, and the bool is false."""
        return (self._infer_type(element) in NA_SCALAR_CPP
                and self._text_type(element) == "bool")

    def _tuple_number(self, element, cpp_type: str) -> str:
        """One number of a tuple literal, for a position of this C++ type."""
        value = self._visit_expr(element)
        if cpp_type != "double":
            value = self._index_int_in_slot(element, value)
        return self._coerce_int_slot(value, element, cpp_type)

    def _visit_rhs_value(self, value_node, target_name: str | None = None,
                         target_cpp_type: str | None = None) -> str:
        """Visit an assignment / declaration RHS.

        A bare ``na`` lowers to a type-appropriate initializer for the target
        instead of ``na<double>()``: drawing and authored UDT handles
        brace-init to their na object (``Box{}`` / ``State{}``), while
        ``std::string``/``int``/``int64_t``/``bool`` use ``na<T>()``. Without
        this, ``State s = na;`` and ``string x = na;`` would both emit
        ``na<double>()`` and fail to compile (no viable assignment/conversion).
        A nullable ternary stored in a wide integer must join its arms before
        a floating NaN can round the present arm to binary64.
        """
        def lower(value):
            return self._visit_rhs_value(value, target_name, target_cpp_type)

        if self._holds_part(value_node):
            return self._held_part(value_node, lower)
        if self._held_arguments and id(value_node) in self._held_arguments:
            return self._held_argument(value_node, lower)
        if self._is_na_expr(value_node) and UNPINNED_ANNOTATION in (value_node.annotations or {}):
            return self._unpinned_read(value_node, lower)
        if (isinstance(value_node, (IfStmt, SwitchStmt)) and target_cpp_type
                and target_cpp_type.startswith("_PFArrayHistoryValue<")):
            return self._selection_value_expr(value_node, target_cpp_type)
        if isinstance(value_node, TupleLiteral):
            staged = self._staged_parts_expr(
                value_node, value_node.elements, lambda: lower(value_node))
            if staged is not None:
                return staged
        tuple_types = self._tuple_slot_types(target_cpp_type)
        if (tuple_types and isinstance(value_node, TupleLiteral)
                and getattr(self, "_security_selection_context", None) is not None):
            # A requested helper can hold a wider integer than the chart's
            # type for the same read. Check each number in its actual width
            # before C++ converts the tuple to the selection's common type.
            parts = ", ".join(self._tuple_literal_element(part) for part in value_node.elements)
            return self._tuple_held_as(f"std::make_tuple({parts})", [
                kind if kind in ("int", "int64_t", "double") else None
                for kind in tuple_types])
        if (tuple_types and isinstance(value_node, TupleLiteral)
                and any((cpp_type == "double"
                         # A color that is na is a whole number in C++.
                         and (self._index_int_makes_double(element)
                              or self._integer_na_operand(element)))
                        # An int the emission holds as a double (an int that can
                        # be na) must not narrow implicitly into an int slot.
                        or (cpp_type == "int"
                            and self._emitted_value_is_double(element))
                        for element, cpp_type in zip(value_node.elements, tuple_types))):
            elements = [
                self._tuple_literal_element(element) if self._is_bool_in_a_number(element)
                else self._tuple_number(element, cpp_type) if cpp_type in ("double", "int")
                else kept_text(self, element, self._visit_expr(element)) if cpp_type == "std::string"
                else self._index_int_in_slot(element, self._visit_expr(element))
                for element, cpp_type in zip(value_node.elements, tuple_types)
            ]
            return f"std::make_tuple({', '.join(elements)})"
        if tuple_types and isinstance(value_node, FuncCall):
            source_types = self._called_tuple_types(value_node, len(tuple_types))
            fields = self._tuple_record_fields(value_node)
            # An indicator's several values are the fields of one object. A
            # position joined to int64_t from a callee's int element widens
            # na-preservingly too: the tuple converts element by element.
            if fields or any((target == "double" and source in ("int", "int64_t"))
                             or (target == "int64_t" and source == "int")
                             for target, source in zip(tuple_types, source_types)):
                parts = ([f"_pf_raw.{field}" for field in fields] if fields else
                         [f"std::get<{index}>(_pf_raw)" for index in range(len(tuple_types))])
                elements = [
                    self._coerce_int_slot(part, None, target)
                    if target == "double" and source in ("int", "int64_t")
                    else na_preserving_int_cast(part, "int64_t")
                    if target == "int64_t" and source == "int"
                    else part
                    for part, target, source in zip(parts, tuple_types, source_types)
                ]
                value = self._visit_expr(value_node)
                return (f"([&]() {{ auto _pf_raw = ({value}); "
                        f"return std::make_tuple({', '.join(elements)}); }}())")
        if (isinstance(value_node, Ternary)
                and self._selection_contains_na(value_node)
                and not self._index_int_target(value_node)):
            scalar_target = target_cpp_type
            if scalar_target is None and target_name is not None:
                scalar_target = self._slot_scalar_cpp_type(target_name)
                if scalar_target is None and self._binding_is_series(
                    target_name, self._active_var_remap.get(self._safe_name(target_name))
                ):
                    scalar_target = self._series_type_for(target_name)
            if scalar_target == "double":
                return self._coerce_double_slot(
                    self._visit_expr(value_node), value_node
                )
            if scalar_target == "int64_t" and self._selection_contains_bare_na(value_node):
                return self._visit_ternary(value_node, integer_target=scalar_target)
        udt_target = (
            target_cpp_type if target_cpp_type in self._udt_names_by_cpp_type else None
        )
        drawing_target = (
            None if udt_target is not None
            else self._drawing_target_cpp_type(target_name, target_cpp_type)
        )
        if self._is_na_expr(value_node):
            if udt_target is not None:
                return f"{udt_target}{{}}"
            if drawing_target is not None:
                return f"{drawing_target}{{}}"
            if self._is_nullable_collection_cpp_type(target_cpp_type):
                # Maps and matrices use default construction for a typed
                # ``na`` ID. Their ``*.new`` factories create a valid ID,
                # including a valid empty collection.
                return self._missing_array(target_cpp_type, value_node)
            if target_cpp_type in ("std::string", "int", "int64_t", "bool"):
                return f"na<{target_cpp_type}>()"
            if (
                target_cpp_type is not None
                and target_cpp_type.startswith("std::vector")
            ):
                return f"{target_cpp_type}{{}}"
        if (isinstance(value_node, Ternary)
                and (self._is_nullable_collection_cpp_type(target_cpp_type)
                     or drawing_target is not None
                     or udt_target is not None)):
            # C++ cannot deduce a common type for ``na<double>()`` and a
            # collection/drawing handle. Pine's ternary is target typed, so
            # propagate the exact declared/reassignment target into both arms.
            # Arrays and scalar ternaries retain the established generic path;
            # target typing is safe only for collections with nullable runtime
            # representations.
            branch_target = udt_target or drawing_target or target_cpp_type
            condition = self._visit_expr(value_node.condition)
            true_value = self._visit_rhs_value(
                value_node.true_val,
                target_name,
                target_cpp_type=branch_target,
            )
            false_value = self._visit_rhs_value(
                value_node.false_val,
                target_name,
                target_cpp_type=branch_target,
            )
            if branch_target.startswith("_PFArrayHistoryValue<"):
                # A vector converts to a nullable ID and the ID converts back
                # to a vector reference. Give ?: an unambiguous result type.
                note_list(self, value_node, branch_target, 0)
                true_value = f"{branch_target}({true_value})"
                false_value = f"{branch_target}({false_value})"
            return (
                f"(({condition}) ? ({true_value}) : ({false_value}))"
            )
        value = self._visit_expr(value_node)
        if target_cpp_type == "std::string":
            return self._legacy_bool_string_value(value_node, value)
        return value

    def _unpinned_read(self, node: ASTNode, render=None) -> str:
        """A read of a request no data is pinned for
        (``external_requests``): the run stops with the request named, and
        the value the expression would have is only there for its type, the
        one ``render`` gives it where its place asks for another. A
        request lowered onto pinned data stops the run so only when its data
        or a rate of its currency is missing (``_stop_without_data``), and a
        call that leaves its ticker id unread only when that id has no data."""
        notes = node.annotations
        marker = notes[UNPINNED_ANNOTATION]
        self._ids_worked_out.discard(id(node))
        node.annotations = {k: v for k, v in notes.items() if k != UNPINNED_ANNOTATION}
        try:
            value = (render or self._visit_expr)(node)
        finally:
            node.annotations = notes
        if "ref" in marker:
            value = self._stop_without_data(node, marker, value)
        if marker.get("in_id") and id(node) not in self._ids_worked_out:
            ticker_id = self._visit_expr(unread_id(node))
            return f"([&]() {{ (void)({ticker_id}); return {value}; }}())"
        if "ref" in marker or marker.get("in_id"):
            return value
        stop = f"{request_stop(marker)}; "
        return (self._collection_behind(node, stop, value)
                or f"([&]() {{ {stop}return {value}; }}())")

    def _stop_without_data(self, node: ASTNode, marker: dict, value: str) -> str:
        """``value``, a read (``node``) of a request lowered onto pinned data:
        the run stops where that data is missing, or where a requested bar has
        no price in the currency the request asks for."""
        stops = "".join(f"if ({failure}) std::rethrow_exception({failure}); "
                        for failure in self._request_rates_missing(marker["ref"], node))
        missing = self._request_data_missing(marker["ref"], node)
        if missing is not None:
            stops += f"if ({missing}) {request_stop(marker)}; "
        if not stops:
            return value
        # Evaluated first: a request can set its flag where it is evaluated,
        # which may be this read.
        return (self._collection_behind(node, stops, value)
                or f"([&]() {{ auto _pf_read = {value}; {stops}return _pf_read; }}())")

    def _collection_behind(self, node: ASTNode, stop: str, value: str) -> str | None:
        """The read of a name that holds an array, a map or a matrix, after the
        ``stop`` it can meet: the collection itself and no copy, since the
        script can change it here. None for any other read."""
        if not isinstance(node, Identifier) or self._collection_spec_of(node) is None:
            return None
        return f"([&]() -> decltype(auto) {{ {stop}return ({value}); }}())"

    def _identifier_reads_series(self, node: Identifier) -> bool:
        """Whether ``_visit_ident`` lowers ``node`` to its Series' current slot
        (``x[0]``, a copy): a history-read parameter or variable."""
        name = node.name
        if name in self._current_func_series_params:
            return True
        if requested_string_global(self.ctx, node):
            return True
        if (name in self._current_func_param_types
                or (name in BAR_FIELDS and self._builtin_local_symbol(node) is None)
                or self._reads_builtin_variable(node)):
            return False
        return self._binding_is_series(
            name, self._call_site_var_name(node, self._safe_name(name)))

    def _reads_builtin_variable(self, node: Identifier) -> bool:
        """Whether ``node`` reads a builtin variable (``second``, ``hour``,
        ``bar_index``...) and not a user variable of the same name
        (``float second = na``). A read the analyzer bound to a user
        declaration in scope is the user's: it carries the annotation a
        tuple-destructured name does, or ``builtin_shadow_binding``."""
        annotations = node.annotations or {}
        return (node.name in BAR_BUILTINS
                and not annotations.get("tuple_builtin_binding")
                and not annotations.get("builtin_shadow_binding"))

    def _visit_ident(self, node: Identifier) -> str:
        name = node.name
        # Bare 'na' identifier → na<double>()
        if name == "na":
            return "na<double>()"
        if name in self._length_constants:
            return name
        pending_outer = getattr(self, "_pending_decl_outer_alias", {})
        if name in pending_outer:
            return pending_outer[name]
        if requested_string_global(self.ctx, node):
            return f"{self._safe_name(name)}[0]"
        # Function parameters that are series — read current value
        if name in self._current_func_series_params:
            return f"{self._safe_name(name)}[0]"
        # Function parameters are plain locals, never series members
        if name in self._current_func_param_types:
            return self._safe_name(name)
        # A name of the function around a request, which the request can't read
        unread = self._security_unread_here(node)
        if unread is not None:
            return unread
        retained = getattr(self, "_retained_alias_plan", None)
        if (retained and name in retained.aliases
                and not self._known_var_is_lexically_shadowed(name)):
            return f"(*{self._safe_name(name)})"
        if name in BAR_FIELDS and self._builtin_local_symbol(node) is None:
            return BAR_FIELDS[name]
        if self._reads_builtin_variable(node):
            return BAR_BUILTINS[name]
        # Inline known constants (literals). Input-backed names are NOT inlined
        # because strategy_set_input() can override them at runtime; emit the
        # variable name and let get_input_*() produce the current value. Each
        # callable clone also initializes from the outer storage it captures.
        val = self._inline_scalar_value(node)
        if val is not None:
            if isinstance(val, bool):
                return "true" if val else "false"
            if isinstance(val, (int, float)):
                return number_cpp(val)
            if isinstance(val, str):
                return self._cpp_std_string(val)
        # TA runtime-reset lowering: an input-backed var renders as its
        # override-aware getter (not the member name), because the reset may
        # run before the input members are initialised (evaluate_security path).
        if (self._reset_input_getter_mode
                and name in self._input_backed_vars
                and name in self._input_var_to_call):
            call_node = self._input_var_to_call[name]
            func_name_i, namespace_i = self._resolve_callee(call_node.callee)
            title = self._get_input_title(call_node, var_name=name)
            return self._render_input_value(call_node, func_name_i, namespace_i, title)
        # Pine type name `color` used as a value (no variable) → int64 color constant.
        # Params handled above; symbol table does not retain function locals after analysis.
        if name == "color":
            sym = self.ctx.symbols.resolve(node.name)
            if (
                sym is None
                and name not in self.ctx.series_vars
                and name not in self._var_names
                and name not in self._global_member_vars
                and name not in self._current_func_locals
            ):
                return "(int64_t)pine_color::black"
        # The name of a group of built-ins, a type, an enum or a function.
        if ValueBindings.is_no_value(node) and (
                name in _BUILTIN_NAMESPACE_NAMES or name in self._enum_defs
                or name in self._udt_defs or name in self._func_names):
            self._codegen_error(node, *render_diagnostic("PF-E2152", {"name": name}))
        # Series var — read current value
        safe = self._call_site_var_name(node, self._safe_name(name))
        series = self._binding_is_series(name, safe)
        if self._security_fallback_frame is not None:
            self._security_refuse_local_read(node, series)
        if series:
            return self._newest_value_cpp(node, f"{safe}[0]")
        binding = self.ctx.identifier_decl_bindings.get(id(node))
        # Safety net: by here the name resolved to none of the builtins,
        # constants, parameters, or declared variables handled above, so
        # ``return safe`` would emit a bare identifier that is an *undeclared
        # C++ symbol* (e.g. ``x = undefined_var;``). That is a
        # silent miscompile — g++ fails against generated C++ with no Pine
        # line. Reject loudly. (Like the call-site guard in visit_call.py,
        # this branch only fires on input that already failed to compile, so
        # the all-green corpus never exercises it.)
        if binding is None and not self._ident_is_resolvable(name):
            self._unknown_variable_error(node, name)
        return safe

    @staticmethod
    def _payload_parameter_refusal(node: ASTNode, name: str) -> tuple[str, str | None] | None:
        """What refuses ``node`` where a request reads the parameter ``name`` of
        the function around it; None for any other read."""
        place = (node.annotations or {}).get(PAYLOAD_PARAMETER)
        if place is None:
            return None
        helper, request_name = place
        return render_diagnostic("PF-E3112", {
            "name": name, "helper": helper, "request_name": request_name})

    def _unknown_variable_error(self, node: ASTNode, name: str) -> None:
        message, hint = self._payload_parameter_refusal(node, name) or (
            f"Unknown variable '{name}' — not a PineForge builtin or a "
            f"declared variable.", None)
        try:
            self._codegen_error(node, message, hint)
        except CompileError as error:
            # The function that holds the request can read the name, the
            # request's evaluator cannot: ``_generate`` runs once more
            # with the caller's values as history offsets.
            scope = self.ctx.identifier_binding_scopes.get(id(node))
            error.unread_in_payload = (
                self._security_payload_depth > 0 and scope not in (None, "global"))
            raise

    def _ident_is_resolvable(self, name: str) -> bool:
        """Whether a read without an authored binding has a visible source.

        Synthetic reads include declaration tails. A scalar entry in the
        active block is just as visible as a series; storage reserved for
        another callable does not declare a variable here.
        """
        if name == "na" or name == "color":
            return True
        if name in BAR_FIELDS or name in BAR_BUILTINS:
            return True
        if name in _BUILTIN_NAMESPACE_NAMES:
            return True
        if name in self._known_vars or name in self._input_backed_vars:
            return True
        if name in self._global_member_vars or name in self._lexical_series_bindings:
            return True
        if name in self._current_func_locals or name in self._current_loop_vars:
            return True
        if name in self._current_func_param_types or name in self._current_func_series_params:
            return True
        if name in self._array_vars or name in self._map_vars or name in self._matrix_specs:
            return True
        if name in self._enum_defs or name in self._udt_defs or name in self._func_names:
            return True
        return self.ctx.symbols.resolve(name) is not None

    def _visit_mutable_expr(self, node: ASTNode) -> str:
        """Lower an assignment target with UDT journal capture enabled."""

        previous = getattr(self, "_udt_mutable_expr_depth", 0)
        previous_target = getattr(self, "_udt_assignment_target", None)
        self._udt_mutable_expr_depth = previous + 1
        # A UDT array field assigned rebinds the field itself, not the array
        # it holds (``_visit_member_access``).
        self._udt_assignment_target = node
        try:
            return self._visit_expr(node)
        finally:
            self._udt_mutable_expr_depth = previous
            self._udt_assignment_target = previous_target

    def _strategy_account_currency_expr(self) -> str:
        """Read the resolved currency, or that of the chart's own symbol, also
        where a request reads another one."""
        currency = None
        for statement in self.ctx.ast.body:
            if isinstance(statement, StrategyDecl):
                currency = (statement.annotations or {}).get(DECLARATION_CONSTANTS, {}).get("currency")
                break
        if isinstance(currency, NamedConstant):
            currency = currency.value
        if isinstance(currency, str) and currency != "NONE":
            return self._visit_expr(StringLiteral(value=currency))
        return CHART_CURRENCY_CPP

    def _refuse_unknown_member(self, node: MemberAccess, code: str = "PF-E5105") -> None:
        """Name the entire undeclared identifier, including its namespace."""
        self._codegen_error(name_span(node), *render_diagnostic(
            code, {"name": member_path(node)}))

    def _refuse_unknown_field(self, node: MemberAccess) -> None:
        """The receiver is a value, so only the field name is missing."""
        self._codegen_error(name_span(node), *render_diagnostic(
            "PF-E5106", {"name": node.member}))

    def _numbered_period_cpp(self, timeframe: str) -> str:
        """The period's text in version 6, which is also that of a read without a version."""
        if self._period_text_name is None:
            self._period_text_name = self._allocate_generated_cpp_name(
                PERIOD_TEXT_NAME, self._safe_name_occupied.copy())
        return f"::{self._period_text_name}({timeframe})"

    def _period_cpp(self, node: MemberAccess, timeframe: str) -> str:
        """A single calendar unit has its multiplier in version 6 and omits it in
        version 5; minutes and seconds never omit it."""
        if (node.annotations or {}).get("period_format") is PeriodFormat.CALENDAR_UNIT:
            return (
                "([](const std::string& _pf_timeframe_arg) { return "
                "!_pf_timeframe_arg.empty() && tf_multiplier(_pf_timeframe_arg) == 1 && "
                "(tf_is_daily(_pf_timeframe_arg) || tf_is_weekly(_pf_timeframe_arg) || "
                "tf_is_monthly(_pf_timeframe_arg)) "
                "? _pf_timeframe_arg.substr(_pf_timeframe_arg.size() - 1) : _pf_timeframe_arg; }"
                f"({timeframe}))"
            )
        return self._numbered_period_cpp(timeframe)

    def _visit_member_access(self, node: MemberAccess) -> str:
        owner_spec = self._type_spec_from_expr(node.object)
        ns = ValueBindings.namespace_name(node.object, owner_spec=owner_spec)
        # An unobserved table field has no storage. Evaluating the object
        # that supplies it can still have an effect, as in next(b).grid.cell().
        if ns is None and self._is_omitted_udt_field(node):
            if self._expr_has_ordered_effect(node.object, tables=False):
                return self._evaluated_and_dropped([node.object])
            return "/* drawing field omitted */ 0"

        # User-defined objects are numeric handles into a per-type arena.  The
        # arena lookup returns a real record lvalue, so this one lowering serves
        # reads, assignment targets, nested field chains and method receivers.
        if (
            ns is None and owner_spec is not None
            and owner_spec.kind == "udt"
            and owner_spec.name in self._udt_defs
            and node.member in self.ctx.udt_defs[owner_spec.name]
        ):
            owner = self._visit_expr(node.object)
            arena = self._udt_arena_member_name(owner_spec.name)
            field_spec = (
                self._udt_field_type_specs.get(owner_spec.name, {}).get(
                    node.member
                )
            )
            mutable_collection = (
                field_spec is not None
                and field_spec.kind in {"array", "map", "matrix"}
            )
            access = (
                "get"
                if getattr(self, "_udt_mutable_expr_depth", 0)
                or mutable_collection
                else "read"
            )
            field = f"{arena}.{access}({owner}).{self._safe_name(node.member)}"
            if (owner_spec.name, node.member) in self._array_ids.fields:
                # Only an array operation needs the contents of a nullable ID.
                return field
            if (self._udt_array_field_cpp(field_spec, owner_spec.name, node.member) is not None
                    and node is not getattr(self, "_udt_assignment_target", None)):
                # A ``_PFArrayField<T>``: every read, element write and method
                # call reaches the array it holds.
                return f"(*{field})"
            return field
        constant = self._builtin_constant(node)
        if constant is not None:
            if isinstance(constant.value, int):
                return str(constant.value)
            return f'std::string("{self._cpp_string_escape(constant.value)}")'
        if ns is not None:
            kind = drawing_all_kind(node)
            if kind is not None:
                note_list(self, node, self._type_spec_to_cpp(drawing_all_result_spec(node)), None)
                return self._emit_drawing_all_snapshot(kind)
            sizing = self._builtin_sizing_constant(node)
            if sizing is not None:
                return self._visit_expr(StringLiteral(value=sizing.value))
            if ns == "strategy":
                # Direction constants
                if node.member == "long":
                    return "true"
                if node.member == "short":
                    return "false"
                # Position info
                if node.member == "position_size":
                    return "signed_position_size()"
                if node.member == "position_avg_price":
                    # Pine returns `na` when the position is flat
                    # (position_size == 0); the engine field is 0.0 when flat.
                    # Guard so the common `na(strategy.position_avg_price)`
                    # flat/in-position idiom is not silently defeated.
                    return ("(signed_position_size() == 0.0 ? na<double>() "
                            ": position_entry_price_)")
                if node.member == "position_entry_name":
                    return ("position_entry_name()" if self._security_payload_depth
                            else "position_entry_name_text()")
                # Trade counts
                if node.member == "opentrades":
                    return "((int)pyramid_entries_.size())"
                if node.member == "closedtrades":
                    return "((int)trades_.size())"
                if node.member == "wintrades":
                    return "count_wintrades()"
                if node.member == "losstrades":
                    return "count_losstrades()"
                if node.member == "eventrades":
                    return "eventrades()"
                # Equity and P&L
                if node.member == "equity":
                    return "(current_equity() + open_profit(current_bar_.close))"
                if node.member == "initial_capital":
                    return "initial_capital_"
                if node.member == "netprofit":
                    return "net_profit()"
                if node.member == "netprofit_percent":
                    # The percentage is zero unless starting capital is positive.
                    return ("((initial_capital_ > 0.0) ? "
                            "((net_profit() / initial_capital_) * 100.0) : 0.0)")
                if node.member == "openprofit":
                    return "open_profit(current_bar_.close)"
                if node.member == "openprofit_percent":
                    # Zero equity gives zero. Negative equity keeps its sign in the divisor.
                    return ("((current_equity() != 0.0) ? "
                            "((open_profit(current_bar_.close) / current_equity()) * 100.0) : 0.0)")
                if node.member == "grossprofit":
                    return "gross_profit()"
                if node.member == "grossloss":
                    return "gross_loss()"
                if node.member == "grossprofit_percent":
                    return "grossprofit_percent()"
                if node.member == "grossloss_percent":
                    return "grossloss_percent()"
                if node.member == "max_contracts_held_all":
                    return "max_contracts_held_all()"
                if node.member == "max_contracts_held_long":
                    return "max_contracts_held_long()"
                if node.member == "max_contracts_held_short":
                    return "max_contracts_held_short()"
                # A number here, whatever type the engine keeps the two in.
                if node.member == "max_drawdown":
                    return "double(max_drawdown_)"
                if node.member == "max_runup":
                    return "double(max_runup_)"
                if node.member == "max_drawdown_percent":
                    return "max_drawdown_percent()"
                if node.member == "max_runup_percent":
                    return "max_runup_percent()"
                if node.member == "avg_trade":
                    return "avg_trade()"
                if node.member == "avg_trade_percent":
                    return "avg_trade_percent()"
                if node.member == "avg_winning_trade":
                    return "avg_winning_trade()"
                if node.member == "avg_losing_trade":
                    return "avg_losing_trade()"
                if node.member == "avg_winning_trade_percent":
                    return "avg_winning_trade_percent()"
                if node.member == "avg_losing_trade_percent":
                    return "avg_losing_trade_percent()"
                if node.member == "margin_liquidation_price":
                    return "margin_liquidation_price()"
                if node.member == "account_currency":
                    return self._strategy_account_currency_expr()
                # Sub-namespaces (oca, direction, risk, commission) handled below
            if ns == "math":
                if node.member == "pi":
                    return "M_PI"
                if node.member == "e":
                    return "M_E"
                if node.member == "phi":
                    return "1.618033988749895"
                if node.member == "rphi":
                    return "0.6180339887498948"
                if node.member not in self._enum_defs.get(ns, ()):
                    self._refuse_unknown_member(node, "PF-E5036")
            if ns == "ta":
                if node.member == "tr":
                    return ("(std::isnan(_s_close[1]) ? "
                            "na<double>() : "
                            "std::max(current_bar_.high - current_bar_.low, "
                            "std::max(std::abs(current_bar_.high - _s_close[1]), "
                            "std::abs(current_bar_.low - _s_close[1]))))")
                # No-arg TA indicators used as properties (ta.obv, ta.accdist, etc.)
                if (
                    (node.member in TA_IMPLICIT_COMPUTE_FULL and node.member in TA_COMPUTE_ARGS and TA_COMPUTE_ARGS[node.member] == [])
                    or node.member == "vwap"
                ):
                    # Find the matching call site. Skip sites pruned as dead
                    # code (their owner function is never called): a dead site's
                    # member declaration is never emitted (see base.py
                    # ``_dead_ta_indices`` / emit_top.py member-decl guard), so
                    # binding a LIVE bare property read to one references an
                    # undeclared member. Before dead sites were skipped, a live
                    # ``ta.vwap`` (top-level + inside request.security) resolved
                    # to dead ``f5``'s first-in-order ``_ta_vwap_10`` and emitted
                    # ``use of undeclared identifier '_ta_vwap_10'``. A live read
                    # must bind to a live site.
                    # The read's OWN site first (the analyzer keys the
                    # synthetic call-site on this MemberAccess node), so two
                    # bare reads are two sites, each advanced once per bar;
                    # the first-live-site scan below stays as the fallback.
                    _own = self._get_ta_site(node)
                    _candidates = (
                        [(self._ta_index_by_site_id.get(id(_own)), _own)]
                        if _own is not None else []
                    ) + list(enumerate(self.ctx.ta_call_sites))
                    for _i, site in _candidates:
                        if _i is None or _i in self._dead_ta_indices:
                            continue
                        if site.member_name.startswith(f"_ta_{node.member}_"):
                            return self._ta_variable_cpp(node.member, site)
                    # No registered call site for this TA property read —
                    # the old fallback emitted std::string("<name>"), a
                    # silent type mismatch. Reject loudly instead.
                    self._codegen_error(
                        node,
                        f"ta.{node.member} property read could not be bound "
                        f"to a TA call site.",
                        hint=f"Use the function form ta.{node.member}(...) "
                             f"instead of the bare property read.",
                    )
                # Any other bare ta.<member> property read (e.g. ``x = ta.rsi``
                # without parentheses) has no value to bind — Pine v6 only
                # defines property forms for tr/obv/accdist/nvi/pvi/pvt/wad/
                # wvad/iii/vwap. The old fallthrough emitted
                # ``std::string("<member>")``. Reject loudly.
                self._codegen_error(
                    node,
                    f"ta.{node.member} is not readable as a bare property in "
                    f"PineForge.",
                    hint=f"Call the function form ta.{node.member}(...) with "
                         f"its arguments instead.",
                )
            if ns == "chart":
                # PineForge batch engine always runs on standard OHLCV bars.
                if node.member == "is_standard":
                    return "true"
                # All non-standard chart types are false in batch mode.
                if node.member in ("is_heikinashi", "is_kagi", "is_linebreak",
                                   "is_pnf", "is_range", "is_renko"):
                    return "false"
                # Cosmetic / chart-only reads with no batch-mode value (theme
                # colors, viewport bar times). The support checker warns on
                # these (COSMETIC_MEMBERS); emit a default (transparent black
                # for theme colors, epoch 0 for viewport times).
                if node.member in ("fg_color", "bg_color",
                                   "left_visible_bar_time",
                                   "right_visible_bar_time"):
                    return "0"
            if ns == "timeframe":
                if node.member == "period":
                    return self._period_cpp(node, "script_tf_")
                if node.member == "main_period":
                    return self._period_cpp(node, "main_period()")
                if node.member == "multiplier":
                    return 'tf_multiplier(script_tf_)'
                if node.member == "isintraday":
                    return 'tf_is_intraday(script_tf_)'
                if node.member == "isminutes":
                    return '(tf_is_intraday(script_tf_) && !tf_is_seconds(script_tf_))'
                if node.member == "isdaily":
                    return 'tf_is_daily(script_tf_)'
                if node.member == "isweekly":
                    return 'tf_is_weekly(script_tf_)'
                if node.member == "ismonthly":
                    return 'tf_is_monthly(script_tf_)'
                if node.member == "isdwm":
                    return '(tf_is_daily(script_tf_) || tf_is_weekly(script_tf_) || tf_is_monthly(script_tf_))'
                if node.member == "isseconds":
                    return 'tf_is_seconds(script_tf_)'
                if node.member == "in_seconds":
                    return 'tf_to_seconds(script_tf_)'
                if node.member == "isticks":
                    # Batch engine does not support tick-resolution data.
                    return "false"
                self._refuse_unknown_member(node, "PF-E5036")
            stream_read = STREAM_MEMBERS.get((ns, node.member))
            if stream_read is not None:
                self._order_shape_host_reads.add("stream_is_realtime")
                return stream_read
            if ns == "barstate":
                if node.member == "isfirst":
                    return "(bar_index_ == 0)"
                if node.member == "islast":
                    self._order_shape_host_reads.add("barstate_islast_")
                    return "barstate_islast_"
                if node.member == "isnew":
                    return "is_first_tick()"
                if node.member == "isconfirmed":
                    return "is_last_tick_"
                if node.member == "islastconfirmedhistory":
                    # The last bar of a backtest or of a warmup. barstate_islast_ is false on the
                    # latter, because another bar follows it, and true on every new bar.
                    self._order_shape_host_reads.update((
                        "barstate_islast_", "stream_is_realtime", "stream_warmup_mode_",
                        "pine_bar_index", "pine_last_bar_index"))
                    return ("(barstate_islast_ ? !stream_is_realtime() : "
                            "stream_warmup_mode_ && pine_bar_index() == pine_last_bar_index())")
            if ns == "session":
                # session.isfirstbar / islastbar mark the chart's session day,
                # which the engine widens by the pre- and post-market bars an
                # extended-hours chart holds, and session.isfirstbar_regular /
                # islastbar_regular the regular session's day: the host's
                # session_is*bar_ and session_is*bar_regular_ facts
                # (tests/test_e2e_session_ismarket.py). The host answers every
                # flag for the bar that is read: the chart's bar, or in a
                # request the requested bar.
                if node.member in ("ismarket", "ispremarket", "ispostmarket"):
                    # session_ismarket_ reads a bar at its interval's first
                    # eligible instant, so a bar that opens in a break and
                    # holds the reopen is in market, as TradingView's TSE:7203
                    # and CBOT:ZC1! 60-minute tapes flag it, and a D/W/M bar is
                    # (tests/test_e2e_session_windows.py).
                    self._order_shape_host_reads.add("session_ismarket_")
                    if node.member == "ismarket":
                        return "session_ismarket_"
                    # A bar in market is in neither extended session; off it,
                    # the engine's windows decide.
                    args = "(syminfo_.session, syminfo_.timezone, current_bar_.timestamp)"
                    # The three literal members above close this callee set.
                    predicate = f"pine_session_{node.member}{args}"
                    return f"(!session_ismarket_ && {predicate})"
                if node.member == "isfirstbar":
                    self._order_shape_host_reads.add("session_isfirstbar_")
                    return "session_isfirstbar_"
                if node.member == "islastbar":
                    self._order_shape_host_reads.add("session_islastbar_")
                    return "session_islastbar_"
                if node.member == "isfirstbar_regular":
                    self._order_shape_host_reads.add("session_isfirstbar_regular_")
                    return "session_isfirstbar_regular_"
                if node.member == "islastbar_regular":
                    self._order_shape_host_reads.add("session_islastbar_regular_")
                    return "session_islastbar_regular_"
            if ns == "syminfo":
                if node.member == "main_tickerid" and self._chart_tickerid_member:
                    return f"this->{self._chart_tickerid_member}"
                _syminfo = SYMINFO_MEMBER_MAP.get(node.member)
                if node.member == "tickerid":
                    return self._ticker_id_here(_syminfo)
                if _syminfo is not None:
                    return _syminfo
                # The support checker refuses a syminfo.* member outside
                # SUPPORTED_SYMINFO (== frozenset(SYMINFO_MEMBER_MAP)) with
                # the same code; without that check the emitter refuses it.
                self._codegen_error(expr_start(node), *render_diagnostic(
                    "PF-E1081", {"member": node.member}))
            if ns == "color" and node.member in COLOR_CONST_MAP:
                return COLOR_CONST_MAP[node.member]

        # Handle nested member access: strategy.opentrades.capital_held,
        # strategy.closedtrades.profit(), etc.
        if isinstance(node.object, MemberAccess):
            if isinstance(node.object.object, Identifier):
                outer_ns = ValueBindings.namespace_name(node.object.object)
                if outer_ns == "strategy":
                    sub = node.object.member
                    if sub == "opentrades" and node.member == "capital_held":
                        return "open_trades_capital_held()"
                    if sub == "closedtrades" and node.member == "first_index":
                        # The oldest trade that the list still holds. The host
                        # never cuts the list: it frees rows early only when no
                        # emitted code reads one (_settle_trade_history_policy).
                        return "0"
                    if sub in ("opentrades", "closedtrades"):
                        self._refuse_unknown_field(node)
                    self._refuse_unknown_member(node)

        # Enum member access: EnumName.Member -> named int constant (matches emitted const)
        if ns in self._enum_defs and node.member in self._enum_defs[ns]:
            return f"{self._safe_name(ns)}_{self._safe_name(node.member)}"

        # Everything that a namespace or an enum has was read above. What it
        # lacks has no value, so there is none to write into the program.
        # ``close`` and ``dayofweek`` are values themselves: they lack a field.
        if ns in BAR_FIELDS or ns in BAR_BUILTINS:
            self._refuse_unknown_field(node)
        if ns in BUILTIN_NAMESPACES or ns in self._enum_defs:
            self._refuse_unknown_member(node)

        # No record field matched. Only chart.point exposes raw host fields here.
        obj = self._visit_expr(node.object)
        if isinstance(node.object, Identifier):
            name = node.object.name
            sym = self.ctx.symbols.resolve(name)
            if (
                ns is None or sym is not None
                or name in self._var_names
                or name in self._current_loop_vars
                or name in self._current_func_param_types
                or name in self._current_func_locals
                or name in self._udt_var_types
            ):
                # A member the codegen has no lowering for.  A user type's
                # field is a real C++ member (chart.point keeps its fields
                # this way); a builtin-backed receiver has no Pine member, so
                # writing the name raw would read arbitrary C++ state.
                if self._is_point_field(node):
                    return self._point_field(node, obj)
                # The name of an object that a request can't hand over has no type.
                self.settle_requested_objects(for_good=True)
                full = f"{name}.{node.member}"
                self._codegen_error(
                    node,
                    f"{full}(...) is not implemented in PineForge runtime.",
                )
            if name not in self.ctx.series_vars:
                # The name of a type or a function, which has no members.
                self._refuse_unknown_member(node)
        if self._is_point_field(node):
            return self._point_field(node, obj)
        full = f"{node.member}"
        self._codegen_error(
            node,
            f"{full}(...) is not implemented in PineForge runtime.",
        )

    def _inline_scalar_value(self, node):
        """The literal used for a scalar read, or None for a storage read."""
        literal, _ = self._scalar_read_values(node)
        return literal

    def _operand_na_kind(self, node, cpp_type: str) -> str | None:
        """Classify a relational operand by the ``na`` sentinel it can carry.

        Returns:

        * ``"int"``   — an ``int``/``int64_t`` expression that can hold the
          ``INT_MIN`` sentinel. Because that sentinel is a *finite* very-negative
          integer (not NaN), naive C++ diverges from Pine's falsy-on-na rule for
          EVERY relational — ordered (``<`` ``>`` ``<=`` ``>=``) and equality
          (``==`` ``!=``) alike.
        * ``"float"`` — a ``double`` expression that can hold NaN. The float
          comparator handles both its missingness and its equality band.
        * ``None``     — provably not na (numeric/bool literal, inlined
          compile-time constant) or a non-scalar type with no ``is_na`` overload;
          the naive emission is already correct.
        """
        if cpp_type not in _NA_SCALAR_CPP:
            return None
        # Literals are never na.
        if isinstance(node, (NumberLiteral, BoolLiteral)):
            return None
        # A bare ``na`` lowers to ``na<double>()`` — a real NaN, i.e. it IS na.
        if self._is_na_expr(node):
            return "float"
        if self._is_fixed_number(node):
            return None
        return "int" if cpp_type in ("int", "int64_t") else "float"

    @staticmethod
    def _emit_na_relational(op: str, left: str, right: str, asked: str) -> str:
        """Compare operands inferred as integers, evaluating each once.

        ``asked`` is what ``_missing_questions`` writes: a comparison with a
        missing number is false, ``!=`` too.
        """
        return (f"([&]{{ auto _pna_l = ({left}); auto _pna_r = ({right}); "
                f"return {asked}(_pna_l {op} _pna_r); }}())")

    @staticmethod
    def _emit_float_relational(op: str, left: str, right: str, asked: str,
                               infinities_tie: bool) -> str:
        """Emit Pine's na-aware float comparator with its fixed equality band.

        Evaluate each operand once. A difference of at most ``1e-10`` counts
        as equal and suppresses strict ordering. The difference alone answers
        nearly everything. It has the sign of the comparison; beside a NaN it
        is NaN, and every comparison with it is false; beside an infinity, and
        where it overflows, it is infinite and so outside the band. Asked apart:

        - Two infinities of one sign have no difference. They tie, so ``<=``
          and ``>=`` hold. A number that is written out isn't infinite, and
          neither is one of an integer type (``infinities_tie``).
        - ``==`` and ``!=`` require finite operands. A finite difference shows
          that both are.
        - A missing whole number is an ordinary number as a double (``asked``).
        """
        difference = "static_cast<double>(_pna_l) - static_cast<double>(_pna_r)"
        band = repr(constant_fold.PINE_FLOAT_COMPARISON_BAND)
        tie = (" || (std::is_same_v<decltype(_pna_l), decltype(_pna_r)> && _pna_l == _pna_r)"
               if infinities_tie else "")
        compare = {
            "==": f"std::fabs({difference}) <= {band}",
            "!=": f"std::fabs({difference}) > {band} && (std::isfinite({difference}) || "
                  "(std::isfinite(static_cast<double>(_pna_l)) && "
                  "std::isfinite(static_cast<double>(_pna_r))))",
            "<": f"{difference} < -{band}",
            ">": f"{difference} > {band}",
            "<=": f"({difference} <= {band}{tie})",
            ">=": f"({difference} >= -{band}{tie})",
        }[op]
        return (f"([&]{{ auto _pna_l = ({left}); auto _pna_r = ({right}); "
                f"return {asked}{compare}; }}())")

    def _missing_questions(self, op: str, wrapper: str, sides, written,
                           operand_is_double) -> str:
        """What a comparison asks before it compares: whether a whole number is missing.

        C++ takes the mark of a missing whole number for a number. A missing
        float is a NaN, with which every comparison of doubles is false, so
        the question goes by the C++ type and costs a float nothing. Only
        ``==`` and ``!=`` of two whole numbers ask a double as well: an
        infinity counts as missing there. ``written`` says which side is a
        number written out, which is never missing.
        """
        # A requested evaluator may substitute a value of a different C++ type.
        is_double = operand_is_double or self._emitted_value_is_double
        by_type = (comparison_has_double_operand(*sides, is_double)
                   if op in self.NONFINITE_INT_ORDERING_OPS else wrapper == "float")
        question = ("!(std::is_integral_v<decltype({0})> && is_na({0})) && " if by_type
                    else "!is_na({0}) && ")
        return "".join(question.format(name) for name, is_there
                       in zip(("_pna_l", "_pna_r"), written) if not is_there)

    def _relational_wrapper(self, op: str, left_node, right_node) -> str | None:
        """The wrapper ``_lower_relational`` gives a relational: ``"float"``
        (the fixed-band comparator), ``"int"`` (the KI-71 na comparator) or
        None (the plain C++ operator). Both wrappers bind each operand once,
        the left one first."""
        if op in _RELATIONAL_OPS:
            lt = self._infer_type(left_node)
            rt = self._infer_type(right_node)
            if uses_float_comparator(lt, rt):
                return "float"
            if lt in _NA_SCALAR_CPP and rt in _NA_SCALAR_CPP:
                lk = self._operand_na_kind(left_node, lt)
                rk = self._operand_na_kind(right_node, rt)
                if "int" in (lk, rk):
                    return "int"
        return None

    def _lower_relational(self, op: str, left_node, right_node,
                          left_cpp: str, right_cpp: str, *, operand_is_double=None) -> str:
        """Lower a Pine relational with Pine's na and float-precision rules.

        Shared by ``_visit_binop`` and the ``request.security`` expression
        builder so EVERY relational emission site honours Pine's rules. Any
        numeric comparison involving an inferred float gets the fixed-band
        wrapper for all six operators. Pure integer comparisons get the smaller
        KI-71 wrapper only when an operand can carry the INT_MIN ``na`` sentinel.
        A bool that C++ keeps as a number is compared as the bool that it is.
        Non-relational operators and nonnumeric operands fall through unchanged.
        """
        if op in ("==", "!=") and self._compares_a_bool_kept_as_number(left_node, right_node):
            return (f"({self._coerce_bool_expr(left_cpp, left_node)} {op} "
                    f"{self._coerce_bool_expr(right_cpp, right_node)})")
        wrapper = self._relational_wrapper(op, left_node, right_node)
        if wrapper is None:
            if op in ("==", "!="):
                left_cpp, right_cpp = compared_text(left_cpp), compared_text(right_cpp)
            return f"({left_cpp} {op} {right_cpp})"
        written = cpp_is_number(left_cpp), cpp_is_number(right_cpp)
        asked = self._missing_questions(
            op, wrapper, (left_node, right_node), written, operand_is_double)
        if wrapper == "float":
            return self._emit_float_relational(op, left_cpp, right_cpp, asked, not any(written))
        return self._emit_na_relational(op, left_cpp, right_cpp, asked)

    def _takes_arm(self, value, arm, kept: str, written: str, plain: str) -> str:
        """The C++ that asks whether a ``switch`` takes ``arm`` for ``value``,
        which are ``written`` and ``kept`` in C++.

        Two numbers of which one can have a fraction are compared as in ``==``:
        TradingView takes the arm 0.3 for 0.1 + 0.2 (recorded). Any other two
        values are equal or not, never nearly, and ``plain`` compares them."""
        if self._relational_wrapper("==", value, arm) != "float":
            return plain
        owner = self._func_info_map.get(getattr(self, "_active_func_name", "") or "")
        if getattr(self, "_numbers_are_planned", False) and not any(
                self._can_be(self._FRACTION, side, owner) for side in (value, arm)):
            return plain
        return self._lower_relational("==", value, arm, kept, written)

    # TradingView compares line and label references by identity with == and
    # !=, including na references (tests/fixtures/udt_history_tv/udth_line_eq.pine).
    # Other drawing and user-defined object types give CE10123.
    _IDENTITY_COMPARED_REFERENCES = frozenset({"line", "label"})

    def _reference_operand_kind(self, operand) -> str | None:
        """The type of a user-defined object or drawing reference operand
        (``Cell``, ``box``, ``chart.point``, ...), else None."""
        spec = self._type_spec_from_expr(operand)
        if spec is None or spec.kind != "udt" or not spec.name:
            return None
        if spec.name not in DRAWING_TYPE_TO_CPP and spec.name not in self._udt_defs:
            return None
        if self._infer_type(operand) in (
                "double", "int", "int64_t", "bool", "std::string"):
            return None
        return spec.name

    def _reference_equality_cpp(self, node: BinOp) -> str | None:
        """``==`` / ``!=`` with a reference operand: a line or a label equals
        the same line or label, na included (TradingView compares their
        references; a deleted drawing keeps its own), the handles' ids here.
        TradingView refuses the comparison of any other object or drawing
        (CE10123) and of a reference with na (CE10187), which never compiled
        here either."""
        kinds = (self._reference_operand_kind(node.left),
                 self._reference_operand_kind(node.right))
        if kinds == (None, None):
            return None
        other = node.right if kinds[0] is not None else node.left
        kind = kinds[0] or kinds[1]
        if isinstance(other, NaLiteral) or (
                isinstance(other, Identifier) and other.name == "na"):
            self._codegen_error(
                node,
                f"{node.op} na on a {kind} reference: TradingView refuses a "
                "comparison with na (CE10187: \"Cannot compare a value to "
                "\\\"na\\\" directly\").",
                hint="Test the reference with na(...).",
            )
        if kinds[0] != kinds[1] or kind not in self._IDENTITY_COMPARED_REFERENCES:
            self._codegen_error(
                node,
                f"{node.op} on a {kind} reference: TradingView compares only "
                "line and label references (CE10123: \"Cannot call "
                f"'operator {node.op}'\" with an argument of the {kind} type).",
                hint="Compare the fields or getter values the objects hold, "
                     "or test na(...).",
            )
        left = self._visit_expr(node.left)
        right = self._visit_expr(node.right)
        return self._left_operand_first(
            node, left, right,
            lambda left, right: f"(({left}).id {node.op} ({right}).id)")

    def _visit_binop(self, node: BinOp) -> str:
        if node.op in ("==", "!=") and not is_long_chain(node):
            identity = self._reference_equality_cpp(node)
            if identity is not None:
                return identity
        # C++ ``int`` literal arithmetic would wrap an int-literal-only
        # ``+ - *`` tree whose value leaves int32 (``90 * 24 * 60 * 60 * 1000``
        # = 7 776 000 000). Fold it here and spell the value as a 64-bit
        # literal or a double. In-range trees are emitted as before.
        folded = self._rewritten_int_literal(node)
        if folded is not None:
            return (str(float(folded)) if self._emitted_value_is_double(node)
                    else f"static_cast<int64_t>({folded}LL)")
        if is_long_chain(node) and (
                node.op in _RELATIONAL_OPS
                or self._infer_type(node) == "double" and self._emitted_value_is_double(node)):
            return self._long_chain_cpp(
                node, self._visit_binop_operand, self._coerce_double_slot, self._binop_cpp)
        left = self._visit_binop_operand(node.left, node.op, node.right)
        right = self._visit_binop_operand(node.right, node.op, node.left)
        return self._binop_cpp(node, left, right)

    @staticmethod
    def _long_chain_cpp(node: BinOp, render, to_double, join) -> str:
        """A long chain of arithmetic or comparisons, one step at a time.

        A bracket for each operator would pass the compiler's limit.
        ``render(operand, operator, other)`` gives an
        operand's C++, ``to_double(cpp, operand)`` its value as a double and
        ``join(operation, left, right)`` the C++ of one operation. The chart
        and the ``request.security`` expression builder share this."""
        (_, first), *rest = chain_operands(node)
        if node.op in _RELATIONAL_OPS:
            # Render the original first pair with its own comparison rules
            # (numbers, references, ...). Each step after that sees a bool.
            pair = node
            while is_chain_part(pair.left):
                pair = pair.left
            kind, total = "bool", BoolLiteral()
            initial = render(pair, pair.op, total)
            rest = rest[1:]
        else:
            # The literal tells the lowering the type of the running value.
            kind, total = "double", NumberLiteral(value=0.5)
            initial = to_double(render(first, rest[0][0], total), first)
        steps = [f"{kind} _pf_chain = {initial};"]
        for op, operand in rest:
            step = BinOp(left=total, op=op, right=operand, loc=node.loc,
                         annotations=node.annotations)
            steps.append(
                f"_pf_chain = {join(step, '_pf_chain', render(operand, op, total))};")
        return f"([&]() -> {kind} {{ {' '.join(steps)} return _pf_chain; }}())"

    def _binop_cpp(self, node: BinOp, left: str, right: str) -> str:
        """The C++ of one operation over its rendered operands."""
        if self._security_joins_wide_sum(node):
            return self._security_binop_cpp(node, left, right, self._security_names)
        if (self._int_operation_is_double(node)
                and not any(map(self._double_in_cpp, (node.left, node.right)))):
            return self._left_operand_first(
                node, left, right,
                lambda left, right: self._wide_value_arithmetic_cpp(node, left, right),
            )

        def lower(left: str, right: str) -> str:
            left = self._wide_int_operand(node, left, right, self._double_in_cpp)
            return self._lower_binop(node, left, right)

        return self._left_operand_first(node, left, right, lower)

    def _visit_binop_operand(self, operand, op: str, other) -> str:
        """Render an operand, using its peer to type a missing value."""
        if self._is_na_expr(operand):
            other_cpp_type = self._infer_type(other)
            if op == "+" and other_cpp_type == "std::string":
                # String concatenation formats numeric na as "nan".
                return self._visit_expr(operand)
            if other_cpp_type in ("int", "int64_t"):
                # A numeric peer does not prove an integer type for bare na.
                # Arithmetic and float comparisons need the floating NaN.
                other_cpp_type = "double"
            return self._visit_rhs_value(
                operand,
                target_cpp_type=other_cpp_type,
            )
        if (isinstance(operand, Ternary)
                and self._selection_contains_na(operand)
                and op in ("+", "-", "*", "/", "%")
                and (op in ("/", "%") or self._infer_type(other) == "double")):
            return self._visit_rhs_value(operand, target_cpp_type="double")
        return self._visit_expr(operand)

    def _left_operand_first(self, node: BinOp, left: str, right: str, lower) -> str:
        """``lower(left, right)``: the C++ of ``node`` over its rendered
        operands, with the left one evaluated first when
        ``_binop_operands_need_order(node)``.

        Pine evaluates the left operand first. C++ leaves the order of the
        operands of + - * / % and of an overloaded operator (std::string's
        + and ==, std::fmod's arguments) unspecified; GCC on x86-64 evaluates
        std::string's operator+ right operand first. Bind the left operand's
        value (a bool as bool: a std::vector<bool> element reads through a
        proxy), then evaluate the right operand. Shared by ``_visit_binop``
        and the ``request.security`` expression builder."""
        if not self._binop_operands_need_order(node):
            return lower(left, right)
        occupied = f"{left}\n{right}"
        counter = getattr(self, "_binop_lhs_counter", 0)
        while True:
            token = f"__pf_binop_lhs_{counter}"
            counter += 1
            if token not in occupied:
                break
        self._binop_lhs_counter = counter
        decl = "bool" if self._infer_type(node.left) == "bool" else "auto"
        return f"[&]{{ {decl} {token} = ({left}); return {lower(token, right)}; }}()"

    def _binop_operands_need_order(self, node: BinOp) -> bool:
        """Whether the C++ of ``node`` must evaluate its left operand first:
        one operand has an effect (``_expr_has_ordered_effect``) the other
        one can observe (it is not ``_binop_operand_is_order_free``), and the
        lowering does not already order them (``&&`` / ``||`` and the
        relational wrappers do)."""
        if node.op in ("and", "or"):
            return False
        if not (
            (self._expr_has_ordered_effect(node.left)
             and not self._binop_operand_is_order_free(node.right))
            or (self._expr_has_ordered_effect(node.right)
                and not self._binop_operand_is_order_free(node.left))
        ):
            return False
        return self._relational_wrapper(node.op, node.left, node.right) is None

    def _binop_operand_is_order_free(self, node) -> bool:
        """Whether no effect of the other operand can change ``node``'s value:
        a literal, a variable (a Pine function cannot assign a script
        variable, and no collection is an operand of a binary operator), or a
        ``str.*`` / ``math.*`` / ``color.*`` / ``ta.*`` call, ``nz`` / ``na``
        / a cast, or a unary, binary or conditional operation over such
        operands (a TA call's state is its call site's own)."""
        pending = [node]
        while pending:
            current = pending.pop()
            if isinstance(current, (*_ORDER_FREE_LITERALS, Identifier)):
                continue
            if isinstance(current, UnaryOp):
                pending.append(current.operand)
            elif isinstance(current, BinOp):
                pending.extend((current.left, current.right))
            elif isinstance(current, Ternary):
                pending.extend(
                    (current.condition, current.true_val, current.false_val)
                )
            elif isinstance(current, FuncCall) and self._call_is_order_free(current):
                pending.extend(current.args)
                pending.extend(current.kwargs.values())
            else:
                return False
        return True

    def _call_is_order_free(self, node: FuncCall) -> bool:
        name, namespace = self._effect_builtin_callee(node)
        return (namespace in _ORDER_FREE_CALL_NAMESPACES
                or namespace is None and name in _ORDER_FREE_CALLS)

    def _expr_has_ordered_effect(self, node, *, tables: bool = True) -> bool:
        """Whether evaluating ``node`` changes what another operand of the same
        expression can read, or does something whose order is observable: it
        mutates an array, map or matrix (``COLLECTION_MUTATING_METHODS``),
        creates, changes or deletes a drawing, places or cancels an order,
        writes a log line or an alert, stops the script, or calls a user
        function or method that does one of these or assigns a UDT field.

        TA state and ``var`` state belong to their own call site and
        ``math.random`` draws from its call site's own stream, so none of
        them is such an effect. Outside the drawing checks a user method
        follows the declaration bound at its call site, even when walking
        a body outside its lexical scope.

        A table has no C++ representation: with ``tables`` false a call on
        one is no effect, only what its receiver and arguments do is.

        The walk is iterative (it adds no recursion depth to the visitor
        that asks) and reuses the answer of every expression asked before:
        an operator chain asks each of its operands once."""
        memos = getattr(self, "_ordered_effect_memo", None)
        if memos is None:
            memos = self._ordered_effect_memo = {True: {}, False: {}}
        memo = memos[tables]
        hit = memo.get(id(node))
        if hit is not None and hit[0] is node:
            return hit[1]
        result = False
        pending = [node]
        while pending:
            current = pending.pop()
            hit = memo.get(id(current))
            if hit is not None and hit[0] is current:
                if hit[1]:
                    result = True
                    break
                continue
            if (isinstance(current, FuncCall)
                    and self._call_has_ordered_effect(current, tables=tables)) or (
                    isinstance(current, Assignment)
                    and isinstance(current.target, MemberAccess)):
                result = True
                break
            pending.extend(_ast_children(current))
        memo[id(node)] = (node, result)
        return result

    def _call_has_ordered_effect(self, node: FuncCall, *, tables: bool = True) -> bool:
        """The call itself (not its arguments) is an ordered effect."""
        callee = node.callee
        if isinstance(callee, Identifier):
            if callee.name in self._func_info_map:
                return self._callable_has_ordered_effect(callee.name, tables=tables)
            return callee.name == "alert"
        if not isinstance(callee, MemberAccess):
            return False
        member = callee.member
        owner = callee.object
        if not tables and self._is_table_call(node):
            return self._changes_tables(node)
        # A script method can shadow a built-in. Its body decides whether
        # it writes, even when this walk is outside the receiver's scope.
        methods = self._wide_method_call_bindings().get(id(node))
        if methods:
            return any(self._callable_has_ordered_effect(info.name, tables=tables)
                       for info, _ in methods)
        _, namespace = self._effect_builtin_callee(node)
        if (namespace, member) in _ORDERED_EFFECT_CALLS:
            return True
        if (isinstance(owner, MemberAccess) and owner.member == "risk"
                and ValueBindings.namespace_name(owner.object) == "strategy"):
            return True
        if (member.startswith(("set_", "cell_set_"))
                or member in _DRAWING_EFFECT_METHODS):
            return True
        if not member.startswith("get_"):
            # Both line.copy(mark) and mark.copy() add a line to line.all.
            # A getter can supply the receiver without a written declaration.
            kind = ValueBindings.receiver_type(owner) or namespace
            if kind is None and member in ALL_DRAWING_METHODS:
                kind = self._drawing_type_called(callee)
            if kind in _DRAWING_EFFECT_NAMESPACES:
                return True
        return member in COLLECTION_MUTATING_METHODS

    def _callable_has_ordered_effect(self, key: str, *, tables: bool = True) -> bool:
        """Whether a user function or method's body has an ordered effect."""
        memos = getattr(self, "_callable_effect_memo", None)
        if memos is None:
            memos = self._callable_effect_memo = {True: {}, False: {}}
        memo = memos[tables]
        if key not in memo:
            memo[key] = False  # while its body is walked
            func_node = getattr(self._func_info_map.get(key), "node", None)
            memo[key] = func_node is not None and any(
                self._expr_has_ordered_effect(stmt, tables=tables)
                for stmt in func_node.body
            )
        return memo[key]

    def _changes_each_time(self, node) -> bool:
        """Whether working ``node`` out once more on the same bar changes
        something. That is an ordered effect (``_call_has_ordered_effect``)
        or a step of what one of its own calls keeps: a ``var`` that a script
        function writes, the numbers of ``math.random``, an indicator that
        counts every call. What a request asks for is left out, since the
        request has a count of its own."""
        pending = [node]
        followed = set()
        while pending:
            part = pending.pop()
            if chart_turn_of(part) is not None:
                continue
            if isinstance(part, FuncCall):
                settled = self._wide_callable_args(part)
                for info, _bound in settled or self._possible_callable_args(part):
                    if info.name not in followed:
                        followed.add(info.name)
                        pending.extend(info.node.body)
                site = self._get_ta_site(part)
                if not settled and (
                        self._call_has_ordered_effect(part, tables=False)
                        or self._effect_builtin_callee(part) == ("random", "math")
                        or site is not None
                        and site.class_name in self._TA_COUNTS_EVERY_CALL_CLASSES):
                    return True
            elif (isinstance(part, Assignment) and isinstance(part.target, MemberAccess)
                    or isinstance(part, VarDecl) and (part.is_var or part.is_varip)
                    and (id(part), part.name) in self._writes_by_decl):
                return True
            pending.extend(self._security_dependency_children(part))
        return False

    @staticmethod
    def _is_table_call(node) -> bool:
        """Whether ``node`` calls a method of a table or a function of the
        ``table`` namespace, one that Pine has. Such a call has no C++ value."""
        return (isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
                and f"table.{node.callee.member}" in sigs.DISPLAY_FUNCTIONS
                and ValueBindings.is_table_receiver(node.callee.object))

    def _makes_table(self, node) -> bool:
        """Whether ``node`` is ``table.new(...)``, the one call of a table that
        gives a value in Pine."""
        return self._is_table_call(node) and node.callee.member == "new"

    def _changes_tables(self, node) -> bool:
        """For a table call, whether the script sees its effect on handles."""
        return node.callee.member in TABLE_CHANGES and self._observed_table_types is not None

    def _parts_need_order(self, parts) -> bool:
        """Whether the ``parts`` of a call or a tuple must be worked out one
        after the other, as Pine does: one of them has an effect
        (``_expr_has_ordered_effect``) that another one can see
        (``_part_is_order_free``). C++ leaves the order of a call's arguments
        open. Every place that emits such parts asks this one question."""
        seeing = [part for part in parts
                  if part is not None and not self._part_is_order_free(part)]
        return len(seeing) > 1 and any(
            self._expr_has_ordered_effect(part) for part in seeing)

    def _part_is_order_free(self, node) -> bool:
        """``_binop_operand_is_order_free`` for a part of a call or a tuple:
        whether no effect of another part can change what ``node`` gives.

        It takes in more than an operand's test does: a member of a built-in
        namespace, a value of an enum, the past of a plain variable, a pure
        built-in call, and a call of a script function that neither has an
        effect nor reads what one changes. A variable's own field that holds
        an array, a map or a matrix is passed as the thing itself, so there is
        nothing to read early."""
        if (isinstance(node, MemberAccess) and isinstance(node.object, Identifier)
                and drawing_all_kind(node) is None and self._is_collection(node)):
            return True
        return not self._sees_effects(node, {})

    def _sees_effects(self, node, specs) -> bool:
        """Whether ``node`` has an effect or reads what one can change: a
        field of an object, an array, a map, a matrix, a drawing or the list
        of all drawings. ``specs`` types the names of the callable ``node``
        belongs to.

        Iterative, and it keeps the answer for every node of a tree that sees
        nothing: nested calls ask for each of their parts."""
        memo = getattr(self, "_sees_effects_memo", None)
        if memo is None:
            memo = self._sees_effects_memo = {}
        hit = memo.get(id(node))
        if hit is not None and hit[0] is node:
            return hit[1]
        pending = [node]
        walked = []
        while pending:
            current = pending.pop()
            hit = memo.get(id(current))
            if hit is not None and hit[0] is current:
                if hit[1]:
                    break
                continue
            walked.append(current)
            if isinstance(current, FuncCall):
                if self._call_sees_effects(current, specs):
                    break
                pending.extend(current.args)
                pending.extend(current.kwargs.values())
                if (isinstance(current.callee, MemberAccess)
                        and not self._names_a_namespace(current.callee.object)):
                    pending.append(current.callee.object)
            elif isinstance(current, MemberAccess):
                if not self._names_a_namespace(current):
                    break
            elif isinstance(current, ForInStmt) or (
                    isinstance(current, Subscript)
                    and (history_annotation(current) is not None
                         or self._is_collection(current.object, specs))):
                break
            else:
                pending.extend(_ast_children(current))
        else:
            memo.update((id(seen), (seen, False)) for seen in walked)
            return False
        memo[id(node)] = (node, True)
        return True

    def _call_sees_effects(self, node: FuncCall, specs) -> bool:
        """The call itself (not its arguments) has an effect or sees one."""
        if self._call_has_ordered_effect(node):
            return True
        callee = node.callee
        if isinstance(callee, Identifier):
            if callee.name in self._func_info_map:
                return self._callable_sees_effects(callee.name)
            if callee.name == "na" and self._observed_table_types is not None:
                # Another argument can displace the table without writing
                # the variable that holds its numeric handle.
                arg = node.args[0] if node.args else node.kwargs.get("x")
                if self._observed_table_types.type_of(arg) == "table":
                    return True
        elif not isinstance(callee, MemberAccess):
            return True
        else:
            methods = self._wide_method_call_bindings().get(id(node))
            if methods:
                return any(self._callable_sees_effects(info.name) for info, _ in methods)
            if callee.member == "copy" or not self._names_a_namespace(callee.object):
                return True
            _, namespace = self._effect_builtin_callee(node)
            if callee.member == "from" or callee.member.startswith(("new", "from_")):
                # A new object keeps what it is given.
                return False
            if namespace in ("array", "map", "matrix", *_DRAWING_EFFECT_NAMESPACES):
                return True
        # ``str.tostring(a)`` prints a whole array, ``na(l)`` asks for a drawing.
        return any(self._is_collection(arg, specs, drawings=True)
                   for arg in (*node.args, *node.kwargs.values()))

    def _callable_sees_effects(self, key: str) -> bool:
        """Whether a script function or method's body has an effect or reads
        what one can change."""
        memo = getattr(self, "_callable_sees_memo", None)
        if memo is None:
            memo = self._callable_sees_memo = {}
        if key not in memo:
            memo[key] = False  # while its body is walked
            info = self._func_info_map.get(key)
            func_node = getattr(info, "node", None)
            if func_node is not None:
                specs = dict(zip(func_node.params, info.param_type_specs or ()))
                specs.update(self._func_collection_types.get(info.name, {}))
                memo[key] = any(self._sees_effects(stmt, specs) for stmt in func_node.body)
        return memo[key]

    def _names_a_namespace(self, node) -> bool:
        """``strategy``, ``strategy.opentrades``, an enum or a type, and their
        members: names, not values a script can change. ``line.all`` is an
        array of the lines that stand when it is read."""
        while isinstance(node, MemberAccess):
            if drawing_all_kind(node) is not None:
                return False
            node = node.object
        name = ValueBindings.namespace_name(node)
        return name is not None and (
            name in _BUILTIN_NAMESPACE_NAMES or name == "log"
            or name in self._enum_defs or name in self._udt_defs)

    def _is_collection(self, node, specs=None, *, drawings: bool = False) -> bool:
        """``node`` is an array, a map or a matrix, or with ``drawings`` a
        drawing."""
        spec = self._map_effect_type_spec(node, specs or {})
        return spec is not None and (
            spec.kind in ("array", "map", "matrix")
            or drawings and spec.kind == "udt" and spec.name in DRAWING_TYPE_TO_CPP)

    def _ordered_part_decl(self, node) -> str:
        """How a part that is worked out ahead of its call is held. A value is
        copied, because a later part can change the element or the field it was
        read from (a bool as bool: a std::vector<bool> element is a proxy). An
        array, a map or a matrix stays the thing itself. What another part
        cannot change, and what a script function or a constructor has just
        made, needs no copy."""
        if self._part_is_order_free(node) or self._is_collection(node):
            return "auto&&"
        if isinstance(node, FuncCall):
            made = (isinstance(node.callee, MemberAccess)
                    and node.callee.member in ("new", "copy")
                    and ValueBindings.namespace_name(node.callee.object) in self._udt_defs)
            if made or self._map_effect_callable_info(node, {})[1] is not None:
                return "auto&&"
        return "bool" if self._infer_type(node) == "bool" else "auto"

    def _staged_parts_expr(self, node, parts, lower) -> str | None:
        """The C++ of the call or the tuple ``node`` with its ``parts``, given
        in Pine's order, worked out one after the other ahead of it; ``None``
        when nothing has to be ordered (``_parts_need_order``).

        ``lower`` renders ``node`` as usual. Where it asks for a part that
        another one can see or change, it gets a name (``_held_part``). Each
        name is the parameter of a lambda around that text, the first part's
        outermost, so C++ has to finish one part before it starts the next."""
        outer = self._held_parts
        if (outer is not None and outer.owner is node) or not self._parts_need_order(parts):
            return None
        held = self._held_parts = _HeldParts(node, [
            part for part in parts
            if part is not None and not self._part_is_order_free(part)])
        try:
            lowered = lower()
        finally:
            self._held_parts = outer
        # A call that gives an array, a map or a matrix can give one of its
        # parts back: the thing itself, not a copy.
        returns = "->decltype(auto)" if self._is_collection(node) else ""
        for key, part in reversed(held.parts.items()):
            name, text = held.texts.get(key, (None, None))
            if name is not None and re.search(rf"\b{name}\b", lowered):
                lowered = (f"[&]({self._ordered_part_decl(part)} {name}){returns}{{ "
                           f"return {lowered}; }}(({text}))")
        return lowered

    def _staged_call_expr(self, call, lower) -> str:
        """The C++ ``lower`` gives for ``call``, its parts in Pine's order
        (``_staged_parts_expr``): for a place that writes the call itself
        instead of asking ``_visit_func_call``."""
        parts = self._call_parts(call) if isinstance(call, FuncCall) else ()
        return self._staged_parts_expr(call, parts, lower) or lower()

    def _holds_part(self, node) -> bool:
        return self._held_parts is not None and id(node) in self._held_parts.parts

    def _held_part(self, node, render) -> str:
        """The name ``node``, a part worked out ahead, goes by in its call.
        ``render`` gives its C++ the first time. That text stands outside the
        call, where the call's own locals (``_held_arguments``) do not exist."""
        held = self._held_parts
        if id(node) not in held.texts:
            arguments = self._held_arguments
            self._held_parts = self._held_arguments = None
            try:
                text = render(node)
            finally:
                self._held_parts, self._held_arguments = held, arguments
            name, = self._call_arg_tokens(1, text)
            held.texts[id(node)] = (name, text)
        return held.texts[id(node)][0]

    def _held_argument(self, node, render) -> str:
        """The local ``node``, an argument of the call being rendered, is read
        through (``_held_arguments``). ``render`` gives its C++ the first time."""
        held = self._held_arguments
        argument = held[id(node)]
        if argument[1] is None:
            self._held_arguments = None
            try:
                argument[1] = render(node)
            finally:
                self._held_arguments = held
        return argument[0]

    def _lower_binop(self, node: BinOp, left: str, right: str) -> str:
        """The C++ of ``node`` over its rendered operands."""
        cpp_ops = {"and": "&&", "or": "||"}
        op = cpp_ops.get(node.op, node.op)
        if node.op in ("and", "or"):
            # Pine converts numeric operands to two-state booleans before
            # applying the operation. C++ treats NaN and INT_MIN as
            # true, so both operands need the same na-aware truthiness rule.
            left = self._coerce_bool_expr(left, node.left)
            right = self._coerce_bool_expr(right, node.right)
            if not short_circuits(node):
                # Evaluate both operands left to right before combining them.
                return (f"([&]() -> bool {{ const bool _pf_v5_l = ({left}); "
                        f"const bool _pf_v5_r = ({right}); "
                        f"return _pf_v5_l {op} _pf_v5_r; }}())")
        if node.op == "+":
            def _concat_type(operand):
                inferred = self._infer_type(operand)
                if (inferred == "double"
                        and isinstance(operand, Identifier)
                        and operand.name in self._current_func_locals
                        and self._identifier_reads_series(operand)
                        and self._series_type_for(self._storage_name(operand))
                        == "std::string"):
                    # Series locals bypass the scalar local-type map. Their
                    # current slot has the same type as their history reads.
                    return "std::string"
                return inferred

            lt = _concat_type(node.left)
            rt = _concat_type(node.right)
            if lt == "std::string" or rt == "std::string":
                self._joins_texts = True

                def _as_string(operand, rendered, inferred):
                    if inferred == "std::string":
                        return kept_text(self, operand, rendered)
                    if inferred == "bool":
                        return f'(({rendered}) ? std::string("true") : std::string("false"))'
                    return f"std::to_string({rendered})"

                return self._rejoin_string_units(
                    f"({_as_string(node.left, left, lt)} + {_as_string(node.right, right, rt)})")
        # PineScript % works on floats — use std::fmod in C++
        if node.op == "%":
            return f"std::fmod((double)({left}), (double)({right}))"
        # Pine v6 always returns float for `/`, even on int/int operands
        # (breaking change from v5). C++ does int division on int operands,
        # so cast both sides to double to match Pine v6 semantics.
        # Ref: https://www.tradingview.com/pine-script-docs/concepts/operators/
        if node.op == "/":
            return f"((double)({left}) / (double)({right}))"
        if node.op in ("==", "!="):
            self._check_bool_observer(node, f"'{node.op}'", (node.left, node.right))
        # Operands that render as C++ ``int`` literal arithmetic although
        # the tree above did not fold (a name spelled otherwise than
        # ``_inlined_int_constant`` reads it): a result beyond int32 is a
        # 64-bit Pine int, never a C++ overflow.
        folded_cpp = self._fold_int32_overflow_cpp(node.op, left, right)
        if folded_cpp is not None:
            return folded_cpp
        return self._lower_relational(op, node.left, node.right, left, right)

    def _check_bool_observer(self, node, what: str, operands) -> None:
        """A missing v5 bool acts like false in a condition
        (``tests/fixtures/xsym_lib_tv/xc_v5_lib.pine``). Other operations
        can tell the two apart. As recorded on TradingView, for a missing
        bool ``b``, ``na(b)`` is true and ``b == false`` is ``na``.

        ``library_v5.carry_missing_bools`` preserves that third state as a
        number for variables, parameters, results, tuple elements and object
        fields. A native bool here is a collection element, which cannot
        distinguish ``na`` from false."""
        if self._operations_of(node).boolean == "two_state":
            return
        if any(self._infer_type(o) == "bool" for o in operands if o is not None):
            library = (getattr(node.loc, "file", None) or "a v5 library")
            self._codegen_error(
                node,
                f"library '{library}' is //@version=5: {what} of a bool reads "
                "v5's third bool state (na), which PineForge's two-state bool "
                "does not keep",
            )

    def _visit_unaryop(self, node: UnaryOp) -> str:
        operand = self._visit_expr(node.operand)
        if node.op == "not":
            return f"!({self._coerce_bool_expr(operand, node.operand)})"
        if id(node) in self._minus_zeros and not self._double_in_cpp(node.operand):
            operand = f"(double)({operand})"
        return unary_sign_cpp(node.op, operand)

    def _visit_session_history(self, node: Subscript, series_idx: str) -> str:
        """``session.<flag>[k]``: the value the flag had k bars ago; in a
        function or a method the one its call site saw last at that bar.

        TradingView's tapes (``tests/test_e2e_session_history.py``) read a
        top-level offset by bars, in a block and on a lazy operand too, and a
        function body's by the calls of its call site, whichever operand or
        block holds the read. A top-level read indexes the flag's Series,
        pushed on every chart bar (``_prescan_session_history``); a function
        body's indexes its emitted call site's Series, given its value at the
        function's entry (``_prepare_inline_history_members``). The requested
        evaluator builds its own history, in the functions and methods it
        writes out and inside builtin arguments too (security.py). A
        payload read that it keeps no buffer for never takes the chart's: it
        is refused. So is a read emitted in a function the analyzer lists in
        ``session_history_unsafe`` (a method that a call can mean among
        several, or a function such a method or a UDT field default reaches),
        and one with no registered Series: never shared state. The refusal waits for
        the C++ (``_settle_session_reads``): a read in an argument the codegen
        renders and leaves out refuses nothing. A read in a function this
        analysis did not clone (``session_uncloned``) asks for its clones
        instead.
        """
        flag = node.object.member
        where = next((n for n in (node, node.index, node.object)
                      if getattr(n, "loc", None) is not None), node)
        payload = self._security_payload_depth
        owner = None if payload else self._session_call_owner.get(id(node))
        if owner is not None:
            why = (getattr(self.ctx, "session_history_unsafe", None) or {}).get(owner)
            if why:
                return self._refused_call_history(node, where, owner, why)
            member = self._inline_history_member_by_key.get(
                ("session_call", owner, flag, self._current_instance_name))
            if member is not None:
                return f"{member}[{series_idx}]"
        elif not payload and f"session.{flag}" in self._chart_histories:
            return f"{self._session_history_member(f'session.{flag}')}[{series_idx}]"
        uncloned = getattr(self.ctx, "session_uncloned", None) or ()
        return self._refused_session_read(
            node, where,
            f"session.{flag}[...] is not supported here: PineForge keeps a session "
            "flag's history for the script's top level, a function body and a "
            "request.security expression that reads it.",
            owner if owner in uncloned else None,
        )

    def _refused_call_history(self, node: Subscript, where, owner: str, why: str) -> str:
        """The stand-in for a read in the body of ``owner``, whose calls keep no
        history of the flag of their own."""
        flag = node.object.member
        return self._refused_session_read(
            node, where,
            f"session.{flag}[...] cannot be read in {owner.split('.')[-1]}(), "
            f"{why}: PineForge keeps a session flag's history in a function by "
            "each of its call sites, and cannot tell this one apart.",
        )

    def _refused_session_read(self, node: Subscript, where, message: str,
                              uncloned: str | None = None) -> str:
        """A stand-in for a ``session.<flag>[k]`` read PineForge keeps no
        history for: a name only this read spells, the refusal raised (or, in
        the uncloned function ``uncloned``, its clones asked for) if the
        emitted code holds it (``_settle_session_reads``)."""
        key = (id(node), message)
        name = self._refused_session_read_names.get(key)
        if name is None:
            name = self._allocate_generated_cpp_name(
                f"_refused_session_read_{len(self._refused_session_reads) + 1}",
                self._session_names_used)
            self._refused_session_read_names[key] = name
            self._refused_session_reads[name] = (node, where, message, uncloned)
        return name

    def _call_site_var_name(self, node: Identifier, safe: str) -> str:
        """``safe`` as this read names it under the active var remap.

        In a callable body the clone remap lists every callable's history and
        ``var`` members, for nested instances to compose, so it only renames a
        local binding. A read the analyzer resolved to a script-scope binding
        (also before a same-named local shadows it), a loop binder or a
        parameter keeps its own name: renaming ``src`` to another callable's
        ``src_cs1``, which nothing writes, read ``na``. Outside callables the
        remap holds block-scoped renames only, which a top-level branch
        binding resolved to the global scope still needs.
        """
        if not self._active_var_remap or safe not in self._active_var_remap:
            return safe
        if getattr(self, "_active_func_name", None) is not None and (
            self.ctx.identifier_binding_scopes.get(id(node)) == "global"
            or node.name in self._current_loop_vars
            or node.name in self._current_func_param_types
        ):
            return safe
        return self._active_var_remap[safe]

    def _history_integer_from_double(self, node) -> bool:
        """Only a floating conversion can prove the endpoints were overflow."""
        def floating_write(value):
            if (isinstance(value, FuncCall) and value.args
                    and self._resolve_callee(value.callee) == ("int", None)):
                value = value.args[0]
            return self._emitted_value_is_double(value)

        if isinstance(node, Identifier):
            owner = self._func_info_map.get(getattr(self, "_active_func_name", "") or "")
            binding = self._int_value_binding(node, owner)
            return bool(binding and binding[1]) and all(
                floating_write(value) for value, _ in binding[1]
            )
        return not self._emitted_value_is_double(node) and floating_write(node)

    def _checked_history_offset_cpp(
        self, idx: str, index_node, *, constant: bool | None = None,
    ) -> str:
        """Keep constant emission; check runtime values once at the read.

        Inputs have known defaults, but remain runtime offsets. Only bindings
        that the expression visitor can inline may prove an offset constant.
        Requested-context callers supply their own binding-aware proof.
        """
        capacity = getattr(self, "_history_capacity", None)
        line = getattr(getattr(index_node, "loc", None), "line", 0) or 0
        if (getattr(index_node, "annotations", None) or {}).get("pf_checked_history_offset"):
            return (idx if capacity is None else checked_history_offset(
                idx, line, capacity, check_range=False,
            ))
        if constant is None and isinstance(index_node, (NumberLiteral, NaLiteral, BoolLiteral)):
            if capacity is not None:
                self._check_history_capacity_offset(literal_history_offset(index_node), index_node)
            return idx
        # Neither signed endpoint can come from an in-range double. A stored
        # overflow used to be missing here; raw offsets still face the range check.
        with self._ordinary_int_reads():
            stored = (self._infer_type(index_node) in ("int", "int64_t")
                      and self._history_integer_from_double(index_node))
        owner = self._func_info_map.get(getattr(self, "_active_func_name", "") or "")
        if self._can_be(self._MISSING | self._INFINITE, index_node, owner):
            idx = missing_offset_as_zero(idx)
        idx = self._index_int_in_slot(index_node, idx)
        if stored:
            idx = (
                "([](auto _pf_idx_v) { "
                "if constexpr (std::is_same_v<decltype(_pf_idx_v), int64_t>) { "
                "if (_pf_idx_v == std::numeric_limits<int64_t>::max() || "
                "_pf_idx_v == -std::numeric_limits<int64_t>::max()) return na<int64_t>(); } "
                f"return _pf_idx_v; }})({idx})"
            )
        if constant is None:
            known = {
                name: value for name, value in self._known_vars.items()
                if name not in self._input_backed_vars
                and name not in self._current_func_param_types
                and name not in self._current_func_series_params
                and name not in BAR_FIELDS and name not in BAR_BUILTINS
                and not self._known_var_is_lexically_shadowed(name)
            } if self._security_fallback_frame is None else {}
            pending = [index_node]
            while pending:
                part = pending.pop()
                binding = (self.ctx.identifier_decl_bindings.get(id(part))
                           if isinstance(part, Identifier) else None)
                if binding in getattr(self, "_writes_by_decl", ()) and part.name in known:
                    # A written declaration supplies the value it holds at this line.
                    value = self._value_at_line(part, binding, known[part.name])
                    known[part.name] = NON_CONSTANT if value is None else value
                elif isinstance(part, Identifier) and part.name not in known and (
                    self.ctx.identifier_binding_nodes.get(id(part)) is not None
                    or part.name in self._current_func_param_types
                    or part.name in self._current_func_series_params
                ):
                    # A value binding can hide a namespace or a builtin;
                    # the constant folder must not interpret its spelling.
                    known[part.name] = NON_CONSTANT
                pending.extend(_ast_children(part))
            value, constant = fold_constant_expression(index_node, known, {})
            if (capacity is not None and constant and type(value) in (int, float, bool)
                    and value == value and abs(value) != float("inf")):
                self._check_history_capacity_offset(int(value), index_node)
        if constant and capacity is None:
            return idx
        return checked_history_offset(idx, line, capacity, check_range=not constant)

    def _history_offset_initializer_cpp(
        self, idx: str, index_node, slot: str, *,
        constant: bool | None = None, value_is_int32: bool = False,
    ) -> tuple[str, str]:
        """Keep an int-width initializer and check its slot afterwards.

        The input getter's ABI returns int, even when the authored node is
        a helper parameter whose type query cannot recover that width.
        Other widths keep the check before narrowing, so neither a negative
        fraction nor a wide integer can disappear in the conversion.
        """
        checked = self._checked_history_offset_cpp(idx, index_node, constant=constant)
        if getattr(self, "_history_capacity", None) is not None:
            # The lambda owns the raw value and runs both checks before any
            # initializer or integer coercion can narrow it.
            return checked, ""
        if checked == idx:
            return idx, ""
        if value_is_int32 or idx.startswith("get_input_int("):
            line = getattr(getattr(index_node, "loc", None), "line", 0) or 0
            return idx, history_offset_guard(slot, line)
        return checked, ""

    def _history_offset_cpp(self, idx: str, index_node) -> str:
        """The ``int`` offset of a history read, safe right after a ``[``.

        A double index narrows through the na-preserving lambda
        ``[&](){ ... }()`` (``_coerce_int_slot``); spelled straight after a
        subscript's ``[`` it reads ``[[``, which C++ parses as an attribute,
        so a lambda offset is parenthesized. TradingView truncates a
        fractional index toward zero (``x[5.5]`` reads ``x[5]``), as the
        cast does.
        """
        idx = self._checked_history_offset_cpp(idx, index_node)
        # A literal outside the index width cannot name a stored bar.
        # Casting it directly could wrap it back to the current bar.
        if self._INTEGRAL_CPP_TEXT.fullmatch(idx) and self._literal_overflows_int32(
                index_node, names=True):
            return "na<int>()"
        idx_int = self._coerce_int_slot(idx, index_node, "int")
        if (idx_int == idx
                and not self._emitted_value_is_double(index_node)):
            idx_int = pine_index_int_cast(idx)
        if idx_int.startswith("["):
            idx_int = f"({idx_int})"
        return idx_int

    # What a history read does for each ``ValueBindings.history_kind``.
    # TradingView refuses a "refused" one (CE10070), and a "kept" one has a
    # lowering of its own. A list is refused before it comes here
    # (``CollectionHistoryChecker._decide``).
    _HISTORY_KINDS = {
        "counter": "refused",  # i[1] in ``for i = 0 to 5``
        "element": "refused",  # x[1] in ``for x in values``
        "pair": "refused",  # i[1] and x[1] in ``for [i, x] in values``
        "operation": "refused",  # (i * 2)[1]
        "loop local": "kept",  # v[1], where a loop's body declares v
        "parameter": "kept",  # p[1], where p is a parameter
    }

    def _refuse_missing_history(self, node: Subscript) -> None:
        """A history read of a loop's own variable, or of an operation on one,
        where TradingView holds no history values. ``i[0]`` is the value itself
        and stays, and what a call gives for ``i`` has a past."""
        kind, read = ValueBindings.history_kind(node) or (None, None)
        if (self._HISTORY_KINDS.get(kind) != "refused"
                or constant_number(self, self.ctx.ast, node.index) == 0):
            return
        name = read.name
        self._codegen_error(read, f"Variable {name} doesn't have history values")

    def _warn_untracked_reference_history(self, node: Subscript) -> None:
        """A history read of an object or drawing reference that lowers to
        the current reference, which keeps the lowering it compiled to: the
        analyzer registered no history for it here, while TradingView reads
        the reference the variable held k bars back (fixtures/
        udt_history_tv)."""
        if constant_number(self, self.ctx.ast, node.index) == 0:
            return
        spec = self._type_spec_from_expr(node.object)
        if spec is not None and spec.kind in ("array", "matrix"):
            # The analyzer decides every other one (collection_history.py), a
            # parameter's too.
            self._codegen_warning(
                node,
                f"{node.object.name}[...] reads the current {spec.kind} in "
                "PineForge because the parameter has no stored history.",
            )
            return
        if (spec is None or spec.kind != "udt"
                or not (spec.name in DRAWING_TYPE_TO_CPP
                        or spec.name in self._udt_defs)):
            return
        self._codegen_warning(
            node,
            f"{node.object.name}[...] reads the current {spec.name} reference "
            "in PineForge: no history of this variable is kept here, where "
            "TradingView reads the reference it held that many bars back.",
        )

    def _field_owner_binding(self, receiver: Identifier) -> tuple[int | str, str]:
        """Identify the declaration, or the owning scope for a parameter."""
        return (self.ctx.identifier_decl_bindings.get(id(receiver))
                or ValueBindings.declaration_of(receiver)
                or (self.ctx.identifier_binding_scopes.get(id(receiver)) or id(receiver),
                    receiver.name))

    def _refuse_field_value_history(self, node: Subscript) -> None:
        """History of a user-defined object's field that holds a value:
        TradingView refuses ``c.v[1]`` and ``(c.v)[1]`` alike ("Cannot use the
        history-referencing operator on fields of user-defined types",
        CE10290) and takes ``(c[1]).v``; the C++ subscripted the field's
        scalar, which did not compile. A field holding an object or a drawing
        is a reference, whose history TradingView keeps (udth_expr); the
        analyzer refuses a collection field's history (CE10290 too:
        ``_refuse_collection_field_history``)."""
        field = node.object
        if not isinstance(field, MemberAccess):
            return
        owner = self._type_spec_from_expr(field.object)
        if (owner is None or owner.kind != "udt"
                or owner.name not in self._udt_defs
                or self._reference_cpp_type(field) is not None):
            return
        field_spec = self._udt_field_type_specs.get(owner.name, {}).get(field.member)
        if field_spec is not None and field_spec.kind in ("array", "map", "matrix"):
            return
        receiver = (field.object.name if isinstance(field.object, Identifier)
                    else "object")
        self._codegen_error(
            node,
            f"{receiver}.{field.member}[...]: TradingView refuses the "
            "history-referencing operator on fields of user-defined types "
            "(CE10290).",
            hint=f"Read the field of the object's history: "
                 f"({receiver}[1]).{field.member}.",
        )

    def _register_strategy_series(self, access: MemberAccess) -> str:
        name = f"_strat_{access.member}"
        self._strategy_series_vars.setdefault(name, access)
        return name

    def _visit_subscript(self, node: Subscript) -> str:
        unread = self._security_unread_here(node)
        if unread is not None:
            return unread
        self._refuse_missing_history(node)
        # An array's or a matrix's history (collection_history.py).
        collection_history = self._lower_collection_history(node)
        if collection_history is not None:
            return collection_history
        self._refuse_field_value_history(node)
        idx = self._visit_expr(node.index)
        checked_idx = self._checked_history_offset_cpp(idx, node.index)
        # Series::operator[] accepts C++ int. A Pine int can be backed by an
        # int64_t timestamp slot; implicitly narrowing its na sentinel to int
        # turns it into zero on arm64 and reads the current bar. Preserve the
        # original value type before narrowing every dynamic series offset.
        if isinstance(node.index, NumberLiteral) and isinstance(node.index.value, int):
            value = history_index_literal(node.index.value)
            series_idx = idx if value == node.index.value else str(value)
        else:
            series_idx = pine_index_int_cast(checked_idx)
        constant = self._constant_past_cpp(node, idx)
        if constant is not None:
            return constant
        # A script variable or a built-in one read through history in the body
        # of a function or a method: the call site's own history of it.
        own = self.ctx.func_global_history_nodes.get(id(node))
        if own is not None:
            member = self._function_global_history_member(own[1])
            if member is not None:
                return f"{member}[{series_idx}]"
        if isinstance(node.object, Identifier):
            name = node.object.name
            if requested_string_global(self.ctx, node.object):
                return f"{self._safe_name(name)}[{series_idx}]"
            parameter = ValueBindings.copy_history_parameter(node)
            if parameter is not None:
                info = self._func_info_map.get(getattr(self, "_active_func_name", None))
                if info is not None:
                    member = self._inline_history_member_by_key.get(
                        ("udf_series_arg", id(info.node), parameter, self._current_instance_name))
                    if member is not None:
                        return f"{member}[{series_idx}]"
            # Function parameters that are series — src[N] → src[N]
            if name in self._current_func_series_params:
                return f"{self._safe_name(name)}[{series_idx}]"
            # Function parameters are scalars — src[0] → src, src[N>0] → src
            if name in self._current_func_param_types:
                self._warn_untracked_reference_history(node)
                return self._safe_name(name)
            if ((name in BAR_FIELDS or name in BAR_SERIES_PUSH)
                    and self._builtin_local_symbol(node.object) is None):
                # Index matches Pine: [0] current bar, [k] k bars ago (runtime Series deque).
                return f"_s_{name}[{series_idx}]"
            # Apply per-call-site / exact block-member remap before deciding
            # whether the current lexical binding is a Series.
            safe = self._call_site_var_name(node.object, self._safe_name(name))
            if self._binding_is_series(name, safe):
                if self._security_fallback_frame is not None:
                    self._security_refuse_local_read(node.object, series=True)
                # Same Pine [k] semantics as Series in runtime/series.hpp
                return f"{safe}[{series_idx}]"
            # An array's history the analyzer annotated lowers above. What it
            # leaves is ``a[k] := v``, which sets an element (collection_history.py).
            spec = self._collection_spec_for_name(name)
            if spec is not None and spec.kind in ("array", "map"):
                self._codegen_warning(
                    node,
                    f"{spec.kind} history indexing uses the current collection "
                    "element in PineForge; the engine does not retain per-bar "
                    "collection IDs, so this result can differ from TradingView "
                    "and a missing index is not represented faithfully.",
                )
                receiver = self._collection_receiver_expr(name)
                if spec.kind == "array":
                    legacy_idx, offset_check = self._history_offset_initializer_cpp(
                        idx, node.index, "_pf_history_offset",
                        value_is_int32=(
                            isinstance(node.index, Identifier)
                            and self._security_fallback_frame is None
                            and self._infer_type(node.index) == "int"
                            and self._slot_scalar_cpp_type(node.index.name) == "int"
                            and not self._is_int64_builtin_init(node.index.name)
                            and not self._emitted_value_is_double(node.index)
                        ),
                    )
                    legacy_idx = (
                        idx if (isinstance(node.index, NumberLiteral)
                                and isinstance(node.index.value, int))
                        else pine_index_int_cast(legacy_idx)
                    )
                    return self._legacy_array_history_element(
                        receiver, spec, legacy_idx,
                        mutable=getattr(self, "_udt_assignment_target", None) is node,
                        offset_check=offset_check,
                    )
                return f"{receiver}[{checked_idx}]"
            # This binding has no history. A namesake in another scope
            # cannot supply a buffer for the scalar read.
            obj = self._visit_expr(node.object)
            self._warn_untracked_reference_history(node)
            return obj
        # Handle strategy.* history access (e.g., strategy.position_size[1])
        if (isinstance(node.object, MemberAccess)
                and ValueBindings.namespace_name(node.object.object) == "strategy"):
            series_name = self._register_strategy_series(node.object)
            return f"{series_name}[{series_idx}]"
        if self._is_session_flag(node.object):
            return self._visit_session_history(node, series_idx)
        builtin = builtin_variable(node.object)
        if builtin in self._chart_histories and not self._security_payload_depth:
            return f"{self._session_history_member(builtin)}[{series_idx}]"
        # History reference applied directly to an inline call result, e.g.
        # ``ta.highest(high, 10)[1]`` or ``f()[2]``. In Pine the call yields a
        # series, so ``[k]`` reads its value k bars ago — but the call lowers to
        # a freshly-computed C++ scalar, and ``scalar[k]`` is not subscriptable.
        # Materialize the result into a checkpoint-owned class-member
        # ``Series<T>`` that pushes (new bar) / updates (intrabar) the value
        # at most once per bar, updating on repeated evaluations, and read
        # ``[k]`` off it. The inner call is emitted once per evaluation
        # so its own stateful indicator is not double-stepped.  The deterministic
        # member identity includes the emitted UDF variant; separate Pine call
        # sites never share history, and on_bar clears every synthetic member at
        # run-start even when this particular expression is conditional. A call
        # its statement can skip is written before the statement
        # (codegen/marked_calls.py).
        if isinstance(node.object, FuncCall):
            inner = self._visit_expr(node.object)
            cpp_t = self._infer_type(node.object)
            if cpp_t not in ("double", "int", "int64_t", "bool", "std::string"):
                cpp_t = "double"
            # A call's object or drawing result keeps the references it
            # returned (``_history_value_cpp_type``), in the Series the
            # prepass declared.
            cpp_t = self._registered_history_handle(node) or cpp_t
            member = self._inline_history_member("hist_call", node)
            idx_int = self._history_offset_cpp(idx, node.index)
            return self._marked_call_cpp(node, member, cpp_t, inner, idx_int)
        # History on an operator expression (``(a > b)[1]``) reads the value
        # the expression had k bars ago: its prepass-registered synthetic
        # Series (``_is_compound_history_object``) opens once per chart bar
        # and updates on later evaluations, like the inline call results above.
        compound_member = (
            self._inline_history_member_by_key.get(
                ("hist_call", id(node), self._current_instance_name)
            )
            if isinstance(node.object, (BinOp, UnaryOp, Ternary, MemberAccess))
            else None
        )
        if compound_member is not None:
            reference_cpp = self._registered_history_handle(node)
            cpp_t = reference_cpp or self._infer_type(node.object)
            if reference_cpp is not None or cpp_t in (
                    "double", "int", "int64_t", "bool", "std::string"):
                if reference_cpp is None:
                    # The member can hold a whole number among decimals, and a
                    # missing one is no whole number there.
                    cpp_t = next(info["cpp_type"] for info in self._inline_history_members
                                 if info["member_name"] == compound_member)
                inner = self._visit_expr(node.object)
                idx_int = self._history_offset_cpp(idx, node.index)
                return self._marked_call_cpp(node, compound_member, cpp_t, inner, idx_int)
        obj = self._visit_expr(node.object)
        idx_int = self._history_offset_cpp(idx, node.index)
        object_spec = self._type_spec_from_expr(node.object)
        if object_spec is not None and object_spec.kind == "array":
            return self._legacy_array_history_element(
                obj, object_spec, idx_int,
                mutable=getattr(self, "_udt_assignment_target", None) is node,
            )
        return f"{obj}[{idx_int}]"
