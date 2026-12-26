"""Free the objects of a script's own types when nothing can reach them any more.

An object is a number into the store of its type (codegen/base.py). A collection
starts from every member the class keeps, follows the fields of each object it
meets, and empties the slots it did not come by. It runs at two times:

* before a calculation starts, and never while a checkpoint can still be gone back
  to, so neither a local nor a checkpoint holds a number that it frees;
* inside a calculation, where a loop that makes objects begins a pass
  (codegen/object_places.py). It then starts from the names of the running function
  as well, and every object that is older than this function stays: the functions
  above it can hold any of these, and so can a checkpoint.

A request whose lines run on its own bars has objects of its own
(codegen/requested_run.py). While they run, its members and its stores stand in the
place of the chart's, with all that these know of a collection. So it frees its
objects the same way: as its next bar opens, and in the loops of its lines.

Which holders a script has is read from the C++ types of its members and of its
objects' fields. A type that names an object in a form that is not listed here
gives the script no collection: its program loses every line between the marks,
and its objects stay until the run ends. A name of a running function with such a
type only leaves out the collections of its loops.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import NamedTuple


# The lines around everything a program says about the memory of its objects.
OBJECT_MEMORY_BEGIN = "// object memory: begin"
OBJECT_MEMORY_END = "// object memory: end"
# Where the C++ of this module goes once the whole program is written.
OBJECT_MEMORY_PLACE = f"{OBJECT_MEMORY_BEGIN}\n{OBJECT_MEMORY_END}"
_BLOCK = re.compile(
    rf"^ *{re.escape(OBJECT_MEMORY_BEGIN)}\n.*?^ *{re.escape(OBJECT_MEMORY_END)}\n",
    re.MULTILINE | re.DOTALL)
# A loop through a list without a name, once a collection has given it one.
NAMED_RANGE = "if (auto&& {name} = {value}; true) for ({item} : {name}) {{"
_NAMED_RANGE = re.compile(
    r"\bif \(auto&& (_pf_range_\w+) = (.*); true\) for \((.*) : \1\) \{$", re.MULTILINE)

_OBJECT = "::pfudt::"
_HANDLE = re.compile(re.escape(_OBJECT) + r"pf_safe_\w+")
_TYPE_OF = re.compile(r"decltype\((?:GeneratedStrategy::)?(\w+)\)")
_PLAIN = frozenset({"double", "int", "int64_t", "bool", "std::string"})

# One form for each kind of holder, named as the emitter spells its type. A form
# that passes many places says how many: they set when the next collection runs.
_FORMS = {
    "std::vector": """\
template <typename _PFElement, typename _PFAllocator>
struct @REACH@<std::vector<_PFElement, _PFAllocator>> {
    static void walk(const std::vector<_PFElement, _PFAllocator>& value, GeneratedStrategy& script) {
        script.@UNDO@.visited(value.size());
        for (const auto& element : value) @REACH@<_PFElement>::walk(element, script);
    }
};""",
    # Every kept slot of a history keeps its object.
    "Series": """\
template <typename _PFElement>
struct @REACH@<Series<_PFElement>> {
    static void walk(const Series<_PFElement>& value, GeneratedStrategy& script) {
        script.@UNDO@.visited(static_cast<std::size_t>(value.size()));
        for (int index = 0; index < value.size(); ++index) {
            const _PFElement element = value[index];
            @REACH@<_PFElement>::walk(element, script);
        }
    }
};""",
    # A map stands in the engine's store. To find it, or to read one of its values,
    # takes as long as dozens of elements of a list, so each counts as 16 places.
    "PineMap": """\
template <typename _PFKey, typename _PFElement>
struct @REACH@<PineMap<_PFKey, _PFElement>> {
    static void walk(const PineMap<_PFKey, _PFElement>& value, GeneratedStrategy& script) {
        if (value.is_na()) return;
        script.@UNDO@.visited(16);
        value.visit_values([&](std::size_t, const _PFElement& element) {
            script.@UNDO@.visited(16);
            @REACH@<_PFElement>::walk(element, script);
        });
    }
};""",
    "PineGenericMatrix": """\
