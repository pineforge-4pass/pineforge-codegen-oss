"""A range given to ``matrix.fill`` fills that part of the matrix alone.

The part goes from its first row and column up to, but not including, its last
ones. An end that the call leaves out is the matrix's own.
"""

from __future__ import annotations

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests._series_sma_oracle import per_bar_driver, per_bar_rows


# Each call fills its own matrix ``M`` of three rows and four columns, which
# held zeros. Beside it stand the cells afterwards, row by row. The cells of
# the first call are recorded on TradingView, which takes each end alone, too.
# The other cells follow from the same rule.
PARTS = {
    "matrix.fill(M, 1.0, 1, 3, 0, 1)": "0000 1000 1000",
    "matrix.fill(to_column = 1, from_column = 0, to_row = 3, from_row = 1, value = 1.0, id = M)":
        "0000 1000 1000",
    "M.fill(1.0, 2, 3, 1, 4)": "0000 0000 0111",
    "matrix.fill(M, 1.0, 0, 2)": "1111 1111 0000",
    "matrix.fill(M, 1.0, from_row = 1)": "0000 1111 1111",
    "matrix.fill(M, 1.0, to_row = 2)": "1111 1111 0000",
    "matrix.fill(M, 1.0, from_column = 2)": "0011 0011 0011",
    "matrix.fill(M, 1.0, to_column = 1)": "1000 1000 1000",
    "matrix.fill(M, 1.0, 0, 3, 0, 4)": "1111 1111 1111",
    "matrix.fill(M, 1.0)": "1111 1111 1111",
}

HEADER = """\
//@version=6
strategy("A part of a matrix")
"""

# The twelve cells of a matrix, row by row, as the digits of one number.
CELLS = """\
cells(matrix<float> m) =>
    float digits = 0.0
    for r = 0 to 2
        for c = 0 to 3
            digits := digits * 10 + m.get(r, c)
    digits
"""

# Rows 1 and 2 of column 0 in a matrix of each other kind, and missing values
# there: ``seen`` reads the cells (0, 0), (1, 0), (1, 1) and (2, 0).
KINDS = """\
seen(bool a, bool b, bool c, bool d) =>
    (a ? 1000 : 0) + (b ? 100 : 0) + (c ? 10 : 0) + (d ? 1 : 0)
ints = matrix.new<int>(3, 2, 0)
ints.fill(5, 1, 3, 0, 1)
ofInts = seen(ints.get(0, 0) == 5, ints.get(1, 0) == 5, ints.get(1, 1) == 5, ints.get(2, 0) == 5)
bools = matrix.new<bool>(3, 2, false)
bools.fill(true, 1, 3, 0, 1)
ofBools = seen(bools.get(0, 0), bools.get(1, 0), bools.get(1, 1), bools.get(2, 0))
texts = matrix.new<string>(3, 2, "a")
texts.fill("b", 1, 3, 0, 1)
ofTexts = seen(texts.get(0, 0) == "b", texts.get(1, 0) == "b", texts.get(1, 1) == "b", texts.get(2, 0) == "b")
gone = matrix.new<float>(3, 2, 1.0)
gone.fill(na, 1, 3, 0, 1)
ofGone = seen(na(gone.get(0, 0)), na(gone.get(1, 0)), na(gone.get(1, 1)), na(gone.get(2, 0)))
"""

PLACES = """\
// The value is worked out once, not once for each cell.
oneMore(array<int> made) =>
    made.push(0)
    float(made.size())
calls = array.new<int>()
counted = matrix.new<float>(3, 4, 0.0)
counted.fill(oneMore(calls), 0, 2)
ofCounted = cells(counted)
// The last line of a function.
mark(matrix<float> m) => m.fill(1.0, 1, 2)
marked = matrix.new<float>(3, 4, 0.0)
mark(marked)
ofMarked = cells(marked)
// A matrix that is kept from bar to bar and filled on the second bar, and its past.
var kept = matrix.new<float>(3, 4, 0.0)
if bar_index == 1
    kept.fill(1.0, 1, 2)
ofKept = cells(kept)
ofPast = bar_index > 0 ? matrix.get(kept[1], 1, 0) : 0.0
"""

