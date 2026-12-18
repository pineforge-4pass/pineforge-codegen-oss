"""Build the Pine layer with an installed engine or its CMake build tree."""

from concurrent.futures import ThreadPoolExecutor
import re
import shutil
import subprocess
import sys
from pathlib import Path
from threading import Barrier, Event

import pytest


PACKAGE = Path(__file__).resolve().parents[1] / "pineforge_codegen"
VERSION = "1.2.3-rc.4"
ARCHIVE = "libpineforge_pine.a"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_checksum_tracks_relative_names_and_bytes_of_only_the_three_trees(tmp_path):
    from pineforge_codegen.pine_library import _checksum

    engine = tmp_path / "engine"
    pine = tmp_path / "script_types/pine"
    inputs = [
        engine / "include/pineforge/version.h",
        engine / "include/pineforge/internal/detail/table.def",
        pine / "include/pineforge/source/public.hpp",
        pine / "src/source/private.inc",
        pine / "src/compat/pine/bridge.cpp",
    ]
    for path in inputs:
        write(path, "a")
    original = _checksum(engine, pine)
    assert re.fullmatch("[0-9a-f]{64}", original)
    for path in inputs:
        write(path, "b")
        assert _checksum(engine, pine) != original, path
        write(path, "a")
    moved = inputs[-1].rename(pine / "src/source/bridge.cpp")
    assert _checksum(engine, pine) != original
    moved.rename(inputs[-1])

    for path in (
        engine / "include/other.hpp", engine / "lib/libpineforge.a",
        pine / "MOVED.tsv", pine.parent / "drawing.hpp",
        pine.parent / "_build" / VERSION / ARCHIVE, tmp_path / "generated/override.h",
    ):
        write(path, "outside")
    assert _checksum(engine, pine) == original

    # Relocating both trees and reversing creation order must preserve the key.
    other = tmp_path / "different root"
    for path in reversed(inputs):
        write(other / path.relative_to(tmp_path), "a")
    assert _checksum(other / "engine", other / "script_types/pine") == original


@pytest.fixture
def installation(tmp_path):
    engine = tmp_path / "installed engine"
    write(engine / "include/pineforge/version.h",
          f'#define PINEFORGE_VERSION_MMP "1.2.3"\n#define PINEFORGE_VERSION_FULL "{VERSION}"\n')
    write(engine / "include/pineforge/internal/input.hpp", "#define INPUT 1\n")
    write(engine / "lib/cmake/PineForge/PineForgeConfig.cmake", """
file(APPEND "${CMAKE_CURRENT_LIST_DIR}/configured" "configure\\n")
add_library(PineForge::pineforge INTERFACE IMPORTED)
set_target_properties(PineForge::pineforge PROPERTIES
    INTERFACE_INCLUDE_DIRECTORIES "${CMAKE_CURRENT_LIST_DIR}/../../../include"
    INTERFACE_COMPILE_DEFINITIONS "FROM_DEFINITION=2"
    INTERFACE_COMPILE_OPTIONS "-DFROM_OPTION=3"
    INTERFACE_COMPILE_FEATURES cxx_std_20)
""")
    # Keep the real package entry point but replace the large layer with two
    # tiny translation units. Both directories also have a common basename
    # in the shipped layer (market_admission.cpp).
    package = tmp_path / PACKAGE.name
    shutil.copytree(PACKAGE, package, ignore=shutil.ignore_patterns("pine", "_build", "__pycache__"))
    pine = package / "script_types/pine"
    write(pine / "include/pineforge/source/public.hpp", "#define PUBLIC_VALUE 4\n")
    write(pine / "src/source/private.inc", "#define PRIVATE_VALUE 5\n")
    write(pine / "include/choice.hpp", '#error "generated headers must come first"\n')
    generated = tmp_path / "generated headers"
    write(generated / "choice.hpp", "#define CHOICE 6\n")
    write(pine / "src/source/shared.cpp", """
#include <pineforge/internal/input.hpp>
#include <pineforge/source/public.hpp>
#include "private.inc"
#include <choice.hpp>
static_assert(__cplusplus >= 202002L);
static_assert(FROM_DEFINITION == 2 && FROM_OPTION == 3);
static_assert(PUBLIC_VALUE == 4 && PRIVATE_VALUE == 5 && CHOICE == 6);
int value() { return INPUT; }
""")
    write(pine / "src/compat/pine/shared.cpp", "int bridge() { return 7; }\n")
    return engine, pine, generated


