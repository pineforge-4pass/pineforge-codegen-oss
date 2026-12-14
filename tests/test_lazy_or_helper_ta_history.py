import re

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu

# Not measured on TradingView:
# - a direct `left or high >= ta.highest(high, 5)` call with no helper: not measured on TradingView,
#   and this change does not alter direct call sites;
# - the warm-up boundary at the first call, before ta.highest(high, 5) has a full window.

_SCRIPT = """//@version=6
strategy("Highest history")
"""
_OBSERVED = "var array<float> observed = array.new_float(1)\n"
_HELPER_BODY = """    float peak = ta.highest(high, 5)
    array.set(observed, 0, peak)
    high >= peak
"""
_LEFT = "left = close > open\n"
_REPORT = """var float answer = na
answer := array.get(observed, 0)
plot(cond ? answer : na)
"""

# The skipped bars have higher highs than any bar that evaluates the operand.
_HIGHS = (100, 101, 102, 103, 21, 105, 16, 107, 18, 109, 15, 111, 17, 113, 19, 115, 20)
_REACHED = (4, 6, 8, 10, 12, 14, 16)

_DRIVER = r"""
#include <iostream>

struct RecordingStrategy : GeneratedStrategy {
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::cout << answer << '\n';
    }
};

int main() {
    const Bar bars[] = {
BAR_VALUES
    };
    RecordingStrategy strategy;
    strategy.run(bars, sizeof(bars) / sizeof(bars[0]));
}
"""


def _answers(source: str, *, libraries: dict[str, str] | None = None) -> list[float]:
    bars = "\n".join(
        f"        {{1.0, {high}.0, 0.5, {1.0 if i in _REACHED else 2.0}, "
        f"1.0, {1743465600000 + i * 60000}LL}},"
        for i, high in enumerate(_HIGHS)
    )
    cpp = transpile(source, libraries=libraries)
    lines = run_emitted_tu(
        cpp, _DRIVER.replace("BAR_VALUES", bars), opt="-O0", label="highest history"
    ).splitlines()
    assert len(lines) == len(_HIGHS), (
        f"NOT COMPARED: chart bars; expected={len(_HIGHS)}, actual={len(lines)}"
    )
    return [float(line) for line in lines]


def test_v6_or_helper_highest_uses_its_own_runs():
    # Measured on TradingView with owned scripts (2026-12-03).
    source = (
        _SCRIPT + _OBSERVED + "helper() =>\n" + _HELPER_BODY
        + _LEFT + "cond = left or helper()\n" + _REPORT
    )
    answers = _answers(source)
    # The helper's first call (bar 4) is the warm-up boundary named above as not measured.
    assert [answers[i] for i in _REACHED[1:]] == [
        21,  # max(21, 16)
        21,  # max(21, 16, 18)
        21,  # max(21, 16, 18, 15)
        21,  # max(21, 16, 18, 15, 17)
        19,  # max(16, 18, 15, 17, 19)
        20,  # max(18, 15, 17, 19, 20)
    ]


def test_v5_or_helper_highest_uses_every_chart_bar():
    # Measured on TradingView with owned scripts (2026-12-03).
    library = (
        '//@version=5\nlibrary("Peaks")\n'
        + "helper(array<float> observed) =>\n" + _HELPER_BODY
        + "export evaluate(bool left, array<float> observed) => left or helper(observed)\n"
    )
    source = (
        _SCRIPT + "import pftest/Peaks/1 as P\n" + _OBSERVED + _LEFT
        + "cond = P.evaluate(left, observed)\n" + _REPORT
    )
    answers = _answers(source, libraries={"pftest/Peaks/1": library})
    assert [answers[i] for i in _REACHED] == [
        103,  # Bar 3 has the highest high in bars 0 through 4.
        105,  # Bar 5 has the highest high in bars 2 through 6.
        107,  # Bar 7 has the highest high in bars 4 through 8.
        109,  # Bar 9 has the highest high in bars 6 through 10.
        111,  # Bar 11 has the highest high in bars 8 through 12.
        113,  # Bar 13 has the highest high in bars 10 through 14.
        115,  # Bar 15 has the highest high in bars 12 through 16.
    ]


def test_v6_short_circuit_reaches_highest_through_an_eager_library_operand():
    library = (
        '//@version=5\nlibrary("Peaks")\n'
        + "helper(array<float> observed) =>\n" + _HELPER_BODY
        + "export evaluate(bool left, array<float> observed) => left or helper(observed)\n"
    )

    def emitted(condition):
        source = (
            _SCRIPT + "import pftest/Peaks/1 as P\n" + _OBSERVED + _LEFT
            + f"cond = {condition}\n" + _REPORT
        )
        return transpile(source, libraries={"pftest/Peaks/1": library})

    # Only the outer operator can skip a bar. The inner eager operand must
    # neither introduce a skip nor erase one inherited from the caller.
    every_bar = emitted("P.evaluate(left, observed)")
    gated = emitted("left or P.evaluate(left, observed)")
    # An execution window takes the bar and length alongside the sample.
    window = r"\.compute\([^,;\n]+, [^,;\n]+, pineforge::source::ta_number\(5\)\)"
    assert ".compute(" in every_bar and not re.search(window, every_bar)
    assert re.search(window, gated)
