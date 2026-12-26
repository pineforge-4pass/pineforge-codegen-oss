#!/usr/bin/env python3
"""Count how far scripts grow while they are converted.

usage: python scripts/count_growth.py FOLDER... [--jobs N] [--limit N]

Converts every ``*.pine`` file under the folders and prints one line for each,
the largest number last: the parts of its syntax tree that the converter copied
or wrote again (``TimeBudget.expanded`` in ``pineforge_codegen/limits.py``), the
seconds, the file, and the code of a script that is refused. The ten largest
follow, each with the functions of the converter that asked for the most parts.
Parts that one only asks for ahead are listed there and are not in the number.

The number is the same on every machine. ``DEFAULT_EXPANSION_LIMIT`` is set from
the largest one. A script that grows past the limit stops there; ``--limit``
sets a higher one, to see how far it goes. No text of a script is printed.
"""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path
import sys
from time import perf_counter

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import pineforge_codegen
from pineforge_codegen.errors import CompileError, Level
from pineforge_codegen.limits import DEFAULT_EXPANSION_LIMIT, TimeBudget


class RecordingBudget(TimeBudget):
    """The budget of the latest conversion, and who asked it for how much."""

    latest: RecordingBudget

    def __init__(self, filename, expansion_limit=None):
        super().__init__(filename, expansion_limit)
        self.asked = Counter()
        RecordingBudget.latest = self

    def expand(self, parts, location, phase, name=None):
        self.asked[sys._getframe(1).f_code.co_name] += parts
        super().expand(parts, location, phase, name)


def measure(path: Path, limit: int | None) -> tuple[int, float, str, list]:
    """The number, the seconds, the code of a refusal and who asked most."""
    source = path.read_text(encoding="utf-8", errors="replace")
    pineforge_codegen.TimeBudget = RecordingBudget
    code = ""
    started = perf_counter()
    try:
        pineforge_codegen.transpile(source, filename=path.name, expansion_limit=limit)
    except CompileError as error:
        code = next((item.code for item in error.diagnostics
                     if item.level is Level.ERROR), "refused")
    except Exception as error:  # A script the converter fails on is one line too.
        code = type(error).__name__
    seconds = perf_counter() - started
    budget = RecordingBudget.latest
    return budget.expanded, seconds, code, budget.asked.most_common(5)


def scripts_under(folders: list[Path]) -> list[Path]:
    found = []
    for folder in folders:
        files = [folder] if folder.is_file() else sorted(folder.rglob("*.pine"))
        if not files:
            raise SystemExit(f"no .pine file under {folder}")
        found += files
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Count how far scripts grow while they are converted.")
    parser.add_argument("folders", nargs="+", type=Path, metavar="FOLDER")
    parser.add_argument("--jobs", type=int, default=1, help="processes that share the scripts")
    parser.add_argument("--limit", type=int, default=DEFAULT_EXPANSION_LIMIT,
                        help="the expansion_limit (default: %(default)s)")
    args = parser.parse_args(argv)

    files = scripts_under(args.folders)
    run = partial(measure, limit=args.limit)
    if args.jobs > 1:
        with ProcessPoolExecutor(args.jobs) as pool:
            results = list(pool.map(run, files))
    else:
        results = [run(path) for path in files]

    rows = sorted(((*result, str(path)) for result, path in zip(results, files)),
                  key=lambda row: (row[0], row[-1]))
    lines = [f"{number:>12} {seconds:>8.2f}  {path}" + (f"  {code}" if code else "")
             for number, seconds, code, _, path in rows]
    print("\n".join(lines))
    refused = Counter(code for _, _, code, _, _ in rows if code)
    print(f"\n{len(rows)} scripts, {refused.total()} refused"
          + "".join(f", {code}: {count}" for code, count in sorted(refused.items())))
    print(f"\nThe ten largest (limit {args.limit}):")
    for line, (_, _, _, asked, _) in reversed(list(zip(lines, rows))[-10:]):
        print(line)
        print(" " * 23 + ", ".join(f"{name} {parts}" for name, parts in asked))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
