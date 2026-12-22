"""Constant arguments must behave like the values they denote."""

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import CompileError
from tests.test_strategy_capabilities import emitted_receipt


HEAD = '//@version=6\nstrategy("Constant spellings")\n'
TRADE = 'if x > 0\n    strategy.entry("L", strategy.long)\n'


def _diagnostics(body):
    result = transpile_full(HEAD + body)
    return [(d.code, d.message) for d in result["diagnostics"]]


def test_drawing_field_current_bar_subscript():
    body = (
        "const int offset = 0\n"
        "type DrawState\n    line ln = na\n"
        "var DrawState d = DrawState.new()\n"
        "d.ln := line.new(0, close, 1, close)\n"
        "same = d.ln[{}]\n"
    )
    assert _diagnostics(body.format("0")) == _diagnostics(body.format("offset"))


@pytest.mark.parametrize("name", ["time", "time_close"])
def test_current_bar_time_offsets(name):
    def lower(bars, periods):
        cpp = transpile(
            HEAD + "const int step = 3\n"
            f'x = {name}("60", bars_back = {bars}, timeframe_bars_back = {periods})\n'
            + TRADE
        )
        return [line.strip() for line in cpp.splitlines()
                if f"pine_{name}(current_bar_.timestamp," in line]

    direct = lower("0", "0")
    assert direct
    assert lower("step - 3", "1 - 1") == direct


def test_untracked_parameter_history_warning():
    body = (
        "f(array<float> values) =>\n"
        "    offset = 2 - 2\n"
        "    array.size(values[{}])\n"
        "a = array.from(close)\nx = f(a)\n" + TRADE
    )
    direct = _diagnostics(body.format("0"))
    assert not any("no stored history" in message for _, message in direct)
    assert _diagnostics(body.format("offset")) == direct


def test_mutable_chart_point_current_bar_history():
    body = (
        "var p = chart.point.from_index(0, 0)\n"
        "p.price := close\n"
        "x = (p[{}]).price\n" + TRADE
    )
    assert _diagnostics(body.format("0")) == _diagnostics(body.format("3 - 3"))


def test_gaps_on_metadata_without_support_checker():
    # A currency request exposes the registration metadata even without
    # the support checker's foreign-feed admission.
    def metadata(gaps):
        result = transpile_full(
            HEAD + "policy = barmerge.gaps_on\n"
            f'x = request.security("SYNTH:OTHER", "60", close, {gaps}, currency = currency.CAD)\n'
            + TRADE, check_support=False,
        )
        entry, = result["requests"]
        return entry

    direct = metadata("barmerge.gaps_on")
    assert direct["gaps"] is True
    assert metadata("policy") == direct


def test_chart_request_accepts_fixed_gaps_off():
    body = (
        HEAD + "policy = barmerge.gaps_off\n"
        'x = request.security(syminfo.tickerid, "60", close, gaps = {})\n' + TRADE
    )
    direct = emitted_receipt(body.format("barmerge.gaps_off"))
    assert direct["requests"][0]["gaps"] == "barmerge.gaps_off"
    assert emitted_receipt(body.format("policy")) == direct


def test_foreign_feed_gaps_admission():
    def request(gaps):
        result = transpile_full(
            HEAD + "policy = barmerge.gaps_on\nalias = policy\n"
            f'x = request.security("SYNTH:OTHER", "60", close, gaps = {gaps})\n' + TRADE
        )
        entry, = result["requests"]
        return entry

    direct = request("barmerge.gaps_on")
    assert direct["symbol"] == {"kind": "literal", "value": "SYNTH:OTHER"}
    assert direct["gaps"] is True
    assert request("alias") == direct


@pytest.mark.parametrize("selection", [
    "2 > 1 ? barmerge.gaps_on : barmerge.gaps_off",
    "enabled ? barmerge.gaps_on : barmerge.gaps_on",
])
def test_registration_uses_selected_gaps_value(selection):
    def registration(gaps):
        result = transpile_full(
            HEAD + 'enabled = input.bool(true, "Keep gaps")\n'
            f"policy = {selection}\n"
            f'x = request.security("SYNTH:OTHER", "60", close, gaps = {gaps})\n' + TRADE
        )
        entry, = result["requests"]
        line, = [line.strip() for line in result["cpp"].splitlines()
                 if "register_security_eval(0, _pf_symbol," in line]
        return entry, line

    direct, literal = registration("barmerge.gaps_on")
    selected, emitted = registration("policy")
    assert direct["gaps"] is True
    assert selected == direct
    assert literal.endswith("input_tf_, false, true, false);")
    if "enabled" in selection:
        assert 'get_input_bool("Keep gaps", true)' in emitted
    else:
        assert emitted == literal


