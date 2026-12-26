"""A request whose ticker id chooses its candles reads the chosen ones.

``request.security(useHA ? ticker.heikinashi(id) : id, ...)`` reads Heikin-Ashi
candles where the choice takes them and plain ones elsewhere, also when the
choice changes from bar to bar. A request that can't be run on the candles its
id asks for stops the run.

The bars are made up. A Heikin-Ashi close is the mean of a bar's four prices,
its open the middle of the last candle's body; the first open is the middle of
its own bar's body.
"""

import json
import re

import pytest

from pineforge_codegen import transpile, transpile_with_request_inventory
from tests._compile import run_emitted_tu
from tests._own_lines import no_own_lines
from tests.test_declared_scalar_assignments import _refusal
from tests.test_external_requests import PINNED
from tests.test_strategy_capabilities import emitted_confirmed_receipt
from tests.test_table_receiver_types import HEADER


# Open, high, low and close of three 15-minute bars from midnight.
CHART = ((100, 104, 99, 101), (101, 105, 98, 102), (102, 106, 97, 103))
MIDNIGHT = 1_743_465_600_000
# ``open`` on those bars and on their candles, which close at 101, 101.5 and 102.
PLAIN = "100 101 102"
CANDLES = "100.5 100.75 101.125"
# ``moves`` takes the candles from the second bar on.
MOVES = "100 100.75 101.125"

HEAD = HEADER + '''useHA = input.bool(true, "HA")
moves = close > 101
plainId = syminfo.tickerid
candleId = ticker.heikinashi(syminfo.tickerid)
'''
CHOSEN = "useHA ? candleId : plainId"
MOVING = "moves ? candleId : plainId"
NO_CANDLES = 'strategy.set_input("HA", "false");'

DRIVER = r'''
#include <iostream>
#include <vector>

void show(double value) {
    if (pineforge::is_na(value)) std::cout << "na";
    else std::cout << value;
}

template <typename Value>
void show(const std::vector<Value>& values) {
    const char* gap = "";
    for (const Value& value : values) {
        std::cout << gap;
        show(value);
        gap = ",";
    }
}

struct Chart : GeneratedStrategy {
    Chart() {
        syminfo_.tickerid = "PF:CHART";
        syminfo_.ticker = "CHART";
    }
    void on_source_bar(const pineforge::Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        SHOW
        std::cout << '\n';
    }
};

template <typename Setup>
void run(Setup setup) {
    Chart strategy;
    setup(strategy);
    pineforge::Bar bars[] = {BARS};
    std::string stop;
    try {
        strategy.run(bars, static_cast<int>(sizeof(bars) / sizeof(bars[0])), "MINUTES", "15");
        stop = strategy.last_error();
    } catch (const std::exception& error) {
        stop = error.what();
    }
    std::cout << "stop: " << stop << '\n';
}

int main() {
    RUNS
}
'''


def _runs(body: str, names: str, *setups: str, bars=CHART, minutes: int = 15,
          lists: bool = False) -> list[tuple[dict[str, str], str]]:
    """What ``names`` hold on the bars of each run, and why the run stopped."""
    shown = names.split()
    # Each value places an order, so it has to come from real bars.
    orders = "" if lists else "".join(
        f'if {name} > 0\n    strategy.entry("{name}", strategy.long)\n' for name in shown)
    table = ", ".join(
        "{%s.0, 10.0, %dLL}" % (".0, ".join(map(str, bar)), MIDNIGHT + i * minutes * 60_000)
        for i, bar in enumerate(bars))
    driver = DRIVER
    for word, text in {
        "SHOW": " ".join(f"show({name}); std::cout << '\\t';" for name in shown),
        "BARS": table,
        "MINUTES": str(minutes),
        "RUNS": "\n    ".join(f"run([](Chart& strategy) {{ {setup} }});"
                              for setup in setups or ("",)),
    }.items():
        driver = driver.replace(word, text)
    out = run_emitted_tu(transpile(HEAD + body + orders), driver, opt="-O0",
                         label="chosen candles")
    runs, rows = [], []
    for line in out.splitlines():
        if line.startswith("stop: "):
            runs.append(({name: " ".join(values) for name, values in zip(shown, zip(*rows))},
                         line.removeprefix("stop: ")))
            rows = []
        else:
            rows.append(line.split("\t"))
    return runs


