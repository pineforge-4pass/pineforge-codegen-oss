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
# Where the strategy notes, as a bar opens, which elements its varip arrays have. The line goes
# again from a script that needs none (lower_storage).
VARIP_PLACES_MARKER = "// @pf-varip-places@"
_VECTOR = re.compile(r"(?<![\w:])std::vector\b(?=\s*<)")
_ELEMENT = re.compile(r"\s*<\s*([^<>,]+)(?=[,>])")
# What the lines of a script do with an array that can be a window (_window_uses): ask
# for the room of one more element, check an index, and empty the array of a request.
_ROOM = re.compile(r"(_PF_LIST_ROOM\()(\w+)\.size\(\)")
_INDEX = re.compile(
    r"\(int64_t\)__pf_array\.size\(\)(; (?:int64_t )?__pf_array_index=[^;]*; if\()"
    r"__pf_array_index<0\|\|__pf_array_index>=__pf_array_size(?=\))")
_EMPTIED = re.compile(r"\b(_req_sec_\w+|_pf_arrays)\.clear\(\)")


def uses_slice(gen) -> bool:
    """Find slices or used concatenation results before planning storage.

    Only an array has a slice of its own, so whatever it is taken from, a call
    of that name counts unless it means a method of the script. A matrix has a
    concat as well, and a typed user method keeps its own result type. A
    discarded concat call does not carry the result into another binding.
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
            if callee.member == "slice":
                if gen._wide_callable_args(node):
                    continue
                return True
            if id(node) in discarded:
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
                authored = gen._func_info_map.get(f"{receiver}.concat") if receiver else None
            else:
                spec, authored = gen._typed_user_method_info(callee.object, "concat")
            if spec is None and isinstance(callee.object, Identifier):
                if authored is None and (
                        callee.object.name in parameters or binding is not None):
                    return True
                # Never a scalar guess for a name whose type is not known.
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
    gen._slice_held_cpp = gen._allocate_generated_cpp_name("_pf_slice_held", used)
    gen._slice_length_cpp = gen._allocate_generated_cpp_name("_pf_slice_length", used)
    gen._slice_outside_cpp = gen._allocate_generated_cpp_name("_pf_slice_outside", used)
    if gen._arrays_have_names:
        gen._array_names_cpp = gen._allocate_generated_cpp_name("_PFArrayNames", used)
        gen._array_bar_cpp = gen._allocate_generated_cpp_name("_PFArrayBar", used)
        gen._name_array_cpp = gen._allocate_generated_cpp_name("_pf_name_array", used)
        gen._own_arrays_cpp = gen._allocate_generated_cpp_name("_pf_own_arrays", used)
        if gen._varip_holds_arrays():
            gen._bar_names_cpp = gen._allocate_generated_cpp_name("_pf_bar_names_", used)


def _window_uses(code: str, gen) -> str:
    """``code`` of a script that makes a window. An array has room for more where its
    elements lie, which for a window is its parent. The index of a window can name a
    place that the parent has lost. And a request begins its next bar with a new array,
    because a window can still show the one before."""
    code = _ROOM.sub(rf"\1{gen._slice_held_cpp}(\2)", code)
    code = _INDEX.sub(
        rf"{gen._slice_length_cpp}(__pf_array)\1{gen._slice_outside_cpp}"
        "(__pf_array,__pf_raw_index,__pf_array_index,__pf_array_size)", code)
    return _EMPTIED.sub(r"(\1 = {})", code)


def _what_stays(code: str, gen) -> str:
    """``code`` of such a script whose varip can hold an array. When a bar is calculated again,
    the elements of a varip array stay where they are, also under a window that goes back."""
    bar, names = gen._array_bar_cpp, f"this->{gen._bar_names_cpp}"
    again, shared = f"{bar}::again({names});", "snapshot.binding.data"
    varips = "".join(f", this->{name}" for name in gen._declared_varips)
    code = code.replace(again, f"const {bar}::Return _pf_array_bar({names});\n"
                               f"        {bar}::again({names}{varips});")
    return code.replace(
        f"if (!{shared}.owner) return;",
        f"if (!{shared}.owner) return;\n"
        f"        if ({shared}.window && {bar}::stays({shared}.owner)) return;")


def lower_storage(cpp: str, gen) -> str:
    """Lower collection type tokens, preserving all authored literal bytes."""
    # Leave backend-only vectors (settings, callbacks, formatting arguments,
    # checkpoint payloads) as STL containers. These are not Pine array IDs.
    elements = {
        "double", "int", "int64_t", "bool", "std::string",
        "T", "E", "_PFElement",
        *gen._udt_names_by_cpp_type,
        *DRAWING_TYPE_TO_CPP.values(),
    }
    # A script that makes no window keeps the text that it had.
    windows = f"{gen._slice_view_cpp}<" in cpp
    varips = windows and gen._bar_names_cpp is not None

    def storage_tokens(code: str) -> str:
        def replace(match):
            # All admitted element spellings are scalar names; a nested
            # backend container is not an authored array element.
            element = _ELEMENT.match(code, match.end())
            if element is not None and element.group(1).strip() in elements:
                return gen._slice_array_cpp
            return match.group()
        code = _VECTOR.sub(replace, code)
        if windows:
            code = _window_uses(code, gen)
        return _what_stays(code, gen) if varips else code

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
        "_pf_slice_held": gen._slice_held_cpp,
        "_pf_slice_length": gen._slice_length_cpp,
        "_pf_slice_outside": gen._slice_outside_cpp,
    }
    support = ARRAY_SLICE_CPP
    for chosen, parts in (
            (windows, _WINDOW_PARTS), (gen._arrays_have_names, _STORAGE_PARTS),
            (varips, _VARIP_PARTS)):
        for part, (without, with_it) in parts.items():
            support = support.replace(part, with_it if chosen else without)
    if gen._arrays_have_names:
        names.update({
            "_PFArrayNames": gen._array_names_cpp,
            "_PFArrayBar": gen._array_bar_cpp,
            "_pf_name_array": gen._name_array_cpp,
            "_pf_own_arrays": gen._own_arrays_cpp,
        })
    support = re.sub(rf"\b(?:{'|'.join(names)})\b",
                     lambda match: names[match.group()], support)
    cpp = "".join(pieces).replace(SUPPORT_MARKER, support, 1)
    places = ""
    if varips:
        members = ", ".join(f"this->{name}" for name in gen._declared_varips)
        places = (f"        this->{gen._bar_names_cpp}.varips = "
                  f"{gen._array_bar_cpp}::places({members});\n")
    return cpp.replace(f"{VARIP_PLACES_MARKER}\n", places, 1)


# The names of an array share its elements while a bar runs, and each of them has
# an array of its own from the end of that bar on.
_ARRAY_BAR_CPP = r"""
// What the names of one array know of the bar on which they share it.
struct _PFArrayNames {
    bool listed = false;
    bool over = false;
    PF_SAVED_INSIDE(_PFArrayNames) {
        visit(self.listed);
        visit(self.over);
    }
};

