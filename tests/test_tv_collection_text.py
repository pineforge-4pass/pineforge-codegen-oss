"""The text of a Pine collection, through the generated strategy."""

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import CompileError
from tests._compile import run_emitted_tu


HEADER = '//@version=6\nstrategy("Collection text")\n'
# Do the division and addition on the bar. A constant expression can round
# before its digits reach the formatter.
NUMBERS = """\
zero = close - close
xs = array.from(zero + 1.5, zero + 2.0, (zero + 1.0) / 7.0, zero + 1234567.891, zero - 0.5, zero + 0.00000000005, zero + 1e21, zero + 0.1 + 0.2, float(na))
"""

# TradingView's results for the calls below. An empty join has no brackets.
JOINS = [
    ('array.join(xs, "|")',
     "1.5|2.0|0.14285714285714285|1234567.891|-0.5|5.0E-11|1.0E21|0.30000000000000004|NaN"),
    ('array.join(array.from(5, -3, 1234567), "|")', "5|-3|1234567"),
    ('array.join(array.new<float>(0), "|")', ""),
]

# TradingView writes the elements of str.tostring with the given pattern.
# In a plain placeholder it keeps the digits of each float instead.
TEXTS = [
    ("str.tostring(xs)",
     "[1.5, 2, 0.1428571429, 1234567.891, -0.5, 0.0000000001, 1E21, 0.3, NaN]"),
    ('str.tostring(xs, "#.##")',
     "[1.5, 2, 0.14, 1234567.89, -0.5, 0, 1000000000000000000000, 0.3, NaN]"),
    ('str.format("{0}", xs)',
     "[1.5, 2.0, 0.14285714285714285, 1234567.891, -0.5, 5.0E-11, 1.0E21, 0.30000000000000004, NaN]"),
    ('str.format("{0}", array.from(5, -3, 1234567))', "[5, -3, 1234567]"),
    ('str.format("{0} of {1}", array.from(1, 2, 30), 7)', "[1, 2, 30] of 7"),
    ('str.format("{0}", array.new<float>())', "[NaN]"),
    # Recorded: an empty array of texts shows nothing, one of bools shows false.
    ('str.format("{0}", array.new<string>())', "[]"),
    ('str.tostring(array.new<string>())', "[]"),
    ('str.format("{0}", array.new<bool>())', "[false]"),
    ('str.format("{0}", array.from(1234567.891, 0.00001234))', "[1234567.891, 1.234E-5]"),
    ('str.format("{0}", array.from("a", "b c"))', "[a, b c]"),
    ('str.format("{0}", array.from(true, false))', "[true, false]"),
    ("str.tostring(array.from(1, 2, 30))", "[1, 2, 30]"),
    ("str.tostring(array.new<float>())", "[]"),
    ("str.tostring(array.from(1234567.891, 0.00001234, -3.0))", "[1234567.891, 0.00001234, -3]"),
    ("str.length(str.tostring(array.new<int>(200, 7)))", "600"),
    ('str.tostring(array.from("a", "b c"))', "[a, b c]"),
    ("str.tostring(array.from(true, false))", "[true, false]"),
    ('str.tostring(array.from("a", gone, ""))', "[a, , ]"),
    ('str.tostring(array.from(1.234, 2.0, na), "0.00")', "[1.23, 2.00, NaN]"),
    ("str.tostring(array.from(1.23456, 2.0), format.mintick)", "[1.23, 2.00]"),
    ('str.tostring(array.from(1, 20), "000")', "[001, 020]"),
    ("str.tostring(matrix.new<float>(2, 2, 0.5))", "[0.5, 0.5]\n[0.5, 0.5]"),
    # The same values reached through a field, a function and a map.
    ('str.format("{0}", holder.items)', "[1.5, 2.0]"),
    ("str.tostring(makeValues())", "[1, 2, 30]"),
    ('str.format("{0}", map.values(entries))', "[1234567]"),
    # The bar's opening time is a 64-bit Pine integer in milliseconds.
    ('array.from(time).join(",")', "1700000000000"),
    ('str.format("{0}", array.from(time))', "[1700000000000]"),
    ('str.tostring(array.from(time))', "[1700000000000]"),
]


