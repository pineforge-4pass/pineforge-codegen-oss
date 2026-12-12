"""The public contract names the commands installed by the Python package."""

import re
import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_public_contract_names_installed_commands():
    with (ROOT / "pyproject.toml").open("rb") as stream:
        commands = tomllib.load(stream)["project"]["scripts"]
    assert commands, "NOT COMPARED: expected at least one installed command, found none"
    contract = (ROOT / "docs" / "PUBLIC_CONTRACT.md").read_text(encoding="utf-8")
    missing = sorted(
        command for command in commands
        if not re.search(rf"(?<![\w-]){re.escape(command)}(?![\w-])", contract)
    )
    assert not missing, f"installed commands missing from the public contract: {missing}"
