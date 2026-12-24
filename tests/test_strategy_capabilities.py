"""Compiled execution requirements are receipts, not runtime guesses."""
import json
import re

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests._list_memory import without_list_memory
from pineforge_codegen.codegen.capabilities import STRATEGY_PARAMETERS
from pineforge_codegen.errors import CompileError


def emitted_receipt(source):
    cpp = transpile(source)
    match = re.search(r'checked_settings::receipt\(("(?:[^"\\]|\\.)*"), json, capacity, required\);', cpp)
    assert match, cpp[-6000:]
    document = json.loads(match.group(1))
    receipt = json.loads(document)
    assert json.dumps(receipt, sort_keys=True, separators=(',', ':')) == document
    assert 'strategy_capabilities_api_version(void)' in cpp
    return receipt


def emitted_confirmed_receipt(source):
    cpp = without_list_memory(transpile(source))
    documents = re.findall(r'checked_settings::receipt\(("(?:[^"\\]|\\.)*"), json, capacity, required\);', cpp)
    assert len(documents) == 4
    assert 'strategy_confirmed_bar_api_version(void) { return 1u; }' in cpp
    return json.loads(json.loads(documents[1]))


def test_confirmed_receipt_lists_no_order_forms():
    receipt = emitted_confirmed_receipt(
        '//@version=6\nstrategy("forms")\nstrategy.entry("L", strategy.long)\n'
        'strategy.exit("X", "L", stop=low, limit=high)\nstrategy.order("O", strategy.short)'
    )
    assert receipt == {'version': 1, 'requests': [], 'intrabar_persistence': False}


@pytest.mark.parametrize(('quantity', 'commission'), [(2, 0), (1, 0.1)])
def test_bracket_support_is_independent_of_size_and_commission(quantity, commission):
    def receipt(size, fee):
        return emitted_confirmed_receipt(
            '//@version=6\nstrategy("bracket", process_orders_on_close=true, '
            f'default_qty_type=strategy.fixed, default_qty_value={size}, '
            f'commission_type=strategy.commission.percent, commission_value={fee})\n'
            'strategy.entry("S", strategy.short)\nstrategy.exit("X", "S", stop=high, limit=low)'
        )

    assert receipt(quantity, commission) == receipt(1, 0)


@pytest.mark.parametrize(('percent', 'ticks'), [(50, 15), (100, 3)])
def test_entry_support_is_independent_of_equity_share_and_slippage(percent, ticks):
    def receipt(share, slippage):
        return emitted_confirmed_receipt(
            '//@version=6\nstrategy("equity", process_orders_on_close=true, '
            f'default_qty_type=strategy.percent_of_equity, default_qty_value={share}, '
            f'slippage={slippage})\nstrategy.entry("S", strategy.short)'
        )

    assert receipt(percent, ticks) == receipt(100, 15)


@pytest.mark.parametrize('rate', [0, 3])
def test_on_close_order_support_is_independent_of_risk_free_rate(rate):
    def receipt(setting):
        return emitted_confirmed_receipt(
            f'//@version=6\nstrategy("account", process_orders_on_close=true{setting})\n'
            'strategy.entry("L", strategy.long)'
        )

    assert receipt(f', risk_free_rate={rate}') == receipt('')


def test_request_resolution_is_independent_of_binding_name():
    def unresolved(name):
        receipt = emitted_receipt(
            f'//@version=6\nstrategy("binding")\n{name} = hl2 * volume\n'
            f'h = request.security(syminfo.tickerid, "5", {name})\n'
            'if h > 0\n    strategy.entry("L", strategy.long)'
        )
        assert len(receipt['requests']) == 1
        return receipt['unresolved']

    assert unresolved('close') == unresolved('open') == unresolved('basis') == []


@pytest.mark.parametrize('expression', ['close[1]', 'ta.wma(close, 5)', 'high + close[2]'])
def test_request_resolves_bound_series_inside_expressions(expression):
    receipt = emitted_receipt(
        '//@version=6\nstrategy("binding")\nclose = hl2 * volume\n'
        f'h = request.security(syminfo.tickerid, "5", {expression})\n'
        'strategy.entry("L", strategy.long)'
    )
    assert receipt['unresolved'] == []


@pytest.mark.parametrize('name', ['close', 'open'])
def test_request_before_series_declaration_is_resolved(name):
    # expectation corrected: a request among the script's own lines -> one in a function,
    # because TradingView refuses a variable named like a built-in that such a line above
    # it has read (CE10190), and so does PF-E2116.
    receipt = emitted_receipt(
        '//@version=6\nstrategy("binding")\n'
        f'asked() => request.security(syminfo.tickerid, "5", {name})\nh = asked()\n'
        f'{name} = hl2 * volume\nstrategy.entry("L", strategy.long)'
    )
    assert receipt['unresolved'] == []


