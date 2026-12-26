"""A script's array, matrix and map end where the caller of the run says.

Without a word of the caller they end where TradingView ends them: 100,000
elements, 100,000 cells and 50,000 pairs (the map's stop is its RE10070). A
number moves the end, 0 takes it away.
"""

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


SCRIPT = '''//@version=6
strategy("ends")
kind = input.string("array", "Kind", options = ["array", "matrix", "map"])
count = input.int(1, "Count")
held = 0
if kind == "array"
    numbers = array.new<float>(count, 0.0)
    held := numbers.size()
else if kind == "matrix"
    cells = matrix.new<float>(count, 1, 0.0)
    held := cells.rows()
else
    pairs = map.new<int, int>()
    for i = 1 to count
        pairs.put(i, i)
    held := pairs.size()
plot(held)
'''
DRIVER = r'''
#include <cassert>
#include <iostream>
using Setter = int (*)(const int64_t*, char*, size_t);
void run(const char* kind, Setter set, const int64_t* maximum, int count) {
    char error[256]{};
    assert(set(maximum, error, sizeof(error)) == PF_SETTINGS_OK);
    void* strategy = strategy_create(nullptr);
    assert(set(nullptr, error, sizeof(error)) == PF_SETTINGS_OK);
    strategy_set_input(strategy, "Kind", kind);
    strategy_set_input(strategy, "Count", std::to_string(count).c_str());
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    ReportC report{};
    run_backtest(strategy, &bar, 1, &report);
    report_free(&report);
    std::cout << kind << " " << count << ": ";
    const std::string stop = strategy_get_last_error_code(strategy);
    if (stop.empty())
        std::cout << "holds " << static_cast<long long>(
            static_cast<GeneratedStrategy*>(strategy)->held) << "\n";
    else
        std::cout << stop << " " << strategy_get_last_error_args(strategy) << "\n";
    strategy_free(strategy);
}
// One more than the usual end, the same without an end, and one more than 60,000.
void run_past(const char* kind, Setter set, int usual) {
    const int64_t none = 0, other = 60000;
    run(kind, set, nullptr, usual + 1);
    run(kind, set, &none, usual + 1);
    run(kind, set, &other, 60001);
}
// A list that just fits. A map needs no such run: its stop names the pair that
// didn't fit, and so many pairs take a while.
void run_full(const char* kind, Setter set, int usual) {
    const int64_t other = 60000;
    run(kind, set, nullptr, usual);
    run(kind, set, &other, 60000);
}
int main() {
    run_full("array", pf_array_elements_limit_set_checked, 100000);
    run_past("array", pf_array_elements_limit_set_checked, 100000);
    run_full("matrix", pf_matrix_elements_limit_set_checked, 100000);
    run_past("matrix", pf_matrix_elements_limit_set_checked, 100000);
    run_past("map", pf_map_pairs_limit_set_checked, 50000);
}
'''


def test_an_array_a_matrix_and_a_map_end_where_the_caller_says():
    # Filling a map takes a while. On a slow machine the minute that a loop has by
    # default may not be enough.
    cpp = transpile(SCRIPT, loop_timeout_ms=600_000)
    output = run_emitted_tu(cpp, DRIVER, opt="-O2", label="ends of a run")
    assert output.splitlines() == [
        "array 100000: holds 100000",
        "array 60000: holds 60000",
        'array 100001: pine_runtime_limit {"limit":"array_elements","max":100000}',
        "array 100001: holds 100001",
        'array 60001: pine_runtime_limit {"limit":"array_elements","max":60000}',
        "matrix 100000: holds 100000",
        "matrix 60000: holds 60000",
        'matrix 100001: pine_runtime_limit {"limit":"matrix_elements","max":100000}',
        "matrix 100001: holds 100001",
        'matrix 60001: pine_runtime_limit {"limit":"matrix_elements","max":60000}',
        'map 50001: pine_map_capacity_exceeded '
        '{"bar_index":0,"code":"RE10070","currSize":50001,"maxSize":50000}',
        "map 50001: holds 50001",
        'map 60001: pine_map_capacity_exceeded '
        '{"bar_index":0,"code":"RE10070","currSize":60001,"maxSize":60000}',
    ]
