"""The C++ of an array's, a matrix's or a map's history (``a[k]``, ``m[k]``).

The analyzer annotates every such read with how its value is used and lists
the variables whose history the script reads (``ctx.collection_history``;
pineforge_codegen/collection_history.py). Such a variable keeps its own
``std::vector``, matrix or map member, so every other operation on it keeps its
C++; beside it, ``_pf_collection_hist_<name>`` keeps the copies its bars left.
Each bar that runs the declaration -- each bar, for a top level ``var`` --
opens a slot (``open_slot``) and the end of the bar closes it with a copy
(``close``), so ``a[1]`` is the array as the previous bar left it,
TradingView's read-only history (fixtures/array_history_tv). A bar can skip the
declaration in a block or a function: it keeps the copy left last
(``open_slot_at``). What a function reads, and what lives in a C++ block alone
(a loop's variable, a tuple's in a block, what a marked expression gives), has a
``_PFLocalArrayHistory``, which opens one slot for each bar.

``(c ? a : b)[1]`` is written as if the script said ``tmp = c ? a : b`` right
before the statement, where ``tmp`` is the chosen array itself and no copy
(codegen/marked_calls.py): its slot takes what that array holds when the block
ends.
"""

from __future__ import annotations

from functools import cached_property

from ..analyzer.value_bindings import ValueBindings
from ..collection_history import (
    COLLECTION_HISTORY_ARRAY_VALUE_CPP,
    COLLECTION_HISTORY_CLASS_CPP,
    COLLECTION_HISTORY_CPP,
    COLLECTION_HISTORY_GENERIC_MATRIX_CPP,
    COLLECTION_HISTORY_MAP_CPP,
    COLLECTION_HISTORY_MATRIX_CPP,
    CONCAT_HISTORY_PREFIX,
    CONCAT_HISTORY_SUFFIX,
    CONCAT_NA_PREFIX,
    CONCAT_NA_SUFFIX,
    NA_MATRIX_MESSAGE,
    has_history_concat,
    history_annotation,
    history_sources,
    literal_offset,
    requested_history_refusal,
)
from ..ast_nodes import (
    Assignment, FuncCall, FuncDef, Identifier, MemberAccess, MethodDef, Subscript,
    TupleAssign, VarDecl,
)
from ..cpp_names import cpp_identifier_fragment
from ..limits import iter_ast_nodes
from ..requested_arrays import ARRAY_NOT_GIVEN_ANNOTATION
from ..symbols import TypeSpec, method_receiver_type_name
from .capacities import MAX_HISTORY_OFFSET
from .history_sharing import (
    CACHED_COLLECTION_HISTORY_CPP, HISTORY_VERSION_CLOCK_CPP, HistorySharingPlan,
)
from .memory_sites import note_list
from .object_memory import OBJECT_MEMORY_BEGIN, OBJECT_MEMORY_END
from .run_stops import history_index_literal
from .tables import ARRAY_JOURNAL_DELTA_METHODS, ARRAY_JOURNAL_FULL_METHODS


# What a variable gets at an offset of zero: a copy of the array, or one more
# name of it in a script whose arrays have names.
_COPY_OF_NOW = """_PFCollectionTraits<T>::reference(
            _PFCollectionTraits<T>::freeze(current))"""
_NAME_OF_NOW = "decltype(reference(offset))(current)"

# In a script with a type of its own the copies hold objects too.
_KEPT_COPIES_CPP = f"""
    {OBJECT_MEMORY_BEGIN}
    const Series<std::shared_ptr<const T>>& kept() const {{ return slots_; }}
    {OBJECT_MEMORY_END}
private:
"""

_CONCAT_HISTORY_MEMBERS = r"""
private:
    bool _pf_from_history = false;
public:
    template <typename E, typename A>
    _PFArrayHistoryValue(@ARRAY@<E, A>& value)
        : _PFArrayHistoryValue((value.share_identity(), std::as_const(value))) {}

    template <typename H, typename V>
    static _PFArrayHistoryValue _pf_concat_read(const H& history, int offset, V& current) {
        if (offset == 0) return current;
        auto _pf_id = history.reference(offset);
        _pf_id._pf_from_history = true;
        return _pf_id;
    }
    T& _pf_concat_target(int64_t bar) const {
        if (!value_) _PF_COLLECTION_STOP("na_reference", "array", @NA_STOP@);
        if (_pf_from_history) _PF_COLLECTION_STOP("historical_modified", "array", @HISTORY_STOP@);
        return *value_;
    }
"""

# Copy the underlying storage: a new name where a change would be missed,
# an independent vector otherwise. Sharing the outer pointer instead would
# pin both names to a single slot across bars.
_ARRAY_ID_MEMBERS = r"""
    _PFArrayHistoryValue(T&& value) : value_(std::make_shared<T>(std::move(value))) {}
    _PFArrayHistoryValue(const _PFArrayHistoryValue& other)
        : @ORIGIN@value_(other.value_ ? std::make_shared<T>(*other.value_) : nullptr) {}
    _PFArrayHistoryValue& operator=(const _PFArrayHistoryValue& other) {
        if (this != &other) *this = _PFArrayHistoryValue(other);
        return *this;
    }
    _PFArrayHistoryValue(_PFArrayHistoryValue&&) = default;
    _PFArrayHistoryValue& operator=(_PFArrayHistoryValue&&) = default;
    _PFArrayHistoryValue detached() const {
        if (!value_) return {};
        return _PFCollectionTraits<T>::copy(*value_);
    }
"""

