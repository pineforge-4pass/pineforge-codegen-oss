"""TradingView trade Signals pin numeric text shared by str.* and log.*.

The 2025-04-01 c6-number-rendering, c6-number-edge and c6-format-pattern TV
exports encode each
format call in a separate order Signal. Pine v6's str.tostring reference names
the default format '#.##########', format.mintick, format.percent,
format.volume and #/0 patterns; str.format uses numbered placeholders and
number styles (integer, percent, currency or a custom pattern).
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

import pytest

from tests._compile import run_emitted_tu
from tests._e2e import (
    Build, derive_chart_feed, execute_all, ok, summary, skip_unless_e2e_env,
)
from tests._private_fixtures import fixture_path
from pineforge_codegen import transpile
from pineforge_codegen.pine_spelling import pine_string_literal


# Expected strings are the Entry long Signals in TradingView's exported tapes.
CASES = (
    ("dflt", "str.tostring(1234.56789)", "1234.56789"),
    ("pattern", 'str.tostring(1.2, "#.##")', "1.2"),
    ("zeros", 'str.tostring(1.2, "#.00")', "1.20"),
    ("percent", "str.tostring(1.2345, format.percent)", "1.23%"),
    ("volume", "str.tostring(1250, format.volume)", "1.25K"),
    ("mintick", "str.tostring(1.2345, format.mintick)", "1.23"),
    ("fmt_default", 'str.format("{0}", 1234.56789)', "1,234.568"),
    ("fmt_pattern", 'str.format("{0,number,#.##}", 1234.56789)', "1234.57"),
    ("fmt_integer", 'str.format("{0,number,integer}", 1234.56789)', "1,235"),
    ("fmt_percent", 'str.format("{0,number,percent}", 0.1234)', "12%"),
    ("fmt_currency", 'str.format("{0,number,currency}", 1234.56789)', "$1,234.57"),
    ("vol2500", "str.tostring(2500, format.volume)", "2.5K"),
    ("vol1000", "str.tostring(1000, format.volume)", "1K"),
    ("vol12", "str.tostring(12.34, format.volume)", "12"),
    ("pc1", "str.tostring(1.005, format.percent)", "1.01%"),
    ("prec", "str.tostring(0.1234567890123)", "0.123456789"),
    ("group", 'str.tostring(1234.56789, "#,###.##")', "1,234.57"),
    ("negcurr", 'str.format("{0,number,currency}", -1234.567)', "-$1,234.57"),
    ("negpc", 'str.format("{0,number,percent}", -0.1234)', "-12%"),
    ("quoted", '''str.format("'{0}' {0}", 2.5)''', "{0} 2.5"),
    ("fmtzero", 'str.format("{0,number,#.00}", 1.2)', "1.20"),
    ("bool", 'str.format("{0}", true)', "true"),
    ("na", "str.tostring(float(na))", "NaN"),
    ("mintick_trail", "str.tostring(1.2, format.mintick)", "1.20"),
    ("mintick_int", "str.tostring(2, format.mintick)", "2.00"),
    ("tostring_pcpat", 'str.tostring(0.1234, "#.##%")', "12.34%"),
    ("format_pcpat", 'str.format("{0,number,#.##%}", 0.1234)', "12.34%"),
    ("format_quote2", '''str.format("''{0}", 2.5)''', "'2.5"),
)


def _source(subject: bool) -> str:
    lines = ['//@version=6', 'strategy("c6-tv-number-rendering", overlay=true)']
    for index, (name, expression, expected) in enumerate(CASES):
        value = expression if subject else pine_string_literal(expected)
        lines.extend([
            f"s_{name} = {value}",
            f"// @pf-trace check_{name}=s_{name} == {pine_string_literal(expected)} ? 1 : 0",
            f"if bar_index == {index * 3}",
            f"    strategy.entry(s_{name}, strategy.long)",
            f"if bar_index == {index * 3 + 1}",
            "    strategy.close_all()",
        ])
    lines.extend([
        'if bar_index == 0',
        ('    log.info("fmt {0}", 1234.56789)' if subject
         else '    log.info("fmt 1,234.568")'),
        ('    log.warning("{0,number,percent}", 0.1234)' if subject
         else '    log.warning("12%")'),
        ('    log.error("{0,number,currency}", 1234.56789)' if subject
         else '    log.error("$1,234.57")'),
    ])
    return "\n".join(lines) + "\n"


@pytest.fixture(scope="session")
def tv_number_runs(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("c6_tv_number")
    full_feed = derive_chart_feed(engine, base / "full_chart.csv")
    feed = base / "chart.csv"
    with full_feed.open() as inp, feed.open("w") as out:
        for _, line in zip(range(91), inp):
            out.write(line)
    runs = execute_all(engine, feed, base, {
        "subject": Build(_source(True), trace=True),
        "reference": Build(_source(False), trace=True),
    })
    return ok(runs, "subject"), ok(runs, "reference")


def test_number_strings_match_tv_trade_signals():
    fixture = Path(__file__).parent / "fixtures/c6_tv_evidence"
    signals = {}
    for filename in ("number_rendering_tv_trades.csv", "number_edge_tv_trades.csv",
                     "number_pattern_tv_trades.csv"):
        with fixture_path(fixture / filename).open(encoding="utf-8-sig") as file:
            for row in csv.DictReader(file):
                if row["Type"].startswith("Entry"):
                    name, value = row["Signal"].split(":", 1)
                    signals[name] = value
    for name, _, expected in CASES:
        assert signals[name] == expected, f"TradingView's {name} Signal changed"


def test_every_format_call_gives_the_expected_string(tv_number_runs):
    subject, reference = tv_number_runs
    checks = subject.traces["default"]
    assert len(checks) == len(CASES) * 90
    failures = [r for r in checks if r["value"] != 1]
    assert not failures, (f"{len(failures)} of {len(checks)} number-format traces "
                          f"differ from TV; first {failures[0] if failures else None}")
    assert subject.trades["default"] == reference.trades["default"], (
        f"formatted {summary(subject.trades['default'])}; "
        f"TV literals {summary(reference.trades['default'])}")
    print(f"TV numbers: {len(checks)} traces equal {len(CASES)} tape Signals; "
          f"formatted {summary(subject.trades['default'])} = "
          f"TV literals {summary(reference.trades['default'])}")


def test_log_uses_the_same_number_formatter(tv_number_runs):
    subject, reference = tv_number_runs
    expected = reference.logs["default"].strip().splitlines()
    actual = subject.logs["default"].strip().splitlines()
    assert expected == ["[INFO] fmt 1,234.568", "[WARN] 12%", "[ERROR] $1,234.57"]
    assert actual == expected, f"log lines {actual!r} vs TV literal lines {expected!r}"
    print(f"TV log numbers: {actual!r}")


# A zero that the script works out has a sign, as TradingView shows it (recorded
# on 23 December 2026); a constant has none.
SIGNED_ZEROS = (
    ("maxOfBoth", "math.max(zero, minus)", "0"),
    ("maxTurned", "math.max(minus, zero)", "0"),
    ("maxOfMinus", "math.max(minus, minus)", "-0"),
    ("maxOfThree", "math.max(minus, zero, minus)", "0"),
    ("minOfBoth", "math.min(zero, minus)", "-0"),
    ("minTurned", "math.min(minus, zero)", "-0"),
    ("signOfMinus", "math.sign(minus)", "-0"),
    ("absOfMinus", "math.abs(minus)", "0"),
    ("negated", "-0.0", "0"),
    ("product", "0.0 * -1.0", "0"),
    ("rounded", "math.round(-0.4)", "0"),
    # A whole number is a double there, too, and so its zero has a sign.
    ("wholeNegated", "-nought", "-0"),
    ("wholeProduct", "nought * -1", "-0"),
    ("wholeQuotient", "nought / -5", "-0"),
    ("wholeAsFloat", "-nought * 1.0", "-0"),
    ("wholeMax", "math.max(-nought, nought)", "0"),
    ("wholeMin", "math.min(nought, -nought)", "-0"),
    ("wholeSign", "math.sign(-nought)", "-0"),
    ("wholeAbs", "math.abs(-nought)", "0"),
    ("wholeDifference", "0 - nought", "0"),
    ("wholeSum", "-nought + nought", "0"),
    # Recorded on 24 December 2026: the same zero out of what holds it on its way to the text.
    ("heldInAName", "held", "-0"),
    ("heldInAnotherName", "again", "-0"),
    ("heldInAField", "kept.n", "-0"),
    ("givenToAFunction", "same(-nought)", "-0"),
    ("givenBack", "turned(nought)", "-0"),
    ("chosen", "close > 0 ? -nought : 1", "-0"),
    ("replaced", "nz(-nought)", "-0"),
    ("requested", "request.security(syminfo.tickerid, timeframe.period, -nought)", "-0"),
    ("behindANumber", "behind.get(1)", "-0"),
    # Recorded with floats: array.from begins with plain zeros, and one that comes in front of
    # the first other value leaves them. An array made empty takes a zero as it comes.
    ("inFrontOfANumber", "front.get(0)", "0"),
    ("heldInAnElement", "numbers.get(0)", "-0"),
    # Not recorded: a missing value counts as another one, as among floats here.
    ("behindAMissingOne", "late.get(1)", "-0"),
    # Not recorded: three more ways to a constant, which 1.16.0 shows without a sign, too.
    ("roundedUp", "math.ceil(-0.4)", "0"),
    ("roundedInAFunction", "whole(-0.4)", "0"),
    ("remainder", "-3 % 3", "0"),
)


def test_a_worked_out_zero_keeps_its_sign_through_max_min_and_sign():
    source = ('//@version=6\nstrategy("Sign of a zero")\n'
              "float zero = close - close\nfloat minus = -zero\n"
              "whole(float x) => math.round(x)\n"
              "type Kept\n    int n\n"
              "same(int n) => n\nturned(int n) => -n\n"
              "int nought = bar_index - bar_index\n"
              "int held = -nought\nint again = 0\nagain := held\n"
              "kept = Kept.new(-nought)\nnumbers = array.new_int()\nnumbers.push(-nought)\n"
              "behind = array.from(7, -nought)\nfront = array.from(-nought, 1)\n"
              "late = array.from(int(na), -nought)\n"
              + "".join(f'{name} = str.format("{{0}}", {value})\n'
                        for name, value, _ in SIGNED_ZEROS))
    driver = r'''
#include <iostream>
int main() {
    Bar bars[] = {Bar{10, 12, 9, 11, 1, 1743465600000LL}};
    GeneratedStrategy strategy;
    strategy.run(bars, 1, "1", "1");
''' + "".join(f"    std::cout << strategy.{name} << '\\n';\n" for name, _, _ in SIGNED_ZEROS) + "}\n"
    rows = run_emitted_tu(transpile(source), driver, opt="-O0", label="signed_zero")
    assert dict(zip((name for name, _, _ in SIGNED_ZEROS), rows.splitlines())) == {
        name: shown for name, _, shown in SIGNED_ZEROS}


@pytest.mark.parametrize("text, kind", [
    ('log.info("{0}", held)', "double"),
    # No minus sign can come to this text ...
    ('log.info("{0}", math.abs(held))', "int"),
    # ... and this one never shows it.
    ("log.info(str.tostring(held))", "int"),
])
def test_only_a_minus_zero_that_a_text_shows_is_held_in_a_double(text, kind):
    # A variable that begins with a calculation is a double in any case.
    cpp = transpile('//@version=6\nstrategy("Whole numbers")\n'
                    f"int held = 0\nheld := -bar_index\n{text}\n")
    assert re.search(r"^ *(\w+) held\b", cpp, re.M)[1] == kind