def cli(engine, generated, command="build", *, env=None):
    options = ["--jobs", "2"] if command == "build" else []
    if generated is not None:
        options.extend(["--generated", generated.relative_to(engine.parent)])
    return subprocess.run(
        [sys.executable, "-m", "pineforge_codegen.pine_library", command,
         "--engine", engine.name, *options],
        cwd=engine.parent, env=env, capture_output=True, text=True,
    )


def snapshot(root):
    return {p.relative_to(root): p.stat().st_mtime_ns for p in root.rglob("*")}


def test_engine_can_locate_sources_without_configuring(installation):
    engine, pine, _ = installation
    result = subprocess.run(
        [sys.executable, "-m", "pineforge_codegen.pine_library", "path"],
        cwd=engine.parent, capture_output=True, text=True, check=True,
    )
    assert result.stdout == f"{pine}\n"


def test_original_relative_includes_resolve_outside_the_copy(installation):
    engine, pine, generated = installation
    write(engine / "include/pineforge/internal/runner/json.hpp", "#define JSON_VALUE 8\n")
    write(engine / "include/pineforge/clock.hpp", "#define CLOCK_VALUE 9\n")
    write(pine / "include/pineforge/compat/pine/time.hpp", '#include "../../clock.hpp"\n')
    write(pine / "src/source/shared.cpp", """
#include "../input.hpp"
#include "../../runner/json.hpp"
#include <pineforge/compat/pine/time.hpp>
static_assert(INPUT == 1 && JSON_VALUE == 8 && CLOCK_VALUE == 9);
""")
    write(pine / "src/compat/pine/shared.cpp", """
#include "../../input.hpp"
static_assert(INPUT == 1);
""")
    before = snapshot(pine)
    result = cli(engine, generated)
    assert result.returncode == 0, result.stdout + result.stderr
    assert snapshot(pine) == before


def test_read_only_prebuilt_archive_without_toolchain(installation, tmp_path):
    from pineforge_codegen.pine_library import _checksum

    engine, pine, generated = installation
    version = "2.0.0-rc.1"
    write(engine / "include/pineforge/version.h", "#pragma once\n")
    write(generated / "pineforge/version.h", f'#define PINEFORGE_VERSION_STRING "{version}"\n')
    archive = pine.parent / "_build" / version / ARCHIVE
    write(archive, "!<arch>\n")
    write(archive.with_suffix(".a.sha256"), _checksum(engine, pine) + "\n")
    tools = tmp_path / "empty"
    tools.mkdir()
    package = pine.parents[1]
    modes = {p: p.stat().st_mode for p in (package, *package.rglob("*"))}
    try:
        for path, mode in modes.items():
            path.chmod(mode & ~0o222)
        before = snapshot(tmp_path)
        result = cli(engine, generated, env={"PATH": str(tools), "PYTHONDONTWRITEBYTECODE": "1"})
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout == f"{archive}\n"
        assert snapshot(tmp_path) == before
    finally:
        for path, mode in modes.items():
            path.chmod(mode)


def test_concurrent_misses_publish_one_complete_pair(installation, monkeypatch):
    from pineforge_codegen import pine_library

    engine, pine, generated = installation
    monkeypatch.setattr(pine_library, "_PINE", pine)
    monkeypatch.setattr(Path, "home", lambda: engine.parent)
    archive = pine.parent / "_build" / VERSION / ARCHIVE
    stamp = archive.with_suffix(".a.sha256")
    checksum = pine_library._checksum(engine, pine)
    calls = []
    entered = Event()
    finish = Event()
    missed = Barrier(2, timeout=10)
    prepare = pine_library._prepare

    def simultaneous_misses(*args):
        # Both callers must miss before either can acquire the writer lock.
        missed.wait()
        return prepare(*args)

    def compile_in_private(work, engine, generated, jobs):
        calls.append(work)
        built = work / ARCHIVE
        built.write_bytes(b"partial")
        entered.set()
        assert finish.wait(10)
        built.write_bytes(b"complete")
        return built

    def build():
        result = pine_library.build(engine, generated=generated)
        return result, result.read_bytes(), stamp.read_text().strip()

    monkeypatch.setattr(pine_library, "_prepare", simultaneous_misses)
    monkeypatch.setattr(pine_library, "_compile", compile_in_private)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(build) for _ in range(2)]
        try:
            assert entered.wait(10)
            assert not archive.exists() and not stamp.exists()
        finally:
            finish.set()
        for future in futures:
            assert future.result(timeout=10) == (archive, b"complete", checksum)
    assert len(calls) == 1
    assert set(archive.parent.iterdir()) == {archive, stamp}


