"""The history of an array, a matrix or a map variable (``a[k]``, ``m[k]``).

TradingView (``tests/fixtures/array_history_tv``) reads ``a[k]`` as a copy of
the collection as the variable left it k bars back -- a bar that skipped the
declaration, in a block or a function, shows the copy left last
(``tests/fixtures/call_memory``) -- not as the array the variable holds now: a
``var`` array's history is one element shorter than the array it keeps
growing. The copy is read-only: a change to it, to a slice of it or through a
variable or a parameter bound to it stops the run (RE10051), and a method on it before the
variable has a history stops the run too (RE10052 for an array, RE10053 for a
matrix). A ``for...in`` loop over ``a[k]`` iterates the array the variable
holds now. A map's past is a copy too: a key put in since is not in it, and one
taken out since still is.

The codegen keeps such a variable's own ``std::vector``, matrix or map, so every
operation on the variable keeps its C++, and beside it the copies its
bars left (``COLLECTION_HISTORY_CPP``): each bar that runs the declaration --
each bar, for a top-level ``var`` -- opens a slot, and the end of the bar
(or the next declaration of the same name, in a sibling block) closes it with
a copy of the value. ``a[1]`` used to lower to the current array's element 1
and ``m[1]`` to a ``Series<double>``; neither compiled where the script reads
an array or a matrix.

An expression with a history mark (``(c ? a : b)[1]``, ``f()[1]``) is a variable
of the block its statement stands in, without a name: ``[k]`` reads the array it
gave k bars back, not the past of the array it gives now.

``CollectionHistoryChecker.decide`` gives every read one of three outcomes:

* ``SUPPORTED``: a variable, wherever it is declared, a tuple's names included,
  or an expression, read where a built-in reads or changes it, by ``na()``, as a
  ``for...in`` iterable, bound for reads or concat, given to a function that only
  reads it, or handed on through a selection's arm, a function's result, a
  tuple or a field. Chart callables keep the history of what they declare, of
  their parameters and of the script variables they read per written call.
  The analyzer annotates the read (``COLLECTION_HISTORY_ANNOTATION``).
* ``LEGACY``: an element-compatible use outside the tracked histories
  keeps the current-element lowering and its warning, as does an unused
  function body that needs no storage.
* ``REFUSED``: what TradingView refuses (CE10123, CE10173, CE10101, CE10122,
  CE10009, CE10013), and the TradingView-valid uses whose earlier lowering
  could not compile (it read an element where the script needs the
  collection, or the current collection where it needs a value): an unchecked
  write through a history binding, a slice or a field, and a read in a request
  or in a function that a request calls.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .array_binding import array_result_spec
from .ast_nodes import (
    Assignment, BinOp, ExprStmt, ForInStmt, ForStmt, FuncCall, FuncDef,
    Identifier, IfStmt, MemberAccess, MethodDef, NumberLiteral, Program,
    Subscript, SwitchStmt, Ternary, TupleAssign, TupleLiteral, UnaryOp,
    VarDecl, WhileStmt,
)
from .diagnostic_codes import render_diagnostic
from .limits import iter_ast_nodes, syntax_children
from .symbols import SCALAR_TYPE_NAMES, TypeSpec, is_collection_count, method_receiver_type_name


# Set on a ``Subscript`` the checker supports: a dict with the variable
# (``var``), its history member (``member``), its kind (``array``, ``matrix``
# or ``map``) and TypeSpec (``spec``), and how the value is used (``use``):
# ``read`` (a built-in reads it), ``change`` (a built-in changes it: the run
# stops), ``copy`` (a value copy), ``reference`` (a nullable array ID),
# ``loop`` (a for...in iterable: the variable's current array, as
# TradingView iterates), ``na`` (``na()``) or ``requested`` (the requested
# evaluator owns and validates the array snapshot).
COLLECTION_HISTORY_ANNOTATION = "pf_collection_history"
HISTORY_CONCAT_ANNOTATION = "pf_history_concat"

SUPPORTED = "supported"
LEGACY = "legacy"
REFUSED = "refused"

# TradingView's runtime answers (fixtures/array_history_tv README).
HISTORICAL_CHANGE_MESSAGE = (
    "Cannot modify the elements of a historical array or any slices of that "
    "array. Instead of modifying an array referenced by an ID retrieved with "
    "the `[]` operator, create a shallow copy of the array with "
    "`array.copy()`, then modify the copy or a slice of that copy."
)
NA_ARRAY_MESSAGE = "Cannot call array methods when id of array is na."
NA_MATRIX_MESSAGE = "Cannot call matrix methods when id of matrix is na."
CONCAT_NA_PREFIX = "Error on bar "
CONCAT_NA_SUFFIX = ": Cannot call array methods when id of array is na."
CONCAT_HISTORY_PREFIX = "Error on bar "
CONCAT_HISTORY_SUFFIX = ": Cannot modify the elements of a historical array or any slices of that array. Instead of modifying an array referenced by an ID retrieved with the `[]` operator, create a shallow copy of the array with `array.copy()`, then modify the copy or a slice of that copy."

# The built-ins that change the collection they are called on (method
# syntax) or given first (namespace syntax).
ARRAY_CHANGING_METHODS = frozenset({
    "set", "push", "unshift", "insert", "pop", "shift", "remove", "clear",
    "fill", "sort", "reverse", "concat",
})
MATRIX_CHANGING_METHODS = frozenset({
    "set", "fill", "add_row", "add_col", "remove_row", "remove_col",
    "swap_rows", "swap_columns", "reshape", "reverse", "sort", "concat",
})
MAP_CHANGING_METHODS = frozenset({"put", "put_all", "remove", "clear"})
_CHANGING_METHODS = {
    "array": ARRAY_CHANGING_METHODS, "matrix": MATRIX_CHANGING_METHODS,
    "map": MAP_CHANGING_METHODS,
}

# The parameters (namespace positions) of the collections' built-ins that
# take a collection besides the first: every other one takes a value, where
# TradingView refuses an array (CE10123: fixtures/array_history_tv README).
_COLLECTION_SLOTS = {
    "array": {"concat": {1}, "covariance": {1}},
    "matrix": {"concat": {1}, "sum": {1}, "diff": {1}, "mult": {1},
               "kron": {1}, "add_row": {2}, "add_col": {2}},
    "map": {"put_all": {1}},
}

# Built-in namespaces whose functions share a name with an array method
# (``math.abs``, ``str.join``...): a call of theirs is no collection method.
_BUILTIN_NAMESPACES = frozenset({
    "math", "str", "ta", "strategy", "request", "input", "color", "timeframe",
    "syminfo", "barstate", "runtime", "log", "label", "line", "box", "table",
    "linefill", "polyline", "chart", "ticker", "map", "array", "matrix",
    "session", "alert",
})

# Built-ins that take numbers, strings or conditions only: TradingView refuses
# an array or a matrix for any of their arguments (CE10123; math.abs, nz,
# plot, a strategy quantity, ta.sma, label.new's text and log.info's message
# were checked: fixtures/array_history_tv README).
_SCALAR_FUNCTIONS = frozenset({
    "nz", "fixnan", "plot", "plotshape", "plotchar", "plotarrow", "plotbar",
    "plotcandle", "bgcolor", "barcolor", "fill", "hline", "alert",
    "alertcondition", "int", "float", "bool", "string", "color", "max_bars_back",
    "timestamp", "time", "time_close", "year", "month", "weekofyear",
    "dayofmonth", "dayofweek", "hour", "minute", "second",
})
_SCALAR_NAMESPACES = frozenset({
    "math", "ta", "strategy", "input", "color", "timeframe", "syminfo",
    "ticker", "label", "line", "box", "table", "linefill", "runtime",
})


def _element_name(spec) -> str | None:
    """``float`` / ``int`` / ``bool`` / ``string`` / ``color`` for a
    collection of primitives, ``udt`` for one of objects or drawings."""
    element = getattr(spec, "element", None)
    if element is None:
        return None
    return element.name if element.kind == "primitive" else "udt"

COLLECTION_HISTORY_CPP = r"""
// The history of an array or a matrix variable: TradingView's x[k] is a
// read-only copy of the collection as the variable left it at the end of its
// scope's execution k executions back (tests/fixtures/array_history_tv). The
// variable keeps its own value; each execution of its declaration (each bar,
// for a var) opens a slot, and the end of the bar closes it with a copy.
template <typename T>
struct _PFCollectionTraits;
template <typename T>
class _PFArrayHistoryValue;
template <typename E, typename A>
struct _PFCollectionTraits<std::vector<E, A>> {
    static std::shared_ptr<const std::vector<E, A>> freeze(const std::vector<E, A>& value) {
        return std::make_shared<const std::vector<E, A>>(value);
    }
    static std::vector<E, A> copy(const std::vector<E, A>& value) { return value; }
    static _PFArrayHistoryValue<std::vector<E, A>> reference(std::shared_ptr<const std::vector<E, A>> value) {
        return _PFArrayHistoryValue<std::vector<E, A>>(value);
    }
    static bool is_na(const std::vector<E, A>&) { return false; }
    static const char* na_message() {
        return "@NA_ARRAY_MESSAGE@";
    }
    static void na_stop() {
        _PF_COLLECTION_STOP("na_reference", "array", "@NA_ARRAY_MESSAGE@");
    }
    [[noreturn]] static void history_stop() {
        _PF_COLLECTION_STOP("historical_modified", "array", "@HISTORICAL_CHANGE_MESSAGE@");
    }
};
"""

# The matrix traits, emitted when the script uses the matrix types.
COLLECTION_HISTORY_MATRIX_CPP = r"""
template <>
struct _PFCollectionTraits<PineMatrix> {
    static std::shared_ptr<const PineMatrix> freeze(const PineMatrix& value) {
        if (value.is_na()) return nullptr;
        return std::make_shared<const PineMatrix>(value.copy());
    }
    static PineMatrix copy(const PineMatrix& value) {
        return value.is_na() ? PineMatrix{} : value.copy();
    }
    static bool is_na(const PineMatrix& value) { return value.is_na(); }
    static const char* na_message() {
        return "@NA_MATRIX_MESSAGE@";
    }
    static void na_stop() {
        _PF_COLLECTION_STOP("na_reference", "matrix", "@NA_MATRIX_MESSAGE@");
    }
    [[noreturn]] static void history_stop() {
        _PF_COLLECTION_STOP("historical_modified", "matrix", "@HISTORICAL_CHANGE_MESSAGE@");
    }
};
"""

COLLECTION_HISTORY_GENERIC_MATRIX_CPP = r"""
template <typename E>
struct _PFCollectionTraits<PineGenericMatrix<E>> {
    static std::shared_ptr<const PineGenericMatrix<E>> freeze(const PineGenericMatrix<E>& value) {
        if (value.is_na()) return nullptr;
        return std::make_shared<const PineGenericMatrix<E>>(value.copy());
    }
    static PineGenericMatrix<E> copy(const PineGenericMatrix<E>& value) {
        return value.is_na() ? PineGenericMatrix<E>{} : value.copy();
    }
    static bool is_na(const PineGenericMatrix<E>& value) { return value.is_na(); }
    static const char* na_message() {
        return "@NA_MATRIX_MESSAGE@";
    }
    static void na_stop() {
        _PF_COLLECTION_STOP("na_reference", "matrix", "@NA_MATRIX_MESSAGE@");
    }
    [[noreturn]] static void history_stop() {
        _PF_COLLECTION_STOP("historical_modified", "matrix", "@HISTORICAL_CHANGE_MESSAGE@");
    }
};
"""

# The map traits: a map can be na by itself, as a matrix can, and a method on
# one that is na stops with the words the runtime's own map has.
COLLECTION_HISTORY_MAP_CPP = r"""
template <typename K, typename V>
struct _PFCollectionTraits<PineMap<K, V>> {
    static std::shared_ptr<const PineMap<K, V>> freeze(const PineMap<K, V>& value) {
        if (value.is_na()) return nullptr;
        return std::make_shared<const PineMap<K, V>>(value.copy());
    }
    static PineMap<K, V> copy(const PineMap<K, V>& value) {
        return value.is_na() ? PineMap<K, V>{} : value.copy();
    }
    static bool is_na(const PineMap<K, V>& value) { return value.is_na(); }
    static void na_stop() {
        _PF_NA_STOP("map", "map operation on na ID");
    }
    [[noreturn]] static void history_stop() {
        _PF_ARRAY_STOP("historical_modified", nullptr, "@HISTORICAL_CHANGE_MESSAGE@");
    }
};
"""

COLLECTION_HISTORY_ARRAY_VALUE_CPP = r"""
template <typename T>
class _PFArrayHistoryValue {
public:
    _PFArrayHistoryValue() = default;
    _PFArrayHistoryValue(const T& value) : value_(std::make_shared<T>(value)) {}
    _PFArrayHistoryValue(std::shared_ptr<const T> value)
        : value_(value ? std::make_shared<T>(*value) : nullptr) {}
    bool is_na() const { return !value_; }
    T& get() const {
        if (!value_) _PF_COLLECTION_STOP("na_reference", "array", "@NA_ARRAY_MESSAGE@");
        return *value_;
    }
    operator T&() const { return get(); }
@CONCAT_MEMBERS@
private:
    std::shared_ptr<T> value_;
};

