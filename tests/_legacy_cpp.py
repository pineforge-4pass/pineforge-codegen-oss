"""Compare frozen lowering bytes without additive settings/capabilities/stop ABIs."""
import json
import re
from pathlib import Path

from pineforge_codegen.codegen.for_loops import TV_FLOAT_STEP_END_CPP
from pineforge_codegen.codegen.helpers import na_preserving_int_cast
from pineforge_codegen.codegen.helpers_syminfo import _PREFIX_CPP
from pineforge_codegen.codegen.run_stops import (
    RUN_STOP_SHIMS_CPP, TIMEZONE_STOP_SHIM_CPP,
)
from pineforge_codegen.codegen.tv_string_units import TV_STRING_UNITS_CPP
from tests._checked_ta_cpp import with_long_forms
from tests._cpp_tokens import code_only, regions
from tests._list_memory import _RECEIPT as _LIST_ENDS_RECEIPT, _STANDING_DRAWINGS, without_list_memory
from tests._numeric_expected import integer_store, prior_integer_casts, require_numeric_hunk
from tests._saved_state import without_saved_state


# Literal from a89a1fd2:pineforge_codegen/codegen/helpers_syminfo.py, preserved in the wire fixture.
_WIRE_FIXTURE = Path(__file__).parent / "fixtures/diagnostic_notes/product.before.json"
_FROZEN_CPP = json.loads(json.loads(_WIRE_FIXTURE.read_text())["wire"]["chart_ema"])["cpp"]
_HELPERS_START = _FROZEN_CPP.index("static inline std::string _pf_derive_prefix(")
_HELPERS_END_MARKER = "\n// --- end syminfo derivation helpers ---"
_HELPERS_END = _FROZEN_CPP.index(_HELPERS_END_MARKER, _HELPERS_START)
_OLD_TICKER_HELPERS = _FROZEN_CPP[_HELPERS_START:_HELPERS_END]
# The helpers in the text that the stored checksums are of, before the country's.
_CHECKSUM_HELPERS = """\
static inline std::string _pf_derive_prefix(const std::string& tickerid) {
    std::size_t colon = tickerid.find(':');
    return (colon == std::string::npos) ? tickerid : tickerid.substr(0, colon);
}

static inline std::string _pf_derive_main_tickerid(const std::string& tickerid) {
    // A numbered suffix needs both the final '!' and a nonempty base symbol.
    if (tickerid.empty() || tickerid.back() != '!') return tickerid;
    const auto bang = tickerid.size() - 1;
    auto end = bang;
    while (end && std::isdigit(static_cast<unsigned char>(tickerid[end - 1]))) --end;
    if (end == bang || end == 0 || tickerid[end - 1] == ':') return tickerid;
    return tickerid.substr(0, end);
}"""
_UNITS_START = "\n".join(TV_STRING_UNITS_CPP.splitlines()[:2])


_UNFILLED_ORDER_BLOCKS = (
    '#ifdef PINEFORGE_HAS_MAX_UNFILLED_ORDERS_V1\n'
    '        } else if (key == "max_unfilled_orders") {\n'
    '            if (value.empty() || value.find_first_not_of("0123456789") != std::string::npos)\n'
    '                throw std::invalid_argument("max_unfilled_orders must be a nonnegative integer");\n'
    '            overrides.max_unfilled_orders = std::stoll(value);\n'
    '#endif\n',
    '    #ifdef PINEFORGE_HAS_MAX_UNFILLED_ORDERS_V1\n'
    '            {"max_unfilled_orders", "int", std::to_string(_pf_defaults.max_unfilled_orders), '
    '{}, 0.0, _pf_nan, _pf_nan, 64},\n'
    '    #endif\n',
    '    #ifdef PINEFORGE_HAS_MAX_UNFILLED_ORDERS_V1\n'
    "        _pf_document += ',';\n"
    '        _pf_document += ::pineforge::checked_settings::describe(_pf_overrides[10], '
    'std::to_string((override_.max_unfilled_orders < 0 ? config_.max_unfilled_orders : '
    'override_.max_unfilled_orders)));\n'
    '    #endif\n',
)
# An override that the stored texts do not have.
_FILL_LIMIT_BLOCKS = (
    '        } else if (key == "backtest_fill_limits_assumption") {\n'
    '            overrides.backtest_fill_limits_assumption = std::stoi(value);\n',
    '            {"backtest_fill_limits_assumption", "int", ::pineforge::checked_settings::number('
    '_pf_defaults.backtest_fill_limits_assumption), {}, 0.0},\n',
    "        _pf_document += ',';\n"
    '        _pf_document += ::pineforge::checked_settings::describe(_pf_overrides[11], '
    '::pineforge::checked_settings::number((override_.backtest_fill_limits_assumption < 0 ? '
    'config_.backtest_fill_limits_assumption : '
    'override_.backtest_fill_limits_assumption)));\n',
)


# The wrapper lines that hand the bar-magnifier number on as it is. They only
# surround the earlier lines, so without them the earlier text is left.
_MAGNIFIER_NUMBER_BLOCKS = (
    '        if (bar_magnifier <= 0 && itf.empty() && stf.empty()) strat->run(bars, n); else\n',
    '        if (bar_magnifier == 0 && itf.empty() && stf.empty()) '
    'strat->run(bars, n, "", "", 0, 4, MagnifierDistribution::ENDPOINTS); else\n',
    '#ifdef PINEFORGE_HAS_BAR_MAGNIFIER_NOT_GIVEN_V1\n'
    '        strat->run(bars, n, itf, stf, bar_magnifier, magnifier_samples,\n'
    '                   static_cast<MagnifierDistribution>(magnifier_dist));\n'
    '#else\n'
    '        if (bar_magnifier < 0) bar_magnifier = 0;\n',
    '#ifdef PINEFORGE_HAS_BAR_MAGNIFIER_NOT_GIVEN_V1\n'
    '        strat->run(bars, n, "", "", -1, 4, MagnifierDistribution::ENDPOINTS);\n'
    '#else\n',
)
_FILL_REPORT = '        if (!strat->_pf_refuse_failed_setting(out)) strat->fill_report(out);\n'


def without_magnifier_number(cpp: str) -> str:
    """Restore the wrappers that fold the bar-magnifier number to a bool."""
    cpp = with_engine_questions(cpp)
    for block in _MAGNIFIER_NUMBER_BLOCKS:
        cpp = cpp.replace(block, "", 1)
    return cpp.replace('#endif\n' + _FILL_REPORT, _FILL_REPORT)


_ADAPTER_CALL = (
    "#if defined(PINEFORGE_HAS_EXPLICIT_PINE_EXECUTION_ADAPTER_V1)\n"
    "        pineforge::source::PineStrategyHost::attach_pine_execution_adapter();\n"
)
_CAP_FALLBACK = (
    "#elif defined(PINEFORGE_HAS_EXPLICIT_PINE_CAP_V1)\n"
    "        pineforge::source::PineStrategyHost::enable_pine_intraday_cap();\n"
)


def with_cap_fallback(cpp: str) -> str:
    """Restore the second branch that constructors had for engines with only the daily limit."""
    return cpp.replace(_ADAPTER_CALL + "#endif\n", _ADAPTER_CALL + _CAP_FALLBACK + "#endif\n", 1)


# The confirmed-bar receipt of earlier builds listed the script's order forms.
_ORDER_FORMS = re.compile(r'\\"orders\\":\[[^\]]*\],(?=\\"requests\\":)')
_CONFIRMED_HEAD = re.compile(r'(\{\\"intrabar_persistence\\":(?:true|false),)(?=\\"requests\\":)')
# The list for a script with an entry of a given quantity and a market close.
ENTRY_AND_CLOSE_FORMS = ("close:market", "strategy.entry (unproven order shape)")


def without_order_forms(cpp: str) -> str:
    """Take the ``orders`` list out of an earlier confirmed-bar receipt."""
    return _ORDER_FORMS.sub("", cpp)


def with_order_forms(cpp: str, forms: tuple[str, ...] = ()) -> str:
    """Put the ``orders`` list back where a pinned checksum is of the earlier text.

    ``forms`` is what the earlier converter listed for the script: nothing for a
    script that places no order.
    """
    listed = json.dumps(json.dumps(list(forms), separators=(",", ":")))[1:-1]
    cpp, found = _CONFIRMED_HEAD.subn(lambda head: head[1] + f'\\"orders\\":{listed},', cpp)
    assert found == 1, f"NOT COMPARED: expected one confirmed-bar receipt, got {found}"
    return cpp


def _with_host_reads(cpp: str, *earlier: str) -> str:
    """Name in the receipt's sorted list what only the earlier text read of the host."""
    def host_reads(match):
        names = {*re.findall(r'\\"(\w+)\\"', match[2]), *earlier}
        return match[1] + ",".join(f'\\"{name}\\"' for name in sorted(names)) + "]"

    return re.sub(r'(\\"host_reads\\":\[)([^\]]*)\]', host_reads, cpp, count=1)


def without_host_class_read(cpp: str) -> str:
    """Take the host class itself out of the receipt's list: earlier lists of host members lack it."""
    def host_reads(match):
        names = [name for name in re.findall(r'\\"(\w+)\\"', match[2]) if name != "BacktestEngine"]
        return match[1] + ",".join(f'\\"{name}\\"' for name in names) + "]"

    return re.sub(r'(\\"host_reads\\":\[)([^\]]*)\]', host_reads, cpp, count=1)


def legacy_settings_freeze(cpp: str) -> str:
    """Restore the wrappers, the two historical guards and their sorted host read."""
    cpp = with_cap_fallback(without_list_memory(without_magnifier_number(cpp)))
    guard = (
        '        ::pineforge::checked_settings::require('
        '!pineforge::source::PineStrategyHost::settings_in_use(), '
        '"settings are frozen during execution", PF_SETTINGS_UNSUPPORTED);\n'
    )
    if cpp.count(guard) != 2:
        return cpp
    cpp = cpp.replace(
        "    // script_bars_processed describes the last run, not whether settings are frozen.\n",
        "", 1)
    cpp = cpp.replace(guard, (
        '        ::pineforge::checked_settings::require(script_bars_processed() == 0 && '
        'stream_phase_ == StreamPhase::IDLE, "settings are frozen after execution begins", '
        'PF_SETTINGS_UNSUPPORTED);\n'
    ))

    # The historical guards read these three names themselves.
    return _with_host_reads(cpp, "StreamPhase", "script_bars_processed", "stream_phase_")


