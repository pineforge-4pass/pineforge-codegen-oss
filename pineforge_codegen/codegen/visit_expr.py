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
from .closed_trade_fold import closed_trade_accessor, closed_trade_count
from .constant_fold import NON_CONSTANT, fold_constant_expression
from .constant_values import ConstantResolver, constant_number
from .run_stops import (
    checked_history_offset, history_index_literal, history_offset_guard, request_stop,
)
from .capacities import literal_history_offset

from ..diagnostic_codes import render_diagnostic
from ..analyzer.value_bindings import ValueBindings
from ..collection_history import history_annotation
from ..dialects import PeriodFormat
from ..drawing_all import drawing_all_kind
from ..errors import CodegenInvariantError, CompileError, Phase
from ..limits import iter_ast_nodes
from ..operator_chains import chain_operands, is_long_chain
from ..parser import short_circuits
from ..pine_spelling import expr_start, member_path, name_span
from ..security_contexts import PAYLOAD_PARAMETER
from ..symbols import TypeSpec
from ..builtin_constants import (
    DRAWING_OPTION_SPELLING, ENUM_CONSTANT_VALUES, STRING_CONSTANT_VALUES, constant_value,
)
from ..external_requests import UNPINNED_ANNOTATION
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
    FuncDef,
    Identifier,
    IfStmt,
    MemberAccess,
    MethodDef,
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
from .helpers import (
    na_preserving_int_cast, pine_index_int_cast, requested_string_global, unary_sign_cpp,
)
from .memory_sites import note_list, note_list_call
from .types import (
    COLLECTION_MUTATING_METHODS, NA_SCALAR_CPP, comparison_has_double_operand, ternary_target_cpp_type,
    uses_float_comparator,
)
from .tables import (
    ALERT_FREQ_VALUES,
    BAR_BUILTINS,
    BAR_FIELDS,
    BAR_SERIES_PUSH,
    COLOR_CONST_MAP,
    DRAWING_STYLE_NS,
    DRAWING_TYPE_TO_CPP,
    NAMESPACE_CONSTANTS,
    NAN_ONLY_IS_NA_CPP,
    SKIP_NAMESPACES,
    STRATEGY_DIRECTION_VALUES,
    SYMINFO_MEMBER_MAP,
    TA_COMPUTE_ARGS,
    TA_IMPLICIT_COMPUTE_FULL,
)


# Valid Pine v6 bare builtins that have no value in a batch backtest (no live
# feed). Reading them used to emit an undeclared C++ symbol; they now get a
# tailored hint via the unknown-identifier guard in ``_visit_ident``.
_REALTIME_ONLY_VARS: frozenset[str] = frozenset({"ask", "bid"})

# Builtin namespace prefixes (``format.mintick``, ``barmerge.gaps_on``, …).
# When a member-access handler has no dedicated branch it falls through to the
# generic tail, which visits the root identifier bare — so these must not be
# flagged as unknown variables. Mirrors the namespace list in
# ``analyzer/base.py::_visit_Identifier``.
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
_RELATIONAL_OPS: frozenset[str] = frozenset({"==", "!=", "<", ">", "<=", ">="})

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
# Every call of these namespaces but a ``get_*`` getter creates, copies,
# changes or deletes a drawing; the method forms are ``set_*``,
# ``cell_set_*`` and these.
_DRAWING_EFFECT_NAMESPACES = frozenset({
    "label", "line", "box", "table", "polyline", "linefill",
})
_DRAWING_EFFECT_METHODS = frozenset({"delete", "cell", "merge_cells"})

_CLOSED_TRADE_TEXT_EQUALS = {
    "entry_id": "closed_trade_entry_id_equals",
    "exit_id": "closed_trade_exit_id_equals",
    "entry_comment": "closed_trade_entry_comment_equals",
    "exit_comment": "closed_trade_exit_comment_equals",
}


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