# In a script that asks whether an array is ``na`` (requested_arrays.py). One that a request
# has not given yet is, and it reads as an empty one all the same.
_NOT_GIVEN_MEMBERS = r"""
private:
    bool not_given_ = false;
public:
    static _PFArrayHistoryValue not_given() {
        _PFArrayHistoryValue value(T{});
        value.not_given_ = true;
        return value;
    }
    bool is_not_given() const { return not_given_; }
"""


_LOCAL_ARRAY_HISTORY_CPP = r"""
// The history of an array that a block or a function declares, or that a
// function reads.
template <typename T>
class _PFLocalArrayHistory : public _PFCollectionHistory<T> {
    int last_bar_ = -1;
    PF_SAVED_INSIDE(_PFLocalArrayHistory) {
        saved_members(pineforge::save::MembersOf<_PFCollectionHistory<T>>(), self, visit);
        visit(self.last_bar_);
    }
public:
    using _PFCollectionHistory<T>::_PFCollectionHistory;
    struct Slot {
        _PFLocalArrayHistory& history;
        const T& value;
        ~Slot() noexcept(false) {
            if (std::uncaught_exceptions() == 0) history.close(value);
        }
    };
    // Each bar since the last one that ran the declaration or the call shows
    // the copy that one left.
    void open_slot_at(const T& value, int bar) {
        if (last_bar_ >= 0 && last_bar_ + 1 < bar) {
            const std::shared_ptr<const T> last = this->slots_[0];
            for (int skipped = last_bar_ + 1; skipped < bar; ++skipped) this->slots_.push(last);
        }
        // First reach on THIS bar, even if the chart already committed its close.
        this->open_slot(value, bar != last_bar_);
        last_bar_ = bar;
    }
    Slot enter(const T& value, int bar) {
        open_slot_at(value, bar);
        return {*this, value};
    }
};
"""

# The rest of that class where a function reads a script variable's history.
# The variable outlives the call, so its slot stays open to the end of the bar.
_SCRIPT_VARIABLE_HISTORY_CPP = r"""
    // The variable gets another array: the slot keeps the one the call saw.
    template <typename V>
    V&& leave(const T& value, V&& next) {
        this->close(value);
        return std::forward<V>(next);
    }
};
"""

# The rest of that class where an expression has a history mark.
_MARKED_HISTORY_CPP = r"""
    // The array a choice gave: a variable that gets another one leaves it.
    Slot choose(const T& value, int bar) {
        chosen_ = &value;
        return enter(value, bar);
    }
    template <typename V>
    V&& leave_chosen(const T& value, V&& next) {
        if (chosen_ == &value) this->close(value);
        return std::forward<V>(next);
    }
    // An array that lasts no longer than the statement which reads it.
    template <typename V>
    std::remove_reference_t<V>& hold(V&& value, int bar) {
        open_slot_at(value, bar);
        this->close(value);
        return value;
    }
private:
    // not saved: chosen_, what a choice gave on one bar; its slot is closed by now
    const T* chosen_ = nullptr;
};
"""


def _variables_given_by(value):
    """The variables whose own array ``value`` can give: ``a``, an arm of a
    choice, ``a[0]``."""
    for source in history_sources(value):
        if isinstance(source, Subscript) and literal_offset(source) == 0:
            yield from _variables_given_by(source.object)
        elif isinstance(source, Identifier):
            yield source


