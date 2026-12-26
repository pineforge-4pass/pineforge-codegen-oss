"""Native counter and array index results for missing and infinite numbers."""

from textwrap import indent

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_array_checked_access import _compile_and_run


INF = "math.exp(1000.0 + 0.0 * close)"
STEP_ERROR = "'step' in loop must be greater than zero"
INDEX_ERROR = "Division by zero encountered in the 'index' parameter of the 'array.get' function."


LOOP_DRIVER = r"""
#include <iostream>
int main() {
    Bar bars[8];
    for (int i = 0; i < 8; ++i)
        bars[i] = Bar{1.0, 1.0, 1.0, 1.0, 1.0, i * 3600000LL};
    GeneratedStrategy strategy;
    strategy.run(bars, 8, "60", "60");
    std::cout << strategy.last_error() << '\n' << strategy.finished
              << '\n' << strategy.observed;
}
"""


# Recorded on TradingView (2026-12-13): a continuing loop reached its break on pass seven.
@pytest.mark.parametrize("header, timeframe, expected", [
    pytest.param(f"0.0 to 3.0 by {INF}", None, 1, id="up-infinite-step"),
    pytest.param(f"3.0 to 0.0 by {INF}", None, 1, id="down-infinite-step"),
    pytest.param(f"0.0 to 0.0 by {INF}", None, 1, id="equal-infinite-step"),
    pytest.param(f"0.0 to {INF} by {INF}", None, 1, id="infinite-end-and-step"),
    pytest.param(f"3.0 to 0.0 by -{INF}", None, STEP_ERROR, id="negative-infinite-step"),
    pytest.param(f"0.0 to {INF} by 1", None, 7, id="infinite-end"),
    pytest.param(f"0.0 to {INF}", None, 7, id="infinite-end-default-step"),
    pytest.param(f"0.0 to -{INF} by 1", None, 7, id="negative-infinite-end"),
    pytest.param(f"0.0 to -{INF}", None, 7, id="negative-infinite-end-default-step"),
    pytest.param(f"{INF} to 3.0 by 1", None, 7, id="infinite-start"),
    pytest.param(f"-{INF} to 3.0 by 1", None, 7, id="negative-infinite-start"),
    pytest.param(f"{INF} to {INF} by 1", None, 0, id="equal-infinities"),
    pytest.param("0.0 to 3.0 by float(na)", None, 1, id="missing-step"),
    pytest.param("0.0 to float(na) by 1", None, 0, id="missing-end"),
    pytest.param("float(na) to 3.0 by 1", None, 0, id="missing-start"),
    pytest.param("0.0 to 3.0 by 1", None, 4, id="up-control"),
    pytest.param("3.0 to 0.0 by 1", None, 4, id="down-control"),
    pytest.param(f"0.0 to 3.0 by {INF}", "timeframe.period", 1, id="requested-same-up"),
    pytest.param(f"0.0 to 3.0 by {INF}", '"240"', 1, id="requested-higher-up"),
    pytest.param(f"3.0 to 0.0 by {INF}", '"240"', 1, id="requested-higher-down"),
    pytest.param(f"0.0 to {INF} by 1", '"240"', 7, id="requested-higher-infinite-end"),
    pytest.param("0.0 to 3.0 by 1", '"240"', 4, id="requested-higher-control"),
    # Recorded on TradingView (2026-12-23): a counter of whole numbers does the same.
    pytest.param(f"int({INF}) to int({INF})", None, 0, id="whole-equal-infinities"),
    pytest.param(f"3 to 5 by int({INF})", None, 1, id="whole-infinite-step"),
    pytest.param(f"3 to 5 by int({INF})", '"240"', 1, id="requested-higher-whole-step"),
    pytest.param("0 to 5 by int(na)", None, 1, id="whole-missing-step"),
    pytest.param("5 to 0 by int(na)", None, 1, id="whole-missing-step-down"),
    pytest.param("0 to 5 by int(na)", '"240"', 1, id="requested-higher-whole-missing-step"),
])
def test_float_loop_passes(header, timeframe, expected):
    pine = '//@version=6\nstrategy("Counter distance")\n'
    loop = f"""float acc = 0.0
for walkIndex = {header}
    acc += 1.0
    if acc == 7.0
        break
"""
    if timeframe is None:
        pine += loop + "float observed = acc\n"
    else:
        pine += "total() =>\n" + indent(loop, "    ") + "    acc\n"
        pine += f"float observed = request.security(syminfo.tickerid, {timeframe}, total())\n"
    pine += "finished = true\nplot(observed)\n"
    error, finished, count = run_emitted_tu(
        transpile(pine), LOOP_DRIVER, opt="-O2", label=header,
    ).splitlines()
    if expected == STEP_ERROR:
        assert error == STEP_ERROR
        assert finished == "0"
    else:
        assert error == ""
        assert finished == "1"
        assert float(count) == expected


