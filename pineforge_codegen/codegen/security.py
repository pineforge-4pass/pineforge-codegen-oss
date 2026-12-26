"""``request.security()`` lowering for the codegen.

This is the most stateful mixin in the ``codegen/`` package. It owns the
~30 helpers that lower Pine ``request.security(...)`` calls into
per-security ``_eval_security_N()`` methods, an ``evaluate_security()``
dispatch, the ``clear_security()`` reset path, and the supporting binding,
TA-variant, and mutable-global rebind machinery.

Mixin contract — the host class (``CodeGen``) must provide the following
attributes (all set by ``CodeGen.__init__`` unless noted):

- ``self.ctx`` (``AnalyzerContext``): symbol table source. Reads
  ``ctx.ast.body``, ``ctx.ta_call_sites``, ``ctx.global_expr_map``,
  ``ctx.func_series_vars``, and ``ctx.global_mutable_infos``.
- ``self._global_mutable_infos`` (``dict[str, MutableInfo]``):
  per-mutable-global metadata captured by the analyzer
  (``is_var``/``is_series``/``pine_type``/``source_stmts``).
- ``self._security_calls`` (``list[dict]``): normalized security-call
  records. Built by this mixin's ``_normalize_security_call``.
- ``self._security_eval_info`` (``list[dict]``): per ``sec_id`` eval
  metadata (``ta_indices``, ``ta_variants``, ``ta_binding_stacks``,
  ``inline_helper_ta_indices``, ``mutable_globals``, ...).
- ``self._security_inline_counter`` (``int``): used by
  ``_security_next_inline_name`` for unique helper temporary names.
- ``self._security_ta_variant_names``
  (``dict[tuple[int, int, tuple], str]``):
  ``(sec_id, ta_idx, signature) -> C++ member name``.
- ``self._security_ohlc_hist_fields_by_sec`` (``dict[int, set[str]]``):
  set in ``CodeGen.generate()`` before ``_emit_security_evaluators`` runs.
- ``self._security_source_hist_fields`` (``dict[tuple[str, str], tuple]``):
  a source input's ``(key, default)`` -> ``(its call, the history field
  its payload reads)`` (``_security_bar_history_field``).
- ``self._ta_index_by_site_id`` (``dict[int, int]``): TA call-site
  identity → index in ``ctx.ta_call_sites``.
- ``self._func_names`` (``set[str]``): user-defined function names.
- ``self._func_info_map`` (``dict[str, FuncInfo]``): name -> FuncInfo.
- ``self._security_payload_depth`` (``int``): raised around the
  ``_visit_expr`` fallback of ``_build_security_expr``.

Sibling-mixin methods consumed via ``self``:

- ``self._safe_name`` / ``self._get_target_name`` (``NamingHelper``).
- ``self._series_type_for`` / ``self._type_for_decl`` /
  ``self._infer_cpp_type_for_security_elem`` (``TypeInferer``).
- ``self._get_ta_site`` / ``self._security_ta_compute_args_for_site`` /
  ``self._ta_name_from_site`` (``TaSiteHelper``).
  ``_security_ta_compute_args_for_site`` stays on ``TaSiteHelper`` because
  it is structurally a TA helper that calls back into this mixin via
  ``self._build_security_expr``.
- ``self._merge_ta_call_args`` (``CodeGen.base``): not security-specific,
  kept on base.
- ``self._visit_expr`` (``CodeGen.base``): the fallback expression
  renderer used by ``_build_security_expr``.
- ``self._codegen_error`` (``CodeGen.base``).
- ``self._emit_ta_runtime_reset`` (``CodeGen.base``): called from
  ``_emit_security_evaluators`` to gate the TA reset before the dispatch
  switch.

The mixin avoids importing from ``base.py`` to stay free of cycles; all
tables and types come from ``codegen/tables.py``, ``..ast_nodes``,
``..analyzer``, and ``..symbols``.
"""

from __future__ import annotations

import re
from collections import Counter
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
from functools import cached_property, partial

from ..ast_nodes import (
    ASTNode, Assignment, BinOp, BoolLiteral, BreakStmt, ColorLiteral, ContinueStmt, ExprStmt,
    ForStmt, ForInStmt, FuncCall, FuncDef, Identifier, IfStmt, MemberAccess,
    NaLiteral, NumberLiteral, StringLiteral, Subscript, SwitchStmt, Ternary,
    TupleAssign, TupleLiteral, UnaryOp, VarDecl, WhileStmt,
)
from ..ast_nodes import MethodDef
from ..analyzer import (
    FuncInfo, TACallSite, TA_MULTI_CTOR, TA_NO_CTOR, TA_PERIOD_ARG,
)
from ..analyzer.qualifiers import _is_fixed_member, _is_pure_call, fixed_value_parts
from ..analyzer.value_bindings import ValueBindings, _declared_names
from ..array_binding import NOT_NUMBERS
from ..collection_history import NA_ARRAY_MESSAGE, history_annotation, requested_history_refusal
from .. import signatures as sigs
from ..errors import CodegenInvariantError, CompileError, Phase
from ..external_requests import (
    FOOTPRINT_COLUMN_ANNOTATION, LOWERING_ANNOTATION, RECORDED_KEY_ANNOTATION,
    REQUEST_REF_ANNOTATION, UNPINNED_ANNOTATION, request_place, request_stop_marker,
)
from ..external_requests import _nodes as walk_request_nodes
from ..binding_memo import BindingMemo
from ..limits import iter_ast_nodes, limit_error, syntax_children
from ..loop_types import FLOAT_REASSIGNMENT, counted_loop
from ..operator_chains import COMPARISONS, is_long_chain
from ..parser import short_circuits
from ..pine_spelling import name_span
from ..requested_lines import _calls_in, authored_payload, changed_in_loops
from .capacities import history_limit
from .constant_fold import fold_constant_expression
from .heikinashi import program_forms_candles
from .helpers import (
    _CPP_COMMENT_OR_LITERAL as _SECURITY_CPP_LITERALS,
    NA_PRESERVING_INT_TYPES, checked_int_length, cpp_code_only, int64_array,
    na_preserving_int_cast, pine_index_int_cast, pine_truth_cast, requested_string_global,
    unary_sign_cpp,
)
from .lent_texts import kept_text
from .marked_calls import StatementWalk, _led_to
from .memory_sites import note_list
from .request_sources import RequestSources
from .run_stops import list_room, request_stop
from .saved_state import saved_request_lines
from .setup_values import setup_cpp, setup_text
from ..request_objects import ONE_ARRAY_ANNOTATION, VALUE_NUMBER
from ..session_reads import emitted_session_reads, is_builtin_history
from ..security_contexts import (
    GLOBAL_ANNOTATION, HEIKINASHI_CANDLES, OBJECT_PARTS_ANNOTATION, PLAIN_CANDLES,
    REQUESTED_LINE_ANNOTATION, ScriptIndex, TIMEFRAME_SOURCES_ANNOTATION, UNREACHED_ANNOTATION,
    _FIXED_INPUT_KINDS, _request_args, _request_name, _request_payload, context_key,
    is_ticker_new, names_written_below, plan_security_rebind_stmt, request_argument, request_key,
    written_array,
)
from ..symbols import PineType, SCALAR_TYPE_NAMES, TypeSpec, public_cpp_type_name
from .tables import (
    ARRAY_JOURNAL_DELTA_METHODS, ARRAY_JOURNAL_FULL_METHODS, ARRAY_JOURNAL_READ_METHODS,
    ARRAY_NEW_CTORS, MATRIX_VOID_METHODS,
    BAR_BUILTINS, BAR_FIELDS, CURRENT_BAR_BUILTINS, DRAWING_TYPE_TO_CPP,
    MAP_METHOD_KWARGS, MAP_METHODS, MATH_FUNC_MAP, MATRIX_METHOD_KWARGS, MATRIX_METHODS,
    PINE_TYPE_TO_CPP, SECURITY_BAR_FIELDS,
    SECURITY_BAR_FIELD_EXPRS, SECURITY_BAR_FIELD_TYPES, STREAM_MEMBERS,
    TA_TUPLE_FIELDS, TIME_FIELD_EXPRS, TIMEZONE_LAMBDA_BODIES,
    _math_arguments, _math_minmax_na_expr, _math_round_digits_expr,
    _matrix_functional_receiver, _merge_kwargs,
    _signed_zeros_can_meet,
)
from .types import COLLECTION_MUTATING_METHODS, FunctionCopy
from .value_types import ValueType, requested_value


_STRING_HISTORY_FUNCTION_ANNOTATION = "pf_requested_string_history_function"
_SECURITY_SELECTION_REPLAYS = "pf_security_selection_replays"
_OTHER_SYMBOL_CANDLES = ("build Heikin-Ashi candles only for the chart's symbol, "
                         "and the id asks for another symbol's")

_SECURITY_HELPER_SERIES_STORES = {
    "double": "_security_helper_series_",
    "std::string": "_security_helper_series_str_",
    "int64_t": "_security_helper_series_int_",
}
_SECURITY_HELPER_SERIES_REF = '({store}.try_emplace("{key}", {capacity}).first->second)'
# Derive the protected region from the emitted form, including the escaped
# key literal. The following history subscript still contains Pine reads.
_SECURITY_HELPER_SERIES_REGIONS = re.compile(
    _SECURITY_CPP_LITERALS.pattern
    + "|(?P<reference>"
    + re.escape(_SECURITY_HELPER_SERIES_REF)
    .replace(re.escape("{store}"), "(?:" + "|".join(
        re.escape(store) for store in _SECURITY_HELPER_SERIES_STORES.values()
    ) + ")")
    .replace(re.escape("{key}"), r'(?:\\.|[^"\\\n])*')
    .replace(re.escape("{capacity}"), r"[0-9]+")
    + ")",
    re.S,
)


_SECURITY_CPP_SCOPES = re.compile(
    _SECURITY_CPP_LITERALS.pattern
    + r"|(?P<return_type>\)\s*->\s*[\w:\s<>,*&()]+(?=\{))"
    + "|" + "|".join(r"\b" + re.escape(body) for body in TIMEZONE_LAMBDA_BODIES),
    re.S,
)


# Statements a multi-statement request.security helper may hold before its
# final expression: declarations (``[a, b] = rhs`` too), assignments,
# if-branches, a block's trailing value, and a write into a collection the
# helper made itself (``_security_own_writes``).
_SECURITY_HELPER_STMTS = (VarDecl, Assignment, IfStmt, TupleAssign, ExprStmt)
# The bare expression statements a helper body admits: a block's value.
_SECURITY_BLOCK_VALUES = (Identifier, NumberLiteral, StringLiteral, BoolLiteral, NaLiteral)
# Collection methods whose value is the element or line they take out.
_SECURITY_ARRAY_TAKES = frozenset({"pop", "shift", "remove"})
_SECURITY_TAKING_METHODS = _SECURITY_ARRAY_TAKES | frozenset(sigs.MATRIX_REMOVALS)
# For each kind of collection the built-ins that give a value: they make one,
# read one or take an element out. ``map.put`` gives back what its key held.
_SECURITY_COLLECTION_VALUES = {
    "array": (ARRAY_JOURNAL_READ_METHODS | ARRAY_NEW_CTORS | _SECURITY_ARRAY_TAKES
              | {"new", "from"}),
    "matrix": (MATRIX_METHODS.keys() - COLLECTION_MUTATING_METHODS) | {"new", *sigs.MATRIX_REMOVALS},
    "map": (MAP_METHODS.keys() - COLLECTION_MUTATING_METHODS) | {"new", "put", "remove"},
}


# Scalar types the requested evaluator can bind as arguments.
_SECURITY_SCALAR_CPP = frozenset({"double", "int", "int64_t", "bool", "std::string"})
# What a builtin wrapping a payload's user call (``nz(f())``) may read besides
# what it hands back to the builder, for the call to be inlined on the
# requested bar: pure calls, namespace constants, and names the evaluator
# spells from the requested bar (``current_bar_`` becomes ``bar``).
_SECURITY_PURE_CALLS = frozenset({
    "nz", "na", "int", "float", "bool", "string", "input",
    "hour", "minute", "second", "dayofmonth", "dayofweek", "month", "year", "weekofyear",
    "time", "time_close", "timestamp",
})
_SECURITY_PURE_CALL_NAMESPACES = frozenset({"math", "str", "color", "input"})
# ``math.random`` takes the next number of its place each time it runs, and
# ``math.sum`` keeps the values of earlier bars.
_SECURITY_IMPURE_CALLS = frozenset({("math", "random"), ("math", "sum")})
_SECURITY_PURE_MEMBER_NAMESPACES = frozenset({"math", "color", "syminfo", "format"})
# Their words mean the bar that is read and its timeframe: in a request the
# requested ones.
_SECURITY_REQUESTED_NAMESPACES = frozenset({"session", "timeframe"})
_SECURITY_REQUESTED_NAMES = frozenset(CURRENT_BAR_BUILTINS) | frozenset(BAR_FIELDS)


# The signature under which ``inline_helper_ta_indices`` records a global's
# TA site that a multi-statement helper reads: the evaluator's prologue
# computes that site, but every earlier build computed it where the helper
# was inlined (``_security_check_tuple_element_history``).
_SECURITY_THROUGH_GLOBAL = "@through-global"
# The mark a request's walk carries where it repeats statements it has counted.
_SECURITY_COUNTED = "@counted"


# A pure call whose inlined text reaches this length is computed once, where
# the evaluator opens (``_security_share_pure_call``); a shorter text is
# inlined at every reach, as every earlier build inlined it.
_SECURITY_SHARED_CALL_MIN_CHARS = 256
# The words of the clock that have no series of their own on the requested
# bars (``hour``, ``time_tradingday``). The evaluator keeps their past as it
# keeps that of an expression.
_SECURITY_CLOCK_WORDS = frozenset(CURRENT_BAR_BUILTINS) - SECURITY_BAR_FIELDS
# A requested bar is worked out before the engine goes on to the chart bar that
# completes it, so its own time finds its value, not the current chart bar's.
_RECORDED_BY_CLOSE = (
    "    // The last value recorded for a chart bar that opens before the requested bar",
    "    // closes, na where that one opens before `_pf_from`.",
    "    double _pf_recorded_by_close(",
    "            const std::string& key, bool& missing,",
    "            std::int64_t _pf_from = std::numeric_limits<std::int64_t>::min()) const {",
    "        const auto _pf_found = recorded_series_.find(key);",
    "        missing = _pf_found == recorded_series_.end();",
    "        if (missing) return na<double>();",
    "        const auto& _pf_rows = _pf_found->second.rows;",
    "        const std::int64_t _pf_closes = pineforge::source::PineStrategyHost::time_close();",
    "        std::size_t _pf_first = 0, _pf_last = _pf_rows.size();",
    "        while (_pf_first < _pf_last) {",
    "            const std::size_t _pf_middle = _pf_first + (_pf_last - _pf_first) / 2;",
    "            if (_pf_rows[_pf_middle].open_ms < _pf_closes) _pf_first = _pf_middle + 1;",
    "            else _pf_last = _pf_middle;",
    "        }",
    "        if (_pf_first == 0) return na<double>();",
    "        const auto _pf_row = _pf_rows[_pf_first - 1];",
    "        return _pf_row.open_ms < _pf_from ? na<double>() : _pf_row.value;",
    "    }",
    "",
)


def _security_tuple_binding(func_name: str, name: str) -> str:
    """Opaque prepass binding of a name a helper's tuple declaration binds:
    the prepasses only need to know the name is a local, the emitter binds
    it to the element's C++ local."""
    return f"@tuple:{func_name}:{name}"


def _selection_global_write_refusal(name, replay, bindings, *, assignment: bool) -> str | None:
    info = bindings.get(name)
    if name in replay and info is not None:
        # A plain scalar has its own requested value too. Its declaration
        # resets that value on each evaluation before either arm writes it.
        if info.is_var or (assignment and info.is_plain_scalar):
            return None
    return "PF-E3103"


def _replay_value_refusal(expr, names, bindings):
    pending = [expr] if expr is not None else []
    while pending:
        node = pending.pop()
        if isinstance(node, Assignment) and isinstance(node.target, Identifier):
            name = node.target.name
            info = bindings.get(name)
            if (info is not None and ValueBindings.write_declaration(node.target)
                    == (id(info.decl_node), name)):
                code = _selection_global_write_refusal(name, names, bindings, assignment=True)
                if code is not None:
                    return node, code
        payload = _request_payload(node) if _request_name(node) else None
        pending.extend(child for child in syntax_children(node) if child is not payload)
    return None


def can_replay_statement(
    stmt: ASTNode,
    names,
    bindings,
    identifier_binding_scopes=None,
    series_decl_nodes=frozenset(),
    *,
    plan=None,
    allow_skipped: bool = False,
) -> bool:
    """Can the request replay ``stmt`` for ``names``?

    Shares the statement walk (``plan_security_rebind_stmt``) with
    ``_emit_security_rebind_stmt`` and the selection-write ownership rule
    (``_selection_global_write_refusal``) with ``_security_check_outer_writes``.
    When ``allow_skipped`` is true, a statement the emitter passes over
    silently (``plan.blocker is None``) is accepted while a statement the
    emitter refuses still returns False.
    """
    if plan is None:
        plan = plan_security_rebind_stmt(
            stmt,
            names,
            identifier_binding_scopes or {},
            series_decl_nodes,
        )
    if not plan.can_replay:
        if not allow_skipped or plan.blocker is not None:
            return False
    return all(
        _replay_value_refusal(expr, names, bindings) is None
        for expr in plan.evaluated_exprs
    )


def _security_calls_have_state(
    calls, *, is_ta_site, is_request, get_function, function_keys,
    get_global_value, check_node=None, past_locals=frozenset(),
) -> bool:
    """Find state in calls, the user functions they call, and globals they read.
    ``past_locals`` are the declarations whose past counts as state as well."""
    seen_functions: set[str] = set()
    seen_globals: set[str] = set()
    stack = list(calls)
    while stack:
        node = stack.pop()
        for sub, _depth in iter_ast_nodes(node):
            if check_node is not None:
                check_node(sub)
            if isinstance(sub, (FuncCall, MemberAccess)) and is_ta_site(sub):
                return True
            if (isinstance(sub, VarDecl) and (sub.is_var or sub.is_varip)
                    or id(sub) in past_locals):
                return True
            if isinstance(sub, FuncCall):
                callee = sub.callee
                if is_request(callee):
                    return True
                if (isinstance(callee, MemberAccess)
                        and any(isinstance(key, str) and key.endswith("." + callee.member)
                                for key in function_keys)):
                    return True
                if isinstance(callee, Identifier) and callee.name not in seen_functions:
                    seen_functions.add(callee.name)
                    stack.extend(getattr(get_function(callee.name), "body", None) or ())
            if isinstance(sub, Identifier) and sub.name not in seen_globals:
                value = get_global_value(sub)
                if value is not None:
                    seen_globals.add(sub.name)
                    stack.append(value)
    return False


class _SecurityHelperArgumentFrame(dict):
    """Callee bindings whose argument ASTs belong to the caller scope.

    A callee may reuse a caller parameter name. Keeping the caller binding
    stack with the argument prevents that new callee frame from capturing
    identifiers inside its own argument expression and falsely recursing.
    """

    def __init__(self, values: dict, caller_stack: tuple[dict, ...],
                 func_info: FuncInfo, call: FuncCall | None = None) -> None:
        super().__init__(values)
        self.caller_stack = caller_stack
        self.func_info = func_info
        self.call = call
        self.float_parameters: frozenset[str] = frozenset()
        self.given: FunctionCopy | None = None  # ``_security_given_copy``
        # Runtime metadata only: the dict's values remain the authored ASTs,
        # which key TA discovery and binding signatures.
        self.samples: dict[str, _SecurityArgumentSample] = {}

    @property
    def method(self) -> bool:
        return self.func_info.is_udt_method


class _SecurityLocals(dict):
    """The locals of a helper as the lines of one frame read them.

    A line that gives a name another value starts the next frame
    (``_security_bind_local``). The lines before it keep theirs, and a value
    written before is read in the binding stack of its own line (``written``).
    """

    def __init__(self, bindings=(), written: dict[str, tuple] | None = None) -> None:
        super().__init__(bindings)
        self.written = written or {}

    def copy(self) -> "_SecurityLocals":
        return _SecurityLocals(self, self.written)


def _security_bind_local(frames: list[_SecurityLocals], callers: tuple,
                         name: str, value) -> None:
    """Give a helper's local the value that the next lines read.

    ``frames`` are those of one block, the last one in use. A new name joins
    them all: what orders the copies of an indicator is every name of a block.
    """
    last = frames[-1]
    if name in last and (last[name] != value if isinstance(value, str)
                         else last[name] is not value):
        here = (*callers, last)
        frames.append(_SecurityLocals(
            last, {**dict.fromkeys(last, here), **last.written, name: here}))
        frames[-1][name] = value
    for frame in frames:
        frame.setdefault(name, value)


class _SecurityCopyStack(tuple):
    """The binding stack of an indicator's requested copy, with its key.

    The names of later lines join the frame of the locals. The key stays the
    one of the copy's own line, by which the evaluator finds the copy there.
    """

    signature: tuple = ()


@dataclass(frozen=True)
class _SecurityTAReach:
    """A site can be skipped and can run repeatedly on the same bar."""

    guarded: bool = False
    repeated: bool = False


@dataclass(frozen=True)
class _SecurityPlace:
    """Where an evaluator writes a value (``_security_moves_an_indicator``)."""

    # The variable and the arguments whose text it is part of.
    owners: tuple = ()
    # The arms that can leave it out in the script, on its variable's line or in its call.
    arms: int = 0
    # Whether an arm around the read of an owner can leave it out besides.
    missed: bool = False
    # Whether a block of C++ statements holds it, and a call with a clock of its own.
    block: bool = False
    clock: bool = False


@dataclass(frozen=True)
class _SecurityArgumentCall:
    result_history: bool
    globals: tuple[Identifier, ...]


@dataclass(frozen=True)
class _SecurityArgumentHistory:
    parameter: str
    argument: ASTNode
    caller_stack: tuple
    member: str
    capacity: int


@dataclass(frozen=True)
class _SecurityArgumentHistoryRead:
    member: str
    offset: int


@dataclass(frozen=True)
class _SecurityArgumentSample:
    current: str
    # None marks an eager current-value argument sampled in caller scope,
    # without a backing history member; it must never supply a subscript read.
    member: str | None
    # A sparse call commits at evaluator exit, one slot per completed
    # requested bar. Its ring still ends at the previous requested bar while
    # the body runs; its current argument is separate.
    completed_type: str | None = None
    counted_loop: bool = False
    derived: bool = False
    # The local stands for the argument's own text, worked out ahead of the
    # body: it has the type that text has where the body reads the parameter.
    held: bool = False


class SecurityEmitter:
    """Mixin owning ``request.security()`` lowering: evaluators, dispatch,
    rebind/binding/TA-variant machinery, and the per-call helper plan.

    Mixed into ``CodeGen``; not intended to be instantiated standalone."""

    def _refuse_request(self, item: dict | None, node, code: str, values: dict) -> None:
        """Refuse ``node`` at its first token, and name the request ``item`` it
        is a part of (``external_requests.OpenedRequests``)."""
        from ..diagnostic_codes import render_diagnostic
        from ..pine_spelling import expr_start

        message, hint = render_diagnostic(code, values)
        try:
            self._codegen_error(expr_start(node), message, hint=hint)
        except CompileError as error:
            error.request_place = request_place(item.get("loc")) if item else None
            raise

    def _security_series_tf_refusal(self, node, reason: str, item: dict | None = None) -> None:
        """Keep unsupported dynamic contexts located at their first token."""
        # Persistent reads need storage owned by each requested evaluator,
        # either helper cells or the fixed path's mutable-global replay.
        self._refuse_request(item, node, "PF-E3111", {"reason": reason})

    def _security_series_tf_local_binding(self, node):
        """A lexical declaration, even when analysis uses global storage."""
        if not isinstance(node, Identifier):
            return None
        binding = self.ctx.identifier_binding_nodes.get(id(node))
        if isinstance(binding, VarDecl) and (
                not self._security_identifier_is_global_binding(node)
                or id(binding) not in self._security_series_tf_global_declarations):
            return binding
        return None

    def _security_declared_value(self, node: Identifier):
        """What the declaration that ``node`` reads gives it, None where a
        later line writes the name too. Two blocks that declare one name each
        share an entry of ``global_expr_map``."""
        own, value = self._security_tf_inventory().index.own_value(node)
        return value if own else (getattr(self.ctx, "global_expr_map", {}) or {}).get(node.name)

    def _security_series_tf_sources(self, node, seen=None):
        """Follow exact declaration aliases of the authored timeframe selection.

        This walk does not render C++ or allocate emission counters. A request
        which passes the setup proof therefore retains its original emitter.
        """
        if seen is None:
            seen = set()
        sources = (getattr(node, "annotations", None) or {}).get(
            TIMEFRAME_SOURCES_ANNOTATION)
        if sources is not None:
            return list(sources)
        if isinstance(node, Identifier):
            # A storage cell's initializer is not its value at the request.
            # Inventory its writes as well, without moving chart execution
            # into evaluator registration.
            if self._security_tf_values.mutable(node):
                binding = self._security_tf_values._binding(node)
                declaration = self._security_tf_values.declarations.get(binding)
                writes = self._security_tf_values.writes.get(binding, ())
                dynamic = (self._security_series_tf_local_binding(node) is not None
                           or self._security_tf_expr_is_per_bar(node))
                if (declaration is not None and dynamic
                        and all(write.op == ":=" for write in writes)):
                    # Plain stores can carry setup values, including inputs,
                    # without interpreting their defaults as constants.
                    return [declaration.value, *(write.value for write in writes)]
                return [node]
            name = node.name
            binding = self._security_series_tf_local_binding(node)
            if binding is not None or not self._security_identifier_is_global_binding(node):
                # Scope labels and spellings are shared by sibling blocks.
                # Only the declaration this read resolved to supplies its arms.
                key = ("local", id(binding))
                if (isinstance(binding, VarDecl) and binding.value is not None
                        and key not in seen):
                    seen.add(key)
                    return self._security_series_tf_sources(binding.value, seen)
                return [node]
            if name in seen:
                return [node]
            if self._security_identifier_is_global_binding(node):
                if (name in self._input_backed_vars or name in self._timeframe_period_vars
                        or isinstance(self._known_vars.get(name), str)):
                    return [node]
                value = (getattr(self.ctx, "global_expr_map", {}) or {}).get(name)
                if value is not None:
                    seen.add(name)
                    return self._security_series_tf_sources(value, seen)
        return [node]

    def _security_series_tf_choices(self, item):
        """Collect terminal arms using the shared chart-dependency predicate."""
        node = item["tf_node"]
        leaves = []
        series = []
        has_computed_value = False
        has_series_condition = False
        block_selection = False
        normalization_failed = False
        visited_sources = set()
        notes = getattr(node, "annotations", None) or {}
        local_selection = (
            self._security_series_tf_local_binding(node) is not None
            or TIMEFRAME_SOURCES_ANNOTATION in notes)
        if TIMEFRAME_SOURCES_ANNOTATION in notes:
            series.append(node)

        def condition(value):
            nonlocal has_series_condition
            # A local selection must run where its binding is visible, even
            # when its condition happens to be fixed for this run.
            if local_selection or self._security_tf_expr_is_per_bar(value):
                series.append(value)
                has_series_condition = True

        def arm(body, owner):
            if not body:
                # An unmatched selection requests the chart timeframe.
                leaves.append(MemberAccess(
                    object=Identifier(name="timeframe", loc=owner.loc),
                    member="period", loc=owner.loc))
            elif isinstance(body[-1], (IfStmt, SwitchStmt)):
                walk(body[-1])
            else:
                walk(self._security_selection_arm_expr(body, owner))

        def walk(value):
            nonlocal normalization_failed, block_selection, has_computed_value
            if (self._security_tf_values.mutable(value)
                    and (local_selection or self._security_tf_expr_is_per_bar(value))):
                series.append(value)
                has_computed_value = True
            sources = self._security_series_tf_sources(value)
            if len(sources) != 1 or sources[0] is not value:
                binding = (self._security_tf_values._binding(value)
                           if isinstance(value, Identifier) else None)
                key = ("binding", binding) if binding is not None else ("node", id(value))
                if key in visited_sources:
                    # A copy cycle adds no values beyond the participating
                    # cells' seeds and other stores. Operators remain leaves
                    # and must pass the ordinary bounded value proof.
                    return
                visited_sources.add(key)
                for source in sources:
                    walk(source)
                return
            if isinstance(value, Ternary):
                condition(value.condition)
                walk(value.true_val)
                walk(value.false_val)
            elif isinstance(value, (IfStmt, SwitchStmt)):
                if self._security_selection_has_block_arms(value):
                    block_selection = True
                    try:
                        value = self._security_selection_arms(
                            value, registration=False, series_timeframe=True)
                    except CompileError as error:
                        if getattr(error, "limit", False):
                            raise
                        # Unresolved block bindings keep the original emitter
                        # and diagnostics, even with a series condition. Such
                        # selections cannot yet be expanded into closed arms.
                        normalization_failed = True
                        return
                try:
                    self._substitute_tf_input_reads(value, set())
                except CompileError:
                    asked = ([value.condition] if isinstance(value, IfStmt) else
                             [value.expr, *(case for case, _body in value.cases)])
                    if not any(self._security_tf_expr_is_per_bar(part)
                               for part in asked if part is not None):
                        raise
                    # What each bar chooses needs no value before the first one.
                if isinstance(value, IfStmt):
                    condition(value.condition)
                    arm(value.body, value)
                    arm(value.else_body, value)
                else:
                    if value.expr is not None:
                        condition(value.expr)
                    for case, body in value.cases:
                        condition(case)
                        arm(body, value)
                    arm(value.default_body, value)
            else:
                # Follow bar reads through operands and helper bodies. Known
                # draws, indicators and the bar's clock count on the chart;
                # other opaque calls stay on setup unless an argument reads a
                # bar.
                if ((isinstance(value, (FuncCall, BinOp, UnaryOp))
                     or self._security_tf_values.mutable(value))
                        and (local_selection or self._security_tf_expr_is_per_bar(
                            value, implicit_calls=False, timeframe_request=item))):
                    series.append(value)
                    has_computed_value = True
                leaves.append(value)

        walk(node)
        setup_error = None
        if (not normalization_failed and not has_series_condition
                and has_computed_value and block_selection):
            try:
                # Keep the original, more specific arm diagnostic if the new
                # value proof cannot extend a setup-controlled block selection.
                self._substitute_tf_input_reads(node, set())
            except CompileError as error:
                if getattr(error, "limit", False):
                    raise
                setup_error = error
        dependencies = [] if normalization_failed else series
        return leaves, dependencies, setup_error

    def _security_series_tf_state_declarations(
        self, root, above: dict[str, int],
    ) -> tuple[set[int], set[int]]:
        """Separate payload-owned state from persistent outside bindings.

        Entering a helper body or an expression owns its declarations.
        Following a value binding only enters its initializer, never owns
        that binding's storage. Compare declaration identities after the walk
        so a helper-local read can precede the visit to its declaration.
        A line below the request, by ``above``, gives a variable nothing.
        """
        from ..limits import syntax_children
        from ..security_contexts import ScriptIndex

        inventory = getattr(self, "_security_tf_state_inventory", None)
        if inventory is None:
            index = ScriptIndex(self.ctx.ast, self.ctx.method_call_bindings)
            writes: dict[tuple, list[tuple[int, ASTNode]]] = {}
            for line in self.ctx.ast.body:
                for node, _depth in iter_ast_nodes(line):
                    if isinstance(node, Assignment) and isinstance(node.target, Identifier):
                        binding = index.refs.get(id(node.target))
                        if binding is not None:
                            writes.setdefault(binding, []).append((id(line), node.value))
            self._security_tf_state_inventory = (index, writes)
        else:
            index, writes = inventory
        below = names_written_below(above, self._global_mutable_infos, above)
        pending = [root]
        seen: set[int] = set()
        owned: set[int] = set()
        referenced: set[int] = set()
        while pending:
            value = pending.pop()
            if not isinstance(value, ASTNode) or id(value) in seen:
                continue
            seen.add(id(value))
            if isinstance(value, VarDecl) and (value.is_var or value.is_varip):
                owned.add(id(value))
            if isinstance(value, Identifier):
                binding = index.refs.get(id(value))
                decl = index.decls.get(binding)
                if decl is not None:
                    if decl.is_var or decl.is_varip:
                        referenced.add(id(decl))
                    pending.append(decl.value)
                pending.extend(
                    written for line, written in writes.get(binding, ())
                    if binding[0] != "global" or binding[1] not in below.get(line, ()))
            if isinstance(value, FuncCall):
                info = self._func_info_map.get(index.call_target(value))
                if info is not None and info.node is not None:
                    pending.append(info.node)
            pending.extend(syntax_children(value))
        return owned, referenced - owned

    def _add_heikinashi_requests(self) -> None:
        """Beside each request whose id can name either candles, the same
        request on the Heikin-Ashi ones. Both run on every requested bar, and
        the read takes the one its id names (``_security_by_candles``)."""
        for item in list(self._security_calls):
            if item.get("candles_chosen") and not item.get("dead"):
                sec_id = item["heikinashi_stream"] = len(self._security_calls)
                self._security_calls.append({
                    **item, "sec_id": sec_id, "beside_plain": sec_id, "heikinashi": True,
                    "candles_chosen": False, "heikinashi_stream": None, "series_tf_extra": True})

    def _security_registered_symbol(self, ticker_id) -> str:
        """The symbol a ticker id names, as registration works it out: a
        ``ticker.*`` call gives its symbol unchanged. The candles it names are
        settled where the request is read."""
        if is_ticker_new(ticker_id):
            return self._ticker_new(ticker_id, request=True)
        calls, self._ticker_id_calls = self._ticker_id_calls, {}
        try:
            return self._security_tf_runtime_expr(ticker_id)
        finally:
            self._ticker_id_calls = calls

    @staticmethod
    def _security_lone_heikinashi(item: dict) -> bool:
        """Heikin-Ashi candles without a request on the plain ones beside it,
        which is lowered in every step as this one is."""
        return bool(item.get("heikinashi") and not item.get("beside_plain"))

    def _security_candle_members(self, sec_id: int) -> tuple[str, ...]:
        """The open and the close of the last candle, where the program forms
        them (``codegen/heikinashi.py``)."""
        if not program_forms_candles(self._security_calls[sec_id]):
            return ()
        return f"_sec{sec_id}_ha_open", f"_sec{sec_id}_ha_close"

    def _security_requested_bar(self, sec_id: int, state: str = "") -> str:
        """The bar a request's evaluator is given: the one the engine hands
        over, or the candle the program forms from it."""
        members = [state + name for name in self._security_candle_members(sec_id)]
        return f"_pf_heikinashi_bar({', '.join(['bar', *members])})" if members else "bar"

    def _security_tf_needs_opening(self, timeframe) -> bool:
        """Whether the authored timeframe needs a value replay cannot supply.

        Plain aliases expand to their expressions. A mutable name needs its
        stores replayed, and a tuple slot needs its own value, not the whole
        expression that produced the tuple. Inspect each request separately:
        two calls can read the same name on opposite sides of a write.
        """
        index = self._security_tf_inventory().index
        # With what the names of functions and blocks in it are given.
        given, seen = [timeframe], set()
        for part in given:  # grows on the way
            for name in index.scope_names(part):
                value = index.own_value(name)[1]
                if value is not None and id(value) not in seen:
                    seen.add(id(value))
                    given.append(value)
        return any(
            self._security_tf_replay_closure({name})[0] is None
            for name in sorted(self._security_referenced_globals(given))
            if name in self._global_mutable_infos or name in self._direct_program_tuple_bindings
        )

    def _security_tf_locals(self, timeframe) -> list[Identifier]:
        """The names of functions and blocks in ``timeframe``, registration's
        expression for one: those that it could not replace by a value."""
        index = self._security_tf_inventory().index
        found: list[Identifier] = []
        seen: set[int] = set()
        pending = [timeframe]
        while pending:
            node = pending.pop()
            if id(node) in seen:
                continue
            seen.add(id(node))
            if isinstance(node, Identifier) and index.own_value(node)[0]:
                found.append(node)
            pending.extend(syntax_children(node))
        return found

    def _security_tf_waits_for_its_line(self, timeframe) -> bool:
        """Whether the text ``timeframe`` reads a name of a function or a block
        whose value registration can't work out. The request's line knows it."""
        index = self._security_tf_inventory().index
        if not index.depends_on_scope(timeframe) or not (
                index.is_text(timeframe) or self._infer_type(timeframe) == "std::string"):
            return False
        try:
            return bool(self._security_tf_locals(
                self._substitute_tf_input_reads(timeframe, set())))
        except CompileError:
            return True

    def _expand_security_series_timeframes(self) -> None:
        """Give every closed arm its own continuously evaluated request state."""
        from ..security_contexts import dynamic_requests_enabled
        from ..limits import MAX_SECURITY_TIMEFRAME_VALUES
        from .timeframe_values import OpenTimeframeSet, TimeframeValues

        dynamic_requests = dynamic_requests_enabled(self.ctx.ast)
        extras = []
        self._security_series_tf_global_declarations = {
            id(stmt) for stmt in self.ctx.ast.body if isinstance(stmt, VarDecl)}
        values = self._security_tf_values = TimeframeValues(self)
        self._add_heikinashi_requests()
        next_id = len(self._security_calls)
        for item in self._security_calls:
            if item.get("dead"):
                continue
            registration_reads = set(self._security_tf_mutable_reads)
            if item.get("opened"):
                tf_node = item["tf_node"]
                leaves, series, setup_error = [], [tf_node] if (
                    self._security_tf_expr_is_per_bar(tf_node)) else [], None
            else:
                # With dynamic_requests = false a series timeframe is not
                # expanded here, and the registration check refuses it where
                # its first unsafe node is.
                leaves, series, setup_error = (
                    self._security_series_tf_choices(item) if dynamic_requests
                    else ([], [], None))
                # A series can already select between independent streams at
                # the call. A value that only exists in a local scope cannot
                # register a stream there. Check the original argument, with
                # the caller's bindings, before replacing it by any arm. What a
                # line writes again is read at the call in every script.
                if ((not series or any(values.index.depends_on_scope(leaf) for leaf in leaves))
                        and self._security_tf_needs_opening(item["tf_node"])
                        # The variable of a loop, or of a tuple in a block, is
                        # known only there.
                        or any(values.index.refs.get(id(leaf), ("",))[0] == "bound"
                               and values.index.is_text(leaf) for leaf in leaves)
                        or dynamic_requests and not series
                        and self._security_tf_waits_for_its_line(item["tf_node"])):
                    item["opened"] = True
            # A request with lines of its own runs them with a copy of all they
            # read, whatever they declare.
            local_state, outside_state = (
                (set(), set()) if item.get("own_lines") is not None
                else self._security_series_tf_state_declarations(
                    item["expr_node"], item.get("lines_above") or {}))
            # Fixed and expanded requests use the same historical requested
            # bar protocol: repeated partial evaluations roll back, completed
            # requested bars advance each helper's own storage.
            self._security_series_tf_local_decls.update(local_state)
            item["historical_local_decls"] = frozenset(local_state)
            # No list holds the symbols that can come: each pair of a symbol
            # and a timeframe runs in an instance of its own.
            runtime = bool(item.get("opened") or series and item.get("foreign"))
            if not series and not runtime:
                continue
            chosen = series[0] if series else item["expr_node"]
            # Reuse exactly the fixed request's replay plan. A same-spelled
            # helper/block binding is not the global that plan carries.
            rebound_state = {
                id(info.decl_node)
                for name in item.get("mutable_globals", ())
                if (info := self._global_mutable_infos.get(name)) is not None
            }
            if outside_state - rebound_state:
                self._security_series_tf_refusal(
                    chosen,
                    "state declared outside the requested expression cannot be replayed by this request; "
                    "move the state into a helper used by the requested expression", item)
            arms = []
            keys = set()
            computed = False
            for leaf in () if runtime else leaves:
                resolved = (self._substitute_tf_input_reads(leaf, set())
                            if isinstance(leaf, Identifier) and not values.mutable(leaf)
                            else leaf)
                allowed = isinstance(resolved, StringLiteral) or (
                    isinstance(resolved, MemberAccess)
                    and isinstance(resolved.object, Identifier)
                    and resolved.object.name == "timeframe")
                if isinstance(resolved, FuncCall):
                    name, namespace = self._resolve_callee(resolved.callee)
                    allowed = (namespace == "input" or (
                        namespace is None and name == "input")) and (
                            self._infer_type(resolved) == "std::string")
                if allowed:
                    candidates = [resolved]
                else:
                    computed = True
                    try:
                        # Interpret the authored leaf, not setup substitution:
                        # input defaults and first-bar values are not constants.
                        candidates = values.strings(leaf)
                    except (OpenTimeframeSet, ValueError, TypeError, KeyError,
                            ArithmeticError, RecursionError):
                        if self._infer_type(leaf) != "std::string":
                            if setup_error is not None:
                                raise setup_error
                            self._security_series_tf_refusal(
                                leaf, "the timeframe set is not closed at compile time")
                        runtime = True
                        break
                for candidate in candidates:
                    key = context_key(candidate)
                    if key not in keys:
                        keys.add(key)
                        arms.append(candidate)
                    if computed and len(arms) > MAX_SECURITY_TIMEFRAME_VALUES:
                        runtime = True
                        break
                if runtime:
                    break
            # The authored timeframe varies, whether an arm is registered
            # up front or the request runs inside another context.
            item["series_selected_timeframe"] = bool(series)
            if runtime:
                # Inventory bounds limit this optimization, not the language.
                # The authored argument is evaluated at its reached call; one
                # typed template supplies arbitrarily many runtime instances.
                item["runtime_context"] = True
                item["series_tf_sites"] = [item["sec_id"]]
                item["series_tf_local_decls"] = frozenset(local_state)
                item["series_tf_outside_decls"] = frozenset(outside_state)
                item["series_tf_state_node"] = chosen
                self._security_tf_mutable_reads = registration_reads
                continue
            original = dict(item)
            sites = []
            payload = item["expr_node"]
            if self._budget is not None and payload is not None and arms:
                # Each further timeframe evaluates the expression again.
                self._budget.expand((len(arms) - 1) * self._budget.size(payload),
                                    payload.loc, Phase.CODEGEN)
            for arm_index, leaf in enumerate(arms):
                sec_id = item["sec_id"] if arm_index == 0 else next_id
                site = item if arm_index == 0 else dict(original)
                site["sec_id"] = sec_id
                site["tf_node"] = leaf
                if isinstance(leaf, StringLiteral):
                    invalid = self._invalid_security_tf(item, leaf.value)
                    if invalid is not None:
                        # An invalid computed value owns no engine stream.
                        # Its request read stops only if that value is reached.
                        site["series_tf_invalid"] = invalid[0]
                if local_state:
                    site["series_tf_local_decls"] = frozenset(local_state)
                if outside_state:
                    site["series_tf_outside_decls"] = frozenset(outside_state)
                if local_state or outside_state:
                    site["series_tf_state_node"] = series[0]
                sites.append(sec_id)
                if arm_index:
                    site["series_tf_extra"] = True
                    extras.append(site)
                    next_id += 1
            item["series_tf_sites"] = sites
            # Inspection may follow a chart condition through substitution.
            # Expanded streams register only their leaves, so none of those
            # transient reads belongs to the first-bar registration replay.
            self._security_tf_mutable_reads = registration_reads
        self._security_calls.extend(extras)
        self._promote_nested_runtime_requests()
        self._instance_inner_requests()

    def _requests_in(self, roots) -> list[dict]:
        """The requests that a calculation of ``roots`` makes."""
        found: dict[int, dict] = {}
        for node in self._nodes_behind(roots):
            request = self._security_call_for_request(node) if _request_name(node) else None
            if request is not None and not request.get("dead"):
                found[request["sec_id"]] = request
        return list(found.values())

    def _nodes_behind(self, roots):
        """All that a calculation of ``roots`` runs, in the functions it calls
        and for the variables it reads too. What a request in it calculates
        belongs to that request."""
        index = self._security_tf_inventory().index
        seen: set[int] = set()
        pending = list(roots)
        while pending:
            node = pending.pop()
            if node is None or id(node) in seen:
                continue
            seen.add(id(node))
            yield node
            if isinstance(node, Identifier):
                binding = index.refs.get(id(node))
                declaration = index.decls.get(binding)
                if declaration is not None:
                    pending.append(declaration.value)
                elif binding is not None and binding[0] == "global":
                    # A name of a tuple stands for the tuple.
                    pending.append(self.ctx.global_expr_map.get(node.name))
                pending.extend(write.value for write in index.writes.get(binding, ()))
            elif isinstance(node, FuncCall):
                called = self._func_info_map.get(index.call_target(node))
                if called is not None:
                    pending.append(called.node)
            pending.extend(self._security_dependency_children(node))

    def _security_asks_chart_timeframe(self, item: dict) -> bool:
        """Whether a request is written with the timeframe of its caller."""
        from ..request_discovery import _is_timeframe_period

        timeframe = self._security_tf_inventory().index.immutable_source(item["tf_node"])
        return ((isinstance(timeframe, StringLiteral) and not timeframe.value)
                or _is_timeframe_period(timeframe))

    def _instance_inner_requests(self) -> None:
        """Calculate a request inside another one on the bars of that one.

        A request set up before the run is calculated beside the chart, bar by
        bar. Another request's expression runs as on a chart of its own symbol,
        timeframe and candles, and so must every request in it: it gets an
        evaluator that is set up where the expression runs, like one whose
        timeframe only the run finds. The chart keeps its own request beside
        it. A request of the chart's own bars runs on those, and what it asks
        is the chart's too, unless that has other candles.
        """
        calls = self._security_calls
        self._security_inner_on_chart = set()
        if len(calls) < 2:
            return
        index = self._security_tf_inventory().index
        # The chart never runs a line that a request asks for, nor makes the request in it.
        roots = [stmt for stmt in self.ctx.ast.body if not (
            isinstance(stmt, (FuncDef, MethodDef))
            or REQUESTED_LINE_ANNOTATION in (stmt.annotations or {})
            and any(map(_request_name, _calls_in(index, [stmt]))))]
        roots.extend(pragma.expr_node for pragma in self.ctx.pf_trace_pragmas or ())
        outers: list[dict] = []
        pending = self._requests_in(roots)
        while pending:
            request = pending.pop()
            if request.get("read_by_chart"):
                continue
            inner_requests = self._requests_of(request)
            own_candles = all(inner["candles"][0] == PLAIN_CANDLES for inner in inner_requests)
            # The timeframes and the candles it can have.
            for site in calls:
                if (site["expr_node"] is not request["expr_node"]
                        or bool(site.get("is_lower_tf_array")) != bool(request.get("is_lower_tf_array"))):
                    continue
                site["read_by_chart"] = True
                if (own_candles and not (site.get("runtime_context") or site.get("heikinashi")
                                         or self._security_has_feed(site))
                        and self._security_asks_chart_timeframe(site)):
                    pending.extend(inner_requests)
                else:
                    outers.append(site)
        while outers:
            outer = outers.pop()
            if outer.get("own_inner_requests"):
                continue
            outer["own_inner_requests"] = True
            for inner in self._requests_of(outer):
                outers.extend(self._security_requests_inside(outer, inner))
        # A body that asks for one can now run on the requested bar.
        self._security_body_expression_cache = {}
        self._security_global_value_cache = {}

    def _security_warn_inner_on_chart(self, request: dict) -> None:
        """Warn once of a request inside another one that the chart's stands for,
        where TradingView's does not (``_security_inherits``)."""
        if (request["sec_id"] in self._security_inner_on_chart
                or not self._security_inherits(request)):
            return
        self._security_inner_on_chart.add(request["sec_id"])
        self._codegen_warning(
            request["expr_node"],
            "A request inside another request is calculated as on the chart, because it "
            "cannot run on the bars of the outer request, where TradingView evaluates it.",
            "Write it as a request of its own, outside the other one, with its symbol and "
            "timeframe.")

    def _security_check_chart_variables(self, root, args: tuple, chart: set[int]) -> None:
        """Where the visitor reads a variable of ``root`` on the chart's bar, a
        request that gives its value is the chart's too: warn of it. Where a loop
        around the outer request changes the variable, TradingView has one value
        in every pass, which the requested bar works out (recorded). The chart's
        is another one, so ``settle_chart_turns`` refuses the script. An object
        that a request gives is refused: nothing else reads one there."""
        sec_id, mutable_names, bindings = args[0], args[4] or (), args[5] or ()
        outer = self._security_calls[sec_id]
        if not outer.get("own_inner_requests"):
            return
        index, in_loops = self._security_tf_inventory().index, None
        pending = [root]
        while pending:
            node = pending.pop()
            pending.extend(self._security_dependency_children(node))
            if (not isinstance(node, Identifier) or node.name in mutable_names
                    or not self._security_identifier_is_global_binding(node)
                    or id(node) not in chart
                    and self._security_fallback_owns(node, bindings, sec_id)):
                continue
            for request in self._requests_in((node,)):
                if OBJECT_PARTS_ANNOTATION in (request["expr_node"].annotations or {}):
                    self._codegen_error(
                        node, f"the payload reads '{node.name}' on the chart's bar")
                self._security_warn_inner_on_chart(request)
                if in_loops is None:
                    in_loops = set().union(*(
                        changed_in_loops(index, call)
                        for calls in index.requests.values() for call in calls
                        if _request_payload(call) is outer["expr_node"]))
                if index.refs.get(id(node)) in in_loops and not outer.get("dead"):
                    self.left_on_chart[request_place(outer.get("loc")), node.name] = (
                        outer, node.name)

    @staticmethod
    def _security_has_feed(item: dict) -> bool:
        """Whether a request can read bars of another symbol than the chart's."""
        return bool(item.get("foreign") and not item.get("chart_only"))

    @staticmethod
    def _security_holds_doubles(item: dict) -> bool:
        """Whether the whole numbers in a tuple are doubles in the request: in
        one that names another symbol itself."""
        return bool(item.get("foreign") and item.get("other_symbol", True))

    def _security_inherits(self, request: dict) -> bool:
        """Whether ``request``, inside another one, has the symbol, timeframe and
        candles of that one where it names none. With ``dynamic_requests = false``
        it has the chart's: TradingView evaluates each call on its own then. An
        array of lower bars has those of the outer one's bar all the same (recorded)."""
        return (self._security_tf_inventory().index.dynamic_requests
                or bool(request.get("is_lower_tf_array")))

    def _security_inner_bars(self, outer: dict, request: dict) -> tuple[frozenset[str], bool]:
        """The candles ``request`` can ask for where ``outer`` makes it, and
        whether its symbol can be another one than the chart's. The outer
        symbol is its own there (``_security_inherits``)."""
        inherits = self._security_inherits(request)
        other_symbol = request.setdefault("other_symbol", bool(request.get("foreign")))
        return (request["candles"][inherits and bool(outer.get("heikinashi"))],
                not request.get("chart_only")
                and (other_symbol or inherits and self._security_has_feed(outer)))

    def _security_requests_inside(self, outer: dict, request: dict) -> list[dict]:
        """``request`` as ``outer`` makes it, one for each of its candles."""
        candles, feed = self._security_inner_bars(outer, request)
        made = [self._security_request_inside(request, one, feed) for one in sorted(candles)]
        for one in made:
            one.setdefault("asked_by", []).append(outer["sec_id"])
        if len(made) > 1:
            # The id names one of the two where it is read.
            candle, plain = made
            plain["heikinashi_stream"] = candle["sec_id"]
        return made

    def _security_request_inside(self, request: dict, candles: str, feed: bool) -> dict:
        """``request`` as others make it on bars of these ``candles``, and of
        another symbol where it can have a ``feed``: itself where nothing else
        reads it, else a copy."""
        places = request.setdefault("inside", {})
        if (candles, feed) in places:
            return self._security_calls[places[candles, feed]]
        heikinashi = candles in HEIKINASHI_CANDLES
        alone = request.get("heikinashi_stream") is None
        if (request.get("runtime_context") and alone
                and bool(request["heikinashi"]) == heikinashi
                and self._security_has_feed(request) == feed):
            # It is set up wherever a line reaches it.
            places[candles, feed] = request["sec_id"]
            return request
        inside = request
        if (request.get("read_by_chart") or places or request.get("runtime_context")
                or not alone):
            inside = {**request, "sec_id": len(self._security_calls), "series_tf_extra": True}
            for name in ("own_inner_requests", "inside", "asked_by", "read_by_chart", "beside_plain"):
                inside.pop(name, None)
            self._security_calls.append(inside)
        places[candles, feed] = inside["sec_id"]
        inside.update(heikinashi=heikinashi, candles_chosen=False, heikinashi_stream=None,
                      foreign=feed or bool(request.get("chart_only")))
        inside["inner_request"] = inside["runtime_context"] = True
        inside["series_tf_sites"] = [inside["sec_id"]]
        inside.setdefault("series_tf_state_node", request["tf_node"])
        inside.pop("series_tf_invalid", None)
        # The list of the feeds a run needs still names a fixed timeframe that
        # reaches the request through a function.
        reads, self._security_tf_mutable_reads = self._security_tf_mutable_reads, set()
        self._security_tf_request = dict(request)
        try:
            fixed = self._resolve_security_tf(request["tf_node"])
        except CompileError as error:
            if getattr(error, "limit", False):
                raise
            fixed = None
        written_again, self._security_tf_mutable_reads = self._security_tf_mutable_reads, reads
        if not (fixed is None or fixed[0] or written_again or self._security_inherits(request)):
            # A variable that lines write again has its own text at each request.
            # An evaluator reads script_tf_ as its own timeframe.
            inside["chart_timeframe"] = self._runtime_security_cpp(
                fixed[1] or "script_tf_", {"script_tf_": "main_period()"})
        if fixed is not None and fixed[0] is not None:
            inside["tf_node"] = StringLiteral(value=fixed[0], loc=request["tf_node"].loc)
        return inside

    def _security_inner_request(self, sec_id: int, node) -> dict | None:
        """The request that ``node`` makes inside request ``sec_id`` with an
        evaluator of its own there, the one on plain candles where its id
        chooses. None where it reads the chart's."""
        request = self._runtime_security_call_for_request(node)
        if request is None:
            return None
        outer = self._security_calls[sec_id]
        if outer.get("own_inner_requests") and request.get("inside"):
            candles, feed = self._security_inner_bars(outer, request)
            return self._security_calls[request["inside"][max(candles), feed]]
        return request if request.get("runtime_context") else None

    def _promote_nested_runtime_requests(self) -> None:
        """A request evaluated inside a runtime instance uses its parent's key.

        This is a dependency walk over payloads and helper definitions, not an
        inventory of possible argument strings.
        """
        pending = [item for item in self._security_calls if item.get("runtime_context")]
        seen = set()
        while pending:
            item = pending.pop()
            if item["sec_id"] in seen:
                continue
            seen.add(item["sec_id"])
            roots = [item["expr_node"]]
            visited_helpers = set()
            while roots:
                for node, _depth in iter_ast_nodes(roots.pop()):
                    if not isinstance(node, FuncCall):
                        continue
                    nested = self._runtime_security_call_for_request(node)
                    # The chart goes on reading another symbol's feed as it did
                    # (``_security_request_inside``).
                    if (nested is not None and nested is not item
                            and not self._security_has_feed(nested)):
                        nested["runtime_context"] = True
                        nested["series_tf_sites"] = [nested["sec_id"]]
                        nested.setdefault("series_tf_state_node", nested["tf_node"])
                        pending.append(nested)
                    name = self._security_user_call_key(node)
                    info = self._func_info_map.get(name)
                    if info is not None and info.node is not None and name not in visited_helpers:
                        visited_helpers.add(name)
                        roots.append(info.node)
        if seen:
            # Ownership changed from chart/static calls to nested templates.
            self._security_body_expression_cache = {}
            self._security_global_value_cache = {}

    def _runtime_security_call_for_request(self, node):
        return self._security_call_for_request(node) if _request_name(node) else None

    @staticmethod
    def _runtime_security_cpp(text: str, replacements: dict[str, str]) -> str:
        """Rewrite identifier tokens, preserving C++ literals and comments."""
        tokens = re.compile(
            r'//[^\n]*|/\*.*?\*/|' + _SECURITY_CPP_LITERALS.pattern
            + r'|\bthis\s*->\s*[A-Za-z_][A-Za-z_0-9]*|[A-Za-z_][A-Za-z_0-9]*',
            re.DOTALL)
        def rewrite(match):
            token = match.group()
            member = re.sub(r"^this\s*->\s*", "", token)
            if member == token:
                previous = match.start()
                while previous and text[previous - 1].isspace():
                    previous -= 1
                if (text[max(0, previous - 1):previous] == "."
                        or text[max(0, previous - 2):previous] in ("->", "::")):
                    return token
            return replacements.get(member, token)
        return tokens.sub(rewrite, text)

    def _runtime_security_member_names(self, sec_id: int) -> list[str]:
        item = self._security_calls[sec_id]
        info = self._security_eval_info[sec_id]
        owned = set(self._security_helper_stores.values())
        if item.get("is_lower_tf_array"):
            owned.add(f"_req_sec_lower_tf_{sec_id}")
        elif item.get("returns_tuple") and isinstance(item["expr_node"], TupleLiteral):
            owned.update(f"_req_sec_{sec_id}_{i}" for i in range(item["tuple_size"]))
        else:
            owned.add(f"_req_sec_{sec_id}")
        owned.update(
            self._security_ohlc_hist_series_cpp(sec_id, field)
            for field in self._security_ohlc_hist_fields_by_sec.get(sec_id, ()))
        owned.update(self._security_ta_hist_series_names(sec_id))
        owned.update(self._security_expr_hist_series_names(sec_id))
        owned.update(self._security_sparse_clock_members(sec_id))
        owned.update(self._security_owned_ta_clock_members(sec_id))
        owned.update(cell.member for cell in self._security_arg_histories.get(sec_id, {}).values())
        if sec_id in self._security_bar_index_secs:
            owned.add(self._security_bar_index_member(sec_id))
        owned.update(self._security_candle_members(sec_id))
        for name in info.get("mutable_globals", ()):
            owned.add(self._security_state_name(sec_id, name))
            variable = self._global_mutable_infos.get(name)
            if variable is not None and getattr(variable, "is_var", False):
                owned.add(self._security_init_flag_name(sec_id, name))
        for variants in (info.get("ta_variants") or {}).values():
            owned.update(variant["member_name"] for variant in variants)
        names = [saved for _ran, saved in self._security_loop_states.get(sec_id, {}).values()]
        names.extend(self._security_open_samples.get(sec_id, ()))
        names.extend(self._security_array_vars.get(sec_id, ()))
        for declaration in self._runtime_security_declarations:
            name = self._script_state_member_name(declaration)
            if name in owned:
                names.append(name)
        if self._random_streams.get(sec_id):
            streams = self._random_streams_member(sec_id)
            names.extend((streams, f"{streams}_saved"))
        if self._security_in_currency(sec_id):
            names.extend((f"_pf_sec_currency_{sec_id}", f"_pf_sec_rate_{sec_id}"))
        return (names + self._security_period_members(sec_id)
                + self._requested_run_member_names(sec_id))

    def _security_period_members(self, sec_id: int) -> list[str]:
        """What the timeframe.change calls of this request have seen."""
        return [member for (owner, _path), (member, _node) in self._period_members.items()
                if owner == sec_id]

    def _emit_runtime_security_templates(self, lines: list[str]) -> None:
        """Emit concrete state types after their prototype member declarations.

        Prototypes are immutable seeds reset by the ordinary lifecycle. Every
        instance owns its Series, TA objects, tuple fields and helper maps.
        """
        for item in self._security_calls:
            if not item.get("runtime_context"):
                continue
            sec_id = item["sec_id"]
            names = self._runtime_security_member_names(sec_id)
            lines.extend((
                f"    struct _RuntimeSec{sec_id} : pineforge::RuntimeContextEvaluator {{",
                "        GeneratedStrategy* owner;",
                "        pineforge::source::PineRuntimeSecurityCursor cursor;",
                "        bool slot_is_new(int) const noexcept { return cursor.slot_new; }",
                "        int lower_sub_bar(int) const noexcept { return cursor.sub_bar_index; }",
            ))
            for name in names:
                lines.append(f"        decltype(GeneratedStrategy::{name}) {name};")
            # The engine reads the chart's own rows where no symbol is named.
            feed = self._security_foreign(sec_id)
            symbol = "const std::string& _pf_symbol, " if feed else ""
            context = "_pf_symbol, tf" if feed else "tf"
            # Only a request that states calc_bars_count hands one on. The
            # cursor of another symbol takes it behind its flag for an invalid one.
            counted = self._security_eval_info[sec_id]["count_expr"] is not None
            count = (", false, count" if feed else ", count") if counted else ""
            copied = [f"{name}(owner_value->{name})"
                      for name in names if not name.startswith("_security_helper_series")]
            initializers = ["owner(owner_value)",
                            f"cursor(owner_value->make_runtime_security_cursor({context}, "
                            f"lookahead, gaps, lower, heikinashi{count}))", *copied]
            lines.append(
                f"        _RuntimeSec{sec_id}(GeneratedStrategy* owner_value, {symbol}"
                "const std::string& tf, bool lookahead, bool gaps, bool lower, bool heikinashi"
                + (", double count)" if counted else ")"))
            initializer = "            : " + ", ".join(initializers)
            if item.get("series_selected_timeframe"):
                lines.extend((
                    initializer + " {",
                    "            cursor.series_selected_timeframe = true;",
                    "        }",
                ))
            else:
                lines.append(initializer + " {}")
            lines.extend(saved_request_lines(self, sec_id, names, copied))
            lines.extend((
                "        void consume(pineforge::RuntimeContextService&, pineforge::RuntimeContextHandle,",
                "                     const pineforge::RuntimeContextEvent& event) override {",
                f"            owner->_runtime_feed_{sec_id}(*this, event);",
                "        }",
                "        void observe_owned_storage(pineforge::OwnedStorage& out) const noexcept override {",
                "            out.metadata(sizeof(*this));",
                "            pineforge::observe_owned_members(out, cursor.timeframe, cursor.chart_timeframe,",
                "                cursor.timezone, cursor.session, cursor.aggregator);",
            ))
            # Walk every declared instance member, including aggregate result
            # fields and helper maps. Hooks add external ownership only; the
            # containing object above already covers their inline storage.
            # An engine type without a public hook marks the observation
            # incomplete rather than pretending its storage is zero. The
            # exception of a missing rate belongs to no request alone.
            for name in names:
                if name != f"_pf_sec_rate_{sec_id}":
                    lines.append(f"            pineforge::observe_owned_storage(out, {name});")
            lines.extend((
                "        }",
                "        std::uint64_t storage_bytes() const noexcept override {",
                "            pineforge::OwnedStorage out;",
                "            observe_owned_storage(out);",
                "            return out.usage().storage_bytes();",
                "        }",
                "    };",
            ))

    def _lower_tf_element_cpp_type(self, payload, kind) -> str:
        """Match the accumulator and each intrabar write to the chart array.
        ``kind`` is the kind of ``payload`` as the analyzer read it."""
        if ("lower_tf", id(payload)) in self._array_widths.wide:
            return "int64_t"
        inferred = self._infer_cpp_type_for_security_elem(payload)
        return (inferred if inferred in ("int", "bool", "std::string")
                else requested_value(kind).cpp)

    def _lower_tf_storage_cpp_type(self, payload, kind) -> str:
        """The storage of these elements in the accumulator."""
        cpp_type = self._lower_tf_element_cpp_type(payload, kind)
        if cpp_type in NA_PRESERVING_INT_TYPES:
            spec = TypeSpec.primitive("int" if cpp_type == "int" else "int64")
            return self._element_cpp_type(spec)
        return cpp_type

    def _lower_tf_tuple_cpp_types(self, element_types) -> list[str]:
        return [
            self._element_cpp_type(TypeSpec.primitive("int64")) if item == PineType.INT
            else requested_value(item).cpp
            for item in element_types
        ]

    @staticmethod
    def _lower_tf_clear_cpp(item: dict) -> str:
        name = f"_req_sec_lower_tf_{item['sec_id']}"
        if item.get("returns_tuple"):
            return (
                "std::apply([](auto&... _pf_arrays) { "
                f"(_pf_arrays.clear(), ...); }}, {name});"
            )
        return f"{name}.clear();"

    def _runtime_security_result(self, item: dict, prefix: str) -> str:
        sec_id = item["sec_id"]
        if item.get("is_lower_tf_array"):
            return f"{prefix}_req_sec_lower_tf_{sec_id}"
        # Literal tuples have one member per element. A helper tuple or
        # TA result owns the aggregate member that its evaluator assigns
        # and clear_security resets; select that value without rebuilding
        # it from element members that were never declared.
        if item.get("returns_tuple") and isinstance(item["expr_node"], TupleLiteral):
            return "std::make_tuple(" + ", ".join(
                f"{prefix}_req_sec_{sec_id}_{i}" for i in range(item["tuple_size"])) + ")"
        return f"{prefix}_req_sec_{sec_id}"

    def _request_value_cpp(self, item: dict) -> str:
        """The C++ in which the chart reads what ``item`` gives. A request holds
        its value until the next one, with what the chart changed in it. One of
        a finer timeframe has new arrays on every bar."""
        value = self._runtime_security_result(item, "")
        if not item.get("is_lower_tf_array"):
            return value
        own, sec_id = self._own_arrays(value), item["sec_id"]
        if item.get("returns_tuple") or self._ignores_larger_timeframe(sec_id) is None:
            # The arrays of a tuple are empty where the timeframe is too large.
            return own
        array = f"decltype({value})"
        array_id = f"_PFArrayHistoryValue<{array}>"
        # From a const array it takes a copy: the request empties its own on the next bar.
        return (f"(_pf_sec_larger_{sec_id} ? {array_id}{{}} : "
                f"{array_id}(static_cast<const {array}&>({own})))")

    def _ignores_larger_timeframe(self, sec_id: int) -> str | None:
        """C++ of the request's ``ignore_invalid_timeframe``: its array can be na.
        None where too large a timeframe stops the run."""
        if self._security_calls[sec_id].get("ignore_timeframe_node") is None:
            return None
        return self._security_eval_info[sec_id]["ignore_timeframe_expr"]

    def _larger_timeframe_cpp(self, sec_id: int, timeframe: str) -> str:
        """Whether that array is na: the host compares with the bar that asks."""
        ignore = self._ignores_larger_timeframe(sec_id)
        # In full: a script may use the member's name.
        larger = f"!pineforge::source::PineStrategyHost::lower_timeframe_fits({timeframe})"
        return larger if ignore == "true" else f"{ignore} && {larger}"

    def _request_as_read(self, node: FuncCall, item: dict, value: str) -> str:
        """``value``, what the request ``node`` gives, with the number types
        that its readers expect."""
        if not item["is_lower_tf_array"]:
            return self._request_parts_in_doubles(item, value)
        if (id(node) in self._array_widths.converted_requests
                and not self._element_is_double(TypeSpec.primitive("int64"))):
            if self._ignores_larger_timeframe(item["sec_id"]) is None:
                return int64_array(value)
            return ("[](const auto& _pf_id) -> _PFArrayHistoryValue<std::vector<int64_t>> { "
                    f"if (is_na(_pf_id)) return {{}}; return {int64_array('_pf_id.get()')}; "
                    f"}}({value})")
        return value

    def _request_part_given(self, sec_id: int, index: int, value: str) -> str:
        """``value`` as a request gives it to the chart for part ``index`` of a
        written tuple, or for a value by itself, its part 0. The requested bars
        keep a point, a map or a matrix of their own, which nothing that the
        chart writes reaches."""
        if index in self._value_numbers(self._security_calls[sec_id]):
            return "static_cast<double>(++_pf_values_given_)"
        cpp_type = self._request_part_cpp_types.get((sec_id, index))
        if self._points_have_names and cpp_type == "ChartPoint":
            return f"this->_pf_points_.copy({value})"
        if self._is_nullable_collection_cpp_type(cpp_type):
            return ("[](auto _pf_v) { return _pf_v.is_na() ? _pf_v : _pf_v.copy(); }"
                    f"({value})")
        return value

    @staticmethod
    def _value_numbers(item: dict) -> list[int]:
        """The parts by which the chart tells one value of the request ``item`` from the
        next one (``request_objects``). All requests count in one member, so a request in a
        loop gives no two of its symbols or timeframes the same number."""
        notes = getattr(item["expr_node"], "annotations", None) or {}
        return [place for place, kind in notes.get(OBJECT_PARTS_ANNOTATION, {}).items()
                if kind == VALUE_NUMBER]

    def _emit_runtime_security_evaluator(self, item: dict, lines: list[str]) -> None:
        sec_id = item["sec_id"]
        body = []
        self._emit_security_evaluator_requested(item, body)
        names = self._runtime_security_member_names(sec_id)
        replacements = {name: f"_pf_state.{name}" for name in names}
        replacements["security_series_slot_is_new"] = "_pf_state.slot_is_new"
        replacements["security_lower_tf_sub_bar_index"] = "_pf_state.lower_sub_bar"
        expected = self._security_evaluator_opening(sec_id)
        if body[:len(expected)] != expected:
            raise AssertionError("unexpected runtime evaluator declaration")
        body[:len(expected)] = self._security_evaluator_opening(
            sec_id, f"_RuntimeSec{sec_id}& _pf_state, ")
        text = self._runtime_security_cpp("\n".join(body), replacements)
        lines.extend(text.splitlines())
        lines.extend((
            f"    void _runtime_feed_{sec_id}(_RuntimeSec{sec_id}& state,",
            "                             const pineforge::RuntimeContextEvent& event) {",
            "        state.cursor.feed(event, [&](const Bar& bar, bool complete) {",
            "            pineforge::source::PineRuntimeSecurityScope scope(*this, state.cursor);",
            f"            _eval_security_{sec_id}("
            f"state, {self._security_requested_bar(sec_id, 'state.')}, complete);",
            "        }, [&]() {",
        ))
        for name in names:
            if name.startswith("_req_sec"):
                condition = "true" if item.get("is_lower_tf_array") else "state.cursor.gaps_on"
                lines.append(f"            if ({condition}) state.{name} = this->{name};")
        parameters = "const std::string& authored_tf, bool lookahead, bool gaps"
        if item.get("foreign"):
            parameters = f"const std::string& _pf_text, {parameters}, bool _pf_ignore"
        arguments, context = 'std::to_string(tf.size()) + ":" + tf', "tf"
        if self._security_foreign(sec_id):
            arguments = f'std::to_string(_pf_symbol.size()) + ":" + _pf_symbol + ":" + {arguments}'
            context = "_pf_symbol, tf"
        converted = self._security_in_currency(sec_id)
        rate, rates = self._runtime_rate_members(item)
        if converted:
            parameters += ", const std::string& _pf_wanted"
            arguments += ' + ":" + std::to_string(_pf_wanted.size()) + ":" + _pf_wanted'
        result_type = "decltype(" + self._runtime_security_result(
            item, f"std::declval<_RuntimeSec{sec_id}&>().") + ")"
        ignores = self._ignores_larger_timeframe(sec_id) is not None
        if ignores and not item.get("returns_tuple"):
            result_type = f"_PFArrayHistoryValue<{result_type}>"
        lines.extend((
            "        });",
            "    }",
            f"    {result_type} _runtime_request_{sec_id}({parameters}) {{",
            *(("        const _PFOutside _pf_outside(*this);",) if self._lines_ask else ()),
            # Each instance says for itself whether one of its bars had no rate.
            *((f"        {rate} = nullptr;",) if converted else ()),
        ))
        if ignores:
            # No bars are asked for, so none of a symbol can be missing.
            flag = (f"_pf_sec_missing_{self._security_flags_of(item)['sec_id']} = false; "
                    if item.get("foreign") else "")
            lines.append(f"        if ({self._larger_timeframe_cpp(sec_id, 'authored_tf')}) "
                         f"{{ {flag}return {{}}; }}")
        instance_resets = self._emit_ta_runtime_reset(lines, indent=2).get(sec_id, ())
        lower = "true" if item.get("is_lower_tf_array") else "false"
        ha = ("true" if item.get("heikinashi") and not program_forms_candles(item)
              else "false")
        if self._arrays_have_names:
            # The chart's bar goes on running: an array copied here is no name.
            lines.append(f"        {self._array_bar_cpp} _pf_array_bar{{false}};")
        lines.extend((
            "        auto& service = runtime_contexts();",
            "        const std::string tf = runtime_security_timeframe(authored_tf);",
            *(self._runtime_security_symbol(item) if item.get("foreign") else ()),
            # A new instance starts with the strategy's own members.
            *((f"        _pf_sec_currency_{sec_id} = _pf_wanted;",) if converted else ()),
            f"        const std::string arguments = {arguments}",
            "            + (lookahead ? \":1\" : \":0\") + (gaps ? \":1\" : \":0\");",
            f"        const pineforge::RuntimeContextKey key{{{sec_id}, arguments, service.active_context()}};",
            "        const auto handle = service.get_or_create(key, [&]() {",
        ))
        count = self._security_eval_info[sec_id]["count_expr"]
        factory = (f"std::make_unique<_RuntimeSec{sec_id}>(this, {context}, "
                   f"lookahead, gaps, {lower}, {ha}"
                   + (")" if count is None else f", {count})"))
        if instance_resets:
            # The new cursor exists here, before any events are replayed.
            # Input getters still resolve on the strategy that owns the factory.
            lines.append(f"            auto _pf_out = {factory};")
            bindings = {name: f"_pf_out->{name}" for name in names}
            bindings["_pf_state"] = "(*_pf_out)"
            for reset in instance_resets:
                lines.append("            " + self._runtime_security_cpp(reset, bindings))
            lines.append("            return _pf_out;")
        else:
            lines.append(f"            return {factory};")
        lines.extend((
            "        });",
            "        service.advance(handle, runtime_security_frontier());",
            f"        auto& state = dynamic_cast<_RuntimeSec{sec_id}&>(service.published(handle));",
            *((f"        {rate} = state._pf_sec_rate_{sec_id};",
               f"        if (!{rates}) {rates} = {rate};") if converted else ()),
            f"        return {self._runtime_request_given(item, 'state.')};",
            "    }",
        ))

    def _runtime_request_given(self, item: dict, prefix: str) -> str:
        """What ``_runtime_request_N`` returns. An array that can be na takes a copy
        from a const one: the request empties its own on the next bar."""
        result = self._runtime_security_result(item, prefix)
        return (result if self._ignores_larger_timeframe(item["sec_id"]) is None
                else f"std::as_const({result})")

    def _security_flags_of(self, item: dict) -> dict:
        """The request whose flags a read of ``item`` tests: the one on the
        plain candles."""
        return next((other for other in self._security_calls
                     if other.get("heikinashi_stream") == item["sec_id"]), item)

    def _runtime_security_symbol(self, item: dict) -> list[str]:
        """The symbol ``_pf_text`` names; an empty text, which a missing one is
        here, names the chart's own, or that of the request around this one.
        One without rows in this run has no instance: the request gives na, and
        a read of it stops the run (``_request_data_missing``). So does an
        invalid symbol, which is na under ``ignore_invalid_symbol``. Another
        symbol's Heikin-Ashi candles have no rows."""
        plain = self._security_flags_of(item)
        flag = plain["sec_id"]
        feed = self._security_foreign(flag)
        inner = bool(item.get("asked_by"))
        text = "_pf_id" if inner else "_pf_text"
        named = f"_pf_symbol_feed_named({text}, tf)"
        missing = "!_pf_chart" + (f" && !{named}" if feed and not item.get("heikinashi") else "")
        lines = [
            *(("        const std::string _pf_id = _pf_text.empty() ? syminfo_.tickerid : _pf_text;",)
              if inner else ()),
            f"        const bool _pf_chart = _pf_symbol_is_chart({text});",
            f"        const bool _pf_invalid = !_pf_chart && _pf_symbol_invalid({text});",
            f"        _pf_sec_missing_{flag} = _pf_invalid ? !_pf_ignore : {missing};",
            f"        if (_pf_sec_missing_{flag}) _pf_sec_missed_{flag} = true;",
        ]
        if feed and plain is not item:
            lines.append(f"        if (!_pf_chart && !_pf_invalid && {named}) "
                         f"{self._candles_stop(plain, _OTHER_SYMBOL_CANDLES)};")
        lines.extend((
            f"        if (_pf_invalid || _pf_sec_missing_{flag})",
            f"            return {self._runtime_request_given(item, 'this->')};",
        ))
        if feed:
            # Inside another symbol's request the id at hand isn't the chart's.
            chart = "std::string()" if inner else "syminfo_.tickerid"
            lines.append(f"        const std::string _pf_symbol = _pf_chart ? {chart} : {text};")
        return lines

    def _runtime_security_call(self, item: dict, request: FuncCall, value, text) -> str:
        """The call that opens ``request`` where it is reached. ``value``
        renders an argument there, and ``text`` a named one as a string. The
        id of one that can have another symbol names the candles too
        (``_add_heikinashi_requests``)."""
        symbol, timeframe = _request_args(request)
        foreign = item.get("foreign")
        ticker_id = text("symbol", symbol) if foreign else ""
        if (frame := item.get("chart_timeframe")) is None:
            args = [text("timeframe", timeframe) if foreign else value(timeframe)]
        else:
            # As registration works it out, on the chart. An empty text is its timeframe.
            period = self._numbered_period_cpp("main_period()")
            args = [period if frame == "main_period()"
                    else f"(({frame}).empty() ? {period} : ({frame}))"]
        args.extend(value(item[key]) if item.get(key) is not None else "false"
                    for key in ("lookahead_node", "gaps_node"))
        if foreign:
            ignore = request_argument(request, "ignore_invalid_symbol")
            args.append("false" if ignore is None
                        else self._coerce_bool_expr(value(ignore), ignore))
        if self._security_in_currency(item["sec_id"]):
            args.append(text("currency", request_argument(request, "currency")))

        def call(sec_id: int, *name: str) -> str:
            return f"_runtime_request_{sec_id}(" + ", ".join((*name, *args)) + ")"

        if not foreign:
            return call(item["sec_id"])
        candles = item.get("heikinashi_stream")
        if candles is None:
            return call(item["sec_id"], self._ticker_id_symbol(ticker_id))
        # The id is worked out once: a function that it calls can keep state.
        return (f"([&]() {{ const std::string _pf_symbol = {ticker_id}; "
                "return _pf_is_heikinashi(_pf_symbol) "
                f"? {call(candles, '_pf_plain_id(_pf_symbol)')} "
                f": {call(item['sec_id'], '_pf_symbol')}; }}())")

    def _security_asked_inside(self, node: FuncCall, inside: dict, outer: dict,
                               value, text) -> str:
        """What the request ``node`` gives where ``outer`` makes it as
        ``inside`` (``_security_inner_request``). ``value`` and ``text``
        render its arguments there."""
        candles = inside.get("heikinashi_stream")
        if candles is not None and outer.get("heikinashi"):
            value, text = self._security_outer_id(node, value, text)
        asked = self._runtime_security_call(inside, node, value, text)
        if candles is not None and not inside.get("foreign"):
            asked = self._security_by_candles(node, inside, asked, value, self._runtime_security_call(
                self._security_calls[candles], node, value, text))
        if inside.get("foreign") and LOWERING_ANNOTATION not in (node.annotations or {}):
            # Only the outer request brings another symbol here: no mark at the
            # reads tells that its bars are missing (``external_requests``).
            flag = f"_pf_sec_missing_{self._security_flags_of(inside)['sec_id']}"
            asked = (f"([&]() {{ auto _pf_read = {asked}; "
                     f"if ({flag}) {request_stop(request_stop_marker(node))}; return _pf_read; }}())")
        return asked

    @staticmethod
    def _security_outer_id(node: FuncCall, value, text) -> tuple:
        """``value`` and ``text`` for a request that one of Heikin-Ashi bars
        makes with an id that chooses the candles: an empty id is the outer
        request's own."""
        symbol = _request_args(node)[0]

        def named(part, ticker_id: str) -> str:
            return ticker_id if part is not symbol else (
                "[&](const std::string& _pf_id) { return _pf_id.empty() "
                f"? _pf_heikinashi_id(syminfo_.tickerid) : _pf_id; }}({ticker_id})")

        return (lambda part, *rest: named(part, value(part, *rest)),
                lambda name, part: named(part, text(name, part)))

    def _request_text(self, item: dict, name: str, node) -> str:
        """The engine is asked for the text that ``node``, the argument
        ``name`` of a request, holds: it must be one."""
        kind = self._infer_type(node)
        if kind != "std::string" and not self._is_na_expr(node):
            function = "security_lower_tf" if item.get("is_lower_tf_array") else "security"
            self._refuse_request(item, node, "PF-E2095", {
                "function_name": f"request.{function}",
                "argument_type": public_cpp_type_name(kind),
                "parameter_type": "string", "name": name})
        return self._visit_rhs_value(node, target_cpp_type="std::string")

    def _security_series_tf_value(self, item, request: FuncCall) -> str:
        """Select by the authored chart value, preserving its lazy evaluation.

        Reading the actual argument also preserves declaration order and global
        bindings. Expanding its condition here would evaluate it twice
        when the script already bound the timeframe to a name.
        """
        from ..support_checker import PINE_TF_SUFFIXES
        tf_node = _request_args(request)[1]
        if item.get("runtime_context"):
            return self._runtime_security_call(
                item, request, self._visit_expr,
                lambda name, node: self._request_text(item, name, node))

        def result(sec_id):
            return self._request_value_cpp(self._security_calls[sec_id])

        target = "_pf_selected_tf"
        occupied = {self._safe_name(node.name) for node in self._walk_ast(self.ctx.ast)
                    if isinstance(node, (Identifier, VarDecl))}
        while target in occupied:
            target += "_"
        value = self._visit_expr(tf_node)
        lines = ["([&]() {", f"    const std::string {target} = {value};"]
        suffixes = self._cpp_string_escape("".join(PINE_TF_SUFFIXES))
        function = "security_lower_tf" if item.get("is_lower_tf_array") else "security"
        # A numeric family's finite remainder can also be na on a runtime
        # bar. Validate the actual string before result lookup, rather than
        # misclassifying "NaN" as an internal inventory failure.
        lines.extend((
            "    const auto _pf_valid_tf = [](const std::string& _pf_tf) {",
            "        if (_pf_tf.empty()) return true;",
            "        auto _pf_tf_digits = _pf_tf.size();",
            "        const char _pf_tf_suffix = _pf_tf.back();",
            "        if ((_pf_tf_suffix >= 'A' && _pf_tf_suffix <= 'Z') ||",
            "            (_pf_tf_suffix >= 'a' && _pf_tf_suffix <= 'z')) {",
            f'            if (std::string("{suffixes}").find(_pf_tf_suffix) == std::string::npos)',
            "                return false;",
            "            --_pf_tf_digits;",
            "        }",
            "        if (_pf_tf_digits == 0) return true;",
            "        bool _pf_tf_positive = false;",
            "        for (decltype(_pf_tf_digits) _pf_tf_i = 0; _pf_tf_i < _pf_tf_digits; ++_pf_tf_i) {",
            "            const char _pf_tf_digit = _pf_tf[_pf_tf_i];",
            "            if (_pf_tf_digit < '0' || _pf_tf_digit > '9') return false;",
            "            _pf_tf_positive = _pf_tf_positive || _pf_tf_digit != '0';",
            "        }",
            "        return _pf_tf_positive;",
            "    };",
            f"    if (!_pf_valid_tf({target})) {{",
            "        pine_runtime_error(std::string(\"Invalid value of the 'timeframe' argument ('\")"
            f" + {target} + \"') in the '{function}' function.\");",
            "    }",
        ))
        sites = item["series_tf_sites"]
        for sec_id in sites:
            info = self._security_eval_info[sec_id]
            tf = info["tf"]
            arm = (f'"{self._cpp_string_escape(tf)}"' if tf is not None
                   else info["tf_expr"])
            condition = f"{target} == {arm}"
            if arm == "script_tf_":
                # Missing string values denote the chart timeframe in a selection.
                # The host and either version may spell a single day, week or
                # month with or without its number.
                condition = (f"({target}.empty() || {self._numbered_period_cpp(target)} == "
                             f"{self._numbered_period_cpp(arm)})")
            invalid = info.get("series_tf_invalid")
            if invalid is not None:
                message = self._cpp_string_escape(invalid)
                lines.extend((
                    f"    if ({condition}) {{",
                    f'        pine_runtime_error(std::string("{message}"));',
                    # Retain the expression's scalar/tuple/array return type
                    # even when every inventoried value is invalid.
                    f"        return {result(sec_id)};",
                    "    }",
                ))
            else:
                lines.append(f"    if ({condition}) return {result(sec_id)};")
        lines.extend((
            '    _PF_ENGINE_INVARIANT("Requested timeframe matched no registered timeframe", std::logic_error);',
            "}())",
        ))
        return "\n".join(lines)

    def _security_by_candles(self, node: FuncCall, item: dict, plain: str, build=None,
                             beside: str | None = None) -> str:
        """``plain``, the read of a request on the chart's own candles, or the
        read of the one beside it where the id names the Heikin-Ashi candles
        (``_add_heikinashi_requests``). The id is worked out where the request
        is read, so the choice can change from bar to bar.

        Inside another request's expression, whose values ``build`` writes,
        ``beside`` is the read of the other one. Where the visitor reads the
        chart's request there, such an id stops the run."""
        stream = item.get("heikinashi_stream")
        if stream is None or item.get("foreign") and item.get("runtime_context"):
            # The latter has read its id already (``_runtime_security_call``).
            return plain
        self._ids_worked_out.add(id(node))
        symbol = _request_args(node)[0]
        frame = self._security_fallback_frame
        if build is None and frame is not None:
            sec_id, *context = frame["args"]
            build = lambda value: self._build_security_expr(sec_id, value, *context)
        if build is not None:
            stop = self._nested_heikinashi_stop(node)
            # The id decides nothing about where the expression itself runs.
            modes = self._security_requested_used, self._security_chart_read
            self._security_requested_used = False
            try:
                chosen = f"_pf_is_heikinashi({build(symbol)})"
                if beside is not None:
                    return f"({chosen} ? {beside} : {plain})"
                stop = f"if ({chosen}) {stop}"
            except CompileError as error:
                if getattr(error, "limit", False):
                    raise
            finally:
                self._security_requested_used, self._security_chart_read = modes
            return f"([&]() {{ {stop}; return {plain}; }}())"
        other = self._security_calls[stream]
        candles = (self._security_series_tf_value(other, node)
                   if other.get("series_tf_sites")
                   else self._request_value_cpp(other))
        return (f"(_pf_is_heikinashi({self._visit_expr(symbol)}) "
                f"? (_sec{stream}_require_candles(), {candles}) : {plain})")

    def _nested_heikinashi_stop(self, node: FuncCall) -> str:
        message = self._cpp_string_escape(
            "request.security: a Heikin-Ashi request inside another request's "
            "expression reads that request's Heikin-Ashi bars, which PineForge "
            "does not build")
        line = node.loc.line if node.loc else 1
        return f'_PF_UNSUPPORTED_STOP("nested_heikinashi_request", {line}, "{message}")'

    def _resolve_security_tf(self, tf_node):
        """Resolve a ``request.security`` timeframe argument to ``(tf_str, tf_expr)``.

        ``tf_str`` is a compile-time string literal value; ``tf_expr`` is a runtime
        C++ expression used at evaluator-registration time. Exactly one is non-None
        for a usable tf (both None is acceptable only as an explicit "unknown").

        Helper parameters arrive bound by ``security_contexts``. Unreachable
        requests take the chart timeframe before this step.

        A fixed text -- the literal, a constant, a helper parameter's argument
        -- is a Pine timeframe (``_refuse_invalid_security_tf``). An arm of a
        selection is not checked: the engine refuses the text the run chooses.
        """
        if isinstance(tf_node, StringLiteral):
            self._refuse_invalid_security_tf(tf_node.value, tf_node)
            return tf_node.value, None
        if (isinstance(tf_node, MemberAccess) and tf_node.member == "period"
                and ValueBindings.namespace_name(tf_node.object) == "timeframe"):
            # The chart's own period, whatever text the script reads for it.
            return None, "script_tf_"
        if isinstance(tf_node, SwitchStmt):
            # Keep diagnostics from the registration-time switch renderer
            # visible; the broad expression fallback below intentionally
            # catches ordinary unresolved expressions.
            self._check_fixed_security_tf(tf_node, set())
            return None, self._security_tf_runtime_expr(tf_node)
        if isinstance(tf_node, Identifier):
            name = tf_node.name
            binding = self.ctx.identifier_binding_nodes.get(id(tf_node))
            if (not self._security_identifier_is_global_binding(tf_node)
                    and isinstance(binding, VarDecl)
                    and isinstance(binding.value, IfStmt)
                    and not self._security_selection_has_block_arms(binding.value)
                    and any(
                        isinstance(self.ctx.identifier_binding_nodes.get(id(part)),
                                   (ForStmt, ForInStmt))
                        for selection, _ in iter_ast_nodes(binding.value)
                        if isinstance(selection, IfStmt)
                        for part, _ in iter_ast_nodes(selection.condition))):
                # A local initializer is not available at registration time,
                # but its condition still owns a chart-dependency diagnostic.
                self._check_security_tf_if_conditions(binding.value)
            own, value = self._security_tf_inventory().index.own_value(tf_node)
            if not own:
                if name in self._timeframe_period_vars:
                    return None, "script_tf_"
                if (name in self._known_vars and name not in self._input_backed_vars
                        and isinstance(self._known_vars[name], str)):
                    self._refuse_invalid_security_tf(self._known_vars[name], tf_node)
                    return self._known_vars[name], None
                if name in self._input_backed_vars and name in self._input_var_to_call:
                    return None, self._visit_expr(self._input_var_to_call[name])
                value = (getattr(self.ctx, "global_expr_map", {}) or {}).get(name)
            if value is not None:
                resolving = {id(value) if own else name}
                try:
                    self._check_fixed_security_tf(value, resolving)
                    expanded = self._security_tf_runtime_expr(value, resolving=resolving)
                except CompileError:
                    raise
                except Exception:
                    # Only the bars keep such a read, as the past of a call.
                    self._security_tf_unresolved(tf_node, f"timeframe '{name}'")
                if expanded is not None:
                    return None, expanded
            in_script = self._security_identifier_is_global_binding(tf_node)
            if name in self._global_mutable_infos and in_script:
                self._security_tf_mutable_reads.add(name)
            # class-scope resolvable (global / input member)?
            if (in_script or not own) and self._ident_is_resolvable(name):
                try:
                    return None, self._visit_expr(tf_node)
                except Exception:
                    pass
            self._security_tf_unresolved(tf_node, f"timeframe '{name}'")
        # any other expression — visit if it resolves at class scope
        try:
            self._check_fixed_security_tf(tf_node, set())
            expanded = self._security_tf_runtime_expr(tf_node)
            return None, expanded if expanded is not None else self._visit_expr(tf_node)
        except CompileError:
            raise
        except Exception:
            self._security_tf_unresolved(tf_node, "timeframe expression")

    def _invalid_security_tf(self, item, value: str | None) -> tuple[str, str] | None:
        """The support checker's message and hint for a timeframe text of
        ``item`` that is no timeframe (``invalid_tf_literal``), else None. An
        empty text is the chart's timeframe."""
        from ..support_checker import invalid_tf_literal
        label = ("request.security_lower_tf" if item.get("is_lower_tf_array")
                 else "request.security")
        return invalid_tf_literal(value, label) if value else None

    def _refuse_invalid_security_tf(self, value: str | None, node) -> None:
        """Answer the fixed timeframe text of the request being resolved when
        it is no timeframe. Where every run makes the request, the text is
        refused as the support checker refuses it in the call. A request that
        a run can pass by registers no stream: the run that makes it stops
        there (``_security_series_tf_value``)."""
        item = self._security_tf_request
        invalid = self._invalid_security_tf(item, value)
        if invalid is None:
            return
        message, hint = invalid
        if self._every_run_makes_request(item):
            self._codegen_error(node, message, hint=hint)
        item["series_tf_invalid"] = message
        item["series_tf_sites"] = [item["sec_id"]]

    def _every_run_makes_request(self, item) -> bool:
        """No branch, loop body or short-circuited operand lets a run pass the
        request by. ``dynamic_requests = false`` makes every request before the
        first bar."""
        index = self._security_tf_inventory().index
        if not index.dynamic_requests:
            return True
        if self._security_every_run is None:
            self._security_every_run = {
                id(_request_payload(call)) for call in index.calls_every_run_makes()
                if _request_name(call)}
        return id(item["expr_node"]) in self._security_every_run

    def _check_fixed_security_tf(self, node, resolving: set[str]) -> None:
        """Check a timeframe that is one text in every run, however it is
        written, after expanding globals and arm-local lets."""
        value = self._substitute_tf_input_reads(node, resolving)
        while (isinstance(value, FuncCall) and isinstance(value.callee, Identifier)
               and value.callee.name == "string" and len(value.args) == 1):
            # bind_builtin_keywords puts string(x=...) in the same slot.
            value = value.args[0]
        self._refuse_invalid_security_tf(setup_text(self, value), value)

    def _security_tf_literal(self, tf: str) -> str:
        """A timeframe string as the C++ string literal registration and the
        evaluator's ``timeframe.*`` reads spell it."""
        return f'"{self._cpp_string_escape(tf)}"'

    def _security_tf_inventory(self):
        """Reuse the timeframe inventory even when series expansion was skipped."""
        inventory = getattr(self, "_security_tf_values", None)
        if inventory is None:
            from .timeframe_values import TimeframeValues

            inventory = self._security_tf_values = TimeframeValues(self)
        return inventory

    def _security_merge_value(self, node, family, error_code):
        """Return the registration value, or leave a simple setting at its call."""
        if node is None:
            return None
        from ..security_contexts import resolve_barmerge_value
        on, off = f"{family}_on", f"{family}_off"
        index = self._security_tf_inventory().index
        value = resolve_barmerge_value(index, node, on, off)
        if self._security_tf_request.get("opened"):
            # A method's caller may now be known, but an opened request
            # evaluates the selection in its own scope, not at registration.
            if isinstance(value, Ternary) and index.depends_on_scope(node):
                return None
            if value is None and index.simple_merge_members(node, family):
                return None
        # A member of an object bound to a declaration or parameter is a field
        # read at run time, not an unproven merge constant.
        field_read = (isinstance(node, MemberAccess) and isinstance(node.object, Identifier)
                      and ValueBindings.has_value_binding(node.object))
        if value is None and not field_read:
            from ..diagnostic_codes import render_diagnostic
            self._codegen_error(node, *render_diagnostic(error_code, {}))
        return value

    def _security_barmerge_expr(self, value, node, family) -> str | None:
        if value is None or node is None:
            return None
        # Registration evaluates the resolved selection whenever a condition
        # survives the proof, also when its arms name one constant.
        from ..security_contexts import resolve_barmerge_selection
        selection = resolve_barmerge_selection(
            self._security_tf_inventory().index, node, f"{family}_on", f"{family}_off")
        if selection is None or isinstance(selection, MemberAccess):
            return None
        if self._budget is not None:
            # The names it is made of are written out, once for each read.
            self._budget.expand(self._budget.size(selection, keep=False), node.loc, Phase.CODEGEN)
        return f"static_cast<bool>({self._security_tf_runtime_expr(selection)})"

    def _security_count_expr(self, item) -> str | None:
        """The request's calc_bars_count as registration computes it, None without one."""
        node = item.get("count_node")
        if node is None or item.get("dead"):
            return None
        index = self._security_tf_inventory().index
        value = index.immutable_source(node)
        value = None if value is None else index.with_values(value)
        if value is None or not index.registers_timeframe(value):
            from ..diagnostic_codes import render_diagnostic
            self._codegen_error(node, *render_diagnostic("PF-E3079", {
                "request_name": "security_lower_tf" if item.get("is_lower_tf_array") else "security",
                "expr": "calc_bars_count",
            }))
        count = self._security_tf_runtime_expr(value)
        if not (self._emitted_value_is_double(value)
                or self._can_be(self._MISSING | self._INFINITE, value, None)):
            return count
        # A count that turns out to be missing is no number, as a written na is
        # none: the request reads every bar.
        return (f"[&](){{ auto _pf_v = ({self._coerce_int_slot(count, value, 'int')}); "
                "return is_na(_pf_v) ? std::numeric_limits<int>::max() : _pf_v; }()")

    def _security_ignore_timeframe_expr(self, item) -> str | None:
        """The request's ``ignore_invalid_timeframe`` as registration computes it,
        None where its array cannot be na. Several arrays never are, unless they are the
        parts of one object (``ONE_ARRAY_ANNOTATION``), and a value that only the run
        knows is not followed: too large a timeframe stops the run then, and a warning
        says so."""
        node = item.get("ignore_timeframe_node")
        if node is None:
            return None
        if item.get("dead"):
            return "false"
        one_array = (not item["returns_tuple"]
                     or ONE_ARRAY_ANNOTATION in (node.annotations or {}))
        if one_array:
            index = self._security_tf_inventory().index
            value = index.immutable_source(node)
            if isinstance(value, BoolLiteral):
                return "true" if value.value else "false"
            if value is not None and index.registers_timeframe(value):
                return f"static_cast<bool>({self._security_tf_runtime_expr(value)})"
        place = request_place(node.loc)
        if place not in self._security_unused_arguments:
            from ..support_checker import unused_request_argument

            self._security_unused_arguments.add(place)
            self._codegen_warning(node, *unused_request_argument(
                "security_lower_tf", "ignore_invalid_timeframe"))
        return "false" if one_array else None

    def _security_tf_unresolved(self, tf_node, what: str) -> None:
        """Refuse a request.security timeframe registration cannot compute."""
        self._codegen_error(
            tf_node,
            f"request.security {what} cannot be resolved before the first bar: "
            "PineForge registers every requested timeframe before the script "
            "runs.",
            hint=(
                "Pass a literal, an input or a global to the helper that holds "
                "request.security."
            ),
        )

    def _security_tf_runtime_expr(self, node, resolving: set[str] | None = None) -> str | None:
        """Render a request.security timeframe expression for registration time.

        Security evaluators are registered before ``on_bar()`` initializes global
        variables, so input-backed aliases such as ``tf = useChart ? timeframe.period
        : inputTf`` must be expanded to their source expression with direct
        ``get_input_*`` reads. Emitting the member name would register with its
        default-constructed value (usually an empty string).

        Delegates to :meth:`_substitute_tf_input_reads`, which rewrites the
        input-derived *leaves* of the expression tree — including leaves buried
        inside a ternary CONDITION or any BinOp / UnaryOp / FuncCall — and then
        renders the substituted tree through the normal expression visitor.
        """
        if node is None:
            return None
        if self._security_selection_has_block_arms(node):
            substituted = self._substitute_tf_input_reads(node, resolving or set())
            if isinstance(substituted, IfStmt):
                return self._security_tf_if_runtime_expr(substituted)

            def scalar_arm(body):
                expr = self._security_selection_arm_expr(body, substituted)
                return [ExprStmt(expr=expr, loc=expr.loc)]

            substituted = replace(
                substituted,
                cases=[(case, scalar_arm(body)) for case, body in substituted.cases],
                default_body=scalar_arm(substituted.default_body)
                if substituted.default_body else [],
            )
            return self._security_tf_switch_runtime_expr(substituted, resolving or set())
        if isinstance(node, SwitchStmt):
            return self._security_tf_switch_runtime_expr(node, resolving or set())
        if isinstance(node, IfStmt):
            self._check_security_tf_if_conditions(node)
        substituted = self._substitute_tf_input_reads(node, resolving or set())
        for n in self._security_tf_locals(substituted):
            if not self._security_identifier_is_global_binding(n):
                # Written out, it would be the script's variable of its name.
                self._security_tf_unresolved(n, f"timeframe '{n.name}'")
        return setup_cpp(self, substituted)

    def _check_security_tf_if_conditions(self, node: IfStmt) -> None:
        from ..diagnostic_codes import render_diagnostic
        from ..pine_spelling import expr_start

        # Keep the authored condition for the first-token diagnostic span.
        for selection, _depth in iter_ast_nodes(node):
            if (isinstance(selection, IfStmt)
                    and self._security_tf_expr_is_per_bar(selection.condition)):
                message, hint = render_diagnostic("PF-E3110", {})
                self._codegen_error(
                    expr_start(selection.condition), message, hint=hint)

    def _security_tf_if_runtime_expr(self, node: IfStmt) -> str:
        """Render normalized setup arms without entering statement emission.

        Only selections with statement prefixes enter here. Scalar selections
        retain the ordinary expression visitor and its counter allocation.
        """
        cpp_type, initial = self._selection_expression_slot(node)
        target = f"__selection_value_{self._switch_counter}"
        self._switch_counter += 1
        lines = [f"([&]() -> {cpp_type} {{",
                 f"    {cpp_type} {target} = {initial};"]

        def arm(body, indent):
            last = body[-1] if body else None
            if isinstance(last, (IfStmt, SwitchStmt)):
                emit(last, indent)
                return
            expr = self._security_selection_arm_expr(body, node)
            value = (self._na_value_for_type(cpp_type) if isinstance(expr, NaLiteral)
                     else self._security_tf_runtime_expr(expr))
            value = self._coerce_int_slot(
                value, expr, self._int_slot_cpp_type(None, cpp_type))
            lines.append(f"{'    ' * indent}{target} = {value};")

        def emit(selection, indent):
            pad = "    " * indent
            if isinstance(selection, SwitchStmt):
                selector = None
                if selection.expr is not None:
                    selector = f"__switch_val_{self._switch_counter}"
                    self._switch_counter += 1
                    selector_type = ("std::string" if self._infer_type(selection.expr)
                                     == "std::string" else "auto")
                    selector_value = self._security_selection_selector_cpp(
                        selection.expr, self._security_tf_runtime_expr(selection.expr))
                    lines.append(
                        f"{pad}{selector_type} {selector} = "
                        f"{selector_value};")
                for index, (case, body) in enumerate(selection.cases):
                    prefix = "if" if index == 0 else "else if"
                    case_value = self._security_tf_runtime_expr(case)
                    condition = (
                        self._takes_arm(selection.expr, case, selector, case_value,
                                        f"{selector} == {case_value}")
                        if selector is not None else
                        self._coerce_bool_expr(case_value, case))
                    lines.append(f"{pad}{prefix} ({condition}) {{")
                    arm(body, indent + 1)
                    lines.append(f"{pad}}}")
                if selection.default_body:
                    if selection.cases:
                        lines.append(f"{pad}else {{")
                        arm(selection.default_body, indent + 1)
                        lines.append(f"{pad}}}")
                    else:
                        arm(selection.default_body, indent)
                elif selection.cases:
                    lines.extend((f"{pad}else {{", f"{pad}    {target} = {initial};",
                                  f"{pad}}}"))
                else:
                    lines.append(f"{pad}{target} = {initial};")
                return
            condition = self._coerce_bool_expr(
                self._security_tf_runtime_expr(selection.condition), selection.condition)
            lines.append(f"{pad}if ({condition}) {{")
            arm(selection.body, indent + 1)
            lines.append(f"{pad}}}")
            if (len(selection.else_body) == 1
                    and isinstance(selection.else_body[0], IfStmt)):
                lines[-1] = f"{pad}}} else"
                emit(selection.else_body[0], indent)
            elif selection.else_body:
                lines[-1] = f"{pad}}} else {{"
                arm(selection.else_body, indent + 1)
                lines.append(f"{pad}}}")
            else:
                lines.extend((f"{pad}else {{", f"{pad}    {target} = {initial};",
                              f"{pad}}}"))

        emit(node, 1)
        lines.extend((f"    return {target};", "}())"))
        return "\n".join(lines)

    def _security_tf_switch_runtime_expr(
        self, node: SwitchStmt, resolving: set[str]
    ) -> str:
        """Render a pure switch expression for evaluator registration.

        Pine parses ``tf = switch timeframe.period ...`` as a ``SwitchStmt``
        even though it is the right-hand side of a declaration. Its supported
        single-expression arms retain their compact conditional rendering.
        Registration uses setup-time-safe leaves such as
        ``script_tf_`` and direct input getters.

        Arm-local bindings have already been substituted into pure values.
        A missing timeframe, whether written as ``na`` or produced by an
        unmatched switch, denotes the chart timeframe in both request forms.
        """

        def arm_value(body: list) -> str:
            if len(body) != 1 or not isinstance(body[0], ExprStmt):
                self._codegen_error(
                    node,
                    "request.security timeframe switch arms must contain one expression",
                    hint=(
                        "Compute multi-statement timeframe logic before the "
                        "request.security call or rewrite it as pure switch arms."
                    ),
                )
            if self._selection_node_is_na(body[0].expr):
                return "script_tf_"
            value = self._security_tf_runtime_expr(body[0].expr, resolving)
            if value is None:
                self._codegen_error(
                    node,
                    "request.security timeframe switch arm could not be resolved at setup",
                )
            return value

        result = arm_value(node.default_body) if node.default_body else "script_tf_"

        selector = None
        if node.expr is not None:
            selector = self._security_tf_runtime_expr(node.expr, resolving)
            if selector is None:
                self._codegen_error(
                    node,
                    "request.security timeframe switch selector could not be resolved at setup",
                )

        for case_expr, body in reversed(node.cases):
            value = arm_value(body)
            case = self._security_tf_runtime_expr(case_expr, resolving)
            if case is None:
                self._codegen_error(
                    node,
                    "request.security timeframe switch case could not be resolved at setup",
                )
            condition = case if selector is None else self._takes_arm(
                node.expr, case_expr, selector, case, f"(({selector}) == ({case}))")
            result = f"(({condition}) ? ({value}) : ({result}))"
        return result

    def _substitute_tf_input_reads(self, node, resolving: set[str], memo=None):
        """Return ``node`` with input-derived leaves rewritten to expressions
        that are valid at security-registration time (before ``on_bar()``
        assigns members from their inputs):

        * an input-backed var -> its ``input.*()`` source call (``get_input_*``);
        * a ``timeframe.period`` alias var -> ``timeframe.period`` (``script_tf_``);
        * a known compile-time string var -> that string literal;
        * a global alias -> its defining expression, expanded recursively;
        * a name that a function or a block declares -> what its own
          declaration gives it, never the global of the same name.

        The walk descends through Ternary / BinOp / UnaryOp / FuncCall /
        Subscript, so an input-backed identifier nested inside e.g. a ternary
        condition (``mode == "15" ? "240" : "60"``) resolves to its input read
        instead of the uninitialised member. A subtree containing no
        input-derived leaf is returned unchanged (same object) so unaffected
        timeframe expressions render byte-identically to before the fix.
        MemberAccess and literals are left verbatim: the expression visitor
        already lowers ``timeframe.period`` to the text of ``script_tf_``.
        """
        if not isinstance(node, ASTNode):
            return node
        if memo is None:
            memo = BindingMemo()

        def expand(value):
            return self._substitute_tf_input_reads(value, resolving, memo)

        if isinstance(node, (IfStmt, SwitchStmt)):
            return self._substitute_tf_selection_reads(node, resolving)
        if isinstance(node, Identifier):
            name = node.name
            own, value = self._security_tf_inventory().index.own_value(node)
            if not own:
                if name in self._timeframe_period_vars:
                    return MemberAccess(
                        object=Identifier(name="timeframe", loc=node.loc),
                        member="period",
                        loc=node.loc,
                        annotations=self._timeframe_period_vars[name].annotations,
                    )
                if name in self._input_backed_vars and name in self._input_var_to_call:
                    return self._input_var_to_call[name]
                if (name in self._known_vars and name not in self._input_backed_vars
                        and isinstance(self._known_vars[name], str)):
                    return StringLiteral(
                        value=self._known_vars[name],
                        loc=node.loc,
                        annotations=node.annotations,
                    )
                value = (getattr(self.ctx, "global_expr_map", {}) or {}).get(name)
            # Two blocks can each declare a variable of one name.
            key = id(value) if own else name
            global_binding = self._security_identifier_is_global_binding(node)
            if value is not None and key not in resolving:
                def source():
                    if (global_binding
                            and self._security_tf_reads_reassigned(value)
                            and self._security_tf_replay_closure({name})[0]):
                        # The first bar computes it at the declaration, before
                        # the reassignments after it. Keep each authored read.
                        return None
                    return self._substitute_tf_input_reads(value, resolving | {key}, memo)

                expanded = memo.read((key, global_binding), source)
                if expanded is None:
                    self._security_tf_mutable_reads.add(name)
                    return node
                return expanded
            if key in resolving:
                memo.cuts += 1
            if name in self._global_mutable_infos and global_binding:
                # Reassigned: its member holds its initial value before the
                # first bar; registration replays what that bar computes
                # (``_security_tf_replay_prologue``).
                self._security_tf_mutable_reads.add(name)
            return node
        if isinstance(node, Ternary):
            cond = expand(node.condition)
            tv = expand(node.true_val)
            fv = expand(node.false_val)
            if cond is node.condition and tv is node.true_val and fv is node.false_val:
                return node
            return replace(node, condition=cond, true_val=tv, false_val=fv)
        if isinstance(node, BinOp):
            left = expand(node.left)
            right = expand(node.right)
            if left is node.left and right is node.right:
                return node
            return replace(node, left=left, right=right)
        if isinstance(node, UnaryOp):
            operand = expand(node.operand)
            if operand is node.operand:
                return node
            return replace(node, operand=operand)
        if isinstance(node, FuncCall):
            name, namespace = self._resolve_callee(node.callee)
            if namespace == "input" and name in _FIXED_INPUT_KINDS:
                # Retain the input call for the normal typed runtime getter,
                # including int64 time and string session/text-area values.
                # Only its default needs setup substitution; titles/options
                # are descriptors and keep their authored binding provenance.
                default = self._get_input_default(node)
                substituted = expand(default)
                if substituted is default:
                    return node
                if node.args:
                    return replace(node, args=[substituted, *node.args[1:]])
                return replace(node, kwargs={**node.kwargs, "defval": substituted})
            members = self._security_tf_function_reads(node)
            if members and self._security_tf_replay_closure(members)[0]:
                # The function reads members that the first bar fills.
                self._security_tf_mutable_reads |= members
            new_args = [expand(a) for a in node.args]
            new_kwargs = {
                k: (expand(v)
                    if isinstance(v, ASTNode) else v)
                for k, v in node.kwargs.items()
            }
            unchanged = (
                all(a is b for a, b in zip(new_args, node.args))
                and all(new_kwargs[k] is node.kwargs[k] for k in node.kwargs)
            )
            if unchanged:
                return node
            # Preserve the source span and annotations of the original call.
            # Namespace/receiver resolution uses that provenance to decide
            # whether a same-named global binding was visible at this call's
            # source position.  Rebuilding a bare FuncCall here used to turn
            # the span into synthetic 1:1 and could let a later ``map`` global
            # capture this earlier built-in ``map.get(...)``.
            return replace(node, args=new_args, kwargs=new_kwargs)
        if isinstance(node, Subscript):
            obj = expand(node.object)
            idx = expand(node.index)
            if obj is node.object and idx is node.index:
                return node
            return replace(node, object=obj, index=idx)
        return node

    def _security_selection_has_block_arms(self, node) -> bool:
        """Whether a selection contains an arm with a statement prefix.

        Inspect authored arm structure before substitution. The same decision
        selects block lowering at registration and in requested values.
        """
        if not isinstance(node, (IfStmt, SwitchStmt)):
            return False
        for value, _depth in iter_ast_nodes(node):
            if isinstance(value, IfStmt):
                bodies = (value.body, value.else_body)
            elif isinstance(value, SwitchStmt):
                bodies = [body for _, body in value.cases] + [value.default_body]
            else:
                continue
            if any(len(body) > 1 for body in bodies):
                return True
        return False

    def _substitute_tf_selection_reads(self, node, resolving: set[str]):
        """Expand setup-time globals inside a block without replacing locals.

        Retain authored nodes when no leaf changes: binding scopes, call-site
        identity and source spans still belong to the analyzed tree.
        """
        from dataclasses import fields

        if self._security_selection_has_block_arms(node):
            return self._security_selection_arms(
                node, registration=True, resolving=resolving)

        def walk(value):
            if isinstance(value, Identifier):
                if not self._security_identifier_is_global_binding(value):
                    return value
                return self._substitute_tf_input_reads(value, resolving)
            if isinstance(value, MemberAccess):
                return value
            if isinstance(value, ASTNode):
                changed = {}
                for field in fields(value):
                    if field.name in ("loc", "annotations", "target", "callee"):
                        continue
                    before = getattr(value, field.name)
                    after = walk(before)
                    if after is not before:
                        changed[field.name] = after
                return replace(value, **changed) if changed else value
            if isinstance(value, (list, tuple)):
                after = [walk(item) for item in value]
                if all(a is b for a, b in zip(after, value)):
                    return value
                return tuple(after) if isinstance(value, tuple) else after
            if isinstance(value, dict):
                after = {key: walk(item) for key, item in value.items()}
                return (value if all(after[key] is item for key, item in value.items())
                        else after)
            return value

        return walk(node)

    def _security_selection_refusal(self, node, leaf_class: str, detail: str):
        """Use the existing context identities for the first failing leaf."""
        from ..diagnostic_codes import render_diagnostic

        if leaf_class == "series":
            code, argument = "PF-E3085", "expr_name"
        elif leaf_class in ("name", "call"):
            code, argument = "PF-E3078", "expr_name"
        else:
            code, argument = "PF-E3083", "node_type"
        message, hint = render_diagnostic(
            code, {"request_name": "security", argument: detail},
        )
        self._codegen_error(node, message, hint=hint)

    def _security_selection_arm_expr(self, body, owner):
        if not body:
            return self._security_missing_arm(owner)
        last = body[-1]
        if isinstance(last, ExprStmt):
            return last.expr
        if isinstance(last, (IfStmt, SwitchStmt)):
            return self._security_selection_as_ternary(last)
        self._security_selection_refusal(last, "statement", type(last).__name__)

    def _security_selection_as_ternary(self, node):
        """The value of normalized arms; no declaration or assignment survives."""
        if isinstance(node, IfStmt):
            return Ternary(
                condition=node.condition,
                true_val=self._security_selection_arm_expr(node.body, node),
                false_val=self._security_selection_arm_expr(node.else_body, node),
                loc=node.loc,
            )
        value = self._security_selection_arm_expr(node.default_body, node)
        for case, body in reversed(node.cases):
            condition = (case if node.expr is None else
                         BinOp(left=node.expr, op="==", right=case, loc=case.loc))
            value = Ternary(condition=condition,
                            true_val=self._security_selection_arm_expr(body, node),
                            false_val=value, loc=node.loc)
        return value

    def _security_selection_selector_cpp(self, expr, cpp: str) -> str:
        """A substituted string selector compares string values."""
        return f"std::string({cpp})" if self._infer_type(expr) == "std::string" else cpp

    def _security_block_selection_runtime_expr(self, node, render, arm_value) -> str:
        """Render normalized requested block values, retaining lazy arms.
        ``render`` writes a condition and ``arm_value`` what an arm gives."""
        def arm(body):
            if body and isinstance(body[-1], (IfStmt, SwitchStmt)):
                return self._security_block_selection_runtime_expr(body[-1], render, arm_value)
            return arm_value(self._security_selection_arm_expr(body, node))

        if isinstance(node, IfStmt):
            condition = self._coerce_bool_expr(render(node.condition), node.condition)
            return f"(({condition}) ? ({arm(node.body)}) : ({arm(node.else_body)}))"

        result = arm(node.default_body)
        selector = (self._security_selection_selector_cpp(node.expr, render(node.expr))
                    if node.expr is not None else None)
        for case, body in reversed(node.cases):
            case_cpp = render(case)
            condition = (self._lower_relational(
                "==", node.expr, case, selector, case_cpp) if selector is not None
                         else self._coerce_bool_expr(case_cpp, case))
            result = f"(({condition}) ? ({arm(body)}) : ({result}))"
        return result

    def _security_selection_arms(self, node, *, registration: bool,
                                 resolving: set[str] | None = None,
                                 series_timeframe: bool = False):
        """Substitute local lets in source order, with a fresh scope per arm.

        Registration-safe means every leaf is a constant, input read or
        setup-time builtin (timeframe.*, syminfo.*), with no history or
        bar-state read. Operators and calls must be pure. The requested-value
        consumer runs per bar and therefore also admits series leaves.
        Captured values are fully expanded before the next binder enters the
        environment; looking one up never substitutes it a second time.
        """
        self._security_check_block_local_history(node)
        resolving = resolving or set()
        functions: set[str] = set()

        def fail(value, kind, detail):
            self._security_selection_refusal(value, kind, detail)

        def expression(value, env):
            if isinstance(value, Identifier):
                if value.name in env:
                    self._count_security_copy(env[value.name], value.loc)
                    return env[value.name]
                if not registration:
                    return value
                expanded = self._substitute_tf_input_reads(value, resolving)
                if expanded is not value:
                    self._count_security_copy(expanded, value.loc)
                    return expression(expanded, {})
                known = (None if self._security_tf_inventory().index.own_value(value)[0]
                         else self._known_vars.get(value.name))
                if isinstance(known, (int, float, bool)):
                    literal = BoolLiteral if isinstance(known, bool) else NumberLiteral
                    return literal(value=known, loc=value.loc)
                # A write in an arm can itself be why the incoming global is
                # no longer a setup constant. Report that side effect at its
                # statement, without substituting the declaration's initializer.
                binding = self.ctx.identifier_decl_bindings.get(id(value))
                writes = self._writes_by_decl.get(binding)
                if writes and self._security_identifier_is_global_binding(value):
                    for stmt, _ in iter_ast_nodes(node):
                        if id(stmt) in writes:
                            fail(stmt, "statement", "outer assignment")
                if value.name in BAR_BUILTINS or value.name in self.ctx.series_vars:
                    fail(value, "series", f"bar-state read {value.name}")
                fail(value, "name", f"undefined or non-setup name {value.name}")
            if isinstance(value, (NumberLiteral, StringLiteral, BoolLiteral,
                                  ColorLiteral, NaLiteral)):
                return value
            if isinstance(value, MemberAccess):
                if not registration:
                    return value
                if (isinstance(value.object, Identifier)
                        and value.object.name in self._SECURITY_TF_REPLAY_MEMBERS):
                    return value
                owner = value.object.name if isinstance(value.object, Identifier) else type(value.object).__name__
                fail(value, "series", f"bar-state member {owner}.{value.member}")
            if isinstance(value, Subscript):
                if isinstance(value.object, Identifier) and value.object.name in env:
                    fail(value, "series", "history of a block-local")
                if registration:
                    fail(value, "series", "history reference")
                return replace(value, object=expression(value.object, env),
                               index=expression(value.index, env))
            if isinstance(value, BinOp):
                return replace(value, left=expression(value.left, env),
                               right=expression(value.right, env))
            if isinstance(value, UnaryOp):
                return replace(value, operand=expression(value.operand, env))
            if isinstance(value, Ternary):
                return replace(value, condition=expression(value.condition, env),
                               true_val=expression(value.true_val, env),
                               false_val=expression(value.false_val, env))
            if isinstance(value, TupleLiteral):
                # A part that keeps an infinity is a double in the copy too.
                return replace(value, elements=[
                    expression(part, env) if self._index_int_place(part) is None
                    else FuncCall(callee=Identifier(name="float", loc=part.loc),
                                  args=[expression(part, env)], loc=part.loc)
                    for part in value.elements])
            if isinstance(value, (IfStmt, SwitchStmt)):
                return self._security_selection_as_ternary(selection(value, env))
            if isinstance(value, FuncCall):
                if series_timeframe:
                    # Keep authored calls for the value-set proof; a condition
                    # may also read TA without being evaluated at registration.
                    return replace(
                        value, args=[expression(arg, env) for arg in value.args],
                        kwargs={key: expression(arg, env) if isinstance(arg, ASTNode) else arg
                                for key, arg in value.kwargs.items()})
                name, namespace = self._resolve_callee(value.callee)
                info = self._func_info_map.get(name) if namespace is None else None
                if info is not None and info.node is not None:
                    if name in functions:
                        fail(value, "call", f"recursive call {name}")
                    params = info.node.params
                    supplied = dict(zip(params, value.args))
                    supplied.update(value.kwargs)
                    defaulted = self._user_call_args_with_defaults(name, value)
                    if defaulted is not None:
                        supplied = dict(zip(params, defaulted))
                    if set(supplied) != set(params):
                        fail(value, "call", f"unbound call {name}")
                    self._count_security_copy(info.node, info.node.loc, name)
                    bound = {param: expression(supplied[param], env) for param in params}
                    functions.add(name)
                    try:
                        return self._security_selection_arm_expr(block(info.node.body, bound), value)
                    finally:
                        functions.remove(name)
                if not self._security_tf_replay_builtin(value):
                    fail(value, "call", f"call without purity proof {namespace + '.' if namespace else ''}{name}")
                # Input defaults/options are descriptors, not runtime reads.
                if namespace == "input" or (namespace is None and name == "input"):
                    return value
                return replace(value, args=[expression(arg, env) for arg in value.args],
                               kwargs={key: expression(arg, env) if isinstance(arg, ASTNode) else arg
                                       for key, arg in value.kwargs.items()})
            fail(value, "statement", type(value).__name__)

        def tuple_elements(value, count, owner):
            if isinstance(value, TupleLiteral) and len(value.elements) == count:
                return value.elements
            if isinstance(value, Ternary):
                left = tuple_elements(value.true_val, count, owner)
                right = tuple_elements(value.false_val, count, owner)
                return [Ternary(condition=value.condition, true_val=a, false_val=b,
                                loc=value.loc) for a, b in zip(left, right)]
            fail(owner, "statement", "tuple declaration with unresolved elements")

        def block(body, outer):
            env = dict(outer)
            local = set()
            result = NaLiteral(loc=node.loc)
            for index, stmt in enumerate(body):
                last = index == len(body) - 1
                if isinstance(stmt, VarDecl):
                    if stmt.is_var or stmt.is_varip:
                        fail(stmt, "statement", "persistent declaration")
                    result = expression(stmt.value, env)
                    if stmt.type_hint in ("int", "float", "bool", "string") and not (
                            series_timeframe and stmt.type_hint == "string"
                            # An int that keeps a fraction is not cut to one.
                            or (stmt.annotations or {}).get(FLOAT_REASSIGNMENT)):
                        result = FuncCall(callee=Identifier(name=stmt.type_hint, loc=stmt.loc),
                                          args=[result], loc=stmt.loc)
                    env[stmt.name] = result
                    local.add(stmt.name)
                elif isinstance(stmt, TupleAssign):
                    result = expression(stmt.value, env)
                    elements = tuple_elements(result, len(stmt.names), stmt)
                    for name, part in zip(stmt.names, elements):
                        if name != "_":
                            env[name] = part
                            local.add(name)
                elif isinstance(stmt, Assignment):
                    if not isinstance(stmt.target, Identifier) or stmt.target.name not in local:
                        fail(stmt, "statement", "outer assignment")
                    result = expression(stmt.value, env)
                    if stmt.op != ":=":
                        result = BinOp(left=env[stmt.target.name], op=stmt.op[:-1],
                                       right=result, loc=stmt.loc)
                    env[stmt.target.name] = result
                elif isinstance(stmt, (IfStmt, SwitchStmt)) and last:
                    return [selection(stmt, env)]
                elif isinstance(stmt, ExprStmt):
                    result = expression(stmt.expr, env)
                else:
                    fail(stmt, "statement", type(stmt).__name__)
            return [ExprStmt(expr=result, loc=result.loc)]

        def arm(body, env):
            if not env and len(body) == 1 and isinstance(body[0], ExprStmt):
                # Preserve existing scalar arms and stateful TA call identities.
                if not registration:
                    return body
                expression(body[0].expr, {})
                return [replace(body[0], expr=self._substitute_tf_input_reads(
                    body[0].expr, resolving))]
            return block(body, env)

        def selection(value, env):
            def selector(expr):
                lowered = expression(expr, env)
                # With no local bindings, keep existing call identities and
                # spelling after validating their setup dependencies.
                return (self._substitute_tf_input_reads(expr, resolving)
                        if registration and not env else lowered)

            if isinstance(value, IfStmt):
                return replace(value, condition=selector(value.condition),
                               body=arm(value.body, env),
                               else_body=arm(value.else_body, env)
                               if value.else_body else [])
            return replace(value, expr=selector(value.expr) if value.expr is not None else None,
                           cases=[(selector(case), arm(body, env))
                                  for case, body in value.cases],
                           default_body=arm(value.default_body, env)
                           if value.default_body else [])

        return selection(node, {})

    def _security_check_block_local_history(self, node) -> None:
        """Refuse local history before a block's current value is substituted.

        This also guards the statement-emitted if path, which does not use
        let substitution. Names enter scope after their initializer; each arm
        receives its own scope, including the enclosing arm's locals.
        """
        def block(body, outer):
            local = set(outer)
            for stmt in body:
                if isinstance(stmt, VarDecl):
                    walk(stmt.value, local)
                    local.add(stmt.name)
                elif isinstance(stmt, TupleAssign):
                    walk(stmt.value, local)
                    local.update(name for name in stmt.names if name != "_")
                else:
                    walk(stmt, local)

        def walk(value, local):
            if isinstance(value, Subscript):
                if isinstance(value.object, Identifier) and value.object.name in local:
                    self._security_selection_refusal(
                        value, "series", "history of a block-local")
            if isinstance(value, IfStmt):
                walk(value.condition, local)
                block(value.body, local)
                block(value.else_body, local)
            elif isinstance(value, SwitchStmt):
                walk(value.expr, local)
                for case, body in value.cases:
                    walk(case, local)
                    block(body, local)
                block(value.default_body, local)
            elif isinstance(value, ForStmt):
                walk(value.start, local)
                walk(value.end, local)
                walk(value.step, local)
                block(value.body, local | {value.var})
            elif isinstance(value, ForInStmt):
                walk(value.iterable, local)
                names = set(value.vars or ([value.var] if value.var else []))
                block(value.body, local | names)
            elif isinstance(value, WhileStmt):
                walk(value.condition, local)
                block(value.body, local)
            elif isinstance(value, ASTNode):
                for field, child in vars(value).items():
                    if field not in ("loc", "annotations"):
                        walk(child, local)
            elif isinstance(value, (list, tuple)):
                for child in value:
                    walk(child, local)
            elif isinstance(value, dict):
                for child in value.values():
                    walk(child, local)

        walk(node, set())

    # Calls a timeframe's first-bar value may make: pure, per-run values.
    _SECURITY_TF_REPLAY_CALLS = frozenset({"nz", "na", "int", "float", "bool", "string", "input"})
    _SECURITY_TF_REPLAY_NAMESPACES = frozenset({"math", "str", "color", "input"})
    _SECURITY_TF_REPLAY_TIMEFRAME_CALLS = frozenset({"in_seconds", "from_seconds"})
    _SECURITY_TF_REPLAY_MEMBERS = frozenset({"timeframe", "syminfo", "math", "format", "color"})
    _SECURITY_TF_REPLAY_OPS = frozenset({":=", "+=", "-=", "*=", "/=", "%="})

    def _security_tf_replay_builtin(self, call: FuncCall) -> bool:
        name, namespace = self._effect_builtin_callee(call)
        return (namespace, name) not in _SECURITY_IMPURE_CALLS and (
            (namespace is None and name in self._SECURITY_TF_REPLAY_CALLS)
            or namespace in self._SECURITY_TF_REPLAY_NAMESPACES
            or (namespace == "timeframe" and name in self._SECURITY_TF_REPLAY_TIMEFRAME_CALLS)
        )

    def _security_tf_replay_prologue(self) -> list[str]:
        """The first bar's computation of the reassigned globals the requests'
        timeframes read, as locals of ``configure_security_evaluators()``.

        Before the first bar, a reassigned global still holds its initial
        value. Reading it instead of replaying a change to a duration in
        seconds could register one minute instead of 72 on a daily chart.
        TradingView computes a simple timeframe on the first bar. The locals
        shadow the members the rendered timeframes name (a global built from
        a reassigned one is one of them, computed at its declaration), and
        are computed by the top-level declarations, reassignments, ``if`` and
        ``switch`` blocks that give them their value, in source order, from
        literals, inputs (their getters), ``timeframe.*`` / ``syminfo.*`` /
        ``format.*`` / ``color.*``, pure ``math`` / ``str`` / ``color`` calls
        and the script's functions whose value is as fixed as their arguments.
        Such a function reads members, so those it reads are written
        themselves. If replay cannot supply a name, the request opens at the
        call instead (``_security_tf_needs_opening``)."""
        replayed: set[str] = set()
        for name in self._security_tf_mutable_reads:
            replayed.update(self._security_tf_replay_closure({name})[0] or ())
        if not replayed:
            return []
        names, stmts = self._security_tf_replay_closure(replayed)
        pad = "        "
        lines = [
            f"{pad}// The first bar's values of the reassigned globals the "
            "timeframes read; registration runs before it."
        ]
        for name in names:
            if name in self._security_tf_function_members:
                continue
            safe = self._safe_name(name)
            lines.append(f"{pad}decltype(this->{safe}) {safe}{{}};")
        for stmt in stmts:
            self._security_tf_replay_stmt(stmt, set(names), lines, pad)
        return lines

    def _security_tf_replay_target(self, name: str, body: list):
        """``(declaration, top-level statements)`` that give global ``name``
        its first-bar value, or ``(None, None)``: a reassigned global's
        declaration and reassignments, a global built from one's declaration."""
        info = self._global_mutable_infos.get(name)
        decl = getattr(info, "decl_node", None) if info is not None else next(
            (stmt for stmt in body if isinstance(stmt, VarDecl) and stmt.name == name),
            None,
        )
        sym = self.ctx.symbols.resolve(name)
        pine_type = getattr(info, "pine_type", None) if info is not None else getattr(
            sym, "pine_type", None)
        if (not isinstance(decl, VarDecl) or not any(decl is stmt for stmt in body)
                or getattr(info, "is_series", False) or name in self.ctx.series_vars
                or pine_type not in (
                    PineType.INT, PineType.FLOAT, PineType.BOOL, PineType.STRING,
                    PineType.COLOR)):
            return None, None
        return decl, (list(info.source_stmts) if info is not None else [decl])

    def _security_tf_replay_closure(self, names: set[str]):
        """``(closure names, top-level statements)``, each in source order,
        that compute ``names`` on the first bar, each before any request
        registered with it, or ``(None, None)`` where one of them cannot be."""
        body = list(getattr(self.ctx.ast, "body", None) or ())
        position = {id(stmt): i for i, stmt in enumerate(body)}
        closure = set(names)
        while True:
            stmts: dict[int, ASTNode] = {}
            decls: dict[str, ASTNode] = {}
            for name in sorted(closure):
                decl, source = self._security_tf_replay_target(name, body)
                if decl is None:
                    return None, None
                decls[name] = decl
                first_request = next(
                    (i for i, read in self._security_registered_reads if name in read),
                    len(body))
                for stmt in source:
                    if position.get(id(stmt), first_request) >= first_request:
                        return None, None
                    stmts[id(stmt)] = stmt
            reads: set[str] = set()
            for stmt in stmts.values():
                if not self._security_tf_replay_stmt_ok(stmt, closure, reads, True):
                    return None, None
            if reads <= closure:
                names_in_order = sorted(closure, key=lambda n: position[id(decls[n])])
                return names_in_order, sorted(stmts.values(), key=lambda s: position[id(s)])
            closure |= reads

    @cached_property
    def _security_registered_reads(self) -> list[tuple[int, set[str]]]:
        """For each top-level statement that makes a request, or calls a user
        function or method that (transitively) does: its index and the globals
        those requests can be registered with. Of a request's arguments only
        the payload waits for the bars."""
        scopes = getattr(self.ctx, "identifier_binding_scopes", {}) or {}

        def reads(nodes) -> tuple[set[str], bool]:
            """The globals ``nodes`` read, their declarations included, and
            whether they read a parameter or a local too."""
            names: set[str] = set()
            local = False
            followed: set[int] = set()
            pending = [node for node in nodes if isinstance(node, ASTNode)]
            while pending:
                for part, _depth in iter_ast_nodes(pending.pop()):
                    if not isinstance(part, Identifier):
                        continue
                    if not self._security_identifier_is_global_binding(part):
                        local = local or scopes.get(id(part)) is not None
                        continue
                    names.add(part.name)
                    value = self._security_declared_value(part)
                    if value is not None and id(value) not in followed:
                        followed.add(id(value))
                        pending.append(value)
            return names, local

        def registered(statements) -> set[str] | None:
            found = None
            for stmt in statements:
                for part, _depth in iter_ast_nodes(stmt):
                    if not isinstance(part, FuncCall):
                        continue
                    name, namespace = self._resolve_callee(part.callee)
                    operands = [*part.args, *part.kwargs.values()]
                    if namespace == "request":
                        payload = _request_payload(part)
                        operands = [arg for arg in operands if arg is not payload]
                    elif name in requesting:
                        operands.append(part.callee)
                    else:
                        continue
                    names, local = reads(operands)
                    if local:
                        # It can hold any global read around the request.
                        names |= reads(statements)[0]
                    found = (found or set()) | names | (
                        requesting[name] if namespace != "request" else set())
            return found

        body = list(getattr(self.ctx.ast, "body", None) or ())
        functions = [stmt for stmt in body if isinstance(stmt, (FuncDef, MethodDef))]
        requesting: dict[str, set[str]] = {}
        changed = True
        while changed:
            changed = False
            for fdef in functions:
                found = registered(fdef.body)
                if found is None:
                    continue
                # Methods of several types can share a name.
                found |= requesting.get(fdef.name, set())
                if found != requesting.get(fdef.name):
                    requesting[fdef.name] = found
                    changed = True
        return [(i, found) for i, stmt in enumerate(body)
                if not isinstance(stmt, (FuncDef, MethodDef))
                and (found := registered([stmt])) is not None]

    @cached_property
    def _security_fixed_value_parts(self):
        """Asks whether values hold from before the first bar, and which
        globals they are made of (``fixed_value_parts``)."""
        return fixed_value_parts(
            self.ctx.ast.body or [], self.ctx.identifier_decl_bindings,
            self._writes_by_decl, self._is_stable_inline_input)

    def _security_tf_function_reads(self, call: FuncCall) -> set[str] | None:
        """The globals a call of a script function reads, when its value is as
        fixed as its arguments; None for every other call. Constants are
        written out in the function, so they need no value before it runs."""
        name, namespace = self._resolve_callee(call.callee)
        info = self._func_info_map.get(name) if namespace is None else None
        if info is None or not isinstance(info.node, FuncDef):
            return None
        found = self._security_fixed_value_parts(info.node.body)
        if found is None:
            return None
        declared = [stmt for stmt in self.ctx.ast.body if id(stmt) in found[0]]
        if not all(isinstance(stmt, VarDecl) for stmt in declared):
            return None
        names = {stmt.name for stmt in declared
                 if stmt.name not in self._known_vars or stmt.name in self._input_backed_vars
                 or id(stmt) in self.ctx.primitive_block_shadow_types}
        self._security_tf_function_members |= names
        return names

    def _security_tf_replay_value(self, value):
        """A selection with one value in each arm, as the ``?:`` it is."""
        if (not isinstance(value, (IfStmt, SwitchStmt))
                or self._security_selection_has_block_arms(value)):
            return value
        try:
            return self._security_selection_as_ternary(value)
        except CompileError:
            return value

    @staticmethod
    def _security_tf_replay_switch(node: SwitchStmt) -> list:
        """A ``switch`` statement as the ``if`` chain the chart runs."""
        body = node.default_body
        for case, arm in reversed(node.cases):
            condition = case if node.expr is None else BinOp(
                left=node.expr, op="==", right=case, loc=case.loc)
            body = [IfStmt(condition=condition, body=arm, else_body=body, loc=node.loc)]
        return body

    def _security_tf_reads_reassigned(self, node, seen=None) -> bool:
        """Whether ``node`` reads a reassigned global, directly or through
        the declarations of the globals it reads."""
        if seen is None:
            seen = set()
        for child in self._walk_ast(node):
            if (not isinstance(child, Identifier)
                    or not self._security_identifier_is_global_binding(child)):
                continue
            if child.name in self._global_mutable_infos:
                return True
            value = self._security_declared_value(child)
            if value is not None and id(value) not in seen:
                seen.add(id(value))
                if self._security_tf_reads_reassigned(value, seen):
                    return True
        return False

    def _security_tf_assigns(self, stmt, closure: set[str]) -> bool:
        """Whether ``stmt`` binds or assigns a name of ``closure`` anywhere."""
        for node in self._walk_ast(stmt):
            if isinstance(node, VarDecl) and node.name in closure:
                return True
            if (isinstance(node, Assignment) and isinstance(node.target, Identifier)
                    and node.target.name in closure):
                return True
            if isinstance(node, TupleAssign) and set(node.names) & closure:
                return True
            if isinstance(node, (ForStmt, ForInStmt)) and (
                {getattr(node, "var", None), *(getattr(node, "vars", None) or ())}
                & closure
            ):
                return True
        return False

    def _security_tf_replay_stmt_ok(
        self, stmt, closure: set[str], reads: set[str], top: bool
    ) -> bool:
        """Whether registration can replay ``stmt``: a top-level declaration
        (``var`` too: its first-bar value is its initializer's) or an
        assignment of a ``closure`` name with a first-bar value, or an ``if``
        or ``switch`` on a first-bar condition around such assignments. A
        statement that assigns no ``closure`` name is left out (a function
        cannot assign a global, so a call cannot either)."""
        if isinstance(stmt, VarDecl):
            if stmt.name not in closure:
                # A block local: a closure value reading it is no global read.
                return not top
            return (
                top and stmt.value is not None
                and self._security_tf_replay_reads(
                    self._security_tf_replay_value(stmt.value), reads)
            )
        if isinstance(stmt, Assignment) and isinstance(stmt.target, Identifier):
            if stmt.target.name not in closure:
                return True
            return (
                stmt.op in self._SECURITY_TF_REPLAY_OPS
                and self._security_tf_replay_reads(
                    self._security_tf_replay_value(stmt.value), reads)
            )
        if not self._security_tf_assigns(stmt, closure):
            return True
        if isinstance(stmt, SwitchStmt):
            return all(self._security_tf_replay_stmt_ok(child, closure, reads, False)
                       for child in self._security_tf_replay_switch(stmt))
        if isinstance(stmt, IfStmt):
            return (
                self._security_tf_replay_reads(stmt.condition, reads)
                and all(self._security_tf_replay_stmt_ok(child, closure, reads, False)
                        for child in stmt.body)
                and all(self._security_tf_replay_stmt_ok(child, closure, reads, False)
                        for child in stmt.else_body or ())
            )
        return False

    def _security_tf_call_moves(self, call: FuncCall) -> bool:
        """Whether a built-in call can give another value on another bar
        whatever it is given: an indicator, ``time("60")``, a trade's price.
        The hour of one instant, ``hour(0)``, stays."""
        calls = self.ctx.moving_timeframe_calls
        if calls is None or _is_pure_call(call.callee):
            return False
        name, namespace = self._effect_builtin_callee(call)
        if isinstance(call.callee, MemberAccess) and isinstance(call.callee.object, MemberAccess):
            # strategy.closedtrades.profit(0)
            namespace = ValueBindings.namespace_name(call.callee.object.object)
        # time() reads the bar whatever it is given, and hour() where it is given no time.
        reads_the_bar = (name in {"time", "time_close"} or name in TIME_FIELD_EXPRS
                         and not call.args and "time" not in call.kwargs)
        moves = (reads_the_bar
                 or name in sigs.BUILTIN_FUNCTIONS and name not in _SECURITY_PURE_CALLS
                 if namespace is None else
                 namespace in {"ta", "math", "timeframe", "request", "strategy"})
        if moves:
            calls.add(id(call))
        return moves

    # Shared subpaths are explored again without memoization, so work can grow
    # with the number of paths. Active functions and persistent global cycles
    # count as per-bar; ordinary global cycles stop at their resetting binding.
    # These path checks make traversal finite. Loop bindings count as per-bar;
    # other unknown identifiers retain their existing fixed classification.
    def _security_tf_expr_is_per_bar(
        self, node, *, implicit_calls: bool = True, helper_bindings=None,
        timeframe_request: dict | None = None,
    ) -> bool:
        """Follow bar dependencies without requiring a setup replay proof.

        Arguments and user bodies both contribute reads. Recursive calls and
        persistent value cycles are conservatively treated as per-bar.
        This inspection never rewrites the expression or emits C++.
        Computed timeframe values can disable implicit call state so an opaque
        call accepted by the setup emitter keeps that path in the absence of
        explicit chart dependencies. Selection conditions retain the full rule.
        For a helper initializer, resolve parameter reads at this written call.
        """
        from .visit_expr import _BUILTIN_NAMESPACE_NAMES

        memo = BindingMemo()

        def reads(value, local=frozenset(), active=frozenset()):
            if isinstance(value, (list, tuple)):
                return any(per_bar(part, local, active) for part in value)
            if isinstance(value, dict):
                return any(per_bar(part, local, active) for part in value.values())
            if not isinstance(value, ASTNode):
                return False
            if helper_bindings is not None and self._budget is not None:
                self._budget.check(value.loc, Phase.CODEGEN)
            if TIMEFRAME_SOURCES_ANNOTATION in (value.annotations or {}):
                return True
            if isinstance(value, Identifier):
                name = value.name
                binding = self.ctx.identifier_binding_nodes.get(id(value))
                if isinstance(binding, (ForStmt, ForInStmt)):
                    return True
                global_binding = self._security_identifier_is_global_binding(value)
                if isinstance(binding, VarDecl) and not global_binding:
                    key = ("declaration", id(binding))
                    if key in active:
                        memo.cuts += 1
                        return binding.is_var or binding.is_varip
                    inventory = self._security_tf_inventory()
                    writes = inventory.writes.get(inventory._binding(value), ())
                    if ((binding.is_var or binding.is_varip)
                            and any(write.op != ":=" for write in writes)):
                        return True
                    path = active | {key}
                    if per_bar([binding.value, *writes], local, path):
                        return True
                    if helper_bindings is not None and writes:
                        # A price can select between two literal stores.
                        from ..analyzer.qualifiers import assignment_controls

                        if not hasattr(self, "_security_seed_controls"):
                            self._security_seed_controls = assignment_controls(self.ctx.ast.body)
                        return any(per_bar(self._security_seed_controls.get(id(write), ()),
                                           local, path) for write in writes)
                    return False
                if name in local and not global_binding:
                    # The enclosing body also inspects every local definition.
                    return False
                if helper_bindings and not global_binding:
                    # A seed can read the argument of this written call, also
                    # through a local initializer. Its AST is in caller scope.
                    bound = self._security_lookup_helper_binding_context(name, helper_bindings)
                    if bound is not None:
                        argument, caller = bound
                        if isinstance(argument, str):
                            return True  # a materialized local with no value proof
                        return self._security_tf_expr_is_per_bar(
                            argument, implicit_calls=implicit_calls, helper_bindings=caller)
                if name in BAR_BUILTINS or name in SECURITY_BAR_FIELDS:
                    return True
                if self._binding_is_series(name):
                    return True
                info = self._global_mutable_infos.get(name)
                key = ("global", name)
                if key in active:
                    memo.cuts += 1
                    # Ordinary declarations reset before each bar's writes;
                    # persistent self-dependence carries the previous bar.
                    return info is None or info.is_var
                if info is not None:
                    writes = info.source_stmts
                    if info.holds_array and helper_bindings is None:
                        # Registration reads an array as it is before the first
                        # bar, whatever calls change it on the bars after that.
                        writes = [stmt for stmt in writes
                                  if self._security_tf_assigns(stmt, {name})]
                    return per_bar(writes, frozenset(), active | {key})
                given = self._security_declared_value(value)
                return given is not None and per_bar(given, frozenset(), active | {key})
            if isinstance(value, Subscript):
                return True
            if isinstance(value, MemberAccess):
                obj = value.object
                if (helper_bindings is not None and isinstance(obj, Identifier)
                        and obj.name in _SECURITY_PURE_MEMBER_NAMESPACES
                        and self.ctx.identifier_binding_nodes.get(id(obj)) is None):
                    return False
                if (isinstance(obj, Identifier) and obj.name not in local
                        and not self._security_identifier_is_global_binding(obj)
                        and obj.name in _BUILTIN_NAMESPACE_NAMES):
                    if self._expr_is_stable(value):
                        return False
                    qualified = f"{obj.name}.{value.member}"
                    # Chart/timeframe/symbol facts and namespace constants
                    # have no chart clock; these inventories hold bar reads.
                    return (
                        obj.name == "barstate"
                        or (qualified in sigs.BUILTIN_VARIABLES
                            and obj.name != "chart")
                        or qualified in sigs.STRATEGY_VARIABLES
                        or self._get_ta_site(value) is not None
                    )
                return per_bar(obj, local, active)
            if isinstance(value, FuncCall):
                name, namespace = self._resolve_callee(value.callee)
                if helper_bindings is not None and self._get_ta_site(value) is not None:
                    return True
                if per_bar([*value.args, *value.kwargs.values()], local, active):
                    return True
                info = self._func_info_map.get(name) if namespace is None else None
                if info is not None and info.node is not None:
                    key = ("function", name)
                    if key in active:
                        memo.cuts += 1
                        return True
                    defaults = self._user_call_args_with_defaults(name, value)
                    if defaults is not None and per_bar(defaults, local, active):
                        return True
                    bound = set(info.node.params) | self._collect_binding_names(
                        info.node.body)
                    return per_bar(info.node.body, frozenset(bound), active | {key})
                # Such a call moves with the bars, whatever it is given.
                if (namespace, name) in _SECURITY_IMPURE_CALLS or (
                        not implicit_calls and self._security_tf_call_moves(value)):
                    return implicit_calls or timeframe_request is not None
                # Pure builtin calls inherit their arguments' dependencies.
                # Other calls can read implicit chart state even with no args.
                return implicit_calls and not (
                    (namespace is None and name in self._SECURITY_TF_REPLAY_CALLS)
                    or namespace in _SECURITY_PURE_CALL_NAMESPACES
                    or (namespace == "timeframe"
                        and name in self._SECURITY_TF_REPLAY_TIMEFRAME_CALLS)
                )
            if isinstance(value, (VarDecl, TupleAssign)):
                return per_bar(value.value, local, active)
            if isinstance(value, Assignment):
                if value.op != ":=" and isinstance(value.target, Identifier):
                    info = self._global_mutable_infos.get(value.target.name)
                    if info is not None and info.is_var:
                        return True
                return per_bar(value.value, local, active)
            return any(
                per_bar(part, local, active)
                for field, part in vars(value).items()
                if field not in ("loc", "annotations")
            )

        def per_bar(value, local=frozenset(), active=frozenset()):
            if not isinstance(value, ASTNode):
                return reads(value, local, active)
            # The call stack and both modes are fixed for this query. A
            # local or persistent cycle has its own answer in reads().
            key = (id(value), local)
            if key in memo.active:
                return reads(value, local, active)
            return memo.read(key, lambda: reads(value, local, active))

        return per_bar(node)

    def _security_tf_replay_reads(
        self, node, reads: set[str], seen=None
    ) -> bool:
        """Whether ``node``'s first-bar value is computed from literals,
        inputs, ``timeframe.*`` / ``syminfo.*`` / ``format.*`` / ``color.*``,
        pure ``math`` / ``str`` / ``color`` calls, fixed calls of the script's
        functions and globals built from them; collects into ``reads`` the
        reassigned globals it reads, the globals built from one and those a
        function reads (all computed where they are declared)."""
        if seen is None:
            seen = set()
        if node is None or isinstance(
            node, (NumberLiteral, StringLiteral, BoolLiteral, NaLiteral, ColorLiteral)
        ):
            return True
        if isinstance(node, Identifier):
            name = node.name
            if not self._security_identifier_is_global_binding(node):
                return False
            if name in self._timeframe_period_vars or (
                name in self._input_backed_vars and name in self._input_var_to_call
            ):
                return True
            if name in self._global_mutable_infos:
                reads.add(name)
                return True
            value = self._security_declared_value(node)
            if value is None or id(value) in seen:
                return value is not None
            seen.add(id(value))
            if self._security_tf_reads_reassigned(value):
                reads.add(name)
                return True
            return self._security_tf_replay_reads(value, reads, seen)
        if isinstance(node, MemberAccess):
            return ValueBindings.namespace_name(node.object) in self._SECURITY_TF_REPLAY_MEMBERS
        if isinstance(node, FuncCall):
            operands = [*node.args, *node.kwargs.values()]
            if self._is_input_call(node):
                # The title and the options are descriptors, not reads.
                operands = [self._get_input_default(node)]
            elif not self._security_tf_replay_builtin(node):
                names = self._security_tf_function_reads(node)
                if names is None:
                    return False
                reads |= names
                operands = self._user_call_args_with_defaults(
                    self._resolve_callee(node.callee)[0], node) or operands
            return all(
                self._security_tf_replay_reads(arg, reads, seen)
                for arg in operands
                if isinstance(arg, ASTNode)
            )
        if isinstance(node, BinOp):
            return (self._security_tf_replay_reads(node.left, reads, seen)
                    and self._security_tf_replay_reads(node.right, reads, seen))
        if isinstance(node, UnaryOp):
            return self._security_tf_replay_reads(node.operand, reads, seen)
        if isinstance(node, Ternary):
            return all(
                self._security_tf_replay_reads(part, reads, seen)
                for part in (node.condition, node.true_val, node.false_val)
            )
        return False

    def _security_tf_replay_stmt(self, stmt, closure: set[str], lines: list[str],
                                 pad: str) -> None:
        """``stmt``'s replay (``_security_tf_replay_stmt_ok``), rendered as the
        chart renders the assignment, its values read at registration."""
        if isinstance(stmt, VarDecl) and stmt.name in closure:
            self._security_tf_replay_assign(stmt.name, ":=", stmt.value, lines, pad)
        elif (isinstance(stmt, Assignment) and isinstance(stmt.target, Identifier)
                and stmt.target.name in closure):
            self._security_tf_replay_assign(
                stmt.target.name, stmt.op, stmt.value, lines, pad)
        elif isinstance(stmt, SwitchStmt) and self._security_tf_assigns(stmt, closure):
            for child in self._security_tf_replay_switch(stmt):
                self._security_tf_replay_stmt(child, closure, lines, pad)
        elif isinstance(stmt, IfStmt) and self._security_tf_assigns(stmt, closure):
            condition = self._substitute_tf_input_reads(stmt.condition, set())
            cond = self._coerce_bool_expr(self._visit_expr(condition), condition)
            lines.append(f"{pad}if ({cond}) {{")
            for child in stmt.body:
                self._security_tf_replay_stmt(child, closure, lines, pad + "    ")
            if stmt.else_body:
                lines.append(f"{pad}}} else {{")
                for child in stmt.else_body:
                    self._security_tf_replay_stmt(child, closure, lines, pad + "    ")
            lines.append(f"{pad}}}")

    def _security_tf_replay_assign(self, name: str, op: str, value, lines: list[str],
                                   pad: str) -> None:
        """One replayed write, coerced into its slot as ``_visit_assignment``
        writes a global scalar."""
        safe = self._safe_name(name)
        value = self._substitute_tf_input_reads(self._security_tf_replay_value(value), set())
        target_cpp_type = self._na_reassign_cpp_type(name) if self._is_na_expr(value) else None
        val_cpp = self._visit_rhs_value(value, name, target_cpp_type=target_cpp_type)
        int_slot = self._int_slot_cpp_type(name)
        if op == ":=":
            lines.append(f"{pad}{safe} = {self._coerce_int_slot(val_cpp, value, int_slot)};")
            return
        if self._security_mutable_is_infinite(name):
            rhs = self._index_int_update(Identifier(name=name), op, value, safe, val_cpp)
            lines.append(f"{pad}{safe} = {rhs};")
            return
        rhs = self._compound_assign_rhs(
            safe, op, val_cpp, Identifier(name=name), value)
        if rhs is not None:
            rhs = self._coerce_int_slot(rhs, value, int_slot, value_is_double=True)
        else:
            rhs = self._coerce_int_slot(f"{safe} {op[0]} {val_cpp}", value, int_slot)
        lines.append(f"{pad}{safe} = {rhs};")

    def _normalize_security_call(self, item) -> dict:
        if hasattr(item, "sec_id"):
            currency = getattr(item, "currency", None)
            ignore = getattr(item, "ignore_invalid", None)
            return {
                "sec_id": item.sec_id,
                "tf_node": item.timeframe,
                "expr_node": item.expression,
                "returns_tuple": item.returns_tuple,
                "tuple_size": item.tuple_size,
                "tuple_element_types": tuple(
                    getattr(item, "tuple_element_types", ()) or ()
                ),
                "gaps_node": item.gaps,
                "lookahead_node": item.lookahead,
                "ta_range": item.ta_range,
                "heikinashi": bool(getattr(item, "heikinashi", False)),
                "candles_chosen": bool(getattr(item, "candles_chosen", False)),
                "candles": getattr(item, "candles", (PLAIN_CANDLES, PLAIN_CANDLES)),
                "depends_on_mutable_globals": bool(getattr(item, "depends_on_mutable_globals", False)),
                "mutable_globals": list(getattr(item, "mutable_globals", ()) or ()),
                "lines_above": dict(getattr(item, "lines_above", None) or {}),
                "string_replay_origin": getattr(item, "string_replay_origin", None),
                "is_lower_tf_array": bool(getattr(item, "is_lower_tf_array", False)),
                "containing_func": getattr(item, "containing_func", "") or "",
                "result_type": getattr(item, "result_type", PineType.FLOAT),
                "gives_bool": getattr(item, "gives_bool", False),
                "dead": bool(getattr(item, "dead", False)),
                "foreign": bool(getattr(item, "foreign", False)),
                "chart_only": bool(getattr(item, "chart_only", False)),
                "opened": bool(getattr(item, "opened", False)),
                "loc": getattr(item, "loc", None),
                "symbol_node": getattr(item, "symbol", None),
                "currency_node": currency,
                "ignore_invalid_node": ignore,
                # The payload as written, where lines of the script work it
                # out (codegen/requested_run.py), and the request's place.
                "own_lines": getattr(item, "own_lines", None),
                "request": request_key(item),
                "given": getattr(item, "given", ()),
                "count_node": getattr(item, "calc_bars_count", None),
                "ignore_timeframe_node": getattr(item, "ignore_invalid_timeframe", None),
            }
        return {
            "sec_id": item[0],
            "tf_node": item[1] if len(item) > 1 else None,
            "expr_node": item[2] if len(item) > 2 else None,
            "returns_tuple": item[3] if len(item) > 3 else False,
            "tuple_size": item[4] if len(item) > 4 else 0,
            "tuple_element_types": (),
            "result_type": PineType.FLOAT,
            "gaps_node": item[5] if len(item) > 5 else None,
            "lookahead_node": item[6] if len(item) > 6 else None,
            "ta_range": item[7] if len(item) > 7 else None,
            "heikinashi": False,
            "candles": (PLAIN_CANDLES, PLAIN_CANDLES),
            "depends_on_mutable_globals": False,
            "mutable_globals": [],
            "lines_above": {},
            "is_lower_tf_array": False,
            "containing_func": "",
            "currency_node": None,
        }

    def _security_ta_tuple_element_field(self, name: str) -> str | None:
        """The result field a global names when a top-level tuple declaration
        binds it to an element of a TA tuple call (``[m, s, h] =
        ta.macd(...)``: ``s`` is ``signal``), else None."""
        fields = getattr(self, "_security_ta_tuple_fields_cache", None)
        if fields is None:
            fields = {}
            for stmt in self.ctx.ast.body:
                if not isinstance(stmt, TupleAssign):
                    continue
                site = self._get_ta_site(stmt.value)
                if site is None or not getattr(site, "returns_tuple", False):
                    continue
                names = TA_TUPLE_FIELDS.get(self._ta_name_from_site(site)) or []
                for index, element in enumerate(stmt.names):
                    if element != "_" and index < len(names):
                        fields[element] = names[index]
            self._security_ta_tuple_fields_cache = fields
        return fields.get(name)

    def _security_tuple_binding_names(self) -> frozenset[str]:
        """Names a top-level ``[a, b] = request.security(...)`` binds."""
        names = getattr(self, "_security_tuple_names_cache", None)
        if names is None:
            found: set[str] = set()
            for stmt in self.ctx.ast.body:
                if not (isinstance(stmt, TupleAssign)
                        and isinstance(stmt.value, FuncCall)):
                    continue
                func_name, namespace = self._resolve_callee(stmt.value.callee)
                if namespace == "request" and func_name == "security":
                    found.update(name for name in stmt.names if name != "_")
            names = frozenset(found)
            self._security_tuple_names_cache = names
        return names

    def _security_call_cpp_type(self, node: FuncCall) -> str:
        """How the one value of this ``request.security(...)`` call is held
        (its registered call carries the ``result_type``)."""
        return requested_value(self._security_call_for_request(node)["result_type"]).cpp

    def _security_asked_constants(self, item: dict) -> list | None:
        """The values that a request has from the chart's first bar on, one for each
        part it asks for, or None. A request that can leave a bar without a value,
        change the currency or ignore a wrong symbol starts without one."""
        info, asked = self._security_eval_info[item["sec_id"]], item["expr_node"]
        if info["gaps_on"] is not False or any(info[setting] is not None for setting in (
                "currency_node", "ignore_invalid_node", "count_expr")):
            return None
        if isinstance(asked, TupleLiteral):
            constants = [self._security_stated_value(part, alone=False)
                         for part in asked.elements]
        else:
            constants = [self._security_stated_value(asked)]
        return None if None in constants else constants

    def _security_stated_value(self, part, *, alone: bool = True):
        """The value of ``part``, if a request of it waits for no requested bar.

        That is recorded on TradingView for a number and a constant of the language,
        also in a tuple of such, and where the request asks for it ``alone`` for a
        name at the script's top that stands for a number or a text and that nothing
        writes again and for a function that gives a number. Recorded as waiting are
        an input, a sum with one in it and a name that an ``if`` could write. Nobody
        has recorded another value that never changes: a tuple with a name in it, a
        text or ``true`` in the request itself, a sum of two such names, ``math.pi``,
        a function that gives a text. These wait as in earlier versions."""
        from .constant_values import ConstantResolver

        if self._builtin_constant(part) is not None:
            return part
        kinds = NumberLiteral
        if alone:
            script = ConstantResolver.for_program(self, self.ctx.ast)
            index = script.index
            if index.refs.get(id(part), ("",))[0] == "global":
                part, kinds = script.immutable_source(part), (NumberLiteral, StringLiteral)
            elif id(part) in index.call_ids:
                name = index.call_target(part)
                function = index.funcs[name]
                if (name not in index.overloaded and not function.params
                        and len(function.body) == 1):
                    part = self._selection_terminal_expr(function.body)
        number = part.operand if isinstance(part, UnaryOp) and part.op == "-" else part
        return part if isinstance(number, kinds) else None

    def _security_state_name(self, sec_id: int, name: str) -> str:
        return f"_sec{sec_id}_{self._safe_name(name)}"

    def _security_init_flag_name(self, sec_id: int, name: str) -> str:
        """The optional whose presence says the request has a saved value.

        A saved ``na`` is a value too. Keep this member outside the namespace
        of the script's copies, including names such as ``level_initialized``.
        """
        return f"_pf_closed{self._security_state_name(sec_id, name)}"

    def _security_mutable_is_infinite(self, name: str) -> bool:
        """Whether the changed global ``name`` is a whole number held as a
        double (``_plan_index_int_reads``)."""
        decl = getattr(self._global_mutable_infos.get(name), "decl_node", None)
        return getattr(self, "_index_int_widths", {}).get((id(decl), name)) is not None

    def _security_cpp_type_for_mutable(self, name: str, info) -> str:
        if self._security_mutable_is_infinite(name):
            return "double"
        array = self._security_copied_array(name)
        if array is not None:
            return self._array_history_value_cpp_type(name) or self._type_spec_to_cpp(array)
        if getattr(info, "is_series", False):
            return self._series_type_for(name)
        return self._persistent_scalar_cpp_type(name, getattr(info, "pine_type", PineType.FLOAT))

    def _security_copy_store_cpp(self, name: str, info, value_node, value_cpp: str) -> str:
        """``value_cpp`` stored into a payload's copy of ``name``. Arithmetic
        that needs more than 53 bits gives a double (``_pf_wide_l``) and
        narrows na-preserving into an integer copy (quirk 9), as every integer
        store of it does -- the value's own, or one the payload expands a
        global into (``w := a`` over ``a = q * 7200000``), which only the
        emitted C++ shows."""
        cpp_type = self._security_cpp_type_for_mutable(name, info)
        declared = getattr(info, "declaration_type", None)
        if (declared is not None and cpp_type in _SECURITY_SCALAR_CPP
                and self._type_spec_to_cpp(declared) not in _SECURITY_SCALAR_CPP
                and not self._selection_node_is_na(value_node)):
            # The copy holds a number or a text, and an object, a map or a
            # matrix is neither. The script's own lines can run for the
            # request (requested_run.py).
            self._codegen_error(value_node, f"the payload reads '{name}' on the chart's bar")
        if cpp_type in ("int", "int64_t") and self._selection_node_is_na(value_node):
            return f"na<{cpp_type}>()"
        if (cpp_type in ("int", "int64_t")
                and (self._holds_na_aware_wide_double(value_node)
                     or "_pf_wide_l" in value_cpp)):
            return na_preserving_int_cast(value_cpp, cpp_type)
        if cpp_type == "int64_t" and value_node is not None:
            # A 32-bit integer (``int(na)``, a narrow global) stored into a
            # 64-bit copy: its na pattern widens to a finite number unless it
            # goes through the na-preserving store the chart's own slot uses.
            return self._security_local_value(value_cpp, value_node, cpp_type, ())
        if cpp_type == "std::string" and self._selection_node_is_na(value_node):
            # A bare na stored into a string copy is the string na, as it is
            # in a helper's string series and in the chart's own declaration:
            # the numeric na pushed into a series of strings failed g++.
            return "na<std::string>()"
        if self._security_copied_array(name) is not None and self._selection_node_is_na(value_node):
            # An array that is na holds nothing, as on the chart.
            return self._default_for_type(cpp_type)
        return value_cpp

    def _security_mutable_source_stmts(
        self, name: str, above: dict[str, int] | None = None,
    ) -> list[ASTNode]:
        """The lines that write the script's ``name`` and that a request
        repeats, those above it (``SecurityCallInfo.lines_above``). Without
        ``above``, it is the request being written."""
        info = self._global_mutable_infos.get(name)
        if info is None:
            return []
        if above is None:
            above = getattr(self, "_active_security_lines_above", {})
        return list((getattr(info, "source_stmts", []) or [])[:above.get(name)])

    def _security_relevant_top_level_stmts(
        self, mutable_globals: list[str], above: dict[str, int],
    ) -> list[ASTNode]:
        if not mutable_globals:
            return []
        source_ids: set[int] = set()
        for name in mutable_globals:
            for stmt in self._security_mutable_source_stmts(name, above):
                source_ids.add(id(stmt))
        return [stmt for stmt in self.ctx.ast.body if id(stmt) in source_ids]

    def _rewrite_security_cpp(
        self,
        cpp: str,
        sec_id: int,
        security_mutable_names: set[str],
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None = None,
    ) -> str:
        # The names below are C++ tokens of the rendered text: a string
        # literal's contents (``"bull"`` beside a helper local ``bull``) stay.
        # Fixed lambda return types and the exact emitted calendar suffixes
        # contain no Pine value reads. Protect them before rebinding values,
        # including in nested lambdas; argument initializers and other lambda
        # bodies remain outside. Comments and literals participate so their
        # signature-like text cannot hide a value read from substitution.
        parts: list[tuple[str, bool]] = []
        last = 0
        for match in _SECURITY_CPP_SCOPES.finditer(cpp):
            if (match.group("return_type") is None
                    and match.group(0) not in TIMEZONE_LAMBDA_BODIES):
                continue
            parts.append((cpp[last:match.start()], False))
            parts.append((match.group(0), True))
            last = match.end()
        parts.append((cpp[last:], False))

        def protect_references() -> None:
            regions: list[tuple[str, bool]] = []
            for text, protected in parts:
                if protected:
                    regions.append((text, True))
                    continue
                last = 0
                for match in _SECURITY_HELPER_SERIES_REGIONS.finditer(text):
                    if match.group("reference") is None:
                        continue
                    regions.append((text[last:match.start()], False))
                    regions.append((match.group(0), True))
                    last = match.end()
                regions.append((text[last:], False))
            parts[:] = regions

        # The expression visitor may have rendered storage before this pass.
        protect_references()

        def sub(pattern: str, repl: str) -> None:
            for index, (text, protected) in enumerate(parts):
                if protected:
                    continue
                out, last = [], 0
                for match in _SECURITY_CPP_LITERALS.finditer(text):
                    out.append(re.sub(pattern, repl, text[last:match.start()]))
                    out.append(match.group(0))
                    last = match.end()
                out.append(re.sub(pattern, repl, text[last:]))
                parts[index] = ("".join(out), protected)
            # This substitution can introduce storage that later names must
            # not reinterpret as Pine value reads.
            protect_references()

        # Bind the whole clock to the bar being evaluated. Several requested
        # opens can share a chart bar, so its previous open cannot stand in
        # for the previous print in the active feed.
        sub(r"\bcurrent_bar_\.", "bar.")
        sub(r"\bprev_bar_timestamp_\b", 'pine_time_offset(bar.timestamp, 1, "", "", "", 0, false)')
        # A copy's fixed argument is worked out while no evaluation runs.
        sub(r"\bscript_tf_\b", self._ta_payload_timeframe(sec_id).replace("\\", r"\\")
            if getattr(self, "_security_fixed_argument", False)
            else "pineforge::source::PineStrategyHost::session_timeframe()")
        string_globals = getattr(getattr(self, "ctx", None), "requested_string_history_globals", {})
        for name in sorted(security_mutable_names, key=len, reverse=True):
            if name in string_globals:
                # Already bound by AST identity, including inside builtins.
                # A text substitution here would also rename ``bar.close``
                # in the initializer of a script variable named ``close``.
                continue
            info = self._global_mutable_infos.get(name)
            if info is None:
                continue
            # After a dot or ``::`` stands a member: a script variable called
            # ``size`` is not the ``.size()`` of a list, nor ``vector`` the
            # list's type.
            spelled = rf"(?<!\.)(?<!::)\b{re.escape(self._safe_name(name))}\b"
            state = self._security_state_name(sec_id, name)
            if getattr(info, "is_series", False):
                sub(rf"{spelled}(?=\s*\[)", state)
                sub(rf"{spelled}(?!\s*\[)", f"{state}[0]")
            else:
                sub(spelled, state)
        # What each name means here: a function reads no local of the function
        # that called it.
        for name in dict.fromkeys(
                name for frame in helper_binding_stack or () for name in frame):
            context = self._security_lookup_helper_binding_context(name, helper_binding_stack)
            if context is None or not isinstance(context[0], str):
                continue
            bound = context[0]
            # Match the expression visitor's C++ spelling, as the
            # mutable-global rewrite above does.
            spelled = rf"(?<!\.)(?<!::)\b{re.escape(self._safe_name(name))}\b"
            series_name = self._security_series_binding_target(bound)
            if series_name is not None:
                ref = self._security_helper_series_ref(series_name)
                sub(
                    rf"{spelled}(?=\s*\[)",
                    ref.replace("\\", "\\\\"),
                )
                sub(
                    rf"{spelled}(?!\s*\[)",
                    self._security_helper_series_value(
                        series_name, "0"
                    ).replace("\\", "\\\\"),
                )
            else:
                sub(spelled, bound)
        return "".join(text for text, _protected in parts)

    def _security_lookup_helper_binding(
        self,
        name: str,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
    ):
        resolved = self._security_lookup_helper_binding_context(
            name, helper_binding_stack
        )
        return resolved[0] if resolved is not None else None

    # Depth of the helper-local value re-walks under way in
    # ``_collect_security_ta_binding_stacks``, and the values that the
    # outermost of them has walked.
    _security_local_rewalks = 0
    _security_local_walked: dict = {}

    def _security_hands_on(self, name: str, bound) -> bool:
        """Whether a frame gives ``name`` a name of the calling function that
        is spelled the same: that function's own frame says what it holds.

        The script's variable is a value like any other. A parameter that is
        called like the variable it is given stands for that variable."""
        return (isinstance(bound, Identifier) and bound.name == name
                and not self._security_identifier_is_global_binding(bound))

    def _security_frames_naming(
        self,
        name: str,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
    ):
        """Each frame that holds ``name``, the nearest first, with the stack it
        stands in.

        A function reads its own names and the script's, so the frames end with
        that of its call. Only a parameter that hands on a name of the caller
        goes further, into the caller's frames.
        """
        frames = helper_binding_stack or ()
        index = len(frames)
        while index:
            index -= 1
            frame = frames[index]
            if name in frame:
                yield frame, frames
                if (isinstance(frame, _SecurityHelperArgumentFrame)
                        and self._security_hands_on(name, frame[name])):
                    frames = frame.caller_stack
                    index = len(frames)
                    continue
            if isinstance(frame, _SecurityHelperArgumentFrame) and frame.call is not None:
                return

    def _security_binding_is_helper_local(
        self,
        name: str,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
    ) -> bool:
        """Whether ``name`` resolves (as ``_security_lookup_helper_binding_context``
        does) to a helper's local, not to a helper's argument."""
        for frame, _frames in self._security_frames_naming(name, helper_binding_stack):
            if self._security_hands_on(name, frame[name]):
                continue
            return not isinstance(frame, _SecurityHelperArgumentFrame)
        return False

    def _security_lookup_helper_binding_context(
        self,
        name: str,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
    ):
        """Return ``(bound_value, lexical_stack_for_value)``.

        Ordinary helper-local bindings are authored in the current stack.
        Callee argument bindings are authored in the caller stack captured by
        ``_SecurityHelperArgumentFrame`` and must be expanded there.
        """
        for frame, frames in self._security_frames_naming(name, helper_binding_stack):
            bound = frame[name]
            if self._security_hands_on(name, bound):
                continue
            lexical_stack = (
                frame.caller_stack
                if isinstance(frame, _SecurityHelperArgumentFrame)
                # A local's value reads the names as its own line does.
                else getattr(frame, "written", {}).get(name, frames)
            )
            return bound, lexical_stack
        return None

    # The binding stack in which the names of the lines being written are read.
    _security_names: tuple = ()

    def _security_held(self, value, bindings) -> tuple:
        """What ``value`` stands for in the end, with the binding stack it is
        written in. A parameter stands for what it was given, however often
        that was handed on, and a variable of the evaluator for its C++ name."""
        for _ in range(64):
            if (not isinstance(value, Identifier)
                    or self._security_identifier_is_global_binding(value)):
                break
            binding = self._security_lookup_helper_binding_context(value.name, bindings)
            if binding is None:
                break
            value, bindings = binding
        return value, bindings

    def _security_in(self, bindings, question, node):
        """``question(node)`` about a node written where ``bindings`` stand."""
        saved = self._security_names
        self._security_names = bindings or ()
        try:
            return question(node)
        finally:
            self._security_names = saved

    def _security_given_copy(self, names) -> FunctionCopy | None:
        """The copy of a function that the lines written where ``names`` stand
        belong to, with the kinds that its call hands over. None outside of a
        function."""
        place = next((place for place in reversed(range(len(names)))
                      if getattr(names[place], "call", None) is not None), None)
        if place is None:
            return None
        frame = names[place]
        if frame.given is None:
            info = frame.func_info
            handed = {
                name: self._security_in(part.caller_stack, self._is_number_here, value)
                for part in names[place:] if isinstance(part, _SecurityHelperArgumentFrame)
                for name, value in part.items()}
            frame.given = FunctionCopy(
                info.name,
                self._security_in(
                    frame.caller_stack,
                    partial(self._callable_target_callsite_idx, info), frame.call),
                tuple(map(handed.get, info.node.params)))
        return frame.given

    def _security_name_spec(self, name: Identifier) -> TypeSpec | None:
        """The type of the array, matrix or map that a name of a requested
        function holds: one the evaluator made, or the one its parameter was
        given, itself a name perhaps. None for any other name."""
        binding = (None if self._security_identifier_is_global_binding(name) else
                   self._security_lookup_helper_binding_context(name.name, self._security_names))
        if binding is None:
            return None
        bound, bindings = binding
        if isinstance(bound, str):
            return self._security_local_specs.get(bound)
        specs = self._security_given_specs
        key = (id(bound), id(bindings))
        if key not in specs:
            # Asked again on the way, the name says nothing. The answer keeps
            # both objects, so that their ids name no others.
            specs[key] = (None, bound, bindings)
            spec = self._security_in(bindings, self._type_spec_from_expr, bound)
            if spec is not None and spec.kind in _SECURITY_COLLECTION_VALUES:
                specs[key] = (spec, bound, bindings)
        return specs[key][0]

    def _security_holds_text(self, node) -> bool:
        """Whether ``node`` is a name of a requested function that holds a
        text, or the past of one: a local, or a parameter that was given a
        text, itself a name perhaps."""
        name = node.object if isinstance(node, Subscript) else node
        if not isinstance(name, Identifier) or self._security_identifier_is_global_binding(name):
            return False
        binding = self._security_lookup_helper_binding_context(name.name, self._security_names)
        if binding is None:
            return False
        bound, bindings = binding
        if isinstance(bound, str):
            return self._security_value_is_string(name, self._security_names, ())
        texts = self._security_given_texts
        key = (id(bound), id(bindings))
        if key not in texts:
            # As for the types above.
            texts[key] = (False, bound, bindings)
            texts[key] = (self._security_value_is_string(bound, bindings, ()), bound, bindings)
        return texts[key][0]

    def _security_given_element(self, name: Identifier) -> TypeSpec | None:
        """The type that what a parameter of a requested function was given
        has in a list (``_array_from_element_spec``). None for another name."""
        binding = (None if self._security_identifier_is_global_binding(name) else
                   self._security_lookup_helper_binding_context(name.name, self._security_names))
        if binding is None or isinstance(binding[0], str):
            return None
        bound, bindings = binding
        elements = self._security_given_elements
        key = (id(bound), id(bindings))
        if key not in elements:
            # As for the types above.
            elements[key] = (None, bound, bindings)
            elements[key] = (
                self._security_in(bindings, self._array_from_element_spec, bound), bound, bindings)
        return elements[key][0]

    def _security_given_type(self, node) -> str | None:
        """The C++ type of the value of a parameter without a type, or of a
        local made from one (``node`` reads or declares it). None where it
        isn't known."""
        bindings = self._security_names
        types = self._security_given_types
        key = (id(node), id(bindings))
        if key not in types:
            # As for the types above.
            types[key] = (None, node, bindings)
            try:
                given = self._security_argument_value_type(
                    node.value if isinstance(node, VarDecl) else node, bindings)
            except CompileError as error:
                if getattr(error, "limit", False):
                    raise
                # Refused where the value is written.
                given = None
            types[key] = (given, node, bindings)
        return types[key][0]

    def _security_given(self, node, bindings) -> tuple | None:
        """The array, matrix or map that a parameter of a requested function
        was given (``_security_held``). None for a node that is no such
        parameter."""
        if (not isinstance(node, Identifier)
                or self._security_identifier_is_global_binding(node)
                or not isinstance(
                    self._security_lookup_helper_binding(node.name, bindings), ASTNode)
                or self._security_in(bindings, self._security_name_spec, node) is None):
            return None
        return self._security_held(node, bindings)

    @staticmethod
    def _security_float_parameter(name, bindings) -> bool:
        for frame in reversed(bindings or ()):
            if name in frame:
                return name in getattr(frame, "float_parameters", ())
        return False

    def _security_index_reads_helper_local(
        self,
        index,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
    ) -> bool:
        """Whether a history index reads a helper-local name. The linear
        emitter binds a local to its C++ variable, so it lowers such an index
        at run time even where the prepasses could fold the local's value
        (``k = 0`` then ``src[k]``): they must declare the history it reads."""
        stack = [(index, helper_binding_stack or ())]
        for _ in range(4096):
            if not stack:
                return False
            n, frames = stack.pop()
            if isinstance(n, (list, tuple)):
                stack.extend((child, frames) for child in n)
                continue
            if not isinstance(n, ASTNode):
                continue
            if (isinstance(n, Identifier)
                    and not self._security_identifier_is_global_binding(n)):
                for frame in reversed(frames):
                    if n.name in frame:
                        if not isinstance(frame, _SecurityHelperArgumentFrame):
                            return True
                        # An argument: read it in the caller's scope, where
                        # it may be the caller's local (``f(close, k)``).
                        if isinstance(frame[n.name], ASTNode):
                            stack.append((frame[n.name], frame.caller_stack))
                        break
            stack.extend(
                (v, frames) for k, v in vars(n).items() if k != "annotations"
            )
        return True

    def _literal_int_for_security_index(self, node) -> int | None:
        """Integer index for bar-field[n] inside request.security (must be literal)."""
        if isinstance(node, NumberLiteral):
            v = node.value
            if isinstance(v, bool):
                return None
            if float(v) == int(v):
                return int(v)
            return None
        if (
            isinstance(node, UnaryOp)
            and node.op == "-"
            and isinstance(node.operand, NumberLiteral)
        ):
            v = -node.operand.value
            if float(v) == int(v):
                return int(v)
            return None
        return None

    def _fold_security_const_bool(
        self,
        node,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None = None,
        memo=None,
    ) -> bool | None:
        """Fold boolean literals and operations on them through their bindings."""
        if memo is None:
            memo = BindingMemo()
        if isinstance(node, BoolLiteral):
            return bool(node.value)
        if isinstance(node, UnaryOp) and node.op == "not":
            inner = self._fold_security_const_bool(
                node.operand, helper_binding_stack, memo
            )
            return None if inner is None else (not inner)
        if isinstance(node, BinOp) and node.op in ("and", "or"):
            left = self._fold_security_const_bool(
                node.left, helper_binding_stack, memo
            )
            right = self._fold_security_const_bool(
                node.right, helper_binding_stack, memo
            )
            if left is None or right is None:
                return None
            return (left and right) if node.op == "and" else (left or right)
        if isinstance(node, Identifier):
            binding = None
            if not self._security_identifier_is_global_binding(node):
                binding = self._security_lookup_helper_binding_context(
                    node.name, helper_binding_stack
                )
            if binding is not None:
                bound, bound_stack = binding
                if isinstance(bound, str):
                    return None
                # A parameter reads its argument in the caller's stack.
                key = ("bound", id(bound), tuple(map(id, bound_stack or ())))
                return memo.read(key, lambda: self._fold_security_const_bool(
                    bound, bound_stack, memo))
            param_binding = self._security_index_param_callsite_binding(node)
            if param_binding is not None:
                return memo.read(("param", id(param_binding)),
                                 lambda: self._fold_security_const_bool(param_binding, (), memo))
            global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
            if (
                self._security_identifier_is_global_binding(node)
                and node.name in global_expr_map
                and node.name not in self._global_mutable_infos
            ):
                return memo.read(("global", node.name), lambda: self._fold_security_const_bool(
                    global_expr_map[node.name], (), memo))
        return None

    def _resolve_security_index_literal(
        self,
        node,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None = None,
        resolving: set[str] | None = None,
    ) -> int | None:
        """Return a fixed offset, or None to evaluate it on the requested bar."""
        direct = self._literal_int_for_security_index(node)
        if direct is not None:
            return direct
        if resolving is None:
            resolving = set()
        if isinstance(node, Identifier):
            binding = None
            if not self._security_identifier_is_global_binding(node):
                binding = self._security_lookup_helper_binding_context(
                    node.name, helper_binding_stack
                )
            if binding is not None:
                bound, bound_stack = binding
                if isinstance(bound, str):
                    return None
                return self._resolve_security_index_literal(
                    bound, bound_stack, resolving
                )
            param_key = f"param:{id(node)}"
            param_binding = self._security_index_param_callsite_binding(node)
            if param_binding is not None and param_key not in resolving:
                return self._resolve_security_index_literal(
                    param_binding, (), resolving | {param_key}
                )
            global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
            if (
                self._security_identifier_is_global_binding(node)
                and node.name in global_expr_map
                and node.name not in self._global_mutable_infos
                and node.name not in resolving
            ):
                resolving.add(node.name)
                out = self._resolve_security_index_literal(
                    global_expr_map[node.name], (), resolving
                )
                resolving.remove(node.name)
                return out
            return None
        if isinstance(node, Ternary):
            cond = self._fold_security_const_bool(node.condition, helper_binding_stack)
            if cond is None:
                return None
            chosen = node.true_val if cond else node.false_val
            return self._resolve_security_index_literal(
                chosen, helper_binding_stack, resolving
            )
        return None

    def _security_index_bounds(self, read: Subscript, bindings) -> tuple[int | None, int | None]:
        """The fixed offset, if any, and how far back to keep values.

        An offset chosen on the bar can still have a known upper bound.
        Leave an unbounded read to the usual limit for its series.
        """
        index = read.index
        if self._security_index_reads_helper_local(index, bindings):
            return None, None
        offset = self._resolve_security_index_literal(index, bindings)
        if offset is not None:
            if offset < 0:
                # A different way of evaluating the request cannot make a
                # future bar available. Check the chosen offset, not either
                # arm used only to size the history below.
                source, _ = self._security_index_expression(read.object, bindings)
                message = (
                    "request.security() TA history index must be non-negative"
                    if self._get_ta_site(source) is not None else
                    "request.security() bar-field history index must be non-negative"
                )
                raise limit_error(message, read.loc or index.loc, Phase.CODEGEN)
            return offset, offset
        value, stack = self._security_index_expression(index, bindings)
        if not isinstance(value, Ternary):
            return None, None
        yes = self._resolve_security_index_literal(value.true_val, stack)
        no = self._resolve_security_index_literal(value.false_val, stack)
        if yes is None or no is None:
            return None, None
        return None, max(yes, no)

    def _security_identifier_is_global_binding(self, node: Identifier) -> bool:
        """Whether this exact identifier AST resolved to a global binding.

        ``global_expr_map`` is keyed only by spelling.  Consulting it without
        node provenance lets a UDF parameter, block local, or loop iterator
        capture a same-named global input after analysis scopes have unwound.
        A global's read that ``security_contexts`` put in a helper's copy is
        one too where the analyzer bound nothing: the global is declared
        after the helper (``GLOBAL_ANNOTATION``).
        """
        if id(node) in getattr(self, "_security_rebind_local_ident_ids", ()):
            return False
        scopes = getattr(self.ctx, "identifier_binding_scopes", {}) or {}
        scope = scopes.get(id(node))
        return scope == "global" or (
            scope is None and bool((node.annotations or {}).get(GLOBAL_ANNOTATION))
        )

    def _security_warn_unbound_param(self, node: Identifier) -> str | None:
        """Warn once that a payload reads the history of a parameter of the
        helper holding the request, which nothing binds in the evaluator (a
        class method): it reads ``na``, or a global of the parameter's name.
        ``security_contexts`` puts the argument in the parameter's place where
        the requested bars recompute it; for every other argument the request
        needs lines of its own (``requested_lines``), and one that can't have
        them keeps this lowering. A helper no top-level statement reaches never
        runs, and does not warn. Gives that ``na`` in the parameter's type,
        None where the evaluator reads something else."""
        scopes = getattr(self.ctx, "identifier_binding_scopes", {}) or {}
        scope = scopes.get(id(node))
        if not isinstance(scope, str) or not scope.startswith("func_"):
            return None
        func_info = self._func_info_map.get(scope[5:])
        if (
            func_info is None
            or func_info.node is None
            or node.name not in func_info.node.params
            or (node.annotations or {}).get(UNREACHED_ANNOTATION)
        ):
            return None
        # The C++ names the parameter: a global of that name is read instead.
        is_global = node.name in (getattr(self.ctx, "global_expr_map", {}) or {}) or (
            node.name in self._global_mutable_infos
        )
        index, kinds = func_info.node.params.index(node.name), func_info.param_types
        kind = kinds[index] if index < len(kinds) else PineType.UNKNOWN
        spec = self._call_param_spec(func_info, index, None)
        if spec is not None and spec.name in SCALAR_TYPE_NAMES:
            kind = PineType(spec.name)
        missing = (None if is_global or spec is not None and spec.kind != "primitive"
                   else requested_value(kind).missing)
        # A helper's copies (``h__pfctx1``) share the authored read: warn once.
        helper = re.sub(r"__pfctx\d+$", "", scope[5:])
        key = (helper, node.name, getattr(node.loc, "line", None), getattr(node.loc, "col", None))
        warned = getattr(self, "_security_warned_params", None)
        if warned is None:
            warned = self._security_warned_params = set()
        if key in warned:
            return missing
        warned.add(key)
        reads = f"the global '{node.name}' instead" if is_global else "na"
        self._codegen_warning(
            node,
            f"request.security payload reads the history of '{node.name}', a "
            f"parameter of '{helper}' whose argument PineForge does not "
            f"recompute on the requested bars: it reads {reads}",
        )
        return missing

    def _security_index_param_callsite_binding(self, node: Identifier):
        """Resolve one UDF parameter index from its call sites, conservatively.

        A request.security evaluator is a class method, so a parameter of the
        UDF that *contains* the request call is not otherwise in scope there.
        Reuse the established timeframe-callsite model for the narrow offset
        case: one call site is exact; several are accepted only where each
        passes the same value.  Mixed bindings fail closed instead of sharing
        one evaluator across different offsets.
        """
        scopes = getattr(self.ctx, "identifier_binding_scopes", {}) or {}
        scope = scopes.get(id(node))
        if not isinstance(scope, str) or not scope.startswith("func_"):
            return None
        func_name = scope[5:]
        func_info = self._func_info_map.get(func_name)
        if (
            func_info is None
            or func_info.node is None
            or node.name not in func_info.node.params
        ):
            return None
        # A parameter is only equal to its call-site argument until the UDF
        # reassigns it.  Specializing a later ``ta.*[param]`` from the authored
        # call argument would otherwise ignore legal ``param := ...`` writes
        # and silently select the wrong requested-context history bar.
        for child in self._walk_ast(func_info.node):
            if (
                isinstance(child, Assignment)
                and isinstance(child.target, Identifier)
                and child.target.name == node.name
            ):
                return None
            if isinstance(child, VarDecl) and child.name == node.name:
                return None
            if isinstance(child, TupleAssign) and node.name in child.names:
                return None
            if isinstance(child, ForStmt) and child.var == node.name:
                return None
            if isinstance(child, ForInStmt) and (
                child.var == node.name or node.name in (child.vars or [])
            ):
                return None
        param_index = list(func_info.node.params).index(node.name)
        bound_args = []
        for call in self._walk_ast(self.ctx.ast):
            if not (
                isinstance(call, FuncCall)
                and isinstance(call.callee, Identifier)
                and call.callee.name == func_name
            ):
                continue
            arg = call.args[param_index] if param_index < len(call.args) else None
            if node.name in call.kwargs:
                arg = call.kwargs[node.name]
            if arg is None:
                return None
            bound_args.append(arg)
        if not bound_args:
            return None

        first = bound_args[0]

        def same_value(other) -> bool:
            """One spelling is one value where all its names are global or
            built in. An input made in the call is another at every call."""
            return other is first or (
                context_key(other) == context_key(first)
                and not any(
                    self._is_input_call(part) if isinstance(part, FuncCall)
                    else isinstance(part, Identifier)
                    and not self._security_identifier_is_global_binding(part)
                    and scopes.get(id(part)) is not None
                    for argument in (first, other)
                    for part in self._walk_ast(argument)
                )
            )

        return first if all(map(same_value, bound_args)) else None

    def _security_index_expression(
        self,
        node,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
    ):
        """The expression a history offset's name stands for, with the
        lexical stack that expression was written in.

        Follows a helper's parameter to its argument, a parameter of the
        function that holds the request to what all of its calls pass, and an
        immutable global to its value. Rendering the name itself under a
        helper's stack would let a same-named parameter capture a global, and
        the evaluator cannot name a parameter of the function it was written
        in. A mutable global has requested state of its own and stays a name.
        """
        global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
        for _ in range(64):
            if not isinstance(node, Identifier):
                break
            if not self._security_identifier_is_global_binding(node):
                bound, stack = (
                    self._security_lookup_helper_binding_context(
                        node.name, helper_binding_stack)
                    or (self._security_index_param_callsite_binding(node), ())
                )
            elif node.name in self._global_mutable_infos:
                break
            else:
                bound, stack = global_expr_map.get(node.name), ()
            if not isinstance(bound, ASTNode):
                break
            node, helper_binding_stack = bound, stack
        return node, helper_binding_stack

    _SECURITY_STABLE_INT_MATH = frozenset({"round", "floor", "ceil"})
    _SECURITY_STABLE_SAME_MATH = frozenset({"abs", "max", "min"})
    _SECURITY_STABLE_FLOAT_MATH = frozenset({
        "sqrt", "pow", "log", "log10", "exp", "avg", "sin", "cos", "tan",
        "asin", "acos", "atan", "todegrees", "toradians", "round_to_mintick",
        "sign",
    })

    def _security_stable_value_type(
        self,
        node,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
        depth: int = 0,
    ) -> str | None:
        """Pine type (``int``/``float``/``bool``/``string``) of a bar-invariant
        request.security expression, else None.

        Admits literals, ``input.*`` values, ``timeframe.multiplier``, and
        math, casts, arithmetic, comparisons and ternaries over those, reached
        through helper parameters and immutable globals by their lexical
        binding -- a block local or loop variable sharing a global's name is
        not the global. Mutable globals (``var``, reassigned) stay out, and
        so do parameters of the function that holds the request
        (``_security_index_expression`` follows one that is the whole offset).
        """
        if node is None or depth > 64:
            return None
        nxt = depth + 1
        if isinstance(node, NumberLiteral):
            if isinstance(node.value, bool):
                return None
            return "float" if isinstance(node.value, float) else "int"
        if isinstance(node, BoolLiteral):
            return "bool"
        if isinstance(node, StringLiteral):
            return "string"
        if isinstance(node, Identifier):
            if not self._security_identifier_is_global_binding(node):
                binding = self._security_lookup_helper_binding_context(
                    node.name, helper_binding_stack
                )
                if binding is None or isinstance(binding[0], str):
                    return None
                return self._security_stable_value_type(binding[0], binding[1], nxt)
            if node.name in self._global_mutable_infos:
                return None
            global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
            if node.name not in global_expr_map:
                return None
            return self._security_stable_value_type(global_expr_map[node.name], (), nxt)
        if isinstance(node, MemberAccess):
            if (isinstance(node.object, Identifier)
                    and node.object.name == "timeframe"
                    and node.member == "multiplier"):
                return "int"
            return None
        if isinstance(node, UnaryOp):
            operand = self._security_stable_value_type(node.operand, helper_binding_stack, nxt)
            if node.op == "not":
                return "bool" if operand == "bool" else None
            return operand if operand in ("int", "float") else None
        if isinstance(node, BinOp):
            left = self._security_stable_value_type(node.left, helper_binding_stack, nxt)
            right = self._security_stable_value_type(node.right, helper_binding_stack, nxt)
            if left is None or right is None:
                return None
            if node.op in ("and", "or"):
                return "bool" if left == right == "bool" else None
            if node.op in ("==", "!=", "<", ">", "<=", ">="):
                return "bool"
            numeric = {left, right} <= {"int", "float"}
            if node.op in ("+", "-", "*", "%") and numeric:
                return "int" if left == right == "int" else "float"
            if node.op == "/" and numeric:
                return "float"
            return None
        if isinstance(node, Ternary):
            if self._security_stable_value_type(
                node.condition, helper_binding_stack, nxt
            ) != "bool":
                return None
            arms = {
                self._security_stable_value_type(node.true_val, helper_binding_stack, nxt),
                self._security_stable_value_type(node.false_val, helper_binding_stack, nxt),
            }
            if None in arms:
                return None
            if len(arms) == 1:
                return arms.pop()
            return "float" if arms <= {"int", "float"} else None
        if isinstance(node, FuncCall):
            func_name, namespace = self._resolve_callee(node.callee)
            if namespace == "input":
                return {
                    "int": "int", "float": "float", "bool": "bool",
                    "string": "string", "timeframe": "string",
                }.get(func_name)
            args = [
                self._security_stable_value_type(arg, helper_binding_stack, nxt)
                for arg in node.args
            ]
            if node.kwargs or not args or None in args:
                return None
            if namespace is None and func_name in ("int", "float"):
                return func_name if args[0] in ("int", "float") else None
            if namespace == "math" and set(args) <= {"int", "float"}:
                if func_name in self._SECURITY_STABLE_INT_MATH:
                    # ``math.round(x, precision)`` is a float.
                    return "int" if len(args) == 1 else "float"
                if func_name in self._SECURITY_STABLE_SAME_MATH:
                    return "int" if set(args) == {"int"} else "float"
                if func_name in self._SECURITY_STABLE_FLOAT_MATH:
                    return "float"
            return None
        return None

    def _security_direct_history(self, bound) -> Identifier | None:
        """The bar's field or the variable whose series on the requested bars
        an argument names, also with an offset of its own, else None."""
        receiver = bound.object if isinstance(bound, Subscript) else bound
        if not isinstance(receiver, Identifier):
            return None
        return (receiver if self._security_bar_history_field(receiver) is not None
                else self._security_bound_global_history(receiver))

    def _security_refuse_parameter_past(self, read: Subscript) -> None:
        self._codegen_error(
            read,
            "request.security helper-parameter history currently requires "
            "a direct OHLC/time bar-series binding",
        )

    def _compose_security_helper_history_subscript(
        self,
        bound,
        local_index,
        source_node,
        helper_binding_stack=(),
    ) -> Subscript | _SecurityArgumentHistoryRead:
        """Apply helper-local history to the series the caller supplied.

        A declared global, like a bar field, already has an identity on the
        requested clock. Only other expressions need per-call sampling.
        """
        direct = self._security_direct_history(bound)
        if isinstance(bound, Subscript):
            if direct is None:
                sampled = self._security_derived_argument_history(
                    bound, source_node, helper_binding_stack)
                if sampled is not None:
                    return sampled
                self._security_refuse_parameter_past(source_node)
            bound_idx = self._literal_int_for_security_index(bound.index)
            local_idx = self._literal_int_for_security_index(local_index)
            if bound_idx is not None and local_idx is not None:
                combined_index = NumberLiteral(value=bound_idx + local_idx)
            else:
                combined_index = BinOp(
                    left=bound.index,
                    op="+",
                    right=local_index,
                )
            if self._history_capacity is not None:
                combined_index.loc = source_node.index.loc or source_node.loc
            return Subscript(object=direct, index=combined_index)
        if direct is not None:
            return Subscript(object=direct, index=local_index)
        sampled = self._security_derived_argument_history(
            bound, source_node, helper_binding_stack)
        if sampled is not None:
            return sampled
        self._security_refuse_parameter_past(source_node)

    def _security_bound_global_history(self, receiver: Identifier) -> Identifier | None:
        """Return one receiver per global and request when composing ``g[k]``.

        Its index belongs to the helper and can differ at every call. The
        series belongs to the global: discover one sample per evaluator,
        keyed by the binding, not by the synthetic subscript's identity.
        A word of the clock (``f(hour)``) is one that no line declares.
        """
        sec_id = getattr(self, "_security_arg_history_sec", None)
        if (sec_id is None or not self._security_identifier_is_global_binding(receiver)
                or not (self._security_variable_is_numeric(receiver.name)
                        if receiver.name in self.ctx.global_expr_map
                        else self._security_is_bar_word(receiver))):
            return None
        bindings = getattr(self, "_security_bound_history_globals", None)
        if bindings is None:
            bindings = self._security_bound_history_globals = {}
        if self._security_arg_history_discovering:
            return bindings.setdefault(sec_id, {}).setdefault(receiver.name, receiver)
        return bindings.get(sec_id, {}).get(receiver.name)

    def _security_bound_history_type(self, receiver: Identifier) -> str:
        family = self._variable_symbol(receiver.name).pine_type
        if family == PineType.INT:
            # A Pine int can exceed the exact range of a double. Its history
            # keeps it and its missing sentinel until consumption, and is a
            # double only where the number can be infinite, as its other reads
            # are.
            return self._index_int_read_type(receiver) or "int64_t"
        return PINE_TYPE_TO_CPP[family]

    def _security_history_sample(self, sec_id, meta, ta_results, mutable_names, lines) -> str:
        """The current requested value, in the type of its history slot. Of a
        ``sampled_global`` it is the value as the variable's line gives it."""
        obj, cpp_t = meta["object"], meta["type"]
        if meta.get("sampled_global") and cpp_t != "bool":
            cpp_t = "auto"
        current = f"_pf{meta['name']}_value"
        value = self._security_arg_global_values.get(obj.name)
        if value == current:
            return current

        # A TA argument or a replayed statement can read this sample before
        # the usual history writes. Declare it once in the evaluator's scope
        # (``_security_declare_in_evaluator``), so that every other read and
        # the final history write can share it. An expression-only context
        # (e.g. a TA constructor) needs the value directly; it cannot name an
        # evaluator local.
        target = getattr(self, "_security_sample_lines", None)
        declare = ((meta.get("bound_global") or meta.get("sampled_global"))
                   and target is not None and lines is not None)
        prelude = [] if declare else lines
        sampling = getattr(self, "_security_sampling_bound_globals", None)
        if sampling is None:
            sampling = self._security_sampling_bound_globals = set()
        if value is None and declare:
            # The initializer is the evaluator's own statement, whatever
            # helper block this read sits in: a sample or tuple temporary it
            # reads in turn is declared ahead of it, in the same lines.
            saved = (
                self._security_sample_lines,
                getattr(self, "_security_scope_path", ()),
                getattr(self, "_security_scope_opener", None),
                getattr(self, "_security_call_clock", None),
            )
            self._security_sample_lines = prelude
            self._security_scope_path = ()
            self._security_scope_opener = None
            self._security_call_clock = None
            sampling.add(obj.name)
            try:
                value = self._build_security_expr(
                    sec_id, obj, None, ta_results, set(), mutable_names, (), prelude,
                )
            finally:
                sampling.discard(obj.name)
                (self._security_sample_lines, self._security_scope_path,
                 self._security_scope_opener, self._security_call_clock) = saved
        elif value is None:
            sampling.add(obj.name)
            try:
                value = self._build_security_expr(
                    sec_id, obj, None, ta_results, set(), mutable_names, (), prelude,
                )
            finally:
                sampling.discard(obj.name)
        if cpp_t in ("int", "int64_t"):
            value = na_preserving_int_cast(value, cpp_t)
        elif cpp_t == "double":
            value = self._coerce_double_slot(value, None)
        if declare:
            prelude.append(f"        const {cpp_t} {current} = {value};")
            self._security_declare_in_evaluator(prelude)
            self._security_arg_global_values[obj.name] = current
            return current
        return value

    def _security_declare_in_evaluator(self, declared: list[str]) -> None:
        """Add statements every later line of the evaluator can name.

        They follow the lines the evaluator already holds, which define what
        their initializers read, and precede the outermost block still open
        in those lines (``_security_block_opener``): a declaration inside
        that block would end with it, ahead of a read after the block.
        """
        target = self._security_sample_lines
        opener = getattr(self, "_security_scope_opener", None)
        if opener is not None and opener[0] is target:
            index = opener[1]
            target[index:index] = declared
            opener[1] = index + len(declared)
        else:
            target.extend(declared)

    @contextmanager
    def _security_block_opener(self, lines: list[str] | None, index: int):
        """Record the insertion point before the outermost open C++ block in
        the evaluator's statement list, and restore it when that block ends."""
        saved = getattr(self, "_security_scope_opener", None)
        target = getattr(self, "_security_sample_lines", None)
        if (lines is not None and lines is target
                and (saved is None or saved[0] is not target)):
            self._security_scope_opener = [lines, index]
        try:
            yield
        finally:
            self._security_scope_opener = saved

    def _security_can_hoist_global_read(self, emitted_lines) -> bool:
        """Whether a global's first read inside a requested block can be
        hoisted to the evaluator's scope so every read on the requested bar
        shares one lowering."""
        return (
            getattr(self, "_security_sample_lines", None) is not None
            and emitted_lines is not None
        )

    def _security_global_has_expr_hist(self, sec_id: int, name: str) -> bool:
        """Whether ``name`` has a non-bound expression-history slot on
        ``sec_id``, whose double-lowering refusal stays active."""
        for (sid, _node_id), meta in getattr(
            self, "_security_expr_hist_by_node", {}
        ).items():
            if sid != sec_id or meta.get("bound_global"):
                continue
            obj = meta.get("object")
            if isinstance(obj, Identifier) and obj.name == name:
                return True
        return False

    def _security_argument_inventory(self, item: dict) -> dict:
        """Helper calls reached through scalar expression composition.

        Arguments and tuple elements are value edges. A global initializer
        has its own top-level clock, even when read through a lazy edge.
        Calls executed only in a lazy arm, helper bodies and method receivers
        retain their existing unconditional-call and dependency boundaries.
        A definition also reached outside these positions stays on the old path.
        """
        if (item.get("foreign") and not item.get("chart_only")
                or self._security_lone_heikinashi(item)
                or item.get("is_lower_tf_array")
                or not isinstance(item.get("tf_node"), StringLiteral)):
            return {}
        candidates, outside, seen = {}, set(), set()
        globals_ = getattr(self.ctx, "global_expr_map", {}) or {}
        global_reads, global_parents = {}, {}
        nested_request = False

        def walk(node, inventory: bool, result_history: bool = False,
                 conditional: bool = False, globals: tuple = ()) -> None:
            nonlocal nested_request
            if not isinstance(node, ASTNode):
                if isinstance(node, (list, tuple)):
                    for child in node:
                        walk(child, False)
                elif isinstance(node, dict):
                    for child in node.values():
                        walk(child, False)
                return
            key = (id(node), inventory, result_history, conditional,
                   tuple(n.name for n in globals))
            if key in seen:
                return
            seen.add(key)
            if self._budget is not None:
                self._budget.check(node.loc, Phase.CODEGEN)
            if (isinstance(node, FuncCall)
                    and self._effect_builtin_callee(node)[1] == "request"):
                nested_request = True
            if isinstance(node, Identifier):
                if (self._security_identifier_is_global_binding(node)
                        and node.name not in self._global_mutable_infos
                        and node.name in globals_):
                    global_reads.setdefault(node.name, node)
                    global_parents.setdefault(node.name, set()).update(
                        n.name for n in globals)
                    # The immediate declaration owns the expression. Keep
                    # parent edges separately so alias diamonds do not expand
                    # the walk once per path to the same initializer.
                    walk(globals_[node.name], inventory, result_history, False,
                         (node,))
                return
            if isinstance(node, BinOp) and node.op in (
                "+", "-", "*", "/", "%", "==", "!=", "<", ">", "<=", ">=",
                "and", "or",
            ):
                walk(node.left, inventory, result_history, conditional, globals)
                walk(node.right, inventory, result_history,
                     conditional or short_circuits(node), globals)
                return
            if isinstance(node, UnaryOp) and node.op in ("+", "-", "not"):
                walk(node.operand, inventory, result_history, conditional, globals)
                return
            if isinstance(node, Ternary):
                walk(node.condition, inventory, result_history, conditional, globals)
                walk(node.true_val, inventory, result_history, True, globals)
                walk(node.false_val, inventory, result_history, True, globals)
                return
            if isinstance(node, TupleLiteral):
                for element in node.elements:
                    walk(element, inventory, result_history, conditional, globals)
                return
            if isinstance(node, Subscript):
                # A root result-history spelling is inventoried for a
                # located refusal only; it is never admitted for sampling.
                walk(node.object, inventory, True, conditional, globals)
                walk(node.index, False)
                return
            if (isinstance(node, FuncCall) and isinstance(node.callee, Identifier)
                    and node.callee.name in self._func_names):
                if inventory and not conditional:
                    previous = candidates.get(id(node))
                    roots = {n.name: n for n in previous.globals} if previous else {}
                    roots.update((n.name, n) for n in globals)
                    candidates[id(node)] = _SecurityArgumentCall(
                        result_history or bool(previous and previous.result_history),
                        tuple(roots.values()))
                else:
                    outside.add(id(node))
                info = self._func_info_map.get(node.callee.name)
                if info is not None and info.node is not None:
                    walk(info.node.body, False)
                for argument in (*node.args, *node.kwargs.values()):
                    walk(argument, inventory, result_history, conditional, globals)
                return
            if isinstance(node, FuncCall):
                name, namespace = self._effect_builtin_callee(node)
                if (self._get_ta_site(node) is None
                        and (namespace, name) not in _SECURITY_IMPURE_CALLS
                        and ((namespace is None and name in _SECURITY_PURE_CALLS)
                             or namespace in _SECURITY_PURE_CALL_NAMESPACES)):
                    for argument in (*node.args, *node.kwargs.values()):
                        walk(argument, inventory, result_history, conditional, globals)
                    return
            # Stateful builtins, methods, statements and helper bodies keep
            # their dependency-aware lowering and existing admission rules.
            for name, value in vars(node).items():
                if name != "annotations":
                    walk(value, False)

        walk(item.get("expr_node"), True)
        if nested_request:
            return {}
        admitted = {}
        for key, value in candidates.items():
            if key in outside:
                continue
            names, pending = set(), [n.name for n in value.globals]
            while pending:
                name = pending.pop()
                if name not in names:
                    names.add(name)
                    pending.extend(global_parents.get(name, ()))
            admitted[key] = replace(value, globals=tuple(
                node for name, node in global_reads.items() if name in names))
        return admitted

    def _security_argument_call_is_conditional(self, root, target) -> bool:
        """A nested call reached through a branch, loop or once initializer."""
        seen = set()

        def walk(node, conditional=False):
            if isinstance(node, dict):
                return any(walk(child, conditional) for child in node.values())
            if isinstance(node, (list, tuple)):
                return any(walk(child, conditional) for child in node)
            if not isinstance(node, ASTNode):
                return False
            key = (id(node), conditional)
            if key in seen:
                return False
            seen.add(key)
            if self._budget is not None:
                self._budget.check(node.loc, Phase.CODEGEN)
            if node is target:
                return conditional
            conditional = conditional or isinstance(
                node, (IfStmt, SwitchStmt, ForStmt, ForInStmt, WhileStmt, Ternary)
            ) or (isinstance(node, BinOp) and short_circuits(node)) or (
                isinstance(node, VarDecl) and node.is_var)
            if isinstance(node, FuncCall) and isinstance(node.callee, Identifier):
                info = self._func_info_map.get(node.callee.name)
                if info is not None and info.node is not None:
                    if walk(info.node.body, conditional):
                        return True
            return any(walk(value, conditional) for name, value in vars(node).items()
                       if name != "annotations")

        info = self._func_info_map.get(root.callee.name)
        return info is not None and info.node is not None and walk(info.node.body)

    def _security_argument_producers(self, node, bindings=(), seen=None):
        """The argument's lexical producers, including global replay sources."""
        if seen is None:
            seen = set()
        if not isinstance(node, ASTNode) or id(node) in seen:
            return
        seen.add(id(node))
        yield node
        if isinstance(node, Identifier):
            binding = None if self._security_identifier_is_global_binding(node) else (
                self._security_lookup_helper_binding_context(node.name, bindings))
            if binding is not None and isinstance(binding[0], ASTNode):
                yield from self._security_argument_producers(binding[0], binding[1], seen)
            elif self._security_identifier_is_global_binding(node):
                if node.name in self._global_mutable_infos:
                    for stmt in self._security_mutable_source_stmts(node.name):
                        yield from self._security_argument_producers(stmt, (), seen)
                else:
                    value = (getattr(self.ctx, "global_expr_map", {}) or {}).get(node.name)
                    yield from self._security_argument_producers(value, (), seen)
            return
        if isinstance(node, FuncCall) and isinstance(node.callee, Identifier):
            info = self._func_info_map.get(node.callee.name)
            if info is not None and info.node is not None:
                plan = self._security_helper_call_plan(node, bindings)
                for stmt in (*plan["body"], plan["expr"]):
                    yield from self._security_argument_producers(
                        stmt, plan["binding_stack"], seen)
        for name, value in vars(node).items():
            if name == "annotations":
                continue
            children = value.values() if isinstance(value, dict) else (
                value if isinstance(value, (list, tuple)) else (value,))
            for child in children:
                yield from self._security_argument_producers(child, bindings, seen)

    def _security_argument_has_conditional_producer(self, node, bindings=()):
        """Pure selections are values; conditional TA/helper state is excluded."""
        seen = set()

        def walk(n, stack, conditional=False):
            if isinstance(n, dict):
                return any(walk(child, stack, conditional) for child in n.values())
            if isinstance(n, (list, tuple)):
                return any(walk(child, stack, conditional) for child in n)
            if not isinstance(n, ASTNode):
                return False
            key = (id(n), conditional, self._security_binding_stack_signature(stack))
            if key in seen:
                return False
            seen.add(key)
            if self._budget is not None:
                self._budget.check(n.loc, Phase.CODEGEN)
            if isinstance(n, Identifier):
                binding = None if self._security_identifier_is_global_binding(n) else (
                    self._security_lookup_helper_binding_context(n.name, stack))
                if binding is not None and isinstance(binding[0], ASTNode):
                    return walk(binding[0], binding[1], conditional)
                if (self._security_identifier_is_global_binding(n)
                        and n.name not in self._global_mutable_infos):
                    value = (getattr(self.ctx, "global_expr_map", {}) or {}).get(n.name)
                    return walk(value, (), conditional)
                return False
            if conditional and self._get_ta_site(n) is not None:
                return True
            if (isinstance(n, FuncCall) and isinstance(n.callee, Identifier)
                    and n.callee.name in self._func_names):
                plan = self._security_helper_call_plan(n, stack)
                if conditional and plan["mode"] != "expr":
                    return True
                if walk((*plan["body"], plan["expr"]), plan["binding_stack"], conditional):
                    return True
            conditional = conditional or isinstance(
                n, (Ternary, IfStmt, SwitchStmt, ForStmt, ForInStmt, WhileStmt)
            ) or (isinstance(n, BinOp) and short_circuits(n)) or (
                isinstance(n, VarDecl) and n.is_var)
            return any(walk(value, stack, conditional)
                       for name, value in vars(n).items() if name != "annotations")

        return walk(node, bindings)

    def _security_argument_value_type(self, node, bindings=(), depth=0):
        """Scalar family before C++'s generic operator inference loses ints."""
        if depth > 64 or node is None:
            return None
        # A parameter or a local has its value's type, and so has its past: a
        # variable of the script can be called like it and have another one.
        name = node.object if isinstance(node, Subscript) else node
        if isinstance(name, Identifier) and not self._security_identifier_is_global_binding(name):
            binding = self._security_lookup_helper_binding_context(name.name, bindings)
            if binding is not None and isinstance(binding[0], ASTNode):
                return self._security_argument_value_type(binding[0], binding[1], depth + 1)
            declaration = (self.ctx.identifier_binding_nodes.get(id(name))
                           if binding is not None else None)
            if isinstance(declaration, VarDecl):
                cpp_type = self._security_helper_series_type(declaration)
                return "int64_t" if cpp_type == "color" else cpp_type
        if isinstance(node, Identifier):
            if (self._security_identifier_is_global_binding(node)
                    and node.name not in self._global_mutable_infos
                    and node.name not in self._input_backed_vars):
                value = (getattr(self.ctx, "global_expr_map", {}) or {}).get(node.name)
                if value is not None:
                    return self._security_argument_value_type(value, (), depth + 1)
        if isinstance(node, BinOp):
            if node.op in ("==", "!=", "<", ">", "<=", ">=", "and", "or"):
                return "bool"
            left = self._security_argument_value_type(node.left, bindings, depth + 1)
            right = self._security_argument_value_type(node.right, bindings, depth + 1)
            if "std::string" in (left, right):
                return "std::string"
            if node.op != "/" and left in ("int", "int64_t") and right in ("int", "int64_t"):
                return "int64_t"
            return "double" if {left, right} <= {"double", "int", "int64_t"} else None
        if isinstance(node, UnaryOp):
            return ("bool" if node.op == "not" else
                    self._security_argument_value_type(node.operand, bindings, depth + 1))
        if isinstance(node, Ternary):
            arms = {self._security_argument_value_type(arm, bindings, depth + 1)
                    for arm in (node.true_val, node.false_val)}
            if arms <= {"int", "int64_t"}:
                return "int64_t"
            if arms <= {"double", "int", "int64_t"}:
                return "double"
            return next(iter(arms)) if len(arms) == 1 else None
        if (isinstance(node, FuncCall) and isinstance(node.callee, Identifier)
                and node.callee.name in self._func_names):
            plan = self._security_helper_call_plan(node, bindings)
            if plan["mode"] == "expr":
                return self._security_argument_value_type(
                    plan["expr"], plan["binding_stack"], depth + 1)
        return self._security_in(bindings, self._infer_type, node)

    def _security_derived_argument_history(self, bound, read, bindings):
        """Shared admission/refusal at BOTH composer callers and in BOTH modes.

        Only an old composer error reaches here. Outside the position
        inventory return None, leaving its exact PF-E3011 with its caller.
        Plans are replaced as frozen values during declaration discovery;
        evaluator emission only reads them (snapshot/restore is two deep).
        """
        sec_id = getattr(self, "_security_arg_history_sec", None)
        inventory = getattr(self, "_security_arg_inventory", {}).get(sec_id, {})
        owner = next((frame for frame in reversed(bindings or ())
                      if read.object.name in frame), None)
        if (not isinstance(owner, _SecurityHelperArgumentFrame)
                or owner.call is None or owner.method):
            return None
        info = self._func_info_map[owner.call.callee.name]
        if read.object.name not in self.ctx.func_series_vars.get(info.name, ()):
            return None
        frames = [frame for frame in bindings or ()
                  if isinstance(frame, _SecurityHelperArgumentFrame)]
        roots = [frame for frame in frames if id(frame.call) in inventory]
        if not roots or any(frame.method for frame in frames):
            return None
        root = roots[0]
        # Feed and nested-request boundaries retain the old refusal.
        producers = tuple(self._security_argument_producers(bound, owner.caller_stack))
        if any(isinstance(n, FuncCall)
               and self._resolve_callee(n.callee)[1] == "request" for n in producers):
            return None
        offset = self._resolve_security_index_literal(read.index, bindings)
        index_nodes = tuple(self._security_argument_producers(read.index, bindings))
        if any(isinstance(n, Identifier)
               and self._security_identifier_is_global_binding(n)
               and (n.name in self._input_backed_vars
                    or n.name in self._global_mutable_infos) for n in index_nodes):
            offset = None
        self._check_history_capacity_offset(offset, read.index)
        # Invalid literal offsets keep their existing refusal, including its
        # wording/code, rather than becoming a new support restriction.
        if (offset is not None and offset < 0) or (
                isinstance(read.index, NumberLiteral)
                and self._literal_int_for_security_index(read.index) is None):
            return None
        if offset is None:
            self._codegen_error(
                read,
                "request.security helper-parameter history currently requires "
                "a direct OHLC/time bar-series binding; derived helper-parameter "
                "history requires a non-negative constant integer offset",
            )
        capacity = max(offset + 1, self._max_bars_back_cap or 0,
                       self._history_capacity or 0)
        # Series takes an int, then converts it to size_t. Never wrap/clamp.
        if not 1 <= capacity <= 2147483647:
            self._codegen_error(
                read,
                "derived helper-parameter history capacity is not representable "
                "by the requested argument-history store",
            )
        path = self._security_argument_call_path((*owner.caller_stack, owner))
        sparse_ternary_argument = (
            self._security_sparse_arithmetic_argument(
                bound, owner, path, read.object.name
            ) is not None
        )
        if ((self._security_argument_call_is_conditional(root.call, owner.call)
             and not sparse_ternary_argument)
                or self._security_argument_has_conditional_producer(
                    bound, owner.caller_stack
                )):
            self._codegen_error(
                read,
                "derived helper-parameter history requires an unconditional "
                "call outside branches and loops",
            )
        body = info.node.body
        parameter = read.object.name
        consumes_in_ta = self._security_argument_body_needs_dependencies(body, {parameter})
        nested_history = any(
            isinstance(n, FuncCall) and isinstance(n.callee, Identifier)
            and n.callee.name in self._func_info_map
            and set(self._func_info_map[n.callee.name].node.params).intersection(
                self.ctx.func_series_vars.get(n.callee.name, ()))
            for n in producers)
        if (owner is not root or not body or not isinstance(body[-1], ExprStmt)
                or not self._security_derived_history_locals_are_plain(body)
                or consumes_in_ta or nested_history):
            self._codegen_error(
                read,
                "derived helper-parameter history requires dependency-aware "
                "helper evaluation for this body",
            )
        if inventory[id(root.call)].result_history:
            self._codegen_error(
                read,
                "composing derived helper-parameter and helper-result history "
                "is not yet supported",
            )
        top_level = self.ctx.ast.body
        top_level_ids = {id(stmt) for stmt in top_level}
        request_expr = next(
            (item["expr_node"] for item in self._security_calls
             if item["sec_id"] == sec_id), None)
        request_stmt = next(
            (stmt for stmt in top_level if request_expr is not None
             and id(request_expr) in self._security_subtree_ids(stmt)), None)
        request_loc = getattr(request_stmt, "loc", None)
        for n in producers:
            if not (isinstance(n, Identifier)
                    and self._security_identifier_is_global_binding(n)
                    and n.name in self._global_mutable_infos):
                continue
            mutable = self._global_mutable_infos[n.name]
            writes = [stmt for stmt in mutable.source_stmts or []
                      if isinstance(stmt, Assignment)
                      and self._get_target_name(stmt.target) == n.name]
            # Only an unconditional full overwrite independent of prior state
            # before this request's containing statement is replayable.
            # Identity proves top-level membership; locations prove order.
            if (not writes or request_loc is None
                    or any(
                        id(stmt) not in top_level_ids or stmt.loc is None
                        or (stmt.loc.line, stmt.loc.col)
                        >= (request_loc.line, request_loc.col)
                        for stmt in writes)
                    or any(
                        self._security_rebinding_reads_itself(
                            n.name, stmt, getattr(self.ctx, "global_expr_map", {}) or {})
                        for stmt in writes)
                    or any(isinstance(stmt, (IfStmt, ForStmt, ForInStmt, WhileStmt))
                           for stmt in mutable.source_stmts or [])):
                self._codegen_error(
                    read,
                    "derived helper-parameter history cannot replay this mutable "
                    "global on requested-bar recomputation",
                )
        cpp_type = self._security_argument_value_type(bound, owner.caller_stack)
        if cpp_type not in ("double", "int", "int64_t"):
            self._codegen_error(
                read,
                "derived helper-parameter history currently supports numeric "
                "scalar arguments only",
            )
        if cpp_type in ("int", "int64_t") and not (
                isinstance(bound, NumberLiteral) and abs(bound.value) <= 2**53) and not (
                self._security_derived_history_counter_at_float_formal(
                    bound, info, owner.call, parameter)):
            self._codegen_error(
                read,
                "this parameter type or width has no lossless requested "
                "argument-history store",
            )
        # Legacy retry retains all located refusals above. A newly admitted
        # value may never silently succeed on the chart after requested
        # lowering failed; its old composer error remains the fallback.
        if not self._security_requested_calls and not self._security_arg_history_discovering:
            return None
        plans = self._security_arg_histories.setdefault(sec_id, {})
        key = (id(owner.call), parameter)
        cell = plans.get(key)
        if cell is None:
            if not self._security_arg_history_discovering:
                return None
            cell = _SecurityArgumentHistory(
                parameter, bound, owner.caller_stack,
                f"_sec{sec_id}_arg_hist_{len(plans)}", capacity)
            plans[key] = cell
        elif capacity > cell.capacity:
            if not self._security_arg_history_discovering:
                return None
            cell = plans[key] = replace(cell, capacity=capacity)
        return _SecurityArgumentHistoryRead(cell.member, offset)

    def _security_derived_history_locals_are_plain(self, body) -> bool:
        """Statements before the result expression that need no evaluation order.

        Each one is an immutable local declaration computed from current
        values alone: no call, no history read, and no later read of its own
        history. The argument's samples, one per requested bar, then serve
        every history read the body makes of the parameter.
        """
        leading = body[:-1]
        names = set()
        for stmt in leading:
            if (not isinstance(stmt, VarDecl) or stmt.is_var
                    or getattr(stmt, "is_varip", False)):
                return False
            names.add(stmt.name)
        if not names:
            return True

        def nodes(node):
            if isinstance(node, dict):
                for child in node.values():
                    yield from nodes(child)
            elif isinstance(node, (list, tuple)):
                for child in node:
                    yield from nodes(child)
            elif isinstance(node, ASTNode):
                if self._budget is not None:
                    self._budget.check(node.loc, Phase.CODEGEN)
                yield node
                for name, value in vars(node).items():
                    if name != "annotations":
                        yield from nodes(value)

        # An initializer holds expression nodes only: a block (``if``,
        # ``switch``, a loop) can declare, assign and keep its own state.
        if any(isinstance(n, (FuncCall, Subscript, VarDecl, Assignment, TupleAssign,
                              IfStmt, SwitchStmt, ForStmt, ForInStmt, WhileStmt,
                              BreakStmt, ContinueStmt))
               for stmt in leading for n in nodes(stmt.value)):
            return False
        return not any(
            isinstance(n, Subscript) and isinstance(n.object, Identifier)
            and n.object.name in names
            for n in nodes(body))

    def _security_derived_history_counter_at_float_formal(
            self, bound, info, call, parameter) -> bool:
        """The requested bar counter passed to a float formal.

        The counter is evaluator state that is never na and stays exact in a
        double, and the formal converts it to float at the call, so the
        double argument store holds the parameter's own values.
        """
        if (parameter not in info.node.params
                or not self._security_is_bar_index(bound)
                or self.ctx.identifier_decl_bindings.get(id(bound)) is not None):
            return False
        index = info.node.params.index(parameter)
        return self._series_param_element_cpp_type(
            info, index, self._callable_target_callsite_idx(info, call)) == "double"

    def _security_argument_body_needs_dependencies(self, body, sampled, visiting=()):
        """TA/nested-history inputs that depend on a newly sampled parameter.

        Propagate that dependency through helper parameters and local values;
        never replace the lexical AST frame used by TA registration.
        """
        def reads(node, names):
            if not isinstance(node, ASTNode):
                return False
            return any(isinstance(n, Identifier) and n.name in names
                       and not self._security_identifier_is_global_binding(n)
                       for n, _depth in iter_ast_nodes(node))

        def walk(node, names):
            if isinstance(node, dict):
                return any(walk(child, names) for child in node.values())
            if isinstance(node, (list, tuple)):
                local = set(names)
                for child in node:
                    if walk(child, local):
                        return True
                    if isinstance(child, VarDecl):
                        if reads(child.value, local):
                            local.add(child.name)
                        else:
                            local.discard(child.name)
                    elif isinstance(child, Assignment):
                        name = self._get_target_name(child.target)
                        if reads(child.value, local):
                            local.add(name)
                return False
            if not isinstance(node, ASTNode):
                return False
            if self._get_ta_site(node) is not None and reads(node, names):
                return True
            if isinstance(node, FuncCall) and isinstance(node.callee, Identifier):
                info = self._func_info_map.get(node.callee.name)
                if info is not None and info.node is not None and info.name not in visiting:
                    args = {
                        param: node.args[index] if index < len(node.args)
                        else node.kwargs.get(param)
                        for index, param in enumerate(info.node.params)
                    }
                    dependent = {param for param, arg in args.items() if reads(arg, names)}
                    if dependent.intersection(self.ctx.func_series_vars.get(info.name, ())):
                        return True
                    if dependent and self._security_argument_body_needs_dependencies(
                            info.node.body, dependent, (*visiting, info.name)):
                        return True
            return any(walk(value, names) for key, value in vars(node).items()
                       if key != "annotations")

        return walk(body, sampled)

    def _security_sampled_argument(self, name, bindings, *, type_query=False):
        """Look up an emitted sample, or its declaration when querying types."""
        for frame, _frames in self._security_frames_naming(name, bindings):
            bound = frame[name]
            sample = None
            if isinstance(frame, _SecurityHelperArgumentFrame):
                sample = frame.samples.get(name)
                if sample is None and (opened := getattr(self, "_security_opened_arguments", None)):
                    sample = opened.get(
                        (self._security_argument_call_path((*frame.caller_stack, frame)), name))
                # Type queries rebuild the callee's frame without emitting
                # its prelude. The field type belongs to the same written
                # call path; the prelude's C++ local is not in scope here.
                if sample is None and type_query and frame.call is not None:
                    cells = self._security_sparse_cells(getattr(self, "_security_arg_history_sec", None))
                    if cells:
                        path = self._security_argument_call_path((*frame.caller_stack, frame))
                        sample = cells.get((path, name))
            # A forwarded name can have a sample at this call even when its
            # spelling did not change between caller and callee.
            if sample is not None or not self._security_hands_on(name, bound):
                return sample
        return None

    def _security_sparse_history_type(self, node, bindings):
        if (bindings and isinstance(node, Subscript) and isinstance(node.object, Identifier)
                and not self._security_identifier_is_global_binding(node.object)):
            sample = self._security_sampled_argument(
                ValueBindings.copy_history_parameter(node) or node.object.name,
                bindings, type_query=True)
            if sample is not None:
                return sample.completed_type
        return None

    def _security_sparse_cells(self, sec_id):
        # A standalone emitter enumerating expression history has no call plan.
        return getattr(self, "_security_sparse_arg_histories", {}).get(sec_id, {})

    def _security_dependency_children(self, node):
        """Authored children in source order on this request's clock."""
        if isinstance(node, (list, tuple)):
            yield from node
            return
        if not isinstance(node, ASTNode):
            return
        nested_payload = None
        if isinstance(node, FuncCall) and self._resolve_callee(node.callee) in (
                ("security", "request"), ("security_lower_tf", "request")):
            # The child evaluator owns its payload. The context arguments
            # (for example a runtime timeframe) belong to the caller.
            nested_payload = node.args[2] if len(node.args) > 2 else node.kwargs.get("expression")
        for child in reversed(list(syntax_children(node))):
            if child is not nested_payload:
                yield child

    @staticmethod
    def _security_argument_call_path(bindings) -> tuple[int, ...]:
        return tuple(id(frame.call) for frame in bindings
                     if isinstance(frame, _SecurityHelperArgumentFrame) and frame.call is not None)

    def _security_parameters(self, bindings) -> dict:
        """The qualifiers of the parameters of the innermost requested helper."""
        ranks: dict = {}
        for frame in bindings:
            if isinstance(frame, _SecurityHelperArgumentFrame) and frame.call is not None:
                ranks = self._fixed_values.parameters(frame.func_info.name, frame.call, ranks)
        return ranks

    def _security_conditional_calls(self) -> set[int]:
        """Written calls below a lazy edge in their *own* lexical scope.

        A later lazy read of a local or global does not make its initializer
        lazy. A nested request starts a new clock, independent of its caller.
        For argument sampling, record calls in an if branch inside a counted loop.
        """
        lazy_calls, counted_calls = set(), set()
        ternary_calls, excluded_calls = set(), set()
        # None is outside a plain helper or below a different kind of loop.
        work = [(self.ctx.ast, False, None, False, False)]
        work.extend((item["expr_node"], False, None, False, False) for item in self._security_calls)
        seen = set()
        while work:
            node, lazy, counted_body, loop_branch, ternary = work.pop()
            key = (id(node), lazy, counted_body, loop_branch, ternary)
            if node is None or key in seen:
                continue
            seen.add(key)
            if self._budget is not None:
                self._budget.check(node.loc, Phase.CODEGEN)
            if isinstance(node, FuncCall):
                if lazy:
                    lazy_calls.add(id(node))
                    if counted_body and loop_branch:
                        counted_calls.add(id(node))
                if ternary is None:
                    excluded_calls.add(id(node))
                elif ternary:
                    ternary_calls.add(id(node))
            eager = None
            if isinstance(node, (IfStmt, Ternary, WhileStmt)):
                eager = (node.condition,)
            elif isinstance(node, SwitchStmt):
                eager = (node.expr, node.cases[0][0] if node.cases else None)
            elif isinstance(node, BinOp) and short_circuits(node):
                eager = (node.left,)
            elif isinstance(node, ForStmt):
                eager = (node.start, node.end, node.step)
            elif isinstance(node, ForInStmt):
                eager = (node.iterable,)
            elif isinstance(node, VarDecl) and (node.is_var or node.is_varip):
                eager = ()
            for child in self._security_dependency_children(node):
                child_is_lazy = eager is not None and all(child is not value for value in eager)
                child_ternary = ternary
                if isinstance(node, (ForStmt, ForInStmt, WhileStmt)) or (
                        isinstance(node, VarDecl) and (node.is_var or node.is_varip)):
                    child_ternary = None
                elif ternary is not None and isinstance(node, Ternary) and child_is_lazy:
                    child_ternary = True
                child_counted = counted_body
                child_branch = loop_branch
                if isinstance(node, (MethodDef, WhileStmt, ForInStmt)):
                    child_counted = None
                    child_branch = False
                elif isinstance(node, FuncDef):
                    child_counted = False
                    child_branch = False
                elif isinstance(node, ForStmt) and counted_body is not None:
                    child_counted = bool(node.var) and child_is_lazy
                    child_branch = False
                elif isinstance(node, IfStmt) and counted_body and child_is_lazy:
                    child_branch = True
                work.append((child, lazy or child_is_lazy, child_counted, child_branch,
                             child_ternary))
        self._security_counted_loop_call_ids = counted_calls
        self._security_ternary_call_ids = ternary_calls
        self._security_ternary_excluded_call_ids = excluded_calls
        return lazy_calls

    def _security_sparse_arithmetic_argument(self, bound, owner, path, parameter) -> str | None:
        """Type of arithmetic the selected arm can evaluate on its requested bar."""
        if (owner.method or not isinstance(bound, (BinOp, UnaryOp))
                or not any(site in self._security_ternary_call_ids for site in path)
                or any(site in self._security_ternary_excluded_call_ids for site in path)):
            return None
        info = self._func_info_map[owner.call.callee.name]
        if (not self._security_body_is_expression(info.node)
                or info.name in self.ctx.func_ta_ranges
                or self._security_argument_body_needs_dependencies(info.node.body, {parameter})):
            return None
        # Literal arithmetic and unshadowed bar values have no other state to replay.
        for node, _ in iter_ast_nodes(bound):
            if isinstance(node, NumberLiteral):
                continue
            if isinstance(node, BinOp) and node.op in ("+", "-", "*", "/", "%"):
                continue
            if isinstance(node, UnaryOp) and node.op in ("+", "-"):
                continue
            if (isinstance(node, Identifier)
                    and self.ctx.identifier_decl_bindings.get(id(node)) is None
                    and self._security_lookup_helper_binding_context(
                        node.name, owner.caller_stack) is None
                    and (node.name in SECURITY_BAR_FIELDS or self._security_is_bar_index(node))):
                continue
            return None
        index = info.node.params.index(parameter)
        return self._series_param_element_cpp_type(
            info, index, self._callable_target_callsite_idx(info, owner.call))

    def _security_parameter_call(self, read, bindings) -> _SecurityHelperArgumentFrame | None:
        """The written call that gives a parameter read with history its
        values, None where the read is of a local or of a default value.

        A name that a function hands on, spelled alike, is its caller's: the
        call in between sees the same values, unless an evaluation can skip
        it or run it once for each pass of a loop."""
        copied = ValueBindings.copy_history_parameter(read)
        name = read.object.name
        found = None
        for frame in reversed(bindings):
            written = isinstance(frame, _SecurityHelperArgumentFrame) and frame.call is not None
            if copied is not None:
                # The copy belongs to this helper, even if its caller passed a
                # parameter with exactly the same name.
                if written:
                    return frame if copied in frame else None
            elif name in frame:
                if not written:
                    break
                found = frame
                if (getattr(self, "_security_reads_loop", False)
                        or id(frame.call) in self._security_lazy_call_ids
                        or not self._security_hands_on(name, frame[name])):
                    break
        return found

    def _security_register_sparse_argument(self, read, bound, bindings) -> bool:
        """Give a parameter read with history the memory of its written call:
        one slot for each requested bar, with what the call was given when it
        last ran.

        A call that every requested bar runs needs none where the request
        keeps that past already: the past of a field of the bar, of a variable
        or of the caller's local, or a sampled argument of its own
        (``_security_derived_argument_history``)."""
        # A local series needs no argument store, but its offset must still
        # be valid in the scope where the helper reads it.
        offset, depth = self._security_index_bounds(read, bindings)
        owner = (self._security_parameter_call(read, bindings)
                 if self._security_arg_history_discovering else None)
        if owner is None:
            return False
        sec_id = self._security_arg_history_sec
        copied = ValueBindings.copy_history_parameter(read)
        parameter = copied or read.object.name
        lazy = self._security_lazy_call_ids
        path = self._security_argument_call_path((*owner.caller_stack, owner))
        skippable = not lazy.isdisjoint(path)

        def has_series() -> bool:
            if copied is not None:
                return True
            if isinstance(bound, str):
                return self._security_series_binding_target(bound) is not None
            return self._security_direct_history(bound) is not None

        if (offset == 0 or not skippable) and has_series():
            # [0] alone needs no persistent history.
            return False
        # The older argument store can only address fixed offsets. A varying
        # one needs the call's ring even when every bar runs the call.
        if offset is not None and not skippable and not isinstance(bound, str):
            try:
                if self._security_derived_argument_history(bound, read, bindings) is not None:
                    return False
            except CompileError as error:
                if getattr(error, "limit", False):
                    raise
        info, value = owner.func_info, owner[parameter]

        def slot_type() -> str:
            return self._series_param_element_cpp_type(
                info, info.node.params.index(parameter),
                self._callable_target_callsite_idx(info, owner.call))

        numeric = ("double", "int", "int64_t")

        def value_type() -> str | None:
            # A whole number can be the start of a float local (``float v =
            # 0``), and a number the answer for a value that nothing here can
            # tell: there the parameter's type decides.
            cpp_type = self._security_argument_value_type(value, owner.caller_stack)
            if cpp_type not in numeric:
                return cpp_type
            slot = slot_type()
            return "double" if cpp_type == "double" and slot == "int64_t" else slot

        # ``known``: an earlier build gave this read a value, and may have
        # left the call on the chart's bar.
        counted_loop = (
            copied is None and not owner.method
            and (getattr(self, "_security_reads_loop", False)
                 or (id(owner.call) in getattr(self, "_security_counted_loop_call_ids", ())
                     and self._security_body_is_expression(info.node)))
        )
        derived = False
        if copied is not None:
            # The local already evaluates the argument whenever this call
            # runs. Sample that same value in the parameter's declared type.
            cpp_type, derived, known = slot_type(), True, True
        elif counted_loop:
            # This invocation can supply an expression of the counter.
            # Sample the caller's value, with its type.
            cpp_type = value_type()
            known = skippable and offset != 0 and cpp_type in numeric
        else:
            held, _stack = self._security_held(value, owner.caller_stack)
            series = None if isinstance(held, str) else self._security_direct_history(held)
            known = has_series()
            derived = not known
            if series is not None:
                field = self._security_bar_history_field(series)
                cpp_type = (self._security_bar_hist_type(field) if field is not None
                            else self._security_bound_history_type(series))
            elif (skippable and not owner.method and self._security_is_bar_index(value)
                    and self.ctx.identifier_decl_bindings.get(id(value)) is None):
                # The requested index is evaluator state, not a Bar field.
                # Sample that counter at the call, in the formal's type
                # so its missing history has the correct numeric sentinel.
                cpp_type, derived, known = slot_type(), False, offset != 0
            elif skippable and self._security_sparse_arithmetic_argument(
                    value, owner, path, parameter) in numeric:
                cpp_type, known = slot_type(), offset != 0
            else:
                cpp_type = value_type()
                known = known or (
                    offset != 0 and value is not bound
                    and (self._security_is_bar_index(held) or isinstance(held, (BinOp, UnaryOp)))
                    and not lazy.isdisjoint(self._security_argument_call_path(owner.caller_stack)))
        if cpp_type not in _SECURITY_SCALAR_CPP:
            return False
        if not known:
            if (offset is None and isinstance(read.index, NumberLiteral)
                    or offset is not None and offset >= 2147483647
                    or any(isinstance(frame, _SecurityHelperArgumentFrame) and frame.method
                           for frame in (*owner.caller_stack, owner))):
                # No bar has that offset, or the chart's method stands for the
                # call: the composer says so.
                return False
            self._security_arm_vars.setdefault(sec_id, {}).setdefault(id(info.node), read)
        self._security_give_ring(sec_id, (path, parameter), depth, cpp_type,
                                 counted_loop=counted_loop, derived=derived)
        return True

    def _security_give_ring(self, sec_id, key, offset, cpp_type, **how) -> None:
        """A series and a clock for one parameter of a written call, deep
        enough for a read ``offset`` requested bars back."""
        cells = self._security_sparse_arg_histories.setdefault(sec_id, {})
        self._ask_bars(offset, (sec_id, key))
        if key not in cells:
            cells[key] = _SecurityArgumentSample(
                f"_pf_arg_{len(cells)}", f"_sec{sec_id}_call_hist_{len(cells)}", cpp_type, **how)
            self._security_register_call_clock(sec_id, key[0])

    def _security_one_argument_store(self, sec_id) -> None:
        """A request in which a call that every bar runs has a ring keeps all
        its arguments in rings. The lines of such a call can be written at
        several places, and the other store takes a value each time they run.
        """
        cells = self._security_sparse_cells(sec_id)
        plans = self._security_arg_histories.get(sec_id)
        if plans and any(self._security_lazy_call_ids.isdisjoint(path) for path, _name in cells):
            for (call_id, parameter), plan in plans.items():
                self._security_give_ring(
                    sec_id, ((call_id,), parameter), plan.capacity - 1, "double", derived=True)
            plans.clear()

    def _security_register_call_clock(self, sec_id, path) -> None:
        # A conditional wrapper can emit statements for an inner call.
        # Keep those statements inside the wrapper's execution as well.
        paths = self._security_sparse_call_paths.setdefault(sec_id, {})
        for depth, call_id in enumerate(path, 1):
            if call_id in self._security_lazy_call_ids:
                paths.setdefault(path[:depth], len(paths))
        paths.setdefault(path, len(paths))

    def _security_sparse_value_arguments(self, call, bindings):
        """Arguments containing a stateful call on this caller's path. In a
        helper's loop every call and every indicator counts: a pass runs it
        once, however often the called function reads the argument."""
        children = getattr(self, "_security_sparse_children", None) or {}
        sites = children.get(self._security_argument_call_path(bindings), ())
        in_loop = getattr(self, "_security_loop", None) is not None
        if not sites and not in_loop:
            return ()

        def holds_state(node) -> bool:
            if id(node) in sites or not in_loop:
                return id(node) in sites
            site = self._get_ta_site(node)
            return self._security_user_call_key(node) is not None or site is not None and (
                self._security_arg_history_sec, self._ta_index_by_site_id.get(id(site)),
                self._security_binding_stack_signature(bindings),
            ) in self._security_ta_variant_names

        args = [*call.args, *call.kwargs.values()]
        if isinstance(call.callee, MemberAccess):
            args.insert(0, call.callee.object)
        return [arg for arg in args if isinstance(arg, ASTNode)
                and any(holds_state(node) for node, _ in iter_ast_nodes(arg))]

    def _security_arguments_ahead(self, call, bindings) -> list[tuple[str | None, ASTNode]]:
        """The arguments of a script function's call that are worked out before
        its body, once each, as (parameter, argument).

        Pine works every argument out that way, in the order of the parameter
        list. A request writes the body out in place, and an argument stands
        where the body reads its parameter. That gives another value only if
        the argument has an effect, or if an effect of this call can change it.
        The argument of a parameter the body never mentions is not worked out.

        A call without an effect keeps its text. Only an argument with a
        stateful call then comes first (no parameter is named for it)."""
        stateful = self._security_sparse_value_arguments(call, bindings)
        if not self._expr_has_ordered_effect(call):
            return [(None, arg) for arg in stateful]
        info, stack = self._security_bind_helper_args(call, bindings)
        written = stack[len(bindings)]
        unread = self._unread_parameters(info)
        opened = getattr(self, "_security_opened_arguments", None) or {}
        path = (*self._security_argument_call_path(bindings), id(call))
        ahead = []
        for index, parameter in enumerate(info.node.params):
            arg = written.get(parameter)
            if arg is None or (path, parameter) in opened:
                # A method's default value, or worked out for a ta.* call.
                continue
            has_state = any(arg is other for other in stateful)
            if index in unread and (not has_state or self._expr_has_ordered_effect(arg)):
                continue
            if has_state or self._security_argument_can_change(arg, bindings):
                ahead.append((parameter, arg))
        return ahead

    def _security_argument_can_change(self, arg, bindings) -> bool:
        """Whether the value of an argument depends on when it is worked out:
        it has an effect or reads what one changes, also through the value of
        a variable, which a request writes out in place. An array or an object
        is handed on as the thing itself, so there is nothing to hold."""
        if not self._security_bound_is_scalar(arg, bindings):
            return False
        values = getattr(self.ctx, "global_expr_map", {}) or {}
        seen = set()
        pending = [(arg, bindings)]
        while pending:
            value, frames = pending.pop()
            if self._security_sees_effects(value, frames):
                return True
            bodies = [stmt for info in self._security_called_functions(value)
                      for stmt in info.node.body]
            for root in (value, *bodies):
                for node, _depth in iter_ast_nodes(root):
                    if (isinstance(node, Identifier) and node.name in values
                            and node.name not in seen
                            and node.name not in self._global_mutable_infos
                            and self._security_identifier_is_global_binding(node)):
                        seen.add(node.name)
                        pending.append((values[node.name], ()))
        return False

    def _security_sees_effects(self, node, bindings) -> bool:
        """``_sees_effects`` for a node written where ``bindings`` stand: the
        names of the function it belongs to have the types this call gives."""
        specs = {}
        for frame in bindings:
            if isinstance(frame, _SecurityHelperArgumentFrame) and frame.call is not None:
                specs = self._map_effect_callable_specs(frame.func_info, frame.call, specs)
        return self._sees_effects(node, specs)

    def _security_called_functions(self, node) -> list[FuncInfo]:
        """The script functions ``node`` calls, directly or not, once each."""
        found: dict[str, FuncInfo] = {}
        pending = [node]
        while pending:
            for part, _depth in iter_ast_nodes(pending.pop()):
                key = self._security_user_call_key(part)
                info = self._func_info_map.get(key) if key is not None else None
                if info is not None and info.node is not None and key not in found:
                    found[key] = info
                    pending.extend(info.node.body)
        return list(found.values())

    @cached_property
    def _security_skippable_calls(self) -> set[int]:
        """The written calls an evaluation can skip, also in a script whose
        functions keep no state (``_security_lazy_call_ids`` is empty there)."""
        return self._security_lazy_call_ids or self._security_conditional_calls()

    def _security_call_stands_ahead(self, call, bindings) -> bool:
        """Whether this call puts statements ahead of the expression it is part
        of: it calls a function of several statements, and no evaluation skips
        it. They run once, however often a variable's text is read."""
        path = (*self._security_argument_call_path(bindings), id(call))
        return (self._security_skippable_calls.isdisjoint(path)
                and self._security_call_has_statements(call))

    def _security_call_has_statements(self, call) -> bool:
        """Whether this call, or one it leads to, is of a function of several
        statements."""
        return any(
            len(info.node.body) != 1
            or not isinstance(info.node.body[0], (ExprStmt, IfStmt, SwitchStmt))
            for info in self._security_called_functions(call))

    def _security_refuse_without_lines(self, call) -> None:
        """Refuse a call whose statements have nowhere to stand."""
        try:
            self._codegen_error(
                call,
                "request.security multi-statement helpers require "
                "statement-capable security evaluation context",
            )
        except CompileError as error:
            error.needs_lines = True
            raise

    def _security_hold_argument(
        self, parameter, arg, sec_id, ta_range, ta_results, resolving, names, bindings, lines,
    ) -> _SecurityArgumentSample:
        """Work one argument out into a local that ``lines`` declares."""
        value = self._build_security_expr(
            sec_id, arg, ta_range, ta_results, resolving, names, bindings, lines)
        name = "_pf" + self._security_next_inline_name(sec_id, "argument", "value")
        # A copy: a later argument can take the element away that this one
        # reads. A std::vector<bool> element is a proxy, so a bool is a bool.
        cpp_type = "bool" if parameter and self._infer_type(arg) == "bool" else "auto"
        lines.append(f"        const {cpp_type} {name} = {value};")
        return _SecurityArgumentSample(name, None, held=parameter is not None)

    def _security_call_with_value_arguments(
        self, call, arguments, sec_id, ta_range, ta_results, resolving, names, bindings,
        emitted_lines,
    ):
        """Evaluate the arguments when the written call runs, before its body."""
        def evaluate(lines):
            values = {
                id(arg): self._security_hold_argument(
                    parameter, arg, sec_id, ta_range, ta_results, resolving, names, bindings, lines)
                for parameter, arg in arguments
            }
            return self._build_security_expr(
                sec_id, call, ta_range, ta_results, resolving, names, bindings, lines,
                argument_values=values)

        if (emitted_lines is not None and self._expr_has_ordered_effect(call)
                and self._security_call_stands_ahead(call, bindings)):
            return evaluate(emitted_lines)
        return self._security_at_its_place(evaluate)

    def _security_at_its_place(self, build) -> str:
        """``build(lines)``'s value where it is read, with the statements it
        needs, as a function run on the spot: they run only when this place
        is reached, and nothing outside it reads what they declare."""
        lines: list[str] = []
        scope = self._security_open_scope()
        saved = self._security_arg_call_values
        self._security_arg_call_values = dict(saved)
        try:
            result = build(lines)
        finally:
            self._security_arg_call_values = saved
            self._security_scope_path = scope
        if not lines:
            return result
        return "([&]() {\n" + "\n".join(lines) + f"\n        return {result}; }}())"

    def _security_lines_wait(self, call, sec_id, bindings) -> bool:
        """Whether the statements of a call under a builtin must stay at its
        own place, because an evaluation can skip it. A call with a clock is
        written there already (``_security_sparse_call_prelude``)."""
        path = (*self._security_argument_call_path(bindings), id(call))
        return (not self._security_skippable_calls.isdisjoint(path)
                and path not in self._security_sparse_call_paths.get(sec_id, ()))

    def _security_call_keeps_state(self, call) -> bool:
        """Whether a function this call runs keeps something of its own from
        one requested bar to the next."""
        return any(
            info.name in self.ctx.func_ta_ranges
            or self.ctx.func_var_members.get(info.name)
            or self.ctx.func_series_vars.get(info.name)
            for info in self._security_called_functions(call))

    @contextmanager
    def _security_arm(self, lines):
        """Lower an arm of a choice: a side of a ``?:``, an arm of a
        ``switch``, what follows an ``and`` or an ``or``. ``lines`` run
        before the arm is chosen."""
        outer, self._security_arm_lines = self._security_arm_lines, lines
        try:
            yield
        finally:
            self._security_arm_lines = outer

    def _security_waits_in_arm(self, call, sec_id, bindings, lines) -> bool:
        """Whether the statements of a call stay in the arm it stands in
        (``_security_arm``). In ``lines`` they would run where the arm isn't
        taken too, and could stop the run there. What is kept from one
        requested bar to the next goes on running on every one: a function
        that keeps state and has no clock of its own, and any function in a
        request that keeps the history of an expression, which is filled
        where its read runs. The past of a word of the clock or the session
        is filled on every bar."""
        return (
            lines is not None and lines is self._security_arm_lines
            and self._security_lines_wait(call, sec_id, bindings)
            and not self._security_call_keeps_state(call)
            and self._security_call_has_statements(call)
            and not self._security_arg_histories.get(sec_id)
            and not any(request == sec_id and not kept.get("bar_word")
                        for (request, _node), kept in getattr(
                            self, "_security_expr_hist_by_node", {}).items())
        )

    def _security_open_ta_arguments(
        self, sec_id, site, bindings, ta_results, names, lines,
    ) -> None:
        """Work out the arguments a ``ta.*`` call reads, before the evaluator
        computes it ahead of the calls it stands in. The bodies of those calls
        read the same locals, so that no argument is worked out twice.

        The other arguments of these calls come with them, in Pine's order, if
        nothing speaks against it: each evaluation runs the call on the
        requested bar, and they read no ``ta.*`` value and no variable the
        evaluator has yet to set. A ``ta.*`` call whose own source has an
        effect, or reads what one changes, comes after all of them."""
        calls = [
            (frame, self._security_arguments_ahead(frame.call, frame.caller_stack))
            for frame in bindings
            if isinstance(frame, _SecurityHelperArgumentFrame) and frame.call is not None
            and self._expr_has_ordered_effect(frame.call)
        ]
        if not calls:
            return
        read = self._security_parameters_read(
            [node for node in (site.node, *(site.compute_args or ())) if node is not None],
            bindings)
        if site.node is None or not self._security_sees_effects(site.node, bindings):
            while calls and not any(
                    (id(calls[-1][0]), name) in read for name, _arg in calls[-1][1]):
                calls.pop()
        for frame, arguments in calls:
            path = self._security_argument_call_path((*frame.caller_stack, frame))
            if not (self._security_requested_calls
                    and self._security_skippable_calls.isdisjoint(path) and all(
                    (id(frame), name) in read
                    or not (self._collect_security_ta_binding_stacks(arg, None, frame.caller_stack)
                            or self._expr_depends_on_security_mutables(
                                arg, names, None, frame.caller_stack))
                    for name, arg in arguments)):
                arguments = [pair for pair in arguments if (id(frame), pair[0]) in read]
            for name, arg in arguments:
                self._security_opened_arguments[path, name] = self._security_hold_argument(
                    name, arg, sec_id, None, ta_results, None, names, frame.caller_stack, lines)

    def _security_parameters_read(self, nodes, bindings) -> set[tuple[int | None, str]]:
        """The parameters ``nodes`` read, each as its frame's id and its name,
        followed through the arguments that name a caller's parameter. A name
        that only the code around the request declares has no frame: None."""
        read = set()
        selection = getattr(self, "_security_selection_context", None)
        arm_names = selection["reads"] if selection is not None else ()
        pending = [(node, bindings) for node in nodes]
        while pending:
            root, frames = pending.pop()
            for node, _depth in iter_ast_nodes(root):
                if (not isinstance(node, Identifier) or id(node) in arm_names
                        or self._security_identifier_is_global_binding(node)):
                    continue
                frame = next((frame for frame in reversed(frames) if node.name in frame), None)
                if frame is None and self.ctx.identifier_binding_scopes.get(id(node)) is not None:
                    read.add((None, node.name))
                if frame is None or (id(frame), node.name) in read:
                    continue
                read.add((id(frame), node.name))
                if (isinstance(frame, _SecurityHelperArgumentFrame)
                        and isinstance(frame[node.name], ASTNode)):
                    pending.append((frame[node.name], frame.caller_stack))
        return read

    def _security_discover_helper_clock(self, stack) -> None:
        """A local series, var or TA history needs a clock in its own right."""
        if not getattr(self, "_security_arg_history_discovering", False):
            return
        sec_id = self._security_arg_history_sec
        path = self._security_argument_call_path(stack)
        if not self._security_lazy_call_ids.isdisjoint(path):
            self._security_register_call_clock(sec_id, path)

    def _security_sparse_clock_members(self, sec_id) -> list[str]:
        """One flag per sparse call: its last run is not committed yet."""
        paths = getattr(self, "_security_sparse_call_paths", {}).get(sec_id, {})
        return [f"_sec{sec_id}_call_open_{ordinal}" for ordinal in paths.values()]

    @staticmethod
    def _security_inline_ta_variants(info):
        """TA variants computed in a helper body, in declaration order."""
        inline = info.get("inline_helper_ta_indices")
        if not inline:
            return
        for idx, variants in info["ta_variants"].items():
            for variant in variants:
                if (idx, variant["signature"]) in inline:
                    yield idx, variant

    def _security_owned_ta_clock_members(self, sec_id) -> list[str]:
        """Each sparse TA and its open flag belong to one evaluator for rollback."""
        if not getattr(self, "_security_sparse_call_paths", {}).get(sec_id):
            return []
        info = self._security_eval_info[sec_id]
        return [f"{variant['member_name']}_open"
                for variants in info["ta_variants"].values() for variant in variants
                if self._security_call_owns_ta(sec_id, variant)]

    def _security_slot_is_new_cpp(self, sec_id) -> str:
        """Whether helper state lowered here opens a new slot, as C++.

        Requested-bar state opens one on the first evaluation of each
        requested bar. Inside a sparse call the statements run only when the
        call does, so that test would keep a provisional run's slot when the
        completed bar skips the call, and overwrite the previous call's slot
        when the call first runs on a later evaluation. If several places
        execute this written call, a later reach rewrites the slot the first
        one opened. A loop repeating a single place keeps its own cadence.
        """
        clock = getattr(self, "_security_call_clock", None)
        if clock is None:
            return f"security_series_slot_is_new({sec_id})"
        clock["used"] = True
        return clock["slot"]

    def _security_sample_is_new_cpp(self, sec_id, member) -> str:
        """Whether ``member``, an indicator that is worked out where it stands,
        takes a new sample there, as C++.

        A bar can leave the indicator out. While the bar is open, one update
        can reach it and the next one not, and the sample of the first is gone
        then: the next sample replaces it, on this bar or on a later one. A
        bar whose last update reaches the indicator keeps its sample.
        ``member_sampled`` is 2 after an update that took a sample, 1 after one
        that left it out, and 0 where no sample is to be replaced.
        """
        if getattr(self, "_security_call_clock", None) is not None:
            return self._security_slot_is_new_cpp(sec_id)
        flag = f"{member}_sampled"
        flags = self._security_open_samples.setdefault(sec_id, {})
        definitions = getattr(self, "_security_shared_definitions", None)
        if definitions is not None and flag not in flags:
            flags[flag] = None
            definitions.append(
                f"        if ({flag} == 2) {flag} = security_series_slot_is_new({sec_id}) ? 0 : 1;")
        return f"!std::exchange({flag}, 2)"

    def _security_sparse_call_prelude(self, sec_id, stack, caller_depth, render_argument):
        """Stage sparse parameters in a lambda entered at the written call.

        Return None for ordinary calls. A conditional wrapper may need the
        lambda even with no parameters of its own, to enclose an inner call.
        """
        paths = self._security_sparse_call_paths.get(sec_id)
        if not paths:
            return None
        path = self._security_argument_call_path(stack)
        if path not in paths:
            return None
        if (getattr(self, "_security_global_hist_pushes", None) is None
                or getattr(self, "_security_call_clocks", None) is None):
            # No evaluator is open to commit a staged argument or the call's
            # slots. The call keeps the requested-bar composition, whose
            # field discovery declares beside the ring.
            return None
        lines = []
        cells = self._security_sparse_cells(sec_id)
        for frame in stack[caller_depth:]:
            for param, arg in frame.items():
                sample = cells.get((path, param))
                if sample is None:
                    continue
                # These lines run with the call: a variable the argument reads
                # is worked out ahead of them, as in any other block.
                scope = self._security_open_scope()
                try:
                    value = render_argument(arg, frame.caller_stack, lines)
                finally:
                    self._security_scope_path = scope
                # The ring keeps a missing number as its own type does.
                value = self._security_local_value(
                    value, arg, sample.completed_type, frame.caller_stack)
                # One slot per completed requested bar, pushed after every
                # read of the bar: the last call's argument where a call ran,
                # and the slot before it where none did (an empty ring reads
                # na). TradingView chart measurements show one entry per
                # bar for each written call. A skipped call retains the
                # last argument, and ``x[k]`` counts requested bars.
                self._security_global_hist_pushes[sample.member, sample.completed_type] = (
                    f"{sample.member}[0]")
                lines.extend((
                    f"        const {sample.completed_type} {sample.current} = {value};",
                    f"        {sample.member}_next = {sample.current}; {sample.member}_set = true;",
                ))
                frame.samples[param] = sample
        return lines

    def _security_sparse_call_clock(self, sec_id, stack, enclosing_lines) -> dict:
        """One persistent open flag and one evaluator-local reached flag per
        written call. ``slot`` is their decision at entry to this reach.
        A global the call reads is lowered in the outermost call's scope."""
        ordinal = self._security_sparse_call_paths[sec_id][
            self._security_argument_call_path(stack)]
        stem = f"_sec{sec_id}_call"
        outer = getattr(self, "_security_call_clock", None)
        lines, scope = (
            (enclosing_lines, getattr(self, "_security_scope_path", ()))
            if outer is None else (outer["lines"], outer["scope"]))
        return {"open": f"{stem}_open_{ordinal}", "ran": f"{stem}_ran_{ordinal}",
                "dup": f"{stem}_dup_{ordinal}", "slot": f"{stem}_slot_{ordinal}",
                "used": False, "lines": lines, "scope": scope}

    def _security_call_owns_ta(self, sec_id, variant) -> bool:
        """Whether this TA variant belongs to a helper on a sparse clock."""
        paths = getattr(self, "_security_sparse_call_paths", {}).get(sec_id)
        if not paths:
            return False
        path = self._security_argument_call_path(variant.get("binding_stack", ()))
        return any(path[:depth] in paths for depth in range(1, len(path) + 1))

    def _security_read_owned_ta(
        self, sec_id, idx, variant, stack, ta_results, security_mutable_names, lines,
        *, slot_is_new=None,
    ) -> str:
        """Sample an owned variant at its first executed reach, including
        when it is read as another TA's argument. The optional belongs to
        this evaluator invocation, not to one lowering or one requested bar."""
        site = self.ctx.ta_call_sites[idx]
        member = variant["member_name"]
        cached = f"{member}_sample"
        if slot_is_new is None:
            slot_is_new = f"!{member}_open"
        # Argument preludes can themselves read state. Keep them in the
        # cache miss, in the binding scope of this reach.
        body = []

        def step() -> str:
            args = self._security_ta_compute_args_for_site(
                sec_id, site, ta_results, security_mutable_names, stack, emitted_lines=body)
            return (f"{slot_is_new} ? {member}.compute({args}) "
                    f": {member}.recompute({args})")

        scope = self._security_open_scope()
        try:
            value = self._staged_call_expr(site.node, step)
        finally:
            self._security_scope_path = scope
        if idx in self._security_ta_hist_idx_by_sec.get(sec_id, ()) and not site.returns_tuple:
            value = self._security_stage_ta_history(idx, member, value)
        body.append(f"            {cached} = {value};")
        guard = f"        if (!{cached}) {{\n" + "\n".join(body) + "\n        }"
        if lines is None:
            return f"([&]() {{\n{guard}\n            return *{cached}; }}())"
        lines.append(guard)
        return f"(*{cached})"

    def _security_open_call_ta(self, sec_id, stack, ta_results, security_mutable_names, lines):
        """Make this call's hoisted results available to its body in
        dependency order. Later reaches can run in disjoint C++ scopes."""
        pending = getattr(self, "_security_call_ta", None)
        if not pending or ta_results is None or lines is None:
            return ()
        signature = self._security_binding_stack_signature(stack)
        # An inline site's arguments can read locals assigned later in the
        # body, or the site can be in a skipped arm. Sample it at its read.
        inline = self._security_eval_info[sec_id]["inline_helper_ta_indices"]
        opened = []
        for key, variant in pending.items():
            if key[1] != signature or key in ta_results or key in inline:
                continue
            ta_results[key] = self._security_read_owned_ta(
                sec_id, key[0], variant, stack, ta_results, security_mutable_names, lines)
            opened.append(key)
        return opened

    def _security_stage_ta_history(self, idx, member, value) -> str:
        """Compute once at this reach. The evaluator pushes the last sample
        after all reads, once for each completed requested bar. A bar that
        doesn't reach it shows the value given last."""
        hist = self._security_ta_hist_series_cpp(member)
        self._security_global_hist_pushes[hist, self._security_ta_hist_type(idx)] = f"{hist}[0]"
        return f"({hist}_set = true, {hist}_next = ({value}))"

    def _security_marked_ta_step(
        self, sec_id, call, key, member, ta_range, ta_results, resolving, names, bindings, lines,
    ) -> str:
        """Work out ``call``, an indicator that a requested function computes
        in its own body, and keep the value for its history."""
        value = self._build_security_expr(
            sec_id, call, ta_range, ta_results, resolving, names, bindings, lines)
        # An owned TA stages its result inside the sample guard, except in a
        # loop, where each pass stages its own.
        if self._security_loop is None and key in self._security_call_ta:
            return value
        return self._security_stage_ta_history(key[0], member, value)

    @cached_property
    def _security_function_marks(self) -> dict[int, dict[int, list[Subscript]]]:
        return {}

    @cached_property
    def _security_marks_written(self) -> set[tuple]:
        """The indicators worked out before the statement being written."""
        return set()

    def _security_marks_before(self, sec_id, func_node, stmt, ta_results, bindings) -> list[tuple]:
        """The indicators whose past ``stmt`` of a requested function reads
        and that the function works out in its own body, each as (call, key,
        member). They come before the statement, whenever its block runs
        (``StatementWalk``). That holds for every one of them: a request
        writes an argument out where the called function reads its parameter,
        which can be twice or not at all."""
        marks = self._security_function_marks.get(id(func_node))
        if marks is None:
            # A read among another one's arguments comes first. The past of
            # an array has slots of its own (``_security_array_snapshot``).
            reads = [node for node, _depth in sorted(
                         iter_ast_nodes(func_node), key=lambda item: -item[1])
                     if isinstance(node, Subscript) and history_annotation(node) is None
                     and self._get_ta_site(node.object) is not None]
            marked = {id(read) for read in reads}
            walk = StatementWalk(marked, marked)
            walk.body(func_node.body)
            # A variable such as ``ta.obv`` counts every bar, also one that
            # skips the block it is read in.
            marks = self._security_function_marks[id(func_node)] = {
                statement: [read for read in reads if id(read) in before and (
                    isinstance(read.object, FuncCall) or id(read) in walk.reached)]
                for statement, before in walk.before.items()}
        found = []
        # Outside an evaluator nothing keeps a value from bar to bar.
        if getattr(self, "_security_global_hist_pushes", None) is not None:
            for read in marks.get(id(stmt), ()):
                site = self._get_ta_site(read.object)
                key = (self._ta_index_by_site_id.get(id(site)),
                       self._security_binding_stack_signature(bindings))
                member = self._security_ta_variant_names.get((sec_id, *key))
                if (member is not None and key not in ta_results
                        and not getattr(site, "returns_tuple", False)
                        and key[0] in self._security_ta_hist_idx_by_sec.get(sec_id, ())
                        and self._resolve_security_index_literal(read.index, bindings) != 0):
                    found.append((read.object, key, member))
        return found

    @contextmanager
    def _security_marks_ahead(
        self, sec_id, marks, ta_results, resolving, names, bindings, lines, pad,
    ):
        """Write a statement after ``marks`` (``_security_marks_before``)."""
        written = []
        try:
            for call, key, member in marks:
                step = self._security_marked_ta_step(
                    sec_id, call, key, member, None, ta_results, resolving, names, bindings, lines)
                lines.append(f"{pad}{step};")
                written.append(key)
                self._security_marks_written.add(key)
            yield
        finally:
            self._security_marks_written.difference_update(written)

    def _security_loop_state(self, sec_id, state) -> tuple[str, str]:
        """The flag that says a helper's loop has reached ``state`` in this
        evaluation, and the statements of its first pass there.

        A requested bar that is evaluated again must start where the last bar
        ended, so the first pass on an unfinished bar keeps a copy of the
        state, and the next evaluation puts it back. The evaluator drops the
        copy when the bar ends (``_emit_security_evaluator``).
        """
        number = len(self._security_loop)
        ran, saved = self._security_loop.setdefault(
            state, (f"_sec{sec_id}_loop_ran_{number}", f"_sec{sec_id}_loop_saved_{number}"))
        return ran, (
            f"{ran} = true; if ({saved}) {state} = *{saved}; "
            f"else if (!{self._security_history_complete(sec_id)}) {saved} = {state};")

    def _security_loop_ta(self, sec_id, site, member, args) -> str:
        """One pass's step of an indicator: a requested bar has one sample, the
        last pass's, so a later pass replaces it. The few functions that count
        every call take each pass's (``_TA_COUNTS_EVERY_CALL_CLASSES``)."""
        ran, first = self._security_loop_state(sec_id, member)
        again = ("" if site.class_name in self._TA_COUNTS_EVERY_CALL_CLASSES
                 else f"else return {member}.recompute(_pf_a...); ")
        return (f"([&](auto&&... _pf_a) {{ if (!{ran}) {{ {first} }} {again}"
                f"return {member}.compute(_pf_a...); }}({args}))")

    def _security_loop_slot(self, sec_id, ref, seed=None) -> str:
        """Open a helper series' slot for the bar at a loop's first pass. A
        ``var`` takes ``seed`` at its first pass of all."""
        ran, first = self._security_loop_state(sec_id, ref)
        push = f"{ref}.push({ref}[0]);"
        if seed is not None:
            push = f"if ({ref}.size() == 0) {ref}.push({seed}); else {push}"
        return f"if (!{ran}) {{ {first} {push} }}"

    def _security_loop_copies(self, sec_id, *, cells: bool) -> list[str]:
        """The members that hold copies of helper series, or of indicators."""
        return [saved for state, (_ran, saved) in self._security_loop_states.get(sec_id, {}).items()
                if ("_security_helper_series_" in state) == cells]

    def _security_local_series_name(self, sec_id, func, decl, name, stack) -> str:
        """A sparse helper's state belongs to a declaration at a written path.

        Re-lower each reach in its own C++ scope. Its temporaries may differ,
        but every read/write of this cell (including its var seed) uses the
        same map key. Two calls of the same function have different paths.
        """
        if self._security_call_clock is None:
            return self._security_next_inline_name(sec_id, func, name)
        cells = self._security_call_series
        key = (self._security_argument_call_path(stack), id(decl), name)
        if key not in cells:
            cells[key] = self._security_next_inline_name(sec_id, func, name)
        return cells[key]

    def _security_var_reseed_lines(self, stmt, stack, ref, seed_ref, expr_cpp, pad) -> list[str]:
        """Re-evaluate a helper's first seed until its first slot commits."""
        if getattr(self, "_security_call_clock", None) is None:
            # On the requested-bar clock, only ordinary helper vars with a
            # bar-dependent initializer need any change to the generated TU.
            sec_id = self._security_arg_history_sec
            if (stmt.is_varip or sec_id is None
                    or self._security_calls[sec_id].get("is_lower_tf_array")
                    or not self._security_tf_expr_is_per_bar(stmt.value, helper_bindings=stack)):
                return []
        return [f"{pad}    if ({ref}.size() == 1) {seed_ref}.update({expr_cpp});"]

    def _security_arm_var(self, sec_id, name, first_value, pad, varip) -> list[str]:
        """The lines of a ``var`` that stands in an arm, which an evaluation
        can leave out.

        Its slot is opened where the evaluator opens, on every evaluation and
        with what the last requested bar left: a bar that leaves the arm out
        carries the value on, and a bar that is still open starts from the
        last one each time. ``ran`` is na until the first requested bar that
        reaches the line, which works out the first value.
        """
        ref = self._security_helper_series_ref(name)
        ran = self._security_helper_series_ref(f"{name}@var_ran")
        opening = (
            f"        if (security_series_slot_is_new({sec_id})) "
            f"{{ {ref}.push({ref}[0]); {ran}.push({ran}[0]); }}")
        # varip remembers even a first reach on an earlier update of this bar.
        slot = 0 if varip else 1
        line = (f"{pad}if (is_na({ran}[{slot}])) "
                f"{{ {ref}.update({first_value}); {ran}.update(1.0); }}")
        if not varip:
            opening += f" else {{ {ref}.update({ref}[1]); {ran}.update({ran}[1]); }}"
            line += f" else {ref}.update({ref}[1]);"
        definitions = getattr(self, "_security_shared_definitions", None)
        if definitions is None:
            # No evaluator is open.
            return [opening, line]
        if opening not in definitions:
            definitions.append(opening)
        return [line]

    def _security_walk_inner_call(self, walk, call, bindings, resolving, call_key) -> None:
        """Follow the inner call of ``f(f(close))``, which a prepass reaches
        through the parameter of the outer one while ``call_key`` is under
        way. It is a written call with a memory of its own; once is enough.
        What refuses it is reported where the evaluator writes it."""
        reach = (id(call), self._security_argument_call_path(bindings))
        if reach in resolving:
            return
        resolving.add(reach)
        under_way = set(resolving)
        noted = dict(self._security_arm_vars.get(self._security_arg_history_sec, ()))
        resolving.discard(call_key)
        try:
            walk(call, bindings)
        except CompileError as error:
            if getattr(error, "limit", False):
                raise
        finally:
            resolving.clear()
            resolving.update(under_way)
            self._security_arm_vars[self._security_arg_history_sec] = noted

    @staticmethod
    def _security_follow_binding(walk, bound, bound_stack, resolving, walked: dict) -> None:
        """``walk`` the value that a prepass finds a name bound to.

        ``walked`` holds the values that the names on the way here have led to.
        Lines of a function that each read the one before twice have 2**n ways
        back to the first, and each finds the same. An entry keeps what its ids
        name.
        """
        key = f"bind:{id(bound)}"
        if key in resolving:
            return
        outermost = not walked
        way = (id(bound), id(bound_stack),
               frozenset(other for other in resolving
                         if not (isinstance(other, str) and other.startswith("bind:"))))
        if way in walked:
            return
        walked[way] = bound, bound_stack
        try:
            resolving.add(key)
            walk(bound, bound_stack)
            resolving.remove(key)
        finally:
            if outermost:
                walked.clear()

    def _collect_security_ohlc_hist_fields(
        self,
        node,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None = None,
        resolving: set[str] | None = None,
    ) -> set[str]:
        """Which requested-context bar fields need completed-bar history.

        This is the declaration prepass for ``_build_security_expr``.  It must
        follow the same helper-argument bindings and offset composition as the
        emitter; otherwise ``f(close)`` plus ``src[1]`` can emit a history read
        without declaring, pushing, or clearing its backing Series.
        """
        out: set[str] = set()
        walked: dict = {}
        if resolving is None:
            resolving = set()

        def walk(n, bindings) -> None:
            if n is None or isinstance(n, str):
                return

            if isinstance(n, Identifier):
                binding = None
                if not self._security_identifier_is_global_binding(n):
                    binding = self._security_lookup_helper_binding_context(
                        n.name, bindings
                    )
                if binding is not None:
                    bound, bound_stack = binding
                    if not isinstance(bound, str):
                        self._security_follow_binding(walk, bound, bound_stack, resolving, walked)
                    return
                mutable_info = self._global_mutable_infos.get(n.name)
                if mutable_info is not None and n.name not in resolving:
                    resolving.add(n.name)
                    for stmt in self._security_mutable_source_stmts(n.name):
                        walk(stmt, bindings)
                    resolving.remove(n.name)
                    return
                global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
                if (
                    self._security_identifier_is_global_binding(n)
                    and n.name in global_expr_map
                    and n.name not in resolving
                ):
                    resolving.add(n.name)
                    walk(global_expr_map[n.name], ())
                    resolving.remove(n.name)
                    return

            if isinstance(n, Subscript) and isinstance(n.object, Identifier):
                binding = None
                if not self._security_identifier_is_global_binding(n.object):
                    binding = self._security_lookup_helper_binding_context(
                        n.object.name, bindings
                    )
                if binding is not None:
                    bound, bound_stack = binding
                    if not isinstance(bound, str):
                        registered = self._security_register_sparse_argument(n, bound, bindings)
                        sample = self._security_sampled_argument(
                            n.object.name, bindings, type_query=True)
                        if sample is not None and (
                                sample.counted_loop or sample.derived
                                or self._security_is_bar_index(bound)):
                            # The argument and offset belong to their own
                            # scopes; the parameter lag reads the call's ring.
                            walk(bound, bound_stack)
                            walk(n.index, bindings)
                            return
                        if registered:
                            # An argument's own field offset stays on the
                            # requested-bar clock; the parameter offset reads
                            # the call's committed samples, one slot per
                            # requested bar. Each has its own dependencies.
                            walk(bound, bound_stack)
                            # The ring serves the reads lowered inside the
                            # call, a ta.* site's arguments included: the
                            # call computes its sites where it opens
                            # (``_security_open_call_ta``). Keep the field
                            # composition available for reads outside it.
                        offset, depth = self._security_index_bounds(n, bindings)
                        if offset is None:
                            # The offset runs in this helper, not its caller.
                            walk(n.index, bindings)
                        if offset is not None or (depth is not None and depth > 0):
                            # Only the storage walk composes the largest lag.
                            local_index = NumberLiteral(value=depth)
                        else:
                            local_index = Identifier(name="__pf_security_index_dynamic")
                        composed = self._compose_security_helper_history_subscript(
                            bound, local_index, n, bindings)
                        if isinstance(composed, _SecurityArgumentHistoryRead):
                            # Sampling still reads all the argument's own
                            # dependencies on the requested bar.
                            walk(bound, bound_stack)
                        else:
                            walk(composed, bound_stack)
                    elif (getattr(self, "_security_reads_loop", False)
                            or self._security_series_binding_target(bound) is not None):
                        # A local of the caller that is spelled like the
                        # parameter, in a loop also a counter.
                        self._security_register_sparse_argument(n, bound, bindings)
                        walk(n.index, bindings)
                    return
                field = self._security_bar_history_field(n.object)
                idx, depth = self._security_index_bounds(n, bindings)
                self._ask_bars(depth, (self._security_arg_history_sec, field or n.object.name),
                               limit=history_limit(field))
                if field is not None:
                    # field[0] uses the current requested bar; k>=1 reads the
                    # completed-bar Series. Dynamic indices need that Series too.
                    if idx is None or idx >= 1:
                        out.add(field)
                    if idx is None:
                        walk(n.index, bindings)
                    return
                global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
                if (
                    self._security_identifier_is_global_binding(n.object)
                    and n.object.name in global_expr_map
                    and n.object.name not in resolving
                ):
                    resolving.add(n.object.name)
                    walk(
                        Subscript(
                            object=global_expr_map[n.object.name],
                            index=n.index,
                        ),
                        bindings,
                    )
                    resolving.remove(n.object.name)
                    return

            if isinstance(n, FuncCall):
                func_name = self._security_user_call_key(n)
                if func_name is not None:
                    if self._security_shared_call_key(n, bindings) is not None:
                        return
                    call_key = f"func:{func_name}"
                    if call_key in resolving:
                        self._security_walk_inner_call(walk, n, bindings, resolving, call_key)
                        return
                    resolving.add(call_key)
                    plan = self._security_helper_call_plan(n, bindings)
                    if plan.get("local_series_names") or self.ctx.func_var_members.get(func_name):
                        self._security_discover_helper_clock(plan["binding_stack"])
                    if plan["mode"] == "expr":
                        walk(plan["expr"], plan["binding_stack"])
                    else:
                        local_series_names = set(plan.get("local_series_names", ()))
                        active: dict[str, object] = {}

                        def walk_stmt(stmt, current: dict[str, object]) -> None:
                            local_stack = plan["binding_stack"] + (current,)
                            if isinstance(stmt, VarDecl):
                                if stmt.value is not None:
                                    walk(stmt.value, local_stack)
                                if stmt.name in local_series_names or stmt.is_var:
                                    current[stmt.name] = self._security_series_binding(
                                        f"{plan['func_info'].name}:{stmt.name}"
                                    )
                                elif stmt.value is not None:
                                    current[stmt.name] = stmt.value
                                return
                            if isinstance(stmt, Assignment):
                                if stmt.value is not None:
                                    walk(stmt.value, local_stack)
                                target = self._get_target_name(stmt.target)
                                existing = current.get(target) if target is not None else None
                                if (
                                    target in local_series_names
                                    or (
                                        isinstance(existing, str)
                                        and self._security_series_binding_target(existing)
                                        is not None
                                    )
                                ):
                                    current[target] = self._security_series_binding(
                                        f"{plan['func_info'].name}:{target}"
                                    )
                                elif target is not None and stmt.value is not None:
                                    current[target] = stmt.value
                                return
                            if isinstance(stmt, IfStmt):
                                walk(stmt.condition, local_stack)
                                body_bindings = dict(current)
                                for child in stmt.body:
                                    walk_stmt(child, body_bindings)
                                else_bindings = dict(current)
                                for child in stmt.else_body:
                                    walk_stmt(child, else_bindings)
                                return
                            if isinstance(stmt, TupleAssign):
                                walk(stmt.value, local_stack)
                                for name in stmt.names:
                                    if name == "_":
                                        continue
                                    current[name] = (
                                        self._security_series_binding(
                                            f"{plan['func_info'].name}:{name}"
                                        )
                                        if name in local_series_names
                                        else _security_tuple_binding(
                                            plan["func_info"].name, name
                                        )
                                    )
                                return
                            if isinstance(stmt, (ForStmt, WhileStmt)):
                                header, counter = self._security_loop_parts(stmt)
                                body_bindings = dict(current)
                                if counter:
                                    body_bindings[counter] = (
                                        self._security_loop_counter_binding(plan, counter))
                                header_stack = (
                                    plan["binding_stack"] + (body_bindings,)
                                    if counter and self._for_header_reads_new_counter(stmt)
                                    else local_stack
                                )
                                outer_loop = getattr(self, "_security_reads_loop", False)
                                try:
                                    self._security_reads_loop = False
                                    for index, part in enumerate(header):
                                        if part is not None:
                                            walk(part, local_stack if index == 0 else header_stack)
                                    self._security_reads_loop = True
                                    for child in stmt.body:
                                        walk_stmt(child, body_bindings)
                                finally:
                                    self._security_reads_loop = outer_loop
                                return
                            if isinstance(stmt, ExprStmt):
                                walk(stmt.expr, local_stack)

                        for stmt in plan["body"]:
                            walk_stmt(stmt, active)
                        walk(
                            plan["expr"],
                            plan["binding_stack"] + (active,),
                        )
                    resolving.remove(call_key)
                    return

            for child in self._security_dependency_children(n):
                walk(child, bindings)

        walk(node, helper_binding_stack or ())
        return out

    def _collect_security_ohlc_hist_fields_for_call(self, item: dict) -> set[str]:
        """Collect HTF OHLC history needed by a security expression and any
        mutable-global rebinds replayed inside that security evaluator."""
        fields = self._collect_security_ohlc_hist_fields(item.get("expr_node"))
        above = item.get("lines_above") or {}
        for name in item.get("mutable_globals", []) or []:
            for stmt in self._security_mutable_source_stmts(name, above):
                fields |= self._collect_security_ohlc_hist_fields(stmt)
        return fields

    def _security_ohlc_hist_series_cpp(self, sec_id: int, field: str) -> str:
        return f"_sec{sec_id}_hist_{field}"

    def _security_bar_hist_type(self, field: str) -> str:
        return SECURITY_BAR_FIELD_TYPES.get(field, "double")

    def _security_completed_history_read(
        self, node, current: str, hist: str, cpp_t: str, offset: int | None, build_index,
    ) -> str:
        """The current value is outside the ring; [1] is its last commit."""
        if offset == 0:
            return current
        if offset is not None:
            if offset < 0:
                self._codegen_error(
                    node, "request.security() bar-field history index must be non-negative")
            return f"{hist}[{offset - 1}]"
        index_cpp, check = self._history_offset_initializer_cpp(
            build_index(), node.index, "_hidx", constant=False)
        index_cpp = self._coerce_int_slot_with_cast(index_cpp, node.index, "int")
        return (
            f"([&]() -> {cpp_t} {{ int _hidx = {index_cpp}; {check}"
            f"if (is_na(_hidx)) return na<{cpp_t}>(); "
            f"return (_hidx <= 0) ? {current} : {hist}[_hidx - 1]; }}())"
        )

    def _security_call_for_request(self, node: FuncCall) -> dict:
        """The one primary request registered for this payload by analysis."""
        lower = _request_name(node) == "security_lower_tf"
        item = self._security_by_payload.get(id(_request_payload(node)))
        if item is None or item["is_lower_tf_array"] != lower:
            raise CodegenInvariantError(node)
        return item

    def _request_of_ref(self, ref) -> FuncCall | None:
        """The request carrying ``ref`` (``external_requests.RequestRef``), or
        the nearest one behind it, where only the read was copied."""
        requests = getattr(self, "_pf_request_refs", None)
        if requests is None:
            requests = self._pf_request_refs = {
                id(node.annotations[REQUEST_REF_ANNOTATION]): node
                for node in walk_request_nodes(self.ctx.ast)
                if isinstance(node, FuncCall)
                and REQUEST_REF_ANNOTATION in (node.annotations or {})}
        near = [ref]
        for ref in near:
            if id(ref) in requests:
                return requests[id(ref)]
            near += [behind for behind in ref.behind if behind not in near]
        return None

    def _request_read_by(self, request: FuncCall, node) -> dict:
        """The request that gives ``node``, a read of ``request``. Another
        request's expression reads the one that is set up in it, unless the
        visitor reads the chart's value there (``_security_fallback_delegate``)."""
        item, reader = self._security_call_for_request(request), self._security_arg_history_sec
        frame = self._security_fallback_frame
        if reader is None or frame is not None and node is not frame["root"] and (
                id(node) not in frame["memo"]):
            return item
        return self._security_inner_request(reader, request) or item

    def _request_data_missing(self, ref, node) -> str | None:
        """C++ that is true when the pinned data of the request carrying
        ``ref``, which ``node`` reads, is missing: another symbol's site the run
        did not register, the recorded series of the key the request was last
        evaluated with, or the rows of the symbol a run-time request was last
        opened with. A read of its past asks for those of every symbol it was
        opened with so far. None for a request of the chart's own symbol,
        whose bars are there."""
        request = self._request_of_ref(ref)
        if request is not None and RECORDED_KEY_ANNOTATION in (request.annotations or {}):
            return f"_pf_rec_missing_{self._recorded_site(request)}"
        if not _request_name(request):
            return "true"

        def flag(item: dict) -> str | None:
            if not item.get("foreign"):
                return None
            item = self._security_flags_of(item)
            kind = ("missed" if isinstance(node, Subscript) and item.get("runtime_context")
                    else "missing")
            return f"_pf_sec_{kind}_{item['sec_id']}"

        item = self._request_read_by(request, node)
        missing = flag(item)
        if self._security_arg_history_sec is None:
            # Requests that run this line too ask one of their own (``_asked_inside``).
            for outer in self._asked_by_lines.get(item["sec_id"], ()):
                inside = self._security_inner_request(outer, request)
                there = None if inside is None else flag(inside)
                if there is not None and there != missing:
                    self._lines_ask = True
                    missing = f"(_pf_in_request_({outer}) ? {there} : {missing or 'false'})"
        return missing

    def _runtime_rate_members(self, item: dict) -> tuple[str, str]:
        """For the request ``item`` that is opened where its line is reached:
        the member with the missing rate of what it was opened with last, and
        the one with the first missing rate of all that it was opened with.
        The same request on the other candles shares them: a bar opens one."""
        plain = self._security_flags_of(item)
        flag = (plain if plain.get("runtime_context") else item)["sec_id"]
        return f"_pf_sec_rate_{flag}", f"_pf_sec_rated_{flag}"

    def _request_rates_missing(self, ref, node) -> list[str]:
        """The members that hold why a bar of the request carrying ``ref``,
        which ``node`` reads, has no price in the currency it asks for: one for
        each of its timeframes, and those of the request on the Heikin-Ashi
        candles beside it. A read of the past of one that is opened in the run
        asks for the rates of every currency and symbol so far."""
        request = self._request_of_ref(ref)
        if not _request_name(request):
            return []
        item = self._request_read_by(request, node)
        items = [item]
        if item.get("heikinashi_stream") is not None:
            items.append(self._security_calls[item["heikinashi_stream"]])
        found: list[str] = []
        for each in items:
            if not each.get("runtime_context"):
                found.extend(f"_pf_sec_rate_{sec_id}"
                             for sec_id in each.get("series_tf_sites") or (each["sec_id"],)
                             if self._security_in_currency(sec_id))
            elif self._security_in_currency(each["sec_id"]):
                found.append(self._runtime_rate_members(each)[isinstance(node, Subscript)])
        return list(dict.fromkeys(found))

    def _recorded_key_expr(self, request) -> str:
        """The run-time key of a recorded request: its constant parts around
        its symbol string (``fn|symbol|field|period|gaps_*|lookahead_*``)."""
        parts = request.annotations[RECORDED_KEY_ANNOTATION]
        tail = (f"|{parts['field']}|{parts['period']}|gaps_{parts['gaps']}"
                f"|lookahead_{parts['lookahead']}")
        fn = self._cpp_string_escape(parts["fn"])
        symbol = self._ticker_id_symbol(
            kept_text(self, request.args[0], self._visit_expr(request.args[0])))
        return (f'(std::string("{fn}|") + {symbol} + '
                f'std::string("{self._cpp_string_escape(tail)}"))')

    def _recorded_value_expr(self, request) -> str:
        """The value of a recorded request on the bar that is read. A requested
        bar has the last one of the chart's bars that open before it closes;
        where the request has gaps, only a value of its own time. A line that
        requests run as the chart does finds out which of the two it is on."""
        read = f"{self._recorded_key_expr(request)}, _pf_rec_missing_{self._recorded_site(request)}"
        gaps = request.annotations[RECORDED_KEY_ANNOTATION]["gaps"] == "on"
        # Written here, for only the text of an expression has the requested bar in place of
        # the chart's: a function of the class that it calls has the chart's.
        opens = ", current_bar_.timestamp" if gaps else ""
        requested = f"_pf_recorded_by_close({read}{opens})"
        if self._security_payload_depth:
            return requested
        chart = f"_pf_recorded({read})"
        if any(item.get("own_lines") is not None and not item.get("dead")
               for item in self._security_calls):
            return f"(_pf_requested_bar_ ? {requested} : {chart})"
        return chart

    def _ticker_id_symbol(self, ticker_id: str) -> str:
        """The symbol in a ticker id that may name its candles as well."""
        return f"_pf_plain_id({ticker_id})" if self._marks_candles else ticker_id

    def _ticker_id_here(self, plain: str) -> str:
        """``syminfo.tickerid`` where the visitor is. In a request of
        Heikin-Ashi bars it names them, too. A line that such requests run as
        the chart does asks which of them runs it."""
        candles = f"_pf_heikinashi_id({plain})"
        frame = self._security_fallback_frame
        if frame is not None:
            asked_by = self._security_calls[frame["args"][0]]
            return candles if asked_by.get("heikinashi") else plain
        places = " || ".join(
            f"_pf_in_request_({item['sec_id']})" for item in self._security_calls
            if item.get("own_lines") is not None and item.get("heikinashi") and not item.get("dead"))
        if not places:
            return plain
        self._lines_ask = True
        return f"({places} ? {candles} : {plain})"

    def _recorded_sites(self) -> dict[int, int]:
        """Each recorded request's index N: ``_pf_recorded`` sets its
        ``_pf_rec_missing_N`` where the request is evaluated, from the key
        computed there, and its reads test that flag."""
        sites = getattr(self, "_pf_recorded_site_ids", None)
        if sites is None:
            sites = self._pf_recorded_site_ids = {
                id(node): n for n, node in enumerate(
                    node for node in walk_request_nodes(self.ctx.ast)
                    if isinstance(node, FuncCall)
                    and RECORDED_KEY_ANNOTATION in (node.annotations or {}))}
        return sites

    def _recorded_site(self, request) -> int:
        return self._recorded_sites()[id(request)]

    def _uses_recorded_requests(self) -> bool:
        return bool(self._recorded_sites())

    def _security_footprint_column(self, sec_id: int) -> str | None:
        """The feed column another symbol's site reads when its whole
        expression is ``request.footprint(...)`` (``fp_delta_100_70``)."""
        if not self._security_foreign(sec_id):
            return None
        item = next((i for i in self._security_calls if i["sec_id"] == sec_id), None)
        payload = item.get("expr_node") if item is not None else None
        return (getattr(payload, "annotations", None) or {}).get(FOOTPRINT_COLUMN_ANNOTATION)

    def _security_foreign(self, sec_id: int | None) -> bool:
        """The site reads another symbol's feed: its bars close when the
        feed says they do, and the host answers for its context."""
        if sec_id is None or not 0 <= sec_id < len(self._security_eval_info):
            return False
        info = self._security_eval_info[sec_id]
        return bool(info.get("foreign")) and not info.get("chart_only")

    def _security_in_currency(self, sec_id: int) -> bool:
        """The request asks for its prices in a currency."""
        return self._security_eval_info[sec_id].get("currency_node") is not None

    def _requests_in_currency(self) -> list[int]:
        return [info["sec_id"] for info in self._security_eval_info
                if self._security_in_currency(info["sec_id"])]

    def _security_evaluator_opening(self, sec_id: int, state: str = "") -> list[str]:
        """The first lines of ``_eval_security_N``. Each requested bar of a
        request in a currency is converted before the expression reads it."""
        converted = self._security_in_currency(sec_id)
        bar = "_pf_requested" if converted else "bar"
        lines = [f"    void _eval_security_{sec_id}({state}const Bar& {bar}, bool is_complete) {{"]
        if converted:
            lines.append("        const Bar bar = _pf_bar_in_currency("
                         f"_pf_requested, _pf_sec_currency_{sec_id}, _pf_sec_rate_{sec_id});")
        return lines

    def _security_bar_field_expr(self, field: str) -> str:
        for call, source_field in self._security_source_hist_fields.values():
            if source_field == field:
                return self._security_source_input_expr(call)
        return SECURITY_BAR_FIELD_EXPRS.get(field, f"bar.{field}")

    def _security_source_input_call(self, node, seen=None):
        """The ``input.source(<native series>)`` call (or bare ``input(close)``)
        ``node`` is, or a global name bound to one reads, else None."""
        if seen is None:
            seen = set()
        if isinstance(node, FuncCall):
            default = self._get_input_default(node) if self._is_source_input(node) else None
            if (isinstance(default, Identifier) and default.name in self._NATIVE_SOURCE_SERIES
                    and self.ctx.identifier_binding_nodes.get(id(default)) is None
                    and ValueBindings.declaration_of(default) is None):
                return node
            return None
        if (
            isinstance(node, Identifier)
            and node.name not in seen
            and self._security_identifier_is_global_binding(node)
            and node.name not in self._global_mutable_infos
        ):
            value = (getattr(self.ctx, "global_expr_map", {}) or {}).get(node.name)
            if value is not None:
                seen.add(node.name)
                return self._security_source_input_call(value, seen)
        return None

    def _security_source_input_expr(self, call: FuncCall) -> str:
        """The requested bar's value of the series a source input selects.

        TradingView evaluates the input in the requested context like any
        series; its override picks another native series there too. The
        engine's ``get_input_source`` resolves the override (or the default)
        to one of the chart's source series, the one whose requested-bar
        value is read here."""
        default = self._get_input_default(call).name
        selected = (
            f"&get_input_source({self._input_key_literal(self._get_input_title(call))}, "
            f"_src_{default}_)"
        )
        arms = "".join(
            f"_pf_src == &_src_{name}_ ? {SECURITY_BAR_FIELD_EXPRS[name]} : "
            for name in sorted(self._NATIVE_SOURCE_SERIES) if name != default
        )
        return (
            f"([&]() -> double {{ const Series<double>* _pf_src = {selected}; "
            f"return {arms}{SECURITY_BAR_FIELD_EXPRS[default]}; }}())"
        )

    def _security_bar_history_field(self, node: Identifier) -> str | None:
        """The requested-bar series a payload's ``node[k]`` reads the history
        of: a bar field, or a source input's selected series (its own
        ``_sec<N>_hist_`` member, one per input); else None."""
        if requested_string_global(self.ctx, node):
            return None
        if ValueBindings.namespace_name(node) in SECURITY_BAR_FIELDS:
            return node.name
        call = self._security_source_input_call(node)
        if call is None:
            return None
        key = (self._get_input_title(call), self._get_input_default(call).name)
        if key not in self._security_source_hist_fields:
            self._security_source_hist_fields[key] = (
                call, f"input_source_{len(self._security_source_hist_fields)}"
            )
        return self._security_source_hist_fields[key][1]

    @staticmethod
    def _security_tuple_elements(
        tuple_size: int,
        tuple_element_types: tuple[PineType, ...] = (),
    ) -> list[ValueType]:
        """How each element of a helper tuple of arbitrary arity is held
        across the requested-context boundary (``requested_value``)."""
        if len(tuple_element_types) != tuple_size:
            tuple_element_types = (PineType.FLOAT,) * max(0, tuple_size)
        return [requested_value(item) for item in tuple_element_types]

    @classmethod
    def _security_tuple_element_cpp_types(
        cls,
        tuple_size: int,
        tuple_element_types: tuple[PineType, ...] = (),
    ) -> list[str]:
        return [held.cpp for held in cls._security_tuple_elements(
            tuple_size, tuple_element_types)]

    @classmethod
    def _security_tuple_result_default(
        cls,
        cpp_type: str,
        tuple_size: int,
        tuple_element_types: tuple[PineType, ...] = (),
    ) -> str:
        # TradingView reads a bool element false and a numeric or string
        # element na before the first requested value and on a gaps_on bar
        # that completes none (tests/test_e2e_security_helper_tuple_elements.py).
        vals = ", ".join(
            held.missing for held in cls._security_tuple_elements(
                tuple_size, tuple_element_types
            )
        )
        return f"{cpp_type}{{{vals}}}"

    @classmethod
    def _security_helper_tuple_cpp_type(
        cls,
        tuple_size: int,
        tuple_element_types: tuple[PineType, ...] = (),
    ) -> str:
        """C++ storage type for a supported helper tuple of arbitrary arity
        (``_security_tuple_element_cpp_types`` per element)."""
        return "std::tuple<" + ", ".join(
            cls._security_tuple_element_cpp_types(tuple_size, tuple_element_types)
        ) + ">"

    def _collect_security_ta_hist_indices(self, node) -> set[int]:
        """Which security TA call-site indices need HTF history (subscript index >= 1).

        ``request.security(..., ta.ema(close, 55)[1], ...)`` reads a *confirmed*
        HTF TA value at a past-bar offset. The inner TA call runs in the security
        (HTF) context and commits one value per COMPLETED HTF bar; offsets read a
        per-site ``Series`` filled (gated on ``is_complete``) in
        ``_eval_security_N``. Mirrors ``_collect_security_ohlc_hist_fields`` for
        OHLC offsets. Offset 0 reuses the current committed value (``_secval_*``)
        and needs no Series, so only index >= 1 registers here.  An index that
        the script works out while it runs registers as well.  This
        declaration prepass must expand helper/global bindings just
        like ``_build_security_expr`` or a valid helper-wrapped offset could
        emit a history read without storage, pushes, or reset."""
        out: set[int] = set()
        walked: dict = {}
        global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
        resolving: set[str] = set()

        def resolve_ta_site(obj, bindings, seen: set[int] | None = None):
            """_get_ta_site only matches the literal ta.* FuncCall node by
            identity; fall back through helper/global bindings for an indirect
            binding (``v = ta.ema(close, 55)`` then ``...v[1]...``)."""
            site = self._get_ta_site(obj)
            if site is not None:
                return site, bindings
            if isinstance(obj, Identifier):
                # A parameter can have the name of the variable it is given.
                if seen is None:
                    seen = set()
                if id(obj) in seen:
                    return None
                seen.add(id(obj))
                binding = None
                if not self._security_identifier_is_global_binding(obj):
                    binding = self._security_lookup_helper_binding_context(
                        obj.name, bindings
                    )
                if binding is not None:
                    bound, bound_stack = binding
                    if not isinstance(bound, str):
                        return resolve_ta_site(bound, bound_stack, seen)
                if (
                    self._security_identifier_is_global_binding(obj)
                    and obj.name in global_expr_map
                ):
                    return resolve_ta_site(
                        global_expr_map[obj.name],
                        (),
                        seen,
                    )
            return None

        def walk(n, bindings) -> None:
            if n is None or isinstance(n, str):
                return

            if isinstance(n, Identifier):
                binding = None
                if not self._security_identifier_is_global_binding(n):
                    binding = self._security_lookup_helper_binding_context(
                        n.name, bindings
                    )
                if binding is not None:
                    bound, bound_stack = binding
                    if not isinstance(bound, str):
                        self._security_follow_binding(walk, bound, bound_stack, resolving, walked)
                    return
                mutable_info = self._global_mutable_infos.get(n.name)
                if mutable_info is not None and n.name not in resolving:
                    resolving.add(n.name)
                    for stmt in self._security_mutable_source_stmts(n.name):
                        walk(stmt, bindings)
                    resolving.remove(n.name)
                    return
                if (
                    self._security_identifier_is_global_binding(n)
                    and n.name in global_expr_map
                    and n.name not in resolving
                ):
                    resolving.add(n.name)
                    walk(global_expr_map[n.name], ())
                    resolving.remove(n.name)
                    return

            if isinstance(n, Subscript):
                resolved = resolve_ta_site(n.object, bindings)
                if resolved is not None:
                    site, site_stack = resolved
                    idx_lit, depth = self._security_index_bounds(n, bindings)
                    if idx_lit is None or idx_lit >= 1:
                        site_idx = self._ta_index_by_site_id.get(id(site))
                        if site_idx is not None:
                            out.add(site_idx)
                            self._ask_bars(depth, (self._security_arg_history_sec, site_idx))
                            # TA result history needs the helper's clock even
                            # when no parameter has a history subscript.
                            if site_stack and getattr(site, "owner_func", None):
                                self._security_discover_helper_clock(site_stack)

            if isinstance(n, FuncCall):
                func_name = self._security_user_call_key(n)
                if func_name is not None:
                    if self._security_shared_call_key(n, bindings) is not None:
                        return
                    call_key = f"func:{func_name}"
                    if call_key in resolving:
                        self._security_walk_inner_call(walk, n, bindings, resolving, call_key)
                        return
                    resolving.add(call_key)
                    plan = self._security_helper_call_plan(n, bindings)
                    if plan["mode"] == "expr":
                        walk(plan["expr"], plan["binding_stack"])
                    else:
                        local_series_names = set(
                            plan.get("local_series_names", ())
                        )
                        active: dict[str, object] = {}

                        def walk_stmt(stmt, current: dict[str, object]) -> None:
                            local_stack = plan["binding_stack"] + (current,)
                            if isinstance(stmt, VarDecl):
                                if stmt.value is not None:
                                    walk(stmt.value, local_stack)
                                if stmt.name in local_series_names or stmt.is_var:
                                    current[stmt.name] = self._security_series_binding(
                                        f"{plan['func_info'].name}:{stmt.name}"
                                    )
                                elif stmt.value is not None:
                                    current[stmt.name] = stmt.value
                                return
                            if isinstance(stmt, Assignment):
                                if stmt.value is not None:
                                    walk(stmt.value, local_stack)
                                target = self._get_target_name(stmt.target)
                                existing = current.get(target) if target else None
                                if (
                                    target in local_series_names
                                    or (
                                        isinstance(existing, str)
                                        and self._security_series_binding_target(
                                            existing
                                        )
                                        is not None
                                    )
                                ):
                                    current[target] = self._security_series_binding(
                                        f"{plan['func_info'].name}:{target}"
                                    )
                                elif target is not None and stmt.value is not None:
                                    current[target] = stmt.value
                                return
                            if isinstance(stmt, IfStmt):
                                walk(stmt.condition, local_stack)
                                body_bindings = dict(current)
                                for child in stmt.body:
                                    walk_stmt(child, body_bindings)
                                else_bindings = dict(current)
                                for child in stmt.else_body:
                                    walk_stmt(child, else_bindings)
                                return
                            if isinstance(stmt, TupleAssign):
                                walk(stmt.value, local_stack)
                                for name in stmt.names:
                                    if name == "_":
                                        continue
                                    current[name] = (
                                        self._security_series_binding(
                                            f"{plan['func_info'].name}:{name}"
                                        )
                                        if name in local_series_names
                                        else _security_tuple_binding(
                                            plan["func_info"].name, name
                                        )
                                    )
                                return
                            if isinstance(stmt, (ForStmt, WhileStmt)):
                                header, counter = self._security_loop_parts(stmt)
                                body_bindings = dict(current)
                                if counter:
                                    body_bindings[counter] = (
                                        self._security_loop_counter_binding(plan, counter))
                                header_stack = (
                                    plan["binding_stack"] + (body_bindings,)
                                    if counter and self._for_header_reads_new_counter(stmt)
                                    else local_stack
                                )
                                for index, part in enumerate(header):
                                    if part is not None:
                                        walk(part, local_stack if index == 0 else header_stack)
                                for child in stmt.body:
                                    walk_stmt(child, body_bindings)
                                return
                            if isinstance(stmt, ExprStmt):
                                walk(stmt.expr, local_stack)

                        for stmt in plan["body"]:
                            walk_stmt(stmt, active)
                        walk(plan["expr"], plan["binding_stack"] + (active,))
                    resolving.remove(call_key)
                    return

            for child in self._security_dependency_children(n):
                walk(child, bindings)

        walk(node, ())
        return out

    def _security_ta_hist_series_cpp(self, member_name: str) -> str:
        """Per-(sec, site) ``Series`` backing ``ta.<fn>(...)[k>=1]`` HTF history."""
        return f"{member_name}_hist"

    def _security_ta_hist_type(self, site_idx: int) -> str:
        """The type of that ``Series``. Before the first requested bar the
        past of ``ta.crossover`` reads false, and a number's reads na."""
        site = self.ctx.ta_call_sites[site_idx]
        return "bool" if self._infer_type(site.node) == "bool" else "double"

    def _security_ta_hist_series_names(self, sec_id: int) -> dict[str, int]:
        """Hist Series names for every security TA site (and variant) read at an
        offset >= 1 in sec ``sec_id``, each with the index of its site."""
        info = self._security_eval_info[sec_id]
        return {
            self._security_ta_hist_series_cpp(variant["member_name"]): idx
            for idx in sorted(self._security_ta_hist_idx_by_sec.get(sec_id, ()))
            for variant in (info.get("ta_variants") or {}).get(idx, [])
        }

    def _collect_security_expr_hist_subscripts(
        self, node, resolving: set[str] | None = None
    ) -> list[tuple[Subscript, bool]]:
        """Collect requested histories in the payload, globals, functions and
        methods.

        Inlining a helper twice needs two histories for a call in its body,
        but both inlines read one series of a global, of a built-in variable
        or of a word of the clock (``_security_is_bar_word``). The flag records
        whether the read may be skipped on a completed requested bar.
        """
        if node is None:
            return []
        if resolving is None:
            resolving = set()

        out: list[Subscript] = []
        seen: set[int] = set()
        in_helper: set[int] = set()
        reached: dict[int, int] = {}
        helpers: list[str] = []
        may_skip: set[int] = set()

        def add(n: Subscript) -> None:
            key = id(n)
            if helpers:
                in_helper.add(key)
                reached[key] = reached.get(key, 0) + 1
            if key not in seen:
                seen.add(key)
                out.append(n)

        def walk(n, eager: bool) -> None:
            if n is None:
                return
            if isinstance(n, Identifier):
                global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
                if (self._security_identifier_is_global_binding(n)
                        and n.name in global_expr_map and n.name not in resolving):
                    resolving.add(n.name)
                    walk(global_expr_map[n.name],
                         eager and n.name not in self._global_mutable_infos)
                    resolving.remove(n.name)
                return
            called = self._security_user_call_key(n)
            if called is not None and called not in helpers:
                info = self._func_info_map.get(called)
                if (info is not None and getattr(info, "node", None) is not None
                        and not self._security_pure_body(info.node)):
                    helpers.append(called)
                    walk(info.node.body, eager)
                    helpers.pop()
            if (
                isinstance(n, Subscript)
                and (
                    (isinstance(n.object, FuncCall)
                     and self._get_ta_site(n.object) is None)
                    or (history_annotation(n) or {}).get("use") == "requested"
                    or self._is_compound_history_object(n.object)
                    or self._security_is_bar_word(n.object)
                    or self._security_global_history_value(n) is not None
                )
            ):
                add(n)
                if not eager:
                    may_skip.add(id(n))
            for child in self._security_dependency_children(n):
                # Follow only edges that must evaluate the child. In
                # particular, helper arguments can be substituted into lazy
                # uses in their callee; their mere presence is not a read.
                strict = (
                    isinstance(n, (list, tuple, ExprStmt, TupleLiteral, UnaryOp))
                    or (isinstance(n, BinOp) and
                        (not short_circuits(n) or child is n.left))
                    or (isinstance(n, (Ternary, IfStmt)) and child is n.condition)
                    or (isinstance(n, VarDecl) and not (n.is_var or n.is_varip))
                    or (isinstance(n, Assignment) and child is n.value)
                )
                walk(child, eager and strict)

        walk(node, True)
        return [
            (n, id(n) in may_skip) for n in out
            if id(n) not in in_helper or reached[id(n)] == 1
            or self._security_global_history_value(n) is not None
            or self._security_is_bar_word(n.object)
            or is_builtin_history(n)
        ]

    def _security_global_history_source(self, node) -> ASTNode | None:
        """Resolve the initializer of a global history read through immutable aliases."""
        if not (isinstance(node, Subscript) and isinstance(node.object, Identifier)):
            return None
        global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
        value = node.object
        seen = set()
        while isinstance(value, Identifier):
            name = value.name
            if (not self._security_identifier_is_global_binding(value)
                    or name in self._global_mutable_infos or name in seen):
                return None
            if name in self._direct_program_tuple_bindings:
                # The initializer represents the whole tuple, not this slot.
                return node.object
            if name not in global_expr_map:
                # ``h = hour`` holds the word's value on each requested bar.
                return (value if value is not node.object
                        and self._security_is_bar_word(value) else None)
            if self._budget is not None:
                self._budget.check(value.loc, Phase.CODEGEN)
            seen.add(name)
            value = global_expr_map[name]
        return value

    def _security_global_history_value(self, node) -> ASTNode | None:
        """Value needing an expression slot, keyed by the authored subscript."""
        value = self._security_global_history_source(node)
        if value is None or value is node.object:
            return value
        if isinstance(value, FuncCall):
            # Retain the call lowerings' own type checks and diagnostics.
            if self._security_user_call_key(value) is not None:
                return value if isinstance(value.callee, Identifier) else None
            if self._resolve_callee(value.callee) == ("security", "request"):
                return value
            # TA sites and source inputs already keep requested series.
            if (self._get_ta_site(value) is not None
                    or self._security_source_input_call(value) is not None):
                return None
        return value if self._security_variable_has_slot(node.object) else None

    def _security_variable_has_slot(self, node: Identifier) -> bool:
        """Whether the past of a variable of the script has a slot of its own:
        a number, a yes or no, or a text that isn't replayed."""
        decl = self.ctx.identifier_binding_nodes.get(id(node))
        return self._security_variable_is_numeric(node.name) or bool(
            (getattr(decl, "annotations", None) or {}).get(_STRING_HISTORY_FUNCTION_ANNOTATION))

    def _security_variable_is_numeric(self, name: str) -> bool:
        """Whether a global has a scalar int, float or bool history slot."""
        symbol = self._variable_symbol(name)
        return (symbol is not None
                and (symbol.type_spec is None or symbol.type_spec.kind == "primitive")
                and symbol.pine_type in (PineType.INT, PineType.FLOAT, PineType.BOOL))

    def _security_told_at_close(self, sec_id: int, node, *, lines: bool = False) -> bool | None:
        """Whether the chart bar that completes a bar of request ``sec_id`` has
        the value of ``node``, a request without bars of its own, for that bar.
        None for any other ``node``.

        Such a request, a recorded series or a currency's rate, has one value
        for each bar of the chart. With lookahead a requested bar is worked out
        ahead of the chart bar that completes it, and behind it where a request
        opens during the run. A value with gaps can stand on an earlier bar of
        the chart, and an array takes several bars within one. The ``lines`` of
        a request that opens during the run keep the value of each of its bars,
        but not where another request makes it.

        TradingView finds a dividend by the time of the requested bar in all of
        these places, as recordings show. They show no other such request."""
        callee = getattr(node, "callee", None)
        if (not isinstance(callee, MemberAccess) or _request_name(node) is not None
                or ValueBindings.namespace_name(callee.object) != "request"):
            return None
        if callee.member == "dividends":
            return True
        key = (node.annotations or {}).get(RECORDED_KEY_ANNOTATION) or {}
        return key.get("gaps") != "on" and self._security_ends_with_chart(sec_id, lines=lines)

    def _security_ends_with_chart(self, sec_id: int, *, lines: bool) -> bool:
        """Whether a bar of request ``sec_id`` is worked out on the chart bar
        that completes it. For ``lines`` see ``_security_told_at_close``."""
        info = self._security_eval_info[sec_id]
        return (info["lookahead_on"] is False and not info["is_lower_tf_array"]
                and (not info.get("runtime_context")
                     or lines and not self._security_calls[sec_id].get("asked_by")))

    def _security_untold_past(self, sec_id: int, read: Subscript) -> FuncCall | None:
        """The request without bars of its own whose earlier value ``read``
        takes, though no bar of the chart tells it (``_security_told_at_close``).
        A variable of the script holds the request, or ``read`` has its call
        itself. That call keeps the value of each requested bar as ``lines`` do."""
        written = self._security_looks_up(read.object)
        request = read.object if written else self._security_global_history_value(read)
        told = self._security_told_at_close(sec_id, request, lines=written)
        return request if told is False else None

    def _security_untold_part(self, sec_id: int, value) -> FuncCall | None:
        """The same where the request only has a part in ``value``, whose past is
        read: in a calculation, or in what a function of the script gives.
        Each requested bar keeps such a value, so gaps alone lose nothing."""
        if not self._security_lookups or self._security_ends_with_chart(sec_id, lines=True):
            return None
        return next((node for node in self._nodes_behind([value])
                     if self._security_looks_up(node) and node.callee.member != "dividends"), None)

    def _security_refuse_untold(self, sec_id: int, read: Subscript) -> None:
        """Stop at such a ``read``, wherever the request has it. The chart's
        bar has another earlier value."""
        untold = (self._security_untold_past(sec_id, read)
                  or self._security_untold_part(sec_id, read.object))
        if untold is not None:
            request_name = untold.callee.member
            self._codegen_error(
                read,
                f"an earlier value of request.{request_name}() can be read in "
                "request.security() only without lookahead and without gaps, "
                "and not in a request inside another one",
                hint="Ask for the earlier value in a request.security() of its own, without "
                     "lookahead and without gaps in either request. Use its result on the "
                     "chart, not in another request.")

    def _security_looks_up(self, node) -> bool:
        """Whether ``node`` is a recorded request or asks for a currency's rate.
        The symbol or the currencies it is given say where its value stands."""
        callee = getattr(node, "callee", None)
        return (isinstance(callee, MemberAccess)
                and ValueBindings.namespace_name(callee.object) == "request"
                and (callee.member == "currency_rate"
                     or RECORDED_KEY_ANNOTATION in (node.annotations or {})))

    def _security_looked_up_value(self, node, args: tuple, operands: list) -> str:
        """``node``, a request that is looked up, asked with the symbol or the
        currencies of the requested bar. They decide nothing about where the
        rest of the payload runs. Where one of them needs the chart's bar, this
        request alone is written again and reads the chart's variables."""
        own = {
            "_security_array_inputs_active": True, "_security_requested_used": False,
            "_security_chart_read": None, "_security_call_on_chart": False,
        }
        saved = {field: getattr(self, field, False) for field in own}
        vars(self).update(own)
        try:
            value = self._security_render_fallback(
                node, args, set(), parts=frozenset(map(id, operands)))
            if self._security_chart_read is not None or self._security_call_on_chart:
                self._codegen_error(
                    node, f"the requested expression reads 'request.{node.callee.member}' "
                    "on the chart's bar",
                    hint="Make it a request of its own, outside the other one, or give it a symbol "
                         "and a currency that the script writes out.")
            return value
        except Exception as error:
            error.looked_up = node
            raise
        finally:
            vars(self).update(saved)

    @cached_property
    def _security_lookups(self) -> list[FuncCall]:
        """The requests of this script that are looked up."""
        return list(filter(self._security_looks_up, walk_request_nodes(self.ctx.ast)))

    @property
    def _security_values_looked_up(self) -> bool:
        """Whether a request of this script can read such a value."""
        return bool(self._security_calls and self._security_lookups)

    def _security_waits_for_lines(self, request, names, replayed) -> bool:
        """Whether ``request`` is given what only the script's own lines know:
        a variable outside ``names`` that the evaluator does not replay, an
        indicator, a past or a method, there or in a function called there."""
        def unknown(root, replayed=()) -> bool:
            for part, _depth in iter_ast_nodes(root):
                if isinstance(part, Identifier):
                    if (id(part) not in names and part.name not in replayed
                            and self.ctx.identifier_decl_bindings.get(id(part)) is not None
                            and self._security_identifier_is_global_binding(part)):
                        return True
                elif (isinstance(part, Subscript) or self._get_ta_site(part) is not None
                        or isinstance(getattr(part, "callee", None), MemberAccess)
                        and self._security_user_call_site(part)):
                    return True
            return False

        return unknown(request, replayed) or any(
            unknown(called.node) for called in self._security_called_functions(request))

    def _security_fixed_names(self, request) -> frozenset[int]:
        """The names in what ``request`` is given that hold one value from before
        the first bar (``_ta_fixed_value_parts``), where the request reads the
        chart's variables. The first requested bar can come before on_bar gives
        them that value, so the builder writes out what they were given. What a
        function or a block of the script makes is read from the chart, once its
        lines have run."""
        def written_out(line) -> bool:
            return (isinstance(line, VarDecl) and line.name in self.ctx.global_expr_map
                    and not any(isinstance(part, (IfStmt, SwitchStmt))
                                or self._security_user_call_site(part)
                                for part, _depth in iter_ast_nodes(line)))

        lines = {id(line): line for line in self.ctx.ast.body}
        names = set()
        for node, _depth in iter_ast_nodes(request):
            made_of = self._ta_fixed_value_parts(node) if isinstance(node, Identifier) else None
            if made_of and made_of[0] and all(written_out(lines[line]) for line in made_of[0]):
                names.add(id(node))
        return frozenset(names)

    def _security_reads_helper_binding(self, node, helper_binding_stack) -> bool:
        """Whether ``node`` reads a name a helper binds on ``helper_binding_stack``
        (its parameter or local)."""
        stack = [node]
        while stack:
            n = stack.pop()
            if isinstance(n, Identifier):
                if (not self._security_identifier_is_global_binding(n)
                        and self._security_lookup_helper_binding_context(
                            n.name, helper_binding_stack) is not None):
                    return True
                continue
            if isinstance(n, ASTNode):
                stack.extend(v for k, v in vars(n).items()
                             if k not in ("annotations", "loc") and isinstance(v, ASTNode))
                stack.extend(x for v in vars(n).values() if isinstance(v, (list, tuple))
                             for x in v if isinstance(x, ASTNode))
        return False

    def _security_call_has_state(self, call) -> bool:
        """Whether lowering the user call ``call`` in a payload advances
        state: a TA site, a ``var`` / ``varip`` or a request in its body, in
        the bodies of the user functions it calls or in the declarations of
        the globals they read; a method call counts as state (its body is
        not followed)."""
        global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
        return _security_calls_have_state(
            (call,),
            is_ta_site=lambda node: self._get_ta_site(node) is not None,
            is_request=lambda callee: self._resolve_callee(callee)[1] == "request",
            get_function=lambda name: (
                self._func_info_map[name].node
                if name in self._func_names and name in self._func_info_map else None
            ),
            function_keys=self._func_info_map,
            get_global_value=lambda node: (
                global_expr_map.get(node.name)
                if self._security_identifier_is_global_binding(node) else None
            ),
        )

    def _security_check_double_lowering(self, node, sec_id: int, name: str) -> None:
        """Refuse a user-call global the payload reads with history on the
        requested clock when two of its lowerings can run on one requested
        bar and its call has state: that state would advance twice a bar.
        Lowerings in two arms of one if never run together. Every earlier
        build refused the history read (``_security_global_history_value``)."""
        if name not in getattr(self, "_security_global_hist_names", {}).get(sec_id, ()):
            return
        entry = (getattr(self, "_security_shared_globals", None) or {}).get((sec_id, name))
        if entry is None:
            return
        paths = entry["paths"]
        together = any(not self._security_scopes_exclusive(a, b)
                       for i, a in enumerate(paths) for b in paths[i + 1:])
        if together and entry.get("state") is None:
            entry["state"] = self._security_call_has_state(entry["value"])
        if together and entry["state"]:
            self._codegen_error(
                node,
                f"request.security payload reads '{name}' with history and outside "
                "the helper block its call is lowered in: its state would advance "
                "twice a bar",
                hint=f"Read '{name}' once at the helper's top level and use that "
                     "local in the block.",
            )

    @staticmethod
    def _security_scopes_exclusive(a: tuple, b: tuple) -> bool:
        """Whether two block paths (``_security_open_scope``) are in two arms
        of one if, which never run on the same requested bar."""
        for x, y in zip(a, b):
            if x == y:
                continue
            return (x[1] is not None and y[1] is not None
                    and x[1][0] == y[1][0] and x[1][1] != y[1][1])
        return False

    def _security_open_scope(self, arm=None) -> tuple:
        """Enter a C++ block of a payload's lowering (a helper's if branch or
        loop body): the locals a lowering emits there are its own
        (``_security_shared_globals``). ``arm`` is ``(if node id, "then" |
        "else")`` for an if branch. Returns the path to restore."""
        saved = getattr(self, "_security_scope_path", ())
        self._security_scope_seq = getattr(self, "_security_scope_seq", 0) + 1
        self._security_scope_path = saved + ((self._security_scope_seq, arm),)
        return saved

    def _security_reads_global_history(self, sec_id: int, node) -> bool:
        """Whether ``node`` is a ``g[k]`` whose requested-clock history the
        evaluator of ``sec_id`` keeps (``_security_global_history_value``)."""
        return ((sec_id, id(node)) in self._security_expr_hist_by_node
                and self._security_global_history_value(node) is not None)

    def _security_expr_hist_series_names(self, sec_id: int) -> list[str]:
        names = []
        for (sid, _node_id), meta in self._security_expr_hist_by_node.items():
            if sid == sec_id:
                names.append(meta["name"])
        names.extend(cell.member for cell in self._security_sparse_cells(sec_id).values())
        return names

    def _emit_security_expr_hist_members(self, sec_id: int, expr_node, lines: list[str]) -> None:
        info = self._security_eval_info[sec_id]
        mutable_names = info.get("mutable_globals") or ()
        above = info.get("lines_above") or {}
        if self._security_reads_bar_index(expr_node, mutable_names, above):
            # The requested bar's ``bar_index``: one count per requested bar,
            # advanced where the evaluator opens its slot.
            self._security_bar_index_secs.add(sec_id)
            lines.append(f"    int {self._security_bar_index_member(sec_id)} = -1;")
        # The lines that write a variable the request keeps for itself run on
        # the requested bars too.
        reads = self._collect_security_expr_hist_subscripts(
            [expr_node, *self._security_relevant_top_level_stmts(mutable_names, above)])
        for idx, (node, may_skip) in enumerate(reads):
            name = f"_sec{sec_id}_expr_hist_{idx}"
            # The same subscript on the chart can have a different binding.
            # Keep the request's bound on its own series.
            size_key = id(node)
            offset, depth = self._security_index_bounds(node, ())
            if offset is None and depth is not None:
                size_key = (sec_id, "expression", id(node))
                self._ask_bars(depth, size_key)
            size = self._series_decl_suffix(size_key)
            if (history_annotation(node) or {}).get("use") == "requested":
                plan = self._security_chart_arrays().get(node.object.name)
                if plan is None:
                    self._codegen_error(node, requested_history_refusal(node))
                cpp_t = f"std::shared_ptr<const {self._type_spec_to_cpp(plan[1])}>"
                self._security_expr_hist_by_node[(sec_id, id(node))] = {
                    "name": name, "type": cpp_t, "object": node.object,
                    "may_skip": may_skip, "tuple_global": False,
                }
                lines.append(f"    Series<{cpp_t}> {name}{size};")
                continue
            # A session.* flag is a bool: its history reads false, not na,
            # before the first requested bar.
            value = self._security_global_history_value(node)
            if self._security_untold_past(sec_id, node) is not None:
                # No series: the read is refused where it stands.
                continue
            word = self._security_is_bar_word(value or node.object)
            if self._is_session_flag(value or node.object):
                cpp_t = "bool"
            elif value is node.object:
                cpp_t = self._infer_type(value)
            elif value is not None or word:
                # A global's history is a double (a bool's a bool, a text's a
                # text): its na reads na, where typed from the global's
                # ``int`` the first requested bar read ``na<int>()`` as
                # -2147483648, and a 64-bit integer (``g = bar_index *
                # 86400000``: ``_int_arith_leaves_int32``, or an epoch)
                # wrapped. A conditional value (``g = if c ...``) is typed by
                # the variable it is bound to. A clock word's is kept alike.
                typed = (node.object if value is None or isinstance(value, (IfStmt, SwitchStmt))
                         else value)
                kinds = {self._infer_type(typed), self._infer_type(node.object)}
                cpp_t = ("std::string" if "std::string" in kinds
                         else "bool" if "bool" in kinds else "double")
            else:
                cpp_t = self._infer_type(node.object)
            if cpp_t not in ("double", "int", "int64_t", "bool", "std::string"):
                cpp_t = "double"
            meta = self._security_expr_hist_by_node[(sec_id, id(node))] = {
                "name": name,
                "type": cpp_t,
                "object": node.object,
                "tuple_global": value is node.object,
                "may_skip": may_skip,
                "bar_word": word,
            }
            if (may_skip and value is not None and value is not node.object
                    and self._security_variable_has_slot(node.object)
                    and not self._security_pure_expr(value, set())):
                # The variable's line runs on every requested bar, also where
                # its past isn't read.
                meta["sampled_global"] = True
                self._security_sampled_globals.setdefault((sec_id, node.object.name), meta)
            lines.append(f"    Series<{cpp_t}> {name}{size};")
        # The OHLC prepass has also resolved the receivers of composed
        # parameter reads. They have no authored global subscript to key by.
        for idx, obj in enumerate(
            getattr(self, "_security_bound_history_globals", {}).get(sec_id, {}).values(),
            start=len(reads),
        ):
            cpp_t = self._security_bound_history_type(obj)
            name = f"_sec{sec_id}_expr_hist_{idx}"
            self._security_expr_hist_by_node[(sec_id, id(obj))] = {
                "name": name, "type": cpp_t, "object": obj, "bound_global": True,
            }
            size = self._series_decl_suffix((sec_id, obj.name))
            lines.append(f"    Series<{cpp_t}> {name}{size};")
        for key, cell in self._security_sparse_cells(sec_id).items():
            size = self._series_decl_suffix((sec_id, key))
            lines.append(f"    Series<{cell.completed_type}> {cell.member}{size};")
        # A bare TA in a conditional linear helper needs the call's scope
        # even if neither a parameter nor the TA result is read with [].
        for _, variant in self._security_inline_ta_variants(info):
            self._security_discover_helper_clock(variant["binding_stack"])
        for name in (*self._security_sparse_clock_members(sec_id),
                     *self._security_owned_ta_clock_members(sec_id)):
            lines.append(f"    bool {name} = false;")

    def _build_security_math_call(
        self,
        sec_id: int,
        func_name: str,
        node: FuncCall,
        ta_range,
        ta_results: dict,
        resolving: set[str],
        security_mutable_names: set[str],
        helper_binding_stack: tuple[dict[str, ASTNode], ...],
        emitted_lines: list[str] | None,
    ) -> str:
        self._refuse_called_variable(node, "math", sigs.MATH_CONSTANTS)
        staged = self._staged_parts_expr(
            node, self._call_parts(node),
            lambda: self._build_security_math_call(
                sec_id, func_name, node, ta_range, ta_results, resolving,
                security_mutable_names, helper_binding_stack, emitted_lines))
        if staged is not None:
            return staged
        visit = lambda arg: self._build_security_expr(
            sec_id,
            arg,
            ta_range,
            ta_results,
            resolving,
            security_mutable_names,
            helper_binding_stack,
            emitted_lines,
        )
        arg_nodes = _merge_kwargs(
            node.args,
            node.kwargs,
            sigs.get_param_names("math", func_name),
            lambda arg: arg,
            intrinsic=sigs.get_intrinsic("math", func_name),
        )
        self._require_math_arguments(func_name, node)
        if func_name == "round" and len(arg_nodes) == 2:
            literal = self._constant_round_literal(node)
            if literal is not None:
                return literal
        args = _math_arguments(
            func_name, arg_nodes, visit,
            lambda arg: self._security_float_cpp(visit(arg), arg, helper_binding_stack),
        )
        if func_name == "round" and len(args) == 2:
            args[1] = self._security_float_cpp(args[1], arg_nodes[1], helper_binding_stack)
            return _math_round_digits_expr(args)
        if func_name == "round_to_mintick":
            return f"this->_pf_round_to_mintick_({args[0]})"
        if func_name == "todegrees":
            return f"({args[0]} * 180.0 / M_PI)"
        if func_name == "toradians":
            return f"({args[0]} * M_PI / 180.0)"
        if func_name == "random":
            return self._random_draw(node, arg_nodes, args, helper_binding_stack)
        if func_name == "avg" and self._mean_adds_doubles(arg_nodes):
            sum_expr = " + ".join(f"(double)({a})" for a in args)
            return f"(({sum_expr}) / {len(args)}.0)"
        if func_name in ("min", "max"):
            return _math_minmax_na_expr(func_name, args, _signed_zeros_can_meet(arg_nodes))
        if func_name in MATH_FUNC_MAP:
            mapped = MATH_FUNC_MAP[func_name]
            if "{0}" in mapped:
                return mapped.format(*args)
            return f"{mapped}({', '.join(args)})"
        if func_name != "sum":
            self._refuse_unknown_function(node)
        return self._copy_without_state(node, sec_id)

    def _security_timeframe_expr(self, sec_id: int) -> str:
        """C++ expression for the timeframe of a request.security evaluator."""
        info = self._security_eval_info[sec_id]
        if info.get("tf"):
            return self._security_tf_literal(info["tf"])
        if info.get("tf_expr"):
            return info["tf_expr"]
        return "script_tf_"

    def _build_security_timeframe_member(self, sec_id: int, node: MemberAccess) -> str | None:
        """Lower timeframe.* reads inside request.security to the requested TF."""
        tf = self._security_timeframe_expr(sec_id)
        member = node.member
        if member == "period":
            return self._period_cpp(node, tf)
        if member == "main_period":
            return self._period_cpp(node, "main_period()")
        if member == "multiplier":
            return f"tf_multiplier({tf})"
        if member == "isintraday":
            return f"tf_is_intraday({tf})"
        if member == "isminutes":
            return f"(tf_is_intraday({tf}) && !tf_is_seconds({tf}))"
        if member == "isdaily":
            return f"tf_is_daily({tf})"
        if member == "isweekly":
            return f"tf_is_weekly({tf})"
        if member == "ismonthly":
            return f"tf_is_monthly({tf})"
        if member == "isdwm":
            return f"(tf_is_daily({tf}) || tf_is_weekly({tf}) || tf_is_monthly({tf}))"
        if member == "isseconds":
            return f"tf_is_seconds({tf})"
        if member == "in_seconds":
            return f"tf_to_seconds({tf})"
        if member == "isticks":
            return "false"
        return None

    def _security_local_value(
        self,
        expr_cpp: str,
        value,
        cpp_type: str | None,
        helper_binding_stack: tuple[dict[str, ASTNode], ...],
    ) -> str:
        """``expr_cpp`` as stored in an evaluator local of ``cpp_type``:
        ``na`` spelled for that type, and a value narrowed to ``int`` or
        ``bool`` without losing ``na`` (quirk 9), as the chart declares its
        locals -- ``na<double>()`` in a ``bool`` is true, in an ``int``
        undefined. Use the evaluator's storage width when it differs from the
        chart's, including a helper's integer history read."""
        if (cpp_type and cpp_type.startswith("_PFArrayHistoryValue<")
                and self._selection_node_is_na(value)):
            return self._missing_array(cpp_type, value)
        if cpp_type not in _SECURITY_SCALAR_CPP:
            return expr_cpp
        if value is None or isinstance(value, NaLiteral):
            return f"na<{cpp_type}>()"
        if cpp_type == "double":
            return self._security_float_cpp(expr_cpp, value, helper_binding_stack)
        if cpp_type in ("int", "int64_t", "bool"):
            if (cpp_type == "int"
                    and self._security_bound_series_type(value, helper_binding_stack) == "int64_t"):
                return na_preserving_int_cast(expr_cpp, cpp_type)
            return self._coerce_int_slot(
                expr_cpp, value, cpp_type,
                value_is_double=self._security_emits_double(value, helper_binding_stack),
            )
        return expr_cpp

    def _security_float_cpp(self, rendered, node, bindings=()) -> str:
        """``rendered``, a value of the evaluator, for a ``double``. Only a
        color is a whole number of C++ there that can be missing."""
        if not self._security_in(bindings, self._integer_na_operand, node):
            return rendered
        return self._coerce_double_slot(rendered, None)

    def _security_float_slot(self, rendered, value, bindings=()) -> str:
        """``rendered``, the C++ of ``value``, where a name that is a float stands
        for it. The chart keeps that name in a double, so a whole number of C++
        becomes one here too: after ``float x = bar_index`` neither ``x * x`` nor
        ``math.abs(x) / 2`` is worked out in whole numbers. A number that can be
        missing is a double already."""
        if (self._security_emits_double(value, bindings)
                or not self._security_is_whole(value, bindings)):
            return rendered
        return f"(double)({rendered})"

    def _security_float_global(self, name: str) -> bool:
        """Whether the script's ``name`` is a float whatever its value is."""
        symbol = self._variable_symbol(name)
        return symbol is not None and self._global_float_na_selection(name, symbol.pine_type)

    def _security_is_whole(self, node, bindings) -> bool:
        """Whether the evaluator has a whole number of C++ for ``node``, if it has
        no double. A name stands for its value here, and that can be one although
        ``_int_range`` knows nothing of the name: of ``float x = bar_index``, and
        of a parameter that another call gives a price."""
        if self._int_range(node) is not None:
            return True
        if isinstance(node, Identifier):
            value, names = self._security_held(node, bindings)
            if isinstance(value, str):
                return self._security_local_cpp_types.get(value) in NA_PRESERVING_INT_TYPES
            if value is not node:
                return self._security_is_whole(value, names)
            if (not self._security_identifier_is_global_binding(node)
                    or node.name in self._global_mutable_infos):
                return False
            whole = self._security_whole_globals
            if node.name not in whole:
                whole[node.name] = False
                whole[node.name] = self._security_is_whole(
                    self.ctx.global_expr_map.get(node.name), ())
            return whole[node.name]
        if isinstance(node, UnaryOp):
            return self._security_is_whole(node.operand, bindings)
        if isinstance(node, Ternary):
            return (self._security_is_whole(node.true_val, bindings)
                    and self._security_is_whole(node.false_val, bindings))
        return (isinstance(node, BinOp) and node.op in ("+", "-", "*")
                and self._security_is_whole(node.left, bindings)
                and self._security_is_whole(node.right, bindings))

    def _security_linear_helper_storage_frame(self, plan: dict) -> dict:
        """A linear helper's own locals as its final expression reads them
        (``_emit_security_linear_helper_call_scoped``), for the question
        whether one is a double. Every local shadows a same-named outer
        binding, and a tuple element's is ``auto``: not known double."""
        func_name = plan["func_info"].name
        local_series = set(plan.get("local_series_names", ()))
        frame: dict = {}

        def hold(name: str, double: bool) -> None:
            key = f"@storage:{func_name}:{name}"
            frame[name] = self._security_series_binding(key) if double else key

        for stmt in plan["body"]:
            if isinstance(stmt, TupleAssign):
                for name in stmt.names:
                    if name and name != "_":
                        hold(name, name in local_series)
            elif isinstance(stmt, VarDecl):
                if stmt.is_var or stmt.is_varip or stmt.name in local_series:
                    double = self._security_helper_series_type(stmt) in ("double", "bool")
                else:
                    double = self._security_in(
                        plan["binding_stack"], self._type_for_decl, stmt) == "double"
                hold(stmt.name, double)
        return frame

    def _security_helper_series_ref(self, series_name: str) -> str:
        """The typed map entry holding one helper series or its initial seed."""
        element = self._security_series_types.get(series_name, "double")
        store = _SECURITY_HELPER_SERIES_STORES[element]
        key = self._cpp_string_escape(series_name)
        capacity = self._resolved_history_capacity()
        if capacity is not None:
            return _SECURITY_HELPER_SERIES_REF.format(
                store=store, key=key, capacity=capacity,
            )
        return f'{store}["{key}"]'

    # The helper series that hold a bool, as a double.
    _security_bool_series: frozenset[str] = frozenset()

    def _security_helper_series_value(self, series_name: str, index_cpp: str) -> str:
        """A helper series read, restoring a color's ordinary integer type and,
        for the past of a bool, the false that it is before the first bar."""
        value = f"{self._security_helper_series_ref(series_name)}[{index_cpp}]"
        if series_name in self._security_color_series:
            return na_preserving_int_cast(value, PINE_TYPE_TO_CPP[PineType.COLOR])
        if index_cpp != "0" and series_name in self._security_bool_series:
            return pine_truth_cast(value)
        return value

    def _security_helper_var_is_color(self, stmt: VarDecl) -> bool:
        """Use this declaration's Pine type, never its name or integer width."""
        if stmt.type_hint:
            return stmt.type_hint == "color"
        spec = self.ctx.var_member_type_specs_by_node.get(id(stmt))
        if spec is not None and spec.kind == "primitive" and spec.name == "color":
            return True
        metadata = self.ctx.var_member_metadata_by_node.get(id(stmt))
        if metadata is not None and metadata[2] == PineType.COLOR:
            return True
        # The analyzer's coarse type of a color constructor can be FLOAT.
        # Reuse the ordinary color-expression typing for its initializer.
        return self._is_color_value(stmt.value)

    @staticmethod
    def _security_color_series_store(expr_cpp: str) -> str:
        """Packed 32-bit ARGB fits exactly in double; preserve color na too."""
        return (
            f"[&]() -> double {{ auto _pf_color = ({expr_cpp}); "
            "return is_na(_pf_color) ? na<double>() : "
            "static_cast<double>(_pf_color); }()"
        )

    def _security_helper_series_type(self, stmt: VarDecl) -> str:
        """Resolve the declaration, not the C++ type of a nullable initializer."""
        if getattr(self, "_index_int_widths", {}).get((id(stmt), stmt.name)) is not None:
            return "double"
        if (stmt.annotations or {}).get(FLOAT_REASSIGNMENT):
            return "double"
        if self._security_helper_var_is_color(stmt):
            return "color"
        metadata = self.ctx.var_member_metadata_by_node.get(id(stmt))
        if stmt.type_hint == "int" or (
                not stmt.type_hint and metadata and metadata[2] == PineType.INT):
            return "int64_t"
        # Asked ahead of the function's lines, too: a name in the value is
        # the function's own there as well.
        cpp_type = self._security_in(self._security_names or ({},), self._type_for_decl, stmt)
        return "int64_t" if cpp_type == "int" else cpp_type

    def _security_register_helper_series(self, stmt, name: str) -> str:
        element = self._security_helper_series_type(stmt)
        if element in ("int64_t", "std::string"):
            self._security_series_types[name] = element
            self._security_series_types[f"{name}@var_seed"] = element
        elif element == "bool":
            self._security_bool_series |= {name}
        return element

    def _security_names_ahead(self, call, bindings) -> tuple:
        """The binding stack of the function that ``call`` runs, for a question
        about its lines before they are written: each parameter with what it
        is given, each local with a name that says whether it holds a text."""
        try:
            info, stack = self._security_bind_helper_args(call, bindings)
        except CompileError as error:
            if getattr(error, "limit", False):
                raise
            # Refused where the call is written.
            return ()
        self._security_local_cpp_types["@text"] = "std::string"
        own: dict[str, str] = {}
        names = (*stack, own)
        for node, _depth in iter_ast_nodes(info.node):
            if (isinstance(node, VarDecl) and node.name not in own
                    and node.name not in info.node.params):
                text = (node.type_hint == "string" if node.type_hint
                        else self._security_value_is_string(node.value, names, ()))
                own[node.name] = "@text" if text else "@value"
        return names

    def _security_helper_series_stores(self) -> dict[str, str]:
        """Discover typed helper maps before emitting members and run resets."""
        needed = {"double"}
        seen: set[str | tuple] = set()
        global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}

        def nodes(node):
            if isinstance(node, ASTNode):
                yield node
                for name, value in vars(node).items():
                    if name != "annotations":
                        yield from nodes(value)
            elif isinstance(node, (list, tuple)):
                for item in node:
                    yield from nodes(item)
            elif isinstance(node, dict):
                for item in node.values():
                    yield from nodes(item)

        def kind_given(name: Identifier) -> tuple[bool, TypeSpec | None]:
            return self._security_holds_text(name), self._security_given_element(name)

        def scan_expr(node, series=(), bindings=()) -> None:
            for child in nodes(node):
                # A mutable global has a dedicated copy. Only declarations
                # inside the payload, its selections and helpers need maps.
                if (isinstance(child, VarDecl) and child is not node
                        and (child.is_var or child.is_varip or child.name in series)):
                    needed.add(self._security_in(
                        bindings, self._security_helper_series_type, child))
                if isinstance(child, TupleAssign) and not set(series).isdisjoint(child.names):
                    # Every other element keeps its past as a float.
                    needed.update(
                        cpp_type for name, cpp_type in zip(
                            child.names,
                            self._security_in(bindings, self._tuple_binding_cpp_types, child))
                        if name in series and cpp_type == "std::string")
                if isinstance(child, Identifier):
                    # A payload re-evaluates the globals it reads (and the
                    # statements rebinding a mutable one) on the requested bar.
                    name_key = f"global:{child.name}"
                    if name_key in seen:
                        continue
                    seen.add(name_key)
                    info = self._global_mutable_infos.get(child.name)
                    if info is not None:
                        for stmt in getattr(info, "source_stmts", []) or []:
                            scan_expr(stmt)
                    elif child.name in global_expr_map:
                        scan_expr(global_expr_map[child.name])
                    continue
                key = self._security_user_call_key(child)
                info = self._func_info_map.get(key)
                if info is None or info.node is None:
                    continue
                # A local has the type of what its function was given: a text,
                # or a color out of a list, has a store of its own.
                inside = self._security_names_ahead(child, bindings)
                reach = (key, *(
                    self._security_in(inside, kind_given, Identifier(name=name))
                    for name in info.node.params))
                if reach in seen:
                    continue
                seen.add(reach)
                scan_expr(info.node.body, self.ctx.func_series_vars.get(info.name, ()), inside)

        for item in self._security_calls:
            scan_expr(item.get("expr_node"))
        return {family: store for family, store in _SECURITY_HELPER_SERIES_STORES.items()
                if family in needed}

    @staticmethod
    def _security_series_binding(series_name: str) -> str:
        return f"@series:{series_name}"

    @staticmethod
    def _security_series_binding_target(binding: str) -> str | None:
        if isinstance(binding, str) and binding.startswith("@series:"):
            return binding[len("@series:") :]
        return None

    def _security_bound_series_type(self, node, bindings) -> str | None:
        """Read a helper's current and historical slots at the same width."""
        selection = getattr(self, "_security_selection_context", None)
        if selection is not None:
            current = selection["reads"].get(id(node))
            held = selection["types"].get(current)
            if current in selection["states"] or held in ("int", "int64_t", "double"):
                return held
        receiver = node.object if isinstance(node, Subscript) else node
        if (not isinstance(receiver, Identifier)
                or self._security_identifier_is_global_binding(receiver)):
            return None
        context = self._security_lookup_helper_binding_context(receiver.name, bindings)
        if context is None:
            return None
        series = self._security_series_binding_target(context[0])
        if series is None or series in self._security_color_series:
            return None
        return self._security_series_types.get(series, "double")

    def _emit_security_linear_helper_call(
        self,
        sec_id: int,
        plan: dict,
        ta_results: dict,
        security_mutable_names: set[str],
        lines: list[str],
        resolving: set[str] | None = None,
    ) -> str:
        """Inline one linear helper against isolated lexical collection state."""
        saved = (
            self._current_func_collection_specs,
            self._current_func_collection_shadows,
            self._collection_types,
            self._array_vars,
            self._map_vars,
            self._matrix_specs,
            self._security_names,
        )
        self._current_func_collection_specs = {}
        self._current_func_collection_shadows = set()
        self._collection_types = dict(self._collection_types)
        self._array_vars = set(self._array_vars)
        self._map_vars = set(self._map_vars)
        self._matrix_specs = dict(self._matrix_specs)
        try:
            return self._emit_security_linear_helper_call_scoped(
                sec_id,
                plan,
                ta_results,
                security_mutable_names,
                lines,
                resolving,
            )
        finally:
            (
                self._current_func_collection_specs,
                self._current_func_collection_shadows,
                self._collection_types,
                self._array_vars,
                self._map_vars,
                self._matrix_specs,
                self._security_names,
            ) = saved

    def _emit_security_series_value(
        self, sec_id, ref, expr_cpp, pad, lines, *, single_push=False,
    ) -> None:
        """The helper-local requested-slot protocol, shared by argument cells.

        Preserve the shipped spelling for existing locals. A new argument
        uses one push branch so its once-only sample is explicit in the TU.
        In a loop every pass writes the bar's one slot, so the last one stays.
        """
        if getattr(self, "_security_loop", None) is not None:
            lines.append(pad + self._security_loop_slot(sec_id, ref))
            lines.append(f"{pad}{ref}.update({expr_cpp});")
            return
        is_new = self._security_slot_is_new_cpp(sec_id)
        if single_push:
            lines.append(
                f'{pad}if ({ref}.size() == 0 || {is_new}) {{')
        else:
            lines.append(f'{pad}if ({ref}.size() == 0) {{')
            lines.append(f'{pad}    {ref}.push({expr_cpp});')
            lines.append(f'{pad}}} else if ({is_new}) {{')
        lines.append(f'{pad}    {ref}.push({expr_cpp});')
        lines.append(f'{pad}}} else {{')
        lines.append(f'{pad}    {ref}.update({expr_cpp});')
        lines.append(f'{pad}}}')

    def _emit_security_linear_helper_call_scoped(
        self,
        sec_id: int,
        plan: dict,
        ta_results: dict,
        security_mutable_names: set[str],
        lines: list[str],
        resolving: set[str] | None = None,
    ) -> str:
        if plan["mode"] != "linear":
            self._codegen_error(
                plan["func_info"].node,
                "Internal security helper emission requested for a non-linear helper plan",
            )
        local_cpp_bindings: dict[str, str] = {}
        runtime_stack = plan["binding_stack"] + (local_cpp_bindings,)
        local_series_names = set(plan.get("local_series_names", ()))
        lowers_writes = self._security_lowers_writes(sec_id)
        own_writes = self._security_own_writes(plan["func_info"].node) if lowers_writes else {}

        def _series_expr(binding_name: str, index_expr: str) -> str:
            return self._security_helper_series_value(binding_name, index_expr)

        def emit_series_value(series_name: str, expr_cpp: str, pad: str) -> None:
            """One requested bar's value of a helper local read with history:
            pushed on a new requested bar, rewritten on a recomputation."""
            ref = self._security_helper_series_ref(series_name)
            self._emit_security_series_value(sec_id, ref, expr_cpp, pad, lines)

        def emit_stmt(stmt: ASTNode, active_bindings: dict[str, str], indent: int) -> None:
            bindings = plan["binding_stack"] + (active_bindings,)
            self._security_names = bindings
            with marks_ahead(stmt, bindings, indent):
                emit_one(stmt, active_bindings, indent)

        def marks_ahead(stmt: ASTNode | None, bindings: tuple, indent: int):
            return self._security_marks_ahead(
                sec_id,
                self._security_marks_before(
                    sec_id, plan["func_info"].node, stmt, ta_results, bindings),
                ta_results, resolving, security_mutable_names, bindings, lines, "    " * indent)

        def emit_one(stmt: ASTNode, active_bindings: dict[str, str], indent: int) -> None:
            pad = "    " * indent
            runtime_stack_local = plan["binding_stack"] + (active_bindings,)
            self._security_names = runtime_stack_local

            def activate_decl(stored=None) -> None:
                spec = (stored or self._array_ids.bindings.get((id(stmt), stmt.name))
                        or self._callable_collection_bindings.get(id(stmt)))
                if spec is None:
                    inferred = self._type_spec_from_expr(stmt.value)
                    if (inferred is not None
                            and inferred.kind in {"array", "map", "matrix"}):
                        spec = inferred
                self._activate_callable_collection_binding(stmt.name, spec)
                self._security_local_specs[active_bindings[stmt.name]] = (
                    self._collection_spec_for_name(stmt.name))

            if isinstance(stmt, VarDecl):
                self._refuse_stored_collection(stmt)
                if stmt.is_varip:
                    self._security_check_helper_varip(
                        stmt, plan["call_node"], sec_id=sec_id)
                is_persistent_var = stmt.is_var or stmt.is_varip
                array_spec = self._array_ids.bindings.get((id(stmt), stmt.name))
                if array_spec is not None:
                    cpp_type = self._nullable_local_array_type(stmt)
                    func = plan["func_info"].name
                    local = self._security_next_inline_name(sec_id, func, stmt.name)
                    with self._security_array_typed(stmt, array_spec):
                        initial = self._build_security_expr(
                            sec_id, stmt.value, None, ta_results, resolving,
                            security_mutable_names, runtime_stack_local, lines,
                            expected_type=cpp_type)
                    if is_persistent_var:
                        self._security_series_tf_emitted_state.add((sec_id, id(stmt)))
                        site = self._security_local_series_name(
                            sec_id, func, stmt, stmt.name, plan["binding_stack"])
                        # A global can have the same spelling as this call's
                        # generated suffix. Its saved value is another member.
                        saved = f"_pf_closed_local{site}"
                        self._security_array_vars[sec_id][saved] = cpp_type, stmt.is_varip
                        # Repeated reaches on one bar share the live slot. A
                        # recomputation starts from the last saved array.
                        lines.extend((
                            f"{pad}if (!{saved}_now) {{",
                            f"{pad}    if ({saved}) {saved}_now.emplace({saved}->detached());",
                            f"{pad}    else {saved}_now.emplace({initial});",
                            f"{pad}}}",
                            f"{pad}auto& {local} = *{saved}_now;",
                        ))
                    else:
                        lines.append(f"{pad}{cpp_type} {local} = {initial};")
                    active_bindings[stmt.name] = local
                    self._security_local_cpp_types[local] = cpp_type
                    activate_decl()
                    return
                if stmt.name in local_series_names or is_persistent_var:
                    # A local further out with this name is another variable.
                    binding = self._security_series_binding(
                        self._security_local_series_name(
                            sec_id, plan["func_info"].name, stmt, stmt.name,
                            plan["binding_stack"])
                    )
                    series_name = self._security_series_binding_target(binding)
                    assert series_name is not None
                    cpp_type = self._security_register_helper_series(stmt, series_name)
                    expr_cpp = self._build_security_expr(
                        sec_id,
                        stmt.value,
                        None,
                        ta_results,
                        resolving,
                        security_mutable_names,
                        runtime_stack_local,
                        lines,
                        expected_type=cpp_type,
                    )
                    active_bindings[stmt.name] = binding
                    if is_persistent_var:
                        self._security_series_tf_emitted_state.add((sec_id, id(stmt)))
                        self._security_persistent_helper_series.add(series_name)
                    if cpp_type == "color":
                        self._security_color_series.add(series_name)
                        expr_cpp = self._security_color_series_store(expr_cpp)
                    elif cpp_type in ("int64_t", "std::string"):
                        expr_cpp = self._security_local_value(
                            expr_cpp, stmt.value, cpp_type, runtime_stack_local)
                    else:
                        expr_cpp = self._security_float_cpp(
                            expr_cpp, stmt.value, runtime_stack_local)
                    if is_persistent_var:
                        if cpp_type not in {"double", "int64_t", "bool", "std::string", "color"}:
                            self._codegen_error(
                                stmt,
                                "request.security helper-local var state currently supports only int, float, bool and string values or color values",
                                hint="Hoist collection, UDT, or drawing state outside request.security().",
                            )
                        # A Pine ``var`` initializer runs once per helper call
                        # site in the requested context.  On a new requested
                        # bar the prior committed value is carried forward; on
                        # a lookahead/realtime recomputation of the current
                        # requested bar it rolls back before the helper body is
                        # evaluated again.  ``Series[1]`` is that rollback
                        # value after the first bar.  The companion seed entry
                        # holds the seed for this first-bar evaluation.
                        seed_name = f"{series_name}@var_seed"
                        ref = self._security_helper_series_ref(series_name)
                        if self._security_loop is not None:
                            lines.append(pad + self._security_loop_slot(sec_id, ref, expr_cpp))
                            activate_decl()
                            return
                        if indent > 2:
                            lines.extend(self._security_arm_var(
                                sec_id, series_name, expr_cpp, pad, stmt.is_varip))
                            activate_decl()
                            return
                        is_new = self._security_slot_is_new_cpp(sec_id)
                        if stmt.is_varip:
                            # Keep the current slot across updates. A new
                            # requested bar still opens a new history slot.
                            lines.append(f"{pad}if ({ref}.size() == 0) {ref}.push({expr_cpp});")
                            lines.append(f"{pad}else if ({is_new}) {ref}.push({ref}[0]);")
                            activate_decl()
                            return
                        seed_ref = self._security_helper_series_ref(seed_name)
                        lines.append(f'{pad}if ({ref}.size() == 0) {{')
                        lines.append(f'{pad}    {seed_ref}.push({expr_cpp});')
                        lines.append(f'{pad}    {ref}.push({seed_ref}[0]);')
                        lines.append(f'{pad}}} else if ({is_new}) {{')
                        lines.append(f'{pad}    {ref}.push({ref}[0]);')
                        lines.append(f'{pad}}} else {{')
                        lines.extend(self._security_var_reseed_lines(
                            stmt, runtime_stack_local, ref, seed_ref, expr_cpp, pad))
                        lines.append(
                            f'{pad}    {ref}.update({ref}.size() > 1 '
                            f'? {ref}[1] : {seed_ref}[0]);'
                        )
                        lines.append(f'{pad}}}')
                    else:
                        emit_series_value(series_name, expr_cpp, pad)
                    activate_decl()
                    return

                made = (isinstance(stmt.value, FuncCall) if lowers_writes
                        else self._security_requested_calls
                        and self._security_collection_call(stmt.value) is not None)
                spec = self._callable_collection_bindings.get(id(stmt)) if made else None
                if spec == TypeSpec.array(TypeSpec.primitive("float")) and not stmt.type_hint:
                    # The list of a definition whose parameters had no type yet.
                    # What this call gives them can make it one of texts.
                    own = self._type_spec_from_expr(stmt.value)
                    if own is not None and own.kind == "array" and own.element in NOT_NUMBERS:
                        spec = own
                if spec is not None and spec.kind == "array":
                    # The declaration's own storage knows the width of a row
                    # of whole numbers, even while inlining another function.
                    spec = self._array_widths.widen(spec, self._array_widths.nodes.get(id(stmt), ()))
                if (spec is not None
                        and self._widen_array_spec_for_name(stmt.name, spec) != spec):
                    # A read by name would take that array's wide integers.
                    if lowers_writes:
                        self._security_refuse_helper_stmt(stmt)
                    spec = None
                if spec is not None:
                    # The type recorded for this very declaration: a variable
                    # of the script can have the same name and another type.
                    local_name = self._security_next_inline_name(
                        sec_id, plan["func_info"].name, stmt.name)
                    cpp_type = (self._nullable_local_array_type(stmt)
                                or self._type_spec_to_cpp(spec))
                    outer_expected = getattr(self, "_array_ctor_expected", None)
                    self._array_ctor_expected = (stmt.value, spec)
                    try:
                        expr_cpp = self._build_security_expr(
                            sec_id, stmt.value, None, ta_results, resolving,
                            security_mutable_names, runtime_stack_local, lines)
                    finally:
                        self._array_ctor_expected = outer_expected
                    active_bindings[stmt.name] = local_name
                    self._security_local_cpp_types[local_name] = cpp_type
                    lines.append(f"{pad}{cpp_type} {local_name} = {expr_cpp};")
                    activate_decl(spec)
                    return

                # A local further out with this name is another variable: the
                # value can read it, and no line of this block writes it.
                local_name = self._security_next_inline_name(
                    sec_id,
                    plan["func_info"].name,
                    stmt.name,
                )
                cpp_type = self._type_for_decl(stmt)
                with self._security_array_typed(stmt):
                    expr_cpp = self._build_security_expr(
                        sec_id,
                        stmt.value,
                        None,
                        ta_results,
                        resolving,
                        security_mutable_names,
                        runtime_stack_local,
                        lines,
                    )
                expr_cpp = self._security_local_value(
                    expr_cpp, stmt.value, cpp_type, runtime_stack_local
                )
                active_bindings[stmt.name] = local_name
                self._security_local_cpp_types[local_name] = cpp_type
                lines.append(f"{pad}{cpp_type} {local_name} = {expr_cpp};")
                activate_decl()
                return

            if isinstance(stmt, Assignment):
                target_name = self._get_target_name(stmt.target)
                if target_name is None:
                    self._security_refuse_field_write(stmt)
                binding = active_bindings.get(target_name)
                if binding is None:
                    self._codegen_error(
                        stmt,
                        "request.security multi-statement helper assignment target must be declared before use",
                    )
                self._refuse_stored_collection(stmt)
                series_name = self._security_series_binding_target(binding)
                series_type = (self._security_series_types.get(series_name, "double")
                               if series_name is not None else None)
                array_spec = self._array_ids.bindings.get(self._history_declaration(stmt.target))
                expected = (self._security_local_cpp_types.get(binding)
                            if array_spec is not None else series_type)
                with self._security_array_typed(stmt, array_spec) if array_spec else nullcontext():
                    expr_cpp = self._build_security_expr(
                        sec_id,
                        stmt.value,
                        None,
                        ta_results,
                        resolving,
                        security_mutable_names,
                        runtime_stack_local,
                        lines,
                        expected_type=expected if stmt.op == ":=" else None,
                    )
                if stmt.op != ":=" and self._index_int_width(stmt.target) is not None:
                    current = binding if series_name is None else _series_expr(series_name, "0")
                    rhs = self._index_int_update(
                        stmt.target, stmt.op, stmt.value, current, expr_cpp)
                    lines.append(
                        f"{pad}{binding} = {rhs};" if series_name is None else
                        f"{pad}{self._security_helper_series_ref(series_name)}.update({rhs});")
                    return
                if series_name is not None:
                    if series_name in self._security_color_series:
                        expr_cpp = self._security_color_series_store(expr_cpp)
                    elif stmt.op == ":=" or series_type == "double":
                        expr_cpp = self._security_local_value(
                            expr_cpp, stmt.value, series_type, runtime_stack_local)
                elif stmt.op == ":=":
                    expr_cpp = self._security_local_value(
                        expr_cpp, stmt.value, self._security_local_cpp_types.get(binding),
                        runtime_stack_local,
                    )
                elif self._security_local_cpp_types.get(binding) == "double":
                    expr_cpp = self._security_float_cpp(
                        expr_cpp, stmt.value, runtime_stack_local)
                if series_name is not None:
                    ref = self._security_helper_series_ref(series_name)
                    if stmt.op == ":=":
                        lines.append(f'{pad}{ref}.update({expr_cpp});')
                    else:
                        op_char = stmt.op[0]
                        current = _series_expr(series_name, "0")
                        rhs = self._compound_assign_rhs(
                            current, stmt.op, expr_cpp, stmt.target, stmt.value,
                            series_type=series_type,
                        )
                        if rhs is None:
                            rhs = f"{current} {op_char} {expr_cpp}"
                        if series_type == "int64_t":
                            rhs = na_preserving_int_cast(rhs, series_type)
                        lines.append(f'{pad}{ref}.update({rhs});')
                    return

                if stmt.op == ":=":
                    lines.append(f"{pad}{binding} = {expr_cpp};")
                else:
                    cpp_type = self._security_local_cpp_types.get(binding)
                    rhs = self._compound_assign_rhs(
                        binding, stmt.op, expr_cpp, stmt.target, stmt.value,
                        series_type=cpp_type)
                    if rhs is None:
                        lines.append(f"{pad}{binding} {stmt.op} {expr_cpp};")
                    else:
                        result = BinOp(left=stmt.target, op=stmt.op[0], right=stmt.value)
                        rhs = self._security_local_value(
                            rhs, result, cpp_type, runtime_stack_local)
                        lines.append(f"{pad}{binding} = {rhs};")
                return

            if isinstance(stmt, IfStmt):
                cond_cpp = self._build_security_expr(
                    sec_id,
                    stmt.condition,
                    None,
                    ta_results,
                    resolving,
                    security_mutable_names,
                    runtime_stack_local,
                    lines,
                )
                with self._security_block_opener(lines, len(lines)):
                    lines.append(
                        f"{pad}if ({self._coerce_bool_expr(cond_cpp, stmt.condition)}) {{"
                    )
                    body_bindings = dict(active_bindings)
                    body_state = (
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
                    saved_scope = self._security_open_scope((id(stmt), "then"))
                    try:
                        for child in stmt.body:
                            emit_stmt(child, body_bindings, indent + 1)
                    finally:
                        self._security_scope_path = saved_scope
                        (
                            self._current_func_collection_specs,
                            self._current_func_collection_shadows,
                            self._collection_types,
                            self._array_vars,
                            self._map_vars,
                            self._matrix_specs,
                        ) = body_state
                    if stmt.else_body:
                        lines.append(f"{pad}}} else {{")
                        else_bindings = dict(active_bindings)
                        else_state = (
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
                        saved_scope = self._security_open_scope((id(stmt), "else"))
                        try:
                            for child in stmt.else_body:
                                emit_stmt(child, else_bindings, indent + 1)
                        finally:
                            self._security_scope_path = saved_scope
                            (
                                self._current_func_collection_specs,
                                self._current_func_collection_shadows,
                                self._collection_types,
                                self._array_vars,
                                self._map_vars,
                                self._matrix_specs,
                            ) = else_state
                    lines.append(f"{pad}}}")
                return

            if isinstance(stmt, TupleAssign):
                # ``[a, b] = rhs``: evaluate the tuple once in the requested
                # context, then bind each named element to its own local (a
                # TA tuple result's field, else the tuple's element).
                value_cpp = self._build_security_expr(
                    sec_id,
                    stmt.value,
                    None,
                    ta_results,
                    resolving,
                    security_mutable_names,
                    runtime_stack_local,
                    lines,
                )
                temp = self._security_next_inline_name(
                    sec_id, plan["func_info"].name, "tuple"
                )
                lines.append(f"{pad}auto {temp} = {value_cpp};")
                fields = self._security_tuple_value_fields(
                    stmt.value, runtime_stack_local
                )
                # A request for finer bars gives one array for each name.
                arrays = [
                    TypeSpec.primitive({"double": "float", "int64_t": "int64",
                                        "std::string": "string"}.get(element, element))
                    for element in self._lower_tf_tuple_cpp_types(
                        (stmt.value.annotations or {}).get("lower_tf_tuple_element_types", ()))
                ]
                for idx, name in enumerate(stmt.names):
                    if name == "_":
                        continue
                    element = (
                        f"{temp}.{fields[idx]}"
                        if fields is not None and idx < len(fields)
                        else f"std::get<{idx}>({temp})"
                    )
                    if name in local_series_names:
                        series_name = self._security_local_series_name(
                            sec_id, plan["func_info"].name, stmt, name, plan["binding_stack"])
                        if self._security_tuple_element_is_string(
                                stmt.value, idx, runtime_stack_local):
                            if "std::string" not in self._security_helper_stores:
                                # Its type wasn't known where the stores of
                                # the requested functions are declared.
                                self._codegen_error(
                                    stmt,
                                    "request.security helper tuple declaration: a string "
                                    "element read with history is not supported",
                                    hint="Declare the element with its own string variable.",
                                )
                            self._security_series_types[series_name] = "std::string"
                        elif fields is None:
                            # The history holds floats, a color among them.
                            element = self._coerce_double_slot(element, None)
                        emit_series_value(series_name, element, pad)
                        active_bindings[name] = self._security_series_binding(series_name)
                        continue
                    local_name = self._security_next_inline_name(
                        sec_id, plan["func_info"].name, name
                    )
                    lines.append(f"{pad}auto {local_name} = {element};")
                    active_bindings[name] = local_name
                    if idx < len(arrays):
                        self._activate_callable_collection_binding(
                            name, TypeSpec.array(arrays[idx]))
                return

            if isinstance(stmt, (ForStmt, WhileStmt)):
                with self._security_block_collections():
                    emit_loop(stmt, active_bindings, indent)
                return

            if isinstance(stmt, (BreakStmt, ContinueStmt)) and loop_depth[0] > 0:
                lines.append(f"{pad}{'break' if isinstance(stmt, BreakStmt) else 'continue'};")
                return

            if isinstance(stmt, ExprStmt) and isinstance(stmt.expr, _SECURITY_BLOCK_VALUES):
                # A block's trailing value (``lastHigh := ph`` then
                # ``lastHigh``): no effect to lower. Any other call statement
                # stays refused below: it could mutate chart state.
                return

            if isinstance(stmt, ExprStmt) and id(stmt) in own_writes:
                made = own_writes[id(stmt)]
                spec = (self._array_ids.bindings.get((id(made), made.name))
                        or self._callable_collection_bindings[id(made)])
                values = {}
                for operand, slot in self._security_stored_operands(stmt.expr, spec):
                    double = self._element_is_double(slot)
                    value = self._build_security_expr(
                        sec_id, operand, None, ta_results, resolving, security_mutable_names,
                        runtime_stack_local, lines,
                        expected_type="double" if double else self._type_spec_to_cpp(slot))
                    values[id(operand)] = (
                        self._coerce_double_slot(value, None) if double
                        else self._security_stored_value(operand, value, slot, runtime_stack_local))
                with self._discard_result(stmt.expr):
                    write_cpp = self._build_security_expr(
                        sec_id, stmt.expr, None, ta_results, resolving, security_mutable_names,
                        runtime_stack_local, lines, argument_values=values)
                if spec.kind == "matrix" and stmt.expr.callee.member == "concat":
                    # The engine returns the joined matrix.
                    write_cpp = f"{active_bindings[made.name]} = {write_cpp}"
                lines.append(f"{pad}{write_cpp};")
                return

            self._security_refuse_helper_stmt(stmt)

        loop_depth = [0]

        def emit_loop(stmt, active_bindings: dict[str, str], indent: int) -> None:
            """A ``for`` / ``while`` loop of the helper, run on the requested
            bar as TradingView runs it there."""
            self._security_check_loop_body(stmt, plan, set(active_bindings))
            outer_loop = self._security_loop
            self._security_loop = self._security_loop_states.setdefault(sec_id, {})
            try:
                self._emit_security_loop_stmt(
                    sec_id,
                    stmt,
                    plan["func_info"].name,
                    active_bindings,
                    lambda bindings: plan["binding_stack"] + (bindings,),
                    lines,
                    indent,
                    ta_results,
                    resolving,
                    security_mutable_names,
                    loop_depth,
                    emit_stmt,
                )
            finally:
                self._security_loop = outer_loop

        for stmt in plan["body"]:
            emit_stmt(stmt, local_cpp_bindings, indent=2)

        # The last statement, where its value is the result and it isn't one
        # of the lines above.
        final = next(iter(plan["func_info"].node.body[len(plan["body"]):]), None)
        with marks_ahead(final, runtime_stack, 2):
            result = self._build_security_expr(
                sec_id,
                plan["expr"],
                None,
                ta_results,
                resolving,
                security_mutable_names,
                runtime_stack,
                lines,
            )
        collections = lowers_writes or self._security_requested_calls and any(
            self._security_collection_call(node) is not None
            for node, _depth in iter_ast_nodes(plan["func_info"].node))
        if collections and self._infer_type(plan["call_node"]) in ("int", "int64_t", "double"):
            # The caller no longer knows what the collections hold.
            self._security_double_results[id(plan["call_node"])] = (
                self._security_emits_double(plan["expr"], runtime_stack))
        return result

    @contextmanager
    def _security_block_collections(self):
        """After a block its names stand for the same arrays, matrices and maps
        as before it, whatever its lines declared."""
        fields = ("_current_func_collection_specs", "_current_func_collection_shadows",
                  "_collection_types", "_array_vars", "_map_vars", "_matrix_specs")
        saved = {field: getattr(self, field) for field in fields}
        vars(self).update((field, value.copy()) for field, value in saved.items())
        try:
            yield
        finally:
            vars(self).update(saved)

    def _security_reads_kept_integer(self, node, bindings) -> bool:
        """Whether ``node``, written where ``bindings`` stand, can read a whole
        number that a requested function keeps: by its name, as an argument or
        as what a function gives. It has 64 bits there, also where the chart
        holds the variable in 32."""
        if "int64_t" not in self._security_series_types.values():
            return False
        # An arm of a long choice is asked before the whole, and not searched again.
        searched = self.__dict__.setdefault("_security_without_kept_integers", {})
        pending, seen = [(node, bindings)], {}
        while pending:
            value, names = pending.pop()
            key = id(value), id(names)
            if key in searched or key in seen:
                continue
            # Both are kept, so that their ids name no others.
            seen[key] = value, names
            if self._security_user_call_key(value) is not None:
                return True
            held, inside = self._security_held(value, names)
            series = self._security_series_binding_target(held)
            if series is not None and self._security_series_types.get(series) == "int64_t":
                return True
            if held is not value and not isinstance(held, str):
                pending.append((held, inside))
            pending.extend((child, names) for child in syntax_children(value))
        searched.update(seen)
        return False

    def _security_loop_bound(self, cpp: str, node, cpp_type: str, bindings, *,
                             value_is_double: bool | None = None) -> str:
        """``_coerce_int_slot`` for the start, the end or the step of a loop
        whose header reads the names of ``bindings``."""
        return self._security_in(
            bindings, lambda bound: self._coerce_int_slot(
                cpp, bound, cpp_type, value_is_double=value_is_double), node)

    def _emit_security_loop_stmt(
        self,
        sec_id: int,
        stmt: ForStmt | WhileStmt,
        name_prefix: str,
        active_bindings: dict[str, str],
        make_stack,
        lines: list[str],
        indent: int,
        ta_results: dict,
        resolving: set[str] | None,
        security_mutable_names: set[str],
        loop_depth: list[int],
        emit_child,
        *,
        allow_while_prelude: bool = False,
        track_local_types: bool = False,
    ) -> None:
        """Emit a ``for`` or ``while`` loop on the requested bar.

        Shared between requested helper bodies and top-level mutable-global
        statement replay so both preserve Pine's direction inference, step
        magnitude, ``to`` refresh, float-step continuation, ``na`` guards,
        and loop watchdog.
        """
        pad = "    " * indent
        runtime_stack_local = make_stack(active_bindings)
        body_bindings = dict(active_bindings)
        counter_cpp_type = "int"

        def build(expr) -> str:
            return self._build_security_expr(
                sec_id, expr, None, ta_results, resolving,
                security_mutable_names, runtime_stack_local, lines,
            )

        def emit_body(body_indent: int) -> None:
            loop_depth[0] += 1
            saved_scope = self._security_open_scope()
            saved_counted = self._current_counted_loop_vars
            saved_loop = self._current_loop_vars
            saved_loop_specs = self._current_loop_var_specs
            saved_local_types = self._current_func_local_types
            saved_locals = self._current_func_locals
            if track_local_types:
                self._current_func_local_types = dict(saved_local_types)
                self._current_func_locals = set(saved_locals)
            if isinstance(stmt, ForStmt) and stmt.var:
                self._current_counted_loop_vars = saved_counted | {stmt.var}
                if track_local_types:
                    self._current_func_local_types[stmt.var] = counter_cpp_type
                    self._current_func_locals.add(stmt.var)
                if counter_cpp_type == "double":
                    self._current_loop_vars = saved_loop | {stmt.var}
                    self._current_loop_var_specs = {
                        **saved_loop_specs,
                        stmt.var: TypeSpec.primitive(counted_loop(stmt).counter_type.value),
                    }
            try:
                for child in stmt.body:
                    emit_child(child, body_bindings, body_indent)
            finally:
                if track_local_types:
                    self._current_func_local_types = saved_local_types
                    self._current_func_locals = saved_locals
                self._current_counted_loop_vars = saved_counted
                self._current_loop_vars = saved_loop
                self._current_loop_var_specs = saved_loop_specs
                self._security_scope_path = saved_scope
                loop_depth[0] -= 1

        timer = self._start_loop_watchdog(stmt, lines, indent)
        if isinstance(stmt, ForStmt):
            types = counter_cpp_type, end_cpp_type = self._counted_loop_cpp_types(stmt)
            start_cpp = build(stmt.start)
            if self._for_header_reads_new_counter(stmt):
                base = self._security_next_inline_name(sec_id, name_prefix, "for")
                names = tuple(
                    f"{base}_{part}" for part in ("start", "end", "step", "down")
                )
                var = self._security_next_inline_name(sec_id, name_prefix, stmt.var)
                body_bindings[stmt.var] = var
                self._security_local_cpp_types[var] = counter_cpp_type
                header_stack = make_stack(body_bindings)

                def render_bound(expr) -> str:
                    prelude: list[str] = []
                    cpp = self._build_security_expr(
                        sec_id, expr, None, ta_results, resolving,
                        security_mutable_names, header_stack, prelude,
                    )
                    if prelude:
                        return "([&]() {\n" + "\n".join(prelude) + f"\nreturn {cpp}; }}())"
                    return cpp

                initial_start = (
                    self._security_float_cpp(f"({start_cpp})", stmt.start, runtime_stack_local)
                    if counter_cpp_type == "double"
                    else self._security_loop_bound(
                        f"({start_cpp})", stmt.start, counter_cpp_type, runtime_stack_local)
                )
                with self._security_block_opener(lines, len(lines)):
                    with self._counter_bound_binding(stmt):
                        self._emit_counter_bound_loop(
                            stmt, lines, indent, types, start=start_cpp, var=var,
                            start_cpp=initial_start,
                            names=names, render=render_bound, emit_body=emit_body,
                            coerce_float=lambda cpp, expr: self._security_float_cpp(
                                cpp, expr, header_stack),
                            is_double=lambda expr: self._security_emits_double(
                                expr, header_stack),
                            coerce_whole=lambda cpp, expr, cpp_type, **asked: (
                                self._security_loop_bound(
                                    cpp, expr, cpp_type, header_stack, **asked)),
                            guard_na=True, timer=timer,
                        )
                return
            # Floating continuations bind their counter above. Keep declarations
            # of requested values in evaluator scope and refresh the end expression.
            end_cpp = build(stmt.end)
            step_cpp = build(stmt.step) if stmt.step is not None else "1"
            start_cpp = self._security_loop_bound(
                f"({start_cpp})", stmt.start, counter_cpp_type, runtime_stack_local)
            end_is_double = self._security_emits_double(stmt.end, runtime_stack_local)
            end_cpp_type = self._loop_end_cpp_type(stmt, end_cpp_type, lambda _end: end_is_double)
            end_cpp = (
                self._security_float_cpp(f"({end_cpp})", stmt.end, runtime_stack_local)
                if end_cpp_type == "double"
                else self._security_loop_bound(
                    f"({end_cpp})", stmt.end, end_cpp_type, runtime_stack_local,
                    value_is_double=end_is_double or None))
            step_cpp = self._security_loop_bound(
                f"({step_cpp})", stmt.step, counter_cpp_type, runtime_stack_local)
            base = self._security_next_inline_name(sec_id, name_prefix, "for")
            names = tuple(f"{base}_{part}" for part in ("start", "end", "step", "down"))
            var = self._security_next_inline_name(
                sec_id, name_prefix, stmt.var or "i")
            self._emit_plain_for_header(
                stmt, lines, indent, var, names, start_cpp, end_cpp, step_cpp,
                True, (counter_cpp_type, end_cpp_type),
            )
            if stmt.var:
                body_bindings[stmt.var] = var
                self._security_local_cpp_types[var] = counter_cpp_type
        else:
            cond_prelude: list[str] = []
            cond_cpp = self._build_security_expr(
                sec_id, stmt.condition, None, ta_results, resolving,
                security_mutable_names, runtime_stack_local, cond_prelude,
            )
            cond_bool = self._coerce_bool_expr(cond_cpp, stmt.condition)
            if cond_prelude:
                if not allow_while_prelude:
                    self._codegen_error(
                        stmt,
                        "request.security helper while-loop conditions must be "
                        "plain expressions of the helper's values",
                    )
                with self._security_block_opener(lines, len(lines)):
                    lines.append(f"{pad}while (true) {{")
                    timer.tick(lines, indent + 1)
                    lines.extend(cond_prelude)
                    lines.append(f"{pad}    if (!({cond_bool})) break;")
                    emit_body(indent + 1)
                    lines.append(f"{pad}}}")
                timer.finish(lines, indent)
                return
            lines.append(f"{pad}while ({cond_bool}) {{")
        with self._security_block_opener(lines, len(lines) - 1):
            timer.tick(lines, indent + 1)
            emit_body(indent + 1)
            lines.append(f"{pad}}}")
        timer.finish(lines, indent)

    def _security_binding_stack_signature(
        self, helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
    ) -> tuple:
        if not helper_binding_stack:
            return ()
        found = getattr(helper_binding_stack, "signature", None)
        if found is not None:
            return found
        def _sig_value(value):
            if isinstance(value, str):
                return value
            return id(value)

        sig_frames = []
        sparse = False
        lazy = getattr(self, "_security_lazy_call_ids", ())
        for idx, frame in enumerate(helper_binding_stack):
            if idx == 0 or isinstance(frame, _SecurityHelperArgumentFrame):
                sig_frames.append(
                    tuple((name, _sig_value(node)) for name, node in sorted(frame.items()))
                )
                if isinstance(frame, _SecurityHelperArgumentFrame) and frame.call is not None:
                    sparse = sparse or id(frame.call) in lazy
            else:
                # Helper-local bindings only need to preserve which locals have been
                # materialized at this point; using raw runtime names here causes
                # the declaration/lookup paths to disagree on the same TA variant.
                sig_frames.append(tuple(sorted(frame.keys())))
        if sparse and self._security_arg_history_sec is not None:
            # Even two calls with *no* parameters can have independent TA
            # state. Different reaches of one call keep the same key. Ids
            # are used for lookup only (_security_variant_order_key).
            sig_frames.append(self._security_argument_call_path(helper_binding_stack))
        return tuple(sig_frames)

    def _security_user_call_key(self, node) -> str | None:
        """The ``_func_info_map`` key of the user function or typed user
        method a request.security payload calls, else None.

        A plain call keeps its spelling, so an undefined name still reaches
        the binder's refusal. ``recv.m(...)`` resolves through its receiver's
        type exactly as the chart visitor does (``_typed_user_method_info``);
        the evaluator inlines it like any helper, so its body reads the
        requested bar instead of calling the chart-bar method.
        """
        if not isinstance(node, FuncCall):
            return None
        callee = node.callee
        if isinstance(callee, Identifier):
            return callee.name if callee.name in self._func_names else None
        if (not isinstance(callee, MemberAccess) or not self._security_requested_calls
                or id(node) in self._security_refused_calls):
            return None
        if callee.member not in self._security_method_member_names():
            return None
        _spec, info = self._typed_user_method_info(callee.object, callee.member)
        if info is None or info.node is None or (
                self._security_method_refusal(info, node) is not None):
            return None
        return info.name

    def _security_active_replayed_mutables(self) -> frozenset[str]:
        """Non-persistent mutable bindings replayed by the active evaluator."""
        sec_id = getattr(self, "_security_arg_history_sec", None)
        if sec_id is None or not (0 <= sec_id < len(self._security_calls)):
            return frozenset()
        item = self._security_calls[sec_id]
        if item.get("dead"):
            return frozenset()
        return frozenset(
            name for name in (item.get("mutable_globals") or ())
            if (info := self._global_mutable_infos.get(name)) is not None
            and not getattr(info, "is_var", False)
        )

    def _security_method_member_names(self) -> set[str]:
        """Member names of the script's typed user methods (``recv.m``)."""
        names = getattr(self, "_security_user_method_members", None)
        if names is None:
            names = self._security_user_method_members = {
                name.rsplit(".", 1)[-1]
                for name, info in self._func_info_map.items()
                if getattr(info, "is_udt_method", False)
            }
        return names

    @staticmethod
    def _security_refusal(error: Exception) -> tuple:
        """Where and why the requested evaluator could not lower something."""
        if isinstance(error, CompileError) and error.diagnostics:
            diagnostic = error.diagnostics[0]
            return diagnostic.location, diagnostic.message.splitlines()[0]
        return None, f"internal error {type(error).__name__}"

    def _security_method_refusal(self, info: FuncInfo, node: FuncCall) -> str | None:
        """Why this request keeps the chart's call of a resolved method, or
        None: its arguments must bind, each to a value the evaluator can hold.
        A receiver can select a method without supplying any of its reads.

        The payload's prepasses walk an inlined method's body. One that one of
        them refuses keeps the chart call instead."""
        cache = getattr(self, "_security_method_refusals", None)
        if cache is None:
            cache = self._security_method_refusals = {}
        key = (id(node), getattr(self, "_security_arg_history_sec", None))
        if key in cache:
            return cache[key]
        # The provisional entry lets the walks enter this call.
        cache[key] = None
        try:
            binding = self._bind_typed_method_args(info, node)
            if any(self._infer_type(arg) not in _SECURITY_SCALAR_CPP
                   for arg in binding.args_by_param):
                cache[key] = "an argument is not a number, a bool or a string"
            else:
                self._ask_security_growth(node)
                self._validate_security_persistent_var_control_flow(node)
                self._collect_security_ohlc_hist_fields(node)
                self._collect_security_ta_hist_indices(node)
        except CompileError as error:
            if getattr(error, "limit", False):
                raise
            cache[key] = self._security_refusal(error)[1]
        return cache[key]

    def _security_refuse_method(self, sec_id, stack, error: Exception) -> bool:
        """Leave the outermost method call of ``stack`` on the chart in this
        request, for something in its body that is refused ahead of the
        evaluator. False if no method call leads there, or if an evaluator is
        open: that one is emitted again without the call it refuses."""
        if getattr(self, "_security_call_clocks", None) is not None:
            return False
        for frame in stack or ():
            if getattr(frame, "method", False) and frame.call is not None:
                self._security_refused_methods.setdefault(sec_id, {}).setdefault(
                    id(frame.call), self._security_refusal(error))
                return True
        return False

    def _security_body_is_expression(self, func_node) -> bool:
        """Whether a user function's body is one expression that reads no
        reassigned global and no ``request.*``, every user call in it such a
        body in turn. Decided once per definition; a body reached again
        through its own calls is not one."""
        cache = getattr(self, "_security_body_expression_cache", None)
        if cache is None:
            cache = self._security_body_expression_cache = {}
        key = id(func_node)
        if key in cache:
            return cache[key]
        cache[key] = False
        body = getattr(func_node, "body", None) or []
        cache[key] = (
            len(body) == 1
            and isinstance(body[0], ExprStmt)
            and self._security_expression_inlinable(body[0].expr)
        )
        return cache[key]

    def _security_expression_inlinable(self, expr) -> bool:
        """``_security_body_is_expression``'s test of one expression."""
        stack = [expr]
        while stack:
            n = stack.pop()
            if isinstance(n, (list, tuple)):
                stack.extend(n)
                continue
            if isinstance(n, dict):
                stack.extend(n.values())
                continue
            if not isinstance(n, ASTNode):
                continue
            if isinstance(n, (IfStmt, SwitchStmt, ForStmt, ForInStmt, WhileStmt)):
                return False
            if (isinstance(n, Identifier)
                    and self._security_identifier_is_global_binding(n)):
                if (n.name in self._global_mutable_infos
                        or not self._security_global_value_inlinable(n.name)):
                    return False
            if isinstance(n, FuncCall):
                _func, namespace = self._resolve_callee(n.callee)
                if namespace == "request":
                    nested = self._runtime_security_call_for_request(n)
                    if nested is None or not (
                            nested.get("runtime_context") or nested.get("inside")):
                        return False
                    # The child owns its payload and state. Its call's value
                    # is supplied by the generic runtime context lookup.
                    continue
                if isinstance(n.callee, Identifier) and n.callee.name in self._func_names:
                    callee = self._func_info_map.get(n.callee.name)
                    if (callee is None or callee.node is None
                            or not self._security_body_is_expression(callee.node)):
                        return False
                elif (isinstance(n.callee, MemberAccess)
                        and n.callee.member in self._security_method_member_names()):
                    _spec, method = self._typed_user_method_info(
                        n.callee.object, n.callee.member)
                    if method is not None and (
                            self._security_user_call_key(n) is None
                            or not self._security_body_is_expression(method.node)):
                        return False
            stack.extend(v for k, v in vars(n).items() if k != "annotations")
        return True

    def _security_global_value_inlinable(self, name: str) -> bool:
        """``_security_body_is_expression``'s test of a global the body reads:
        its value, through the globals it reads in turn."""
        if name in self._direct_program_tuple_bindings:
            # The declaration is evaluated once in the evaluator prologue,
            # including a multi-statement tuple helper.
            return True
        cache = getattr(self, "_security_global_value_cache", None)
        if cache is None:
            cache = self._security_global_value_cache = {}
        if name in cache:
            return cache[name]
        cache[name] = False
        global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
        value = global_expr_map.get(name)
        cache[name] = value is None or self._security_expression_inlinable(value)
        return cache[name]

    def _security_call_inlinable(self, node) -> bool:
        """Whether a payload lowers this call on the requested bar where a
        builtin wraps it: it calls a function or typed method of the script,
        and the evaluator being emitted has not refused it."""
        info = self._func_info_map.get(self._security_user_call_key(node))
        return (info is not None and info.node is not None
                and id(node) not in self._security_refused_calls)

    def _security_pure_body(self, func_node) -> bool:
        """Whether a user function's body is one expression over its
        parameters, the requested bar's fields and literals, through operators
        and positional calls of such functions only. Its value is then the
        same wherever the payload reaches it with the same arguments, and no
        prepass finds anything in it: no TA call, history, ``var`` state,
        global or builtin call. Decided once per definition; a body reached
        again through its own calls is not pure."""
        cache = getattr(self, "_security_pure_body_cache", None)
        if cache is None:
            cache = self._security_pure_body_cache = {}
        key = id(func_node)
        if key not in cache:
            cache[key] = False
            body = getattr(func_node, "body", None) or []
            cache[key] = (
                len(body) == 1
                and isinstance(body[0], ExprStmt)
                and self._security_pure_expr(body[0].expr, set(func_node.params))
            )
        return cache[key]

    def _security_pure_expr(self, expr, params: set[str]) -> bool:
        """``_security_pure_body``'s test of one expression."""
        stack = [expr]
        while stack:
            n = stack.pop()
            if isinstance(n, (NumberLiteral, BoolLiteral, NaLiteral)):
                continue
            if isinstance(n, Identifier):
                if self._security_identifier_is_global_binding(n):
                    # A builtin name the builder spells from ``bar``.
                    if ValueBindings.namespace_name(n) in SECURITY_BAR_FIELDS:
                        continue
                elif n.name in params:
                    continue
                return False
            if isinstance(n, BinOp):
                stack.extend((n.left, n.right))
            elif isinstance(n, UnaryOp):
                stack.append(n.operand)
            elif isinstance(n, Ternary):
                stack.extend((n.condition, n.true_val, n.false_val))
            elif isinstance(n, FuncCall) and self._security_pure_call(n):
                stack.extend(n.args)
            else:
                return False
        return True

    def _security_pure_call(self, node: FuncCall) -> bool:
        """A positional call binding every parameter of a pure user function
        (``_security_pure_body``)."""
        callee = node.callee
        if (not isinstance(callee, Identifier) or node.kwargs
                or callee.name not in self._func_names):
            return False
        info = self._func_info_map.get(callee.name)
        return (info is not None and info.node is not None
                and len(node.args) == len(info.node.params)
                and self._security_pure_body(info.node))

    def _security_referenced_globals(self, root, children=syntax_children) -> set[str]:
        """Global names read through resolved bindings and called helpers."""
        needed: set[str] = set()
        seen: set[int] = set()
        pending = [root]
        globals_ = getattr(self.ctx, "global_expr_map", {}) or {}
        while pending:
            if getattr(self, "_budget", None) is not None:
                self._budget.check(phase=Phase.CODEGEN)
            node = pending.pop()
            if isinstance(node, (list, tuple)):
                pending.extend(node)
                continue
            if not isinstance(node, ASTNode) or id(node) in seen:
                continue
            seen.add(id(node))
            if isinstance(node, Identifier) and self._security_identifier_is_global_binding(node):
                needed.add(node.name)
                value = globals_.get(node.name)
                if value is not None:
                    pending.append(value)
            if isinstance(node, FuncCall):
                key = self._security_user_call_key(node)
                info = self._func_info_map.get(key)
                if info is not None and info.node is not None:
                    pending.extend(info.node.body)
            pending.extend(children(node))
        return needed

    def _security_needed_global_tuples(self, root) -> set[int]:
        """Tuple declarations reached through the payload's resolved bindings.
        What a request in it asks for is worked out by that one."""
        names = self._security_referenced_globals(root, self._security_dependency_children)
        return {id(binding[0]) for name in names
                if (binding := self._direct_program_tuple_bindings.get(name)) is not None}

    def _security_global_tuple_element(
        self, sec_id, name, ta_results, resolving, mutable_names, lines,
    ) -> str:
        """Sample a declaration once; all member reads share its tuple value."""
        cached = self._security_arg_global_values
        if name in cached:
            return cached[name]
        declaration, _index = self._direct_program_tuple_bindings[name]
        key = f"tuple:{id(declaration)}"
        if key in resolving:
            raise AssertionError("cyclic resolved tuple declaration")
        if lines is None:
            element = self._security_pure_user_tuple_element(name, declaration.value)
            if element is not None:
                _info, stack = self._security_bind_helper_args(declaration.value, ())
                return self._build_security_expr(
                    sec_id, element, None, ta_results, resolving,
                    mutable_names, stack, lines,
                )
            raise AssertionError("tuple declaration requires a statement context")
        target = getattr(self, "_security_sample_lines", None)
        hoist = target is not None
        prelude = [] if hoist else lines
        resolving.add(key)
        saved = (
            self._security_sample_lines,
            getattr(self, "_security_scope_path", ()),
            getattr(self, "_security_scope_opener", None),
            getattr(self, "_security_call_clock", None),
        ) if hoist else None
        if hoist:
            self._security_sample_lines = prelude
            self._security_scope_path = ()
            self._security_scope_opener = None
            self._security_call_clock = None
        try:
            value = self._build_security_expr(
                sec_id, declaration.value, None, ta_results, resolving,
                mutable_names, (), prelude,
            )
        finally:
            if hoist:
                (self._security_sample_lines, self._security_scope_path,
                 self._security_scope_opener, self._security_call_clock) = saved
            resolving.remove(key)
        fields = self._security_tuple_value_fields(declaration.value, ()) or ()
        if fields and value.isidentifier():
            # The TA prologue already sampled this tuple once. Read that
            # result directly, preserving its existing field expressions.
            temp = value
        else:
            temp = "_pf" + self._security_next_inline_name(sec_id, "tuple", "value")
            prelude.append(f"        const auto {temp} = {value};")
        if hoist and prelude:
            self._security_declare_in_evaluator(prelude)
        for slot, target_name in enumerate(declaration.names):
            if target_name != "_":
                cached[target_name] = (
                    f"{temp}.{fields[slot]}" if slot < len(fields)
                    else f"std::get<{slot}>({temp})"
                )
        return cached[name]

    def _security_pure_user_tuple_element(self, name: str, call):
        """The element expression a payload reads when it reads ``name``, a
        global of a tuple declaration ``[.., name, ..] = f(args)`` whose call
        is PURE: ``f`` is a user function whose body is one tuple literal of
        pure expressions over its parameters (``_security_pure_expr``), called
        positionally with arguments that have no state either (no ta.*, var,
        varip, request or method in them or in the globals they read,
        ``_security_call_has_state``). TradingView evaluates such a
        declaration on the requested bar; its value is the element's, and
        reading one element evaluates only that element, so a second read of
        the declaration cannot advance anything. None for every other call,
        which keeps its refusal: a function with state would advance twice,
        and an element with history has no series on the requested clock."""
        binding = self._direct_program_tuple_bindings.get(name)
        if (binding is None or not isinstance(call, FuncCall)
                or not isinstance(call.callee, Identifier) or call.kwargs
                or call.callee.name not in self._func_names):
            return None
        info = self._func_info_map.get(call.callee.name)
        if info is None or info.node is None:
            return None
        body = info.node.body
        if (len(body) != 1 or not isinstance(body[0], ExprStmt)
                or not isinstance(body[0].expr, TupleLiteral)
                or len(call.args) != len(info.node.params)):
            return None
        _declaration, index = binding
        elements = body[0].expr.elements
        params = set(info.node.params)
        if index >= len(elements) or not all(
                self._security_pure_expr(element, params) for element in elements):
            return None
        if self._security_call_has_state(call):
            return None
        return elements[index]

    def _security_shared_call_key(self, node, helper_binding_stack) -> tuple | None:
        """What a pure call (``_security_pure_call``) evaluates on the
        requested bar: its function and the canonical value of each argument
        (``_security_canonical_value``); two calls with one key inline one
        text. None for any other call, or an argument that reads anything
        else."""
        if not isinstance(node, FuncCall) or not self._security_pure_call(node):
            return None
        values = []
        for arg in node.args:
            value = self._security_canonical_value(arg, helper_binding_stack or ())
            if value is None:
                return None
            values.append(value)
        return (id(self._func_info_map[node.callee.name].node), tuple(values))

    def _security_canonical_value(self, node, helper_binding_stack) -> tuple | None:
        """A pure call's argument as the builder reads it, as a hashable tree:
        literals, the requested bar's fields, operators and pure calls, each
        name read through the helper bindings the way the builder reads it
        and each operator with its inferred type. None for anything else: a
        TA call, history, a global, an evaluator local."""
        if isinstance(node, NumberLiteral):
            return ("number", type(node.value).__name__, repr(node.value))
        if isinstance(node, BoolLiteral):
            return ("bool", bool(node.value))
        if isinstance(node, NaLiteral):
            return ("na",)
        if isinstance(node, Identifier):
            if node.name in self._security_raw_cpp:
                return None
            if not self._security_identifier_is_global_binding(node):
                binding = self._security_lookup_helper_binding_context(
                    node.name, helper_binding_stack
                )
                if binding is not None:
                    bound, bound_stack = binding
                    if isinstance(bound, str):
                        return None
                    self._count_security_copy(bound, node.loc)
                    value = self._security_canonical_value(bound, bound_stack)
                    return None if value is None else ("argument", self._infer_type(node), value)
            if ValueBindings.namespace_name(node) in SECURITY_BAR_FIELDS:
                return ("bar", node.name)
            return None
        if isinstance(node, BinOp):
            left = self._security_canonical_value(node.left, helper_binding_stack)
            right = self._security_canonical_value(node.right, helper_binding_stack)
            if left is None or right is None:
                return None
            return ("binary", node.op, self._infer_type(node), left, right)
        if isinstance(node, UnaryOp):
            operand = self._security_canonical_value(node.operand, helper_binding_stack)
            if operand is None:
                return None
            return ("unary", node.op, self._infer_type(node), operand)
        if isinstance(node, Ternary):
            parts = [
                self._security_canonical_value(part, helper_binding_stack)
                for part in (node.condition, node.true_val, node.false_val)
            ]
            if any(part is None for part in parts):
                return None
            return ("ternary", self._infer_type(node), *parts)
        key = self._security_shared_call_key(node, helper_binding_stack)
        return None if key is None else ("call", self._infer_type(node), key)

    def _security_user_call_site(self, node) -> bool:
        """Whether ``node`` calls a user function or typed user method,
        whether or not a payload can inline it."""
        if not isinstance(node, FuncCall):
            return False
        callee = node.callee
        if isinstance(callee, Identifier):
            return callee.name in self._func_names
        if (isinstance(callee, MemberAccess)
                and callee.member in self._security_method_member_names()):
            _spec, info = self._typed_user_method_info(callee.object, callee.member)
            return info is not None
        return False

    def _security_chart_call_reason(self, node) -> str | None:
        """Why the evaluator being emitted leaves this user call on the chart.
        None if it does not, or for a function in an evaluator that leaves
        all of them there: the payload's own warning says why."""
        if id(node) in self._security_refused_calls:
            return self._security_refused_calls[id(node)][1]
        method = isinstance(node.callee, MemberAccess)
        if method:
            _spec, info = self._typed_user_method_info(node.callee.object, node.callee.member)
        else:
            info = self._func_info_map.get(node.callee.name)
        if info is None or info.node is None:
            return "its body is not known"
        if not method:
            return None
        reason = self._security_method_refusal(info, node)
        if reason is None and self._security_chart_reason is not None:
            reason = self._security_chart_reason[1]
        return reason

    def _security_chart_call(self, node, args: tuple) -> str:
        """A user call the evaluator refused, on the chart's bar as every
        earlier build called it, with a warning. It takes nothing with it: what
        stands around it stays on the requested bar. Its arguments are the
        visitor's, except a name a helper binds, which only the evaluator
        can spell."""
        self._security_warn_chart_call(node)
        self._security_call_on_chart = True
        chart = self._security_subtree_ids(node)
        for call in self._security_user_call_sites(node):
            if call is not node:
                self._security_warn_chart_call(call, "it stands in a call that stays on the chart")
        for part, _depth in iter_ast_nodes(node):
            name = part.object if isinstance(part, Subscript) else part
            if (isinstance(name, Identifier)
                    and not self._security_identifier_is_global_binding(name)
                    and self._security_lookup_helper_binding_context(name.name, args[5]) is not None):
                chart.discard(id(part))
        return self._security_render_fallback(node, args, chart)

    def _security_called_copy(self, node) -> str | None:
        """The copy of a body that ``node`` calls where a request leaves the
        call on the chart: the one that the request's own calls lead to, so
        the state of the chart's calls stays theirs. None outside a request."""
        frame = self._security_fallback_frame
        if frame is None:
            return None
        copy = None
        for part in frame["args"][5] or ():
            call = getattr(part, "call", None)
            if call is not None:
                copy = self._called_copies.get((copy, id(call)))
                if copy is None:
                    return None
        return self._called_copies.get((copy, id(node)))

    def _security_copy(self, bindings) -> str | None:
        """The copy of a function that the calls of ``bindings`` lead to: a
        request writes the lines of this one. None outside of a function."""
        copy = None
        for part in bindings or ():
            call = getattr(part, "call", None)
            if call is not None:
                # A variable of the script makes its calls outside of a function.
                copy = (self._called_copies.get((copy, id(call)))
                        or self._called_copies.get((None, id(call))))
        return copy

    def _security_callsite_idx(self, fi, node, first: int) -> int:
        """``first``, the copy of ``fi`` that ``node`` runs in the first copy
        of the function it stands in, or the one that it runs where a request
        writes these lines, if that has another kind of value. A float has
        room for a whole number."""
        dispatch = self._instance_dispatch.get(
            (self._security_copy(self._security_names), id(node)))
        if dispatch is None:
            return first
        own = self._func_variant_callsite[fi.name, dispatch]
        planned, given = (
            (*self.ctx.func_callsite_param_types.get((fi.name, site), ()),
             self._callsite_callable_return_pine_type(fi, site))
            for site in (first, own))
        fits = all(kinds[0] == kinds[1] or kinds == (PineType.FLOAT, PineType.INT)
                   for kinds in zip(planned, given))
        return first if fits else own

    def _security_own_flag_histories(self, text: str) -> str:
        """``text``, or the refusal of a session flag's history that it would
        step on the chart: a variable's definition has one call, which runs for
        the chart too, and the flag would go in twice on a bar."""
        shared = self._chart_copies.intersection(re.findall(r"\w+", text))
        if not self._session_call_flags or not shared:
            return text
        stepped = _led_to([
            *((None, copy) for copy in shared),
            *((caller, copy) for caller, _call, copy, _sure in self._live_call_edges
              if caller is not None)])
        for kind, owner, *_source, copy in self._inline_history_member_by_key:
            if kind == "session_call" and copy is not None and copy in stepped:
                read = emitted_session_reads(
                    self._func_info_map[owner].node, self._requested_context_inline_node_ids)[0]
                return self._refused_call_history(
                    read, read, owner,
                    "which a request.security expression evaluates on the requested clock")
        return text

    def _security_warn_chart_call(self, node, reason: str | None = None) -> None:
        """Warn once per call site that a payload's user call runs on the
        chart's bar, with the ``reason``: what stands around it, or what the
        evaluator refused in it."""
        if not self._security_user_call_site(node):
            return
        arm_vars = self._security_arm_vars.get(self._security_arg_history_sec)
        if arm_vars and isinstance(node.callee, Identifier):
            for info in self._security_called_functions(node):
                if id(info.node) in arm_vars:
                    # Nothing would put its state back on the chart's bar.
                    self._security_refuse_conditional_var(arm_vars[id(info.node)])
        # A retry discards the first attempt's diagnostics. Report the call
        # that the final evaluator actually leaves on the chart.
        if reason is None:
            reason = self._security_chart_call_reason(node)
        if reason is None:
            return
        if (getattr(self, "_security_loop", None) is not None
                and self._security_loop_keeps_state and isinstance(node.callee, Identifier)):
            # The chart's function would step the chart's state on each pass.
            self._security_refuse_in_loop(node, "a user function call")
        warned = getattr(self, "_security_warned_calls", None)
        if warned is None:
            warned = self._security_warned_calls = set()
        if id(node) in warned:
            return
        warned.add(id(node))
        if isinstance(node.callee, Identifier):
            what = f"function '{node.callee.name}'"
        else:
            what = f"method '{node.callee.member}'"
        self._codegen_warning(
            node,
            f"request.security payload calls {what} on the chart's bar: "
            f"the evaluator cannot inline it ({reason}); "
            "TradingView evaluates it on the requested bar.",
        )

    def _security_bind_helper_args(
        self,
        node: FuncCall,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None = None,
    ) -> tuple[FuncInfo, tuple[dict[str, ASTNode], ...]]:
        if isinstance(node.callee, MemberAccess):
            method_key = self._security_user_call_key(node)
            if method_key is not None:
                fi = self._func_info_map[method_key]
                binding = self._bind_typed_method_args(fi, node)
                params = list(fi.node.params)
                bound_args = [node.callee.object, *binding.args_by_param]
                if len(bound_args) != len(params) or any(
                    arg is None for arg in bound_args
                ):
                    self._codegen_error(
                        node,
                        "request.security helper calls must bind every parameter explicitly",
                    )
                base_stack = helper_binding_stack or ()
                # A default is authored in the method's declaration, at global
                # scope: bind it there, not in the caller's scope.
                defaults = list(getattr(fi, "param_defaults", ()) or ())
                written: dict[str, ASTNode] = {}
                declared: dict[str, ASTNode] = {}
                for index, (param, arg) in enumerate(zip(params, bound_args)):
                    default = defaults[index] if index < len(defaults) else None
                    target = declared if index and arg is default else written
                    target[param] = arg
                frames = (_SecurityHelperArgumentFrame(written, base_stack, fi, call=node),)
                if declared:
                    frames += (_SecurityHelperArgumentFrame(declared, (), fi),)
                float_parameters = frozenset(
                    param for index, param in enumerate(params)
                    if self._func_param_int_cpp_type(
                        fi, index, self._callable_target_callsite_idx(fi, node)) == "double")
                for frame in frames:
                    frame.float_parameters = float_parameters
                return fi, base_stack + frames
        if not isinstance(node.callee, Identifier):
            self._codegen_error(
                node,
                "request.security helper calls must target named user-defined functions",
            )

        func_name = node.callee.name
        fi = self._func_info_map.get(func_name)
        if fi is None or fi.node is None:
            self._codegen_error(
                node,
                f"request.security helper function '{func_name}' is not defined",
            )

        params = list(fi.node.params)
        unknown_kwargs = set(node.kwargs) - set(params)
        if unknown_kwargs:
            unknown_list = ", ".join(sorted(unknown_kwargs))
            self._codegen_error(
                node,
                f"request.security helper call has unknown parameter(s): {unknown_list}",
            )

        defaulted = self._user_call_args_with_defaults(func_name, node)
        bound_args = list(node.args) if defaulted is None else defaulted
        for idx, param_name in enumerate(params):
            if param_name in node.kwargs:
                while len(bound_args) <= idx:
                    bound_args.append(None)
                if bound_args[idx] is None:
                    bound_args[idx] = node.kwargs[param_name]

        if len(bound_args) != len(params) or any(arg is None for arg in bound_args):
            self._codegen_error(
                node,
                "request.security helper calls must bind every parameter explicitly",
            )

        base_stack = helper_binding_stack or ()
        written_args = {id(arg) for arg in (*node.args, *node.kwargs.values())}
        frames = (_SecurityHelperArgumentFrame(
            {
                param_name: bound_args[idx]
                for idx, param_name in enumerate(params)
                if id(bound_args[idx]) in written_args
            },
            base_stack,
            fi,
            call=node,
        ),)
        if defaulted is not None:
            # A default is bound in the declaration's scope, as a method's is.
            frames += (_SecurityHelperArgumentFrame(
                {
                    param_name: arg
                    for param_name, arg in zip(params, bound_args)
                    if id(arg) not in written_args
                },
                (),
                fi,
            ),)
        float_parameters = frozenset(
            param for index, param in enumerate(params)
            if self._func_param_int_cpp_type(
                fi, index, self._callable_target_callsite_idx(fi, node)) == "double")
        for frame in frames:
            frame.float_parameters = float_parameters
        return fi, base_stack + frames

    def _security_collection_call(self, node) -> tuple | None:
        """A builtin array, matrix or map call in either syntax: its method,
        its collection (a constructor's first argument) and its other
        operands. None for any other node."""
        if not isinstance(node, FuncCall) or not isinstance(node.callee, MemberAccess):
            return None
        method, receiver = node.callee.member, node.callee.object
        if isinstance(receiver, FuncCall):
            # ``xs.slice(0, 2).sum()``: the kind of what that call returns. A
            # slice is an array also where the type of ``xs`` is not at hand.
            spec = self._type_spec_from_expr(receiver)
            inner = self._security_collection_call(receiver) if spec is None else None
            if inner is not None and inner[0] == "slice":
                namespace = None if method in self._security_method_member_names() else "array"
            else:
                namespace = (spec.kind if spec is not None
                             and not self._security_user_call_site(node) else None)
        else:
            namespace = ValueBindings.call_namespace(
                node, self.ctx.identifier_decl_bindings.get(id(receiver)))
        if namespace not in ("array", "matrix", "map"):
            return None
        operands = [*node.args, *node.kwargs.values()]
        if ValueBindings.namespace_name(receiver) == namespace:
            receiver = _matrix_functional_receiver(method, node)
            operands = [operand for operand in operands if operand is not receiver]
        return method, receiver, operands

    def _security_own_writes(self, func) -> dict[int, VarDecl]:
        """The statements of ``func`` that write into a collection it made
        itself, each with that collection's declaration.

        Nothing outside the call sees such a write, so it runs on the
        requested bar as the function's other statements do. The collection
        has one plain declaration, whose value a builtin call makes, and its
        name stands in builtin calls only. Each of them reads it or writes
        into it: as a statement of its own or, to take an element out, as the
        whole value of a declaration or ``:=`` (``last = xs.pop()``)."""
        found = self._security_own_write_stmts.get(id(func))
        if found is not None:
            return found
        statements, blocks = [], [func.body[:-1]]
        while blocks:
            for stmt in blocks.pop() or ():
                statements.append(stmt)
                if isinstance(stmt, IfStmt):
                    blocks.extend((stmt.body, stmt.else_body))
                elif isinstance(stmt, (ForStmt, WhileStmt)):
                    blocks.append(stmt.body)
        # A slice shares its array, and ``concat`` gives its first one back.
        made = {
            stmt.name: stmt for stmt in statements
            if isinstance(stmt, VarDecl) and not stmt.is_var and not stmt.is_varip
            and self._callable_collection_bindings.get(id(stmt)) is not None
            and (call := self._security_collection_call(stmt.value)) is not None
            and call[0] not in ("slice", "concat")
        }
        # A nullable declaration has request-local storage even when the
        # constructor is a later assignment, or the only value so far is na.
        ids = {(id(stmt), stmt.name): stmt for stmt in statements
               if isinstance(stmt, VarDecl) and (id(stmt), stmt.name) in self._array_ids.bindings}
        id_writes = {}
        writes = {id(stmt.expr): stmt for stmt in statements if isinstance(stmt, ExprStmt)}
        takes = {
            id(stmt.value) for stmt in (*statements, *func.body[-1:])
            if isinstance(stmt, VarDecl) or (isinstance(stmt, Assignment) and stmt.op == ":=")
        }
        declared: Counter = Counter()
        names, allowed, written = [], set(), {}
        for node, _depth in iter_ast_nodes(func):
            declared.update(_declared_names(node))
            if isinstance(node, Identifier):
                names.append(node)
            call = self._security_collection_call(node)
            if call is None or call[0] == "slice":
                continue
            method, receiver, operands = call
            if method not in COLLECTION_MUTATING_METHODS:
                operands = [receiver, *operands]
            elif isinstance(receiver, Identifier):
                if id(node) in writes:
                    written[id(writes[id(node)])] = receiver.name
                    declaration = self._history_declaration(receiver)
                    if declaration in ids:
                        id_writes[id(writes[id(node)])] = ids[declaration]
                    allowed.add(id(receiver))
                elif id(node) in takes and method in _SECURITY_TAKING_METHODS:
                    allowed.add(id(receiver))
            for operand in operands:
                while ((inner := self._security_collection_call(operand)) is not None
                       and inner[0] == "slice"):
                    operand = inner[1]
                allowed.add(id(operand))
        shared = {
            read.name for read in names
            if id(read) not in allowed or self.ctx.identifier_decl_bindings.get(id(read))
            != (id(made.get(read.name)), read.name)
        }
        found = self._security_own_write_stmts[id(func)] = {
            write: made[name] for write, name in written.items()
            if name in made and name not in shared and declared[name] == 1
        }
        found.update(id_writes)
        return found

    def _security_lowers_writes(self, sec_id) -> bool:
        """Whether the evaluator being emitted runs a function that writes
        into a collection of its own, and so runs these writes."""
        return self._security_requested_calls and sec_id in self._security_writing_requests

    def _security_stored_result(self, call) -> bool | None:
        """Whether the result that an evaluator on the requested bars wrote
        for ``call`` is a double, None where it has noted nothing
        (``_security_double_results``)."""
        if not self._security_requested_calls:
            return None
        return self._security_double_results.get(id(call))

    def _security_stored_operands(self, call: FuncCall, spec: TypeSpec) -> list[tuple]:
        """The operands a write leaves in a collection of type ``spec``, each
        with the type of its slot."""
        method, receiver, _operands = self._security_collection_call(call)
        if spec.kind == "array":
            names = sigs.ARRAY_METHOD_PARAMETERS[method][1:]
        else:
            tables = MATRIX_METHOD_KWARGS if spec.kind == "matrix" else MAP_METHOD_KWARGS
            names = tables.get(method, ())
        bound = dict(zip(names, (arg for arg in call.args if arg is not receiver)))
        bound.update(call.kwargs)
        slots = {"key": spec.key, "value": self._held_type_spec(spec)}
        return [(bound[name], slot) for name, slot in slots.items() if name in bound]

    def _security_refuse_helper_stmt(self, node) -> None:
        self._codegen_error(
            node,
            "A request runs a function with a statement that PineForge cannot run on the "
            "requested bars from here",
            hint="If the statement changes an array, a map or a matrix of the script, make it "
                 "inside the function, or let the function give its content back as its value. "
                 "Or write the request on a line of its own, with the call of the function as "
                 "its expression.",
        )

    def _security_refuse_field_write(self, stmt) -> None:
        self._codegen_error(
            stmt,
            "A request runs a function that writes to a field, and PineForge cannot do that on "
            "the requested bars from here",
            hint="If the object belongs to the script, make it inside the function, or let the "
                 "function give the new value back as its value. Or write the request on a line "
                 "of its own, with the call of the function as its expression.",
        )

    def _security_helper_call_plan(
        self,
        node: FuncCall,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None = None,
    ) -> dict:
        fi, bound_stack = self._security_bind_helper_args(node, helper_binding_stack)
        assert fi.node is not None
        body = fi.node.body
        params = list(fi.node.params)
        self._security_require_value(node)

        # A helper whose one statement is a selection (``if``, or a ``switch``
        # with its arms one expression each) is that selection's value.
        if len(body) == 1 and isinstance(body[0], (ExprStmt, IfStmt, SwitchStmt)):
            return {
                "mode": "expr",
                "func_info": fi,
                "binding_stack": bound_stack,
                "expr": body[0].expr if isinstance(body[0], ExprStmt) else body[0],
                "body": [],
            }

        if not body:
            self._codegen_error(
                node,
                "request.security multi-statement helpers must end with a final expression result",
            )

        stmt_body = list(body[:-1])
        final_stmt = body[-1]
        if isinstance(final_stmt, ExprStmt):
            final_expr = final_stmt.expr
        elif isinstance(final_stmt, (IfStmt, SwitchStmt)):
            final_expr = final_stmt
        elif isinstance(final_stmt, Assignment):
            target_name = self._get_target_name(final_stmt.target)
            if target_name is None:
                self._codegen_error(
                    node,
                    "request.security multi-statement helpers must end with a final expression result",
                )
            stmt_body.append(final_stmt)
            final_expr = Identifier(name=target_name)
        elif isinstance(final_stmt, VarDecl):
            stmt_body.append(final_stmt)
            final_expr = Identifier(name=final_stmt.name)
        elif isinstance(final_stmt, TupleAssign) and "_" not in final_stmt.names:
            stmt_body.append(final_stmt)
            final_expr = TupleLiteral(
                elements=[Identifier(name=name) for name in final_stmt.names])
        else:
            self._codegen_error(
                node,
                "request.security multi-statement helpers must end with a final expression result",
            )

        # ``for`` / ``while`` loops lower in the requested context
        # (``_emit_security_linear_helper_call_scoped``); a ``for ... in``
        # loop and a bare ``switch`` statement stay refused.
        unsupported_control_flow = (
            ForInStmt,
            SwitchStmt,
            BreakStmt,
            ContinueStmt,
        )
        own_writes = self._security_own_writes(fi.node)
        if own_writes:
            alone = self._security_writing_requests.setdefault(
                self._security_arg_history_sec, set())
            if (any(id(stmt) in own_writes for stmt in stmt_body)
                    and not any(getattr(frame, "method", False) for frame in bound_stack)):
                alone.add(id(fi.node))
        for stmt in stmt_body:
            if isinstance(stmt, unsupported_control_flow):
                self._codegen_error(
                    node,
                    "request.security does not support multi-statement helpers with control flow",
                    hint=(
                        "Write the function without for ... in, break, continue and a switch on a "
                        "line of its own."),
                )
            if isinstance(stmt, (ForStmt, WhileStmt)) or id(stmt) in own_writes:
                continue
            if not isinstance(stmt, _SECURITY_HELPER_STMTS) or (
                    isinstance(stmt, ExprStmt)
                    and not isinstance(stmt.expr, _SECURITY_BLOCK_VALUES)):
                self._security_refuse_helper_stmt(node)
            if isinstance(stmt, VarDecl) and stmt.is_varip:
                self._security_check_helper_varip(stmt, node)
            if isinstance(stmt, Assignment):
                target_name = self._get_target_name(stmt.target)
                if target_name is None:
                    self._security_refuse_field_write(stmt)

        local_series_names = sorted(set(self.ctx.func_series_vars.get(fi.name, set())) - set(params))
        return {
            "mode": "linear",
            "call_node": node,
            "func_info": fi,
            "binding_stack": bound_stack,
            "expr": final_expr,
            "body": stmt_body,
            "local_series_names": local_series_names,
        }

    def _security_check_helper_varip(
        self, stmt: VarDecl, node: ASTNode, *, sec_id: int | None = None,
    ) -> None:
        """Admit helper-owned varip on the historical requested-bar protocol."""
        allowed = (self._security_series_tf_local_decls if sec_id is None
                   else self._security_calls[sec_id].get("historical_local_decls", ()))
        if id(stmt) not in allowed:
            self._codegen_error(
                node,
                "request.security does not support helper-local varip state",
                hint="Use var for requested-context bar state; varip tick state is unavailable in batch backtests.",
            )

    def _security_tuple_value_fields(
        self,
        value,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
        depth: int = 0,
    ) -> list[str] | None:
        """Field names of the TA tuple result a helper's ``[a, b] = rhs``
        destructures (``rhs`` a TA tuple call, directly or as the final
        expression of a helper it calls); None for a ``std::tuple``."""
        site = self._get_ta_site(value)
        if site is not None:
            return TA_TUPLE_FIELDS.get(self._ta_name_from_site(site))
        if depth < 32 and self._security_user_call_key(value) is not None:
            plan = self._security_helper_call_plan(value, helper_binding_stack)
            return self._security_tuple_value_fields(
                plan["expr"], plan["binding_stack"], depth + 1
            )
        return None

    def _security_tuple_element_is_string(
        self,
        value,
        index: int,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
        depth: int = 0,
    ) -> bool:
        """Whether element ``index`` of the tuple a helper destructures is a
        string: the final tuple of the helper it calls (through a helper whose
        final expression calls another), each element read through the
        callee's parameters and top-level locals. Of a request it is the kind
        that the analyzer noted."""
        if depth > 32 or self._get_ta_site(value) is not None:
            return False
        request = self._runtime_security_call_for_request(value)
        if request is not None:
            return self._request_part_kind(request, index) == PineType.STRING
        if self._security_user_call_key(value) is None:
            return False
        try:
            plan = self._security_helper_call_plan(value, helper_binding_stack)
        except CompileError:
            return False
        final = plan["expr"]
        if isinstance(final, FuncCall):
            return self._security_tuple_element_is_string(
                final, index, plan["binding_stack"], depth + 1
            )
        if isinstance(final, TupleLiteral) and index < len(final.elements):
            return self._security_value_is_string(
                final.elements[index], plan["binding_stack"], plan["body"], depth + 1
            )
        return False

    def _security_value_is_string(
        self,
        node,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
        body: list,
        depth: int = 0,
        asked: dict | None = None,
    ) -> bool:
        """Whether a helper's value is a string, read through its top-level
        locals (``body``), its parameters' arguments and the helpers it
        calls; anything else by the chart's inference. ``asked`` holds what
        the question has found on its way so far."""
        if node is None or depth > 64:
            return False
        nxt = depth + 1
        asked = {} if asked is None else asked

        def named(value, stack, lines) -> bool:
            # A value that is read twice, as in ``x + x``, is worked out once:
            # each way to it asked anew doubles with every step. A "no" found
            # with less room for the steps below doesn't count. The answer
            # keeps the objects, so that their ids name no others.
            key = id(value), id(stack), id(lines)
            known = asked.get(key)
            if known is None or (not known[0] and known[1] > nxt):
                asked[key] = False, nxt, value, stack, lines
                asked[key] = (self._security_value_is_string(value, stack, lines, nxt, asked),
                              nxt, value, stack, lines)
            return asked[key][0]

        if isinstance(node, StringLiteral):
            return True
        if isinstance(node, Identifier) and not self._security_identifier_is_global_binding(node):
            for stmt in reversed(body or []):
                if isinstance(stmt, VarDecl) and stmt.name == node.name:
                    if stmt.type_hint:
                        return stmt.type_hint == "string"
                    return named(stmt.value, helper_binding_stack, body)
            binding = self._security_lookup_helper_binding_context(
                node.name, helper_binding_stack
            )
            if binding is not None:
                bound, bound_stack = binding
                if isinstance(bound, str):
                    series_name = self._security_series_binding_target(bound)
                    if series_name is not None:
                        return self._security_series_types.get(series_name) == "std::string"
                    return self._security_local_cpp_types.get(bound) == "std::string"
                return named(bound, bound_stack, ())
        if isinstance(node, Ternary):
            return any(
                self._security_value_is_string(arm, helper_binding_stack, body, nxt, asked)
                for arm in (node.true_val, node.false_val)
            )
        if isinstance(node, BinOp) and node.op == "+":
            return any(
                self._security_value_is_string(side, helper_binding_stack, body, nxt, asked)
                for side in (node.left, node.right)
            )
        if self._security_user_call_key(node) is not None:
            if self._security_shared_call_key(node, helper_binding_stack) is not None:
                return False
            try:
                plan = self._security_helper_call_plan(node, helper_binding_stack)
            except CompileError:
                return False
            return self._security_value_is_string(
                plan["expr"], plan["binding_stack"], plan["body"], nxt, asked
            )
        return self._security_in(helper_binding_stack, self._infer_type, node) == "std::string"

    def _security_refuse_conditional_var(self, stmt: VarDecl | Subscript) -> None:
        """Refuse what only the requested bar keeps (``_security_arm_vars``):
        a ``var`` in an arm, or a parameter's past."""
        if isinstance(stmt, Subscript):
            self._security_refuse_parameter_past(stmt)
        self._codegen_error(
            stmt,
            "request.security helper-local var declarations inside "
            "conditional control flow are not supported",
            hint="Declare persistent requested-context state at the helper's top level.",
        )

    def _validate_security_persistent_var_control_flow(self, expr_node) -> None:
        """Reject a helper's ``var`` in the first value of another one, and
        note the functions that have one in an arm (``_security_arm_vars``).

        On the requested bar a ``var`` in an arm starts each evaluation from
        what the last bar left, whether the arm is taken or not
        (``_security_arm_var``). A call reached through ``if``/``?:`` or a
        short-circuit path has a clock of its own, which puts its state back
        (``_security_sparse_call_prelude``). A helper's loop puts its state
        back by itself (``_security_loop_state``).
        """
        # The functions around a statement, the innermost last.
        call_stack: dict[str, FuncInfo] = {}

        def in_method() -> bool:
            return any(getattr(info, "is_udt_method", False) for info in call_stack.values())

        def visit_expr(node, conditional) -> None:
            if node is None:
                return
            if isinstance(node, FuncCall):
                name = self._security_user_call_key(node)
                if name is not None:
                    if name in call_stack:
                        return
                    fi = self._func_info_map.get(name)
                    if (fi is not None and fi.node is not None
                            and not self._security_pure_body(fi.node)):
                        outermost_method = (isinstance(node.callee, MemberAccess)
                                            and not in_method())
                        inside = False if conditional is True else conditional
                        call_stack[name] = fi
                        try:
                            for stmt in fi.node.body:
                                visit_stmt(stmt, inside)
                        except CompileError as error:
                            if (getattr(error, "limit", False)
                                    or not (outermost_method and conditional)):
                                raise
                            self._security_refused_calls[id(node)] = self._security_refusal(error)
                        finally:
                            del call_stack[name]
                    for arg in node.args:
                        visit_expr(arg, conditional)
                    for value in node.kwargs.values():
                        if isinstance(value, ASTNode):
                            visit_expr(value, conditional)
                    return
            if isinstance(node, Ternary):
                visit_expr(node.condition, conditional)
                visit_expr(node.true_val, conditional or True)
                visit_expr(node.false_val, conditional or True)
                return
            if isinstance(node, BinOp) and short_circuits(node):
                visit_expr(node.left, conditional)
                visit_expr(node.right, conditional or True)
                return
            for value in getattr(node, "__dict__", {}).values():
                if isinstance(value, ASTNode):
                    visit_expr(value, conditional)
                elif isinstance(value, (list, tuple)):
                    for child in value:
                        if isinstance(child, ASTNode):
                            visit_expr(child, conditional)

        # ``conditional`` is False, True, or "once" in a ``var`` initializer.
        def visit_stmt(stmt, conditional) -> None:
            if isinstance(stmt, (ForStmt, WhileStmt)):
                return
            if isinstance(stmt, VarDecl):
                persistent = stmt.is_var or (
                    stmt.is_varip and id(stmt) in self._security_series_tf_local_decls)
                if persistent and conditional == "once":
                    self._security_refuse_conditional_var(stmt)
                if persistent and conditional and not in_method():
                    # A method isn't noted: the chart's call can stand for it.
                    *_, owner = call_stack.values()
                    self._security_arm_vars.setdefault(
                        self._security_arg_history_sec, {}).setdefault(id(owner.node), stmt)
                # A persistent initializer runs only when its requested-context
                # slot is first created.  Any nested persistent helper reached
                # from that initializer would therefore need its rollback and
                # mutation to remain inside the same once-only guard.  The
                # current linear emitter hoists nested helper statements ahead
                # of that guard, so treat the initializer as conditional,
                # whatever clock its calls have, and fail closed until it can
                # preserve that execution boundary.
                visit_expr(stmt.value, "once" if persistent else conditional)
                return
            if isinstance(stmt, IfStmt):
                visit_expr(stmt.condition, conditional)
                for child in stmt.body:
                    visit_stmt(child, conditional or True)
                for child in stmt.else_body:
                    visit_stmt(child, conditional or True)
                return
            if isinstance(stmt, ExprStmt):
                visit_expr(stmt.expr, conditional)
                return
            for value in getattr(stmt, "__dict__", {}).values():
                if isinstance(value, ASTNode):
                    visit_expr(value, conditional)
                elif isinstance(value, (list, tuple)):
                    for child in value:
                        if isinstance(child, ASTNode):
                            visit_expr(child, conditional)

        visit_expr(expr_node, False)

    def _security_next_inline_name(self, sec_id: int, func_name: str, base_name: str) -> str:
        self._security_inline_counter += 1
        # A typed method's key is ``Type.name``: not a C++ identifier part.
        return (
            f"_sec{sec_id}_{self._safe_name(func_name.replace('.', '_'))}_"
            f"{self._security_inline_counter}_{self._safe_name(base_name)}"
        )

    def _expr_depends_on_security_mutables(
        self,
        expr_node,
        security_mutable_names: set[str],
        resolving: set[str] | None = None,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None = None,
        asked: dict | None = None,
    ) -> bool:
        """``asked`` holds the values that the names on the way here have led
        to: one that is read again was no reason to say yes the first time."""
        if expr_node is None or not security_mutable_names:
            return False
        if resolving is None:
            resolving = set()

        if isinstance(expr_node, Identifier):
            binding = None
            if not self._security_identifier_is_global_binding(expr_node):
                binding = self._security_lookup_helper_binding_context(
                    expr_node.name, helper_binding_stack
                )
            if binding is not None:
                bound, bound_stack = binding
                asked = {} if asked is None else asked
                way = id(bound), id(bound_stack), frozenset(resolving)
                if way in asked:
                    return False
                asked[way] = bound, bound_stack  # keeps what the ids name
                return self._expr_depends_on_security_mutables(
                    bound,
                    security_mutable_names,
                    resolving,
                    bound_stack,
                    asked,
                )
            if expr_node.name in security_mutable_names:
                return True
            global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
            if expr_node.name in global_expr_map and expr_node.name not in resolving:
                resolving.add(expr_node.name)
                depends = self._expr_depends_on_security_mutables(
                    global_expr_map[expr_node.name],
                    security_mutable_names,
                    resolving,
                    helper_binding_stack,
                )
                resolving.remove(expr_node.name)
                return depends
            return False

        if isinstance(expr_node, FuncCall):
            func_name = self._security_user_call_key(expr_node)
            if func_name is not None:
                if self._security_shared_call_key(expr_node, helper_binding_stack) is not None:
                    return False
                call_key = f"func:{func_name}"
                if call_key in resolving:
                    # ``f(f(x))``: the inner call is another one, asked once.
                    reach = (id(expr_node),
                             self._security_argument_call_path(helper_binding_stack or ()))
                    if reach in resolving:
                        return False
                    resolving.add(reach)
                    return self._expr_depends_on_security_mutables(
                        expr_node, security_mutable_names, resolving - {call_key},
                        helper_binding_stack)
                resolving.add(call_key)
                plan = self._security_helper_call_plan(
                    expr_node,
                    helper_binding_stack,
                )
                if plan["mode"] == "expr":
                    depends = self._expr_depends_on_security_mutables(
                        plan["expr"],
                        security_mutable_names,
                        resolving,
                        plan["binding_stack"],
                    )
                else:
                    # Every line of the function counts, also one in a block,
                    # and so does what the call gives it.
                    frames = plan["binding_stack"][len(helper_binding_stack or ()):]
                    depends = not self._security_referenced_globals(
                        plan["func_info"].node.body).isdisjoint(security_mutable_names) or any(
                        self._expr_depends_on_security_mutables(
                            argument, security_mutable_names, resolving, frame.caller_stack)
                        for frame in frames for argument in frame.values())
                resolving.remove(call_key)
                return depends

        def walk(value) -> bool:
            if value is None:
                return False
            if isinstance(value, ASTNode):
                return self._expr_depends_on_security_mutables(
                    value,
                    security_mutable_names,
                    resolving,
                    helper_binding_stack,
                    asked,
                )
            if isinstance(value, (list, tuple)):
                return any(walk(item) for item in value)
            if isinstance(value, dict):
                return any(walk(item) for item in value.values())
            return False

        return any(walk(child) for child in vars(expr_node).values())

    def _security_ta_depends_on_mutables(
        self,
        site: TACallSite,
        security_mutable_names: set[str],
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None = None,
    ) -> bool:
        return any(
            self._expr_depends_on_security_mutables(
                arg,
                security_mutable_names,
                helper_binding_stack=helper_binding_stack,
            )
            for arg in site.compute_args
        )

    def _security_ta_ctor_arg_nodes(self, site: TACallSite) -> list:
        node = site.node
        if not isinstance(node, FuncCall):
            return []

        func_name = self._ta_name_from_site(site)
        # A keyword goes by the signature of the function the script calls:
        # the bands of ta.vwap have a name of their own here, but no signature.
        all_args = self._merge_ta_call_args(self._ta_site_function(site), node)
        effective_multi_ctor = TA_MULTI_CTOR.copy()
        if func_name in ("pivothigh", "pivotlow") and len(all_args) == 3:
            effective_multi_ctor[func_name] = [1, 2]

        ctor_indices: list[int] = []
        if func_name in TA_NO_CTOR:
            ctor_indices = []
        elif func_name in effective_multi_ctor:
            ctor_indices = list(effective_multi_ctor[func_name])
        elif func_name in TA_PERIOD_ARG:
            ctor_indices = [TA_PERIOD_ARG[func_name]]

        return [
            all_args[idx]
            for idx in ctor_indices
            if idx < len(all_args) and all_args[idx] is not None
        ]

    def _security_ta_ctor_literal(self, placed, final) -> str:
        """A requested copy needs a proven size even between two writes."""
        from .constant_values import constant_number

        decl, before, after = placed
        source = decl
        if before:
            source, controls = before[-1]
            if controls is not None or source.op != ":=":
                return ""
        # The numeric final-value cache need not contain a stored flag.
        if isinstance(source.value, BoolLiteral):
            return "true" if source.value.value else "false"
        if not before or not after:
            return self._ta_ctor_literal(placed, final)
        # Only the preceding store supplies this read, never an input default
        # or the right-hand side of a compound assignment.
        number = constant_number(self, self.ctx.ast, source.value)
        return str(number) if number is not None else ""

    def _security_ta_ctor_placements(self, at, binding, decl):
        """Place a callable's read at each top-level call that reaches it."""
        pending = [at]
        expanded = set()
        while pending:
            point = pending.pop()
            placed = self._writes_around(point, binding, declaration=decl)
            if placed is None:
                owner = self._enclosing_statement(point)
                if isinstance(owner, (FuncDef, MethodDef)):
                    # A wrapper can be reached by many paths. Its callers
                    # give the same set of read positions on every path.
                    body = id(owner.body)
                    if body not in expanded:
                        expanded.add(body)
                        pending.extend(self._callable_calls().get(body, ()))
                    continue
            yield placed

    def _security_ta_ctor_literals(self, item: dict, site: TACallSite,
                                   stack: tuple) -> dict[int, str]:
        """The constructor slots of a requested copy that are made of a name
        which the script writes again, before planning the copy: the literal
        that the slot holds where the request runs, or ``""`` for one that
        the copy's own call reads.

        A helper can bind the same slot differently in each request. Resolve
        the declaration from the bound read. Both request forms evaluate their
        payload at the request, but a global evaluates its own initializer.
        """
        if not site.ctor_args or not self._writes_by_decl:
            return {}
        at = item["expr_node"]
        if stack:
            # The outermost helper call can itself be in a global initializer.
            at = next((frame.call for frame in stack
                       if isinstance(frame, _SecurityHelperArgumentFrame)
                       and frame.call is not None), at)
        else:
            span = item.get("ta_range")
            if not span or self._ta_index_by_site_id[id(site)] not in range(*span):
                at = site.node
        literals = {}
        # Of these the evaluator repeats the declaration alone, so that its copy
        # holds the value of the request's line.
        above = item.get("lines_above") or {}
        kept = {name for name in item.get("mutable_globals") or () if above.get(name) == 1}
        nodes = site.ctor_nodes or getattr(site, "_bound_ctor_nodes", ())
        for pos, node in enumerate(nodes):
            argument = self._security_helper_bound_ast(node, stack) if stack else node
            later = []
            for read, binding, inside in self._ta_written_reads(argument):
                decl = self._ta_read_declaration(read)
                if not isinstance(decl, VarDecl) or decl.is_var or decl.is_varip:
                    continue
                # An input default is not a final literal. Keep its live reset.
                final = (None if read.name in self._input_backed_vars
                         else self._known_vars.get(read.name))
                values = set()
                later_write = False
                for placed in self._security_ta_ctor_placements(
                        read if inside else at, binding, decl):
                    if placed is None:
                        values.add(None)
                        break
                    later_write |= bool(placed[2])
                    values.add(self._security_ta_ctor_literal(placed, final))
                # All calls share this constructor. Only reads after every write
                # may fall back to the final runtime expression.
                literal = values.pop() if len(values) == 1 else None
                if literal and read is argument:
                    literals[pos] = literal
                    if later_write and not stack:
                        self._requested_ctor_reads[id(read)] = literal
                elif later_write or literal is None:
                    later.append(read)
            lost = next((read for read in later if read.name not in kept), None)
            if later and lost is None:
                literals[pos] = ""
            elif lost is not None and lost is argument:
                self._refuse_requested_length(site, pos, lost)
            elif lost is not None:
                key = (item["sec_id"], id(site), self._security_binding_stack_signature(stack))
                self._security_later_lengths.setdefault(key, {})[pos] = lost
        return literals

    def _refuse_requested_length(self, site: TACallSite, pos: int, read: Identifier) -> None:
        """Refuse an argument of a requested copy: the evaluator keeps no
        value that ``read`` has where the request runs."""
        kind = "flag" if self._ta_ctor_arg_is_bool(site, pos) else "length"
        self._codegen_error(
            read,
            f"Unsupported requested-context TA constructor {kind} '{read.name}' "
            f"for {site.class_name}: another line writes '{read.name}', and "
            "its value where the request runs is not known.",
        )

    def _security_ta_ctor_args_for_variant(
        self,
        sec_id: int,
        site: TACallSite,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
        *,
        per_call: bool = False,
    ) -> tuple[list[str], list[bool] | None]:
        """Resolve TA constructor args in one helper-call lexical context.

        ``TACallSite.ctor_args`` is a source-string snapshot which ordinary
        callable specialization mutates from the first call site.  A single
        TA AST can also be reached several times while lowering one
        ``request.security`` tuple (for example ``ema(src, 2)`` through
        ``ema(src, 5)``).  Those requested-context variants share the AST but
        must not share that first snapshot.  Re-lower the constructor AST
        through the exact helper binding stack used to key the variant.

        A literal at the request takes precedence over the final-value text
        for both initialization and reset. The optional boolean list records
        whether each argument is a bar-invariant scalar after resolving its
        exact helper bindings. Runtime-reset collection uses that provenance
        to reuse trusted lowered C++ without allowing a mixed input + series
        expression merely because it contains a generated ``get_input_*`` call.
        An argument with no text of its own that is fixed all the same comes
        from ``_security_fixed_ctor_args``.
        With ``per_call`` the call itself can take an argument that only the
        lines of its function know (``_security_ctor_arg_ahead``).
        """
        fallback = list(site.ctor_args)
        signature = self._security_binding_stack_signature(helper_binding_stack)
        requested = self._security_ta_literals.get((sec_id, id(site), signature), {})
        literals = {pos: literal for pos, literal in requested.items() if literal}
        for pos, literal in literals.items():
            fallback[pos] = literal
        if not helper_binding_stack:
            fixed = self._security_fixed_ctor_args(sec_id, site, ())
            if not fixed:
                return fallback, None
            return ([fixed.get(pos, arg) for pos, arg in enumerate(fallback)],
                    [pos in fixed for pos in range(len(fallback))])
        arg_nodes = self._security_ta_ctor_arg_nodes(site)
        if len(arg_nodes) != len(fallback):
            return fallback, None
        # A constructor argument is lowered as every earlier build did, except
        # in a typed method's inline, which needs the method's bindings. One
        # the evaluator cannot lower there keeps the TA object at a placeholder
        # length and the method's call on the chart (``_security_refuse_method``).
        in_method = any(getattr(frame, "method", False) for frame in helper_binding_stack)
        saved_flag = self._security_requested_calls
        saved_index_inputs = self._security_index_inputs
        self._security_requested_calls = in_method
        # evaluate_security resets the TA object before on_bar has read the
        # inputs into their members: read each input through its getter.
        self._security_index_inputs = True
        try:
            written = {**self._security_fixed_ctor_args(sec_id, site, helper_binding_stack),
                       **literals}
            lowered = [
                written[pos] if pos in written else self._security_ctor_arg_ahead(
                    sec_id, arg, helper_binding_stack, per_call)
                for pos, arg in enumerate(arg_nodes)
            ]
            stability = [
                (pos in written and pos not in literals)
                or self._security_ta_ctor_arg_is_stable(arg, helper_binding_stack)
                for pos, arg in enumerate(arg_nodes)
            ]
            if in_method and not self._ta_takes_a_changing_length(site):
                for pos, (arg, cpp, stable) in enumerate(zip(arg_nodes, lowered, stability)):
                    # What the runtime reset refuses (neither a per-run
                    # value nor a compile-time one) keeps the chart call,
                    # unless the requested call reads it itself.
                    if (pos not in requested and not stable
                            and self._runtime_ctor_arg_for_reset(cpp) is None
                            and not self._is_compile_time_value(
                                self._resolve_ta_ctor_arg(cpp))):
                        self._codegen_error(
                            arg,
                            f"request.security method TA constructor argument '{cpp}' "
                            "is not a stable per-run scalar",
                        )
        except Exception as exc:  # noqa: BLE001 -- the method stays on the chart
            if (getattr(exc, "limit", False)
                    or not self._security_refuse_method(sec_id, helper_binding_stack, exc)):
                raise
            return ["1"] * len(arg_nodes), None
        finally:
            self._security_requested_calls = saved_flag
            self._security_index_inputs = saved_index_inputs
        return lowered, stability

    def _security_ctor_arg_ahead(self, sec_id: int, node: ASTNode, helper_binding_stack,
                                 per_call: bool) -> str:
        """One such argument, written ahead of the lines of its function.

        Only these lines can say what an array of the function holds and what
        a function of several statements gives. Both are values of each
        requested bar, as a ``var`` is. The plan asks with ``per_call``: the
        call then takes the argument itself (``_ta_dynamic_ctor_arg``). A
        ``ta.*`` that has one value for the whole run refuses an array by its
        name (``_refuse_security_ta_ctor_arg``). A typed method that asks for
        such a value stays on the chart, as it does for a ``var``."""
        try:
            return self._build_security_expr(
                sec_id, node, None, {}, resolving=set(), security_mutable_names=set(),
                helper_binding_stack=helper_binding_stack, emitted_lines=None)
        except CompileError as error:
            in_method = self._security_requested_calls
            if getattr(error, "limit", False) or in_method or not (
                    per_call and getattr(error, "needs_lines", False)
                    or self._security_helper_state_reads(node, helper_binding_stack)):
                raise
            return self._security_series_binding("length")

    def _security_ta_ctor_arg_is_stable(
        self,
        node: ASTNode,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
    ) -> bool:
        """Classify one helper-bound requested-context TA constructor arg.

        ``_expr_is_stable`` already owns the compiler's conservative definition
        of a per-run scalar.  Resolve helper parameters first, preserving the
        authored AST shape, and then delegate to that shared classifier.  This
        prevents a later helper call such as ``ema(src, inputLen + int(close))``
        from bypassing the ordinary TA-length guard just because an earlier
        call through the same source TA site used a safe length.
        """
        resolved = self._security_helper_bound_ast(node, helper_binding_stack)
        return resolved is not None and self._expr_is_stable(resolved)

    def _security_fixed_ctor_nodes(
        self,
        sec_id: int,
        site: TACallSite,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
    ) -> dict[int, ASTNode]:
        """The constructor arguments of a requested copy that hold one value
        from before the first bar (``_ta_value_is_fixed``) and need the
        script's declarations beside them: a script function's result, a name
        without a value of its own there (``_security_writes_ahead``).

        A copy the request reaches directly has those its chart site has
        (``_ta_set_up_args``). For one reached through helper calls, the
        arguments of these calls stand in their parameters' places."""
        signature = self._security_binding_stack_signature(helper_binding_stack)
        literals = self._security_ta_literals.get((sec_id, id(site), signature), {})
        if not helper_binding_stack:
            nodes = getattr(site, "_bound_ctor_nodes", site.ctor_nodes)
            return {pos: nodes[pos] for pos in self._ta_set_up_args(site)
                    if pos not in literals}
        nodes = self._security_ta_ctor_arg_nodes(site)
        if len(nodes) != len(site.ctor_args):
            return {}
        fixed = {}
        for pos, node in enumerate(nodes):
            bound = (None if pos in literals
                     else self._security_helper_bound_ast(node, helper_binding_stack))
            if self._ta_value_is_fixed(bound) and (
                    self._security_user_call_sites(bound)
                    or not self._security_writes_ahead(bound)):
                fixed[pos] = bound
        return fixed

    def _security_writes_ahead(self, node: ASTNode) -> bool:
        """Whether the evaluator's own text of the constructor argument
        ``node`` holds before the chart's first bar. A name alone is written
        out by the reset that takes it. In an expression an input is read by
        its getter and a constant is its value; any other name can be the
        chart's member, which has no value yet."""
        def has_a_value(read: Identifier) -> bool | None:
            return (self._inline_scalar_value(read) is not None
                    or read.name in self._input_var_to_call
                    or (read.name in self._input_backed_vars
                        and read.name in self.ctx.global_expr_map)) or None

        if isinstance(node, Identifier):
            return self._expr_is_stable(node)
        return self._expr_is_stable(node, _spell_read=has_a_value)

    def _security_fixed_ctor_args(
        self,
        sec_id: int,
        site: TACallSite,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
    ) -> dict[int, str]:
        """The C++ of those arguments (``_security_fixed_ctor_nodes``), for
        the reset that builds the copy."""
        key = (sec_id, id(site), self._security_binding_stack_signature(helper_binding_stack))
        cache = self.__dict__.setdefault("_security_fixed_ctor_args_cache", {})
        if key not in cache:
            cache[key] = {
                pos: self._security_fixed_ctor_arg(
                    sec_id, node, self._ta_ctor_slot_type(site, pos))
                for pos, node in self._security_fixed_ctor_nodes(
                    sec_id, site, helper_binding_stack).items()
            }
        return cache[key]

    def _security_fixed_ctor_arg(self, sec_id: int, node: ASTNode, cpp_type: str) -> str:
        """One such argument, written the way the payload is: a script
        function of any number of lines in its call's place, ``timeframe.*``
        as the request's.

        No member is set when the reset runs. So each declaration the value
        is made of is worked out beside it, once, in the order of the run, as
        the chart's are when the run is set up (``_emit_run_setup``)."""
        own = {
            "_security_fixed_argument": True,
            "_security_requested_calls": True,
            "_security_requested_used": False,
            "_security_refused_calls": {},
            # The reset sees no local of an evaluator.
            "_security_shared_calls": {},
            "_security_shared_definitions": [],
            "_security_arg_global_values": {},
            "_security_sample_lines": None,
            "_security_call_clock": None,
        }
        dependencies, _ = self._ta_fixed_value_parts(node)
        used = set(self._safe_name_occupied)

        def work_out(lines: list[str]) -> str:
            def build(value):
                return self._build_security_expr(
                    sec_id, value, None, {}, resolving=set(), security_mutable_names=set(),
                    helper_binding_stack=(), emitted_lines=lines)

            values = self._security_arg_global_values
            for index, stmt in enumerate(self._in_run_order(
                    [stmt for stmt in self.ctx.ast.body if id(stmt) in dependencies])):
                name = getattr(stmt, "name", None)
                given = self._final_values.get((id(stmt), name), stmt.value)
                value = build(given)
                if name is not None and self._security_float_global(name):
                    value = self._security_float_slot(value, given)
                local = self._allocate_generated_cpp_name(f"_pf_fixed_{index}", used)
                lines.append(f"        const auto {local} = {value};")
                if isinstance(stmt, TupleAssign):
                    values.update((name, f"std::get<{slot}>({local})")
                                  for slot, name in enumerate(stmt.names) if name != "_")
                else:
                    values[stmt.name] = local
            value = build(node)
            lines[:0] = self._security_shared_definitions
            if cpp_type == "double":
                return self._security_float_cpp(value, node)
            return checked_int_length(value) if cpp_type == "int" else value

        saved = {name: getattr(self, name, None) for name in own}
        self.__dict__.update(own)
        try:
            return self._security_at_its_place(work_out)
        finally:
            self.__dict__.update(saved)

    @staticmethod
    def _security_rebinding_reads_itself(name: str, stmt: Assignment,
                                         frame: dict | None = None) -> bool:
        """Whether ``stmt`` rebinds the helper local ``name`` from its own
        value: a compound assignment (``c += 1``), a value reading it
        (``c := c + 1``), or reading a local ``frame`` binds to an expression
        that reads it (``b = a`` then ``a := b + 1``)."""
        if stmt.op != ":=":
            return True
        seen: set[str] = set()

        def reads(node) -> bool:
            if isinstance(node, Identifier):
                if node.name == name:
                    return True
                bound = (frame or {}).get(node.name)
                if isinstance(bound, ASTNode) and node.name not in seen:
                    seen.add(node.name)
                    return reads(bound)
                return False
            if isinstance(node, ASTNode):
                return any(reads(child) for key, child in vars(node).items()
                           if key != "annotations")
            if isinstance(node, (list, tuple)):
                return any(reads(child) for child in node)
            if isinstance(node, dict):
                return any(reads(child) for child in node.values())
            return False

        return reads(stmt.value)

    @staticmethod
    def _security_loop_parts(stmt) -> tuple[list, str | None]:
        """A helper loop's header expressions and its counter's name."""
        if isinstance(stmt, ForStmt):
            return [stmt.start, stmt.end, stmt.step], stmt.var or None
        return [stmt.condition], None

    def _security_loop_counter_binding(self, plan: dict, name: str) -> str:
        """What the prepasses bind a helper loop's counter to: a local whose
        value is the requested bar's run-time one, never a folded constant,
        so ``o[i]`` reads the requested history at a run-time offset."""
        return self._security_series_binding(f"{plan['func_info'].name}:{name}@loop")

    def _security_refuse_in_loop(self, node, what: str, via=None) -> None:
        # Through a name, the error points at the loop's read of it.
        self._codegen_error(
            via[1] if via else node,
            f"request.security helper loops cannot hold {what}"
            + (f" (through {via[0]})" if via else ""),
            hint="Compute it before the loop, on the requested bar.",
        )

    def _security_check_loop_body(self, loop, plan: dict,
                                  bound_locals: set[str] | None = None) -> None:
        """Refuse what a request.security helper loop cannot run on the
        requested bar. A pass of its body can run a TA call or a TA variable
        (``ta.accdist``), a ``var`` local, a local read with history and a
        function that keeps such state (``_security_loop_state``). A called
        function needs a cell for each parameter it reads with history.

        The rest is worked out once per requested bar, so it cannot sit in a
        loop: state in a loop's header, and state that reaches the loop
        through a name the lowering expands where it is read: a helper
        parameter reads its argument (``h(ta.sma(close, 3), n)``, and a TA
        variable such as ``ta.accdist`` too), a global its declaration, whose
        user calls are inlined there (``cs = sm(close)``) while its own TA
        sites are computed once, before the payload. A name in
        ``bound_locals`` is a C++ local computed before the loop; a name a
        loop statement declares is the loop's own in its block, after its
        declaration (its initializer reads the enclosing name). An evaluator
        that keeps its calls on the chart steps nothing in a loop, except the
        argument history of an expression helper."""
        local_series = set(plan.get("local_series_names", ()))
        global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
        expanded: set[int] = set()
        sec_id = self._security_arg_history_sec
        cells = self._security_sparse_cells(sec_id)
        in_body = self._security_requested_calls

        def runs_each_pass(node, info, call) -> bool:
            return (isinstance(node.callee, Identifier) and info.node is not None
                    and all((call, read.object.name) in cells
                            for read, _ in iter_ast_nodes(info.node)
                            if isinstance(read, Subscript) and isinstance(read.object, Identifier)
                            and read.object.name in info.node.params))

        def stepped() -> None:
            # The loop needs the requested bar: no chart read goes beside it.
            self._security_loop_keeps_state = self._security_requested_used = True

        def walk_expr(root, scopes, steps=False) -> None:
            # (node, the name it was reached through, the lexical stack its
            # names resolve in, the written calls around it, whether it is
            # part of a global's declaration, whether a pass can step it)
            lexical = plan["binding_stack"]
            stack: list = [(root, None, lexical, self._security_argument_call_path(lexical),
                            False, steps)]
            while stack:
                n, via, lexical, path, in_global, steps = stack.pop()
                if isinstance(n, (list, tuple)):
                    stack.extend((x, via, lexical, path, in_global, steps) for x in n)
                    continue
                if not isinstance(n, ASTNode) or isinstance(n, (FuncDef, MethodDef)):
                    continue
                site = self._get_ta_site(n) if isinstance(n, (FuncCall, MemberAccess)) else None
                if site is not None:
                    if in_global:
                        continue  # computed once, before the payload
                    if not steps:
                        self._security_refuse_in_loop(n, "a TA call", via)
                    stepped()
                if isinstance(n, VarDecl):
                    own_series = via is None and n.name in local_series
                    if n.is_varip or (n.is_var and not steps):
                        self._security_refuse_in_loop(n, "a var declaration", via)
                    if own_series and not steps:
                        self._security_refuse_in_loop(
                            n, f"the local '{n.name}', which is read with history")
                    if n.is_var or own_series:
                        stepped()
                if isinstance(n, Identifier) and not (
                        via is None and any(n.name in scope for scope in scopes)):
                    bound = self._security_lookup_helper_binding_context(n.name, lexical)
                    if bound is not None:
                        value, value_lexical = bound
                        # A sampled argument is a C++ local of the call.
                        if (id(value) not in expanded
                                and self._security_sampled_argument(n.name, lexical) is None):
                            expanded.add(id(value))
                            stack.append((value, via or (f"the parameter '{n.name}'", n),
                                          value_lexical,
                                          self._security_argument_call_path(value_lexical),
                                          in_global, False))
                    elif (n.name in global_expr_map
                            and n.name not in self._direct_program_tuple_bindings
                            and n.name not in self._security_chart_arrays()
                            and (via is None or self._security_identifier_is_global_binding(n))
                            and id(global_expr_map[n.name]) not in expanded):
                        # A name of the loop that no scope of it declares and
                        # no helper binds reads the outer declaration (a block
                        # local of the same name ends at its block). A top-level
                        # tuple binding is hoisted once in evaluator scope by
                        # ``_security_global_tuple_element``, never repeated per
                        # iteration, and an array nothing writes is made there
                        # (``_security_array_value``).
                        expanded.add(id(global_expr_map[n.name]))
                        stack.append((global_expr_map[n.name],
                                      via or (f"the global '{n.name}'", n), (), (), True, False))
                if isinstance(n, FuncCall):
                    callee = n.callee
                    namespace = (
                        callee.object.name
                        if isinstance(callee, MemberAccess) and isinstance(callee.object, Identifier)
                        else None
                    )
                    if namespace == "ta" and site is None and not in_global:
                        self._security_refuse_in_loop(n, "a TA call", via)
                    if namespace in ("request", "strategy"):
                        self._security_refuse_in_loop(n, f"a {namespace}.* call", via)
                    key = self._security_user_call_key(n)
                    if key is not None:
                        call = (*path, id(n))
                        info = self._func_info_map[key]
                        if not (via is None and info.node is not None
                                and self._security_body_is_expression(info.node)
                                and any((cell := cells.get((call, param))) is not None
                                        and cell.counted_loop for param in info.node.params)):
                            if not steps or not runs_each_pass(n, info, call):
                                self._security_refuse_in_loop(n, "a user function call", via)
                            # A function that keeps nothing from bar to bar
                            # stands for its text.
                            if (self._security_call_has_state(n)
                                    or any(isinstance(read, Subscript)
                                           for read, _ in iter_ast_nodes(info.node))):
                                stepped()
                        if self._budget is not None:
                            self._budget.check(n.loc, Phase.CODEGEN)
                        # The arguments are checked below in the caller's
                        # scope. Here only follow dependencies of the body.
                        if not self._security_pure_body(info.node):
                            stack.append((info.node.body, via or (f"the helper '{key}'", n),
                                          (), call, False, steps))
                stack.extend((v, via, lexical, path, in_global, steps)
                             for k, v in vars(n).items() if k not in ("loc", "annotations"))

        def walk_block(stmts, scopes) -> None:
            # A block's declarations are its own, from each declaration on.
            scope: set[str] = set()
            scopes = scopes + (scope,)
            for stmt in stmts or ():
                if isinstance(stmt, VarDecl):
                    walk_expr(stmt, scopes, in_body)
                    scope.add(stmt.name)
                elif isinstance(stmt, TupleAssign):
                    walk_expr(stmt, scopes, in_body)
                    scope.update(name for name in getattr(stmt, "names", ()) or ()
                                 if isinstance(name, str))
                elif isinstance(stmt, IfStmt):
                    walk_expr(stmt.condition, scopes, in_body)
                    walk_block(stmt.body, scopes)
                    walk_block(stmt.else_body, scopes)
                elif isinstance(stmt, (ForStmt, WhileStmt)):
                    header, counter = self._security_loop_parts(stmt)
                    counter_scope = scopes + ({counter} if counter else set(),)
                    for index, part in enumerate(header):
                        walk_expr(part, scopes if index == 0 else counter_scope)
                    walk_block(stmt.body, counter_scope)
                else:
                    walk_expr(stmt, scopes, in_body)

        outer = (set(bound_locals or ()),)
        header, counter = self._security_loop_parts(loop)
        counter_scope = outer + ({counter} if counter else set(),)
        for index, part in enumerate(header):
            walk_expr(part, outer if index == 0 else counter_scope)
        walk_block(loop.body, counter_scope)

    @staticmethod
    def _security_arm_reassigned_names(body) -> set[str]:
        """The enclosing locals an if arm's statements reassign (``:=`` and
        the compound assignments), in nested blocks too; a name the arm
        declares shadows the enclosing one from its declaration on, so its
        reassignments there are the arm's own."""
        names: set[str] = set()

        def block(stmts, declared: frozenset) -> None:
            local = set(declared)
            for stmt in stmts or ():
                expr(stmt, frozenset(local))
                if isinstance(stmt, VarDecl):
                    local.add(stmt.name)

        def expr(node, declared: frozenset) -> None:
            if isinstance(node, (FuncDef, MethodDef)):
                return
            if (isinstance(node, Assignment) and isinstance(node.target, Identifier)
                    and node.target.name not in declared):
                names.add(node.target.name)
            if isinstance(node, IfStmt):
                expr(node.condition, declared)
                block(node.body, declared)
                block(node.else_body, declared)
                return
            if isinstance(node, ASTNode):
                for key, child in vars(node).items():
                    if key == "annotations":
                        continue
                    if isinstance(child, list) and child and all(
                            isinstance(item, ASTNode) for item in child):
                        block(child, declared)
                    else:
                        expr(child, declared)
            elif isinstance(node, (list, tuple)):
                for child in node:
                    expr(child, declared)

        block(body, frozenset())
        return names

    def _security_helper_state_reads(
        self,
        node: ASTNode,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
        depth: int = 0,
    ) -> list[str]:
        """The helper locals ``node`` reads, through the bindings
        ``helper_binding_stack`` holds, that are values of each requested bar
        (a ``var``, a local read with history or rebound in an if arm, an
        array, a matrix or a map), in reading order."""
        names: list[str] = []

        def walk(current, stack, level) -> None:
            if level > 32:
                return
            if isinstance(current, Identifier):
                if self._security_identifier_is_global_binding(current):
                    return
                binding = self._security_lookup_helper_binding_context(current.name, stack)
                if binding is None:
                    return
                bound, bound_stack = binding
                held = (self._security_series_binding_target(bound) is not None
                        if isinstance(bound, str) else self._is_collection(bound))
                if held and current.name not in names:
                    names.append(current.name)
                if not held and not isinstance(bound, str):
                    walk(bound, bound_stack, level + 1)
                return
            if isinstance(current, ASTNode):
                for key, child in vars(current).items():
                    if key != "annotations":
                        walk(child, stack, level + 1)
            elif isinstance(current, (list, tuple)):
                for child in current:
                    walk(child, stack, level + 1)
            elif isinstance(current, dict):
                for child in current.values():
                    walk(child, stack, level + 1)

        walk(node, helper_binding_stack, depth)
        return names

    def _security_helper_bound_ast(
        self,
        node: ASTNode,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
    ):
        """``node`` with its helper parameters and locals replaced by the
        argument ASTs ``helper_binding_stack`` binds them to, each resolved in
        its own lexical stack; identifiers bound elsewhere (globals included)
        are kept as authored. None for a shape outside literals, identifiers,
        member reads, operators, ternaries and calls."""
        import dataclasses

        memo = BindingMemo()

        def resolve(
            current,
            stack: tuple[dict[str, ASTNode], ...] | None,
            depth: int = 0,
        ):
            if current is None or depth > 32:
                return None
            if isinstance(current, Identifier):
                binding = None
                if not self._security_identifier_is_global_binding(current):
                    binding = self._security_lookup_helper_binding_context(
                        current.name,
                        stack,
                    )
                if binding is None:
                    return current
                bound, bound_stack = binding
                if isinstance(bound, str):
                    return None
                binding_key = current.name, id(bound)
                key = binding_key, tuple(map(id, bound_stack or ())), depth
                return memo.read(key, lambda: resolve(bound, bound_stack, depth + 1),
                                 binding=binding_key)
            if isinstance(
                current,
                (NumberLiteral, StringLiteral, BoolLiteral, NaLiteral),
            ):
                return current
            if isinstance(current, MemberAccess):
                obj = resolve(current.object, stack, depth + 1)
                if obj is None:
                    return None
                return dataclasses.replace(current, object=obj)
            if isinstance(current, BinOp):
                left = resolve(current.left, stack, depth + 1)
                right = resolve(current.right, stack, depth + 1)
                if left is None or right is None:
                    return None
                return dataclasses.replace(current, left=left, right=right)
            if isinstance(current, UnaryOp):
                operand = resolve(current.operand, stack, depth + 1)
                if operand is None:
                    return None
                return dataclasses.replace(current, operand=operand)
            if isinstance(current, Ternary):
                condition = resolve(current.condition, stack, depth + 1)
                true_val = resolve(current.true_val, stack, depth + 1)
                false_val = resolve(current.false_val, stack, depth + 1)
                if condition is None or true_val is None or false_val is None:
                    return None
                return dataclasses.replace(
                    current,
                    condition=condition,
                    true_val=true_val,
                    false_val=false_val,
                )
            if isinstance(current, FuncCall):
                args = [resolve(arg, stack, depth + 1) for arg in current.args]
                kwargs = {
                    name: resolve(arg, stack, depth + 1)
                    for name, arg in current.kwargs.items()
                }
                if any(arg is None for arg in args) or any(
                    arg is None for arg in kwargs.values()
                ):
                    return None
                return dataclasses.replace(current, args=args, kwargs=kwargs)
            # History, collections, and every other unhandled shape are not
            # stable TA lengths.  Fail closed instead of inventing a buffer size.
            return None

        return resolve(node, helper_binding_stack)

    def _security_ta_ctor_depends_on_mutables(
        self,
        sec_id: int,
        site: TACallSite,
        security_mutable_names: set[str],
        variant: dict,
    ) -> bool:
        # A top-level ``var int L = 5`` is normally classified as mutable by
        # request.security because persistent state is rebound per requested
        # context.  The TA constructor does not read that mutable member when
        # ``L`` passed the declaration-exact stable-literal admission proof:
        # all main/requested-context buffers are sized directly from ``5``.
        # A slot already sized at the request also needs no mutable read, nor
        # does a fixed one, which is worked out before the first bar.
        # Exempt that slot only: another argument can read the same name.
        # Compute arguments and every other security mutability path retain
        # the full set, and helper bindings still resolve transitively before
        # checking the reduced set.
        ctor_mutable_names = security_mutable_names.difference(
            getattr(self, "_stable_var_ctor_literals", {})
        )
        sized = {*(pos for pos, literal in variant["ctor_literals"].items() if literal),
                 *self._security_fixed_ctor_nodes(sec_id, site, variant["binding_stack"])}
        return any(
            self._expr_depends_on_security_mutables(
                arg,
                ctor_mutable_names,
                helper_binding_stack=variant["binding_stack"],
            )
            for pos, arg in enumerate(self._security_ta_ctor_arg_nodes(site))
            if pos not in sized
        )

    def _count_security_copy(self, part, location, name: str | None = None) -> None:
        """A request evaluates ``part`` once more: the body of the function
        ``name``, or the value read at ``location``."""
        if self._budget is None or part is None:
            return
        self._budget.check(location, Phase.CODEGEN)
        if not self._security_local_rewalks:
            self._budget.expand(self._budget.size(part), location, Phase.CODEGEN, name)

    def _ask_security_growth(self, call) -> None:
        """Refuse a method's ``call`` that grows too far before the walks that
        follow every way through it. The request's own walk counts it."""
        if self._budget is None:
            return
        counted = self._budget.expanded
        try:
            self._collect_security_ta_binding_stacks(call, inline_ta_indices=set())
        except CompileError as error:
            if getattr(error, "limit", False):
                raise
        self._budget.expanded = counted

    def _collect_security_ta_binding_stacks(
        self,
        expr_node,
        resolving: set[str] | None = None,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None = None,
        collected: dict[int, tuple[dict[str, ASTNode], ...]] | None = None,
        inline_ta_indices: set[tuple] | None = None,
        inline_helper: bool = False,
    ) -> dict[int, tuple[dict[str, ASTNode], ...]]:
        if collected is None:
            collected = {}
        if expr_node is None:
            return collected
        if resolving is None:
            resolving = set()
        # The walk that fills ``inline_ta_indices`` is the first over a
        # request, so it counts what the request makes the script grow by.
        counts = inline_ta_indices is not None and _SECURITY_COUNTED not in resolving

        if isinstance(expr_node, Identifier):
            binding = None
            if not self._security_identifier_is_global_binding(expr_node):
                binding = self._security_lookup_helper_binding_context(
                    expr_node.name, helper_binding_stack
                )
            if binding is not None:
                bound, bound_stack = binding
                if isinstance(bound, str):
                    return collected
                # Guard against a cyclic helper binding: an identifier bound to
                # an expression that transitively references the same binding
                # (e.g. mutually-referential helper params) would recurse here
                # forever — the mutable/global/func paths below already carry a
                # `resolving` guard, this path did not. Keyed by the bound node
                # so acyclic bindings are unaffected (byte-identical emission).
                bind_key = f"bind:{id(bound)}"
                if bind_key in resolving:
                    return collected
                # A helper local's value was collected at its declaration, and
                # the evaluator reads the local's C++ variable, never its value
                # again: its re-walk finds only variants nothing emits.
                local = self._security_binding_is_helper_local(
                    expr_node.name, helper_binding_stack)
                if local or self._security_local_rewalks:
                    # Thirty locals that each read the one before twice have a
                    # billion ways back to the first, and each finds the same:
                    # one is walked. The entry keeps what its ids name.
                    if not self._security_local_rewalks:
                        self._security_local_walked = {}
                    way = (id(bound), id(bound_stack), id(collected), inline_helper,
                           frozenset(key for key in resolving
                                     if not key.startswith("bind:")))
                    if way in self._security_local_walked:
                        return collected
                    self._security_local_walked[way] = bound, bound_stack, collected
                resolving.add(bind_key)
                self._security_local_rewalks += local
                try:
                    if counts:
                        self._count_security_copy(bound, expr_node.loc)
                    self._collect_security_ta_binding_stacks(
                        bound,
                        resolving,
                        bound_stack,
                        collected,
                        inline_ta_indices,
                        inline_helper,
                    )
                finally:
                    self._security_local_rewalks -= local
                resolving.discard(bind_key)
                return collected

            # A global's TA sites belong to the evaluator's prologue (or its
            # rebinds), computed once however many helpers read the global:
            # not to the helper that reads it.
            through_global = _SECURITY_THROUGH_GLOBAL if inline_helper else False
            mutable_info = self._global_mutable_infos.get(expr_node.name)
            if mutable_info is not None and expr_node.name not in resolving:
                if self._budget is not None:
                    self._budget.check(expr_node.loc, Phase.CODEGEN)
                resolving.add(expr_node.name)
                # The evaluator runs these statements once, however many reads
                # lead here and whichever helper has them: what they hold is
                # counted on the first walk, and no helper's names stand there.
                walked = f"walked:{expr_node.name}"
                again = counts and walked in resolving
                resolving.add(walked)
                if again:
                    resolving.add(_SECURITY_COUNTED)
                for stmt in self._security_mutable_source_stmts(expr_node.name):
                    self._collect_security_ta_binding_stacks(
                        stmt,
                        resolving,
                        (),
                        collected,
                        inline_ta_indices,
                        through_global,
                    )
                if again:
                    resolving.remove(_SECURITY_COUNTED)
                resolving.remove(expr_node.name)
                return collected

            global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
            if (
                self._security_identifier_is_global_binding(expr_node)
                and expr_node.name in global_expr_map
                and expr_node.name not in resolving
            ):
                resolving.add(expr_node.name)
                if counts:
                    self._count_security_copy(global_expr_map[expr_node.name], expr_node.loc)
                self._collect_security_ta_binding_stacks(
                    global_expr_map[expr_node.name],
                    resolving,
                    (),
                    collected,
                    inline_ta_indices,
                    through_global,
                )
                resolving.remove(expr_node.name)
                return collected

        if isinstance(expr_node, FuncCall):
            func_name = self._security_user_call_key(expr_node)
            if func_name is not None:
                if self._security_shared_call_key(expr_node, helper_binding_stack) is not None:
                    return collected
                # Keyed by the written call: ``u(u(close))`` reaches the inner
                # call through the outer body's parameter, in the caller's
                # scope, and its TA site needs a variant of its own (it was
                # skipped as recursion and read an undeclared base member).
                call_key = f"func:{func_name}:{id(expr_node)}"
                name_key = f"func:{func_name}"
                if call_key in resolving:
                    return collected
                if self._security_local_rewalks and name_key in resolving:
                    # Re-walking a helper local's value (``a1 = u(a0)`` over
                    # ``a0 = u(close)``): a helper already being walked is not
                    # entered again, as before the call-keyed guard. Entering
                    # it re-walked every earlier local once per read, 2**n
                    # walks over a chain of n locals, each adding a variant.
                    return collected
                if self._budget is not None:
                    self._budget.check(expr_node.loc, Phase.CODEGEN)
                helper = getattr(self._func_info_map.get(func_name), "node", None)
                if counts and helper is not None:
                    self._count_security_copy(helper, helper.loc, func_name)
                resolving.add(call_key)
                added_name_key = name_key not in resolving
                if added_name_key:
                    resolving.add(name_key)
                plan = self._security_helper_call_plan(
                    expr_node,
                    helper_binding_stack,
                )
                if plan["mode"] == "expr":
                    self._collect_security_ta_binding_stacks(
                        plan["expr"],
                        resolving,
                        plan["binding_stack"],
                        collected,
                        inline_ta_indices,
                        inline_helper,
                    )
                else:
                    local_series_names = set(plan.get("local_series_names", ()))
                    body_frames = [_SecurityLocals()]

                    def bind(frames, name, value) -> None:
                        _security_bind_local(frames, plan["binding_stack"], name, value)

                    def collect_stmt(stmt, frames: list[_SecurityLocals]) -> None:
                        active_bindings = frames[-1]
                        local_stack = plan["binding_stack"] + (active_bindings,)

                        if isinstance(stmt, VarDecl):
                            value = stmt.value
                            if value is not None:
                                self._collect_security_ta_binding_stacks(
                                    value,
                                    resolving,
                                    local_stack,
                                    collected,
                                    inline_ta_indices,
                                    True,
                                )
                            # A ``var`` local is state the evaluator keeps in
                            # the helper's series (``emit_stmt``): its value on
                            # a requested bar is not its initializer's. Bound
                            # by value, a TA length reading it was planned from
                            # the initializer -- or, after ``c += 1``, from the
                            # literal 1 -- as a constant (the history walkers
                            # above already bind it as series).
                            if stmt.name in local_series_names or stmt.is_var:
                                bind(frames, stmt.name, self._security_series_binding(
                                    f"{plan['func_info'].name}:{stmt.name}"
                                ))
                            elif value is not None:
                                bind(frames, stmt.name, value)
                            return

                        if isinstance(stmt, Assignment):
                            value = stmt.value
                            target_name = self._get_target_name(stmt.target)
                            if value is not None:
                                self._collect_security_ta_binding_stacks(
                                    value,
                                    resolving,
                                    local_stack,
                                    collected,
                                    inline_ta_indices,
                                    True,
                                )
                            existing = (
                                active_bindings.get(target_name)
                                if target_name is not None else None
                            )
                            if (
                                target_name in local_series_names
                                or (
                                    isinstance(existing, str)
                                    and self._security_series_binding_target(existing)
                                    is not None
                                )
                            ):
                                bind(frames, target_name, self._security_series_binding(
                                    f"{plan['func_info'].name}:{target_name}"
                                ))
                            elif (target_name is not None and value is not None
                                    and self._security_rebinding_reads_itself(
                                        target_name, stmt, active_bindings)):
                                # ``c += 1`` bound the local to ``1``, and
                                # ``c := c + 1`` to an expression reading its
                                # own binding (the planner recursed forever):
                                # the local now holds a requested-bar value.
                                bind(frames, target_name, self._security_series_binding(
                                    f"{plan['func_info'].name}:{target_name}"
                                ))
                            elif target_name is not None and value is not None:
                                bind(frames, target_name, value)
                            return

                        if isinstance(stmt, IfStmt):
                            self._collect_security_ta_binding_stacks(
                                stmt.condition,
                                resolving,
                                local_stack,
                                collected,
                                inline_ta_indices,
                                True,
                            )
                            arm_frames = [active_bindings.copy()]
                            for child in stmt.body:
                                collect_stmt(child, arm_frames)
                            else_frames = [active_bindings.copy()]
                            for child in stmt.else_body:
                                collect_stmt(child, else_frames)
                            # A local an arm reassigns holds that arm's value
                            # on the bars it runs and its own on the others: a
                            # requested-bar value, never one expression. (A
                            # local an arm declares shadows it there.)
                            reassigned = (
                                self._security_arm_reassigned_names(stmt.body)
                                | self._security_arm_reassigned_names(stmt.else_body)
                            )
                            for name in sorted(reassigned & set(active_bindings)):
                                bind(frames, name, self._security_series_binding(
                                    f"{plan['func_info'].name}:{name}"
                                ))
                            return

                        if isinstance(stmt, (ForStmt, WhileStmt)):
                            # A local the loop reassigns holds the value its
                            # last iteration left on each requested bar, as an
                            # if arm's does: never one expression, in the loop
                            # or after it.
                            reassigned = self._security_arm_reassigned_names(stmt.body)
                            for name in sorted(reassigned & set(active_bindings)):
                                bind(frames, name, self._security_series_binding(
                                    f"{plan['func_info'].name}:{name}"
                                ))
                            local_stack = plan["binding_stack"] + (frames[-1],)
                            header, counter = self._security_loop_parts(stmt)
                            loop_frames = [frames[-1].copy()]
                            if counter:
                                bind(loop_frames, counter,
                                     self._security_loop_counter_binding(plan, counter))
                            header_stack = (
                                plan["binding_stack"] + (loop_frames[-1],)
                                if counter and self._for_header_reads_new_counter(stmt)
                                else local_stack
                            )
                            for index, part in enumerate(header):
                                if part is not None:
                                    self._collect_security_ta_binding_stacks(
                                        part,
                                        resolving,
                                        local_stack if index == 0 else header_stack,
                                        collected,
                                        inline_ta_indices,
                                        True,
                                    )
                            for child in stmt.body:
                                collect_stmt(child, loop_frames)
                            return

                        if isinstance(stmt, TupleAssign):
                            self._collect_security_ta_binding_stacks(
                                stmt.value,
                                resolving,
                                local_stack,
                                collected,
                                inline_ta_indices,
                                True,
                            )
                            for name in stmt.names:
                                if name == "_":
                                    continue
                                bind(frames, name, (
                                    self._security_series_binding(
                                        f"{plan['func_info'].name}:{name}"
                                    )
                                    if name in local_series_names
                                    else _security_tuple_binding(
                                        plan["func_info"].name, name
                                    )
                                ))
                            return

                        if isinstance(stmt, ExprStmt):
                            self._collect_security_ta_binding_stacks(
                                stmt.expr,
                                resolving,
                                local_stack,
                                collected,
                                inline_ta_indices,
                                True,
                            )
                            return

                    for stmt in plan["body"]:
                        collect_stmt(stmt, body_frames)

                    self._collect_security_ta_binding_stacks(
                        plan["expr"],
                        resolving,
                        plan["binding_stack"] + (body_frames[-1],),
                        collected,
                        inline_ta_indices,
                        True,
                    )
                resolving.remove(call_key)
                if added_name_key:
                    resolving.discard(name_key)
                return collected

        site = self._get_ta_site(expr_node)
        if site is not None:
            idx = self._ta_index_by_site_id.get(id(site))
            if idx is not None:
                current_sig = self._security_binding_stack_signature(helper_binding_stack)
                existing = collected.setdefault(idx, {})
                found = _SecurityCopyStack(helper_binding_stack or ())
                found.signature = current_sig
                existing[current_sig] = found
                if inline_helper and inline_ta_indices is not None:
                    # Per variant: the same TA site outside the helper is
                    # still computed once in the evaluator's prologue.
                    inline_ta_indices.add(
                        (idx, current_sig if inline_helper is True else inline_helper)
                    )

        for child in self._security_dependency_children(expr_node):
            self._collect_security_ta_binding_stacks(
                child,
                resolving,
                helper_binding_stack,
                collected,
                inline_ta_indices,
                inline_helper,
            )
        return collected

    def _emit_security_rebind_var_decl(
        self,
        sec_id: int,
        node: VarDecl,
        lines: list[str],
        relevant_names: set[str],
        ta_results: dict[int, str],
        indent: int,
        emitted_lines: list[str] | None = None,
    ) -> None:
        if node.name not in relevant_names:
            return
        info = self._global_mutable_infos.get(node.name)
        if info is None:
            return
        self._security_series_tf_emitted_state.add((sec_id, id(node)))

        pad = "    " * indent
        state_name = self._security_state_name(sec_id, node.name)
        cpp_type = self._security_cpp_type_for_mutable(node.name, info)
        array = self._security_copied_array(node.name)
        with self._security_array_typed(node, array) if array is not None else nullcontext():
            expr_cpp = self._build_security_expr(
                sec_id,
                node.value,
                None,
                ta_results,
                security_mutable_names=relevant_names,
                emitted_lines=emitted_lines,
                expected_type=cpp_type,
            )
        expr_cpp = self._security_copy_store_cpp(node.name, info, node.value, expr_cpp)
        if node.value is None or isinstance(node.value, NaLiteral) or cpp_type == "double":
            # A replayed declaration stores into its declared destination:
            # bare na has that type, and a float copy preserves integer na.
            expr_cpp = self._security_local_value(expr_cpp, node.value, cpp_type, ())

        if getattr(info, "is_var", False):
            # Restore before replaying any writes, even when this update
            # skips a branch taken on the previous update. Until the first
            # commit, use the initializer on the bar as it stands now.
            saved = self._security_init_flag_name(sec_id, node.name)
            previous = f"*{saved}"
            if array is not None:
                previous = (f"{saved}->detached()" if node.name in self._array_ids.members
                            else self._own_arrays(previous))
            if not getattr(info, "is_series", False):
                lines.append(f"{pad}if ({saved}) {state_name} = {previous};")
                lines.append(f"{pad}else {state_name} = {expr_cpp};")
                return
            # The series still opens just one slot per requested bar.
            expr_cpp = f"{saved} ? {previous} : ({expr_cpp})"

        if getattr(info, "is_series", False):
            lines.append(f"{pad}if (security_series_slot_is_new({sec_id})) {{")
            lines.append(f"{pad}    {state_name}.push({expr_cpp});")
            lines.append(f"{pad}}} else {{")
            lines.append(f"{pad}    {state_name}.update({expr_cpp});")
            lines.append(f"{pad}}}")
        else:
            lines.append(f"{pad}{state_name} = {expr_cpp};")

    def _emit_security_rebind_assignment(
        self,
        sec_id: int,
        node: Assignment,
        lines: list[str],
        relevant_names: set[str],
        ta_results: dict[int, str],
        indent: int,
        emitted_lines: list[str] | None = None,
        helper_binding_stack: tuple[dict[str, str], ...] = (),
    ) -> None:
        target_name = self._get_target_name(node.target)
        if target_name not in relevant_names:
            return
        info = self._global_mutable_infos.get(target_name)
        if info is None:
            return

        pad = "    " * indent
        state_name = self._security_state_name(sec_id, target_name)
        cpp_type = self._security_cpp_type_for_mutable(target_name, info)
        array = self._security_copied_array(target_name)
        with self._security_array_typed(node, array) if array is not None else nullcontext():
            value_cpp = self._build_security_expr(
                sec_id,
                node.value,
                None,
                ta_results,
                security_mutable_names=relevant_names,
                helper_binding_stack=helper_binding_stack,
                emitted_lines=emitted_lines,
                expected_type=cpp_type if node.op == ":=" else None,
            )

        def store(cpp: str) -> str:
            return self._security_copy_store_cpp(target_name, info, node.value, cpp)

        # A compound store of the double form computes as the chart does
        # (``/`` in double, ``%`` through std::fmod: C++ ``%`` takes no
        # double) and narrows its result.
        series = getattr(info, "is_series", False)
        current = f"{state_name}[0]" if series else state_name
        if node.op == ":=":
            result = store(value_cpp)
        elif self._security_mutable_is_infinite(target_name):
            result = self._index_int_update(
                node.target, node.op, node.value, current, value_cpp)
        elif cpp_type == "int64_t":
            rhs = self._compound_assign_rhs(
                current, node.op, value_cpp, node.target, node.value, series_type=cpp_type)
            result = na_preserving_int_cast(
                rhs or f"({current} {node.op[0]} {value_cpp})", cpp_type)
        elif store(value_cpp) != value_cpp:
            result = store(self._compound_assign_rhs(
                               current, node.op, value_cpp, node.target, node.value)
                           or f"({current} {node.op[0]} {value_cpp})")
        elif (cpp_type == "std::string" and node.op == "+="
              and not self._is_na_expr(node.value)):
            result = self._compound_assign_rhs(
                current, node.op, value_cpp, node.target, node.value, series_type=cpp_type)
        elif series:
            result = f"{current} {node.op[0]} {value_cpp}"
        else:
            lines.append(f"{pad}{state_name} {node.op} {value_cpp};")
            return
        lines.append(f"{pad}{state_name}.update({result});" if series
                     else f"{pad}{state_name} = {result};")

    def _emit_security_rebind_stmt(
        self,
        sec_id: int,
        node: ASTNode,
        lines: list[str],
        relevant_names: set[str],
        ta_results: dict[int, str],
        indent: int,
        emitted_lines: list[str] | None = None,
        below: set[str] | frozenset[str] = frozenset(),
    ) -> set[int]:
        """Repeat one line of the script for the variables a request copies.
        Those of ``below`` it writes only below the request, so they keep what
        they have. Returns the places, by their id, where it fills or changes
        an array and the copy has followed."""
        plan = plan_security_rebind_stmt(
            node,
            relevant_names - below,
            self.ctx.identifier_binding_scopes,
            self.ctx.series_decl_nodes,
            self.ctx.stateful_loops,
        )
        if not plan.can_replay:
            if isinstance(plan.blocker, SwitchStmt):
                self._codegen_error(
                    plan.blocker,
                    "request.security mutable global rebinding does not support top-level switch",
                    hint="Rewrite the switch as if/else assignments before passing the value to request.security().",
                )
            if isinstance(plan.blocker, (ForStmt, ForInStmt, WhileStmt)):
                self._codegen_error(
                    plan.blocker,
                    "request.security mutable global rebinding does not support top-level loops",
                    hint="Move loop-driven mutable state out of request.security() expressions or rewrite it as direct assignments.",
                )
            # The copy misses what the line writes (``_needs_requested_lines``).
            self._security_eval_info[sec_id]["misses_a_line"] = True
        followed: set[int] = set()
        if id(node) not in plan.active_stmt_ids:
            return followed

        loop_depth = [0]

        def emit_block(
            stmts,
            outer_bindings: dict[str, str],
            block_indent: int,
            scope_tag,
        ) -> None:
            block_bindings = dict(outer_bindings)
            saved_scope = self._security_open_scope(scope_tag)
            saved_local_types = self._current_func_local_types
            saved_locals = self._current_func_locals
            self._current_func_local_types = dict(saved_local_types)
            self._current_func_locals = set(saved_locals)
            try:
                for child in stmts or ():
                    emit_node(child, block_bindings, block_indent)
            finally:
                self._current_func_local_types = saved_local_types
                self._current_func_locals = saved_locals
                self._security_scope_path = saved_scope

        def emit_node(
            stmt: ASTNode,
            local_bindings: dict[str, str],
            cur_indent: int,
        ) -> None:
            if id(stmt) not in plan.active_stmt_ids:
                return
            pad = "    " * cur_indent
            binding_stack = (local_bindings,) if local_bindings else ()

            if isinstance(stmt, VarDecl):
                if stmt is node:
                    self._emit_security_rebind_var_decl(
                        sec_id, stmt, lines, relevant_names, ta_results, cur_indent, lines
                    )
                    followed.add(id(stmt.value))
                    return
                saved_locals = self._current_func_locals
                self._current_func_locals = saved_locals | {stmt.name}
                try:
                    cpp_type = self._type_for_decl(stmt)
                finally:
                    self._current_func_locals = saved_locals
                if (cpp_type not in _SECURITY_SCALAR_CPP
                        and any(map(self._security_copies_array, relevant_names))):
                    # What other lines put into an array of the block's own is
                    # not repeated: a copied array would get less out of it.
                    name = stmt.name
                    self._codegen_error(stmt, f"the payload reads '{name}' on the chart's bar")
                expr_cpp = self._build_security_expr(
                    sec_id,
                    stmt.value,
                    None,
                    ta_results,
                    security_mutable_names=relevant_names,
                    helper_binding_stack=binding_stack,
                    emitted_lines=lines,
                )
                expr_cpp = self._security_local_value(
                    expr_cpp, stmt.value, cpp_type, binding_stack
                )
                local_name = self._security_next_inline_name(sec_id, "rebind", stmt.name)
                local_bindings[stmt.name] = local_name
                self._security_local_cpp_types[local_name] = cpp_type
                self._current_func_local_types[stmt.name] = cpp_type
                self._current_func_locals.add(stmt.name)
                lines.append(f"{pad}{cpp_type} {local_name} = {expr_cpp};")
                return

            if isinstance(stmt, ExprStmt):
                call = stmt.expr
                call_cpp = self._build_security_expr(
                    sec_id,
                    call,
                    None,
                    ta_results,
                    security_mutable_names=relevant_names,
                    helper_binding_stack=binding_stack,
                    emitted_lines=lines,
                )
                lines.append(f"{pad}{call_cpp};")
                followed.update(
                    id(value) for value in (*call.args, *call.kwargs.values(), call.callee.object))
                return

            if isinstance(stmt, Assignment):
                is_global_target = (
                    stmt is node
                    or (isinstance(stmt.target, Identifier)
                        and self._security_identifier_is_global_binding(stmt.target))
                )
                if is_global_target:
                    if (self._security_copied_array(self._get_target_name(stmt.target)) is not None
                            and self._security_makes_new_array(stmt.value)):
                        followed.add(id(stmt.target))
                    self._emit_security_rebind_assignment(
                        sec_id,
                        stmt,
                        lines,
                        relevant_names,
                        ta_results,
                        cur_indent,
                        lines,
                        helper_binding_stack=binding_stack,
                    )
                    return
                target_name = self._get_target_name(stmt.target)
                binding = local_bindings.get(target_name) if target_name is not None else None
                if binding is None:
                    return
                value_cpp = self._build_security_expr(
                    sec_id,
                    stmt.value,
                    None,
                    ta_results,
                    security_mutable_names=relevant_names,
                    helper_binding_stack=binding_stack,
                    emitted_lines=lines,
                )
                cpp_type = self._security_local_cpp_types.get(binding)
                if stmt.op == ":=":
                    value_cpp = self._security_local_value(
                        value_cpp, stmt.value, cpp_type, binding_stack
                    )
                    lines.append(f"{pad}{binding} = {value_cpp};")
                elif self._index_int_width(stmt.target) is not None:
                    rhs = self._index_int_update(
                        stmt.target, stmt.op, stmt.value, binding, value_cpp)
                    lines.append(f"{pad}{binding} = {rhs};")
                else:
                    if cpp_type == "double":
                        value_cpp = self._security_float_cpp(
                            value_cpp, stmt.value, binding_stack
                        )
                    rhs = self._compound_assign_rhs(
                        binding, stmt.op, value_cpp, stmt.target, stmt.value,
                        series_type=cpp_type)
                    if rhs is None:
                        lines.append(f"{pad}{binding} {stmt.op} {value_cpp};")
                    else:
                        result = BinOp(left=stmt.target, op=stmt.op[0], right=stmt.value)
                        rhs = self._security_local_value(
                            rhs, result, cpp_type, binding_stack
                        )
                        lines.append(f"{pad}{binding} = {rhs};")
                return

            if isinstance(stmt, (BreakStmt, ContinueStmt)):
                if loop_depth[0] > 0:
                    lines.append(
                        f"{pad}{'break' if isinstance(stmt, BreakStmt) else 'continue'};"
                    )
                return

            if isinstance(stmt, IfStmt):
                cond_cpp = self._build_security_expr(
                    sec_id,
                    stmt.condition,
                    None,
                    ta_results,
                    security_mutable_names=relevant_names,
                    helper_binding_stack=binding_stack,
                    emitted_lines=lines,
                )
                with self._security_block_opener(lines, len(lines)):
                    lines.append(
                        f"{pad}if ({self._coerce_bool_expr(cond_cpp, stmt.condition)}) {{"
                    )
                    emit_block(stmt.body, local_bindings, cur_indent + 1, (id(stmt), "then"))
                    if any(id(child) in plan.active_stmt_ids for child in stmt.else_body):
                        lines.append(f"{pad}}} else {{")
                        emit_block(
                            stmt.else_body, local_bindings, cur_indent + 1, (id(stmt), "else")
                        )
                    lines.append(f"{pad}}}")
                return

            if isinstance(stmt, SwitchStmt):
                def render_case(expr) -> str:
                    prelude: list[str] = []
                    cpp = self._build_security_expr(
                        sec_id,
                        expr,
                        None,
                        ta_results,
                        security_mutable_names=relevant_names,
                        helper_binding_stack=binding_stack,
                        emitted_lines=prelude,
                    )
                    if prelude:
                        return "([&]() {\n" + "\n".join(prelude) + f"\nreturn {cpp}; }}())"
                    return cpp

                expr_var = ""
                if stmt.expr is not None:
                    expr_cpp = self._build_security_expr(
                        sec_id,
                        stmt.expr,
                        None,
                        ta_results,
                        security_mutable_names=relevant_names,
                        helper_binding_stack=binding_stack,
                        emitted_lines=lines,
                    )
                    expr_var = self._security_next_inline_name(sec_id, "rebind", "switch")
                    lines.append(f"{pad}const auto {expr_var} = {expr_cpp};")
                with self._security_block_opener(lines, len(lines)):
                    for idx, (case_expr, case_body) in enumerate(stmt.cases):
                        prefix = "if" if idx == 0 else "else if"
                        case_val = render_case(case_expr)
                        if stmt.expr is not None:
                            cond = self._lower_relational(
                                "==", stmt.expr, case_expr, expr_var, case_val
                            )
                        else:
                            cond = self._coerce_bool_expr(case_val, case_expr)
                        lines.append(f"{pad}{prefix} ({cond}) {{")
                        emit_block(
                            case_body, local_bindings, cur_indent + 1, (id(stmt), "case", idx)
                        )
                        lines.append(f"{pad}}}")
                    if any(id(child) in plan.active_stmt_ids for child in stmt.default_body):
                        if stmt.cases:
                            lines.append(f"{pad}else {{")
                        else:
                            lines.append(f"{pad}{{")
                        emit_block(
                            stmt.default_body,
                            local_bindings,
                            cur_indent + 1,
                            (id(stmt), "default"),
                        )
                        lines.append(f"{pad}}}")
                return

            if isinstance(stmt, (ForStmt, WhileStmt)):
                self._emit_security_loop_stmt(
                    sec_id,
                    stmt,
                    "rebind",
                    local_bindings,
                    lambda bindings: (bindings,) if bindings else (),
                    lines,
                    cur_indent,
                    ta_results,
                    None,
                    relevant_names,
                    loop_depth,
                    emit_node,
                    allow_while_prelude=True,
                    track_local_types=True,
                )
                return

        saved_local_ident_ids = getattr(
            self, "_security_rebind_local_ident_ids", frozenset()
        )
        self._security_rebind_local_ident_ids = (
            saved_local_ident_ids | plan.local_ident_ids
        )
        try:
            emit_node(node, {}, indent)
        finally:
            self._security_rebind_local_ident_ids = saved_local_ident_ids
        return followed if plan.can_replay else set()

    def _emit_security_rebinds(
        self,
        sec_id: int,
        info: dict,
        lines: list[str],
        ta_results: dict[int, str],
        indent: int = 2,
        emitted_lines: list[str] | None = None,
    ) -> set[int]:
        """Repeat the lines that write the variables a request copies.
        Returns the places, by their id, where a line that needs nothing of
        the chart's bar changes an array, and the array's copy has followed."""
        followed: set[int] = set()
        mutable_globals = info.get("mutable_globals") or []
        if not mutable_globals:
            return followed
        relevant_names = set(mutable_globals)
        above = info.get("lines_above") or {}
        below = names_written_below(relevant_names, self._global_mutable_infos, above)
        selections = (self.ctx.ast.annotations or {}).get(_SECURITY_SELECTION_REPLAYS, {})
        discarded = selections.get(sec_id, ())
        for stmt in self._security_relevant_top_level_stmts(mutable_globals, above):
            chart_read, chart_call = self._security_chart_read, self._security_call_on_chart
            self._security_chart_read, self._security_call_on_chart = None, False
            changed = self._emit_security_rebind_stmt(
                sec_id,
                stmt.value if id(stmt) in discarded else stmt,
                lines,
                relevant_names,
                ta_results,
                indent,
                emitted_lines,
                below=below.get(id(stmt), frozenset()),
            )
            if self._security_chart_read is None and not self._security_call_on_chart:
                followed |= changed
            self._security_chart_read = chart_read or self._security_chart_read
            self._security_call_on_chart |= chart_call
        for name in sorted(mutable_globals):
            variable = self._global_mutable_infos.get(name)
            if not getattr(variable, "is_var", False):
                continue
            state = self._security_state_name(sec_id, name)
            if self._security_copied_array(name) is not None:
                # Its elements: after a concat, a copied array can be the same array.
                value = (f"{state}.detached()" if name in self._array_ids.members
                         else f"{state}.begin(), {state}.end()")
            else:
                value = f"{state}[0]" if variable.is_series else state
            # Only varip carries an open bar's writes into its next update.
            guard = ("" if getattr(variable.decl_node, "is_varip", False)
                     else f"if ({self._security_history_complete(sec_id)}) ")
            saved = self._security_init_flag_name(sec_id, name)
            lines.append(f"{'    ' * indent}{guard}{saved}.emplace({value});")
        return followed

    def _collect_security_ta_indices(self, expr_node, resolving: set[str] | None = None) -> set[int]:
        """Collect TA call-site indices used by a security expression.

        Includes TA calls reachable through global identifier bindings.
        """
        if expr_node is None:
            return set()
        if resolving is None:
            resolving = set()

        out: set[int] = set()

        if isinstance(expr_node, Identifier):
            mutable_info = self._global_mutable_infos.get(expr_node.name)
            if mutable_info is not None and expr_node.name not in resolving:
                resolving.add(expr_node.name)
                for stmt in self._security_mutable_source_stmts(expr_node.name):
                    out |= self._collect_security_ta_indices(stmt, resolving)
                resolving.remove(expr_node.name)
                return out

            global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
            if expr_node.name in global_expr_map and expr_node.name not in resolving:
                resolving.add(expr_node.name)
                out |= self._collect_security_ta_indices(global_expr_map[expr_node.name], resolving)
                resolving.remove(expr_node.name)
                return out

        if isinstance(expr_node, FuncCall):
            func_name = self._security_user_call_key(expr_node)
            if func_name is not None:
                return set(
                    self._collect_security_ta_binding_stacks(
                        expr_node,
                        resolving,
                    ).keys()
                )

        out |= set(
            self._collect_security_ta_binding_stacks(
                expr_node,
                resolving,
            ).keys()
        )
        return out

    def _security_loop_reach(self, loop) -> tuple[set[int], set[int]]:
        """Statements guaranteed on entry, and subtrees that can run again.

        Walk backwards from the back edge. A break cuts the edge for its
        path only; a continue restores it. Nested loops own their jumps.
        Separately, a known first iteration can guarantee a visit even
        when later iterations may skip it. All other visits are determined
        by the emitted control flow, at the site itself.
        """
        guaranteed: set[int] = set()
        repeated: set[int] = set()

        def entry_truth(expr):
            # A short-circuit can decide a guard even if the skipped operand
            # reads a bar value. Only substitute the exact counter binding.
            if isinstance(expr, BinOp) and short_circuits(expr):
                left = entry_truth(expr.left)
                if left is None or left == (expr.op == "or"):
                    return left
                return entry_truth(expr.right)
            if any(isinstance(n, Identifier) and n.name == loop.var
                   and self.ctx.identifier_decl_bindings.get(id(n)) != (id(loop), loop.var)
                   for n, _ in iter_ast_nodes(expr)):
                return None
            value, known = fold_constant_expression(expr, {loop.var: start}, {})
            return value if known and type(value) is bool else None

        def jumps(stmt):
            if isinstance(stmt, IfStmt):
                truth = entry_truth(stmt.condition)
                return ((truth is not False and any(map(jumps, stmt.body)))
                        or (truth is not True and any(map(jumps, stmt.else_body))))
            if isinstance(stmt, SwitchStmt):
                return (any(any(map(jumps, arm)) for _, arm in stmt.cases)
                        or any(map(jumps, stmt.default_body)))
            return isinstance(stmt, (BreakStmt, ContinueStmt))

        def block(body, again: bool) -> bool:
            for stmt in reversed(body):
                if isinstance(stmt, BreakStmt):
                    again = False
                elif isinstance(stmt, ContinueStmt):
                    again = True
                elif isinstance(stmt, IfStmt):
                    # Visit both arms even when the first can repeat.
                    again = block(stmt.body, again) | block(stmt.else_body, again)
                    if again:
                        repeated.add(id(stmt.condition))
                elif isinstance(stmt, SwitchStmt):
                    fallthrough = again
                    again = block(stmt.default_body, fallthrough)
                    for test, arm in reversed(stmt.cases):
                        again |= block(arm, fallthrough)
                        if again:
                            repeated.add(id(test))
                    if again:
                        repeated.add(id(stmt.expr))
                elif again:
                    repeated.add(id(stmt))
            return again

        if isinstance(loop, ForStmt):
            # The start and step are sampled on entry. A refreshed bound
            # is evaluated for direction and again for the loop tests.
            if counted_loop(loop).refreshes_end:
                repeated.add(id(loop.end))
            start = self._int_literal_value(loop.start)
            end = self._int_literal_value(loop.end)
            step = self._int_literal_value(loop.step) if loop.step is not None else 1
            if start is not None and end is not None and step is not None and step > 0:
                if abs(end - start) < step:
                    return guaranteed, repeated
                for stmt in loop.body:
                    guaranteed.add(id(stmt))
                    if jumps(stmt):
                        break

        can_repeat = block(loop.body, True)
        if isinstance(loop, WhileStmt) and can_repeat:
            repeated.add(id(loop.condition))
        return guaranteed, repeated

    def _security_lazy_ta_keys(
        self,
        sec_id: int,
        expr_node,
        info: dict,
    ) -> dict[tuple[int, tuple], _SecurityTAReach]:
        """Guarded TA variants and whether they can be reached repeatedly.

        Short-circuit operators, selections and loops can skip children.
        A ``ta.*`` call in a skipped operand is **not evaluated on that bar**, so
        its series state does not advance. The evaluator used to hoist every
        collected site into an unconditional ``auto _secval_N = ...compute(...)``
        prologue, which advanced every site on every HTF bar and desynchronised
        the series against TradingView.

        A site returned here is dropped from that prologue. ``_build_security_expr``
        then falls through to its inline
        ``(!std::exchange(m_sampled, 2) ? m.compute(a) : m.recompute(a))``
        form (``_security_sample_is_new_cpp``), emitted in expression
        position — C++'s own ``&&`` / ``||`` /
        ``?:`` short-circuit then advances the state exactly when Pine would,
        and the relational lowering's ``_pna_l`` / ``_pna_r`` temporaries keep
        the evaluation order left-to-right.

        - A guarded loop site can run zero, one or many times. Its first
          execution supplies the value for this evaluator invocation. A
          possible repeat never makes a skipped call run.
        - Laziness does **not** propagate through a global binding. In the
          requested context that global is its own unconditional top-level
          statement, so it evaluates on every HTF bar wherever it is read
          (this is what keeps chart-side ``t0``-shaped code exact).
        - Sites with a history offset (``ta.ema(close, 55)[1]``) need one
          computed result to commit. The evaluator owns that computation
          unless a sparse helper stages the result on its own call clock.
        - A replayed scalar is evaluated at its writes, not at its reads.
          A mutable read without that proof affects only the TA variants
          whose arguments contain it.
        """
        if not info.get("ta_indices"):
            return {}
        mutable_globals = info.get("mutable_globals") or ()
        replayed = self._security_active_replayed_mutables()
        global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
        occurrences: dict[tuple[int, tuple], list[_SecurityTAReach | None]] = {}
        # Only the distinction between one reach and several survives.
        # A global is always read with the same clock and an empty stack.
        globals_seen = BindingMemo()
        global_visits = Counter()
        guaranteed: set[int] = set()
        repeated: set[int] = set()
        local_declarations: set[int] = set()
        once = _SecurityTAReach()

        def can_skip(node, child):
            """TA reach accounts for a loop's first visit, unlike call clocks."""
            if id(child) in guaranteed:
                return False
            if isinstance(node, (IfStmt, Ternary, WhileStmt)):
                return child is not node.condition
            if isinstance(node, SwitchStmt):
                return child is not node.expr and not (node.cases and child is node.cases[0][0])
            if isinstance(node, BinOp):
                return child is node.right and short_circuits(node)
            if isinstance(node, ForStmt):
                return child is not node.start and child is not node.end and child is not node.step
            if isinstance(node, ForInStmt):
                return child is not node.iterable
            return isinstance(node, VarDecl) and (node.is_var or node.is_varip)

        def walk(node, reach, binding_stack: tuple[_SecurityHelperArgumentFrame, ...],
                 resolving: set[str]) -> bool:
            """Record each reach and return the proof for this subtree's reads."""
            if node is None:
                return True
            if isinstance(node, Identifier):
                # An arm's local is evaluated at its declaration. Its name
                # can also appear in global_expr_map; following that entry
                # here would count an unconditional second evaluation.
                binding = self.ctx.identifier_decl_bindings.get(id(node))
                if binding is not None and binding[0] in local_declarations:
                    return True
                if self._security_identifier_is_global_binding(node):
                    if node.name in self._global_mutable_infos:
                        return node.name in replayed
                    if node.name in global_expr_map:
                        def visit_global():
                            proof = walk(global_expr_map[node.name], once, (), resolving)
                            global_visits[node.name] += 1
                            return proof

                        key = node.name, min(1, global_visits[node.name])
                        return globals_seen.read(key, visit_global, binding=node.name, cycle=True)
                else:
                    # Only expression helpers enter this walk. Follow each
                    # argument back to its caller, including a same-named
                    # global. History composition instead needs the series
                    # at the end of a chain of forwarded parameters.
                    for frame in reversed(binding_stack):
                        if node.name in frame:
                            return walk(frame[node.name], reach, frame.caller_stack, resolving)

            if isinstance(node, FuncCall):
                func_name = self._security_user_call_key(node)
                if func_name is not None:
                    if self._security_shared_call_key(node, binding_stack) is not None:
                        return True
                    # As in TA variant collection, an argument can contain a
                    # different written call of the helper we are visiting.
                    call_key = f"func:{func_name}:{id(node)}"
                    if call_key in resolving:
                        globals_seen.cuts += 1
                        return True  # Stop this path without vetoing the enclosing TA's guard.
                    plan = self._security_helper_call_plan(node, binding_stack)
                    if plan["mode"] != "expr":
                        # The statement emitter owns the helper's internal guards.
                        return False
                    return walk(plan["expr"], reach, plan["binding_stack"], resolving | {call_key})

            if isinstance(node, (ForStmt, ForInStmt, WhileStmt)):
                entry, back_edges = self._security_loop_reach(node)
                guaranteed.update(entry)
                repeated.update(back_edges)
                local_declarations.add(id(node))
            proven = True
            for child in self._security_dependency_children(node):
                if isinstance(child, (VarDecl, TupleAssign)):
                    local_declarations.add(id(child))
                child_reach = _SecurityTAReach(
                    guarded=reach.guarded or can_skip(node, child),
                    repeated=reach.repeated or id(child) in repeated,
                )
                # Do not short circuit: a sibling can contain an independent site.
                proven &= walk(child, child_reach, binding_stack, resolving)

            site = self._get_ta_site(node)
            if site is not None:
                idx = self._ta_index_by_site_id.get(id(site))
                if idx is not None:
                    key = (idx, self._security_binding_stack_signature(binding_stack))
                    occurrences.setdefault(key, []).append(reach if proven else None)
            return proven

        # One statement can write several replayed globals. Count it once,
        # starting at its own guard, even if the payload reads a slot twice.
        seen_stmts = set()
        above = info.get("lines_above") or {}
        for name in mutable_globals:
            for stmt in self._security_mutable_source_stmts(name, above):
                if id(stmt) not in seen_stmts:
                    seen_stmts.add(id(stmt))
                    walk(stmt, once, (), set())
        walk(expr_node, once, (), set())

        hist_indices = set(self._security_ta_hist_idx_by_sec.get(sec_id, ()))
        inline_helper_ta_keys = set(info.get("inline_helper_ta_indices", []))
        lazy = {}
        for key, reaches in occurrences.items():
            if key[0] in hist_indices or key in inline_helper_ta_keys:
                continue
            if all(r is not None and r.guarded for r in reaches):
                lazy[key] = _SecurityTAReach(
                    guarded=True, repeated=len(reaches) > 1 or reaches[0].repeated)
        return lazy

    @staticmethod
    def _security_choice(node) -> tuple[list, list] | None:
        """What ``node`` reads on every bar, and its arms, of which a bar takes
        one (``None`` is an arm with nothing in it). None for any other node."""
        if isinstance(node, Ternary):
            return [node.condition], [node.true_val, node.false_val]
        if isinstance(node, IfStmt):
            return [node.condition], [node.body, node.else_body]
        if isinstance(node, SwitchStmt):
            return ([node.expr, *(case for case, _body in node.cases)],
                    [*(body for _case, body in node.cases), node.default_body])
        if isinstance(node, BinOp) and short_circuits(node):
            return [node.left], [node.right, None]
        if isinstance(node, VarDecl) and (node.is_var or node.is_varip):
            return [], [node.value, None]
        return None

    def _security_moves_an_indicator(
        self, sec_id: int, expr_node, info: dict, ahead: set, asks: bool = False,
    ) -> bool:
        """Whether an indicator runs on other requested bars than in the script.

        Pine runs the line of a variable on every bar, and works an argument
        out where its call stands. The evaluator writes the value of both
        where they are read. So an indicator in that text misses each bar on
        which an arm leaves the read out, unless the evaluator works it out
        ahead, on every bar (``ahead``, by site and signature). And one of
        these runs too often if an arm holds it in the script. A condition
        that is the same on all bars leaves nothing out.
        """
        if not info.get("ta_indices"):
            return False
        variables = getattr(self.ctx, "global_expr_map", {}) or {}
        history = self._security_ta_hist_idx_by_sec.get(sec_id, ())
        clocks = self._security_sparse_call_paths.get(sec_id, ())
        # The frame of a call -> itself, the call's place, its arguments that
        # run at the call. An owner, missed or not -> what its text reads.
        calls: dict[int, tuple] = {}
        texts: dict[tuple, set] = {}
        # The owners that an arm can leave unread, those with an indicator
        # that waits for the read, and those that every bar reads.
        missed, waiting, every = set(), set(), set()
        moved = False

        def runs_ahead(name, value, place) -> bool:
            """Whether a variable's whole line runs ahead of the arm that
            reads it (``_ordinary_security_expr``)."""
            if (name in self._security_arg_globals or name in self._direct_program_tuple_bindings
                    or (sec_id, name) in self._security_sampled_globals
                    or name in getattr(
                        self, "_security_bound_history_globals", {}).get(sec_id, ())
                    or self._security_makes_array(name)):
                return True
            stateful = (self._security_sparse_children or {}).get((), ())
            return (place.block or not self._security_subtree_ids(value).isdisjoint(stateful)
                    ) and not self._security_global_has_expr_hist(sec_id, name)

        def text_of(owner, value, place, stack) -> set:
            """An owner and what its text reads whenever it is read itself."""
            key = owner, place.missed
            if key not in texts:
                texts[key] = set()
                texts[key] = read_with(value, place, stack)
            return {owner} | texts[key]

        def of_name(node, place, stack) -> set:
            if self._security_identifier_is_global_binding(node):
                value = variables.get(node.name)
                if value is None or node.name in self._global_mutable_infos:
                    return set()
                out = place.missed or place.arms > 0
                first = out and runs_ahead(node.name, value, place)
                if out and not first:
                    missed.add(node.name)
                found = text_of(node.name, value, _SecurityPlace(
                    (node.name,), missed=out and not first), ())
                if first:
                    every.update(found)
                return found
            for frame in reversed(stack):
                if frame.func_info is not stack[-1].func_info:
                    break  # a local, or a name of the code around the request
                if node.name in frame:
                    _frame, at, early = calls[id(frame)]
                    owner, value = (id(frame), node.name), frame[node.name]
                    if id(value) in early:
                        place = at
                    elif place.arms > at.arms:
                        missed.add(owner)
                        place = replace(place, arms=at.arms, missed=True)
                    return text_of(owner, value, replace(
                        place, owners=(*place.owners, owner)), frame.caller_stack)
            return set()

        def of_call(node, place, stack) -> set:
            nonlocal moved
            path = (*self._security_argument_call_path(stack), id(node))
            if (id(node) in path[:-1]
                    or self._security_shared_call_key(node, stack) is not None):
                return set()
            plan = self._security_helper_call_plan(node, stack)
            inner = plan["binding_stack"]
            frames = inner[len(stack):]
            early = {id(value) for _name, value in self._security_arguments_ahead(node, stack)}
            calls.update((id(frame), (frame, place, early)) for frame in frames)
            place = replace(place, clock=place.clock or path in clocks)
            # Its statements run ahead of an arm that reads its value, unless
            # it has a clock of its own.
            lines = place if place.clock else replace(place, missed=False)
            found = (read_with(plan["body"], lines, inner, True)
                     | read_with(plan["expr"], place, inner))
            moved |= any(owner in missed and owner in waiting and owner not in found
                         for frame in frames for owner in ((id(frame), key) for key in frame))
            return found

        def read_with(node, place, stack, line=False) -> set:
            """The owners that are read whenever ``node`` is. ``line``: it is
            a statement, or a list of them."""
            nonlocal moved
            if isinstance(node, (list, tuple)):
                return set().union(*(read_with(part, place, stack, line) for part in node))
            if not isinstance(node, ASTNode):
                return set()
            if isinstance(node, Identifier):
                return of_name(node, place, stack)
            if self._security_user_call_key(node) is not None:
                return of_call(node, place, stack)
            line = line and isinstance(node, (IfStmt, SwitchStmt, ForStmt, ForInStmt, WhileStmt))
            inside = replace(place, block=place.block or not place.clock) if line else place
            choice = self._security_choice(node)
            if choice is None:
                found = read_with([*self._security_dependency_children(node)], inside, stack, line)
            else:
                asked, arms = choice
                found = read_with(asked, place, stack)
                ranks = self._security_parameters(stack) if asks else {}
                if not (asks and asked and all(
                        part is None or self._fixed_values.is_fixed(part, ranks)
                        for part in asked)):
                    inside = replace(inside, arms=place.arms + 1)
                found |= set.intersection(*(read_with(arm, inside, stack, line) for arm in arms))
            site = self._get_ta_site(node)
            idx = self._ta_index_by_site_id.get(id(site)) if site is not None else None
            if idx is not None and idx not in history:
                if (idx, self._security_binding_stack_signature(stack)) in ahead:
                    moved |= place.arms > 0
                elif place.missed:
                    waiting.update(place.owners)
            return found

        above = self._security_relevant_top_level_stmts(
            info.get("mutable_globals") or [], info.get("lines_above") or {})
        every |= read_with(above, _SecurityPlace(), (), True)
        every |= read_with(expr_node, _SecurityPlace(), ())
        moved |= any(owner in variables for owner in (missed & waiting) - every)
        # So far every condition counted as one that changes. Which of them do
        # is asked only where that has found an indicator.
        return moved and (asks or self._security_moves_an_indicator(
            sec_id, expr_node, info, ahead, asks=True))

    def _security_history_complete(self, sec_id: int) -> str:
        info = self._security_eval_info[sec_id]
        if info.get("is_lower_tf_array") and not info.get("runtime_context"):
            # The host also delivers complete bars from before the chart interval.
            return f"pineforge::source::PineStrategyHost::current_request_delivery({sec_id}).actual_complete"
        if info.get("is_lower_tf_array") and self._security_foreign(sec_id):
            # So does a cursor of another symbol: each bar it hands over is a
            # whole one, and ``is_complete`` says whether the chart's bar has it.
            return "true"
        return "is_complete"

    def _emit_security_ohlc_hist_pushes(self, sec_id: int, lines: list[str]) -> None:
        """Emit the OHLC history pushes when the requested bar completes.

        ``request.security(..., [high[1], low[1], ...], ...)`` reads HTF OHLC at
        past-bar offsets. Each offset is backed by a per-field Series whose
        history must advance once per COMPLETED HTF bar — not once per (partial)
        chart-bar evaluation. ``_eval_security_N`` fires on every chart bar; only
        the bar that completes the HTF aggregate has ``is_complete == true``.
        Pushing unconditionally advanced the offset history every chart bar, so
        ``high[1]`` resolved to a recent partial bar instead of the prior
        completed HTF bar. Gate all pushes for this sec in one combined block."""
        fields = sorted(self._security_ohlc_hist_fields_by_sec.get(sec_id, ()))
        if not fields:
            return
        lines.append(f"        if ({self._security_history_complete(sec_id)}) {{")
        for field in fields:
            lines.append(
                f"            {self._security_ohlc_hist_series_cpp(sec_id, field)}.push({self._security_bar_field_expr(field)});"
            )
        lines.append("        }")

    def _emit_security_ta_hist_pushes(
        self, sec_id: int, info: dict, ta_results: dict, lines: list[str]
    ) -> None:
        """Emit the TA history pushes on the same clock as the OHLC history.

        ``request.security(..., ta.ema(close, 55)[1], ...)`` reads a confirmed
        HTF TA value at a past-bar offset. The committed value (``_secval_*``,
        produced with ``.compute()`` only when ``is_complete``) is pushed onto a
        per-site Series once per COMPLETED HTF bar, AFTER the expression
        assignment so the offset read sees the prior completed bar. Pushing on
        every chart-bar eval would otherwise advance the offset history per
        partial eval / chart tick (the bug this replaces, where the chart-context
        ``_hist_call`` buffer advanced on ``is_first_tick_``)."""
        indices = sorted(self._security_ta_hist_idx_by_sec.get(sec_id, ()))
        if not indices:
            return
        pushes: list[str] = []
        for idx in indices:
            if getattr(self.ctx.ta_call_sites[idx], "returns_tuple", False):
                # Its element history is refused where it is read; the
                # struct has no Series<double> to push into.
                continue
            for variant in (info.get("ta_variants") or {}).get(idx, []):
                result_name = ta_results.get((idx, variant["signature"]))
                if result_name is None:
                    continue
                hist = self._security_ta_hist_series_cpp(variant["member_name"])
                pushes.append(f"            {hist}.push({result_name});")
        if not pushes:
            return
        lines.append(f"        if ({self._security_history_complete(sec_id)}) {{")
        lines.extend(pushes)
        lines.append("        }")

    def _emit_security_evaluator_requested(self, item: dict, lines: list[str]) -> None:
        if item.get("own_lines") is not None:
            self._emit_requested_run(item, lines)
            return
        try:
            self._emit_security_evaluator_with_chart_fallback(item, lines)
        except CompileError as error:
            # Both evaluator modes refused. Keep the original diagnostic for
            # required state; the pipeline may retry optional replay changes.
            error.string_replay_origin = item.get("string_replay_origin")
            error.request_place = request_place(item.get("loc"))
            raise

    def _emit_security_evaluator_with_chart_fallback(self, item: dict, lines: list[str]) -> None:
        """Emit one evaluator, lowering its payload's user calls under builtin
        calls (``nz(f())``) and its typed method calls on the requested bar.

        A call whose lowering is refused stays on the chart alone, with a
        warning: the evaluator is emitted again, with everything around the
        call on the requested bar. Two things still leave every such call of
        the payload on the chart, as every earlier build did, with a warning:
        a builtin call around one that also reads ``barstate.*``
        or history the builder does not own (``_security_root_chart_read``),
        where a requested ``f()`` beside the chart's ``g`` would mix two bars,
        and a refusal of something else than such a call. A failure of that
        emission is the script's own and propagates, as does a limit error.

        A function that writes into a collection of its own outside its blocks
        is not left on the chart (``_security_writing_requests``): no earlier
        build did that. It stands on the requested bar, or what refuses it
        there refuses the script. The same goes for a function with a ``var``
        in an arm, and for one that reads the past of a parameter which no
        earlier build gave it (``_security_arm_vars``)."""
        state = (set(item.get("series_tf_local_decls", ()))
                 | set(item.get("series_tf_outside_decls", ())))
        # A request inside another one has one timeframe there: it falls back
        # like a fixed one.
        between_timeframes = item.get("runtime_context") and "inner_request" not in item
        self._security_series_tf_emitted_state.difference_update(
            (item["sec_id"], decl) for decl in state)
        self._security_loop_keeps_state = False
        loop_error = None
        refused = dict(self._security_refused_methods.get(item["sec_id"], ()))
        snapshot = self._security_state_snapshot()
        while True:
            body: list[str] = []
            reason = None
            self._security_requested_calls = True
            # No chart read goes beside a function's own writes, beside a
            # ``var`` in one of its arms, or beside a past that only the
            # requested bars have.
            arm_vars = self._security_arm_vars.get(item["sec_id"], {})
            self._security_requested_used = (
                bool(arm_vars) or item["sec_id"] in self._security_writing_requests)
            self._security_chart_read = None
            self._security_refused_calls = refused
            self._security_call_on_chart = False
            try:
                self._emit_security_evaluator(item, body)
            except Exception as exc:  # noqa: BLE001 -- retried as every earlier build
                if getattr(exc, "limit", False):
                    raise
                if any(found.code == "PF-E3125" for found in getattr(exc, "diagnostics", ())):
                    # The chart's bar does not help with a past that no recording tells. Say that
                    # and not what else would keep the chart out.
                    raise
                if (loop_error is None and self._security_loop_keeps_state
                        and isinstance(exc, CompileError)):
                    loop_error = exc
                reason = self._security_refusal(exc)
                # A looked-up value takes no state along: it can always be asked
                # for with the chart's variables.
                looked_up = getattr(exc, "looked_up", None)
                call = looked_up or getattr(exc, "requested_call", None)
                writing = self._security_writing_requests.get(item["sec_id"])
                alone = {*(writing or ()), *arm_vars}
                if (call is not None and id(call) not in refused
                        and (looked_up is not None or not state and not between_timeframes
                             and not (alone and any(
                                 id(info.node) in alone
                                 for info in self._security_called_functions(call))))):
                    refused[id(call)] = reason
                    self._security_state_restore(snapshot)
                    if self._budget is not None:
                        self._budget.check(call.loc, Phase.CODEGEN)
                    continue
                if (writing is not None or alone) and isinstance(exc, CompileError):
                    if alone:
                        raise
                    loop_error = exc if loop_error is None else loop_error
            else:
                if self._security_requested_used and self._security_chart_read is not None:
                    reason = self._security_chart_read
            break
        if (state or between_timeframes) and (
                reason is not None or self._security_chart_read is not None
                or self._security_call_on_chart):
            # A chart fallback can call the ordinary function member and
            # share its state across arms.
            self._security_series_tf_refusal(
                item["series_tf_state_node"],
                "the requested expression requires chart evaluation, which would share its state "
                "between timeframes; use an expression that can run entirely on the requested bars")
        if state and any(
                (item["sec_id"], decl) not in self._security_series_tf_emitted_state
                for decl in state):
            # Every declaration must have reached this site's requested cells
            # or mutable-global copies, including its declaration/once seed.
            self._security_series_tf_refusal(
                item["series_tf_state_node"],
                "the requested expression state could not receive a separate copy for each timeframe; "
                "remove unused stateful arguments or simplify the stateful helper")
        self._security_refused_calls = {}
        if item.get("beside_plain") and (
                reason is not None or self._security_chart_read is not None):
            # What reads the chart's bar would read plain candles there. This
            # evaluator does nothing, and whoever reads its value stops the
            # run (``_emit_candle_requirements``).
            self._security_state_restore(snapshot)
            lines.append(f"    void _eval_security_{item['sec_id']}(const Bar&, bool) {{}}")
            self._security_eval_info[item["sec_id"]].update(
                chart_fallback=False, reads_chart=True)
            return
        if reason is None:
            lines.extend(body)
            self._security_eval_info[item["sec_id"]]["chart_fallback"] = False
            return
        if self._security_writing_requests.get(item["sec_id"]):
            self._security_refuse_helper_stmt(item["expr_node"])
        if arm_vars:
            self._security_refuse_conditional_var(next(iter(arm_vars.values())))
        self._security_state_restore(snapshot)
        body = []
        self._security_requested_calls = False
        self._security_chart_reason = reason
        try:
            self._emit_security_evaluator(item, body)
        except CompileError as error:
            if loop_error is None or getattr(error, "limit", False):
                raise
            # A loop that keeps state only runs on the requested bar, as a
            # function's own writes do: report what stopped it there.
            raise loop_error from None
        finally:
            self._security_requested_calls = True
            self._security_chart_reason = None
        location, message = reason
        location = location or item["expr_node"].loc
        self._codegen_warning(
            item["expr_node"],
            "request.security payload keeps its user calls under builtin calls and its "
            f"methods on the chart's bar, as before: {message} (line {location.line}); "
            "TradingView evaluates them on the requested bar.",
        )
        lines.extend(body)
        self._security_eval_info[item["sec_id"]]["chart_fallback"] = True

    def _security_state_snapshot(self) -> tuple:
        """The generator's state before an evaluator is emitted: each
        attribute, with the contents of its containers two levels deep kept
        in place (an alias sees the restore), and the diagnostics count."""
        def contents(value, depth):
            if isinstance(value, dict):
                return ("dict", value, [
                    (k, v, contents(v, depth - 1) if depth > 1 else None)
                    for k, v in value.items()
                ])
            if isinstance(value, list):
                return ("list", value, [
                    (None, v, contents(v, depth - 1) if depth > 1 else None)
                    for v in value
                ])
            if isinstance(value, set):
                return ("set", value, list(value))
            return None
        return (
            {name: (value, contents(value, 2)) for name, value in vars(self).items()},
            len(self.ctx.diagnostics),
        )

    def _security_state_restore(self, snapshot: tuple) -> None:
        """Put back ``_security_state_snapshot``'s state in place."""
        def restore(saved) -> None:
            if saved is None:
                return
            kind, obj, items = saved
            if kind == "set":
                obj.clear()
                obj.update(items)
                return
            for _k, _v, inner in items:
                restore(inner)
            if kind == "dict":
                obj.clear()
                obj.update((k, v) for k, v, _inner in items)
            else:
                obj[:] = [v for _k, v, _inner in items]

        attrs, n_diagnostics = snapshot
        for name in list(vars(self)):
            if name not in attrs:
                delattr(self, name)
        for name, (value, saved) in attrs.items():
            setattr(self, name, value)
            restore(saved)
        del self.ctx.diagnostics[n_diagnostics:]

    @staticmethod
    def _security_info_without_methods(info: dict, refused=None) -> dict:
        """``info`` without the TA variants the prepasses found inside a call
        this evaluator leaves on the chart: every typed method's, in an
        evaluator lowered as every earlier build did, or the ``refused``
        calls' alone."""
        def on_chart(frame) -> bool:
            if refused is None:
                return getattr(frame, "method", False)
            return id(getattr(frame, "call", None)) in refused

        variants = {
            idx: [
                variant for variant in found
                if not any(on_chart(frame) for frame in variant.get("binding_stack", ()))
            ]
            for idx, found in (info.get("ta_variants") or {}).items()
        }
        return dict(
            info,
            ta_variants=variants,
            ta_indices=[idx for idx in info.get("ta_indices") or [] if variants.get(idx)],
        )

    def _emit_security_prologue_ta(
        self,
        sec_id: int,
        idx: int,
        variant: dict,
        ta_results: dict,
        security_mutable_names: set[str],
        lines: list[str],
    ) -> None:
        """One TA variant's committed value in an evaluator's prologue."""
        # Its arguments are built in the evaluator's own lines: a bound
        # global first read by this variant is declared after the lines the
        # arguments have emitted, and ahead of any block still open.
        site = self.ctx.ta_call_sites[idx]
        var_name = variant["result_name"]
        sec_name = variant["member_name"]

        def step() -> str:
            compute_args = self._security_ta_compute_args_for_site(
                sec_id,
                site,
                ta_results,
                security_mutable_names,
                variant.get("binding_stack", ()),
                emitted_lines=lines,
            )
            return (f"security_series_slot_is_new({sec_id}) "
                    f"? {sec_name}.compute({compute_args}) "
                    f": {sec_name}.recompute({compute_args})")

        value = self._staged_call_expr(site.node, step)
        lines.append(f"        auto {var_name} = {value};")
        ta_results[(idx, variant["signature"])] = var_name

    def _security_note_ta_read(self, key: tuple) -> None:
        """Record a read of a TA variant's committed value while
        ``_security_prologue_order`` builds a variant's arguments."""
        reads = getattr(self, "_security_ta_reads", None)
        if reads is not None:
            reads.add(key)

    def _security_ta_sites_reached(self, site: TACallSite, binding_stack) -> set[int]:
        """Every TA site index a site's arguments can reach -- through
        helper bindings, globals' values, mutable globals' statements and
        user calls' bodies -- with no side effect: a superset of the
        variants building those arguments reads."""
        global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
        reached: set[int] = set()
        seen: set[int] = set()
        stack = [(arg, binding_stack or ())
                 for arg in (*(site.compute_args or ()), *(site.ctor_nodes or ()))]
        while stack:
            node, frames = stack.pop()
            if isinstance(node, (list, tuple)):
                stack.extend((child, frames) for child in node)
                continue
            if not isinstance(node, ASTNode) or id(node) in seen:
                continue
            seen.add(id(node))
            ta_site = self._get_ta_site(node)
            if ta_site is not None:
                index = self._ta_index_by_site_id.get(id(ta_site))
                if index is not None:
                    reached.add(index)
            if isinstance(node, Identifier):
                for frame in frames:
                    bound = frame.get(node.name) if isinstance(frame, dict) else None
                    if isinstance(bound, ASTNode):
                        stack.append((bound, getattr(frame, "caller_stack", frames)))
                if node.name in global_expr_map:
                    stack.append((global_expr_map[node.name], ()))
                if node.name in self._global_mutable_infos:
                    stack.extend((stmt, ()) for stmt in self._security_mutable_source_stmts(node.name))
            elif isinstance(node, FuncCall):
                key = self._security_user_call_key(node)
                info = self._func_info_map.get(key) if key is not None else None
                if info is not None and info.node is not None:
                    stack.append((info.node.body, frames))
            stack.extend((value, frames) for name, value in vars(node).items()
                         if name not in ("annotations", "loc"))
        return reached

    def _security_prologue_order(
        self,
        sec_id: int,
        entries: list[tuple[int, dict]],
        ta_results: dict,
        security_mutable_names: set[str],
    ) -> list[tuple[int, dict]]:
        """A prologue phase's variants, each after the variants of the phase
        its compute arguments read, in their order otherwise. The top-level
        statement of the evaluator computes each once, before any reader: a
        variant reached through a global declared after the helper whose TA
        reads it (``u(_x) => ta.sma(_x, 3)``, a later ``s5 = ta.sma(close,
        5)``, ``u(s5)``) was computed inline in its reader's arguments and
        again in the prologue, advancing twice a bar.

        The order follows ``_security_ta_sites_reached``, a superset of the
        reads with no side effect: a phase none of whose variants reaches a
        later one keeps its order, and any other is sorted by that graph,
        whose every order respects the reads. Only where it has a cycle are
        the reads themselves learnt, by building each variant's arguments
        once with every side effect undone (``_security_prologue_reads``)."""
        keys = [(idx, variant["signature"]) for idx, variant in entries]
        if len(keys) < 2:
            return entries
        by_index: dict[int, list[tuple]] = {}
        for key in keys:
            by_index.setdefault(key[0], []).append(key)
        reach = {
            key: {
                other
                for reached in self._security_ta_sites_reached(
                    self.ctx.ta_call_sites[idx], variant.get("binding_stack", ())
                )
                for other in by_index.get(reached, ())
                if other != key
            }
            for (idx, variant), key in zip(entries, keys)
        }
        position = {key: n for n, key in enumerate(keys)}
        if not any(position[other] > position[key]
                   for key, others in reach.items() for other in others):
            return entries
        order = self._security_topological_order(keys, reach)
        if order is None:
            order = self._security_topological_order(
                keys,
                self._security_prologue_reads(
                    sec_id, entries, keys, ta_results, security_mutable_names
                ),
                keep_cycles=True,
            )
        by_key = dict(zip(keys, entries))
        return [by_key[key] for key in order]

    @staticmethod
    def _security_topological_order(keys: list, edges: dict, keep_cycles: bool = False):
        """``keys``, each after the keys ``edges`` gives it, stably; None on a
        cycle unless ``keep_cycles`` (a cycle then keeps its order)."""
        order: list = []
        state: dict = {}

        def visit(key) -> bool:
            if state.get(key) == 2:
                return True
            if state.get(key) == 1:
                return keep_cycles
            state[key] = 1
            for dep in keys:
                if dep in edges.get(key, ()) and not visit(dep):
                    return False
            state[key] = 2
            order.append(key)
            return True

        for key in keys:
            if not visit(key):
                return None
        return order

    def _security_prologue_reads(
        self,
        sec_id: int,
        entries: list[tuple[int, dict]],
        keys: list[tuple],
        ta_results: dict,
        security_mutable_names: set[str],
    ) -> dict[tuple, set]:
        """The phase's variants each variant's compute arguments read: its
        arguments built once, with every side effect undone
        (``_security_state_snapshot``) and every other variant standing in
        as computed, so no read of one raises before the reads after it are
        seen (``s5[1] + r``). Arguments that raise keep what they read."""
        reads: dict[tuple, set] = {}
        snapshot = self._security_state_snapshot()
        try:
            # These arguments are only inspected for TA dependencies. A
            # speculative read must not publish a sample to the evaluator.
            self._security_sample_lines = None
            self._security_scope_opener = None
            for (idx, variant), key in zip(entries, keys):
                self._security_ta_reads = set()
                computed = dict(ta_results)
                computed.update(
                    (other, f"_pf_prologue_{n}")
                    for n, other in enumerate(keys) if other != key
                )
                try:
                    self._security_ta_compute_args_for_site(
                        sec_id,
                        self.ctx.ta_call_sites[idx],
                        computed,
                        security_mutable_names,
                        variant.get("binding_stack", ()),
                        emitted_lines=[],
                    )
                except Exception as exc:  # noqa: BLE001 -- the real emission reports it
                    if getattr(exc, "limit", False):
                        raise
                reads[key] = self._security_ta_reads - {key}
        finally:
            self._security_state_restore(snapshot)
        return reads

    def _emit_security_evaluator(self, item: dict, lines: list[str]) -> None:
        """Emit one ``_eval_security_N`` method
        (``_emit_security_evaluator_body``), with the values of its long pure
        calls (``_security_share_pure_call``) computed where it opens."""
        if item.get("dead"):
            lines.append(
                f"    void _eval_security_{item['sec_id']}(const Bar&, bool) {{}}")
            return
        start = len(lines)
        self._security_loop_states[item["sec_id"]] = loops = {}
        self._security_open_samples[item["sec_id"]] = {}
        self._security_array_vars[item["sec_id"]] = array_vars = {}
        outer = (getattr(self, "_security_shared_calls", None),
                 getattr(self, "_security_shared_definitions", None),
                 getattr(self, "_security_shared_globals", None),
                 getattr(self, "_security_global_hist_pushes", None),
                 getattr(self, "_security_double_hist_nodes", set()),
                 getattr(self, "_security_array_values", None))
        self._security_shared_calls = {}
        self._security_shared_definitions = definitions = []
        self._security_shared_globals = {}
        # (series, type) -> requested value to commit if its read was skipped.
        self._security_global_hist_pushes = pushes = {}
        self._security_array_values = {}
        # This evaluator's global history reads lowered as doubles.
        self._security_double_hist_nodes = set()
        # open member -> evaluator-local (ran, dup). The same call text can
        # occur at several places even if it was lowered only once.
        outer_clocks = (getattr(self, "_security_call_clocks", None),
                        getattr(self, "_security_call_clock", None),
                        getattr(self, "_security_call_ta", None),
                        getattr(self, "_security_lazy_ta_indices", ()),
                        getattr(self, "_security_repeated_ta", None),
                        getattr(self, "_security_call_series", None),
                        getattr(self, "_security_sparse_children", None))
        self._security_call_clocks = clocks = {}
        self._security_call_clock = None
        self._security_call_ta = owned_ta = {}
        self._security_repeated_ta = {}
        self._security_call_series = {}
        # An argument can contain a wrapper of the stateful call. Index its
        # first written call in each caller scope, independently of its name.
        self._security_sparse_children = children = {}
        for path in self._security_sparse_call_paths.get(item["sec_id"], ()):
            for depth, site in enumerate(path):
                children.setdefault(path[:depth], set()).add(site)
        outer_arg_sec = self._security_arg_history_sec
        outer_opened_arguments = getattr(self, "_security_opened_arguments", None)
        outer_arg_values = self._security_arg_call_values
        outer_arg_globals = self._security_arg_globals
        outer_arg_global_values = self._security_arg_global_values
        outer_sample_lines = getattr(self, "_security_sample_lines", None)
        outer_scope_opener = getattr(self, "_security_scope_opener", None)
        outer_sampling_globals = getattr(self, "_security_sampling_bound_globals", None)
        outer_lines_above = getattr(self, "_active_security_lines_above", {})
        self._security_sample_lines = lines
        self._security_scope_opener = None
        self._security_sampling_bound_globals = set()
        self._security_arg_history_sec = item["sec_id"]
        self._active_security_lines_above = (
            self._security_eval_info[item["sec_id"]].get("lines_above") or {})
        self._security_arg_call_values = {}
        # (path of the written call, parameter) -> the local that holds its
        # argument where the evaluator opens (``_security_open_ta_arguments``).
        self._security_opened_arguments = {}
        inventory = self._security_arg_inventory.get(item["sec_id"], {})
        self._security_arg_globals = {
            node.name: node
            for call_id, _parameter in self._security_arg_histories.get(item["sec_id"], {})
            for node in inventory[call_id].globals
        }
        self._security_arg_global_values = {}
        try:
            self._security_check_array_copies(
                item["sec_id"], self._emit_security_evaluator_body(item, lines))
        finally:
            self._security_arg_history_sec = outer_arg_sec
            self._active_security_lines_above = outer_lines_above
            self._security_arg_call_values = outer_arg_values
            self._security_opened_arguments = outer_opened_arguments
            self._security_arg_globals = outer_arg_globals
            self._security_arg_global_values = outer_arg_global_values
            self._security_sample_lines = outer_sample_lines
            self._security_scope_opener = outer_scope_opener
            self._security_sampling_bound_globals = outer_sampling_globals
            (self._security_shared_calls, self._security_shared_definitions,
             self._security_shared_globals, self._security_global_hist_pushes,
             self._security_double_hist_nodes, self._security_array_values) = outer
            (self._security_call_clocks, self._security_call_clock,
             self._security_call_ta, self._security_lazy_ta_indices, self._security_repeated_ta,
             self._security_call_series, self._security_sparse_children) = outer_clocks
        if clocks or loops:
            # Each call prelude marks its place exactly once. Count the
            # finished statements, including copies of a shared expression
            # and excluding quoted Pine text. A single place in a loop is
            # still one place, however many times the loop executes it.
            body = cpp_code_only("\n".join(definitions + lines[start:]))
            reaches = Counter(re.findall(
                r"\b(_sec\d+_(?:call|loop)_ran_\d+)\s*=\s*true\s*;", body))
            for state, (ran, _saved) in loops.items():
                if reaches[ran] > 1:
                    # Each of the places would step the one state.
                    via = ("a helper call that each bar evaluates twice", item["expr_node"])
                    if "_security_helper_series_" in state:
                        self._security_refuse_in_loop(
                            item["expr_node"], "a user function call", via)
                    self._security_refuse_in_loop(item["expr_node"], "a TA call", via)
            definitions = [
                f"        bool {ran} = false; constexpr bool {dup} = "
                f"{'true' if reaches[ran] > 1 else 'false'};"
                for ran, dup in clocks.values()] + [
                f"        bool {ran} = false;" for ran, _saved in loops.values()] + definitions
        # A nested TA can be skipped even when the enclosing call ran.
        # Close only the slots actually reached in the final evaluation.
        complete = self._security_history_complete(item["sec_id"])
        commits = [f"        if ({ran}) {open_} = !{complete};"
                   for open_, (ran, _dup) in clocks.items()]
        for variant in owned_ta.values():
            member = variant["member_name"]
            commits.append(f"        if ({member}_sample) {member}_open = !{complete};")
        commits.extend(f"        if ({ran} && {complete}) {saved}.reset();"
                       for ran, saved in loops.values())
        if array_vars:
            # The optional records first reach, distinct from a reached na ID.
            definitions = [
                f"        std::optional<{cpp_type}> {saved}_now;"
                for saved, (cpp_type, _varip) in array_vars.items()
            ] + definitions
            for saved, (_cpp_type, varip) in array_vars.items():
                guard = "" if varip else f"{complete} && "
                commits.append(
                    f"        if ({guard}{saved}_now) {saved}.emplace({saved}_now->detached());")
        if pushes:
            # Commit after all reads have seen the previous requested bar.
            commits.extend(
                [f"        if ({complete}) {{"]
                + [(f"            if ({hist}_set) {hist}.push({hist}_next);"
                    if fallback is None else
                    f"            {hist}.push({hist}_set ? {hist}_next : ({fallback}));")
                   for (hist, _cpp_t), fallback in pushes.items()]
                + ["        }"])
            definitions = [
                f"        {cpp_t} {hist}_next = na<{cpp_t}>(); bool {hist}_set = false;"
                for hist, cpp_t in pushes] + definitions
        if commits:
            close = max(i for i in range(start, len(lines)) if lines[i] == "    }")
            lines[close:close] = commits
        if places := self._random_streams.get(item["sec_id"]):
            # A requested bar that is worked out again draws its numbers again.
            streams = self._random_streams_member(item["sec_id"])
            definitions = [
                f"        if (security_series_slot_is_new({item['sec_id']})) {streams}_saved.reset();",
                f"        if ({streams}_saved) {streams} = *{streams}_saved;",
                f"        else if (!{complete}) {streams}_saved = {streams};",
                *(f"        std::optional<double> _sec{item['sec_id']}_drawn_{index};"
                  for index, _place, held, _node in places.values() if held),
            ] + definitions
        if self._arrays_have_names:
            # Names that share an array here part when the requested bar ends.
            definitions = [f"        {self._array_bar_cpp} _pf_array_bar;"] + definitions
        opened = start + len(self._security_evaluator_opening(item["sec_id"]))
        lines[opened:opened] = definitions

    def _security_share_pure_call(self, sec_id: int, text: str) -> str:
        """What a pure call (``_security_shared_call_key``) reads, at this
        reach and at every later one with the same arguments: the text it
        inlined, or, once that text is ``_SECURITY_SHARED_CALL_MIN_CHARS``
        long, ``_pf_shared_<N>_<k>``, its value computed where the evaluator
        opens. The text reads only the requested bar, literals and earlier
        such values, and evaluates nothing else: computed once, eagerly, it
        is the value every reach would compute. A diamond of helpers
        (``f1(x) => f0(x) + f0(x)``, ``f2(x) => f1(x) + f1(x)``, ...) inlined
        its leaf once per path, doubling the payload per level."""
        if len(text) < _SECURITY_SHARED_CALL_MIN_CHARS:
            return text
        name = self._security_shared_name(sec_id)
        self._security_shared_definitions.append(f"        const auto {name} = {text};")
        return name

    def _security_shared_name(self, sec_id: int) -> str:
        """The next name of a value the evaluator works out once: one where it
        opens, or an array (``_security_array_value``)."""
        return (f"_pf_shared_{sec_id}_"
                f"{len(self._security_shared_definitions) + len(self._security_array_values)}")

    def _emit_security_evaluator_body(self, item: dict, lines: list[str]) -> set[int]:
        """Emit one ``_eval_security_N`` method. Returns what
        ``_emit_security_rebinds`` does."""
        sec_id = item["sec_id"]
        expr_node = item["expr_node"]
        self._security_require_value(expr_node)
        info = self._security_eval_info[sec_id]
        if any(self._security_copies_array(name) for name in info.get("mutable_globals", ())):
            # The copy of an array needs the requested bar: report what stopped
            # it there.
            self._security_loop_keeps_state = True
        if not self._security_requested_calls:
            # No copy of an array follows on the chart's bar. Its lines can be
            # what the requested bar did not take, so they are not tried again.
            self._security_check_array_copies(sec_id, set())
            info = self._security_info_without_methods(info)
        elif self._security_refused_calls:
            info = self._security_info_without_methods(info, self._security_refused_calls)
        ta_indices = info.get("ta_indices") or []
        security_mutable_names = set(info.get("mutable_globals", []))
        # A variant a multi-statement helper computes where it is inlined.
        inline_helper_ta_keys = set(info.get("inline_helper_ta_indices", []))
        lazy_ta_keys = self._security_lazy_ta_keys(sec_id, expr_node, info)
        self._security_lazy_ta_indices = {idx for idx, _ in lazy_ta_keys}

        def prologue_variants(idx: int) -> list[dict]:
            return [
                variant for variant in (info.get("ta_variants") or {}).get(idx, [])
                if (idx, variant["signature"]) not in inline_helper_ta_keys
            ]

        lines.extend(self._security_evaluator_opening(sec_id))
        if sec_id in self._security_bar_index_secs:
            member = self._security_bar_index_member(sec_id)
            if self._security_foreign(sec_id):
                # Another symbol's context answers its own bar_index
                # (the foreign feed's bars handed over so far). A symbol
                # string equal to the chart's registers on the chart, where
                # the requested bars count.
                lines.append(f"        if (foreign_context_ != nullptr) {member} = pine_bar_index();")
                lines.append("        else")
            lines.append(f"        if (security_series_slot_is_new({sec_id})) ++{member};")
        if self._security_foreign(sec_id):
            lines.append("        _PFForeignEmaSeeding _pf_ema_seeding;")

        ta_results = {}
        pre_rebind_ta_indices: list[int] = []
        post_rebind_ta_indices: list[int] = []
        for idx in ta_indices:
            variants = prologue_variants(idx)
            if not variants:
                continue
            site = self.ctx.ta_call_sites[idx]
            depends_on_mutables = False
            for variant in variants:
                helper_binding_stack = variant.get("binding_stack", ())
                if self._security_ta_ctor_depends_on_mutables(
                        sec_id, site, security_mutable_names, variant):
                    later = self._security_later_lengths.get(
                        (sec_id, id(site), variant["signature"]))
                    if self._ta_security_plan(sec_id, site, helper_binding_stack) is not None:
                        # A per-call length can read the rebound value.
                        depends_on_mutables = True
                    elif later:
                        # The constructor would take what a later line writes.
                        self._refuse_requested_length(site, *next(iter(later.items())))
                if self._security_ta_depends_on_mutables(
                    site,
                    security_mutable_names,
                    helper_binding_stack,
                ):
                    depends_on_mutables = True
            if depends_on_mutables:
                post_rebind_ta_indices.append(idx)
            else:
                pre_rebind_ta_indices.append(idx)
        # These are computed behind the lines that write what they read. One
        # that such a line reads itself, on every bar, would take a sample there
        # too. Only the script's own lines have it at its place
        # (``_needs_requested_lines``).
        behind = {(idx, variant["signature"]) for idx in post_rebind_ta_indices
                  for variant in prologue_variants(idx)} - lazy_ta_keys.keys()
        if any((idx, signature) in behind
               for stmt in self._security_relevant_top_level_stmts(
                   info.get("mutable_globals") or [], info.get("lines_above") or {})
               for idx, read in self._collect_security_ta_binding_stacks(
                   stmt, set(self._global_mutable_infos)).items()
               for signature in read):
            self._security_eval_info[sec_id]["misses_a_line"] = True
        # The same goes for one that would run on other bars than in the script.
        ahead = {(idx, variant["signature"]) for idx in ta_indices
                 for variant in prologue_variants(idx)
                 if not self._security_call_owns_ta(sec_id, variant)} - lazy_ta_keys.keys()
        if self._security_moves_an_indicator(sec_id, expr_node, info, ahead):
            self._security_eval_info[sec_id]["misses_a_line"] = True

        def register_sample(samples, idx, variant):
            samples[idx, variant["signature"]] = variant
            site = self.ctx.ta_call_sites[idx]
            # Keep the kernel result type (including a missing int held as
            # a double); tuple and array results are values too.
            cpp_t = self._ta_return_type(site)
            if not site.returns_tuple:
                inferred = self._infer_cpp_type_for_security_elem(site.node)
                if inferred == "bool" or inferred.startswith("std::vector<"):
                    cpp_t = inferred
            note_list(self, site.node, cpp_t, 11, ("sample", idx))  # pivot levels
            self._security_shared_definitions.append(
                f"        std::optional<{cpp_t}> {variant['member_name']}_sample;")

        for idx, variant in self._security_inline_ta_variants(info):
            if self._security_call_owns_ta(sec_id, variant):
                register_sample(self._security_call_ta, idx, variant)

        # A site reading a replayed variable can itself occur in a replay.
        # Declare its storage before either prologue phase; only the first
        # executed read, with all its arguments in scope, fills it.
        for idx in ta_indices:
            if idx not in self._security_lazy_ta_indices:
                continue
            for variant in prologue_variants(idx):
                reach = lazy_ta_keys.get((idx, variant["signature"]))
                if reach is not None and reach.repeated:
                    register_sample(self._security_repeated_ta, idx, variant)

        def emit_security_ta(indices: list[int]) -> None:
            # Leave lazy sites inside their branch, including conditional
            # writes emitted by _emit_security_rebinds.
            entries = [
                (idx, variant)
                for idx in indices
                for variant in prologue_variants(idx)
                if (idx, variant["signature"]) not in lazy_ta_keys
            ]
            for idx, variant in self._security_prologue_order(
                sec_id, entries, ta_results, security_mutable_names,
            ):
                if self._security_call_owns_ta(sec_id, variant):
                    # Retain dependency order but sample where the helper
                    # runs, with its argument history in scope. Reaches of
                    # the same written variant share this evaluator local.
                    register_sample(self._security_call_ta, idx, variant)
                    continue
                self._security_open_ta_arguments(
                    sec_id, self.ctx.ta_call_sites[idx], variant.get("binding_stack", ()),
                    ta_results, security_mutable_names, lines)
                self._emit_security_prologue_ta(
                    sec_id, idx, variant, ta_results, security_mutable_names, lines,
                )

        emit_security_ta(pre_rebind_ta_indices)

        followed = self._emit_security_rebinds(
            sec_id, info, lines, ta_results, indent=2, emitted_lines=lines)
        emit_security_ta(post_rebind_ta_indices)
        if self._security_chart_read is not None or self._security_call_on_chart:
            # A variable or an indicator can bring what one of these lines read
            # on the chart's bar into an array. One that is made on every bar
            # can do without a copy, so it gets none.
            followed.difference_update(
                id(node) for node in self._security_array_changes()
                if node.name in self.ctx.global_expr_map)
        needed_tuples = self._security_needed_global_tuples(expr_node)
        for declaration in self.ctx.ast.body:
            if isinstance(declaration, TupleAssign) and id(declaration) in needed_tuples:
                target = next((name for name in declaration.names if name != "_"), None)
                if target is not None:
                    self._security_global_tuple_element(
                        sec_id, target, ta_results, set(), security_mutable_names, lines,
                    )
        # Tuple slots and globals supplied as series arguments are sampled on
        # every requested bar, even if a helper reads them only in one arm.
        for (sid, _node_id), meta in self._security_expr_hist_by_node.items():
            obj = meta.get("object")
            if (sid != sec_id or not isinstance(obj, Identifier)
                    or not (meta.get("tuple_global") or meta.get("bound_global"))):
                continue
            value = self._security_history_sample(
                sec_id, meta, ta_results, security_mutable_names, lines,
            )
            hist, cpp_t = meta["name"], meta["type"]
            self._security_global_hist_pushes.setdefault((hist, cpp_t), None)
            lines.append(
                f"        if ({self._security_history_complete(sec_id)}) "
                f"{{ {hist}_next = {value}; {hist}_set = true; }}"
            )
        # A global is an unconditional statement of the requested context,
        # even when the payload reads it only in an untaken selection arm.
        # Its sampled dependencies keep declaration order and one value.
        for stmt in self.ctx.ast.body:
            if isinstance(stmt, VarDecl) and stmt.name in self._security_arg_globals:
                self._build_security_expr(
                    sec_id, self._security_arg_globals[stmt.name], None, ta_results,
                    security_mutable_names=security_mutable_names, emitted_lines=lines)
        returns_tuple = item.get("returns_tuple", False)
        tuple_size = item.get("tuple_size", 0)
        if (
            returns_tuple
            and tuple_size
            and tuple_size > 0
            and isinstance(expr_node, TupleLiteral)
            and not item.get("is_lower_tf_array")
        ):
            # A tuple body destructures into per-element scalar members
            # ``_req_sec_{sec_id}_{i}`` (declared in ``base.py`` and reset in
            # ``clear_security``). Assign each element individually rather
            # than building the whole ``TupleLiteral`` (which lowers to an
            # ``std::make_tuple(...)`` against the non-existent aggregate
            # member ``_req_sec_{sec_id}``).
            for i, el in enumerate(expr_node.elements):
                el_cpp = self._build_security_expr(
                    sec_id,
                    el,
                    None,
                    ta_results,
                    security_mutable_names=security_mutable_names,
                    emitted_lines=lines,
                )
                elem_t = self._request_part_cpp_type(item, i)
                epoch = self._security_tuple_epoch_element(item, i)
                if epoch or elem_t in ("int", "int64_t"):
                    el_cpp = self._index_int_in_slot(el, el_cpp)
                if epoch:
                    el_cpp = na_preserving_int_cast(el_cpp, "int64_t")
                elif elem_t == "int" and self._security_holds_doubles(item):
                    # Held as a double (base.py): the integer's na stays na.
                    el_cpp = ("[](auto _pf_v) { return is_na(_pf_v) ? na<double>() "
                              f": static_cast<double>(_pf_v); }}({el_cpp})")
                elif elem_t in NA_PRESERVING_INT_TYPES and (
                        self._index_int_widths
                        or self._security_emits_double(el, ())
                        or any(self._security_reads_double_history(sub)
                               for sub, _depth in iter_ast_nodes(el))):
                    # A value written as a double, one that can be infinite
                    # among them, narrows na-preserving into the integer
                    # element (quirk 9).
                    el_cpp = na_preserving_int_cast(el_cpp, elem_t)
                elif elem_t in NA_PRESERVING_INT_TYPES:
                    el_cpp = self._security_local_value(el_cpp, el, elem_t, ())
                elif elem_t == "double":
                    el_cpp = self._security_float_cpp(el_cpp, el)
                elif elem_t == "bool" and self._security_emits_double(el, ()):
                    # One that is written as a number can be na, which is false.
                    el_cpp = pine_truth_cast(el_cpp)
                el_cpp = self._request_part_given(sec_id, i, el_cpp)
                lines.append(f"        _req_sec_{sec_id}_{i} = {el_cpp};")
            self._emit_security_ohlc_hist_pushes(sec_id, lines)
            self._emit_security_ta_hist_pushes(sec_id, info, ta_results, lines)
            lines.append("    }")
            lines.append("")
            return followed
        expr_cpp = self._build_security_expr(
            sec_id,
            expr_node,
            None,
            ta_results,
            security_mutable_names=security_mutable_names,
            emitted_lines=lines,
        )
        if item.get("is_lower_tf_array"):
            # Evaluate on every delivered bar. Only publish elements whose
            # opens belong to this chart interval.
            foreign = self._security_foreign(sec_id)
            publish = []
            if returns_tuple:
                # Evaluate the tuple once per intrabar, then distribute its
                # elements to arrays of their own types. A stateful helper
                # must not run once for every destructured element.
                temp = f"_pf_lower_tuple_{sec_id}"
                lines.append(f"        const auto {temp} = {expr_cpp};")
                publish.append(
                    f"        if (security_lower_tf_sub_bar_index({sec_id}) == 0) "
                    f"{{ {self._lower_tf_clear_cpp(item)} }}"
                )
                fields = self._security_tuple_value_fields(expr_node, None) or ()
                kinds = item["tuple_element_types"]
                for index, ctype in enumerate(self._lower_tf_tuple_cpp_types(kinds)):
                    value = (
                        f"{temp}.{fields[index]}" if index < len(fields)
                        else f"std::get<{index}>({temp})"
                    )
                    if ctype in ("int", "int64_t"):
                        value = na_preserving_int_cast(value, ctype)
                    elif ctype == "double":
                        value = self._coerce_double_slot(value, None)
                    elif ctype == "bool":
                        # One that is held as a number can be na, which is false.
                        value = self._coerce_bool_expr(
                            value, expr_node.elements[index]
                            if isinstance(expr_node, TupleLiteral) else expr_node)
                    target = f"std::get<{index}>(_req_sec_lower_tf_{sec_id})"
                    publish.append(
                        f"        {target}.push_back({list_room(f'{target}.size()')}{value});"
                    )
            else:
                # Match the accumulator's element type before adapting its value.
                # An integer sentinel must not pass through a floating NaN.
                ctype = self._lower_tf_element_cpp_type(expr_node, item["result_type"])
                if ctype == "double":
                    expr_cpp = self._security_float_cpp(expr_cpp, expr_node)
                elif item["result_type"] == PineType.COLOR:
                    # Written na, one is a double beside a color.
                    expr_cpp = na_preserving_int_cast(expr_cpp, ctype)
                elif self._lower_tf_storage_cpp_type(expr_node, item["result_type"]) == "double":
                    expr_cpp = self._coerce_double_slot(expr_cpp, None)
                elif ctype in ("int", "int64_t"):
                    expr_cpp = self._index_int_in_slot(expr_node, expr_cpp)
                    expr_cpp = (
                        self._coerce_int_slot(expr_cpp, expr_node, ctype, value_is_double=True)
                        if self._index_int_widths
                        else self._security_local_value(expr_cpp, expr_node, ctype, ()))
                elif ctype == "bool":
                    expr_cpp = self._coerce_bool_expr(expr_cpp, expr_node)
                if foreign:
                    lines.append(f"        const auto _pf_lower_value_{sec_id} = {expr_cpp};")
                    expr_cpp = f"_pf_lower_value_{sec_id}"
                publish.append(
                    f"        if (security_lower_tf_sub_bar_index({sec_id}) == 0)"
                    f" _req_sec_lower_tf_{sec_id}.clear();"
                )
                room = list_room(f"_req_sec_lower_tf_{sec_id}.size()")
                publish.append(f"        _req_sec_lower_tf_{sec_id}.push_back({room}{expr_cpp});")
            if foreign:
                lines.append("        if (is_complete) {")
                lines.extend("    " + statement for statement in publish)
                lines.append("        }")
            else:
                lines.extend(publish)
        else:
            if returns_tuple and tuple_size:
                fields = (self._security_tuple_value_fields(expr_node, None)
                          if self._get_ta_site(expr_node) is None else None)
                if fields:
                    # A function that ends in a ``ta.*`` tuple gives its record.
                    parts = ", ".join(f"_pf_raw.{field}" for field in fields)
                    expr_cpp = (f"([&]() {{ const auto _pf_raw = {expr_cpp}; "
                                f"return std::make_tuple({parts}); }}())")
                # A number of the tuple is held as a float. Written na, a color
                # is a double too, and so is a bool of the bar before.
                expr_cpp = self._tuple_held_as(expr_cpp, [
                    cpp_type if cpp_type in ("int64_t", "bool") else None
                    for cpp_type in self._security_tuple_element_cpp_types(
                        tuple_size, item.get("tuple_element_types", ()))])
            elif (sec_id, 0) in self._request_part_cpp_types:
                expr_cpp = self._request_part_given(sec_id, 0, expr_cpp)
            elif item["result_type"] == PineType.COLOR:
                expr_cpp = na_preserving_int_cast(expr_cpp, "int64_t")
            else:
                expr_cpp = self._security_float_cpp(expr_cpp, expr_node)
            lines.append(f"        _req_sec_{sec_id} = {expr_cpp};")
        self._emit_security_ohlc_hist_pushes(sec_id, lines)
        self._emit_security_ta_hist_pushes(sec_id, info, ta_results, lines)
        lines.append("    }")
        lines.append("")
        return followed

    def _refuse_security_reference_history(self, item: dict) -> None:
        """A request.security expression that reads the history of an
        object or drawing reference, itself or in a function or method it
        calls. TradingView evaluates it on the requested bars, where the
        variable holds the objects of that timeframe's bars; PineForge keeps
        such a history on the chart's bars only, and the payload read the
        chart's (it never compiled before: the history was a
        ``Series<double>``). Refused."""
        pending = [item["expr_node"]]
        seen: set[str] = set()
        while pending:
            for node, _depth in iter_ast_nodes(pending.pop()):
                if isinstance(node, Subscript):
                    receiver = node.object
                    kind = (self._series_handle_type_name(receiver.name)
                            if isinstance(receiver, Identifier) else None)
                    if kind is None:
                        spec = self._type_spec_from_expr(receiver)
                        if (spec is not None and spec.kind == "udt"
                                and (spec.name in DRAWING_TYPE_TO_CPP
                                     or spec.name in self._udt_defs)):
                            kind = spec.name
                    if kind is not None:
                        self._codegen_error(
                            node,
                            f"History of a {kind} reference inside a "
                            "request.security expression is not supported in "
                            "PineForge: TradingView reads the references the "
                            "variable held on the requested timeframe's bars, "
                            "which PineForge does not keep.",
                            hint="Request the field values the expression "
                                 "needs (request.security(..., obj.field)) "
                                 "and read their history on the chart.",
                        )
                if not isinstance(node, FuncCall):
                    continue
                func_name, namespace = self._resolve_callee(node.callee)
                keys = []
                if namespace is None and func_name in self._func_info_map:
                    keys.append(func_name)
                if isinstance(node.callee, MemberAccess):
                    keys.extend(key for key in self._func_info_map
                                if key.endswith(f".{node.callee.member}"))
                for key in keys:
                    body = getattr(self._func_info_map[key], "node", None)
                    if key not in seen and body is not None:
                        seen.add(key)
                        pending.append(body)

    def _emit_candle_requirements(self, lines: list[str]) -> None:
        """What a read of Heikin-Ashi candles asks first
        (``_security_by_candles``): the run stops where there are none. An
        expression that reads something on the chart's bar can't have them,
        which its evaluators have settled by now, and neither can a feed. A
        symbol without a feed stops the run where the value is read. A request
        that is opened with its symbol asks there (``_runtime_security_symbol``)."""
        for plain in self._security_calls:
            beside = plain.get("heikinashi_stream")
            if (beside is None or plain.get("series_tf_extra")
                    or plain.get("foreign") and plain.get("runtime_context")):
                continue
            stops = ""
            if any(info["beside_plain"] == beside and info.get("reads_chart")
                   for info in self._security_eval_info):
                stops = self._candles_stop(
                    plain, "run this expression only on the chart's plain candles, "
                           "and the id asks for Heikin-Ashi candles") + "; "
            elif self._security_foreign(plain["sec_id"]):
                stops = (f"if (_pf_sec_missing_{beside} && !_pf_sec_missing_{plain['sec_id']}) "
                         + self._candles_stop(plain, _OTHER_SYMBOL_CANDLES) + "; ")
            lines.append(f"    void _sec{beside}_require_candles() {{ {stops}}}")

    def _warn_of_the_strategy(self) -> None:
        """Report what a request can only have from the chart: each value of the
        strategy in all that runs for the request (request_sources.py), and each
        order in a function that it calls, which places nothing there."""
        sources = RequestSources(ScriptIndex(self.ctx.ast, self.ctx.method_call_bindings))
        said: set[tuple] = set()
        for item in self._security_calls:
            if item.get("dead") or item.get("beside_plain") or not item.get("request"):
                continue
            payload = authored_payload(item)
            file, line, _col = item["request"]
            if self._budget is not None:
                self._budget.check(payload.loc, Phase.CODEGEN)
            place = sources.places.get(id(item["expr_node"]))
            found = sources.of_the_strategy(
                payload, len(self.ctx.ast.body) if place is None else place)
            told = [entry for entry in found if not entry[2]]
            if item["sec_id"] in self._requested_runs:
                # The chart places the orders of the statements above itself.
                told += [entry for entry in sources.of_the_strategy(payload, None) if entry[2]]
            for node, name, order in sorted(
                    told, key=lambda entry: request_key(name_span(entry[0]))):
                at = name_span(node)
                key = (file, line, request_key(at), name)
                if key in said:
                    continue
                said.add(key)
                if order:
                    self._codegen_warning(
                        at, f"request.security on line {line} leads to '{name}', which has no "
                            "effect there: only the chart places orders.")
                else:
                    self._codegen_warning(
                        at, f"request.security on line {line} reads '{name}' on the chart's bar: "
                            "only the chart knows it.")

    @staticmethod
    def _candles_stop(item: dict, why: str) -> str:
        """The stop of a request whose id asks for Heikin-Ashi candles that
        are not there."""
        loc = item["expr_node"].loc
        name = "security_lower_tf" if item.get("is_lower_tf_array") else "security"
        return (f'_PF_UNSUPPORTED_STOP("chart_heikinashi_request", {loc.line if loc else 1}, '
                f'"request.{name}: PineForge can {why}")')

    def _emit_security_evaluators(self, lines: list[str]) -> None:
        """Emit _eval_security_N() methods and evaluate_security() dispatch."""
        if not self._security_calls:
            return

        for item in self._security_calls:
            if not item.get("dead"):
                self._refuse_security_reference_history(item)
        self._read_requested_functions(lines)
        written = []
        for item in self._security_calls:
            start, said = len(lines), len(self.ctx.diagnostics)
            if item.get("runtime_context"):
                self._emit_runtime_security_evaluator(item, lines)
            else:
                self._emit_security_evaluator_requested(item, lines)
            if not item.get("dead"):
                # The evaluator is the first function, on one line if it is empty.
                closed = next((index for index in range(start, len(lines))
                               if lines[index] == "    }"), start)
                written.append((item, lines[start:closed + 1], len(self.ctx.diagnostics) > said))
            if item.get("beside_plain"):
                # The request beside it has warned of the same.
                del self.ctx.diagnostics[said:]
        self._settle_requested_runs(lines, written)
        self._warn_of_the_strategy()
        self._emit_candle_requirements(lines)
        if any("_pf_recorded_by_close(" in line for line in lines):
            lines.extend(_RECORDED_BY_CLOSE)

        # Dispatch method. Security evaluators fire BEFORE on_bar, so we also
        # gate a TA reset here: whichever path fires first (evaluate_security
        # on the bar the HTF aggregator first completes, or on_bar on bar 0)
        # will run the reset and set _ta_initialized_. This makes sure security
        # TA objects use runtime-resolved ctor args on their very first compute.
        lines.append("    void evaluate_security(int sec_id, const Bar& bar, bool is_complete) override {")
        self._emit_ta_runtime_reset(lines, indent=2)
        lines.append("        switch (sec_id) {")
        for item in self._security_calls:
            if item.get("runtime_context"):
                continue
            sec_id = item["sec_id"]
            lines.append(f"            case {sec_id}: _eval_security_{sec_id}("
                         f"{self._security_requested_bar(sec_id)}, is_complete); break;")
        lines.append("        }")
        lines.append("    }")

        # A gap clears only the chart publication. The next requested bar
        # still follows the last completed one, whichever feed delivered it.
        # prepare_script_run resets the history members for a new run.
        lines.append("    void clear_security(int sec_id) override {")
        lines.append("        switch (sec_id) {")
        for item in self._security_calls:
            sec_id = item["sec_id"]
            expr_node = item["expr_node"]
            returns_tuple = item.get("returns_tuple", False)
            tuple_size = item.get("tuple_size", 0)
            whole = None if returns_tuple else self._request_part_cpp_types.get((sec_id, 0))
            if whole is not None:
                # As for a part of a tuple: an array is emptied, any other is na.
                cleared = (".clear()" if whole.startswith("std::vector<")
                           else f" = {self._default_for_type(whole)}")
                lines.append(f"            case {sec_id}: _req_sec_{sec_id}{cleared}; break;")
                continue
            if item.get("foreign"):
                # Foreign results have their own storage types for missing values.
                self._emit_foreign_security_clear(item, lines)
                continue
            if item.get("is_lower_tf_array"):
                # The accumulator is reset on each sub-bar 0 inside the
                # eval method itself, so ``clear_security`` only needs to
                # forget the previous chart bar's contents (e.g. when
                # gaps mode flushes between completions). Clearing the
                # vector is the right fallback.
                lines.append(f"            case {sec_id}:")
                lines.append(f"                {self._lower_tf_clear_cpp(item)}")
                lines.append("                break;")
                continue
            if returns_tuple and tuple_size and tuple_size > 0 and isinstance(expr_node, TupleLiteral):
                lines.append(f"            case {sec_id}:")
                for i in range(len(expr_node.elements)):
                    ctype = self._request_part_cpp_type(item, i)
                    if ctype == "double":
                        lines.append(f"                _req_sec_{sec_id}_{i} = na<double>();")
                    elif ctype == "bool":
                        lines.append(f"                _req_sec_{sec_id}_{i} = false;")
                    elif ctype in NA_PRESERVING_INT_TYPES:
                        lines.append(f"                _req_sec_{sec_id}_{i} = na<{ctype}>();")
                    elif ctype == "std::string":
                        lines.append(f'                _req_sec_{sec_id}_{i} = std::string("");')
                    elif ctype.startswith("std::vector<"):
                        lines.append(f"                _req_sec_{sec_id}_{i}.clear();")
                    else:
                        lines.append(f"                _req_sec_{sec_id}_{i} = "
                                     f"{self._default_for_type(ctype)};")
                lines.append("                break;")
            elif returns_tuple and tuple_size and tuple_size > 0:
                site = self._get_ta_site(expr_node)
                ctype = (
                    self._ta_return_type(site) if site is not None
                    else self._security_helper_tuple_cpp_type(
                        tuple_size,
                        item.get("tuple_element_types", ()),
                    )
                )
                lines.append(f"            case {sec_id}:")
                lines.append(
                    f"                _req_sec_{sec_id} = "
                    f"{self._security_tuple_result_default(ctype, tuple_size, item.get('tuple_element_types', ()))};"
                )
                lines.append("                break;")
            else:
                na_cpp = requested_value(item["result_type"]).missing
                lines.append(f"            case {sec_id}: _req_sec_{sec_id} = {na_cpp}; break;")
        lines.append("        }")
        lines.append("    }")

    def _emit_foreign_security_clear(self, item: dict, lines: list[str]) -> None:
        """``clear_security`` of another symbol's site: the engine calls it
        under gaps_on on a chart bar the feed handed nothing, so the value
        reads na there. The requested context's own history (``close[1]``,
        ``ta.*``) is that symbol's and carries on at its next bar."""
        sec_id = item["sec_id"]
        expr_node = item["expr_node"]
        returns_tuple = item.get("returns_tuple", False)
        tuple_size = item.get("tuple_size", 0)
        lines.append(f"            case {sec_id}:")
        if item.get("is_lower_tf_array"):
            lines.append(f"                {self._lower_tf_clear_cpp(item)}")
        elif returns_tuple and tuple_size and tuple_size > 0 and isinstance(expr_node, TupleLiteral):
            for i in range(len(expr_node.elements)):
                ctype = self._request_part_cpp_type(item, i)
                value = {
                    "double": "na<double>()",
                    "bool": "false",
                    "int": f"na<{'double' if self._security_holds_doubles(item) else 'int'}>()",
                    "int64_t": "na<int64_t>()",
                    "std::string": 'std::string("")',
                }.get(ctype)
                if ctype.startswith("std::vector<"):
                    lines.append(f"                _req_sec_{sec_id}_{i}.clear();")
                else:
                    lines.append(f"                _req_sec_{sec_id}_{i} = "
                                 f"{value or self._default_for_type(ctype)};")
        elif returns_tuple and tuple_size and tuple_size > 0:
            site = self._get_ta_site(expr_node)
            ctype = (
                self._ta_return_type(site) if site is not None
                else self._security_helper_tuple_cpp_type(
                    tuple_size, item.get("tuple_element_types", ()))
            )
            default = self._security_tuple_result_default(
                ctype, tuple_size, item.get("tuple_element_types", ()))
            lines.append(f"                _req_sec_{sec_id} = {default};")
        else:
            na_cpp = requested_value(item["result_type"]).missing
            lines.append(f"                _req_sec_{sec_id} = {na_cpp};")
        lines.append("                break;")

    def _security_array_operands(self, node, bindings) -> list | None:
        """What a built-in that makes or reads an array, a matrix or a map is
        given (``_SECURITY_COLLECTION_VALUES``), or a request that is looked up
        (``_security_looks_up``). Each value stands for itself, as an
        operator's operands do, and is worked out on the requested bar.
        None for every other call, for one on a collection the evaluator does
        not make (``_security_keeps_array``), and for one given something it
        could not work out."""
        if (not isinstance(node, FuncCall) or not isinstance(node.callee, MemberAccess)
                or self._security_user_call_site(node)
                or id(node) in self._security_refused_calls):
            return None
        if self._security_looks_up(node):
            return [*node.args, *node.kwargs.values()]
        if self._security_copies_array(written_array(node)):
            # A line that changes an array the evaluator keeps a copy of.
            values = [*node.args, *node.kwargs.values()]
            if ValueBindings.namespace_name(node.callee.object) != "array":
                values.append(node.callee.object)
            if not any(self._security_keeps_array(value, bindings) for value in values):
                return values
        callee = node.callee
        operands = [*node.args, *node.kwargs.values()]
        kind = ValueBindings.namespace_name(callee.object)
        if kind not in _SECURITY_COLLECTION_VALUES:
            spec = self._security_in(bindings, self._type_spec_from_expr, callee.object)
            kind = spec.kind if spec is not None else None
            operands.append(callee.object)
        if (callee.member not in _SECURITY_COLLECTION_VALUES.get(kind, ())
                or any(self._security_keeps_array(value, bindings) for value in operands)):
            return None
        return operands

    def _security_keeps_array(self, value, bindings) -> bool:
        """Whether ``value`` is an array, a matrix or a map the evaluator does
        not make: one of the script that other lines write, or one in a field.
        A matrix or a map of the script is always the script's. What reads it
        reads the script's own. A parameter is what it was given."""
        if isinstance(value, Ternary):
            return any(self._security_keeps_array(arm, bindings)
                       for arm in (value.true_val, value.false_val))
        annotation = history_annotation(value)
        if annotation is not None:
            # The evaluator has the past of an array only if it makes it.
            return annotation["use"] != "requested"
        if isinstance(value, Identifier) and not self._security_identifier_is_global_binding(value):
            held, names = self._security_held(value, bindings)
            if held is value or self._security_bound_is_scalar(held, names):
                return False
            spec = self._security_in(names, self._type_spec_from_expr, held)
            if spec is None or spec.kind not in _SECURITY_COLLECTION_VALUES:
                return True
            return self._security_keeps_array(held, names)
        if not isinstance(value, (Identifier, MemberAccess)):
            return False
        spec = self._security_in(bindings, self._type_spec_from_expr, value)
        return (spec is not None and spec.kind in _SECURITY_COLLECTION_VALUES
                and not (isinstance(value, Identifier) and self._security_makes_array(value.name)))

    def _security_makes_array(self, name: str) -> bool:
        """Whether the evaluator makes the script's array ``name`` itself: it
        keeps a copy (``_security_copies_array``), or no line writes the
        array and it did not turn out to need the chart's bar. A call that
        stays on the chart takes such an array as the chart has it."""
        if self._security_copies_array(name):
            return True
        frame = self._security_fallback_frame
        if not self._security_requested_calls or (
                frame is not None and self._security_user_call_site(frame["root"])):
            return False
        info = self._security_chart_arrays().get(name)
        return info is not None and id(info[0]) not in self._security_refused_calls

    def _security_array_element(self, node, cpp: str, elem_spec) -> str | None:
        """``cpp``, which the builder wrote for ``node``, as an element of a
        collection (``_security_stored_value``). None for a value the visitor
        wrote and for a whole number held as a double, which every store of
        one makes (``_narrow_int_store``)."""
        frame = self._security_fallback_frame
        if (frame is None or id(node) not in frame["parts"]
                or self._element_is_double(elem_spec)
                or (self._security_user_call_site(node)
                    and not self._security_call_inlinable(node))):
            return None
        return self._security_stored_value(node, cpp, elem_spec, frame["args"][5])

    def _security_stored_value(self, node, cpp: str, elem_spec, bindings) -> str:
        """``cpp``, the value of ``node`` on the requested bar, as an element
        of a collection. Between braces C++ converts no number by itself, and
        on the requested bar the type need not be the one the chart has for
        ``node``: the past of a whole number can be a double there."""
        cpp_type = self._type_spec_to_cpp(elem_spec)
        if cpp_type in NA_PRESERVING_INT_TYPES and elem_spec.name != "color":
            return self._coerce_int_slot(cpp, node, cpp_type, value_is_double=True)
        if cpp_type == "double" and not self._security_emits_double(node, bindings):
            return self._coerce_double_slot(cpp, None)
        return self._security_local_value(cpp, node, cpp_type, bindings)

    def _security_chart_arrays(self) -> dict:
        """The script's arrays that only their declaration fills, each with
        that declaration and its type: made new there and only read after it.

        An array with a second name, one kept in a field and one handed to a
        script's function that does more than read it can be written there, so
        such a one is absent. A request that runs inside others makes its
        array there too.
        """
        cached = getattr(self, "_security_chart_arrays_cache", None)
        if cached is not None:
            return cached

        def is_made(value) -> bool:
            request = self._runtime_security_call_for_request(value)
            return self._array_arg_kind(value) == "fresh" or request is not None and bool(
                request.get("runtime_context") or request.get("inside"))

        expressions = getattr(self.ctx, "global_expr_map", {}) or {}
        arrays = {}
        for decl in self.ctx.ast.body:
            if (not isinstance(decl, VarDecl) or decl.is_var or decl.is_varip
                    or decl.name in self._global_mutable_infos
                    or expressions.get(decl.name) is not decl.value
                    or not is_made(decl.value)
                    or self._security_keeps_array(decl.value, ())):
                continue
            spec = (self._type_spec_from_hint_name(decl.type_hint) if decl.type_hint
                    else self._type_spec_from_expr(decl.value))
            if (spec is not None and spec.kind == "array"
                    and spec.element is not None and spec.element.kind == "primitive"):
                arrays[decl.name] = (decl, self._widen_array_spec_for_name(decl.name, spec))
        if arrays:
            references, allowed = self._security_array_uses(arrays)
            blocked = {node.name for node in references if id(node) not in allowed}
            arrays = {name: info for name, info in arrays.items() if name not in blocked}
        self._security_chart_arrays_cache = arrays
        return arrays

    def _security_array_uses(self, names) -> tuple[list, set[int]]:
        """Every place that names one of the script's arrays ``names``, in
        order, and the id of every value of the script that is only read.

        A function of the script only reads what it is given if it only reads
        that parameter, and so does each function it hands the parameter to."""
        hands_on = (ARRAY_JOURNAL_DELTA_METHODS | ARRAY_JOURNAL_FULL_METHODS
                    | {"new", "slice"})
        reads, unclear, references = [], [], []
        functions, given = {}, {}
        for node, _depth in iter_ast_nodes(self.ctx.ast):
            if isinstance(node, FuncCall):
                callee = node.callee
                name = getattr(callee, "member", None) or getattr(callee, "name", None)
                values = (*node.args, *node.kwargs.values(), getattr(callee, "object", None))
                called = self._wide_callable_args(node)
                if name not in hands_on and not self._security_user_call_site(node):
                    reads.extend(values)
                    if not called and name in self._security_method_member_names():
                        unclear.extend(values)
                for info, bound in called:
                    function = functions[id(info.node)] = info.node
                    for index, value in bound:
                        if index < len(function.params):
                            given.setdefault(
                                (id(function), function.params[index]), []).append(value)
            elif isinstance(node, ForInStmt):
                reads.append(node.iterable)
            elif (history_annotation(node) or {}).get("use") == "requested":
                reads.append(node.object)
            elif (isinstance(node, Identifier) and node.name in names
                  and self._security_identifier_is_global_binding(node)):
                references.append(node)

        def parts(values) -> set[int]:
            """The ids of ``values``, and of a choice those of its arms."""
            found = set()
            pending = list(values)
            while pending:
                value = pending.pop()
                if isinstance(value, Ternary):
                    pending.extend((value.true_val, value.false_val))
                else:
                    found.add(id(value))
            return found

        parameters = {
            id(node): (key, node.name) for key, function in functions.items()
            for node, _depth in iter_ast_nodes(function)
            if isinstance(node, Identifier) and node.name in function.params
            and self.ctx.identifier_decl_bindings.get(id(node)) is None}
        given = {parameter: parts(values) for parameter, values in given.items()}
        read = parts(reads).union(*given.values())
        # Called on a parameter without a type, a name can be that of a method
        # of the script, which may change what it is called on.
        read -= parts(unclear) & parameters.keys()
        while True:
            if self._budget is not None:
                self._budget.check(phase=Phase.CODEGEN)
            changed = {parameter for place, parameter in parameters.items() if place not in read}
            taken = read & set().union(*(given.get(parameter, ()) for parameter in changed))
            if not taken:
                return references, read
            read -= taken

    def _security_copied_array(self, name: str | None) -> TypeSpec | None:
        """The type of the script's array ``name`` that a request reading it
        can keep a copy of: a ``var`` array, or one that other lines write.
        None for an array of objects, and for one that no line fills."""
        info = self._global_mutable_infos.get(name)
        if not getattr(info, "holds_array", False):
            return None
        spec = info.declaration_type
        if spec.element is None or spec.element.kind != "primitive":
            return None
        return self._widen_array_spec_for_name(name, spec)

    def _security_copies_array(self, name: str | None) -> bool:
        """Whether the request at hand keeps a copy of the script's array ``name``."""
        sec_id = self._security_arg_history_sec
        return (name is not None and sec_id is not None
                and name in (self._security_calls[sec_id].get("mutable_globals") or ())
                and self._security_copied_array(name) is not None)

    def _security_makes_new_array(self, value) -> bool:
        """Whether a variable that is given ``value`` holds an array of its
        own, or none, and not one that another variable holds too."""
        return self._selection_node_is_na(value) or self._array_arg_kind(value) == "fresh"

    def _security_array_changes(self) -> list:
        """Every place, in order, where the script changes an array that a
        request can keep a copy of, or hands it to what may change it: a
        second name, a field, a function of the script that does more than
        read it. The past of an array is only read."""
        cached = getattr(self, "_security_array_changes_cache", None)
        if cached is None:
            references, read = self._security_array_uses({
                name for name, info in self._global_mutable_infos.items()
                if getattr(info, "holds_array", False)})
            written = set()
            for node, _depth in iter_ast_nodes(self.ctx.ast) if references else ():
                if isinstance(node, Assignment):
                    written.update(id(part) for part, _depth in iter_ast_nodes(node.target))
                elif (isinstance(node, Subscript) and id(node) not in written
                      and (id(node) in read or self._literal_int_for_security_index(node.index))):
                    read.add(id(node.object))
            cached = self._security_array_changes_cache = [
                node for node in references if id(node) in written or id(node) not in read]
        return cached

    def _security_check_array_copies(self, sec_id: int, followed: set[int]) -> None:
        """Refuse a request whose copy of an array would not be the array of
        its own bars, at the first line where they part: ``followed`` are the
        places that the evaluator repeated (``_emit_security_rebinds``)."""
        info = self._security_eval_info[sec_id]
        copies = {
            name: copied for name in info.get("mutable_globals") or ()
            if getattr(copied := self._global_mutable_infos.get(name), "holds_array", False)}
        if not copies:
            return
        same = set(followed)
        above = info.get("lines_above") or {}
        for name in copies.keys() & above.keys():
            # The request goes by the lines above it alone.
            same.update(id(node) for stmt in copies[name].source_stmts[above[name]:]
                        for node, _depth in iter_ast_nodes(stmt)
                        if getattr(node, "name", None) == name)
        payload = self._security_calls[sec_id]["expr_node"]
        own = {id(node) for node, _depth in iter_ast_nodes(payload)}

        def place(node) -> tuple[int, int]:
            return getattr(node.loc, "line", 0), getattr(node.loc, "col", 0)

        def below(node) -> bool:
            """Whether the array gets a second name there, or goes to a
            function, only below the request."""
            return (node.name in above and id(node) not in own
                    and (0, 0) < place(payload) < place(node))

        apart = [(node, node.name) for node in self._security_array_changes()
                 if node.name in copies and id(node) not in same and not below(node)]
        for name, copied in copies.items():
            value = copied.decl_node.value
            if (id(value) not in same or not self._security_makes_new_array(value)
                    or (self._security_copied_array(name) is None
                        and not self._selection_node_is_na(value))):
                apart.append((value, name))
        if apart:
            node, name = min(apart, key=lambda change: place(change[0]))
            self._codegen_error(node, f"the payload reads '{name}' on the chart's bar")

    @contextmanager
    def _security_array_typed(self, decl, spec=None):
        """A new array ``decl`` is given takes the declared type, as on the
        chart: ``array<float> a = array.from(1, 2)`` holds two doubles.
        ``spec`` is that type where it is known; a local's is the one
        ``_type_for_decl`` declares it with."""
        if spec is None:
            plan = self._array_widths
            spec = plan.widen(
                plan.specs.get(id(decl)) or self._type_spec_from_hint_name(decl.type_hint)
                or self._type_spec_from_expr(decl.value),
                plan.nodes.get(id(decl), ()))
        saved = getattr(self, "_array_ctor_expected", None)
        if spec is not None and spec.kind == "array":
            self._array_ctor_expected = (decl.value, spec)
        try:
            yield
        finally:
            self._array_ctor_expected = saved

    def _security_array_value(self, name: str, args: tuple) -> str:
        """The script's array ``name`` (``_security_makes_array``), made once
        per evaluation of the requested bar. It is a statement of the script,
        so it is made ahead of every block that reads it. One that needs the
        chart's bar stays the script's alone, as a call does: a second call of
        what fills it would step that call's state again."""
        sec_id, _ta_range, ta_results, _resolving, mutable_names, _bindings, lines = args
        values = self._security_array_values
        if name in values:
            return values[name]
        decl, spec = self._security_chart_arrays()[name]
        declare = self._security_can_hoist_global_read(lines)
        prelude = [] if declare else lines
        own = {
            "_security_scope_path": (), "_security_scope_opener": None,
            "_security_call_clock": None, "_security_loop": None,
            "_security_fallback_frame": None, "_security_requested_calls": True,
            "_security_chart_read": None, "_security_call_on_chart": False,
        }
        if declare:
            own["_security_sample_lines"] = prelude
        saved = {field: getattr(self, field, empty) for field, empty in own.items()}
        vars(self).update(own)
        try:
            with self._security_array_typed(decl, spec):
                value = self._build_security_expr(
                    sec_id, decl.value, None, ta_results, {name}, mutable_names, (), prelude)
            if self._security_chart_read is not None or self._security_call_on_chart:
                self._codegen_error(
                    decl.value, f"the array '{name}' reads something on the chart's bar")
        except Exception as error:
            error.requested_call = decl
            raise
        finally:
            vars(self).update(saved)
        if not declare:
            # An indicator's constructor, for one, can name no statement.
            return value
        shared = self._security_shared_name(sec_id)
        prelude.append(f"        const auto {shared} = {value};")
        self._security_declare_in_evaluator(prelude)
        values[name] = shared
        note_list(self, decl.value, self._type_spec_to_cpp(spec),
                  len(getattr(decl.value, "args", ())), ("request", sec_id))
        return shared

    def _security_array_snapshot(self, node, args: tuple) -> str:
        meta = self._security_expr_hist_by_node.get((args[0], id(node)))
        if meta is None or getattr(self, "_security_array_values", None) is None:
            self._codegen_error(node, requested_history_refusal(node))
        try:
            value = self._security_array_value(node.object.name, args)
        except CompileError as error:
            if getattr(error, "limit", False):
                raise
            self._codegen_error(node, requested_history_refusal(node))
        active = getattr(self, "_security_array_inputs_active", False)
        self._security_array_inputs_active = True
        try:
            index = self._build_security_expr(args[0], node.index, *args[1:])
        finally:
            self._security_array_inputs_active = active
        # A skipped read keeps the same array without evaluating its index.
        cpp_type = self._type_spec_to_cpp(self._security_chart_arrays()[node.object.name][1])
        note_list(self, node, cpp_type, 0, ("request", args[0]), 2)
        inner = f"std::make_shared<const {cpp_type}>({value})"
        snapshot = self._security_expression_history_read(
            args[0], node, meta, inner, index, args[5],
            fallback=inner if meta["may_skip"] else None)
        return (f"([&]() {{ auto _pf_prior = {snapshot}; "
                f'if (!_pf_prior) _PF_COLLECTION_STOP("na_reference", "array", "{NA_ARRAY_MESSAGE}"); '
                f"return {self._own_arrays('*_pf_prior')}; }}())")

    def _security_expression_history_read(
        self, sec_id, node, meta, inner, index_cpp, bindings, fallback,
    ) -> str:
        """Use one completed-bar clock for requested expression values."""
        hist, cpp_t = meta["name"], meta["type"]
        index_cpp, offset_check = self._history_offset_initializer_cpp(
            index_cpp, node.index, "_hidx",
            constant=self._resolve_security_index_literal(node.index, bindings) is not None,
        )
        index_cpp = self._coerce_int_slot_with_cast(index_cpp, node.index, "int")
        pushes = getattr(self, "_security_global_hist_pushes", None)
        if pushes is not None:
            # A helper or loop can read the slot repeatedly. Stage the last
            # value and let _emit_security_evaluator push it once at close.
            pushes.setdefault((hist, cpp_t), fallback)
            return (
                f"([&]() -> {cpp_t} {{ "
                f"{cpp_t} _hv = ({inner}); "
                f"if ({self._security_history_complete(sec_id)}) "
                f"{{ {hist}_next = _hv; {hist}_set = true; }} "
                f"int _hidx = {index_cpp}; "
                f"{offset_check}"
                f"if (is_na(_hidx)) return na<{cpp_t}>(); "
                f"return (_hidx <= 0) ? _hv : {hist}[_hidx - 1]; }}())"
            )
        return (
            f"([&]() -> {cpp_t} {{ "
            f"{cpp_t} _hv = ({inner}); "
            f"int _hidx = {index_cpp}; "
            f"{offset_check}"
            f"if (is_na(_hidx)) return na<{cpp_t}>(); "
            f"{cpp_t} _out = (_hidx <= 0) ? _hv : {hist}[_hidx - 1]; "
            f"if ({self._security_history_complete(sec_id)}) {hist}.push(_hv); "
            f"return _out; }}())"
        )

    def _security_binop_cpp(self, expr_node: BinOp, left: str, right: str,
                            helper_binding_stack) -> str:
        """The C++ of one operation over its rendered operands."""
        def lower(left: str, right: str) -> str:
            if expr_node.op in ("and", "or"):
                # Substitution changes the operands, not their evaluation rule.
                return self._lower_binop(expr_node, left, right)
            if expr_node.op == "%":
                return f"std::fmod((double)({left}), (double)({right}))"
            # Pine v6 ``/`` yields a float on int operands too (the chart's
            # ``_visit_binop``); C++ divides two ints as integers. A double
            # operand already divides in floating point and keeps its spelling.
            if expr_node.op == "/" and not any(
                self._security_emits_double(side, helper_binding_stack)
                for side in (expr_node.left, expr_node.right)
            ):
                return f"((double)({left}) / (double)({right}))"
            # A global is expanded into its declaration and a helper
            # parameter into its argument here, so ``400 * step`` over
            # ``step = 2 * 60 * 60 * 1000`` is C++ ``int`` literal
            # arithmetic: a result beyond int32 is a 64-bit Pine int.
            folded_cpp = self._fold_int32_overflow_cpp(expr_node.op, left, right)
            if folded_cpp is not None:
                return folded_cpp
            if expr_node.op == "+" and not self._joins_texts:
                self._joins_texts = self._security_value_is_string(
                    expr_node, helper_binding_stack, ())
            # KI-71: honour Pine's falsy-on-na relational rule inside
            # request.security expressions too (this builder is a second
            # relational emission site independent of _visit_binop).
            return self._lower_relational(
                expr_node.op, expr_node.left, expr_node.right, left, right,
                operand_is_double=lambda side: self._security_emits_double(
                    side, helper_binding_stack),
            )

        # The left operand first, as on the chart (``_left_operand_first``).
        sides = expr_node.left, expr_node.right
        wide = self._security_sum_is_wide(expr_node, helper_binding_stack)
        if ((wide or id(expr_node) in self._minus_zeros)
                and self._int_operation_is_double(expr_node)):
            return self._left_operand_first(
                expr_node, left, right,
                lambda a, b: self._wide_value_arithmetic_cpp(expr_node, a, b))
        if (wide and self._fold_int32_overflow_cpp(expr_node.op, left, right) is None
                and not any(self._security_has_64_bits(side, helper_binding_stack)
                            for side in sides)):
            left = f"static_cast<int64_t>({left})"
        return self._left_operand_first(expr_node, left, right, lower)

    def _security_sum_is_wide(self, node: BinOp, helper_binding_stack) -> bool:
        """Whether 32 bits may not hold ``node``, a sum, a difference or a
        product of whole numbers as a request writes both. A whole number can
        need 64 bits as well where nothing is known of its size."""
        return (node.op in ("+", "-", "*")
                and not self._fits_int32(size := self._int_range(node))
                and not any(self._security_emits_double(side, helper_binding_stack)
                            for side in (node.left, node.right))
                and (size is not None
                     or self._security_is_whole(node, helper_binding_stack)))

    def _security_joins_wide_sum(self, node: BinOp) -> bool:
        """Whether ``node`` is such a sum under a built-in call: the expression
        visitor writes that call, but not the two sides. It takes a name of a
        requested function for a float, for the chart has no variable for it."""
        frame = self._security_fallback_frame
        return (frame is not None
                and frame["chart"].isdisjoint((id(node.left), id(node.right)))
                and self._security_sum_is_wide(node, self._security_names))

    def _security_has_64_bits(self, node, helper_binding_stack) -> bool:
        """Whether the whole number ``node`` is written in 64 bits here. A
        helper's name is written as its argument and a global as its value,
        which can be narrower than the slot the chart keeps them in."""
        stack = helper_binding_stack
        for _ in range(64):
            if isinstance(node, UnaryOp):
                node = node.operand
                continue
            if not isinstance(node, Identifier):
                break
            if self._security_identifier_is_global_binding(node):
                value = (None if node.name in self._global_mutable_infos
                         else self.ctx.global_expr_map.get(node.name))
                binding = value and (value, ())
            else:
                binding = self._security_lookup_helper_binding_context(node.name, stack)
            if not binding:
                return self._infer_type(node) == "int64_t"
            node, stack = binding
            if isinstance(node, str):
                return self._security_local_cpp_types.get(node) == "int64_t"
        if isinstance(node, (BinOp, NumberLiteral)):
            return self._may_leave_int32(node)
        return self._expr_is_int64_builtin(node)

    def _build_security_expr(self, sec_id, expr_node, ta_range, ta_results,
                             resolving=None, security_mutable_names=None,
                             helper_binding_stack=None, emitted_lines=None, **options):
        args = (ta_range, ta_results, resolving, security_mutable_names,
                helper_binding_stack, emitted_lines)
        if self._holds_part(expr_node):
            return self._held_part(
                expr_node,
                lambda part: self._build_security_expr(sec_id, part, *args, **options))
        marker = (getattr(expr_node, "annotations", None) or {}).get(UNPINNED_ANNOTATION)
        if (marker is not None and "in_id" not in marker
                # A variable's own line, worked out for every requested bar, reads nothing.
                and getattr(expr_node, "name", None) not in (
                    getattr(self, "_security_sampling_bound_globals", None) or ())):
            # A read of a request without data stops the run here as it does on
            # the chart, whether the request stands here or a name holds it.
            return self._unpinned_read(
                expr_node,
                lambda node: self._build_security_expr(sec_id, node, *args, **options))

        def emits_double(operand):
            return self._security_emits_double(operand, helper_binding_stack)

        def ordinary(operand):
            return self._ordinary_security_expr(sec_id, operand, *args, **options)

        outer_names = self._security_names
        self._security_names = helper_binding_stack or ()
        try:
            if self._index_int_target(expr_node):
                # A double before the fraction is cut off: C++ would make an
                # ordinary number of a missing whole one.
                return self._index_int_expr(
                    expr_node, lambda operand: self._build_security_expr(sec_id, operand, *args),
                    lambda operand: self._double_cpp(ordinary(operand)), emits_double)
            value = ordinary(expr_node)
        except Exception as error:
            if (isinstance(expr_node, FuncCall)
                    and isinstance(expr_node.callee, MemberAccess)
                    and self._security_user_call_key(expr_node) is not None):
                # A method call can stay on the chart alone, bare too
                # (``_emit_security_evaluator_with_chart_fallback``).
                error.requested_call = expr_node
            raise
        finally:
            self._security_names = outer_names
        if (self._kept_int_width(expr_node) is not None
                or self._security_in(
                    helper_binding_stack,
                    lambda node: self._missing_in_cpp(node, emits_double), expr_node)):
            # Whoever reads such a number takes a double. A copied argument or
            # an arm can still be a whole number here, missing or not.
            return self._double_cpp(value)
        return value

    def _ordinary_security_expr(
        self,
        sec_id: int,
        expr_node,
        ta_range,
        ta_results: dict,
        resolving: set[str] | None = None,
        security_mutable_names: set[str] | None = None,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None = None,
        emitted_lines: list[str] | None = None,
        *,
        expected_type: str | None = None,
        argument_values: dict[int, _SecurityArgumentSample] | None = None,
    ) -> str:
        """Build C++ expression for a security evaluator."""
        if expected_type is None and isinstance(expr_node, (IfStmt, SwitchStmt, Ternary)):
            expected_type = self._array_history_value_expr_cpp_type(expr_node)
        if (expected_type and expected_type.startswith("_PFArrayHistoryValue<")
                and self._selection_node_is_na(expr_node)):
            return self._missing_array(expected_type, expr_node)
        if expected_type in ("std::string", "int64_t") and self._selection_node_is_na(expr_node):
            return f"na<{expected_type}>()"
        if expr_node is None:
            return "na<double>()"
        checked_offset = getattr(self, "_security_history_offset_overrides", {}).get(id(expr_node))
        if checked_offset is not None:
            return checked_offset
        selection = getattr(self, "_security_selection_context", None)
        if selection is not None and id(expr_node) in selection["reads"]:
            return selection["reads"][id(expr_node)]
        if (isinstance(expr_node, IfStmt)
                and self._security_selection_has_block_arms(expr_node)):
            self._security_check_block_local_history(expr_node)
        column = (getattr(expr_node, "annotations", None) or {}).get(FOOTPRINT_COLUMN_ANNOTATION)
        if column is not None and self._security_foreign(sec_id):
            # request.footprint(...) of another symbol: the delta its feed
            # records for the requested bar (the value its delta() reads).
            # Only a registered request names the column of its bars.
            if self._security_eval_info[sec_id].get("runtime_context"):
                self._security_series_tf_refusal(
                    expr_node,
                    "the requested expression requires chart evaluation, which would share its state "
                    "between timeframes; use an expression that can run entirely on the requested bars")
            return f'_pf_symbol_column({sec_id}, "{self._cpp_string_escape(column)}")'

        if resolving is None:
            resolving = set()
        if security_mutable_names is None:
            security_mutable_names = set()
        if helper_binding_stack is None:
            helper_binding_stack = ()

        if isinstance(expr_node, (IfStmt, SwitchStmt)):
            self._security_check_outer_writes(
                expr_node, security_mutable_names, helper_binding_stack)

        if isinstance(expr_node, Identifier):
            string_global = requested_string_global(self.ctx, expr_node)
            if string_global and expr_node.name in security_mutable_names:
                return f"{self._security_state_name(sec_id, expr_node.name)}[0]"
            sample = self._security_sampled_argument(expr_node.name, helper_binding_stack)
            if sample is not None and not sample.held:
                return sample.current
            raw_cpp = self._security_raw_cpp.get(expr_node.name)
            if raw_cpp is not None:
                return raw_cpp
            binding = None
            if not self._security_identifier_is_global_binding(expr_node):
                binding = self._security_lookup_helper_binding_context(
                    expr_node.name, helper_binding_stack
                )
                if binding is None and sample is not None:
                    # The argument has the parameter's own name, and no call
                    # of the request holds it.
                    return sample.current
            if binding is not None:
                bound, bound_stack = binding
                if isinstance(bound, str):
                    series_name = self._security_series_binding_target(bound)
                    if series_name is not None:
                        return self._security_helper_series_value(series_name, "0")
                    return bound
                rendered = sample.current if sample is not None else self._build_security_expr(
                    sec_id,
                    bound,
                    ta_range,
                    ta_results,
                    resolving,
                    security_mutable_names,
                    bound_stack,
                    emitted_lines,
                )
                if self._security_float_parameter(expr_node.name, helper_binding_stack):
                    rendered = self._security_float_slot(rendered, bound, bound_stack)
                return rendered
            unread = self._security_unread_name(expr_node, sec_id, helper_binding_stack)
            if unread is not None:
                return unread
            if (self._security_fixed_argument
                    and expr_node.name in self._security_arg_global_values
                    and self._security_identifier_is_global_binding(expr_node)):
                return self._security_arg_global_values[expr_node.name]
            # A read before a declaration can still mean the built-in, even
            # when this evaluator also keeps a copy with the same name.
            field = ValueBindings.namespace_name(expr_node)
            if field in SECURITY_BAR_FIELDS and not string_global:
                return SECURITY_BAR_FIELD_EXPRS[field]
            if self._security_is_bar_index(expr_node) and sec_id in self._security_bar_index_secs:
                return self._security_bar_index_member(sec_id)

            if expr_node.name in security_mutable_names:
                info = self._global_mutable_infos.get(expr_node.name)
                state_name = self._security_state_name(sec_id, expr_node.name)
                if info is not None and getattr(info, "is_series", False):
                    return f"{state_name}[0]"
                return state_name

            var_input = self._security_var_input_call(expr_node)
            if var_input is not None:
                return self._build_security_expr(
                    sec_id, var_input, ta_range, ta_results, resolving,
                    security_mutable_names, (), emitted_lines,
                )

            global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
            if (
                self._security_identifier_is_global_binding(expr_node)
                and expr_node.name in global_expr_map
                and expr_node.name not in resolving
            ):
                if expr_node.name in self._security_arg_global_values:
                    return self._security_arg_global_values[expr_node.name]
                # A global sampled as a series argument, or whose past an arm
                # can leave unread, has one evaluator-scope
                # sample per requested bar: declare it on its first direct read
                # too so a read ahead of v[0] inside a block never lowers a
                # multi-statement call twice.
                bound_obj = getattr(
                    self, "_security_bound_history_globals", {}
                ).get(sec_id, {}).get(expr_node.name)
                sampled = (
                    self._security_expr_hist_by_node.get((sec_id, id(bound_obj)))
                    if bound_obj is not None else
                    getattr(self, "_security_sampled_globals", {}).get((sec_id, expr_node.name)))
                if (sampled is not None
                        and (sampled.get("bound_global") or sampled.get("sampled_global"))
                        and expr_node.name not in getattr(
                            self, "_security_sampling_bound_globals", ())
                        and self._security_can_hoist_global_read(emitted_lines)):
                    return self._security_history_sample(
                        sec_id, sampled, ta_results, security_mutable_names, emitted_lines,
                    )
                call_clock = getattr(self, "_security_call_clock", None)
                if call_clock is not None and call_clock["lines"] is not None:
                    # A global is a statement of the requested context. Read
                    # inside a sparse call, it is still lowered around that
                    # call and on the requested bar's clock, where a read
                    # outside the call finds the locals it declares.
                    call_scope = getattr(self, "_security_scope_path", ())
                    self._security_call_clock = None
                    self._security_scope_path = call_clock["scope"]
                    try:
                        with self._security_arm(call_clock["lines"]):
                            return self._build_security_expr(
                                sec_id, expr_node, ta_range, ta_results, resolving,
                                security_mutable_names, helper_binding_stack,
                                call_clock["lines"])
                    finally:
                        self._security_call_clock = call_clock
                        self._security_scope_path = call_scope
                value = global_expr_map[expr_node.name]
                if expr_node.name in self._direct_program_tuple_bindings:
                    return self._security_global_tuple_element(
                        sec_id, expr_node.name, ta_results, resolving,
                        security_mutable_names, emitted_lines,
                    )
                if (self._security_requested_calls
                        and getattr(self, "_security_array_values", None) is not None):
                    if self._security_makes_array(expr_node.name):
                        return self._security_array_value(expr_node.name, (
                            sec_id, ta_range, ta_results, resolving,
                            security_mutable_names, helper_binding_stack, emitted_lines))
                    if (getattr(self, "_security_array_inputs_active", False)
                            and self._security_keeps_array(expr_node, ())):
                        # Its declaration alone would lose what those lines write.
                        self._codegen_error(
                            expr_node,
                            f"the payload reads '{expr_node.name}', a collection of the script "
                            "that other lines can write, on the chart's bar",
                        )
                # A stateful global is one value per requested bar, however
                # many reads the payload makes (``g - g[1]``, or a wrapped
                # call read inside and outside a helper branch): lowering it
                # again at each read would advance its state once per read.
                field = self._security_ta_tuple_element_field(expr_node.name)
                shared_globals = getattr(self, "_security_shared_globals", None)
                scope = getattr(self, "_security_scope_path", ())
                # Its line runs on every requested bar, also where an arm
                # leaves this read out. A call in the line that has a clock
                # keeps something from bar to bar, so it runs ahead of the arm.
                clocks = (getattr(self, "_security_sparse_children", None) or {}).get((), ())
                clocked = (
                    bool(clocks) and emitted_lines is not None
                    and (bool(scope) or emitted_lines is self._security_arm_lines)
                    and not self._security_subtree_ids(value).isdisjoint(clocks)
                )
                shares = (
                    shared_globals is not None
                    and field is None
                    and expr_node.name not in self._direct_program_tuple_binding_names
                    and (
                        clocked
                        or self._security_user_call_key(value) is not None
                        or self._security_call_has_state(value)
                    )
                )
                share_key = (sec_id, expr_node.name)
                if shares and share_key in shared_globals:
                    # The lowering reads the locals it emitted, which only the
                    # block it was emitted in (and blocks inside it) can see.
                    entry = shared_globals[share_key]
                    if scope[:len(entry["path"])] == entry["path"]:
                        return entry["text"]
                hoist_shared = (
                    shares
                    and (clocked or bool(scope))
                    and self._security_can_hoist_global_read(emitted_lines)
                    and not self._security_global_has_expr_hist(sec_id, expr_node.name)
                )
                prelude = [] if hoist_shared else emitted_lines
                resolving.add(expr_node.name)
                emitted_before = len(prelude) if prelude is not None else 0
                saved_hoist = (
                    self._security_sample_lines,
                    scope,
                    getattr(self, "_security_scope_opener", None),
                    getattr(self, "_security_call_clock", None),
                ) if hoist_shared else None
                if hoist_shared:
                    self._security_sample_lines = prelude
                    self._security_scope_path = ()
                    self._security_scope_opener = None
                    self._security_call_clock = None
                try:
                    resolved = self._build_security_expr(
                        sec_id,
                        value,
                        ta_range,
                        ta_results,
                        resolving,
                        security_mutable_names,
                        (),
                        prelude,
                    )
                finally:
                    if hoist_shared:
                        (self._security_sample_lines, self._security_scope_path,
                         self._security_scope_opener, self._security_call_clock) = saved_hoist
                    resolving.remove(expr_node.name)
                if self._security_float_global(expr_node.name):
                    resolved = self._security_float_slot(resolved, value)
                if hoist_shared and (prelude or (
                    (clocked or self._security_call_has_state(value))
                    and not resolved.isidentifier()
                )):
                    temp = "_pf" + self._security_next_inline_name(
                        sec_id, "global", expr_node.name
                    )
                    prelude.append(f"        const auto {temp} = {resolved};")
                    self._security_declare_in_evaluator(prelude)
                    resolved = temp
                if shares:
                    # A lowering that emitted no statement is one expression,
                    # which any scope can read; one that did is read in its
                    # own block, where a later read outside it lowers the
                    # call again (as every earlier build did at each read).
                    built_in = (
                        () if hoist_shared
                        else (scope if emitted_lines is not None
                              and len(emitted_lines) > emitted_before else ())
                    )
                    entry = shared_globals.setdefault(
                        share_key, {"text": resolved, "path": built_in, "paths": [],
                                    "value": value})
                    entry["paths"].append(() if hoist_shared else scope)
                    if len(built_in) < len(entry["path"]):
                        entry["text"], entry["path"] = resolved, built_in
                    self._security_check_double_lowering(expr_node, sec_id, expr_node.name)
                if field is None and expr_node.name in self._direct_program_tuple_binding_names:
                    # The whole tuple value, not the element (a user
                    # function's tuple would be inlined per element read).
                    self._codegen_error(
                        expr_node,
                        f"request.security payload reads '{expr_node.name}', an element of a "
                        "tuple declaration it cannot re-evaluate",
                    )
                if field is not None:
                    # ``[m, s, h] = ta.macd(...)``: the name's value is the
                    # whole TA call; read its element of the committed result.
                    if not resolved.isidentifier():
                        self._codegen_error(
                            expr_node,
                            f"request.security payload reads '{expr_node.name}', an element "
                            "of a TA tuple it does not compute once per requested bar",
                        )
                    return f"{resolved}.{field}"
                if expr_node.name in self._security_arg_globals:
                    if not resolved.isidentifier():
                        name = f"_sec{sec_id}_arg_global_{len(self._security_arg_global_values)}"
                        emitted_lines.append(f"        const auto {name} = {resolved};")
                        resolved = name
                    self._security_arg_global_values[expr_node.name] = resolved
                return resolved

        if (
            isinstance(expr_node, MemberAccess)
            and ValueBindings.namespace_name(expr_node.object) == "timeframe"
        ):
            resolved = self._build_security_timeframe_member(sec_id, expr_node)
            if resolved is not None:
                return resolved

        if (isinstance(expr_node, Subscript)
                and self._security_is_bar_index(expr_node.object)
                and sec_id in self._security_bar_index_secs):
            # ``bar_index[k]``: k requested bars back, na before the first.
            if self._history_capacity is not None:
                self._check_history_capacity_offset(
                    self._resolve_security_index_literal(expr_node.index, helper_binding_stack),
                    expr_node.index,
                )
            member = self._security_bar_index_member(sec_id)
            offset = self._build_security_expr(
                sec_id, expr_node.index, ta_range, ta_results, resolving,
                security_mutable_names, helper_binding_stack, emitted_lines,
            )
            offset = self._checked_history_offset_cpp(
                offset, expr_node.index,
                constant=self._resolve_security_index_literal(
                    expr_node.index, helper_binding_stack) is not None,
            )
            return (f"([&]() -> double {{ auto _pf_bar_back = ({offset}); "
                    f"if (is_na(_pf_bar_back) || {member} - _pf_bar_back < 0) "
                    f"return na<double>(); return (double)({member} - _pf_bar_back); }}())")

        if isinstance(expr_node, Subscript):
            if (history_annotation(expr_node) or {}).get("use") == "requested":
                return self._security_array_snapshot(expr_node, (
                    sec_id, ta_range, ta_results, resolving,
                    security_mutable_names, helper_binding_stack, emitted_lines))
            if self._history_capacity is not None:
                self._check_history_capacity_offset(
                    self._resolve_security_index_literal(expr_node.index, helper_binding_stack),
                    expr_node.index,
                )
            self._security_refuse_untold(sec_id, expr_node)
            if isinstance(expr_node.object, Identifier):
                def build_index():
                    return self._build_security_expr(
                        sec_id, expr_node.index, ta_range, ta_results, resolving,
                        security_mutable_names, helper_binding_stack, emitted_lines)

                if (expr_node.object.name in security_mutable_names
                        and requested_string_global(self.ctx, expr_node.object)):
                    # The declaration owns the current slot. Every helper
                    # reads this same requested Series, including [0] and
                    # the string na returned for a missing slot.
                    offset = self._resolve_security_index_literal(
                        expr_node.index, helper_binding_stack)
                    state = self._security_state_name(sec_id, expr_node.object.name)
                    if offset is not None and offset >= 0:
                        return f"{state}[{offset}]"
                    idx = self._checked_history_offset_cpp(
                        build_index(), expr_node.index, constant=False)
                    return (f"([&]() -> std::string {{ int _pf_offset = {pine_index_int_cast(idx)}; "
                            f"return is_na(_pf_offset) ? na<std::string>() : {state}[_pf_offset]; }}())")

                sample = self._security_sampled_argument(
                    ValueBindings.copy_history_parameter(expr_node) or expr_node.object.name,
                    helper_binding_stack)
                if sample is not None and sample.member is not None:
                    offset = self._resolve_security_index_literal(
                        expr_node.index, helper_binding_stack)
                    if sample.completed_type:
                        return self._security_completed_history_read(
                            expr_node, sample.current, sample.member, sample.completed_type,
                            offset, build_index)
                    if offset is None or offset < 0:
                        self._codegen_error(
                            expr_node,
                            "request.security helper-parameter history currently requires "
                            "a direct OHLC/time bar-series binding; derived helper-parameter "
                            "history requires a non-negative constant integer offset",
                        )
                    return f"{sample.member}[{offset}]"
                binding = None
                if not self._security_identifier_is_global_binding(expr_node.object):
                    binding = self._security_lookup_helper_binding_context(
                        expr_node.object.name, helper_binding_stack
                    )
                if binding is None:
                    unread = self._security_unread_name(expr_node, sec_id, helper_binding_stack)
                    if unread is not None:
                        return unread
                if binding is not None:
                    bound, bound_stack = binding
                    if isinstance(bound, str):
                        series_name = self._security_series_binding_target(bound)
                        if series_name is not None:
                            index_cpp = self._build_security_expr(
                                sec_id,
                                expr_node.index,
                                ta_range,
                                ta_results,
                                resolving,
                                security_mutable_names,
                                helper_binding_stack,
                                emitted_lines,
                            )
                            index_cpp = self._checked_history_offset_cpp(
                                index_cpp, expr_node.index,
                                constant=self._resolve_security_index_literal(
                                    expr_node.index, helper_binding_stack) is not None,
                            )
                            return self._security_helper_series_value(series_name, index_cpp)
                        return bound
                    # Function parameters retain Pine's series identity. Apply
                    # history to the supported bound bar series and compose
                    # nested offsets before lowering. Unsupported scalar/
                    # expression bindings fail closed in the shared helper.
                    local_index = expr_node.index
                    combines_offsets = isinstance(bound, Subscript)
                    resolved_local_index = self._resolve_security_index_literal(
                        expr_node.index, helper_binding_stack
                    )
                    if resolved_local_index is not None:
                        local_index = NumberLiteral(value=resolved_local_index)
                    else:
                        # ``src[k]`` with ``k`` a helper local (``src[mHiAgo]``):
                        # the index belongs to this helper's scope, not to the
                        # caller scope the bound series is lowered in. Lower it
                        # here and hand the C++ over by name, outside the
                        # binding stack (whose shape keys the TA variants).
                        index_name = f"__pf_security_index_{id(expr_node)}"
                        index_cpp = self._build_security_expr(
                            sec_id,
                            expr_node.index,
                            ta_range,
                            ta_results,
                            resolving,
                            security_mutable_names,
                            helper_binding_stack,
                            emitted_lines,
                        )
                        self._security_raw_cpp[index_name] = (
                            index_cpp if not combines_offsets
                            else self._checked_history_offset_cpp(
                                index_cpp, expr_node.index, constant=False,
                            )
                        )
                        local_index = Identifier(name=index_name, loc=expr_node.index.loc)
                    offset_overrides = {}
                    if (isinstance(bound, Subscript)
                            and isinstance(bound.object, Identifier)
                            and (self._security_bar_history_field(bound.object) is not None
                                 or self._security_bound_global_history(bound.object))
                            and self._resolve_security_index_literal(
                                bound.index, bound_stack) is None):
                        # Each authored offset must be valid before adding
                        # them: a positive outer offset cannot hide a negative
                        # offset of the series passed into this helper.
                        bound_index = self._build_security_expr(
                            sec_id, bound.index, ta_range, ta_results, resolving,
                            security_mutable_names, bound_stack, emitted_lines,
                        )
                        offset_overrides[id(bound.index)] = self._checked_history_offset_cpp(
                            bound_index, bound.index, constant=False,
                        )
                    composed = self._compose_security_helper_history_subscript(
                        bound,
                        local_index,
                        expr_node,
                        helper_binding_stack,
                    )
                    if isinstance(composed, _SecurityArgumentHistoryRead):
                        self._check_history_capacity_offset(composed.offset, expr_node.index)
                        return f"{composed.member}[{composed.offset}]"
                    # A direct field keeps the authored offset's check at
                    # its consuming initializer. Composed offsets were
                    # checked individually above; their sum is only an
                    # internal address calculation.
                    if combines_offsets:
                        composed.index.annotations = {
                            **(composed.index.annotations or {}),
                            "pf_checked_history_offset": True,
                        }
                    # Keep the original index nodes for type/width queries;
                    # only their emitted values gain the check.
                    saved_offsets = getattr(self, "_security_history_offset_overrides", {})
                    self._security_history_offset_overrides = {**saved_offsets, **offset_overrides}
                    try:
                        return self._build_security_expr(
                            sec_id,
                            composed,
                            ta_range,
                            ta_results,
                            resolving,
                            security_mutable_names,
                            bound_stack,
                            emitted_lines,
                        )
                    finally:
                        self._security_history_offset_overrides = saved_offsets
                field = self._security_bar_history_field(expr_node.object)
                sampled_global = getattr(self, "_security_expr_hist_by_node", {}).get(
                    (sec_id, id(expr_node.object)))
                if field is not None or (sampled_global and sampled_global.get("bound_global")):
                    if field is not None:
                        hist = self._security_ohlc_hist_series_cpp(sec_id, field)
                        cpp_t = self._security_bar_hist_type(field)
                    else:
                        hist, cpp_t = sampled_global["name"], sampled_global["type"]
                    idx_lit = self._resolve_security_index_literal(
                        expr_node.index,
                        helper_binding_stack,
                    )
                    # [1] is the last completed requested bar because the
                    # evaluator commits the current value after the payload.
                    if idx_lit is not None and idx_lit >= 1:
                        return f"{hist}[{idx_lit - 1}]"
                    if idx_lit is not None and idx_lit < 0:
                        self._codegen_error(
                            expr_node,
                            "request.security() bar-field history index must be non-negative",
                        )
                    current = (
                        self._security_bar_field_expr(field) if field is not None
                        else self._security_history_sample(
                            sec_id, sampled_global, ta_results,
                            security_mutable_names, emitted_lines,
                        )
                    )
                    return self._security_completed_history_read(
                        expr_node, current, hist, cpp_t, idx_lit, build_index)

                decl = self.ctx.identifier_binding_nodes.get(id(expr_node.object))
                if ((getattr(decl, "annotations", None) or {}).get(
                        _STRING_HISTORY_FUNCTION_ANNOTATION)
                        and not self._security_reads_global_history(sec_id, expr_node)):
                    self._codegen_error(
                        expr_node,
                        "request.security payload reads the string global "
                        f"'{expr_node.object.name}' with history, which the requested clock "
                        "does not keep",
                    )

                # Indirect TA binding: ``v = ta.ema(close, 55)`` then
                # ``request.security(..., v[1], ...)``. _get_ta_site below only
                # matches the literal ta.* FuncCall node by identity, so a bare
                # Identifier subscript target silently misses it and falls
                # through to a chart-resolution read of the wrong (non-HTF)
                # series. Resolve through the same global_expr_map the
                # non-subscript Identifier path above already uses, and
                # recurse on a synthetic Subscript over the resolved value so
                # it re-enters this whole branch (TA site, OHLC field, or
                # helper binding, whichever the resolved expression turns out
                # to be) instead of duplicating that dispatch here.
                global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
                if (
                    self._security_identifier_is_global_binding(expr_node.object)
                    and expr_node.object.name in self._direct_program_tuple_binding_names
                    and expr_node.object.name not in self._global_mutable_infos
                    and not self._security_reads_global_history(sec_id, expr_node)
                ):
                    # Its value is the whole tuple: every earlier build
                    # emitted the tuple's history, which did not compile.
                    self._codegen_error(
                        expr_node,
                        f"request.security payload reads the history of "
                        f"'{expr_node.object.name}', an element of a tuple declaration",
                    )
                if (
                    self._security_identifier_is_global_binding(expr_node.object)
                    and expr_node.object.name in global_expr_map
                    and expr_node.object.name not in resolving
                    and not self._security_reads_global_history(sec_id, expr_node)
                ):
                    resolving.add(expr_node.object.name)
                    resolved = self._build_security_expr(
                        sec_id,
                        Subscript(
                            object=global_expr_map[expr_node.object.name],
                            index=expr_node.index,
                        ),
                        ta_range,
                        ta_results,
                        resolving,
                        security_mutable_names,
                        helper_binding_stack,
                        emitted_lines,
                    )
                    resolving.remove(expr_node.object.name)
                    return resolved
            if (
                (isinstance(expr_node.object, FuncCall)
                 and self._get_ta_site(expr_node.object) is None)
                # ``(close > ta.ema(close, n))[1]``: history of an operator
                # expression on the requested clock, one value per completed
                # requested bar, like a helper call result.
                or (self._is_compound_history_object(expr_node.object)
                    and (sec_id, id(expr_node)) in self._security_expr_hist_by_node)
                # ``hour[1]``: the word's value on the requested bar before.
                or self._security_keeps_bar_word(expr_node, sec_id)
                # ``g[1]`` reads the history of the requested value of ``g``.
                or self._security_reads_global_history(sec_id, expr_node)
            ):
                meta = self._security_expr_hist_by_node.get((sec_id, id(expr_node)))
                if meta is None:
                    # Not registered (the prepasses walk the payload and the
                    # globals it reads, not every helper body): no history.
                    self._codegen_error(
                        expr_node,
                        "request.security helper call history is only supported in the payload itself",
                    )
                hist = meta["name"]
                cpp_t = meta["type"]
                index_cpp = self._build_security_expr(
                    sec_id,
                    expr_node.index,
                    ta_range,
                    ta_results,
                    resolving,
                    security_mutable_names,
                    helper_binding_stack,
                    emitted_lines,
                )
                if self._security_reads_global_history(sec_id, expr_node):
                    # Integer consumers of a double history must preserve na
                    # when narrowing (``_security_emits_double``).
                    if cpp_t == "double":
                        self._security_double_hist_nodes.add(id(expr_node))
                    self._security_global_hist_names.setdefault(sec_id, set()).add(
                        expr_node.object.name)
                    self._security_check_double_lowering(
                        expr_node, sec_id, expr_node.object.name)
                elif cpp_t == "double" and self._security_is_bar_word(expr_node.object):
                    self._security_double_hist_nodes.add(id(expr_node))

                def value_now():
                    value = self._build_security_expr(
                        sec_id,
                        expr_node.object,
                        ta_range,
                        ta_results,
                        resolving,
                        security_mutable_names,
                        helper_binding_stack,
                        emitted_lines,
                    )
                    if cpp_t == "double":
                        # A missing whole number is na in the history too.
                        value = self._security_float_cpp(
                            value, expr_node.object, helper_binding_stack)
                    return value

                inner = value_now()
                pushes = getattr(self, "_security_global_hist_pushes", None)
                fallback = None
                if pushes is not None and (hist, cpp_t) not in pushes:
                    value = self._security_global_history_value(expr_node)
                    if meta["may_skip"] and meta["bar_word"]:
                        # The request's own past counts its bars, read or not.
                        # A function's counts its calls: on a bar without one
                        # it keeps what the last call saw.
                        fallback = (
                            inner if self._security_skippable_calls.isdisjoint(
                                self._security_argument_call_path(helper_binding_stack))
                            else f"{hist}[0]")
                    elif (meta.get("sampled_global")
                            and expr_node.object.name in self._security_arg_global_values):
                        # The sample stands in the evaluator's own scope. Kept
                        # unread, it doesn't ask for a request's data.
                        sampling = self._security_sampling_bound_globals
                        self._security_sampling_bound_globals = {
                            *sampling, expr_node.object.name}
                        try:
                            fallback = value_now()
                        finally:
                            self._security_sampling_bound_globals = sampling
                    elif (meta["may_skip"] and value is not None
                            and self._security_pure_expr(value, set())):
                        # The global has a value even on a skipped read.
                        # Render only its initializer in global scope; the
                        # index and enclosing branch must stay lazy.
                        fallback = self._build_security_expr(
                            sec_id, value, None, ta_results,
                            security_mutable_names=security_mutable_names,
                            emitted_lines=self._security_shared_definitions,
                        )
                return self._security_expression_history_read(
                    sec_id, expr_node, meta, inner, index_cpp, helper_binding_stack, fallback)
            ta_site = self._get_ta_site(expr_node.object)
            if ta_site is not None:
                # ``ta.<fn>(...)[k]`` inside request.security(): the inner TA call
                # runs on the requested bar or its sparse helper's clock.
                # Offset zero uses the current evaluation. Positive offsets
                # read only completed values; the evaluator commits after
                # every read has seen the old history.
                idx = self._ta_index_by_site_id.get(id(ta_site))
                # A top-level TA site reached through a global alias owns the
                # global variant even when the subscript index was authored
                # in a helper.  Keep the helper stack for resolving that
                # index, but do not use it to select the TA object's state.
                ta_binding_stack = (
                    ()
                    if getattr(ta_site, "owner_func", None) is None
                    else helper_binding_stack
                )
                sig = self._security_binding_stack_signature(ta_binding_stack)
                result_key = (idx, sig)
                idx_lit = self._resolve_security_index_literal(
                    expr_node.index, helper_binding_stack
                )
                if idx_lit is None:
                    # An offset made of inputs (``n = math.round(nMin / 15)``)
                    # is the same on every bar: its value stands for its name.
                    # Any other one is worked out on the requested bar.
                    index_node, index_stack = self._security_index_expression(
                        expr_node.index, helper_binding_stack
                    )
                    index_type = self._security_stable_value_type(index_node, index_stack)
                    if index_type is None:
                        index_node, index_stack = expr_node.index, helper_binding_stack
                    # An offset is a number. The evaluator doesn't know a name
                    # of the code around the request, and would take a variable
                    # of the script that has the same one.
                    if (self._security_in(index_stack, self._infer_type, index_node)
                            not in ("int", "int64_t", "double")
                            or any(frame is None for frame, _name in
                                   self._security_parameters_read([index_node], index_stack))):
                        self._codegen_error(
                            expr_node,
                            "request.security() TA history index must be a literal integer (e.g. ta.ema(close, 55)[1])",
                            hint=(
                                "An int computed from inputs and literals is admitted; "
                                "a series index is not."
                            ),
                        )
                    # An evaluator can run before on_bar sets the input
                    # members: read each input through its getter.
                    saved_index_inputs = self._security_index_inputs
                    self._security_index_inputs = True
                    try:
                        index_cpp = self._build_security_expr(
                            sec_id,
                            index_node,
                            ta_range,
                            ta_results,
                            resolving,
                            security_mutable_names,
                            index_stack,
                            emitted_lines,
                        )
                    finally:
                        self._security_index_inputs = saved_index_inputs
                    index_cpp, offset_check = self._history_offset_initializer_cpp(
                        index_cpp, expr_node.index, "_hidx", constant=False,
                    )
                    index_cpp = (
                        self._coerce_int_slot(
                            index_cpp, index_node, "int", value_is_double=True)
                        if index_type != "int"
                        and self._security_emits_double(index_node, index_stack)
                        else self._coerce_int_slot_with_cast(index_cpp, expr_node.index, "int"))
                elif idx_lit < 0:
                    self._codegen_error(
                        expr_node,
                        "request.security() TA history index must be non-negative",
                    )
                if idx_lit == 0:
                    # Current completed-HTF-bar value: reuse the bare-TA emission.
                    return self._build_security_expr(
                        sec_id,
                        expr_node.object,
                        ta_range,
                        ta_results,
                        resolving,
                        security_mutable_names,
                        ta_binding_stack,
                        emitted_lines,
                    )
                self._security_note_ta_read(result_key)
                member_name = self._security_ta_variant_names.get(
                    (sec_id, idx, sig),
                    f"_sec{sec_id}_{ta_site.member_name}",
                )
                hist = self._security_ta_hist_series_cpp(member_name)
                current = ta_results.get(result_key)
                stage = ""
                if current is None:
                    if (not ta_binding_stack
                            or getattr(ta_site, "returns_tuple", False)
                            or (sec_id, idx, sig) not in self._security_ta_variant_names
                            or getattr(self, "_security_global_hist_pushes", None) is None
                            or (self._security_call_clock is None and self._security_loop is None
                                and result_key not in self._security_marks_written)):
                        self._codegen_error(
                            expr_node,
                            "request.security multi-statement helper TA history is not supported",
                            hint="Use a single-expression helper for TA history offsets.",
                        )
                    # A linear helper's TA can read a C++ local declared in
                    # its body: it is computed there, before its statement
                    # (``_security_marks_ahead``), or here where every pass
                    # of a loop works its condition out again.
                    if result_key not in self._security_marks_written:
                        stage = self._security_marked_ta_step(
                            sec_id, expr_node.object, result_key, member_name, ta_range,
                            ta_results, resolving, security_mutable_names, ta_binding_stack,
                            emitted_lines)
                    current = f"{hist}_next"
                if idx_lit is None:
                    prelude = f"{stage}; " if stage else ""
                    cpp_t = self._security_ta_hist_type(idx)
                    return (
                        f"([&]() -> {cpp_t} {{ {prelude}int _hidx = {index_cpp}; "
                        f"{offset_check}"
                        f"if (is_na(_hidx) || _hidx < 0) return na<{cpp_t}>(); "
                        f"return (_hidx == 0) ? {current} : {hist}[_hidx - 1]; "
                        "}())"
                    )
                # Current value not pushed yet: [0] holds the last commit.
                prior = f"{hist}[{idx_lit - 1}]"
                return f"({stage}, {prior})" if stage else prior

        if isinstance(expr_node, BinOp):
            def operand_cpp(operand, _op=None, _other=None):
                return self._build_security_expr(
                    sec_id, operand, ta_range, ta_results, resolving, security_mutable_names, helper_binding_stack, emitted_lines
                )

            if is_long_chain(expr_node) and (
                    expr_node.op in COMPARISONS
                    or self._security_emits_double(expr_node, helper_binding_stack)):
                return self._long_chain_cpp(
                    expr_node, operand_cpp,
                    lambda cpp, operand: self._security_float_cpp(
                        cpp, operand, helper_binding_stack),
                    lambda step, left, right: self._security_binop_cpp(
                        step, left, right, helper_binding_stack))
            left = operand_cpp(expr_node.left)
            with self._security_arm(emitted_lines if short_circuits(expr_node)
                                    else self._security_arm_lines):
                right = operand_cpp(expr_node.right)
            return self._security_binop_cpp(expr_node, left, right, helper_binding_stack)

        if isinstance(expr_node, UnaryOp):
            operand = self._build_security_expr(
                sec_id, expr_node.operand, ta_range, ta_results, resolving, security_mutable_names, helper_binding_stack, emitted_lines
            )
            if expr_node.op == "not":
                return f"!({self._coerce_bool_expr(operand, expr_node.operand)})"
            if id(expr_node) in self._minus_zeros and not self._security_emits_double(
                    expr_node.operand, helper_binding_stack):
                operand = f"(double)({operand})"
            return unary_sign_cpp(expr_node.op, operand)

        if isinstance(expr_node, Ternary):
            if (expected_type is None
                    and (self._is_na_expr(expr_node.true_val)
                         or self._is_na_expr(expr_node.false_val))
                    and self._security_value_is_string(expr_node, helper_binding_stack, ())):
                # The missing arm of a choice between texts is a text too.
                expected_type = "std::string"
            cond = self._build_security_expr(
                sec_id, expr_node.condition, ta_range, ta_results, resolving, security_mutable_names, helper_binding_stack, emitted_lines
            )
            with self._security_arm(emitted_lines):
                tv = self._build_security_expr(
                    sec_id, expr_node.true_val, ta_range, ta_results, resolving, security_mutable_names,
                    helper_binding_stack, emitted_lines, expected_type=expected_type,
                )
                fv = self._build_security_expr(
                    sec_id, expr_node.false_val, ta_range, ta_results, resolving, security_mutable_names,
                    helper_binding_stack, emitted_lines, expected_type=expected_type,
                )
            if expected_type and expected_type.startswith("_PFArrayHistoryValue<"):
                cond = self._coerce_bool_expr(cond, expr_node.condition)
                return f"(({cond}) ? {expected_type}({tv}) : {expected_type}({fv}))"
            if expected_type in ("std::string", "int64_t"):
                if expected_type == "int64_t":
                    tv = self._security_local_value(
                        tv, expr_node.true_val, expected_type, helper_binding_stack)
                    fv = self._security_local_value(
                        fv, expr_node.false_val, expected_type, helper_binding_stack)
                cond = self._coerce_bool_expr(cond, expr_node.condition)
                return f"(({cond}) ? ({tv}) : ({fv}))"
            if (self._security_emits_double(expr_node.true_val, helper_binding_stack)
                    or self._security_emits_double(expr_node.false_val, helper_binding_stack)):
                tv = self._security_float_cpp(tv, expr_node.true_val, helper_binding_stack)
                fv = self._security_float_cpp(fv, expr_node.false_val, helper_binding_stack)
            cond = self._coerce_bool_expr(cond, expr_node.condition)
            return f"(({cond}) ? ({tv}) : ({fv}))"

        if isinstance(expr_node, IfStmt) or (
                isinstance(expr_node, SwitchStmt) and expected_type
                and expected_type.startswith("_PFArrayHistoryValue<")):
            return self._security_requested_if_expr(expr_node, (
                sec_id, ta_range, ta_results, resolving, security_mutable_names,
                helper_binding_stack, emitted_lines,
            ), expected_type)

        if isinstance(expr_node, SwitchStmt):
            # Pure lets retain substitution. Writes to an enclosing binding
            # and persistent declarations need lexical runtime storage, just
            # as they do in an if arm.
            if self._security_switch_has_storage(expr_node, security_mutable_names):
                return self._security_requested_if_expr(expr_node, (
                    sec_id, ta_range, ta_results, resolving, security_mutable_names,
                    helper_binding_stack, emitted_lines,
                ))
            # A helper local holding a switch (``ma = switch maType``): the
            # arm its selector takes, as a ternary chain, which evaluates no
            # other arm (TradingView's switch does not either). It used to
            # render as ``/* unknown */``, which did not compile.
            if (expected_type is None
                    and self._security_in(
                        helper_binding_stack, self._integer_na_operand, expr_node)):
                # A choice between colors is read as a color, also where its
                # arm is na.
                expected_type = "int64_t"
            if self._security_selection_has_block_arms(expr_node):
                normalized = self._security_selection_arms(expr_node, registration=False)
                slot = expected_type
                if slot is None:
                    chain = self._security_selection_as_ternary(normalized)
                    if self._security_value_is_string(chain, helper_binding_stack, ()):
                        # The missing arm of a choice between texts is a text too.
                        slot = "std::string"
                    elif self._security_emits_double(chain, helper_binding_stack):
                        slot = "double"

                def render(value):
                    return self._build_security_expr(
                        sec_id, value, ta_range, ta_results, resolving,
                        security_mutable_names, helper_binding_stack, emitted_lines)

                def arm_value(value):
                    return self._security_local_value(
                        render(value), value, slot, helper_binding_stack)

                with self._security_arm(emitted_lines):
                    return self._security_block_selection_runtime_expr(
                        normalized, render, arm_value)
            return self._build_security_expr(
                sec_id, self._security_switch_as_ternary(expr_node), ta_range, ta_results,
                resolving, security_mutable_names, helper_binding_stack, emitted_lines,
                expected_type=expected_type,
            )

        if isinstance(expr_node, TupleLiteral):
            # A tuple returned by a user helper must lower every element in the
            # requested context.  Falling through to the ordinary expression
            # visitor loses AST-valued helper parameter bindings (for example
            # ``f(src) => [src, src + 1]``) and can emit an undeclared ``src``.
            # Recursive lowering also composes helper locals, HTF history, and
            # TA results for arbitrary supported tuple arity.
            staged = self._staged_parts_expr(
                expr_node, expr_node.elements,
                lambda: self._ordinary_security_expr(
                    sec_id, expr_node, ta_range, ta_results, resolving,
                    security_mutable_names, helper_binding_stack, emitted_lines))
            if staged is not None:
                return staged
            elements = []
            for element in expr_node.elements:
                value = self._build_security_expr(
                    sec_id,
                    element,
                    ta_range,
                    ta_results,
                    resolving,
                    security_mutable_names,
                    helper_binding_stack,
                    emitted_lines,
                )
                # Here ``?:`` joins the tuples of the arms: they have one type.
                elements.append(
                    self._index_int_in_slot(element, value)
                    if self._index_int_place(element) is None
                    else self._double_cpp(value))
            return f"std::make_tuple({', '.join(elements)})"

        if (
            isinstance(expr_node, FuncCall)
            and self._security_source_input_call(expr_node) is not None
        ):
            # ``src`` of ``src = input.source(ohlc4, ...)``: the requested bar's.
            return self._security_source_input_expr(expr_node)

        if isinstance(expr_node, FuncCall):
            nested = self._security_inner_request(sec_id, expr_node)
            if (nested is not None
                    # The visitor stops the run where its id has no data.
                    and UNPINNED_ANNOTATION not in (expr_node.annotations or {})):
                def argument(value, expected_type=None):
                    return self._build_security_expr(
                        sec_id, value, ta_range, ta_results, resolving,
                        security_mutable_names, helper_binding_stack, emitted_lines,
                        expected_type=expected_type)
                if "inner_request" not in nested:
                    self._security_requested_used = True
                asked = self._request_as_read(expr_node, nested, self._security_asked_inside(
                    expr_node, nested, self._security_calls[sec_id], argument,
                    lambda _name, node: argument(node, "std::string")))
                # The inner request holds a bool in a number, which is missing until its first
                # bar. A bool that takes it here would be true.
                return pine_truth_cast(asked) if nested.get("gives_bool") else asked
            func_name = self._security_user_call_key(expr_node)
            if func_name is not None and isinstance(expr_node.callee, MemberAccess):
                # Every earlier build called the chart method.
                self._security_requested_used = True
            if func_name is not None:
                literal = self._constant_round_literal(expr_node)
                if literal is not None:
                    return literal
                if argument_values is None:
                    arguments = self._security_arguments_ahead(expr_node, helper_binding_stack)
                    if arguments:
                        return self._security_call_with_value_arguments(
                            expr_node, arguments, sec_id, ta_range, ta_results, resolving,
                            security_mutable_names, helper_binding_stack, emitted_lines)
                    if self._security_waits_in_arm(
                            expr_node, sec_id, helper_binding_stack, emitted_lines):
                        return self._security_at_its_place(
                            lambda lines: self._ordinary_security_expr(
                                sec_id, expr_node, ta_range, ta_results, resolving,
                                security_mutable_names, helper_binding_stack, lines))
                if id(expr_node) in self._security_arg_inventory.get(sec_id, {}):
                    # Reach shared refusals before a linear helper's eager TA
                    # or loop emission, in legacy mode as well as requested.
                    self._collect_security_ohlc_hist_fields(
                        expr_node, helper_binding_stack)
                cells = self._security_arg_histories.get(sec_id, {})
                sampled_site = any(key[0] == id(expr_node) for key in cells)
                sample_key = (id(expr_node), self._security_binding_stack_signature(
                    helper_binding_stack))
                if sample_key in self._security_arg_call_values:
                    return self._security_arg_call_values[sample_key]
                # By the written call: the inner one of ``f(f(close))`` is
                # reached through the outer body's parameter.
                call_key = f"func:{func_name}:{id(expr_node)}"
                if call_key in resolving:
                    self._codegen_error(
                        expr_node,
                        "request.security helper functions must not recurse while building a security context",
                    )
                shared = getattr(self, "_security_shared_calls", None)
                share_key = None
                if shared is not None:
                    # A pure call reached again with the same arguments reads
                    # what its first reach spelled (``_security_share_pure_call``).
                    share_key = self._security_shared_call_key(expr_node, helper_binding_stack)
                    if share_key is not None and share_key in shared:
                        return shared[share_key]
                resolving.add(call_key)
                plan = self._security_helper_call_plan(
                    expr_node,
                    helper_binding_stack,
                )
                frame = plan["binding_stack"][-1]

                def argument_value(arg, stack, target_lines):
                    if argument_values and id(arg) in argument_values:
                        return argument_values[id(arg)].current
                    return self._build_security_expr(
                        sec_id, arg, ta_range, ta_results, resolving,
                        security_mutable_names, stack, target_lines)

                if argument_values:
                    for callee_frame in plan["binding_stack"][len(helper_binding_stack):]:
                        for param, arg in callee_frame.items():
                            if id(arg) in argument_values:
                                callee_frame.samples[param] = argument_values[id(arg)]
                sparse_body = self._security_sparse_call_prelude(
                    sec_id, plan["binding_stack"], len(helper_binding_stack),
                    argument_value)
                enclosing_lines = emitted_lines
                if sparse_body is not None:
                    emitted_lines = sparse_body
                sampled_call_ids = {key[0] for key in cells}
                sampled_arguments = {
                    parameter: argument
                    for parameter, argument in frame.items()
                    if (id(expr_node), parameter) not in cells
                    and sampled_call_ids.intersection(self._security_subtree_ids(argument))
                } if cells else {}
                has_samples = sampled_site or bool(sampled_arguments)
                if has_samples and emitted_lines is None:
                    self._security_refuse_without_lines(expr_node)
                # A call's arguments execute in its caller scope, before its
                # body selects an arm or reads a parameter more than once.
                # Runtime values do not replace the ASTs that key TA variants.
                for parameter, argument_node in sampled_arguments.items():
                    argument = argument_value(argument_node, frame.caller_stack, emitted_lines)
                    name = self._security_next_inline_name(sec_id, func_name, parameter)
                    emitted_lines.append(f"        const auto {name} = {argument};")
                    frame.samples[parameter] = _SecurityArgumentSample(name, None)
                for parameter in plan["func_info"].node.params:
                    cell = cells.get((id(expr_node), parameter))
                    if cell is None:
                        continue
                    if emitted_lines is None:
                        self._security_refuse_without_lines(expr_node)
                    argument = argument_value(frame[parameter], frame.caller_stack, emitted_lines)
                    current = f"{cell.member}_value"
                    emitted_lines.append(f"        const double {current} = {argument};")
                    self._emit_security_series_value(
                        sec_id, cell.member, current, "        ", emitted_lines,
                        single_push=True,
                    )
                    frame.samples[parameter] = _SecurityArgumentSample(current, cell.member)
                    # Activate the evaluator's existing mixed-clock guard.
                    self._security_requested_used = True
                # State the body keeps runs with this call when the call is
                # sparse, and with the requested bar otherwise.
                outer_clock = getattr(self, "_security_call_clock", None)
                call_clock = None
                if sparse_body is not None:
                    call_clock = self._security_sparse_call_clock(
                        sec_id, plan["binding_stack"], enclosing_lines)
                    self._security_call_clock = call_clock
                opened_ta = ()
                try:
                    # Inside a sparse call, the ta.* variants the evaluator
                    # did not compute where it opens are computed where this
                    # call does, on the sparse call's clock.
                    opened_ta = self._security_open_call_ta(
                        sec_id, plan["binding_stack"], ta_results,
                        security_mutable_names, emitted_lines)
                    if plan["mode"] == "expr":
                        func_node = plan["func_info"].node
                        marks = self._security_marks_before(
                            sec_id, func_node, func_node.body[0], ta_results,
                            plan["binding_stack"])

                        def one_statement(target_lines):
                            with self._security_marks_ahead(
                                    sec_id, marks, ta_results, resolving, security_mutable_names,
                                    plan["binding_stack"], target_lines, "        "):
                                return self._build_security_expr(
                                    sec_id,
                                    plan["expr"],
                                    ta_range,
                                    ta_results,
                                    resolving,
                                    security_mutable_names,
                                    plan["binding_stack"],
                                    target_lines,
                                )

                        resolved = (self._security_at_its_place(one_statement) if marks
                                    else one_statement(emitted_lines))
                    else:
                        if emitted_lines is None:
                            self._security_refuse_without_lines(expr_node)
                        resolved = self._emit_security_linear_helper_call(
                            sec_id,
                            plan,
                            ta_results,
                            security_mutable_names,
                            emitted_lines,
                            resolving,
                        )
                finally:
                    self._security_call_clock = outer_clock
                    for opened_key in opened_ta:
                        ta_results.pop(opened_key, None)
                resolving.remove(call_key)
                if has_samples and sparse_body is None:
                    # One written call is one runtime result per evaluation.
                    # Distinct AST sites never use the pure-call value key.
                    prefix = (
                        next(cell.member for key, cell in cells.items()
                             if key[0] == id(expr_node))
                        if sampled_site else
                        self._security_next_inline_name(sec_id, func_name, "arguments"))
                    result = f"{prefix}_result"
                    emitted_lines.append(f"        const auto {result} = {resolved};")
                    resolved = self._security_arg_call_values[sample_key] = result
                if share_key is not None:
                    resolved = shared[share_key] = self._security_share_pure_call(
                        sec_id, resolved
                    )
                if sparse_body is not None:
                    if call_clock["used"]:
                        # C++ locals are scoped to each lowering. Persistent
                        # cells and the decision to open them belong to the
                        # written call, including across disjoint blocks.
                        open_, ran, dup, slot = (
                            call_clock[k] for k in ("open", "ran", "dup", "slot"))
                        self._security_call_clocks.setdefault(open_, (ran, dup))
                        sparse_body.insert(
                            0, f"        const bool {slot} = !{open_} && !({dup} && {ran}); "
                               f"{ran} = true;")
                    # The argument and the entire body execute inside the
                    # caller's ?:, &&, ||, branch or loop, even for a body
                    # that emits local declarations before its result.
                    resolved = "([&]() {\n" + "\n".join(sparse_body) + f"\nreturn {resolved}; }}())"
                return resolved

        if (
            isinstance(expr_node, FuncCall)
            and isinstance(expr_node.callee, MemberAccess)
            and isinstance(expr_node.callee.object, Identifier)
            and expr_node.callee.object.name == "math"
            and not self._builds_own_type(expr_node.callee.member, "math")
        ):
            # A rolling/stateful math reducer (e.g. math.sum -> math::Sum) is
            # precomputed into a committed _secval_* by the security TA
            # machinery, exactly like a ta.* call. Return that committed value
            # instead of falling through to _build_security_math_call, whose
            # inline lowering only covers scalar math. Scalar math
            # (abs/round/min/max/...) is not a TA site, so this is a no-op.
            math_site = self._get_ta_site(expr_node)
            if math_site is not None:
                math_idx = self._ta_index_by_site_id.get(id(math_site))
                math_sig = self._security_binding_stack_signature(helper_binding_stack)
                if math_idx is not None:
                    self._security_note_ta_read((math_idx, math_sig))
                if math_idx is not None and (math_idx, math_sig) in ta_results:
                    return ta_results[(math_idx, math_sig)]
            if math_site is None:
                return self._build_security_math_call(
                    sec_id,
                    expr_node.callee.member,
                    expr_node,
                    ta_range,
                    ta_results,
                    resolving,
                    security_mutable_names,
                    helper_binding_stack,
                    emitted_lines,
                )
            # A reducer the prologue left to a multi-statement helper (math.sum)
            # is computed where the helper is inlined, as any TA site below.

        if (isinstance(expr_node, FuncCall) and not expr_node.kwargs
                and len(expr_node.args) == 1
                and self._resolve_callee(expr_node.callee) in (("int", None), ("float", None))
                and expr_node.callee.name not in self._func_names
                and not self._security_requested_calls
                and self._security_reads_helper_binding(expr_node.args[0], helper_binding_stack)):
            # ``int(math.round(_len / 2.0))``, a helper local a TA length reads:
            # its argument names a helper's parameter or local, which the
            # expression visitor below renders as an unknown variable where it
            # hands no name back to this builder (``_security_fallback_owns``).
            x = self._build_security_expr(
                sec_id, expr_node.args[0], ta_range, ta_results, resolving,
                security_mutable_names, helper_binding_stack, emitted_lines,
            )
            if expr_node.callee.name == "float":
                x = self._security_float_cpp(x, expr_node.args[0], helper_binding_stack)
                return f"(double)({x})"
            return na_preserving_int_cast(x, self._int_cast_cpp_type(expr_node))

        site = self._get_ta_site(expr_node)
        if site:
            idx = self._ta_index_by_site_id.get(id(site))
            # Replay adds one frame of runtime locals (e.g. the loop counter)
            # absent from the lazy walk. Match the site's guarded and eager
            # variants using their collected frames, but render arguments
            # with all locals in scope.
            variant_stack = helper_binding_stack
            if (idx in getattr(self, "_security_lazy_ta_indices", ())
                    and variant_stack
                    and not isinstance(variant_stack[0], _SecurityHelperArgumentFrame)):
                variant_stack = variant_stack[1:]
            sig = self._security_binding_stack_signature(variant_stack)
            if idx is not None:
                result_key = (idx, sig)
                self._security_note_ta_read(result_key)
                if result_key in ta_results:
                    return ta_results[result_key]
                repeated = getattr(self, "_security_repeated_ta", None)
                if repeated and result_key in repeated:
                    return self._security_read_owned_ta(
                        sec_id, idx, repeated[result_key], helper_binding_stack,
                        ta_results, security_mutable_names, None,
                        slot_is_new=self._security_sample_is_new_cpp(
                            sec_id, repeated[result_key]["member_name"]))
                owned = getattr(self, "_security_call_ta", None)
                if owned and result_key in owned and self._security_loop is None:
                    return self._security_read_owned_ta(
                        sec_id, idx, owned[result_key], helper_binding_stack,
                        ta_results, security_mutable_names, None)
            sec_name = self._security_ta_variant_names.get(
                (sec_id, idx, sig),
                f"_sec{sec_id}_{site.member_name}",
            )

            def step() -> str:
                compute_args = self._security_ta_compute_args_for_site(
                    sec_id,
                    site,
                    ta_results,
                    security_mutable_names,
                    helper_binding_stack,
                    emitted_lines,
                )
                if getattr(self, "_security_loop", None) is not None and helper_binding_stack:
                    # A global's own TA call, read in the loop, has no stack.
                    return self._security_loop_ta(sec_id, site, sec_name, compute_args)
                is_new = self._security_sample_is_new_cpp(sec_id, sec_name)
                return f"({is_new} ? {sec_name}.compute({compute_args}) : {sec_name}.recompute({compute_args}))"

            return self._staged_call_expr(expr_node, step)

        # The expression visitor renders this node on the chart's terms. Every
        # node below it that this builder lowers itself -- a user function or
        # method call, a TA site, a helper-bound name, requested-bar history --
        # is handed back through the frame (``_security_fallback_delegate``),
        # so ``nz(f())`` inlines ``f`` on the requested bar instead of calling
        # the chart-bar method. A method call that reaches this point is
        # refused there and stays on the chart alone. If another operand
        # requires chart evaluation, the visitor keeps the entire subtree on
        # the chart's terms.
        args = (
            sec_id,
            ta_range,
            ta_results,
            resolving,
            security_mutable_names,
            helper_binding_stack,
            emitted_lines,
        )
        self._security_warn_chart_call(expr_node)
        tuple_history = self._security_check_tuple_element_history(
            expr_node, sec_id, helper_binding_stack,
        )
        if self._security_requested_calls and self._security_user_call_site(expr_node):
            return self._security_chart_call(expr_node, args)
        operands = (self._security_array_operands(expr_node, helper_binding_stack)
                    if self._security_requested_calls and tuple_history is None
                    and argument_values is None else None)
        if operands is not None and self._security_looks_up(expr_node):
            return self._security_looked_up_value(expr_node, args, operands)
        if operands is not None:
            # A collection is made, and read, from values of the requested bar.
            # One of them that only the chart knows leaves the others there;
            # one that cannot be worked out here leaves this call alone as it
            # was (``_emit_security_evaluator_with_chart_fallback``).
            active = getattr(self, "_security_array_inputs_active", False)
            self._security_array_inputs_active = True
            try:
                return self._security_render_fallback(
                    expr_node, args, set(), parts=frozenset(map(id, operands)))
            except Exception as error:
                if getattr(error, "requested_call", None) is None:
                    error.requested_call = expr_node
                raise
            finally:
                self._security_array_inputs_active = active
        chart: set[int] = set()
        # Nothing a fixed argument reads differs on the chart's bar.
        if self._security_requested_calls and not self._security_fixed_argument:
            chart_read = (
                "history it does not keep on the requested clock"
                if tuple_history is not None else self._security_root_chart_read(
                    expr_node, helper_binding_stack, sec_id, security_mutable_names,
                    argument_values or (),
                )
            )
            if chart_read is not None:
                # The requested bar's own time finds the value of a request
                # without bars of its own.
                own_value = self._security_told_at_close(sec_id, expr_node) is not None
                if self._security_requested_used and not own_value:
                    # Beside, or inside, what the evaluator already inlined.
                    self._codegen_error(
                        expr_node, f"the payload reads {chart_read} on the chart's bar"
                    )
                if tuple_history is None:
                    self._security_check_tuple_element_history(
                        expr_node, sec_id, helper_binding_stack, on_chart=True)
                # Rendered as every earlier build did, its calls on the chart;
                # the evaluator keeps the requested lowering only if it
                # inlines nothing else.
                chart = self._security_subtree_ids(expr_node)
                # A parameter is no name of the chart's code: the builder
                # writes it, as it does for a user call that stays there.
                for part, _depth in iter_ast_nodes(expr_node):
                    name = part.object if isinstance(part, Subscript) else part
                    if (isinstance(name, Identifier)
                            and not self._security_identifier_is_global_binding(name)
                            and isinstance(self._security_lookup_helper_binding(
                                name.name, helper_binding_stack), ASTNode)):
                        chart.discard(id(part))
                for call in self._security_user_call_sites(expr_node):
                    self._security_warn_chart_call(
                        call,
                        f"the expression around it reads {chart_read} on the chart's bar"
                        if self._security_call_inlinable(call) else None,
                    )
                    if own_value and self._security_call_has_state(call):
                        # The chart's function counts on for this request, too.
                        self._security_call_on_chart = True
                if not own_value:
                    self._security_note_chart_read(
                        expr_node, f"the payload reads {chart_read} on the chart's bar"
                    )
        if chart or not (self._security_requested_calls or self._security_fixed_argument):
            self._security_check_chart_variables(expr_node, args, chart)
        looks_up = self._security_looks_up(expr_node)
        names = self._security_fixed_names(expr_node) if looks_up else frozenset()
        value = self._security_render_fallback(
            expr_node, args, chart - names, parts=names, values=argument_values)
        if looks_up and self._security_waits_for_lines(expr_node, names, security_mutable_names):
            # An empty name, or a function that reads one, can stand for another symbol.
            unasked = "na<double>()"
            if RECORDED_KEY_ANNOTATION in (expr_node.annotations or {}):
                # Nothing is looked up on such a bar, so no data is missing there either.
                unasked = f"(_pf_rec_missing_{self._recorded_site(expr_node)} = false, {unasked})"
            return f"(_inputs_initialized_ ? {value} : {unasked})"
        return value

    def _security_check_tuple_element_history(
        self, root, sec_id: int, helper_binding_stack=None, on_chart: bool = False
    ) -> Subscript | None:
        """The history of a tuple declaration's element that the expression
        visitor reads, directly or through a global's value, is the chart's:
        of one without a slot on the requested bars, or of any if ``on_chart``
        (all of ``root`` stays on the chart's bar). Warned. Refused, as the
        builder refuses the bare form, where every earlier build failed to
        compile it: a TA tuple's element outside a user call's arguments, its
        site in the requested history and reached by no multi-statement
        helper, whose struct result the evaluator then pushed into a
        ``Series<double>`` (``_emit_security_ta_hist_pushes`` skips it).
        Return the first chart history read so a global referring to it keeps
        the same fallback."""
        global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
        info = self._security_info_without_methods(self._security_eval_info[sec_id])
        hist = self._security_ta_hist_idx_by_sec.get(sec_id, ())
        helper_reached = {key[0] for key in info.get("inline_helper_ta_indices", [])}
        followed: set[tuple[str, bool]] = set()
        chart_history = None
        stack = [(root, False, helper_binding_stack)]
        while stack:
            n, in_call, bindings = stack.pop()
            if isinstance(n, (list, tuple, dict)):
                stack.extend(
                    (item, in_call, bindings)
                    for item in (n.values() if isinstance(n, dict) else n)
                )
                continue
            if not isinstance(n, ASTNode):
                continue
            if (isinstance(n, Identifier)
                    and self._security_identifier_is_global_binding(n)
                    and n.name in global_expr_map
                    and n.name not in self._global_mutable_infos
                    and (n.name, in_call) not in followed):
                # The visitor reads the global's chart value, its history too.
                followed.add((n.name, in_call))
                stack.append((global_expr_map[n.name], in_call, ()))
                continue
            if (isinstance(n, Subscript) and isinstance(n.object, Identifier)
                    and self._security_identifier_is_global_binding(n.object)
                    and n.object.name in self._direct_program_tuple_binding_names
                    and n.object.name not in self._global_mutable_infos
                    and (on_chart
                         or not (self._security_reads_global_history(sec_id, n)
                                 and self._security_fallback_owns(n, bindings or (), sec_id)))
                    and self._resolve_security_index_literal(n.index, bindings) != 0):
                name = n.object.name
                site = self._get_ta_site(global_expr_map.get(name))
                idx = self._ta_index_by_site_id.get(id(site)) if site is not None else None
                if (not in_call and idx in hist and idx not in helper_reached
                        and info["ta_variants"].get(idx)):
                    self._codegen_error(
                        n,
                        f"request.security payload reads the history of "
                        f"'{name}', an element of a tuple declaration",
                    )
                if chart_history is None:
                    chart_history = n
                warned = getattr(self, "_security_warned_tuple_history", None)
                if warned is None:
                    warned = self._security_warned_tuple_history = set()
                if id(n) not in warned:
                    warned.add(id(n))
                    self._codegen_warning(
                        n,
                        f"request.security payload reads the history of "
                        f"'{name}', an element of a tuple declaration, on "
                        "the chart's bar; TradingView reads it on the requested bar.",
                    )
            if (isinstance(n, FuncCall) and isinstance(n.callee, Identifier)
                    and n.callee.name in self._func_names):
                in_call = True
            stack.extend(
                (v, in_call, bindings) for k, v in vars(n).items() if k != "annotations"
            )
        return chart_history

    def _security_note_chart_read(self, node, reason: str) -> None:
        """Record the first thing the evaluator being emitted reads on the
        chart's terms (``_emit_security_evaluator_requested``)."""
        if self._security_requested_calls and self._security_chart_read is None:
            self._security_chart_read = (getattr(node, "loc", None), reason)

    def _security_switch_has_storage(self, node: SwitchStmt, mutable_names) -> bool:
        """Whether an arm of ``node`` writes one of the script's variables
        ``mutable_names`` or keeps a persistent one of its own, or its selector
        calls something that keeps a value: that runs once a bar, and the chain
        of ``?:`` would write it again for each case."""
        selector = node.expr
        if (selector is not None and not self._security_selection_has_block_arms(node)
                and (self._security_call_keeps_state(selector)
                     or any(self._get_ta_site(part) is not None
                            for part, _ in iter_ast_nodes(selector)))):
            return True
        return any(
            (isinstance(child, Assignment)
             and isinstance(child.target, Identifier)
             and child.target.name in mutable_names
             and (info := self._global_mutable_infos.get(child.target.name)) is not None
             and ValueBindings.write_declaration(child.target)
             == (id(info.decl_node), child.target.name))
            or (isinstance(child, VarDecl) and (child.is_var or child.is_varip))
            for child, _ in iter_ast_nodes(node))

    def _security_missing_arm(self, node: IfStmt | SwitchStmt):
        """What ``node`` gives where none of its arms runs: false for a bool, as
        on the chart, and else na."""
        return (BoolLiteral(value=False, loc=node.loc) if self._security_chooses_bool(node)
                else NaLiteral(loc=node.loc))

    def _security_chooses_bool(self, node: IfStmt | SwitchStmt) -> bool:
        """Whether ``node`` gives a bool. One arm tells it, as all of them have
        one type. A name of a requested function stands for what it was given."""
        leaves = self._selection_leaf_arms(node)
        if any(kind == PineType.BOOL for _arm, kind in leaves):
            return True
        pending = [(arm, self._security_names) for arm, _kind in leaves]
        seen: dict[tuple, tuple] = {}
        while pending:
            value, names = self._security_held(*pending.pop())
            if isinstance(value, str):
                held = self._security_local_cpp_types.get(value)
            elif (id(value), id(names)) in seen:
                continue
            else:
                # Both are kept, so that their ids name no others.
                seen[id(value), id(names)] = value, names
                if isinstance(value, Ternary):
                    pending += (value.true_val, names), (value.false_val, names)
                    continue
                held = self._security_in(names, self._infer_type, value)
            if held == "bool":
                return True
        return False

    def _security_switch_as_ternary(self, node: SwitchStmt):
        """``node``'s value as nested ternaries: each case's arm when its
        value equals the selector (or its condition holds, with no
        selector), else the default arm, else ``_security_missing_arm``. This
        is the original single-expression route; block arms are dispatched
        before it."""
        def arm(body: list):
            if len(body) != 1 or not isinstance(body[0], ExprStmt):
                self._codegen_error(
                    node,
                    "request.security helper switch arms must each be one expression",
                    hint="Compute a multi-statement arm in its own helper, or on the chart.",
                )
            return body[0].expr

        value = arm(node.default_body) if node.default_body else self._security_missing_arm(node)
        for case_expr, body in reversed(node.cases):
            condition = (case_expr if node.expr is None else
                         BinOp(left=node.expr, op="==", right=case_expr, loc=case_expr.loc))
            value = Ternary(condition=condition, true_val=arm(body), false_val=value,
                            loc=node.loc)
        return value

    def _security_own_histories(self, stack) -> dict[str, bool]:
        """Each variable that a function of the request declares, and whether
        the request keeps its past. Another variable of the same name can have
        a past where this one has none."""
        bound = {name: self._security_lookup_helper_binding(name, stack)
                 for frame in stack or () for name in frame}
        return {name: self._security_series_binding_target(value) is not None
                for name, value in bound.items() if isinstance(value, str)}

    def _security_render_fallback(self, expr_node, args: tuple, chart: set[int], *,
                                  render=None, parts=frozenset(), values=None) -> str:
        """``expr_node`` rendered by the expression visitor, handing back to
        the builder every node it owns outside ``chart``, and each of
        ``parts`` (``_security_array_operands``) whatever it is; ``values``
        holds the C++ it has written for operands already."""
        sec_id, _ta_range, _ta_results, _resolving, mutable_names, stack, _lines = args
        self._security_payload_depth += 1
        saved_frame = self._security_fallback_frame
        # Statements the builder has written for a call.
        finished: list[str] = []
        self._security_fallback_frame = {
            "root": expr_node,
            "memo": dict(values or {}),
            # Nodes the visitor keeps on the chart's terms.
            "chart": chart,
            "parts": parts,
            "args": args,
            "finished": finished,
        }
        saved_series = self._lexical_series_bindings
        self._lexical_series_bindings = {**saved_series, **self._security_own_histories(stack)}
        try:
            result = render() if render is not None else self._visit_expr(expr_node)
        finally:
            self._lexical_series_bindings = saved_series
            self._security_fallback_frame = saved_frame
            self._security_payload_depth -= 1
        result = self._security_own_flag_histories(result)
        if self._security_lowers_writes(sec_id):
            # The text is one function's: a name it declares is its own there,
            # whatever its callers and the script give the same name to.
            own = {name: bound for name, bound in (stack or ({},))[-1].items()
                   if isinstance(bound, str)}
            mutable_names, stack = set(mutable_names).difference(own), (own,)
        if not finished:
            return self._rewrite_security_cpp(result, sec_id, mutable_names, stack)
        # They name what they read already. A script variable called ``size``
        # is not the ``.size()`` in them.
        written = "|".join(re.escape(text) for text in sorted(finished, key=len, reverse=True))
        return "".join(
            part if index % 2 else self._rewrite_security_cpp(part, sec_id, mutable_names, stack)
            for index, part in enumerate(re.split(f"({written})", result)))

    def _security_requested_if_expr(self, node: IfStmt | SwitchStmt, args: tuple,
                                    expected_type: str | None = None) -> str:
        """Keep the statement emitter, with requested reads and lexical storage.

        Bind reads by AST identity, not by spelling: expanding a global's
        initializer must not capture an arm local with the same name.
        """
        self._security_check_block_local_history(node)
        saved = getattr(self, "_security_selection_context", None)
        reads = dict(saved["reads"]) if saved is not None else {}
        declarations = {}
        states = dict(saved["states"]) if saved is not None else {}
        types = dict(saved["types"]) if saved is not None else {}

        def walk(value, env):
            if isinstance(value, Identifier):
                if value.name in env:
                    reads[id(value)] = env[value.name]
                elif (value.name in args[4]
                      and self._security_identifier_is_global_binding(value)):
                    info = self._global_mutable_infos[value.name]
                    state = self._security_state_name(args[0], value.name)
                    current = f"{state}[0]" if info.is_series else state
                    reads[id(value)] = current
                    types[current] = self._security_cpp_type_for_mutable(value.name, info)
                    if info.is_series:
                        states[current] = state
            elif isinstance(value, Assignment) and isinstance(value.target, Identifier):
                walk(value.value, env)
                if value.target.name in env:
                    reads[id(value.target)] = env[value.target.name]
                    return
                bound = self._security_lookup_helper_binding_context(
                    value.target.name, args[5])
                if bound is not None and isinstance(bound[0], str):
                    series = self._security_series_binding_target(bound[0])
                    if series in self._security_persistent_helper_series:
                        current = self._security_helper_series_value(series, "0")
                        reads[id(value.target)] = current
                        states[current] = self._security_helper_series_ref(series)
                        types[current] = self._security_series_types.get(series, "double")
                elif value.target.name in args[4] and bound is None:
                    # The checked outer binding writes its request-owned state.
                    info = self._global_mutable_infos[value.target.name]
                    state = self._security_state_name(args[0], value.target.name)
                    current = f"{state}[0]" if info.is_series else state
                    reads[id(value.target)] = current
                    types[current] = self._security_cpp_type_for_mutable(value.target.name, info)
                    if info.is_series:
                        states[current] = state
            elif isinstance(value, IfStmt):
                walk(value.condition, env)
                block(value.body, env)
                block(value.else_body, env)
            elif isinstance(value, SwitchStmt):
                walk(value.expr, env)
                for case, body in value.cases:
                    walk(case, env)
                    block(body, env)
                block(value.default_body, env)
            elif isinstance(value, (ForStmt, ForInStmt, WhileStmt)):
                local = dict(env)
                if isinstance(value, ForStmt):
                    for header in (value.start, value.end, value.step):
                        walk(header, env)
                    local[value.var] = self._safe_name(value.var)
                elif isinstance(value, WhileStmt):
                    walk(value.condition, env)
                else:
                    walk(value.iterable, env)
                    for name in (value.vars or [value.var]):
                        if name:
                            local[name] = self._safe_name(name)
                block(value.body, local)
            elif isinstance(value, FuncCall):
                walk(value.args, env)
                walk(value.kwargs, env)
                if isinstance(value.callee, MemberAccess):
                    walk(value.callee.object, env)
            elif isinstance(value, ASTNode):
                for key, child in vars(value).items():
                    if key not in ("loc", "annotations", "callee"):
                        walk(child, env)
            elif isinstance(value, (list, tuple)):
                for child in value:
                    walk(child, env)
            elif isinstance(value, dict):
                for child in value.values():
                    walk(child, env)

        def block(body, outer):
            env = dict(outer)
            for stmt in body:
                if isinstance(stmt, VarDecl):
                    walk(stmt.value, env)
                    if stmt.is_var or stmt.is_varip:
                        name = self._security_local_series_name(
                            args[0], "selection", stmt, stmt.name, args[5])
                    else:
                        name = self._security_next_inline_name(args[0], "selection", stmt.name)
                    declarations[id(stmt)] = name
                    cpp_type = self._type_for_decl(stmt)
                    if stmt.is_var or stmt.is_varip:
                        self._security_register_helper_series(stmt, name)
                        cpp_type = self._security_series_types.get(name, cpp_type)
                        ref = self._security_helper_series_ref(name)
                        current = self._security_helper_series_value(name, "0")
                        states[current] = ref
                        env[stmt.name] = current
                    else:
                        env[stmt.name] = name
                    types[env[stmt.name]] = cpp_type
                elif isinstance(stmt, TupleAssign):
                    walk(stmt.value, env)
                    names = [self._security_next_inline_name(args[0], "selection", name)
                             for name in stmt.names]
                    declarations[id(stmt)] = names
                    parts = self._security_in(args[5], self._tuple_binding_cpp_types, stmt)
                    types.update(zip(names, parts))
                    env.update((raw, cpp) for raw, cpp in zip(stmt.names, names) if raw != "_")
                else:
                    walk(stmt, env)

        walk(node, {})
        self._security_selection_context = {
            "reads": reads, "declarations": declarations, "states": states,
            "types": types, "args": args,
        }
        try:
            # The visitor takes a bool parameter for a float.
            slot = (expected_type if expected_type
                    and expected_type.startswith("_PFArrayHistoryValue<") else
                    "bool" if self._security_in(args[5], self._security_chooses_bool, node)
                    else None)
            return self._security_render_fallback(
                node, args, set(), render=lambda: self._selection_value_expr(node, slot))
        finally:
            self._security_selection_context = saved

    def _security_collection_write_target(self, node):
        """Receiver of a mutating collection builtin, in either call syntax."""
        if (not isinstance(node, FuncCall) or not isinstance(node.callee, MemberAccess)
                or self._security_user_call_key(node) is not None):
            return None
        method, namespace = self._resolve_callee(node.callee)
        receiver = node.callee.object
        spec = self._type_spec_from_expr(receiver)
        kind = spec.kind if spec is not None else None
        if kind not in {"array", "matrix", "map"}:
            if namespace not in {"array", "matrix", "map"}:
                return None
            kind = namespace
            receiver = node.args[0] if node.args else node.kwargs.get("id")
        mutators = {
            "array": ARRAY_JOURNAL_DELTA_METHODS | ARRAY_JOURNAL_FULL_METHODS,
            "matrix": MATRIX_VOID_METHODS | {"remove_row", "remove_col", "concat"},
            "map": {"put", "put_all", "remove", "clear"},
        }
        return receiver if method in mutators[kind] else None

    def _security_check_outer_writes(self, node, mutable_names, binding_stack) -> None:
        """Check that outer stores write storage belonging to this request."""
        from ..diagnostic_codes import render_diagnostic

        saved = getattr(self, "_security_selection_context", None)
        active_calls = set()

        def origin(value, local):
            while isinstance(value, (MemberAccess, Subscript)):
                value = value.object
            if isinstance(value, Identifier):
                return local.get(value.name, value)
            return None

        def check(target, at, local, *, assignment=False):
            while isinstance(target, (MemberAccess, Subscript)):
                target = target.object
            if not isinstance(target, Identifier):
                return
            if target.name in local:
                if assignment or local[target.name] is None:
                    return
                target = local[target.name]
            if saved is not None and id(target) in saved["reads"]:
                # A nested selection can still write a declaration owned
                # by the enclosing requested selection.
                return
            bound = self._security_lookup_helper_binding_context(target.name, binding_stack)
            # A helper's persistent local is already bound to its
            # request-owned series; ordinary prefix locals are not.
            if bound is None:
                code = _selection_global_write_refusal(
                    target.name, mutable_names, self._global_mutable_infos,
                    assignment=assignment)
                if code is None:
                    return
            else:
                if isinstance(bound[0], str) and self._security_series_binding_target(
                        bound[0]) in self._security_persistent_helper_series:
                    return
                code = "PF-E3103"
            message, hint = render_diagnostic(code, {})
            self._codegen_error(at, message, hint=hint)

        def block(body, outer):
            local = dict(outer)
            for stmt in body or []:
                walk(stmt, local)
                if isinstance(stmt, VarDecl):
                    local[stmt.name] = origin(stmt.value, local)
                elif isinstance(stmt, TupleAssign):
                    local.update((name, None) for name in stmt.names)
                elif isinstance(stmt, Assignment) and isinstance(stmt.target, Identifier):
                    if stmt.target.name in local:
                        local[stmt.target.name] = origin(stmt.value, local)

        def walk(value, local):
            if isinstance(value, Assignment):
                check(value.target, value, local,
                      assignment=isinstance(value.target, Identifier))
                walk(value.value, local)
            elif isinstance(value, IfStmt):
                walk(value.condition, local)
                block(value.body, local)
                block(value.else_body, local)
            elif isinstance(value, SwitchStmt):
                walk(value.expr, local)
                for case, body in value.cases:
                    walk(case, local)
                    block(body, local)
                block(value.default_body, local)
            elif isinstance(value, (ForStmt, ForInStmt, WhileStmt)):
                inner = dict(local)
                if isinstance(value, ForStmt):
                    for header in (value.start, value.end, value.step):
                        walk(header, local)
                    inner[value.var] = None
                elif isinstance(value, ForInStmt):
                    walk(value.iterable, local)
                    inner.update((name, None) for name in (value.vars or [value.var]))
                else:
                    walk(value.condition, local)
                block(value.body, inner)
            elif isinstance(value, FuncCall):
                target = self._security_collection_write_target(value)
                if target is not None:
                    check(target, value.callee.object, local)
                key = self._security_user_call_key(value)
                if key is not None and key not in active_calls:
                    info, frames = self._security_bind_helper_args(value, binding_stack)
                    arguments = frames[-1]
                    if isinstance(value.callee, Identifier):
                        # The arguments a call writes and the defaults it leaves out.
                        arguments = {name: arg for frame in frames[len(binding_stack or ()):]
                                     for name, arg in frame.items()}
                    parameters = {name: origin(arguments.get(name), local)
                                  for name in info.node.params}
                    active_calls.add(key)
                    try:
                        block(info.node.body, parameters)
                    finally:
                        active_calls.remove(key)
                walk(value.args, local)
                walk(value.kwargs, local)
            elif isinstance(value, ASTNode):
                for key, child in vars(value).items():
                    if key not in ("loc", "annotations", "callee"):
                        walk(child, local)
            elif isinstance(value, (list, tuple)):
                for child in value:
                    walk(child, local)
            elif isinstance(value, dict):
                for child in value.values():
                    walk(child, local)

        walk(node, {})

    def _security_require_value(self, node) -> None:
        """A request can return neither a void result nor a table."""
        from ..diagnostic_codes import render_diagnostic

        # When na() observes tables, a constructor can supply an intermediate
        # argument. The table itself still cannot be the requested result.
        tables = self._observed_table_types
        if ((tables is not None and tables.type_of(node) == "table")
                or self._value_is_void(node)):
            message, hint = render_diagnostic("PF-E3102", {})
            self._codegen_error(node.callee if isinstance(node, FuncCall) else node,
                                message, hint=hint)

    def _value_is_void(self, node, bindings=None, *, tables: bool = False) -> bool:
        """Share requested-value classification with ordinary selection checks.

        A list denotes an arm body, including the bindings before its terminal.
        With ``tables`` a new table is a value: a variable can hold one, a
        request can't give one.
        """
        expressions = getattr(self.ctx, "global_expr_map", {}) or {}
        memo = BindingMemo()

        def block(body, bindings, active):
            if not body:
                return True
            local = dict(bindings[0])
            for stmt in body[:-1]:
                if isinstance(stmt, VarDecl):
                    local[stmt.name] = stmt.value
                elif isinstance(stmt, Assignment) and isinstance(stmt.target, Identifier):
                    local[stmt.target.name] = stmt.value
            # The token belongs to this block, even after its temporary
            # dictionary goes out of scope. Two arms may shadow the same name.
            return void(body[-1], (local, object()), active)

        def void(value, bindings, active):
            if value is None:
                return False
            if id(value) in active:
                memo.cuts += 1
                return False
            active = active | {id(value)}
            if isinstance(value, ExprStmt):
                return void(value.expr, bindings, active)
            if isinstance(value, (VarDecl, Assignment)):
                return void(value.value, bindings, active)
            if isinstance(value, Identifier):
                names, scope = bindings
                bound = names.get(value.name)
                if bound is None and self._security_identifier_is_global_binding(value):
                    bound = expressions.get(value.name)
                if bound is None:
                    return False
                return memo.read((scope, value.name, id(bound)),
                                 lambda: void(bound, bindings, active), cycle=False)
            if isinstance(value, (IfStmt, SwitchStmt)):
                arms = ([value.body, value.else_body] if isinstance(value, IfStmt)
                        else [body for _, body in value.cases] + [value.default_body])
                # An omitted arm supplies na; an authored void arm supplies no
                # value and cannot be substituted for that missing value.
                present = [body for body in arms if body]
                return not present or any(block(body, bindings, active) for body in present)
            if isinstance(value, Ternary):
                return (void(value.true_val, bindings, active)
                        or void(value.false_val, bindings, active))
            if isinstance(value, TupleLiteral):
                return any(void(part, bindings, active) for part in value.elements)
            if isinstance(value, FuncCall):
                if any(void(arg, bindings, active)
                       for arg in (*value.args, *value.kwargs.values())
                       if isinstance(arg, ASTNode)):
                    return True
                key = self._security_user_call_key(value)
                if key is not None:
                    info = self._func_info_map[key]
                    if info.node is not None:
                        return memo.read(("function", key),
                                         lambda: block(info.node.body, ({}, None), active),
                                         cycle=False)
                if tables and self._makes_table(value):
                    return False
                name, namespace = self._resolve_callee(value.callee)
                return (self._call_is_void(value) or self._is_skip_expr(value)
                        or self._is_void_table_call(value)
                        or sigs.get_return_type(namespace, name, len(value.args)) == PineType.VOID)
            return False

        local = ({} if bindings is None else bindings, object())
        return (block(node, local, set()) if isinstance(node, list)
                else void(node, local, set()))

    def _emit_security_selection_stmt(self, node, lines, pad) -> bool:
        """Emit a selection's bindings without touching chart member storage."""
        context = getattr(self, "_security_selection_context", None)
        if context is None:
            return False
        args = context["args"]

        def build(value, expected_type=None):
            # Statements emitted by an inlined helper belong inside this arm,
            # rather than ahead of the selection in the evaluator prologue.
            local_lines = []
            cpp = self._build_security_expr(
                args[0], value, *args[1:6], local_lines, expected_type=expected_type)
            lines.extend(pad + line for line in local_lines)
            return cpp

        if isinstance(node, VarDecl) and id(node) in context["declarations"]:
            name = context["declarations"][id(node)]
            cpp_type = self._security_series_types.get(name) or self._type_for_decl(node)
            with self._security_array_typed(node):
                value = build(node.value, cpp_type)
            value = self._security_local_value(value, node.value, cpp_type, args[5])
            if node.is_var or node.is_varip:
                self._security_series_tf_emitted_state.add((args[0], id(node)))
                ref = self._security_helper_series_ref(name)
                if self._security_loop is not None:
                    lines.append(pad + self._security_loop_slot(args[0], ref, value))
                    return True
                lines.extend(self._security_arm_var(args[0], name, value, pad, node.is_varip))
                return True
            lines.append(f"{pad}{cpp_type} {name} = {value};")
            return True
        if isinstance(node, TupleAssign) and id(node) in context["declarations"]:
            value = build(node.value)
            temporary = self._security_next_inline_name(args[0], "selection", "tuple")
            lines.append(f"{pad}auto {temporary} = {value};")
            fields = self._security_tuple_value_fields(node.value, args[5])
            for index, (raw, name) in enumerate(zip(node.names, context["declarations"][id(node)])):
                if raw != "_":
                    element = (f"{temporary}.{fields[index]}" if fields is not None
                               else f"std::get<{index}>({temporary})")
                    lines.append(f"{pad}auto {name} = {element};")
            return True
        if isinstance(node, Assignment) and id(node.target) in context["reads"]:
            name = context["reads"][id(node.target)]
            cpp_type = context["types"].get(name)
            ref = context["states"].get(name)
            value = build(node.value, cpp_type if node.op == ":=" else None)
            rhs = (value if node.op == ":="
                   else self._index_int_update(node.target, node.op, node.value, name, value)
                   if self._index_int_width(node.target) is not None
                   else self._compound_assign_rhs(
                       name, node.op, value, node.target, node.value, series_type=cpp_type))
            if rhs is None and ref is not None:
                rhs = f"({name} {node.op[0]} {value})"
            if rhs is not None:
                if node.op == ":=":
                    rhs = self._security_local_value(rhs, node.value, cpp_type, args[5])
                elif cpp_type in ("int", "int64_t"):
                    rhs = self._coerce_int_slot(
                        rhs, node.value, cpp_type, value_is_double=True)
                lines.append(f"{pad}{ref}.update({rhs});" if ref is not None
                             else f"{pad}{name} = {rhs};")
            else:
                lines.append(f"{pad}{name} {node.op} {value};")
            return True
        return False

    def _security_selection_local_member_names(self) -> set[str]:
        """Arm-only ordinary declarations need no chart member storage."""
        from ..block_locals import decl_key

        expressions = getattr(self.ctx, "global_expr_map", {}) or {}
        pending = [node for info in self._security_eval_info
                   for node in (info.get("expr_node"), info.get("tf_node"),
                                info.get("symbol_node")) if node is not None]
        # The evaluator records keep the original payload in the call table.
        pending.extend(item.get("expr_node") for item in self._security_calls)
        seen = set()
        local_decls = set()
        names = set()
        while pending:
            root = pending.pop()
            if not isinstance(root, ASTNode) or id(root) in seen:
                continue
            seen.add(id(root))
            for node, _ in iter_ast_nodes(root):
                if isinstance(node, (IfStmt, SwitchStmt)):
                    for child, _ in iter_ast_nodes(node):
                        if isinstance(child, VarDecl) and not child.is_var and not child.is_varip:
                            local_decls.add(decl_key(child) or id(child))
                            names.add(child.name)
                elif (isinstance(node, Identifier) and node.name in expressions
                      and self._security_identifier_is_global_binding(node)):
                    pending.append(expressions[node.name])
        # An evaluator may use a copy of the original arm. Keep a chart
        # member if any other declaration owns the same spelling.
        if names:
            for statement in self.ctx.ast.body:
                if isinstance(statement, (FuncDef, MethodDef)):
                    continue
                for decl, _ in iter_ast_nodes(statement):
                    if isinstance(decl, VarDecl) and (decl_key(decl) or id(decl)) not in local_decls:
                        names.discard(decl.name)
        return names - self._direct_program_binding_names - set(self.ctx.series_vars)

    def _security_root_chart_read(
        self,
        root,
        helper_binding_stack: tuple[dict[str, ASTNode], ...],
        sec_id: int,
        mutable_names: set[str],
        values=(),
    ) -> str | None:
        """What a node the builder renders through the expression visitor
        reads on the chart's terms besides the nodes it hands back to the
        builder, or None: only pure calls (``nz``, ``math.*``, ``str.*``),
        literals, namespace constants, per-run values, mutable globals the
        evaluator replays (with their history), and names it spells from the
        requested bar may surround a call inlined there. Anything else --
        a global, history the builder does not own, ``bar_index``,
        chart position -- would put two bars side by side. A user call the
        evaluator refused is not such a read: it stays on the chart by itself,
        with its own warning (``_security_chart_call``). The builder has
        written the operands in ``values`` already. Where a function's own
        writes are lowered, a builtin call on collections reads no chart bar
        unless one of them is the script's."""
        stack = [root]
        while stack:
            n = stack.pop()
            if isinstance(n, (list, tuple)):
                stack.extend(n)
                continue
            if isinstance(n, dict):
                stack.extend(n.values())
                continue
            if not isinstance(n, ASTNode):
                continue
            if id(n) in values:
                continue
            if n is not root and self._security_fallback_owns(n, helper_binding_stack, sec_id):
                continue
            if isinstance(n, (NumberLiteral, StringLiteral, BoolLiteral, NaLiteral, ColorLiteral)):
                continue
            if isinstance(n, BinOp):
                stack.extend((n.left, n.right))
                continue
            if isinstance(n, UnaryOp):
                stack.append(n.operand)
                continue
            if isinstance(n, Ternary):
                stack.extend((n.condition, n.true_val, n.false_val))
                continue
            if isinstance(n, Identifier):
                # A name no helper binds is the visitor's global (a method
                # default carries no binding scope).
                bound = (
                    None
                    if self._security_identifier_is_global_binding(n)
                    else self._security_lookup_helper_binding_context(
                        n.name, helper_binding_stack
                    )
                )
                if bound is None and (
                    ValueBindings.namespace_name(n) in _SECURITY_REQUESTED_NAMES
                    or n.name in mutable_names
                    or self._expr_is_stable(n)
                ):
                    continue
                return f"'{n.name}'"
            if isinstance(n, MemberAccess):
                namespace = ValueBindings.namespace_name(n.object)
                if (self._builtin_constant(n) is not None
                        or _is_fixed_member(n, ())
                        or (namespace, n.member) in STREAM_MEMBERS
                        or namespace in _SECURITY_PURE_MEMBER_NAMESPACES
                        or namespace in _SECURITY_REQUESTED_NAMESPACES
                        # A member of the script's own enum is a constant.
                        or (namespace is not None
                            and n.member in self._enum_defs.get(namespace, ()))):
                    continue
            if isinstance(n, FuncCall) and not self._security_user_call_site(n):
                operands = (self._security_array_operands(n, helper_binding_stack)
                            if n is root else None)
                if operands is not None:
                    stack.extend(operands)
                    continue
                func_name, namespace = self._resolve_callee(n.callee)
                if ((namespace is None and func_name in _SECURITY_PURE_CALLS)
                        or namespace in _SECURITY_PURE_CALL_NAMESPACES
                        or _is_pure_call(n.callee)
                        or self._effect_builtin_callee(n)[1] in _SECURITY_REQUESTED_NAMESPACES):
                    stack.extend(n.args)
                    stack.extend(n.kwargs.values())
                    continue
                call = (self._security_collection_call(n)
                        if self._security_lowers_writes(sec_id) else None)
                if call is not None:
                    operands = [call[1], *call[2]]
                    own = helper_binding_stack[-1] if helper_binding_stack else {}
                    for operand in operands:
                        # A method call spells its collection by name, which
                        # must be a local here. The chart fills the script's.
                        if isinstance(operand, Identifier) and (
                                not isinstance(own.get(operand.name), str)
                                if operand is n.callee.object
                                else self._security_identifier_is_global_binding(operand)
                                and self._infer_type(operand) not in _SECURITY_SCALAR_CPP):
                            return f"'{operand.name}'"
                    stack.extend(operands)
                    continue
                return f"'{namespace + '.' if namespace else ''}{func_name}'"
            if isinstance(n, FuncCall):
                # Refused on the requested bar: it stays on the chart alone.
                continue
            if isinstance(n, Subscript):
                obj = n.object
                if (isinstance(obj, Identifier)
                        and self._security_identifier_is_global_binding(obj)
                        and obj.name in mutable_names
                        and (info := self._global_mutable_infos.get(obj.name)) is not None
                        and info.is_series):
                    # The visitor renders this history, and its receiver is
                    # rewritten to this request's Series. It is requested
                    # history even though the builder delegates it.
                    stack.append(n.index)
                    continue
                return "history it does not keep on the requested clock"
            return f"a {type(n).__name__}"
        return None

    def _security_user_call_sites(self, node) -> list:
        """Every user call under ``node``, itself included."""
        found = []
        stack = [node]
        while stack:
            n = stack.pop()
            if isinstance(n, (list, tuple)):
                stack.extend(n)
            elif isinstance(n, dict):
                stack.extend(n.values())
            elif isinstance(n, ASTNode):
                if self._security_user_call_site(n):
                    found.append(n)
                stack.extend(v for k, v in vars(n).items() if k != "annotations")
        return found

    def _security_bound_subscript_type(self, node, bindings) -> str | None:
        """Physical type of a helper's ``v[k]`` bound to a sampled global."""
        if not (isinstance(node, Subscript) and isinstance(node.object, Identifier)
                and getattr(self, "_security_bound_history_globals", None)
                and not self._security_identifier_is_global_binding(node.object)):
            return None
        binding = self._security_lookup_helper_binding_context(node.object.name, bindings)
        if binding is None:
            return None
        receiver = binding[0]
        if isinstance(receiver, Subscript):
            receiver = receiver.object
        if (isinstance(receiver, Identifier)
                and self._security_identifier_is_global_binding(receiver)):
            globals_ = self._security_bound_history_globals.get(self._security_arg_history_sec, {})
            if receiver.name in globals_:
                return self._security_bound_history_type(receiver)
        return None

    def _security_reads_double_history(self, node) -> bool:
        """An earlier value that the evaluator reads as a double: a global's
        (``_emit_security_expr_hist_members``) or an earlier ``bar_index``."""
        return (isinstance(node, Subscript)
                and (id(node) in getattr(self, "_security_double_hist_nodes", ())
                     or (self._security_is_bar_index(node.object)
                         and getattr(self, "_security_arg_history_sec", None)
                         in getattr(self, "_security_bar_index_secs", ()))))

    def _security_emits_double(
        self,
        node,
        helper_binding_stack: tuple[dict[str, ASTNode], ...] | None,
        depth: int = 0,
    ) -> bool:
        """``_emitted_value_is_double`` for a requested-context operand, read
        the way the builder lowers it: a helper-bound name reads its
        argument's (or evaluator local's) C++ type, an immutable global the
        builder re-evaluates reads its value, and a user call it inlines reads
        its final expression -- the chart's inference knows none of them. A name
        that is a float has a double for a whole number (``_security_float_slot``)."""
        if node is None or depth > 64:
            return False
        if self._index_int_target(node):
            return True
        width = self._security_in(helper_binding_stack, self._index_int_read_type, node)
        if width is not None:
            return width == "double"
        series_type = self._security_bound_series_type(node, helper_binding_stack)
        if series_type is not None:
            return series_type == "double"
        bound_type = self._security_bound_subscript_type(node, helper_binding_stack)
        if bound_type is not None:
            return bound_type == "double"
        if isinstance(node, Identifier):
            sample = self._security_sampled_argument(
                node.name, helper_binding_stack, type_query=True)
            if sample is not None and not sample.held:
                return sample.completed_type in (None, "double")
        history_type = self._security_sparse_history_type(node, helper_binding_stack)
        if history_type is not None:
            return history_type == "double"
        if self._security_reads_double_history(node):
            return True
        if isinstance(node, Identifier):
            if not self._security_identifier_is_global_binding(node):
                binding = self._security_lookup_helper_binding_context(
                    node.name, helper_binding_stack
                )
                if binding is not None:
                    bound, bound_stack = binding
                    if isinstance(bound, str):
                        series_name = self._security_series_binding_target(bound)
                        if series_name is not None:
                            return (series_name not in self._security_series_types
                                    and series_name not in self._security_color_series)
                        return self._security_local_cpp_types.get(bound) == "double"
                    if (self._security_float_parameter(node.name, helper_binding_stack)
                            and self._security_is_whole(bound, bound_stack)):
                        return True
                    return self._security_emits_double(bound, bound_stack, depth + 1)
            else:
                global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
                if (node.name in global_expr_map
                        and node.name not in self._global_mutable_infos):
                    value = global_expr_map[node.name]
                    if (self._security_float_global(node.name)
                            and self._security_is_whole(value, ())):
                        return True
                    return self._security_emits_double(value, (), depth + 1)
        if isinstance(node, FuncCall) and self._security_user_call_key(node) is not None:
            share_key = self._security_shared_call_key(node, helper_binding_stack)
            if share_key is not None:
                # A pure call's answer follows from its arguments' values.
                memo = getattr(self, "_security_emits_double_memo", None)
                if memo is None:
                    memo = self._security_emits_double_memo = {}
                if (share_key, depth) not in memo:
                    plan = self._security_helper_call_plan(node, helper_binding_stack)
                    memo[(share_key, depth)] = self._security_emits_double(
                        plan["expr"], plan["binding_stack"], depth + 1
                    )
                return memo[(share_key, depth)]
            try:
                plan = self._security_helper_call_plan(node, helper_binding_stack)
            except CompileError:
                return self._emitted_value_is_double(node)
            final, stack = plan["expr"], plan["binding_stack"]
            if plan["mode"] == "linear":
                stored = self._security_stored_result(node)
                if stored is not None:
                    return stored
                # The emitter declares each local with ``_type_for_decl``.
                decls = {
                    stmt.name: stmt for stmt in plan["body"] if isinstance(stmt, VarDecl)
                }
                receiver = final.object if isinstance(final, Subscript) else final
                if isinstance(receiver, Identifier) and receiver.name in decls:
                    decl = decls[receiver.name]
                    if (decl.is_var or decl.is_varip
                            or receiver.name in plan.get("local_series_names", ())):
                        return self._security_helper_series_type(decl) in ("double", "bool")
                if isinstance(final, Identifier):
                    # A tuple element's local is ``auto``: not known double.
                    return (final.name in decls and self._security_in(
                        stack, self._type_for_decl, decls[final.name]) == "double")
                # A nullable seed does not give subsequent reads of a
                # materialized integer the type of that seed's NaN.
                stack = stack + (self._security_linear_helper_storage_frame(plan),)
            return self._security_emits_double(final, stack, depth + 1)
        if isinstance(node, BinOp):
            if node.op in ("/", "%"):
                return True
            if node.op in ("+", "-", "*"):
                return (self._security_emits_double(node.left, helper_binding_stack, depth + 1)
                        or self._security_emits_double(node.right, helper_binding_stack, depth + 1)
                        or self._int_operation_is_double(node))
        if isinstance(node, UnaryOp) and node.op in ("-", "+"):
            return (self._security_emits_double(node.operand, helper_binding_stack, depth + 1)
                    or self._int_operation_is_double(node))
        if isinstance(node, Ternary):
            return (self._security_emits_double(node.true_val, helper_binding_stack, depth + 1)
                    or self._security_emits_double(node.false_val, helper_binding_stack, depth + 1))
        if isinstance(node, (IfStmt, SwitchStmt)):
            return self._security_choice_emits_double(node, helper_binding_stack, depth)
        callee = self._resolve_callee(node.callee) if isinstance(node, FuncCall) else None
        if callee == ("abs", "math") or callee == ("nz", None) and len(node.args) > 1:
            # C++ gives both of them the type of what they are given.
            return any(self._security_emits_double(given, helper_binding_stack, depth + 1)
                       for given in (*node.args[:2], *node.kwargs.values()))
        return self._security_in(helper_binding_stack, self._emitted_value_is_double, node)

    def _security_choice_emits_double(self, node: IfStmt | SwitchStmt, bindings,
                                      depth: int) -> bool:
        """``_security_emits_double`` of an ``if`` or a ``switch``, asked of what
        the builder writes for it: the place that its arms write to, or the
        chain of ``?:`` of a ``switch`` that needs no place. The first arm alone
        doesn't tell: the chart's inference takes ``bar_index``, ``math.abs(n)``
        and a helper's parameter for floats."""
        if self._security_in(bindings, self._security_chooses_bool, node):
            return False
        if (isinstance(node, IfStmt)
                or self._security_switch_has_storage(node, self._global_mutable_infos)):
            return self._security_in(
                bindings, self._selection_expression_slot, node)[0] == "double"
        if (self._security_in(bindings, self._infer_type, node)
                not in ("int", "int64_t", "double")
                or self._security_in(bindings, self._integer_na_operand, node)):
            # A text or a color, also where an arm is na.
            return False
        chains = self.__dict__.setdefault("_security_switch_chains", {})
        if id(node) not in chains:
            try:
                chain = self._security_in(bindings, lambda choice: (
                    self._security_selection_as_ternary(
                        self._security_selection_arms(choice, registration=False))
                    if self._security_selection_has_block_arms(choice)
                    else self._security_switch_as_ternary(choice)), node)
            except CompileError:
                # The builder refuses it with the same words.
                chain = None
            # The node is kept too, so that its id stays its own.
            chains[id(node)] = node, chain
        chain = chains[id(node)][1]
        if chain is None:
            return self._security_in(bindings, self._emitted_value_is_double, node)
        return self._security_emits_double(chain, bindings, depth + 1)

    def _security_fallback_owns(
        self,
        node,
        helper_binding_stack: tuple[dict[str, ASTNode], ...],
        sec_id: int,
    ) -> bool:
        """Whether ``_build_security_expr`` lowers ``node`` itself rather than
        through its expression-visitor fallback: a user call it inlines, a TA
        site, a scalar helper binding, and history it keeps on the requested
        clock. This includes a registered global read under a builtin:
        ``nz(g[1])`` must use the requested evaluator's history for ``g``.
        """
        if self._security_inner_request(sec_id, node) is not None:
            return True
        receiver = node.object if isinstance(node, Subscript) else node
        if requested_string_global(self.ctx, receiver):
            if receiver.name in (self._security_calls[sec_id].get("mutable_globals") or ()):
                return True
            if isinstance(node, Identifier) and node.name in self.ctx.global_expr_map:
                return True
        # A helper's parameter is bound in both evaluator modes. The legacy
        # fallback may keep a surrounding builtin's rendering, but it cannot
        # resolve that parameter in the chart function's lexical scope.
        if (isinstance(node, Identifier)
                and not self._security_identifier_is_global_binding(node)):
            binding = self._security_lookup_helper_binding_context(
                node.name, helper_binding_stack,
            )
            if binding is not None and (
                    self._security_bound_is_scalar(*binding)
                    or self._security_given(node, helper_binding_stack) is not None
                    and not self._security_keeps_array(node, helper_binding_stack)):
                return True
        selection = getattr(self, "_security_selection_context", None)
        if selection is not None:
            if id(node) in selection["reads"]:
                return True
            if isinstance(node, IfStmt):
                return True
            if isinstance(node, Identifier) and (
                    (self._security_is_bar_index(node)
                     and sec_id in self._security_bar_index_secs)
                    or (self._security_identifier_is_global_binding(node)
                        and node.name in (getattr(self.ctx, "global_expr_map", {}) or {}))):
                return True
            if ValueBindings.namespace_name(node) in SECURITY_BAR_FIELDS:
                return True
            if (isinstance(node, MemberAccess)
                    and ValueBindings.namespace_name(node.object) == "timeframe"):
                return self._build_security_timeframe_member(sec_id, node) is not None
        if self._security_is_bar_index(receiver) and sec_id in self._security_bar_index_secs:
            # The count of requested bars, whatever else reads the chart.
            return True
        if self._security_keeps_bar_word(node, sec_id) or self._security_writes_out(node):
            return True
        if not self._security_requested_calls:
            # Every earlier build's lowering, but an input read while a TA
            # history index or constructor argument is lowered keeps its
            # getter: the evaluator can run before on_bar sets the members.
            # A source input reads the requested bar, as ``close`` does.
            return isinstance(node, Identifier) and (
                (self._security_index_inputs
                 and self._security_identifier_is_global_binding(node)
                 and node.name in self._input_backed_vars)
                or self._security_source_input_call(node) is not None
            )
        # Cached current values belong to requested evaluation. A chart
        # fallback still needs its global Series as a history receiver, even
        # when the evaluator has also sampled that declaration's tuple.
        if (isinstance(node, Identifier)
                and self._security_identifier_is_global_binding(node)
                and node.name in self._security_arg_global_values):
            return True
        if self._get_ta_site(node) is not None:
            return True
        if isinstance(node, FuncCall):
            return (self._security_call_inlinable(node)
                    or (self._security_array_operands(node, helper_binding_stack) is not None
                        and self._security_root_chart_read(
                            node, helper_binding_stack, sec_id,
                            set(self._security_eval_info[sec_id].get("mutable_globals") or ()),
                        ) is None))
        if isinstance(node, Identifier):
            return (self._security_fallback_owns_name(node, helper_binding_stack)
                    or self._security_fallback_owns_global(node))
        if isinstance(node, Subscript):
            obj = node.object
            if isinstance(obj, Identifier):
                if not self._security_identifier_is_global_binding(obj):
                    binding = self._security_lookup_helper_binding_context(
                        obj.name, helper_binding_stack
                    )
                    if binding is not None:
                        return self._security_bound_is_scalar(*binding)
                # A global can use its own expression slot or its TA site's
                # requested series. A tuple's name has a slot of its own: its
                # source is that name, not the TA call that gives the tuple.
                source = self._security_global_history_source(node)
                return (self._security_bar_history_field(obj) is not None
                        or (source is not None
                            and ((sec_id, id(node)) in self._security_expr_hist_by_node
                                 or self._get_ta_site(source) is not None)))
            if self._get_ta_site(obj) is not None:
                # ``ta.sma(close, 5)[1]``: the requested TA's history series.
                return True
            if isinstance(obj, FuncCall):
                return (sec_id, id(node)) in self._security_expr_hist_by_node
            return (
                self._is_compound_history_object(obj)
                and (sec_id, id(node)) in self._security_expr_hist_by_node
            )
        return False

    def _security_bound_is_scalar(self, bound, bound_stack) -> bool:
        """Whether a helper binding holds a scalar: an evaluator local or
        helper series, or an argument whose value is an int, float, bool or
        string (a collection, UDT or drawing argument keeps the visitor's
        rendering)."""
        bound, bound_stack = self._security_held(bound, bound_stack)
        return (isinstance(bound, str)
                or self._security_in(bound_stack, self._infer_type, bound) in _SECURITY_SCALAR_CPP)

    def _security_fallback_owns_name(
        self,
        node: Identifier,
        helper_binding_stack: tuple[dict[str, ASTNode], ...],
    ) -> bool:
        """Resolve the value behind a name before assigning it to the evaluator."""
        if not self._security_identifier_is_global_binding(node):
            binding = self._security_lookup_helper_binding_context(
                node.name, helper_binding_stack
            )
            if binding is not None:
                return self._security_bound_is_scalar(*binding)
        # A wrapper may be evaluated before chart members are initialized.
        # Follow immutable aliases to the same bar field or input as a bare read.
        expressions = self.ctx.global_expr_map
        value = node
        seen = set()
        while (isinstance(value, Identifier)
               and self._security_identifier_is_global_binding(value)
               and value.name in expressions
               and value.name not in self._global_mutable_infos
               and value.name not in self._direct_program_tuple_bindings
               and value.name not in seen):
            seen.add(value.name)
            value = expressions[value.name]
        if isinstance(value, FuncCall) and self._is_input_call(value):
            callee = value.callee
            return (not isinstance(callee, MemberAccess)
                    or ValueBindings.namespace_name(callee.object) is not None)
        return (ValueBindings.namespace_name(value) in SECURITY_BAR_FIELDS
                or (self._security_index_inputs
                    and self._security_identifier_is_global_binding(node)
                    and node.name in self._input_backed_vars))

    def _security_fallback_delegate(self, node) -> str | None:
        """The builder's C++ for a node the expression visitor reached while
        lowering a request.security payload node it does not handle itself
        (``_build_security_expr``'s fallback); None to render it as usual.
        A node is lowered once per fallback: a builtin whose visitor renders
        an argument twice (``str.format``) must not emit a helper's
        statements, and advance its TA state, twice. One of the frame's
        ``parts`` is the builder's whatever it is, as an operator's operand
        is."""
        frame = self._security_fallback_frame
        if frame is None or node is frame["root"]:
            return None
        memo = frame["memo"]
        if id(node) in memo:
            return memo[id(node)]
        args = frame["args"]
        if isinstance(node, Subscript):
            self._security_refuse_untold(args[0], node)
        given = self._security_given(node, args[5])
        if given is not None and self._security_keeps_array(node, args[5]):
            # The parameter was given a collection of the script: that one,
            # as the chart has it.
            held, names = given
            own, chart = (*args[:5], names, args[6]), self._security_subtree_ids(held)
            self._security_check_chart_variables(held, own, chart)
            text = self._security_render_fallback(held, own, chart)
            if self._rewrite_security_cpp(text, args[0], args[4], args[5]) != text:
                # This function has a variable of the same name.
                self._codegen_error(
                    node, f"the payload reads '{node.name}' on the chart's bar")
            memo[id(node)] = text
            return text
        # A source input reads the requested bar wherever it sits, as a bar
        # field does (the visitor spells ``close`` from ``bar``); it inlines
        # no call beside a chart read. So does ``bar_index`` once the
        # evaluator keeps a counter for it: under a builtin call kept on the
        # chart's terms (``nz(strategy.equity, bar_index)``) it is the requested
        # bar's, as a ``close`` beside it is, and not the chart's
        # ``pine_bar_index()``. So does the past of a word of the clock or the
        # session. A parameter that was given a collection of
        # the evaluator's reads that one. A request inside a fixed one, too,
        # runs on that one's bars wherever it is written. A variable with one
        # value for the whole run has it on every bar, the chart's or not.
        inner = self._security_inner_request(args[0], node)
        source = (isinstance(node, Identifier)
                  and (given is not None
                       or self._security_source_input_call(node) is not None
                       or self._security_writes_out(node)
                       or (id(node) in frame["chart"]
                           and self._security_is_bar_index(node)
                           and args[0] in self._security_bar_index_secs))
                  or self._security_keeps_bar_word(node, args[0])
                  or inner is not None and "inner_request" in inner)
        call = self._security_user_call_site(node)
        part = id(node) in frame["parts"] and not call
        if (id(node) in frame["chart"] and not source) or not (
            part or self._security_fallback_owns(node, args[5], args[0])
        ):
            if call and self._security_requested_calls and id(node) not in frame["chart"]:
                memo[id(node)] = self._security_chart_call(node, args)
                return memo[id(node)]
            self._security_warn_chart_call(node)
            self._security_warn_global_history(node, args[0])
            return None
        if not (source or id(node) in frame["parts"]
                or self._security_array_operands(node, args[5]) is not None):
            # An array, and what it is given, can stand beside something that
            # only the chart knows, as a number can.
            self._security_requested_used = True

        def build(lines):
            # A name can stand in an arm that the visitor writes.
            with self._security_arm(lines if isinstance(node, Identifier)
                                    else self._security_arm_lines):
                return self._build_security_expr(args[0], node, *args[1:6], lines)

        self._security_fallback_frame = None
        try:
            if (call and args[6] is not None
                    and self._security_lines_wait(node, args[0], args[5])):
                text = self._security_at_its_place(build)
            else:
                text = build(args[6])
        except Exception as error:
            if call:
                # This call alone can stay on the chart
                # (``_emit_security_evaluator_with_chart_fallback``).
                error.requested_call = node
            raise
        finally:
            self._security_fallback_frame = frame
        if "\n" in text:
            frame["finished"].append(text)
        memo[id(node)] = text
        return text

    def _security_writes_double(self, node) -> bool:
        """Whether the expression visitor gets a double for ``node`` from this
        builder. The chart can hold a whole number there: a variable that was
        given ``math.round(close)`` or a function's ``close > open ? 5 : na``.
        A request writes that value itself, a double."""
        frame = self._security_fallback_frame
        if node is frame["root"] or (
                id(node) in frame["chart"] and not self._security_writes_out(node)):
            return False
        names = self._security_names
        self._security_fallback_frame = None
        try:
            return (self._security_fallback_owns(node, names, frame["args"][0])
                    and self._security_emits_double(node, names))
        finally:
            self._security_fallback_frame = frame

    def _security_refuse_local_read(self, node: Identifier, series: bool = False) -> None:
        """Refuse a name the payload itself reads and only the chart's code
        around the request declares: a local of its function, or an element of
        its block's tuple declaration. What a loop around the request gives is
        refused by now (``requested_lines.loop_names_in_requests``).

        The evaluator is a method of its own, where C++ knows no such name.
        The value of a local the payload can say itself was put in its place
        ahead of the analyzer, and the lines that any other one has its value
        from stand in a function made for the request
        (``security_contexts``). A ``var`` and a ``series``, a variable with a
        past, are members of the class, which C++ knows everywhere: where no
        function could take such a one, the evaluator reads the chart's, with
        a warning (``_security_unread_name`` finds one that has only the name
        in common). What the statements the evaluator replays and the
        functions it inlines declare is its own.
        """
        from ..diagnostic_codes import render_diagnostic

        binding = self.ctx.identifier_decl_bindings.get(id(node))
        if binding is None or node.name in self._global_member_vars:
            return
        element = binding[0] in self._tuple_decl_nodes
        if (binding[0] in self._direct_program_tuple_decl_nodes if element
                else self._security_identifier_is_global_binding(node)):
            return
        payload = self._security_calls[self._security_fallback_frame["args"][0]]["expr_node"]
        if not any(part is node for part, _depth in iter_ast_nodes(payload)):
            return
        if not series and self._safe_name(node.name) not in self._persistent_var_member_names:
            self._codegen_error(node, self._security_local_read_message(node, element))
        # The copies of a function read one name in one place.
        place = request_place(node.loc)
        if place not in self._security_chart_locals:
            self._security_chart_locals.add(place)
            self._codegen_warning(node, *render_diagnostic("PF-W3017", {"name": node.name}))

    @staticmethod
    def _security_local_read_message(node: Identifier, element: bool) -> str:
        if element:
            return (f"request.security payload reads '{node.name}', an element of a "
                    "tuple declaration it cannot re-evaluate")
        return f"the payload reads '{node.name}' on the chart's bar"

    @cached_property
    def _security_script_members(self) -> set[str]:
        """The variables that the script declares outside its functions, by the
        names the class has them under."""
        return self._direct_program_binding_names.union(self._global_member_vars, (
            member for _decl, member, _type, _init, of_a_function
            in self.ctx.var_member_metadata_by_node.values() if not of_a_function))

    def _security_unread_name(self, node, sec_id: int, bindings) -> str | None:
        """What the evaluator writes for ``node``, a name of the function, loop
        or block around its request, or the past of one, where something else
        has the same name: a variable of the script, a built-in one, or a
        history that nothing fills. None for anything that it can read.

        The evaluator is a method of the class, where the name would mean the
        other thing. So another name stands for it, which nothing declares. If
        the finished C++ still holds that name, the request gets lines of its
        own or is refused (``_settle_unread_names``). Where nothing else has
        the name, the read is refused at once (``_security_refuse_local_read``,
        ``_unknown_variable_error``)."""
        read = node.object if isinstance(node, Subscript) else node
        scope = self.ctx.identifier_binding_scopes.get(id(read))
        if (not isinstance(read, Identifier) or scope is None
                or self._security_identifier_is_global_binding(read)
                or self._security_lookup_helper_binding_context(read.name, bindings) is not None):
            return None
        item = self._security_calls[sec_id]
        nodes = item.get("payload_names")
        if nodes is None:
            nodes = item["payload_names"] = {
                id(part): part for part, _depth in iter_ast_nodes(item["expr_node"])
                if isinstance(part, Identifier)}
        # A function that the request calls can hand its own parameter on.
        own = nodes.get(id(read)) or next(
            (part for part in nodes.values() if part.name == read.name), None)
        binding = self.ctx.identifier_decl_bindings.get(id(read))
        if binding is None:
            if read is not node and scope.startswith("func_"):
                # The past of a function's parameter has a warning of its own.
                return self._security_warn_unbound_param(read)
            if (not (self._ident_is_resolvable(read.name)
                     or self._binding_is_series(read.name))
                    or self._security_given_its_namesake(own or read)):
                return None
        elif own is not read or not (read.name in self._security_script_members
                                     or read.name in sigs.BUILTIN_VARIABLES):
            # What a repeated statement or a function of the request declares
            # is the evaluator's.
            return None
        key = sec_id, read.name
        if key not in self._unread_names:
            place = own or item["expr_node"]
            message, hint = self._payload_parameter_refusal(place, read.name) or (
                self._security_local_read_message(
                    read, binding is not None and binding[0] in self._tuple_decl_nodes), None)
            self._unread_names[key] = (
                self._allocate_generated_cpp_name(
                    f"_pf_unread_{len(self._unread_names)}", self._session_names_used),
                self._codegen_error_diagnostic(place, message, hint), item, binding is None)
        return self._unread_names[key][0]

    def _security_unread_here(self, node) -> str | None:
        """``_security_unread_name`` for what the expression visitor writes."""
        frame = self._security_fallback_frame
        return None if frame is None else self._security_unread_name(
            node, frame["args"][0], frame["args"][5])

    def _security_given_its_namesake(self, node: Identifier) -> bool:
        """Whether every call gives the parameter ``node`` the variable of its
        own name, the script's or a built-in one, through other functions or
        not. Then the two are one."""
        index = self._security_tf_inventory().index
        places = [index.refs.get(id(node))]
        for place in places:  # grows on the way
            if (place is None or place[0] != "param" or place in index.unstable
                    or place[1] in index.overloaded):
                return False
            _kind, function, parameter = place
            for call in index.calls.get(function, ()):
                given = index.param_arg(function, call, parameter)
                if not isinstance(given, Identifier):
                    return False
                held = index.refs.get(id(given), ("global", given.name))
                if held != ("global", node.name) and held not in places:
                    places.append(held)
        return True

    @staticmethod
    def _security_subtree_ids(node) -> set[int]:
        """``id`` of every AST node under ``node``, itself included."""
        out: set[int] = set()
        stack = [node]
        while stack:
            n = stack.pop()
            if isinstance(n, (list, tuple)):
                stack.extend(n)
            elif isinstance(n, dict):
                stack.extend(n.values())
            elif isinstance(n, ASTNode) and id(n) not in out:
                out.add(id(n))
                stack.extend(v for k, v in vars(n).items() if k != "annotations")
        return out

    def _security_writes_out(self, node) -> bool:
        """Whether ``node`` is a variable of the script that holds one value
        for the whole run. The builder writes the value out: a request has its
        own of ``timeframe.*`` and of its symbol's facts, and the first
        requested bar can come before on_bar gives the variable the chart's.
        A constant is written out already."""
        return (isinstance(node, Identifier)
                and self._security_identifier_is_global_binding(node)
                and node.name in (getattr(self.ctx, "global_expr_map", {}) or {})
                and node.name not in self._global_mutable_infos
                and self._expr_is_stable(node)
                and self._inline_scalar_value(node) is None)

    def _security_fallback_owns_global(self, node: Identifier) -> bool:
        """A global the builder spells on the requested bar under a builtin
        call (``nz(s)``) as it spells the bare payload global: one the
        expression map holds (declared once, not ``var``), not replayed
        state, not a per-run value (``_security_writes_out``). History reads
        are handled separately by ``_security_fallback_owns``."""
        if not self._security_identifier_is_global_binding(node):
            return False
        global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
        if (getattr(self, "_security_array_inputs_active", False)
                and node.name in global_expr_map
                and node.name not in self._global_mutable_infos):
            # What an array is given reads stable globals through their getters:
            # the first request can run before on_bar assigns an input's member.
            return True
        return (
            node.name in global_expr_map
            and node.name not in self._global_mutable_infos
            and ValueBindings.namespace_name(node) not in _SECURITY_REQUESTED_NAMES
            and not self._expr_is_stable(node)
        )

    def _security_warn_global_history(self, node, sec_id: int) -> None:
        """Warn only when the visitor actually takes a global history read.

        An enclosing expression can require chart fallback even for a
        subscript with a registered requested slot. The slot alone does
        not tell us which series the emitted evaluator reads.
        """
        if not (isinstance(node, Subscript) and isinstance(node.object, Identifier)
                and self._security_identifier_is_global_binding(node.object)):
            return
        name = node.object.name
        global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
        replay = self._security_calls[sec_id].get("mutable_globals") or ()
        info = self._global_mutable_infos.get(name)
        if not ((name in global_expr_map and info is None)
                or (name not in replay and info is not None
                    and info.pine_type == PineType.STRING
                    and self.ctx.identifier_binding_nodes.get(id(node.object))
                    is info.decl_node)):
            return
        warned = getattr(self, "_security_warned_global_history", None)
        if warned is None:
            warned = self._security_warned_global_history = set()
        if id(node) not in warned:
            warned.add(id(node))
            self._codegen_warning(
                node,
                f"request.security payload reads the history of '{node.object.name}' "
                "under a builtin call on the chart's bar; TradingView evaluates "
                "it on the requested bar.",
            )

    def _security_var_input_call(self, node: Identifier):
        """The input call of a never-reassigned ``var v = input.*()`` read
        while a TA constructor argument or history index is lowered, or None.

        Such a ``v`` holds the input's value on every bar, and there it is
        read through its getter, as a plain input is (the plain one inlines
        through the expression map, which holds no ``var``):
        ``evaluate_security`` resets the TA object before ``on_bar`` has
        initialized the member, so ``g(close, int(vf))`` built
        ``ta::SMA((int)vf)`` from an ``na`` member, a length of INT_MIN, and
        the run crashed (P1 of a pre-existing review defect)."""
        if not (self._security_index_inputs
                and self._security_identifier_is_global_binding(node)):
            return None
        global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
        if node.name in global_expr_map:
            return None
        return self._input_var_to_call.get(node.name)

    @staticmethod
    def _security_bar_index_member(sec_id: int) -> str:
        return f"_sec{sec_id}_bar_index_"

    def _security_is_bar_index(self, node) -> bool:
        """The built-in ``bar_index``, where no declaration binds the name."""
        return ValueBindings.namespace_name(node) == "bar_index"

    def _security_is_bar_word(self, node) -> bool:
        """A flag of the session, or a word of the clock without a series of
        its own: a value of the bar that is read, as ``close`` is."""
        return (self._is_session_flag(node)
                or ValueBindings.namespace_name(node) in _SECURITY_CLOCK_WORDS)

    def _security_keeps_bar_word(self, node, sec_id: int) -> bool:
        """Whether ``node`` is the past of such a word (``hour[1]``) and the
        evaluator of ``sec_id`` keeps it: the requested bars' past, whatever
        else reads the chart."""
        return (isinstance(node, Subscript) and self._security_is_bar_word(node.object)
                and (sec_id, id(node)) in self._security_expr_hist_by_node)

    def _security_reads_bar_index(
        self, expr_node, mutable_names=(), above: dict[str, int] | None = None,
    ) -> bool:
        """Whether a payload reads ``bar_index``, or takes it with
        ``chart.point.now()``."""
        return any(
            self._security_is_bar_index(node) or isinstance(node, FuncCall)
            and self._is_chart_point_callee(node.callee) and node.callee.member == "now"
            for node in self._security_nodes_behind(expr_node, mutable_names, above))

    def _security_nodes_behind(self, expr_node, mutable_names, above):
        """The nodes a payload is worked out from: its own, the globals it
        reads, replayed state and the user functions it calls. Follow only
        this request's mutable inventory, so retaining a copy does not
        discover updates outside its original source boundary."""
        global_expr_map = getattr(self.ctx, "global_expr_map", {}) or {}
        mutable_names = set(mutable_names or ())
        func_infos = getattr(self, "_func_info_map", None) or {}
        budget = getattr(self, "_budget", None)
        seen: set[tuple[str, str]] = set()
        visited: set[int] = set()
        pending = [expr_node]
        while pending:
            node = pending.pop()
            if not isinstance(node, ASTNode) or id(node) in visited:
                continue
            visited.add(id(node))
            if budget is not None:
                budget.check(getattr(node, "loc", None), Phase.CODEGEN)
            yield node
            if (isinstance(node, Identifier)
                    and self._security_identifier_is_global_binding(node)):
                key = ("global", node.name)
                if key not in seen:
                    seen.add(key)
                    if node.name in mutable_names:
                        pending.extend(self._security_mutable_source_stmts(node.name, above))
                    elif node.name in global_expr_map:
                        pending.append(global_expr_map[node.name])
            callee = self._security_user_call_key(node)
            if callee is not None and ("func", callee) not in seen:
                seen.add(("func", callee))
                info = func_infos.get(callee)
                function = getattr(info, "node", None)
                if function is not None:
                    pending.extend(function.body or ())
            pending.extend(syntax_children(node))

    def _security_variant_order_key(self, signature: tuple, binding_stack) -> tuple:
        """The order of a TA site's requested-context variants (``_v0``,
        ``_v1``, ...): where each argument binding's value is written in the
        source, then the signature's stable scope snapshot, preserving
        traversal order at ties. The signature names a bound node by its
        ``id()``, so ordering by its raw ``repr`` followed memory addresses, and
        the same script could number its variants differently from run to
        run or between CPython and Pyodide."""
        frames = []
        for idx, frame in enumerate(binding_stack or ()):
            if idx == 0 or isinstance(frame, _SecurityHelperArgumentFrame):
                items = []
                for name, node in sorted(frame.items(), key=lambda item: item[0]):
                    if isinstance(node, str):
                        items.append((name, 0, 0, 0, node))
                    else:
                        loc = getattr(node, "loc", None)
                        items.append((
                            name,
                            getattr(loc, "line", 0) or 0,
                            getattr(loc, "col", 0) or 0,
                            getattr(loc, "end_col", 0) or 0,
                            type(node).__name__,
                        ))
                frames.append(("arguments", tuple(items)))
            else:
                frames.append(("locals", tuple(sorted(frame.keys()))))
        def stable_part(value):
            if isinstance(value, tuple):
                return tuple(stable_part(item) for item in value)
            return 0 if isinstance(value, int) else value

        return tuple(frames), repr(stable_part(signature))
