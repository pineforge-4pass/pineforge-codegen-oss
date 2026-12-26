"""The opt-in settings ABI validates before mutating real generated strategies."""
import json
import os
import re
from pathlib import Path

import pytest

from pineforge_codegen import transpile
from tests._compile import compile_cpp, run_emitted_tu
from tests._legacy_cpp import with_checksum_helpers, without_max_unfilled_orders
from tests._numeric_expected import integer_store


SOURCE = '''//@version=6
strategy("checked settings", initial_capital=10000, default_qty_value=1)
enum Side
    neutral
    long
    short
const int FLOOR = 1
length = input.int(3, "Length", minval=FLOOR, maxval=50, step=2)
threshold = input.float(2.5, "Threshold", minval=0, maxval=10, step=0.25)
enabled = input.bool(true, "Enabled")
mode = input.string("fast", "Mode", options=["fast", "slow"])
side = input.enum(Side.long, "Side", options=[Side.long, Side.short])
choice = input.int(3, "Choice", options=[3, 5, 7])
stamp = input.time(1577836800000, "Stamp")
shade = input.color(#ff0000, "Shade")
if enabled and bar_index % length == 0
    strategy.entry("entry", strategy.long, qty=threshold)
'''


def test_metadata_and_exception_wrappers_are_emitted():
    cpp = transpile(SOURCE)
    for symbol in ("strategy_settings_api_version", "strategy_create_checked",
                   "strategy_set_input_checked", "strategy_set_override_checked",
                   "strategy_get_effective_settings", "run_backtest_full_checked"):
        assert symbol in cpp
    assert '#include <pineforge/checked_settings.hpp>' in cpp
    assert '{"Length", "int"' in cpp
    assert '{"Mode", "string"' in cpp and '{std::string("fast"), std::string("slow")}' in cpp
    assert '{"Side.long", "Side.short"}' in cpp
    assert cpp.count('catch (...)') >= 7
    for entrypoint in ("run_backtest", "run_backtest_full", "strategy_set_input",
                       "strategy_set_override", "strategy_set_magnifier_volume_weighted"):
        # Non-parse setter failures omit the optional reason, retaining their text.
        error = "_pf_error.what()" if entrypoint.startswith("strategy_set_") else "_pf_error"
        if entrypoint.startswith("strategy_set_"):
            recorder = '_PF_SETTING_FAILURE(static_cast<GeneratedStrategy*>(s), '
            reason = ', nullptr'
        else:
            recorder = '_pf_record_failure('
            reason = ''
        assert f'{recorder}"{entrypoint}", {error}{reason})' in cpp
        assert f'{recorder}"{entrypoint}", "unknown C++ exception"{reason})' in cpp
    assert 'bool _pf_setting_failed_ = false;' in cpp
    assert 'std::string _pf_setting_failure_;' in cpp
    # A converter release works with one engine release only (CLAUDE.md, invariant 1):
    # one kind of failure and one place that makes the strategy.
    assert 'throw _pf_latched_setting_error(' in cpp
    assert '        _pf_require_settings_ok();\n        _pf_script_state_checkpoint_.reset();' in cpp
    assert 'unknown input key' in cpp and 'unknown override key' in cpp
    assert '*out = new GeneratedStrategy();' in cpp


def test_unfilled_order_limit_reaches_the_setter_descriptor_and_receipt():
    cpp = transpile(SOURCE)
    assert 'else if (key == "max_unfilled_orders")' in cpp
    assert "overrides.max_unfilled_orders = std::stoll(value);" in cpp
    assert 'value.empty() || value.find_first_not_of("0123456789") != std::string::npos' in cpp
    assert 'throw std::invalid_argument("max_unfilled_orders must be a nonnegative integer");' in cpp
    assert (
        '{"max_unfilled_orders", "int", std::to_string(_pf_defaults.max_unfilled_orders), '
        '{}, 0.0, _pf_nan, _pf_nan, 64},'
    ) in cpp
    assert (
        "        _pf_document += ',';\n"
        "        _pf_document += ::pineforge::checked_settings::describe(_pf_overrides[10], "
        "std::to_string((override_.max_unfilled_orders < 0 ? "
        "config_.max_unfilled_orders : override_.max_unfilled_orders)));\n"
    ) in cpp
    assert "max_unfilled_orders" not in without_max_unfilled_orders(cpp)


