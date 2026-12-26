"""An array that a matrix, a map or the pivot levels give is an array like any other.

The engine makes these arrays itself. A map's keys and values come as a sequence that
reads the map, and beside a slice or a concat the script's own arrays are another C++
type than a row of a matrix. No function and no method took such an array then, and the
C++ did not compile.
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests._series_sma_oracle import per_bar_driver

HEADER = """//@version=6
strategy("arrays from a matrix or a map")
total(array<float> xs) => xs.sum()
length(array<float> xs) => xs.size()
count(array<string> xs) => xs.size()
method ends(array<float> xs) => xs.first() * 10 + xs.last()
sized(array<float> xs) => na(xs) ? -1 : xs.size()
"""

# 1 and 2 in the first row, 1 and 4 in the second one.
MATRIX = """grid = matrix.new<float>(2, 2, 1.0)
grid.set(0, 1, 2.0)
grid.set(1, 1, 4.0)
held = array.from(30.0, 50.0)
"""
MATRIX_READS = {
    "total(matrix.row(grid, 0))": "3",  # 1 + 2
    "total(grid.col(1))": "6",  # 2 + 4
    "grid.row(1).ends()": "14",  # 1 * 10 + 4
    "math.round(total(grid.eigenvalues()))": "5",  # their sum is that of the diagonal, 1 + 4
    "total(close > 0 ? grid.row(0) : held)": "3",
    'length(ta.pivot_point_levels("Classic", true))': "11",
    "sized(na)": "-1",  # so its parameter can be na
    "sized(grid.row(0))": "2",
    'str.tostring(grid.row(0).includes(2.0)) == "true" ? 1 : 0': "1",
    'str.tostring(str.split("a,b", ",").includes("c")) == "false" ? 1 : 0': "1",
    "total(grid.remove_row(0))": "3",  # 1 + 2
}

MAP = """weights = map.new<string, float>()
weights.put("a", 1.5)
weights.put("b", 2.5)
kept = weights.keys()
flags = map.new<string, bool>()
flags.put("a", true)
flags.put("b", false)
"""
MAP_READS = {
    "total(weights.values())": "4",  # 1.5 + 2.5
    "count(weights.keys())": "2",
    "kept.size()": "2",
    "weights.values().median()": "2",  # (1.5 + 2.5) / 2
    "weights.values().copy().last()": "2.5",
    'weights.keys().pop() == "b" ? 1 : 0': "1",
    "sized(na)": "-1",
    "sized(weights.values())": "2",
    "sized(close > 0 ? weights.values() : na)": "2",
    'str.tostring(weights.values().includes(2.5)) == "true" ? 1 : 0': "1",
    'str.tostring(weights.keys().includes("c")) == "false" ? 1 : 0': "1",
    'str.tostring(flags.values().some()) == "true" ? 1 : 0': "1",
    'str.tostring(flags.values().every()) == "false" ? 1 : 0': "1",
}
PART_OF_THE_KEYS = {'weights.keys().slice(1, 2).first() == "b" ? 1 : 0': "1"}

SLICE = "part = array.from(3.0, 5.0).slice(0, 1)\n"


@pytest.mark.parametrize("script, reads", [
    pytest.param(MATRIX, MATRIX_READS, id="matrix"),
    pytest.param(MATRIX + SLICE, MATRIX_READS, id="matrix-beside-a-slice"),
    pytest.param(MAP, MAP_READS, id="map"),
    pytest.param(MAP + SLICE, MAP_READS | PART_OF_THE_KEYS, id="map-beside-a-slice"),
])
def test_an_array_from_a_matrix_or_a_map_goes_where_any_array_goes(script, reads):
    names = [f"seen{place}" for place in range(len(reads))]
    script += "".join(f"{name} = {read}\n" for name, read in zip(names, reads))
    seen = run_emitted_tu(
        transpile(HEADER + script), per_bar_driver(names, closes=(2.0,)),
        opt="-O0", label="arrays from a matrix or a map").split()
    assert dict(zip(reads, seen, strict=True)) == reads