# A missing start or end makes no pass and a missing step makes one, as recorded above, wherever
# the missing number comes from. The digits are the passes with it as start, as end and as step.
@pytest.mark.parametrize("requested", [False, True], ids=["chart", "requested"])
@pytest.mark.parametrize("line, number, expected", [
    pytest.param("kept = array.new<int>(3)", "kept.get(1)", 1, id="array-get"),
    pytest.param("kept = array.new<int>(3)", "kept.first()", 1, id="array-first"),
    pytest.param("kept = map.new<string, int>()", 'kept.get("k")', 1, id="map-without-the-key"),
    pytest.param("kept = matrix.new<int>(1, 1, int(na))", "kept.get(0, 0)", 1, id="matrix-get"),
    pytest.param("kept = 1", "give()", 1, id="function"),
    pytest.param("kept = Held.new()", "kept.read()", 1, id="method"),
    pytest.param("kept = array.from(2, 2)", "kept.get(1)", 232, id="number-that-is-there"),
    # A request keeps a variable in 64 bits, also one that fits in 32 on the chart.
    pytest.param("var int kept = int(na)", "kept", 1, id="kept-variable"),
    pytest.param("var int kept = int(na)", "(close > 0 ? kept : 2)", 1, id="kept-in-a-choice"),
    pytest.param("var int kept = int(na)", "hand(kept)", 1, id="kept-and-handed-on"),
    pytest.param("kept = 1", "last()", 1, id="kept-by-a-function"),
    pytest.param("var int kept = 2", "kept", 232, id="kept-number-that-is-there"),
])
def test_loop_passes_with_a_whole_number_of_a_call(line, number, expected, requested):
    # A loop that goes on reaches its break on pass seven.
    lines = f"{line}\n" + "".join(
        f"float {name} = 0\nfor walkIndex = {header}\n    {name} += 1\n    if {name} == 7\n        break\n"
        for name, header in (("starts", f"{number} to 3"), ("ends", f"0 to {number}"),
                             ("steps", f"0 to 3 by {number}")))
    passes = "100 * starts + 10 * ends + steps"
    pine = ('//@version=6\nstrategy("Missing bound")\ntype Held\n    int it\n'
            "give() => int(na)\nmethod read(Held this) => this.it\nhand(n) => n\n"
            "last() =>\n    var int held = int(na)\n    held\n")
    if requested:
        pine += "total() =>\n" + indent(f"{lines}{passes}\n", "    ")
        pine += 'float observed = request.security(syminfo.tickerid, "240", total())\n'
    else:
        pine += f"{lines}float observed = {passes}\n"
    pine += "finished = true\nplot(observed)\n"
    error, finished, count = run_emitted_tu(
        transpile(pine), LOOP_DRIVER, opt="-O2", label=number,
    ).splitlines()
    assert (error, finished, float(count)) == ("", "1", expected)


ARRAY_DRIVER = r"""
#include <cmath>
#include <iostream>
#include <type_traits>
template <typename T> bool missing_value(T value) {
    if constexpr (std::is_floating_point_v<T>) return std::isnan(value);
    else return is_na(value);
}
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    std::cout << strategy.last_error() << '\n' << strategy.finished
              << '\n' << missing_value(strategy.observed);
}
"""


