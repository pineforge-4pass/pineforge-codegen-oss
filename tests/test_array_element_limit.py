"""A list holds 100,000 entries; the call that would add one more stops the run.

TradingView stops there in the call itself, also when the script would shorten
the list right after it: code RE10043, "Array is too large. Maximum size is
100000." (recorded on 2026-12-22 for array.new, push, insert, unshift, concat).
The caller of a run can set another number, or 0 for a list without an end.
"""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.run_stops import LIST_ROOM_CPP
from tests._compile import run_emitted_tu


WORDS = "Array is too large. Maximum size is 100000."
STOP = 'pine_runtime_limit {"limit":"array_elements","max":100000} ' + WORDS

LISTS = '''var numbers = array.new<float>()
var flags = array.new<bool>()
var words = array.new<string>()
var one = array.from(1.0)
push_number(float value) =>
    numbers.push(value)
    numbers.size()
unshift_number(float value) =>
    numbers.unshift(value)
    numbers.size()
insert_number(float value) =>
    numbers.insert(50000, value)
    numbers.size()
concat_number() =>
    numbers.concat(one)
    numbers.size()
push_flag(bool value) =>
    flags.push(value)
    flags.size()
push_word(string value) =>
    words.push(value)
    words.size()
insert_word(string value) =>
    words.insert(50000, value)
    words.size()
new_numbers(int count) =>
    created = array.new<float>(count, 1.0)
    created.size()
armed = input.bool(false)
if armed
    push_number(1.0)
    unshift_number(1.0)
    insert_number(1.0)
    concat_number()
    push_flag(true)
    push_word("x")
    insert_word("x")
    new_numbers(1)
'''
# The function, the list it makes longer, and one entry of that list.
PLACES = [
    ("push_number", "numbers", "1.0"), ("unshift_number", "numbers", "1.0"),
    ("insert_number", "numbers", "1.0"), ("concat_number", "numbers", ""),
    ("push_flag", "flags", "true"),
    ("push_word", "words", 'std::string("x")'), ("insert_word", "words", 'std::string("x")'),
]
KINDS = {
    # The header's own argument, the kind's own lines, the text only its translation has.
    "a_plain_list": ("", "", "numbers.push_back("),
    "written_down_for_going_back": (
        ", calc_on_order_fills=true", "", "this->_pf_array_journal.push(numbers, "),
    "its_past_is_read": (
        "", "older = na(numbers[3]) or na(flags[3]) or na(words[3]) ? 0 : 1\n",
        "this->_pf_collection_hist_numbers.writer(this->_pf_history_versions).push(numbers, "),
    "a_slice_and_a_joined_list": (
        "", '''push_slice(float value) =>
    part = numbers.slice(0, numbers.size())
    part.push(value)
    part.size()
insert_slice(float value) =>
    part = numbers.slice(0, numbers.size())
    part.insert(50000, value)
    part.size()
join_numbers() =>
    joined = numbers.concat(one)
    joined.size()
if armed
    push_slice(1.0)
    insert_slice(1.0)
    join_numbers()
''', "class _PFSliceArray {"),
    "a_field": (
        "", '''type Holder
    array<float> values
var holder = Holder.new(array.new<float>())
fill_field(int count) =>
    holder.values := array.new<float>(count, 1.0)
    holder.values.size()
push_field(float value) =>
    holder.values.push(value)
    holder.values.size()
if armed
    fill_field(1)
    push_field(1.0)
''', "_pf_udt_Holder"),
}
OWN_PLACES = {
    "a_slice_and_a_joined_list": [
        ("push_slice", "numbers", "1.0"), ("insert_slice", "numbers", "1.0"),
        ("join_numbers", "numbers", ""),
    ],
}
# Each block has its size in front of it, in room that keeps its alignment.
COUNTED_MEMORY = r'''
#include <cassert>
#include <iostream>
#include <new>
static size_t held_bytes = 0;
static size_t most_bytes = 0;
constexpr size_t kFront = 16;
void* operator new(std::size_t size) {
    char* block = static_cast<char*>(std::malloc(size + kFront));
    if (!block) throw std::bad_alloc();
    *reinterpret_cast<std::size_t*>(block) = size;
    held_bytes += size;
    if (held_bytes > most_bytes) most_bytes = held_bytes;
    return block + kFront;
}
void operator delete(void* value) noexcept {
    if (!value) return;
    char* block = static_cast<char*>(value) - kFront;
    held_bytes -= *reinterpret_cast<std::size_t*>(block);
    std::free(block);
}
void operator delete(void* value, std::size_t) noexcept { operator delete(value); }
void set_limit(const int64_t* maximum) {
    char error[256]{};
    assert(pf_array_elements_limit_set_checked(maximum, error, sizeof(error)) == PF_SETTINGS_OK);
}
// Every list here has room for its entries only, so one more would take at
// least another 7,500 bytes, the packed bools; a stop's text takes a few hundred.
static size_t last_size = 100000;
template <typename Fill, typename Grow>
void place(const char* name, Fill fill, Grow grow) {
    fill(last_size - 1);
    std::cout << name << " " << static_cast<long long>(grow()) << "; ";
    fill(last_size);
    const size_t before = most_bytes = held_bytes;
    try {
        const auto size = static_cast<long long>(grow());
        std::cout << "no stop at " << size << "\n";
    } catch (const std::exception& error) {
        const size_t rise = most_bytes - before;
        const auto failure = ::pineforge::classify_run_failure(error);
        if (rise > 4096) std::cout << rise << " bytes more; ";
        std::cout << ::pineforge::run_failure_code_name(failure.code) << " "
                  << (failure.args ? *failure.args : "no args") << " " << error.what() << "\n";
    }
}
'''


