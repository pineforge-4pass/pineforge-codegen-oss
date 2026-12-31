"""The ``//@version=N`` directive is found where TradingView finds it.

``fixtures/popfix_tv/directive_spellings.json`` spells it in 46 ways, each in
the same strategy with v6-only syntax, and says which version is read: 6, 5 or
none. (TradingView's own answers are kept privately, and one row below compares
them.) The directive is the FIRST line that
holds nothing but ``//``, ``@version``, ``=`` and ASCII digits, with optional
spaces, tabs or form feeds before ``//``, between ``//`` and ``@version``,
around ``=`` and at the end; TradingView ends a line at ``\\r\\n``, ``\\r`` or
``\\n``:

* version 6: ``// @version=6``, ``//    @version=6``, ``//<tab>@version=6``,
  ``// <tab>@version=6``, ``//@version = 6`` / ``= 6`` / `` =6``, a space,
  tab or form feed before ``//``, ``06``, trailing spaces, a form feed after
  ``//``, around ``=`` or at the end, a ``\\r\\n`` line end, ``\\r`` and a
  space after it, ``// header\\r`` before it, and the line anywhere in the
  script: after other comments, after the ``strategy()`` call, mid-script,
  last, and inside a multiline string (TradingView reads the lines, not the
  tokens);
* no directive: ``@Version`` / ``@VERSION``, ``//@ version``, ``///@version``,
  trailing text or a trailing ``// note``, the directive after code or after
  other comment text on the same line (so inside a one-line string literal), and
  ``//\\r@version``;
* no version in it: a no-break space after ``//`` or at the end, an ideographic
  space after ``//``, a trailing vertical tab, the Arabic-Indic digit six
  (U+0666), ``6.0``, ``6;`` and ``//@version\\r=\\r6``;
* ``//@version=5`` followed by ``//@version=6`` is v5: the first wins.

The lexer rejects a form feed outside a comment or string. A form feed
before ``//`` therefore selects v6 but then raises "Unexpected character".
Code/comment CRLF and CR line endings are normalized to LF before lexing.

The directive must occupy a whole line. The v6 spellings such as
``// @version=6`` must produce the same C++ as ``//@version=6``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from pineforge_codegen import render_diagnostic, transpile
from pineforge_codegen.dialects import source_version
from pineforge_codegen.errors import CompileError, Level, SourceLocation
from tests._private_fixtures import private_fixture


FIXTURE = Path(__file__).parent / "fixtures" / "popfix_tv" / "directive_spellings.json"
PROBES = json.loads(FIXTURE.read_text())
# The t* and u* probes read timeframe.main_period (v6 only) to tell v5 from v6.
CANONICAL = {"s": "s01-canonical", "t": "t07-main-period-canonical",
             "u": "t07-main-period-canonical"}
# v6 on TradingView; PineForge reads the directive and its lexer refuses the
# script, before and after the directive rule changed.
LEXER_REFUSES = {"u17-formfeed-before-slashes": r"Unexpected character: '\\x0c'"}


# TradingView's Pine Script User Manual, "To Pine Script version 6",
# Introduction: the editor converts v5 directly and v3 and v4 in steps.
_MENU = (
    "Open the script in TradingView's Pine Editor. "
    'In the "Manage script" menu (three dots), '
)
_DIRECT = _MENU + 'choose "Convert code to v6".'
_STEPS = _MENU + 'convert to v5 one version at a time, then choose "Convert code to v6".'
# TradingView's migration guide overview says automatic conversion starts at v3:
# https://www.tradingview.com/pine-script-docs/migration-guides/overview/
_MANUAL = (
    "TradingView's editor converts scripts from version 3 on, so bring this script "
    "to version 3 by hand first. Then open it in TradingView's Pine Editor. "
    'In the "Manage script" menu (three dots), convert to v5 one version at a time, '
    'then choose "Convert code to v6".'
)
# Without a directive it can also be a v6 script that lost its first line.
_MISSING = (
    "If this script is written for version 6, add //@version=6 as its first line. "
    "If it is older: " + _MANUAL
)
_ORDER = 'strategy("Order")\nx = close > open\nstrategy.entry("L", strategy.long, when = x)\n'


@pytest.mark.parametrize("version,body,code,hint", [
    # Pine v6 removed the boolean overload of nz().
    pytest.param(5, 'strategy("Flag")\nplot(nz(close > open) ? 1 : 0)\n',
                 "PF-E2102", _DIRECT, id="v5-bool-nz"),
    pytest.param(4, 'study("Line")\nplot(close)\n', "PF-E2103", _STEPS, id="v4-study"),
    pytest.param(3, _ORDER, "PF-E2103", _STEPS, id="v3-when"),
    # v1 and v2 now have their own advice; a missing directive still means v1.
    pytest.param(2, 'strategy("Sum")\nx = (1 + )\n', "PF-E2109", _MANUAL, id="v2-parse"),
    pytest.param(1, 'strategy("Name")\nx = @\n', "PF-E2109", _MANUAL, id="v1-lex"),
    pytest.param(None, _ORDER, "PF-E2104", _MISSING, id="missing-when"),
])
def test_version_precedes_body_diagnostics(version, body, code, hint):
    directive = "" if version is None else f"//@version={version}\n"
    with pytest.raises(CompileError) as caught:
        transpile(directive + body, filename="version.pine")
    diagnostic, = caught.value.diagnostics
    assert diagnostic.level == Level.ERROR
    assert diagnostic.location == SourceLocation("version.pine", 1, 1, 1)
    assert diagnostic.code == code
    assert diagnostic.args == ({} if version is None else {"version": version})
    # TradingView treats a missing version directive as Pine v1.
    if version is None:
        assert diagnostic.message == (
            "This script has no version directive, so TradingView reads it as v1. "
            "PineForge supports Pine Script v6 only."
        )
    else:
        assert diagnostic.message == (
            f"PineForge supports Pine Script v6 only (found //@version={version})."
        )
    assert diagnostic.hint == hint
    assert render_diagnostic(code, diagnostic.args) == (diagnostic.message, hint)


def _source(probe: dict) -> str:
    # Every probe titles itself after its name; one title makes the C++ comparable.
    return probe["source"].replace(f'PF vdir {probe["name"]}', "PF vdir")


def _program(probe: dict) -> str:
    # Order call sites carry their source line and column (``(line << 32) |
    # col``); a directive line above them moves those, not the program.
    return re.sub(r"\b\d+ULL\b", "<site>", transpile(_source(probe)))


def _body(probe: dict) -> list[str]:
    """The probe's lines other than directive-looking and comment-only ones."""
    return [line for line in _source(probe).split("\n")
            if "@version" not in line and not line.strip().startswith("//")]


