"""``request.earnings`` / ``dividends`` / ``splits`` / ``financial`` read the
series TradingView returned per chart bar, recorded under the request's key.

Their values come from TradingView's own report-time and fiscal-period logic,
which PineForge does not model: the requests manifest records, per probe
chart, every bar TradingView answered non-na (``chart_open_ms,value``) under
``<fn>|<symbol>|<field-or-id>|<period-or->|gaps_<on|off>|lookahead_<on|off>``
(``formatRecordedKey``), and the engine replays it on
the chart bar that opens at that time (``recorded_series_value``).
A request whose value can reach a trade was a deferred refusal;
it now reads its series. The key's symbol is the string the run
passes (``syminfo.tickerid`` is the lane symbol); field constants, financial
id and period, ``gaps`` and ``lookahead`` are constants of the call. A
spelling no key names (a series or input field, a ``currency``) keeps the
deferred refusal, and a key the run was given no series for reads na where
it is bound and stops the run where it is read.

A PEAD-like synthetic strategy (``request.earnings`` actual and estimate,
gaps on, lookahead off) books TradingView's trades exactly on
external US-stock tapes (not shipped).
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp
from tests._e2e import chart_feed_head, skip_unless_e2e_env
from tests._requests import build, run, same, write_root
from tests.test_request_chosen_candles import MIDNIGHT, _runs


HEAD = '//@version=6\nstrategy("xe recorded", overlay = true)\n'
TRADE = ('if bar_index % 2 == 0 and v > 0\n    strategy.entry("L", strategy.long)\n'
         'if bar_index % 2 == 1\n    strategy.close("L")\n')
PINNED = "no data is pinned for this request, and its value was read"


@pytest.mark.parametrize("call, key", [
    ('request.earnings(syminfo.tickerid)', '"earnings|") + syminfo_.tickerid + '
     'std::string("|actual|-|gaps_off|lookahead_off"'),
    ('request.earnings(syminfo.tickerid, earnings.estimate, barmerge.gaps_on, '
     'barmerge.lookahead_on)', '"earnings|") + syminfo_.tickerid + '
     'std::string("|estimate|-|gaps_on|lookahead_on"'),
    ('request.dividends("NYSE:F", dividends.net, gaps = barmerge.gaps_on)',
     '"dividends|") + std::string("NYSE:F") + std::string("|net|-|gaps_on|lookahead_off"'),
    ('request.splits(syminfo.tickerid, splits.numerator, ignore_invalid_symbol = true)',
     '"splits|") + syminfo_.tickerid + std::string("|numerator|-|gaps_off|lookahead_off"'),
    ('request.financial(syminfo.tickerid, "TOTAL_SHARES_OUTSTANDING", "FQ", barmerge.gaps_on)',
     '"financial|") + syminfo_.tickerid + '
     'std::string("|TOTAL_SHARES_OUTSTANDING|FQ|gaps_on|lookahead_off"'),
])
def test_recorded_key_spellings(call, key):
    cpp = transpile(HEAD + f'v = {call}\n' + TRADE)
    # The key is computed where the request is evaluated, which sets the
    # request's flag; its reads test the flag.
    assert f"v = _pf_recorded((std::string({key})), _pf_rec_missing_0);" in cpp
    # Recorded missing reads retain provenance instead of classifying English.
    assert "if (_pf_rec_missing_0) _PF_NO_DATA_STOP" in cpp
    compile_cpp(cpp, label="recorded-key")


@pytest.mark.parametrize("call", [
    'request.earnings(syminfo.tickerid, earnings.actual, currency = currency.EUR)',
    'request.financial(syminfo.tickerid, input.string("REVENUE", "Id"), "FY")',
    'request.financial(syminfo.tickerid, "REVENUE", "YEARLY")',
])
def test_spelling_no_key_names_keeps_the_deferred_refusal(call):
    result = transpile_full(HEAD + f'v = {call}\n' + TRADE)
    assert any(d.message.endswith("no data is pinned for this request; the run stops with an "
                                  "error where its value is read.")
               for d in result["diagnostics"]), [d.message for d in result["diagnostics"]]
    assert "_pf_recorded(" not in result["cpp"]


# Twelve bars of 15 minutes: the k-th one closes at k, and the hour ends with the
# fourth, the eighth and the twelfth. The request gave 10 * k on the k-th bar.
QUARTERS = [(k, k, k, k) for k in range(1, 13)]
PAID = 'paid = request.dividends("PF:A")\n'
PAID_ON_EACH = (
    "static const std::int64_t opens[] = {%s};\n"
    "static const double amounts[] = {%s};\n"
    'strategy.set_recorded_series("dividends|PF:A|gross|-|gaps_off|lookahead_off", '
    "opens, amounts, 12);\n") % (
        ", ".join(f"{MIDNIGHT + k * 900_000}LL" for k in range(12)),
        ", ".join(f"{10 * k}.0" for k in range(1, 13)))
# With gaps a value stands on one bar of the chart only, here on the second.
PAID_ON_THE_SECOND = (
    "static const std::int64_t when[] = {%dLL};\n"
    "static const double amount[] = {5.0};\n"
    'strategy.set_recorded_series("dividends|PF:A|gross|-|gaps_on|lookahead_off", '
    "when, amount, 1);\n") % (MIDNIGHT + 900_000)
# The other share has 7 on each bar.
OTHER_SHARE = (
    "static const double others[] = {%s};\n"
    'strategy.set_recorded_series("dividends|PF:B|gross|-|gaps_off|lookahead_off", '
    "opens, others, 12);\n") % ", ".join(["7.0"] * 12)


def test_a_value_in_another_request_is_the_last_one_of_the_requested_bar():
    (read, stop), = _runs(PAID + '''once = request.dividends("PF:A", gaps = barmerge.gaps_on)
hourly = request.security(syminfo.tickerid, "60", paid)
hourlyOnce = request.security(syminfo.tickerid, "60", once)
''', "hourly hourlyOnce", PAID_ON_EACH + PAID_ON_THE_SECOND, bars=QUARTERS)
    assert stop == ""
    assert read == {
        "hourly": "na na na 40 40 40 40 80 80 80 80 120",
        "hourlyOnce": "na na na 5 5 5 5 na na na na na"}


def test_a_value_asked_for_inside_another_request_is_that_of_a_variable():
    # expectation corrected: a stop of the run -> the value, because TradingView gives there
    # what the request gives out of a variable. Recorded on hours, with lookahead, with gaps
    # and through a function on each of 154 chart bars, and on 471 five-minute bars.
    (read, stop), (_, missing) = _runs('''asked() => request.dividends("PF:A")
written = request.security(syminfo.tickerid, "60", request.dividends("PF:A"))
ahead = request.security("", "60", request.dividends("PF:A"), lookahead = barmerge.lookahead_on)
once = request.security(syminfo.tickerid, "60", request.dividends("PF:A", gaps = barmerge.gaps_on))
filled = request.security(syminfo.tickerid, "60", nz(request.dividends("PF:A")) + 1)
called = request.security(syminfo.tickerid, "60", nz(asked()) + 1)
within = array.sum(request.security_lower_tf(syminfo.tickerid, "5", request.dividends("PF:A")))
''', "written ahead once filled called within", PAID_ON_EACH + PAID_ON_THE_SECOND, "",
                                        bars=[(1, 1, 1, 1)] * 36, minutes=5)
    assert stop == ""
    # Three bars of five minutes make one of the chart.
    assert read == {
        "written": "na na na 40 40 40 40 80 80 80 80 120",
        "ahead": "40 40 40 40 80 80 80 80 120 120 120 120",
        "once": "na na na 5 5 5 5 na na na na na",
        "filled": "na na na 41 41 41 41 81 81 81 81 121",
        "called": "na na na 41 41 41 41 81 81 81 81 121",
        "within": "30 60 90 120 150 180 210 240 270 300 330 360"}
    # Without a recording there is no value to give.
    assert "request.dividends" in missing and PINNED in missing


@pytest.mark.parametrize("above, asked", [
    pytest.param("", "request.earnings(syminfo.tickerid)[1]", id="of the call itself"),
    pytest.param("g() => request.earnings(syminfo.tickerid)\n", "g()[1]", id="of a function"),
])
def test_an_earlier_value_of_such_a_call_keeps_the_deferred_refusal(above, asked):
    # Inside another request only the earlier value of a variable is recorded, but for a dividend.
    result = transpile_full(
        HEAD + above + f'v = request.security(syminfo.tickerid, "D", {asked})\n' + TRADE)
    assert any(d.message.endswith("no data is pinned for this request; the run stops with an "
                                  "error where its value is read.")
               for d in result["diagnostics"]), [d.message for d in result["diagnostics"]]
    assert "_pf_recorded" not in result["cpp"]


@pytest.mark.parametrize("gaps, lookahead, expected", [
    pytest.param("", "", "na na na 80 80 80 80 160 160 160 160 240", id="of each bar"),
    pytest.param("", ", lookahead = barmerge.lookahead_on",
                 "80 80 80 80 160 160 160 160 240 240 240 240", id="with lookahead"),
    pytest.param(", gaps = barmerge.gaps_on", "", "na na na 10 10 10 10 0 0 0 0 0", id="with gaps"),
])
def test_the_lines_of_a_request_find_the_value_that_its_expression_finds(gaps, lookahead, expected):
    # Only the chart knows whether its bar is new, so the call beside that gets lines of its
    # own, which run on the requested bars (pineforge_codegen/codegen/requested_run.py).
    body = f'''paid = request.dividends("PF:A"{gaps})
twice(float value) => value * 2
direct = request.security(syminfo.tickerid, "60", nz(twice(paid)){lookahead})
lines = request.security(syminfo.tickerid, "60", nz(twice(paid), barstate.isnew ? 0 : 1){lookahead})
askDirect() => request.security(syminfo.tickerid, "60", nz(twice(paid)){lookahead})
askLines() => request.security(syminfo.tickerid, "60", nz(twice(paid), barstate.isnew ? 0 : 1){lookahead})
directInside = askDirect()
linesInside = askLines()
'''
    names = "direct lines directInside linesInside"
    (read, stop), = _runs(body, names, PAID_ON_EACH + PAID_ON_THE_SECOND, bars=QUARTERS)
    assert stop == ""
    assert read == dict.fromkeys(names.split(), expected)
    # Both ways are in the program, beside the function that they ask.
    cpp = transpile(HEAD + body + "v = direct + lines + directInside + linesInside\n" + TRADE)
    in_lines = cpp.count("(_pf_requested_bar_ ? _pf_recorded_by_close(")
    assert in_lines and cpp.count("_pf_recorded_by_close(") > in_lines + 1


def test_a_request_inside_another_one_stands_beside_such_a_value_there():
    (read, stop), = _runs(PAID + '''before = request.security(syminfo.tickerid, "", close[1])
told = request.security(syminfo.tickerid, "60", nz(before, nz(paid) + (barstate.isnew ? 0 : 1)))
''', "told", PAID_ON_EACH, bars=QUARTERS)
    assert stop == ""
    # The first hour has none before it and takes 40. The hours close at 4 and 8.
    assert read == {"told": "na na na 40 40 40 40 4 4 4 4 8"}


# A request can run such a loop in lines of its own alone. It is given the open below, too.
DOUBLED = """doubled(float price) =>
    total = 0.0
    for part in array.from(price, open)
        total += part
    total
