"""Loops over closed trades drawn at random, each beside one that makes all its passes.

``script`` writes a strategy with so many pairs of loops. Both loops of a pair have the
same lines. The second one also has a ``break`` that it never reaches, and a loop that
can end early makes every pass on every bar (codegen/loop_passes.py). ``run`` compares
what the two have left behind each calculation: numbers bit by bit, so that a zero with
the other sign counts, and a missing number only with another missing one. It also
counts the loops that went on behind their passes at least once.

Some of the trades close in two pieces: on one bar by two exits, or by a margin call
first and an order of the script later.

``python -m tests._trade_loops 2000`` runs so many loops in each of the four ways in
which a bar is calculated, on all processors, and prints what it found. It needs the
engine that ``tests/_compile.py`` finds.
"""

from __future__ import annotations

import random
import re
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


# How a bar is calculated: once; again at each fill; at four prices; live, at each trade.
WAYS = {
    "history": "",
    "order fills": ", calc_on_order_fills = true",
    "history ticks": ", calc_on_every_history_tick = true",
    "live": ", calc_on_every_tick = true",
}
HEAD = '''//@version=6
strategy("Loops over closed trades", initial_capital = 100000000, pyramiding = 3, margin_long = 100, margin_short = 100, commission_type = strategy.commission.percent, commission_value = 0.1{settings})
level = input.float(1.5, "Level")
wanted = input.string("Long", "Name")
float moving = bar_index % 40 < 20 ? 2.0 : 3.0
int first = bar_index < 60 ? 0 : 1
float now = close
'''
# The short takes nine tenths of the money, so that a jump of the price cuts it.
ORDERS = '''if bar_index % 8 == 0
    strategy.entry("Long", strategy.long, qty = bar_index % 24 == 0 ? 5 : 1 + bar_index % 3, comment = bar_index % 16 == 0 ? "a first one" : "")
if bar_index % 24 == 0
    strategy.exit("Near", "Long", qty_percent = 40, profit = 100)
    strategy.exit("Far", "Long", profit = 200)
if bar_index % 8 == 2
    strategy.close("Long", qty_percent = bar_index % 16 == 2 ? 50 : 100, comment = "out")
if bar_index % 8 == 4
    strategy.entry("Short", strategy.short, qty = 0.9 * strategy.equity / close)
if bar_index % 8 == 6
    strategy.close("Short", comment = "out")
'''
# Each header with the condition around it.
_HEADERS = (
    *[("strategy.closedtrades > 0", "for i = 0 to strategy.closedtrades - 1")] * 5,
    ("", "for i = 0 to strategy.closedtrades - 1"),
    ("strategy.closedtrades > 0", "for i = 1 to strategy.closedtrades"),
    ("strategy.closedtrades > 0", "for i = strategy.closedtrades - 1 to 0"),
    ("strategy.closedtrades > 7", "for i = strategy.closedtrades - 7 to strategy.closedtrades - 1"),
    ("", "for i = 0 to strategy.closedtrades"),
    ("strategy.closedtrades > 2", "for i = 2 to strategy.closedtrades - 1 by 3"),
    ("strategy.closedtrades > 1", "for i = first to strategy.closedtrades - 1"),
    ("", "for i = 0 to 9"),
    ("", "for i = 0 to bar_index % 11"),
    ("strategy.closedtrades > 3", "for i = 0 to strategy.closedtrades - 1 - bar_index % 3"),
    ("", "for i = 5 to -3"),
)
_NUMBERS = ("profit", "profit_percent", "size", "entry_price", "exit_price", "commission",
            "max_runup", "max_drawdown")
_TEXTS = ("entry_id", "exit_id", "entry_comment", "exit_comment")
_FIRST_VALUES = {
    "float": ("0.0", "0.0", "-0.0", "na", "9007199254740992.0", "moving"),
    "int": ("0", "0", "-1", "first"),
    "bool": ("false", "true"),
    "string": ('""', "wanted"),
}
_NEVER = ["if i == 1000000000", "    break"]


def _inside(lines: list[str]) -> list[str]:
    return ["    " + line for line in lines]


