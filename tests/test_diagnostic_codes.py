"""Stable diagnostic codes: the catalog, its pin, and every emitted diagnostic.

Every diagnostic carries a ``code`` and named ``args``; the catalog
(``pineforge_codegen/diagnostics_catalog.json``) gives each code its severity,
English ICU MessageFormat templates and a one-line explanation, and the
rendered templates are the diagnostic's ``message`` and ``hint`` byte for
byte. ``tests/fixtures/diagnostic_codes_pin.json`` pins what each code means:
a code is never removed or repurposed, and a new code needs a catalog entry
(``scripts/gen_diagnostics_catalog.py --write`` adds both).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from pineforge_codegen import diagnostics_catalog, transpile, transpile_full
from pineforge_codegen.diagnostic_codes import (
    UNCATALOGUED, classify, escape_literal, parse_template, render, render_diagnostic,
)
from pineforge_codegen.errors import CompileError, Diagnostic, Level, Phase, SourceLocation
from tests._own_lines import no_own_lines
from tests._private_fixtures import private_fixture
from tests.test_host_member_names import PRIVATE_STRATEGIES

ROOT = Path(__file__).resolve().parent.parent
PIN = ROOT / "tests" / "fixtures" / "diagnostic_codes_pin.json"
FIXTURES = ROOT / "tests" / "fixtures"
KINDS = {"identifier", "type", "keyword", "number", "vocab", "text"}
CATALOG = diagnostics_catalog()["codes"]
RECORDED_REQUEST_HINT = (
    "PineForge replays the values TradingView returned on the chart's own bars "
    "(chart_open_ms,value). If the recording has no value for a bar, "
    "the request returns na for that bar."
)


def _placeholders(template: str | None) -> set[str]:
    if template is None:
        return set()
    return {part[0] for part in parse_template(template) if isinstance(part, tuple)}


def pin_digest(entry: dict) -> str:
    """What a code means: its severity, templates and argument names."""
    meaning = json.dumps([entry["severity"], entry["message"], entry.get("hint"),
                          sorted(entry.get("args", {}))], ensure_ascii=False)
    return hashlib.sha256(meaning.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# The catalog
# ---------------------------------------------------------------------------

def test_catalog_entries_are_well_formed():
    assert diagnostics_catalog()["schema"] == "pineforge-diagnostics-catalog/v1"
    for code, entry in CATALOG.items():
        assert re.fullmatch(r"PF-[EW][0-9]{4}", code), code
        # Stable historical W identities also carry notes, so the letter fixes
        # only error versus nonfatal; warning versus note is the declared
        # severity, never read off the W (the pin and the explicit migration
        # delta keep it).
        assert entry["severity"] in {"error", "warning", "note"}, code
        assert (entry["severity"] == "error") == (code[3] == "E"), code
        assert entry["area"], code
        explanation = entry["explanation"]
        assert explanation and "\n" not in explanation and len(explanation) <= 300, code
        names = _placeholders(entry["message"]) | _placeholders(entry.get("hint"))
        assert names == set(entry["args"]), code
        for name, spec in entry["args"].items():
            assert spec["kind"] in KINDS, (code, name)
            if spec["kind"] == "vocab":
                assert spec["values"] and all(isinstance(v, str) for v in spec["values"]), (code, name)
            else:
                assert "values" not in spec, (code, name)
        if entry["severity"] == "error":
            assert "visual_only" not in entry, code
        else:  # whoever shows the warnings goes by it, so none comes without
            assert type(entry.get("visual_only")) is bool, code


def test_catalog_codes_are_pinned():
    """Removing or repurposing a code fails; a new code must be pinned too."""
    # Expectation corrected for #556: the meaning pin includes PF-W2013.
    # Expectation corrected for #560: the meaning pin includes PF-E5100.
    # Expectation corrected for #561: the meaning pin includes PF-E5101.
    # Expectation corrected for #517: the meaning pin includes PF-E5102.
    pinned = json.loads(PIN.read_text(encoding="utf-8"))["codes"]
    # The migration-specific order diagnostic must not repurpose this identity.
    assert pinned["PF-E2027"] == (
        "97d497fb95ae41955206393a4e2ef7b816710f3c10480b93180d6c312459517a"
    )
    assert render(CATALOG["PF-W1544"]["hint"], {}) == RECORDED_REQUEST_HINT
    removed = sorted(set(pinned) - set(CATALOG))
    assert not removed, f"codes are never removed: {removed}"
    repurposed = sorted(c for c in pinned if pin_digest(CATALOG[c]) != pinned[c])
    assert not repurposed, (
        f"a changed meaning needs a new code, the old one kept: {repurposed}")
    unpinned = sorted(set(CATALOG) - set(pinned))
    assert not unpinned, (
        f"new codes {unpinned} are not pinned: run scripts/gen_diagnostics_catalog.py --write")


def test_catalog_api_returns_a_copy():
    first = diagnostics_catalog()
    first["codes"].clear()
    assert diagnostics_catalog()["codes"] == CATALOG


def test_mincontract_warning_explains_symbol_metadata():
    args = {"member": "mincontract"}
    message = (
        'syminfo.mincontract is na unless the run declares a value for '
        '"mincontract" in its symbol metadata.'
    )
    assert render_diagnostic("PF-W1520", args) == (message, None)

    source = '//@version=6\nstrategy("Minimum contract")\nplot(syminfo.mincontract)\n'
    [warning] = [d for d in transpile_full(source)["diagnostics"] if d.code == "PF-W1520"]
    assert (warning.level, warning.args, warning.message) == (Level.WARNING, args, message)


def test_catalog_tells_the_calls_that_only_draw_or_alert():
    """The container gives these one line together, by the call that each message begins with."""
    for code, entry in CATALOG.items():
        if entry.get("visual_only"):
            assert re.match(r"[\w.{}]+\(\.\.\.\) ", entry["message"]), code

    def found(lines):
        source = '//@version=6\nstrategy("Warnings")\n' + lines
        return {d.code: CATALOG[d.code]["visual_only"] for d in transpile_full(source)["diagnostics"]}
    assert found('plot(close)\nalert("up")\n') == {"PF-W1508": True}
    assert found('held = syminfo.root == "ES"\n')["PF-W1520"] is False
    assert found('day = request.security(syminfo.ticker, "D", close)\n')["PF-W2020"] is False


# A function keeps the history of what it declares, of its parameters and of the
# script variables it reads. A function of a request without lines of its own
# keeps none (pineforge_codegen/codegen/requested_run.py).
COLLECTION_HISTORY_CASES = {
    "PF-E6067": (
        "f(float v) =>\n    m = matrix.new<float>(1, 1, v)\n    (m[1]).rows()\n"
        'r = request.security(syminfo.tickerid, "60", f(close))\n',
        {"label": "m[1]", "kind": "matrix"}),
    "PF-E6068": (
        "f(matrix<float> x) => matrix.rows(x[1])\n"
        "m = matrix.new<float>(1, 1, close)\n"
        'r = request.security(syminfo.tickerid, "60", f(m))\n',
        {"label": "x[1]", "kind": "matrix"}),
    "PF-E6069": (
        "m = matrix.new<float>(1, 1, close)\nf() => (m[1]).rows()\n"
        'r = request.security(syminfo.tickerid, "60", f())\n',
        {"label": "m[1]", "kind": "matrix"}),
    "PF-E6072": (
        "f(float v) =>\n    var a = array.from(v)\n    (a[1]).size()\n"
        'r = request.security(syminfo.tickerid, "60", f(close))\n',
        {"label": "a[1]", "kind": "array"}),
    "PF-E6073": (
        "f(array<float> x) => array.get(x[1], 0)\na = array.from(close)\n"
        'r = request.security(syminfo.tickerid, "60", f(a))\n',
        {"label": "x[1]", "kind": "array"}),
    "PF-E6074": (
        "a = array.from(close)\nf() => (a[1]).size()\n"
        'r = request.security(syminfo.tickerid, "60", f())\n',
        {"label": "a[1]", "kind": "array"}),
    # expectation corrected: PF-W5010, a warning that the size is the present array's ->
    # refused, because the array of the bar before can have another size.
    "PF-E6073 size": (
        "method f(float v, array<float> x) => array.size(x[1]) + v\n"
        'a = array.from(close)\nr = request.security(syminfo.tickerid, "60", close.f(a))\n',
        {"label": "x[1]", "kind": "array"}),
    # Each of these read an element of the present array, with a warning.
    "PF-E6062 na": (
        "a = array.from(close)\n"
        'r = request.security(syminfo.tickerid, "60", na(a[1]) ? 0.0 : 1.0)\n',
        {"label": "a[1]"}),
    "PF-E6062 text": (
        "a = array.from(close)\n"
        'r = request.security(syminfo.tickerid, "60", str.length(str.tostring(a[1])))\n',
        {"label": "a[1]"}),
    "PF-E6062 choice": (
        "a = array.from(close)\nb = array.from(open)\n"
        'r = request.security(syminfo.tickerid, "60",'
        " na((close > open ? a : b)[1]) ? 0.0 : 1.0)\n",
        {"label": "(...)[1]"}),
}


@pytest.mark.parametrize("case", COLLECTION_HISTORY_CASES)
def test_collection_history_catalog_messages_do_not_expose_fixture_paths(case):
    code = case.split()[0]
    body, args = COLLECTION_HISTORY_CASES[case]
    source = ('//@version=6\nstrategy("Collection history")\n' + body
              + 'if r > 0\n    strategy.entry("L", strategy.long)\n')
    with no_own_lines(), pytest.raises(CompileError) as refused:
        transpile(source)
    diagnostics = refused.value.diagnostics

    matches = [d for d in diagnostics if d.code == code]
    assert matches, [(d.code, d.message) for d in diagnostics]
    for diagnostic in matches:
        assert diagnostic.args == args
        assert (diagnostic.message, diagnostic.hint) == render_diagnostic(code, args)
        for fragment in ("fixtures/", "array_history_tv", "ahist_fn"):
            assert fragment not in diagnostic.message


def test_support_checker_warnings_twin_its_errors():
    """A warning and a refusal of the support checker with one text have one
    number: PF-W1nnn (nnn < 500) is PF-E1nnn's text as a warning."""
    for code, entry in CATALOG.items():
        if code.startswith("PF-E1"):
            twin = CATALOG["PF-W" + code[4:]]
            assert (twin["message"], twin.get("hint")) == (entry["message"], entry.get("hint"))
            assert twin["severity"] == "warning"


