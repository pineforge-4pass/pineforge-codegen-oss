"""Set up the shared builds with local checkouts and small tar archives."""

import os
from pathlib import Path
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/ci_pytest.py"
HOURLY = "tests/fixtures/binance_btcusdt_1h_2024_jan_feb.csv"


def write(path, data=b"fixture"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def prepare(root, fault=None):
    native = root / ".native"
    staging = root / "archives"
    write(root / HOURLY, b"" if fault == "hourly" else b"timestamp,open,high,low,close,volume\n")
    for name in ("engine", "reference-engine"):
        checkout = native / name
        write(checkout / "scripts/run_strategy.py")
        write(checkout / "include/pineforge/engine.hpp")
        write(checkout / "include/pineforge/source/pine_strategy_host.hpp")
        subprocess.run(["git", "init", "-q", checkout], check=True)
        subprocess.run(
            ["git", "-C", checkout, "-c", "user.name=fixture", "-c", "user.email=test@example.invalid",
             "commit", "-q", "--allow-empty", "-m", name], check=True,
        )
        head = subprocess.check_output(["git", "-C", checkout, "rev-parse", "HEAD"])
        build = staging / name / "build"
        write(build / "commit", b"0" * 40 + b"\n" if fault == name else head)
        write(build / "include/pineforge/version.h")
        if not (fault == "library" and name == "reference-engine"):
            write(build / "lib/libpineforge.a")
        if name == "engine":
            if fault != "eigen":
                write(build / "_deps/eigen-src/Eigen/Dense")
            corpus = staging / name / "corpus"
            if fault != "corpus":
                write(corpus / "validation/example/strategy.pine")
            # The replay helper accepts the public feed starting at one million bytes.
            feed = b"version https://git-lfs.github.com/spec/v1\n" if fault == "pointer" else b"x" * 1_000_000
            write(corpus / "data/ohlcv_ETH-USDT-USDT_1m.csv", feed)
        subprocess.run(
            ["tar", "--zstd", "-cf", native / f"{name}.tar.zst", name], cwd=staging, check=True,
        )

    env_file = root / "github-env"
    env_file.write_text("EARLIER=value\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-I", SCRIPT, "engine-env"], cwd=root,
        env={**os.environ, "GITHUB_ENV": str(env_file)}, capture_output=True, text=True,
    )
    return result, env_file.read_text(encoding="utf-8").splitlines()


def test_engine_env_appends_the_shared_inputs(tmp_path):
    result, lines = prepare(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    native = tmp_path / ".native"
    engine = native / "engine"
    # These are the paths consumed by _compile, _e2e and the corpus readers.
    assert lines[0] == "EARLIER=value"
    assert sorted(lines[1:]) == sorted([
        f"PINEFORGE_ENGINE_INCLUDE={engine}/include",
        f"PINEFORGE_GENERATED_INCLUDE={engine}/build/include",
        f"PINEFORGE_ENGINE_LIB={engine}/build/lib/libpineforge.a",
        f"PINEFORGE_EIGEN_INCLUDE={engine}/build/_deps/eigen-src",
        f"PINEFORGE_ENGINE_CORPUS={engine}/corpus",
        f"PINEFORGE_REFERENCE_ENGINE={native}/reference-engine",
        # The series timeframe replays read the hourly fixture from this checkout.
        f"PINEFORGE_BTCUSDT_1H_FEED={tmp_path / HOURLY}",
    ])


@pytest.mark.parametrize("fault, words", [
    ("engine", "engine archive " + "0" * 40 + ", checkout "),
    ("reference-engine", "reference-engine archive " + "0" * 40 + ", checkout "),
    ("library", "reference-engine/build/lib/libpineforge.a"),
    ("pointer", "LFS pointer"),
    ("eigen", "Eigen/Dense"),
    ("corpus", "strategy.pine"),
    ("hourly", HOURLY),
])
def test_engine_env_rejects_incomplete_builds_before_export(tmp_path, fault, words):
    result, lines = prepare(tmp_path, fault)
    assert result.returncode == 1
    assert any(line.startswith("::error::") and words in line for line in result.stdout.splitlines()), (
        result.stdout + result.stderr
    )
    assert lines == ["EARLIER=value"]