template <typename T>
bool is_na(const _PFArrayHistoryValue<T>& value) { return value.is_na(); }

template <typename T>
T& _pf_array_id(T& value) { return value; }
template <typename T>
const T& _pf_array_id(const T& value) { return value; }
template <typename T>
T _pf_array_id(T&& value) { return std::move(value); }
template <typename T>
T& _pf_array_id(const _PFArrayHistoryValue<T>& value) { return value.get(); }
template <typename T>
T& _pf_array_id(_PFArrayHistoryValue<T>& value) { return value.get(); }
template <typename T>
T _pf_array_id(_PFArrayHistoryValue<T>&& value) { return value.get(); }

template <typename T>
struct _PFCollectionTraits<_PFArrayHistoryValue<T>> {
    static std::shared_ptr<const _PFArrayHistoryValue<T>> freeze(const _PFArrayHistoryValue<T>& value) {
        if (value.is_na()) return nullptr;
        return std::make_shared<const _PFArrayHistoryValue<T>>(@FROZEN_ARRAY_CONTENTS@);
    }
    static _PFArrayHistoryValue<T> copy(const _PFArrayHistoryValue<T>& value) { return value; }
    static _PFArrayHistoryValue<T> reference(std::shared_ptr<const _PFArrayHistoryValue<T>> value) {
        return value ? *value : _PFArrayHistoryValue<T>{};
    }
    static bool is_na(const _PFArrayHistoryValue<T>& value) { return value.is_na(); }
    static const char* na_message() { return "@NA_ARRAY_MESSAGE@"; }
    static void na_stop() {
        _PF_COLLECTION_STOP("na_reference", "array", "@NA_ARRAY_MESSAGE@");
    }
    [[noreturn]] static void history_stop() {
        _PF_COLLECTION_STOP("historical_modified", "array", "@HISTORICAL_CHANGE_MESSAGE@");
    }
};
"""

COLLECTION_HISTORY_CLASS_CPP = r"""
// A change to the history of an array or a matrix stops the run, as
// TradingView's does (RE10051).
template <typename T>
[[noreturn]] inline void _pf_collection_history_changed() {
    _PFCollectionTraits<T>::history_stop();
}

template <typename T>
class _PFCollectionHistory {
public:
    explicit _PFCollectionHistory(int max_len = 500) : slots_(max_len) {}
    // An execution of the variable's declaration begins: the previous one's
    // slot keeps its copy, and this one's opens.
    void open_slot(const T& value, bool new_slot) {
        close(value);
        if (new_slot) slots_.push(nullptr);
        else slots_.update(nullptr);
        open_ = true;
    }
    // The execution ended: its slot keeps a copy of the value.
    void close(const T& value) {
        if (!open_) return;
        slots_.update(_PFCollectionTraits<T>::freeze(value));
        open_ = false;
    }
    bool is_na(int offset) const { return offset <= 0 || !slots_[offset]; }
    bool is_na(int offset, const T& current) const {
        return offset == 0 ? _PFCollectionTraits<T>::is_na(current) : is_na(offset);
    }
    // The copy k executions back; a method on a na history stops the run, as
    // TradingView's does (RE10052, RE10053).
    const T& at(int offset) const {
        std::shared_ptr<const T> slot = offset > 0 ? slots_[offset] : nullptr;
        if (!slot) {
            _PFCollectionTraits<T>::na_stop();
        }
        return *slot;
    }
    const T& at(int offset, const T& current) const {
        return offset == 0 ? current : at(offset);
    }
    // A copy of the history for a variable or a parameter: empty for an
    // array before it has one (PineForge holds no na array), na for a matrix.
    T value(int offset) const {
        std::shared_ptr<const T> slot = offset > 0 ? slots_[offset] : nullptr;
        return slot ? _PFCollectionTraits<T>::copy(*slot) : T{};
    }
    T value(int offset, const T& current) const {
        return offset == 0 ? current : value(offset);
    }
    auto reference(int offset) const {
        return _PFCollectionTraits<T>::reference(offset > 0 ? slots_[offset] : nullptr);
    }
    auto reference(int offset, const T& current) const {
        return offset == 0 ? _PFCollectionTraits<T>::reference(
            _PFCollectionTraits<T>::freeze(current)) : reference(offset);
    }
    // The receiver of a built-in that changes it: the variable itself at a
    // zero offset, else the run stops, as TradingView's does (RE10051; a na
    // history stops it with RE10052 / RE10053 first).
    T& changed(int offset, T& current) const {
        if (offset == 0) return current;
        (void)at(offset);
        _pf_collection_history_changed<T>();
    }

private:
    Series<std::shared_ptr<const T>> slots_;
    bool open_ = false;
};