template <typename _PFElement>
struct @REACH@<PineGenericMatrix<_PFElement>> {
    static void walk(const PineGenericMatrix<_PFElement>& value, GeneratedStrategy& script) {
        if (value.is_na()) return;
        script.@UNDO@.visited(static_cast<std::size_t>(value.rows())
                              * static_cast<std::size_t>(value.columns()));
        for (int row = 0; row < value.rows(); ++row) {
            for (int column = 0; column < value.columns(); ++column)
                @REACH@<_PFElement>::walk(value.get(row, column), script);
        }
    }
};""",
    "_PFArrayField": """\
template <typename _PFElement>
struct @REACH@<_PFArrayField<_PFElement>> {
    static void walk(const _PFArrayField<_PFElement>& value, GeneratedStrategy& script) {
        if (!value.is_na()) @REACH@<std::vector<_PFElement>>::walk(*value, script);
    }
};""",
    # The list of a copied object (codegen/retained_alias.py). It can be the one of
    # its original. When a calculation starts, each object has its own again.
    "_PFRetainedArrayField": """\
template <typename _PFElement>
struct @REACH@<_PFRetainedArrayField<_PFElement>> {
    static void walk(const _PFRetainedArrayField<_PFElement>& value, GeneratedStrategy& script) {
        if (!value.is_na()) @REACH@<std::vector<_PFElement>>::walk(*value, script);
    }
};""",
    # It only points at lists that such fields hold.
    "_PFRetainedArrayManager": """\
template <typename _PFElement>
struct @REACH@<_PFRetainedArrayManager<_PFElement>> {
    static void walk(const _PFRetainedArrayManager<_PFElement>&, GeneratedStrategy&) {}
};""",
    "_PFArrayHistoryValue": """\
template <typename _PFElement>
struct @REACH@<_PFArrayHistoryValue<_PFElement>> {
    static void walk(const _PFArrayHistoryValue<_PFElement>& value, GeneratedStrategy& script) {
        if (!value.is_na()) @REACH@<_PFElement>::walk(value.get(), script);
    }
};""",
    "_PFCollectionHistory": """\
template <typename _PFElement>
struct @REACH@<_PFCollectionHistory<_PFElement>> {
    static void walk(const _PFCollectionHistory<_PFElement>& value, GeneratedStrategy& script) {
        @REACH@<Series<std::shared_ptr<const _PFElement>>>::walk(value.kept(), script);
    }
};""",
    "_PFLocalArrayHistory": """\
template <typename _PFElement>
struct @REACH@<_PFLocalArrayHistory<_PFElement>> {
    static void walk(const _PFLocalArrayHistory<_PFElement>& value, GeneratedStrategy& script) {
        @REACH@<_PFCollectionHistory<_PFElement>>::walk(value, script);
    }
};""",
    "std::shared_ptr": """\
template <typename _PFElement>
struct @REACH@<std::shared_ptr<const _PFElement>> {
    static void walk(const std::shared_ptr<const _PFElement>& value, GeneratedStrategy& script) {
        if (value) @REACH@<_PFElement>::walk(*value, script);
    }
};""",
    "std::optional": """\
template <typename _PFElement>
struct @REACH@<std::optional<_PFElement>> {
    static void walk(const std::optional<_PFElement>& value, GeneratedStrategy& script) {
        if (value) @REACH@<_PFElement>::walk(*value, script);
    }
};""",
    # A part that can hold no object is passed over. Any other part needs a form.
    "std::tuple": """\
