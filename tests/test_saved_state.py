"""A script that is saved, wiped and loaded goes on as if it had never stopped.

Each script here runs in a strategy that stops behind its calculations: it saves
what the script keeps, wipes it, loads it and goes on. The prices, the orders and
the trades stay in the engine. Then the same program saves a whole live run, with
the engine's own state, and goes on in a new strategy behind every input.

A class in the generated C++ names its members in a line of its own. The lines
are compared with the members that the classes declare, by the reader with which
the engine checks its own (``scripts/check_saved_members.py`` there).
"""

from __future__ import annotations

import importlib.util
import os
import re
import sys
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from math import isfinite
from multiprocessing import get_context
from pathlib import Path

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests import _compile as compile_env
from tests._compile import run_emitted_tu
from tests._private_fixtures import private_scripts


HEAD = '''//@version=6
strategy("stopped"{settings})
var float total = 0.0
'''
EVERY_TICK = ", calc_on_every_tick = true"
# Nobody can list these timeframes ahead of the run. A live run begins behind 30 bars, so it is
# the first to ask for the fourth one, which reads all the bars that came before.
FRAME = "frame = str.tostring(60 * math.min(4, 1 + math.floor(bar_index / 12)))\n"

# Everything that a script keeps goes into ``total``, so one that comes back wrong
# shows there on a later bar.
SCRIPTS = {
    "numbers, texts and indicators": ("", '''var int count = 0
var string words = ""
var bool seen = false
count += 1
words := str.length(words) > 9 ? "" : words + str.tostring(count % 7)
seen := seen or close > 118
fast = ta.ema(close, 5)
slow = ta.sma(close, 12)
total += nz(fast - slow) + nz(slow[3]) + str.length(words) + (seen ? 1 : 0)
if ta.crossover(fast, slow)
    strategy.entry("L", strategy.long)
if ta.crossunder(fast, slow)
    strategy.close("L")
'''),
    "indicators in a helper class": ("", '''basis = ta.sma(close, 5 + bar_index % 3)
[middle, upper, lower] = ta.kc(close, 10, 1.5)
width = ta.kcw(close, 10, 1.5)
day = timeframe.change("D")
anchored = ta.vwap(close, day)
[fair, above, below] = ta.vwap(close, day, 1.0)
levels = ta.pivot_point_levels("Traditional", day)
total += nz(basis) + nz(middle) + nz(width) + nz(anchored) + nz(fair) + nz(levels.get(0))
'''),
    # The map is empty at first and now and then, and has its two names all the time.
    "two names of one map": ("", '''var map<string, float> first = map.new<string, float>()
var map<string, float> second = first
if bar_index > 2
    second.put(str.tostring(bar_index % 7), close)
if bar_index % 10 == 9
    first.clear()
total += first.size() + nz(first.get("3"))
'''),
    "a list in an object and in a history": ("", '''type Book
    array<float> prices
var array<float> stock = array.new<float>()
var Book book = Book.new(stock)
stock.push(close)
if stock.size() > 4
    stock.shift()
if bar_index % 6 == 5
    book.prices.set(0, open)
older = bar_index > 5 ? (stock[3]).sum() : 0.0
total += book.prices.sum() + stock.first() + older
'''),
    "a slice of a list that changes": ("", '''var array<float> base = array.from(1.0, 2.0, 3.0, 4.0)
var array<float> part = base.slice(1, 3)
base.set(bar_index % 4, close)
if bar_index % 9 == 8
    part.set(0, open)
total += part.sum() + base.get(1)
'''),
    # No object outlives its bar. The one holds the list itself, the other its own.
    "a list in an object of one bar": ("", '''type Row
    array<float> cells
var array<float> stock = array.new<float>()
stock.push(close)
if stock.size() > 4
    stock.shift()
row = Row.new(stock)
loose = Row.new(array.from(open, high))
row.cells.set(0, low)
total += row.cells.sum() + loose.cells.last()
'''),
    "two objects that point at each other": ("", '''type Zone
    float top
    Zone next = na
var Zone one = Zone.new(1.0)
var Zone two = Zone.new(2.0, one)
if bar_index == 3
    one.next := two
if bar_index % 8 == 7
    one := Zone.new(close, two)
    two.next := one
one.top := one.top + 1.0
two.top := close
total += two.next.top + (na(one.next) ? 0.0 : one.next.top)
'''),
    # So many loose objects that the program frees some several times.
    "objects in a list, a map and a matrix": ("", '''type Zone
    float top
var array<Zone> stock = array.new<Zone>()
var map<string, Zone> zones = map.new<string, Zone>()
var grid = matrix.new<Zone>(2, 2, Zone.new(0.0))
for i = 1 to 300
    loose = Zone.new(close + i)
    total += loose.top
made = Zone.new(close)
stock.push(made)
if stock.size() > 3
    stock.shift()
zones.put(str.tostring(bar_index % 4), made)
grid.set(bar_index % 2, 0, made)
made.top := made.top + 1.0
older = bar_index > 4 ? (stock[2]).get(0).top + (made[3]).top : 0.0
total += stock.last().top + zones.get("0").top + grid.get(1, 0).top + older
'''),
    "two names of one matrix, and its history": ("", '''var matrix<float> grid = matrix.new<float>(2, 3, 0.0)
var matrix<float> same = grid
same.set(bar_index % 2, bar_index % 3, close)
older = bar_index > 4 ? (grid[2]).get(0, 0) : 0.0
total += grid.get(1, 1) + older
'''),
    # The two objects have one list on the bar that makes them, and each its own
    # from the next bar on.
    "names of a list that part": ("", '''type Bag
    array<float> items
grow(array<float> xs) => xs.push(close)
var Bag one = na
var Bag two = na
if bar_index % 5 == 2
    made = array.from(open)
    one := Bag.new(made)
    two := Bag.new(made)
    grow(made)
if bar_index > 3
    one.items.push(high)
total += na(one) ? 0.0 : one.items.sum() + two.items.size()
'''),
    "a list under a second name": ("", '''type Book
    array<float> prices
var array<float> stock = array.new<float>()
var array<float> second = stock
var Book book = Book.new(stock)
stock.push(close)
if stock.size() > 5
    stock.shift()
if bar_index % 7 == 3
    book := Book.new(stock)
total += second.size() + book.prices.sum()
'''),
    "two names of a varip array": ("", '''varip array<float> kept = array.new<float>()
varip array<float> same = na
same := kept
kept.push(close)
total += same.size()
'''),
    "lists of a function": ("", '''before(float price) =>
    xs = array.from(price, price + 1.0)
    na(xs[2]) ? 0.0 : (xs[2]).last()
counted(float price) =>
    var ys = array.new<float>()
    ys.push(price)
    na(ys[1]) ? 0 : array.size(ys[1])
phased(float price, int phase) =>
    array<float> zs = na
    if phase == 1
        zs := array.new<float>()
    if phase == 2
        zs := array.from(price)
    na(zs[1]) ? -1.0 : (zs[1]).size() == 0 ? -2.0 : (zs[1]).get(0)
total += before(close) + counted(open) + phased(close, bar_index % 3)
'''),
    "a history that shares its copies": ("", '''var a = array.from(2, 5)
if bar_index % 4 == 1
    a.push(bar_index)
if a.size() > 6
    a.shift()
older = na(a[3]) ? -1 : (a[3]).size()
total += older + a.last()
'''),
    # A drawing is known by its number: an old one has to be found again, and the
    # next new one has to get the next number.
    "lines and labels at a crossing": ("", '''fast = ta.ema(close, 3)
slow = ta.sma(close, 7)
var line last = na
var line before = na
var label note = na
if ta.cross(fast, slow)
    line.delete(before)
    before := last
    last := line.new(bar_index, low, bar_index + 1, high)
    note := label.new(bar_index, close, str.repeat("n", bar_index))
last.set_xy2(bar_index, close)
older = note[4]
total += nz(line.get_y2(last)) + nz(line.get_y1(before)) + nz(label.get_y(older)) + line.all.size()
if not na(note)
    total += str.length(label.get_text(note))
'''),
    # Eight may stand. The ninth takes six away, the oldest ones behind the first,
    # which a variable holds.
    "boxes that go by their count": (", max_boxes_count = 3", '''var box first = box.new(0, high, 1, low)
var array<box> made = array.new<box>()
made.push(box.new(bar_index, high, bar_index + 1, low))
int gone = 0
for one in made
    if na(one)
        gone += 1
total += gone + box.all.size() + box.get_top(first) + box.get_top(box.all.get(1))
'''),
    # What was deleted is copied as it was.
    "a copy of a deleted drawing": ("", '''var line one = line.new(0, close, 1, close)
var label note = label.new(0, close, "first")
if bar_index % 9 == 4
    line.delete(one)
    label.delete(note)
again = line.copy(one)
noted = label.copy(note)
total += line.get_y1(again) + label.get_y(noted) + str.length(label.get_text(noted))
line.delete(again)
label.delete(noted)
if bar_index % 9 == 7
    one := line.new(bar_index, close, bar_index + 1, open)
    note := label.new(bar_index, close, str.tostring(bar_index))
'''),
    "linefills and their lines": ("", '''var line upper = na
var line lower = na
var linefill band = na
if bar_index % 7 == 0
    upper := line.new(bar_index, high, bar_index + 1, high)
    lower := line.new(bar_index, low, bar_index + 1, low)
    band := linefill.new(upper, lower, color.red)
if bar_index % 7 == 5
    linefill.delete(band)
if bar_index % 14 == 10
    line.delete(lower)
total += nz(line.get_y1(linefill.get_line1(band))) + nz(line.get_y1(linefill.get_line2(band))) + linefill.all.size()
'''),
    "drawings in objects, lists, maps and matrices": ("", '''type Zone
    box area
    label note
var array<line> lines = array.new<line>()
var map<string, label> notes = map.new<string, label>()
var grid = matrix.new<box>(1, 2, na)
var Zone zone = Zone.new(na, na)
lines.push(line.new(bar_index, close, bar_index + 1, close))
if lines.size() > 4
    line.delete(lines.shift())
notes.put(str.tostring(bar_index % 3), label.new(bar_index, open, "x"))
if bar_index % 5 == 2
    grid.set(0, bar_index % 2, box.new(bar_index, high, bar_index + 1, low))
    zone := Zone.new(grid.get(0, bar_index % 2), notes.get("0"))
total += line.get_y1(lines.first()) + label.get_y(notes.get("0")) + nz(box.get_top(grid.get(0, 0)))
total += nz(box.get_bottom(zone.area)) + nz(label.get_y(zone.note))
'''),
    # Whoever holds a point sees that it changes. A polyline takes it as it is.
    "points and polylines": (", max_polylines_count = 2", '''var array<chart.point> points = array.new<chart.point>()
point = chart.point.from_index(bar_index, close)
point.price := point.price + 1.0
points.push(point)
if points.size() > 5
    points.shift()
oldest = points.first()
oldest.price := oldest.price + 1.0
var array<polyline> paths = array.new<polyline>()
paths.push(polyline.new(points))
int gone = 0
for one in paths
    if na(one)
        gone += 1
total += gone + polyline.all.size() + points.first().price
'''),
    "random numbers, days and a loop": ("", '''number = math.random(0, 1, 17)
for i = 0 to 2
    total += math.random(0, 1)
int left = bar_index % 5
while left > 0
    left -= 1
    total += left
if timeframe.change("D")
    total += number
'''),
    "a request of a higher timeframe": ("", '''average = request.security(syminfo.tickerid, "240", ta.ema(close, 3))
total += nz(average)
if ta.crossover(close, average)
    strategy.entry("L", strategy.long)
if ta.crossunder(close, average)
    strategy.close("L")
'''),
    # With gaps on, a request that reads ahead is worked out on each bar of the chart
    # until its own bar is whole, in the history, too.
    "requests that read ahead, leave gaps and look back": ("", '''ahead = request.security(syminfo.tickerid, "240", ta.ema(close, 3), barmerge.gaps_on, barmerge.lookahead_on)
gaps = request.security(syminfo.tickerid, "240", ta.sma(close, 2), barmerge.gaps_on)
before = request.security(syminfo.tickerid, "240", close[1], lookahead = barmerge.lookahead_on)
[top, bottom] = request.security(syminfo.tickerid, "D", [high, low[1]])
total += nz(ahead) + nz(gaps) + nz(before) + nz(top) + nz(bottom)
'''),
    # The four are known ahead of the run, so each has a request of its own.
    "a request with one of four timeframes": ("", '''asked = request.security(syminfo.tickerid, str.tostring(60 * (1 + bar_index % 4)), ta.ema(close, 3))
total += nz(asked)
'''),
    "a request in the symbol's own currency": ("", '''price = request.security(syminfo.tickerid, "240", ta.sma(close, 3), currency = syminfo.currency)
total += nz(price)
'''),
    # The run is told that there is no such symbol, so the request has no value. A live run
    # takes no bars of another symbol.
    "a request of a symbol that isn't there": ("", '''other = request.security("TEST:GONE", "240", ta.ema(close, 3), ignore_invalid_symbol = true)
own = request.security(syminfo.tickerid, "240", ta.ema(close, 3))
total += nz(other, 1.0) + nz(own)
'''),
    # The run has no finer bars, so the one row of a chart bar is the bar itself.
    "the rows inside a bar": ("", '''rows = request.security_lower_tf(syminfo.tickerid, "60", close)
total += rows.size() > 0 ? rows.sum() + rows.size() : 0.0
'''),
    "a request with a loop and random numbers": ("", '''grown(float price) =>
    var float sum = 0.0
    for i = 1 to 2
        sum += price * i
    sum
asked = request.security(syminfo.tickerid, "240", grown(close) + math.random(0, 1, 5), barmerge.gaps_on, barmerge.lookahead_on)
total += nz(asked)
'''),
    # What stands above such a request runs on the requested bars, with copies of its own.
    "requests that run lines of the script": ("", '''var float sum = 0.0
for price in array.from(close, 1.0)
    sum := sum + price
ahead = request.security(syminfo.tickerid, "240", sum, barmerge.gaps_on, barmerge.lookahead_on)
whole = request.security(syminfo.tickerid, "240", sum * 2.0)
total += nz(ahead) + nz(whole)
'''),
    "a request that runs lines with an object and a point": ("", '''type Tally
    float all = 0.0
var tally = Tally.new()
tally.all += close
var mark = chart.point.from_index(0, 0.0)
mark.price := mark.price + open
asked = request.security(syminfo.tickerid, "240", tally.all + mark.price)
total += nz(asked)
'''),
    # The loop makes so many objects that it frees most of them while it runs. The request
    # reads the last one again on its next bar.
    "a request that keeps an object of its loop": ("", '''type Zone
    float top
var Zone held = Zone.new(0.0)
for price in array.from(close)
    for i = 1 to 5000
        held := Zone.new(held.top + price / i)
asked = request.security(syminfo.tickerid, "240", held.top)
total += nz(asked)
'''),
    # The script counts its own bars in the object of the last requested one.
    "a request whose object the script changes": ("", '''type Row
    float price
    int bars = 0
Row asked = request.security(syminfo.tickerid, "240", Row.new(close))
if not na(asked)
    asked.bars += 1
    total += asked.price + asked.bars * 100
'''),
    # The rest of the requests are made while the script runs. The first three run on the bars
    # of the request that they stand in, the first one on Heikin-Ashi bars.
    "a request inside one of Heikin-Ashi bars": ("", '''before() => request.security(syminfo.tickerid, "", close[1])
asked = request.security(ticker.heikinashi(syminfo.tickerid), "240", before())
total += nz(asked)
'''),
    "requests inside another request": ("", '''before() => request.security(syminfo.tickerid, "", close[1])
last() => request.security(syminfo.tickerid, "120", before())
own = request.security(syminfo.tickerid, "", ta.ema(close, 3))
asked = request.security(syminfo.tickerid, "240", nz(before()) + own)
deep = request.security(syminfo.tickerid, "240", last())
total += nz(asked) + nz(deep) + nz(own)
'''),
    "an array inside another request": ("", '''parts() =>
    closes = request.security_lower_tf(syminfo.tickerid, "60", close)
    closes.sum() + closes.size()
whole = request.security(syminfo.tickerid, "240", parts())
ahead = request.security(syminfo.tickerid, "240", parts(), barmerge.gaps_on, barmerge.lookahead_on)
total += nz(whole) + nz(ahead)
'''),
    # The length is known where the request is made. A loaded one gets it from what was saved.
    "requests whose timeframe the bars choose": ("", FRAME + '''asked = request.security(syminfo.tickerid, frame, ta.sma(close, timeframe.isdaily ? 5 : 3))
price = request.security(syminfo.tickerid, frame, ta.ema(close, 3), barmerge.gaps_on, barmerge.lookahead_on, currency = syminfo.currency)
total += nz(asked) + nz(price)
if ta.crossover(close, asked)
    strategy.entry("L", strategy.long)
if ta.crossunder(close, asked)
    strategy.close("L")
'''),
    "such a request with a loop and random numbers": ("", FRAME + '''grown(float price) =>
    var float sum = 0.0
    for i = 1 to 2
        sum += price * i
    sum
asked = request.security(syminfo.tickerid, frame, grown(close) + math.random(0, 1, 5), barmerge.gaps_on, barmerge.lookahead_on)
total += nz(asked)
'''),
    "such requests that run lines of the script": ("", FRAME + '''var float sum = 0.0
for price in array.from(close, 1.0)
    sum := sum + price
ahead = request.security(syminfo.tickerid, frame, sum, barmerge.gaps_on, barmerge.lookahead_on)
whole = request.security(syminfo.tickerid, frame, sum * 2.0)
total += nz(ahead) + nz(whole)
'''),
    # The object has a list of its own.
    "such a request that runs lines with an object, a map and a point": ("", FRAME + '''type Tally
    float all = 0.0
    array<float> prices
var tally = Tally.new(0.0, array.new<float>())
tally.all += close
tally.prices.push(close)
if tally.prices.size() > 3
    tally.prices.shift()
var map<string, float> sums = map.new<string, float>()
sums.put("all", nz(sums.get("all")) + open)
var mark = chart.point.from_index(0, 0.0)
mark.price := mark.price + open
asked = request.security(syminfo.tickerid, frame, tally.all + tally.prices.sum() + sums.get("all") + mark.price)
total += nz(asked)
'''),
    # The list has two names on the first requested bar. Behind it each has a list of its own.
    "such a request with a list of the script in an object": ("", FRAME + '''type Book
    array<float> prices
var array<float> stock = array.new<float>()
var Book book = Book.new(stock)
stock.push(close)
book.prices.push(open)
asked = request.security(syminfo.tickerid, frame, book.prices.sum() - stock.sum())
total += nz(asked)
'''),
    # The one symbol isn't there. The other two are the chart's own.
    "a request whose symbol the bars choose": ("", '''sym = bar_index % 3 == 0 ? "TEST:GONE" : bar_index % 3 == 1 ? "" : syminfo.tickerid
asked = request.security(sym, "240", ta.ema(close, 3), ignore_invalid_symbol = true)
total += nz(asked, 1.0)
'''),
    # A fill takes the calculation of its bar back. The run stops where the bar is done.
    "calculations after fills": (", calc_on_order_fills = true, initial_capital = 100000000", '''type Zone
    float top
    Zone next = na
varip int runs = 0
runs += 1
var zones = array.new<Zone>()
for i = 1 to 300
    loose = Zone.new(close + i)
    total += loose.top
zones.push(Zone.new(1.0 + bar_index % 5, Zone.new(close)))
if zones.size() > 5
    zones.shift()
if bar_index % 4 == 0 and zones.first().next.top > 0
    strategy.entry("L", strategy.long, qty = zones.first().top)
if bar_index % 4 == 2
    strategy.close("L")
total += zones.last().top + runs
'''),
    "every tick of a past bar": (", pyramiding = 4, calc_on_every_history_tick = true", '''var int seenBar = -1
var int passes = 0
varip int ticks = 0
ticks += 1
if bar_index != seenBar
    seenBar := bar_index
    passes := 1
else
    passes += 1
if bar_index % 10 == 0
    if passes == 1
        strategy.entry("Rung1", strategy.long, qty = 1)
    if passes == 2
        strategy.entry("Rung2", strategy.long, qty = 1)
if bar_index % 10 == 4
    strategy.close_all()
total += passes + ticks
'''),
    # The loop goes on behind the passes that it has made. In a loaded run it makes them all once more.
    "sums over closed trades": (EVERY_TICK, '''if bar_index % 4 == 0
    strategy.entry("L", strategy.long)
if bar_index % 4 == 2
    strategy.close("L")
float won = 0.0
string names = ""
if strategy.closedtrades > 0
    for i = 0 to strategy.closedtrades - 1
        won += strategy.closedtrades.profit(i)
        names := strategy.closedtrades.entry_id(i) + str.tostring(i)
total += won + str.length(names)
'''),
    # The first 30 bars are history. The run stops between two ticks of a bar, too.
    "a varip in a live run": (EVERY_TICK, '''varip int ticks = 0
varip array<float> seen = array.new<float>()
var int bars = 0
ticks += 1
seen.push(close)
if seen.size() > 6
    seen.shift()
if barstate.isconfirmed
    bars += 1
if ticks % 7 == 1
    strategy.entry("L", strategy.long)
if ticks % 7 == 4
    strategy.close("L")
total += ticks + seen.sum() + bars
'''),
    "objects that stay when a calculation is taken back": (EVERY_TICK, '''type Counter
    int n = 0
varip array<Counter> kept = array.new<Counter>()
varip int ticks = 0
ticks += 1
if kept.size() == 0 or ticks % 11 == 0
    kept.push(Counter.new())
if kept.size() > 3
    kept.shift()
Counter found = kept.first()
found.n += 1
if ticks % 7 == 1
    strategy.entry("L", strategy.long)
if ticks % 7 == 4
    strategy.close("L")
total += found.n + kept.size()
'''),
    # The one counts each calculation of its bar. The other goes back each time to what
    # it was when the bar opened.
    "an object of the running bar and an older one": (EVERY_TICK, '''type Counter
    int n = 0
var Counter old = Counter.new()
varip Counter made = na
if barstate.isnew
    made := Counter.new()
old.n += 1
made.n += 1
total += old.n + made.n
'''),
    "a point that each calculation changes": (EVERY_TICK, '''var mark = chart.point.from_index(0, 0.0)
mark.price := mark.price + close
total += mark.price
'''),
    "collections at every trade": (EVERY_TICK, '''type Book
    array<float> prices
var array<float> stock = array.new<float>()
var array<float> second = stock
var Book book = Book.new(stock)
var map<string, float> sums = map.new<string, float>()
var matrix<float> grid = matrix.new<float>(2, 2, 0.0)
stock.push(close)
if stock.size() > 4
    stock.shift()
sums.put(str.tostring(bar_index % 3), close)
grid.set(bar_index % 2, 0, close)
total += second.size() + book.prices.sum() + nz(sums.get("1")) + grid.get(1, 0)
'''),
    # The requested bar is open at most of these trades.
    "requests at every trade": (EVERY_TICK, '''varip int ticks = 0
ticks += 1
average = request.security(syminfo.tickerid, "240", ta.ema(close, 3))
ahead = request.security(syminfo.tickerid, "240", ta.sma(close, 2), barmerge.gaps_on, barmerge.lookahead_on)
rows = request.security_lower_tf(syminfo.tickerid, "60", close)
total += nz(average) + nz(ahead) + rows.size() + ticks
'''),
    "requests made at every trade": (EVERY_TICK, FRAME + '''varip int ticks = 0
ticks += 1
before() => request.security(syminfo.tickerid, "", close[1])
asks(string chosen) => request.security(syminfo.tickerid, chosen, ta.ema(close, 3))
inside = request.security(syminfo.tickerid, "240", before())
ahead = request.security(syminfo.tickerid, frame, ta.sma(close, 2), barmerge.gaps_on, barmerge.lookahead_on)
total += nz(inside) + nz(ahead) + nz(asks(frame)) + nz(asks("120")) + ticks
'''),
    "drawings at every trade": (EVERY_TICK, '''varip int ticks = 0
ticks += 1
var array<label> marks = array.new<label>()
if ticks % 3 == 1
    marks.push(label.new(bar_index, close, str.tostring(ticks)))
if marks.size() > 4
    label.delete(marks.shift())
label.set_y(marks.last(), close)
total += label.get_y(marks.first()) + label.all.size() + ticks
'''),
    # A place has one table: a later one takes the older one away.
    "tables that take each other's place": ("", '''var table first = na
var table second = table.new(position.top_right, 1, 1)
if bar_index % 4 == 0
    first := table.new(position.top_left, 1, 1)
if bar_index % 6 == 5
    second.set_position(position.top_left)
if bar_index % 9 == 8
    second := table.new(position.top_right, 1, 1)
total += table.all.size() * 100 + (na(first) ? 10 : 0) + (na(second) ? 1 : 0)
'''),
}