def test_fill_limit_reaches_the_setter_descriptor_and_receipt():
    cpp = transpile(SOURCE)
    assert (
        '        } else if (key == "backtest_fill_limits_assumption") {\n'
        "            overrides.backtest_fill_limits_assumption = std::stoi(value);\n"
    ) in cpp
    assert (
        '{"backtest_fill_limits_assumption", "int", ::pineforge::checked_settings::number('
        "_pf_defaults.backtest_fill_limits_assumption), {}, 0.0},"
    ) in cpp
    assert (
        "        _pf_document += ',';\n"
        "        _pf_document += ::pineforge::checked_settings::describe(_pf_overrides[11], "
        "::pineforge::checked_settings::number((override_.backtest_fill_limits_assumption < 0 ? "
        "config_.backtest_fill_limits_assumption : "
        "override_.backtest_fill_limits_assumption)));\n"
    ) in cpp


def test_receipt_reads_the_fill_limit_that_a_run_is_given():
    source = '//@version=6\nstrategy("Fill limits", backtest_fill_limits_assumption = 3)\n'
    driver = r'''
#include <cassert>
#include <iostream>
#include <vector>
int main() {
    void* strategy = strategy_create(nullptr);
    const char* key = "backtest_fill_limits_assumption";
    char error[256]{};
    auto print_receipt = [&] {
        size_t required = 0;
        assert(strategy_get_effective_settings(strategy, nullptr, 0, &required, error, sizeof(error)) == PF_SETTINGS_BUFFER_TOO_SMALL);
        std::vector<char> receipt(required);
        assert(strategy_get_effective_settings(strategy, receipt.data(), receipt.size(), &required, error, sizeof(error)) == PF_SETTINGS_OK);
        std::cout << receipt.data() << "\n";
    };
    print_receipt();
    strategy_set_override(strategy, key, "4");
    print_receipt();
    assert(strategy_set_override_checked(strategy, key, "-1", error, sizeof(error)) == PF_SETTINGS_INVALID_ARGUMENT);
    assert(strategy_set_override_checked(strategy, key, "2x", error, sizeof(error)) == PF_SETTINGS_INVALID_ARGUMENT);
    print_receipt();
    assert(strategy_set_override_checked(strategy, key, "0", error, sizeof(error)) == PF_SETTINGS_OK);
    print_receipt();
    strategy_free(strategy);
}
'''
    receipts = run_emitted_tu(transpile(source), driver, opt="-O0", label="fill limit of a run")
    limits = [next(entry for entry in json.loads(receipt)["overrides"]
                   if entry["name"] == "backtest_fill_limits_assumption")
              for receipt in receipts.splitlines()]
    # As declared, as set, unchanged by the two refused values, and none at all.
    assert [(limit["default"], limit["effective_value"]) for limit in limits] == [
        ("3", "3"), ("3", "4"), ("3", "4"), ("3", "0"),
    ]


def test_without_the_unfilled_order_limit_the_generated_strategy_is_unchanged(tmp_path):
    from tests._e2e import reference_codegen, transpile_json

    # This script has no requests, so the later lookup changes emit no code for it.
    revision = "0b08e8a61ac9a07c16b2e45ab97f60d483a70a5a"
    reference = reference_codegen(revision)
    if reference is None:
        pytest.skip(f"{revision} is not in this checkout's history")
    pine = tmp_path / "strategy.pine"
    pine.write_text(SOURCE, encoding="utf-8")
    before = transpile_json(pine, root=reference)
    assert before["ok"], before["diagnostics"]
    cpp = transpile(SOURCE)
    # This revision has the symbol helpers that the stored checksums are of.
    assert with_checksum_helpers(without_max_unfilled_orders(cpp)) == before["cpp"]


