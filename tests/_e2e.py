"""Shared harness of the end-to-end tests: every case is driven from outside,
through the interfaces a client uses.

1. transpile: the ``transpile_json`` contract of the web client's Pyodide glue
   (``gate/glue.py`` is its canonical copy), run as a subprocess. Its JSON
   carries the C++, the diagnostics the app shows, and the input manifest
   the app builds its override form from.
2. compile: the emitted TU as a strategy shared library linked against the
   built engine runtime (the engine's ``corpus/CMakeLists.txt`` recipe).
3. run: the engine's ``scripts/run_strategy.py`` C-ABI harness over the
   corpus's real ETH-USDT 1m feed, resampled to the 15m chart feed by the
   engine's own ``derive_corpus_feeds`` resampler into a temp dir (never
   into the engine checkout). Input overrides travel through
   ``inputs.json`` -> ``strategy_set_input``, keyed by the manifest title;
   per-bar values come back through ``--trace-json`` (``@pf-trace``), and
   the run's stderr -- where the engine writes ``log.*`` lines -- is kept.

Needs PINEFORGE_ENGINE_INCLUDE (+ Eigen) and a built runtime
(PINEFORGE_ENGINE_LIB), with the engine checkout's ``scripts/`` and corpus
feed beside the include dir. ``skip_unless_e2e_env`` skips cleanly otherwise,
like every compile test.
"""

from __future__ import annotations

import concurrent.futures
import csv
import hashlib
import importlib.util
import io
import json
import math
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

import pytest

from tests import _compile as compile_env
from tests._legacy_cpp import without_order_forms


REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Interfaces
# ---------------------------------------------------------------------------

def engine_root() -> Path | None:
    inc = compile_env._ENGINE_INC
    return inc.parent if inc is not None else None


def skip_unless_e2e_env() -> Path:
    compile_env.skip_if_no_engine_lib()
    root = engine_root()
    assert root is not None
    if not (root / "scripts" / "run_strategy.py").is_file():
        pytest.skip(f"engine checkout {root} has no scripts/run_strategy.py")
    feed = root / "corpus" / "data" / "ohlcv_ETH-USDT-USDT_1m.csv"
    if not feed.is_file() or feed.stat().st_size < 1_000_000:
        pytest.skip(f"corpus 1m feed missing or an unsmudged LFS pointer: {feed}")
    return root


def derive_chart_feed(engine_root: Path, out: Path) -> Path:
    """The corpus's 15m chart feed, via the engine's own resampler."""
    scripts = str(engine_root / "scripts")
    spec = importlib.util.spec_from_file_location(
        "_pf_derive_corpus_feeds", engine_root / "scripts" / "derive_corpus_feeds.py")
    mod = importlib.util.module_from_spec(spec)
    # The resampler imports sibling modules of the engine's scripts directory
    # (newer engines import parity_paths), so that directory must be importable
    # while it loads; the path entry is removed again afterwards.
    sys.path.insert(0, scripts)
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(scripts)
    with mod.SOURCE_1M.open() as fh:
        next(fh)
        buckets = mod._resample_15m(fh)
    out.write_text("\n".join([mod.HEADER, *map(mod._format_bucket, buckets)]) + "\n")
    return out


# The quantity step TradingView declares for the corpus feed's symbol. A test
# that holds the engine's trades to a recording of that symbol hands it to the
# run as the symbol's own syminfo fact (syminfo_metadata["qty_step"]).
CORPUS_QTY_STEP = 0.0001


_GLUE_MAIN = (
    "import sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "import glue\n"
    "sys.stdout.write(glue.transpile_json(open(sys.argv[2], encoding='utf-8').read()))\n"
)


def transpile_json(pine: Path, root: Path = REPO_ROOT,
                   extra_env: dict[str, str] | None = None, *,
                   order_forms: bool = False) -> dict:
    """``transpile_json`` of the glue and codegen under ``root`` (this checkout
    by default, or a ``reference_codegen`` tree), with ``extra_env`` (e.g. the
    library environment ``pine_libraries`` reads) in its environment.

    An earlier tree also lists the script's order forms in its confirmed-bar
    receipt; the list is taken out of its C++ unless ``order_forms`` asks for it."""
    env = dict(os.environ, PYTHONPATH=str(root), **(extra_env or {}))
    proc = subprocess.run(
        [sys.executable, "-c", _GLUE_MAIN, str(root / "gate"), str(pine)],
        capture_output=True, text=True, env=env, cwd=root)
    if proc.returncode != 0:
        raise RuntimeError(f"transpile_json crashed on {pine}:\n{proc.stderr}")
    result = json.loads(proc.stdout)
    if root != REPO_ROOT and not order_forms and result.get("cpp"):
        result["cpp"] = without_order_forms(result["cpp"])
    return result