def _read(body: str, names: str, **options) -> dict[str, str]:
    (values, stop), = _runs(body, names, **options)
    assert stop == ""
    return values


def test_an_input_chooses_the_candles():
    body = ('seen = request.security('
            'useHA ? ticker.heikinashi(syminfo.tickerid) : syminfo.tickerid, "15", open)\n')
    assert _runs(body, "seen", "", NO_CANDLES) == [({"seen": CANDLES}, ""), ({"seen": PLAIN}, "")]


def test_a_choice_that_moves_reads_the_candles_of_its_bar():
    assert _read(f'''held = {MOVING}
later = plainId
if moves
    later := candleId
undo = candleId
if not moves
    undo := plainId
direct = request.security({MOVING}, "15", open)
byName = request.security(held, "15", open)
rewritten = request.security(later, "15", open)
undone = request.security(undo, "15", open)
plainOpen = request.security(plainId, "15", open)
candleOpen = request.security(candleId, "15", open)
''', "direct byName rewritten undone plainOpen candleOpen") == {
        "direct": MOVES, "byName": MOVES, "rewritten": MOVES, "undone": MOVES,
        "plainOpen": PLAIN, "candleOpen": CANDLES}


@pytest.mark.parametrize("body, expected", [
    pytest.param("undo = candleId", CANDLES, id="copy"),
    pytest.param("firstId = candleId\nundo = firstId", CANDLES, id="second-copy"),
    pytest.param("var undo = candleId", CANDLES, id="persistent"),
    pytest.param("makeId() => ticker.heikinashi(syminfo.tickerid)\n"
                 "made = makeId()\nundo = made", CANDLES, id="returned"),
    pytest.param("ids = array.from(candleId)\nundo = array.get(ids, 0)", CANDLES, id="array"),
    # Only inherit takes the donor's candle type. The other three give plain ids.
    pytest.param("made = ticker.new(ticker=syminfo.ticker, prefix=syminfo.prefix)\n"
                 "undo = made", PLAIN, id="new"),
    pytest.param("made = ticker.modify(tickerid=syminfo.tickerid)\nundo = made",
                 PLAIN, id="modify"),
    pytest.param("made = ticker.inherit(candleId, syminfo.tickerid)\nundo = made",
                 CANDLES, id="inherit"),
    pytest.param("made = ticker.standard(candleId)\nundo = made", PLAIN, id="standard"),
])
def test_a_request_reads_the_id_a_copy_holds(body, expected):
    assert _read(body + '\nseen = request.security(undo, "15", open)\n', "seen") == {
        "seen": expected}


def test_copies_can_change_from_either_kind_of_candle():
    # The first bar takes the candles; the next two take the plain opens.
    assert _read('''undo = candleId
if moves
    undo := plainId
applyId = plainId
if not moves
    applyId := candleId
removed = request.security(undo, "15", open)
added = request.security(applyId, "15", open)
''', "removed added") == {"removed": "100.5 101 102", "added": "100.5 101 102"}


def test_a_copied_id_is_text_in_calls_and_history():
    # The id is nonempty and constant. Only the first bar has no previous id.
    assert _read('''passId(id) => id
asText(string id) => id
fixed(simple string id) => id
sizeOf(float value) => 0
sizeOf(string value) => str.length(value)
string named = ticker.heikinashi(syminfo.tickerid)
var string kept = ticker.heikinashi(syminfo.tickerid)
undo = candleId
same = candleId == undo ? 1 : 0
nonempty = str.length(undo) > 0 ? 1 : 0
previous = undo[1] == candleId ? 1 : 0
passed = passId(undo) == named and asText(undo) == kept and fixed(undo) == named ? 1 : 0
selected = sizeOf(undo) > 0 ? 1 : 0
''', "same nonempty previous passed selected") == {
        "same": "1 1 1", "nonempty": "1 1 1", "previous": "0 1 1",
        "passed": "1 1 1", "selected": "1 1 1"}


