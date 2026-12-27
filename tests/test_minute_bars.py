"""The made-up minutes of the native check (scripts/make_minute_bars.py) have the form that it reads."""

import re
import runpy
import subprocess
import sys
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "make_minute_bars.py"
MADE = runpy.run_path(str(SCRIPT))
FIRST, MINUTE = MADE["FIRST_MS"], MADE["MINUTE_MS"]
COUNT = 20_000  # two weeks; the workflow holds the sum of the whole file
LAST = FIRST + (COUNT - 1) * MINUTE


def test_every_minute_has_a_bar_that_can_be_one():
    made = list(MADE["bars"](LAST))
    assert [bar[0] for bar in made] == list(range(FIRST, LAST + 1, MINUTE))
    for before, bar in zip(made, made[1:]):
        assert bar[1] == before[4]  # it opens where the one before it closed
    for _, open_, high, low, close, volume in made:
        assert 0 < low <= min(open_, close) <= max(open_, close) <= high
        assert volume > 0
    # A replay needs a market that moves: up and down, never far from the last price.
    moves = [bar[4] - bar[1] for bar in made]
    assert min(moves) < -250 and max(moves) > 250 and max(map(abs, moves)) <= 400
    assert COUNT * 0.45 < sum(move > 0 for move in moves) < COUNT * 0.55
    assert max(bar[2] for bar in made) - min(bar[3] for bar in made) > 5_000


def test_the_file_has_the_columns_of_the_feed(tmp_path):
    MADE["write"](tmp_path / "bars.csv", LAST)
    header, *rows = (tmp_path / "bars.csv").read_bytes().decode("ascii").splitlines(keepends=True)
    assert header == "timestamp,open,high,low,close,volume\n"
    assert len(rows) == COUNT
    row = re.compile(r"\d{13}(,\d+\.\d\d){4},\d+\.\d{3}\n")
    assert all(row.fullmatch(line) for line in rows)


def test_the_script_begins_with_the_same_bars_on_every_start(tmp_path):
    # The workflow starts it by itself, without this repository on its path.
    code = f"import runpy; runpy.run_path({str(SCRIPT)!r})['write'](__import__('pathlib').Path('out.csv'), {LAST})"
    subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp_path, check=True)
    MADE["write"](tmp_path / "bars.csv", LAST)
    assert (tmp_path / "out.csv").read_bytes() == (tmp_path / "bars.csv").read_bytes()
