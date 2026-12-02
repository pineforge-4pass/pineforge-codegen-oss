"""Array storage for slice windows and shared concatenation results.

The existing emitter uses vector spellings as its logical collection type in
many independent paths. Lower that spelling once, after emission, rather than
changing type inference or leaving a vector/handle seam in helper signatures.
Literals and comments are inert. Other translation units bypass this pass.
The storage implementation itself keeps real STL vectors.
"""

from __future__ import annotations

import re

from ..ast_nodes import (
    ExprStmt, ForInStmt, ForStmt, FuncCall, FuncDef, Identifier, IfStmt,
    MemberAccess, MethodDef, SwitchStmt, WhileStmt,
)
from ..collection_history import has_history_concat
from ..limits import iter_ast_nodes
from ..symbols import method_receiver_type_name
from .helpers import _CPP_COMMENT_OR_LITERAL
from .tables import DRAWING_TYPE_TO_CPP


SUPPORT_MARKER = "// @pf-array-slice-storage@"
_VECTOR = re.compile(r"(?<![\w:])std::vector\b(?=\s*<)")
_ELEMENT = re.compile(r"\s*<\s*([^<>,]+)(?=[,>])")


def uses_slice(gen) -> bool:
    """Find slice windows or used concatenation results before planning storage.

    Only call nodes count. A typed user method keeps its own result type.
    A discarded concat call does not carry the result into another binding.
    """
    if has_history_concat(gen.ctx.ast):
        # A selected live receiver must keep its identity even if the result is unused.
        return True
    roots = [gen.ctx.ast, *(p.expr_node for p in gen.ctx.pf_trace_pragmas or [])]
    discarded = {id(stmt) for stmt in gen.ctx.ast.body}
    functions = {id(info.node): info for info in gen.ctx.func_infos if info.node is not None}
    for root in roots:
        callable_depth = None
        parameters = {}
        for node, depth in iter_ast_nodes(root):
            if callable_depth is not None and depth <= callable_depth:
                callable_depth = None
                parameters = {}
            if isinstance(node, (FuncDef, MethodDef)):
                callable_depth = depth
                info = (gen._func_info_map.get(f"{node.type_name}.{node.name}")
                        if isinstance(node, MethodDef) else functions.get(id(node)))
                parameters = dict(zip(node.params, getattr(info, "param_type_specs", ()) or ()))
                # Only the final statement supplies the function's return value.
                discarded.update(map(id, node.body[:-1]))
            elif isinstance(node, (IfStmt, SwitchStmt, ForStmt, ForInStmt, WhileStmt)):
                if isinstance(node, SwitchStmt):
                    bodies = [body for _, body in node.cases] + [node.default_body]
                elif isinstance(node, IfStmt):
                    bodies = (node.body, node.else_body)
                else:
                    bodies = (node.body,)
                for body in bodies:
                    discarded.update(map(id, body if id(node) in discarded else body[:-1]))
            elif isinstance(node, ExprStmt) and id(node) in discarded:
                discarded.add(id(node.expr))
            if not isinstance(node, FuncCall):
                continue
            callee = node.callee
            if not isinstance(callee, MemberAccess) or callee.member not in {"slice", "concat"}:
                continue
            method = callee.member
            if method == "concat" and id(node) in discarded:
                continue
            if isinstance(callee.object, Identifier) and gen._is_array_namespace(callee.object):
                return True
            if isinstance(callee.object, Identifier):
                binding = gen.ctx.identifier_decl_bindings.get(id(callee.object))
                if binding and binding[0] in gen._callable_collection_bindings:
                    # The analyzer retained this local's type before its scope
                    # was popped. A scalar tombstone must not borrow a global.
                    spec = gen._callable_collection_bindings[binding[0]]
                    if spec is None:
                        continue
                elif callee.object.name in parameters:
                    spec = parameters[callee.object.name]
                else:
                    spec = gen._type_spec_from_expr(callee.object)
                receiver = method_receiver_type_name(spec)
                authored = gen._func_info_map.get(f"{receiver}.{method}") if receiver else None
            else:
                spec, authored = gen._typed_user_method_info(callee.object, method)
            if spec is None and isinstance(callee.object, Identifier):
                if (method == "concat" and authored is None
                        and callee.object.name != "matrix"
                        and (callee.object.name in parameters
                             or gen.ctx.identifier_decl_bindings.get(id(callee.object)) is not None)):
                    return True
                # Unresolved identifiers (including retained read-only aliases)
                # keep the copy path and its warning, never a scalar guess.
                continue
            if authored is None and (spec is None or spec.kind == "array"):
                return True
    return False


