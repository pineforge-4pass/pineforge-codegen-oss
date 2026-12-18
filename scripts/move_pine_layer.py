#!/usr/bin/env python3
"""Copy the Pine sources from an engine checkout, or check the existing copy.

MOVED.tsv starts with engine_revision<TAB>SHA. The remaining rows contain
the source and destination paths, their Git blob IDs, and the destination
line numbers added by the copy. Only a missing SPDX notice is added.
"""

import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys


ROOTS = (
    "src/source", "src/compat/pine",
    "include/pineforge/source", "include/pineforge/compat/pine",
)
FILES = (
    "src/scratch_table_binders.hpp", "include/pineforge/color.hpp",
    "include/pineforge/drawing.hpp", "include/pineforge/map.hpp",
)
LIBRARY = Path("pineforge_codegen/script_types/pine")
MANIFEST = LIBRARY / "MOVED.tsv"
SPDX = b"// SPDX-License-Identifier: Apache-2.0"


def git(root: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", "--no-optional-locks", "-C", root, *args], capture_output=True,
    )
    if result.returncode:
        raise ValueError(os.fsdecode(result.stderr).strip())
    return result.stdout


def checkout(root: Path) -> Path:
    root = root.resolve()
    top = os.fsdecode(git(root, "rev-parse", "--show-toplevel").rstrip(b"\n"))
    if root != Path(top):
        raise ValueError(f"{root} is not a Git work tree root")
    return root


def blob_id(content: bytes) -> str:
    return hashlib.sha1(f"blob {len(content)}\0".encode() + content).hexdigest()


def notice_for(path: Path, content: bytes) -> bytes:
    tags = re.findall(rb"(?m)^[ \t]*(?://+|/\*+|\*)?[ \t]*SPDX-License-Identifier:([^\r\n]*)",
                      content)
    for tag in tags:
        if tag.strip().removesuffix(b"*/").strip() != b"Apache-2.0":
            raise ValueError(f"{path}: foreign SPDX identifier: {os.fsdecode(tag)}")
    if tags:
        return b""
    return SPDX + (b"\r\n" if content.partition(b"\n")[0].endswith(b"\r") else b"\n")


def files_under(root: Path, paths: tuple[str, ...]) -> set[Path]:
    """Include untracked and ignored files, which the Git tree cannot see."""
    files = set()
    for name in paths:
        base = root / name
        if base.resolve() != base:
            raise ValueError(f"expected a regular path: {base}")
        if base.is_dir():
            files.update(files_under(root, tuple(str(p.relative_to(root)) for p in base.iterdir())))
        elif base.is_file():
            files.add(Path(name))
        elif base.exists() or base.is_symlink():
            raise ValueError(f"expected a regular file: {base}")
    return files


def compare_paths(label: str, expected: set[Path], actual: set[Path]) -> None:
    if actual != expected:
        missing = sorted(map(str, expected - actual))
        extra = sorted(map(str, actual - expected))
        raise ValueError(f"{label}: missing {missing}, extra {extra}")


def expected_copy(engine: Path) -> dict[Path, bytes]:
    revision = git(engine, "rev-parse", "HEAD").decode("ascii").strip()
    entries = git(engine, "ls-tree", "-rz", revision, "--", *ROOTS, *FILES)
    sources = {}
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        meta, raw = entry.split(b"\t", 1)
        mode, kind, oid = meta.decode("ascii").split()
        path = Path(os.fsdecode(raw))
        if mode not in {"100644", "100755"} or kind != "blob":
            raise ValueError(f"not a regular engine file: {path}")
        sources[path] = oid
    for root in ROOTS:
        if not any(p.is_relative_to(root) for p in sources):
            raise ValueError(f"NOT COMPARED: expected files in {root} at {revision}, found none")
    compare_paths("engine checkout versus HEAD", set(sources), files_under(engine, ROOTS + FILES))

    rows = [f"engine_revision\t{revision}\n"]
    outputs = {}
    for path, oid in sources.items():
        data = (engine / path).read_bytes()
        if blob_id(data) != oid:
            raise ValueError(f"{path} differs from engine HEAD {revision}")
        notice = notice_for(path, data)
        dest = LIBRARY / path
        outputs[dest] = notice + data
        line = "1" if notice else ""
        rows.append(f"{path.as_posix()}\t{dest.as_posix()}\t{oid}\t{blob_id(outputs[dest])}\t{line}\n")
    outputs[MANIFEST] = "".join(rows).encode("utf-8")
    return outputs


def run(engine: Path, codegen: Path, check: bool) -> None:
    engine, codegen = checkout(engine), checkout(codegen)
    if codegen.is_relative_to(engine) or engine.is_relative_to(codegen / LIBRARY):
        raise ValueError("engine and output must be separate checkouts")
    outputs = expected_copy(engine)
    existing = files_under(codegen, (str(LIBRARY),))
    if check:
        compare_paths("packaged Pine layer", set(outputs), existing)
        for path, content in outputs.items():
            if (codegen / path).read_bytes() != content:
                raise ValueError(f"{path} differs from the engine copy")
        return

    # Retire only files from the previous snapshot, never unrelated files.
    stale = existing - outputs.keys()
    if stale:
        previous = (codegen / MANIFEST).read_text(encoding="utf-8").splitlines()[1:]
        recorded = {Path(dest): oid for _, dest, _, oid, _ in (row.split("\t") for row in previous)}
        for path in stale:
            if blob_id((codegen / path).read_bytes()) != recorded.get(path):
                raise ValueError(f"unexpected file in the Pine layer: {path}")
    for path in stale:
        (codegen / path).unlink()
    for path, content in outputs.items():
        target = codegen / path
        if path in existing and target.read_bytes() == content:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.stat().st_nlink > 1:
            raise ValueError(f"cannot overwrite a shared file: {path}")
        target.write_bytes(content)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--codegen", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--check", action="store_true", help="compare without writing either tree")
    try:
        run(**vars(parser.parse_args()))
    except (OSError, ValueError) as error:
        print(f"pine layer: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
