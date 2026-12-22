"""``math.random`` gives the numbers of Java's standard generator.

A place in the script keeps one stream for each seed that it has met, and takes
the next number of it each time it runs: on every bar, on every pass of a loop,
and when a fill makes the script run again on the same bar. A place inside a
request counts the requested bars. The scripts name their orders after the
numbers, and the tests read the names of the trades.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import historical_security_lookahead_projection_setup, run_emitted_tu

MULTIPLIER = 0x5DEECE66D
STATE_BITS = (1 << 48) - 1
NA = float("nan")


def java_random(seed: int | None, count: int) -> list[float]:
    """The first numbers of ``new Random(seed).nextDouble()``.

    The steps are those of ``setSeed``, ``next`` and ``nextDouble`` in Java's
    documentation of ``java.util.Random``: 26 bits, then 27 bits. Without a
    seed they begin at state 0.
    """
    state = 0 if seed is None else (seed ^ MULTIPLIER) & STATE_BITS
    numbers = []
    for _ in range(count):
        state = (state * MULTIPLIER + 0xB) & STATE_BITS
        high = state >> 22
        state = (state * MULTIPLIER + 0xB) & STATE_BITS
        numbers.append(((high << 27) + (state >> 21)) / (1 << 53))
    return numbers


def shown(numbers) -> list[str]:
    """The numbers as the scripts write them, with ten digits."""
    return ["NaN" if number != number else f"{number:.10f}" for number in numbers]


def test_the_numbers_worked_out_here_are_javas():
    assert java_random(42, 1) == [0.7275636800328681]
    seventeen = shown(java_random(17, 29_288))
    assert seventeen[:3] == ["0.7323115140", "0.6973704784", "0.0829561115"]
    assert seventeen[-4:] == ["0.4491153724", "0.3790962198", "0.9593627593", "0.0592926190"]
    assert shown(java_random(71, 3)) == ["0.7249658384", "0.6000109655", "0.8473446672"]
    assert shown(java_random(5, 3)) == ["0.7305198636", "0.0882584097", "0.4889045499"]
    assert shown(java_random(0, 5)) == [
        "0.7309677874", "0.2405364157", "0.6374174254", "0.5504370051", "0.5975452778"]
    # As recorded on TradingView for a seed that every bar works out as 0.
    assert shown(java_random(None, 5)) == [
        "0.0000000000", "0.0416310009", "0.3646022393", "0.0922976507", "0.5267502733"]


# Each entry buys one unit. A script that names no size buys with all its equity
# (``PINE_V6_STRATEGY_DEFAULTS``), and the entries of the next bar find no money.
HEAD = """//@version=6
strategy("Random numbers", pyramiding = 1000, default_qty_type = strategy.fixed, default_qty_value = 1)
drawn = array.new<string>()
draws() => math.random(0, 1, 17)
seeded(seed) => math.random(0, 1, seed)
input_zero = input.int(0, "Seed")
symbol_zero = syminfo.mintick > 0 ? 0 : 1
var int kept_zero = 0
int written_zero = 0
written_zero := 0
"""

# The first twelve bars open the orders. The thirteenth closes them all.
TAIL = """if bar_index < 12
    for name in drawn
        strategy.entry(name, strategy.long)
else
    strategy.close_all()
"""


def _show(name: str, value: str, indent: str = "") -> str:
    return f'{indent}drawn.push("{name} " + str.tostring({value}, "0.0000000000"))\n'


# Fourteen bars of 15 minutes, all alike.
BARS = r"""
#include <cstdio>
#include <vector>

static std::vector<Bar> chart_bars() {
    std::vector<Bar> bars;
    for (int i = 0; i < 14; ++i)
        bars.push_back(Bar{100.0, 110.0, 90.0, 105.0, 1.0, 1743465600000LL + i * 900000LL});
    return bars;
}