def test_every_spelled_template_has_a_code():
    """A diagnostic text the source spells needs a catalog entry. The
    generator's check runs in its own process: it parses the whole package,
    and loaded here its trees stayed in the worker for the rest of the suite."""
    check = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "gen_diagnostics_catalog.py")],
        capture_output=True, text=True, check=False)
    assert check.returncode == 0, (
        "templates without a code (run scripts/gen_diagnostics_catalog.py --write):\n"
        + check.stdout + check.stderr)


# ---------------------------------------------------------------------------
# Rendering and classification
# ---------------------------------------------------------------------------

def test_icu_quoting():
    assert render("it''s '{'x'}' {a}", {"a": "b"}) == "it's {x} b"
    assert render("'{0}' and ''{name}''", {"name": "len"}) == "{0} and 'len'"
    assert render("a lone ' stays", {}) == "a lone ' stays"
    for text in ("{0,number,#}", "it's", "'{'", "''", "a}b{c"):
        assert render(escape_literal(text), {}) == text
    assert render("{n} bars", {"n": 1234}) == "1234 bars"


def test_classify_reads_arguments_raw():
    code, args = classify("error", "Undefined variable: 'rsiLen'")
    assert CATALOG[code]["message"] == "Undefined variable: ''{name}''"
    assert args == {"name": "rsiLen"}
    assert render_diagnostic(code, args) == ("Undefined variable: 'rsiLen'", None)