class _Body:
    """The lines of one loop. ``@float`` stands for the number that it writes."""

    def __init__(self, draw: random.Random, kinds: tuple[str, ...], rows: tuple[str, ...]) -> None:
        self.draw, self.kinds, self.rows = draw, kinds, rows
        self.locals = 0

    def trade(self, reader: str) -> str:
        return f"strategy.closedtrades.{reader}({self.draw.choice(self.rows)})"

    def number(self, scope, depth: int = 0) -> str:
        if scope["float"] and self.draw.random() < 0.4:
            return self.draw.choice(scope["float"])
        if depth > 1 or self.draw.random() < 0.6:
            return self.trade(self.draw.choice(_NUMBERS))
        inner = self.number(scope, depth + 1)
        return self.draw.choice((
            f"math.abs({inner})", f"nz({inner})", f"({inner} * 0.5)", f"({inner} + level)",
            f"({inner} - moving)", f"math.round({inner}, 2)", f"(1.0 / {inner})",
            f"math.min({inner}, 50.0)", f"({inner} > 0 ? {inner} : -0.0)")
            if self.draw.random() < 0.95 else (f"({inner} + now)",))

    def text(self, scope) -> str:
        if scope["string"] and self.draw.random() < 0.5:
            return self.draw.choice(scope["string"])
        return self.trade(self.draw.choice(_TEXTS))

    def condition(self, scope, depth: int = 0) -> str:
        if scope["bool"] and self.draw.random() < 0.3:
            return self.draw.choice(scope["bool"])
        if depth == 0 and self.draw.random() < 0.3:
            one, other = self.condition(scope, 1), self.condition(scope, 1)
            return self.draw.choice((f"{one} and {other}", f"{one} or {other}", f"not ({one})"))
        number, text = self.number(scope), self.text(scope)
        return self.draw.choice((
            f"{number} > level", f"{number} < 0", f"{number} == 0", f"na({number})",
            f'{text} == "Long"', f"{text} != wanted", f'str.contains({text}, "o")', "i % 2 == 0"))

    def write(self, scope) -> str:
        kind = self.draw.choice(self.kinds)
        if kind == "float":
            number = self.number(scope)
            return self.draw.choice((
                f"@float += {number}", f"@float += {number}", f"@float -= {number}",
                f"@float := math.max(@float, {number})", f"@float := nz(@float) * 0.9 + {number}",
                f"@float := {self.condition(scope)} ? @float + 1.0 : 0.0",
                f"@float := {self.condition(scope)} ? na : nz(@float) + {number}",
                f"@float *= 1.0 + {number} / 100000.0"))
        if kind == "int":
            held = f"nz({self.trade('exit_bar_index')}) - nz({self.trade('entry_bar_index')})"
            took = f"nz({self.trade('exit_time')}) - nz({self.trade('entry_time')})"
            return self.draw.choice((
                "@int += 1", f"@int += {held}", f"@int += {took}",
                f"@int := {self.condition(scope)} ? @int + 1 : 0", "@int -= i"))
        if kind == "bool":
            return self.draw.choice((
                f"@bool := @bool or {self.condition(scope)}", "@bool := not @bool",
                f"@bool := {self.condition(scope)}"))
        return self.draw.choice((
            f"@string := {self.text(scope)}",
            f"@string := {self.condition(scope)} ? {self.text(scope)} : @string",
            f'@string := str.length(@string) > 40 ? "" : @string + {self.text(scope)}'))

    def local(self, scope) -> str:
        kind = self.draw.choice(("float", "float", "string", "bool"))
        value = {"float": self.number, "string": self.text, "bool": self.condition}[kind](scope)
        name = f"own{self.locals}"
        self.locals += 1
        scope[kind].append(name)
        return f"{self.draw.choice((kind + ' ', ''))}{name} = {value}"

    def item(self, scope, depth: int) -> list[str]:
        chance = self.draw.random()
        if chance < 0.25:
            return [self.local(scope)]
        if chance < 0.45 and depth < 2:
            lines = [f"if {self.condition(scope)}", *_inside(self.block(scope, depth + 1))]
            if self.draw.random() < 0.6:
                lines += ["else", *_inside(self.block(scope, depth + 1))]
            return lines
        if chance < 0.52 and depth < 2:
            return [f"switch {self.text(scope)}", f'    "Long" => {self.write(scope)}',
                    f'    "Short" => {self.write(scope)}', f"    => {self.write(scope)}"]
        if chance < 0.59 and depth < 2:
            return ["for j = 0 to 3", "    if j > 1", "        break", f"    {self.write(scope)}"]
        if chance < 0.63 and depth < 2:
            return [f"if {self.condition(scope)}", "    continue"]
        return [self.write(scope)]

    def block(self, scope, depth: int = 0) -> list[str]:
        scope = {kind: list(names) for kind, names in scope.items()}
        lines = []
        for _ in range(self.draw.randint(1, 2 if depth else 4)):
            lines += self.item(scope, depth)
        return [*lines, self.write(scope)]


