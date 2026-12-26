"""Semantic analyzer for PineScript v6 AST.

Walks the AST produced by the parser, builds a symbol table, infers types,
detects series variables, collects TA call-sites, and outputs an
AnalyzerContext for the code generator.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from typing import Any

from ..ast_nodes import (
    LOOP_VALUE_ANNOTATION, ArgOrder, ASTNode,
    Program, StrategyDecl, ImportStmt,
    VarDecl, Assignment, TupleAssign,
    IfStmt, ForStmt, ForInStmt, WhileStmt, SwitchStmt, BreakStmt, ContinueStmt,
    FuncDef, ExprStmt,
    BinOp, UnaryOp, Ternary, FuncCall, Subscript,
    Identifier, MemberAccess, TypeAnnotation,
    NumberLiteral, StringLiteral, BoolLiteral, NaLiteral, ColorLiteral,
    TupleLiteral,
    TypeDecl, EnumDecl, MethodDef, TypeField,
)
from ..symbols import (
    SCALAR_TYPE_NAMES,
    TYPE_WORDS,
    PineType,
    Symbol,
    SymbolTable,
    TypeSpec,
    method_receiver_type_name,
    public_type_name,
    unify_pine_types,
)
from ..errors import SourceLocation, Diagnostic, CompileError, Level, Phase
from ..library_inline import SourceForms, require_main_script
from ..limits import TimeBudget, iter_ast_nodes, syntax_children
from ..builtin_constants import (
    BUILTIN_ENUM_STORAGE, CONSTANT_GROUPS, TA_PROPERTY_INDICATORS, contains_builtin_enum,
    is_builtin_enum, is_namespace_value,
)
from ..color_constants import COLOR_CONSTANT_VALUES
from ..input_keys import assign_input_keys
from ..intrinsic_binding import bound_parameters
from ..loop_types import (
    FLOAT_REASSIGNMENT, LoopTypeSources, argument_value_query, argument_value_spec,
    for_counter_type, for_in_element_spec, has_int_type, has_mean_of_ints, pine_type_query,
)
from ..security_contexts import (
    ARRAY_WRITE_ANNOTATION, GLOBAL_ANNOTATION, HEIKINASHI_CANDLES,
    REQUESTED_LINE_ANNOTATION, ScriptIndex, builds_heikinashi_id, names_written_below,
    plan_security_rebind_stmt, resolve_ticker, step_of, _request_args, _request_name,
    _request_payload,
)
from ..session_reads import (
    builtin_constant, builtin_variable, emitted_nodes, emitted_session_reads, is_builtin_history,
    is_session_history, is_timeframe_change,
)
from ..array_binding import PresentReads, read_key
from ..collection_history import (
    ARRAY_CHANGING_METHODS, COLLECTION_HISTORY_ANNOTATION, EXPRESSION_NAME, REFUSED, SUPPORTED,
    CollectionHistoryChecker, Decision, HistoryRead, NameUses, history_annotation, literal_offset,
)
from ..method_binding import (
    BoundMethodArgs,
    MethodBindError,
    bind_method_call,
    inventory_method_signatures,
    method_receiver_is_used,
    validate_call_argument_order,
)
from ..operator_chains import (
    COMPARISONS, as_written, chain_operands, is_chain_part, is_long_chain, written_operations,
)
from ..pragmas import PfTracePragma
from .. import signatures as sigs
from .. import tv_input_choices as tv_in
# Output dataclasses (contract with the codegen) live in contracts.py so
# the import graph stays a strict DAG: contracts <- {base, call_handlers,
# __init__}.
from .contracts import (
    AnalyzerContext,
    CallableResult,
    FixnanCallSite,
    FuncInfo,
    MutableGlobalInfo,
    SecurityCallInfo,
    TACallSite,
    TupleShape,
)


# ---------------------------------------------------------------------------
# Output data structures (defined in contracts.py; re-imported above so
# this module's existing references like ``TACallSite(...)`` resolve
# without qualification).
# ---------------------------------------------------------------------------


# AnalyzerContext is defined in ``contracts.py`` (re-imported above).
# Adding new context fields: edit ``contracts.py``, not this file.


# ---------------------------------------------------------------------------
# Mapping tables — definitions live in ``tables.py``; re-imported here so
# inline references inside this module (TA_CLASS_MAP[name], BUILTIN_VARS,
# etc.) keep resolving without qualification. The package-level
# ``__init__.py`` re-exports the same names for external consumers
# (``codegen/base.py``, ``support_checker.py``, and external tests).
# ---------------------------------------------------------------------------

from .tables import (
    TA_CLASS_MAP,
    TA_PERIOD_ARG,
    TA_MULTI_CTOR,
    TA_NO_CTOR,
    BUILTIN_VARS,
    BAR_FIELDS,
    CHART_HISTORY_NAMES,
    SKIP_FUNCS,
)

# TypeHelper mixin owns the Pine type-hint / expression -> TypeSpec / PineType
# inference helpers previously inlined in this module; see
# ``compiler/transpiler/analyzer/types.py``.
from .types import CallTypeQuery, CallTypes, OperatorTypeQuery, TypeHelper

# DiagnosticsHelper mixin owns _error / _warn / _input_diag_loc /
# _expr_to_str / _warn_if_unknown_source_id; see
# ``compiler/transpiler/analyzer/diagnostics.py``.
from .diagnostics import DiagnosticsHelper

# CallHandlers mixin owns the ~14 _handle_*_call dispatchers plus
# input-validation / TA-arg-merge helpers; see
# ``compiler/transpiler/analyzer/call_handlers.py``. Largest analyzer
# mixin (~500 lines).
from .call_handlers import CallHandlers
from .operators import (
    builtin_result, is_refused_value, join_value_types, reference_value_type, refuses_elements,
    resolve_operator,
)
from .callable_history_names import AUTHORED_LOCAL_NAMES
from .growth import ask_request_growth
from .silent_values import silent_values
from .value_bindings import ValueBindings
from ..pine_spelling import AUTHORED_SCRIPT_NAMES, expr_start, name_span
from ..unread_results import mark_unread_results
from ..written_types import _results


_BUILTIN_NAMESPACE_NAMES = frozenset({
    "ta", "math", "str", "array", "map", "matrix", "color", "input",
    "request", "strategy", "syminfo", "timeframe", "barstate", "session",
    "chart", "label", "line", "box", "table", "linefill", "polyline", "log",
    "runtime", "ticker", "dividends", "earnings", "splits", "currency",
    "display", "extend", "format", "hline", "location", "order", "plot",
    "position", "scale", "shape", "size", "text", "xloc", "yloc", "alert",
    "barmerge", "font", "adjustment", "backadjustment", "settlement_as_close",
    "dayofweek", "footprint", "volume_row", "timenow", "time",
})

# The calls that put a value or the elements of another collection into an array,
# a matrix or a map, and those that look for an element or a key. The first value
# of a new collection goes into it, too. A binary search takes any number.
_ELEMENT_CALLS = {
    "array": frozenset({"push", "unshift", "insert", "set", "fill", "concat",
                        "includes", "indexof", "lastindexof"}),
    "matrix": frozenset({"set", "fill", "concat", "add_row", "add_col"}),
    "map": frozenset({"put", "put_all", "get", "contains", "remove"}),
}

# A bare read of one of these spellings is a namespace prefix unless a
# value declaration owns the read. A script declaration under one of them
# that is also a built-in variable's name is named apart before the type visit
# (``callable_history_names.separate_builtin_script_declarations``).
_NAMESPACE_PREFIX_IDENTIFIERS = frozenset({
    "strategy", "ta", "input", "math", "str", "color",
    "display", "syminfo", "timeframe", "plot",
    "alert", "barstate", "position", "shape", "location",
    "size", "currency", "order", "format", "text",
    "extend", "xloc", "yloc", "label", "line", "box",
    "table", "ticker", "request", "runtime", "chart",
    "barmerge", "adjustment", "earnings", "dividends",
    "splits", "session", "scale", "font",
    "hline", "backadjustment", "settlement_as_close",
    "dayofweek",
})


# ---------------------------------------------------------------------------
# Analyzer
# ---------------------------------------------------------------------------

class Analyzer(CallHandlers, DiagnosticsHelper, TypeHelper, SourceForms):
    """Semantic analysis pass over PineScript v6 AST.

    Mixin chain (Python MRO is left-to-right; method names are
    intentionally kept disjoint across mixins so the order is mostly
    cosmetic):
        * ``CallHandlers`` -- per-callee dispatch and bookkeeping for
          ``ta.*`` / ``request.*`` / ``strategy.*`` / ``input.*`` /
          ``fixnan(...)`` / user-function calls (``_handle_*_call``,
          ``_merge_ta_args``, ``_merge_input_params``,
          ``_validate_input_member_tv``, ...)
        * ``DiagnosticsHelper`` -- ``_error`` / ``_warn`` /
          ``_input_diag_loc`` / ``_expr_to_str`` /
          ``_warn_if_unknown_source_id``
        * ``TypeHelper`` -- Pine type-hint / expression -> TypeSpec /
          PineType inference helpers (``_type_spec_from_hint``,
          ``_type_spec_from_expr``, ``_extract_literal_value``, ...)
        * ``SourceForms`` -- ownership of syntax after library translation

    Future steps may further peel visitor / top-level / UDT mixins
    out of this class; see ``compiler/transpiler/analyzer/`` for
    the package layout.
    """

    def __init__(self, ast: Program, filename: str = "<stdin>",
                 budget: TimeBudget | None = None,
                 session_clones: frozenset[str] | None = None,
                 excluded_array_history_owners: frozenset[str] = frozenset(),
                 excluded_string_replays: frozenset[int] = frozenset(),
                 present_reads: frozenset | None = None) -> None:
        from ..function_overloads import separate_builtin_functions

        separate_builtin_functions(ast, budget)
        self._ast = ast
        # The words of Pine for a type, and each type and enum that the script or a
        # library of it declares, wherever that stands.
        self._known_types = TYPE_WORDS.union(
            stmt.name for stmt in ast.body if isinstance(stmt, (TypeDecl, EnumDecl)))
        self._filename = filename
        self._budget = budget
        # Build name-dependent inventories after lexical locals are separated.
        self._condition_reassigned_names: set[str] = set()
        self._scalar_declarations: dict[int, Symbol] = {}
        # The functions that may be emitted once per call site for their
        # session.<flag>[k] reads; None: every one that reads a flag at an
        # offset (pineforge_codegen._generate passes none first, then each
        # time adds the ones whose reads the C++ holds).
        self._session_clones = session_clones
        self._excluded_array_history_owners = excluded_array_history_owners
        self._excluded_string_replays = excluded_string_replays
        self._session_uncloned: frozenset[str] = frozenset()
        self._budget_visit_count = 0
        self._method_signatures = {}
        self._method_call_bindings: dict[
            tuple[int, str], BoundMethodArgs
        ] = {}
        self._bound_method_defs: dict[int, list[tuple[str, MethodDef]]] = {}
        # Candidate owners of receiver calls that lexical analysis could not
        # resolve. Never use a bare member name as a session-history owner.
        self._session_unresolved_method_calls: dict[int, set[str]] = {}
        self._symbols = SymbolTable()
        self._ta_call_sites: list[TACallSite] = []
        # Final analysis consumes this inventory even when no request was seen.
        self._security_calls: list[SecurityCallInfo] = []
        # Each request.* call that was visited, with the type it gives.
        self._request_kinds: dict[int, tuple[FuncCall, PineType]] = {}
        self._series_vars: set[str] = set()
        self._named_parameter_series: set[str] = set()
        self._series_var_members: set[str] = set()
        self._series_decl_nodes: set[int] = set()
        self._series_decl_bindings: set[tuple[int, str]] = set()
        # Every declaration whose history is read, parameters and loop
        # variables included, by (declaration id, name); and those among them
        # whose name the script gives a map as well.
        self._history_declarations: set[tuple[int, str]] = set()
        self._histories_over_maps: set[tuple[int, str]] = set()
        self._series_bar_fields: set[str] = set()
        self._var_members: list[tuple[str, PineType, str]] = []
        self._func_infos: list[FuncInfo] = []
        self._fixnan_sites: list[FixnanCallSite] = []
        self._strategy_params: dict = {}
        self._exit_calls: dict[tuple[str, int, int], FuncCall] = {}
        self._diagnostics: list[Diagnostic] = []
        self._global_var_decls: list[tuple[str, PineType]] = []
        # Top-level ordinary bindings are lexical global state even when a
        # same-named callable history reference has already polluted the
        # legacy raw ``series_vars`` set and suppresses ``global_var_decls``.
        # Keep an AST-authoritative inventory for storage collision routing.
        self._ordinary_global_binding_names: set[str] = {
            stmt.name
            for stmt in ast.body
            if isinstance(stmt, VarDecl)
            and not stmt.is_var
            and not stmt.is_varip
        }
        self._ordinary_global_binding_names.update(
            name
            for stmt in ast.body
            if isinstance(stmt, TupleAssign)
            for name in stmt.names
            if name != "_"
        )
        self._direct_program_vars = {
            stmt.name: stmt for stmt in ast.body if isinstance(stmt, VarDecl)
        }
        self._direct_program_binding_names: set[str] = set(self._direct_program_vars)
        self._direct_program_binding_names.update(
            name
            for stmt in ast.body
            if isinstance(stmt, TupleAssign)
            for name in stmt.names
            if name != "_"
        )
        # Exact declaration typing retained for lexical-boundary checks.
        # The legacy symbol/type registries are raw-name keyed and therefore
        # cannot distinguish a direct script binding from a same-spelled local
        # declared inside a top-level control-flow block.
        self._var_decl_types_by_node: dict[
            int, tuple[PineType, TypeSpec | None]
        ] = {}
        # Only differing primitive shadows admitted by the boundary check,
        # including their direct script declarations. Codegen must retain
        # these types after the analyzer's branch scopes have unwound.
        self._primitive_block_shadow_types: dict[int, PineType] = {}
        self._ordinary_global_binding_info: dict[
            str, tuple[int, PineType, ASTNode | None]
        ] = {}
        self._ordinary_global_series_names: set[str] = set()
        self._global_expr_map: dict[str, Any] = {}
        self._var_member_init_exprs: dict[str, Any] = {}
        # Exact declaration-node ownership for persistent vars.  The member
        # name can differ from ``node.name`` when sibling blocks declare the
        # same raw identifier, so codegen must not reconstruct this mapping
        # from names when it emits declaration-site initialization.
        self._var_member_metadata_by_node: dict[int, tuple] = {}
        self._var_member_type_specs_by_node: dict[int, TypeSpec | None] = {}
        self._var_member_owners_by_node: dict[int, str | None] = {}
        # Block-scoped ``var``/``varip`` name-collision disambiguation.
        # Two same-named block-scoped vars in SIBLING non-global, non-function
        # scopes (e.g. ``var bool valid`` declared inside ``if A`` and again
        # inside ``if B``) would otherwise dedupe to ONE C++ member and
        # cross-contaminate. ``_block_node_stack`` tracks the enclosing
        # branch/loop body owners during analysis; ``_block_var_owner`` maps a
        # raw block-var name to the id() of the FIRST body that declared it;
        # ``_block_var_renames`` maps id(body_owner) -> {raw_name: unique}
        # for every later colliding block so codegen can activate the
        # rename via ``_active_var_remap`` while emitting that block.
        self._block_node_stack: list[Any] = []
        self._block_var_owner: dict[str, int] = {}
        self._block_var_renames: dict[int, dict[str, str]] = {}
        self._block_var_seq = 0
        self._block_var_taken: set[str] | None = None
        # Identifier node identity -> the lexical Symbol.scope resolved while
        # that node's source scope is live.  Codegen uses this narrow
        # provenance to distinguish true global aliases from same-named local
        # shadows after the analyzer's scope stack has unwound.
        self._identifier_binding_scopes: dict[int, str | None] = {}
        self._identifier_decl_bindings: dict[int, tuple[int, str] | None] = {}
        # The declarations of blocks whose name is declared around them too,
        # and, by declaration, the variables of such a block once it closed.
        self._block_namesakes: set[tuple[int, str]] = set()
        self._closed_block_symbols: dict[tuple[int | None, str], Symbol] = {}
        # The declarations ``_keeps_its_type`` has followed to their values.
        self._kept_declarations: set[int | None] = set()
        self._for_counter_types: dict[int, PineType] = {}
        self._identifier_binding_nodes: dict[int, ASTNode | None] = {}
        # id(read of a callable's own name) -> the type of that name.
        self._callable_read_types: dict[int, tuple[PineType, TypeSpec | None]] = {}
        self._field_receiver_types: dict[int, str] = {}
        self._ta_counter = 0
        self._fixnan_counter = 0
        # All fixnan member names minted so far (base + clones), for O(1)
        # collision detection when minting a per-call-site fixnan clone.
        self._fixnan_member_names: set[str] = set()
        # Authoritative fixnan clone-name map for collisions: (func, cs_idx)
        # -> {orig_member: cloned_member}. Consumed verbatim by the codegen
        # when the default ``{base}_cs{cs_idx}`` formula would collide.
        self._func_cs_fixnan_clone_names: dict[tuple[str, int], dict[str, str]] = {}
        # Track user-defined function nodes for deferred analysis
        self._func_defs: dict[str, FuncDef] = {}
        self._func_definition_signatures: dict[str, set[tuple[str, ...]]] = {}
        self._parameter_default_scalar_types: dict[int, dict[int, PineType]] = {}
        self._overloaded_func_names: set[str] = set()
        # The script's functions, each with the name it is written with: a
        # request can have a copy of one under a name of its own.
        self._written_func_names: dict[str, str] = {}
        defined_names: set[str] = set()
        for stmt in ast.body:
            if isinstance(stmt, FuncDef):
                if stmt.name in defined_names:
                    self._overloaded_func_names.add(stmt.name)
                defined_names.add(stmt.name)
                notes = stmt.annotations or {}
                # A method on a table keeps the rules of a method, and a call
                # of ``line`` above a function ``line`` can be the cast.
                if ("receiver_loc" not in notes
                        and stmt.name not in _BUILTIN_NAMESPACE_NAMES):
                    written = notes.get("declaration_names") or ((stmt.name, None),)
                    self._written_func_names[stmt.name] = written[0][0]
        # Track user-defined function return types
        self._func_return_types: dict[str, PineType] = {}
        # The functions that are known to give a text from a call of them, or
        # of a function in their lines, and not from the lines alone. And what
        # a function gives by its lines for arguments of given types.
        self._texts_of_calls: set[str] = set()
        self._own_answers: dict = {}
        # The types of a call's arguments, also of those worked out in the call.
        self._argument_types_by_node: dict[int, tuple] = {}
        # The functions that make a list of what they are given, in their own
        # lines or in those of a function that they call.
        self._list_makers: set[str] = set()
        # The parameters, by function and place, that a call gives no number.
        self._other_than_numbers: set[tuple[str, int]] = set()
        self._ternary_int_fallbacks: set[int] = set()
        # The kind of what the last line of a loop's body leaves, by its node.
        self._loop_value_types: dict[int, PineType] = {}
        # What gives several values: a function or a method by its name; a
        # written tuple, a request and a ``ta.*`` call by the id of its node.
        self._tuple_shapes: dict[str | int, TupleShape] = {}
        # The kinds in a written tuple, by its id, with those of the values that the
        # script takes out of a list. Only a request can't do without them.
        self._taken_kinds: dict[int, tuple[PineType, ...]] = {}
        self._tuple_element_types_by_node: dict[int, tuple[PineType, ...]] = {}
        # Track user-defined functions whose body returns a UDT instance —
        # maps func_name -> UDT type name. Detected from the body's final
        # expression (``=> Sample.new(...)`` or last stmt ``Sample.new(...)``),
        # so that ``s = make(close)`` gives ``s`` the type of the object.
        self._func_udt_return_types: dict[str, str] = {}
        self._func_return_type_specs: dict[str, "TypeSpec"] = {}
        self._callable_bound_param_specs_by_node: dict[int, tuple] = {}
        self._callable_bound_return_specs_by_node: dict[int, TypeSpec] = {}
        self._callable_edge_specs: dict = {}
        self._callable_return_specs_by_profile: dict = {}
        self._callable_member_specs_by_profile: dict = {}
        self._func_callsite_param_specs: dict = {}
        self._func_callsite_return_specs: dict = {}
        self._func_callsite_array_specs: dict = {}
        self._func_callsite_texts: dict = {}
        self._func_param_type_specs: dict[str, list] = {}
        # History receivers can mention an untyped UDF parameter before its
        # concrete TypeSpec is learned from a call site.  Keep the exact AST
        # identifier identities that resolved to parameters during the
        # definition pass; call handling re-checks those receivers once the
        # argument specs are available.  Node identity (rather than raw name)
        # prevents a later local/loop binding with the same spelling from
        # being mistaken for the parameter it shadows.
        self._deferred_param_history_refs: dict[
            str, list[tuple[Subscript, dict[int, str]]]
        ] = {}
        # Parameter flow between user callables, captured while the caller's
        # lexical symbols are still in scope.  This lets a later concrete map
        # call revalidate history hidden behind wrappers without re-analyzing
        # whole function bodies or conflating same-spelled locals.
        self._deferred_param_call_edges: dict[
            str,
            list[
                tuple[
                    int,
                    str,
                    list[str],
                    list[ASTNode | None],
                    list[dict[int, str]],
                ]
            ],
        ] = {}
        # Per-function var_members and series_vars (for call-site cloning)
        self._func_var_members: dict[str, list] = {}  # func_name -> [(name, PineType, init_str)]
        # Ordinary FuncDef raw persistent name -> exact emitted member.  The
        # map is identity for ordinary non-colliding functions and changes only
        # when distinct persistent declarations would otherwise share a
        # supported primitive/collection ``var`` owned by an ordinary FuncDef
        # with the same raw spelling.  Methods and top-level bindings remain on
        # their established paths.
        self._func_var_storage_names: dict[str, dict[str, str]] = {}
        self._func_series_vars: dict[str, set] = {}   # func_name -> set[str]
        self._session_history_unsafe: dict[str, str] = {}
        # The methods each written method call can mean, those that a call can
        # mean among several, and the functions and methods whose calls keep
        # no array history of their own
        # (``_method_call_targets``, ``_session_history_unsafe_functions``).
        self._method_targets: dict[int, set[str]] = {}
        self._ambiguous_methods: frozenset[str] = frozenset()
        self._callables_off_the_chart: frozenset[str] = frozenset()
        # Function or method -> script variables and built-in ones its body
        # reads through history, in source order; id(Subscript) -> (owner,
        # name, node) for each such read
        # (``_note_function_global_history_read``).
        self._func_global_history_reads: dict[str, list[str]] = {}
        self._func_global_history_nodes: dict[int, tuple] = {}
        # Declaration-bound non-persistent history locals are distinct from
        # history parameters/global reads carried by ``func_series_vars``.
        # Codegen needs this exact subset when a raw spelling also belongs to
        # owner-qualified persistent state.
        self._nonpersistent_series_decl_names: set[str] = set()
        self._func_nonpersistent_series_vars: dict[str, set[str]] = {}
        # Per-call-site TA tracking for user functions
        self._func_ta_ranges: dict[str, tuple[int, int]] = {}  # func_name -> (start, end) indices
        # Exact counterpart to the legacy contiguous ranges. Borrowed nested
        # sites can straddle unrelated TA allocations, so constructor argument
        # substitution and codegen remaps must iterate these identities only.
        self._func_ta_indices: dict[str, list[int]] = {}
        # A shared TA site can be viewed through more than one callable's
        # parameter names (innerLen -> outerLen). Preserve one constructor
        # template per callable/site instead of mutating the site's single
        # source template and relying on same-spelled forwarding parameters.
        self._func_ta_ctor_args: dict[str, dict[int, list[str]]] = {}
        # Exact TA-site mapping and source-template snapshot for each textual
        # callable edge.  Late whole-program propagation uses these to revisit
        # an already-numbered edge when its callee gains another owned TA site
        # (or refines an existing per-owner constructor template), without
        # cloning the edge's previously-materialized state a second time.
        self._func_ta_call_targets: dict[
            tuple[int, int], dict[int, int]
        ] = {}
        self._func_ta_call_templates: dict[
            int, dict[int, tuple[str, ...]]
        ] = {}
        self._func_call_site_count: dict[str, int] = {}  # func_name -> count
        self._func_call_cs_map: dict[int, tuple[str, int]] = {}  # call_node_id -> (func_name, cs_idx)
        self._func_call_type_indices: dict[tuple[str, int, int], int] = {}
        self._family_state_indices: dict[tuple[str, int], int] = {}
        # Functions without a state: name -> mixture of argument types -> copy.
        self._copies_by_type: dict[str, dict[tuple, int]] = {}
        # Primitive type facts retained per written call AST and reconciled to
        # the emitted cs0/cs1/... identities after the stateful call graph is
        # closed. Pine explicitly permits an untyped parameter to inherit a
        # different type at each written call site.
        self._callable_bound_param_types_by_node: dict[int, list[PineType]] = {}
        # Refusal proofs are private to the relation. None is an explicit
        # unresolved declaration, never permission to recover a storage type.
        self._operator_types_by_node: dict[int, TypeSpec | None] = {}
        self._operator_definition_scopes = {}
        # The functions whose operators passed, each with the argument types of
        # a call: the same types again have nothing to tell.
        self._checked_calls: set[tuple] = set()
        self._operator_condition_errors: list[tuple[TypeSpec, SourceLocation | None]] = []
        # Diagnostic provenance only; never re-visit a condition's receiver.
        self._na_return_callables: dict[int, FuncDef] = {}
        self._func_callsite_param_types: dict[
            tuple[str, int], list[PineType]
        ] = {}
        self._func_callsite_return_types: dict[
            tuple[str, int], PineType
        ] = {}
        self._func_callsite_return_proof: dict[tuple[str, int], PineType] = {}
        # Textual nested calls whose identity is inherited from the active
        # parent clone rather than assigned a fixed source-level cs index.
        self._func_inherited_call_nodes: set[int] = set()
        # Exact callee identity for those removed mappings. Natural parent
        # clones still use active-index fallback, while a context-sensitive
        # fresh parent has no active index and needs this edge identity to
        # compose and dispatch its nested instance explicitly.
        self._func_inherited_call_names: dict[int, str] = {}
        # Per-function fixnan site ownership: func_name -> list of fixnan site
        # indices in self._fixnan_sites owned by that function. Mirrors the
        # TA-range slicing but for fixnan state, so per-call-site cloning can
        # mint fresh fixnan members per variant and the codegen dead-code pass
        # can skip fixnan state owned by dead functions.
        self._func_fixnan_indices: dict[str, list[int]] = {}
        # Functions with separate bodies despite owning no TA/series/var
        # state, such as pure wrappers around stateful callees.
        self._func_security_clone_only: set[str] = set()
        # Authoritative clone-name map: (func_name, cs_idx) -> {orig_member_name:
        # cloned_member_name}. The codegen rebuilds its TA remap from the
        # ``{orig}_cs{cs_idx}`` formula by default, but a TA site reached through
        # MULTIPLE enclosing functions (e.g. a helper cloned both directly and via
        # a range-widened outer function) can collide on that formula. When the
        # analyzer must disambiguate a clone's member name, it records the actual
        # chosen name here so the codegen consumes it verbatim instead of
        # re-deriving a colliding name. Empty for the common (no-collision) case,
        # keeping generated output byte-identical.
        self._func_cs_ta_clone_names: dict[tuple[str, int], dict[str, str]] = {}
        # All TA member names minted so far (base + clones), for O(1) collision
        # detection when minting a new clone.
        self._ta_member_names: set[str] = set()
        # UDT field definitions: type_name -> {field_name: PineType}
        self._udt_fields: dict[str, dict[str, PineType]] = {}
        # type_name -> its fields of type table, which the specs below leave out.
        self._udt_table_fields: dict[str, frozenset[str]] = {}
        # var_name -> UDT type for variables holding UDT instances
        self._udt_var_types: dict[str, str] = {}
        self._collection_types: dict[str, TypeSpec] = {}
        # (id(declaration), name) -> the same for each collection the script
        # declares outside a function: above, the last one of a name counts.
        self._script_collections: dict[tuple[int, str], TypeSpec] = {}
        # Collection metadata for callable locals must retain lexical identity.
        # Keys match FuncInfo.name: ``func`` for ordinary UDFs and
        # ``Type.method`` for UDT methods.  ``_collection_types`` remains the
        # top-level/on_bar registry consumed outside callable emission.
        self._func_collection_types: dict[str, dict[str, TypeSpec]] = {}
        # id(immediate branch/loop owner) -> raw local name -> TypeSpec.
        # A callable may legally reuse one raw name for unrelated collections
        # in sibling lexical blocks; keeping those bindings in the flat
        # callable inventory would make the last analyzed branch win.
        self._block_collection_types: dict[int, dict[str, TypeSpec | None]] = {}
        self._block_collection_owners: dict[int, str] = {}
        # id(callable-local VarDecl) -> its exact collection TypeSpec, or None
        # for a scalar/UDT tombstone. Codegen activates these in source order
        # after emitting each declaration RHS.
        self._callable_collection_bindings: dict[int, TypeSpec | None] = {}
        self._callable_collection_binding_owners: dict[int, str] = {}
        self._collection_scope_stack: list[str] = []
        self._udt_field_type_specs: dict[str, dict[str, TypeSpec]] = {}
        # Enum definitions: enum_name -> list of member names
        self._enum_defs: dict[str, list[str]] = {}
        self._enum_member_strings: dict[str, list[str]] = {}
        # request.security rebinding helpers for mutable globals
        self._global_binding_infos: dict[str, MutableGlobalInfo] = {}
        self._selection_store_results: set[str] = set()
        self._requested_string_history_globals: dict[str, VarDecl] = {}
        # The histories read by the request expression being inventoried.
        self._security_string_history_reads: dict[str, VarDecl] = {}
        self._price_string_history_reads: list[tuple[Subscript, TypeSpec | None, Symbol]] = []
        self._global_reassigned_names: set[str] = set()
        # Per request payload (node id): the number of statements each global
        # had where the request is called (``_security_replay_inventory``).
        self._security_call_knowledge: dict[int, dict[str, int]] = {}
        # Loops that a request can't repeat (``_complete_security_replays``).
        self._stateful_loops: frozenset[int] = frozenset()
        self._current_top_level_stmt: ASTNode | None = None
        self._global_scope = True
        self._static_vars: set[str] = set()
        # Stack of the enclosing functions' names. The top (or None at global
        # scope) is the owner of any ORIGINAL ``ta.*`` site minted right now
        # -- recorded on ``TACallSite.owner_func`` so the codegen dead-code
        # pass can tell borrowed clones apart from a dead function's own
        # sites (see contracts.TACallSite.owner_func).
        self._enclosing_func_names: list[str] = []
        # Array and matrix history reads (``a[1]``), each decided where the
        # visit meets it (pineforge_codegen/collection_history.py), and the
        # declarations writing each class member, by name (a sibling block's
        # declaration closes another one's history).
        self._collection_history_reads: list[HistoryRead] = []
        self._collection_history_checker: CollectionHistoryChecker | None = None
        # The reads ``a[0]`` in whose place the translation writes ``a`` already,
        # None where nothing would start over, and those found here in addition
        # (array_binding.name_present_reads).
        self._present_reads = present_reads
        self._present_found: set[tuple] = set()
        self._member_writer_decls: dict[str, set[int]] = {}
        # Exact TA targets borrowed through nested callable edges while visiting
        # the current callable body. Constructor templates are tracked
        # separately in ``_func_ta_ctor_args`` because state ownership also
        # matters for parameterless helpers such as ``ta.change``. ``None``
        # means no callable body is active.
        self._nested_ta_touched: set | None = None

        # Pre-populate builtins
        self._populate_builtins()

    def _populate_builtins(self) -> None:
        """Add built-in PineScript variables to the global scope."""
        dummy_loc = SourceLocation(file=self._filename, line=0, col=0, end_col=0)
        for name, ptype in BUILTIN_VARS.items():
            sym = Symbol(
                name=name,
                pine_type=ptype,
                is_series=name in BAR_FIELDS,
                is_var=False,
                is_const=False,
                const_value=None,
                scope="global",
                loc=dummy_loc,
            )
            sym._pf_builtin_condition_type = ptype
            self._symbols.define(sym)

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def analyze(
        self, *, trace_pragmas: list[PfTracePragma] | None = None,
    ) -> AnalyzerContext:
        """Run semantic analysis and return the analyzer context."""
        from .callable_history_names import restore_callable_diagnostics

        try:
            context = self._analyze(trace_pragmas)
        except CompileError as error:
            if self._present_found and not getattr(error, "limit", False):
                raise PresentReads(frozenset(self._present_found)) from error
            if restore_callable_diagnostics(self._ast, error.diagnostics):
                error.args = CompileError(error.diagnostics).args
            raise
        restore_callable_diagnostics(self._ast, context.diagnostics)
        return context

    def _analyze(self, trace_pragmas: list[PfTracePragma] | None) -> AnalyzerContext:
        require_main_script(self._ast, self._filename)
        validate_call_argument_order(self._ast, filename=self._filename)
        from ..builtin_keywords import bind_builtin_keywords
        bind_builtin_keywords(self._ast, filename=self._filename)
        self._value_bindings = ValueBindings(self._ast, self._filename, self._budget)
        self._value_bindings.resolve()
        from ..array_binding import bind_array_namespace_calls
        bind_array_namespace_calls(self._ast)
        from .callable_history_names import (
            separate_builtin_callable_locals, separate_builtin_script_declarations,
            separate_namesakes,
        )
        # A program ``pineforge_codegen._generate`` lowered was named apart
        # on its authored tree; this is for a tree analyzed directly.
        separate_builtin_script_declarations(
            self._ast, self._value_bindings, trace_pragmas,
        )
        separate_builtin_callable_locals(self._ast, self._value_bindings)
        mark_unread_results(
            self._ast, [pragma.expr_node for pragma in trace_pragmas or ()],
            ValueBindings.receiver_type, self._budget,
        )
        self._value_bindings.bind_parameter_copy_history()
        # Input keys are taken from the written names, so before any of them
        # is replaced.
        assign_input_keys(self._ast, self._budget)
        self._loop_type_sources = LoopTypeSources(self._ast)
        separate_namesakes(
            self._ast, self._value_bindings,
            self._loop_type_sources.widen_reassignments(
                self._value_bindings.declaration_bindings, budget=self._budget,
            ),
        )
        self._written_type = pine_type_query(
            self._loop_type_sources, self._value_bindings.declaration_bindings)
        self._block_namesakes = self._value_bindings.block_namesakes()
        # A later reassignment prevents an initializer from proving a
        # condition's type. Use the same spellings as the main visit.
        self._condition_reassigned_names = {
            node.target.name
            for node, _depth in iter_ast_nodes(self._ast)
            if isinstance(node, Assignment) and isinstance(node.target, Identifier)
        }
        self._method_signatures = inventory_method_signatures(self._ast)
        from .qualifiers import ParameterQualifiers
        self._parameter_qualifiers = ParameterQualifiers(
            self._ast, self._value_bindings.declaration_bindings,
            self._filename, self._budget,
        )
        self._visit(self._ast)
        self._warn_mixed_exit_ids()
        self._check_silent_values()
        # Bind the outer calls in trace order. The ordinary visitor owns
        # their whole argument subtrees, including nested calls and history.
        trace_calls: list[ExprStmt] = []
        self._trace_statements: list[ExprStmt] = []
        script_names = (self._ast.annotations or {}).get(AUTHORED_SCRIPT_NAMES, {})
        from ..function_overloads import bind_visible_calls

        authored = (self._ast.annotations or {}).get(AUTHORED_LOCAL_NAMES, {})
        visible = {authored[name]: name for name in self._func_defs if name in authored}
        method_names = {key.rsplit(".", 1)[-1] for key in self._method_signatures}
        for pragma in trace_pragmas or ():
            if visible:
                bind_visible_calls(pragma.expr_node, visible, self._budget)
            start = len(trace_calls)
            pending = [pragma.expr_node]
            while pending:
                node = pending.pop()
                if isinstance(node, FuncCall):
                    callee = node.callee
                    if ((isinstance(callee, Identifier) and callee.name in self._func_defs)
                            or (isinstance(callee, MemberAccess)
                                and callee.member in method_names
                                and not (isinstance(callee.object, Identifier)
                                         and callee.object.name in _BUILTIN_NAMESPACE_NAMES
                                         and self._symbols.resolve(callee.object.name) is None))
                            or (isinstance(callee, MemberAccess)
                                and ValueBindings.namespace_name(callee.object) == "ta"
                                and callee.member in TA_CLASS_MAP)
                            or (isinstance(callee, MemberAccess) and callee.member == "sum"
                                and ValueBindings.namespace_name(callee.object) == "math")):
                        trace_calls.append(ExprStmt(expr=node, loc=node.loc))
                        continue
                    # A callee names a callable, not a value the trace reads.
                    pending.extend(child for child in syntax_children(node)
                                   if child is not callee)
                    if isinstance(callee, MemberAccess):
                        pending.append(callee)
                    continue
                # A plain read binds where the trace runs: the script's top
                # level, after its body. That covers every name resolving to a
                # script declaration there, not only the private spellings of
                # ``AUTHORED_SCRIPT_NAMES`` (declarations named apart).
                if (isinstance(node, Identifier)
                        and (node.name in BUILTIN_VARS or node.name in script_names
                             or getattr(self._identifier_symbol(node),
                                        "_pf_decl_node_id", None) is not None)):
                    self._visit_Identifier(node)
                if (isinstance(node, Subscript) and isinstance(node.object, Identifier)
                        and (node.object.name in BUILTIN_VARS
                             or node.object.name in script_names)):
                    self._visit_Identifier(node.object)
                    self._register_history_receiver(
                        node, self._history_receiver_type_spec(node.object),
                    )
                pending.extend(syntax_children(node))
            if len(trace_calls) > start:
                self._trace_statements.append(ExprStmt(
                    expr=pragma.expr_node, loc=pragma.expr_node.loc,
                ))
        if trace_calls:
            traces = replace(self._ast, body=trace_calls)
            bind_builtin_keywords(traces, filename=self._filename)
            first_site = len(self._ta_call_sites)
            self._visit(traces)
            # A guarded call cannot be evaluated by batch precalculation.
            for site in self._ta_call_sites[first_site:]:
                site.is_static = False
        for pragma in trace_pragmas or ():
            self._refuse_lost_requests(pragma.expr_node)
        if self._operator_condition_errors:
            condition_type, location = self._operator_condition_errors[0]
            self._error(
                f"The ?: operator requires a bool condition; found {condition_type}.",
                location,
            )
        if self._present_found:
            raise PresentReads(frozenset(self._present_found))
        collection_history = self._check_collection_history()
        self._check_forward_tuple_helper_wrappers()
        from .callable_history_names import (
            separate_shared_histories, separate_shared_members,
        )
        separated = bool(self._history_declarations) and separate_shared_histories(
            self._ast, self._value_bindings, self._history_declarations,
            self._histories_over_maps, self._callable_maps(),
            self._request_only_functions(),
        )
        if not separated:
            shared = (self._shadowing_block_declarations()
                      | self._qualify_colliding_func_var_members())
            if shared:
                separate_shared_members(self._ast, self._value_bindings, shared)
                separated = True
        if separated:
            # Rebuild every inventory, including call-site clones, with the
            # newly separated declarations' private storage spellings.
            return Analyzer(
                self._ast, filename=self._filename, budget=self._budget,
                session_clones=self._session_clones,
                excluded_array_history_owners=self._excluded_array_history_owners,
                excluded_string_replays=self._excluded_string_replays,
                present_reads=self._present_reads,
            ).analyze(trace_pragmas=trace_pragmas)
        self._record_nonpersistent_histories()

        # Propagate call-site counts to sub-functions called within
        # multi-call-site functions. If f() has N call sites and calls g()
        # internally, g() also needs N call-site variants so each f_csK
        # can call g_csK with isolated state.
        self._propagate_call_site_counts()
        # A request's evaluator (also through helpers) and a field default
        # don't run on a written chart call's clock. Revisit just this case
        # with those owners on their original refusal/legacy typing path.
        excluded = self._excluded_array_history_owners.union(
            r.owner for r in self._collection_history_reads
            if r.owner in self._callables_off_the_chart)
        if excluded != self._excluded_array_history_owners:
            return Analyzer(
                self._ast, filename=self._filename, budget=self._budget,
                session_clones=self._session_clones, excluded_array_history_owners=excluded,
                excluded_string_replays=self._excluded_string_replays,
                present_reads=self._present_reads,
            ).analyze(trace_pragmas=trace_pragmas)

        # Even globals declared after a helper now have their bindings.
        self._resolve_request_tickers()

        # Keep only truly pure global expressions for request.security rebinding.
        # Globals later reassigned with := become series/stateful variables and
        # must not be rebound to their declaration-time initializer.
        for name, info in self._global_binding_infos.items():
            info.is_series = name in self._series_vars

        requested_results = self._selection_store_results.intersection(
            name for call in self._security_calls for name in call.mutable_globals
        ) if self._selection_store_results else set()
        mutable_global_infos = {
            name: info
            for name, info in self._global_binding_infos.items()
            if info.is_var or name in self._global_reassigned_names or name in requested_results
        }
        self._retain_security_value_copies(mutable_global_infos)
        self._complete_security_replays()
        self._replay_pre_call_mutable_globals(mutable_global_infos)
        # A requested string global needs a string Series in the ordinary
        # emitted helper too. Keep the old chart-only price binding when no
        # request reads the declaration's history.
        for read, spec, symbol in self._price_string_history_reads:
            if self._requested_string_history_globals.get(symbol.name) is symbol._pf_decl_node:
                self._register_history_receiver(read, spec, script_symbol=symbol)
            else:
                self._series_bar_fields.add(symbol.name)
        for name, info in self._global_binding_infos.items():
            info.is_series = name in self._series_vars

        for info in self._global_binding_infos.values():
            if info.holds_array:
                # A request's copy of an array is one array, not a series of them.
                info.is_series = False
        pure_global_expr_map = {
            k: v for k, v in self._global_expr_map.items() if k not in mutable_global_infos
        }
        # An array that a request copies is a variable that lines write, for
        # requests. On the chart it keeps the type its declaration gives it.
        for name in sorted({name for call in self._security_calls for name in call.mutable_globals}):
            info = self._global_binding_infos.get(name)
            if info is not None and info.holds_array:
                mutable_global_infos.setdefault(name, info)
        # Keep immutable initializers available to requests which only need
        # their current value. Requests which index one hold it in their
        # replay inventory, just like a reassigned series.
        for name, decl in self._requested_string_history_globals.items():
            if name not in mutable_global_infos:
                mutable_global_infos[name] = replace(
                    self._global_binding_infos[name], is_series=True, source_stmts=[decl]
                )

        # The generator also walks the program to find live helper variants
        # and allocate history. Include the bound traces in that walk without
        # changing the caller's tree or emitting them as ordinary statements.
        program = self._ast
        if self._trace_statements:
            program = replace(program, body=[*program.body, *self._trace_statements])
        for site in self._ta_call_sites:
            self._bind_block_locals(site)
            nodes = getattr(site, "_bound_ctor_nodes", site.ctor_nodes)
            site.shown_ctor_args = [self._quote(node) for node in nodes]
        ctx = AnalyzerContext(
            ast=program,
            pf_trace_pragmas=trace_pragmas or [],
            symbols=self._symbols,
            ta_call_sites=self._ta_call_sites,
            series_vars=self._series_vars,
            series_var_members=self._series_var_members,
            series_decl_nodes=self._series_decl_nodes,
            series_decl_bindings=self._series_decl_bindings,
            series_bar_fields=self._series_bar_fields,
            var_members=self._var_members,
            func_infos=self._func_infos,
            fixnan_sites=self._fixnan_sites,
            func_fixnan_indices=self._func_fixnan_indices,
            func_cs_fixnan_clone_names=self._func_cs_fixnan_clone_names,
            strategy_params=self._strategy_params,
            diagnostics=self._diagnostics,
            filename=self._filename,
            global_var_decls=self._global_var_decls,
            global_expr_map=pure_global_expr_map,
            requested_string_history_globals=self._requested_string_history_globals,
            identifier_binding_scopes=dict(self._identifier_binding_scopes),
            # Only identifiers visited as values are chart reads. The header
            # also resolves names, but never visits them as chart expressions.
            identifier_decl_bindings={
                read: self._identifier_decl_bindings[read] for read in self._identifier_binding_nodes
            },
            written_decl_bindings={
                id(name): self._value_bindings.ctor_binding(name)
                for name, *_use in self._value_bindings.uses
            },
            primitive_block_shadow_types=dict(self._primitive_block_shadow_types),
            for_counter_types=dict(self._for_counter_types),
            identifier_binding_nodes=dict(self._identifier_binding_nodes),
            field_receiver_types=self._field_receiver_types,
            var_member_init_exprs=self._var_member_init_exprs,
            var_member_metadata_by_node=self._var_member_metadata_by_node,
            var_member_type_specs_by_node=self._var_member_type_specs_by_node,
            var_member_owners_by_node=self._var_member_owners_by_node,
            func_ta_ranges=self._func_ta_ranges,
            func_ta_indices=self._func_ta_indices,
            func_call_cs_map=self._func_call_cs_map,
            method_call_bindings=dict(self._method_call_bindings),
            method_call_targets=self._method_targets,
            func_inherited_call_names=dict(
                self._func_inherited_call_names
            ),
            func_call_site_counts=self._func_call_site_count,
            func_call_type_indices=self._func_call_type_indices,
            func_copies_by_type=set(self._copies_by_type),
            func_callsite_param_types={
                key: tuple(types)
                for key, types in self._func_callsite_param_types.items()
            },
            func_callsite_return_types=dict(
                self._func_callsite_return_types
            ),
            func_callsite_param_specs={
                **{
                    key: self._callable_bound_param_specs_by_node[node_id]
                    for node_id, key in self._func_call_cs_map.items()
                    if node_id in self._callable_bound_param_specs_by_node
                },
                **self._func_callsite_param_specs,
            },
            func_callsite_return_specs={
                **{
                    key: self._callable_bound_return_specs_by_node[node_id]
                    for node_id, key in self._func_call_cs_map.items()
                    if node_id in self._callable_bound_return_specs_by_node
                },
                **self._func_callsite_return_specs,
            },
            func_callsite_array_specs=dict(self._func_callsite_array_specs),
            func_callsite_texts=dict(self._func_callsite_texts),
            func_value_call_edges=dict(self._callable_edge_specs),
            func_value_return_specs=dict(self._callable_return_specs_by_profile),
            func_declared_param_type_specs={
                name: tuple(specs)
                for name, specs in self._func_param_type_specs.items()
            },
            func_security_clone_only=self._func_security_clone_only,
            session_history_unsafe=self._session_history_unsafe,
            session_uncloned=self._session_uncloned,
            func_cs_ta_clone_names=self._func_cs_ta_clone_names,
            udt_defs=self._udt_fields,
            enum_defs=self._enum_defs,
            enum_member_strings=self._enum_member_strings,
            security_calls=getattr(self, "_security_calls", []),
            stateful_loops=self._stateful_loops,
            global_mutable_infos=mutable_global_infos,
            ordinary_global_binding_names=set(
                self._ordinary_global_binding_names
            ),
            ordinary_global_series_names=set(
                self._ordinary_global_series_names
            ),
            func_var_members=self._func_var_members,
            func_var_storage_names={
                owner: dict(names)
                for owner, names in self._func_var_storage_names.items()
            },
            func_series_vars=self._func_series_vars,
            collection_history=collection_history,
            func_global_history_reads={
                owner: list(names)
                for owner, names in self._func_global_history_reads.items()
            },
            func_global_history_nodes=dict(self._func_global_history_nodes),
            nonpersistent_series_decl_names=set(
                self._nonpersistent_series_decl_names
            ),
            func_nonpersistent_series_vars={
                owner: set(names)
                for owner, names in (
                    self._func_nonpersistent_series_vars.items()
                )
            },
            func_return_type_specs=dict(self._func_return_type_specs),
            udt_var_types=dict(self._udt_var_types),
            collection_types=dict(self._collection_types),
            script_collections=dict(self._script_collections),
            func_collection_types={
                name: dict(specs)
                for name, specs in self._func_collection_types.items()
            },
            block_collection_types={
                owner_id: dict(specs)
                for owner_id, specs in self._block_collection_types.items()
            },
            block_collection_owners=dict(self._block_collection_owners),
            callable_collection_bindings=dict(
                self._callable_collection_bindings
            ),
            callable_name_types=self._callable_read_types | {
                decl: self._var_decl_types_by_node[decl]
                for decl in self._callable_collection_bindings
                if decl in self._var_decl_types_by_node
            },
            callable_collection_binding_owners=dict(
                self._callable_collection_binding_owners
            ),
            udt_field_type_specs=dict(self._udt_field_type_specs),
            block_var_renames=dict(self._block_var_renames),
        )
        # Settings use their source bindings after block shadows are known.
        from ..codegen.strategy_declaration import resolve_strategy_declarations
        ctx.strategy_params.update(resolve_strategy_declarations(
            ctx, self._identifier_decl_bindings, self._global_reassigned_names,
            self._filename, self._budget,
        ))
        return ctx

    def _check_forward_tuple_helper_wrappers(self) -> None:
        """Fail before codegen on a tuple wrapper calling a later definition.

        Direct terminal tuple metadata can be propagated after the callee is
        analyzed, but the earlier wrapper body did not register that callee's
        ordinary FuncInfo/call graph. Emitting it would therefore reach an
        unknown-function error in codegen. Keep the boundary explicit until
        forward callable registration itself is implemented.
        """
        positions = {
            stmt.name: index
            for index, stmt in enumerate(self._ast.body)
            if isinstance(stmt, FuncDef)
        }
        for wrapper_name, wrapper_def in self._func_defs.items():
            terminal = self._direct_terminal_return_expr(wrapper_def)
            if not (
                isinstance(terminal, FuncCall)
                and isinstance(terminal.callee, Identifier)
            ):
                continue
            callee_name = terminal.callee.name
            if callee_name not in self._tuple_shapes:
                continue
            if positions.get(callee_name, -1) <= positions.get(wrapper_name, -1):
                continue
            self._error(
                "Tuple-return helper wrapper "
                f"'{wrapper_name}' calls later-defined helper '{callee_name}'; "
                "forward tuple-wrapper calls are not supported yet. "
                f"Move '{callee_name}' above '{wrapper_name}' before passing "
                "the wrapper to request.security().",
                terminal.loc,
            )

    def _refresh_direct_typed_method_wrapper_returns(self) -> None:
        """Reconcile direct sibling-method return types without revisiting AST.

        Method signatures are inventoried before source-order analysis so a
        call to a later declaration binds to the authored method, but the
        callee's body-derived return type does not exist yet.  A direct wrapper
        such as ``outer(H self) => self.inner()`` therefore initially receives
        the generic scalar fallback.  Once declarations are registered, copy
        the exact terminal callee contract through direct first-parameter
        receiver edges to a fixed point.  This pass is deliberately structural: it does
        not call ``_visit`` and cannot duplicate TA, fixnan or written-callsite
        state.
        """
        infos = {info.name: info for info in self._func_infos}
        if not infos:
            return

        def direct_callee_key(info: FuncInfo) -> str | None:
            node = info.node
            if (
                node is None
                or not info.is_udt_method
                or not node.params
            ):
                return None
            terminal = self._direct_terminal_return_expr(node)
            if not (
                isinstance(terminal, FuncCall)
                and isinstance(terminal.callee, MemberAccess)
                and isinstance(terminal.callee.object, Identifier)
                and terminal.callee.object.name == node.params[0]
            ):
                return None
            if not info.param_type_specs:
                return None
            receiver_name = method_receiver_type_name(
                info.param_type_specs[0]
            )
            if receiver_name is None:
                return None
            return f"{receiver_name}.{terminal.callee.member}"

        # One newly resolved leaf can unlock one wrapper edge per pass.  Cycles
        # without an exact leaf retain their existing fail-closed fallback.
        for _ in range(len(infos) + 1):
            changed = False
            for wrapper in infos.values():
                callee_key = direct_callee_key(wrapper)
                callee = infos.get(callee_key) if callee_key else None
                if callee is None:
                    continue

                if (
                    callee.return_type not in {PineType.UNKNOWN, PineType.VOID}
                    and wrapper.return_type != callee.return_type
                ):
                    wrapper.return_type = callee.return_type
                    self._func_return_types[wrapper.name] = callee.return_type
                    changed = True

                callee_spec = callee.return_type_spec
                if (
                    callee_spec is not None
                    and wrapper.return_type_spec != callee_spec
                ):
                    wrapper.return_type_spec = callee_spec
                    self._func_return_type_specs[wrapper.name] = callee_spec
                    changed = True

                if (
                    callee.udt_return_type is not None
                    and wrapper.udt_return_type != callee.udt_return_type
                ):
                    wrapper.udt_return_type = callee.udt_return_type
                    self._func_udt_return_types[wrapper.name] = (
                        callee.udt_return_type
                    )
                    changed = True

                shape = self._tuple_shapes.get(callee.name)
                if shape is not None and self._tuple_shapes.get(wrapper.name) != shape:
                    self._tuple_shapes[wrapper.name] = shape
                    wrapper.returns_tuple = True
                    wrapper.tuple_element_count = shape.size
                    changed = True
            if not changed:
                break

    def _qualify_colliding_func_var_members(self) -> set[tuple[int, str]]:
        """Give colliding ordinary-UDF primitive/collection vars distinct storage.

        Returns ``(id(declaration), name)`` of the persistent declarations
        this cannot serve: their names have to differ.

        Pine function locals are lexical, but persistent locals are lowered to
        generated class members.  Historically the direct FuncDef path used the
        raw Pine spelling as that member identity, so two functions declaring
        ``var float state`` shared both the member and the raw-name-keyed
        initializer cache.  Separate init flags did not help: both flags still
        guarded writes into one member, and the later definition's initializer
        won for *both* functions.

        Keep this first migration deliberately bounded:

        * direct persistent declarations in ordinary ``FuncDef`` bodies only;
        * only groups whose exact types are primitive or a supported collection;
        * only when its member collides with another persistent/global binding;
        * no output change for a non-colliding source.

        ``func_var_members`` deliberately retains raw lexical names.  The new
        ``func_var_storage_names`` overlay lets codegen clone exact members and
        activate raw->storage remaps at each declaration site without making a
        future local shadow earlier global reads.
        """
        direct_node_ids_by_owner = {
            owner: {
                id(stmt)
                for stmt in func_def.body
                if isinstance(stmt, VarDecl)
                and (stmt.is_var or stmt.is_varip)
            }
            for owner, func_def in self._func_defs.items()
        }

        bindings_by_member: dict[str, list[int]] = {}
        for node_id, meta in self._var_member_metadata_by_node.items():
            bindings_by_member.setdefault(meta[1], []).append(node_id)
        ordinary_global_members = set(self._ordinary_global_binding_names)
        nonpersistent_series_raw_names = {
            name
            for node_id, name in self._series_decl_bindings
            if node_id not in self._var_member_metadata_by_node
        }

        qualifiable_bindings: list[tuple[int, str, VarDecl]] = []
        for node_id, meta in self._var_member_metadata_by_node.items():
            node, _member_name, _ptype, _init, is_callable_scoped = meta
            owner = self._var_member_owners_by_node.get(node_id)
            if (not is_callable_scoped
                    or owner not in self._func_defs
                    or node_id not in direct_node_ids_by_owner.get(owner, set())
                    or not isinstance(node, VarDecl)):
                continue
            self._func_var_storage_names.setdefault(owner, {})[node.name] = (
                meta[1]
            )
            spec = self._var_member_type_specs_by_node.get(node_id)
            reserves_raw_series = meta[1] in nonpersistent_series_raw_names

            # Only a storage identity that is currently shared needs
            # migration.  This includes global-vs-UDF and method-vs-UDF
            # collisions, plus a declaration-bound non-persistent Series that
            # needs to retain the raw member spelling, not just two ordinary
            # UDF owners.
            if (len(bindings_by_member.get(meta[1], [])) < 2
                    and meta[1] not in ordinary_global_members
                    and not reserves_raw_series):
                continue

            # The current overlay is owner/raw keyed.  If this owner has two
            # declaration nodes already sharing the member (for example a
            # direct local plus a first nested-block shadow), it cannot route
            # them independently.  Leave both untouched so the exact-member
            # collision diagnostic below fails closed instead of pretending
            # the owner was repaired while silently targeting the outer var.
            same_owner_nodes = [
                other_id
                for other_id in bindings_by_member[meta[1]]
                if self._var_member_owners_by_node.get(other_id) == owner
            ]
            if len(same_owner_nodes) > 1:
                continue

            if (spec is not None
                    and spec.kind in {
                        "primitive", "array", "map", "matrix",
                    }):
                qualifiable_bindings.append((node_id, owner, node))

        # Protect every existing user/class identity, including names declared
        # later in source.  The deterministic allocator advances its leading
        # token when the user already occupies a base or derived clone spelling.
        used_names = {
            name for name, _ptype, _init in self._var_members
        }
        used_names.update(name for name, _ptype in self._global_var_decls)
        used_names.update(self._series_vars)
        used_names.update(self._func_defs)

        # Generated members are referenced as bare identifiers inside emitted
        # methods.  Protect against every authored identifier, not only class
        # members: a parameter/plain local/loop binder named like the helper
        # token (or one of its ``_csN`` / ``__niN`` clones) would otherwise
        # shadow the intended member in C++.
        authored_names: set[str] = set()

        def collect_authored_names(value: Any) -> None:
            if isinstance(value, Identifier):
                authored_names.add(value.name)
            if isinstance(value, VarDecl):
                authored_names.add(value.name)
            elif isinstance(value, TupleAssign):
                authored_names.update(
                    name for name in value.names if name != "_"
                )
            elif isinstance(value, ForStmt):
                if value.var:
                    authored_names.add(value.var)
            elif isinstance(value, ForInStmt):
                if value.var:
                    authored_names.add(value.var)
                authored_names.update(
                    name for name in (value.vars or []) if name != "_"
                )
            elif isinstance(value, (FuncDef, MethodDef)):
                authored_names.add(value.name)
                authored_names.update(value.params)
            if isinstance(value, ASTNode):
                for child in vars(value).values():
                    collect_authored_names(child)
            elif isinstance(value, (list, tuple)):
                for child in value:
                    collect_authored_names(child)
            elif isinstance(value, dict):
                for child in value.values():
                    collect_authored_names(child)

        collect_authored_names(self._ast)
        used_names.update(authored_names)

        allocated_storage_names: set[str] = set()

        def generated_namespace_overlaps(candidate: str, other: str) -> bool:
            """Whether either base can be emitted as the other's clone.

            Stateful call-site and nested-instance storage is derived by
            appending ``_csN`` / ``__niN`` to the persistent member base.  A
            distinct owner can legitimately make one of those suffixes part
            of its authored function name (for example ``left`` and
            ``left_cs1``), so exact-name reservation alone is insufficient.
            Reserve the derived namespaces symmetrically, independent of
            source-definition order.
            """
            return any(
                candidate.startswith(f"{other}{suffix}")
                or other.startswith(f"{candidate}{suffix}")
                for suffix in ("_cs", "__ni")
            )

        def helper_name_conflicts(candidate: str) -> bool:
            return (
                candidate in used_names
                or any(
                    generated_namespace_overlaps(candidate, name)
                    for name in used_names
                )
                or any(
                    generated_namespace_overlaps(candidate, allocated)
                    for allocated in allocated_storage_names
                )
            )

        storage_sequence = 0
        for node_id, owner, node in qualifiable_bindings:
            # Start in a codegen-reserved namespace so an adversarial but
            # valid raw name such as ``_fvinit_left`` cannot equal a
            # generated function-init flag.  Put a monotonically allocated
            # token before every authored component: appending ``_2`` to a
            # clone-shaped base (``left_cs1``) would remain inside the
            # earlier base's ``_cs*`` namespace forever.  Advancing this
            # leading token instead always reaches a disjoint namespace.
            # Non-colliding sources never enter this path and therefore
            # retain byte-identical output.
            while True:
                storage_sequence += 1
                member_name = (
                    f"_pfv_{storage_sequence}_{node.name}__{owner}"
                )
                if not helper_name_conflicts(member_name):
                    break
            used_names.add(member_name)
            allocated_storage_names.add(member_name)

            old = self._var_member_metadata_by_node[node_id]
            self._var_member_metadata_by_node[node_id] = (
                old[0], member_name, old[2], old[3], old[4],
            )
            self._func_var_storage_names[owner][node.name] = member_name

        qualified_raw_names = {
            raw_name
            for storage_names in self._func_var_storage_names.values()
            for raw_name, storage_name in storage_names.items()
            if storage_name != raw_name
        }
        exact_series_bindings = set(self._series_decl_bindings)
        exact_series_node_ids = {
            node_id for node_id, _name in exact_series_bindings
        }
        for name, (node_id, ptype, expr) in (
            self._ordinary_global_binding_info.items()
        ):
            is_exact_series = (
                (node_id, name) in exact_series_bindings
                or (
                    node_id in self._series_decl_nodes
                    and node_id not in exact_series_node_ids
                )
            )
            if is_exact_series:
                self._ordinary_global_series_names.add(name)
                continue
            if name not in qualified_raw_names:
                continue
            # A same-named callable history binding can suppress this scalar
            # or collection from the legacy raw ``global_var_decls`` list.
            # Restore only collision-qualified globals from their exact
            # declaration record; all unrelated generated output stays stable.
            if not any(existing == name for existing, _ in self._global_var_decls):
                self._global_var_decls.append((name, ptype))
            if expr is not None:
                self._global_expr_map[name] = expr

        # Rebuild the two flat, member-keyed inventories from the exact
        # declaration metadata.  Dict insertion order is source-analysis order;
        # unresolved out-of-scope raw collisions retain their established
        # last-initializer-wins behavior rather than being silently broadened.
        self._var_members = []
        self._var_member_init_exprs = {}
        for _node_id, meta in self._var_member_metadata_by_node.items():
            node, member_name, ptype, init_str, _callable = meta
            self._var_members.append((member_name, ptype, init_str))
            if node.value is not None:
                self._var_member_init_exprs[member_name] = node.value

        # History tracking is declaration-exact.  Replace only the persistent
        # member portion of the set so renamed Series members (and later their
        # call-site clones) keep the right storage type.
        old_persistent_members = {
            meta[1] for meta in self._var_member_metadata_by_node.values()
        }
        # The set above contains the post-rename names; include pre-rename raw
        # spellings from every declaration to remove stale entries as well.
        old_persistent_members.update(
            meta[0].name for meta in self._var_member_metadata_by_node.values()
        )
        nonpersistent_series = (
            self._series_var_members - old_persistent_members
        )
        exact_persistent_series = {
            self._var_member_metadata_by_node[node_id][1]
            for node_id in self._series_decl_nodes
            if node_id in self._var_member_metadata_by_node
        }
        self._series_var_members = (
            nonpersistent_series | exact_persistent_series
        )

        # A member that several declarations still share is outside the
        # owner/raw overlay's scope (for example two methods, an object, a
        # drawing, or a variable and its first namesake in a nested block).
        # The script's own declaration keeps the written name, each other one
        # takes a private name.
        remaining_by_member: dict[str, list[int]] = {}
        for node_id, meta in self._var_member_metadata_by_node.items():
            remaining_by_member.setdefault(meta[1], []).append(node_id)

        shared: set[str] = set()
        for member_name, node_ids in remaining_by_member.items():
            # An ordinary global counts without a persistent declaration-node
            # entry of its own.
            binding_count = len(node_ids) + int(
                member_name in ordinary_global_members
            )
            if binding_count > 1:
                shared.add(self._var_member_metadata_by_node[node_ids[-1]][0].name)
        own = {id(stmt) for stmt in self._ast.body}
        return {
            (node_id, meta[0].name)
            for node_id, meta in self._var_member_metadata_by_node.items()
            if meta[0].name in shared and node_id not in own
        }

    def _request_only_functions(self) -> set[str]:
        """The functions no chart path calls.

        A helper reached exclusively through a request.security expression,
        transitive calls included, does not use the ordinary class Series
        member: the security emitter keys its local history by
        evaluator/function/source identity.
        """
        known_func_names = set(self._func_defs)
        security_expression_ids = {
            id(sec.expression)
            for sec in getattr(self, "_security_calls", []) or []
            if getattr(sec, "expression", None) is not None
        }
        ordinary_roots: set[str] = set()
        security_roots: set[str] = set()
        call_edges: dict[str, set[str]] = {}

        def scan_calls(
            value: Any,
            owner: str | None,
            in_security: bool = False,
        ) -> None:
            if value is None:
                return
            in_security = in_security or id(value) in security_expression_ids
            if isinstance(value, (FuncDef, MethodDef)):
                return
            if isinstance(value, FuncCall):
                callee = value.callee
                if (isinstance(callee, Identifier)
                        and callee.name in known_func_names):
                    if in_security:
                        security_roots.add(callee.name)
                    elif owner is None:
                        ordinary_roots.add(callee.name)
                    else:
                        call_edges.setdefault(owner, set()).add(callee.name)
            if isinstance(value, (list, tuple)):
                for item in value:
                    scan_calls(item, owner, in_security)
                return
            if isinstance(value, dict):
                for item in value.values():
                    scan_calls(item, owner, in_security)
                return
            if isinstance(value, ASTNode):
                for child in vars(value).values():
                    scan_calls(child, owner, in_security)

        scan_calls(self._ast.body, None)
        for owner, func_def in self._func_defs.items():
            scan_calls(func_def.body, owner)

        def reachable(roots: set[str]) -> set[str]:
            found = set(roots)
            pending = list(roots)
            while pending:
                owner = pending.pop()
                for callee in call_edges.get(owner, set()):
                    if callee in found:
                        continue
                    found.add(callee)
                    pending.append(callee)
            return found

        return reachable(security_roots) - reachable(ordinary_roots)

    def _record_nonpersistent_histories(self) -> None:
        """Keep the names of the histories no ``var`` holds, and each
        function's own among them, for the emitter."""
        from .value_bindings import _declared_names

        histories = {
            key for key in self._series_decl_bindings
            if key[0] not in self._var_member_metadata_by_node
        }
        self._nonpersistent_series_decl_names = {name for _, name in histories}
        for func in self._ast.body:
            if not histories or not isinstance(func, FuncDef):
                continue
            for node, _ in iter_ast_nodes(func):
                for name in _declared_names(node):
                    if (id(node), name) in histories:
                        self._func_nonpersistent_series_vars.setdefault(
                            func.name, set()
                        ).add(name)

    def _callable_maps(self) -> set[tuple[int, str]]:
        """Each ``var`` of a callable that holds a map, by ``(id(declaration),
        name)``.

        A function's map whose name another member has too is not among them:
        ``_qualify_colliding_func_var_members`` gives it one of its own.
        """
        members = Counter(
            meta[1] for meta in self._var_member_metadata_by_node.values())
        members.update(self._ordinary_global_binding_names)
        found = set()
        for node_id, meta in self._var_member_metadata_by_node.items():
            name = meta[0].name
            owner = self._var_member_owners_by_node.get(node_id)
            if (not (owner in self._func_defs and members[name] > 1)
                    and self._type_spec_contains_map(
                        self._func_collection_types.get(owner, {}).get(name))):
                found.add((node_id, name))
        return found

    def _shadowing_block_declarations(self) -> set[tuple[int, str]]:
        """The block declarations that cannot keep the name of the script's
        own declaration they shadow, as ``(id(declaration), name)``.

        Same-typed primitive non-history declarations retain their lexical
        locals, and float-outer/int-inner retains its existing widening route.
        Scalar tuple elements are C++ locals, but numeric conversions and
        boolean formatting can still look up storage by name. If the types
        differ and either is a string or bool, the tuple element needs its
        own name. A plain block-local string can keep a script-level float's
        name when both types are declared or literal. Aggregate/UDT registries,
        persistent members and a name's primitive type remain raw-name keyed,
        so every other shadow needs another name. A plain local whose history
        is read has a private name by now.
        """
        def tuple_binding_type(
            stmt: TupleAssign, name: str
        ) -> tuple[PineType, TypeSpec]:
            try:
                index = stmt.names.index(name)
            except ValueError:
                index = -1
            declared_types = self._tuple_element_types_by_node.get(id(stmt), ())
            if 0 <= index < len(declared_types):
                pine_type = declared_types[index]
                return pine_type, TypeSpec.primitive(pine_type.value)
            element_types = self._tuple_element_types_by_node.get(
                id(stmt.value), ()
            )
            inferred = (
                element_types[index]
                if 0 <= index < len(element_types)
                else PineType.FLOAT
            )
            # Mirrors _visit_TupleAssign: bool is the only newly exact family;
            # all numeric elements retain the established float storage.
            pine_type = (
                PineType.BOOL if inferred == PineType.BOOL else PineType.FLOAT
            )
            return pine_type, TypeSpec.primitive(pine_type.value)

        direct: dict[str, tuple[ASTNode, PineType, TypeSpec | None]] = {}
        for stmt in self._ast.body:
            if isinstance(stmt, VarDecl):
                direct[stmt.name] = (
                    stmt, *self._var_decl_types_by_node.get(
                        id(stmt), (PineType.UNKNOWN, None)
                    ),
                )
            elif isinstance(stmt, TupleAssign):
                for name in stmt.names:
                    if name != "_":
                        direct[name] = (stmt, *tuple_binding_type(stmt, name))

        def nested_bindings(
            stmts: list[ASTNode], primitive_mismatch_unsafe: bool
        ):
            for stmt in stmts:
                if isinstance(stmt, VarDecl):
                    yield from embedded_bindings(stmt.value)
                    yield stmt, stmt.name, primitive_mismatch_unsafe
                    continue
                if isinstance(stmt, TupleAssign):
                    yield from embedded_bindings(stmt.value)
                    for name in stmt.names:
                        if name != "_":
                            yield stmt, name, primitive_mismatch_unsafe
                    continue
                if isinstance(stmt, IfStmt):
                    yield from embedded_bindings(stmt.condition)
                    yield from nested_bindings(stmt.body, True)
                    yield from nested_bindings(stmt.else_body or [], True)
                elif isinstance(stmt, (ForStmt, ForInStmt)):
                    if isinstance(stmt, ForStmt):
                        yield from embedded_bindings(stmt.start)
                        yield from embedded_bindings(stmt.end)
                        yield from embedded_bindings(stmt.step)
                    else:
                        yield from embedded_bindings(stmt.iterable)
                    yield from nested_bindings(stmt.body, True)
                elif isinstance(stmt, WhileStmt):
                    yield from embedded_bindings(stmt.condition)
                    yield from nested_bindings(stmt.body, True)
                elif isinstance(stmt, SwitchStmt):
                    yield from embedded_bindings(stmt.expr)
                    for _case, body in stmt.cases:
                        yield from embedded_bindings(_case)
                        yield from nested_bindings(body, True)
                    yield from nested_bindings(stmt.default_body or [], True)
                elif isinstance(stmt, Assignment):
                    yield from embedded_bindings(stmt.target)
                    yield from embedded_bindings(stmt.value)
                elif isinstance(stmt, ExprStmt):
                    yield from embedded_bindings(stmt.expr)

        def embedded_bindings(value: Any):
            """Yield declarations in expression-valued control-flow blocks."""
            if value is None or isinstance(value, (FuncDef, MethodDef)):
                return
            if isinstance(value, IfStmt):
                yield from embedded_bindings(value.condition)
                yield from nested_bindings(value.body, True)
                yield from nested_bindings(value.else_body or [], True)
                return
            if isinstance(value, SwitchStmt):
                yield from embedded_bindings(value.expr)
                for case_expr, body in value.cases:
                    yield from embedded_bindings(case_expr)
                    yield from nested_bindings(body, True)
                yield from nested_bindings(value.default_body or [], True)
                return
            if isinstance(value, (list, tuple)):
                for item in value:
                    yield from embedded_bindings(item)
                return
            if isinstance(value, dict):
                for item in value.values():
                    yield from embedded_bindings(item)
                return
            if isinstance(value, ASTNode):
                for child in vars(value).values():
                    yield from embedded_bindings(child)

        top_level_blocks: list[tuple[list[ASTNode], bool]] = []
        for stmt in self._ast.body:
            if isinstance(stmt, IfStmt):
                top_level_blocks.extend([
                    (stmt.body, True), (stmt.else_body or [], True)
                ])
            elif isinstance(stmt, (ForStmt, ForInStmt)):
                top_level_blocks.append((stmt.body, True))
            elif isinstance(stmt, WhileStmt):
                top_level_blocks.append((stmt.body, True))
            elif isinstance(stmt, SwitchStmt):
                top_level_blocks.extend(
                    (body, True) for _case, body in stmt.cases
                )
                top_level_blocks.append((stmt.default_body or [], True))

        # Pine control flow is also expression-valued (for example
        # ``result = if ...``).  Inspect those blocks without treating the
        # containing direct Program declaration itself as a nested binding.
        embedded_top_level_bindings: list[
            tuple[ASTNode, str, bool]
        ] = []
        for stmt in self._ast.body:
            if isinstance(stmt, VarDecl):
                embedded_top_level_bindings.extend(
                    embedded_bindings(stmt.value)
                )
            elif isinstance(stmt, TupleAssign):
                embedded_top_level_bindings.extend(
                    embedded_bindings(stmt.value)
                )
            elif isinstance(stmt, Assignment):
                embedded_top_level_bindings.extend(
                    embedded_bindings(stmt.target)
                )
                embedded_top_level_bindings.extend(
                    embedded_bindings(stmt.value)
                )
            elif isinstance(stmt, ExprStmt):
                embedded_top_level_bindings.extend(
                    embedded_bindings(stmt.expr)
                )

        exact_series = set(self._series_decl_bindings)
        exact_series_nodes = {node_id for node_id, _name in exact_series}
        aggregate_kinds = {"array", "map", "matrix", "udt"}
        # Constructor spellings lose lexical identity before codegen's
        # _resolve_ta_ctor_arg -> _resolve_known raw-name constant lookup.
        # Inspect every retained constructor slot, not just length slots.
        # Keyword binding and overload remapping already selected ctor_nodes.
        constant_argument_bindings: set[tuple[int, str]] = set()
        for site in self._ta_call_sites:
            for arg in site.ctor_nodes:
                for use, _depth in iter_ast_nodes(arg):
                    if isinstance(use, Identifier):
                        binding = self._value_bindings.declaration_bindings.get(
                            id(use)
                        )
                        if binding is not None:
                            constant_argument_bindings.add(binding)
        candidate_bindings = list(embedded_top_level_bindings)
        for block, primitive_mismatch_unsafe in top_level_blocks:
            candidate_bindings.extend(
                nested_bindings(block, primitive_mismatch_unsafe)
            )
        shadowing: set[tuple[int, str]] = set()
        for node, name, mismatch_unsafe in candidate_bindings:
            if name not in direct:
                continue
            if isinstance(node, ForStmt):
                nested_type, nested_spec = (
                    PineType.INT, TypeSpec.primitive("int")
                )
            elif isinstance(node, TupleAssign):
                nested_type, nested_spec = tuple_binding_type(node, name)
            else:
                nested_type, nested_spec = self._var_decl_types_by_node.get(
                    id(node), (PineType.FLOAT, None)
                )
            direct_node, direct_type, direct_spec = direct[name]
            tuple_types_can_share_name = (
                isinstance(node, TupleAssign) and node is not direct_node
                and not {nested_type, direct_type} & {PineType.STRING, PineType.BOOL}
            )
            is_exact_series = (
                (id(node), name) in exact_series
                or (
                    id(node) in self._series_decl_nodes
                    and id(node) not in exact_series_nodes
                )
            )
            has_aggregate = any(
                spec is not None and spec.kind in aggregate_kinds
                for spec in (direct_spec, nested_spec)
            )
            has_incompatible_primitive = (
                mismatch_unsafe and not tuple_types_can_share_name
                and nested_type != direct_type
                # Keep the established C++ widening route for an inferred
                # int under a direct float binding, and below the one for a
                # string under a declared or literal float.
                and not (
                    direct_type == PineType.FLOAT
                    and nested_type == PineType.INT
                )
            )
            if has_incompatible_primitive:
                outer = direct_node
                plain_primitive_shadow = (
                    isinstance(node, VarDecl)
                    and isinstance(outer, VarDecl)
                    and not (node.is_var or node.is_varip
                             or outer.is_var or outer.is_varip)
                    and name not in self._series_vars
                    and direct_type == PineType.FLOAT
                    and nested_type == PineType.STRING
                    and (
                        outer.type_hint == "float"
                        or (
                            outer.type_hint is None
                            and isinstance(outer.value, NumberLiteral)
                            and isinstance(outer.value.value, float)
                        )
                    )
                    and (
                        node.type_hint == "string"
                        or (
                            node.type_hint is None
                            and isinstance(node.value, StringLiteral)
                        )
                    )
                    and all(
                        spec == TypeSpec.primitive(type_name)
                        for spec, type_name in (
                            (direct_spec, "float"),
                            (nested_spec, "string"),
                            (self._operator_types_by_node.get(id(outer)), "float"),
                            (self._operator_types_by_node.get(id(node)), "string"),
                        )
                    )
                    and (id(node), name) not in constant_argument_bindings
                )
                if plain_primitive_shadow:
                    self._primitive_block_shadow_types[id(outer)] = direct_type
                    self._primitive_block_shadow_types[id(node)] = nested_type
                    has_incompatible_primitive = False
            if (not is_exact_series
                    and not has_aggregate
                    and not has_incompatible_primitive):
                continue
            shadowing.add((id(node), name))
        return shadowing

    def _record_global_binding_stmt(self, name: str, pine_type: PineType,
                                    is_var: bool, decl_node: ASTNode | None = None,
                                    declaration_type: TypeSpec | None = None) -> None:
        info = self._global_binding_infos.get(name)
        if info is None:
            info = MutableGlobalInfo(
                name=name,
                pine_type=pine_type,
                is_var=is_var,
                decl_node=decl_node,
                declaration_type=declaration_type,
            )
            self._global_binding_infos[name] = info
        else:
            info.pine_type = pine_type
            info.is_var = info.is_var or is_var
            if decl_node is not None and info.decl_node is None:
                info.decl_node = decl_node
                info.declaration_type = declaration_type

        top_stmt = self._current_top_level_stmt or decl_node
        if (decl_node is None and info.is_plain_scalar
                and self._direct_program_vars.get(name) is info.decl_node
                and isinstance(top_stmt, VarDecl)
                and isinstance(top_stmt.value, (IfStmt, SwitchStmt))):
            # Reading the selection twice must not execute its store twice.
            self._selection_store_results.add(top_stmt.name)
        # A line that one request alone runs is no write of the script's variable.
        if top_stmt is not None and (not info.source_stmts or info.source_stmts[-1] is not top_stmt
                                     and (step_of(top_stmt) is None
                                          or step_of(info.source_stmts[0]) is not None)):
            info.source_stmts.append(top_stmt)

    def _record_array_write(self, node: FuncCall, receiver: ASTNode | None, method: str) -> None:
        """Keep a call that changes an array of the script among the lines that
        write it, as an assignment of it is kept."""
        if (method not in ARRAY_CHANGING_METHODS or not isinstance(receiver, Identifier)
                or self._enclosing_func_names):
            return
        symbol = self._symbols.resolve(receiver.name)
        info = self._global_binding_infos.get(receiver.name)
        spec = info.declaration_type if info is not None else None
        if (symbol is None or symbol.scope != "global"
                or spec is None or spec.kind != "array"
                or spec.element is None or spec.element.kind != "primitive"):
            return
        node.annotations = {**(node.annotations or {}), ARRAY_WRITE_ANNOTATION: receiver}
        self._record_global_binding_stmt(receiver.name, info.pine_type, info.is_var)

    @staticmethod
    def _is_input_func_call(node: FuncCall) -> bool:
        """True for an ``input(...)`` or ``input.<member>(...)`` call."""
        callee = node.callee
        if isinstance(callee, Identifier) and callee.name == "input":
            return True
        return (
            isinstance(callee, MemberAccess)
            and isinstance(callee.object, Identifier)
            and callee.object.name == "input"
        )

    def _security_replay_inventory(
        self, expr_node: ASTNode | None, own_lines: ASTNode | None = None,
    ) -> tuple[tuple[str, ...], dict[str, VarDecl], dict[str, int]]:
        """A request's replayed names as its call knows them, the string
        histories its payload reads, and how many lines of each global stand
        above it (``SecurityCallInfo.lines_above``). A request with lines of
        its own (``own_lines``, the payload they were written for) replays
        nothing."""
        if expr_node is None:
            return (), {}, {}
        if self._budget is not None:
            self._budget.check(getattr(expr_node, "loc", None), Phase.ANALYZER)
        if not own_lines:
            ask_request_growth(self, expr_node)
        self._security_string_history_reads = reads = {}
        names = () if own_lines else self._collect_security_mutable_globals(expr_node)
        # The first registration of a payload keeps its counts.
        counts = self._security_call_knowledge.setdefault(id(own_lines or expr_node), {
            name: len(info.source_stmts)
            for name, info in self._global_binding_infos.items()
        })
        # A function can be called below lines that stand below the function.
        return tuple(sorted(names)), reads, {} if self._enclosing_func_names else counts

    def _string_history_declaration(self, node: ASTNode) -> VarDecl | None:
        if isinstance(node, Subscript) and isinstance(node.object, Identifier):
            obj = node.object
            info = self._global_binding_infos.get(obj.name)
            if (info is not None and info.pine_type == PineType.STRING
                    and isinstance(info.decl_node, VarDecl)
                    and info.decl_node is self._direct_program_vars.get(obj.name)
                    and self._identifier_binding_nodes.get(id(obj)) is info.decl_node):
                return info.decl_node
        return None

    def _security_global_initializer(self, name: str) -> ASTNode | None:
        """A same-named local history can keep a global out of the expression
        map. Its declaration still records the initializer for replay."""
        value = self._global_expr_map.get(name)
        if value is None:
            info = self._global_binding_infos.get(name)
            if info is not None and isinstance(info.decl_node, VarDecl):
                return info.decl_node.value
        return value

    def _collect_security_mutable_globals(
        self,
        node: ASTNode | None,
        resolving: set[str] | None = None,
        local_ident_ids: frozenset[int] = frozenset(),
    ) -> set[str]:
        if node is None:
            return set()
        if resolving is None:
            resolving = set()

        out: set[str] = set()

        string_decl = self._string_history_declaration(node)
        if string_decl is not None:
            # Not every store is known yet. The read joins the replay after
            # the visit (``_complete_security_replays``). A reassigned or
            # ``var`` string is also added below as a current value; the same
            # pass takes it back out if a store before the call is unindexed.
            self._security_string_history_reads[string_decl.name] = string_decl

        if isinstance(node, Identifier):
            if id(node) in local_ident_ids:
                return out
            scope = self._identifier_binding_scopes.get(id(node))
            if scope != "global" and not (
                scope is None and (node.annotations or {}).get(GLOBAL_ANNOTATION)
            ):
                # Parameters and locals do not read a same-spelled global.
                return out
            name = node.name
            info = self._global_binding_infos.get(name)
            if info is not None and (
                info.is_var or name in self._global_reassigned_names
                or (name in self._selection_store_results and info.is_plain_scalar)
            ):
                out.add(name)
                if name in resolving:
                    return out
                if self._budget is not None:
                    self._budget.check(node.loc, Phase.ANALYZER)
                resolving.add(name)
                for stmt in info.source_stmts:
                    if isinstance(stmt, (ForStmt, WhileStmt, SwitchStmt)):
                        # Sibling writes are not reads of this binding. Follow
                        # the inputs to its writer before deciding which other
                        # names the request held at the call.
                        plan = plan_security_rebind_stmt(
                            stmt, frozenset((name,)),
                            self._identifier_binding_scopes, self._series_decl_nodes,
                        )
                        if plan.can_replay:
                            for expr in plan.evaluated_exprs:
                                out |= self._collect_security_mutable_globals(
                                    expr, resolving, local_ident_ids=plan.local_ident_ids,
                                )
                            continue
                    out |= self._collect_security_mutable_globals(stmt, resolving)
                resolving.remove(name)
                return out
            value = self._security_global_initializer(name)
            if value is not None and name not in resolving:
                resolving.add(name)
                out |= self._collect_security_mutable_globals(value, resolving)
                resolving.remove(name)
                return out

        if isinstance(node, FuncCall) and isinstance(node.callee, Identifier):
            func_name = node.callee.name
            if func_name in self._func_defs:
                call_key = f"func:{func_name}"
                if call_key in resolving:
                    return out
                resolving.add(call_key)
                for arg in node.args:
                    out |= self._collect_security_mutable_globals(
                        arg, resolving, local_ident_ids=local_ident_ids
                    )
                for value in node.kwargs.values():
                    out |= self._collect_security_mutable_globals(
                        value, resolving, local_ident_ids=local_ident_ids
                    )
                # One walk of a body holds every global it reads, and the walk
                # returns their union: a helper reached again (``f(x) + f(x)``,
                # a diamond of such helpers) is not walked once per path.
                walked = f"walked:{func_name}"
                if walked not in resolving:
                    resolving.add(walked)
                    for stmt in self._func_defs[func_name].body:
                        out |= self._collect_security_mutable_globals(stmt, resolving)
                resolving.remove(call_key)
                return out

        if isinstance(node, FuncCall):
            bound_methods = self._bound_method_defs.get(id(node))
            if bound_methods:
                if isinstance(node.callee, MemberAccess):
                    out |= self._collect_security_mutable_globals(
                        node.callee.object, resolving, local_ident_ids=local_ident_ids
                    )
                for arg in node.args:
                    out |= self._collect_security_mutable_globals(
                        arg, resolving, local_ident_ids=local_ident_ids
                    )
                for value in node.kwargs.values():
                    out |= self._collect_security_mutable_globals(
                        value, resolving, local_ident_ids=local_ident_ids
                    )
                for method_key, method_def in bound_methods:
                    call_key = f"method:{method_key}"
                    if call_key in resolving:
                        continue
                    resolving.add(call_key)
                    walked = f"walked_method:{method_key}"
                    if walked not in resolving:
                        resolving.add(walked)
                        method_resolving = set(resolving)
                        method_reads: set[str] = set()
                        for stmt in method_def.body:
                            method_reads |= self._collect_security_mutable_globals(
                                stmt, method_resolving
                            )
                        if not any(
                            getattr(self._global_binding_infos.get(name), "is_var", False)
                            for name in method_reads
                        ):
                            out |= method_reads
                            resolving |= method_resolving
                    resolving.remove(call_key)
                return out

        if isinstance(node, FuncCall) and self._is_input_func_call(node):
            # An ``input.*()`` / ``input()`` initializer is a compile-time
            # constant. Only its defval (first positional or ``defval=``) can
            # carry a genuine data dependency; the cosmetic kwargs
            # (group/tooltip/title/inline/display/confirm/minval/maxval/step)
            # are presentation-only. Walking them would falsely pull a
            # ``var string GROUP = "..."`` label into the security's
            # mutable-globals set and trip the "TA ctor depends on rebound
            # mutable globals" reject (parallax / higherTimeframeLength).
            defval = node.args[0] if node.args else node.kwargs.get("defval")
            if defval is not None:
                out |= self._collect_security_mutable_globals(
                    defval, resolving, local_ident_ids=local_ident_ids
                )
            return out

        # Dependencies live in syntax, not the binding/type metadata retained
        # on it. In particular tuple element types contain enum objects whose
        # dictionaries lead back to their enum class. Keep those annotations
        # for value/type consumers without following them as authored reads.
        # What a request in here asks for is read by that request alone.
        payload = _request_payload(node) if _request_name(node) else None
        for child in syntax_children(node):
            if child is not payload:
                out |= self._collect_security_mutable_globals(
                    child, resolving, local_ident_ids=local_ident_ids
                )

        return out

    def _refuse_requested_selection_stores(
        self, tuples, called, plan_for,
    ) -> dict[int, frozenset[str]]:
        """Check used selection holders and return the stores of unread if values."""
        uses = self._value_bindings.declaration_bindings

        def binding_of(node):
            return self._identifier_decl_bindings.get(id(node)) or uses.get(id(node))

        def read_children(node):
            if (isinstance(node, Assignment) and node.op == ":="
                    and isinstance(node.target, Identifier)):
                return (node.value,)
            if isinstance(node, FuncCall) and isinstance(node.callee, Identifier):
                return (*node.args, *node.kwargs.values())
            return syntax_children(node)

        program_bindings = {
            (id(decl), name)
            for name, decl in self._direct_program_vars.items()
            if self._global_binding_infos.get(name) is not None
        }
        strings = {
            (id(decl), name)
            for name, decl in self._direct_program_vars.items()
            if (info := self._global_binding_infos.get(name)) is not None
            and info.pine_type == PineType.STRING
        }
        holders = []
        for stmt in self._ast.body:
            if isinstance(stmt, VarDecl):
                holder_binding = (id(stmt), stmt.name)
            elif (isinstance(stmt, Assignment) and stmt.op == ":="
                  and isinstance(stmt.target, Identifier)):
                holder_binding = ValueBindings.write_declaration(stmt.target)
            else:
                continue
            if holder_binding is None:
                continue
            value = stmt.value
            if isinstance(value, IfStmt):
                arms = (value.body, value.else_body)
            elif isinstance(value, SwitchStmt):
                arms = (*[body for _, body in value.cases], value.default_body)
            else:
                continue

            is_declaration = isinstance(stmt, VarDecl)
            stored = set()
            for arm_index, arm in enumerate(arms):
                for store in arm or ():
                    if self._budget is not None:
                        self._budget.check(store.loc, Phase.ANALYZER)
                    if (isinstance(store, Assignment) and as_written(store).op == ":="
                            and isinstance(store.target, Identifier)):
                        binding = ValueBindings.write_declaration(store.target)
                        if (binding in program_bindings
                                and (is_declaration or arm_index == 0 or binding in strings)):
                            stored.add(binding)
            if stored:
                holders.append((stmt, holder_binding, stored))
        if not holders:
            return {}

        # A plain assignment target is not a read. The right-hand side of a
        # reassignment can read the prior value, before the new one is stored.
        holder_bindings = {binding for _, binding, _ in holders}
        readers: dict[tuple[int, str], set[int]] = {}
        for stmt in self._ast.body:
            pending = [stmt]
            while pending:
                node = pending.pop()
                if not isinstance(node, ASTNode):
                    continue
                if self._budget is not None:
                    self._budget.check(node.loc, Phase.ANALYZER)
                if isinstance(node, Identifier):
                    binding = binding_of(node)
                    if binding in holder_bindings:
                        readers.setdefault(binding, set()).add(id(stmt))
                pending.extend(read_children(node))
        discarded = {}
        for stmt, binding, stored in holders:
            if (binding not in readers and isinstance(stmt.value, IfStmt)
                    and not (isinstance(stmt, VarDecl) and (stmt.is_var or stmt.is_varip))):
                string_names = frozenset(
                    name for _, name in stored
                    if self._global_binding_infos[name].pine_type == PineType.STRING
                )
                if string_names:
                    discarded[id(stmt)] = string_names
        holders = [
            (stmt, binding, stored) for stmt, binding, stored in holders
            if readers.get(binding, set()) - {id(stmt)}
        ]
        if not holders:
            return discarded

        declarations = {
            (id(decl), name): decl for name, decl in self._direct_program_vars.items()
        }
        for name, decl in tuples.items():
            declarations[id(decl), name] = decl

        def requested_reads(call, before, *, exclude_holder=None):
            # Start with the payload. Reuse the plans for preceding stores to
            # read conditions and block-local initializers along with the RHS.
            reads: set[tuple[int, str]] = set()
            seen: set[int] = set()
            entered: set[int] = set()
            expanded: set[int] = set()
            pending = [call.expression]
            while pending:
                node = pending.pop()
                if not isinstance(node, ASTNode) or id(node) in seen:
                    continue
                seen.add(id(node))
                if self._budget is not None:
                    self._budget.check(node.loc, Phase.ANALYZER)
                if isinstance(node, Identifier):
                    binding = binding_of(node)
                    if binding not in declarations or binding in reads:
                        continue
                    reads.add(binding)
                    _, name = binding
                    decl = declarations[binding]
                    if (decl is not exclude_holder
                            and (isinstance(decl, VarDecl)
                                 or name not in self._global_reassigned_names)):
                        expanded.add(id(decl))
                        pending.append(decl.value)
                    info = self._global_binding_infos.get(name)
                    if info is not None and (
                            info.is_var or name in self._global_reassigned_names):
                        target = frozenset((name,))
                        for stmt in info.source_stmts[:before.get(name, 0)]:
                            if self._budget is not None:
                                self._budget.check(stmt.loc, Phase.ANALYZER)
                            if stmt is not decl and stmt is not exclude_holder:
                                plan = plan_for(stmt, target)
                                if plan.can_replay:
                                    expanded.add(id(stmt))
                                    pending.extend(plan.evaluated_exprs)
                    continue
                if isinstance(node, FuncCall):
                    if self._is_input_func_call(node):
                        pending.append(node.args[0] if node.args else node.kwargs.get("defval"))
                        continue
                    for definition in called(node):
                        if id(definition) not in entered:
                            entered.add(id(definition))
                            pending.extend(definition.body)
                payload = _request_payload(node) if _request_name(node) else None
                pending.extend(child for child in read_children(node) if child is not payload)
            return reads, expanded

        def both_arms_store(holder, bindings):
            value = holder.value
            return isinstance(value, IfStmt) and all(
                bindings <= {ValueBindings.write_declaration(line.target) for line in arm or ()
                             if isinstance(line, Assignment) and as_written(line).op == ":="
                             and isinstance(line.target, Identifier)}
                for arm in (value.body, value.else_body)
            )

        # The first holder that TradingView refuses, and ``both``, the first one whose value the
        # request reads as well, in a form for which TradingView's answer isn't recorded.
        first = both = len(holders)
        for call in self._security_calls:
            before = self._security_call_knowledge.get(id(call.own_lines or call.expression))
            if (call.dead or call.containing_func or call.is_lower_tf_array
                    or call.foreign and not call.chart_only
                    or before is None or call.loc is None):
                continue
            reads, expanded = requested_reads(call, before)
            for index, (holder, binding, stored) in enumerate(holders[:first]):
                if self._budget is not None:
                    self._budget.check(holder.loc, Phase.ANALYZER)
                if stored.isdisjoint(reads):
                    continue
                if (holder.loc.line, holder.loc.col) < (call.loc.line, call.loc.col):
                    if id(holder) in expanded:
                        later_reads, _ = requested_reads(call, before, exclude_holder=holder)
                        if stored.isdisjoint(later_reads):
                            continue
                    if binding in reads:
                        # TradingView runs an ``if`` that declares its variable with a type and
                        # stores in both arms what the request reads.
                        if not (isinstance(holder, VarDecl) and holder.type_hint
                                and both_arms_store(holder, stored & reads)):
                            both = min(both, index)
                        continue
                    first = index
                    break
            if first == 0:
                break

        if min(first, both) < len(holders):
            from ..diagnostic_codes import render_diagnostic

            refused_there = first < len(holders)
            holder, *_ = holders[first if refused_there else both]
            kind = "if" if isinstance(holder.value, IfStmt) else "switch"
            declaration = isinstance(holder, VarDecl)
            if refused_there:
                message, hint = render_diagnostic("PF-E5102", {
                    "kind": kind, "tv_code": "CE10098" if declaration else "CE10173",
                })
            else:
                message, hint = render_diagnostic("PF-E3129", {"kind": kind})
            raise CompileError([Diagnostic(
                level=Level.ERROR, phase=Phase.ANALYZER,
                location=holder.loc if declaration else holder.target.loc,
                message=message, hint=hint,
            )])
        return discarded

    def _complete_security_replays(self) -> None:
        """Complete each request's replay inventory after the script is visited.

        A request works out the lines above it (``call.lines_above``), whatever
        stands around them. One shared pass (running after
        ``_retain_security_value_copies``) finds what they need, through one
        dependency closure and the shared replayability predicate
        (``can_replay_statement``):

        1. Direct string-history reads (``call.string_history_reads``): a
           directly read string (and the names feeding it before the call)
           joins the replay when every statement writing them replays
           completely; a string registered as mutable state at the call
           leaves the replay when it, or a name feeding it before the call,
           has an unindexed store (unless every unindexed store sits inside
           a value the request still replays). An unread if value can supply
           its arm stores as a statement, including for a current string read.
        2. Later stores to names that a request in a function holds, which
           counts every line: starting from each held name's statements
           recorded after the function was visited
           (``_security_call_knowledge``), follow every mutable global and
           string history read (through user functions, typed user methods
           and tuple declarations), then every statement of each joining
           name. A name joins only when every statement writing it replays
           completely (or is an unread tuple declaration whose history this
           request never reads); otherwise the request keeps its prior
           boundary and each affected request emits a compile-time warning
           (PF-W2010 or PF-W2012) for any blocking control construct.
        3. Arrays, whether the request holds them or, without ``var``, only
           reads them: a call that changes one is a line that writes it. An
           array joins only when every line above the request that writes it
           replays completely, with the arrays that share a loop with it.
           Otherwise the request reads the chart's array, as before. So does
           a request in a function, if a line below the function fills an
           array without ``var``. A loop that writes a held name brings the
           arrays it changes, and 1 is asked again once they have joined.

        Every boundary change records ``string_replay_origin`` so a codegen
        refusal can retry that request with its call-time boundary. An array
        that joins records ``~sec_id``, and a refusal undoes it first.
        """
        if not self._security_calls:
            return
        from ..codegen.security import (
            _SECURITY_SELECTION_REPLAYS,
            _STRING_HISTORY_FUNCTION_ANNOTATION,
            _security_calls_have_state,
            can_replay_statement,
        )
        from ..codegen.ta import TaSiteHelper
        if self._ast.annotations is not None:
            self._ast.annotations.pop(_SECURITY_SELECTION_REPLAYS, None)

        writes = self._value_bindings.writes_by_declaration(self._ast)
        uses = self._value_bindings.declaration_bindings
        tuples = {
            name: stmt for stmt in self._ast.body if isinstance(stmt, TupleAssign)
            for name in stmt.names if name != "_"
        }
        methods: dict[int, list[MethodDef]] = {}
        for call_id, key in self._method_call_bindings:
            signature = self._method_signatures.get(key)
            if signature is not None and signature.declaration is not None:
                methods.setdefault(call_id, []).append(signature.declaration)

        def called(node: FuncCall):
            if isinstance(node.callee, Identifier):
                function = self._func_defs.get(node.callee.name)
                return () if function is None else (function,)
            return methods.get(id(node), ())

        def is_global_id(node: ASTNode) -> bool:
            if not isinstance(node, Identifier):
                return False
            scope = self._identifier_binding_scopes.get(id(node))
            if scope == "global":
                return True
            return scope is None and bool((node.annotations or {}).get(GLOBAL_ANNOTATION))

        ta_site_ids = {id(site.node) for site in self._ta_call_sites}
        counting_ids = {id(site.node) for site in self._ta_call_sites
                        if site.class_name in TaSiteHelper._TA_COUNTS_EVERY_CALL_CLASSES}
        function_keys = tuple(info.name for info in self._func_infos)

        def check_state_node(node: ASTNode) -> None:
            if self._budget is not None:
                self._budget.check(getattr(node, "loc", None), Phase.ANALYZER)

        def is_request_callee(callee: ASTNode) -> bool:
            return (isinstance(callee, MemberAccess)
                    and isinstance(callee.object, Identifier)
                    and callee.object.name == "request")

        def state_global_value(node: Identifier) -> ASTNode | None:
            if not is_global_id(node) or node.name in self._global_reassigned_names:
                return None
            info = self._global_binding_infos.get(node.name)
            if info is not None and info.is_var:
                return None
            return self._global_expr_map.get(node.name)

        def names_read(node: ASTNode):
            # With those of the globals and the functions that it leads to.
            pending: list[ASTNode | None] = [node]
            seen: set[int] = set()
            while pending:
                part = pending.pop()
                if not isinstance(part, ASTNode) or id(part) in seen:
                    continue
                seen.add(id(part))
                check_state_node(part)
                if isinstance(part, Identifier):
                    yield part
                    pending.append(state_global_value(part))
                elif isinstance(part, FuncCall):
                    for definition in called(part):
                        pending.extend(definition.body)
                pending.extend(syntax_children(part))

        def value_contains_stateful_user_call(expr: ASTNode | None, *, looped: bool = False) -> bool:
            # A pass of a loop (``looped``) also works out, in place, the
            # value of each global it reads, and any typed method counts, like
            # the past of a called function's local: a bar has one slot for it.
            work = [expr]
            visited: set[int] = set()
            calls: list[FuncCall] = []
            indicators: list[ASTNode] = []
            while work:
                node = work.pop()
                if not isinstance(node, ASTNode) or id(node) in visited:
                    continue
                visited.add(id(node))
                check_state_node(node)
                if looped and id(node) in ta_site_ids:
                    indicators.append(node)
                if isinstance(node, FuncCall):
                    if self._is_input_func_call(node):
                        defval = node.args[0] if node.args else node.kwargs.get("defval")
                        if defval is not None:
                            work.append(defval)
                        continue
                    if looped and id(node) in methods:
                        return True
                    # Typed methods keep their normal replay dependency check.
                    if (isinstance(node.callee, Identifier)
                            and node.callee.name in self._func_defs):
                        calls.append(node)
                        continue
                elif looped and isinstance(node, Identifier):
                    work.append(state_global_value(node))
                payload = _request_payload(node) if _request_name(node) else None
                work.extend(child for child in syntax_children(node) if child is not payload)

            def have_state(found: list[FuncCall], indicator_ids: set[int]) -> bool:
                return _security_calls_have_state(
                    found,
                    is_ta_site=lambda node: id(node) in indicator_ids,
                    is_request=is_request_callee,
                    get_function=self._func_defs.get,
                    function_keys=function_keys,
                    get_global_value=state_global_value,
                    check_node=check_state_node,
                    past_locals=self._series_decl_nodes if looped else frozenset(),
                )

            if not looped:
                return have_state(calls, ta_site_ids)

            # A request has one sample of an indicator for all passes. That is
            # too few if every call counts for the indicator, or if what it
            # reads can change from pass to pass.
            inside = {id(node) for node, _depth in iter_ast_nodes(expr)}

            def changes(read: Identifier) -> bool:
                binding = uses.get(id(read))
                if binding is not None and (
                        binding[0] in inside or not inside.isdisjoint(writes.get(binding, ()))):
                    return True
                info = self._global_binding_infos.get(read.name) if is_global_id(read) else None
                return info is not None and (info.is_var or len(info.source_stmts) > 1)

            return have_state(calls, counting_ids) or any(
                changes(read)
                for node in (*indicators, *(c for c in calls if have_state([c], ta_site_ids)))
                for read in names_read(node)
            )

        # Their passes step what a bar has one slot for.
        self._stateful_loops = frozenset(
            id(loop) for stmt in self._ast.body if not isinstance(stmt, (FuncDef, MethodDef))
            for loop, _depth in iter_ast_nodes(stmt)
            if isinstance(loop, (ForStmt, WhileStmt))
            and value_contains_stateful_user_call(loop, looped=True)
        )

        plans: dict[tuple[int, frozenset[str]], object] = {}
        discarded: dict[int, frozenset[str]] = {}

        def replay_root(stmt: ASTNode, targets: frozenset[str]) -> ASTNode:
            # An unread result needs no replay slot. Slice the if for its
            # relevant stores just as if it had been written as a statement.
            if not targets.isdisjoint(discarded.get(id(stmt), ())):
                return stmt.value
            return stmt

        def plan_for(stmt: ASTNode, targets: frozenset[str]):
            root = replay_root(stmt, targets)
            key = (id(root), targets)
            plan = plans.get(key)
            if plan is None:
                plan = plan_security_rebind_stmt(
                    root,
                    targets,
                    self._identifier_binding_scopes,
                    self._series_decl_nodes,
                    self._stateful_loops,
                )
                plans[key] = plan
            return plan

        discarded = self._refuse_requested_selection_stores(tuples, called, plan_for)
        selection_sources: dict[str, set[int]] = {}
        for stmt_id, names in discarded.items():
            for name in names:
                selection_sources.setdefault(name, set()).add(stmt_id)

        indexed_writes: set[int] = set()
        blockers: dict[str, list[ASTNode]] = {}

        def blocking_value_control(stmt: ASTNode, name: str) -> ASTNode | None:
            # First nested switch, if, or loop used as a value inside ``stmt``
            # whose subtree writes ``name`` (where statement replay skips it
            # without a top-level control blocker).
            decl = self._direct_program_vars.get(name) or tuples.get(name)
            sites = writes.get((id(decl), name), set()) if decl is not None else set()
            if not sites:
                return None

            def has_write(root: ASTNode) -> bool:
                return any(id(inner) in sites for inner, _d in iter_ast_nodes(root))

            if isinstance(stmt, IfStmt):
                for child in (*stmt.body, *(stmt.else_body or ())):
                    found = blocking_value_control(child, name)
                    if found is not None:
                        return found
                if stmt.condition is not None:
                    for node, _d in iter_ast_nodes(stmt.condition):
                        if isinstance(node, (SwitchStmt, IfStmt, ForStmt, ForInStmt, WhileStmt)):
                            if has_write(node):
                                return node
                return None
            for node, _d in iter_ast_nodes(stmt):
                if node is stmt:
                    continue
                if isinstance(node, (SwitchStmt, IfStmt, ForStmt, ForInStmt, WhileStmt)):
                    if has_write(node):
                        return node
            return None

        loops: dict[int, list[tuple[set[str], set[str]]]] = {}

        def with_loop_arrays(stmt: ASTNode, name: str) -> frozenset[str]:
            # A loop that writes ``name`` repeats every array it changes too,
            # or none: one of them can decide how often it goes round.
            found = loops.get(id(stmt))
            if found is None:
                # Of each loop, the arrays it changes, and all the names it writes.
                found = loops[id(stmt)] = []
                for loop, _depth in iter_ast_nodes(stmt):
                    if not isinstance(loop, (ForStmt, WhileStmt)):
                        continue
                    nodes = [node for node, _depth in iter_ast_nodes(loop)]
                    arrays = {
                        node.annotations[ARRAY_WRITE_ANNOTATION].name for node in nodes
                        if ARRAY_WRITE_ANNOTATION in (node.annotations or {})
                    }
                    found.append((arrays, arrays | {
                        node.target.name for node in nodes
                        if isinstance(node, Assignment) and isinstance(node.target, Identifier)
                    }))
            return frozenset((name,)).union(
                *(arrays for arrays, written in found if name in written))

        for name, info in self._global_binding_infos.items():
            seen_blockers: set[int] = set()
            for stmt in info.source_stmts:
                if self._budget is not None:
                    self._budget.check(getattr(stmt, "loc", None), Phase.ANALYZER)
                plan = plan_for(stmt, with_loop_arrays(stmt, name))
                if plan.can_replay:
                    indexed_writes.update(plan.active_stmt_ids)
                else:
                    blocker = plan.blocker
                    if blocker is None:
                        blocker = blocking_value_control(stmt, name)
                    if blocker is not None and id(blocker) not in seen_blockers:
                        seen_blockers.add(id(blocker))
                        blockers.setdefault(name, []).append(blocker)

        # A name's other writes, each with the place of its line among the lines
        # that write the name.
        unindexed: dict[str, list[tuple[int, int]]] = {}
        sites = {
            site: name for name, decl in (*self._direct_program_vars.items(), *tuples.items())
            for site in writes.get((id(decl), name), ()) if site not in indexed_writes
        }
        places = {
            (name, id(stmt)): place for name in set(sites.values())
            if name in self._global_binding_infos
            for place, stmt in enumerate(self._global_binding_infos[name].source_stmts)
        }
        for stmt in self._ast.body if sites else ():
            if self._budget is not None:
                self._budget.check(stmt.loc, Phase.ANALYZER)
            for node, _depth in iter_ast_nodes(stmt):
                name = sites.get(id(node))
                if name is not None:
                    unindexed.setdefault(name, []).append(
                        (places.get((name, id(stmt)), 0), id(node)))

        def lines(call, name: str) -> list[ASTNode]:
            # The lines that write the name and that the request works out.
            info = self._global_binding_infos.get(name)
            return [] if info is None else info.source_stmts[:call.lines_above.get(name)]

        def unindexed_writes(call, name: str) -> set[int]:
            return {write for place, write in unindexed.get(name, ())
                    if place < call.lines_above.get(name, place + 1)}

        param_history_cache: dict[int, set[str]] = {}

        def param_history_reads(fn: ASTNode) -> set[str]:
            cached = param_history_cache.get(id(fn))
            if cached is not None:
                return cached
            found: set[str] = set()
            if fn.params:
                params = set(fn.params)
                for stmt in fn.body:
                    for node, _depth in iter_ast_nodes(stmt):
                        if (isinstance(node, Subscript)
                                and isinstance(node.object, Identifier)
                                and node.object.name in params
                                and not is_global_id(node.object)
                                and literal_offset(node) != 0):
                            found.add(node.object.name)
            param_history_cache[id(fn)] = found
            return found

        def request_history_reads(
            call, replayed: set[str], candidates: set[str], *, past: bool = True,
        ) -> set[str]:
            # Subset of ``candidates`` read with a non-zero (or dynamic)
            # history offset inside ``call``'s payload or the statements
            # replayed for ``replayed``: a skipped tuple declaration never
            # advances a series copy past slot 0, so chart-only history reads
            # stay harmless while replayed history reads must not join.
            # Without ``past``, every read of a candidate counts.
            if not candidates:
                return set()
            found: set[str] = set()
            visited_nodes: set[int] = set()
            visited_globals: set[str] = set()
            visited_funcs: set[int] = set()
            pending: list[ASTNode] = []
            if call.expression is not None:
                pending.append(call.expression)
            for target in sorted(replayed):
                for stmt in lines(call, target):
                    plan = plan_for(stmt, with_loop_arrays(stmt, target))
                    if plan.can_replay:
                        pending.extend(plan.evaluated_exprs)

            def collect_arg_candidates(expr: ASTNode) -> None:
                arg_pending: list[ASTNode] = [expr]
                arg_seen: set[int] = set()
                arg_globals: set[str] = set()
                while arg_pending:
                    cur = arg_pending.pop()
                    if not isinstance(cur, ASTNode) or id(cur) in arg_seen:
                        continue
                    arg_seen.add(id(cur))
                    if self._budget is not None:
                        self._budget.check(getattr(cur, "loc", None), Phase.ANALYZER)
                    if is_global_id(cur):
                        if cur.name in candidates:
                            found.add(cur.name)
                        elif cur.name not in arg_globals and cur.name in self._global_expr_map:
                            arg_globals.add(cur.name)
                            arg_pending.append(self._global_expr_map[cur.name])
                    arg_pending.extend(syntax_children(cur))

            while pending:
                node = pending.pop()
                if not isinstance(node, ASTNode) or id(node) in visited_nodes:
                    continue
                visited_nodes.add(id(node))
                if self._budget is not None:
                    self._budget.check(getattr(node, "loc", None), Phase.ANALYZER)
                if (isinstance(node, Subscript)
                        and is_global_id(node.object)
                        and node.object.name in candidates
                        and literal_offset(node) != 0):
                    found.add(node.object.name)
                    if len(found) == len(candidates):
                        return found
                if is_global_id(node) and node.name not in visited_globals:
                    if not past and node.name in candidates:
                        found.add(node.name)
                    if node.name in self._global_expr_map:
                        visited_globals.add(node.name)
                        pending.append(self._global_expr_map[node.name])
                if isinstance(node, FuncCall):
                    if self._is_input_func_call(node):
                        defval = node.args[0] if node.args else node.kwargs.get("defval")
                        if defval is not None:
                            pending.append(defval)
                        continue
                    for fn in called(node):
                        hist_params = param_history_reads(fn)
                        if hist_params:
                            if isinstance(fn, MethodDef) and isinstance(node.callee, MemberAccess):
                                if fn.params and fn.params[0] in hist_params:
                                    collect_arg_candidates(node.callee.object)
                                for idx, arg in enumerate(node.args):
                                    if idx + 1 < len(fn.params) and fn.params[idx + 1] in hist_params:
                                        collect_arg_candidates(arg)
                            else:
                                for idx, arg in enumerate(node.args):
                                    if idx < len(fn.params) and fn.params[idx] in hist_params:
                                        collect_arg_candidates(arg)
                            for kw_name, kw_val in node.kwargs.items():
                                if kw_name in hist_params:
                                    collect_arg_candidates(kw_val)
                        if id(fn) not in visited_funcs:
                            visited_funcs.add(id(fn))
                            pending.extend(fn.body)
                payload = _request_payload(node) if _request_name(node) else None
                pending.extend(child for child in syntax_children(node) if child is not payload)
            return found

        def unread_tuple(name: str) -> bool:
            # A tuple declaration is not replayed. Paired with the per-request
            # history check, its name still counts as completely replayed when
            # the first statement after its declaration to read or store it is
            # an unconditional ``:=`` whose value does not read it.
            info = self._global_binding_infos.get(name)
            if info is None:
                return False
            declaration = tuples[name]
            binding = (id(declaration), name)
            sites = writes.get(binding, set())
            if not sites:
                return False

            def touches(node) -> bool:
                return any(
                    isinstance(item, Identifier) and uses.get(id(item)) == binding
                    for item, _ in iter_ast_nodes(node)
                )

            declared = False
            for stmt in self._ast.body:
                if self._budget is not None:
                    self._budget.check(stmt.loc, Phase.ANALYZER)
                if declared and id(stmt) in sites:
                    return stmt.op == ":=" and not touches(stmt.value)
                if declared and touches(stmt):
                    return False
                declared = declared or stmt is declaration
            return False

        unread_tuples = {
            name for name in self._global_reassigned_names.intersection(tuples)
            if unread_tuple(name)
        }
        read_tuples = self._global_reassigned_names.intersection(tuples) - unread_tuples

        def incomplete(call, names) -> set[str]:
            return {name for name in names
                    if name in read_tuples or unindexed_writes(call, name)}

        below: dict[int, dict[int, set[str]]] = {}

        def written_below(call, stmt: ASTNode) -> set[str]:
            # What the statement that holds the request writes only below it.
            if call.sec_id not in below:
                below[call.sec_id] = names_written_below(
                    call.lines_above, self._global_binding_infos, call.lines_above)
            return below[call.sec_id].get(id(stmt), set())

        def stmt_replayable(
            call, stmt: ASTNode, replay: set[str], *, allow_skipped: bool = False,
        ) -> bool:
            targets = frozenset(replay) - written_below(call, stmt)
            if isinstance(stmt, TupleAssign):
                targets = targets.difference(unread_tuples.intersection(stmt.names))
                if not targets:
                    return True
            return can_replay_statement(
                stmt,
                replay,
                self._global_binding_infos,
                self._identifier_binding_scopes,
                self._series_decl_nodes,
                plan=plan_for(stmt, targets),
                allow_skipped=allow_skipped,
            )

        def replayable(call, names, replay: set[str], *, allow_skipped: bool = False) -> bool:
            sources = {id(stmt): stmt for name in names for stmt in lines(call, name)}
            return all(
                stmt_replayable(call, stmt, replay, allow_skipped=allow_skipped)
                for stmt in sources.values()
            )

        def replays_completely(
            call, names, replay: set[str], history_read: set[str] = frozenset(),
        ) -> bool:
            if incomplete(call, names):
                return False
            for name in names:
                if name in unread_tuples and name in history_read:
                    return False
            return replayable(call, names, replay)

        def retain_selection_replays(call, proven: set[str]) -> None:
            roots = frozenset(
                stmt_id for name in proven for stmt_id in selection_sources.get(name, ())
            )
            if roots:
                if self._ast.annotations is None:
                    self._ast.annotations = {}
                requests = self._ast.annotations.setdefault(_SECURITY_SELECTION_REPLAYS, {})
                requests[call.sec_id] = requests.get(call.sec_id, frozenset()) | roots
                call.string_replay_origin = call.sec_id

        def blockers_for(name: str, replay: set[str]) -> list[ASTNode]:
            found: list[ASTNode] = []
            seen_ids: set[int] = set()
            for blocker in blockers.get(name, ()):
                if id(blocker) not in seen_ids:
                    seen_ids.add(id(blocker))
                    found.append(blocker)
            info = self._global_binding_infos.get(name)
            if info is None:
                return found
            targets = frozenset(replay)
            for stmt in info.source_stmts:
                plan = plan_for(stmt, targets)
                if not plan.can_replay:
                    blocker = plan.blocker
                    if blocker is None:
                        blocker = blocking_value_control(stmt, name)
                    if blocker is not None and id(blocker) not in seen_ids:
                        seen_ids.add(id(blocker))
                        found.append(blocker)
            return found

        def replays_in_values(call, names, replay: set[str]) -> bool:
            # Every store of each name is indexed or sits inside a value or
            # guard the evaluator replays for one of ``replay``'s statements.
            emitted = {
                id(node) for name in replay for stmt in lines(call, name)
                if (plan := plan_for(stmt, frozenset((name,)))).can_replay
                for expr in plan.evaluated_exprs
                if expr is not None for node, _ in iter_ast_nodes(expr)
            }
            return all(
                name in self._direct_program_vars
                and unindexed_writes(call, name) <= emitted
                for name in names
            )

        def closure(
            call,
            seeds: list[tuple[str, int, int | None]],
            *,
            stop_at: frozenset[str] = frozenset(),
            include_seeds: bool = True,
            filled_arrays: frozenset[str] | None = None,
        ) -> tuple[set[str], dict[str, VarDecl], set[str]]:
            names: set[str] = set()
            histories: dict[str, VarDecl] = {}
            missing: set[str] = set()
            unfollowed: list[Identifier] = []
            followed_stmts: set[int] = set()
            local_ident_ids: set[int] = set()
            pending: list[ASTNode] = []
            seen_nodes: set[int] = set()

            def enqueue_stmts(name: str, first: int, limit: int | None) -> None:
                info = self._global_binding_infos.get(name)
                if info is None:
                    return
                for stmt in info.source_stmts[first:limit]:
                    if self._budget is not None:
                        self._budget.check(getattr(stmt, "loc", None), Phase.ANALYZER)
                    target = frozenset((name,))
                    if filled_arrays is not None:
                        target |= with_loop_arrays(stmt, name) - written_below(call, stmt)
                    plan = plan_for(stmt, target)
                    if plan.can_replay:
                        followed_stmts.update(plan.active_stmt_ids)
                        local_ident_ids.update(plan.local_ident_ids)
                        pending.extend(plan.evaluated_exprs)

            def join(name: str) -> None:
                if name in stop_at or name in names:
                    return
                names.add(name)
                enqueue_stmts(name, 0, call.lines_above.get(name))

            for name, first, limit in seeds:
                if include_seeds:
                    names.add(name)
                enqueue_stmts(name, first, limit)

            while pending:
                node = pending.pop()
                if node is None or id(node) in seen_nodes:
                    continue
                seen_nodes.add(id(node))
                if self._budget is not None:
                    self._budget.check(getattr(node, "loc", None), Phase.ANALYZER)
                decl = self._string_history_declaration(node)
                if decl is not None:
                    histories[decl.name] = decl
                    pending.append(node.index)
                    join(decl.name)
                    continue
                if isinstance(node, Identifier):
                    if id(node) in local_ident_ids:
                        continue
                    binding_node = self._identifier_binding_nodes.get(id(node))
                    if binding_node is None:
                        declaration = tuples.get(node.name)
                        if (declaration is not None
                                and self._identifier_decl_bindings.get(id(node))
                                == (id(declaration), node.name)):
                            if node.name not in self._global_reassigned_names:
                                pending.append(declaration.value)
                            else:
                                join(node.name)
                        else:
                            unfollowed.append(node)
                        continue
                    if binding_node is not self._direct_program_vars.get(node.name):
                        unfollowed.append(node)
                        continue
                    if (binding_node.is_var or binding_node.is_varip
                            or binding_node.name in self._global_reassigned_names
                            or binding_node.name in (filled_arrays or ())):
                        join(binding_node.name)
                    else:
                        pending.append(binding_node.value)
                    continue
                if isinstance(node, FuncCall):
                    if self._is_input_func_call(node):
                        value = node.args[0] if node.args else node.kwargs.get("defval")
                        pending.append(value)
                        continue
                    for definition in called(node):
                        pending.extend(definition.body)
                # A nested request owns its own expression, not this replay.
                payload = _request_payload(node) if _request_name(node) else None
                pending.extend(child for child in syntax_children(node) if child is not payload)

            for node in unfollowed:
                binding = self._identifier_decl_bindings.get(id(node))
                if binding is None:
                    continue
                declaration, name = binding
                if declaration not in seen_nodes and declaration not in followed_stmts:
                    names.add(name)
                    missing.add(name)
            return names, histories, missing

        warned_tuple_history: set[tuple[int, str, int]] = set()

        def warn_tuple_history(call, names_checked, history_read: set[str]) -> None:
            for name in sorted(names_checked):
                if name in unread_tuples and name in history_read:
                    decl = tuples[name]
                    key = (call.sec_id, name, id(decl))
                    if key in warned_tuple_history:
                        continue
                    warned_tuple_history.add(key)
                    self._warn(
                        f"request.security does not replay '{name}' because its tuple "
                        "declaration cannot be replayed with history; the request reads "
                        "the chart history instead, so the requested value may differ "
                        "from TradingView's.",
                        decl.loc,
                    )

        # 1. Direct reads in each request's own expression.
        def join_direct_reads(call) -> None:
            if call.dead or call.sec_id in self._excluded_string_replays:
                return
            current = set(call.mutable_globals)
            current_values = sorted(current.intersection(selection_sources))
            if not (call.string_history_reads or current_values):
                return
            if self._budget is not None:
                self._budget.check(call.loc, Phase.ANALYZER)
            seen = self._security_call_knowledge.get(id(call.expression), {})
            reads: dict[str, VarDecl] = {}
            for name, decl in call.string_history_reads.items():
                if (not decl.is_var and not decl.is_varip
                        and name not in self._global_reassigned_names
                        and ((isinstance(decl.value, FuncCall)
                              and isinstance(decl.value.callee, Identifier)
                              and decl.value.callee.name in self._func_defs)
                             or value_contains_stateful_user_call(decl.value))):
                    # The line that gives such a text can't be repeated for an
                    # earlier bar: the request keeps what it gave on each bar.
                    if decl.annotations is None:
                        decl.annotations = {}
                    decl.annotations[_STRING_HISTORY_FUNCTION_ANNOTATION] = True
                else:
                    reads[name] = decl
            if not (reads or current_values):
                return
            feeding: dict[str, set[str]] = {}
            feeding_missing: dict[str, set[str]] = {}
            all_histories = dict(reads)
            for name in (*reads, *current_values):
                fed_names, fed_histories, fed_missing = closure(
                    call, [(name, 0, seen.get(name))])
                feeding[name] = fed_names
                feeding_missing[name] = fed_missing
                all_histories.update(fed_histories)
            all_feeding = set().union(*feeding.values())
            all_missing = set().union(*feeding_missing.values())
            replay = current | all_feeding
            series_unread = {
                name for name in all_feeding
                if name in unread_tuples
                and self._global_binding_infos[name].is_series
            }
            history_read = request_history_reads(call, replay, series_unread)
            if not all_missing and replays_completely(call, all_feeding, replay, history_read):
                if (replay != current
                        or all_histories.keys() - self._requested_string_history_globals.keys()):
                    call.string_replay_origin = call.sec_id
                self._requested_string_history_globals.update(all_histories)
                call.mutable_globals = tuple(sorted(replay))
                call.depends_on_mutable_globals = True
                retain_selection_replays(call, all_feeding)
                return
            if not reads:
                return
            warn_tuple_history(call, all_feeding, history_read)
            unreplayed = {
                name for name in current.intersection(reads)
                if feeding_missing[name]
                or incomplete(call, feeding[name])
                or any(n in unread_tuples and n in history_read for n in feeding[name])
            }
            kept = current - unreplayed
            if not unreplayed or not replayable(call, current, current, allow_skipped=True):
                return
            if not replayable(call, kept, kept, allow_skipped=True):
                fed = set().union(*(feeding[name] for name in unreplayed))
                fed_missing = set().union(*(feeding_missing[name] for name in unreplayed))
                if not fed_missing and replays_in_values(call, incomplete(call, fed), current):
                    return
                self._security_string_history_reads = {}
                kept &= self._collect_security_mutable_globals(
                    call.expression, set(unreplayed))
                if not replayable(call, kept, kept, allow_skipped=True):
                    return
            call.mutable_globals = tuple(sorted(kept))
            call.depends_on_mutable_globals = bool(kept)
            call.string_replay_origin = call.sec_id

        for call in self._security_calls:
            join_direct_reads(call)

        # 2. Later stores to names of which a request counts every line.
        statement_names = {
            SwitchStmt: "switch",
            ForStmt: "for",
            ForInStmt: "for...in",
            WhileStmt: "while",
        }

        for call in self._security_calls:
            if call.dead or call.sec_id in self._excluded_string_replays:
                continue
            seen = self._security_call_knowledge.get(id(call.expression))
            names = set(call.mutable_globals)
            late = names - call.lines_above.keys()
            if seen is None or not late:
                continue
            if self._budget is not None:
                self._budget.check(call.loc, Phase.ANALYZER)
            seeds = [(name, seen.get(name, 0), None) for name in sorted(late)]
            joined, histories, missing = closure(
                call, seeds, stop_at=frozenset(names), include_seeds=False,
            )
            new_histories = histories.keys() - self._requested_string_history_globals.keys()
            if not joined and not new_histories:
                continue
            replay = names | joined
            checked = joined | new_histories
            series_unread = {
                name for name in checked
                if name in unread_tuples
                and self._global_binding_infos[name].is_series
            }
            history_read = request_history_reads(call, replay, series_unread)
            if missing or not replays_completely(call, checked, replay, history_read):
                warn_tuple_history(call, joined, history_read)
                warned: set[tuple[str, int]] = set()
                for name in sorted(joined):
                    if (incomplete(call, {name})
                            or (name in unread_tuples and name in history_read)
                            or not replayable(call, {name}, replay)):
                        for blocker in blockers_for(name, replay):
                            key = (name, id(blocker))
                            if key in warned:
                                continue
                            warned.add(key)
                            if isinstance(blocker, IfStmt):
                                self._warn(
                                    f"request.security does not replay later store dependency '{name}' "
                                    "because a write inside an if expression cannot be replayed; the "
                                    "request reads the chart value instead, so the requested value may "
                                    "differ from TradingView's.",
                                    blocker.loc,
                                )
                            else:
                                statement = statement_names[type(blocker)]
                                self._warn(
                                    f"request.security does not replay later store dependency '{name}' "
                                    f"because a {statement} statement cannot be replayed; the request "
                                    "reads the chart value instead, so the requested value may differ "
                                    "from TradingView's.",
                                    blocker.loc,
                                )
                continue
            call.string_replay_origin = call.sec_id
            self._requested_string_history_globals.update(histories)
            call.mutable_globals = tuple(sorted(replay))
            call.depends_on_mutable_globals = bool(call.mutable_globals)
            retain_selection_replays(call, checked)

        # 3. Arrays. A call that changes an array is a line that writes it.
        filled_arrays = frozenset(
            name for name, info in self._global_binding_infos.items()
            if info.holds_array and len(info.source_stmts) > 1 and not info.is_var
        )

        def arrays_among(names) -> set[str]:
            return {name for name in names if name in self._global_binding_infos
                    and self._global_binding_infos[name].holds_array}

        for call in self._security_calls:
            seen = self._security_call_knowledge.get(id(call.expression))
            if call.dead or seen is None:
                continue
            if self._budget is not None:
                self._budget.check(call.loc, Phase.ANALYZER)
            arrays = arrays_among(call.mutable_globals) | request_history_reads(
                call, set(call.mutable_globals), filled_arrays, past=False,
            )
            repeated: set[str] = set()
            for array in sorted(arrays):
                if array in repeated:
                    continue
                names = set(call.mutable_globals)
                joined, histories, missing = closure(
                    call, [(array, 0, call.lines_above.get(array))],
                    stop_at=frozenset(names - arrays_among(names)),
                    filled_arrays=filled_arrays,
                )
                added = joined - names
                if (missing or not joined.isdisjoint(tuples)
                        or (added and ~call.sec_id in self._excluded_string_replays)
                        # A request in a function counts every line. Without
                        # ``var``, one below the function comes too late for it.
                        or any(name not in call.lines_above and seen.get(name, 0)
                               < len(self._global_binding_infos[name].source_stmts)
                               for name in added
                               if not self._global_binding_infos[name].is_var)
                        or not replays_completely(
                            call, joined.union(histories), names | joined)):
                    continue
                repeated |= joined
                call.mutable_globals = tuple(sorted(names | joined))
                if added or histories.keys() - self._requested_string_history_globals.keys():
                    self._requested_string_history_globals.update(histories)
                    call.depends_on_mutable_globals = True
                    retain_selection_replays(call, joined)
                    call.string_replay_origin = ~call.sec_id
            if call.string_replay_origin == ~call.sec_id:
                # With its arrays a loop can write a string that is read directly.
                join_direct_reads(call)
                call.string_replay_origin = ~call.sec_id

    def _retain_security_value_copies(
        self, mutable_infos: dict[str, MutableGlobalInfo],
    ) -> None:
        """Replay scalar copies whose value cannot be substituted in a request.

        A history read needs the copy's own requested-bar samples. A copy made
        before a later store to its source also needs its declaration replayed
        at its original position, even without history. Chart storage and
        helper-local bindings keep their independently analyzed identities.
        What a request reads is followed through the lines above it alone.
        """
        if not self._security_calls or not mutable_infos:
            return
        budget = getattr(self, "_budget", None)
        positions = {id(stmt): index for index, stmt in enumerate(self._ast.body)}

        def is_global(node):
            scope = self._identifier_binding_scopes.get(id(node))
            annotations = getattr(node, "annotations", None) or {}
            return scope == "global" or (
                scope is None and bool(annotations.get(GLOBAL_ANNOTATION))
            )

        aliases = {}
        last_write = {}
        primitive = {PineType.FLOAT, PineType.INT, PineType.BOOL,
                     PineType.STRING, PineType.COLOR}
        for name, info in self._global_binding_infos.items():
            if budget is not None:
                budget.check(phase=Phase.ANALYZER)
            last_write[name] = max(
                (positions.get(id(stmt), -1) for stmt in info.source_stmts),
                default=-1,
            )
            decl = info.decl_node
            if (name in mutable_infos or info.pine_type not in primitive
                    or not isinstance(decl, VarDecl) or id(decl) not in positions
                    or not isinstance(decl.value, Identifier) or not is_global(decl.value)):
                continue
            source = self._global_binding_infos.get(decl.value.name)
            if source is None or source.pine_type not in primitive:
                continue
            binding = self._identifier_decl_bindings.get(id(decl.value))
            if (binding is not None and source.decl_node is not None
                    and binding[0] != id(source.decl_node)):
                continue
            aliases[name] = source.name

        # Memoize chains rather than walking once per path through a diamond.
        rooted = dict.fromkeys(mutable_infos, True)
        for name in aliases:
            path, seen = [], set()
            current = name
            while current in aliases and current not in rooted and current not in seen:
                if budget is not None:
                    budget.check(phase=Phase.ANALYZER)
                seen.add(current)
                path.append(current)
                current = aliases[current]
            reaches_state = rooted.get(current, False)
            for alias in path:
                rooted[alias] = reaches_state
        aliases = {name: source for name, source in aliases.items() if rooted[name]}
        if not aliases:
            return
        snapshots = {
            name for name, source in aliases.items()
            if last_write[source] > positions[id(self._global_binding_infos[name].decl_node)]
        }

        def dependencies(call):
            pending, seen, names, history = [call.expression], set(), set(), set()
            while pending:
                if budget is not None:
                    budget.check(phase=Phase.ANALYZER)
                node = pending.pop()
                if not isinstance(node, ASTNode) or id(node) in seen:
                    continue
                seen.add(id(node))
                if (isinstance(node, Subscript) and isinstance(node.object, Identifier)
                        and is_global(node.object) and node.object.name in aliases):
                    history.add(node.object.name)
                if isinstance(node, Identifier) and is_global(node):
                    name = node.name
                    if name in aliases or name in mutable_infos:
                        names.add(name)
                        pending.extend(self._global_binding_infos[name].source_stmts[
                            :call.lines_above.get(name)])
                    elif (value := self._security_global_initializer(name)) is not None:
                        pending.append(value)
                if isinstance(node, FuncCall):
                    if self._is_input_func_call(node):
                        # Cosmetic input arguments are not data dependencies.
                        pending.append(node.args[0] if node.args else node.kwargs.get("defval"))
                        continue
                    if isinstance(node.callee, Identifier):
                        function = self._func_defs.get(node.callee.name)
                        if function is not None:
                            pending.extend(function.body)
                payload = _request_payload(node) if _request_name(node) else None
                pending.extend(child for child in syntax_children(node) if child is not payload)
            return names, history

        required, histories = set(), set()
        requests = []
        for call in self._security_calls:
            if call.own_lines is not None:
                continue
            names, history = dependencies(call)
            histories.update(history)
            required.update(names & snapshots)
            requests.append((call, names))
        required.update(histories)
        if not required:
            return
        for name in sorted(required):
            info = self._global_binding_infos[name]
            mutable_infos[name] = replace(info, is_series=info.is_series or name in histories)
        sources = {}
        for name in sorted(required):
            chain = set()
            source = name
            while source in aliases and source not in chain:
                if budget is not None:
                    budget.check(phase=Phase.ANALYZER)
                chain.add(source)
                source = aliases[source]
            chain.add(source)
            # The original call-time inventory already bounds which inputs
            # of a source's updates are replayed. Retaining a copy must not
            # widen that boundary to writes discovered later in the script.
            sources[name] = chain & mutable_infos.keys()
        for call, names in requests:
            # Preserve each request's original replay boundary. A helper read
            # elsewhere in its payload must not pull later chart-only writes
            # into the request merely because another operand copies state.
            original = set(getattr(call, "mutable_globals", ()) or ())
            additions = set()
            omitted_sources: set[str] = set()
            for name in names & required:
                # Newly retained aliases need their own replay. A pre-existing
                # mutable source participates only if this call already read
                # it as mutable; its first later write is not retroactive.
                kept = sources[name] & (original | required)
                additions.update(kept)
                for source in sources[name] - kept:
                    if not self._is_pre_call_declaration_global(
                        call, source, mutable_infos, positions,
                    ):
                        omitted_sources.add(source)
            for source in sorted(omitted_sources):
                self._warn(
                    f"request.security does not replay '{source}' because it is "
                    "first reassigned after the request; the copied value reads "
                    "the chart value instead, so the requested value may differ "
                    "from TradingView's.",
                    call.loc,
                )
            call.mutable_globals = tuple(sorted(original | additions))
            call.depends_on_mutable_globals = bool(call.mutable_globals)

    def _is_pre_call_declaration_global(
        self,
        call: SecurityCallInfo,
        name: str,
        mutable_infos: dict[str, MutableGlobalInfo],
        positions: dict[int, int],
    ) -> bool:
        """Whether ``name`` is a non-var scalar global whose only write before
        ``call`` is its top-level declaration, with its first reassignment after
        the request (#530)."""
        if call.containing_func or call.sec_id in self._excluded_string_replays:
            return False
        seen = self._security_call_knowledge.get(id(call.expression))
        if seen is None or seen.get(name, 0) != 1:
            return False
        info = mutable_infos.get(name)
        if info is None or info.is_var:
            return False
        if info.pine_type not in (
            PineType.FLOAT, PineType.INT, PineType.BOOL,
            PineType.STRING, PineType.COLOR,
        ):
            return False
        if len(info.source_stmts) <= 1:
            return False
        decl = info.decl_node
        return (
            isinstance(decl, VarDecl)
            and id(decl) in positions
            and info.source_stmts[0] is decl
        )

    def _replay_pre_call_mutable_globals(
        self, mutable_infos: dict[str, MutableGlobalInfo],
    ) -> None:
        """Replay only the declaration of a non-var scalar global whose first
        reassignment appears after a request (#530).

        A non-var global declared before ``request.security(...)`` and first
        reassigned after it evaluates to its declaration value on the requested
        clock; writers after the call never reach the requested read. A warning
        tells of each name, of any kind, that a request reads like this.
        """
        if not self._security_calls:
            return
        budget = getattr(self, "_budget", None)
        positions = {id(stmt): index for index, stmt in enumerate(self._ast.body)}
        methods: dict[int, list[MethodDef]] = {}
        for call_id, key in self._method_call_bindings:
            signature = self._method_signatures.get(key)
            if signature is not None and signature.declaration is not None:
                methods.setdefault(call_id, []).append(signature.declaration)

        def is_global(node: ASTNode) -> bool:
            scope = self._identifier_binding_scopes.get(id(node))
            annotations = getattr(node, "annotations", None) or {}
            return scope == "global" or (
                scope is None and bool(annotations.get(GLOBAL_ANNOTATION))
            )

        for call in self._security_calls:
            if (call.dead or call.expression is None or call.containing_func
                    or call.sec_id in self._excluded_string_replays):
                continue
            seen = self._security_call_knowledge.get(id(call.expression))
            if seen is None:
                continue
            existing = set(getattr(call, "mutable_globals", ()) or ())
            eligible = {
                name for name in mutable_infos
                if name not in existing
                and self._is_pre_call_declaration_global(
                    call, name, mutable_infos, positions,
                )
            }
            if not eligible:
                continue

            found: set[str] = set()
            visited_nodes: set[int] = set()
            visited_globals: set[str] = set()
            visited_funcs: set[int] = set()
            pending: list[ASTNode] = [call.expression]
            for name in sorted(existing):
                visited_globals.add(name)
                info = mutable_infos.get(name) or self._global_binding_infos.get(name)
                if info is None:
                    continue
                limit = seen.get(name, 0)
                if limit > 0:
                    target = frozenset((name,))
                    for stmt in info.source_stmts[:limit]:
                        plan = plan_security_rebind_stmt(
                            stmt,
                            target,
                            self._identifier_binding_scopes,
                            self._series_decl_nodes,
                        )
                        if plan.can_replay:
                            pending.extend(plan.evaluated_exprs)

            while pending:
                node = pending.pop()
                if not isinstance(node, ASTNode) or id(node) in visited_nodes:
                    continue
                visited_nodes.add(id(node))
                if budget is not None:
                    budget.check(getattr(node, "loc", None), Phase.ANALYZER)
                if isinstance(node, Identifier) and is_global(node):
                    name = node.name
                    if name in eligible:
                        found.add(name)
                        if name not in visited_globals:
                            visited_globals.add(name)
                            decl = mutable_infos[name].decl_node
                            if isinstance(decl, VarDecl) and decl.value is not None:
                                pending.append(decl.value)
                    elif name not in visited_globals and name not in mutable_infos:
                        value = self._security_global_initializer(name)
                        if value is not None:
                            visited_globals.add(name)
                            pending.append(value)
                if isinstance(node, FuncCall):
                    if self._is_input_func_call(node):
                        defval = node.args[0] if node.args else node.kwargs.get("defval")
                        if defval is not None:
                            pending.append(defval)
                        continue
                    callees = (
                        ((self._func_defs.get(node.callee.name),)
                         if node.callee.name in self._func_defs else ())
                        if isinstance(node.callee, Identifier)
                        else methods.get(id(node), ())
                    )
                    for fn in callees:
                        if fn is not None and id(fn) not in visited_funcs:
                            visited_funcs.add(id(fn))
                            pending.extend(fn.body)
                payload = _request_payload(node) if _request_name(node) else None
                pending.extend(child for child in syntax_children(node) if child is not payload)

            if found:
                if call.string_replay_origin is None:
                    call.string_replay_origin = call.sec_id
                call.lines_above = {**call.lines_above, **dict.fromkeys(found, 1)}
                call.mutable_globals = tuple(sorted(existing | found))
                call.depends_on_mutable_globals = bool(call.mutable_globals)

        from ..diagnostic_codes import render_diagnostic

        for call in self._security_calls:
            if call.dead or call.is_lower_tf_array or call.loc is None:
                continue
            for name in call.mutable_globals:
                info = self._global_binding_infos.get(name)
                if (call.lines_above.get(name) != 1 or info is None
                        or len(info.source_stmts) <= 1):
                    continue
                # The first statement is the declaration. The next is the
                # first writer, and this request does not replay it.
                writer = info.source_stmts[1]
                statement = {
                    Assignment: "assignment", ForStmt: "for loop",
                    ForInStmt: "for...in loop", WhileStmt: "while loop",
                    IfStmt: "if statement", SwitchStmt: "switch",
                }.get(type(writer), "statement")
                message, _ = render_diagnostic("PF-W2014", {
                    "line": call.loc.line, "name": name, "statement": statement,
                })
                self._warn(message, writer.loc)

    def _method_call_targets(
            self, func_defs: dict, find_calls) -> tuple[dict[int, set[str]], set[int]]:
        """The methods each written method call can mean, by the call's id,
        and the calls whose receiver has a known type.

        Where the visitor could type the receiver, that is one. Elsewhere it
        is every method of the name; a receiver that is a parameter has only
        the types that the calls of its function give it.
        """
        targets: dict[int, set[str]] = {}
        for call_id, key in self._method_call_bindings:
            targets.setdefault(call_id, set()).add(key)
        typed = set(targets)
        untyped = {call_id: names for call_id, names
                   in self._session_unresolved_method_calls.items() if call_id not in targets}
        if not untyped:
            return targets, typed
        known_func_names = set(func_defs)
        written: dict[str, set[int]] = {}
        for stmt in (*self._ast.body, *self._trace_statements):
            for callee, call in find_calls(stmt, known_func_names):
                written.setdefault(callee, set()).add(id(call))
        for name, definition in func_defs.items():
            for call, _depth in iter_ast_nodes(definition):
                if (id(call) not in untyped or not isinstance(call.callee.object, Identifier)
                        or call.callee.object.name not in definition.params):
                    continue
                index = definition.params.index(call.callee.object.name)
                calls = written.get(name, ())
                passed = [self._callable_bound_param_specs_by_node.get(call_id, ())
                          for call_id in calls]
                passed.extend(specs for (_owner, _profile, call_id), specs
                              in self._callable_edge_specs.items() if call_id in calls)
                types = {method_receiver_type_name(specs[index]) if index < len(specs) else None
                         for specs in passed}
                if types and None not in types:
                    names, member = untyped[id(call)], call.callee.member
                    if f"int.{member}" not in names and "int" in types:
                        # Without a method of its own, a whole number takes
                        # the float one.
                        types = types - {"int"} | {"float"}
                    untyped[id(call)] = names & {f"{kind}.{member}" for kind in types}
                    typed.add(id(call))
        return targets | untyped, typed

    def _session_history_unsafe_functions(
            self, func_defs: dict, find_calls, known_func_names: set[str],
            calls_by_parent: dict, call_edges: list) -> dict[str, str]:
        """The functions and methods that cannot keep a ``session.*`` flag's
        history per call site, each with the reason (name -> why).

        A read in a function keeps its call site's history: the function is
        emitted once per call site (``_session_call_*``, codegen). A typed
        method uses the same graph, keyed by its exact ``Type.method``. These
        callables cannot use it:

        * a method with a call that can mean several methods, and its callees;
        * a function a UDT field default calls, once for every ``new()``.

        Codegen refuses a ``session.<flag>[k]`` it emits in one of them; a read
        it never emits (in ``plot()``, a dropped argument) refuses nothing.

        ``_callables_off_the_chart`` gets these, every method with a call that
        was not bound where it stands, and what a request.security expression
        evaluates on the requested clock: an array's history and
        ``timeframe.change`` are not kept per call there. The functions
        reached are those the expression calls, those they call, and those a
        global variable's definition or a mutable global's statements call
        when anything it reaches spells the global's name (the evaluator
        follows a mutable global by name, so a function's own binding of the
        name does not stop it).
        """
        unsafe: dict[str, str] = {}

        def mark(names, why: str) -> None:
            for name in sorted(names):
                unsafe.setdefault(name, why)

        def closure(roots) -> set[str]:
            found, pending = set(), list(roots)
            while pending:
                name = pending.pop()
                if name in found or name not in func_defs:
                    continue
                found.add(name)
                pending.extend(callee for callee, _call in calls_by_parent.get(name, []))
            return found

        methods = {name for name in func_defs if "." in name}
        bound_methods: dict[int, set[str]] = {}
        for call_id, key in self._method_call_bindings:
            bound_methods.setdefault(call_id, set()).add(key)
        unbound: set[str] = set()
        for candidates in self._session_unresolved_method_calls.values():
            unbound.update(candidates & methods)
        for _owner, callee, call in call_edges:
            if callee in methods and not bound_methods.get(id(call)):
                unbound.add(callee)
        unsafe_methods = set(self._ambiguous_methods & methods)
        # The signature inventory intentionally preserves first-declaration
        # lookup. It does not prove a duplicate Type.method is one definition.
        declarations: set[str] = set()
        for stmt in self._ast.body:
            if isinstance(stmt, MethodDef):
                key = f"{stmt.type_name}.{stmt.name}"
                if key in declarations:
                    unsafe_methods.add(key)
                declarations.add(key)

        # A request.security expression's reach.
        pending: list[tuple[Any, str | None]] = [
            (sec.expression, getattr(sec, "containing_func", "") or None)
            for sec in getattr(self, "_security_calls", []) or []
            if getattr(sec, "expression", None) is not None
        ]
        reached: set[str] = set()
        seen_nodes: set[int] = set()
        followed: set[str] = set()
        while pending:
            node, owner = pending.pop()
            if id(node) in seen_nodes:
                continue
            seen_nodes.add(id(node))
            if self._budget is not None:
                self._budget.check(getattr(node, "loc", None), Phase.ANALYZER)
            for callee, _call in find_calls(node, known_func_names, owner):
                if callee not in reached and callee in func_defs:
                    reached.add(callee)
                    pending.append((func_defs[callee], callee))
            for child, _depth in iter_ast_nodes(node):
                if not isinstance(child, Identifier) or child.name in followed:
                    continue
                name = child.name
                info = self._global_binding_infos.get(name)
                if info is not None and (info.is_var or name in self._global_reassigned_names):
                    followed.add(name)
                    pending.extend((stmt, None) for stmt in info.source_stmts)
                elif name in self._global_expr_map:
                    followed.add(name)
                    pending.append((self._global_expr_map[name], None))
        # A UDT field default's call, for the types a script builds.
        built = {node.callee.object.name for node, _depth in iter_ast_nodes(self._ast)
                 if isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
                 and node.callee.member == "new" and isinstance(node.callee.object, Identifier)}
        defaults = closure(callee
                           for stmt in self._ast.body
                           if isinstance(stmt, TypeDecl) and stmt.name in built
                           for field in stmt.fields if field.default is not None
                           for callee, _call in find_calls(field.default, known_func_names, None))
        self._callables_off_the_chart = frozenset(closure(
            unbound | unsafe_methods | ((reached | defaults) & methods)) | reached | defaults)
        # Preserve the existing reason precedence for methods reached from a
        # field default, and for their callees.
        unsafe_methods |= defaults & methods
        unsafe_methods |= closure(unsafe_methods) & methods
        mark(unsafe_methods, "a method, whose calls PineForge cannot always tell apart")
        method_callees = closure(callee for m in methods
                                 for callee, _call in calls_by_parent.get(m, []))
        mark(closure(callee for m in unsafe_methods
                     for callee, _call in calls_by_parent.get(m, []))
             | (method_callees & defaults),
             "which a method calls")
        mark(defaults, "which a UDT field default calls once for every new()")
        return unsafe

    def _propagate_call_site_counts(self) -> None:
        """Propagate stateful UDF identity through complete call paths.

        A UDF is stateful when it owns series/``var`` state, TA state, or
        ``fixnan`` state, and every pure wrapper that reaches such a UDF is
        stateful transitively.  Give each wrapper's textual calls stable cs
        identities, then inherit a multi-call-site parent's count down to its
        stateful callees.  Any inherited TA/fixnan variants are materialized
        immediately; exporting a count without the corresponding members would
        make codegen reference undeclared or shared state.
        """
        from pineforge_codegen.ast_nodes import FuncCall, FuncDef, Identifier
        from ..function_overloads import _BUILT_IN_METHODS

        func_defs: dict[str, FuncDef] = {}
        for stmt in self._ast.body:
            if isinstance(stmt, FuncDef):
                func_defs[stmt.name] = stmt

        # UDT methods participate in the same stateful call graph as plain
        # UDFs.  Their analyzer identity is ``Type.method`` while FuncInfo.node
        # carries the synthetic FuncDef used by codegen.
        func_info_by_name = {fi.name: fi for fi in self._func_infos}
        for fi in self._func_infos:
            if getattr(fi, "is_udt_method", False) and fi.node is not None:
                func_defs.setdefault(fi.name, fi.node)

        method_bindings: dict[int, str] = {}
        # Preserve call-node identity as well as the callee name: late clone
        # materialization needs the textual call's argument mapping to resolve
        # parameterized TA constructor lengths.
        def _resolved_user_call_name(call: FuncCall, owner: str | None) -> str | None:
            if isinstance(call.callee, Identifier):
                return call.callee.name if call.callee.name in func_defs else None
            if not isinstance(call.callee, MemberAccess):
                return None
            if id(call) in method_bindings:
                return method_bindings[id(call)]

            recv = call.callee.object
            method = call.callee.member
            receiver_type_name: str | None = None
            if isinstance(recv, Identifier):
                owner_info = func_info_by_name.get(owner or "")
                # Resolve the active callable's lexical parameters before the
                # flat variable registry.  A parameter may legally shadow a
                # top-level UDT variable with a different type; consulting the
                # global binding first misidentifies the method call edge and
                # silently shares state between written wrapper call sites.
                if owner_info is not None and owner_info.node is not None:
                    if (getattr(owner_info, "is_udt_method", False)
                            and owner_info.node.params
                            and recv.name == owner_info.node.params[0]):
                        owner_specs = list(
                            getattr(owner_info, "param_type_specs", ()) or ()
                        )
                        receiver_type_name = method_receiver_type_name(
                            owner_specs[0] if owner_specs else None
                        ) or owner_info.udt_type_name
                    elif recv.name in owner_info.node.params:
                        param_idx = owner_info.node.params.index(recv.name)
                        specs = getattr(owner_info, "param_type_specs", []) or []
                        spec = specs[param_idx] if param_idx < len(specs) else None
                        receiver_type_name = method_receiver_type_name(spec)
            # Resolve the surviving exact global/lexical symbol before the
            # flat raw-name registry. A later callable-local declaration can
            # overwrite that registry and otherwise attach the wrong stateful
            # method edge to wrappers and their written call sites.
            if receiver_type_name is None:
                spec = self._type_spec_from_expr(recv)
                receiver_type_name = method_receiver_type_name(spec)
            if receiver_type_name is None and isinstance(recv, Identifier):
                receiver_type_name = self._udt_var_types.get(recv.name)
            key = (
                f"{receiver_type_name}.{method}"
                if receiver_type_name
                else ""
            )
            return key if key in func_defs else None

        def _find_calls(node, known_funcs: set[str],
                        owner: str | None = None,
                        seen: set[int] | None = None) -> list[tuple[str, FuncCall]]:
            calls: list[tuple[str, FuncCall]] = []
            if not isinstance(node, (ASTNode, TypeField, list, tuple, dict)):
                return calls
            if seen is None:
                seen = set()
            node_id = id(node)
            if node_id in seen:
                return calls
            seen.add(node_id)
            if isinstance(node, (list, tuple)):
                for item in node:
                    calls.extend(_find_calls(item, known_funcs, owner, seen))
                return calls
            if isinstance(node, dict):
                for item in node.values():
                    calls.extend(_find_calls(item, known_funcs, owner, seen))
                return calls
            if isinstance(node, FuncCall):
                resolved = _resolved_user_call_name(node, owner)
                if resolved in known_funcs:
                    calls.append((resolved, node))
            for attr_val in vars(node).values():
                calls.extend(_find_calls(attr_val, known_funcs, owner, seen))
            return calls

        # A lexical typed binding survives scopes that the late raw-name
        # resolver cannot reconstruct (e.g. an arithmetic receiver). Keep
        # that binding on paths needing per-call session or parameter history.
        known_func_names = set(func_defs)
        requested_reads = {
            id(child)
            for sec in (getattr(self, "_security_calls", []) or [])
            if sec.expression is not None
            for child, _depth in iter_ast_nodes(sec.expression)
        }
        # There a built-in variable has the past of the requested bars, so the
        # function around the request keeps none of it.
        self._func_global_history_nodes = {
            key: read for key, read in self._func_global_history_nodes.items()
            if key not in requested_reads or not is_builtin_history(read[2])
        }
        self._func_global_history_reads = {}
        for owner, name, _read in self._func_global_history_nodes.values():
            names = self._func_global_history_reads.setdefault(owner, [])
            if name not in names:
                names.append(name)
        session_reach = {
            name for name, definition in func_defs.items()
            if (self._session_clones is None or name in self._session_clones)
            and emitted_session_reads(definition, requested_reads)
        }
        # Each call of these functions keeps the bar that its own
        # timeframe.change saw last.
        period_reach = {
            name for name, definition in func_defs.items()
            if any(map(is_timeframe_change, emitted_nodes(definition, requested_reads)))
        }
        method_targets, typed_receivers = self._method_call_targets(func_defs, _find_calls)
        self._method_targets = method_targets
        method_bindings = {
            call_id: next(iter(keys))
            for call_id, keys in method_targets.items()
            if len(keys) == 1
        }
        self._ambiguous_methods = frozenset(
            key for keys in method_targets.values() if len(keys) > 1 for key in keys)
        history_reach = {
            name for name, names in self._func_series_vars.items()
            if name in func_defs and not names.isdisjoint(func_defs[name].params)
        }
        history_reach.update(
            read.owner for read in self._collection_history_reads
            if read.owner in func_defs and literal_offset(read.node) != 0
        )
        history_reach.update(self._func_global_history_reads.keys() & func_defs.keys())
        # An indicator, a variable's past, a ``var`` and ``fixnan`` are kept per
        # written call too: without its edge a call shares the state, or names
        # a copy that isn't written.
        state_reach = func_defs.keys() & (
            self._func_ta_ranges.keys() | self._func_series_vars.keys()
            | self._func_var_members.keys() | self._func_fixnan_indices.keys())
        # Calls that hand a method what its one body can't take are copied
        # like the calls of a method with a state, each with its own types.
        typed_by_call = set()
        for call_id, keys in method_targets.items():
            info = func_info_by_name.get(next(iter(keys))) if len(keys) == 1 else None
            if info is not None and self._hands_over_own_type(info, call_id):
                typed_by_call.add(info.name)
        state_reach |= typed_by_call
        exact_reach = session_reach | history_reach | period_reach
        if (exact_reach or state_reach) and method_bindings:
            # A wrapper can acquire a history parameter later, when the
            # fixed point below sees the callee it forwards its receiver to.
            # Keep the wrapper's incoming edges as well as the reader's.
            typed_calls = {
                name: _find_calls(definition, known_func_names, name)
                for name, definition in func_defs.items()
            }
            for reach in (exact_reach, state_reach):
                changed = True
                while changed:
                    if self._budget is not None:
                        self._budget.check(phase=Phase.ANALYZER)
                    changed = False
                    for name, calls in typed_calls.items():
                        if name not in reach and any(sub in reach for sub, _ in calls):
                            reach.add(name)
                            changed = True
        # Without the receiver's type a call counts only where the receiver is a
        # name of the script and no built-in has the method's name: ``held.max()``
        # of an array and ``strategy.closedtrades.profit(0)`` are no such calls.
        member_calls = [
            node for stmt in (*self._ast.body, *self._trace_statements)
            for node, _ in iter_ast_nodes(stmt)
            if isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
        ] if state_reach and method_bindings else []
        named_receivers = {
            id(node) for node in member_calls
            if self._value_bindings.declaration_bindings.get(id(node.callee.object)) is not None
        }
        method_bindings = {
            call_id: key for call_id, key in method_bindings.items()
            if key in exact_reach
            or key in state_reach and (
                call_id in typed_receivers
                or call_id in named_receivers
                and key.rsplit(".", 1)[-1] not in _BUILT_IN_METHODS)
        }

        calls_by_parent = {
            name: _find_calls(func_def, known_func_names, name)
            for name, func_def in func_defs.items()
        }
        calls_by_callee: dict[str, list[FuncCall]] = {
            name: [] for name in known_func_names
        }
        call_edges: list[tuple[str | None, str, FuncCall]] = []
        callable_declarations: dict[str, int] = {}
        # Preserve source order across definitions and top-level statements.
        # Method bodies use their ``Type.method`` owner so ``self.sibling()``
        # resolves without relying on a now-exited symbol-table scope.
        # Trace calls participate in the same per-argument family inference.
        for stmt in (*self._ast.body, *self._trace_statements):
            if isinstance(stmt, FuncDef):
                owner = stmt.name
            elif isinstance(stmt, MethodDef):
                owner = f"{stmt.type_name}.{stmt.name}"
            else:
                owner = None
            if owner is not None:
                callable_declarations[owner] = id(stmt)
            for callee, call in _find_calls(stmt, known_func_names, owner):
                calls_by_callee.setdefault(callee, []).append(call)
                call_edges.append((owner, callee, call))

        # A source-ordered method visit threads TA constructor arguments through
        # any already-known method callee.  Forward definitions require the
        # complete call graph above, and an edge may need revisiting even after
        # it has a cs identity: its callee can acquire another exact TA owner (or
        # a refined per-owner ctor template) later in this same closure.
        #
        # Track the exact source-index/template snapshot materialized for each
        # textual edge.  Only the delta is materialized on a later round, which
        # prevents cs>0 state from being cloned twice.  A finite callable graph
        # converges in at most its path depth; retain a conservative explicit
        # bound and fail closed rather than looping on a recursive TA cycle.
        max_ta_rounds = max(2, len(func_defs) + len(call_edges) + 2)
        last_changed_call: FuncCall | None = None
        for _round in range(max_ta_rounds):
            late_method_ta_changed = False
            for owner, callee, call in call_edges:
                call_id = id(call)
                if call_id in self._func_inherited_call_nodes:
                    continue
                callee_info = func_info_by_name.get(callee)
                if (
                    callee_info is None
                    or not getattr(callee_info, "is_udt_method", False)
                    or callee not in self._func_ta_ranges
                ):
                    continue

                source_indices = list(self._func_ta_indices.get(callee, ()))
                if not source_indices:
                    source_range = self._func_ta_ranges[callee]
                    source_indices = list(range(*source_range))
                callee_templates = self._func_ta_ctor_args.get(callee, {})
                processed_templates = self._func_ta_call_templates.get(
                    call_id, {}
                )
                existing_site = self._func_call_cs_map.get(call_id)
                candidate_cs_idx = (
                    existing_site[1]
                    if existing_site is not None and existing_site[0] == callee
                    else self._func_call_site_count.get(callee, 0)
                )
                selected_targets = self._func_ta_call_targets.get(
                    (call_id, candidate_cs_idx), {}
                )
                owner_indices = (
                    set(self._func_ta_indices.get(owner, ()))
                    if owner is not None
                    else set()
                )
                owner_templates = (
                    self._func_ta_ctor_args.get(owner, {})
                    if owner is not None
                    else {}
                )
                stale_indices: list[int] = []
                for index in source_indices:
                    site = self._ta_call_sites[index]
                    source_template = tuple(
                        callee_templates.get(
                            index,
                            getattr(site, "_orig_ctor_args", site.ctor_args),
                        )
                    )
                    target = selected_targets.get(index)
                    if (
                        processed_templates.get(index) != source_template
                        or target is None
                        or (
                            owner is not None
                            and (
                                target not in owner_indices
                                or target not in owner_templates
                            )
                        )
                    ):
                        stale_indices.append(index)
                if not stale_indices:
                    continue

                if existing_site is not None and existing_site[0] == callee:
                    cs_idx = existing_site[1]
                    materialize_fixnan = False
                else:
                    cs_idx = candidate_cs_idx
                    self._func_call_site_count[callee] = cs_idx + 1
                    self._func_call_cs_map[call_id] = (callee, cs_idx)
                    materialize_fixnan = True

                selected = self._materialize_user_func_call_site_state(
                    callee,
                    cs_idx,
                    call,
                    ta_site_indices=stale_indices,
                    materialize_fixnan=materialize_fixnan,
                )
                if selected and owner is not None:
                    current_indices = self._func_ta_indices.setdefault(owner, [])
                    current_indices[:] = sorted(
                        set(current_indices) | set(selected.values())
                    )
                    self._func_ta_ranges[owner] = (
                        min(current_indices), max(current_indices) + 1
                    )
                    owner_templates = self._func_ta_ctor_args.setdefault(
                        owner, {}
                    )
                    for target in selected.values():
                        owner_templates[target] = list(
                            self._ta_call_sites[target].ctor_args
                        )
                late_method_ta_changed = True
                last_changed_call = call
            if not late_method_ta_changed:
                break
        else:
            self._error(
                "Callable TA ownership propagation did not converge; "
                "recursive stateful call paths are unsupported.",
                last_changed_call.loc if last_changed_call is not None else None,
            )

        # A history-reading callable receives ``Series<T>`` parameters. That
        # requirement must flow outward through every wrapper parameter that
        # is forwarded unchanged; otherwise a wrapper stays ``double`` and
        # generated C++ cannot bind it to the callee's ``const Series&``.
        # Resolve this after every UDF/method definition is known and iterate
        # to a fixed point so method <- inner <- outer chains are independent
        # of declaration/source order.
        def _bound_user_call_args(callee: str, call: FuncCall) -> list:
            info = func_info_by_name.get(callee)
            if info is None or info.node is None:
                return []
            params = list(info.node.params)
            if (
                getattr(info, "is_udt_method", False)
                and isinstance(call.callee, MemberAccess)
            ):
                if callee in self._method_signatures:
                    binding = self._bind_typed_method_call(callee, call)
                    return [call.callee.object, *binding.args_by_param]
                return [
                    call.callee.object,
                    *self._bind_callable_args(call, params[1:]),
                ]
            return self._bind_callable_args(call, params)

        series_requirements: dict[str, set[str]] = {
            name: set(params)
            for name, params in self._func_series_vars.items()
            if params
        }
        series_changed = True
        while series_changed:
            series_changed = False
            for owner, callee, call in call_edges:
                callee_info = func_info_by_name.get(callee)
                if callee_info is None or callee_info.node is None:
                    continue
                callee_series = series_requirements.get(callee, set())
                if not callee_series:
                    continue
                actuals = _bound_user_call_args(callee, call)
                for index, param_name in enumerate(callee_info.node.params):
                    if param_name not in callee_series or index >= len(actuals):
                        continue
                    actual = actuals[index]
                    if not isinstance(actual, Identifier):
                        continue
                    if actual.name in BAR_FIELDS:
                        self._series_bar_fields.add(actual.name)
                    if owner is None:
                        continue
                    # A same-named block local or a default from a different
                    # scope is not a forwarded parameter. Method FuncInfos
                    # have synthetic FuncDefs; the binding names the MethodDef.
                    if self._value_bindings.declaration_bindings.get(id(actual)) != (
                        callable_declarations[owner], actual.name
                    ):
                        continue
                    if owner in self._method_signatures:
                        # A method can pass its Series on by reference. Its
                        # callee's requirement may only be known on this pass.
                        self._named_parameter_series.add(actual.name)
                    owner_series = self._func_series_vars.setdefault(
                        owner, set()
                    )
                    if actual.name not in owner_series:
                        owner_series.add(actual.name)
                    owner_requirements = series_requirements.setdefault(
                        owner, set()
                    )
                    if actual.name not in owner_requirements:
                        owner_requirements.add(actual.name)
                        series_changed = True

        # Requested evaluators are class methods: a parameter history left
        # in their expression needs its named Series. Never claim the name of
        # a script or persistent declaration on behalf of a parameter, even
        # when the declaration occurs later or has owner-qualified storage.
        if self._named_parameter_series:
            # A deferred collection argument can replace the provisional
            # scalar series at one formal, but not at a namesake elsewhere.
            self._named_parameter_series.intersection_update(
                name for names in self._func_series_vars.values() for name in names)
            self._series_vars.update(self._named_parameter_series.difference(
                self._direct_program_binding_names,
                (name for name, _ in self._global_var_decls),
                (name for name, _, _ in self._var_members),
                (raw for names in self._func_var_storage_names.values() for raw in names),
            ))

        # Codegen synthesizes a Series buffer for three expression shapes that
        # do not appear in ``_func_series_vars`` themselves:
        #
        #   * a call result or operator expression read through history,
        #     e.g. ``f()[1]`` or ``(close * multiplier)[1]``;
        #   * a scalar expression bridged into a UDF series parameter, e.g.
        #     ``history(close + open)`` where ``history(src) => src[1]``;
        #   * a session.* flag read at an offset, e.g. ``session.ismarket[1]``,
        #     whose history in a function is the calls' of its call site
        #     (TradingView's tapes, tests/test_e2e_session_history.py).
        #
        # A buffer is mutable per-call-site state just like TA/fixnan.  Mark
        # its lexical owner stateful before the normal call-path closure so a
        # function invoked from two source sites receives two emitted bodies
        # (and therefore two independent generated buffer members).  Without
        # this, moving the old function-local static into a class member would
        # accidentally merge both Pine call sites into one history stream.
        def _actual_arg(call: FuncCall, param_name: str, param_idx: int):
            if param_idx < len(call.args):
                return call.args[param_idx]
            return call.kwargs.get(param_name)

        def _needs_scalar_series_bridge(call: FuncCall) -> bool:
            if not isinstance(call.callee, Identifier):
                return False
            callee = call.callee.name
            fi = func_info_by_name.get(callee)
            if fi is None or fi.node is None:
                return False
            series_params = self._func_series_vars.get(callee, set())
            if not series_params:
                return False
            direct_bar_series = {
                "open", "high", "low", "close", "volume",
                "hl2", "hlc3", "ohlc4",
            }
            for idx, param_name in enumerate(fi.node.params):
                if param_name not in series_params:
                    continue
                arg = _actual_arg(call, param_name, idx)
                if arg is None:
                    continue
                if isinstance(arg, Identifier) and (
                    arg.name in direct_bar_series or arg.name in self._series_vars
                ):
                    continue
                return True
            return False

        # A read written in a request.security expression keeps the requested
        # clock's history (codegen security.py), not its function's calls. A
        # request with lines of its own still knows the expression they hold.
        requested_node_ids = {
            id(child)
            for sec in getattr(self, "_security_calls", []) or []
            for asked in (getattr(sec, "expression", None), getattr(sec, "own_lines", None))
            if asked is not None
            for child, _depth in iter_ast_nodes(asked)
        }

        def _has_synthetic_history_state(
                node, seen: set[int] | None = None) -> bool:
            if not isinstance(node, (ASTNode, TypeField, list, tuple, dict)):
                return False
            if seen is None:
                seen = set()
            node_id = id(node)
            if node_id in seen:
                return False
            seen.add(node_id)
            if isinstance(node, (list, tuple)):
                return any(
                    _has_synthetic_history_state(item, seen) for item in node
                )
            if isinstance(node, dict):
                return any(
                    _has_synthetic_history_state(item, seen)
                    for item in node.values()
                )
            if (isinstance(node, Subscript)
                    and isinstance(node.object, (FuncCall, BinOp, UnaryOp, Ternary))):
                return True
            if isinstance(node, FuncCall) and _needs_scalar_series_bridge(node):
                return True
            return any(
                _has_synthetic_history_state(value, seen)
                for value in vars(node).values()
            )

        synthetic_history_stateful = {
            name for name, func_def in func_defs.items()
            if _has_synthetic_history_state(func_def)
        }
        # A resolved callable that reads a flag at an offset is emitted once per
        # call site, if this analysis may clone it. A callable that cannot
        # keep its call sites apart gets no clone for it (codegen refuses such
        # a read where it emits one).
        self._session_history_unsafe = self._session_history_unsafe_functions(
            func_defs, _find_calls, known_func_names, calls_by_parent, call_edges)
        session_readers = frozenset(
            name for name, func_def in func_defs.items()
            if name not in self._session_history_unsafe
            and emitted_session_reads(func_def, requested_node_ids)
        )
        cloned = (session_readers if self._session_clones is None
                  else session_readers & self._session_clones)
        self._session_uncloned = session_readers - cloned
        synthetic_history_stateful |= cloned

        # request.security owns a separate evaluator context and already
        # materializes/remaps its embedded TA state per SecurityCallInfo.  Do
        # not thread ordinary UDF clone indices through a function used as a
        # security expression (or through the containing wrapper); doing so
        # would double-clone evaluator state and disturb expression identity.
        security_boundary_funcs: set[str] = set()
        for sec in getattr(self, "_security_calls", []) or []:
            containing = getattr(sec, "containing_func", "") or ""
            if containing:
                security_boundary_funcs.add(containing)
            expression = getattr(sec, "expression", None)
            if expression is not None:
                security_boundary_funcs.update(
                    sub for sub, _ in _find_calls(
                        expression, known_func_names, containing or None
                    )
                )

        # Canonical direct-state predicate.  TA-only and fixnan-only helpers
        # are just as stateful as functions carrying an explicit series/var,
        # and so is a function reading a script variable through history: its
        # call sites each own that history.
        direct_state = (
            set(self._func_series_vars)
            | set(self._func_var_members)
            | set(self._func_ta_ranges)
            | set(self._func_fixnan_indices)
            | synthetic_history_stateful
        )

        # Close upward over the call graph so a pure A -> B -> stateful C chain
        # receives variants at every level.  The existing clone-only emitter
        # marker is intentionally separate from request.security evaluator
        # identity, so ordinary security calls remain shared unless the
        # dedicated timeframe-monomorphization pass clones them.
        def close_over_callers(seed: set[str]) -> set[str]:
            closed = set(seed)
            changed = True
            while changed:
                changed = False
                for fname, calls in calls_by_parent.items():
                    if fname in closed:
                        continue
                    if any(sub in closed for sub, _ in calls):
                        closed.add(fname)
                        changed = True
            return closed

        history_owners =set(self._func_global_history_reads).difference(self._ambiguous_methods)
        history_owners.update(
            r.owner for r in self._collection_history_reads
            if r.owner is not None and r.owner not in self._callables_off_the_chart
            and literal_offset(r.node) != 0
        )
        history_owners.update(period_reach.difference(self._callables_off_the_chart))
        # A function that draws keeps a stream for each of its written calls.
        history_owners.update(
            name for name, func_def in func_defs.items()
            if any(isinstance(node, FuncCall) and id(node) not in requested_node_ids
                   and ValueBindings.call_namespace(node) == "math"
                   and node.callee.member == "random"
                   for node, _depth in iter_ast_nodes(func_def))
        )

        def copied_by_call(seed: set[str]) -> set[str]:
            closed = close_over_callers(seed | history_owners)
            if self._ambiguous_methods:
                # A call that can mean several methods names none of their
                # copies: a history alone gives such a method none.
                closed -= self._ambiguous_methods - close_over_callers(seed)
            return closed

        # Only where every call of the name is in the graph: one that is not
        # would ask for the one body, which copies leave out.
        bound_calls = {id(call) for _owner, _callee, call in call_edges}
        direct_state |= {
            key for key in typed_by_call
            if all(id(node) in bound_calls for node in member_calls
                   if node.callee.member == key.rsplit(".", 1)[-1])
        }
        stateful = copied_by_call(direct_state)
        # An untyped parameter has the type of its argument, call by call. A
        # function without a state has one copy for each mixture of types; one
        # with a request is copied by call, as its evaluators are.
        self._call_types = CallTypes(
            self, func_info_by_name, call_edges, _bound_user_call_args)
        self._call_types.read(call_edges)
        copied = self._functions_copied_by_type(stateful, call_edges)
        requesting = copied.intersection(
            getattr(sec, "containing_func", "") or ""
            for sec in getattr(self, "_security_calls", []) or []
        )
        if requesting:
            stateful = copied_by_call(direct_state | requesting)
            copied = self._functions_copied_by_type(stateful, call_edges)

        # Direct fixnan-only functions and pure transitive wrappers own no
        # TA/series member that would trip the emitter's ordinary body-clone
        # gate. Reuse its established body-only clone marker; this does not
        # create or renumber any SecurityCallInfo.
        for fname in sorted(stateful):
            if (fname not in self._func_ta_ranges
                    and fname not in self._func_series_vars
                    and fname not in self._func_var_members):
                self._func_security_clone_only.add(fname)

        # The initial visitor only numbers directly-stateful callees. Backfill
        # stable identities for newly discovered pure wrappers without
        # disturbing any indices already assigned by the visitor.
        for fname in sorted(stateful):
            calls = calls_by_callee.get(fname, [])
            current = self._func_call_site_count.get(fname, 0)
            next_idx = current
            for call in calls:
                if id(call) in self._func_inherited_call_nodes:
                    continue
                existing = self._func_call_cs_map.get(id(call))
                if existing is not None and existing[0] == fname:
                    next_idx = max(next_idx, existing[1] + 1)
                    continue
                self._func_call_cs_map[id(call)] = (fname, next_idx)
                # Most ordinary UDFs were already materialized by the lexical
                # call visitor. UDT method calls are resolved in this late
                # graph pass, so their TA/fixnan state still needs matching
                # cs0/cs1/... members before codegen emits the variants.
                self._materialize_user_func_call_site_state(
                    fname, next_idx, call
                )
                next_idx += 1
            if next_idx > current:
                self._func_call_site_count[fname] = next_idx

        # Inherit each multi-call-site parent's index space down the full path.
        # Re-run to a fixed point for A -> B -> C chains.
        def _ta_variant_target_map(
            func_name: str, cs_idx: int
        ) -> dict[int, int]:
            source_indices = list(self._func_ta_indices.get(func_name, ()))
            if not source_indices and func_name in self._func_ta_ranges:
                source_indices = list(range(*self._func_ta_ranges[func_name]))
            if cs_idx == 0:
                return {index: index for index in source_indices}
            overrides = self._func_cs_ta_clone_names.get(
                (func_name, cs_idx), {}
            )
            by_member = {
                site.member_name: index
                for index, site in enumerate(self._ta_call_sites)
            }
            targets: dict[int, int] = {}
            for source_index in source_indices:
                source_name = self._ta_call_sites[source_index].member_name
                target_name = overrides.get(
                    source_name, f"{source_name}_cs{cs_idx}"
                )
                target_index = by_member.get(target_name)
                if target_index is not None:
                    targets[source_index] = target_index
            return targets

        def _edge_ta_variant_target_map(
            parent_name: str,
            parent_cs_idx: int,
            callee_name: str,
            call_node: FuncCall,
        ) -> dict[int, int]:
            """Compose callee source identity through one parent call edge.

            ``_ta_variant_target_map`` is keyed by the parent's base TA
            identities.  Those identities need not equal the callee's source
            indices: an earlier textual call can make this edge select a
            shifted parent site.  The edge's original materialization records
            the exact ``callee source -> parent base`` relation; compose that
            with the active parent variant instead of assuming equal keys.
            """
            parent_targets = _ta_variant_target_map(
                parent_name, parent_cs_idx
            )
            cs_info = self._func_call_cs_map.get(id(call_node))
            edge_cs_idx = (
                cs_info[1]
                if cs_info is not None and cs_info[0] == callee_name
                else 0
            )
            edge_targets = self._func_ta_call_targets.get(
                (id(call_node), edge_cs_idx), {}
            )
            source_indices = list(
                self._func_ta_indices.get(callee_name, ())
            )
            if not source_indices and callee_name in self._func_ta_ranges:
                source_indices = list(
                    range(*self._func_ta_ranges[callee_name])
                )
            composed: dict[int, int] = {}
            for source_index in source_indices:
                parent_source_index = edge_targets.get(
                    source_index, source_index
                )
                active_target = parent_targets.get(parent_source_index)
                if active_target is not None:
                    composed[source_index] = active_target
            return composed

        changed = True
        while changed:
            changed = False
            for fname, count in list(self._func_call_site_count.items()):
                if count <= 1:
                    continue
                if fname not in func_defs:
                    continue
                if fname in security_boundary_funcs:
                    continue
                for sub, call_node in calls_by_parent.get(fname, []):
                    # A request works its expression out once for all calls of
                    # the function around it, on bars of its own.
                    if sub not in stateful or id(call_node) in requested_node_ids:
                        continue
                    current = self._func_call_site_count.get(sub, 0)
                    if current < count:
                        # One textual nested call is not an independent cs0
                        # path: it inherits the active parent clone index.
                        # Remove the visitor's provisional cs0 map so codegen's
                        # established active-index fallback dispatches
                        # F_csK -> G_csK.  Keeping the map would make the
                        # context-sensitive instance pre-pass pin every parent
                        # clone to G_cs0 before that fallback can run.
                        if current == 1:
                            cs_info = self._func_call_cs_map.get(id(call_node))
                            if cs_info == (sub, 0):
                                self._func_call_cs_map.pop(id(call_node), None)
                                self._func_inherited_call_nodes.add(id(call_node))
                                self._func_inherited_call_names[
                                    id(call_node)
                                ] = sub
                                # Its definition-time type profile was likewise
                                # provisional: forwarded untyped owner params
                                # are still UNKNOWN during that visit. Each
                                # inherited parent clone supplies the real
                                # primitive profile below.
                                self._func_callsite_param_types.pop(
                                    (sub, 0), None
                                )
                                self._func_callsite_return_types.pop(
                                    (sub, 0), None
                                )
                                self._func_callsite_return_proof.pop(
                                    (sub, 0), None
                                )
                        for cs_idx in range(current, count):
                            parent_ta_targets = _edge_ta_variant_target_map(
                                fname,
                                cs_idx,
                                sub,
                                call_node,
                            )
                            self._materialize_user_func_call_site_state(
                                sub,
                                cs_idx,
                                call_node,
                                reuse_existing_owner=fname,
                                reuse_existing_targets=parent_ta_targets,
                            )
                        self._func_call_site_count[sub] = count
                        changed = True

        self._resolve_callable_callsite_value_specs(
            [edge for edge in call_edges if edge[1] not in copied],
            func_info_by_name,
        )
        self._number_copies_by_type(copied, call_edges)
        self._resolve_callable_callsite_primitive_types(
            call_edges,
            func_info_by_name,
            _bound_user_call_args,
        )
        self._type_callable_vars(func_info_by_name)
        self._type_callable_histories()
        self._type_callable_var_arrays()

    def _type_callable_histories(self) -> None:
        """A variable of a function whose past the script reads is a text where
        every one of the function's copies gives it one, too."""
        given: dict[str, set] = {}
        for (owner, _index), texts in self._func_callsite_texts.items():
            given[owner] = given.get(owner, texts.keys()) & texts.keys()
        everywhere = set().union(*given.values())
        for scope in self._symbols.all_scopes:
            for name, symbol in scope.symbols.items():
                if (symbol.is_series
                        and (getattr(symbol, "_pf_decl_node_id", None), name) in everywhere):
                    # The definition had no type for it, or a decimal's.
                    symbol.pine_type = PineType.STRING
                    symbol.type_spec = TypeSpec.primitive("string")

    def _type_callable_var_arrays(self) -> None:
        """A function's ``var`` array holds what every one of its copies makes
        it of. Where they differ, each copy has a member of its own type
        (``_kept_arrays_by_copy``)."""
        noted: dict[str, list[dict[int, TypeSpec]]] = {}
        for (owner, _index), arrays in self._func_callsite_array_specs.items():
            noted.setdefault(owner, []).append(arrays)
        for node_id in self._var_member_metadata_by_node:
            owner = self._var_member_owners_by_node.get(node_id)
            held = {arrays.get(node_id) for arrays in noted.get(owner, ())}
            if len(held) == 1 and None not in held:
                [spec] = held
                self._callable_collection_bindings[node_id] = spec
                self._var_member_type_specs_by_node[node_id] = spec

    def _type_callable_vars(self, infos) -> None:
        """A function's ``var`` is a text where the arguments of every one of
        its copies make it one. The definition alone, whose parameters have no
        type, does not know that, and a text has no room in a number."""
        for node_id, meta in list(self._var_member_metadata_by_node.items()):
            node, member, ptype, init_str, callable_scoped = meta
            owner = self._var_member_owners_by_node.get(node_id)
            info = infos.get(owner)
            copies = self._func_call_site_count.get(owner, 0)
            # The definition can have the text from another call of a function.
            borrowed = ptype == PineType.STRING and self._reads_a_text_of_calls(node.value)
            if (not callable_scoped or node.type_hint or info is None or not copies
                    or not borrowed
                    and ptype not in (PineType.UNKNOWN, PineType.VOID, PineType.NA)):
                continue
            found = self._kinds_in_copies(owner, info, node.value)
            text = found == {TypeSpec.primitive("string")}
            if text == borrowed or borrowed and None in found:
                continue
            kind = PineType.STRING if text else PineType.UNKNOWN
            if borrowed:
                symbol = self._scalar_declarations[node_id]
                symbol.pine_type, symbol.type_spec = kind, None
                self._var_member_type_specs_by_node[node_id] = None
            self._var_member_metadata_by_node[node_id] = (
                node, member, kind, init_str, callable_scoped)
            for members in (self._var_members, self._func_var_members.get(owner, [])):
                members[:] = [(name, kind if name == member else old, init)
                              for name, old, init in members]
        for owner, info in infos.items() if self._texts_of_calls else ():
            # What keeps a past has one type in all the copies as well.
            for node, _depth in iter_ast_nodes(info.node) if info.node is not None else ():
                symbol = self._scalar_declarations.get(id(node))
                if (symbol is None or not symbol.is_series or symbol.is_var or node.type_hint
                        or symbol.pine_type != PineType.STRING
                        or not self._reads_a_text_of_calls(node.value)):
                    continue
                found = self._kinds_in_copies(owner, info, node.value)
                if found and found.isdisjoint({None, TypeSpec.primitive("string")}):
                    symbol.pine_type, symbol.type_spec = PineType.UNKNOWN, None

    def _kinds_in_copies(self, owner: str, info, value) -> set:
        """The types that ``value`` has in the copies of the function ``owner``."""
        definition = self._func_defs.get(owner) or info.node
        declared = self._func_param_type_specs.get(owner) or ()
        scope = self._symbols.current_scope
        self._symbols.current_scope = self._operator_definition_scopes.get(
            id(definition), self._symbols.global_scope)
        found = set()
        try:
            for index in range(self._func_call_site_count.get(owner, 0)):
                specs = self._func_callsite_param_specs.get((owner, index), ())
                kinds = self._func_callsite_param_types.get((owner, index), ())
                given = [
                    declared[i] if i < len(declared) and declared[i] is not None
                    else specs[i] if i < len(specs) and specs[i] is not None
                    else self._pine_type_to_spec(kinds[i]) if i < len(kinds)
                    and kinds[i] not in (PineType.UNKNOWN, PineType.VOID, PineType.NA)
                    else None
                    for i in range(len(info.node.params))
                ]
                query = CallTypeQuery(self, dict(zip(info.node.params, given)))
                query.follow(info.node.body)
                found.add(query._value_spec(value))
        finally:
            self._symbols.current_scope = scope
        return found

    def _resolve_callable_callsite_value_specs(self, call_edges, infos):
        """Bind exact value profiles to the variants the emitter actually uses."""
        profiles = self._func_callsite_param_specs
        for owner, callee, call in call_edges:
            target = self._func_call_cs_map.get(id(call))
            if owner is None and target is not None:
                profile = self._callable_bound_param_specs_by_node.get(id(call))
                if profile is not None:
                    profiles[target] = profile
        handed_on = {call_id for _owner, _given, call_id in self._callable_edge_specs}
        open_types = set()
        # A copy waits for the call that gives it its types. What its function
        # has learned can be those of another copy, so that comes last.
        waits = True
        for _ in range(3 * len(call_edges) + 2):
            changed = False
            for owner, callee, call in call_edges:
                if owner is None or owner not in infos:
                    continue
                info = infos[owner]
                if info.node is None:
                    continue
                count = self._func_call_site_count.get(owner, 0)
                for owner_cs in range(count) if count else (None,):
                    profile = profiles.get((owner, owner_cs))
                    if profile is None:
                        if waits:
                            continue
                        profile = tuple(info.param_type_specs)
                    incoming = self._callable_edge_specs.get(
                        (owner, profile, id(call))
                    )
                    is_open = (incoming is None and (owner, owner_cs) in profiles
                               and id(call) in handed_on and callee in infos
                               and infos[callee].node is not None)
                    if is_open:
                        # This copy hands on numbers, and another one a text, an
                        # object or a collection. What the function has learned
                        # is the type of that one.
                        incoming = (None,) * len(infos[callee].node.params)
                    if incoming is None:
                        continue
                    target = self._func_call_cs_map.get(id(call))
                    if target is None:
                        callee_count = self._func_call_site_count.get(callee, 0)
                        if owner_cs is None or owner_cs >= callee_count:
                            continue
                        target = (callee, owner_cs)
                    if target not in profiles or target in open_types and not is_open:
                        profiles[target] = incoming
                        (open_types.add if is_open else open_types.discard)(target)
                        changed = True
            if not changed:
                if not waits:
                    break
                waits = False
            if self._budget is not None:
                self._budget.check(phase=Phase.ANALYZER)
        for (name, cs), profile in profiles.items():
            exact = self._callable_return_specs_by_profile.get((name, profile))
            if exact is not None:
                self._func_callsite_return_specs[(name, cs)] = exact

    # The primitive families a written call can pass an untyped parameter.
    _ARGUMENT_FAMILIES = frozenset({
        PineType.INT, PineType.FLOAT, PineType.BOOL, PineType.STRING,
        PineType.COLOR,
    })

    def _functions_copied_by_type(self, stateful, call_edges) -> set[str]:
        """The functions without a state that need more than their one body.

        One body is enough where each call hands it the types that it is
        written with; a float parameter holds a whole number too. A body that
        calls a copied function hands on its own types, so these have to be
        exact. A caller that nothing calls is named here as well: its body is
        left out, because no copy is made for what it hands on.
        """
        types = self._call_types
        whole, broken = TypeSpec.primitive("int"), TypeSpec.primitive("float")

        def one_body(name: str, exact: bool) -> bool:
            given = [set(slot) - {None} for slot in zip(*types.mixtures[name])]
            return all(
                kinds <= {single}
                or not exact and single == broken and kinds == {whole}
                for kinds, single in zip(given, types.written(name))
            )

        copied = {
            name for name, info in types.infos.items()
            if name not in stateful and not info.is_udt_method
            and not one_body(name, exact=False)
        }
        callers: dict[str, set[str]] = {}
        for owner, callee, _call in call_edges:
            if owner in types.mixtures and owner not in stateful:
                callers.setdefault(callee, set()).add(owner)
        pending = list(copied)
        while pending:
            for owner in callers.get(pending.pop(), set()) - copied:
                if owner not in types.live or not one_body(owner, exact=True):
                    copied.add(owner)
                    pending.append(owner)
        return copied

    def _number_copies_by_type(self, copied, call_edges) -> None:
        """Give each of these functions one copy for each mixture of types."""
        types = self._call_types
        self._func_call_type_indices.clear()
        for table in (
            self._func_callsite_param_types, self._func_callsite_param_specs,
            self._func_callsite_return_types, self._func_callsite_return_proof,
            self._func_callsite_return_specs,
        ):
            for key in [key for key in table if key[0] in copied]:
                del table[key]
        self._func_security_clone_only.update(copied)
        self._copies_by_type = {name: {} for name in types.live if name in copied}
        for name in self._copies_by_type:
            for mixture in list(types.mixtures[name])[:types.live[name]]:
                self._copy_for_types(name, mixture)
        for owner, callee, call in call_edges:
            copies = self._copies_by_type.get(callee)
            standing = (None, ()) if owner is None else (
                owner, next(iter(types.mixtures.get(owner, ())), None))
            if copies is None or standing not in types.inside:
                continue
            # Inside a copy, or a function with a state, the copy that writes
            # the call chooses; a body that is left out needs no choice.
            self._func_call_cs_map[id(call)] = (
                callee, copies.get(types.inside[standing].get(id(call)), 0))

    def _copy_for_types(self, name: str, mixture: tuple) -> int:
        """The number of the copy that ``name`` has for a mixture of types."""
        copies = self._copies_by_type[name]
        if mixture in copies:
            return copies[mixture]
        index = copies[mixture] = len(copies)
        self._func_call_site_count[name] = len(copies)
        self._func_callsite_param_specs[name, index] = mixture
        self._func_callsite_param_types[name, index] = [
            self._primitive_pine_type_from_spec(spec) for spec in mixture
        ]
        self._note_copy_result(name, index, mixture)
        for call_id, given in self._call_types.inside[name, mixture].items():
            callee = self._call_types.callee(call_id)
            if callee in self._copies_by_type:
                self._func_call_type_indices[name, index, call_id] = (
                    self._copy_for_types(callee, given))
        return index

    def _note_copy_result(self, name: str, index: int, mixture: tuple) -> None:
        """Keep a copy's result type where that of the definition misleads.

        The definition's is that of the first call, if it has one; without one
        a number is kept with the copy's argument types.
        """
        self._note_copy_arrays(name, index, mixture)
        result = self._call_types.follow(name, mixture)
        info = self._call_types.infos[name]
        defined = (TypeSpec.udt(info.udt_return_type) if info.udt_return_type
                   else info.return_type_spec)
        if (result is not None and result != self._call_types.settled(defined)
                and (result.kind != "primitive" or defined is not None)):
            if result == TypeSpec.primitive("int"):
                # It may be a time, which 32 bits do not hold.
                result = TypeSpec.primitive("int64")
            self._func_callsite_return_specs.setdefault((name, index), result)

    def _note_copy_arrays(self, name: str, index: int | None, mixture: tuple) -> None:
        """Keep the types of a copy's arrays where the definition's mislead,
        and the names it gives a text. ``index`` is ``None`` for the one body
        of a function without copies."""
        self._call_types.follow(name, mixture)
        self._func_callsite_array_specs[name, index] = self._call_types.arrays[name, mixture]
        self._func_callsite_texts[name, index] = self._call_types.texts[name, mixture]

    @staticmethod
    def _primitive_pine_type_from_spec(spec) -> PineType:
        if is_builtin_enum(spec):
            return BUILTIN_ENUM_STORAGE[spec.name]
        if spec is None or getattr(spec, "kind", None) != "primitive":
            return PineType.UNKNOWN
        return {
            "int": PineType.INT,
            "float": PineType.FLOAT,
            "bool": PineType.BOOL,
            "string": PineType.STRING,
            "color": PineType.COLOR,
        }.get(getattr(spec, "name", None), PineType.UNKNOWN)

    def _resolve_callable_callsite_primitive_types(
        self,
        call_edges,
        func_info_by_name,
        bound_user_call_args,
    ) -> None:
        """Reconcile per-written-call primitive types after clone closure.

        Direct UDF calls are typed during the lexical visit, but UDT methods
        and pure wrappers receive their cs identities only in the late stateful
        call-graph pass.  Propagate an enclosing variant's parameter profile
        through exact forwarded argument ASTs until every emitted history
        callable variant has its own stable primitive profile.
        """
        edge_by_call_id = {
            id(call): (owner, callee, call)
            for owner, callee, call in call_edges
        }
        # The clone pass has already reserved every written state slot.
        # Intern further signatures per slot, without growing the state
        # inventory or walking a diamond once per path.
        type_counts = dict(self._func_call_site_count)
        family_indices: dict[tuple[str, int, tuple[PineType, ...]], int] = {}
        written_indices = self._family_state_indices
        call_types = self._func_call_type_indices
        # A later request specialization can extend the written indices.
        # Rebuild the extra signatures above that new range.
        for key in written_indices:
            for table in (
                self._func_callsite_param_types, self._func_callsite_param_specs,
                self._func_callsite_return_types, self._func_callsite_return_proof,
                self._func_callsite_return_specs,
            ):
                table.pop(key, None)
        written_indices.clear()

        def declared_types(name: str, size: int) -> list[PineType]:
            specs = list(self._func_param_type_specs.get(name, ()))
            return [
                self._primitive_pine_type_from_spec(
                    specs[index] if index < len(specs) else None
                )
                for index in range(size)
            ]

        def merge_profile(
            callee: str,
            cs_idx: int,
            incoming: list[PineType],
            call,
            owner_cs: int | None = None,
            given: tuple = (),
        ) -> bool:
            info = func_info_by_name.get(callee)
            if info is None or info.node is None:
                return False
            if PineType.NA in incoming:
                incoming = self._numbers_beside_another_kind(
                    info, bound_user_call_args(callee, call), incoming)
            size = len(info.node.params)
            declared = declared_types(callee, size)
            key = (callee, cs_idx)
            current = list(
                self._func_callsite_param_types.get(
                    key, [PineType.UNKNOWN] * size
                )
            )
            while len(current) < size:
                current.append(PineType.UNKNOWN)
            candidates = tuple(
                incoming[index]
                if hint == PineType.UNKNOWN and index < len(incoming)
                else hint
                for index, hint in enumerate(declared)
            )
            changed = False
            if any(
                old != new and old in self._ARGUMENT_FAMILIES
                and new in self._ARGUMENT_FAMILIES
                for old, new in zip(current, candidates)
            ):
                owner = edge_by_call_id[id(call)][0]
                written = written_indices.get(key, cs_idx)
                family = (callee, written, candidates)
                if family not in family_indices:
                    if self._budget is not None:
                        self._budget.check(call.loc, Phase.ANALYZER)
                    extra = type_counts[callee]
                    type_counts[callee] += 1
                    family_indices[family] = extra
                    written_indices[callee, extra] = written
                    if given:
                        self._func_callsite_param_specs[callee, extra] = given
                cs_idx = family_indices[family]
                call_types[owner, owner_cs, id(call)] = cs_idx
                key = (callee, cs_idx)
                current = list(self._func_callsite_param_types.get(
                    key, [PineType.UNKNOWN] * size,
                ))
                changed = True
            for index, candidate in enumerate(candidates):
                old = current[index]
                if (old != candidate and old not in self._ARGUMENT_FAMILIES
                        and (old == PineType.UNKNOWN
                             or candidate in self._ARGUMENT_FAMILIES)):
                    current[index] = candidate
                    changed = True
            if changed or key not in self._func_callsite_param_types:
                self._func_callsite_param_types[key] = current
            return changed

        # Backfill every direct UDF/method identity assigned by the late graph
        # pass. Definition-time wrapper calls can still contain UNKNOWN params;
        # the fixed point below resolves those from their owner variant.
        for _owner, callee, call in call_edges:
            if _owner is not None:
                # Definition-time analyzer fallbacks for an expression over an
                # untyped owner parameter are not concrete facts (``y + 0``
                # historically reports FLOAT while ``y`` is still UNKNOWN).
                # The owner-variant fixed point below resolves nested calls.
                continue
            cs_info = self._func_call_cs_map.get(id(call))
            if (cs_info is None or cs_info[0] != callee
                    or callee in self._copies_by_type):
                continue
            incoming = self._callable_bound_param_types_by_node.get(
                id(call), []
            )
            merge_profile(callee, cs_info[1], incoming, call)

        def owner_profile(owner: str, owner_cs: int | None) -> list[PineType]:
            info = func_info_by_name.get(owner)
            if info is None or info.node is None:
                return []
            size = len(info.node.params)
            if owner_cs is not None:
                profile = self._func_callsite_param_types.get(
                    (owner, owner_cs)
                )
                if profile is not None:
                    return list(profile)
            declared = declared_types(owner, size)
            legacy = list(getattr(info, "param_types", ()) or ())
            return [
                declared[index]
                if declared[index] != PineType.UNKNOWN
                else (
                    legacy[index]
                    if index < len(legacy)
                    else PineType.UNKNOWN
                )
                for index in range(size)
            ]

        def target_variant(
            owner: str | None,
            owner_cs: int | None,
            callee: str,
            call,
        ) -> int | None:
            cs_info = self._func_call_cs_map.get(id(call))
            callee_count = self._func_call_site_count.get(callee, 0)
            if owner is None:
                if cs_info is not None and cs_info[0] == callee:
                    return cs_info[1]
                return None
            selected = call_types.get((owner, owner_cs, id(call)))
            if selected is not None:
                return selected
            if cs_info is not None and cs_info[0] == callee:
                # The first family uses the written call's own signature.
                return cs_info[1]
            if owner_cs is not None and callee_count > 1:
                # An inherited call follows its parent's original state slot.
                written = written_indices.get((owner, owner_cs), owner_cs)
                if written < callee_count:
                    return written
            return None

        types = self._call_types

        def full_types(name: str, cs_idx: int | None) -> tuple:
            """The argument types that one copy of a function has."""
            specs = self._func_callsite_param_specs.get((name, cs_idx), ())
            result = []
            for index, (family, single) in enumerate(
                    zip(owner_profile(name, cs_idx), types.written(name))):
                spec = types.settled(specs[index] if index < len(specs) else None)
                known = types.settled(TypeSpec.primitive(family.value))
                result.append(spec if spec is not None and spec.kind != "primitive"
                              else known or spec or single)
            return tuple(result)

        # Retain declaration identities, including unsafe locals as UNKNOWN.
        # A raw-name environment would let a shadowing declaration borrow a
        # parameter's type, or let a reassignment reuse its initializer's type.
        local_declarations = {}
        safe_local_bindings = {}
        calls_by_owner = {}
        for owner, callee, call in call_edges:
            calls_by_owner.setdefault(owner, []).append((callee, call))
        for name, info in func_info_by_name.items():
            if info.node is None:
                continue
            if self._budget is not None:
                self._budget.check(phase=Phase.ANALYZER)
            declarations = []
            counts = {}
            unsafe_names = set()
            for node, _depth in iter_ast_nodes(info.node):
                if isinstance(node, VarDecl):
                    declarations.append(node)
                    counts[node.name] = counts.get(node.name, 0) + 1
                elif isinstance(node, Assignment) and isinstance(
                    node.target, Identifier
                ):
                    unsafe_names.add(node.target.name)
                elif isinstance(node, TupleAssign):
                    unsafe_names.update(node.names)
                elif isinstance(node, ForStmt):
                    unsafe_names.add(node.var)
                elif isinstance(node, ForInStmt):
                    unsafe_names.update(node.vars or [node.var])
            declarations.sort(
                key=lambda node: (
                    (node.loc.line, node.loc.col) if node.loc else (0, 0)
                )
            )
            local_declarations[name] = declarations
            safe_local_bindings[name] = {
                (id(node), node.name)
                for node in declarations
                if counts[node.name] == 1
                and node.name not in unsafe_names
                and not node.is_var
                and not node.is_varip
            }

        def mentions_owner_parameter(value, names: set[str]) -> bool:
            if value is None:
                return False
            if isinstance(value, Identifier):
                return value.name in names
            if isinstance(value, (list, tuple)):
                return any(
                    mentions_owner_parameter(item, names) for item in value
                )
            if isinstance(value, dict):
                return any(
                    mentions_owner_parameter(item, names)
                    for item in value.values()
                )
            if not isinstance(value, ASTNode):
                return False
            return any(
                mentions_owner_parameter(child, names)
                for child in vars(value).values()
            )

        # Calls visited inside an untyped callable are initially analyzed
        # before any concrete outer call-site profile exists.  The ordinary
        # expression analyzer therefore records defaults for transformed
        # expressions (many numeric built-ins default to FLOAT).  That value
        # is not evidence about the eventual written call: discard it for
        # every nested argument that depends on an untyped owner parameter so
        # the fixed point below either derives the type from the owner variant
        # or rejects the unresolved transformation deterministically.
        for owner, callee, call in call_edges:
            if owner is None or callee in self._copies_by_type:
                continue
            owner_info = func_info_by_name.get(owner)
            callee_info = func_info_by_name.get(callee)
            if (
                owner_info is None
                or owner_info.node is None
                or callee_info is None
                or callee_info.node is None
            ):
                continue
            owner_declared = declared_types(
                owner, len(owner_info.node.params)
            )
            untyped_owner_params = {
                param
                for index, param in enumerate(owner_info.node.params)
                if owner_declared[index] == PineType.UNKNOWN
            }
            if not untyped_owner_params:
                continue
            actuals = bound_user_call_args(callee, call)
            dependent_slots = {
                index
                for index, actual in enumerate(actuals)
                if mentions_owner_parameter(actual, untyped_owner_params)
            }
            if not dependent_slots:
                continue
            callee_declared = declared_types(
                callee, len(callee_info.node.params)
            )
            owner_count = self._func_call_site_count.get(owner, 0)
            owner_variants = range(owner_count) if owner_count > 0 else (None,)
            for owner_cs in owner_variants:
                callee_cs = target_variant(owner, owner_cs, callee, call)
                if callee_cs is None:
                    continue
                key = (callee, callee_cs)
                current = list(
                    self._func_callsite_param_types.get(
                        key,
                        [PineType.UNKNOWN] * len(callee_info.node.params),
                    )
                )
                while len(current) < len(callee_info.node.params):
                    current.append(PineType.UNKNOWN)
                invalidated = False
                for index in dependent_slots:
                    if (
                        index < len(current)
                        and index < len(callee_declared)
                        and callee_declared[index] == PineType.UNKNOWN
                        and current[index] != PineType.UNKNOWN
                    ):
                        current[index] = PineType.UNKNOWN
                        invalidated = True
                if invalidated:
                    self._func_callsite_param_types[key] = current
                    self._func_callsite_return_types.pop(key, None)
                    self._func_callsite_return_proof.pop(key, None)

        def unresolved_history_parameters():
            for name, series_names in self._func_series_vars.items():
                info = func_info_by_name.get(name)
                if info is None or info.node is None:
                    continue
                count = type_counts.get(name, 0)
                declared = declared_types(name, len(info.node.params))
                for cs_idx in range(count):
                    profile = self._func_callsite_param_types.get(
                        (name, cs_idx), []
                    )
                    for index, param in enumerate(info.node.params):
                        if param not in series_names:
                            continue
                        if declared[index] != PineType.UNKNOWN:
                            continue
                        if (
                            index >= len(profile)
                            or profile[index] == PineType.UNKNOWN
                        ):
                            yield info, param, cs_idx

        # Settle the existing forwarding/return fixed point first. Accepted
        # scripts keep those exact profiles. Only a remaining history refusal
        # needs the additional declaration and variant-return proofs.
        # A type moves one call per round: in through the arguments, then back
        # out through the results.
        rounds = 64 + 2 * len(call_edges)
        remaining = rounds
        derive_missing = False
        while remaining:
            if self._budget is not None:
                self._budget.check(phase=Phase.ANALYZER)
            remaining -= 1
            changed = False
            variant_contexts = {}
            copy_types = {}
            missing_copies = {}

            def variant_context(owner, owner_cs, param_map):
                key = (owner, owner_cs)
                if key in variant_contexts:
                    return variant_contexts[key]
                if self._budget is not None:
                    self._budget.check(phase=Phase.ANALYZER)
                returns = {}
                for nested_callee, nested_call in calls_by_owner.get(owner, ()):
                    nested_cs = target_variant(
                        owner, owner_cs, nested_callee, nested_call
                    )
                    nested_info = func_info_by_name.get(nested_callee)
                    if (
                        nested_cs is None
                        or nested_info is None
                        or nested_info.node is None
                    ):
                        continue
                    nested_declared = declared_types(
                        nested_callee, len(nested_info.node.params)
                    )
                    nested_profile = self._func_callsite_param_types.get(
                        (nested_callee, nested_cs), []
                    )
                    if any(
                        declared == PineType.UNKNOWN
                        and (
                            index >= len(nested_profile)
                            or nested_profile[index] == PineType.UNKNOWN
                        )
                        for index, declared in enumerate(nested_declared)
                    ):
                        continue
                    spec = nested_info.return_type_spec
                    if (
                        nested_info.returns_tuple
                        or nested_info.udt_return_type is not None
                        or (spec is not None and spec.kind != "primitive")
                    ):
                        continue
                    result = self._func_callsite_return_proof.get(
                        (nested_callee, nested_cs), PineType.UNKNOWN
                    )
                    if result in self._ARGUMENT_FAMILIES:
                        returns[id(nested_call)] = result
                locals_map = {
                    (id(declaration), declaration.name): PineType.UNKNOWN
                    for declaration in local_declarations.get(owner, ())
                }
                for declaration in local_declarations.get(owner, ()):
                    binding = (id(declaration), declaration.name)
                    if binding not in safe_local_bindings[owner]:
                        continue
                    inferred = self._callsite_primitive_expr_type(
                        declaration.value, param_map,
                        local_types=locals_map, call_return_types=returns,
                    )
                    if inferred not in self._ARGUMENT_FAMILIES:
                        continue
                    if declaration.type_hint:
                        inferred = self._primitive_pine_type_from_spec(
                            self._type_spec_from_hint(declaration.type_hint)
                        )
                    locals_map[binding] = inferred
                variant_contexts[key] = (locals_map, returns)
                return locals_map, returns

            def handed_on(owner, owner_cs, call):
                """The argument types that a copy of ``owner`` gives a call."""
                key = (owner, owner_cs)
                if key not in copy_types:
                    copy_types[key] = full_types(owner, owner_cs)
                    types.follow(owner, copy_types[key])
                return types.inside[owner, copy_types[key]].get(id(call))

            for owner, callee, call in call_edges:
                if owner is None or owner in self._copies_by_type:
                    continue
                owner_count = type_counts.get(owner, 0)
                owner_variants = (
                    range(owner_count) if owner_count > 0 else (None,)
                )
                owner_info = func_info_by_name.get(owner)
                if owner_info is None or owner_info.node is None:
                    continue
                copies = self._copies_by_type.get(callee)
                if copies is not None:
                    # The copy of the caller chooses the copy it calls.
                    for owner_cs in range(owner_count):
                        if (owner, owner_cs) not in self._func_callsite_param_types:
                            continue
                        given = handed_on(owner, owner_cs, call)
                        slot = (owner, owner_cs, id(call))
                        if given is not None and given not in copies:
                            missing_copies[callee, given] = None
                        elif given is not None and call_types.get(slot) != copies[given]:
                            call_types[slot] = copies[given]
                            changed = True
                    continue
                actuals = bound_user_call_args(callee, call)
                recorded = self._callable_bound_param_types_by_node.get(
                    id(call), []
                )
                callee_info = func_info_by_name.get(callee)
                callee_params = (
                    callee_info.node.params
                    if callee_info is not None and callee_info.node is not None
                    else ()
                )
                callee_series = self._func_series_vars.get(callee, ())
                for owner_cs in owner_variants:
                    callee_cs = target_variant(
                        owner, owner_cs, callee, call
                    )
                    if callee_cs is None:
                        continue
                    given = (() if callee_info is None or callee_info.is_udt_method
                             else handed_on(owner, owner_cs, call) or ())
                    profile = owner_profile(owner, owner_cs)
                    param_map = {
                        name: (
                            profile[index]
                            if index < len(profile)
                            else PineType.UNKNOWN
                        )
                        for index, name in enumerate(owner_info.node.params)
                    }
                    incoming: list[PineType] = []
                    owner_param_names = set(owner_info.node.params)
                    value_profile = self._func_callsite_param_specs.get(
                        (owner, owner_cs), tuple(owner_info.param_type_specs),
                    )
                    collection_actuals = (
                        self._callable_edge_specs.get((owner, value_profile, id(call)), ())
                        if any(spec is not None and spec.kind != "primitive"
                               for spec in value_profile)
                        else ()
                    )
                    for index, actual in enumerate(actuals):
                        inferred = self._callsite_primitive_expr_type(
                            actual, param_map
                        )
                        if inferred == PineType.UNKNOWN and index < len(collection_actuals):
                            exact = self._primitive_pine_type_from_spec(collection_actuals[index])
                            if exact in (PineType.INT, PineType.FLOAT):
                                inferred = exact
                        if (
                            inferred == PineType.UNKNOWN
                            and index < min(len(given), len(callee_params))
                            and callee_params[index] not in callee_series
                        ):
                            exact = self._primitive_pine_type_from_spec(given[index])
                            # A whole number may stay in a float parameter.
                            if (exact != PineType.INT or index >= len(recorded)
                                    or recorded[index] != PineType.FLOAT):
                                inferred = exact
                        if (
                            inferred == PineType.UNKNOWN
                            and not mentions_owner_parameter(
                                actual, owner_param_names
                            )
                            and index < len(recorded)
                        ):
                            inferred = recorded[index]
                        if derive_missing and inferred == PineType.UNKNOWN:
                            # Enrich only missing facts. Existing lexical
                            # profiles keep the C++ of accepted scripts.
                            locals_map, returns = variant_context(
                                owner, owner_cs, param_map
                            )
                            inferred = self._callsite_primitive_expr_type(
                                actual, param_map,
                                local_types=locals_map,
                                call_return_types=returns,
                            )
                        incoming.append(inferred)
                    if merge_profile(
                            callee, callee_cs, incoming, call, owner_cs, given):
                        changed = True
                    if id(call) in self._func_inherited_call_nodes:
                        # A fresh parent has no active state index at emission.
                        # Retain the inherited signature for its nested call.
                        call_types.setdefault((owner, owner_cs, id(call)), callee_cs)

            # Recompute each variant's primitive return and its body proof.
            # A nested call contributes its result only when the callee's body
            # proves it; direct terminal wrappers inherit that proof.
            for key, profile in list(
                self._func_callsite_param_types.items()
            ):
                name, cs_idx = key
                info = func_info_by_name.get(name)
                if info is None or info.node is None:
                    continue
                ret = self._callsite_callable_return_type(
                    info.node, list(profile), info.return_type
                )
                proof = self._callsite_callable_return_inferred(
                    info.node, list(profile), call_return_types={},
                )
                terminal = self._direct_terminal_return_expr(info.node)
                if isinstance(terminal, FuncCall):
                    edge = edge_by_call_id.get(id(terminal))
                    if edge is not None:
                        _, terminal_callee, terminal_call = edge
                        terminal_cs = target_variant(
                            name, cs_idx, terminal_callee, terminal_call
                        )
                        if terminal_cs is not None:
                            nested_ret = self._func_callsite_return_types.get(
                                (terminal_callee, terminal_cs),
                                PineType.UNKNOWN,
                            )
                            if nested_ret != PineType.UNKNOWN:
                                ret = nested_ret
                            proof = self._func_callsite_return_proof.get(
                                (terminal_callee, terminal_cs),
                                PineType.UNKNOWN,
                            )
                exact = self._primitive_pine_type_from_spec(
                    types.follow(name, full_types(name, cs_idx)))
                # A whole number may be given back as a float.
                if (exact in self._ARGUMENT_FAMILIES and ret != PineType.VOID
                        and (exact != PineType.INT or ret != PineType.FLOAT)):
                    ret = exact
                if self._func_callsite_return_types.get(key) != ret:
                    self._func_callsite_return_types[key] = ret
                    changed = True
                if self._func_callsite_return_proof.get(key) != proof:
                    self._func_callsite_return_proof[key] = proof
                    changed = True
            if not changed:
                if missing_copies:
                    for name, given in missing_copies:
                        self._copy_for_types(name, given)
                    remaining = rounds
                    continue
                if (
                    derive_missing
                    or next(unresolved_history_parameters(), None) is None
                ):
                    break
                derive_missing = True
                remaining = rounds
        for name, cs_idx in list(self._func_callsite_param_types):
            if name in types.infos and name not in self._copies_by_type:
                self._note_copy_result(name, cs_idx, full_types(name, cs_idx))
        for name in types.infos:
            if not self._func_call_site_count.get(name):
                self._note_copy_arrays(name, None, types.written(name))

        # A live untyped history parameter without a variant type cannot be
        # emitted faithfully. Reject it rather than falling back to the first
        # call's global FuncInfo type and reintroducing source-order coercion.
        for info, param, cs_idx in unresolved_history_parameters():
            self._error(
                "Cannot infer the per-callsite primitive type of "
                f"history parameter '{param}' in callable '{info.name}' "
                f"variant cs{cs_idx}; declare its type explicitly.",
                info.node.loc,
            )

    def _resolve_request_tickers(self) -> None:
        """Resolve each request's symbol and the candles its written id can select."""
        if not self._security_calls:
            return

        def binding(ref):
            decl = self._identifier_binding_nodes.get(id(ref))
            if isinstance(decl, VarDecl):
                return decl.value
            if decl is None:
                return self._global_expr_map.get(ref.name)

        # The candles each written id asks for: other than the chart's own only
        # in a script that builds a Heikin-Ashi id.
        index = (ScriptIndex(self._ast, self._method_call_bindings)
                 if builds_heikinashi_id(self._ast) else None)
        written_ids = {} if index is None else {
            id(_request_payload(request)): _request_args(request)[0]
            for requests in index.requests.values() for request in requests}

        for sec in self._security_calls:
            written = written_ids.get(id(sec.expression), sec.symbol)
            if index is not None:
                sec.candles = (index.candles(written), index.candles(written, HEIKINASHI_CANDLES))
            sec.heikinashi = sec.candles[0] == HEIKINASHI_CANDLES
            sec.candles_chosen = len(sec.candles[0]) > 1
            if not (sec.is_lower_tf_array or sec.opened):
                sec.symbol = resolve_ticker(sec.symbol, binding).symbol

    def _is_static_expression(self, node: ASTNode | None) -> bool:
        if node is None:
            return True

        if isinstance(node, (NumberLiteral, StringLiteral, BoolLiteral, NaLiteral, ColorLiteral)):
            return True

        if isinstance(node, Identifier):
            sym = self._identifier_symbol(node)
            if sym is None:
                return False
            if getattr(sym, "_pf_builtin_condition_type", None) is not None:
                return sym.name in BAR_FIELDS or sym.name in ("time", "time_close")
            # Input and enum declarations carry is_const. Other bindings
            # carry the static proof of their own initializer or last write.
            return sym.is_const or getattr(sym, "is_static_series", False)

        if isinstance(node, MemberAccess):
            return self._is_static_expression(node.object)

        if isinstance(node, BinOp):
            return self._is_static_expression(node.left) and self._is_static_expression(node.right)

        if isinstance(node, UnaryOp):
            return self._is_static_expression(node.operand)

        if isinstance(node, Ternary):
            return (self._is_static_expression(node.condition) and
                    self._is_static_expression(node.true_val) and
                    self._is_static_expression(node.false_val))

        if isinstance(node, Subscript):
            return self._is_static_expression(node.object) and self._is_static_expression(node.index)

        if isinstance(node, TupleLiteral):
            return all(self._is_static_expression(elem) for elem in node.elements)

        if isinstance(node, FuncCall):
            if isinstance(node.callee, MemberAccess) and isinstance(node.callee.object, Identifier):
                owner = node.callee.object
                ns = ValueBindings.namespace_name(owner, symbol=self._identifier_symbol(owner))
                if ns in ("math", "str", "color"):
                    # Every supplied operand must be static, independent of slot order.
                    return all(self._is_static_expression(arg)
                               for arg in (*node.args, *node.kwargs.values()))
            return False

        return False

    def _get_target_base_name(self, target: ASTNode) -> str | None:
        if isinstance(target, Identifier):
            return target.name
        if isinstance(target, MemberAccess):
            return self._get_target_base_name(target.object)
        if isinstance(target, Subscript):
            return self._get_target_base_name(target.object)
        return None

    # ------------------------------------------------------------------
    # Visitor dispatch
    # ------------------------------------------------------------------

    def _visit(self, node: ASTNode | None) -> PineType:
        """Dispatch to the appropriate visitor and return the inferred type."""
        if node is None:
            return PineType.VOID
        if self._budget is not None:
            self._budget_visit_count += 1
            if self._budget_visit_count % 128 == 0:
                self._budget.check(node.loc, Phase.ANALYZER)

        method_name = f"_visit_{type(node).__name__}"
        # Convert CamelCase to snake_case for method lookup
        visitor = getattr(self, method_name, None)
        if visitor is not None:
            result = visitor(node)
            if isinstance(node, FuncCall):
                self._check_nonnegative_literal_argument(node)
                self._check_bool_elements(node)
                self._check_element_types(node)
                self._check_builtin_enum_arguments(node)
                self._check_argument_kinds(node)
            return result

        # Fallback: try generic visit
        return PineType.VOID

    # ------------------------------------------------------------------
    # Top-level visitors
    # ------------------------------------------------------------------

    def _visit_Program(self, node: Program) -> PineType:
        for stmt in node.body:
            prev_top = self._current_top_level_stmt
            self._current_top_level_stmt = stmt
            self._visit(stmt)
            self._current_top_level_stmt = prev_top
        return PineType.VOID

    def _visit_StrategyDecl(self, node: StrategyDecl) -> PineType:
        # Capture the visible declarations now. The header resolver owns the
        # constant checks and diagnostics after the program has been visited.
        for read, _ in iter_ast_nodes(node):
            if isinstance(read, Identifier):
                self._record_identifier_binding(read, self._symbols.resolve(read.name))
        return PineType.VOID

    def _visit_ImportStmt(self, node: ImportStmt) -> PineType:
        # Imported here: the support checker imports the analyzer package.
        from ..support_checker import (
            import_is_builtin_namespace_no_op,
            import_refusal,
            import_refusal_hint,
        )
        if import_is_builtin_namespace_no_op(self._ast, node):
            return PineType.VOID
        loc = node.loc or SourceLocation(file=self._filename, line=1, col=1, end_col=1)
        diag = Diagnostic(
            level=Level.ERROR,
            phase=Phase.ANALYZER,
            location=loc,
            message=import_refusal(node),
            hint=import_refusal_hint(node),
        )
        raise CompileError([diag])

    # ------------------------------------------------------------------
    # Declaration / assignment visitors
    # ------------------------------------------------------------------

    def _udt_name_from_ctor(self, value: ASTNode) -> str | None:
        """If value is ``TypeName.new(...)`` for a user-defined type OR a
        drawing handle (``label.new``/``line.new``/``box.new``/``linefill.new``),
        return the type name."""
        if not isinstance(value, FuncCall):
            return None
        cal = value.callee
        if not isinstance(cal, MemberAccess) or not isinstance(cal.object, Identifier):
            return None
        if cal.member != "new":
            return None
        owner = ValueBindings.namespace_name(
            cal.object, symbol=self._identifier_symbol(cal.object))
        if owner is None:
            return None
        # Drawing-objects-as-data: label.new(...)/line.new(...)/... return a
        # handle of the self-type. These are not in _udt_fields (they are not
        # user UDTs) but must still be recognised so a function whose body ends
        # in label.new(...) emits a ``Label`` (not ``double``) return type.
        from .types import _DRAWING_TYPE_NAMES
        if owner in _DRAWING_TYPE_NAMES:
            return owner
        if owner not in self._udt_fields:
            return None
        return owner

    def _func_terminal_drawing_type(self, func_node: FuncDef) -> str | None:
        """Resolve the drawing-handle / UDT type of a function's terminal
        (return) expression for cases the direct ``_udt_name_from_ctor`` on the
        last statement misses:

          - the last statement is an ``IfStmt`` whose terminal branch yields a
            drawing/UDT constructor (``makeEventLabel`` => ``if cond\\n
            label.new(...)``); and
          - the last statement is a bare ``Identifier`` bound to a
            drawing-handle local (``setTradeLine`` => ``line result = ...`` then
            a trailing ``result``).

        Returns the drawing/UDT type name, or ``None``. Without this a function
        that returns a ``line``/``label`` handle this way is mis-typed
        ``double`` and clang rejects ``no viable conversion from Line to
        double``.
        """
        from .types import _DRAWING_TYPE_NAMES

        body = func_node.body
        if not body:
            return None

        # Build a source-ordered lexical binding map.  ``None`` is an explicit
        # non-drawing tombstone: it prevents a same-named drawing declaration
        # from a nested or earlier block from poisoning a later scalar return.
        bindings: dict[str, str | None] = {}
        param_hints = (func_node.annotations or {}).get("param_type_hints", [])
        for i, p in enumerate(func_node.params):
            hint = param_hints[i] if i < len(param_hints) else None
            bindings[p] = hint if self._names_drawing(hint) else None

        def _decl_drawing_type(stmt: VarDecl) -> str | None:
            if self._names_drawing(stmt.type_hint):
                return stmt.type_hint
            direct = self._udt_name_from_ctor(stmt.value)
            if direct in _DRAWING_TYPE_NAMES:
                return direct
            exact = self._var_member_type_specs_by_node.get(id(stmt))
            if (exact is not None
                    and exact.kind == "udt"
                    and exact.name in _DRAWING_TYPE_NAMES):
                return exact.name
            spec = self._type_spec_from_expr(stmt.value)
            if (spec is not None
                    and spec.kind == "udt"
                    and spec.name in _DRAWING_TYPE_NAMES):
                return spec.name
            return None

        def _scan_direct_prefix(
            stmts: list[ASTNode],
            env: dict[str, str | None],
        ) -> None:
            # Declarations inside nested control-flow bodies never leak into
            # this lexical environment.  Their own branch environment is
            # created only when that control node is the terminal expression.
            for stmt in stmts:
                if isinstance(stmt, VarDecl):
                    env[stmt.name] = _decl_drawing_type(stmt)
                elif isinstance(stmt, TupleAssign):
                    for name in stmt.names:
                        env[name] = None

        terminal_na = object()

        def _resolve_terminal(
            stmt: ASTNode,
            env: dict[str, str | None],
        ) -> str | None | object:
            if isinstance(stmt, ExprStmt):
                return _resolve_terminal(stmt.expr, env)
            if (isinstance(stmt, NaLiteral)
                    or (isinstance(stmt, Identifier)
                        and stmt.name == "na")):
                return terminal_na
            if isinstance(stmt, IfStmt):
                branch_results: list[str | None | object] = []
                for branch in (stmt.body, stmt.else_body):
                    if not branch:
                        continue  # implicit na arm inherits the drawing type
                    branch_env = dict(env)
                    _scan_direct_prefix(branch[:-1], branch_env)
                    branch_results.append(
                        _resolve_terminal(branch[-1], branch_env)
                    )
                concrete = [
                    item for item in branch_results if item is not terminal_na
                ]
                if not concrete:
                    return terminal_na
                first = concrete[0]
                return (
                    first
                    if all(item == first for item in concrete)
                    else None
                )
            if isinstance(stmt, SwitchStmt):
                branch_results: list[str | None | object] = []
                for _case_expr, branch in stmt.cases:
                    if not branch:
                        continue
                    branch_env = dict(env)
                    _scan_direct_prefix(branch[:-1], branch_env)
                    branch_results.append(
                        _resolve_terminal(branch[-1], branch_env)
                    )
                if stmt.default_body:
                    branch_env = dict(env)
                    _scan_direct_prefix(stmt.default_body[:-1], branch_env)
                    branch_results.append(
                        _resolve_terminal(stmt.default_body[-1], branch_env)
                    )
                concrete = [
                    item for item in branch_results if item is not terminal_na
                ]
                if not concrete:
                    return terminal_na
                first = concrete[0]
                return (
                    first
                    if all(item == first for item in concrete)
                    else None
                )
            if isinstance(stmt, VarDecl):
                return _decl_drawing_type(stmt)
            if isinstance(stmt, Identifier):
                return env.get(stmt.name)
            direct = self._udt_name_from_ctor(stmt)
            if direct in _DRAWING_TYPE_NAMES:
                return direct
            spec = self._type_spec_from_expr(stmt)
            if (spec is not None
                    and spec.kind == "udt"
                    and spec.name in _DRAWING_TYPE_NAMES):
                return spec.name
            return None

        _scan_direct_prefix(body[:-1], bindings)
        resolved = _resolve_terminal(body[-1], bindings)
        return resolved if isinstance(resolved, str) else None

    def _record_collection_type(
        self,
        name: str,
        spec: TypeSpec,
        *,
        symbol_scope: str | None = None,
        decl: ASTNode | None = None,
    ) -> None:
        """Only a script binding can update the script's type table.

        A reassignment inside a function follows the scope of its target.
        Local objects keep their type on the symbol and in callable_name_types.
        Like a scalar, an object hides an outer collection in its own block.
        ``decl`` is given where the name is declared.
        """
        collection = spec if spec.kind in {"array", "map", "matrix"} else None
        if not self._collection_scope_stack or symbol_scope == "global":
            self._collection_types[name] = spec
            if decl is not None and collection is not None:
                self._script_collections[id(decl), name] = collection
            return

        owner = self._collection_scope_stack[-1]
        if self._block_node_stack:
            owner_id = id(self._block_node_stack[-1])
            self._block_collection_owners[owner_id] = owner
            self._block_collection_types.setdefault(owner_id, {})[name] = collection
        elif collection is not None:
            self._func_collection_types.setdefault(owner, {})[name] = collection

    def _only_na(self, expr: ASTNode | None, choices: bool = False) -> NaLiteral | None:
        """The first written ``na`` of a value that is nothing else: the word
        itself, or an ``if`` or a ``switch`` whose every arm ends in one.
        ``c ? na : na`` is an int on TradingView: it counts only with
        ``choices``."""
        if isinstance(expr, NaLiteral):
            return expr if self._is_source_form(expr) else None
        if isinstance(expr, Ternary) and choices:
            arms = [expr.true_val, expr.false_val]
        elif isinstance(expr, (IfStmt, SwitchStmt)):
            bodies = ([expr.body, expr.else_body] if isinstance(expr, IfStmt)
                      else [*(body for _, body in expr.cases), expr.default_body])
            arms = [self._selection_terminal_expr(body) for body in bodies if body]
        else:
            return None
        first = None
        for arm in arms:
            token = self._only_na(arm, choices)
            if token is None:
                return None
            first = first or token
        return first

    def _is_missing(self, value: ASTNode | None) -> bool:
        """Whether a value can only be ``na``, which no bool takes."""
        return self._only_na(value, choices=True) is not None

    def _check_result_type(self, definition: FuncDef) -> None:
        """A function whose last value is ``na`` needs a type for it."""
        from ..function_overloads import _written_name

        value = self._selection_terminal_expr(definition.body)
        if (isinstance(value, NaLiteral) and self._is_source_form(value)
                and self._is_source_form(definition)):
            name = _written_name(definition)
            self._error(
                f'The "{name}()" function cannot return "na" values '
                "without specified types.",
                value.loc,
            )

    def _refuse_untyped_na(
        self, declaration: VarDecl | TupleAssign, location: SourceLocation | None,
    ) -> None:
        """A name the script declares without a type cannot start as ``na``. A
        line made for a request can: it only names what the request asks for."""
        if REQUESTED_LINE_ANNOTATION not in (declaration.annotations or {}):
            self._error(
                "Value with NA type cannot be assigned to a variable that was "
                "defined without type keyword.",
                location,
            )

    def _bool_na_error(self, location: SourceLocation | None) -> None:
        self._error(
            "Invalid bool value: a bool cannot be na in Pine v6.",
            location,
        )

    def _check_bool_na_parameters(
        self, definition: FuncDef | MethodDef, values: list[ASTNode | None],
    ) -> None:
        """Check only explicitly bool parameters, after argument binding."""
        if not self._is_source_form(definition):
            return
        hints = (definition.annotations or {}).get("param_type_hints", ())
        for hint, value in zip(hints, values):
            if hint == "bool" and self._is_missing(value):
                self._bool_na_error(expr_start(value).loc or value.loc)

    def _check_untyped_na_arguments(
        self, definition: FuncDef, values: list[ASTNode | None], call: FuncCall,
    ) -> None:
        """A parameter without a type takes it from the call, and ``na`` has none."""
        from ..function_overloads import _written_name

        if not self._is_source_form(definition):
            return
        notes = definition.annotations or {}
        for parameter, hint, default, value in zip(
                definition.params, notes.get("param_type_hints", ()),
                notes.get("param_defaults", ()), values):
            if hint is None and default is None and self._only_na(value) is not None:
                name = _written_name(definition)
                self._error(
                    f'Cannot call "{name}" with "na" as a value for a non-typified '
                    f'argument. The argument "{parameter}" should be explicitly typified.',
                    expr_start(call).loc or call.loc,
                )

    _STRING_RETURNING_STR_FUNCTIONS = frozenset({
        "tostring", "format", "format_time", "lower", "upper", "replace",
        "replace_all", "substring", "trim", "repeat",
    })

    def _is_certainly_string(self, node: ASTNode) -> bool:
        """A string literal, a str.* call that returns a string, or a variable
        declared string (or initialized by one). The analyzer's inferred types
        are not proof enough to refuse a script on."""
        if isinstance(node, StringLiteral):
            return True
        if (isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
                and isinstance(node.callee.object, Identifier)
                and node.callee.object.name == "str"):
            return node.callee.member in self._STRING_RETURNING_STR_FUNCTIONS
        if isinstance(node, Identifier):
            symbol = self._symbols.resolve(node.name)
            return symbol is not None and getattr(symbol, "_pf_certain_string", False)
        return False

    def _check_na_source_not_string(self, node: FuncCall) -> None:
        """nz and fixnan take a numeric, bool or color source; v6 refuses a string."""
        if (not node.args or not isinstance(node.callee, Identifier)
                or not self._is_source_form(node)):
            return
        certain_type = self._certain_scalar_type(node.args[0])
        if certain_type == PineType.BOOL:
            self._error(
                f"Cannot call '{node.callee.name}' with a bool argument: "
                "its source must be a numeric or color series.",
                node.args[0].loc,
            )
            return
        if not self._is_certainly_string(node.args[0]):
            return
        self._error(
            f"Cannot call '{node.callee.name}' with a string argument: "
            "its source must be a numeric, bool or color series.",
            node.args[0].loc,
        )

    @staticmethod
    def _is_certainly_color(node: ASTNode) -> bool:
        """A color literal, a ``color.*`` constant or a ``color.new`` /
        ``color.rgb`` / ``color.from_gradient`` call."""
        if isinstance(node, ColorLiteral):
            return True
        if isinstance(node, MemberAccess):
            return ValueBindings.namespace_name(node.object) == "color"
        if isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess):
            callee = node.callee
            return (isinstance(callee.object, Identifier) and callee.object.name == "color"
                    and callee.member in ("new", "rgb", "from_gradient"))
        return False

    def _check_reserved_definition_name(
        self, node: MethodDef,
    ) -> None:
        # Pine keeps the word "text" for itself. The name of any other
        # namespace may name a method, as on TradingView: a call finds its
        # method by the receiver's type, and the namespace keeps its own.
        if node.name == "text" and self._is_source_form(node):
            self._error(
                f'"{node.name}" cannot be used as a variable or function name.',
                node.loc,
            )

    def _check_na_bool_argument(self, node: FuncCall) -> None:
        """The na() predicate cannot receive a proven bool in v6."""
        if not node.args or not self._is_source_form(node):
            return
        if self._certain_scalar_type(node.args[0]) != PineType.BOOL:
            return
        self._error(
            "Cannot call 'na' with a bool argument: "
            "Pine v6 bool values cannot be na.",
            node.args[0].loc,
        )

    def _check_bool_elements(self, node: FuncCall) -> None:
        """A bool collection cannot start with or store ``na``."""
        from ..codegen.tables import MATRIX_METHOD_KWARGS

        callee = node.callee
        if not isinstance(callee, MemberAccess) or not self._is_source_form(node):
            return
        owner, member = callee.object, callee.member
        namespace = ValueBindings.namespace_name(owner)
        if namespace == "array" and member == "new":
            slot, spec = "initial_value", self._type_spec_from_expr(node)
            names, arguments = sigs.ARRAY_NEW_PARAMETERS, node.args
        elif member in {"push", "set", "put"}:
            arguments = (node.args if namespace in ("array", "matrix", "map")
                         else [owner, *node.args])
            slot, spec = "value", self._type_spec_from_expr(
                arguments[0] if arguments else node.kwargs.get("id"))
            if spec is None or (
                    f"{method_receiver_type_name(spec)}.{member}" in self._method_signatures):
                return  # Not a collection, or a method defined by the script.
            names = {
                "array": sigs.ARRAY_METHOD_PARAMETERS.get(member, ()),
                "matrix": ("id", *MATRIX_METHOD_KWARGS.get(member, ())),
                "map": sigs.MAP_FUNCTIONS["put"].param_names if member == "put" else (),
            }.get(spec.kind, ())
        else:
            return
        if spec is None or slot not in names:
            return
        value = {**dict(zip(names, arguments)), **node.kwargs}.get(slot)
        element = spec.value if spec.kind == "map" else spec.element
        if element != TypeSpec.primitive("bool") or self._only_na(value) is None:
            return
        if spec.kind == "map" or slot == "initial_value":
            self._bool_na_error(value.loc)
        self._error(
            f"Cannot store a value of the 'na' type in {spec.kind}<bool>.",
            value.loc,
        )

    def _element_call(
        self, node: FuncCall, parameter_types=None,
    ) -> tuple[TypeSpec, dict[str, ASTNode]] | None:
        """The type of the array, the matrix or the map that a built-in call
        makes or, as one of ``_ELEMENT_CALLS``, works on, and the call's
        arguments by the names of their parameters. None for any other call,
        and where the type is not proven."""
        from ..codegen.tables import _COLLECTION_PARAMETERS

        owner, member = node.callee.object, node.callee.member
        namespace = ValueBindings.namespace_name(owner)
        if namespace not in (None, *_ELEMENT_CALLS):
            return None
        arguments = [owner, *node.args] if namespace is None else node.args
        if namespace is not None and member.startswith("new"):
            # The script writes the type of a new collection in the call itself.
            spec = self._type_spec_from_expr(node)
        elif any(member in calls for calls in _ELEMENT_CALLS.values()):
            receiver = arguments[0] if arguments else node.kwargs.get("id", node.kwargs.get("id1"))
            spec = (None if receiver is None
                    else self._operator_operand_type(receiver, parameter_types))
            if spec is None or member not in _ELEMENT_CALLS.get(spec.kind, ()):
                return None  # An array's get() is no map's.
            # The proof can walk through every line that the value comes from.
            spec = self._proven_operand_type(receiver, parameter_types)
        else:
            return None
        # A list whose numbers are ints or floats can have the method of either.
        type_name = method_receiver_type_name(spec) or ""
        if (spec is None or spec.kind not in _ELEMENT_CALLS
                or namespace is None and any(
                    f"{type_name.replace('<number>', kind)}.{member}" in self._method_signatures
                    for kind in ("<int>", "<float>"))):
            return None  # Not a collection, or a method defined by the script.
        names = _COLLECTION_PARAMETERS[spec.kind].get(member, ())
        return spec, {**dict(zip(names, arguments)), **node.kwargs}

    def _check_element_types(self, node: FuncCall, parameter_types=None) -> None:
        """Hold what a call stores in an array, a matrix or a map, or looks for
        there, against the type of its elements and of a map's keys.
        ``parameter_types`` holds the types that a call of the function around
        ``node`` gives to its parameters and locals."""
        from ..diagnostic_codes import render_diagnostic

        callee = node.callee
        if not isinstance(callee, MemberAccess) or not self._is_source_form(node):
            return
        found = self._element_call(node, parameter_types)
        if found is None:
            return
        spec, given = found
        element = spec.value if spec.kind == "map" else spec.element
        elements = {"value": element, "initial_value": element, "key": spec.key}
        function_name = f"{spec.kind}.{callee.member}"
        for name, value in given.items():
            if name in elements:
                if not self._is_missing(value):
                    self._check_nominal_slot(
                        value, elements[name], f"argument '{name}' of '{function_name}'",
                        parameter_types, place="element", argument_of=(function_name, name),
                    )
                continue
            # An array can also stand where the number of its row could stand.
            other = (self._proven_operand_type(value, parameter_types)
                     if name in ("id2", "array_id", "row", "column") else None)
            known = self._without_unknown_types(other)
            if known is not None and refuses_elements(self._without_unknown_types(spec), known):
                message, hint = render_diagnostic("PF-E2115", {
                    "function_name": function_name,
                    "second_type": public_type_name(other),
                    "first_type": public_type_name(spec),
                })
                self._error(message, expr_start(value).loc or value.loc, hint)

    def _check_silent_values(self) -> None:
        """Refuse or name what the C++ leaves out or holds as zero (``silent_values``)."""
        from ..diagnostic_codes import render_diagnostic

        for code, args, loc in silent_values(
                self._ast, self._value_bindings.declaration_bindings, self._func_defs,
                self._udt_fields, self._parameter_qualifiers.builtin_name):
            tell = self._error if code.startswith("PF-E") else self._warn
            tell(render_diagnostic(code, args)[0], loc)

    def _refuse_lost_requests(self, trace: ASTNode) -> None:
        """Refuse a request in a ``@pf-trace`` comment that has no value there.

        Only a call that the visit above has seen sets up a request in it
        (``_request_kinds``), and recorded data goes to the script's own lines
        alone. ``request.currency_rate`` needs neither."""
        from ..diagnostic_codes import render_diagnostic
        from ..external_requests import ABSENT_REQUEST_FUNCS, NO_DATA_REQUEST_FUNCS

        for node, _depth in iter_ast_nodes(trace):
            callee = node.callee if isinstance(node, FuncCall) else None
            if not (isinstance(callee, MemberAccess) and isinstance(callee.object, Identifier)
                    and ValueBindings.namespace_name(
                        callee.object, symbol=self._identifier_symbol(callee.object)) == "request"):
                continue
            if (callee.member in NO_DATA_REQUEST_FUNCS | ABSENT_REQUEST_FUNCS
                    or callee.member in ("security", "security_lower_tf")
                    and id(node) not in self._request_kinds):
                message, hint = render_diagnostic("PF-E3135", {})
                self._error(message, name_span(node).loc, hint)

    def _check_udt_constructor_bool_na(self, node: FuncCall) -> None:
        """A user-defined bool field cannot be initialized with na."""
        if not self._is_source_form(node):
            return
        callee = node.callee
        if not (
            isinstance(callee, MemberAccess)
            and isinstance(callee.object, Identifier)
            and callee.member == "new"
        ):
            return
        udt_name = callee.object.name
        # A field of an own enum or a table has no kind here, but it has a place.
        for index, (field_name, field_spec) in enumerate(self._udt_slots(udt_name)):
            if field_spec != TypeSpec.primitive("bool"):
                continue
            value = (
                node.args[index] if len(node.args) > index
                else node.kwargs.get(field_name)
            )
            if self._is_missing(value):
                self._error(
                    f"Cannot call '{udt_name}.new' with a bare na value "
                    f"for bool field '{field_name}'.",
                    expr_start(value).loc or value.loc,
                )

    def _record_parameter_default_scalar_types(
        self, definition: FuncDef | MethodDef,
    ) -> None:
        """Keep default type proofs in the declaration's lexical scope."""
        self._parameter_default_scalar_types[id(definition)] = {
            id(value): self._certain_scalar_type(value)
            for value in (definition.annotations or {}).get("param_defaults", ())
            if value is not None
        }
        for name, spec, value in zip(
            definition.params, self._param_type_specs_from_def(definition),
            (definition.annotations or {}).get("param_defaults", ()),
        ):
            self._check_nominal_slot(value, spec, f"default of parameter '{name}'")

    def _check_typed_parameter_mismatches(
        self,
        definition: FuncDef | MethodDef,
        values: list[ASTNode | None],
        function_name: str,
    ) -> None:
        """Check proven qualifier and base-type mismatches after binding."""
        from ..function_overloads import _written_name

        if (not self._is_source_form(definition)
                or (self._enclosing_func_names
                    and not self._is_source_form(self._current_top_level_stmt))):
            return
        if (function_name in self._overloaded_func_names
                or (definition.annotations or {}).get("scalar_overload_fallback")):
            # An unresolved overload keeps its established lookup; checking
            # only that declaration would discard the other candidates.
            return
        self._parameter_qualifiers.check(definition, values, function_name)
        specs = self._param_type_specs_from_def(definition)
        # A default needs a float proof in both scopes; a declaration proof
        # only limits the existing refusal.
        default_types = self._parameter_default_scalar_types.get(id(definition), {})
        for index, (name, spec, value) in enumerate(zip(definition.params, specs, values)):
            if value is None or spec is None:
                continue
            context = f"parameter '{name}' of '{function_name}'"
            self._check_nominal_slot(value, spec, context, enums_only=True)
            if id(value) in default_types:
                gives_float = (
                    default_types[id(value)] == self._certain_scalar_type(value) == PineType.FLOAT
                    and not has_mean_of_ints(value, self._loop_type_sources,
                                             self._value_bindings.declaration_bindings))
            else:
                # A quotient of two ints is an int, whatever it holds.
                number = self._number_type(value)
                if number is None and self._certain_scalar_type(value) == PineType.FLOAT:
                    # In math.abs(v) a parameter without a type decides, and
                    # the calls of its function tell what it is.
                    number = self._loop_type_sources.start_type(
                        value, self._value_bindings.declaration_bindings)
                gives_float = number == TypeSpec.primitive("float")
            if gives_float and spec == TypeSpec.primitive("int"):
                self._error(
                    f"Cannot call '{function_name}' with a float argument "
                    f"for int parameter '{name}'.",
                    value.loc,
                )
            # A method was found by its receiver's type, and a default was
            # held against its parameter where the function is defined.
            if not (index == 0 and isinstance(definition, MethodDef)
                    or id(value) in default_types):
                self._check_nominal_slot(
                    value, spec, context, place="parameter",
                    argument_of=(_written_name(definition), name),
                )

    def _written_type_spec(self, hint: str | None) -> TypeSpec | None:
        """The type a name or a field is declared with, None where none is."""
        if hint in self._enum_defs:
            return TypeSpec("enum", name=hint)
        return self._type_spec_from_hint(hint) or reference_value_type(hint)

    def _without_unknown_types(self, spec: TypeSpec | None) -> TypeSpec | None:
        """``spec`` without each type, its own or that of its elements or keys,
        that neither Pine nor the script has. Such a word is left out with a
        warning (PF-W2018), and no value is checked by it."""
        if spec is None or spec.kind == "udt" and spec.name not in self._known_types:
            return None
        return replace(spec, **{
            part: self._without_unknown_types(getattr(spec, part))
            for part in ("element", "key", "value")})

    def _udt_slots(self, type_name: str) -> list[tuple[str, TypeSpec | None]]:
        """The fields of a type in the order ``new`` takes them."""
        specs = self._udt_field_type_specs.get(type_name, {})
        return [(name, specs.get(name)) for name in self._udt_fields.get(type_name, ())]

    def _check_nominal_slot(self, value, expected, context, parameter_types=None, *,
                            enums_only=False, place=None, statement=None, argument_of=None):
        """Hold a value against the type that a script declares for its place.

        ``is_refused_value`` tells what is refused there; ``place`` is one of
        its places. A value whose type is not proven is left alone.
        ``enums_only`` is for a place whose own type is known by its storage
        alone: there only a built-in enum, which fits nothing but its own
        domain, is held against it. TradingView has its own words for the
        ``statement`` that gives a variable or a field its value and for an
        ``argument_of`` a function, given as the function's name and the
        parameter's; ``context`` tells the others.
        """
        if value is None or expected is None or not self._is_source_form(value):
            return
        if (expected.kind == "array" and expected.element is not None
                and isinstance(value, TupleLiteral)):
            for item in value.elements:
                self._check_nominal_slot(
                    item, expected.element, context, parameter_types,
                    enums_only=enums_only, statement=statement, argument_of=argument_of,
                )
            return
        actual = self._operator_operand_type(value, parameter_types)
        location = value.loc
        if contains_builtin_enum(actual) or contains_builtin_enum(expected):
            if (actual is None or actual == TypeSpec.primitive("na")
                    or join_value_types(actual, expected, invariant=True) is not None):
                return
            statement = argument_of = None
        else:
            actual = None if enums_only else self._proven_operand_type(value, parameter_types)
            # An earlier collection has refusals of its own.
            if actual is None or actual.kind in {"array", "matrix", "map"} and isinstance(
                    value, Subscript):
                return
            known, wanted = map(self._without_unknown_types, (actual, expected))
            if known is None or wanted is None:
                return
            other_elements = refuses_elements(wanted, known)
            actual, expected = public_type_name(actual), public_type_name(expected)
            if not (other_elements or is_refused_value(
                    actual, expected, place, assigned=self._is_assigned(statement))):
                return
            location = expr_start(value).loc or value.loc
        if statement is not None:
            self._refuse_stored_value(statement, actual, expected)
        elif argument_of is not None:
            from ..diagnostic_codes import render_diagnostic

            function_name, name = argument_of
            message, _ = render_diagnostic("PF-E2095", {
                "function_name": function_name, "argument_type": actual,
                "parameter_type": expected, "name": name,
            })
            self._error(message, location)
        else:
            self._error(
                f"Cannot use {actual} as {expected} for {context}.",
                location,
            )

    def _refuse_stored_value(self, statement: VarDecl | Assignment, actual, declared) -> None:
        """Refuse the value of a variable or a field where its statement starts."""
        target = getattr(statement, "target", statement)
        name = target.member if isinstance(target, MemberAccess) else target.name
        # Show an example of the declared type, using x for the script's value.
        example = {
            "float": "1.5", "int": "1", "string": '"text"', "bool": "true", "color": "color.red",
        }.get(declared, "na")
        if "<" in declared:
            kind, types = declared.split("<", 1)
            example = f"{kind}.new<{types}()"
        elif actual in SCALAR_TYPE_NAMES or actual == "number":
            number = {
                "string": 'str.tonumber("1")', "bool": "x ? 1 : 0", "color": "color.r(x)",
            }.get(actual, "x")
            example = {
                "float": number,
                "int": f"int({number})",
                "string": "str.tostring(x)",
                "bool": {
                    "string": 'x == "true"', "color": "x == color.red",
                }.get(actual, "x != 0"),
            }.get(declared, example)
        if (isinstance(statement, VarDecl) or statement.op == ":=") and isinstance(
                statement.value, (NumberLiteral, BoolLiteral, StringLiteral, ColorLiteral)):
            actual = f"literal {actual}"
        self._error(
            f'Cannot assign a value of the "{actual}" type to the "{name}" variable. '
            f'The variable is declared with the "{declared}" type. '
            f'Use a value such as {example}.',
            (statement.annotations or {}).get("qualifier_loc", statement.loc),
        )

    def _is_assigned(self, statement: VarDecl | Assignment | None) -> bool:
        """Whether a value goes to a C++ variable that is there already, as one
        at the script's own level is. Any other line declares its own."""
        return isinstance(statement, Assignment) or isinstance(statement, VarDecl) and (
            statement.is_var or statement.is_varip
            or statement is self._current_top_level_stmt
            or isinstance(statement.value, (IfStmt, SwitchStmt)))

    def _proven_operand_type(self, node, parameter_types=None) -> TypeSpec | None:
        """The type TradingView gives a value, None where it is not proven."""
        spec = self._operator_operand_type(node, parameter_types)
        if spec is None or spec.kind == "primitive" and spec.name in {
                "int", "int64", "float", "number"}:
            if isinstance(node, (IfStmt, SwitchStmt)) and PineType.BOOL in map(
                    self._certain_scalar_type, _results(node)):
                return None  # A bool beside a number has no type.
            # The operators call the quotient of two ints a float.
            number = self._number_type(node, parameter_types)
            if number == TypeSpec.primitive("float") or None not in (number, spec):
                return number
            # Only a float is proof by itself. An int has to be a number to the
            # operators, too, and what they alone know is an int or a float.
            spec = spec and TypeSpec.primitive("number")
        elif spec.kind in {"array", "matrix"} and public_type_name(spec.element) in {
                "int", "float"}:
            # So with a list of such quotients, and with abs() of a list of ints.
            known = self._pine_type(node, parameter_types)
            if isinstance(known, TypeSpec) and known.kind == spec.kind:
                spec = known
            elif public_type_name(spec.element) == "float":
                spec = None
            elif not (isinstance(node, Identifier)
                      and getattr(self._identifier_symbol(node), "_pf_parameter_owner", None)):
                # The calls tell a parameter's list. Any other one of ints that
                # only the operators know can hold floats.
                spec = TypeSpec(spec.kind, element=TypeSpec.primitive("number"))
        return spec if spec is not None and self._keeps_its_type(node, parameter_types) else None

    def _number_type(self, node, parameter_types=None) -> TypeSpec | None:
        """int or float as TradingView types a number, None where that is open."""
        spec = self._pine_type(node, parameter_types)
        return spec if spec in (TypeSpec.primitive("int"), TypeSpec.primitive("float")) else None

    def _pine_type(self, node, parameter_types=None):
        """The type TradingView gives a number or a list of numbers, None where
        the script does not tell it.

        The types decide, not the numbers: ``5 / 2`` is an int and stays 2.5.
        """
        spec = self._written_type(node)
        if spec is None and self._keeps_its_type(node, parameter_types):
            spec = pine_type_query(
                self._loop_type_sources, self._value_bindings.declaration_bindings,
                self._operator_operand_type, parameter_types,
            )(node)
        return spec

    def _keeps_its_type(self, value, parameter_types=None) -> bool:
        """Whether the type read for a value is the one it has where it stands.

        Two arms can declare one name with two types, and what is known of a
        function without written types can come from another call of it.
        """
        sources = self._loop_type_sources
        bindings = self._value_bindings.declaration_bindings
        followed = set()
        # Each part with the types of a call's parameters and locals, which a
        # declaration outside of the function does not see.
        pending = [(value, parameter_types)]
        while pending:
            node, names = pending.pop()
            if node is None:
                continue
            if self._budget is not None:
                self._budget.check(node.loc, Phase.ANALYZER)
            parts = ()
            if isinstance(node, Identifier):
                symbol = self._identifier_symbol(node)
                if (names is not None and node.name in names
                        or getattr(symbol, "_pf_parameter_owner", None)):
                    continue
                if id(node) not in bindings:
                    return False
                declared = (bindings[id(node)] or (None,))[0]
                if getattr(symbol, "_pf_decl_node_id", None) != declared:
                    return False
                if declared not in followed and declared not in self._kept_declarations:
                    followed.add(declared)
                    declaration = (getattr(symbol, "_pf_decl_node", None)
                                   or sources.declarations.get(declared))
                    names = None
                    if isinstance(declaration, (VarDecl, TupleAssign, ForInStmt)):
                        parts = (declaration,)
            elif isinstance(node, VarDecl):
                parts = () if node.type_hint else (node.value,)
            elif isinstance(node, ForInStmt):
                parts = (node.iterable,)
            elif isinstance(node, IfStmt):
                parts = map(self._selection_terminal_expr, (node.body, node.else_body))
            elif isinstance(node, SwitchStmt):
                parts = map(self._selection_terminal_expr, (
                    *(body for _case, body in node.cases), node.default_body))
            elif isinstance(node, FuncCall):
                callee = node.callee
                parts = (*node.args, *node.kwargs.values())
                if isinstance(callee, Identifier):
                    definition = self._func_defs.get(callee.name)
                    if (definition is not None
                            and None in self._param_type_specs_from_def(definition)
                            and (names is not None or id(node)
                                 not in self._callable_bound_return_specs_by_node)):
                        return False
                elif (isinstance(callee, MemberAccess) and callee.member in sources.methods
                        and ValueBindings.namespace_name(callee.object)
                        not in _BUILTIN_NAMESPACE_NAMES):
                    return False
                else:
                    parts = (callee, *parts)
            else:
                parts = syntax_children(node)
            pending.extend((part, names) for part in parts)
        self._kept_declarations |= followed
        return True

    def _check_builtin_enum_arguments(self, node, parameter_types=None):
        """Bind nominal argument contracts from the intrinsic signatures."""
        if not self._is_source_form(node):
            return
        callee = node.callee
        namespace = None
        arguments = list(node.args)
        if isinstance(callee, Identifier):
            name = callee.name
            if name in self._func_defs:
                return
        elif isinstance(callee, MemberAccess) and isinstance(callee.object, Identifier):
            name = callee.member
            receiver = callee.object
            if name == "new" and receiver.name in self._udt_field_type_specs:
                for index, (field_name, field_spec) in enumerate(self._udt_slots(receiver.name)):
                    value = (arguments[index] if index < len(arguments)
                             else node.kwargs.get(field_name))
                    self._check_nominal_slot(
                        value, field_spec, f"field '{field_name}' of '{receiver.name}'",
                        parameter_types, place="new",
                        argument_of=(f"{receiver.name}.new", field_name),
                    )
                return
            receiver_spec = (
                self._operator_operand_type(receiver, parameter_types)
                if parameter_types is not None else self._type_spec_from_expr(receiver)
            )
            binding = self._value_bindings.declaration_bindings.get(id(receiver))
            if binding is None:
                namespace = receiver.name
            elif receiver_spec is not None and receiver_spec.kind in {"array", "matrix", "map"}:
                owner_name = method_receiver_type_name(receiver_spec)
                if f"{owner_name}.{name}" in self._method_signatures:
                    return
                namespace = receiver_spec.kind
                if parameter_types is None:
                    # Only a resolution in the written scope applies to
                    # every invocation, independently of caller variants.
                    ValueBindings.bind_collection_method(node, namespace)
                arguments.insert(0, receiver)
            else:
                return
        else:
            return
        if namespace is None and name in {"int", "float", "bool", "string"}:
            for argument in arguments:
                self._check_nominal_slot(
                    argument, TypeSpec.primitive(name), f"cast '{name}'", parameter_types,
                    enums_only=True,
                )
        intrinsic = sigs.get_intrinsic(namespace, name)
        if intrinsic is None:
            return
        # Signature types for polymorphic collection values describe storage.
        # Their element arguments retain the existing TypeSpec-aware checks.
        parameters = max(intrinsic.signatures, key=lambda signature: len(signature.params)).params
        for index, parameter in enumerate(parameters):
            value = (arguments[index] if index < len(arguments)
                     else node.kwargs.get(parameter.name))
            if value is None:
                continue
            if namespace in {"array", "matrix", "map"} and parameter.type_spec is None:
                continue
            expected = parameter.type_spec or TypeSpec.primitive(parameter.pine_type.value)
            self._check_nominal_slot(value, expected, f"argument '{parameter.name}' of "
                                     f"'{namespace + '.' if namespace else ''}{name}'",
                                     parameter_types, enums_only=True)

    def _record_script_block_binding(self, sym: Symbol, outer: Symbol | None) -> None:
        if not self._block_node_stack or self._collection_scope_stack:
            return
        sym._pf_script_block_owner = id(self._block_node_stack[-1])
        outer_owner = getattr(outer, "_pf_script_block_owner", None)
        # A builtin or enclosing binding survives a local shadow. The legacy
        # global symbol table can retain the local after its block ends; that
        # does not prove an out-of-scope read when an outer binding exists.
        sym._pf_script_block_has_outer = outer is not None and (
            outer_owner is None
            or getattr(outer, "_pf_script_block_has_outer", False)
            or any(id(body) == outer_owner for body in self._block_node_stack)
        )

    def _allocate_block_var_member(self, node: VarDecl) -> str:
        """Keep generated lexical storage apart from every syntax spelling."""
        if self._block_var_taken is None:
            self._block_var_taken = set()
            for item, _depth in iter_ast_nodes(self._ast):
                if self._budget is not None:
                    self._budget.check(item.loc, Phase.ANALYZER)
                for attr in ("name", "var", "member"):
                    value = getattr(item, attr, None)
                    if isinstance(value, str):
                        self._block_var_taken.add(value)
                for attr in ("names", "vars", "params", "members"):
                    self._block_var_taken.update(
                        value for value in (getattr(item, attr, None) or ())
                        if isinstance(value, str)
                    )
        while True:
            if self._budget is not None:
                self._budget.check(node.loc, Phase.ANALYZER)
            self._block_var_seq += 1
            member_name = f"{node.name}__blk{self._block_var_seq}"
            if member_name not in self._block_var_taken:
                self._block_var_taken.add(member_name)
                return member_name

    def _check_object_name(
        self, node: VarDecl | ForInStmt, stored: str, spec: TypeSpec | None,
        constructor: str | None = None,
    ) -> None:
        """An object can't have the name of a namespace the script uses."""
        object_type = constructor or (spec.name if spec and spec.kind == "udt" else None)
        if object_type not in self._udt_fields or not self._is_source_form(node):
            return
        notes = node.annotations or {}
        name = notes.get(AUTHORED_LOCAL_NAMES, {}).get(stored, stored)
        name = notes.get(AUTHORED_SCRIPT_NAMES, {}).get(stored, name)
        # Every script that trades uses ``strategy``.
        if name == "strategy" or name in self._value_bindings.used_namespaces:
            location = node.loc
            if isinstance(node, ForInStmt):
                location = dict(notes.get("declaration_names", ())).get(name, location)
            self._error(
                f"Invalid object name: {name}. "
                "Namespaces of built-ins cannot be used.",
                location,
            )

    def _visit_VarDecl(self, node: VarDecl) -> PineType:
        if (node.type_hint is None
                and self._only_na(node.value) is not None
                and not (node.annotations or {}).get("qualifier")
                and self._is_source_form(node)):
            self._refuse_untyped_na(node, node.loc)
        if (node.type_hint == "bool"
                and self._is_missing(node.value)
                and self._is_source_form(node)):
            location = node.loc
            if (location is not None and node.value.loc is not None
                    and location.line == node.value.loc.line):
                location = SourceLocation(
                    file=location.file, line=location.line, col=location.col,
                    end_col=node.value.loc.end_col,
                )
            self._error(
                "Invalid bool declaration: a bool cannot be na in Pine v6.",
                location,
            )
        outer_symbol = self._symbols.resolve(node.name)
        outer_spec = (
            getattr(outer_symbol, "type_spec", None)
            if outer_symbol is not None
            else self._collection_types.get(node.name)
        )
        # Infer type from the value expression
        val_type = self._visit(node.value)
        if isinstance(node.value, IfStmt):
            self._check_declared_if(node.value)
        if (node.type_hint == "int"
                and isinstance(node.value, NumberLiteral)
                and isinstance(node.value.value, float)
                and (not self._enclosing_func_names or self._is_source_form(node))):
            self._error(
                f"An int declaration cannot initialize '{node.name}' "
                "with a float literal.",
                node.loc,
            )
        written_spec = self._written_type_spec(node.type_hint)
        self._check_nominal_slot(
            node.value, written_spec, f"declaration '{node.name}'",
            place="first value", statement=node,
        )
        type_spec = self._type_spec_from_hint(node.type_hint) if node.type_hint else None
        if type_spec is None:
            type_spec = self._type_spec_from_expr(node.value)
        if self._collection_scope_stack:
            self._callable_collection_bindings[id(node)] = (
                type_spec
                if type_spec is not None
                    and type_spec.kind in {"array", "map", "matrix"}
                else None
            )
            self._callable_collection_binding_owners[id(node)] = (
                self._collection_scope_stack[-1]
            )

        # Check for type hint override
        if node.type_hint:
            hint_type = self._type_hint_to_pine(node.type_hint)
            if hint_type != PineType.UNKNOWN:
                val_type = hint_type

        # Check for input calls
        is_const = False
        const_value = None
        enum_type_name: str | None = None
        if isinstance(node.value, FuncCall):
            ic = self._check_input_call(node.value)
            if ic is not None:
                val_type, is_const, const_value = ic
            enum_type_name = self._input_enum_type_name(node.value)
        elif (isinstance(node.value, MemberAccess)
              and isinstance(node.value.object, Identifier)):
            enum_name = node.value.object.name
            if node.value.member in self._enum_defs.get(enum_name, ()):
                enum_type_name = enum_name

        udt_ctor = self._udt_name_from_ctor(node.value)
        # User function return propagation: if the value is a call to a user
        # function whose body returns ``T.new(...)`` (``s = make(close)``),
        # the local picks up type ``T``. Without this the caller's symbol
        # would track as ``double``, breaking ``s.score()`` dispatch
        # downstream.
        if udt_ctor is None and isinstance(node.value, FuncCall):
            cal = node.value.callee
            if isinstance(cal, Identifier):
                udt_ctor = self._func_udt_return_types.get(cal.name)
                if udt_ctor is not None and type_spec is None:
                    type_spec = TypeSpec.udt(udt_ctor)

        self._check_object_name(node, node.name, type_spec, udt_ctor)

        # Establish storage before any reader, member or history snapshot.
        # A quotient can keep a fraction even with an int hint. TradingView
        # still checks such a variable by the type it is declared with.
        declared_type = val_type
        if (node.annotations or {}).get(FLOAT_REASSIGNMENT):
            if val_type == PineType.INT:
                val_type = PineType.FLOAT
                type_spec = TypeSpec.primitive("float")
            elif val_type != PineType.FLOAT:
                node.annotations.pop(FLOAT_REASSIGNMENT)

        self._var_decl_types_by_node[id(node)] = (val_type, type_spec)

        if self._global_scope:
            if self._is_static_expression(node.value):
                self._static_vars.add(node.name)
            else:
                self._static_vars.discard(node.name)
        else:
            self._static_vars.discard(node.name)

        loc = node.loc or SourceLocation(file=self._filename, line=1, col=1, end_col=1)
        sym = Symbol(
            name=node.name,
            pine_type=val_type,
            is_series=False,
            is_var=node.is_var or node.is_varip,
            is_const=is_const,
            const_value=const_value,
            scope=self._symbols.current_scope.name,
            loc=loc,
            enum_type_name=enum_type_name,
            udt_type_name=udt_ctor,
            type_spec=type_spec,
        )
        if node.type_hint in SCALAR_TYPE_NAMES:
            certain_type = declared_type
            setattr(sym, "_pf_certain_declared", True)
        else:
            certain_type = self._certain_scalar_type(node.value)
        if certain_type != PineType.UNKNOWN:
            setattr(sym, "_pf_certain_type", certain_type)
        self._scalar_declarations[id(node)] = sym
        self._operator_types_by_node[id(node)] = (
            written_spec if node.type_hint else self._operator_operand_type(node.value)
        )
        # Only an initializer with a numeric proof supplies validation facts.
        # In particular, FLOAT from a call or an unknown identifier is not
        # evidence that a condition is numeric.
        numeric_type = self._numeric_condition_type(node.value)
        if node.type_hint:
            numeric_type = (
                declared_type
                if numeric_type in (PineType.INT, PineType.FLOAT)
                and declared_type in (PineType.INT, PineType.FLOAT)
                else PineType.UNKNOWN
            )
        sym._pf_numeric_condition_type = numeric_type
        # A direct persistent primitive in an ordinary UDF can safely shadow
        # a top-level map once post-analysis owner qualification gives it exact
        # storage.  The other scalar/map shadows are marked: a history read of
        # one gets a private name.
        if (
            not self._global_scope
            and self._type_spec_contains_map(outer_spec)
            and not self._type_spec_contains_map(type_spec)
            and not (
                (node.is_var or node.is_varip)
                and not self._block_node_stack
                and bool(self._collection_scope_stack)
                and self._collection_scope_stack[-1] in self._func_defs
                and (
                    node.name in self._ordinary_global_binding_names
                    or any(
                        meta[1] == node.name
                        for meta in self._var_member_metadata_by_node.values()
                    )
                )
            )
        ):
            setattr(sym, "_pf_shadows_map_state", True)
        if node.name in self._static_vars:
            setattr(sym, "is_static_series", True)
        certain_string = (
            node.type_hint == "string" or self._is_certainly_string(node.value)
        )
        self._symbols.define(sym)
        if certain_string:
            setattr(sym, "_pf_certain_string", True)
        setattr(sym, "_pf_decl_node_id", id(node))
        setattr(sym, "_pf_decl_binding_name", node.name)
        setattr(sym, "_pf_decl_node", node)
        self._record_script_block_binding(sym, outer_symbol)
        self._note_member_writer(sym, node.name, node)
        if (type_spec is None
                and self._collection_scope_stack
                and self._block_node_stack
                and self._symbols.current_scope.name != "global"):
            owner_id = id(self._block_node_stack[-1])
            self._block_collection_owners[owner_id] = self._collection_scope_stack[-1]
            self._block_collection_types.setdefault(owner_id, {})[node.name] = None
        if udt_ctor is not None:
            self._udt_var_types[node.name] = udt_ctor
        if type_spec is not None:
            self._record_collection_type(
                node.name,
                type_spec,
                symbol_scope=self._symbols.current_scope.name,
                decl=node,
            )
            if type_spec.kind == "udt" and type_spec.name:
                self._udt_var_types[node.name] = type_spec.name

        # Track var members
        if node.is_var or node.is_varip:
            init_str = self._expr_to_str(node.value)
            # Block-scoped var name-collision disambiguation. A ``var``/``varip``
            # declared inside any non-global block (an ``if`` / ``for`` /
            # ``while`` body, including one nested in a callable) is keyed by
            # RAW name. Two sibling blocks declaring the same name would dedupe
            # to ONE C++ member and cross-contaminate: ``var bool valid`` in
            # the ``if`` block of an upper line and again in the one of a
            # lower line, for example.
            # When such a name already belongs to a DIFFERENT block, mint a
            # scope-unique member name and record the rename so codegen activates
            # it (via ``_active_var_remap``) while emitting that block.
            member_name = node.name
            is_block_scoped = (
                not self._global_scope
                and bool(self._block_node_stack)
            )
            if is_block_scoped:
                block_id = id(self._block_node_stack[-1])
                owner = self._block_var_owner.get(node.name)
                if owner is None:
                    # First block to claim this name keeps the raw member name.
                    self._block_var_owner[node.name] = block_id
                elif owner != block_id:
                    # Sibling-scope collision: disambiguate this declaration.
                    member_name = self._allocate_block_var_member(node)
                    self._block_var_renames.setdefault(block_id, {})[node.name] = member_name
            self._var_members.append((member_name, val_type, init_str))
            scope_cursor = self._symbols.current_scope
            is_callable_scoped = False
            callable_owner: str | None = None
            while scope_cursor is not None:
                if scope_cursor.name.startswith(("func_", "method_")):
                    is_callable_scoped = True
                    callable_owner = (
                        self._collection_scope_stack[-1]
                        if self._collection_scope_stack
                        else scope_cursor.name.split("_", 1)[1]
                    )
                    break
                scope_cursor = scope_cursor.parent
            self._var_member_metadata_by_node[id(node)] = (
                node, member_name, val_type, init_str, is_callable_scoped,
            )
            self._var_member_type_specs_by_node[id(node)] = type_spec
            self._var_member_owners_by_node[id(node)] = callable_owner
            # Preserve the emitted storage identity on the lexical Symbol so a
            # later history read can mark the exact sibling member rather than
            # only the legacy raw spelling.
            setattr(sym, "_pf_var_member_name", member_name)
            # Capture the init AST too so codegen can inspect the RHS callee
            # (used to detect int64-returning builtins like ``time()`` and
            # promote the symbol storage type to ``int64_t``).
            if node.value is not None:
                self._var_member_init_exprs[member_name] = node.value
            # Track callable-scoped var members under the analyzer's canonical
            # owner identity.  Ordinary UDFs use ``name`` and UDT methods use
            # ``Type.method``; both feed the same written-callsite clone graph.
            if is_callable_scoped and callable_owner is not None:
                if callable_owner not in self._func_var_members:
                    self._func_var_members[callable_owner] = []
                self._func_var_members[callable_owner].append(
                    (member_name, val_type, init_str)
                )

        # Track global-scope non-var declarations (needed as class members
        # so user functions can reference them)
        if (not node.is_var and not node.is_varip
                and self._symbols.current_scope.name == "global"):
            if self._global_scope and not self._block_node_stack:
                self._ordinary_global_binding_info[node.name] = (
                    id(node), val_type, node.value,
                )
            if node.name not in self._series_vars:
                self._global_var_decls.append((node.name, val_type))
                # A request reads what a line of its own gives and never looks
                # behind the name.
                if REQUESTED_LINE_ANNOTATION not in (node.annotations or {}):
                    self._global_expr_map[node.name] = node.value

        if self._symbols.current_scope.name == "global":
            self._record_global_binding_stmt(
                node.name,
                val_type,
                node.is_var or node.is_varip,
                decl_node=node,
                declaration_type=type_spec or self._operator_types_by_node.get(id(node)),
            )

        return val_type

    def _check_stored_value(self, node: Assignment, parameter_types=None) -> None:
        """Hold a later value against the type of its variable or its field."""
        place = ("later value" if isinstance(node.target, Identifier)
                 else "field" if isinstance(node.target, MemberAccess) else None)
        self._check_nominal_slot(
            node.value, self._proven_operand_type(node.target, parameter_types),
            "assignment", parameter_types, place=place, statement=node if place else None,
        )

    def _visit_Assignment(self, node: Assignment) -> PineType:
        # Visit the value first
        val_type = self._visit(node.value)
        self._check_nominal_slot(
            node.value, self._type_spec_from_expr(node.target), "assignment", enums_only=True,
        )
        if node.op in ("+=", "-=", "*=", "/=", "%="):
            self._check_operator_operands(
                node, node.op[:-1], (node.target, node.value),
            )

        udt_ctor = self._udt_name_from_ctor(node.value)
        if isinstance(node.target, Identifier) and udt_ctor is not None:
            self._udt_var_types[node.target.name] = udt_ctor
        if isinstance(node.target, Identifier):
            spec = self._type_spec_from_expr(node.value)
            if spec is not None:
                target_sym = self._symbols.resolve(node.target.name)
                self._record_collection_type(
                    node.target.name,
                    spec,
                    symbol_scope=(target_sym.scope if target_sym is not None else None),
                )

        # Resolve the target
        if isinstance(node.target, Identifier):
            sym = self._symbols.resolve(node.target.name)
            if sym is None:
                self._error(
                    f"Undefined variable: '{node.target.name}'",
                    node.loc or node.target.loc,
                )
            else:
                # A compound store can have no RHS read of its target.
                # Retain its scope for request dependencies without visiting
                # the destination as a read; ValueBindings already retains
                # the write's authored declaration identity.
                self._identifier_binding_scopes.setdefault(id(node.target), sym.scope)
                bool_na_assignment = (
                    node.op == ":="
                    and sym.pine_type == PineType.BOOL
                    and self._is_missing(node.value)
                    and self._is_source_form(node)
                )
                # On overlap, functions diagnose the parameter write first;
                # methods retain the bool diagnostic on the whole assignment.
                if (node.op in (":=", "+=", "-=", "*=", "/=", "%=")
                        and self._is_source_form(node)
                        and self._enclosing_func_names
                        and getattr(sym, "_pf_parameter_owner", None)
                        == self._enclosing_func_names[-1]
                        and (not bool_na_assignment
                             or self._enclosing_func_names[-1] in self._func_defs)):
                    self._error(
                        f"Function parameter '{node.target.name}' cannot be reassigned.",
                        node.target.loc,
                    )
                if bool_na_assignment:
                    location = node.loc or node.target.loc
                    if (location is not None and node.value.loc is not None
                            and location.line == node.value.loc.line):
                        location = SourceLocation(
                            file=location.file, line=location.line, col=location.col,
                            end_col=node.value.loc.end_col,
                        )
                    self._bool_na_error(location)
                self._check_stored_value(node)
                if sym.scope == "global":
                    self._global_reassigned_names.add(node.target.name)
                    self._record_global_binding_stmt(
                        node.target.name,
                        sym.pine_type,
                        sym.is_var,
                    )
                if self._global_scope:
                    if self._is_static_expression(node.value):
                        self._static_vars.add(node.target.name)
                        setattr(sym, "is_static_series", True)
                    else:
                        self._static_vars.discard(node.target.name)
                        if hasattr(sym, "is_static_series"):
                            delattr(sym, "is_static_series")
                else:
                    self._static_vars.discard(node.target.name)
                    if hasattr(sym, "is_static_series"):
                        delattr(sym, "is_static_series")
        else:
            target_type = self._visit(node.target)
            if (
                node.op == ":="
                and isinstance(node.target, MemberAccess)
                and isinstance(node.value, NaLiteral)
                and target_type == PineType.BOOL
                and self._is_source_form(node)
            ):
                self._error(
                    "Cannot assign a value of the 'na' type to the "
                    f"'{node.target.member}' variable. The variable is "
                    "declared with the 'bool' type.",
                    node.value.loc,
                )
            self._check_stored_value(node)
            base_name = self._get_target_base_name(node.target)
            if base_name:
                self._static_vars.discard(base_name)
                sym = self._symbols.resolve(base_name)
                if sym and hasattr(sym, "is_static_series"):
                    delattr(sym, "is_static_series")
            # The statement's value is the target's new value, typed as the
            # target: ``o.v += 1`` on a float field is a float.
            if (isinstance(node.target, MemberAccess)
                    and target_type not in (None, PineType.UNKNOWN, PineType.VOID)):
                return target_type

        if isinstance(node.target, Identifier):
            target_sym = self._symbols.resolve(node.target.name)
            if (target_sym is not None and target_sym.pine_type
                    not in (PineType.UNKNOWN, PineType.VOID)):
                return target_sym.pine_type
        return val_type

    def _tuple_shape(self, value) -> TupleShape | None:
        """What a value made of several values holds; ``None`` for one value.

        The one answer for every place such a value comes from: written as
        ``[a, b]``, given by a function, a method, a request or a ``ta.*``
        function, chosen by an ``if`` or a ``switch``, or left by the tuple
        declaration or the loop that ends a body. It is asked after the
        value's visit.
        """
        if isinstance(value, ExprStmt):
            value = value.expr
        if isinstance(value, TupleAssign):
            # Its names hold what the value gives, a member without a type of
            # its own as a float; ``_`` names nothing.
            shape = None if "_" in value.names else self._tuple_shape(value.value)
            return shape and shape._replace(types=tuple(
                PineType.FLOAT if kind == PineType.UNKNOWN else kind
                for kind in shape.types))
        if isinstance(value, (ForStmt, ForInStmt, WhileStmt)):
            # A loop gives what the last line of its body gave last.
            return self._tuple_shape(value.body[-1]) if value.body else None
        if isinstance(value, (IfStmt, SwitchStmt)):
            return self._chosen_tuple_shape(value)
        if isinstance(value, FuncCall):
            return self._called_tuple_shape(value)
        return self._tuple_shapes.get(id(value))

    def _called_tuple_shape(self, call: FuncCall, profile=None) -> TupleShape | None:
        """The members of what a call gives, if it gives several values.

        The arguments can make a member a text or a collection, which the
        function itself does not know: those that ``profile`` names, else
        those of the call's last visit.
        """
        if isinstance(call.callee, Identifier):
            name = call.callee.name
            shape = self._tuple_shapes.get(name)
            if profile is None:
                profile = name, self._argument_types_by_node.get(
                    id(call), self._callable_bound_param_specs_by_node.get(id(call)))
            if shape is None or profile[1] is None:
                return shape
            given = self._callable_member_specs_by_profile.get(profile)
            if given is None:
                # Whoever asks from inside this reading has no answer yet.
                self._callable_member_specs_by_profile[profile] = ()
                definition = self._func_defs[name]
                given = self._callable_member_specs_by_profile[profile] = tuple(
                    spec if self._is_own_member(name, kind, spec) else None
                    for kind, spec in zip(
                        shape.types or (None,) * shape.size,
                        self._callable_value_return_spec(
                            definition, dict(zip(definition.params, profile[1])), members=True)))
            if len(given) != shape.size:
                return shape
            return shape._replace(
                types=tuple(
                    kind if spec is None or spec.kind != "primitive"
                    else self._primitive_pine_type_from_spec(spec)
                    for kind, spec in zip(shape.types, given)),
                specs=tuple(
                    spec or own for own, spec in zip(shape.specs or given, given)))
        for method_key, _definition in self._bound_method_defs.get(id(call), ()):
            return self._tuple_shapes.get(method_key)
        return self._tuple_shapes.get(id(call))

    def _is_own_member(self, name: str, kind: PineType | None, spec: TypeSpec | None) -> bool:
        """Whether a call of the function ``name`` gives a member of its tuple
        a type, ``spec``, that the function, which has ``kind`` there, does not
        know: a collection, a text, a number beside the text of another call,
        and a bool or a color out of a list that the function makes."""
        if spec is None or spec.kind == "array" and spec.element is None:
            return False
        own = self._primitive_pine_type_from_spec(spec)
        return (spec.kind in ("array", "map", "matrix")
                or PineType.STRING in (own, kind)
                or name in self._list_makers and own not in (PineType.UNKNOWN, kind)
                and bool({own, kind} & {PineType.BOOL, PineType.COLOR}))

    def _chosen_tuple_shape(self, node) -> TupleShape | None:
        """The tuple an if/switch gives when each of its arms gives one.

        Pine types the selection as that tuple; arms must agree on its size.
        A member has the arms' common type at its place (int and float make
        float); where the arms disagree the members are left untyped.
        """
        bodies = ([node.body, node.else_body] if isinstance(node, IfStmt)
                  else [*(body for _case, body in node.cases), node.default_body])
        if not bodies[-1]:
            bodies.pop()
        shapes = [self._tuple_shape(body[-1]) if body else None for body in bodies]
        if not shapes or None in shapes or len({shape.size for shape in shapes}) != 1:
            return None
        size = shapes[0].size
        if size < 2:
            return None
        types: list[PineType] = []
        specs: list[TypeSpec | None] = []
        for position in range(size):
            given = [shape for shape in shapes if len(shape.types) != size
                     or shape.types[position] != PineType.NA]
            full = [shape.specs[position] if len(shape.specs) == size else None
                    for shape in given]
            specs.append(full[0] if full and full.count(full[0]) == len(full) else None)
            known = {shape.types[position] for shape in given
                     if len(shape.types) == size} - {PineType.UNKNOWN}
            if len(known) == 1:
                types.append(known.pop())
            elif known and known <= {PineType.INT, PineType.FLOAT}:
                types.append(PineType.FLOAT)
        if (len(types) != size or any(len(shape.types) != size for shape in shapes)):
            types = []
        return TupleShape(size, tuple(types), tuple(specs))

    def _visit_TupleAssign(self, node: TupleAssign) -> PineType:
        val_type = self._visit(node.value)
        lower_types = (node.value.annotations or {}).get(
            "lower_tf_tuple_element_types", (),
        )
        loc = node.loc or SourceLocation(file=self._filename, line=1, col=1, end_col=1)
        is_program_global = (
            self._global_scope and self._symbols.current_scope.name == "global"
        )
        shape = self._tuple_shape(node.value) or TupleShape(0)
        element_types = binding_element_types = shape.types
        if (not is_program_global
                and isinstance(node.value, FuncCall)
                and isinstance(node.value.callee, Identifier)):
            # Program globals retain each returned family. Lexical tuples
            # keep their existing inference policy.
            element_types = tuple(
                item if item in (PineType.STRING, PineType.COLOR) else PineType.FLOAT
                for item in element_types
            )

        is_val_static = self._is_static_expression(node.value)
        declared_types: list[PineType] = []

        for idx, name in enumerate(node.names):
            inferred_element_type = (
                element_types[idx]
                if idx < len(element_types)
                else PineType.FLOAT
            )
            # The member storing a Program-global element must agree with its
            # Pine consumers. Codegen retains the corresponding integer width.
            # Lexical numeric tuples keep their established inference.
            element_type = (
                inferred_element_type
                if (is_program_global
                    or inferred_element_type in (
                        PineType.BOOL, PineType.STRING, PineType.COLOR))
                else PineType.FLOAT
            )
            # The shadow-boundary check compares the actual tuple families.
            # In particular a lexical int tuple remains compatible with a
            # global int tuple despite its legacy float analysis policy.
            declared_types.append(
                binding_element_types[idx]
                if idx < len(binding_element_types)
                else element_type
            )
            if name == "_":
                continue
            # A function's tuple with ``na`` at this place gives the name no type.
            # What TradingView does with a method's tuple isn't known yet.
            if (idx < len(shape.missing) and shape.missing[idx] is not None
                    and isinstance(node.value, FuncCall)
                    and isinstance(node.value.callee, Identifier)):
                self._refuse_untyped_na(node, shape.missing[idx])
            outer_symbol = self._symbols.resolve(name)

            if self._global_scope and is_val_static:
                self._static_vars.add(name)
            else:
                self._static_vars.discard(name)

            sym = Symbol(
                name=name,
                pine_type=element_type,
                is_series=False,
                is_var=False,
                is_const=False,
                const_value=None,
                scope=self._symbols.current_scope.name,
                loc=loc,
            )
            if name in self._static_vars:
                setattr(sym, "is_static_series", True)
            self._symbols.define(sym)
            setattr(sym, "_pf_decl_node_id", id(node))
            setattr(sym, "_pf_decl_binding_name", name)
            setattr(sym, "_pf_tuple_binding", True)
            spec = shape.specs[idx] if idx < len(shape.specs) else None
            if (spec is not None and not lower_types
                    and (spec.kind != "primitive" or spec.name in ("string", "color"))):
                sym.type_spec = spec
                self._record_collection_type(
                    name, spec, symbol_scope=sym.scope, decl=node,
                )
            self._record_script_block_binding(sym, outer_symbol)
            self._note_member_writer(sym, name, node)

            if idx < len(lower_types):
                # An array variable like every other: ``ts[1]`` is its array
                # of the bar before, and no number stands for it.
                sym.pine_type, sym.type_spec = PineType.UNKNOWN, spec
                self._record_collection_type(name, spec, decl=node)
            elif spec is not None and spec.kind in ("array", "map", "matrix"):
                pass  # recorded above, for the block it stands in
            elif (self._collection_scope_stack
                    and self._block_node_stack
                    and self._symbols.current_scope.name != "global"):
                owner_id = id(self._block_node_stack[-1])
                self._block_collection_owners[owner_id] = self._collection_scope_stack[-1]
                self._block_collection_types.setdefault(owner_id, {})[name] = None

            # Track global-scope tuple-assign targets (e.g.
            # ``[pdH, pdL] = request.security(...)``) as class members so user
            # functions / later references resolve — mirroring _visit_VarDecl.
            # Without this the names are never declared and the C++ errors with
            # "use of undeclared identifier".
            if is_program_global:
                self._ordinary_global_binding_info[name] = (
                    id(node), element_type, node.value,
                )
                if name not in self._series_vars:
                    self._global_var_decls.append((name, element_type))
                    if REQUESTED_LINE_ANNOTATION not in (node.annotations or {}):
                        self._global_expr_map[name] = node.value
                self._record_global_binding_stmt(
                    name, element_type, False, decl_node=node,
                )

        self._tuple_element_types_by_node[id(node)] = tuple(declared_types)
        return val_type

    # ------------------------------------------------------------------
    # Function definition
    # ------------------------------------------------------------------

    def _value_kind(self, visited: PineType, spec: TypeSpec | None) -> PineType:
        """The kind of a value: its full type's, where its visit gave none."""
        if visited in (PineType.UNKNOWN, PineType.VOID, PineType.NA):
            kind = self._primitive_pine_type_from_spec(spec)
            if kind != PineType.UNKNOWN:
                return kind
        return visited

    def _statement_value_type(self, stmt, visited: PineType) -> PineType:
        """The kind of the value that the last statement of a body leaves.

        A declaration ``[T] x = e`` leaves ``x``, typed as the variable
        (``float y = 4`` is a float); an assignment types itself as its target
        in ``_visit_Assignment``. The visit has no kind for a value read from
        a collection, so a name that holds one has that of its full type.
        """
        if isinstance(stmt, VarDecl):
            name = stmt.name
        elif isinstance(stmt, Assignment) and isinstance(stmt.target, Identifier):
            name = stmt.target.name
        else:
            return visited
        sym = self._symbols.resolve(name) if name else None
        if sym is None:
            return visited
        if (isinstance(stmt, VarDecl)
                and sym.pine_type not in (PineType.UNKNOWN, PineType.VOID)):
            return sym.pine_type
        # A ``var`` and a name with history are stored as numbers, and a
        # script-level name as its own declaration says.
        if sym.is_var or sym.is_series or sym.scope == "global":
            return visited
        return self._value_kind(visited, self._stored_value_spec(stmt))

    def _loop_value_type(self, node, visited: PineType) -> PineType:
        """The kind of a loop as a value: what the last line of its body left.

        It is asked while the names of the body are in scope. A loop that
        never reaches that line gives ``na``, and a number shares a double
        with it, so a number is no kind of its own here. A text is one, and
        so is a true/false, which is never ``na``: such a loop gives false.
        A choice between a loop and other values finds the kind of the number
        by the loop's node.
        A loop that a variable takes has any other type, too. It carries that
        along: the names of its body are gone when the variable asks for it.
        """
        if not node.body:
            return PineType.VOID
        last = node.body[-1]
        kind = self._statement_value_type(
            last, self._loop_value_types.get(id(last), visited))
        taken = LOOP_VALUE_ANNOTATION in (node.annotations or {})
        spec = None
        if taken or (isinstance(last, ExprStmt)
                     and kind in (PineType.UNKNOWN, PineType.VOID)):
            spec = self._type_spec_from_expr(
                last.expr if isinstance(last, ExprStmt) else last)
            kind = self._value_kind(kind, spec)
        self._loop_value_types[id(node)] = kind
        if taken:
            if kind in (PineType.STRING, PineType.BOOL, PineType.COLOR):
                spec = TypeSpec.primitive(kind.value)
            elif spec is not None and spec.kind == "primitive":
                spec = None  # A number.
            node.annotations[LOOP_VALUE_ANNOTATION] = spec
            return PineType.VOID if spec is None else kind
        return (kind if kind in (PineType.STRING, PineType.BOOL)
                else PineType.VOID)

    def _callable_result(self, node, visited: PineType) -> CallableResult:
        """What a function or a method gives: the value of its last line.

        The one answer for both, for one value and for several. It is asked
        after the body's visit (``visited`` is what its last line gave) and
        while the names of the body are in scope.
        """
        if not node.body:
            return CallableResult(visited)
        last = node.body[-1]
        visited = self._statement_value_type(last, visited)
        value = self._direct_terminal_return_expr(node)
        spec = self._type_spec_from_expr(value)
        if is_builtin_enum(spec):
            # A nominal result is independent of the primitive adapter used
            # to store it, including a returned default parameter or wrapper.
            return CallableResult(BUILTIN_ENUM_STORAGE[spec.name], spec)
        if spec is not None and spec.kind in ("array", "map", "matrix"):
            return CallableResult(visited, spec)
        if spec is not None and spec.kind == "udt":
            return CallableResult(visited, udt_name=spec.name)
        pine_type = visited
        # A ``var`` and a local with history are stored as numbers, and a
        # script-level name as its own declaration says.
        local = (self._symbols.current_scope.symbols.get(value.name)
                 if isinstance(value, Identifier) else None)
        if not isinstance(value, Identifier) or (
                local is not None and not local.is_var and not local.is_series):
            pine_type = self._value_kind(visited, spec)
        return CallableResult(
            pine_type,
            # The kind came from the full type, so the callers get that too:
            # asking again would visit a call with a state a second time.
            spec if pine_type != visited else None,
            self._func_terminal_drawing_type(node),
            self._tuple_shape(last),
        )

    def _record_tuple_result(self, name: str, shape: TupleShape | None) -> None:
        """Keep what a function or a method with several values gives.

        One that ends in a call of it, defined further up, gives the same.
        """
        self._tuple_shapes.pop(name, None)
        if shape is None:
            return
        self._tuple_shapes[name] = shape
        changed = True
        while changed:
            changed = False
            for wrapper_name, wrapper_def in self._func_defs.items():
                terminal = self._direct_terminal_return_expr(wrapper_def)
                if not (isinstance(terminal, FuncCall)
                        and isinstance(terminal.callee, Identifier)):
                    continue
                given = self._tuple_shapes.get(terminal.callee.name)
                if given is None or self._tuple_shapes.get(wrapper_name) == given:
                    continue
                self._tuple_shapes[wrapper_name] = given
                for info in self._func_infos:
                    if info.name == wrapper_name:
                        info.returns_tuple = True
                        info.tuple_element_count = given.size
                changed = True

    def _known_list_specs(self, definition: FuncDef | MethodDef) -> list[TypeSpec | None]:
        """The array, the matrix or the map that its calls hand to each
        parameter without a type, so that it is known while the body is read.
        It isn't declared: the calls go on telling the parameter's type."""
        from ..function_overloads import KNOWN_LISTS

        known = (definition.annotations or {}).get(KNOWN_LISTS) or [None] * len(definition.params)
        return [None if kind is None else self._type_spec_from_hint(kind) for kind in known]

    def _visit_FuncDef(self, node: FuncDef) -> PineType:
        from ..function_overloads import required_signature

        self._operator_definition_scopes[id(node)] = self._symbols.current_scope
        if self._enclosing_func_names and self._is_source_form(node):
            self._error(
                f"Function '{node.name}' cannot be defined inside a function.",
                node.loc,
            )
        if not self._global_scope and self._is_source_form(node):
            self._error(
                f"Function '{node.name}' cannot be defined inside a local block.",
                node.loc,
            )
        if node.name in self._overloaded_func_names and self._is_source_form(node):
            signature = required_signature(node)
            signatures = self._func_definition_signatures.setdefault(node.name, set())
            if signature in signatures:
                self._error(
                    f"Function '{node.name}' has more than one definition "
                    "with the same required parameters.",
                    node.loc,
                )
            signatures.add(signature)
        self._check_bool_na_parameters(
            node, (node.annotations or {}).get("param_defaults", []),
        )
        self._record_parameter_default_scalar_types(node)
        # Store the function def for later analysis
        self._func_defs[node.name] = node

        # Enter function scope
        self._symbols.enter_scope(f"func_{node.name}")

        # Define parameters. The type is UNKNOWN until inferred from a call
        # site, BUT a declared type hint (``string tf``, ``pivot hi``, ``line[] arr``)
        # is authoritative — record it as the symbol's ``type_spec`` / ``pine_type``
        # so (a) the param emits with the right C++ type and (b) callers passing
        # this param into another function can infer that function's param type
        # (e.g. ``getLineStyle(styleStr)`` where ``styleStr`` is a ``string`` param).
        loc = node.loc or SourceLocation(file=self._filename, line=1, col=1, end_col=1)
        param_hints = (node.annotations or {}).get("param_type_hints", [])
        param_specs = self._param_type_specs_from_def(node)
        known_specs = self._known_list_specs(node)
        for i, param in enumerate(node.params):
            hint = param_hints[i] if i < len(param_hints) else None
            pspec = param_specs[i]
            ptype = self._type_hint_to_pine(hint) if hint else PineType.UNKNOWN
            if is_builtin_enum(pspec):
                ptype = BUILTIN_ENUM_STORAGE[pspec.name]
            sym = Symbol(
                name=param,
                pine_type=ptype,
                is_series=False,
                is_var=False,
                is_const=False,
                const_value=None,
                scope=f"func_{node.name}",
                loc=loc,
                type_spec=pspec or known_specs[i],
            )
            if pspec is not None and pspec.kind == "primitive":
                sym._pf_numeric_condition_type = ptype
                sym._pf_certain_type = ptype
                sym._pf_certain_declared = True
            setattr(sym, "_pf_parameter_owner", node.name)
            self._symbols.define(sym)

        # Record TA counter before visiting body
        ta_start = len(self._ta_call_sites)

        # Visit body to discover return type
        body_type = PineType.VOID
        old_global = self._global_scope
        self._global_scope = False
        self._enclosing_func_names.append(node.name)
        self._collection_scope_stack.append(node.name)
        self._nested_ta_touched = set()
        try:
            for stmt in node.body:
                body_type = self._visit(stmt)
        finally:
            self._global_scope = old_global
            self._collection_scope_stack.pop()
            self._enclosing_func_names.pop()
            nested_touched = self._nested_ta_touched
            self._nested_ta_touched = None

        # Record exact TA ownership for this function: direct allocations plus
        # targets borrowed from every nested stateful call. Per-owner ctor
        # templates retain forwarded-parameter expressions independently.
        ta_end = len(self._ta_call_sites)
        exact_indices = sorted(
            set(range(ta_start, ta_end)) | set(nested_touched or ())
        )
        if exact_indices:
            self._func_ta_indices[node.name] = exact_indices
            self._func_ta_ranges[node.name] = (
                min(exact_indices), max(exact_indices) + 1
            )
            templates = self._func_ta_ctor_args.setdefault(node.name, {})
            for index in exact_indices:
                templates.setdefault(
                    index, list(self._ta_call_sites[index].ctor_args)
                )

        inferred_param_specs = self._param_type_specs_from_def(node)
        for i, param in enumerate(node.params):
            if (known_specs[i] is not None
                    or i < len(inferred_param_specs) and inferred_param_specs[i] is not None):
                continue
            sym = self._symbols.resolve(param)
            spec = getattr(sym, "type_spec", None) if sym is not None else None
            if spec is not None and i < len(inferred_param_specs):
                inferred_param_specs[i] = spec
        self._func_param_type_specs[node.name] = inferred_param_specs

        # The body's names end with its scope, so what the function gives is
        # asked before the scope is left.
        result = self._callable_result(node, body_type)
        returned = self._direct_terminal_return_expr(node)
        returned_name_spec = (self._type_spec_from_expr(returned)
                              if isinstance(returned, Identifier) else None)
        self._symbols.exit_scope()

        if result.udt_name is not None:
            self._func_udt_return_types[node.name] = result.udt_name
        if result.type_spec is not None:
            self._func_return_type_specs[node.name] = result.type_spec
        elif returned_name_spec is not None and returned_name_spec.kind == "primitive":
            # Preserve the lexical terminal identity before leaving the
            # function. Deferred map propagation must not reinterpret a
            # same-named scalar local through a top-level collection.
            self._func_return_type_specs[node.name] = returned_name_spec
        self._record_tuple_result(node.name, result.shape)

        # Store return type
        body_type = result.pine_type
        self._func_return_types[node.name] = body_type
        if body_type == PineType.STRING and self._reads_a_text_of_calls(node):
            self._texts_of_calls.add(node.name)

        # Define the function name in the enclosing scope
        sym = Symbol(
            name=node.name,
            pine_type=body_type,
            is_series=False,
            is_var=False,
            is_const=False,
            const_value=None,
            scope=self._symbols.current_scope.name,
            loc=loc,
        )
        self._symbols.define(sym)

        return PineType.VOID

    # ------------------------------------------------------------------
    # UDT visitors
    # ------------------------------------------------------------------

    def _register_field_types(self, node) -> None:
        self._udt_fields[node.name] = {
            f.name: self._type_hint_to_pine(f.type_name) for f in node.fields
        }
        self._udt_field_type_specs[node.name] = {
            f.name: self._type_spec_from_hint(f.type_name) for f in node.fields
            if self._type_spec_from_hint(f.type_name) is not None
        }
        self._udt_table_fields[node.name] = frozenset(
            f.name for f in node.fields if f.type_name == "table")

    def _visit_TypeDecl(self, node) -> PineType:
        """Register UDT name and field types in symbol table."""
        loc = node.loc or SourceLocation(file=self._filename, line=1, col=1, end_col=1)
        self._symbols.define(Symbol(
            name=node.name, pine_type=PineType.FLOAT, is_series=False,
            is_var=False, is_const=True, const_value=None,
            scope="global", loc=loc,
        ))
        self._register_field_types(node)
        for f in node.fields:
            if f.default is not None:
                # Inspect syntax and authored bindings only: builtin members and
                # calculations over literals keep their existing policy.
                if self._is_source_form(node) and any(
                    isinstance(expr, FuncCall)
                    or (
                        isinstance(expr, Identifier)
                        and self._value_bindings.declaration_bindings.get(id(expr)) is not None
                    )
                    for expr, _ in iter_ast_nodes(f.default)
                ):
                    self._error(
                        "The default value cannot be a function, variable or calculation.",
                        expr_start(f.default).loc or f.default.loc,
                    )
                self._visit(f.default)
                if (f.type_name == "bool" and self._is_missing(f.default)
                        and self._is_source_form(node)):
                    self._bool_na_error(expr_start(f.default).loc or f.default.loc)
                self._check_nominal_slot(
                    f.default, self._written_type_spec(f.type_name),
                    f"default of field '{f.name}' of '{node.name}'",
                )
        return PineType.VOID

    def _visit_EnumDecl(self, node) -> PineType:
        """Register user enum (derived type): ordinals in _enum_defs, field strings separately."""
        loc = node.loc or SourceLocation(file=self._filename, line=1, col=1, end_col=1)
        # Enum *type* name in scope uses INT as a placeholder; real typing is via enum_defs.
        self._symbols.define(Symbol(
            name=node.name, pine_type=PineType.INT, is_series=False,
            is_var=False, is_const=True, const_value=None,
            scope="global", loc=loc,
        ))
        self._enum_defs[node.name] = node.members
        # Parallel string payloads (arbitrary per field in TV); str.tostring uses this, not ordinals
        strs: list[str] = []
        for m in node.members:
            av = node.member_values.get(m)
            if isinstance(av, StringLiteral):
                strs.append(av.value)
            else:
                strs.append(m)
        self._enum_member_strings[node.name] = strs
        return PineType.VOID

    def _visit_MethodDef(self, node) -> PineType:
        """Register a typed instance method under ``TypeName.methodName``."""
        self._operator_definition_scopes[id(node)] = self._symbols.current_scope
        self._check_reserved_definition_name(node)
        self._check_bool_na_parameters(
            node, (node.annotations or {}).get("param_defaults", []),
        )
        self._record_parameter_default_scalar_types(node)
        method_key = f"{node.type_name}.{node.name}"
        declared_param_specs = self._param_type_specs_from_def(node)
        known_specs = self._known_list_specs(node)
        self._symbols.enter_scope(f"method_{node.type_name}_{node.name}")
        loc = node.loc or SourceLocation(file=self._filename, line=1, col=1, end_col=1)
        param_hints = (node.annotations or {}).get("param_type_hints", [])
        param_types: list[PineType] = []
        param_specs: list = []
        for i, p in enumerate(node.params):
            hint = param_hints[i] if i < len(param_hints) else None
            # Only the receiver is required to be typed in Pine methods. Every
            # other omitted type is polymorphic per written call, exactly like
            # a regular UDF parameter; seeding it as FLOAT makes even a single
            # bool/int history call silently coerce through Series<double>.
            ptype = self._type_hint_to_pine(hint) if hint else PineType.UNKNOWN
            pspec = declared_param_specs[i]
            if i == 0 and hint in self._enum_defs:
                # An enum receiver passes its ordinal by value. Keep the
                # enum's own name for dispatch, not a C++ object reference.
                pspec = TypeSpec("enum", name=hint)
                ptype = PineType.INT
            elif is_builtin_enum(pspec):
                ptype = BUILTIN_ENUM_STORAGE[pspec.name]
            udt_self = (
                node.type_name
                if i == 0 and pspec is not None and pspec.kind == "udt"
                else None
            )
            param_types.append(ptype)
            param_specs.append(pspec)
            sym = Symbol(
                name=p, pine_type=ptype, is_series=False,
                is_var=False, is_const=False, const_value=None,
                scope=self._symbols.current_scope.name, loc=loc,
                udt_type_name=udt_self,
                type_spec=pspec or known_specs[i],
            )
            if pspec is not None and pspec.kind == "primitive":
                sym._pf_numeric_condition_type = ptype
                sym._pf_certain_type = ptype
                sym._pf_certain_declared = True
            setattr(sym, "_pf_parameter_owner", method_key)
            self._symbols.define(sym)
        receiver_used = (node.annotations or {}).get("receiver_used")
        if receiver_used is None:
            receiver_used = method_receiver_is_used(node)
        if node.params and not receiver_used:
            name = node.params[0]
            raise CompileError([Diagnostic(
                level=Level.ERROR,
                phase=Phase.ANALYZER,
                location=(node.annotations or {}).get("receiver_loc") or loc,
                message=f'The first method parameter "{name}" is never used in the method body.',
                hint="Use the first parameter or declare a function instead.",
            )])
        ret_type = PineType.VOID
        ta_start = len(self._ta_call_sites)
        old_global = self._global_scope
        self._global_scope = False
        self._enclosing_func_names.append(method_key)
        self._collection_scope_stack.append(method_key)
        previous_nested_ta_touched = self._nested_ta_touched
        self._nested_ta_touched = set()
        try:
            for stmt in node.body:
                ret_type = self._visit(stmt)
            result = self._callable_result(node, ret_type)
        finally:
            self._global_scope = old_global
            self._collection_scope_stack.pop()
            self._enclosing_func_names.pop()
            nested_touched = self._nested_ta_touched
            self._nested_ta_touched = previous_nested_ta_touched

        # UDT methods participate in the same stateful call graph as ordinary
        # UDFs. Preserve exact direct and borrowed TA ownership under the
        # canonical ``Type.method`` identity so written call sites can clone it.
        ta_end = len(self._ta_call_sites)
        exact_indices = sorted(
            set(range(ta_start, ta_end)) | set(nested_touched or ())
        )
        if exact_indices:
            self._func_ta_indices[method_key] = exact_indices
            self._func_ta_ranges[method_key] = (
                min(exact_indices), max(exact_indices) + 1
            )
            templates = self._func_ta_ctor_args.setdefault(method_key, {})
            for index in exact_indices:
                templates.setdefault(
                    index, list(self._ta_call_sites[index].ctor_args)
                )
        self._symbols.exit_scope()
        if result.udt_name is not None:
            self._func_udt_return_types[method_key] = result.udt_name
        self._record_tuple_result(method_key, result.shape)

        # Forward the parser-captured per-param defaults onto the FuncInfo so
        # codegen can fill in missing args at UDT-method call sites: ``s.scale()``
        # of ``method scale(Sample self, float by = 2)``.
        param_defaults = list((node.annotations or {}).get("param_defaults", []))
        # Pad to len(params) for safety when an older parser did not record
        # them (e.g., synthetic MethodDef nodes from tests).
        while len(param_defaults) < len(node.params):
            param_defaults.append(None)
        self._func_param_type_specs[method_key] = list(param_specs)
        fi = FuncInfo(
            name=method_key,
            param_types=param_types,
            return_type=result.pine_type,
            node=FuncDef(
                name=node.name,
                params=node.params,
                body=node.body,
                is_single_expr=node.is_single_expr,
                annotations=dict(node.annotations or {}),
                loc=node.loc,
            ),
            is_udt_method=True,
            udt_type_name=node.type_name,
            returns_tuple=result.shape is not None,
            tuple_element_count=result.shape.size if result.shape is not None else 0,
            param_defaults=param_defaults,
            param_type_specs=param_specs,
            return_type_spec=(TypeSpec.udt(result.udt_name)
                              if result.udt_name is not None else result.type_spec),
            udt_return_type=result.udt_name,
        )
        self._func_infos.append(fi)
        # A just-registered later sibling can resolve an earlier direct method
        # wrapper before the next source statement is analyzed.
        self._refresh_direct_typed_method_wrapper_returns()
        return PineType.VOID

    # ------------------------------------------------------------------
    # Control flow
    # ------------------------------------------------------------------

    def _enter_branch_scope(self, body: list[ASTNode], name: str) -> bool:
        """Open a scope for a branch that declares a name declared around it.

        ``for`` and ``for in`` always open one. An if, while or switch branch
        shares the scope around it, so a declaration in it would take the
        place of the outer variable for everything behind the branch. Every
        other branch keeps the established analysis path.
        """
        scoped = any(
            (id(stmt), declared) in self._block_namesakes
            for stmt in body if isinstance(stmt, (VarDecl, TupleAssign))
            for declared in (
                stmt.names if isinstance(stmt, TupleAssign) else (stmt.name,)
            )
        )
        if scoped:
            # A callable's symbols are looked up by the name of its scope.
            self._symbols.enter_scope(
                self._symbols.current_scope.name
                if self._collection_scope_stack else name
            )
        return scoped

    def _exit_branch_scope(self) -> None:
        """Close a branch. Its variables stay known by their declarations."""
        for name, symbol in self._symbols.current_scope.symbols.items():
            self._closed_block_symbols[
                getattr(symbol, "_pf_decl_node_id", None), name
            ] = symbol
        self._symbols.exit_scope()

    def _certain_scalar_type(self, node: ASTNode) -> PineType:
        """Return a scalar type only when the syntax proves it.

        Uninventoried member access stays unknown: legacy namespace types
        do not always describe emitted values. Inventoried typed constants,
        declaration hints, literals, builtin numeric series,
        comparisons, logical results, arithmetic over proven numeric values,
        and the small set of scalar casts and builtin calls are reliable.
        """
        constant = self._builtin_constant_info(node)
        if constant is not None:
            return constant.storage_type
        if isinstance(node, NumberLiteral):
            return PineType.FLOAT if isinstance(node.value, float) else PineType.INT
        if isinstance(node, StringLiteral):
            return PineType.STRING
        if isinstance(node, BoolLiteral):
            return PineType.BOOL
        if isinstance(node, ColorLiteral) or (
            isinstance(node, MemberAccess)
            and ValueBindings.namespace_name(node.object) == "color"
            and node.member in COLOR_CONSTANT_VALUES
        ):
            return PineType.COLOR
        if isinstance(node, NaLiteral):
            return PineType.NA
        if isinstance(node, Identifier):
            # The last value of an arm can be asked for after the arm has closed,
            # and the next arm can give its name to a variable of another type.
            binding = (self._value_bindings.ctor_binding(node)
                       if self._scalar_declarations else None)
            sym = self._scalar_declarations.get(binding[0]) if binding is not None else None
            if sym is None:
                sym = self._identifier_symbol(node)
            builtin_type = getattr(
                sym, "_pf_builtin_condition_type", PineType.UNKNOWN
            )
            if builtin_type in {
                PineType.INT, PineType.FLOAT, PineType.BOOL,
                PineType.STRING, PineType.NA,
            }:
                return builtin_type
            certain_type = getattr(sym, "_pf_certain_type", PineType.UNKNOWN)
            if certain_type != PineType.UNKNOWN:
                if (
                    node.name in self._condition_reassigned_names
                    and not getattr(sym, "_pf_certain_declared", False)
                ):
                    return PineType.UNKNOWN
                return certain_type
            numeric_type = getattr(
                sym, "_pf_numeric_condition_type", PineType.UNKNOWN
            )
            if numeric_type in (PineType.INT, PineType.FLOAT):
                return numeric_type
            return PineType.UNKNOWN
        if isinstance(node, UnaryOp):
            if node.op == "not":
                return PineType.BOOL
            if node.op in ("+", "-"):
                operand_type = self._certain_scalar_type(node.operand)
                return (
                    operand_type
                    if operand_type in (PineType.INT, PineType.FLOAT)
                    else PineType.UNKNOWN
                )
            return PineType.UNKNOWN
        if isinstance(node, Subscript):
            return self._certain_scalar_type(node.object)
        if isinstance(node, BinOp):
            if node.op in ("==", "!=", ">", "<", ">=", "<=", "and", "or"):
                return PineType.BOOL
            left_type = self._certain_scalar_type(node.left)
            right_type = self._certain_scalar_type(node.right)
            if node.op == "+" and (
                left_type == PineType.STRING or right_type == PineType.STRING
            ):
                return PineType.STRING
            numeric = (PineType.INT, PineType.FLOAT)
            if left_type in numeric and right_type in numeric:
                if node.op == "/" or PineType.FLOAT in (left_type, right_type):
                    return PineType.FLOAT
                if node.op in ("+", "-", "*", "%"):
                    return PineType.INT
            return PineType.UNKNOWN
        if isinstance(node, FuncCall):
            callee = node.callee
            if isinstance(callee, Identifier):
                return {
                    "int": PineType.INT,
                    "float": PineType.FLOAT,
                    "bool": PineType.BOOL,
                    "string": PineType.STRING,
                    "na": PineType.BOOL,
                }.get(callee.name, PineType.UNKNOWN)
            if (
                isinstance(callee, MemberAccess)
                and isinstance(callee.object, Identifier)
                and not ValueBindings.has_value_binding(callee.object)
            ):
                if callee.object.name == "math":
                    # These three keep the type of their arguments.
                    values = (*node.args, *node.kwargs.values())
                    if (callee.member in ("abs", "max", "min") and values
                            and all(map(self._is_known_int_argument, values))):
                        return PineType.INT
                    math_type = sigs.get_return_type(
                        "math",
                        callee.member,
                        len(node.args) + len(node.kwargs),
                    )
                    return (
                        math_type
                        if math_type != PineType.UNKNOWN
                        else PineType.FLOAT
                    )
                if callee.object.name == "str":
                    if callee.member in ("contains", "startswith", "endswith"):
                        return PineType.BOOL
                    if callee.member in ("length", "pos"):
                        return PineType.INT
                    if callee.member == "tonumber":
                        return PineType.FLOAT
                return sigs.NAMESPACE_RESULTS.get(
                    (callee.object.name, callee.member), PineType.UNKNOWN)
            return PineType.UNKNOWN
        return PineType.UNKNOWN

    def _is_known_int_argument(self, node: ASTNode) -> bool:
        """Whether a math argument is known to be an int; unknown is not."""
        proven = self._certain_scalar_type(node)
        if proven != PineType.UNKNOWN:
            return proven == PineType.INT
        # A partial analyzer that only reads types has no sources to ask.
        sources = getattr(self, "_loop_type_sources", None)
        if sources is None:
            return False
        # The written sources follow conditionals, inputs, script functions,
        # array elements, loop counters and later float writes.
        spec = argument_value_spec(
            node, sources, self._value_bindings.declaration_bindings,
        )
        if spec is None:
            # A record field or a map or matrix element has its declared type.
            spec = self._operator_operand_type(node)
        return spec in (TypeSpec.primitive("int"), TypeSpec.primitive("int64"))

    def _numeric_condition_type(self, node: ASTNode) -> PineType:
        """Prove numeric or missing syntax without legacy fallback types."""
        if isinstance(node, NaLiteral):
            return PineType.NA
        if isinstance(node, Identifier):
            sym = self._symbols.resolve(node.name)
            binding_scope = self._identifier_binding_scopes.get(id(node))
            if sym is not None and binding_scope is not None and sym.scope != binding_scope:
                return PineType.UNKNOWN
            builtin_type = getattr(sym, "_pf_builtin_condition_type", PineType.UNKNOWN)
            if builtin_type in (PineType.INT, PineType.FLOAT):
                return builtin_type
            if node.name in self._condition_reassigned_names:
                return PineType.UNKNOWN
            return getattr(sym, "_pf_numeric_condition_type", PineType.UNKNOWN)
        if isinstance(node, NumberLiteral):
            return PineType.FLOAT if isinstance(node.value, float) else PineType.INT
        if isinstance(node, UnaryOp) and node.op == "-":
            return self._numeric_condition_type(node.operand)
        if isinstance(node, BinOp) and node.op in ("+", "-", "*", "/", "%"):
            left = self._numeric_condition_type(node.left)
            right = self._numeric_condition_type(node.right)
            if left in (PineType.INT, PineType.FLOAT) and right in (
                PineType.INT, PineType.FLOAT,
            ):
                return (
                    PineType.FLOAT if node.op == "/" or PineType.FLOAT in (left, right)
                    else PineType.INT
                )
        return PineType.UNKNOWN

    def _statement_condition_type(self, node: ASTNode) -> PineType:
        """Prove statement conditions without changing binding or receiver facts."""
        numeric = (PineType.INT, PineType.FLOAT)
        if isinstance(node, (Identifier, NumberLiteral, NaLiteral)):
            result = self._numeric_condition_type(node)
            if result != PineType.UNKNOWN:
                return result
            if isinstance(node, Identifier):
                symbol = self._symbols.resolve(node.name)
                binding_scope = self._identifier_binding_scopes.get(id(node))
                if (symbol is not None and binding_scope is not None
                        and symbol.scope != binding_scope):
                    return PineType.UNKNOWN
                if getattr(symbol, "_pf_certain_declared", False):
                    result = self._certain_scalar_type(node)
                    return (
                        result if result in (*numeric, PineType.BOOL)
                        else PineType.UNKNOWN
                    )
        if isinstance(node, UnaryOp) and node.op == "-":
            operand = self._statement_condition_type(node.operand)
            return operand if operand in numeric else PineType.UNKNOWN
        if isinstance(node, BinOp) and node.op in ("+", "-", "*", "/", "%"):
            left = self._statement_condition_type(node.left)
            right = self._statement_condition_type(node.right)
            if left in numeric and right in numeric:
                return (
                    PineType.FLOAT if node.op == "/" or PineType.FLOAT in (left, right)
                    else PineType.INT
                )
            return PineType.UNKNOWN
        member = node.callee if isinstance(node, FuncCall) else node
        if isinstance(member, MemberAccess) and isinstance(member.object, Identifier):
            namespace = member.object.name
            binding = self._symbols.resolve(namespace)
            if binding is not None and (
                hasattr(binding, "_pf_decl_node_id")
                or getattr(binding, "_pf_parameter_owner", None)
            ):
                return PineType.UNKNOWN
            if isinstance(node, MemberAccess):
                result = sigs.get_variable_type(namespace, member.member)
                return (
                    result if result in (*numeric, PineType.BOOL)
                    else PineType.UNKNOWN
                )
            if isinstance(node, FuncCall) and namespace == "ta":
                intrinsic = sigs.get_intrinsic(namespace, member.member)
                if intrinsic is None:
                    return PineType.UNKNOWN
                structured = self._type_spec_from_expr(node)
                if structured is not None and structured.kind != "primitive":
                    return PineType.UNKNOWN
                # Compute each argument once, outside the overload loop: nested
                # overloaded calls must not multiply the proof's traversal.
                argument_types = {}
                if len(intrinsic.signatures) > 1:
                    argument_types = {
                        id(arg): self._statement_condition_type(arg)
                        for arg in (*node.args, *node.kwargs.values())
                    }
                    if PineType.UNKNOWN in argument_types.values():
                        return PineType.UNKNOWN
                results = set()
                for signature in intrinsic.signatures:
                    names = [param.name for param in signature.params]
                    if (len(node.args) > len(names)
                            or not node.kwargs.keys() <= set(names[len(node.args):])):
                        continue
                    arguments = dict(zip(names, node.args))
                    arguments.update(node.kwargs)
                    if any(
                        param.default is None and param.name not in arguments
                        for param in signature.params
                    ):
                        continue
                    if argument_types and any(
                        argument_types[id(arguments[param.name])] != param.pine_type
                        and not (
                            param.pine_type == PineType.FLOAT
                            and argument_types[id(arguments[param.name])] == PineType.INT
                        )
                        for param in signature.params if param.name in arguments
                    ):
                        continue
                    results.add(
                        PineType.UNKNOWN if signature.returns_tuple
                        else signature.return_type
                    )
                if len(results) == 1:
                    result = next(iter(results))
                    if result in (*numeric, PineType.BOOL):
                        return result
                return PineType.UNKNOWN
        # Comparisons, logical expressions and explicit bool conversions can
        # select a bool overload; their operands retain the operator checks.
        if self._certain_scalar_type(node) == PineType.BOOL:
            return PineType.BOOL
        return PineType.UNKNOWN

    def _visit_IfStmt(self, node: IfStmt) -> PineType:
        old_global = self._global_scope
        self._global_scope = False
        try:
            self._visit(node.condition)
            condition_type = self._statement_condition_type(node.condition)
            condition_spec = (
                None if condition_type == PineType.UNKNOWN
                else TypeSpec.primitive(condition_type.value)
            )
            _, mismatch = resolve_operator("?:", (condition_spec, None, None))
            if mismatch == 0 and self._is_source_form(node):
                self._error(
                    "An if condition must have bool type; "
                    f"found {condition_type.value}.",
                    self._operator_operand_location(node.condition) or node.loc,
                )
            body_type = PineType.VOID
            body_scoped = self._enter_branch_scope(node.body, "top_if")
            self._block_node_stack.append(node.body)
            try:
                for stmt in node.body:
                    body_type = self._visit(stmt)
            finally:
                self._block_node_stack.pop()
                if body_scoped:
                    self._exit_branch_scope()
            if node.else_body:
                else_scoped = self._enter_branch_scope(
                    node.else_body, "top_else"
                )
                self._block_node_stack.append(node.else_body)
                try:
                    else_type = PineType.VOID
                    for stmt in node.else_body:
                        else_type = self._visit(stmt)
                finally:
                    self._block_node_stack.pop()
                    if else_scoped:
                        self._exit_branch_scope()
            else:
                else_type = PineType.NA
        finally:
            self._global_scope = old_global
        arms = [
            (self._selection_terminal_expr(node.body), body_type),
            (self._selection_terminal_expr(node.else_body), else_type),
        ]
        self._check_bool_na_selection(node, arms)
        # If used as expression (x = if ...), return last expr type
        if self._selection_node_is_na(arms[0][0]):
            body_type = unify_pine_types(PineType.NA, else_type)
        return self._block_choice_type(node, arms, body_type)

    def _block_choice_type(
        self, node: IfStmt | SwitchStmt,
        arms: list[tuple[ASTNode | None, PineType]], otherwise: PineType,
    ) -> PineType:
        """The type of an if or a switch as a value, from all of its arms.

        A decimal in any arm makes the whole choice a decimal, as in ``?:``.
        Each written arm's type stays on the node for the generator; it is
        UNKNOWN where only a call's own arguments can tell it. Such an arm may
        be a decimal, so a whole number beside it leaves the choice open.
        """
        value_type = getattr(self, "_arm_value_type", None)
        sources = getattr(self, "_loop_type_sources", None)
        if value_type is None and sources is not None:
            value_type = self._arm_value_type = argument_value_query(
                sources, self._value_bindings.declaration_bindings, {},
            )
        whole = otherwise == PineType.INT
        decimal = unproven = False
        kinds = []
        for arm, visited in arms:
            if arm is None:
                continue
            loop = id(arm) in self._loop_value_types
            visited = self._loop_value_types.get(id(arm), visited)
            spec = None
            if (value_type is not None and not loop
                    and not isinstance(arm, (IfStmt, SwitchStmt))):
                spec = value_type(arm)
                if (spec is None and otherwise == PineType.INT
                        and visited in (PineType.UNKNOWN, PineType.VOID)):
                    # An element or a field that the visitor has no type for.
                    spec = (self._stored_value_spec(arm)
                            if isinstance(arm, (VarDecl, Assignment))
                            else self._type_spec_from_expr(arm))
            # A tuple has a type for each of its values, and none of its own.
            kind = self._primitive_pine_type_from_spec(
                spec if isinstance(spec, TypeSpec) else None)
            known = visited if kind == PineType.UNKNOWN else kind
            whole |= known == PineType.INT
            decimal |= known == PineType.FLOAT
            unproven |= spec is None and known in (PineType.UNKNOWN, PineType.VOID)
            if kind == PineType.UNKNOWN and (
                    visited in (PineType.INT, PineType.BOOL, PineType.STRING, PineType.COLOR)
                    or (visited == PineType.FLOAT
                        and (loop or isinstance(arm, Assignment)))):
                kind = visited
            kinds.append(kind)
        node.annotations = {**(node.annotations or {}), "pf_arm_types": tuple(kinds)}
        if whole and decimal and otherwise in (PineType.INT, PineType.NA):
            return PineType.FLOAT
        if unproven and otherwise == PineType.INT:
            return PineType.UNKNOWN
        return otherwise

    def _visit_ForStmt(self, node: ForStmt) -> PineType:
        # The start is outside this loop's binder. Record its lexical reads
        # before defining a same-named counter for the end, step and body.
        start_global = self._global_scope
        self._global_scope = False
        try:
            self._visit(node.start)
        finally:
            self._global_scope = start_global
        outer_symbol = self._symbols.resolve(node.var)
        outer_spec = (
            getattr(outer_symbol, "type_spec", None)
            if outer_symbol is not None
            else self._collection_types.get(node.var)
        )
        self._symbols.enter_scope("for")
        loc = node.loc or SourceLocation(file=self._filename, line=1, col=1, end_col=1)

        sources = getattr(self, "_loop_type_sources", None)
        if sources is None:
            sources = self._loop_type_sources = LoopTypeSources(self._ast)
        # A call can come after this loop. The lexical pass has already
        # bound its arguments and the parameters they may pass on.
        bindings = self._value_bindings.declaration_bindings
        start_type = sources.start_type(node.start, bindings)

        def set_type(counter_type: PineType) -> None:
            """Give the counter the type of its start, as TradingView does: one
            that starts at half an int is an int, too, and holds the half."""
            if start_type == TypeSpec.primitive("int"):
                counter_type = PineType.INT
            sym.pine_type, sym.type_spec = counter_type, TypeSpec.primitive(counter_type.value)

        sym = Symbol(
            name=node.var,
            pine_type=PineType.INT,
            is_series=False,
            is_var=False,
            is_const=False,
            const_value=None,
            scope="for",
            loc=loc,
            type_spec=TypeSpec.primitive("int"),
        )
        if self._type_spec_contains_map(outer_spec):
            setattr(sym, "_pf_shadows_map_state", True)
        self._symbols.define(sym)
        setattr(sym, "_pf_decl_node_id", id(node))
        setattr(sym, "_pf_decl_binding_name", node.var)
        setattr(sym, "_pf_decl_node", node)
        # The end and the step can read the counter before its loop is known.
        set_type(sources.bound_loops[id(node.start)].counter_type or (
            PineType.FLOAT if start_type == TypeSpec.primitive("float") else PineType.INT))

        old_global = self._global_scope
        self._global_scope = False
        self._block_node_stack.append(node)
        try:
            self._visit(node.end)
            if node.step:
                self._visit(node.step)
            # Both header slots now have their source-scope bindings recorded.
            notes = node.annotations or {}
            self._for_counter_types[id(node.start)] = for_counter_type(
                node.start, sources,
                bindings, self._identifier_binding_scopes,
                step=node.step, counter_name=node.var,
                step_location=notes.get(
                    "for_step_location", (node.step.loc if node.step else None) or loc,
                ),
            )
            set_type(self._for_counter_types[id(node.start)])
            body_type = PineType.VOID
            for stmt in node.body:
                body_type = self._visit(stmt)
            value_type = self._loop_value_type(node, body_type)
        finally:
            self._block_node_stack.pop()
            self._global_scope = old_global

        self._symbols.exit_scope()
        return value_type

    def _visit_ForInStmt(self, node) -> PineType:
        old_global = self._global_scope
        self._global_scope = False
        self._block_node_stack.append(node)
        try:
            self._visit(node.iterable)
            iterable_spec = self._type_spec_from_expr(node.iterable)
            element_spec = for_in_element_spec(iterable_spec)
            tuple_specs: list[TypeSpec | None] = []
            if iterable_spec is not None and iterable_spec.kind == "map":
                tuple_specs = [iterable_spec.key, iterable_spec.value]
            elif element_spec is not None:
                tuple_specs = [TypeSpec.primitive("int"), element_spec]
            self._symbols.enter_scope("for_in")
            if node.var:
                self._check_object_name(node, node.var, element_spec)
                loc = node.loc or SourceLocation(file=self._filename, line=1, col=1, end_col=1)
                pine_type = self._element_pine_type(element_spec)
                if pine_type == PineType.VOID:
                    pine_type = PineType.FLOAT
                outer_symbol = self._symbols.resolve(node.var)
                outer_spec = (
                    getattr(outer_symbol, "type_spec", None)
                    if outer_symbol is not None
                    else self._collection_types.get(node.var)
                )
                sym = Symbol(
                    name=node.var, pine_type=pine_type, is_series=False,
                    is_var=False, is_const=False, const_value=None,
                    scope=self._symbols.current_scope.name, loc=loc,
                    type_spec=element_spec,
                )
                if self._type_spec_contains_map(outer_spec):
                    setattr(sym, "_pf_shadows_map_state", True)
                self._symbols.define(sym)
                setattr(sym, "_pf_decl_node_id", id(node))
                setattr(sym, "_pf_decl_binding_name", node.var)
                setattr(sym, "_pf_decl_node", node)
            if node.vars:
                loc = node.loc or SourceLocation(file=self._filename, line=1, col=1, end_col=1)
                for idx, v in enumerate(node.vars):
                    binder_spec = (
                        tuple_specs[idx]
                        if idx < len(tuple_specs)
                        else None
                    )
                    self._check_object_name(node, v, binder_spec)
                    pine_type = self._element_pine_type(binder_spec)
                    if pine_type == PineType.VOID:
                        pine_type = PineType.FLOAT
                    outer_symbol = self._symbols.resolve(v)
                    outer_spec = (
                        getattr(outer_symbol, "type_spec", None)
                        if outer_symbol is not None
                        else self._collection_types.get(v)
                    )
                    sym = Symbol(
                        name=v, pine_type=pine_type, is_series=False,
                        is_var=False, is_const=False, const_value=None,
                        scope=self._symbols.current_scope.name, loc=loc,
                        type_spec=binder_spec,
                    )
                    if self._type_spec_contains_map(outer_spec):
                        setattr(sym, "_pf_shadows_map_state", True)
                    self._symbols.define(sym)
                    setattr(sym, "_pf_decl_node_id", id(node))
                    setattr(sym, "_pf_decl_binding_name", v)
                    setattr(sym, "_pf_decl_node", node)
            body_type = PineType.VOID
            for stmt in node.body:
                body_type = self._visit(stmt)
            value_type = self._loop_value_type(node, body_type)
            self._symbols.exit_scope()
        finally:
            self._block_node_stack.pop()
            self._global_scope = old_global
        return value_type

    def _visit_WhileStmt(self, node: WhileStmt) -> PineType:
        old_global = self._global_scope
        self._global_scope = False
        body_scoped = self._enter_branch_scope(node.body, "top_while")
        self._block_node_stack.append(node)
        try:
            self._visit(node.condition)
            condition_type = self._statement_condition_type(node.condition)
            if (
                condition_type == PineType.UNKNOWN
                and isinstance(node.condition, Identifier)
            ):
                symbol = self._symbols.resolve(node.condition.name)
                # Reassignment cannot change an explicitly declared scalar type.
                if getattr(symbol, "_pf_certain_declared", False):
                    condition_type = self._certain_scalar_type(node.condition)
            condition_spec = (
                None if condition_type == PineType.UNKNOWN
                else TypeSpec.primitive(condition_type.value)
            )
            _, mismatch = resolve_operator("?:", (condition_spec, None, None))
            if mismatch == 0 and self._is_source_form(node):
                self._error(
                    'The condition of the "while" statement must evaluate '
                    'to a "bool" value.',
                    self._operator_operand_location(node.condition) or node.loc,
                )
            body_type = PineType.VOID
            for stmt in node.body:
                body_type = self._visit(stmt)
            value_type = self._loop_value_type(node, body_type)
        finally:
            self._block_node_stack.pop()
            if body_scoped:
                self._exit_branch_scope()
            self._global_scope = old_global
        return value_type

    def _visit_SwitchStmt(self, node: SwitchStmt) -> PineType:
        old_global = self._global_scope
        self._global_scope = False
        try:
            if node.expr:
                self._visit(node.expr)
            result_type = PineType.VOID
            branch_types: list[tuple[ASTNode | None, PineType]] = []
            # Asked in each arm: the next one can give a name of this one to a
            # variable of another type.
            certain_types: list[PineType] = []
            for case_expr, case_body in node.cases:
                if case_expr:
                    self._visit(case_expr)
                    if node.expr is not None:
                        self._check_operator_operands(
                            node, "==", (node.expr, case_expr),
                        )
                case_scoped = self._enter_branch_scope(
                    case_body, "top_switch_case"
                )
                self._block_node_stack.append(case_body)
                try:
                    for stmt in case_body:
                        result_type = self._visit(stmt)
                    branch_types.append((
                        self._selection_terminal_expr(case_body), result_type,
                    ))
                    certain_types.append(
                        self._certain_scalar_type(branch_types[-1][0]))
                finally:
                    self._block_node_stack.pop()
                    if case_scoped:
                        self._exit_branch_scope()
            if node.default_body:
                default_scoped = self._enter_branch_scope(
                    node.default_body, "top_switch_default"
                )
                self._block_node_stack.append(node.default_body)
                try:
                    default_type = PineType.VOID
                    for stmt in node.default_body:
                        default_type = self._visit(stmt)
                    branch_types.append((
                        self._selection_terminal_expr(node.default_body),
                        default_type,
                    ))
                    certain_types.append(
                        self._certain_scalar_type(branch_types[-1][0]))
                finally:
                    self._block_node_stack.pop()
                    if default_scoped:
                        self._exit_branch_scope()
            else:
                branch_types.append((None, PineType.NA))
        finally:
            self._global_scope = old_global
        self._check_bool_na_selection(node, branch_types)
        if self._is_source_form(node):
            self._check_block_types(node, [
                (terminal, certain_type)
                for (terminal, _), certain_type in zip(branch_types, certain_types)
            ])
        # If used as expression (x = switch ...), return last expr type
        if any(self._selection_node_is_na(arm) for arm, _ in branch_types):
            concrete = [
                ptype for arm, ptype in branch_types
                if not self._selection_node_is_na(arm)
            ]
            if concrete and all(ptype == concrete[0] for ptype in concrete):
                result_type = concrete[0]
        return self._block_choice_type(node, branch_types, result_type)

    def _check_block_types(
        self, node: IfStmt | SwitchStmt,
        blocks: list[tuple[ASTNode | None, PineType]],
    ) -> None:
        """Refuse blocks whose values have no type in common. A block without
        a sure type is taken."""
        known = [(value, kind) for value, kind in blocks
                 if value is not None
                 and kind not in (PineType.UNKNOWN, PineType.NA, PineType.VOID)]
        for value, certain_type in known[1:]:
            first_type = known[0][1]
            if (certain_type != first_type
                    and not {certain_type, first_type} <= {PineType.INT, PineType.FLOAT}):
                self._error(
                    "Return type of one of the \"if\" or \"switch\" "
                    "blocks is not compatible with return type of "
                    f"other block(s) ({first_type.value}, {certain_type.value}).",
                    value.loc or node.loc,
                )

    def _check_declared_if(self, node: IfStmt) -> None:
        """Hold the blocks of an ``if`` that a declaration takes its value from
        to one type. Only a bool beside a float is recorded; every other pair
        is taken."""
        if not self._is_source_form(node):
            return
        blocks = []
        for value in reversed(list(_results(node))):
            if self._number_type(value) == TypeSpec.primitive("float"):
                blocks.append((value, PineType.FLOAT))
            elif self._certain_scalar_type(value) == PineType.BOOL:
                blocks.append((value, PineType.BOOL))
        self._check_block_types(node, blocks)

    def _visit_BreakStmt(self, node: BreakStmt) -> PineType:
        return PineType.VOID

    def _visit_ContinueStmt(self, node: ContinueStmt) -> PineType:
        return PineType.VOID

    # ------------------------------------------------------------------
    # Expression wrapper
    # ------------------------------------------------------------------

    def _visit_ExprStmt(self, node: ExprStmt) -> PineType:
        return self._visit(node.expr)

    # ------------------------------------------------------------------
    # Expression visitors
    # ------------------------------------------------------------------

    @staticmethod
    def _operator_operand_location(node: ASTNode) -> SourceLocation | None:
        """Locate an operand's first token, rather than its call or member suffix."""
        if isinstance(node, FuncCall):
            return Analyzer._operator_operand_location(node.callee)
        if isinstance(node, (MemberAccess, Subscript)):
            return Analyzer._operator_operand_location(node.object)
        if isinstance(node, BinOp):
            return Analyzer._operator_operand_location(node.left)
        if isinstance(node, Ternary):
            return Analyzer._operator_operand_location(node.condition)
        return node.loc

    def _operator_operand_type(
        self, node: ASTNode,
        parameter_types: dict[str, PineType | TypeSpec] | None = None,
    ) -> TypeSpec | None:
        """Use lexical type facts and written-call facts, never a float fallback."""
        return OperatorTypeQuery(self, parameter_types)._operand_type(node)

    def _operator_operand_type_uncached(
        self, node: ASTNode,
        parameter_types: dict[str, PineType | TypeSpec] | None,
        query: OperatorTypeQuery,
    ) -> TypeSpec | None:
        """Resolve an operand using the current expression query's memo."""
        constant = self._builtin_constant_info(node)
        if constant is not None:
            return constant.type_spec
        if ValueBindings.names_namespace(node):
            return None
        if isinstance(node, Identifier) and parameter_types is not None:
            if node.name in parameter_types:
                ptype = parameter_types[node.name]
                if isinstance(ptype, TypeSpec):
                    return ptype
                # Primitive return inference also carries coarse PineType
                # slots. Only a structured fact carries operator certainty.
                return None
        if isinstance(node, Identifier):
            sym = self._identifier_symbol(node)
            if sym is not None and sym.enum_type_name is not None:
                return TypeSpec("enum", name=sym.enum_type_name)
            declaration = getattr(sym, "_pf_decl_node_id", None)
            if declaration in self._operator_types_by_node:
                # An explicitly unresolved initializer must not acquire the
                # legacy scalar inference default through its binding. Its
                # structured value family remains an independent proof.
                result = self._operator_types_by_node[declaration]
                if result is not None:
                    return result
                if sym.type_spec is not None and sym.type_spec.kind != "primitive":
                    return sym.type_spec
                return None
        if isinstance(node, MemberAccess) and isinstance(node.object, Identifier):
            if node.object.name in self._enum_defs:
                return TypeSpec("enum", name=node.object.name)
        if (isinstance(node, MemberAccess)
                and any(node.member in names for names in self._udt_table_fields.values())):
            owner = query._operand_type(node.object)
            if (owner is not None and owner.kind == "udt"
                    and node.member in self._udt_table_fields.get(owner.name, ())):
                return reference_value_type("table")
        if isinstance(node, FuncCall):
            callee = node.callee
            if isinstance(callee, MemberAccess) and isinstance(callee.object, Identifier):
                ns = callee.object.name
                if ns in {"input", "str", "math", "ta", "table"}:
                    if ValueBindings.namespace_name(
                            callee.object, symbol=self._symbols.resolve(ns)) is None:
                        return None
                    if ns == "table" and callee.member in {"new", "copy"}:
                        return reference_value_type(ns)
                    result = builtin_result(
                        sigs.get_intrinsic(ns, callee.member), node, query._operand_type,
                    )
                    if result is not None:
                        return result
                    # The structured return contract can prove a collection
                    # even when no scalar result rule applies.
                    result = query._type_spec_from_expr(node)
                    return result if result is not None and result.kind != "primitive" else None
            if isinstance(callee, Identifier) and callee.name in {"nz", "fixnan", "input"}:
                return None
        if isinstance(node, Subscript):
            if isinstance(node.object, Subscript):
                # Nested history is decided by the subscript checker.
                return None
            receiver = query._operand_type(node.object)
            if receiver is None:
                return None
            if receiver.kind in {"array", "matrix", "map"}:
                # Every history value retains its domain, even if its runtime
                # history is unsupported. Assignment targets retain the
                # separate legacy element-lvalue lowering.
                return (
                    receiver
                    if not self._history_checker().is_assignment_target(node) else None
                )
            return receiver
        if isinstance(node, (IfStmt, SwitchStmt)):
            bodies = (
                [node.body, node.else_body] if isinstance(node, IfStmt)
                else [body for _, body in node.cases] + [node.default_body]
            )
            result = None
            for body in bodies:
                terminal = self._selection_terminal_expr(body)
                if terminal is None:
                    continue
                arm = query._operand_type(terminal)
                if arm is None:
                    return None
                if result is None:
                    result = arm
                else:
                    result = join_value_types(result, arm)
                    if result is None:
                        return None
            return result
        if isinstance(node, (BinOp, UnaryOp, Ternary)):
            if isinstance(node, BinOp):
                # A comparison always produces bool, including when an
                # operand's family is open or its own constraint fails.
                if node.op in {"==", "!=", "<", "<=", ">", ">="}:
                    return TypeSpec.primitive("bool")
                op, operands = node.op, (node.left, node.right)
            elif isinstance(node, UnaryOp):
                op, operands = node.op, (node.operand,)
            else:
                if parameter_types is None and id(node) in self._operator_types_by_node:
                    return self._operator_types_by_node[id(node)]
                op, operands = "?:", (node.condition, node.true_val, node.false_val)
            result, _ = resolve_operator(op, tuple(
                query._operand_type(expr)
                for expr in operands
            ))
            # A parent checks the same selection again. Keep its answer only
            # when all three inputs are already stable facts of this syntax.
            if (op == "?:" and parameter_types is None
                    and all(id(expr) in self._operator_types_by_node for expr in operands)):
                self._operator_types_by_node[id(node)] = result
            return result
        cached = (
            self._operator_types_by_node.get(id(node))
            if parameter_types is None or isinstance(node, Identifier) else None
        )
        if cached is not None:
            return cached
        result = None
        if isinstance(node, Identifier):
            sym = self._identifier_symbol(node)
            result = self._operator_types_by_node.get(
                getattr(sym, "_pf_decl_node_id", None)
            )
        if result is None:
            if self._is_color_constructor(node):
                result = TypeSpec.primitive("color")
            else:
                certain = (
                    PineType.UNKNOWN if isinstance(node, Subscript)
                    else self._certain_scalar_type(node)
                )
                if certain not in {PineType.UNKNOWN, PineType.VOID}:
                    result = TypeSpec.primitive(certain.value)
        if result is None and isinstance(node, Identifier):
            sym = self._identifier_symbol(node)
            result = self._operator_types_by_node.get(
                getattr(sym, "_pf_decl_node_id", None)
            )
            if result is None and sym is not None and sym.type_spec is not None:
                # Structured metadata and declared parameters are exact; legacy
                # scalar slots can contain inference defaults.
                if (sym.type_spec.kind != "primitive"
                        or getattr(sym, "_pf_parameter_owner", None)):
                    result = sym.type_spec
        if result is None and isinstance(node, (MemberAccess, FuncCall, Subscript)):
            result = query._type_spec_from_expr(node)
            if isinstance(node, FuncCall) and result is not None and result.kind == "primitive":
                # A definition-wide callable result is legacy inference.
                # Collection accessors instead have a declared element slot.
                callee = node.callee
                receiver = None
                if isinstance(callee, MemberAccess):
                    receiver = (
                        node.args[0] if isinstance(callee.object, Identifier)
                        and callee.object.name in {"array", "matrix", "map"} and node.args
                        else callee.object
                    )
                receiver_type = (
                    query._operand_type(receiver)
                    if receiver is not None else None
                )
                receiver_name = method_receiver_type_name(receiver_type)
                authored_method = (
                    isinstance(callee, MemberAccess)
                    and f"{receiver_name}.{callee.member}" in self._method_signatures
                )
                if (
                    receiver_type is None
                    or not isinstance(callee, MemberAccess)
                    or sigs.method_result(receiver_type.kind, callee.member) != sigs.ELEMENT
                    or authored_method
                ):
                    result = None
        if result is None and isinstance(node, FuncCall):
            callee = node.callee
            if isinstance(callee, Identifier):
                ptype = self._type_hint_to_pine(callee.name)
                if ptype != PineType.UNKNOWN:
                    result = TypeSpec.primitive(ptype.value)
            # Request result caches are registration/storage information, not
            # an exact operator-domain proof for a payload in another context.
        if result in {TypeSpec.primitive("void"), TypeSpec.primitive("unknown")}:
            result = None
        if result is not None and parameter_types is None:
            self._operator_types_by_node[id(node)] = result
        return result

    def _operator_operand_description(self, node: ASTNode, spec: TypeSpec | None) -> str:
        """Name a call's result with its receiver, as history diagnostics do."""
        if spec is None:
            return "unresolved"
        if isinstance(node, FuncCall):
            callee = self._quote(node.callee)
            receiver = next(iter(node.args or node.kwargs.values()), None)
            label = self._quote(receiver) if receiver is not None else ""
            return f"{spec} ({callee}({label}))"
        return str(spec)

    def _check_operator_operands(
        self, node: ASTNode, op: str, operands: tuple[ASTNode, ...],
        parameter_types: dict[str, PineType | TypeSpec] | None = None,
    ) -> bool:
        """Resolve all operator domains through the shared overload table."""
        if not self._is_source_form(node):
            return False
        if op in COMPARISONS:
            # Only the first comparison can take two numbers (or two texts,
            # references, ...). The groups in a shallow tree are not pairs
            # the script compared. Check the written steps at the root.
            if is_chain_part(node):
                return False
            if is_long_chain(node):
                (_, left), *rest = chain_operands(node)
                for operator, right in rest:
                    self._check_one_operator(node, operator, (left, right), parameter_types)
                    # Every comparison gives a bool at the same source location.
                    left = node
                return False
        return self._check_one_operator(node, op, operands, parameter_types)

    def _check_one_operator(self, node, op, operands, parameter_types) -> bool:
        types = tuple(
            self._operator_operand_type(expr, parameter_types) for expr in operands
        )
        # Direct na equality is a separate Pine restriction, not an overload.
        if len(operands) == 2 and op in ("==", "!="):
            for operand in operands:
                if isinstance(operand, NaLiteral) and self._is_source_form(operand):
                    self._error(
                        'Cannot compare a value to "na" directly. '
                        'Use the "na()" function instead.',
                        self._operator_operand_location(operands[0]),
                    )
        _result, mismatch = resolve_operator(op, types)
        if mismatch is None:
            return False
        # A sum can be worked out in another order than it is written in
        # (``left_grouping``). The refusal is that of the written operation.
        for written in written_operations(node):
            self._check_operator_operands(
                written, written.op, (written.left, written.right), parameter_types)
        offending = operands[mismatch]
        location = self._operator_operand_location(offending)
        # Keep the established diagnostic families while sharing applicability.
        numeric = {TypeSpec.primitive("int"), TypeSpec.primitive("float")}
        boolean = TypeSpec.primitive("bool")
        string = TypeSpec.primitive("string")
        if len(operands) == 1 and op == "not":
            operand_type = types[0]
            self._error(
                "The not operator requires a bool operand; "
                f"found {operand_type}.", location,
            )
        if len(operands) == 1:
            operand_type = types[0]
            self._error(
                f"Operator '{op}' requires a numeric operand; found {operand_type}.",
                location,
            )
        if len(operands) == 3 and mismatch == 0:
            condition_type = types[0]
            # Finish declarations first so their established diagnostics
            # retain priority over a newly checked condition constraint.
            self._operator_condition_errors.append((condition_type, location))
            return True
        if len(operands) == 2:
            left, right = types
            if op in ("==", "!=") and boolean in types and any(t in numeric for t in types):
                index = 0 if left in numeric else 1
                self._error(
                    "Cannot compare a bool value with a numeric value "
                    f"using {op}.",
                    self._operator_operand_location(operands[index]),
                )
            if op in ("<", "<=", ">", ">=") and string in types:
                index = types.index(string)
                self._error(
                    f"Cannot order string values with {op}.",
                    self._operator_operand_location(operands[index]),
                )
            if op == "+" and string in types and any(t in numeric for t in types):
                # Existing addition diagnostics point at the numeric operand.
                location = self._operator_operand_location(operands[0 if left in numeric else 1])
            if op == "+" and string in types and TypeSpec.primitive("number") in types:
                # An open numeric width still excludes string concatenation;
                # locate the string that cannot bind the numeric overload.
                location = self._operator_operand_location(operands[types.index(string)])
        elif len(operands) == 3 and mismatch > 0:
            left, right = types[1:]
            if boolean in (left, right) and TypeSpec.primitive("na") in (left, right):
                self._check_bool_na_ternary(node, PineType.BOOL)
        left_node, right_node = operands[-2:]
        self._error(
            f"Operator '{op}' cannot combine "
            f"{self._operator_operand_description(left_node, left)} and "
            f"{self._operator_operand_description(right_node, right)}.",
            location,
        )

    def _check_incompatible_binary_operands(self, node: BinOp) -> None:
        self._check_operator_operands(node, node.op, (node.left, node.right))

    def _visit_BinOp(self, node: BinOp) -> PineType:
        left_type = self._visit(node.left)
        right_type = self._visit(node.right)
        self._check_incompatible_binary_operands(node)

        # Comparison and logical operators return BOOL
        if node.op in ("==", "!=", ">", "<", ">=", "<=", "and", "or"):
            return PineType.BOOL

        # String concatenation: if either side is STRING, result is STRING
        if left_type == PineType.STRING or right_type == PineType.STRING:
            def _mark_string_param(expr) -> None:
                if not isinstance(expr, Identifier):
                    return
                sym = self._symbols.resolve(expr.name)
                if sym is None or not (sym.scope or "").startswith("func_"):
                    return
                if sym.pine_type == PineType.UNKNOWN:
                    sym.pine_type = PineType.STRING
                    sym.type_spec = TypeSpec.primitive("string")

            if left_type == PineType.STRING:
                _mark_string_param(node.right)
            if right_type == PineType.STRING:
                _mark_string_param(node.left)
            return PineType.STRING

        # Arithmetic: promote to FLOAT if either side is FLOAT
        if left_type == PineType.FLOAT or right_type == PineType.FLOAT:
            return PineType.FLOAT
        if left_type == PineType.INT and right_type == PineType.INT:
            return PineType.INT

        # Division always returns FLOAT
        if node.op == "/":
            return PineType.FLOAT

        return PineType.FLOAT  # default

    def _visit_UnaryOp(self, node: UnaryOp) -> PineType:
        if node.op == "not" and self._is_source_form(node):
            if (isinstance(node.operand, UnaryOp)
                    and node.operand.op == "not"
                    and (node.annotations or {}).get("consecutive_not")):
                self._error(
                    '"not" cannot be used as a variable or function name.',
                    node.operand.loc or node.loc,
                )
        operand_type = self._visit(node.operand)
        self._check_operator_operands(node, node.op, (node.operand,))
        if node.op == "not":
            return PineType.BOOL
        return operand_type

    def _check_bool_na_ternary(self, node: Ternary, pine_type: PineType) -> None:
        """Reject a missing arm once its selection is known to be bool."""
        if pine_type != PineType.BOOL or not self._is_source_form(node):
            return
        for arm in (node.true_val, node.false_val):
            if self._is_missing(arm):
                self._error(
                    "Invalid ternary operator ?: a bool cannot be na in Pine v6.",
                    expr_start(arm).loc or arm.loc,
                )

    def _check_bool_na_selection(
        self, node: IfStmt | SwitchStmt, branches: list[tuple[ASTNode | None, PineType]],
    ) -> None:
        """Reject bare na beside a branch that is proven bool."""
        if not self._is_source_form(node):
            return
        if not any(isinstance(expr, NaLiteral) for expr, _ in branches):
            return
        if not any(
            ptype == PineType.BOOL
            or (
                expr is not None
                and not isinstance(expr, NaLiteral)
                and self._certain_scalar_type(expr) == PineType.BOOL
            )
            for expr, ptype in branches
        ):
            return
        for expr, _ptype in branches:
            if isinstance(expr, NaLiteral):
                self._error(
                    "A bool result cannot be na in an if or switch expression "
                    "in Pine v6.",
                    expr.loc,
                )

    def _check_untyped_na_condition(
        self, condition: ASTNode, condition_type: PineType,
    ) -> None:
        """A callable with only bare na returns cannot supply a bool condition."""
        definition = self._na_return_callables.get(id(condition))
        if (condition_type != PineType.NA or definition is None
                or not self._is_source_form(condition)
                or not self._is_source_form(definition)):
            return
        token = self._only_na(self._selection_terminal_expr(definition.body), choices=True)
        if token is not None:
            self._bool_na_error(token.loc)

    def _visit_Ternary(self, node: Ternary) -> PineType:
        self._ternary_int_fallbacks.discard(id(node))
        condition_type = self._visit(node.condition)
        self._check_untyped_na_condition(node.condition, condition_type)
        true_type = self._visit(node.true_val)
        false_type = self._visit(node.false_val)
        self._check_operator_operands(
            node, "?:", (node.condition, node.true_val, node.false_val),
        )
        if PineType.STRING in (true_type, false_type):
            main_type = PineType.STRING
        elif PineType.FLOAT in (true_type, false_type):
            main_type = PineType.FLOAT
        elif (true_type == PineType.INT
                and false_type in (PineType.UNKNOWN, PineType.VOID)):
            # The other arm may be a decimal: an element has its own type,
            # and that of a parameter without a type comes with the call.
            main_type = self._primitive_pine_type_from_spec(
                self._type_spec_from_expr(node.false_val))
        else:
            main_type = true_type
        if (self._selection_node_is_na(node.true_val)
                or self._selection_node_is_na(node.false_val)):
            result_type = unify_pine_types(true_type, false_type)
        else:
            result_type = main_type
        structured_type = PineType.UNKNOWN
        if (result_type in {PineType.NA, PineType.UNKNOWN, PineType.VOID}
                and self._selection_contains_na(node)):
            structured_type = self._primitive_pine_type_from_spec(
                self._type_spec_from_expr(node)
            )
        if self._is_source_form(node):
            for arm, peer, peer_type in (
                (node.true_val, node.false_val, false_type),
                (node.false_val, node.true_val, true_type),
            ):
                if not self._is_missing(arm):
                    continue
                peer_is_bool = PineType.BOOL in (peer_type, result_type, structured_type)
                if not peer_is_bool and isinstance(peer, FuncCall):
                    # The primitive call query types casts without visiting arguments.
                    peer_is_bool = (
                        self._callsite_primitive_expr_type(peer, {}) == PineType.BOOL
                    )
                if peer_is_bool:
                    self._check_bool_na_ternary(node, PineType.BOOL)
        if (
            structured_type != PineType.UNKNOWN
            and result_type in {PineType.NA, PineType.UNKNOWN, PineType.VOID}
        ):
            result_type = structured_type
        if result_type == PineType.INT and main_type != PineType.INT:
            # Keep the true arm's numeric fallback through later return queries.
            self._ternary_int_fallbacks.add(id(node))
            return main_type
        return result_type

    def _is_direction(self, value: ASTNode) -> bool:
        """``strategy.long`` or ``strategy.short``, written there or behind a name."""
        value = self._constant_resolver().immutable_source(value)
        if isinstance(value, Ternary):
            return self._is_direction(value.true_val) and self._is_direction(value.false_val)
        return (isinstance(value, MemberAccess) and value.member in ("long", "short")
                and ValueBindings.namespace_name(value.object) == "strategy")

    def _other_kind(
        self, parameter: sigs.Param, value: ASTNode,
        parameter_types: dict[str, PineType | TypeSpec] | None,
    ) -> str | None:
        """Return a known kind the parameter refuses. Leave unknown values open."""
        actual = self._operator_operand_type(value, parameter_types)
        if actual is None and self._is_direction(value):
            actual = sigs.DIRECTION_KIND
        if actual is None or actual == parameter.type_spec:
            return None
        whole = parameter.pine_type is PineType.INT
        taken = {"na", parameter.pine_type.value}
        if whole or parameter.pine_type is PineType.FLOAT:
            taken |= {"int", "int64", "float", "number"}
        if actual.kind != "primitive" or actual.name not in taken:
            return public_type_name(actual) or str(actual)
        # A partial analyzer that only reads types has no sources to ask.
        if (whole and getattr(self, "_loop_type_sources", None) is not None
                and self._number_type(value, parameter_types) == TypeSpec.primitive("float")):
            return "float"
        return None

    def _check_argument_kinds(
        self, node: FuncCall,
        parameter_types: dict[str, PineType | TypeSpec] | None = None,
    ) -> None:
        """Refuse a value of another kind than the built-in asks for."""
        if not self._is_source_form(node):
            return
        function_name = self._parameter_qualifiers.builtin_name(node)
        if function_name is None or (
                parameter_types is not None and function_name.split(".", 1)[0] in parameter_types):
            return
        record = sigs.get_value_function(function_name)
        if record is not None:
            self._refuse_other_kinds(function_name, record, node, parameter_types)

    def _refuse_other_kinds(
        self, function_name: str, record: sigs.IntrinsicFunc, node: FuncCall,
        parameter_types: dict[str, PineType | TypeSpec] | None = None,
    ) -> None:
        """Hold a call to the kinds in a function's record. One form that takes
        the call is enough."""
        text = TypeSpec.primitive("string")

        def other_kind(parameter, value):
            if ValueBindings.is_omitted_argument(value):
                return None  # No number leaves an order its default.
            if parameter.kind_known:
                return self._other_kind(parameter, value, parameter_types)
            # An indicator takes no text for a number or a flag. Its record
            # tells nothing of the other kinds.
            if (function_name.startswith("ta.") and parameter.pine_type is not PineType.STRING
                    and self._operator_operand_type(value, parameter_types) == text):
                return text.name
            return None

        wrong = None
        for arguments in bound_parameters(record, node):
            wrong = next((
                (parameter, value, given) for parameter, value in arguments
                if (given := other_kind(parameter, value)) is not None
            ), None)
            if wrong is None:
                return
        if wrong is None:
            return
        parameter, value, argument_type = wrong
        parameter_type = str(parameter.type_spec or parameter.pine_type.value)
        name = parameter.name

        self._error(
            f"Cannot call '{function_name}' with an argument of type {argument_type} "
            f"for {parameter_type} parameter '{name}'.",
            expr_start(value).loc or value.loc,
        )

    def _scalar_method_receiver(self, receiver: ASTNode) -> TypeSpec | None:
        """Recover a value's Pine type when its numeric storage lost it."""
        sym = self._identifier_symbol(receiver) if isinstance(receiver, Identifier) else None
        # A direct member or input has an enum symbol. For a selection or
        # an alias, follow the declaration bound to this particular read.
        owner = getattr(sym, "enum_type_name", None) or ValueBindings.receiver_type(receiver)
        if owner in self._enum_defs:
            return TypeSpec("enum", name=owner)
        # The operator checker already knows the type of a color builder.
        spec = self._operator_types_by_node.get(getattr(sym, "_pf_decl_node_id", None))
        return spec if spec == TypeSpec.primitive("color") else None

    def _visit_FuncCall(self, node: FuncCall) -> PineType:
        if self._is_source_form(node):
            self._parameter_qualifiers.check_builtin(node)
        from ..drawing_all import drawing_all_read
        live_read = drawing_all_read(node, self._method_signatures)
        if live_read is not None:
            _kind, method, call = live_read
            for argument in (*call.args, *call.kwargs.values()):
                self._visit(argument)
            return PineType.INT if method == "size" else PineType.FLOAT
        # Determine what is being called
        callee = node.callee

        if isinstance(callee, MemberAccess):
            obj = callee.object
            member = callee.member
            if (isinstance(obj, Identifier) and obj.name == "array"
                    and self._is_source_form(node)
                    and self._value_bindings.declaration_bindings.get(id(obj)) is None
                    and member == "from" and node.kwargs):
                self._error(
                    "Functions that accept a variable number of arguments "
                    "cannot accept keyword arguments.",
                    expr_start(next(iter(node.kwargs.values()))).loc or node.loc,
                )
            self._check_udt_constructor_bool_na(node)

            # ta.* calls
            if isinstance(obj, Identifier) and obj.name == "ta":
                if member == "sum":
                    self._error(
                        "PineScript has no ta.sum; use math.sum(source, length) for rolling sum",
                        node.loc,
                    )
                return self._handle_ta_call(member, node)

            # strategy.* calls
            if isinstance(obj, Identifier) and obj.name == "strategy":
                return self._handle_strategy_call(member, node)

            # input.* calls
            if isinstance(obj, Identifier) and obj.name == "input":
                return self._handle_input_member_call(member, node)

            # math.* calls
            if isinstance(obj, Identifier) and obj.name == "math":
                # math.sum is a rolling sum — redirect to TA handling
                if member == "sum":
                    return self._handle_ta_call("sum", node)
                # Visit args
                for arg in node.args:
                    self._visit(arg)
                return PineType.FLOAT

            # str.* calls
            if isinstance(obj, Identifier) and obj.name == "str":
                # Keyword values need the same lexical binding as positional
                # reads, including the missing-value adapter in str.tostring.
                for arg in (*node.args, *node.kwargs.values()):
                    self._visit(arg)
                # Most str.* return a string, but predicates and index helpers
                # are scalar. Keep this aligned with signatures.py and the C++
                # emitter's _infer_type path.
                if member in ("contains", "startswith", "endswith"):
                    return PineType.BOOL
                if member == "tonumber":
                    return PineType.FLOAT
                if member in ("length", "pos"):
                    return PineType.INT
                return PineType.STRING

            # request.* calls
            if isinstance(obj, Identifier) and obj.name == "request":
                return self._handle_request_call(member, node)

            # strategy.closedtrades.*(idx) / strategy.opentrades.*(idx).
            # The callee is a nested MemberAccess, so it does not enter the
            # direct ``strategy.*`` branch above.  Its MemberAccess visitor
            # already owns the authoritative accessor return-type mapping;
            # preserve that type for the call instead of falling through to
            # VOID (which later becomes a C++ double declaration).
            if (isinstance(obj, MemberAccess)
                    and isinstance(obj.object, Identifier)
                    and obj.object.name == "strategy"
                    and obj.member in ("closedtrades", "opentrades")):
                for arg in node.args:
                    self._visit(arg)
                for val in node.kwargs.values():
                    self._visit(val)
                return self._visit(callee)

            # Compatibility functional form: ``Type.copy(object)``.  The
            # canonical Pine spelling is ``object.copy()`` below, but retaining
            # this existing surface keeps older corpus sources well-defined.
            if (
                isinstance(obj, Identifier)
                and obj.name in self._udt_fields
                and member == "copy"
            ):
                for arg in node.args:
                    self._visit(arg)
                for val in node.kwargs.values():
                    self._visit(val)
                if len(node.args) != 1 or node.kwargs:
                    self._error(
                        f"{obj.name}.copy(...) expects exactly one object argument",
                        node.loc,
                    )
                    return PineType.UNKNOWN
                return self._visit(node.args[0])

            # General member call (e.g., array.push, etc.)
            receiver_pine_type = self._visit(obj)
            visited_member_arg_types: dict[int, PineType] = {}
            for arg in node.args:
                visited_member_arg_types[id(arg)] = self._visit(arg)
            for val in node.kwargs.values():
                visited_member_arg_types[id(val)] = self._visit(val)
            if isinstance(obj, Identifier) and not ValueBindings.has_value_binding(obj):
                result = sigs.NAMESPACE_RESULTS.get((obj.name, member))
                if result is not None:
                    return result
            # UDT method call-site typing.  Method definitions may contain an
            # untyped parameter history read; resolve receiver + args here and
            # apply the same deferred map-history gate as regular UDFs before
            # codegen can emit the parameter as a scalar double.
            receiver_spec = (
                (obj.annotations or {}).get("scalar_method_receiver")
                or self._type_spec_from_expr(obj)
            )
            receiver_type_name = self._method_type_name(obj, receiver_spec, member)
            # ``color.rgb(1, 2, 3)`` beside ``float color`` has no receiver.
            has_receiver = not ValueBindings.names_namespace(obj)
            primitive_type = PineType.UNKNOWN
            if (has_receiver and self._method_signatures
                    and f"{receiver_type_name}.{member}" not in self._method_signatures):
                exact = self._scalar_method_receiver(obj)
                if receiver_spec is None and exact is None:
                    # Prefer the Pine type of the expression. The visitor
                    # alone can give a float for an integer builtin.
                    primitive_type = self._primitive_pine_type_from_spec(
                        self._operator_operand_type(obj))
                    if primitive_type == PineType.UNKNOWN:
                        primitive_type = self._lexical_receiver_type(obj)
                    if (primitive_type == PineType.UNKNOWN
                            and receiver_pine_type.value in SCALAR_TYPE_NAMES):
                        primitive_type = receiver_pine_type
                    if primitive_type.value in SCALAR_TYPE_NAMES:
                        name = self._method_type_name(
                            obj, TypeSpec.primitive(primitive_type.value), member)
                        exact = TypeSpec.primitive(name)
                if ((exact.name if exact is not None else receiver_type_name) == "int"
                        and f"int.{member}" not in self._method_signatures):
                    # Without a method of its own, a whole number takes the float one.
                    exact = TypeSpec.primitive("float")
                if exact is not None and f"{exact.name}.{member}" in self._method_signatures:
                    # Return queries and request copies need the same method.
                    obj.annotations = {**(obj.annotations or {}), "scalar_method_receiver": exact}
                    receiver_spec = exact
                    receiver_type_name = exact.name
            if (has_receiver and receiver_type_name is None
                    and primitive_type == PineType.UNKNOWN
                    and not (isinstance(obj, Identifier)
                             and obj.name in _BUILTIN_NAMESPACE_NAMES
                             and self._symbols.resolve(obj.name) is None)):
                candidates = {key for key in self._method_signatures
                              if key.rsplit(".", 1)[-1] == member}
                if candidates:
                    self._session_unresolved_method_calls.setdefault(
                        id(node), set()).update(candidates)
            if receiver_type_name is not None:
                method_key = f"{receiver_type_name}.{member}"
                signature = self._method_signatures.get(method_key)
                strict_binding = (
                    self._bind_typed_method_call(method_key, node)
                    if signature is not None
                    else None
                )
                if strict_binding is not None:
                    declaration = signature.declaration
                    receiver_symbol = (
                        self._symbols.resolve(obj.name)
                        if isinstance(obj, Identifier) else None
                    )
                    receiver_owner = getattr(
                        receiver_symbol, "_pf_script_block_owner", None,
                    )
                    if (self._is_source_form(node)
                            and not self._enclosing_func_names
                            and self._current_top_level_stmt is not None
                            and not isinstance(
                                self._current_top_level_stmt, (FuncDef, MethodDef),
                            )
                            and (
                                receiver_owner is None
                                or any(
                                    id(body) == receiver_owner
                                    for body in self._block_node_stack
                                )
                            )
                            and declaration is not None
                            and declaration.loc is not None
                            and callee.loc is not None
                            and callee.loc.file == declaration.loc.file
                            and (callee.loc.line, callee.loc.col)
                            < (declaration.loc.line, declaration.loc.col)
                            and (
                                receiver_spec.kind != "primitive"
                                or self._numeric_condition_type(obj)
                                in (PineType.INT, PineType.FLOAT)
                                or isinstance(
                                    obj, (BoolLiteral, StringLiteral, ColorLiteral),
                                )
                            )):
                        self._error(
                            f"Method '{member}' is called before its definition.",
                            callee.loc,
                        )
                    if signature.declaration is not None:
                        self._check_bool_na_parameters(
                            signature.declaration,
                            [obj, *strict_binding.args_by_param],
                        )
                        self._check_typed_parameter_mismatches(
                            signature.declaration,
                            [obj, *strict_binding.args_by_param],
                            method_key,
                        )
                    # Defaults are real call-site expressions. Visit only the
                    # inserted nodes here; written actuals were visited above.
                    supplied_ids = {
                        id(arg) for arg in [*node.args, *node.kwargs.values()]
                    }
                    for arg in strict_binding.evaluation_order:
                        if id(arg) not in supplied_ids:
                            visited_member_arg_types[id(arg)] = self._visit(arg)
                method_info = next(
                    (
                        info
                        for info in self._func_infos
                        if info.name == method_key
                        and getattr(info, "is_udt_method", False)
                    ),
                    None,
                )
                if method_info is not None and method_info.node is not None:
                    method_params = list(method_info.node.params)
                    rest_params = method_params[1:]
                    rest_bound = (
                        list(strict_binding.args_by_param)
                        if strict_binding is not None
                        else self._bind_callable_args(node, rest_params)
                    )
                    full_bound: list[ASTNode | None] = [obj, *rest_bound]
                    full_param_types = [
                        receiver_pine_type,
                        *[
                            self._handed_family(
                                self._type_spec_from_expr(arg),
                                visited_member_arg_types.get(
                                    id(arg), PineType.UNKNOWN
                                ),
                            )
                            if arg is not None
                            else PineType.UNKNOWN
                            for arg in rest_bound
                        ],
                    ]
                    declared_specs = list(
                        self._func_param_type_specs.get(method_key, ())
                    )
                    full_param_types = [
                        (
                            self._primitive_pine_type_from_spec(
                                declared_specs[index]
                            )
                            if index < len(declared_specs)
                            and self._primitive_pine_type_from_spec(
                                declared_specs[index]
                            ) != PineType.UNKNOWN
                            else param_type
                        )
                        for index, param_type in enumerate(full_param_types)
                    ]
                    self._callable_bound_param_types_by_node[id(node)] = list(
                        full_param_types
                    )
                    effective_specs = list(declared_specs)
                    while len(effective_specs) < len(method_params):
                        effective_specs.append(None)
                    for index, arg in enumerate(full_bound):
                        if effective_specs[index] is None and arg is not None:
                            effective_specs[index] = self._type_spec_from_expr(arg)
                    self._record_deferred_param_call_edge(
                        node,
                        method_key,
                        method_params,
                        full_bound,
                    )
                    self._validate_deferred_param_history_refs(
                        method_key,
                        {
                            name: spec
                            for name, spec in zip(
                                method_params, effective_specs
                            )
                        },
                    )
                    own_specs = tuple(effective_specs)
                    own_type = PineType.UNKNOWN
                    if self._takes_own_type(method_key, own_specs):
                        self._callable_bound_param_specs_by_node[id(node)] = own_specs
                        self._propagate_deferred_callable_specs(
                            method_key, dict(zip(method_params, own_specs)))
                        own_result = self._callable_return_specs_by_profile.get(
                            (method_key, own_specs))
                        if own_result is not None:
                            self._callable_bound_return_specs_by_node[id(node)] = own_result
                            own_type = self._primitive_pine_type_from_spec(own_result)
                    method_series = self._func_series_vars.get(
                        method_key, set()
                    )
                    for index, param_name in enumerate(method_params):
                        if (
                            param_name not in method_series
                            or index >= len(full_bound)
                        ):
                            continue
                        arg = full_bound[index]
                        if isinstance(arg, Identifier) and arg.name in BAR_FIELDS:
                            self._series_bar_fields.add(arg.name)
                        elif isinstance(arg, Identifier):
                            arg_sym = self._symbols.resolve(arg.name)
                            if arg_sym is not None:
                                arg_sym.is_series = True
                    # Materialize TA state while the lexical caller is still
                    # active, just as ``_handle_user_func_call`` does for a
                    # bare UDF call.  Deferring every UDT-method call to the
                    # whole-program call-graph pass loses the enclosing
                    # callable's parameter stack: ``outer(self, len) =>
                    # self.inner(len)`` then leaves ``inner``'s constructor
                    # argument as the bare local name ``len`` instead of
                    # threading the eventual top-level input through both
                    # boundaries.  Besides substituting the arguments, the
                    # cs0 path records the borrowed TA site in
                    # ``_nested_ta_touched`` so the caller's range is widened
                    # and can be resolved again at its own call site.
                    if method_key in self._func_ta_ranges:
                        existing_site = self._func_call_cs_map.get(id(node))
                        if (
                            existing_site is None
                            or existing_site[0] != method_key
                        ):
                            cs_idx = self._func_call_site_count.get(
                                method_key, 0
                            )
                            self._func_call_site_count[method_key] = cs_idx + 1
                            self._func_call_cs_map[id(node)] = (
                                method_key, cs_idx
                            )
                            self._materialize_user_func_call_site_state(
                                method_key, cs_idx, node
                            )
                    self._check_callsite_operator_types(method_info.node, full_bound)
                    return_type = self._callsite_callable_return_type(
                        method_info.node,
                        full_param_types,
                        own_type if own_type != PineType.UNKNOWN else method_info.return_type,
                    )
                    if return_type == PineType.NA:
                        self._na_return_callables[id(node)] = method_info.node
                    return return_type
                if signature is not None:
                    # The exact authored method exists later in source. Its
                    # body-derived return/effect metadata is intentionally not
                    # guessed here, and the call must not fall through to a
                    # same-named builtin such as UDT ``copy()``.
                    return PineType.UNKNOWN
                if (
                    receiver_spec.kind == "udt"
                    and receiver_spec.name in self._udt_fields
                    and member == "copy"
                ):
                    if node.args or node.kwargs:
                        self._error(
                            f"{receiver_spec.name}.copy() expects no arguments",
                            node.loc,
                        )
                        return PineType.UNKNOWN
                    return receiver_pine_type
            # The collection snapshot has an exact TypeSpec. Preserve a
            # primitive result across a callable boundary rather than letting
            # the generic VOID fallback give a string element a double slot.
            receiver = obj
            if ValueBindings.namespace_name(obj) in ("array", "matrix", "map"):
                receiver = node.args[0] if node.args else node.kwargs.get("id")
            self._record_array_write(node, receiver, member)
            if history_annotation(receiver) is not None:
                result = self._primitive_pine_type_from_spec(self._type_spec_from_expr(node))
                if result != PineType.UNKNOWN:
                    return result
            # Matrix method dispatch: ``m.get(0, 0)`` on ``matrix<int>`` must
            # type as INT, not VOID, so ``v = m.get(...)`` propagates the
            # element PineType. ``_type_spec_from_expr`` already carries the
            # full TypeSpec for downstream codegen; this branch keeps the
            # legacy PineType-slot consumers (Symbol.pine_type, scalar
            # arithmetic inference) honest. See call_handlers.py
            # ``_handle_matrix_method``.
            if has_receiver and isinstance(obj, Identifier):
                recv_sym = self._symbols.resolve(obj.name)
                recv_spec = (
                    getattr(recv_sym, "type_spec", None)
                    if recv_sym is not None
                    else None
                )
                # Only fall back to the top-level raw registry when lexical
                # resolution did not find a shadowing local/parameter.
                if recv_sym is None or recv_sym.scope == "global":
                    recv_spec = recv_spec or self._collection_types.get(obj.name)
                if recv_spec is not None and recv_spec.kind == "matrix":
                    return self._handle_matrix_method(member, recv_spec)
            # What can hold a fraction is a float also where the receiver is not
            # a variable: ``matrix.median(m)`` or the mean of a returned matrix.
            if ((ValueBindings.namespace_name(obj) == "matrix"
                    or (receiver_spec is not None and receiver_spec.kind == "matrix"))
                    and sigs.method_result("matrix", member)
                    in (sigs.MEAN, TypeSpec.primitive("float"))):
                return PineType.FLOAT
            return PineType.VOID

        if isinstance(callee, Identifier):
            func_name = callee.name

            # Skip functions (plot, etc.)
            if func_name in SKIP_FUNCS:
                # Still visit args for side effects
                for arg in node.args:
                    self._visit(arg)
                for val in node.kwargs.values():
                    self._visit(val)
                return PineType.VOID

            # input() without qualifier
            if func_name == "input":
                return self._handle_input_call(node)

            # fixnan
            if func_name == "fixnan":
                return self._handle_fixnan_call(node)

            # nz
            if func_name == "nz":
                for arg in node.args:
                    self._visit(arg)
                self._check_na_source_not_string(node)
                return PineType.FLOAT

            # na() as function
            if func_name == "na":
                for arg in node.args:
                    self._visit(arg)
                self._check_na_bool_argument(node)
                return PineType.BOOL

            # color.* (e.g., color.new, color.rgb)
            if func_name == "color":
                for arg in node.args:
                    self._visit(arg)
                return PineType.COLOR

            # string(x): Pine's cast to string, usually of na
            # (``[string(na), string(na)]`` arms of a string tuple). It fell
            # to the unknown-builtin default FLOAT, which untyped a selection
            # tuple whose other arm carries strings.
            if func_name == "string":
                for arg in node.args:
                    self._visit(arg)
                for val in node.kwargs.values():
                    self._visit(val)
                return PineType.STRING

            # User-defined function call
            if func_name in self._func_defs:
                if (self._enclosing_func_names
                        and self._is_source_form(node)
                        and callee.name == self._enclosing_func_names[-1]
                        and callee.name not in self._overloaded_func_names):
                    self._error(
                        f"Function '{callee.name}' cannot call itself.",
                        callee.loc,
                    )
                from .callable_history_names import remap_callable_keywords
                remap_callable_keywords(node, self._func_defs[func_name])
                return self._handle_user_func_call(func_name, node)

            # A typed user method called in function syntax is the member
            # call: ``pair(holder, x)`` is ``holder.pair(x)``.
            if (self._method_signatures
                    and self._rewrite_function_syntax_method_call(node)):
                return self._visit_FuncCall(node)

            # A function is known from its definition on.
            written_name = self._written_func_names.get(func_name)
            if written_name is not None and self._is_source_form(node):
                from ..diagnostic_codes import render_diagnostic

                message, _ = render_diagnostic("PF-E5108", {"name": written_name})
                self._error(message, callee.loc)

            # Built-in functions we don't specifically handle
            # Visit args for side effects
            for arg in node.args:
                self._visit(arg)
            for val in node.kwargs.values():
                self._visit(val)

            # The signature tells the result, also of a cast of na. A variable can
            # have the function's name and another type: ``hour(time)`` beside
            # ``hour = "60"``.
            result = sigs.get_return_type(None, func_name, len(node.args) + len(node.kwargs))
            # default for unknown functions
            return PineType.FLOAT if result == PineType.UNKNOWN else result

        # Fallback
        self._visit(callee)
        for arg in node.args:
            self._visit(arg)
        for val in node.kwargs.values():
            self._visit(val)
        return PineType.VOID

    def _type_spec_contains_map(self, spec: TypeSpec | None) -> bool:
        """Whether a lexical TypeSpec recursively owns a PineMap handle.

        A name that hides a script variable which holds a map gets a C++ name
        of its own, so that it cannot be taken for the map.
        """
        pending = [spec]
        visited = set()
        while pending:
            current = pending.pop()
            if current is None:
                continue
            if current.kind == "map":
                return True
            if current.kind in {"array", "matrix"}:
                pending.append(current.element)
            elif current.kind == "udt" and current.name and current.name not in visited:
                visited.add(current.name)
                pending.extend(self._udt_field_type_specs.get(current.name, {}).values())
        return False

    def _history_receiver_type_spec(
        self,
        node: ASTNode,
        parameter_specs_by_node: dict[int, TypeSpec | None] | None = None,
    ) -> TypeSpec | None:
        """Resolve the value shape on the left of Pine's history operator.

        General expression inference intentionally stays conservative.  The
        history safety gate needs two extra, narrow facts: a ternary selecting
        two equal aggregate handles keeps that aggregate type, and an untyped
        parameter can be substituted with the TypeSpec learned at its call
        site.  The substitution is keyed by AST identifier identity so a
        same-spelled local or loop binder is never confused with the parameter.
        """
        overrides = parameter_specs_by_node or {}
        if isinstance(node, Identifier):
            if id(node) in overrides:
                return overrides[id(node)]
            return self._type_spec_from_expr(node)
        if isinstance(node, Ternary):
            true_spec = self._history_receiver_type_spec(
                node.true_val, overrides
            )
            false_spec = self._history_receiver_type_spec(
                node.false_val, overrides
            )
            if true_spec is not None and true_spec == false_spec:
                return true_spec
            # ``na`` is context-typed by the opposite branch in Pine.  Keep
            # this rule local to the history gate rather than broadening all
            # declaration inference.
            if isinstance(node.true_val, NaLiteral):
                return false_spec
            if isinstance(node.false_val, NaLiteral):
                return true_spec
            return None
        if isinstance(node, MemberAccess):
            owner = self._history_receiver_type_spec(node.object, overrides)
            if owner is not None and owner.kind == "udt" and owner.name:
                return (self._udt_field_type_specs.get(owner.name) or {}).get(
                    node.member
                )
            return self._type_spec_from_expr(node)
        if isinstance(node, FuncCall) and isinstance(
            node.callee, MemberAccess
        ):
            callee = node.callee
            receiver = None
            if (
                isinstance(callee.object, Identifier)
                and callee.object.name == "map"
            ):
                receiver = node.args[0] if node.args else node.kwargs.get("id")
            elif not (
                isinstance(callee.object, Identifier)
                and callee.object.name in {
                    "array", "matrix", "map", "request", "ta"
                }
            ):
                receiver = callee.object
            if receiver is not None:
                recv_spec = self._history_receiver_type_spec(
                    receiver, overrides
                )
                if recv_spec is not None and recv_spec.kind == "map":
                    if callee.member == "copy":
                        return recv_spec
                    if callee.member in {"put", "get", "remove"}:
                        return recv_spec.value
                    if callee.member == "keys":
                        return TypeSpec.array(
                            recv_spec.key or TypeSpec.primitive("string")
                        )
                    if callee.member == "values":
                        return TypeSpec.array(
                            recv_spec.value or TypeSpec.primitive("float")
                        )
        if isinstance(node, Subscript):
            # The past of a collection is a collection of its type.
            past_spec = self._history_receiver_type_spec(node.object, overrides)
            if (past_spec is not None and past_spec.kind in ("array", "matrix", "map")
                    and self._collection_history_is_supported(node)):
                return past_spec
        return self._type_spec_from_expr(node)

    def _parameter_identifiers_in_expr(
        self, node: ASTNode
    ) -> dict[str, dict[int, str]]:
        """Return parameter identifier nodes grouped by their callable owner."""
        grouped: dict[str, dict[int, str]] = {}

        def visit(value) -> None:
            if value is None:
                return
            if isinstance(value, Identifier):
                sym = self._identifier_symbol(value)
                owner = getattr(sym, "_pf_parameter_owner", None)
                if owner:
                    grouped.setdefault(owner, {})[id(value)] = value.name
                return
            if isinstance(value, (list, tuple)):
                for item in value:
                    visit(item)
                return
            if isinstance(value, dict):
                for item in value.values():
                    visit(item)
                return
            if isinstance(value, ASTNode):
                for child in vars(value).values():
                    visit(child)

        visit(node)
        return grouped

    @staticmethod
    def _bind_callable_args(
        node: FuncCall,
        param_names: list[str],
    ) -> list[ASTNode | None]:
        """Bind positional/keyword AST arguments into declaration order."""
        bound: list[ASTNode | None] = [None] * len(param_names)
        for index, arg in enumerate(node.args):
            if index < len(bound):
                bound[index] = arg
        for name, value in node.kwargs.items():
            if name in param_names:
                bound[param_names.index(name)] = value
        return bound

    def _bind_typed_method_call(
        self,
        method_key: str,
        node: FuncCall,
    ) -> BoundMethodArgs:
        """Strict shared binding for one exact typed method call."""

        cache_key = (id(node), method_key)
        cached = self._method_call_bindings.get(cache_key)
        if cached is not None:
            return cached
        signature = self._method_signatures[method_key]
        try:
            bound = bind_method_call(signature, node)
        except MethodBindError as exc:
            self._error(str(exc), node.loc)
            raise AssertionError("unreachable") from exc
        self._method_call_bindings[cache_key] = bound
        if signature.declaration is not None:
            self._bound_method_defs.setdefault(id(node), []).append(
                (method_key, signature.declaration)
            )
        return bound

    def _lexical_receiver_type(self, receiver: ASTNode) -> PineType:
        """Read a scalar receiver using the names visible at the call."""
        receiver_types: dict[str, PineType] = {}
        for child, _depth in iter_ast_nodes(receiver):
            if isinstance(child, Identifier):
                sym = self._symbols.resolve(child.name)
                if sym is not None and (
                    sym.type_spec is None or sym.type_spec.kind == "primitive"
                ):
                    receiver_types[child.name] = sym.pine_type
        return self._callsite_primitive_expr_type(receiver, receiver_types)

    def _receiver_method_key(self, receiver: ASTNode, name: str) -> str | None:
        """The key of the typed method ``name`` of ``receiver``'s type, if any.

        Resolves the receiver the way the member call does, without visiting
        it: a user type, a collection, or a primitive family.
        """
        spec = ((receiver.annotations or {}).get("scalar_method_receiver")
                or self._type_spec_from_expr(receiver))
        if spec is None:
            primitive = self._lexical_receiver_type(receiver)
            if primitive.value in SCALAR_TYPE_NAMES:
                spec = TypeSpec.primitive(primitive.value)
        type_name = self._method_type_name(receiver, spec, name)
        if type_name is None:
            return None
        key = f"{type_name}.{name}"
        return key if key in self._method_signatures else None

    def _method_type_name(
        self, receiver: ASTNode, spec: TypeSpec | None, name: str,
    ) -> str | None:
        """The type whose method ``name`` a receiver of type ``spec`` takes.

        TradingView picks the method by the type that it checks. A whole
        number that keeps a fraction is an int by it, and so is
        ``math.floor(x)``, which the visitor types as a float. A receiver that
        only ``_is_known_int_argument`` knows as an int takes the int method,
        unless the script has a float one.
        """
        type_name = method_receiver_type_name(spec)
        if type_name != "float" or f"int.{name}" not in self._method_signatures:
            return type_name
        # A partial analyzer that only reads types has no sources to ask.
        sources = getattr(self, "_loop_type_sources", None)
        if (sources is not None and has_int_type(
                receiver, sources, self._value_bindings.declaration_bindings, None)
                or f"float.{name}" not in self._method_signatures
                and self._is_known_int_argument(receiver)):
            return "int"
        return type_name

    def _rewrite_function_syntax_method_call(self, node: FuncCall) -> bool:
        """Rewrite ``m(recv, ...)`` / ``m(self=recv, ...)`` to ``recv.m(...)``.

        Pine calls a typed method in function syntax too. The receiver is the
        first positional argument, or the argument named like the first
        parameter the method declares. The call is rewritten once, here,
        where the receiver's type is known, so every later stage (the method
        binding, the call and tuple emitters) sees the one member form. A
        name that no typed method of the receiver's type bears is left alone.

        The member form evaluates its receiver first. A receiver written
        after other arguments is therefore rewritten only when no argument
        of the call calls a function, where the order cannot be seen.
        """
        callee = node.callee
        name = callee.name
        if self._symbols.resolve(name) is not None:
            return False
        receiver: ASTNode | None = None
        rest_args = list(node.args)
        rest_kwargs = dict(node.kwargs)
        receiver_first = True
        if node.args:
            receiver = rest_args.pop(0)
            if self._receiver_method_key(receiver, name) is None:
                return False
        else:
            for key, signature in self._method_signatures.items():
                declaration = signature.declaration
                if (key.rsplit(".", 1)[-1] != name or declaration is None
                        or not declaration.params):
                    continue
                from .callable_history_names import authored_callable_parameters
                keyword = authored_callable_parameters(declaration)[0]
                candidate = node.kwargs.get(keyword)
                if candidate is None or self._receiver_method_key(
                        candidate, name) != key:
                    continue
                receiver = candidate
                receiver_first = next(iter(node.kwargs)) == keyword
                del rest_kwargs[keyword]
                break
            if receiver is None:
                return False
        if not receiver_first and any(
            isinstance(child, FuncCall)
            for actual in (receiver, *rest_args, *rest_kwargs.values())
            for child, _depth in iter_ast_nodes(actual)
        ):
            return False
        member = MemberAccess(object=receiver, member=name)
        member.loc = callee.loc
        node.callee = member
        node.args = rest_args
        node.kwargs = rest_kwargs
        notes = node.annotations or {}
        order = notes.get("call_arg_order")
        if isinstance(order, ArgOrder):
            node.annotations = dict(notes, call_arg_order=ArgOrder(
                actual for actual in order if actual is not receiver
            ))
        return True

    def _record_deferred_param_call_edge(
        self,
        call_node: FuncCall,
        callee_owner: str,
        callee_param_names: list[str],
        bound_args: list[ASTNode | None],
    ) -> None:
        """Capture caller-param flow while lexical symbol identity is known."""
        if not self._collection_scope_stack:
            return
        caller_owner = self._collection_scope_stack[-1]
        parameter_nodes: list[dict[int, str]] = []
        has_flow = False
        for arg in bound_args:
            grouped = (
                self._parameter_identifiers_in_expr(arg)
                if arg is not None
                else {}
            )
            current = grouped.get(caller_owner, {})
            parameter_nodes.append(current)
            has_flow = has_flow or bool(current)
        if not has_flow:
            return
        edges = self._deferred_param_call_edges.setdefault(caller_owner, [])
        if any(edge[0] == id(call_node) for edge in edges):
            return
        edges.append(
            (
                id(call_node),
                callee_owner,
                list(callee_param_names),
                list(bound_args),
                parameter_nodes,
            )
        )

    def _validate_deferred_param_history_refs(
        self,
        owner: str,
        parameter_specs: dict[str, TypeSpec | None],
        visiting: frozenset[str] = frozenset(),
        validated=None,
    ) -> bool:
        """Decide the history of a collection after untyped callable args are known."""
        if owner in visiting:
            return False
        # The definition pass can add edges between calls. Within one
        # validation, different callers can reach the same signature.
        if validated is None:
            validated = set()
        key = owner, tuple(sorted(parameter_specs.items()))
        if key in validated:
            return True
        complete = True
        next_visiting = visiting | {owner}
        for name, spec in parameter_specs.items():
            if spec is not None and spec.kind in ("array", "matrix", "map"):
                # Its history is kept as copies, not as a series of numbers,
                # also where this function only hands it on.
                self._func_series_vars.get(owner, set()).discard(name)
        first_specs = self.__dict__.setdefault("_deferred_param_history_first", {})
        for node, parameter_nodes in self._deferred_param_history_refs.get(
            owner, []
        ):
            overrides = {
                node_id: parameter_specs.get(name)
                for node_id, name in parameter_nodes.items()
            }
            object_spec = self._history_receiver_type_spec(
                node.object, overrides
            )
            if object_spec is not None:
                # A read has one way into the C++, whichever call reaches it.
                first = first_specs.setdefault(id(node), object_spec)
                if (first.kind != object_spec.kind
                        and any(map(self._type_spec_contains_map, (first, object_spec)))):
                    self._refuse_map_kinds(owner, node.loc)
            if (object_spec is not None
                    and object_spec.kind in ("array", "matrix", "map")):
                if self._history_checker().decision_for(node) is not None:
                    continue
                if not isinstance(node.object, Identifier):
                    self._note_expression_history_read(node, object_spec, owner)
                    continue
                # This identifier was bound in the definition, not in the
                # caller's scope.
                name = node.object.name
                self._register_collection_read(HistoryRead(
                    node=node, name=name, kind=object_spec.kind, spec=object_spec,
                    in_callable=True, is_parameter=True, is_global=False,
                    is_var=False, decl_node_id=None,
                    owner=owner if owner not in self._excluded_array_history_owners else None,
                ))

        # Propagate concrete caller specs through wrapper calls.  Each edge is
        # identity-keyed from the definition pass, so a local that shadows a
        # caller parameter cannot accidentally inherit its map TypeSpec.
        for (
            _call_id,
            callee_owner,
            callee_param_names,
            bound_args,
            parameter_nodes_by_arg,
        ) in self._deferred_param_call_edges.get(owner, []):
            callee_specs: dict[str, TypeSpec | None] = {}
            for index, param_name in enumerate(callee_param_names):
                arg = bound_args[index] if index < len(bound_args) else None
                if arg is None:
                    callee_specs[param_name] = None
                    continue
                parameter_nodes = (
                    parameter_nodes_by_arg[index]
                    if index < len(parameter_nodes_by_arg)
                    else {}
                )
                overrides = {
                    node_id: parameter_specs.get(name)
                    for node_id, name in parameter_nodes.items()
                }
                callee_specs[param_name] = self._history_receiver_type_spec(
                    arg, overrides
                )
            complete &= self._validate_deferred_param_history_refs(
                callee_owner,
                callee_specs,
                next_visiting,
                validated,
            )
        if complete:
            validated.add(key)
        return complete

    def _hands_over_own_type(self, info, call_id: int) -> bool:
        """Whether a method's call hands a parameter without a type what the
        method's one body can't take. That body has a number there, or the
        collection or object of the first call."""
        from .types import _DRAWING_TYPE_NAMES
        if not info.is_udt_method or info.node is None:
            return False
        declared = self._func_param_type_specs.get(info.name, ())
        learned = info.param_type_specs
        specs = self._callable_bound_param_specs_by_node.get(call_id, ())
        kinds = self._callable_bound_param_types_by_node.get(call_id, ())
        for index in range(1, len(info.node.params)):
            if index < len(declared) and declared[index] is not None:
                continue
            spec = specs[index] if index < len(specs) else None
            kind = kinds[index] if index < len(kinds) else PineType.UNKNOWN
            held = learned[index] if index < len(learned) else None
            if spec is not None and (
                    spec.kind in ("array", "matrix", "map")
                    or spec.kind == "udt" and (spec.name in _DRAWING_TYPE_NAMES
                                               or spec.name in self._udt_fields)):
                if spec != held:
                    return True
            elif (kind in (PineType.STRING, PineType.BOOL, PineType.COLOR)
                    or held is not None and kind in (PineType.INT, PineType.FLOAT)):
                return True
        return False

    @staticmethod
    def _hands_over_another_kind(func_info, specs) -> bool:
        """Whether a call hands over a collection or an object of another type
        than the first call did. The first call gives the function its types;
        such a call has a body of its own and a result of its own."""
        return any(
            first is not None and own is not None and first != own
            and (first.kind != "primitive" or own.kind != "primitive")
            for first, own in zip(func_info.param_type_specs, specs))

    def _takes_own_type(self, owner: str, given) -> bool:
        """Whether a call hands a collection, an object or a drawing to a
        parameter that is declared without a type."""
        from .types import _DRAWING_TYPE_NAMES
        declared = self._func_param_type_specs.get(owner) or ()
        return any(
            spec is not None and (index >= len(declared) or declared[index] is None)
            and (spec.kind in ("array", "matrix", "map")
                 or (spec.kind == "udt" and (spec.name in _DRAWING_TYPE_NAMES
                                             or spec.name in self._udt_fields)))
            for index, spec in enumerate(given))

    def _is_exact_result(self, spec, own_result: bool) -> bool:
        """Whether a call's result keeps the type ``spec``. For a number, a
        bool or a color a function's own type says it, except where the call
        has a result of its own. A list of values without a type says nothing."""
        if spec is None or spec.kind == "array" and spec.element is None:
            return False
        if spec.kind != "primitive" or spec.name == "string":
            return True
        return (own_result
                and self._primitive_pine_type_from_spec(spec) != PineType.UNKNOWN)

    @staticmethod
    def _names_the_elements(defined, exact, first_specs, specs) -> bool:
        """Whether ``exact``, the list that a call of the first call's types
        gives, holds texts, bools or colors where the definition, whose
        parameters had no type yet, showed a list of decimals."""
        return (defined == TypeSpec.array(TypeSpec.primitive("float"))
                and exact is not None and exact.kind == "array"
                and exact.element is not None
                and exact.element.name in ("string", "bool", "color")
                and list(first_specs) == list(specs))

    def _refuse_map_kinds(self, owner: str, loc) -> None:
        self._error(
            f"User function '{owner}' is called with incompatible "
            "map parameter types; PineForge cannot emit multiple "
            "map specializations for one untyped function.",
            loc,
        )

    def _propagate_deferred_callable_specs(
        self,
        owner: str,
        parameter_specs: dict[str, TypeSpec | None],
        visiting: frozenset[str] = frozenset(),
        _memo: set | None = None,
    ) -> bool:
        """Carry exact value types through deferred callable argument edges.

        Function definitions are analyzed before their concrete top-level call
        sites.  Consequently ``wrapper(a) => identity(a)`` initially creates
        both ``FuncInfo`` records with scalar fallbacks.  The definition pass
        already captured identity-keyed parameter-flow edges for deferred map
        history validation; reuse those exact edges to carry the concrete
        ``TypeSpec`` inward, then infer returns on the way back out.

        Queries are memoized by function and input types, never by call path.
        A diamond therefore visits each concrete signature once. A map of
        another type than a declared parameter is refused; other distinct value
        families are retained at their written calls for clone specialization.
        A method's parameter without a type learns a collection, an object or a
        drawing this way; its numbers and texts go by the profile of each call.
        """
        if owner in visiting:
            return False
        if not any(
            spec is not None
            and (spec.kind != "primitive" or spec.name == "string")
            for spec in parameter_specs.values()
        ):
            return False
        if _memo is None:
            _memo = set()
        profile = (owner, tuple(parameter_specs.items()))
        if profile in _memo:
            return False
        _memo.add(profile)

        func_info = next(
            (info for info in self._func_infos if info.name == owner),
            None,
        )
        func_def = self._func_defs.get(owner)
        is_method = func_def is None and owner in self._method_signatures
        if is_method:
            func_def = self._method_signatures[owner].declaration
        if func_info is None or func_def is None:
            return False
        if self._budget is not None:
            self._budget.check(func_def.loc, Phase.ANALYZER)

        changed = False
        while len(func_info.param_type_specs) < len(func_def.params):
            func_info.param_type_specs.append(None)
        declared_specs = list(
            self._func_param_type_specs.get(owner)
            or self._param_type_specs_from_def(func_def)
        )
        while len(declared_specs) < len(func_def.params):
            declared_specs.append(None)

        given = tuple(parameter_specs.get(name) for name in func_def.params)
        if is_method and not self._takes_own_type(owner, given):
            return False
        for name, declared, incoming in zip(func_def.params, declared_specs, given):
            if (
                declared is not None and incoming is not None
                and declared != incoming
                and (declared.kind == "map" or incoming.kind == "map")
            ):
                from ..diagnostic_codes import render_diagnostic

                message, _ = render_diagnostic("PF-E2095", {
                    "function_name": func_def.name,
                    "argument_type": public_type_name(incoming),
                    "parameter_type": public_type_name(declared), "name": name,
                })
                self._error(message, func_def.loc)
        another_kind = self._hands_over_another_kind(func_info, given)
        for index, param_name in enumerate(func_def.params):
            incoming = parameter_specs.get(param_name)
            if (incoming is None or func_info.param_type_specs[index] is not None
                    or (is_method and incoming.kind == "primitive")):
                continue
            func_info.param_type_specs[index] = incoming
            changed = True

        next_visiting = visiting | {owner}
        edges = self._deferred_param_call_edges.get(owner, [])
        # Nested actual arguments can depend on a sibling edge's newly learned
        # return spec.  A bounded local fixed point removes source-order
        # dependence without turning this into whole-program re-analysis.
        for _ in range(max(1, len(edges) + 1)):
            pass_changed = False
            for (
                call_id,
                callee_owner,
                callee_param_names,
                bound_args,
                parameter_nodes_by_arg,
            ) in edges:
                callee_specs: dict[str, TypeSpec | None] = {}
                for index, param_name in enumerate(callee_param_names):
                    arg = bound_args[index] if index < len(bound_args) else None
                    if arg is None:
                        callee_specs[param_name] = None
                        continue
                    parameter_nodes = (
                        parameter_nodes_by_arg[index]
                        if index < len(parameter_nodes_by_arg)
                        else {}
                    )
                    overrides = {
                        node_id: parameter_specs.get(name)
                        for node_id, name in parameter_nodes.items()
                    }
                    inferred = self._history_receiver_type_spec(
                        arg, overrides
                    )
                    if (inferred is None and parameter_nodes
                            and any(spec is not None and spec.kind != "primitive"
                                    for spec in overrides.values())):
                        facts = {
                            name: parameter_specs.get(name)
                            for name in parameter_nodes.values()
                        }
                        inferred = OperatorTypeQuery(self, facts)._type_spec_from_expr(arg)
                    callee_specs[param_name] = inferred
                # A bare ``na`` actual argument acquires the one unambiguous
                # map type carried by its sibling arguments.  This is needed
                # for wrappers such as ``select(c, m) => choose(c, m, na)``;
                # without it the inner untyped parameter remains scalar even
                # though Pine context-types the na handle.  Multiple distinct
                # map specs stay unresolved rather than guessing.
                concrete_map_specs = {
                    spec
                    for spec in callee_specs.values()
                    if spec is not None and spec.kind == "map"
                }
                if len(concrete_map_specs) == 1:
                    contextual_map_spec = next(iter(concrete_map_specs))
                    for index, param_name in enumerate(callee_param_names):
                        arg = (
                            bound_args[index]
                            if index < len(bound_args)
                            else None
                        )
                        if (
                            callee_specs.get(param_name) is None
                            and (
                                isinstance(arg, NaLiteral)
                                or (
                                    isinstance(arg, Identifier)
                                    and arg.name == "na"
                                )
                            )
                        ):
                            callee_specs[param_name] = contextual_map_spec
                self._callable_bound_param_specs_by_node[call_id] = tuple(
                    callee_specs.get(name) for name in callee_param_names
                )
                self._callable_edge_specs[(
                    owner, given, call_id,
                )] = self._callable_bound_param_specs_by_node[call_id]
                if self._propagate_deferred_callable_specs(
                    callee_owner,
                    callee_specs,
                    next_visiting,
                    _memo,
                ):
                    pass_changed = True
            changed = changed or pass_changed
            if not pass_changed:
                break

        terminal = self._direct_terminal_return_expr(func_def)
        return_spec = None
        scalar_return_type = None
        exact = self._callable_value_return_spec(func_def, parameter_specs)
        if self._is_exact_result(exact, another_kind or is_method):
            return_spec = exact
            self._callable_return_specs_by_profile[(owner, given)] = exact
            if exact.kind == "primitive":
                scalar_return_type = self._primitive_pine_type_from_spec(exact)
        if another_kind:
            return changed
        if isinstance(terminal, Identifier) and terminal.name in parameter_specs:
            candidate = parameter_specs.get(terminal.name)
            if candidate is not None and candidate.kind == "map":
                return_spec = candidate
        if return_spec is None:
            return_spec = self._terminal_map_selection_return_spec(
                terminal, parameter_specs
            )
        if return_spec is None:
            terminal_map_call = self._terminal_map_call_return(
                terminal, parameter_specs
            )
            if terminal_map_call is not None:
                terminal_return_type, candidate = terminal_map_call
                if candidate is not None and candidate.kind == "map":
                    return_spec = candidate
                elif terminal_return_type not in {
                    PineType.UNKNOWN, PineType.VOID
                }:
                    scalar_return_type = terminal_return_type
        if return_spec is None:
            candidate = self._type_spec_from_expr(terminal)
            if candidate is not None and candidate.kind == "map":
                return_spec = candidate
        if return_spec is not None:
            established_return = self._func_return_type_specs.get(owner)
            # The definition can have a number for the name that it ends in,
            # where this call gets a text or an object.
            if (established_return is None
                    or (established_return.kind == "primitive"
                        and (return_spec.kind != "primitive" or return_spec.name == "string"))
                    or self._names_the_elements(
                        established_return, return_spec,
                        func_info.param_type_specs, given)):
                self._func_return_type_specs[owner] = return_spec
                func_info.return_type_spec = return_spec
                changed = True
            elif established_return == return_spec:
                if func_info.return_type_spec is None:
                    func_info.return_type_spec = return_spec
                    changed = True
            if return_spec.kind == "primitive":
                result_type = self._primitive_pine_type_from_spec(return_spec)
                if result_type != PineType.UNKNOWN:
                    func_info.return_type = result_type
                    self._keep_answer(owner, result_type)
            elif return_spec.kind == "udt":
                func_info.udt_return_type = return_spec.name
                self._func_udt_return_types[owner] = return_spec.name
            # A different established return belongs to another concrete map
            # specialization.  Keep it unchanged rather than falsely widening.

        if scalar_return_type is None and isinstance(terminal, FuncCall):
            callee = terminal.callee
            callee_name = (
                callee.name if isinstance(callee, Identifier) else None
            )
            callee_info = next(
                (
                    info
                    for info in self._func_infos
                    if info.name == callee_name
                ),
                None,
            )
            own_type = self._primitive_pine_type_from_spec(
                self._callable_return_specs_by_profile.get((
                    callee_name,
                    self._callable_edge_specs.get((owner, given, id(terminal))),
                )))
            if own_type != PineType.UNKNOWN:
                scalar_return_type = own_type
            elif (
                callee_info is not None
                and callee_info.return_type
                not in {PineType.UNKNOWN, PineType.VOID}
            ):
                scalar_return_type = callee_info.return_type
        if (
            return_spec is None
            and scalar_return_type is not None
            and func_info.return_type != scalar_return_type
        ):
            func_info.return_type = scalar_return_type
            self._keep_answer(owner, scalar_return_type)
            changed = True

        return changed

    def _visit_Subscript(self, node: Subscript) -> PineType:
        obj_type = self._visit(node.object)
        self._visit(node.index)
        self._refuse_constant_history(node)
        self._refuse_collection_field_history(node)

        object_spec = self._history_receiver_type_spec(node.object)
        if object_spec is not None and object_spec.kind in {"array", "matrix", "map"}:
            use = self._history_checker().operator_use(node)
            if use is not None:
                # Check a proven history value before an unsupported runtime
                # history can hide its operand domain. A deferred condition
                # already guarantees refusal after declarations finish.
                owner, op, operands = use
                if self._check_operator_operands(owner, op, operands):
                    return obj_type
        self._note_expression_history_read(
            node, object_spec,
            self._enclosing_func_names[-1] if self._enclosing_func_names else None)

        # An untyped parameter has no aggregate TypeSpec during the function
        # definition pass.  Remember only the identifier nodes that resolved
        # to actual parameters; the call handler validates them before any
        # codegen state is committed.
        for owner, parameter_nodes in self._parameter_identifiers_in_expr(
            node.object
        ).items():
            self._deferred_param_history_refs.setdefault(owner, []).append(
                (node, parameter_nodes)
            )

        self._register_history_receiver(node, object_spec)
        return obj_type

    def _note_history_declaration(
        self, read: Identifier, sym: Symbol, *, over_map: bool = False,
    ) -> None:
        """Keep the declaration whose history is read through ``read``.

        The lexical binding decides: a callable's scope holds one symbol for
        the declarations of a name in all its blocks. The symbol answers for a
        read the binder has not seen.
        """
        key = self._value_bindings.ctor_binding(read)
        if key is None:
            declaration = getattr(sym, "_pf_decl_node_id", None)
            if declaration is None:
                return
            key = (declaration, getattr(sym, "_pf_decl_binding_name", read.name))
        self._history_declarations.add(key)
        if over_map:
            self._histories_over_maps.add(key)

    def _register_history_receiver(
        self, node: Subscript, object_spec: TypeSpec | None, *, script_symbol: Symbol | None = None,
    ) -> None:
        """Record the bar field or exact variable binding whose history is read."""
        if isinstance(node.object, Identifier):
            name = node.object.name
            sym = script_symbol or self._identifier_symbol(node.object)
            local_declaration = (
                sym is not None and sym.scope != "global"
                and bool(self._collection_scope_stack)
                and getattr(sym, "_pf_decl_node_id", None) is not None
            )
            if name in BAR_FIELDS and not local_declaration and script_symbol is None:
                if (sym is not None and sym.scope == "global" and sym.pine_type == PineType.STRING
                        and isinstance(getattr(sym, "_pf_decl_node", None), VarDecl)):
                    self._price_string_history_reads.append((node, object_spec, sym))
                else:
                    self._series_bar_fields.add(name)
            else:
                if sym is not None:
                    if getattr(sym, "_pf_shadows_map_state", False):
                        self._note_history_declaration(node.object, sym, over_map=True)
                    # A collection's history: copies kept beside the
                    # variable, not a scalar Series of it.
                    if (sym.type_spec is not None
                            and sym.type_spec.kind in ("array", "matrix", "map")):
                        self._note_collection_history_read(node, name, sym)
                    else:
                        sym.is_series = True
                        self._note_history_declaration(node.object, sym)
                        parameter_owner = getattr(sym, "_pf_parameter_owner", None)
                        if parameter_owner is not None:
                            self._named_parameter_series.add(name)
                            self._func_series_vars.setdefault(
                                parameter_owner, set()
                            ).add(name)
                            return
                        exact_member = getattr(sym, "_pf_var_member_name", None)
                        if exact_member is not None:
                            self._series_var_members.add(exact_member)
                        decl_node_id = getattr(sym, "_pf_decl_node_id", None)
                        if decl_node_id is not None:
                            self._series_decl_nodes.add(decl_node_id)
                            binding_name = getattr(
                                sym, "_pf_decl_binding_name", name
                            )
                            self._series_decl_bindings.add(
                                (decl_node_id, binding_name)
                            )
                        global_sym = self._symbols.global_scope.symbols.get(name)
                        shadows_map_state = (
                            sym.scope != "global"
                            and global_sym is not None
                            and self._type_spec_contains_map(global_sym.type_spec)
                        )
                        # ``_series_vars`` is a legacy global-by-name set. Do
                        # not let a lexical scalar series local poison a
                        # same-named global PineMap member; the scoped series
                        # registry below is authoritative for the function. A
                        # ``var`` that is not marked above gets a member of its
                        # own in ``_qualify_colliding_func_var_members``.
                        if shadows_map_state:
                            self._note_history_declaration(
                                node.object, sym, over_map=exact_member is None)
                        else:
                            self._series_vars.add(name)
                        # Track callable-scoped series vars. Method symbol
                        # scopes use ``method_Type_name`` while every later
                        # clone/remap table is keyed by canonical
                        # ``Type.method`` identity.
                        func_name: str | None = None
                        if sym.scope and sym.scope.startswith("func_"):
                            func_name = sym.scope[5:]
                        elif (
                            sym.scope != "global"
                            and self._collection_scope_stack
                        ):
                            func_name = self._collection_scope_stack[-1]
                        if func_name is not None:
                            if func_name not in self._func_series_vars:
                                self._func_series_vars[func_name] = set()
                            self._func_series_vars[func_name].add(name)
                        self._note_function_global_history_read(node, name, sym)
        elif not is_session_history(node):  # A session flag has stores of its own.
            builtin = builtin_variable(node.object)
            if builtin is not None:
                self._note_function_global_history_read(node, builtin)

    def _refuse_constant_history(self, node: Subscript) -> None:
        """The history of a value that is written there or is a built-in
        constant: TradingView refuses ``6[1]`` with this sentence (CE10167)
        and ``strategy.long[1]`` for its type (CE10123). A library of version 5 may read
        it, so its code is left alone."""
        value = node.object
        if not self._is_source_form(node) or not isinstance(
                value, (NumberLiteral, StringLiteral, BoolLiteral, ColorLiteral)
        ) and builtin_constant(value) is None:
            return
        raise CompileError([Diagnostic(
            level=Level.ERROR,
            phase=Phase.ANALYZER,
            location=node.loc or SourceLocation(self._filename, 1, 1, 1),
            message=("The history-referencing operator can not be used on literals "
                     "or built-in constants."),
            hint="The value is the same on every bar. Leave the brackets out.",
        )])

    def _refuse_collection_field_history(self, node: Subscript) -> None:
        """The history of an object's array, matrix or map field: TradingView
        refuses ``h.xs[1]`` and ``(h.xs)[1]`` alike ("Cannot use the
        history-referencing operator on fields of user-defined types",
        CE10290: fixtures/array_history_tv ahist_field_noparen,
        ahist_field_paren, ahist_mfield) and takes ``(h[1]).xs``. The C++
        indexed the field's current collection."""
        field = node.object
        if not isinstance(field, MemberAccess):
            return
        owner = self._history_receiver_type_spec(field.object)
        if (owner is None or owner.kind != "udt"
                or owner.name not in self._udt_fields):
            return
        spec = (self._udt_field_type_specs.get(owner.name) or {}).get(field.member)
        if spec is None or spec.kind not in ("array", "matrix", "map"):
            return
        receiver = (field.object.name if isinstance(field.object, Identifier)
                    else "object")
        raise CompileError([Diagnostic(
            level=Level.ERROR,
            phase=Phase.ANALYZER,
            location=node.loc or SourceLocation(self._filename, 1, 1, 1),
            message=(f"{receiver}.{field.member}[...]: TradingView refuses the "
                     "history-referencing operator on fields of user-defined "
                     "types (CE10290)."),
            hint=(f"Read the field of the object's history: "
                  f"({receiver}[1]).{field.member}."),
        )])

    def _history_checker(self) -> CollectionHistoryChecker:
        """The script's collection history checker, built when the visit first
        meets such a read."""
        if self._collection_history_checker is None:
            self._collection_history_checker = CollectionHistoryChecker(
                self._ast, self._collection_history_name_kind)
        return self._collection_history_checker

    def _collection_history_name_kind(self, name: str) -> str | None:
        """``array`` / ``matrix`` / ``map`` / ``scalar`` for a script
        variable, else None (collection_history.CollectionHistoryChecker)."""
        sym = self._symbols.global_scope.symbols.get(name)
        if sym is None:
            return None
        spec = getattr(sym, "type_spec", None)
        if spec is not None and spec.kind in ("array", "matrix", "map"):
            return spec.kind
        if sym.pine_type in (PineType.INT, PineType.FLOAT, PineType.BOOL,
                             PineType.STRING, PineType.COLOR):
            return "scalar"
        return None

    def _note_member_writer(self, sym, name: str, node) -> None:
        """A declaration writing the class member of its name (the script's
        top level and its blocks): a sibling block's declaration of the name
        closes another one's array history before it writes
        (codegen/collection_history.py)."""
        if sym.scope == "global":
            self._member_writer_decls.setdefault(name, set()).add(id(node))

    def _collection_history_raise(self, decision, node) -> None:
        raise CompileError([Diagnostic(
            level=Level.ERROR,
            phase=Phase.ANALYZER,
            location=(getattr(decision.node, "loc", None) or node.loc
                      or SourceLocation(self._filename, 1, 1, 1)),
            message=decision.message,
            hint=decision.hint,
        )])

    def _note_expression_history_read(
        self, node: Subscript, spec, owner: str | None,
    ) -> None:
        """Decide the history of an expression whose value is a collection
        (a call's result, a selection): TradingView reads what the
        expression gave k bars back (fixtures/array_history_tv ahist_fn
        ``c1``), so it is a variable without a name. ``owner``: the function
        whose body holds it."""
        if (isinstance(node.object, Identifier) or spec is None
                or spec.kind not in ("array", "matrix", "map")):
            return
        self._register_collection_read(HistoryRead(
            node=node, name=EXPRESSION_NAME, kind=spec.kind, spec=spec,
            in_callable=owner is not None, is_parameter=False,
            is_global=owner is None, is_var=False, decl_node_id=id(node),
            owner=owner if owner not in self._excluded_array_history_owners else None,
        ))

    def _note_collection_history_read(self, node: Subscript, name: str, sym) -> None:
        """Decide ``a[k]`` of an array, a matrix or a map variable
        (collection_history.py): annotate a supported read and refuse a
        refused one."""
        decl_node_id = getattr(sym, "_pf_decl_node_id", None)
        owner = self._enclosing_func_names[-1] if self._enclosing_func_names else None
        read = HistoryRead(
            node=node,
            name=name,
            kind=sym.type_spec.kind,
            spec=sym.type_spec,
            in_callable=bool(self._enclosing_func_names),
            is_parameter=getattr(sym, "_pf_parameter_owner", None) is not None,
            is_global=sym.scope == "global",
            is_var=bool(sym.is_var),
            decl_node_id=decl_node_id,
            scope_name=sym.scope or "",
            owner=owner if owner not in self._excluded_array_history_owners else None,
        )
        self._register_collection_read(read)

    def _is_present_read(self, read: HistoryRead, decision: Decision) -> bool:
        """Whether ``a[0]`` has to be written as ``a``: TradingView takes the
        collection itself there, and the rules for its past refuse the read.
        What TradingView refuses stays refused, and an assignment to ``a[0]``
        stays as it is."""
        node, checker = read.node, self._history_checker()
        key = read_key(node)
        if (self._present_reads is None or key is None or key in self._present_reads
                or literal_offset(node) != 0 or decision.outcome != REFUSED
                or checker.is_assignment_target(node)):
            return False
        uses = NameUses()
        uses.add(checker.use(node, read.kind, f"{read.name}[0]"))
        return uses.reject is None

    def _register_collection_read(self, read: HistoryRead) -> None:
        node = read.node
        decision = self._history_checker().decide(read)
        if node.annotations and COLLECTION_HISTORY_ANNOTATION in node.annotations:
            node.annotations = dict(node.annotations)
            del node.annotations[COLLECTION_HISTORY_ANNOTATION]
        if self._is_present_read(read, decision):
            # The translation starts over with the name in this place. Until then
            # the read is a collection like any other, so that the rest is found too.
            self._present_found.add(read_key(node))
            decision = Decision(SUPPORTED, "copy")
        if decision.outcome == REFUSED:
            self._collection_history_raise(decision, node)
        if decision.outcome == SUPPORTED:
            node.annotations = dict(node.annotations or {})
            node.annotations[COLLECTION_HISTORY_ANNOTATION] = {
                "var": read.name, "kind": read.kind, "use": decision.use,
                "spec": read.spec, "member": None,
            }
            if not any(r.node is node for r in self._collection_history_reads[-1:]):
                self._collection_history_reads.append(read)

    def _collection_history_is_supported(self, node: Subscript) -> bool:
        """Whether the checker supports the history read ``node`` (decided
        where the visit met it; a read not met yet keeps its old typing)."""
        checker = self._collection_history_checker
        decision = checker.decision_for(node) if checker is not None else None
        return decision is not None and (
            decision.outcome == SUPPORTED or read_key(node) in self._present_found)

    def _check_collection_history(self) -> dict:
        """The declarations whose history the supported reads need, keyed
        by their members (pineforge_codegen/collection_history.py)."""
        if not self._collection_history_reads:
            return {}
        return self._history_checker().history_variables(
            self._collection_history_reads, self._member_writer_decls)

    def _note_function_global_history_read(
            self, node: Subscript, name: str, sym=None) -> None:
        """Record ``x[k]`` on a script variable, or on a built-in one, in the
        body of a function or a method.

        TradingView builds the history of a series used inside a function
        through each successive call of it: in ``f() => gv[1]``, ``gv[1]`` is
        ``gv`` as that call site saw it on its latest call at or before the
        previous bar, whether ``gv`` is ``var`` or not, and ``bar_index``,
        ``hour`` and ``strategy.equity`` read the same way; the prices and
        times of a bar keep the chart's history
        (tests/fixtures/function_global_history). A method is a function with
        a receiver, and the value can be of any type. Codegen gives every
        emitted body its own buffer, so the function needs one body per call
        site, like any other stateful function.
        """
        if not self._enclosing_func_names or sym is not None and sym.scope != "global":
            return
        if name in CHART_HISTORY_NAMES and getattr(sym, "_pf_decl_node_id", None) is None:
            return
        owner = self._enclosing_func_names[-1]
        reads = self._func_global_history_reads.setdefault(owner, [])
        if name not in reads:
            reads.append(name)
        self._func_global_history_nodes[id(node)] = (owner, name, node)

    def _identifier_symbol(self, node: Identifier) -> Symbol | None:
        """The variable a read names where it is written.

        The question can come after the block around the read has closed. A
        copied global keeps the caller's scope even inside a helper.
        """
        if self._closed_block_symbols:
            own = self._closed_block_symbols.get(
                self._value_bindings.ctor_binding(node))
            if own is not None:
                return own
        scope = (self._symbols.global_scope if (node.annotations or {}).get(GLOBAL_ANNOTATION)
                 else self._symbols.current_scope)
        return scope.resolve(node.name)

    def _record_identifier_binding(self, node, sym):
        # A later type query may revisit the read after its scope has unwound.
        if id(node) not in self._identifier_decl_bindings:
            declaration = getattr(sym, "_pf_decl_node_id", None)
            self._identifier_decl_bindings[id(node)] = (
                (declaration, getattr(sym, "_pf_decl_binding_name", node.name))
                if declaration is not None else None
            )

    def _visit_Identifier(self, node: Identifier) -> PineType:
        sym = self._identifier_symbol(node)
        if (ValueBindings.names_namespace(node)
                or node.name in _NAMESPACE_PREFIX_IDENTIFIERS
                and ValueBindings.namespace_name(node, symbol=sym) is not None):
            return PineType.VOID
        local_builtin = (
            node.name in BUILTIN_VARS and sym is not None
            and sym.scope != "global" and bool(self._collection_scope_stack)
            and getattr(sym, "_pf_decl_node_id", None) is not None
        )
        block_owner = getattr(sym, "_pf_script_block_owner", None)
        self._record_identifier_binding(node, sym)
        if (id(node) not in self._identifier_binding_scopes
                and node.name in BUILTIN_VARS
                and (node.name not in BAR_FIELDS or local_builtin)
                and getattr(sym, "_pf_tuple_binding", False)
                and (block_owner is None or any(
                    id(body) == block_owner for body in self._block_node_stack
                ))):
            # Retain this exact tuple read after its lexical scope unwinds.
            node.annotations = {
                **(node.annotations or {}), "tuple_builtin_binding": True,
            }
        elif (id(node) not in self._identifier_binding_scopes
                and node.name in BUILTIN_VARS
                and (node.name not in BAR_FIELDS or local_builtin)
                and getattr(sym, "_pf_decl_node_id", None) is not None
                and (block_owner is None or any(
                    id(body) == block_owner for body in self._block_node_stack
                ))):
            # A script variable named like a builtin variable (``float second
            # = na``): this read, while its declaration is in scope, is the
            # user's, not the builtin's. Retained like the tuple form above.
            node.annotations = {
                **(node.annotations or {}), "builtin_shadow_binding": True,
            }
        # Later type queries can revisit a read after its source scope ended.
        # Validate only its first visit, while lexical ownership is live.
        if id(node) not in self._identifier_binding_scopes and self._is_source_form(node):
            self._value_bindings.check_use(node)
        if id(node) not in self._identifier_binding_nodes:
            self._identifier_binding_nodes[id(node)] = getattr(sym, "_pf_decl_node", None)
            if self._collection_scope_stack and sym is not None and sym.scope != "global":
                self._callable_read_types[id(node)] = (sym.pine_type, sym.type_spec)
        self._identifier_binding_scopes[id(node)] = (
            getattr(sym, "scope", None) if sym is not None else None
        )
        if sym is not None:
            return sym.pine_type

        # Check if it's a user-defined function
        if node.name in self._func_defs:
            return self._func_return_types.get(node.name, PineType.FLOAT)

        # Check for well-known PineScript built-in functions/types
        # that we didn't pre-populate (nz, na, fixnan, etc.)
        if node.name in ("nz", "na", "fixnan", "int", "float", "bool", "string",
                         "array", "matrix", "label", "line", "box", "table",
                         "log", "map", "type", "__array_literal__",
                         "timestamp", "year", "month", "dayofmonth",
                         "dayofweek", "hour", "minute", "second",
                         "max_bars_back", "timenow", "barssince",
                         "ta", "math", "str", "input", "color",
                         "request", "ticker", "runtime"):
            return PineType.VOID

        # Unknown identifier — treat as float (may be from skipped enum/type blocks)
        return PineType.FLOAT

    def _visit_MemberAccess(self, node: MemberAccess) -> PineType:
        if isinstance(node.object, Identifier):
            # A declaration named apart from a builtin may have kept a
            # qualifier in its original spelling. Once its returned type
            # is known to be a record, this read needs its actual storage.
            binding = ValueBindings.receiver_name(node.object)
            if binding != node.object.name:
                bound = self._symbols.resolve(binding)
                spec = getattr(bound, "type_spec", None)
                if (spec is not None and spec.kind == "udt"
                        and node.member in self._udt_fields.get(spec.name, ())):
                    node.object.name = binding
            sym = self._symbols.resolve(node.object.name)
            if ValueBindings.namespace_name(node.object, symbol=sym) is None:
                # Record this read while its lexical scope is still active.
                self._visit_Identifier(node.object)
                udt_name = getattr(sym, "udt_type_name", None)
                spec = getattr(sym, "type_spec", None) or self._type_spec_from_expr(node.object)
                if udt_name is None and spec is not None and spec.kind == "udt":
                    udt_name = spec.name
                # A parameter's field wins even over a constant. A built-in
                # value the record doesn't declare still belongs to its namespace.
                if (udt_name in self._udt_fields
                        and (node.member in self._udt_fields[udt_name]
                             or not is_namespace_value(node.object.name, node.member))):
                    self._field_receiver_types.setdefault(id(node), udt_name)
                    return self._udt_fields[udt_name].get(node.member, PineType.UNKNOWN)
                if spec is None:
                    return PineType.UNKNOWN
                ValueBindings.bind_fieldless_receiver(node.object, spec)
        constant = self._builtin_constant_info(node)
        if constant is not None:
            return constant.storage_type
        from ..drawing_all import drawing_all_kind
        if drawing_all_kind(node) is not None:
            # Collections use TypeSpec for their shape; PineType stays scalar.
            return PineType.FLOAT
        if self._builtin_sizing_constant(node) is not None:
            return PineType.STRING
        # Handle specific namespaces
        if isinstance(node.object, Identifier):
            ns = node.object.name

            # strategy.* variables and constants
            if ns == "strategy":
                # Direction constants
                if node.member in ("long", "short"):
                    return PineType.INT
                # Commission type constants
                if node.member in ("commission",):
                    return PineType.VOID  # namespace prefix for .percent etc.
                # Integer strategy variables
                if node.member in ("closedtrades", "opentrades", "wintrades",
                                   "losstrades", "eventrades"):
                    return PineType.INT
                # Float strategy variables
                if node.member in ("position_size", "position_avg_price",
                                   "equity", "initial_capital", "netprofit",
                                   "netprofit_percent", "openprofit",
                                   "openprofit_percent", "grossprofit",
                                   "grossprofit_percent", "grossloss",
                                   "grossloss_percent", "max_drawdown",
                                   "max_drawdown_percent", "max_runup",
                                   "max_runup_percent", "avg_trade",
                                   "avg_trade_percent", "avg_winning_trade",
                                   "avg_winning_trade_percent",
                                   "avg_losing_trade", "avg_losing_trade_percent",
                                   "margin_liquidation_price",
                                   "max_contracts_held_all",
                                   "max_contracts_held_long",
                                   "max_contracts_held_short"):
                    return PineType.FLOAT
                # String strategy variables
                if node.member in ("account_currency", "position_entry_name"):
                    return PineType.STRING
                # OCA / direction sub-namespaces
                if node.member in ("oca", "direction", "risk"):
                    return PineType.VOID  # namespace prefix
                # Default for unknown strategy members
                return PineType.INT

            # ta.tr (no parens -- it's a property, not a function call)
            if ns == "ta":
                if node.member == "tr":
                    # ta.tr uses close for previous bar
                    self._series_bar_fields.add("close")
                    self._series_bar_fields.add("high")
                    self._series_bar_fields.add("low")
                    return PineType.FLOAT
                # No-arg TA indicators used as properties (ta.obv, ta.accdist, etc.)
                if node.member in TA_PROPERTY_INDICATORS and node.member in TA_CLASS_MAP:
                    # Create a synthetic FuncCall node for the analyzer
                    synthetic_call = FuncCall(
                        callee=MemberAccess(object=Identifier(name="ta"), member=node.member),
                        args=[], kwargs={},
                    )
                    before = len(self._ta_call_sites)
                    result = self._handle_ta_call(node.member, synthetic_call)
                    # The site belongs to THIS read: key it on the AST node the
                    # codegen will meet (the MemberAccess), not on the synthetic
                    # call nobody else holds. Without this a bare ``ta.vwap``
                    # inside request.security() could not find its own site and
                    # was lowered to the first live CHART member (advanced by the
                    # chart bar AND every requested sub-bar, read through
                    # history_advances_new_bar()); a second top-level read bound
                    # to the first read's member as well.
                    if len(self._ta_call_sites) > before:
                        self._ta_call_sites[-1].node = node
                    return result
                return PineType.FLOAT

            # math.* properties
            if ns == "math":
                return PineType.FLOAT

            # syminfo.*
            if ns == "syminfo":
                from .. import signatures as _pf_sigs
                return _pf_sigs.SYMINFO_VARIABLES.get(
                    f"syminfo.{node.member}",
                    PineType.STRING,
                )

            # color.* constants
            if ns == "color":
                return PineType.COLOR

            # timeframe.*
            if ns == "timeframe":
                key = f"timeframe.{node.member}"
                return sigs.TIMEFRAME_VARIABLES.get(key, PineType.STRING)

            # barstate.* (ishistory, isrealtime, islast, isfirst, etc.)
            if ns == "barstate":
                return PineType.BOOL

            # label.*, line.*, box.*, table.* methods
            if ns in ("label", "line", "box", "table"):
                return PineType.VOID

            # ``session.ismarket`` stands beside constants, ``chart.is_standard``
            # beside colors. Kept as a number, a missing one counts as true.
            if (sigs.BUILTIN_VARIABLES.get(f"{ns}.{node.member}") == PineType.BOOL
                    and not self._declares_type(ns)):
                return PineType.BOOL

            # A constant that is a whole number, or a member refused later.
            if ns in CONSTANT_GROUPS and not self._declares_type(ns):
                return PineType.INT

            # request.* (security, etc.) — skipped but valid
            if ns == "request":
                return PineType.FLOAT

            # runtime.* (error, etc.)
            if ns == "runtime":
                return PineType.VOID

            # chart.* (fg_color, bg_color, etc.)
            if ns == "chart":
                return PineType.COLOR

        # Handle nested member access (e.g., strategy.closedtrades.profit)
        if isinstance(node.object, MemberAccess):
            owner_spec = self._type_spec_from_expr(node.object)
            if owner_spec is not None and owner_spec.kind == "udt" and owner_spec.name:
                field_spec = (self._udt_field_type_specs.get(owner_spec.name) or {}).get(node.member)
                if field_spec is not None:
                    self._field_receiver_types.setdefault(id(node), owner_spec.name)
                    # The receiver is read too: ``(o[1]).inner.v`` reads the
                    # history of ``o`` (fixtures/udt_history_tv udth_ref),
                    # which only its visit registers.
                    self._visit(node.object)
                    return self._type_hint_to_pine(str(field_spec))
            self._visit(node.object)
            # strategy.closedtrades.* and strategy.opentrades.* return types
            if ValueBindings.namespace_name(node.object.object) == "strategy":
                sub = node.object.member
                if sub in ("closedtrades", "opentrades"):
                    return sigs.trade_accessor_type(node.member)
            return PineType.INT

        # General case
        obj_type = self._visit(node.object)
        spec = self._type_spec_from_expr(node.object)
        if spec is not None and spec.kind == "udt":
            self._field_receiver_types.setdefault(id(node), spec.name)
        return PineType.UNKNOWN

    def _visit_TypeAnnotation(self, node: TypeAnnotation) -> PineType:
        return self._type_hint_to_pine(node.type_name)

    # ------------------------------------------------------------------
    # Literal visitors
    # ------------------------------------------------------------------

    def _visit_NumberLiteral(self, node: NumberLiteral) -> PineType:
        if isinstance(node.value, float):
            return PineType.FLOAT
        return PineType.INT

    def _visit_StringLiteral(self, node: StringLiteral) -> PineType:
        return PineType.STRING

    def _visit_BoolLiteral(self, node: BoolLiteral) -> PineType:
        return PineType.BOOL

    def _visit_NaLiteral(self, node: NaLiteral) -> PineType:
        return PineType.NA

    def _visit_ColorLiteral(self, node: ColorLiteral) -> PineType:
        return PineType.COLOR

    def _visit_TupleLiteral(self, node: TupleLiteral) -> PineType:
        element_types = tuple(
            self._visit(elem) for elem in node.elements
        )
        self._tuple_element_types_by_node[id(node)] = element_types
        node.annotations = {
            **(node.annotations or {}),
            "pf_tuple_element_types": element_types,
        }
        # The full types are read here, while the names are in scope; those of
        # a request without data stand with it (external_requests).
        specs = node.annotations.get("tuple_element_specs")
        kinds = element_types
        if specs is None:
            specs = tuple(map(self._type_spec_from_expr, node.elements))
            kinds = self._tuple_value_types(node, specs)
            if PineType.UNKNOWN in kinds:
                self._taken_kinds[id(node)] = tuple(
                    self._written_value_type(item, taken=True) if kind == PineType.UNKNOWN else kind
                    for item, kind in zip(node.elements, kinds))
        missing = tuple(None if self._only_na(item) is None else node.loc
                        for item in node.elements)
        self._tuple_shapes[id(node)] = TupleShape(len(kinds), kinds, tuple(specs), missing)
        return PineType.FLOAT
