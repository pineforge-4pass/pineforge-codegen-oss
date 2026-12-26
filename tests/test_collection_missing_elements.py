"""A missing element occupies a slot, just like the value next to it."""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests._list_memory import without_list_memory
from tests._series_sma_oracle import per_bar_driver


ELEMENTS = [
    ("string", '"kept"'),
    ("color", "color.red"),
    ("Note", "Note.new(7)"),
    ("int", "7"),
    ("float", "7.5"),
    ("line", "line.new(0, 1.0, 1, 2.0)"),
    ("label", 'label.new(0, 1.0, "kept")'),
    ("box", "box.new(0, 2.0, 1, 1.0)"),
    ("linefill", "linefill.new(line.new(0, 1.0, 1, 2.0), line.new(0, 2.0, 1, 3.0), color.red)"),
    ("table", "table.new(position.top_right, 1, 1)"),
    ("polyline", "polyline.new(array.from(chart.point.from_index(0, 1.0), chart.point.from_index(1, 2.0)))"),
    ("chart.point", "chart.point.from_index(0, 1.0)"),
]


@pytest.mark.parametrize("kind, factory", ELEMENTS, ids=[kind for kind, _ in ELEMENTS])
def test_missing_collection_elements(kind, factory):
    # Putting na under a new key leaves the key present, the size one and
    # the value missing. Each pair of array writes keeps a neighbour to read.
    source = f"""//@version=6
strategy("Missing elements")
type Note
    int number
var map<string, {kind}> notes = map.new<string, {kind}>()
if bar_index == 0
    notes.put("first", na)
bool hasFirst = notes.contains("first")
bool oneKey = notes.size() == 1
bool missingFirst = na(notes.get("first"))
{kind} sample = {factory}
map.put(value=sample, id=notes, key="second")
bool mapPresent = not na(notes.get("second"))
map.put(notes, "second", na)
notes.put(value=na, key="third")
map.put(id=notes, key="fourth", value=na)
bool mapWrites = notes.size() == 4 and na(notes.get("second")) and na(notes.get("third")) and na(notes.get("fourth"))

array<{kind}> items = array.from(na, sample)
bool fromPair = items.size() == 2 and na(items.get(0)) and not na(items.get(1))
array.push(items, na)
items.push(value=sample)
bool pushed = items.size() == 4 and na(items.get(2)) and not na(items.get(3))
array.unshift(items, sample)
items.unshift(value=na)
bool front = items.size() == 6 and na(items.get(0)) and not na(items.get(1))
items.insert(0, sample)
array.insert(id=items, index=0, value=na)
bool inserted = items.size() == 8 and na(items.get(0)) and not na(items.get(1))
items.set(0, sample)
array.set(items, 1, na)
bool replaced = items.size() == 8 and not na(items.get(0)) and na(items.get(1))
array.fill(items, sample)
items.fill(value=na, index_from=0, index_to=1)
bool filled = items.size() == 8 and na(items.get(0)) and not na(items.get(1))
gaps = array.new<{kind}>(2, na)
more = array.new<{kind}>(initial_value=na, size=2)
kept = array.new<{kind}>(1, sample)
bool arrayStart = gaps.size() == 2 and na(gaps.get(1)) and na(more.get(0)) and not na(kept.get(0))

cells = matrix.new<{kind}>(1, 2, na)
other = matrix.new<{kind}>(initial_value=na, rows=1, columns=2)
full = matrix.new<{kind}>(1, 2, sample)
bool matrixStart = cells.rows() == 1 and cells.columns() == 2 and na(cells.get(0, 0)) and na(other.get(0, 1)) and not na(full.get(0, 0))
matrix.set(full, 0, 0, na)
cells.set(row=0, column=1, value=sample)
bool setPair = na(full.get(0, 0)) and not na(full.get(0, 1)) and not na(cells.get(0, 1))
full.fill(value=na)
matrix.fill(cells, sample)
bool filledCells = na(full.get(0, 1)) and not na(cells.get(0, 0))

if bar_index > 0
    array.indexof(items, na)
    items.includes(value=na)
    array.lastindexof(id=items, value=na)
    items.indexof(value=na)
    array.includes(items, na)
    items.lastindexof(na)
"""
    checks = [
        "hasFirst", "oneKey", "missingFirst", "mapPresent", "mapWrites", "fromPair",
        "pushed", "front", "inserted", "replaced", "filled", "arrayStart",
        "matrixStart", "setPair", "filledCells",
    ]
    # Searches for na above only need to compile. The fill kept the original
    # value everywhere except index 0, so its first and last positions are known.
    source += """bool found = array.includes(items, sample) and items.indexof(sample) == 1 and items.lastindexof(sample) == 7
"""
    checks.append("found")
    if kind == "chart.point":
        # A copy has the same coordinates but is a different point.
        source += """bool distinct = not items.includes(chart.point.copy(sample))
"""
        checks.append("distinct")
    if kind == "string":
        source += """notes.put("conditional", bar_index == 0 ? na : "kept")
bool selected = na(notes.get("conditional"))
"""
        checks.append("selected")
    if kind == "int":
        source += """items.set(0, nz(items.get(0), 9))
bool restored = items.get(0) == 9
"""
        checks.append("restored")
    output = run_emitted_tu(
        transpile(source), per_bar_driver(checks, closes=(2,)),
        opt="-O0", label=f"missing {kind} elements",
    )
    observed = dict(zip(checks, output.split(), strict=True))
    assert observed == dict.fromkeys(checks, "1")