@dataclass(frozen=True)
class Script:
    text: str
    pairs: tuple[tuple[str, str], ...]  # the variables that must hold the same


def script(seed: int, loops: int, way: str) -> Script:
    draw = random.Random(seed)
    functions, lines, pairs = [], [], []
    for number in range(loops):
        guard, header = draw.choice(_HEADERS)
        near = "i - 1" if header.startswith("for i = 1 ") else "i"
        rows = (near,) if draw.random() < 0.7 else (
            near, near, "i - 1", "i + 1", "1 + i", "strategy.closedtrades - 1 - i")
        in_function = draw.random() < 0.25
        kinds = tuple(draw.sample(sorted(_FIRST_VALUES), 1 if in_function else draw.randint(1, 3)))
        body = _Body(draw, kinds, rows).block(dict.fromkeys(_FIRST_VALUES, ()))
        first = {kind: draw.choice(_FIRST_VALUES[kind]) for kind in kinds}
        around = draw.choice(("", "", "", "bar_index % 3 != 0"))
        with_past = "float" in kinds and draw.random() < 0.3
        for side, own in (("a", []), ("b", _NEVER)):
            loop = [header, *_inside([*own, *body])]
            for condition in filter(None, (guard, around)):
                loop = [f"if {condition}", *_inside(loop)]
            names = {kind: f"{side}{number}_{kind}" for kind in kinds}
            declared = [f"{kind} {names[kind]} = {first[kind]}" for kind in kinds]
            for kind, name in names.items():
                loop = [line.replace(f"@{kind}", name) for line in loop]
            if in_function:
                (kind, name), = names.items()
                functions += [f"{side}{number}(float level, string wanted) =>",
                              *_inside([*declared, *loop, name])]
                lines.append(f"{kind} {name} = {side}{number}(level, wanted)")
            else:
                lines += [*declared, *loop]
            if with_past:
                lines.append(f"float {side}{number}_past = nz({names['float']}[1])")
        pairs += [(f"a{number}_{name}", f"b{number}_{name}")
                  for name in (*kinds, *(["past"] if with_past else []))]
    head = HEAD.format(settings=WAYS[way])
    text = "\n".join([head + "\n".join(functions), ORDERS + "\n".join(lines), ""])
    return Script(text, tuple(pairs))


_DRIVER = r'''
#include <algorithm>
#include <cstdio>
#include <cstring>
#include <string>
#include <type_traits>
#include <vector>

template <typename Value>
bool alike(const Value& a, const Value& b) {
    if constexpr (std::is_same_v<Value, double>)
        return std::memcmp(&a, &b, sizeof a) == 0 || (a != a && b != b);
    else return a == b;
}
template <typename Value>
bool alike(const Series<Value>& a, const Series<Value>& b) { return alike(a[0], b[0]); }

struct Watched : GeneratedStrategy {
    int calculations = 0, differences = 0;
    std::string first_difference;

    void compare(const char* name, bool same) {
        if (same) return;
        if (!differences++) first_difference = std::string(name) + " on bar " + std::to_string(bar_index_)
            + " in calculation " + std::to_string(calculations);
    }
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        ++calculations;
@PAIRS@
    }
    // Trades with the entry and the last bar of the one before them.
    int closed_on_one_bar() const {
        int found = 0;
        for (int i = 1; i < trade_count(); ++i)
            found += closed_trade_entry_bar_index(i) == closed_trade_entry_bar_index(i - 1)
                && closed_trade_exit_bar_index(i) == closed_trade_exit_bar_index(i - 1);
        return found;
    }
    int cut_by_margin_calls() const {
        int found = 0;
        for (int i = 0; i < trade_count(); ++i) found += closed_trade_exit_comment(i) == "Margin call";
        return found;
    }
};

int main() {
    constexpr std::int64_t hour_ms = 3600000;
    std::vector<Bar> bars;
    for (int k = 0; k < 160; ++k) {
        const double open = 1000.0 + k * 7919 % 97, close = 1000.0 + k * 6007 % 89;
        // On the second bar of every other short the price jumps, and a margin call takes a part.
        const double high = k % 16 == 14 ? bars[k - 1].open * 1.13 : std::max(open, close) + 3.0;
        bars.push_back(Bar{open, high, std::min(open, close) - 3.0, close, 1.0, (k + 1) * hour_ms});
    }
    Watched strategy;
@RUN@
    std::printf("%s|%d|%d|%d|%d|%d|%d|%s", strategy.last_error().c_str(), strategy.calculations,
                strategy.trade_count(), strategy.closed_on_one_bar(), strategy.cut_by_margin_calls(),
                static_cast<int>(loops_that_went_on.size()), strategy.differences,
                strategy.first_difference.c_str());
}
'''
# Ahead of the program, for the loops that take what their passes have left.
_WENT_ON = '''#include <set>
static std::set<int> loops_that_went_on;
static bool went_on(int loop) { loops_that_went_on.insert(loop); return true; }
'''
_HISTORY = '    strategy.run(bars.data(), static_cast<int>(bars.size()), "60", "60");'
# The second half comes live, with a calculation at each of four trades of a bar.
_LIVE = r'''    const std::size_t history = bars.size() / 2;
    std::uint64_t sequence = 0;
    bool ok = strategy.stream_begin(bars.data(), static_cast<int>(history), "60", "60")
        && strategy.stream_push_calculation(bars[history].open, bars[history].timestamp);
    for (std::size_t i = history; ok && i < bars.size(); ++i) {
        std::int64_t time = bars[i].timestamp;
        for (const double price : {bars[i].open, bars[i].high, bars[i].low, bars[i].close}) {
            time += 600000;
            ok = ok && strategy.stream_push_tick({time, ++sequence, price, 1.0})
                && strategy.stream_push_calculation(price, time);
        }
    }
    ok = ok && strategy.stream_advance_time(bars.back().timestamp + hour_ms) && strategy.stream_end(false);
    if (!ok) {
        std::printf("the live run ended early: %s", strategy.last_error().c_str());
        return 1;
    }'''