def test_on_close_settings_compose_across_order_shapes():
    def receipt(settings):
        return emitted_confirmed_receipt(
            f'//@version=6\nstrategy("mixed", process_orders_on_close=true{settings})\n'
            'strategy.entry("A", strategy.long, limit=low)\n'
            'strategy.entry("B", strategy.long, stop=high)\nstrategy.close_all()'
        )

    settings = ', slippage=3, default_qty_type=strategy.cash, default_qty_value=500, pyramiding=2'
    assert receipt(settings) == receipt('')


@pytest.mark.parametrize(('body', 'clock', 'heikinashi', 'feed'), [
    ('h = request.security(syminfo.tickerid, "5", close)', '5', False, 'chart'),
    ('htf = "D"\nh = request.security(syminfo.tickerid, htf, close)', 'D', False, 'chart'),
    ('f(tf) => request.security(syminfo.tickerid, tf, close)\nh = f("5")', '5', False, 'chart'),
    ('sym = ticker.heikinashi(syminfo.tickerid)\nh = request.security(sym, "5", close)', '5', True, 'chart'),
    # TradingView reads the chart's own symbol for an empty one.
    ('h = request.security("", "5", close)', '5', False, 'chart'),
])
def test_receipts_use_the_registration_lowering(body, clock, heikinashi, feed):
    source = f'//@version=6\nstrategy("lowering")\n{body}\nif h > close\n    strategy.entry("L", strategy.long)'
    receipt = emitted_receipt(source)
    assert not receipt['unresolved']
    request = receipt['requests'][0]
    assert (request['timeframe'], request['heikinashi'], request['feed']) == (clock, heikinashi, feed)
    confirmed = emitted_confirmed_receipt(source)
    assert confirmed['requests'] == [{**request, 'expression': 'close'}]


@pytest.mark.parametrize('setting', [
    'default_qty_type=strategy.percent_of_equity, default_qty_value=100', 'slippage=15',
    'pyramiding=2', 'margin_short=50', 'margin_long=50', 'commission_value=1',
    'initial_capital=5000', 'close_entries_rule="ANY"',
    'default_qty_type=strategy.fixed, default_qty_value=1', 'slippage=0',
])
def test_priced_entry_accepts_each_modeled_account_setting(setting):
    def receipt(settings):
        return emitted_confirmed_receipt(
            f'//@version=6\nstrategy("orders", process_orders_on_close=true{settings})\n'
            'strategy.entry("S", strategy.short, stop=low)'
        )

    assert receipt(f', {setting}') == receipt('')


@pytest.mark.parametrize('name', ['close', 'open'])
def test_resolved_request_keeps_the_authored_series_name(name):
    source = (
        f'//@version=6\nstrategy("shadow")\n{name} = ta.ema(hl2, 10) * volume\n'
        f'h = request.security(syminfo.tickerid, "5", {name})\nstrategy.entry("L", strategy.long)'
    )
    assert emitted_receipt(source)['unresolved'] == []
    assert emitted_confirmed_receipt(source)['requests'][0]['expression'] == name


@pytest.mark.parametrize(('context', 'requests', 'intrabar'), [
    ('h = request.security(syminfo.tickerid, "15", ta.sma(close, 4))', 1, False),
    ('varip int count = 0\ncount += 1', 0, True),
    ('type Counter\n    varip int n = 0\nvar Counter kept = Counter.new()\nkept.n += 1', 0, True),
])
def test_slipped_market_entry_keeps_execution_requirements_separate(context, requests, intrabar):
    receipt = emitted_confirmed_receipt('//@version=6\nstrategy("composed", process_orders_on_close=true, '
                                       'slippage=15, default_qty_type=strategy.percent_of_equity, default_qty_value=100)\n'
                                       f'{context}\nstrategy.entry("S", strategy.short)')
    assert len(receipt['requests']) == requests
    assert receipt['intrabar_persistence'] is intrabar


