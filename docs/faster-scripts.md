# Scripts that run fast

PineForge turns a Pine strategy into a native program. The program runs your
lines once for every bar, so a line that is slow on one bar is slow a million
times. Some ways of writing a thing in Pine cost many times as much as another
way that gives the same trades. This page shows three of them:

- Keep the sums over your closed trades instead of
  [adding them all up on every bar](#1-adding-up-all-closed-trades-on-every-bar):
  with 2,500 trades a small strategy goes from 17,900 nanoseconds (ns) a bar to
  3,090.
- Use the built-in functions instead of
  [a loop over the last bars](#2-going-through-the-last-bars-in-a-loop): with
  2,000 bars a small strategy goes from 87,600 ns a bar to 3,830.
- Take the old values out of
  [an array that only grows](#3-an-array-that-only-grows): with 4,200 values a
  small strategy goes from 19,700 ns a bar to 5,170.

A thousand ns a bar are one second for a million bars, almost two years of
minutes.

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
chart takes. The small strategies on this page take about 2,800 to 5,200 ns a
bar in their fast form. If yours takes much longer, look at its requests and its
loops first: take one out, run again and compare.

## How to read this page

Each pattern shows the lines that matter, first in the slow form, then in the
fast one. The link above a block leads to the whole script, which you can run
yourself. Both scripts of a pair made the same trades, equal to the last digit.
The tables give nanoseconds a bar for the whole script. An input of both scripts
sets the size in the first column. To change an input, add its title and the
value to the command above, for example
`-e PINEFORGE_INPUTS='{"Length": "2000"}'`.

## 1. Adding up all closed trades on every bar

Slow ([whole script](faster-scripts/01-closed-trades-slow.pine)):

```pine
// Money won and lost so far, added up from the first trade on every bar.
float won = 0.0
float lost = 0.0
if strategy.closedtrades > 0
    for i = 0 to strategy.closedtrades - 1
        profit = strategy.closedtrades.profit(i)
        if profit > 0
            won += profit
        else
            lost -= profit
```

On every bar the loop reads every trade that has closed so far. After 10,000
trades it reads 10,000 of them, although hardly ever more than one is new.
Keep the sums, and add only the new trades.

Fast ([whole script](faster-scripts/01-closed-trades-fast.pine)):

```pine
// Money won and lost so far. Each trade is added once, when it is new.
var float won = 0.0
var float lost = 0.0
var int counted = 0
while counted < strategy.closedtrades
    profit = strategy.closedtrades.profit(counted)
    if profit > 0
        won += profit
    else
        lost -= profit
    counted += 1
```

| Closed trades at the end | Slow | Fast |
|---:|---:|---:|
| 1,000 | 8,200 | 2,810 |
| 2,500 | 17,900 | 3,090 |

Often only a table or a label on the last bar shows the sums. Then the loop can
stay as it is. Put it behind `if barstate.islast`, and it runs once: 10,000
trades then take about a tenth of a millisecond in the whole run.

Look out:

- The sums and the counter must be `var`, and no other line may change them.
- TradingView removes the oldest trades from its list when a strategy makes
  more than 9,000. PineForge keeps them all. On TradingView the loop then no
  longer finds the removed trades, while the kept sums have already counted
  them.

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
| 20 | 4,670 | 3,930 |
| 200 | 11,600 | 3,560 |
| 2,000 | 87,600 | 3,830 |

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
| 700 | 7,430 | 4,980 |
| 4,200 | 19,700 | 5,170 |

Look out:

- Remove only what can never count again.
- An array ends at 100,000 elements, on TradingView and here. A script that
  adds one on every bar and removes none stops there with an error.

## What single things cost

These prices come from the pairs above: the difference of two runs, divided by
how often the thing was done. Count how many of them your script does on a bar.
A loop over 5,000 closed trades, for example, adds about 55,000 ns to every bar,
that is 55 seconds for a million bars.

| One of these | About, in ns |
|---|---:|
| Closed trade read in a loop | 11 |
| Bar of a window read in a loop (high, low and volume) | 40 |
| Value of an array read in a loop | 7 |

## What you don't have to change

- **A long window in a built-in function.** `ta.highest`, `ta.lowest` and
  `ta.sma` cost the same with a long window as with a short one. The fast script
  of pattern 2 calls all three: it takes 3,930 ns a bar with a length of 20 and
  3,830 ns with a length of 2,000.

## How this was measured

Intel Xeon Platinum 8375C, PineForge 2.0.0, 1,000,000 one-minute bars of a
market that trades around the clock. Three rows have fewer bars, because their
slow form takes long: 250,000 for 2,500 closed trades and for 4,200 levels, and
100,000 for the length of 2,000. The two scripts of a pair ran in turns, three
rounds each; the tables give the middle value. The time is that of the run
alone, without converting, compiling and reading the price file.
