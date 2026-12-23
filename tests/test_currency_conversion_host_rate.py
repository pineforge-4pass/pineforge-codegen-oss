"""Issue #376: exercise the generated calls with real host FX configuration."""

import json
import math

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


_SCALAR = "if (!strategy.set_account_currency_fx_scalar(0.5)) return 1;"
_SERIES = """
        const int64_t times[] = {bars[0].timestamp - 1, bars[2].timestamp};
        const double rates[] = {0.25, 4.0};
        if (!strategy.set_account_currency_fx_series(times, rates, 2)) return 1;
"""
_LATE_SERIES = """
        const int64_t start = bars[2].timestamp;
        const double rate = 2.0;
        if (!strategy.set_account_currency_fx_series(&start, &rate, 1)) return 1;
"""
_CODE = "currency_conversion_rate_unavailable"


def _run(body, fields, *, install="", quote="USD", currency="EUR"):
    setting = "" if currency is None else f", currency=currency.{currency}"
    source = f'//@version=6\nstrategy("FX"{setting})\n{body}\n'
    # Observe each bar by running a fresh strategy over each successive prefix.
    # Stream the engine's diagnostics separately from the script's numeric fields.
    outputs = "".join(f" << strategy.{field} << ' '" for field in fields.split())
    driver = r"""
#include <iostream>
int main() {
    std::vector<Bar> bars;
    for (int i = 0; i < 4; ++i)
        bars.push_back(Bar{100., 100., 100., 100., 1., 1704067200000LL + i * 60000});
    for (int n = 1; n <= 4; ++n) {
        GeneratedStrategy strategy;
        SymInfo symbol;
        symbol.currency = QUOTE;
        symbol.qty_step = 1.; // a run that names no step has a warning of its own
        INSTALL
        try {
            strategy.run(bars.data(), n, "1", "1", {}, symbol);
        } catch (const std::exception& e) {
            std::cout << "stop\t" << run_failure_code_name(classify_run_failure(e).code)
                      << '\t' << e.what() << '\n';
            continue;
        }
        if (!strategy.last_error().empty()) {
            std::cout << "stop\t" << run_failure_code_of(strategy) << '\t'
                      << strategy.last_error() << '\n';
            continue;
        }
        std::cout << "ok\t" OUTPUTS << '\t' << strategy_get_run_warnings(&strategy) << '\n';
    }
}
""".replace("QUOTE", json.dumps(quote)).replace("INSTALL", install).replace("OUTPUTS", outputs)
    raw = run_emitted_tu(transpile(source), driver, opt="-O0", label="currency conversion")
    rows = [line.split("\t") for line in raw.splitlines()]
    assert len(rows) == 4, raw
    return rows


def _success(row):
    status, fields, warnings = row
    assert status == "ok", row
    return list(map(float, fields.split())), json.loads(warnings)


@pytest.mark.parametrize("install,quote,rates,warn", [
    pytest.param(_SCALAR, "USD", [0.5] * 4, False, id="scalar"),
    pytest.param(_SERIES, "USD", [0.25, 0.25, 4, 4], False, id="series-change-bar"),
    # Recorded on TradingView for convert_to_account: na on the bars before the pair's first
    # rate. Derived for convert_to_symbol. expectation corrected: 1 -> na, engine #1707.
    pytest.param(_LATE_SERIES, "USD", [math.nan, math.nan, 2, 2], True,
                 id="no-rate-before-first-point"),
    pytest.param(_SCALAR, "EUR", [1] * 4, False, id="same-codes-with-rate"),
    pytest.param("", "EUR", [1] * 4, False, id="same-codes-without-rate"),
    pytest.param("", "USD", [1] * 4, True, id="no-rate"),
    pytest.param(_SCALAR, "?", [1] * 4, True, id="invalid-code-with-rate"),
])
def test_strategy_values_effects_and_warnings(install, quote, rates, warn):
    body = """countCalls() =>
    var int count = 0
    count += 1
    count
amount = strategy.convert_to_account(1000)
quantity = strategy.convert_to_symbol(500)
accumulated = strategy.convert_to_account(ta.cum(1))
counted = strategy.convert_to_symbol(countCalls())"""
    rows = _run(body, "amount quantity accumulated counted", install=install, quote=quote)
    for n, (row, rate) in enumerate(zip(rows, rates), 1):
        values, warnings = _success(row)
        assert values == pytest.approx(
            [1000 * rate, 500 / rate, n * rate, n / rate], rel=0, abs=0, nan_ok=True)
        assert [w["code"] for w in warnings] == ([_CODE] * 4 if warn else [])