template <typename... _PFParts>
struct @REACH@<std::tuple<_PFParts...>> {
    template <typename _PFPart>
    static void walk_part(const _PFPart& part, GeneratedStrategy& script) {
        if constexpr (_PFHolds<_PFPart>::objects) @REACH@<_PFPart>::walk(part, script);
    }
    static void walk(const std::tuple<_PFParts...>& value, GeneratedStrategy& script) {
        std::apply([&](const auto&... parts) { (walk_part(parts, script), ...); }, value);
    }
};""",
}
# The forms that the text of a form names.
_NEEDS = {
    "_PFArrayField": ("std::vector",),
    "_PFRetainedArrayField": ("std::vector",),
    "_PFCollectionHistory": ("Series", "std::shared_ptr"),
    "_PFLocalArrayHistory": ("_PFCollectionHistory", "Series", "std::shared_ptr"),
}
# An object goes to the store of its type, a record to its fields that hold one.
_ONE_TYPE_FORM = """\
template <>
struct @REACH@<@TYPE@> {
    static void walk(const @TYPE@& value, GeneratedStrategy& script) {
        @BODY@
    }
};"""
# The names of a running function can have any type. A type holds objects when one
# of its parts does. It is known when a form walks it and each of these parts.
_HOLDS = """\
template <typename _PFValue, typename = void>
struct _PFHolds {
    static constexpr bool objects = false;
    static constexpr bool known = true;
};
template <typename _PFValue>
struct _PFHolds<_PFValue, std::void_t<decltype(_PFValue::__pf_id)>> {
    static constexpr bool objects = true;
    static constexpr bool known = true;
};
template <typename _PFValue>
struct _PFHolds<_PFValue*, void> {
    static constexpr bool objects = _PFHolds<std::remove_const_t<_PFValue>>::objects;
    static constexpr bool known = !objects;
};
template <typename _PFValue>
struct _PFHolds<_PFValue&, void> {
    static constexpr bool objects = _PFHolds<std::remove_const_t<_PFValue>>::objects;
    static constexpr bool known = !objects;
};
template <template <typename, std::size_t> class _PFHolder, typename _PFPart, std::size_t _PFSize>
struct _PFHolds<_PFHolder<_PFPart, _PFSize>, void> {
    static constexpr bool objects = _PFHolds<std::remove_const_t<_PFPart>>::objects;
    static constexpr bool known = !objects;
};
template <typename _PFValue>
struct _PFHolds<std::allocator<_PFValue>, void> : _PFHolds<void> {};
template <template <typename...> class _PFHolder, typename... _PFParts>
struct _PFHolds<_PFHolder<_PFParts...>, void> {
    template <typename _PFForm, typename = decltype(sizeof(_PFForm))>
    static std::true_type listed(int);
    template <typename _PFForm>
    static std::false_type listed(long);
    static constexpr bool objects = (_PFHolds<std::remove_const_t<_PFParts>>::objects || ...);
    static constexpr bool known = !objects
        || (decltype(listed<@REACH@<_PFHolder<_PFParts...>>>(0))::value
            && (_PFHolds<std::remove_const_t<_PFParts>>::known && ...));
};"""
# Between two calculations no name of a function is alive.
_BETWEEN = """\
inline void GeneratedStrategy::@COLLECT@() {
    auto& look = this->@UNDO@.between;
    if (!this->@UNDO@.due(look) || !this->@WEIGH@(look)) return;
    @START@
    this->@SWEEP@(look);
}"""
# A collection inside a calculation. A name that refers to a place gives its address,
# and the object that the place belongs to stays.
_INSIDE = """\
template <typename... _PFNames>
void GeneratedStrategy::@INSIDE@(@LOOK@& look, const _PFNames&... names) {
    // A name that holds objects in no listed form keeps all of them.
    if constexpr ((_PFHolds<_PFNames>::known && ...)) {
        if (!this->@WEIGH@(look)) return;
        [[maybe_unused]] const auto reach = [&](const auto& name) {
            using _PFName = std::decay_t<decltype(name)>;
            if constexpr (std::is_same_v<_PFName, const void*>)
                static_cast<void>(@OWNER@);
            else if constexpr (_PFHolds<_PFName>::objects)
                @REACH@<_PFName>::walk(name, *this);
        };
        (reach(names), ...);
        // The functions above this one can hold every object that is older than it.
        @OLDER@
        this->@MEMBERS@();
        this->@SWEEP@(look);
    }
}"""
# What the store of a type asks about one of its records (codegen/base.py).
_RECORD = """\
    // Whether nothing else holds a list, a map or a matrix of it.
    static bool alone([[maybe_unused]] const @TYPE@& value) {
        return @ALONE@;
    }
    // Whether ``place`` is a list that a field holds outside the record.
    static bool lends([[maybe_unused]] const @TYPE@& value,
                      [[maybe_unused]] const void* place) {
        return @LENDS@;
    }"""
_RECORD_NUMBERS = """\
    static std::size_t numbers(const @TYPE@& value) {
        return @NUMBERS@;
    }"""


class MemoryNames(NamedTuple):
    """What the lines of a finished program are named that free its objects."""

    weigh: str = "_pf_weigh_objects_"
    members: str = "_pf_reach_members_"
    sweep: str = "_pf_free_unreached_"
    inside: str = "_pf_free_inside_"
    look: str = "_pf_objects"
    range: str = "_pf_range_"
    hidden: str = "_pf_hidden_"

    @classmethod
    def unused(cls, cpp: str) -> "MemoryNames":
        """The names above, each made longer until ``cpp`` does not hold it."""
        names = []
        for name in cls():
            while name in cpp:
                name += "_"
            names.append(name)
        return cls(*names)


def object_lines(*lines: str) -> list[str]:
    """``lines`` between the two marks, at the indentation of the first."""
    pad = lines[0][:len(lines[0]) - len(lines[0].lstrip())]
    return [pad + OBJECT_MEMORY_BEGIN, *lines, pad + OBJECT_MEMORY_END]


def requested_collector(sec_id: int) -> str:
    """The function that frees the objects of a request's own lines."""
    return f"_pf_requested_collect_{sec_id}_"