@pytest.mark.parametrize("optimization", ["-O0", "-O2"])
def test_checked_values_and_receipt_at_runtime(optimization):
    driver = r'''
#include <cassert>
#include <iostream>
#include <vector>
int main() {
    void* strategy = nullptr;
    char error[256]{};
    assert(strategy_create_checked(nullptr, &strategy, error, sizeof(error)) == PF_SETTINGS_OK);
    for (const auto& invalid : std::vector<std::pair<const char*, const char*>>{
            {"Lenght", "3"}, {"Length", "3x"}, {"Length", "0"},
            {"Enabled", "yes"}, {"Threshold", "NaN"}, {"Threshold", "Inf"},
            {"Mode", "typo"}, {"Side", "Side.neutral"}, {"Side", "3"},
            {"Choice", "4"}, {"Length", "5.5"}, {"Length", "5.0000000000000001"},
            {"Length", "2147483648.0"}, {"Length", "NaN"}, {"Length", "Inf"}}) {
        assert(strategy_set_input_checked(strategy, invalid.first, invalid.second,
                                          error, sizeof(error)) == PF_SETTINGS_INVALID_ARGUMENT);
        assert(error[0]);
    }
    assert(strategy_set_input_checked(strategy, "Length", "5.0", error, sizeof(error)) == PF_SETTINGS_OK);
    assert(strategy_set_input_checked(strategy, "Length", "5e0", error, sizeof(error)) == PF_SETTINGS_OK);
    assert(strategy_set_input_checked(strategy, "Side", "short", error, sizeof(error)) == PF_SETTINGS_INVALID_ARGUMENT);
    assert(std::string(error) == "invalid enum option");
    assert(strategy_set_input_checked(strategy, "Enabled", "0", error, sizeof(error)) == PF_SETTINGS_OK);
    assert(strategy_set_input_checked(strategy, "Side", "Side.short", error, sizeof(error)) == PF_SETTINGS_OK);
    assert(strategy_set_input_checked(strategy, "Stamp", "1700000000000", error, sizeof(error)) == PF_SETTINGS_OK);
    assert(strategy_set_override_checked(strategy, "default_qty_type", "typo", error, sizeof(error)) == PF_SETTINGS_INVALID_ARGUMENT);
    assert(strategy_set_override_checked(strategy, "slippage", "2x", error, sizeof(error)) == PF_SETTINGS_INVALID_ARGUMENT);
    assert(strategy_set_override_checked(strategy, "process_orders_on_close", "yes", error, sizeof(error)) == PF_SETTINGS_INVALID_ARGUMENT);
    assert(strategy_set_override_checked(strategy, "default_qty_type", "strategy.cash", error, sizeof(error)) == PF_SETTINGS_OK);
    assert(strategy_set_override_checked(strategy, "default_qty_value", "200", error, sizeof(error)) == PF_SETTINGS_OK);
    size_t required = 0;
    assert(strategy_get_effective_settings(strategy, nullptr, 0, &required, error, sizeof(error)) == PF_SETTINGS_BUFFER_TOO_SMALL);
    std::vector<char> receipt(required);
    assert(strategy_get_effective_settings(strategy, receipt.data(), receipt.size(), &required, error, sizeof(error)) == PF_SETTINGS_OK);
    std::cout << receipt.data();
    strategy_free(strategy);
}
'''
    receipt = json.loads(run_emitted_tu(transpile(SOURCE), driver, opt=optimization,
                                       label="checked settings"))
    inputs = {entry["name"]: entry for entry in receipt["inputs"]}
    assert inputs["Length"]["min"] == 1
    assert inputs["Length"]["max"] == 50
    assert inputs["Length"]["step"] == 2
    assert inputs["Length"]["effective_value"] == "5"
    assert inputs["Length"]["kind"] == "int"
    assert inputs["Enabled"]["effective_value"] == "false"
    assert inputs["Side"]["options"] == ["Side.long", "Side.short"]
    assert inputs["Side"]["effective_value"] == "2"
    assert inputs["Choice"]["options"] == ["3", "5", "7"]
    assert inputs["Stamp"]["effective_value"] == "1700000000000"
    assert inputs["Shade"]["default"] == "4294901760"
    assert inputs["Shade"]["effective_value"] == "4294901760"
    assert inputs["Shade"]["type"] == "int" and inputs["Shade"]["kind"] == "string"
    overridden = {entry["name"]: entry for entry in receipt["overrides"]}["default_qty_value"]
    assert overridden["default"] == "1" and overridden["effective_value"] == "200"
    assert {entry["name"]: entry for entry in receipt["overrides"]}["default_qty_type"]["effective_value"] == "cash"


def test_checked_settings_reopen_between_runs_but_not_during_a_stream():
    source = '''//@version=6
strategy("Reusable settings")
amount = input.int(1, "Amount")
'''
    driver = r'''
#include <cassert>
int main() {
    auto* strategy = static_cast<GeneratedStrategy*>(strategy_create(nullptr));
    assert(strategy);
    char error[256]{};
    Bar bars[]{{100, 101, 99, 100, 1000, 1577836800000LL}};
    auto apply = [&](const char* value, int expected) {
        assert(strategy_set_input_checked(strategy, "Amount", value, error, sizeof(error)) == expected);
        assert(strategy_set_override_checked(strategy, "default_qty_value", value, error, sizeof(error)) == expected);
    };
    strategy->run(bars, 1);
    assert(strategy->last_error().empty() && strategy->script_bars_processed() == 1);
    apply("2", PF_SETTINGS_OK);
    strategy->run(bars, 1);
    assert(strategy->last_error().empty() && strategy->amount == 2);
    assert(strategy->stream_begin(bars, 1, "1", "1"));
    apply("3", PF_SETTINGS_UNSUPPORTED);
    assert(strategy->stream_end());
    apply("4", PF_SETTINGS_OK);
    strategy_free(strategy);
}
'''
    run_emitted_tu(transpile(source), driver, opt="-O0", label="settings between runs")


