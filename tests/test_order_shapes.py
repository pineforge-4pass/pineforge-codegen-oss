"""Order metadata follows emitted parameters, without changing computation."""

import json
from pathlib import Path
import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.order_shapes import HostReadLines, scan_host_reads
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp
from tests._list_memory import without_list_memory


SOURCE = '//@version=6\nstrategy("order shapes", process_orders_on_close=true)\n'
RECEIPT_PATTERN = r'checked_settings::receipt\(("(?:[^"\\]|\\.)*"), json, capacity, required\);'


def receipt(body, declaration=SOURCE, *, check_support=True):
    return _receipt_from_cpp(transpile(declaration + body, check_support=check_support))


def _receipt_from_cpp(cpp):
    documents = re.findall(RECEIPT_PATTERN, without_list_memory(cpp))
    # Capabilities, confirmed bar, order shapes, then the id-sites receipt.
    assert len(documents) == 4, f"NOT COMPARED: expected 4 embedded receipts, got {len(documents)}"
    document = json.loads(documents[2])
    result = json.loads(document)
    assert json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False) == document
    assert set(result) == {"version", "process_orders_on_close", "calls", "entry_ids", "host_reads", "settings", "unmodeled"}
    assert result["version"] == 1
    return result


@pytest.mark.parametrize(("first", "second"), [
    ('strategy.entry("L", strategy.long)', 'strategy.entry("L", strategy.long, limit=na)'),
    ('strategy.entry("L", strategy.long)', 'strategy.entry("L", strategy.long, stop=na, qty=na)'),
    ('strategy.entry("L", strategy.long)', 'strategy.entry("L", strategy.long, alert_message="alert", disable_alert=true)'),
    ('strategy.entry("L", strategy.long, 2, close, na)', 'strategy.entry(id="L", direction=strategy.long, qty=2, limit=close, stop=na)'),
    ('strategy.exit("X", limit=close)', 'strategy.exit("X", from_entry="", limit=close)'),
    pytest.param('strategy.exit("X", stop=na)', 'strategy.exit("X", from_entry="", stop=na)', id="na-stop-empty-entry"),
    ('strategy.exit("X", limit=close)', 'strategy.exit("X", from_entry=na, limit=close)'),
    pytest.param('strategy.exit("X", stop=na)', 'strategy.exit("X", from_entry=na, stop=na)', id="na-stop-na-entry"),
    ('strategy.entry("L", strategy.long)\nstrategy.exit("X", limit=close)',
     'strategy.entry("L", strategy.long)\nstrategy.exit("X", from_entry=na, limit=close)'),
    ('strategy.exit("X", limit=close)\nstrategy.entry("L", strategy.short)',
     'strategy.exit("X", from_entry=na, limit=close)\nstrategy.entry("L", strategy.short)'),
    # A given alert text is no default. The engine's docs/order-machine.md: an
    # exit's order is made with its price, units, comment and alert text.
    ('strategy.exit("X", limit=close)', 'strategy.exit("X", limit=close, alert_message=na, disable_alert=true)'),
    ('strategy.order("L", strategy.long)', 'strategy.order(id="L", direction=strategy.long, qty=na)'),
    ('strategy.close("L")', 'strategy.close(id="L", alert_message="a", disable_alert=true)'),
    ('strategy.cancel("L")', 'strategy.cancel(id="L")'),
])
def test_default_expansion_families(first, second):
    assert receipt(first) == receipt(second)