def prepare_names(gen) -> None:
    used = set(gen._safe_name_occupied) | set(gen._all_member_names)
    used.update(gen._safe_name(name) for name in gen._all_bound_names)
    used.update(gen._safe_name(node.name)
                for node, _ in iter_ast_nodes(gen.ctx.ast)
                if isinstance(getattr(node, "name", None), str))
    gen._slice_array_cpp = gen._allocate_generated_cpp_name("_PFSliceArray", used)
    gen._slice_view_cpp = gen._allocate_generated_cpp_name("_pf_slice_view", used)
    gen._slice_copy_cpp = gen._allocate_generated_cpp_name("_pf_slice_copy", used)
    gen._slice_concat_cpp = gen._allocate_generated_cpp_name("_pf_concat_arrays", used)


def lower_storage(cpp: str, gen) -> str:
    """Lower collection type tokens, preserving all authored literal bytes."""
    # Leave backend-only vectors (settings, callbacks, formatting arguments,
    # checkpoint payloads) as STL containers. These are not Pine array IDs.
    elements = {
        "double", "int", "int64_t", "bool", "std::string",
        "T", "E", "_PFElement",
        *(gen._safe_name(name) for name in gen._udt_defs),
        *DRAWING_TYPE_TO_CPP.values(),
    }

    def storage_tokens(code: str) -> str:
        def replace(match):
            # All admitted element spellings are scalar names; a nested
            # backend container is not an authored array element.
            element = _ELEMENT.match(code, match.end())
            if element is not None and element.group(1).strip() in elements:
                return gen._slice_array_cpp
            return match.group()
        return _VECTOR.sub(replace, code)

    pieces = []
    previous = 0
    for literal in _CPP_COMMENT_OR_LITERAL.finditer(cpp):
        pieces.append(storage_tokens(cpp[previous:literal.start()]))
        pieces.append(literal.group())
        previous = literal.end()
    pieces.append(storage_tokens(cpp[previous:]))
    names = {
        "_PFSliceArray": gen._slice_array_cpp,
        "_pf_slice_view": gen._slice_view_cpp,
        "_pf_slice_copy": gen._slice_copy_cpp,
        "_pf_concat_arrays": gen._slice_concat_cpp,
    }
    support = re.sub(r"\b(?:_PFSliceArray|_pf_slice_view|_pf_slice_copy|_pf_concat_arrays)\b",
                     lambda match: names[match.group()], ARRAY_SLICE_CPP)
    return "".join(pieces).replace(SUPPORT_MARKER, support, 1)


