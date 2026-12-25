"""A lower-timeframe array should use the same symbol decision as a scalar request."""

import math

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.ast_nodes import VarDecl
from pineforge_codegen.diagnostic_codes import render_diagnostic
from pineforge_codegen.errors import Level
from pineforge_codegen.external_requests import (
    CHART_FALLBACK_ANNOTATION, CHART_LOWERING, DRAWN_LOWERING, FEED_LOWERING, LOWERING_ANNOTATION,
)
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.limits import iter_ast_nodes
from pineforge_codegen.parser import Parser
from pineforge_codegen.support_checker import SupportChecker
from tests._e2e import reference_codegen, skip_unless_e2e_env, transpile_json
from tests._legacy_cpp import legacy_tickerid_cpp, without_ticker_question
from tests._list_memory import without_list_memory
from tests._requests import build, hourly, run, write_root


HEAD = '//@version=6\nstrategy("Requests")\n'
CHOICE = 'useChart = input.bool(true, "Use chart")\n'
OTHER = '"AAA:YYY"'
EITHER = 'useChart ? syminfo.tickerid : "AAA:YYY"'
SYMBOLS = pytest.mark.parametrize("symbol", [OTHER, EITHER], ids=["other", "selectable"])
TRADE = 'if price > open\n    strategy.entry("Entry", strategy.long)\n'
BASE = "6e8a48b888f5e11f77137dc418ba4807940196eb"


def _checked(source):
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    diagnostics = SupportChecker(program, filename="<test>").check()
    errors = [d.message for d in diagnostics if d.level == Level.ERROR]
    assert not errors, f"NOT COMPARED: expected no support errors; got {errors}"
    calls = [node.value for node, _ in iter_ast_nodes(program)
             if isinstance(node, VarDecl) and node.name == "sample"]
    assert len(calls) == 1, f"NOT COMPARED: expected one sample; got {len(calls)}"
    notes = calls[0].annotations or {}
    return (notes.get(LOWERING_ANNOTATION), notes.get(CHART_FALLBACK_ANNOTATION, False)), [
        d.message for d in diagnostics]


def _price(kind, arguments, field=""):
    binding = f"sample = request.{kind}({arguments})\n"
    if kind == "security":
        return binding + f"price = sample{field}\n"
    # Read the actual element. An array.* call would itself give the trade
    # slice a reason, even when the price only reaches a plot or an alert.
    return binding + f"float price = na\nfor part in sample\n    price := part{field}\n"


def _block(body):
    return "".join("    " + line + "\n" for line in body.splitlines())


def _compare(body, expected, fallback=False):
    (scalar, scalar_messages), (array, array_messages) = (
        _checked(HEAD + CHOICE + body(kind)) for kind in ("security", "security_lower_tf"))
    assert scalar == (expected, fallback), (
        f"NOT COMPARED: expected scalar {(expected, fallback)}; got {scalar}: {scalar_messages}")
    assert array == scalar, array_messages
    return array_messages


@SYMBOLS
def test_trade_reads_the_requested_feed(symbol):
    messages = _compare(lambda kind: _price(kind, f'{symbol}, "1", close') + TRADE,
                        FEED_LOWERING, fallback=symbol == EITHER)
    assert not any("no data is pinned" in message or "bars PineForge reads from the chart" in message
                   for message in messages), messages


@pytest.mark.parametrize("symbol", [EITHER], ids=["selectable"])
def test_only_the_plot_and_alert_read_the_price(symbol):
    sinks = "plot(price)\nalert(str.tostring(price))\n"
    _compare(lambda kind: _price(kind, f'{symbol}, "1", close') + sinks, DRAWN_LOWERING)


def _display_source(kind):
    return (HEAD + _price(kind, f'{OTHER}, "1", close')
            + "plot(price)\nalert(str.tostring(price))\n"
            + "// @pf-trace sink_price=price\n"
            + 'if bar_index == 0\n    strategy.entry("Entry", strategy.long, qty=1)\n'
            + 'if bar_index == 2\n    strategy.close("Entry")\n')


def _display_value_and_note(kind, result):
    decision, _ = _checked(_display_source(kind))
    assert decision == ("inert", False)
    note = (f'request.{kind}("AAA:YYY", "1", ...) at line 3: '
            "value reaches only display/alert sinks; lowered to na; trades are unaffected.")
    assert note in [d["message"].partition(" — ")[0] for d in result["diagnostics"]
                    if d["severity"] == Level.NOTE.value]
    assert result["requests"] == []
    cpp = result["cpp"]
    target = "sample" if kind == "security" else "price"
    assert f"{target} = na<double>();" in cpp
    assert "register_security_eval(" not in cpp
    assert "register_security_lower_tf_eval(" not in cpp


@pytest.mark.parametrize("kind", ["security", "security_lower_tf"])
def test_display_only_foreign_value_and_note(kind, tmp_path):
    pine = tmp_path / "display.pine"
    pine.write_text(_display_source(kind), encoding="utf-8")
    result = transpile_json(pine)
    assert result["ok"], result["diagnostics"]
    _display_value_and_note(kind, result)