@pytest.mark.parametrize(("setup", "value", "expected"), [
    ("", "na", "absent"), ("", "3", "literal"), ("", "-3.5", "literal"),
    ("constant = 3\n", "constant", "literal"),
    ("constant = 3\nalias = constant\n", "alias", "literal"),
    ("var float missing = na\n", "missing", "maybe_na"),
    ("constant = 3\nconstant := 4\n", "constant", "maybe_na"),
    ("", "close", "never_na"), ("", "hl2", "never_na"),
    ("", "hlc3", "never_na"), ("", "ohlc4", "never_na"),
    ("", "hlcc4", "never_na"), ("", "high - low + close", "never_na"),
    ("", "-open", "never_na"), ("factor = 2\n", "close * factor", "never_na"),
    ("", "2 * close", "never_na"), ("", "close * open", "maybe_na"),
    ("", "close / 2", "maybe_na"), ("", "volume", "maybe_na"),
    ("", "close[1]", "maybe_na"),
    ("value = close\n", "value[1]", "maybe_na"),
    ("cond = close > open\nvalue = close\n", "cond ? value : na", "maybe_na"),
    ("", "ta.sma(close, 2)", "maybe_na"),
    ("value = input.float(3)\n", "value", "maybe_na"),
    ("", "input.int(3)", "maybe_na"),
    ("factor = 2\n", "strategy.position_avg_price * factor", "maybe_na"),
    ("f() => 3\n", "f()", "maybe_na"),
    ("value = close\n", "value", "never_na"),
])
def test_numeric_nullability(setup, value, expected):
    assert receipt(setup + f'strategy.entry("L", strategy.long, limit={value})')["calls"][0]["limit"] == expected


@pytest.mark.parametrize(("terms", "expected"), [
    # The receipt keeps its field qty_type. TradingView's entry has no such
    # argument, so it is always absent.
    ("", {"qty_type": "absent", "oca_type": "absent", "oca_name": "absent"}),
    # TradingView takes an input string for oca_type. The word "none" is the default.
    (', oca_type=strategy.oca.none, oca_name=""', {"qty_type": "absent", "oca_type": "absent", "oca_name": "absent"}),
    (', oca_type=strategy.oca.none', {"qty_type": "absent", "oca_type": "absent", "oca_name": "absent"}),
    (', oca_type=strategy.oca.cancel, oca_name="group"', {"qty_type": "absent", "oca_type": "literal:1", "oca_name": "literal"}),
    (', oca_type=input.string("cancel"), oca_name=input.string("group")', {"qty_type": "absent", "oca_type": "dynamic", "oca_name": "dynamic"}),
])
def test_entry_enum_and_text_defaults(terms, expected):
    call = receipt(f'strategy.entry("L", strategy.long{terms})')["calls"][0]
    assert {name: call[name] for name in expected} == expected
    assert set(call) == {"site", "call", "context", "id", "direction", "limit", "stop", "qty", "comment", "oca_name", "oca_type", "qty_type"}


# docs/PUBLIC_CONTRACT.md: the order receipt marks the default (na) as
# absent and a finite constant as literal, even when it names the whole exit.
@pytest.mark.parametrize(("terms", "expected"), [
    ("", "absent"), (", qty_percent=na", "absent"),
    (", qty_percent=100.0", "literal"),
    (", qty_percent=100", "literal"), (", qty_percent=50", "literal"),
    (", qty_percent=close", "never_na"), (", qty_percent=input.float(50)", "maybe_na"),
])
def test_exit_percentage_default_is_lowered_text(terms, expected):
    assert receipt(f'strategy.exit("X", limit=close{terms})')["calls"][0]["qty_percent"] == expected


def test_exit_fields_and_kept_tick_legs():
    call = receipt('strategy.exit("X", limit=close, stop=low, profit=10, loss=5, trail_points=4, trail_offset=2, trail_price=high, qty=1, comment="exit", oca_name="O")')["calls"][0]
    assert call == {
        "site": 0, "call": "exit", "context": "straight", "form": "levels", "id": "literal",
        "from_entry": "global", "target": "dangling", "order": "mixed",
        "limit": "never_na", "stop": "never_na", "trail_points": "literal", "trail_offset": "literal",
        "trail_price": "never_na", "qty": "literal", "qty_percent": "absent", "comment": "literal",
        "oca_name": "literal", "profit_ticks": "literal", "loss_ticks": "literal",
    }
    ticks = receipt('strategy.exit("X", profit=10, loss=5)')["calls"][0]
    assert ticks["profit_ticks"] == ticks["loss_ticks"] == "literal"
    assert ticks["limit"] == ticks["stop"] == "absent"