class _MemberFallback(str):
    """The legacy C++ string for a member without a scalar lowering."""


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
        held = self._held_arguments
        if held and id(node) in held:
            if held[id(node)][1] is None:
                self._held_arguments = None
                try:
                    held[id(node)][1] = self._visit_expr(node)
                finally:
                    self._held_arguments = held
            return held[id(node)][0]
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
        if self._index_int_target(node):
            return self._index_int_expr(node, self._visit_expr, self._ordinary_expr)
        return self._ordinary_expr(node)

    def _ordinary_expr(self, node):
        if isinstance(node, NumberLiteral):
            return str(node.value)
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
            if isinstance(value, TupleLiteral):
                return self._tuple_selection_slot(node, value, len(value.elements))
            if isinstance(value, FuncCall) and isinstance(value.callee, Identifier):
                info = self._func_info_map.get(value.callee.name)
                if info is not None and info.returns_tuple:
                    return self._tuple_selection_slot(
                        node, info.node, info.tuple_element_count)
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

    def _tuple_selection_slot(self, node, source, count: int) -> tuple[str, str]:
        """The slot of a block whose arms are tuples. ``source`` is the tuple of
        one arm, or the function that gives it."""
        elements = self._infer_selection_tuple_types(node, count)
        for index in self._security_arm_integers(source):
            # A request keeps this whole number as a double. An integer slot in
            # between would turn a missing one into a number.
            elements[index] = "double"
        return f"std::tuple<{', '.join(elements)}>", self._tuple_default_expr(elements)

    # A ``?:`` chain continued in its false arms (``a ? x : b ? y : z``) of at
    # least this many links is emitted without the per-link brackets: they add
    # three bracket levels per link and clang stops at 256
    # (``-fbracket-depth``).  C++'s conditional operator is right-associative,
    # so ``a ? x : b ? y : z`` reads ``a ? x : (b ? y : z)``.  Shorter chains
    # keep their historical spelling byte for byte.
    _FLAT_TERNARY_CHAIN = 32

    def _visit_ternary(self, node: Ternary, integer_target: str | None = None) -> str:
        links = [node]
        while isinstance(links[-1].false_val, Ternary):
            links.append(links[-1].false_val)
        string_na = self._ternary_string_na(links)
        ternary_cpp_type = integer_target or ternary_target_cpp_type(
            links, self._infer_type, self._emitted_value_is_double,
        )
        array_history_type = self._array_history_value_expr_cpp_type(node)
        note_list(self, node, array_history_type, 0)
        widen = set() if integer_target else self._ternary_wide_arm_ids(links)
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
            if id(node.true_val) in widen:
                t = self._coerce_int_slot(t, node.true_val, "int64_t")
            if id(node.false_val) in widen:
                f = self._coerce_int_slot(f, node.false_val, "int64_t")
            if array_history_type is not None:
                t = (f"{array_history_type}{{}}" if self._is_na_expr(node.true_val)
                     else f"{array_history_type}({t})")
                f = (f"{array_history_type}{{}}" if self._is_na_expr(node.false_val)
                     else f"{array_history_type}({f})")
            return f"(({c}) ? ({t}) : ({f}))"
        arms = []
        for link in links:
            c = self._coerce_bool_expr(
                self._visit_expr(link.condition), link.condition
            )
            t = self._ternary_arm(
                link.true_val, string_na, ternary_cpp_type
            )
            if id(link.true_val) in widen:
                t = self._coerce_int_slot(t, link.true_val, "int64_t")
            if array_history_type is not None:
                t = (f"{array_history_type}{{}}" if self._is_na_expr(link.true_val)
                     else f"{array_history_type}({t})")
            arms.append(f"({c}) ? ({t}) : ")
        tail = self._ternary_arm(
            links[-1].false_val, string_na, ternary_cpp_type
        )
        if id(links[-1].false_val) in widen:
            tail = self._coerce_int_slot(tail, links[-1].false_val, "int64_t")
        if array_history_type is not None:
            tail = (f"{array_history_type}{{}}" if self._is_na_expr(links[-1].false_val)
                    else f"{array_history_type}({tail})")
        return f"({''.join(arms)}({tail}))"

    def _ternary_wide_arm_ids(self, links: list[Ternary]) -> set[int]:
        """The ``int``-typed value arms of a ``?:`` whose other arms are
        ``int64_t``. C++ gives the conditional the wider type and converts the
        narrow arm implicitly, so its 32-bit na pattern (INT32_MIN) becomes the
        finite number -2147483648 in 64 bits; ``(c ? int(na) : int(close))``
        is the case, now that ``int(<floating value>)`` is an ``int64_t``.
        Those arms take the na-preserving widening of an integer store."""
        if len(links) < self._FLAT_TERNARY_CHAIN:
            arms = [links[0].true_val, links[0].false_val]
        else:
            arms = [link.true_val for link in links] + [links[-1].false_val]
        types = {self._infer_type(arm) for arm in arms}
        if types != {"int", "int64_t"}:
            # Exactly these two: a floating or other arm already makes the
            # chain's own common type (``ternary_cpp_type``), and a cast of a
            # double that may be NaN to int64_t would be undefined.
            return set()
        return {id(arm) for arm in arms if self._infer_type(arm) == "int"}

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
            return "na<std::string>()"
        rendered = self._visit_expr(arm)
        if target_cpp_type in ("double", "int64_t"):
            return self._coerce_int_slot(rendered, arm, target_cpp_type)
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
        return self._index_int_in_slot(
            element, self._visit_rhs_value(element, target_cpp_type=element_target))

    def _tuple_number(self, element, cpp_type: str) -> str:
        """One number of a tuple literal, for a position of this C++ type."""
        value = self._visit_expr(element)
        if cpp_type != "double":
            value = self._index_int_in_slot(element, value)
        return self._coerce_int_slot(value, element, cpp_type)

    def _tuple_position_widens_narrow_na(self, element, cpp_type: str) -> bool:
        """Whether ``element`` of a tuple literal is a 32-bit integer that can be
        na, written into a position the arms of a tuple-valued selection joined
        to ``int64_t`` (``_infer_selection_tuple_types``). ``std::make_tuple``
        keeps the element ``int`` and C++ converts the tuple to the joined type
        element by element, which turns INT32_MIN, the 32-bit na, into the
        finite number -2147483648: the element widens na-preservingly."""
        return (cpp_type == "int64_t"
                and self._infer_type(element) == "int"
                and self._integer_na_operand(element))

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
        if isinstance(value_node, TupleLiteral):
            staged = self._staged_parts_expr(
                value_node, value_node.elements, lambda: lower(value_node))
            if staged is not None:
                return staged
            integers = self._security_arm_integers(value_node)
            if integers:
                # A missing whole number becomes a double at its own width,
                # before std::make_tuple takes it for a plain number.
                parts = [self._tuple_literal_element(part) for part in value_node.elements]
                return "std::make_tuple({})".format(", ".join(
                    self._coerce_double_slot(part, None) if index in integers else part
                    for index, part in enumerate(parts)))
        tuple_types = self._tuple_slot_types(target_cpp_type)
        if (tuple_types and isinstance(value_node, TupleLiteral)
                and any(self._tuple_position_widens_narrow_na(element, cpp_type)
                        for element, cpp_type in zip(value_node.elements, tuple_types))):
            # A position joined to int64_t from a 32-bit integer element that can
            # be na: that element widens na-preservingly, and the elements of the
            # other positions keep the conversions they get below.
            elements = []
            for element, cpp_type in zip(value_node.elements, tuple_types):
                if self._tuple_position_widens_narrow_na(element, cpp_type):
                    elements.append(self._coerce_int_slot(
                        self._visit_expr(element), element, "int64_t"))
                elif cpp_type in ("double", "int"):
                    elements.append(self._tuple_number(element, cpp_type))
                else:
                    elements.append(self._tuple_literal_element(element))
            return f"std::make_tuple({', '.join(elements)})"
        if (tuple_types and isinstance(value_node, TupleLiteral)
                and any((cpp_type == "double"
                         and (self._integer_na_operand(element)
                              or self._index_int_makes_double(element)))
                        # An int the emission holds as a double (an int that can
                        # be na) must not narrow implicitly into an int slot.
                        or (cpp_type == "int"
                            and self._emitted_value_is_double(element))
                        for element, cpp_type in zip(value_node.elements, tuple_types))):
            elements = [
                self._tuple_number(element, cpp_type) if cpp_type in ("double", "int")
                else self._index_int_in_slot(element, self._visit_expr(element))
                for element, cpp_type in zip(value_node.elements, tuple_types)
            ]
            return f"std::make_tuple({', '.join(elements)})"
        if tuple_types and isinstance(value_node, FuncCall):
            func_name, namespace = self._resolve_callee(value_node.callee)
            info = self._func_info_map.get(func_name) if namespace is None else None
            if info is not None and info.returns_tuple:
                with self._called_int_widths(info, value_node):
                    source_types = self._infer_tuple_types(info.node, len(tuple_types))
                # A position joined to int64_t from a callee's int element widens
                # na-preservingly too: the tuple converts element by element.
                if any((target == "double" and source in ("int", "int64_t"))
                       or (target == "int64_t" and source == "int")
                       for target, source in zip(tuple_types, source_types)):
                    elements = [
                        self._coerce_int_slot(
                            f"std::get<{index}>(_pf_raw)", None, target,
                        ) if target == "double" and source in ("int", "int64_t")
                        else na_preserving_int_cast(
                            f"std::get<{index}>(_pf_raw)", "int64_t",
                        ) if target == "int64_t" and source == "int"
                        else f"std::get<{index}>(_pf_raw)"
                        for index, (target, source) in enumerate(
                            zip(tuple_types, source_types))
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
                return f"{target_cpp_type}{{}}"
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

    def _unpinned_read(self, node: ASTNode) -> str:
        """A read of a request no data is pinned for
        (``external_requests``): the run stops with the request named, and
        the value the expression would have is only there for its type. A
        request lowered onto pinned data stops the run so only when its data
        is missing (``_request_data_missing``)."""
        notes = node.annotations
        marker = notes[UNPINNED_ANNOTATION]
        node.annotations = {k: v for k, v in notes.items() if k != UNPINNED_ANNOTATION}
        try:
            value = self._visit_expr(node)
        finally:
            node.annotations = notes
        stop = request_stop(marker)
        if "ref" in marker:
            # Evaluated first: a recorded request sets its flag where it is
            # evaluated, which may be this read.
            return (f"([&]() {{ auto _pf_read = {value}; "
                    f"if ({self._request_data_missing(marker['ref'])}) {stop}; "
                    f"return _pf_read; }}())")
        return (f'([&]() {{ {stop}; '
                f"return {value}; }}())")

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
                return str(val)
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
        # Series var — read current value
        safe = self._call_site_var_name(node, self._safe_name(name))
        if self._binding_is_series(name, safe):
            return f"{safe}[0]"
        binding = self.ctx.identifier_decl_bindings.get(id(node))
        # Safety net: by here the name resolved to none of the builtins,
        # constants, parameters, or declared variables handled above, so
        # ``return safe`` would emit a bare identifier that is an *undeclared
        # C++ symbol* (e.g. ``x = ask;``, ``x = undefined_var;``). That is a
        # silent miscompile — g++ fails against generated C++ with no Pine
        # line. Reject loudly. (Like the call-site guard in visit_call.py,
        # this branch only fires on input that already failed to compile, so
        # the all-green corpus never exercises it.)
        if binding is None and not self._ident_is_resolvable(name):
            self._unknown_variable_error(node, name)
        return safe

    def _unknown_variable_error(self, node: ASTNode, name: str) -> None:
        parameter = (node.annotations or {}).get(PAYLOAD_PARAMETER)
        if parameter is not None:
            helper, request_name, origin = parameter
            error = CompileError([self._codegen_error_diagnostic(node, *render_diagnostic(
                "PF-E3112", {"name": name, "helper": helper, "request_name": request_name},
            ))])
            error.unbound_request = origin
            raise error
        hint = None
        if name in _REALTIME_ONLY_VARS:
            hint = (f"'{name}' is a realtime-only Pine v6 builtin with no "
                    f"value in a batch backtest.")
        self._codegen_error(
            node,
            f"Unknown variable '{name}' — not a PineForge builtin or a "
            f"declared variable.",
            hint=hint,
        )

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
        """Read the resolved currency, or the chart's quote currency."""
        currency = None
        for statement in self.ctx.ast.body:
            if isinstance(statement, StrategyDecl):
                currency = (statement.annotations or {}).get(DECLARATION_CONSTANTS, {}).get("currency")
                break
        if isinstance(currency, NamedConstant):
            currency = currency.value
        if isinstance(currency, str) and currency != "NONE":
            return self._visit_expr(StringLiteral(value=currency))
        return "syminfo_.currency"

    def _refuse_unknown_member(self, node: MemberAccess, code: str = "PF-E5105") -> None:
        """Name the entire undeclared identifier, including its namespace."""
        self._codegen_error(name_span(node), *render_diagnostic(
            code, {"name": member_path(node)}))

    def _refuse_unknown_field(self, node: MemberAccess) -> None:
        """The receiver is a value, so only the field name is missing."""
        self._codegen_error(name_span(node), *render_diagnostic(
            "PF-E5106", {"name": node.member}))

    @staticmethod
    def _period_cpp(node: MemberAccess, timeframe: str) -> str:
        """A single calendar unit may omit its multiplier; minutes and seconds never do."""
        if (node.annotations or {}).get("period_format") is PeriodFormat.CALENDAR_UNIT:
            return (
                "([](const std::string& _pf_timeframe_arg) { return "
                "!_pf_timeframe_arg.empty() && tf_multiplier(_pf_timeframe_arg) == 1 && "
                "(tf_is_daily(_pf_timeframe_arg) || tf_is_weekly(_pf_timeframe_arg) || "
                "tf_is_monthly(_pf_timeframe_arg)) "
                "? _pf_timeframe_arg.substr(_pf_timeframe_arg.size() - 1) : _pf_timeframe_arg; }"
                f"({timeframe}))"
            )
        return timeframe

    def _visit_member_access(self, node: MemberAccess) -> str:
        from ..drawing_all import drawing_all_refusal
        owner_spec = self._type_spec_from_expr(node.object)
        ns = ValueBindings.namespace_name(node.object, owner_spec=owner_spec)
        # UDT field whose type was a drawing primitive (label/line/box/
        # linefill/polyline/table/chart.point) — the field is dropped from
        # the emitted struct, so a raw ``recv.field`` would fail to compile.
        # Emit a labelled zero placeholder so any read site stays well-formed.
        # See: pineforge-codegen issue #10.
        if ns is None and self._is_omitted_udt_field(node):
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
            if (self._udt_array_field_cpp(field_spec, owner_spec.name) is not None
                    and node is not getattr(self, "_udt_assignment_target", None)):
                # A ``_PFArrayField<T>``: every read, element write and method
                # call reaches the array it holds.
                return f"(*{field})"
            return field
        if ns is not None:
            kind = drawing_all_kind(node)
            if kind is not None:
                if kind == "polyline":
                    self._codegen_error(node, drawing_all_refusal(kind))
                note_list(self, node, f"std::vector<{DRAWING_TYPE_TO_CPP[kind]}>", None)
                return self._emit_drawing_all_snapshot(kind)
            sizing = self._builtin_sizing_constant(node)
            if sizing is not None:
                return self._visit_expr(StringLiteral(value=sizing.value))
            constant = constant_value(ns, node.member)
            if constant is not None:
                value = (node.annotations or {}).get(DRAWING_OPTION_SPELLING, constant.value)
                return f'std::string("{self._cpp_string_escape(value)}")'
            constants = NAMESPACE_CONSTANTS.get(ns)
            if constants is not None and node.member in constants:
                return constants[node.member]
            if ns == "alert" and node.member in ALERT_FREQ_VALUES:
                # TradingView's const string values (its own tape spells them).
                return f'std::string("{ALERT_FREQ_VALUES[node.member]}")'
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
                    return "position_entry_name()"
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
                    # undeclared member. Regression: nightowlxtrader-azt — a live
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
                            if node.member == "vwap":
                                # Same implicit tail as TA_IMPLICIT_APPEND["vwap"]:
                                # the symbol clock keys the Daily anchor reset.
                                # The bare property is the VWAP of hlc3 (Pine
                                # v6 reference; a recorded daily US-stock probe:
                                # TradingView's read equals hlc3 on
                                # a daily bar), never of the close.
                                _hlc3 = "((current_bar_.high + current_bar_.low + current_bar_.close) / 3.0)"
                                args = (
                                    f"{_hlc3}, current_bar_.volume, current_bar_.timestamp"
                                    " PF_VWAP_SESSION_ANCHOR_ARGS(syminfo_.timezone, syminfo_.session)"
                                )
                            else:
                                args = TA_IMPLICIT_COMPUTE_FULL[node.member]
                            return self._ta_step_cpp(self._ta_member_name(site), args)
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
                    return 'main_period()'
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
                if node.member == "ishistory":
                    return "true"
                if node.member == "isrealtime":
                    return "false"
                if node.member == "islastconfirmedhistory":
                    self._order_shape_host_reads.add("barstate_islast_")
                    return "barstate_islast_"
            if ns == "session":
                if node.member == "regular":
                    return 'std::string("regular")'
                if node.member == "extended":
                    return 'std::string("extended")'
                # session.isfirstbar / islastbar mark the chart's session day,
                # which the engine widens by the pre- and post-market bars an
                # extended-hours chart holds, and session.isfirstbar_regular /
                # islastbar_regular the regular session's day: the host's
                # session_is*bar_ and session_is*bar_regular_ facts
                # (tests/test_e2e_session_ismarket.py).
                if node.member in ("ismarket", "ispremarket", "ispostmarket"):
                    # A chart bar is in market when the kernel's in-session
                    # fact holds it (session_ismarket_): the bar read at its
                    # interval's first eligible instant, so a bar that opens
                    # in a break and holds the reopen is in market, as
                    # TradingView's TSE:7203 and CBOT:ZC1! 60-minute tapes
                    # flag it, and a D/W/M bar is
                    # (tests/test_e2e_session_windows.py). A run without a
                    # timeframe gets no such fact (script_tf_ is empty); there
                    # the session calendar answers at the bar's open
                    # (codegen/session_market.py). The time-of-day predicates
                    # read the instant alone: ismarket's reads a bar that
                    # opens in a break out of market. Before the engine change,
                    # it also missed the Sunday evening open of a ":23456" session
                    # and every "0000-2400" bar
                    # (tests/test_e2e_session_ismarket.py).
                    # A bar in market is in neither extended session; off it,
                    # the engine's windows decide. A request.security payload
                    # runs on its own bars, whose timeframe the chart's facts
                    # do not describe, so it keeps the predicates at the
                    # security bar's time, with a warning.
                    args = "(syminfo_.session, syminfo_.timezone, current_bar_.timestamp)"
                    # The three literal members above close this callee set.
                    predicate = f"pine_session_{node.member}{args}"
                    if self._security_payload_depth:
                        if id(node) not in self._warned_security_session_sites:
                            self._warned_security_session_sites.add(id(node))
                            # A bar that opens in a break and holds the reopen
                            # is in market (the chart's reading); pre- and
                            # post-market read a break as neither. A D/W/M bar
                            # holds whole session days, where the predicate
                            # reads its open's time of day.
                            daily = {"ismarket": "always in market",
                                     "ispremarket": "never pre-market",
                                     "ispostmarket": "never post-market"}[node.member]
                            opens = ("a bar that opens in a session break and holds "
                                     "the reopen reads as out of market, and "
                                     if node.member == "ismarket" else "")
                            self._codegen_warning(
                                node,
                                f"session.{node.member} inside request.security keeps "
                                "the time-of-day predicate at the security bar's open "
                                f"time, which can differ from TradingView: {opens}"
                                f"a D/W/M bar, {daily} on TradingView, reads its "
                                "open's time of day. The chart's own session flags "
                                "read the engine's session facts.",
                            )
                        return predicate
                    self._uses_session_market = True
                    ismarket = ("(script_tf_.empty() ? _pf_session_market_(syminfo_.session, "
                                "syminfo_.timezone, script_tf_, current_bar_.timestamp) "
                                ": session_ismarket_)")
                    if node.member == "ismarket":
                        return ismarket
                    return f"(!{ismarket} && {predicate})"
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
                    return f"_pf_derive_main_tickerid(this->{self._chart_tickerid_member}, syminfo_.tickerid)"
                _syminfo = SYMINFO_MEMBER_MAP.get(node.member)
                if _syminfo is not None:
                    return _syminfo
                # The support checker refuses a syminfo.* member outside
                # SUPPORTED_SYMINFO (== frozenset(SYMINFO_MEMBER_MAP)) with
                # the same code, but only warns in a switch arm, so the
                # emitter refuses it too.
                self._codegen_error(expr_start(node), *render_diagnostic(
                    "PF-E1081", {"member": node.member}))
            if ns == "color" and node.member in COLOR_CONST_MAP:
                return COLOR_CONST_MAP[node.member]
            if ns == "table" and node.member == "all":
                # Table handles have no snapshot storage yet.
                return "0"

        # Handle nested member access: strategy.oca.reduce, strategy.closedtrades.profit(), etc.
        if isinstance(node.object, MemberAccess):
            if isinstance(node.object.object, Identifier):
                outer_ns = ValueBindings.namespace_name(node.object.object)
                if outer_ns == "strategy":
                    sub = node.object.member
                    # strategy.commission.percent, strategy.oca.*, strategy.direction.*
                    kind = self._order_group_kind(node)
                    if kind is not None:
                        # The order turns the text into the host's number.
                        return f'std::string("{kind}")'
                    if sub == "direction":
                        value = STRATEGY_DIRECTION_VALUES.get(node.member)
                        if value is not None:
                            return f'std::string("{self._cpp_string_escape(value)}")'
                    if sub == "commission":
                        if node.member == "percent":
                            return "0"
                        if node.member == "cash_per_order":
                            return "1"
                        if node.member == "cash_per_contract":
                            return "2"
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

        # Try constants, drawing collections and declared enums before
        # reporting an unknown member. A missing style has no default value.
        if ns == "dayofweek":
            self._refuse_unknown_field(node)
        if (ns in NAMESPACE_CONSTANTS or ns in ENUM_CONSTANT_VALUES or ns in STRING_CONSTANT_VALUES
                or ns in DRAWING_STYLE_NS or ns in SKIP_NAMESPACES
                or ns in ("barstate", "session", "color")):
            self._refuse_unknown_member(node)

        # No record field or namespace member matched. Only chart.point
        # exposes raw host fields here.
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
                recv_spec = self._type_spec_from_expr(node.object)
                tuple_cpp = getattr(
                    self, "_tuple_binding_cpp_types_by_name", {}
                ).get(name)
                point = (
                    (recv_spec is not None and recv_spec.name == "chart.point")
                    or self._infer_type(node.object) == "ChartPoint"
                    or tuple_cpp == "ChartPoint"
                )
                # ChartPoint exposes only these three fixed C++ fields.
                if point and node.member in ("time", "index", "price"):
                    safe = self._call_site_var_name(
                        node.object, self._safe_name(name)
                    )
                    return f"{safe}.{node.member}"
                full = f"{name}.{node.member}"
                self._codegen_error(
                    node,
                    f"{full}(...) is not implemented in PineForge runtime.",
                )
            if name not in self.ctx.series_vars:
                # Unknown identifier — likely an enum value
                return _MemberFallback(
                    f'std::string("{self._cpp_string_escape(node.member)}")'
                )
        recv_spec = self._type_spec_from_expr(node.object)
        point = (
            (recv_spec is not None and recv_spec.name == "chart.point")
            or self._infer_type(node.object) == "ChartPoint"
        )
        # The expression receiver uses the same closed ChartPoint field set.
        if point and node.member in ("time", "index", "price"):
            return f"{obj}.{node.member}"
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
        # Inlined compile-time constants (non-input known vars) never hold na.
        if (isinstance(node, Identifier)
                and node.name in self._known_vars
                and node.name not in self._input_backed_vars
                and not self._known_var_is_lexically_shadowed(node.name)):
            return None
        return "int" if cpp_type in ("int", "int64_t") else "float"

    def _emit_na_relational(self, op: str, left: str, right: str, ordered_na: str) -> str:
        """Compare operands inferred as integers, evaluating each once.

        Both ``==`` and ``!=`` are false if either operand is na according
        to the engine. For ordering, an operand stored as a float is missing
        only if it is NaN; all other operands keep the engine's na test.
        """
        return (f"([&]{{ auto _pna_l = ({left}); auto _pna_r = ({right}); "
                f"{ordered_na}"
                f"return !is_na(_pna_l) && !is_na(_pna_r) && "
                f"(_pna_l {op} _pna_r); }}())")

    def _emit_float_relational(self, op: str, left: str, right: str, ordered_na: str) -> str:
        """Emit Pine's na-aware float comparator with its fixed equality band.

        Evaluate each operand once. An integer na or a floating NaN makes
        every comparison false. For finite values, compare as doubles: a
        difference of at most ``1e-10`` counts as equal and suppresses strict
        ordering. A difference that overflows is outside the band.

        Both ``==`` and ``!=`` require finite operands. Ordered comparisons
        test floats for NaN directly, so infinities keep their sign and like
        infinities tie even when the engine treats infinity as na.
        """
        compare = {
            "==": "_pfc_eq",
            "!=": "!_pfc_eq",
            "<": "(_pfc_l < _pfc_r) && !_pfc_eq",
            ">": "(_pfc_l > _pfc_r) && !_pfc_eq",
            "<=": "(_pfc_l < _pfc_r) || _pfc_eq",
            ">=": "(_pfc_l > _pfc_r) || _pfc_eq",
        }[op]
        finite = "std::isfinite(_pfc_l) && std::isfinite(_pfc_r)"
        band = f"std::fabs(_pfc_l - _pfc_r) <= {constant_fold.PINE_FLOAT_COMPARISON_BAND!r}"
        if op in ("==", "!="):
            equality = f"if (!({finite})) return false; bool _pfc_eq = {band}; "
        else:
            equality = f"bool _pfc_eq = (_pfc_l == _pfc_r) || ({finite} && {band}); "
        return (
            f"([&]{{ auto _pna_l = ({left}); auto _pna_r = ({right}); "
            "double _pfc_l = static_cast<double>(_pna_l); "
            "double _pfc_r = static_cast<double>(_pna_r); "
            f"{equality}{ordered_na}"
            f"return !is_na(_pna_l) && !is_na(_pna_r) && "
            f"({compare}); }}())"
        )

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
        Non-relational operators and nonnumeric operands fall through unchanged.
        """
        wrapper = self._relational_wrapper(op, left_node, right_node)
        if wrapper is None:
            return f"({left_cpp} {op} {right_cpp})"
        ordered_na = ""
        if op in self.NONFINITE_INT_ORDERING_OPS:
            # A requested evaluator may substitute a value of a different C++ type.
            is_double = operand_is_double or self._emitted_value_is_double
            if comparison_has_double_operand(left_node, right_node, is_double):
                # Only a float needs a NaN test that keeps infinities.
                ordered_na = NAN_ONLY_IS_NA_CPP
        if wrapper == "float":
            return self._emit_float_relational(op, left_cpp, right_cpp, ordered_na)
        return self._emit_na_relational(op, left_cpp, right_cpp, ordered_na)

    # The reference types TradingView compares with == and != (TradingView
    # probe ``udth_line_eq``: by identity, a na reference included); every other
    # object or drawing type is CE10123 there.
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

    def _same_closed_trade_read(self, call: FuncCall, use: Identifier, values) -> bool:
        """A saved string can only be read back from the same ledger and row."""
        if (self._security_payload_depth or len(call.args) != 1 or call.kwargs
                or id(use) not in values.order):
            return False
        # An order can change the ledger. A different lexical block can
        # shadow an index read. Index both boundaries once per program;
        # a branch condition itself still runs in the enclosing scope.
        regions = getattr(self, "_trade_read_regions", None)
        if regions is None:
            regions = self._trade_read_regions = {}
            blocks = {}
            scopes = [None]
            region = 0
            for part, depth in iter_ast_nodes(self.ctx.ast):
                del scopes[depth:]
                scopes.append(blocks.get(id(part), scopes[-1]))
                if isinstance(part, IfStmt):
                    for body in (part.body, part.else_body):
                        blocks.update((id(stmt), id(body)) for stmt in body)
                elif isinstance(part, (FuncDef, MethodDef, ForStmt, ForInStmt, WhileStmt, SwitchStmt)):
                    scopes[-1] = id(part)
                elif isinstance(part, FuncCall):
                    if id(part) in values.index.request_scopes:
                        scopes[-1] = id(part)
                    if self._call_has_ordered_effect(part):
                        region += 1
                if isinstance(part, (Identifier, FuncCall)):
                    regions[id(part)] = region, scopes[-1]
        if regions.get(id(call)) != regions.get(id(use)):
            return False
        # A repeated getter must not replay an effect, a historical offset
        # or an index whose binding or value could now be different.
        for part, _ in iter_ast_nodes(call.args[0]):
            if isinstance(part, Identifier):
                if values.index.refs.get(id(part)) in values.index.unstable:
                    return False
            elif not isinstance(part, (NumberLiteral, UnaryOp, BinOp)) and not closed_trade_count(part):
                return False
        return True

    def _closed_trade_text_equality_operands(
        self, node: BinOp,
    ) -> tuple[FuncCall, str] | None:
        """A closed row's text and a proven, NUL-free string, in either order."""
        if node.op not in ("==", "!="):
            return None
        for read, text in ((node.left, node.right), (node.right, node.left)):
            if isinstance(read, Identifier):
                if not isinstance(self.ctx.identifier_binding_nodes.get(id(read)), VarDecl):
                    continue
            elif not isinstance(read, FuncCall):
                continue
            values = ConstantResolver.for_program(self, self.ctx.ast)
            call = values.immutable_source(read)
            if closed_trade_accessor(call) not in _CLOSED_TRADE_TEXT_EQUALS:
                continue
            value = values.plain_string_default(values.immutable_source(text))
            if (value is not None and "\0" not in value
                    and (call is read or self._same_closed_trade_read(call, read, values))):
                return call, value
        return None

    def _closed_trade_text_equals_cpp(self, node: BinOp) -> str | None:
        operands = self._closed_trade_text_equality_operands(node)
        if operands is None:
            return None
        call, value = operands
        index = self._trade_index_cpp(call)
        self._reads_trade_history = True
        escaped = f'"{self._cpp_string_escape(value)}"'
        helper = _CLOSED_TRADE_TEXT_EQUALS[call.callee.member]
        # sizeof counts the emitted bytes, including UTF-8 and escaped bytes.
        # A literal that holds a NUL is not lowered here (the operand check
        # takes NUL-free literals only): it takes the general path, which
        # builds the string with its byte count.
        comparison = (
            f"{helper}({index}, std::string_view({escaped}, "
            f"sizeof({escaped}) - 1))"
        )
        return f"!({comparison})" if node.op == "!=" else comparison

    def _visit_binop(self, node: BinOp) -> str:
        text_equals = self._closed_trade_text_equals_cpp(node)
        if text_equals is not None:
            return text_equals
        if node.op in ("==", "!="):
            identity = self._reference_equality_cpp(node)
            if identity is not None:
                return identity
        # An int-literal-only ``+ - *`` tree whose exact value leaves int32 is
        # a 64-bit Pine int (``90 * 24 * 60 * 60 * 1000`` = 7 776 000 000);
        # C++ ``int`` literal arithmetic would wrap it. Fold it here and spell
        # the value as a 64-bit literal. In-range trees are emitted as before.
        folded = self._rewritten_int_literal(node)
        if folded is not None:
            return f"static_cast<int64_t>({folded}LL)"
        if (is_long_chain(node) and self._infer_type(node) == "double"
                and self._emitted_value_is_double(node)):
            return self._long_chain_cpp(
                node, self._visit_binop_operand, self._coerce_double_slot, self._binop_cpp)
        if node.op in ("%", "/"):
            # Both lower through doubles, which hold an int product's exact
            # value: compute a product operand in 64 bits (``_lower_binop``).
            for operand in (node.left, node.right):
                if isinstance(operand, BinOp) and operand.op == "*":
                    self._wide_int_products.add(id(operand))
        left = self._visit_binop_operand(node.left, node.op, node.right)
        right = self._visit_binop_operand(node.right, node.op, node.left)
        return self._binop_cpp(node, left, right)

    @staticmethod
    def _long_chain_cpp(node: BinOp, render, to_double, join) -> str:
        """A long chain of floats, one operand after the other.

        The rounding of every step belongs to the value, so the operands may
        not be grouped another way, and a bracket for each operator would pass
        the compiler's limit. ``render(operand, operator, other)`` gives an
        operand's C++, ``to_double(cpp, operand)`` its value as a double and
        ``join(operation, left, right)`` the C++ of one operation. The chart
        and the ``request.security`` expression builder share this."""
        # Any float literal stands for the value so far: a double, never na.
        total = NumberLiteral(value=0.5)
        (_, first), *rest = chain_operands(node)
        steps = [f"double _pf_chain = {to_double(render(first, node.op, total), first)};"]
        for op, operand in rest:
            step = BinOp(left=total, op=op, right=operand, loc=node.loc)
            steps.append(
                f"_pf_chain = {join(step, '_pf_chain', render(operand, op, total))};")
        return f"([&]() -> double {{ {' '.join(steps)} return _pf_chain; }}())"

    def _binop_cpp(self, node: BinOp, left: str, right: str) -> str:
        """The C++ of one operation over its rendered operands."""
        if self._arithmetic_has_wide_int_operand(node):
            return self._left_operand_first(
                node, left, right,
                lambda left, right: self._wide_value_arithmetic_cpp(node, left, right),
            )
        if (self._int_arith_leaves_int32(node)
                and self._fold_int32_overflow_cpp(node.op, left, right) is None):
            # Both operands are 32-bit C++ ints and the value can leave
            # int32: Pine's int is 64-bit (``days * 86400000``). Operands the
            # C++ spells as int literals keep their fold (``_lower_binop``).
            return self._left_operand_first(
                node, left, right,
                lambda left, right: self._wide_int_arith_cpp(
                    node, left, right,
                    lambda left, right: self._lower_binop(node, left, right, widened=True)),
            )
        return self._left_operand_first(
            node, left, right,
            lambda left, right: self._lower_binop(node, left, right),
        )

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
            return False
        if isinstance(owner, Identifier):
            _, namespace = self._effect_builtin_callee(node)
            if (namespace, member) in _ORDERED_EFFECT_CALLS:
                return True
            if (owner.name in _DRAWING_EFFECT_NAMESPACES
                    and not member.startswith("get_")):
                return True
        if (isinstance(owner, MemberAccess) and owner.member == "risk"
                and ValueBindings.namespace_name(owner.object) == "strategy"):
            return True
        if (member.startswith(("set_", "cell_set_"))
                or member in _DRAWING_EFFECT_METHODS):
            return True
        # An extension may shadow a collection operation. Only the bound
        # receiver's method body can decide whether it writes.
        methods = self._wide_method_call_bindings().get(id(node))
        if methods:
            return any(self._callable_has_ordered_effect(info.name, tables=tables)
                       for info, _ in methods)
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

    @staticmethod
    def _is_table_call(node) -> bool:
        """Whether ``node`` calls a method of a table or a function of the
        ``table`` namespace. Such a call has no C++ value."""
        return (isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
                and ValueBindings.is_table_receiver(node.callee.object))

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
                if (drawing_all_kind(current) is not None
                        or not self._names_a_namespace(current)):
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
        members: names, not values a script can change."""
        while isinstance(node, MemberAccess):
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

    def _lower_binop(self, node: BinOp, left: str, right: str,
                     widened: bool = False, na_checked: bool = False) -> str:
        """The C++ of ``node`` over its rendered operands; ``widened`` when
        ``_visit_binop`` computes it in 64 bits already (``left`` cast)."""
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
                        and self._series_type_for(operand.name) == "std::string"):
                    # Series locals bypass the scalar local-type map. Their
                    # current slot has the same type as their history reads.
                    return "std::string"
                return inferred

            lt = _concat_type(node.left)
            rt = _concat_type(node.right)
            if lt == "std::string" or rt == "std::string":
                self._joins_texts = True

                def _as_string(rendered, inferred):
                    if inferred == "std::string":
                        return rendered
                    if inferred == "bool":
                        return f'(({rendered}) ? std::string("true") : std::string("false"))'
                    return f"std::to_string({rendered})"

                return self._rejoin_string_units(
                    f"({_as_string(left, lt)} + {_as_string(right, rt)})")
        if (node.op in ("+", "-", "*", "/", "%")
                and not widened and not na_checked
                and self._arithmetic_checks_integer_na(node)):
            return self._na_arithmetic_cpp(
                node, left, right,
                lambda a, b: self._lower_checked_binop(node, op, a, b, widened),
            )
        return self._lower_checked_binop(node, op, left, right, widened)

    def _lower_checked_binop(self, node: BinOp, op: str, left: str, right: str,
                             widened: bool) -> str:
        """The rest of ``_lower_binop``, once text and missing whole numbers
        are dealt with; ``op`` is the C++ operator."""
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
        if (node.op == "*" and not widened and id(node) in self._wide_int_products
                and self._pure_int_literal_value(node) is None
                and self._emits_int32(node.left) and self._emits_int32(node.right)):
            # Pine's int is 64-bit. A product a ``%`` or ``/`` reads reaches a
            # double whole, where the C++ ``int`` product wrapped: the
            # Park-Miller step ``(s * 48271) % 2147483647``
            # (``fixtures/tail_f_tv/int_product``). A product that can leave
            # int32 by its operands' bounds is ``widened`` already, na-aware
            # (``_visit_binop``, ``_wide_int_arith_cpp``), and keeps that
            # spelling; this covers the rest a ``%`` or ``/`` reads (an
            # ``array.get`` operand, which the bounds do not know).
            return f"((int64_t)({left}) * ({right}))"
        return self._lower_relational(op, node.left, node.right, left, right)

    def _emits_int32(self, node) -> bool:
        """Whether ``node`` is emitted as a C++ ``int`` for certain: an int
        literal, a name stored as ``int``, an element of an ``array<int>``
        (read or iterated), or a sign, sum or difference of those."""
        if isinstance(node, NumberLiteral):
            return isinstance(node.value, int) and not isinstance(node.value, bool)
        if isinstance(node, UnaryOp) and node.op in ("-", "+"):
            return self._emits_int32(node.operand)
        if isinstance(node, BinOp) and node.op in ("+", "-"):
            return self._emits_int32(node.left) and self._emits_int32(node.right)
        if isinstance(node, Identifier):
            if node.name in getattr(self, "_current_loop_vars", set()):
                # A ``for ... in`` element: an int only over an ``array<int>``.
                spec = getattr(self, "_current_loop_var_specs", {}).get(node.name)
                return (spec is not None and spec.kind == "primitive"
                        and self._type_spec_to_cpp(spec) == "int")
            return (not self._emitted_value_is_double(node)
                    and self._slot_scalar_cpp_type(node.name) == "int"
                    and self._infer_type(node) == "int")
        if isinstance(node, FuncCall):
            callee = node.callee
            if not isinstance(callee, MemberAccess) or callee.member != "get":
                return False
            receiver = (callee.object if not (
                isinstance(callee.object, Identifier) and callee.object.name == "array")
                else (node.args[0] if node.args else None))
            if not isinstance(receiver, Identifier):
                return False
            spec = self._collection_spec_for_name(receiver.name)
            return (spec is not None and spec.kind == "array" and spec.element is not None
                    and self._type_spec_to_cpp(spec.element) == "int")
        return False

    def _check_bool_observer(self, node, what: str, operands) -> None:
        """A v5 bool can be na (a comparison with na, an na literal, a bool's
        history before the first bar); PineForge's bool cannot. It reads as
        false wherever v5 casts it to a bool (TradingView's tape of
        ``xc_v5_lib``), but ``na()``, ``nz()``, ``fixnan()``,
        ``str.tostring``/``str.format`` and ``==``/``!=`` of a bool tell the
        third state apart (a v5 probe's tape outside this repository:
        ``na(b)`` true, ``b == false`` na)."""
        if self._body_ops.boolean == "two_state":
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
        return self._numeric_unary_cpp(node, operand)

    def _visit_session_history(self, node: Subscript, series_idx: str) -> str:
        """``session.<flag>[k]``: the value the flag had k bars ago at the top
        level of the script, k calls ago in a function body.

        TradingView's tapes (``tests/test_e2e_session_history.py``) read a
        top-level offset by bars, in a block and on a lazy operand too, and a
        function body's by the calls of its call site, whichever operand or
        block holds the read. A top-level read indexes the flag's Series,
        pushed on every chart bar (``_prescan_session_history``); a function
        body's indexes its emitted call site's Series, pushed at the function's
        entry (``_prepare_inline_history_members``). The requested evaluator
        builds its own history, including reads inside supported builtin
        arguments (security.py). A payload read that reaches this chart
        visitor lacks a requested buffer and is refused. So is a read
        emitted in a function the analyzer lists in
        ``session_history_unsafe`` (an unresolved method, or a function such a
        method, a request.security expression or a UDT field default reaches),
        and one with no registered Series: never shared state. The refusal waits for
        the C++ (``_settle_session_reads``): a read in an argument the codegen
        renders and leaves out refuses nothing. A read in a function this
        analysis did not clone (``session_uncloned``) asks for its clones
        instead.
        """
        flag = node.object.member
        where = next((n for n in (node, node.index, node.object)
                      if getattr(n, "loc", None) is not None), node)
        if self._security_payload_depth:
            return self._refused_session_read(
                node, where,
                f"session.{flag}[...] cannot be read here: PineForge keeps a session "
                "flag's history on the requested clock only for a read the "
                "request.security expression reaches through its own operators, "
                "not through a call's argument, a function or a variable.",
            )
        owner = self._session_call_owner.get(id(node))
        if owner is not None:
            why = (getattr(self.ctx, "session_history_unsafe", None) or {}).get(owner)
            if why:
                return self._refused_session_read(
                    node, where,
                    f"session.{flag}[...] cannot be read in {owner.split('.')[-1]}(), "
                    f"{why}: PineForge keeps a session flag's history in a function by "
                    "each of its call sites, and cannot tell this one apart.",
                )
            member = self._inline_history_member_by_key.get(
                ("session_call", owner, flag, self._current_instance_name))
            if member is not None:
                return f"{member}[{series_idx}]"
        elif flag in self._session_history_flags:
            return f"{self._session_history_member(flag)}[{series_idx}]"
        uncloned = getattr(self.ctx, "session_uncloned", None) or ()
        return self._refused_session_read(
            node, where,
            f"session.{flag}[...] is not supported here: PineForge keeps a session "
            "flag's history for the script's top level, a function body and a "
            "request.security expression that reads it.",
            owner if owner in uncloned else None,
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
    # TradingView refuses a "refused" one (CE10070). What it does with the
    # others is not recorded: a "noted" one reads the current value and is
    # reported, and a "kept" one has a lowering of its own.
    _HISTORY_KINDS = {
        "counter": "refused",  # i[1] in ``for i = 0 to 5``
        "element": "noted",  # x[1] in ``for x in values``
        "pair": "noted",  # i[1] and x[1] in ``for [i, x] in values``
        "operation": "kept",  # (i * 2)[1]
        "loop local": "kept",  # v[1], where a loop's body declares v
        "parameter": "kept",  # p[1], where p is a parameter
    }

    def _refuse_missing_history(self, node: Subscript) -> None:
        """A history read where TradingView holds no history values. ``i[0]``
        is the value itself and stays."""
        kind, name = ValueBindings.history_kind(node) or (None, None)
        if (self._HISTORY_KINDS.get(kind) != "refused"
                or constant_number(self, self.ctx.ast, node.index) == 0):
            return
        self._codegen_error(
            expr_start(node), f"Variable {name} doesn't have history values")

    def _warn_untracked_reference_history(self, node: Subscript) -> None:
        """A history read of an object or drawing reference that lowers to
        the current reference, which keeps the lowering it compiled to: the
        analyzer registered no history for it here, while TradingView reads
        the reference the variable held k bars back (fixtures/
        udt_history_tv). The variable of a ``for ... in`` loop has no history
        either, so it is noted whatever it holds; TradingView's value for it
        is not recorded."""
        if constant_number(self, self.ctx.ast, node.index) == 0:
            return
        spec = self._type_spec_from_expr(node.object)
        if spec is not None and spec.kind in ("array", "matrix"):
            # A parameter's array or matrix history (collection_history.py:
            # the earlier lowering, kept where it compiled).
            self._codegen_warning(
                node,
                f"{node.object.name}[...] reads the current {spec.kind} in "
                "PineForge because the parameter has no stored history.",
            )
            return
        if spec is None:
            return
        if node.object.name in self._current_loop_vars:
            if spec == TypeSpec.primitive("int64"):
                spec = TypeSpec.primitive("int")  # Pine has one int type.
        elif (spec.kind != "udt"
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

    def _field_written_bindings(self) -> set[tuple[int | str, str]]:
        """The declarations whose fields the script writes across all scopes."""
        cached = getattr(self, "_chart_point_writes_cache", None)
        if cached is None:
            cached = self._chart_point_writes_cache = {
                self._field_owner_binding(node.target.object)
                for node in self._walk_ast(self.ctx.ast)
                if isinstance(node, Assignment)
                and isinstance(node.target, MemberAccess)
                and isinstance(node.target.object, Identifier)
            }
        return cached

    def _refuse_mutable_chart_point_history(self, node: Subscript) -> None:
        """History of a chart.point variable the script changes a field of.
        TradingView's chart.point is an object (its history holds references,
        read as they are now: fixtures/udt_history_tv); PineForge holds one
        as a value, so its history would read a changed point's old value,
        and the field write on its history did not compile. A point no field
        write changes reads alike either way."""
        if not (isinstance(node.object, Identifier)
                and self._field_owner_binding(node.object) in self._field_written_bindings()
                and self._type_spec_from_expr(node.object)
                == TypeSpec.udt("chart.point")):
            return
        if constant_number(self, self.ctx.ast, node.index) == 0:
            return
        self._codegen_error(
            node,
            f"History of the chart.point {node.object.name} is not supported "
            "in PineForge when the script changes its fields: PineForge holds "
            "a chart.point as a value, where TradingView's history reads the "
            "point object as it is now.",
            hint="Keep the field in a variable of its own and read that "
                 "variable's history, or build a new point instead of "
                 "changing a field.",
        )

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
        self._refuse_missing_history(node)
        # An array's or a matrix's history (collection_history.py).
        collection_history = self._lower_collection_history(node)
        if collection_history is not None:
            return collection_history
        self._refuse_mutable_chart_point_history(node)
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
            # A script variable read through history in a plain UDF body: the
            # call site's own history of it.
            if id(node) in self.ctx.func_global_history_nodes:
                member = self._function_global_history_member(name)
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
                # Same Pine [k] semantics as Series in runtime/series.hpp
                return f"{safe}[{series_idx}]"
            # An array's history the analyzer annotated lowers above
            # (collection_history.py); this legacy element read is left for
            # one it never met.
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
        # run-start even when this particular expression is conditional.
        if isinstance(node.object, FuncCall):
            # ``[k]`` on a hoisted top-level lazy-edge TA call: its Series was
            # pushed unconditionally before the statement, so ``[1]`` is the
            # previous chart bar in every run mode (``_lazy_edge_ta_hoist_plan``).
            hoisted_member = self._hoisted_hist_reads.get(id(node))
            if hoisted_member is not None:
                idx_int = self._history_offset_cpp(idx, node.index)
                return f"{hoisted_member}[{idx_int}]"
            inner = self._visit_expr(node.object)
            cpp_t = self._infer_type(node.object)
            if cpp_t not in ("double", "int", "int64_t", "bool"):
                cpp_t = "double"
            # A call's object or drawing result keeps the references it
            # returned (``_history_value_cpp_type``), in the Series the
            # prepass declared.
            cpp_t = self._registered_history_handle(node) or cpp_t
            member = self._inline_history_member("hist_call", node)
            ta_site = self._get_ta_site(node.object)
            ta_name = (
                self._ta_name_from_site(ta_site)
                if ta_site is not None
                else ""
            )
            if (
                ta_site is not None
                and ta_name in {"highest", "lowest"}
                and self._ta_site_uses_precalc(ta_site)
            ):
                # Static chart Highest/Lowest sites already advance in the
                # full-bar precalculation pass, including when the source call
                # sits behind a Pine-v6 lazy boolean edge. Their direct history
                # operator must use that same chart-bar clock. Advancing only
                # ``_hist_call`` when the lazy RHS is reached changes ``[1]``
                # into "previous evaluation" and can permanently miss a first
                # qualifying signal (Filter V2's source-bound v6 oracle).
                #
                # Keep evaluation lazy: this branch only reads the immutable
                # precalculated result when the expression is reached. Dynamic
                # runs, UDF sites, and non-precalculated calls retain the
                # established call-local history fallback below.
                ta_mem = self._ta_member_name(ta_site)
                precalc = f"_precalc_{ta_mem}"
                # Both clocks index whole bars. Truncate before asking
                # whether that bar exists, including at the first valid read.
                idx_int = self._history_offset_cpp(idx, node.index)
                return (
                    f"([&]() -> {cpp_t} {{ "
                    f"if (_use_precalc) {{ "
                    f"const int _pf_hist_offset = {idx_int}; "
                    f"if (is_na(_pf_hist_offset) || _pf_hist_offset < 0 || "
                    f"_pf_hist_offset > bar_index_) "
                    f"return na<{cpp_t}>(); "
                    f"const auto _pf_hist_bar = "
                    f"static_cast<std::size_t>(bar_index_ - _pf_hist_offset); "
                    f"if (_pf_hist_bar >= {precalc}.size()) "
                    f"return na<{cpp_t}>(); "
                    f"return {precalc}[(std::size_t)_pf_hist_bar]; }} "
                    f"{cpp_t} _hv = ({inner}); "
                    f"{self._inline_history_write_cpp(member, '_hv')}"
                    f"return {member}[{idx_int}]; }}())"
                )
            idx_int = self._history_offset_cpp(idx, node.index)
            return (
                f"([&]() -> {cpp_t} {{ "
                f"{cpp_t} _hv = ({inner}); "
                f"{self._inline_history_write_cpp(member, '_hv')}"
                f"return {member}[{idx_int}]; }}())"
            )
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
        hoisted_member = self._hoisted_hist_reads.get(id(node))
        if hoisted_member is not None:
            # A reference's history below a lazy edge, pushed on every
            # execution before the statement (``_emit_lazy_call_history_hoists``).
            return f"{hoisted_member}[{self._history_offset_cpp(idx, node.index)}]"
        if compound_member is not None:
            reference_cpp = self._registered_history_handle(node)
            cpp_t = reference_cpp or self._infer_type(node.object)
            if reference_cpp is not None or cpp_t in ("double", "int", "int64_t", "bool"):
                inner = self._visit_expr(node.object)
                if cpp_t == "double":
                    # Arithmetic over whole numbers gives an integer na.
                    inner = self._coerce_int_slot(inner, node.object, cpp_t)
                idx_int = self._history_offset_cpp(idx, node.index)
                return (
                    f"([&]() -> {cpp_t} {{ "
                    f"{cpp_t} _hv = ({inner}); "
                    f"{self._inline_history_write_cpp(compound_member, '_hv')}"
                    f"return {compound_member}[{idx_int}]; }}())"
                )
        obj = self._visit_expr(node.object)
        idx_int = self._history_offset_cpp(idx, node.index)
        object_spec = self._type_spec_from_expr(node.object)
        if object_spec is not None and object_spec.kind == "array":
            return self._legacy_array_history_element(
                obj, object_spec, idx_int,
                mutable=getattr(self, "_udt_assignment_target", None) is node,
            )
        return f"{obj}[{idx_int}]"
