"""E2E: ``log.info`` / ``log.warning`` / ``log.error(formatString, arg0,
...)`` log the formatted string, arguments included (a prior defect).

TradingView (Pine v6 reference, ``log.info``): "Converts the formatting
string and value(s) into a formatted string, and sends the result to the
"Pine logs" menu". The User Manual (Strings, "Formatting strings"): "The
second overloads of all log.*() functions have the same parameter signature
and formatting behaviors as str.format()." The codegen emitted
``pine_log_info(<formatString>)`` and dropped every argument, so a log line
read ``close {0}`` whatever the bar.

A log call with arguments lowers exactly like ``log.info(str.format(
formatString, arg0, ...))``: numeric arguments use TradingView's default
``#,###.###`` format, strings stay as is, booleans read ``true``/``false``,
and a placeholder with no argument remains literal. The single-argument
``log.info(message)`` overload logs its message as is.

Each case logs on the first three bars; the run's stderr (the engine writes
``[INFO]`` / ``[WARN]`` / ``[ERROR]`` lines there) must hold exactly the lines
built from those bars' feed values, and the same lines as the reference
spelled with ``str.format``.

Interfaces: ``tests/_e2e.py``.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass

import pytest

from pineforge_codegen import transpile, transpile_full
from tests._e2e import (
    Build, Outcome, derive_chart_feed, execute_all, ok, skip_unless_e2e_env,
)


HEADER = ('//@version=6\nstrategy("e2e-c5-log-format", overlay=true)\n'
          "var int n = 0\nn += 1\n")
TRADE = ("x = ta.ema(close, 9)\n"
         "if ta.crossover(close, x)\n"
         '    strategy.entry("L", strategy.long)\n'
         "if ta.crossunder(close, x)\n"
         '    strategy.close("L")\n')
LOG_PREFIXES = ("[INFO] ", "[WARN] ", "[ERROR] ")


def _tv_number(v: float) -> str:
    """The reference's default #,###.### on these chart-feed values."""
    return f"{v:,.3f}".rstrip("0").rstrip(".")


@dataclass(frozen=True)
class LogCase:
    """``call`` logs on the first three bars; ``reference`` is the same log
    spelled with str.format; ``expected(bar)`` the line bar ``bar`` (a feed
    row) must log."""
    name: str
    call: str
    reference: str
    expected: object  # Callable[[dict], str]

    def _source(self, call: str) -> str:
        return HEADER + f"s = \"tag\"\nif n <= 3\n    {call}\n" + TRADE

    def subject(self) -> Build:
        return Build(self._source(self.call))

    def reference_build(self) -> Build:
        return Build(self._source(self.reference))


def _up(bar: dict) -> str:
    return "true" if float(bar["close"]) > float(bar["open"]) else "false"


CASES: tuple[LogCase, ...] = (
    LogCase("info_arguments",
            'log.info("bar {0}: close {1} volume {2} up {3} tag {4}", n, close, volume, close > open, s)',
            'log.info(str.format("bar {0}: close {1} volume {2} up {3} tag {4}", n, close, volume, close > open, s))',
            lambda bar: (f"[INFO] bar {bar['n']}: close {_tv_number(float(bar['close']))} "
                         f"volume {_tv_number(float(bar['volume']))} up {_up(bar)} tag tag")),
    LogCase("warning_reordered",
            'log.warning("{1} before {0}", "a", high)',
            'log.warning(str.format("{1} before {0}", "a", high))',
            lambda bar: f"[WARN] {_tv_number(float(bar['high']))} before a"),
    LogCase("error_repeated",
            'log.error("n={0}, again {0}", n)',
            'log.error(str.format("n={0}, again {0}", n))',
            lambda bar: f"[ERROR] n={bar['n']}, again {bar['n']}"),
    LogCase("info_named",
            'log.info(arg1 = low, formatString = "{0}: low {1}", arg0 = n)',
            'log.info(str.format("{0}: low {1}", n, low))',
            lambda bar: f"[INFO] {bar['n']}: low {_tv_number(float(bar['low']))}"),
    # A name from arg2 on, or arg1 without arg0: the text stands as it is written.
    LogCase("info_third_named",
            'log.info(formatString = "{0} and {2}", arg0 = low, arg2 = n)',
            'log.info("{0} and {2}")',
            lambda bar: "[INFO] {0} and {2}"),
    LogCase("info_second_named_alone",
            'log.info(formatString = "low {1}", arg1 = low)',
            'log.info("low {1}")',
            lambda bar: "[INFO] low {1}"),
    LogCase("placeholder_without_argument",
            'log.info("{0} and {5}", low)',
            'log.info(str.format("{0} and {5}", low))',
            lambda bar: f"[INFO] {_tv_number(float(bar['low']))} and {{5}}"),
    # Control: the one-argument overload logs its message as is.
    LogCase("message_only", 'log.info("plain {0} text")', 'log.info("plain {0} text")',
            lambda bar: "[INFO] plain {0} text"),
    LogCase("message_named", 'log.info(message = "bar {0} " + str.tostring(n))',
            'log.info("bar {0} " + str.tostring(n))',
            lambda bar: f"[INFO] bar {{0}} {bar['n']}"),
)
CASES_BY_NAME = {c.name: c for c in CASES}
assert len(CASES_BY_NAME) == len(CASES), "duplicate case name"