def test_unpriced_exit_cannot_create_a_cancellation_receipt():
    with pytest.raises(CompileError, match="CE10042"):
        receipt('strategy.exit("X", qty=2, qty_percent=50, oca_name="O")', check_support=False)


def test_exit_keeps_price_and_tick_legs_together():
    body = 'strategy.exit("X", "L", limit=close, stop=low, profit=100, loss=50)'
    cpp = transpile(SOURCE + body)
    # Engine docs/pages/quantity-intent.md: neither quantity is given, so both are na.
    assert (
        'strategy_exit(std::string("X"), std::string("L"), '
        'current_bar_.close, current_bar_.low, '
        'na<double>(), na<double>(), na<double>(), na<double>(), "", '
        'na<double>(), "", 100, 50)'
    ) in cpp


@pytest.mark.parametrize("call", ["entry", "order", "exit", "close", "cancel"])
@pytest.mark.parametrize(("identifier", "expected"), [
    ('"private-literal-ID"', "literal"), ('""', "empty"), ('input.string("L")', "dynamic"),
])
def test_ids(call, identifier, expected):
    terms = ", strategy.long" if call in ("entry", "order") else ", limit=close" if call == "exit" else ""
    result = receipt(f"strategy.{call}({identifier}{terms})")
    assert result["calls"][0]["id"] == expected
    assert "private-literal-ID" not in json.dumps(result)


@pytest.mark.parametrize(("identifier", "expected"), [
    ('"L"', "named"), ('""', "global"), ('na', "global"), ('input.string("L")', "dynamic"),
])
def test_from_entry_ids(identifier, expected):
    assert receipt(f'strategy.exit("X", from_entry={identifier}, limit=close)')["calls"][0]["from_entry"] == expected


@pytest.mark.parametrize(("direction", "expected"), [
    ("strategy.long", "long"), ("strategy.short", "short"),
    ("close > open", "dynamic"),
])
def test_directions(direction, expected):
    assert receipt(f'strategy.entry("L", {direction})')["calls"][0]["direction"] == expected


@pytest.mark.parametrize(("body", "context"), [
    ('strategy.entry("L", strategy.long)', "straight"),
    ('if close > open\n    strategy.entry("L", strategy.long)', "straight"),
    ('switch\n    close > open => strategy.entry("L", strategy.long)', "straight"),
    ('for count = 0 to 1\n    strategy.entry("L", strategy.long)', "repeatable"),
    ('for price in array.from(close)\n    strategy.entry("L", strategy.long)', "repeatable"),
    ('count = 0\nwhile count < 1\n    strategy.entry("L", strategy.long)\n    count += 1', "repeatable"),
    ('f(float price) =>\n    strategy.entry("L", strategy.long, limit=price)\n    price\nvalue = f(close)', "repeatable"),
    ('method enter(float price) =>\n    strategy.entry("L", strategy.long, limit=price)\n    price\nvalue = close.enter()', "repeatable"),
])
def test_context(body, context):
    assert receipt(body)["calls"][0]["context"] == context


def test_each_emitted_helper_clone_has_an_order_descriptor():
    body = '''f(float price) =>
    strategy.entry("L", strategy.long, limit=price)
    ta.sma(price, 2)
value = f(close) + f(open)'''
    cpp = transpile(SOURCE + body)
    result = receipt(body)
    assert cpp.count("strategy_entry(") == len(result["calls"]) == 2
    assert all(call["context"] == "repeatable" for call in result["calls"])
    assert result["entry_ids"]["multi_site"] == 1
    assert result["unmodeled"] == []


def test_immutable_global_is_not_mutated_by_a_same_named_local():
    body = '''value = 5
f(float initial) =>
    float value = initial
    value := value + 1
    value
changed = f(close)
strategy.exit("X", limit=value)'''
    assert receipt(body)["calls"][0]["limit"] == "literal"