_BARS = r'''
#include <algorithm>
#include <cstdio>
#include <stdexcept>
#include <string>
#include <vector>

constexpr std::int64_t hour_ms = 3600000;
std::vector<Bar> hourly_bars(int count) {
    std::vector<Bar> bars;
    for (int i = 0; i < count; ++i) {
        const double open = 100.0 + i * 17 % 19, close = 100.0 + i * 37 % 23;
        bars.push_back(Bar{open, std::max(open, close) + 1.0, std::min(open, close) - 1.0,
                           close, 1.0, (i + 1) * hour_ms});
    }
    return bars;
}
'''
_DRIVER = _BARS + r'''
#include <pineforge/save/run.hpp>
#include <functional>
#include <memory>

std::string saved(const GeneratedStrategy& strategy) {
    pineforge::save::Writer out;
    if (!strategy.save_script_state(out)) throw std::logic_error("the strategy has no line");
    return out.take();
}
void load(GeneratedStrategy& strategy, const std::string& bytes) {
    pineforge::save::Reader in(bytes);
    if (!strategy.load_script_state(in)) throw std::logic_error("the strategy has no line");
    in.done();
}

// Behind which of its calculations a run stops, and whether it loads what it saved.
struct Stops {
    const char* name;
    int first, last;
    bool loads;
};

// The settings of every run.
struct Strategy : GeneratedStrategy {
    Strategy() { set_symbol_facts("TEST:GONE", "valid", "false"); }
};

struct Stopping : Strategy {
    const Stops stops;
    int calculations = 0;

    explicit Stopping(const Stops& wanted) : stops(wanted) {}
    void calculated() {
        const int number = calculations++;
        if (number < stops.first || number > stops.last) return;
        const std::string bytes = ::saved(*this);
        prepare_script_run(nullptr, 0, false);
        if (!stops.loads) return;
        ::load(*this, bytes);
        GeneratedStrategy other;   // it never ran
        ::load(other, bytes);
        if (::saved(*this) != bytes || ::saved(other) != bytes)
            throw std::logic_error("a loaded state saves other bytes");
    }
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        // Over history a bar that can be calculated more than once is done at its commit.
        // On a live bar the last calculation stays, and each before it is taken back at once.
        const bool commits = config_.calc_on_order_fills || config_.calc_on_every_history_tick;
        if (stream_is_realtime() ? is_last_tick() : !commits) calculated();
    }
    void commit_script_state() override {
        GeneratedStrategy::commit_script_state();
        calculated();
    }
    void restore_script_state() override {
        GeneratedStrategy::restore_script_state();
        if (stream_is_realtime()) calculated();
    }
};

// A live run that never stops, and one that is saved behind every input and goes on in a
// new strategy. What differs first, or nothing.
std::string difference_of_whole_runs(const std::vector<Bar>& bars) {
    constexpr int history = 30;
    std::vector<std::function<bool(GeneratedStrategy&)>> inputs;
@INPUTS@
    const auto begin = [&bars](GeneratedStrategy& run) {
        return run.stream_begin(bars.data(), history, "60", "60");
    };
    const auto file_of = [](const GeneratedStrategy& run) {
        pineforge::save::FileWriter file({"", "", 0, 0});
        pineforge::save::save_run(run, file);
        return file.finish();
    };
    Strategy stays;
    auto moves = std::make_unique<Strategy>();
    if (!begin(stays) || !begin(*moves)) return "it did not begin: " + stays.last_error();
    for (std::size_t i = 0; i <= inputs.size(); ++i) {
        const std::string place = " behind input " + std::to_string(i);
        const std::string bytes = file_of(*moves);
        if (bytes != file_of(stays)) return "other bytes" + place;
        auto next = std::make_unique<Strategy>();
        pineforge::save::FileReader file(bytes);
        pineforge::save::load_run(*next, bars.data(), history, "60", "60", file);
        file.done();
        moves = std::move(next);
        if (moves->stream_state_hash() != stays.stream_state_hash()) return "another state number" + place;
        if (i == inputs.size()) break;
        const bool taken = inputs[i](stays) && inputs[i](*moves);
        if (!taken) return "not taken" + place + ": " + stays.last_error() + moves->last_error();
    }
    if (!stays.stream_end(false) || !moves->stream_end(false)) return "it did not end";
    return stays.total == moves->total && stays.trade_count() == moves->trade_count() ? "" : "another result";
}

int main() {
    const auto bars = hourly_bars(60);
@WHOLE@
    for (const Stops& stops : {Stops{"never", 1, 0, true}, Stops{"once", 33, 33, true},
                               Stops{"always", 0, 1 << 30, true}, Stops{"nothing loaded", 33, 33, false}}) {
        Stopping strategy(stops);
@RUN@
        std::printf("%s|%s|%.17g|%d|", stops.name, strategy.last_error().c_str(),
                    static_cast<double>(strategy.total), strategy.calculations);
        for (int i = 0; i < strategy.trade_count(); ++i) {
            const auto trade = strategy.get_trade(i);
            std::printf("%lld %lld %.17g %.17g %.17g %.17g;",
                        static_cast<long long>(trade.entry_time), static_cast<long long>(trade.exit_time),
                        trade.entry_price, trade.exit_price, trade.qty, trade.pnl);
        }
        const std::string bytes = saved(strategy);
        std::printf("|%zu %016llx\n", bytes.size(),
                    static_cast<unsigned long long>(pineforge::save::check_number(bytes)));
    }
}
'''
_HISTORY = '        strategy.run(bars.data(), static_cast<int>(bars.size()), "60", "60");'
# Four trades on each live bar, and a calculation at each of them.
_LIVE = r'''        std::uint64_t sequence = 0;
        bool ok = strategy.stream_begin(bars.data(), 30, "60", "60")
            && strategy.stream_push_calculation(bars[30].open, bars[30].timestamp);
        for (std::size_t i = 30; ok && i < bars.size(); ++i) {
            std::int64_t time = bars[i].timestamp;
            for (const double price : {bars[i].open, bars[i].high, bars[i].low, bars[i].close}) {
                time += 600000;
                ok = ok && strategy.stream_push_tick({time, ++sequence, price, 1.0})
                    && strategy.stream_push_calculation(price, time);
            }
        }
        ok = ok && strategy.stream_advance_time(bars.back().timestamp + hour_ms) && strategy.stream_end(false);
        if (!ok && stops.loads) {
            std::printf("NOT COMPARED: the live run ended with: %s", strategy.last_error().c_str());
            return 1;
        }'''