// The bar that runs. A copy that is made of an array on it is one more name of
// that array. When the bar ends, the names part. A request that is worked out
// while the bar runs has bars of its own.
class _PFArrayBar {
public:
    // Copies of elements, each under those that it was made of. These live on as long as
    // it is looked up under them: once they are gone, the next copy can come to lie at
    // their address and be taken for them.
    using Copies = std::unordered_map<std::shared_ptr<void>, std::shared_ptr<void>>;
    struct Shared {
        std::weak_ptr<_PFArrayNames> names;
        std::function<void(Copies&)> take_own_elements;
    };
@KEPT_NAMES@
    explicit _PFArrayBar(bool runs = true) : outer_(running()) {
        running() = runs ? this : nullptr;
    }
    // One calculation of a bar that can have several. A varip stays from one to the
    // next, and so does an object that it holds: they go on sharing their arrays.
    // `kept` has the names in between, and again() says that the bar goes on.
    explicit _PFArrayBar(Names& kept) : _PFArrayBar(true) {
        for (auto& shared : kept) {
            const auto names = shared.names.lock();
            if (names && names->listed) shared_.push_back(std::move(shared));
        }
        kept.clear();
        kept_ = &kept;
    }
    // Said before the script goes back to the bar's opening. What goes back has the
    // elements of that time in their old place, so what stays takes its own along.
@AGAIN@@KNOWN_PLACES@
        for (const auto& shared : kept) {
            if (const auto names = shared.names.lock()) {
                shared.take_own_elements(copies);
                *names = {true, false};
            }
        }
@FOLLOW@    }
    // Whether an array in it still has its names, because the bar goes on.
    static bool living(const Names& kept) {
        for (const auto& shared : kept) {
            const auto names = shared.names.lock();
            if (names && names->listed) return true;
        }
        return false;
    }
    _PFArrayBar(const _PFArrayBar&) = delete;
    _PFArrayBar& operator=(const _PFArrayBar&) = delete;
    ~_PFArrayBar() {
        running() = outer_;
        for (const auto& shared : shared_) {
            if (const auto names = shared.names.lock()) *names = {false, true};
        }
        if (kept_) kept_->swap(shared_);
    }
    static _PFArrayBar*& running() {
        static thread_local _PFArrayBar* bar = nullptr;
        return bar;
    }
    void add(const std::shared_ptr<_PFArrayNames>& names,
             std::function<void(Copies&)> take_own_elements) {
        shared_.push_back({names, std::move(take_own_elements)});
        names->listed = true;
    }

