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


# Literal from a89a1fd2:pineforge_codegen/codegen/helpers_syminfo.py, preserved in the wire fixture.
_WIRE_FIXTURE = Path(__file__).parent / "fixtures/diagnostic_notes/product.before.json"
_FROZEN_CPP = json.loads(json.loads(_WIRE_FIXTURE.read_text())["wire"]["chart_ema"])["cpp"]
_TICKERID_START = _FROZEN_CPP.index("static inline std::string _pf_derive_main_tickerid(")
_OLD_TICKERID = _FROZEN_CPP[_TICKERID_START:_FROZEN_CPP.index("\n}", _TICKERID_START) + 2]
_CURRENT_TICKERID = _MAIN_TICKERID_CPP.split("\n\n", 1)[1]
_UNITS_START = "\n".join(TV_STRING_UNITS_CPP.splitlines()[:2])


def legacy_settings_cpp(cpp: str) -> str:
    """Restore the two pre-#728 guards and their entries in the order-shapes receipt."""
    guard = (
        '        ::pineforge::checked_settings::require(!pineforge::source::PineStrategyHost::settings_in_use(), '
        '"settings are frozen after execution begins", PF_SETTINGS_UNSUPPORTED);\n'
    )
    count = cpp.count(guard)
    assert count == 2, f"NOT COMPARED: expected two checked setter guards, got {count}"
    cpp = cpp.replace(guard, guard.replace(
        "!pineforge::source::PineStrategyHost::settings_in_use()",
        "script_bars_processed() == 0 && stream_phase_ == StreamPhase::IDLE",
    ))
    receipts = list(re.finditer(r'\\"host_reads\\":\[\\"(.*?)\\"\]', cpp))
    assert len(receipts) == 1, f"NOT COMPARED: expected one host_reads list, got {len(receipts)}"
    reads = receipts[0]
    separator = r'\",\"'
    names = reads[1].split(separator)
    current = "settings_in_use"
    previous = ["StreamPhase", "script_bars_processed", "stream_phase_"]
    assert names == sorted(set(names)) and current in names and not set(previous).intersection(names), (
        f"NOT COMPARED: expected sorted unique host reads with {current}, without {previous}, got {names}"
    )
    names.remove(current)
    return cpp[:reads.start(1)] + separator.join(sorted(names + previous)) + cpp[reads.end(1):]


def legacy_tickerid_cpp(cpp: str) -> str:
    """The pre-ticker-helper snapshots also predate the host settings check."""
    if "    void _pf_set_input_checked(" in cpp:
        cpp = legacy_settings_cpp(cpp)
    cpp = re.sub(r"^" + re.escape(_CURRENT_TICKERID) + "$", _OLD_TICKERID, cpp, flags=re.M)
    return re.sub(r"^#include <regex>\n(?=" + re.escape(_UNITS_START) + "$)", "", cpp, flags=re.M)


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
    storage = re.findall(rf"^    ::{kind}::State {sites}\[([1-9]\d*)\]\{{\}};\n", cpp, re.M)
    assert len(storage) == 1
    size = storage[0]
    assert all(m.group("type", "sites") == (kind, sites) and int(m["index"]) < int(size)
               for m in instances)
    member = f"    ::{kind}::State {sites}[{size}]{{}};\n"
    reset = f"        std::fill_n(this->{sites}, {size}, ::{kind}::State{{}});\n"
    assert cpp.count(reset) == 1
    cpp = cpp.replace(member, "", 1).replace(reset, "", 1)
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
    cpp = cpp.replace(RUN_STOP_SHIMS_CPP + '\n', '')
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
    cpp = without_timezone_stop_macros(cpp)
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
