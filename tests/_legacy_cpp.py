"""Compare frozen lowering bytes without additive settings/capabilities/stop ABIs."""
import json
import re
from pathlib import Path

from pineforge_codegen.codegen.helpers_syminfo import _MAIN_TICKERID_CPP
from pineforge_codegen.codegen.run_stops import (
    RUN_STOP_SHIMS_CPP, TIMEZONE_STOP_SHIM_CPP,
)
from pineforge_codegen.codegen.tv_string_units import TV_STRING_UNITS_CPP
from tests._cpp_tokens import code_only, regions
from tests._list_memory import without_list_memory
from tests._numeric_expected import integer_store, prior_integer_casts, require_numeric_hunk


# Literal from a89a1fd2:pineforge_codegen/codegen/helpers_syminfo.py, preserved in the wire fixture.
_WIRE_FIXTURE = Path(__file__).parent / "fixtures/diagnostic_notes/product.before.json"
_FROZEN_CPP = json.loads(json.loads(_WIRE_FIXTURE.read_text())["wire"]["chart_ema"])["cpp"]
_TICKERID_START = _FROZEN_CPP.index("static inline std::string _pf_derive_main_tickerid(")
_HELPERS_END_MARKER = "\n// --- end syminfo derivation helpers ---"
_HELPERS_END = _FROZEN_CPP.index(_HELPERS_END_MARKER, _TICKERID_START)
_OLD_TICKER_HELPERS = _FROZEN_CPP[_TICKERID_START:_HELPERS_END]
_CURRENT_TICKERID = _MAIN_TICKERID_CPP.split("\n\n", 1)[1]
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
    for block in _MAGNIFIER_NUMBER_BLOCKS:
        cpp = cpp.replace(block, "", 1)
    return cpp.replace('#endif\n' + _FILL_REPORT, _FILL_REPORT)


def legacy_settings_freeze(cpp: str) -> str:
    """Restore the wrappers, the two historical guards and their sorted host read."""
    cpp = without_list_memory(without_magnifier_number(cpp))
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

    def host_reads(match):
        # The historical guards read these three names themselves.
        names = {*re.findall(r'\\"(\w+)\\"', match[2]),
                 "StreamPhase", "script_bars_processed", "stream_phase_"}
        return match[1] + ",".join(f'\\"{name}\\"' for name in sorted(names)) + "]"

    return re.sub(r'(\\"host_reads\\":\[)([^\]]*)\]', host_reads, cpp, count=1)


def without_max_unfilled_orders(cpp: str) -> str:
    """Restore the settings scaffold for comparisons with earlier versions."""
    cpp = legacy_settings_freeze(cpp)
    for block in _UNFILLED_ORDER_BLOCKS:
        cpp = cpp.replace(block, "", 1)
    return cpp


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
    """Restore the earlier guard only where narrowing cannot change the offset."""
    return re.sub(
        r"if \(_use_precalc\) \{ const int _pf_hist_offset = \(int\)\(([0-9]{1,4}|10000)\); "
        r"if \(is_na\(_pf_hist_offset\) \|\| _pf_hist_offset < 0 \|\| "
        r"_pf_hist_offset > bar_index_\) return na<double>\(\); "
        r"const auto _pf_hist_bar = static_cast<std::size_t>\(bar_index_ - _pf_hist_offset\); ",
        r"if (_use_precalc) { auto _pf_hist_offset_raw = (\1); "
        "if (is_na(_pf_hist_offset_raw)) return na<double>(); "
        "long double _pf_hist_offset_numeric = static_cast<long double>(_pf_hist_offset_raw); "
        "if (bar_index_ < 0 || _pf_hist_offset_numeric < 0.0L || "
        "_pf_hist_offset_numeric > static_cast<long double>(bar_index_)) return na<double>(); "
        "std::size_t _pf_hist_offset = static_cast<std::size_t>(_pf_hist_offset_numeric); "
        "std::size_t _pf_hist_bar = static_cast<std::size_t>(bar_index_) - _pf_hist_offset; ",
        cpp,
    )


def legacy_tickerid_cpp(cpp: str) -> str:
    """Restore the frozen ticker and country helpers for historical comparisons."""
    cpp = _legacy_constant_offsets(cpp)
    cpp = prior_integer_casts(without_max_unfilled_orders(cpp))
    cpp = _legacy_precalc_offsets(cpp)
    cpp = re.sub(r"^" + re.escape(_CURRENT_TICKERID) + "$", _OLD_TICKER_HELPERS, cpp, flags=re.M)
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