def without_requested_periods(cpp: str) -> str:
    """Remove the receipt of the periods that a run registers: its member and its export pair.

    Only a program that leaves a request's period to the run has them, and they
    are additive: builds before them define neither.
    """
    cpp = with_engine_questions(cpp)
    cpp = re.sub(
        r'^#ifdef PF_SETTINGS_API_VERSION\n'
        r'    std::string _pf_requested_periods\(\) const \{\n.*?^#endif\n',
        '', cpp, flags=re.MULTILINE | re.DOTALL)
    return re.sub(
        r'^    uint32_t strategy_requested_periods_api_version\(void\) \{ return 1u; \}\n'
        r'    int strategy_requested_periods_receipt\(.*?^        \}\);\n    \}\n',
        '', cpp, flags=re.MULTILINE | re.DOTALL)


def with_one_last_bar_text(cpp: str) -> str:
    """Restore the receipt's one earlier text for ``barstate.islast``.

    Builds before it don't say whether the chart alone reads the flag or a request too.
    """
    return re.sub(r'barstate\.islast \(read (?:on the chart only|inside a request)\)',
                  'barstate.islast (stream endpoint is not batch-equivalent)', cpp)


def without_max_unfilled_orders(cpp: str) -> str:
    """Restore the settings scaffold for comparisons with earlier versions."""
    cpp = legacy_settings_freeze(without_requested_periods(with_one_last_bar_text(cpp)))
    for block in _UNFILLED_ORDER_BLOCKS:
        cpp = cpp.replace(block, "", 1)
    return without_host_class_read(cpp)


def legacy_literal_get(cpp: str) -> str:
    """An integer literal never enters the floating index range check."""
    return require_numeric_hunk(
        cpp,
        "__pf_raw_index_wide>(long double)std::numeric_limits<int64_t>::max()) ",
        "__pf_raw_index_wide>=-(long double)std::numeric_limits<int64_t>::min()) ",
    )


def _legacy_constant_offsets(cpp: str) -> str:
    """A small numerator and a positive integer divisor cannot reach either limit."""
    guard = (
        "([](auto _pf_idx_v) { "
        "if constexpr (std::is_same_v<decltype(_pf_idx_v), int64_t>) { "
        "if (_pf_idx_v == std::numeric_limits<int64_t>::max() || "
        "_pf_idx_v == -std::numeric_limits<int64_t>::max()) return na<int64_t>(); } "
        "return _pf_idx_v; })"
    )
    quotient = r"\(\(double\)\([0-9]{1,9}\) / \(double\)\([1-9][0-9]{0,8}\)\)"
    store = re.escape(integer_store("quotient")).replace("quotient", quotient)
    return re.sub(re.escape(guard) + r"\((" + store + r")\)", r"\1", cpp)


def _legacy_precalc_offsets(cpp: str) -> str:
    """Put back the read of a highest or lowest straight from the values worked
    out before the run. Such a call at a literal offset keeps its history like
    every other call today; the rest of its text is the earlier one."""
    return re.sub(
        r"(?<=\(\[&\]\(\) -> double \{ )(?=double _hv = \(\(_use_precalc \? "
        r"(?P<values>_precalc__ta_(?:highest|lowest)_\d+)\[bar_index_\] : [^\n]*?"
        r"return _hist_call_\d+\[\(int\)\((?P<offset>[0-9]{1,4}|10000)\)\]; \}\(\)\))",
        r"if (_use_precalc) { auto _pf_hist_offset_raw = (\g<offset>); "
        "if (is_na(_pf_hist_offset_raw)) return na<double>(); "
        "long double _pf_hist_offset_numeric = static_cast<long double>(_pf_hist_offset_raw); "
        "if (bar_index_ < 0 || _pf_hist_offset_numeric < 0.0L || "
        "_pf_hist_offset_numeric > static_cast<long double>(bar_index_)) return na<double>(); "
        "std::size_t _pf_hist_offset = static_cast<std::size_t>(_pf_hist_offset_numeric); "
        "std::size_t _pf_hist_bar = static_cast<std::size_t>(bar_index_) - _pf_hist_offset; "
        r"if (_pf_hist_bar >= \g<values>.size()) return na<double>(); "
        r"return \g<values>[(std::size_t)_pf_hist_bar]; } ",
        cpp,
    )


_SERIES_MEMBER = re.compile(r"^(    Series<.*> (?!_sec\d+_arg_hist_)(\w+))(?:\{\d+\})?;$", re.M)


def _legacy_history_sizes(cpp: str) -> str:
    """Put back the one size that all series of a script had where it works an
    offset out while it runs. Today each series keeps what is asked of it."""
    if not re.search(r"\{(?:5001|10001)\};$|, (?:5001|10001)\)\.first->second\)", cpp, re.M):
        return cpp
    names = "|".join(name for _, name in _SERIES_MEMBER.findall(cpp))
    cpp = _SERIES_MEMBER.sub(r"\1{5000};", cpp)
    cpp = re.sub(rf"(this->({names}) = decltype\(this->\2\))\{{\d*\}};", r"\1{5000};", cpp)
    return re.sub(r", (?:5001|10001)(?=\)\.first->second\))", ", 5000", cpp)


def legacy_tickerid_cpp(cpp: str) -> str:
    """Restore the frozen symbol helpers for historical comparisons."""
    cpp = _legacy_constant_offsets(cpp)
    cpp = prior_integer_casts(without_max_unfilled_orders(cpp))
    cpp = _legacy_history_sizes(_legacy_precalc_offsets(cpp))
    cpp = re.sub(r"^" + re.escape(_PREFIX_CPP) + "$", _OLD_TICKER_HELPERS, cpp, flags=re.M)
    return re.sub(r"^#include <regex>\n(?=" + re.escape(_UNITS_START) + "$)", "", cpp, flags=re.M)


_KEY_BLOCK = ("#ifdef PINEFORGE_HAS_SYMBOL_KEY_RESOLVE_V1\n        const std::string _pf_symbol_key ="
              " pineforge::source::PineStrategyHost::resolve_symbol_key(symbol);\n"
              "#else\n        const std::string& _pf_symbol_key = symbol;\n#endif\n")
_KEY_NOTE = ("(syminfo.ticker reads the chart). The symbol's facts\n    // and feeds are found under the key the"
             " engine resolves the written string\n    // to, the written string itself on an engine without the resolver.\n")
_TICKER_LINE = "        return symbol == syminfo_.tickerid || symbol == syminfo_.ticker;\n"
_PRO_NAME_BLOCK = ("#ifdef PINEFORGE_HAS_SYMBOL_PRO_NAME_V1\n"
                   "        // The chart's ticker reads the chart unless the chart's pro_name fact\n"
                   "        // names another listing of it.\n"
                   "        return symbol == syminfo_.tickerid || (symbol == syminfo_.ticker\n"
                   "            && pineforge::source::PineStrategyHost::chart_reads_bare_ticker());\n"
                   "#else\n" + _TICKER_LINE + "#endif\n")


# A program that requests syminfo.ticker first asks the engine whether the chart is its market.
_TICKER_QUESTION = re.compile(
    r"        if \(!pineforge::source::PineStrategyHost::names_chart_symbol\(syminfo_\.ticker\)\)\n"
    r"            _PF_OTHER_SYMBOL_STOP\([^\n]*\);\n")


def without_ticker_question(cpp: str) -> str:
    """Drop the stop of a request of ``syminfo.ticker`` on another listing's chart, and take the
    symbol data, which only this question reads, out of the receipt's list."""
    earlier, asked = _TICKER_QUESTION.subn("", cpp)
    return earlier.replace(',\\"syminfo_\\"]', "]", 1) if asked else earlier


def legacy_symbol_key_cpp(cpp: str) -> str:
    """Restore the written-string lookups of the two other-symbol helpers and
    the chart test's ticker line without the engine's pro_name check."""
    cpp = without_max_unfilled_orders(cpp)
    if _PRO_NAME_BLOCK in cpp:
        # The earlier chart test read the chart's names itself; now the engine does.
        cpp = _with_host_reads(cpp, "syminfo_")
    cpp = cpp.replace(_KEY_BLOCK, "").replace(_KEY_NOTE, "(syminfo.ticker reads the chart).\n")
    cpp = cpp.replace(_PRO_NAME_BLOCK, _TICKER_LINE)
    cpp = cpp.replace("symbol_facts_.find(_pf_symbol_key)", "symbol_facts_.find(symbol)")
    return cpp.replace("feed.instrument != _pf_symbol_key", "feed.instrument != symbol")


def with_update_sums_in_parentheses(cpp: str, source: str) -> str:
    """Restore ``x += (a + b);`` where ``x`` now takes the parts one by one.

    Only for a name the script updates so: ``x := x + a + b`` has always been
    ``x = ((x + a) + b);``.
    """
    for name in set(re.findall(r"\b(\w+) \+= \w+ \+ \w+", source)):
        cpp = re.sub(rf"\b{name} = \(\({name} \+ (\w+)\) \+ (\w+)\);",
                     rf"{name} += (\1 + \2);", cpp)
    return cpp


def with_checksum_helpers(cpp: str) -> str:
    """Restore the symbol helpers of the text that the stored checksums are of."""
    return cpp.replace(_PREFIX_CPP + _HELPERS_END_MARKER,
                       _CHECKSUM_HELPERS + _HELPERS_END_MARKER, 1)


def with_country_derivation(cpp: str) -> str:
    cpp = with_checksum_helpers(prior_integer_casts(without_max_unfilled_orders(cpp)))
    # Restore the exchange lookup and separating blank line removed by c458905.
    start = _OLD_TICKER_HELPERS.index("\n\nstatic inline std::string _pf_derive_country(")
    helper = _OLD_TICKER_HELPERS[start:]
    anchor = _CHECKSUM_HELPERS + _HELPERS_END_MARKER
    if helper in cpp or anchor not in cpp:
        return cpp
    cpp = cpp.replace(anchor, _CHECKSUM_HELPERS + helper + _HELPERS_END_MARKER, 1)
    field = "(syminfo_.country.empty() ? na<std::string>() : syminfo_.country)"
    if field not in cpp:
        return cpp
    # Only generated reads changed, never script text in comments or strings.
    call = "_pf_derive_country(syminfo_.tickerid)"
    pieces = []
    last = 0
    for _kind, start, end, _value in regions(cpp):
        pieces.extend((cpp[last:start].replace(field, call), cpp[start:end]))
        last = end
    pieces.append(cpp[last:].replace(field, call))
    return "".join(pieces)