@pytest.mark.parametrize("selection", [
    "if enabled\n    barmerge.gaps_on\nelse\n    barmerge.gaps_on",
    "switch enabled\n    true => barmerge.gaps_on\n    => barmerge.gaps_on",
])
def test_equal_arm_block_selection_registers_its_input_read(selection):
    def registration(policy):
        source = (
            HEAD + 'enabled = input.bool(true, "Keep gaps")\n'
            f"policy = {policy}\n"
            'x = request.security("SYNTH:OTHER", "60", close, gaps = policy)\n' + TRADE
        )
        result = transpile_full(source)
        entry, = result["requests"]
        line, = [line.strip() for line in result["cpp"].splitlines()
                 if "register_security_eval(0, _pf_symbol," in line]
        # The source line the request call starts on.
        start, = [number for number, text in enumerate(source.splitlines(), start=1)
                  if "request.security(" in text]
        return entry, line, start

    ternary, ternary_line, ternary_start = registration(
        "enabled ? barmerge.gaps_on : barmerge.gaps_on")
    selected, emitted, selected_start = registration(selection)
    assert ternary["gaps"] is True
    # The block selection spans more source lines, so the request starts on a later line.
    def located_anywhere(entry):
        return {key: value for key, value in entry.items() if key != "line"}

    assert located_anywhere(selected) == located_anywhere(ternary)
    # Each entry names the line its own request call starts on.
    assert ternary["line"] == ternary_start
    assert selected["line"] == selected_start
    assert 'get_input_bool("Keep gaps", true)' in ternary_line
    assert 'get_input_bool("Keep gaps", true)' in emitted
    # The gaps argument is read at registration in both lines; what precedes it agrees.
    assert "static_cast<bool>(" in emitted
    assert (emitted.split("static_cast<bool>(")[0]
            == ternary_line.split("static_cast<bool>(")[0])


def test_input_chosen_gaps_is_read_at_registration():
    def registration(gaps):
        result = transpile_full(
            HEAD + 'enabled = input.bool(true, "Keep gaps")\n'
            f'x = request.security("SYNTH:OTHER", "60", close, gaps = {gaps})\n' + TRADE
        )
        line, = [line.strip() for line in result["cpp"].splitlines()
                 if "register_security_eval(0, _pf_symbol," in line]
        return line

    fixed = registration("barmerge.gaps_on")
    chosen = registration("enabled ? barmerge.gaps_on : barmerge.gaps_off")
    assert fixed.endswith("input_tf_, false, true, false);")
    # Only the gaps argument changes: the input decides it when the evaluator is registered.
    prefix = fixed[:-len("true, false);")]
    assert chosen.startswith(prefix + "static_cast<bool>(")
    assert chosen.endswith("), false);")
    read = chosen[len(prefix):-len(", false);")]
    assert 'get_input_bool("Keep gaps", true)' in read


def test_nested_equal_arms_read_their_condition_at_registration():
    result = transpile_full(
        HEAD + 'outer = input.bool(true, "Outer")\ninner = input.bool(true, "Inner")\n'
        'x = request.security("SYNTH:OTHER", "60", close, gaps = outer ? '
        "(inner ? barmerge.gaps_on : barmerge.gaps_on) : barmerge.gaps_off)\n" + TRADE
    )
    line, = [line.strip() for line in result["cpp"].splitlines()
             if "register_security_eval(0, _pf_symbol," in line]
    assert "static_cast<bool>(" in line
    read = line.split("static_cast<bool>(", 1)[1]
    # The registration evaluates the selection as written: the outer condition,
    # then the inner one, although both inner arms name the same constant.
    outer = read.find('get_input_bool("Outer", true)')
    inner = read.find('get_input_bool("Inner", true)')
    assert 0 <= outer < inner, read


@pytest.mark.parametrize("call, code, prefix", [
    ('if false\n    strategy.entry("L", strategy.long, qty = {})', "PF-E2098",
     'strategy_entry(std::string("L"), true, na<double>(), na<double>(), '),
    ("strategy.risk.max_position_size({})", "PF-E2099",
     "set_pine_risk_max_position_size((double)("),
])
def test_nonnegative_strategy_argument(call, code, prefix):
    def source(argument):
        return HEAD + 'provided = input.int(-1, "Size")\ncap = -1\n' + call.format(argument) + "\n"

    # The host sees the supplied value only when execution reaches the call.
    def runtime_call(argument):
        lines = transpile(source(argument)).splitlines()
        found = [i for i, line in enumerate(lines) if line.strip().startswith(prefix)]
        # A risk limit is also set before the first bar, above the statement.
        assert len(found) == (1 if call.startswith("if false") else 2)
        index = found[-1]
        if call.startswith("if false"):
            assert lines[index - 1].strip() == "if (false) {"
            assert lines[index + 1].strip() == "}"
        return lines[index].strip()

    literal = source("-1")
    with pytest.raises(CompileError) as caught:
        transpile(literal)
    error, = caught.value.diagnostics
    assert error.code == code
    loc = error.location
    assert loc.line == len(literal.splitlines())
    assert literal.splitlines()[-1][loc.col - 1:loc.end_col - 1] == "-1"

    control = runtime_call("provided")
    assert control.startswith(prefix + "provided")
    assert runtime_call("2 - 3") == control.replace("provided", "(2 - 3)")
    assert runtime_call("cap") == control.replace("provided", "-1")


def test_bare_string_input_with_embedded_nul():
    def setting(default):
        return transpile_full(
            HEAD + 'const string seed = "A\0B"\n'
            f'mode = input({default}, "Mode")\nplot(str.length(mode))\n'
        )

    direct = setting('"A\0B"')
    alias = setting("seed")
    assert alias["inputs"] == direct["inputs"]
    assert 'get_input_string("Mode",' in direct["cpp"]
    assert 'get_input_string("Mode",' in alias["cpp"]