# Recorded on TradingView (2026-12-13): floor and ceil keep infinity, and a missing index reads na.
@pytest.mark.parametrize("element, declaration, access, expected", [
    pytest.param("float", "", f"array.get(values, math.floor({INF}))", INDEX_ERROR, id="floor"),
    pytest.param("float", "", f"array.get(values, math.ceil({INF}))", INDEX_ERROR, id="ceil"),
    # Recorded on TradingView (2026-12-13): int passes infinity to get and round gives na.
    pytest.param("float", "", f"array.get(values, int({INF}))", INDEX_ERROR, id="int-cast"),
    pytest.param("float", "", f"array.get(values, math.round({INF}))", None, id="round"),
    pytest.param("float", "", "array.get(values, na)", None, id="missing"),
    # Recorded on TradingView (2026-12-13): an int index declared na compiles and reads na on both arrays.
    # An index declared as float does not compile there ("series int" expected), so it has no row.
    pytest.param("int", "int idx = int(na)", "values.get(idx)", None, id="int-int"),
    pytest.param("float", "int idx = int(na)", "values.get(idx)", None, id="float-int"),
])
def test_array_get_index(element, declaration, access, expected):
    pine = f"""//@version=6
strategy("Checked read")
values = array.new<{element}>(3, 1)
{declaration}
{element} observed = {access}
finished = true
plot(observed)
"""
    error, finished, missing = _compile_and_run(transpile(pine) + ARRAY_DRIVER).splitlines()
    if expected is None:
        assert error == ""
        assert finished == "1"
        assert missing == "1"
    else:
        assert error == expected
        assert finished == "0"


# The requested evaluator expands the index on its own bar. Keep the same
# distinction as the recorded chart reads, including through an inlined name.
@pytest.mark.parametrize("declaration, access, expected", [
    pytest.param("idx = int(x)", "array.get(values, idx)", INDEX_ERROR, id="int-cast"),
    pytest.param("", "values.get(math.round(-x))", None, id="round"),
])
def test_requested_array_get_index(declaration, access, expected):
    pine = f"""//@version=6
strategy("Requested checked read")
values = array.from(close, high, low)
x = {INF}
{declaration}
float observed = request.security(syminfo.tickerid, "60", nz({access}, -1.0))
finished = true
plot(observed)
"""
    error, finished, value = run_emitted_tu(
        transpile(pine), LOOP_DRIVER, opt="-O2", label=access,
    ).splitlines()
    if expected is None:
        assert error == ""
        assert finished == "1"
        # Only a missing read *inside* the request produces the replacement.
        assert float(value) == -1.0
    else:
        assert error == expected
        assert finished == "0"


# Derived, not measured: finite indices still truncate or round before the read.
@pytest.mark.parametrize("index", ["int(2.7)", "math.round(1.6)"])
def test_array_get_finite_index(index):
    pine = f"""//@version=6
strategy("Finite index")
values = array.from(10.0, 20.0, 30.0)
float observed = array.get(values, {index})
finished = true
plot(observed)
"""
    error, finished, value = run_emitted_tu(
        transpile(pine), LOOP_DRIVER, opt="-O2", label=index,
    ).splitlines()
    assert error == ""
    assert finished == "1"
    assert float(value) == 30.0


STORED_DRIVER = r"""
#include <iostream>
int main() {
    Bar bars[5];
    for (int i = 0; i < 5; ++i)
        bars[i] = Bar{1.0, 1.0, 1.0, 1.0, 1.0, i * 3600000LL};
    GeneratedStrategy strategy;
    strategy.run(bars, 5, "60", "60");
    std::cout << strategy.last_error() << '\n' << strategy.atRead
              << '\n' << strategy.observed;
}
"""


def _stored_read(body, stop, last=-7, read_bar=2):
    source = f"""//@version=6
strategy("Stored index")
values = array.from(10.0, 20.0, 30.0)
x = {INF}
{body}
plot(observed)
"""
    error, bar, value = run_emitted_tu(
        transpile(source), STORED_DRIVER, opt="-O2", label=body,
    ).splitlines()
    assert error == (INDEX_ERROR if stop else "")
    assert int(bar) == (read_bar if stop else 4)
    if not stop:
        assert float(value) == last


@pytest.mark.parametrize("local", [False, True], ids=["global", "function"])
@pytest.mark.parametrize("producer, stop", [
    ("int(x)", True), ("int(-x)", True),
    ("math.floor(x)", True), ("math.floor(-x)", True),
    ("math.round(x)", False), ("math.round(-x)", False),
    ("int(float(na))", False), ("math.floor(float(na))", False),
    ("math.round(float(na))", False),
])
def test_stored_array_index(producer, stop, local):
    body = f"""int i = {producer}
atRead = bar_index
float observed = bar_index >= 2 ? nz(array.get(values, i), -7.0) : 0.0"""
    if local:
        body = f"""readIndex(float x) =>
    int i = {producer}
    bar_index >= 2 ? nz(values.get(i), -7.0) : 0.0
atRead = bar_index
float observed = readIndex(x)"""
    _stored_read(body, stop)