_BARS_IN = r'''    for (std::size_t i = history; i < bars.size(); ++i)
        inputs.push_back([bar = bars[i]](GeneratedStrategy& run) { return run.stream_push_bar(bar); });'''
_TRADES_IN = r'''    std::uint64_t sequence = 0;
    for (std::size_t i = history; i < bars.size(); ++i) {
        std::int64_t time = bars[i].timestamp;
        for (const double price : {bars[i].open, bars[i].high, bars[i].low, bars[i].close}) {
            time += 600000;
            const pineforge::TradeTick trade{time, ++sequence, price, 1.0};
            inputs.push_back([trade](GeneratedStrategy& run) { return run.stream_push_tick(trade); });
            inputs.push_back([price, time](GeneratedStrategy& run) { return run.stream_push_calculation(price, time); });
        }
    }'''
_WHOLE = r'''    std::string whole;
    try {
        whole = difference_of_whole_runs(bars);
    } catch (const std::exception& error) {
        whole = error.what();
    }
    std::printf("a whole run|%s\n", whole.c_str());'''
# A live run takes neither of these settings.
_HISTORY_ONLY = ("calc_on_order_fills", "calc_on_every_history_tick")


@lru_cache(maxsize=None)
def _runs(name: str) -> dict[str, list[str]]:
    """What the program of a script prints about each of its runs."""
    settings, body = SCRIPTS[name]
    live = settings == EVERY_TICK
    driver = (_DRIVER.replace("@RUN@", _LIVE if live else _HISTORY)
              .replace("@INPUTS@", _TRADES_IN if live else _BARS_IN)
              .replace("@WHOLE@", "" if any(word in settings for word in _HISTORY_ONLY) else _WHOLE))
    printed = run_emitted_tu(
        transpile(HEAD.format(settings=settings) + body), driver, opt="-O0", label=name)
    return {run: rest for run, *rest in (line.split("|") for line in printed.splitlines())}


