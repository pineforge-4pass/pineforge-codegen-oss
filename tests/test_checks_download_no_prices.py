"""No check of this repository downloads prices.

Read are the files below ``.github``, every file of code that one of them names and every one that
such a file names in turn. Each web address and each other repository in them, also one whose
action or workflow is used, has to stand in KNOWN, with what it is: this test can't read what lies
there, such as a script that a step fetches and starts. None of these files, and no test, may hold
the address of a source of prices or a program that loads from one. A symbol such as
BINANCE:ETHUSDT.P is no address. Pages aren't read: they may tell people what to load on their own
computers.

The file needs nothing else of the repository. Another one can take it with a list of its own.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]

KNOWN = {
    "https://github.com/pineforge-4pass/": "the project's own repositories",
    "https://github.com/$REPO/": "this repository",
    "https://github.com/rhysd/actionlint/releases/": "the linter of the workflows",
    "https://registry.npmjs.org": "where the package goes",
    "https://storage.googleapis.com/cloud-sql-connectors/": "the way to our own database",
    "https://tunaxis.com": "our own site, in a text",
    "https://git-lfs.github.com/spec/": "the first line of a Git LFS pointer",
    "https://www.tradingview.com/pine-script-docs/": "a page that a comment names",
    "pineforge-4pass/pineforge-engine": "the engine that the checks build and run on made-up bars",
    "${{ github.repository ": "this repository",
    "${{ vars.WORKFLOW_REPO": "our own baseline, for its promotion",
    "actions/": "GitHub's own steps",
    "google-github-actions/": "Google's steps for its cloud",
    "pypa/gh-action-pypi-publish@": "the step that publishes the package",
}

ADDRESS = re.compile(
    r"(?i)(?<![\w-])(?:"
    r"binance\.(?:com|vision|us|info|cloud)|bnbstatic\.com|okx\.com|okex\.com|bybit\.com|bytick\.com"
    r"|coinbase\.com|kraken\.com|kucoin\.com|bitget\.com|gate\.(?:io|com)|gateio\.ws|mexc\.com"
    r"|htx\.com|huobi\.(?:com|pro)|bitfinex\.com|bitstamp\.net|gemini\.com|crypto\.com|deribit\.com"
    r"|bitmex\.com|phemex\.com|bingx\.com|hyperliquid\.xyz|dydx\.(?:exchange|trade)|upbit\.com"
    r"|bithumb\.com)(?![\w-])")
LOADER = re.compile(
    r"(?i)(?<![\w-])(?:"
    r"ccxt|ccxtpro|cryptofeed|python-binance|binance-connector|binance-futures-connector|pybit"
    r"|python-okx|coinbase-advanced-py|krakenex|python-kucoin"
    r"|fetch_prices(?:\.py)?"  # the script of pineforge-data for people's own computers
    r")(?![\w-])")
PLACE = re.compile(r"(?i)\b(?:(?:https?|wss?|ftp|ssh|git)://|git@)[^\s\"'`<>()\\]+"
                   r"|(?<=gh repo clone )[\w.$-]+/[\w.$-]+")
REPOSITORY = re.compile(  # in a workflow or an action, on a line of its own or in {braces}
    r"""(?i)(?:^|[{,])\s*(?:-\s+)?["']?(?:repository|uses)["']?\s*:\s*["']?([^\s"'#,{}][^"'#,}\n]*)""")
SCRIPT = re.compile(r"(?i)https?://(?:raw|gist)\.github[\w.]*/[^\s\"'`<>()\\]+")  # all that a test may not name
HERE = re.compile(r"(?i)\./|\w+://(?:localhost|127\.0\.0\.1|\[::1\])\b")  # an action or a server of our own

CODE = {".yml", ".yaml", ".py", ".sh", ".bash", ".js", ".cjs", ".mjs", ".ts", ".mts", ".tsx",
        ".toml", ".cmake", ".mk", ".ps1", ".rs", ".go"}
NAMES = ("Dockerfile", "Makefile", "package.json", "CMakeLists.txt")
OUTSIDE = {".git", ".venv", "venv", "node_modules", "build", "dist", "target", "__pycache__"}
WORD = re.compile(r"[\w.@+-]+(?:/[\w.@+-]+)*")


def _code(root: Path) -> dict[str, Path]:
    found = {}
    for path in root.rglob("*"):
        name = path.relative_to(root)
        if (path.suffix in CODE or path.name.startswith(NAMES)) and not OUTSIDE & set(name.parts):
            if path.is_file() and path != Path(__file__).resolve():
                found[name.as_posix()] = path
    return found


def started(root: Path, code: dict[str, Path]) -> dict[str, str]:
    """The text of each file below .github and of each one that the checks start by its name."""
    read: dict[str, str] = {}
    waiting = [name for name in code if name.startswith(".github/") or name == "package.json"]
    while waiting:
        name = waiting.pop()
        if name in read:
            continue
        read[name] = text = code[name].read_text(encoding="utf-8", errors="replace")
        here = name.rpartition("/")[0]
        for word in set(WORD.findall(text)):
            # "candidate/scripts/x.py" is scripts/x.py; "$here/x.py" and "x.py" lie beside.
            parts = word.split("/")
            ends = ["/".join(parts[i:]) for i in range(len(parts))]
            waiting += {end for end in (*ends, *(f"{here}/{end}" for end in ends)) if end in code}
    return read


def ways_out(root: Path) -> list[str]:
    """Each line that leads to a source of prices or to a place that nobody has looked at."""
    code = _code(root)
    texts = started(root, code)
    for name, path in code.items():
        if name.startswith(("tests/", "test/")) and name not in texts:
            texts[name] = path.read_text(encoding="utf-8", errors="replace")
    found = []
    for name, text in sorted(texts.items()):
        # A test holds many addresses that it only compares.
        kinds = [SCRIPT] if name.startswith(("tests/", "test/")) else [PLACE]
        if name.endswith((".yml", ".yaml")):
            kinds.append(REPOSITORY)
        for number, line in enumerate(text.splitlines(), 1):
            unknown = [place for kind in kinds for place in kind.findall(line)
                       if not HERE.match(place) and not place.startswith(tuple(KNOWN))]
            if unknown or ADDRESS.search(line) or LOADER.search(line):
                found.append(f"{name}:{number}: {line.strip()[:160]}")
    return found


def test_no_check_downloads_prices():
    read = started(ROOT, _code(ROOT))
    assert any(name.startswith(".github/workflows/") for name in read), "no workflow was read"
    assert ways_out(ROOT) == []


def _repository(folder: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
    return folder


CHECK = ".github/workflows/check.yml"
START = "jobs:\n  check:\n    steps:\n      - run: "


@pytest.mark.parametrize("files, place", [
    # The step that the native check once had, and the same one under names that nobody knows.
    pytest.param({CHECK: START + (
        "|\n          curl --output prices/fetch_prices.py \"$ADDRESS\"\n"
        "          python3 -I prices/fetch_prices.py prices/data one_minute.csv\n")},
        f"{CHECK}:5", id="a loader"),
    pytest.param({CHECK: START + (
        "|\n          curl --output bars.py \\\n"
        "            \"https://raw.githubusercontent.com/some/where/$COMMIT/scripts/bars.py\"\n"
        "          python3 -I bars.py one_minute.csv\n")},
        f"{CHECK}:6", id="a script of another repository"),
    pytest.param({CHECK: "jobs:\n  check:\n    steps:\n      - uses: actions/checkout@v7\n"
                         "        with:\n          repository: some/where\n"},
                 f"{CHECK}:6", id="another repository"),
    pytest.param({CHECK: "jobs: {}\n", ".github/actions/engine/action.yml":
                  "runs:\n  steps:\n    - uses: actions/checkout@v7\n      with:\n"
                  "            repository: \"some/where\"\n"},
                 ".github/actions/engine/action.yml:5", id="another repository in an action"),
    pytest.param({CHECK: "jobs:\n  check:\n    steps:\n      - uses: actions/checkout@v7\n"
                         "        with: {path: engine, repository: some/where}\n"},
                 f"{CHECK}:5", id="another repository in braces"),
    pytest.param({CHECK: "jobs:\n  check:\n    steps:\n      - uses: some/where@v1\n"},
                 f"{CHECK}:4", id="an action of another repository"),
    pytest.param({CHECK: "jobs:\n  check:\n    uses: 'some/where/.github/workflows/bars.yml@main'\n"},
                 f"{CHECK}:3", id="a workflow of another repository"),
    pytest.param({CHECK: START + "git clone git@github.com:some/where.git\n"},
                 f"{CHECK}:4", id="another repository by ssh"),
    pytest.param({CHECK: START + "gh repo clone some/where bars\n"},
                 f"{CHECK}:4", id="another repository by gh"),
    pytest.param({CHECK: START + "curl https://data.binance.vision/data/futures/klines.zip\n"},
                 f"{CHECK}:4", id="an address in a step"),
    pytest.param({CHECK: START + "pip install 'ccxt>=4'\n"},
                 f"{CHECK}:4", id="a library in a step"),
    pytest.param({CHECK: "jobs: {}\n", ".github/actions/prices/action.yml":
                  "runs:\n  steps:\n    - run: curl https://www.okx.com/api/v5/market/candles\n"},
                 ".github/actions/prices/action.yml:3", id="an address in an action"),
    pytest.param({CHECK: START + "python3 -I candidate/scripts/bars.py\n",
                  "scripts/bars.py": 'HOST = "api.bybit.com"\n'},
                 "scripts/bars.py:1", id="an address in a script that a step starts"),
    pytest.param({CHECK: START + "bash ./scripts/all.sh\n",
                  "scripts/all.sh": 'python3 "$here/bars.py"\n',
                  "scripts/bars.py": 'HOST = "api.exchange.coinbase.com"\n'},
                 "scripts/bars.py:1", id="an address in a script that a script starts"),
    pytest.param({CHECK: START + "pytest\n",
                  "tests/test_bars.py": 'STREAM = "wss://stream.binance.com:9443/ws"\n'},
                 "tests/test_bars.py:1", id="an address in a test"),
    pytest.param({CHECK: START + "pytest\n",
                  "tests/_bars.py": 'BARS = "https://raw.githubusercontent.com/some/where/main/bars.py"\n'},
                 "tests/_bars.py:1", id="a script of another repository in a test"),
])
def test_a_planted_line_is_found(tmp_path, files, place):
    found = ways_out(_repository(tmp_path, files))
    assert found and found[0].startswith(place + ": "), found


def test_what_loads_no_prices_stays_quiet(tmp_path):
    assert ways_out(_repository(tmp_path, {
        CHECK: "permissions: {contents: read, statuses: write}\n" + START
               + "python3 scripts/made.py https://github.com/$REPO/pull/1  # docs/prices.md\n"
                 "      - uses: actions/checkout@v7\n"
                 "  native:\n    uses: ./.github/workflows/native.yml\n",
        "scripts/made.py": 'SYMBOLS = ["BINANCE:ETHUSDT.P", "BYBIT:SOLUSDT.P", "okx", "gate.compare"]\n'
                           'URL = "http://127.0.0.1:8080/"\n',
        "docs/prices.md": "On your own computer: https://data.binance.vision\n",
        "tests/test_words.py": '"""https://www.tradingview.com/pine-script-docs/"""\n',
        "tools/by_hand.py": 'URL = "https://api.kraken.com"\n',
    })) == []