@dataclass(frozen=True)
class Found:
    kept: int  # the loops that can go on behind their passes
    error: str
    calculations: int
    trades: int
    closed_on_one_bar: int
    cut_by_margin_calls: int
    went_on: int  # the loops that did go on, each at least once
    differences: int
    first_difference: str


def run(drawn: Script, way: str, *, opt: str = "-O0") -> Found:
    cpp, kept = re.subn(r"if \(_for_passes_(\d+)\.holds\(\)\)",
                        r"if (_for_passes_\1.holds() && ::went_on(\1))", transpile(drawn.text))
    pairs = "\n".join(f'        compare("{one}", alike(this->{one}, this->{other}));'
                      for one, other in drawn.pairs)
    driver = _DRIVER.replace("@PAIRS@", pairs).replace("@RUN@", _LIVE if way == "live" else _HISTORY)
    error, *numbers, first = run_emitted_tu(
        _WENT_ON + cpp, driver, opt=opt, label=f"loops over closed trades, {way}").split("|")
    return Found(kept, error, *map(int, numbers), first)


_LOOPS_OF_A_SCRIPT = 40


def _one(asked: tuple[int, int, str]) -> tuple[tuple[int, int, str], Found | str]:
    seed, loops, way = asked
    try:
        return asked, run(script(seed, loops, way), way, opt="-O1")
    except Exception as error:  # noqa: BLE001 -- the other scripts still run
        return asked, f"{type(error).__name__}: {error}"


def main(argv: list[str]) -> int:
    wanted = int(argv[0]) if argv else 2000
    first_seed = int(argv[1]) if len(argv) > 1 else 1
    scripts = -(-wanted // _LOOPS_OF_A_SCRIPT)
    asked = [(first_seed + at, _LOOPS_OF_A_SCRIPT, way) for at in range(scripts) for way in WAYS]
    bad = 0
    totals = {way: Counter() for way in WAYS}
    with ProcessPoolExecutor() as pool:
        for (seed, loops, way), found in pool.map(_one, asked):
            if isinstance(found, str) or found.error or found.differences:
                bad += 1
                print(f"seed {seed}, {way}: {found}")
                continue
            totals[way].update(
                scripts=1, loops=loops, kept=found.kept, went_on=found.went_on,
                calculations=found.calculations, trades=found.trades,
                on_one_bar=found.closed_on_one_bar, cut=found.cut_by_margin_calls)
    for way, total in totals.items():
        print(f"{way}: {total['scripts']} of {scripts} scripts alike; {total['loops']} loops, "
              f"{total['kept']} can go on behind their passes, {total['went_on']} did; "
              f"{total['calculations']} calculations; {total['trades']} trades, "
              f"{total['on_one_bar']} closed on one bar with the piece before them, "
              f"{total['cut']} cut by margin calls")
    # Loops that never go on would show nothing.
    few = [way for way, total in totals.items() if 3 * total["went_on"] < total["loops"]]
    print("GREEN" if not bad and not few else
          f"RED: {bad} scripts" + "".join(f"; too few loops went on: {way}" for way in few))
    return bool(bad or few)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