@pytest.mark.parametrize("name", [
    name for name, (settings, _body) in SCRIPTS.items()
    if not any(word in settings for word in _HISTORY_ONLY)])
def test_a_whole_live_run_goes_on_in_a_new_strategy_behind_every_input(name):
    assert _runs(name)["a whole run"] == [""]


@pytest.mark.parametrize("name", SCRIPTS)
def test_a_script_that_was_saved_and_loaded_goes_on_as_before(name):
    settings, body = SCRIPTS[name]
    live = settings == EVERY_TICK
    runs = _runs(name)
    error, total, calculations, trades, _bytes = whole = runs["never"]
    assert error == ""
    assert isfinite(float(total))
    # 60 bars; live, 30 of them have a calculation at each of four trades and one more.
    assert int(calculations) == (30 + 30 * 5 if live else 60)
    assert bool(trades) == ("strategy.entry" in body)
    assert runs["once"] == whole
    assert runs["always"] == whole
    # Else the script keeps nothing that this test could see.
    assert runs["nothing loaded"][:2] != whole[:2]


_SAYS = _BARS + r'''
#include <pineforge/save/run.hpp>

std::string said(const GeneratedStrategy& strategy) {
    try {
        pineforge::save::FileWriter file({"", "", 0, 0});
        pineforge::save::save_run(strategy, file);
    } catch (const pineforge::save::Refused& reason) {
        return reason.what();
    }
    return "it was saved";
}
'''
_READS_AHEAD = "a run with a request that reads ahead with a map, a matrix, a point or an object is not saved yet"


