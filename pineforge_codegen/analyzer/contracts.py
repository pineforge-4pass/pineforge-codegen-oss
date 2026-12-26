"""Output data structures emitted by the analyzer (its contract with the codegen).

These dataclasses form the contract that ``Analyzer.analyze()`` exports
to the codegen. Pulling them into a sibling module breaks the
``base`` <-> ``call_handlers`` import cycle: previously
``analyzer/base.py`` imported ``CallHandlers`` from
``analyzer/call_handlers.py`` and ``call_handlers.py`` imported
``FuncInfo`` / ``TACallSite`` / ``FixnanCallSite`` / ``SecurityCallInfo``
back from ``base.py``. Putting the dataclasses here gives a strict
DAG (``call_handlers``, ``base``, ``__init__`` all import from
``contracts``; nothing reaches back).

The module is named ``contracts.py`` rather than the more obvious
``dataclasses.py`` so it does NOT shadow Python's stdlib
``dataclasses`` module.

Adding new analyzer outputs: append a new ``@dataclass`` here and
re-export it through ``analyzer/__init__.py``. Do NOT define them on
``Analyzer.base`` — that's how the cycle drifts back in.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, NamedTuple

from ..ast_nodes import NaLiteral
from ..symbols import PineType, TypeSpec


class TupleShape(NamedTuple):
    """What a value made of several values holds, member by member."""
    size: int
    # The kind and the full type of each member; empty where none is known.
    types: tuple = ()
    specs: tuple = ()
    # Where a written tuple gives nothing but ``na`` for a member, else None.
    missing: tuple = ()


class CallableResult(NamedTuple):
    """What a function or a method gives: the value of its last line."""
    pine_type: Any             # PineType
    # The full type, where the kind alone does not say it or was not known.
    type_spec: Any = None
    # The name of the object or drawing it gives.
    udt_name: str | None = None
    # Its members, when it gives several values.
    shape: TupleShape | None = None


@dataclass
class TACallSite:
    """One ``ta.*`` function call-site -> one C++ member instance."""
    member_name: str           # e.g., "_ta_rsi_1"
    class_name: str            # e.g., "ta::RSI"
    ctor_args: list[str]       # e.g., ["14"]
    compute_args: list         # AST nodes for compute() call args
    returns_tuple: bool        # e.g., MACD, supertrend
    node: Any = None           # the FuncCall AST node
    is_static: bool = False    # true if global scope & arguments are recursively static
    # Name of the user function that OWNS this site, or None for a top-level
    # site. For an ORIGINAL site this is the function whose body textually
    # contains the ``ta.*`` call. For a CLONE minted in
    # ``_handle_user_func_call`` this is the CALLEE (the function being
    # called, NOT the caller whose body visit triggered the clone) -- the
    # clone belongs to the callee's per-call-site namespace.
    #
    # The codegen's dead-code pass keys off this rather than off
    # ``func_ta_ranges`` slices, because a function's slice can include
    # clones of ANOTHER (live) function's sites (minted while visiting a
    # caller's body). Marking such a borrowed clone dead would leave the
    # owning callee's emitted clone body referencing undeclared members
    # (``_ta_change_*_cs1``).
    owner_func: str | None = None
    # The AST nodes ``ctor_args`` were spelled from, in the same order (the
    # nodes of the textual call: a clone keeps its template's). Empty for the
    # shim sites that build their ctor args another way. The series- and
    # simple-length lowering renders a length the constructor cannot take
    # from these at the call site.
    ctor_nodes: list = field(default_factory=list)
    # ``ctor_args`` as a message shows them: every operation as the script
    # wrote it.
    shown_ctor_args: list[str] = field(default_factory=list)


@dataclass
class FuncInfo:
    """Resolved info for a Pine function (or UDT instance method)."""
    name: str
    param_types: list          # list of PineType
    return_type: Any           # PineType
    node: Any = None           # the FuncDef AST node
    returns_tuple: bool = False
    tuple_element_count: int = 0
    # UDT instance methods: name is "TypeName.methodName"; node is synthetic FuncDef.
    is_udt_method: bool = False
    udt_type_name: str | None = None
    # Parallel to ``node.params``; each entry is the AST default expression
    # for that parameter, or ``None`` if no default was declared. Currently
    # populated only for UDT instance methods so codegen can fill in
    # missing args at the call site: ``s.scale()`` of
    # ``method scale(Sample self, float by = 2)``.
    param_defaults: list = field(default_factory=list)
    # When the function's body returns a UDT instance (last expression is
    # ``TypeName.new(...)`` for a user-defined type), this is the UDT
    # struct name. The codegen uses it to (a) emit the function's C++
    # return type as ``Sample`` instead of the generic ``double`` fallback
    # and (b) thread the UDT through to the caller's symbol table so
    # ``Sample s = build_sample(...)`` then ``s.score()`` dispatches
    # correctly.
    udt_return_type: str | None = None
    # Parallel to ``node.params``; each entry is a ``TypeSpec`` (or ``None``)
    # carrying UDT / drawing-handle / precise-scalar typing that the coarse
    # ``param_types`` (PineType) cannot represent. Populated from the
    # function's declared parameter type hints (authoritative) and, for
    # untyped params, from the call-site argument type. The codegen prefers
    # this over ``param_types`` when emitting each parameter's C++ type so a
    # ``pivot hi`` parameter emits as ``pivot hi`` (not ``double hi``) and an
    # untyped ``s`` used as a string emits as ``std::string s``.
    param_type_specs: list = field(default_factory=list)
    # Exact ``TypeSpec`` of the function's return value when downstream
    # expression inference needs more than the coarse ``return_type`` slot.
    # This primarily carries arrays/maps and also direct-terminal primitive
    # array-element reads, whose cached spec prevents inference from re-visiting
    # a stateful UDF call. UDT / drawing-handle returns use ``udt_return_type``;
    # tuple returns use ``returns_tuple``.
    return_type_spec: Any = None


@dataclass
class FixnanCallSite:
    """Per-call-site state for ``fixnan(...)`` (one previous-value member each)."""
    member_name: str           # e.g., "_prev_fixnan_1"
    pine_type: Any             # PineType
    node: Any = None           # the FuncCall AST node (for variant-aware lookup)
    # Name of the user function that OWNS this site, or None for a top-level
    # site. Mirrors ``TACallSite.owner_func``: the codegen's dead-code pass
    # and per-variant clone logic key off this so a fixnan site minted inside
    # a dead caller's body but cloned for a live callee survives, and each
    # emitted function variant references its OWN fixnan member.
    owner_func: str | None = None


@dataclass
class MutableGlobalInfo:
    """Bookkeeping for a global variable that the codegen may need to shadow inside ``request.security`` evaluators."""
    name: str
    pine_type: Any
    is_series: bool = False
    is_var: bool = False
    decl_node: Any = None
    source_stmts: list = field(default_factory=list)
    declaration_type: TypeSpec | None = None

    @property
    def is_plain_scalar(self) -> bool:
        spec = self.declaration_type
        return (not self.is_var and spec is not None and spec.kind == "primitive"
                and spec.name in {"float", "int", "int64", "bool", "string", "color"})

    @property
    def holds_array(self) -> bool:
        """An array that some line of the script fills: not one that is ``na``
        on every bar."""
        spec = self.declaration_type
        return (spec is not None and spec.kind == "array"
                and (len(self.source_stmts) > 1
                     or not isinstance(getattr(self.decl_node, "value", None), NaLiteral)))


@dataclass
class SecurityCallInfo:
    """Resolved metadata for one ``request.security(...)`` /
    ``request.security_lower_tf(...)`` call-site.

    ``is_lower_tf_array`` distinguishes the two builtins. When true the
    codegen lowers the call to a ``std::vector<T>`` accumulator (one
    element per synthesised lower-TF sub-bar of the current chart bar)
    rather than a scalar ``_req_sec_<id>``; the runtime side rejects
    the call at validation time if the requested TF is not strictly
    finer than the chart's input TF."""
    sec_id: int
    timeframe: Any
    expression: Any
    returns_tuple: bool
    tuple_size: int
    # Exact helper/direct tuple element types. Empty for scalar calls and for
    # legacy/TA tuple records whose runtime result struct already defines its
    # field types. User-defined request.security helpers use this to select
    # numeric-double versus homogeneous-bool aggregate storage without
    # guessing in codegen.
    tuple_element_types: tuple[PineType, ...] = ()
    gaps: Any = None
    lookahead: Any = None
    ta_range: Any = None
    # request.security(ticker.heikinashi(syminfo.tickerid), ...) — the chart's own
    # symbol read as Heikin-Ashi candles. The engine applies the HA OHLC transform
    # to each (aggregated) bar before evaluating the security expression; the
    # expression's close/open/high/low therefore see HA values. Same-symbol only.
    heikinashi: bool = False
    # The id can name the chart's plain candles or its Heikin-Ashi ones, and
    # only the run can tell which (``useHA ? ticker.heikinashi(id) : id``).
    candles_chosen: bool = False
    # The candles the id can name on the chart's bars and on Heikin-Ashi ones, where
    # another request of such bars makes this one (``ScriptIndex.candles``).
    candles: tuple[frozenset, frozenset] = (frozenset({"plain"}),) * 2
    depends_on_mutable_globals: bool = False
    mutable_globals: tuple[str, ...] = ()
    # Of each variable of the script, how many of the lines that write it stand
    # above this request. Only those are worked out on the requested bars: what
    # a line below writes, the request never sees. A name without a number
    # counts every line (a request in a function).
    lines_above: dict[str, int] = field(default_factory=dict)
    is_lower_tf_array: bool = False
    # Name of the specialized helper containing the request ("" at global scope).
    containing_func: str = ""
    # The kind of what a scalar payload gives: STRING, COLOR or FLOAT, na until
    # the first requested value; of a lower-timeframe request the payload's own.
    result_type: PineType = PineType.FLOAT
    # Whether that FLOAT stands for a bool.
    gives_bool: bool = False
    # The call's symbol argument (None when omitted).
    symbol: Any = None
    # The call sits in a helper no top-level statement reaches: it never runs.
    dead: bool = False
    # A request whose symbol is not the chart's on every path
    # (``external_requests.SYMBOL_LOWERINGS``): registered with the ``symbol``
    # string and ``ignore_invalid_symbol`` (the node, or None).
    foreign: bool = False
    ignore_invalid: Any = None
    # A ``foreign`` request no other symbol's bars serve: it reads the chart's
    # for the chart's own symbol only.
    chart_only: bool = False
    # A request opened where its line is reached, with the symbol, timeframe
    # and currency that come there (``security_contexts.OPENED_ANNOTATION``).
    opened: bool = False
    # The request call's source location (``request_discovery`` names the
    # site by its line).
    loc: Any = None
    # Source-order request number, if the pass after the
    # visit changed its replay boundary: a direct string read joined or left,
    # or, for a request in a function, a store below the function joined new
    # dependencies or string histories. A refusal can undo just that change.
    # Where an array joined too, it is ``~sec_id``: a refusal undoes the arrays
    # first.
    string_replay_origin: int | None = None
    # String declarations whose history the request's own expression reads,
    # by name in reading order. They join ``mutable_globals`` after the visit
    # under the shared replay check; one registered as a current value leaves
    # when a store feeding it before the call would be passed over.
    string_history_reads: dict = field(default_factory=dict)
    # Optional target currency of the request, distinct from the symbol's quote.
    currency: Any = None
    # How many of the last requested bars the request reads (the node, or None for all).
    calc_bars_count: Any = None
    # ``ignore_invalid_timeframe`` of a lower-timeframe request (the node, or None where a
    # timeframe larger than the caller's stops the run).
    ignore_invalid_timeframe: Any = None
    # The expression as the script wrote it, where lines of the script work it
    # out (``requested_lines``): ``expression`` then names what they give.
    own_lines: Any = None
    # The full type of what ``expression`` gives, or of each part of a tuple, None
    # for each that isn't known.
    given: tuple = ()