@pytest.mark.parametrize("function", ["log.info", "log.warning", "log.error"])
@pytest.mark.parametrize("named, plain", [
    ('formatString = "{0}", arg0 = close', '"{0}", close'),
    ('arg0 = close, formatString = "{0}"', '"{0}", close'),
    ('arg1 = n, arg0 = close, formatString = "{0} {1}"', '"{0} {1}", close, n'),
    ('"{0} {1}", arg1 = n, arg0 = close', '"{0} {1}", close, n'),
    ('"{0} {1}", close, arg1 = n', '"{0} {1}", close, n'),
    ('message = "bar " + str.tostring(n)', '"bar " + str.tostring(n)'),
])
def test_values_given_by_name_stand_at_their_places(function: str, named: str, plain: str) -> None:
    # The names are those of TradingView's reference: message, or formatString, arg0, arg1.
    assert (transpile(HEADER + f"{function}({named})\n")
            == transpile(HEADER + f"{function}({plain})\n"))


@pytest.mark.parametrize("call, cpp", [
    ("log.info", "pine_log_info("), ("shown = str.format", "shown = ")])
@pytest.mark.parametrize("values, text", [
    ('formatString = "{0} {2}", arg0 = close, arg2 = n', '"{0} {2}"'),
    ('formatString = "{1}", arg1 = n', '"{1}"'),
    # The values given by place stay in the text.
    ('"{0} {1} {2}", close, arg2 = n', '"{0} {1} {2}", close'),
])
def test_a_gap_among_named_values_leaves_them_out_with_a_warning(
        call: str, cpp: str, values: str, text: str) -> None:
    # Whether TradingView takes such names isn't recorded: the text is that of 1.16.0.
    named, plain = (transpile_full(HEADER + f"{call}({given})\n") for given in (values, text))
    written, expected = ([line.strip() for line in made["cpp"].splitlines() if cpp in line]
                         for made in (named, plain))
    assert written == expected != []
    warning, = (each for each in named["diagnostics"] if each.code == "PF-W1558")
    assert (warning.location.line, warning.args) == (5, {"name": call.split()[-1]})
    assert not any(each.code == "PF-W1558" for each in plain["diagnostics"])


@pytest.fixture(scope="session")
def feed_and_outcomes(request, tmp_path_factory):
    engine_root = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("e2e_log_format")
    feed = derive_chart_feed(engine_root, base / "ohlcv_ETH-USDT-USDT_15m.csv")
    builds: dict[str, Build] = {}
    for item in request.session.items:
        if getattr(item, "originalname", None) == "test_log_line_carries_formatted_arguments":
            case = CASES_BY_NAME[item.callspec.params["case_name"]]
            builds[f"{case.name}/subject"] = case.subject()
            builds[f"{case.name}/reference"] = case.reference_build()
    return feed, execute_all(engine_root, feed, base, builds)


def _log_lines(outcome: Outcome) -> list[str]:
    return [line for line in outcome.logs["default"].splitlines()
            if line.startswith(LOG_PREFIXES)]


@pytest.mark.parametrize("case_name", list(CASES_BY_NAME))
def test_log_line_carries_formatted_arguments(case_name: str, feed_and_outcomes) -> None:
    feed, outcomes = feed_and_outcomes
    case = CASES_BY_NAME[case_name]
    subject = ok(outcomes, f"{case_name}/subject")
    reference = ok(outcomes, f"{case_name}/reference")
    with feed.open() as fh:
        rows = [dict(row, n=str(i + 1)) for i, row in zip(range(3), csv.DictReader(fh))]
    expected = [case.expected(bar) for bar in rows]
    got, ref = _log_lines(subject), _log_lines(reference)
    failures = []
    if got != expected:
        failures.append(f"logged {got!r}, expected {expected!r}")
    if got != ref:
        failures.append(f"logged {got!r}, the str.format reference logged {ref!r}")
    assert not failures, f"[{case_name}] " + "\n  ".join(failures)
    print(f"E2E log {case_name}: {len(got)} lines == expected == str.format reference; "
          f"first {got[0]!r}")
