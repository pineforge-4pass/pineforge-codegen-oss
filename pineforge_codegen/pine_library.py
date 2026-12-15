"""Build the packaged Pine layer against an installed engine or its CMake build tree."""

import argparse
from contextlib import ExitStack
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory


_PINE = Path(__file__).resolve().with_name("script_types") / "pine"
_ARCHIVE = "libpineforge_pine.a"
_CMAKE = """\
cmake_minimum_required(VERSION 3.16)
project(PineLibrary LANGUAGES CXX)
find_package(PineForge CONFIG REQUIRED PATHS "${CMAKE_PREFIX_PATH}" NO_DEFAULT_PATH)

# Use the configuration selected by the engine package.
get_property(configs TARGET PineForge::pineforge PROPERTY IMPORTED_CONFIGURATIONS)
if(configs AND NOT CMAKE_BUILD_TYPE)
    list(GET configs 0 engine_config)
    if(CMAKE_CONFIGURATION_TYPES)
        set(CMAKE_CONFIGURATION_TYPES "${engine_config}")
    else()
        set(CMAKE_BUILD_TYPE "${engine_config}")
    endif()
endif()

file(GLOB_RECURSE source LIST_DIRECTORIES false "${PINE_ROOT}/src/source/*.cpp")
file(GLOB_RECURSE compat LIST_DIRECTORIES false "${PINE_ROOT}/src/compat/pine/*.cpp")
if(NOT source OR NOT compat)
    message(FATAL_ERROR "Missing packaged Pine .cpp files under ${PINE_ROOT}/src")
endif()
# Archivers normally drop the directory from each object name. Give every
# translation unit a path-derived name, preserving the real file's quoted
# include context (both trees contain market_admission.cpp).
foreach(cpp IN LISTS source compat)
    file(RELATIVE_PATH relative "${PINE_ROOT}/src" "${cpp}")
    string(REPLACE "/" "__" name "${relative}")
    set(unit "${CMAKE_CURRENT_BINARY_DIR}/${name}")
    file(WRITE "${unit}" "#include \\"${cpp}\\"\\n")
    list(APPEND units "${unit}")
endforeach()
add_library(pineforge_pine STATIC ${units})
target_link_libraries(pineforge_pine PRIVATE PineForge::pineforge)
target_include_directories(pineforge_pine PRIVATE "${PINE_ROOT}/include" "${PINE_ROOT}/src")
if(PINE_INTERNAL)
    target_include_directories(pineforge_pine PRIVATE "${PINE_INTERNAL}")
endif()
if(PINE_GENERATED)
    target_include_directories(pineforge_pine BEFORE PRIVATE "${PINE_GENERATED}")
endif()
# A generator expression suppresses the per-config subdirectory on multi-config builds.
set_target_properties(pineforge_pine PROPERTIES
    POSITION_INDEPENDENT_CODE ON
    ARCHIVE_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/$<0:>")
"""


@dataclass(frozen=True)
class _EnginePackage:
    prefix: Path
    config_dir: Path
    internal: Path | None = None
    include: Path | None = None


def _engine_package(engine: Path, generated: Path | None) -> _EnginePackage:
    installed = "lib*/cmake/PineForge/PineForgeConfig.cmake"
    for config in sorted(engine.glob(installed)):
        if config.is_file():
            return _EnginePackage(engine, config.parent)

    if generated is not None:
        build = generated.resolve().parent
        config = build / "PineForgeConfig.cmake"
        if config.is_file():
            return _EnginePackage(build, build, build / "pine-internal", engine / "include")
        location = f"{config} (parent of --generated)"
    else:
        location = f"{engine}/build/PineForgeConfig.cmake (pass --generated {engine}/build/include)"
    raise ValueError(f"PineForge package unavailable: installed {engine / installed}; build tree {location}")