def test_confirmed_receipt_is_additive_and_metadata_only(monkeypatch):
    from pineforge_codegen.codegen import capabilities
    source = '//@version=6\nstrategy("metadata", process_orders_on_close=true)\nvarip int count = 0\ncount += 1\nstrategy.entry("L", strategy.long)'
    with_receipts = transpile(source)
    receipt = emitted_confirmed_receipt(source)
    original = capabilities.emit_capabilities_exports
    emitted = []
    def capture(emitter, lines):
        start = len(lines)
        original(emitter, lines)
        emitted.extend(lines[start:])
    monkeypatch.setattr(capabilities, 'emit_capabilities_exports', capture)
    assert transpile(source) == with_receipts
    monkeypatch.setattr(capabilities, 'emit_capabilities_exports', lambda emitter, lines: None)
    assert with_receipts.replace('\n'.join(emitted) + '\n', '', 1) == transpile(source)
    assert receipt['version'] == 1 and receipt['intrabar_persistence'] is True


@pytest.mark.parametrize(('name', 'value', 'expected'), [
    ('calc_on_every_tick', 'true', True),
    ('calc_on_order_fills', 'true', True),
    ('process_orders_on_close', 'true', True),
    ('use_bar_magnifier', 'true', True),
    ('fill_orders_on_standard_ohlc', 'true', True),
    ('backtest_fill_limits_assumption', '3', 3),
    ('currency', 'currency.EUR', 'currency.EUR'),
    ('dynamic_requests', 'false', False),
    ('calc_on_every_history_tick', 'true', True),
])
def test_strategy_declarations(name, value, expected):
    receipt = emitted_receipt(f'//@version=6\nstrategy("capabilities", {name}={value})\nstrategy.entry("entry", strategy.long)')
    assert receipt['version'] == 1
    assert receipt['declarations'][name] == expected
    assert receipt['requirements']['fx_curve'] is (name == 'currency')
    assert not receipt['unresolved']


@pytest.mark.parametrize('value', [
    'request.security(syminfo.tickerid, "D", close, currency=currency.EUR)',
    'request.currency_rate("USD", "EUR")',
])
def test_a_price_in_another_currency_needs_rates(value):
    receipt = emitted_receipt(
        f'//@version=6\nstrategy("rates")\nprice = {value}\n'
        'if price > close\n    strategy.entry("entry", strategy.long)')
    assert receipt['requirements']['fx_curve'] is True
    assert not receipt['unresolved']


@pytest.mark.parametrize(('function', 'timeframe', 'lookahead'), [
    ('security', '15', 'off'), ('security', 'D', 'on'), ('security_lower_tf', '1', 'off'),
])
def test_security_contexts(function, timeframe, lookahead):
    options = f', lookahead=barmerge.lookahead_{lookahead}' if function == 'security' else ''
    expression = f'request.{function}(syminfo.tickerid, "{timeframe}", close{options})'
    payload = 'array.get(value, 0)' if function == 'security_lower_tf' else 'value'
    receipt = emitted_receipt(f'//@version=6\nstrategy("security receipt")\nvalue = {expression}\nif {payload} > close\n    strategy.entry("entry", strategy.long)')
    request = receipt['requests'][0]
    assert request['function'] == f'request.{function}'
    assert request['symbol'] == 'syminfo.tickerid'
    assert request['timeframe'] == timeframe
    assert request['lookahead'] == f'barmerge.lookahead_{lookahead}'
    assert request['feed'] == 'chart'
    assert not receipt['requirements']['auxiliary_security_feeds']


def test_auxiliary_symbol_and_recorded_requests():
    source = '''//@version=6
strategy("external receipt")
other = request.security("NASDAQ:MSFT", "D", close)
earnings = request.earnings("NASDAQ:MSFT")
if other > earnings
    strategy.entry("entry", strategy.long)
'''
    receipt = emitted_receipt(source)
    assert receipt['requirements']['auxiliary_security_feeds']
    assert receipt['requirements']['recorded_series']
    assert any(request['symbol'] == 'NASDAQ:MSFT' for request in receipt['requests'])
    assert any(request['feed'] == 'recorded' for request in receipt['requests'])


def test_dynamic_context_and_intrabar_persistence_are_explicit():
    receipt = emitted_receipt('''//@version=6
strategy("dynamic receipt")
tf = input.timeframe("15", "Requested timeframe")
varip int count = 0
count += 1
value = request.security(syminfo.tickerid, tf, close)
if value > close
    strategy.entry("entry", strategy.long)
''')
    assert receipt['requirements']['intrabar_persistence']
    assert receipt['unresolved'] == ['request.security[0].timeframe']


def test_later_declaration_constant_is_a_located_error():
    source = '''//@version=6
strategy("unresolved declaration", calc_on_every_tick=TICK)
const bool TICK = true
strategy.entry("entry", strategy.long)
'''
    with pytest.raises(CompileError) as error:
        transpile(source, filename="declaration.pine")
    diagnostic, = error.value.diagnostics
    assert diagnostic.code == "PF-E5082"
    assert diagnostic.args == {"name": "calc_on_every_tick"}
    assert diagnostic.message == "strategy(): setting 'calc_on_every_tick' must be a compile-time constant"
    # TICK follows 54 characters on line two and is declared only afterward.
    assert (diagnostic.location.line, diagnostic.location.col) == (2, 55)
    assert diagnostic.location.file == "declaration.pine"


