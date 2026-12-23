"""User types must compile beside types from the paired engine headers."""

import json
import shutil
import subprocess

import pytest

from pineforge_codegen import transpile_full
from pineforge_codegen.errors import CompileError
from pineforge_codegen.lexer import KEYWORDS
from tests import _compile as compile_env
from tests._compile import compile_cpp, run_emitted_tu
from tests._series_sma_oracle import column, per_bar_driver, per_bar_rows


_REPRO = """//@version=6
strategy("AAA:XXX", overlay = true, initial_capital = 8192)
fast = ta.ema(close, 3)
slow = ta.ema(close, 7)
type {type_name}
    float entry = na
    int bar = na
var {type_name} last = {type_name}.new()
if ta.crossover(fast, slow)
    last := {type_name}.new(close, bar_index)
if ta.crossover(fast, slow)
    strategy.entry("Long", strategy.long, qty = 2)
if ta.crossunder(fast, slow)
    strategy.close("Long")
"""


@pytest.mark.parametrize("type_name", ["Trade", "TradeInfo"])
def test_trade_type_compiles(type_name):
    cpp = transpile_full(_REPRO.format(type_name=type_name))["cpp"]
    compile_cpp(cpp, label=type_name)


@pytest.mark.parametrize("name", ["log", "math", "runtime", "str", "syminfo", "ta"])
def test_type_named_like_a_namespace_keeps_its_constructor(name):
    # expectation corrected: the text .create(_PFUdtRecord_log{.v = 5.0}) -> the object's value,
    # because a type that is named like a namespace has a C++ name of its own now, as beside
    # its namespace in tests/test_types_named_like_namespaces.py.
    cpp = transpile_full(f"""//@version=6
strategy("User type")
type {name}
    float v
made = switch bar_index
    0 => {name}.new(5.0)
    => {name}.new(7.0)
seen = made.v
""")["cpp"]
    output = run_emitted_tu(cpp, per_bar_driver(("seen",), closes=(1, 2)), opt="-O0")
    assert column(per_bar_rows(output, 1, 2)) == [5, 7]


_TRADE_REPORT = r"""
#include <iostream>
int main() {
    std::vector<Bar> bars;
    for (int i = 0; i < 72; ++i) {
        double price = 41.0 + 8.0 * ((i / 9 + 1) % 2);
        bars.push_back(Bar{price, price + 0.5, price - 0.5, price, 4.0,
                           (i + 1) * int64_t{60000}});
    }
    ReportC report{};
    void* handle = strategy_create(nullptr);
    if (!handle) return 1;
    if (!static_cast<GeneratedStrategy*>(handle)->set_syminfo_string("tickerid", "AAA:XXX"))
        return 2;
    run_backtest_full(handle, bars.data(), static_cast<int>(bars.size()), "1", "1", 0, 4,
                      static_cast<int>(MagnifierDistribution::ENDPOINTS), &report);
    const char* error = strategy_get_last_error(handle);
    if (error && *error) {
        std::cerr << error << '\n';
        return 3;
    }
    std::cout << std::hexfloat;
    for (int i = 0; i < report.trades_len; ++i) {
        const auto& trade = report.trades[i];
        std::cout << trade.is_long << ' ' << trade.entry_bar_index << ' '
                  << trade.exit_bar_index << ' ' << trade.entry_price << ' '
                  << trade.exit_price << '\n';
    }
    report_free(&report);
    strategy_free(handle);
}
"""


def test_trade_type_and_control_make_the_same_trades():
    def run(type_name):
        cpp = transpile_full(_REPRO.format(type_name=type_name))["cpp"]
        return run_emitted_tu(cpp, _TRADE_REPORT, opt="-O0", label=type_name).splitlines()

    control, actual = run("TradeInfo"), run("Trade")
    assert len(actual) == len(control) and control, (
        f"NOT COMPARED: closed trade counts: Trade={len(actual)}, TradeInfo={len(control)}"
    )
    assert actual == control