def test_checked_settings_are_frozen_before_the_first_bar_of_a_run():
    driver = r'''
#include <cassert>
struct Probe : GeneratedStrategy {
    int code = PF_SETTINGS_OK;
    char error[256]{};
    // The run has begun here, and no bar has been calculated yet.
    void prepare_script_run(const Bar* bars, int n, bool allow) override {
        GeneratedStrategy::prepare_script_run(bars, n, allow);
        code = strategy_set_override_checked(static_cast<GeneratedStrategy*>(this),
                                             "default_qty_value", "2", error, sizeof(error));
    }
};
int main() {
    Probe strategy;
    Bar bars[]{{100, 101, 99, 100, 1000, 1577836800000LL}};
    strategy.run(bars, 1);
    assert(strategy.code == PF_SETTINGS_UNSUPPORTED);
    assert(std::string(strategy.error) == "settings are frozen during execution");
}
'''
    run_emitted_tu(transpile('//@version=6\nstrategy("Setting before the first bar")\n'),
                   driver, opt="-O0", label="setting before the first bar")


def test_duplicate_input_titles_have_independent_checked_keys():
    source = '''//@version=6
strategy("duplicate settings")
first = input.int(3, "Shared")
second = input.int(7, "Shared")
'''
    driver = r'''
#include <cassert>
int main() {
    void* strategy = strategy_create(nullptr);
    char error[128]{};
    assert(strategy_set_input_checked(strategy, "Shared", "9", error, sizeof(error)) == PF_SETTINGS_OK);
    assert(strategy_set_input_checked(strategy, "Shared#2", "11", error, sizeof(error)) == PF_SETTINGS_OK);
    assert(strategy_set_input_checked(strategy, "Shared#3", "13", error, sizeof(error)) == PF_SETTINGS_INVALID_ARGUMENT);
    assert(std::string(error) == "unknown input key");
    strategy_set_input(strategy, "Shared", "9");
    Bar bars[]{{100, 101, 99, 100, 1000, 1577836800000LL}};
    ReportC report{};
    run_backtest(strategy, bars, 1, &report);
    assert(static_cast<GeneratedStrategy*>(strategy)->first == 9);
    assert(static_cast<GeneratedStrategy*>(strategy)->second == 11);
    report_free(&report);
    strategy_free(strategy);
}
'''
    run_emitted_tu(transpile(source), driver, opt="-O0", label="independent checked inputs")


def test_enum_options_supply_type_for_nonliteral_default():
    source = SOURCE.replace('side = input.enum(Side.long,',
                            'defaultSide = Side.long\nside = input.enum(defaultSide,')
    driver = r'''
#include <cassert>
#include <iostream>
#include <vector>
int main() {
    void* strategy = strategy_create(nullptr);
    char error[256]{};
    size_t required = 0;
    assert(strategy_get_effective_settings(strategy, nullptr, 0, &required, error, sizeof(error)) == PF_SETTINGS_BUFFER_TOO_SMALL);
    std::vector<char> receipt(required);
    assert(strategy_get_effective_settings(strategy, receipt.data(), receipt.size(), &required, error, sizeof(error)) == PF_SETTINGS_OK);
    const std::string before = receipt.data();
    Bar bars[]{{100, 101, 99, 100, 1000, 1577836800000LL}};
    ReportC report{};
    run_backtest(strategy, bars, 1, &report);
    report_free(&report);
    assert(static_cast<GeneratedStrategy*>(strategy)->side == Side__long_);
    assert(strategy_get_effective_settings(strategy, receipt.data(), receipt.size(), &required, error, sizeof(error)) == PF_SETTINGS_OK);
    assert(before == receipt.data());
    std::cout << receipt.data();
    strategy_free(strategy);
}
'''
    receipt = json.loads(run_emitted_tu(transpile(source), driver, opt="-O0", label="enum option inference"))
    setting = {entry["name"]: entry for entry in receipt["inputs"]}["Side"]
    assert setting["supported"] is True
    assert setting["options"] == ["Side.long", "Side.short"]
    assert setting["option_values"] == ["1", "2"]
    assert setting["default"] == setting["effective_value"] == "1"


