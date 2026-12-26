# Scripts that run fast

PineForge turns a Pine strategy into a native program. The program runs your
lines once for every bar, so a line that is slow on one bar is slow a million
times. Some ways of writing a thing in Pine cost many times as much as another
way that gives the same trades. This page shows thirteen of them. The numbers
are nanoseconds (ns) a bar for a whole small strategy. A thousand ns a bar are
one second for a million bars, almost two years of minutes.

- Begin a loop over closed trades at the first one that still counts instead of
  [asking all of them on every bar](#1-adding-up-all-closed-trades-on-every-bar).
- Use the built-in functions instead of
  [a loop over the last bars](#2-going-through-the-last-bars-in-a-loop): with
  2,000 bars from 105,000 to 3,620.
- Take the old values out of
  [an array that only grows](#3-an-array-that-only-grows): with 4,200 values
  from 20,000 to 4,870.
- Write a money flow index of a long length
  [with two running sums](#4-a-function-that-reads-its-whole-window): with 2,000
  bars from 29,400 to 4,200.
- Keep a value when something happens instead of
  [walking back to that bar](#5-walking-back-to-the-last-event): with 720 bars
  on average from 11,500 to 4,310.
- Use `ta.median` instead of
  [sorting an array on every bar](#6-an-array-sorted-on-every-bar): with 201
  values from 10,500 to 4,950.
- Draw on the last bar instead of
  [on every bar](#7-lines-and-labels-drawn-anew-on-every-bar): with five lines
  and five labels from 7,910 to 3,720.
- Write into the log when something changes instead of
  [on every bar](#8-a-log-line-for-every-bar): from 9,150 to 5,170.
- Ask for all values in one request instead of
  [one request for each](#9-one-request-for-each-value): with eight values from
  6,340 to 3,550.
- Write the text of a label on the last bar instead of
  [on every bar](#10-a-text-put-together-on-every-bar): with four numbers from
  6,570 to 4,300.
- Cancel and protect only what exists instead of
  [every name on every bar](#11-orders-for-names-that-do-not-exist): from 7,070
  to 5,100.
- Send an exit once, with its entry, instead of
  [on every bar](#12-the-same-exit-sent-on-every-bar): from 4,930 to 3,270.
- Calculate on the chart instead of
  [requesting the chart's own timeframe](#13-a-request-for-the-charts-own-timeframe):
  with two averages from 5,040 to 4,380.

## See what a script costs

The release image takes your Pine file and a price file, runs the strategy
several times and writes a report. The price file has the columns
`timestamp,open,high,low,close,volume`; the timestamp is the opening time of the
bar in milliseconds (UTC).

```bash
docker run --rm -e PINEFORGE_BENCH=1 -e PINEFORGE_WARMUP=1 -e PINEFORGE_REPEATS=3 \
  -v "$PWD/strategy.pine:/in/strategy.pine:ro" \
  -v "$PWD/ohlcv.csv:/in/ohlcv.csv:ro" \
  ghcr.io/pineforge-4pass/pineforge-release:latest > report.json
jq '.diagnostics | [.timing.samples_ns[] / .script_bars_processed | round]' report.json
```

The last line prints one number for each run: the nanoseconds that a bar of the
chart takes. The small strategies on this page take about 2,600 to 5,900 ns a
bar in their fast form. If yours takes much longer, look at its requests and its
loops first: take one out, run again and compare.

## How to read this page

Each pattern shows the lines that matter, first in the slow form, then in the
fast one. The link above a block leads to the whole script, which you can run
yourself. Both scripts of a pair made the same trades: the same times, prices,
sizes and profits, equal to the last digit. The tables give nanoseconds a bar
for the whole script. Where a table has sizes in its first column, an input of
both scripts sets them. To change an input, add its title and the value to the
command above, for example `-e PINEFORGE_INPUTS='{"Length": "2000"}'`. With a
short length a strategy often trades more, and trades take time too.

## 1. Adding up all closed trades on every bar

A closed trade never changes. So a loop `for i = 0 to strategy.closedtrades - 1`
that adds up `strategy.closedtrades.profit(i)` reads each trade once: on the
next bar it goes on behind the last one, with the sum that it had there. Every
`for` loop does so whose passes read nothing but closed trades and variables
with the same values as on the bar before, and change nothing but plain
variables.

This one also reads the time of the bar in each pass. That is another one on
every bar, so every bar asks all trades again.

Slow ([whole script](faster-scripts/01-closed-trades-slow.pine)):

```pine
// Money of the trades that closed in the last 24 hours. Every bar asks all trades.
float recent = 0.0
if strategy.closedtrades > 0
    for i = 0 to strategy.closedtrades - 1
        if strategy.closedtrades.exit_time(i) > time - 86400000
            recent += strategy.closedtrades.profit(i)
```

After 10,000 trades the loop asks 10,000 of them on every bar, although only the
last few can be so young. Keep the number of the first one that still counts,
and begin there.

Fast ([whole script](faster-scripts/01-closed-trades-fast.pine)):

```pine
// Money of the trades that closed in the last 24 hours. `first` is the oldest of them.
var int first = 0
while first < strategy.closedtrades and strategy.closedtrades.exit_time(first) <= time - 86400000
    first += 1
float recent = 0.0
if first < strategy.closedtrades
    for i = first to strategy.closedtrades - 1
        recent += strategy.closedtrades.profit(i)
```

Often only a table or a label on the last bar shows the result. Then the loop
can stay as it is. Put it behind `if barstate.islast`, and it runs once. With
10,000 trades a small script takes as long with such a loop as without any:
2,890 and 2,960 ns a bar.

Look out:

- A loop also asks all trades on every bar if a pass reads a price, an
  indicator, an earlier value such as `won[1]`, an array, an open trade or a
  value of the running strategy such as `strategy.equity`; if it calls a function
  of your script; if it changes an array, a field of an object or a drawing,
  sends an order or writes into the log; and if it can end early with `break`. So
  does a `while` loop that begins with the first trade.
- Some loops begin at another trade whenever one more has closed: one that counts
  down from the newest, and one over the newest 20, such as
  `for i = strategy.closedtrades - 20 to strategy.closedtrades - 1`. Such a loop
  makes all its passes again on that bar, but none on the bars up to the next
  trade.
- PineForge keeps every closed trade, as TradingView does in a run over a chosen
  range. On the chart itself TradingView keeps the newest 9,000 trades, so a sum
  over all of them leaves the older ones out there.

## 2. Going through the last bars in a loop

Slow ([whole script](faster-scripts/02-window-loop-slow.pine)):

```pine
// Highest high, lowest low and average volume of the last `length` bars.
float top = high
float bottom = low
float total = 0.0
for i = 0 to length - 1
    top := math.max(top, high[i])
    bottom := math.min(bottom, low[i])
    total += volume[i]
float average = total / length
```

On every bar the loop reads the last `length` bars again. With 20 bars you
hardly notice it, with hundreds you do. The built-in functions keep what they
need from the bar before.

Fast ([whole script](faster-scripts/02-window-loop-fast.pine)):

```pine
// Highest high, lowest low and average volume of the last `length` bars.
float top = ta.highest(high, length)
float bottom = ta.lowest(low, length)
float average = ta.sma(volume, length)
```

| Length | Slow | Fast |
|---:|---:|---:|
| 20 | 4,700 | 3,540 |
| 200 | 13,700 | 3,210 |
| 2,000 | 105,000 | 3,620 |

Look out:

- Before `length` bars have passed, neither form has a full window. Both
  scripts wait that long before they trade.
- `ta.sma` and `math.sum` carry their sum from bar to bar, so the last digits
  can differ from a sum that is made anew. Do not compare such numbers with
  `==`.

## 3. An array that only grows

Slow ([whole script](faster-scripts/03-growing-array-slow.pine)):

```pine
// The open of every hour is a level. It stays in the list for ever.
var array<float> levels = array.new<float>()
var array<int> born = array.new<int>()
if timeframe.change(period)
    levels.push(open)
    born.push(bar_index)

// Are more of the young levels below the close, or above it?
int score = 0
if levels.size() > 0
    for i = 0 to levels.size() - 1
        if bar_index - born.get(i) <= lifetime
            score += close > levels.get(i) ? 1 : -1
```

Only the levels of the last day count, but none ever leaves the array. The
loop gets longer for as long as the run lasts.

Fast ([whole script](faster-scripts/03-growing-array-fast.pine)):

```pine
// The open of every hour is a level. It leaves the list when it is too old.
var array<float> levels = array.new<float>()
var array<int> born = array.new<int>()
if timeframe.change(period)
    levels.push(open)
    born.push(bar_index)
while born.size() > 0 and bar_index - born.first() > lifetime
    levels.shift()
    born.shift()

// Are more of the young levels below the close, or above it?
int score = 0
if levels.size() > 0
    for i = 0 to levels.size() - 1
        score += close > levels.get(i) ? 1 : -1
```

| Levels at the end of the slow run | Slow | Fast |
|---:|---:|---:|
| 700 | 7,290 | 4,680 |
| 4,200 | 20,000 | 4,870 |

Look out:

- Remove only what can never count again.
- An array ends at 100,000 elements, on TradingView and here. A script that
  adds one on every bar and removes none stops there with an error.

## 4. A function that reads its whole window

Slow ([whole script](faster-scripts/04-window-function-slow.pine)):

```pine
// Money flow index.
float flow = ta.mfi(hlc3, length)
```

A few built-in functions go through all their values on every bar, and `ta.mfi`
is one of them. Up to a few hundred bars you hardly notice it, with thousands
you do. The money flow index can be written with two running sums.

Fast ([whole script](faster-scripts/04-window-function-fast.pine)):

```pine
// Money flow index, from two sums.
float move = ta.change(hlc3)
float rising = math.sum(move > 0 ? volume * hlc3 : 0.0, length)
float falling = math.sum(move < 0 ? volume * hlc3 : 0.0, length)
float flow = falling == 0 ? 100.0 : 100 - 100 / (1 + rising / falling)
```

| Length | Slow | Fast |
|---:|---:|---:|
| 20 | 5,440 | 5,400 |
| 200 | 4,750 | 4,500 |
| 2,000 | 29,400 | 4,200 |

Look out:

- Keep the case `falling == 0`. When no bar of the window falls, `ta.mfi` gives
  100, also when the price has not moved at all. Without that case the script
  would divide by zero there.
- `ta.wma`, `ta.hma`, `ta.alma`, `ta.linreg`, `ta.variance`, `ta.cci`,
  `ta.percentrank` and `ta.correlation` read their whole window too, and this
  page has no shorter form for them. A script that calls all eight takes 3,540
  ns a bar with a length of 20, 5,950 ns with 200 and 48,900 ns with 2,000.

## 5. Walking back to the last event

Slow ([whole script](faster-scripts/05-look-back-slow.pine)):

```pine
// Walk back to the first bar of the period and read its open.
int age = 0
while age < bar_index and not begins[age]
    age += 1
float periodOpen = open[age]
```

The loop walks from the current bar back to the first bar of the day. On the
next bar it walks the same way again, one bar longer. Keep the value when the
event happens.

Fast ([whole script](faster-scripts/05-look-back-fast.pine)):

```pine
// Keep the open of the period when it begins.
var float periodOpen = open
var int firstBar = bar_index
if begins
    periodOpen := open
    firstBar := bar_index
int age = bar_index - firstBar
```

| Bars walked back, on average | Slow | Fast |
|---:|---:|---:|
| 30 | 4,580 | 4,030 |
| 720 | 11,500 | 4,310 |

Look out:

- The walk reaches back 5,000 bars at most. When the event lies further back, it
  finds nothing, and a look back over more than 10,000 bars stops the run with
  an error. The kept value has no such limit.

## 6. An array sorted on every bar

Slow ([whole script](faster-scripts/06-sorted-array-slow.pine)):

```pine
// Median close of the last `length` bars, from an array that is sorted on every bar.
var array<float> closes = array.new<float>()
closes.push(close)
if closes.size() > length
    closes.shift()
float middle = closes.median()
```

To find the middle value, every bar copies the array and sorts the copy.
`ta.median` keeps its values in order: one goes, one comes.

Fast ([whole script](faster-scripts/06-sorted-array-fast.pine)):

```pine
// Median close of the last `length` bars.
float middle = ta.median(close, length)
```

| Length | Slow | Fast |
|---:|---:|---:|
| 21 | 6,200 | 5,870 |
| 201 | 10,500 | 4,950 |

Look out:

- Before `length` bars have passed, `ta.median` has no value, while the array
  gives the median of what it holds. Both scripts wait that long before they
  trade.

## 7. Lines and labels drawn anew on every bar

Slow ([whole script](faster-scripts/07-drawings-slow.pine)):

```pine
// Five price lines with their prices, wiped and drawn anew on every bar.
if bar_index > length
    for old in line.all
        line.delete(old)
    for old in label.all
        label.delete(old)
    for i = 0 to 4
        price = bottom + (top - bottom) * i / 4
        line.new(bar_index - length, price, bar_index, price)
        label.new(bar_index, price, str.tostring(price, format.mintick), style = label.style_label_left)
```

Each bar wipes what the bar before has drawn, so only the picture of the last
bar is ever seen. PineForge shows no picture, but it still makes every line and
label, because a script can read them back.

Fast ([whole script](faster-scripts/07-drawings-fast.pine)):

```pine
// Five price lines with their prices, drawn on the last bar only.
if barstate.islast
    for old in line.all
        line.delete(old)
    for old in label.all
        label.delete(old)
    for i = 0 to 4
        price = bottom + (top - bottom) * i / 4
        line.new(bar_index - length, price, bar_index, price)
        label.new(bar_index, price, str.tostring(price, format.mintick), style = label.style_label_left)
```

| Slow | Fast |
|---:|---:|
| 7,910 | 3,720 |

Look out:

- Keep what is worked out for the drawing outside the `if` when the strategy
  trades on it.
- On a live TradingView chart `barstate.islast` is true at every update of the
  last bar, so the picture stays up to date.

## 8. A log line for every bar

Slow ([whole script](faster-scripts/08-log-lines-slow.pine)):

```pine
// A line in the log for every bar.
log.info("Bar {0}: close {1}, average {2}", bar_index, close, average)
```

Every call turns its numbers into a text and writes the line at once. A
million bars give a million lines.

Fast ([whole script](faster-scripts/08-log-lines-fast.pine)):

```pine
// A line in the log when the position has changed.
if strategy.position_size != strategy.position_size[1]
    log.info("Bar {0}: close {1}, average {2}", bar_index, close, average)
```

| Slow | Fast |
|---:|---:|
| 9,150 | 5,170 |

Look out:

- The trades are the same, the log is shorter. Choose a condition that keeps
  the lines you want to read.
- The time depends on where the lines go. Here they went into a file.

## 9. One request for each value

Slow ([whole script](faster-scripts/09-requests-slow.pine)):

```pine
// Eight values of the day before, one request for each.
float dayOpen = request.security(syminfo.tickerid, "D", open[1], lookahead = barmerge.lookahead_on)
float dayHigh = request.security(syminfo.tickerid, "D", high[1], lookahead = barmerge.lookahead_on)
float dayLow = request.security(syminfo.tickerid, "D", low[1], lookahead = barmerge.lookahead_on)
float dayClose = request.security(syminfo.tickerid, "D", close[1], lookahead = barmerge.lookahead_on)
float dayVolume = request.security(syminfo.tickerid, "D", volume[1], lookahead = barmerge.lookahead_on)
float dayUsual = request.security(syminfo.tickerid, "D", ta.sma(volume, 10)[1], lookahead = barmerge.lookahead_on)
float dayAverage = request.security(syminfo.tickerid, "D", ta.sma(close, 10)[1], lookahead = barmerge.lookahead_on)
float dayStrength = request.security(syminfo.tickerid, "D", ta.rsi(close, 10)[1], lookahead = barmerge.lookahead_on)
```

Every request puts the bars of the day together for itself. One request can
bring all eight values.

Fast ([whole script](faster-scripts/09-requests-fast.pine)):

```pine
// Eight values of the day before, all in one request.
[dayOpen, dayHigh, dayLow, dayClose, dayVolume, dayUsual, dayAverage, dayStrength] = request.security(
     syminfo.tickerid, "D",
     [open[1], high[1], low[1], close[1], volume[1],
     ta.sma(volume, 10)[1], ta.sma(close, 10)[1], ta.rsi(close, 10)[1]],
     lookahead = barmerge.lookahead_on)
```

| Slow | Fast |
|---:|---:|
| 6,340 | 3,550 |

Look out:

- One request has one symbol, one timeframe, one `gaps` and one `lookahead`.
  Values that differ in one of them need requests of their own.
- A function such as `day(x) => request.security(syminfo.tickerid, "D", x)`
  makes one request for every value it is called with. That is the slow form.

## 10. A text put together on every bar

Slow ([whole script](faster-scripts/10-label-text-slow.pine)):

```pine
// A label with the state of the strategy, written anew on every bar.
var label state = label.new(bar_index, high, "")
state.set_xy(bar_index, high)
state.set_text("Closed trades " + str.tostring(strategy.closedtrades)
     + "\nNet profit " + str.tostring(strategy.netprofit, "#.##")
     + "\nOpen profit " + str.tostring(strategy.openprofit, "#.##")
     + "\nDrawdown " + str.tostring(strategy.max_drawdown, "#.##"))
```

Every bar turns four numbers into text, and the next bar overwrites it. Only
the text of the last bar stays.

Fast ([whole script](faster-scripts/10-label-text-fast.pine)):

```pine
// A label with the state of the strategy, written on the last bar only.
var label state = label.new(bar_index, high, "")
if barstate.islast
    state.set_xy(bar_index, high)
    state.set_text("Closed trades " + str.tostring(strategy.closedtrades)
         + "\nNet profit " + str.tostring(strategy.netprofit, "#.##")
         + "\nOpen profit " + str.tostring(strategy.openprofit, "#.##")
         + "\nDrawdown " + str.tostring(strategy.max_drawdown, "#.##"))
```

| Slow | Fast |
|---:|---:|
| 6,570 | 4,300 |

Look out:

- A text that goes into an order, as its comment or its alert message, has to be
  made on the bar of that order.

## 11. Orders for names that do not exist

Slow ([whole script](faster-scripts/11-missing-names-slow.pine)):

```pine
// Wait on both sides of a quiet hour. Cancel and protect on every bar.
if setup
    strategy.entry("Long", strategy.long, stop = top)
    strategy.entry("Short", strategy.short, stop = bottom)
else
    strategy.cancel("Long")
    strategy.cancel("Short")
strategy.exit("Long exit", "Long", profit = 2000, loss = 1000)
strategy.exit("Short exit", "Short", profit = 2000, loss = 1000)
```

On most bars nothing waits and nothing is open, but the script cancels two
orders and protects two positions all the same.

Fast ([whole script](faster-scripts/11-missing-names-fast.pine)):

```pine
// Wait on both sides of a quiet hour. Cancel once, when the setup is over.
if setup
    strategy.entry("Long", strategy.long, stop = top)
    strategy.entry("Short", strategy.short, stop = bottom)
    strategy.exit("Long exit", "Long", profit = 2000, loss = 1000)
    strategy.exit("Short exit", "Short", profit = 2000, loss = 1000)
else if setup[1]
    strategy.cancel("Long")
    strategy.cancel("Short")
```

| Slow | Fast |
|---:|---:|
| 7,070 | 5,100 |

Look out:

- The cancel has to come on the first bar without a setup. `setup[1]` finds that
  bar.
- The exits go out together with the entries and wait for them. An exit that is
  sent only once a position is open leaves the first bar without a stop.

## 12. The same exit sent on every bar

Slow ([whole script](faster-scripts/12-same-exit-slow.pine)):

```pine
// The stop and the target are fixed at the signal and sent again on every bar.
var float stopPrice = na
var float targetPrice = na
if signal and strategy.position_size == 0
    stopPrice := close * 0.98
    targetPrice := close * 1.03
    strategy.entry("Long", strategy.long)
strategy.exit("Exit", "Long", stop = stopPrice, limit = targetPrice)
```

An exit stays in force until it fills or the position ends. Sending it again
with the same prices changes nothing.

Fast ([whole script](faster-scripts/12-same-exit-fast.pine)):

```pine
// The stop and the target are fixed at the signal and sent once, with the entry.
if signal and strategy.position_size == 0
    strategy.entry("Long", strategy.long)
    strategy.exit("Exit", "Long", stop = close * 0.98, limit = close * 1.03)
```

| Slow | Fast |
|---:|---:|
| 4,930 | 3,270 |

Look out:

- As in pattern 11, the exit goes out together with the entry, not on the bar
  after it.
- A stop that moves has to be sent again when it moves.

## 13. A request for the chart's own timeframe

Slow ([whole script](faster-scripts/13-own-timeframe-slow.pine)):

```pine
// Two averages, requested from the timeframe that the chart has anyway.
float quick = request.security(syminfo.tickerid, timeframe.period, ta.sma(close, 50))
float calm = request.security(syminfo.tickerid, timeframe.period, ta.sma(close, 200))
```

A request keeps bars and values of its own, also when it asks for the bars of
the chart. Without the request the script works on the chart directly.

Fast ([whole script](faster-scripts/13-own-timeframe-fast.pine)):

```pine
// Two averages of the chart.
float quick = ta.sma(close, 50)
float calm = ta.sma(close, 200)
```

| Slow | Fast |
|---:|---:|
| 5,040 | 4,380 |

Look out:

- When an input chooses the timeframe, the request has to stay.

## What single things cost

Each price is the difference of two measured runs, divided by how often the
thing was done. Count how many of them your script does on a bar. A loop over
5,000 closed trades, for example, adds about 60,000 ns to every bar, that is a
minute for a million bars.

| One of these | About, in ns |
|---|---:|
| Value of an array read in a loop | 7 |
| Bar walked back | 10 |
| Closed trade read in a loop | 12 |
| `ta.sma`, `ta.highest` and the like, up to 200 bars | 35 |
| `ta.sma`, `ta.highest` and the like, 2,000 bars | 90 |
| Bar of a window read in a loop (high, low and volume) | 50 |
| Request of the daily timeframe | 400 |
| Line with its label, drawn anew | 840 |
| Label with four numbers in its text | 2,300 |
| Line in the log | 4,000 |
| Median of an array of 201 values | 5,600 |

## What you don't have to change

- **A long window in a built-in function.** A script that calls `ta.sma`,
  `ta.ema`, `ta.rma`, `ta.rsi`, `ta.atr`, `ta.stdev`, `ta.highest` and
  `ta.lowest` takes 3,230 ns a bar with a length of 20, 3,220 ns with 200 and
  3,670 ns with 2,000.
- **A look far back.** A script that reads four values with `[1]` takes 2,980 ns
  a bar, with `[2000]` it takes 3,130 ns.
- **Plots and tables.** PineForge draws nothing, so `plot` and every call on a
  table are left out, together with the texts written inside them. A script with
  a table of eight cells and two plots takes 2,900 ns a bar, without them 2,960
  ns. Only a text that is kept in a variable first is still made on every bar:
  the same table then takes 4,750 ns.
- **A loop over the open trades.** The average price of up to 10 open trades,
  added up on every bar, takes 3,490 ns a bar, `strategy.position_avg_price`
  takes 3,300. With up to 100 it is 6,880 against 6,040, with up to 1,000 it is
  76,100 against 70,000. What costs is that many open trades, not the loop.
- **One request for the day before.** A script that requests the high and the
  low of the day before takes 3,980 ns a bar, one that keeps them itself 3,660.
- **One-minute bars in `request.security_lower_tf`.** On a chart of 60 minutes a
  small script takes 46,200 ns a bar with 1-minute bars and 52,800 ns with
  30-minute bars. The longer bars have to be put together first.

## How this was measured

Intel Xeon Platinum 8375C, PineForge 2.0.0, 1,000,000 one-minute bars of a
market that trades around the clock. Some runs had fewer bars, because the slow
form takes long: 250,000 for 2,500 closed trades, for 4,200 levels, for the
length of 200 in pattern 2 and for the length of 2,000 in pattern 4; 100,000 for
the length of 2,000 in pattern 2 and for up to 1,000 open trades. The chart of
60 minutes came from 1,000,000 one-minute bars with made-up prices.

The two scripts of a pair ran in turns, three rounds each; the page gives the
middle value. The time is that of the run alone, without converting, compiling
and reading the price file.
