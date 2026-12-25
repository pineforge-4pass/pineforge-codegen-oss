"""Which whole numbers in loops are shown present, and which can be missing.

A double keeps a whole number that can be missing. A whole number of C++ keeps
every other one, and no read asks again (quirk 9 in
docs/reference/known-codegen-quirks.md). So the type of a variable shows what is
known of the value that it is given.
The position binder of `for [index, value] in <array>` is always present. A value
binder, a single binder and a map value are present if every element that the
script writes is. A block local goes by the writes to it, even when a sibling
block counts a loop over the same name.
"""

import re

import pytest

from pineforge_codegen import transpile

HEADER = '//@version=6\nstrategy("loop presence", initial_capital = 100000)\n'


def _reads(cpp: str, accumulator: str, name: str) -> list[str]:
    """The emitted statements that add ``name`` into ``accumulator``."""
    return [
        line.strip() for line in cpp.splitlines()
        if re.match(rf"\s*{accumulator} \+?= ", line)
        and re.search(rf"\b{name}\b", line)
    ]


def _read(cpp: str, accumulator: str, name: str) -> str:
    lines = _reads(cpp, accumulator, name)
    assert len(lines) == 1, (accumulator, name, lines)
    return lines[0]


def _can_be_missing(cpp: str, name: str) -> bool:
    """Whether a double keeps ``name``, a whole number that a block declares."""
    types = re.findall(rf"(?m)^ *(\w+) {name} = ", cpp)
    assert len(types) == 1 and types[0] in ("int", "int64_t", "double"), (name, types)
    return types[0] == "double"


def test_array_position_binder_reads_plain():
    cpp = transpile(
        HEADER
        + "values = array.from(1.0, 2.0)\n"
        "float total = 0.0\n"
        "for [ix, item] in values\n"
        "    total += ix * item\n"
        "plot(total)\n"
    )
    assert _read(cpp, "total", "ix") == "total += (ix * item);"


@pytest.mark.parametrize("element, missing", [("7", False), ("na", True)])
def test_array_value_binder_of_an_int_array_goes_by_its_elements(element, missing):
    cpp = transpile(
        HEADER
        + f"values = array.new_int(2, {element})\n"
        "float byIndex = 0.0\n"
        "float byValue = 0.0\n"
        "for [ix, item] in values\n"
        "    int position = ix\n"
        "    int held = item\n"
        "    byIndex += position\n"
        "    byValue += held\n"
        "plot(byIndex + byValue)\n"
    )
    assert not _can_be_missing(cpp, "position")
    assert _can_be_missing(cpp, "held") is missing


@pytest.mark.parametrize("element, missing", [("2", False), ("na", True)])
def test_single_binder_and_map_value_binder_go_by_the_elements(element, missing):
    cpp = transpile(
        HEADER
        + f"values = array.new_int(2, {element})\n"
        "lookup = map.new<string, int>()\n"
        f'lookup.put("a", {element})\n'
        "float single = 0.0\n"
        "float counted = 0.0\n"
        "for item in values\n"
        "    int held = item\n"
        "    single += held\n"
        "for [key, count] in lookup\n"
        "    int mapped = count\n"
        "    counted += mapped\n"
        "plot(single + counted)\n"
    )
    assert _can_be_missing(cpp, "held") is missing
    assert _can_be_missing(cpp, "mapped") is missing


def test_an_inner_binder_of_the_same_spelling_does_not_inherit_the_position_proof():
    cpp = transpile(
        HEADER
        + "values = array.from(1.0, 2.0)\n"
        "others = array.new_int(2, na)\n"
        "float outer = 0.0\n"
        "float inner = 0.0\n"
        "for [ix, item] in values\n"
        "    int position = ix\n"
        "    outer += position\n"
        "    for ix in others\n"
        "        int held = ix\n"
        "        inner += held\n"
        "plot(outer + inner)\n"
    )
    assert not _can_be_missing(cpp, "position")
    assert _can_be_missing(cpp, "held")


SIBLING_COUNTER = (
    "if bar_index > 0\n"
    "    {decl}\n"
    "{middle}"
    "    total += walkIndex\n"
    "if bar_index >= 0\n"
    "    for walkIndex = 0 to 3\n"
    "        total += walkIndex\n"
)


def _sibling(decl: str, middle: str = "") -> str:
    return (
        HEADER + "float total = 0.0\n"
        + SIBLING_COUNTER.format(decl=decl, middle=middle)
        + "plot(total)\n"
    )


def _first_block_read(cpp: str) -> str:
    """The read of the block local (the first of the two ``walkIndex`` adds)."""
    lines = _reads(cpp, "total", "walkIndex")
    assert len(lines) == 2, lines
    return lines[0]


@pytest.mark.parametrize("decl, middle, missing", [
    ("int walkIndex = 3", "", False),
    ("int walkIndex = 3", "    walkIndex += 1\n", False),
    ("int walkIndex = 3", "    walkIndex := int(close)\n", False),
    ("int walkIndex = int(close)", "", False),
    ("int walkIndex = 3", "    walkIndex := na\n", True),
    ("int walkIndex = bar_index[1]", "", True),
])
def test_block_local_with_a_sibling_counter_goes_by_its_own_writes(decl, middle, missing):
    cpp = transpile(_sibling(decl, middle))
    assert _can_be_missing(cpp, "walkIndex") is missing
    assert _first_block_read(cpp) == "total += walkIndex;"