def without_object_memory(cpp: str) -> str:
    """The same program with nothing about the memory of its objects."""
    return _NAMED_RANGE.sub(r"for (\3 : \2) {", _BLOCK.sub("", cpp))


def _numbers(cg, type_name: str) -> list[str]:
    """How many numbers stand in each list of a record, as C++ on ``value``.

    Eight letters of a text count as one number. A list that several objects hold
    counts for each of them in parts. The engine keeps maps and matrices, and moves
    large ones to files, so they do not count here."""
    part_of = f"{cg._udt_undo_coordinator_cpp_name}::part_of"
    found = []
    for name, cpp in cg._udt_record_fields[type_name]:
        field, holder = f"value.{name}", cpp.partition("<")[0]
        if holder == "std::vector":
            found.append(f"{field}.size()")
        elif holder == "std::string":
            found.append(f"{field}.size() / 8")
        elif holder == "_PFArrayHistoryValue":
            found.append(f"({field}.is_na() ? 0 : {field}.get().size())")
        elif holder == "_PFArrayField":
            found.append(f"{part_of}({field}.owned())")
        elif holder == cg._retained_alias_plan.cpp_name:
            found.append(f"({field}.is_na() ? 0 : {part_of}({field}.binding()->owned))")
    return found


def record_lines(cg, type_name: str) -> list[str]:
    """``_RECORD`` for one type of the script."""
    retained = cg._retained_alias_plan.cpp_name
    # With windows, another list can read what stands in any list of a record. Only
    # the engine knows who else holds a map or a matrix.
    unsure = {"PineMap", "PineMatrix", "PineGenericMatrix"}
    if cg._uses_array_slice_views:
        unsure |= {"std::vector", "_PFArrayHistoryValue", "_PFArrayField", retained}
    alone, lends = [], []
    for name, cpp in cg._udt_record_fields[type_name]:
        field, holder = f"value.{name}", cpp.partition("<")[0]
        if holder in ("_PFArrayField", retained):
            lends.append(f"(!{field}.is_na() && &*{field} == place)")
        elif holder == "_PFArrayHistoryValue":
            lends.append(f"(!{field}.is_na() && &{field}.get() == place)")
        if holder in unsure:
            alone.append("false")
        elif holder == "_PFArrayField":
            alone.append(f"{field}.owned().use_count() <= 1")
        elif holder == retained:
            alone.append(f"({field}.is_na() || ({field}.binding().use_count() == 1"
                         f" && {field}.binding()->owned.use_count() <= 1))")
    text = (_RECORD
            .replace("@ALONE@", "false" if "false" in alone else " && ".join(alone) or "true")
            .replace("@LENDS@", " || ".join(lends) or "false"))
    if numbers := _numbers(cg, type_name):
        text += "\n" + _RECORD_NUMBERS.replace("@NUMBERS@", " + ".join(numbers))
    return object_lines(text.replace("@TYPE@", cg._udt_record_cpp_type(type_name)))


