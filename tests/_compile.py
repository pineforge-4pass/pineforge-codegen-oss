"""Shared helper for compile-only tests against the pineforge-engine headers.

The pure-transpiler test suite intentionally never invokes a C++ compiler,
because the transpiler ships independently of any built ``libpineforge.a``
(see README "Running tests"). End-to-end compile + run + diff testing
lives downstream in ``pineforge-backend``.

This helper enables an *opt-in* middle ground: given the pineforge-engine
include directory and a working Eigen header tree, run ``g++ -fsyntax-only``
against a transpiled C++ source string and assert it parses against the
public engine headers. No linker, no runtime — just structural validity.

Activation contract (env vars):

* ``PINEFORGE_ENGINE_INCLUDE`` — path to ``pineforge-engine/include``
  (the directory containing ``pineforge/engine.hpp``). Required.
* ``PINEFORGE_EIGEN_INCLUDE`` — path to an Eigen 3 header root (the dir
  whose immediate child is ``Eigen/``). Optional; falls back to
  ``/opt/homebrew/include/eigen3`` if present, else
  ``/usr/local/include/eigen3``. Skips the test when no Eigen tree is
  resolvable.
* ``PINEFORGE_GENERATED_INCLUDE`` — optional path to the include dir holding
  the CMake-generated ``pineforge/version.h``. Auto-resolved when unset:
  the engine include itself, then any ``build*/include`` beside the engine
  checkout, then a stub synthesized from ``version.h.in`` + ``VERSION`` — so
  the syntax check works even without a configured CMake build.
* ``CXX`` — compiler binary; defaults to ``g++``.

If any of the above is missing, the calling test is skipped via
``pytest.skip(...)`` so CI without an engine checkout stays green.
With ``PINEFORGE_REQUIRE_NATIVE=1``, a missing input fails instead.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from functools import cache
from pathlib import Path

import pytest

from pineforge_codegen import pine_library


def _resolve_engine_include() -> Path | None:
    """Resolve the engine include dir from PINEFORGE_ENGINE_INCLUDE.

    Accepts either the include directory itself or a path that contains
    ``include/pineforge/engine.hpp``. Returns ``None`` when not set or not
    valid.
    """
    raw = os.environ.get("PINEFORGE_ENGINE_INCLUDE", "")
    if raw:
        p = Path(raw).expanduser().resolve()
        if (p / "pineforge" / "engine.hpp").is_file():
            return p
        if (p / "include" / "pineforge" / "engine.hpp").is_file():
            return p / "include"
        return None
    # Auto-detect sibling pineforge-engine checkout when env var not set.
    here = Path(__file__).resolve()
    candidates = []
    p = here
    for _ in range(8):
        p = p.parent
        candidates.append(p)
    for parent in candidates:
        cand = parent / "pineforge-engine" / "include"
        if (cand / "pineforge" / "engine.hpp").is_file():
            return cand.resolve()
    return None


def _resolve_eigen_include() -> Path | None:
    """Resolve an Eigen header tree (the dir whose child is ``Eigen/``)."""
    raw = os.environ.get("PINEFORGE_EIGEN_INCLUDE", "")
    candidates: list[Path] = []
    if raw:
        candidates.append(Path(raw).expanduser())
    candidates.extend([
        Path("/opt/homebrew/include/eigen3"),
        Path("/opt/homebrew/include"),
        Path("/usr/local/include/eigen3"),
        Path("/usr/local/include"),
        Path("/usr/include/eigen3"),
        Path("/usr/include"),
    ])
    for cand in candidates:
        if (cand / "Eigen" / "Dense").is_file():
            return cand.resolve()
    return None


def _resolve_compiler() -> str | None:
    """Resolve the C++ compiler binary (defaults to ``g++``)."""
    name = os.environ.get("CXX", "g++")
    return shutil.which(name)


def _synthesize_version_header(engine_inc: Path, template: Path) -> Path | None:
    """Render ``version.h.in`` into a temp include dir so -fsyntax-only resolves
    ``<pineforge/version.h>`` even with no CMake build. The macros are pure
    version strings (no ABI/structural effect), so values from the ``VERSION``
    file with an ``unknown`` git sha are sufficient for a syntax check."""
    version = "0.0.0"
    vf = engine_inc.parent / "VERSION"
    if vf.is_file():
        version = (vf.read_text().strip() or version).splitlines()[0]
    major, minor, patch = (version.split(".") + ["0", "0", "0"])[:3]
    repl = {
        "PINEFORGE_VERSION_MAJOR": major,
        "PINEFORGE_VERSION_MINOR": minor,
        "PINEFORGE_VERSION_PATCH": patch,
        "PINEFORGE_VERSION_MMP": version,
        "PINEFORGE_VERSION_FULL": version,
        "PINEFORGE_VERSION_GIT_SHA": "unknown",
    }
    text = template.read_text()
    for key, val in repl.items():
        text = text.replace(f"@{key}@", val)
    if "@" in text:  # an unsubstituted placeholder would be invalid C++
        return None
    out = Path(tempfile.gettempdir()) / "pineforge_codegen_genhdr" / "include"
    (out / "pineforge").mkdir(parents=True, exist_ok=True)
    (out / "pineforge" / "version.h").write_text(text)
    return out


def _resolve_generated_include(engine_inc: Path | None) -> Path | None:
    """Resolve a dir that supplies the CMake-generated ``<pineforge/version.h>``.

    ``version.h`` is generated from ``include/pineforge/version.h.in`` into a
    build tree, so a fresh source checkout's ``include/`` does not contain it.
    Resolve it generically so the syntax check does not fail on the very first
    include. Order: (1) already present on the engine include path -> nothing to
    add; (2) ``PINEFORGE_GENERATED_INCLUDE`` override; (3) any ``build*/include``
    beside the engine checkout; (4) a synthesized stub from ``version.h.in``.
    Returns a dir to add with ``-I`` (or ``None`` when already resolvable).
    """
    if engine_inc is None:
        return None
    if (engine_inc / "pineforge" / "version.h").is_file():
        return None
    candidates: list[Path] = []
    env = os.environ.get("PINEFORGE_GENERATED_INCLUDE", "")
    if env:
        candidates.append(Path(env).expanduser())
    candidates.extend(sorted(engine_inc.parent.glob("build*/include")))
    for cand in candidates:
        if (cand / "pineforge" / "version.h").is_file():
            return cand.resolve()
    template = engine_inc / "pineforge" / "version.h.in"
    if template.is_file():
        return _synthesize_version_header(engine_inc, template)
    return None


def _resolve_engine_lib() -> Path | None:
    """Resolve a built ``libpineforge.a`` for the run-the-emitted-TU tests.

    Syntax checking only needs headers; *running* an emitted translation unit
    needs the compiled runtime. ``PINEFORGE_ENGINE_LIB`` names the archive
    directly; otherwise any ``build*/lib/libpineforge.a`` beside the resolved
    engine include is accepted. Returns ``None`` when nothing is built, so the
    behavioural tests skip instead of failing on a header-only checkout.
    """
    raw = os.environ.get("PINEFORGE_ENGINE_LIB", "")
    if raw:
        p = Path(raw).expanduser()
        return p.resolve() if p.is_file() else None
    if _ENGINE_INC is None:
        return None
    for cand in sorted(_ENGINE_INC.parent.glob("build*/lib/libpineforge.a")):
        return cand.resolve()
    return None


_ENGINE_INC = _resolve_engine_include()
_EIGEN_INC = _resolve_eigen_include()
_COMPILER = _resolve_compiler()
_GENERATED_INC = _resolve_generated_include(_ENGINE_INC)
_ENGINE_LIB = _resolve_engine_lib()

# Every compile that emits code for a strategy TU passes these. The engine
# builds libpineforge with -ffp-contract=off and hands it to every CMake
# consumer (TradingView's runtime has no FMA, so each multiply-add rounds
# twice); without it AppleClang and aarch64 g++ fuse a * b + c even at -O0.
STRATEGY_FP_FLAGS = ("-ffp-contract=off",)


def have_compile_env() -> bool:
    """Cheap check used by parametrized tests to decide collection."""
    return _ENGINE_INC is not None and _EIGEN_INC is not None and _COMPILER is not None


def skip_if_no_compile_env() -> None:
    """Skip missing native inputs, or fail when they are explicitly required.

    Centralises the skip message so each fail mode reads identically. The
    body checks each env piece individually so the user knows which knob to
    set, instead of a blanket "engine missing" message.
    """
    unavailable = pytest.fail if os.environ.get("PINEFORGE_REQUIRE_NATIVE") == "1" else pytest.skip
    if _COMPILER is None:
        unavailable("CXX compiler not found on PATH (try CXX=clang++).")
    if _ENGINE_INC is None:
        unavailable(
            "PINEFORGE_ENGINE_INCLUDE not set or invalid. "
            "Point it at pineforge-engine/include (containing pineforge/engine.hpp)."
        )
    if _EIGEN_INC is None:
        unavailable(
            "Eigen3 headers not found. Set PINEFORGE_EIGEN_INCLUDE to the dir "
            "whose child is Eigen/ (or install eigen3 to a system path)."
        )


def compile_cpp(cpp_source: str, *, label: str = "snippet",
                standard: str = "c++17", extra_flags: tuple[str, ...] = (),
                engine_include: Path | None = None) -> None:
    """Run ``-fsyntax-only`` on ``cpp_source``; raise AssertionError on failure.

    This intentionally does NOT link or run anything. The single failure
    surface is "the emitted C++ is syntactically and semantically well-formed
    against the public pineforge-engine headers". That is the precise
    contract we want from the codegen and nothing more, because heavier
    semantic + ABI tests live in pineforge-backend.

    The compile flags mirror the engine's own production build (see
    ``pineforge-engine/CMakeLists.txt``): C++17, -fno-exceptions disabled
    (the runtime throws std::runtime_error from a few hot paths), warnings
    promoted to errors so a malformed emit cannot quietly succeed.
    ``extra_flags`` go on the command line before the source. ``engine_include``
    replaces the engine header tree; the original is not a fallback.
    """
    skip_if_no_compile_env()

    assert _COMPILER is not None and _ENGINE_INC is not None and _EIGEN_INC is not None
    with tempfile.NamedTemporaryFile(suffix=".cpp", delete=False, mode="w") as f:
        f.write(cpp_source)
        cpp_path = f.name

    try:
        cmd = [
            _COMPILER,
            f"-std={standard}",
            "-fsyntax-only",
            *_include_flags(isolate_headers=False, engine_include=engine_include),
        ]
        cmd += list(extra_flags)
        cmd.append(cpp_path)
        result = subprocess.run(
            cmd, capture_output=True, text=True,
        )
        if result.returncode != 0:
            # Truncate large emitted-source dumps so failure reports stay
            # readable in CI logs. The first ~80 lines of source plus the
            # first ~40 lines of compiler diagnostics is enough to localise
            # almost every regression.
            src_preview = "\n".join(cpp_source.splitlines()[:80])
            diag_preview = "\n".join(
                (result.stderr or result.stdout).splitlines()[:40]
            )
            raise AssertionError(
                f"compile-only check failed for {label} (exit={result.returncode}).\n"
                f"--- compiler diagnostics ---\n{diag_preview}\n"
                f"--- emitted C++ (first 80 lines) ---\n{src_preview}\n"
            )
    finally:
        try:
            os.unlink(cpp_path)
        except OSError:
            pass


@cache
def _packaged_host(engine: Path, generated: Path | None) -> tempfile.TemporaryDirectory:
    """Keep the complete include layout alive for this test process."""
    work = tempfile.TemporaryDirectory(prefix="pineforge_host_")
    package = pine_library._EnginePackage(
        engine, engine, generated.parent / "pine-internal" if generated else None,
    )
    pine_library._source_tree(Path(work.name), package)
    return work


def _host_include() -> Path:
    """Use the headers that own the linked Pine host."""
    assert _ENGINE_INC is not None
    if (_ENGINE_INC / "pineforge/source/pine_strategy_host.hpp").is_file():
        return _ENGINE_INC
    work = _packaged_host(_ENGINE_INC.parent, _GENERATED_INC)
    return Path(work.name) / "pine/include"


@cache
def _pine_libraries() -> tuple[Path, ...]:
    """Supply the Pine archive only when the engine no longer contains the host."""
    assert _ENGINE_INC is not None
    if _host_include() == _ENGINE_INC:
        return ()
    archive = pine_library.build(
        _ENGINE_INC.parent, generated=_GENERATED_INC, jobs=min(8, os.cpu_count() or 1),
    )
    return (archive,)


def _include_flags(*, isolate_headers: bool, engine_include: Path | None = None) -> list[str]:
    """``-I`` / ``-isystem`` flags for the engine, Eigen and version.h trees.

    ``isolate_headers`` switches to ``-isystem`` so warnings raised *inside*
    the engine headers stay out of the picture and a warning-based check only
    judges the emitted translation unit's own code.
    """
    assert _ENGINE_INC is not None and _EIGEN_INC is not None
    inc = "-isystem" if isolate_headers else "-I"
    flags = [inc, str(engine_include or _ENGINE_INC), inc, str(_EIGEN_INC)]
    if engine_include is None and (host := _host_include()) != _ENGINE_INC:
        flags += [inc, str(host)]
    if _GENERATED_INC is not None:
        flags += [inc, str(_GENERATED_INC)]
    return flags


def narrowing_diagnostics(cpp_source: str, *, label: str = "snippet") -> list[str]:
    """Every implicit floating-point -> integer conversion the emitted TU contains.

    The compiler, not a regex, is the oracle for the na->int narrowing class:
    ``-Wfloat-conversion`` fires on exactly the implicit ``double`` -> integer
    conversions that are undefined for NaN ([conv.fpint]) and that the engine's
    ``na<T>()`` contract says must read as the integer sentinel. Explicit casts
    — including codegen's own ``is_na(_pf_v) ? na<int>() : (int)_pf_v`` lowering
    — are silent, so a clean list means every narrowing went through it.

    Conversions to ``bool`` are excluded: a boolean conversion is
    ``!= 0`` (defined for NaN), a different class from the [conv.fpint] UB.

    Returns the raw diagnostic lines (empty == clean).
    """
    skip_if_no_compile_env()
    assert _COMPILER is not None
    with tempfile.NamedTemporaryFile(suffix=".cpp", delete=False, mode="w") as f:
        f.write(cpp_source)
        cpp_path = f.name
    try:
        cmd = [
            _COMPILER, "-std=c++17", "-fsyntax-only", "-Wfloat-conversion",
            *_include_flags(isolate_headers=True),
            cpp_path,
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
        out = (result.stderr or "") + (result.stdout or "")
        if result.returncode != 0:
            raise AssertionError(
                f"narrowing scan could not compile {label} (exit={result.returncode}):\n"
                + "\n".join(out.splitlines()[:40])
            )
        hits = [
            ln.replace(cpp_path, label)
            for ln in out.splitlines()
            if "-Wfloat-conversion" in ln and "to 'bool'" not in ln
        ]
        return hits
    finally:
        try:
            os.unlink(cpp_path)
        except OSError:
            pass


def have_engine_lib() -> bool:
    """True when a built ``libpineforge.a`` is available to link against."""
    return _ENGINE_LIB is not None


def skip_if_no_engine_lib() -> None:
    skip_if_no_compile_env()
    if _ENGINE_LIB is None:
        unavailable = pytest.fail if os.environ.get("PINEFORGE_REQUIRE_NATIVE") == "1" else pytest.skip
        unavailable(
            "No built libpineforge.a. Set PINEFORGE_ENGINE_LIB to the archive "
            "(or configure a build*/lib/ beside the engine checkout) to run the "
            "emitted translation unit."
        )


def historical_security_lookahead_projection_setup(
    enabled: bool | None, *, strategy_var: str = "strategy"
) -> tuple[str, str]:
    """Return ``(helper_decls, setup_stmt)`` for a C++ driver before ``run()``.

    ``helper_decls`` is empty; ``setup_stmt`` holds the C++ statement placed
    before ``strategy_var.run(...)``. When ``enabled`` is ``False``,
    ``setup_stmt`` sets ``"historical_security_lookahead_projection"`` to
    ``0.0`` via ``strategy_var.set_syminfo_metadata(...)``, so the engine
    evaluates in-progress (provisional) requested bars in addition to
    completed buckets. When ``enabled`` is ``None``, ``setup_stmt`` is empty
    and the engine uses its default final-bucket historical projection. Any
    other value raises ``ValueError``.
    """
    if enabled is False:
        return (
            "",
            f'{strategy_var}.set_syminfo_metadata("historical_security_lookahead_projection", 0.0);\n',
        )
    if enabled is None:
        return ("", "")
    raise ValueError(f"unsupported historical_security_lookahead_projection={enabled!r}")


def run_emitted_tu(cpp_source: str, driver_main: str, *, opt: str,
                   label: str = "snippet", engine_include: Path | None = None) -> str:
    """Compile the emitted TU together with ``driver_main`` at ``opt`` and run it.

    The generated source is included verbatim — this exercises the translation
    unit codegen actually ships, not a hand-extracted fragment — and the
    binary is linked against the real engine runtime. ``opt`` is a single
    optimisation flag (``-O0`` … ``-O3``): the na->int narrowing class resolves
    differently per optimisation level, so a behavioural check is only
    meaningful when it pins more than one.

    Returns the program's stdout.
    """
    skip_if_no_engine_lib()
    assert _COMPILER is not None and _ENGINE_LIB is not None
    tmpdir = tempfile.mkdtemp(prefix="pineforge_tu_")
    try:
        gen = Path(tmpdir) / "generated.cpp"
        gen.write_text(cpp_source)
        drv = Path(tmpdir) / "driver.cpp"
        drv.write_text('#include "generated.cpp"\n' + driver_main)
        exe = Path(tmpdir) / "driver"
        cmd = [
            _COMPILER, "-std=c++17", opt, *STRATEGY_FP_FLAGS,
            *_include_flags(isolate_headers=True, engine_include=engine_include),
            "-I", tmpdir, str(drv), *_pine_libraries(), str(_ENGINE_LIB), "-o", str(exe),
        ]
        build = subprocess.run(cmd, capture_output=True, text=True)
        if build.returncode != 0:
            raise AssertionError(
                f"could not build {label} at {opt} (exit={build.returncode}):\n"
                + "\n".join((build.stderr or build.stdout).splitlines()[:40])
            )
        run = subprocess.run([str(exe)], capture_output=True, text=True)
        if run.returncode != 0:
            raise AssertionError(
                f"{label} at {opt} exited {run.returncode}:\n{run.stdout}\n{run.stderr}"
            )
        return run.stdout
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