@pytest.mark.parametrize("install,quote,rates", [
    pytest.param(_SCALAR, "USD", [0.5] * 4, id="scalar"),
    pytest.param(_SERIES, "USD", [0.25, 0.25, 4, 4], id="series-both-directions"),
    pytest.param("", "EUR", [1] * 4, id="same-codes-no-rate-needed"),
])
def test_request_reads_the_pair_in_either_order(install, quote, rates):
    rows = _run(
        "forwardRate = request.currency_rate(syminfo.currency, strategy.account_currency)\n"
        "reverseRate = request.currency_rate(strategy.account_currency, syminfo.currency)",
        "forwardRate reverseRate", install=install, quote=quote,
    )
    for row, rate in zip(rows, rates):
        assert _success(row) == ([rate, 1 / rate], [])


def test_request_reads_a_pair_that_was_handed_in_by_name():
    # Neither currency is the symbol's or the account's. The rate is made up.
    rows = _run('rate = request.currency_rate("GBP", "JPY")', "rate", install="""
        const int64_t start = bars[0].timestamp;
        const double rate = 190.0;
        strategy_set_currency_rate_series(&strategy, "GBP", "JPY", &start, &rate, 1);
""")
    for row in rows:
        assert _success(row) == ([190.0], [])


def test_the_first_bar_of_a_request_knows_the_currency_in_a_variable():
    # That bar is worked out before the script's own lines run. A function that
    # reads no variable of the script can still be called. The rates are made up.
    rows = _run("""asked = input.string("gbp", "From")
account = strategy.account_currency
code(string given) => str.upper(given)
pounds = request.currency_rate(code(asked), "JPY")
own = request.currency_rate(syminfo.currency, account)
inPounds = request.security(syminfo.tickerid, "1", pounds)
inOwn = request.security(syminfo.tickerid, "1", own)""", "inPounds inOwn", install=_SCALAR + """
        const int64_t start = bars[0].timestamp;
        const double rate = 190.0;
        strategy_set_currency_rate_series(&strategy, "GBP", "JPY", &start, &rate, 1);
""")
    for row in rows:
        assert _success(row) == ([190.0, 0.5], [])


def test_request_evaluates_dynamic_pair_and_flag_once_only_in_taken_branch():
    body = """var digits = array.new_int(1, 0)
markCode(int digit, string code) =>
    array.set(digits, 0, array.get(digits, 0) * 10 + digit)
    code
markFlag() =>
    array.set(digits, 0, array.get(digits, 0) * 10 + 3)
    false
rate = bar_index == 1 ? request.currency_rate(markCode(1, syminfo.currency), markCode(2, strategy.account_currency), ignore_invalid_currency=markFlag()) : 7.0
seen = array.get(digits, 0)"""
    rows = _run(body, "rate seen", install=_SCALAR)
    assert [_success(row) for row in rows] == [
        ([7, 0], []), ([0.5, 123], []), ([7, 123], []), ([7, 123], []),
    ]


_PAIR = "syminfo.currency, strategy.account_currency"


