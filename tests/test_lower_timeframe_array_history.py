"""``ts[1]`` after ``[ts, cs] = request.security_lower_tf(..., [time, close])``.

Recorded on TradingView: a function that gets ``ts[1]`` finds the finer bars of
the chart's bar before, as with every other array (fixtures/array_history_tv).
The values of the bars below then follow from the language.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu

HEAD = """//@version=6
strategy("Finer bars of the bars before")
"""
REQUEST = """request.security_lower_tf(syminfo.tickerid, "5", [time, close])
"""
TOLD = """told(array<int> stamps, array<float> closes) =>
    string s = ""
    if not na(stamps) and array.size(stamps) > 0
        for k = 0 to array.size(stamps) - 1
            s += str.tostring(array.get(stamps, k)) + "=" + str.tostring(array.get(closes, k)) + ";"
    s
"""


def _opens(number):
    """The chart has four bars, each made of three finer ones. Finer bar
    number n, from 0, opens then and closes at n + 0.5."""
    return 1704067200000 + number * 300000


def _told(*bars):
    """What ``told`` says of the finer bars of these bars of the chart."""
    return ["" if bar is None else "".join(
        f"{_opens(n)}={n + 0.5};" for n in range(3 * bar, 3 * bar + 3)) for bar in bars]


SCRIPTS = {
    "read_where_it_stands": ("[ts, cs] = " + REQUEST + """
firstTime = na(ts[1]) ? 0 : (ts[1]).get(0)
olderTime = na(ts[2]) ? 0 : array.last(ts[2])
howMany = na(ts[1]) ? -1 : array.size(ts[1])
lastPrice = na(cs[1]) ? -1.0 : (cs[1]).last()
""", {
        "firstTime": [0, _opens(0), _opens(3), _opens(6)],
        "olderTime": [0, 0, _opens(2), _opens(5)],
        "howMany": [-1, 3, 3, 3],
        "lastPrice": [-1, 2.5, 5.5, 8.5],
    }),
    "given_to_a_function": (TOLD + "[ts, cs] = " + REQUEST + """
sameBar = told(ts, cs)
barBefore = told(ts[1], cs[1])
twoBefore = told(ts[2], cs[2])
""", {
        "sameBar": _told(0, 1, 2, 3),
        "barBefore": _told(None, 0, 1, 2),
        "twoBefore": _told(None, None, 0, 1),
    }),
    "given_to_a_function_that_never_asks_na": ("""
lasts(array<int> stamps, array<float> closes) =>
    str.tostring(array.last(stamps)) + "=" + str.tostring(array.last(closes))
[ts, cs] = """ + REQUEST + """
string twoBefore = ""
if bar_index >= 2
    twoBefore := lasts(ts[2], cs[2])
""", {
        "twoBefore": ["", "", f"{_opens(2)}=2.5", f"{_opens(5)}=5.5"],
    }),
    "of_a_functions_own_names": (TOLD + """
inside() =>
    [stamps, closes] = """ + REQUEST + """
    told(stamps[1], closes[1])
barBefore = inside()
""", {
        "barBefore": _told(None, 0, 1, 2),
    }),
    # A bar that skips the block keeps the array left last.
    "of_a_blocks_own_names": (TOLD + """
string runBefore = ""
if bar_index % 2 == 0
    [stamps, closes] = """ + REQUEST + """
    runBefore := told(stamps[1], closes[1])
""", {
        "runBefore": _told(None, None, 0, None),
    }),
    "of_a_second_name": ("""
sizeOf(xs) => array.size(xs)
[ts, cs] = """ + REQUEST + """
kept = ts
lastTime = na(kept[1]) ? 0 : (kept[1]).get(2)
howMany = sizeOf(ts)
""", {
        "lastTime": [0, _opens(2), _opens(5), _opens(8)],
        "howMany": [3, 3, 3, 3],
    }),
}

DRIVER = r"""
#include <iomanip>
#include <iostream>
#include <vector>
struct Probe : GeneratedStrategy {
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::cout << std::setprecision(17) << @COLUMNS@ << '\n';
    }
};
int main() {
    std::vector<Bar> bars;
    for (int n = 0; n < 12; ++n) {
        const double close = n + 0.5;
        bars.push_back({close, close, close, close, 1.0, 1704067200000LL + n * 300000LL});
    }
    Probe probe;
    probe.run(bars.data(), static_cast<int>(bars.size()), "5", "15");
    if (!probe.last_error().empty()) {
        std::cerr << probe.last_error();
        return 1;
    }
}
"""


@pytest.mark.parametrize("name", SCRIPTS)
def test_a_name_of_the_tuple_keeps_the_arrays_of_the_bars_before(name):
    script, columns = SCRIPTS[name]
    output = run_emitted_tu(
        transpile(HEAD + script),
        DRIVER.replace("@COLUMNS@", " << '|' << ".join(columns)), opt="-O0", label=name)
    rows = [line.split("|") for line in output.splitlines()]
    assert dict(zip(columns, map(list, zip(*rows)))) == {
        column: list(map(str, values)) for column, values in columns.items()}


def test_a_requested_function_reads_the_finer_bars_of_the_requested_bar_before():
    """The function runs on the bars of the hour, and so does the request in it."""
    output = run_emitted_tu(
        transpile(HEAD + """before() =>
    [stamps, closes] = """ + REQUEST + """    na(closes[1]) ? -1.0 : (closes[1]).last()
asked = request.security(syminfo.tickerid, "60", before())
"""), DRIVER.replace("@COLUMNS@", "asked").replace("n < 12", "n < 36"), opt="-O0",
        label="requested")
    # Three hours of four bars each. An hour is known with its last bar, and the first one has
    # no hour before it.
    assert output.split() == ["nan"] * 3 + ["-1"] * 4 + ["11.5"] * 4 + ["23.5"]
