"""Free the objects of a script's own types when nothing can reach them any more.

An object is a number into the store of its type (codegen/base.py). A collection
starts from every member the class keeps, follows the fields of each object it
meets, and empties the slots it did not come by. It runs before a calculation
starts, and never while a checkpoint can still be gone back to, so neither a
local nor a checkpoint holds a number that it frees.

A request whose lines run on its own bars has objects of its own
(codegen/requested_run.py). It frees them the same way as its next bar opens,
while its members and its stores stand in the place of the chart's.

Which holders a script has is read from the C++ types of its members and of its
objects' fields. A type that names an object in a form that is not listed here
gives the script no collection: its program loses every line between the marks,
and its objects stay until the run ends.
"""

from __future__ import annotations

import re


# The lines around everything a program says about the memory of its objects.
OBJECT_MEMORY_BEGIN = "// object memory: begin"
OBJECT_MEMORY_END = "// object memory: end"
_BLOCK = re.compile(
    rf"^ *{re.escape(OBJECT_MEMORY_BEGIN)}\n.*?^ *{re.escape(OBJECT_MEMORY_END)}\n",
    re.MULTILINE | re.DOTALL)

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
    # The list of a copied object (codegen/retained_alias.py). When a calculation
    # starts, each object has its own again.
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
    # A number or a text in a tuple holds no object. Any other part needs a form.
    "std::tuple": """\
template <typename... _PFParts>
struct @REACH@<std::tuple<_PFParts...>> {
    template <typename _PFPart>
    static void walk_part(const _PFPart& part, GeneratedStrategy& script) {
        if constexpr (!std::is_arithmetic_v<_PFPart> && !std::is_same_v<_PFPart, std::string>)
            @REACH@<_PFPart>::walk(part, script);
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


def object_lines(*lines: str) -> list[str]:
    """``lines`` between the two marks, at the indentation of the first."""
    pad = lines[0][:len(lines[0]) - len(lines[0].lstrip())]
    return [pad + OBJECT_MEMORY_BEGIN, *lines, pad + OBJECT_MEMORY_END]


def requested_collector(sec_id: int) -> str:
    """The function that frees the objects of a request's own lines."""
    return f"_pf_requested_collect_{sec_id}_"


def without_object_memory(cpp: str) -> str:
    """The same program with nothing about the memory of its objects."""
    return _BLOCK.sub("", cpp)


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


def object_memory(cg, declarations: list[str]) -> str | None:
    """The C++ that frees a script's objects, to stand behind its class.

    None when a holder cannot be walked: the script then keeps every object.
    """
    stores = {name: cg._udt_arena_member_name(name) for name in cg._udt_defs}
    forms: set[str] = set()
    # The type of a member that is not known here has no form either.
    holders = {name: cpp for name, cpp in _member_types(cg, declarations).items()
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
    # Each collection, and the members it starts from.
    collections = {cg._object_collect_cpp_name: list(holders)}
    for sec_id, run in cg._requested_runs.items():
        if run.objects:
            collections[requested_collector(sec_id)] = [
                name for name in run.members if name in holders]

    reach = cg._object_walk_cpp_name
    undo = f"this->{cg._udt_undo_coordinator_member_name}"

    def every_store(call: str) -> str:
        return " + ".join(f"this->{store}.{call}()" for store in stores.values())

    def one_type(cpp: str, *statements: str) -> str:
        return (_ONE_TYPE_FORM.replace("@REACH@", reach).replace("@TYPE@", cpp)
                .replace("@BODY@", "\n        ".join(statements)))

    lines = [
        OBJECT_MEMORY_BEGIN,
        "// What a script can still reach. There is one form for each kind of holder",
        "// and none for any other type, so no holder is passed over.",
        "template <typename _PFValue>",
        f"struct {reach};",
    ]
    lines.extend(one_type(cg._udt_handle_cpp_type(name), f"script.{store}.reach(value);")
                 for name, store in stores.items())
    lines.extend(
        text.replace("@REACH@", reach).replace("@UNDO@", cg._udt_undo_coordinator_member_name)
        for name, text in _FORMS.items() if name in forms)
    for name, held in fields.items():
        record = cg._udt_record_cpp_type(name)
        lines.append(one_type(record, *(
            f"{reach}<decltype({record}::{field})>::walk(value.{field}, script);"
            for field, _ in held)))
    for function, members in collections.items():
        lines.extend([
            f"inline void GeneratedStrategy::{function}() {{",
            f"    if (!{undo}.collection_due({every_store('used')})) return;",
            *(f"    {reach}<decltype(GeneratedStrategy::{name})>::walk(this->{name}, *this);"
              for name in members),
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
        lines.extend([
            f"    {undo}.collected({every_store('free_unreached')});",
            "}",
        ])
    lines.append(OBJECT_MEMORY_END)
    return "\n".join(lines)