@pytest.mark.parametrize(('name', 'value', 'expected'), [
    ('calc_on_order_fills', 'true', True), ('calc_on_every_tick', 'true', True),
    ('backtest_fill_limits_assumption', '3', 3), ('currency', 'currency.EUR', 'currency.EUR'),
    ('process_orders_on_close', 'true', True), ('use_bar_magnifier', 'true', True),
    ('fill_orders_on_standard_ohlc', 'true', True),
])
def test_positional_declarations(name, value, expected):
    arguments = ['"t"', '"s"', 'true', 'format.price', '2', 'scale.right', '1',
                 'false', 'false', '500', '0', 'strategy.fixed', '1', '10000',
                 'currency.NONE', '0', 'strategy.commission.percent', '0', 'false',
                 '"FIFO"', '100', '100', 'false', '50', '50', '50', '0', '2', 'false', 'false']
    position = STRATEGY_PARAMETERS.index(name)
    arguments[position] = value
    receipt = emitted_receipt(f'//@version=6\nstrategy({",".join(arguments[:position + 1])})\nstrategy.entry("entry", strategy.long)')
    assert receipt['declarations'][name] == expected
    assert not receipt['unresolved']


def test_exact_review_positional_form():
    receipt = emitted_receipt('//@version=6\nstrategy("t","s",true,format.price,2,scale.right,1,true,true)\nstrategy.entry("entry", strategy.long)')
    assert receipt['declarations']['calc_on_every_tick'] is True
    assert receipt['declarations']['calc_on_order_fills'] is True


@pytest.mark.parametrize('declaration, name, message, column', [
    ('strategy(TITLE)', 'title',
     "strategy(): setting 'title' must be a compile-time constant", 10),  # Nine prefix characters precede TITLE.
    ('strategy("t", pyramiding=COUNT)', 'pyramiding',
     "strategy(): setting 'pyramiding' must be a compile-time constant", 26),  # Twenty-five characters precede COUNT.
    ('strategy("t", "s", true, format.price, 2, scale.right, COUNT)', 'pyramiding',
     "strategy(): setting 'pyramiding' must be a compile-time constant", 56),  # Fifty-five characters precede argument seven.
])
def test_forward_declaration_arguments_are_located_errors(declaration, name, message, column):
    source = f'//@version=6\n{declaration}\nconst string TITLE = "t"\nconst int COUNT = 1\nstrategy.entry("entry", strategy.long)'
    with pytest.raises(CompileError) as error:
        transpile(source, filename="declaration.pine")
    diagnostic, = error.value.diagnostics
    assert diagnostic.code == "PF-E5082"
    assert diagnostic.args == {"name": name}
    assert diagnostic.message == message
    # The directive occupies line one; each name is first read in line two.
    assert (diagnostic.location.line, diagnostic.location.col) == (2, column)
    assert diagnostic.location.file == "declaration.pine"


def test_computed_merge_settings_keep_their_expression_in_the_receipt():
    receipt = emitted_receipt(
        '//@version=6\nstrategy("Merge settings")\npick = input.bool(true, "Choose on")\n'
        'var holes = pick ? barmerge.gaps_on : barmerge.gaps_off\n'
        'method read(float v, simple bool x) => v * 0 + request.security('
        'syminfo.tickerid, "D", close, gaps = holes, '
        'lookahead = x ? barmerge.lookahead_on : barmerge.lookahead_off)\n'
        'value = close.read(pick)\nif value > close\n    strategy.entry("entry", strategy.long)')
    request, = receipt['requests']
    assert request['lookahead'] == 'x ? barmerge.lookahead_on : barmerge.lookahead_off'
    assert request['gaps'] == 'holes'
    assert {'request.security[0].lookahead', 'request.security[0].gaps'} <= set(receipt['unresolved'])