@pytest.mark.parametrize("kind", KINDS)
def test_every_way_to_make_a_list_longer_ends_at_the_limit(kind):
    argument, lines, text = KINDS[kind]
    cpp = transpile(f'//@version=6\nstrategy("limit"{argument})\n' + LISTS + lines)
    assert text in cpp
    places = [*PLACES, *OWN_PLACES.get(kind, ())]
    calls = "".join(f'''
    place("{function}", [&](size_t count) {{
        strategy.{name}.assign(count, {value or "1.0"});
        strategy.{name}.shrink_to_fit();
        strategy.snapshot_script_state();
    }}, [&] {{ return strategy.{function}({value}); }});'''
                    for function, name, value in places)
    # A new list has nothing to fill; it is asked for the full size, then for one more.
    calls += '''
    size_t wanted = 0;
    place("new_numbers", [&](size_t count) { wanted = count + 1; },
          [&] { return strategy.new_numbers(static_cast<int>(wanted)); });'''
    if kind == "a_field":
        calls += '''
    place("push_field", [&](size_t count) { strategy.fill_field(static_cast<int>(count)); },
          [&] { return strategy.push_field(1.0); });'''
    # A strategy keeps the number it was made with: none given, 60,000, and no end.
    driver = COUNTED_MEMORY + '''
int main() {
  for (const int64_t maximum : {-1, 60000, 0}) {
    set_limit(maximum < 0 ? nullptr : &maximum);
    GeneratedStrategy strategy;
    set_limit(nullptr);
    last_size = maximum > 0 ? maximum : 100000;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    assert(strategy.last_error().empty());''' + calls + "\n  }\n}\n"
    names = [function for function, _, _ in places] + ["new_numbers"]
    names += ["push_field"] if kind == "a_field" else []
    output = run_emitted_tu(cpp, driver, opt="-O0", label=kind)
    assert output.splitlines() == [
        *(f"{name} 100000; {STOP}" for name in names),
        *(f"{name} 60000; {STOP.replace('100000', '60000')}" for name in names),
        *(f"{name} 100000; no stop at 100001" for name in names),
    ]