def test_the_receipt_names_the_end_of_a_list_only_when_it_is_not_the_default():
    driver = r'''
#include <cassert>
#include <iostream>
#include <vector>
void set_ends(const int64_t* array, const int64_t* matrix, const int64_t* map) {
    char error[256]{};
    assert(pf_array_elements_limit_set_checked(array, error, sizeof(error)) == PF_SETTINGS_OK);
    assert(pf_matrix_elements_limit_set_checked(matrix, error, sizeof(error)) == PF_SETTINGS_OK);
    assert(pf_map_pairs_limit_set_checked(map, error, sizeof(error)) == PF_SETTINGS_OK);
}
void print_receipt(const int64_t* array, const int64_t* matrix, const int64_t* map) {
    set_ends(array, matrix, map);
    void* strategy = strategy_create(nullptr);
    set_ends(nullptr, nullptr, nullptr);
    char error[256]{};
    size_t required = 0;
    assert(strategy_get_effective_settings(strategy, nullptr, 0, &required, error, sizeof(error)) == PF_SETTINGS_BUFFER_TOO_SMALL);
    std::vector<char> receipt(required);
    assert(strategy_get_effective_settings(strategy, receipt.data(), receipt.size(), &required, error, sizeof(error)) == PF_SETTINGS_OK);
    std::cout << receipt.data() << '\n';
    strategy_free(strategy);
}
int main() {
    const int64_t none = 0, elements = 100000, pairs = 50000, other = 60000;
    print_receipt(nullptr, nullptr, nullptr);
    print_receipt(&elements, &elements, &pairs);
    print_receipt(&other, &none, &pairs);
    print_receipt(nullptr, nullptr, &none);
}
'''
    without, usual, two, one = run_emitted_tu(
        transpile(SOURCE), driver, opt="-O0", label="ends of lists").splitlines()
    assert usual == without
    settings = json.loads(without)
    assert "list_limits" not in settings
    assert json.loads(two) == {
        **settings, "list_limits": {"array_elements": 60000, "matrix_elements": 0}}
    assert json.loads(one) == {**settings, "list_limits": {"map_pairs": 0}}


SETTINGS_MEMBER_NAMES = (
    "StreamPhase", "config_", "inputs_", "last_error", "last_error_", "override_",
    "script_bars_processed", "settings_in_use", "stream_phase_", "_pf_record_failure",
    "_pf_record_setting_failure", "_pf_require_settings_ok",
    "_pf_setting_failed_", "_pf_setting_failure_",
    "_pf_refuse_failed_setting", "_pf_settings_declared_config", "_pf_settings_inputs",
    "_pf_settings_overrides", "_pf_set_input_checked", "_pf_set_override_checked",
    "_pf_apply_override", "_pf_settings_receipt",
    "_pf_close_entries_rule_word", "_pf_default_qty_type_word", "_pf_commission_type_word",
    "LatchedSettingsFailure", "Error", "Setting", "require", "copy_error", "boundary",
    "number", "integer", "real", "quote", "validate", "describe", "receipt", "checked_settings",
    "array_elements_limit", "list_limits_receipt",
)


@pytest.mark.parametrize("optimization", ["-O0", "-O2"])
def test_setting_names_do_not_shadow_settings_scaffold(optimization):
    source = '\n'.join([
        '//@version=6', 'strategy("setting member names")',
        *(f'{name} = input.int(3, "{name}")' for name in SETTINGS_MEMBER_NAMES),
    ])
    names = ', '.join(json.dumps(name) for name in SETTINGS_MEMBER_NAMES)
    driver = r'''
#include <cassert>
#include <iostream>
#include <vector>
int main() {
    void* strategy = nullptr;
    char error[256]{};
    assert(strategy_create_checked(nullptr, &strategy, error, sizeof(error)) == PF_SETTINGS_OK);
    for (const char* name : std::vector<const char*>{NAMES}) {
        assert(strategy_set_input_checked(strategy, name, "5", error, sizeof(error)) == PF_SETTINGS_OK);
    }
    size_t required = 0;
    assert(strategy_get_effective_settings(strategy, nullptr, 0, &required, error, sizeof(error)) == PF_SETTINGS_BUFFER_TOO_SMALL);
    std::vector<char> receipt(required);
    assert(strategy_get_effective_settings(strategy, receipt.data(), receipt.size(), &required, error, sizeof(error)) == PF_SETTINGS_OK);
    std::cout << receipt.data();
    strategy_free(strategy);
}
'''.replace('NAMES', names)
    receipt = json.loads(run_emitted_tu(transpile(source), driver, opt=optimization,
                                       label="setting member names"))
    inputs = {entry["name"]: entry for entry in receipt["inputs"]}
    assert set(inputs) == set(SETTINGS_MEMBER_NAMES)
    assert all(entry["effective_value"] == "5" for entry in inputs.values())