@pytest.mark.parametrize('body, unresolved', [
    pytest.param('float value = na\nif true\n    symbol = "NASDAQ:MSFT"\n    value := request.security(symbol, "D", close)',
                 None, id='block'),
    pytest.param('var string symbol = syminfo.tickerid\nif bar_index == 5\n    symbol := "NASDAQ:MSFT"\nvalue = request.security(symbol, "D", close)',
                 'request.security[0].symbol', id='reassigned'),
    pytest.param('value = request.security(str.format("{0}:{1}", syminfo.prefix, syminfo.ticker), "D", close)',
                 'request.security[0].symbol', id='made'),
])
def test_a_request_opened_while_the_bars_run_reads_a_feed(body, unresolved):
    receipt = emitted_receipt(f'//@version=6\nstrategy("opened")\n{body}\nif not na(value)\n    strategy.entry("entry", strategy.long)')
    request, = receipt['requests']
    assert (request['feed'], request['timeframe']) == ('auxiliary', 'D')
    assert receipt['requirements']['auxiliary_security_feeds']
    # The run alone knows a symbol that the script does not write as one text.
    assert unresolved is None or unresolved in receipt['unresolved']


def test_the_receipt_names_the_symbol_that_a_block_gives_its_own_name():
    receipt = emitted_receipt(
        '//@version=6\nstrategy("own name")\nsymbol = "PF:A"\nfloat value = na\n'
        'if true\n    symbol = "PF:B"\n    value := request.security(symbol, "D", close)\n'
        'if not na(value)\n    strategy.entry("entry", strategy.long)')
    assert [request['symbol'] for request in receipt['requests']] == ['PF:B']


def test_a_request_of_another_symbol_inside_another_one_reads_a_feed():
    receipt = emitted_receipt(
        '//@version=6\nstrategy("inside")\ninner() => request.security("NASDAQ:MSFT", "W", close)\n'
        'value = request.security(syminfo.tickerid, "D", inner())\n'
        'if value > close\n    strategy.entry("entry", strategy.long)')
    assert {(request['symbol'], request['timeframe'], request['feed']) for request in receipt['requests']} == {
        ('NASDAQ:MSFT', 'W', 'auxiliary'), ('syminfo.tickerid', 'D', 'chart')}
    assert receipt['requirements']['auxiliary_security_feeds']


@pytest.mark.parametrize('body', [
    # No feed serves a request whose expression asks for earnings.
    'value = request.security("NASDAQ:MSFT", "W", close + request.earnings("NASDAQ:MSFT"))',
    'value = request.footprint(syminfo.tickerid, 100)',
])
def test_runtime_unpinned_requests_survive_lowering(body):
    receipt = emitted_receipt(f'//@version=6\nstrategy("unpinned")\n{body}\nif not na(value)\n    strategy.entry("entry", strategy.long)')
    requests = [request for request in receipt['requests'] if request['feed'] == 'unpinned']
    assert requests
    for request in requests:
        assert any(item.startswith(request['function'] + '[unpinned:') for item in receipt['unresolved'])


def test_lower_tf_records_foreign_symbol():
    receipt = emitted_receipt('//@version=6\nstrategy("lower")\nvalues = request.security_lower_tf("NASDAQ:MSFT", "1", close)\nif array.get(values, 0) > close\n    strategy.entry("entry", strategy.long)')
    assert all(request['symbol'] == 'NASDAQ:MSFT' for request in receipt['requests'])


@pytest.mark.parametrize('expression', ['barstate.isrealtime', 'barstate.ishistory', 'timenow > time',
                                       'barstate.islast', 'barstate.islastconfirmedhistory',
                                       'last_bar_index == bar_index', 'last_bar_time == time'])
def test_realtime_approximations_are_named(expression):
    receipt = emitted_receipt(f'//@version=6\nstrategy("phase")\nif {expression}\n    strategy.entry("entry", strategy.long)')
    assert any(expression.split()[0] in name for name in receipt['unresolved'])


def _last_bar_entries(body):
    return emitted_receipt(
        f'//@version=6\nstrategy("last bar")\n{body}\n'
        'if x > close\n    strategy.entry("L", strategy.long)')['unresolved']


@pytest.mark.parametrize('body', [
    'x = barstate.islast ? high : low',
    # A table shows on the last bar what a request reads on every bar.
    'x = ta.ema(close, 20)\nhigher = request.security(syminfo.tickerid, "60", x)\n'
    'var table board = table.new(position.top_right, 1, 1)\n'
    'if barstate.islast\n    table.cell(board, 0, 0, str.tostring(x))',
    # The call leaves the argument out, so the default value reads the flag.
    'wide(bool last = barstate.islast) => last ? high : low\nx = wide()',
])
def test_last_bar_read_on_the_chart_only(body):
    assert _last_bar_entries(body) == ['barstate.islast (read on the chart only)']