@pytest.mark.parametrize("body, says", [
    # Such a request is saved ahead of the script. An object that lives for one bar holds the list itself.
    pytest.param(FRAME + '''type Book
    array<float> prices
var array<float> stock = array.new<float>()
stock.push(close)
book = Book.new(stock)
asked = request.security(syminfo.tickerid, frame, book.prices.sum())
total += nz(asked)
''', "the state points at a std::vector<double> that is not saved ahead of it",
                 id="a request made in the run, with a list of the script in an object of one bar"),
    pytest.param('''asked = request.security(syminfo.tickerid, "240", close, currency = currency.EUR)
if bar_index > 100
    total += nz(asked)
''', "a run with a request that found no rate for its currency is not saved yet", id="a request without a rate"),
    # The history of these two ends within a requested bar.
    pytest.param('''var map<string, float> sums = map.new<string, float>()
for price in array.from(close, 1.0)
    sums.put("all", nz(sums.get("all")) + price)
asked = request.security(syminfo.tickerid, "240", sums.get("all"), barmerge.gaps_on, barmerge.lookahead_on)
total += nz(asked)
''', _READS_AHEAD, id="a request that reads ahead with a map"),
    pytest.param('''type Tally
    float all = 0.0
var tally = Tally.new()
tally.all += close
asked = request.security(syminfo.tickerid, "240", tally.all, barmerge.gaps_on, barmerge.lookahead_on)
total += nz(asked)
''', _READS_AHEAD, id="a request that reads ahead with an object"),
])
def test_a_run_that_cannot_be_saved_yet_says_why_and_goes_on(body, says):
    printed = run_emitted_tu(transpile(HEAD.format(settings="") + body), _SAYS + r'''
int main() {
    const auto bars = hourly_bars(31);
    GeneratedStrategy strategy;
    const bool begun = strategy.stream_begin(bars.data(), 30, "60", "60");
    const std::string behind_history = said(strategy);
    const bool goes_on = begun && strategy.stream_push_bar(bars[30]);
    std::printf("%s|%s|%s", behind_history.c_str(), goes_on ? "it goes on" : "it stops",
                strategy.last_error().c_str());
}
''', opt="-O0", label="a run that cannot be saved")
    assert printed.split("|") == [says, "it goes on", ""]


