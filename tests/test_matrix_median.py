"""``matrix.median`` is the median of a matrix's elements, read row by row.

It orders them as ``array.median`` orders an array's: missing elements are left
out, an even count gives the mean of the two in the middle, and no number at all
gives na. A value marked "derived" rests on one of those three cases: it follows
``array.median``, and no TradingView value of it is recorded for a matrix.
"""

from __future__ import annotations

import math

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests import _series_sma_oracle as oracle
from tests._compile import compile_cpp, run_emitted_tu


HEADER = '//@version=6\nstrategy("matrix median")\n'

FORMS = {
    "call": "x = matrix.median(m)",
    "method": "x = m.median()",
    "by_name": "x = matrix.median(id = m)",
    "returned_matrix": "x = matrix.copy(m).median()",
    "switch_arm": "x = switch\n    close > open => matrix.median(m)\n    => 0.0",
    "function_call": "f(matrix<T> g) => matrix.median(g)\nx = f(m)",
    "function_method": "f(matrix<T> g) => g.median()\nx = f(m)",
    "request_call": (
        "f() =>\n    g = matrix.new<T>(2, 2, 1)\n    matrix.median(g)\n"
        'x = request.security(syminfo.tickerid, "60", f())'
    ),
    "request_method": (
        "f() =>\n    g = matrix.new<T>(2, 2, 1)\n    g.median()\n"
        'x = request.security(syminfo.tickerid, "60", f())'
    ),
}

VALUES = HEADER + """\
// 7, 1, 4 in order: 1, 4, 7
odd = matrix.new<float>(1, 3, 7.0)
odd.set(0, 1, 1.0)
odd.set(0, 2, 4.0)
// 9, 2, 5, 4 in order: 2, 4, 5, 9
even = matrix.new<float>(2, 2, 9.0)
even.set(0, 1, 2.0)
even.set(1, 0, 5.0)
even.set(1, 1, 4.0)
// 8, 1, 3, 6 in order: 1, 3, 6, 8
whole = matrix.new<int>(2, 2, 8)
whole.set(0, 1, 1)
whole.set(1, 0, 3)
whole.set(1, 1, 6)
// 5, 9, 2 in order: 2, 5, 9
wholeOdd = matrix.new<int>(1, 3, 5)
wholeOdd.set(0, 1, 9)
wholeOdd.set(0, 2, 2)
// 6, na, 2, 10: the numbers in order are 2, 6, 10
gaps = matrix.new<float>(2, 2, 6.0)
gaps.set(0, 1, na)
gaps.set(1, 0, 2.0)
gaps.set(1, 1, 10.0)
// na, 3, 8: the numbers are 3, 8
wholeGaps = matrix.new<int>(1, 3, na)
wholeGaps.set(0, 1, 3)
wholeGaps.set(0, 2, 8)
allNa = matrix.new<float>(2, 2, na)
nothing = matrix.new<float>()
middle(matrix<float> g) => g.median()
wholeMiddle(matrix<int> g) => matrix.median(g)
byCall = matrix.median(odd)
byMethod = even.median()
byName = matrix.median(id = even)
ofInts = whole.median()
ofOddInts = matrix.median(wholeOdd)
overGaps = gaps.median()
overIntGaps = wholeGaps.median()
ofAllNa = allNa.median()
ofNothing = nothing.median()
fromFunction = middle(even)
fromIntFunction = wholeMiddle(whole)
inSwitch = switch
    close > open => matrix.median(odd)
    => 0.0
// An int in the other branch must not make the median an int.
pickedElse = close > open ? 0 : matrix.median(whole)
plot(byCall + byMethod + byName + ofInts + ofOddInts + overGaps + overIntGaps)
plot(ofAllNa + ofNothing + fromFunction + fromIntFunction + inSwitch + pickedElse)
"""

# The value of each name on every bar, na as None.
EXPECTED = {
    "byCall": 4,  # the middle of 1, 4, 7
    "byMethod": 4.5,  # derived: (4 + 5) / 2
    "byName": 4.5,  # derived: as byMethod
    "ofInts": 4.5,  # derived: (3 + 6) / 2
    "ofOddInts": 5,  # the middle of 2, 5, 9
    "overGaps": 6,  # derived: the middle of 2, 6, 10
    "overIntGaps": 5.5,  # derived: (3 + 8) / 2
    "ofAllNa": None,  # derived
    "ofNothing": None,  # derived
    "fromFunction": 4.5,  # derived: as byMethod
    "fromIntFunction": 4.5,  # derived: as ofInts
}

REQUESTED = HEADER + """\
requested() =>
    cells = matrix.new<float>(2, 2, close)
    matrix.median(cells)
sample = request.security(syminfo.tickerid, "60", requested())
plot(sample)
"""


@pytest.mark.parametrize("element", ["float", "int"])
@pytest.mark.parametrize("form", FORMS)
def test_every_form_of_matrix_median_converts(element: str, form: str) -> None:
    body = FORMS[form].replace("<T>", f"<{element}>")
    cpp = transpile(HEADER + f"m = matrix.new<{element}>(2, 2, 1)\n{body}\nplot(x)\n")
    assert "_pf_median_elements" in cpp
    compile_cpp(cpp, label=f"matrix-median-{form}-{element}")


def test_matrix_median_values() -> None:
    names = (*EXPECTED, "inSwitch", "pickedElse")
    # Bar 0 closes above its open and bar 1 below it.
    output = run_emitted_tu(
        transpile(VALUES), oracle.per_bar_driver(names, closes=(10.0, 8.0)),
        opt="-O0", label="matrix median values",
    )
    rows = oracle.per_bar_rows(output, len(names), bars=2)
    # pickedElse is derived on the second bar: the median of ``whole``, as ofInts.
    for row, in_switch, picked_else in zip(rows, (4, 0), (0, 4.5), strict=True):
        got = {name: None if math.isnan(value) else value for name, value in zip(names, row, strict=True)}
        assert got == {**EXPECTED, "inSwitch": in_switch, "pickedElse": picked_else}


@pytest.mark.parametrize("call", ["matrix.median(m, 1)", "m.median(1)", "matrix.copy(m).median(1)"])
def test_matrix_median_takes_only_the_matrix(call: str) -> None:
    with pytest.raises(CompileError, match=r"matrix\.median: wrong number of arguments"):
        transpile(HEADER + f"m = matrix.new<float>(2, 2, 1.0)\nx = {call}\nplot(x)\n")


def test_matrix_median_reads_the_requested_bar() -> None:
    # Two 30-minute bars make each hour, which closes at its second bar's close.
    driver = oracle.per_bar_driver(("sample",), closes=(10.0, 14.0, 20.0, 26.0), minutes=30)
    output = run_emitted_tu(transpile(REQUESTED), driver, opt="-O0", label="matrix median in a request")
    rows = oracle.per_bar_rows(output, 1, bars=4)
    assert [rows[1][0], rows[3][0]] == [14, 26]
