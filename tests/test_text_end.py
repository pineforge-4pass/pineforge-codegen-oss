"""A script's text holds 40,960 units; the call that would make a longer one stops the run.

TradingView stops there with these words (recorded on 2026-12-22 for ``+``,
str.replace_all, array.join and str.repeat). It counts as str.length does: a letter
of one, two or three bytes is one unit, a sign outside the basic plane is two.
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_array_element_limit import COUNTED_MEMORY


CODE = 'pine_runtime_limit {"limit":"string_length","max":40960}'
WORDS = "String is too long 40961, max allowed length is 40960."
REPEAT_WORDS = ("Cannot create a single string that repeats the `{}` string {} times. The "
                "resulting string exceeds the maximum allowed length of 40960 characters.")

WAYS = '''//@version=6
strategy("texts")
type Holder
    string kept = ""
var holder = Holder.new()
var words = array.new<string>()
var numbers = array.new<float>()
count_units(string whole) => str.length(whole)
add_text(string first, string more) => first + more
grow_text(string first, string more) =>
    string grown = first
    grown += more
    grown
grow_field(string first, string more) =>
    holder.kept := first
    holder.kept += more
    holder.kept
repeat_text(string whole, int times) => str.repeat(whole, times)
repeat_between(string whole, int times, string between) => str.repeat(whole, times, between)
replace_all_text(string whole, string part, string other) => str.replace_all(whole, part, other)
replace_first(string whole, string part, string other) => str.replace(whole, part, other)
replace_one(string whole, string part, string other) => str.replace(whole, part, other, 0)
format_text(string first, string more) => str.format("{0}{1}", first, more)
format_many(string whole) => str.format("@MANY@", whole)
join_words(string between) => array.join(words, between)
join_numbers(string between) => array.join(numbers, between)
armed = input.bool(false)
if armed
    count_units("x")
    add_text("x", "x")
    grow_text("x", "x")
    grow_field("x", "x")
    repeat_text("x", 1)
    repeat_between("x", 1, "x")
    replace_all_text("x", "x", "x")
    replace_first("x", "x", "x")
    replace_one("x", "x", "x")
    format_text("x", "x")
    format_many("x")
    join_words("x")
    join_numbers("x")
'''.replace("@MANY@", "{0}" * 100)

WAYS_DRIVER = COUNTED_MEMORY + r'''
std::string letters(const std::string& letter, int count) {
    std::string text;
    text.reserve(letter.size() * static_cast<size_t>(count));
    while (count-- > 0) text += letter;
    return text;
}
std::string with(std::string text, const std::string& more) {
    text += more;
    return text;
}
// A star for each byte of a letter that is not plain ASCII.
std::string starred(std::string text) {
    for (char& byte : text)
        if (static_cast<unsigned char>(byte) >= 0x80) byte = '*';
    return text;
}
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    assert(strategy.last_error().empty());
    // Shows the length of the text a call makes, or its stop. Gives the memory it took.
    const auto call = [&](auto make, bool show_words) -> size_t {
        const size_t before = most_bytes = held_bytes;
        size_t taken = 0;
        try {
            const std::string text = make();
            taken = most_bytes - before;
            std::cout << static_cast<long long>(strategy.count_units(text)) << "; ";
        } catch (const std::exception& error) {
            taken = most_bytes - before;
            const auto failure = ::pineforge::classify_run_failure(error);
            std::cout << ::pineforge::run_failure_code_name(failure.code) << " "
                      << (failure.args ? *failure.args : "no args");
            if (show_words) std::cout << " " << starred(error.what());
        }
        return taken;
    };
    // The longest text of a way, then one letter more. A stop may take a little
    // memory for its words, not another text.
    const auto ends = [&](const char* name, bool show_words, auto make) {
        std::cout << name << " ";
        const size_t last = call([&] { return make(std::string()); }, show_words);
        const size_t more = call([&] { return make(std::string("x")); }, show_words);
        if (more > last + 1024) std::cout << "; " << more - last << " bytes more";
        std::cout << "\n";
    };
    for (const std::string letter : {"x", "\xC3\xA9", "\xE4\xB8\xAD", "\xF0\x9F\x98\x80"}) {
        const int units = letter.size() == 4 ? 2 : 1;
        const int full = 40960 / units;
        const auto some = [&](int count) { return letters(letter, count); };
        std::cout << "letters of " << letter.size() << "\n";
        ends("add", true, [&](const std::string& more) {
            return strategy.add_text(some(full - 1), with(letter, more)); });
        ends("grow", true, [&](const std::string& more) {
            return strategy.grow_text(some(full - 1), with(letter, more)); });
        ends("grow_field", true, [&](const std::string& more) {
            return strategy.grow_field(some(full - 1), with(letter, more)); });
        // 10 finds: 10 * 1,000 + (full - 10,000). One find: 1,000 + (full - 1,000).
        ends("replace_all", true, [&](const std::string& more) {
            return strategy.replace_all_text(
                with(with(letters("-", 10), some(full - 10000)), more), "-", some(1000)); });
        ends("replace_first", true, [&](const std::string& more) {
            return strategy.replace_first(
                with(with("-", some(full - 1000)), more), "-", some(1000)); });
        ends("replace_one", true, [&](const std::string& more) {
            return strategy.replace_one(
                with(with("-", some(full - 1000)), more), "-", some(1000)); });
        ends("format", true, [&](const std::string& more) {
            return strategy.format_text(with(some(full - 1), more), letter); });
        // 5,000 + 1 + (full - 5,002) + 1 + what is more.
        ends("join_words", true, [&](const std::string& more) {
            strategy.words = {some(5000), some(full - 5002), more};
            return strategy.join_words(letter); });
        // "1.0" twice: 6 units. expectation corrected: 1.000000 -> 1.0, because TradingView
        // joins a float without the zeros it doesn't need (recorded on 2026-12-23).
        ends("join_numbers", true, [&](const std::string& more) {
            strategy.numbers.assign(2, 1.0);
            return strategy.join_numbers(with(some(full - 6 / units), more)); });
        ends("repeat", true, [&](const std::string& more) {
            return strategy.repeat_text(letter, full + static_cast<int>(more.size())); });
    }
    // 13,654 + 2 * 13,653 = 40,960 and 20,481 + 20,480 = 40,961.
    ends("repeat_between", false, [&](const std::string& more) {
        return more.empty() ? strategy.repeat_between("x", 13654, "--")
                            : strategy.repeat_between("x", 20481, "-"); });

    // A hundred times 40,000 letters. The stop comes before memory is taken for them.
    std::cout << "far\n";
    const std::string page = letters("x", 40000);
    const auto far_past = [&](const char* name, auto make) {
        std::cout << name << " ";
        const size_t taken = call(make, false);
        if (taken > 400000) std::cout << "; " << taken << " bytes";
        std::cout << "\n";
    };
    strategy.numbers.assign(101, 1.0);
    far_past("repeat", [&] { return strategy.repeat_text(page, 100); });
    far_past("repeat_between", [&] { return strategy.repeat_between("x", 101, page); });
    far_past("replace_all", [&] {
        return strategy.replace_all_text(letters("-", 100), "-", page); });
    far_past("format", [&] { return strategy.format_many(page); });
    far_past("join", [&] { return strategy.join_numbers(page); });
}
'''


@pytest.fixture(scope="module")
def ways() -> tuple[list[str], list[str]]:
    """What each way gives at the end and one letter past it; then far past it."""
    output = run_emitted_tu(transpile(WAYS), WAYS_DRIVER, opt="-O0", label="texts")
    at_the_end, far = output.split("far\n")
    return at_the_end.splitlines(), far.splitlines()


def test_every_way_to_make_a_text_longer_ends_at_40960_units(ways):
    expected = []
    for size in (1, 2, 3, 4):
        expected.append(f"letters of {size}")
        expected += [
            f"{name} 40960; {CODE} {WORDS}"
            for name in ("add", "grow", "grow_field", "replace_all", "replace_first",
                         "replace_one", "format", "join_words", "join_numbers")
        ]
        letter, times = ("x" if size == 1 else "*" * size), (40961 if size < 4 else 20481)
        expected.append(f"repeat 40960; {CODE} {REPEAT_WORDS.format(letter, times)}")
    expected.append(f"repeat_between 40960; {CODE}")
    assert ways[0] == expected


def test_a_text_far_past_the_end_takes_no_memory(ways):
    assert ways[1] == [f"{name} {CODE}" for name in (
        "repeat", "repeat_between", "replace_all", "format", "join")]


def test_a_text_that_grows_on_every_bar_stops_the_run_on_the_bar_that_passes_the_end():
    cpp = transpile('''//@version=6
strategy("grows")
way = input.int(1, "Way")
var string plain = ""
var string with_a_past = ""
var string doubled = "0123456789"
var int total = 0
total += 1
if way == 1
    plain := plain + "x"
if way == 2
    plain += "x"
if way == 3
    with_a_past += total <= 10 ? str.repeat("x", 4096) : "x"
if way == 4 and total <= 12
    doubled += doubled
if way == 4 and total > 12
    doubled += "x"
older = with_a_past[1]
plot(str.length(older))
''')
    driver = r'''
#include <algorithm>
#include <iostream>
#include <vector>
struct Case { const char* way; int bars; };
int main() {
    for (const Case& row : {Case{"1", 20000}, Case{"1", 200000}, Case{"2", 200000},
                            Case{"3", 20}, Case{"4", 20}}) {
        GeneratedStrategy strategy;
        strategy_set_input(&strategy, "Way", row.way);
        std::vector<Bar> bars;
        for (int i = 0; i < row.bars; ++i)
            bars.push_back(Bar{1.0, 1.0, 1.0, 1.0, 1.0, (i + 1) * 3600000LL});
        strategy.run(bars.data(), row.bars);
        const size_t letters = std::max({
            strategy.plain.size(), strategy.with_a_past[0].size(), strategy.doubled.size()});
        std::cout << row.way << " " << row.bars << ": "
                  << (strategy.last_error().empty() ? "no stop" : strategy.last_error()) << " "
                  << static_cast<long long>(strategy.total) << " bars, " << letters << " letters\n";
    }
}
'''
    # One letter a bar: bar 40,961 has no room. 10 bars of 4,096 letters, and ten
    # letters doubled 12 times, are 40,960 as well.
    assert run_emitted_tu(cpp, driver, opt="-O0", label="grows").splitlines() == [
        "1 20000: no stop 20000 bars, 20000 letters",
        f"1 200000: {WORDS} 40961 bars, 40960 letters",
        f"2 200000: {WORDS} 40961 bars, 40960 letters",
        f"3 20: {WORDS} 11 bars, 40960 letters",
        f"4 20: {WORDS} 13 bars, 40960 letters",
    ]


@pytest.mark.parametrize("statement", ["held := held + held", "held += held"])
def test_a_text_that_grows_inside_a_request_ends_too(statement):
    cpp = transpile(f'''//@version=6
strategy("grows")
grown() =>
    var string held = "0123456789"
    {statement}
    str.length(held)
asked = request.security(syminfo.tickerid, "60", grown())
plot(asked)
''')
    driver = r'''
#include <iostream>
#include <vector>
int main() {
    for (const int count : {12, 20}) {
        GeneratedStrategy strategy;
        std::vector<Bar> bars;
        for (int i = 0; i < count; ++i)
            bars.push_back(Bar{1.0, 1.0, 1.0, 1.0, 1.0, (i + 1) * 3600000LL});
        strategy.run(bars.data(), count, "60", "60");
        std::cout << "[" << strategy.last_error() << "]\n";
    }
}
'''
    # Ten letters doubled 12 times are 40,960; the next hour has no room.
    short, long = run_emitted_tu(cpp, driver, opt="-O0", label="request").splitlines()
    assert short == "[]"
    assert long.startswith("[String is too long ")


def test_a_bare_na_in_str_repeat_is_the_empty_text():
    cpp = transpile('''//@version=6
strategy("texts")
a = str.repeat(na, 3)
b = str.repeat("ab", 2, na)
''')
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    std::cout << strategy.last_error() << "[" << strategy.a << "][" << strategy.b << "]";
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O0", label="na text") == "[][abab]"


def test_an_empty_text_is_repeated_without_counting():
    cpp = transpile('''//@version=6
strategy("texts")
a = str.repeat("", 2147483647)
b = str.repeat("", 2147483647, "")
''')
    driver = r'''
#include <iostream>
#include <unistd.h>
int main() {
    alarm(10);  // two billion steps take longer
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    std::cout << strategy.last_error() << "[" << strategy.a << "][" << strategy.b << "]";
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O0", label="empty text") == "[][]"


def test_the_text_of_str_format_time_may_be_longer():
    # Recorded on TradingView: 45,000 units. The first day of 1970 was a Thursday.
    cpp = transpile('''//@version=6
strategy("texts")
units = str.length(str.format_time(0, str.repeat("EEEE ", 5000), "UTC"))
''')
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    std::cout << "[" << strategy.last_error() << "] " << static_cast<long long>(strategy.units);
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O0", label="long time text") == "[] 45000"


@pytest.mark.parametrize("body, blocks", [
    ('a = "x" + str.tostring(close)\nb = a + a\n', 1),
    ('var string a = ""\na += "x"\n', 1),
    ('a = str.repeat("x", 3)\nb = str.replace_all(a, "x", "y")\n', 1),
    ('a = str.format("{0}", close)\n', 1),
    ('a = array.join(array.from(1.0, 2.0), ",")\n', 1),
    # These add numbers, or read and shorten a text.
    ('var float a = 0.0\na += close + open\nplot(a)\n', 0),
    ('a = str.tostring(close)\nb = str.substring(str.upper(a), 0, 1)\n', 0),
])
def test_the_end_is_defined_once_and_only_where_a_text_grows(body, blocks):
    cpp = transpile('//@version=6\nstrategy("texts")\n' + body)
    assert cpp.count("// text memory: begin\n") == blocks
