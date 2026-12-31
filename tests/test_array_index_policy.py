"""The library that contains an array call determines its index rule."""

import re

import pytest

from pineforge_codegen import transpile
from tests._checked_ta_cpp import with_every_index_checked


def _compile_library(version, body, journal=False):
    return with_every_index_checked(transpile(
        '//@version=6\n'
        f'strategy("Index", calc_on_order_fills={str(journal).lower()})\n'
        'import pftest/Access/1 as A\n'
        'x = A.readBack(9)\n'
        'if x > 0\n    strategy.entry("L", strategy.long)\n',
        libraries={"pftest/Access/1": f'//@version={version}\nlibrary("Access")\n{body}'},
    ))


def _checked_slot(cpp, method, version, index):
    # Follow the operands of the emitted bounds check, independent of the
    # generator's spelling of its temporaries. Report the original index.
    # TradingView's words, the private fixture krunerr_tv/array_negative_index_verdicts.json.
    stop = (f'"index_out_of_bounds", "{method}", '
            f'std::string("In \'array.{method}()\' function. Index ")')
    [line] = [line for line in cpp.splitlines() if stop in line]
    match = re.search(
        r'int64_t (\w+)=\(int64_t\)\w+; int64_t (\w+)=\(int64_t\)\w+\.size\(\); '
        r'int64_t (\w+)=([^;]+);', line,
    )
    assert match, line
    raw, size, slot, address = match.groups()
    assert address == {5: raw, 6: f"{raw}<0?{raw}+{size}:{raw}"}[version]
    bounds = (
        f'if({slot}<0||{slot}>={size}) '
        f'_PF_ARRAY_STOP({stop}+std::to_string({raw})+'
        f'" is out of bounds, array size is "+std::to_string({size})+".");'
    )
    assert bounds in line
    assert f"(({index}))" in line
    return slot, line.split(bounds, 1)[1]


@pytest.mark.parametrize("version", [5, 6])
@pytest.mark.parametrize("index", [-1, 0, 2])
@pytest.mark.parametrize("journal", [False, True])
def test_library_get_and_set_use_the_same_checked_index(version, index, journal):
    cpp = _compile_library(version, f"""var items = array.from(2, 5)
export readBack(int value) =>
    items.set({index}, value)
    array.get(items, {index})
""", journal)
    read, getter = _checked_slot(cpp, "get", version, index)
    assert f"[(size_t){read}]" in getter
    write, setter = _checked_slot(cpp, "set", version, index)
    before_write, assignment, _ = setter.partition(f"[(size_t){write}]=")
    assert assignment
    assert (".save_set(" in cpp) is journal
    if journal:
        assert re.search(rf"\.save_set\(\w+, \(size_t\){write}\);", before_write)


@pytest.mark.parametrize("version", [5, 6])
@pytest.mark.parametrize("index", [-1, 0, 2])
def test_library_live_drawing_get_checks_the_index(version, index):
    cpp = _compile_library(version, f"""export readBack(int value) =>
    line.new(bar_index, value, bar_index + 1, high)
    line.new(bar_index, low, bar_index + 1, value)
    line.get_y1(line.all.get({index}))
""")
    slot, getter = _checked_slot(cpp, "get", version, index)
    assert ".order()" in getter
    assert f"[(size_t){slot}]" in getter
