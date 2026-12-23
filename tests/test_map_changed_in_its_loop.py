"""A map pair loop checks its keys at the next pair and reads each value live."""

import json

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


SOURCE = '''//@version=6
strategy("Changing a map in its own loop")
type Shelf
    map<string, int> items
addKey(map<string, int> target) =>
    target.put("e", 50)
change = input.string("replace", "Change")
var string seen = ""
var int passes = 0
var int finalSize = -1
var int otherSize = -1
if bar_index == 10
    pairs = map.new<string, int>()
    pairs.put("a", 10)
    pairs.put("b", 20)
    pairs.put("c", 30)
    pairs.put("d", 40)
    other = map.new<string, int>()
    if change == "field"
        shelf = Shelf.new(pairs)
        for [key, _] in shelf.items
            if key == "b"
                shelf.items.clear()
            passes += 1
    else
        for [k, v] in pairs
            seen += k + ":" + str.tostring(v) + " "
            if change == "insert"
                pairs.put(k + "!", v)
            if k == "b"
                if change == "replace"
                    pairs.put("d", 77)
                if change == "remove last"
                    pairs.remove("d")
                if change == "remove first"
                    pairs.remove("a")
                if change == "remove current"
                    pairs.remove(k)
                if change == "clear"
                    pairs.clear()
                if change == "function"
                    addKey(pairs)
                if change == "nested"
                    for [inner, _] in pairs
                        pairs.remove(inner)
                        passes += 1
                if change == "other"
                    other.put(k, v)
            passes += 1
    finalSize := pairs.size()
    otherSize := other.size()
plot(passes)
'''

# TradingView's map loop recordings: replacing d on the second pass shows 77
# on the fourth. Adding a key, any of the three removals and clear all give
# this code and this exact text on bar 10. The stack points to the loop.
STOP = (
    "RE10057|10|Error on bar 10: Cannot modify a map while iterating over its key-value "
    "pairs with a `for...in` loop. Loop through a `copy()` of the map or its `keys()` "
    "array, or use a `for` or `while` loop instead."
)
EXPECTED = {
    "replace": "a:10 b:20 c:30 d:77 |4|4|0",
    "insert": f"1|{STOP}",
    "remove last": f"2|{STOP}",
    "remove first": f"2|{STOP}",
    "remove current": f"2|{STOP}",
    "clear": f"2|{STOP}",
    # Derived from map identity and next-pair timing. The nested loop finishes
    # one inner pass after the first outer pass. Only 'other' gains a key.
    "function": f"2|{STOP}",
    "nested": f"2|{STOP}",
    "other": "a:10 b:20 c:30 d:40 |4|4|1",
    "field": f"2|{STOP}",
}

DRIVER = r'''
#include <iostream>

// Read the provider code on the exception and let the engine handle the stop.
struct Walk : GeneratedStrategy {
    const char* code = "";
    std::int64_t stopped_at = -1;
    void on_source_bar(const Bar& bar) override {
        try {
            GeneratedStrategy::on_source_bar(bar);
        } catch (const pineforge::MapIterationError& error) {
            code = error.code;
            stopped_at = error.bar_index;
            throw;
        }
    }
};

int main() {
    Bar bars[11];
    for (int i = 0; i < 11; ++i)
        bars[i] = Bar{100, 101, 99, 100, 1, 1700000000000LL + i * 60000};
    for (const char* change : {@CHANGES@}) {
        Walk strategy;
        strategy.set_input("Change", change);
        strategy.run(bars, 11, "1", "1");
        if (strategy.last_run_status() == 1) {
            std::cout << strategy.passes << '|' << strategy.code << '|'
                      << strategy.stopped_at << '|' << strategy.last_error() << '\n';
        } else {
            std::cout << strategy.seen << '|' << strategy.passes << '|'
                      << strategy.finalSize << '|' << strategy.otherSize << '\n';
        }
    }
}
'''


@pytest.fixture(scope="module")
def walked():
    changes = ", ".join(json.dumps(name) for name in EXPECTED)
    output = run_emitted_tu(
        transpile(SOURCE), DRIVER.replace("@CHANGES@", changes),
        opt="-O0", label="map changed in its own loop",
    )
    return dict(zip(EXPECTED, output.splitlines(), strict=True))


@pytest.mark.parametrize("change", EXPECTED)
def test_map_pair_loop(change, walked):
    assert walked[change] == EXPECTED[change]