def test_block_shadows_do_not_leak_to_sibling_or_outer_sites():
    body = '''value = 5.0
if close > open
    if high > low
        value = close
        strategy.exit("local", limit=value)
    strategy.exit("outer", limit=value)
else
    strategy.exit("sibling", limit=value)'''
    assert [call["limit"] for call in receipt(body)["calls"]] == ["never_na", "literal", "literal"]


@pytest.mark.parametrize("opening_call", ["entry", "order"])
def test_statement_order_and_relations(opening_call):
    result = receipt(f'''strategy.exit("before", "L", limit=high)
strategy.{opening_call}("L", strategy.long)
strategy.exit("after", "L", stop=low)
strategy.{opening_call}("S", strategy.short)
strategy.{opening_call}("shared", strategy.long)
strategy.exit("mixed", "shared", limit=high)
strategy.{opening_call}("shared", strategy.short)
strategy.close("L")
strategy.cancel("S")
strategy.exit("global", limit=high)
strategy.exit("dangling", "absent-id", stop=low)''')
    calls = result["calls"]
    assert [calls[index]["order"] for index in (0, 2, 5)] == ["before", "after", "mixed"]
    assert [calls[index]["target"] for index in (0, 2, 5, 7, 8, 9, 10)] == ["long", "long", "both", "long", "short", "both", "dangling"]
    assert result["entry_ids"] == {"long": 2, "short": 2, "shared": 1, "multi_site": 1}
    assert [call["site"] for call in calls] == list(range(len(calls)))


@pytest.mark.parametrize(("first", "second"), [("entry", "order"), ("order", "entry"), ("order", "order")])
def test_relations_share_ids_across_entry_and_order_sites(first, second):
    result = receipt(f'''strategy.exit("before", "shared", limit=high)
strategy.{first}("shared", strategy.long)
strategy.exit("mixed", "shared", limit=high)
strategy.{second}("shared", strategy.short)
strategy.exit("after", "shared", limit=high)
strategy.close("shared")
strategy.cancel("shared")''')
    calls = result["calls"]
    assert [calls[index]["order"] for index in (0, 2, 4)] == ["before", "mixed", "after"]
    assert all(calls[index]["target"] == "both" for index in (0, 2, 4, 5, 6))
    assert result["entry_ids"] == {"long": 1, "short": 1, "shared": 1, "multi_site": 1}


@pytest.mark.parametrize(("direction", "expected"), [
    ("strategy.long", "long"), ("strategy.short", "short"), ("close > open", "both"),
])
def test_order_id_relations_include_direction(direction, expected):
    result = receipt(f'''strategy.order("O", {direction})
strategy.exit("X", "O", limit=high)
strategy.close("O")
strategy.cancel("O")''')
    assert all(call["target"] == expected for call in result["calls"][1:])
    assert result["calls"][1]["order"] == "after"


def test_empty_order_id_and_dynamic_order_id_relations():
    empty = receipt('''strategy.order("", strategy.short)
strategy.exit("X", limit=high)
strategy.close("")
strategy.cancel("")''')
    assert all(call["target"] == "short" for call in empty["calls"][1:])
    assert empty["entry_ids"] == {"long": 0, "short": 1, "shared": 0, "multi_site": 0}
    dynamic = receipt('''strategy.order(input.string("O"), strategy.long)
strategy.exit("X", "O", limit=high)
strategy.close("O")
strategy.cancel("O")''')
    assert all(call["target"] == "dangling" for call in dynamic["calls"][1:])
    assert dynamic["entry_ids"] == {"long": 0, "short": 0, "shared": 0, "multi_site": 0}


def test_empty_cancel_is_not_a_global_close_target():
    result = receipt('''strategy.entry("L", strategy.long)
strategy.close("")
strategy.cancel("")
strategy.entry("", strategy.short)
strategy.cancel("")''')
    assert [result["calls"][index]["target"] for index in (1, 2, 4)] == ["both", "short", "short"]
    without_empty_entry = receipt('strategy.entry("L", strategy.long)\nstrategy.cancel("")')
    assert without_empty_entry["calls"][1]["target"] == "dangling"


