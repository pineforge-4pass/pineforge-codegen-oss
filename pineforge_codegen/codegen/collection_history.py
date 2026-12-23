"""The C++ of an array's or a matrix's history (``a[k]``, ``m[k]``).

The analyzer annotates every such read with how its value is used and lists
the variables whose history the script reads (``ctx.collection_history``;
pineforge_codegen/collection_history.py). Such a variable keeps its own
``std::vector`` or matrix member, so every other operation on it keeps its
C++; beside it, ``_pf_collection_hist_<name>`` keeps the copies its
executions left. Each execution of the declaration -- each bar, for a top
level ``var`` -- opens a slot (``open_slot``) and the end of the bar closes it with
a copy (``close``), so ``a[1]`` is the array as the previous bar left it,
TradingView's read-only history (fixtures/array_history_tv).
"""

from __future__ import annotations

from functools import cached_property

from ..analyzer.value_bindings import ValueBindings
from ..collection_history import (
    COLLECTION_HISTORY_ARRAY_VALUE_CPP,
    COLLECTION_HISTORY_CLASS_CPP,
    COLLECTION_HISTORY_CPP,
    COLLECTION_HISTORY_GENERIC_MATRIX_CPP,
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
from ..ast_nodes import Assignment, FuncCall, FuncDef, Identifier, MemberAccess, MethodDef, VarDecl
from ..cpp_names import cpp_identifier_fragment
from ..limits import iter_ast_nodes
from ..symbols import TypeSpec
from .capacities import MAX_HISTORY_OFFSET
from .history_sharing import (
    CACHED_COLLECTION_HISTORY_CPP, HISTORY_VERSION_CLOCK_CPP, HistorySharingPlan,
)
from .memory_sites import note_list
from .object_memory import OBJECT_MEMORY_BEGIN, OBJECT_MEMORY_END
from .run_stops import history_index_literal
from .tables import ARRAY_JOURNAL_DELTA_METHODS, ARRAY_JOURNAL_FULL_METHODS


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


_LOCAL_ARRAY_HISTORY_CPP = r"""
template <typename T>
class _PFLocalArrayHistory : public _PFCollectionHistory<T> {
    int last_bar_ = -1;
public:
    using _PFCollectionHistory<T>::_PFCollectionHistory;
    struct Slot {
        _PFLocalArrayHistory& history;
        const T& value;
        ~Slot() noexcept(false) {
            if (std::uncaught_exceptions() == 0) history.close(value);
        }
    };
    Slot enter(const T& value, int bar) {
        // First reach on THIS bar, even if the chart already committed its close.
        this->open_slot(value, bar != last_bar_);
        last_bar_ = bar;
        return {*this, value};
    }
};
"""


class CollectionHistoryEmitter:
    """CodeGen mixin: the history members of array and matrix variables."""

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
        if self._callable_histories:
            lines.append("#include <exception>")
        if self._history_sharing_plan() is not None:
            lines.extend(("#include <limits>", "#include <utility>"))

    def _emit_history_version_clock(self, lines: list[str]) -> None:
        plan = self._history_sharing_plan()
        if plan is not None:
            lines.append(f"    {plan.clock_type} {plan.clock_member};")

    def _collection_history_class(self, variable) -> str:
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

    def _array_history_value_names(self, *, register: bool = True) -> dict[str, TypeSpec]:
        """Return history bindings, deferring registration for ownership probes."""
        cached = getattr(self, "_array_history_value_specs", None)
        if cached is not None:
            return cached
        concat_history = has_history_concat(self.ctx.ast)
        bindings = {}
        specs = {}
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
                if (annotation is not None and annotation["use"] == "reference"
                        and (source is value or concat_history)):
                    specs[name] = annotation["spec"]
                elif isinstance(source, Identifier):
                    bindings.setdefault(source.name, []).append(name)
        pending = list(specs)
        while pending:
            source = pending.pop()
            for name in bindings.get(source, ()):
                if name not in specs:
                    specs[name] = specs[source]
                    pending.append(name)
        if register:
            for name, spec in specs.items():
                self._array_vars.add(name)
                self._collection_types[name] = spec
            self._array_history_value_specs = specs
        return specs

    def _uses_nullable_array_ids(self) -> bool:
        return bool(self._array_history_value_names() or self._nullable_local_arrays
                    or self.ctx.nullable_array_parameters)

    def _array_history_value_cpp_type(self, name: str) -> str | None:
        spec = self._array_history_value_names().get(name)
        if spec is None:
            return None
        spec = self._widen_array_spec_for_name(name, spec)
        return f"_PFArrayHistoryValue<{self._type_spec_to_cpp(spec)}>"

    def _array_history_value_expr_cpp_type(self, value) -> str | None:
        for source in history_sources(value):
            annotation = history_annotation(source)
            if (annotation is not None and annotation["use"] == "reference"
                    and has_history_concat(self.ctx.ast)):
                return self._history_reference_cpp_type(source, annotation)
            if isinstance(source, Identifier):
                local_type = self._nullable_local_array_type(source)
                if local_type:
                    return local_type
                if (self._collection_name_is_lexically_shadowed(source.name)
                        or source.name in self._current_func_param_types):
                    continue
                cpp_type = self._array_history_value_cpp_type(source.name)
                if cpp_type is not None:
                    return cpp_type
        return None

    def _legacy_array_history_element(self, receiver: str, spec: TypeSpec,
                                      offset: str, mutable: bool = False,
                                      offset_check: str = "") -> str:
        element_cpp = self._type_spec_to_cpp(spec.element)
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
        return [history[key] for key in sorted(history) if history[key].owner is None]

    @cached_property
    def _callable_histories(self):
        history = getattr(self.ctx, "collection_history", None) or {}
        return [v for v in history.values() if v.owner is not None]

    @cached_property
    def _call_entry_histories(self):
        """Parameters and globals are live at entry, before a lazy body read."""
        entries = {}
        for variable in self._callable_histories:
            key = variable.decl_node_id
            if key is None or key in self._direct_program_var_decl_nodes:
                entries.setdefault(variable.owner, []).append(variable)
        return entries

    @cached_property
    def _local_array_histories(self):
        return {v.decl_node_id: v for v in self._callable_histories
                if v.decl_node_id is not None
                and v.decl_node_id not in self._direct_program_var_decl_nodes}

    def _history_declaration_id(self, node):
        if isinstance(node, VarDecl):
            return id(node)
        if isinstance(node, Identifier):
            binding = (self.ctx.identifier_decl_bindings.get(id(node))
                       or ValueBindings.declaration_of(node)
                       or ValueBindings.write_declaration(node))
            if binding:
                return binding[0]
        return None

    def _local_array_history_for(self, node):
        if not self._local_array_histories:
            return None
        return self._local_array_histories.get(self._history_declaration_id(node))

    @cached_property
    def _nullable_local_arrays(self):
        nullable = {}
        if not self._callable_histories:
            return nullable
        aliases = {}
        for node, _ in iter_ast_nodes(self.ctx.ast):
            if not isinstance(node, (VarDecl, Assignment)):
                continue
            target = node if isinstance(node, VarDecl) else node.target
            key = self._history_declaration_id(target)
            if key not in self._callable_collection_bindings:
                continue
            spec = self._callable_collection_bindings[key]
            if (spec is not None and spec.kind == "array"
                    and key in self._local_array_histories and self._selection_contains_na(node.value)):
                nullable[key] = spec
            for source in history_sources(node.value):
                annotation = history_annotation(source)
                if annotation and annotation["use"] == "reference":
                    # An untyped formal may be resolved after the local's
                    # declaration scope closed.
                    nullable[key] = spec or annotation["spec"]
                elif isinstance(source, Identifier):
                    aliases.setdefault(self._history_declaration_id(source), []).append(key)
        pending = list(nullable)
        while pending:
            source = pending.pop()
            for key in aliases.get(source, ()):
                if key not in nullable:
                    nullable[key] = nullable[source]
                    pending.append(key)
        return nullable

    def _local_array_history_type(self, variable):
        key = variable.decl_node_id
        if key is None:
            info = self._func_info_map[variable.owner]
            index = info.node.params.index(variable.name)
            spec = self._array_param_spec(info, index, variable.spec)
            cpp = self._type_spec_to_cpp(spec)
        elif key in self._direct_program_var_decl_nodes:
            return self._collection_history_cpp_type(variable)
        else:
            # The array width pass already specializes the declaration binding.
            spec = self._callable_collection_bindings.get(key) or variable.spec
            cpp = self._type_spec_to_cpp(spec)
        return f"_PFArrayHistoryValue<{cpp}>" if self._nullable_history_binding(variable) else cpp

    def _nullable_history_binding(self, variable):
        if variable.decl_node_id is None:
            info = self._func_info_map[variable.owner]
            index = info.node.params.index(variable.name)
            return (variable.owner, index) in self.ctx.nullable_array_parameters
        if variable.decl_node_id in self._direct_program_var_decl_nodes:
            return variable.name in self._array_history_value_names()
        return variable.decl_node_id in self._nullable_local_arrays

    def _nullable_local_array_type(self, node):
        if self._nullable_local_arrays:
            key = self._history_declaration_id(node)
            if key in self._nullable_local_arrays:
                spec = self._nullable_local_arrays[key]
                return f"_PFArrayHistoryValue<{self._type_spec_to_cpp(spec)}>"
        return None

    def _local_array_member(self, variable, context):
        owner = context or cpp_identifier_fragment(variable.owner)
        return self._generated_helper_name(
            ("local-array-history", variable.owner, variable.name, variable.decl_node_id, context),
            f"_pf_local_hist_{owner}_{variable.ordinal}_{self._safe_name(variable.name)}",
        )

    def _emit_local_array_history_members(self, lines):
        for variable in self._callable_histories:
            if variable.capacity == 1:  # only [0]: the live binding suffices
                continue
            cpp = self._local_array_history_type(variable)
            capacity = self._collection_history_capacity(variable)
            for context in self._inline_history_contexts_for_owner(variable.owner):
                member = self._local_array_member(variable, context)
                lines.append(f"    _PFLocalArrayHistory<{cpp}> {member}{capacity};")

    def _local_array_slot(self, node):
        variable = self._local_array_history_for(node)
        if variable is None or variable.capacity == 1:
            return None
        name = self._safe_name(variable.name)
        value = self._active_var_remap.get(name, name)
        return self._collection_history_member(variable), value

    def _enter_local_array_history(self, node, lines, pad):
        slot = self._local_array_slot(node)
        if slot:
            member, value = slot
            guard = self._generated_helper_name(("array-slot", member), f"{member}_slot")
            lines.append(f"{pad}auto {guard} = this->{member}.enter({value}, this->bar_index_);")

    def _enter_call_collection_history(self, owner, lines):
        for variable in self._call_entry_histories.get(owner, ()):
            if variable.capacity == 1:
                continue
            member = self._collection_history_member(variable)
            value = self._safe_name(variable.name)
            if variable.decl_node_id is not None:
                value = f"this->{value}"
            guard = self._generated_helper_name(("array-slot", member), f"{member}_slot")
            lines.append(f"        auto {guard} = this->{member}.enter({value}, this->bar_index_);")

    def _close_returned_local_array(self, node, lines, pad):
        # A named return may move the vector before its Slot destructor.
        # All other return expressions finish before scope exit freezes it.
        slot = self._local_array_slot(node)
        if slot:
            member, value = slot
            lines.append(f"{pad}this->{member}.close({value});")

    def _collection_history_member(self, variable) -> str:
        """``_pf_collection_hist_<name>``; a later declaration of the same
        name (a sibling block's) gets ``_pf_collection_hist_<ordinal>_<name>``,
        which no Pine name (none starts with a digit) can spell: ``x``'s
        second declaration beside a variable ``x_1``."""
        if variable.owner is not None:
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
        """The ring's size: the largest literal offset read plus one, or the
        Series default (a ``max_bars_back`` cap) for a dynamic offset."""
        if self._history_capacity is not None:
            capacity = max(self._resolved_history_capacity(), variable.capacity or 0)
            return f"{{{capacity}}}"
        if variable.capacity is None:
            # Existing collection constructors retain their own default;
            # inference for bare scalar rings does not resize snapshots.
            cap = self._max_bars_back_cap
            return f"{{{cap}}}" if cap else ""
        # The snapshot ring is constructed before prepare_script_run can
        # report an oversized offset. Only legal offsets need storage.
        return f"{{{max(2, min(variable.capacity, MAX_HISTORY_OFFSET + 1))}}}"

    def _emit_collection_history_helper(self, lines: list[str]) -> None:
        variables = self._collection_history_variables()
        concat_history = has_history_concat(self.ctx.ast)
        if not (variables or self._callable_histories or concat_history
                or self._uses_nullable_array_ids()):
            return
        float_spec = TypeSpec.primitive("float")
        matrices = [v.spec for v in (*variables, *self._callable_histories) if v.kind == "matrix"]
        array_traits = COLLECTION_HISTORY_CPP
        frozen_contents = "T(value.get())"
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
        lines.append(COLLECTION_HISTORY_ARRAY_VALUE_CPP.replace("@CONCAT_MEMBERS@", concat_members)
                     .replace("@FROZEN_ARRAY_CONTENTS@", frozen_contents).strip("\n"))
        if any(spec.element == float_spec for spec in matrices):
            lines.append(COLLECTION_HISTORY_MATRIX_CPP.strip("\n"))
        if any(spec.element != float_spec for spec in matrices):
            lines.append(COLLECTION_HISTORY_GENERIC_MATRIX_CPP.strip("\n"))
        history_class = COLLECTION_HISTORY_CLASS_CPP.strip("\n")
        if self._udt_defs:
            history_class = history_class.replace("\nprivate:\n", _KEPT_COPIES_CPP)
        lines.append(history_class)
        if self._callable_histories:
            lines.append(_LOCAL_ARRAY_HISTORY_CPP.strip("\n"))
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
        own = None
        for variable in self._collection_history_variables():
            if id(node) in variable.closed_by:
                statements.append(self._collection_history_close(variable))
            elif variable.decl_node_id == id(node):
                own = variable
        if own is not None and not (own.is_var and id(node) in self._direct_program_var_decl_nodes):
            statements.append(self._collection_history_open(own))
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
        """Whether ``value`` is an array's or a matrix's history or a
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
                and callee.object.name in ("array", "matrix")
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

    def _lower_collection_history(self, node) -> str | None:
        """The C++ of an annotated array or matrix history read, by its use:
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
        current = self._visit_expr(node.object)
        use = annotation["use"]
        offset = literal_offset(node)
        if use == "reference" or (use == "copy" and offset != 0):
            note_list(self, node, self._history_reference_cpp_type(node, annotation), 0)
        if use == "reference" and offset == 0:
            return f"{self._history_reference_cpp_type(node, annotation)}({current})"
        if use == "loop" or offset == 0:
            return current
        member = self._collection_history_member(self._collection_history_of(annotation))
        index = self._collection_history_offset_cpp(node)
        # A selection must still evaluate its condition at a fixed offset.
        with_current = offset is None or not isinstance(node.object, Identifier)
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
        current = self._visit_expr(node.object)
        offset = literal_offset(node)
        if offset == 0:
            variable = self._collection_history_of(annotation)
            if annotation["kind"] == "matrix":
                return f"is_na({current})"
            nullable = (self._nullable_history_binding(variable) if variable is not None
                        else annotation["var"] in self._array_history_value_names())
            if nullable:
                return f"is_na({current})"
            return "false" if isinstance(node.object, Identifier) else f"((void)({current}), false)"
        member = self._collection_history_member(self._collection_history_of(annotation))
        index = self._collection_history_offset_cpp(node)
        if offset is None or not isinstance(node.object, Identifier):
            return f"{member}.is_na({index}, {current})"
        return f"{member}.is_na({index})"

    def _matrix_history_method_expr(self, receiver, method: str, spec, node) -> str:
        """A matrix method called on a matrix's history or on a record's
        matrix, or ``matrix.<method>(receiver, ...)`` on any matrix, lowered as
        the variable's own method call is (visit_call: a matrix variable's
        method)."""
        self._check_matrix_method_allowed(method, spec, node)
        recv = self._visit_expr(receiver)
        raw_args = self._matrix_method_arg_nodes(
            method, node, receiver is not node.callee.object)
        args = self._matrix_bool_value_args(
            method, self._matrix_method_args(method, raw_args), raw_args, spec)
        try:
            return self._matrix_method_expr(recv, method, args, raw_args, node)
        except IndexError:
            self._codegen_error(
                node,
                f"matrix.{method}: wrong number of arguments",
                hint="Check Pine v6 matrix method signature (positional vs keyword).",
            )
