"""What our probe scripts say on made prices, worked out from the rule that each one probes.

Every script here has also run on TradingView. Where its list of trades is at hand, another test
holds our run to it. This one needs no recording: the script runs on a made chart
(``tests/_made_chart.py``), and each close must carry the text that follows from the script and
from its rule. Below the rule stands beside each script, and the text is a function of the bar's
number. The scripts enter on every even bar and close on every odd one.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests._e2e import Build, execute_all, ok
from tests._made_chart import BARS, closing_texts, engine_or_skip, write_chart


FIXTURES = Path(__file__).parent / "fixtures"


def _digits(*answers: bool) -> str:
    return "".join("1" if answer else "0" for answer in answers)


def _line_identity(bar: int) -> str:
    """Lines and labels are compared by identity, and no line equals no line."""
    on_the_first_bar = _digits(
        True,   # a new line isn't the missing one before it
        False,  # nor equal to it
        True,   # no line and no line are equal
        True,   # no line isn't the new one
    )
    on_this_bar = _digits(
        True,   # a new line isn't the one of the bar before
        True,   # a ``var`` line is the one of the bar before
        True,   # the same for a new label
        True,   # and for a ``var`` label
        False,  # the ``var`` line isn't the new line
        True,   # a second name of the new line is that line
        True,   # no line equals no line
        True,   # and isn't a line
        True,   # a line equals itself, also where it is deleted
        True,   # the lines of two bars differ
    )
    return f"{on_the_first_bar}|{on_this_bar}"


def _missing_on_every_third(bar: int) -> str:
    return "na" if bar % 3 == 0 else "0"


# The script -> the text of the close that bar number ``bar`` places.
TEXTS = {
    # The history of an object is the object that the variable held, read as it is now. A new
    # object of the bar before holds that bar's number in its array (the difference is 1), one
    # element, and ten times that number in its matrix. A ``var`` object's array and matrix are the
    # ones of this bar.
    "array_history_tv/ahist_field": lambda bar: "1|1|0|0|0|0",
    # A whole number in a float field is that number, given by a constructor or assigned later. A
    # missing one, here on every third bar, stays missing. The other fields hold what was put in,
    # in one of them the bar's number and 1.
    "array_history_tv/uctor_float": lambda bar: f"0|{_missing_on_every_third(bar)}|1|0|0",
    "array_history_tv/uassign_float": lambda bar: f"{_missing_on_every_third(bar)}|0",
    "udt_history_tv/udth_line_eq": _line_identity,
}


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    engine = engine_or_skip()
    base = tmp_path_factory.mktemp("made_chart")
    chart = write_chart(base / "chart.csv")
    builds = {script: Build((FIXTURES / f"{script}.pine").read_text(encoding="utf-8"))
              for script in TEXTS}
    return engine, base, chart, execute_all(engine, chart, base, builds)


@pytest.mark.parametrize("script", list(TEXTS))
def test_every_close_says_what_the_rule_gives(runs, script):
    engine, base, chart, outcomes = runs
    ok(outcomes, script)
    # The last bar's order has no next bar to be filled on.
    expected = {bar: TEXTS[script](bar) for bar in range(1, BARS - 1, 2)}
    assert closing_texts(engine, base / script, chart) == expected