"""


# The templates spell TradingView's texts from the constants above.
_MESSAGES = {
    "@NA_ARRAY_MESSAGE@": NA_ARRAY_MESSAGE,
    "@NA_MATRIX_MESSAGE@": NA_MATRIX_MESSAGE,
    "@HISTORICAL_CHANGE_MESSAGE@": HISTORICAL_CHANGE_MESSAGE,
}


def _with_messages(text: str) -> str:
    for placeholder, message in _MESSAGES.items():
        text = text.replace(placeholder, message)
    return text


COLLECTION_HISTORY_CPP = _with_messages(COLLECTION_HISTORY_CPP)
COLLECTION_HISTORY_MATRIX_CPP = _with_messages(COLLECTION_HISTORY_MATRIX_CPP)
COLLECTION_HISTORY_GENERIC_MATRIX_CPP = _with_messages(COLLECTION_HISTORY_GENERIC_MATRIX_CPP)
COLLECTION_HISTORY_MAP_CPP = _with_messages(COLLECTION_HISTORY_MAP_CPP)
COLLECTION_HISTORY_ARRAY_VALUE_CPP = _with_messages(COLLECTION_HISTORY_ARRAY_VALUE_CPP)
COLLECTION_HISTORY_CLASS_CPP = _with_messages(COLLECTION_HISTORY_CLASS_CPP)


def history_annotation(node) -> dict | None:
    """The ``COLLECTION_HISTORY_ANNOTATION`` of ``node``, else None."""
    return (getattr(node, "annotations", None) or {}).get(COLLECTION_HISTORY_ANNOTATION)


def has_history_concat(node) -> bool:
    """Whether this call, or a call in this program, checks a bound array ID."""
    return bool((getattr(node, "annotations", None) or {}).get(HISTORY_CONCAT_ANNOTATION))


def literal_offset(node: Subscript) -> int | None:
    """The offset of ``node`` when it is an integer literal, else None."""
    index = node.index
    if isinstance(index, NumberLiteral) and isinstance(index.value, int):
        return index.value
    return None


def collection_hint(hint) -> str | None:
    """``array`` / ``matrix`` / ``map`` for a collection type hint
    (``array<float>``, ``float[]``, ``matrix<int>``), else None."""
    if not isinstance(hint, str):
        return None
    if hint.endswith("[]") or hint.startswith("array<") or hint == "array":
        return "array"
    if hint.startswith("matrix<") or hint == "matrix":
        return "matrix"
    if hint.startswith("map<") or hint == "map":
        return "map"
    return None


@dataclass
class HistoryRead:
    """A history read of an array, a matrix or a map that the analyzer met."""
    node: Subscript
    name: str
    kind: str                      # "array" | "matrix" | "map"
    spec: object                   # its TypeSpec
    in_callable: bool              # read inside a function or method body
    is_parameter: bool             # the variable is a parameter
    is_global: bool                # the variable belongs to the top level
    is_var: bool
    decl_node_id: int | None       # a marked expression declares itself
    scope_name: str = "global"     # the analyzer's scope of the variable
    owner: str | None = None       # chart function with a distinct history per call


# The name of what a marked expression keeps: no Pine name is spelled so.
EXPRESSION_NAME = "(...)"


@dataclass
class HistoryVariable:
    """A declaration whose history the script reads, for the codegen."""
    name: str
    kind: str
    spec: object
    is_var: bool
    capacity: int | None           # None: the Series default (dynamic offsets)
    decl_node_id: int | None
    ordinal: int = 0               # its rank among its name's declarations
    # The other declarations writing the same class member (a sibling
    # block's ``x``): each closes this history before it writes.
    closed_by: set[int] = field(default_factory=set)
    owner: str | None = None
    # What lives in a C++ block alone, a loop's variable for one: its slot
    # closes where the block ends, not at the end of the bar.
    local: bool = False
    # The marked read whose expression has no declaration (``(c ? a : b)[1]``).
    marked: Subscript | None = None


@dataclass
class Decision:
    outcome: str                   # SUPPORTED | LEGACY | REFUSED
    use: str | None = None         # SUPPORTED: read / change / copy / reference / loop / na
    node: object = None            # REFUSED: where
    message: str | None = None
    hint: str | None = None


@dataclass
class Use:
    """How a value of an array, a matrix or a map is used.

    ``how``: ``read`` / ``change`` (a built-in reads or changes it), ``loop``
    (a for...in iterable), ``na``, ``render`` (``str.tostring``,
    ``str.format``: an element renders in the earlier lowering), ``copy``
    (bound to a name or given to a parameter, whose uses ``names`` sums up),
    ``slice`` (a slice of it, whose uses ``names`` sums up), ``flow`` (a
    selection's arm, a function's result, a tuple's place, an object's field,
    a request's payload: ``names`` sums up its consumer), ``discard`` (a value
    nothing reads), ``reject`` (TradingView refuses it) and ``other``.
    ``needs_collection`` marks an ``other``, a ``copy`` or a ``flow`` that only
    a collection fits (an array-typed parameter or field, a history of the
    history)."""
    how: str
    node: object = None
    message: str | None = None
    hint: str | None = None
    names: "NameUses | None" = None
    needs_collection: bool = False
    form: str | None = None        # history operand, parameter, render form, or
                                    # a flow's: selection, result, tuple, field
    crosses_callable: bool = False  # a copy given to a user function's or
                                    # method's parameter (a method's receiver
                                    # is its first)
    concat_call: FuncCall | None = None


@dataclass
class NameUses:
    """The uses a value reaches, summed up: the first that needs the
    collection (``collection``), that an element fits (``element``: ``na``,
    ``str.tostring``), that changes it (``change``), that TradingView
    refuses (``reject``) and any other (``other``)."""
    collection: Use | None = None
    element: Use | None = None
    change: Use | None = None
    reject: Use | None = None
    other: Use | None = None
    crosses_parameter: bool = False
    # A function's result, a tuple's place or a field holds it by value.
    crosses_value: bool = False
    nullable_array_parameters: set[tuple[str, int]] = field(default_factory=set)
    consumers: set[str] = field(default_factory=set)
    concat_calls: set[int] = field(default_factory=set)
    other_write: bool = False

    def merge(self, other: "NameUses | None") -> None:
        if other is None:
            return
        self.crosses_parameter |= other.crosses_parameter
        self.crosses_value |= other.crosses_value
        self.nullable_array_parameters.update(other.nullable_array_parameters)
        self.concat_calls.update(other.concat_calls)
        self.other_write |= other.other_write
        for key in ("collection", "element", "change", "reject", "other"):
            if getattr(self, key) is None and getattr(other, key) is not None:
                setattr(self, key, getattr(other, key))
        self.consumers.update(other.consumers)

    def add(self, use: Use) -> None:
        """Fold one use in."""
        how = use.how
        self.consumers.add(how)
        if how in ("read", "loop"):
            self.merge(NameUses(collection=use))
        elif how == "change":
            self.merge(NameUses(collection=use, change=use))
            if use.concat_call is None:
                self.other_write = True
            else:
                self.concat_calls.add(id(use.concat_call))
        elif how in ("na", "render"):
            self.merge(NameUses(element=use))
        elif how == "reject":
            self.merge(NameUses(reject=use))
        elif how == "slice":
            # The slice's own uses are an array's: only what it changes or
            # TradingView refuses reaches the history.
            self.merge(NameUses(collection=use))
            if use.names is not None:
                self.other_write |= use.names.change is not None
                self.merge(NameUses(change=use.names.change,
                                    reject=use.names.reject))
                if use.names.element is not None or use.names.other is not None:
                    self.merge(NameUses(other=use.names.element or use.names.other))
        elif how in ("copy", "flow"):
            self.crosses_parameter |= use.crosses_callable
            self.crosses_value |= use.form in ("result", "tuple", "field")
            self.merge(use.names)
            if how == "flow" and use.form != "selection" and use.names is not None:
                self.other_write |= use.names.change is not None
            if use.needs_collection:
                self.merge(NameUses(collection=use))
        elif how == "other":
            self.merge(NameUses(other=use))
            if use.needs_collection:
                self.merge(NameUses(collection=use))

    def needs_collection(self) -> bool:
        return self.collection is not None or self.change is not None


def _a(kind: str) -> str:
    """``an array`` / ``a matrix``."""
    return f"an {kind}" if kind[:1] in "aeiou" else f"a {kind}"


def _spelling(node: Subscript) -> str:
    obj = node.object
    name = obj.name if isinstance(obj, Identifier) else EXPRESSION_NAME
    offset = literal_offset(node)
    index = (str(offset) if offset is not None
             else node.index.name if isinstance(node.index, Identifier) else "k")
    return f"{name}[{index}]"


def requested_history_refusal(node: Subscript) -> str:
    """The same located diagnostic applies if replay cannot supply the array."""
    return render_diagnostic("PF-E6062", {"label": _spelling(node)})[0]


def _body_lists(node) -> list[list]:
    """The statement lists directly under ``node``."""
    if isinstance(node, (Program, FuncDef, MethodDef, ForStmt, ForInStmt, WhileStmt)):
        return [node.body]
    if isinstance(node, IfStmt):
        return [node.body, node.else_body]
    if isinstance(node, SwitchStmt):
        return [body for _cond, body in node.cases] + [node.default_body]
    return []


def history_sources(value):
    """All possible selected values, including a missing arm, never the conditions."""
    pending = [value]
    while pending:
        source = pending.pop()
        if isinstance(source, Ternary):
            pending.extend((source.true_val, source.false_val))
        elif isinstance(source, (IfStmt, SwitchStmt)):
            for body in _body_lists(source):
                last = body[-1] if body else None
                pending.append(last.expr if isinstance(last, ExprStmt) else last)
        else:
            yield source


def _declares(stmt, name: str) -> bool:
    if isinstance(stmt, VarDecl):
        return stmt.name == name
    if isinstance(stmt, TupleAssign):
        return name in stmt.names
    return False


class CollectionHistoryChecker:
    """Decides every array, matrix or map history read (see the module
    docstring): ``decide`` gives a read its outcome, memoized by node."""

    def __init__(self, program: Program, name_kind=None):
        """``name_kind(name)`` answers ``array``, ``matrix``, ``map`` or
        ``scalar`` for a script variable the analyzer typed, else None."""
        from .ast_nodes import TypeDecl
        from .codegen.tables import ARRAY_METHODS, MAP_METHODS, MATRIX_METHODS

        self._name_kind = name_kind or (lambda name: None)
        self._types = {stmt.name: stmt for stmt in program.body if isinstance(stmt, TypeDecl)}
        self._builtin_methods = {
            "array": ARRAY_METHODS, "matrix": MATRIX_METHODS, "map": MAP_METHODS}
        self._parent: dict[int, object] = {}
        self._nodes_by_id: dict[int, object] = {}
        self._program = program
        for node, _depth in iter_ast_nodes(program):
            if has_history_concat(node):
                node.annotations = dict(node.annotations)
                del node.annotations[HISTORY_CONCAT_ANNOTATION]
            self._nodes_by_id[id(node)] = node
            for child in syntax_children(node):
                self._parent[id(child)] = node
        self._functions: dict[str, list[FuncDef]] = {}
        self._methods: dict[str, list[MethodDef]] = {}
        for stmt in program.body:
            if isinstance(stmt, FuncDef):
                self._functions.setdefault(stmt.name, []).append(stmt)
            elif isinstance(stmt, MethodDef):
                self._methods.setdefault(stmt.name, []).append(stmt)
        self._top_level_ids = {id(stmt) for stmt in program.body}
        # Indexes built once, so a name's reads and a callable's calls cost
        # their own count, not a walk of the script each.
        self._position: dict[int, tuple[object, list, int]] = {}
        self._declaring: dict[tuple[int, str], list[int]] = {}
        self._reads_by_name: dict[str, list[Identifier]] = {}
        self._calls_by_name: dict[tuple[bool, str], list[FuncCall]] = {}
        self._accesses_by_member: dict[str, list[MemberAccess]] = {}
        for node in self._nodes_by_id.values():
            for body in _body_lists(node):
                for index, stmt in enumerate(body):
                    self._position[id(stmt)] = (node, body, index)
                    for name in ([stmt.name] if isinstance(stmt, VarDecl)
                                 else stmt.names if isinstance(stmt, TupleAssign) else []):
                        self._declaring.setdefault((id(body), name), []).append(index)
            if isinstance(node, Identifier):
                self._reads_by_name.setdefault(node.name, []).append(node)
            elif isinstance(node, FuncCall):
                callee = node.callee
                if isinstance(callee, Identifier):
                    self._calls_by_name.setdefault((False, callee.name), []).append(node)
                elif isinstance(callee, MemberAccess):
                    self._calls_by_name.setdefault((True, callee.member), []).append(node)
            elif isinstance(node, MemberAccess):
                self._accesses_by_member.setdefault(node.member, []).append(node)
        # Every read of a name, under each statement list holding it at any
        # depth: a region's candidates are its own list's, so sibling blocks
        # declaring one name do not scan each other's reads.
        self._reads_under: dict[tuple[int, str], list[Identifier]] = {}
        for name, reads in self._reads_by_name.items():
            for read in reads:
                current = read
                while current is not None:
                    position = self._position.get(id(current))
                    if position is not None:
                        self._reads_under.setdefault((id(position[1]), name), []).append(read)
                    current = self._parent.get(id(current))
        self._emitted = self._emitted_callables()
        self._decisions: dict[int, Decision] = {}
        self.concat_calls: set[int] = set()
        self.nullable_array_parameters: set[tuple[str, int]] = set()
        self._uses: dict[tuple, Use] = {}
        self._name_uses: dict[tuple, NameUses] = {}
        self._in_progress: set[tuple] = set()
        self._spec: TypeSpec | None = None

    # -- the program's structure ---------------------------------------------

    def _ancestors(self, node):
        current = self._parent.get(id(node))
        while current is not None:
            yield current
            current = self._parent.get(id(current))

    def _callable_of(self, node):
        """The function or method whose body holds ``node``, else None."""
        return next((a for a in self._ancestors(node)
                     if isinstance(a, (FuncDef, MethodDef))), None)

    def _emitted_callables(self) -> set[int]:
        """The functions and methods the codegen emits: every method, called
        or not, and every function a call names anywhere -- a call in a
        function nothing calls included, since the analyzer visits every
        body and registers each function it sees called. A function no call
        names is never emitted, so anything in its body compiled."""
        emitted = {id(definition) for defs in self._methods.values()
                   for definition in defs}
        for name, defs in self._functions.items():
            if self._calls_by_name.get((False, name)):
                emitted.update(id(definition) for definition in defs)
        return emitted

    def is_dead(self, node) -> bool:
        """Whether ``node`` sits in a function the codegen does not emit."""
        owner = self._callable_of(node)
        return owner is not None and id(owner) not in self._emitted

    def _in_request(self, node) -> bool:
        return any(isinstance(a, FuncCall) and isinstance(a.callee, MemberAccess)
                   and isinstance(a.callee.object, Identifier)
                   and a.callee.object.name == "request"
                   for a in self._ancestors(node))

    def declaration_scope(self, decl_node_id: int | None) -> str:
        """``top`` for a declaration statement of the script's top level,
        ``block`` for one in an if or switch block of it, ``loop`` inside a
        loop, ``callable`` inside a function or method, ``expression`` for a
        marked expression, ``unknown`` without a declaration statement (a
        loop binder's)."""
        if decl_node_id is None:
            return "unknown"
        decl = self._nodes_by_id.get(decl_node_id)
        if isinstance(decl, Subscript):
            return "expression"
        if not isinstance(decl, (VarDecl, TupleAssign)):
            return "unknown"
        if id(decl) in self._top_level_ids:
            return "top"
        for ancestor in self._ancestors(decl):
            if isinstance(ancestor, (FuncDef, MethodDef)):
                return "callable"
            if isinstance(ancestor, (ForStmt, ForInStmt, WhileStmt)):
                return "loop"
        return "block"

    def _containing_list(self, stmt) -> tuple[object, list] | None:
        position = self._position.get(id(stmt))
        return None if position is None else position[:2]

    # -- the reads of a name ---------------------------------------------------

    def _in_region(self, read, name: str, region: list, start: int,
                   top: bool) -> bool:
        """Whether ``read`` (an identifier spelled ``name``) reads the
        variable a declaration at ``region[start - 1]`` binds -- for a
        parameter, ``start`` 0 of its callable's body: it sits in
        ``region[start:]`` before a later declaration of the name there, and
        no nested statement list or loop between them declares the name
        first. A declaration of the script's top level (``top``) also
        reaches a function's or a method's reads that no parameter, and no
        declaration before them in their own or an enclosing list of that
        body, binds (one in a later or a sibling block does not)."""
        current = read
        while True:
            position = self._position.get(id(current))
            if position is not None:
                holder, body, index = position
                declared = self._declaring.get((id(body), name), [])
                if body is region:
                    later = next((i for i in declared if i >= start), None)
                    return index >= start and (later is None or index <= later)
                if isinstance(holder, (FuncDef, MethodDef)):
                    # The script variable, unless a parameter or a
                    # declaration before the read in the body binds the name
                    # (one in a later or nested block does not).
                    return (top and name not in holder.params
                            and not (declared and declared[0] < index))
                if declared and declared[0] < index:
                    return False
                if body is getattr(holder, "body", None) and (
                        (isinstance(holder, ForStmt) and holder.var == name)
                        or (isinstance(holder, ForInStmt)
                            and (holder.var == name or name in (holder.vars or [])))):
                    return False
            current = self._parent.get(id(current))
            if current is None:
                return False

    def _region_reads(self, name: str, region: list, start: int, top: bool) -> list:
        """The reads of ``name`` in a region (``_in_region``), in source order."""
        reads = [read for read in self._reads_under.get((id(region), name), ())
                 if self._in_region(read, name, region, start, top)]
        reads.sort(key=lambda r: (getattr(r.loc, "line", 0) or 0,
                                  getattr(r.loc, "column", 0) or 0))
        return reads

    def _declaration_reads(self, decl) -> list:
        """The reads a declaration's value reaches through its name: the
        rest of its statement list and, for the top level, the functions and
        methods that read the script variable."""
        position = self._position.get(id(decl))
        if position is None:
            return []
        holder, body, index = position
        return self._region_reads(decl.name, body, index + 1, isinstance(holder, Program))

    def _declaration_of(self, name: str, node):
        """The declaration (a ``VarDecl``, or ``(definition, index)`` for a
        parameter) that ``name`` read at ``node`` resolves to, else None."""
        current = node
        while current is not None:
            parent = self._parent.get(id(current))
            if parent is None:
                return None
            if isinstance(parent, (FuncDef, MethodDef)) and name in parent.params:
                return (parent, parent.params.index(name))
            position = self._position.get(id(current))
            if position is not None:
                _holder, body, index = position
                for earlier in reversed(body[:index]):
                    if isinstance(earlier, VarDecl) and earlier.name == name:
                        return earlier
                    if _declares(earlier, name):
                        return None
            current = parent
        return None

    def _names_array(self, value) -> bool:
        """Whether ``value`` is a variable that surely holds an array: its
        type is written, ``array.new`` or ``array.from`` makes it, or the
        analyzer has typed it already."""
        decl = (self._declaration_of(value.name, value)
                if isinstance(value, Identifier) else None)
        if not isinstance(decl, VarDecl):
            return False
        made = decl.value
        return (collection_hint(decl.type_hint) == "array"
                or (isinstance(made, FuncCall) and self._call_namespace(made) == "array"
                    and made.callee.member.startswith(("new", "from")))
                or (id(decl) in self._top_level_ids
                    and self._name_kind(decl.name) == "array"))

    # -- uses ----------------------------------------------------------------

    def _call_namespace(self, call: FuncCall) -> str | None:
        from .analyzer.value_bindings import ValueBindings

        callee = call.callee
        if isinstance(callee, MemberAccess):
            return ValueBindings.namespace_name(callee.object)
        return None

    def _builtin_owners(self, member: str, kind: str) -> list[str]:
        """The collections with a built-in method ``member`` that an argument
        of this kind may stand in: a map stands beside maps alone, and no
        other collection does."""
        return [owner for owner in (("map",) if kind == "map" else ("array", "matrix"))
                if member in self._builtin_methods[owner]]

    @staticmethod
    def _takes_second(owner: str, member: str, position, keyword) -> bool:
        """Whether this argument of a built-in is a second collection."""
        return (keyword in ("id2", "array_id")
                or position in _COLLECTION_SLOTS[owner].get(member, ()))

    def use(self, node, kind: str, label: str) -> Use:
        """How the value of ``node`` -- a collection: a history read, a name
        bound to one, a call or a selection holding one -- is used.
        Memoized."""
        key = (id(node), kind, self._spec)
        cached = self._uses.get(key)
        if cached is not None:
            return cached
        if key in self._in_progress:
            return Use("discard", node)
        self._in_progress.add(key)
        try:
            result = self._use(node, kind, label)
        finally:
            self._in_progress.discard(key)
        self._uses[key] = result
        return result

    def _reject(self, node, message: str, hint: str | None = None) -> Use:
        return Use("reject", node, message, hint)

    def is_assignment_target(self, node) -> bool:
        parent = self._parent.get(id(node))
        return isinstance(parent, Assignment) and parent.target is node

    def operator_use(self, node):
        """The immediate operator consuming a history value, if any."""
        parent = self._parent.get(id(node))
        if isinstance(parent, BinOp):
            return parent, parent.op, (parent.left, parent.right)
        if isinstance(parent, UnaryOp):
            return parent, parent.op, (parent.operand,)
        if isinstance(parent, Ternary) and parent.condition is node:
            return parent, "?:", (parent.condition, parent.true_val, parent.false_val)
        if (isinstance(parent, Assignment) and parent.value is node
                and parent.op != ":="):
            return parent, parent.op[:-1], (parent.target, parent.value)
        return None

    def _use(self, node, kind: str, label: str) -> Use:
        parent = self._parent.get(id(node))
        if isinstance(parent, MemberAccess) and parent.object is node:
            return self._receiver_use(parent, node, kind, label)
        if isinstance(parent, FuncCall) and parent.callee is not node:
            return self._argument_use(parent, node, kind, label)
        if isinstance(parent, ForInStmt) and parent.iterable is node:
            return Use("loop", node)
        if isinstance(parent, VarDecl) and parent.value is node:
            return self._declaration_use(parent, node, kind, label)
        if isinstance(parent, Assignment):
            if parent.target is node:
                # ``a[k] := v``: TradingView refuses it (CE10009, CE10013 for a
                # computed offset); the earlier lowering set the current
                # array's element and compiled, so it keeps it.
                return Use("other", node,
                           f"{label} := ...: an assignment to the history-referencing "
                           "operator is not supported in PineForge.")
            return self._assignment_use(parent, node, kind, label)
        if isinstance(parent, (BinOp, UnaryOp)):
            # Keep the value's collection identity; the analyzer's operator
            # relation checks its domain after visiting all operands.
            return Use("read", node, form="history")
        if isinstance(parent, Ternary):
            if parent.condition is node:
                return Use("read", node, form="history")
            return self._flow(parent, kind, label, node)
        if isinstance(parent, (IfStmt, WhileStmt)) and parent.condition is node:
            statement = "if" if isinstance(parent, IfStmt) else "while"
            return self._reject(
                node, f"{label} is {_a(kind)}, which TradingView refuses as the "
                f"condition of an {statement} statement (CE10101).")
        if isinstance(parent, Subscript) and parent.object is node:
            return self._reject(
                node, f"({label})[...]: the history of {_a(kind)}'s history "
                "is not supported in PineForge.")
        if isinstance(parent, ExprStmt):
            return self._statement_use(parent, node, kind, label)
        if isinstance(parent, TupleLiteral):
            return self._tuple_flow(parent, node, kind, label)
        return Use("other", node, f"{label} is not supported in PineForge here.")

    def _receiver_use(self, access: MemberAccess, node, kind: str, label: str) -> Use:
        call = self._parent.get(id(access))
        method = access.member
        if not (isinstance(call, FuncCall) and call.callee is access):
            return Use("other", node, f"{label}.{method}: {_a(kind)} has no fields.",
                       needs_collection=True)
        receiver = method_receiver_type_name(self._spec)
        definitions = [d for d in self._methods.get(method, ()) if d.type_name == receiver]
        if definitions:
            return Use("copy", node, names=self._parameter_uses(
                definitions, 0, None, kind), needs_collection=True,
                crosses_callable=True)
        if method in self._builtin_methods[kind]:
            return self._builtin_receiver_use(call, node, kind, label)
        return Use("other", node,
                   f"{label}.{method}(): no array or matrix method of that name.",
                   needs_collection=True)

    def _builtin_receiver_use(self, call: FuncCall, node, kind: str, label: str) -> Use:
        """Namespace slot zero and a method receiver have the same type.

        A slice shares the source's write restrictions. A new array does
        not, but still needs an array consumer, not a scalar renderer.
        """
        method = call.callee.member
        if is_collection_count(kind, method):
            return Use("read", node, form="dimension")
        if method in _CHANGING_METHODS[kind]:
            return Use("change", node, concat_call=(
                call if kind == "array" and method == "concat" else None))
        result = array_result_spec(method, self._spec)
        if result is not None and result.kind == "array":
            names = NameUses()
            source = self._spec
            self._spec = result
            try:
                names.add(self.use(call, result.kind, f"array.{method}({label})"))
            finally:
                self._spec = source
            if method == "slice":
                return Use("slice", node, names=names)
            if "render" in names.consumers:
                return self._reject(call, *render_diagnostic(
                    "PF-E6013", {"label": f"array.{method}({label})"}))
        return Use("read", node)

    def _argument_use(self, call: FuncCall, node, kind: str, label: str) -> Use:
        callee = call.callee
        positional = next((i for i, a in enumerate(call.args) if a is node), None)
        keyword = next((k for k, v in call.kwargs.items() if v is node), None)
        namespace = self._call_namespace(call)
        if isinstance(callee, Identifier):
            name = callee.name
            if name == "na":
                return Use("na", node)
            if name in self._functions:
                definitions = self._definitions_for(
                    self._functions[name], positional, keyword, kind)
                return Use("copy", node,
                           names=self._parameter_uses(definitions, positional, keyword, kind),
                           needs_collection=self._parameter_is_collection(
                               definitions, positional, keyword),
                           form="parameter", crosses_callable=True)
            if name in _SCALAR_FUNCTIONS:
                return self._reject(
                    node, f"{label} is {_a(kind)}, which TradingView refuses as an "
                    f"argument of {name} (CE10123).")
            return Use("other", node, f"{label} as an argument of {name} is not "
                       "supported in PineForge.")
        if not isinstance(callee, MemberAccess):
            return Use("other", node, f"{label} is not supported in PineForge here.")
        member = callee.member
        if namespace in ("array", "matrix") or namespace == kind:
            if member == "from" and namespace == "array":
                return self._reject(
                    node, f"{label} is {_a(kind)}, which TradingView refuses as an "
                    "element of array.from (CE10122).")
            if member in self._builtin_methods[namespace]:
                return self._builtin_slot_use(
                    namespace, member, positional, keyword, node, kind, label)
            return self._reject(
                node, f"{label} is {_a(kind)}, which TradingView refuses as an "
                f"argument of {namespace}.{member} (CE10123).")
        if namespace in self._types or namespace in ("chart",):
            if member == "new":
                target = self._field_at(namespace, positional, keyword)
                hint = collection_hint(target.type_name) if target is not None else None
                if hint == kind:
                    return self._field_use(target.name, node, kind, label)
                return Use("other", node,
                           f"{label} as a field of a new {namespace} is not supported "
                           "in PineForge: the field would hold a changeable copy, "
                           "where TradingView's holds the read-only history.",
                           needs_collection=hint is not None)
        # No text is made of a map: the last answer here is the one for it.
        if namespace == "str" and kind != "map":
            if member == "tostring" and (positional == 0 or keyword == "value"):
                return self._render_use(node, kind, label, "str.tostring")
            if member == "format" and positional not in (None, 0):
                return self._render_use(node, kind, label, "str.format")
            return self._reject(
                node, f"{label} is {_a(kind)}, which TradingView refuses as an "
                f"argument of str.{member} (CE10123).")
        if namespace == "log" and kind != "map":
            if positional not in (None, 0):
                return self._render_use(node, kind, label, f"log.{member}")
            return self._reject(
                node, f"{label} is {_a(kind)}, which TradingView refuses as the "
                f"message of log.{member} (CE10123).")
        if namespace == "request":
            return self._flow(call, kind, label, node)
        if namespace in _SCALAR_NAMESPACES:
            return self._reject(
                node, f"{label} is {_a(kind)}, which TradingView refuses as an "
                f"argument of {namespace}.{member} (CE10123).")
        if namespace not in _BUILTIN_NAMESPACES and member in self._methods:
            # A user method called on another receiver: a parameter after it.
            receiver = self._object_type(callee.object, call)
            methods = [d for d in self._methods[member]
                       if receiver in (None, d.type_name)] or self._methods[member]
            if len(methods) > 1:
                # Overloads: the earlier lowering passed the element to the
                # one taking a number, which compiled.
                return Use("other", node, f"{label} as an argument of the "
                           f"overloaded method {member} is not supported in "
                           "PineForge.")
            position = None if positional is None else positional + 1
            definitions = self._definitions_for(methods, position, keyword, kind)
            return Use("copy", node, names=self._parameter_uses(
                definitions, position, keyword, kind),
                needs_collection=self._parameter_is_collection(
                    definitions, position, keyword), crosses_callable=True)
        spaces = self._builtin_owners(member, kind)
        if spaces and namespace not in _BUILTIN_NAMESPACES and namespace not in self._types:
            # A built-in method on another collection (``c.concat(a[1])``,
            # ``m.add_row(0, a[1])``): its namespace position is one more.
            receiver_kind = (self._name_kind(callee.object.name)
                             if isinstance(callee.object, Identifier) else None)
            if receiver_kind in spaces:
                spaces = [receiver_kind]
            position = None if positional is None else positional + 1
            if any(self._takes_second(ns, member, position, keyword) for ns in spaces):
                return Use("read", node)
            return self._reject(
                node, f"{label} is {_a(kind)}, which TradingView refuses as a "
                f"value of {member}() (CE10123).")
        return Use("other", node, f"{label} as an argument of "
                   f"{namespace or 'the function'}.{member} is not supported in "
                   "PineForge.")

    def _builtin_slot_use(self, namespace: str, member: str, positional, keyword,
                          node, kind: str, label: str) -> Use:
        first = positional == 0 or keyword in ("id", "id1")
        if first:
            if namespace != kind:
                return self._reject(
                    node, f"{label} is {_a(kind)}, which TradingView refuses as an "
                    f"argument of {namespace}.{member} (CE10123).")
            return self._builtin_receiver_use(self._parent[id(node)], node, kind, label)
        if (namespace in self._builtin_owners(member, kind)
                and self._takes_second(namespace, member, positional, keyword)):
            return Use("read", node)
        return self._reject(
            node, f"{label} is {_a(kind)}, which TradingView refuses as a value "
            f"of {namespace}.{member} (CE10123).")

    def _render_use(self, node, kind: str, label: str, function: str) -> Use:
        """``str.tostring(a[k])``, ``str.format(..., a[k])``: TradingView
        renders an array of numbers, bools or strings and refuses one of
        colors or objects (CE10123, CE10122 for str.format:
        fixtures/array_history_tv README); the earlier lowering rendered an
        element."""
        element = _element_name(self._spec)
        if element in ("color", "udt"):
            # TradingView answers CE10123 for str.tostring and CE10122 (an
            # argument of int, float, bool or string expected) for
            # str.format.
            what = "colors" if element == "color" else "objects"
            code = "CE10123" if function == "str.tostring" else "CE10122"
            return self._reject(
                node, f"{label} is an array of {what}, which TradingView refuses "
                f"for {function} ({code}).")
        return Use("render", node, form="tostring" if function == "str.tostring"
                   else "format")

    def _declaration_use(self, decl: VarDecl, node, kind: str, label: str) -> Use:
        if decl.type_hint in SCALAR_TYPE_NAMES:
            return self._reject(
                node, f"{label} is {_a(kind)}, which TradingView refuses for the "
                f"{decl.type_hint} variable {decl.name} (CE10173).")
        return Use("copy", node, names=self._declaration_uses(decl, kind),
                   needs_collection=collection_hint(decl.type_hint) is not None)

    def _assignment_use(self, assignment: Assignment, node, kind: str, label: str) -> Use:
        if assignment.op != ":=":
            return Use("read", node, form="history")
        target = assignment.target
        if not isinstance(target, Identifier):
            field_type = self._field_type(target, assignment)
            if field_type in SCALAR_TYPE_NAMES:
                return self._reject(
                    node, f"{label} is {_a(kind)}, which TradingView refuses for "
                    f"the {field_type} field {target.member} (CE10173).")
            if isinstance(target, MemberAccess):
                hints = ([field_type] if field_type is not None else
                         [f.type_name for t in self._types.values() for f in t.fields
                          if f.name == target.member])
                if hints and all(collection_hint(hint) == kind for hint in hints):
                    return self._field_use(target.member, node, kind, label)
            return Use("other", node,
                       f"{label} assigned to a field is not supported in PineForge: "
                       "the field would hold a changeable copy, where TradingView's "
                       "holds the read-only history.",
                       needs_collection=collection_hint(field_type) is not None)
        decl = self._declaration_of(target.name, assignment)
        if isinstance(decl, VarDecl):
            if decl.type_hint in SCALAR_TYPE_NAMES:
                return self._reject(
                    node, f"{label} is {_a(kind)}, which TradingView refuses for "
                    f"the {decl.type_hint} variable {target.name} (CE10173).")
            from_history = (isinstance(decl.value, Subscript)
                            and isinstance(decl.value.object, Identifier))
            return Use("copy", node, names=self._declaration_uses(decl, kind),
                       needs_collection=not from_history)
        if isinstance(decl, tuple):
            definition, index = decl
            return Use("copy", node, names=self._parameter_uses(
                [definition], index, None, kind), needs_collection=True)
        target_kind = self._name_kind(target.name)
        if target_kind == "scalar" or (target_kind is not None and target_kind != kind):
            return self._reject(
                node, f"{label} is {_a(kind)}, which TradingView refuses for the "
                f"variable {target.name} of another type (CE10173).")
        return Use("other", node, f"{label} assigned to {target.name} is not "
                   "supported in PineForge here.")

    def _field_use(self, name: str, node, kind: str, label: str) -> Use:
        """An object's field takes the collection: what changes a field of
        that name, in whatever object, can change it."""
        names = NameUses()
        for access in self._accesses_by_member.get(name, ()):
            parent = self._parent.get(id(access))
            if ((isinstance(parent, Assignment) and parent.target is access)
                    or (isinstance(parent, FuncCall) and parent.callee is access)):
                continue
            uses = NameUses()
            uses.add(self.use(access, kind, label))
            names.merge(NameUses(change=uses.change))
        return Use("flow", node, names=names, needs_collection=True, form="field")

    def _field_type(self, target, at) -> str | None:
        """The declared type of ``obj.field`` when ``obj`` is a variable
        whose declaration names its user-defined type, else None."""
        if not isinstance(target, MemberAccess):
            return None
        type_decl = self._types.get(self._object_type(target.object, at))
        if type_decl is None:
            return None
        return next((f.type_name for f in type_decl.fields if f.name == target.member), None)

    def _object_type(self, obj, at) -> str | None:
        """The user-defined type that the declaration of the variable ``obj``
        names, else None."""
        if not isinstance(obj, Identifier):
            return None
        decl = self._declaration_of(obj.name, at)
        type_name = None
        if isinstance(decl, VarDecl):
            type_name = decl.type_hint
            value = decl.value
            if (type_name is None and isinstance(value, FuncCall)
                    and isinstance(value.callee, MemberAccess)
                    and isinstance(value.callee.object, Identifier)
                    and value.callee.member in ("new", "copy")):
                type_name = value.callee.object.name
        elif isinstance(decl, tuple):
            definition, index = decl
            hints = (definition.annotations or {}).get("param_type_hints") or []
            type_name = hints[index] if index < len(hints) else None
        return type_name if isinstance(type_name, str) and type_name in self._types else None

    def _statement_use(self, stmt: ExprStmt, node, kind: str, label: str) -> Use:
        located = self._containing_list(stmt)
        holder, body = located if located is not None else (None, [])
        last = bool(body) and body[-1] is stmt
        if isinstance(holder, Program):
            return self._reject(
                node, f"{label} as a statement: TradingView reads it as a "
                "declaration and refuses it (CE10009, \"Extraneous input\").")
        if not last:
            return Use("discard", node)
        if isinstance(holder, (FuncDef, MethodDef)):
            return self._result_use(holder, kind, label, node)
        if isinstance(holder, (IfStmt, SwitchStmt)):
            return self._flow(holder, kind, label, node)
        return Use("discard", node)

    def _flow(self, holder, kind: str, label: str, node) -> Use:
        """A value an expression holding ``node`` produces: a selection's
        arm (``c ? a[1] : b``, an if or switch block's value), a request's
        payload. Its consumer is the holder's."""
        if isinstance(holder, (IfStmt, SwitchStmt)):
            parent = self._parent.get(id(holder))
            located = self._containing_list(holder)
            if located is not None:
                outer, body = located
                if body[-1] is not holder:
                    return Use("discard", node)
                if isinstance(outer, (FuncDef, MethodDef)):
                    return self._result_use(outer, kind, label, node)
                if isinstance(outer, (IfStmt, SwitchStmt)):
                    return self._flow(outer, kind, label, node)
                return Use("discard", node)
            if parent is None:
                return Use("discard", node)
        names = NameUses()
        names.add(self.use(holder, kind, label))
        selection = isinstance(holder, (Ternary, IfStmt, SwitchStmt))
        if selection and kind == "array" and any(
                self._names_array(arm) for arm in history_sources(holder) if arm is not node):
            # All arms of a selection have one type.
            names.consumers.add("array arm")
        return Use("flow", node, names=names, form="selection" if selection else None)

    def _tuple_flow(self, tuple_node: TupleLiteral, node, kind: str, label: str) -> Use:
        """An element of a function's result tuple: each tuple declaration
        of a call binds it to the name at its index (``[p, q] = f()``)."""
        index = next(i for i, e in enumerate(tuple_node.elements) if e is node)
        statement = self._parent.get(id(tuple_node))
        located = (self._containing_list(statement)
                   if isinstance(statement, ExprStmt) else None)
        if located is None or not isinstance(located[0], (FuncDef, MethodDef)) \
                or located[1][-1] is not statement:
            return Use("other", node, f"{label} in a tuple is not supported in PineForge.")
        definition = located[0]
        names = NameUses()
        for call in self._calls_by_name.get(
                (isinstance(definition, MethodDef), definition.name), ()):
            decl = self._parent.get(id(call))
            position = self._position.get(id(decl))
            if (not isinstance(decl, TupleAssign) or decl.value is not call
                    or index >= len(decl.names) or position is None):
                continue
            holder, body, at = position
            name = decl.names[index]
            names.merge(self._uses_of_name(
                ("tuple", id(decl), index, kind), name,
                lambda n=name, b=body, i=at, top=isinstance(holder, Program):
                    self._region_reads(n, b, i + 1, top),
                kind))
        return Use("flow", node, names=names, form="tuple")

    def _result_use(self, definition, kind: str, label: str, node) -> Use:
        """A function's or a method's result: each call's use."""
        names = NameUses()
        method = isinstance(definition, MethodDef)
        for call in self._calls_by_name.get((method, definition.name), ()):
            names.add(self.use(call, kind, f"{definition.name}()"))
        return Use("flow", node, names=names, form="result")

    def _definitions_for(self, definitions, index, keyword, kind: str) -> list:
        """The overloads (or same-named methods of other types) whose
        parameter at ``index`` / ``keyword`` can take a collection of
        ``kind``: typed as one, or untyped. All of them when none can, so a
        refusal still names a use."""
        fitting = []
        for definition in definitions:
            params = list(definition.params)
            position = params.index(keyword) if keyword in params else index
            if position is None or position >= len(params):
                continue
            hints = (definition.annotations or {}).get("param_type_hints") or []
            hint = hints[position] if position < len(hints) else None
            if isinstance(definition, MethodDef) and position == 0:
                hint = hint or definition.type_name
            if hint is None or collection_hint(hint) == kind:
                fitting.append(definition)
        return fitting or list(definitions)

    def _parameter_is_collection(self, definitions, index, keyword) -> bool:
        for definition in definitions:
            params = list(definition.params)
            position = params.index(keyword) if keyword in params else index
            if position is None or position >= len(params):
                continue
            hints = (definition.annotations or {}).get("param_type_hints") or []
            hint = hints[position] if position < len(hints) else None
            if isinstance(definition, MethodDef) and position == 0:
                hint = hint or definition.type_name
            if collection_hint(hint) is not None:
                return True
        return False

    def _field_at(self, type_name: str, index, keyword):
        """The field that an argument of ``Type.new()`` fills, else None."""
        decl = self._types.get(type_name)
        if decl is None:
            return None
        fields_ = list(decl.fields)
        position = next((i for i, f in enumerate(fields_) if f.name == keyword),
                        index)
        if position is None or position >= len(fields_):
            return None
        return fields_[position]

    def _parameter_uses(self, definitions, index, keyword, kind: str) -> NameUses:
        names = NameUses()
        for definition in definitions:
            params = list(definition.params)
            position = params.index(keyword) if keyword in params else index
            if position is None or position >= len(params):
                continue
            key = ("param", id(definition), position, kind)
            uses = self._uses_of_name(
                key, params[position],
                lambda d=definition, p=params[position]: self._region_reads(p, d.body, 0, False),
                kind)
            names.merge(uses)
            if kind == "array" and "na" in uses.consumers:
                # Include forwarding parameters, not just the final na() operand.
                owner = (f"{definition.type_name}.{definition.name}"
                         if isinstance(definition, MethodDef) else definition.name)
                names.nullable_array_parameters.add((owner, position))
        return names

    def _declaration_uses(self, decl: VarDecl, kind: str) -> NameUses:
        return self._uses_of_name(("decl", id(decl), kind), decl.name,
                                  lambda: self._declaration_reads(decl), kind)

    def _uses_of_name(self, key: tuple, name: str, reads, kind: str) -> NameUses:
        """The uses of a name bound to the value, summed up; memoized, and
        empty for a name already being summed up (a cycle of bindings)."""
        key = key + (self._spec,)
        cached = self._name_uses.get(key)
        if cached is not None:
            return cached
        if key in self._in_progress:
            return NameUses()
        self._in_progress.add(key)
        try:
            names = NameUses()
            for read in reads():
                parent = self._parent.get(id(read))
                if isinstance(parent, Assignment) and parent.target is read:
                    continue
                if isinstance(parent, Subscript) and parent.object is read:
                    # The name's own history, a read of its own: the name
                    # must hold a collection where that read needs one.
                    own = NameUses()
                    own.add(self.use(parent, kind, f"{name}[...]"))
                    if own.needs_collection():
                        names.add(Use("read", read, form="history"))
                    continue
                names.add(self.use(read, kind, name))
        finally:
            self._in_progress.discard(key)
        self._name_uses[key] = names
        return names

    # -- decisions -------------------------------------------------------------

    def _scope_refusal(self, read: HistoryRead, use: Use) -> str | None:
        """Why PineForge keeps no history of what is read, else None."""
        label = _spelling(read.node)
        if self._in_request(read.node):
            return requested_history_refusal(read.node)
        scope = self.declaration_scope(read.decl_node_id)
        if read.in_callable:
            # A function keeps the history of what it declares, of its
            # parameters and of the script variables it reads. An operand of
            # a scalar operator is no read of a collection.
            if read.owner is not None and (
                    scope in ("callable", "loop", "expression")
                    or ((read.is_parameter or scope == "top") and use.form != "history")):
                return None
            what = ("parameter" if read.is_parameter
                    else "script variable read in a function" if read.is_global
                    else "variable declared in a function")
            return (f"{label}: history for {_a(read.kind)} {what} is not "
                    "supported in PineForge.")
        if scope in ("callable", "unknown"):
            return (f"{label}: the history of this {read.kind} is not supported "
                    "in PineForge (only a variable the script's top level or one "
                    "of its blocks declares keeps one).")
        return None

    def decide(self, read: HistoryRead) -> Decision:
        """The outcome of a history read (see the module docstring)."""
        cached = self._decisions.get(id(read.node))
        if cached is not None:
            return cached
        decision = self._decide(read)
        self._decisions[id(read.node)] = decision
        return decision

    def decision_for(self, node) -> Decision | None:
        return self._decisions.get(id(node))

    def _decide(self, read: HistoryRead) -> Decision:
        label = _spelling(read.node)
        self._spec = read.spec
        use = self.use(read.node, read.kind, label)
        uses = NameUses()
        uses.add(use)
        if self.is_dead(read.node):
            # No slot is emitted here. An argument can still supply the type
            # of a formal in another, emitted function.
            if (isinstance(read.node.object, Identifier)
                    and use.how == "copy" and use.form == "parameter"
                    and not use.needs_collection and uses.needs_collection()):
                return Decision(REFUSED, node=read.node,
                                message=f"{label} is not supported in PineForge here.")
            return Decision(LEGACY)
        if "array arm" in uses.consumers:
            # An element does not fit beside the array of another arm.
            uses.merge(NameUses(collection=use))
        if uses.reject is not None:
            return Decision(REFUSED, node=uses.reject.node or read.node,
                            message=uses.reject.message, hint=uses.reject.hint)
        if (read.kind == "array" and read.is_global and use.how == "read"
                and use.form not in ("history", "dimension")
                and isinstance(self._nodes_by_id.get(read.decl_node_id), VarDecl)
                and self.declaration_scope(read.decl_node_id) == "top"
                and self._in_request(read.node)):
            # Only the requested evaluator can establish that the entire
            # array initializer can be replayed on its clock.
            return Decision(SUPPORTED, "requested")
        why = self._scope_refusal(read, use)
        if (why and read.is_parameter and read.kind == "array"
                and use.form == "dimension" and isinstance(self._parent.get(id(read.node)), FuncCall)):
            # Kept from the earlier consumer table, which gave this use the same path.
            # A namespace argument can still use the current array parameter
            # with PF-W5010. A method needs a typed receiver at dispatch.
            return Decision(LEGACY)
        if why is None:
            decision = self._decide_supported(read, use, uses, label)
            if decision is not None:
                return decision
        return self._decide_earlier(read, uses, label, why)

    def _decide_supported(self, read: HistoryRead, use: Use, uses: NameUses,
                          label: str) -> Decision | None:
        """A read of a variable whose history the codegen keeps: SUPPORTED
        where it lowers the use, REFUSED where neither it nor the earlier
        lowering can, None for the earlier lowering's call."""
        kind = read.kind
        if use.how in ("read", "change", "loop", "na"):
            return Decision(SUPPORTED, use.how)
        if use.how == "slice":
            if uses.change is not None:
                return self._change_refusal(read, label, uses.change, "a slice of it")
            if uses.other is not None:
                return Decision(REFUSED, node=uses.other.node or read.node,
                                message=uses.other.message or
                                f"{label}.slice() is not supported in PineForge here.")
            return Decision(SUPPORTED, "read")
        if (kind == "array" and (use.how == "copy" or use.form == "selection")
                and uses.concat_calls and not uses.other_write and not uses.crosses_parameter
                and uses.other is None and "render" not in uses.consumers):
            self.concat_calls.update(uses.concat_calls)
            return Decision(SUPPORTED, "reference")
        if use.how == "copy":
            if uses.change is not None:
                return self._change_refusal(read, label, uses.change, "a name bound to it")
            nullable = "na" in uses.consumers and "render" not in uses.consumers
            # A declared array or an array operation establishes the parameter's
            # type. A purely scalar use of an untyped parameter stays scalar
            # for an array alone: a matrix and a map have no scalar reading.
            if (nullable and uses.other is None
                    and (kind != "array" or not uses.crosses_parameter or uses.needs_collection())):
                self.nullable_array_parameters.update(uses.nullable_array_parameters)
                return Decision(SUPPORTED, "reference" if kind == "array" else "copy")
            # An unused binding of a matrix, or of an array of objects or
            # drawings, has no scalar representation. An untyped alias of
            # another array without a collection consumer instead retains the
            # checked element read and its warning.
            if uses.needs_collection() or (
                    (kind != "array" or _element_name(self._spec) == "udt")
                    and uses.element is None and uses.other is None):
                if uses.element is not None:
                    return Decision(
                        REFUSED, node=read.node,
                        message=(f"{label} is bound where the script reads it both "
                                 f"as {_a(kind)} and through na() or str.tostring(): "
                                 "that is not supported in PineForge, which holds no "
                                 f"na {kind} and does not render one."))
                if uses.other is not None:
                    return Decision(REFUSED, node=uses.other.node or read.node,
                                    message=uses.other.message or
                                    f"{label} is not supported in PineForge here.")
                reference = kind == "array" and not uses.crosses_parameter
                return Decision(SUPPORTED, "reference" if reference else "copy")
            return None
        if use.how == "flow":
            if uses.change is not None:
                return self._change_refusal(read, label, uses.change, "a name bound to it")
            if uses.other is not None or "render" in uses.consumers:
                return None
            if kind != "array":
                return Decision(SUPPORTED, "copy")
            if use.form == "selection" and not uses.crosses_parameter and not uses.crosses_value:
                return Decision(SUPPORTED, "reference")
            # A result, a tuple's place and a field hold an array by value:
            # they hold no na array.
            if uses.crosses_parameter or "na" in uses.consumers or not uses.needs_collection():
                return None
            return Decision(SUPPORTED, "copy")
        if kind != "array" and use.how == "discard":
            return Decision(SUPPORTED, "copy")
        return None

    def _element_fits(self, uses: NameUses) -> bool:
        """A scalar cannot fill a collection slot, even when the operation
        returns a scalar or the result is discarded. The legacy numeric
        missing-value and rendering paths cannot consume a string."""
        if uses.needs_collection():
            return False
        return not (_element_name(self._spec) == "string" and uses.element is not None
                    and ("na" in uses.consumers or uses.element.form == "tostring"))

    def _decide_earlier(self, read: HistoryRead, uses: NameUses, label: str,
                        why: str | None) -> Decision:
        """Untracked bindings have no snapshot to supply a collection slot."""
        value = read.node.object
        if not isinstance(value, Identifier):
            if (isinstance(value, Ternary) and read.kind == "array"
                    and self._element_fits(uses)):
                return Decision(LEGACY, "element")
            kind = read.kind
            what = ("a call's" if isinstance(value, FuncCall)
                    else "a selection's" if isinstance(value, Ternary)
                    else "an expression's")
            return Decision(
                REFUSED, node=read.node,
                message=(f"The history of {what} {kind} is not supported in "
                         "PineForge here: TradingView reads the copy that expression "
                         "produced that many bars back, which PineForge does not "
                         "keep."),
                hint="Bind the expression to a variable and read the variable's history.")
        if read.is_parameter:
            return Decision(REFUSED, node=read.node, message=why or (
                f"{label}: history for {_a(read.kind)} parameter is not supported in PineForge."))
        if read.kind != "array":
            # A map comes here with a reason of its own alone.
            specific = uses.other.message if uses.other is not None else None
            return Decision(REFUSED, node=read.node, message=why or specific or (
                f"{label} is not supported in PineForge here: the history of a "
                "matrix is supported as the receiver or an argument of a matrix "
                "function, na(), and the value of a variable or a function's "
                "argument that reads it."))
        if self._element_fits(uses):
            return Decision(LEGACY)
        message = uses.other.message if uses.other is not None else None
        return Decision(REFUSED, node=read.node, message=why or message or (
            f"{label} is not supported in PineForge here: the history of an "
            "array is supported as the receiver or an argument of an array "
            "function, a for...in iterable, na(), and the value of a variable "
            "or a function's argument that reads it."))

    def _change_refusal(self, read: HistoryRead, label: str, change: Use,
                        through: str) -> Decision:
        line = getattr(getattr(change.node, "loc", None), "line", None)
        return Decision(
            REFUSED, node=read.node,
            message=(f"{label} reaches a change through {through} "
                     f"(line {line if line is not None else '?'}): TradingView "
                     "stops the run there (RE10051: \"Cannot modify the elements "
                     "of a historical array\"); PineForge, which holds a copy, "
                     "does not."),
            hint=f"Copy it first (array.copy({label}) or matrix.copy()) to change it.")

    # -- the codegen's history members -------------------------------------------

    def _source_position(self, node_id: int | None) -> tuple:
        loc = getattr(self._nodes_by_id.get(node_id), "loc", None)
        return (getattr(loc, "line", 0) or 0, getattr(loc, "column", 0) or 0)

    def history_variables(self, reads: list[HistoryRead],
                          writers: dict[str, set[int]]) -> dict[str, HistoryVariable]:
        """The declarations whose history the supported reads need, keyed
        ``name`` (``name#<ordinal>`` for a later declaration of the name);
        each read's annotation names its key (``member``)."""
        by_declaration: dict[tuple, HistoryVariable] = {}
        if self.concat_calls:
            # Keep the check on the call when an expression is copied for emission.
            for key in (*self.concat_calls, id(self._program)):
                site = self._nodes_by_id[key]
                site.annotations = {**(site.annotations or {}), HISTORY_CONCAT_ANNOTATION: True}
        keyed: list[tuple[dict, tuple]] = []
        for read in reads:
            decision = self._decisions.get(id(read.node))
            annotation = history_annotation(read.node)
            if decision is None or decision.outcome != SUPPORTED or annotation is None:
                continue
            offset = literal_offset(read.node)
            scope = self.declaration_scope(read.decl_node_id)
            # What a C++ block holds: a loop's variable, one that hides a
            # script variable, a tuple's, and what has no name.
            local = read.owner is None and (
                scope in ("loop", "expression") or read.scope_name.startswith("top_")
                or (scope == "block"
                    and isinstance(self._nodes_by_id[read.decl_node_id], TupleAssign)))
            # A local read at zero needs no previous slot, but does need its
            # declaration's nullable ID (na versus a valid empty array).
            if (decision.use in ("loop", "requested")
                    or (offset == 0 and read.owner is None and not local)):
                continue
            key = (read.name, read.decl_node_id, read.owner)
            entry = by_declaration.get(key)
            if entry is None:
                entry = by_declaration[key] = HistoryVariable(
                    name=read.name, kind=read.kind, spec=read.spec,
                    is_var=read.is_var, capacity=0, decl_node_id=read.decl_node_id,
                    owner=read.owner, local=local,
                    marked=read.node if scope == "expression" else None)
            if entry.capacity is not None:
                entry.capacity = (None if offset is None
                                  else max(entry.capacity, offset + 1))
            keyed.append((annotation, key))
        names: dict[str, list[HistoryVariable]] = {}
        for entry in by_declaration.values():
            names.setdefault(entry.name, []).append(entry)
        variables: dict[str, HistoryVariable] = {}
        keys: dict[tuple, str] = {}
        for name, entries in names.items():
            entries.sort(key=lambda e: (e.owner is not None, self._source_position(e.decl_node_id)))
            for ordinal, entry in enumerate(entries):
                entry.ordinal = ordinal
                if entry.owner is None:
                    entry.closed_by = set(writers.get(name, set())) - {entry.decl_node_id}
                member_key = name if ordinal == 0 else f"{name}#{ordinal}"
                variables[member_key] = entry
                keys[(name, entry.decl_node_id, entry.owner)] = member_key
        for annotation, key in keyed:
            annotation["member"] = keys[key]
        return variables