def _arguments(text: str) -> list[str]:
    """The arguments of one template, split at its own commas."""
    parts, depth, start = [], 0, 0
    for index, char in enumerate(text):
        depth += {"<": 1, ">": -1}.get(char, 0)
        if char == "," and depth == 0:
            parts.append(text[start:index].strip())
            start = index + 1
    return [*parts, text[start:].strip()]


def _can_walk(cpp: str, forms: set[str]) -> bool:
    """Whether every object in ``cpp`` stands in a listed form; notes the forms."""
    if _HANDLE.fullmatch(cpp):
        return True
    name, _, inner = cpp.partition("<")
    if name not in _FORMS or not inner.endswith(">"):
        return False
    forms.update((name, *_NEEDS.get(name, ())))
    parts = _arguments(inner[:-1])
    if name == "std::tuple":
        return all(part in _PLAIN or _can_walk(part, forms) for part in parts)
    if name == "PineMap":
        return (len(parts) == 2 and _OBJECT not in parts[0]
                and _can_walk(parts[1], forms))
    if name == "std::shared_ptr":
        return parts[0].startswith("const ") and _can_walk(parts[0][len("const "):], forms)
    return len(parts) == 1 and _can_walk(parts[0], forms)


def _member_types(cg, declarations: list[str]) -> dict[str, str]:
    """The C++ type of each member, with the type of another member written out."""
    types: dict[str, str] = {}
    for line in declarations:
        name = cg._script_state_member_name(line)
        if name is None:
            continue
        declared = re.match(rf"\s*(.*?)\s*(?<!\w){re.escape(name)}\s*[=({{;]", line)
        # A line that cannot be read may hold an object, in no listed form.
        types[name] = _OBJECT if declared is None else _TYPE_OF.sub(
            lambda other: types.get(other[1], other[0]), declared[1])
    return types


def _for_each_object(cpp: str, value: str, statement: str) -> list[str]:
    """The C++ that runs ``statement`` for each ``_pf_item`` of a collection."""
    if cpp.startswith("PineMap<"):
        loop = [
            f"    {value}.visit_values([&](std::size_t, const auto& _pf_item) {{",
            f"        {statement}",
            "    });",
        ]
    elif cpp.startswith("PineGenericMatrix<"):
        loop = [
            f"    for (int _pf_row = 0; _pf_row < {value}.rows(); ++_pf_row) {{",
            f"        for (int _pf_column = 0; _pf_column < {value}.columns(); ++_pf_column) {{",
            f"            const auto _pf_item = {value}.get(_pf_row, _pf_column);",
            f"            {statement}",
            "        }",
            "    }",
        ]
    elif cpp.startswith("std::vector<"):
        return [f"for (const auto& _pf_item : {value}) {statement}"]
    else:
        # A list that can be na, or one that an object's field may share.
        items = f"{value}.get()" if cpp.startswith("_PFArrayHistoryValue<") else f"*{value}"
        loop = [f"    for (const auto& _pf_item : {items}) {statement}"]
    return [f"if (!{value}.is_na()) {{", *loop, "}"]


def varip_object_marks(cg, declarations: list[str]) -> list[str]:
    """The C++ that names the objects which stay when a calculation is taken back.

    An object in a ``varip`` array, map or matrix stays as the calculation left
    it, with the lists in its fields. Only a ``var`` or ``varip`` variable that
    holds the object itself takes it back all the same; a ``var`` collection or a
    field of another object does not. What they hold at the end of the calculation
    decides, so this stands before everything that goes back.
    """
    persistent = {name: decl.is_varip for _, decl, names in cg._persistent_storages()
                  for name in names}
    stores = {handle: cg._udt_arena_member_name(name)
              for handle, name in cg._udt_names_by_cpp_type.items()}
    stay: list[str] = []
    go_back: list[str] = []
    for name, cpp in _member_types(cg, declarations).items():
        handle = _HANDLE.search(cpp) if name in persistent else None
        if handle is None:
            continue
        value = f"this->{name}"
        mark = f"this->{stores[handle[0]]}.mark_stays"
        if cpp.startswith(_OBJECT):
            go_back.append(f"{mark}({value}, false);")
        elif cpp.startswith("Series<"):
            # The object it holds now, not one of an earlier bar.
            go_back.append(f"if ({value}.size()) {mark}({value}[0], false);")
        elif persistent[name]:
            stay.extend(_for_each_object(cpp, value, f"{mark}(_pf_item, true);"))
    if not stay:
        return []
    return [
        f"        if (!this->{cg._udt_undo_coordinator_member_name}.empty()) {{",
        *(f"            {line}" for line in (*stay, *go_back)),
        "        }",
    ]