def test_a_varip_array_with_two_names_is_saved_behind_its_bar_and_not_inside():
    body = SCRIPTS["two names of a varip array"][1]
    printed = run_emitted_tu(transpile(HEAD.format(settings=EVERY_TICK) + body), _SAYS + r'''
int main() {
    const auto bars = hourly_bars(31);
    const Bar& last = bars[30];
    const std::int64_t time = last.timestamp + 600000;
    GeneratedStrategy strategy;
    const bool begun = strategy.stream_begin(bars.data(), 30, "60", "60");
    const std::string behind_history = said(strategy);
    const bool taken = begun && strategy.stream_push_tick({time, 1, last.open, 1.0})
        && strategy.stream_push_calculation(last.open, time);
    const std::string inside = said(strategy);
    const bool closed = taken && strategy.stream_advance_time(last.timestamp + hour_ms);
    std::printf("%s|%s|%s|%s|%s", behind_history.c_str(), inside.c_str(), said(strategy).c_str(),
                closed ? "it goes on" : "it stops", strategy.last_error().c_str());
}
''', opt="-O0", label="a varip array with two names")
    assert printed.split("|") == [
        "it was saved", "a run in the middle of a bar with a varip array that has two names is not saved yet",
        "it was saved", "it goes on", ""]


# Classes that keep nothing from one calculation to the next, and why. A class that
# stands in one of them keeps nothing either.
KEEPS_NOTHING = {
    "_PFCheckpointTraits": "what a calculation goes back to",
    "_PFArrayJournal": "what a calculation goes back to",
    "_PFGraphJournal": "what a calculation goes back to",
    "_PFUdtArena::Snapshot": "what a calculation goes back to",
    "_PFUdtUndoCoordinator::Snapshot": "what a calculation goes back to",
    "_PFSliceArray::Binding": "what a calculation goes back to",
    "GeneratedStrategy::_PFScriptState": "what a calculation goes back to",
    "GeneratedStrategy::_pf_latched_setting_error": "a refused setting stops the run at its start",
    "GeneratedStrategy::_PFRequestedRun": "gone with the calculation that it stands for",
    "GeneratedStrategy::_PFForeignEmaSeeding": "gone with the calculation that it stands for",
    "GeneratedStrategy::_PFOutside": "gone with the call that it stands around",
    "_PFArrayBar": "gone with the calculation that it stands for",
    "_PFLocalArrayHistory::Slot": "gone with the call that opened it",
    "_PFCachedCollectionHistory::Writer": "gone with the statement that writes by it",
    "_pf_LoopWatchdog": "gone with the loop that it watches",
    "_PFLoopPasses": "gone with the loop that asks it, and a loaded run makes the passes once more",
    "_PFListRoom": "gone with the value that it counts",
    "_PFText": "gone with the text that it puts together",
    "_PFTvFormatValue": "gone with the text that it stands in",
    "_PFTvPattern": "gone with the number that it writes",
    "_pf_case_char": "gone with the text that it is read from",
}