def test_settings_name_reservations_keep_default_corpus_emission_identical(monkeypatch):
    from pineforge_codegen.codegen import helpers

    corpus = os.environ.get("PINEFORGE_ENGINE_CORPUS")
    if not corpus:
        pytest.skip("PINEFORGE_ENGINE_CORPUS is needed for emitted-byte comparison")
    sources = sorted(Path(corpus).glob("*/*/strategy.pine"))
    if not sources:
        pytest.skip("the engine's test corpus is private; PINEFORGE_ENGINE_CORPUS holds none: "
                    f"{corpus}")
    assert len(sources) >= 300
    current_reserved = helpers.CPP_RESERVED
    previous_reserved = current_reserved - set(SETTINGS_MEMBER_NAMES)
    for path in sources:
        source = path.read_text(encoding="utf-8")
        current = transpile(source, filename=str(path))
        with monkeypatch.context() as context:
            context.setattr(helpers, "CPP_RESERVED", previous_reserved)
            previous = transpile(source, filename=str(path))
        assert current == previous, str(path)


SETTINGS_HELPER_NAMES = (
    "LatchedSettingsFailure", "Error", "Setting", "require", "copy_error", "boundary",
    "number", "integer", "real", "quote", "validate", "describe", "receipt", "checked_settings",
)


@pytest.mark.parametrize("shape", ["variable", "function", "udt", "enum"])
def test_settings_helpers_are_not_shadowed_by_script_declarations(shape):
    declarations = []
    for name in SETTINGS_HELPER_NAMES:
        if shape == "variable":
            declarations.append(f"{name} = 1")
        elif shape == "function":
            declarations.append(f"{name}(value) => value + 1")
        elif shape == "udt":
            declarations.append(f"type {name}\n    int value")
        else:
            declarations.append(f"enum {name}\n    first\n    second")
    source = '\n'.join(['//@version=6', 'strategy("helper declarations")',
                        *declarations, 'length = input.int(3, "Length")'])
    compile_cpp(transpile(source), label=f"settings helpers as {shape}")


def test_settings_namespace_names_are_root_qualified():
    cpp = transpile(SOURCE)
    assert "using namespace pineforge::checked_settings" not in cpp
    assert "pineforge::checked_settings::" in cpp
    assert re.search(r"(?<!:)\bpineforge::checked_settings::", cpp) is None
    members = cpp.split("_pf_settings_declared_config() {", 1)[1].split(
        'return _pf_document + "]}";', 1)[0]
    exports = cpp.split("uint32_t strategy_settings_api_version(void)", 1)[1].split(
        "int strategy_reads_trade_history(void)", 1)[0]
    for line in (members + exports).splitlines():
        for name in SETTINGS_HELPER_NAMES:
            assert re.search(rf"(?<![\w:]){name}\s*(?:\(|\{{|\*)", line) is None, line


@pytest.mark.parametrize("options,supported", [
    ("Side.long, alternate", True), ("Side.long, Other.short", False),
])
def test_enum_options_require_immutable_members_of_one_enum(options, supported):
    source = SOURCE.replace('const int FLOOR = 1',
                            'enum Other\n    short\nalternate = Side.short\nconst int FLOOR = 1')
    source = source.replace('options=[Side.long, Side.short]', f'options=[{options}]')
    cpp = transpile(source)
    row = next(line for line in cpp.splitlines() if '{"Side", "enum"' in line)
    assert f', {str(supported).lower()},' in row
    if supported:
        assert '{"Side.long", "Side.short"}' in row
        assert '{"1", "2"}' in row


def test_unresolved_enum_default_does_not_read_script_member_in_receipt():
    source = SOURCE.replace('side = input.enum(Side.long,',
                            'var defaultSide = Side.long\nside = input.enum(defaultSide,')
    cpp = transpile(source)
    metadata = cpp.split('std::vector<::pineforge::checked_settings::Setting> _pf_settings_inputs()', 1)[1]
    metadata = metadata.split('std::vector<::pineforge::checked_settings::Setting> _pf_settings_overrides()', 1)[0]
    assert 'defaultSide' not in metadata
    assert '"Side", "enum", std::string("na")' in metadata
    assert ', false,' in metadata
    receipt = cpp.split('std::string _pf_settings_receipt()', 1)[1].split('return _pf_document', 1)[0]
    assert 'defaultSide' not in receipt
    # expectation corrected: the member defaultSide -> Side.long, which its line gives it, because
    # the inputs are read ahead of the script's lines, where the member is still na
    # (docs/reference/support-contracts.md). The same script without var has Side.long, too
    # (test_enum_options_supply_type_for_nonliteral_default).
    assert f'get_input_int("Side", {integer_store("(Side__long_)")})' in cpp


def test_both_override_setters_read_a_key_and_its_value_in_one_place():
    cpp = transpile(SOURCE)
    checked = cpp.split("    void _pf_set_override_checked(", 1)[1].split("\n    }\n", 1)[0]
    older = cpp.split("    void strategy_set_override(void* s,", 1)[1].split("\n    }\n", 1)[0]
    for setter in (checked, older):
        assert setter.count("_pf_apply_override(") == 1
        assert "set_strategy_override(" not in setter