def test_an_engine_without_the_setting_leaves_the_end_in_the_text():
    cpp = transpile('//@version=6\nstrategy("limit")\n' + LISTS
                    + KINDS["a_slice_and_a_joined_list"][1])
    # Such an engine doesn't name the feature. The caller's 60,000 shows that
    # the program doesn't ask for a number then.
    assert cpp.count(LIST_ROOM_CPP) == 1
    cpp = cpp.replace(LIST_ROOM_CPP, "#undef PINEFORGE_HAS_LIST_LIMITS_V1\n" + LIST_ROOM_CPP)
    driver = COUNTED_MEMORY + '''
int main() {
    const int64_t maximum = 60000;
    set_limit(&maximum);
    GeneratedStrategy strategy;
    set_limit(nullptr);
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    assert(strategy.last_error().empty());
    const auto fill = [&](size_t count) { strategy.numbers.assign(count, 1.0); };
    place("push_number", fill, [&] { return strategy.push_number(1.0); });
    place("join_numbers", fill, [&] { return strategy.join_numbers(); });
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O0", label="older engine").splitlines() == [
        f"push_number 100000; {STOP}", f"join_numbers 100000; {STOP}"]


def test_a_lower_timeframe_list_ends_at_the_limit():
    """The request adds one entry for each requested bar inside the chart's bar."""
    cpp = transpile('//@version=6\nstrategy("limit")\n'
                    'parts = request.security_lower_tf(syminfo.tickerid, "1", close)\n'
                    '[highs, up] = request.security_lower_tf(syminfo.tickerid, "1", [high, close > open])\n'
                    "plot(parts.size() + highs.size() + up.size())\n")
    # The chart's bar stays open, so the lists keep the entries they are given here.
    for request in (0, 1):
        opening = f"if (security_lower_tf_sub_bar_index({request}) == 0)"
        assert cpp.count(opening) == 1
        cpp = cpp.replace(opening, "if (false)")
    driver = COUNTED_MEMORY + '''
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    auto& highs = std::get<0>(strategy._req_sec_lower_tf_1);
    auto& up = std::get<1>(strategy._req_sec_lower_tf_1);
    place("one value", [&](size_t count) {
        strategy._req_sec_lower_tf_0.assign(count, 1.0);
        strategy._req_sec_lower_tf_0.shrink_to_fit();
    }, [&] { strategy._eval_security_0(bar, true); return strategy._req_sec_lower_tf_0.size(); });
    place("two values", [&](size_t count) {
        highs.assign(count, 1.0);
        highs.shrink_to_fit();
        up.assign(count, true);
        up.shrink_to_fit();
    }, [&] { strategy._eval_security_1(bar, true); return highs.size(); });
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O0", label="lower timeframe").splitlines() == [
        f"one value 100000; {STOP}", f"two values 100000; {STOP}"]


def test_the_check_reads_a_list_that_a_call_makes_only_once():
    cpp = transpile('''//@version=6
strategy("limit")
var calls = array.new<int>()
made() =>
    calls.push(1)
    array.new<float>(2, 0.0)
array.push(made(), 1.0)
made_lists = calls.size()
''')
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    std::cout << strategy.last_error() << strategy.made_lists;
}
'''
    assert run_emitted_tu(cpp, driver, opt="-O0", label="list of a call") == "1"


@pytest.mark.parametrize("body, checks", [
    ("a = array.new<float>()\na.push(close)\na.push(open)\n", 1),
    # These read, move or drop entries; none of them makes a list longer.
    ("a = array.from(1.0, 2.0)\na.set(0, close)\na.sort()\na.pop()\nplot(a.size())\n", 0),
    ("plot(close)\n", 0),
])
def test_the_check_is_defined_once_and_only_where_a_list_can_grow(body, checks):
    assert transpile('//@version=6\nstrategy("limit")\n' + body).count(LIST_ROOM_CPP) == checks
