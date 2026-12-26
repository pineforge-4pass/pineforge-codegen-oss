"""Per-callee dispatch + bookkeeping for the analyzer.

This is the largest analyzer mixin (~500 lines). It owns the
``_handle_*_call`` family that routes Pine ``ta.*`` / ``request.*``
/ ``strategy.*`` / ``input.*`` / ``fixnan(...)`` / user-defined
function calls into TA-call-site allocation, ``input.*`` defval
inference, ``request.security()`` recording, ``fixnan`` site
allocation, and per-call-site cloning of TA + series state for
user functions called more than once per bar.

Mixin contract -- host class must provide the following attributes
(all set by ``Analyzer.__init__`` unless noted):

- ``self._ta_call_sites`` (``list[TACallSite]``): TA call-site
  registry. Appended to by ``_handle_ta_call`` and (per-call-site
  clones only) by ``_handle_user_func_call``.
- ``self._ta_counter`` (``int``): monotonically increasing TA member
  index used to mint unique ``_ta_<func>_<n>`` member names.
- ``self._series_bar_fields`` (``set[str]``): bar-field identifiers
  used as TA inputs anywhere in the program.
- ``self._security_calls`` (``list[SecurityCallInfo]``): a per-analyzer
  inventory initialized empty by the host constructor. Both security
  handlers append to it; final analysis also consumes the empty inventory.
- ``self._exit_calls``: strategy.exit calls keyed by their written location.
- ``self._fixnan_counter`` / ``self._fixnan_sites``: ``fixnan(...)``
  member-name counter + site list.
- ``self._symbols`` (``SymbolTable``): consulted by
  ``_handle_input_call`` to type a series-defval input.
- ``self._enum_defs`` (``dict[str, list[str]]``): enum schema, used
  by ``_validate_input_member_tv`` for input.enum() checks.
- ``self._func_defs`` / ``self._func_return_types`` /
  ``self._tuple_shapes``: what each user function gives, captured
  during the initial pass; consumed by ``_handle_user_func_call``.
- ``self._func_series_vars`` / ``self._func_var_members`` /
  ``self._func_ta_ranges``: per-function state needed for
  call-site cloning.
- ``self._func_call_site_count`` / ``self._func_call_cs_map``:
  per-call-site indices populated by ``_handle_user_func_call``.
- ``self._func_infos`` (``list[FuncInfo]``): the function-info list
  surfaced through ``AnalyzerContext``.

Sibling-mixin methods consumed via ``self``:

- ``self._visit`` -- visitor entry (``Analyzer.base``).
- ``self._expr_to_str`` -- expression stringifier
  (``DiagnosticsHelper``); used by ``_handle_ta_call`` to render
  ctor args and by ``_handle_user_func_call`` for the param
  substitution map.
- ``self._warn`` / ``self._error`` (``DiagnosticsHelper``).
- ``self._warn_if_unknown_source_id`` (``DiagnosticsHelper``).
- ``self._input_diag_loc`` (``DiagnosticsHelper``).
- ``self._extract_literal_value`` (``TypeHelper``).
- ``self._security_replay_inventory`` (``Analyzer.base``): the names
  a request replays and the string histories its payload reads, as its
  call knows them. It stays on the host class with
  ``_collect_security_mutable_globals``, the walk of the AST it collects
  them with -- not an isolated call-handling concern.

Output dataclasses (``TACallSite`` / ``FuncInfo`` / ``FixnanCallSite``
/ ``SecurityCallInfo``) are imported from sibling ``contracts.py`` so
the analyzer package's import graph stays a strict DAG with no cycle
back through ``base.py``.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from ..ast_nodes import (
    ASTNode, Assignment, BinOp, BoolLiteral, ExprStmt,
    FuncCall, FuncDef, Identifier, IfStmt, MemberAccess,
    NumberLiteral, StringLiteral, Subscript, SwitchStmt, Ternary, TupleAssign,
    TupleLiteral, UnaryOp, VarDecl, NaLiteral,
)
from ..array_binding import array_value_type
from ..library_inline import WRITTEN_PARAMETERS
from ..method_binding import MethodBindError, bind_method_call, signature_from_callable
from ..input_defaults import (
    PLAIN_INPUT_STRING_DEFAULT, input_param_names, plain_input_default, plain_input_type,
)
from ..loop_types import (
    FLOAT_REASSIGNMENT, argument_value_spec, has_float_argument_value,
    has_fractional_int_value, listed_value_spec,
)
from ..diagnostic_codes import render_diagnostic
from ..drawing_all import DRAWING_ALL_KINDS
from ..errors import Phase, SourceLocation
from ..limits import MAX_NESTING_DEPTH, iter_ast_nodes, limit_error
from ..external_requests import FEED_LOWERING, LOWERING_ANNOTATION, SYMBOL_LOWERINGS
from ..intrinsic_binding import bound_forms, number_range_refusal
from ..matrix_overloads import is_number_type
from ..pine_spelling import expr_start
from ..security_contexts import (
    CONTEXT_ANNOTATION, DEAD_ANNOTATION, OBJECT_PARTS_ANNOTATION, OPENED_ANNOTATION,
    OWN_LINES_ANNOTATION, request_argument, request_arguments, request_parameters,
)
from ..symbols import PineType, TypeSpec, public_type_name, unify_pine_types
from ..written_types import element_type
from .. import signatures as sigs
from .. import tv_input_choices as tv_in
from .contracts import (
    FixnanCallSite, FuncInfo, SecurityCallInfo, TACallSite, TupleShape,
)
from .growth import clone_owned_by, count_state_copies
from .operators import builtin_result
from .qualifiers import _is_pure_call, _is_series_declaration
from .types import OperatorTypeQuery
from .tables import (
    BAR_FIELDS, TA_CLASS_MAP, TA_MULTI_CTOR, TA_NO_CTOR, TA_PERIOD_ARG,
    TA_TUPLE_RETURNS, TA_TUPLE_ELEMENT_COUNTS, TA_COMPUTE_ARGS,
    TA_LENGTH_ONLY_DEFAULT_SOURCE,
)


# The kinds of value a request gives, alone and in a tuple (see
# ``_handle_request_call``); an ``na`` element is stored as a double like every
# numeric one. An element the definition leaves untyped is typed at the call
# (``_security_callsite_tuple_types``), by its own value
# (``_tuple_value_types``) or refused.
_HINT_TYPES = {
    "int": PineType.INT, "float": PineType.FLOAT, "bool": PineType.BOOL,
    "string": PineType.STRING, "color": PineType.COLOR,
}
# What a length can be made of, beside calls (``_length_expression``).
_LENGTH_PARTS = (
    NumberLiteral, StringLiteral, BoolLiteral, NaLiteral, Identifier,
    MemberAccess, BinOp, UnaryOp, Ternary,
)
_REQUESTED_TYPES = frozenset({*_HINT_TYPES.values(), PineType.NA})
_UNTYPED = frozenset({PineType.VOID, PineType.UNKNOWN})
_NO_NUMBERS = frozenset({PineType.BOOL, PineType.STRING, PineType.COLOR})


class CallHandlers:
    """``_handle_*_call`` dispatch + bookkeeping for analyzer call-sites.

    Mixed into ``Analyzer``; not meant to be instantiated standalone.
    See the module docstring for the host-class state contract."""

    # ------------------------------------------------------------------
    # TA call handling
    # ------------------------------------------------------------------

    def _callsite_primitive_expr_type(
        self,
        expr: ASTNode | None,
        parameter_types: dict[str, PineType],
        *,
        local_types: dict[tuple[int, str], PineType] | None = None,
        call_return_types: dict[int, PineType] | None = None,
    ) -> PineType:
        """Infer a primitive return using one written call's parameter types.

        The analyzer's legacy ``FuncInfo`` is definition-wide, but Pine's
        untyped parameters are polymorphic per written call.  Keep this helper
        intentionally primitive and expression-local: it provides the exact
        family needed by history-preserving identity/wrapper functions without
        attempting to monomorphize collections or reference types here.

        The late call-graph reconciliation supplies declaration-bound locals.
        A nested call contributes its result only when the callee's body
        proves it. Other callers retain their lexical query.
        """
        def infer(value):
            return self._callsite_primitive_expr_type(
                value, parameter_types,
                local_types=local_types, call_return_types=call_return_types,
            )

        if expr is None:
            return PineType.UNKNOWN
        constant = self._builtin_constant_info(expr)
        if constant is not None:
            return constant.storage_type
        if isinstance(expr, ExprStmt):
            return infer(expr.expr)
        if isinstance(expr, Identifier):
            if local_types is not None:
                binding = self._identifier_decl_bindings.get(id(expr))
                if binding in local_types:
                    return local_types[binding]
            if expr.name in parameter_types:
                return parameter_types[expr.name]
            if expr.name in {"true", "false"}:
                return PineType.BOOL
            return PineType.UNKNOWN
        if isinstance(expr, Subscript):
            # Pine's history operator preserves the receiver's scalar family.
            return infer(expr.object)
        if isinstance(expr, NumberLiteral):
            return (
                PineType.FLOAT
                if isinstance(expr.value, float)
                else PineType.INT
            )
        if isinstance(expr, BoolLiteral):
            return PineType.BOOL
        if isinstance(expr, NaLiteral):
            return PineType.NA
        if isinstance(expr, StringLiteral):
            return PineType.STRING
        if isinstance(expr, UnaryOp):
            if expr.op == "not":
                return PineType.BOOL
            return infer(expr.operand)
        if isinstance(expr, BinOp):
            left = infer(expr.left)
            right = infer(expr.right)
            if expr.op in {"==", "!=", ">", "<", ">=", "<=", "and", "or"}:
                return PineType.BOOL
            if left == PineType.STRING or right == PineType.STRING:
                return PineType.STRING
            if expr.op == "/" or PineType.FLOAT in {left, right}:
                return PineType.FLOAT
            if left == PineType.INT and right == PineType.INT:
                return PineType.INT
            return PineType.UNKNOWN
        if isinstance(expr, Ternary):
            true_type = infer(expr.true_val)
            false_type = infer(expr.false_val)
            if (self._selection_node_is_na(expr.true_val)
                    or self._selection_node_is_na(expr.false_val)):
                result_type = unify_pine_types(true_type, false_type)
                self._check_bool_na_ternary(expr, result_type)
                if result_type == PineType.INT:
                    # Integer selections keep their definition's return fallback.
                    return PineType.UNKNOWN
                return result_type
            if true_type == false_type:
                return true_type
            if PineType.STRING in {true_type, false_type}:
                return PineType.STRING
            if PineType.FLOAT in {true_type, false_type}:
                return PineType.FLOAT
            return PineType.UNKNOWN
        if isinstance(expr, (IfStmt, SwitchStmt)):
            result_type = self._callsite_body_return_type(
                [expr], parameter_types, call_return_types=call_return_types,
            )
            # Integer selections keep their definition's return fallback.
            return PineType.UNKNOWN if result_type == PineType.INT else result_type
        if isinstance(expr, FuncCall):
            callee = expr.callee
            if call_return_types is not None:
                if id(expr) in call_return_types:
                    return call_return_types[id(expr)]
                builtin = None
                if (
                    isinstance(callee, MemberAccess)
                    and isinstance(callee.object, Identifier)
                    and callee.object.name not in parameter_types
                    and self._identifier_decl_bindings.get(
                        id(callee.object)
                    ) is None
                ):
                    builtin = sigs.get_intrinsic(callee.object.name, callee.member)
                elif (
                    isinstance(callee, Identifier)
                    and (plain := sigs.get_intrinsic(None, callee.name)) is not None
                    and plain.primary.type_of
                    and callee.name not in self._func_defs
                    and callee.name not in parameter_types
                    and self._symbols.resolve(callee.name) is None
                    and not any(name == callee.name for _, name in local_types or ())
                ):
                    builtin = plain
                if builtin is not None:
                    # Only the forms the call binds to: math.round(x) is an int,
                    # and nz(x) has no replacement that leaves its type open.
                    builtin = replace(
                        builtin, signatures=bound_forms(builtin, expr) or builtin.signatures)
                    # Overloads can ask about the same nested expression.
                    # Infer it once with this call's parameter and local types.
                    arguments = {}

                    def type_of(value: ASTNode) -> TypeSpec | None:
                        if id(value) not in arguments:
                            kind = infer(value)
                            arguments[id(value)] = (
                                TypeSpec.primitive(kind.value)
                                if kind in self._ARGUMENT_FAMILIES else None
                            )
                        return arguments[id(value)]

                    return self._primitive_pine_type_from_spec(
                        builtin_result(builtin, expr, type_of=type_of)
                    )
            if isinstance(callee, Identifier):
                if callee.name == "int":
                    return PineType.INT
                if callee.name == "float":
                    return PineType.FLOAT
                if callee.name == "bool":
                    return PineType.BOOL
                # Without a body-proven variant result, a user callable's
                # definition-wide return cache is not a call-site fact.
                # In particular, a pure untyped transform
                # nested inside a polymorphic history wrapper may have been
                # analyzed first as FLOAT even when this path carries an
                # int64 timestamp or bool. Direct-wrapper call edges are
                # reconciled later; arbitrary nested transforms stay UNKNOWN
                # and therefore fail closed instead of source-order coercing.
                return PineType.UNKNOWN
        return PineType.UNKNOWN

    @staticmethod
    def _join_callsite_primitive_types(
        types: list[PineType],
    ) -> PineType:
        if not types or PineType.UNKNOWN in types:
            return PineType.UNKNOWN
        concrete = [value for value in types if value != PineType.NA]
        if not concrete:
            return PineType.NA
        first = concrete[0]
        if all(value == first for value in concrete):
            return first
        if set(concrete).issubset({PineType.INT, PineType.FLOAT}):
            return PineType.FLOAT
        return PineType.UNKNOWN

    def _apply_callsite_local_type_effects(
        self,
        stmt: ASTNode,
        local_types: dict[str, PineType],
        *,
        call_return_types: dict[int, PineType] | None = None,
    ) -> None:
        """Flow one statement's primitive local writes into ``local_types``.

        This is deliberately a small callable-return analysis, not a second
        semantic analyzer. It exists so a terminal alias such as
        ``prior = src[1]; prior`` keeps the exact written-call family. Unknown
        loops/collections remain unknown and cannot silently pick FLOAT.
        """
        if isinstance(stmt, VarDecl):
            if (stmt.annotations or {}).get(FLOAT_REASSIGNMENT):
                # Return variants must keep the declaration's widened storage
                # family even when its written hint or initializer is int.
                local_types[stmt.name] = PineType.FLOAT
                return
            hinted = {
                "int": PineType.INT,
                "float": PineType.FLOAT,
                "bool": PineType.BOOL,
                "string": PineType.STRING,
                "color": PineType.COLOR,
            }.get(stmt.type_hint or "", PineType.UNKNOWN)
            local_types[stmt.name] = (
                hinted
                if hinted != PineType.UNKNOWN
                else self._callsite_primitive_expr_type(
                    stmt.value, local_types, call_return_types=call_return_types,
                )
            )
            return
        if (
            isinstance(stmt, Assignment)
            and isinstance(stmt.target, Identifier)
        ):
            rhs = self._callsite_primitive_expr_type(
                stmt.value, local_types, call_return_types=call_return_types,
            )
            if stmt.op == ":=":
                # Pine variables retain their declaration/inferred primitive
                # family for their lifetime. An ``na``/otherwise unknown
                # declaration may acquire the first concrete family here.
                current = local_types.get(
                    stmt.target.name, PineType.UNKNOWN
                )
                local_types[stmt.target.name] = (
                    current if current != PineType.UNKNOWN else rhs
                )
            else:
                local_types[stmt.target.name] = (
                    self._join_callsite_primitive_types(
                        [
                            local_types.get(
                                stmt.target.name, PineType.UNKNOWN
                            ),
                            rhs,
                        ]
                    )
                )
            return
        if isinstance(stmt, IfStmt):
            before = dict(local_types)
            branch_envs = [
                self._callsite_arm_local_types(body, before, call_return_types)
                for body in (stmt.body, stmt.else_body)
            ]
            all_names = set().union(*(env.keys() for env in branch_envs))
            for name in all_names:
                local_types[name] = self._join_callsite_primitive_types(
                    [
                        env.get(name, before.get(name, PineType.UNKNOWN))
                        for env in branch_envs
                    ]
                )
            return
        if isinstance(stmt, SwitchStmt):
            before = dict(local_types)
            bodies = [body for _, body in stmt.cases]
            if stmt.default_body:
                bodies.append(stmt.default_body)
            else:
                bodies.append([])
            branch_envs = [
                self._callsite_arm_local_types(body, before, call_return_types)
                for body in bodies
            ]
            all_names = set().union(*(env.keys() for env in branch_envs))
            for name in all_names:
                local_types[name] = self._join_callsite_primitive_types(
                    [
                        env.get(name, before.get(name, PineType.UNKNOWN))
                        for env in branch_envs
                    ]
                )

    def _callsite_arm_local_types(
        self,
        body: list[ASTNode],
        before: dict[str, PineType],
        call_return_types: dict[int, PineType] | None,
    ) -> dict[str, PineType]:
        """The types behind one arm of a choice.

        What the arm declares itself ends with it: behind the choice its name
        is the variable further out.
        """
        after = dict(before)
        for child in body:
            self._apply_callsite_local_type_effects(
                child, after, call_return_types=call_return_types,
            )
        for child in body:
            if isinstance(child, VarDecl):
                if child.name in before:
                    after[child.name] = before[child.name]
                else:
                    after.pop(child.name, None)
        return after

    def _callsite_body_return_type(
        self,
        body: list[ASTNode],
        parameter_types: dict[str, PineType],
        *,
        call_return_types: dict[int, PineType] | None = None,
    ) -> PineType:
        if not body:
            return PineType.UNKNOWN
        local_types = dict(parameter_types)
        for stmt in body[:-1]:
            self._apply_callsite_local_type_effects(
                stmt, local_types, call_return_types=call_return_types,
            )
        terminal = body[-1]
        if isinstance(terminal, ExprStmt):
            terminal = terminal.expr
        if isinstance(terminal, VarDecl):
            return self._callsite_primitive_expr_type(
                terminal.value, local_types, call_return_types=call_return_types,
            )
        if isinstance(terminal, IfStmt):
            if not terminal.body:
                return PineType.UNKNOWN
            branches = [terminal.body]
            # A missing else produces contextual ``na`` in Pine and therefore
            # does not erase the concrete family's type.
            if terminal.else_body:
                branches.append(terminal.else_body)
            return self._join_callsite_primitive_types(
                [
                    self._callsite_body_return_type(
                        branch, dict(local_types),
                        call_return_types=call_return_types,
                    )
                    for branch in branches
                ]
            )
        if isinstance(terminal, SwitchStmt):
            bodies = [case_body for _, case_body in terminal.cases]
            if terminal.default_body:
                bodies.append(terminal.default_body)
            if not bodies:
                return PineType.UNKNOWN
            return self._join_callsite_primitive_types(
                [
                    self._callsite_body_return_type(
                        branch, dict(local_types),
                        call_return_types=call_return_types,
                    )
                    for branch in bodies
                ]
            )
        return self._callsite_primitive_expr_type(
            terminal, local_types, call_return_types=call_return_types,
        )

    def _callsite_callable_return_inferred(
        self,
        func_def,
        param_types: list[PineType],
        *,
        call_return_types: dict[int, PineType] | None = None,
    ) -> PineType:
        """Return body inference without a definition-wide fallback."""
        return self._callsite_body_return_type(
            func_def.body,
            {
                name: (
                    param_types[index]
                    if index < len(param_types)
                    else PineType.UNKNOWN
                )
                for index, name in enumerate(func_def.params)
            },
            call_return_types=call_return_types,
        )

    def _callsite_callable_return_type(
        self,
        func_def,
        param_types: list[PineType],
        fallback: PineType,
    ) -> PineType:
        inferred = self._callsite_callable_return_inferred(
            func_def, param_types,
        )
        return inferred if inferred != PineType.UNKNOWN else fallback

    def _check_callsite_operator_types(self, func_def, bound_args) -> None:
        """Validate a written call without publishing its proofs to codegen."""
        declared = self._param_type_specs_from_def(func_def)
        local_types = {
            name: (
                declared[index] if index < len(declared) and declared[index] is not None
                else self._proven_operand_type(bound_args[index])
                if index < len(bound_args) else None
            )
            for index, name in enumerate(func_def.params)
        }
        checked = (id(func_def), *local_types.values())
        if checked in self._checked_calls:
            return
        previous_owner = self._current_top_level_stmt
        previous_scope = self._symbols.current_scope
        # Arguments were queried in the caller. Free names in the body
        # belong to the definition's lexical scope; parameters and locals
        # are supplied separately by the operator query's environment.
        self._symbols.current_scope = self._operator_definition_scopes.get(
            id(func_def), self._symbols.global_scope,
        )
        self._current_top_level_stmt = func_def
        try:
            OperatorTypeQuery(self, local_types).check_body(func_def.body)
        finally:
            self._current_top_level_stmt = previous_owner
            self._symbols.current_scope = previous_scope
        if not self._calls_the_script(func_def):
            self._checked_calls.add(checked)

    def _calls_the_script(self, func_def) -> bool:
        """Whether the body calls a function or a method of the script. What
        that one gives can be known better at a later call. A method is
        written behind a value, a built-in function behind a namespace."""
        return any(
            isinstance(node, FuncCall) and (
                node.callee.name in self._func_defs if isinstance(node.callee, Identifier)
                else self._value_bindings.namespace_name(
                    getattr(node.callee, "object", None)) is None)
            for node, _depth in iter_ast_nodes(func_def))

    def _merge_ta_args(self, func_name: str, node: FuncCall) -> list:
        """Merge positional args and kwargs into a unified positional list."""
        param_names = sigs.get_param_names("ta", func_name)
        if param_names is None and func_name == "sum":
            param_names = sigs.get_param_names("math", "sum")
        if param_names is None or not node.kwargs:
            return list(node.args)

        # Start with positional args
        merged = list(node.args)
        # Fill in kwargs at their expected positions
        for i, pname in enumerate(param_names):
            if pname in node.kwargs:
                # Extend list if needed
                while len(merged) <= i:
                    merged.append(None)
                if merged[i] is None:
                    merged[i] = node.kwargs[pname]
        # Remove trailing Nones
        while merged and merged[-1] is None:
            merged.pop()
        return merged

    def _constant_resolver(self):
        """Share the lexical constant index across input and TA arguments."""
        resolver = getattr(self, "_constant_default_resolver", None)
        if resolver is None:
            from ..codegen.constant_values import ConstantResolver
            resolver = self._constant_default_resolver = ConstantResolver(
                self._ast, self._budget)
        return resolver

    def _constant_argument_value(self, node):
        resolver = self._constant_resolver()
        # Also admit immutable inferred globals, never an input's default.
        proof = resolver.expression(node) or resolver._scalar(node, 0, contract="input")
        return proof.value if proof is not None else None

    def _handle_ta_call(self, func_name: str, node: FuncCall) -> PineType:
        """Handle ta.* function calls."""
        # Visit all args for side effects (series detection, etc.)
        for arg in node.args:
            self._visit(arg)
        for val in node.kwargs.values():
            self._visit(val)

        # ta.vwap(source, anchor, stdev_mult) → 3-arg bands form.
        # When called with 3 args (or anchor/stdev_mult kwargs), remap to the
        # internal "vwap_bands" key which maps to ta::VWAPBands (returns tuple).
        merged_v = None
        if func_name == "vwap":
            param_names_v = ["source", "anchor", "stdev_mult"]
            merged_v = list(node.args)
            for i, pname in enumerate(param_names_v):
                if pname in node.kwargs:
                    while len(merged_v) <= i:
                        merged_v.append(None)
                    if merged_v[i] is None:
                        merged_v[i] = node.kwargs[pname]
            if len(merged_v) >= 3:
                func_name = "vwap_bands"

            # An explicit anchor, including timeframe.change("1D"/"D"), is a
            # Pine series condition. TA1's anchored classes must see it on
            # every bar; only the omitted-anchor spelling keeps the historical
            # session-day VWAP class.
            anchor = merged_v[1] if len(merged_v) > 1 else None
            if anchor is not None:
                func_name = (
                    "vwap_anchored_bands"
                    if len(merged_v) >= 3
                    else "vwap_anchored"
                )

        if func_name not in TA_CLASS_MAP and func_name != "pivot_point_levels":
            return PineType.FLOAT

        # Merge positional + kwargs into a unified arg list. The band form has
        # no signature of its own: its arguments are ``ta.vwap``'s, merged above.
        if func_name in ("vwap_bands", "vwap_anchored", "vwap_anchored_bands") and merged_v is not None:
            all_args = merged_v
        else:
            all_args = self._merge_ta_args(func_name, node)

        # ta.tr(handle_na) — TV v6 default for handle_na is false. When the
        # caller omits the arg, inject the explicit ``false`` so the C++
        # TR ctor receives an unambiguous compile-time literal at the
        # initializer-list site (`_ta_tr_1(false)`).
        if func_name == "tr" and not all_args:
            default_arg = BoolLiteral(value=False)
            self._visit(default_arg)
            all_args = [default_arg]

        if func_name == "vwap" and not all_args:
            # The Pine v6 reference gives hlc3 as the source of bare ta.vwap.
            # On a daily bar, ta.vwap equals hlc3 as recorded on TradingView.
            default_src = Identifier(name="hlc3")
            self._visit(default_src)
            for field in ("high", "low", "close"):
                self._series_bar_fields.add(field)
            all_args = [default_src]

        # ``pivot_point_levels(type, anchor, developing)`` retains the
        # historical free-function lowering only for the constant values the
        # free function computes: anchor=true on every bar and
        # developing=false for the Fibonacci, Classic, and Camarilla types.
        # The public TradingView pivot tape pins Traditional, Woodie, and DM
        # to the TA1 formulas, including the high Traditional levels.
        if func_name == "pivot_point_levels":
            self._series_bar_fields.update(("high", "low", "close"))
            if len(all_args) == 2:
                developing = sigs.TA_FUNCTIONS[func_name].primary.params[2]
                all_args.append(BoolLiteral(value=developing.default, loc=node.loc))
            exact = (
                len(all_args) >= 3
                and self._constant_argument_value(all_args[1]) is True
                and self._constant_argument_value(all_args[2]) is False
                and self._constant_argument_value(all_args[0]) in {
                    "Fibonacci", "Classic", "Camarilla"
                }
            )
            if exact:
                return PineType.FLOAT
            self._ta_counter += 1
            site = TACallSite(
                member_name=f"_ta_pivot_point_levels_{self._ta_counter}",
                class_name="_PFPivotPointLevels",
                ctor_args=[],
                compute_args=all_args[:3],
                returns_tuple=False,
                node=node,
                is_static=False,
                owner_func=(self._enclosing_func_names[-1]
                            if self._enclosing_func_names else None),
            )
            self._ta_call_sites.append(site)
            self._ta_member_names.add(site.member_name)
            return PineType.FLOAT  # actual array<float> handled by type inference

        # The one-arg forms ta.highest(length) / ta.lowest(length) /
        # ta.highestbars(length) / ta.lowestbars(length), positional or
        # ``length=``: the source defaults to high / low. Remap so all_args =
        # [default_source, length_arg]; highestbars / lowestbars used to send
        # the length to compute() as the source.
        default_source = TA_LENGTH_ONLY_DEFAULT_SOURCE.get(func_name)
        if default_source is not None and (
                len(all_args) == 1 or (len(all_args) == 2 and all_args[0] is None)):
            default_src = Identifier(name=default_source)
            self._visit(default_src)
            self._series_bar_fields.add(default_source)
            all_args = [default_src, all_args[-1]]

        self._ta_counter += 1
        class_name = TA_CLASS_MAP[func_name]
        member_name = f"_ta_{func_name}_{self._ta_counter}"
        returns_tuple = func_name in TA_TUPLE_RETURNS
        if returns_tuple:
            count = TA_TUPLE_ELEMENT_COUNTS[func_name]
            self._tuple_shapes[id(node)] = TupleShape(count, (PineType.FLOAT,) * count)

        # vwap_bands special dispatch: ta.vwap(source, stdev_mult=...), the
        # band form without an anchor.
        # ctor receives stdev_mult only; compute receives source only.
        # VWAPBands resets on the symbol's session day, the default anchor;
        # a call that writes an anchor took the anchored class above.
        if func_name == "vwap_bands":
            ctor_args: list[str] = []
            if len(all_args) >= 3 and all_args[2] is not None:
                ctor_args = [self._expr_to_str(all_args[2])]
            compute_args: list = []
            if all_args and all_args[0] is not None:
                compute_args = [all_args[0]]
            is_static = self._global_scope and all(self._is_static_expression(arg) for arg in compute_args)
            site = TACallSite(
                member_name=member_name,
                class_name=class_name,
                ctor_args=ctor_args,
                compute_args=compute_args,
                returns_tuple=returns_tuple,
                node=node,
                is_static=is_static,
                owner_func=(self._enclosing_func_names[-1] if self._enclosing_func_names else None),
            )
            site._bound_ctor_nodes = all_args[2:3] if ctor_args else []
            self._ta_call_sites.append(site)
            self._ta_member_names.add(site.member_name)
            return PineType.FLOAT

        # Determine constructor args
        ctor_args: list[str] = []
        ctor_nodes: list = []
        effective_multi_ctor = TA_MULTI_CTOR.copy()
        if func_name in ("pivothigh", "pivotlow") and len(all_args) == 3:
            effective_multi_ctor[func_name] = [1, 2]

        if func_name in TA_NO_CTOR:
            pass
        elif func_name in effective_multi_ctor:
            for idx in effective_multi_ctor[func_name]:
                if idx < len(all_args) and all_args[idx] is not None:
                    ctor_args.append(self._expr_to_str(all_args[idx]))
                    ctor_nodes.append(all_args[idx])
        elif func_name in TA_PERIOD_ARG:
            idx = TA_PERIOD_ARG[func_name]
            if idx < len(all_args) and all_args[idx] is not None:
                ctor_args.append(self._expr_to_str(all_args[idx]))
                ctor_nodes.append(all_args[idx])

        # Determine compute args (all args that aren't ctor args)
        compute_args: list = []
        ctor_indices = set()
        if func_name in effective_multi_ctor:
            ctor_indices = set(effective_multi_ctor[func_name])
        elif func_name in TA_PERIOD_ARG:
            ctor_indices = {TA_PERIOD_ARG[func_name]}

        if func_name in TA_COMPUTE_ARGS:
            for i in TA_COMPUTE_ARGS[func_name]:
                if i < len(all_args) and all_args[i] is not None:
                    compute_args.append(all_args[i])
        else:
            for i, arg in enumerate(all_args):
                if i not in ctor_indices and arg is not None:
                    compute_args.append(arg)

        is_static = self._global_scope and all(self._is_static_expression(arg) for arg in compute_args)
        site = TACallSite(
            member_name=member_name,
            class_name=class_name,
            ctor_args=ctor_args,
            compute_args=compute_args,
            returns_tuple=returns_tuple,
            node=node,
            is_static=is_static,
            owner_func=(self._enclosing_func_names[-1] if self._enclosing_func_names else None),
            ctor_nodes=ctor_nodes,
        )
        self._ta_call_sites.append(site)
        self._ta_member_names.add(site.member_name)

        return PineType.FLOAT

    def _lower_tf_list_spec(self, inner: PineType) -> TypeSpec:
        """The list that a lower-timeframe request of a tuple gives for one
        member; its whole numbers can be times."""
        return TypeSpec.array(
            TypeSpec.primitive("int64") if inner == PineType.INT
            else self._pine_type_to_spec(inner))

    def _requested_tuple_shape(self, value: ASTNode) -> TupleShape | None:
        """What a request of ``value`` gives when that is several values. A
        member the definition leaves untyped is typed by this call."""
        shape = self._tuple_shape(value)
        if shape is None:
            return None
        # A name may hold a missing member of a request; only that of a tuple
        # the script takes apart itself needs a type.
        shape = shape._replace(missing=())
        if PineType.UNKNOWN not in shape.types or not isinstance(value, FuncCall):
            return shape
        return shape._replace(types=self._security_callsite_tuple_types(value, shape.types))

    def _security_callsite_tuple_types(
        self,
        call: FuncCall,
        element_types: tuple[PineType, ...],
        caller_types: dict[str, PineType] | None = None,
    ) -> tuple[PineType, ...]:
        """Type the elements a helper's definition leaves untyped from this
        request.security call's arguments (``f(high, 10)``: ``src[k]`` is a
        float), following the helper's top-level declarations and a last line
        that calls another helper. An element still untyped keeps ``UNKNOWN``
        and is refused."""
        methods = self._bound_method_defs.get(id(call), ())
        if methods:
            # A method's first parameter is the value it is called on.
            method_key, fdef = methods[0]
            bound = self._method_call_bindings[id(call), method_key].args_by_param
            args = [call.callee.object, *bound]
        else:
            fdef = (self._func_defs.get(call.callee.name)
                    if isinstance(call.callee, Identifier) else None)
            args = self._bind_callable_args(call, fdef.params) if fdef is not None else []
        if fdef is None or not fdef.body:
            return element_types
        final = fdef.body[-1]
        final = final.expr if isinstance(final, ExprStmt) else final
        handed_on = isinstance(final, FuncCall)
        if not handed_on and (
                not isinstance(final, TupleLiteral) or len(final.elements) != len(element_types)):
            return element_types
        caller_types = caller_types or {}

        def arg_type(arg) -> PineType:
            if isinstance(arg, Identifier) and arg.name not in caller_types:
                if arg.name in BAR_FIELDS:
                    return PineType.FLOAT
                if arg.name == "time":
                    return PineType.INT
                sym = self._symbols.resolve(arg.name)
                if sym is not None and sym.pine_type in _REQUESTED_TYPES:
                    return sym.pine_type
            typed = self._callsite_primitive_expr_type(arg, caller_types)
            if typed != PineType.UNKNOWN:
                return typed
            return self._primitive_pine_type_from_spec(self._operator_operand_type(
                arg, {name: self._type_spec_from_hint(kind.value)
                      for name, kind in caller_types.items()}))

        env: dict[str, PineType] = {
            param: arg_type(arg) if arg is not None else PineType.UNKNOWN
            for param, arg in zip(fdef.params, args)
        }
        for stmt in fdef.body[:-1]:
            if isinstance(stmt, VarDecl):
                env[stmt.name] = (
                    _HINT_TYPES.get(stmt.type_hint, PineType.UNKNOWN)
                    if stmt.type_hint
                    else self._callsite_primitive_expr_type(stmt.value, env)
                )
            elif isinstance(stmt, TupleAssign):
                env.update((name, PineType.UNKNOWN) for name in stmt.names)
        if handed_on:
            return self._security_callsite_tuple_types(final, element_types, env)
        refined = []
        taken_kinds = self._taken_kinds.get(id(final), element_types)
        for known, taken, element in zip(element_types, taken_kinds, final.elements):
            if known == PineType.UNKNOWN:
                for typed in (self._callsite_primitive_expr_type(element, env), taken):
                    if typed in _HINT_TYPES.values():
                        known = typed
                        break
            refined.append(known)
        return tuple(refined)

    def _tuple_value_types(
        self, node: TupleLiteral, specs: tuple[TypeSpec | None, ...],
    ) -> tuple[PineType, ...]:
        """The types of a tuple's values, with their exact types in ``specs``."""
        known_types = self._tuple_element_types_by_node.get(id(node), ())
        return tuple(map(self._requested_kind, known_types, node.elements, specs))

    def _given_specs(self, value: ASTNode, shape: TupleShape | None) -> tuple:
        """The full type of what a request of ``value`` gives, or of each part of
        it, read while the names in it are in scope."""
        return (self._type_spec_from_expr(value),) if shape is None else shape.specs

    def _requested_kind(
        self, visited: PineType, value: ASTNode, spec: TypeSpec | None,
    ) -> PineType:
        """The kind of ``value``. The visit gives none to what a method of an
        array gives back, nor to a name that holds it. The exact type ``spec``
        or the value itself tells it, while the names in it are in scope."""
        known = self._kind_or_color(visited, value)
        if spec is None and known in _UNTYPED:
            return self._written_value_type(value)
        if spec == TypeSpec.primitive("int64"):
            spec = TypeSpec.primitive("int")
        kind = self._value_kind(known, spec)
        return PineType.UNKNOWN if kind == PineType.VOID else kind

    def _kind_or_color(self, visited: PineType, value: ASTNode) -> PineType:
        """The kind that the visit of ``value`` gave. A call that makes a
        color is visited without one, and a name that holds it as a float. So
        is a text that is read out of a list."""
        if visited in (PineType.FLOAT, PineType.VOID):
            own = self._operator_operand_type(value)
            for kind in (PineType.COLOR, PineType.STRING):
                if own == TypeSpec.primitive(kind.value):
                    return kind
        return visited

    def _listed_kinds(
        self, value: ASTNode, visited: tuple[PineType, ...],
    ) -> tuple[PineType, ...]:
        """The kinds in the arrays that a finer timeframe gives of ``value``,
        one for each part of a tuple. The visit, which gave ``visited``, takes
        every indicator and ``nz`` for a float. What the script writes tells a
        whole number and a bool, through its names and its functions, too."""
        written = listed_value_spec(
            value, self._loop_type_sources, self._value_bindings.declaration_bindings)
        if not isinstance(written, tuple):
            written = (written,)
        if len(written) != len(visited):
            return visited
        told = {TypeSpec.primitive(kind.value): kind for kind in (PineType.INT, PineType.BOOL)}
        return tuple(
            told.get(spec, kind) if kind == PineType.FLOAT else kind
            for kind, spec in zip(visited, written))

    def _written_value_type(
        self, node: ASTNode, followed: tuple[int, ...] = (), *, taken: bool = False,
    ) -> PineType:
        """The type ``node`` itself shows, ``UNKNOWN`` where it shows none.
        ``followed`` are the declarations already on the way to it. With
        ``taken`` a value out of a list has the type of the list's values."""
        if isinstance(node, NaLiteral):
            return PineType.NA
        number = argument_value_spec(
            node, self._loop_type_sources, self._value_bindings.declaration_bindings)
        if number in (TypeSpec.primitive("int"), TypeSpec.primitive("float")):
            return self._primitive_pine_type_from_spec(number)
        if isinstance(node, Ternary):
            return unify_pine_types(
                self._written_value_type(node.true_val, followed, taken=taken),
                self._written_value_type(node.false_val, followed, taken=taken),
            )
        if isinstance(node, Subscript):
            return self._written_value_type(node.object, followed, taken=taken)
        if isinstance(node, UnaryOp) and node.op != "not":
            return self._written_value_type(node.operand, followed, taken=taken)
        if isinstance(node, Identifier):
            symbol = self._symbols.resolve(node.name)
            if symbol is not None and symbol.pine_type not in _UNTYPED:
                return symbol.pine_type
            declaration = getattr(symbol, "_pf_decl_node", None)
            if isinstance(declaration, VarDecl) and id(declaration) not in followed:
                return self._written_value_type(
                    declaration.value, (*followed, id(declaration)), taken=taken)
            return PineType.UNKNOWN
        if isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess):
            method = node.callee.member
            if any(key.rsplit(".", 1)[-1] == method for key in self._method_signatures):
                return PineType.UNKNOWN
            kind = array_value_type(method)
            if taken and kind == PineType.UNKNOWN:
                spec = self._type_spec_from_expr(node)
                kind = (PineType.INT if spec == TypeSpec.primitive("int64")
                        else self._primitive_pine_type_from_spec(spec))
            return kind
        return self._callsite_primitive_expr_type(node, {})

    def _require_request_expression(self, node: FuncCall, expression) -> None:
        if expression is None:
            message, _ = render_diagnostic(
                "PF-E2025", {"key": f"request.{node.callee.member}", "name": "expression"})
            self._error(message, expr_start(node).loc)

    def _request_facts(self, node: FuncCall, symbol, currency) -> dict[str, Any]:
        """What the record of a request says when its symbol is not the
        chart's on every path (``SecurityCallInfo.foreign``), and when it is
        opened where its line is reached. The engine is asked for the text
        such a ``symbol`` holds, and any ``currency``, so each must be one."""
        notes = node.annotations or {}
        lowering = notes.get(LOWERING_ANNOTATION)
        facts: dict[str, Any] = {"currency": currency, "opened": OPENED_ANNOTATION in notes}
        texts = [("currency", currency)]
        if lowering in SYMBOL_LOWERINGS:
            facts.update(foreign=True, chart_only=lowering != FEED_LOWERING)
            texts.insert(0, ("symbol", symbol))
        scope = self._symbols.current_scope
        if CONTEXT_ANNOTATION in notes:
            # What the calls of a helper hand over reads the script's own names.
            self._symbols.current_scope = self._symbols.global_scope
        types = [None if value is None else self._operator_operand_type(value)
                 for _, value in texts]
        self._symbols.current_scope = scope
        for (name, value), actual in zip(texts, types):
            if actual is not None and (
                    actual.kind != "primitive" or actual.name not in ("string", "na")):
                message, _ = render_diagnostic("PF-E2095", {
                    "function_name": f"request.{node.callee.member}",
                    "argument_type": public_type_name(actual) or str(actual),
                    "parameter_type": "string",
                    "name": name,
                })
                self._error(message, expr_start(value).loc)
        return facts

    def _refuse_requested_drawings(self, node: FuncCall, expression: ASTNode) -> None:
        """A request gives values. Drawings, alone or listed, are the chart's."""
        given = self._type_spec_from_expr(expression)
        item = given.element if given is not None and given.kind == "array" else given
        if (item is None or item.kind != "udt" or item.name not in DRAWING_ALL_KINDS
                or (node.annotations or {}).get(DEAD_ANNOTATION)):
            return
        message, _ = render_diagnostic("PF-E2095", {
            "function_name": f"request.{node.callee.member}",
            "argument_type": public_type_name(given),
            "parameter_type": "float",
            "name": "expression",
        })
        self._error(message, expr_start(expression).loc)

    def _handle_request_call(self, func_name: str, node: FuncCall) -> PineType:
        """Register a request.* call on its first visit. What asks for its type
        afterwards, as a list that it stands in does, visits it once more."""
        _node, kind = self._request_kinds.get(id(node), (None, None))
        if kind is None:
            kind = self._register_request_call(func_name, node)
            # The node goes with it, so that no later one can have its id.
            self._request_kinds[id(node)] = node, kind
        return kind

    def _register_request_call(self, func_name: str, node: FuncCall) -> PineType:
        """Visit what a request.* call is given, and keep what it asks for."""
        if func_name == "security":
            (symbol_node, tf_node, expr_node, gaps_node, lookahead_node,
             ignore, currency, bars_count) = request_arguments(node)
            self._require_request_expression(node, expr_node)

            # Visit non-expression args first (symbol, tf, gaps, lookahead)
            for arg in node.args:
                if arg is not None and arg is not expr_node:
                    self._visit(arg)
            for k, val in node.kwargs.items():
                if val is not None and val is not expr_node:
                    self._visit(val)

            # Track TA sites created by the expression
            ta_start = len(self._ta_call_sites)
            expr_type = self._requested_kind(self._visit(expr_node), expr_node, None)
            self._refuse_requested_drawings(node, expr_node)
            ta_end = len(self._ta_call_sites)
            security_ta_range = (ta_start, ta_end) if ta_end > ta_start else None

            # Assign ID and record the call
            sec_id = len(self._security_calls)

            shape = self._requested_tuple_shape(expr_node)
            returns_tuple = shape is not None
            tuple_size = shape.size if returns_tuple else 0
            tuple_element_types = shape.types if returns_tuple else ()
            if returns_tuple and isinstance(expr_node, FuncCall):
                if (id(expr_node) in self._tuple_shapes
                        and expr_node.callee.object.name == "ta"):
                    # A ``ta.*`` function is requested as the record it gives.
                    tuple_element_types = ()
                # TradingView returns a tuple of any mix of scalars. A
                # bool, a string and a color element keep a slot of their
                # own type; every numeric element, and one whose type
                # is not inferred (``src[k]`` of a parameter), keeps the
                # double storage of the numeric family.
                elif not (
                    tuple_size >= 2
                    and len(tuple_element_types) == tuple_size
                    and _REQUESTED_TYPES.issuperset(tuple_element_types)
                ):
                    inferred_types = ", ".join(
                        item.value for item in tuple_element_types
                    ) or "unknown"
                    self._error(
                        "request.security tuple-return helpers support two or more "
                        "int, float, bool, string or color elements; inferred "
                        f"{tuple_size} element(s) [{inferred_types}]",
                        expr_node.loc,
                        hint="For a single value leave the square brackets out. "
                             "For an object ask for its fields.",
                    )

            notes = node.annotations or {}
            own_lines = notes.get(OWN_LINES_ANNOTATION)
            mutable_globals, string_history_reads, lines_above = (
                self._security_replay_inventory(expr_node, own_lines))
            # A helper request registers the context resolved along this
            # call path (``security_contexts``).
            context = notes.get(CONTEXT_ANNOTATION)
            if context is not None:
                symbol_node, tf_node = context["symbol"], context["timeframe"]
                currency = context.get("currency", currency)
                gaps_node = context.get("gaps", gaps_node)
                lookahead_node = context.get("lookahead", lookahead_node)
            # Keep the helper that owns the request's indicator state.
            scope_name = self._symbols.current_scope.name
            containing_func = scope_name[5:] if scope_name.startswith("func_") else ""
            if returns_tuple and tuple_element_types:
                self._tuple_element_types_by_node[id(node)] = tuple_element_types
            if returns_tuple:
                # With the members' full types, read while the payload's names
                # are in scope: a kind alone loses the type of a list's items.
                self._tuple_shapes[id(node)] = shape
            # A string payload returns a string (TradingView's na string reads
            # empty) and a color a color; every other scalar keeps the
            # historical float result.
            result_type = (
                expr_type if not returns_tuple
                and expr_type in (PineType.STRING, PineType.COLOR)
                else PineType.FLOAT)
            self._security_calls.append(SecurityCallInfo(
                sec_id=sec_id,
                timeframe=tf_node,
                expression=expr_node,
                returns_tuple=returns_tuple,
                tuple_size=tuple_size,
                tuple_element_types=tuple_element_types,
                gaps=gaps_node,
                lookahead=lookahead_node,
                ta_range=security_ta_range,
                depends_on_mutable_globals=bool(mutable_globals),
                mutable_globals=mutable_globals,
                lines_above=lines_above,
                containing_func=containing_func,
                result_type=result_type,
                gives_bool=not returns_tuple and expr_type == PineType.BOOL,
                symbol=symbol_node,
                calc_bars_count=(context or {}).get("calc_bars_count", bars_count),
                dead=bool(notes.get(DEAD_ANNOTATION)),
                ignore_invalid=ignore,
                loc=node.loc,
                string_history_reads=string_history_reads,
                own_lines=own_lines,
                given=self._given_specs(expr_node, shape),
                **self._request_facts(node, symbol_node, currency),
            ))

            return result_type

        if func_name == "security_lower_tf":
            return self._handle_request_security_lower_tf(node)

        # Fallback for other request.*
        for arg in node.args:
            self._visit(arg)
        for val in node.kwargs.values():
            self._visit(val)
        return PineType.FLOAT

    def _handle_request_security_lower_tf(self, node: FuncCall) -> PineType:
        """Lower ``request.security_lower_tf(symbol, timeframe, expression, ...)``.

        TV signature differs from ``request.security``: there is no ``gaps``
        or ``lookahead`` keyword (lower-TF emulation pins both off), and
        the result is an ``array<T>`` with one element per synthesised
        sub-bar of the current chart bar instead of a scalar T.

        We piggy-back on the existing ``SecurityCallInfo`` plumbing — same
        ``sec_id`` allocation, same TA-binding-stack collection, same
        mutable-global discovery — but flip ``is_lower_tf_array=True`` so
        the codegen knows to emit a ``std::vector<T>`` accumulator that
        gets cleared on sub-bar 0 and pushed-to per sub-bar.

        A value alone and each element of a tuple keep their own type in the
        array that is accumulated."""
        param_names = request_parameters(node)
        unknown = set(node.kwargs) - set(param_names)
        if unknown:
            self._error(
                "request.security_lower_tf has unknown parameter(s): "
                + ", ".join(sorted(unknown))
                + ". Supported parameters: " + ", ".join(param_names),
                node.loc,
            )

        symbol_node, tf_node, expr_node, ignore, currency = request_arguments(node)[:5]
        self._require_request_expression(node, expr_node)

        for arg in node.args:
            if arg is not None and arg is not expr_node:
                self._visit(arg)
        for k, val in node.kwargs.items():
            if val is not None and val is not expr_node:
                self._visit(val)

        ta_start = len(self._ta_call_sites)
        expr_pine_type = self._kind_or_color(self._visit(expr_node), expr_node)
        self._refuse_requested_drawings(node, expr_node)
        ta_end = len(self._ta_call_sites)
        security_ta_range = (ta_start, ta_end) if ta_end > ta_start else None

        shape = self._requested_tuple_shape(expr_node)
        tuple_types = ()
        if shape is None:
            if expr_pine_type == PineType.VOID:
                # A call that gives nothing stays without a kind, and is refused below.
                told = self._requested_kind(
                    expr_pine_type, expr_node, self._type_spec_from_expr(expr_node))
                expr_pine_type = told if told != PineType.UNKNOWN else expr_pine_type
            [expr_pine_type] = self._listed_kinds(expr_node, (expr_pine_type,))
        else:
            # The values of an array in an object go into one list (``request_objects``).
            own = (expr_node.annotations or {}).get(OBJECT_PARTS_ANNOTATION, {})
            tuple_types = tuple(
                kind if (item := element_type(own.get(place))) is None
                else _HINT_TYPES.get(item, PineType.UNKNOWN)
                for place, kind in enumerate(self._listed_kinds(expr_node, shape.types)))

        # Cache the resolved element type on the call node so the
        # ``_type_spec_from_expr`` pass can map ``request.security_lower_tf``
        # to ``array<T>`` without re-visiting the expression (which would
        # double-allocate TA call sites for expressions like ``ta.ema``).
        cached_anns = getattr(node, "annotations", None) or {}
        cached_anns["lower_tf_element_pine_type"] = expr_pine_type
        ignore_timeframe = request_argument(node, "ignore_invalid_timeframe")
        if isinstance(ignore_timeframe, BoolLiteral) and not ignore_timeframe.value:
            ignore_timeframe = None
        if tuple_types:
            cached_anns["lower_tf_tuple_element_types"] = tuple_types
            self._tuple_shapes[id(node)] = TupleShape(
                len(tuple_types), (), tuple(map(self._lower_tf_list_spec, tuple_types)))
        elif ignore_timeframe is not None:
            cached_anns["lower_tf_can_be_na"] = True
        node.annotations = cached_anns

        element_types = tuple_types or (expr_pine_type,)
        unsupported = next(
            (item for item in element_types
             if item not in _REQUESTED_TYPES and item != PineType.UNKNOWN), None)
        if unsupported is not None:
            element_label = unsupported.value
            self._error(
                "request.security_lower_tf cannot collect values of the type '" + element_label
                + "'. It collects int, float, bool, string and color values.",
                node.loc,
            )

        sec_id = len(self._security_calls)

        notes = node.annotations or {}
        own_lines = notes.get(OWN_LINES_ANNOTATION)
        mutable_globals, string_history_reads, lines_above = (
            self._security_replay_inventory(expr_node, own_lines))
        context = notes.get(CONTEXT_ANNOTATION)
        if context is not None:
            symbol_node, tf_node = context["symbol"], context["timeframe"]
            currency = context.get("currency", currency)
        self._security_calls.append(SecurityCallInfo(
            sec_id=sec_id,
            timeframe=tf_node,
            expression=expr_node,
            returns_tuple=bool(tuple_types),
            tuple_size=len(tuple_types),
            tuple_element_types=tuple(tuple_types),
            gaps=None,
            lookahead=None,
            ta_range=security_ta_range,
            depends_on_mutable_globals=bool(mutable_globals),
            mutable_globals=mutable_globals,
            lines_above=lines_above,
            is_lower_tf_array=True,
            result_type=expr_pine_type,
            symbol=symbol_node,
            ignore_invalid=ignore,
            calc_bars_count=(context or {}).get(
                "calc_bars_count", request_argument(node, "calc_bars_count")),
            ignore_invalid_timeframe=ignore_timeframe,
            dead=bool(notes.get(DEAD_ANNOTATION)),
            loc=node.loc,
            string_history_reads=string_history_reads,
            own_lines=own_lines,
            given=self._given_specs(expr_node, shape),
            **self._request_facts(node, symbol_node, currency),
        ))

        # ``request.security_lower_tf`` returns an array; the value-level
        # PineType remains UNKNOWN here so callers fall through to
        # ``_type_spec_from_expr`` for the structured ``array<T>`` spec.
        return PineType.UNKNOWN

    def _supplied_strategy_args(self, func_name: str, node: FuncCall) -> dict[str, ASTNode]:
        params = sigs.STRATEGY_FUNCTIONS[func_name].param_names
        bound = self._bind_callable_args(node, params)
        return {name: arg for name, arg in zip(params, bound)
                if arg is not None and not self._value_bindings.is_omitted_argument(arg)}

    def _check_nonnegative_literal_argument(self, node: FuncCall) -> None:
        name = self._parameter_qualifiers.builtin_name(node)
        namespace, _, member = (name or "").rpartition(".")
        if namespace in ("strategy", "strategy.risk"):
            record = sigs.get_intrinsic(namespace, member)
        else:
            record = sigs.DISPLAY_FUNCTIONS.get(name) if self._is_source_form(node) else None
        if record is None:
            return
        parameters = record.primary.params
        arguments = self._bind_callable_args(node, [param.name for param in parameters])
        for parameter, argument in zip(parameters, arguments):
            match argument:
                case NumberLiteral() as number:
                    value = number.value
                case UnaryOp(op="-", operand=NumberLiteral() as number):
                    value = -number.value
                case _:
                    continue
            refusal = number_range_refusal(name, parameter, value)
            if refusal is not None:
                loc = argument.loc
                if loc is not None and number.loc is not None:
                    loc = replace(loc, end_col=number.loc.end_col)
                self._error(refusal[0], loc, hint=refusal[1])

    def _handle_strategy_call(self, func_name: str, node: FuncCall) -> PineType:
        """Handle strategy.* function calls."""
        for arg in node.args:
            self._visit(arg)
        for val in node.kwargs.values():
            self._visit(val)
        if func_name == "exit" and node.loc is not None:
            # A helper can be analyzed more than once for the same written call.
            loc = node.loc
            self._exit_calls[loc.file, loc.line, loc.col] = node
        if func_name == "exit":
            supplied = self._supplied_strategy_args(func_name, node)
            has_pair = "trail_offset" in supplied and (
                "trail_price" in supplied or "trail_points" in supplied
            )
            if not has_pair and sigs.STRATEGY_EXIT_FIXED_PARAMS.isdisjoint(supplied):
                trailing = sigs.STRATEGY_EXIT_TRAILING_PARAMS.intersection(supplied)
                if len(trailing) == 1:
                    name, = trailing
                    argument = supplied[name]
                    loc = (argument.annotations or {}).get("keyword_location") or argument.loc
                    message, _ = render_diagnostic("PF-E2094", {"name": name})
                else:
                    loc = node.callee.loc
                    message, _ = render_diagnostic("PF-E2100", {})
                self._error(message, loc)
        if func_name in ("convert_to_account", "convert_to_symbol", "default_entry_qty"):
            return PineType.FLOAT
        return PineType.VOID

    def _warn_mixed_exit_ids(self) -> None:
        """Report all calls for each literal ID used with both entry scopes."""
        if not self._exit_calls:
            return
        from ..codegen.constant_values import ConstantResolver

        signature = sigs.STRATEGY_FUNCTIONS["exit"]
        params = signature.param_names
        default_scope = signature.primary.params[params.index("from_entry")].default
        by_id: dict[str, list[tuple[SourceLocation, bool]]] = {}
        for call in self._exit_calls.values():
            exit_id, from_entry = self._bind_callable_args(call, params)[:2]
            if not isinstance(exit_id, StringLiteral):
                continue
            scope = default_scope
            if from_entry is not None:
                values = ConstantResolver.for_program(self, self._ast)
                scope = values.plain_string_default(values.immutable_source(from_entry))
            has_entry = scope != default_scope
            by_id.setdefault(exit_id.value, []).append((call.loc, has_entry))

        for exit_id, calls in by_id.items():
            if len({has_entry for _, has_entry in calls}) < 2:
                continue
            lines = [str(loc.line) for loc, _ in calls]
            message, _ = render_diagnostic("PF-W2015", {
                "id": exit_id, "lines": ", ".join(lines[:-1]) + " and " + lines[-1],
            })
            self._warn(message, calls[0][0])

    # ------------------------------------------------------------------
    # Input call handling
    # ------------------------------------------------------------------

    def _handle_input_call(self, node: FuncCall) -> PineType:
        """Handle input() calls without qualifier."""
        defval = plain_input_default(node)
        if defval is not None:
            self._visit(defval)
        static_type = plain_input_type(
            defval, is_bound=self._value_bindings.has_value_binding)
        if static_type is None and defval is not None:
            # A const string read has the same overload as a written literal.
            # Prove the value by lexical binding before the native input
            # preamble, which can run before declarations in the body.
            value = self._constant_resolver().plain_string_default(defval)
            if value is not None:
                node.annotations = {**(node.annotations or {}),
                                    PLAIN_INPUT_STRING_DEFAULT: value}
                static_type = PineType.STRING
        if static_type is not None and static_type != PineType.COLOR:
            return static_type
        if isinstance(defval, Identifier):
            self._validate_plain_input_source(defval, node)
            if node.args:
                sym = self._symbols.resolve(defval.name)
                return sym.pine_type if sym is not None else PineType.FLOAT

        for arg in node.args[1:]:
            self._visit(arg)
        for val in node.kwargs.values():
            self._visit(val)

        return static_type or PineType.FLOAT

    def _merge_input_params(self, member: str | None, node: FuncCall) -> dict[str, Any]:
        """Positional + kwargs merged like codegen (for input.* validation)."""
        param_names = input_param_names(node, member)
        if not param_names:
            return {}
        merged: list[Any] = list(node.args)
        for i, pname in enumerate(param_names):
            if pname in node.kwargs:
                while len(merged) <= i:
                    merged.append(None)
                if i >= len(merged) or merged[i] is None:
                    merged[i] = node.kwargs[pname]
        out: dict[str, Any] = {}
        for i, pname in enumerate(param_names):
            if i < len(merged) and merged[i] is not None:
                out[pname] = merged[i]
        for k, v in node.kwargs.items():
            if k not in out:
                out[k] = v
        return out

    def _input_enum_type_name(self, node: FuncCall) -> str | None:
        """If this is input.enum(...) with Enum.member defval, return the enum type name."""
        callee = node.callee
        if not isinstance(callee, MemberAccess):
            return None
        if not isinstance(callee.object, Identifier) or callee.object.name != "input":
            return None
        if callee.member != "enum":
            return None
        merged = self._merge_input_params("enum", node)
        dv = merged.get("defval")
        if dv is None and node.args:
            dv = node.args[0]
        if isinstance(dv, MemberAccess) and isinstance(dv.object, Identifier):
            return dv.object.name
        return None

    def _validate_plain_input_source(self, defval: ASTNode, node: FuncCall) -> None:
        """Warn when plain input() uses a series defval unlike TV built-ins."""
        if isinstance(defval, Identifier):
            self._warn_if_unknown_source_id(defval.name, defval, node)

    def _validate_input_member_tv(self, member: str, node: FuncCall) -> None:
        """TradingView-style const checks for input.* (warnings only)."""
        merged = self._merge_input_params(member, node)
        defval = merged.get("defval")
        if defval is None and node.args:
            defval = node.args[0]

        if member == "source" and defval is not None:
            if isinstance(defval, Identifier):
                self._warn_if_unknown_source_id(defval.name, defval, node)
            else:
                self._warn(
                    "input.source defval is not a native chart series (open, high, low, close, …); "
                    "complex indicators or expressions are not supported in PineForge.",
                    self._input_diag_loc(node, defval),
                )
            return

        if member == "timeframe" and isinstance(defval, StringLiteral):
            if not tv_in.is_valid_timeframe_string(defval.value):
                self._warn(
                    f"input.timeframe defval {defval.value!r} is not a typical Pine timeframe string.",
                    self._input_diag_loc(node, defval),
                )
            return

        if member == "session" and isinstance(defval, StringLiteral):
            if not tv_in.is_plausible_session_string(defval.value):
                self._warn(
                    f"input.session defval {defval.value!r} may be invalid (expected e.g. "
                    "'24x7', '0930-1600', or weekday flags).",
                    self._input_diag_loc(node, defval),
                )
            return

        if member == "string":
            opts = merged.get("options")
            if isinstance(opts, TupleLiteral):
                literals: list[str] = []
                non_const = False
                for el in opts.elements:
                    if isinstance(el, StringLiteral):
                        literals.append(el.value)
                    else:
                        non_const = True
                        break
                if not non_const and literals and isinstance(defval, StringLiteral):
                    if defval.value not in literals:
                        self._warn(
                            "input.string defval is not among the options list values.",
                            self._input_diag_loc(node, defval),
                        )
            return

        if member == "enum" and defval is not None:
            if isinstance(defval, MemberAccess) and isinstance(defval.object, Identifier):
                ename = defval.object.name
                emem = defval.member
                members = self._enum_defs.get(ename)
                if members is None:
                    self._error(
                        f"Enum '{ename}' must be declared above this input.enum() call "
                        "(or the name is misspelled).",
                        self._input_diag_loc(node, defval),
                    )
                if emem not in members:
                    self._warn(
                        f"input.enum defval {ename}.{emem} is not a member of enum {ename}.",
                        self._input_diag_loc(node, defval),
                    )

    def _handle_input_member_call(self, member: str, node: FuncCall) -> PineType:
        """Handle input.int(), input.float(), etc."""
        if member == "bool" and self._is_source_form(node):
            default = node.args[0] if node.args else node.kwargs.get("defval")
            if isinstance(default, NaLiteral):
                self._bool_na_error(default.loc)
        for arg in node.args:
            self._visit(arg)
        for val in node.kwargs.values():
            self._visit(val)

        # A dropdown's values are a list: one value alone is none.
        options = self._merge_input_params(member, node).get("options")
        if (options is not None and not isinstance(options, TupleLiteral)
                and self._is_source_form(node)):
            given = self._operator_operand_type(options)
            if given is not None and given.kind == "primitive" and given.name != "na":
                element = member if member in ("int", "float", "enum") else "string"
                message, _ = render_diagnostic("PF-E2095", {
                    "function_name": f"input.{member}",
                    "argument_type": public_type_name(given) or given.name,
                    "parameter_type": f"array<{element}>",
                    "name": "options",
                })
                self._error(message, expr_start(options).loc or node.loc)

        self._validate_input_member_tv(member, node)

        type_map = {
            "int": PineType.INT,
            "float": PineType.FLOAT,
            "bool": PineType.BOOL,
            "string": PineType.STRING,
            "source": PineType.FLOAT,
            "color": PineType.COLOR,
            "enum": PineType.INT,
            "session": PineType.STRING,
            "timeframe": PineType.STRING,
            "time": PineType.INT,
            "symbol": PineType.STRING,
            "price": PineType.FLOAT,
            "text_area": PineType.STRING,
        }
        return type_map.get(member, PineType.FLOAT)

    def _check_input_call(self, node: FuncCall) -> tuple[PineType, bool, Any] | None:
        """Check if a FuncCall is an input call and extract default value.
        Returns (type, is_const, const_value) or None.
        """
        callee = node.callee

        if isinstance(callee, Identifier) and callee.name == "input":
            # input(defval, ...)
            defval = self._extract_defval(node)
            ptype = self._handle_input_call(node)
            return (ptype, True, defval)

        if isinstance(callee, MemberAccess):
            if isinstance(callee.object, Identifier) and callee.object.name == "input":
                member = callee.member
                defval = self._extract_defval(node)
                ptype = self._handle_input_member_call(member, node)
                return (ptype, True, defval)

        return None

    def _extract_defval(self, node: FuncCall) -> Any:
        """Extract the default value from an input call."""
        # First positional arg is typically defval
        if node.args:
            first = node.args[0]
            return self._extract_literal_value(first)
        if "defval" in node.kwargs:
            return self._extract_literal_value(node.kwargs["defval"])
        return None

    # ------------------------------------------------------------------
    # matrix method dispatch
    # ------------------------------------------------------------------

    def _handle_matrix_method(self, member: str, recv_spec) -> PineType:
        """Map a matrix.<member>(receiver, ...) call to its PineType.

        ``recv_spec`` is the receiver's :class:`TypeSpec` (kind ``"matrix"``).
        ``_type_spec_from_expr`` (in ``analyzer/types.py``) already returns
        the correct structured ``TypeSpec`` for matrix-method calls so codegen
        downstream is unaffected; this helper exists so the smaller
        :class:`PineType` enum surface used by ``_visit_FuncCall`` and
        ``_visit_VarDecl`` no longer collapses element types to ``VOID``.

        Phase D Task 2: previously the general MemberAccess arm in
        :meth:`_visit_FuncCall` returned ``PineType.VOID`` for matrix-method
        calls, so ``v = m.get(0, 0)`` typed ``v`` as ``VOID`` even on
        ``matrix<int>``.
        """
        from ..symbols import TypeSpec

        if recv_spec is None or recv_spec.kind != "matrix":
            return PineType.VOID

        elem: TypeSpec | None = recv_spec.element

        # Element-typed return paths
        if member == "get":
            return self._element_pine_type(elem)
        if member in ("row", "col"):
            # Element type is preserved via TypeSpec.array(elem); the legacy
            # PineType slot can't represent array<T>, so fall back to a
            # reasonable scalar PineType (UNKNOWN is a poor fit because
            # downstream defaults to FLOAT for UNKNOWN).
            return PineType.VOID

        # Scalar-return methods of a matrix of numbers, whole or not: a double
        # holds each of them. Codegen rejects them on other element types.
        if member in ("det", "trace", "rank", "sum", "avg", "min", "max", "mode", "median"):
            return PineType.FLOAT
        if member == "elements_count":
            return PineType.INT
        if member in (
            "is_square", "is_identity", "is_diagonal", "is_antidiagonal",
            "is_symmetric", "is_antisymmetric", "is_triangular",
            "is_stochastic", "is_binary", "is_zero",
        ):
            return PineType.BOOL
        if member in ("rows", "columns"):
            return PineType.INT

        # Mutators / matrix-returning methods don't carry a usable scalar
        # PineType; type_spec on the LHS Symbol is what codegen reads for
        # those cases.
        return PineType.VOID

    @staticmethod
    def _element_pine_type(elem) -> PineType:
        """Pine type of a collection element or a map key.

        Mirrors :meth:`TypeHelper._pine_type_to_spec` (inverse direction).
        Returns ``PineType.VOID`` when the element has no clean PineType
        slot (UDT / nested collection) -- callers should consult ``type_spec``
        / ``udt_type_name`` on the resulting Symbol instead.
        """
        if elem is None:
            return PineType.VOID
        if elem.kind == "primitive":
            mapping = {
                "int": PineType.INT,
                "int64": PineType.INT,
                "float": PineType.FLOAT,
                "bool": PineType.BOOL,
                "string": PineType.STRING,
                "color": PineType.COLOR,
            }
            return mapping.get(elem.name or "", PineType.VOID)
        # UDT, array, map, matrix: PineType enum can't represent these.
        # _visit_VarDecl's type_spec / udt_type_name path covers the gap.
        return PineType.VOID

    # ------------------------------------------------------------------
    # fixnan handling
    # ------------------------------------------------------------------

    def _handle_fixnan_call(self, node: FuncCall) -> PineType:
        """Handle fixnan() calls."""
        arg_type = PineType.FLOAT
        for arg in node.args:
            arg_type = self._visit(arg)
        self._check_na_source_not_string(node)

        self._fixnan_counter += 1
        owner = self._enclosing_func_names[-1] if self._enclosing_func_names else None
        site = FixnanCallSite(
            member_name=f"_prev_fixnan_{self._fixnan_counter}",
            pine_type=arg_type,
            node=node,
            owner_func=owner,
        )
        idx = len(self._fixnan_sites)
        self._fixnan_sites.append(site)
        self._fixnan_member_names.add(site.member_name)
        if owner is not None:
            self._func_fixnan_indices.setdefault(owner, []).append(idx)

        return arg_type

    # ------------------------------------------------------------------
    # User-defined function calls
    # ------------------------------------------------------------------

    def _local_length_defs(self) -> dict[tuple[int, str], ASTNode]:
        """What each local of a function or a block stands for in a length, by
        declaration: its value as one expression (``_length_expression``),
        however the script writes it. A ``var``, a name that is written again
        and one declared ``series`` stand for themselves. The constructor
        planner decides whether the expanded leaves are fixed."""
        defs = self.__dict__.get("_ta_local_length_defs")
        if defs is not None:
            return defs
        defs = self.__dict__["_ta_local_length_defs"] = {}
        top_level = {id(stmt) for stmt in self._ast.body}
        for stmt, _ in iter_ast_nodes(self._ast):
            if id(stmt) in top_level:
                continue
            if isinstance(stmt, VarDecl) and not (
                    stmt.is_var or stmt.is_varip or _is_series_declaration(stmt)):
                names = [(None, stmt.name)]
            elif isinstance(stmt, TupleAssign):
                names = enumerate(stmt.names)
            else:
                continue
            for slot, name in names:
                if (id(stmt), name) not in self._value_bindings.written_declarations:
                    value = self._length_expression(stmt.value, slot)
                    if value is not None:
                        defs[id(stmt), name] = value
        return defs

    def _length_expression(self, node, slot=None) -> ASTNode | None:
        """``node``, the value of a declaration, as one expression that a
        length can be worked out from, else None: a loop makes it, or a part
        is an earlier bar's, an indicator's or a collection's. An ``if`` and
        a ``switch`` are the conditional expression of their last lines.
        ``slot`` is the place of the name in the tuple that ``node`` gives."""
        if isinstance(node, (IfStmt, SwitchStmt)):
            if isinstance(node, IfStmt):
                arms, other = [(node.condition, node.body)], node.else_body
            else:
                arms, other = [
                    (case if node.expr is None
                     else BinOp(loc=case.loc, left=node.expr, op="==", right=case), body)
                    for case, body in node.cases], node.default_body
                # Each arm is one level of the expression.
                if len(arms) > MAX_NESTING_DEPTH // 2:
                    return None

            def last_line(body):
                if not body:
                    return NaLiteral(loc=node.loc)
                line = body[-1]
                return self._length_expression(
                    line.expr if isinstance(line, ExprStmt) else line, slot)

            value = last_line(other)
            for condition, body in reversed(arms):
                condition, chosen = self._length_expression(condition), last_line(body)
                if condition is None or chosen is None or value is None:
                    return None
                value = Ternary(
                    loc=node.loc, condition=condition, true_val=chosen, false_val=value)
            return value
        if slot is not None:
            if not isinstance(node, TupleLiteral) or slot >= len(node.elements):
                return None
            node = node.elements[slot]
        for part, _ in iter_ast_nodes(node):
            if isinstance(part, FuncCall):
                # Such a call is as fixed as its arguments, and a script
                # function as its body: the planner asks that.
                if not (_is_pure_call(part.callee)
                        or isinstance(part.callee, Identifier)
                        and part.callee.name in self._value_bindings.callable_declarations):
                    return None
            elif not isinstance(part, _LENGTH_PARTS):
                return None
        return node

    def _bind_block_locals(self, site: TACallSite) -> None:
        """Let a local that no call of a function has bound, one of a block at
        the top level, stand for its value in the constructor arguments of
        ``site``."""
        nodes = getattr(site, "_bound_ctor_nodes", site.ctor_nodes)
        bound = [self._bind_ctor_expr(node, self._local_length_defs(), expand=True)
                 for node in nodes]
        if any(new is not old for new, old in zip(bound, nodes)):
            site._bound_ctor_nodes = bound
            site.ctor_args = [self._expr_to_str(node) for node in bound]

    def _bind_ctor_expr(self, expr, bindings, *, expand=False, depth=0):
        """Substitute bound leaves simultaneously. An actual stays in its
        caller's scope until the next call edge is processed. Retain untouched
        nodes (including input calls with declaration-derived titles)."""
        if not bindings:
            return expr
        if depth > MAX_NESTING_DEPTH:
            raise limit_error(f"AST nesting depth exceeds {MAX_NESTING_DEPTH} nodes.",
                              expr.loc, Phase.ANALYZER)
        if self._budget is not None:
            self._budget.check(expr.loc, Phase.ANALYZER)

        def bind(node):
            return self._bind_ctor_expr(node, bindings, expand=expand, depth=depth + 1)

        if isinstance(expr, Identifier):
            actual = bindings.get(self._value_bindings.ctor_binding(expr))
            if actual is None:
                return expr
            if self._budget is not None:
                # The value stands in the tree once for each read of its name.
                self._budget.expand(self._budget.size(actual), expr.loc, Phase.ANALYZER)
            # Only chase declarations when expanding local initializers.
            # Actual parameters have already crossed into the caller's scope.
            return bind(actual) if expand else actual

        if isinstance(expr, BinOp):
            parts = dict(left=bind(expr.left), right=bind(expr.right))
        elif isinstance(expr, UnaryOp):
            parts = dict(operand=bind(expr.operand))
        elif isinstance(expr, Ternary):
            parts = {k: bind(getattr(expr, k)) for k in ("condition", "true_val", "false_val")}
        elif isinstance(expr, MemberAccess):
            parts = dict(object=bind(expr.object))
        elif isinstance(expr, Subscript):
            parts = dict(object=bind(expr.object), index=bind(expr.index))
        elif isinstance(expr, TupleLiteral):
            items = [bind(item) for item in expr.elements]
            return (expr if all(a is b for a, b in zip(items, expr.elements))
                    else replace(expr, elements=items))
        elif isinstance(expr, FuncCall):
            args = [bind(a) for a in expr.args]
            kwargs = {k: bind(v) for k, v in expr.kwargs.items()}
            callee = bind(expr.callee) if isinstance(expr.callee, MemberAccess) else expr.callee
            if (callee is expr.callee and all(a is b for a, b in zip(args, expr.args))
                    and all(v is expr.kwargs[k] for k, v in kwargs.items())):
                return expr
            # The private expression is rendered, never visited as the authored
            # call. Its old argument-order metadata points to pre-substitution
            # nodes and must not be traversed as another copy of its arguments.
            notes = {k: v for k, v in (expr.annotations or {}).items() if k != "call_arg_order"}
            return replace(expr, callee=callee, args=args, kwargs=kwargs, annotations=notes)
        else:
            return expr
        if all(part is getattr(expr, key) for key, part in parts.items()):
            return expr
        return replace(expr, **parts)

    def _materialize_user_func_call_site_state(
            self, func_name: str, cs_idx: int, node: FuncCall,
            *, reuse_existing_owner: str | None = None,
            reuse_existing_targets: dict[int, int] | None = None,
            ta_site_indices: list[int] | None = None,
            materialize_fixnan: bool = True) -> dict[int, int]:
        """Materialize TA/fixnan state for one UDF call-site variant.

        Ordinary call sites are handled while walking the AST.  A second class
        is discovered only after that walk: a stateful helper reached through a
        multi-call-site parent needs the parent's additional call-path indices
        even though the helper has only one textual call.  The late propagation
        pass in ``Analyzer._propagate_call_site_counts`` calls this same helper
        for those inherited variants so the exported count never references a
        TA/fixnan clone that was not actually declared.

        ``reuse_existing_owner`` is used only by late propagation.  A
        range-widened parent may already have materialized the default
        ``{member}_cs{idx}`` clone for the borrowed callee site; when that clone
        belongs to the parent currently being propagated, it is the desired
        call-path state and must be reused rather than duplicated under a
        disambiguated-but-unused name. ``reuse_existing_targets`` maps each
        source TA identity to the immediate parent's already-resolved target;
        this extends the proof through another borrowed layer even when clone
        name collisions forced a disambiguating suffix.
        """
        func_def = self._func_defs.get(func_name)
        method_info = None
        if func_def is None:
            method_info = next(
                (
                    info
                    for info in self._func_infos
                    if info.name == func_name
                    and getattr(info, "is_udt_method", False)
                ),
                None,
            )
            if method_info is not None:
                func_def = method_info.node
        if func_def is None:
            self._error(
                f"Cannot materialize callable state for unknown function '{func_name}'.",
                node.loc,
            )
            return {}

        selected_ta_indices: dict[int, int] = {}

        param_args = {}
        owner_id = self._value_bindings.callable_declarations.get(func_name)

        if (
            method_info is not None
            and isinstance(node.callee, MemberAccess)
            and func_name in self._method_signatures
        ):
            binding = self._bind_typed_method_call(func_name, node)
            positional_args = [node.callee.object, *binding.args_by_param]
        else:
            positional_args = list(node.args)
            if (
                method_info is not None
                and isinstance(node.callee, MemberAccess)
            ):
                positional_args.insert(0, node.callee.object)
        param_defaults = list(
            (func_def.annotations or {}).get("param_defaults", ())
        )
        for p_idx, param_name in enumerate(func_def.params):
            if p_idx < len(positional_args):
                param_args[(owner_id, param_name)] = positional_args[p_idx]
            elif param_name in node.kwargs:
                param_args[(owner_id, param_name)] = node.kwargs[param_name]
            elif (method_info is None
                    and p_idx < len(param_defaults)
                    and param_defaults[p_idx] is not None):
                # An omitted parameter reads its declared default.
                param_args[(owner_id, param_name)] = param_defaults[p_idx]

        if func_name in self._func_ta_ranges:
            start, end = self._func_ta_ranges[func_name]
            site_indices = (
                list(ta_site_indices)
                if ta_site_indices is not None
                else list(self._func_ta_indices.get(func_name, ()))
            )
            if ta_site_indices is None and not site_indices:
                site_indices = list(range(start, end))
            func_ctor_templates = self._func_ta_ctor_args.setdefault(
                func_name, {}
            )

            # A template is the tree in this owner's scope, including the
            # actuals of an inner call when this owner borrows its TA site.
            # Keep the string view for the existing ownership fixed point.
            templates = self.__dict__.setdefault("_ta_ctor_templates", {})
            local_defs = self._local_length_defs()

            def bind_site(i, site):
                if self._budget is not None:
                    self._budget.check(node.loc, Phase.ANALYZER)
                template = templates.get((func_name, i))
                if template is None:
                    template = getattr(site, "_bound_ctor_nodes", site.ctor_nodes)
                template = [self._bind_ctor_expr(arg, local_defs, expand=True) for arg in template]
                templates[func_name, i] = template
                func_ctor_templates[i] = [self._expr_to_str(arg) for arg in template]
                return [self._bind_ctor_expr(arg, param_args) for arg in template]

            def register_bound(target, args):
                site = self._ta_call_sites[target]
                site._bound_ctor_nodes = args
                site.ctor_args = [self._expr_to_str(arg) for arg in args]
                caller = self._value_bindings.call_owners.get(id(node))
                if caller is not None:
                    templates[caller, target] = args
                    self._func_ta_ctor_args.setdefault(caller, {})[target] = list(site.ctor_args)

            if cs_idx == 0:
                for i in site_indices:
                    site = self._ta_call_sites[i]
                    register_bound(i, bind_site(i, site))
                    selected_ta_indices[i] = i
            else:
                clone_name_map: dict[str, str] = {}
                count_state_copies(
                    self, func_name, func_def, self._ta_call_sites, site_indices, cs_idx,
                    reuse_existing_owner, reuse_existing_targets,
                    self._func_ta_call_targets.get((id(node), cs_idx)))
                for i in site_indices:
                    orig = self._ta_call_sites[i]
                    args = bind_site(i, orig)
                    reuse_target = (
                        reuse_existing_targets.get(i)
                        if reuse_existing_targets is not None
                        else None
                    )
                    if reuse_target is not None:
                        # The parent's active clone already resolved this
                        # exact source identity through the next outer call
                        # boundary. Reuse it directly; do not overwrite its
                        # concrete constructor with this edge's still-local
                        # parameter spelling.
                        selected_ta_indices[i] = reuse_target
                        target_name = self._ta_call_sites[
                            reuse_target
                        ].member_name
                        default_name = f"{orig.member_name}_cs{cs_idx}"
                        if target_name != default_name:
                            clone_name_map[orig.member_name] = target_name
                        continue
                    existing_target = self._func_ta_call_targets.get(
                        (id(node), cs_idx), {}
                    ).get(i)
                    if existing_target is not None:
                        register_bound(existing_target, args)
                        selected_ta_indices[i] = existing_target
                        continue
                    clone_name = f"{orig.member_name}_cs{cs_idx}"
                    existing = clone_owned_by(
                        self, self._ta_call_sites, clone_name, reuse_existing_owner)
                    if existing is not None:
                        # The active parent's widened range already made the
                        # exact member this inherited callee variant needs.
                        selected_ta_indices[i] = existing
                        continue
                    if clone_name in self._ta_member_names:
                        base = clone_name
                        suffix = 2
                        while clone_name in self._ta_member_names:
                            clone_name = f"{base}_u{suffix}"
                            suffix += 1
                        clone_name_map[orig.member_name] = clone_name
                    cloned = TACallSite(
                        member_name=clone_name,
                        class_name=orig.class_name,
                        ctor_args=[],
                        compute_args=orig.compute_args[:],
                        returns_tuple=orig.returns_tuple,
                        node=orig.node,
                        is_static=orig.is_static,
                        owner_func=func_name,
                        ctor_nodes=orig.ctor_nodes[:],
                    )
                    selected_ta_indices[i] = len(self._ta_call_sites)
                    self._ta_call_sites.append(cloned)
                    register_bound(len(self._ta_call_sites) - 1, args)
                    self._ta_member_names.add(clone_name)
                if clone_name_map:
                    self._func_cs_ta_clone_names[(func_name, cs_idx)] = clone_name_map

            # Keep state ownership even when the constructor has no arguments.
            if self._nested_ta_touched is not None:
                self._nested_ta_touched.update(selected_ta_indices.values())

            call_targets = self._func_ta_call_targets.setdefault(
                (id(node), cs_idx), {}
            )
            call_targets.update(selected_ta_indices)
            call_templates = self._func_ta_call_templates.setdefault(id(node), {})
            for index in site_indices:
                template = func_ctor_templates.get(index)
                if template is not None:
                    call_templates[index] = tuple(template)

        # fixnan is stateful for the same reason as a rolling TA reducer: each
        # emitted function variant needs its own previous-value member.
        fn_indices = self._func_fixnan_indices.get(func_name, [])
        if materialize_fixnan and cs_idx > 0 and fn_indices:
            clone_map: dict[str, str] = {}
            count_state_copies(self, func_name, func_def, self._fixnan_sites, fn_indices, cs_idx,
                               reuse_existing_owner)
            for fi in fn_indices:
                orig = self._fixnan_sites[fi]
                clone_name = f"{orig.member_name}_cs{cs_idx}"
                if clone_owned_by(self, self._fixnan_sites, clone_name,
                                  reuse_existing_owner) is not None:
                    continue
                if clone_name in self._fixnan_member_names:
                    base = clone_name
                    suffix = 2
                    while clone_name in self._fixnan_member_names:
                        clone_name = f"{base}_u{suffix}"
                        suffix += 1
                    clone_map[orig.member_name] = clone_name
                cloned = FixnanCallSite(
                    member_name=clone_name,
                    pine_type=orig.pine_type,
                    node=orig.node,
                    owner_func=func_name,
                )
                self._fixnan_sites.append(cloned)
                self._fixnan_member_names.add(clone_name)
            if clone_map:
                self._func_cs_fixnan_clone_names[(func_name, cs_idx)] = clone_map

        return selected_ta_indices

    def _handed_family(self, spec, visited: PineType) -> PineType:
        """The scalar family of a value that a call hands over. An object, a
        drawing or a collection has none, whatever its expression was visited
        as (the variable of a loop, ``line.all``)."""
        if (visited in self._ARGUMENT_FAMILIES and spec is not None
                and spec.kind in ("udt", "array", "map", "matrix")):
            return PineType.VOID
        return visited

    def _numbers_beside_another_kind(self, info, arguments, kinds):
        """``kinds``, the families of a call's arguments, with a float for each
        ``c ? na : time`` where another call of the function ``info`` hands over
        a bool, a text, a color, an object or a list. The visit takes such a
        whole number for na. That is no family of its own, and the number would
        get the type that the function has from the other call."""
        if info is None or PineType.NA not in kinds:
            return kinds
        declared = self._func_param_type_specs.get(info.name, ())
        learned = info.param_type_specs

        def has_another_kind(index: int) -> bool:
            if index < len(declared) and declared[index] is not None:
                return False
            spec = learned[index] if index < len(learned) else None
            return ((info.name, index) in self._other_than_numbers
                    or spec is not None and not is_number_type(spec)
                    or index < len(info.param_types) and info.param_types[index] in _NO_NUMBERS)

        return [
            PineType.FLOAT if kind == PineType.NA and has_another_kind(index)
            and not self._selection_node_is_na(argument) else kind
            for index, (argument, kind) in enumerate(zip(arguments, kinds))
        ]

    def _argument_types(self, arguments, specs, kinds) -> tuple[TypeSpec | None, ...]:
        """The types of a call's arguments, also of those that are worked out
        and have no TypeSpec. In a function, one that rests on a parameter
        without a type has none yet, whatever it was visited as."""
        return tuple(
            spec if spec is not None or argument is None
            else self._operator_operand_type(argument) if self._enclosing_func_names
            else self._pine_type_to_spec(kind) if kind in self._ARGUMENT_FAMILIES
            else None
            for argument, spec, kind in zip(arguments, specs, kinds))

    def _type_behind_a_text(self, name: str, given: tuple, known: PineType) -> PineType | None:
        """The number, the bool or the color that a function gives for arguments
        of the types ``given``, although it is known to give a text: that can be
        the text of another call. ``known`` is what the body alone showed for
        this one, or that text. None where this call gives a text as well."""
        own = self._primitive_pine_type_from_spec(self._own_answer(name, given))
        if own == PineType.UNKNOWN and self._func_return_types.get(name) == PineType.STRING:
            own = known
        return own if own in self._ARGUMENT_FAMILIES - {PineType.STRING} else None

    def _bind_function_call(self, func_def: FuncDef, node: FuncCall) -> list[ASTNode]:
        """The arguments of a call of the script's own function in the order of
        the parameters, an omitted one as its declared default. A call that does
        not fit them is refused, as that of a typed method is."""
        notes = func_def.annotations or {}
        signature = signature_from_callable(
            self._written_func_names.get(func_def.name, func_def.name),
            func_def.params, notes.get("param_defaults", ()),
            written_names=notes.get(WRITTEN_PARAMETERS, ()))
        try:
            return list(bind_method_call(signature, node).args_by_param)
        except MethodBindError as exc:
            self._error(str(exc), node.callee.loc or node.loc)
            raise AssertionError("unreachable") from exc

    def _handle_user_func_call(self, func_name: str, node: FuncCall) -> PineType:
        """Handle calls to user-defined functions."""
        func_def = self._func_defs[func_name]
        node.annotations = {**(node.annotations or {}), "bound_user_function": True}
        makes_lists = func_name in self._list_makers
        if makes_lists and self._enclosing_func_names:
            self._list_makers.add(self._enclosing_func_names[-1])

        # Visit every supplied argument in Pine source order, then bind both
        # positional and keyword forms into declaration order.  The old
        # positional-only path skipped kwargs entirely, hiding nested calls and
        # leaving deferred map-history validation without a concrete TypeSpec.
        visited_types: dict[int, PineType] = {}
        for arg in node.args:
            visited_types[id(arg)] = self._visit(arg)
        for arg in node.kwargs.values():
            visited_types[id(arg)] = self._visit(arg)
        bound_args = self._bind_function_call(func_def, node)
        for arg in bound_args:
            if id(arg) not in visited_types:
                visited_types[id(arg)] = self._visit(arg)

        self._check_bool_na_parameters(func_def, bound_args)
        self._check_untyped_na_arguments(func_def, bound_args, node)
        self._check_typed_parameter_mismatches(
            func_def, bound_args, func_name,
        )
        param_types = [
            visited_types.get(id(arg), PineType.UNKNOWN)
            if arg is not None
            else PineType.UNKNOWN
            for arg in bound_args
        ]
        declared_specs = list(
            self._func_param_type_specs.get(func_name, ())
        )
        from ..symbols import TypeSpec
        arg_specs = [
            None if arg is None
            else TypeSpec.primitive("color") if self._is_color_constructor(arg)
            else self._type_spec_from_expr(arg)
            for arg in bound_args
        ]
        bindings = self._value_bindings.declaration_bindings
        for index, (arg, param_type) in enumerate(zip(bound_args, param_types)):
            if (arg is None
                    or (index < len(declared_specs) and declared_specs[index] is not None)
                    or param_type not in (PineType.INT, PineType.VOID, PineType.UNKNOWN)):
                continue
            # A quotient can have an int check type but a fractional value.
            # A collection calculation can also supply a float even when
            # the visitor left its result unknown. Carry the value to both
            # the written call's primitive profile and its emitted TypeSpec.
            proves_float = (has_fractional_int_value if param_type == PineType.INT
                            else has_float_argument_value)
            if (arg_specs[index] == TypeSpec.primitive("float")
                    or proves_float(arg, self._loop_type_sources, bindings)):
                param_types[index] = PineType.FLOAT
                arg_specs[index] = TypeSpec.primitive("float")
            elif arg_specs[index] == TypeSpec.primitive("int"):
                param_types[index] = PineType.INT
        param_types = self._numbers_beside_another_kind(
            next((fi for fi in self._func_infos if fi.name == func_name), None),
            bound_args,
            [
                self._handed_family(spec, family)
                for spec, family in zip(arg_specs, param_types)
            ],
        )
        self._other_than_numbers.update(
            (func_name, index) for index, (spec, kind) in enumerate(zip(arg_specs, param_types))
            if kind in _NO_NUMBERS or spec is not None and not is_number_type(spec))
        effective_param_types = [
            (
                self._primitive_pine_type_from_spec(declared_specs[index])
                if index < len(declared_specs)
                and self._primitive_pine_type_from_spec(
                    declared_specs[index]
                ) != PineType.UNKNOWN
                else param_type
            )
            for index, param_type in enumerate(param_types)
        ]
        self._callable_bound_param_types_by_node[id(node)] = list(
            effective_param_types
        )

        # Per-param TypeSpec: declared hints are authoritative; for untyped
        # params, infer from this call site's argument.  Validate deferred
        # history receivers before series propagation/cloning can reinterpret
        # a map handle (or map-bearing UDT) as ``Series<double>``.
        param_specs = list(
            getattr(self, "_func_param_type_specs", {}).get(func_name)
            or self._param_type_specs_from_def(func_def)
        )
        for i in range(len(param_specs)):
            if param_specs[i] is None and i < len(arg_specs):
                param_specs[i] = arg_specs[i]
        if makes_lists or func_name in self._deferred_param_call_edges:
            # A text that is put together in the call goes on to the next
            # function as a written one does, and so does every value that
            # goes into a list.
            for i, own in enumerate(self._argument_types(
                    bound_args, param_specs, effective_param_types)):
                if makes_lists or own == TypeSpec.primitive("string"):
                    param_specs[i] = own
        self._callable_bound_param_specs_by_node[id(node)] = tuple(param_specs)
        self._record_deferred_param_call_edge(
            node,
            func_name,
            list(func_def.params),
            bound_args,
        )
        self._validate_deferred_param_history_refs(
            func_name,
            {
                name: spec
                for name, spec in zip(func_def.params, param_specs)
            },
        )
        existing = [fi for fi in self._func_infos if fi.name == func_name]
        another_kind = bool(existing) and self._hands_over_another_kind(
            existing[0], param_specs)

        # Determine return type: re-analyze the function body with known param types
        # For now, use the cached return type from initial analysis
        return_type = self._func_return_types.get(func_name, PineType.FLOAT)
        terminal = self._direct_terminal_return_expr(func_def)
        if isinstance(terminal, FuncCall) and isinstance(terminal.callee, MemberAccess):
            result_spec = self._callsite_terminal_return_spec(
                func_def,
                {
                    name: spec
                    for name, spec in zip(func_def.params, param_specs)
                },
            )
            result_type = self._primitive_pine_type_from_spec(result_spec)
            if result_type != PineType.UNKNOWN:
                # Infer the registered result with the callee's parameter
                # specs, then preserve it before primitive return inference.
                if not another_kind:
                    self._func_return_type_specs[func_name] = result_spec
                    self._keep_answer(func_name, result_type)
                return_type = result_type

        # History and other primitive operations preserve an untyped
        # parameter's family independently at each written call.  Do this
        # before the legacy FuncInfo merge so the first call cannot dictate
        # every later call's return type.
        self._check_callsite_operator_types(func_def, bound_args)
        return_type = self._callsite_callable_return_type(
            func_def, effective_param_types, return_type
        )
        text, gives_a_text = TypeSpec.primitive("string"), False
        if PineType.STRING in effective_param_types:
            # A text that is put together in the call has no type above. The
            # function's own lines say whether it gives one back for it, by
            # itself or in a tuple (``_called_tuple_shape``). The definition
            # can have a number for the name that it ends in.
            handed = self._argument_types_by_node[id(node)] = self._argument_types(
                bound_args, param_specs, effective_param_types)
            gives_a_text = (return_type != PineType.STRING
                            and self._own_answer(func_name, handed) == text)
            if gives_a_text:
                return_type = PineType.STRING

        # If this function has series params, ensure bar-field arguments
        # passed at the call site are registered as series_bar_fields so that
        # the codegen can create Series<double> members for them.
        func_sv = self._func_series_vars.get(func_name, set())
        if func_sv:
            for p_idx, param_name in enumerate(func_def.params):
                if param_name in func_sv and p_idx < len(bound_args):
                    arg = bound_args[p_idx]
                    if arg is None:
                        continue
                    if isinstance(arg, Identifier) and arg.name in BAR_FIELDS:
                        self._series_bar_fields.add(arg.name)
                    elif isinstance(arg, Identifier):
                        sym = self._symbols.resolve(arg.name)
                        spec = getattr(sym, "type_spec", None) if sym is not None else None
                        if spec is not None and spec.kind in ("array", "map", "matrix"):
                            continue
                        if sym is not None:
                            sym.is_series = True
                            parameter_owner = getattr(sym, "_pf_parameter_owner", None)
                            if parameter_owner is not None:
                                # Forward the history requirement to the caller's
                                # parameter, including a method's receiver.
                                self._note_history_declaration(arg, sym)
                                self._func_series_vars.setdefault(
                                    parameter_owner, set()
                                ).add(arg.name)
                            elif sym.scope and sym.scope.startswith("func_"):
                                caller_name = sym.scope[5:]
                                self._func_series_vars.setdefault(caller_name, set()).add(arg.name)
                            else:
                                # Keep the exact declaration/member registries
                                # in lockstep with the legacy raw-name series
                                # promotion.  Codegen uses those identities to
                                # distinguish the real global binding from a
                                # same-named lexical scalar tombstone.
                                self._note_history_declaration(arg, sym)
                                exact_member = getattr(
                                    sym, "_pf_var_member_name", None
                                )
                                if exact_member is not None:
                                    self._series_var_members.add(exact_member)
                                decl_node_id = getattr(
                                    sym, "_pf_decl_node_id", None
                                )
                                if decl_node_id is not None:
                                    self._series_decl_nodes.add(decl_node_id)
                                    binding_name = getattr(
                                        sym,
                                        "_pf_decl_binding_name",
                                        arg.name,
                                    )
                                    self._series_decl_bindings.add(
                                        (decl_node_id, binding_name)
                                    )
                                self._series_vars.add(arg.name)

        # Per-call-site cloning: TA, series/var, and fixnan state all advance
        # across bars/calls and therefore require isolated UDF variants.
        has_ta = func_name in self._func_ta_ranges
        has_series = func_name in self._func_series_vars or func_name in self._func_var_members
        has_fixnan = func_name in self._func_fixnan_indices
        if has_ta or has_series or has_fixnan:
            existing_site = self._func_call_cs_map.get(id(node))
            if existing_site is None or existing_site[0] != func_name:
                # Type/return inference may revisit the same FuncCall AST node
                # several times.  It is still one Pine textual call site, not
                # a new state instance on every analyzer pass.  Real caller
                # clones are expanded later by _propagate_call_site_counts().
                cs_idx = self._func_call_site_count.get(func_name, 0)
                self._func_call_site_count[func_name] = cs_idx + 1
                self._func_call_cs_map[id(node)] = (func_name, cs_idx)
                self._materialize_user_func_call_site_state(
                    func_name, cs_idx, node
                )
            callsite = self._func_call_cs_map.get(id(node))
            if callsite is not None and callsite[0] == func_name:
                key = (func_name, callsite[1])
                self._func_callsite_param_types[key] = list(
                    effective_param_types
                )
                self._func_callsite_return_types[key] = return_type
                self._func_callsite_return_proof.pop(key, None)

        # Create or update FuncInfo
        shape = self._tuple_shapes.get(func_name)
        # Forward UDT-return inference (set in _visit_FuncDef) so codegen can
        # emit the struct return type.
        udt_ret = self._func_udt_return_types.get(func_name)

        # A direct terminal map call on an untyped parameter cannot be typed
        # while the function definition is first visited: its map TypeSpec is
        # learned only here, from the call-site argument. Re-run only the
        # terminal-map classifier with those established parameter specs; do
        # not re-analyze the body or participate in general return inference.
        effective_param_specs = list(param_specs)
        if existing and existing[0].param_type_specs:
            for i, spec in enumerate(existing[0].param_type_specs):
                if i < len(effective_param_specs) and spec is not None:
                    effective_param_specs[i] = spec
        terminal_map_return = self._terminal_map_call_return(
            self._direct_terminal_return_expr(func_def),
            {
                name: spec
                for name, spec in zip(func_def.params, effective_param_specs)
            },
        )
        ret_spec = getattr(self, "_func_return_type_specs", {}).get(func_name)
        terminal_expr = self._direct_terminal_return_expr(func_def)
        terminal_selection_spec = self._terminal_map_selection_return_spec(
            terminal_expr,
            {
                name: spec
                for name, spec in zip(
                    func_def.params, effective_param_specs
                )
            },
        )
        if (
            terminal_map_return is None
            and isinstance(terminal_expr, Identifier)
            and terminal_expr.name in func_def.params
        ):
            terminal_index = func_def.params.index(terminal_expr.name)
            terminal_identity_spec = (
                effective_param_specs[terminal_index]
                if terminal_index < len(effective_param_specs)
                else None
            )
            if (terminal_identity_spec is not None
                    and terminal_identity_spec.kind == "map"):
                # An untyped identity UDF learns the map handle type from its
                # call site. The handle is returned by value, preserving the
                # backing ID rather than cloning map contents.
                self._func_return_type_specs[func_name] = terminal_identity_spec
                ret_spec = terminal_identity_spec
        if terminal_selection_spec is not None:
            self._func_return_type_specs[func_name] = terminal_selection_spec
            ret_spec = terminal_selection_spec
        if terminal_map_return is not None:
            return_type, inferred_ret_spec = terminal_map_return
            self._keep_answer(func_name, return_type)
            if inferred_ret_spec is not None:
                self._func_return_type_specs[func_name] = inferred_ret_spec
                ret_spec = inferred_ret_spec

        if not existing:
            fi = FuncInfo(
                name=func_name,
                param_types=param_types,
                return_type=return_type,
                node=func_def,
                returns_tuple=shape is not None,
                tuple_element_count=shape.size if shape is not None else 0,
                udt_return_type=udt_ret,
                param_type_specs=param_specs,
                return_type_spec=ret_spec,
            )
            self._func_infos.append(fi)
        else:
            # Update with better type info if available
            fi = existing[0]
            if terminal_map_return is not None:
                fi.return_type = return_type
                fi.return_type_spec = ret_spec
            elif fi.return_type in (PineType.UNKNOWN, PineType.VOID) and return_type not in (PineType.UNKNOWN, PineType.VOID):
                fi.return_type = return_type
            for i, pt in enumerate(param_types):
                if i < len(fi.param_types) and fi.param_types[i] == PineType.UNKNOWN:
                    fi.param_types[i] = pt
            # Merge per-param TypeSpecs: keep declared hints (authoritative),
            # fill untyped slots from this call site if still unknown.
            if not fi.param_type_specs:
                fi.param_type_specs = list(param_specs)
            else:
                for i in range(len(param_specs)):
                    if i < len(fi.param_type_specs) and fi.param_type_specs[i] is None:
                        fi.param_type_specs[i] = param_specs[i]
            if fi.udt_return_type is None and udt_ret is not None:
                fi.udt_return_type = udt_ret
            if fi.return_type_spec is None and ret_spec is not None:
                fi.return_type_spec = ret_spec

        # A concrete map can arrive only at an outer wrapper's eventual call
        # site, after every nested untyped UDF was initially analyzed with
        # scalar fallbacks.  Propagate the concrete specs through the exact
        # definition-time call edges and infer returns in post-order before
        # codegen snapshots the FuncInfo table.
        self._propagate_deferred_callable_specs(
            func_name,
            {
                name: spec
                for name, spec in zip(func_def.params, param_specs)
            },
        )
        if self._texts_of_calls or gives_a_text:
            # Kept apart: what the function hands on stands under the types above.
            param_specs = self._argument_types_by_node[id(node)] = self._argument_types(
                bound_args, param_specs, effective_param_types)
        value_specs = [*param_specs, fi.return_type_spec]
        exact_return = text if gives_a_text else (
            self._callable_value_return_spec(
                func_def, dict(zip(func_def.params, param_specs)),
            )
            if another_kind or makes_lists or any(
                spec is not None
                and (spec.kind != "primitive" or spec.name == "string")
                for spec in value_specs
            )
            else None
        )
        own_type = None
        if (self._texts_of_calls and exact_return in (None, text)
                and (return_type == PineType.STRING or text in (exact_return, fi.return_type_spec))):
            own_type = self._type_behind_a_text(func_name, tuple(param_specs), return_type)
        if own_type is not None:
            # Another call gives a text, and this one a number, a bool or a color.
            return_type = own_type
            if fi.return_type_spec is not None:
                self._callable_bound_return_specs_by_node[id(node)] = (
                    self._pine_type_to_spec(own_type))
        elif self._is_exact_result(exact_return, another_kind):
            self._callable_bound_return_specs_by_node[id(node)] = exact_return
            self._callable_return_specs_by_profile[
                (func_name, tuple(param_specs))
            ] = exact_return
            if (not another_kind
                    and (fi.return_type_spec is None
                         or fi.return_type_spec.kind == "primitive"
                         or self._names_the_elements(
                             fi.return_type_spec, exact_return,
                             fi.param_type_specs, param_specs))):
                fi.return_type_spec = exact_return
                self._func_return_type_specs[func_name] = exact_return
            if exact_return.kind == "primitive":
                return_type = self._primitive_pine_type_from_spec(exact_return)
                if not another_kind:
                    fi.return_type = return_type
                    self._keep_answer(func_name, return_type)
            elif exact_return.kind == "udt" and not another_kind:
                fi.udt_return_type = exact_return.name
                self._func_udt_return_types[func_name] = exact_return.name
        elif (own := self._primitive_pine_type_from_spec(exact_return)) != PineType.UNKNOWN and (
            fi.udt_return_type is not None or fi.return_type_spec is not None
            and (fi.return_type_spec.kind != "primitive"
                 or fi.return_type_spec.name == "string")
            or makes_lists and own != return_type
            and {own, return_type} & {PineType.BOOL, PineType.STRING, PineType.COLOR}
        ):
            # Another call gives an object, a collection or a text, and this
            # one a number. Or the value comes out of a list that the function
            # makes, and the type above is that of the definition or of
            # another call.
            self._callable_bound_return_specs_by_node[id(node)] = exact_return
            return_type = own

        if return_type == PineType.NA:
            self._check_result_type(func_def)
            self._na_return_callables[id(node)] = func_def
        return return_type