private:
    _PFArrayBar* outer_;
    Names shared_;
    Names* kept_ = nullptr;
};
"""

# Each part of the text below that a script's use of arrays decides: where no
# array is written under one name and read under another, and where one is.
_STORAGE_PARTS = {
    "@BAR@": ("", _ARRAY_BAR_CPP),
    "@NAMES@": ("", "        _PFArrayNames names;\n"),
    "@SAVED_NAMES@": ("", "            visit(self.names);\n"),
    "@HELD@": ("", "mutable "),
    "@STATE@": (
        r"""    State& state() { return identity_ ? *identity_ : local_; }
    const State& state() const { return identity_ ? *identity_ : local_; }
""",
        r"""    State& state() {
        part();
        return identity_ ? *identity_ : local_;
    }
    const State& state() const {
        part();
        return identity_ ? *identity_ : local_;
    }
    // The first use after the bar on which the names shared the array. The last
    // of them keeps it, each of the others takes a copy.
    void part() const {
        if (!identity_ || !identity_->names.over) return;
        const auto shared = std::move(identity_);
        if (shared.use_count() == 1) local_ = std::move(*shared);
        else if (shared->window) local_ = *shared;
        else local_ = State{shared->owner ? std::make_shared<storage_type>(*shared->owner) : nullptr};
        local_.names = {};
    }
    // Whether a copy of this array is one more name of it.
    bool named() const {
        part();
        if (auto* bar = _PFArrayBar::running()) {
            if (!identity_) identity_ = std::make_shared<State>(std::move(local_));
            if (!identity_->names.listed)
                bar->add(std::shared_ptr<_PFArrayNames>(identity_, &identity_->names),
                         [shared = identity_.get()](_PFArrayBar::Copies& copies) {
                             take_own_elements(*shared, copies);
                         });
        }
        return identity_ != nullptr;
    }
    // Two windows of the same elements take the same copy, and nothing is copied
    // that nobody else holds.
    static void take_own_elements(State& shared, _PFArrayBar::Copies& copies) {
        if (!shared.owner) return;
        auto copy = copies.find(shared.owner);
        if (copy == copies.end()) {
            if (shared.owner.use_count() == 1) return;
            copy = copies.emplace(shared.owner,
                                  std::make_shared<storage_type>(*shared.owner)).first;
        }
        shared.owner = std::static_pointer_cast<storage_type>(copy->second);
    }
"""),
    "@REBIND@": (
        r"""        identity_ = binding.identity;
        local_ = {};
        state() = binding.data;