def _engine_version(engine: Path, generated: Path | None = None) -> str:
    """Match the tools' engineVersion order, keeping prerelease suffixes."""
    includes = [engine / "include"]
    if generated is not None:
        includes.insert(0, generated)
    for include in includes:
        header = include / "pineforge/version.h"
        if not header.is_file():
            continue
        text = header.read_text(encoding="utf-8")
        for macro in ("PINEFORGE_VERSION_FULL", "PINEFORGE_VERSION_STRING", "PINEFORGE_VERSION"):
            match = re.search(rf'^\s*#\s*define\s+{macro}\s+"([^"\n]+)"', text, re.MULTILINE)
            if match:
                return match[1]
    fallback = engine / "VERSION"
    if fallback.is_file():
        version = fallback.read_text(encoding="utf-8").strip()
        if version:
            return version
    raise ValueError(f"Engine version not found in pineforge/version.h or {fallback}")


def _forwarded_headers(engine: Path, internal: Path):
    """Follow the engine's one-include forwarders, including non-src originals."""
    root = internal / "pineforge/internal"
    if not root.is_dir():
        raise ValueError(f"Missing PineForge internal header directory: {root}")
    for header in root.rglob("*"):
        if not header.is_file():
            continue
        text = header.read_text(encoding="utf-8")
        match = re.search(r'^\s*#\s*include\s*"([^"\n]+)"', text, re.MULTILINE)
        if not match:
            raise ValueError(f"{header}: expected a quoted include of the original engine header")
        original = (header.parent / match[1]).resolve()
        yield original.relative_to(engine).as_posix(), original


def _checksum(engine: Path, pine: Path, internal: Path | None = None) -> str:
    """Hash relative paths and contents, independent of install location and mtimes."""
    roots = (
        ("include/pineforge", engine / "include/pineforge"),
        ("script_types/pine/include", pine / "include"),
        ("script_types/pine/src", pine / "src"),
    )
    digest = hashlib.sha256()

    def hash_tree(prefix, files):
        for name, path in sorted(files):
            content = path.read_bytes()
            # Frame each record so neither path nor content can bleed into the next.
            digest.update(f"{prefix}/{name}\0".encode())
            digest.update(len(content).to_bytes(8, "big"))
            digest.update(content)

    for prefix, root in roots:
        hash_tree(prefix, ((p.relative_to(root).as_posix(), p) for p in root.rglob("*") if p.is_file()))
    if internal is not None:
        hash_tree("pine-internal", _forwarded_headers(engine, internal))
    return digest.hexdigest()


def _matches(archive: Path, checksum: str) -> bool:
    # A lock-free reader must not pair an old stamp with a replacement
    # archive. Publication always changes the archive inode.
    try:
        before = archive.stat()
        stamp = archive.with_suffix(".a.sha256")
        return (stat.S_ISREG(before.st_mode) and before.st_size > 0
                and stamp.read_bytes().strip() == checksum.encode()
                and os.path.samestat(before, archive.stat()))
    except (FileNotFoundError, NotADirectoryError, PermissionError):
        return False


def _prepare(stack: ExitStack, archive: Path, checksum: str) -> Path | None:
    # Only builders need a lock. Lock the version directory itself, so no
    # lock file needs to be created, cleaned up or shipped in an image.
    import fcntl

    archive.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(archive.parent, os.O_RDONLY | os.O_DIRECTORY)
    stack.callback(os.close, fd)
    fcntl.flock(fd, fcntl.LOCK_EX)
    if _matches(archive, checksum):  # another builder finished while we waited
        return None
    return Path(stack.enter_context(TemporaryDirectory(dir=archive.parent)))