def test_a_ticker_id_cannot_initialize_a_float():
    # A ticker id gets the same diagnostic as any other string expression.
    assert _refusal("float x = ticker.standard(syminfo.tickerid)") == _refusal(
        "float x = str.tostring(close)")


def test_an_if_and_a_switch_choose_the_candles():
    assert _read('''ifId = if moves
    candleId
else
    plainId
switchId = switch
    moves => candleId
    => plainId
wrapped = plainId
if moves
    wrapped := ticker.heikinashi(wrapped)
byIf = request.security(ifId, "15", open)
bySwitch = request.security(switchId, "15", open)
byWrap = request.security(wrapped, "15", open)
''', "byIf bySwitch byWrap") == {"byIf": MOVES, "bySwitch": MOVES, "byWrap": MOVES}


def test_a_function_reads_the_candles_its_id_names():
    assert _read(f'''pick(id) => request.security(id, "15", open)
through(id) => pick(id)
own() =>
    id = {MOVING}
    request.security(id, "15", open)
ownLater() =>
    id = plainId
    if moves
        id := candleId
    request.security(id, "15", open)
argument = pick({MOVING})
plainOpen = pick(plainId)
candleOpen = through(candleId)
localId = own()
localLater = ownLater()
''', "argument plainOpen candleOpen localId localLater") == {
        "argument": MOVES, "plainOpen": PLAIN, "candleOpen": CANDLES,
        "localId": MOVES, "localLater": MOVES}


def test_a_tuple_and_a_timeframe_that_moves_follow_the_choice():
    # The third bar asks for 30 minutes. The first two bars fill such a bar,
    # which opens at 100 and closes at 102: its candle opens at 101. Only the
    # run knows the timeframes that ``anyTf`` can take.
    assert _read(f'''id = {MOVING}
tf = bar_index == 2 ? "30" : "15"
anyTf = str.tostring(15 + 15 * math.floor(bar_index / 2))
[openOf, closeOf] = request.security(id, "15", [open, close])
wide = request.security(id, tf, open)
anyWide = request.security(id, anyTf, open)
plainWide = request.security(plainId, tf, open)
candleWide = request.security(candleId, tf, open)
''', "openOf closeOf wide anyWide plainWide candleWide") == {
        "openOf": MOVES, "closeOf": "101 101.5 102",
        "wide": "100 100.75 101", "anyWide": "100 100.75 101",
        "plainWide": "100 101 100", "candleWide": "100.5 100.75 101"}


LOWER_ORDER = '''if a.size() > 0 and a.last() > a.first()
    strategy.entry("L", strategy.long)
'''


@pytest.mark.parametrize("body", [
    pytest.param('a = request.security_lower_tf({symbol}, "1", close)\n', id="inline"),
    pytest.param('held = {symbol}\na = request.security_lower_tf(held, "1", close)\n', id="name"),
    pytest.param('prices(id) => request.security_lower_tf(id, "1", close)\n'
                 'a = prices({symbol})\n', id="argument"),
])
def test_lower_timeframe_passes_the_named_candle_to_the_expression(body):
    def program(symbol):
        return transpile(HEADER + body.format(symbol=symbol) + LOWER_ORDER)

    plain = program("syminfo.tickerid")
    candles = program("ticker.heikinashi(syminfo.tickerid)")
    # The engine delivers plain bars in both cases. Only the second request
    # should form a candle before the expression reads the bar's close.
    assert "_eval_security_0(bar, is_complete);" in plain
    assert "_pf_heikinashi_bar(" not in plain
    assert "_eval_security_0(_pf_heikinashi_bar(bar, _sec0_ha_open, _sec0_ha_close)" in candles


@pytest.mark.parametrize("choice", [MOVING, CHOSEN], ids=["bar", "input"])
def test_lower_timeframe_selects_between_two_arrays_at_the_read(choice):
    cpp = transpile(HEAD + f'a = request.security_lower_tf({choice}, "1", close)\n' + LOWER_ORDER)
    # Both histories must advance even when the other array is selected.
    assert "_eval_security_0(bar, is_complete);" in cpp
    assert "_eval_security_1(_pf_heikinashi_bar(bar, _sec1_ha_open, _sec1_ha_close)" in cpp
    assert re.search(r"_pf_is_heikinashi\(.*\) \? .*_req_sec_lower_tf_1.* : .*_req_sec_lower_tf_0", cpp)