""",
        r"""        // Names that shared the array then may share it still. What goes back has it alone.
        identity_ = binding.data.names.listed ? nullptr : binding.identity;
        local_ = {};
        state() = binding.data;
        if (!identity_) local_.names = {};
"""),
    "@SHARED@": ("value.identity_", "value.named()"),
    "@UNSHARED@": ("!identity_", "!named()"),
    "@OWN@": ("", r"""
// One more name of an array, for a function that takes it. A number that the
// same parameter takes in another call stays what it is.
template <typename V>
V&& _pf_name_array(V&& value) { return std::forward<V>(value); }
template <typename T, typename A>
_PFSliceArray<T, A> _pf_name_array(_PFSliceArray<T, A> value) { return value; }
template <typename T, typename A>
_PFSliceArray<T, A> _pf_name_array(std::vector<T, A> value) { return value; }

// Arrays that nothing else holds, with the same elements.
template <typename V>
V _pf_own_arrays(const V& value) { return value; }
template <typename T, typename A>
_PFSliceArray<T, A> _pf_own_arrays(const _PFSliceArray<T, A>& value) {
    return value.detached_copy();
}
template <typename... Parts>
std::tuple<Parts...> _pf_own_arrays(const std::tuple<Parts...>& value) {
    return std::apply([](const auto&... part) {
        return std::tuple<Parts...>(_pf_own_arrays(part)...);
    }, value);
}
"""),
}

# The same for a script that makes a window. What the window adds comes into its parent,
# and what it removes goes from there. A script that makes none keeps the text it had.
_WINDOW_PARTS = {
    "@WINDOWS@": (
        r"""// Slices keep their own offsets. Structural writes detach a window from
// its backing vector, while bindings of that window still share one state.
""",
        r"""// A window is a first place and a length in the elements of its parent. What it
// adds comes into the parent there, and what it removes goes from there. No change
// of the parent moves it. A window that others are cut from grows and shrinks with
// them. The names of one window share its state.
"""),
    "@HELD@": ("@HELD@", "mutable "),
    "@OUTER@": ("", "        std::shared_ptr<State> outer;  // the window that it was cut from\n"),
    "@SAVED_OUTER@": ("", "            visit(self.outer);\n"),
    "@CUT@": (
        r"""        return _PFSliceArray(State{state().owner, state().offset + first, last - first, true});
""",
        r"""        State cut{state().owner, state().offset + first, last - first, true};
        if (state().window) {
            if (!identity_) identity_ = std::make_shared<State>(std::move(local_));
            cut.outer = identity_;
        }
        return _PFSliceArray(std::move(cut));
"""),
    "@RESIZE@": (
        r"""    void structural_write() {
        ensure_owner();
        auto& data = state();
        if (data.window || !data.owner.unique())
            data.owner = std::make_shared<storage_type>(cbegin(), cend());
        data.offset = 0;
        data.length = 0;
        data.window = false;
    }
""",
        r"""    // Every change of a size, at `place` of this array. It works in the storage, so a
    // window changes its parent, and covers as many places more or fewer from then on.
    // Any other array is its whole storage.
    template <typename Change>
    iterator change_size(size_type place, Change change) {
        ensure_owner();
@NAMED_CHANGE@        auto& data = state();
        auto& storage = *data.owner;
        const auto before = storage.size();
        const auto changed = change(storage, storage.cbegin() + (first() + place));
        const auto grown = storage.size() - before;
        if (data.window) data.length += grown;
        for (auto* outer = data.outer.get(); outer; outer = outer->outer.get()) outer->length += grown;
        return changed;
    }
"""),
    "@SIZE@": (
        r"""    size_type size() const {
        const auto& data = state();
        return data.window ? data.length : (data.owner ? data.owner->size() : 0);
    }