# On TradingView, only a direct account read against the chart gives na
# when the account has no currency. A saved string holds the chart currency.
@pytest.mark.parametrize("currency,direct", [
    pytest.param(None, math.nan, id="omitted"),
    pytest.param("NONE", math.nan, id="none"),
    pytest.param("USD", 1, id="explicit-chart"),
])
def test_request_account_currency_as_written(currency, direct):
    body = """string account = strategy.account_currency
chartPair = request.currency_rate(syminfo.currency, syminfo.currency, true)
toAccount = request.currency_rate(syminfo.currency, strategy.account_currency, true)
fromAccount = request.currency_rate(strategy.account_currency, syminfo.currency, true)
accountPair = request.currency_rate(strategy.account_currency, strategy.account_currency, true)
viaString = request.currency_rate(syminfo.currency, account, true)"""
    for row in _run(body, "chartPair toAccount fromAccount accountPair viaString", currency=currency):
        values, warnings = _success(row)
        assert values == pytest.approx([1, direct, direct, 1, 1], rel=0, abs=0, nan_ok=True)
        assert [w["code"] for w in warnings] == ([_CODE] if math.isnan(direct) else [])


@pytest.mark.parametrize("currency", [None, "NONE"], ids=["omitted", "none"])
def test_request_unset_account_stops_without_ignore(currency):
    # TradingView stops with a symbol resolution error without the ignore flag.
    for row in _run(f"rate = request.currency_rate({_PAIR})", "rate", currency=currency):
        assert row[:2] == ["stop", _CODE], row


@pytest.mark.parametrize("flag", ["", ", true"], ids=["strict", "ignored"])
def test_request_equal_codes_outside_the_chart_pair(flag):
    # TradingView gives 1 for equal codes even when neither is the chart currency.
    for row in _run(f'rate = request.currency_rate("USD", "USD"{flag})', "rate", quote="EUR"):
        assert _success(row) == ([1], [])


@pytest.mark.parametrize("call,install,quote,outcome", [
    pytest.param(_PAIR, "", "USD", _CODE,
                 id="missing-rate-coded-stop"),
    pytest.param(_PAIR + ", ignore_invalid_currency=true", "", "USD", "na",
                 id="missing-rate-ignored"),
    pytest.param(_PAIR, _SCALAR, "?", _CODE, id="invalid-code-with-rate-stops"),
    pytest.param(_PAIR + ", true", _SCALAR, "?", "na", id="invalid-code-with-rate-ignored"),
    # TradingView's reference manual says of ignore_invalid_currency, for a rate that
    # cannot be calculated: true returns na and the script goes on, false halts it.
    pytest.param('"GBP", "JPY", true', _SCALAR, "USD", "na", id="unrelated-pair-ignored"),
    pytest.param('"GBP", "JPY"', _SCALAR, "USD", _CODE, id="unrelated-pair-stops"),
])
def test_request_refusal(call, install, quote, outcome):
    body = f"rate = request.currency_rate({call})\nreached = bar_index + 1"
    rows = _run(body, "rate reached", install=install, quote=quote)
    for n, row in enumerate(rows, 1):
        if outcome == "na":
            (value, reached), warnings = _success(row)
            assert math.isnan(value)
            assert reached == n
            assert [w["code"] for w in warnings] == [_CODE]
        else:
            assert row[:2] == ["stop", outcome], row


# The five tests below cover the cases that the review listed as not verified.

def test_explicit_host_rate_of_one_converts_with_no_warning():
    # The engine counts an explicit 1.0 as host data: the value is v * 1, nothing is recorded.
    install = "if (!strategy.set_account_currency_fx_scalar(1.0)) return 1;"
    rows = _run(
        "amount = strategy.convert_to_account(1000)\n"
        "quantity = strategy.convert_to_symbol(500)\n"
        "forward = request.currency_rate(syminfo.currency, strategy.account_currency)",
        "amount quantity forward", install=install,
    )
    for row in rows:
        assert _success(row) == ([1000.0, 500.0, 1.0], [])


def test_non_binary_rate_is_applied_in_both_directions():
    install = "if (!strategy.set_account_currency_fx_scalar(0.9)) return 1;"
    rows = _run(
        "amount = strategy.convert_to_account(1000)\n"
        "quantity = strategy.convert_to_symbol(900)\n"
        "forward = request.currency_rate(syminfo.currency, strategy.account_currency)\n"
        "reverse = request.currency_rate(strategy.account_currency, syminfo.currency)",
        "amount quantity forward reverse", install=install,
    )
    for row in rows:
        values, warnings = _success(row)
        assert values == pytest.approx([900.0, 1000.0, 0.9, 1 / 0.9], rel=1e-5)
        assert warnings == []