def legacy_request_clears(cpp: str, reference: str) -> str:
    """Restore only the history clears that used to follow a gap publication."""
    cases = re.compile(
        r"^(            case (\d+):\n)"
        r"((?:                _req_sec_(?:lower_tf_)?\2(?:_\d+)?[ .][^\n]+\n)+)"
        r"(?:                _sec\2_(?:hist_\w+|expr_hist_\d+|_ta_\w+_hist)\.clear\(\);\n)+"
        r"                break;$", re.M)
    for case in cases.finditer(reference):
        label, site, result = case.groups()
        # A scalar with no history clears uses the ordinary single-line case.
        if result.startswith(f"                _req_sec_{site} = na<"):
            publication = f"{label.rstrip()} {result.strip()} break;"
        else:
            publication = label + result + "                break;"
        count = cpp.count(publication)
        assert count == 1, f"NOT COMPARED: requested site {site} needs one publication, got {count}"
        cpp = cpp.replace(publication, case[0], 1)
    return cpp


# An exit's arguments up to its percent, which earlier builds wrote as 100.0.
_EXIT_PERCENT = re.compile(r"(\bstrategy_exit\((?:[^,;\n]*, ){7})100\.0(?=, )")


def without_exit_percent(cpp: str) -> str:
    """An earlier C++ text with one exit, which names no percent, as it is written today.

    expectation corrected: 100.0 -> na for that percent, because the engine
    closes the whole position for both.
    """
    cpp, exits = _EXIT_PERCENT.subn(r"\g<1>na<double>()", cpp)
    assert exits == 1, f"NOT COMPARED: expected one exit without a percent, got {exits}"
    return cpp


def legacy_close_sites(cpp: str, source: str) -> str:
    """Restore packed locations for the standalone closes in frozen C++ tests."""
    # These fixtures emit each written close once, in source order.
    locations = [
        (number << 32) | call.end()
        for number, line in enumerate(source.splitlines(), 1)
        for call in re.finditer(r"^[ \t]*strategy\.close\(", line)
    ]
    sites = re.compile(r"^( *strategy_close\([^;\n]*, )(\d+)ULL\);$", re.M)
    actual = [match[2] for match in sites.finditer(cpp)]
    # derived from the rule; the old value had no TradingView reading
    expected = [str(k) for k in range(1, len(locations) + 1)]
    assert actual == expected, f"NOT COMPARED: close sites {actual}, expected {expected}"
    return sites.sub(lambda m: f"{m[1]}{locations[int(m[2]) - 1]}ULL);", cpp)


def without_udt_namespace(cpp: str, source: str | None = None) -> str:
    """Project emitted handles, including types inlined from libraries.

    The optional source argument is kept for existing reference tests.
    """
    cpp = without_saved_state(cpp)
    openings = list(re.finditer(r"^namespace pfudt \{\n", cpp, re.MULTILINE))
    if openings:
        inert = regions(cpp)
        openings = [match for match in openings if not any(
            start <= match.start() < end for _kind, start, end, _value in inert
        )]
    if not openings:
        assert "pfudt::" not in code_only(cpp), "missing handle declarations"
        return cpp

    assert len(openings) == 1, "expected one handle namespace"
    (opening,) = openings
    before = cpp[:opening.start()]
    block, close, after = cpp[opening.end():].partition("\n}\n\n")
    assert close, "expected the complete handle declarations"
    block += "\n"
    declaration = re.compile(
        r"struct pf_safe_(?P<name>[A-Za-z_]\w*) \{\n"
        r"    int32_t __pf_id = -1;\n"
        r"(?:    using map_reference_value = void;\n)?"
        r"\};\n"
        r"inline bool is_na\(const pf_safe_(?P=name)& _z\) "
        r"\{ return _z\.__pf_id < 0; \}\n"
    )
    handles = list(declaration.finditer(block))
    assert handles and "".join(handle[0] for handle in handles) == block, (
        "expected the complete handle declarations"
    )
    names = [handle["name"] for handle in handles]
    assert len(set(names)) == len(names), "duplicate handle declarations"
    choices = "|".join(map(re.escape, names))
    qualified = re.compile(rf"(?<![\w:])::pfudt::pf_safe_({choices})\b")
    outside = qualified.sub(" ", code_only(before) + code_only(after))
    assert "pfudt::" not in outside and not re.search(
        rf"(?<![\w:])(?:{choices})\b|\bpf_safe_(?:{choices})\b", outside
    ), "unqualified or unknown handle outside its declaration"

    def legacy_references(text):
        pieces = []
        last = 0
        for _kind, start, end, _value in regions(text):
            pieces.extend((qualified.sub(r"\1", text[last:start]), text[start:end]))
            last = end
        pieces.append(qualified.sub(r"\1", text[last:]))
        return "".join(pieces)

    legacy_block = "".join(
        handle[0].replace("pf_safe_" + name, name) + "\n"
        for name, handle in zip(names, handles)
    )
    return legacy_references(before) + legacy_block + legacy_references(after)


def loop_watchdog_tick(count: str, timer: str, pad: str) -> str:
    """The exact guarded decrement accepted by historical lowering comparisons."""
    return (
        "#if defined(__GNUC__) || defined(__clang__)\n"
        f"{pad}if (::__builtin_expect(--{count} == 0, 0))\n"
        "#else\n"
        f"{pad}if (--{count} == 0)\n"
        "#endif\n"
        f"{pad}    {count} = {timer}.poll();"
    )


def without_loop_watchdog(cpp: str) -> str:
    """Project a guarded TU onto the bytes used by pre-#440 lowering oracles."""
    from pineforge_codegen.codegen.emit_top import LOOP_CLOCK_INCLUDE, LOOP_WATCHDOG_CPP

    if LOOP_CLOCK_INCLUDE + "\n" not in cpp:
        return cpp
    cpp = without_saved_state(cpp)
    declaration = re.compile(
        r"^(?P<indent> *)::(?P<type>_pf_LoopWatchdog(?:__pf\d+)?) "
        r"(?P<timer>_pf_loop_watchdog_(?P<index>\d+)(?:__pf\d+)?)\{bar_index_, \d+\};\n"
        r"(?P=indent)unsigned (?P<count>_pf_loop_count_(?P=index)(?:__pf\d+)?) = "
        r"(?P=timer)\.begin\(this->(?P<sites>_pf_loop_watchdog_sites(?:__pf\d+)?)"
        r"\[(?P=index)\]\);\n", re.M)
    instances = list(declaration.finditer(cpp))
    assert instances, "watchdog support without a loop"
    kind, sites = instances[0].group("type", "sites")
    support = without_saved_state(LOOP_WATCHDOG_CPP).replace("@TYPE@", kind) + "\n\n"
    limit = 60_000
    if support not in cpp:
        # Until a loop had a minute by default it had two seconds, and the message did not
        # name the setting.
        support = support.replace("; loop_timeout_ms sets it", "")
        limit = 2000
    assert cpp.count(support) == 1
    storage = re.findall(
        rf"^    std::array<::{kind}::State, ([1-9]\d*)> {sites}\{{\}};\n", cpp, re.M)
    assert len(storage) == 1
    size = storage[0]
    assert all(m.group("type", "sites") == (kind, sites) and int(m["index"]) < int(size)
               for m in instances)
    member = f"    std::array<::{kind}::State, {size}> {sites}{{}};\n"
    reset = f"        this->{sites} = {{}};\n"
    # The loop state is the last checkpoint field. Remove its declaration
    # and the corresponding copies without renumbering any script fields.
    value = f"decltype(GeneratedStrategy::{sites})"
    field, = re.findall(
        rf"^        (?:\w+<)?{re.escape(value)}(?:>::snapshot_type)? (_pf_value_\d+);$",
        cpp, re.M,
    )
    saved = f"_pf_script_state_checkpoint_->{field}"
    trait = re.search(rf"^        (\w+)<{re.escape(value)}>::snapshot_type {field};$", cpp, re.M)
    if trait:
        policy = f"{trait[1]}<{value}>"
        slot = f"        {policy}::snapshot_type {field};\n"
        take = f"            {policy}::take({sites}),\n"
        restore = f"        {policy}::restore(this->{sites}, {saved});\n"
    else:
        slot = f"        {value} {field};\n"
        take = f"            {sites},\n"
        restore = f"        this->{sites} = {saved};\n"
    for fragment in (member, reset, slot, take, restore):
        assert cpp.count(fragment) == 1, fragment
        cpp = cpp.replace(fragment, "", 1)
    cpp = cpp.replace(LOOP_CLOCK_INCLUDE + "\n", "", 1).replace(support, "", 1)
    cpp = declaration.sub("", cpp)
    for timer, count in {m.group("timer", "count") for m in instances}:
        # One pad for both target arms; the cold assignment is nested one level.
        tick = re.escape(loop_watchdog_tick(count, timer, "@PAD@") + "\n")
        tick = tick.replace("@PAD@", "(?P<pad> *)", 1).replace("@PAD@", "(?P=pad)")
        cpp, polls = re.subn("^" + tick, "", cpp, flags=re.M)
        cpp, checks = re.subn(rf"(?m)^ *{timer}\.finish\({count}\);\n", "", cpp)
        assert polls and checks, f"incomplete watchdog {timer}: {polls} polls, {checks} exits"
    if "::kLoopTimeLimitMs" not in cpp:  # An immediate stop still needs the limit.
        cpp = cpp.replace(f"inline constexpr int kLoopTimeLimitMs = {limit};\n\n", "", 1)
    # The receipt lists actual host reads. A script that already read bar_index_
    # keeps its entry; only the read contributed by the timer disappears.
    if not re.search(r"\bbar_index_\b", code_only(cpp)):
        cpp = re.sub(r'(\\"host_reads\\":\[)(.*?)\]', lambda m: (
            m[1] + ",".join(k for k in m[2].split(",") if k != r'\"bar_index_\"') + "]"
        ), cpp)
    return cpp


