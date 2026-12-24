from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.diagnostic_codes import classify, render_diagnostic
from pineforge_codegen.errors import CompileError, SourceLocation
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests._pine_libraries import Layout, library_sources


PRELUDE = '//@version=6\nstrategy("T")\n'
# Other publishers and imports with a resolver reason keep this guidance.
HINT = (
    "Libraries are supported only when the library source is supplied: "
    "remove the import, or paste the library code into the script."
)


@pytest.mark.parametrize(
    ("message", "args", "legacy_code", "hinted_code"),
    [
        (
            # The path-only refusal keeps its old code unless the hint is present.
            "Import is not supported: 'user/lib/1'",
            {"import_path": "user/lib/1"},
            "PF-E2018",
            "PF-E2040",
        ),
        (
            # A resolver reason stays a separate argument in both code variants.
            "Import is not supported: 'user/lib/1 as x': library source was not supplied",
            {"import_path": "user/lib/1 as x", "reason": "library source was not supplied"},
            "PF-E2019",
            "PF-E2041",
        ),
    ],
)
def test_import_hint_uses_new_codes_and_keeps_legacy_rendering(
    message: str, args: dict, legacy_code: str, hinted_code: str
):
    assert classify("error", message) == (legacy_code, args)
    assert render_diagnostic(legacy_code, args) == (message, None)
    assert classify("error", message, HINT) == (hinted_code, args)
    assert render_diagnostic(hinted_code, args) == (message, HINT)


@pytest.mark.parametrize(
    ("spelling", "body", "library_name", "prefix"),
    [
        ("TradingView/ta/7", "x = ta.dema(close, 5)\n", "ta", "ta"),
        ("TradingView/ta/7 as lib", "x = lib.dema(close, 5)\n", "ta", "lib"),
        # A type of the library, under the name that the script gives it.
        ("TradingView/ZigZag/7 as zz", "zz.Settings s = na\n", "ZigZag", "zz"),
        ("TradingView/RelativeValue/2", "", "RelativeValue", "RelativeValue"),
    ],
)
@pytest.mark.parametrize("check_support", [True, False])
def test_tradingview_import_names_the_library_and_the_prefix_to_remove(
    spelling, body, library_name, prefix, check_support
):
    source = PRELUDE + f"import {spelling}\n" + body
    with pytest.raises(CompileError) as caught:
        transpile(source, filename="library.pine", check_support=check_support)

    # The import keyword spans columns 1 through 6 after the two-line prelude.
    location = SourceLocation("library.pine", 3, 1, 7)
    diagnostic, = [d for d in caught.value.diagnostics if d.location == location]
    # The path names the published library; the alias changes only how it is called.
    message = (
        f"This script uses TradingView's own library '{library_name}' ({spelling}), "
        "which PineForge does not include yet."
    )
    hint = (
        "Open the library's page on TradingView and copy the functions and types that "
        "your script uses, and whatever those use themselves, into the script without "
        "the word export. Then delete the import line and write the copied names "
        f"without '{prefix}.' in front."
    )
    assert diagnostic.message == message
    assert diagnostic.hint == hint
    assert diagnostic.code == "PF-E2108"
    assert diagnostic.args == {
        "library_name": library_name, "import_path": spelling, "prefix": prefix,
    }
    assert render_diagnostic(diagnostic.code, diagnostic.args) == (message, hint)