@dataclass
class ObjectHolders:
    """What the class keeps that can hold an object. Each has a listed form."""

    types: dict[str, str]                     # each member of the class and its type
    stores: dict[str, str]                    # a type of the script and its store
    members: list[str]                        # the members that hold objects
    fields: dict[str, list[tuple[str, str]]]  # the same for the fields of a type
    forms: set[str]
    requested: dict[int, list[str]]           # the members of a request with own objects


def object_holders(cg, declarations: list[str]) -> ObjectHolders | None:
    """None when a holder cannot be walked: the script then keeps every object."""
    types = _member_types(cg, declarations)
    # The arrays that the functions of a request keep are declared apart from these.
    types.update((name, f"std::optional<{cpp}>") for arrays in cg._security_array_vars.values()
                 for name, (cpp, _varip) in arrays.items())
    stores = {name: cg._udt_arena_member_name(name) for name in cg._udt_defs}
    forms: set[str] = set()
    # The type of a member that is not known here has no form either.
    holders = {name: cpp for name, cpp in types.items()
               if name not in stores.values() and (_OBJECT in cpp or "decltype(" in cpp)}
    fields = {name: held for name in stores
              if (held := [(field, cpp) for field, cpp in cg._udt_record_fields[name]
                           if _OBJECT in cpp])}
    if not all(_can_walk(cpp, forms) for cpp in (
            *holders.values(), *(cpp for held in fields.values() for _, cpp in held))):
        return None
    # The engine keeps the copies of a request whose timeframe only the run
    # knows, so the class does not reach what they hold.
    if any(item.get("runtime_context") and not holders.keys().isdisjoint(
               cg._runtime_security_member_names(item["sec_id"]))
           for item in cg._security_calls):
        return None
    requested = {sec_id: [name for name in run.members if name in holders]
                 for sec_id, run in cg._requested_runs.items() if run.objects}
    return ObjectHolders(types, stores, list(holders), fields, forms, requested)


def weighed_stores(cg, holders: ObjectHolders) -> list[str]:
    """The stores of the types with a list or a text."""
    return [store for name, store in holders.stores.items() if _numbers(cg, name)]


def collection_declarations(cg, names: MemoryNames, inside: bool) -> str:
    """What the class says of the functions of ``collection_cpp``. A request
    declares its own (codegen/requested_run.py)."""
    look = f"{cg._udt_undo_coordinator_cpp_name}::Look"
    lines = [
        f"    void {cg._object_collect_cpp_name}();",
        f"    bool {names.weigh}({look}& look) const;",
        f"    void {names.members}();",
        f"    void {names.sweep}({look}& look);",
    ]
    if inside:
        lines.extend([
            "    template <typename... _PFNames>",
            f"    [[gnu::noinline, gnu::cold]] void {names.inside}(",
            f"        {look}& look, const _PFNames&... names);",
        ])
    return "\n".join(lines)