# A key that no override has, and values that their keys don't take.
REFUSED_OVERRIDES = (
    ("margin_long", "50"), ("default_qty_type", "percentage"), ("commission_type", "per_order"),
    ("close_entries_rule", "LIFO"), ("process_orders_on_close", "yes"),
    ("calc_on_order_fills", "True"), ("pyramiding", "3x"), ("slippage", "-1"),
)


def test_the_older_override_setter_names_what_it_does_not_know():
    """A wrong key or value stops the run with the words of the checked setter."""
    pairs = ", ".join(f'{{"{key}", "{value}"}}' for key, value in REFUSED_OVERRIDES)
    driver = r'''
#include <cassert>
#include <vector>
int main() {
    Bar bars[]{{100, 101, 99, 100, 1000, 1577836800000LL}};
    for (const auto& refused : std::vector<std::pair<const char*, const char*>>{PAIRS}) {
        void* strategy = strategy_create(nullptr);
        char error[256]{};
        assert(strategy_set_override_checked(strategy, refused.first, refused.second,
                                             error, sizeof(error)) == PF_SETTINGS_INVALID_ARGUMENT);
        strategy_set_override(strategy, refused.first, refused.second);
        assert(error[0]);
        assert(strategy_get_last_error(strategy) == std::string("strategy_set_override: ") + error);
        ReportC report{};
        report.total_trades = 99;
        run_backtest(strategy, bars, 1, &report);
        assert(report.total_trades == 0 && strategy_last_run_status(strategy) == 1);
        strategy_free(strategy);
    }
}
'''.replace("PAIRS", pairs)
    run_emitted_tu(transpile(SOURCE), driver, opt="-O0", label="refused overrides")


def test_an_override_given_during_a_run_counts_for_the_next_run():
    """The older setter may be called while a stream is open; the checked one refuses then."""
    driver = r'''
#include <cassert>
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bars[]{{100, 101, 99, 100, 1000, 1577836800000LL}};
    assert(strategy.stream_begin(bars, 1, "1", "1"));
    strategy_set_override(&strategy, "default_qty_value", "7");
    assert(strategy.last_error().empty());
    std::cout << strategy._pf_settings_receipt() << '\n';
    assert(strategy.stream_end() && strategy.stream_begin(bars, 1, "1", "1"));
    std::cout << strategy._pf_settings_receipt() << '\n';
    assert(strategy.stream_end());
}
'''
    this_run, next_run = run_emitted_tu(transpile(SOURCE), driver, opt="-O0",
                                        label="override during a run").splitlines()
    for receipt, quantity in ((this_run, "1"), (next_run, "7")):
        overrides = {entry["name"]: entry["effective_value"]
                     for entry in json.loads(receipt)["overrides"]}
        assert overrides["default_qty_value"] == quantity


def test_a_refused_setting_shows_in_the_run_status_at_once():
    """1 also means a refused setter: ``strategy_last_run_status`` in the engine's pineforge.h."""
    driver = r'''
#include <cassert>
int main() {
    GeneratedStrategy idle, streaming;
    assert(strategy_last_run_status(&idle) == 0);
    strategy_set_override(&idle, "initial_capital", "abc");
    assert(strategy_last_run_status(&idle) == 1);
    // An open stream keeps its status; the text tells of the setter.
    Bar bars[]{{100, 101, 99, 100, 1000, 1577836800000LL}};
    assert(streaming.stream_begin(bars, 1, "1", "1"));
    strategy_set_override(&streaming, "initial_capital", "abc");
    assert(strategy_last_run_status(&streaming) == 0);
    assert(streaming.last_error() == idle.last_error() && !idle.last_error().empty());
}
'''
    run_emitted_tu(transpile(SOURCE), driver, opt="-O0", label="status of a refused setting")


def test_legacy_setter_failure_is_readable_and_prevents_execution():
    driver = r'''
#include <cassert>
int main() {
    auto* strategy = static_cast<GeneratedStrategy*>(strategy_create(nullptr));
    char error[256]{};
    strategy_set_override(strategy, "pyramiding", "abc");
    const auto failure = strategy->last_error();
    assert(failure.find("strategy_set_override:") == 0 && failure.size() > 23);
    ReportC report{};
    report.total_trades = 99;
    run_backtest_full(strategy, nullptr, 0, "", "", 0, 4, 0, &report);
    assert(report.total_trades == 0 && strategy->last_error() == failure);
    assert(run_backtest_full_checked(strategy, nullptr, 0, "", "", 0, 4, 0,
                                     &report, error, sizeof(error)) == PF_SETTINGS_RUN_FAILED);
    assert(std::string(error) == failure);
    strategy_free(strategy);
}
'''
    run_emitted_tu(transpile(SOURCE), driver, opt="-O0", label="legacy exception readback")