def test_close_all_and_cancel_all_parameters():
    result = receipt('strategy.close_all(comment="bye", immediately=true)\nstrategy.cancel_all()')
    assert result["calls"] == [
        {"site": 0, "call": "close_all", "context": "straight", "comment": "literal", "qty": "absent", "qty_percent": "absent", "immediately": "literal:true"},
        {"site": 1, "call": "cancel_all", "context": "straight"},
    ]


def test_order_zero_quantity_and_oca_parameters():
    call = receipt('strategy.order("O", strategy.short, oca_name="group", oca_type=strategy.oca.reduce)')["calls"][0]
    assert call["qty"] == "absent"
    assert call["oca_name"] == "literal" and call["oca_type"] == "literal:2"
    assert set(call) == {"site", "call", "context", "id", "direction", "qty", "limit", "stop", "oca_name", "oca_type"}


def test_unmodeled_and_read_only_calls():
    result = receipt('''strategy.risk.max_position_size(10)
strategy.risk.max_intraday_filled_orders(5)
profit = strategy.closedtrades.profit(0)
value = strategy.convert_to_account(close)
strategy.cancel_all()''')
    assert result["unmodeled"] == ["strategy.risk.max_intraday_filled_orders", "strategy.risk.max_position_size"]


def test_settings_echo_and_pooc_false():
    result = receipt('strategy.cancel_all()', '//@version=6\nstrategy("default")\n')
    assert result["process_orders_on_close"] is False
    assert result["settings"] == {
        "initial_capital": 100000.0, "default_qty_type": "percent_of_equity", "default_qty_value": 100.0,
        "pyramiding": 1, "commission_type": "percent", "commission_value": 0.0, "slippage": 0,
        "margin_long": 100.0, "margin_short": 100.0, "close_entries_rule": "FIFO",
    }
    customized = receipt('', '//@version=6\nstrategy("settings", process_orders_on_close=true, initial_capital=12345, default_qty_type=strategy.cash, default_qty_value=20, pyramiding=2, commission_type=strategy.commission.cash_per_contract, commission_value=1.5, slippage=2, margin_long=0, margin_short=50, close_entries_rule="ANY")\n')
    assert customized["process_orders_on_close"] is True
    assert customized["settings"] == {
        "initial_capital": 12345.0, "default_qty_type": "cash", "default_qty_value": 20.0,
        "pyramiding": 2, "commission_type": "cash_per_contract", "commission_value": 1.5,
        "slippage": 2, "margin_long": 0.0, "margin_short": 50.0, "close_entries_rule": "ANY",
    }


@pytest.mark.parametrize("body", [
    'strategy.entry("L", strategy.long)',
    'value = time("1", bars_back=-1)\nstrategy.entry("L", strategy.long)',
    'if session.isfirstbar or session.islastbar or session.isfirstbar_regular or session.islastbar_regular\n    strategy.entry("L", strategy.long)',
    'if barstate.islast or barstate.islastconfirmedhistory\n    strategy.entry("L", strategy.long)',
    'value = last_bar_index + bar_index\nstrategy.entry("L", strategy.long)',
    'value = request.security(syminfo.tickerid, "5", close)\nstrategy.entry("L", strategy.long)',
    'value = session.ismarket\nstrategy.entry("L", strategy.long)',
    'strategy.entry("L", strategy.long, comment="session_islastbar_")\nplot(close, title="pine_time_offset")',
])
def test_host_emission_superset_of_token_crosscheck(body):
    cpp = transpile(SOURCE + body)
    result = receipt(body)
    assert scan_host_reads(cpp) <= set(result["host_reads"])


def test_host_reads_names_policy_setter_for_non_readers_only():
    declaration = '//@version=6\nstrategy("trade history host reads")\n'
    non_reader = receipt("", declaration)
    reader = receipt("closed_profit = strategy.closedtrades.profit(0)\n", declaration)
    assert "set_trade_history_streamable" in non_reader["host_reads"]
    assert "set_trade_history_streamable" not in reader["host_reads"]
    assert "closed_trade_profit" in reader["host_reads"]