def test_missing_string_map_key():
    source = """//@version=6
strategy("Missing text key")
notes = map.new<string, int>()
notes.put(na, 5)
notes.put("a", 7)
if bar_index == 0
    map.put(notes, na, 6)
else
    notes.put(value = 6, key = na)
sizeBefore = notes.size()
missingValue = notes.get(na)
hasKey = notes.contains(na)
otherValue = notes.get("a")
removedValue = notes.remove(na)
sizeAfter = notes.size()
"""
    checks = ("sizeBefore", "missingValue", "hasKey", "otherValue", "removedValue", "sizeAfter")
    output = run_emitted_tu(
        transpile(source), per_bar_driver(checks, closes=(2, 3)),
        opt="-O0", label="missing text key",
    )
    # Pine's put replaces the value at an existing key. TradingView keeps
    # the last value for repeated numeric na keys; we expect the same for
    # text keys. Both forms leave two keys, and removing na returns 6 and leaves "a".
    assert output.splitlines() == ["2 6 1 7 6 1"] * 2


def test_missing_integer_history_keeps_its_value_across_storage_widths():
    source = """//@version=6
strategy("Previous number")
numbers = map.new<string, int>()
items = array.new<int>()
cells = matrix.new<int>(1, 1, 7)
numbers.put("previous", bar_index[1])
items.push(bar_index[1])
matrix.set(cells, 0, 0, bar_index[1])
inMap = nz(numbers.get("previous"), 9)
inArray = nz(items.get(0), 9)
inMatrix = nz(cells.get(0, 0), 9)
"""
    output = run_emitted_tu(
        transpile(source), per_bar_driver(("inMap", "inArray", "inMatrix"), closes=(2, 3)),
        opt="-O0", label="previous integer in collections",
    )
    # The first bar has no predecessor. The second bar follows bar zero.
    assert output.splitlines() == ["9 9 9", "0 0 0"]


# The value slot in each ordinary string call, including the key before it
# in Pine's map.put and the index before it in insert and set.
@pytest.mark.parametrize("call, operation, slot", [
    ('notes.put("key", @)', ".put(", '}((@)); }((std::string("key")))'),
    ("items.push(@)", "items.push_back(", "items.push_back(@)"),
    ("items.unshift(@)", "items.insert(", "items.insert(items.begin(), @)"),
    ("items.insert(0, @)", "__pf_array.insert(", "}((@)); }((0)); }((items))"),
    ("items.set(0, @)", "]=__pf_array_value;", "}((@)); }((0)); }((items))"),
    ("items.fill(@)", "std::fill(", "std::fill(items.begin(), items.end(), @)"),
    ('pair = array.from(@, "end")', "pair = ", 'std::vector<std::string>{@, std::string("end")}'),
    ("more = array.new<string>(2, @)", "more = ", "}((2), (@))"),
    ("present = items.includes(@)", "_pf_needle", "}((@))>=0"),
    ("place = items.indexof(@)", "_pf_pos=_pf_i;", "return -1.0; }((@))"),
    ("place = items.lastindexof(@)", "_pf_pos=_pf_size-1-_pf_i;", "return -1.0; }((@))"),
    ("more = matrix.new<string>(1, 2, @)", "more = ", "PineGenericMatrix<std::string>::new_(1, 2, @)"),
    ("cells.set(0, 0, @)", "cells.set(", "cells.set((int)(0), (int)(0), @)"),
    ("cells.fill(@)", "cells.fill(", "cells.fill(@)"),
])
def test_string_element_spelling(call, operation, slot):
    header = """//@version=6
strategy("String arguments")
notes = map.new<string, string>()
items = array.new<string>(1)
cells = matrix.new<string>(1, 1)
"""
    # A literal keeps its C++ string constructor. Bare na uses the same
    # initializer as a string declaration, in exactly that slot.
    for value, expected in [('"kept"', 'std::string("kept")'), ("na", "na<std::string>()")]:
        cpp = without_list_memory(transpile(header + call.replace("@", value) + "\n"))
        lines = [line for line in cpp.splitlines() if operation in line]
        assert any(slot.replace("@", expected) in line for line in lines), lines


@pytest.mark.parametrize("namespace, receiver, method, before", [
    ("map", "notes", "put", {"key": '"first"'}),
    ("array", "items", "push", {}),
    ("array", "items", "unshift", {}),
    ("array", "items", "insert", {"index": "0"}),
    ("array", "items", "set", {"index": "0"}),
    ("array", "items", "fill", {}),
    ("array", "items", "includes", {}),
    ("array", "items", "indexof", {}),
    ("array", "items", "lastindexof", {}),
    ("matrix", "cells", "set", {"row": "0", "column": "0"}),
    ("matrix", "cells", "fill", {}),
])
def test_missing_value_binds_to_the_same_slot(namespace, receiver, method, before):
    header = """//@version=6
strategy("Named values")
notes = map.new<string, string>()
items = array.new<string>(1)
cells = matrix.new<string>(1, 1)
"""
    # The receiver comes first in the function signature. Write the named
    # arguments backwards so a value cannot be mistaken for an index or key.
    arguments = {**before, "value": "na"}
    for owner in (receiver, namespace):
        slots = arguments if owner == receiver else {"id": receiver, **arguments}
        positional = ", ".join(slots.values())
        named = ", ".join(f"{key}={slots[key]}" for key in reversed(slots))
        assert transpile(header + f"{owner}.{method}({named})\n") == transpile(
            header + f"{owner}.{method}({positional})\n")