@pytest.mark.parametrize("optimization", ["-O0", "-O2"])
def test_legacy_setter_failure_survives_error_clears_and_refuses_stream(optimization):
    driver = r'''
#include <cassert>
int main() {
    auto* strategy = static_cast<GeneratedStrategy*>(strategy_create(nullptr));
    strategy_set_override(strategy, "pyramiding", "abc");
    const std::string failure = strategy_get_last_error(strategy);
    assert(failure.find("strategy_set_override:") == 0 && failure.size() > 23);
    pf_bar_t warmup{100, 101, 99, 100, 1000, 1577836800000LL};
    assert(strategy_stream_begin(strategy, &warmup, 1, "1", "1") == -1);
    assert(std::string(strategy_get_last_error(strategy)).find(failure) != std::string::npos);
    assert(strategy_last_run_status(strategy) == 1);
    strategy_free(strategy);

    strategy = static_cast<GeneratedStrategy*>(strategy_create(nullptr));
    strategy_set_override(strategy, "pyramiding", "abc");
    assert(std::string(strategy_get_last_error(strategy)) == failure);
    assert(strategy_set_aux_security_feed(strategy, nullptr, 0, "1") == 0);
    assert(strategy_set_native_security_feed(strategy, "D", nullptr, 0) == 0);
    assert(std::string(strategy_get_last_error(strategy)).empty());
    strategy_set_override(strategy, "pyramiding", "3");
    strategy_set_override(strategy, "default_qty_value", "abc");
    assert(std::string(strategy_get_last_error(strategy)) == failure);
    ReportC report{};
    report.total_trades = 99;
    run_backtest(strategy, nullptr, 0, &report);
    assert(report.total_trades == 0 && strategy->last_error() == failure);
    assert(strategy_last_run_status(strategy) == 1);
    assert(strategy_set_native_security_feed(strategy, "D", nullptr, 0) == 0);
    assert(std::string(strategy_get_last_error(strategy)).empty());
    report.total_trades = 99;
    run_backtest_full(strategy, nullptr, 0, "", "", 0, 4, 0, &report);
    assert(report.total_trades == 0 && strategy->last_error() == failure);
    assert(strategy_last_run_status(strategy) == 1);
    assert(strategy_set_aux_security_feed(strategy, nullptr, 0, "1") == 0);
    char error[256]{};
    assert(run_backtest_full_checked(strategy, nullptr, 0, "", "", 0, 4, 0,
                                    &report, error, sizeof(error)) == PF_SETTINGS_RUN_FAILED);
    assert(std::string(error) == failure);
    assert(strategy_last_run_status(strategy) == 1);
    assert(strategy_set_input_checked(strategy, "Length", "5", error, sizeof(error)) == PF_SETTINGS_RUN_FAILED);
    assert(std::string(error) == failure);
    assert(strategy_set_override_checked(strategy, "pyramiding", "5", error, sizeof(error)) == PF_SETTINGS_RUN_FAILED);
    assert(std::string(error) == failure);
    size_t required = 99;
    assert(strategy_get_effective_settings(strategy, nullptr, 0, &required, error, sizeof(error)) == PF_SETTINGS_RUN_FAILED);
    assert(required == 0 && std::string(error) == failure);
    assert(strategy_set_aux_security_feed(strategy, nullptr, 0, "1") == 0);
    assert(strategy_stream_begin(strategy, &warmup, 1, "1", "1") == -1);
    assert(std::string(strategy_get_last_error(strategy)) == failure);
    strategy_free(strategy);

    strategy = static_cast<GeneratedStrategy*>(strategy_create(nullptr));
    strategy_set_override(strategy, "pyramiding", "abc");
    assert(strategy_set_aux_security_feed(strategy, nullptr, 0, "1") == 0);
    Bar bars[]{{100, 101, 99, 100, 1000, 1577836800000LL}};
    strategy->run(bars, 1);
    assert(std::string(strategy_get_last_error(strategy)).find(failure) != std::string::npos);
    assert(strategy->script_bars_processed() == 0);
    ReportC retry_report{};
    retry_report.total_trades = 99;
    run_backtest(strategy, bars, 1, &retry_report);
    assert(retry_report.total_trades == 0 && strategy->last_error() == failure);
    strategy_free(strategy);

    strategy = static_cast<GeneratedStrategy*>(strategy_create(nullptr));
    assert(strategy_stream_begin(strategy, &warmup, 1, "1", "1") == 0);
    strategy_free(strategy);
}
'''
    run_emitted_tu(transpile(SOURCE), driver, opt=optimization,
                   label="sticky legacy setter failure in batch and stream")