@pytest.mark.parametrize("extra", ["", "plot(i)"])
def test_persistent_index_stops_at_read_with_or_without_plot(extra):
    _stored_read(f"""var int i = 0
if bar_index == 1
    i := int(x)
{extra}
atRead = bar_index
float observed = bar_index >= 2 ? values.get(i) : 0.0""", True)


def test_unused_infinite_index_does_not_stop():
    _stored_read("""i = math.floor(x)
atRead = bar_index
float observed = close""", False, 1)


@pytest.mark.parametrize("replacement, last", [("1", 20), ("math.round(x)", -7)])
def test_loop_index_replaced_before_read(replacement, last):
    _stored_read(f"""atRead = bar_index
float observed = 0.0
for k = 0 to 1
    int i = math.floor(x)
    i := {replacement}
    observed := nz(values.get(i), -7.0)""", False, last)


def test_index_follows_the_last_write_through_a_call():
    _stored_read("""relay(int n) => n
i = math.floor(-x)
j = i
if bar_index < 2
    j := 1
atRead = bar_index
float observed = values.get(relay(bar_index > 0 ? j : 0))""", True)


# Derived from the direct index recorded on TradingView (2026-12-13): the arm taken keeps its value.
# No variable holds the index here, so only the selection can keep the infinity.
@pytest.mark.parametrize("arm, stop, last", [
    ("int(x)", True, -7), ("math.floor(x)", True, -7), ("math.ceil(x)", True, -7),
    ("int(close)", False, 20), ("int(float(na))", False, -7),
])
def test_selection_written_as_the_index(arm, stop, last):
    _stored_read(f"""atRead = bar_index
float observed = nz(array.get(values, bar_index >= 2 ? {arm} : 0), -7.0)""", stop, last)


def test_requested_local_index_stops_at_read():
    _stored_read("""readIndex(float src) =>
    i = int(src)
    bar_index >= 2 ? values.get(i) : 0.0
float observed = request.security(syminfo.tickerid, "60", readIndex(x))
atRead = bar_index""", True, read_bar=1)


def test_ordinary_index_keeps_integer_storage_and_read():
    cpp = transpile("""//@version=6
strategy("Ordinary index")
values = array.from(10.0, 20.0, 30.0)
i = input.int(1, "Index")
float observed = values.get(i)
plot(observed)
""")
    assert "int i = 0;" in cpp
    assert "}((i)); }((values));" in cpp


DIVISION_WORDS = "Division by zero encountered in the '{}' parameter of the '{}' function."
BOUNDS_WORDS = "In 'array.{}()' function. Index {} is out of bounds, array size is 3."

PLACE_DRIVER = r"""
#include <iostream>
int main() {
    for (int selector = 1; selector <= ROWS; ++selector) {
        GeneratedStrategy strategy;
        const double price = selector;
        Bar bar{price, price, price, price, 1.0, selector};
        strategy.run(&bar, 1);
        std::cout << strategy.finished << ' ' << strategy.last_error() << '\n';
    }
}
"""


def _assert_each_call_stops(rows, element="float"):
    """The close of a run's only bar picks the one call that the run makes."""
    calls = "".join(
        f"{'else ' if number > 1 else ''}if close == {number}\n    {call}\n"
        for number, (call, _words) in enumerate(rows, start=1))
    source = f"""//@version=6
strategy("Infinite place")
values = array.new<{element}>(3, 1)
grid = matrix.new<{element}>(3, 2, 4)
cellAt(int n) =>
    grid.get(n, 0)
x = 1 / (close - close)
held = int(x)
floored = math.floor(x)
{calls}finished = true
plot(close)
"""
    output = run_emitted_tu(
        transpile(source), PLACE_DRIVER.replace("ROWS", str(len(rows))),
        opt="-O2", label=f"places in {element} collections",
    )
    observed = dict(zip((call for call, _words in rows), output.splitlines(), strict=True))
    assert observed == {call: f"0 {words}" for call, words in rows}