def configure_command(tmp_path, monkeypatch, *, ninja, generator=None):
    from pineforge_codegen import pine_library

    tools = {"ninja": str(tmp_path / "ninja")} if ninja else {}
    monkeypatch.setattr(shutil, "which", tools.get)
    if generator is None:
        monkeypatch.delenv("CMAKE_GENERATOR", raising=False)
    else:
        monkeypatch.setenv("CMAKE_GENERATOR", generator)

    commands = []
    monkeypatch.setattr(subprocess, "run", lambda args, *, check: commands.append(args))
    package = pine_library._EnginePackage(tmp_path, tmp_path)
    pine_library._compile(tmp_path, package, generated=None, jobs=1)
    return commands[0]


def test_configure_prefers_ninja_on_path(tmp_path, monkeypatch):
    command = configure_command(tmp_path, monkeypatch, ninja=True)
    assert "-G" in command
    assert command[command.index("-G") + 1] == "Ninja"


def test_configure_uses_cmake_default_without_ninja(tmp_path, monkeypatch):
    command = configure_command(tmp_path, monkeypatch, ninja=False)
    assert "-G" not in command


def test_configure_respects_cmake_generator(tmp_path, monkeypatch):
    command = configure_command(tmp_path, monkeypatch, ninja=True, generator="Unix Makefiles")
    assert "-G" not in command


def test_engine_version_priority(installation):
    from pineforge_codegen.pine_library import _engine_version

    engine, _, generated = installation
    header = generated / "pineforge/version.h"
    write(engine / "VERSION", " 0.5.0\n")
    write(header, '#define PINEFORGE_VERSION "1.0.0"\n'
                  '#define PINEFORGE_VERSION_STRING "1.1.0"\n'
                  '#define PINEFORGE_VERSION_FULL "1.1.0-rc.2+build.5"\n')
    assert _engine_version(engine, generated) == "1.1.0-rc.2+build.5"
    write(header, '#define PINEFORGE_VERSION "1.0.0"\n#define PINEFORGE_VERSION_STRING "1.1.0"\n')
    assert _engine_version(engine, generated) == "1.1.0"
    write(header, '#define PINEFORGE_VERSION "1.0.0"\n')
    assert _engine_version(engine, generated) == "1.0.0"
    write(header, "#pragma once\n")
    assert _engine_version(engine, generated) == VERSION
    write(engine / "include/pineforge/version.h", "#pragma once\n")
    assert _engine_version(engine) == "0.5.0"


def test_build_from_package_and_rebuild_only_when_inputs_change(installation):
    engine, pine, generated = installation
    archive = pine.parent / "_build" / VERSION / ARCHIVE
    stamp = archive.with_suffix(".a.sha256")
    calls = engine / "lib/cmake/PineForge/configured"
    first = cli(engine, generated)
    assert first.returncode == 0, first.stdout + first.stderr
    assert first.stdout.splitlines()[-1] == str(archive)
    members = subprocess.check_output(["ar", "t", archive], text=True).splitlines()
    assert len(members) == len(set(members)) == 2, members
    checksum = stamp.read_text().strip()
    assert re.fullmatch("[0-9a-f]{64}", checksum)
    times = archive.stat().st_mtime_ns, stamp.stat().st_mtime_ns

    header = engine / "include/pineforge/internal/input.hpp"
    header.touch()
    again = cli(engine, generated)
    assert again.returncode == 0, again.stdout + again.stderr
    assert again.stdout.splitlines()[-1] == str(archive)
    assert calls.read_text().splitlines() == ["configure"]
    assert (archive.stat().st_mtime_ns, stamp.stat().st_mtime_ns) == times

    write(header, "#define INPUT 2\n")
    rebuilt = cli(engine, generated)
    assert rebuilt.returncode == 0, rebuilt.stdout + rebuilt.stderr
    assert rebuilt.stdout.splitlines()[-1] == str(archive)
    assert calls.read_text().splitlines() == ["configure", "configure"]
    assert stamp.read_text().strip() != checksum