_ELEMENT_LOOP = re.compile(
    r"^(?P<pad> *)auto&& __pf_array_iter_(?P<n>\d+) = (?P<array>.+);\n"
    r"(?P=pad)for \(int __pf_array_index_(?P=n) = 0; "
    r"__pf_array_index_(?P=n) < \(int\)__pf_array_iter_(?P=n)\.size\(\); "
    r"\+\+__pf_array_index_(?P=n)\) \{\n"
    r"(?P=pad)    typename std::decay_t<decltype\(__pf_array_iter_(?P=n)\)>::value_type "
    r"(?P<name>\w+) = __pf_array_iter_(?P=n)\[\(size_t\)__pf_array_index_(?P=n)\];\n", re.M)
_LOOP_NUMBER = re.compile(
    r"\b(_for_(?:start|end|step|down)_|__pf_(?:array|map)_iter_|__pf_array_index_|"
    r"__pf_map_key_|_pf_matrix_(?:iter|index)_)(\d+)\b")


def without_map_key_checks(cpp: str) -> str:
    """Require the key check at the start of each pass, then restore the old loop."""
    headers = re.finditer(r"^( *)for \(auto \w+ : (__pf_map_iter_(\d+))\.keys\(\)\) \{\n", cpp, re.M)
    for header in headers:
        pad, owner, index = header.groups()
        version = f"_pf_map_version_{index}"
        checked = (
            f"{pad}const auto {version} = {owner}.key_version();\n"
            f"{header[0]}"
            f"{pad}    {owner}.check_key_version({version});\n"
        )
        cpp = require_numeric_hunk(cpp, header[0], checked)
    return cpp


def with_range_loops(cpp: str) -> str:
    """The C++ from before ``for v in arr`` asked for the array's size in each pass.

    It was a range loop and took no number, so the loops behind it counted from
    one less. ``for [_, v] in arr`` reads the same today and was never a range
    loop: no script that is compared has one. Text without such a loop is
    returned as it is.
    """
    numbers = [int(loop["n"]) for loop in _ELEMENT_LOOP.finditer(cpp)]
    cpp = _ELEMENT_LOOP.sub(r"\g<pad>for (auto \g<name> : \g<array>) {\n", cpp)
    return _LOOP_NUMBER.sub(
        lambda name: name[1] + str(int(name[2]) - sum(n < int(name[2]) for n in numbers)), cpp)


def with_whole_loop_ends(cpp: str) -> str:
    """The C++ from before a loop that counts whole numbers kept its end's fraction.

    Such an end was cut wherever it was read. The counter was compared with
    the whole number, once none of the three was missing. A loop with a float
    counter reads the same today, and text without a kept end is returned as it is.
    """
    for number in re.findall(r"^ *int _for_start_(\d+) = ", cpp, re.M):
        start, end, step, down = (
            f"_for_{part}_{number}" for part in ("start", "end", "step", "down"))
        kept = re.search(rf"^ *double {end} = (\(.+\));$", cpp, re.M)
        if kept is None:
            continue
        cpp = cpp.replace(f"{end} = {kept[1]}", f"{end} = {na_preserving_int_cast(kept[1])}")
        cpp = cpp.replace(f"double {end} = ", f"int {end} = ")
        cpp = cpp.replace(f"if ({step} < 0)", f"if (!is_na({step}) && {step} < 0)")
        cpp = cpp.replace(f"{down} = !({start} <= {end});", f"{down} = ({start} > {end});")
        cpp = re.sub(
            rf"(?:!is_na\({start}\) && !is_na\({step}\) && )?"
            rf"\({down} \? \(\({end} - (\w+)\) <= ::kTvFloatStepEnd\)"
            rf" : \(\(\1 - {end}\) <= ::kTvFloatStepEnd\)\)",
            rf"!is_na({start}) && !is_na({end}) && !is_na({step}) && "
            rf"({down} ? (\1 >= {end}) : (\1 <= {end}))", cpp)
    if "::kTvFloatStepEnd" not in cpp:
        cpp = cpp.replace(TV_FLOAT_STEP_END_CPP + "\n", "")
    return cpp


def with_asked_loop_ends(cpp: str) -> str:
    """The C++ from before a loop took an end that is always there with a cast alone.

    A missing end stayed missing in its cast, and each pass asked whether one of the
    loop's three numbers was missing.
    """
    for number, value in re.findall(r"^ *int _for_end_(\d+) = \(int\)(\(.+\));$", cpp, re.M):
        start, end, step, down = (
            f"_for_{part}_{number}" for part in ("start", "end", "step", "down"))
        cpp = cpp.replace(f"{end} = (int){value}", f"{end} = {na_preserving_int_cast(value)}")
        cpp = cpp.replace(f"if ({step} < 0)", f"if (!is_na({step}) && {step} < 0)")
        cpp = cpp.replace(f"; ({down} ? (", f"; !is_na({start}) && !is_na({end}) && "
                          f"!is_na({step}) && ({down} ? (")
    return cpp


def without_open_sample_flags(cpp: str) -> str:
    """The C++ from before a requested indicator knew whether its last sample stays.

    A flag beside the indicator says so, because an update of an open bar can
    leave its call out. Until then the call asked whether the requested bar is
    new. The flags come behind all fields of the script in its checkpoint, so
    no number of a field changes. Text without a flag is returned as it is.
    """
    question = re.compile(
        r"^ *if \((\w+_sampled) == 2\) \1 = (security_series_slot_is_new\(\d+\)) \? 0 : 1;\n",
        re.M)
    asked = question.findall(cpp)
    cpp = question.sub("", cpp)
    for flag, is_new in asked:
        field, = re.findall(
            rf"^        decltype\(GeneratedStrategy::{flag}\) (_pf_value_\d+);$", cpp, re.M)
        for line in (f"    int {flag} = 0;\n", f"        this->{flag} = 0;\n",
                     f"        decltype(GeneratedStrategy::{flag}) {field};\n",
                     f"            {flag},\n"):
            assert cpp.count(line) == 1, line
            cpp = cpp.replace(line, "")
        # A request that the chart works out itself goes back with the script.
        cpp = cpp.replace(
            f"        this->{flag} = _pf_script_state_checkpoint_->{field};\n", "")
        reads = f"!std::exchange({flag}, 2)"
        assert reads in cpp, flag
        cpp = cpp.replace(reads, is_new)
    return cpp


# Exact source-bearing spellings emitted by base.py (host base),
# emit_top.py (its includes, host/config/override uses), checked_settings.py
# (config), security.py (host time_close), and ta.py (length adapters and
# every Pine-layer type of ``_TA_PINE_LAYER_CLASSES`` and
# ``_TA_SERIES_LENGTH_CLASSES``), and by helpers_syminfo.py (the parts of a
# ticker ID).
# Do not allow arbitrary namespaces, paths, or source-qualified members:
# they could hide an unrenamed script identifier.
_EMITTER_SOURCE_SPELLINGS = (
    "#include <pineforge/source/pine_strategy_host.hpp>",
    "#include <pineforge/source/pine_ta_length.hpp>",
    "#include <pineforge/source/pine_ta_flat_range.hpp>",
    "#include <pineforge/source/pine_ta_cci.hpp>",
    "#include <pineforge/source/pine_ta_series_ma.hpp>",
    "#include <pineforge/source/pine_ta_series_stats.hpp>",
    "#include <pineforge/source/pine_ta_series_osc.hpp>",
    "#include <pineforge/source/save_ta.hpp>",
    "::pineforge::source::ticker_id_prefix",
    "::pineforge::source::ticker_id_ticker",
    "pineforge::source::PineStrategyHost",
    "pineforge::source::ExitAlertTexts",
    "pineforge::source::PineStrategyConfig",
    "pineforge::source::StrategyOverrides",
    "pineforge::source::SeriesHighest",
    "pineforge::source::SeriesLowest",
    "pineforge::source::SeriesHighestBars",
    "pineforge::source::SeriesLowestBars",
    "pineforge::source::PineSupertrend",
    "pineforge::source::PineFixedSupertrend",
    "pineforge::source::PineEma",
    "pineforge::source::PineTsi",
    "pineforge::source::PineKc",
    "pineforge::source::PineKcw",
    "pineforge::source::PineMacd",
    "pineforge::source::PineMom",
    "pineforge::source::PineRoc",
    "pineforge::source::PineIii",
    "pineforge::source::PineWvad",
    "pineforge::source::PineSar",
    "pineforge::source::PineRci",
    "pineforge::source::PineCci",
    "pineforge::source::PineFixedRma",
    "pineforge::source::PineFixedSma",
    "pineforge::source::PineFixedRsi",
    "pineforge::source::PineFixedAtr",
    "pineforge::source::PineFixedHma",
    "pineforge::source::PineFixedVwma",
    "pineforge::source::PineFixedMfi",
    "pineforge::source::PineFixedHighest",
    "pineforge::source::PineFixedLowest",
    "pineforge::source::PineFixedHighestBars",
    "pineforge::source::PineFixedLowestBars",
    "pineforge::source::PineFixedDmi",
    "pineforge::source::PineFixedRange",
    "pineforge::source::PineFixedStoch",
    "pineforge::source::PineFixedWpr",
    "pineforge::source::PineFixedLinreg",
    "pineforge::source::PineFixedPercentrank",
    "pineforge::source::PineFixedMathSum",
    "pineforge::source::PineFixedAlma",
    "pineforge::source::PineFixedStdev",
    "pineforge::source::PineFixedVariance",
    "pineforge::source::PineFixedPercentileNearest",
    "pineforge::source::PineFixedPercentileLinear",
    "pineforge::source::SeriesWma",
    "pineforge::source::SeriesVwma",
    "pineforge::source::SeriesAlma",
    "pineforge::source::SeriesLinreg",
    "pineforge::source::SeriesBb",
    "pineforge::source::SeriesBbw",
    "pineforge::source::SeriesVwapBands",
    "pineforge::source::SeriesStdev",
    "pineforge::source::SeriesVariance",
    "pineforge::source::SeriesDev",
    "pineforge::source::SeriesRange",
    "pineforge::source::SeriesMedian",
    "pineforge::source::SeriesMode",
    "pineforge::source::SeriesPercentrank",
    "pineforge::source::SeriesPercentileNearest",
    "pineforge::source::SeriesPercentileLinear",
    "pineforge::source::SeriesCorrelation",
    "pineforge::source::SeriesMathSum",
    "pineforge::source::SeriesStoch",
    "pineforge::source::SeriesCci",
    "pineforge::source::SeriesMfi",
    "pineforge::source::SeriesMom",
    "pineforge::source::SeriesChange",
    "pineforge::source::SeriesRoc",
    "pineforge::source::SeriesCmo",
    "pineforge::source::SeriesWpr",
    "pineforge::source::SeriesCog",
    "pineforge::source::SeriesRising",
    "pineforge::source::SeriesFalling",
    "pineforge::source::SeriesPivotHigh",
    "pineforge::source::SeriesPivotLow",
    "pineforge::source::FirstCallBound",
    "pineforge::source::ta_number",
    "pineforge::source::simple_ta_length",
)


