"""Exercise the copy and its read-only comparison in independent checkouts."""

from pathlib import Path
import shutil
import subprocess
import sys

import pytest


TESTS = Path(__file__).resolve().parent
SCRIPT = TESTS.parent / "scripts/move_pine_layer.py"
SAMPLES = TESTS / "fixtures" / "move_pine_layer"
PINE = Path("pineforge_codegen/script_types/pine")
LEAF = "src/source/leaf.cpp"
BRIDGE = "src/compat/pine/bridge.cpp"
SCRATCH = "src/scratch_table_binders.hpp"
SPDX = b"// SPDX-License-Identifier: Apache-2.0"
COPIED = {
    LEAF, BRIDGE, SCRATCH, "src/source/piece.inc", "src/compat/pine/shared.hpp",
    "include/pineforge/source/leaf.hpp", "include/pineforge/source/type.hpp",
    "include/pineforge/compat/pine/intraday_cap.hpp", "include/pineforge/compat/pine/local.hpp",
    "include/pineforge/color.hpp", "include/pineforge/drawing.hpp", "include/pineforge/map.hpp",
    "include/pineforge/source/pine_runtime.hpp", "include/pineforge/source/pine_timeframe.hpp",
}


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args], text=True).strip()


def commit_fixture(root):
    git(root, "add", "--all")
    git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-qm", "synthetic inputs")


@pytest.fixture
def checkouts(tmp_path):
    engine = shutil.copytree(SAMPLES / "engine", tmp_path / "engine")
    codegen = shutil.copytree(SAMPLES / "codegen", tmp_path / "codegen")
    bridge = engine / BRIDGE
    bridge.write_bytes(bridge.read_bytes().rstrip(b"\n").replace(b"\n", b"\r\n"))
    scratch = engine / SCRATCH
    scratch.write_bytes(SPDX + b"\n" + scratch.read_bytes())
    for root in (engine, codegen):
        git(root, "init", "-q")
        git(root, "config", "core.autocrlf", "false")
        commit_fixture(root)
    return engine, codegen


def snapshot(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and (".git" not in p.parts or p.name == "index")}


def cli(engine, codegen, *options, expected=0):
    result = subprocess.run(
        [sys.executable, SCRIPT, "--engine", engine, "--codegen", codegen, *options],
        capture_output=True, text=True,
    )
    assert result.returncode == expected, (result.stdout, result.stderr)
    return result.stderr


def test_copy_preserves_engine_and_records_only_missing_notices(checkouts):
    engine, codegen = checkouts
    before = snapshot(engine)
    package = snapshot(codegen)
    cli(engine, codegen)
    after = snapshot(codegen)
    assert snapshot(engine) == before
    assert {path: after[path] for path in package} == package
    header, *rows = (codegen / PINE / "MOVED.tsv").read_text().splitlines()
    assert header == "engine_revision\t" + git(engine, "rev-parse", "HEAD")
    assert len(rows) == len(COPIED)
    assert {row.partition("\t")[0] for row in rows} == COPIED
    assert after.keys() - package.keys() == {PINE / "MOVED.tsv", *(PINE / p for p in COPIED)}
    for row in rows:
        source, destination, old, new, exceptions = row.split("\t")
        assert destination == (PINE / source).as_posix()
        assert old == git(engine, "rev-parse", f"HEAD:{source}")
        assert new == git(codegen, "hash-object", destination)
        notice = SPDX + (b"\r\n" if source == BRIDGE else b"\n")
        assert exceptions == ("" if source == SCRATCH else "1")
        assert after[PINE / source] == (b"" if source == SCRATCH else notice) + before[Path(source)]
    cli(engine, codegen, "--check")
    cli(engine, codegen)
    assert (snapshot(engine), snapshot(codegen)) == (before, after)


@pytest.mark.parametrize("drift", [
    "missing", "extra", "content", "notice", "exception", "revision", "engine-only", "engine-edit",
])
def test_check_rejects_drift_without_repairing_it(checkouts, drift):
    engine, codegen = checkouts
    cli(engine, codegen)
    copy = codegen / PINE / LEAF
    manifest = codegen / PINE / "MOVED.tsv"
    if drift == "missing":
        copy.unlink()
    elif drift == "extra":
        (copy.parent / "ignored.cpp").touch()
    elif drift == "content":
        copy.write_bytes(copy.read_bytes() + b"// drift\n")
    elif drift == "notice":
        copy.write_bytes(copy.read_bytes().replace(SPDX, b"// different"))
    elif drift == "exception":
        manifest.write_bytes(manifest.read_bytes().replace(b"\t1\n", b"\t1,2\n", 1))
    elif drift == "revision":
        (engine / "client.cpp").write_text("// unrelated change\n")
        commit_fixture(engine)
    elif drift == "engine-only":
        (engine / "src/source/extra.hpp").touch()
    else:
        (engine / LEAF).write_bytes(b"// uncommitted\n")
    before = snapshot(engine), snapshot(codegen)
    assert cli(engine, codegen, "--check", expected=1)
    assert (snapshot(engine), snapshot(codegen)) == before


def test_regenerate_after_engine_change(checkouts):
    engine, codegen = checkouts
    cli(engine, codegen)
    old = engine / "src/source/piece.inc"
    old.rename(old.with_name("renamed.inc"))
    leaf = engine / LEAF
    leaf.write_bytes(leaf.read_bytes().replace(b"piece.inc", b"renamed.inc"))
    commit_fixture(engine)
    cli(engine, codegen, "--check", expected=1)
    cli(engine, codegen)
    cli(engine, codegen, "--check")
    assert not (codegen / PINE / "src/source/piece.inc").exists()
    assert (codegen / PINE / LEAF).read_bytes().endswith(leaf.read_bytes())


def test_reject_foreign_license_before_writing(checkouts):
    engine, codegen = checkouts
    (engine / SCRATCH).write_bytes(b"/*\n SPDX-License-Identifier: MIT\n */\n")
    commit_fixture(engine)
    before = snapshot(engine), snapshot(codegen)
    assert "foreign SPDX" in cli(engine, codegen, expected=1)
    assert (snapshot(engine), snapshot(codegen)) == before