def _check_rows(declarations, rows):
    source = HEADER + NUMBERS + declarations + "".join(
        f"row{n} = {call}\n" for n, (call, _) in enumerate(rows))
    # A newline can be part of the value, and a row can be empty.
    driver = r'''
#include <iostream>
struct TextStrategy : GeneratedStrategy {
    void on_source_bar(const Bar& bar) override {
        syminfo_mintick_ = 0.01;
        GeneratedStrategy::on_source_bar(bar);
    }
};
int main() {
    TextStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 1700000000000LL};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
''' + "".join(f"    std::cout << strategy.row{n} << '\\t';\n" for n in range(len(rows))) + "}\n"
    output = run_emitted_tu(transpile(source), driver, opt="-O0", label="collection text")
    assert output.split("\t") == [text for _, text in rows] + [""]


def test_join_uses_the_digits_of_each_number():
    _check_rows("", JOINS)


def test_only_collection_calls_need_the_extra_formatter():
    scalar = transpile(HEADER + 'text = str.format("::_pf_tv_array<double> {0}", close)\n')
    mixed = transpile(HEADER + (
        'prices = array.from(close)\n'
        'text = str.format("{0}: {1}", prices, prices.join(","))\n'))
    assert "_pf_tv_row(" not in scalar
    assert mixed.count("static void _pf_tv_row(") == 1
    assert mixed.count("static std::string _pf_tv_digits(") == 1


def test_the_text_of_an_array_or_matrix():
    _check_rows("""\
string gone = na
type Holder
    array<float> items
holder = Holder.new(array.from(1.5, 2.0))
makeValues() => array.from(1, 2, 30)
entries = map.new<string, int>()
map.put(entries, "one", 1234567)
""", TEXTS)


def test_the_text_of_an_earlier_array_or_matrix():
    # ``prices[1]`` is the array that ``prices`` was on the bar before
    # (fixtures/array_history_tv/README.md), so the text is that array's. The
    # first bar has none, and its text would stop the run: such a row begins with "-".
    # Each bar changes the array, the texts and the matrix below the lines that read
    # their past, and the next bar's text has what the bar left.
    rows = [
        ("str.tostring(prices[1])", ["-", "[1.5, 0.1875, -1.5]", "[2, 0.25, -2]"]),
        ('str.tostring(prices[1], "#.##")', ["-", "[1.5, 0.19, -1.5]", "[2, 0.25, -2]"]),
        ('str.format("{0}", prices[1])',
         ["-", "[1.5, 0.1875, -1.5]", "[2.0, 0.25, -2.0]"]),
        ("str.tostring(words[1])", ["-", "[b, 1.5]", "[b, 2]"]),
        ("str.tostring(grid[1])", ["-", "[1.5, -1.5]", "[2, -2]"]),
        # The same array through a name, a function and a copy.
        ("str.tostring(before)", ["-", "[1.5, 0.1875, -1.5]", "[2, 0.25, -2]"]),
        ("show(prices[1])", ["-", "[1.5, 0.1875, -1.5]", "[2, 0.25, -2]"]),
        ("str.tostring(array.copy(prices[1]))",
         ["-", "[1.5, 0.1875, -1.5]", "[2, 0.25, -2]"]),
        # What else is asked of it makes no difference.
        ('na(before) ? "none" : str.tostring(before)',
         ["none", "[1.5, 0.1875, -1.5]", "[2, 0.25, -2]"]),
        ('missing(under[1]) ? "none" : "there"', ["none", "there", "there"]),
        # The array that the choice gave on the bar before: ``under`` on the first bar.
        ("str.tostring((close > 1.7 ? prices : under)[1])", ["-", "[-1.5]", "[2, 0.25, -2]"]),
    ]
    calls = [f'bar_index == 0 ? "-" : {call}' if texts[0] == "-" else call for call, texts in rows]
    result = transpile_full(HEADER + """\
prices = array.from(close, close / 8)
under = array.from(-close)
words = array.from("a", str.tostring(close))
grid = matrix.new<float>(1, 2, close)
before = prices[1]
show(v) => str.tostring(v)
missing(v) => na(v)
""" + "".join(f"row{n} = {call}\n" for n, call in enumerate(calls)) + """\
prices.push(-close)
words.set(0, "b")
grid.set(0, 1, -close)
""")
    driver = r'''
#include <iostream>
struct TextStrategy : GeneratedStrategy {
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::cout << ROWS << '\n';
    }
};
int main() {
    TextStrategy strategy;
    Bar bars[] = {{1.5, 1.5, 1.5, 1.5, 1.0, 0},
                  {2.0, 2.0, 2.0, 2.0, 1.0, 60000},
                  {3.0, 3.0, 3.0, 3.0, 1.0, 120000}};
    strategy.run(bars, 3, "1", "1");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
}
'''.replace("ROWS", " << '\\t' << ".join(f"row{n}" for n in range(len(rows))))
    output = run_emitted_tu(result["cpp"], driver, opt="-O0", label="text of an earlier array")
    assert [line.split("\t") for line in output.splitlines()] == [
        list(texts) for texts in zip(*(texts for _, texts in rows))]
    # A warning would say that an element of today's array was read instead.
    assert not {"PF-W2003", "PF-W5012"} & {d.code for d in result["diagnostics"]}