@pytest.mark.parametrize("kind", ["security", "security_lower_tf"])
def test_display_only_runner_with_and_without_feed(kind, tmp_path):
    engine = skip_unless_e2e_env()
    work = tmp_path / kind.replace("_", "-")
    built = build(_display_source(kind), work)
    chart = hourly("AAA:XXX", 1_800_000_000_000, 6, minutes=15)
    chart_csv = tmp_path / "chart.csv"
    chart_csv.write_text("timestamp,open,high,low,close,volume\n" + "".join(
        f"{at},{price},{price},{price},{price},10\n" for at, _, price in chart.bars))
    opens = {at for at, _, _ in chart.bars}
    other = hourly("AAA:YYY", chart.bars[0][0], 15 * len(opens), minutes=1)
    root = write_root(tmp_path, work.name, chart.symbol, chart.timeframe, [other])
    trades = []
    for tag, installed in (("pinned", root), ("absent", None)):
        _display_value_and_note(kind, built)
        result = run(engine, work, chart_csv, installed, tickerid=chart.symbol, tag=tag,
                     inputs={"input_tf": chart.timeframe, "script_tf": chart.timeframe})
        assert result.ok, f"NOT COMPARED: {tag} expected success; got {result.error}"
        assert result.trace.keys() == opens, (
            f"NOT COMPARED: {tag} expected chart opens {opens}; got {set(result.trace)}")
        for at, row in result.trace.items():
            assert "sink_price" in row, f"NOT COMPARED: {tag} {at} expected sink_price; got {row}"
            assert math.isnan(row["sink_price"]), (tag, at, row)
        assert len(result.trades.splitlines()) > 1, (
            f"NOT COMPARED: {tag} expected a closed trade; got {result.trades!r}")
        trades.append(result.trades)
    assert trades[0] == trades[1]


def test_foreign_array_registers_its_symbol_and_timeframe():
    cpp = transpile(HEAD + CHOICE + _price("security_lower_tf", f'{OTHER}, "1", close') + TRADE)
    assert 'const std::string _pf_symbol = std::string("AAA:YYY");' in cpp
    assert 'register_security_lower_tf_eval(0, _pf_symbol, "1", input_tf_);' in cpp


@pytest.mark.parametrize("argument, last", [
    pytest.param("ignore_invalid_symbol = true", ", true", id="named"),
    pytest.param("true", ", true", id="fourth"),
    pytest.param("ignore_invalid_symbol = useChart",
                 ', static_cast<bool>(get_input_bool("Use chart", true))', id="input"),
    pytest.param("ignore_invalid_symbol = false", "", id="false"),
])
def test_foreign_array_registers_the_invalid_symbol_flag(argument, last):
    # The last parameter of the engine's registration; its header has it false
    # by default.
    cpp = transpile(HEAD + CHOICE + _price("security_lower_tf", f'{OTHER}, "1", close, {argument}')
                    + TRADE)
    assert f'register_security_lower_tf_eval(0, _pf_symbol, "1", input_tf_{last});' in cpp


def test_foreign_array_commits_history_on_every_delivered_bar():
    cpp = transpile(HEAD + _price("security_lower_tf", f'{OTHER}, "1", close[1]') + TRADE)
    assert ("if (pineforge::source::PineStrategyHost::current_request_delivery(0).actual_complete) {\n"
            "            _sec0_hist_close.push(bar.close);\n"
            "        }") in cpp


@SYMBOLS
@pytest.mark.parametrize("arguments", [
    pytest.param('close > open ? ({symbol}) : "AAA:XXX", "1", close', id="symbol"),
    pytest.param('{symbol}, close > open ? "1" : "2", close', id="timeframe"),
    pytest.param('{symbol}, "1", close, ignore_invalid_symbol = close > open', id="ignore"),
])
def test_an_argument_that_changes_by_bar_reads_the_feed(symbol, arguments):
    args = arguments.format(symbol=symbol)
    _compare(lambda kind: _price(kind, args) + TRADE, FEED_LOWERING, fallback=symbol == EITHER)


@SYMBOLS
@pytest.mark.parametrize("setup, arguments, field", [
    pytest.param('rows = input.int(2)\n', '{symbol}, "1", request.footprint(rows, 70)',
                 ".delta()", id="footprint-rows"),
    pytest.param('area = input.int(70)\n', '{symbol}, "1", request.footprint(2, area)',
                 ".delta()", id="footprint-area"),
    pytest.param("", '{symbol}, "1", request.earnings(syminfo.tickerid)', "", id="earnings"),
    pytest.param('readPaid() => request.earnings(syminfo.tickerid)\n',
                 '{symbol}, "1", readPaid()', "", id="earnings-in-a-function"),
])
def test_feed_blockers(symbol, setup, arguments, field):
    args = arguments.format(symbol=symbol)
    _compare(lambda kind: setup + _price(kind, args, field) + TRADE,
             CHART_LOWERING if symbol == EITHER else "unpinned")