def legacy_symbol_key_cpp(cpp: str) -> str:
    """Restore the written-string lookups of the two other-symbol helpers and
    the chart test's ticker line without the engine's pro_name check."""
    cpp = without_max_unfilled_orders(cpp)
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


def with_country_derivation(cpp: str) -> str:
    cpp = prior_integer_casts(without_max_unfilled_orders(cpp))
    # Restore the exchange lookup and separating blank line removed by c458905.
    start = _OLD_TICKER_HELPERS.index("\n\nstatic inline std::string _pf_derive_country(")
    helper = _OLD_TICKER_HELPERS[start:]
    anchor = _CURRENT_TICKERID + _HELPERS_END_MARKER
    if helper in cpp or anchor not in cpp:
        return cpp
    cpp = cpp.replace(anchor, _CURRENT_TICKERID + helper + _HELPERS_END_MARKER, 1)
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
    declaration = re.compile(
        r"^(?P<indent> *)::(?P<type>_pf_LoopWatchdog(?:__pf\d+)?) "
        r"(?P<timer>_pf_loop_watchdog_(?P<index>\d+)(?:__pf\d+)?)\{bar_index_, \d+\};\n"
        r"(?P=indent)unsigned (?P<count>_pf_loop_count_(?P=index)(?:__pf\d+)?) = "
        r"(?P=timer)\.begin\(this->(?P<sites>_pf_loop_watchdog_sites(?:__pf\d+)?)"
        r"\[(?P=index)\]\);\n", re.M)
    instances = list(declaration.finditer(cpp))
    assert instances, "watchdog support without a loop"
    kind, sites = instances[0].group("type", "sites")
    support = LOOP_WATCHDOG_CPP.replace("@TYPE@", kind) + "\n\n"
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
        cpp = cpp.replace("inline constexpr int kLoopTimeLimitMs = 2000;\n\n", "", 1)
    # The receipt lists actual host reads. A script that already read bar_index_
    # keeps its entry; only the read contributed by the timer disappears.
    if not re.search(r"\bbar_index_\b", code_only(cpp)):
        cpp = re.sub(r'(\\"host_reads\\":\[)(.*?)\]', lambda m: (
            m[1] + ",".join(k for k in m[2].split(",") if k != r'\"bar_index_\"') + "]"
        ), cpp)
    return cpp


# Exact source-bearing spellings emitted by base.py (host base),
# emit_top.py (its includes, host/config/override uses), checked_settings.py
# (config), security.py (host time_close), and ta.py (length adapters and
# every Pine-layer type of ``_TA_PINE_LAYER_CLASSES`` and
# ``_TA_SERIES_LENGTH_CLASSES``).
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
    "pineforge::source::PineStrategyHost",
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
    "pineforge::source::SeriesPercentileLinear",
    "pineforge::source::SeriesCorrelation",
    "pineforge::source::SeriesMathSum",
    "pineforge::source::SeriesStoch",
    "pineforge::source::SeriesCci",
    "pineforge::source::SeriesMfi",
    "pineforge::source::SeriesMom",
    "pineforge::source::SeriesRoc",
    "pineforge::source::SeriesCmo",
    "pineforge::source::SeriesWpr",
    "pineforge::source::SeriesCog",
    "pineforge::source::SeriesRising",
    "pineforge::source::SeriesFalling",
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
    cpp = without_list_memory(cpp).replace(RUN_STOP_SHIMS_CPP + '\n', '')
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
    fixtures and reference builds that predate it compare without it.
    """
    return re.sub(
        r'^    uint32_t strategy_id_sites_api_version\(void\) \{ return 1u; \}\n'
        r'    int strategy_id_sites_receipt\(.*?^        \}\);\n    \}\n',
        '', cpp, flags=re.MULTILINE | re.DOTALL)


def without_timezone_stop_macros(cpp: str) -> str:
    """Remove the additive macro block emitted only for timestamp calendar scripts.

    The block defines one macro and changes no other line, so
    whole-C++ fixtures and reference builds that predate it compare without it.
    It goes together with the newline that joins it to the next line, as the
    run-stop shim does. Its own rows live in test_timestamp_zone_switch.py.
    """
    return cpp.replace(TIMEZONE_STOP_SHIM_CPP + '\n', '')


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
    cpp = without_timezone_stop_macros(without_list_memory(cpp))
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
    the emission compare with it removed on both sides.
    """
    marker = "    void restore_script_state() override {\n"
    if marker not in cpp:
        return cpp
    start = cpp.index(marker)
    return cpp[:start] + cpp[cpp.index("\n    }\n", start):]


def legacy_cpp(cpp: str) -> str:
    cpp = without_magnifier_number(cpp)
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