@pytest.mark.parametrize(("body", "call", "extra_reads"), [
    pytest.param(
        'daily = request.security(syminfo.tickerid, "D", close, '
        'lookahead = barmerge.lookahead_on)\nplot(daily)\n',
        "register_security_eval(",
        ["clear_security", "configure_security_evaluators", "evaluate_security",
         "input_tf_", "register_security_eval", "security_eval_states_"],
        id="daily-close",
    ),
    pytest.param(
        'x = timeframe.change("D")\n',
        "tf_change(",
        ["current_bar_", "script_tf_", "syminfo_", "tf_change"],
        id="timeframe-change",
    ),
])
def test_host_reads_for_a_daily_close_and_a_timeframe_change(body, call, extra_reads):
    cpp = transpile('//@version=6\nstrategy("host reads")\n' + body)
    assert call in cpp, f"NOT COMPARED: expected {call} in the emitted C++, got no such call"
    # Include the standard strategy scaffold in the exact receipt comparison.
    # The settings check calls the host's settings_in_use() (pine_strategy_host.hpp),
    # so the program itself reads no stream phase.
    # expectation corrected: no host class -> "BacktestEngine", because the list of the
    # host's members is written from the headers and names the class itself.
    # expectation corrected: load_script_state and save_script_state without a request alone ->
    # in both, because a live run saves what a script with requests keeps, too
    # (codegen/saved_state.py), and the class answers the engine's two calls for that.
    assert _receipt_from_cpp(cpp)["host_reads"] == sorted([
        "BacktestEngine", "commit_script_state", "config_", "configure_pine_strategy",
        "fill_report", "inputs_", "last_error", "last_error_", "load_script_state",
        "on_source_bar", "override_", "prepare_script_run", "restore_script_state", "run",
        "save_script_state", "set_input", "set_magnifier_volume_weighted",
        "set_strategy_override", "set_trade_history_streamable", "snapshot_script_state",
        *extra_reads,
    ])


@pytest.mark.parametrize("timeframe,result_name,marked", (
    pytest.param('close > open ? "1D" : "240"', "requested_bar", True, id="selected"),
    pytest.param('close > open ? "1D" : "240"', "mark_security_series_selected", True, id="same-name"),
    pytest.param('"240"', "mark_security_series_selected", False, id="fixed"),
))
def test_series_mark_in_receipt_identifies_only_the_engine_call(timeframe, result_name, marked):
    cpp = transpile(SOURCE + f'chosen_tf = {timeframe}\n'
                    f'{result_name} = request.security(syminfo.tickerid, chosen_tf, bar_index)\n'
                    f'plot({result_name})\n')
    mark = "mark_security_series_selected"
    assert (mark in _receipt_from_cpp(cpp)["host_reads"]) == marked
    assert (mark in scan_host_reads(cpp)) == marked