def assert_source_rename_complete(raw_cpp: str) -> None:
    """Refuse a mixed rename before projecting it onto historical bytes."""
    code = code_only(raw_cpp)
    if not re.search(r"\bpf_safe_source\b", code):
        return
    for spelling in _EMITTER_SOURCE_SPELLINGS:
        code = re.sub(rf"(?<![\w:]){re.escape(spelling)}(?!\w)", " ", code)
    assert not re.search(r"\bsource\b", code), (
        "partial source rename: unescaped 'source' identifier in generated C++"
    )


def without_source_rename(cpp: str) -> str:
    """Reverse Opus P2-3's ``source`` reservation for historical comparisons.

    The reservation avoids collisions with engine namespace ``pineforge::source``.
    Keep this narrow: only the complete C++ identifier ``pf_safe_source``
    becomes ``source``. Preserve longer identifiers, comments and literals
    byte for byte so historical lowering checks still catch other drift.
    Refuse a partial rename before reversing any identifiers.
    The raw-output source reservation regression covers the rename itself.
    """
    assert_source_rename_complete(cpp)
    identifier = re.compile(r"\bpf_safe_source\b")
    parts = []
    last = 0
    for _kind, start, end, _value in regions(cpp):
        parts.append(identifier.sub("source", cpp[last:start]))
        parts.append(cpp[start:end])
        last = end
    parts.append(identifier.sub("source", cpp[last:]))
    return "".join(parts)


def _without_run_failure_scaffold(cpp: str) -> str:
    cpp = without_list_memory(with_engine_questions(cpp)).replace(_EARLIER_SHIMS + '\n', '')
    output = []
    stack = []
    active = True
    for line in cpp.splitlines(keepends=True):
        directive = line.strip()
        if re.match(r'#if(?:def|ndef)?\b', directive):
            feature = 'PINEFORGE_HAS_RUN_FAILURE_CODES_V1' in directive
            stack.append({'feature': feature, 'parent': active, 'converted': False,
                          'absent_branch': directive.startswith('#ifndef')})
            if feature:
                active = active and stack[-1]['absent_branch']
                continue
        elif directive.startswith('#elif') and stack[-1]['feature']:
            active = stack[-1]['parent']
            stack[-1]['converted'] = True
            line = line.replace('#elif defined(PF_SETTINGS_API_VERSION)',
                                '#ifdef PF_SETTINGS_API_VERSION')
        elif directive == '#else' and stack[-1]['feature']:
            active = stack[-1]['parent'] and (stack[-1]['converted'] or
                                              not stack[-1]['absent_branch'])
            if not stack[-1]['converted']:
                continue
        elif directive == '#endif':
            frame = stack.pop()
            active = frame['parent']
            if frame['feature'] and not frame['converted']:
                continue
        if active:
            output.append(line)
    return ''.join(output)


def without_id_sites_receipt(cpp: str) -> str:
    """Remove the id-sites receipt export pair, which builds before it do not define.

    The pair is additive metadata beside the order-shapes receipt: whole-C++
    fixtures and reference builds that predate it compare without it. What a live
    run saves came later still.
    """
    return re.sub(
        r'^    uint32_t strategy_id_sites_api_version\(void\) \{ return 1u; \}\n'
        r'    int strategy_id_sites_receipt\(.*?^        \}\);\n    \}\n',
        '', without_saved_state(cpp), flags=re.MULTILINE | re.DOTALL)


def without_timezone_stop_macros(cpp: str) -> str:
    """Remove the additive macro block emitted only for timestamp calendar scripts.

    The block defines one macro and changes no other line, so
    whole-C++ fixtures and reference builds that predate it compare without it.
    It goes together with the newline that joins it to the next line, as the
    run-stop shim does. Its own rows live in test_timestamp_zone_switch.py.
    """
    return with_engine_questions(cpp).replace(_EARLIER_TIMEZONE_SHIM + '\n', '')


def without_trade_history_policy(cpp: str) -> str:
    """Remove the additive policy block/export and normalize ctor lookup.

    Whole-C++ identity fixtures pinned before L5 compare semantic lowering
    against that accepted scaffold. The L5 raw-output tests cover these two
    emitted ABI pieces directly. The compatibility change also qualifies the constructor's
    existing configure call with ``this->``; normalize only that statement
    when comparing historical lowering. Raw constructor compile/spelling
    coverage lives in test_cr150_constructor_names.py. The id-sites receipt
    exports are removed as well (``without_id_sites_receipt``), and so is the
    conditional timezone stop macro block (``without_timezone_stop_macros``).
    """
    cpp = without_timezone_stop_macros(without_list_memory(with_engine_questions(cpp)))
    cpp = without_id_sites_receipt(cpp)
    cpp = cpp.replace(
        '        this->configure_pine_strategy(cfg);\n',
        '        configure_pine_strategy(cfg);\n')
    # The order-shapes receipt's host_reads records emitted host-member uses.
    # Non-readers gain this setter element when it becomes reserved; readers
    # emit no policy call and have no such element.
    cpp = cpp.replace('\\"set_trade_history_streamable\\",', '')
    cpp = re.sub(
        r'^#if defined\(PINEFORGE_HAS_TRADE_HISTORY_POLICY_V1\)\n'
        r'        (?:this->)?set_trade_history_streamable\(true\);\n'
        r'^#endif\n',
        '', cpp, flags=re.MULTILINE)
    return re.sub(
        r'^    int strategy_reads_trade_history\(void\) \{\n'
        r'        return [01];\n'
        r'    \}\n',
        '', cpp, flags=re.MULTILINE)


def without_restore_script_state(cpp: str) -> str:
    """Remove the body of the generated rollback hook.

    A fill recalculation restores chart state only; the request.security
    context's own progression is left alone, so that one function's text
    differs from every older reference. Pins that guard everything else in
    the emission compare with it removed on both sides. What a live run saves is
    newer than any reference, too.
    """
    cpp = without_saved_state(cpp)
    marker = "    void restore_script_state() override {\n"
    if marker not in cpp:
        return cpp
    start = cpp.index(marker)
    return cpp[:start] + cpp[cpp.index("\n    }\n", start):]


def legacy_cpp(cpp: str) -> str:
    cpp = with_cap_fallback(without_magnifier_number(cpp))
    # Coded-stop ABIs are additive; retain their actual call-site changes.
    cpp = _without_run_failure_scaffold(cpp)
    # The trade-history policy and per-strategy reader export are also
    # additive. Historical lowering oracles intentionally ignore both so the
    # feature's ABI shape is covered by its own raw-output tests.
    cpp = without_trade_history_policy(cpp)
    # A rejected timestamp zone now stops the run, which historical lowering
    # oracles do not model; its own rows pin it. The retained time-field
    # template still adds a zone acceptance term to its UTC branch.
    cpp = cpp.replace(
        ' || !pineforge::native_calendar::timezone_accepted(_tz)', '')
    cpp = re.sub(
        r'\} else if \(!pineforge::native_calendar::timezone_accepted\(_tz\)\) '
        r'\{ _PF_TIMEZONE_STOP\(.*?\); \} else \{ ',
        '} else { ', cpp,
    )
    cpp = cpp.replace(
        '#if __has_include(<pineforge/checked_settings.hpp>)\n'
        '#include <pineforge/checked_settings.hpp>\n#endif\n', '')
    cpp = re.sub(r'^#ifdef PF_CAPABILITIES_API_VERSION\n.*?^#endif\n', '',
                 cpp, flags=re.MULTILINE | re.DOTALL)
    cpp = re.sub(r'^#ifdef PF_SETTINGS_API_VERSION\n.*?^#endif\n', '',
                 cpp, flags=re.MULTILINE | re.DOTALL)
    cpp = re.sub(r'^#ifndef PF_SETTINGS_API_VERSION\n.*?^#endif\n', '',
                 cpp, flags=re.MULTILINE | re.DOTALL)
    cpp = re.sub(r'^    void _pf_record_failure\(.*?\n    }\n'
                 r'    bool _pf_refuse_failed_setting\(.*?\n    }\n', '',
                 cpp, flags=re.MULTILINE | re.DOTALL)
    cpp = cpp.replace('    bool _pf_setting_failed_ = false;\n', '')
    cpp = cpp.replace('    std::string _pf_setting_failure_;\n', '')
    cpp = cpp.replace('        _pf_require_settings_ok();\n', '')
    cpp = cpp.replace('        if (strat->_pf_refuse_failed_setting(out)) return;\n', '')
    cpp = cpp.replace(
        '        if (!strat->_pf_refuse_failed_setting(out)) strat->fill_report(out);\n',
        '        strat->fill_report(out);\n')
    cpp = re.sub(r'        } catch \(const std::exception& _pf_error\) \{\n.*?'
                 r'        } catch \(\.\.\.\) \{\n.*?        }\n', '',
                 cpp, flags=re.DOTALL)
    cpp = re.sub(r'^        catch \(const std::exception& _pf_error\).*?\n'
                 r'        catch \(\.\.\.\).*?\n', '', cpp, flags=re.MULTILINE)
    cpp = cpp.replace(
        '        try { return new GeneratedStrategy(); } catch (...) { return nullptr; }\n',
        '        return new GeneratedStrategy();\n')
    cpp = cpp.replace(
        '    void run_backtest(void* s, Bar* bars, int n, ReportC* out) {\n'
        '        try {\n',
        '    void run_backtest(void* s, Bar* bars, int n, ReportC* out) {\n')
    cpp = cpp.replace(
        '        strat->fill_report(out);\n        } catch (...) {}\n',
        '        strat->fill_report(out);\n')
    cpp = cpp.replace(
        '    void run_backtest_full(void* s, Bar* bars, int n, const char* input_tf, const char* script_tf,\n'
        '                           int bar_magnifier, int magnifier_samples, int magnifier_dist, ReportC* out) {\n'
        '        try { _pf_run_backtest_full_impl(s, bars, n, input_tf, script_tf, bar_magnifier, magnifier_samples, magnifier_dist, out); }\n'
        '    }\n', '')
    cpp = cpp.replace('    static void _pf_run_backtest_full_impl(',
                      '    void run_backtest_full(')
    for statement in (
        'delete static_cast<GeneratedStrategy*>(s);',
        'BacktestEngine::free_report(report);',
        'static_cast<GeneratedStrategy*>(s)->set_input(key, value);',
        'static_cast<GeneratedStrategy*>(s)->set_strategy_override(key, value);',
        'static_cast<GeneratedStrategy*>(s)->set_magnifier_volume_weighted(on != 0);',
    ):
        cpp = cpp.replace(f'        try {{ {statement} }} catch (...) {{}}\n',
                          f'        {statement}\n')
        cpp = cpp.replace(f'        try {{ {statement} }}\n', f'        {statement}\n')
    return cpp


