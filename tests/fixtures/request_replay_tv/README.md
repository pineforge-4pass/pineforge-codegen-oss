# TradingView readings for request replay and assigned selections

## R-A: Helper history in a counted loop (#555)

On 2026-12-02, this rule was measured on TradingView with owned synthetic scripts.

The helper `f(x) => x[1]` is called three times on a bar inside the `if`
branch of `for i = 0 to 2`. That branch runs every other bar. All three
calls return the argument of the last call on the previous bar on which
the helper ran. The helper's history is indexed by bar and carried forward.
A call within a bar does not advance history, so no call sees an earlier
call on the same bar. When the helper is not called, the wrapping function
returns `na`. On every bar read, calling `g()` through `request.security`
on the chart's own symbol and timeframe gave the same value as calling
`g()` on the chart.

**Not covered:** `while` loops, nested loops, `break` or `continue`, offsets
deeper than `[1]`, calls on consecutive bars, a different requested
timeframe or symbol, or a helper with more than one history read.

## R-B: Stores in assigned selections read by a request (#517)

On 2026-12-01, these refusals and controls were measured on TradingView with owned synthetic scripts.

In the forms read here, TradingView refused at compile time a `:=` store
in an arm of a value-returning top-level `if` or `switch` when a function
evaluated by `request.security` read the stored variable. The read used
`str.length(txt[2])`.

Seven forms produced `CE10098`, "Void expression cannot be assigned to a
variable", at the first value-selecting block: `5:1-9:14` for most,
`5:1-9:17` and `5:1-10:14` for two longer forms. One form produced
`CE10173` at `5:1-9:14`: the first store was in a `k := if` reassignment,
the second in an `x = if` declaration, and the script plotted the
selection holders. A plain declaration and a `varip` declaration were
refused the same way.

The same store in a value-returning `if` compiled without `request.security`.
The script also compiled when the requested function did not read the
stored variable.

**Not covered:** Whether the `[2]` offset is needed, a store inside the
selection evaluated by `request.security` itself, or the exact end columns
of the spans (the reported end columns are unreliable).

## R-C: Void arms in assigned selections (#560)

On 2026-12-01, these refusals and controls were measured on TradingView with owned synthetic scripts.

An `if` or `switch` with all void arms (such as `log.info(...)` calls)
assigned with `=` produced `CE10098`: `3:1-6:29` for a top-level `if`,
`3:1-5:32` for a `switch`, and `4:5-7:33` for an `if` in a function body.
The same all-void `if` assigned with `:=` to a declared `var int` produced
`CE10173` at `4:1-7:29`. An arm returning void and another returning a value
produced `CE10235`.

An arm with a `:=` store, a void call statement or a local declaration
before its value compiled. So did `n := if` with a store in an arm.

**Not covered:** Void arms in method bodies, nested selections or
ternaries, or void built-ins other than `log.info`.

## R-E: Chart TA length reassignment (#554)

On 2026-12-01, compile acceptance was measured on TradingView with owned synthetic scripts.

TradingView compiled `int len = 14`, `x = ta.sma(close, len)`,
`len := 20`, then `plot(x)` without a diagnostic.

**Not covered:** Which length TradingView applies, other TA functions,
a `var` declaration, or reassignment inside a branch.

## R-F: Two stores in a requested context (#537)

On 2026-12-01, compile acceptance and this value rule were measured on TradingView with owned synthetic scripts.

The strategy with `plot(v)` as its only output compiled. The `CE10173`
refusal noted in #537 came from the variant that also plots the selection
holders, the refused form in R-B.

With lookahead and gaps off, a 240-minute request on a 15-minute chart
evaluates both stores once per 240-minute bar in the requested context,
in source order. After each 240-minute bar, the string holds that bar's
close as a string if the bar rose, `"down"` if it fell, and its prior
value if it was flat. On the first chart bar of a period, the requested
value is the helper's result on the last closed 240-minute bar. This
rule held for every period read.

**Not covered:** Lookahead or gaps on, offsets other than `[2]`, other
timeframes or symbols, or the single-store and no-offset controls.

## R-G: One request for a store and the assigned value

On 2026-12-23, this was recorded on TradingView with an owned synthetic script.

Both arms of a top-level `float chosen = if close > open` store the same
variable with `:=` and end in a value. One request reads both, the stored
variable and `chosen`, in a tuple, and the script reads both on the chart as
well. TradingView compiled and ran it, although R-B refuses such a declaration
where a request reads the stored variable alone.

With lookahead and gaps off, a 60-minute request on a 15-minute chart gave for
both of them the values of the last closed 60-minute bar, on every one of 191
orders: what the same `if`, written as two functions, gave in another request.

**Not covered:** A `:=` in place of the declaration, a declaration without a
type, a `switch`, a store in one arm only, or two requests that read one of
them each.
