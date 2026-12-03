#!/usr/bin/env python3
"""One VERSION value, every release channel's spelling (run by the release workflows).

VERSION holds semver: X.Y.Z or X.Y.Z-{alpha,beta,rc}.N, the subset with exactly
one PEP 440 spelling. From 1.0.0-rc.1 it derives:

  pypi          1.0.0rc1      what hatchling builds from VERSION and PyPI serves
  npm           1.0.0-rc.1    @pineforge/codegen-pyodide's version
  npm_dist_tag  next          `latest` for a stable release only
  git_tag       v1.0.0-rc.1   also the GitHub release, marked prerelease
  prerelease    true

  next --current CUR --bump {patch,minor,major} [--override VERSION]
  channels VERSION
  changelog check PATH VERSION
  changelog write PATH VERSION --date YYYY-MM-DD

print key=value lines for $GITHUB_OUTPUT; errors go to stderr and exit 1.
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional

_VERSION_RE = re.compile(
    r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-(alpha|beta|rc)\.(0|[1-9][0-9]*))?"
)
_PEP440_PRE = {"alpha": "a", "beta": "b", "rc": "rc"}
_PRE_RANK = {"alpha": 0, "beta": 1, "rc": 2}


def _parse(version: str):
    m = _VERSION_RE.fullmatch(version) if isinstance(version, str) else None
    if not m:
        raise ValueError(f"rejected version {version!r}: VERSION takes X.Y.Z or "
                         "X.Y.Z-{alpha,beta,rc}.N (for example 1.0.0-rc.1)")
    major, minor, patch, pre, num = m.groups()
    return int(major), int(minor), int(patch), pre, num


def _key(version: str) -> tuple:
    """Semver precedence: a release outranks every prerelease of its X.Y.Z."""
    major, minor, patch, pre, num = _parse(version)
    tail = (1, 0, 0) if pre is None else (0, _PRE_RANK[pre], int(num))
    return (major, minor, patch) + tail


def channels(version: str) -> Dict[str, str]:
    major, minor, patch, pre, num = _parse(version)
    core = f"{major}.{minor}.{patch}"
    return {
        "version": version,
        "pypi": core if pre is None else f"{core}{_PEP440_PRE[pre]}{num}",
        "npm": version,
        "npm_dist_tag": "latest" if pre is None else "next",
        "git_tag": f"v{version}",
        "prerelease": "false" if pre is None else "true",
    }


def next_version(current: str, bump: str, override: str) -> str:
    if override:
        new = override[1:] if override.startswith("v") else override
        major, _, _, pre, _ = _parse(new)
        if pre is not None and major == 0:
            raise ValueError(f"refusing prerelease {new}: the hub pairs prereleases only "
                             "from 1.0.0 on (the first is 1.0.0-rc.1)")
        # PyPI uploads are permanent: never publish at or below the current VERSION.
        if _key(new) <= _key(current):
            raise ValueError(f"override {new} is not above VERSION {current}")
        return new
    major, minor, patch, pre, _ = _parse(current)
    if pre is not None:
        raise ValueError(f"VERSION {current} is a prerelease: set override to its release "
                         f"({major}.{minor}.{patch}) or to the next prerelease")
    if bump == "patch":
        return f"{major}.{minor}.{patch + 1}"
    if bump == "minor":
        return f"{major}.{minor + 1}.0"
    if bump == "major":
        return f"{major + 1}.0.0"
    raise ValueError(f"bad bump {bump!r}")


def _date_changelog(path: Path, version: str, release_date: Optional[str]) -> None:
    _parse(version)
    bare = "## Unreleased"
    versioned = f"{bare} ({version})"
    expected = f"{bare!r} or {versioned!r}"
    dated_prefix = f"## {version} — ".encode("utf-8")
    lines = path.read_bytes().splitlines(keepends=True)
    for first, line in enumerate(lines):
        if re.match(r"## (?:Unreleased|\d)", line.decode("utf-8", errors="replace")):
            break
    else:
        raise ValueError(f"{path}: missing release heading; expected {expected}")
    heading = lines[first].rstrip(b"\r\n")
    if heading not in (bare.encode("utf-8"), versioned.encode("utf-8")):
        found = heading.decode("utf-8", errors="backslashreplace")
        raise ValueError(f"{path}:{first + 1}: expected first release heading {expected}, found {found!r}")
    for number, line in enumerate(lines[first + 1:], start=first + 2):
        if line.startswith(b"## Unreleased"):
            reason = "extra Unreleased heading"
        elif line.startswith(dated_prefix):
            reason = "release heading already exists"
        else:
            continue
        found = line.rstrip(b"\r\n").decode("utf-8", errors="backslashreplace")
        raise ValueError(f"{path}:{number}: {reason}: {found!r}")
    if release_date is not None:
        try:
            canonical_date = date.fromisoformat(release_date).isoformat()
        except ValueError:
            canonical_date = None
        if release_date != canonical_date:
            raise ValueError(f"{path}: expected a date in YYYY-MM-DD format, found {release_date!r}")
        ending = lines[first][len(heading):]
        released = dated_prefix + release_date.encode("ascii") + ending
        lines[first] = bare.encode("utf-8") + (ending or b"\n") * 2 + released
        path.write_bytes(b"".join(lines))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_next = sub.add_parser("next")
    p_next.add_argument("--current", required=True)
    p_next.add_argument("--bump", required=True)
    p_next.add_argument("--override", default="")
    p_channels = sub.add_parser("channels")
    p_channels.add_argument("version")
    p_changelog = sub.add_parser("changelog")
    p_changelog.add_argument("mode", choices=("check", "write"))
    p_changelog.add_argument("path", type=Path)
    p_changelog.add_argument("version")
    p_changelog.add_argument("--date")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "changelog":
            if args.mode == "write" and args.date is None:
                raise ValueError("changelog write requires --date YYYY-MM-DD")
            if args.mode == "check" and args.date is not None:
                raise ValueError("--date is only used with changelog write")
            _date_changelog(args.path, args.version, args.date)
            return 0
        if args.cmd == "next":
            new = next_version(args.current.strip(), args.bump, args.override.strip())
            out = {"cur": args.current.strip(), "new": new, **channels(new)}
            note = f"Release {out['cur']} -> {new}"
        else:
            out = channels(args.version)
            note = f"{args.version}: {out['pypi']} on PyPI, npm dist-tag {out['npm_dist_tag']}"
    except (OSError, ValueError) as err:
        print(f"::error::{err}", file=sys.stderr)
        return 1
    for key, value in out.items():
        print(f"{key}={value}")
    print(note, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