@pytest.mark.parametrize(("cpp", "reads"), [
    pytest.param("mark_security_series_selected(sec_id);", {"mark_security_series_selected"},
                 id="series-timeframe-mark"),
    pytest.param("cfg.initial_capital = 5000.0;", set(), id="config-field"),
    pytest.param("overrides.initial_capital = std::stod(value);", set(), id="override-field"),
    pytest.param("cfg\n    .initial_capital = 5000.0;", set(), id="dot-on-the-next-line"),
    pytest.param("ring.replace(member, value);", set(), id="method-of-another-object"),
    pytest.param("cached_run_ = versions.run();", set(), id="member-of-a-version-clock"),
    pytest.param("double x = initial_capital;", {"initial_capital"}, id="bare-read"),
    pytest.param("double x = this->initial_capital;", {"initial_capital"}, id="this-read"),
    pytest.param("this->replace(a, b);", {"replace"}, id="this-call"),
    pytest.param("strat->run(bars, n);", {"run"}, id="strategy-pointer-call"),
    pytest.param("x = bar_index_ + cfg.initial_capital;", {"bar_index_"}, id="mixed"),
    pytest.param(
        "template <typename H, typename V>\nvoid replace(H& handle, V&& value) {\n"
        "    handle = std::forward<V>(value);\n}\n",
        set(), id="helper-method-definition",
    ),
    pytest.param("void replace(int a) const {\n}\n", set(), id="const-helper-method"),
    pytest.param(
        "void restore_script_state() override {\n}\n", {"restore_script_state"},
        id="host-override-definition",
    ),
    pytest.param("void replace(int a) const override {\n}\n", {"replace"}, id="const-override"),
    pytest.param("return replace(a, b);", {"replace"}, id="call-after-return"),
    pytest.param("if (ready) replace(a, b);", {"replace"}, id="call-after-condition"),
    pytest.param("x = 2.0 * replace(a);", {"replace"}, id="call-in-an-expression"),
])
def test_scan_counts_host_members_and_not_members_of_other_objects(cpp, reads):
    assert scan_host_reads(cpp) == reads
    recorded: set[str] = set()
    HostReadLines(recorded).append(cpp)
    assert recorded == reads


def test_host_reads_omit_the_config_field_of_the_declared_capital():
    declaration = '//@version=6\nstrategy("config capital", initial_capital=5000)\n'
    body = 'strategy.entry("L", strategy.long)\n'
    cpp = transpile(declaration + body)
    assert "cfg.initial_capital = 5000.0;" in cpp
    reads = set(receipt(body, declaration)["host_reads"])
    assert "initial_capital" not in reads
    assert scan_host_reads(cpp) <= reads


def test_host_reads_omit_the_array_journal_helpers_own_replace_method():
    source = (Path(__file__).parent / "fixtures" / "array_history_tv" / "ahist_ref.pine").read_text(
        encoding="utf-8")
    cpp = transpile(source)
    assert "replace(" in cpp
    assert "replace" not in receipt(source, "")["host_reads"]
    assert "replace" not in scan_host_reads(cpp)


def test_host_strings_do_not_create_reads():
    result = receipt('strategy.entry("L", strategy.long, comment="session_islastbar_")\nplot(close, title="pine_time_offset")')
    assert "session_islastbar_" not in result["host_reads"]
    assert "pine_time_offset" not in result["host_reads"]
    reads = set()
    lines = HostReadLines(reads)
    lines.extend(['/* session_islastbar_', 'pine_time_offset */', 'std::string("barstate_islast_");', "current_bar_.close;"])
    assert reads == {"current_bar_"}


def test_host_recording_does_not_use_the_tu_crosscheck(monkeypatch):
    def forbidden_scan(_cpp):
        pytest.fail("emission must not depend on the cross-check scanner")

    monkeypatch.setattr("pineforge_codegen.codegen.order_shapes.scan_host_reads", forbidden_scan)
    result = receipt('value = session.ismarket\nstrategy.entry("L", strategy.long)')
    assert "session_ismarket_" in result["host_reads"]


@pytest.mark.parametrize("mutator", [
    "append", "extend", "extend_generator", "insert", "setitem", "setslice",
    "setslice_generator", "set_extended_slice", "iadd", "iadd_generator", "imul",
])
def test_host_line_writes_record_reads_and_preserve_list_behavior(mutator):
    fragments = ['std::string("session_islastbar_"); current_bar_.close;']
    reads = set()
    lines = HostReadLines(reads)
    expected = []
    if mutator == "append":
        lines.append(fragments[0])
        expected.append(fragments[0])
    elif mutator.startswith("extend"):
        values = iter(fragments) if mutator.endswith("generator") else fragments
        lines.extend(values)
        expected.extend(fragments)
    elif mutator == "insert":
        lines.insert(0, fragments[0])
        expected.insert(0, fragments[0])
    elif mutator == "setitem":
        lines.append("placeholder")
        lines[0] = fragments[0]
        expected = fragments
    elif mutator.startswith("setslice"):
        lines.extend(["first", "last"])
        values = iter(fragments) if mutator.endswith("generator") else fragments
        lines[1:1] = values
        expected = ["first", *fragments, "last"]
    elif mutator == "set_extended_slice":
        lines.extend(["first", "last"])
        lines[::2] = iter(fragments)
        expected = [fragments[0], "last"]
    elif mutator.startswith("iadd"):
        original = lines
        values = iter(fragments) if mutator.endswith("generator") else fragments
        lines += values
        assert lines is original
        expected += fragments
    elif mutator == "imul":
        lines.extend(fragments)
        reads.clear()
        original = lines
        lines *= 2
        assert lines is original
        expected = fragments * 2
    assert lines == expected
    assert reads == {"current_bar_"}