OUTSIDE = "The {0} index ({1}) is out of bounds, {0} size is {2}."
EMPTY = "The {0} index must be 0 =< from_{0} < to_{0}."

# The ends that stop a fill of three rows and four columns, and the words.
STOPS = {
    # Recorded on TradingView.
    "1, 1": EMPTY.format("row"),
    "2, 1": EMPTY.format("row"),
    "1, 4": OUTSIDE.format("row", 3, 3),
    "-1, 2": OUTSIDE.format("row", -1, 3),
    # Not recorded: the columns have the words of the rows, a missing end is
    # outside, and the checks come in this order.
    "0, 3, 2, 2": EMPTY.format("column"),
    "0, 3, 1, 9": OUTSIDE.format("column", 8, 4),
    "0, 3, -1, 2": OUTSIDE.format("column", -1, 4),
    "na, 2": OUTSIDE.format("row", "na", 3),
    "1, na": OUTSIDE.format("row", "na", 3),
    "3, 3": OUTSIDE.format("row", 3, 3),
    "2, 1, 1, 9": EMPTY.format("row"),
}

STOPS_DRIVER = r"""
#include <iostream>
int main() {
    for (int place = 1; place <= PLACES; ++place) {
        GeneratedStrategy strategy;
        const double price = place;
        Bar bar{price, price, price, price, 1.0, 60000};
        strategy.run(&bar, 1);
        std::cout << strategy.last_error() << "\n";
    }
}
"""


def number(cells: str) -> int:
    return int(cells.replace(" ", ""))


def test_matrix_fill_keeps_to_its_range() -> None:
    calls = "".join(
        f"m{place} = matrix.new<float>(3, 4, 0.0)\n"
        f"{call.replace('M', f'm{place}')}\n"
        f"part{place} = cells(m{place})\n"
        for place, call in enumerate(PARTS)
    )
    parts = [f"part{place}" for place in range(len(PARTS))]
    others = ["ofInts", "ofBools", "ofTexts", "ofGone", "ofCounted", "ofMarked", "ofKept", "ofPast"]
    names = (*parts, *others)
    source = HEADER + CELLS + calls + KINDS + PLACES + f"plot({' + '.join(names)})\n"
    output = run_emitted_tu(
        transpile(source), per_bar_driver(names, closes=(10.0, 11.0, 12.0)),
        opt="-O0", label="matrix.fill with a range",
    )
    second_row = number("0000 1111 0000")
    for (of_kept, of_past), row in zip(
        ((0, 0), (second_row, 0), (second_row, 1)),
        per_bar_rows(output, len(names), bars=3), strict=True,
    ):
        assert dict(zip([*PARTS, *others], row, strict=True)) == {
            **{call: number(cells) for call, cells in PARTS.items()},
            "ofInts": 101, "ofBools": 101, "ofTexts": 101, "ofGone": 101,
            "ofCounted": number("1111 1111 0000"), "ofMarked": second_row,
            "ofKept": of_kept, "ofPast": of_past,
        }


def test_matrix_fill_stops_at_a_range_outside_the_matrix() -> None:
    source = HEADER + "grid = matrix.new<float>(3, 4, 0.0)\n" + "".join(
        f"if close == {place}\n    grid.fill(1.0, {ends})\n"
        for place, ends in enumerate(STOPS, 1)
    )
    output = run_emitted_tu(
        transpile(source), STOPS_DRIVER.replace("PLACES", str(len(STOPS))),
        opt="-O0", label="matrix.fill outside the matrix",
    )
    assert dict(zip(STOPS, output.splitlines(), strict=True)) == {
        ends: f"Error on bar 0: In the matrix.fill() function. {words}"
        for ends, words in STOPS.items()
    }