@SYMBOLS
@pytest.mark.parametrize("setup, payload", [
    pytest.param("", 'request.security(syminfo.tickerid, "1", close)', id="written"),
    pytest.param('readClose() => request.security(syminfo.tickerid, "1", close)\n', "readClose()",
                 id="in-a-function"),
])
def test_an_expression_that_makes_a_request_reads_the_feed(symbol, setup, payload):
    # expectation corrected: CHART_LOWERING and "unpinned" -> FEED_LOWERING, because a request
    # inside another one runs on the bars of that one now, whichever symbol they have.
    _compare(lambda kind: setup + _price(kind, f'{symbol}, "1", {payload}') + TRADE,
             FEED_LOWERING, fallback=symbol == EITHER)


@SYMBOLS
def test_a_request_inside_another_evaluator_reads_the_feed(symbol):
    def body(kind):
        helper = _block(_price(kind, f'{symbol}, "1", close') + "price\n")
        return ("readPrice() =>\n" + helper
                + 'price = request.security(syminfo.tickerid, "2", readPrice())\n' + TRADE)

    # expectation corrected: as above.
    _compare(body, FEED_LOWERING, fallback=symbol == EITHER)


@SYMBOLS
@pytest.mark.parametrize("start, end", [
    pytest.param('if close > open\n    localSymbol = "AAA:YYY"\n', "", id="block"),
    pytest.param("type Holder\n    float value\nmethod submit(Holder self, string localSymbol) =>\n",
                 '    price\nholder = Holder.new(open)\nresult = holder.submit("AAA:YYY")\n',
                 id="method"),
    pytest.param("submit(float value) => value\nsubmit(string localSymbol) =>\n",
                 '    price\nresult = submit("AAA:YYY")\n', id="overload"),
])
def test_a_symbol_registration_cannot_resolve_reads_the_feed(symbol, start, end):
    local = symbol.replace(OTHER, "localSymbol")
    _compare(lambda kind: start + _block(_price(kind, f'{local}, "1", close') + TRADE) + end,
             FEED_LOWERING, fallback=symbol == EITHER)


@pytest.mark.parametrize("flag", ["gaps", "lookahead"])
def test_scalar_merge_flag_needing_a_bar_still_blocks_the_feed(flag):
    # Only the scalar API has these slots.
    choice = f"close > open ? barmerge.{flag}_on : barmerge.{flag}_off"
    decision, _ = _checked(HEAD + _price("security", f'{OTHER}, "1", close, {flag}={choice}') + TRADE)
    assert decision == ("unpinned", False)


def test_lower_fourth_argument_is_the_invalid_symbol_flag():
    def body(kind):
        option = "ignore_invalid_symbol=true" if kind == "security" else "true"
        return _price(kind, f'{OTHER}, "1", close, {option}') + TRADE

    _compare(body, FEED_LOWERING)


@pytest.mark.parametrize("symbol", ["syminfo.tickerid", "syminfo.ticker"])
def test_chart_keeps_its_diagnostics_and_generated_code(symbol, tmp_path):
    source = HEAD + f'sample = request.security_lower_tf({symbol}, "1", close)\n'
    # expectation corrected: no diagnostic for syminfo.ticker -> PF-W2020, because a request of
    # the ticker without its exchange is warned of (docs/PUBLIC_CONTRACT.md).
    added = [render_diagnostic("PF-W2020", {})[0]] if symbol == "syminfo.ticker" else []
    assert _checked(source) == ((None, False), added)
    reference = reference_codegen(BASE)
    assert reference is not None, f"NOT COMPARED: expected base {BASE}; got no reference tree"
    pine = tmp_path / "chart.pine"
    pine.write_text(source, encoding="utf-8")
    base = transpile_json(pine, root=reference)
    current = transpile_json(pine)
    assert base["ok"] and current["ok"], (
        f"NOT COMPARED: base={base['diagnostics']}; current={current['diagnostics']}")
    assert [d for d in current["diagnostics"]
            if d["message"].partition(" — ")[0] not in added] == base["diagnostics"]
    # expectation corrected: the same C++ for syminfo.ticker -> one question more, because the run
    # stops if the host has told another listing for the ticker (docs/PUBLIC_CONTRACT.md).
    cpp = without_ticker_question(current["cpp"])
    assert (cpp != current["cpp"]) == (symbol == "syminfo.ticker")
    assert (
        "    void configure_security_evaluators() override {\n"
        "        security_eval_states_.clear();\n"
        '        register_security_lower_tf_eval(0, "1", input_tf_);\n'
        "    }\n"
    ) in cpp
    assert (
        "        if (security_lower_tf_sub_bar_index(0) == 0) _req_sec_lower_tf_0.clear();\n"
        "        _req_sec_lower_tf_0.push_back(bar.close);\n"
    ) in without_list_memory(cpp)
    assert legacy_tickerid_cpp(cpp).encode("utf-8") == base["cpp"].encode("utf-8")