def test_a_number_placeholder_stops_on_an_array():
    cpp = transpile(HEADER + 'text = str.format("{0,number,#.#}", array.from(1.234, 2.0))\n')
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 60000};
    strategy.run(&bar, 1);
    std::cout << strategy.last_error();
}
'''
    # TradingView accepts this pattern and stops when it sees the argument.
    assert run_emitted_tu(cpp, driver, opt="-O0", label="number placeholder") == (
        "Cannot format given Object as a Number")


def test_a_log_placeholder_takes_the_same_array_as_str_format():
    cpp = transpile(HEADER + 'prices = array.from(1.5, 2.0)\nlog.info("{0}", prices)\n')
    driver = r'''
#include <unistd.h>
int main() {
    if (dup2(STDOUT_FILENO, STDERR_FILENO) < 0) return 1;
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 60000};
    strategy.run(&bar, 1);
}
'''
    # TradingView's log functions with arguments follow str.format.
    output = run_emitted_tu(cpp, driver, opt="-O0", label="logging an array")
    assert "[INFO] [1.5, 2.0]" in output.splitlines()


def test_an_array_in_a_request_uses_the_requested_bar():
    cpp = transpile(HEADER + (
        'hourText = request.security(syminfo.tickerid, "60", '
        'str.format("{0}", array.from(open, close)), lookahead=barmerge.lookahead_on)\n'
        'hourValues = request.security(syminfo.tickerid, "60", '
        'array.from(open, close), lookahead=barmerge.lookahead_on)\n'
        'chartText = str.tostring(hourValues)\n'))
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bars[] = {{1.5, 1.5, 1.5, 1.5, 1.0, 0},
                  {1.6, 1.6, 1.6, 1.6, 1.0, 900000},
                  {1.7, 1.7, 1.7, 1.7, 1.0, 1800000},
                  {2.0, 2.0, 2.0, 2.0, 1.0, 2700000}};
    strategy.run(bars, 4, "15", "15");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    std::cout << strategy.hourText << '\n' << strategy.chartText;
}
'''
    # The hour opens at 1.5 and closes at 2.0. The last quarter opens at 2.0.
    output = run_emitted_tu(cpp, driver, opt="-O0", label="requested array text")
    assert output.splitlines() == ["[1.5, 2.0]", "[1.5, 2]"]


def test_whole_numbers_in_a_lower_timeframe_array():
    cpp = transpile(HEADER + """\
samples = request.security_lower_tf(syminfo.tickerid, "1", int(close))
joinedText = samples.join("|")
plainText = str.tostring(samples)
messageText = str.format("{0}", samples)
""")
    # Supply the requested values before the chart reads them. TradingView
    # writes the same integers with and without brackets, even when the
    # converter keeps the requested values in a floating point accumulator.
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    strategy._req_sec_lower_tf_0 = {5, -3, 1234567};
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 60000};
    strategy.on_source_bar(bar);
    std::cout << strategy.joinedText << '\n' << strategy.plainText << '\n' << strategy.messageText;
}
'''
    output = run_emitted_tu(cpp, driver, opt="-O0", label="requested integers")
    assert output.splitlines() == ["5|-3|1234567", "[5, -3, 1234567]", "[5, -3, 1234567]"]


@pytest.mark.parametrize("declarations, call, kind", [
    # TradingView refuses both when the script is saved.
    ("", 'str.format("{0}", array.from(color.red))', "array<color>"),
    ("", 'str.format("{0}", matrix.new<float>(2, 1, 2.0))', "matrix<float>"),
    # The same limit on element types excludes drawing handles and records.
    ("", "str.tostring(array.new<line>())", "array<line>"),
    ("type Item\n    float amount\n", "str.tostring(array.new<Item>())", "array<Item>"),
])
def test_an_unsupported_collection_is_named_at_the_call(declarations, call, kind):
    source = HEADER + declarations + f"text = {call}\n"
    with pytest.raises(CompileError) as caught:
        transpile(source)
    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.location.line == len(source.splitlines())
    assert diagnostic.location.col > 1
    assert diagnostic.code == "PF-E2095"
    assert call.split("(")[0] in diagnostic.message
    assert kind in diagnostic.message