def test_conversions_inside_a_function_and_a_loop_use_the_rate():
    body = """scaled(float x) =>
    strategy.convert_to_account(x)
total = 0.0
for i = 1 to 3
    total += strategy.convert_to_account(i * 100.0)
inside = scaled(1000)"""
    for row in _run(body, "inside total", install=_SCALAR):
        assert _success(row) == ([500.0, 300.0], [])


def test_conversion_inside_a_security_expression_builds_and_runs():
    body = 'viaSecurity = request.security(syminfo.tickerid, "1", strategy.convert_to_account(1000))'
    rows = _run(body, "viaSecurity", install=_SCALAR)
    values, warnings = _success(rows[-1])
    assert values == [500.0]
    assert _CODE not in [w["code"] for w in warnings]


def test_currency_constants_are_accepted_as_request_arguments():
    for row in _run("rate = request.currency_rate(currency.USD, currency.EUR)", "rate", install=_SCALAR):
        assert _success(row) == ([0.5], [])


_IN_CODE = 'request.security(syminfo.tickerid, "1", close, currency = code)'
_IN_CODE_METHOD = f"method inCode(float self, string code) => {_IN_CODE} + self * 0.0\n"


@pytest.mark.parametrize("body", [
    pytest.param(_IN_CODE_METHOD + 'price = close.inCode("USD")', id="method"),
    pytest.param(f'inCode(string code) => {_IN_CODE}\nprice = inCode("USD")', id="function"),
    pytest.param('price = request.security(syminfo.tickerid, "1", close, '
                 "currency = syminfo.currency)", id="written-out"),
    pytest.param('price = request.security(syminfo.tickerid, "1", close, barmerge.gaps_off, '
                 "barmerge.lookahead_off, false, currency.USD)", id="seventh-argument"),
    pytest.param('[price, top] = request.security(syminfo.tickerid, "1", [close, high], '
                 'currency = "USD")', id="tuple"),
])
def test_a_request_in_the_symbols_own_currency_gives_its_value(body):
    # Derived: the symbol is quoted in USD, so nothing is converted, and every close is 100.
    values, _ = _success(_run(body, "price")[-1])
    assert values == [100.0]


_ORDER = '\nif price > 0\n    strategy.entry("Long", strategy.long)'


def _no_rate(row):
    """The request that the order reads has no price: the run has no rate to JPY."""
    assert row[:2] == ["stop", _CODE] and row[2].startswith("request.security"), row


def test_a_request_in_another_currency_stops_the_run_where_it_is_evaluated():
    # Derived: runs of one and two bars never evaluate the request. Runs of
    # three and four bars do on their third, and the run has no rate.
    rows = _run(_IN_CODE_METHOD + 'price = bar_index == 2 ? close.inCode("JPY") : 1.0' + _ORDER,
                "price")
    assert [_success(row)[0] for row in rows[:2]] == [[1.0], [1.0]]
    for row in rows[2:]:
        _no_rate(row)


def test_a_request_in_another_currency_stops_the_run_in_an_arm_of_a_switch():
    # Derived: the arm is taken on the third bar, as the choice above.
    rows = _run('price = switch bar_index\n'
                '    2 => request.security(syminfo.tickerid, "1", close, currency = "JPY")\n'
                '    => 1.0' + _ORDER, "price")
    assert [_success(row)[0] for row in rows[:2]] == [[1.0], [1.0]]
    for row in rows[2:]:
        _no_rate(row)


def test_a_request_in_another_currency_stops_the_run_inside_a_request():
    # The outer timeframe differs from bar to bar, so the inner request has a context of its own.
    body = (f"inCode(string code) => {_IN_CODE}\n"
            "frame = str.tostring(1 + bar_index)\n"
            'price = request.security(syminfo.tickerid, frame, inCode("JPY"))' + _ORDER)
    _no_rate(_run(body, "price")[-1])