ARRAY_SLICE_CPP = r"""
// An array returned by concat has the same identity as the first array.
// Slices keep their own offsets. Structural writes detach a window from
// its backing vector, while bindings of that window still share one state.
template <typename T, typename Allocator = std::allocator<T>>
class _PFSliceArray {
public:
    using storage_type = std::vector<T, Allocator>;
    using value_type = T;
    using allocator_type = Allocator;
    using size_type = typename storage_type::size_type;
    using difference_type = typename storage_type::difference_type;
    using reference = typename storage_type::reference;
    using const_reference = typename storage_type::const_reference;
    using iterator = typename storage_type::iterator;
    using const_iterator = typename storage_type::const_iterator;
    using reverse_iterator = typename storage_type::reverse_iterator;
    using const_reverse_iterator = typename storage_type::const_reverse_iterator;

    struct State {
        std::shared_ptr<storage_type> owner;
        size_type offset = 0;
        size_type length = 0;
        bool window = false;
    };
    struct Binding {
        State data;
        std::shared_ptr<State> identity;
    };

private:
    State local_{std::make_shared<storage_type>()};
    std::shared_ptr<State> identity_;
    State& state() { return identity_ ? *identity_ : local_; }
    const State& state() const { return identity_ ? *identity_ : local_; }

    void ensure_owner() {
        auto& data = state();
        if (!data.owner) data.owner = std::make_shared<storage_type>();
    }
    void structural_write() {
        ensure_owner();
        auto& data = state();
        if (data.window || !data.owner.unique())
            data.owner = std::make_shared<storage_type>(cbegin(), cend());
        data.offset = 0;
        data.length = 0;
        data.window = false;
    }
    explicit _PFSliceArray(State data) : local_(std::move(data)) {}

public:
    _PFSliceArray() = default;
    explicit _PFSliceArray(size_type count)
        : local_{std::make_shared<storage_type>(count)} {}
    _PFSliceArray(size_type count, const T& value)
        : local_{std::make_shared<storage_type>(count, value)} {}
    _PFSliceArray(std::initializer_list<T> values)
        : local_{std::make_shared<storage_type>(values)} {}
    template <typename I, std::enable_if_t<!std::is_integral_v<I>, int> = 0>
    _PFSliceArray(I first, I last)
        : local_{std::make_shared<storage_type>(first, last)} {}
    _PFSliceArray(const storage_type& value)
        : local_{std::make_shared<storage_type>(value)} {}
    _PFSliceArray(storage_type&& value)
        : local_{std::make_shared<storage_type>(std::move(value))} {}
    _PFSliceArray(const _PFSliceArray& value)
        : local_(value.identity_ ? State{} : value.state().window ? value.state()
                 : State{std::make_shared<storage_type>(value.cbegin(), value.cend())}),
          identity_(value.identity_) {}
    _PFSliceArray(_PFSliceArray&& value) noexcept
        : local_(std::exchange(value.local_, State{})),
          identity_(std::move(value.identity_)) {}
    _PFSliceArray& operator=(const _PFSliceArray& value) {
        if (this != &value) {
            _PFSliceArray replacement(value);
            swap(replacement);
        }
        return *this;
    }
    _PFSliceArray& operator=(_PFSliceArray&& value) noexcept {
        if (this != &value) {
            local_ = std::exchange(value.local_, State{});
            identity_ = std::move(value.identity_);
        }
        return *this;
    }
    _PFSliceArray& operator=(std::initializer_list<T> values) {
        _PFSliceArray replacement(values);
        swap(replacement);
        return *this;
    }
    // Runtime APIs still expose STL vectors. Materialize at that boundary.
    operator storage_type() const { return storage_type(cbegin(), cend()); }

    size_type size() const {
        const auto& data = state();
        return data.window ? data.length : (data.owner ? data.owner->size() : 0);
    }
    bool empty() const { return size() == 0; }
    size_type capacity() const {
        const auto& data = state();
        return data.window ? data.length : (data.owner ? data.owner->capacity() : 0);
    }
    size_type max_size() const { return storage_type{}.max_size(); }
    allocator_type get_allocator() const {
        return state().owner ? state().owner->get_allocator() : allocator_type{};
    }
    reference operator[](size_type index) {
        auto& data = state();
        return (*data.owner)[data.offset + index];
    }
    const_reference operator[](size_type index) const {
        const auto& data = state();
        return static_cast<const storage_type&>(*data.owner)[data.offset + index];
    }
    reference at(size_type index) {
        if (index >= size()) throw std::out_of_range("array window index");
        return (*this)[index];
    }
    const_reference at(size_type index) const {
        if (index >= size()) throw std::out_of_range("array window index");
        return (*this)[index];
    }
    reference front() { return (*this)[0]; }
    const_reference front() const { return (*this)[0]; }
    reference back() { return (*this)[size() - 1]; }
    const_reference back() const { return (*this)[size() - 1]; }
    iterator begin() { ensure_owner(); return state().owner->begin() + state().offset; }
    iterator end() { return begin() + size(); }
    const_iterator begin() const { return cbegin(); }
    const_iterator end() const { return cend(); }
    const_iterator cbegin() const {
        // A moved-from array is an empty, usable value.
        static const storage_type empty;
        const auto& data = state();
        return data.owner ? data.owner->cbegin() + data.offset : empty.cbegin();
    }
    const_iterator cend() const { return cbegin() + size(); }
    reverse_iterator rbegin() { return reverse_iterator(end()); }
    reverse_iterator rend() { return reverse_iterator(begin()); }
    const_reverse_iterator rbegin() const { return const_reverse_iterator(end()); }
    const_reverse_iterator rend() const { return const_reverse_iterator(begin()); }
    template <typename U = T, std::enable_if_t<!std::is_same_v<U, bool>, int> = 0>
    U* data() {
        ensure_owner();
        auto* pointer = state().owner->data();
        return state().offset ? pointer + state().offset : pointer;
    }
    template <typename U = T, std::enable_if_t<!std::is_same_v<U, bool>, int> = 0>
    const U* data() const {
        if (!state().owner) return nullptr;
        const auto* pointer = state().owner->data();
        return state().offset ? pointer + state().offset : pointer;
    }

    _PFSliceArray window(size_type first, size_type last) const {
        return _PFSliceArray(State{state().owner, state().offset + first, last - first, true});
    }
    _PFSliceArray detached_copy() const { return _PFSliceArray(cbegin(), cend()); }
    void share_identity() {
        if (!identity_) identity_ = std::make_shared<State>(std::move(local_));
    }
    Binding binding() const { return Binding{state(), identity_}; }
    void rebind(const Binding& binding) {
        identity_ = binding.identity;
        local_ = {};
        state() = binding.data;
    }

    void reserve(size_type count) {
        ensure_owner();
        // Reserve changes no elements or size. Windows never retain iterators.
        if (!state().window) state().owner->reserve(count);
    }
    void shrink_to_fit() { if (state().owner) state().owner->shrink_to_fit(); }
    void clear() {
        if (empty()) return;
        structural_write();
        state().owner->clear();
    }
    void resize(size_type count) {
        if (count == size()) return;
        structural_write();
        state().owner->resize(count);
    }
    void resize(size_type count, const T& value) {
        if (count == size()) return;
        T saved = value;
        structural_write();
        state().owner->resize(count, saved);
    }
    void push_back(const T& value) {
        T saved = value;
        structural_write();
        state().owner->push_back(std::move(saved));
    }
    void push_back(T&& value) {
        T saved = std::move(value);
        structural_write();
        state().owner->push_back(std::move(saved));
    }
    template <typename... Args>
    reference emplace_back(Args&&... args) {
        T saved(std::forward<Args>(args)...);
        structural_write();
        state().owner->push_back(std::move(saved));
        return state().owner->back();
    }
    void pop_back() {
        structural_write();
        state().owner->pop_back();
    }
    iterator insert(const_iterator position, const T& value) {
        auto index = position - cbegin();
        T saved = value;
        structural_write();
        return state().owner->insert(state().owner->cbegin() + index, std::move(saved));
    }
    iterator insert(const_iterator position, T&& value) {
        auto index = position - cbegin();
        T saved = std::move(value);
        structural_write();
        return state().owner->insert(state().owner->cbegin() + index, std::move(saved));
    }
    template <typename I>
    iterator insert(const_iterator position, I first, I last) {
        auto index = position - cbegin();
        storage_type saved(first, last);
        if (saved.empty()) return begin() + index;
        structural_write();
        return state().owner->insert(state().owner->cbegin() + index, saved.begin(), saved.end());
    }
    iterator erase(const_iterator position) {
        auto index = position - cbegin();
        structural_write();
        return state().owner->erase(state().owner->cbegin() + index);
    }
    iterator erase(const_iterator first, const_iterator last) {
        auto from = first - cbegin();
        auto to = last - cbegin();
        if (from == to) return begin() + from;
        structural_write();
        return state().owner->erase(state().owner->cbegin() + from, state().owner->cbegin() + to);
    }
    template <typename I>
    void assign(I first, I last) {
        _PFSliceArray replacement(first, last);
        swap(replacement);
    }
    void assign(size_type count, const T& value) {
        _PFSliceArray replacement(count, value);
        swap(replacement);
    }
    void swap(_PFSliceArray& other) noexcept {
        std::swap(local_, other.local_);
        identity_.swap(other.identity_);
    }
    friend bool operator==(const _PFSliceArray& a, const _PFSliceArray& b) {
        return a.size() == b.size() && std::equal(a.begin(), a.end(), b.begin());
    }
    friend bool operator!=(const _PFSliceArray& a, const _PFSliceArray& b) {
        return !(a == b);
    }
};

template <typename Result, typename T, typename A>
Result _pf_slice_view(const _PFSliceArray<T, A>& source, size_t first, size_t last) {
    return source.window(first, last);
}
template <typename Result, typename T, typename A>
Result _pf_slice_view(const std::vector<T, A>& source, size_t first, size_t last) {
    // Runtime-produced arrays (matrix rows, lower-TF results) are values.
    return Result(source).window(first, last);
}
template <typename T, typename A>
_PFSliceArray<T, A> _pf_slice_copy(const _PFSliceArray<T, A>& source) {
    return source.detached_copy();
}
template <typename T, typename A>
_PFSliceArray<T, A> _pf_slice_copy(const std::vector<T, A>& source) {
    return _PFSliceArray<T, A>(source);
}

template <typename T, typename A, typename R>
void _pf_insert_concat_range(_PFSliceArray<T, A>& left, const R& right) {
    // The range insert snapshots its source before changing storage.
    left.insert(left.end(), right.begin(), right.end());
    left.share_identity();
}

template <typename T, typename A, typename R>
void _pf_insert_concat_range(std::vector<T, A>& left, const R& right) {
    const std::vector<typename R::value_type> values(right.begin(), right.end());
    left.insert(left.end(), values.begin(), values.end());
}

template <typename L, typename Source>
decltype(auto) _pf_concat_arrays(L&& left, Source source) {
    const auto& right = source();
    _pf_insert_concat_range(left, right);
    if constexpr (std::is_lvalue_reference_v<L>) return (left);
    else return std::decay_t<L>(std::move(left));
}
"""


def checkpoint_traits(traits: str) -> str:
    """Freeze contents independently while retaining the live backing identity."""
    return r"""
template <typename E, typename A>
struct @TRAITS@<std::vector<E, A>> {
    using array_type = std::vector<E, A>;
    using element_traits = @TRAITS@<E>;
    struct snapshot_type {
        typename array_type::Binding binding;
        std::vector<typename element_traits::snapshot_type> contents;
    };
    static snapshot_type take(const array_type& value) {
        snapshot_type snapshot{value.binding(), {}};
        if (snapshot.binding.data.owner) {
            snapshot.contents.reserve(snapshot.binding.data.owner->size());
            for (const E element : *snapshot.binding.data.owner)
                snapshot.contents.push_back(element_traits::take(element));
        }
        return snapshot;
    }
    static void restore(array_type& value, const snapshot_type& snapshot) {
        value.rebind(snapshot.binding);
        if (!snapshot.binding.data.owner) return;
        auto& storage = *snapshot.binding.data.owner;
        storage.clear();
        storage.reserve(snapshot.contents.size());
        for (const auto& saved : snapshot.contents) {
            E element{};
            element_traits::restore(element, saved);
            storage.push_back(std::move(element));
        }
    }
};
""".replace("@TRAITS@", traits)