def _by_name(name: str) -> dict:
    return next(probe for probe in PROBES if probe["name"] == name)


def test_fixture_covers_every_version():
    versions = [probe["version"] for probe in PROBES]
    assert len(PROBES) == 46
    assert versions.count(6) == 26
    assert versions.count(5) == 1
    assert versions.count(None) == 19


def test_tradingview_reads_the_same_versions():
    theirs = json.loads(private_fixture("popfix_tv/version_directive_spellings.json").read_text(encoding="utf-8"))
    version = {"v6": 6, "v5": 5, "not a directive": None, "invalid version": None}
    assert PROBES == [
        {"name": probe["name"], "source": probe["source"],
         "version": version[probe["tradingview"]["verdict"]]} for probe in theirs]


@pytest.mark.parametrize("probe", PROBES, ids=[probe["name"] for probe in PROBES])
def test_pineforge_reads_the_directive_as_tradingview_does(probe):
    version = probe["version"]
    if probe["name"] in LEXER_REFUSES:
        assert version == 6
        assert source_version(_source(probe)) == 6
        with pytest.raises(CompileError, match=LEXER_REFUSES[probe["name"]]):
            transpile(_source(probe))
    elif version == 6:
        canonical = _by_name(CANONICAL[probe["name"][0]])
        if _body(probe) == _body(canonical):
            assert _program(probe) == _program(canonical)
        else:  # t08 adds the multiline string holding its directive line
            assert "strategy_entry(" in transpile(_source(probe))
    elif version == 5:
        with pytest.raises(CompileError, match=r"found //@version=5"):
            transpile(_source(probe))
    elif "\r" in _source(probe):
        # Neither spelling supplies a version directive. TradingView reads
        # both as v1, even if the next line is malformed.
        source = _source(probe)
        lf = source.replace("\r\n", "\n").replace("\r", "\n")
        assert source_version(source) is None
        with pytest.raises(CompileError) as expected:
            transpile(lf)
        with pytest.raises(CompileError) as actual:
            transpile(source)
        diagnostic, = actual.value.diagnostics
        assert diagnostic.code == "PF-E2104"
        assert actual.value.diagnostics == expected.value.diagnostics
    else:
        # TradingView defaults to v1 without a complete directive line.
        with pytest.raises(CompileError, match="no version directive"):
            transpile(_source(probe))


CANONICAL_BODY = _source(_by_name("t07-main-period-canonical")).split("\n", 1)[1]


@pytest.mark.parametrize("before, after", [
    ("", "\r"),                      # a \r\n line end
    ("", "\r \t"),                   # blanks on TradingView's next line
    ("", "\r// note"),               # a comment there
    ("", '\rstrategy.close("L")'),   # code on TradingView's next line
    ("// header\r", ""),             # the directive on TradingView's second line
    ('note = """\r', '\r"""'),       # inside a multiline string
])
def test_a_carriage_return_ends_the_directive_line(before, after):
    source = before + "//@version=6" + after + "\n" + CANONICAL_BODY
    assert source_version(source) == 6
    assert "strategy_entry(" in transpile(source)