# Recorded on TradingView (2026-12-22, array.percentrank 2026-12-23): array.set and matrix.get name the
# infinite parameter. The others take it as the greatest whole number, and their bounds speak.
@pytest.mark.parametrize("element", ["float", "int"])
def test_infinite_place_stops_the_call(element):
    _assert_each_call_stops([
        (call.format(place), words)
        for call, words in (
            ("array.set(values, {}, 7)", DIVISION_WORDS.format("index", "array.set")),
            ("read = matrix.get(grid, {}, 0)", DIVISION_WORDS.format("rows", "matrix.get")),
            ("array.insert(values, {}, 7)", BOUNDS_WORDS.format("insert", 2147483647)),
            ("array.remove(values, {})", BOUNDS_WORDS.format("remove", 2147483647)),
            ("array.fill(values, 7, {}, 3)", BOUNDS_WORDS.format("fill", 2147483647)),
            ("part = array.slice(values, 0, {})", BOUNDS_WORDS.format("slice", 2147483647)),
            ("rank = array.percentrank(values, {})", BOUNDS_WORDS.format("percentrank", 2147483647)),
        )
        for place in ("int(x)", "math.floor(x)", "held", "floored")
    ], element)


def test_infinite_place_of_the_neighbouring_calls():
    _assert_each_call_stops([
        # Recorded on TradingView (2026-12-23): minus infinity, a list of one element, and a column, whose
        # words name the rows.
        ("values.insert(index = int(-x), value = 7)", BOUNDS_WORDS.format("insert", -2147483648)),
        ("rank = array.percentrank(array.from(5.0), held)",
         "In 'array.percentrank()' function. Index 2147483647 is out of bounds, array size is 1."),
        ("read = grid.get(row = 0, column = held)", DIVISION_WORDS.format("rows", "matrix.get")),
        # Derived from the recorded calls: the sign, the other end of a range, a write and a whole line go
        # the same way.
        ("array.set(values, int(-x), 7)", DIVISION_WORDS.format("index", "array.set")),
        ("rank = values.percentrank(index = int(-x))", BOUNDS_WORDS.format("percentrank", -2147483648)),
        ("array.fill(values, 7, 0, held)", BOUNDS_WORDS.format("fill", 2147483647)),
        ("part = values.slice(index_from = held, index_to = 3)", BOUNDS_WORDS.format("slice", 2147483647)),
        ("read = cellAt(held)", DIVISION_WORDS.format("rows", "matrix.get")),
        ("matrix.set(grid, held, 0, 7)", DIVISION_WORDS.format("rows", "matrix.set")),
        ("grid.set(0, int(x), 7)", DIVISION_WORDS.format("rows", "matrix.set")),
        ("cells = matrix.row(grid, held)", DIVISION_WORDS.format("rows", "matrix.row")),
        ("cells = grid.col(math.floor(x))", DIVISION_WORDS.format("rows", "matrix.col")),
        ("matrix.remove_row(grid, held)", DIVISION_WORDS.format("rows", "matrix.remove_row")),
    ])


# Recorded on TradingView (2026-12-23): adding one to an infinite whole number, doubling it and changing its
# sign leave it infinite. Derived: such a value stops the call as the number itself does.
def test_infinite_place_of_a_calculation():
    _assert_each_call_stops([
        ("read = matrix.get(grid, held + 1, 0)", DIVISION_WORDS.format("rows", "matrix.get")),
        # expectation corrected: columns -> rows, as recorded for a column in the test above.
        ("read = grid.get(0, held * 2)", DIVISION_WORDS.format("rows", "matrix.get")),
        ("matrix.set(grid, -held, 0, 7)", DIVISION_WORDS.format("rows", "matrix.set")),
        ("read = array.get(values, held + 1)", INDEX_ERROR),
        ("array.insert(values, held * 2, 7)", BOUNDS_WORDS.format("insert", 2147483647)),
    ])


MISSING_PLACE_DRIVER = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    std::cout << strategy.last_error() << '\n' << strategy.finished << '\n' << strategy.observed;
}
"""


# Recorded on TradingView (2026-12-22): array.set at a missing index writes nothing, matrix.get at a
# missing row gives na, and the run goes on. Derived: the column and the matrix of a record.
@pytest.mark.parametrize("body, expected", [
    # The sums stay 10 + 20 + 30 = 60 and 1 + 2 + 3 = 6.
    pytest.param("""array.set(numbers, int(na), 5.0)
array.set(counts, int(na), 5)
words.set(i, "new")
observed = str.tostring(array.sum(numbers)) + " " + str.tostring(array.sum(counts)) + " " + array.join(words, "/")
""", "60 6 a/b/c", id="write"),
    pytest.param("""first = matrix.get(grid, int(na), 0)