@dataclass
class AnalyzerContext:
    """Output bundle of the analyzer; consumed by the codegen.

    Keep a single class instead of a dict so consumers can rely on
    typed attribute access. Fields with mutable defaults use
    ``field(default_factory=...)`` so multiple ``Analyzer`` runs
    don't share state."""
    ast: Any                   # Program node
    symbols: Any               # SymbolTable
    ta_call_sites: list = field(default_factory=list)
    series_vars: set = field(default_factory=set)
    # Exact emitted member identities for persistent ``var``/``varip``
    # bindings that are history-referenced.  Unlike ``series_vars`` this set
    # preserves sibling-block renames such as ``x__blk1``.
    series_var_members: set = field(default_factory=set)
    # Exact VarDecl node ids whose binding is history-referenced.  This lets
    # codegen distinguish a scalar local shadow from a same-named global
    # Series without relying on the raw-name union above.
    series_decl_nodes: set = field(default_factory=set)
    # Exact declaration binding keys ``(node_id, raw_name)``.  TupleAssign has
    # one AST node for several independently scoped names, so node identity
    # alone cannot say which destructured element owns history storage.
    series_decl_bindings: set = field(default_factory=set)
    # Raw names of exact declaration-bound, non-persistent Series storage.
    # This excludes history parameters and global reads observed from inside a
    # callable, both of which also appear in legacy raw series inventories.
    nonpersistent_series_decl_names: set = field(default_factory=set)
    series_bar_fields: set = field(default_factory=set)
    var_members: list = field(default_factory=list)   # [(name, PineType, init_expr_str)]
    func_infos: list = field(default_factory=list)
    fixnan_sites: list = field(default_factory=list)
    # Per-function fixnan site ownership (func_name -> list of indices into
    # ``fixnan_sites``). Used by the codegen to clone fixnan members per
    # call-site variant and to skip fixnan state owned by dead functions.
    func_fixnan_indices: dict = field(default_factory=dict)
    # (func_name, cs_idx) -> {orig_member_name: cloned_member_name}. Like
    # ``func_cs_ta_clone_names`` but for fixnan: populated only when the
    # default ``{base}_cs{cs_idx}`` clone name collides.
    func_cs_fixnan_clone_names: dict = field(default_factory=dict)
    strategy_params: dict = field(default_factory=dict)
    diagnostics: list = field(default_factory=list)    # warnings
    filename: str = "<stdin>"
    global_var_decls: list = field(default_factory=list)  # [(name, PineType)] non-var global scope vars
    global_expr_map: dict = field(default_factory=dict)   # name -> defining AST expr (global, non-var)
    # Script string declarations read through [] in a requested expression.
    # Keep the declaration so a price of the same spelling (including in
    # the declaration's own initializer) remains an independent binding.
    requested_string_history_globals: dict = field(default_factory=dict)
    # Exact lexical binding scope for each visited Identifier AST node.  Raw
    # name lookup is not enough once a UDF parameter, block local, or loop
    # iterator shadows a same-spelled global binding.
    identifier_binding_scopes: dict = field(default_factory=dict)  # id(Identifier) -> scope name | None
    # First lexical resolution to an exact declaration binder. Scope names
    # such as "for" are shared by sibling and nested loops.
    identifier_decl_bindings: dict = field(default_factory=dict)  # id(Identifier) -> (id(declaration), name) | None
    # The same for every name in the source: parameters, assignment targets and
    # keyword arguments too, which the one above can lack.
    written_decl_bindings: dict = field(default_factory=dict)  # id(Identifier) -> (id(declaration), name) | None
    # id(VarDecl) -> PineType for accepted differing primitive block shadows
    # and their direct script declarations. Other storage keeps its gates.
    primitive_block_shadow_types: dict = field(default_factory=dict)
    # Dedicated source-evidence family of each counted loop, keyed by start.
    # Legacy symbol storage remains independent (collection/callable inference).
    for_counter_types: dict = field(default_factory=dict)  # id(start) -> PineType
    # Exact declarations for identifier reads, retained after scopes unwind.
    # Loop binders and ordinary locals can share both a name and a scope label.
    identifier_binding_nodes: dict = field(default_factory=dict)
    # id(MemberAccess) -> user type of the object whose field is named, found
    # while its scope is open. One name can stand for objects of two types.
    field_receiver_types: dict = field(default_factory=dict)
    var_member_init_exprs: dict = field(default_factory=dict)  # var-member name -> init AST expr
    # id(VarDecl) -> (node, emitted member name, PineType, rendered initializer,
    #                 is function/method scoped)
    var_member_metadata_by_node: dict = field(default_factory=dict)
    # id(VarDecl) -> exact structured declaration type.  Name-keyed type
    # registries cannot distinguish sibling/callable persistent bindings.
    var_member_type_specs_by_node: dict = field(default_factory=dict)
    # id(VarDecl) -> owning callable key (``FuncInfo.name``), or None for
    # top-level/on-bar persistent bindings.
    var_member_owners_by_node: dict = field(default_factory=dict)
    # Per-call-site TA member cloning for user functions:
    func_ta_ranges: dict = field(default_factory=dict)    # func_name -> (start_idx, end_idx)
    # Exact TA indices belonging to each callable path. ``func_ta_ranges`` is
    # retained as the legacy stateful-callable marker, but a widened min/max
    # range can contain unrelated sites allocated between two borrowed sites.
    func_ta_indices: dict = field(default_factory=dict)   # func_name -> [site_idx, ...]
    func_call_cs_map: dict = field(default_factory=dict)  # call_node_id -> (func_name, call_site_index)
    # Strict typed-method bindings: (call node id, Type.method) -> BoundMethodArgs.
    method_call_bindings: dict = field(default_factory=dict)
    # call node id -> every method that call can mean, each as Type.method.
    # Without a binding, the copy of the function around it tells which one runs.
    method_call_targets: dict[int, set[str]] = field(default_factory=dict)
    # Removed lexical nested-call mappings inherit their natural parent's
    # active cs index. Fresh context-sensitive parents have no such index, so
    # codegen uses this exact node -> callee identity to compose dispatch.
    func_inherited_call_names: dict = field(default_factory=dict)
    func_call_site_counts: dict = field(default_factory=dict)  # func_name -> int
    # (caller, caller type index, call node id) -> callee type index.
    # A shared written call can have more signatures than state slots.
    # Only its state index belongs in func_call_cs_map.
    func_call_type_indices: dict[tuple[str, int, int], int] = field(default_factory=dict)
    # Functions without a state that have one copy for each mixture of argument
    # types: all calls with one mixture run the same copy.
    func_copies_by_type: set = field(default_factory=set)
    # Exact primitive parameter/return types for each emitted written-callsite
    # variant.  Untyped Pine parameters are independently specialized at every
    # written call; collapsing these onto FuncInfo's first observed type makes
    # generated semantics depend on source order (for example one ``src[1]``
    # helper called with both ``bar_index`` and ``close``).
    func_callsite_param_types: dict = field(default_factory=dict)
    func_callsite_return_types: dict = field(default_factory=dict)
    # Exact argument/return value types retain collection element types, object
    # identities and strings independently of the coarse primitive profiles.
    func_callsite_param_specs: dict = field(default_factory=dict)
    func_callsite_return_specs: dict = field(default_factory=dict)
    # Function and copy (``None`` for its one body) -> id of a declaration, or
    # of an expression with a history mark -> the type of the array it gives
    # there, where the definition has another one.
    func_callsite_array_specs: dict = field(default_factory=dict)
    # Function and copy, as above -> (id of a declaration, name) -> the
    # declaration, for each name that is given a text there.
    func_callsite_texts: dict = field(default_factory=dict)
    func_value_call_edges: dict = field(default_factory=dict)
    func_value_return_specs: dict = field(default_factory=dict)
    # Declaration-time parameter specs, before any call-site inference fills
    # untyped slots on the legacy FuncInfo record.  Codegen uses this to apply
    # variant overrides only to genuinely untyped parameters.
    func_declared_param_type_specs: dict = field(default_factory=dict)
    # Functions needing separate bodies for their callees, fixnan state or
    # parameter types even without TA calls or series/var members of their own.
    func_security_clone_only: set = field(default_factory=set)
    # Functions and methods that cannot keep a session.* flag's history per
    # call site (name -> why): methods that a call can mean among several and
    # their callees, or those a UDT field default reaches. Codegen refuses a
    # session.<flag>[k] it emits in one of them.
    session_history_unsafe: dict = field(default_factory=dict)
    # Functions that read a flag at an offset this analysis did not clone:
    # no per-call Series. A read of theirs the C++ holds asks
    # pineforge_codegen._generate to clone them.
    session_uncloned: frozenset = frozenset()
    # (func_name, cs_idx) -> {orig_member_name: cloned_member_name}. Populated by
    # the analyzer ONLY for clones whose default ``{base}_cs{cs_idx}`` name would
    # collide with a clone minted through another enclosing function; lets codegen
    # use the disambiguated name instead of re-deriving a colliding one.
    func_cs_ta_clone_names: dict = field(default_factory=dict)
    # UDT / enum definitions:
    udt_defs: dict = field(default_factory=dict)          # type_name -> {field_name: PineType}
    enum_defs: dict = field(default_factory=dict)         # enum_name -> [member names]
    enum_member_strings: dict = field(default_factory=dict)  # enum_name -> [str values]
    # request.security calls (see SecurityCallInfo):
    security_calls: list = field(default_factory=list)
    # Loops of the script, by their id, whose passes step what a request has one
    # slot for on a bar: it can't repeat them (``plan_security_rebind_stmt``).
    stateful_loops: frozenset[int] = frozenset()
    # The calls that alone make a timeframe move with the bars, such as
    # ``time("60")``, as codegen meets them. None: it takes them as fixed.
    moving_timeframe_calls: set[int] | None = field(default_factory=set)
    global_mutable_infos: dict = field(default_factory=dict)  # name -> MutableGlobalInfo
    # AST-authoritative top-level non-var binding names.  Unlike
    # ``global_var_decls``, this is not filtered through legacy raw Series
    # tracking and therefore survives same-named callable history state.
    ordinary_global_binding_names: set = field(default_factory=set)
    # Exact subset whose own top-level declaration is history-bearing.  A raw
    # callable Series name does not promote a same-named scalar/map global.
    ordinary_global_series_names: set = field(default_factory=set)
    # Per-function var_members + series_vars (used when emitting per-function call-site variants):
    func_var_members: dict = field(default_factory=dict)
    # Ordinary FuncDef persistent locals keep their Pine spelling in
    # ``func_var_members`` for lexical/type analysis.  When its storage would
    # collide with another persistent lexical declaration, this owner-scoped
    # overlay carries the collision-safe class-member identity instead:
    # ``func_name -> {raw_name: emitted_member_name}``.
    #
    # Keeping lexical and storage identity separate is important.  Clone maps
    # operate on emitted members, while a function body must not see the new
    # member until its declaration has executed (so an earlier same-named
    # global read remains lexical Pine, not the future local).
    func_var_storage_names: dict = field(default_factory=dict)
    func_series_vars: dict = field(default_factory=dict)
    # Function or method -> script variables and built-in ones (``bar_index``,
    # ``ta.tr``) its body reads
    # through history, in source order, and id(Subscript) -> (owner, name,
    # Subscript) per read. TradingView keeps that history per call site, so
    # codegen gives each emitted body its own chart-clocked buffer of the
    # variable.
    func_global_history_reads: dict = field(default_factory=dict)
    # Array and matrix variables whose history the script reads, by name
    # (pineforge_codegen/collection_history.py HistoryVariable).
    collection_history: dict = field(default_factory=dict)
    func_global_history_nodes: dict = field(default_factory=dict)
    # FuncDef owner -> declaration-bound non-persistent history-local names.
    # Parameters are deliberately excluded so a same-named qualified
    # persistent member does not manufacture a bogus raw/clone Series.
    func_nonpersistent_series_vars: dict = field(default_factory=dict)
    # Per-function exact return TypeSpec (see FuncInfo.return_type_spec).
    func_return_type_specs: dict = field(default_factory=dict)
    # var_name -> UDT type name for variables instantiated via TypeName.new(...)
    udt_var_types: dict[str, str] = field(default_factory=dict)
    # var_name -> structured collection/UDT type metadata
    collection_types: dict[str, TypeSpec] = field(default_factory=dict)
    # (id(declaration), name) -> the type of a collection that the script
    # declares outside a function. By the name alone the last one counts.
    script_collections: dict[tuple[int, str], TypeSpec] = field(default_factory=dict)
    # Stable callable key -> raw local name -> collection TypeSpec.  Function
    # and method locals are lexical: two callables may both declare ``values``
    # with unrelated collection kinds/element types, so they cannot share the
    # top-level raw-name registry above.
    func_collection_types: dict[str, dict[str, TypeSpec]] = field(default_factory=dict)
    # id(immediate branch/loop owner) -> raw local name -> collection TypeSpec.
    # Sibling lexical blocks may reuse one raw name with unrelated kinds, so
    # their bindings cannot be collapsed into ``func_collection_types``.
    block_collection_types: dict[int, dict[str, TypeSpec | None]] = field(default_factory=dict)
    # Block id -> owning FuncInfo key. Used for dead-callable header filtering
    # and exact persistent-member TypeSpec lookup outside callable emission.
    block_collection_owners: dict[int, str] = field(default_factory=dict)
    # id(callable-local VarDecl) -> exact collection TypeSpec, or None for a
    # non-collection declaration that lexically tombstones an outer binding.
    callable_collection_bindings: dict[int, TypeSpec | None] = field(default_factory=dict)
    # id(callable-local VarDecl, or read of any other name of a callable) -> its
    # type. Once the callable's scope is closed, the name alone finds the
    # script's variable of that name.
    callable_name_types: dict[int, tuple[PineType, TypeSpec | None]] = field(default_factory=dict)
    # Declaration node id -> owning callable key.  Persistent-member emission
    # happens outside the analyzer's lexical scope, so raw names alone cannot
    # distinguish a real persistent collection from a same-named ordinary
    # local in another callable.
    callable_collection_binding_owners: dict[int, str] = field(default_factory=dict)
    # UDT name -> field_name -> structured type metadata
    udt_field_type_specs: dict[str, dict[str, TypeSpec]] = field(default_factory=dict)
    # id(block_node) -> {raw_var_name: scope_unique_member_name} for block-scoped
    # ``var``/``varip`` declarations whose raw name collides with a same-named
    # block var in a sibling scope. Codegen activates the rename via
    # ``_active_var_remap`` while emitting that block's statements so reads/writes
    # of the var resolve to the disambiguated member.
    block_var_renames: dict[int, dict[str, str]] = field(default_factory=dict)
    # ``// @pf-trace name=expr`` pragmas in source order. Populated by
    # :func:`pineforge_codegen.pragmas.extract_pf_trace_pragmas` from
    # the original source text. Analyzer registers their built-in history
    # reads at script scope. Codegen iterates this list to emit the
    # ``if (trace_enabled_) { trace(...); ... }`` block at the bottom
    # of every ``on_bar()``; an empty list means zero overhead is
    # emitted. Stored as ``list`` (not ``list[PfTracePragma]``) to
    # keep this module free of imports back into ``pragmas.py``.
    pf_trace_pragmas: list = field(default_factory=list)