@pytest.mark.parametrize("mutator", ["extend", "iadd"])
def test_host_line_self_extension_is_bounded(mutator):
    lines = HostReadLines(set())
    lines.append("current_bar_.close;")
    if mutator == "extend":
        lines.extend(lines)
    else:
        lines += lines
    assert lines == ["current_bar_.close;"] * 2
    assert lines.reads == {"current_bar_"}


@pytest.mark.parametrize("mutator", ["delitem", "delslice", "pop", "remove", "reverse", "sort"])
def test_host_line_rewrites_record_newly_exposed_reads(mutator):
    reads = set()
    lines = HostReadLines(reads)
    lines.extend(["/*", "current_bar_.close;", "*/"])
    assert reads == set()
    if mutator == "delitem":
        del lines[0]
    elif mutator == "delslice":
        del lines[:1]
    elif mutator == "pop":
        assert lines.pop(0) == "/*"
    elif mutator == "remove":
        lines.remove("/*")
    elif mutator == "reverse":
        lines.reverse()
    elif mutator == "sort":
        lines.sort(key={"current_bar_.close;": 0, "/*": 1, "*/": 2}.__getitem__)
    assert reads == {"current_bar_"}
    assert scan_host_reads("\n".join(lines)) <= reads


@pytest.mark.parametrize("mutator", ["clear", "imul_zero", "delall", "setslice"])
def test_host_line_deletion_retains_reads_and_resets_comment_state(mutator):
    lines = HostReadLines(set())
    lines.extend(["current_bar_.close;", "/*"])
    if mutator == "clear":
        lines.clear()
    elif mutator == "imul_zero":
        lines *= 0
    elif mutator == "delall":
        del lines[:]
    elif mutator == "setslice":
        lines[:] = iter(())
    assert lines == []
    lines.append("barstate_islast_;")
    assert lines.reads == {"current_bar_", "barstate_islast_"}


@pytest.mark.parametrize(("expression", "expected"), [
    ('""', "absent"), ('"exit"', "literal"), ('input.string("exit")', "dynamic"),
])
def test_comment_classes(expression, expected):
    assert receipt(f'strategy.close("L", comment={expression})')["calls"][0]["comment"] == expected


@pytest.mark.parametrize(("expression", "expected"), [
    ("false", "absent"), ("true", "literal:true"), ("input.bool(false)", "dynamic"),
])
def test_immediately_classes(expression, expected):
    assert receipt(f'strategy.close_all(immediately={expression})')["calls"][0]["immediately"] == expected


def test_legacy_receipts_are_byte_identical():
    fixture = Path(__file__).parent / "fixtures" / "order_shapes_legacy.json"
    frozen = json.loads(fixture.read_text())
    documents = re.findall(RECEIPT_PATTERN, transpile(frozen["source"]))
    capabilities, confirmed = frozen["documents"]
    # The stored confirmed-bar receipt also lists order forms; all else is unchanged.
    listed = '"orders":["close:market","entry:market"],'
    assert listed in confirmed
    assert [json.loads(document) for document in documents[:2]] == [
        capabilities, confirmed.replace(listed, "")]


def test_order_shapes_exports_compile():
    compile_cpp(transpile(SOURCE + 'strategy.entry("L", strategy.long)\nstrategy.close("L")'), label="order_shapes")