@pytest.mark.parametrize("message, expected_code, expected_args", [
    (
        "Cannot call 'timeframe.change' with an argument of type int for string parameter 'timeframe'.",
        "PF-E2095",
        {"function_name": "timeframe.change", "name": "timeframe",
         "argument_type": "int", "parameter_type": "string"},
    ),
    (
        "Cannot call 'chooseFrame' with an argument of type float for string parameter 'candidate'.",
        "PF-E2095",
        {"function_name": "chooseFrame", "name": "candidate",
         "argument_type": "float", "parameter_type": "string"},
    ),
    (
        "Cannot call 'strategy.risk.allow_entry_in' with a series argument for simple parameter 'value'.",
        "PF-E2080",
        {"function_name": "strategy.risk.allow_entry_in", "name": "value",
         "argument_qualifier": "series", "parameter_qualifier": "simple"},
    ),
    (
        "Cannot call 'keep' with a input argument for const parameter 'amount'.",
        "PF-E2080",
        {"function_name": "keep", "name": "amount",
         "argument_qualifier": "input", "parameter_qualifier": "const"},
    ),
    (
        "matrix<array<int>>: nested collection element types not supported in v1.",
        "PF-E1004",
        {"element_type": "array<int>"},
    ),
])
def test_catalog_argument_kinds_disambiguate_matching_templates(
    message, expected_code, expected_args,
):
    assert classify("error", message) == (expected_code, expected_args)
    assert render_diagnostic(expected_code, expected_args) == (message, None)


