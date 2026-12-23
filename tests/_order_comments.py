"""Plays a script and holds the comments of its orders against the right ones.

A script in ``fixtures/call_memory`` prints what its calls answered as the
comments of orders that open and close one contract by turns. The sums in
``check-sums.json`` stand for the right comments. The scripts work on numbers of
their own: the bars have to be as many and as far apart as the test says, their
price is made up and flat.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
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


def _right_sums(name: str, played: list[str]) -> dict:
    """The check sums of the script ``name``, once the number of orders is right."""
    sums = json.loads((FOLDER / "check-sums.json").read_text(encoding="utf-8"))[name]
    assert len(played) == sums["orders"], (name, len(played), played[-1:])
    return sums


def _check_sum(parts: Iterable[str]) -> str:
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def differing_places(name: str, played: list[str]) -> list[str]:
    """The places of the script ``name`` whose answers are not the right ones. A
    comment ends with one sign for each place, in the order of ``.order.txt``.
    With none, every comment is right from its first letter to its last."""
    places = (FOLDER / f"{name}.order.txt").read_text(encoding="utf-8").split()
    sums = _right_sums(name, played)
    heads, rows = [], []
    for comment in played:
        head, _, answers = comment.partition(" D=")
        heads.append(head)
        rows.append(_SIGN.findall(answers))
        assert len(rows[-1]) == len(places), comment
    assert _check_sum(heads) == sums["before the signs"], (name, heads[:3], heads[-3:])
    return [place for place, signs in zip(places, zip(*rows))
            if _check_sum(signs) != sums["places"][place]]


def differing_comments(name: str, played: list[str]) -> list[str]:
    """The comments of the script ``name`` that are not the right ones, where each
    comment says itself which place it stands for."""
    sums = _right_sums(name, played)
    return [comment for comment, right in zip(played, sums["comments"])
            if _check_sum([comment]) != right]