_LINE = re.compile(r"^( *)PF_SAVED_INSIDE\((\w+)\) \{\n(.*?)^\1\}\n", re.M | re.S)
_LINE_OUTSIDE = re.compile(r"^PF_SAVED\((\w+), (\w+(?:, \w+)*)\);\n", re.M)
_LEFT_OUT = re.compile(r"// not saved: (\w+), \S.*")
_MARK = re.compile(r"saved_line_(\d+)$|left_out_(\w+)$")
# A member of the strategy on its one line, and what no line can write.
_MEMBER = re.compile(r"^    (?=[\w:])(.+?) (\w+)(?:;| = .*;|\{.*\};|\(.*\);)$", re.M)
_HANDLE = re.compile(r"\*|std::(?:function|weak_ptr|exception_ptr)\b")


def _keeps_nothing(path: list[str]) -> bool:
    return any("::".join(path[:length]) in KEEPS_NOTHING for length in range(1, len(path) + 1))


def _gate():
    """The engine's reader of classes, which knows nothing of the generated ones."""
    compile_env.skip_if_no_compile_env()
    path = compile_env._ENGINE_INC.parent / "scripts" / "check_saved_members.py"
    if not path.is_file():
        unavailable = pytest.fail if os.environ.get("PINEFORGE_REQUIRE_NATIVE") == "1" else pytest.skip
        unavailable(f"the engine has no {path.name}")
    name = "_pf_check_saved_members"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def _compare(cpp: str, gate) -> tuple[list[str], set[str]]:
    """What the lines of a program miss, and the classes that have one."""
    lines = []

    def mark(line: re.Match) -> str:
        lines.append(line)
        return f"int saved_line_{len(lines) - 1};\n"

    # The reader takes no macro. A member stands in for each line, so that it is
    # met in the class to which the line belongs.
    text = _LEFT_OUT.sub(r"int left_out_\1;", _LINE.sub(mark, cpp))
    outside = {cls: members.split(", ") for cls, members in _LINE_OUTSIDE.findall(text)}
    classes = gate.ClassReader("the generated C++", _LINE_OUTSIDE.sub("", text)).classes
    plain = {gate.bare(name) for name, info in classes.items() if info.members}
    problems, with_line = [], set()
    for name, info in classes.items():
        path = gate.bare(name).split("::")
        marks = [found for member in info.members if (found := _MARK.match(member))]
        members = [member for member in info.members if not _MARK.match(member)]
        own = [lines[int(found[1])] for found in marks if found[1]]
        named = [member for line in own for member in re.findall(r"visit\(self\.(\w+)\);", line[3])]
        named += [member for line in own for member in _LEFT_OUT.findall(line[3])]
        named += [found[2] for found in marks if found[2]]
        if path[-1] in outside:
            named += outside[path[-1]]
        elif not own:
            if members and not _keeps_nothing(path):
                problems.append(f"{name} has no line")
            continue
        with_line.add("::".join(path))
        if [line[2] for line in own] not in ([path[-1]], []):
            problems.append(f"{name} has the line of {', '.join(line[2] for line in own)}")
        problems += [f"{name}::{member} is named {named.count(member)} times"
                     for member in members if named.count(member) != 1]
        problems += [f"{name} has no member {member}" for member in named if member not in members]
        problems += [f"{name} does not hand on the members of {base}" for base in info.bases
                     if base in plain and not any(f"MembersOf<{base}<" in line[3] for line in own)]
    # The strategy's line is made from the declarations, so it names every new member. One that
    # nothing can write is refused, but only when a run is saved.
    declared = _MEMBER.findall(cpp.partition("\nclass GeneratedStrategy")[2])
    types = {member: kind for kind, member in reversed(declared)}
    for line in (line for line in lines if line[2] == "GeneratedStrategy"):
        for member in re.findall(r"visit\(self\.(\w+)\);", line[3]):
            if _HANDLE.search(types[member]) or any(
                    name not in with_line and _keeps_nothing(name.split("::"))
                    for name in re.findall(r"\w+(?:::\w+)*", types[member])):
                problems.append(f"GeneratedStrategy::{member} is a {types[member]}, which no line can write")
    return problems, with_line