def test_uncatalogued_text_keeps_a_code():
    diagnostic = Diagnostic(Level.ERROR, Phase.ANALYZER,
                            SourceLocation("t.pine", 1, 1, 1), "boom")
    assert diagnostic.code == UNCATALOGUED["error"]
    assert diagnostic.args == {"message": "boom"}


@pytest.mark.parametrize("source, source_sha256, line", [
    pytest.param(
        '//@version=6\n'
        'strategy("Series selected lookahead boundary", initial_capital=100000000, currency=currency.NONE, pyramiding=0, process_orders_on_close=true)\n'
        'selectedMode = close > open ? barmerge.lookahead_on : barmerge.lookahead_off\n'
        'requestedValue = request.security(syminfo.tickerid, "D", close[1], lookahead=selectedMode)\n'
        'plot(requestedValue, "Requested")\n'
        '\n'
        'captureValue = requestedValue\n'
        'if strategy.position_size != 0\n'
        '    strategy.close("V")\n'
        'if not na(captureValue) and captureValue > 0 and (na(captureValue[1]) or captureValue != captureValue[1])\n'
        '    strategy.entry("V", strategy.long, qty=captureValue)\n',
        "4ce4c3d034ef4f8fb8bd64c23fbe1e4a5e131b5288cf100f5280c8b3451e87bc",
        4, id="series"),
    pytest.param(
        '//@version=6\n'
        'strategy("Mutable selected lookahead boundary", initial_capital=100000000, currency=currency.NONE, pyramiding=0, process_orders_on_close=true)\n'
        'var chooseOn = false\n'
        'chooseOn := not chooseOn\n'
        'selectedMode = chooseOn ? barmerge.lookahead_on : barmerge.lookahead_off\n'
        'requestedValue = request.security(syminfo.tickerid, "D", close[1], lookahead=selectedMode)\n'
        'plot(requestedValue, "Requested")\n'
        '\n'
        'captureValue = requestedValue\n'
        'if strategy.position_size != 0\n'
        '    strategy.close("V")\n'
        'if not na(captureValue) and captureValue > 0 and (na(captureValue[1]) or captureValue != captureValue[1])\n'
        '    strategy.entry("V", strategy.long, qty=captureValue)\n',
        "78bdd0a75819dc94ab627c31a7bd044a4f2ac81810710b24270a3708b01c9b2b",
        6, id="mutable"),
])
def test_lookahead_refusals_have_catalog_code_and_location(source, source_sha256, line):
    assert hashlib.sha256(source.encode("utf-8")).hexdigest() == source_sha256
    with pytest.raises(CompileError) as refused:
        transpile(source, filename="lookahead.pine")
    errors = [d for d in refused.value.diagnostics if d.level == Level.ERROR]
    assert len(errors) == 1
    diagnostic = errors[0]
    assert diagnostic.code == "PF-E1085"
    assert diagnostic.level == Level.ERROR
    assert diagnostic.message == (
        "request.security lookahead must be barmerge.lookahead_on or barmerge.lookahead_off.")
    assert diagnostic.hint == (
        "Use barmerge.lookahead_* constants selected by values fixed before the first bar.")
    assert isinstance(diagnostic.location, SourceLocation)
    assert diagnostic.location.file == "lookahead.pine"
    assert (diagnostic.location.line, diagnostic.location.col) == (line, 78)
    assert diagnostic.args == {}
    _assert_coded(diagnostic, "lookahead.pine")