second = steps.get(i, 1)
third = grid.get(0, i)
fourth = board.cells.get(i, 0)
observed = (na(first) ? "a" : "-") + (na(second) ? "b" : "-") + (na(third) ? "c" : "-") + (na(fourth) ? "d" : "-")
""", "abcd", id="read"),
    # Derived: a time is a number, though C++ keeps it in the 64 bits of a color.
    pytest.param("""times = array.from(1700000000000, 1700000000002)
missed = times.get(i)
observed = (na(missed) ? "a" : "-") + str.tostring(array.get(times, i) + 1) + " " + str.tostring(times.get(1))
""", "aNaN 1700000000002", id="read-of-a-time"),
    # A finite place still loses its fraction: row int(1.9) = 1 holds the 9, row 0 the first 4.
    pytest.param("""grid.set(int(close + 0.9), math.floor(close / 2), 9.0)
observed = str.tostring(matrix.get(grid, int(close + 0.9), 0)) + " " + str.tostring(board.cells.get(0, 0))
""", "9 4", id="finite"),
    # Recorded on TradingView (2026-12-23) with this list: insert appends, remove gives na and takes nothing.
    pytest.param("""array.insert(whole, int(na), 99)
gone = array.remove(more, int(na))
observed = array.join(whole, "/") + " " + array.join(more, "/") + (na(gone) ? " na" : " taken")
""", "11/12/13/99 11/12/13 na", id="insert-remove"),
    # Recorded on TradingView (2026-12-23): a missing start is the first element, a missing end the last.
    pytest.param("""array.fill(whole, 99, int(na))
more.fill(99, 1, i)
observed = array.join(whole, "/") + " " + array.join(more, "/")
""", "99/99/99 11/99/99", id="fill"),
    pytest.param("""head = array.slice(whole, int(na), 2)
rest = whole.slice(0, i)
observed = array.join(head, "/") + " " + array.join(rest, "/")
""", "11/12 11/12/13", id="slice"),
    # Recorded on TradingView (2026-12-23): 0 for 11 in 11, 12, 13, which is what index 0 gives.
    # Derived from it: 13 as the first of three has the other two below it, 2 / 2 * 100 = 100.
    pytest.param("""observed = str.tostring(array.percentrank(whole, int(na))) + " " + str.tostring(array.from(13, 11, 12).percentrank(i))
""", "0 100", id="percentrank"),
    # Derived: a text and an object that remove or get doesn't find are missing, too.
    pytest.param("""word = words.remove(i)
boards = array.from(board)
lost = boards.remove(index = int(na))
shelf = matrix.new<Board>(1, 1, board)
none = shelf.get(i, 0)
observed = array.join(words, "/") + " " + str.tostring(boards.size()) + (na(word) ? "a" : "-") + (na(lost) ? "b" : "-") + (na(none) ? "c" : "-") + (na(shelf.get(0, 0)) ? "-" : "d")
""", "a/b/c 1abcd", id="text-and-object"),
])
def test_missing_place_goes_on(body, expected):
    source = f"""//@version=6
strategy("Missing place")
type Board
    matrix<float> cells
numbers = array.from(10.0, 20.0, 30.0)
counts = array.from(1, 2, 3)
words = array.from("a", "b", "c")
whole = array.from(11, 12, 13)
more = array.from(11, 12, 13)
grid = matrix.new<float>(2, 2, 4.0)
steps = matrix.new<int>(2, 2, 4)
board = Board.new(grid)
int i = na
{body}finished = true
plot(close)
"""
    error, finished, observed = run_emitted_tu(
        transpile(source), MISSING_PLACE_DRIVER, opt="-O2", label=body,
    ).splitlines()
    assert error == ""
    assert finished == "1"
    assert observed == expected


def test_ordinary_places_of_a_matrix_keep_their_text():
    cpp = transpile("""//@version=6
strategy("Ordinary places")
grid = matrix.new<float>(2, 2, 4.0)
total = 0.0
for i = 0 to 1
    total += grid.get(i, 1)
grid.set(0, 1, total)
observed = grid.get(0, 1)
plot(observed)
""")
    assert "grid.get(([&](){ auto _pf_idx_v = (i); " in cpp
    assert "grid.set((int)(0), (int)(1), total)" in cpp
    assert "grid.get((int)(0), (int)(1))" in cpp
    assert "parameter of the 'matrix." not in cpp