@pytest.mark.parametrize('body', [
    'x = request.security(syminfo.tickerid, "60", close[barstate.islast ? 1 : 0])',
    # Through a variable, a function and a parameter.
    'wide = barstate.islast ? high : low\nx = request.security(syminfo.tickerid, "60", wide)',
    'wide() => barstate.islast ? high : low\nx = request.security(syminfo.tickerid, "60", wide())',
    'wide = math.abs(barstate.islast ? high : low)\n'
    'previous(_e) => request.security(syminfo.tickerid, "D", _e[1])\nx = previous(wide)',
    # The flag isn't the value, but it decides whether a value is stored.
    'float level = 0.0\nif barstate.islast\n    level := high - low\n'
    'x = request.security(syminfo.tickerid, "240", level)',
    # The generated request reads the chart's array and names no flag.
    'array<float> samples = array.from(close - open, open - close)\n'
    'if barstate.islast\n    samples.set(0, high)\n'
    'x = request.security(syminfo.tickerid, "60", samples.get(0))',
])
def test_last_bar_read_inside_a_request(body):
    assert _last_bar_entries(body) == ['barstate.islast (read inside a request)']


@pytest.mark.parametrize('body, behind_the_request', [
    ('x = request.security(syminfo.tickerid, "60", close[barstate.isrealtime ? 1 : 0])', {'isrealtime'}),
    # What an array holds isn't followed, so every flag of the script counts.
    ('array<float> samples = array.from(close - open, open - close)\n'
     'x = request.security(syminfo.tickerid, "60", samples.get(0))',
     {'ishistory', 'islast', 'islastconfirmedhistory', 'isrealtime'}),
])
def test_each_flag_says_where_it_is_read(body, behind_the_request):
    entries = _last_bar_entries(
        f'{body}\nif barstate.ishistory or barstate.islast or barstate.islastconfirmedhistory or barstate.isrealtime\n'
        '    strategy.close("L")')
    assert entries == [
        f'barstate.{flag} (read {"inside a request" if flag in behind_the_request else "on the chart only"})'
        for flag in ('ishistory', 'islast', 'islastconfirmedhistory', 'isrealtime')]


def test_capabilities_collect_facts_in_one_walk(monkeypatch):
    from pineforge_codegen.codegen import capabilities
    original = capabilities.iter_ast_nodes
    walks = []
    def counted(root):
        walks.append(root)
        yield from original(root)
    monkeypatch.setattr(capabilities, 'iter_ast_nodes', counted)
    emitted_receipt('//@version=6\nstrategy("walk")\nvarip int count = 0\nvalue = request.earnings("NASDAQ:MSFT")\nif value > count\n    strategy.entry("entry", strategy.long)')
    assert len(walks) == 1


@pytest.mark.parametrize('declaration', ['calc_on_every_tick=true', 'process_orders_on_close=true'])
@pytest.mark.parametrize('receipt_kind', ['capabilities', 'confirmed_bar', 'order_shapes', 'memory_sites'])
def test_receipt_runtime_buffer_protocol_and_reused_handle(declaration, receipt_kind):
    cpp = transpile(f'''//@version=6
strategy("runtime receipt", {declaration})
if bar_index % 3 == 0
    strategy.entry("entry", strategy.long)
''')
    driver = r'''
#include <cassert>
#include <cstring>
#include <iostream>
#include <vector>
std::string capability_receipt(void* strategy) {
    size_t required = 0;
    char error[32]{};
    assert(strategy_capabilities_receipt(strategy, nullptr, 0, &required, error, sizeof(error)) == PF_SETTINGS_BUFFER_TOO_SMALL);
    std::vector<char> output(required);
    assert(strategy_capabilities_receipt(strategy, output.data(), output.size(), &required, error, sizeof(error)) == PF_SETTINGS_OK);
    assert(error[0] == '\0' && output.back() == '\0' && strlen(output.data()) + 1 == required);
    return output.data();
}
int main() {
    assert(strategy_capabilities_api_version() == 1);
    auto strategy = strategy_create(nullptr);
    auto fresh = strategy_create(nullptr);
    const auto initial = capability_receipt(strategy);
    assert(capability_receipt(fresh) == initial);
    size_t required = 99;
    char tiny[2] = "x";
    char error[8]{};
    assert(strategy_capabilities_receipt(nullptr, tiny, sizeof(tiny), &required, error, sizeof(error)) == PF_SETTINGS_INVALID_ARGUMENT);
    assert(required == 0 && error[7] == '\0');
    assert(strategy_capabilities_receipt(strategy, tiny, sizeof(tiny), &required, error, sizeof(error)) == PF_SETTINGS_BUFFER_TOO_SMALL);
    assert(tiny[0] == '\0' && required == initial.size() + 1);
    std::vector<Bar> bars;
    for (int index = 0; index < 10; ++index)
        bars.push_back({100, 101, 99, 100, 5, 1577836800000LL + index * 60000LL});
    for (int run = 0; run < 2; ++run) {
        ReportC report{};
        run_backtest_full(strategy, bars.data(), static_cast<int>(bars.size()), "1", "1", 0, 4, 1, &report);
        report_free(&report);
        assert(capability_receipt(strategy) == initial);
    }
    strategy_set_override(strategy, "process_orders_on_close", "false");
    assert(capability_receipt(strategy) == initial);
    strategy_free(fresh);
    strategy_free(strategy);
    std::cout << initial;
}
'''
    driver = driver.replace('strategy_capabilities_', f'strategy_{receipt_kind}_')
    receipt = json.loads(run_emitted_tu(cpp, driver, opt='-O0'))
    if receipt_kind == 'capabilities':
        name = declaration.split('=')[0]
        assert receipt['declarations'][name] is True
    elif receipt_kind == 'confirmed_bar':
        assert receipt == {'version': 1, 'requests': [], 'intrabar_persistence': False}
    elif receipt_kind == 'memory_sites':
        # The script has no list, and its longest text is the id "entry".
        assert receipt == {'version': 1, 'recalculates': False, 'lists_in_objects': False,
                           'longest_list': 0, 'longest_label': 5, 'longest_pattern': 0,
                           'session_texts_made': False, 'lists': []}
    else:
        assert receipt['version'] == 1
        assert receipt['process_orders_on_close'] is (declaration == 'process_orders_on_close=true')
        assert receipt['calls'][0]['call'] == 'entry'