def test_lookahead_switch_arm_refusal_renders_from_catalog():
    from pineforge_codegen.lexer import Lexer
    from pineforge_codegen.parser import Parser
    from pineforge_codegen.support_checker import check_support

    source = (
        '//@version=6\nstrategy("Lookahead refusal")\n'
        'selectedMode = close > open ? barmerge.lookahead_on : barmerge.lookahead_off\n'
        'requestedValue = switch 1\n'
        '    0 => request.security(syminfo.tickerid, "D", close[1], lookahead=selectedMode)\n'
        '    => close\n')
    tokens = Lexer(source, filename="lookahead.pine").tokenize()
    program = Parser(tokens, source=source, filename="lookahead.pine").parse()
    diagnostics = check_support(program, filename="lookahead.pine")
    message = "request.security lookahead must be barmerge.lookahead_on or barmerge.lookahead_off."
    selected = [d for d in diagnostics if d.message == message]
    assert len(selected) == 1
    diagnostic = selected[0]
    # The same refusal as outside the arm (``test_lookahead_refusals_have_catalog_code_and_location``).
    assert diagnostic.code == "PF-E1085"
    assert diagnostic.level == Level.ERROR
    assert diagnostic.hint == (
        "Use barmerge.lookahead_* constants selected by values fixed before the first bar.")
    assert diagnostic.args == {}
    assert isinstance(diagnostic.location, SourceLocation)
    loc = diagnostic.location
    assert source.splitlines()[loc.line - 1][loc.col - 1:].startswith("selectedMode")
    assert diagnostic.user_message == (
        "request.security lookahead requires barmerge.lookahead_on or barmerge.lookahead_off "
        "selected by immutable simple or input values fixed before the first bar.")
    _assert_coded(diagnostic, "lookahead.pine")


@pytest.mark.parametrize("declarations, lookahead, warns", [
    pytest.param("", "barmerge.lookahead_off", False, id="literal-off"),
    pytest.param("", "barmerge.lookahead_on", True, id="literal-on"),
    pytest.param("selectedMode = barmerge.lookahead_off\n", "selectedMode", False,
                 id="immutable-alias"),
    pytest.param(
        'selectedMode = syminfo.currency == "USD" ? barmerge.lookahead_on : barmerge.lookahead_off\n',
        "selectedMode", True, id="simple-selection"),
    pytest.param(
        'chooseOn = input.bool(true, "Look ahead")\n'
        'selectedMode = chooseOn ? barmerge.lookahead_on : barmerge.lookahead_off\n',
        "selectedMode", True, id="input-true"),
    pytest.param(
        'chooseOn = input.bool(false, "Look ahead")\n'
        'selectedMode = chooseOn ? barmerge.lookahead_on : barmerge.lookahead_off\n',
        "selectedMode", True, id="input-false"),
])
def test_fixed_lookahead_values_keep_timing_diagnostic(declarations, lookahead, warns):
    source = (
        '//@version=6\nstrategy("Fixed lookahead")\n' + declarations
        + 'requestedValue = request.security(syminfo.tickerid, "D", close[1], lookahead='
        + lookahead + ')\n'
        + 'if requestedValue > close\n    strategy.entry("L", strategy.long)\n')
    out = transpile_full(source, filename="lookahead.pine")
    assert out["cpp"]
    diagnostics = out["diagnostics"]
    assert not any(d.level == Level.ERROR for d in diagnostics)
    assert not any(d.code in {"PF-E1085", "PF-W1085"} for d in diagnostics)
    timing = [d for d in diagnostics if d.code == "PF-W1524"]
    assert len(timing) == int(warns)
    for diagnostic in timing:
        assert diagnostic.level == Level.WARNING
        assert diagnostic.message == (
            "request.security lookahead_on changes HTF timing: the completed "
            "higher-timeframe value is exposed from the bucket's first chart "
            "bar. PineForge emits this (engine-supported) but results differ "
            "from lookahead_off and, with a 0-offset HTF expression, repaint "
            "future data.")
        assert diagnostic.hint == (
            "The safe non-repainting form pairs lookahead_on with a [1] offset "
            "(e.g. close[1]) to read only completed prior HTF bars.")
    for diagnostic in diagnostics:
        _assert_coded(diagnostic, "lookahead.pine")