def test_lower_timeframe_does_not_substitute_another_symbols_plain_feed():
    def program(donor):
        symbol = f'ticker.inherit({donor}, "PF:OTHER")'
        return transpile(HEAD + f'a = request.security_lower_tf({symbol}, "1", close)\n' + LOWER_ORDER)

    # As for request.security, the other symbol's plain feed can satisfy
    # the plain id only. The inherited id keeps the donor's candle type.
    feed = 'register_security_lower_tf_eval(0, _pf_symbol, "1", input_tf_);'
    assert feed in program("plainId")
    candles = program("candleId")
    assert feed not in candles
    assert "} else {\n                _pf_sec_missing_0 = true;" in candles


def test_lower_timeframe_closes_can_rise_while_plain_closes_fall():
    # Three 5-minute bars in one chart bar. Their four prices add up to
    # 400, 404 and 408, so the Heikin-Ashi closes are 100, 101 and 102.
    # The first open is (100 + 104) / 2 = 102. Each next open is the
    # midpoint of the preceding candle's body: 101, then 101 again.
    bars = ((100, 106, 90, 104), (104, 106, 92, 102), (102, 110, 96, 100))
    body = '''a = request.security_lower_tf(ticker.heikinashi(syminfo.tickerid), "5", close)
plainCloses = request.security_lower_tf(syminfo.tickerid, "5", close)
candleOpens = request.security_lower_tf(candleId, "5", open)
'''
    assert _read(body + LOWER_ORDER, "a plainCloses candleOpens", bars=bars, minutes=5, lists=True) == {
        "a": "100,101,102", "plainCloses": "104,102,100", "candleOpens": "102,101,101"}


def test_a_lower_timeframe_reads_the_candles_its_id_names():
    # Nine 5-minute bars make three on the chart, which close at 99, 105 and 103.
    bars = ((99, 110, 98, 101), (102, 106, 99, 105), (105, 106, 90, 99),
            (99, 115, 99, 107), (107, 108, 87, 102), (101, 109, 101, 105),
            (105, 106, 90, 95), (95, 119, 95, 111), (111, 112, 90, 103))
    assert _read(f'''id = {MOVING}
plainOpens = request.security_lower_tf(plainId, "5", open)
candleOpens = request.security_lower_tf(candleId, "5", open)
chosenOpens = request.security_lower_tf(id, "5", open)
[bothOpens, bothCloses] = request.security_lower_tf(id, "5", [open, close])
''', "plainOpens candleOpens chosenOpens bothOpens bothCloses",
                 bars=bars, minutes=5, lists=True) == {
        "plainOpens": "99,102,105 99,107,101 105,95,111",
        "candleOpens": "100,101,102 101,103,102 103,101,103",
        "chosenOpens": "99,102,105 101,103,102 103,101,103",
        "bothOpens": "99,102,105 101,103,102 103,101,103",
        "bothCloses": "101,105,99 105,101,104 99,105,104"}


def test_the_ticker_functions_keep_or_drop_the_choice():
    # ``ticker.standard`` gives the plain id, ``ticker.inherit`` an id like its
    # first one, and the ticker in an id has five letters either way.
    body = f'''id = {CHOSEN}
standardOpen = request.security(ticker.standard(id), "15", open)
inheritedOpen = request.security(ticker.inherit(id, syminfo.tickerid), "15", open)
letters = str.length(syminfo.ticker(id))
'''
    # So it has on a chart whose own id carries data settings.
    settings = (r'strategy.set_syminfo_string("tickerid", '
                r'"={\"session\":\"extended\",\"symbol\":\"PF:CHART\"}");')
    chosen = [({"standardOpen": PLAIN, "inheritedOpen": CANDLES, "letters": "5 5 5"}, ""),
              ({"standardOpen": PLAIN, "inheritedOpen": PLAIN, "letters": "5 5 5"}, "")]
    assert _runs(body, "standardOpen inheritedOpen letters", "", NO_CANDLES,
                 settings, settings + NO_CANDLES) == chosen * 2