def test_key_without_toolchain_matches_build(installation):
    engine, pine, generated = installation
    before = snapshot(engine.parent)
    key = cli(engine, generated, "key", env={"PATH": "", "PYTHONDONTWRITEBYTECODE": "1"})
    assert key.returncode == 0, key.stdout + key.stderr
    assert re.fullmatch("[0-9a-f]{64}\n", key.stdout)
    assert snapshot(engine.parent) == before
    result = cli(engine, generated)
    assert result.returncode == 0, result.stdout + result.stderr
    stamp = pine.parent / "_build" / VERSION / f"{ARCHIVE}.sha256"
    assert stamp.read_text() == key.stdout


def test_unwritable_package_uses_home_cache(installation, monkeypatch, tmp_path):
    from pineforge_codegen import pine_library

    engine, pine, generated = installation
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    # A file blocking directory creation works even for privileged test users.
    write(pine.parent / "_build", "unavailable")
    monkeypatch.setattr(pine_library, "_PINE", pine)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    archive = pine_library.build(engine, generated=generated, jobs=1)
    assert archive == tmp_path / ".cache/pineforge/script_types" / VERSION / ARCHIVE
    assert archive.stat().st_size > 0
    assert archive.with_suffix(".a.sha256").is_file()
    assert pine_library.build(engine, generated=generated) == archive
    calls = engine / "lib/cmake/PineForge/configured"
    assert calls.read_text().splitlines() == ["configure"]

    # A leftover checksum alone cannot certify an empty archive.
    archive.write_bytes(b"")
    assert pine_library.build(engine, generated=generated, jobs=1).stat().st_size > 0
    assert calls.read_text().splitlines() == ["configure", "configure"]


def test_unwritable_package_uses_xdg_cache_unless_empty(installation, monkeypatch, tmp_path, capfd):
    from pineforge_codegen import pine_library

    engine, pine, generated = installation
    write(pine.parent / "_build", "unavailable")
    monkeypatch.setattr(pine_library, "_PINE", pine)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "private")
    shared = tmp_path / "shared cache"
    monkeypatch.setenv("XDG_CACHE_HOME", str(shared))
    args = ["build", "--engine", str(engine), "--generated", str(generated), "--jobs", "1"]
    relative = Path("pineforge/script_types") / VERSION / ARCHIVE
    assert pine_library.main(args) == 0
    assert capfd.readouterr().out.splitlines()[-1] == str(shared / relative)
    assert (shared / relative).stat().st_size > 0

    monkeypatch.setattr(Path, "home", lambda: tmp_path / "other")
    assert pine_library.main(args) == 0
    assert capfd.readouterr().out == f"{shared / relative}\n"
    calls = engine / "lib/cmake/PineForge/configured"
    assert calls.read_text().splitlines() == ["configure"]

    monkeypatch.setenv("XDG_CACHE_HOME", "")
    assert pine_library.main(args) == 0
    expected = tmp_path / "other/.cache" / relative
    assert capfd.readouterr().out.splitlines()[-1] == str(expected)
    assert expected.stat().st_size > 0


def test_compiler_diagnostic_and_failed_rebuild_preserve_last_archive(installation):
    engine, pine, generated = installation
    good = cli(engine, generated)
    assert good.returncode == 0, good.stdout + good.stderr
    archive = Path(good.stdout.splitlines()[-1])
    stamp = archive.with_suffix(".a.sha256")
    previous = archive.read_bytes(), stamp.read_bytes()
    write(pine / "src/compat/pine/shared.cpp", "#error PINE_LAYER_COMPILE_DIAGNOSTIC\n")
    failed = cli(engine, generated)
    assert failed.returncode != 0
    assert "PINE_LAYER_COMPILE_DIAGNOSTIC" in failed.stdout + failed.stderr
    assert (archive.read_bytes(), stamp.read_bytes()) == previous


def test_configure_failure_shows_engine_diagnostic(installation):
    engine, pine, generated = installation
    write(engine / "lib/cmake/PineForge/PineForgeConfig.cmake",
          'message(FATAL_ERROR "PINE_ENGINE_CONFIG_DIAGNOSTIC")\n')
    failed = cli(engine, generated)
    assert failed.returncode != 0
    assert "PINE_ENGINE_CONFIG_DIAGNOSTIC" in failed.stdout + failed.stderr
    assert not (pine.parent / "_build" / VERSION / ARCHIVE).exists()