# The generated C++ asked the engine what it could do, one preprocessor question
# at a time, until a converter release was held to one engine release. Text that
# is stored here or built by an earlier tree still asks:
# ``with_engine_questions`` puts the questions and their other answers back into
# today's text, so that the stored bytes stay as they are.
_RELEASE_ERROR = (
    '#ifndef PINEFORGE_HAS_EXIT_ALERT_TEXTS_V1\n'
    '#error "compile this file with the pineforge-engine of the same release as the '
    'pineforge-codegen that wrote it"\n'
    'static_assert(false, "this pineforge-engine is " PINEFORGE_VERSION_FULL);\n'
)
_EARLIER_RELEASE_ERROR = (
    '#ifndef PINEFORGE_HAS_NATIVE_LOWERING_V1\n'
    '#error "generated code requires pineforge-engine native lowering v1 '
    '(PINEFORGE_HAS_NATIVE_LOWERING_V1)"\n'
)


def _guarded(question: str, present: str, absent: str | None = None) -> str:
    other = "" if absent is None else "#else\n" + absent
    return f"{question}\n{present}{other}#endif\n"


def _asked(question: str, present: str, absent: str | None = None) -> tuple[str, str]:
    """Lines of today, and the guarded block they were part of."""
    return present, _guarded(question, present, absent)


def _wrapped(question: str, absent: str | None = None):
    """A substitution that puts what it matched back inside its question."""
    return lambda match: _guarded(question, match[0], absent)


def _put(cpp: str, present: str, earlier: str) -> str:
    """``cpp`` with ``earlier`` wherever the whole lines ``present`` stand."""
    return re.sub("^" + re.escape(present), lambda _match: earlier, cpp, flags=re.M)


def _inside(block: str) -> str:
    """A guarded block's lines without its first and last."""
    return "".join(block.splitlines(keepends=True)[1:-1])


def _newest(earlier: str) -> str:
    """The lines of an earlier block that an engine with every feature compiles."""
    kept, frames = [], []  # a frame: this branch is compiled, a branch was
    for line in earlier.splitlines(keepends=True):
        word = line.split()[0] if line.lstrip().startswith("#") else ""
        if word in ("#if", "#ifdef", "#ifndef"):
            frames.append([word != "#ifndef", word != "#ifndef"])
        elif word in ("#elif", "#else"):
            compiled = word == "#else" and not frames[-1][1]
            frames[-1] = [compiled, frames[-1][1] or compiled]
        elif word == "#endif":
            frames.pop()
        elif all(compiled for compiled, _ in frames):
            kept.append(line)
    return "".join(kept)


_EARLIER_SHIMS = (
    "\n#ifdef PINEFORGE_HAS_RUN_FAILURE_CODES_V1\n" + RUN_STOP_SHIMS_CPP[1:] + "#else\n"
    "#define _PF_NO_DATA_STOP(function, call, line, english) pine_runtime_error(std::string(english))\n"
    "#define _PF_OTHER_SYMBOL_STOP(function, symbol, call, line, english) pine_runtime_error(std::string(english))\n"
    "#define _PF_ARRAY_STOP(reason, method, english) pine_runtime_error(english)\n"
    "#define _PF_COLLECTION_STOP(reason, object, english) pine_runtime_error(english)\n"
    "#define _PF_NA_STOP(object, english) throw std::runtime_error(english)\n"
    "#define _PF_LIMIT_STOP(limit, max, english) throw std::length_error(english)\n"
    "#define _PF_UNSUPPORTED_STOP(reason, line, english) pine_runtime_error(std::string(english))\n"
    "#define _PF_STRING_STOP(reason, english) pine_runtime_error(std::string(english))\n"
    "#define _PF_ENGINE_INVARIANT(english, legacy_type) throw legacy_type(english)\n"
    "#define _PF_INVARIANT_AT(container, index) (container).at(index)\n"
    "#define _PF_SETTING_FAILURE(strategy, entrypoint, message, reason) "
    "(strategy)->_pf_record_setting_failure(entrypoint, message)\n"
    "#endif\n"
)
_EARLIER_TIMEZONE_SHIM = _guarded(
    "#ifdef PINEFORGE_HAS_TIMEZONE_STOP_V1", TIMEZONE_STOP_SHIM_CPP,
    "#define _PF_TIMEZONE_STOP(function, zone, english) pine_runtime_error(std::string(english))\n")

_EARLIER_SETTING_MEMBERS = """\
    bool _pf_setting_failed_ = false;
    std::string _pf_setting_failure_;
#ifdef PINEFORGE_HAS_RUN_FAILURE_CODES_V1
    ::pineforge::RunFailureInfo _pf_setting_failure_info_{::pineforge::RunFailureCode::none, {}};
#ifdef PF_SETTINGS_API_VERSION
    using _pf_setting_error_base = ::pineforge::checked_settings::LatchedSettingsFailure;
#else
    using _pf_setting_error_base = std::runtime_error;
#endif
    struct _pf_latched_setting_error : _pf_setting_error_base, ::pineforge::RunFailureInfo {
        _pf_latched_setting_error(const std::string& text, const ::pineforge::RunFailureInfo& info)
            : _pf_setting_error_base(text), ::pineforge::RunFailureInfo(info) {}
    };
#endif
    void _pf_record_failure(const char* entrypoint, const char* message) noexcept {
#ifdef PINEFORGE_HAS_RUN_FAILURE_CODES_V1
        try { ::pineforge::note_run_failure_unknown(*this, entrypoint); } catch (...) {}
#else
        try { last_error_ = entrypoint; last_error_ += ": "; last_error_ += message; } catch (...) {}
#endif
    }
    void _pf_record_failure(const char* entrypoint, const std::exception& error) noexcept {
#ifdef PINEFORGE_HAS_RUN_FAILURE_CODES_V1
        try { ::pineforge::note_run_failure(*this, entrypoint, error); } catch (...) {}
#else
        _pf_record_failure(entrypoint, error.what());
#endif
    }
#ifdef PINEFORGE_HAS_RUN_FAILURE_CODES_V1
    template <typename FailureInfo>
    void _pf_record_setting_failure(const char* entrypoint, const char* message, FailureInfo failure_info) noexcept {
#else
    void _pf_record_setting_failure(const char* entrypoint, const char* message) noexcept {
#endif
        if (!_pf_setting_failed_) {
            _pf_setting_failed_ = true;
            try { _pf_setting_failure_ = entrypoint; _pf_setting_failure_ += ": "; _pf_setting_failure_ += message; } catch (...) {}
#ifdef PINEFORGE_HAS_RUN_FAILURE_CODES_V1
            try { _pf_setting_failure_info_ = failure_info(); }
            catch (...) { _pf_setting_failure_info_ = ::pineforge::RunFailureInfo(::pineforge::RunFailureCode::out_of_memory, {}); }
#endif
        }
        _pf_refuse_failed_setting(nullptr);
    }
    void _pf_require_settings_ok() const {
#ifdef PINEFORGE_HAS_RUN_FAILURE_CODES_V1
        if (_pf_setting_failed_) throw _pf_latched_setting_error(_pf_setting_failure_.empty() ? "legacy strategy setter failed" : _pf_setting_failure_, _pf_setting_failure_info_);
#elif defined(PF_SETTINGS_API_VERSION)
        if (_pf_setting_failed_) throw ::pineforge::checked_settings::LatchedSettingsFailure(_pf_setting_failure_.empty() ? "legacy strategy setter failed" : _pf_setting_failure_);
#else
        if (_pf_setting_failed_) throw std::runtime_error(_pf_setting_failure_.empty() ? "legacy strategy setter failed" : _pf_setting_failure_);
#endif
    }
    bool _pf_refuse_failed_setting(ReportC* out) noexcept {
        if (!_pf_setting_failed_) return false;
#ifdef PINEFORGE_HAS_RUN_FAILURE_CODES_V1
        try { ::pineforge::note_run_failure(*this, _pf_setting_failure_.empty() ? "legacy strategy setter failed" : _pf_setting_failure_, _pf_setting_failure_info_.run_failure()); } catch (...) {}
#else
        try { last_error_ = _pf_setting_failure_.empty() ? "legacy strategy setter failed" : _pf_setting_failure_; } catch (...) {}
#endif
        if (out) *out = ReportC{};
        return true;
    }
"""

# Earlier programs left the run status as it was when a setter refused a value.
SETTER_STATUS = (
    "        if (!pineforge::source::PineStrategyHost::settings_in_use()) "
    "pineforge::source::PineStrategyHost::last_run_status_ = 1;\n")

_EARLIER_CREATE = """\
#if defined(PINEFORGE_HAS_RUN_FAILURE_CODES_V1) && defined(PF_SETTINGS_API_VERSION)
    int strategy_create_checked(const char* params_json, void** out, char* error, size_t error_capacity);
#endif
    void* strategy_create(const char* params_json) {
#if defined(PINEFORGE_HAS_RUN_FAILURE_CODES_V1) && defined(PF_SETTINGS_API_VERSION)
        void* out = nullptr;
        strategy_create_checked(nullptr, &out, nullptr, 0);
        return out;
#else
        try { return new GeneratedStrategy(); } catch (...) { return nullptr; }
#endif
    }
"""