def _source_tree(work: Path, package: _EnginePackage) -> Path:
    """Recreate the engine's quoted-include layout for archives and consumers."""
    tree = work / "pine"
    public = (package.include or package.prefix / "include") / "pineforge"
    internal = (package.internal / "pineforge/internal" if package.internal else public / "internal")

    def overlay(source: Path, dest: Path, *, forward: bool = False) -> None:
        for original in source.rglob("*"):
            if not original.is_file():
                continue
            target = dest / original.relative_to(source)
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                if forward:
                    target.write_text(f'#include "{original.as_posix()}"\n', encoding="utf-8")
                else:
                    target.symlink_to(original)

    # Local includes take precedence. Keep the original forwards intact:
    # their quoted paths may themselves be relative to the engine tree.
    overlay(_PINE / "include", tree / "include")
    overlay(_PINE / "src", tree / "src")
    overlay(public, tree / "include/pineforge", forward=True)
    overlay(internal, tree / "src", forward=True)
    # The engine also exports private headers outside src, e.g. runner/.
    for directory in internal.glob("*/"):
        if directory.is_dir() and not (tree / directory.name).exists():
            (tree / directory.name).symlink_to(directory, target_is_directory=True)
    return tree


def _compile(work: Path, package: _EnginePackage, generated: Path | None, jobs: int) -> Path:
    (work / "CMakeLists.txt").write_text(_CMAKE, encoding="utf-8")
    binary = work / "build"
    configure = [
        "cmake", "-S", work, "-B", binary,
        f"-DCMAKE_PREFIX_PATH={package.prefix}", f"-DPineForge_DIR={package.config_dir}",
        f"-DPINE_ROOT={_source_tree(work, package)}",
    ]
    if "CMAKE_GENERATOR" not in os.environ and shutil.which("ninja"):
        configure.extend(["-G", "Ninja"])
    if package.internal is not None:
        configure.append(f"-DPINE_INTERNAL={package.internal}")
    if generated is not None:
        configure.append(f"-DPINE_GENERATED={generated.resolve()}")
    # Inherit both streams: compilers and different CMake generators use either.
    subprocess.run(configure, check=True)
    subprocess.run(["cmake", "--build", binary, "--parallel", str(jobs)], check=True)
    return binary / _ARCHIVE


def build(engine: Path, *, generated: Path | None = None, jobs: int | None = None) -> Path:
    """Return the absolute path to the cached or freshly built static archive."""
    if jobs is None:
        jobs = os.cpu_count() or 1
    if jobs < 1:
        raise ValueError("--jobs must be positive")
    engine = engine.resolve()
    package = _engine_package(engine, generated)
    version = _engine_version(engine, generated)
    checksum = _checksum(engine, _PINE, package.internal)
    archive = _PINE.parent / "_build" / version / _ARCHIVE
    if _matches(archive, checksum):
        return archive
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    fallback = cache / "pineforge" / "script_types" / version / _ARCHIVE
    if _matches(fallback, checksum):
        return fallback

    with ExitStack() as stack:
        try:
            work = _prepare(stack, archive, checksum)
        except OSError:
            archive = fallback
            work = _prepare(stack, archive, checksum)
        if work is None:
            return archive
        built = _compile(work, package, generated, jobs)
        if not built.stat().st_size:
            raise ValueError(f"Empty archive: {built}")
        stamp = built.with_suffix(".a.sha256")
        stamp.write_text(checksum + "\n", encoding="ascii")
        # Same filesystem, under the writer lock. Never expose an old archive
        # with the new stamp, or a new archive without its stamp.
        if archive.exists():
            archive.replace(work / "previous.a")
        stamp.replace(archive.with_suffix(".a.sha256"))
        built.replace(archive)
    return archive


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("path", help="Print the packaged Pine source root for the engine build")
    builder = commands.add_parser("build", help="Build or reuse libpineforge_pine.a")
    key = commands.add_parser("key", help="Print the input SHA-256 without building")
    for command in (builder, key):
        command.add_argument("--engine", type=Path, required=True, help="Engine prefix or source root")
        command.add_argument("--generated", type=Path, help="Generated headers, e.g. <build>/include")
    builder.add_argument("--jobs", type=int, help="Parallel build jobs (default: CPU count)")
    args = parser.parse_args(argv)
    if args.command == "path":
        print(_PINE)
        return 0
    try:
        if args.command == "key":
            engine = args.engine.resolve()
            package = _engine_package(engine, args.generated)
            print(_checksum(engine, _PINE, package.internal))
        else:
            print(build(args.engine, generated=args.generated, jobs=args.jobs))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"pine_library: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