def _compare_files(paths: list[Path]) -> tuple[list[str], int]:
    gate = _gate()
    problems, read = [], 0
    for path in paths:
        source = path.read_text(encoding="utf-8")
        try:
            cpp = transpile(source, filename=str(path))
        except CompileError:
            continue
        read += 1
        problems += [f"{path.name}: {problem}" for problem in _compare(cpp, gate)[0]]
    return problems, read


def test_the_lines_of_every_helper_class_name_all_its_members():
    gate = _gate()
    with_line: set[str] = set()
    for name, (settings, body) in SCRIPTS.items():
        problems, found = _compare(transpile(HEAD.format(settings=settings) + body), gate)
        assert problems == [], name
        with_line |= found
    # The classes of a request end with its number.
    assert {re.sub(r"\d+$", "N", name) for name in with_line} == {
        "GeneratedStrategy",
        "pfudt::pf_safe_Zone", "pfudt::pf_safe_Book", "pfudt::pf_safe_Bag", "pfudt::pf_safe_Row",
        "_PFUdtRecord_Zone", "_PFUdtRecord_Book", "_PFUdtRecord_Bag", "_PFUdtRecord_Row",
        "_PFUdtArena", "_PFUdtArena::_PFSlot", "_PFUdtUndoCoordinator",
        "_PFUdtUndoCoordinator::Look",  # it has members, so it has a line (see the top of this file)
        "_PFArrayField", "_PFRetainedArrayField", "_PFRetainedArrayField::Binding", "_PFRetainedArrayManager",
        "_PFSliceArray", "_PFSliceArray::State", "_PFArrayNames",
        "_PFCollectionHistory", "_PFLocalArrayHistory", "_PFArrayHistoryValue",
        "_PFHistoryVersionClock", "_PFCachedCollectionHistory",
        "_PFSeriesSma", "_PFKC", "_PFKCW", "_PFAnchoredVWAP", "_PFAnchoredVWAPBands", "_PFPivotPointLevels",
        "_pf_LoopWatchdog::State",
        "_PFPolyline", "_PFPolylineRec", "_PFPoint", "_PFPoint::Held", "_PFPoints",
        "_PFTables", "_PFTables::Entry", "pfudt::pf_safe_Counter", "_PFUdtRecord_Counter",
        "pfudt::pf_safe_Tally", "_PFUdtRecord_Tally",
        "GeneratedStrategy::_PFRequestedBar",
        "GeneratedStrategy::_PFRequestedState_N", "GeneratedStrategy::_PFRequestedKept_N",
        "GeneratedStrategy::_RuntimeSecN",
    }


def _every_program_names_all_members(sources: list[Path], least: int) -> None:
    _gate()
    chunks = [sources[at:at + 16] for at in range(0, len(sources), 16)]
    with ProcessPoolExecutor(max_workers=min(4, os.cpu_count() or 1), mp_context=get_context("spawn")) as pool:
        results = list(pool.map(_compare_files, chunks))
    assert sum(read for _, read in results) > least
    problems = [problem for found, _ in results for problem in found]
    assert not problems, "\n".join(problems[:60])


def test_the_lines_of_the_corpus_programs_name_all_members():
    # The scripts that the gate converts: its folder and its list.
    root = Path(__file__).resolve().parents[1]
    listed = (root / "gate" / "public-scripts.txt").read_text(encoding="utf-8").splitlines()
    _every_program_names_all_members(
        [*sorted((root / "tests" / "gate-corpus" / "ok").glob("*.pine")), *(root / name for name in listed)], 90)


def test_the_lines_of_the_private_programs_name_all_members():
    _every_program_names_all_members(private_scripts(), 200)


@pytest.mark.parametrize("script, line, member", [
    ("a history that shares its copies", "\n        visit(self.total);", "total"),
    ("requests whose timeframe the bars choose", "\n            visit(self._req_sec_0);",
     "_RuntimeSec0::_req_sec_0"),
])
def test_a_member_that_no_line_names_is_found(script, line, member):
    gate = _gate()
    cpp = transpile(HEAD.format(settings="") + SCRIPTS[script][1])
    assert cpp.count(line) == 1
    assert _compare(cpp, gate)[0] == []
    assert _compare(cpp.replace(line, ""), gate)[0] == [f"GeneratedStrategy::{member} is named 0 times"]


def test_a_member_that_no_line_can_write_is_found():
    gate = _gate()
    cpp = transpile(HEAD.format(settings="") + SCRIPTS["a history that shares its copies"][1])
    changed, count = re.subn(r"^    double total\b", "    _PFArrayBar::Names total", cpp, flags=re.M)
    assert count == 1
    assert _compare(changed, gate)[0] == [
        "GeneratedStrategy::total is a _PFArrayBar::Names, which no line can write"]
