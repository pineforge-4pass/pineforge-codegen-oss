"""Plays a recorded script and reads back the comments of its orders.

A script in ``fixtures/call_memory`` prints what its calls answered as the
comments of orders that open and close one contract by turns. TradingView's own
comments stand beside it (``.comments.txt``), so our run has to give the same
lines. The scripts work on numbers of their own: the bars have to be as many and
as far apart as in the recording, their price is made up and flat.
"""

from __future__ import annotations

import re
from pathlib import Path

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu

FOLDER = Path(__file__).parent / "fixtures" / "call_memory"
# What one place answered: a sign, or a value that none of the signs stands for.
_SIGN = re.compile(r"0<[^>]*>|.")

_DRIVER = r"""
#include <iostream>
#include <vector>

struct Played : GeneratedStrategy {
    // The orders open and close by turns, so this is the order of the fills.
    void print_order_comments() const {
        for (int i = 0; i < trade_count(); ++i)
            std::cout << closed_trade_entry_comment(i) << '\n'
                      << closed_trade_exit_comment(i) << '\n';
        for (int i = 0; i < static_cast<int>(pyramid_entries_.size()); ++i)
            std::cout << open_trade_entry_comment(i) << '\n';
    }
};

int main() {
    const int total = @BARS@;
    std::vector<pineforge::Bar> bars(total);
    for (int i = 0; i < total; ++i)
        bars[i] = pineforge::Bar{100.0, 100.0, 100.0, 100.0, 1.0,
                                 @START_MS@LL + i * @STEP_MS@LL};
    Played strategy;
    strategy.run(bars.data(), total, "@MINUTES@", "@MINUTES@");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 1;
    }
    strategy.print_order_comments();
    return 0;
}
"""


def order_comments(name: str, *, bars: int, start_ms: int, minutes: int) -> list[str]:
    """The comments of the filled orders of the script ``name``, first to last."""
    script = (FOLDER / f"{name}.pine").read_text(encoding="utf-8")
    driver = (
        _DRIVER
        .replace("@BARS@", str(bars))
        .replace("@START_MS@", str(start_ms))
        .replace("@STEP_MS@", str(minutes * 60000))
        .replace("@MINUTES@", str(minutes))
    )
    return run_emitted_tu(transpile(script), driver, opt="-O0", label=name).splitlines()


def recorded_comments(name: str) -> list[str]:
    """TradingView's comments for the same orders."""
    return (FOLDER / f"{name}.comments.txt").read_text(encoding="utf-8").splitlines()


def differing_places(name: str, played: list[str]) -> dict[str, int]:
    """The places of the script ``name`` that answered otherwise than on
    TradingView, with the number of orders. A comment ends with one sign for
    each place, in the order of ``.order.txt``."""
    places = (FOLDER / f"{name}.order.txt").read_text(encoding="utf-8").split()
    recorded = recorded_comments(name)
    assert len(played) == len(recorded), (name, played[-1:])
    differing = dict.fromkeys(places, 0)
    for ours, theirs in zip(played, recorded):
        answers = [_SIGN.findall(comment.partition(" D=")[2]) for comment in (ours, theirs)]
        assert [len(signs) for signs in answers] == [len(places)] * 2, (ours, theirs)
        for place, our_sign, their_sign in zip(places, *answers):
            differing[place] += our_sign != their_sign
    return {place: count for place, count in differing.items() if count}
