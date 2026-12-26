"""Code generator: AnalyzerContext -> C++ source for the PineScript backtester.

This is the new visitor-pattern codegen that reads pre-computed analysis
results from AnalyzerContext instead of walking the AST to collect info.
"""

from __future__ import annotations
import re

from collections import Counter
from dataclasses import dataclass, replace
from functools import cache, cached_property

from ..ast_nodes import (
    ASTNode, Program, StrategyDecl, VarDecl, Assignment, IfStmt, ForStmt, ForInStmt,
    WhileStmt, SwitchStmt, BreakStmt, ContinueStmt, FuncDef,
    BinOp, UnaryOp, Ternary, FuncCall, Subscript, Identifier, MemberAccess,
    NumberLiteral, StringLiteral, BoolLiteral, NaLiteral, TupleAssign,
    ColorLiteral, ImportStmt, TupleLiteral,
    TypeDecl, EnumDecl, MethodDef, TypeField,
)
from ..analyzer import (
    AnalyzerContext,
    BUILTIN_VARS,
    TACallSite,
    FuncInfo,
    FixnanCallSite,
    TA_MULTI_CTOR,
    TA_NO_CTOR,
    TA_PERIOD_ARG,
    TA_LENGTH_ONLY_DEFAULT_SOURCE,
)
from ..analyzer.value_bindings import ValueBindings, _declared_names
from ..builtin_constants import is_namespace_value
from ..collection_history import history_annotation
from ..diagnostic_codes import render_diagnostic
from ..symbols import PineType, TypeSpec, public_type_name
from .. import signatures as sigs
from ..dialects import DEFAULT_OPERATIONS, unit_period_source
from ..drawing_all import drawing_all_kind, observed_table_types
from ..errors import CodegenInvariantError, CompileError, Diagnostic, Level, Phase, SourceLocation
from ..limits import TimeBudget, check_function_copies, iter_ast_nodes, syntax_children
from ..loop_types import FLOAT_REASSIGNMENT
from ..matrix_overloads import is_number_type, matrix_right_side
from ..operator_chains import as_written, chain_operands
from ..reference_casts import na_reference_cast_kind
from ..request_objects import NOT_GIVEN_ANNOTATION
from ..security_contexts import (
    REQUESTED_LINE_ANNOTATION, builds_heikinashi_id, requested_whole,
)
from . import graph_journal
from .array_ids import ArrayIDs, plan_array_ids
from .capacities import CapacityPolicy, validate_codegen_options
from ..session_reads import (
    builtin_variable, emitted_builtin_histories, emitted_session_reads, is_builtin_history,
)
from ..block_locals import block_declarations, decl_key
from ..pine_spelling import (
    expr_start, input_call_spans, pine_string_literal,
    spell_input_call, sub_identifiers, sub_outside_literals,
)
from ..written_types import WrittenTypes, compact_type


@dataclass(frozen=True)
class _StableVarCtorLiteral:
    """Exact declaration identity admitted by the TA-length literal route."""

    value: int
    declaration_id: int
    top_level_index: int

# ---------------------------------------------------------------------------
# Mapping tables — definitions live in ``tables.py``; re-imported here so
# inline references inside this module (BAR_FIELDS[name], MATH_FUNC_MAP[fn],
# etc.) keep resolving without qualification. The package-level
# ``__init__.py`` re-exports the same names for external consumers
# (``support_checker.py`` and external test imports).
# ---------------------------------------------------------------------------

from .tables import (
    BAR_FIELDS,
    BAR_BUILTINS,
    BAR_SERIES_PUSH,
    DRAWING_TYPE_TO_CPP,
    INT64_BUILTINS,
    SECURITY_OHLC_BAR_FIELDS,
    TA_RETURNS_BOOL,
    TA_COMPUTE_ARGS,
    TA_IMPLICIT_COMPUTE_FULL,
    TA_IMPLICIT_APPEND,
    TA_TUPLE_FIELDS,
    PINE_TYPE_TO_CPP,
    SKIP_FUNC_NAMES,
    SKIP_NAMESPACES,
    SYMINFO_MEMBER_MAP,
    COLOR_CONST_MAP,
    ARRAY_NEW_CTORS,
    ARRAY_METHODS,
    ARRAY_JOURNAL_DELTA_METHODS,
    ARRAY_JOURNAL_FULL_METHODS,
    ARRAY_JOURNAL_READ_METHODS,
    MAP_METHODS,
    MATRIX_METHODS,
    MATRIX_METHOD_KWARGS,
    MATRIX_NUMERIC_ONLY,
    MATRIX_RECEIVER_KEYWORD,
    MATRIX_RETURNING_METHODS,
    MATRIX_SORT_ALLOWED_GENERIC_ELEMS,
    MATH_FUNC_MAP,
    PINE_MATH_CPP,
    STR_FUNC_MAP,
    PERIOD_FROM_HELPER_CPP,
    ROUND_TO_MINTICK_HELPER_CPP,
    SYMINFO_SESSION_HELPER_CPP,
    TIME_TRADINGDAY_HELPER_CPP,
    _MATH_SIGN_CPP_FN,
    _merge_kwargs,
    calls_pine_math,
)

# A UDT field of array type. Pine arrays are references: ``T.new(a)`` holds
# the array ``a`` itself, not a copy. The field aliases a script ``var``
# array its record is built from (its storage lives as long as the strategy
# and keeps its identity across bars), and owns, by move or copy, any other.
# Copying the field shares what it holds, as Pine's shallow ``copy()`` does.
UDT_ARRAY_FIELD_CPP = r"""
template <typename T>
class _PFArrayField {
public:
    _PFArrayField() = default;
    _PFArrayField(const std::vector<T>& value)
        : owned_(std::make_shared<std::vector<T>>(value)), data_(owned_.get()) {}
    _PFArrayField(std::vector<T>&& value)
        : owned_(std::make_shared<std::vector<T>>(std::move(value))),
          data_(owned_.get()) {}
    static _PFArrayField alias(std::vector<T>& value) {
        return _PFArrayField(&value);
    }
    bool is_na() const { return data_ == nullptr; }
    std::vector<T>& operator*() const {
        if (is_na())
            _PF_NA_STOP("array", "Cannot call array methods when ID of array is 'na'.");
        return *data_;
    }
    const std::shared_ptr<std::vector<T>>& owned() const { return owned_; }
    std::vector<T>* data() const { return data_; }
    void rebind(std::shared_ptr<std::vector<T>> owned, std::vector<T>* data) {
        owned_ = std::move(owned);
        data_ = data;
    }

private:
    explicit _PFArrayField(std::vector<T>* data) : data_(data) {}

    std::shared_ptr<std::vector<T>> owned_;
    std::vector<T>* data_ = nullptr;
    PF_SAVED_INSIDE(_PFArrayField) {
        visit(self.owned_);
        visit(self.data_);
    }
};
"""

ARRAY_JOURNAL_CPP = r"""
class @JOURNAL@ {
    struct Entry {
        const void* owner;
        uint64_t generation;
        bool committed;
        std::function<void()> undo;
    };
    std::vector<Entry> entries_;
    uint64_t generation_ = 0;
    bool active_ = false;
    bool replaying_ = false;
    // Lists with a full copy among the entries. Going back ends at that copy,
    // so nothing more is written down for them.
    std::vector<const void*> copied_;
    bool recording() const { return active_ && !replaying_; }
    bool recording(const void* array) const {
        return recording() && std::find(copied_.begin(), copied_.end(), array) == copied_.end();
    }
    // How many old entries of each list this calculation has written down.
    struct Written { uint64_t generation = 0; size_t entries = 0; };
    std::unordered_map<const void*, Written> written_;
    // After as many old entries as the list has now, one full copy takes the
    // place of all that would follow.
    template <typename T>
    bool saves_entry(std::vector<T>& array) {
        if (!recording(&array)) return false;
        auto& written = written_[&array];
        if (written.generation != generation_) written = {generation_, 0};
        if (written.entries++ < array.size()) return true;
        save_full(array);
        return false;
    }
    template <typename T, typename F>
    size_t append(std::vector<T>& array, F&& undo, bool committed) {
        entries_.push_back(Entry{&array, generation_, committed,
                                std::forward<F>(undo)});
        return entries_.size() - 1;
    }
public:
    struct Token { const void* owner; uint64_t generation; };
    @JOURNAL@() = default;
    @JOURNAL@(const @JOURNAL@&) = delete;
    @JOURNAL@& operator=(const @JOURNAL@&) = delete;
    @JOURNAL@(@JOURNAL@&&) = delete;
    @JOURNAL@& operator=(@JOURNAL@&&) = delete;

    uint64_t next_generation() const {
        if (generation_ == std::numeric_limits<uint64_t>::max())
            throw std::overflow_error("Array checkpoint generation exhausted");
        return generation_ + 1;
    }
    void begin(uint64_t generation) noexcept {
        entries_.clear();
        copied_.clear();
        generation_ = generation;
        active_ = true;
    }
    void reset_for_run() noexcept {
        entries_.clear();
        copied_.clear();
        active_ = false;
        replaying_ = false;
    }
    bool empty() const { return entries_.empty(); }
    template <typename T>
    void validate(const Token& token, const std::vector<T>& array) const {
        if (!active_ || token.owner != &array || token.generation != generation_)
            throw std::logic_error("Invalid array checkpoint owner or generation");
    }
    void restore() {
        struct ReplayGuard {
            bool& flag;
            explicit ReplayGuard(bool& value) : flag(value) { flag = true; }
            ~ReplayGuard() { flag = false; }
        } guard(replaying_);
        while (!entries_.empty()) {
            auto& entry = entries_.back();
            if (entry.generation != generation_)
                throw std::logic_error("Invalid array undo generation");
            if (entry.committed) entry.undo();
            entries_.pop_back();
        }
        written_.clear();
    }
    template <typename T>
    void save_set(std::vector<T>& array, size_t index) {
        if (!saves_entry(array)) return;
        T old = array[index];
        append(array, [owner = &array, index, old = std::move(old)]() {
            (*owner)[index] = old;
        }, true);
    }
    template <typename T>
    void save_remove(std::vector<T>& array, size_t index) {
        if (!saves_entry(array)) return;
        T old = array[index];
        append(array, [owner = &array, index, old = std::move(old)]() {
            owner->insert(owner->begin() + index, old);
        }, true);
    }
    template <typename T>
    void save_full(std::vector<T>& array) {
        if (!recording(&array)) return;
        append(array, [this, owner = &array, old = array]() mutable {
            owner->swap(old);
            copied_.erase(std::remove(copied_.begin(), copied_.end(), owner), copied_.end());
        }, true);
        copied_.push_back(&array);
    }
    template <typename T, typename V>
    void push(std::vector<T>& array, V&& value) {
        if (!recording(&array)) {
            array.push_back(std::forward<V>(value));
            return;
        }
        const size_t size = array.size();
        const size_t entry = append(array, [owner = &array, size]() {
            owner->resize(size);
        }, false);
        array.push_back(std::forward<V>(value));
        entries_[entry].committed = true;
    }
    template <typename T, typename I, typename V>
    typename std::vector<T>::iterator insert(std::vector<T>& array, I position, V&& value) {
        if (!recording(&array)) {
            return array.insert(position, std::forward<V>(value));
        }
        if constexpr (std::is_same_v<T, std::string>) {
            // A throwing element copy must remain recoverable after any partial insertion.
            save_full(array);
            return array.insert(position, std::forward<V>(value));
        }
        const size_t index = position - array.begin();
        const size_t entry = append(array, [owner = &array, index]() {
            owner->erase(owner->begin() + index);
        }, false);
        auto result = array.insert(position, std::forward<V>(value));
        entries_[entry].committed = true;
        return result;
    }
    template <typename T, typename V>
    void replace(std::vector<T>& array, V&& value) {
        save_full(array);
        array = std::forward<V>(value);
    }
    template <typename T>
    void clear(std::vector<T>& array) {
        save_full(array);
        array.clear();
    }
    template <typename T, typename I, typename V>
    void fill(std::vector<T>& array, I first, I last, const V& value) {
        save_full(array);
        std::fill(first, last, value);
    }
    template <typename T, typename I, typename... C>
    void sort(std::vector<T>& array, I first, I last, C... compare) {
        save_full(array);
        std::sort(first, last, compare...);
    }
    template <typename T, typename I>
    void reverse(std::vector<T>& array, I first, I last) {
        save_full(array);
        std::reverse(first, last);
    }
    template <typename T, typename I, typename R>
    typename std::vector<T>::iterator concat(std::vector<T>& array, I position, R first, R last) {
        save_full(array);
        return array.insert(position, first, last);
    }
};
"""

TA_TUPLE_RESULT_TYPES = {
    "macd": "ta::MACDResult",
    "supertrend": "ta::SupertrendResult",
    "dmi": "ta::DMIResult",
    "bb": "ta::BBResult",
    "kc": "ta::KCResult",
    "vwap_bands": "ta::VWAPBandsResult",
    "vwap_anchored_bands": "ta::VWAPBandsResult",
}

# (TA_COMPUTE_ARGS now imported from .tables above.)

# (TA_IMPLICIT_COMPUTE_FULL / TA_IMPLICIT_APPEND / PINE_TYPE_TO_CPP /
#  SKIP_*  / SYMINFO_MEMBER_MAP / COLOR_CONST_MAP all imported from .tables.)

# (ARRAY_METHODS / MAP_METHODS / MATRIX_METHODS / MATRIX_METHOD_KWARGS /
#  MATH_FUNC_MAP / STR_FUNC_MAP / TA_TUPLE_FIELDS / _matrix_add_row /
#  _matrix_add_col / _merge_kwargs all imported from .tables above.)

# Math parameter names live in ``signatures.py`` (sigs.get_param_names).

# CPP_RESERVED + the NamingHelper mixin are pulled in from helpers.py so the
# small naming/walk utilities can be shared with future visitor mixins.
from .ascii import ascii_cpp
from .collection_history import CollectionHistoryEmitter
from .helpers import (
    CPP_RESERVED, INLINE_HISTORY_KINDS, SESSION_FLAG_MEMBERS, NamingHelper,
    checked_int_length, cpp_code_only, number_cpp, pine_truth_cast,
)
from .constant_fold import FoldedBinding, fold_numeric_expression
from .heikinashi import HEIKINASHI_TICKER_ID_CALLS, TICKER_ID_CALLS
from .object_memory import OBJECT_MEMORY_PLACE, object_lines, varip_object_marks
from .object_places import settle_object_memory
from .saved_state import saved_line, saved_strategy_lines, saved_template_lines
from .for_loops import TV_FLOAT_STEP_END_CPP
from .value_types import MAP_DRAWING_VALUE_CPP, requested_value

# TypeInferer mixin owns the ~15 type-spec / C++-type inference helpers
# previously scattered across this module; see ``codegen/types.py``.
from .types import TypeInferer, known_scalar_cpp_type

# TaSiteHelper owns site lookup, .compute() arg construction, and the TA
# call-site machinery. The runtime-reset chain (_resolve_known and friends)
# stays on CodeGen for now because it shares the constructor constant folder.
from .ta import TaSiteHelper

# InputHelper owns Pine input.* analysis (defaults, titles, getter dispatch,
# enum-declared-first guard).
from .input import InputHelper

# SecurityEmitter owns the request.security() lowering pipeline:
# evaluator emission, dispatch, mutable-global rebind, TA-variant binding
# stacks, and the per-call helper plan. Most stateful mixin in the
# package; see its module docstring for the full host-class state contract.
from .security import SecurityEmitter

# RequestedRunEmitter runs lines of the script on the bars of a request that
# has lines of its own. See codegen/requested_run.py.
from .requested_run import RequestedRunEmitter

# TopLevelEmitter owns the top-level C++ section emitters (includes,
# constructor, on_bar, extern "C") plus the per-function emission helpers
# (_emit_func_def / _emit_udt_method_cpp_name) used by both regular
# Pine functions and UDT instance methods.
from .emit_top import (
    ENUM_STRING_INCLUDE, LOOP_CLOCK_INCLUDE, LOOP_PASSES_INCLUDE, LOOP_WATCHDOG_CPP,
    PINE_MATH_INCLUDE, TopLevelEmitter,
)
from .loop_passes import LOOP_PASSES_CPP

# StmtVisitor owns the statement-level visitors (_visit_stmt dispatcher
# plus the per-kind handlers for var-decl, assignment, tuple-assign,
# if/for/while/switch and the if/switch-as-expression lowering).
from .visit_stmt import StmtVisitor
from .visit_expr import ExprVisitor, _BUILTIN_NAMESPACE_NAMES
from .visit_call import CallVisitor
from .lent_texts import settle_lent_texts
from .settled_texts import settle_date_texts, settle_trimmed_texts

# DrawingVisitor detects which drawings the script uses, computes their
# storage limits and translates drawing calls. See codegen/drawing.py.
from .drawing import TABLES_CPP, DrawingVisitor, lower_points

# MarkedCallEmitter owns the place of a call with a history mark and the
# history of a variable on the chart's bars. See codegen/marked_calls.py.
from .marked_calls import MarkedCallEmitter, StatementWalk


# ---------------------------------------------------------------------------
# CodeGen class
# ---------------------------------------------------------------------------

class CodeGen(CallVisitor, ExprVisitor, StmtVisitor, TopLevelEmitter, SecurityEmitter, RequestedRunEmitter, TaSiteHelper, TypeInferer, InputHelper, DrawingVisitor, CollectionHistoryEmitter, MarkedCallEmitter, CapacityPolicy, NamingHelper):
    """Generate C++ from an AnalyzerContext (visitor pattern).

    Mixin chain (Python MRO is left-to-right; method names are
    intentionally kept disjoint across mixins so the order is mostly
    cosmetic):
        * ``CallVisitor``  -- function-call dispatcher (_visit_func_call)
          + per-namespace dispatch helpers (_visit_strategy_call /
          _visit_color_call / _visit_str_call / _visit_math_call /
          _visit_fixnan) + _resolve_func_args kwarg-merging helper
        * ``ExprVisitor``  -- expression-level visitors (_visit_expr
          dispatcher + per-kind handlers _visit_ident /
          _visit_member_access / _visit_binop / _visit_unaryop /
          _visit_subscript)
        * ``StmtVisitor``  -- statement-level visitors (_visit_stmt
          dispatcher + per-kind handlers + if/switch-as-expression)
        * ``TopLevelEmitter`` -- top-level C++ section emitters
          (includes / constructor / on_bar / extern "C") plus the
          per-function emitters used by Pine functions and UDT methods
        * ``SecurityEmitter`` -- ``request.security()`` lowering pipeline
          (evaluators, dispatch, rebind, TA variants)
        * ``RequestedRunEmitter`` -- lines of the script on requested bars
        * ``TaSiteHelper`` -- TA call-site lookup + .compute() arg construction
        * ``TypeInferer``  -- _type_spec_*, _infer_type, _array/_map_method_expr
        * ``InputHelper``  -- Pine ``input.*`` defaults / titles / getter dispatch
        * ``MarkedCallEmitter`` -- calls with a history mark, histories by bars
        * ``NamingHelper`` -- _safe_name / _resolve_callee / _walk_ast / ...

    With CallVisitor extracted (step 10/N), the host class is now a thin
    coordinator that keeps state attributes, the constructor, the
    top-level ``generate()`` orchestrator, prescan helpers
    (_collect_known_vars / _collect_known_var /
    _prescan_strategy_series), and the runtime-reset chain
    (_resolve_known / _is_skip_expr / _runtime_ctor_arg_for_reset /
    _collect_ta_runtime_resets / _emit_ta_runtime_reset) — kept here
    because the chain shares the constructor constant folder.
    """

    _body_ops = DEFAULT_OPERATIONS

    def __init__(self, ctx: AnalyzerContext,
                 budget: TimeBudget | None = None, *,
                 history_capacity: int | None = None,
                 drawing_capacity: int | None = None,
                 loop_timeout_ms: int | None = None,
                 copied_types: frozenset[str] = frozenset(),
                 wide_stores: frozenset = frozenset(),
                 na_lists: frozenset = frozenset(),
                 points_have_names: bool = False) -> None:
        validate_codegen_options(history_capacity, drawing_capacity, loop_timeout_ms, ctx.filename)
        self.ctx = ctx
        self._array_ids = ArrayIDs()
        self._points_have_names = points_have_names
        # User types whose objects are copied with their arrays, and the types
        # a copy was met for that are not among them (codegen/retained_alias.py).
        self._copied_types = copied_types
        self._refused_copies: dict[str, Diagnostic] = {}
        # Where the numbers stand that an array has to hold in 64 bits.
        self._wide_stores = wide_stores
        # The fields for which a request tells whether their array is there
        # (request_objects.ListsCanBeNa).
        self._na_lists = na_lists
        # During emission (declaration id, name) identifies a writer and
        # (None, name) the corresponding class member.
        self._plain_member_types: dict[tuple[int | None, str], str] = {}
        # The places a whole number that can be missing, infinite or a fraction
        # is written to (``_plan_index_int_reads``): a variable, a parameter or
        # a function's result by its declaration, a field by its type, and the
        # elements of all arrays, maps and matrices together. Each has the C++
        # type of its whole numbers, None while it holds a float.
        self._index_int_widths: dict[tuple, str | None] = {}
        # The variables among them that are whole numbers whatever their type.
        self._index_int_whole: set[tuple] = set()
        # Whether a read of one has the type of the double it is stored as.
        self._index_int_doubles = True
        # The values written to a place, the names that read one, and the
        # callees of the calls that return one.
        self._index_int_stores: dict[int, tuple] = {}
        self._index_int_reads: dict[int, tuple] = {}
        self._index_int_calls: set[int] = set()
        # The callees of the calls that give back an element of one.
        self._element_reads: set[int] = set()
        # The indexes, rows and columns that can be infinite or missing, and the
        # parts of loop headers that lose their fraction.
        self._checked_indexes: set[int] = set()
        self._whole_headers: set[int] = set()
        # The writes that decide what a number can be, the answers so far with
        # the values they are of, each place that is read as one such value
        # (``_read_place``), and whether the plan is made (``_can_be``).
        # Until then an element can be anything.
        self._number_writes: dict = dict.fromkeys(
            (self._ELEMENT, self._FLOAT_ELEMENT), [(self._UNKNOWN_VALUE, None)])
        self._number_kinds: dict[tuple, bool] = {}
        self._number_nodes: dict[int | tuple, object] = {}
        self._numbers_are_planned = False
        # What gives a zero whose minus sign a text shows, by its id
        # (``_plan_minus_zeros``).
        self._minus_zeros: dict[int, object] = {}
        # Whether a read is one of a number that can be missing, None where one
        # call of a function decides that, the answers of these calls
        # (``_is_number_here``), and the reads being asked for the type that
        # C++ gives them.
        self._missing_numbers: dict[int, bool | None] = {}
        self._numbers_here: dict[tuple, bool] = {}
        self._asked_numbers: set[int] = set()
        # The names of such fields, persistent variables and history buffers.
        self._index_int_fields: set[str] = set()
        self._index_int_members: dict[str, tuple] = {}
        self._index_int_series: dict[str, tuple] = {}
        self._body_ops = ctx.ast.dialect.grammar.operations
        self._history_capacity = history_capacity
        self._drawing_capacity = drawing_capacity
        self._loop_timeout_ms = 60_000 if loop_timeout_ms is None else loop_timeout_ms
        self._loop_watchdog_count = 0
        # The loops that go on behind the passes that they have made, and how
        # many loops are open around the statement that is written
        # (codegen/loop_passes.py).
        self._kept_loop_count = 0
        self._open_loops = 0
        self._max_bars_back_cap = None
        # How many bars the script asks for of each series, and of the one it
        # reads deepest (codegen/capacities.py).
        self._asked_bars: dict = {}
        self._deepest_read = 0
        # The series a call can hand to a function as they are, each with the
        # parameter that reads it.
        self._handed_series: set[tuple[str, str]] = set()
        # What the program keeps in lists (codegen/memory_sites.py).
        self._list_notes = {}
        self._list_declarations: list[str] = []
        self._lists_grow = False
        self._session_texts = {}
        self._order_shape_calls = {}
        self._order_shape_host_reads: set[str] = set()
        self._order_shape_constructor: list[str] = []
        self._budget = budget
        self._budget_visit_count = 0
        self._init_requested_runs()
        settle_date_texts(self, ctx.ast)
        settle_trimmed_texts(self, ctx.ast)
        settle_lent_texts(self, ctx.ast)
        self._initialise_safe_names(ctx.ast)
        from ..analyzer.callable_history_names import OWN_HISTORY_NAMES
        self._private_history_names = {
            _declared_names(node)[position] for node, _ in iter_ast_nodes(ctx.ast)
            for position in (node.annotations or {}).get(OWN_HISTORY_NAMES, ())
        }
        # Lexical Pine names remain in ``ctx.func_var_members``.  This overlay
        # carries exact class-member identities only for collision-qualified
        # ordinary FuncDefs (identity mappings for every other ordinary UDF).
        self._func_var_storage_names: dict[str, dict[str, str]] = {
            owner: dict(names)
            for owner, names in getattr(
                ctx, "func_var_storage_names", {}
            ).items()
        }
        self._qualified_func_var_raw_names: set[str] = {
            raw_name
            for storage_names in self._func_var_storage_names.values()
            for raw_name, storage_name in storage_names.items()
            if storage_name != raw_name
        }
        self._ordinary_global_binding_names: set[str] = set(
            getattr(ctx, "ordinary_global_binding_names", set())
        )
        self._ordinary_global_series_names: set[str] = set(
            getattr(ctx, "ordinary_global_series_names", set())
        )
        self._nonpersistent_series_decl_names: set[str] = set(
            getattr(ctx, "nonpersistent_series_decl_names", set())
        )
        self._func_nonpersistent_series_vars: dict[str, set[str]] = {
            owner: set(names)
            for owner, names in getattr(
                ctx, "func_nonpersistent_series_vars", {}
            ).items()
        }
        # func_series_vars describes both Series arguments and body locals.
        # A fresh nested instance owns only its body locals. A declaration
        # there can share a parameter's spelling; its exact history still counts.
        parameter_only_names = {
            fi.name: set(fi.node.params).difference(
                self._func_nonpersistent_series_vars.get(fi.name, ())
            )
            for fi in ctx.func_infos if fi.node is not None
        }
        self._func_local_series_names = {
            owner: names.difference(parameter_only_names.get(owner, ()))
            for owner, names in ctx.func_series_vars.items()
        }
        # Exact declarations that are direct children of Program.body.  A
        # same-named declaration inside a top-level ``if``/loop is still a
        # lexical block local; raw membership in ``_global_member_vars`` must
        # not route that nested declaration into the hoisted class member.
        self._ordinary_global_var_decl_nodes: set[int] = {
            id(stmt)
            for stmt in ctx.ast.body
            if isinstance(stmt, VarDecl)
            and not stmt.is_var
            and not stmt.is_varip
        }
        # A persistent local's initializer runs before its private member
        # becomes visible. Each clone must read the storage captured there;
        # its global's constant value is still available for TA sizing.
        self._outer_var_init_reads = {
            id(read)
            for decl, member, _, _, callable_scoped in ctx.var_member_metadata_by_node.values()
            if callable_scoped and member != decl.name and decl.value is not None
            for read, _ in iter_ast_nodes(decl.value)
            if isinstance(read, Identifier) and read.name == decl.name
            and (binding := ctx.identifier_decl_bindings.get(id(read))) is not None
            and binding[0] in self._ordinary_global_var_decl_nodes
        }
        self._direct_program_var_decl_nodes: set[int] = {
            id(stmt)
            for stmt in ctx.ast.body
            if isinstance(stmt, VarDecl)
        }
        self._direct_program_tuple_decl_nodes: set[int] = {
            id(stmt)
            for stmt in ctx.ast.body
            if isinstance(stmt, TupleAssign)
        }
        self._tuple_decl_nodes: dict[int, TupleAssign] = {
            id(node): node for node in self._walk_ast(ctx.ast)
            if isinstance(node, TupleAssign)
        }
        self._direct_program_tuple_bindings: dict[str, tuple[TupleAssign, int]] = {
            name: (stmt, index)
            for stmt in ctx.ast.body
            if isinstance(stmt, TupleAssign)
            for index, name in enumerate(stmt.names)
            if name != "_"
        }
        self._direct_program_tuple_binding_names: set[str] = {
            name
            for stmt in ctx.ast.body
            if isinstance(stmt, TupleAssign)
            for name in stmt.names
            if name != "_"
        }
        # Callable global reads use the class member of a Program tuple
        # binding. Resolved scopes exclude same-named parameters and locals.
        self._callable_global_tuple_names: set[str] = {
            part.name
            for fi in ctx.func_infos
            if fi.node is not None
            for part, _depth in iter_ast_nodes(fi.node)
            if isinstance(part, Identifier)
            and part.name in self._direct_program_tuple_binding_names
            and ctx.identifier_binding_scopes.get(id(part)) == "global"
        }
        self._direct_program_binding_names: set[str] = {
            stmt.name
            for stmt in ctx.ast.body
            if isinstance(stmt, VarDecl)
        }
        self._direct_program_binding_names.update(
            name
            for stmt in ctx.ast.body
            if isinstance(stmt, TupleAssign)
            for name in stmt.names
            if name != "_"
        )
        # Natural csN variants include the named parameter members as well
        # as body locals. Never remap a script or persistent member on behalf
        # of a parameter with that spelling, even if both need history.
        declared_members = self._direct_program_binding_names.union(
            self._qualified_func_var_raw_names,
            (name for name, _ in ctx.global_var_decls),
            (name for name, _, _ in ctx.var_members),
        )
        func_series_members = {
            owner: local_names | (ctx.func_series_vars[owner] - declared_members)
            for owner, local_names in self._func_local_series_names.items()
        }
        self._callable_state_raw_names: set[str] = {
            name
            for members in ctx.func_var_members.values()
            for name, _ptype, _init in members
        }
        self._callable_state_raw_names.update(
            name
            for names in func_series_members.values()
            for name in names
        )

        def func_var_storage(owner: str, raw_name: str) -> str:
            return self._func_var_storage_names.get(owner, {}).get(
                raw_name, raw_name
            )

        self._func_var_storage_name = func_var_storage
        # Security metadata collection can render runtime timeframe
        # expressions before the rest of the constructor state is prepared.
        # Exact persistent-member identity is immutable analyzer output, so
        # initialize it first for every expression visitor.
        self._persistent_var_member_names: set[str] = {
            self._safe_name(name) for name, _, _ in ctx.var_members
        }
        self._series_var_member_names: set[str] = {
            self._safe_name(name)
            for name in getattr(ctx, "series_var_members", set())
        }
        # Build lookup: node id -> TACallSite (only for non-function-local sites)
        self._ta_site_map: dict[int, TACallSite] = {}
        # Build per-call-site TA member name remapping for user functions
        # Maps (func_name, cs_idx) -> {original_member_name: cloned_member_name}
        self._func_cs_ta_remap: dict[tuple[str, int], dict[str, str]] = {}
        # Active TA name remap (set during per-call-site function emission)
        self._active_ta_remap: dict[str, str] = {}
        # Active call-site index (set during per-call-site function emission)
        self._active_call_site_idx: int | None = None
        # Set of TA member names that belong to user functions
        self._func_ta_members: set[str] = set()

        # Build per-call-site var/series member name remapping for user functions
        # Maps (func_name, cs_idx) -> {original_var_name: cloned_var_name}
        self._func_cs_var_remap: dict[tuple[str, int], dict[str, str]] = {}
        # Active var name remap (set during per-call-site function emission)
        self._active_var_remap: dict[str, str] = {}
        # When True (only while lowering a TA runtime-reset length expression
        # through the expression visitor), an input-backed variable identifier
        # renders as an override-aware ``get_input_*()`` read instead of its
        # class member name. The reset can run in ``evaluate_security`` BEFORE
        # the input members are initialised, so it must not depend on their
        # init order. See ``_lower_reset_expr_via_visitor``.
        self._reset_input_getter_mode: bool = False
        # Set of var/series member names that belong to user functions (need cloning)
        self._func_var_members_set: set[str] = set()
        self._precalc_loop_active: bool = False
        # Nonzero while the expression visitor lowers a request.security
        # payload (``_build_security_expr``): the session helper below reads
        # the chart's timeframe, which does not describe the security bar.
        self._security_payload_depth: int = 0
        # The request.security builder's context while its expression visitor
        # fallback lowers a payload node: a user call, TA site, helper-bound
        # name or requested-bar history the visitor reaches under that node is
        # handed back to the builder (``_security_fallback_delegate``).
        self._security_fallback_frame: dict | None = None
        # The statements that run before the arm that is being lowered is
        # chosen (``_security_arm``).
        self._security_arm_lines: list[str] | None = None
        # The calls whose C++ works out the ticker id that a read leaves alone
        # otherwise (``_unpinned_read``).
        self._ids_worked_out: set[int] = set()
        # Whether the evaluator being emitted lowers its payload's user calls
        # under builtin calls, and its typed methods, on the requested bar;
        # whether it did, and the first thing it left on the chart's terms
        # (``_emit_security_evaluator_requested``).
        self._security_requested_calls: bool = True
        self._security_requested_used: bool = False
        self._security_chart_read: tuple | None = None
        # The calls this evaluator leaves on the chart, by the id of the call,
        # with where and why their lowering was refused; and whether one was
        # written. Methods refused before any evaluator is emitted, by request.
        self._security_refused_calls: dict[int, tuple] = {}
        self._security_call_on_chart: bool = False
        self._security_refused_methods: dict[int, dict[int, tuple]] = {}
        # Why the whole evaluator being emitted keeps its calls on the chart.
        self._security_chart_reason: tuple | None = None
        # The writes of a payload's functions into collections of their own,
        # by function (``_security_own_writes``). By request that runs such a
        # function: those with a write outside their blocks that plain calls
        # reach. No build has left the call of one of them on the chart.
        self._security_own_write_stmts: dict[int, dict] = {}
        self._security_writing_requests: dict[int, set[int]] = {}
        # By request: the functions with a ``var`` in an arm that its plain
        # calls reach, by the id of the function, each with that ``var``, and
        # those that read a parameter's past which only the requested bars
        # have, each with that read. None of them is left on the chart either.
        self._security_arm_vars: dict[int, dict[int, VarDecl | Subscript]] = {}
        # Whether the result of a function with a collection, as written, is a
        # double.
        self._security_double_results: dict[int, bool] = {}
        # Whether a script variable that nothing writes again stands for a whole
        # number of C++ where a request reads it (``_security_is_whole``).
        self._security_whole_globals: dict[str, bool] = {}
        # Helper history and the seed used on recomputation share a typed map.
        self._security_helper_stores: dict[str, str] = {}
        self._security_persistent_helper_series: set[str] = set()
        self._security_series_types: dict[str, str] = {}
        # Color var state shares the numeric double map, but reads retain the
        # ordinary packed-ARGB int64_t type (including its na sentinel).
        self._security_color_series: set[str] = set()
        # Each request.security evaluator local's C++ type (a string local
        # takes ``na<std::string>()``; the builder's ``/`` reads it).
        self._security_local_cpp_types: dict[str, str] = {}
        # The type of the array, matrix or map that a request.security
        # evaluator's local holds, by its C++ name; None for another local.
        self._security_local_specs: dict[str, TypeSpec | None] = {}
        # The type of each array, matrix and map that a parameter of a
        # requested function was given (``_security_name_spec``), whether it
        # was given a text (``_security_holds_text``), the type that this has
        # in a list (``_security_given_element``), and the type of a value
        # given to one without a type (``_security_given_type``).
        self._security_given_specs: dict[tuple[int, int], tuple] = {}
        self._security_given_texts: dict[tuple[int, int], tuple] = {}
        self._security_given_elements: dict[tuple[int, int], tuple] = {}
        self._security_given_types: dict[tuple[int, int], tuple] = {}
        # Identifier nodes inside an active top-level rebind statement that
        # resolve to block-local bindings rather than top-level globals.
        self._security_rebind_local_ident_ids: frozenset[int] = frozenset()
        # C++ the security builder hands a synthetic name: a helper-local
        # history index lowered in its helper's scope.
        self._security_raw_cpp: dict[str, str] = {}
        # Set while a request.security TA history index is lowered: an input
        # it reads is its override-aware getter, since the evaluator can run
        # before on_bar initializes the input members.
        self._security_index_inputs: bool = False
        # Set while a requested copy's fixed constructor argument is lowered
        # (``_security_fixed_ctor_args``). It is worked out while no
        # evaluation runs: it names its own request's timeframe, and each
        # declaration it is made of is a local beside it.
        self._security_fixed_argument: bool = False
        # A source input's selected series read at a history offset in a
        # payload (``_security_bar_history_field``): the payload-method
        # pre-pass below reads it before generate() starts the run's own.
        self._security_source_hist_fields: dict[tuple[str, str], tuple] = {}
        # Set while lowering a closed-trade accessor. The constructor is
        # emitted before user bodies, so _generate_cpp resolves the deferred
        # policy marker after every expression (including security evaluators
        # and @pf-trace expressions) has been emitted.
        self._reads_trade_history: bool = False
        # Which nodes a run of their body reaches, and which marked calls go
        # before their statement (codegen/marked_calls.py); the open statement
        # that takes a marked read's call; the calls live code makes, as
        # (caller, call, called copy, whether it is the only one); the copies
        # those lead to and the ones that run once on every bar; the histories
        # every bar carries on; every copy of a function that keeps state, by
        # name; and the variables such as ``ta.obv`` that the start of a bar
        # moves, by member.
        self._statement_walk = StatementWalk()
        self._marked_call_statements = {}
        # What the marked arrays of the body being written gave.
        self._chosen_arrays = []
        self._live_call_edges = set()
        self._called_copies: dict[tuple[str | None, int], str] = {}  # (caller, call) -> copy
        self._chart_copies = frozenset()
        self._every_bar_copies = frozenset()
        self._carried_histories: dict[str, None] = {}
        self._func_instances: dict[str, dict] = {}
        self._ta_variables: dict[str, TACallSite] = {}
        # What a whole number can be, by its node and its function or by its
        # place: a variable, a field, a parameter or a function's result. The
        # places being worked out, those of them the current question has read,
        # what rests on each, all that this question worked out, the first guess
        # and the later ones, what is smaller than its guess, and the operations
        # that count by one (TypeInferer._int_range).
        self._int_ranges: dict = {}
        self._open_int_ranges: set[tuple] = set()
        self._int_range_reads: set[tuple] = set()
        self._int_range_users: dict[tuple, list] = {}
        self._int_range_drafts: list[tuple] = []
        self._first_int_guesses: dict[tuple, tuple] = {}
        self._int_guesses: dict[tuple, tuple] = {}
        self._smaller_int_ranges: dict[tuple, tuple] = {}
        self._int_counts: dict[int, BinOp] = {}
        # Names of ``var`` members that live in a callable scope (not global).
        # Their exact declaration statements own initialization; they must not
        # be initialized by the constructor or the global on_bar preamble.
        self._func_local_var_names: set[str] = set()
        for _owner, _vlist in ctx.func_var_members.items():
            for _n, _, _ in _vlist:
                self._func_local_var_names.add(
                    self._func_var_storage_name(_owner, _n)
                )

        # Build per-function var/series name lists for cloning.
        # For each function with call-site variants, collect ALL function-scoped
        # series vars (from this function AND any sub-functions it calls).
        # This ensures sub-function series vars get cloned for the parent's call sites.
        func_var_originals: dict[str, list[str]] = {}  # func_name -> list of original var names

        # First, collect all function-scoped series vars (union across all functions).
        # Use an ordered, de-duplicated list (NOT a set): set iteration order is
        # PYTHONHASHSEED-randomized, and this order reaches emitted C++ member
        # declarations via ``orig_names`` -> ``func_var_originals`` ->
        # ``_func_cs_var_remap``. ``ctx.func_series_vars`` is a dict whose VALUES
        # are themselves sets (analyzer stores ``dict[str, set]``), so we must
        # iterate each value in ``sorted`` order to be hash-seed independent.
        all_func_scoped_series: list[str] = []
        for owner, svars in self._func_local_series_names.items():
            for sv in sorted(svars):
                exact = self._func_var_storage_name(owner, sv)
                # Only the callee's own storage travels with its caller.
                # A history parameter belongs to the call that supplies it.
                storage = exact if self._safe_name(exact) in self._series_var_member_names else sv
                if storage not in all_func_scoped_series:
                    all_func_scoped_series.append(storage)
        # Also include function-scoped var_members (same ordered-list rationale).
        # ``ctx.func_var_members`` values are lists (already insertion-ordered).
        all_func_scoped_vars: list[str] = []
        for owner, vlist in ctx.func_var_members.items():
            for n, _, _ in vlist:
                exact = self._func_var_storage_name(owner, n)
                if exact not in all_func_scoped_vars:
                    all_func_scoped_vars.append(exact)

        # For each function with call-site cloning (has TA ranges or is called multiple times),
        # include ALL function-scoped series/var vars that could be used in its body.
        # Iterate the dict directly (insertion-ordered) rather than ``set(...keys())``,
        # which would randomize the order of emitted clones across hash seeds.
        for fname in ctx.func_call_site_counts:
            total_cs = ctx.func_call_site_counts[fname]
            if total_cs <= 1:
                continue  # No cloning needed for single-call-site functions
            orig_names: list[str] = []
            # Include function's own vars
            if fname in ctx.func_var_members:
                for n, _, _ in ctx.func_var_members[fname]:
                    exact = self._func_var_storage_name(fname, n)
                    if exact not in orig_names:
                        orig_names.append(exact)
            # Include function's own series vars (set -> sorted for determinism)
            if fname in func_series_members:
                for sv in sorted(func_series_members[fname]):
                    exact = self._func_var_storage_name(fname, sv)
                    storage = (
                        exact
                        if self._safe_name(exact)
                        in self._series_var_member_names
                        else sv
                    )
                    if storage not in orig_names:
                        orig_names.append(storage)
            # Include series vars from sub-functions (they share the same class members)
            for sv in all_func_scoped_series:
                if sv not in orig_names:
                    orig_names.append(sv)
            for sv in all_func_scoped_vars:
                if sv not in orig_names:
                    orig_names.append(sv)
            if orig_names:
                func_var_originals[fname] = orig_names
                self._func_var_members_set.update(orig_names)
                # cs0 uses originals (identity mapping)
                self._func_cs_var_remap[(fname, 0)] = {self._safe_name(n): self._safe_name(n) for n in orig_names}

        # Build cloned var remapping for cs > 0
        for fname, orig_names in func_var_originals.items():
            total_cs = ctx.func_call_site_counts.get(fname, 1)
            for cs_idx in range(1, total_cs):
                remap = {}
                for orig_name in orig_names:
                    safe = self._safe_name(orig_name)
                    # Several enclosing owners can refer to the same clone.
                    # Its identity belongs to the original member + callsite,
                    # independently of which owner first requests its name.
                    remap[safe] = self._generated_class_name(
                        ("var-clone", safe, cs_idx), f"{safe}_cs{cs_idx}"
                    )
                self._func_cs_var_remap[(fname, cs_idx)] = remap
                self._func_var_members_set.update(
                    orig_name for orig_name in orig_names)

        # Build TA site map and per-call-site remapping
        func_ta_originals: dict[str, list[str]] = {}  # func_name -> list of original member names
        for fname, (start, end) in ctx.func_ta_ranges.items():
            indices = (ctx.func_ta_indices or {}).get(fname)
            if indices is None:
                indices = range(start, end)
            orig_names = [ctx.ta_call_sites[i].member_name for i in indices]
            func_ta_originals[fname] = orig_names
            self._func_ta_members.update(orig_names)
            # cs0 uses originals (identity mapping)
            self._func_cs_ta_remap[(fname, 0)] = {n: n for n in orig_names}

        # Build cloned site remapping for cs > 0 (must happen before _ta_site_map
        # so cloned names are in _func_ta_members and get filtered out of the map)
        #
        # Default to the ``{orig}_cs{cs_idx}`` formula (matches the analyzer's clone
        # naming), but defer to the analyzer's authoritative clone-name map for any
        # site it had to disambiguate (a TA site reached through multiple enclosing
        # functions would otherwise collide on the formula). Keeping the formula as
        # the default leaves all non-colliding output byte-identical.
        clone_names = getattr(ctx, "func_cs_ta_clone_names", {})
        for fname, orig_names in func_ta_originals.items():
            total_cs = ctx.func_call_site_counts.get(fname, 1)
            for cs_idx in range(1, total_cs):
                overrides = clone_names.get((fname, cs_idx), {})
                remap = {}
                for orig_name in orig_names:
                    remap[orig_name] = overrides.get(
                        orig_name, f"{orig_name}_cs{cs_idx}")
                self._func_cs_ta_remap[(fname, cs_idx)] = remap
                self._func_ta_members.update(remap.values())

        for site in ctx.ta_call_sites:
            if site.node is not None:
                if site.member_name not in self._func_ta_members:
                    # Top-level (non-function) site: maps to itself.
                    self._ta_site_map[id(site.node)] = site
                elif id(site.node) not in self._ta_site_map:
                    # Function-local site. Multiple clones share the SAME AST
                    # node (clones copy ``node=orig.node``); the FIRST one in
                    # ``ta_call_sites`` order is the canonical original (cs0)
                    # whose ``member_name`` the per-call-site remap is keyed on.
                    # Later clones (``_cs{i}``, ``_cs{i}_cs{j}``, ``_u{n}`` …)
                    # must NOT overwrite it: doing so poisons the base name so
                    # the active-remap lookup misses and every clone collapses
                    # onto one member. Keep the original; the variant member is
                    # resolved via ``_active_ta_remap`` at emit time.
                    self._ta_site_map[id(site.node)] = site
        self._ta_index_by_site_id: dict[int, int] = {
            id(site): i for i, site in enumerate(ctx.ta_call_sites)
        }
        # Context-sensitive (call-path) instance machinery for nested stateful
        # helpers. Built by ``_build_func_instances`` below. ``_current_instance_name``
        # names the function clone whose body is currently being emitted (None at
        # top level / non-variant bodies). ``_instance_dispatch`` maps
        # ``(enclosing_instance_name, call_node_id) -> callee emit-name`` and is the
        # authority for nested stateful-helper dispatch (see visit_call).
        self._current_instance_name: str | None = None
        # What each place of timeframe.change has seen: (function copy or
        # request, calls that lead there) -> (member, call).
        self._period_members: dict[tuple, tuple[str, FuncCall]] = {}
        self._instance_dispatch: dict[tuple[str | None, int], str] = {}
        # Every copy of a function by its emitted name. ``reached_by`` in it
        # holds the calls that run it, each with the copy that the call stands in.
        self._func_instances: dict[str, dict] = {}
        self._live_func_instances: set[str] | None = None
        self._fresh_instances: list[dict] = []
        self._fresh_var_members: list[tuple[str, str, str]] = []
        # Fresh fixnan members for context-sensitive helper instances (nested
        # helpers reached through >1 distinct call path). Each fresh instance
        # gets its OWN previous-value member so two paths never share fixnan
        # state. Populated by ``_build_func_instances``; declared in step 7.
        self._fresh_fixnan_members: list[tuple[Any, str]] = []
        # NOTE: _build_func_instances() runs at the top of generate() (it needs
        # _all_member_names / _func_safe_name, which are populated later in __init__).
        # Build lookup: node id -> FixnanCallSite (counter-based)
        self._fixnan_counter = 0
        # Per-call-site fixnan member remap for user functions (mirrors the TA
        # remap): (func_name, cs_idx) -> {orig_member: cloned_member}.
        self._func_cs_fixnan_remap: dict[tuple[str, int], dict[str, str]] = {}
        # Active fixnan remap (set during per-call-site function emission).
        self._active_fixnan_remap: dict[str, str] = {}
        # node id -> original FixnanCallSite (the cs0 / source-level site).
        self._fixnan_site_map: dict[int, Any] = {}
        # Set of fixnan member names that belong to user functions (excluded
        # from the site map so the active remap can dispatch per variant).
        self._func_fixnan_members: set[str] = set()
        # Dead fixnan site indices (owner is a dead user function). Skipped
        # at declaration time so dead functions' fixnan state is not emitted.
        self._dead_fixnan_indices: set[int] = set()
        self._switch_counter = 0
        self._security_inline_counter = 0
        # Declaration identities are membership keys, never emission order.
        self._security_series_tf_local_decls: set[int] = set()
        self._security_series_tf_emitted_state: set[tuple[int, int]] = set()
        # Codegen-only requested argument-history plans. Inner values are
        # frozen records, so speculative evaluator restore is two levels deep.
        self._security_arg_inventory: dict[int, dict] = {}
        self._security_arg_histories: dict[int, dict] = {}
        self._security_sparse_arg_histories: dict[int, dict] = {}
        # Written call path -> ordinal of that call's own clock members.
        self._security_sparse_call_paths: dict[int, dict] = {}
        # What the loops of requested helpers step on every pass: per request,
        # the C++ of the state -> (evaluator-local flag, member with a copy).
        self._security_loop_states: dict[int, dict[str, tuple[str, str]]] = {}
        # Per request, the members that say whether an indicator worked out
        # where it stands has a sample to replace (in the order of the text).
        self._security_open_samples: dict[int, dict[str, None]] = {}
        # That request's entry while the body of such a loop is written.
        self._security_loop: dict[str, tuple[str, str]] | None = None
        self._security_loop_keeps_state = False
        # The history prepass is reading the body of a helper's loop.
        self._security_reads_loop = False
        self._security_lazy_call_ids: set[int] = set()
        # The sparse call whose body is being lowered, and the call clocks
        # the evaluator being emitted has read.
        self._security_call_clock: dict | None = None
        self._security_call_clocks: dict | None = None
        # Evaluator-local tables: TA variants computed inside a sparse call,
        # and persistent helper cells keyed by written call and declaration.
        self._security_call_ta: dict | None = None
        self._security_call_series: dict | None = None
        self._security_arg_history_sec: int | None = None
        self._security_arg_history_discovering = False
        self._security_arg_call_values: dict[tuple, str] = {}
        self._security_arg_globals: dict[str, Any] = {}
        self._security_arg_global_values: dict[str, str] = {}
        # The places that draw, of the chart (None) and of each request: how a
        # written call is reached -> (index of its stream, number of the place,
        # whether its number is held, the call). See ``_random_draw``.
        self._random_streams: dict[int | None, dict[tuple, tuple]] = {}
        self._for_counter = 0
        self._uses_tv_float_step_end = False
        self._map_key_cpp_name: str | None = None
        self._map_object_values: set[str] = set()
        # Request timeframe expressions can be rendered and cached in __init__,
        # before _generate_cpp runs: these flags are initialized only here.
        self._uses_enum_string_lookup = False
        self._uses_tv_string_units = False
        self._joins_texts = False
        self._may_split_utf16 = any(
            isinstance(node, FuncCall)
            and isinstance(node.callee, MemberAccess)
            and node.callee.member in {"substring", "split", "match"}
            and isinstance(node.callee.object, Identifier)
            and node.callee.object.name == "str"
            and not ValueBindings.has_value_binding(node.callee.object)
            for root in (ctx.ast, *(pragma.expr_node for pragma in ctx.pf_trace_pragmas or ()))
            for node, _depth in iter_ast_nodes(root)
        )
        self._uses_tv_string_trim = False
        self._uses_case_mapping = False
        self._timeframe_from_seconds_name: str | None = None
        self._timeframe_seconds_name: str | None = None
        self._period_text_name: str | None = None
        self._date_text_name: str | None = None
        self._tuple_assign_counter = 0
        # Synthetic history buffers used by inline call-history and by scalar
        # expressions passed to UDF series parameters.  They are pre-registered
        # at generate() time so declarations precede method emission, then
        # addressed by (source node, emitted UDF variant).  Each record is a
        # real class-member Series and therefore joins _PFScriptState through
        # the declaration-derived checkpoint inventory.
        self._inline_history_members: list[dict] = []
        self._inline_history_member_by_key: dict[tuple, str] = {}
        # While the outermost loop of a body is being emitted: the series
        # written inside it (member -> the local flag that says the bar's
        # slot is open). None outside any loop (emit_top._emit_history_series_write).
        self._loop_history_flags: dict[str, str] | None = None
        self._loop_history_flag_count = 0
        # The members of the ``varip`` variables whose past is read. Nothing
        # takes them back when a bar is calculated again, so ``_varip_bar``
        # tells whether their slot of this bar is open.
        self._varip_histories: set[str] = set()
        # request.security/request.security_lower_tf inline their Pine helper
        # expressions on the requested clock instead of calling the ordinary
        # emitted UDF methods.  The chart-clocked plain-UDF history factor must
        # therefore exclude those source nodes and any emitted helper context
        # reached only through them.
        self._requested_context_inline_node_ids: set[int] = set()
        self._requested_context_only_inline_contexts: set[
            tuple[str, str | None]
        ] = set()
        # Unique lambda-local names used when an array lowering references its
        # receiver more than once.  The binding keeps temporary-producing or
        # side-effectful receivers single-evaluation (see TypeInferer).
        self._array_receiver_counter = 0
        # UDT / enum (needed before _collect_known_vars for input.enum)
        self._udt_defs: dict[str, list] = {}
        self._udt_names_by_cpp_type: dict[str, str] = {}
        self._enum_defs: dict[str, list[str]] = {}
        for stmt in ctx.ast.body:
            if isinstance(stmt, TypeDecl):
                self._udt_defs[stmt.name] = stmt.fields
                self._udt_names_by_cpp_type[self._udt_handle_cpp_type(stmt.name)] = stmt.name
            if isinstance(stmt, EnumDecl):
                self._enum_defs[stmt.name] = stmt.members
        self._enum_member_strings: dict[str, list[str]] = getattr(
            ctx, "enum_member_strings", None
        ) or {}
        # The indicators a loop steps, as far as the script's own lines show
        # them. What is written out below, such as a request's timeframe, asks
        # before ``_build_func_instances`` has followed the script's functions.
        self._loop_ta_members = self._ta_loop_members()
        # Contextual var name for input title fallback (set during _visit_var_decl)
        self._current_input_var_name: str | None = None
        self._init_scalar_reads()
        # An unwritten persistent integer literal can size a TA constructor
        # if the declaration has no history storage.
        # Keep this separate from ``_known_vars`` so ordinary identifier use
        # still reads the persistent member and only TA buffer sizing changes.
        self._stable_var_ctor_literals: dict[str, _StableVarCtorLiteral] = {}
        # ``_var_names`` (var/varip persistent-state members) is needed by the
        # stability classifier during _collect_known_vars, so pre-seed it from
        # the analyzer's var_members before that pass runs; the canonical
        # assignment below preserves the existing initialization order.
        self._var_names: set[str] = set()
        for _vn, _, _ in ctx.var_members:
            self._var_names.add(_vn)
        ordinary_global_member_names = self._ordinary_global_binding_names
        for _vlist in ctx.func_var_members.values():
            self._var_names.update(
                _n
                for _n, _, _ in _vlist
                if _n not in ordinary_global_member_names
            )
        self._collect_known_vars()
        # Track var names
        self._var_names = set()
        for name, _, _ in ctx.var_members:
            self._var_names.add(name)
        # Preserve the established raw lexical allow-list even when the class
        # member itself is owner-qualified. Declaration-site remapping resolves
        # legal reads/writes to exact storage; this union also prevents the
        # legacy non-var-Series loop from emitting a second raw class member.
        # A real ordinary global with that spelling is deliberately excluded:
        # it owns separate class state and must still be emitted.
        for _vlist in ctx.func_var_members.values():
            self._var_names.update(
                _n
                for _n, _, _ in _vlist
                if _n not in ordinary_global_member_names
            )
        # Generated names must avoid bindings in every block and callable.
        # This inventory says nothing about visibility at a particular read.
        self._all_bound_names: set[str] = self._collect_binding_names(ctx.ast.body)
        # Build set of user-defined function names and lookup map
        self._func_names: set[str] = set()
        self._func_info_map: dict[str, FuncInfo] = {}
        for fi in ctx.func_infos:
            self._func_names.add(fi.name)
            self._func_info_map[fi.name] = fi
        # Dead-code user functions: those that contain TA call sites but are
        # never called anywhere in the script (no call site registered them,
        # so func_call_site_counts reports 0). Their OWN TA ctor args still
        # carry bare parameter names (e.g. ``dirmov_short(len) => ta.rma(ta.tr, len)``)
        # that can never be resolved to a concrete length, and since the
        # function never runs its TA buffers would be dead weight anyway.
        # Track the dead TA site indices and dead function names so emission
        # can skip both — the ctor guard no longer hard-fails on the bare
        # param and no dangling member/function body is emitted. A function
        # with zero call sites but NO TA state is NOT dead-by-this-rule (it
        # may still be emitted; harmless if truly unreferenced).
        #
        # IMPORTANT: dead-ness of a TA site is decided by the site's
        # ``owner_func`` (set by the analyzer), NOT by which function's
        # ``func_ta_ranges`` slice the site happens to fall in. A function's
        # slice can include clones of ANOTHER (live) function's sites that
        # were minted while visiting THIS function's body (a nested call to
        # a live callee registers the callee's cs{N} clones in the caller's
        # TA-range slice). Keying dead-ness off the slice would drop those
        # borrowed clones' declarations, leaving the owning callee's emitted
        # clone body referencing undeclared members: for example
        # ``_ta_change_*_cs1`` / ``_ta_rma_*_cs1``, minted inside the body of
        # a dead ``adx_short`` but owned by a live ``dirmov``.
        self._dead_func_names: set[str] = set()
        self._dead_ta_indices: set[int] = set()
        for _fn in (ctx.func_ta_ranges or {}):
            if (ctx.func_call_site_counts or {}).get(_fn, 0) > 0:
                continue
            # Only treat plain user functions (not UDT methods) as skippable
            # dead code; methods are dispatched through the UDT and their
            # call-site tracking is handled separately.
            fi = self._func_info_map.get(_fn)
            if fi is not None and getattr(fi, "is_udt_method", False):
                continue
            self._dead_func_names.add(_fn)
        # Mark TA sites dead ONLY when their owner is a dead function. A
        # site with ``owner_func=None`` (top-level) or whose owner is a
        # live function survives -- even if it sits inside a dead
        # function's TA-range slice (it's a borrowed clone).
        for _i, _site in enumerate(ctx.ta_call_sites):
            _owner = getattr(_site, "owner_func", None)
            if _owner is not None and _owner in self._dead_func_names:
                self._dead_ta_indices.add(_i)
        # Build per-call-site fixnan remap + site map (mirrors TA remap above).
        # Dead fixnan sites (owner is a dead function) are skipped at decl time.
        clone_fn_names = getattr(ctx, "func_cs_fixnan_clone_names", {})
        for _i, _fsite in enumerate(ctx.fixnan_sites):
            _fowner = getattr(_fsite, "owner_func", None)
            if _fowner is not None and _fowner in self._dead_func_names:
                self._dead_fixnan_indices.add(_i)
        # cs0 fixnan remap is identity (originals). Build originals per func.
        func_fixnan_originals: dict[str, list[str]] = {}
        for _fname, _idxs in (ctx.func_fixnan_indices or {}).items():
            origs = [ctx.fixnan_sites[i].member_name for i in _idxs
                     if i not in self._dead_fixnan_indices]
            if origs:
                func_fixnan_originals[_fname] = origs
                self._func_cs_fixnan_remap[(_fname, 0)] = {m: m for m in origs}
                self._func_fixnan_members.update(origs)
        # cs > 0 remap uses the ``{orig}_cs{cs_idx}`` formula (or the
        # analyzer's disambiguated name from func_cs_fixnan_clone_names).
        for _fname, _origs in func_fixnan_originals.items():
            _total_cs = ctx.func_call_site_counts.get(_fname, 1)
            for _cs_idx in range(1, _total_cs):
                _overrides = clone_fn_names.get((_fname, _cs_idx), {})
                _remap = {}
                for _orig in _origs:
                    _remap[_orig] = _overrides.get(_orig, f"{_orig}_cs{_cs_idx}")
                self._func_cs_fixnan_remap[(_fname, _cs_idx)] = _remap
                self._func_fixnan_members.update(_remap.values())
        # Site map: node id -> original site (cs0). Skip dead sites and
        # function-local originals (the active remap dispatches variants).
        for _i, _fsite in enumerate(ctx.fixnan_sites):
            if _i in self._dead_fixnan_indices:
                continue
            if _fsite.node is None:
                continue
            if _fsite.member_name not in self._func_fixnan_members:
                self._fixnan_site_map[id(_fsite.node)] = _fsite
            elif id(_fsite.node) not in self._fixnan_site_map:
                self._fixnan_site_map[id(_fsite.node)] = _fsite
        # Strategy series names and the scalar reads that supply their samples.
        self._strategy_series_vars: dict[str, MemberAccess] = {}
        # The built-in variables with a dot (``session.ismarket``, ``ta.tr``)
        # read at an offset at the top level, and the read that gives each
        # one's per-bar Series its values: _prescan_session_history.
        self._chart_histories: dict[str, MemberAccess] = {}
        self._session_call_flags: dict[str, set[str]] = {}
        self._session_call_owner: dict[int, str] = {}
        self._session_history_member_names: dict[str, str] = {}
        # The names a rendered read may not take (the script's own first: a
        # request.security timeframe renders here, before the prescans), and
        # each read refused where it renders: its stand-in name, then the
        # read (kept alive, so its id stays its own), where to report it, why,
        # and the uncloned function it asks to clone, if any; raised or asked
        # only if the C++ emits the stand-in (_settle_session_reads).
        self._session_names_used: set[str] = set(self._safe_name_occupied)
        self._refused_session_read_names: dict[tuple[int, str], str] = {}
        self._refused_session_reads: dict[
            str, tuple[ASTNode, ASTNode, str, str | None]] = {}
        # The uncloned functions whose reads the emitted C++ holds: another
        # analysis clones them (pineforge_codegen._generate).
        self.session_functions_needing_clones: frozenset[str] = frozenset()
        # The top-level block declarations whose type the member of their name
        # cannot hold (``block_locals``): transpile() names each apart and
        # runs again.
        self.block_locals_needing_names: frozenset = frozenset()
        # Track global-scope non-var declarations (emitted as class members)
        self._global_member_vars: set[str] = set()
        for name, _ in ctx.global_var_decls:
            self._global_member_vars.add(name)
        self._global_mutable_infos: dict[str, object] = getattr(ctx, "global_mutable_infos", {}) or {}
        self._udt_var_types: dict[str, str] = getattr(ctx, "udt_var_types", {}) or {}
        self._global_collection_types: dict[str, TypeSpec] = dict(
            getattr(ctx, "collection_types", {}) or {}
        )
        self._collection_types: dict[str, TypeSpec] = dict(
            self._global_collection_types
        )
        self._func_collection_types: dict[str, dict[str, TypeSpec]] = {
            name: dict(specs)
            for name, specs in (
                getattr(ctx, "func_collection_types", {}) or {}
            ).items()
        }
        self._block_collection_types: dict[int, dict[str, TypeSpec | None]] = {
            owner_id: dict(specs)
            for owner_id, specs in (
                getattr(ctx, "block_collection_types", {}) or {}
            ).items()
        }
        self._block_collection_owners: dict[int, str] = dict(
            getattr(ctx, "block_collection_owners", {}) or {}
        )
        self._callable_collection_bindings: dict[int, TypeSpec | None] = dict(
            getattr(ctx, "callable_collection_bindings", {}) or {}
        )
        self._callable_collection_binding_owners: dict[int, str] = dict(
            getattr(ctx, "callable_collection_binding_owners", {}) or {}
        )
        self._register_chart_local_histories()
        # id(block_node) -> {raw_var_name: unique_member} for block-scoped var
        # name collisions (see Analyzer._visit_VarDecl). Activated into
        # ``_active_var_remap`` while emitting the owning block's statements.
        self._block_var_renames: dict[int, dict[str, str]] = getattr(ctx, "block_var_renames", {}) or {}
        self._udt_field_type_specs: dict[str, dict[str, TypeSpec]] = dict(
            getattr(ctx, "udt_field_type_specs", None) or {}
        )
        # Constructors, reads and writes must agree on which table fields
        # have a slot. Keep them wherever the script observes table identities.
        self._udt_omitted_fields: dict[str, set[str]] = {}
        for type_name, fields in self._udt_defs.items():
            table_fields = [field.name for field in fields if field.type_name == "table"]
            if table_fields and self._observed_table_types is not None:
                self._udt_field_type_specs[type_name] = {
                    **self._udt_field_type_specs.get(type_name, {}),
                    **dict.fromkeys(table_fields, TypeSpec.udt("table")),
                }
                table_fields = []
            self._udt_omitted_fields[type_name] = set(table_fields)
        self._udt_param_udt: dict[str, str] = {}
        self._security_calls: list[dict] = [self._normalize_security_call(item) for item in ctx.security_calls]
        # Index the written requests before adding their alternate candle
        # and timeframe streams. Only the primary request owns the payload.
        self._security_by_payload: dict[int, dict] = {}
        for item in self._security_calls:
            payload = item["expr_node"]
            if payload is None or id(payload) in self._security_by_payload:
                raise CodegenInvariantError(payload)
            self._security_by_payload[id(payload)] = item
        # Whether ``ticker.heikinashi`` gives a text of its own: every reader
        # of an id takes the symbol out of it (``codegen/heikinashi.py``).
        self._marks_candles = builds_heikinashi_id(self.ctx.ast)
        self._ticker_id_calls = (HEIKINASHI_TICKER_ID_CALLS if self._marks_candles
                                 else TICKER_ID_CALLS)
        # Current function parameter types (set during _emit_func_def)
        self._current_func_param_types: dict[str, str] = {}
        # The emitted C++ type of each tuple-destructuring binding, so a field
        # read can recognise a chart.point binding whose TypeSpec is a
        # deliberate tombstone.
        self._tuple_binding_cpp_types_by_name: dict[str, str] = {}
        # The declared type of each part a request's tuple hands over, by
        # request and position.
        self._request_part_cpp_types: dict[tuple[int, int], str] = {}
        # What the functions reached by one question about a call's tuple gave.
        self._called_tuple_answers: dict[tuple, list[str]] | None = None
        self._current_func_param_specs: dict[str, "TypeSpec"] = {}
        # The function whose parameters these are.
        self._param_specs_owner: str | None = None
        # Copy-on-write lexical collection inventory for the function/method
        # currently being emitted.  Activated by _emit_func_def and restored
        # together with the legacy raw-name registries at function exit.
        self._current_func_collection_specs: dict[str, "TypeSpec"] = {}
        # Direct callable-body declarations that shadow a top-level collection.
        # Nested declarations are activated only by their block COW overlay.
        self._current_func_collection_shadows: set[str] = set()
        # The locals that stand for the script's variables where a risk rule's
        # argument is worked out before the bar (emit_top.py).
        self._pending_decl_outer_alias: dict[str, str] = {}
        # Current function params that are series (const Series<double>&)
        self._current_func_series_params: set[str] = set()
        # Element types parallel to ``_current_func_series_params``.  Keeping
        # these separate from the full C++ reference spelling lets expression
        # inference see ``src`` as its Pine scalar family inside the body.
        self._current_func_series_param_types: dict[str, str] = {}
        # Locals declared in the function currently being emitted (symbol table loses them after analysis)
        self._current_func_locals: set[str] = set()
        self._current_func_local_types: dict[str, str] = {}
        # Source-ordered drawing-handle bindings in the currently emitted
        # lexical block. Values are exact C++ handle types; ``None`` is a
        # scalar/non-drawing tombstone that prevents an outer same-named handle
        # from leaking inward. Block push/pop provides sibling isolation.
        self._lexical_drawing_types: dict[str, str | None] = {}
        # Source-ordered arbitrary UDT bindings.  Drawing handles have their
        # specialized registry above, while this parallel map preserves the
        # exact authored UDT name needed to target-type a later bare ``na``
        # reassignment.  ``None`` is an ordinary scalar/collection tombstone;
        # block push/pop keeps sibling declarations independent.
        self._lexical_udt_types: dict[str, str | None] = {}
        # Source-ordered lexical Series status.  A False tombstone prevents a
        # scalar local from inheriting a same-spelled global entry from the
        # legacy raw-name ``ctx.series_vars`` union.
        self._lexical_series_bindings: dict[str, bool] = {}
        # for-in loop iterator names (must resolve member access, not enum fallback)
        self._current_loop_vars: set[str] = set()
        self._current_loop_var_specs: dict[str, "TypeSpec"] = {}
        # The counted loops' binders among them (``for (int i = ...)``).
        self._current_counted_loop_vars: set[str] = set()
        # The position binders of ``for [index, value] in <array>`` among them:
        # an array position is a present int (never an element or a map key).
        self._current_loop_index_vars: set[str] = set()
        # Track array variables for codegen
        self._array_vars: set[str] = set()
        # Track map variables for codegen
        self._map_vars: set[str] = set()
        # Track matrix variables for codegen (name -> TypeSpec)
        self._matrix_specs: dict[str, "TypeSpec"] = {}
        for _name, _spec in self._collection_types.items():
            if _spec.kind == "array":
                self._array_vars.add(_name)
            elif _spec.kind == "map":
                self._map_vars.add(_name)
            elif _spec.kind == "udt" and _spec.name:
                self._udt_var_types.setdefault(_name, _spec.name)
        # Build the authored/analyzer data-member inventory for callable name
        # collisions. It precedes the security metadata below: a timeframe
        # computed by a user function (``tf = tfFromLabel(choice)``) renders
        # that call through ``_func_safe_name`` at registration time.
        self._all_member_names: set[str] = set()
        for name in ctx.series_vars:
            self._all_member_names.add(self._safe_name(name))
        for name, _, _ in ctx.var_members:
            self._all_member_names.add(self._safe_name(name))
        for name, _ptype in ctx.global_var_decls:
            self._all_member_names.add(self._safe_name(name))
        # Freeze natural callable identities before security rendering and
        # later support allocators. Calls and declarations must use this same
        # allocation even when an authored member is spelled like a clone.
        for fi in ctx.func_infos:
            self._func_cpp_base_name(fi.name)
            for cs_idx in range(ctx.func_call_site_counts.get(fi.name, 0)):
                self._func_variant_name(fi.name, cs_idx)
        # Collect request.security metadata per call
        self._security_eval_info: list[dict] = []
        # A foreign feed installs its own SymInfo while its payload runs.
        # Keep the chart ID at setup for any code that can run in that scope.
        self._chart_tickerid_member = None
        if any(site.get("foreign") and not site.get("dead") for site in self._security_calls) and any(
            isinstance(node, MemberAccess) and node.member == "main_tickerid"
            and ValueBindings.namespace_name(node.object) == "syminfo"
            for node, _ in iter_ast_nodes(ctx.ast)
        ):
            self._chart_tickerid_member = self._generated_helper_name(
                ("syminfo", "main_tickerid"), "_pf_chart_tickerid")
        self._security_ta_variant_names: dict[tuple[int, int, tuple], str] = {}
        self._security_ta_literals: dict[tuple[int, int, tuple], dict[int, str]] = {}
        self._requested_ctor_reads: dict[int, str] = {}
        # The arguments of a requested copy made of a name that a line below
        # writes again, where the evaluator keeps no value of that name from
        # the request's line: each slot with the read.
        self._security_later_lengths: dict[tuple[int, int, tuple], dict[int, Identifier]] = {}
        # Reassigned globals a timeframe reads (``_security_tf_replay_prologue``).
        self._security_tf_mutable_reads: set[str] = set()
        # Where the script writes an argument that the run does not act on.
        self._security_unused_arguments: set[tuple] = set()
        # Where a request reads a variable of its function on the chart's bar.
        self._security_chart_locals: set[tuple] = set()
        # Payloads reached on every run (``_every_run_makes_request``).
        self._security_every_run: set[int] | None = None
        # Those of them a script function reads, from its members.
        self._security_tf_function_members: set[str] = set()
        self._expand_security_series_timeframes()
        if self._security_calls and (ctx.func_series_vars or ctx.func_var_members or any(
                site.owner_func for site in ctx.ta_call_sites)):
            self._security_lazy_call_ids = self._security_conditional_calls()
        for item in self._security_calls:
            sec_id = item["sec_id"]
            tf_node = item["tf_node"]
            gaps_node = item.get("gaps_node")
            lookahead_node = item.get("lookahead_node")
            ta_range = item.get("ta_range")

            self._security_tf_request = item
            if item.get("runtime_context"):
                tf_str, tf_expr = None, "_pf_state.cursor.timeframe"
            elif item.get("series_tf_invalid") is not None:
                # A closed computed arm may be invalid. It has a typed result
                # slot for emission, but no registration; selecting it stops
                # the run at the authored request.
                tf_str, tf_expr = tf_node.value, None
            elif item.get("dead"):
                # A helper no top-level statement reaches: its evaluator is
                # never read, registered on the chart timeframe.
                tf_str, tf_expr = None, "input_tf_"
            else:
                tf_str, tf_expr = self._resolve_security_tf(tf_node)

            if item.get("dead"):
                lookahead_node = gaps_node = None
            lookahead_value = self._security_merge_value(lookahead_node, "lookahead", "PF-E1085")
            gaps_value = self._security_merge_value(gaps_node, "gaps", "PF-E1084")
            # An omitted flag is off. One supplied only at the call has no
            # registration value for discovery or the capability receipt.
            is_lookahead_on = (None if lookahead_node is not None and lookahead_value is None
                               else getattr(lookahead_value, "member", None) == "lookahead_on")
            is_gaps_on = (None if gaps_node is not None and gaps_value is None
                          else getattr(gaps_value, "member", None) == "gaps_on")

            # A request in an unreachable helper has no payload arguments to
            # bind and needs no requested-context TA buffers or constructors.
            # Nor has one whose value lines of the script work out.
            expr_node = (None if item.get("dead") or item.get("own_lines") is not None
                         else item["expr_node"])
            self._security_arg_history_sec = sec_id
            self._security_refused_calls = self._security_refused_methods.setdefault(sec_id, {})
            self._active_security_lines_above = (
                {} if item.get("dead") else item.get("lines_above") or {})
            inline_helper_ta_indices: set[tuple] = set()
            ta_binding_stacks = self._collect_security_ta_binding_stacks(
                expr_node,
                inline_ta_indices=inline_helper_ta_indices,
            )
            ta_indices = self._collect_security_ta_indices(expr_node)
            ta_variants: dict[int, list[dict]] = {}
            for idx in sorted(ta_indices):
                site = self.ctx.ta_call_sites[idx]
                binding_map = ta_binding_stacks.get(idx) or {(): ()}
                signatures = sorted(
                    binding_map.keys(),
                    key=lambda sig: self._security_variant_order_key(sig, binding_map[sig]),
                )
                use_base_name = len(signatures) == 1
                variants: list[dict] = []
                for variant_idx, signature in enumerate(signatures):
                    member_name = (
                        f"_sec{sec_id}_{site.member_name}"
                        if use_base_name
                        else f"_sec{sec_id}_{site.member_name}_v{variant_idx}"
                    )
                    result_name = (
                        f"_secval_{idx}"
                        if use_base_name
                        else f"_secval_{idx}_v{variant_idx}"
                    )
                    binding_stack = binding_map[signature]
                    try:
                        literals = self._security_ta_ctor_literals(item, site, binding_stack)
                    except CompileError as error:
                        # A method that asks for this length stays on the chart.
                        if (getattr(error, "limit", False)
                                or not self._security_refuse_method(sec_id, binding_stack, error)):
                            raise
                        literals = {}
                    if literals:
                        self._security_ta_literals[sec_id, id(site), signature] = literals
                    variants.append(
                        {
                            "signature": signature,
                            "binding_stack": binding_stack,
                            "ctor_literals": literals,
                            "member_name": member_name,
                            "result_name": result_name,
                        }
                    )
                    self._security_ta_variant_names[(sec_id, idx, signature)] = member_name
                ta_variants[idx] = variants
            self._security_eval_info.append({
                "sec_id": sec_id,
                "tf": tf_str,
                "tf_expr": tf_expr,
                "tf_node": tf_node,
                "gaps_on": is_gaps_on,
                "gaps_expr": self._security_barmerge_expr(gaps_value, gaps_node, "gaps"),
                "gaps_value": gaps_value or gaps_node,
                "lookahead_on": is_lookahead_on,
                "lookahead_expr": self._security_barmerge_expr(
                    lookahead_value, lookahead_node, "lookahead"),
                "lookahead_value": lookahead_value or lookahead_node,
                "heikinashi": bool(item.get("heikinashi", False)),
                "candles_chosen": item.get("candles_chosen", False),
                "beside_plain": item.get("beside_plain"),
                "ta_range": ta_range,
                "ta_indices": sorted(ta_indices),
                "ta_binding_stacks": ta_binding_stacks,
                "ta_variants": ta_variants,
                # (index, signature) of each TA variant computed inline, and
                # (index, _SECURITY_THROUGH_GLOBAL) of a global's site a
                # multi-statement helper reads, which the prologue computes.
                "inline_helper_ta_indices": inline_helper_ta_indices,
                "depends_on_mutable_globals": (
                    not item.get("dead") and item.get("depends_on_mutable_globals", False)),
                "mutable_globals": (
                    [] if item.get("dead") else list(item.get("mutable_globals", []))),
                "lines_above": {} if item.get("dead") else dict(item.get("lines_above") or {}),
                "is_lower_tf_array": bool(item.get("is_lower_tf_array", False)),
                # A symbol that need not be the chart's
                # (``_emit_foreign_security_registration``), and one that reads
                # nothing where it is not (``chart_only``); a helper nothing
                # reaches keeps the chart registration.
                "foreign": bool(item.get("foreign")) and not item.get("dead"),
                "chart_only": bool(item.get("chart_only")),
                "symbol_node": item.get("symbol_node"),
                "currency_node": None if item.get("dead") else item.get("currency_node"),
                "ignore_invalid_node": item.get("ignore_invalid_node"),
                "count_expr": self._security_count_expr(item),
                "ignore_timeframe_expr": self._security_ignore_timeframe_expr(item),
                "series_tf_invalid": item.get("series_tf_invalid"),
                "runtime_context": bool(item.get("runtime_context")),
                "series_selected_timeframe": item.get("series_selected_timeframe", False),
            })
        self._security_arg_history_sec = None
        self._security_refused_calls = {}
        self._active_security_lines_above = {}
        self._security_selection_local_members = self._security_selection_local_member_names()
        self._global_member_vars.difference_update(self._security_selection_local_members)
        from .array_field_width import prepare_array_widths
        prepare_array_widths(self)
        self._register_global_aggregate_member_types()
        self._uses_map = self._detect_map_usage()
        self._uses_matrix = self._detect_matrix_usage()
        self._uses_pine_time = self._detect_pine_time_usage()
        self._uses_vwap_anchor = self._detect_vwap_usage()
        # Drawing-objects-as-data: gate all new emission (drawing.hpp include +
        # the per-type arenas) on this flag so non-drawing strategies stay
        # byte-identical. Caps come from the strategy() header max_*_count.
        self._uses_polyline = self._detect_drawing_usage({"polyline"})
        self._uses_drawing = self._uses_polyline or self._detect_drawing_usage()
        # Only such a script counts its linefills and asks for them when it
        # deletes a line.
        self._makes_linefills = any(
            isinstance(node, FuncCall) and self._resolve_callee(node.callee) == ("new", "linefill")
            for node in self._drawing_nodes())
        self._drawing_caps = self._compute_drawing_caps() if self._uses_drawing else {}

        # Pine history directives retain their existing global-maximum rule.
        # CapacityPolicy combines that depth with the operator's option, or with
        # what the script asks of each series. A series of a requested helper
        # lives in a map and is built there at its first use.
        self._max_bars_back_cap: int | None = self._compute_max_bars_back_cap()

        # Declaration-site ``var`` metadata is prepared in ``generate()``
        # after context-sensitive function instances have been built.  Once
        # flags share the class-member namespace with those fresh members, so
        # allocating the flags here would not yet have the complete collision
        # inventory.

    def _scalar_var_init_depends_on_runtime_input(self, init_ast) -> bool:
        """Whether a nominally constant initializer depends on input state.

        ``_resolve_known`` intentionally folds input defaults for constructor
        sizing and other compile-time decisions.  A Pine ``var`` initializer,
        however, must observe any host override installed before the first
        bar.  Treat direct input aliases and arithmetic aliases derived from
        them as declaration-time expressions even when their default happens
        to fold to a C++ literal.
        """
        if init_ast is None:
            return False
        for node in self._walk_ast(init_ast):
            if isinstance(node, FuncCall) and self._is_input_call(node):
                return True
            if isinstance(node, Identifier):
                binding = ValueBindings.declaration_of(node)
                if (binding is not None and binding[0] in self._direct_program_var_decl_nodes
                        and (binding[1] in self._input_backed_vars
                             or binding[1] in self._derived_input_expr)):
                    return True
        return False

    def _series_var_init_keeps_preamble(self, init_str: str, init_ast, destination,
                                        top_level: bool = True) -> bool:
        """Whether a history-read ``var``'s first value can be pushed in the
        first-bar preamble, ahead of the script body: a top-level declaration
        of a constant, a string literal, ``na`` or a bar field (the bar is in
        place by then). Any other initializer reads what the body computes
        before the declaration on the first bar -- a global (``b = close *
        2``), a UDT field (``direction.neutral``), a call, an input's
        override -- which the preamble read before it was assigned, or
        spelled as raw Pine that did not compile
        (``signal.push(direction.neutral)``); and a declaration in a block
        initializes on the first bar that reaches it, which the preamble's
        bar 0 is not."""
        if not top_level:
            return False
        if init_ast is None:
            return True
        if self._scalar_var_init_depends_on_runtime_input(init_ast):
            return False
        if isinstance(init_ast, StringLiteral):
            return True
        if isinstance(init_ast, Identifier) and init_ast.name in BAR_FIELDS:
            return True
        return self._is_compile_time_value(self._resolve_known(init_str, destination))

    def _is_default_drawing_initializer(self, node) -> bool:
        """Whether a drawing RHS is the constant missing handle."""
        return (
            self._is_na_expr(node)
            or na_reference_cast_kind(node) is not None
        )

    @cached_property
    def _has_table_cast(self) -> bool:
        """A table cast can supply a temporary to a table parameter."""
        return any(na_reference_cast_kind(node) == "table"
                   for node, _ in iter_ast_nodes(self.ctx.ast))

    def _is_numeric_table(self, spec: TypeSpec) -> bool:
        """A table value travels by number, without an object handle."""
        return spec.name == "table" and (
            self._observed_table_types is not None or self._has_table_cast
        )

    @cached_property
    def _observed_table_types(self) -> WrittenTypes | None:
        """Include drawings in parameter defaults and trace expressions."""
        bindings = self.ctx.written_decl_bindings
        return observed_table_types(
            self.ctx.ast, self._drawing_nodes(), lambda read: bindings.get(id(read)))

    def _declares_inert_table(self, stmt: VarDecl) -> bool:
        """An unobserved table only needs code for effects on the
        right side. An ``if`` or a ``switch`` there is always written out."""
        if (self._observed_table_types is not None
                or isinstance(stmt.value, (IfStmt, SwitchStmt))):
            return False
        if stmt.type_hint:
            declares = compact_type(stmt.type_hint) == "table"
        else:
            declares = self._is_table_call(stmt.value) and stmt.value.callee.member == "new"
        return declares and (
            stmt.value is None
            or not self._expr_has_ordered_effect(stmt.value, tables=False))

    def _is_runtime_scalar_var_initializer(
            self, name: str, ptype, init_str: str, init_ast,
            drawing_cpp: str | None = None,
            is_series: bool = False,
            top_level: bool = True) -> bool:
        """Return True for a persistent primitive that must init in execution.

        Global Series and aggregate state keep their specialized preamble
        routes. Callable vars are selected separately by the exact-declaration
        rule below. This predicate identifies the remaining primitive global /
        on-bar-scope members that need declaration-site once guards.
        """
        if init_ast is None:
            return False
        if name in self._array_vars or name in self._map_vars \
                or name in self._matrix_specs:
            return False
        if drawing_cpp is not None:
            # A nontrivial drawing-handle initializer may depend on preceding
            # source-order state. Default construction already represents a
            # bare ``na`` or its drawing cast, so only real expressions need
            # a declaration-site once guard.
            return (
                is_series
                or not self._is_default_drawing_initializer(init_ast)
            )
        destination = self._persistent_scalar_cpp_type(name, ptype)
        if is_series and self._series_var_init_keeps_preamble(init_str, init_ast, destination, top_level):
            return False
        udt_type = self._member_udt_type(name)
        if udt_type in self._udt_defs:
            return False
        type_spec = self._collection_types.get(name)
        if type_spec is not None and type_spec.kind in {
            "array", "map", "matrix", "udt",
        }:
            return False

        # The constructor knows only script-level values. A block read
        # must wait for the declaration that supplies it.
        if not top_level and any(
            isinstance(read, Identifier)
            and (binding := ValueBindings.declaration_of(read)) is not None
            and binding[0] not in self._direct_program_var_decl_nodes
            for read in self._walk_ast(init_ast)
        ):
            return True
        ctor_val = self._resolve_known(init_str, destination)
        ctor_val = self._typed_na_init(ctor_val, name, ptype)
        return (
            not self._is_compile_time_value(ctor_val)
            or self._scalar_var_init_depends_on_runtime_input(init_ast)
            # A history-read var in a block (its member may be renamed,
            # ``k__blk1``): its history is na until the first bar that
            # reaches it (``_series_var_init_keeps_preamble``).
            or (is_series and not top_level)
        )

    def _prepare_runtime_scalar_var_initializers(self) -> None:
        """Index declaration-site scalar ``var`` initialization and flags.

        The analyzer supplies exact metadata for every VarDecl, including
        sibling-block disambiguation and callable ownership. Its insertion
        order follows source analysis and reaches declarations nested inside
        if/switch expressions, while the ownership bit excludes function and
        method bodies. This lets emission preserve ordinary dependency order
        and Pine's lazy first-entry semantics for conditional declarations.
        """
        self._runtime_scalar_var_init_by_node: dict[int, dict] = {}
        self._runtime_scalar_var_init_by_member: dict[str, dict] = {}
        self._runtime_scalar_var_init_members: set[str] = set()
        self._inert_table_series: set[str] = set()
        self._drawing_var_member_cpp_types: dict[str, str] = {}
        self._global_drawing_cpp_types: dict[str, str] = {}
        # Exact direct-program UDT identity, including ``None`` tombstones for
        # primitive globals.  The analyzer's legacy UDT registry is keyed only
        # by raw spelling and can be overwritten by an unrelated callable
        # local with the same name.
        self._global_udt_types: dict[str, str | None] = {}
        for stmt in self.ctx.ast.body:
            if not isinstance(stmt, VarDecl):
                continue
            spec = (
                self._type_spec_from_hint_name(stmt.type_hint)
                if stmt.type_hint
                else self._type_spec_from_expr(stmt.value)
            )
            self._global_udt_types[stmt.name] = (
                spec.name
                if spec is not None and spec.kind == "udt"
                else None
            )
        # Analyzer metadata preserves the collision-safe storage identity for
        # every persistent declaration, including chart-scope siblings that
        # are not direct Program children. Keep primitive tombstones too: the
        # raw-name UDT union must not swap ``state`` and ``state__blk1`` types.
        self._member_udt_types: dict[str, str | None] = {}
        metadata_by_node = getattr(
            self.ctx, "var_member_metadata_by_node", {}
        ) or {}
        type_specs_by_node = getattr(
            self.ctx, "var_member_type_specs_by_node", {}
        ) or {}
        for node_id, meta in metadata_by_node.items():
            stmt, member_name, _ptype, _init_str, _callable = meta
            spec = type_specs_by_node.get(node_id)
            if spec is None and isinstance(stmt, VarDecl):
                spec = (
                    self._type_spec_from_hint_name(stmt.type_hint)
                    if stmt.type_hint
                    else self._type_spec_from_expr(stmt.value)
                )
            self._member_udt_types[member_name] = (
                spec.name
                if spec is not None and spec.kind == "udt"
                and not self._is_numeric_table(spec)
                else None
            )
        with self._int_width_scan():
            self._array_ids = plan_array_ids(self)
        self._array_vars.update(self._array_ids.members)
        self._collection_types.update(self._array_ids.members)
        # Request discovery can have asked about writes before the array
        # declarations had types. Resolve them again with the completed plan.
        if self._array_ids:
            self._security_own_write_stmts.clear()
        self._runtime_var_init_flags: dict[tuple[int, str], str] = {}

        used_names = set(self._all_member_names)
        used_names.update(self._generated_class_names.values())
        # ``_all_member_names`` historically covers persistent ``var`` and
        # Series members only.  Plain global declarations are class members as
        # well, so include them before minting a generated flag; otherwise a
        # legal user binding such as ``_pf_var_init_seeded = 1`` can collide
        # with the flag for ``var seeded = low``.
        used_names.update(
            self._safe_name(name) for name, _ptype in self.ctx.global_var_decls
        )
        # Natural call-site clones and context-sensitive fresh instances are
        # emitted later, but they occupy the same C++ class-member namespace as
        # these flags. Reserve the complete callable-state inventory up front;
        # in particular, an authored local named ``_pf_var_init_state`` also
        # produces a legal ``_pf_var_init_state_cs1`` storage clone.
        for remap in self._func_cs_var_remap.values():
            used_names.update(remap.values())
        used_names.update(
            fresh_safe
            for _owner, _orig_safe, fresh_safe in self._fresh_var_members
        )
        used_names.update(
            remapped
            for remap in self._func_cs_fixnan_remap.values()
            for remapped in remap.values()
        )
        used_names.update(
            fresh_safe for _site, fresh_safe in self._fresh_fixnan_members
        )
        # Keep function naming stable across this late preparation pass.  A
        # flag must avoid an emitted base/clone/fresh method name rather than
        # making ``_func_safe_name`` change after the instance graph was built.
        for func_info in self.ctx.func_infos:
            emitted = self._func_cpp_base_name(func_info.name)
            used_names.add(emitted)
            for callsite in range(
                self.ctx.func_call_site_counts.get(func_info.name, 0)
            ):
                used_names.add(self._func_variant_name(func_info.name, callsite))
        used_names.update(inst["name"] for inst in self._fresh_instances)

        def allocate_flag(base: str) -> str:
            flag = base
            suffix = 2
            while flag in used_names:
                flag = f"{base}_{suffix}"
                suffix += 1
            used_names.add(flag)
            self._all_member_names.add(flag)
            return flag

        metadata_by_node = getattr(
            self.ctx, "var_member_metadata_by_node", {}
        ) or {}
        type_specs_by_node = getattr(
            self.ctx, "var_member_type_specs_by_node", {}
        ) or {}
        owners_by_node = getattr(
            self.ctx, "var_member_owners_by_node", {}
        ) or {}
        top_level_node_ids = {id(stmt) for stmt in self.ctx.ast.body}
        # These values are assigned by the statement walk, after the legacy
        # first-bar preamble. Constants are inlined at reads and plain inputs
        # already run before that preamble, so neither needs a new route.
        statement_values = {
            (id(decl), name)
            for name, (decl, _) in self._direct_program_tuple_bindings.items()
        }
        for decl, nested in block_declarations(self.ctx.ast.body):
            if decl.is_var or decl.is_varip:
                continue
            if (not nested and decl.name in self._known_vars
                    and decl.name not in self._input_backed_vars):
                continue
            if (not nested and isinstance(decl.value, FuncCall)
                    and self._is_input_call(decl.value)
                    and not self._is_source_input(decl.value)
                    # An input the script reassigns is read at its declaration:
                    # the preamble cannot build a ``var`` aggregate from it.
                    and decl.name not in self._global_mutable_infos):
                continue
            statement_values.add((id(decl), decl.name))

        # A preamble-initialized variable can also have been changed by an
        # earlier statement (a reassignment, field write or collection method).
        # Record traversal positions, not node ids, to distinguish preceding
        # writes from later ones without changing independent initializers.
        statement_positions = {}
        first_writes = {}
        for top in self.ctx.ast.body:
            if isinstance(top, (FuncDef, MethodDef, TypeDecl, EnumDecl)):
                continue
            if self._budget is not None:
                self._budget.check(top.loc, Phase.CODEGEN)
            for part in self._walk_ast(top):
                position = len(statement_positions)
                statement_positions[id(part)] = position
                target = None
                if isinstance(part, Assignment):
                    target = part.target
                elif (isinstance(part, FuncCall)
                        and isinstance(part.callee, MemberAccess)
                        and self._call_has_ordered_effect(part)):
                    target = part.callee.object
                    if (isinstance(target, Identifier)
                            and target.name in {"array", "map", "matrix"}):
                        target = part.args[0] if part.args else part.kwargs.get("id")
                while isinstance(target, (MemberAccess, Subscript)):
                    target = target.object
                if isinstance(target, Identifier):
                    binding = ValueBindings.write_declaration(target) or ValueBindings.declaration_of(target)
                    if binding is not None:
                        first_writes.setdefault(binding, position)

        preamble_links = {}

        # A method call names its member only: every method of that name can
        # be the one.
        methods_named: dict[str, list[str]] = {}
        for name, info in self._func_info_map.items():
            if info.is_udt_method:
                methods_named.setdefault(name.rpartition(".")[2], []).append(name)

        def needs_statement_order(stmt):
            # A block may first run on a later bar, or never run at all.
            if id(stmt) not in top_level_node_ids:
                return True
            effect = stmt.value is not None and self._expr_has_ordered_effect(stmt.value)
            scopes = self.ctx.identifier_binding_scopes
            before = statement_positions.get(id(stmt), -1)
            pending = [(stmt.value, False)]
            visited = set()
            references = set()
            while pending:
                value, globals_only = pending.pop()
                if self._budget is not None:
                    self._budget.check(phase=Phase.CODEGEN)
                for part in self._walk_ast(value):
                    if drawing_all_kind(part) is not None:
                        return True  # It lists what the lines before have drawn.
                    if (isinstance(part, Identifier)
                            and (binding := ValueBindings.declaration_of(part)) is not None
                            and (not globals_only
                                 or scopes.get(id(part)) == "global")):
                        if not effect and (
                            binding in statement_values
                            or (id(part) in self._outer_var_init_reads
                                and part.name not in self._input_backed_vars)
                            or first_writes.get(binding, before) < before
                        ):
                            return True
                        if binding in preamble_links:
                            references.add(binding)
                    # A helper may read an earlier global without receiving
                    # it as an argument. Use the analyzer's binding identity
                    # so parameters, locals and loop binders cannot capture
                    # an unrelated global of the same spelling.
                    if not isinstance(part, FuncCall):
                        continue
                    if isinstance(part.callee, Identifier):
                        owners = (part.callee.name,)
                    elif isinstance(part.callee, MemberAccess):
                        owners = methods_named.get(part.callee.member, ())
                    else:
                        continue
                    for owner in owners:
                        fi = self._func_info_map.get(owner)
                        if fi is None or fi.node is None or owner in visited:
                            continue
                        visited.add(owner)
                        pending.append((fi.node, True))
            # An initializer can be the first write itself. Keep it after
            # earlier readers, and keep later readers of any alias after it.
            if effect:
                while references:
                    binding = references.pop()
                    statement_values.add(binding)
                    references.update(preamble_links.pop(binding, ()))
                return True

            # A constructor or helper can return a handle it was given.
            binding = (id(stmt), stmt.name)
            preamble_links[binding] = references
            for other in references:
                preamble_links[other].add(binding)
            return False

        for node_id, meta in metadata_by_node.items():
            stmt, member_name, ptype, init_str, is_callable_scoped = meta
            if self._budget is not None:
                # Each declaration rescans every declaration.
                self._budget.check(stmt.loc, Phase.CODEGEN)
            if not isinstance(stmt, VarDecl) or not (stmt.is_var or stmt.is_varip):
                continue
            array_id = self._array_ids.bindings.get((node_id, stmt.name))
            stmt_spec = array_id or type_specs_by_node.get(node_id)
            if stmt_spec is None:
                stmt_spec = (
                    self._type_spec_from_hint_name(stmt.type_hint)
                    if stmt.type_hint
                    else self._type_spec_from_expr(stmt.value)
                )
            drawing_cpp = (
                DRAWING_TYPE_TO_CPP.get(stmt_spec.name)
                if stmt_spec is not None and stmt_spec.kind == "udt"
                else None
            )
            if drawing_cpp is not None:
                self._drawing_var_member_cpp_types[member_name] = drawing_cpp
                if node_id in top_level_node_ids:
                    self._global_drawing_cpp_types[stmt.name] = drawing_cpp
            is_series = self._safe_name(member_name) in self._series_var_member_names
            # Every initialized callable ``var`` declaration must run at its
            # exact statement.  Nested declarations may be unreached, while a
            # direct declaration can depend on ordinary statements immediately
            # before it; a function-entry preamble violates both Pine rules.
            # Exact-node once flags also preserve independent call-site clones.
            # A bare UDT/drawing ``na`` or a drawing cast of it already has
            # the correct default member state and needs no assignment guard.
            callable_decl_site = (
                is_callable_scoped
                and stmt.value is not None
                and not (
                    stmt_spec is not None
                    and stmt_spec.kind == "udt"
                    and (
                        self._is_na_expr(stmt.value)
                        or (
                            drawing_cpp is not None
                            and self._is_default_drawing_initializer(stmt.value)
                        )
                    )
                )
            )
            nullable_collection_selection_decl_site = (
                stmt_spec is not None
                and stmt_spec.kind in {"map", "matrix"}
                and isinstance(stmt.value, (IfStmt, SwitchStmt))
            )
            # Aggregate initializers used to bypass declaration-site guards
            # even when they read a value only the body computes (#226).
            # Preserve the existing preamble for independent constructors and
            # aliases. A nullable array takes its first ID at its declaration,
            # including when the declaration is inside a function.
            statement_ordered_aggregate = (
                (stmt.is_var or stmt.is_varip)
                and (not is_callable_scoped or array_id is not None)
                and stmt_spec is not None
                and (
                    stmt_spec.kind in {"array", "map", "matrix"}
                    or (stmt_spec.kind == "udt" and stmt_spec.name in self._udt_defs)
                )
                and (array_id is not None or needs_statement_order(stmt))
            )
            inert_table = self._declares_inert_table(stmt)
            if inert_table and is_series:
                self._inert_table_series.add(member_name)
            established_decl_site = (
                (not is_callable_scoped or drawing_cpp is not None)
                and (
                    statement_ordered_aggregate
                    or nullable_collection_selection_decl_site
                    or (
                        not inert_table
                        and self._is_runtime_scalar_var_initializer(
                            member_name, ptype, init_str, stmt.value, drawing_cpp,
                            is_series, node_id in top_level_node_ids
                        )
                    )
                )
            )
            # An observed table starts at numeric na. Evaluate its initializer
            # once at first reach, like any other persistent scalar.
            table_decl_site = (
                stmt.value is not None
                and self._observed_table_types is not None
                and self._observed_table_types.type_of(stmt) == "table"
            )
            if not callable_decl_site and not established_decl_site and not table_decl_site:
                continue

            if not is_callable_scoped:
                # Later aggregate aliases/constructors must follow any var
                # whose initialization moved out of the preamble as well.
                statement_values.add((node_id, stmt.name))
            base_flag = f"_pf_var_init_{self._safe_name(member_name)}"
            flag = allocate_flag(base_flag)
            self._runtime_scalar_var_init_members.add(member_name)
            info = {
                "member_name": member_name,
                "node_id": node_id,
                "owner": owners_by_node.get(node_id),
                "is_callable_scoped": is_callable_scoped,
                "ptype": ptype,
                "flag": flag,
                "drawing_cpp": drawing_cpp,
                "type_spec": stmt_spec,
                "is_series": is_series,
                "statement_ordered_aggregate": statement_ordered_aggregate,
            }
            self._runtime_scalar_var_init_by_node[node_id] = info
            base_storage = self._safe_name(member_name)
            self._runtime_var_init_flags[(node_id, base_storage)] = flag
            if is_callable_scoped:
                owner = owners_by_node.get(node_id)
                for (remap_owner, _cs_idx), remap in self._func_cs_var_remap.items():
                    if remap_owner != owner or base_storage not in remap:
                        continue
                    storage = remap[base_storage]
                    if storage == base_storage:
                        continue
                    clone_base = f"_pf_var_init_{storage}"
                    clone_flag = allocate_flag(clone_base)
                    self._runtime_var_init_flags[(node_id, storage)] = clone_flag
                for inst in self._fresh_instances:
                    if inst.get("fname") != owner:
                        continue
                    storage = inst.get("var_remap", {}).get(
                        base_storage, base_storage
                    )
                    key = (node_id, storage)
                    if key in self._runtime_var_init_flags:
                        continue
                    fresh_base = f"_pf_var_init_{storage}"
                    self._runtime_var_init_flags[key] = allocate_flag(
                        fresh_base
                    )
            if not is_callable_scoped:
                self._runtime_scalar_var_init_by_member[member_name] = info

        self._runtime_var_init_flag_used_names = used_names

        # Top-level non-persistent drawing declarations are not represented in
        # var-member metadata.  Record their exact source declaration type so
        # functions can resolve globals without consulting the analyzer's
        # legacy raw-name UDT registry (which later locals may overwrite).
        # A declaration in a top-level block (``if c`` / ``for``) is hoisted
        # to the same class-member storage, so it is recorded too: its
        # ``cond ? box.new(...) : na`` needs the handle type for the ``na``.
        def top_level_scope_decls(stmts):
            for stmt in stmts:
                if isinstance(stmt, VarDecl):
                    yield stmt
                elif isinstance(stmt, IfStmt):
                    yield from top_level_scope_decls(stmt.body)
                    yield from top_level_scope_decls(stmt.else_body)
                elif isinstance(stmt, (ForStmt, ForInStmt, WhileStmt)):
                    yield from top_level_scope_decls(stmt.body)
                elif isinstance(stmt, SwitchStmt):
                    for _case, body in stmt.cases:
                        yield from top_level_scope_decls(body)
                    yield from top_level_scope_decls(stmt.default_body)

        top_level_ids = {id(stmt) for stmt in self.ctx.ast.body}
        for stmt in top_level_scope_decls(self.ctx.ast.body):
            if stmt.is_var or stmt.is_varip:
                continue
            if (id(stmt) not in top_level_ids
                    and stmt.name in self._global_drawing_cpp_types):
                continue
            spec = (
                self._type_spec_from_hint_name(stmt.type_hint)
                if stmt.type_hint
                else self._type_spec_from_expr(stmt.value)
            )
            if (spec is not None and spec.kind == "udt"
                    and spec.name in DRAWING_TYPE_TO_CPP):
                self._global_drawing_cpp_types[stmt.name] = (
                    DRAWING_TYPE_TO_CPP[spec.name]
                )

        # Direct statement emission and full generation both prepare the
        # bindings here. Even a remapped accumulator writes its original slot.
        self.block_locals_needing_names = self._plan_plain_members()

    # ------------------------------------------------------------------
    # Context-sensitive (call-path) instance machinery
    # ------------------------------------------------------------------
    def _iter_func_calls(self, root) -> list:
        """Collect every ``FuncCall`` node reachable from ``root`` (a stmt list
        or single AST node). Order-independent; used by the instance pre-pass to
        find nested user-function calls inside a function body."""
        out: list = []
        seen: set[int] = set()
        stack: list = list(root) if isinstance(root, (list, tuple)) else [root]
        while stack:
            node = stack.pop()
            if node is None:
                continue
            if isinstance(node, (list, tuple)):
                stack.extend(node)
                continue
            if isinstance(node, dict):
                stack.extend(node.values())
                continue
            if not isinstance(node, (ASTNode, TypeField)):
                continue
            nid = id(node)
            if nid in seen:
                continue
            seen.add(nid)
            if isinstance(node, FuncCall):
                out.append(node)
            for v in vars(node).values():
                if isinstance(v, (ASTNode, TypeField, list, tuple, dict)):
                    stack.append(v)
        return out

    def _build_func_instances(self) -> None:
        """Context-sensitive cloning of nested stateful helper functions.

        A stateful helper ``G`` (carrying TA state and/or ``var`` members) may be
        reached through several distinct call paths — e.g. ``leg`` called from
        three clones of ``f_get`` (lengths 10/20/30) *and* directly. Each path is
        a logically-distinct instance that must drive its OWN TA/var members.

        The analyzer already mints the per-path members (via range-widening), but
        the flat ``{G}_cs{idx}`` clone namespace conflates a callee's own textual
        call sites with the enclosing function's call sites. This pre-pass walks
        the call graph from each natural clone and, for every nested stateful
        call, composes the enclosing clone's active remap with the callee's
        per-call-site remap:

            composed_ta[m] = R_enclosing.get(R_callee_cs[m], R_callee_cs[m])

        When the composition equals the callee's natural ``cs{j}`` remap the call
        dispatches to the existing ``{G}_cs{j}`` clone (output stays byte-identical
        for the common single-caller case). Otherwise a fresh instance is minted,
        bound to the path-specific members (and FRESH ``var`` members so two paths
        never share scalar state). ``_instance_dispatch`` records the resolved
        emit-name per ``(enclosing_instance, call_node)``; ``_fresh_instances`` /
        ``_fresh_var_members`` carry the extra code to emit.
        """
        ctx = self.ctx
        stateful = (set(ctx.func_ta_ranges.keys())
                    | set(ctx.func_var_members.keys())
                    | set(ctx.func_series_vars.keys())
                    | set(ctx.func_fixnan_indices.keys())
                    | set(ctx.func_security_clone_only))
        if not stateful:
            return

        func_bodies: dict[str, list] = {}
        definitions: dict[str, ASTNode] = {}
        for fi in ctx.func_infos:
            node = getattr(fi, "node", None)
            if node is not None and getattr(node, "body", None):
                func_bodies.setdefault(fi.name, node.body)
                definitions.setdefault(fi.name, node)

        # Pine forbids recursive calls. This pass visits only calls that
        # carry state, directly or through another function. Reject cycles
        # among them before allocating members: each trip around a cycle
        # would otherwise create another copy of the same state.
        stateful_edges: dict[str, list[tuple[str, FuncCall]]] = {
            name: [] for name in stateful
        }
        inherited_names = getattr(
            ctx, "func_inherited_call_names", {}
        ) or {}
        for owner, body in func_bodies.items():
            if owner not in stateful:
                continue
            for callnode in self._iter_func_calls(body):
                cs_info = ctx.func_call_cs_map.get(id(callnode))
                callee = (
                    cs_info[0]
                    if cs_info is not None
                    else inherited_names.get(id(callnode))
                )
                if callee in stateful:
                    stateful_edges[owner].append((callee, callnode))

        colors: dict[str, int] = {}
        stack: list[str] = []
        written_calls = Counter(name for name, _ in ctx.func_call_cs_map.values())
        written_calls.update(inherited_names.values())
        parts: dict[str, int] = {}

        def count_bodies(name: str) -> None:
            """Each further call writes the function again with all it calls.
            Ask for that before the first body is planned."""
            definition = definitions.get(name)
            # One that keeps nothing has a copy for each mixture of types only.
            if self._budget is None or definition is None or name in ctx.func_copies_by_type:
                return
            parts[name] = self._budget.size(definition) + sum(
                parts.get(callee, 0) for callee, _ in stateful_edges[name])
            self._budget.expand(parts[name] * max(written_calls[name] - 1, 0),
                                definition.loc, Phase.CODEGEN, name)

        def reject_stateful_cycle(name: str) -> None:
            colors[name] = 1
            stack.append(name)
            for callee, callnode in stateful_edges.get(name, ()):
                color = colors.get(callee, 0)
                if color == 1:
                    start = stack.index(callee)
                    cycle = [*stack[start:], callee]
                    self._codegen_error(
                        callnode,
                        "Recursive stateful callable cycle is not supported: "
                        + " -> ".join(cycle)
                        + ".",
                        hint=(
                            "Remove the recursive call; Pine user-defined "
                            "functions cannot execute recursively."
                        ),
                    )
                if color == 0:
                    reject_stateful_cycle(callee)
            stack.pop()
            colors[name] = 2
            count_bodies(name)

        for name in sorted(stateful):
            if colors.get(name, 0) == 0:
                reject_stateful_cycle(name)

        def ta_originals(fname: str) -> list[str]:
            return list(self._func_cs_ta_remap.get((fname, 0), {}).keys())

        def var_originals(fname: str) -> list[str]:
            names = [
                self._safe_name(self._func_var_storage_name(fname, n))
                for n, _, _ in ctx.func_var_members.get(fname, [])
            ]
            # A history-read local (``float f = 0.0`` then ``f := ... f[1]``)
            # is persistent Series state too. Without it a fresh instance
            # kept writing the original member, so every call path it served
            # shared one series: a filter that smooths the price on one path
            # and the true range on another mixed the two in its ``_f``.
            # Same storage rule as the natural csN remap of the callee's own
            # series vars (``orig_names`` above).
            for sv in sorted(self._func_local_series_names.get(fname, ())):
                exact = self._func_var_storage_name(fname, sv)
                storage = self._safe_name(
                    exact
                    if self._safe_name(exact) in self._series_var_member_names
                    else sv
                )
                if storage not in names:
                    names.append(storage)
            return names

        def fixnan_originals(fname: str) -> list[str]:
            return list(self._func_cs_fixnan_remap.get((fname, 0), {}).keys())

        def natural_name(fname: str, cs_idx: int) -> str:
            return self._func_variant_name(fname, cs_idx)

        interned: dict[tuple, dict] = {}
        worklist: list[dict] = []
        seen_walk: set[str] = set()
        instances: dict[str, dict] = {}
        self._func_instances = instances
        fresh_counter = 0

        # Seed with the natural clones the flat emission loop produces.
        for fname in sorted(stateful):
            if fname not in func_bodies:
                continue
            total_cs = ctx.func_call_site_counts.get(fname, 0)
            if total_cs > 0:
                for k in range(total_cs):
                    worklist.append({
                        "fname": fname,
                        "name": natural_name(fname, k),
                        "call_site_idx": k,
                        "ta_remap": self._func_cs_ta_remap.get((fname, k), {}),
                        "var_remap": self._func_cs_var_remap.get((fname, k), {}),
                        "fixnan_remap": self._func_cs_fixnan_remap.get((fname, k), {}),
                    })
            else:
                worklist.append({
                    "fname": fname,
                    "name": self._func_cpp_base_name(fname),
                    "call_site_idx": None,
                    "ta_remap": {},
                    "var_remap": {},
                    "fixnan_remap": {},
                })

        while worklist:
            if self._budget is not None:
                self._budget.check(phase=Phase.CODEGEN)
            inst = worklist.pop()
            if inst["name"] in seen_walk:
                continue
            seen_walk.add(inst["name"])
            instances[inst["name"]] = inst
            body = func_bodies.get(inst["fname"])
            if not body:
                continue
            active_ta = inst["ta_remap"]
            active_var = inst.get("var_remap", {})
            active_fixnan = inst.get("fixnan_remap", {})
            owner_type = inst.get("type_call_site_idx", inst["call_site_idx"])
            for callnode in self._iter_func_calls(body):
                cs_info = ctx.func_call_cs_map.get(id(callnode))
                if cs_info is None:
                    # Natural csN parents deliberately leave inherited nested
                    # calls unmapped so visit_call can thread N through its
                    # active-index fallback. A fresh context-sensitive parent
                    # has no active index; recover only that removed edge's
                    # exact callee identity and compose it from natural cs0.
                    if not inst.get("fresh", False):
                        continue
                    g_name = ctx.func_inherited_call_names.get(id(callnode))
                    if g_name is None:
                        continue
                    j = 0
                else:
                    g_name, j = cs_info
                if g_name not in stateful:
                    continue
                # State follows the written call. Its signature follows the
                # argument family supplied by this particular caller.
                type_idx = ctx.func_call_type_indices.get(
                    (inst["fname"], owner_type, id(callnode)), j
                )
                if g_name in ctx.func_copies_by_type:
                    # It keeps nothing between its calls, so all calls with
                    # these argument types run one copy.
                    self._instance_dispatch[(inst["name"], id(callnode))] = \
                        natural_name(g_name, type_idx)
                    continue
                natural_ta =self._func_cs_ta_remap.get((g_name, j), {})
                composed_ta = {}
                for m in ta_originals(g_name):
                    mid = natural_ta.get(m, m)
                    composed_ta[m] = active_ta.get(mid, mid)
                g_var_originals = var_originals(g_name)
                full_natural_var = self._func_cs_var_remap.get(
                    (g_name, j), {}
                )
                natural_var = {
                    name: full_natural_var.get(name, name)
                    for name in g_var_originals
                }
                composed_var = {}
                for m in g_var_originals:
                    mid = natural_var.get(m, m)
                    composed_var[m] = active_var.get(mid, mid)
                natural_fixnan = self._func_cs_fixnan_remap.get((g_name, j), {})
                composed_fixnan = {}
                for m in fixnan_originals(g_name):
                    mid = natural_fixnan.get(m, m)
                    composed_fixnan[m] = active_fixnan.get(mid, mid)
                owns_non_ta_state = bool(
                    g_var_originals or fixnan_originals(g_name)
                )
                owner_info = self._func_info_map.get(inst["fname"])
                owner_profile = inst.get("param_specs")
                if owner_profile is None and owner_info is not None:
                    owner_profile = getattr(
                        ctx, "func_callsite_param_specs", {}
                    ).get(
                        (inst["fname"], owner_type),
                        tuple(owner_info.param_type_specs),
                    )
                incoming = getattr(ctx, "func_value_call_edges", {}).get(
                    (inst["fname"], owner_profile, id(callnode))
                )
                natural_profile = getattr(
                    ctx, "func_callsite_param_specs", {}
                ).get((g_name, j))
                different_value_type = (
                    incoming is not None and natural_profile is not None
                    and incoming != natural_profile
                )
                # Every non-cs0 enclosing variant is a distinct Pine written
                # call path. Even a pure wrapper can reach var/fixnan state
                # farther down the graph, so preserve the path identity here
                # and let the fresh wrapper compose its next edge in turn.
                path_requires_fresh_state = (
                    inst.get("fresh", False)
                    or inst.get("call_site_idx") not in (None, 0)
                    and inst["fname"] not in ctx.func_copies_by_type
                )
                if (
                    not path_requires_fresh_state
                    and type_idx == j
                    and not different_value_type
                    and composed_ta == natural_ta
                    and composed_var == natural_var
                    and composed_fixnan == natural_fixnan
                ):
                    # Path resolves to the callee's own cs{j} clone — reuse it.
                    self._instance_dispatch[(inst["name"], id(callnode))] = \
                        natural_name(g_name, j)
                    continue
                path_identity = (
                    (inst["name"], id(callnode))
                    if owns_non_ta_state or path_requires_fresh_state
                    else None
                )
                key = (
                    g_name,
                    frozenset(composed_ta.items()),
                    frozenset(composed_var.items()),
                    frozenset(composed_fixnan.items()),
                    path_identity,
                    incoming,
                    type_idx,
                )
                ginst = interned.get(key)
                if ginst is None:
                    fresh_counter += 1
                    check_function_copies(g_name, fresh_counter, 0, callnode.loc)
                    inst_name = self._generated_class_name(
                        ("function-instance", fresh_counter),
                        f"{self._func_cpp_base_name(g_name)}__ni{fresh_counter}",
                    )
                    fvar_remap: dict[str, str] = {}
                    for v in var_originals(g_name):
                        fresh_member = self._generated_class_name(
                            ("var-instance", fresh_counter, v),
                            f"{v}__ni{fresh_counter}",
                        )
                        fvar_remap[v] = fresh_member
                        self._fresh_var_members.append((g_name, v, fresh_member))
                    # Fresh fixnan members: each path gets its OWN previous-
                    # value member so two call paths never share fixnan state.
                    # These are the owners of the reserved fixnan namespace,
                    # rather than identities composed from Pine spellings.
                    ffixnan_remap: dict[str, str] = {}
                    for orig_fn_member in fixnan_originals(g_name):
                        fresh_fn_member = self._generated_helper_name(
                            ("fixnan-instance", fresh_counter, orig_fn_member),
                            f"{orig_fn_member}__ni{fresh_counter}",
                        )
                        ffixnan_remap[orig_fn_member] = fresh_fn_member
                        # Find the original FixnanCallSite to carry its type.
                        orig_fn_site = None
                        for _fs in ctx.fixnan_sites:
                            if _fs.member_name == orig_fn_member:
                                orig_fn_site = _fs
                                break
                        if orig_fn_site is not None:
                            self._fresh_fixnan_members.append(
                                (orig_fn_site, fresh_fn_member)
                            )
                    ginst = {
                        "fname": g_name,
                        "name": inst_name,
                        "call": callnode,
                        "fresh": True,
                        "call_site_idx": None,
                        "type_call_site_idx": type_idx,
                        "param_specs": incoming,
                        "return_spec": getattr(
                            ctx, "func_value_return_specs", {}
                        ).get((g_name, incoming)),
                        "ta_remap": composed_ta,
                        "var_remap": fvar_remap,
                        "fixnan_remap": ffixnan_remap,
                    }
                    self._func_variant_callsite[g_name, inst_name] = type_idx
                    interned[key] = ginst
                    self._fresh_instances.append(ginst)
                    worklist.append(ginst)
                self._instance_dispatch[(inst["name"], id(callnode))] = ginst["name"]

        # Definition-time calls reserve variants too. First find the paths
        # rooted in executable statements, using the same natural/fresh
        # dispatch graph as the call visitor. Resolvable natural variants of
        # those callable owners are retained below.
        for fi in ctx.func_infos:
            instances.setdefault(self._func_cpp_base_name(fi.name), {
                "fname": fi.name, "name": self._func_cpp_base_name(fi.name),
                "call_site_idx": None, "ta_remap": {},
            })
        methods: dict[int, set[str]] = {}
        for call_id, key in ctx.method_call_bindings:
            methods.setdefault(call_id, set()).add(key)

        def targets(call, parent):
            dispatch = self._instance_dispatch.get(
                (parent["name"] if parent is not None else None, id(call)),
            )
            if dispatch is not None:
                return [dispatch]
            bound = ctx.func_call_cs_map.get(id(call))
            if bound is not None:
                names = [bound[0]]
            elif id(call) in inherited_names:
                names = [inherited_names[id(call)]]
            elif isinstance(call.callee, Identifier) and call.callee.name in func_bodies:
                names = [call.callee.name]
            else:
                names = sorted(methods.get(id(call), ()))
            result = []
            for name in names:
                if name in stateful and ctx.func_call_site_counts.get(name, 0) > 0:
                    index = (
                        bound[1] if bound is not None
                        else (parent.get("call_site_idx") or 0) if parent is not None
                        else 0
                    )
                    result.append(natural_name(name, index))
                else:
                    result.append(self._func_cpp_base_name(name))
            return result

        self._loop_ta_members = self._ta_loop_members(instances, targets)
        roots = [
            stmt for stmt in ctx.ast.body
            if not isinstance(stmt, (FuncDef, MethodDef))
        ]

        def reaches(body, parent):
            caller = parent["name"] if parent is not None else None
            for call in self._iter_func_calls(body):
                found = targets(call, parent)
                for target in found:
                    self._live_call_edges.add((caller, id(call), target, len(found) == 1))
                    if target in instances:
                        instances[target].setdefault("reached_by", {})[id(parent), id(call)] = (
                            parent, call)
                    yield target

        pending_reaches = list(reaches(roots, None))
        live: set[str] = set()
        live_owners: set[str] = set()
        used_ta: set[str] = set()
        while pending_reaches:
            if self._budget is not None:
                self._budget.check(phase=Phase.CODEGEN)
            name = pending_reaches.pop()
            if name in live:
                continue
            live.add(name)
            instance = instances.get(name)
            if instance is None:
                continue
            owner = instance["fname"]
            live_owners.add(owner)
            used_ta.update(instance.get("ta_remap", {}).values())
            pending_reaches.extend(reaches(func_bodies.get(owner, ()), instance))
        self._func_instances = instances

        # A reachable callable keeps its already-resolved natural variants,
        # including state borrowed while analyzing an uncalled caller. Only
        # definition-time paths whose state cannot be constructed need pruning,
        # and those whose changing length no executed call hands over.
        # Check their whole dispatch closure so a retained body never names a
        # dropped callee or TA member. Executable paths stay unconditional: the
        # constructor guard must still report any invalid length they use.
        sites_by_member = {
            site.member_name: site for site in ctx.ta_call_sites
        }
        retainable: dict[str, bool] = {name: True for name in live}
        retained_edges: dict[str, list[str]] = {}

        def can_retain(name: str) -> bool:
            if name in retainable:
                return retainable[name]
            if self._budget is not None:
                self._budget.check(phase=Phase.CODEGEN)
            retainable[name] = False
            instance = instances.get(name)
            if instance is None or instance["fname"] not in live_owners:
                return False
            for member in instance.get("ta_remap", {}).values():
                site = sites_by_member.get(member)
                if site is None or self._ta_dynamic_refusal(site) is not None:
                    return False
                plan = self._ta_cached_plan(site)
                if (plan is not None and plan["kind"] == "series_length"
                        and self._ta_length_is_forwarded(site)):
                    return False
            retained_edges[name] = [
                target
                for call in self._iter_func_calls(
                    func_bodies.get(instance["fname"], ())
                )
                for target in targets(call, instance)
            ]
            retainable[name] = all(
                can_retain(target) for target in retained_edges[name]
            )
            return retainable[name]

        pending = [
            name for name, instance in instances.items()
            if instance.get("call_site_idx") is not None
            and not instance.get("fresh", False)
            and name not in live and can_retain(name)
        ]
        while pending:
            if self._budget is not None:
                self._budget.check(phase=Phase.CODEGEN)
            name = pending.pop()
            if name in live:
                continue
            live.add(name)
            used_ta.update(instances[name].get("ta_remap", {}).values())
            pending.extend(retained_edges.get(name, ()))
        self._live_func_instances = live
        self._dead_func_names.update(stateful - live_owners)
        self._dead_ta_indices = {
            index for index, site in enumerate(ctx.ta_call_sites)
            if site.owner_func in stateful and site.member_name not in used_ta
        }
        self._fresh_instances[:] = [
            instance for instance in self._fresh_instances if instance["name"] in live
        ]

    def _callable_var_collection_spec(
            self, name: str, owner_func: str | None = None) -> TypeSpec | None:
        """Exact TypeSpec for a function-scoped persistent collection member.

        Only declaration nodes that actually became callable-scoped persistent
        members are eligible here.  A raw-name scan of the general callable
        inventory can otherwise turn a global scalar member into a collection
        merely because an unrelated helper has a same-named ordinary local.
        Clone contexts may own state reachable through another callable, so an
        explicit owner is preferred and the owner-less fallback remains
        deliberately limited to a single unambiguous persistent TypeSpec.
        """
        safe = self._safe_name(name)

        candidates_by_owner: dict[str, list[TypeSpec]] = {}
        metadata = getattr(self.ctx, "var_member_metadata_by_node", {}) or {}
        for node_id, meta in metadata.items():
            _node, member_name, _ptype, _init_str, is_callable_scoped = meta
            if (not is_callable_scoped
                    or self._safe_name(member_name) != safe):
                continue
            spec = self._callable_collection_bindings.get(node_id)
            owner = self._callable_collection_binding_owners.get(node_id)
            if (owner is None or spec is None
                    or spec.kind not in {"array", "map", "matrix"}):
                continue
            owner_candidates = candidates_by_owner.setdefault(owner, [])
            if spec not in owner_candidates:
                owner_candidates.append(spec)

        if owner_func is not None:
            owned = candidates_by_owner.get(owner_func, [])
            if len(owned) == 1:
                return owned[0]
            # The existing clone inventory deliberately unions persistent vars
            # from reachable helpers into an enclosing function's remap.  In
            # that case ``owner_func`` names the clone context, not the lexical
            # declaration owner; fall through to the unambiguous owner search.

        candidates: list[TypeSpec] = []
        for owned in candidates_by_owner.values():
            for spec in owned:
                if spec not in candidates:
                    candidates.append(spec)
        return candidates[0] if len(candidates) == 1 else None

    def _kept_arrays_by_copy(self) -> dict[tuple[str, int], TypeSpec]:
        """The arrays that a function without types keeps, by their member and
        the index of the copy, where that copy makes them of bools, texts or
        colors and the definition of numbers. Each copy has members of its own."""
        members = self.ctx.var_member_metadata_by_node
        return {
            (self._safe_name(members[node_id][1]), index): own
            for (_owner, index), arrays in self.ctx.func_callsite_array_specs.items()
            for node_id, own in arrays.items() if node_id in members}

    def _callable_var_udt_spec(
            self, name: str, owner_func: str | None = None) -> TypeSpec | None:
        """Exact UDT TypeSpec for one callable persistent member identity.

        The analyzer's legacy ``_udt_var_types`` registry is keyed by raw Pine
        spelling, so sibling declarations such as ``state`` / ``state__blk1``
        can overwrite each other.  Declaration metadata retains both the exact
        collision-safe member name and lexical owner; use it for base members
        and every written-callsite clone.
        """
        safe = self._safe_name(name)
        candidates_by_owner: dict[str, list[TypeSpec]] = {}
        metadata = getattr(self.ctx, "var_member_metadata_by_node", {}) or {}
        specs = getattr(self.ctx, "var_member_type_specs_by_node", {}) or {}
        owners = getattr(self.ctx, "var_member_owners_by_node", {}) or {}
        for node_id, meta in metadata.items():
            _node, member_name, _ptype, _init_str, is_callable_scoped = meta
            if (not is_callable_scoped
                    or self._safe_name(member_name) != safe):
                continue
            spec = specs.get(node_id)
            owner = owners.get(node_id)
            if (owner is None or spec is None
                    or spec.kind != "udt"
                    or spec.name not in self._udt_defs):
                continue
            owner_candidates = candidates_by_owner.setdefault(owner, [])
            if spec not in owner_candidates:
                owner_candidates.append(spec)

        if owner_func is not None:
            owned = candidates_by_owner.get(owner_func, [])
            if len(owned) == 1:
                return owned[0]

        candidates: list[TypeSpec] = []
        for owned in candidates_by_owner.values():
            for spec in owned:
                if spec not in candidates:
                    candidates.append(spec)
        return candidates[0] if len(candidates) == 1 else None

    def _member_udt_type(self, name: str) -> str | None:
        """Exact UDT type for class-member storage, with global tombstones."""
        global_types = getattr(self, "_global_udt_types", {})
        if name in global_types:
            return global_types[name]
        member_types = getattr(self, "_member_udt_types", {})
        if name in member_types:
            return member_types[name]
        return self._udt_var_types.get(name)

    def _emit_cloned_var_decl(self, orig_safe: str, cloned_safe: str,
                              lines: list[str],
                              owner_func: str | None = None,
                              own_array: TypeSpec | None = None) -> None:
        """Declare a per-clone copy of a function-scoped ``var`` member, matching
        the original's C++ type (series / matrix / array / map / drawing-handle /
        UDT / scalar), but for ``own_array`` (``_kept_arrays_by_copy``). Shared
        by the per-call-site clone loop and the fresh context-sensitive
        instance loop."""
        for vname, ptype, _init_str in self.ctx.var_members:
            if self._safe_name(vname) == orig_safe:
                if vname in self._array_ids.members:
                    lines.append(
                        f"    {self._array_history_value_cpp_type(vname, own_array)} {cloned_safe};")
                    return
                series_suffix = self._series_decl_suffix(vname)
                cpp_type = self._persistent_scalar_cpp_type(vname, ptype)
                collection_spec = own_array or self._callable_var_collection_spec(
                    vname, owner_func
                )
                udt_spec = self._callable_var_udt_spec(vname, owner_func)
                member_udt_type = self._member_udt_type(vname)
                drawing_cpp = self._drawing_var_member_cpp_types.get(vname)
                if (drawing_cpp is not None
                        and orig_safe in self._series_var_member_names):
                    lines.append(
                        f"    Series<{drawing_cpp}> {cloned_safe}{series_suffix};"
                    )
                elif (orig_safe in self._series_var_member_names
                        or vname in self.ctx.series_vars):
                    # A history-read var object keeps its references, as
                    # its base member does.
                    udt_t = udt_spec.name if udt_spec is not None else member_udt_type
                    element = (
                        self._udt_handle_cpp_type(udt_t)
                        if udt_t in self._udt_defs else cpp_type
                    )
                    lines.append(f"    Series<{element}> {cloned_safe}{series_suffix};")
                elif collection_spec is not None:
                    lines.append(
                        f"    {self._type_spec_to_cpp(collection_spec)} {cloned_safe};"
                    )
                elif vname in self._matrix_specs:
                    lines.append(f"    {self._type_spec_to_cpp(self._matrix_specs[vname])} {cloned_safe};")
                elif vname in self._array_vars:
                    lines.append(f"    {self._type_spec_to_cpp(self._array_spec_for_name(vname))} {cloned_safe};")
                elif vname in self._map_vars:
                    lines.append(f"    {self._type_spec_to_cpp(self._map_spec_for_name(vname))} {cloned_safe};")
                elif drawing_cpp is not None:
                    lines.append(
                        f"    {drawing_cpp} {cloned_safe} = {drawing_cpp}{{}};"
                    )
                elif udt_spec is not None or member_udt_type not in (None, "table"):
                    # Drawing handle / UDT var clone must match the original's
                    # type (Line/Label/Box/<UDT>), not the coarse PineType
                    # default (double) — otherwise the clone can't hold the
                    # handle and drawing access on it reads a garbage / na id.
                    # A table is a number, in the original too.
                    udt_t = (
                        udt_spec.name
                        if udt_spec is not None
                        else member_udt_type
                    )
                    handle_cpp = (
                        DRAWING_TYPE_TO_CPP.get(udt_t) or self._udt_handle_cpp_type(udt_t)
                    )
                    lines.append(f"    {handle_cpp} {cloned_safe} = {handle_cpp}{{}};")
                elif vname in self._runtime_scalar_var_init_members:
                    # Declaration-site state may remain unreached while COOF
                    # snapshots value-copy every clone. Match the base member's
                    # typed Pine-na default instead of leaving primitive clone
                    # storage indeterminate (or giving it a legacy zero).
                    pending = self._typed_na_init(
                        "na<double>()", vname, ptype
                    )
                    lines.append(
                        f"    {cpp_type} {cloned_safe} = {pending};"
                    )
                else:
                    lines.append(f"    {cpp_type} {cloned_safe};")
                return
        # Non-var series var
        raw_names = [n for n in self.ctx.series_vars if self._safe_name(n) == orig_safe]
        if raw_names:
            # A history-read object or drawing (a receiver ``this`` spelled
            # ``pf_safe_this``) holds handles, as its base member does.
            handles = {self._series_handle_cpp_type(n) for n in raw_names}
            cpp_type = (handles.pop() if len(handles) == 1 and None not in handles
                        else self._series_type_for(orig_safe))
            lines.append(
                f"    Series<{cpp_type}> {cloned_safe}{self._series_decl_suffix(*raw_names)};")
        else:
            lines.append(f"    double {cloned_safe} = 0.0;")

    def _binding_is_series(
        self,
        raw_name: str,
        resolved_safe_name: str | None = None,
    ) -> bool:
        """Resolve Series-ness without conflating renamed persistent siblings.

        ``ctx.series_vars`` is a legacy raw-name union.  When a persistent
        member identity is known, its exact membership wins; otherwise keep the
        established raw-name behavior for ordinary non-var series, bar
        builtins, and parameters.  A call-site clone resolves to ``h_cs1`` but
        inherits the base member ``h`` status, while a sibling rename such as
        ``x__blk1`` is itself an exact member and therefore wins directly.
        """
        base_safe = self._safe_name(raw_name)
        resolved = resolved_safe_name or base_safe
        if raw_name in self._lexical_series_bindings:
            return self._lexical_series_bindings[raw_name]
        if resolved in self._persistent_var_member_names:
            return resolved in self._series_var_member_names
        if (raw_name in self._qualified_func_var_raw_names
                and raw_name in self._ordinary_global_binding_names):
            return raw_name in self._ordinary_global_series_names
        if base_safe in self._persistent_var_member_names:
            return base_safe in self._series_var_member_names
        return raw_name in self.ctx.series_vars

    def _known_var_is_lexically_shadowed(self, name: str) -> bool:
        """Whether a local/parameter/loop binder hides a known global name."""
        return name in self._lexical_known_var_tombstones

    def _decl_binding_is_series(self, node_id: int, raw_name: str) -> bool:
        """Return exact history status for one declaration binding.

        A VarDecl has one name, but a TupleAssign node owns several names.  The
        node-only legacy set therefore cannot distinguish ``[x, y]`` when only
        one element is history-referenced.  Prefer the exact analyzer key and
        retain the node-only fallback for older/manually-built contexts.
        """
        exact = getattr(self.ctx, "series_decl_bindings", set()) or set()
        if (node_id, raw_name) in exact:
            return True
        if any(binding_node == node_id for binding_node, _ in exact):
            return False
        return node_id in getattr(self.ctx, "series_decl_nodes", set())

    @staticmethod
    def _int_literal_value(node: ASTNode | None) -> int | None:
        """Return the integer value of a (possibly unary-minus) NumberLiteral,
        or None if ``node`` is not an integer literal expression."""
        if isinstance(node, UnaryOp) and node.op == "-":
            inner = CodeGen._int_literal_value(node.operand)
            return -inner if inner is not None else None
        if isinstance(node, NumberLiteral) and isinstance(node.value, int):
            return node.value
        if isinstance(node, NumberLiteral) and isinstance(node.value, float):
            # Pine accepts ``max_bars_back=5e2`` style; accept integral floats.
            return int(node.value) if node.value.is_integer() else None
        return None

    def _compute_max_bars_back_cap(self) -> int | None:
        """Combine the declaration with proven constant max_bars_back depths."""
        from .constant_values import ConstantResolver

        ast = getattr(self.ctx, "ast", None)
        if ast is None:
            return None
        caps: list[int] = []
        declared = self.ctx.strategy_params.get("max_bars_back")
        if type(declared) is int and declared > 0:
            caps.append(declared)
        for node in self._walk_ast(ast):
            if (
                isinstance(node, FuncCall)
                and isinstance(node.callee, Identifier)
                and node.callee.name == "max_bars_back"
            ):
                # max_bars_back(var, num) — second positional arg, or the
                # ``num=`` kwarg, is the depth.
                num_node = None
                if len(node.args) >= 2:
                    num_node = node.args[1]
                elif "num" in node.kwargs:
                    num_node = node.kwargs["num"]
                val = self._int_literal_value(num_node)
                if val is None:
                    resolver = getattr(self, "_constant_default_resolver", None)
                    if resolver is None:
                        resolver = self._constant_default_resolver = ConstantResolver(
                            ast, self._budget,
                        )
                    proof = resolver.expression(num_node)
                    if proof is not None and proof.pine_type == PineType.INT:
                        val = proof.value
                if val is None or val <= 0:
                    self._codegen_error(
                        num_node if num_node is not None else node,
                        "max_bars_back(): num must resolve to a positive compile-time integer.",
                    )
                caps.append(val)
        return max(caps) if caps else None

    def _series_decl_suffix(self, *series) -> str:
        """The size in the declaration of the series known by these names
        (``_ask_bars``); bare where the runtime's own slots suffice."""
        capacity = self._resolved_history_capacity(*series)
        return f"{{{capacity}}}" if capacity is not None else ""

    def _register_global_aggregate_member_types(self) -> None:
        """Infer matrix/array/map class members for global non-var declarations from RHS AST.

        ``var m = matrix.new(...)`` is covered by the ``var_members`` emission loop.
        A global ``m = matrix.new(...)`` only appears in ``global_var_decls`` and
        ``global_expr_map``; without registering it here, ``m`` was emitted as a scalar
        while ``on_bar`` still assigned ``PineMatrix``.
        """
        # A typed ``matrix<T> m = na`` or an inferred nullable selection has no
        # constructor call for the legacy RHS scan below to recognize. Resolve
        # declarations in source order from the authored hint/RHS, not from
        # ``ctx.collection_types``: that raw-name table describes the analyzer's
        # final state and can already contain an invalid later reassignment's
        # element type. The original declaration must remain the compatibility
        # baseline used to reject matrix<int> := matrix<float>.
        gem = getattr(self.ctx, "global_expr_map", {}) or {}
        array_hints = {}
        for stmt, _in_loop in self._walk_global_scope_with_loopflag(
            getattr(self.ctx.ast, "body", []), False
        ):
            if isinstance(stmt, TupleAssign):
                for name in stmt.names:
                    declared_spec = self._declared_types().get((id(stmt), name))
                    if declared_spec is not None and declared_spec.kind == "matrix":
                        self._matrix_specs.setdefault(name, declared_spec)
                continue
            if not isinstance(stmt, VarDecl):
                continue
            from_selection = False
            if stmt.type_hint:
                declared_spec = self._type_spec_from_hint_name(stmt.type_hint)
                if declared_spec is not None and declared_spec.kind == "array":
                    # Match the constructor's destination, including an
                    # explicit float array initialized entirely from ints.
                    array_hints[id(stmt.value)] = declared_spec
            elif isinstance(stmt.value, (Ternary, IfStmt, SwitchStmt)):
                declared_spec = self._type_spec_from_expr(stmt.value)
                from_selection = True
            elif self._roots_at_collection_history(stmt.value):
                # A copy of an array's or a matrix's history, or a built-in's
                # result on one (``pm = m[1]``, ``c = (m[1]).copy()``).
                declared_spec = self._type_spec_from_expr(stmt.value)
                if declared_spec is not None and declared_spec.kind == "array":
                    self._array_vars.add(stmt.name)
                    self._collection_types.setdefault(stmt.name, declared_spec)
                    continue
            elif (gem.get(stmt.name) is not stmt.value
                  or isinstance(stmt.value, FuncCall)
                  and self._resolve_callee(stmt.value.callee) == ("security", "request")):
                # Only the declaration whose initializer was retained can
                # rely on the later global member pass, and that one doesn't
                # know the matrix that a request gives.
                declared_spec = self._type_spec_from_expr(stmt.value)
            else:
                # An available initializer still uses the established member
                # inference and default initialization below.
                continue
            if (from_selection and declared_spec is not None
                    and declared_spec.kind == "array"):
                # ``a = switch mode ...`` whose every arm is an array of one
                # type is an array variable, as the same declaration with one
                # constructor is: ``a.get(0)`` takes the array lowering and
                # not a raw member call on the vector.
                self._array_vars.add(stmt.name)
                self._collection_types.setdefault(stmt.name, declared_spec)
                continue
            if declared_spec is None or declared_spec.kind != "matrix":
                continue
            self._matrix_specs.setdefault(stmt.name, declared_spec)
            self._collection_types[stmt.name] = self._matrix_specs[stmt.name]

        for name, _ptype in self.ctx.global_var_decls:
            expr = gem.get(name)
            if expr is None or not isinstance(expr, FuncCall):
                continue
            fn, ns = self._resolve_callee(expr.callee)
            if ns == "matrix" and fn is not None and (
                fn == "new"
                # Methods like ``inv`` / ``pinv`` / ``transpose`` / ``copy`` /
                # ``submatrix`` / ``concat`` / ``diff`` / ``mult`` / ``pow`` /
                # ``eigenvectors`` / ``kron`` return a matrix from the
                # runtime. Without this branch the LHS variable falls through
                # to the analyzer's default ``double`` and the emitted C++
                # fails to compile (``double = PineMatrix``).
                or fn in MATRIX_RETURNING_METHODS
                or (fn == "sum" and matrix_right_side(expr, namespace=True) is not None)
            ):
                if fn == "new":
                    targs = self._template_args_from_call(expr) if hasattr(expr, "annotations") else []
                    spec = self._type_spec_from_hint_name(
                        f"matrix<{targs[0] if targs else 'float'}>")
                else:
                    spec = (self._type_spec_from_expr(expr)
                            or TypeSpec.matrix(TypeSpec.primitive("float")))
                    if spec.kind != "matrix":
                        # A matrix times an array is an array, typed as such.
                        continue
                self._matrix_specs[name] = spec
                self._collection_types[name] = spec
            elif ns == "array" and fn in ({"new", "from"} | set(ARRAY_NEW_CTORS)):
                self._array_vars.add(name)
                spec = self._widen_array_spec_for_name(
                    name,
                    array_hints.get(id(expr)) or self._type_spec_from_expr(expr)
                    or self._array_spec_for_name(name),
                )
                self._collection_types[name] = spec
            elif ns == "map" and fn == "new":
                self._map_vars.add(name)

        # Also register var/varip aggregate members from AST nodes so that
        # class-member declarations see the precise collection type before
        # on_bar emits the initializer. This is required for unannotated
        # drawing arrays such as ``var boxes = array.new_box()``.
        var_decl_map: dict[str, FuncCall] = {}
        for stmt in (self.ctx.ast.body if hasattr(self.ctx, "ast") else []):
            if isinstance(stmt, VarDecl) and isinstance(stmt.value, FuncCall):
                var_decl_map[stmt.name] = stmt.value
        for name, _ptype, _init_str in self.ctx.var_members:
            expr = var_decl_map.get(name)
            if expr is None:
                continue
            fn2, ns2 = self._resolve_callee(expr.callee)
            if ns2 == "array" and fn2 in ({"new", "from"} | set(ARRAY_NEW_CTORS)):
                self._array_vars.add(name)
                spec2 = self._widen_array_spec_for_name(
                    name,
                    array_hints.get(id(expr)) or self._type_spec_from_expr(expr)
                    or self._array_spec_for_name(name),
                )
                self._collection_types[name] = spec2
                continue
            if name in self._matrix_specs:
                continue
            if ns2 == "matrix" and fn2 == "new":
                targs2 = self._template_args_from_call(expr) if hasattr(expr, "annotations") else []
                spec2 = self._type_spec_from_hint_name(
                    f"matrix<{targs2[0] if targs2 else 'float'}>")
                self._matrix_specs[name] = spec2
                self._collection_types[name] = spec2

    def _walk_global_scope_with_loopflag(self, stmts, in_loop):
        """Yield ``(stmt, in_loop)`` for every statement in global scope,
        recursing into control-flow bodies (if/for/while/switch) but NOT into
        nested function definitions — a function-local of the same name lives in
        a separate scope and must not be attributed to a global member. The
        ``in_loop`` flag is True once inside any for/while loop body."""
        for s in stmts:
            if isinstance(s, (FuncDef, MethodDef)):
                continue
            yield s, in_loop
            child_in_loop = in_loop or isinstance(s, (ForStmt, ForInStmt, WhileStmt))
            for attr in ("body", "else_body", "default_body"):
                child = getattr(s, attr, None)
                if isinstance(child, list):
                    yield from self._walk_global_scope_with_loopflag(child, child_in_loop)
            cases = getattr(s, "cases", None)
            if isinstance(cases, list):
                for _case_expr, case_stmts in cases:
                    if isinstance(case_stmts, list):
                        yield from self._walk_global_scope_with_loopflag(case_stmts, child_in_loop)

    def _check_matrix_method_allowed(self, meth_name, recv_spec, node) -> None:
        """Validate matrix method against the receiver's element TypeSpec.

        Centralises the gates that previously lived inline at three call sites
        in ``visit_call.py``:

        * Numeric-only methods (``det``, ``inv``, ``sum``, …) and ``median``
          require a matrix of numbers, whole or not.
        * ``sort`` requires a primitive element (``int``/``bool``/``string``/
          ``float``); UDT element types are rejected.

        Errors are routed through :py:meth:`_codegen_error` so the diagnostic
        format matches the rest of the codegen.
        """
        if recv_spec is None or recv_spec.kind != "matrix":
            return
        elem = recv_spec.element
        if meth_name in MATRIX_NUMERIC_ONLY and not is_number_type(elem):
            self._codegen_error(node, *render_diagnostic("PF-E2095", {
                "function_name": f"matrix.{meth_name}",
                "argument_type": public_type_name(recv_spec),
                "parameter_type": "matrix<float>",
                "name": MATRIX_RECEIVER_KEYWORD.get(meth_name, "id"),
            }))
        if meth_name == "median" and not is_number_type(elem):
            self._codegen_error(expr_start(node), *render_diagnostic("PF-E1063", {"name": meth_name}))
        if meth_name == "sort":
            if elem.kind == "primitive":
                if elem.name not in MATRIX_SORT_ALLOWED_GENERIC_ELEMS and elem.name != "float":
                    self._codegen_error(node, f"matrix.sort requires int, bool, string, or float element type; got {elem.name}")
            else:
                self._codegen_error(node, "matrix.sort requires int, bool, string, or float element type; UDT matrices cannot be sorted")

    def _iter_declared_matrix_specs(self):
        """Yield matrix TypeSpecs reachable from declared source types.

        A typed ``matrix<T> x = na`` has no matrix call for a syntactic scan
        to find. Matrix types can also be nested in UDT fields or appear only
        at a callable boundary, so include selection must start from analyzer
        metadata and recurse through aggregate types.
        """
        roots = list(self._collection_types.values())
        roots.extend(
            spec
            for specs in self._func_collection_types.values()
            for spec in specs.values()
        )
        roots.extend(
            spec
            for specs in self._block_collection_types.values()
            for spec in specs.values()
            if spec is not None
        )
        roots.extend(
            spec
            for fields in self._udt_field_type_specs.values()
            for spec in fields.values()
        )
        for fi in self.ctx.func_infos:
            roots.extend(
                spec
                for spec in (getattr(fi, "param_type_specs", []) or [])
                if spec is not None
            )
            return_spec = getattr(fi, "return_type_spec", None)
            if return_spec is not None:
                roots.append(return_spec)

        # Every record field is already a root, including the fields of
        # other records it names. Only anonymous containers need opening.
        def walk(spec: TypeSpec | None):
            if spec is None:
                return
            if spec.kind == "matrix":
                yield spec
                return
            if spec.kind == "array":
                yield from walk(spec.element)
                return
            if spec.kind == "map":
                yield from walk(spec.key)
                yield from walk(spec.value)

        for root in roots:
            yield from walk(root)

    def _detect_matrix_usage(self) -> bool:
        """True if emitted C++ will need a matrix runtime header."""
        if next(self._iter_declared_matrix_specs(), None) is not None:
            return True
        for _, _, init_str in self.ctx.var_members:
            if init_str and "matrix.new" in str(init_str):
                return True
        for node in self._walk_ast(self.ctx.ast):
            if isinstance(node, FuncCall):
                _fn, ns = self._resolve_callee(node.callee)
                if ns == "matrix":
                    return True
        return False

    def _detect_pine_time_usage(self) -> bool:
        """True if emitted C++ calls the engine's pine_time()/pine_time_close().

        Gates the PF_PINE_TIME_SESSION_DAY_ARGS prelude shim (emit_top.py) so
        scripts that never call ``time(tf[, session[, tz]])`` /
        ``time_close(...)`` stay byte-identical. A ``var`` initializer is
        also text-scanned, mirroring ``_detect_matrix_usage``. A
        ``// @pf-trace`` expression lowers through the same visitor, so it
        is walked too: a pragma-only ``time("D")`` needs the shim (#602).
        """
        pat = re.compile(r"(?<![\w.])time(?:_close)?\s*\(")
        for _, _, init_str in self.ctx.var_members:
            if init_str and pat.search(str(init_str)):
                return True
        roots = [self.ctx.ast] + [
            pragma.expr_node for pragma in (self.ctx.pf_trace_pragmas or [])
            if getattr(pragma, "expr_node", None) is not None
        ]
        for root in roots:
            for node, _depth in iter_ast_nodes(root):
                if isinstance(node, FuncCall) and (node.args or node.kwargs):
                    fn, ns = self._resolve_callee(node.callee)
                    if ns is None and fn in ("time", "time_close"):
                        return True
        return False

    def _detect_vwap_usage(self) -> bool:
        """True if emitted C++ calls ta::VWAP / ta::VWAPBands compute().

        Gates the PF_VWAP_SESSION_ANCHOR_ARGS prelude shim (emit_top.py):
        ``ta.vwap(...)`` calls, the bare ``ta.vwap`` property read, and
        ``var`` initializers are covered.
        """
        for _, _, init_str in self.ctx.var_members:
            if init_str and "ta.vwap" in str(init_str):
                return True
        for node, _depth in iter_ast_nodes(self.ctx.ast):
            if isinstance(node, FuncCall):
                fn, ns = self._resolve_callee(node.callee)
                if ns == "ta" and fn == "vwap":
                    return True
            elif isinstance(node, MemberAccess) and node.member == "vwap":
                if getattr(node.object, "name", None) == "ta":
                    return True
        return False

    def _detect_generic_matrix_usage(self) -> bool:
        """True if emitted C++ mentions a non-float matrix specialization."""
        float_spec = TypeSpec.primitive("float")
        if any(
            spec.element != float_spec
            for spec in self._iter_declared_matrix_specs()
        ):
            return True

        # A standalone matrix.new<T>() expression may have no declaration
        # TypeSpec. Read its explicit template argument directly so the
        # generated call still receives the generic runtime declaration.
        for node in self._walk_ast(self.ctx.ast):
            if not isinstance(node, FuncCall):
                continue
            fn, ns = self._resolve_callee(node.callee)
            if ns != "matrix" or fn != "new":
                continue
            targs = self._template_args_from_call(node)
            if not targs:
                continue
            spec = self._type_spec_from_hint_name(f"matrix<{targs[0]}>")
            if spec.element != float_spec:
                return True
        return False

    def _detect_map_usage(self) -> bool:
        """True when emitted C++ needs the PineMap handle/runtime helpers.

        The call scan catches constructors and built-in operations. TypeSpec
        scans additionally catch typed ``na`` maps and map fields that never
        execute a map call, so their declarations still receive map.hpp and
        map-aware COOF checkpoint support.
        """
        def contains_map(spec: TypeSpec | None) -> bool:
            # The loop below visits every record's fields in their own right.
            while spec is not None and spec.kind in {"array", "matrix"}:
                spec = spec.element
            return spec is not None and spec.kind == "map"

        if self._map_vars:
            return True
        if any(contains_map(spec) for spec in self._collection_types.values()):
            return True
        if any(
            contains_map(spec)
            for fields in self._udt_field_type_specs.values()
            for spec in fields.values()
        ):
            return True
        for specs in self._func_collection_types.values():
            if any(contains_map(spec) for spec in specs.values()):
                return True
        for fi in self._func_info_map.values():
            if any(contains_map(spec) for spec in fi.param_type_specs):
                return True
            if contains_map(getattr(fi, "return_type_spec", None)):
                return True
        for node in self._walk_ast(self.ctx.ast):
            if isinstance(node, FuncCall):
                _fn, namespace = self._resolve_callee(node.callee)
                if namespace == "map":
                    return True
            if isinstance(node, VarDecl):
                spec = self._type_spec_from_hint_name(node.type_hint)
                if contains_map(spec):
                    return True
        return False

    # The type-inference helpers (_type_spec_*, _infer_type, _array_method_expr,
    # _map_method_expr, _template_args_from_call, ...) live on TypeInferer
    # — see codegen/types.py.

    # _security_* / _emit_security_* / _build_security_expr / _normalize_security_call /
    # _rewrite_security_cpp / _collect_security_* / _expr_depends_on_security_mutables /
    # _emit_security_linear_helper_call / _literal_int_for_security_index live on
    # SecurityEmitter (codegen/security.py).

    def _merge_ta_call_args(self, func_name: str, node: FuncCall) -> list:
        param_names = sigs.get_param_names("ta", func_name)
        if param_names is None and func_name == "sum":
            param_names = sigs.get_param_names("math", "sum")

        all_args = list(node.args)
        if param_names:
            for i, pname in enumerate(param_names):
                if pname in node.kwargs:
                    while len(all_args) <= i:
                        all_args.append(None)
                    all_args[i] = node.kwargs[pname]

        # The one-arg length forms read high / low (as the analyzer's merge).
        default_source = TA_LENGTH_ONLY_DEFAULT_SOURCE.get(func_name)
        if default_source is not None and (
                len(all_args) == 1 or (len(all_args) == 2 and all_args[0] is None)):
            all_args = [Identifier(name=default_source), all_args[-1]]

        return all_args

    def _init_scalar_reads(self):
        self._primitive_block_shadow_globals: dict[str, VarDecl] = {
            stmt.name: stmt
            for stmt in self.ctx.ast.body
            if isinstance(stmt, VarDecl)
            and id(stmt) in self.ctx.primitive_block_shadow_types
        }
        # Build known_vars for constant propagation
        self._known_vars: dict[str, int | float | bool | str] = {}
        # Follow declarations as they arrive, including in DeclarationReads.
        self._known_declarations = self._known_vars.keys()
        # Source-ordered lexical declarations can shadow a same-named direct
        # compile-time global.  Constant folding is raw-name keyed, so every
        # fold path must consult this COW tombstone set before substituting a
        # global literal inside the nested lexical scope.
        self._lexical_known_var_tombstones: set[str] = set()
        # Subset of _known_vars whose value came from an input.*() call. These
        # MUST NOT be inlined at identifier use sites because strategy_set_input()
        # can override them at runtime. Ctor-time uses (TA buffer sizing,
        # request.security TF) use the Pine default at construction but then get
        # rebuilt on first on_bar via _emit_ta_runtime_reset().
        self._input_backed_vars: set[str] = set()
        # Map input-backed var name -> its input.*() FuncCall node so we can
        # later emit a runtime get_input_*() read with the same title/default.
        self._input_var_to_call: dict[str, FuncCall] = {}
        # Class-scope arithmetic-over-input vars (e.g. ``wilderLen = rsiLen*2-1``).
        # Maps the derived var name -> its raw RHS expression string. When such a
        # var feeds a TA ctor length, the runtime-reset path expands it so input
        # overrides propagate (``(get_input_int("RSI Length",14) * 2 - 1)``); the
        # ctor-init list still folds to the Pine-default literal via _resolve_known.
        self._derived_input_expr: dict[str, str] = {}
        # The expression a written declaration holds after its last write
        # (``_collect_reassigned_stable_scalars``).
        self._final_values: dict[tuple[int, str], ASTNode] = {}
        # A name for ``timeframe.period`` -> that read, whose version spells it.
        self._timeframe_period_vars: dict[str, MemberAccess] = {}
        # Names of class-scope vars whose value is a bar-invariant scalar —
        # i.e. derived only from inputs, literals, ``timeframe.*`` members,
        # ``math.*`` over stable args, and ternaries/casts/arithmetic over
        # any of those. Such vars are safe to embed in a TA ctor runtime
        # reset expression (they do not depend on per-bar series). Vars
        # referencing series / ta.* results / history subscripts / strategy
        # state are NOT here, so a TA length fed by them is still rejected
        # by the constructor guard.
        self._stable_runtime_vars: set[str] = set()

    def _collect_known_vars(self) -> None:
        """Collect known constant values from the AST for constant propagation."""
        # First, find all variables that are reassigned anywhere in the AST.
        # These cannot be inlined as constants since their value changes at runtime.
        self._writes_by_decl = ValueBindings.writes_by_declaration(self.ctx.ast)
        # Register never-reassigned ``var``/``varip`` scalars with a stable
        # init FIRST — a later derived var (or a UDF body) may reference such a
        # scalar as a stable length component, so it must be classified stable
        # before those exprs are evaluated below.
        self._collect_stable_var_scalars()
        for stmt in self.ctx.ast.body:
            if isinstance(stmt, VarDecl) and (id(stmt), stmt.name) not in self._writes_by_decl:
                self._collect_known_var(stmt)
        # Freeze the names before adding final values for indicator sizing.
        # A later write says nothing about whether an earlier read is missing.
        self._known_declarations = frozenset(self._known_vars)
        # A final value can be stable even when the initializer it replaces
        # was not. Resolve writes after registering the immutable bindings.
        self._collect_reassigned_stable_scalars()

    def _collect_stable_var_scalars(self) -> None:
        """Track top-level ``var``/``varip`` scalars declared exactly once (never
        reassigned) from a stable init expression.

        A ``var`` scalar's one-shot initializer runs once and the value never
        changes across bars, so a never-reassigned ``var`` over a stable init
        (``var int _tfSec = timeframe.in_seconds()``) is a bar-invariant scalar —
        safe to embed in a TA ctor runtime-reset expression. Recording it in
        ``_derived_input_expr`` + ``_stable_runtime_vars`` lets the reset path
        expand the name and lets ``_expr_is_stable`` classify it (the
        ``_stable_runtime_vars`` check precedes the ``_var_names`` rejection).

        A written persistent length never contributes its initializer to
        constant propagation. The chart call reads the current value.

        The exception is ``var v = input.*()`` itself, which is registered like
        the plain binding ``v = input.*()`` (``_collect_known_var``).
        """
        literal_candidates = self._stable_var_literal_candidates()

        for stmt in (self.ctx.ast.body or []):
            if not isinstance(stmt, VarDecl):
                continue
            if not (stmt.is_var or stmt.is_varip):
                continue
            literal_record = literal_candidates.get(stmt.name)
            if self._decl_binding_is_series(id(stmt), stmt.name):
                continue
            if self._writes_by_decl.get((id(stmt), stmt.name)):
                continue
            # A never-reassigned ``var v = input.*()`` holds the input's value
            # on every bar, as ``v = input.*()`` does, so it is registered the
            # same way: an input-backed name read through its input call. The
            # TA runtime reset then keys the input by
            # ``_get_input_title(call, var_name=v)``, the key the member reads
            # it by. Recorded below as a derived expression, the reset re-read
            # the call's own spelling instead: an untitled input under "" and
            # without its keyword arguments, so an override never resized the
            # indicator.
            if self._is_var_input_binding(stmt):
                self._collect_known_var(stmt)
                if stmt.name in self._input_var_to_call:
                    continue
            if stmt.value is None or not self._expr_is_stable(stmt.value):
                continue
            expr_str = self._arith_expr_to_str(stmt.value)
            if expr_str is None:
                continue
            self._derived_input_expr[stmt.name] = expr_str
            self._stable_runtime_vars.add(stmt.name)
            if literal_record is not None:
                self._stable_var_ctor_literals[stmt.name] = literal_record
            # Mark input-backed iff the init references an input, so the reset
            # emits override-aware get_input_*() reads for it.
            if self._refs_input(expr_str):
                self._input_backed_vars.add(stmt.name)

    @staticmethod
    def _is_direct_int_var_literal(node) -> bool:
        """Whether a persistent declaration holds an integer literal."""

        return (
            isinstance(node, VarDecl)
            and (node.is_var or node.is_varip)
            and node.type_hint in (None, "int")
            and isinstance(node.value, NumberLiteral)
            and isinstance(node.value.value, int)
            and not isinstance(node.value.value, bool)
        )

    def _stable_var_literal_has_parse_recovery(self) -> bool:
        """Whether the parser discarded any authored source fragment.

        Recovery intentionally keeps broad corpus transpilation moving, but a
        discarded declaration can hide aliases or override a builtin method.
        Literal admission therefore requires a lossless parse even though all
        existing non-admission codegen paths retain their recovery behavior.
        """

        return bool(
            (self.ctx.ast.annotations or {}).get("parse_recovery_count", 0)
        )

    def _stable_var_literal_candidates(self) -> dict[str, _StableVarCtorLiteral]:
        """Return persistent literal candidates. The caller checks writes."""

        occurrences: dict[str, list[tuple[int, VarDecl]]] = {}
        for index, stmt in enumerate(self.ctx.ast.body or []):
            if self._is_direct_int_var_literal(stmt):
                occurrences.setdefault(stmt.name, []).append((index, stmt))

        unique = {
            name: items[0]
            for name, items in occurrences.items()
            if len(items) == 1
        }
        if not unique:
            return {}

        admitted: dict[str, _StableVarCtorLiteral] = {}
        for name, (index, declaration) in unique.items():
            if (
                self._decl_binding_is_series(id(declaration), name)
                or self._stable_var_literal_has_parse_recovery()
            ):
                continue
            admitted[name] = _StableVarCtorLiteral(
                value=declaration.value.value,
                declaration_id=id(declaration),
                top_level_index=index,
            )
        return admitted

    def _collect_reassigned_stable_scalars(self) -> None:
        """Track class-scope scalars that are reassigned but only along stable
        if/elif paths (see ``test_stable_reassigned_class_scope_length``).

        For each top-level ``v = <init>`` whose name is reassigned, build the
        final value as a nested ternary by folding subsequent top-level
        IfStmts / direct Assignments. If every condition and every assigned
        RHS is stable (and renderable), record the ternary in
        ``_derived_input_expr`` and add ``v`` to ``_stable_runtime_vars`` so
        the TA ctor reset path can expand it. Anything non-stable (a ta.*
        result, a bar field, a series var) leaves the var untracked, so the
        ctor guard still rejects it loudly.

        ``_final_values`` keeps the same selection as an expression, with no
        question about its parts: a length that a script function makes has no
        text, and the plan of a call asks for itself whether the value is
        fixed before the first bar.
        """
        body = self.ctx.ast.body or []
        # Pre-resolve each reassigned var's initial VarDecl.
        inits = []
        for stmt in body:
            if (isinstance(stmt, VarDecl) and (id(stmt), stmt.name) in self._writes_by_decl
                    and id(stmt) not in self.ctx.primitive_block_shadow_types
                    and not stmt.is_var and not stmt.is_varip):
                inits.append(stmt)
        if not inits:
            return

        def _spelling(held: bool = False):
            """How a value spells the names it reads. A name whose value a
            line below that read changes is not spelled: the value that it
            holds here stands in its place, written out once (``held``: the
            spelling inside such a value)."""
            def spell_read(read: Identifier) -> str | None:
                binding = ValueBindings.declaration_of(read)
                if binding is None or binding[0] not in self._direct_program_var_decl_nodes:
                    return None
                if (binding not in self._writes_by_decl
                        or self._final_value_read(read, binding) is not None):
                    return read.name if self._expr_is_stable(read) else None
                if held:
                    return None
                value, inner = self._value_held_at(read, binding), _spelling(held=True)
                if not self._expr_is_stable(value, _spell_read=inner):
                    return None
                return self._arith_operand_to_str(value, _spell_read=inner)

            return spell_read

        def _fold_expr(node) -> str | None:
            spell_read = _spelling()
            if not self._expr_is_stable(node, _spell_read=spell_read):
                return None
            return self._arith_expr_to_str(node, _spell_read=spell_read)

        def _written(value):
            """A value's text and its node. A block's selection has neither."""
            if isinstance(value, (IfStmt, SwitchStmt)):
                return None, None
            return _fold_expr(value), value

        def _value_after(stmts, text: str | None, node):
            """Fold a statement list into the final value of the target var,
            given the ``text`` and the ``node`` of the value on entry. One
            non-stable or unrenderable condition / assignment takes the text
            from the whole fold."""
            nonlocal stable
            for s in stmts or []:
                if isinstance(s, Assignment) and isinstance(s.target, Identifier):
                    # A compound assignment stays unmodeled — not a stable fold.
                    if id(s) not in writes or s.op != ":=":
                        continue
                    text, node = _written(s.value)
                    stable = stable and text is not None
                    modeled.add(id(s))
                elif isinstance(s, IfStmt):
                    # Only model IfStmts that actually reassign the target var;
                    # an unrelated IfStmt (e.g. entry/exit logic with a series
                    # condition) must NOT abort the fold — the var simply keeps
                    # its current value through it.
                    if not any(id(child) in writes for child, _ in iter_ast_nodes(s)):
                        continue
                    cond = _fold_expr(s.condition)
                    then_text, then_node = _value_after(s.body, text, node)
                    else_text, else_node = _value_after(s.else_body, text, node)
                    if None in (cond, then_text, else_text):
                        text, stable = None, False
                    else:
                        text = f"({cond} ? {then_text} : {else_text})"
                    node = (None if then_node is None or else_node is None else Ternary(
                        condition=s.condition, true_val=then_node, false_val=else_node, loc=s.loc))
            return text, node

        for decl in inits:
            if self._budget is not None:
                self._budget.check(decl.loc, Phase.CODEGEN)
            target_name = decl.name
            writes = self._writes_by_decl[(id(decl), target_name)]
            modeled: set[int] = set()
            stable = True
            # An unconditional assignment can replace an unknown initial value.
            # A path that still needs it must prove it like any other read.
            final, node = _value_after(body, *_written(decl.value))
            # Never publish a partial fold: a selection in a value, loop or
            # switch can write this declaration even if this model cannot.
            if modeled != writes:
                continue
            if node is not None:
                self._final_values[(id(decl), target_name)] = node
            if final is None or not stable:
                continue
            # Fold to a compile-time literal when possible (so the ctor-init
            # list can use it directly); otherwise record the raw expression
            # for the runtime reset path to expand.
            folded = self._resolve_known_through_inputs(final)
            if self._is_compile_time_value(folded):
                try:
                    num = float(folded)
                    self._known_vars[target_name] = (
                        int(num) if num == int(num) else num
                    )
                except ValueError:
                    pass
            self._derived_input_expr[target_name] = final
            self._stable_runtime_vars.add(target_name)
            # Mark input-backed iff the expression references an input so the
            # override-aware get_input_*() reads are emitted on the reset path.
            if self._refs_input(final):
                self._input_backed_vars.add(target_name)

    # ``math.*`` members that are pure functions over their (stable) args, or
    # stable constants. Anything outside this set is treated as non-stable:
    # ``math.random``, and ``math.sum``, whose window fills bar by bar
    # whatever it adds up. Used by ``_expr_is_stable``.
    _MATH_STABLE_MEMBERS: frozenset[str] = frozenset({
        "pi", "e", "phi", "rphi",
        "abs", "max", "min", "round", "floor", "ceil",
        "sqrt", "log", "log10", "exp", "pow",
        "sin", "cos", "tan", "asin", "acos", "atan", "sign",
        "avg", "to_precision", "round_to_mintick",
    })

    # ``timeframe.*`` members that are constant for the lifetime of a run —
    # they reflect the script's resolution, not a per-bar value.
    _TF_STABLE_MEMBERS: frozenset[str] = frozenset({
        "period", "main_period", "multiplier",
        "isintraday", "isminutes", "isdaily", "isweekly",
        "ismonthly", "isdwm", "isseconds", "in_seconds", "isticks",
    })

    def _get_udf_def(self, name: str):
        """Return the top-level single-name ``FuncDef`` for ``name`` (or None).

        Built lazily and cached. UDT ``MethodDef``s are intentionally excluded —
        only a free function can appear as a bare-name TA length call.
        """
        cache = getattr(self, "_udf_def_cache", None)
        if cache is None:
            cache = {}
            for stmt in (self.ctx.ast.body or []):
                if isinstance(stmt, FuncDef):
                    # Last definition wins; a name map is all the length path needs.
                    cache[stmt.name] = stmt
            self._udf_def_cache = cache
        return cache.get(name)

    def _expr_is_stable(self, node, *, _spell_read=None) -> bool:
        """True iff ``node``'s value is a bar-invariant scalar with a text of its own.

        A stable expression depends only on: literals, ``input.*`` values,
        previously-tracked stable runtime vars, known compile-time consts,
        ``timeframe.*`` members (constant per run), ``syminfo.*`` (constant
        per instrument), and ``math.*`` functions/consts over stable
        sub-expressions, combined with arithmetic / comparison / logical
        ops, ternaries, and the ``int/float/bool/string`` casts. A script
        function counts only where its result is a constant; what it gives
        for other fixed values is read when the run is set up.

        Returns False for any node that references a per-bar value: bar
        fields (close/open/...), series vars, history subscripts, ``ta.*``
        results, strategy.* state, or any unrecognised construct.
        The conservative False keeps the TA-ctor guard intact for genuinely
        dynamic lengths. The reassignment fold supplies ``_spell_read`` so
        its stability check and renderer agree on each lexical read.
        """
        if node is None:
            return False
        if isinstance(node, (NumberLiteral, StringLiteral, BoolLiteral)):
            return True
        if isinstance(node, NaLiteral):
            return True
        if isinstance(node, Identifier):
            if _spell_read is not None:
                return _spell_read(node) is not None
            name = node.name
            if self._known_var_is_lexically_shadowed(name):
                return False
            if (name in self._known_vars
                    and not self._known_var_is_lexically_shadowed(name)):
                return True
            if name in self._stable_runtime_vars:
                return True
            if name in self._input_backed_vars:
                return True
            if name in self.ctx.series_vars:
                return False
            if name in self._var_names:
                # var/varip persistent state — mutable across bars.
                return False
            if name in BAR_FIELDS or name in BAR_BUILTINS:
                return False
            # Unrecognised bare identifier: be conservative so we never
            # silently allow an undeclared / dynamic length through.
            return False
        if isinstance(node, MemberAccess):
            if isinstance(node.object, Identifier):
                ns = ValueBindings.namespace_name(node.object)
                if ns == "timeframe":
                    return node.member in self._TF_STABLE_MEMBERS
                if ns == "math":
                    return node.member in self._MATH_STABLE_MEMBERS
                if ns == "syminfo":
                    # syminfo.* (mintick, pointvalue, tickerid, ...) is
                    # constant for the run — safe as a stable scalar.
                    return True
            # bar.* / request.* / any other member access reads per-bar or
            # dynamic state.
            return False
        if isinstance(node, Subscript):
            # History read (``close[1]``) or indexed access — per-bar.
            return False

        if isinstance(node, Ternary):
            return (
                self._expr_is_stable(node.condition, _spell_read=_spell_read)
                and self._expr_is_stable(node.true_val, _spell_read=_spell_read)
                and self._expr_is_stable(node.false_val, _spell_read=_spell_read)
            )
        if isinstance(node, BinOp):
            return (
                self._expr_is_stable(node.left, _spell_read=_spell_read)
                and self._expr_is_stable(node.right, _spell_read=_spell_read)
            )
        if isinstance(node, UnaryOp):
            return self._expr_is_stable(node.operand, _spell_read=_spell_read)
        if isinstance(node, FuncCall):
            func_name, namespace = self._resolve_callee(node.callee)
            if _spell_read is not None:
                if (isinstance(node.callee, MemberAccess)
                        and isinstance(node.callee.object, Identifier)
                        and ValueBindings.has_value_binding(node.callee.object)):
                    return False
                if self._is_input_call(node):
                    return self._is_stable_inline_input(node)
                # Unbound keywords are not rendered.
                if node.kwargs:
                    return False
            if namespace == "ta":
                return False
            if namespace == "math":
                if func_name not in self._MATH_STABLE_MEMBERS:
                    return False
                return all(self._expr_is_stable(a, _spell_read=_spell_read)
                           for a in node.args)
            if namespace == "timeframe":
                # ``timeframe.in_seconds()`` (and any other function-form
                # timeframe member) is a stable per-run scalar — it reflects
                # the script's resolution, not a per-bar value.
                if func_name not in self._TF_STABLE_MEMBERS:
                    return False
                return all(self._expr_is_stable(a, _spell_read=_spell_read)
                           for a in node.args)
            if namespace == "input":
                return True
            # The generic ``input(...)`` is the leaf an inline TA length
            # already admits (``_is_stable_inline_input``: not the source
            # overload ``input(close)``, a constant defval); it used to fall to
            # the user-function branch below and read as a series.
            if namespace is None and func_name == "input":
                return self._is_stable_inline_input(node)
            if namespace is None and func_name in ("int", "float", "bool", "string"):
                return all(self._expr_is_stable(a, _spell_read=_spell_read)
                           for a in node.args)
            if (namespace is None and func_name is not None
                    and self._get_udf_def(func_name) is not None):
                return self._constant_call_number(node) is not None
            # Any other call (str.*, array.*, ...) — series by default; the
            # conservative answer keeps the guard honest.
            return False
        return False

    # AST node kinds whose serialized form is self-delimiting (a literal, a
    # name, a member read, or a ``name(...)`` call). Non-atomic kinds (BinOp /
    # UnaryOp / Ternary) MUST be parenthesized when they appear as an operand,
    # otherwise re-parsing the flattened infix string silently reassociates the
    # tree: Pine grouping ``(a - b) / (c - d)`` degrades to ``a - b / c - d``
    # under C++ precedence. See ``_runtime_ctor_arg_for_reset`` (the string is
    # re-parsed and lowered through the expression visitor).
    _ATOMIC_ARITH_NODES = (
        NumberLiteral, StringLiteral, BoolLiteral, Identifier, MemberAccess, FuncCall,
    )

    # Set while a message quotes an expression (``_quote``).
    _quoting = False

    def _quote(self, node) -> str | None:
        """``node`` for a message: ``_arith_expr_to_str`` with every operation
        as the script wrote it, not as it is worked out (``left_grouping``)."""
        self._quoting = True
        try:
            return self._arith_expr_to_str(node)
        finally:
            self._quoting = False

    def _arith_operand_to_str(self, node, *, _spell_read=None) -> str | None:
        """Serialize ``node`` for use as an operand: parenthesize it unless its
        serialized form is already self-delimiting, so grouping survives a
        round-trip through the parser."""
        s = self._arith_expr_to_str(node, _spell_read=_spell_read)
        if s is None:
            return None
        if isinstance(node, self._ATOMIC_ARITH_NODES):
            return s
        return f"({s})"

    def _arith_expr_to_str(self, node, *, _spell_read=None) -> str | None:
        """Render a numeric arithmetic-over-identifiers expression to a string
        that re-parses to the SAME tree (grouping preserved via
        ``_arith_operand_to_str``). Returns None for any node shape we don't
        fold (series subscripts, etc.) so the caller leaves the var untracked.
        """
        if isinstance(node, NumberLiteral):
            v = node.value
            if isinstance(v, float) and v == int(v):
                return str(int(v))
            return str(v)
        if isinstance(node, StringLiteral):
            # ``len = mode == "Fast" ? 8 : 21``: a length chosen by comparing
            # an input.string with its options.
            return pine_string_literal(node.value)
        if _spell_read is not None and isinstance(node, BoolLiteral):
            return "true" if node.value else "false"
        if isinstance(node, Identifier):
            return node.name if _spell_read is None else _spell_read(node)
        if isinstance(node, MemberAccess) and isinstance(node.object, Identifier):
            return unit_period_source(node) or f"{node.object.name}.{node.member}"
        if isinstance(node, BinOp):
            operands = chain_operands(as_written(node) if self._quoting else node)
            texts = [
                self._arith_operand_to_str(operand, _spell_read=_spell_read)
                for _op, operand in operands]
            if None in texts:
                return None
            return texts[0] + "".join(
                f" {op} {text}" for (op, _), text in zip(operands[1:], texts[1:]))
        if isinstance(node, UnaryOp):
            o = self._arith_operand_to_str(node.operand, _spell_read=_spell_read)
            if o is None:
                return None
            return f"{node.op} {o}" if node.op == "not" else f"{node.op}{o}"
        if isinstance(node, Ternary):
            c = self._arith_operand_to_str(node.condition, _spell_read=_spell_read)
            t = self._arith_operand_to_str(node.true_val, _spell_read=_spell_read)
            f = self._arith_operand_to_str(node.false_val, _spell_read=_spell_read)
            if c is None or t is None or f is None:
                return None
            return f"{c} ? {t} : {f}"
        if isinstance(node, FuncCall):
            # Namespaced calls (math.*/timeframe.*) and the casts take the
            # ordinary ``callee(args)`` rendering below.
            # An inline input call is spelled in full (title, keyword args):
            # the reset re-parses it and keys the override by that title. An
            # untitled call a declaration names carries that name as title=.
            if self._is_stable_inline_input(node):
                return spell_input_call(node, title=self._input_spelling_title(node))
            fn, ns = self._resolve_callee(node.callee)
            if ns == "math" and fn == "round":
                # Prove both operands while reads still have their lexical
                # bindings. The constructor string only retains their names.
                literal = self._constant_round_literal(node)
                if literal is not None:
                    return literal
            if ns is None and fn is not None and self._get_udf_def(fn) is not None:
                # The text of a script function is written nowhere else: only
                # a constant result can stand in the call's place.
                return self._constant_call_number(node)
            # A callable label is not a variable read.
            callee = self._arith_expr_to_str(node.callee)
            if callee is None:
                return None
            parts = []
            for a in node.args:
                s = self._arith_expr_to_str(a, _spell_read=_spell_read)
                if s is None:
                    return None
                parts.append(s)
            return f"{callee}({', '.join(parts)})"
        return None

    def _is_var_input_binding(self, node: VarDecl) -> bool:
        """``var v = input.*()``: a ``var`` bound straight to an input call."""
        return (node.is_var and not node.is_varip
                and isinstance(node.value, FuncCall)
                and self._is_input_call(node.value))

    def _collect_known_var(self, node: VarDecl) -> None:
        """Extract known constant value from a VarDecl."""
        # Don't inline series variables — their values change over time
        if self._decl_binding_is_series(id(node), node.name):
            return
        # Don't inline var/varip variables — they're mutable state that persists
        # across bars and can be reassigned with := (callers pass never-
        # reassigned names only, so ``var v = input.*()`` is the plain binding).
        if (node.is_var or node.is_varip) and not self._is_var_input_binding(node):
            return
        if isinstance(node.value, NumberLiteral):
            self._known_vars[node.name] = node.value.value
        elif isinstance(node.value, BoolLiteral):
            self._known_vars[node.name] = node.value.value
        elif isinstance(node.value, StringLiteral):
            self._known_vars[node.name] = node.value.value
        elif isinstance(node.value, Identifier):
            if node.value.name in self._known_vars:
                self._known_vars[node.name] = self._known_vars[node.value.name]
                if node.value.name in self._input_backed_vars:
                    self._input_backed_vars.add(node.name)
                    if node.value.name in self._input_var_to_call:
                        self._input_var_to_call[node.name] = self._input_var_to_call[node.value.name]
            # A plain alias of a derived stable scalar (``emaLen = calcEmaLen``
            # over ``calcEmaLen = swingLen * emaRatio``) holds that scalar on
            # every bar. Recorded as a derived expression of the name it
            # copies, the TA runtime reset re-expands it to the inputs'
            # getter reads; unrecorded, the reset spelled the alias's own
            # member, which the body has not assigned yet on the first bar
            # (0: ``ta.ema(close, emaLen)`` ran as an EMA of length 0).
            src = node.value.name
            if (src in self._derived_input_expr
                    and src not in self._input_var_to_call
                    and self._expr_is_stable(node.value)):
                self._derived_input_expr[node.name] = src
                self._stable_runtime_vars.add(node.name)
                if src in self._input_backed_vars:
                    self._input_backed_vars.add(node.name)
            if node.value.name in self._timeframe_period_vars:
                self._timeframe_period_vars[node.name] = (
                    self._timeframe_period_vars[node.value.name])
        elif (isinstance(node.value, MemberAccess)
              and ValueBindings.namespace_name(node.value.object) == "timeframe"
              and node.value.member == "period"):
            self._timeframe_period_vars[node.name] = node.value
        # Input calls: extract default value
        elif isinstance(node.value, FuncCall) and self._is_input_call(node.value):
            stored, default = self._input_default_value(node.value)
            if stored:
                self._known_vars[node.name] = default
                self._input_backed_vars.add(node.name)
                self._input_var_to_call[node.name] = node.value
        # Class-scope arithmetic / ternaries / casts over known, input-backed,
        # timeframe.*, or math.* operands
        # (``wilderLen = rsiLen * 2 - 1``, ``fastPeriod = isM5 ? ... : ...``,
        # ``filterLen = math.max(1, int(math.round(2 / a)))``).
        # Without this branch the derived name is untracked, the TA ctor arg
        # never folds, and the runtime-reset path silently degenerates to a
        # period of 1. We (a) fold to a literal for the ctor-init list when
        # possible and (b) record the raw expression so the reset path can
        # re-expand any input-backed operand to its get_input_*() runtime read
        # and render timeframe.* / math.* fragments to valid C++.
        #
        # The ``_expr_is_stable`` gate is what separates a faithful stable
        # scalar (inputs + constants + timeframe + math) from a series-derived
        # value: a length that depends on a ta.* result, a history subscript,
        # or a bar field stays untracked and is therefore rejected by the TA
        # ctor guard — preserving the guardrail for genuine dynamic lengths.
        elif isinstance(node.value, (BinOp, UnaryOp, FuncCall, Ternary)):
            expr_str = self._arith_expr_to_str(node.value)
            if expr_str is not None and self._expr_is_stable(node.value):
                reads, namespaces = self._ctor_dependencies(self._parse_ctor_expr(expr_str))
                refs_input = "input" in namespaces or any(
                    read.name in self._input_backed_vars for read in reads)
                refs_derived = any(read.name in self._derived_input_expr for read in reads)
                # The stability classifier already proved this expression is a
                # bar-invariant scalar (inputs / constants / timeframe.* /
                # math.* / syminfo.* only). Track it unconditionally so later
                # stable exprs (and the TA reset path) can reference / expand
                # it — e.g. ``pi = math.asin(1) * 2`` feeds ``beta`` feeds
                # ``alpha`` feeds a function-local ``filterLen``.
                folded = self._resolve_known_through_inputs(expr_str)
                if self._is_compile_time_value(folded):
                    try:
                        num = float(folded)
                        self._known_vars[node.name] = (
                            int(num) if num == int(num) else num
                        )
                    except ValueError:
                        pass
                # Record the raw expression so the runtime-reset path can
                # re-expand operands. Always record for stable derived exprs
                # (even pure-math / pure-timeframe ones with no input) so the
                # reset can render them.
                self._derived_input_expr[node.name] = expr_str
                self._stable_runtime_vars.add(node.name)
                # Mark input-backed so use-sites are not inlined and the
                # override-aware get_input_*() reads are emitted on the reset
                # path. Pure-math / pure-timeframe exprs (no input) stay out
                # of this set, which is fine — they have no override to honor.
                if refs_input or refs_derived:
                    self._input_backed_vars.add(node.name)

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def _codegen_warning(self, node: ASTNode | None, message: str,
                         hint: str | None = None) -> None:
        """Record a warning on ``ctx.diagnostics``, the list ``transpile_full``
        returns beside the C++ (after the support checker's)."""
        from ..analyzer.callable_history_names import authored_callable_text

        loc = node.loc if node is not None else None
        if loc is None:
            loc = SourceLocation(file=self.ctx.filename, line=1, col=1, end_col=1)
        self.ctx.diagnostics.append(Diagnostic(
            level=Level.WARNING, phase=Phase.CODEGEN, location=loc,
            message=authored_callable_text(self.ctx.ast, message),
            hint=authored_callable_text(self.ctx.ast, hint)))

    def _codegen_error(self, node: ASTNode | None, message: str, hint: str | None = None) -> None:
        raise CompileError([self._codegen_error_diagnostic(node, message, hint)])

    def _codegen_error_diagnostic(self, node: ASTNode | None, message: str,
                                  hint: str | None = None) -> Diagnostic:
        from ..analyzer.callable_history_names import authored_callable_text

        loc = node.loc if node is not None else None
        if loc is None:
            loc = SourceLocation(file=self.ctx.filename, line=1, col=1, end_col=1)
        return Diagnostic(
            level=Level.ERROR,
            phase=Phase.CODEGEN,
            location=loc,
            message=authored_callable_text(self.ctx.ast, message),
            hint=authored_callable_text(self.ctx.ast, hint),
        )

    def _ta_return_type(self, site: TACallSite) -> str:
        if getattr(site, "returns_tuple", False):
            return TA_TUPLE_RESULT_TYPES.get(
                self._ta_name_from_site(site), f"{site.class_name}Result"
            )
        if site.class_name in ("ta::Crossover", "ta::Crossunder", "ta::Cross"):
            return "bool"
        return "double"

    def _prescan_strategy_series(self) -> None:
        """Pre-scan AST to find strategy.* variables used with history operator."""
        for node, _ in iter_ast_nodes(self.ctx.ast):
            if isinstance(node, Subscript) and isinstance(node.object, MemberAccess):
                if ValueBindings.namespace_name(node.object.object) == "strategy":
                    self._register_strategy_series(node.object)

    def _prepare_trace_history(self) -> None:
        """Register strategy buffers and refuse builtins with no history
        lowering before a trace can index their current C++ scalar."""
        self._trace_shadowed_series: set[str] = set()
        for pragma in self.ctx.pf_trace_pragmas or ():
            for node, _ in iter_ast_nodes(pragma.expr_node):
                if not isinstance(node, Subscript):
                    continue
                receiver = node.object
                parts = []
                while isinstance(receiver, MemberAccess):
                    parts.append(receiver.member)
                    receiver = receiver.object
                if isinstance(receiver, NaLiteral):
                    name = "na"
                elif isinstance(receiver, Identifier):
                    root = receiver.name
                    if not parts and root in BUILTIN_VARS:
                        # A global declaration can shadow a scalar builtin.
                        if self.ctx.identifier_decl_bindings.get(id(receiver)):
                            if not self._reads_builtin_variable(receiver):
                                self._trace_shadowed_series.add(root)
                            continue
                        if (root in self.ctx.series_bar_fields
                                or root in BAR_BUILTINS and root in self.ctx.series_vars):
                            continue
                    elif (root not in _BUILTIN_NAMESPACE_NAMES
                          or root in self._ordinary_global_binding_names
                          or root in self._var_names):
                        continue
                    elif self._is_session_flag(node.object):
                        continue  # _prescan_session_history includes traces
                    elif root == "strategy" and len(parts) == 1:
                        pine_type = sigs.get_variable_type(root, parts[0])
                        if pine_type not in (PineType.BOOL, PineType.STRING):
                            # Share the sampler.
                            self._register_strategy_series(node.object)
                            continue
                    name = ".".join([root, *reversed(parts)])
                else:
                    continue
                message, hint = render_diagnostic("PF-E5099", {"name": name})
                self._codegen_error(node, message, hint=hint)

    def _func_cpp_base_name(self, fname: str) -> str:
        """Return the actual emitted C++ base name for a UDF or UDT method."""
        fi = self._func_info_map.get(fname)
        if fi is not None and getattr(fi, "is_udt_method", False):
            return self._emit_udt_method_cpp_name(fi)
        return self._func_safe_name(fname)

    def _func_variant_name(self, fname: str, cs_idx: int) -> str:
        """Resolve a callable clone once for emission, dispatch and history."""
        name = self._generated_class_name(
            ("function-clone", fname, cs_idx),
            f"{self._func_cpp_base_name(fname)}_cs{cs_idx}",
        )
        self._func_variant_callsite[(fname, name)] = cs_idx
        return name

    def _inline_history_contexts_for_owner(self, owner: str | None) -> list[str | None]:
        """Return every method-emission context that owns one source AST site.

        ``None`` denotes top-level/on_bar or a function emitted exactly once.
        Stateful UDF clones and fresh nested-helper instances use the same names
        assigned to ``_current_instance_name`` by ``_emit_func_def`` so lookup
        while visiting a body is deterministic and cannot collapse call sites.
        """
        if owner is None:
            return [None]
        if owner in self._dead_func_names:
            return []

        total_cs = self.ctx.func_call_site_counts.get(owner, 0)
        cloned = (
            owner in self.ctx.func_ta_ranges
            or owner in self.ctx.func_series_vars
            or owner in self.ctx.func_var_members
            or owner in self.ctx.func_security_clone_only
        ) and total_cs > 0
        if cloned:
            contexts: list[str | None] = [
                self._func_variant_name(owner, idx)
                for idx in range(total_cs)
            ]
        else:
            contexts = [None]

        for inst in self._fresh_instances:
            if inst["fname"] == owner and inst["name"] not in contexts:
                contexts.append(inst["name"])
        return contexts

    def _prepare_inline_history_members(self) -> None:
        """Pre-register every generated temporary-Series class member.

        Member declarations and the declaration-derived rollback aggregate are
        emitted before function/on_bar bodies.  A source-order AST pass therefore
        reserves stable names up front.  The key includes an emitted UDF context
        because the same body AST is rendered once per stateful call-site clone.
        """
        self._inline_history_members = []
        self._inline_history_member_by_key = {}
        self._inline_history_bar_members: dict[str, str] = {}
        # The function each marked read stands in, None for the script's scope.
        self._marked_call_owners: dict[int, str | None] = {}
        # session.* flags a function reads at an offset (owner -> flags) and
        # the owner of each such read: one Series per flag and emitted call
        # site, pushed at the function's entry (emit_top.py).
        self._session_call_flags: dict[str, set[str]] = {}
        self._session_call_owner: dict[int, str] = {}
        counters = {kind: 0 for kind in INLINE_HISTORY_KINDS}
        # A per-call session Series is numbered past a script name spelled
        # like one; the older kinds keep their numbering.
        authored_names = set(getattr(self, "_safe_name_occupied", ()))

        def walk_nodes(value):
            """Yield AST nodes in stable field order, including tuple elements.

            NamingHelper._walk_ast leaves the annotations out, which hold the
            defaults of parameters.  Member pre-registration must
            be exhaustive because a missed node becomes an undeclared C++
            member, so use the dataclass field graph directly here.
            """
            if isinstance(value, ASTNode):
                yield value
                for child in vars(value).values():
                    yield from walk_nodes(child)
                return
            if isinstance(value, (list, tuple)):
                for child in value:
                    yield from walk_nodes(child)
                return
            if isinstance(value, dict):
                for child in value.values():
                    yield from walk_nodes(child)
                return
            if isinstance(value, TypeField) and value.default is not None:
                yield from walk_nodes(value.default)

        owner_by_node: dict[int, str] = {}
        methods: dict[str, list] = {}
        for fi in self.ctx.func_infos:
            if fi.node is None:
                continue
            for child in walk_nodes(fi.node):
                owner_by_node[id(child)] = fi.name
            if getattr(fi, "is_udt_method", False):
                methods.setdefault(fi.name.rpartition(".")[2], []).append(fi)
        for stmt in self.ctx.ast.body:
            if REQUESTED_LINE_ANNOTATION in (stmt.annotations or {}):
                # It is the script's line. The request that it was written for still
                # names what it works out, in the function that makes the request.
                for child, _depth in iter_ast_nodes(stmt):
                    owner_by_node.pop(id(child), None)

        def hand_over(arg, parameter: str) -> None:
            """``parameter`` can read the past of ``arg``'s own series."""
            if isinstance(arg, Identifier):
                self._handed_series.add((arg.name, parameter))

        self._handed_series.clear()

        # A history parameter holding a user-defined object or a drawing keeps
        # the references its calls passed (``_series_param_element_cpp_type``).
        handle_cpp_types = {
            *DRAWING_TYPE_TO_CPP.values(),
            *self._udt_names_by_cpp_type,
        }

        def register_one(
            kind: str,
            source_key: tuple,
            cpp_type: str,
            context: str | None,
            parameter: str | None = None,
        ) -> None:
            if (cpp_type not in ("double", "int", "int64_t", "bool", "std::string")
                    and cpp_type not in handle_cpp_types):
                cpp_type = "double"
            key = (kind, *source_key, context)
            if key in self._inline_history_member_by_key:
                return
            counters[kind] += 1
            member_name = f"_{kind}_{counters[kind]}"
            while kind == "session_call" and member_name in authored_names:
                counters[kind] += 1
                member_name = f"_{kind}_{counters[kind]}"
            self._inline_history_member_by_key[key] = member_name
            if kind == "hist_call":
                self._inline_history_bar_members[member_name] = (
                    self._allocate_generated_cpp_name(
                        f"_pf_hist_bar{member_name}", authored_names
                    )
                )
            self._inline_history_members.append({
                "kind": kind,
                "member_name": member_name,
                "cpp_type": cpp_type,
                "context": context,
                # The name or the read its history is asked for by.
                "series": parameter or source_key[-1],
            })

        def register(kind: str, source_key: tuple, cpp_type: str,
                     owner: str | None) -> None:
            for context in self._inline_history_contexts_for_owner(owner):
                register_one(kind, source_key, cpp_type, context)

        def owner_cs_for_context(
            owner: str | None, context: str | None
        ) -> int | None:
            if owner is None or context is None:
                return None
            return self._func_variant_callsite.get((owner, context))

        def target_cs_for_context(
            fi,
            call: FuncCall,
            owner: str | None,
            context: str | None,
        ) -> int | None:
            dispatch = self._instance_dispatch.get((context, id(call)))
            if dispatch is not None:
                return self._func_variant_callsite[fi.name, dispatch]
            owner_cs = owner_cs_for_context(owner, context)
            cs_info = self.ctx.func_call_cs_map.get(id(call))
            count = self.ctx.func_call_site_counts.get(fi.name, 0)
            if owner_cs is not None and (
                cs_info is not None or count > 1
            ):
                return owner_cs
            if cs_info is not None and cs_info[0] == fi.name:
                return cs_info[1]
            return None

        def actual_args_for(call: FuncCall, params: list[str], method_info=None) -> list:
            if method_info is not None:
                return list(
                    self._bind_typed_method_args(method_info, call).args_by_param
                )
            if isinstance(call.callee, Identifier):
                defaulted = self._user_call_args_with_defaults(
                    call.callee.name, call
                )
                if defaulted is not None:
                    return defaulted
            if call.kwargs:
                return _merge_kwargs(call.args, call.kwargs, params, lambda arg: arg)
            return list(call.args)

        def owner_lexical_specs(owner: str | None) -> dict[str, TypeSpec | None]:
            """Recover callable parameter types after analyzer scopes exit."""
            if owner is None:
                return {}
            info = self._func_info_map.get(owner)
            if info is None or info.node is None:
                return {}
            specs = list(getattr(info, "param_type_specs", ()) or ())
            lexical = {
                name: specs[index] if index < len(specs) else None
                for index, name in enumerate(info.node.params)
            }
            if (
                getattr(info, "is_udt_method", False)
                and info.node.params
                and info.udt_type_name
            ):
                receiver_spec = specs[0] if specs else None
                if receiver_spec is None:
                    receiver_spec = self._type_spec_from_hint_name(
                        info.udt_type_name
                    )
                lexical[info.node.params[0]] = receiver_spec
            lexical.update(self._func_collection_types.get(owner, {}))
            return lexical

        def owner_typed(owner: str | None, compute):
            """``compute()`` with the owner's parameter types bound, as the
            emitter binds them: a history read of a typed parameter's field
            (``f(Outer p) => p.inner[1]``) types its Series by the field. A
            parameter without a type is not among them."""
            previous = self.__dict__.get("_current_func_param_specs")
            self._current_func_param_specs = {
                name: spec for name, spec in owner_lexical_specs(owner).items()
                if spec is not None}
            try:
                return compute()
            finally:
                if previous is None:
                    self.__dict__.pop("_current_func_param_specs", None)
                else:
                    self._current_func_param_specs = previous

        def history_cpp_type(expr, owner: str | None) -> str:
            """``_history_value_cpp_type`` of ``expr``, a reference's handle
            resolved with the owner's parameters bound; any other value keeps
            the inference every earlier build registered."""
            return (owner_typed(owner, lambda: self._reference_cpp_type(expr))
                    or self._infer_type(expr))

        def type_in_copy(expr, owner: str | None, context: str | None) -> str:
            """The type that ``expr`` has where one copy of ``owner`` is
            written: a parameter without a type has the kind of its call."""
            info = self._func_info_map.get(owner or "")
            site = owner_cs_for_context(owner, context)
            inside = ({} if info is None or info.node is None else
                      self._types_in_copy(info, site, self._copy_param_specs(context)))
            inside |= {"_current_instance_name": context, "_active_call_site_idx": site}
            saved = {name: self.__dict__[name] for name in inside if name in self.__dict__}
            self.__dict__.update(inside)
            try:
                return self._infer_type(expr)
            finally:
                for name in inside:
                    del self.__dict__[name]
                self.__dict__.update(saved)

        def register_past(node: Subscript, owner: str | None) -> None:
            """The past of ``node.object``, once for each copy of its function.
            It holds the kind of value that is written to it there."""
            planned = history_cpp_type(node.object, owner)
            kinds = ("int", "int64_t", "double", "bool", "std::string")
            for context in self._inline_history_contexts_for_owner(owner):
                own = type_in_copy(node.object, owner, context) if planned in kinds else None
                # The past of a call is read as what the call gives there. Every
                # other one is read as planned, and a wide number has room for a
                # narrow one.
                if own not in kinds or (not isinstance(node.object, FuncCall)
                                        and planned in kinds[kinds.index(own):3]):
                    own = planned
                register_one("hist_call", (id(node),), own, context)

        def plain_udf_info(call: FuncCall):
            if not isinstance(call.callee, Identifier):
                return None
            candidate = self._func_info_map.get(call.callee.name)
            if (
                candidate is None
                or candidate.node is None
                or getattr(candidate, "is_udt_method", False)
            ):
                return None
            return candidate

        # Requested-context UDF expressions are lowered independently by
        # security.py.  Classify their otherwise-emitted helper variants so
        # this chart-clocked factor neither allocates unused buffers for them
        # nor changes the legacy bodies that remain in generated C++.
        requested_node_ids: set[int] = set()
        for security_call in self._security_calls:
            expression = security_call.get("expr_node")
            if expression is None:
                continue
            requested_node_ids.update(
                id(child) for child in walk_nodes(expression)
            )
        self._requested_context_inline_node_ids = requested_node_ids
        self._prepare_chart_copies()
        # The session.* reads a function body emits, outside its own
        # request.security expressions (session_reads.py); a callable that
        # cannot keep its call sites apart, or that this analysis did not
        # clone, gets no per-call Series (a read it emits is refused, or asks
        # for the clones).
        no_call_history = (
            set(getattr(self.ctx, "session_history_unsafe", None) or {})
            | set(getattr(self.ctx, "session_uncloned", None) or ())
        )
        emitted_function_reads = {
            id(read)
            for fi in self.ctx.func_infos if fi.node is not None
            for read in emitted_session_reads(fi.node, requested_node_ids)
        }

        def emitted_context_for_call(
            fi,
            call: FuncCall,
            owner: str | None,
            owner_context: str | None,
        ) -> str | None:
            dispatch = self._instance_dispatch.get(
                (owner_context, id(call))
            )
            if dispatch is not None:
                return dispatch
            target_cs = target_cs_for_context(
                fi, call, owner, owner_context
            )
            if target_cs is not None:
                return self._func_variant_name(fi.name, target_cs)
            return None

        requested_roots: set[tuple[str, str | None]] = set()
        chart_roots: set[tuple[str, str | None]] = set()
        context_edges: dict[
            tuple[str, str | None], set[tuple[str, str | None]]
        ] = {}
        for call in (
            candidate
            for candidate in walk_nodes(self.ctx.ast)
            if isinstance(candidate, FuncCall)
        ):
            fi = plain_udf_info(call)
            if fi is None:
                continue
            owner = owner_by_node.get(id(call))
            if id(call) in requested_node_ids:
                owner_contexts = (
                    [None]
                    if owner is None
                    else self._inline_history_contexts_for_owner(owner)
                )
                for owner_context in owner_contexts:
                    requested_roots.add((
                        fi.name,
                        emitted_context_for_call(
                            fi, call, owner, owner_context
                        ),
                    ))
                continue
            if owner is None:
                target = (
                    fi.name,
                    emitted_context_for_call(fi, call, None, None),
                )
                chart_roots.add(target)
                continue
            for owner_context in self._inline_history_contexts_for_owner(owner):
                source = (owner, owner_context)
                target = (
                    fi.name,
                    emitted_context_for_call(
                        fi, call, owner, owner_context
                    ),
                )
                context_edges.setdefault(source, set()).add(target)

        def reachable(
            roots: set[tuple[str, str | None]],
        ) -> set[tuple[str, str | None]]:
            found = set(roots)
            pending = list(roots)
            while pending:
                source = pending.pop()
                for target in context_edges.get(source, ()):
                    if target in found:
                        continue
                    found.add(target)
                    pending.append(target)
            return found

        self._requested_context_only_inline_contexts = (
            reachable(requested_roots) - reachable(chart_roots)
        )

        constants = self._constants_read_in_blocks
        for node in walk_nodes(self.ctx.ast):
            owner = owner_by_node.get(id(node))
            if history_annotation(node) is not None:
                continue  # A collection has its own store.
            if isinstance(node, Subscript) and isinstance(node.object, FuncCall):
                self._marked_call_owners[id(node)] = owner
                register_past(node, owner)
            elif id(node) in constants and id(node) not in requested_node_ids:
                self._marked_call_owners[id(node)] = owner
                register("hist_call", (id(node),), self._infer_type(node), owner)
            elif is_builtin_history(node):
                # In a function body the flag's history is the calls' of its
                # call site: one Series per flag and emitted variant (the
                # analyzer clones the function per call site), pushed once
                # per call at the function's entry. A top-level read uses the
                # flag's per-bar Series (_prescan_session_history), and one
                # written in a request.security expression the requested
                # clock's (security.py). Any other built-in variable has its
                # Series among the function's own histories below.
                if (self._is_session_flag(node.object)
                        and owner is not None and id(node) not in requested_node_ids):
                    self._session_call_owner[id(node)] = owner
                    if (id(node) in emitted_function_reads
                            and owner not in no_call_history):
                        flag = node.object.member
                        self._session_call_flags.setdefault(owner, set()).add(flag)
                        register("session_call", (owner, flag), "bool", owner)
            elif (isinstance(node, Subscript)
                    and (self._is_compound_history_object(node.object)
                         or (isinstance(node.object, (Ternary, MemberAccess))
                             and owner_typed(owner, lambda: self._reference_cpp_type(
                                 node.object)) is not None))):
                self._marked_call_owners[id(node)] = owner
                register_past(node, owner)

            if not isinstance(node, FuncCall):
                continue
            fi = None
            method_call = False
            if isinstance(node.callee, MemberAccess):
                # An expression receiver can bind a typed method without
                # retaining a TypeSpec. Register its actuals (receiver first)
                # against the method selected while its scope was live.
                bindings = self._wide_method_call_bindings().get(id(node), ())
                if len(bindings) == 1:
                    fi, _ = bindings[0]
                else:
                    _, fi = self._map_effect_callable_info(
                        node, owner_lexical_specs(owner)
                    )
                if fi is None or not fi.is_udt_method:
                    # The emitter can still find a method by the receiver's type.
                    for method in methods.get(node.callee.member, ()):
                        for parameter, arg in (
                                *zip(method.node.params, (node.callee.object, *node.args)),
                                *node.kwargs.items()):
                            hand_over(arg, parameter)
                    continue
                method_call = True
            elif isinstance(node.callee, Identifier):
                fi = self._func_info_map.get(node.callee.name)
            if fi is None or fi.node is None:
                continue
            func_sv = self.ctx.func_series_vars.get(fi.name, set())
            series_param_indices = {
                idx for idx, name in enumerate(fi.node.params) if name in func_sv
            }
            if not series_param_indices:
                continue
            if method_call:
                args = [
                    node.callee.object,
                    *actual_args_for(
                        node, list(fi.node.params[1:]), method_info=fi
                    ),
                ]
            else:
                args = actual_args_for(node, list(fi.node.params))
            for idx, arg in enumerate(args):
                if idx not in series_param_indices:
                    continue
                for context in self._inline_history_contexts_for_owner(owner):
                    target_cs = target_cs_for_context(
                        fi, node, owner, context
                    )
                    expected_cpp_type = self._series_param_element_cpp_type(
                        fi, idx, target_cs, self._copy_param_specs(
                            self._instance_dispatch.get((context, id(node))))
                    )
                    # Pine gives each written call its own chart-aligned
                    # parameter history.  Even an exact Series actual
                    # therefore needs a call-site-owned buffer: skipped
                    # evaluations hold the last value in that bar's slot
                    # instead of exposing the caller's independently changing
                    # history.
                    if self._series_argument_kind(
                            fi, node, owner, context) == "udf_series_arg":
                        register_one(
                            "udf_series_arg",
                            (id(node), idx),
                            expected_cpp_type,
                            context,
                            fi.node.params[idx],
                        )
                        continue
                    needs_bridge = True
                    if isinstance(arg, Identifier):
                        if (
                            (
                                arg.name in BAR_FIELDS
                                or arg.name in BAR_SERIES_PUSH
                            )
                            and expected_cpp_type == "double"
                        ):
                            needs_bridge = False
                        owner_info = self._func_info_map.get(owner or "")
                        owner_series_cpp_type = None
                        if (
                            owner_info is not None
                            and owner_info.node is not None
                            and arg.name in owner_info.node.params
                            and arg.name in self.ctx.func_series_vars.get(
                                owner_info.name, set()
                            )
                        ):
                            owner_index = owner_info.node.params.index(
                                arg.name
                            )
                            owner_series_cpp_type = (
                                self._series_param_element_cpp_type(
                                    owner_info,
                                    owner_index,
                                    owner_cs_for_context(owner, context),
                                    self._copy_param_specs(context),
                                )
                            )
                            if owner_series_cpp_type == expected_cpp_type:
                                needs_bridge = False
                        binding = ValueBindings.declaration_of(arg)
                        if (
                            owner_series_cpp_type is None
                            and binding is not None
                            and self._decl_binding_is_series(*binding)
                            and self._series_type_for(self._storage_name(arg))
                                == expected_cpp_type
                        ):
                            needs_bridge = False
                    if needs_bridge:
                        register_one(
                            "series_arg",
                            (id(node), idx),
                            expected_cpp_type,
                            context,
                            fi.node.params[idx],
                        )
                    else:
                        hand_over(arg, fi.node.params[idx])

        # A function or a method reading a script variable or a built-in one
        # through history reads its call site's history of it, on the same
        # chart clock as a history parameter: every chart-executed body owns
        # one buffer per variable, updated when the body is entered. A body
        # that is emitted once (never called, or by a call that can mean
        # several methods) or only for a requested context keeps the chart's
        # history, but owns that of a name with a dot, which the chart may
        # not keep.
        global_reads = getattr(self.ctx, "func_global_history_reads", {}) or {}
        for fi in self.ctx.func_infos:
            if fi.node is None:
                continue
            names = global_reads.get(fi.name, ())
            copied = ValueBindings.copied_history_parameters(fi.node)
            if not names and not copied:
                continue
            for context in self._inline_history_contexts_for_owner(fi.name):
                own = context is not None and context in self._chart_copies
                for param in copied if own else ():
                    register_one(
                        "udf_series_arg", (id(fi.node), param),
                        self._series_param_element_cpp_type(fi, fi.node.params.index(param)),
                        context,
                    )
                for name in names:
                    dotted = "." in name
                    if own or dotted:
                        register_one(
                            "fn_global_hist",
                            (id(fi.node), name),
                            (self._builtin_history_type(name) if dotted
                             else self._series_type_for(name)),
                            context,
                        )

    @staticmethod
    def _builtin_history_type(name: str) -> str:
        """What the history of the built-in variable ``name`` (``ta.tr``) keeps."""
        if name in INT64_BUILTINS:
            return "int64_t"
        namespace, _, member = name.rpartition(".")
        return PINE_TYPE_TO_CPP[sigs.get_variable_type(namespace, member)]

    def _function_global_history_member(self, name: str) -> str | None:
        """The emitted body's buffer of the variable ``name``, or None."""
        fi = self._func_info_map.get(getattr(self, "_active_func_name", None))
        if fi is None or fi.node is None or self._security_payload_depth:
            return None
        return self._inline_history_member_by_key.get(
            ("fn_global_hist", id(fi.node), name, self._current_instance_name)
        )

    def _reference_cpp_type(self, expr) -> str | None:
        """The handle type of an expression whose value is a user-defined
        object or a drawing reference (``Cell``, ``Box``), else None."""
        spec = self._type_spec_from_expr(expr)
        if (spec is None or spec.kind != "udt"
                or not (spec.name in DRAWING_TYPE_TO_CPP
                        or spec.name in self._udt_defs)):
            return None
        return self._type_spec_to_cpp(spec)

    def _registered_history_handle(self, node: Subscript) -> str | None:
        """The handle type of the synthetic history Series the prepass
        registered for ``node`` (``_prepare_inline_history_members``), else
        None: emission reads the type the member was declared with."""
        member = self._inline_history_member_by_key.get(
            ("hist_call", id(node), self._current_instance_name))
        if member is None:
            return None
        handles = {*DRAWING_TYPE_TO_CPP.values(), *self._udt_names_by_cpp_type}
        for info in self._inline_history_members:
            if info["member_name"] == member:
                return info["cpp_type"] if info["cpp_type"] in handles else None
        return None

    def _history_value_cpp_type(self, expr) -> str:
        """The element type of the synthetic Series that keeps ``expr``'s
        history: a reference's handle (TradingView's history of such an
        expression is the reference it produced at its previous evaluation:
        fixtures/udt_history_tv udth_expr), else the scalar it infers."""
        return self._reference_cpp_type(expr) or self._infer_type(expr)

    def _is_compound_history_object(self, node) -> bool:
        """Whether ``node[k]`` is history on an operator expression, or on a
        built-in variable with a dot such as a ``session.*`` flag.

        ``(a > b)[1]``, ``(x - y)[2]`` and ``(c ? p : q)[1]`` read the
        expression's value k bars ago; its C++ scalar cannot be indexed, so
        the subscript owns a synthetic ``_hist_call_*`` Series exactly like an
        inline call result. A collection's history has its own keeper
        (collection_history.py). A ``session.*`` flag's C++ value
        cannot be indexed either: a request.security payload keeps its history
        on the requested clock like an operator expression's (security.py); a
        function body reads its call site's per-call Series
        (``_prepare_inline_history_members``) and a top-level read the flag's
        per-bar Series (``_prescan_session_history``). What the strategy
        reports is the chart's in a request too, and an indicator such as
        ``ta.obv`` keeps its own past there.
        """
        builtin = builtin_variable(node)
        if builtin is not None:
            return not builtin.startswith("strategy.") and self._get_ta_site(node) is None
        if (isinstance(node, (Ternary, MemberAccess))
                and self._reference_cpp_type(node) is not None):
            # ``(c ? a : b)[1]`` and an object-typed field's ``o.inner[1]``:
            # the reference the expression produced at its previous
            # evaluation (fixtures/udt_history_tv udth_expr).
            return True
        return (isinstance(node, (BinOp, UnaryOp, Ternary))
                and self._infer_type(node) in ("double", "int", "int64_t", "bool",
                                               "std::string"))

    @staticmethod
    def _is_session_flag(node) -> bool:
        """Whether ``node`` is a ``session.*`` boolean (``session.ismarket``)."""
        return (isinstance(node, MemberAccess)
                and ValueBindings.namespace_name(node.object) == "session"
                and node.member in SESSION_FLAG_MEMBERS)

    def _session_history_member(self, name: str) -> str:
        """The per-bar Series of a built-in variable read at the top level:
        ``_pf_session_hist_ismarket`` for ``session.ismarket``, suffixed past
        a script name spelled so."""
        return self._session_history_member_names[name]

    def _settle_session_reads(self, cpp: str) -> None:
        """Refuse the ``session.<flag>[k]`` reads the C++ emits with no
        history, or, for a function this analysis did not clone
        (``session_uncloned``), ask for its clones
        (``session_functions_needing_clones``).

        Both follow the emitted code, not the rendered reads: a call can render
        an argument and leave it out of the C++ (an unread local gradient's
        arguments), and a read there refuses nothing and
        needs no clone. Such a read renders as a stand-in name
        (``_refused_session_read``), which only that read can spell in code.
        """
        if not self._refused_session_reads:
            return
        pattern = re.compile(r"(?<![\w.])(" + "|".join(map(
            re.escape, sorted(self._refused_session_reads, key=len, reverse=True))) + r")\b")
        emitted = set(pattern.findall(cpp_code_only(cpp)))
        # One error per read, the refusal rendered first (a read can be
        # rendered on the chart and in a request.security evaluator).
        by_place: dict[tuple[int, int], Diagnostic] = {}
        needing: set[str] = set()
        for name, (_read, where, message, uncloned) in self._refused_session_reads.items():
            if name not in emitted:
                continue
            if uncloned is not None:
                needing.add(uncloned)
                continue
            diagnostic = self._codegen_error_diagnostic(where, message)
            by_place.setdefault(
                (diagnostic.location.line, diagnostic.location.col), diagnostic)
        if by_place:
            raise CompileError([by_place[key] for key in sorted(by_place)])
        self.session_functions_needing_clones = frozenset(needing)

    def _prescan_session_history(self) -> None:
        """The built-in variables with a dot (``session.ismarket``, ``ta.tr``)
        that the script reads at an offset at its top level, each of which gets
        one Series pushed on every chart bar. What the strategy reports has its
        own (``_prescan_strategy_series``).

        TradingView reads a flag's history by bars at the top level of the
        script, in a block and on a lazy operand as well, and by calls inside a
        function (``tests/test_e2e_session_history.py``): function bodies
        (``_prepare_inline_history_members``) and ``request.security`` payloads
        (the requested clock, security.py) keep their own history instead. A
        ``// @pf-trace`` expression is read at the top level.
        """
        roots = [stmt for stmt in self.ctx.ast.body
                 if not isinstance(stmt, (FuncDef, MethodDef))]
        roots += [pragma.expr_node for pragma in (self.ctx.pf_trace_pragmas or [])
                  if getattr(pragma, "expr_node", None) is not None]
        payloads: set[int] = set()
        for root in roots:
            for node, _depth in iter_ast_nodes(root):
                if not isinstance(node, FuncCall):
                    continue
                name, namespace = self._resolve_callee(node.callee)
                if namespace == "request" and name in ("security", "security_lower_tf"):
                    payload = node.args[2] if len(node.args) > 2 else node.kwargs.get("expression")
                    if payload is not None:
                        payloads.add(id(payload))
        reads = [read.object for root in roots
                 for read in emitted_builtin_histories(root, payloads)]
        self._chart_histories = {
            builtin_variable(access): access for access in reads
            if ValueBindings.namespace_name(access.object) != "strategy"
        }
        used = self._session_names_used
        self._session_history_member_names = {
            name: self._allocate_generated_cpp_name(
                "_pf_" + "_hist_".join(name.rsplit(".", 1)).replace(".", "_"), used)
            for name in sorted(self._chart_histories)
        }

    def _inline_history_member(self, kind: str, node: ASTNode,
                               arg_idx: int | None = None) -> str:
        source_key = (id(node),) if arg_idx is None else (id(node), arg_idx)
        key = (kind, *source_key, self._current_instance_name)
        member = self._inline_history_member_by_key.get(key)
        if member is None:
            if getattr(self, "_security_fallback_frame", None) is not None:
                # A builtin call in a request.security payload reads history
                # the evaluator keeps no series for (a helper call's inside a
                # helper body the payload inlines twice): refused as the bare
                # read is, where this used to crash the transpiler.
                self._codegen_error(
                    node,
                    "request.security helper call history is only supported in "
                    "the payload itself",
                )
            raise AssertionError(
                "missing pre-registered inline history member for "
                f"{kind} at {getattr(node, 'loc', None)} in context "
                f"{self._current_instance_name!r}"
            )
        return member

    def _inline_history_write_cpp(self, member: str, value: str) -> str:
        """Open at most one slot per chart bar; later evaluations update it.

        The execution's new-bar flag stays true throughout a loop. Each
        written expression and emitted callable variant therefore owns its
        own bar marker, checkpointed alongside its Series. Intrabar execution
        still updates the current value, including the last loop iteration.
        Requested-clock histories use the security evaluator's own writes.
        A member without a marker belongs to a call that a bar can skip: every
        bar opens its slot (codegen/marked_calls.py).
        """
        clock = self._inline_history_bar_members.get(member)
        if clock is None:
            self._carry_history(member)
            return f"{member}.update({value}); "
        return (
            f"if (history_advances_new_bar() && {clock} != bar_index_) "
            f"{member}.push({value}); else {member}.update({value}); "
            f"{clock} = bar_index_; "
        )

    @staticmethod
    def _allocate_generated_cpp_name(preferred: str, used: set[str]) -> str:
        """Reserve one deterministic generated C++ identifier.

        Pine permits identifiers beginning with underscores, so generated
        support names cannot rely on a magic prefix being unavailable to the
        author.  Preserve the historical spelling when it is free and append
        a stable suffix only for an actual collision.
        """
        candidate = preferred
        suffix = 2
        while candidate in used:
            candidate = f"{preferred}__pf{suffix}"
            suffix += 1
        used.add(candidate)
        return candidate

    def _prepare_udt_generated_names(self) -> None:
        """Allocate UDT support symbols outside every authored namespace.

        Record/trait/template names live at generated-file scope, while arena
        instances live in ``GeneratedStrategy``.  This pass runs only after
        callable clones, declaration-site flags and inline-history members have
        their final names.  Keep one complete class-scope inventory so adding a
        UDT member cannot make ``_func_safe_name`` change after those prepasses,
        then extend the file-scope inventory with the same names because an
        unqualified class member, parameter or local can hide a generated
        support type.  In the ordinary non-colliding case the preferred names
        remain byte-for-byte unchanged.
        """
        class_used: set[str] = set(
            getattr(self, "_runtime_var_init_flag_used_names", ())
        )
        class_used.update(self._all_member_names)
        class_used.update(self._generated_class_names.values())
        class_used.update(
            self._safe_name(name) for name in self._all_bound_names
        )
        class_used.update(
            self._safe_name(name)
            for name, _ptype in self.ctx.global_var_decls
        )
        for func_info in self.ctx.func_infos:
            node = getattr(func_info, "node", None)
            if node is not None:
                class_used.update(
                    self._safe_name(name)
                    for name in (getattr(node, "params", ()) or ())
                )

        # These generated members are not all recorded in
        # ``_runtime_var_init_flag_used_names``.  Reserve them explicitly so
        # the inventory remains authoritative even for scripts without a
        # runtime scalar ``var`` initializer.
        class_used.update(
            remapped
            for remap in self._func_cs_ta_remap.values()
            for remapped in remap.values()
        )
        class_used.update(
            site.member_name
            for index, site in enumerate(self.ctx.ta_call_sites)
            if index not in self._dead_ta_indices
        )
        class_used.update(
            f"_precalc_{site.member_name}"
            for index, site in enumerate(self.ctx.ta_call_sites)
            if index not in self._dead_ta_indices
            and self._ta_site_uses_precalc(site)
        )
        class_used.update(
            site.member_name
            for index, site in enumerate(self.ctx.fixnan_sites)
            if index not in self._dead_fixnan_indices
        )
        class_used.update(
            info["member_name"] for info in self._inline_history_members
        )
        class_used.update(self._inline_history_bar_members.values())
        class_used.update(
            variant["member_name"]
            for info in self._security_eval_info
            for variants in (info.get("ta_variants") or {}).values()
            for variant in variants
        )
        for instance in self._fresh_instances:
            class_used.add(instance["name"])
            for remap_name in ("ta_remap", "var_remap", "fixnan_remap"):
                class_used.update(instance.get(remap_name, {}).values())

        global_used: set[str] = set(self._udt_defs)
        global_used.update(self._enum_defs)
        global_used.update(
            f"{enum_name}_{member}"
            for enum_name, members in self._enum_defs.items()
            for member in members
        )
        global_used.update(
            f"{enum_name}_str_values"
            for enum_name, members in self._enum_defs.items()
            if self._enum_member_strings.get(enum_name)
            and len(self._enum_member_strings[enum_name]) == len(members)
        )
        global_used.update(class_used)

        self._udt_arena_template_cpp_name = self._allocate_generated_cpp_name(
            "_PFUdtArena", global_used
        )
        self._udt_undo_coordinator_cpp_name = self._allocate_generated_cpp_name(
            "_PFUdtUndoCoordinator", global_used
        )
        self._checkpoint_traits_cpp_name = self._allocate_generated_cpp_name(
            "_PFCheckpointTraits", global_used
        )
        self._udt_record_cpp_names: dict[str, str] = {}
        for type_name in self._udt_defs:
            self._udt_record_cpp_names[type_name] = (
                self._allocate_generated_cpp_name(
                    self._udt_record_cpp_type(type_name), global_used
                )
            )

        member_used = set(class_used)
        self._udt_undo_coordinator_member_name = self._allocate_generated_cpp_name(
            "_pf_udt_undo", member_used
        )
        self._all_member_names.add(self._udt_undo_coordinator_member_name)
        self._udt_arena_member_names: dict[str, str] = {}
        for type_name in self._udt_defs:
            preferred = self._udt_arena_member_name(type_name)
            allocated = self._allocate_generated_cpp_name(
                preferred, member_used
            )
            self._udt_arena_member_names[type_name] = allocated
            self._all_member_names.add(allocated)
        if self._udt_defs:
            self._object_walk_cpp_name = self._allocate_generated_cpp_name(
                "_PFReach", global_used
            )
            self._object_collect_cpp_name = self._allocate_generated_cpp_name(
                "_pf_free_objects_", member_used
            )
            self._all_member_names.add(self._object_collect_cpp_name)

    def _writes_plain_member(self, key: int, name: str) -> bool:
        """Whether a chart declaration writes shared storage rather than a local."""
        return (name in self._global_member_vars
                and (key in self._ordinary_global_var_decl_nodes
                     or key in self._direct_program_tuple_decl_nodes
                     or (name not in self._direct_program_binding_names
                         and name not in self._callable_state_raw_names)))

    def _plan_plain_members(self) -> frozenset:
        """Plan the physical slot of each binding, including its later writes.

        Only direct Program declarations keep a fixed spelling. Selection
        expressions introduce blocks just like standalone statements. A
        block tuple, unlike a direct tuple, creates C++ locals.
        """
        from ..block_locals import persistent_plain_block_keys

        members: dict[str, dict[int, VarDecl | TupleAssign]] = {}
        movable: dict[int, tuple] = {}
        # The name of a collection -> what each declaration of it holds, and
        # where one stands that can take another name.
        collections: dict[str, list[tuple[TypeSpec | None, tuple | None]]] = {}
        for root in self.ctx.ast.body:
            if isinstance(root, (FuncDef, MethodDef)):
                continue
            if isinstance(root, TupleAssign):
                for name in root.names:
                    if name != "_" and name in self._global_member_vars:
                        members.setdefault(name, {})[id(root)] = root
            for decl, _ in iter_ast_nodes(root):
                if isinstance(decl, (VarDecl, TupleAssign)):
                    stays = (decl is root or getattr(decl, "is_var", False)
                             or getattr(decl, "is_varip", False))
                    for name in _declared_names(decl):
                        if name in self._collection_types:
                            spec = self.ctx.script_collections.get((id(decl), name))
                            collections.setdefault(name, []).append(
                                (self._in_64_bits(spec), None if stays else decl_key(decl)))
                if (not isinstance(decl, VarDecl) or decl.is_var or decl.is_varip
                        or decl.name not in self._global_member_vars):
                    continue
                if decl is not root:
                    if id(decl) in self.ctx.primitive_block_shadow_types:
                        continue
                    if (location := decl_key(decl)) is not None:
                        movable[id(decl)] = location
                members.setdefault(decl.name, {})[id(decl)] = decl

        with self._unplanned_int_widths():
            self._plan_index_int_reads()
        families: dict[str, set[PineType]] = {}
        for name, ptype in self.ctx.global_var_decls:
            families.setdefault(name, set()).add(ptype)
        needing = set(persistent_plain_block_keys(self.ctx.ast.body))
        for name, bindings in members.items():
            # Name-only analyzer metadata is usable only when unambiguous.
            kinds = families[name]
            ptype = next(iter(kinds)) if len(kinds) == 1 else PineType.UNKNOWN
            types: dict[int, str] = {}
            for key, decl in bindings.items():
                if self._budget is not None:
                    self._budget.check(decl.loc, Phase.CODEGEN)
                if self._writes_plain_member(key, name):
                    cpp = self._plain_binding_cpp_type(name, decl, ptype)
                    self._plain_member_types[key, name] = cpp
                else:
                    # A lexical shadow is emitted as a local declaration.
                    # Compare its actual storage, not the expression type
                    # (e.g. integer arithmetic can be rendered as a double).
                    cpp = self._type_for_decl(decl)
                types[key] = cpp

            # When all bindings can move, type order only chooses which
            # spelling to keep. It never changes any binding's storage.
            fixed = {cpp for key, cpp in types.items() if key not in movable}
            keep = min(fixed or types.values())
            self._plain_member_types[None, name] = keep
            # Only a block declaration is renamed. Splitting a repeated
            # direct declaration would hide its ambiguity from
            # spelling-based analyses on the next pass.
            needing.update(movable[key] for key, cpp in types.items()
                           if key in movable and cpp != keep)
        for held in collections.values():
            # What reads a list, a map or a matrix asks for its type by the
            # name, and that is the type of the last declaration. So one in a
            # block shares the name with no declaration of another type, also
            # where both have one C++ type or each is a C++ local.
            keep = next((spec for spec, place in held if place is None), held[0][0])
            needing.update(place for spec, place in held if place is not None and spec != keep)
        return frozenset(needing)

    def _plain_binding_cpp_type(
        self, name: str, decl: VarDecl | TupleAssign, ptype: PineType,
    ) -> str:
        """Apply the member storage rules to this declaration's own source."""
        array_id = self._array_ids.bindings.get((id(decl), name))
        if array_id is not None:
            return f"_PFArrayHistoryValue<{self._type_spec_to_cpp(array_id)}>"
        with self._ordinary_int_reads():
            cpp = self._ordinary_plain_type(name, decl, ptype)
        return self._index_int_type(cpp, (id(decl), name))

    def _ordinary_plain_type(
        self, name: str, decl: VarDecl | TupleAssign, ptype: PineType,
    ) -> str:
        if id(decl) in self._ordinary_global_var_decl_nodes:
            if self._global_color_hint(name):
                return "int64_t"
            if self._global_bool_hint(name):
                return "bool"
            if self._global_string_hint(name):
                return "std::string"
            if self._global_float_na_selection(name, ptype, decl):
                return "double"
        if isinstance(decl, TupleAssign):
            index = self._direct_program_tuple_bindings[name][1]
            cpp = self._tuple_member_source_type(decl, index)
            if cpp is None:
                # Requested scalar and TA tuples use the analyzer's exact
                # bool/string family or the request's numeric representation.
                if (ptype == PineType.BOOL
                        or (ptype == PineType.STRING
                            and name in self._security_tuple_binding_names())):
                    return PINE_TYPE_TO_CPP[ptype]
                cpp = self._infer_type(decl.value)
        elif (id(decl) in self.ctx.primitive_block_shadow_types
              or (decl.annotations or {}).get(FLOAT_REASSIGNMENT)
              or (decl.type_hint and decl.type_hint != "int")):
            cpp = self._ordinary_decl_type(decl)
        elif (decl.value is None
              or (name in self._global_mutable_infos and ptype != PineType.UNKNOWN
                  # An array that only requests copy keeps its declaration's type.
                  and not (name in self.ctx.global_expr_map and getattr(
                      self._global_mutable_infos[name], "holds_array", False)))):
            cpp = PINE_TYPE_TO_CPP.get(ptype, "double")
        elif (ptype == PineType.FLOAT and isinstance(decl.value, Ternary)
              and self._selection_contains_na(decl.value)):
            cpp = "double"
        else:
            cpp = self._infer_type(decl.value)
        if cpp == "int" and self._is_int64_builtin_init(name, decl):
            cpp = "int64_t"
        return cpp

    def _prepare_array_journal(self) -> None:
        self._plan_array_mutations()

    def _plan_array_mutations(self, sharing=None) -> None:
        """Prove complete write coverage before choosing any payload tokens.

        Unique declarations plus exact call-node identities keep this separate
        from the emitter's name-based dispatch. A bounded syntax/dependency
        graph includes callable bodies and traces without expanding call paths.
        Unproved storage, escapes and requested dependencies stay eager.
        """
        if sharing is None:
            self._array_journal_members: dict[str, VarDecl] = {}
            self._array_journal_calls: dict[int, str] = {}
        if getattr(self, "_uses_array_slice_views", False):
            # A view's writes can reach a different variable's storage. The
            # old per-variable mutation proof cannot establish uniqueness.
            return
        if self._uses_map or self._uses_matrix or self._udt_defs:
            return
        enabled = self.ctx.strategy_params.get("calc_on_order_fills") is True
        if not enabled and sharing is None:
            return

        roots = [self.ctx.ast]
        roots.extend(pragma.expr_node for pragma in (self.ctx.pf_trace_pragmas or []))
        roots.extend(fi.node for fi in self.ctx.func_infos if fi.node is not None)
        nodes: dict[int, ASTNode] = {}
        parents: dict[int, ASTNode | None] = {}
        owners: dict[int, str | None] = {}
        graph: dict[object, list] = {}
        function_keys = {id(fi.node): fi.name for fi in self.ctx.func_infos if fi.node is not None}
        plain_functions = {fi.node.name: fi.name for fi in self.ctx.func_infos
                           if fi.node is not None and not fi.is_udt_method}
        call_graph: dict[str | None, set[str]] = {}
        for function in self.ctx.func_infos:
            if function.node is not None:
                for spelling in {function.name, function.name.rsplit(".", 1)[-1]}:
                    graph.setdefault(("call", spelling), []).append(id(function.node))
        bindings: dict[str, list] = {}
        ambiguous_names: set[str] = set()
        mutable_targets: set[int] = set()
        requests: list[int] = []
        stack = [(root, None, root, None) for root in reversed(roots)]
        while stack:
            node, parent, top, owner = stack.pop()
            key = id(node)
            if key in nodes:
                if isinstance(node, Identifier) and parents[key] is not parent:
                    ambiguous_names.add(node.name)
                continue
            # Hitting the optimization budget retains the existing compiler
            # path; it never introduces a new refusal for a valid source.
            if len(nodes) >= 100_000:
                return
            if self._budget is not None:
                self._budget.check(phase=Phase.CODEGEN)
            nodes[key], parents[key], owners[key] = node, parent, owner
            children = list(syntax_children(node))
            if isinstance(node, (FuncDef, MethodDef)):
                children.extend(default for default in (node.annotations or {}).get("param_defaults", ())
                                if isinstance(default, ASTNode))
            graph[key] = [id(child) for child in children]
            names = []
            if isinstance(node, VarDecl):
                names = [node.name]
            elif isinstance(node, TupleAssign):
                names = node.names
            elif isinstance(node, (FuncDef, MethodDef)):
                names = [node.name, *node.params]
                owner = function_keys.get(key, node.name)
                if isinstance(node, MethodDef):
                    owner = f"{node.type_name}.{node.name}"
            elif isinstance(node, ForStmt):
                names = [node.var]
            elif isinstance(node, ForInStmt):
                names = node.vars or [node.var]
            for name in names:
                if name:
                    bindings.setdefault(self._safe_name(name), []).append(node)
            if owner is None:
                writes = []
                if isinstance(node, VarDecl):
                    writes = [node.name]
                elif isinstance(node, TupleAssign):
                    writes = node.names
                elif isinstance(node, Assignment) and isinstance(node.target, Identifier):
                    writes = [node.target.name]
                for name in writes:
                    graph.setdefault(("value", name), []).append(id(top))
            if isinstance(node, Identifier):
                graph[key].append(("value", node.name))
            if isinstance(node, Assignment):
                target = node.target
                while isinstance(target, (MemberAccess, Subscript)):
                    mutable_targets.add(id(target))
                    target = target.object
                mutable_targets.add(id(target))
            if isinstance(node, FuncCall):
                name, namespace = self._resolve_callee(node.callee)
                graph[key].append(("call", name))
                if namespace == "request":
                    requests.append(key)
                bound = self.ctx.func_call_cs_map.get(key)
                function = self._func_info_map.get(bound[0] if bound else name)
                if function is not None and function.node is not None:
                    graph[key].append(id(function.node))
                target = (bound[0] if bound else
                          plain_functions.get(name) if isinstance(node.callee, Identifier) else None)
                if target is not None:
                    call_graph.setdefault(owner, set()).add(target)
            for child in reversed(children):
                stack.append((child, node, child if isinstance(node, Program) else top, owner))

        requested: set[object] = set()
        # A request repeats the calls that fill an array it keeps a copy of.
        pending: list[object] = [*requests, *(
            ("value", name) for info in self._security_eval_info for name in info["mutable_globals"])]
        while pending:
            key = pending.pop()
            if key in requested:
                continue
            requested.add(key)
            pending.extend(graph.get(key, ()))

        live: set[str | None] = set()
        pending_owners: list[str | None] = [None]
        while pending_owners:
            owner = pending_owners.pop()
            if owner in live or owner in self._dead_func_names:
                continue
            live.add(owner)
            pending_owners.extend(call_graph.get(owner, ()))

        history_names = {value.name for value in self.ctx.collection_history.values()}
        metadata = self.ctx.var_member_metadata_by_node
        candidates: dict[str, VarDecl] = {}
        for declaration in self.ctx.ast.body:
            if not isinstance(declaration, VarDecl) or not declaration.is_var or declaration.is_varip:
                continue
            name = declaration.name
            safe = self._safe_name(name)
            meta = metadata.get(id(declaration))
            spec = self._global_collection_types.get(name)
            if (meta is None or meta[0] is not declaration or meta[1] != name or meta[4]
                    or len(bindings.get(safe, ())) != 1
                    or bindings[safe][0] is not declaration
                    or name in ambiguous_names
                    or (name in history_names if sharing is None else not sharing.candidate(declaration))
                    or (sharing is not None and safe in self._array_journal_members)
                    or name in self.ctx.series_vars
                    or safe in self._series_var_member_names
                    or (isinstance(declaration.value, (IfStmt, SwitchStmt))
                        and id(declaration) not in self._runtime_scalar_var_init_by_node)
                    or spec is None or spec.kind != "array" or spec.element is None
                    or spec.element.kind != "primitive"
                    or spec.element.name not in {"int", "int64", "float", "bool", "string", "color"}
                    or ("value", name) in requested
                    or name in self._array_ids.members):
                continue
            candidates[name] = declaration
        if not candidates:
            return

        changing = ARRAY_JOURNAL_DELTA_METHODS | ARRAY_JOURNAL_FULL_METHODS
        covered = changing | ARRAY_JOURNAL_READ_METHODS
        invalid: set[str] = set()
        mutated: set[str] = set()
        calls: dict[int, str] = {}
        for key, node in nodes.items():
            if not isinstance(node, Identifier) or node.name not in candidates:
                continue
            name = node.name
            scope = self.ctx.identifier_binding_scopes.get(key)
            if scope is not None and scope != "global":
                invalid.add(name)
                continue
            parent = parents[key]
            if sharing is not None:
                handled, node, parent = sharing.use(node, parent, parents, mutable_targets)
                if handled:
                    continue
            call = None
            method = None
            if (isinstance(parent, MemberAccess) and parent.object is node
                    and isinstance(parents.get(id(parent)), FuncCall)):
                call = parents[id(parent)]
                if call.callee is parent and not self._wide_method_call_bindings().get(id(call)):
                    method = parent.member
            elif isinstance(parent, FuncCall):
                func, namespace = self._resolve_callee(parent.callee)
                receiver = parent.args[0] if parent.args else parent.kwargs.get("id")
                if (namespace == "array" and self._safe_name("array") not in bindings
                        and receiver is node):
                    call, method = parent, func
            elif isinstance(parent, Subscript) and parent.object is node:
                # Only the existing current-element lowering is admitted.
                if (parent.annotations or {}).get("pf_collection_history") is None:
                    assignment = parents.get(id(parent))
                    if isinstance(assignment, Assignment) and assignment.target is parent:
                        if owners[key] in live:
                            mutated.add(name)
                    elif id(parent) in mutable_targets:
                        invalid.add(name)
                    continue
            if call is None or method not in covered or id(call) in mutable_targets:
                invalid.add(name)
                continue
            # Concat's existing self/overlap lowering has no proved iterator
            # lifetime. Passing the root as its RHS is also an escape below.
            if method == "concat":
                rhs = call.args[1:] if parent is call else call.args
                if not rhs or not isinstance(rhs[0], Identifier) or rhs[0].name == name:
                    invalid.add(name)
                    continue
            calls[id(call)] = name
            if method in changing and owners[key] in live:
                mutated.add(name)

        admitted = {name for name in candidates
                    if (sharing is not None or name in mutated) and name not in invalid}
        if not admitted:
            return
        if sharing is not None:
            sharing.admit(self, candidates, admitted, calls, bindings)
            return
        self._array_journal_members = {
            self._safe_name(name): declaration for name, declaration in candidates.items()
            if name in admitted
        }
        self._array_journal_calls = {key: name for key, name in calls.items() if name in admitted}
        used = set(bindings) | self._all_member_names | set(self._enum_defs)
        used.update(getattr(self, "_runtime_var_init_flag_used_names", ()))
        used.update(instance["name"] for instance in self._fresh_instances)
        used.update(self._func_safe_name(fi.name) for fi in self.ctx.func_infos)
        used.update(self._session_history_member_names.values())
        self._array_journal_cpp_name = self._allocate_generated_cpp_name("_PFArrayJournal", used)
        self._array_journal_member_name = self._allocate_generated_cpp_name("_pf_array_journal", used)
        self._array_journal_generation_name = self._allocate_generated_cpp_name("_pf_next_generation", used)
        self._all_member_names.add(self._array_journal_member_name)

    def _array_journal_initializer(self, member: str, value: str) -> str:
        if member == getattr(self, "_selection_series_target", None):
            return f"{member}.update({value});"
        if member in getattr(self, "_array_journal_members", {}):
            return f"this->{self._array_journal_member_name}.replace({member}, {value});"
        writer = self._history_sharing_writer(member)
        if writer is not None:
            return f"{writer}.replace({member}, {value});"
        return f"{member} = {value};"

    def generate(self) -> str:
        """Generate C++ source from the AnalyzerContext.

        An error the settings metadata finds in an input's arguments (emitted
        in the constructor, ahead of the body: ``checked_settings``) is held
        until the rest is generated; the error raised is the first in source
        order, as before that metadata visited the arguments."""
        self._deferred_settings_errors: list[CompileError] | None = []
        try:
            try:
                cpp = self._generate_cpp()
            except CompileError as error:
                first = self._first_settings_error_before(error)
                if first is None:
                    raise
                raise first from None
            if self._deferred_settings_errors:
                raise self._deferred_settings_errors[0]
            return ascii_cpp(cpp, reserved=self._safe_name_occupied)
        finally:
            self._plain_member_types.clear()
            self._deferred_settings_errors = None

    def _defer_settings_error(self, error: CompileError) -> None:
        held = getattr(self, "_deferred_settings_errors", None)
        if held is None:   # outside generate(): nothing holds it
            raise error
        held.append(error)

    def _first_settings_error_before(self, error: CompileError) -> CompileError | None:
        """A held settings error located before ``error``, else None."""
        def where(err: CompileError):
            loc = err.diagnostics[0].location if err.diagnostics else None
            return (loc.line, loc.col) if loc is not None else (float("inf"), 0)
        held = sorted(self._deferred_settings_errors, key=where)
        if held and where(held[0]) < where(error):
            return held[0]
        return None

    @cached_property
    def _udt_implicit_na_fields(self) -> set[tuple[str, str]]:
        """Numeric fields left to the record initializer by at least one call."""
        omitted = set()
        if not self._udt_defs:
            return omitted
        for call, _ in iter_ast_nodes(self.ctx.ast):
            if not (isinstance(call, FuncCall) and isinstance(call.callee, MemberAccess)
                    and call.callee.member == "new" and isinstance(call.callee.object, Identifier)):
                continue
            name = call.callee.object.name
            fields = self._udt_defs.get(name, ())
            for field in fields[len(call.args):]:
                if (field.default is None and field.name not in call.kwargs
                        and field.type_name in ("float", "int", "color")):
                    omitted.add((name, field.name))
        return omitted

    def _generate_cpp(self) -> str:
        # Titles already carry assigned declaration keys. Refuse an unproved
        # title first, then flag any remaining shared fallback/suffix keys.
        self._check_input_titles()
        self._check_input_keys()
        # Context-sensitive instance pre-pass (needs the naming helpers populated
        # in __init__). Computes nested stateful-helper dispatch + fresh instances.
        self._build_func_instances()
        # Allocate declaration-site once flags only after every natural and
        # context-sensitive callable-state member name is known.
        self._prepare_runtime_scalar_var_initializers()
        self._prepare_inline_history_members()
        self._prepare_marked_calls()
        # UDT support names are the final generated-name category.  They must
        # suffix around every authored/callable identifier already frozen by
        # the passes above, never force an earlier callable to rename itself.
        self._prepare_udt_generated_names()
        from .retained_alias import prepare as prepare_retained_aliases
        prepare_retained_aliases(self)
        # Pre-scan for strategy series vars
        self._prescan_strategy_series()
        self._prepare_trace_history()
        self._prescan_session_history()
        from .array_names import arrays_have_names
        from .array_slice import prepare_names as prepare_slice_names, uses_slice
        self._uses_array_slice_views = uses_slice(self)
        if arrays_have_names(self):
            self._arrays_have_names = self._uses_array_slice_views = True
        if self._uses_array_slice_views:
            prepare_slice_names(self)
        self._prepare_array_journal()
        self._prepare_history_sharing()
        graph_journal.prepare(self)
        self._security_ohlc_hist_fields_by_sec: dict[int, set[str]] = {}
        # A source input's selected series read at a history offset in a
        # payload: (key, default) -> (the input call, its history field).
        self._security_source_hist_fields: dict[tuple[str, str], tuple] = {}
        # request.security TA call-sites read at a history offset (``ta.ema(...)[k>=1]``).
        # Maps sec_id -> set of TA call-site indices needing an HTF history Series.
        self._security_ta_hist_idx_by_sec: dict[int, set[int]] = {}
        # request.security helper-call results read at a history offset
        # (``myHelper()[k]``). Maps (sec_id, node-id) -> backing Series metadata.
        self._security_expr_hist_by_node: dict[tuple[int, int], dict] = {}
        # (sec_id, variable) -> the first of those histories that an arm can
        # leave unread: each evaluation works the variable out once, ahead.
        self._security_sampled_globals: dict[tuple[int, str], dict] = {}
        # request.security id -> the globals its payload reads with history
        # (``_security_global_history_value``).
        self._security_global_hist_names: dict[int, set[str]] = {}
        # ids of the global history reads kept in a double (``_security_emits_double``).
        self._security_double_hist_nodes: set[int] = set()
        # request.security ids whose payload reads the requested bar_index.
        self._security_bar_index_secs: set[int] = set()
        # Requested helper arrays, keyed by the request and written call.
        # Each helper array's C++ type and whether it keeps intrabar writes.
        self._security_array_vars: dict[int, dict[str, tuple[str, bool]]] = {}
        self._prepare_history_capacities()

        from .order_shapes import HostReadLines
        lines: list[str] = HostReadLines(self._order_shape_host_reads, self._qualified_engine_calls)

        # 1. Includes
        self._emit_includes(lines)
        if self._uses_array_slice_views:
            from .array_slice import SUPPORT_MARKER
            lines.append(SUPPORT_MARKER)
        support_at = len(lines)
        if self._array_journal_members:
            lines.append(graph_journal.runtime(self, ARRAY_JOURNAL_CPP).replace(
                "@JOURNAL@", self._array_journal_cpp_name))

        # 1b. User-defined object handles and backing records.
        #
        # Pine UDT values are object IDs: ordinary assignment aliases the same
        # object, while ``copy()`` allocates one detached outer object and keeps
        # nested UDT/map/matrix IDs shallow-shared. Its array fields are shared
        # until the bar ends (codegen/retained_alias.py); bar-local fields use
        # shared handles. Emit every authored type as a small nullable handle
        # first, then its value record.
        # The two-phase order also permits self/nested UDT fields without
        # embedding a C++ type recursively by value.
        handle_ends: dict[str, str] = {}
        varip_collections = False
        if self._udt_defs:
            # Before its first value a request's object is na, yet its fields
            # read na (request_objects.py): its ID is negative and still names
            # its record.
            waiting = any(NOT_GIVEN_ANNOTATION in (node.annotations or {})
                          for node, _depth in iter_ast_nodes(self.ctx.ast))
            lines.append(f"namespace {self._UDT_NAMESPACE} {{")
            for handle, type_name in self._udt_names_by_cpp_type.items():
                local = handle.rsplit("::", 1)[1]
                lines.append(f"struct {local} {{")
                lines.append("    int32_t __pf_id = -1;")
                lines.extend(saved_line(local, ["__pf_id"]))
                marker = f"}}; /* end of record handle {len(handle_ends)} */"
                handle_ends[marker] = type_name
                lines.append(marker)
                lines.append(f"inline bool is_na(const {local}& _z) "
                             "{ return _z.__pf_id < 0; }")
            lines.extend(["}", ""])
            # A calculation that is taken back leaves an object as it was when
            # the bar opened. One made after that has nothing to go back to: it
            # stays as it is while something holds it, and only a varip can.
            varip_kinds = self._varip_object_kinds()
            new_objects_stay = bool(varip_kinds)
            made_in = "0, _pf_coordinator_->opening()" if new_objects_stay else "0"
            # An older object in a varip collection can stay too. Its entry then
            # gives nothing back (object_memory.py, varip_object_marks).
            varip_collections = bool(varip_kinds & {"array", "map", "matrix"})
            unless_it_stays = "if (!restore_slot.stays) " if varip_collections else ""
            # A request that has lines of its own has objects of its own too.
            change_places = any(
                item.get("own_lines") is not None for item in self._security_calls)
            lines.extend([
                "template <typename _PFValue>",
                f"struct {self._checkpoint_traits_cpp_name};",
                "",
                f"class {self._udt_undo_coordinator_cpp_name} {{",
                "    std::vector<std::function<void()>> _pf_undo_;",
                "    uint64_t _pf_generation_ = 0;",
                "    bool _pf_active_ = false;",
                *([
                    "    uint64_t _pf_opening_ = 0;      // the checkpoint that the running bar opened with",
                    "    bool _pf_bar_goes_on_ = false;  // the next checkpoint is one more of that bar",
                ] if new_objects_stay else []),
                *object_lines(
                    "    std::size_t _pf_mark_ = 4096;   // the mark that a function begins with",
                    "    std::size_t _pf_visited_ = 0;   // places that the running collection has passed",
                    "    uint64_t _pf_made_ = 0;         // objects that this run has made",
                ),
                *saved_line(
                    self._udt_undo_coordinator_cpp_name,
                    ["_pf_generation_", "_pf_opening_"] if new_objects_stay else [],
                    "// not saved: _pf_undo_, the last calculation has been taken back or stays",
                    "// not saved: _pf_bar_goes_on_, said and forgotten within one calculation"
                    if new_objects_stay else
                    "// not saved: _pf_generation_, it only tells one checkpoint from the next",
                    "// not saved: _pf_active_, a loaded run takes its checkpoint anew",
                    *object_lines(*(f"visit(self.{member});" for member in (
                        "_pf_mark_", "_pf_visited_", "_pf_made_", "between")))),
                "public:",
                "    struct Snapshot { uint64_t generation; };",
                f"    {self._udt_undo_coordinator_cpp_name}() = default;",
                f"    {self._udt_undo_coordinator_cpp_name}(",
                f"        const {self._udt_undo_coordinator_cpp_name}&) = delete;",
                f"    {self._udt_undo_coordinator_cpp_name}& operator=(",
                f"        const {self._udt_undo_coordinator_cpp_name}&) = delete;",
                f"    {self._udt_undo_coordinator_cpp_name}(",
                f"        {self._udt_undo_coordinator_cpp_name}&&) = delete;",
                f"    {self._udt_undo_coordinator_cpp_name}& operator=(",
                f"        {self._udt_undo_coordinator_cpp_name}&&) = delete;",
                "",
                "    void reset_for_run() {",
                "        _pf_undo_.clear();",
                "        _pf_active_ = false;",
                *object_lines(
                    "        _pf_mark_ = 4096;",
                    "        _pf_visited_ = 0;",
                    "        _pf_made_ = 0;",
                    "        between = Look{};",
                ),
                "        // Keep generation monotonic: an old token cannot become valid again.",
                "    }",
                "",
                "    Snapshot snapshot() {",
                "        if (_pf_generation_ == std::numeric_limits<uint64_t>::max()) {",
                '            _PF_ENGINE_INVARIANT("UDT checkpoint generation exhausted", std::overflow_error);',
                "        }",
                "        ++_pf_generation_;",
                *([
                    "        if (!std::exchange(_pf_bar_goes_on_, false)) _pf_opening_ = _pf_generation_;",
                ] if new_objects_stay else []),
                "        _pf_undo_.clear();",
                "        _pf_active_ = true;",
                "        return Snapshot{_pf_generation_};",
                "    }",
                "    // Nothing goes back to the checkpoint any more.",
                "    void bar_over() {",
                "        _pf_undo_.clear();",
                "        _pf_active_ = false;",
                "    }",
                "    uint64_t generation() const { return _pf_generation_; }",
                *([
                    "    uint64_t opening() const { return _pf_opening_; }",
                    "    void bar_goes_on() { _pf_bar_goes_on_ = true; }",
                ] if new_objects_stay else []),
                "    // `take` takes the checkpoint of a loaded run anew.",
                "    template <typename _PFTake>",
                "    void take_again(_PFTake take) {",
                *([
                    "        // It gets the number that it had, and the running bar opened with the",
                    "        // same one as before.",
                    "        const uint64_t opening = _pf_opening_;",
                    "        --_pf_generation_;",
                ] if new_objects_stay else []),
                *object_lines(
                    "        // No object is freed here. What a run saves depends on its bars alone, never",
                    "        // on how often it was stopped.",
                    "        const Look look = between;",
                    "        between.next = std::numeric_limits<uint64_t>::max();",
                ),
                "        take();",
                *object_lines("        between = look;"),
                *(["        _pf_opening_ = opening;"] if new_objects_stay else []),
                "    }",
                "    bool active() const { return _pf_active_; }",
                "    bool empty() const { return _pf_undo_.empty(); }",
                *object_lines(
                    "    // A collection passes every place that can hold an object, however few",
                    "    // objects are new. The next one waits for two new places for each of",
                    "    // these, so that the walks stay a small share of the making. A new object",
                    "    // is one place, and one more for each 16 numbers of its lists. What is new",
                    "    // is then at most twice what the last collection passed and kept (at least",
                    "    // 4,096 places), plus what is made between two looks.",
                    "    //",
                    "    // A look belongs to the function that runs, and one to the time between two",
                    "    // calculations. The functions above can hold any object that is older than",
                    "    // the running one, so these stay. They count for the mark of its own look",
                    "    // only: the one that can free them must not wait longer because of them.",
                    "    struct Look {",
                    "        uint64_t older = 0;  // so many objects were made before it",
                    "        uint64_t seen = 0;   // so many at its last collection",
                    "        uint64_t next = 0;   // so many when it is due again",
                    "        std::size_t mark = 4096;  // places that are new at its next collection",
                    *saved_line("Look", ["older", "seen", "next", "mark"], pad="        "),
                    "    };",
                    "    Look between;",
                    "    uint64_t made() const { return _pf_made_; }",
                    "    uint64_t next_number() { return ++_pf_made_; }",
                    "    Look look_from_here(bool weigh) const {",
                    "        return Look{_pf_made_, _pf_made_, _pf_made_ + (weigh ? 16 : _pf_mark_), _pf_mark_};",
                    "    }",
                    "    bool due(const Look& look) const { return _pf_made_ >= look.next; }",
                    "    // The new objects are weighed again when they are twice as many, or when",
                    "    // they can reach the mark.",
                    "    bool enough(Look& look, std::size_t objects, std::size_t numbers) const {",
                    "        const std::size_t places = objects + numbers / 16;",
                    "        if (places >= look.mark) return true;",
                    "        look.next = _pf_made_ + std::min<std::size_t>(",
                    "            look.mark - places, std::max<std::size_t>(16, objects));",
                    "        return false;",
                    "    }",
                    "    void visited(std::size_t places) { _pf_visited_ += places; }",
                    "    void collected(Look& look, std::size_t kept) {",
                    "        // An object that stays is looked into, so it is a place as well.",
                    "        _pf_mark_ = std::max<std::size_t>(4096, 2 * (_pf_visited_ + kept));",
                    "        _pf_visited_ = 0;",
                    "        look.mark = _pf_mark_;",
                    "        look.seen = _pf_made_;",
                    "        look.next = _pf_made_ + 16;",
                    "    }",
                    "    // What one of the objects that hold a list answers for.",
                    "    template <typename _PFList>",
                    "    static std::size_t part_of(const std::shared_ptr<_PFList>& list) {",
                    "        return list ? list->size() / static_cast<std::size_t>(list.use_count()) : 0;",
                    "    }",
                    "    // What a name of the running function holds. A small value goes by itself:",
                    "    // the name then needs no address.",
                    "    template <typename _PFValue>",
                    "    static std::conditional_t<",
                    "        (std::is_trivially_copyable_v<_PFValue> && sizeof(_PFValue) <= 16),",
                    "        _PFValue, const _PFValue&> held(const _PFValue& value) { return value; }",
                    "    // What a name refers to. If something else holds it, only the place counts:",
                    "    // the object that it belongs to stays. A value of its own is looked into.",
                    "    template <typename _PFValue>",
                    "    static const void* referred(const _PFValue& value) { return &value; }",
                    "    template <typename _PFValue>",
                    "    static const _PFValue& referred(const _PFValue&& value) { return value; }",
                ),
                "    void record(uint64_t generation, std::function<void()> undo) {",
                "        if (!_pf_active_ || generation != _pf_generation_) {",
                '            _PF_ENGINE_INVARIANT("invalid UDT undo generation", std::runtime_error);',
                "        }",
                "        _pf_undo_.push_back(std::move(undo));",
                "    }",
                "    void restore(const Snapshot& snapshot) {",
                "        if (!_pf_active_ || snapshot.generation != _pf_generation_) {",
                '            _PF_ENGINE_INVARIANT("invalid UDT coordinator checkpoint token", std::runtime_error);',
                "        }",
                "        for (auto entry = _pf_undo_.rbegin();",
                "                entry != _pf_undo_.rend(); ++entry) (*entry)();",
                "        _pf_undo_.clear();",
                "    }",
                *([
                    "    // While the lines of a request run, its objects and the chart's have",
                    "    // changed places.",
                    f"    friend void swap({self._udt_undo_coordinator_cpp_name}& one,",
                    f"                     {self._udt_undo_coordinator_cpp_name}& other) noexcept {{",
                    "        std::swap(one._pf_undo_, other._pf_undo_);",
                    "        std::swap(one._pf_generation_, other._pf_generation_);",
                    "        std::swap(one._pf_active_, other._pf_active_);",
                    *(["        std::swap(one._pf_opening_, other._pf_opening_);"] if new_objects_stay else []),
                    *object_lines(*(
                        f"        std::swap(one.{member}, other.{member});" for member in (
                            "_pf_mark_", "_pf_visited_", "_pf_made_", "between"))),
                    "    }",
                ] if change_places else ()),
                "};",
                "",
                "template <typename _PFHandle, typename _PFRecord>",
                f"class {self._udt_arena_template_cpp_name} {{",
                f"    using _PFRecordTraits = {self._checkpoint_traits_cpp_name}<_PFRecord>;",
                "    using _PFRecordSnapshot = typename _PFRecordTraits::snapshot_type;",
                "    struct _PFSlot {",
                "        _PFRecord value;",
                "        uint64_t logged_generation = 0;",
                *(["        uint64_t opening = 0;  // of the bar that made the object"] if new_objects_stay else []),
                *(["        bool stays = false;"] if varip_collections else []),
                *object_lines(
                    "        bool live = true;",
                    "        bool reached = false;",
                    "        uint64_t number = 0;  // in the order in which all objects are made",
                ),
                *saved_line(
                    "_PFSlot", ["value", *(["opening"] if new_objects_stay else [])],
                    "// not saved: logged_generation, a loaded run takes its checkpoint anew",
                    *(["// not saved: stays, forgotten once a calculation has been taken back"]
                      if varip_collections else []),
                    *object_lines(
                        "visit(self.live);",
                        "// not saved: reached, a mark that no collection leaves behind",
                        "visit(self.number);"),
                    pad="        "),
                "    };",
                "    std::deque<_PFSlot> _pf_records_;",
                *(["    std::vector<_PFSlot*> _pf_staying_;"] if varip_collections else []),
                f"    {self._udt_undo_coordinator_cpp_name}* _pf_coordinator_;",
                "    std::size_t _pf_checkpoint_size_ = 0;",
                "    uint64_t _pf_checkpoint_generation_ = 0;",
                "    bool _pf_checkpoint_active_ = false;",
                *object_lines(
                    "    std::vector<int32_t> _pf_used_;     // in the order they were given out",
                    "    std::size_t _pf_checkpoint_used_ = 0;",
                    "    uint64_t _pf_checkpoint_made_ = 0;",
                    "    std::vector<int32_t> _pf_free_;     // the last one is given out next",
                    "    std::vector<int32_t> _pf_pending_;  // reached, but not looked into yet",
                    "",
                    "    void note_made(int32_t id) {",
                    "        _pf_records_[static_cast<std::size_t>(id)].number =",
                    "            _pf_coordinator_->next_number();",
                    "        _pf_used_.push_back(id);",
                    "    }",
                    "    // Where the objects in use begin that have a higher number.",
                    "    std::size_t younger(uint64_t number) const {",
                    "        const auto place = std::partition_point(",
                    "            _pf_used_.begin(), _pf_used_.end(), [&](int32_t id) {",
                    "                return _pf_records_[static_cast<std::size_t>(id)].number <= number;",
                    "            });",
                    "        return static_cast<std::size_t>(place - _pf_used_.begin());",
                    "    }",
                    "    void empty_slot(int32_t id) {",
                    "        auto& slot = _pf_records_[static_cast<std::size_t>(id)];",
                    "        // An empty text assigned to a long one may keep its memory. A swap",
                    "        // gives it back.",
                    "        _PFRecord freed{};",
                    "        std::swap(slot.value, freed);",
                    "        slot.logged_generation = 0;",
                    "        slot.live = false;",
                    "    }",
                    "    // Every read and every write of a field would ask this, so only a",
                    "    // program that is built for a test does.",
                    "#ifdef _PF_OBJECTS_CHECKED",
                    "    void check_live(int32_t id) const {",
                    "        if (_pf_records_[static_cast<std::size_t>(id)].live) return;",
                    '        _PF_ENGINE_INVARIANT("a freed object was used", std::runtime_error);',
                    "    }",
                    "#endif",
                ),
                "",
                "    void capture(std::size_t index) {",
                "        if (!_pf_coordinator_->active()) return;",
                "        auto& slot = _PF_INVARIANT_AT(_pf_records_, index);",
                "        if (slot.logged_generation",
                "                == _pf_checkpoint_generation_) return;",
                *([
                    "        // Made since the bar opened, it has nothing to go back to.",
                    "        if (slot.opening == _pf_coordinator_->opening()) return;",
                ] if new_objects_stay else object_lines(
                    "        // An object of this calculation goes when it is taken back, so only a",
                    "        // list that others hold as well has to be put right.",
                    "        if (slot.number > _pf_checkpoint_made_",
                    "                && _PFRecordTraits::alone(slot.value)) return;",
                )),
                "        auto snapshot = _PFRecordTraits::take(slot.value);",
                "        _pf_coordinator_->record(_pf_checkpoint_generation_,",
                "            [this, index, snapshot = std::move(snapshot)]() mutable {",
                "                auto& restore_slot = _PF_INVARIANT_AT(_pf_records_, index);",
                f"                {unless_it_stays}_PFRecordTraits::restore(restore_slot.value, snapshot);",
                "                restore_slot.logged_generation = 0;",
                *([] if new_objects_stay else object_lines(
                    "                // It was freed in the calculation that is taken back.",
                    "                if (!restore_slot.live) empty_slot(static_cast<int32_t>(index));",
                )),
                "            });",
                "        slot.logged_generation = _pf_checkpoint_generation_;",
                "    }",
                *saved_line(
                    self._udt_arena_template_cpp_name, ["_pf_records_"],
                    "// not saved: _pf_coordinator_, the constructor names it",
                    *(["// not saved: _pf_staying_, empty once a calculation has been taken back"]
                      if varip_collections else []),
                    *(f"// not saved: {member}, a loaded run takes its checkpoint anew"
                      for member in ("_pf_checkpoint_size_", "_pf_checkpoint_generation_",
                                     "_pf_checkpoint_active_")),
                    *object_lines(
                        *(f"visit(self.{member});"
                          for member in ("_pf_used_", "_pf_free_", "_pf_pending_")),
                        *(f"// not saved: {member}, a loaded run takes its checkpoint anew"
                          for member in ("_pf_checkpoint_used_", "_pf_checkpoint_made_")))),
                "public:",
                "    struct Snapshot {",
                "        uint64_t generation;",
                "        std::size_t size;",
                "    };",
                "",
                f"    explicit {self._udt_arena_template_cpp_name}(",
                f"            {self._udt_undo_coordinator_cpp_name}* coordinator)",
                "            : _pf_coordinator_(coordinator) {",
                "        if (!_pf_coordinator_)",
                '            _PF_ENGINE_INVARIANT("UDT arena requires undo coordinator", std::invalid_argument);',
                "    }",
                f"    {self._udt_arena_template_cpp_name}(",
                f"        const {self._udt_arena_template_cpp_name}&) = delete;",
                f"    {self._udt_arena_template_cpp_name}& operator=(",
                f"        const {self._udt_arena_template_cpp_name}&) = delete;",
                f"    {self._udt_arena_template_cpp_name}(",
                f"        {self._udt_arena_template_cpp_name}&&) = delete;",
                f"    {self._udt_arena_template_cpp_name}& operator=(",
                f"        {self._udt_arena_template_cpp_name}&&) = delete;",
                "",
                "    void reset_for_run() {",
                *(["        _pf_staying_.clear();"] if varip_collections else []),
                "        _pf_records_.clear();",
                "        _pf_checkpoint_size_ = 0;",
                "        _pf_checkpoint_generation_ = 0;",
                "        _pf_checkpoint_active_ = false;",
                *object_lines(
                    "        _pf_used_.clear();",
                    "        _pf_checkpoint_used_ = 0;",
                    "        _pf_checkpoint_made_ = 0;",
                    "        _pf_free_.clear();",
                    "        _pf_pending_.clear();",
                ),
                "        // The arena remains attached to its original coordinator.",
                "    }",
                "",
                "    _PFHandle create(_PFRecord value) {",
                *object_lines(
                    "        // With the check, a freed slot is never given out again.",
                    "#ifndef _PF_OBJECTS_CHECKED",
                    "        if (!_pf_free_.empty()) {",
                    "            const int32_t id = _pf_free_.back();",
                    "            _pf_free_.pop_back();",
                    "            auto& slot = _pf_records_[static_cast<std::size_t>(id)];",
                    "            slot.value = std::move(value);",
                    "            slot.live = true;",
                    *(["            slot.opening = _pf_coordinator_->opening();"] if new_objects_stay else []),
                    "            note_made(id);",
                    "            return _PFHandle{id};",
                    "        }",
                    "#endif",
                ),
                "        if (_pf_records_.size() > static_cast<std::size_t>(",
                "                std::numeric_limits<int32_t>::max())) {",
                '            _PF_LIMIT_STOP("udt_objects", 2147483647LL, "UDT object-ID capacity exceeded");',
                "        }",
                "        const auto id = static_cast<int32_t>(_pf_records_.size());",
                f"        _pf_records_.push_back(_PFSlot{{std::move(value), {made_in}}});",
                *object_lines("        note_made(id);"),
                "        return _PFHandle{id};",
                "    }",
                *([
                    "    _PFHandle create_na(_PFRecord value) {",
                    "        return _PFHandle{-2 - create(std::move(value)).__pf_id};",
                    "    }",
                ] if waiting else ()),
                "    _PFHandle copy(_PFHandle value) {",
                "        return create(static_cast<const "
                f"{self._udt_arena_template_cpp_name}&>(*this).get(value));",
                "    }",
                "    _PFRecord& get(_PFHandle value) {",
                "        if (value.__pf_id < 0",
                "                || static_cast<std::size_t>(value.__pf_id) >= _pf_records_.size()) {",
                '            _PF_NA_STOP("udt_object", "UDT access on na or invalid object ID");',
                "        }",
                *object_lines(
                    "#ifdef _PF_OBJECTS_CHECKED",
                    "        check_live(value.__pf_id);",
                    "#endif",
                ),
                "        const auto index = static_cast<std::size_t>(value.__pf_id);",
                "        capture(index);",
                "        return _pf_records_[index].value;",
                "    }",
                "    const _PFRecord& get(_PFHandle value) const {",
                "        if (value.__pf_id < 0",
                "                || static_cast<std::size_t>(value.__pf_id) >= _pf_records_.size()) {",
                '            _PF_NA_STOP("udt_object", "UDT access on na or invalid object ID");',
                "        }",
                *object_lines(
                    "#ifdef _PF_OBJECTS_CHECKED",
                    "        check_live(value.__pf_id);",
                    "#endif",
                ),
                "        return _pf_records_[static_cast<std::size_t>(value.__pf_id)].value;",
                "    }",
                "    const _PFRecord& read(_PFHandle value) const {",
                "        return get(value.__pf_id < -1 ? _PFHandle{-2 - value.__pf_id} : value);"
                if waiting else "        return get(value);",
                "    }",
                "    std::size_t size() const { return _pf_records_.size(); }",
                *([
                    "    // Said before a calculation is taken back, and forgotten after that.",
                    "    void mark_stays(_PFHandle value, bool stays) {",
                    "        if (value.__pf_id < 0) return;",
                    "        auto& slot = _PF_INVARIANT_AT(",
                    "            _pf_records_, static_cast<std::size_t>(value.__pf_id));",
                    "        if (stays && !slot.stays) _pf_staying_.push_back(&slot);",
                    "        slot.stays = stays;",
                    "    }",
                ] if varip_collections else []),
                *object_lines(
                    "    std::size_t used() const { return _pf_used_.size(); }",
                    "    // How many objects in use were made after so many, and how many numbers",
                    "    // stand in their lists.",
                    "    std::size_t used_after(uint64_t number) const {",
                    "        return _pf_used_.size() - younger(number);",
                    "    }",
                    "    std::size_t numbers_after(uint64_t number) const {",
                    "        std::size_t sum = 0;",
                    "        for (std::size_t at = younger(number); at < _pf_used_.size(); ++at)",
                    "            sum += _PFRecordTraits::numbers(",
                    "                _pf_records_[static_cast<std::size_t>(_pf_used_[at])].value);",
                    "        return sum;",
                    "    }",
                    "    // A collection: reach() what the script holds, look into each object",
                    "    // that next_reached() gives, then free the others.",
                    "    void reach_older(uint64_t number) {",
                    "        for (std::size_t at = younger(number); at > 0; --at)",
                    "            reach(_PFHandle{_pf_used_[at - 1]});",
                    "    }",
                    "    // The object that a reference leads into, or to a list of. An older one",
                    "    // stays anyway.",
                    "    bool reach_owner(uint64_t number, const void* place) {",
                    "        const std::less<const void*> before{};",
                    "        for (std::size_t at = younger(number); at < _pf_used_.size(); ++at) {",
                    "            const int32_t id = _pf_used_[at];",
                    "            const auto& value = _pf_records_[static_cast<std::size_t>(id)].value;",
                    "            if ((before(place, &value) || !before(place, &value + 1))",
                    "                    && !_PFRecordTraits::lends(value, place)) continue;",
                    "            reach(_PFHandle{id});",
                    "            return true;",
                    "        }",
                    "        return false;",
                    "    }",
                    "    void reach(_PFHandle value) {",
                    *([
                        "        // An object that a request has not given yet names its record as well.",
                        "        if (value.__pf_id < -1) value.__pf_id = -2 - value.__pf_id;",
                    ] if waiting else ()),
                    "        if (value.__pf_id < 0",
                    "                || static_cast<std::size_t>(value.__pf_id) >= _pf_records_.size()) return;",
                    "        auto& slot = _pf_records_[static_cast<std::size_t>(value.__pf_id)];",
                    "        if (!slot.live || slot.reached) return;",
                    "        slot.reached = true;",
                    "        _pf_pending_.push_back(value.__pf_id);",
                    "    }",
                    "    const _PFRecord* next_reached() {",
                    "        if (_pf_pending_.empty()) return nullptr;",
                    "        const int32_t id = _pf_pending_.back();",
                    "        _pf_pending_.pop_back();",
                    "        return &_pf_records_[static_cast<std::size_t>(id)].value;",
                    "    }",
                    "    std::size_t free_unreached() {",
                    "        _pf_pending_.clear();",
                    "        std::size_t kept = 0;",
                    "        for (const int32_t id : _pf_used_) {",
                    "            auto& slot = _pf_records_[static_cast<std::size_t>(id)];",
                    "            if (slot.reached) {",
                    "                slot.reached = false;",
                    "                _pf_used_[kept++] = id;",
                    "            } else {",
                    "                empty_slot(id);",
                    "                _pf_free_.push_back(id);",
                    "            }",
                    "        }",
                    "        _pf_used_.resize(kept);",
                    "        return kept;",
                    "    }",
                ),
                "    _PFRecord& record_at(std::size_t index) {",
                "        capture(index);",
                "        return _PF_INVARIANT_AT(_pf_records_, index).value;",
                "    }",
                "    const _PFRecord& record_at(std::size_t index) const {",
                "        return _PF_INVARIANT_AT(_pf_records_, index).value;",
                "    }",
                "    Snapshot snapshot() {",
                "        if (!_pf_coordinator_->active()) {",
                '            _PF_ENGINE_INVARIANT("UDT coordinator checkpoint is not active", std::runtime_error);',
                "        }",
                "        _pf_checkpoint_generation_ = _pf_coordinator_->generation();",
                "        _pf_checkpoint_size_ = _pf_records_.size();",
                *object_lines(
                    "        _pf_checkpoint_used_ = _pf_used_.size();",
                    "        _pf_checkpoint_made_ = _pf_coordinator_->made();",
                ),
                "        _pf_checkpoint_active_ = true;",
                "        return Snapshot{_pf_checkpoint_generation_,",
                "                        _pf_checkpoint_size_};",
                "    }",
                "    void restore(const Snapshot& snapshot) {",
                "        if (!_pf_checkpoint_active_",
                "                || snapshot.generation != _pf_checkpoint_generation_",
                "                || snapshot.generation != _pf_coordinator_->generation()",
                "                || snapshot.size != _pf_checkpoint_size_",
                "                || _pf_records_.size() < snapshot.size",
                "                || !_pf_coordinator_->empty()) {",
                '            _PF_ENGINE_INVARIANT("invalid UDT checkpoint token", std::runtime_error);',
                "        }",
                *([
                    "        for (auto* slot : _pf_staying_) slot->stays = false;",
                    "        _pf_staying_.clear();",
                ] if varip_collections else []),
                *([] if new_objects_stay else [
                    *object_lines(
                        "        // The slots that are new since then end here, the free ones as well.",
                        "        if (_pf_records_.size() > snapshot.size)",
                        "            _pf_free_.erase(std::remove_if(_pf_free_.begin(), _pf_free_.end(),",
                        "                [&](int32_t id) { return static_cast<std::size_t>(id) >= snapshot.size; }),",
                        "                _pf_free_.end());",
                        "        // A slot taken from the free ones goes back in the same order, so the",
                        "        // next calculation is given the same numbers. If the one that is taken",
                        "        // back freed objects itself, they can be others: no script sees them.",
                        "        for (; _pf_used_.size() > _pf_checkpoint_used_; _pf_used_.pop_back()) {",
                        "            const int32_t id = _pf_used_.back();",
                        "            if (static_cast<std::size_t>(id) >= snapshot.size) continue;",
                        "            empty_slot(id);",
                        "            _pf_free_.push_back(id);",
                        "        }",
                    ),
                    "        _pf_records_.resize(snapshot.size);",
                ]),
                "    }",
                *([
                    "    // Each arena stays attached to its own coordinator, whose contents",
                    "    // change places too.",
                    f"    friend void swap({self._udt_arena_template_cpp_name}& one,",
                    f"                     {self._udt_arena_template_cpp_name}& other) noexcept {{",
                    "        std::swap(one._pf_records_, other._pf_records_);",
                    "        std::swap(one._pf_checkpoint_size_, other._pf_checkpoint_size_);",
                    "        std::swap(one._pf_checkpoint_generation_, other._pf_checkpoint_generation_);",
                    "        std::swap(one._pf_checkpoint_active_, other._pf_checkpoint_active_);",
                    *object_lines(
                        "        std::swap(one._pf_used_, other._pf_used_);",
                        "        std::swap(one._pf_checkpoint_used_, other._pf_checkpoint_used_);",
                        "        std::swap(one._pf_checkpoint_made_, other._pf_checkpoint_made_);",
                        "        std::swap(one._pf_free_, other._pf_free_);",
                        "        std::swap(one._pf_pending_, other._pf_pending_);",
                    ),
                    "    }",
                ] if change_places else ()),
                "};",
                "",
            ])

        # Drawing field names per record are pre-computed in __init__ as
        # ``self._udt_omitted_fields`` so visit_expr / visit_stmt can consult
        # the same map.  Authored field defaults are evaluated by ``Type.new``
        # at the call site; record declarations use only inert typed defaults so
        # bar/TA expressions never leak into namespace-scope C++ initializers.
        if self._array_ids:
            # Both record layouts and the rollback traits can use the ID.
            self._emit_collection_history_helper(lines)
        if self._udt_has_array_fields():
            lines.append(UDT_ARRAY_FIELD_CPP)
        if self._retained_alias_plan:
            lines.append(self._retained_alias_plan.runtime())
        from .array_field_width import timestamp_array_fields
        timestamp_fields = timestamp_array_fields(self)
        # Each record's emitted fields with their C++ types (object_memory.py).
        self._udt_record_fields: dict[str, list[tuple[str, str]]] = {}
        for type_name, fields in self._udt_defs.items():
            record_type = self._udt_record_cpp_type(type_name)
            record_fields = self._udt_record_fields[type_name] = []
            lines.append(f"struct {record_type} {{")
            field_specs = self._udt_field_type_specs.get(type_name, {})
            omitted = self._udt_omitted_fields.get(type_name, set())
            for f in fields:
                if f.name in omitted:
                    continue
                spec = field_specs.get(f.name) or self._type_spec_from_hint_name(f.type_name)
                if (type_name, f.name) in timestamp_fields:
                    spec = TypeSpec.array(TypeSpec.primitive("int64"))
                array_field = self._udt_array_field_cpp(spec, type_name, f.name)
                if array_field is not None:
                    lines.append(f"    {array_field} {self._safe_name(f.name)} = {array_field}();")
                    record_fields.append((self._safe_name(f.name), array_field))
                    continue
                cpp_type = self._type_spec_to_cpp(spec)
                if cpp_type == "int":
                    cpp_type = "int64_t"
                cpp_type = self._index_int_type(cpp_type, (type_name, f.name))
                # An omitted field without a default keeps this initializer.
                # Use the member's final type: an int can live in a double,
                # and widening na<int>() does not give na<int64_t>().
                if (type_name, f.name) in self._udt_implicit_na_fields:
                    default = f"na<{cpp_type}>()"
                else:
                    default = self._default_for_spec(spec)
                lines.append(f"    {cpp_type} {self._safe_name(f.name)} = {default};")
                record_fields.append((self._safe_name(f.name), cpp_type))
            if record_fields:
                lines.extend(saved_line(record_type, [name for name, _cpp in record_fields]))
            lines.append("};")
            lines.append("")

        if (self._array_ids or self._uses_map or self._uses_matrix or self._udt_defs
                or self._uses_array_slice_views or self._retained_alias_plan
                or self._points_have_names):
            self._emit_handle_checkpoint_traits(lines)

        # 1c. Enum constants + string tables for str.tostring(enumVar)
        for enum_name, members in self._enum_defs.items():
            safe_enum_name = self._safe_name(enum_name)
            for i, member in enumerate(members):
                lines.append(
                    f'const int {safe_enum_name}_{self._safe_name(member)} = {i};'
                )
            strs = self._enum_member_strings.get(enum_name)
            if strs and len(strs) == len(members):
                parts = ", ".join(self._cpp_std_string(s) for s in strs)
                lines.append(
                    f"static const std::string {safe_enum_name}_str_values[] = {{{parts}}};"
                )
            lines.append("")

        # The history of an array or a matrix variable: its support types
        # (pineforge_codegen/collection_history.py), emitted only for a script
        # that reads one.
        if not self._array_ids:
            self._emit_collection_history_helper(lines)

        if self._observed_table_types is not None:
            lines.extend([*TABLES_CPP.splitlines(), ""])

        # 2. Open class
        strategy_class_at = len(lines)
        lines.append("class GeneratedStrategy : public pineforge::source::PineStrategyHost {")
        lines.append("public:")
        _script_state_decl_start = len(lines)
        if self._points_have_names:
            lines.append("    _PFPoints _pf_points_;")
        if self._bar_names_cpp is not None:
            lines.append(f"    {self._array_bar_cpp}::Names {self._bar_names_cpp};")
        for source, member in self._retained_alias_plan.sources.items():
            spec = self._widen_array_spec_for_name(
                source, self._array_spec_for_name(source))
            manager_cpp = self._retained_alias_plan.manager_cpp(self, spec)
            lines.append(f"    {manager_cpp} {member};")
        for field_cpp, member in self._retained_alias_plan.copies.items():
            lines.append(
                f"    {self._retained_alias_plan.copies_manager_cpp(field_cpp)} {member};")
        if self._array_journal_members:
            lines.append(f"    {self._array_journal_cpp_name} {self._array_journal_member_name};")

        # One strategy-local undo coordinator gives every UDT arena a single
        # reverse first-touch order. This is required when records from distinct
        # authored UDT types shallow-share the same map or matrix identity.
        if self._udt_defs:
            lines.append(
                f"    {self._udt_undo_coordinator_cpp_name} "
                f"{self._udt_undo_coordinator_member_name};"
            )

        # Per-type object stores precede every handle-bearing script member.
        # COOF rollback therefore replays the coordinator, truncates arenas,
        # then rebinds ordinary variables, arrays and matrices in that order.
        for type_name in self._udt_defs:
            lines.append(
                f"    {self._udt_arena_cpp_type(type_name)} "
                f"{self._udt_arena_member_name(type_name)}"
                f"{{&{self._udt_undo_coordinator_member_name}}};"
            )
        
        # request.security state
        for item in self._security_calls:
            sec_id = item["sec_id"]
            expr_node = item["expr_node"]
            # Keep the result's declared shape for the emitted helper method,
            # but an unreachable evaluator has no payload state to allocate,
            # and the lines of a request bring theirs (codegen/requested_run.py).
            state_item = (item if not item.get("dead") and item.get("own_lines") is None else
                          {**item, "expr_node": None, "mutable_globals": [], "lines_above": {}})
            state_expr = state_item["expr_node"]
            self._security_arg_inventory[sec_id] = self._security_argument_inventory(state_item)
            self._security_arg_history_sec = sec_id
            self._active_security_lines_above = state_item.get("lines_above") or {}
            self._security_arg_history_discovering = True
            self._security_refused_calls = self._security_refused_methods.setdefault(sec_id, {})
            self._validate_security_persistent_var_control_flow(state_expr)
            returns_tuple = item.get("returns_tuple", False)
            tuple_size = item.get("tuple_size", 0)
            if item.get("is_lower_tf_array"):
                # ``request.security_lower_tf`` accumulates one element per
                # synthesised sub-bar of the current chart bar; the codegen
                # emits ``std::vector<T>`` and the eval method pushes the
                # per-sub-bar value. Element type is inferred from the
                # expression.
                tuple_types = item.get("tuple_element_types", ())
                if tuple_types:
                    accumulators = ", ".join(
                        f"std::vector<{part}>"
                        for part in self._lower_tf_tuple_cpp_types(tuple_types)
                    )
                    result_type = f"std::tuple<{accumulators}>"
                else:
                    ctype = self._lower_tf_storage_cpp_type(expr_node, item["result_type"])
                    result_type = f"std::vector<{ctype}>"
                self._security_ohlc_hist_fields_by_sec[sec_id] = (
                    self._collect_security_ohlc_hist_fields(state_expr)
                )
                lines.append(
                    f"    {result_type} _req_sec_lower_tf_{sec_id}{{}};"
                )
            elif returns_tuple and tuple_size and tuple_size > 0 and isinstance(expr_node, TupleLiteral):
                hist_fields: set[str] = set()
                if state_expr is not None:
                    for el in expr_node.elements:
                        hist_fields |= self._collect_security_ohlc_hist_fields(el)
                above = state_item.get("lines_above") or {}
                for name in state_item.get("mutable_globals", []) or []:
                    for stmt in self._security_mutable_source_stmts(name, above):
                        hist_fields |= self._collect_security_ohlc_hist_fields(stmt)
                self._security_ohlc_hist_fields_by_sec[sec_id] = hist_fields
                constants = self._security_asked_constants(item)
                for i in range(len(expr_node.elements)):
                    ctype = self._request_part_cpp_type(item, i)
                    if ctype == "int" and self._security_holds_doubles(item):
                        # Other integer elements from another symbol keep
                        # their double storage and missing value.
                        ctype = "double"
                    self._request_part_cpp_types[sec_id, i] = ctype
                    if ctype.startswith("std::vector<"):
                        lines.append(f"    {ctype} _req_sec_{sec_id}_{i}{{}};")
                    else:
                        default = self._visit_expr(constants[i]) if constants else {
                            "double": "na<double>()",
                            "bool": "false",
                            "int": "na<int>()",
                            "int64_t": "na<int64_t>()",
                            "std::string": 'std::string("")',
                        }.get(ctype, self._default_for_type(ctype))
                        lines.append(
                            f"    {ctype} _req_sec_{sec_id}_{i} = {default};"
                        )
            elif returns_tuple and tuple_size and tuple_size > 0:
                self._security_ohlc_hist_fields_by_sec[sec_id] = (
                    self._collect_security_ohlc_hist_fields_for_call(state_item)
                )
                site = self._get_ta_site(expr_node)
                ta_name = self._ta_name_from_site(site) if site is not None else ""
                ctype = TA_TUPLE_RESULT_TYPES.get(
                    ta_name,
                    self._security_helper_tuple_cpp_type(
                        tuple_size,
                        item.get("tuple_element_types", ()),
                    ),
                )
                default = self._security_tuple_result_default(
                    ctype,
                    tuple_size,
                    item.get("tuple_element_types", ()),
                )
                lines.append(f"    {ctype} _req_sec_{sec_id} = {default};")
            else:
                self._security_ohlc_hist_fields_by_sec[sec_id] = (
                    self._collect_security_ohlc_hist_fields_for_call(state_item)
                )
                result = self._type_spec_from_expr(expr_node)
                if requested_whole(result):
                    # Held, cleared and handed over like a part of a tuple.
                    ctype = self._type_spec_to_cpp(result)
                    self._request_part_cpp_types[sec_id, 0] = ctype
                    lines.append(f"    {ctype} _req_sec_{sec_id}{{}};")
                else:
                    held = requested_value(item["result_type"])
                    constants = self._security_asked_constants(item)
                    first = self._visit_expr(constants[0]) if constants else held.missing
                    lines.append(f"    {held.cpp} _req_sec_{sec_id} = {first};")
            for field in sorted(self._security_ohlc_hist_fields_by_sec.get(sec_id, ())):
                ctype = self._security_bar_hist_type(field)
                lines.append(
                    f"    Series<{ctype}> {self._security_ohlc_hist_series_cpp(sec_id, field)}"
                    f"{self._series_decl_suffix((sec_id, field))};"
                )
            self._security_ta_hist_idx_by_sec[sec_id] = (
                self._collect_security_ta_hist_indices(state_expr)
            )
            for name, site_idx in self._security_ta_hist_series_names(sec_id).items():
                lines.append(
                    f"    Series<{self._security_ta_hist_type(site_idx)}> {name}"
                    f"{self._series_decl_suffix((sec_id, site_idx))};")
            self._security_one_argument_store(sec_id)
            self._emit_security_expr_hist_members(sec_id, state_expr, lines)
            # Inside the declaration-derived snapshot/reset inventory. A new
            # run reuses the explicit constructor capacity, never Series' 500.
            if not item.get("is_lower_tf_array"):
                for cell in self._security_arg_histories.get(sec_id, {}).values():
                    lines.append(f"    Series<double> {cell.member}{{{cell.capacity}}};")
            self._security_arg_history_discovering = False
            if item.get("foreign") and item.get("runtime_context"):
                # Set where the request is opened: whether that symbol's rows
                # are missing, and whether any symbol's have been so far.
                lines.append(f"    bool _pf_sec_missing_{sec_id} = false;")
                lines.append(f"    bool _pf_sec_missed_{sec_id} = false;")
            elif item.get("foreign"):
                # configure_security_evaluators() clears it when the site is
                # registered: its reads stop the run while it is set.
                lines.append(f"    bool _pf_sec_missing_{sec_id} = true;")
            if (self._ignores_larger_timeframe(sec_id) is not None
                    and not item.get("runtime_context")):
                # configure_security_evaluators() sets it where the timeframe is larger
                # than the chart's: the site is not registered then, its array na.
                lines.append(f"    bool _pf_sec_larger_{sec_id} = false;")
            for name in self._security_candle_members(sec_id):
                lines.append(f"    double {name} = na<double>();")

        self._security_arg_history_sec = None
        self._active_security_lines_above = {}
        self._security_arg_history_discovering = False
        self._security_refused_calls = {}
        # A recorded request's missing-data flag, set where it is evaluated.
        for n in range(len(self._recorded_sites())):
            lines.append(f"    bool _pf_rec_missing_{n} = true;")
        if any(map(self._value_numbers, self._security_calls)):
            lines.append("    int64_t _pf_values_given_ = 0;")
        if self._security_calls:
            # Runtime instances must observe real bucket/node allocations.
            # Static-only scripts retain their existing container declaration.
            helper_map = (
                "pineforge::OwnedUnorderedMap"
                if any(item.get("runtime_context") for item in self._security_calls)
                else "std::unordered_map"
            )
            self._security_helper_stores = self._security_helper_series_stores()
            for element, store in self._security_helper_stores.items():
                lines.append(f"    {helper_map}<std::string, Series<{element}>> {store};")

        # Security-local mutable global state for request.security
        for info in self._security_eval_info:
            for name in info.get("mutable_globals", []):
                ginfo = self._global_mutable_infos.get(name)
                if ginfo is None:
                    continue
                state_name = self._security_state_name(info["sec_id"], name)
                cpp_type = self._security_cpp_type_for_mutable(name, ginfo)
                if getattr(ginfo, "is_series", False):
                    size = self._series_decl_suffix(name, (info["sec_id"], name))
                    lines.append(f"    Series<{cpp_type}> {state_name}{size};")
                else:
                    default = self._default_for_type(cpp_type)
                    lines.append(f"    {cpp_type} {state_name} = {default};")
                if getattr(ginfo, "is_var", False):
                    saved = self._security_init_flag_name(info["sec_id"], name)
                    lines.append(f"    std::optional<{cpp_type}> {saved};")

        # 3. TA members
        precalc_members = {"_use_precalc"}
        for _ta_idx, site in enumerate(self.ctx.ta_call_sites):
            if _ta_idx in self._dead_ta_indices:
                continue
            lines.append(f"    {self._ta_member_cpp_type(site)} {site.member_name};")
            if self._ta_keeps_one_sample_per_bar(site):
                # The bar of the member's open sample (codegen/ta.py). Declared
                # here, it is rollback and run-reset state like the member.
                lines.append(f"    int {self._ta_bar_marker(site.member_name)} = -1;")
            if self._ta_site_uses_precalc(site):
                vtype = self._ta_return_type(site)
                cache = f"_precalc_{site.member_name}"
                precalc_members.add(cache)
                lines.append(f"    std::vector<{vtype}> {cache};")
        lines.append("    bool _use_precalc = false;")

        # Security evaluator TA members (cloned from expression dependencies)
        # Skip for user function call expressions — their TA deps are internal to the function
        for info in self._security_eval_info:
            for idx, variants in (info.get("ta_variants") or {}).items():
                site = self.ctx.ta_call_sites[idx]
                for variant in variants:
                    cpp_type = self._ta_security_member_cpp_type(info["sec_id"], site, variant)
                    lines.append(f"    {cpp_type} {variant['member_name']};")

        # 4. Series members for bar field history
        for field_name in sorted(self.ctx.series_bar_fields):
            lines.append(
                f"    Series<double> _s_{field_name}{self._series_decl_suffix(field_name)};")

        # 5. var/varip members (deduplicate by name)
        # Sections 5-6 and 8c-8c2 declare the script's var/varip and
        # history-read variables, whose drawing handles keep a drawing from
        # the collection; 8b's plain non-var globals do not.
        _variable_decls_start = len(lines)
        seen_var_members: set[str] = set()
        kept_arrays = self._kept_arrays_by_copy()
        for name, ptype, init_str in self.ctx.var_members:
            if name in seen_var_members:
                continue
            seen_var_members.add(name)
            if self._budget is not None:
                # _callable_var_udt_spec scans every declaration.
                self._budget.check(phase=Phase.CODEGEN)
            safe = self._safe_name(name)
            own_array = kept_arrays.get((safe, 0))  # The first copy uses the originals.
            callable_collection_spec = (
                None
                if name in self._global_collection_types
                else own_array or self._callable_var_collection_spec(name)
            )
            history_value_cpp = self._array_history_value_cpp_type(name, own_array)
            if history_value_cpp is not None:
                lines.append(f"    {history_value_cpp} {safe};")
                continue
            if callable_collection_spec is not None:
                lines.append(
                    f"    {self._type_spec_to_cpp(callable_collection_spec)} {safe};"
                )
                continue
            callable_udt_spec = self._callable_var_udt_spec(name)
            if callable_udt_spec is not None:
                handle_cpp = self._type_spec_to_cpp(callable_udt_spec)
                if safe in self._series_var_member_names:
                    # A history-read var object: its history holds the
                    # references it held (``_series_handle_cpp_type``).
                    lines.append(
                        f"    Series<{handle_cpp}> {safe}{self._series_decl_suffix(name)};")
                else:
                    lines.append(f"    {handle_cpp} {safe};")
                continue
            # Array storage follows the declaration and its inferred type.
            _init_str_s = str(init_str)
            _is_udt_ctor_init = any(
                _init_str_s.startswith(f"{u}.new") for u in self._udt_defs
            )
            # A renamed block member has an exact declaration type even
            # when the global table contains only the source spelling.
            info = self._runtime_scalar_var_init_by_member.get(name)
            exact_member_spec = self._global_collection_types.get(name)
            if info is not None and info["type_spec"] is not None:
                exact_member_spec = info["type_spec"]
            exact_array_member = (
                exact_member_spec is not None
                and exact_member_spec.kind == "array"
            )
            if exact_array_member or (not _is_udt_ctor_init and name in self._array_vars):
                self._array_vars.add(name)
                array_spec = self._widen_array_spec_for_name(
                    name, exact_member_spec or self._array_spec_for_name(name)
                )
                if name in self._retained_alias_plan.aliases:
                    lines.append(
                        f"    {self._retained_alias_plan.field_cpp(self, array_spec)} {safe};"
                    )
                    continue
                lines.append(
                    f"    {self._type_spec_to_cpp(array_spec)} {safe};"
                )
                continue
            # Detect matrix vars from init expression OR from the set
            # populated by ``_register_global_aggregate_member_types``
            # (which now also recognizes matrix-returning method calls,
            # not just ``matrix.new``).
            if name in self._matrix_specs:
                pass  # already registered upstream
            elif not _is_udt_ctor_init and "matrix.new" in str(init_str):
                self._matrix_specs[name] = TypeSpec.matrix(TypeSpec.primitive("float"))
                self._collection_types[name] = self._matrix_specs[name]
            if name in self._matrix_specs:
                lines.append(f"    {self._type_spec_to_cpp(self._matrix_specs[name])} {safe};")
                continue
            if "ta.pivot_point_levels" in str(init_str):
                lines.append(f"    std::vector<double> {safe};")
                continue
            exact_map_member = (
                exact_member_spec is not None
                and exact_member_spec.kind == "map"
            )
            if exact_map_member or (
                not _is_udt_ctor_init
                and ("map.new" in str(init_str) or name in self._map_vars)
            ):
                self._map_vars.add(name)
                map_spec = exact_member_spec or self._map_spec_for_name(name)
                lines.append(f"    {self._type_spec_to_cpp(map_spec)} {safe};")
                continue
            # Detect UDT vars. Two signals: (1) the analyzer recorded an
            # explicit UDT type annotation in ``_udt_var_types`` - this is the
            # ONLY signal when the initializer is ``na`` (``var SDZone z = na``),
            # where the inferred ``ptype`` is NA->double; (2) the init_str is a
            # ``TypeName.new(...)`` constructor. Without (1) the member would
            # decl as ``double`` and the later ``z = SDZone{...}`` would not
            # compile (assigning SDZone to double).
            init_s = str(init_str)
            # Drawing handle var member (L-N2): a ``var line x`` declares as the
            # C++ handle struct (Series<Line> when also history-referenced).
            # Drawing names are NOT in _udt_defs, so the udt branch below would
            # self-zero them to double; handle them first.
            member_udt_type = self._member_udt_type(name)
            _draw_cpp = (
                self._drawing_var_member_cpp_types.get(name)
                or DRAWING_TYPE_TO_CPP.get(member_udt_type)
            )
            if _draw_cpp is not None:
                if safe in self._series_var_member_names:
                    lines.append(
                        f"    Series<{_draw_cpp}> {safe}{self._series_decl_suffix(name)};")
                else:
                    lines.append(f"    {_draw_cpp} {safe};")
                continue
            udt_type = member_udt_type
            if udt_type not in self._udt_defs:
                udt_type = None
            if udt_type is None:
                for udt_name in self._udt_defs:
                    if init_s.startswith(f"{udt_name}.new"):
                        udt_type = udt_name
                        break
            if udt_type:
                if safe in self._series_var_member_names:
                    # A history-read var object: its history holds the
                    # references it held (``_series_handle_cpp_type``).
                    lines.append(
                        f"    Series<{self._udt_handle_cpp_type(udt_type)}> {safe}"
                        f"{self._series_decl_suffix(name)};")
                else:
                    lines.append(f"    {self._udt_handle_cpp_type(udt_type)} {safe};")
                continue
            cpp_type = self._persistent_scalar_cpp_type(name, ptype)
            # Persistent declarations have collision-safe exact member names
            # (for example ``x`` and ``x__blk1`` for sibling lexical blocks).
            # ``ctx.series_vars`` is only the legacy raw-name union, so using it
            # here can invert the storage types: the unreferenced sibling gets
            # Series<T> while the exact history-referenced sibling stays a
            # scalar.  Exact analyzer identity must win for every persistent
            # primitive, just as it already does for drawing handles above.
            if safe in self._series_var_member_names:
                lines.append(f"    Series<{cpp_type}> {safe}{self._series_decl_suffix(name)};")
            else:
                if name in self._runtime_scalar_var_init_members:
                    # A conditional declaration may not execute for many bars,
                    # while COOF rollback still value-copies every member. Give
                    # pending runtime vars a typed Pine-na sentinel so that copy
                    # is always defined; the declaration-site guard overwrites
                    # it on the first actual execution.
                    pending = self._typed_na_init("na<double>()", name, ptype)
                    lines.append(f"    {cpp_type} {safe} = {pending};")
                else:
                    lines.append(f"    {cpp_type} {safe};")

        # 6. Non-var series vars
        for name in sorted(self.ctx.series_vars):
            if (name not in self._var_names
                    or name in self._nonpersistent_series_decl_names):
                if (name in self._qualified_func_var_raw_names
                        and name in self._ordinary_global_binding_names
                        and name not in self._ordinary_global_series_names):
                    continue
                safe = self._safe_name(name)
                cpp_type = self._series_type_for(name)
                lines.append(f"    Series<{cpp_type}> {safe}{self._series_decl_suffix(name)};")

        _variable_decls = lines[_variable_decls_start:]
        # 7. Fixnan members
        for _fi_idx, site in enumerate(self.ctx.fixnan_sites):
            if _fi_idx in self._dead_fixnan_indices:
                continue
            cpp_type = self._fixnan_site_cpp_type(site)
            lines.append(f"    {cpp_type} {site.member_name} = na<{cpp_type}>();")

        # 8. Strategy series (e.g., strategy.closedtrades[1])
        strategy_samples: dict[str, str] = {}
        for svar, access in sorted(self._strategy_series_vars.items()):
            value = self._visit_expr(access)
            cpp_type = "double"
            pine_type = sigs.get_variable_type("strategy", access.member)
            if pine_type == PineType.INT:
                cpp_type = "int"
            elif pine_type == PineType.STRING:
                cpp_type = "std::string"
            lines.append(
                f"    Series<{cpp_type}> {svar}{self._series_decl_suffix(access.member)};")
            strategy_samples[svar] = value

        # 8. Other built-in variables with a dot read at an offset at the top
        #    level: one Series each, pushed on every chart bar (emit_top.py).
        for name in sorted(self._chart_histories):
            size = self._series_decl_suffix(name.rpartition(".")[2])
            lines.append(f"    Series<{self._builtin_history_type(name)}> "
                         f"{self._session_history_member(name)}{size};")

        # 8a. Synthetic temporary history.  Unlike the legacy function-local
        # static buffers, these members are value-copyable rollback state and
        # have one identity per source site / emitted UDF variant.
        for info in self._inline_history_members:
            lines.append(
                f"    Series<{info['cpp_type']}> {info['member_name']}"
                f"{self._series_decl_suffix(info['series'])};"
            )
            clock = self._inline_history_bar_members.get(info["member_name"])
            if clock is not None:
                lines.append(f"    int {clock} = -1;")

        # 8b. Global-scope non-var declarations as class members
        #     (so user-defined functions can reference them)
        seen_global = set()
        for name, _ in self.ctx.global_var_decls:
            if name in self._security_selection_local_members:
                continue
            exact_scalar_override = (
                name in self._qualified_func_var_raw_names
                and name in self._ordinary_global_binding_names
                and name not in self._ordinary_global_series_names
            )
            if (name in seen_global
                    or (name in self.ctx.series_vars and not exact_scalar_override)
                    or name in self._var_names):
                continue
            seen_global.add(name)
            safe = self._safe_name(name)
            
            history_value_cpp = self._array_history_value_cpp_type(name)
            if history_value_cpp is not None:
                lines.append(f"    {history_value_cpp} {safe};")
            elif name in self._matrix_specs:
                lines.append(f"    {self._type_spec_to_cpp(self._matrix_specs[name])} {safe};")
            elif name in self._array_vars:
                lines.append(f"    {self._type_spec_to_cpp(self._array_spec_for_name(name))} {safe};")
            elif name in self._map_vars:
                lines.append(f"    {self._type_spec_to_cpp(self._map_spec_for_name(name))} {safe};")
            elif self._member_udt_type(name) is not None:
                # Non-var global of UDT type — declare as the struct so
                # downstream method dispatch works: ``s.score()`` after
                # ``s = samples.get(0)`` (an array's element) or
                # ``s = make(close)`` (a function that returns an object).
                udt_t = self._member_udt_type(name)
                # Drawing handle global (L-N6 / U): map line/box/label/linefill
                # to the C++ handle struct (the default is na, id=-1). A table
                # uses a numeric handle, as in an array.
                udt_cpp = self._type_spec_to_cpp(TypeSpec.udt(udt_t))
                lines.append(f"    {udt_cpp} {safe} = {udt_cpp}{{}};")
            else:
                cpp_type = self._plain_member_types[None, name]
                default = self._default_for_type(cpp_type)
                lines.append(f"    {cpp_type} {safe} = {default};")

        _variable_decls_start = len(lines)
        # 8c. Cloned var/series members for per-call-site function variants
        #     Same pattern as TA member cloning: each call site gets its own copy
        emitted_clones: set[str] = set()
        for (fname, cs_idx), remap in sorted(self._func_cs_var_remap.items()):
            if cs_idx == 0:
                continue  # cs0 uses originals
            for orig_safe, cloned_safe in remap.items():
                if cloned_safe in emitted_clones:
                    continue  # already declared by another function's clone
                emitted_clones.add(cloned_safe)
                self._emit_cloned_var_decl(
                    orig_safe, cloned_safe, lines, owner_func=fname,
                    own_array=kept_arrays.get((orig_safe, cs_idx)),
                )

        # 8c2. Fresh var members for context-sensitive helper instances (nested
        #      helpers reached through >1 distinct call path). Each fresh instance
        #      gets its OWN scalar/series state so two paths never collide.
        types_of_fresh = {
            fresh_safe: instance["type_call_site_idx"]
            for instance in self._fresh_instances
            for fresh_safe in instance["var_remap"].values()}
        for owner_func, orig_safe, fresh_safe in self._fresh_var_members:
            if fresh_safe in emitted_clones:
                continue
            emitted_clones.add(fresh_safe)
            self._emit_cloned_var_decl(
                orig_safe, fresh_safe, lines, owner_func=owner_func,
                own_array=kept_arrays.get((orig_safe, types_of_fresh.get(fresh_safe))),
            )

        _variable_decls = _variable_decls + lines[_variable_decls_start:]
        self._drawing_pins = self._drawing_pin_members(_variable_decls)

        # 8c3. Fresh fixnan members for context-sensitive helper instances.
        #      Each fresh instance gets its OWN previous-value member so two
        #      call paths never share fixnan state (mirrors 8c2 for vars).
        for orig_site, fresh_safe in self._fresh_fixnan_members:
            if fresh_safe in emitted_clones:
                continue
            emitted_clones.add(fresh_safe)
            cpp_type = self._fixnan_site_cpp_type(orig_site)
            lines.append(f"    {cpp_type} {fresh_safe} = na<{cpp_type}>();")

        # 8d. Drawing-objects-as-data arenas (gated on _uses_drawing so
        #     non-drawing strategies emit byte-identical C++). Each arena is a
        #     per-strategy member, reset by prepare_script_run. The arenas never
        #     evict: the generated collectors apply the strategy() header's
        #     max_*_count the way TradingView does (default 50; see
        #     DRAWING_LIFETIME_CPP and, for linefills, LINEFILL_CPP). They
        #     keep nothing of a deleted drawing unless the script copies its
        #     kind (_settle_drawing_arenas); of a polyline, one byte.
        if self._uses_drawing:
            lines.append("    DrawingArena<LineRec> _pf_lines_{_PF_DRAWING_STANDING};")
            lines.append("    DrawingArena<BoxRec> _pf_boxes_{_PF_DRAWING_STANDING};")
            lines.append("    DrawingArena<LabelRec> _pf_labels_{_PF_DRAWING_STANDING};")
            lines.append("    DrawingArena<LinefillRec> _pf_linefills_{_PF_DRAWING_STANDING};")
        if self._makes_linefills:
            lines.append("    int _pf_filled_line_ = -1;")
        if self._uses_polyline:
            lines.append("    DrawingArena<_PFPolylineRec> _pf_polylines_{_PF_DRAWING_UNBOUNDED};")
        if self._observed_table_types is not None:
            lines.append("    _PFTables _pf_tables_;")

        # 8e. The copies an array or a matrix variable's executions left
        #     (pineforge_codegen/collection_history.py).
        self._emit_history_version_clock(lines)
        self._emit_local_array_history_members(lines)
        for variable in self._collection_history_variables():
            lines.append(
                f"    {self._collection_history_class(variable)}<{self._collection_history_cpp_type(variable)}> "
                f"{self._collection_history_member(variable)}"
                f"{self._collection_history_capacity(variable)};"
            )

        # 9. _var_initialized flag, and the one of the ``varip`` first values
        # that stand in the same block
        if self.ctx.var_members:
            lines.append("    bool _var_initialized = false;")
            if self._varip_first_bar_members():
                lines.append("    bool _varip_initialized = false;")
            self._varip_histories = {
                member for storages in self._varip_storages().values()
                if storages & self._series_var_member_names for member in storages
            }
            if self._varip_histories:
                lines.append("    int _varip_bar = -1;")

        # 9a. Per-member flags for primitive runtime ``var`` / ``varip``
        # initializers. Unlike the global aggregate/Series latch above, these
        # live at the declaration site so prior statements are available and a
        # conditional declaration initializes on its first actual execution.
        emitted_runtime_flags: set[str] = set()
        for flag in self._runtime_var_init_flags.values():
            if flag in emitted_runtime_flags:
                continue
            emitted_runtime_flags.add(flag)
            lines.append(f"    bool {flag} = false;")

        # 9b. Legacy per-variant latch members are retained for generated-C++
        # and checkpoint-shape compatibility. Callable initializers no longer
        # consult them: every initialized declaration owns an exact-site flag.
        # Keep their historical spelling when free, but avoid legal authored
        # ``_fvinit_*`` members and every natural/fresh clone name.
        used_legacy_flags = set(self._runtime_var_init_flag_used_names)

        def allocate_legacy_flag(base: str) -> str:
            flag = base
            suffix = 2
            while flag in used_legacy_flags:
                flag = f"{base}_{suffix}"
                suffix += 1
            used_legacy_flags.add(flag)
            return flag

        for fi in self.ctx.func_infos:
            if fi.name not in self.ctx.func_var_members:
                continue
            total_cs = self.ctx.func_call_site_counts.get(fi.name, 0)
            variants = range(total_cs) if total_cs > 0 else (None,)
            for cs_idx in variants:
                emitted = (
                    self._func_variant_name(fi.name, cs_idx)
                    if cs_idx is not None else self._func_cpp_base_name(fi.name)
                )
                flag = allocate_legacy_flag(f"_fvinit_{emitted}")
                lines.append(f"    bool {flag} = false;")

        for inst in self._fresh_instances:
            if inst["fname"] in self.ctx.func_var_members and inst["var_remap"]:
                flag = allocate_legacy_flag(f"_fvinit_{inst['name']}")
                lines.append(f"    bool {flag} = false;")

        # 9c. _ta_initialized_ flag for runtime TA re-sizing (first on_bar only).
        if self.ctx.ta_call_sites:
            lines.append("    bool _ta_initialized_ = false;")
        # The indicators' fixed arguments, worked out when the run is set up.
        for member, cpp_type, _ in self._ta_run_arguments():
            lines.append(f"    {cpp_type} {member} = {'false' if cpp_type == 'bool' else '1'};")

        # 9d. _inputs_initialized_ flag for cached global inputs.
        lines.append("    bool _inputs_initialized_ = false;")

        lines.append("")

        # 9e. Historical execution rollback checkpoint.  Derive the member
        # inventory from the declarations above so every future generated
        # state category is captured automatically (or generation fails loudly
        # if it introduces an unfamiliar declaration form).
        _script_state_declarations = lines[_script_state_decl_start:-1]
        self._runtime_security_declarations = _script_state_declarations
        # The caches of precalculated indicators hold bars, not a script's list.
        self._list_declarations = [
            line for line in _script_state_declarations
            if self._script_state_member_name(line) not in precalc_members]
        _script_state_members = self._collect_script_state_members(
            _script_state_declarations, precalc_members
        )
        lines[strategy_class_at:strategy_class_at] = saved_template_lines(
            self, _script_state_declarations)
        # Keep the hooks here in the C++, but emit them only once each
        # requested evaluator has settled its actual chart-fallback decision.
        _script_state_hooks_at = len(lines)
        lines.append("")

        # 9. Constructor with TA initializer list
        self._emit_constructor(lines)
        lines.append("")
        watchdog_reset_at = self._emit_script_run_prepare(lines, _script_state_declarations)
        lines.append("")
        if self._uses_drawing:
            self._emit_drawing_collectors(lines)
            lines.append("")

        # 10. User-defined functions (with per-call-site variants for functions
        #     containing TA calls OR series variables that need isolation)
        for fi in self.ctx.func_infos:
            # Dead-code user functions (defined but never called, with TA
            # state whose ctor args can't be sized) are skipped entirely —
            # their bodies reference TA members we no longer emit, and the
            # functions never run anyway.
            if fi.name in self._dead_func_names:
                continue
            total_cs = self.ctx.func_call_site_counts.get(fi.name, 0)
            has_ta = fi.name in self.ctx.func_ta_ranges
            has_series = fi.name in self.ctx.func_series_vars or fi.name in self.ctx.func_var_members
            needs_body_copy = fi.name in self.ctx.func_security_clone_only
            if (has_ta or has_series or needs_body_copy) and total_cs > 0:
                # Emit one variant per call site
                for cs_idx in range(total_cs):
                    if (self._live_func_instances is not None
                            and self._func_variant_name(fi.name, cs_idx)
                            not in self._live_func_instances):
                        continue
                    self._emit_func_def(fi, lines, call_site_idx=cs_idx)
                    lines.append("")
            else:
                self._emit_func_def(fi, lines)
                lines.append("")

        # 10a. Fresh context-sensitive instances of nested stateful helpers
        #      (reached through >1 distinct call path). Each is bound to its own
        #      path-specific TA + var members; see _build_func_instances.
        if self._fresh_instances:
            fi_by_name = {fi.name: fi for fi in self.ctx.func_infos}
            copies_chars = 0
            for copies, inst in enumerate(self._fresh_instances, 1):
                fi = fi_by_name.get(inst["fname"])
                if fi is None:
                    continue
                written = len(lines)
                self._emit_func_def(
                    fi, lines, call_site_idx=inst["type_call_site_idx"], instance=inst,
                )
                lines.append("")
                copies_chars += sum(map(len, lines[written:]))
                check_function_copies(fi.name, copies, copies_chars, inst["call"].loc)

        # 11. on_bar()
        self._current_instance_name = None
        self._emit_on_bar(lines, strategy_samples)
        lines.append("")

        # 11a2. precalculate and run
        self._emit_precalculate_and_run(lines)
        lines.append("")

        # 11b. security evaluators
        self._emit_security_evaluators(lines)

        # Keep requested void results on their existing PF-E3102 path before
        # checking selections consumed by ordinary expressions.
        from ..support_checker import check_selection_value_arms

        def function_node(call):
            if isinstance(call.callee, Identifier):
                info = self._func_info_map.get(call.callee.name)
            elif isinstance(call.callee, MemberAccess):
                _, info = self._typed_user_method_info(
                    call.callee.object, call.callee.member)
            else:
                info = None
            return info.node if info is not None else None

        check_selection_value_arms(
            self.ctx.ast,
            is_void=lambda body, bindings: self._value_is_void(body, bindings, tables=True),
            gives_nothing=self._gives_nothing, uses_every_argument=self._uses_every_argument,
            arm_of_another_type=self._arm_of_another_type,
            function_node=function_node, error=self._codegen_error,
            budget=self._budget,
        )

        # What the script keeps in members that are declared behind that block.
        _kept_behind: list[str] = []
        _runtime_templates: list[str] = []
        self._emit_request_currencies(_runtime_templates)
        for sec_id, places in self._random_streams.items():
            # Not among the script state: a repeated calculation of a bar goes
            # on with the next number. The run-time requests copy their own.
            streams = self._random_streams_member(sec_id)
            array_type = f"std::array<math::RandomStream, {len(places)}>"
            _runtime_templates.append(f"    {array_type} {streams}{{}};")
            _kept_behind.append(streams)
            lines.insert(watchdog_reset_at, f"        this->{streams} = {{}};")
            if sec_id is not None:
                _runtime_templates.append(f"    std::optional<{array_type}> {streams}_saved;")
                _kept_behind.append(f"{streams}_saved")
                lines.insert(watchdog_reset_at, f"        this->{streams}_saved.reset();")
        self._emit_requested_run_members(lines, _runtime_templates, watchdog_reset_at)
        for sec_id in self._requested_runs:
            _kept_behind.extend(self._requested_run_member_names(sec_id))
        self._emit_runtime_security_templates(_runtime_templates)
        _script_state_hooks: list[str] = []
        if self._loop_watchdog_count:
            # Evaluator emission determines the final number of loop sites.
            # Their countdowns roll back with the rest of the script.
            sites = self._loop_watchdog_sites()
            state_type = f"::{self._loop_watchdog_type()}::State"
            _script_state_hooks.append(
                f"    std::array<{state_type}, {self._loop_watchdog_count}> {sites}{{}};")
            _script_state_members.append(sites)
            _kept_behind.append(sites)
            lines.insert(watchdog_reset_at, f"        this->{sites} = {{}};")
        if self._kept_loop_count:
            # A calculation that is taken back takes the passes along that its
            # loops over closed trades have made.
            kept = self._kept_passes_member()
            _script_state_hooks.append(
                f"    std::array<std::any, {self._kept_loop_count}> {kept}{{}};")
            _script_state_members.append(kept)
            lines.insert(watchdog_reset_at, f"        this->{kept} = {{}};")
        # Evaluator emission has also settled what a requested loop steps, and
        # met the last timeframe.change. The state types of requests name
        # these members, so they come first.
        _period_declarations: list[str] = []
        for variables in self._security_array_vars.values():
            for saved, (cpp_type, _varip) in variables.items():
                declaration = f"    std::optional<{cpp_type}> {saved};"
                _period_declarations.append(declaration)
                self._list_declarations.append(declaration)
                _script_state_members.append(saved)
                _kept_behind.append(saved)
                lines.insert(watchdog_reset_at, f"        this->{saved}.reset();")
        for states in self._security_loop_states.values():
            for state, (_ran, saved) in states.items():
                _period_declarations.append(
                    f"    std::optional<std::decay_t<decltype({state})>> {saved};")
                _script_state_members.append(saved)
                _kept_behind.append(saved)
                lines.insert(watchdog_reset_at, f"        this->{saved}.reset();")
        for flags in self._security_open_samples.values():
            for flag in flags:
                _period_declarations.append(f"    int {flag} = 0;")
                _script_state_members.append(flag)
                _kept_behind.append(flag)
                lines.insert(watchdog_reset_at, f"        this->{flag} = 0;")
        for member, _node in self._period_members.values():
            _period_declarations.append(
                f"    std::pair<int64_t, int64_t> {member}{{na<int64_t>(), na<int64_t>()}};")
            _script_state_members.append(member)
            _kept_behind.append(member)
            lines.insert(
                watchdog_reset_at, f"        this->{member} = {{na<int64_t>(), na<int64_t>()}};")
        self._emit_script_state_hooks(
            _script_state_hooks, _script_state_members,
            varip_object_marks(self, _variable_decls) if varip_collections else [])
        _script_state_hooks.extend(
            saved_strategy_lines(self, _script_state_declarations, _kept_behind))
        _script_state_hooks = _period_declarations + _runtime_templates + _script_state_hooks
        lines[_script_state_hooks_at:_script_state_hooks_at] = _script_state_hooks

        # ``_emit_constructor`` runs before function bodies and security
        # evaluators, while the trade-history read flag is set by the call
        # visitor. Resolve its constructor marker only after all emission is
        # complete so no generated path can accidentally opt a reader into
        # streaming.
        self._settle_trade_history_policy(lines)

        # 11c. Add class helpers only for calls that survived emission of
        #      the script bodies and requested evaluators.
        class_code = cpp_code_only("\n".join(lines))
        self._settle_drawing_arenas(lines, class_code)
        if re.search(r"\b_pf_time_tradingday_\(", class_code):
            lines.extend(("", TIME_TRADINGDAY_HELPER_CPP))
        if re.search(r"\b_pf_syminfo_session_\(", class_code):
            lines.extend(("", SYMINFO_SESSION_HELPER_CPP))
        if "this->_pf_round_to_mintick_(" in class_code:
            lines.extend(("", ROUND_TO_MINTICK_HELPER_CPP))
        if re.search(r"\b_pf_period_from\(", class_code):
            lines.extend(("", PERIOD_FROM_HELPER_CPP))

        # 12. Close class
        lines.append("};")
        lines.append("")

        # 12a. What frees the objects of the script's own types comes here,
        #      once the text is whole.
        if self._udt_defs:
            lines.append(OBJECT_MEMORY_PLACE)

        # 13. extern "C" interface
        self._emit_extern_c(lines)

        # All map types have now been rendered, including those used only by
        # a callable. A map snapshots the handle ID; mutable field access goes
        # through the arena's first-write checkpoint.
        if handle_ends:
            endings = {
                marker: ("    using map_reference_value = void;\n};"
                         if name in self._map_object_values else "};")
                for marker, name in handle_ends.items()
            }
            lines[:] = [endings.get(line, line) for line in lines]

        from .capabilities import emit_capabilities_exports
        exports: list[str] = []
        emit_capabilities_exports(self, exports)
        lines[self._capabilities_export_at:self._capabilities_export_at] = exports
        if self._map_key_cpp_name is not None:
            from .map_keys import MAP_KEY_CPP
            lines.insert(support_at, MAP_KEY_CPP.replace("@MAP_KEY@", self._map_key_cpp_name))
        for name in sorted(self._map_object_values & DRAWING_TYPE_TO_CPP.keys(), reverse=True):
            lines.insert(support_at, MAP_DRAWING_VALUE_CPP.replace(
                "@VALUE@", DRAWING_TYPE_TO_CPP[name]))
        # Only the visitor knows which arguments are collections. The number
        # formatter that their text needs stands above this place already.
        if re.search(r"::_pf_tv_(?:array|matrix|item)<", class_code):
            from .tv_number_format import TV_COLLECTION_TEXT_CPP
            lines.insert(support_at, TV_COLLECTION_TEXT_CPP)
        # A float counter may first appear in a requested evaluator.
        if self._uses_tv_float_step_end:
            lines.insert(support_at, TV_FLOAT_STEP_END_CPP)
        # Share the existing immediate-stop constant if both forms occur.
        if self._loop_watchdog_count:
            support = [] if "stop" in self._endless_for_actions.values() else [
                self._loop_timeout_constant(), ""]
            support.extend([LOOP_WATCHDOG_CPP.replace("@TYPE@", self._loop_watchdog_type()), ""])
            if self._kept_loop_count:
                support.extend([LOOP_PASSES_CPP.replace("@TYPE@", self._loop_passes_type()), ""])
            lines[support_at:support_at] = support
            lines.insert(0, LOOP_CLOCK_INCLUDE)
            if self._kept_loop_count:
                lines.insert(0, LOOP_PASSES_INCLUDE)
        elif self._random_streams:
            lines.insert(0, "#include <array>")
        # Function bodies and security evaluators can select the enum lookup.
        if self._uses_enum_string_lookup:
            lines.insert(0, ENUM_STRING_INCLUDE)
        if any(map(calls_pine_math, lines)):
            lines.insert(0, PINE_MATH_INCLUDE)
        # The same for the UTF-16 unit helpers of str.length, str.pos and
        # str.substring: any body or evaluator may emit one of those calls.
        self._settle_tv_number_format(lines)
        self._settle_tv_string_units(lines)
        self._settle_tv_string_trim(lines)
        self._settle_case_mapping(lines)
        self._settle_round_steps(lines)
        self._settle_timeframe_from_seconds(lines)
        self._settle_period_text(lines)
        self._settle_date_text(lines)
        cpp = "\n".join(lines)
        if self._udt_defs:
            cpp = settle_object_memory(self, cpp, _script_state_declarations)
        if self._uses_array_slice_views:
            from .array_slice import lower_storage
            cpp = lower_storage(cpp, self)
        if self._points_have_names:
            cpp = lower_points(cpp)
        self._settle_session_reads(cpp)
        self._settle_unread_names(cpp)
        if self._refused_copies:
            # Raised once every copy was met: the pipeline runs again with
            # these types on the storage that copies can share.
            error = CompileError(list(self._refused_copies.values()))
            error.copied_types = frozenset(self._refused_copies)
            raise error
        from .run_stops import define_list_room, define_text_end
        return define_text_end(define_list_room(cpp), self._joins_texts)

    # ------------------------------------------------------------------
    # Top-level emitters (_emit_includes / _emit_constructor / _emit_on_bar
    # / _emit_extern_c) and the per-function emitters (_emit_func_def /
    # _emit_udt_method_cpp_name) live on TopLevelEmitter (codegen/emit_top.py).
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Statement visitors (_visit_stmt dispatcher + per-kind handlers,
    # plus the if/switch-as-expression helpers _emit_body_with_assign /
    # _visit_if_switch_expr) live on StmtVisitor (codegen/visit_stmt.py).
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Function-call dispatch (_visit_func_call dispatcher + per-namespace
    # helpers _visit_strategy_call / _visit_color_call / _visit_str_call
    # / _visit_math_call / _visit_fixnan, plus the _resolve_func_args
    # kwarg-merging helper) live on CallVisitor (codegen/visit_call.py).
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    # ``_safe_name`` / ``_resolve_callee`` / ``_get_target_name`` /
    # ``_cpp_string_escape`` / ``_func_safe_name`` / ``_walk_ast`` are
    # provided by ``NamingHelper`` (see codegen/helpers.py).

    # _get_ta_site / _ta_member_name / _ta_name_from_site / _TA_IMPLICIT_REPLACE
    # / _ta_compute_args_for_site / _security_ta_compute_args_for_site /
    def _resolve_ta_ctor_arg(self, arg_str: str, node=None) -> str:
        """Resolve one TA constructor argument without widening const folding.

        ``var`` values deliberately stay out of ``_known_vars`` because normal
        expression reads must still target persistent storage.  A uniquely
        bound, never-reassigned top-level integer literal is nevertheless a
        faithful static TA buffer length.  Admit only that exact bare alias;
        arithmetic, input/timeframe expressions, shadows, and all mutable or
        history-bearing bindings continue through the existing resolver/reset
        guardrails unchanged.

        ``node`` is the argument as the call reads it. A written declaration
        sizes the indicator with the value it holds at the call's line when
        that value is known there (``_ta_ctor_arg_at_line``).
        """
        at_line = self._ta_ctor_arg_at_line(node)
        if at_line:
            return at_line
        resolved = self._resolve_known(arg_str)
        if self._is_compile_time_value(resolved):
            return resolved
        if (
            arg_str in self._stable_var_ctor_literals
            and not self._known_var_is_lexically_shadowed(arg_str)
        ):
            return str(self._stable_var_ctor_literals[arg_str].value)
        # An inline input's placeholder is its defval, as a bound
        # ``v = input.int(9, ...)`` contributes through ``_known_vars``; the
        # runtime reset still sizes the indicator from the live input.
        folded = self._fold_inline_input_defaults(arg_str)
        if folded is not None and self._is_compile_time_value(folded):
            return folded
        return resolved

    def _ta_ctor_arg_at_line(self, node) -> str | None:
        """What the constructor argument ``node`` of a TA call is at the line
        that reads it, if it is made of a name that the script writes again.

        None: every write runs before, so the final value holds, which the
        constructor and its reset take anyhow. For a name alone the literal
        that it holds at that line on every path and every bar, if there is
        one. Else ``""``: the final value is not the value at that line, and
        the call reads the argument itself (``_ta_read_by_the_call``).
        """
        if node is None:
            return None
        # The chart member of a call inside a request has the same read,
        # even when a later bar-dependent store prevents a final-value fold.
        if id(node) in self._requested_ctor_reads:
            return self._requested_ctor_reads[id(node)]
        for read, binding, _ in self._ta_written_reads(node):
            value = self._ta_name_at_line(read, binding)
            if read is node:
                return value
            if value is not None:
                return ""
        return None

    def _ta_name_at_line(self, read, binding) -> str | None:
        """``_ta_ctor_arg_at_line`` of one written top-level name."""
        if (read.name not in self._derived_input_expr
                and not self._ta_value_is_fixed(self._final_values.get(binding))):
            # No final value sizes anything. Where each value that the name
            # can get is fixed, it still holds one value at that line.
            return "" if self._ta_value_is_fixed(read, every_value=True) else None
        placed = self._writes_around(read, binding)
        if placed is None:
            # A read in a callable's body runs at the callable's calls.
            return self._ta_ctor_arg_at_calls(read, binding)
        if not placed[2]:
            return None
        return self._ta_ctor_literal(placed, self._known_vars.get(read.name))

    def _ta_ctor_literal(self, placed, final) -> str:
        """A literal shared by chart and requested constructors, or an unknown read."""
        value = self._value_between_writes(placed, final)
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float)):
            return str(value)
        return ""

    def _ta_ctor_arg_at_calls(self, node, binding) -> str | None:
        """``_ta_name_at_line`` of ``node`` read in a callable's body, which
        runs where the callable is called: None (the final value the
        constructor takes) when each top-level call that leads to it runs
        after every write of ``binding``, else ``""``, so the call reads the
        declaration when it runs. A read that cannot be placed for another
        reason: None."""
        enclosing = self._enclosing_statement(node)
        if (not isinstance(enclosing, (FuncDef, MethodDef))
                or self._written_declaration(binding) is None):
            return None
        key = (id(enclosing), binding)
        cache = self.__dict__.setdefault("_ta_ctor_arg_at_calls_cache", {})
        if key in cache:
            return cache[key]
        sources = self._ta_write_sources()
        writes = [sources.get(write_id) for write_id in self._writes_by_decl[binding]]
        if not writes or any(write is None or write[0].loc is None for write in writes):
            cache[key] = None
            return None
        lines = list(self._security_ta_ctor_placements(node, binding, None))
        cache[key] = (None if lines and all(placed is not None and not placed[2]
                                            for placed in lines) else "")
        return cache[key]

    def _callable_calls(self) -> dict:
        """The calls the analyzer binds to each callable (its per-call-site
        map), by the id of the callable's body: a method's info holds a
        definition of its own around the same body."""
        cached = self.__dict__.get("_callable_calls_cache")
        if cached is not None:
            return cached
        bodies: dict[str, list] = {}
        for info in self.ctx.func_infos or ():
            body = getattr(info.node, "body", None)
            if body is not None:
                bodies.setdefault(info.name, []).append(id(body))
        cs_map = self.ctx.func_call_cs_map or {}
        # A nested call that follows its caller's clones is kept only here.
        inherited = self.ctx.func_inherited_call_names or {}
        cached = {}
        for part, _ in iter_ast_nodes(self.ctx.ast):
            entry = cs_map.get(id(part))
            name = entry[0] if entry is not None else inherited.get(id(part))
            if name is None or getattr(part, "loc", None) is None:
                continue
            for body in set(bodies.get(name, ())):
                cached.setdefault(body, []).append(part)
        self.__dict__["_callable_calls_cache"] = cached
        return cached

    @staticmethod
    def _ta_ctor_arg_is_bool(site: TACallSite, position: int) -> bool:
        """Whether a TA shim constructor slot is a Pine simple bool."""
        return (
            (site.class_name == "ta::ALMA" and position == 3)
            or (site.class_name in ("_PFKC", "_PFKCW") and position == 2)
            or (site.class_name == "ta::TR" and position == 0)
            or (site.class_name in ("ta::StdDev", "ta::Variance") and position == 1)
        )

    @staticmethod
    def _ta_ctor_bool_cpp(value: str) -> str:
        """Pine truthiness for a runtime TA constructor flag."""
        if value.strip() in {"true", "false"}:
            return value
        return pine_truth_cast(value)

    # An inline ``input.*()`` call inside a ctor-arg / derived-length spelling
    # is one leaf of the expression. It qualifies exactly when its bound
    # spelling ``v = <call>`` would make ``v`` input-backed
    # (``_collect_known_var``): not a source input, and a constant defval.

    def _is_stable_inline_input(self, node) -> bool:
        return (isinstance(node, FuncCall)
                and self._is_input_call(node)
                and not self._is_source_input(node)
                and self._input_default_value(node)[0])

    def _inline_input_calls(self, expr: str) -> list[tuple[int, int, FuncCall]] | None:
        """Each inline input call in ``expr`` as ``(start, end, call)``; None
        when one is not a stable inline input or does not re-parse."""
        from ..lexer import Lexer
        from ..parser import Parser
        calls = []
        for start, end in input_call_spans(expr):
            text = expr[start:end]
            try:
                node = Parser(Lexer(text).tokenize(), source=text)._parse_expression()
            except Exception:
                return None
            if not self._is_stable_inline_input(node):
                return None
            calls.append((start, end, node))
        return calls

    def _inline_inputs_masked(self, expr: str) -> str:
        """``expr`` with each inline input call reduced to the bare word
        ``input``, so identifier scans never read its title string or keyword
        names. Unchanged when one of the calls is not a stable inline input."""
        for start, end, _call in reversed(self._inline_input_calls(expr) or ()):
            expr = expr[:start] + "input" + expr[end:]
        return expr

    @staticmethod
    def _parse_ctor_expr(expr: str) -> ASTNode | None:
        """Read the whole argument. Some requested arguments are already C++."""
        from ..lexer import Lexer
        from ..parser import Parser
        try:
            parser = Parser(Lexer(expr).tokenize(), source=expr)
            node = parser._parse_expression()
            parser._skip_newlines()
            return node if parser._at_end() else None
        except Exception:
            return None

    def _ctor_dependencies(self, node: ASTNode | None) -> tuple[list[Identifier], set[str | None]]:
        """Separate value reads from namespaces. An input call is one leaf."""
        reads = []
        namespaces = set()
        pending = [node] if node is not None else []
        while pending:
            part = pending.pop()
            if isinstance(part, Identifier):
                reads.append(part)
            elif isinstance(part, MemberAccess):
                namespaces.add(ValueBindings.namespace_name(part.object))
            elif isinstance(part, FuncCall):
                if self._is_input_call(part):
                    namespaces.add("input")
                    continue
                _, namespace = self._resolve_callee(part.callee)
                namespaces.add(namespace)
                pending.extend(part.args)
                pending.extend(part.kwargs.values())
            else:
                pending.extend(syntax_children(part))
        return reads, namespaces

    def _refs_input(self, expr: str) -> bool:
        reads, namespaces = self._ctor_dependencies(self._parse_ctor_expr(expr))
        return "input" in namespaces or any(read.name in self._input_backed_vars for read in reads)

    def _fold_inline_input_defaults(self, expr: str) -> str | None:
        """``expr`` const-folded with each inline input call read as its
        defval; None when it has none or one is not a stable inline input."""
        calls = self._inline_input_calls(expr)
        if not calls:
            return None
        defaults = {}
        original = expr
        for start, end, call in reversed(calls):
            value = self._input_default_value(call)[1]
            if isinstance(value, bool):
                literal = "true" if value else "false"
            elif isinstance(value, str):
                literal = pine_string_literal(value)
            else:
                # Keep the read identifiable until its enclosing calls fold.
                literal = f"_pf_input_{start}"
                while literal in original or literal in self._known_vars:
                    literal += "_"
                defaults[literal] = value
            expr = expr[:start] + literal + expr[end:]
        folded = self._resolve_known(expr, inline_defaults=defaults)
        return original if defaults and folded == expr else folded

    def _resolve_known_through_inputs(self, expr: str) -> str:
        """``_resolve_known``, reading each inline input call as its defval."""
        folded = self._fold_inline_input_defaults(expr)
        return folded if folded is not None else self._resolve_known(expr)

    def _resolve_known(self, arg_str: str, destination=None, *, inline_defaults=None) -> str:
        """Resolve a string arg, replacing known var names with their values.

        Handles simple variable names and arithmetic expressions containing
        known variables (e.g., 'len / 2', 'math.round(math.sqrt(len))').
        """
        if arg_str == "na":
            return "na<double>()"
        if inline_defaults and arg_str in inline_defaults:
            return str(inline_defaults[arg_str])
        # Direct variable lookup
        if (arg_str in self._known_vars
                and not self._known_var_is_lexically_shadowed(arg_str)):
            val = self._known_vars[arg_str]
            if isinstance(val, bool):
                return "true" if val else "false"
            if isinstance(val, (int, float)):
                return str(val)
            if isinstance(val, str):
                return f'std::string("{self._cpp_string_escape(val)}")'
        # Also resolve bar field references
        if arg_str in BAR_FIELDS:
            return BAR_FIELDS[arg_str]
        # Fold only numeric syntax. Bind names as primitive values rather than
        # rewriting source or exposing Python builtins/module objects to it.
        if any(c in arg_str for c in "+-*/()."):
            values = {
                name: value for name, value in self._known_vars.items()
                if not self._known_var_is_lexically_shadowed(name)
            }
            inputs = self._input_backed_vars
            if inline_defaults:
                values.update(inline_defaults)
                inputs = inputs.union(inline_defaults)
            result = fold_numeric_expression(
                arg_str, values, destination=destination, input_names=inputs)
            if result is not None:
                if isinstance(result, float) and result == int(result):
                    return str(int(result))
                return str(result)
        return arg_str

    # _is_input_call / _is_input_call_by_name / _get_input_default /
    # _get_input_title / _input_type_to_getter live on InputHelper
    # (codegen/input.py).

    def _is_void_table_call(self, node) -> bool:
        """Only table.new can supply a value that na() observes."""
        return self._is_table_call(node) and (
            node.callee.member != "new" or self._observed_table_types is None
        )

    def _is_skip_expr(self, node) -> bool:
        """Whether ``node`` only draws, or reads what the chart looks like, and
        so can be left out. A name that Pine doesn't have is never left out:
        the visit refuses it."""
        if isinstance(node, FuncCall):
            func_name, namespace = self._resolve_callee(node.callee)
            if namespace is None and func_name in SKIP_FUNC_NAMES:
                return ("bound_user_function" not in (node.annotations or {})
                        and not self._visual_effect_args(node))
            # A change in which tables stand is itself an effect. For the other
            # calls of tables only the receiver and the arguments can have one.
            return self._is_table_call(node) and not (
                self._changes_tables(node) or self._visual_effect_args(node))
        if isinstance(node, MemberAccess):
            # A list of drawings is an array, no look of the chart.
            return (ValueBindings.namespace_name(node.object) in SKIP_NAMESPACES
                    and drawing_all_kind(node) is None
                    and is_namespace_value(node.object.name, node.member))
        if isinstance(node, Identifier) and ValueBindings.namespace_name(node) in SKIP_NAMESPACES:
            return True
        return False

    def _is_omitted_udt_field(self, node) -> bool:
        """True when ``node`` is a ``MemberAccess`` on a UDT variable and the
        member name was dropped from the emitted struct because it had the
        visual-only table type. Callers rewrite reads and strip writes so
        the generated C++ never references a non-existent struct member.
        See: pineforge-codegen issue #10.
        """
        if not isinstance(node, MemberAccess):
            return False
        # Resolve even bare identifiers through the lexical/exact TypeSpec
        # path.  The legacy raw-name UDT registry can describe an unrelated
        # callable local and therefore cannot safely drive field omission.
        recv_spec = self._type_spec_from_expr(node.object)
        if recv_spec is not None and recv_spec.kind == "udt" and recv_spec.name:
            return node.member in self._udt_omitted_fields.get(recv_spec.name, ())
        return False

    # _type_for_decl / _series_type_for / _infer_cpp_type_for_security_elem /
    # _infer_type / _infer_tuple_types live on TypeInferer — see codegen/types.py.
    # _is_compile_time_value lives on TaSiteHelper — see codegen/ta.py.

    # Pine ``timeframe.<member>`` -> C++ runtime expression. Mirrors the
    # mapping in ``visit_expr._visit_member_access`` so a stable timeframe
    # fragment embedded in a TA ctor reset renders to the same C++ the
    # expression visitor would emit for a direct ``timeframe.*`` read. The two
    # periods still get their text from ``_numbered_period_cpp``.
    _TIMEFRAME_MEMBER_CPP: dict[str, str] = {
        "period": "script_tf_",
        "main_period": "main_period()",
        "multiplier": "tf_multiplier(script_tf_)",
        "isintraday": "tf_is_intraday(script_tf_)",
        "isminutes": "(tf_is_intraday(script_tf_) && !tf_is_seconds(script_tf_))",
        "isdaily": "tf_is_daily(script_tf_)",
        "isweekly": "tf_is_weekly(script_tf_)",
        "ismonthly": "tf_is_monthly(script_tf_)",
        "isdwm": "(tf_is_daily(script_tf_) || tf_is_weekly(script_tf_) || tf_is_monthly(script_tf_))",
        "isseconds": "tf_is_seconds(script_tf_)",
        "in_seconds": "tf_to_seconds(script_tf_)",
        "isticks": "false",
    }

    # Pine ``math.<member>`` -> C++ form. Function members map to ``std::*``;
    # constants map to their engine-side macro / literal.
    _MATH_MEMBER_CPP: dict[str, str] = {
        "pi": "M_PI", "e": "M_E", "phi": "1.618033988749895",
        "rphi": "0.6180339887498948",
        "abs": "std::abs", "max": "std::max", "min": "std::min",
        "round": MATH_FUNC_MAP["round"], "floor": "std::floor", "ceil": "std::ceil",
        "sqrt": "std::sqrt", "log": "std::log",
        "exp": "std::exp", "pow": "std::pow",
        "sin": "std::sin", "cos": "std::cos", "tan": "std::tan",
        **PINE_MATH_CPP,
        "sign": _MATH_SIGN_CPP_FN,
    }

    # Pine logical operators (word form) -> C++ operator, used when rendering
    # a stable runtime expression. Matched with word boundaries.
    _PINE_LOGICAL_OPS: dict[str, str] = {"and": "&&", "or": "||", "not": "!"}

    def _render_inline_input_calls(self, expr_str: str) -> tuple[str, bool]:
        """Render inline ``input(...)`` / ``input.<type>(...)`` calls in a TA
        ctor-arg expression string to override-aware ``get_input_*()`` reads.

        A bare input expression passed straight as a length argument
        (``adx(input(15), input(15))``) reaches the reset path as the raw call
        spelling ``input(15)`` because the analyzer's param-substitution has no
        intermediate variable to record in ``_input_backed_vars``. This helper
        finds each such call (balanced parens, ``input`` optionally followed by
        ``.<type>``), re-parses it into a FuncCall, and renders it via the same
        ``_render_input_value`` used for ordinary input var reads.

        Returns ``(rewritten_str, found_any)``. When no inline input call is
        present, the string is returned unchanged with ``found_any=False``.
        """
        import re
        # Locate ``input`` (as a word, not a substring of get_input_int etc.)
        # optionally followed by ``.<member>``, then a ``(`` opening a balanced
        # argument list.
        out = expr_str
        found = False
        idx = 0
        while idx < len(out):
            m = re.search(r"\binput\b", out[idx:])
            if m is None:
                break
            start = idx + m.start()
            # Reject a match that is part of a longer identifier
            # (e.g. ``get_input_int``) — the \b guard above already handles
            # alphanumerics, but be defensive.
            if start > 0 and (out[start - 1].isalnum() or out[start - 1] == "_"):
                idx = start + len("input")
                continue
            j = start + len("input")
            # Optional ``.<member>`` for the typed form ``input.int(...)``.
            member = None
            if j < len(out) and out[j] == ".":
                k = j + 1
                nm_start = k
                while k < len(out) and (out[k].isalnum() or out[k] == "_"):
                    k += 1
                if k > nm_start:
                    member = out[nm_start:k]
                    j = k
            # Must be followed by ``(`` to be a call.
            if j >= len(out) or out[j] != "(":
                idx = j
                continue
            # Walk the balanced parens to extract the call substring.
            depth = 0
            k = j
            while k < len(out):
                ch = out[k]
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        k += 1
                        break
                k += 1
            if depth != 0:
                # Unbalanced — bail on this match.
                idx = j + 1
                continue
            call_src = out[start:k]
            try:
                from ..lexer import Lexer
                from ..parser import Parser
                tokens = Lexer(call_src).tokenize()
                node = Parser(tokens, source=call_src)._parse_expression()
                if not self._is_input_call(node):
                    idx = k
                    continue
                func_name_i, namespace_i = self._resolve_callee(node.callee)
                # Inline inputs have no enclosing var; reuse the default
                # value as a synthetic title key so distinct defaults get
                # distinct input controls (and identical defaults collapse,
                # which is correct since they resolve to the same value).
                default_node = self._get_input_default(node)
                synth_title = self._visit_expr(default_node) if default_node is not None else ""
                title = self._get_input_title(node, var_name=None)
                if not title:
                    title = synth_title
                rendered = self._render_input_value(node, func_name_i, namespace_i, title)
            except Exception:
                idx = k
                continue
            out = out[:start] + rendered + out[k:]
            found = True
            idx = start + len(rendered)
        return out, found

    def _runtime_ctor_arg_for_reset(
        self, arg_str: str, pine_type: PineType = PineType.INT, takes_int: bool = False,
    ) -> str | None:
        """Convert a TA ctor-arg string into its runtime C++ expression.

        Returns the runtime expression (e.g.
        ``get_input_int("MACD Fast", 12)`` or a ternary / math expression
        over such reads and ``timeframe.*`` members) when the ctor arg
        depends on a stable runtime scalar or a persistent initializer
        that needs evaluation. Returns None for pure literals or expressions
        with an unrecognised (potentially series) identifier, so the caller
        (the TA ctor guard) rejects them loudly instead of silently
        emitting period 1. ``pine_type`` is the destination signature slot;
        callers without signature metadata retain the integer rendering.
        ``takes_int``: the class takes a C++ ``int`` there and nothing else
        (``_ta_ctor_takes_an_int``).
        """
        import re

        expanded, constants, expanded_bindings = self._expand_derived(arg_str)
        parts = {name: self._parse_ctor_expr(text) for name, text in constants.items()}
        node = self._parse_ctor_expr(expanded)
        nodes = (*parts.values(), node)
        dependencies = [self._ctor_dependencies(part) for part in nodes]
        reads = [read for found, _ in dependencies for read in found]
        namespaces = set().union(*(found for _, found in dependencies))
        has_inline_input = "input" in namespaces
        # A persistent member may be initialized after reset. Evaluate
        # its stable initializer here if it needs more than a literal.
        if not (has_inline_input or "timeframe" in namespaces
                or any(read.name in self._input_backed_vars for read in reads)
                or any(not self._is_compile_time_value(self._derived_input_expr[name])
                       for name in expanded_bindings & self._var_names)):
            return None

        # Check only value reads for shadowing. Calls and members are
        # classified by the same stability rules as the original expression.
        def spell_read(read):
            return (read.name if read.name in constants or self._expr_is_stable(read)
                    else None)

        if not all(self._expr_is_stable(part, _spell_read=spell_read) for part in nodes):
            return None

        if parts:
            lowered = self._lower_reset_expr_via_visitor(node, pine_type, parts)
        elif pine_type == PineType.INT:
            lowered = self._lower_reset_expr_via_visitor(node)
        else:
            lowered = self._lower_reset_expr_via_visitor(node, pine_type)
        if lowered is not None:
            # A sum or a product that is worked out as a double
            # (``_wide_value_arithmetic_cpp``) has none of the marks by which
            # the visitor's text gets its cast.
            if (takes_int and "std::" not in lowered
                    and self._holds_na_aware_wide_double(node)):
                return checked_int_length(lowered)
            return lowered

        # Keep the fallback renderer for failures in the expression visitor.
        if has_inline_input:
            expanded, _ = self._render_inline_input_calls(expanded)
        rewritten = self._render_reset_tokens(expanded)
        if constants:
            lines = "".join(
                f"const auto {name} = "
                f"{self._render_reset_tokens(self._render_inline_input_calls(text)[0])}; "
                for name, text in constants.items())
            rewritten = f"([&]() {{ {lines}return {rewritten}; }}())"

        # Preserve the base renderer's decision to narrow.
        # If any math.* function appears (returns double) OR a timeframe.*
        # boolean is part of a ternary whose branches are doubles, wrap the
        # whole expression in an explicit int cast so the TA ctor gets an
        # integer length. A constant can hold either.
        if (constants or "std::" in rewritten or calls_pine_math(rewritten)
                or re.search(r"\btimeframe\b", expanded)):
            if pine_type == PineType.FLOAT:
                return self._coerce_double_slot(rewritten, None)
            return checked_int_length(rewritten)
        return rewritten

    def _expand_derived(self, arg_str: str) -> tuple[str, dict[str, str], set[str]]:
        """Write a length out down to its inputs, which become get_input_*()
        reads: its text, the constants the text needs, the names written out.

        A class-scope derived name is replaced by its raw right side
        (``wilderLen`` -> ``(rsiLen * 2 - 1)``, ``fastPeriod`` ->
        ``(isM5 ? ... : ...)``). When a name is read again, each name becomes
        a constant after those it reads, so that the C++ grows with the
        script's lines and not with the ways through its names. Names that
        nest too deep for one expression become constants too.
        """
        @cache
        def reads_of(text: str) -> dict[int, str]:
            reads, _ = self._ctor_dependencies(self._parse_ctor_expr(text))
            return {read.loc.col - 1: read.name for read in reads
                    if read.name in self._derived_input_expr
                    and not self._known_var_is_lexically_shadowed(read.name)}

        order: list[str] = []
        seen: set[str] = set()
        by_constants = False

        def collect(text: str, depth: int) -> None:
            nonlocal by_constants
            for name in reads_of(text).values():
                if name in seen or depth > 32:
                    by_constants = True
                if name not in seen:
                    seen.add(name)
                    collect(self._derived_input_expr[name], depth + 1)
                    order.append(name)

        collect(arg_str, 0)
        spelled: dict[str, str] = {}
        constants: dict[str, str] = {}

        def spell(text: str) -> str:
            at = reads_of(text)
            return sub_identifiers(
                text, lambda p: spelled.get(at.get(p.start()), p.group(0)))

        for name in order:
            text = spell(self._derived_input_expr[name])
            if by_constants:
                constant = f"_pf_len_{len(constants)}"
                while constant in self._safe_name_bound:
                    constant += "_"
                constants[constant] = text
                spelled[name] = constant
            else:
                spelled[name] = f"({text})"
        return spell(arg_str), constants, seen

    def _render_reset_tokens(self, expr: str) -> str:
        """The C++ of a length's text, token by token."""
        # 1) timeframe.<member> -> C++ (before ident substitution so the
        # member names don't get caught by the identifier pass). Use a
        # targeted regex so e.g. ``isminutes`` is not confused with
        # ``ismonthly``.
        def _tf_rep(p: re.Match) -> str:
            mem = p.group(1)
            cpp = self._TIMEFRAME_MEMBER_CPP.get(mem, p.group(0))
            return self._numbered_period_cpp(cpp) if mem in ("period", "main_period") else cpp
        # ``timeframe.in_seconds()`` is a function-form member in Pine (the
        # only one in the table); its C++ form ``tf_to_seconds(script_tf_)``
        # is already a complete call, so consume the Pine ``()`` to avoid a
        # double-call ``tf_to_seconds(script_tf_)()``. Property-form members
        # (``timeframe.isdaily``) never carry ``()`` so the optional group is
        # a no-op for them.
        expr = sub_outside_literals(r"\btimeframe\.(\w+)(?:\(\))?", _tf_rep, expr)

        # 2) math.<member> -> C++ (constants + std::* functions).
        def _math_rep(p: re.Match) -> str:
            mem = p.group(1)
            return self._MATH_MEMBER_CPP.get(mem, p.group(0))
        expr = sub_outside_literals(r"\bmath\.(\w+)", _math_rep, expr)

        # 3) Pine word-logical operators -> C++ operators (after timeframe/math
        # substitution so we don't rewrite inside their C++ expansions).
        for pine_op, cpp_op in self._PINE_LOGICAL_OPS.items():
            expr = sub_outside_literals(rf"\b{pine_op}\b", cpp_op, expr)

        # 4) Substitute input-backed vars with override-aware get_input_*()
        # reads, and inline known compile-time consts (non-input) as literals.
        def _sub(p: re.Match) -> str:
            name = p.group(0)
            if p.string.endswith("::", 0, p.start()):
                return name  # A part of an engine name, such as pineforge::source.
            if self._known_var_is_lexically_shadowed(name):
                return name
            if name in self._input_backed_vars:
                call_node = self._input_var_to_call.get(name)
                if call_node is None:
                    return name
                func_name_i, namespace_i = self._resolve_callee(call_node.callee)
                title = self._get_input_title(call_node, var_name=name)
                return self._render_input_value(call_node, func_name_i, namespace_i, title)
            if (name in self._known_vars
                    and name not in self._input_backed_vars
                    and not self._known_var_is_lexically_shadowed(name)):
                val = self._known_vars[name]
                if isinstance(val, bool):
                    return "true" if val else "false"
                if isinstance(val, (int, float)):
                    return number_cpp(val)
                return f'std::string("{self._cpp_string_escape(val)}")'
            return name

        # Identifier tokens only: a string literal's text is not identifiers
        # (a literal that spells an input's or a constant's name stays as is).
        return sub_identifiers(expr, _sub)

    def _lower_reset_expr_via_visitor(
        self, node: ASTNode, pine_type: PineType = PineType.INT,
        constants: dict[str, ASTNode] | None = None,
    ) -> str | None:
        """Lower the expanded argument through the expression visitor the statement path uses,
        so operator grouping and Pine numeric typing are preserved identically
        (Pine ``/`` always yields float; ``math.*`` returns double; branches are
        parenthesized). Reuses ``_visit_binop`` etc.; nothing is re-typed here.

        Input-backed variables render as override-aware ``get_input_*()`` reads
        (not member refs) via ``_reset_input_getter_mode`` — the reset can run
        in ``evaluate_security`` before the input members are initialised, so it
        must not depend on their init order. Inline ``input(...)`` calls and
        ``math.*`` / ``timeframe.*`` members lower through the visitor's own
        handlers (same C++ the statement path would emit).

        ``constants`` are the names the argument reads that are worked out
        first, each once. A constant has the type its expression has where a
        script stores it, so the value is the one the script's variable gets.

        Returns None if lowering fails, so the caller can use the fallback."""
        prev = self._reset_input_getter_mode
        self._reset_input_getter_mode = True
        self._length_constants = {}
        lines = ""
        try:
            for name, value in (constants or {}).items():
                cpp_type = self._infer_type(value)
                text = self._coerce_int_slot(self._visit_expr(value), value, cpp_type)
                lines += f"const {cpp_type} {name} = {text}; "
                self._length_constants[name] = cpp_type
            rendered = self._visit_expr(node)
        except Exception:
            return None
        finally:
            self._reset_input_getter_mode = prev
        if not rendered:
            return None
        # Replace only the base renderer's narrowing of a float setting.
        # Its test matches a ``std::*`` call or one of the engine's math
        # functions, a ``(double)`` division coercion,
        # or a ``timeframe.*`` helper (which references script_tf_).
        # A bare int / identifier length carries none of these and is left
        # unwrapped, so simple sites stay byte-identical to the legacy output.
        # A constant can be a double.
        if (lines or "std::" in rendered or calls_pine_math(rendered)
                or "(double)" in rendered or "script_tf_" in rendered):
            if pine_type == PineType.FLOAT:
                # Check an integer's sentinel before promoting it to double.
                rendered = self._coerce_double_slot(rendered, node)
            else:
                rendered = checked_int_length(rendered)
        return f"([&]() {{ {lines}return {rendered}; }}())" if lines else rendered


    def _ta_run_ctor_args(self, site: TACallSite) -> tuple[list[str], bool]:
        """The constructor arguments a chart TA site runs with, and whether any
        is a runtime expression: an input- or timeframe-backed argument as its
        override-aware runtime read, one the run's set-up has worked out as
        the member that keeps it, a compile-time one as its value, any other
        as the placeholder ``1`` (the constructor guard refuses those first).
        The ``_ta_initialized_`` reset and ``precalculate()`` both build the
        site from these, so a precalculated series is sized like the live
        indicator; built from the compile-time values instead, it kept the
        input's default (or ``1``) under every override."""
        args: list[str] = []
        any_runtime = False
        nodes = self._ta_handed_ctor_args(site)
        set_up = self._ta_set_up_args(site)
        for arg_pos, a in enumerate(site.ctor_args):
            if arg_pos in set_up:
                args.append(set_up[arg_pos][0])
                any_runtime = True
                continue
            param = self._ta_ctor_param(site, arg_pos)
            pine_type = param.pine_type if param is not None else PineType.INT
            # The value a written declaration holds at the call's line, not
            # the final value the reset expression spells.
            at_line = self._ta_ctor_arg_at_line(nodes[arg_pos])
            rt = None if at_line else self._runtime_ctor_arg_for_reset(
                a, pine_type, self._ta_ctor_takes_an_int(site, arg_pos))
            if at_line:
                rendered = at_line
            elif rt is not None:
                rendered = rt
                any_runtime = True
            else:
                resolved = self._resolve_ta_ctor_arg(a)
                rendered = resolved if self._is_compile_time_value(resolved) else "1"
            if self._ta_ctor_arg_is_bool(site, arg_pos):
                rendered = self._ta_ctor_bool_cpp(rendered)
            args.append(rendered)
        return args, any_runtime

    def _collect_ta_runtime_resets(
        self,
        *,
        security_source_node: ASTNode | None = None,
    ) -> tuple[list[str], dict[int, list[str]]]:
        """Collect per-run resets and the resets that need an open request's cursor."""
        resets: list[str] = []
        instance_resets: dict[int, list[str]] = {}
        if not self.ctx.ta_call_sites:
            return resets, instance_resets

        # Main-context TA objects
        for _ta_idx, site in enumerate(self.ctx.ta_call_sites):
            if _ta_idx in self._dead_ta_indices:
                continue
            if not site.ctor_args:
                continue
            if self._ta_dynamic_plan(site) is not None:
                continue
            runtime_args, any_runtime = self._ta_run_ctor_args(site)
            if any_runtime:
                resets.append(
                    f"{site.member_name} = {self._ta_member_cpp_type(site)}({', '.join(runtime_args)});"
                )

        # Each specialized request has its own TA sites. Use the same
        # arguments here as in the constructor.
        for info in self._security_eval_info:
            for idx, variants in (info.get("ta_variants") or {}).items():
                site = self.ctx.ta_call_sites[idx]
                if (
                    security_source_node is not None
                    and site.node is not security_source_node
                ):
                    continue
                if not site.ctor_args:
                    continue
                for variant in variants:
                    stack = variant.get("binding_stack", ())
                    if self._ta_security_plan(info["sec_id"], site, stack) is not None:
                        continue
                    ctor_args, ctor_arg_stability = self._security_ta_ctor_args_for_variant(
                        info["sec_id"], site, stack)
                    runtime_args = []
                    any_runtime = False
                    for arg_pos, a in enumerate(ctor_args):
                        param = self._ta_ctor_param(site, arg_pos)
                        pine_type = param.pine_type if param is not None else PineType.INT
                        rt = self._runtime_ctor_arg_for_reset(
                            a, pine_type, self._ta_ctor_takes_an_int(site, arg_pos))
                        resolved = self._resolve_ta_ctor_arg(a)
                        lowered_variant = ctor_arg_stability is not None
                        stable_variant_arg = (
                            lowered_variant and ctor_arg_stability[arg_pos]
                        )
                        if (
                            rt is None
                            and stable_variant_arg
                            and not self._is_compile_time_value(resolved)
                        ):
                            # This is trusted C++ from _build_security_expr: its
                            # fully helper-bound AST passed _expr_is_stable, or
                            # is fixed (_security_fixed_ctor_nodes).
                            rt = self._security_int_ctor_cpp(info["sec_id"], site, arg_pos, a, stack)
                        if (
                            rt is None
                            and lowered_variant
                            and not self._is_compile_time_value(resolved)
                        ):
                            arg_nodes = self._security_ta_ctor_arg_nodes(site)
                            self._refuse_security_ta_ctor_arg(
                                site, arg_pos, a,
                                arg_nodes[arg_pos] if arg_pos < len(arg_nodes) else None,
                                stack,
                            )
                        if rt is not None:
                            rendered = self._ta_payload_cpp(rt, info["sec_id"])
                            any_runtime = True
                        else:
                            rendered = (
                                resolved
                                if self._is_compile_time_value(resolved)
                                else "1"
                            )
                        if self._ta_ctor_arg_is_bool(site, arg_pos):
                            rendered = self._ta_ctor_bool_cpp(rendered)
                        runtime_args.append(rendered)
                    if any_runtime:
                        args = ", ".join(runtime_args)
                        target = resets
                        # A direct or helper-bound cursor read needs the new
                        # instance. Input-only lengths still seed its prototype.
                        if (info.get("runtime_context")
                                and info["tf_expr"] in cpp_code_only(args)):
                            target = instance_resets.setdefault(info["sec_id"], [])
                        target.append(
                            f"{variant['member_name']} = {self._ta_fixed_cpp_type(site)}({args});"
                        )

        return resets, instance_resets

    def _emit_ta_runtime_reset(self, lines: list[str], indent: int = 2) -> dict[int, list[str]]:
        """Emit the first-use strategy reset and return the resets owned by each factory."""
        resets, instance_resets = self._collect_ta_runtime_resets()
        if not resets:
            return instance_resets

        pad = "    " * indent
        lines.append(f"{pad}if (!_ta_initialized_) {{")
        for r in resets:
            lines.append(f"{pad}    {r}")
        lines.append(f"{pad}    _ta_initialized_ = true;")
        lines.append(f"{pad}}}")
        return instance_resets


class DeclarationReads(CodeGen):
    """Use chart storage, but expose constants only in declaration order."""

    def __init__(self, ctx: AnalyzerContext, bindings, budget: TimeBudget | None = None):
        self.ctx = replace(ctx, identifier_decl_bindings=bindings)
        self._array_ids = ArrayIDs()
        self._budget = budget
        self._init_scalar_reads()
        self._var_names = set()
        self._outer_var_init_reads = set()

        @cache
        def chart():
            # Only the constant reader sees the header bindings.
            generator = CodeGen(ctx, budget)
            generator._prepare_runtime_scalar_var_initializers()
            return generator

        self._chart = chart

    def member_type(self, declaration: VarDecl) -> str | None:
        return self._chart()._plain_member_types.get((id(declaration), declaration.name))

    def read_binding(self, node, known_values):
        """Ask the chart's inline lookup about the actual bound read."""
        value = self._inline_scalar_value(node)
        if value is not None:
            return FoldedBinding(value, known_scalar_cpp_type(value))
        return known_values[node.name]