# The older override setter read its key and value by itself.
_EARLIER_OVERRIDE_EXPORT = """\
        try { static_cast<GeneratedStrategy*>(s)->set_strategy_override(key, value); }
        catch (const std::invalid_argument& _pf_error) { _PF_SETTING_FAILURE(static_cast<GeneratedStrategy*>(s), "strategy_set_override", _pf_error.what(), "unparseable_value"); }
        catch (const std::out_of_range& _pf_error) { _PF_SETTING_FAILURE(static_cast<GeneratedStrategy*>(s), "strategy_set_override", _pf_error.what(), "unparseable_value"); }
"""

_EARLIER_RECORDED_FALLBACK = """\
    double _pf_recorded(const std::string&, bool& missing) const {
        missing = true;
        return na<double>();
    }
"""

# What stands today in one place, and what stood there.
_QUESTIONS = (
    ("#include <pineforge/source/pine_strategy_host.hpp>\n#include <utility>\n",
     "#include <pineforge/source/pine_strategy_host.hpp>\n"
     + _guarded("#ifndef PINEFORGE_HAS_RUNTIME_CONTEXT_SERVICE_V1",
                '#error "Runtime request templates require the paired runtime-context engine"\n')
     + "#include <utility>\n"),
    _asked("#if __has_include(<pineforge/checked_settings.hpp>)",
           "#include <pineforge/checked_settings.hpp>\n"),
    *(_asked(question, f"#define {macro} {tail}\n", f"#define {macro}\n")
      for question, macro, tail in (
          ("#ifdef PF_PINE_TIME_HAS_SESSION_DAY",
           "PF_PINE_TIME_SESSION_DAY_ARGS(tz, sess)", ", tz, sess"),
          ("#ifdef PF_VWAP_HAS_SESSION_ANCHOR",
           "PF_VWAP_SESSION_ANCHOR_ARGS(tz, sess)", ", tz, sess"))),
    ("// Unbounded as well, and nothing is kept of a deleted drawing.\n"
     "constexpr StandingDrawings _PF_DRAWING_STANDING{};\n", _STANDING_DRAWINGS),
    ("    void prepare_script_run(const Bar* bars, int n, bool allow_precalculation) override {\n",
     _guarded("#ifndef PINEFORGE_HAS_SCRIPT_RUN_PREPARE_V1",
              '#error "Generated lifecycle reset requires a matching PineForge engine; '
              'rebuild with script-run preparation support"\n')
     + "    void prepare_script_run(const Bar* bars, int n, bool allow_precalculation) override {\n"),
    _asked("#if defined(PINEFORGE_HAS_EXPLICIT_PINE_EXECUTION_ADAPTER_V1)",
           "        pineforge::source::PineStrategyHost::attach_pine_execution_adapter();\n"),
    # A script without calc_on_every_history_tick did not say it.
    ("        cfg.varip_storage = decltype(cfg.varip_storage)::OutsideStore;\n", ""),
    _asked("#if defined(PINEFORGE_HAS_TRADE_HISTORY_POLICY_V1)",
           "        this->set_trade_history_streamable(true);\n"),
    _asked("#ifdef PINEFORGE_HAS_TIME_TRADINGDAY_CALENDAR_V1",
           "        return pine_time_tradingday_calendar(t);\n",
           "        return pine_time_tradingday(t, syminfo_.session, syminfo_.timezone);\n"),
    _asked("#ifdef PINEFORGE_HAS_SESSION_KIND_V1",
           "        return syminfo_.session_kind;\n", "        return syminfo_.session;\n"),
    (SETTER_STATUS, ""),
    (_newest(_EARLIER_SETTING_MEMBERS), _EARLIER_SETTING_MEMBERS),
    *((_inside(block), block) for block in (*_UNFILLED_ORDER_BLOCKS, _LIST_ENDS_RECEIPT)),
    *((block, "") for block in _FILL_LIMIT_BLOCKS),
    *((line, "#ifdef PF_SETTINGS_API_VERSION\n" + line) for line in (
        "    static pineforge::source::PineStrategyConfig _pf_settings_declared_config() {\n",
        "    uint32_t strategy_settings_api_version(void) { return PF_SETTINGS_API_VERSION; }\n")),
    *((lines, lines + "#endif\n") for lines in (
        '        return _pf_document + "]}";\n    }\n',
        "            ::pineforge::checked_settings::require(_pf_error.empty(), _pf_error.c_str(), "
        "PF_SETTINGS_RUN_FAILED);\n        });\n    }\n")),
    ("    uint32_t strategy_capabilities_api_version(void) { return PF_CAPABILITIES_API_VERSION; }\n",
     "#ifdef PF_SETTINGS_API_VERSION\n#ifdef PF_CAPABILITIES_API_VERSION\n"
     "    uint32_t strategy_capabilities_api_version(void) { return PF_CAPABILITIES_API_VERSION; }\n"),
    ("    int strategy_reads_trade_history(void) {\n",
     "#endif\n#endif\n    int strategy_reads_trade_history(void) {\n"),
    (_newest(_EARLIER_CREATE), _EARLIER_CREATE),
    ("        _pf_apply_override(_pf_key, _pf_value);\n    }\n"
     "    void _pf_apply_override(const std::string& _pf_key, const std::string& _pf_value) {\n", ""),
    ("        try { static_cast<GeneratedStrategy*>(s)->_pf_apply_override(key, value); }\n"
     "        catch (const ::pineforge::checked_settings::Error& _pf_error) "
     "{ _PF_SETTING_FAILURE(static_cast<GeneratedStrategy*>(s), "
     '"strategy_set_override", _pf_error.message, "unparseable_value"); }\n',
     _EARLIER_OVERRIDE_EXPORT),
    ("        auto* strat = static_cast<GeneratedStrategy*>(s);\n",
     "        auto* strat = static_cast<GeneratedStrategy*>(s);\n"
     + _guarded("#ifndef PF_SETTINGS_API_VERSION",
                "        if (strat->_pf_refuse_failed_setting(out)) return;\n")),
    _asked("#ifdef PINEFORGE_HAS_BAR_MAGNIFIER_NOT_GIVEN_V1",
           '        strat->run(bars, n, "", "", -1, 4, MagnifierDistribution::ENDPOINTS);\n',
           '        strat->run(bars, n, "", "", false, 4, MagnifierDistribution::ENDPOINTS);\n'),
    _asked("#ifdef PINEFORGE_HAS_SYMBOL_SECURITY_EVAL_V1",
           "        _PFForeignEmaSeeding _pf_ema_seeding;\n"),
    ("    // request.earnings / dividends / splits / financial: the series the requests\n",
     "#ifdef PINEFORGE_HAS_SYMBOL_SECURITY_EVAL_V1\n"
     "    // request.earnings / dividends / splits / financial: the series the requests\n"),
    ("        return missing ? na<double>() : recorded_series_value(key);\n    }\n",
     "        return missing ? na<double>() : recorded_series_value(key);\n    }\n"
     "#else\n" + _EARLIER_RECORDED_FALLBACK + "#endif\n"),
    ("    // The engine matches chart names regardless of letter case.\n",
     "#ifdef PINEFORGE_HAS_SYMBOL_SECURITY_EVAL_V1\n"
     "    // A request of another symbol reads the chart when its symbol string is the\n"
     "    // chart's: the one the requests manifest resolves it to, else the chart's\n"
     "    // ticker id or ticker " + _KEY_NOTE),
    (_newest(_KEY_BLOCK), _KEY_BLOCK),
    ("        const bool _pf_chart = _pf_symbol_is_chart(_pf_text);\n",
     "        const bool _pf_chart = _pf_text.empty() || _pf_symbol_is_chart(_pf_text);\n"),
    # Restore the chart test last: its key lookup already has its guard.
    ("        return pineforge::source::PineStrategyHost::names_chart_symbol(symbol);\n",
     _KEY_BLOCK
     + "        const auto facts = symbol_facts_.find(_pf_symbol_key);\n"
       "        if (facts != symbol_facts_.end() && !facts->second.canonical.empty())\n"
       "            return facts->second.canonical == syminfo_.tickerid;\n"
     + _PRO_NAME_BLOCK),
)

_EARLIER_ANCHORED_VWAP = """\
class _PFAnchoredVWAP {
    ta::VWAP impl_;
public:
    double compute(double src, double volume, int64_t timestamp, const std::string& tz, const std::string& session, bool) {
#ifdef PF_VWAP_HAS_SESSION_ANCHOR
        return impl_.compute(src, volume, timestamp, tz, session);
#else
        (void)tz; (void)session;
        return impl_.compute(src, volume, timestamp);
#endif
    }
    double recompute(double src, double volume, int64_t timestamp, const std::string& tz, const std::string& session, bool) {
#ifdef PF_VWAP_HAS_SESSION_ANCHOR
        return impl_.recompute(src, volume, timestamp, tz, session);
#else
        (void)tz; (void)session;
        return impl_.recompute(src, volume, timestamp);
#endif
    }
};
"""

_EARLIER_ANCHORED_BANDS = """\
class _PFAnchoredVWAPBands {
    ta::VWAP impl_;
    double mult_;
public:
    explicit _PFAnchoredVWAPBands(double mult) : mult_(mult) {}
    ta::VWAPBandsResult compute(double src, double volume, int64_t timestamp, const std::string& tz, const std::string& session, bool) {
#ifdef PF_VWAP_HAS_SESSION_ANCHOR
        return impl_.compute_bands(src, volume, timestamp, mult_, tz, session);
#else
        (void)tz; (void)session;
        return impl_.compute_bands(src, volume, timestamp, mult_);
#endif
    }
    ta::VWAPBandsResult recompute(double src, double volume, int64_t timestamp, const std::string& tz, const std::string& session, bool) {
#ifdef PF_VWAP_HAS_SESSION_ANCHOR
        return impl_.recompute_bands(src, volume, timestamp, mult_, tz, session);
#else
        (void)tz; (void)session;
        return impl_.recompute_bands(src, volume, timestamp, mult_);
#endif
    }
};
"""