"""


@pytest.mark.parametrize("asked, expected", [
    pytest.param('told = request.security(syminfo.tickerid, "60", nz(twice()) + paid, '
                 "lookahead = barmerge.lookahead_on)\n",
                 "48 48 48 48 96 96 96 96 144 144 144 144", id="with lookahead"),
    pytest.param('rateOf(string code) => request.currency_rate(code, "JPY")\n'
                 'told = request.security(syminfo.tickerid, "60", nz(twice()) * rateOf("GBP"))\n',
                 "na na na 16 16 16 16 32 32 32 32 48", id="a rate that a function asks for"),
    pytest.param('told = 0.0\nfor period in array.from("30", "60")\n'
                 "    told += nz(request.security(syminfo.tickerid, period, paid))\n",
                 "0 20 20 80 80 100 100 160 160 180 180 240", id="a timeframe that a loop picks"),
    # The hours open at 1, 5 and 9. Twice that, and once more for the yen.
    pytest.param("method " + DOUBLED + 'told = request.security(syminfo.tickerid, "60", '
                 'open.doubled() * request.currency_rate("GBP", "JPY"))\n',
                 "na na na 4 4 4 4 20 20 20 20 36", id="a rate beside a method with a loop"),
    pytest.param(DOUBLED + 'told = request.security(syminfo.tickerid, "60", '
                 'nz(doubled(open)) * request.currency_rate("GBP", "JPY"))\n',
                 "na na na 4 4 4 4 20 20 20 20 36", id="a rate beside a function with a loop"),
    # Twice the open of the hour and its dividend.
    pytest.param("method " + DOUBLED + 'told = request.security(syminfo.tickerid, "60", '
                 'open.doubled() + request.dividends("PF:A"))\n',
                 "na na na 42 42 42 42 90 90 90 90 138",
                 id="a dividend beside a method with a loop"),
])
def test_such_a_value_leaves_its_request_on_the_requested_bars(asked, expected):
    # The hours close at 4, 8 and 12 and have the values 40, 80 and 120, the
    # half hours 20, 40 and so on. A pound is two yen here.
    rate = (f"const std::int64_t since = {MIDNIGHT}LL;\nconst double rate = 2.0;\n"
            'strategy.set_currency_rate_series("GBP", "JPY", &since, &rate, 1);\n')
    (read, stop), = _runs(PAID + "twice() => close * 2\n" + asked, "told",
                          PAID_ON_EACH + rate, bars=QUARTERS)
    assert stop == ""
    assert read == {"told": expected}


@pytest.mark.parametrize("symbol, owner", [
    pytest.param('input.symbol("PF:A", "Symbol")', "PF:A", id="an input"),
    pytest.param('input.string("PF", "Exchange") + ":A"', "PF:A", id="made of an input"),
    pytest.param("syminfo.tickerid", "PF:CHART", id="the symbol of the chart"),
    pytest.param('ticker.new("PF", "A")', "PF:A", id="a ticker id"),
])
def test_the_first_bar_of_a_request_knows_the_symbol_in_a_variable(symbol, owner):
    # The first bar of each request is worked out before the script's own lines run.
    (read, stop), = _runs(f'''symbol = {symbol}
paid = request.dividends(symbol)
same = request.security(syminfo.tickerid, "15", paid)
ahead = request.security(syminfo.tickerid, "60", paid, lookahead = barmerge.lookahead_on)
within = array.sum(request.security_lower_tf(syminfo.tickerid, "5", paid))
''', "same ahead within", PAID_ON_EACH.replace("PF:A", owner), bars=[(1, 1, 1, 1)] * 36, minutes=5)
    assert stop == ""
    # Three bars of five minutes make one of the chart.
    assert read == {
        "same": "10 20 30 40 50 60 70 80 90 100 110 120",
        "ahead": "40 40 40 40 80 80 80 80 120 120 120 120",
        "within": "30 60 90 120 150 180 210 240 270 300 330 360"}


EACH = "10 20 30 40 50 60 70 80 90 100 110 120"
HOURS = "40 40 40 40 80 80 80 80 120 120 120 120"


@pytest.mark.parametrize("asked, same, ahead", [
    pytest.param("inBlock", EACH, HOURS, id="made in a block"),
    pytest.param("byFunction", EACH, HOURS, id="made by a function"),
    pytest.param("pick()", EACH, HOURS, id="a function called in the request"),
    pytest.param("byPrice", "7 7 7 7 7 7 7 80 90 100 110 120",
                 "7 7 7 7 80 80 80 80 120 120 120 120", id="another share from a close of 8 on"),
    # expectation corrected: na on the first requested bar -> its value, because the lines that
    # fill the map run on each requested bar too.
    pytest.param("byMap", EACH, HOURS, id="out of a map of the script"),
])
def test_a_request_takes_the_symbol_of_its_own_bar(asked, same, ahead):
    # docs/reference/support-contracts.md, "Recorded requests": what such a request is given
    # is worked out on the requested bars too.
    (read, stop), = _runs(f'''wanted = input.string("A", "Share")
pick() => wanted == "A" ? "PF:A" : "PF:B"
inBlock = switch wanted
    "A" => "PF:A"
    => "PF:B"
byFunction = pick()
byPrice = close > 7 ? "PF:A" : "PF:B"
shares = map.new<string, string>()
map.put(shares, "A", "PF:A")
byMap = map.get(shares, "A")
paid = request.dividends({asked})
same = request.security(syminfo.tickerid, "15", paid)
ahead = request.security(syminfo.tickerid, "60", paid, lookahead = barmerge.lookahead_on)
''', "same ahead", PAID_ON_EACH + OTHER_SHARE, bars=QUARTERS)
    assert stop == ""
    assert read == {"same": same, "ahead": ahead}


def test_the_timeframes_of_a_loop_do_not_share_an_indicator_of_the_chart():
    # ``turn`` counts the bars it runs on: the first bar of each timeframe takes the other
    # share. The half hours after it have 40, 60, 80, 100 and 120, the hours 80 and 120.
    # expectation corrected: PF-E3111 -> these values, because the lines that lead to
    # ``paid`` run for each timeframe with an indicator and a map of its own: what such a
    # request is given is worked out on the requested bars (docs/reference/support-contracts.md,
    # "Recorded requests").
    (read, stop), = _runs('''shares = map.new<string, string>()
map.put(shares, "A", "PF:A")
map.put(shares, "B", "PF:B")
turn() => map.get(shares, ta.cum(1) > 1 ? "A" : "B")
paid = request.dividends(turn())
told = 0.0
for period in array.from("30", "60")
    told += nz(request.security(syminfo.tickerid, period, paid))
''', "told", PAID_ON_EACH + OTHER_SHARE, bars=QUARTERS)
    assert stop == ""
    assert read == {"told": "0 7 7 47 47 67 67 160 160 180 180 240"}


def test_an_earlier_value_in_another_request_is_that_of_the_requested_bar_before():
    # The half hours have 20, 40 and so on, the hours 40, 80 and 120, and each shows from its
    # last bar on.
    (read, stop), = _runs(PAID + '''before = request.security(syminfo.tickerid, "60", paid[1])
half = request.security(syminfo.tickerid, "30", paid[1])
filled = request.security(syminfo.tickerid, "60", nz(paid[1], 7))
change = request.security(syminfo.tickerid, "60", paid - paid[1])
later = request.security(syminfo.tickerid, "60", close > 5 ? paid[1] : 3.0)
''', "before half filled change later", PAID_ON_EACH, bars=QUARTERS)
    assert stop == ""
    assert read == {
        "before": "na na na na na na na 40 40 40 40 80",
        "half": "na na na 20 20 40 40 60 60 80 80 100",
        "filled": "na na na 7 7 7 7 40 40 40 40 80",
        "change": "na na na na na na na 40 40 40 40 40",
        "later": "na na na 3 3 3 3 40 40 40 40 80"}
    # A request that opens during the run gives the same.
    (opened, stop), = _runs(PAID + '''before = 0.0
half = 0.0
for period in array.from("30", "60")
    told = request.security(syminfo.tickerid, period, paid[1])
    if period == "30"
        half := told
    else
        before := told
''', "before half", PAID_ON_EACH, bars=QUARTERS)
    assert stop == ""
    assert opened == {"before": read["before"], "half": read["half"]}


def test_an_earlier_dividend_is_that_of_the_requested_bar_before_in_every_request():
    # expectation corrected: PF-E3125, and a stop of the run where the request itself has the
    # call -> the value, because TradingView gives it there. Recorded on hours with lookahead,
    # on hours with gaps, on hours that two hours read and in bars of five minutes, and on hours
    # out of a variable, a function and the call itself: from which bar of the chart on the
    # value and the one before it stand.
    (read, stop), = _runs(PAID + '''once = request.dividends("PF:A", gaps = barmerge.gaps_on)
asked() => request.dividends("PF:A")
twice = paid * 2
written = request.security(syminfo.tickerid, "60", request.dividends("PF:A")[1])
called = request.security(syminfo.tickerid, "60", asked()[1])
ahead = request.security(syminfo.tickerid, "60", paid[1], lookahead = barmerge.lookahead_on)
writtenAhead = request.security("", "60", request.dividends("PF:A")[1], lookahead = barmerge.lookahead_on)
twiceAhead = request.security(syminfo.tickerid, "60", twice[1], lookahead = barmerge.lookahead_on)
pickedAhead = 0.0
for period in array.from("30", "60")
    pickedAhead := request.security(syminfo.tickerid, period, paid[1], lookahead = barmerge.lookahead_on)
onceBefore = request.security(syminfo.tickerid, "60", once[1])
onceAhead = request.security(syminfo.tickerid, "60", once[1], lookahead = barmerge.lookahead_on)
first = array.get(request.security_lower_tf(syminfo.tickerid, "5", paid[1]), 0)
writtenFirst = array.get(request.security_lower_tf(syminfo.tickerid, "5", request.dividends("PF:A")[1]), 0)
second = array.get(request.security_lower_tf(syminfo.tickerid, "5", paid[1]), 1)
onceSecond = array.get(request.security_lower_tf(syminfo.tickerid, "5", once[1]), 1)
inside = request.security(syminfo.tickerid, "120", request.security(syminfo.tickerid, "60", paid[1]))
hourly = request.security(syminfo.tickerid, "60", paid[1])
throughVariable = request.security(syminfo.tickerid, "120", hourly)
''', "written called ahead writtenAhead twiceAhead pickedAhead onceBefore onceAhead first "
     "writtenFirst second onceSecond inside throughVariable",
                          PAID_ON_EACH + PAID_ON_THE_SECOND, bars=[(1, 1, 1, 1)] * 36, minutes=5)
    assert stop == ""
    # Three bars of five minutes make one of the chart, and the hours close at 4, 8 and 12.
    assert read == {
        **dict.fromkeys(("written", "called"), "na na na na na na na 40 40 40 40 80"),
        **dict.fromkeys(("ahead", "writtenAhead", "pickedAhead"),
                        "na na na na 40 40 40 40 80 80 80 80"),
        "twiceAhead": "na na na na 80 80 80 80 160 160 160 160",
        "onceBefore": "na na na na na na na 5 5 5 5 na",
        "onceAhead": "na na na na 5 5 5 5 na na na na",
        **dict.fromkeys(("first", "writtenFirst"), "na 10 20 30 40 50 60 70 80 90 100 110"),
        "second": "10 20 30 40 50 60 70 80 90 100 110 120",
        "onceSecond": "na 5 na na na na na na na na na na",
        **dict.fromkeys(("inside", "throughVariable"), "na na na na na na na 40 40 40 40 40")}


def test_an_earlier_value_of_a_rate_is_that_of_the_requested_bar_before():
    # A pound is two yen, three from 1:00 on and five from 2:00 on. The value is the same whether
    # a variable holds the rate, the expression asks for it or a loop picks the timeframe.
    rates = (f"const std::int64_t since[] = {{{MIDNIGHT}LL, {MIDNIGHT + 3_600_000}LL, "
             f"{MIDNIGHT + 7_200_000}LL}};\nconst double yen[] = {{2.0, 3.0, 5.0}};\n"
             'strategy.set_currency_rate_series("GBP", "JPY", since, yen, 3);\n')
    (read, stop), = _runs('''rate = request.currency_rate("GBP", "JPY")
held = request.security(syminfo.tickerid, "60", rate[1])
asked = request.security(syminfo.tickerid, "60", request.currency_rate("GBP", "JPY")[1])
picked = 0.0
for period in array.from("30", "60")
    picked := request.security(syminfo.tickerid, period, request.currency_rate("GBP", "JPY")[1])
''', "held asked picked", rates, bars=QUARTERS)
    assert stop == ""
    assert read == dict.fromkeys(("held", "asked", "picked"), "na na na na na na na 2 2 2 2 3")


def test_an_earlier_value_without_a_recording_stops_the_run_only_where_it_is_read():
    (unread, on), (read, stop) = _runs(
        'limit = input.float(100, "Limit")\n' + PAID
        + 'later = request.security(syminfo.tickerid, "60", close > limit ? paid[1] : 3.0)\n',
        "later", "", 'strategy.set_input("Limit", "5");', bars=QUARTERS)
    assert (unread, on) == ({"later": "na na na 3 3 3 3 3 3 3 3 3"}, "")
    # The second hour closes at 8.
    assert read == {"later": "na na na 3 3 3 3"}
    assert "request.dividends" in stop and PINNED in stop


EARNED = 'told = request.earnings("PF:A")\n'
TWICE = 'twice = request.currency_rate("GBP", "JPY") * 2\n'
RATE_OF = 'rateOf(string code) => request.currency_rate(code, "JPY")\n'


@pytest.mark.parametrize("above, asked", [
    pytest.param(EARNED, 'request.security(syminfo.tickerid, "60", told[1], '
                         "lookahead = barmerge.lookahead_on)", id="lookahead"),
    pytest.param('told = request.splits("PF:A", splits.denominator, barmerge.gaps_on)\n',
                 'request.security(syminfo.tickerid, "60", told[1])', id="gaps"),
    pytest.param('told = request.financial("PF:A", "TOTAL_REVENUE", "FQ")\n',
                 'array.sum(request.security_lower_tf(syminfo.tickerid, "5", told[1]))',
                 id="bars within one of the chart"),
    pytest.param('rate = request.currency_rate("GBP", "JPY")\n',
                 'request.security(syminfo.tickerid, "60", rate[1], '
                 "lookahead = barmerge.lookahead_on)", id="a rate with lookahead"),
    # expectation corrected: the chart's own earlier rate -> PF-E3125, because a built-in call
    # around the same value gives it no recording either.
    pytest.param('rate = request.currency_rate("GBP", "JPY")\n',
                 'request.security(syminfo.tickerid, "60", nz(rate[1]), '
                 "lookahead = barmerge.lookahead_on)", id="a rate with lookahead in a call"),
    pytest.param('rate = request.currency_rate("GBP", "JPY")\n',
                 'array.sum(request.security_lower_tf(syminfo.tickerid, "5", nz(rate[1])))',
                 id="a rate within a bar of the chart in a call"),
    pytest.param(EARNED, 'request.security(syminfo.tickerid, "120", '
                         'request.security(syminfo.tickerid, "60", told[1]))',
                 id="inside another request"),
    pytest.param(EARNED + 'hourly = request.security(syminfo.tickerid, "60", told[1])\n',
                 'request.security(syminfo.tickerid, "120", hourly)', id="read by another request"),
    pytest.param('code = "GBP"\n', 'request.security(syminfo.tickerid, "60", '
                 'request.currency_rate(code, "JPY")[1], lookahead = barmerge.lookahead_on)',
                 id="a rate with lookahead, asked for in the request"),
    pytest.param('code = "GBP"\n', 'array.sum(request.security_lower_tf(syminfo.tickerid, "5", '
                 'request.currency_rate(code, "JPY")[1]))',
                 id="a rate within a bar of the chart, asked for in the request"),
    pytest.param('code = "GBP"\n', 'request.security(syminfo.tickerid, "120", request.security('
                 'syminfo.tickerid, "60", request.currency_rate(code, "JPY")[1]))',
                 id="a rate inside another request, asked for there"),
    # expectation corrected: a number -> PF-E3125, because what a variable's own past has no
    # recording for has none in a calculation or a function either.
    pytest.param(TWICE, 'request.security(syminfo.tickerid, "60", twice[1], '
                        "lookahead = barmerge.lookahead_on)", id="a calculation with a rate"),
    pytest.param(TWICE, 'request.security(syminfo.tickerid, "120", '
                        'request.security(syminfo.tickerid, "60", nz(twice[1])))',
                 id="a calculation with a rate inside another request"),
    pytest.param(TWICE + "earlier() => twice[1]\n", 'request.security(syminfo.tickerid, "60", '
                 "earlier(), lookahead = barmerge.lookahead_on)",
                 id="a function that reads it"),
    pytest.param(RATE_OF, 'request.security(syminfo.tickerid, "60", rateOf("GBP")[1], '
                          "lookahead = barmerge.lookahead_on)", id="a function that gives a rate"),
    pytest.param(RATE_OF, "array.sum(request.security_lower_tf(syminfo.tickerid, "
                          '"5", rateOf("GBP")[1]))',
                 id="a function that gives a rate within a bar of the chart"),
])
def test_an_earlier_value_that_no_chart_bar_tells_is_refused(above, asked):
    # A value stands for each bar of the chart. The requested bar is worked out before
    # its last one or for a bar of another request, the value stands on an earlier one,
    # or none has it.
    with pytest.raises(CompileError) as refused:
        transpile(HEAD + above + f"v = {asked}\n" + TRADE)
    assert [(d.code, d.location.line) for d in refused.value.diagnostics] == [("PF-E3125", 4)]


def _told_on_each(key: str) -> tuple[str, str, str]:
    """PAID_ON_EACH for another request, and what the test below reads of it."""
    return (PAID_ON_EACH.replace("dividends|PF:A|gross|-", key),
            "na na na na na na na 40 40 40 40 80", "10 20 30 40 50 60 70 80 90 100 110 120")


# A pound is two yen, three from 1:00 on and five from 2:00 on.
POUNDS = (f"const std::int64_t since[] = {{{MIDNIGHT}LL, {MIDNIGHT + 3_600_000}LL, "
          f"{MIDNIGHT + 7_200_000}LL}};\nconst double yen[] = {{2.0, 3.0, 5.0}};\n"
          'strategy.set_currency_rate_series("GBP", "JPY", since, yen, 3);\n',
          "na na na na na na na 2 2 2 2 3", "2 2 2 2 3 3 3 3 5 5 5 5")


@pytest.mark.parametrize("call, told", [
    pytest.param('request.earnings("PF:A")',
                 _told_on_each("earnings|PF:A|actual|-"), id="earnings"),
    pytest.param('request.splits("PF:A", splits.denominator)',
                 _told_on_each("splits|PF:A|denominator|-"), id="splits"),
    pytest.param('request.financial("PF:A", "TOTAL_REVENUE", "FQ")',
                 _told_on_each("financial|PF:A|TOTAL_REVENUE|FQ"), id="financial"),
    pytest.param('request.currency_rate("GBP", "JPY")', POUNDS, id="currency rate"),
])
def test_the_way_out_of_a_refused_earlier_value_runs(call, told):
    # Each refused script becomes one that runs by the words of the hint alone.
    way_out = ("Ask for the earlier value in a request.security() of its own, without lookahead "
               "and without gaps in either request. Use its result on the chart, not in another "
               "request.")
    series, hourly, finer = told
    held = f"told = {call}\n"
    refused = [
        (held, 'request.security(syminfo.tickerid, "60", told[1], '
               'lookahead = barmerge.lookahead_on)'),
        (held, 'array.sum(request.security_lower_tf(syminfo.tickerid, "5", told[1]))'),
        (held, 'request.security(syminfo.tickerid, "120", '
               'request.security(syminfo.tickerid, "60", told[1]))')]
    if "currency_rate" not in call:
        refused.append((held.replace(")\n", ", gaps = barmerge.gaps_on)\n"),
                        'request.security(syminfo.tickerid, "60", told[1])'))
    for above, asked in refused:
        with pytest.raises(CompileError) as stop:
            transpile(HEAD + above + f"v = {asked}\n" + TRADE)
        assert [(d.code, d.hint) for d in stop.value.diagnostics] == [("PF-E3125", way_out)], asked
    (read, stop), = _runs(held + '''hourly = request.security(syminfo.tickerid, "60", told[1])
finer = request.security(syminfo.tickerid, "5", told[1])
''', "hourly finer", series, bars=[(1, 1, 1, 1)] * 36, minutes=5)
    assert stop == ""
    assert read == {"hourly": hourly, "finer": finer}


def test_display_only_request_stays_na():
    cpp = transpile(HEAD + 'v = request.earnings(syminfo.tickerid)\nplot(v)\n'
                    'if bar_index % 2 == 0\n    strategy.entry("L", strategy.long)\n')
    assert "_pf_recorded" not in cpp


def _chart(engine, base, bars=120):
    feed = chart_feed_head(engine, base, bars)
    return feed, [int(line.split(",", 1)[0]) for line in feed.read_text().splitlines()[1:]]


def test_recorded_values_land_on_their_chart_bars(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_recorded")
    feed, opens = _chart(engine, base)
    rows = [(opens[7], 1.65), (opens[40], -0.25), (opens[41], 2.5)]
    key = "earnings|BINANCE:ETHUSDT|actual|-|gaps_on|lookahead_off"
    work = base / "xe-recorded"
    build("// @pf-trace pf_v=v\n" + HEAD
          + 'v = request.earnings(syminfo.tickerid, earnings.actual, barmerge.gaps_on)\n'
          + TRADE, work)
    result = run(engine, work, feed, write_root(base, "xe-recorded", "BINANCE:ETHUSDT", "15",
                                               recorded={key: rows}))
    assert result.ok, result.error
    by_open = dict(rows)
    for chart_open in opens:
        assert same(result.trace[chart_open]["pf_v"], by_open.get(chart_open, float("nan")))
    # The key's symbol is the chart's: another chart reads another key.
    result = run(engine, work, feed, write_root(base / "f", "xe-recorded", "NYSE:F", "15",
                                               recorded={key: rows}), tickerid="NYSE:F")
    assert not result.ok and PINNED in result.error


def test_header_only_tape_reads_na_throughout(tmp_path_factory):
    """TradingView answers na on every bar (a crypto chart's earnings): the
    capture records a tape with no row, and the run reads na and books its
    trades without the value."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_recorded_empty")
    feed, opens = _chart(engine, base)
    key = "earnings|BINANCE:ETHUSDT|actual|-|gaps_off|lookahead_off"
    work = base / "xe-recorded-empty"
    build("// @pf-trace pf_v=v\n" + HEAD + 'v = request.earnings(syminfo.tickerid)\n'
          + 'if bar_index % 2 == 0 and (na(v) or v > 0)\n    strategy.entry("L", strategy.long)\n'
          + 'if bar_index % 2 == 1\n    strategy.close("L")\n', work)
    result = run(engine, work, feed, write_root(base, "xe-recorded-empty", "BINANCE:ETHUSDT",
                                               "15", recorded={key: []}))
    assert result.ok, result.error
    assert all(values["pf_v"] != values["pf_v"] for values in result.trace.values())
    assert result.trades.count(b"Entry long") > 0