""",
        r"""    // The elements of the storage, for a window those of its parent.
    size_type held() const { return state().owner ? state().owner->size() : 0; }
    // A window keeps its first place and its length when the parent becomes too short for
    // them. The places behind the parent's end are left out, until the parent grows again.
    size_type offset() const { return state().offset; }
    size_type length() const { return state().window ? state().length : held(); }
    size_type first() const { return std::min(offset(), held()); }
    size_type size() const {
        const auto& data = state();
        if (!data.window) return held();
        return data.offset < held() ? std::min(data.length, held() - data.offset) : 0;
    }
    // The last place goes by the length. Where the parent has lost it, the script stops.
    size_type last_place() const {
        const auto last = length() - 1;
        if (last >= size())
            _PF_ARRAY_STOP("index_out_of_bounds", "get",
                std::string("In 'array.get()' function. Index ") + std::to_string(offset() + last)
                + " is out of bounds, array size is " + std::to_string(held()) + ".");
        return last;
    }
"""),
    "@METHODS@": (
        r"""    void clear() {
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
""",
        r"""    void clear() {
        erase(cbegin(), cend());
        state().length = 0;  // with the places that the parent has lost
    }
    void resize(size_type count) { resize(count, T{}); }
    void resize(size_type count, const T& value) {
        const auto length = size();
        const T saved = value;
        if (count < length) erase(cbegin() + count, cend());
        else change_size(length, [&](auto& storage, auto place) {
            return storage.insert(place, count - length, saved);
        });
    }
    void push_back(const T& value) { insert(cend(), value); }
    void push_back(T&& value) { insert(cend(), std::move(value)); }
    template <typename... Args>
    reference emplace_back(Args&&... args) {
        return *insert(cend(), T(std::forward<Args>(args)...));
    }
    void pop_back() { erase(cend() - 1); }
    iterator insert(const_iterator position, const T& value) { return insert(position, T(value)); }
    iterator insert(const_iterator position, T&& value) {
        T saved = std::move(value);
        return change_size(position - cbegin(), [&](auto& storage, auto place) {
            return storage.insert(place, std::move(saved));
        });
    }
    template <typename I>
    iterator insert(const_iterator position, I first, I last) {
        const storage_type saved(first, last);
        return change_size(position - cbegin(), [&](auto& storage, auto place) {
            return storage.insert(place, saved.begin(), saved.end());
        });
    }
    iterator erase(const_iterator position) { return erase(position, position + 1); }
    iterator erase(const_iterator first, const_iterator last) {
        const auto count = last - first;
        return change_size(first - cbegin(), [&](auto& storage, auto place) {
            return storage.erase(place, place + count);
        });
    }
"""),
    "@USES@": ("", r"""
// An index of a window goes by the window's length. A place that the parent has lost lies
// outside the parent, and the stop names the index and the size there.
template <typename V>
int64_t _pf_slice_length(const V& value) { return (int64_t)value.size(); }
template <typename T, typename A>
int64_t _pf_slice_length(const _PFSliceArray<T, A>& value) { return (int64_t)value.length(); }
template <typename V>
bool _pf_slice_outside(const V&, int64_t&, int64_t index, int64_t& count) {
    return index < 0 || index >= count;
}
template <typename T, typename A>
bool _pf_slice_outside(const _PFSliceArray<T, A>& value, int64_t& named, int64_t index, int64_t& count) {
    if (index < 0 || index >= count) return true;
    if (index < (int64_t)value.size()) return false;
    named = (int64_t)value.offset() + index;
    count = (int64_t)value.held();
    return true;
}
// How many elements lie where one more of this array comes to lie.
template <typename T, typename A>
size_t _pf_slice_held(const _PFSliceArray<T, A>& value) { return value.held(); }
template <typename T, typename A>
size_t _pf_slice_held(const std::vector<T, A>& value) { return value.size(); }
"""),
    "@ROOM@": ("left.size(), right.size()", "_pf_slice_held(left), right.size()"),
    "@FIRST@": ("state().offset", "first()"),
    "@FIRST_READ@": ("data.offset", "first()"),
    "@LAST@": ("size() - 1", "last_place()"),
}

# The same for such a script whose varip can hold an array. Before a bar is calculated
# again, only an array that has a name takes its elements along (_PFArrayBar::again), and
# what goes back can be a window on them. The elements that a varip array had when the bar
# opened stay where they are, so a varip window of it stays with it. Those that it was given
# on this bar it takes along, and the window follows, also one without a name.
_VARIP_PARTS = {
    "@NAMED_PARENT@": ("", "        named();\n"),
    "@NAMED_CHANGE@": ("", "        if (state().owner.use_count() > 1) named();\n"),
    "@KEPT_NAMES@": ("    using Names = std::vector<Shared>;\n", r"""    // Beside the names: where the varip arrays had their elements when the bar opened. No array
    // that goes back has those. A window that goes back can lie on them, and then it shows them
    // as they are.
    struct Names : std::vector<Shared> { std::vector<std::weak_ptr<void>> varips; };
    template <typename... V>
    static std::vector<std::weak_ptr<void>> places(const V&... varip) {
        std::vector<std::weak_ptr<void>> found;
        (add_place(found, varip, 0), ...);
        return found;
    }
    // As long as it lives, the script goes back to the bar's opening.
    struct Return {
        Copies varips;
        explicit Return(const Names& kept) {
            for (const auto& place : kept.varips)
                if (const auto elements = place.lock()) varips.emplace(elements, elements);
            running_return() = this;
        }
        ~Return() { running_return() = nullptr; }
        Return(const Return&) = delete;
        Return& operator=(const Return&) = delete;
    };
    static bool stays(const std::shared_ptr<void>& elements) {
        return running_return() && running_return()->varips.count(elements) != 0;
    }
    static const Return*& running_return() {
        static thread_local const Return* back = nullptr;
        return back;
    }
    template <typename V>
    static auto add_place(std::vector<std::weak_ptr<void>>& found, const V& varip, int)
            -> decltype(varip.kept_place(), void()) {
        if (const auto place = varip.kept_place()) found.push_back(place);
    }
    template <typename V>
    static void add_place(std::vector<std::weak_ptr<void>>&, const V&, long) {}
    template <typename V>
    static auto follow(V& varip, const Copies& copies, int)
            -> decltype(varip.follow(copies), void()) {
        varip.follow(copies);
    }
    template <typename V>
    static void follow(V&, const Copies&, long) {}
"""),
    "@AGAIN@": ("    static void again(Names& kept) {\n", """    template <typename... V>
    static void again(Names& kept, V&... varip) {
"""),
    "@KNOWN_PLACES@": ("        Copies copies;", "        Copies copies = running_return()->varips;"),
    "@FOLLOW@": ("", "        (follow(varip, copies, 0), ...);\n"),
    "@KEPT_PLACE@": ("", r"""    // Where an array that is no window has its elements.
    std::shared_ptr<void> kept_place() const {
        const auto& data = state();
        if (data.window) return nullptr;
        return data.owner;
    }
    // Show the copy that was made of these elements, if there is one.
    void follow(const _PFArrayBar::Copies& copies) {
        auto& owner = state().owner;
        const auto copy = copies.find(owner);
        if (copy != copies.end()) owner = std::static_pointer_cast<storage_type>(copy->second);
    }
"""),
}


ARRAY_SLICE_CPP = r"""@BAR@
// An array returned by concat has the same identity as the first array.
@WINDOWS@template <typename T, typename Allocator = std::allocator<T>>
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
@OUTER@@NAMES@        PF_SAVED_INSIDE(State) {
            visit(self.owner);
            visit(self.offset);
            visit(self.length);
            visit(self.window);
@SAVED_OUTER@@SAVED_NAMES@        }
    };
    struct Binding {
        State data;
        std::shared_ptr<State> identity;
    };

private:
    @HELD@State local_{std::make_shared<storage_type>()};
    @HELD@std::shared_ptr<State> identity_;
    PF_SAVED_INSIDE(_PFSliceArray) {
        visit(self.local_);
        visit(self.identity_);
    }
@STATE@
    void ensure_owner() {
        auto& data = state();
        if (!data.owner) data.owner = std::make_shared<storage_type>();
    }
@RESIZE@    explicit _PFSliceArray(State data) : local_(std::move(data)) {}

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
    // The keys and the values of a map come as a sequence that reads its store.
    template <typename S, std::enable_if_t<std::conjunction_v<
        std::negation<std::is_same<S, _PFSliceArray>>,
        std::is_convertible<const S&, storage_type>>, int> = 0>
    _PFSliceArray(const S& sequence)
        : _PFSliceArray(static_cast<storage_type>(sequence)) {}
    _PFSliceArray(const _PFSliceArray& value)
        : local_(@SHARED@ ? State{} : value.state().window ? value.state()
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

@SIZE@    bool empty() const { return size() == 0; }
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
    reference back() { return (*this)[@LAST@]; }
    const_reference back() const { return (*this)[@LAST@]; }
    iterator begin() { ensure_owner(); return state().owner->begin() + @FIRST@; }
    iterator end() { return begin() + size(); }
    const_iterator begin() const { return cbegin(); }
    const_iterator end() const { return cend(); }
    const_iterator cbegin() const {
        // A moved-from array is an empty, usable value.
        static const storage_type empty;
        const auto& data = state();
        return data.owner ? data.owner->cbegin() + @FIRST_READ@ : empty.cbegin();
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
        return @FIRST@ ? pointer + @FIRST@ : pointer;
    }
    template <typename U = T, std::enable_if_t<!std::is_same_v<U, bool>, int> = 0>
    const U* data() const {
        if (!state().owner) return nullptr;
        const auto* pointer = state().owner->data();
        return @FIRST@ ? pointer + @FIRST@ : pointer;
    }

    _PFSliceArray window(size_type first, size_type last) const {
@NAMED_PARENT@@CUT@    }
    _PFSliceArray detached_copy() const { return _PFSliceArray(cbegin(), cend()); }
    void share_identity() {
        if (@UNSHARED@) identity_ = std::make_shared<State>(std::move(local_));
    }
@KEPT_PLACE@    Binding binding() const { return Binding{state(), identity_}; }
    void rebind(const Binding& binding) {
@REBIND@    }

    void reserve(size_type count) {
        ensure_owner();
        // Reserve changes no elements or size. Windows never retain iterators.
        if (!state().window) state().owner->reserve(count);
    }
    void shrink_to_fit() { if (state().owner) state().owner->shrink_to_fit(); }
@METHODS@    template <typename I>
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
@USES@
template <typename Result, typename T, typename A>
Result _pf_slice_view(const _PFSliceArray<T, A>& source, size_t first, size_t last) {
    return source.window(first, last);
}
template <typename Result, typename S>
Result _pf_slice_view(const S& source, size_t first, size_t last) {
    // Runtime-produced arrays (matrix rows, map keys, lower-TF results) are values.
    return Result(source).window(first, last);
}
template <typename T, typename A>
_PFSliceArray<T, A> _pf_slice_copy(const _PFSliceArray<T, A>& source) {
    return source.detached_copy();
}
template <typename S>
_PFSliceArray<typename S::value_type> _pf_slice_copy(const S& source) {
    return _PFSliceArray<typename S::value_type>(source);
}

template <typename T, typename A, typename R>
void _pf_insert_concat_range(_PFSliceArray<T, A>& left, const R& right, size_t most) {
    // The range insert snapshots its source before changing storage.
    left.insert(left.end(), ::_PFListRoom(@ROOM@, most) = right.begin(), right.end());
    left.share_identity();
}

template <typename T, typename A, typename R>
void _pf_insert_concat_range(std::vector<T, A>& left, const R& right, size_t most) {
    const std::vector<typename R::value_type> values(::_PFListRoom(@ROOM@, most) = right.begin(), right.end());
    left.insert(left.end(), values.begin(), values.end());
}

template <typename L, typename Source>
decltype(auto) _pf_concat_arrays(L&& left, Source source, size_t most) {
    const auto& right = source();
    _pf_insert_concat_range(left, right, most);
    if constexpr (std::is_lvalue_reference_v<L>) return (left);
    else return std::decay_t<L>(std::move(left));
}
@OWN@"""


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
