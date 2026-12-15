"""A chart ID and a request's candle transform belong to the resolved symbol."""

import re

from pineforge_codegen import transpile
from tests.test_strategy_capabilities import emitted_confirmed_receipt
from tests.test_syminfo_prefix import _requested_main_ids


PRELUDE = '//@version=6\nstrategy("symbol equivalence")\n'


def test_main_tickerid_reads_the_chart_id_verbatim():
    # Outside a request both fields name the chart, including any contract suffix.
    def chart_id(field):
        cpp = transpile(PRELUDE + f"chartId = syminfo.{field}\n")
        (value,) = re.findall(r"^\s+chartId = (.*);$", cpp, re.MULTILINE)
        return value

    assert chart_id("tickerid") == chart_id("main_tickerid") == "syminfo_.tickerid"


def test_main_tickerid_keeps_the_chart_id_inside_a_foreign_request():
    def script(chart_id):
        return transpile(PRELUDE + (
            'price = request.security("PF:A", "60", close)\n'
            f'chartId = {chart_id}\n'
            'if price > close and chartId == syminfo.tickerid\n    strategy.entry("L", strategy.long)\n'
        ))

    # Both use the ID only when that feed has published a price.
    chart = script("syminfo.tickerid")
    requested = script('request.security("PF:A", "60", syminfo.main_tickerid)')
    (direct,) = re.findall(r"^\s+chartId = (.*);$", chart, re.MULTILINE)
    setup = requested.split("void configure_security_evaluators() override {")[1].split("\n    }")[0]
    evaluator = requested.split("void _eval_security_1(")[1].split("\n    }")[0]
    (saved,) = re.findall(rf"(this->\w+) = {re.escape(direct)};", setup)
    (read,) = re.findall(r"_req_sec_1 = (.*);", evaluator)
    assert read == f"_pf_derive_main_tickerid({saved}, {direct})"


def test_main_tickerid_on_modified_chart_keeps_main_request_result(tmp_path):
    # 6bdbf0ab: codegen/tables.py:651 uses the active ID; codegen/helpers_syminfo.py:72-80
    # removes the numbered suffix only after a nonempty symbol stem.
    chart = '={"session":"extended","symbol":"XEX:ABC12!"}'
    wrapped = r'={"symbol":"XEX:ABC,\"x:y\"12!"}'
    assert _requested_main_ids(tmp_path, [
        (chart, chart),
        (chart, "OTHER:XYZ3!"),
        ('={"symbol":"XEX:ABC12!","adjustment":"dividends"}', "OTHER:XYZ"),
        ('={"type":"HeikinAshi","symbol":{"symbol":"XEX:ABC12!"}}', "OTHER:XYZ3!"),
        ("XEX:ABC12!", "OTHER:XYZ3!"),
        (wrapped, "OTHER:XYZ3!"),
    ]) == [chart, "OTHER:XYZ", "OTHER:XYZ", "OTHER:XYZ", "XEX:ABC12!", wrapped]


def test_main_tickerid_registers_the_chart_symbol():
    def request(field):
        cpp = transpile(PRELUDE + (
            f'a = request.security(syminfo.{field}, "60", close)\n'
            'if a > close\n    strategy.entry("L", strategy.long)\n'
        ))
        return re.findall(r"register_security_eval\((.*)\);", cpp)

    assert request("tickerid") == request("main_tickerid") == [
        '0, "60", input_tf_, false, false',
    ]


def test_ticker_inherit_preserves_and_standard_clears_heikinashi():
    def registrations(symbol):
        cpp = transpile(PRELUDE + (
            'candles = ticker.heikinashi(syminfo.tickerid)\n'
            f'selected = {symbol}\n'
            'a = request.security(selected, "60", close)\n'
            'b = request.security(ticker.standard(selected), "60", close)\n'
            'if a > b\n    strategy.entry("L", strategy.long)\n'
        ))
        return re.findall(r"register_security_eval\((.*)\);", cpp)

    direct = registrations("candles")
    inherited = registrations("ticker.inherit(candles, syminfo.tickerid)")
    assert direct == inherited == [
        '0, "60", input_tf_, false, false, true',
        '1, "60", input_tf_, false, false',
    ]


def test_ticker_inherit_keeps_helper_contexts_and_target_symbol():
    def contexts(ticker):
        receipt = emitted_confirmed_receipt(PRELUDE + (
            'readBars(s) => request.security(s, "60", close)\n'
            'donor = ticker.heikinashi(syminfo.ticker)\n'
            f'a = readBars({ticker})\n'
            'b = readBars(syminfo.tickerid)\n'
            'if a > b\n    strategy.entry("L", strategy.long)\n'
        ))
        return [(site["symbol"], site["heikinashi"]) for site in receipt["requests"]]

    direct = contexts("ticker.heikinashi(syminfo.tickerid)")
    inherited = contexts("ticker.inherit(symbol=syminfo.tickerid, from_tickerid=donor)")
    assert direct == inherited == [("syminfo.tickerid", True), ("syminfo.tickerid", False)]