_REFERENCE_TREES: dict[str, Path | None] = {}


def reference_codegen(commit: str) -> Path | None:
    """This repository's ``pineforge_codegen`` and ``gate`` as of ``commit``
    (``git archive``), extracted once per session, to transpile a script the
    way that commit did; None when git or the commit is unavailable."""
    if commit not in _REFERENCE_TREES:
        tree = None
        proc = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "archive", "--format=tar", commit,
             "pineforge_codegen", "gate"], capture_output=True)
        if proc.returncode == 0:
            tree = Path(tempfile.mkdtemp(prefix=f"pf-codegen-{commit[:12]}-"))
            with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as tar:
                if hasattr(tarfile, "data_filter"):
                    tar.extractall(tree, filter="data")
                else:
                    tar.extractall(tree)
        _REFERENCE_TREES[commit] = tree
    return _REFERENCE_TREES[commit]


@cache
def reference_engine() -> Path:
    """Pre-settings source host for the frozen session, history and sizing probes.

    Provision engine v1.0.0 once, including its own build/ and scripts/. This
    host has the 2400 session-clock correction and the original config defaults;
    its runner uses the legacy setters. The corpus feed can be shared.
    """
    tag = "v1.0.0"
    raw = os.environ.get("PINEFORGE_REFERENCE_ENGINE")
    if not raw:
        raise RuntimeError(f"NEEDS PINEFORGE_REFERENCE_ENGINE: built engine {tag} checkout")
    root = Path(raw).resolve()
    rev, pinned = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "HEAD", f"refs/tags/{tag}^{{commit}}"],
        text=True).splitlines()
    if rev != pinned:
        raise RuntimeError(f"reference engine HEAD {rev}, expected {tag} ({pinned})")
    for name in ("scripts/run_strategy.py", "include/pineforge/source/pine_strategy_host.hpp",
                 "build/include/pineforge/version.h", "build/lib/libpineforge.a"):
        path = root / name
        if not path.is_file() or not path.stat().st_size:
            raise RuntimeError(f"NEEDS engine {tag}: missing or empty {path}")
    # CMake substitutes its checkout SHA into version.h (some builds use a
    # short SHA). A current or synthesized version header is not a reference build.
    header = (root / "build/include/pineforge/version.h").read_text()
    if not any(rev.startswith(sha) for sha in re.findall(r"\b[0-9a-f]{7,40}\b", header)):
        raise RuntimeError(f"reference build/include/pineforge/version.h does not identify {rev}")
    return root


def build_strategy_library(cpp: str, workdir: Path, *,
                           extra_flags: tuple[str, ...] = (),
                           reference_host: Path | None = None) -> None:
    (workdir / "generated.cpp").write_text(cpp)
    if reference_host is None:
        lib = str(compile_env._ENGINE_LIB)
        includes = compile_env._include_flags(isolate_headers=True)
    else:
        lib = str(reference_host / "build/lib/libpineforge.a")
        includes = ["-isystem", str(reference_host / "include"),
                    "-isystem", str(reference_host / "build/include"),
                    "-isystem", str(compile_env._EIGEN_INC)]
    if sys.platform == "darwin":
        link = [f"-Wl,-force_load,{lib}"]
    else:
        link = ["-Wl,--whole-archive", lib, "-Wl,--no-whole-archive"]
    cmd = [compile_env._COMPILER, "-std=c++17", "-O2", *compile_env.STRATEGY_FP_FLAGS,
           *extra_flags,
           "-fPIC", "-shared", *includes,
           str(workdir / "generated.cpp"), *link, "-o", str(workdir / "strategy.so")]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"compile failed in {workdir}:\n"
                           + "\n".join(proc.stderr.splitlines()[:40]))


def _runner_input_params(params: dict) -> dict:
    """Use ABI boolean text for scalar inputs, preserving JSON metadata.

    The engine runner forwards inputs with str(value).encode(), which gives
    Python booleans the spellings "True"/"False". Nested runtime settings
    are consumed as JSON and must keep their boolean types.
    """
    return {
        key: ("true" if value else "false") if isinstance(value, bool) else value
        for key, value in params.items()
    }