def collection_cpp(cg, holders: ObjectHolders, names: MemoryNames, program: str) -> str:
    """The C++ that frees a script's objects, to stand behind its class.

    ``program`` is the text whose names a collection inside a calculation is told,
    or nothing when there is none."""
    stores, fields = holders.stores, holders.fields
    reach = cg._object_walk_cpp_name
    look = f"{cg._udt_undo_coordinator_cpp_name}::Look"
    undo = f"this->{cg._udt_undo_coordinator_member_name}"
    marks = {
        "@REACH@": reach, "@LOOK@": look,
        "@UNDO@": cg._udt_undo_coordinator_member_name,
        "@INSIDE@": names.inside, "@WEIGH@": names.weigh, "@MEMBERS@": names.members,
        "@SWEEP@": names.sweep,
    }
    forms = set(holders.forms)
    for name in _FORMS:
        if re.search(rf"(?<![\w:]){re.escape(name)}<", program):
            forms.update((name, *_NEEDS.get(name, ())))

    def each(members, call: str) -> str:
        return " + ".join(f"this->{member}.{call}" for member in members) or "0"

    def named(text: str) -> str:
        for mark, name in marks.items():
            text = text.replace(mark, name)
        return text

    def one_type(cpp: str, *statements: str) -> str:
        return (named(_ONE_TYPE_FORM).replace("@TYPE@", cpp)
                .replace("@BODY@", "\n        ".join(statements)))

    def walks(members) -> list[str]:
        return [f"    {reach}<decltype(GeneratedStrategy::{name})>::walk(this->{name}, *this);"
                for name in members]

    lines = [
        OBJECT_MEMORY_BEGIN,
        "// What a script can still reach. There is one form for each kind of holder",
        "// and none for any other type, so no holder is passed over.",
        "template <typename _PFValue>",
        f"struct {reach};",
        named(_HOLDS),
    ]
    lines.extend(one_type(cg._udt_handle_cpp_type(name), f"script.{store}.reach(value);")
                 for name, store in stores.items())
    lines.extend(named(text) for name, text in _FORMS.items() if name in forms)
    for name, held in fields.items():
        record = cg._udt_record_cpp_type(name)
        lines.append(one_type(record, *(
            f"{reach}<decltype({record}::{field})>::walk(value.{field}, script);"
            for field, _ in held)))
    lines.extend([
        f"inline bool GeneratedStrategy::{names.weigh}({look}& look) const {{",
        f"    return {undo}.enough(look, {each(stores.values(), 'used_after(look.seen)')},",
        f"        {each(weighed_stores(cg, holders), 'numbers_after(look.seen)')});",
        "}",
        "// While the lines of a request run, a member that it has no copy of is the",
        "// chart's. Its objects stand in the chart's stores, so all that it can do here",
        "// is to keep one object more.",
        f"inline void GeneratedStrategy::{names.members}() {{",
        *walks(holders.members),
        "}",
        "// Free what was not reached.",
        f"inline void GeneratedStrategy::{names.sweep}({look}& look) {{",
    ])
    if fields:
        lines.extend([
            "    // An object keeps what its fields hold. Each one is looked into once,",
            "    // so objects that point at each other come to an end.",
            "    for (bool more = true; more;) {",
            "        more = false;",
        ])
        for name in fields:
            lines.extend([
                f"        while (const auto* record = this->{stores[name]}.next_reached()) {{",
                f"            {reach}<{cg._udt_record_cpp_type(name)}>::walk(*record, *this);",
                "            more = true;",
                "        }",
            ])
        lines.append("    }")
    plan = cg._retained_alias_plan
    lines.extend([
        f"    {undo}.collected(look, {each(stores.values(), 'free_unreached()')});",
        *(f"    this->{member}.forget_freed();"
          for member in (*plan.sources.values(), *plan.copies.values()) if plan.types),
        "}",
    ])
    between = {cg._object_collect_cpp_name: [f"    this->{names.members}();"]}
    between.update((requested_collector(sec_id), walks(members))
                   for sec_id, members in holders.requested.items())
    for function, start in between.items():
        lines.append(named(_BETWEEN).replace("@COLLECT@", function)
                     .replace("    @START@\n", "".join(f"{line}\n" for line in start)))
    if program:
        lines.append(
            named(_INSIDE)
            .replace("@OLDER@", "\n        ".join(
                f"this->{store}.reach_older(look.older);" for store in stores.values()))
            .replace("@OWNER@", " || ".join(
                f"this->{store}.reach_owner(look.older, name)" for store in stores.values())))
    lines.append(OBJECT_MEMORY_END)
    return "\n".join(lines)