_EARLIER_PIVOT_LEVELS = """\
class _PFPivotPointLevels {
public:
    std::vector<double> compute(const std::string& type, bool, bool, double, double high, double low, double close) {
        return ta::pivot_point_levels(type, high, low, close);
    }
    std::vector<double> recompute(const std::string& type, bool, bool, double, double high, double low, double close) {
        return ta::pivot_point_levels(type, high, low, close);
    }
};
"""

_EARLIER_SECURITY_RUN = """\
        strat->run(bars, n, itf, stf, bar_magnifier != 0, magnifier_samples,
                   static_cast<MagnifierDistribution>(magnifier_dist));
"""

_EARLIER_BATCH_RUN = """\
        bool needs_full_run = (bar_magnifier != 0)
            || !itf.empty() || !stf.empty();
        if (!needs_full_run) {
            strat->run(bars, n);
        } else {
            strat->run(bars, n, itf, stf, bar_magnifier != 0, magnifier_samples,
                       static_cast<MagnifierDistribution>(magnifier_dist));
        }
"""

# The same for the places whose text depends on the script.
_PATTERN_QUESTIONS = (
    (re.compile(
        r'^(?P<head>        std::string stf = script_tf \? script_tf : "";\n)'
        r'(?P<run>(?P<short>        if \(bar_magnifier [^\n]+\n)?'
        r'        strat->run\(bars, n, itf, stf, bar_magnifier, magnifier_samples,\n'
        r'                   static_cast<MagnifierDistribution>\(magnifier_dist\)\);\n)', re.M),
     lambda m: m["head"] + _guarded(
         "#ifdef PINEFORGE_HAS_BAR_MAGNIFIER_NOT_GIVEN_V1", m["run"],
         "        if (bar_magnifier < 0) bar_magnifier = 0;\n"
         + (_EARLIER_BATCH_RUN if m["short"] else _EARLIER_SECURITY_RUN))),
    (re.compile(r"^(?:        catch \(const std::(?:invalid_argument|out_of_range)& _pf_error\) "
                r"\{[^\n]*\n){2}", re.M),
     _wrapped("#ifdef PINEFORGE_HAS_RUN_FAILURE_CODES_V1")),
    (re.compile(r"^        if \(foreign_context_ != nullptr\) [^\n]* = pine_bar_index\(\);\n"
                r"        else\n", re.M),
     _wrapped("#ifdef PINEFORGE_HAS_SYMBOL_SECURITY_EVAL_V1")),
    (re.compile(r"^        \{\n            (?:const )?std::string _pf_symbol = (?:.*\n)*?"
                r"            \} else \{\n                _pf_sec_missing_(?P<site>\d+) = true;\n"
                r"            \}\n        \}\n", re.M),
     lambda m: _guarded("#ifdef PINEFORGE_HAS_SYMBOL_SECURITY_EVAL_V1", m[0],
                        f"        _pf_sec_missing_{m['site']} = true;\n")),
    (re.compile(r"^    struct _PFForeignEmaSeeding \{\n(?:.*\n)*?    \};\n"
                r"(?P<column>    // A footprint's delta: [^\n]*\n(?:.*\n)*?    \}\n)?", re.M),
     lambda m: m[0] + ("#else\n    double _pf_symbol_column(int, const char*) const "
                       "{ return na<double>(); }\n" if m["column"] else "") + "#endif\n"),
    (re.compile(r"^    std::string _pf_requested_periods\(\) const \{\n(?:.*\n)*?    \}\n", re.M),
     _wrapped("#ifdef PF_SETTINGS_API_VERSION")),
    (re.compile(r'^        _PF_COLLECTION_STOP\("historical_modified", "(?:array|matrix)", '
                r"[^\n]*\);\n(?=    \}\n)", re.M),
     lambda m: m[0] + _guarded("#ifndef PINEFORGE_HAS_RUN_FAILURE_CODES_V1", "        throw 0;\n")),
    *((re.compile(rf"^class {name} \{{\n(?:.*\n)*?\}};\n", re.M), _wrapped(question, earlier))
      for name, question, earlier in (
          ("_PFAnchoredVWAP", "#ifdef PF_VWAP_HAS_ANCHOR_INPUT", _EARLIER_ANCHORED_VWAP),
          ("_PFAnchoredVWAPBands", "#ifdef PF_VWAP_HAS_ANCHOR_INPUT", _EARLIER_ANCHORED_BANDS),
          ("_PFPivotPointLevels", "#ifdef PF_PIVOT_LEVELS_HAS_ANCHOR", _EARLIER_PIVOT_LEVELS))),
    # strategy.close_all() was written as a close with an empty id.
    (re.compile(r"\bstrategy_close_all\((?P<comment>.*), (?P<now>\w+)\);$", re.M),
     lambda m: f'strategy_close("", {m["comment"]}, na<double>(), na<double>(), {m["now"]});'),
    (re.compile(r'(?:\\"strategy_close\\",)?\\"strategy_close_all\\"'),
     lambda _match: r'\"strategy_close\"'),
)

# A Pine-layer type that a member names, the header that declares it and the
# macro that header had to define for it, in the order of the converter's tables.
_TA_QUESTIONS = (
    ("PineFixedSupertrend", "pine_ta_length", "PINE_FIXED_SUPERTREND"),
    ("PineFixedVwma", "pine_ta_length", "PINE_FIXED_LENGTH"),
    ("PineIii", "pine_ta_flat_range", "PINE_FLAT_RANGE"),
    ("PineWvad", "pine_ta_flat_range", "PINE_FLAT_RANGE"),
    ("PineSar", "pine_ta_length", "PINE_SAR"),
    ("PineFixedDmi", "pine_ta_length", "PINE_FIXED_LENGTH"),
    ("PineFixedMfi", "pine_ta_length", "PINE_FIXED_LENGTH"),
    ("PineRci", "pine_ta_length", "PINE_RCI"),
    ("PineCci", "pine_ta_cci", "PINE_CCI"),
    *((f"PineFixed{name}", "pine_ta_length", "PINE_FIXED_LENGTH")
      for name in "Rma Sma Rsi Atr Hma Highest Lowest HighestBars LowestBars".split()),
    *((f"Series{name}", f"pine_ta_series_{group}", f"PINE_SERIES_{name.upper()}")
      for group, names in (
          ("ma", "Wma Vwma Alma Linreg Bb Bbw VwapBands"),
          ("stats", "Stdev Variance Dev Range Median Mode Percentrank PercentileLinear "
                    "Correlation MathSum"),
          ("osc", "Stoch Cci Mfi Mom Roc Cmo Wpr Cog Rising Falling"))
      for name in names.split()),
    ("SeriesPivotHigh", "pine_ta_length", "PINE_SERIES_PIVOT"),
    ("SeriesPivotLow", "pine_ta_length", "PINE_SERIES_PIVOT"),
)
_TA_ERRORS = {
    "PINE_FIXED_SUPERTREND": "ta.supertrend requires the paired pineforge-engine fixed-argument adapter",
    "PINE_FIXED_LENGTH": "generated code requires the paired pineforge-engine fixed-length adapters",
    "PINE_FLAT_RANGE": "ta.iii and ta.wvad require the paired pineforge-engine flat-range adapters",
    "PINE_SAR": "ta.sar requires the paired pineforge-engine Pine-layer adapter",
    "PINE_RCI": "ta.rci requires the paired pineforge-engine Pine-layer adapter",
    "PINE_CCI": "ta.cci requires the paired pineforge-engine Pine-layer adapter",
    "PINE_SERIES_PIVOT": "ta.pivothigh and ta.pivotlow require the paired pineforge-engine series adapters",
}
# Calls whose name is not their series type's in lower case.
_SERIES_CALLS = {"VwapBands": "ta.vwap", "MathSum": "math.sum",
                 "PercentileLinear": "ta.percentile_linear_interpolation"}


def _ta_error(type_name: str, macro: str) -> str:
    text = _TA_ERRORS.get(macro)
    if text is None:
        name = type_name.removeprefix("Series")
        call = _SERIES_CALLS.get(name, f"ta.{name.lower()}")
        text = f"{call} requires the paired pineforge-engine series adapter"
    return f'#error "{text} (PINEFORGE_HAS_{macro})"\n'


def _with_pine_ta_questions(cpp: str) -> str:
    """The guards that followed a Pine-layer header's include."""
    code = code_only(cpp)
    asked: dict[str, dict[str, str]] = {}
    for type_name, header, macro in _TA_QUESTIONS:
        if re.search(rf"pineforge::source::{type_name}\b", code):
            asked.setdefault(header, {})[macro] = type_name
    for header, macros in asked.items():
        include = f"#include <pineforge/source/{header}.hpp>\n"
        cpp = _put(cpp, include, include + "".join(
            _guarded(f"#ifndef PINEFORGE_HAS_{macro}", _ta_error(type_name, macro))
            for macro, type_name in macros.items()))
    return cpp


def without_text_views(cpp: str) -> str:
    """A written text that the script only compares or searches is a view of the
    literal. An earlier text made a ``std::string`` of the same bytes there. The
    helpers that only read a text took one by reference."""
    cpp = cpp.replace('std::string_view("', 'std::string("')
    for name in ("length", "decode", "half_at", "has_half", "pos", "contains", "affix"):
        cpp = re.sub(
            rf"^inline .*\b_pf_u16_{name}\(.*\) \{{$",
            lambda head: head.group().replace("std::string_view ", "const std::string& "),
            cpp, flags=re.MULTILINE)
    return cpp


def with_engine_questions(cpp: str) -> str:
    """Today's generated C++ in the form that asked the engine. A text without
    today's release check (an earlier one, or a piece of one) stays as it is, but
    for what a live run saves, for the views of texts and for the short forms of a
    comparison and of an index: no earlier text has those."""
    cpp = with_long_forms(without_text_views(without_saved_state(cpp)))
    if _RELEASE_ERROR not in cpp:
        return cpp
    cpp = cpp.replace(_RELEASE_ERROR, _EARLIER_RELEASE_ERROR)
    cpp = cpp.replace(RUN_STOP_SHIMS_CPP, _EARLIER_SHIMS)
    cpp = cpp.replace(TIMEZONE_STOP_SHIM_CPP, _EARLIER_TIMEZONE_SHIM)
    for present, earlier in _QUESTIONS:
        cpp = _put(cpp, present, earlier)
    for pattern, earlier in _PATTERN_QUESTIONS:
        cpp = pattern.sub(earlier, cpp)
    return _with_pine_ta_questions(cpp)