def test_recorded_request_hint_explains_missing_bar_values():
    source = (
        '//@version=6\n'
        'strategy("Recorded earnings hint")\n'
        'earningsValue = request.earnings(syminfo.tickerid)\n'
        'if earningsValue > 0\n'
        '    strategy.entry("L", strategy.long)\n'
    )
    out = transpile_full(source)
    warnings = [d for d in out["diagnostics"] if d.message.startswith("request.earnings(")]
    assert len(warnings) == 1
    warning = warnings[0]
    assert warning.hint == RECORDED_REQUEST_HINT
    assert warning.code == "PF-W1544"
    _assert_coded(warning, "recorded earnings")


def test_number_arguments_are_numbers():
    with pytest.raises(CompileError) as err:
        transpile("//@version=6\nstrategy('t')\nplot(close)\n" + "x = " + "(" * 600 + "1" + ")" * 600)
    diagnostic = err.value.diagnostics[0]
    entry = CATALOG[diagnostic.code]
    numbers = [n for n, spec in entry["args"].items() if spec["kind"] == "number"]
    assert numbers and all(isinstance(diagnostic.args[n], int) for n in numbers)
    assert render(entry["message"], diagnostic.args) == diagnostic.message


def _lazy_regex_patterns() -> list:
    """Each template as a lazy-group regex over the message, a NUL and the
    hint (the matcher before it became linear), most specific first."""
    import re as _re
    patterns = []
    for code, entry in sorted(CATALOG.items(), key=lambda kv: (-_specificity(kv[1]), kv[0])):
        if code in UNCATALOGUED.values():
            continue
        parts = parse_template(entry["message"])
        if entry.get("hint") is not None:
            parts = parts + ["\x00"] + parse_template(entry["hint"])
        pieces, seen = [], set()
        for part in parts:
            if isinstance(part, str):
                pieces.append(_re.escape(part))
            elif part[0] in seen:
                pieces.append(f"(?P={part[0]})")
            else:
                seen.add(part[0])
                pieces.append(f"(?P<{part[0]}>.*?)")
        patterns.append((code, entry["severity"], entry.get("hint") is not None,
                         _re.compile("".join(pieces), _re.DOTALL)))
    return patterns


def _lazy_regex_classify(patterns: list, severity: str, message: str, hint: str | None):
    subject = message if hint is None else message + "\x00" + hint
    for code, template_severity, has_hint, pattern in patterns:
        if template_severity != severity or has_hint != (hint is not None):
            continue
        found = pattern.fullmatch(subject)
        if found is not None:
            return code, found.groupdict()
    return UNCATALOGUED[severity], None


def _specificity(entry: dict) -> int:
    parts = parse_template(entry["message"])
    if entry.get("hint") is not None:
        parts = parts + ["\x00"] + parse_template(entry["hint"])
    return sum(len(part) for part in parts if isinstance(part, str))


def _raw(args: dict) -> dict:
    return {name: str(value) for name, value in args.items()}


def test_classification_is_the_lazy_regex_split():
    """Every template rendered with plain arguments and with arguments holding
    its own literals reads back as a lazy-regex fullmatch reads it: the same
    code and the same arguments, a name used twice included."""
    import random
    rng = random.Random(20261004)
    patterns = _lazy_regex_patterns()
    checked = 0
    for code, entry in sorted(CATALOG.items()):
        if code in UNCATALOGUED.values():
            continue
        literals = [part for template in (entry["message"], entry.get("hint")) if template
                    for part in parse_template(template) if isinstance(part, str) and part] or ["x"]
        for trial in range(4):
            args = {}
            for name in entry["args"]:
                if trial < 2:
                    args[name] = rng.choice(["x", "a[1]", "ta.sma(close, 14)", "obj.field[1]", "it's"])
                else:
                    args[name] = "".join(rng.choice(["q", rng.choice(literals)[:rng.randint(1, 6)],
                                                     rng.choice(literals)]) for _ in range(2))
            message = render(entry["message"], args)
            hint = render(entry.get("hint"), args)
            expected_code, expected_args = _lazy_regex_classify(patterns, entry["severity"], message, hint)
            got_code, got_args = classify(entry["severity"], message, hint)
            assert got_code == expected_code, (code, message, hint)
            if expected_args is not None:
                assert _raw(got_args) == expected_args, (code, message, hint)
            checked += 1
    assert checked > 1000


