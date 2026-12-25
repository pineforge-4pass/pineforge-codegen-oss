"""Array IDs at declaration, assignment, call and rollback boundaries."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.object_memory import without_object_memory
from pineforge_codegen.collection_history import NA_ARRAY_MESSAGE
from tests._compile import run_emitted_tu
from tests._e2e import reference_codegen, transpile_json
from tests._legacy_cpp import SETTER_STATUS, without_host_class_read
from tests._numeric_expected import prior_array_index_checks
from tests._saved_state import without_saved_state


HEADER = '//@version=6\nstrategy("Array IDs")\n'
BARS = r"""
#include <iostream>
int main() {
    pineforge::Bar bars[] = {
        {10, 14,  9, 11, 1,      0}, {11, 15, 10, 12, 1,  60000},
        {12, 16, 11, 13, 1, 120000}, {13, 17, 12, 14, 1, 180000},
        {14, 18, 13, 15, 1, 240000}, {15, 19, 14, 16, 1, 300000},
    };
"""


def _observe(body, *, count=2, header=HEADER, output="s.observed"):
    # Read the public result on each bar, including the bars before a rebind.
    driver = BARS + f"""
    for (int n = 1; n <= {count}; ++n) {{
        GeneratedStrategy s;
        s.run(bars, n, "1", "1");
        if (!s.last_error().empty()) {{
            std::cerr << s.last_error();
            return 1;
        }}
        std::cout << {output} << '\\n';
    }}
}}
"""
    return run_emitted_tu(
        transpile(header + body), driver, opt="-O0", label="array IDs",
    ).splitlines()


def test_missing_array_guard_on_six_bars():
    # TradingView: only even bars read close; odd bars take the guard.
    assert _observe("""array<float> x = na
if bar_index % 2 == 0
    x := array.from(close)
value = na(x) ? -1.0 : array.get(x, 0)
if bar_index == 3
    strategy.entry("long", strategy.long, comment = str.tostring(value))
""", count=6, output="s.value") == ["11", "-1", "13", "-1", "15", "-1"]


@pytest.mark.parametrize("choice", [
    # TradingView: selecting na passes a missing ID, even beside a live array.
    "bar_index == 0 ? items : na",
    # Pine selections give the value of their last expression or na on a miss.
    "if bar_index == 0\n    items\nelse\n    na",
    "switch bar_index\n    0 => items",
])
def test_selected_id(choice):
    assert _observe(f"""items = array.from(close)
array<float> picked = {choice}
observed = na(picked) ? -1 : picked.size()
""") == ["1", "-1"]


def test_argument_preserves_missing_id():
    # TradingView: the function can test its parameter before reading it.
    assert _observe("""measure(array<float> v) => na(v) ? na : v.size()
items = array.from(close)
answer = measure(bar_index == 0 ? items : na)
observed = na(answer) ? -1 : answer
""") == ["1", "-1"]


def test_function_can_return_a_missing_id():
    # Pine functions return the selected ID, including na.
    assert _observe("""make(bool present) => present ? array.from(close) : na
array<float> result = make(bar_index == 0)
observed = na(result) ? -1 : result.size()
""") == ["1", "-1"]


def test_nullable_result_keeps_its_id_in_a_tuple():
    # A tuple passes on the ID, including on the bar without an array.
    assert _observe("""pair(bool present) =>
    a = present ? array.from(close) : na
    [a, close]
[values, price] = pair(bar_index == 1)
observed = na(values) ? -1 : values.size()
""") == ["-1", "1"]


def test_forwarded_id_does_not_change_a_shadowed_array():
    # The missing argument passes through both functions. The outer variable
    # of the same name always has a present, empty array.
    assert _observe("""var a = array.new<float>()
pass_on(array<float> a) => a
choose(bool present) =>
    array<float> a = na
    if present
        a := array.from(close)
    pass_on(a)
result = pass_on(choose(bar_index == 1))
observed = (na(result) ? -1 : result.size()) + a.size()
""") == ["-1", "1"]


def test_guard_can_read_a_choice_without_a_variable():
    # Pine's na() tests the selected ID without asking for its elements.
    assert _observe("""observed = na(bar_index == 0 ? array.new<float>() : na) ? 1 : 0
""") == ["0", "1"]


def test_field_can_give_a_missing_id_without_accessing_the_array():
    # Pine reference fields default to na; binding an ID is not a method call.
    assert _observe("""type Holder
    array<string> words
h = Holder.new()
array<string> words = h.words
if bar_index == 1
    words := array.from("text")
observed = na(words) ? -1 : str.length(words.get(0))
""") == ["-1", "4"]


def test_empty_is_present_until_explicitly_rebound():
    # Pine constructors allocate IDs; removing the last element keeps the ID.
    assert _observe("""array<int> a = array.new<int>()
array<int> b = array.new<int>(0)
a.push(1)
a.pop()
b.push(1)
b.clear()
if bar_index == 1
    a := na
    b := na
observed = (na(a) ? 1 : a.size()) + (na(b) ? 2 : b.size())
""") == ["0", "3"]


@pytest.mark.parametrize("operation", [
    "n = x.size()", "v = array.get(x, 0)", "x.push(1.0)",
    "for v in x\n    count += 1",
])
def test_missing_id_stops_the_run(operation):
    # Pine's array error: access to a missing ID stops before the next write.
    cpp = transpile(HEADER + f"""array<float> x = na