// One line for each trade: the run and the name of the entry.
static bool print_trades(const char* run, const GeneratedStrategy& strategy) {
    if (!strategy.last_error().empty()) {
        std::fprintf(stderr, "%s: %s\n", run, strategy.last_error().c_str());
        return false;
    }
    for (int i = 0; i < strategy.trade_count(); ++i)
        std::printf("%s|%s\n", run, strategy.get_trade(i).entry_id.c_str());
    return true;
}
"""


def _runs(cpp: str, main: str, label: str) -> dict[str, dict[str, list[str]]]:
    """For each run the numbers of each name, in the order of the trades."""
    runs: dict[str, dict[str, list[str]]] = {}
    for line in run_emitted_tu(cpp, BARS + main, opt="-O0", label=label).splitlines():
        run, entry = line.split("|")
        name, number = entry.rsplit(" ", 1)
        runs.setdefault(run, {}).setdefault(name, []).append(number)
    return runs


SEVENTEEN, SEVENTY_ONE = java_random(17, 100), java_random(71, 12)
FIVE, SIX = java_random(5, 12), java_random(6, 12)
JAVA_ZERO = java_random(0, 12)
FROM_STATE_ZERO = java_random(None, 12)

# For each name the value that the script shows on every bar, and the numbers of
# the bars 0 to 11. The bars are 100, 110, 90, 105.
ON_THE_CHART = {
    # Two places with one seed, and one function called from two places.
    "a place": ("math.random(0, 1, 17)", SEVENTEEN[:12]),
    "a second place": ("math.random(0, 1, 17)", SEVENTEEN[:12]),
    "a function": ("draws()", SEVENTEEN[:12]),
    "the function again": ("draws()", SEVENTEEN[:12]),
    "a function in a function": ("passes_on()", SEVENTEEN[:12]),
    "both functions again": ("passes_on()", SEVENTEEN[:12]),
    "an average": ("ta.sma(math.random(0, 1, 17), 2)",
                   [NA, *((a + b) / 2 for a, b in zip(SEVENTEEN[:11], SEVENTEEN[1:12]))]),
    # The low 48 bits of a seed count. 1125899906842641 is 2^50 + 17.
    "another seed": ("math.random(0, 1, 71)", SEVENTY_ONE),
    "a seed below zero": ("math.random(0, 1, -1)", java_random(-1, 12)),
    "a seed beyond 32 bits": ("math.random(0, 1, 1099511627776)", java_random(2 ** 40, 12)),
    "a seed beyond 48 bits": ("math.random(0, 1, 1125899906842641)", SEVENTEEN[:12]),
    # An na seed is Java's seed 0.
    "a seed that is na": ("math.random(0, 1, int(na))", JAVA_ZERO),
    "a seed that is na once": ("math.random(0, 1, bar_index == 1 ? na : 17)",
                               [SEVENTEEN[0], JAVA_ZERO[0], *SEVENTEEN[1:11]]),
    # A seed that comes back goes on where its stream stood.
    "seeds in turn": ("math.random(0, 1, bar_index % 2 == 0 ? 5 : 6)",
                      [(SIX if bar % 2 else FIVE)[bar // 2] for bar in range(12)]),
    "a seed that comes back": ("math.random(0, 1, bar_index == 0 or bar_index > 4 ? 71 : 17)",
                               SEVENTY_ONE[:1] + SEVENTEEN[:4] + SEVENTY_ONE[1:8]),
    "a seed for every bar": ("math.random(0, 1, bar_index + 100)",
                             [java_random(100 + bar, 1)[0] for bar in range(12)]),
    # A seed that a bar works out as 0 goes on with the stream that the place
    # drew from last. Before its first seed the place stands at state 0.
    "0 on every bar": ("math.random(0, 1, bar_index >= 0 ? 0 : 1)", FROM_STATE_ZERO),
    "0 and a seed in turn": ("math.random(0, 1, bar_index % 2 == 0 ? 0 : 17)",
                             FROM_STATE_ZERO[:1] + SEVENTEEN[:11]),
    "the bar's index": ("math.random(0, 1, bar_index)",
                        FROM_STATE_ZERO[:1] + [java_random(bar, 1)[0] for bar in range(1, 12)]),
    "a name written again": ("math.random(0, 1, written_zero)", FROM_STATE_ZERO),
    "a function given 0 by every bar": ("seeded(bar_index >= 0 ? 0 : 1)", FROM_STATE_ZERO),
    # It is na on the first bar, and 0 goes on with that stream.
    "the bar before": ("math.random(0, 1, kept_zero[1])", JAVA_ZERO),
    # The first end, and the number times the way to the second end.
    "only a seed": ("math.random(seed = 17)", SEVENTEEN[:12]),
    "a range": ("math.random(100, 200, 17)", [100 + u * (200 - 100) for u in SEVENTEEN[:12]]),
    "a range of prices": ("math.random(low, high, 17)",
                          [90.0 + u * (110.0 - 90.0) for u in SEVENTEEN[:12]]),
    "a range that falls": ("math.random(5, -5, 17)", [5 + u * (-5 - 5) for u in SEVENTEEN[:12]]),
    # The number is taken all the same.
    "an end that is na": ("math.random(0, bar_index % 2 == 1 ? na : 1, 17)",
                          [NA if bar % 2 else SEVENTEEN[bar] for bar in range(12)]),
}
# A 0 that is fixed before the first bar is no seed.
WITHOUT_A_SEED = {
    "no seed": "math.random(0, 1)",
    "no seed again": "math.random()",
    "seed zero": "math.random(0, 1, 0)",
    "an input of 0": "math.random(0, 1, input_zero)",
    "an input of 0 by name": "math.random(seed = input_zero)",
    "a 0 from the symbol": "math.random(0, 1, symbol_zero)",
    "a var that stays 0": "math.random(0, 1, kept_zero)",
    "a function given 0": "seeded(0)",
    "the function given 0 again": "seeded(0)",
    "0 through two functions": "passes_a_seed_on(0)",
}

CHART_SCRIPT = (
    HEAD
    + "passes_on() => draws()\n"
    + "passes_a_seed_on(value) => seeded(value)\n"
    + "".join(_show(name, value) for name, (value, _) in ON_THE_CHART.items())
    + "".join(_show(name, value) for name, value in WITHOUT_A_SEED.items())
    + "for i = 1 to 5\n"
    + _show("a loop", "math.random(0, 1, 17)", "    ")
    + "for i = 0 to 1\n"
    + _show("a counter", "math.random(0, 1, i)", "    ")
    + "if bar_index == 0\n    for i = 1 to 100\n"
    + _show("a hundred", "math.random(0, 1, 17)", "        ")
    + _show("a hundred without a seed", "math.random()", "        ")
    + TAIL
)

CHART_MAIN = r"""
int main() {
    const auto bars = chart_bars();
    GeneratedStrategy strategy;
    strategy.run(bars.data(), 14, "15", "15");
    bool ok = print_trades("first", strategy);
    {
        GeneratedStrategy another;
        another.run(bars.data(), 14, "15", "15");
        ok = print_trades("another strategy", another) && ok;
    }
    strategy.run(bars.data(), 14, "15", "15");
    ok = print_trades("the strategy again", strategy) && ok;

    // Ten bars are history. The other four come in as trades.
    void* live = strategy_create(nullptr);
    int failed = strategy_stream_begin(
        live, reinterpret_cast<const pf_bar_t*>(bars.data()), 10, "15", "15");
    uint64_t sequence = 0;
    for (int i = 10; i < 14; ++i) {
        const int64_t open = bars[i].timestamp;
        const pf_trade_tick_t ticks[] = {
            {open, ++sequence, 100.0, 0.25},
            {open + 225000, ++sequence, 110.0, 0.25},
            {open + 450000, ++sequence, 90.0, 0.25},
            {open + 675000, ++sequence, 105.0, 0.25},
        };
        failed |= strategy_stream_push_ticks(live, ticks, 4);
    }
    failed |= strategy_stream_advance_time(live, bars[13].timestamp + 900000);
    failed |= strategy_stream_end(live, 0);
    ok = print_trades("live", *static_cast<GeneratedStrategy*>(live)) && failed == 0 && ok;
    strategy_free(live);
    return ok ? 0 : 1;
}
"""


@pytest.fixture(scope="module")
def on_the_chart():
    return _runs(transpile(CHART_SCRIPT), CHART_MAIN, "random numbers on the chart")


@pytest.mark.parametrize("name", ON_THE_CHART)
def test_a_place_takes_the_next_number_of_its_seed_on_every_bar(on_the_chart, name):
    assert on_the_chart["first"][name] == shown(ON_THE_CHART[name][1])


def test_every_pass_of_a_loop_takes_the_next_number(on_the_chart):
    numbers = on_the_chart["first"]
    assert numbers["a loop"] == shown(SEVENTEEN[:60])
    assert numbers["a hundred"] == shown(SEVENTEEN)
    assert len(set(numbers["a hundred"])) == 100
    assert len(set(numbers["a hundred without a seed"])) == 100


def test_the_counter_of_a_loop_is_a_seed_of_its_bar(on_the_chart):
    # The seeds are 0 and 1 on every bar. Only the first 0 finds no stream.
    assert on_the_chart["first"]["a counter"] == shown(FROM_STATE_ZERO[:1] + java_random(1, 23))


def test_places_without_a_seed_have_different_numbers(on_the_chart):
    numbers = [number for name in WITHOUT_A_SEED for number in on_the_chart["first"][name]]
    # Ten places, twelve bars.
    assert len(numbers) == 120
    assert len(set(numbers)) == 120
    assert all(0 <= float(number) < 1 for number in numbers)
    assert set(numbers).isdisjoint(shown(FROM_STATE_ZERO))


@pytest.mark.parametrize("run", ["another strategy", "the strategy again"])
def test_every_run_has_the_same_numbers(on_the_chart, run):
    assert on_the_chart[run] == on_the_chart["first"]


def test_a_run_that_goes_on_takes_the_next_number(on_the_chart):
    live = on_the_chart["live"]
    # Bars 10 and 11 are live: the eleventh and the twelfth number of 17, and
    # the seventh and the eighth of 71, which has drawn on six of the ten bars.
    assert live["a place"][10:] == shown(SEVENTEEN[10:12])
    assert live["a seed that comes back"][10:] == shown(SEVENTY_ONE[6:8])
    assert live == on_the_chart["first"]


FILL_SCRIPT = """//@version=6
strategy("Random numbers after fills", calc_on_order_fills = true, pyramiding = 1000,
     default_qty_type = strategy.fixed, default_qty_value = 1)