def test_missing_tape_stops_the_run_only_where_read(tmp_path_factory):
    """No series installed: binding the request is no read, so a script
    reading it only under an input left off runs; turned on, the run stops
    with the request named."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_recorded_missing")
    feed, _ = _chart(engine, base)
    work = base / "xe-recorded-missing"
    build(HEAD + 'useEps = input.bool(false, "EPS")\n'
          'v = request.earnings(syminfo.tickerid)\n'
          'if bar_index % 2 == 0 and (not useEps or v > 0)\n    strategy.entry("L", strategy.long)\n'
          'if bar_index % 2 == 1\n    strategy.close("L")\n', work)
    assert run(engine, work, feed, None).ok
    result = run(engine, work, feed, None, inputs={"EPS": "true"}, tag="eps")
    assert not result.ok
    assert ("request.earnings(syminfo.tickerid) at line 4: " + PINNED) in result.error


@pytest.mark.parametrize("body", [
    # A helper's parameter, then a local, shadowing the global the key reads.
    'g(sym) => e > sym\nif g(1.0)\n    strategy.entry("L", strategy.long)\n',
    'f() =>\n    sym = 5.0\n    e > sym\nif f()\n    strategy.entry("L", strategy.long)\n',
])
def test_key_is_computed_where_the_request_is_evaluated(body):
    """A read of ``e`` tests the flag the request set where it was evaluated:
    it re-rendered the key in the read's scope, where ``sym`` named a float
    (the C++ did not compile)."""
    cpp = transpile(HEAD + 'sym = "NASDAQ:AAPL"\ne = request.earnings(sym)\n' + body)
    assert cpp.count('std::string("earnings|")') == 1
    compile_cpp(cpp, label="recorded-key-scope")


def test_read_in_a_helper_reads_the_key_the_request_was_evaluated_with(tmp_path_factory):
    """``f(sym) => e > 0 and sym != ""`` called with another symbol: the read
    of ``e`` checked that symbol's key, a false stop without its series."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_recorded_scope")
    feed, opens = _chart(engine, base)
    key = "earnings|PF:A|actual|-|gaps_off|lookahead_off"
    work = base / "xe-recorded-scope"
    build(HEAD + 'sym = "PF:A"\ne = request.earnings(sym)\nf(sym) => e > 0 and sym != ""\n'
          'if bar_index % 2 == 0 and f("PF:B")\n    strategy.entry("L", strategy.long)\n'
          'if bar_index % 2 == 1\n    strategy.close("L")\n', work)
    rows = [(t, 1.0) for t in opens[::2]]
    result = run(engine, work, feed, write_root(base, "xe-recorded-scope", "BINANCE:ETHUSDT",
                                               "15", recorded={key: rows}))
    assert result.ok, result.error
    assert result.trades.count(b"Entry long") > 0
    result = run(engine, work, feed, None, tag="none")
    assert not result.ok and PINNED in result.error