class CollectionHistoryEmitter:
    """CodeGen mixin: the history members of array, matrix and map variables."""

    def _prepare_history_sharing(self) -> None:
        self._history_sharing = HistorySharingPlan(self)
        if self._history_sharing.variables:
            self._plan_array_mutations(self._history_sharing)
        assert self._history_sharing.members.keys().isdisjoint(
            getattr(self, "_array_journal_members", {})
        ), "array journal and history sharing owners must be disjoint"

    def _history_sharing_plan(self):
        plan = getattr(self, "_history_sharing", None)
        return plan if plan is not None and plan.members else None

    def _history_version_clock_member(self, name: str) -> bool:
        plan = self._history_sharing_plan()
        return plan is not None and name == plan.clock_member

    def _emit_history_sharing_includes(self, lines: list[str]) -> None:
        if self._array_ids and not self._uses_array_slice_views:
            lines.append("#include <utility>")
        if self._callable_histories or self._block_histories:
            lines.append("#include <exception>")
        if self._marked_histories:
            lines.extend(("#include <type_traits>", "#include <utility>"))
        if self._history_sharing_plan() is not None:
            lines.extend(("#include <limits>", "#include <utility>"))

    def _emit_history_version_clock(self, lines: list[str]) -> None:
        plan = self._history_sharing_plan()
        if plan is not None:
            lines.append(f"    {plan.clock_type} {plan.clock_member};")

    def _collection_history_class(self, variable) -> str:
        if variable.decl_node_id in self._block_histories:
            return "_PFLocalArrayHistory"
        plan = self._history_sharing_plan()
        if plan is not None and self._safe_name(variable.name) in plan.members:
            return plan.history_type
        return "_PFCollectionHistory"

    def _history_sharing_writer(self, member: str) -> str | None:
        plan = self._history_sharing_plan()
        return plan.writer(member) if plan is not None and member in plan.members else None

    def _array_write_adapter(self, node, method: str) -> str | None:
        if method not in ARRAY_JOURNAL_DELTA_METHODS | ARRAY_JOURNAL_FULL_METHODS:
            return None
        if id(node) in getattr(self, "_array_journal_calls", {}):
            return f"this->{self._array_journal_member_name}"
        plan = self._history_sharing_plan()
        if plan is not None and id(node) in plan.calls:
            return plan.writer(plan.calls[id(node)])
        if plan is not None:
            # Recover the stable owner from an annotated history-changing
            # receiver when exact call-node admission is unavailable, so a
            # zero-offset change still advances the same content token.
            receiver = None
            callee = getattr(node, "callee", None)
            if (isinstance(callee, MemberAccess)
                    and isinstance(callee.object, Identifier)
                    and callee.object.name == "array"):
                receiver = (node.args[0] if node.args
                            else node.kwargs.get("id"))
            annotation = history_annotation(receiver)
            if (annotation is not None and annotation.get("use") == "change"
                    and isinstance(receiver.object, Identifier)):
                member = self._safe_name(receiver.object.name)
                if member in plan.members:
                    return plan.writer(member)
        return None

    def _matrix_history_value_names(self) -> set[str]:
        cached = getattr(self, "_matrix_history_value_bindings", None)
        if cached is not None:
            return cached
        names = set()
        bindings = {}
        callable_depth = None
        for node, depth in iter_ast_nodes(self.ctx.ast):
            if callable_depth is not None:
                if depth > callable_depth:
                    continue
                callable_depth = None
            if isinstance(node, (FuncDef, MethodDef)):
                callable_depth = depth
                continue
            if isinstance(node, VarDecl):
                name, value = node.name, node.value
            elif isinstance(node, Assignment) and isinstance(node.target, Identifier):
                name, value = node.target.name, node.value
            else:
                continue
            for source in history_sources(value):
                annotation = history_annotation(source)
                if annotation is not None and annotation["kind"] == "matrix":
                    names.add(name)
                elif isinstance(source, Identifier):
                    bindings.setdefault(source.name, []).append(name)
        pending = list(names)
        while pending:
            source = pending.pop()
            for name in bindings.get(source, ()):
                if name not in names:
                    names.add(name)
                    pending.append(name)
        self._matrix_history_value_bindings = names
        return names

    def _checked_matrix_history_receiver(self, receiver, receiver_node):
        if (isinstance(receiver_node, Identifier)
                and receiver_node.name in self._matrix_history_value_names()
                and not self._collection_name_is_lexically_shadowed(receiver_node.name)
                and receiver_node.name not in self._current_func_param_types):
            return (f'([&]() -> auto& {{ if (is_na({receiver})) '
                    f'_PF_COLLECTION_STOP("na_reference", "matrix", "{NA_MATRIX_MESSAGE}"); '
                    f'return {receiver}; }}())')
        return receiver

    def _uses_nullable_array_ids(self) -> bool:
        return bool(self._array_ids or self._array_ids.references)

    @cached_property
    def _requests_wait(self) -> bool:
        """Whether the script has an array that a request has not given yet
        (``requested_arrays``)."""
        return any(ARRAY_NOT_GIVEN_ANNOTATION in (node.annotations or {})
                   for node, _depth in iter_ast_nodes(self.ctx.ast))

    @staticmethod
    def _missing_array(cpp_type: str, node) -> str:
        """``na``, the expression ``node``, as a value of the collection type ``cpp_type``."""
        waits = ARRAY_NOT_GIVEN_ANNOTATION in (getattr(node, "annotations", None) or {})
        return f"{cpp_type}::not_given()" if waits else f"{cpp_type}{{}}"

    def _array_history_value_cpp_type(self, name: str, own: TypeSpec | None = None) -> str | None:
        """The type of the member ``name``, an array that can be na; None for any
        other one. ``own``: what a copy of its function makes it."""
        spec = self._array_ids.members.get(name)
        if spec is None:
            return None
        spec = own or self._widen_array_spec_for_name(name, spec)
        return f"_PFArrayHistoryValue<{self._type_spec_to_cpp(spec)}>"

    def _array_history_value_expr_cpp_type(self, value) -> str | None:
        spec = self._array_ids.expressions.get(id(value))
        if spec is None:
            return None
        spec = self._array_widths.widen(spec, self._array_widths.nodes.get(id(value), ()))
        return f"_PFArrayHistoryValue<{self._type_spec_to_cpp(spec)}>"

    def _legacy_array_history_element(self, receiver: str, spec: TypeSpec,
                                      offset: str, mutable: bool = False,
                                      offset_check: str = "") -> str:
        element_cpp = self._element_cpp_type(spec.element)
        capture = ""
        if mutable and receiver in getattr(self, "_array_journal_members", {}):
            capture = (f"this->{self._array_journal_member_name}.save_set("
                       "_pf_history_array, (size_t)_pf_history_offset); ")
        elif mutable and (writer := self._history_sharing_writer(receiver)) is not None:
            capture = f"{writer}.save_set(_pf_history_array, (size_t)_pf_history_offset); "
        if self._uses_nullable_array_ids():
            receiver = f"_pf_array_id({receiver})"
        if mutable:
            return (
                f"([&]() -> decltype(auto) {{ "
                f"auto& _pf_history_array = {receiver}; "
                f"const int _pf_history_offset = {offset}; "
                f"{offset_check}"
                f"if (_pf_history_offset < 0 || "
                f"static_cast<size_t>(_pf_history_offset) >= _pf_history_array.size()) "
                f'_PF_ARRAY_STOP("index_out_of_bounds", nullptr, '
                f'"Array history element index is out of bounds."); '
                f"{capture}"
                f"return _pf_history_array.at(_pf_history_offset); }}())"
            )
        return (
            f"([&]() -> {element_cpp} {{ "
            f"const auto& _pf_history_array = {receiver}; "
            f"const int _pf_history_offset = {offset}; "
            f"{offset_check}"
            f"if (_pf_history_offset < 0 || "
            f"static_cast<size_t>(_pf_history_offset) >= _pf_history_array.size()) "
            f"return na<{element_cpp}>(); "
            f"return _pf_history_array[_pf_history_offset]; }}())"
        )

    def _collection_history_variables(self) -> list:
        """Chart declarations; the caller owns a function local's history."""
        history = getattr(self.ctx, "collection_history", None) or {}
        return [history[key] for key in sorted(history)
                if history[key].owner is None and not history[key].local]

    @cached_property
    def _block_histories(self) -> set[int]:
        """The declarations in the blocks of the script's top level."""
        return {v.decl_node_id for v in self._collection_history_variables()
                if not self._is_script_declaration(v.decl_node_id)}

    @cached_property
    def _callable_histories(self):
        """What functions read, and the chart's variables that are C++ locals."""
        history = getattr(self.ctx, "collection_history", None) or {}
        return [v for v in history.values() if v.owner is not None or v.local]

    @cached_property
    def _marked_histories(self):
        """The collections that an expression with a history mark gives."""
        return [v for v in self._callable_histories
                if v.marked is not None and v.capacity != 1]

    def _is_script_declaration(self, key) -> bool:
        return (key in self._direct_program_var_decl_nodes
                or key in self._direct_program_tuple_decl_nodes)

    @cached_property
    def _call_entry_histories(self):
        """Parameters and globals are live at entry, before a lazy body read."""
        entries = {}
        for variable in self._callable_histories:
            key = variable.decl_node_id
            if key is None or self._is_script_declaration(key):
                entries.setdefault(variable.owner, []).append(variable)
        return entries

    @cached_property
    def _script_variable_histories(self):
        """Each script variable's declaration, with its storage and the slots
        of every written call that reads its history."""
        slots = {}
        for owner, variables in self._call_entry_histories.items():
            for variable in variables:
                if variable.decl_node_id is None or variable.capacity == 1:
                    continue
                storage = f"this->{self._collection_history_storage(variable)}"
                for context in self._inline_history_contexts_for_owner(owner):
                    slots.setdefault((variable.decl_node_id, variable.name), []).append(
                        (f"this->{self._local_array_member(variable, context)}", storage))
        return slots

    @cached_property
    def _local_array_histories(self):
        return {(v.decl_node_id, v.name): v for v in self._callable_histories
                if v.decl_node_id is not None
                and not self._is_script_declaration(v.decl_node_id)}

    def _register_chart_local_histories(self) -> None:
        """A loop's variable gets its C++ type as a function's local does, and
        so does what a marked expression gives."""
        for variable in self._callable_histories:
            key = variable.decl_node_id
            if variable.marked is not None or (
                    variable.local and key not in self._tuple_decl_nodes
                    and key not in self.ctx.var_member_metadata_by_node
                    and not self._writes_plain_member(key, variable.name)):
                self._callable_collection_bindings[key] = variable.spec

    def _history_declaration(self, node):
        if isinstance(node, VarDecl):
            return id(node), node.name
        if isinstance(node, Identifier):
            return (self.ctx.identifier_decl_bindings.get(id(node))
                    or ValueBindings.declaration_of(node)
                    or ValueBindings.write_declaration(node))
        return None

    def _is_class_member(self, variable) -> bool:
        """Whether a declared variable is a member of the class, not a C++ local."""
        key = variable.decl_node_id
        return (self._is_script_declaration(key)
                or key in self.ctx.var_member_metadata_by_node
                or self._plain_member_types.get((key, variable.name)) is not None)

    def _marked_parameter(self, variable) -> str | None:
        """The parameter whose array, or whose past, a marked expression gives."""
        info = self._func_info_map.get(variable.owner)
        if variable.marked is None or info is None or info.node is None:
            return None
        pending = [variable.marked.object]
        while pending:
            for source in history_sources(pending.pop()):
                if isinstance(source, Subscript):
                    pending.append(source.object)
                elif (isinstance(source, Identifier) and source.name in info.node.params
                        and not self._history_declaration(source)):
                    return source.name
        return None

    def _local_array_history_type(self, variable, context):
        key = variable.decl_node_id
        parameter = variable.name if key is None else self._marked_parameter(variable)
        if parameter is not None:
            # One without a written type has the type which this call hands over.
            info = self._func_info_map[variable.owner]
            index = info.node.params.index(parameter)
            own = self._call_param_spec(
                info, index, self._func_variant_callsite.get((variable.owner, context)),
                self._copy_param_specs(context))
            spec = self._array_param_spec(info, index, own or variable.spec)
            cpp = self._type_spec_to_cpp(spec)
        elif self._is_class_member(variable):
            return self._collection_history_cpp_type(variable)
        elif key in self._tuple_decl_nodes:
            cpp = self._tuple_history_cpp_type(variable, context)
            if cpp.startswith("_PFArrayHistoryValue<"):
                return cpp
        else:
            own = self.ctx.func_callsite_array_specs.get((
                variable.owner, self._func_variant_callsite.get((variable.owner, context)))) or {}
            # The array width pass already specializes the declaration binding.
            spec = (own.get(key) or self._callable_collection_bindings.get(key)
                    or variable.spec)
            cpp = self._type_spec_to_cpp(spec)
        return f"_PFArrayHistoryValue<{cpp}>" if self._nullable_history_binding(variable) else cpp

    def _tuple_history_cpp_type(self, variable, context) -> str:
        """The type a tuple's name has in the body written for one call."""
        node = self._tuple_decl_nodes[variable.decl_node_id]
        saved = self._current_instance_name, self._active_call_site_idx
        self._current_instance_name = context
        self._active_call_site_idx = self._func_variant_callsite.get((variable.owner, context))
        try:
            cpp = self._tuple_binding_cpp_types(node)[node.names.index(variable.name)]
        finally:
            self._current_instance_name, self._active_call_site_idx = saved
        # A number stands here for a part whose type is not known.
        return (self._type_spec_to_cpp(variable.spec)
                if cpp in ("double", "int64_t") else cpp)

    def _nullable_history_binding(self, variable):
        if variable.decl_node_id is None:
            info = self._func_info_map[variable.owner]
            index = info.node.params.index(variable.name)
            return (variable.owner, index) in self._array_ids.parameters
        return (variable.decl_node_id, variable.name) in self._array_ids.bindings

    def _copy_array_spec(self, node, spec):
        """A function's copy holds in a local what its own call gives there:
        ``spec`` can be that of the first call."""
        if getattr(self, "_active_func_name", None) is None:
            return spec
        if isinstance(node, Identifier):
            own = self._current_func_collection_specs.get(node.name)
        else:
            own = self._type_spec_from_expr(node.value) if node.value is not None else None
        if (own is not None and own.kind == "array"
                and method_receiver_type_name(own) != method_receiver_type_name(spec)):
            return own
        return spec

    def _local_collection_spec(self, node):
        """The type of the array, map or matrix that a function keeps in the
        local ``node`` declares, None for any other variable."""
        spec = self._callable_collection_bindings.get(id(node))
        if not node.type_hint and spec == TypeSpec.array(TypeSpec.primitive("float")):
            # The list of decimals of a definition whose parameters had no
            # type yet; this body knows what it holds.
            return self._copy_array_spec(node, spec)
        if node.type_hint and spec is not None:
            own = self._declared_collection(node)
            if own is not None and own.kind != spec.kind:
                # A matrix in the place of an array is read as a matrix.
                return own
        return spec

    def _nullable_local_array_type(self, node):
        key = self._history_declaration(node)
        spec = self._array_ids.bindings.get(key)
        if spec is not None:
            spec = self._copy_array_spec(node, spec)
            return f"_PFArrayHistoryValue<{self._type_spec_to_cpp(spec)}>"
        if key is None and isinstance(node, Identifier):
            param = self._current_func_param_types.get(node.name, "")
            if param.startswith("_PFArrayHistoryValue<"):
                return param
        return None

    def _local_array_member(self, variable, context):
        owner = context or cpp_identifier_fragment(variable.owner or "chart")
        name = "marked" if variable.marked is not None else self._safe_name(variable.name)
        return self._generated_helper_name(
            ("local-array-history", variable.owner, variable.name, variable.decl_node_id, context),
            f"_pf_local_hist_{owner}_{variable.ordinal}_{name}",
        )

    def _emit_local_array_history_members(self, lines):
        for variable in self._callable_histories:
            if variable.capacity == 1:  # only [0]: the live binding suffices
                continue
            capacity = self._collection_history_capacity(variable)
            for context in self._inline_history_contexts_for_owner(variable.owner):
                cpp = self._local_array_history_type(variable, context)
                member = self._local_array_member(variable, context)
                lines.append(f"    _PFLocalArrayHistory<{cpp}> {member}{capacity};")

    def _local_array_slot(self, declaration):
        variable = self._local_array_histories.get(declaration)
        if variable is None or variable.capacity == 1:
            return None
        name = self._collection_history_storage(variable)
        value = self._active_var_remap.get(name, name)
        if (variable.decl_node_id in self.ctx.var_member_metadata_by_node
                and not value.startswith("this->")):
            value = f"this->{value}"
        return self._collection_history_member(variable), value

    def _enter_local_array_history(self, node, lines, pad):
        for name in node.names if isinstance(node, TupleAssign) else (node.name,):
            slot = self._local_array_slot((id(node), name))
            if slot:
                member, value = slot
                guard = self._generated_helper_name(("array-slot", member), f"{member}_slot")
                lines.append(f"{pad}auto {guard} = this->{member}.enter({value}, this->bar_index_);")

    def _give_marked_history(self, statement, variable, member, value, use) -> str:
        """Write what the marked expression of ``variable`` gives into its slot,
        in lines before the statement, and answer how the statement names it."""
        name = self._generated_helper_name(("array-value", member), f"{member}_value")
        if member not in statement.writes:
            cpp_type = self._local_array_history_type(variable, self._current_instance_name)
            # The chosen array itself, or a new one that lasts as long as the slot.
            holder = "auto&&" if use == "change" else f"const {cpp_type}&"
            guard = self._generated_helper_name(("array-slot", member), f"{member}_slot")
            statement.writes[member] = [
                f"{statement.pad}{holder} {name} = {value};",
                f"{statement.pad}auto {guard} = this->{member}.choose({name}, this->bar_index_);",
            ]
            self._chosen_arrays.append((statement.pad, variable, member, name))
        return name

    def _enter_call_collection_history(self, owner, lines):
        self._chosen_arrays = []
        for variable in self._call_entry_histories.get(owner, ()):
            if variable.capacity == 1:
                continue
            member = self._collection_history_member(variable)
            if variable.decl_node_id is not None:
                storage = self._collection_history_storage(variable)
                lines.append(
                    f"        this->{member}.open_slot_at(this->{storage}, this->bar_index_);")
                continue
            value = self._safe_name(variable.name)
            guard = self._generated_helper_name(("array-slot", member), f"{member}_slot")
            lines.append(f"        auto {guard} = this->{member}.enter({value}, this->bar_index_);")

    def _close_returned_local_array(self, node, lines, pad):
        # A named return may move the vector before its Slot destructor.
        # All other return expressions finish before scope exit freezes it.
        slot = self._local_array_slot(self._history_declaration(node))
        if slot:
            member, value = slot
            lines.append(f"{pad}this->{member}.close({value});")
        if isinstance(node, (Identifier, VarDecl)):
            for chosen_pad, variable, member, value in self._chosen_arrays:
                if chosen_pad == pad and any(
                        source.name == node.name
                        for source in _variables_given_by(variable.marked.object)):
                    lines.append(f"{pad}this->{member}.close({value});")

    def _emit_script_variable_history_closes(self, lines, pad):
        """The bar's end for the script variables that functions read."""
        for slots in self._script_variable_histories.values():
            for member, storage in slots:
                lines.append(f"{pad}{member}.close({storage});")

    def _histories_left_by(self, node, binding):
        """The slots that keep the array a script variable now gives up
        (``xs := ys``); none where an arm may leave the variable as it is."""
        slots = self._script_variable_histories.get(binding, ())
        if slots and any(isinstance(source, Identifier)
                         and self._assignment_binding(source) == binding
                         for source in history_sources(node.value)):
            return ()
        return slots

    def _choices_left_by(self, node, binding):
        """The slots of the marked choices of this body that may hold the array
        which ``node`` takes from its variable."""
        if binding is None or not self._marked_histories:
            return []
        name = self._safe_name(node.target.name)
        storage = self._active_var_remap.get(name, name)
        return [
            (f"this->{self._collection_history_member(variable)}", storage)
            for variable in self._marked_histories
            if variable.owner == getattr(self, "_active_func_name", None) and any(
                self._assignment_binding(source) == binding
                for source in _variables_given_by(variable.marked.object))]

    def _leave_histories(self, node, binding, value):
        for member, storage in self._histories_left_by(node, binding):
            value = f"{member}.leave({storage}, {value})"
        for member, storage in self._choices_left_by(node, binding):
            value = f"{member}.leave_chosen({storage}, {value})"
        return value

    def _collection_history_member(self, variable) -> str:
        """``_pf_collection_hist_<name>``; a later declaration of the same
        name (a sibling block's) gets ``_pf_collection_hist_<ordinal>_<name>``,
        which no Pine name (none starts with a digit) can spell: ``x``'s
        second declaration beside a variable ``x_1``."""
        if variable.owner is not None or variable.local:
            return self._local_array_member(variable, self._current_instance_name)
        prefix = f"{variable.ordinal}_" if variable.ordinal else ""
        return f"_pf_collection_hist_{prefix}{self._safe_name(variable.name)}"

    def _collection_history_of(self, annotation):
        history = getattr(self.ctx, "collection_history", None) or {}
        return history.get(annotation.get("member"))

    def _collection_history_storage(self, variable):
        """Sibling persistent declarations can have distinct physical members."""
        metadata = self.ctx.var_member_metadata_by_node.get(variable.decl_node_id)
        return self._safe_name(metadata[1] if metadata is not None else variable.name)

    def _collection_history_cpp_type(self, variable) -> str:
        """The history's element type: the variable member's own C++ type,
        whatever its declaration spells (a wide int array included)."""
        return f"decltype({self._collection_history_storage(variable)})"

    def _collection_history_capacity(self, variable) -> str:
        """The ring's size: the largest literal offset read plus one, or what
        the script asks for with an offset that is not a literal, as for any
        other series."""
        if self._history_capacity is not None:
            capacity = max(self._resolved_history_capacity(), variable.capacity or 0)
            return f"{{{capacity}}}"
        capacity = variable.capacity
        if capacity is None:
            capacity = max(self._bars_kept(id(variable)), self._max_bars_back_cap or 0)
        else:
            # The snapshot ring is constructed before prepare_script_run can
            # report an oversized offset. Only legal offsets need storage.
            capacity = min(capacity, MAX_HISTORY_OFFSET + 1)
        return f"{{{max(2, capacity)}}}"

    def _emit_collection_history_helper(self, lines: list[str]) -> None:
        variables = self._collection_history_variables()
        concat_history = has_history_concat(self.ctx.ast)
        if not (variables or self._callable_histories or concat_history
                or self._uses_nullable_array_ids()):
            return
        kept = (*variables, *self._callable_histories)
        matrices = {self._type_spec_to_cpp(v.spec) for v in kept if v.kind == "matrix"}
        array_traits = COLLECTION_HISTORY_CPP
        array_value = COLLECTION_HISTORY_ARRAY_VALUE_CPP
        frozen_contents = "T(value.get())"
        if self._arrays_have_names:
            # The array of a variable that is given the past is no name of it.
            array_value = array_value.replace(
                "std::make_shared<T>(*value)",
                "std::make_shared<T>(_PFCollectionTraits<T>::copy(*value))")
        if getattr(self, "_uses_array_slice_views", False):
            # History freezes contents, not live slice bindings.
            array_traits = array_traits.replace(
                "std::make_shared<const std::vector<E, A>>(value)",
                "std::make_shared<const std::vector<E, A>>(value.detached_copy())",
            ).replace(
                "copy(const std::vector<E, A>& value) { return value; }",
                "copy(const std::vector<E, A>& value) { return value.detached_copy(); }",
            )
            # A nullable ID can also hold a window. Use the same detached
            # copy as a bare array when freezing the contents of that ID.
            frozen_contents = "_PFCollectionTraits<T>::copy(value.get())"
        lines.append(array_traits.strip("\n"))
        concat_members = ""
        if concat_history:
            def message(prefix, suffix):
                return (f'("{self._cpp_string_escape(prefix)}" + std::to_string(bar) + '
                        f'"{self._cpp_string_escape(suffix)}").c_str()')

            concat_members = (_CONCAT_HISTORY_MEMBERS.replace("@ARRAY@", self._slice_array_cpp)
                              .replace("@NA_STOP@", message(CONCAT_NA_PREFIX, CONCAT_NA_SUFFIX))
                              .replace("@HISTORY_STOP@", message(CONCAT_HISTORY_PREFIX, CONCAT_HISTORY_SUFFIX)))
        if self._array_ids:
            origin = "_pf_from_history(other._pf_from_history), " if concat_history else ""
            members = _ARRAY_ID_MEMBERS
            if self._requests_wait:
                origin += "not_given_(other.not_given_), "
                members = members.replace(
                    "if (!value_) return {};",
                    "if (!value_) return {};\n        if (not_given_) return not_given();")
                concat_members += _NOT_GIVEN_MEMBERS
                array_value = array_value.replace(
                    "bool is_na() const { return !value_; }",
                    "bool is_na() const { return !value_ || not_given_; }").replace(
                    "        if (value.is_na()) return nullptr;",
                    "        if (value.is_not_given())\n"
                    "            return std::make_shared<const _PFArrayHistoryValue<T>>(value);\n"
                    "        if (value.is_na()) return nullptr;")
            concat_members += members.replace("@ORIGIN@", origin)
        concat_saved = "        visit(self._pf_from_history);\n" if concat_history else ""
        if self._requests_wait:
            concat_saved += "        visit(self.not_given_);\n"
        lines.append(array_value.replace("@CONCAT_MEMBERS@", concat_members)
                     .replace("@CONCAT_SAVED@", concat_saved)
                     .replace("@FROZEN_ARRAY_CONTENTS@", frozen_contents).strip("\n"))
        if "PineMatrix" in matrices:
            lines.append(COLLECTION_HISTORY_MATRIX_CPP.strip("\n"))
        if matrices - {"PineMatrix"}:
            lines.append(COLLECTION_HISTORY_GENERIC_MATRIX_CPP.strip("\n"))
        if any(v.kind == "map" for v in kept):
            lines.append(COLLECTION_HISTORY_MAP_CPP.strip("\n"))
        history_class = COLLECTION_HISTORY_CLASS_CPP.strip("\n")
        if self._arrays_have_names:
            history_class = history_class.replace(_COPY_OF_NOW, _NAME_OF_NOW)
        if self._requests_wait:
            # The past of an array that was not given yet is na, too, and can be read.
            history_class = history_class.replace(
                "return offset <= 0 || !slots_[offset]; }",
                "return offset <= 0 || !slots_[offset]\n"
                "            || _PFCollectionTraits<T>::is_na(*slots_[offset]); }")
        if self._udt_defs:
            history_class = history_class.replace("\nprivate:\n", _KEPT_COPIES_CPP)
        local_class = _LOCAL_ARRAY_HISTORY_CPP.strip("\n")
        if self._script_variable_histories:
            local_class = (local_class.removesuffix("\n};")
                           + _SCRIPT_VARIABLE_HISTORY_CPP.rstrip("\n"))
        if self._marked_histories:
            local_class = local_class.removesuffix("\n};") + _MARKED_HISTORY_CPP.rstrip("\n")
        if self._callable_histories or self._block_histories:
            # The class for these fills the slots of skipped bars itself.
            lines.append(history_class.replace("private:", "protected:"))
            lines.append(local_class)
        else:
            lines.append(history_class)
        plan = self._history_sharing_plan()
        if plan is not None:
            lines.append(HISTORY_VERSION_CLOCK_CPP.replace("@CLOCK@", plan.clock_type).strip("\n"))
            lines.append(CACHED_COLLECTION_HISTORY_CPP.replace(
                "@HISTORY@", plan.history_type).replace("@CLOCK@", plan.clock_type).strip("\n"))
        lines.append("")

    def _collection_history_open(self, variable) -> str:
        """The statement opening a declaration's slot."""
        plan = self._history_sharing_plan()
        storage = self._collection_history_storage(variable)
        if variable.decl_node_id in self._block_histories:
            return f"{self._collection_history_member(variable)}.open_slot_at({storage}, bar_index_);"
        version = (f", this->{plan.clock_member}" if plan is not None
                   and storage in plan.members else "")
        return (f"{self._collection_history_member(variable)}.open_slot("
                f"{storage}, history_advances_new_bar(){version});")

    def _collection_history_close(self, variable) -> str:
        plan = self._history_sharing_plan()
        storage = self._collection_history_storage(variable)
        version = (f", this->{plan.clock_member}" if plan is not None
                   and storage in plan.members else "")
        return (f"{self._collection_history_member(variable)}.close("
                f"{storage}{version});")

    def _collection_history_decl_statements(self, node) -> list[str]:
        """What an execution of a declaration does first: close the history
        of every other declaration writing the same member (a sibling
        block's ``x``, which keeps the array its block left), then open its
        own slot when it is not a ``var`` (a block's on the bars it runs)."""
        statements = []
        own = []  # a tuple declares several
        for variable in self._collection_history_variables():
            if id(node) in variable.closed_by:
                statements.append(self._collection_history_close(variable))
            elif variable.decl_node_id == id(node):
                own.append(variable)
        for variable in own:
            if not (variable.is_var and id(node) in self._direct_program_var_decl_nodes):
                statements.append(self._collection_history_open(variable))
        return statements

    def _emit_collection_history_var_opens(self, lines: list[str], pad: str) -> None:
        """A top-level ``var``'s slot opens on every bar, after its first
        bar's initialization."""
        for variable in self._collection_history_variables():
            if variable.is_var and variable.decl_node_id in self._direct_program_var_decl_nodes:
                lines.append(f"{pad}{self._collection_history_open(variable)}")

    def _emit_collection_history_closes(self, lines: list[str], pad: str) -> None:
        """The bar's end: every open slot keeps a copy of its variable."""
        for variable in self._collection_history_variables():
            lines.append(f"{pad}{self._collection_history_close(variable)}")

    @staticmethod
    def _roots_at_collection_history(value) -> bool:
        """Whether ``value`` is a collection's history or a
        built-in's call on one (``m[1]``, ``(m[1]).copy()``,
        ``matrix.transpose(m[1])``)."""
        if history_annotation(value) is not None:
            return True
        if not isinstance(value, FuncCall):
            return False
        callee = value.callee
        if isinstance(callee, MemberAccess) and history_annotation(callee.object) is not None:
            return True
        first = value.args[0] if value.args else None
        return (isinstance(callee, MemberAccess)
                and isinstance(callee.object, Identifier)
                and callee.object.name in ("array", "matrix", "map")
                and first is not None and history_annotation(first) is not None)

    def _collection_history_offset_cpp(self, node) -> str:
        offset = literal_offset(node)
        if offset is not None:
            self._check_history_capacity_offset(offset, node.index)
            return str(history_index_literal(offset))
        return self._history_offset_cpp(self._visit_expr(node.index), node.index)

    def _history_reference_cpp_type(self, node, annotation) -> str:
        spec = self._type_spec_from_expr(node) or annotation["spec"]
        return f"_PFArrayHistoryValue<{self._type_spec_to_cpp(spec)}>"

    def _collection_now(self, node, annotation) -> str:
        """The array or the matrix that the variable or the expression under
        the history mark holds now."""
        variable = self._collection_history_of(annotation)
        if variable is None or variable.marked is None:
            return self._visit_expr(node.object)
        return self._visit_rhs_value(node.object, target_cpp_type=(
            self._local_array_history_type(variable, self._current_instance_name)))

    def _history_read_operands(self, node, annotation, current) -> tuple[str, str, str, bool]:
        """The store a read asks, its offset, what the collection holds now, and
        whether the read has to be given that."""
        variable = self._collection_history_of(annotation)
        member = self._collection_history_member(variable)
        with_current = literal_offset(node) is None
        if variable.marked is not None:
            statement = self._marked_call_statements.get(id(node))
            if statement is None:
                # Worked out right here: it can end with the statement.
                current = f"this->{member}.hold({current}, this->bar_index_)"
                with_current = True
            else:
                current = self._give_marked_history(
                    statement, variable, member, current, annotation["use"])
        return member, self._collection_history_offset_cpp(node), current, with_current

    def _lower_collection_history(self, node) -> str | None:
        """The C++ of an annotated collection history read, by its use:
        a ``const`` copy a built-in reads (``at``), a value copy (``value``)
        or nullable ID (``reference``), the receiver of a built-in that changes it
        (``changed``: the run stops past a zero offset), the variable itself
        for a for...in loop (TradingView iterates the current array) and at a
        zero offset. None for any other read."""
        annotation = history_annotation(node)
        if annotation is None:
            return None
        if annotation["use"] == "requested":
            frame = self._security_fallback_frame
            if frame is None:
                self._codegen_error(node, requested_history_refusal(node))
            return self._security_array_snapshot(node, frame["args"])
        current = self._collection_now(node, annotation)
        use = annotation["use"]
        offset = literal_offset(node)
        if use == "reference" or (use == "copy" and offset != 0):
            note_list(self, node, self._history_reference_cpp_type(node, annotation), 0)
        if use == "reference" and offset == 0:
            return f"{self._history_reference_cpp_type(node, annotation)}({current})"
        if use == "loop" or offset == 0:
            return current
        member, index, current, with_current = self._history_read_operands(
            node, annotation, current)
        if use == "change":
            return f"{member}.changed({index}, {current})"
        if use == "reference":
            if has_history_concat(self.ctx.ast):
                cpp_type = self._history_reference_cpp_type(node, annotation)
                return f"{cpp_type}::_pf_concat_read({member}, {index}, {current})"
            return (f"{member}.reference({index}, {current})" if with_current
                    else f"{member}.reference({index})")
        if use == "copy":
            return (f"{member}.value({index}, {current})" if with_current
                    else f"{member}.value({index})")
        return (f"{member}.at({index}, {current})" if with_current
                else f"{member}.at({index})")

    def _collection_history_na(self, node) -> str | None:
        """Whether the indexed snapshot, or the live ID at offset zero, is missing."""
        annotation = history_annotation(node)
        if annotation is None or annotation["use"] != "na":
            return None
        current = self._collection_now(node, annotation)
        if literal_offset(node) == 0:
            variable = self._collection_history_of(annotation)
            if annotation["kind"] != "array":
                return f"is_na({current})"
            nullable = (self._nullable_history_binding(variable) if variable is not None
                        else annotation["var"] in self._array_ids.members)
            if nullable:
                return f"is_na({current})"
            return "false" if isinstance(node.object, Identifier) else f"((void)({current}), false)"
        member, index, current, with_current = self._history_read_operands(
            node, annotation, current)
        return (f"{member}.is_na({index}, {current})" if with_current
                else f"{member}.is_na({index})")

    def _matrix_history_method_expr(self, receiver, method: str, spec, node) -> str:
        """A matrix method called on a matrix's history or on a record's
        matrix, or ``matrix.<method>(receiver, ...)`` on any matrix, lowered as
        the variable's own method call is (visit_call: a matrix variable's
        method)."""
        self._check_matrix_method_allowed(method, spec, node)
        recv = self._visit_expr(receiver)
        raw_args = self._matrix_method_arg_nodes(
            method, node, receiver is not node.callee.object)
        args = self._matrix_method_args(method, raw_args, spec)
        try:
            return self._matrix_method_expr(recv, method, args, raw_args, node)
        except IndexError:
            self._codegen_error(
                node,
                f"matrix.{method}: wrong number of arguments",
                hint="Check Pine v6 matrix method signature (positional vs keyword).",
            )