# A request inside a function or a method nothing calls is registered inert but never evaluated, so
# it is not an execution requirement: the receipts must describe only the requests that can run.
REQUEST_HEADER = '//@version=6\nstrategy("dead request receipt")\n'
LIVE_REQUEST = 'h = request.security(syminfo.tickerid, "60", close)\n'
ENTRY = 'if h > close\n    strategy.entry("L", strategy.long)'
UNCALLED_WRAPPERS = {
    'formals': 'wrapper(sym, tf, expr) =>\n    request.security(sym, tf, expr)\n',
    'timeframe-formal': 'unused(tf) =>\n    request.security(syminfo.tickerid, tf, close)\n',
    'literal': 'unused() =>\n    request.security(syminfo.tickerid, "15", close)\n',
    'method': 'method unused(float this) =>\n    this + request.security(syminfo.tickerid, "15", close)\n',
}


@pytest.mark.parametrize('placement', ['before', 'after'])
@pytest.mark.parametrize('wrapper', sorted(UNCALLED_WRAPPERS))
def test_uncalled_request_wrapper_is_not_an_execution_requirement(wrapper, placement):
    uncalled = UNCALLED_WRAPPERS[wrapper]
    parts = (uncalled, LIVE_REQUEST) if placement == 'before' else (LIVE_REQUEST, uncalled)
    case = REQUEST_HEADER + ''.join(parts) + ENTRY
    control = REQUEST_HEADER + LIVE_REQUEST + ENTRY
    assert emitted_receipt(case) == emitted_receipt(control)
    assert emitted_confirmed_receipt(case) == emitted_confirmed_receipt(control)
    assert len(emitted_receipt(case)['requests']) == 1


def test_called_request_wrapper_keeps_its_requirement():
    source = (REQUEST_HEADER + 'wrapper(tf) =>\n    request.security(syminfo.tickerid, tf, close)\n'
              + 'h = wrapper("5")\n' + ENTRY)
    receipt = emitted_receipt(source)
    assert not receipt['unresolved']
    assert [(request['timeframe'], request['feed']) for request in receipt['requests']] == [('5', 'chart')]
    assert emitted_confirmed_receipt(source)['requests'] == [{**receipt['requests'][0], 'expression': 'close'}]


def test_reached_wrapper_and_uncalled_one_are_told_apart():
    source = (REQUEST_HEADER + 'unused(tf) =>\n    request.security(syminfo.tickerid, tf, close)\n'
              + 'used(tf) =>\n    request.security(syminfo.tickerid, tf, close)\n'
              + 'h = used("5")\n' + ENTRY)
    receipt = emitted_receipt(source)
    assert not receipt['unresolved']
    assert [request['timeframe'] for request in receipt['requests']] == ['5']


