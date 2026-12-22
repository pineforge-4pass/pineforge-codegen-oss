"""Statement-level visitors for the codegen.

``StmtVisitor`` holds the statement-level visitors that recurse into a
function body or top-level program. ``_visit_stmt`` is the central
dispatcher: it inspects the AST node kind and delegates to one of the
statement-kind handlers (``_visit_var_decl``, ``_visit_assignment``,
``_visit_tuple_assign``, ``_visit_if``, ``_visit_for``,
``_visit_for_in``, ``_visit_while``, ``_visit_switch``) or emits a
trivial ``break;`` / ``continue;`` / expression statement directly.
The two if/switch-as-expression helpers (``_emit_body_with_assign``
and ``_visit_if_switch_expr``) live alongside the other visitors
because they recurse back into ``_visit_stmt`` for nested control
flow.

These visitors were extracted from ``base.py``'s ``CodeGen`` class as
step 8 of the codegen package refactor; behaviour is preserved
verbatim. The mixin owns no state of its own — it reads/writes only
attributes already established on the host class (``CodeGen``).

Mixin contract — host class must provide the following attributes
(all set by ``CodeGen.__init__`` or other mixins):

- ``self.ctx`` (``AnalyzerContext``): symbol table source. Reads
  ``ctx.series_vars`` to decide between ``Series<T>::push`` /
  ``Series<T>::update`` and a plain assignment.
- ``self._var_names`` (``set[str]``): names declared at module scope
  (used to drive the assignment lowering).
- ``self._global_member_vars`` (``set[str]``): non-``var`` global
  declarations emitted as class members (assignment-only path in
  ``_visit_var_decl``).
- ``self._array_vars`` / ``self._map_vars`` (``set[str]``) and
  ``self._matrix_specs`` (``dict[str, TypeSpec]``): collection-typed
  variables; ``_visit_var_decl``
  registers new entries when it sees ``array.new`` / ``map.new`` /
  ``matrix.new``.
- ``self._collection_types`` (``dict[str, TypeSpec]``):
  ``_visit_var_decl`` populates it from inferred specs.
- ``self._active_var_remap`` (``dict[str, str]``): per-call-site
  rename map for cloned function-local var/series names.
- ``self._current_loop_vars`` (``set[str]``): for-in iterator names;
  saved/restored around ``_visit_for_in`` bodies so member-access
  resolution can distinguish iterators from enum constants.
- ``self._switch_counter`` (``int``): monotonically incremented by
  ``_visit_switch`` / ``_visit_if_switch_expr`` to mint fresh
  ``__switch_val_<n>`` temporary names.
- ``self._func_names`` (``set[str]``): user-defined function names;
  consulted by ``_visit_tuple_assign`` to spot tuple-returning calls.

Sibling-mixin methods consumed via ``self``:

- ``NamingHelper`` (``codegen/helpers.py``): ``_safe_name``,
  ``_resolve_callee``, ``_get_target_name``.
- ``TypeInferer`` (``codegen/types.py``): ``_type_for_decl``,
  ``_type_spec_to_cpp``, ``_default_for_type``,
  ``_type_spec_from_expr``, ``_array_spec_for_name``,
  ``_map_spec_for_name``.
- ``TaSiteHelper`` (``codegen/ta.py``): ``_get_ta_site``,
  ``_ta_member_name``, ``_ta_compute_args_for_site``,
  ``_ta_name_from_site``.
- ``InputHelper`` (``codegen/input.py``): ``_is_input_call``,
  ``_get_input_default``, ``_get_input_title``,
  ``_input_type_to_getter``,
  ``_enforce_enum_declared_before_input_enum``.
- ``CodeGen.base``: ``_visit_expr``, ``_visit_func_call``,
  ``_is_skip_expr`` (still on the host class — the expression
  visitors and the skip-expression predicate are extracted in later
  refactor steps).

The mixin avoids importing from ``base.py`` to stay free of cycles;
all tables it needs come from ``codegen/tables.py`` and all AST
classes from ``..ast_nodes``.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import functools
import re

from ..errors import Phase
from ..left_grouping import update_parts
from ..loop_types import (
    CountedLoop, Continuation, HeaderUse, StepRule, counted_loop, for_in_element_spec,
)
from ..ast_nodes import (
    ASTNode,
    Assignment,
    BinOp,
    BreakStmt,
    ContinueStmt,
    EnumDecl,
    ExprStmt,
    ForInStmt,
    ForStmt,
    FuncCall,
    FuncDef,
    Identifier,
    IfStmt,
    ImportStmt,
    MemberAccess,
    MethodDef,
    NaLiteral,
    NumberLiteral,
    StrategyDecl,
    Subscript,
    SwitchStmt,
    Ternary,
    TupleAssign,
    TupleLiteral,
    TypeDecl,
    VarDecl,
    WhileStmt,
)
from ..symbols import PineType, TypeSpec, method_receiver_type_name
from ..analyzer.value_bindings import ValueBindings
from ..external_requests import UNPINNED_ANNOTATION
from ..operator_chains import MAX_LEFT_DEEP_OPERANDS
from ..security_contexts import ScriptIndex
from .for_loops import for_continuation
from .helpers import NA_PRESERVING_INT_TYPES, cpp_code_only, na_preserving_int_cast
from .memory_sites import note_list, note_list_variable, note_tuple_lists
from .tables import (
    ARRAY_NEW_CTORS,
    DRAWING_TYPE_TO_CPP,
    TA_RETURNS_BOOL,
    TA_TUPLE_FIELDS,
    MATRIX_RETURNING_METHODS,
    PINE_TYPE_TO_CPP,
    STRATEGY_DIRECTION_VALUES,
)

# Sentinel for "no block-scoped overlay was activated" so an empty saved map
# is still distinguishable from the no-op case.
_NO_BLOCK_REMAP = object()


@dataclass(frozen=True)
class _LoopWatchdog:
    """Names of the site handle and its automatic (never address-taken) counter."""
    timer: str
    count: str

    def tick(self, lines: list[str], indent: int) -> None:
        pad = "    " * indent
        zero = f"--{self.count} == 0"
        lines.extend((
            "#if defined(__GNUC__) || defined(__clang__)",
            f"{pad}if (::__builtin_expect({zero}, 0))",
            "#else",
            f"{pad}if ({zero})",
            "#endif",
            f"{pad}    {self.count} = {self.timer}.poll();",
        ))

    def finish(self, lines: list[str], indent: int) -> None:
        lines.append(f"{'    ' * indent}{self.timer}.finish({self.count});")


def _loop_scoped_history_flags(visit):
    """Give the outermost loop of a body the flags of the series it writes.

    A series declared or written in a loop opens its bar's history slot at
    the first reach and updates it afterwards
    (``_emit_history_series_write``); the flag that tells the two apart is a
    C++ local declared just before the OUTERMOST loop statement, so nested
    loops share it and each execution of the loop starts with the slot closed.
    The declarations are inserted once the body is emitted, when the series it
    writes are known.
    """
    @functools.wraps(visit)
    def wrapper(self, node, lines, indent, *args, **kwargs):
        if self._loop_history_flags is not None:
            return visit(self, node, lines, indent, *args, **kwargs)
        start = len(lines)
        self._loop_history_flags = flags = {}
        try:
            return visit(self, node, lines, indent, *args, **kwargs)
        finally:
            self._loop_history_flags = None
            if flags:
                pad = "    " * indent
                lines[start:start] = [f"{pad}bool {flag} = false;" for flag in flags.values()]
    return wrapper


class StmtVisitor:
    """Statement-level visitor methods shared across the codegen.

    Mixed into ``CodeGen``; not intended to be instantiated standalone.
    See the module docstring for the full host-class state contract."""

    # ------------------------------------------------------------------
    # Statement visitors
    # ------------------------------------------------------------------

    def _visit_stmt(self, node: ASTNode, lines: list[str], indent: int) -> None:
        if self._budget is not None:
            self._budget_visit_count += 1
            if self._budget_visit_count % 128 == 0:
                self._budget.check(node.loc, Phase.CODEGEN)
        pad = "    " * indent
        if self._emit_security_selection_stmt(node, lines, pad):
            return

        if isinstance(node, StrategyDecl):
            return
        if isinstance(node, ImportStmt):
            return
        if isinstance(node, FuncDef):
            return  # handled separately as class methods
        if isinstance(node, TypeDecl):
            return  # handled in struct emission
        if isinstance(node, EnumDecl):
            return  # handled in enum constant emission
        if isinstance(node, MethodDef):
            return  # handled as class method via FuncInfo
        if isinstance(node, VarDecl):
            is_callable_binding = (
                getattr(self, "_active_func_name", None) is not None
                and id(node) in self._callable_collection_bindings
            )
            activation_spec = (
                self._callable_collection_bindings.get(id(node))
                if is_callable_binding
                else None
            )
            if is_callable_binding and activation_spec is None:
                inferred_spec = self._type_spec_from_expr(node.value)
                if (inferred_spec is not None
                        and inferred_spec.kind in {"array", "map", "matrix"}):
                    activation_spec = inferred_spec
            previous_pending_alias = self._pending_decl_outer_alias
            primitive_shadow = (
                id(node) in self.ctx.primitive_block_shadow_types
                and id(node) not in self._direct_program_var_decl_nodes
            )
            if ((is_callable_binding or primitive_shadow)
                    and not node.is_var
                    and not node.is_varip
                    and (primitive_shadow
                         or self._collection_spec_for_name(node.name) is not None)
                    and any(
                        isinstance(part, Identifier) and part.name == node.name
                        for part in self._walk_ast(node.value)
                    )):
                safe_name = self._safe_name(node.name)
                if (not primitive_shadow
                        and node.name in self._global_collection_types
                        and node.name not in self._current_func_param_specs
                        and node.name not in self._current_func_collection_specs
                        and node.name not in self._current_loop_var_specs):
                    outer_expr = f"this->{safe_name}"
                else:
                    outer_expr = self._active_var_remap.get(safe_name, safe_name)
                occupied_alias_names = (
                    set(self._all_bound_names)
                    | set(self._collection_shadow_tmp_names)
                    | set(self._current_func_param_types)
                    | {
                        self._safe_name(param)
                        for param in self._current_func_param_types
                    }
                )
                while True:
                    alias = (
                        f"_pf_outer_{safe_name}_"
                        f"{self._collection_shadow_tmp_counter}"
                    )
                    self._collection_shadow_tmp_counter += 1
                    if alias not in occupied_alias_names:
                        break
                self._collection_shadow_tmp_names.add(alias)
                lines.append(f"{pad}auto& {alias} = {outer_expr};")
                self._pending_decl_outer_alias = {
                    **previous_pending_alias,
                    node.name: alias,
                }
            written_from = len(lines)
            try:
                self._visit_var_decl(node, lines, pad)
            finally:
                self._pending_decl_outer_alias = previous_pending_alias
            note_list_variable(self, node, lines[written_from:], pad)
            self._enter_local_array_history(node, lines, pad)
            if primitive_shadow:
                # Inputs and expression-valued declarations can return before
                # the general declaration path remembers their scalar type.
                self._current_func_local_types[node.name] = self._type_for_decl(node)
            if is_callable_binding:
                self._activate_callable_collection_binding(
                    node.name,
                    activation_spec,
                )
            metadata = getattr(
                self.ctx, "var_member_metadata_by_node", {}
            ).get(id(node))
            if metadata is not None:
                member_name = metadata[1]
                if member_name != node.name:
                    # The declaration RHS was emitted against the inherited
                    # binding.  Only now activate the collision-safe member for
                    # later statements in this exact lexical block.
                    exact_storage = self._safe_name(member_name)
                    # A callable variant may already map the exact member to a
                    # per-call-site clone (``x__blk1`` -> ``x__blk1_cs1``).
                    # Preserve that outer clone mapping when exposing the raw
                    # lexical spelling after the declaration.
                    exact_storage = self._active_var_remap.get(
                        exact_storage, exact_storage
                    )
                    self._active_var_remap = dict(self._active_var_remap)
                    self._active_var_remap[self._safe_name(node.name)] = (
                        exact_storage
                    )
                drawing_info = self._drawing_var_decl_info_by_node.get(id(node))
                if (drawing_info is not None
                        and drawing_info.get("is_callable_scoped")):
                    raw_safe = self._safe_name(node.name)
                    storage = self._active_var_remap.get(
                        raw_safe, self._safe_name(member_name)
                    )
                    if storage.startswith("this->"):
                        storage = storage[len("this->"):]
                    self._active_var_remap = dict(self._active_var_remap)
                    self._active_var_remap[raw_safe] = f"this->{storage}"
                self._lexical_series_bindings[node.name] = (
                    self._safe_name(member_name)
                    in self._series_var_member_names
                )
            else:
                self._lexical_series_bindings[node.name] = (
                    self._decl_binding_is_series(id(node), node.name)
                )
            if id(node) not in self._direct_program_var_decl_nodes:
                self._lexical_known_var_tombstones.add(node.name)
            decl_spec = getattr(
                self.ctx, "var_member_type_specs_by_node", {}
            ).get(id(node))
            if decl_spec is None:
                decl_spec = (
                    self._type_spec_from_hint_name(node.type_hint)
                    if node.type_hint
                    else self._type_spec_from_expr(node.value)
                )
            self._lexical_drawing_types[node.name] = (
                DRAWING_TYPE_TO_CPP.get(decl_spec.name)
                if decl_spec is not None and decl_spec.kind == "udt"
                else None
            )
            self._lexical_udt_types[node.name] = (
                decl_spec.name
                if (decl_spec is not None
                    and decl_spec.kind == "udt"
                    and decl_spec.name in self._udt_defs)
                else None
            )
            if (
                node.name == "map"
                and getattr(self, "_block_map_visibility_depth", 0) > 0
            ):
                # The declaration RHS was emitted against the outer lexical
                # state. Only subsequent statements in this exact block see
                # the new ``map`` value; block pop restores sibling/outside
                # visibility.
                self._block_map_binding_visible = True
        elif isinstance(node, Assignment):
            self._visit_assignment(node, lines, pad)
        elif isinstance(node, TupleAssign):
            written_from = len(lines)
            self._visit_tuple_assign(node, lines, pad)
            with self._ordinary_int_reads():
                tuple_cpp_types = self._tuple_binding_cpp_types(node)
            tuple_cpp_types = [
                self._index_int_type(cpp_type, (id(node), name))
                for name, cpp_type in zip(node.names, tuple_cpp_types)]
            note_tuple_lists(self, node, tuple_cpp_types, lines[written_from:], pad)
            tuple_array_specs = {}
            for name, cpp_type in zip(node.names, tuple_cpp_types):
                if cpp_type.startswith("std::vector<") and cpp_type.endswith(">"):
                    element = cpp_type[len("std::vector<"):-1]
                    hint = {"double": "float", "std::string": "string"}.get(
                        element, element)
                    spec = (TypeSpec.primitive("int64") if element == "int64_t"
                            else self._type_spec_from_hint_name(hint))
                    if spec is not None:
                        tuple_array_specs[name] = TypeSpec.array(spec)
            for name in node.names:
                if name and name != "_":
                    spec = self._array_widths.bindings.get((id(node), name))
                    if (spec is not None
                            or getattr(self, "_active_func_name", None) is not None):
                        self._activate_callable_collection_binding(
                            name, spec if spec is not None
                            else tuple_array_specs.get(name))
                    elif name in tuple_array_specs:
                        self._collection_types[name] = tuple_array_specs[name]
                        self._array_vars.add(name)
            scalar_names = [
                name
                for name in node.names
                if name
                and name != "_"
                and not self._decl_binding_is_series(id(node), name)
            ]
            if any(
                self._safe_name(name) in self._active_var_remap
                for name in scalar_names
            ):
                # Tuple declarations are lexical bindings.  A scalar element
                # must shadow any same-spelled Series storage inherited from a
                # broad callable call-site remap; otherwise a later read can
                # silently resolve to an unrelated ``x_csN`` member even
                # though the structured binding declared a local ``x``.
                self._active_var_remap = dict(self._active_var_remap)
                for name in scalar_names:
                    self._active_var_remap.pop(self._safe_name(name), None)
            for index, name in enumerate(node.names):
                if name and name != "_":
                    binding_cpp_type = (
                        tuple_cpp_types[index]
                        if index < len(tuple_cpp_types)
                        else "double"
                    )
                    # Use this element's returned type, including an escaped
                    # record name. Every other type masks an outer record.
                    self._lexical_udt_types[name] = self._udt_names_by_cpp_type.get(
                        binding_cpp_type
                    )
                    if self._decl_binding_is_series(id(node), name):
                        if (binding_cpp_type == "int64_t"
                                and self._requested_tuple_epoch_value(node.value, index)):
                            binding_cpp_type = self._series_type_for(name)
                    else:
                        binding_cpp_type = self._plain_member_types.get(
                            (id(node), name), binding_cpp_type)
                    self._tuple_binding_cpp_types_by_name[name] = binding_cpp_type
                    if (getattr(self, "_active_func_name", None) is not None
                            and not self._decl_binding_is_series(
                                id(node), name
                            )):
                        self._current_func_local_types[name] = binding_cpp_type
                    self._lexical_series_bindings[name] = (
                        self._decl_binding_is_series(id(node), name)
                    )
                    if id(node) not in self._direct_program_tuple_decl_nodes:
                        self._lexical_known_var_tombstones.add(name)
        elif isinstance(node, IfStmt):
            self._visit_if(node, lines, indent)
        elif isinstance(node, ForStmt):
            self._visit_for(node, lines, indent)
        elif isinstance(node, ForInStmt):
            self._visit_for_in(node, lines, indent)
        elif isinstance(node, WhileStmt):
            self._visit_while(node, lines, indent)
        elif isinstance(node, SwitchStmt):
            self._visit_switch(node, lines, indent)
        elif isinstance(node, BreakStmt):
            lines.append(f"{pad}break;")
        elif isinstance(node, ContinueStmt):
            lines.append(f"{pad}continue;")
        elif isinstance(node, ExprStmt):
            # Intercept strategy.risk.* calls
            if isinstance(node.expr, FuncCall) and isinstance(node.expr.callee, MemberAccess):
                c = node.expr.callee
                if (isinstance(c.object, MemberAccess) and isinstance(c.object.object, Identifier)
                        and c.object.object.name == "strategy" and c.object.member == "risk"):
                    risk_func = c.member
                    _RISK_MEMBER_MAP = {
                        "max_intraday_filled_orders": (
                            "set_pine_risk_max_intraday_filled_orders", "int", "count"
                        ),
                        "max_drawdown": ("set_pine_risk_max_drawdown", "double", "value"),
                        "max_intraday_loss": ("set_pine_risk_max_intraday_loss", "double", "value"),
                        "max_position_size": ("set_pine_risk_max_position_size", "double", "contracts"),
                        "max_cons_loss_days": ("set_pine_risk_max_cons_loss_days", "int", "count"),
                    }
                    if risk_func == "allow_entry_in" and (
                        node.expr.args or "value" in node.expr.kwargs
                    ):
                        arg = (
                            node.expr.args[0]
                            if node.expr.args
                            else node.expr.kwargs["value"]
                        )
                        val = self._visit_expr(arg)
                        if (
                            isinstance(arg, MemberAccess)
                            and isinstance(arg.object, MemberAccess)
                            and isinstance(arg.object.object, Identifier)
                            and arg.object.object.name == "strategy"
                            and arg.object.member == "direction"
                            and arg.member in STRATEGY_DIRECTION_VALUES
                            and self._type_spec_from_expr(arg.object) is None
                        ):
                            direction = (
                                "1" if arg.member == "long"
                                else "-1" if arg.member == "short"
                                else "0"
                            )
                        elif self._infer_type(arg) == "std::string":
                            used = set(self._safe_name_occupied)
                            used.update(re.findall(r"\b[A-Za-z_]\w*\b", cpp_code_only(val)))
                            temporary = self._allocate_generated_cpp_name(
                                "_pf_risk_direction_value", used
                            )
                            long_value = self._cpp_string_escape(
                                STRATEGY_DIRECTION_VALUES["long"]
                            )
                            short_value = self._cpp_string_escape(
                                STRATEGY_DIRECTION_VALUES["short"]
                            )
                            direction = (
                                f"([&]() -> int {{ const std::string {temporary} = ({val}); "
                                f'return {temporary} == std::string("{long_value}") ? 1 : '
                                f'{temporary} == std::string("{short_value}") ? -1 : 0; }}())'
                            )
                        else:
                            direction = val
                        lines.append(
                            f"{pad}set_pine_risk_direction({direction});"
                        )
                        return
                    if (
                        risk_func in _RISK_MEMBER_MAP
                        and (node.expr.args or _RISK_MEMBER_MAP[risk_func][2] in node.expr.kwargs)
                    ):
                        setter, cast_type, first_param = _RISK_MEMBER_MAP[risk_func]
                        first_arg = (
                            node.expr.args[0]
                            if node.expr.args
                            else node.expr.kwargs[first_param]
                        )
                        val = self._visit_expr(first_arg)
                        if cast_type == "double":
                            # A missing int reaches the setter as a missing double.
                            val = self._coerce_int_slot(val, first_arg, cast_type)
                        # The percent flag travels with the matching setter so
                        # every risk update atomically replaces both fields.
                        if risk_func in ("max_drawdown", "max_intraday_loss"):
                            type_arg = (
                                node.expr.args[1] if len(node.expr.args) >= 2
                                else node.expr.kwargs.get("type")
                            )
                            is_pct = self._risk_type_is_percent_of_equity(type_arg)
                            if is_pct is None:
                                # Mutable aliases and computed enums must use
                                # the value at this call, not an initializer.
                                type_value = self._strategy_qty_type_arg(
                                    type_arg, "type", f"strategy.risk.{risk_func}")
                                percent_flag = (
                                    f"(({type_value}) == "
                                    "static_cast<int>(QtyType::PERCENT_OF_EQUITY))"
                                )
                            else:
                                percent_flag = "true" if is_pct else "false"
                            lines.append(
                                f"{pad}{setter}(({cast_type})({val}), "
                                f"{percent_flag});"
                            )
                        else:
                            # A missing count stays missing: (int) of a missing
                            # double is undefined, and 0 on arm64. A number the
                            # script writes can't be missing and keeps its text.
                            if cast_type == "int" and not isinstance(first_arg, NumberLiteral):
                                value = self._coerce_int_slot_with_cast(val, first_arg, cast_type)
                            else:
                                value = f"({cast_type})({val})"
                            lines.append(f"{pad}{setter}({value});")
                        return
            if self._is_skip_expr(node.expr):
                return
            # matrix.concat / m.concat as a statement: engine concat returns a
            # new matrix and is marked [[nodiscard]]. Pine semantics is mutate
            # the first argument. Capture the result back into the receiver so
            # we get the mutation AND avoid the warning.
            recv_for_concat = self._concat_receiver_name(node.expr)
            if recv_for_concat is not None:
                cpp = self._visit_expr(node.expr)
                target = self._safe_name(recv_for_concat)
                lines.append(f"{pad}{target} = {cpp};")
                return
            cpp = self._visit_expr(node.expr)
            if cpp.startswith("/* "):
                return
            # Never emit a bare invalid C++ token (e.g. type names leaked as statements).
            stripped = cpp.strip()
            if stripped == "color" or stripped.startswith("(int64_t)pine_color::"):
                return
            lines.append(f"{pad}{cpp};")

    def _risk_type_is_percent_of_equity(self, expr) -> bool | None:
        """Prove an enum through lexical aliases, or leave it for evaluation."""
        if expr is None:
            return False
        seen = set()
        while isinstance(expr, Identifier):
            index = getattr(self, "_risk_type_index", None)
            if index is None:
                index = self._risk_type_index = ScriptIndex(self.ctx.ast)
            declaration = self.ctx.identifier_binding_nodes.get(
                id(expr), index.decls.get(index.refs.get(id(expr)))
            )
            if not isinstance(declaration, VarDecl):
                return None
            binding = index.decl_binding.get((id(declaration), declaration.name))
            if binding is None or binding in seen or binding in index.reassigned:
                return None
            seen.add(binding)
            expr = declaration.value
        if (
            isinstance(expr, MemberAccess)
            and isinstance(expr.object, Identifier)
            and expr.object.name == "strategy"
            and expr.member in ("percent_of_equity", "cash")
            and self._type_spec_from_expr(expr.object) is None
        ):
            return expr.member == "percent_of_equity"
        return None

    def _concat_receiver_name(self, expr) -> str | None:
        """If ``expr`` is a Pine ``matrix.concat`` call (in either method
        form ``m.concat(other, ...)`` or namespaced form
        ``matrix.concat(m, other, ...)``) on a known matrix variable,
        return the receiver variable name. Otherwise return None.

        Engine ``PineGenericMatrix::concat`` is ``[[nodiscard]]`` and Pine
        semantics is mutate-receiver, so the statement form must be lowered
        to ``recv = recv.concat(...);``.
        """
        if not isinstance(expr, FuncCall) or not isinstance(expr.callee, MemberAccess):
            return None
        callee = expr.callee
        if callee.member != "concat":
            return None
        # m.concat(other, ...) — receiver is callee.object
        if (isinstance(callee.object, Identifier)
                and not ValueBindings.names_namespace(callee.object)):
            recv = callee.object.name
            recv_spec = self._collection_spec_for_name(recv)
            if recv_spec is not None and recv_spec.kind == "matrix":
                return recv
        # matrix.concat(m, other, ...) — receiver is first arg
        if (isinstance(callee.object, Identifier)
                and callee.object.name == "matrix"
                and expr.args
                and isinstance(expr.args[0], Identifier)):
            recv = expr.args[0].name
            recv_spec = self._collection_spec_for_name(recv)
            if recv_spec is not None and recv_spec.kind == "matrix":
                return recv
        return None

    def _nullable_collection_target_cpp_type(
        self,
        *,
        name: str | None = None,
        target_node=None,
        type_hint: str | None = None,
    ) -> str | None:
        """Return the exact nullable collection type for an RHS target.

        Declarations need the explicit hint before their lexical collection
        binding is activated; reassignments can use the active name registry,
        while UDT fields are resolved from the target expression itself.
        Arrays use their value representation here, so a typed ``na`` arm
        becomes the vector's default value.
        """
        spec = self._type_spec_from_hint_name(type_hint) if type_hint else None
        if spec is None and target_node is not None:
            spec = self._type_spec_from_expr(target_node)
        if spec is None and name is not None:
            spec = self._collection_spec_for_name(name)
        if spec is None or spec.kind not in {"array", "map", "matrix"}:
            return None
        return self._type_spec_to_cpp(spec)

    def _visit_var_decl(self, node: VarDecl, lines: list[str], pad: str) -> None:
        from .strategy_declaration import DECLARATION_ONLY_CONSTANT
        if (node.annotations or {}).get(DECLARATION_ONLY_CONSTANT):
            return
        # An array or a matrix whose history the script reads: this execution
        # of its declaration opens a slot, after closing a sibling
        # declaration's (codegen/collection_history.py).
        for statement in self._collection_history_decl_statements(node):
            lines.append(f"{pad}{statement}")
        member_meta = getattr(
            self.ctx, "var_member_metadata_by_node", {}
        ).get(id(node))
        if member_meta is not None:
            declaration_is_series = (
                self._safe_name(member_meta[1])
                in self._series_var_member_names
            )
        else:
            declaration_is_series = (
                self._decl_binding_is_series(id(node), node.name)
            )
        # Primitive runtime var/varip initializers execute at the declaration
        # site under a dedicated once flag. This preserves source order (a
        # preceding input/plain/TA declaration is already available) and Pine's
        # first-entry semantics for declarations nested in conditional blocks.
        # Aggregates that depend on statement results share this guard;
        # independent constructors retain their specialized preamble paths.
        if node.is_var or node.is_varip:
            info = self._runtime_scalar_var_init_by_node.get(id(node))
            if info is not None:
                member_name = info["member_name"]
                target = self._safe_name(member_name)
                if self._active_var_remap and target in self._active_var_remap:
                    target = self._active_var_remap[target]
                flag = self._runtime_var_init_flags.get(
                    (info["node_id"], target),
                    info["flag"],
                )
                target_expr = (
                    f"this->{target}"
                    if info.get("is_callable_scoped")
                    else target
                )
                flag_expr = (
                    f"this->{flag}"
                    if info.get("is_callable_scoped")
                    else flag
                )
                previous_input_name = self._current_input_var_name
                self._current_input_var_name = node.name
                # A typed array declaration, including a ``var`` int array that
                # stores epoch milliseconds, must make its one-shot constructor
                # spell the same type (visit_call array.new_* / array.from).
                previous_ctor_target = getattr(self, "_array_ctor_target_name", None)
                previous_ctor_expected = getattr(self, "_array_ctor_expected", None)
                previous_slot = getattr(self, "_selection_slot", None)
                self._array_ctor_target_name = node.name
                try:
                    type_spec = info.get("type_spec")
                    if (
                        node.type_hint
                        and type_spec is not None
                        and type_spec.kind == "array"
                    ):
                        self._array_ctor_expected = (
                            node.value,
                            self._widen_array_spec_for_name(node.name, type_spec),
                        )
                    target_cpp_type = info.get("drawing_cpp")
                    if (
                        target_cpp_type is None
                        and type_spec is not None
                        and type_spec.kind in {"map", "matrix"}
                    ):
                        target_cpp_type = self._type_spec_to_cpp(type_spec)
                    if (info.get("statement_ordered_aggregate")
                            and type_spec.kind == "udt"):
                        target_cpp_type = self._type_spec_to_cpp(type_spec)
                    if (
                        target_cpp_type is not None
                        and type_spec is not None
                        and type_spec.kind in {"map", "matrix"}
                        and isinstance(node.value, (IfStmt, SwitchStmt))
                    ):
                        lines.append(f"{pad}if (!{flag_expr}) {{")
                        self._visit_if_switch_expr(
                            node.value,
                            target_expr,
                            lines,
                            len(pad) // 4 + 1,
                            target_cpp_type=target_cpp_type,
                        )
                        # The flag belongs after the complete selection.  If it
                        # were emitted in an individual branch, unmatched paths
                        # or later arms could retry a Pine ``var`` initializer,
                        # violating first-reach / one-time semantics.
                        lines.append(f"{pad}    {flag_expr} = true;")
                        lines.append(f"{pad}}}")
                        return
                    if isinstance(node.value, (IfStmt, SwitchStmt)):
                        # Any other ``var`` whose initializer is an if/switch
                        # expression: the selection, once, at first reach. It
                        # rendered as ``/* unknown */``, which did not compile
                        # (``var string dashPos = switch dashPosInput``). A
                        # history-referenced one replaces its current slot.
                        selection_cpp_type = (
                            target_cpp_type or self._int_slot_cpp_type(member_name)
                        )
                        handle = self._handle_spec(
                            self._widen_array_spec_for_name(node.name, type_spec))
                        slot_cpp_type = (
                            selection_cpp_type if handle is None
                            else self._type_spec_to_cpp(handle)
                        )
                        indent = len(pad) // 4 + 1
                        lines.append(f"{pad}if (!{flag_expr}) {{")
                        if info.get("is_series"):
                            # The member's own element type (string, drawing
                            # or number), from its current slot: the carry
                            # has pushed the var's na there before its first
                            # reach, which an arm no case selects keeps.
                            selected = f"_pf_selection_{flag}"
                            lines.append(f"{pad}    auto {selected} = {target_expr}[0];")
                            self._selection_slot = (selected, slot_cpp_type, False)
                            self._visit_if_switch_expr(
                                node.value, selected, lines, indent,
                                target_cpp_type=selection_cpp_type,
                            )
                            lines.append(f"{pad}    {target_expr}.update({selected});")
                        else:
                            self._selection_slot = (target_expr, slot_cpp_type, False)
                            self._visit_if_switch_expr(
                                node.value, target_expr, lines, indent,
                                target_cpp_type=selection_cpp_type,
                            )
                        lines.append(f"{pad}    {flag_expr} = true;")
                        lines.append(f"{pad}}}")
                        return
                    retained_source = self._retained_alias_plan.aliases.get(member_name)
                    if retained_source is not None:
                        # An alias that follows its source into the body still
                        # needs a binding to the live array, not a vector copy.
                        init_cpp = self._retained_alias_plan.binding(self, retained_source)
                    elif target_cpp_type is not None:
                        init_cpp = self._visit_rhs_value(
                            node.value,
                            member_name,
                            target_cpp_type=target_cpp_type,
                        )
                    elif (info["ptype"] in (PineType.FLOAT, PineType.INT)
                          and isinstance(node.value, Ternary)
                          and self._selection_contains_na(node.value)):
                        init_cpp = self._visit_rhs_value(
                            node.value,
                            member_name,
                            target_cpp_type=self._int_slot_cpp_type(member_name),
                        )
                    else:
                        init_cpp = self._visit_expr(node.value)
                finally:
                    self._current_input_var_name = previous_input_name
                    self._array_ctor_target_name = previous_ctor_target
                    self._array_ctor_expected = previous_ctor_expected
                    self._selection_slot = previous_slot
                if (info.get("drawing_cpp") is None
                        and not info.get("statement_ordered_aggregate")):
                    init_cpp = self._typed_na_init(
                        init_cpp, member_name, info["ptype"]
                    )
                    init_cpp = self._coerce_int_slot(
                        init_cpp, node.value,
                        self._int_slot_cpp_type(member_name),
                    )
                lines.append(f"{pad}if (!{flag_expr}) {{")
                # A history-referenced persistent primitive is a Series<T> too,
                # not just a drawing handle.  The per-bar carry has already
                # advanced it before this declaration-site one-shot runs, so
                # replace the current slot rather than assigning a scalar to
                # the Series object (or pushing a duplicate bar).
                if info.get("is_series"):
                    lines.append(f"{pad}    {target_expr}.update({init_cpp});")
                else:
                    lines.append(f"{pad}    {self._array_journal_initializer(target_expr, init_cpp)}")
                lines.append(f"{pad}    {flag_expr} = true;")
                lines.append(f"{pad}}}")
            return

        safe = self._safe_name(node.name)
        # Apply per-call-site var remap (for function-local vars)
        if self._active_var_remap and safe in self._active_var_remap:
            safe = self._active_var_remap[safe]
        # Only the declaration owning the member writes it. Callable and
        # lexical shadows of the same spelling keep their C++ locals.
        member_type = self._plain_member_types.get((id(node), node.name))
        is_global_member = member_type is not None

        def remember_local_type(cpp_type: str | None) -> None:
            if cpp_type and not is_global_member:
                self._current_func_local_types[node.name] = cpp_type

        # Check if it is a static (non-series) global member variable already evaluated inside _inputs_initialized_ block
        is_static_global_input = False
        if is_global_member and isinstance(node.value, FuncCall) and self._is_input_call(node.value):
            func_name_i, namespace_i = self._resolve_callee(node.value.callee)
            is_static_global_input = (
                not declaration_is_series
                and not self._is_source_input(node.value)
                and node.name not in self._array_vars
                and node.name not in getattr(self, "_matrix_specs", {})
                and node.name not in getattr(self, "_map_vars", {})
                and not node.is_var
                and not node.is_varip
                and node.name not in self._global_mutable_infos
            )

        if is_static_global_input:
            # Skip, already evaluated in _inputs_initialized_ block!
            return

        # input() call — emit runtime get_input_*() lookup
        if isinstance(node.value, FuncCall) and self._is_input_call(node.value):
            func_name_i, namespace_i = self._resolve_callee(node.value.callee)

            if namespace_i == "input" and func_name_i == "enum":
                self._enforce_enum_declared_before_input_enum(node.value)
            title = self._get_input_title(node.value, var_name=node.name)
            cpp_val = self._render_input_value(node.value, func_name_i, namespace_i, title)
            if declaration_is_series:
                self._emit_history_series_write(lines, pad, safe, cpp_val)
            elif is_global_member:
                lines.append(f"{pad}{safe} = {cpp_val};")
            else:
                cpp_type = self._type_for_decl(node)
                lines.append(f"{pad}{cpp_type} {safe} = {cpp_val};")
            return

        # Array variable declarations: array.new<T>(), array.from(),
        # array.new_float() etc., plus array-returning copy/slice.
        if isinstance(node.value, FuncCall):
            func_name, namespace = self._resolve_callee(node.value.callee)
            if namespace == "array" and func_name in ARRAY_NEW_CTORS | {"new", "from", "copy", "slice"}:
                captured = self._callable_collection_bindings.get(id(node))
                hinted = self._type_spec_from_hint_name(node.type_hint)
                inferred = self._type_spec_from_expr(node.value)
                declared = (
                    hinted
                    if hinted is not None and hinted.kind == "array"
                    else (
                        captured
                        if captured is not None and captured.kind == "array"
                        else inferred
                    )
                )
                spec = self._widen_array_spec_for_name(
                    node.name,
                    declared or self._array_spec_for_name(node.name),
                )
                storage = self._array_widths.nodes.get(id(node), ())
                if not self._array_widths.wide.isdisjoint(storage):
                    spec = self._array_widths.widen(
                        self._array_widths.specs.get(id(node), spec), storage)
                previous_target = getattr(self, "_array_ctor_target_name", None)
                previous_expected = getattr(self, "_array_ctor_expected", None)
                self._array_ctor_target_name = node.name
                if (
                    (hinted is not None and hinted.kind == "array")
                    or (captured is not None and captured.kind == "array")
                    or not self._array_widths.wide.isdisjoint(storage)
                ):
                    self._array_ctor_expected = (node.value, spec)
                try:
                    init = self._visit_expr(node.value)
                finally:
                    self._array_ctor_target_name = previous_target
                    self._array_ctor_expected = previous_expected
                self._array_vars.add(node.name)
                if not self._array_widths.wide.isdisjoint(storage):
                    self._collection_types[node.name] = spec
                else:
                    self._collection_types.setdefault(node.name, spec)
                cpp_type = self._nullable_local_array_type(node) or self._type_spec_to_cpp(spec)
                if is_global_member:
                    lines.append(f"{pad}{safe} = {init};")
                else:
                    lines.append(f"{pad}{cpp_type} {safe} = {init};")
                return

        # Map variable declarations: map.new<K,V>()
        if isinstance(node.value, FuncCall):
            func_name, namespace = self._resolve_callee(node.value.callee)
            if namespace == "matrix" and func_name == "new":
                targs = self._template_args_from_call(node.value) if hasattr(node.value, "annotations") else []
                elem_spec = self._type_spec_from_hint_name(targs[0]) if targs else TypeSpec.primitive("float")
                captured = self._callable_collection_bindings.get(id(node))
                spec = (
                    captured
                    if captured is not None and captured.kind == "matrix"
                    else TypeSpec.matrix(elem_spec)
                )
                elem_spec = spec.element or elem_spec
                cpp_type = self._type_spec_to_cpp(spec)
                if len(node.value.args) > 2:
                    self._warn_narrow_int_element(
                        node.value, spec, node.value.args[2])
                if len(node.value.args) >= 2:
                    def construct() -> str:
                        r = self._visit_expr(node.value.args[0])
                        c = self._visit_expr(node.value.args[1])
                        v = (
                            self._array_init_value_expr(elem_spec, node.value.args[2])
                            if len(node.value.args) > 2
                            else self._omitted_value_expr(elem_spec)
                        )
                        return f"{cpp_type}::new_({r}, {c}, {v})"

                    init = self._staged_call_expr(node.value, construct)
                else:
                    init = f"{cpp_type}::new_(0, 0, {self._omitted_value_expr(elem_spec)})"
                self._matrix_specs[node.name] = spec
                self._collection_types[node.name] = spec
                if is_global_member:
                    lines.append(f"{pad}{safe} = {init};")
                else:
                    lines.append(f"{pad}{cpp_type} {safe} = {init};")
                return
            # ``var inv = matrix.inv(m)`` — RHS is a matrix-returning method
            # (inv / pinv / transpose / copy / submatrix / concat / diff /
            # mult / pow / eigenvectors / kron). Without this branch the LHS
            # falls through to the analyzer's default ``double`` and clang
            # rejects ``double = PineMatrix``. The RHS expression itself is
            # already lowered to the right ``m.inv()`` form by visit_call. A
            # matrix times an array is an array, declared as any other below.
            matrix_spec = None
            if namespace == "matrix" and func_name in MATRIX_RETURNING_METHODS:
                matrix_spec = (self._callable_collection_bindings.get(id(node))
                               or self._type_spec_from_expr(node.value)
                               or TypeSpec.matrix(TypeSpec.primitive("float")))
            if matrix_spec is not None and matrix_spec.kind == "matrix":
                init = self._visit_expr(node.value)
                self._matrix_specs[node.name] = matrix_spec
                self._collection_types[node.name] = matrix_spec
                cpp_type = self._type_spec_to_cpp(matrix_spec)
                if is_global_member:
                    lines.append(f"{pad}{safe} = {init};")
                else:
                    lines.append(f"{pad}{cpp_type} {safe} = {init};")
                return
            if namespace == "map" and func_name == "new":
                captured = self._callable_collection_bindings.get(id(node))
                spec = (
                    captured
                    if captured is not None and captured.kind == "map"
                    else self._type_spec_from_expr(node.value)
                        or self._map_spec_for_name(node.name)
                )
                self._map_vars.add(node.name)
                self._collection_types.setdefault(node.name, spec)
                cpp_type = self._type_spec_to_cpp(spec)
                init = f"{cpp_type}::new_()"
                if is_global_member:
                    lines.append(f"{pad}{safe} = {init};")
                else:
                    lines.append(f"{pad}{cpp_type} {safe} = {init};")
                return

        # Visual/drawing function assignments (line.new, label.new, box.new,
        # table.new, ...) are no-ops in a backtest, but the assigned variable may
        # still be referenced later (e.g. pushed into an array<line>, or used as a
        # handle by sibling set_* calls). Emit a default-valued local declaration
        # so those references compile; the value is inert. Global members are
        # already declared at class scope, so only locals need this. (Previously
        # only `table` results were declared, which dropped loop-local line/label
        # handles and produced "use of undeclared identifier".)
        if isinstance(node.value, FuncCall) and self._is_skip_expr(node.value):
            if not is_global_member:
                cpp_type = self._type_for_decl(node)
                default = "0" if cpp_type in ("int", "double") else ('std::string("")' if cpp_type == "std::string" else "false")
                lines.append(f"{pad}{cpp_type} {safe} = {default};")
            return

        # TA call
        site = self._get_ta_site(node.value)
        if site is not None:
            ta_name = self._ta_member_name(site)

            def step() -> str:
                return self._ta_step_cpp(ta_name, self._ta_compute_args_for_site(site))

            ta_expr = self._staged_call_expr(node.value, step)
            ret_type = (
                self._type_for_decl(node)
                if node.type_hint and not is_global_member
                else "bool" if self._ta_name_from_site(site) in TA_RETURNS_BOOL
                else "double"
            )
            ta_expr = self._coerce_int_slot(
                ta_expr,
                node.value,
                self._int_slot_cpp_type(
                    node.name, member_type if is_global_member else ret_type
                ),
            )
            if declaration_is_series:
                self._emit_history_series_write(lines, pad, safe, ta_expr)
            elif is_global_member:
                lines.append(f"{pad}{safe} = {ta_expr};")
            else:
                lines.append(f"{pad}{ret_type} {safe} = {ta_expr};")
            return

        # Non-var series variable — push instead of declare
        if declaration_is_series:
            target_cpp_type = self._type_for_decl(node)
            cpp_val = self._visit_rhs_value(
                node.value,
                node.name,
                target_cpp_type=(
                    target_cpp_type
                    if (target_cpp_type in DRAWING_TYPE_TO_CPP.values()
                        or target_cpp_type == "std::string")
                    else self._series_handle_cpp_type(node.name)
                ),
            )
            cpp_val = self._coerce_int_slot(
                cpp_val, node.value,
                self._int_slot_cpp_type(None, self._series_type_for(node.name)),
            )
            self._emit_history_series_write(lines, pad, safe, cpp_val)
            return

        # If/switch expression: x = if cond ... else ...
        if isinstance(node.value, (IfStmt, SwitchStmt)):
            cpp_type = member_type if is_global_member else self._type_for_decl(node)
            selection_cpp_type = (
                cpp_type
                if (cpp_type is not None
                    and (self._is_nullable_collection_cpp_type(cpp_type)
                         or cpp_type.startswith("std::vector")
                         or cpp_type in DRAWING_TYPE_TO_CPP.values()
                         or cpp_type in self._udt_names_by_cpp_type))
                else self._nullable_collection_target_cpp_type(
                    name=node.name,
                    type_hint=node.type_hint,
                )
            )
            if selection_cpp_type is None:
                selection_cpp_type = self._udt_target_cpp_type(
                    target_name=node.name,
                    type_hint=node.type_hint,
                )
            if selection_cpp_type is None:
                selection_cpp_type = self._drawing_target_cpp_type(
                    node.name,
                    cpp_type,
                )
            if selection_cpp_type is None:
                selection_cpp_type = self._int_slot_cpp_type(
                    node.name, cpp_type,
                )
            if not is_global_member:
                default = self._default_for_type(cpp_type)
                lines.append(f"{pad}{cpp_type} {safe} = {default};")
                remember_local_type(cpp_type)
            indent = len(pad) // 4
            self._visit_selection_value(
                node.value,
                safe,
                lines,
                indent,
                target_cpp_type=selection_cpp_type,
                slot_cpp_type=cpp_type,
            )
            return

        # Collection lvalue alias (BUG 2): a local bound to an existing array /
        # map / matrix lvalue (or a ternary/switch selecting same-typed ones)
        # and later MUTATED through must ALIAS the member, not value-copy — Pine
        # collections are reference types. Proven: jevondijefferson-big-breakout
        # does ``array<orderBlock> orderBlocks = internal ? internalOrderBlocks
        # : swingOrderBlocks`` then ``orderBlocks.unshift(ob)`` in three helpers;
        # the value-copy left the member arrays empty. Emit a non-rebinding C++
        # reference instead.
        if not is_global_member:
            coll_spec = self._collection_lvalue_selection_spec(node.value)
            if coll_spec is not None and self._collection_local_must_alias(node):
                cpp_type = self._type_spec_to_cpp(coll_spec)
                cpp_val = self._visit_rhs_value(node.value, node.name, target_cpp_type=cpp_type)
                # Register the local's collection kind so subsequent
                # ``.size()/.get()/.unshift()`` dispatch resolves correctly.
                self._collection_types[node.name] = coll_spec
                if coll_spec.kind == "array":
                    self._array_vars.add(node.name)
                elif coll_spec.kind == "map":
                    self._map_vars.add(node.name)
                elif coll_spec.kind == "matrix":
                    self._matrix_specs[node.name] = coll_spec
                # PineMap is itself a shared-ID handle. Copying it by value is
                # the correct alias operation and, unlike a C++ reference,
                # keeps a later local rebind local. Arrays/matrices still need
                # their established reference alias route.
                ref = "" if coll_spec.kind == "map" else "&"
                lines.append(f"{pad}{cpp_type}{ref} {safe} = {cpp_val};")
                return

        # General declaration
        cpp_type = member_type if is_global_member else self._type_for_decl(node)
        target_cpp_type = self._nullable_collection_target_cpp_type(
            name=node.name,
            type_hint=node.type_hint,
        ) if is_global_member else cpp_type
        if target_cpp_type is None:
            target_cpp_type = self._udt_target_cpp_type(
                target_name=node.name,
                type_hint=node.type_hint,
            )
        cpp_val = self._visit_rhs_value(
            node.value,
            node.name,
            target_cpp_type=target_cpp_type or cpp_type,
        )
        cpp_val = self._coerce_int_slot(
            cpp_val, node.value,
            self._int_slot_cpp_type(node.name, cpp_type),
        )
        if is_global_member:
            lines.append(f"{pad}{safe} = {cpp_val};")
        else:
            remember_local_type(cpp_type)
            lines.append(f"{pad}{cpp_type} {safe} = {cpp_val};")

    def _compound_assign_rhs(self, target_read: str, op: str, val_cpp: str,
                             target_node=None, value_node=None, *,
                             series_type: str | None = None) -> str | None:
        """RHS for a compound assignment that must NOT lower to the C++
        compound operator.

        Pine v6 ``/`` is always-float (int/int included) and ``%`` is
        fmod-like — the binary-operator lowering in visit_expr casts both
        sides to double / uses std::fmod. ``a /= b`` and ``a %= b`` must
        match those semantics (C++ ``/=`` would do integer division on int
        operands; ``%=`` does not even compile for doubles). Returns None
        for operators where the native C++ compound form is correct
        (+=, -=, *= of numbers). A text is joined by an addition, which checks
        its end; it hands its memory over and so still grows in place. A series
        is read as a copy already.
        """
        # Requested helper state has its own physical type. A missing integer
        # must be tested before operating on either operand.
        target_type = series_type or self._infer_type(target_node)
        if (op == "+=" and target_type == "std::string"
                and not self._is_na_expr(value_node)):
            self._joins_texts = True
            text = target_read if target_read.endswith("[0]") else f"std::move({target_read})"
            return self._rejoin_string_units(f"({text} + {val_cpp})")
        if (target_type != "std::string" and series_type != "double"
                and (series_type == "int64_t" or self._integer_na_operand(target_node)
                     or self._integer_na_operand(value_node))):
            expression = BinOp(left=target_node, op=op[0], right=value_node)
            return self._na_arithmetic_cpp(
                expression, target_read, val_cpp,
                lambda a, b: self._lower_binop(
                    expression, a, b, na_checked=True),
            )
        if op == "/=":
            return f"((double)({target_read}) / (double)({val_cpp}))"
        if op == "%=":
            return f"std::fmod((double)({target_read}), (double)({val_cpp}))"
        return None

    def _emit_update_by_parts(self, node: Assignment, parts, target_cpp: str,
                              lines: list[str], pad: str) -> None:
        """``target += y + z`` as ``(target + y) + z`` (``left_grouping``).

        The values come before the target, as in the other checked updates:
        they can resize the array that holds it. Each is worked out once."""
        values = [self._visit_binop_operand(part, op, node.target) for op, part in parts]
        text = "\n".join((target_cpp, *values))
        slot, value = "_pf_assign_target", "_pf_assign_value"
        while slot in text:
            slot += "_"
        while value in text:
            value += "_"
        for index, cpp in enumerate(values):
            start = "    " if index else "{ "
            lines.append(f"{pad}{start}auto {value}{index} = ({cpp});")
        lines.append(f"{pad}    auto&& {slot} = ({target_cpp});")
        joined, total = node.target, slot
        long = len(parts) >= MAX_LEFT_DEEP_OPERANDS
        if long:
            total = "_pf_chain"
            lines.append(f"{pad}    double {total} = {slot};")
        for index, (op, part) in enumerate(parts):
            name = f"{value}{index}"
            step = (self._compound_assign_rhs(total, f"{op}=", name, joined, part)
                    or f"({total} {op} {name})")
            if long:
                # A bracket for each part would pass the compiler's limit.
                lines.append(f"{pad}    {total} = {step};")
            else:
                total = step
                joined = BinOp(left=joined, op=op, right=part, loc=node.loc)
        lines.append(f"{pad}    {slot} = {total}; }}")

    def _matrix_rhs_specs(self, value: ASTNode | None) -> list[TypeSpec]:
        """Return every known concrete matrix type in an RHS selection.

        ``_type_spec_from_expr`` intentionally returns ``None`` for a
        selection whose concrete arms disagree.  Reassignment validation must
        still inspect those arms individually: otherwise
        ``matrix<int> := cond ? matrix<int> : matrix<float>`` evades the type
        check precisely because the complete selection has no unified type.
        Explicit and implicit ``na`` arms contribute no concrete type.
        """
        if self._selection_node_is_na(value):
            return []
        if isinstance(value, Ternary):
            return (
                self._matrix_rhs_specs(value.true_val)
                + self._matrix_rhs_specs(value.false_val)
            )
        if isinstance(value, IfStmt):
            return (
                self._matrix_rhs_specs(
                    self._selection_terminal_expr(value.body)
                )
                + self._matrix_rhs_specs(
                    self._selection_terminal_expr(value.else_body)
                )
            )
        if isinstance(value, SwitchStmt):
            specs: list[TypeSpec] = []
            for _case_expr, case_body in value.cases:
                specs.extend(
                    self._matrix_rhs_specs(
                        self._selection_terminal_expr(case_body)
                    )
                )
            specs.extend(
                self._matrix_rhs_specs(
                    self._selection_terminal_expr(value.default_body)
                )
            )
            return specs
        spec = self._type_spec_from_expr(value)
        return [spec] if spec is not None and spec.kind == "matrix" else []

    def _validate_matrix_reassignment(
        self,
        node: Assignment,
        target_name: str | None,
    ) -> None:
        """Reject any known matrix RHS whose element type changes the LHS.

        This check belongs to the lexical target rather than any particular
        storage representation. A matrix may be a persistent ``var``, a plain
        global member, a callable local, or a UDT field, but Pine forbids
        changing its declared element type in every case.
        """
        if node.op != ":=":
            return
        target_spec = self._type_spec_from_expr(node.target)
        if target_spec is None and target_name is not None:
            target_spec = self._collection_spec_for_name(target_name)
        if target_spec is None or target_spec.kind != "matrix":
            return
        target_label = target_name
        if target_label is None and isinstance(node.target, MemberAccess):
            target_label = node.target.member
        target_label = target_label or "<expression>"
        for rhs_spec in self._matrix_rhs_specs(node.value):
            if rhs_spec.element == target_spec.element:
                continue
            self._codegen_error(
                node,
                f"matrix '{target_label}' element type mismatch on reassignment: "
                f"expected {self._type_spec_to_cpp(target_spec)}, "
                f"got {self._type_spec_to_cpp(rhs_spec)}",
            )

    def _visit_assignment(self, node: Assignment, lines: list[str], pad: str) -> None:
        if isinstance(node.value, FuncCall) and self._is_skip_expr(node.value):
            return

        # Validate against the active lexical target before any syntax-specific
        # early return. In particular, if/switch expressions and UDT-field
        # targets otherwise bypass the ordinary identifier assignment path.
        target_name = self._get_target_name(node.target)
        self._validate_matrix_reassignment(node, target_name)
        binding = self._assignment_binding(node.target) if target_name is not None else None
        tuple_type = self._lexical_tuple_cpp_type(node.target)
        scalar_type = self._plain_member_types.get(binding) or tuple_type
        infinite = self._index_int_width(node.target) is not None
        if infinite:
            scalar_type = "double"
        binding_cpp_type = tuple_type or self._nullable_local_array_type(node.target)

        # If/switch expression in assignment: x := if cond ...
        if isinstance(node.value, (IfStmt, SwitchStmt)) and node.op == ":=":
            if self._is_omitted_udt_field(node.target):
                # There is no field to write, even in an arm that returns na.
                # Keep the receiver's effects and run just the chosen arm.
                receiver = node.target.object
                if self._expr_has_ordered_effect(receiver, tables=False):
                    lines.append(f"{pad}static_cast<void>({self._visit_expr(receiver)});")
                self._visit_stmt(node.value, lines, len(pad) // 4)
                return
            safe = (
                self._safe_name(target_name)
                if target_name
                else self._visit_mutable_expr(node.target)
            )
            safe = self._active_var_remap.get(safe, safe)
            series_target = (
                target_name is not None
                and self._binding_is_series(target_name, safe)
            )
            selection_cpp_type = binding_cpp_type
            if selection_cpp_type is None:
                selection_cpp_type = self._nullable_collection_target_cpp_type(
                    name=target_name,
                    target_node=node.target if target_name is None else None,
                )
            if selection_cpp_type is None:
                selection_cpp_type = self._udt_target_cpp_type(
                    target_name=target_name,
                    target_node=node.target if target_name is None else None,
                )
            if selection_cpp_type is None:
                selection_cpp_type = self._drawing_target_cpp_type(
                    target_name,
                    None,
                    target_node=node.target if target_name is None else None,
                )
            if selection_cpp_type is None:
                selection_cpp_type = scalar_type or self._int_slot_cpp_type(target_name)
            indent = len(pad) // 4
            saved_target = getattr(self, "_selection_series_target", None)
            self._selection_series_target = safe if series_target else None
            if series_target:
                selection_cpp_type = self._series_type_for(target_name)
            # The common writer updates Series slots; typed arms retain their
            # source-aware NA conversion and unmatched arms use the storage type.
            try:
                self._visit_selection_value(
                    node.value,
                    safe,
                    lines,
                    indent,
                    target_cpp_type=selection_cpp_type,
                    slot_cpp_type=(
                        selection_cpp_type if series_target or scalar_type is not None
                        else self._infer_type(node.target)
                    ),
                )
            finally:
                self._selection_series_target = saved_target
            return

        # Get target name
        if target_name is None:
            # Retain the existing omission of visual-only table fields.
            # Drawing and opaque polyline handles are real record members and
            # follow the typed assignment path below.
            if self._is_omitted_udt_field(node.target):
                recv = self._visit_expr(node.target.object)
                omitted = self._cpp_comment_escape(f"{recv}.{node.target.member} {node.op}")
                lines.append(f"{pad}/* drawing field assignment omitted: {omitted} ... */")
                if self._expr_has_ordered_effect(node.value, tables=False):
                    lines.append(f"{pad}static_cast<void>({self._visit_expr(node.value)});")
                return
            # General expression target (e.g., member access)
            target_cpp = self._visit_mutable_expr(node.target)
            parts = update_parts(node)
            if parts and self._udt_field_is_double(node.target):
                self._emit_update_by_parts(node, parts, target_cpp, lines, pad)
                return
            target_cpp_type = self._nullable_collection_target_cpp_type(
                target_node=node.target,
            )
            if target_cpp_type is None:
                target_cpp_type = self._udt_target_cpp_type(
                    target_node=node.target,
                )
            if target_cpp_type is None:
                target_cpp_type = self._drawing_target_cpp_type(
                    None, None, target_node=node.target,
                )
            if target_cpp_type is None:
                field_spec = self._type_spec_from_expr(node.target)
                if field_spec is not None and field_spec.kind == "array":
                    target_cpp_type = self._type_spec_to_cpp(field_spec)
            if (target_cpp_type is None and self._is_na_expr(node.value)
                    and self._udt_field_is_string(node.target)):
                # A bare na assigned to a string field is the typed string na,
                # not the numeric ``na<double>()`` (a char conversion).
                target_cpp_type = "std::string"
            val_cpp = self._visit_rhs_value(
                node.value, target_cpp_type=target_cpp_type
            )
            field_int = "double" if infinite else self._udt_field_int_cpp_type(node.target)
            array_field = self._udt_array_field_target(node.target)
            if node.op == ":=" and array_field is not None:
                # The field rebinds to the array: an alias of a stable
                # script var array, else the value moved or copied in.
                lines.append(
                    f"{pad}{target_cpp} = "
                    f"{self._udt_array_field_value(array_field, node.value, val_cpp)};")
            elif node.op == ":=":
                val_cpp = self._coerce_int_slot(val_cpp, node.value, field_int)
                if self._udt_field_is_double(node.target):
                    # An int reaching a float field keeps its na (the
                    # constructor's conversion: fixtures/array_history_tv
                    # uctor_float).
                    val_cpp = self._coerce_double_slot(val_cpp, node.value)
                lines.append(f"{pad}{target_cpp} = {val_cpp};")
            else:
                rhs = self._compound_assign_rhs(
                    target_cpp, node.op, val_cpp, node.target, node.value)
                if infinite or rhs is not None:
                    if infinite or node.op in ("+=", "-=", "*="):
                        # A checked lvalue is evaluated once, as by native compound assignment.
                        slot = "_pf_assign_target"
                        while slot in target_cpp or slot in val_cpp:
                            slot += "_"
                        value = "_pf_assign_value"
                        while value in target_cpp or value in val_cpp:
                            value += "_"
                        if infinite:
                            rhs = self._index_int_update(
                                node.target, node.op, node.value, slot, value)
                        else:
                            rhs = self._compound_assign_rhs(
                                slot, node.op, value, node.target, node.value)
                            rhs = self._coerce_int_slot(
                                rhs, node.value, field_int, value_is_double=True,
                            )
                        # C++ compound assignment evaluates the RHS before
                        # checking the target, which the RHS may have resized.
                        lines.append(f"{pad}{{ auto {value} = ({val_cpp});")
                        lines.append(f"{pad}    auto&& {slot} = ({target_cpp});")
                        lines.append(f"{pad}    {slot} = {rhs}; }}")
                        return
                    rhs = self._coerce_int_slot(
                        rhs, node.value, field_int, value_is_double=True,
                    )
                    lines.append(f"{pad}{target_cpp} = {rhs};")
                else:
                    val_cpp = self._coerce_int_slot(
                        val_cpp, node.value, field_int,
                    )
                    lines.append(f"{pad}{target_cpp} {node.op} {val_cpp};")
            return

        safe = self._safe_name(target_name)
        # Apply per-call-site var remap (for function-local vars)
        if self._active_var_remap and safe in self._active_var_remap:
            safe = self._active_var_remap[safe]

        if node.op != ":=" and infinite:
            is_series = self._binding_is_series(target_name, safe)
            rhs = self._index_int_update(
                node.target, node.op, node.value, f"{safe}[0]" if is_series else safe,
                self._visit_rhs_value(node.value, target_name, target_cpp_type="double"))
            lines.append(f"{pad}{safe}.update({rhs});" if is_series else f"{pad}{safe} = {rhs};")
        elif self._binding_is_series(target_name, safe):
            val_cpp = self._visit_rhs_value(
                node.value,
                target_name,
                target_cpp_type=(
                    self._drawing_target_cpp_type(target_name, None)
                    or self._series_handle_cpp_type(target_name)
                ),
            )
            elem_int = self._int_slot_cpp_type(
                None, self._series_type_for(target_name),
            )
            if node.op == ":=":
                val_cpp = self._coerce_int_slot(val_cpp, node.value, elem_int)
                lines.append(f"{pad}{safe}.update({val_cpp});")
            else:
                rhs = self._compound_assign_rhs(
                    f"{safe}[0]", node.op, val_cpp, node.target, node.value)
                if rhs is not None:
                    # x /= y → x.update((double)x[0] / (double)y); x %= y → fmod
                    rhs = self._coerce_int_slot(
                        rhs, node.value, elem_int, value_is_double=True,
                    )
                    lines.append(f"{pad}{safe}.update({rhs});")
                else:
                    # Compound assignment: x += y → x.update(x[0] + y)
                    self._joins_texts |= self._series_type_for(target_name) == "std::string"
                    op_char = node.op[0]  # e.g., "+" from "+="
                    combined = self._coerce_int_slot(
                        f"{safe}[0] {op_char} {val_cpp}", node.value, elem_int,
                    )
                    lines.append(f"{pad}{safe}.update({combined});")
        elif target_name in self._var_names:
            int_slot = self._int_slot_cpp_type(target_name, scalar_type)
            # A bare-``na`` reassignment must adopt the target's declared scalar
            # type (``x := na`` -> ``na<int>()`` not ``na<double>()``); otherwise
            # a double NaN is stored into an int/int64_t/bool member (UB, defeats
            # is_na<T>()). Only computed for bare na — every other RHS is
            # unaffected.
            tct = binding_cpp_type or self._nullable_collection_target_cpp_type(
                name=target_name,
            )
            if tct is None:
                tct = self._udt_target_cpp_type(target_name=target_name)
            if tct is None and self._is_na_expr(node.value):
                tct = self._na_reassign_cpp_type(target_name)
            val_cpp = self._visit_rhs_value(node.value, target_name, target_cpp_type=tct)
            if node.op == ":=":
                val_cpp = self._coerce_int_slot(val_cpp, node.value, int_slot)
                store = self._array_journal_initializer(safe, val_cpp)
                counter = self._int32_counter(binding) if int_slot == "int" else None
                step = counter.steps.get(id(node.value)) if counter is not None else None
                if step:
                    # Check the current operand, not a presumed number of
                    # bars. Outside the finite int range use the ordinary
                    # wide arithmetic and sentinel-preserving store above.
                    limit = counter.update_limit(node.value)
                    op = "+" if step > 0 else "-"
                    lines.append(f"{pad}if ({-limit} <= {safe} && {safe} <= {limit}) {{")
                    lines.append(f"{pad}    {safe} = ({safe} {op} {abs(step)});")
                    lines.append(f"{pad}}} else {{")
                    lines.append(f"{pad}    {store}")
                    lines.append(f"{pad}}}")
                else:
                    lines.append(f"{pad}{store}")
            else:
                rhs = self._compound_assign_rhs(
                    safe, node.op, val_cpp, node.target, node.value)
                if rhs is not None:
                    # ``/=`` and ``%=`` lower to an always-double form, so an
                    # int target narrows whatever the operands were.
                    rhs = self._coerce_int_slot(
                        rhs, node.value, int_slot, value_is_double=True,
                    )
                    lines.append(f"{pad}{safe} = {rhs};")
                else:
                    # Narrow the WHOLE compound expression, not the operand:
                    # ``x -= 0.5`` on an int slot truncated (x - 0.5), and
                    # truncating the operand first would round differently.
                    combined = self._coerce_int_slot(
                        f"{safe} {node.op[0]} {val_cpp}", node.value, int_slot,
                    )
                    if combined != f"{safe} {node.op[0]} {val_cpp}":
                        lines.append(f"{pad}{safe} = {combined};")
                    else:
                        lines.append(f"{pad}{safe} {node.op} {val_cpp};")
        else:
            tct = binding_cpp_type or self._nullable_collection_target_cpp_type(
                name=target_name,
            )
            if tct is None:
                tct = self._udt_target_cpp_type(target_name=target_name)
            if tct is None:
                tct = scalar_type
            if tct is None and self._is_na_expr(node.value):
                tct = self._na_reassign_cpp_type(target_name)
            val_cpp = self._visit_rhs_value(node.value, target_name, target_cpp_type=tct)
            int_slot = self._int_slot_cpp_type(target_name, scalar_type)
            if node.op == ":=":
                val_cpp = self._coerce_int_slot(val_cpp, node.value, int_slot)
                lines.append(f"{pad}{safe} = {val_cpp};")
            else:
                rhs = self._compound_assign_rhs(
                    safe, node.op, val_cpp, node.target, node.value)
                if rhs is not None:
                    # ``/=`` and ``%=`` lower to an always-double form, so an
                    # int target narrows whatever the operands were.
                    rhs = self._coerce_int_slot(
                        rhs, node.value, int_slot, value_is_double=True,
                    )
                    lines.append(f"{pad}{safe} = {rhs};")
                else:
                    # Narrow the WHOLE compound expression, not the operand:
                    # ``x -= 0.5`` on an int slot truncated (x - 0.5), and
                    # truncating the operand first would round differently.
                    combined = self._coerce_int_slot(
                        f"{safe} {node.op[0]} {val_cpp}", node.value, int_slot,
                    )
                    if combined != f"{safe} {node.op[0]} {val_cpp}":
                        lines.append(f"{pad}{safe} = {combined};")
                    else:
                        lines.append(f"{pad}{safe} {node.op} {val_cpp};")

    def _visit_tuple_assign(self, node: TupleAssign, lines: list[str], pad: str) -> None:
        # A tuple declaration writing a member whose history a sibling
        # block's declaration keeps closes that history first
        # (codegen/collection_history.py).
        for statement in self._collection_history_decl_statements(node):
            lines.append(f"{pad}{statement}")
        is_top_level = id(node) in self._direct_program_tuple_decl_nodes
        global_targets = {
            name: cpp for name in node.names
            if (cpp := self._plain_member_types.get((id(node), name))) is not None
        }
        security_result_fields: list[str] | None = None

        # Every direct Program tuple declaration writes authoritative member
        # storage, independently of history or later UDF reads. Exact node
        # ownership keeps same-spelled function/block tuples lexical.
        # Requested TA tuples additionally expose named result fields rather
        # than std::tuple elements.
        if is_top_level and isinstance(node.value, FuncCall):
            func_name, namespace = self._resolve_callee(node.value.callee)
            if namespace == "request" and func_name == "security":
                param_names = [
                    "symbol", "timeframe", "expression", "gaps",
                    "lookahead", "ignore_invalid_symbol", "currency",
                ]
                all_args = list(node.value.args)
                for idx, param_name in enumerate(param_names):
                    if param_name in node.value.kwargs:
                        while len(all_args) <= idx:
                            all_args.append(None)
                        all_args[idx] = node.value.kwargs[param_name]
                expr_node = all_args[2] if len(all_args) > 2 else None
                info = next(
                    (
                        item
                        for item in self._security_calls
                        if not item.get("is_lower_tf_array")
                        and item.get("expr_node") is expr_node
                    ),
                    None,
                )
                if info is not None:
                    ta_site = self._get_ta_site(expr_node)
                    known_ta_tuple = (
                        ta_site is not None
                        and self._ta_name_from_site(ta_site) in TA_TUPLE_FIELDS
                    )
                    if known_ta_tuple:
                        security_result_fields = TA_TUPLE_FIELDS[
                            self._ta_name_from_site(ta_site)
                        ]

        def emit_call_tuple(call_expr: str, *, decompose: bool = False) -> None:
            """Destructure once, routing exact history elements to Series.

            A structured binding always creates scalar C++ locals, which would
            shadow the class Series storage required by a later ``x[n]`` read.
            It also cannot assign an existing top-level class member. Materialize
            the tuple once whenever either case applies; ordinary lexical scalar
            elements remain locals, Series elements advance their remapped
            members, and top-level scalars assign their class storage.
            Pine's ``_`` binds nothing, but a structured binding declares
            every name: C++17 has no placeholder, and GCC rejects a second
            ``_`` in one scope (``[a, _, _] = f()``, or two tuples of one
            block) as a redeclaration. Each ``_`` gets a name of its own.
            """
            series_names = {
                name
                for name in node.names
                if name != "_"
                and self._decl_binding_is_series(id(node), name)
            }
            if not series_names and not global_targets:
                binding_names = ", ".join(
                    self._tuple_placeholder_name() if name == "_"
                    else self._safe_name(name)
                    for name in node.names
                )
                lines.append(f"{pad}auto [{binding_names}] = {call_expr};")
                return

            temp = f"_tuple_result_{self._tuple_assign_counter}"
            self._tuple_assign_counter += 1
            lines.append(f"{pad}auto {temp} = {call_expr};")
            elements = [f"{temp}_elem_{idx}" for idx in range(len(node.names))]
            if decompose:
                # An ordinary helper can forward a requested TA result
                # struct as well as a std::tuple. Decompose the materialized
                # result by reference, preserving either result's element
                # types without calling the helper again.
                lines.append(f"{pad}auto& [{', '.join(elements)}] = {temp};")
            element_types = self._tuple_binding_cpp_types(node)
            for idx, name in enumerate(node.names):
                if name == "_":
                    continue
                value = (
                    f"{temp}.{security_result_fields[idx]}"
                    if (
                        security_result_fields is not None
                        and idx < len(security_result_fields)
                    )
                    else elements[idx] if decompose
                    else f"std::get<{idx}>({temp})"
                )
                safe = self._safe_name(name)
                destination = (
                    self._series_type_for(name) if name in series_names
                    else global_targets.get(name)
                )
                element_type = element_types[idx] if idx < len(element_types) else None
                source = self._tuple_element_value(node.value, idx, None)
                if (destination in NA_PRESERVING_INT_TYPES
                        and element_type in NA_PRESERVING_INT_TYPES
                        and destination != element_type):
                    # A later write can widen the member beyond the returned
                    # element. Translate the sentinel before changing widths.
                    value = na_preserving_int_cast(value, destination)
                elif (destination in NA_PRESERVING_INT_TYPES
                      and element_type == "double"
                      and self._security_tuple_is_integer(
                          self._requested_tuple_source(node.value), idx)):
                    # The chart may keep integer history even though the
                    # request publishes a missing integer as floating na.
                    value = na_preserving_int_cast(value, destination)
                elif (destination == "double" and element_type in NA_PRESERVING_INT_TYPES
                        and (self._requested_tuple_epoch_value(node.value, idx)
                             or source is None
                             or self._int_operand_may_be_na(source[0], source[1]))):
                    value = self._coerce_int_slot(value, None, destination)
                if name in series_names:
                    if safe in self._active_var_remap:
                        safe = self._active_var_remap[safe]
                    self._emit_history_series_write(
                        lines, pad, safe, value
                    )
                elif name in global_targets:
                    lines.append(f"{pad}{safe} = {value};")
                else:
                    lines.append(f"{pad}auto {safe} = {value};")

        site = self._get_ta_site(node.value)
        if site is not None:
            ta_mem = self._ta_member_name(site)
            result_var = f"_result_{ta_mem}"

            def step() -> str:
                return self._ta_step_cpp(ta_mem, self._ta_compute_args_for_site(site))

            lines.append(
                f"{pad}auto {result_var} = {self._staged_call_expr(node.value, step)};")

            ta_name = self._ta_name_from_site(site)
            fields = TA_TUPLE_FIELDS.get(ta_name, [f"field{i}" for i in range(len(node.names))])

            for i, name in enumerate(node.names):
                if name == "_":
                    continue
                if i < len(fields):
                    field_expr = f"{result_var}.{fields[i]}"
                    # A history-referenced destructured name (e.g.
                    # ``[v, dir] = ta.supertrend(...)`` with ``dir[1]`` used
                    # later) is tracked in ``series_vars`` and declared as a
                    # ``Series<T>`` class member. Pushing into that member keeps
                    # its history buffer advancing so ``dir[n]`` resolves; a
                    # fresh ``double`` local would shadow the member and make
                    # ``dir[n]`` a scalar subscript (clang error). Non-series
                    # destructured names keep the plain scalar declaration.
                    if self._decl_binding_is_series(id(node), name):
                        safe = self._safe_name(name)
                        if safe in self._active_var_remap:
                            safe = self._active_var_remap[safe]
                        self._emit_history_series_write(
                            lines, pad, safe, field_expr
                        )
                    elif name in global_targets:
                        lines.append(
                            f"{pad}{self._safe_name(name)} = {field_expr};"
                        )
                    else:
                        lines.append(
                            f"{pad}double {self._safe_name(name)} = {field_expr};"
                        )
            return

        # ``[a, b] = switch x ...`` / ``= if c ...``: every arm yields a tuple
        # (the analyzer's ``_selection_tuple_shape``). Materialize the selected
        # tuple, na in every position when no arm runs, then destructure it.
        if isinstance(node.value, (IfStmt, SwitchStmt)):
            types = self._infer_selection_tuple_types(
                node.value, len(node.names)
            )
            tuple_t = f"std::tuple<{', '.join(types)}>"
            temp = f"_tuple_result_{self._tuple_assign_counter}"
            self._tuple_assign_counter += 1
            lines.append(f"{pad}{tuple_t} {temp} = {self._tuple_default_expr(types)};")
            self._visit_if_switch_expr(
                node.value, temp, lines, len(pad) // 4, target_cpp_type=tuple_t
            )
            emit_call_tuple(temp)
            return

        # User-defined function returning a tuple: use C++17 structured bindings
        if isinstance(node.value, FuncCall):
            func_name, namespace = self._resolve_callee(node.value.callee)
            if namespace == "request" and func_name in ("security", "security_lower_tf"):
                # A request whose names are reassigned is read where it is
                # evaluated (external_requests): its data-missing stop.
                if UNPINNED_ANNOTATION in (node.value.annotations or {}):
                    call_expr = self._unpinned_read(node.value)
                else:
                    call_expr = self._visit_func_call(node.value)
                emit_call_tuple(call_expr)
                return
            if func_name and namespace is None and func_name in self._func_names:
                call_expr = self._visit_func_call(node.value)
                emit_call_tuple(call_expr, decompose=True)
                return

            # Typed receiver methods return the same tuple as an ordinary
            # helper. Resolve them as calls do, including scalar receivers
            # whose lexical UDT metadata is an explicit tombstone.
            callee = node.value.callee
            if isinstance(callee, MemberAccess):
                fi_u = self._tuple_call_info(node.value)
                if (fi_u is not None
                        and getattr(fi_u, "is_udt_method", False)
                        and getattr(fi_u, "returns_tuple", False)):
                    call_expr = self._visit_func_call(node.value)
                    emit_call_tuple(call_expr, decompose=True)
                    return

        # A request without data left its missing values (external_requests).
        # Names that are reassigned stop the run here, where it is evaluated.
        value = node.value
        if isinstance(value, NaLiteral):
            value = TupleLiteral(
                elements=[NaLiteral(loc=value.loc) for _name in node.names],
                loc=value.loc, annotations=value.annotations)
        if isinstance(value, TupleLiteral) and len(value.elements) == len(node.names):
            emit_call_tuple(self._visit_expr(value))
            return

        lines.append(f"{pad}/* unsupported tuple assignment */")

    def _tuple_placeholder_name(self) -> str:
        """A fresh C++ name for one ``_`` of a tuple declaration's structured
        binding, which must name every element."""
        index = getattr(self, "_tuple_placeholder_counter", 0)
        self._tuple_placeholder_counter = index + 1
        return f"_tuple_unused_{index}"

    def _tuple_call_info(self, call: FuncCall):
        """One callable identity for tuple storage and tuple evaluation."""
        if isinstance(call.callee, Identifier):
            return self._func_info_map.get(call.callee.name)
        if isinstance(call.callee, MemberAccess):
            # Member layout is queried outside the caller's lexical emission
            # scope. Its primitive receiver may have no TypeSpec there (an
            # input is one such binding), although analysis already resolved
            # this exact call. Reuse that identity before attempting inference.
            methods = self._wide_method_call_bindings().get(id(call), ())
            if len(methods) == 1:
                return methods[0][0]
            _receiver_spec, method_info = self._typed_user_method_info(
                call.callee.object, call.callee.member,
            )
            return method_info
        return None

    def _tuple_binding_cpp_types(self, node: TupleAssign) -> list[str]:
        """Exact supported tuple element types for later lexical operations."""
        count = len(node.names)
        lower_types = (node.value.annotations or {}).get(
            "lower_tf_tuple_element_types", (),
        )
        if lower_types:
            return [
                f"std::vector<{ctype}>"
                for ctype in self._lower_tf_tuple_cpp_types(lower_types)
            ]
        if isinstance(node.value, (IfStmt, SwitchStmt)):
            return self._infer_selection_tuple_types(node.value, count)
        if isinstance(node.value, TupleLiteral) and len(node.value.elements) == count:
            # The missing values of a request without data (external_requests).
            return [self._tuple_literal_element_cpp_type(node.value, index, {}, None)
                    for index in range(count)]
        if not isinstance(node.value, FuncCall):
            return ["double"] * count
        if self._resolve_callee(node.value.callee) == ("security", "request"):
            item = self._security_call_for_request(node.value)
            if item is not None and isinstance(item["expr_node"], TupleLiteral):
                return [
                    "int64_t" if self._security_tuple_epoch_element(item, index) else "double"
                    for index in range(count)
                ]
        fi = self._tuple_call_info(node.value)
        if (fi is not None
                and fi.node is not None
                and getattr(fi, "returns_tuple", False)):
            # Member layout queries run outside the callee's emission scope.
            # Use the same declared/call-site parameter families as its
            # emitted variant, then restore the caller's lexical context.
            call_site = self._callable_target_callsite_idx(fi, node.value)
            declared = self.ctx.func_declared_param_type_specs.get(fi.name, ())
            variant = self.ctx.func_callsite_param_types.get(
                (fi.name, call_site), ()
            )
            attrs = (
                "_current_func_param_types", "_current_func_param_specs",
                "_current_func_series_param_types", "_current_func_local_types",
                "_active_func_name",
            )
            saved = {attr: getattr(self, attr, None) for attr in attrs}
            param_types = {}
            param_specs = {}
            series_types = {}
            series_params = self.ctx.func_series_vars.get(fi.name, set())
            for index, name in enumerate(fi.node.params):
                spec = (
                    fi.param_type_specs[index]
                    if index < len(fi.param_type_specs) else None
                )
                if name in series_params:
                    cpp_type = self._series_param_element_cpp_type(
                        fi, index, call_site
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
            self._current_func_param_types = param_types
            self._current_func_param_specs = param_specs
            self._current_func_series_param_types = series_types
            self._current_func_local_types = {}
            self._active_func_name = fi.name
            try:
                with self._called_int_widths(fi, node.value):
                    return self._infer_tuple_types(fi.node, count)
            finally:
                for attr, value in saved.items():
                    setattr(self, attr, value)
        return ["double"] * count

    def _push_block_var_remap(self, owner):
        """Activate exact lexical metadata for one branch/loop body.

        Persistent-var renames use copy-on-write and activate only after their
        declarations. Collection registries likewise use copy-on-write and
        declarations activate their bindings in
        source order, and block exit restores the outer state. Thus a sibling
        block can reuse the same raw name without either pre-shadowing earlier
        statements or controlling dispatch in the other branch.
        """
        previous_map_visible = getattr(
            self, "_block_map_binding_visible", False
        )
        previous_map_depth = getattr(self, "_block_map_visibility_depth", 0)
        self._block_map_visibility_depth = previous_map_depth + 1
        saved_drawing_types = self._lexical_drawing_types
        self._lexical_drawing_types = dict(saved_drawing_types)
        saved_udt_types = self._lexical_udt_types
        self._lexical_udt_types = dict(saved_udt_types)
        saved_series_bindings = self._lexical_series_bindings
        self._lexical_series_bindings = dict(saved_series_bindings)
        saved_known_tombstones = self._lexical_known_var_tombstones
        self._lexical_known_var_tombstones = set(
            saved_known_tombstones
        )
        saved_local_types = self._current_func_local_types
        if self.ctx.primitive_block_shadow_types:
            # Only newly admitted programs need this scalar overlay; block
            # exit must restore the outer type for writes and raw-name helpers.
            self._current_func_local_types = dict(saved_local_types)

        renames = self._block_var_renames.get(id(owner))
        collection_specs = self._block_collection_types.get(id(owner))
        if not renames and collection_specs is None:
            return (
                _NO_BLOCK_REMAP,
                None,
                previous_map_visible,
                previous_map_depth,
                saved_drawing_types,
                saved_udt_types,
                saved_series_bindings,
                saved_known_tombstones,
                saved_local_types,
            )
        saved_remap = self._active_var_remap
        if renames:
            # Do not pre-shadow an outer binding at block entry.  _visit_stmt
            # installs each exact rename immediately after that VarDecl's RHS.
            self._active_var_remap = dict(saved_remap)

        saved_collections = None
        if collection_specs is not None:
            saved_collections = (
                self._current_func_collection_specs,
                self._current_func_collection_shadows,
                self._collection_types,
                self._array_vars,
                self._map_vars,
                self._matrix_specs,
            )
            self._current_func_collection_specs = dict(
                self._current_func_collection_specs
            )
            self._current_func_collection_shadows = set(
                self._current_func_collection_shadows
            )
            self._collection_types = dict(self._collection_types)
            self._array_vars = set(self._array_vars)
            self._map_vars = set(self._map_vars)
            self._matrix_specs = dict(self._matrix_specs)
        return (
            saved_remap,
            saved_collections,
            previous_map_visible,
            previous_map_depth,
            saved_drawing_types,
            saved_udt_types,
            saved_series_bindings,
            saved_known_tombstones,
            saved_local_types,
        )

    def _pop_block_var_remap(self, saved) -> None:
        (
            saved_remap,
            saved_collections,
            previous_map_visible,
            previous_map_depth,
            saved_drawing_types,
            saved_udt_types,
            saved_series_bindings,
            saved_known_tombstones,
            saved_local_types,
        ) = saved
        try:
            if saved_remap is not _NO_BLOCK_REMAP:
                self._active_var_remap = saved_remap
                if saved_collections is not None:
                    (
                        self._current_func_collection_specs,
                        self._current_func_collection_shadows,
                        self._collection_types,
                        self._array_vars,
                        self._map_vars,
                        self._matrix_specs,
                    ) = saved_collections
        finally:
            self._lexical_drawing_types = saved_drawing_types
            self._lexical_udt_types = saved_udt_types
            self._lexical_series_bindings = saved_series_bindings
            self._lexical_known_var_tombstones = saved_known_tombstones
            self._current_func_local_types = saved_local_types
            self._block_map_binding_visible = previous_map_visible
            self._block_map_visibility_depth = previous_map_depth

    def _visit_block_statements(self, body: list, lines: list[str],
                                indent: int) -> None:
        """Emit one lexical branch/loop body with its exact var remap."""
        saved = self._push_block_var_remap(body)
        scope = (self._security_open_scope()
                 if getattr(self, "_security_selection_context", None) is not None else None)
        try:
            for stmt in body:
                self._visit_stmt(stmt, lines, indent)
        finally:
            if scope is not None:
                self._security_scope_path = scope
            self._pop_block_var_remap(saved)

    def _block_shadows_target(self, body: list, target: str) -> bool:
        """Only declarations in this lexical block can hide its destination."""
        for stmt in body:
            if isinstance(stmt, VarDecl):
                safe = self._safe_name(stmt.name)
                if self._active_var_remap.get(safe, safe) == target:
                    return True
            elif isinstance(stmt, TupleAssign):
                if any(self._safe_name(name) == target for name in stmt.names if name != "_"):
                    return True
        return False

    def _emit_block_with_assign(
        self,
        body: list,
        target: str,
        lines: list[str],
        indent: int,
        target_cpp_type: str | None = None,
    ) -> None:
        """Expression-body counterpart of :meth:`_visit_block_statements`."""
        saved = self._push_block_var_remap(body)
        scope = (self._security_open_scope()
                 if getattr(self, "_security_selection_context", None) is not None else None)
        unmatched = getattr(self, "_unmatched_value_na", None)
        series = getattr(self, "_selection_series_target", None)
        slot = getattr(self, "_selection_slot", None)
        try:
            # Bind the destination while it still names the outer slot. A
            # declaration can hide it at the tail or before a nested selection.
            if self._block_shadows_target(body, target):
                alias = self._generated_helper_name(
                    ("selection-target", id(body)),
                    f"_pf_selection_target_{self._switch_counter}",
                )
                self._switch_counter += 1
                lines.append(f"{'    ' * indent}auto& {alias} = {target};")
                if unmatched is not None and unmatched[0] == target:
                    self._unmatched_value_na = (alias, unmatched[1])
                if series == target:
                    self._selection_series_target = alias
                if slot is not None and slot[0] == target:
                    self._selection_slot = (alias, *slot[1:])
                target = alias
            self._emit_body_with_assign(
                body,
                target,
                lines,
                indent,
                target_cpp_type=target_cpp_type,
            )
        finally:
            self._unmatched_value_na = unmatched
            self._selection_series_target = series
            self._selection_slot = slot
            if scope is not None:
                self._security_scope_path = scope
            self._pop_block_var_remap(saved)

    def _visit_if(self, node: IfStmt, lines: list[str], indent: int) -> None:
        self._visit_if_body(node, lines, indent)

    def _visit_if_body(self, node: IfStmt, lines: list[str], indent: int) -> None:
        pad = "    " * indent

        cond = self._coerce_bool_expr(
            self._visit_expr(node.condition), node.condition
        )
        lines.append(f"{pad}if ({cond}) {{")
        self._visit_block_statements(node.body, lines, indent + 1)
        lines.append(f"{pad}}}")
        if node.else_body:
            if len(node.else_body) == 1 and isinstance(node.else_body[0], IfStmt):
                lines[-1] = f"{pad}}} else"
                self._visit_if(node.else_body[0], lines, indent)
            else:
                lines[-1] = f"{pad}}} else {{"
                self._visit_block_statements(
                    node.else_body, lines, indent + 1
                )
                lines.append(f"{pad}}}")

    def _loop_watchdog_type(self) -> str:
        return self._generated_helper_name(("loop-watchdog-type",), "_pf_LoopWatchdog")

    def _loop_watchdog_sites(self) -> str:
        return self._generated_helper_name(("loop-watchdog-sites",), "_pf_loop_watchdog_sites")

    def _start_loop_watchdog(self, node, lines: list[str], indent: int) -> _LoopWatchdog:
        """Start an entry's timer and load its site's countdown into a local."""
        index = self._loop_watchdog_count
        self._loop_watchdog_count += 1
        name = self._generated_helper_name(("loop-watchdog", index), f"_pf_loop_watchdog_{index}")
        count = self._generated_helper_name(("loop-count", index), f"_pf_loop_count_{index}")
        pad = "    " * indent
        lines.append(f"{pad}::{self._loop_watchdog_type()} {name}{{bar_index_, {node.loc.line}}};")
        lines.append(f"{pad}unsigned {count} = {name}.begin(this->{self._loop_watchdog_sites()}[{index}]);")
        return _LoopWatchdog(name, count)

    @_loop_scoped_history_flags
    def _visit_for(self, node: ForStmt, lines: list[str], indent: int,
                   value_target: tuple[str, str | None] | None = None) -> None:
        action = getattr(self, "_endless_for_actions", {}).get(id(node))
        if action is not None:
            # Keep lexical/naming bookkeeping (including nested loop tokens)
            # identical for statements after this one; discard only its text.
            saved_tv_float_step_end = self._uses_tv_float_step_end
            saved_watchdog_count = self._loop_watchdog_count
            try:
                self._visit_counter_bound_for(node, [], indent, value_target)
            finally:
                self._uses_tv_float_step_end = saved_tv_float_step_end
                self._loop_watchdog_count = saved_watchdog_count
            if action == "stop":
                pad = "    " * indent
                lines.append(
                    f'{pad}pine_runtime_error(std::string("Error on bar ") '
                    '+ std::to_string(bar_index_) '
                    '+ ": Loop takes too long to execute (> " '
                    '+ std::to_string(::kLoopTimeLimitMs) + " ms)");'
                )
            return
        operation = counted_loop(node)
        if operation.binds_header:
            self._visit_counter_bound_for(node, lines, indent, value_target)
            return
        pad = "    " * indent
        counter_cpp_type = operation.cpp_type
        start = self._visit_expr(node.start)
        end = self._visit_expr(node.end)
        step = self._visit_expr(node.step) if node.step is not None else "1"
        var = self._safe_name(node.var)  # new AST uses .var instead of .var_name

        fid = self._for_counter
        self._for_counter += 1
        fold = self._closed_trade_folds.get(id(node))
        if value_target is None and fold is not None and fold[0] is node:
            self._emit_closed_trade_fold(node, fold[1], lines, indent, var)
            return
        names = tuple(f"_for_{part}_{fid}" for part in ("start", "end", "step", "down"))
        # The dedicated counter query selects every header slot. Float counters
        # keep their raw step; integer counters retain the existing na-safe narrowing.
        if counter_cpp_type == "double":
            start_cpp = self._coerce_double_slot(f"({start})", node.start)
            end_cpp = self._coerce_double_slot(f"({end})", node.end)
            step_cpp = self._coerce_double_slot(f"({step})", node.step)
            na_capable = False
        else:
            start_cpp = self._coerce_int_slot(f"({start})", node.start, "int")
            end_cpp = self._coerce_int_slot(f"({end})", node.end, "int")
            step_cpp = self._coerce_int_slot(f"({step})", node.step, "int")
            # Even an uncoerced bound can hold the integer na sentinel.
            na_capable = (
                start_cpp != f"({start})"
                or end_cpp != f"({end})"
                or step_cpp != f"({step})"
                or any(self._for_bound_may_be_missing(operand)
                       for operand in (node.start, node.end, node.step))
            )
        timer = self._start_loop_watchdog(node, lines, indent)
        self._emit_plain_for_header(
            operation, lines, indent, var, names, start_cpp, end_cpp, step_cpp, na_capable,
        )
        timer.tick(lines, indent + 1)
        self._emit_counted_loop_body(node, lines, indent + 1, value_target)
        lines.append(f"{pad}}}")
        timer.finish(lines, indent)

    def _for_bound_may_be_missing(self, operand) -> bool:
        """Whether a counted-loop bound can hold the integer na sentinel at run time.

        The header guard is needed only for a bound that reads a history value, spells na,
        reads a trade, which need not exist, or reads a name the integer-missing analysis
        cannot prove present. Other calls over present arguments (``int(n / 2)``, a helper
        called with literals) cannot become missing and keep the established C++ of integer
        loops; a callee's own name is not a value read.
        """
        if operand is None:
            return False
        parts = list(self._walk_ast(operand))
        callees = {id(part.callee) for part in parts if isinstance(part, FuncCall)}
        return any(
            isinstance(part, (NaLiteral, Subscript))
            or self._reads_trade_whole_number(part)
            or (isinstance(part, Identifier) and id(part) not in callees
                and self._integer_na_operand(part))
            for part in parts)

    def _emit_plain_for_header(
        self, operation: CountedLoop, lines, indent, var, names,
        start_cpp, end_cpp, step_cpp, na_capable,
    ) -> None:
        """A counter whose declaration can stay inside the for statement."""
        start, end, step, _down = names
        pad = "    " * indent
        family = operation.cpp_type
        lines.append(f"{pad}{family} {start} = {start_cpp};")
        lines.append(f"{pad}{family} {end} = {end_cpp};")
        lines.append(f"{pad}{family} {step} = {step_cpp};")
        guard = self._emit_for_direction(operation, lines, indent, names, na_capable)
        tail = self._for_test_and_advance(operation, var, names, end_cpp)
        lines.append(f"{pad}for ({family} {var} = {start}; {guard}{tail}) {{")

    def _for_test_and_advance(self, operation: CountedLoop, var, names, end_cpp) -> str:
        """A continue advances and re-tests; a break evaluates neither operand."""
        _start, end, step, down = names
        if operation.continuation is Continuation.SIGNED_DISTANCE:
            self._uses_tv_float_step_end = True
        test = for_continuation(operation.cpp_type, var, end, step, down)
        refresh = f", {end} = {end_cpp}" if operation.refreshes_end else ""
        return f"{test}; {var} += ({down} ? -{step} : {step}){refresh}"

    def _for_header_reads_new_counter(self, node: ForStmt) -> bool:
        """Use the shared counter binding for requested floating loops.

        Their continuation always reads the live counter in the distance
        to the end, even when neither source expression names it.
        """
        operation = counted_loop(node)
        return operation.binds_header or operation.continuation is Continuation.SIGNED_DISTANCE

    def _emit_for_direction(
        self, operation: CountedLoop, lines, indent, names, na_capable,
    ) -> str:
        """Emit the once-read step policy and return the integer sentinel guard."""
        start, end, step, down = names
        pad = "    " * indent
        if operation.step is StepRule.REQUIRE_POSITIVE:
            # RE10021: NaN fails the comparison, but negative infinity passes it.
            present = f"!is_na({step}) && " if operation.cpp_type == "int" else ""
            lines.append(
                f"{pad}if ({present}{step} <= 0) "
                """pine_runtime_error("'step' in loop must be greater than zero");"""
            )
        if operation.cpp_type == "int":
            # Negating the integer na sentinel would overflow. A v5 library
            # uses the step magnitude and substitutes one for zero.
            present = f"!is_na({step}) && " if na_capable else ""
            lines.append(f"{pad}if ({present}{step} < 0) {step} = -{step};")
            lines.append(f"{pad}if ({step} == 0) {step} = 1;")
        lines.append(f"{pad}const bool {down} = ({start} > {end});")
        # The signed distance comparison rejects NaN, including inf - inf.
        # A NaN step only reaches the counter after the first pass.
        return (f"!is_na({start}) && !is_na({end}) && !is_na({step}) && "
                if na_capable else "")

    def _visit_counter_bound_for(
        self, node: ForStmt, lines: list[str], indent: int,
        value_target: tuple[str, str | None] | None = None,
    ) -> None:
        """Render chart expressions around the shared counter-bound loop."""
        counter_cpp_type = counted_loop(node).cpp_type
        start = self._visit_expr(node.start)
        start_cpp = (
            self._coerce_double_slot(f"({start})", node.start)
            if counter_cpp_type == "double"
            else self._coerce_int_slot(f"({start})", node.start, "int")
        )
        fid = self._for_counter
        self._for_counter += 1
        names = tuple(f"_for_{part}_{fid}" for part in ("start", "end", "step", "down"))
        with self._counter_bound_binding(node, counter_cpp_type):
            self._emit_counter_bound_loop(
                node, lines, indent, start=start, var=self._safe_name(node.var),
                start_cpp=start_cpp, names=names, render=self._visit_expr,
                emit_body=lambda body_indent: self._emit_loop_body(
                    node.body, lines, body_indent, value_target,
                ),
            )

    def _emit_counter_bound_loop(
        self, node: ForStmt, lines: list[str], indent: int, *,
        start: str, start_cpp: str, var: str, names: tuple[str, str, str, str],
        render, emit_body, guard_na: bool = False, timer: _LoopWatchdog | None = None,
    ) -> None:
        """Shared chart/security lowering; callers supply lexical renderers.

        ``start`` has already been rendered outside the counter's binding.
        Header expressions and the body are rendered with that binding active.
        """
        operation = counted_loop(node)
        counter_cpp_type = operation.cpp_type
        s_var, e_var, step_var, _down_var = names
        pad = "    " * indent
        inner = "    " * (indent + 1)
        lines.append(f"{pad}{{")
        if timer is None:
            timer = self._start_loop_watchdog(node, lines, indent + 1)
        lines.append(f"{inner}{counter_cpp_type} {s_var} = {start_cpp};")
        initial_counter = operation.direction_counter(s_var)
        lines.append(f"{inner}{counter_cpp_type} {var} = {initial_counter};")
        end = render(node.end)
        step = render(node.step) if node.step is not None else "1"
        if counter_cpp_type == "double":
            end_cpp = self._coerce_double_slot(f"({end})", node.end)
            step_cpp = self._coerce_double_slot(f"({step})", node.step)
            na_capable = False
        else:
            end_cpp = self._coerce_int_slot(f"({end})", node.end, "int")
            step_cpp = self._coerce_int_slot(f"({step})", node.step, "int")
            na_capable = (
                guard_na or start_cpp != f"({start})"
                or end_cpp != f"({end})" or step_cpp != f"({step})"
                or any(self._reads_trade_whole_number(part)
                       for bound in (node.start, node.end, node.step)
                       for part in self._walk_ast(bound))
            )
        lines.append(f"{inner}{counter_cpp_type} {e_var} = {end_cpp};")
        lines.append(f"{inner}{counter_cpp_type} {step_var} = {step_cpp};")
        na_guard = self._emit_for_direction(operation, lines, indent + 1, names, na_capable)
        if operation.refreshes_end:
            lines.append(f"{inner}{var} = {s_var};")
            if operation.header_use is HeaderUse.END:
                lines.append(f"{inner}{e_var} = {end_cpp};")
        tail = self._for_test_and_advance(operation, var, names, end_cpp)
        lines.append(f"{inner}for (; {na_guard}{tail}) {{")
        timer.tick(lines, indent + 2)
        emit_body(indent + 2)
        lines.append(f"{inner}}}")
        timer.finish(lines, indent + 1)
        lines.append(f"{pad}}}")

    @contextmanager
    def _counter_bound_binding(self, node: ForStmt, counter_cpp_type: str):
        """Shadow outer storage and parameter representations in the header."""
        safe = self._safe_name(node.var)
        saved_remap = self._active_var_remap
        saved_series = self._current_func_series_params
        mappings = (
            "_current_func_param_types", "_current_func_param_specs",
            "_current_func_series_param_types", "_current_func_local_types",
        )
        saved = {name: getattr(self, name) for name in mappings}
        self._active_var_remap = {
            key: value for key, value in saved_remap.items() if key != safe
        }
        self._current_func_series_params = saved_series - {node.var}
        for name, mapping in saved.items():
            setattr(self, name, {
                key: value for key, value in mapping.items() if key != node.var
            })
        try:
            with self._counted_loop_binding(node, counter_cpp_type):
                yield
        finally:
            self._active_var_remap = saved_remap
            self._current_func_series_params = saved_series
            for name, mapping in saved.items():
                setattr(self, name, mapping)

    def _emit_counted_loop_body(
        self, node: ForStmt, lines: list[str], indent: int,
        value_target: tuple[str, str | None] | None = None,
    ) -> None:
        """Emit a counted loop's body with its lexical counter binding."""
        counter_cpp_type = counted_loop(node).cpp_type
        binding = (
            self._counter_bound_binding(node, counter_cpp_type)
            if counter_cpp_type == "double"
            else self._counted_loop_binding(node, counter_cpp_type)
        )
        with binding:
            self._emit_loop_body(node.body, lines, indent, value_target)

    @contextmanager
    def _counted_loop_binding(self, node: ForStmt, counter_cpp_type: str):
        """Primitive counter scope for header reads and the body."""
        # Register the loop counter so reads of it inside the body resolve (the
        # unknown-identifier guard in _visit_ident would otherwise flag it).
        saved_loop = self._current_loop_vars
        saved_loop_specs = self._current_loop_var_specs
        saved_counted = self._current_counted_loop_vars
        self._current_loop_vars = set(self._current_loop_vars)
        self._current_loop_var_specs = dict(self._current_loop_var_specs)
        self._current_counted_loop_vars = set(self._current_counted_loop_vars)
        if node.var:
            self._current_loop_vars.add(node.var)
            self._current_loop_var_specs[node.var] = TypeSpec.primitive(
                "float" if counter_cpp_type == "double" else "int",
            )
            self._current_counted_loop_vars.add(node.var)
        _blk_saved = self._push_block_var_remap(node)
        if node.var:
            # The loop counter is a fresh primitive lexical binding.  Keep it
            # from inheriting a same-spelled outer/raw UDT or drawing type.
            self._lexical_drawing_types[node.var] = None
            self._lexical_udt_types[node.var] = None
            self._lexical_series_bindings[node.var] = False
            self._lexical_known_var_tombstones.add(node.var)
        try:
            yield
        finally:
            self._pop_block_var_remap(_blk_saved)
            self._current_loop_vars = saved_loop
            self._current_loop_var_specs = saved_loop_specs
            self._current_counted_loop_vars = saved_counted

    def _emit_closed_trade_fold(
        self, node: ForStmt, plan, lines: list[str], indent: int, var: str,
    ) -> None:
        """Resume the settled left fold, then replay its mutable tail."""
        # The cursor reads exit times even when the body only adds literals.
        self._reads_trade_history = True
        pad = "    " * indent
        stem = plan.stem
        accumulators = [safe for _name, safe in plan.accumulators]
        parameters = [f"{stem}a{index}" for index in range(len(accumulators))]
        prefix = [f"{stem}s{index}" for index in range(len(accumulators))]
        checks = [f"{stem}v{index}" for index in range(len(accumulators))]
        lines.append(
            f"{pad}// closed-trade fold: final rows before the newest exit-time run are folded once"
        )
        timer = self._start_loop_watchdog(node, lines, indent)
        signature = ", ".join([f"int {var}", *(f"auto& {name}" for name in parameters)])
        lines.append(f"{pad}auto {stem}step = [&]({signature}) {{")
        saved_remap = self._active_var_remap
        self._active_var_remap = {**saved_remap, **dict(zip(accumulators, parameters))}
        try:
            self._emit_counted_loop_body(node, lines, indent + 1)
        finally:
            self._active_var_remap = saved_remap
        lines.append(f"{pad}}};")
        lines.append(f"{pad}const int {stem}n = ((int)trades_.size());")

        # Capture the declaration values before restoring any saved prefix.
        lines.append("#ifdef PINEFORGE_CLOSED_TRADE_FOLD_VERIFY")
        for safe, check in zip(accumulators, checks):
            lines.append(f"{pad}decltype(GeneratedStrategy::{safe}) {check} = {safe};")
        lines.append("#endif")

        lines.append(
            f"{pad}const int {stem}final = {stem}n < {stem}seen ? {stem}n : {stem}seen;"
        )
        lines.append(f"{pad}int {stem}limit = 0;")
        lines.append(f"{pad}if ({stem}final > 0) {{")
        lines.append(
            f"{pad}    const int64_t {stem}run = closed_trade_exit_time({stem}final - 1);"
        )
        lines.append(f"{pad}    {stem}limit = {stem}final - 1;")
        lines.append(
            f"{pad}    while ({stem}limit > 0"
            f" && closed_trade_exit_time({stem}limit - 1) == {stem}run) {{"
        )
        timer.tick(lines, indent + 2)
        lines.append(f"{pad}        --{stem}limit;")
        lines.append(f"{pad}    }}")
        lines.append(f"{pad}}}")
        lines.append(
            f"{pad}if ({stem}n < {stem}seen || {stem}limit < {stem}settled"
            f" || {stem}settled == 0) {{"
        )
        lines.append(f"{pad}    {stem}settled = 0;")
        for safe, saved in zip(accumulators, prefix):
            lines.append(f"{pad}    {saved} = {safe};")
        lines.append(f"{pad}}}")

        # Keep the countdown in the caller. Capturing it by reference in the
        # shared fold-body lambda would reintroduce a load/store per row.
        def emit_rows(first: str, end: str, values: list[str]) -> None:
            lines.append(f"{pad}for (int {stem}i = {first}; {stem}i < {end}; ++{stem}i) {{")
            timer.tick(lines, indent + 1)
            lines.append(f"{pad}    {stem}step({stem}i, {', '.join(values)});")
            lines.append(f"{pad}}}")

        emit_rows(f"{stem}settled", f"{stem}limit", prefix)
        lines.append(
            f"{pad}if ({stem}limit > {stem}settled) {stem}settled = {stem}limit;"
        )
        lines.append(f"{pad}{stem}seen = {stem}n;")
        for safe, saved in zip(accumulators, prefix):
            lines.append(f"{pad}{safe} = {saved};")
        emit_rows(f"{stem}settled", f"{stem}n", accumulators)

        lines.append("#ifdef PINEFORGE_CLOSED_TRADE_FOLD_VERIFY")
        emit_rows("0", f"{stem}n", checks)
        for safe, check in zip(accumulators, checks):
            lines.append(
                f"{pad}if (std::memcmp(&{check}, &{safe}, sizeof({safe})) != 0)"
            )
            lines.append(
                f'{pad}    throw std::runtime_error("closed-trade fold verification failed");'
            )
        lines.append("#endif")
        timer.finish(lines, indent)

    @_loop_scoped_history_flags
    def _visit_for_in(self, node, lines: list[str], indent: int,
                      value_target: tuple[str, str | None] | None = None) -> None:
        pad = "    " * indent
        iterable = self._visit_expr(node.iterable)
        saved_loop = self._current_loop_vars
        saved_loop_specs = self._current_loop_var_specs
        saved_counted = self._current_counted_loop_vars
        saved_index = self._current_loop_index_vars
        self._current_loop_vars = set(self._current_loop_vars)
        self._current_loop_var_specs = dict(self._current_loop_var_specs)
        # Its binders shadow a counted loop's of the same spelling.
        self._current_counted_loop_vars = (
            self._current_counted_loop_vars - {node.var, *(node.vars or ())})
        # ... and an outer array position binder of the same spelling.
        self._current_loop_index_vars = (
            self._current_loop_index_vars - {node.var, *(node.vars or ())})
        iterable_spec = self._type_spec_from_expr(node.iterable)
        if (iterable_spec is not None and iterable_spec.kind == "array"
                and self._uses_nullable_array_ids()):
            iterable = f"_pf_array_id({iterable})"
        elem_spec = for_in_element_spec(iterable_spec)
        if node.var:
            self._current_loop_vars.add(node.var)
            if elem_spec is not None:
                self._current_loop_var_specs[node.var] = elem_spec
            else:
                # An outer binder's spec of the same spelling is not this one's.
                self._current_loop_var_specs.pop(node.var, None)
        if node.vars:
            tuple_specs: list[TypeSpec | None] = []
            if iterable_spec is not None and iterable_spec.kind == "map":
                tuple_specs = [iterable_spec.key, iterable_spec.value]
            elif elem_spec is not None:
                tuple_specs = [TypeSpec.primitive("int"), elem_spec]
            for idx, v in enumerate(node.vars):
                if v != "_":
                    self._current_loop_vars.add(v)
                    if (idx < len(tuple_specs)
                            and tuple_specs[idx] is not None):
                        self._current_loop_var_specs[v] = tuple_specs[idx]
                    else:
                        self._current_loop_var_specs.pop(v, None)
                    if (idx == 0 and len(node.vars) == 2
                            and iterable_spec is not None
                            and iterable_spec.kind in {"array", "matrix"}):
                        self._current_loop_index_vars.add(v)
        map_pair_loop = (
            iterable_spec is not None
            and iterable_spec.kind == "map"
            and node.vars is not None
            and len(node.vars) == 2
        )
        timer = self._start_loop_watchdog(node, lines, indent)
        if (iterable_spec is not None and iterable_spec.kind == "matrix"
                and elem_spec is not None
                and (node.var or (node.vars and len(node.vars) == 2))):
            index_name, row_name = ("_", node.var) if node.var else node.vars
            authored_names = (
                self._all_bound_names | self._current_func_param_types.keys()
                | self._func_names | self._udt_defs.keys()
            )
            occupied = {self._safe_name(name) for name in authored_names}
            fid = self._for_counter
            self._for_counter += 1
            matrix_token = self._allocate_generated_cpp_name(f"_pf_matrix_iter_{fid}", occupied)
            index_token = self._allocate_generated_cpp_name(f"_pf_matrix_index_{fid}", occupied)
            lines.append(f"{pad}auto {matrix_token} = ({iterable});")
            lines.append(
                f"{pad}for (int {index_token} = 0; "
                f"{index_token} < (int){matrix_token}.rows(); ++{index_token}) {{"
            )
            if index_name != "_":
                lines.append(f"{pad}    int {self._safe_name(index_name)} = {index_token};")
            if row_name != "_":
                row_cpp = self._type_spec_to_cpp(elem_spec)
                note_list(self, node, row_cpp, None)
                lines.append(
                    f"{pad}    {row_cpp} {self._safe_name(row_name)} = "
                    f"{matrix_token}.row({index_token});"
                )
        elif node.var:
            v_cpp = self._safe_name(node.var)
            # User UDT elements are numeric object-ID handles.  Copying the
            # loop binding preserves Pine semantics: field writes still reach
            # the shared arena record, while rebinding the loop variable does
            # not overwrite the array slot.  Primitive elements use the same
            # value-binding rule.
            lines.append(f"{pad}for (auto {v_cpp} : {iterable}) {{")
        elif map_pair_loop:
            # Pine map iteration exposes insertion-ordered ``[key, value]``
            # pairs. PineMap intentionally keeps its storage private, so take
            # one handle copy (which aliases the same map ID), iterate keys(),
            # and obtain each value through the public API. Binding the
            # iterable once also preserves single-evaluation semantics for an
            # arbitrary map-producing expression.
            key_name, value_name = node.vars
            authored_names = (
                set(self._all_bound_names)
                | set(self._func_names)
                | set(self._udt_defs)
            )
            occupied_names = authored_names | {
                self._safe_name(name) for name in authored_names
            } | {
                self._func_safe_name(name) for name in self._func_names
            }
            # Parameters are not statement bindings, so they are absent from
            # ``_all_bound_names``.  Include both their authored and C++-safe
            # spellings before minting loop temporaries; otherwise a legal UDF
            # or method parameter named ``__pf_map_iter_0`` (or, for ``_`` key
            # loops, ``__pf_map_key_0``) is redeclared and then shadowed by the
            # generated loop machinery.
            active_params = set(self._current_func_param_types)
            occupied_names.update(active_params)
            occupied_names.update(
                self._safe_name(name) for name in active_params
            )
            while True:
                fid = self._for_counter
                self._for_counter += 1
                map_token = f"__pf_map_iter_{fid}"
                internal_key = f"__pf_map_key_{fid}"
                generated_names = {map_token}
                if key_name == "_":
                    generated_names.add(internal_key)
                if not (generated_names & occupied_names):
                    break
            key_cpp = (
                self._safe_name(key_name)
                if key_name != "_"
                else internal_key
            )
            lines.append(f"{pad}auto {map_token} = {iterable};")
            keys = self._map_method_expr(map_token, "keys", [], iterable_spec)
            key_spec = iterable_spec.key or TypeSpec.primitive("string")
            note_list(self, node, self._type_spec_to_cpp(TypeSpec.array(key_spec)), None)
            lines.append(f"{pad}for (auto {key_cpp} : {keys}) {{")
            if value_name != "_":
                value_cpp = self._safe_name(value_name)
                value = self._map_method_expr(map_token, "get", [key_cpp], iterable_spec)
                lines.append(f"{pad}    auto {value_cpp} = {value};")
        elif node.vars and elem_spec is not None and len(node.vars) == 2:
            # ``for [i, v] in arr``: the index and the element. A vector has
            # no pairs to decompose (``auto [i, v] : arr`` did not compile);
            # bind the array once, then index it, reading its size on every
            # iteration as the single-name loop's element order does.
            index_name, value_name = node.vars
            authored_names = (
                set(self._all_bound_names)
                | set(self._func_names)
                | set(self._udt_defs)
                | set(self._current_func_param_types)
            )
            occupied_names = authored_names | {
                self._safe_name(name) for name in authored_names
            }
            while True:
                fid = self._for_counter
                self._for_counter += 1
                array_token = f"__pf_array_iter_{fid}"
                index_token = f"__pf_array_index_{fid}"
                if not ({array_token, index_token} & occupied_names):
                    break
            lines.append(f"{pad}auto&& {array_token} = {iterable};")
            lines.append(
                f"{pad}for (int {index_token} = 0; "
                f"{index_token} < (int){array_token}.size(); ++{index_token}) {{")
            if index_name != "_":
                lines.append(f"{pad}    int {self._safe_name(index_name)} = {index_token};")
            if value_name != "_":
                # The element's value, not a reference: a ``std::vector<bool>``
                # element read through ``auto`` is a proxy that a later
                # ``arr.set(i, ...)`` in the body would change.
                lines.append(
                    f"{pad}    typename std::decay_t<decltype({array_token})>"
                    f"::value_type {self._safe_name(value_name)} = "
                    f"{array_token}[(size_t){index_token}];")
        elif node.vars:
            bindings = ", ".join(
                self._safe_name(name) for name in node.vars
            )
            lines.append(f"{pad}for (auto [{bindings}] : {iterable}) {{")
        timer.tick(lines, indent + 1)
        _blk_saved = self._push_block_var_remap(node)
        loop_binding_names = (
            [node.var] if node.var else list(node.vars or [])
        )
        loop_binding_specs = (
            [elem_spec]
            if node.var
            else [
                tuple_specs[index] if index < len(tuple_specs) else None
                for index in range(len(loop_binding_names))
            ]
        )
        for index, name in enumerate(loop_binding_names):
            if name and name != "_":
                spec = (
                    loop_binding_specs[index]
                    if index < len(loop_binding_specs)
                    else None
                )
                drawing_name = (
                    spec.name
                    if (spec is not None
                        and spec.kind == "udt"
                        and spec.name in DRAWING_TYPE_TO_CPP)
                    else None
                )
                self._lexical_drawing_types[name] = (
                    DRAWING_TYPE_TO_CPP[drawing_name]
                    if drawing_name is not None
                    else None
                )
                self._lexical_udt_types[name] = (
                    spec.name
                    if (spec is not None
                        and spec.kind == "udt"
                        and spec.name in self._udt_defs)
                    else None
                )
                self._lexical_series_bindings[name] = False
                self._lexical_known_var_tombstones.add(name)
        try:
            self._emit_loop_body(node.body, lines, indent + 1, value_target)
        finally:
            self._pop_block_var_remap(_blk_saved)
        lines.append(f"{pad}}}")
        timer.finish(lines, indent)
        self._current_loop_vars = saved_loop
        self._current_loop_var_specs = saved_loop_specs
        self._current_counted_loop_vars = saved_counted
        self._current_loop_index_vars = saved_index

    @_loop_scoped_history_flags
    def _visit_while(self, node: WhileStmt, lines: list[str], indent: int,
                     value_target: tuple[str, str | None] | None = None) -> None:
        pad = "    " * indent
        cond = self._coerce_bool_expr(
            self._visit_expr(node.condition), node.condition
        )
        timer = self._start_loop_watchdog(node, lines, indent)
        lines.append(f"{pad}while ({cond}) {{")
        timer.tick(lines, indent + 1)
        _blk_saved = self._push_block_var_remap(node)
        try:
            self._emit_loop_body(node.body, lines, indent + 1, value_target)
        finally:
            self._pop_block_var_remap(_blk_saved)
        lines.append(f"{pad}}}")
        timer.finish(lines, indent)

    def _emit_loop_body(self, body: list, lines: list[str], indent: int,
                        value_target: tuple[str, str | None] | None) -> None:
        """A loop body; a loop used as a value assigns its last statement's
        value to ``value_target`` (``(target, target_cpp_type)``)."""
        if value_target is None:
            for s in body:
                self._visit_stmt(s, lines, indent)
            return
        target, target_cpp_type = value_target
        value_cpp = self._block_value_cpp_type(body, target_cpp_type)
        saved = getattr(self, "_unmatched_value_na", None)
        # TradingView: an if without else (a switch without default) is na
        # when no arm runs, so a loop whose body ends in one is na after an
        # iteration that ran none (TradingView probe ``tail_loop_if``).
        self._unmatched_value_na = (
            (target, self._na_value_for_type(value_cpp))
            if value_cpp is not None else None
        )
        try:
            self._emit_body_with_assign(
                body, target, lines, indent, target_cpp_type=target_cpp_type,
            )
        finally:
            self._unmatched_value_na = saved

    def _emit_loop_with_assign(
        self,
        node,
        target: str,
        lines: list[str],
        indent: int,
        target_cpp_type: str | None = None,
        reset: bool = True,
    ) -> None:
        """A loop that is a function's or an if/switch arm's last statement.

        TradingView makes it the value its body's last statement produced on
        the last iteration that reached that statement -- a ``break`` or
        ``continue`` before it keeps the previous value -- and ``na`` when
        none did (TradingView probes ``tail_loop`` / ``tail_loop_edges``).
        """
        visit = {
            ForStmt: self._visit_for,
            ForInStmt: self._visit_for_in,
            WhileStmt: self._visit_while,
        }[type(node)]
        value_cpp = self._loop_value_cpp_type(node, target_cpp_type)
        if value_cpp is None:
            # No value the slot can take (a void call, another type): the
            # loop is a plain statement.
            visit(node, lines, indent)
            return
        if reset:
            pad = "    " * indent
            lines.append(f"{pad}{self._array_journal_initializer(target, self._na_value_for_type(value_cpp))}")
        visit(node, lines, indent, value_target=(target, target_cpp_type))

    def _unmatched_arm_na(self, target: str) -> str | None:
        """The na a value ``target`` takes when an if/switch assigning it runs
        no arm (a loop's value, ``_visit_selection_value``), or None outside
        such a value position."""
        active = getattr(self, "_unmatched_value_na", None)
        if active is not None and active[0] == target:
            return active[1]
        return None

    _UNMATCHED_NA_SLOTS = ("double", "int", "int64_t", "std::string", "bool")

    def _visit_selection_value(
        self,
        node,
        target: str,
        lines: list[str],
        indent: int,
        target_cpp_type: str | None = None,
        slot_cpp_type: str | None = None,
        function_result: bool = False,
    ) -> None:
        """An if/switch whose value a declaration, a reassignment or a
        function's last statement (``function_result``) takes.

        TradingView: an if without else, an else-if chain without a final
        else or a switch without default is na when no arm runs -- a numeric
        or string na, false for a bool -- as a function's last statement,
        nested in a taken arm, and as the value a global, reassigned or local
        variable takes, which does not keep its previous bar's value (TradingView
        probe ``if_tail_na``). ``slot_cpp_type`` is the target's C++ type;
        a handle or collection slot keeps its existing lowering. An ``int``
        an epoch reaches is stored ``int64_t`` (``target_cpp_type``, the
        slot's integer width), and its na is the 64-bit sentinel: ``na<int>()``
        widened there is a value, not na (quirk 9).
        """
        saved = getattr(self, "_unmatched_value_na", None)
        saved_slot = getattr(self, "_selection_slot", None)
        if slot_cpp_type == "int" and target_cpp_type == "int64_t":
            slot_cpp_type = "int64_t"
        if slot_cpp_type in self._UNMATCHED_NA_SLOTS:
            self._unmatched_value_na = (
                target, self._na_value_for_type(slot_cpp_type))
        self._selection_slot = (target, slot_cpp_type, function_result)
        try:
            effective_target_cpp_type = target_cpp_type
            if (effective_target_cpp_type is None
                    and self._selection_contains_na(node)):
                effective_target_cpp_type = slot_cpp_type
            self._visit_if_switch_expr(
                node,
                target,
                lines,
                indent,
                target_cpp_type=effective_target_cpp_type,
            )
        finally:
            self._unmatched_value_na = saved
            self._selection_slot = saved_slot

    def _selection_slot_cpp_type(self, target: str, target_cpp_type: str | None) -> str | None:
        """The C++ type of the variable an if/switch arm writes its value to.

        ``target_cpp_type`` is the type the arms convert to. It is None where
        an arm needs no conversion (an array, a double); the variable's own
        type is then the one ``_visit_selection_value`` was given.
        """
        slot = getattr(self, "_selection_slot", None)
        if slot is not None and slot[0] == target and slot[1] is not None:
            return slot[1]
        return target_cpp_type

    def _result_has_no_place_for(self, value, target: str) -> bool:
        """Whether ``value``, an arm of a function's last if/switch, is a
        collection, a drawing or an object while the function returns a scalar
        or a string.

        The arms can differ in type as long as no caller reads the value, so
        such an arm is run for its effect and the result keeps its default.
        """
        slot = getattr(self, "_selection_slot", None)
        return (slot is not None and slot[0] == target and slot[2]
                and (slot[1] in self._TAIL_SCALAR_CPP or slot[1] == "std::string")
                and self._handle_spec(self._type_spec_from_expr(value)) is not None)

    def _na_value_for_type(self, cpp_type: str | None) -> str:
        """``na`` of a value slot: a numeric or string na, else its default."""
        if cpp_type is None:
            return "na<double>()"
        if cpp_type in ("double", "int", "int64_t", "std::string"):
            return f"na<{cpp_type}>()"
        return self._default_for_type(cpp_type)

    _TAIL_SCALAR_CPP = ("double", "int", "int64_t", "bool")

    def _tail_value_cpp_type(self, stmt) -> str | None:
        """C++ type of the value a value-producing last statement leaves: a
        scalar, a string or the handle of a collection, a drawing or an
        object. None for any other value.

        Judged from the statement itself -- a declaration's type hint and
        right-hand side, an assignment's target and right-hand side -- so the
        answer does not depend on whether its local has been emitted yet.
        """
        handle = self._handle_spec(self._type_spec_from_expr(
            stmt.expr if isinstance(stmt, ExprStmt) else stmt))
        if handle is not None:
            if (isinstance(stmt, Assignment)
                    and self._receiver_must_run_once(stmt.target)):
                return None
            return self._type_spec_to_cpp(handle)
        if isinstance(stmt, ExprStmt):
            parts, typed = [stmt.expr], stmt.expr
        elif isinstance(stmt, VarDecl) and stmt.name:
            parts, typed = [stmt.value], stmt.value
            if stmt.type_hint:
                spec = self._type_spec_from_hint_name(stmt.type_hint)
                if spec is None or spec.kind != "primitive":
                    return None
                return self._type_spec_to_cpp(spec)
        elif (isinstance(stmt, Assignment)
                and isinstance(stmt.target, (Identifier, MemberAccess))):
            parts, typed = [stmt.target, stmt.value], stmt.target
        else:
            return None
        for part in parts:
            if part is None:
                return None
            spec = self._type_spec_from_expr(part)
            if spec is not None and spec.kind != "primitive":
                return None
        value_cpp = self._infer_type(typed)
        if value_cpp in self._TAIL_SCALAR_CPP or value_cpp == "std::string":
            return value_cpp
        return None

    def _receiver_must_run_once(self, target) -> bool:
        """Whether reading a field back would repeat what its receiver does:
        ``marks.pop().tag`` removes another element, and a function of the
        script can keep state from call to call."""
        return isinstance(target, MemberAccess) and any(
            isinstance(part, FuncCall)
            and (self._call_has_ordered_effect(part)
                 or bool(self._wide_callable_args(part)))
            for part in self._walk_ast(target.object)
        )

    def _tail_value_fits(self, stmt, slot_cpp_type: str | None) -> bool:
        """Whether the value a last statement leaves fits the slot it feeds.

        A scalar (numeric or bool) fits every scalar slot. A string and the
        handle of a collection, a drawing or an object convert to nothing
        else: they fit a slot of their own C++ type, and an array also one
        that can be na. A statement whose value does not fit is run, and its
        slot keeps the default. ``slot_cpp_type`` None is a double or string
        slot.
        """
        value_cpp = self._tail_value_cpp_type(stmt)
        if value_cpp is None:
            return False
        scalar = value_cpp in self._TAIL_SCALAR_CPP
        if slot_cpp_type is None:
            return scalar or value_cpp == "std::string"
        if slot_cpp_type in self._TAIL_SCALAR_CPP:
            return scalar
        return slot_cpp_type in (value_cpp, f"_PFArrayHistoryValue<{value_cpp}>")

    def _loop_value_cpp_type(self, node, slot_cpp_type: str | None) -> str | None:
        """C++ type of the value a loop leaves, when its body's last statement
        yields one that fits ``slot_cpp_type``; None otherwise."""
        return self._block_value_cpp_type(
            getattr(node, "body", None) or [], slot_cpp_type
        )

    def _block_value_cpp_type(self, body: list, slot_cpp_type: str | None) -> str | None:
        """C++ type of the value a block's last statement yields into
        ``slot_cpp_type`` (through nested loops and if/switch arms), or None
        when it yields none that fits."""
        if not body:
            return None
        last = body[-1]
        if isinstance(last, (ForStmt, ForInStmt, WhileStmt)):
            return self._block_value_cpp_type(last.body, slot_cpp_type)
        if isinstance(last, IfStmt):
            arms = [last.body] + ([last.else_body] if last.else_body else [])
        elif isinstance(last, SwitchStmt):
            arms = [body_ for _, body_ in last.cases] + (
                [last.default_body] if last.default_body else [])
        else:
            arms = None
        if arms is not None:
            # Every arm must yield a fitting value of one type; a missing
            # else/default arm is na on its path.
            found = {self._block_value_cpp_type(arm, slot_cpp_type) for arm in arms}
            return found.pop() if len(found) == 1 and None not in found else None
        if self._statement_value_node(last) is None and not isinstance(last, ExprStmt):
            return None
        if isinstance(last, ExprStmt) and (
                self._call_is_void(last.expr) or self._is_skip_expr(last.expr)
                or self._is_void_table_call(last.expr)):
            return None
        if not self._tail_value_fits(last, slot_cpp_type):
            return None
        return slot_cpp_type or self._tail_value_cpp_type(last)

    @staticmethod
    def _statement_value_node(stmt):
        """The node whose value a value-producing statement leaves, or None.

        TradingView makes the last statement of a function or an if/switch
        arm its value: ``x := e`` and ``x += e`` (every compound operator)
        yield the target's new value, ``obj.f := e`` the field's, and a
        declaration ``[var] [T] x = e`` the declared variable's (TradingView probes
        ``tail_reassign`` / ``tail_decl`` / ``tail_var_decl``).
        """
        if isinstance(stmt, Assignment) and isinstance(
                stmt.target, (Identifier, MemberAccess)):
            return stmt.target
        if isinstance(stmt, VarDecl) and stmt.name:
            node = Identifier(name=stmt.name)
            node.loc = stmt.loc
            return node
        return None

    def _visit_switch(self, node: SwitchStmt, lines: list[str], indent: int) -> None:
        pad = "    " * indent
        if node.expr:
            expr_var = f"__switch_val_{self._switch_counter}"
            self._switch_counter += 1
            lines.append(f"{pad}auto {expr_var} = {self._visit_expr(node.expr)};")
            for i, (case_expr, case_body) in enumerate(node.cases):
                prefix = "if" if i == 0 else "else if"
                case_val = self._visit_expr(case_expr)
                lines.append(f"{pad}{prefix} ({expr_var} == {case_val}) {{")
                self._visit_block_statements(case_body, lines, indent + 1)
                lines.append(f"{pad}}}")
        else:
            for i, (case_expr, case_body) in enumerate(node.cases):
                prefix = "if" if i == 0 else "else if"
                cond = self._coerce_bool_expr(
                    self._visit_expr(case_expr), case_expr
                )
                lines.append(f"{pad}{prefix} ({cond}) {{")
                self._visit_block_statements(case_body, lines, indent + 1)
                lines.append(f"{pad}}}")

        if node.default_body:
            lines.append(f"{pad}else {{")
            self._visit_block_statements(
                node.default_body, lines, indent + 1
            )
            lines.append(f"{pad}}}")

    # ------------------------------------------------------------------
    # If/switch expression helpers
    # ------------------------------------------------------------------

    # _default_for_type lives on TypeInferer — see codegen/types.py.

    def _emit_body_with_assign(
        self,
        body: list,
        target: str,
        lines: list[str],
        indent: int,
        target_cpp_type: str | None = None,
    ) -> None:
        """Emit a body block where the last expression becomes an assignment."""
        if not body:
            return
        for i, stmt in enumerate(body):
            if i == len(body) - 1:
                # Last statement — try to turn into assignment
                context = getattr(self, "_security_selection_context", None)
                if (context is not None and isinstance(stmt, VarDecl)
                        and id(stmt) in context["declarations"]):
                    self._visit_stmt(stmt, lines, indent)
                    name = context["declarations"][id(stmt)]
                    cpp = (self._security_helper_series_value(name, "0")
                           if stmt.is_var or stmt.is_varip else name)
                    cpp = self._coerce_int_slot(
                        cpp, stmt.value, self._int_slot_cpp_type(None, target_cpp_type))
                    lines.append(
                        f"{'    ' * indent}{self._array_journal_initializer(target, cpp)}")
                    return
                if isinstance(stmt, ExprStmt):
                    # Check if it's a skip expr
                    if self._is_skip_expr(stmt.expr):
                        return
                    # A void drawing setter / delete / visual-noop cannot be the
                    # branch's value (it lowers to a void C++ call) — emit it as
                    # a statement and leave ``target`` at its default. A
                    # table's method, kept for its arguments, is no value either.
                    if (self._call_is_void(stmt.expr) or self._is_void_table_call(stmt.expr)
                            or self._result_has_no_place_for(stmt.expr, target)):
                        self._visit_stmt(stmt, lines, indent)
                        return
                    cpp = self._coerce_int_slot(
                        self._visit_rhs_value(
                            stmt.expr,
                            target_cpp_type=target_cpp_type,
                        ),
                        stmt.expr,
                        self._int_slot_cpp_type(None, target_cpp_type),
                    )
                    pad = "    " * indent
                    lines.append(f"{pad}{self._array_journal_initializer(target, cpp)}")
                elif isinstance(stmt, IfStmt):
                    # Nested if expression
                    self._visit_if_switch_expr(
                        stmt,
                        target,
                        lines,
                        indent,
                        target_cpp_type=target_cpp_type,
                    )
                elif isinstance(stmt, SwitchStmt):
                    self._visit_if_switch_expr(
                        stmt,
                        target,
                        lines,
                        indent,
                        target_cpp_type=target_cpp_type,
                    )
                elif (self._statement_value_node(stmt) is not None
                        and (self._tail_value_fits(stmt, target_cpp_type)
                             or self._tail_value_fits(
                                 stmt, self._selection_slot_cpp_type(
                                     target, target_cpp_type)))):
                    # ``y := v * 5`` / ``y += v`` / ``float y = v`` /
                    # ``line l = line.new(...)`` as the value: run the
                    # statement, then read what it left.
                    self._visit_stmt(stmt, lines, indent)
                    value = self._statement_value_node(stmt)
                    cpp = self._coerce_int_slot(
                        self._visit_rhs_value(
                            value, target_cpp_type=target_cpp_type,
                        ),
                        value,
                        self._int_slot_cpp_type(None, target_cpp_type),
                    )
                    pad = "    " * indent
                    lines.append(f"{pad}{self._array_journal_initializer(target, cpp)}")
                elif isinstance(stmt, (ForStmt, ForInStmt, WhileStmt)):
                    self._emit_loop_with_assign(
                        stmt, target, lines, indent,
                        target_cpp_type=target_cpp_type,
                    )
                else:
                    self._visit_stmt(stmt, lines, indent)
            else:
                self._visit_stmt(stmt, lines, indent)

    def _visit_if_switch_expr(
        self,
        node,
        target: str,
        lines: list[str],
        indent: int,
        target_cpp_type: str | None = None,
    ) -> None:
        """Emit an if/switch used as an expression, assigning to target."""
        pad = "    " * indent
        nullable_collection_target = (
            self._is_nullable_collection_cpp_type(target_cpp_type)
            or (
                target_cpp_type is not None
                and target_cpp_type.startswith("std::vector")
            )
        )

        def emit_implicit_na_fallback() -> None:
            """Reset a nullable ID when an expression has no matching arm."""
            lines.append(f"{pad}else {{")
            lines.append(
                f"{pad}    {target} = {target_cpp_type}{{}};"
            )
            lines.append(f"{pad}}}")

        if isinstance(node, IfStmt):
            cond = self._coerce_bool_expr(
                self._visit_expr(node.condition), node.condition
            )
            lines.append(f"{pad}if ({cond}) {{")
            self._emit_block_with_assign(
                node.body,
                target,
                lines,
                indent + 1,
                target_cpp_type=target_cpp_type,
            )
            lines.append(f"{pad}}}")
            if node.else_body:
                if len(node.else_body) == 1 and isinstance(node.else_body[0], IfStmt):
                    lines[-1] = f"{pad}}} else"
                    self._visit_if_switch_expr(
                        node.else_body[0],
                        target,
                        lines,
                        indent,
                        target_cpp_type=target_cpp_type,
                    )
                else:
                    lines[-1] = f"{pad}}} else {{"
                    self._emit_block_with_assign(
                        node.else_body,
                        target,
                        lines,
                        indent + 1,
                        target_cpp_type=target_cpp_type,
                    )
                    lines.append(f"{pad}}}")
            elif nullable_collection_target:
                # A Pine if-expression without an else evaluates to ``na`` on
                # the unmatched path.  This assignment is essential for
                # non-var globals and reassignments: retaining the prior bar's
                # map/matrix ID would turn the expression into implicit state.
                emit_implicit_na_fallback()
            elif self._unmatched_arm_na(target) is not None:
                lines.append(f"{pad}else {{")
                lines.append(f"{pad}    {self._array_journal_initializer(target, self._unmatched_arm_na(target))}")
                lines.append(f"{pad}}}")
        elif isinstance(node, SwitchStmt):
            if node.expr:
                expr_var = f"__switch_val_{self._switch_counter}"
                self._switch_counter += 1
                lines.append(f"{pad}auto {expr_var} = {self._visit_expr(node.expr)};")
                for i, (case_expr, case_body) in enumerate(node.cases):
                    prefix = "if" if i == 0 else "else if"
                    case_val = self._visit_expr(case_expr)
                    lines.append(f"{pad}{prefix} ({expr_var} == {case_val}) {{")
                    self._emit_block_with_assign(
                        case_body,
                        target,
                        lines,
                        indent + 1,
                        target_cpp_type=target_cpp_type,
                    )
                    lines.append(f"{pad}}}")
            else:
                for i, (case_expr, case_body) in enumerate(node.cases):
                    prefix = "if" if i == 0 else "else if"
                    cond = self._coerce_bool_expr(
                        self._visit_expr(case_expr), case_expr
                    )
                    lines.append(f"{pad}{prefix} ({cond}) {{")
                    self._emit_block_with_assign(
                        case_body,
                        target,
                        lines,
                        indent + 1,
                        target_cpp_type=target_cpp_type,
                    )
                    lines.append(f"{pad}}}")
            if node.default_body:
                # The default has its own lexical scope even with no cases.
                lines.append(f"{pad}else {{" if node.cases else f"{pad}{{")
                self._emit_block_with_assign(
                    node.default_body,
                    target,
                    lines,
                    indent + 1,
                    target_cpp_type=target_cpp_type,
                )
                lines.append(f"{pad}}}")
            elif nullable_collection_target:
                if node.cases:
                    emit_implicit_na_fallback()
                else:
                    lines.append(
                        f"{pad}{target} = {target_cpp_type}{{}};"
                    )
            elif self._unmatched_arm_na(target) is not None:
                na_value = self._unmatched_arm_na(target)
                if node.cases:
                    lines.append(f"{pad}else {{")
                    lines.append(f"{pad}    {self._array_journal_initializer(target, na_value)}")
                    lines.append(f"{pad}}}")
                else:
                    lines.append(f"{pad}{self._array_journal_initializer(target, na_value)}")
