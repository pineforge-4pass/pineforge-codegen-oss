"""scripts/dump-tables.py writes tables.json for the npm package; the package's own test puts a stub in its place."""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_dump_tables_runs_on_this_converter() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "dump-tables.py")],
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    tables = json.loads(result.stdout)
    assert tables["CODEGEN_VERSION"] == (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    assert tables["SECURITY_CURRENT_SYMBOL_NAMES"] == ["syminfo.ticker", "syminfo.tickerid"]