def run_strategy(engine_root: Path, workdir: Path, feed: Path,
                 overrides: dict | None, tag: str, trace: bool = False
                 ) -> tuple[bytes, list[dict] | None, str]:
    """The run's ``engine_trades.csv`` bytes, its trace records when
    ``trace`` asks for them, and its stderr."""
    out = workdir / f"engine_trades_{tag}.csv"
    cmd = [sys.executable, str(engine_root / "scripts" / "run_strategy.py"),
           str(workdir), "--ohlcv", str(feed), "--no-trim-output", "-o", str(out)]
    if overrides is not None:
        inputs = workdir / f"inputs_{tag}.json"
        inputs.write_text(json.dumps(_runner_input_params(overrides)))
        cmd += ["--inputs-json", str(inputs)]
    trace_path = workdir / f"trace_{tag}.json"
    if trace:
        cmd += ["--trace-json", str(trace_path)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"run_strategy failed in {workdir}:\n{proc.stdout}\n{proc.stderr}")
    records = json.loads(trace_path.read_text())["trace"] if trace else None
    return out.read_bytes(), records, proc.stderr


_RUN_STRATEGY_MODULES: dict[Path, object] = {}


def closed_trades(engine_root: Path, workdir: Path, feed: Path,
                  params: dict | None = None, **run_kwargs) -> list[dict]:
    """The built strategy's closed trades from the engine runner's own report
    (``run_strategy.Strategy.run``), under the input overrides ``params``
    (keyed by title) when given, and ``run_kwargs`` (``syminfo_metadata``,
    an auxiliary lower-timeframe feed, the chart's timeframes).
    ``engine_trades.csv`` carries no order ids or comments; each report
    trade carries ``entry_id``, ``exit_id`` and ``exit_comment`` beside its
    times (Unix ms), prices and ``qty``."""
    module = _RUN_STRATEGY_MODULES.get(engine_root)
    if module is None:
        scripts = engine_root / "scripts"
        if str(scripts) not in sys.path:
            sys.path.insert(0, str(scripts))
        spec = importlib.util.spec_from_file_location(
            "_pf_run_strategy", scripts / "run_strategy.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _RUN_STRATEGY_MODULES[engine_root] = module
    return module.Strategy(workdir / "strategy.so").run(
        feed, _runner_input_params(params) if params is not None else None,
        **run_kwargs)["trades"]


def trade_count(trades_csv: bytes) -> int:
    rows = csv.DictReader(trades_csv.decode().splitlines())
    return len({row["Trade #"] for row in rows})


def digest(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def summary(blob: bytes) -> str:
    return f"{trade_count(blob)} trades sha256 {digest(blob)[:16]}"


# ---------------------------------------------------------------------------
# Execution: a test module collects every build its selected tests need,
# transpiles, compiles and runs them in parallel once per session, and each
# test then judges its own case.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Build:
    """One strategy source and the input overrides it runs under. Every build
    runs at its defaults; ``overrides`` adds a second run under them.
    ``codegen`` transpiles it with another codegen tree (``reference_codegen``)."""
    source: str
    overrides: dict | None = None
    trace: bool = False
    codegen: Path | None = None
    # (name, value) pairs added to the transpile's environment.
    env: tuple[tuple[str, str], ...] = ()


@dataclass
class Outcome:
    build: Build
    transpiled: dict | None = field(default=None, repr=False)
    error: str | None = None
    trades: dict[str, bytes] = field(default_factory=dict, repr=False)
    traces: dict[str, list[dict]] = field(default_factory=dict, repr=False)
    logs: dict[str, str] = field(default_factory=dict, repr=False)


def execute(engine_root: Path, feed: Path, workdir: Path, build: Build) -> Outcome:
    outcome = Outcome(build=build)
    workdir.mkdir(parents=True, exist_ok=True)
    pine = workdir / "strategy.pine"
    pine.write_text(build.source, encoding="utf-8")
    try:
        outcome.transpiled = transpile_json(pine, build.codegen or REPO_ROOT,
                                            dict(build.env))
        if not outcome.transpiled.get("ok"):
            outcome.error = "transpile_json refused it:\n" + json.dumps(
                outcome.transpiled.get("diagnostics"), indent=1, ensure_ascii=False)
            return outcome
        build_strategy_library(outcome.transpiled["cpp"], workdir)
        runs = [("default", None)]
        if build.overrides is not None:
            runs.append(("override", build.overrides))
        for tag, overrides in runs:
            trades, records, stderr = run_strategy(engine_root, workdir, feed, overrides,
                                                   tag, build.trace)
            outcome.trades[tag] = trades
            outcome.logs[tag] = stderr
            if records is not None:
                outcome.traces[tag] = records
    except Exception as exc:  # recorded and asserted by the case's own test
        outcome.error = str(exc)
    return outcome


def execute_all(engine_root: Path, feed: Path, base: Path,
                builds: dict[str, Build]) -> dict[str, Outcome]:
    """Run every build, keyed by its workdir below ``base``."""
    workers = max(2, min(8, (os.cpu_count() or 4) // 2))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = {key: pool.submit(execute, engine_root, feed, base / key, b)
                for key, b in builds.items()}
        return {key: job.result() for key, job in jobs.items()}


def ok(outcomes: dict[str, Outcome], key: str) -> Outcome:
    """The outcome of ``key``; fails the calling test when it did not run."""
    outcome = outcomes[key]
    if outcome.error is not None:
        pytest.fail(f"[{key}] {outcome.error}\n--- source ---\n{outcome.build.source}",
                    pytrace=False)
    return outcome


# The line the engine runner prints on stderr when a run stops with one of the
# engine's own failure codes (scripts/run_strategy.py).
RUN_FAILURE_CODE = re.compile(r"^run failure code: ([a-z][a-z0-9_]*)$", re.MULTILINE)


def assert_run_stopped_with(outcomes: dict[str, Outcome], key: str, code: str,
                            message: str) -> None:
    """The run of ``key`` stopped with the engine's failure ``code`` and its
    ``message``.

    A run that crashes prints no ``run failure code`` line, so the code tells
    a stopped run from a crashed one. The error text embeds the job's work
    directory, so a substring check on free text (``"-11" not in error``)
    fails whenever a job id contains ``-11`` and says nothing about a crash."""
    error = outcomes[key].error
    assert error is not None, f"[{key}] the run did not stop"
    assert message in error, f"[{key}] {message!r} is not in the error:\n{error}"
    assert RUN_FAILURE_CODE.findall(error) == [code], (
        f"[{key}] expected exactly the failure code {code!r}:\n{error}")


def chart_feed_head(engine_root: Path, base: Path, bars: int) -> Path:
    """The first ``bars`` bars of the corpus 15m chart feed, under ``base``."""
    full_feed = derive_chart_feed(engine_root, base / "full_chart.csv")
    feed = base / "chart.csv"
    with full_feed.open() as inp, feed.open("w") as out:
        for _, line in zip(range(bars + 1), inp):
            out.write(line)
    return feed


def assert_same_runs(subject: Outcome, reference: Outcome) -> str:
    """Fail unless ``subject`` traces bar for bar and trades byte for byte
    like ``reference`` in every run (defaults and overrides); returns a
    summary of the subject's runs."""
    for tag in subject.trades:
        if subject.traces:
            compared, mismatched, first = per_bar_mismatches(
                subject.traces[tag], reference.traces[tag], ("shape", "reference"))
            assert compared > 0, f"[{tag}] no trace records"
            assert mismatched == 0, f"[{tag}] {first}"
        assert subject.trades[tag] == reference.trades[tag], (
            f"[{tag}] shape {summary(subject.trades[tag])}, "
            f"reference {summary(reference.trades[tag])}")
    return "; ".join(f"{tag} {summary(blob)}" for tag, blob in subject.trades.items())


def same(a: float, b: float) -> bool:
    return (math.isnan(a) and math.isnan(b)) or a == b


def per_bar_mismatches(subject: list[dict], reference: list[dict],
                       labels: tuple[str, str] = ("subject", "reference")
                       ) -> tuple[int, int, str | None]:
    """``(bars compared, mismatching bars, first mismatch)`` over the traced
    series both runs share, matched by trace name and bar."""
    by_name: dict[str, list[dict]] = {}
    for rec in reference:
        by_name.setdefault(rec["name"], []).append(rec)
    compared = mismatched = 0
    first = None
    positions: dict[str, int] = {}
    for rec in subject:
        name = rec["name"]
        i = positions.get(name, 0)
        positions[name] = i + 1
        refs = by_name.get(name, [])
        ref = refs[i] if i < len(refs) else None
        compared += 1
        if (ref is None or ref["timestamp"] != rec["timestamp"]
                or not same(rec["value"], ref["value"])):
            mismatched += 1
            if first is None:
                first = (f"{name} at bar {rec['bar_index']} (ts {rec['timestamp']}): "
                         f"{labels[0]} {rec['value']!r} vs {labels[1]} "
                         f"{None if ref is None else ref['value']!r}")
    if sum(len(v) for v in by_name.values()) != compared:
        mismatched += 1
        first = first or "the two runs traced different numbers of bars"
    return compared, mismatched, first