def test_classification_is_linear_on_crafted_text():
    """Arguments flooded with the template's own separators and a hint no
    template has: a lazy-regex fullmatch backtracked over every split (23 s
    for 3.4 KB of one template's text); the split stays linear."""
    import time
    worst = 0.0
    for code, entry in CATALOG.items():
        if code in UNCATALOGUED.values():
            continue
        parts = parse_template(entry["message"])
        if sum(isinstance(part, tuple) for part in parts) < 3:
            continue
        flooded = []
        for index, part in enumerate(parts):
            if isinstance(part, str):
                flooded.append(part)
            else:
                after = next((p for p in parts[index + 1:] if isinstance(p, str)), "")
                flooded.append((after or "z") * 2000)
        started = time.monotonic()
        classify(entry["severity"], "".join(flooded),
                 None if entry.get("hint") is None else "a hint no template has")
        worst = max(worst, time.monotonic() - started)
    assert worst < 2.0


# ---------------------------------------------------------------------------
# Every emitted diagnostic renders back to its text
# ---------------------------------------------------------------------------

def _corpus_dir() -> Path | None:
    env = os.environ.get("PINEFORGE_ENGINE_CORPUS")
    candidates = [Path(env)] if env else []
    candidates.append(ROOT.parent / "pineforge-engine" / "corpus")
    return next((c for c in candidates if c.is_dir()), None)


def _scripts() -> list[Path]:
    scripts = [path for path in sorted(FIXTURES.rglob("*.pine"))
               if path.relative_to(FIXTURES).as_posix() not in PRIVATE_STRATEGIES]
    corpus = _corpus_dir()
    if corpus is not None:
        scripts += sorted(corpus.rglob("*.pine"))
    return scripts


def _assert_coded(diagnostic: Diagnostic, where: str) -> None:
    code, args = diagnostic.code, diagnostic.args
    assert code not in UNCATALOGUED.values(), f"{where}: no template renders {diagnostic.message!r}"
    entry = CATALOG[code]
    assert entry["severity"] == diagnostic.level.value, where
    assert render(entry["message"], args) == diagnostic.message, where
    assert render(entry.get("hint"), args) == diagnostic.hint, where
    for name, spec in entry["args"].items():
        value = args[name]
        assert isinstance(value, (int, float) if spec["kind"] == "number" else str) \
            or (spec["kind"] == "number" and isinstance(value, str)), (where, name)


def _assert_emitted_diagnostics_render_their_text(path: Path):
    source = path.read_text(encoding="utf-8")
    try:
        diagnostics = transpile_full(source)["diagnostics"]
    except CompileError as err:
        diagnostics = err.diagnostics
    for diagnostic in diagnostics:
        _assert_coded(diagnostic, str(path))


@pytest.mark.parametrize("path", _scripts(), ids=lambda p: str(p.relative_to(p.parents[2])))
def test_emitted_diagnostics_render_their_text(path: Path):
    _assert_emitted_diagnostics_render_their_text(path)


@pytest.mark.parametrize("rel", PRIVATE_STRATEGIES)
def test_private_emitted_diagnostics_render_their_text(rel: str):
    _assert_emitted_diagnostics_render_their_text(private_fixture(rel))


def test_glue_envelope_carries_codes():
    namespace: dict = {}
    glue = (ROOT / "gate" / "glue.py").read_text(encoding="utf-8")
    exec(compile(glue.replace('"/codegen"', repr(str(ROOT))), "glue.py", "exec"), namespace)
    source = ("//@version=6\nstrategy('t')\nx = bar_index\n"
              "if close > open\n    strategy.entry('L', strategy.long)\n")
    envelope = json.loads(namespace["transpile_json"](source))
    assert envelope["ok"] and envelope["diagnostics"]
    for entry in envelope["diagnostics"]:
        spec = CATALOG[entry["code"]]
        message = render(spec["message"], entry["args"])
        hint = render(spec.get("hint"), entry["args"])
        assert entry["message"] == (message + " — " + hint if hint else message)
    failed = json.loads(namespace["transpile_json"]("//@version=6\nstrategy('t')\ny = nope + 1\n"))
    assert not failed["ok"]
    assert all(entry["code"].startswith("PF-E") for entry in failed["diagnostics"])