@pytest.fixture
def build_tree(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    engine = tmp_path / "engine source"
    build = engine / "build"
    write(engine / "include/pineforge/public.hpp", "#define PUBLIC_INPUT 7\n")
    write(build / "include/pineforge/version.h", f'#define PINEFORGE_VERSION_FULL "{VERSION}"\n')
    write(build / "PineForgeConfigVersion.cmake", 'set(PACKAGE_VERSION "1.2.3")\n')
    write(build / "PineForgeConfig.cmake", """
file(APPEND "${CMAKE_CURRENT_LIST_DIR}/configured" "configure\\n")
include("${CMAKE_CURRENT_LIST_DIR}/PineForgeTargets.cmake")
""")
    write(build / "PineForgeTargets.cmake", """
add_library(PineForge::pineforge INTERFACE IMPORTED)
set_target_properties(PineForge::pineforge PROPERTIES
    INTERFACE_INCLUDE_DIRECTORIES "${CMAKE_CURRENT_LIST_DIR}/../include;${CMAKE_CURRENT_LIST_DIR}/include")
""")
    # The original need not have the same name or directory as its forwarder.
    original = engine / "src/private/original.hpp"
    write(original, "#define INPUT 1\n")
    forwarder = build / "pine-internal/pineforge/internal/detail/input.hpp"
    write(forwarder, f'#pragma once\n#include "{original}"\n')

    package = tmp_path / PACKAGE.name
    shutil.copytree(PACKAGE, package, ignore=shutil.ignore_patterns("pine", "_build", "__pycache__"))
    pine = package / "script_types/pine"
    write(pine / "src/source/value.cpp", """
#include <pineforge/public.hpp>
#include <pineforge/version.h>
#include <pineforge/internal/detail/input.hpp>
const char* version() { return PINEFORGE_VERSION_FULL; }
int value() { return PUBLIC_INPUT + INPUT; }
""")
    write(pine / "src/compat/pine/bridge.cpp", "int bridge() { return 5; }\n")
    write(pine / "include/pineforge/source/public.hpp", "#pragma once\n")
    return engine, pine, build / "include", original


def test_build_tree_reuses_archive_until_internal_original_changes(build_tree):
    engine, pine, generated, original = build_tree
    archive = pine.parent / "_build" / VERSION / ARCHIVE
    stamp = archive.with_suffix(".a.sha256")
    calls = generated.parent / "configured"
    first = cli(engine, generated)
    assert first.returncode == 0, first.stdout + first.stderr
    assert first.stdout.splitlines()[-1] == str(archive)
    assert archive.stat().st_size > 0
    before = stamp.read_text()
    again = cli(engine, generated)
    assert again.returncode == 0, again.stdout + again.stderr
    assert again.stdout == f"{archive}\n"
    assert calls.read_text().splitlines() == ["configure"]

    write(original, "#define INPUT 2\n")
    key = cli(engine, generated, "key")
    assert key.returncode == 0, key.stdout + key.stderr
    assert key.stdout != before
    rebuilt = cli(engine, generated)
    assert rebuilt.returncode == 0, rebuilt.stdout + rebuilt.stderr
    assert rebuilt.stdout.splitlines()[-1] == str(archive)
    assert calls.read_text().splitlines() == ["configure", "configure"]
    assert stamp.read_text() == key.stdout


def test_build_tree_key_uses_only_the_originals_named_by_forwarders(build_tree):
    engine, _, generated, original = build_tree
    first = cli(engine, generated, "key")
    assert first.returncode == 0, first.stdout + first.stderr
    other = engine / "src/detail/input.hpp"
    write(other, original.read_text())
    unused = cli(engine, generated, "key")
    assert unused.returncode == 0, unused.stdout + unused.stderr
    assert unused.stdout == first.stdout
    # Same bytes, but the relative name of the original now differs.
    forwarder = generated.parent / "pine-internal/pineforge/internal/detail/input.hpp"
    write(forwarder, f'#pragma once\n#include "{other}"\n')
    changed = cli(engine, generated, "key")
    assert changed.returncode == 0, changed.stdout + changed.stderr
    assert changed.stdout != first.stdout
    assert not (generated.parent / "configured").exists()


def test_build_tree_without_generated_names_both_package_locations(build_tree):
    engine, _, _, _ = build_tree
    failed = cli(engine, None)
    assert failed.returncode != 0
    assert str(engine / "lib*/cmake/PineForge/PineForgeConfig.cmake") in failed.stderr
    assert "--generated" in failed.stderr
    assert "build/PineForgeConfig.cmake" in failed.stderr