@pytest.mark.parametrize("chart", ["PF:CHART", '={"session":"extended","symbol":"PF:CHART"}'])
def test_a_recorded_request_is_keyed_by_the_id_without_its_candles(chart):
    # docs/reference/support-contracts.md: the key's symbol is the string the run
    # passes. The candles that the id names are no part of it.
    key = f"dividends|{chart}|gross|-|gaps_off|lookahead_off"
    setup = (f'strategy.set_syminfo_string("tickerid", {json.dumps(chart)});\n'
             f"static const std::int64_t opens[] = {{{MIDNIGHT}LL}};\n"
             "static const double amounts[] = {0.25};\n"
             f"strategy.set_recorded_series({json.dumps(key)}, opens, amounts, 1);\n")
    body = f'''id = {CHOSEN}
seen = request.security(id, "15", open)
paid = request.dividends(id)
'''
    assert _runs(body, "seen paid", setup, setup + NO_CANDLES) == [
        ({"seen": CANDLES, "paid": "0.25 na na"}, ""),
        ({"seen": PLAIN, "paid": "0.25 na na"}, "")]


def test_a_choice_inside_another_request_takes_either_candles():
    body = ('seen = request.security(syminfo.tickerid, "15", '
            f'request.security({CHOSEN}, "15", open))\n')
    # expectation corrected: the run stopped -> CANDLES, because a request inside another
    # one has candles of its own there now.
    assert _runs(body, "seen", NO_CANDLES, "") == [({"seen": PLAIN}, ""), ({"seen": CANDLES}, "")]


@pytest.mark.parametrize("lines, told", [
    pytest.param("", "syminfo.tickerid == ticker.heikinashi(syminfo.tickerid) ? 2 : 1",
                 id="in the expression"),
    pytest.param("told() => syminfo.tickerid == ticker.heikinashi(syminfo.tickerid) ? 2 : 1\n",
                 "told()", id="in a function"),
    pytest.param("var kept = array.new<int>()\n"
                 "kept.push(syminfo.tickerid == ticker.heikinashi(syminfo.tickerid) ? 2 : 1)\n",
                 "kept.last()", id="in a list that the script fills"),
])
def test_the_id_of_a_request_of_candles_names_them(lines, told):
    # Recorded on TradingView: in a request of Heikin-Ashi bars syminfo.tickerid is as long
    # as the text that ticker.heikinashi gives. In one of plain bars it is the plain name.
    body = (f'{lines}candles = request.security(candleId, "15", {told})\n'
            f'plain = request.security(plainId, "15", {told})\n'
            f'here = {told}\n')
    assert _read(body, "candles plain here") == {
        "candles": "2 2 2", "plain": "1 1 1", "here": "1 1 1"}


# Recorded on TradingView: in a request of Heikin-Ashi bars syminfo.tickerid and an empty id
# ask for such bars, and ticker.standard asks for the plain ones.
@pytest.mark.parametrize("own", ["syminfo.tickerid", "plainId", '""', "s"])
def test_an_id_in_a_request_of_candles_chooses_between_them_and_plain_bars(own):
    body = ('s = input.symbol("", "Symbol")\n'
            'seen = request.security(candleId, "15", '
            f'request.security(useHA ? {own} : ticker.standard(syminfo.tickerid), "15", open))\n'
            'moved = request.security(candleId, "15", '
            f'request.security(moves ? {own} : ticker.standard(syminfo.tickerid), "15", open))\n')
    assert _runs(body, "seen moved", "", NO_CANDLES) == [
        ({"seen": CANDLES, "moved": MOVES}, ""), ({"seen": PLAIN, "moved": MOVES}, "")]


# One bar of PF:OTHER, in the chart's third quarter hour. It opens at 50.
OTHER = r'''
        static const pineforge::Bar other[] = {{50.0, 52.0, 49.0, 51.0, 10.0, 1743467400000LL}};
        static const std::int64_t closes[] = {1743468300000LL};
        strategy.set_symbol_feed("PF:OTHER", "15", other, closes, 1);
        strategy.set_input("Symbol", "PF:OTHER");
'''
NO_OTHER_CANDLES = ("request.security: PineForge can build Heikin-Ashi candles only for the "
                    "chart's symbol, and the id asks for another symbol's")