@pytest.mark.parametrize(
    ("line", "body", "message"),
    [
        (
            "import user/lib/1",
            "",
            # Existing refusal text for a path without an alias.
            "Import is not supported: 'user/lib/1'",
        ),
        (
            "import user/lib/1 as x",
            "",
            # Existing refusal text preserves the written alias.
            "Import is not supported: 'user/lib/1 as x'",
        ),
        (
            "import someone/Logger/1 as log",
            'log.print("x")\n',
            # Existing refusal text preserves a built-in alias; only the library has log.print.
            "Import is not supported: 'someone/Logger/1 as log'",
        ),
        (
            "import tradingview/RelativeValue/2",
            "",
            # Publisher names are case sensitive.
            "Import is not supported: 'tradingview/RelativeValue/2'",
        ),
    ],
)
@pytest.mark.parametrize("check_support", [True, False])
def test_unresolved_imports_keep_message_and_add_hint(
    line: str, body: str, message: str, check_support: bool
):
    source = PRELUDE + line + "\n" + body
    with pytest.raises(CompileError) as caught:
        transpile(source, check_support=check_support)

    (diagnostic,) = [
        item for item in caught.value.diagnostics if item.message == message
    ]
    assert diagnostic.message == message
    assert diagnostic.hint == HINT
    # The same message with a hint has a distinct, newly pinned identity.
    assert diagnostic.code == "PF-E2040"
    # The import is the third source line and starts at column 1.
    assert (diagnostic.location.line, diagnostic.location.col) == (3, 1)


@pytest.mark.parametrize("spelling", ["pftest/Signals/1 as S", "TradingView/ta/7 as lib"])
@pytest.mark.parametrize("check_support", [True, False])
def test_configured_but_unpinned_import_keeps_reason_and_hint(
    tmp_path, monkeypatch, spelling: str, check_support: bool
):
    source = PRELUDE + f"import {spelling}\n"
    layout = Layout(tmp_path)
    digest = layout.add_library("pftest/Signals/1")
    layout.add_probe(
        "neighbour",
        b'//@version=6\nstrategy("N")\n',
        {"pftest/Signals/1": digest},
    )
    for key, value in layout.env.items():
        monkeypatch.setenv(key, value)

    # The missing manifest takes precedence even for TradingView's own libraries.
    reason = "no requests manifest under $PINEFORGE_REQUESTS_ROOT pins this script's source"
    expected = f"Import is not supported: '{spelling}': {reason}"
    with pytest.raises(CompileError) as caught:
        transpile(source, check_support=check_support)

    (diagnostic,) = [
        item for item in caught.value.diagnostics if item.message == expected
    ]
    assert diagnostic.message == expected
    assert diagnostic.hint == HINT
    # A resolver reason selects the hinted template with two arguments.
    assert diagnostic.code == "PF-E2041"
    assert diagnostic.args == {"import_path": spelling, "reason": reason}
    # The import is the third source line and starts at column 1.
    assert (diagnostic.location.line, diagnostic.location.col) == (3, 1)


def test_resolved_library_import_is_still_accepted():
    source = (
        PRELUDE
        + "import pftest/Signals/1 as S\n"
        + "x = S.scaled(close)\n"
        + "plot(x)\n"
    )
    # scaled reaches Base.twice through Signals, so both sources are required.
    transpile(source, libraries=library_sources("pftest/Signals/1", "pftest/Base/1"))


@pytest.mark.parametrize("line, body", [
    ("import TradingView/ta/7 as ta", "x = ta.sma(close, 2)\nplot(x)\n"),
    ("import TradingView/ta/7", "x = ta.ema(close, 5)\n"),
])
@pytest.mark.parametrize("check_support", [True, False])
def test_builtin_namespace_noop_import_is_still_accepted(line, body, check_support):
    # Calling only built-ins needs no library, with or without the support check.
    transpile(PRELUDE + line + "\n" + body, check_support=check_support)


def test_analyzer_import_visitor_keeps_the_hint():
    source = PRELUDE + "import user/lib/1 as x\n"
    ast = Parser(Lexer(source).tokenize(), source=source).parse()

    with pytest.raises(CompileError) as caught:
        Analyzer(ast).analyze()

    (diagnostic,) = caught.value.diagnostics
    # The analyzer path sees the same source line and the same literal message.
    assert diagnostic.message == "Import is not supported: 'user/lib/1 as x'"
    assert diagnostic.hint == HINT
    # Direct analysis classifies the same hinted template as the support check.
    assert diagnostic.code == "PF-E2040"
    assert (diagnostic.location.line, diagnostic.location.col) == (3, 1)
