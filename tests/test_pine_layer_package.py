"""Check the actual distributions, including the generator's runtime license."""

import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
PINE = "pineforge_codegen/script_types/pine/"
MANIFEST = PINE + "MOVED.tsv"
LICENSE = "pineforge_codegen/script_types/LICENSE"
LOCAL_BUILDS = "pineforge_codegen/script_types/_build/"


def test_layer_folder_matches_git():
    names = subprocess.check_output(
        ["git", "ls-files", "--", PINE], cwd=ROOT, text=True,
    ).splitlines()
    assert MANIFEST in names, f"NOT COMPARED: expected tracked {MANIFEST}, got {names}"
    paths = {p.relative_to(ROOT).as_posix() for p in (ROOT / PINE).rglob("*") if p.is_file()}
    assert paths == set(names)
    ignored = subprocess.check_output(
        ["git", "ls-files", "--cached", "--ignored", "--exclude-standard", "--", PINE],
        cwd=ROOT, text=True,
    ).splitlines()
    assert not ignored, f"Files excluded from the distribution: {ignored}"


def check_payload(names, read):
    assert MANIFEST in names, f"missing {MANIFEST}"
    manifest = read(MANIFEST)
    assert manifest == (ROOT / MANIFEST).read_bytes()
    header, *rows = manifest.decode("utf-8").splitlines()
    assert re.fullmatch(r"engine_revision\t[0-9a-f]{40}", header)
    destinations = [dest for _, dest, _, _, _ in (row.split("\t") for row in rows)]
    assert any(name.endswith(".hpp") for name in destinations), "manifest lists no headers"
    assert any(name.endswith(".cpp") for name in destinations), "manifest lists no sources"
    assert len(set(destinations)) == len(destinations)
    assert {name for name in names if name.startswith(PINE)} == {MANIFEST, *destinations}
    for name in destinations:
        assert read(name) == (ROOT / name).read_bytes(), name
    assert LICENSE in names, f"missing {LICENSE}"
    assert read(LICENSE) == (ROOT / "LICENSE").read_bytes()
    assert not any(name.startswith(LOCAL_BUILDS) for name in names)


def test_wheel_ships_pine_manifest_headers_and_root_license(tmp_path, monkeypatch):
    dist = tmp_path
    if "PINEFORGE_TEST_DIST" in os.environ:
        dist = Path(os.environ["PINEFORGE_TEST_DIST"])
    else:
        try:
            import hatchling.build as backend
        except ModuleNotFoundError:
            # An editable install normally keeps its build backend isolated.
            subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps",
                            "--wheel-dir", dist, ROOT], check=True)
        else:
            monkeypatch.chdir(ROOT)
            backend.build_wheel(str(dist))
            backend.build_sdist(str(dist))
    wheels = list(dist.glob("*.whl"))
    assert len(wheels) == 1, f"NOT COMPARED: expected one wheel, got {wheels}"
    with zipfile.ZipFile(wheels[0]) as wheel:
        check_payload({n for n in wheel.namelist() if not n.endswith("/")}, wheel.read)
    sdists = list(dist.glob("*.tar.gz"))
    if sdists or "PINEFORGE_TEST_DIST" in os.environ:
        assert len(sdists) == 1, f"NOT COMPARED: expected one sdist, got {sdists}"
        with tarfile.open(sdists[0]) as sdist:
            files = {m.name.partition("/")[2]: m for m in sdist if m.isfile()}
            check_payload(files, lambda name: sdist.extractfile(files[name]).read())