varip int calculations = 0
calculations += 1
number = math.random(0, 1, 17)
if bar_index < 4
    strategy.entry(str.tostring(calculations) + " " + str.tostring(number, "0.0000000000"), strategy.long)
else
    strategy.close_all()
"""

ONE_RUN = r"""
int main() {
    const auto bars = chart_bars();
    GeneratedStrategy strategy;
    strategy.run(bars.data(), 14, "15", "15");
    return print_trades("run", strategy) ? 0 : 1;
}
"""


def test_a_calculation_after_a_fill_takes_the_next_number():
    # An order's name holds which calculation placed it, and its number.
    numbers = _runs(transpile(FILL_SCRIPT), ONE_RUN, "random numbers after fills")["run"]
    count = max(map(int, numbers))
    assert count > 4, "NOT COMPARED: no fill made the script run again on the first four bars"
    seventeen = shown(java_random(17, count))
    assert numbers == {calculation: [seventeen[int(calculation) - 1]] for calculation in numbers}


# For each name what the script asks of the hours, and the values of the hours
# 0, 1 and 2.
IN_A_REQUEST = {
    "a draw": ("math.random(0, 1, 17)", SEVENTEEN[:3]),
    "a function": ("draws()", SEVENTEEN[:3]),
    # The argument is worked out once.
    "a value read twice": ("twice(draws())", [u + u for u in SEVENTEEN[:3]]),
    # The third, the sixth and the ninth number.
    "a loop": ("last_of_three()", SEVENTEEN[2:9:3]),
    "a seed for every hour": ("math.random(0, 1, bar_index + 100)",
                              [java_random(100 + hour, 1)[0] for hour in range(3)]),
    # The first hour's index is a 0 that the hour works out.
    "the hour's index": ("math.random(0, 1, bar_index)",
                         FROM_STATE_ZERO[:1] + java_random(1, 1) + java_random(2, 1)),
    "a function given 0 by every hour": ("seeded(bar_index >= 0 ? 0 : 1)", FROM_STATE_ZERO[:3]),
}
FIXED_IN_A_REQUEST = {
    "an input of 0": "math.random(0, 1, input_zero)",
    "a function given 0": "seeded(0)",
}


def _when_closed(hours):
    """Bars 0 to 11 with ``lookahead_off``: an hour shows from its fourth bar on."""
    return [NA] * 3 + [hours[bar // 4] for bar in range(9)]


def _from_the_start(hours):
    """Bars 0 to 11 with ``lookahead_on``: an hour shows on its four bars."""
    return [hours[bar // 4] for bar in range(12)]


REQUEST_SCRIPT = (
    HEAD
    + """twice(float v) => v + v