def test_a_joined_symbol_gets_the_same_bars_as_the_literal():
    # OTHER supplies just the third bar. Its open is 50, the chart's is 102.
    joined = """prefix = input.string("PF:", "Prefix")
readOther(string ending) =>
    string key = ""
    key := prefix
    key += ending
    request.security(key, "15", open)
seen = readOther("OTHER")
"""
    direct = 'seen = request.security("PF:OTHER", "15", open)\n'
    assert _runs(joined, "seen", OTHER) == _runs(direct, "seen", OTHER) == [
        ({"seen": "na na 50"}, "")]


def test_a_symbol_can_end_with_a_whole_number_from_an_input():
    # OTHER supplies the third quarter hour. The override changes 1 to 2,
    # selecting the key of that feed before the first bar.
    setup = OTHER.replace("PF:OTHER", "PF:2") + 'strategy.set_input("Number", "2");'
    joined = """number = input.int(1, "Number")
readOther(int n) =>
    string key = "PF:"
    key += str.tostring(n)
    request.security(key, "15", open)
seen = readOther(number)
"""
    direct = 'seen = request.security("PF:2", "15", open)\n'
    assert _runs(joined, "seen", setup) == _runs(direct, "seen", setup) == [
        ({"seen": "na na 50"}, "")]


@pytest.mark.parametrize("donor, chart, other", [
    pytest.param("candleId", [CANDLES, CANDLES], [({}, PINNED), ({}, PINNED)], id="fixed"),
    pytest.param(CHOSEN, [CANDLES, PLAIN],
                 [({}, NO_OTHER_CANDLES), ({"seen": "na na 50"}, "")], id="chosen"),
    pytest.param(MOVING, [MOVES, MOVES],
                 [({"seen": "na"}, NO_OTHER_CANDLES)] * 2, id="moving"),
])
def test_another_symbols_feed_never_stands_in_for_its_candles(donor, chart, other):
    body = ('s = input.symbol("", "Symbol")\n'
            f'seen = request.security(ticker.inherit({donor}, s), "15", open)\n')
    runs = _runs(body, "seen", "", NO_CANDLES, OTHER, OTHER + NO_CANDLES)
    assert runs[:2] == [({"seen": opens}, "") for opens in chart]
    for (values, stop), (expected, reason) in zip(runs[2:], other, strict=True):
        assert values == expected
        assert stop.endswith(reason) and bool(stop) == bool(reason)


TWICE = "twice() =>\n    price = open * 2\n    price + 1\n"


def test_an_expression_that_stays_on_the_charts_bar_has_no_candles():
    # Only the chart knows whether its bar is new. Where the request can't have lines of
    # its own, the call beside that stays there.
    payload = "nz(twice() + (barstate.isnew ? 0 : 1))"
    body = (f'{TWICE}seen = request.security({CHOSEN}, "15", {payload})\n'
            f'plainOnes = request.security(plainId, "15", {payload})\n')
    with no_own_lines():
        (values, stop), candles = _runs(body, "seen plainOnes", NO_CANDLES, "")
    assert stop == "" and values["seen"] == values["plainOnes"]
    assert candles == ({}, "request.security: PineForge can run this expression only on the "
                           "chart's plain candles, and the id asks for Heikin-Ashi candles")


def test_a_chosen_id_is_one_request_in_the_lists():
    source = HEAD + TWICE + (
        's = input.symbol("", "Symbol")\n'
        f'first = request.security(ticker.inherit({CHOSEN}, s), "15", open)\n'
        f'second = request.security({CHOSEN}, "15", nz(twice()))\n'
        'if first + second > 0\n    strategy.entry("L", strategy.long)\n')
    result = transpile_with_request_inventory(source)
    # ``requests`` holds the one that can read another symbol.
    assert len(result["requests"]) == 1
    assert len(result["request_feed_inventory"]["entries"]) == 2
    messages = [diagnostic.message for diagnostic in result["diagnostics"]]
    assert len(messages) == len(set(messages))
    # The receipt names the bars that the strategy is given: both kinds each.
    assert [request["heikinashi"] for request in emitted_confirmed_receipt(source)["requests"]] == [
        False, False, True, True]