def test_live_dynamic_request_still_reports_its_requirement_beside_an_uncalled_wrapper():
    source = (REQUEST_HEADER + UNCALLED_WRAPPERS['formals']
              + 'tf = input.timeframe("15", "Requested timeframe")\n'
              + 'h = request.security(syminfo.tickerid, tf, close)\n' + ENTRY)
    receipt = emitted_receipt(source)
    assert len(receipt['requests']) == 1
    assert len(receipt['unresolved']) == 1
    assert re.fullmatch(r'request\.security\[\d+\]\.timeframe', receipt['unresolved'][0])


# Only a run knows a period that comes from an input. A receipt of its own hands over
# the periods, one for each request of the confirmed-bar receipt and in its order.
OPEN_PERIODS = '''//@version=6
strategy("periods of the run")
higher = input.timeframe("240", "Higher")
own = input.timeframe("", "Own")
a = request.security(syminfo.tickerid, "60", close)
b = request.security(syminfo.tickerid, higher, close)
c = request.security(syminfo.tickerid, own, close)
if a > b and b > c
    strategy.entry("L", strategy.long)
'''
WRITTEN_PERIODS = OPEN_PERIODS.replace('input.timeframe("240", "Higher")', '"240"').replace(
    'input.timeframe("", "Own")', '"45"')
# The first request asks for another period on every bar that reaches it.
BAR_BY_BAR = '''//@version=6
strategy("periods of a bar")
own = input.timeframe("60", "Own")
a = 0.0
if bar_index > 1000
    a := request.security(syminfo.tickerid, str.tostring(bar_index), close)
b = request.security(syminfo.tickerid, own, close)
if a > b
    strategy.entry("L", strategy.long)
'''


def test_only_a_period_left_to_the_run_has_a_receipt_of_its_own():
    receipt = emitted_receipt(OPEN_PERIODS)
    assert receipt['unresolved'] == ['request.security[1].timeframe', 'request.security[2].timeframe']
    cpp = transpile(OPEN_PERIODS)
    assert 'uint32_t strategy_requested_periods_api_version(void) { return 1u; }' in cpp
    assert cpp.count('int strategy_requested_periods_receipt(void* s, ') == 1
    assert emitted_receipt(WRITTEN_PERIODS)['unresolved'] == []
    assert 'requested_periods' not in transpile(WRITTEN_PERIODS)
    # A request that nothing calls leaves no period open.
    assert 'requested_periods' not in transpile(
        REQUEST_HEADER + UNCALLED_WRAPPERS['timeframe-formal'] + LIVE_REQUEST + ENTRY)


@pytest.mark.parametrize(('source', 'settings', 'periods'), [
    # An empty text is the chart's own period.
    (OPEN_PERIODS, {}, ['60', '240', '']),
    (OPEN_PERIODS, {'Higher': '120', 'Own': '45'}, ['60', '120', '45']),
    # No run registers a period that each bar works out, so a reader can refuse it.
    (BAR_BY_BAR, {}, [None, '60']),
], ids=['the defaults', 'other settings', 'worked out bar by bar'])
def test_a_live_run_hands_over_the_periods_of_its_requests(source, settings, periods):
    changes = ''.join(
        f'    assert(strategy_set_input_checked(strategy, {json.dumps(name)}, {json.dumps(value)}, '
        'error, sizeof(error)) == PF_SETTINGS_OK);\n' for name, value in settings.items())
    driver = r'''
#include <cassert>
#include <iostream>
#include <vector>
std::string periods(void* strategy) {
    size_t required = 0;
    char error[64]{};
    assert(strategy_requested_periods_receipt(strategy, nullptr, 0, &required, error, sizeof(error)) == PF_SETTINGS_BUFFER_TOO_SMALL);
    std::vector<char> text(required);
    assert(strategy_requested_periods_receipt(strategy, text.data(), text.size(), &required, error, sizeof(error)) == PF_SETTINGS_OK);
    return text.data();
}
int main() {
    assert(strategy_requested_periods_api_version() == 1);
    void* strategy = strategy_create(nullptr);
    char error[256]{};
CHANGES    std::cout << periods(strategy) << '\n';
    std::vector<pf_bar_t> bars;
    for (int index = 0; index < 40; ++index)
        bars.push_back({100, 101, 99, 100, 5, 1577836800000LL + index * 900000LL});
    assert(strategy_stream_begin(strategy, bars.data(), 40, "15", "15") == 0);
    std::cout << periods(strategy) << '\n';
    strategy_free(strategy);
}
'''.replace('CHANGES', changes)
    before, live = map(json.loads, run_emitted_tu(
        transpile(source), driver, opt='-O0', label='periods of a live run').splitlines())
    assert before == {'version': 1, 'periods': [None] * len(periods)}
    assert live == {'version': 1, 'periods': periods}