var int count = 0
{operation}
count += 1
""")
    output = run_emitted_tu(cpp, BARS + r"""
    GeneratedStrategy s;
    s.run(bars, 2, "1", "1");
    std::cout << s.last_run_status() << ' ' << pineforge::run_failure_code_of(s)
              << ' ' << s.count << '\n' << s.last_error();
}
""", opt="-O0", label="missing array access")
    status, message = output.split("\n", 1)
    assert status == "1 pine_na_reference 0"
    assert NA_ARRAY_MESSAGE in message


def test_persistent_and_fresh_declarations():
    # Pine var initializes once; a plain declaration runs on every bar.
    assert _observe("""type Item
    int number
var array<Item> kept = na
array<Item> fresh = na
if bar_index == 0
    kept := array.new<Item>()
    kept.push(Item.new(7))
    fresh := array.new<Item>()
observed = (na(kept) ? 0 : kept.get(0).number) + (na(fresh) ? 10 : 0)
""") == ["7", "17"]


def test_element_family_does_not_determine_the_id():
    # Pine array IDs can be missing even for bool and drawing elements.
    assert _observe("""array<bool> flags = na
array<color> shades = na
array<line> segments = na
array<label> notes = na
array<box> regions = na
if bar_index == 1
    flags := array.new<bool>()
    shades := array.new<color>()
    segments := array.new<line>()
    notes := array.new<label>()
    regions := array.new<box>()
observed = (na(flags) ? 1 : 0) + (na(shades) ? 1 : 0) + (na(segments) ? 1 : 0) + (na(notes) ? 1 : 0) + (na(regions) ? 1 : 0)
""") == ["5", "0"]


def test_tick_rollback_restores_id_and_elements():
    # Pine rollback: each tick starts with the committed var, but varip accumulates.
    # Request history ticks too so these bars really have more than one price.
    header = ('//@version=6\nstrategy("Tick IDs", calc_on_every_tick = true, '
              'calc_on_every_history_tick = true)\n')
    assert _observe("""var array<float> kept = na
varip array<float> ticks = na
varip int calls = 0
varip int mistakes = 0
if na(ticks)
    ticks := array.new<float>()
ticks.push(close)
calls += 1
if bar_index == 0
    if not na(kept)
        mistakes += 1
    kept := array.from(7.0)
else
    if na(kept) or kept.size() != 1 or kept.get(0) != 7.0
        mistakes += 1
    kept.push(close)
    kept := na
observed = calls > bar_index + 1 and ticks.size() == calls and mistakes == 0 ? 1 : 0
""", header=header) == ["1", "1"]


@pytest.mark.parametrize("kind", ["matrix<float>", "map<string, float>"])
def test_other_collection_ids(kind):
    # Pine maps and matrices also accept an explicit missing ID.
    assert _observe(f"""{kind} m = na
observed = na(m) ? 1 : 0
""") == ["1", "1"]


def test_arrays_that_are_always_present_keep_their_cpp(tmp_path):
    # Compare the complete translation units with the last generator before
    # nullable variables, including its ordinary vector and shared name paths.
    base = "f87569c9b128dd1bea0eb926cc94c0bc70d03edd"
    reference = reference_codegen(base)
    if reference is None:
        pytest.skip(f"NOT COMPARED: {base} is not in this checkout's history")
    for body in (
        "var a = array.new<float>()\na.push(close)\nplot(a.size())\n",
        "a = array.from(1)\nb = a\nb.push(2)\nplot(a.size())\n",
        "type Holder\n    array<float> items\nh = Holder.new(array.from(close))\n"
        "plot(h.items.get(0))\n",
    ):
        script = tmp_path / "array.pine"
        script.write_text(HEADER + body, encoding="utf-8")
        before = transpile_json(script, reference, order_forms=True)
        after = transpile_json(script, order_forms=True)
        assert before.get("ok") and after.get("ok"), (
            "NOT COMPARED", before.get("diagnostics"), after.get("diagnostics"))
        assert before.get("cpp") and after.get("cpp"), (
            "NOT COMPARED", bool(before.get("cpp")), bool(after.get("cpp")))
        # An index outside an array stops with TradingView's words since.
        # expectation corrected: the whole text -> the text without what a live run saves of
        # the script, because that changes nothing it computes (tests/_saved_state.py).
        # expectation corrected: the receipt's whole list -> the list without the host class,
        # because it is written from the headers now and names the class itself.
        after_cpp = prior_array_index_checks(without_host_class_read(
            without_saved_state(after["cpp"]))).replace(SETTER_STATUS, "", 1)
        # expectation corrected: the whole text -> the strategy's class where two names share an
        # array, because fd04a46b changed the support before it: the names last for all
        # calculations of a bar, as recorded on TradingView.
        begin = "class GeneratedStrategy : public " if "b = a\n" in body else "#include "
        # expectation corrected: both texts whole -> both without what frees a script's
        # objects, because an object that a loop makes goes while the calculation runs now.
        ours, earlier = (without_object_memory(text[text.index(begin):])
                         for text in (after_cpp, before["cpp"]))
        assert ours == earlier, body