_USES = """//@version=6
strategy("Object uses", overlay = true)
type Trade
    float price
    line marker
type Quote
    Trade trade
method amend(Trade self, float price) =>
    self.price := price
    self
relay(Trade value) => value
var Trade current = Trade.new(close, na)
var Quote quote = Quote.new(current)
var array<Trade> records = array.new<Trade>()
var matrix<Trade> grid = matrix.new<Trade>(1, 1)
var map<string, Trade> lookup = map.new<string, Trade>()
current := relay(current.amend(close))
quote.trade := current
records.push(quote.trade)
view = records.slice(0, 1)
grid.set(0, 0, view.get(0))
lookup.put("last", grid.get(0, 0))
Trade latest = lookup.get("last")
if bar_index > 0 and not na(current[1])
    latest.price := (current[1]).price
current.marker := line.new(bar_index, low, bar_index + 1, high)
plot(latest.price + line.all.size())
"""


def test_engine_named_type_compiles_in_all_storage_and_callable_uses():
    compile_cpp(transpile_full(_USES)["cpp"], label="object uses")


_TYPE_DECLS = {
    "CXXRecordDecl", "RecordDecl", "ClassTemplateDecl", "EnumDecl",
    "TypeAliasDecl", "TypeAliasTemplateDecl", "TypedefDecl",
}


def _engine_type_names(preamble, tmp_path):
    """Read declarations the compiler sees, including transitive includes."""
    compile_env.skip_if_no_compile_env()
    clang = shutil.which("clang++")
    assert clang is not None, "NOT COMPARED: clang++ is required to read engine types"
    probe = tmp_path / "headers.cpp"
    probe.write_text(preamble, encoding="utf-8")
    result = subprocess.run(
        [clang, "-std=c++17", "-fsyntax-only",
         *compile_env._include_flags(isolate_headers=False),
         "-Xclang", "-ast-dump=json", "-Xclang", "-ast-dump-filter=pineforge",
         str(probe)],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr

    def visible_types(namespace):
        for decl in namespace.get("inner", ()):
            kind = decl.get("kind")
            if kind == "NamespaceDecl" and (decl.get("isInline") or not decl.get("name")):
                yield from visible_types(decl)
            else:
                # A using declaration may re-export a type from a nested scope.
                target = decl.get("target", {}) if kind == "UsingShadowDecl" else decl
                if target.get("kind") in _TYPE_DECLS and target.get("name"):
                    yield target["name"]

    decoder = json.JSONDecoder()
    names = set()
    output = result.stdout
    pos = 0
    while (start := output.find("{", pos)) != -1:
        node, pos = decoder.raw_decode(output, start)
        if node.get("kind") == "NamespaceDecl" and node.get("name") == "pineforge":
            names.update(visible_types(node))
    # A keyword is not a Pine identifier and can't name a user type.
    return sorted(name for name in names if name.isascii() and name.isidentifier()
                  and name not in KEYWORDS)


def test_each_visible_engine_type_can_also_name_a_user_type(tmp_path):
    # Reuse the same public headers in the inventory and every compile below,
    # including the optional collection and drawing headers used by _USES.
    preamble = transpile_full(_USES)["cpp"].split("using namespace pineforge;", 1)[0]
    names = _engine_type_names(preamble, tmp_path)
    assert "Trade" in names, f"NOT COMPARED: Trade absent from engine types: {names}"
    failures = []
    for name in names:
        pine = f"""//@version=6
strategy("User type")
type {name}
    float value
var sample = {name}.new(close)
plot(sample.value)
"""
        try:
            cpp = transpile_full(pine)["cpp"]
            compile_cpp(preamble + cpp, label=name)
        except (AssertionError, CompileError) as error:
            # Keep each failed name and its diagnostic even when several collide.
            failures.append(f"{name}: {error}")
    assert not failures, "\n\n".join(failures)