last_of_three() =>
    float last = na
    for i = 1 to 3
        last := math.random(0, 1, 17)
    last
"""
    + "".join(
        f'asked_{index}_{side} = request.security(syminfo.tickerid, "60", {payload}, '
        f"lookahead = barmerge.lookahead_{side})\n"
        + _show(f"{name}, {side}", f"asked_{index}_{side}")
        for index, (name, (payload, _)) in enumerate(IN_A_REQUEST.items())
        for side in ("off", "on"))
    + "".join(
        f'fixed_{index} = request.security(syminfo.tickerid, "60", {payload}, '
        "lookahead = barmerge.lookahead_on)\n"
        + _show(name, f"fixed_{index}")
        for index, (name, payload) in enumerate(FIXED_IN_A_REQUEST.items()))
    + """whole = math.random(0, 1, 17)
[one, other] = request.security(syminfo.tickerid, "60", [whole, whole])
same = request.security(syminfo.tickerid, timeframe.period, math.random(0, 1, 17))
"""
    + _show("a variable", "one")
    + _show("the variable again", "other")
    + _show("the variable on the chart", "whole")
    + _show("the chart's own timeframe", "same")
    + TAIL
)

REQUEST_MAIN = r"""
int main() {
    const auto bars = chart_bars();
    bool ok = true;
    for (const bool open_hours : {false, true}) {
        GeneratedStrategy strategy;
        if (open_hours) {
            @OPEN_HOURS@
        }
        strategy.run(bars.data(), 14, "15", "15");
        ok = print_trades(open_hours ? "open" : "closed", strategy) && ok;
    }
    return ok ? 0 : 1;
}
"""


@pytest.fixture(scope="module")
def in_a_request():
    """The run "closed" works an hour out once. The run "open" works an hour
    with ``lookahead_on`` out on each of its four chart bars."""
    return _runs(
        transpile(REQUEST_SCRIPT),
        REQUEST_MAIN.replace(
            "@OPEN_HOURS@", historical_security_lookahead_projection_setup(False)[1]),
        "random numbers in requests",
    )


@pytest.mark.parametrize("run", ["closed", "open"])
@pytest.mark.parametrize("name", IN_A_REQUEST)
def test_a_place_in_a_request_counts_the_requested_bars(in_a_request, name, run):
    hours = IN_A_REQUEST[name][1]
    assert in_a_request[run][f"{name}, off"] == shown(_when_closed(hours))
    assert in_a_request[run][f"{name}, on"] == shown(_from_the_start(hours))


@pytest.mark.parametrize("run", ["closed", "open"])
def test_a_fixed_0_in_a_request_is_no_seed(in_a_request, run):
    numbers = {number for name in FIXED_IN_A_REQUEST for number in in_a_request[run][name]}
    # Two places, three hours.
    assert len(numbers) == 6
    assert numbers.isdisjoint(shown(FROM_STATE_ZERO))


@pytest.mark.parametrize("run", ["closed", "open"])
def test_a_variable_has_its_own_numbers_in_a_request(in_a_request, run):
    numbers = in_a_request[run]
    assert numbers["a variable"] == shown(_when_closed(SEVENTEEN[:3]))
    assert numbers["the variable again"] == numbers["a variable"]
    assert numbers["the variable on the chart"] == shown(SEVENTEEN[:12])


@pytest.mark.parametrize("run", ["closed", "open"])
def test_a_request_of_the_charts_own_timeframe_counts_its_bars(in_a_request, run):
    assert in_a_request[run]["the chart's own timeframe"] == shown(SEVENTEEN[:12])


CHOSEN_SCRIPT = (
    HEAD
    + """chosen_tf = bar_index >= 0 ? "60" : str.tostring(bar_index)
chosen = request.security(syminfo.tickerid, chosen_tf, draws())
"""
    + _show("chosen", "chosen")
    + TAIL
)


def test_a_request_whose_timeframe_a_bar_chooses_counts_the_requested_bars():
    cpp = transpile(CHOSEN_SCRIPT)
    assert "_runtime_request_" in cpp, "NOT COMPARED: no request is made while the script runs"
    numbers = _runs(cpp, ONE_RUN, "random numbers in a chosen timeframe")["run"]
    assert numbers["chosen"] == shown(_when_closed(SEVENTEEN[:3]))
