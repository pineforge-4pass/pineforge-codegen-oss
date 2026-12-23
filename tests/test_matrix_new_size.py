"""A missing matrix dimension is zero. Infinity is an invalid size."""

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_infinite_number_rows import DIVISION_WORDS, _assert_each_call_stops


HEADER = '//@version=6\nstrategy("Matrix dimensions")\n'
SIZES = """n = bar_index[1]
int missing = na
empty = array.new<float>(n)
rowsOnly = matrix.new<float>(bar_index[1], 2)
colsOnly = matrix.new<int>(2, n)
filledRows = matrix.new<float>(n, 2, close)
filledCols = matrix.new<string>(initial_value="text", columns=n, rows=2)
both = matrix.new<int>(missing, missing, 7)
"""


def test_each_size_is_checked_before_narrowing():
    cpp = transpile(HEADER + SIZES)
    # The missing-size rule of array.new applies to each matrix dimension.
    # Check the original value even on platforms where an unchecked cast
    # of a missing double happens to give zero.
    for name, count in (("rowsOnly", 1), ("colsOnly", 1), ("filledRows", 1),
                        ("filledCols", 1), ("both", 2)):
        line, = [line for line in cpp.splitlines() if f"{name} = Pine" in line]
        assert line.count("if(is_na(") >= count
        assert line.count("std::isfinite(") >= count
        assert line.count("matrix.new: cannot create std::vector larger than max_size()") == count


def test_a_row_count_alone_is_kept_in_a_declaration():
    cpp = transpile(HEADER + """declared = matrix.new<float>(2)
named = matrix.new<int>(rows=3)
var once = matrix.new<float>(2)
empty = matrix.new<float>()
inside() =>
    held = matrix.new<float>(4)
    matrix.rows(held)
rowCount = inside()
""")
    for name, rows in (("declared", 2), ("named", 3), ("once", 2), ("empty", 0), ("held", 4)):
        line, = [line for line in cpp.splitlines() if f"{name} = Pine" in line]
        assert f"::new_({rows}, 0, " in line


def test_missing_and_present_sizes_follow_the_array_constructor():
    driver = r"""
#include <cassert>
#include <iostream>
int main() {
    Bar bars[] = {{1, 2, 1, 2, 10, 0}, {2, 3, 2, 3, 10, 900000}, {3, 4, 3, 4, 10, 1800000}};
    for (int count : {1, 3}) {
        GeneratedStrategy s;
        s.run(bars, count, "15", "15");
        assert(s.last_error().empty());
        const int size = static_cast<int>(s.empty.size());
        // bar_index[1] is missing on the first bar and 1 on the third.
        assert(size == (count == 1 ? 0 : 1));
        assert(s.rowsOnly.rows() == size && s.rowsOnly.columns() == 2);
        assert(s.colsOnly.rows() == 2 && s.colsOnly.columns() == size);
        assert(s.filledRows.rows() == size && s.filledRows.columns() == 2);
        assert(s.filledCols.rows() == 2 && s.filledCols.columns() == size);
        assert(s.both.rows() == 0 && s.both.columns() == 0);
        if (size) {
            assert(s.filledRows.get(0, 1) == bars[count - 1].close);
            assert(s.filledCols.get(1, 0) == "text");
        }
    }
    std::cout << "ok\n";
}
"""
    assert run_emitted_tu(transpile(HEADER + SIZES), driver, opt="-O2", label="matrix sizes") == "ok\n"


def test_infinite_matrix_dimensions_stop_before_the_call():
    # The array.new size error, with the constructor named. Existing matrix
    # operations report the row or column that received the infinity.
    invalid = "matrix.new: cannot create std::vector larger than max_size()"
    _assert_each_call_stops([
        ("a = matrix.new<float>(held, 2)", invalid),
        ("b = matrix.new<int>(2, int(-x), 7)", invalid),
        ("grid.reshape(held, 2)", DIVISION_WORDS.format("rows", "matrix.reshape")),
        # expectation corrected: columns -> rows, because TradingView names the rows for an
        # infinite column of matrix.get, too, and every call of a matrix has one text.
        ("c = matrix.submatrix(grid, to_column=held)",
         DIVISION_WORDS.format("rows", "matrix.submatrix")),
    ])
