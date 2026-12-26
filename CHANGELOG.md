# Changelog

Release notes for `pineforge-codegen`. From 1.0.0 on, versions of codegen and
[`pineforge-engine`](https://github.com/pineforge-4pass/pineforge-engine) are
supported as exact pairs; on the 0.x line they are independent. See the
[pairing rule](README.md#engine-pairing).

## Release note policy

- Keep a section for each released version, including prereleases. Use the exact
  tag version and release date when published; leave a planned release marked
  **Unreleased** until its tag exists.
- Summarize changes users can observe: the Python and JSON contract, emitted C++
  and engine requirements, support or warning changes, packaging, and security
  fixes. Link the merged pull requests that supply each change.
- Call out migration steps and compatibility limits explicitly. A pair change
  requires regenerated C++ and relinked strategy libraries, even when the C
  ABI number is unchanged.
- Draft from merged changes since the previous release tag, then verify against
  the release commit. A prerelease note describes changes since the preceding
  prerelease or stable tag; the final stable note consolidates the series.

## Unreleased

- **Where a script that you convert again gives another result than with 2.0.2.** The lines below say each in full.
  - Refused now: a request in a loop whose expression itself reads what the loop has changed above it in a list, a map, a matrix or a field (`PF-E3130`).
  - Stopped now on a bar: the text of an earlier array or matrix that isn't there yet, as in `str.tostring(a[1])`.
  - A request for one function of the script's own that reads a `var` or a variable that no block has written.
  - A request in one arm of an `if` or a `switch`, if another arm changes what the request uses, by itself or through a line above the block.
  - A request for what a line worked out of a variable, if a later line changes that variable.
  - A request with an indicator that the script doesn't read on every bar, such as an average that `?:` chooses, or with one over a function of several lines.
  - A request that builds on another one in its function, if the call decides what the other one asks for.
  - Objects and arrays that a request gives: what the script writes into them stays until the next value, also with several symbols or timeframes in turn, and `na()` of an array is true until the request has its first value.
  - `chart.point.now()` in a request: the number of the bar.
  - `na()` of `color(na)` without a type in front.
  - The sign of a whole number's zero, in a text and as a divisor: `1 / -n < 0` is true for a zero `n`.
  - `timestamp()` before 15 October 1582, and so with a year that is missing.
  - Texts alone: a number under a pattern without a point, whole numbers in a list that goes through a function without types, and what a dot in the pattern of `str.match()` takes.
- Changed: A request in a loop is refused with `PF-E3130`, as on TradingView (CE10052), wherever its expression itself reads what the loop has changed above it. That was so for a variable. It is so now for a list, a map, a matrix and a field, too, as in `kept.size()` after `kept.push(i)` or `own.count` after `own.count += 1`; for a variable that an arm of an `if` or a `switch` ahead of the request's own arm changes; and for a name that takes its value from the variable ahead of the change, as `own` after `own = count` and `count += 1`. 2.0.2 gave a value with a warning there (`PF-W3021`, `PF-W3020`, `PF-W3017`), or refused the script in other words. Work the value out in a function that has the loop inside it, and ask the request for that function.
- Changed: The text of an earlier array, as in `str.tostring(a[1])` or `str.format("{0}", a[1])`, now stops the run on a bar where there was no array yet, as TradingView does: "Cannot call array methods when id of array is na." 2.0.0 wrote `NaN` there. Ask first, as in `na(a[1]) ? "" : str.tostring(a[1])`. The text of an earlier matrix stops the run there, too ([#812](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/812)).
- Fixed: a request for one function of the script's own, and nothing else, has the value worked out on the requested bars again, as on TradingView, if the function reads a `var`, or a variable that no block above the request writes. The same goes for a function that calculates with such a variable or calls another one that does. With `var float total = 0.0`, `total += close` and `sum() => total`, `request.security(syminfo.tickerid, "60", sum())` gives the hour's sum. 2.0.0 and 2.0.2 gave the value of the chart's bar, as if there were no request, and said nothing; 1.16.0 was right. Trades can change with this. In those versions write the variable itself, or the calculation, into the request, as in `request.security(syminfo.tickerid, "60", total)`: that is right in all of them. One kind keeps the chart's value, as on TradingView: a function of one expression that reads nothing but variables without `var` which an `if` or a loop has written above the request.
- Fixed: a request in one arm of an `if` no longer has what only another arm writes, as on TradingView. With `x := 50.0` in the first arm, `request.security(syminfo.tickerid, "60", x)` in the second one gave 50 in each hour in which the first arm's condition held, in every version and without a word. It has `x` as it was above the block now, and so has a request in an arm of a `switch`. Trades can change with this. And where a function in a request reads what the lines above the request in its block write, these lines run on each requested bar, as for a variable that the request names: `reads() + 1.0` with `reads() => total` below `total += close`. They ran only in the hours in which the condition of the block held, and `PF-W3020` said that the value can differ.
- Fixed: a request in one arm of an `if` or a `switch` no longer has what another arm writes through a line above the block, as on TradingView. With `var float total = 1.0` and `before = total` above the block and `total := 50.0` in the first arm, `request.security(syminfo.tickerid, "60", before)` in the second one gave 50 once the first arm's condition had held in an hour, in every version and without a word. It gives 1 now. What a line above the request in its own arm writes reaches `before` with each next hour, also where the condition doesn't hold there. The same goes for a line that calculates, calls a function or an indicator, or reads the bar before, and for a request in a function that the arm calls. Trades can change with this.
- Fixed: a request for what a line worked out of a variable, before a later line changed that variable, now has the value that the first line gave, as on TradingView. With `float size = 7.0`, `twice = size * 2` and then `size := close`, `request.security(syminfo.tickerid, "60", twice)` gave twice the close of the hour, in every version and without a word; it gives 14 now. With `broke = close > top` above `top := math.max(top, high)`, a request for `broke` was never true. The same goes for a line that calls a function or an indicator, or that asks a list for its size. A plain copy, as `before = size`, was right. Trades can change with this.
- Fixed: An indicator in a request sees each variable of the script as the lines above have left it. After `size := close * 2.0`, `request.security(syminfo.tickerid, "60", ta.sma(given(close), 1))` had `size` as it was one requested bar before, if `given` was a function of several lines that read `size` in its last line before the result or inside an `if` or a loop. And an indicator in a line such as `total := ta.cum(close + size)` counted each requested bar twice. Both gave wrong values without a message, in 1.16.0 too. A script that has neither gets the same C++ as before.
- Fixed: An indicator in a request counts each bar on which its own line runs, however seldom its value is read. With `ma = useEma ? ta.ema(close, 9) : ta.sma(close, 9)`, `request.security(syminfo.tickerid, "60", close > open and close > ma)` had an average of only those hours that closed above their open, because no other hour reads `ma`. The same went for a variable from a function of several lines that ends in an indicator, and for an indicator in an argument that the function doesn't always read. An indicator that itself stands behind a condition, over a `var` or over a function of several lines, counted too many hours instead. All of this gave wrong values without a message, in 1.16.0 too. An indicator by itself on the line of a variable was right.
- Fixed: A request that builds on another one in its function has the value of its own bars also where the call decides what the other one asks for. In `kept(string frame)` with the lines `opened = request.security(syminfo.tickerid, frame, open)`, `var float total = 0.0`, `total += nz(opened)` and `request.security(syminfo.tickerid, "60", total)` the last one gave the sum that the chart had, with the warning PF-W3017. Without `var`, as in `opened := nz(opened)`, the script was refused (PF-E3113). A third request that builds on the second one was the chart's in the same way. And whatever only the script's own lines know, such as `barstate.isfirst`, was the chart's in a function that makes two such requests. The warning is left where a loop around the request changes the variable, behind a chain of more than five requests, and in a method whose lines call another method.
- Fixed: What the script writes into a field of an object that `request.security` gave, or of an object inside it, stays there until the request's next value, as in Pine. In 2.0.0 the chart got a new object on each of its bars, so `asked.seen += 1` gave 1 on every bar instead of 1, 2, 3 and 4 in each hour of a chart of 15 minutes ([#867](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/867)).
- Fixed: One line that asks `request.security` for an object on several symbols or timeframes in turn, as in a loop, keeps one object for each of them, as in Pine. Each turn had a new object, so what the script wrote into it was gone at the next one. Objects with a member of an enum, a point or an array of objects were refused there (`PF-E3131`).
- Fixed: `na()` of an array that `request.security` gives is `true` until the request has its first value and, with gaps, on each bar without a new one, as in Pine. It was `false`, so a script with `if not na(levels)` read an empty array on its first bars, and `levels.first()` stopped the run there. Asking for `levels.size() > 0` works as before.
- Fixed: `chart.point.now()` in the expression of a `request.security` has the number of the requested bar, as `bar_index` has there. It had the number of the chart's bar; its time and its price were right.
- Fixed: After `value = color(na)` or `value = color(x = na)`, without a type in front, `na(value)` is true, as in Pine. It was false. The same goes for such a variable in a function, for `?:` with `color(na)` in an arm, and for `array.from(color(na), color.red)` ([#867](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/867)).
- Fixed: `str.format()` and `log.*()` now show the sign of a whole number's zero as TradingView does, whatever holds the number on its way there. A rounded number and a remainder keep the minus sign in an `int` variable, a field, a list and a function: after `int m = math.round(x - 0.4)` with a zero `x`, `str.format("{0}", m)` is `-0`. With a zero `n` it is `-0` for `math.floor(-n)` and `math.ceil(-n)`, too, and `-∞` for `1 / -n`. 2.0.0 wrote `0` and `∞`. `int(x)` of a number between -1 and 0 is always `0`; 2.0.0 wrote `-0` where `x` could be missing. `str.tostring()` writes no sign, as before ([#867](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/867)).
- Fixed: A number divided by `int(x)` of an `x` between -1 and 0 goes to infinity with its own sign, as on TradingView: with `x = -0.4`, `close / int(x) > 5` is true. Where `x` could be missing, 2.0.0 divided by a minus zero, and the comparison was false ([#867](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/867)).
- Fixed: One divided by a whole number's minus zero is minus infinity in a decision, too, as on TradingView: with a zero `n`, `1 / -n < 0` is true, and so is `1 / m < 0` after `int m = math.round(x - 0.4)` with a zero `x`. Both were false in 2.0.0. There `1 / m < 0` after `int m = -n` became true when `str.format()` or `log.*()` showed `m`, so a line for the log could change a trade ([#867](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/867)).
- Fixed: `timestamp()` counts a date before 15 October 1582 by the calendar of that time, as TradingView does. A script comes to such a date where the year is missing, as `year[1]` is on the first bar: that is the year 0, and the moment was two days too late there. A year from 1583 on gives the same moment as before, and `year()` and the other readers of a time stay as they are.
- Fixed: A number under a pattern without a point is no longer rounded to a whole one first where the pattern has an exponent, a per mille sign or a text, as on TradingView. `str.tostring(0.7, "#E0")` is `.7E0` now, not `.1E1`; 0.0678 under `#‰` is `68‰`, not `0‰`; -0.3 under `0 lots` is `-0 lots`, not `0 lots`; and a zero under `#E0` is `E0`, not `0E0`. Only the text changes, no trade.
- Fixed: `array.join()` and `str.format()` write whole numbers without decimals also in a function whose parameters have no type, as in Pine. With `shown(l) => array.join(l, ",")` and `counts = array.from(1, -2)`, `shown(counts.abs())` is `1,2`; it was `1.0,2.0`. The same goes for the list that such a function makes, as with `pair(a, b) => array.from(a, b)`. If another call gives the same function decimals, such a list is still written with decimals: write a function for each kind ([#867](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/867)).
- Fixed: One dot in a pattern of `str.match()` takes a whole emoji, as on TradingView, and so do a set in brackets and a repeat. A dot took one half of it, so `.up` found `up` with half of the emoji that stands in front of it. `str.length()` counts an emoji as two, as before.
- Added: An object that `request.security` gives can hold a member of an enum or a `chart.point`, and a list, a matrix or a map of points, as in `Spot spot = request.security(syminfo.tickerid, "60", Spot.new(chart.point.now(close), close))`. Such a script was refused (`PF-E3131`). `request.security_lower_tf` gives objects with an enum, too. And a request can give a tuple with a point that `?:` chooses; the C++ of that did not compile.
- Added: An object that `request.security` gives can hold an array of objects, as in `Row row = request.security(syminfo.tickerid, "60", Row.new(array.from(Leaf.new(close), Leaf.new(open))))`. Such a script was refused (`PF-E3131`). The objects in that array can hold numbers, bools, texts, colors, points, members of an enum, arrays, matrices, maps and objects with such fields, and the script can leave the array `na`.
- Added: `request.security` can give an array of objects that a function or a line of the script keeps on the requested bars, as in `array<Leaf> leaves = request.security(syminfo.tickerid, "60", keep())`, by itself and in a tuple. What the chart puts into the array, or writes into one of its objects, stays there until the request's next value, as on TradingView. Such a script was refused. The objects can hold what those in an array inside a requested object can.
- Fixed: An object that `request.security` gives can have `na` in a field in place of an array, or of an array of objects. Such a script was refused (`PF-E3131`), also where only another object of the type had `na` there, or its C++ didn't compile. The field is `na` on the chart, too, and an empty array stays an empty one. An array of objects by itself that can be `na` is still refused ([#866](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/866)).
- Added: A request with lines of its own can come to an object that `copy()` made and that holds a list. Such a script was refused (`PF-E3026`, `PF-E3054`) with the advice to write `new()` in place of `copy()`. As on the chart the copy holds the list of its original until its bar ends, here the requested one, and has a list of its own from the next bar on ([#866](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/866)).
- Added: An object that `request.security_lower_tf` gives can hold an array, a matrix or a map, as in `request.security_lower_tf(syminfo.tickerid, "5", Row.new(array.from(open, close)))`: the way to get a list from each of the finer bars. Such a script was refused (`PF-E2037`), and so was one with such objects in an array inside a requested object (`PF-E3131`). A point and a map whose keys are members of an enum are still refused in an object of finer bars, and so is a type that holds itself ([#866](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/866)).
- Added: `request.security_lower_tf` takes `ignore_invalid_timeframe = true` for an array of objects as well: where its timeframe is larger than the chart's, the array is `na` and the run goes on. Such a script was refused (`PF-E2037`). A tuple that the script writes itself still stops the run there, with the warning `PF-W1557` ([#866](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/866)).
- Added: A request in a loop can call a function that reads a variable which the loop has changed, as in `sum += request.security(syminfo.tickerid, "60", held())` with `held() => v`. It has the chart's value in each pass, as in Pine. 2.0.0 refused it (`PF-E3133`). A `var` is still refused there, as on TradingView, and so is a function that reads a price beside the variable.
- Added: A request whose expression changes a list or an object of the script can stand in four more places. On a line of its own such a request ran already; it was refused below a line that calls a function with such a request or holds one in a block, in a function that changes the thing itself ahead of the call, twice in one line of a loop, and with another request in its expression. A request that would miss a change is still refused: one whose function gives a `var` its first value, and one where a bar can pass by the function that changes the thing ([#866](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/866)).
- Changed: A loop that adds up the closed trades, such as `for i = 0 to strategy.closedtrades - 1` with `won += strategy.closedtrades.profit(i)`, no longer takes longer the more trades there are. In 2.0.0 it read every trade on every bar. Now it goes on behind the trades that it has read. That holds for every `for` loop whose passes read closed trades and variables with the same values as on the bar before, and change nothing but plain variables. Trades and values are unchanged. [The page on fast scripts](docs/faster-scripts.md#1-adding-up-all-closed-trades-on-every-bar) names the loops that still read all trades on every bar. Convert the script again to get it.
- Changed: A strategy with `calc_on_order_fills` takes less time over history. The converted script made a copy of all that it keeps at the end of every bar, and no calculation ever went back to that copy. Now it makes none there. Trades and values are unchanged. Convert the script again and build it with the engine of the same version, which copies only on a bar with a fill before its close.
- Fixed: A script that writes one variable or one field of an object thousands of times converts in a time that grows with its lines again. Each read looked at every line that writes. A script with 4,000 lines of `r += ...` took 98 seconds, now it takes 4; one that writes a field as often took 49, now 6. A function of 2,000 lines took 22, now 2. The C++ is the same ([#866](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/866)).
- Added for programs that read the catalogue of diagnostics: each warning and note has `visual_only`. It is `true` for the six about calls that only draw or alert, such as `plot`, and `false` for all others.

## 2.0.2 — 2026-12-25

- Released with engine 2.0.2, because the two are used as [pairs](README.md#engine-pairing) of the same version. No change in the converter.

## 2.0.0 — 2026-12-25

[#630]: https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/630

- Changed: C++ that this version generates compiles only with engine 2.0.0 or newer; with an older one the compile stops with a message that says so. Convert your scripts again and build them with the new engine.
- Fixed: `ta.ema` no longer gets the note `PF-W1505`. It said an EMA starts from its first value, which the engine stopped doing by default in 1.15.0.
- Fixed: `strategy.exit()` written by position now has `limit` in the sixth place and `loss` in the seventh, as on TradingView. They had changed places, so a limit price written there counted as a loss in ticks. The results of a script that writes its exits this way change; exits that give their levels by name stay as they were.
- Fixed: The arguments of a call are now worked out once each, before the function and from left to right, those given by name in the order of the parameter list, as on TradingView, on the chart and in a request. An argument whose parameter the function never mentions is not worked out. A script function that changes something, used twice in one call as in `f(q.pop(), q.pop())`, gave wrong values, and in a request the array lost one element for every place where the function read a parameter. In the `plot` functions, `fill()`, `hline()`, `bgcolor()`, `barcolor()`, `alert()` and `alertcondition()`, arguments given by name still run in the written order.
- Changed: A history read of a loop's own variable, such as `i[1]` in `for i = 0 to 5` or `x[1]` in `for x in list`, is refused with `PF-E5111`, as on TradingView ([#781](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/781)). The C++ of such a script did not compile in 1.16.0. The past of an operation on such a variable, as in `(x * 2)[1]`, is refused, too; 1.16.0 gave it the value that the last pass of the bar before had there.
- Fixed: A request whose expression reads a variable of the loop around it, such as `i` in `for i = 1 to 3` or `x` in `for x in list`, is now refused with a sentence (`PF-E3130`), as TradingView refuses it. In 1.16.0 the C++ of such a script did not compile. Write one request for each value ahead of the loop, keep the results in an array and read that in the loop. The same holds for a variable that the loop works out from such a one, such as `scaled = close * i`.
- Changed: A request in a loop whose expression reads a variable that a line of the loop above it changes, such as `v` with `v := close * i`, is refused (`PF-E3130`), as on TradingView. So is a call in the loop whose function makes a request that reads such a variable or is given it, and a request that reads a field, such as `box.count`, which a function called above it in the loop changes. 1.16.0 refused some of these scripts in other words, and gave the value of the chart, without a message, for a variable of a function. Work the value out in a function that has the loop inside it, and ask the request for that function. TradingView runs a request that only calls a function which reads the variable, and gives it the value of the chart; PineForge refuses that, too, with `PF-E3133`. Call the function in the loop itself, without a request.
- Fixed: A request in a loop now has the value from ahead of the loop, in every pass, for a variable that the loop changes only below the request, as on TradingView. With `m = total + close` above the request and `total += close` below it, `request.security(syminfo.tickerid, "60", m)` is the close of the hour in each pass. 1.16.0 gave a value of the chart, without a message.
- Changed: A request that reads a variable which a loop fills from another request is now refused with `PF-E3134`. 1.16.0 gave it the chart's value of an earlier bar, without a word. Put the loop into a function and request that function.
- Changed: A request in a loop that reads a list, a map, a matrix or an object which the loop keeps with `var` is now refused with `PF-E3054`. 1.16.0 gave it the chart's value of an earlier bar, without a word. Put the loop into a function and request that function.
- Changed: A request that reads a later bar is now refused (`PF-E3046`) also where a choice gives the negative offset, as in `total[true ? -1 : 1]`, or where a function that it calls ends in `total[-1]`. Without a word 1.16.0 gave the requested bar's own value for the first and `na` for the second. An offset counts back: write 0 or more.
- Changed: A request that a `// @pf-trace` comment asks for by itself, as in `// @pf-trace hour=request.security(syminfo.tickerid, "60", close)`, is now refused (`PF-E3135`). 1.16.0 recorded `na` for it, without a word. Give the request a variable in the script and trace that variable.
- Fixed: A time in milliseconds now keeps its full value wherever a script holds it: in a whole-number variable and its history, in an `int` array and as the result of a function. That goes for the time of a trade (`strategy.closedtrades.entry_time()`, `strategy.closedtrades.exit_time()`, `strategy.opentrades.entry_time()`), for `last_bar_time`, `time_tradingday` and `timestamp()`, and for the time that a drawing gives back, as in `label.get_x()`. PineForge cut such a time in some of these places, or gave `na` ([#725](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/725), [#791](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/791)).
- Fixed: A time or a bar number read from a trade that does not exist is now `na` wherever a script uses it: in a calculation, a variable, a `?:` or a call. `bar_index - strategy.opentrades.entry_bar_index(0)` gave a very large number while no trade was open, so a comparison with it could be true ([#791](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/791)).
- Changed: `strategy.risk.max_position_size`, `max_intraday_filled_orders`, `max_intraday_loss`, `max_drawdown` and `max_cons_loss_days` are now refused in a block or a function with `PF-E2097`, as on TradingView (`CE10188`). Write them at the top level of the script. 1.16.0 refused only `strategy.risk.allow_entry_in()` there.
- Changed: A value that changes from bar to bar, such as a price, is now refused with `PF-E2080` in a `strategy.risk` rule and as `oca_type`, as on TradingView (`CE10123`). Give it a constant or an input. 1.16.0 ran such a rule with the value of its bar.
- Changed: A word that Pine does not have in a `strategy.risk` rule, written or from an input, now counts as on TradingView: `strategy.risk.allow_entry_in()` stops the run with TradingView's sentence, and a loss limit with such a type has no effect. Use `strategy.direction.all`, `strategy.direction.long` or `strategy.direction.short`, and for a limit `strategy.cash` or `strategy.percent_of_equity`. 1.16.0 allowed both sides, and read the limit as an amount of money.
- Changed: `strategy.risk.allow_entry_in()` takes no side of an order: a script with `strategy.risk.allow_entry_in(strategy.long)` is now refused (`PF-E2095`), as on TradingView (`CE10123`). 1.16.0 took it for the long side and let no short trade in. Write `strategy.direction.long` or `strategy.direction.short`.
- Fixed: A missing count given to `strategy.risk.max_intraday_filled_orders()` or `strategy.risk.max_cons_loss_days()` now stays missing on every processor. On arm64 it became 0, and the run stopped.
- Fixed: A missing whole number given to `strategy.risk.max_position_size()`, `strategy.risk.max_drawdown()` or `strategy.risk.max_intraday_loss()` now counts as missing, as `na` does. It became a large negative number.
- Changed: The checked setters now ask the engine whether the settings are in use, so a change between the start of a run and its first bar is refused.
- Fixed: `currency = "USD"`, written as a text or held in a variable, now counts as the currency of a symbol that is priced in USD. A supplied conversion rate was still applied to such a symbol.
- Fixed: `request.currency_rate()` now follows TradingView for an account without a currency. Written in the call, `strategy.account_currency` then names no currency: the rate is `na` with `ignore_invalid_currency = true`, and the script stops without it. It gave 1. Name the currency in `strategy()`, as in `currency = currency.USD`, or ask for `syminfo.currency`. Two equal codes give 1; they stopped the run ([#826](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/826)).
- Fixed: A variable that holds the value of `request.earnings()`, `request.dividends()`, `request.splits()`, `request.financial()` or `request.currency_rate()` can now be read with a history inside `request.security()`: `base[1]` is its value one requested bar before. Such a script was refused. Inside a built-in function, as in `nz(base)`, the value is now that of the requested bar; it was one of the chart's, with a warning. So is what stands beside it, as `nz(f())` in `nz(f()) + base`. With lookahead or with gaps, in `request.security_lower_tf()` and in a request inside another one that holds for `request.dividends()`, also where the request has the call itself. For the other four such a value is refused there with `PF-E3125`, as is one of a calculation or a function in which they have a part. 1.16.0 converted some of these for `request.currency_rate()`, such as `nz(rate[1])` in `request.security_lower_tf()`.
- Fixed: `request.security()` that reads the value of `request.earnings()`, `request.dividends()`, `request.splits()` or `request.financial()` from a variable now gives the last value of the requested bar. It used to give the value from one chart bar earlier.
- Fixed: `request.earnings()`, `request.dividends()`, `request.splits()` and `request.financial()` written straight into `request.security()` or `request.security_lower_tf()`, or into a function that their expression calls, now give the value that they give out of a variable.
- Fixed: A request that takes its symbol or its currency from a variable or an input now has its value on the first bar of another request, too. With `account = strategy.account_currency` and `rate = request.currency_rate(syminfo.currency, account)`, `request.security(syminfo.tickerid, timeframe.period, rate)` stopped the run. The first value of `request.dividends()` and its kind was `na` there. The same went for a request with lookahead and for `request.security_lower_tf()`. A symbol or a currency that changes from bar to bar is now that of the requested bar; it was that of the chart bar before. Where only the script's own lines know it, as one out of a map, that first value is `na` ([#812](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/812)).
- Fixed: `strategy.oca.cancel`, `strategy.oca.reduce` and `strategy.oca.none` are now texts, as on TradingView. An input that offers them can set the `oca_type` of an order, and a text can be compared with them. Such a script did not compile. A missing or empty text means no group; any other word stops the run.
- Fixed: An exit called again with another `alert_message`, `alert_profit`, `alert_loss` or `alert_trailing` is now a new order, as on TradingView, so an exit that its group had cut gets all its units back. The converter dropped these texts; it now hands them to the engine. PineForge still sends no alert, and the new warning `PF-W1555` says so.
- Fixed: A text now has a history wherever it comes from: a parameter, as in `f(string s) => s[1]`, a call, as in `f()[1]`, a choice, as in `(up ? "a" : "b")[1]`, or the strategy, as in `strategy.position_entry_name[1]`. The C++ of the first three did not compile in 1.16.0, and the last one was the number 0.
- Added: The lists of live drawings (`line.all`, `box.all`, `label.all`, `linefill.all`, `polyline.all`) are now arrays like every other one. A script can copy, slice, search and change them, walk through them with `for ... in`, keep them in a variable or a field, and hand them to a function. Each reading gives a new array of the drawings that stand, so a change of it changes no drawing. `includes`, `indexof` and `lastindexof` also work on the script's own arrays of drawings; they compare the drawing itself, never its points. 1.16.0 refused `polyline.all` and most uses of the others.
- Fixed: A `linefill` now goes when the script deletes one of its two lines, as on TradingView. `na()` of such a linefill stayed false, and `linefill.all` still listed it. The oldest linefills are now taken away as the oldest lines are: `max_lines_count`, 50 by default, says how many stand, by a count of their own, and a line that goes by this count leaves its linefills standing. Two lines have one linefill: a second `linefill.new` for them, whichever line is named first, gives the one that stands. 1.16.0 never took a linefill away by a count, and made another one at every call.
- Fixed: The oldest polylines are now taken away as the oldest lines are: `max_polylines_count`, 50 by default, says how many stand. In 1.16.0 every polyline stayed.
- Fixed: A label made from a point with `xloc = xloc.bar_time` keeps the time of the point, and `label.get_x()` gives it back. A deleted `linefill` still names its two lines, and `na()` of a deleted `polyline` is true. In 1.16.0 the label had the bar's number or `na`, the two lines were `na`, and `na()` of the polyline stayed false ([#840](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/840)).
- Fixed: `str.trim()` of a text that is made while the script runs, or that comes from an input, now takes away plain spaces, tabs and line ends only, as on TradingView. It also took away the wide space of Chinese and Japanese texts, the non-breaking space and the other spaces of Unicode. A text that stands fixed in the script still loses those too: TradingView has the two rules. ([#841](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/841))
- Fixed: `math.abs`, `math.max` and `math.min` of whole numbers now count as whole numbers, also with an `na` or a quotient such as `n / 2` among them, so an `int` parameter of a script function takes their result. With a `float` among them the call is still refused (`PF-E2073`).
- Changed: A value of a type that TradingView refuses is now refused, too. An `int` variable takes no float, neither as its first value nor later: `int x = close`, or `n := close` and `n *= 0.5` after `n = 5`. A `float` variable takes no text, and a `bool` one no number as its first value and no float later. A `bool` field takes no number in `Type.new()` and no float later, a `float` field no bool, and a `bool` parameter of the script's own function or method no number. A built-in function takes no value of a kind that TradingView refuses there, such as a text for a length in `ta.sma(close, "a")`. A float and a bool can't be arms of one choice, and a text can't be added to the number of an indicator, as in `ta.cum(volume) + "x"`. 1.16.0 converted most of these without a word, and for the rest it wrote C++ that did not compile. An int divided by an int counts as an int: `n /= 2` is taken and gives 2.5. Write the conversion: `int(x)`, `x != 0`, `c ? 1 : 0` or `str.tostring(x)`. The code is `PF-E2107` for a variable or a field that is written, `PF-E2095` for an argument, and `PF-E2066` or `PF-E2063` for a choice or a sum ([#812](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/812), [#821](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/821)).
- Fixed: `syminfo.minmove`, `syminfo.pricescale` and the other whole numbers of the symbol are accepted as the step of a loop that counts in whole numbers. They were refused as a float step.
- Fixed: Of two functions of one name, `f(int x)` and `f(float x)`, a call with `syminfo.minmove` takes the `int` one, as on TradingView; 1.16.0 took the `float` one.
- Fixed: An `int` parameter of a script method now keeps a missing whole number however its argument is written, as that of a script function does: `holder.take(n + 1)` with an `na` in `n` passes `na`. It could arrive as 0.
- Fixed: Two functions or two methods of one name are now told apart by every parameter type: an array, a matrix, a map, a drawing, a table, a `chart.point` or a type of the script as well as a plain one. Every call used to reach the last definition, and the C++ did not compile. An imported library may have such names, too; it was refused (`PF-E4011`, `PF-E4026`). A call that no definition takes is refused with `PF-E2095`, and one that passes a value of unknown type to definitions of unlike types with `PF-E5112`, which names them. Of several that fit, a call means the first that no other one is narrower than, as on TradingView: an int is narrower than a float, a simple value than a series. The word `na` goes to a number, a text, a color or a bool before any other type. A script that converted and compiled before still does.
- Changed: The default of a parameter can no longer be a variable of the script, and the default of a parameter or of a type's field can no longer be a quotient of two written numbers, as on TradingView (`CE10132`, `CE10134`). With `size = 3`, the function `g(float x, int n = size) => x * n` is refused with `PF-E2087` if the script calls it, and so is one with `int n = 5 / 2`. 1.16.0 calculated with the value that the variable had on the bar of the call, and with 2.5 for `float n = 5 / 2`; an `int` field with that default got 2. Write the value itself, or give it at the call. A variable declared with `const` is still taken, and so is a sum or a product such as `60 * 1000`.
- Fixed: A parameter's default now reads the script's variable wherever the call stands. With `const int LEN = 3` and `g(float x, int n = LEN) => x * n`, a call `g(close)` on the chart took the `LEN` of the function around it in 1.16.0: `f(float LEN) => g(close)` gave ten times the close for `f(10)`.
- Added: More of a library written in Pine version 5 works in a version 6 script. Where the two versions differ, version 5's rules hold in it: two whole constants divide to a whole number, also through a parameter without a type, a length that changes keeps its first value, and the first of two arguments for one parameter counts. A bool can be missing there, also in a field of an object: `na(b)`, `nz(b, true)` and `b == false` see it, and a condition reads it as false. The library can call `request.*()` and read an earlier value of a written number, a built-in constant or a field. 1.16.0 refused such a library. Two things stay refused: the question whether a bool in an array, a matrix or a map is missing, and an earlier value of a field that holds one of these.
- Fixed: A function whose parameters have no types can now be called with a map of numbers and with a map of texts; 1.16.0 refused it (`PF-E2030`). It can be called with arrays of two types as well, and a method's parameter without a type can take an array, a matrix, a map, an object or a drawing, also beside a whole number in one call and a decimal in another. There the C++ of 1.16.0 did not compile, or a result with decimals was cut to a whole number. A copy that such a function makes of an array can be kept, as in `var y = list.copy()`, and has an earlier value, as `y[1]` behind `y = list.copy()`; 1.16.0 refused such a script (`PF-E5035`), or its C++ did not compile.
- Fixed: A function whose parameters have no types now takes the types of each call, as on TradingView, also where the value comes through another function, a variable or a default. With `s(x) => str.tostring(x)`, `g(y) => s(y)` and a call `s(5)`, 1.16.0 gave "2" for `g(2.5)` and "1" for `g(close > open)`. The value of the bar before follows the same rule, as in `f(x) => str.tostring(g(x)[1])`, also where two requests call the function. An object and a number can go through one function, and an object out of a `for ... in` loop can be handed to one. The warnings `PF-W2001` and `PF-W2002` and the refusal `PF-E2015` about such calls are gone. A variable declared in such a function can't be a text in one call and a number in another where the function keeps it or reads its earlier value: the script is refused at that line (`PF-E2113`). In 1.16.0 its C++ did not compile. A script whose functions need more than 64 MiB of C++ for all their types is refused at the call that needs one more (`PF-E0047`) ([#686](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/686)).
- Fixed: A function without parameter types that is called with a text and also with a number or a bool now gives each call its own kind of value, also through another function and out of a tuple that an `if` or a `switch` gives: with `before(x) => x[1]`, `before("a")` and then `before(close * 2)` give a text and a number. 1.16.0 could not build such a script.
- Fixed: A function without parameter types gives each call back its own number, also where another call hands it a true/false value. In a function that keeps a value, for example one with a `ta.*` call in it, 1.16.0 gave 1 for `f(c ? na : time)` after `f(close > open)`.
- Fixed: A function that reads an earlier value of a parameter without a type, such as `previous(v) => v[1]`, now takes what `ta.cum`, `ta.mom`, `ta.highest`, `ta.lowest`, `ta.percentile_nearest_rank`, `math.sum`, `math.avg`, `math.round`, `math.sign` or `ta.vwap` gives, also through another function: `relay(v) => previous(ta.cum(v))`. The same goes for a built-in whose value has the type of its argument, such as `math.abs`, `math.max`, `nz`, `fixnan`, `ta.change` and `ta.valuewhen`. 1.16.0 refused such a script with `PF-E2016`.
- Fixed: An empty symbol in `request.security` or `request.security_lower_tf` now means the chart's own, as on TradingView: `""`, a constant that holds it, or an input that starts empty. The run stopped there, because no feed has that name, and a request that is only plotted gave `na`.
- Fixed: A whole number in a tuple from `request.security()` is now `na` before the first requested bar and, with `barmerge.gaps_on`, on the bars between, as on TradingView; it was 0 there. A color in such a tuple is `na` there, too. A missing whole number that a function hands back in such a tuple stays missing, and `str.tostring()` of a true/false value from a tuple gives `true` or `false` instead of `1` or `0` ([#838](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/838)).
- Fixed: In a function that a request calls, the earlier value of a true/false variable is now false on the first requested bar when the script has a variable of the same name or when the function hands the value back in a tuple: `up[1] ? 1 : 0` gives 0 there. In 1.16.0 it gave 1 ([#863](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/863)).
- Fixed: In a tuple that is written in a request, as in `[price, confirmed] = request.security(syminfo.tickerid, "60", [close, barstate.isconfirmed])`, `barstate.isconfirmed` is false before the first requested bar has closed and, with `barmerge.gaps_on`, between two of them, as on TradingView. 1.16.0 had true there.
- Fixed: A yes or no of the bar before the first one is false in a comparison as well, as on TradingView: on the first bar `ta.crossover(close, open)[1] == false` is true. In 1.16.0 it was not.
- Fixed: `[a, b] = request.security(...)` in a block now compiles for a symbol whose bars the run does not have, and the run stops, with the request named, where one of the values is read. The C++ of such a script did not compile. For a symbol taken from a list, 1.16.0 gave the chart's own values without saying so. At the top of a script, too, each name of such a request now has the type of its value: after `[price, name] = request.security(symbol, "60", [close, syminfo.ticker])`, `name` can go to a `string` parameter. The C++ of 1.16.0 did not compile there ([#821](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/821)).
- Fixed: `str.match()` now gives the whole match, as on TradingView, for a text with more than 128 different characters outside ASCII, too. It gave the part of the pattern's first pair of brackets ([pineforge-engine#1786](https://github.com/pineforge-4pass/pineforge-engine/issues/1786)).
- Fixed: Every function of a matrix of numbers now also takes a matrix of whole numbers. Both call forms take the matrix from any place: a variable, a field, an element or the result of a call, as in `matrix.det(obj.m)` and `matrix.det(make())`. `matrix.mult` by an array gives an array with one element for each row. 1.16.0 refused such calls (`PF-E5002`, `PF-E5031`, `PF-E1063`). A matrix of another type is refused with `PF-E2095`.
- Fixed: The array of `ta.pivot_point_levels()` can now be handed to a function that takes an array. The C++ of such a script did not compile.
- Fixed: The keys and the values of a map, such as `m.values()`, can now be handed straight to a function or a method of the script that takes an array. The C++ of such a script did not compile.
- Fixed: `includes()`, `every()` and `some()` on the keys or the values of a map, on a row of a matrix and on the parts of `str.split()` now print `true` or `false`, as in `str.tostring(m.values().includes(2.5))`. 1.16.0 printed `1` or `0`.
- Fixed: A script can now have a variable named `mktime` or `timegm` and call `timestamp()` with a year, a month and a day. The C++ of such a script did not compile.
- Fixed: A type of the script may now be called `Trade`. The C++ of such a script did not compile in 1.16.0 ([#646](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/646)).
- Fixed: A method can now be called on the result of a chain of calls, as in `make().inv().get(1, 1)` or `line.new(0, 5.0, 1, 7.0).copy().get_y2()`, and on the results of `matrix.get()` and `ta.pivot_point_levels()`. The C++ of such a script did not compile. A missing whole number read with `matrix.get(m, i, j)` now stays missing; it could become -2147483648. So does one that a method reads from a map whose key is not there. What a method gives on an expression, as in `(close - open).reading()`, keeps its type; a field or a size read from it was refused.
- Fixed: `bar_index` in a request now also counts the requested bars when only the run finds that the symbol is the chart's own: an input left empty, a `?:` that picks the chart, or the chart's ticker id written out. It took the chart's index instead.
- Fixed: An infinite index, row or column now stops every call of an array or a matrix with TradingView's words, such as "In 'array.insert()' function. Index 2147483647 is out of bounds, array size is 3." A missing index in `array.set()` writes nothing, `array.get()` gives `na` at one, `matrix.get()` gives `na` at a missing row or column, and the run goes on. 1.16.0 stopped at both kinds of index of an array, and at both kinds of row in `matrix.get()` the program crashed ([#789](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/789)).
- Fixed: `matrix.new` without a third argument makes a matrix of missing values, as on TradingView. Its number cells held 0, so a cell that a script had not filled yet counted as a 0. A bool cell stays `false` ([#807](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/807)).
- Fixed: `matrix.fill` with a range now fills only that part, as on TradingView: `matrix.fill(m, 1.0, 1, 3, 0, 1)` changes rows 1 and 2 of column 0. It filled the whole matrix. A range that is empty or reaches out of the matrix stops the run ([#854](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/854)).
- Fixed: A faulty pattern in `str.format()` now stops the run with TradingView's message, such as "Unmatched braces in the pattern." So does a text under `{0,number}` or `{0,date}`. The same holds for `log.info()`, `log.warning()` and `log.error()` with arguments. The pattern or the text was printed as it stood ([#798](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/798)).
- Fixed: `str.format()` and the `log.*()` functions with arguments now print dates, times and halves as TradingView does. `{0,date}` and `{0,time}` write a time in UTC, a half goes to the even digit (`1.25` under `#.#` is `1.2`), an infinite number is `∞`, and a placeholder without its argument is its number in braces. Dates and times were printed as the pattern had them, a half went up, and an infinite number was `NaN` ([#798](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/798)).
- Fixed: The values of `log.info()`, `log.warning()` and `log.error()` can now be given by name, as in `log.info(formatString = "close {0}", arg0 = close)`. 1.16.0 wrote `close {0}` as it stands. With a name from `arg2` on, or with `arg1` without `arg0`, the text still stands as it is written, and the new warning `PF-W1558` names the call.
- Fixed: `str.format()` takes its first two values by name in the same way, as in `str.format(formatString = "close {0}", arg0 = close)`. 1.16.0 wrote `close {0}` as it stands.
- Fixed: `str.tostring()`, `str.format()` and the `log.*()` functions now write every digit a number needs, up to 17, however many places the pattern has; they stopped after 16. `str.tostring(x)` without a pattern rounds its tenth place by the number's exact value, and an exact half goes to the even digit. It writes a number from 10^21 on with an exponent, `1E21`, and one of 10^-21 and less, `1E-21`, which was `0`. It ends large whole numbers in zeros where TradingView does. An infinite number is `NaN`, but `NaN%` with `format.percent`, `NaNT` with `format.volume`, and `Infinity` or `-Infinity` with `format.mintick` ([pineforge-engine#1767](https://github.com/pineforge-4pass/pineforge-engine/issues/1767), [#643](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/643)).
- Fixed: The named formats of `str.tostring()` write what TradingView writes. `format.percent` has two places: 50.00%, not 50%, and `NaN%` for a missing number. `format.volume` has up to three places from a thousand on: `1.005K`, not `1.01K`. `format.mintick` has as many places as the symbol's price scale, when the run supplies one as `pricescale` in `syminfo_metadata`: on a tick of 0.1 and a scale of 100, 1.5 is `1.50`, not `1.5` ([pineforge-engine#1772](https://github.com/pineforge-4pass/pineforge-engine/issues/1772)).
- Fixed: A number pattern is read whole, as TradingView reads it: text and quotes around the digits, zeros in front of the point, the size of a group, a second half for numbers below zero, `%` and `‰` anywhere, an exponent. Places behind a text go on counting, and the text moves to the end: `1.5` under `0 0` is `02 `. Only `#`, `0`, `,`, the point and one `%` counted, and the rest was dropped. With a `%` in the pattern the number's exact value is rounded: 0.01005 under `#.##%` is 1%, not 1.01%. An empty pattern, `str.tostring(x, "")`, isn't the same as none: it groups the digits and writes every place ([pineforge-engine#1772](https://github.com/pineforge-4pass/pineforge-engine/issues/1772)).
- Changed: A number pattern that TradingView refuses now stops the run with TradingView's message, in `str.tostring()`, `str.format()` and the `log.*()` functions. 1.16.0 printed a number there. In such a pattern a `#` stands behind a `0` in front of the point (`0#`), a `0` behind a `#` after it (`#.#0`), a comma without a place behind it (`#,`), a second point or percent sign, a quote that stays open, or a capital `E` right behind the places without a `0` after it. Write `#0` for `0#` and `0.0#` or `0.00` for `#.#0`; put a text in quotes and write an apostrophe twice: `0.00'EUR'` for `0.00EUR`, `0 o''clock` for `0 o'clock`.
- Fixed: `array.join()` writes a float with the digits it needs, as TradingView does: `1.5|2.0`, not `1.500000|2.000000`. An infinite number is `Infinity`; it was `NaN` ([#833](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/833)).
- Fixed: `array.join()` and `str.format()` write the list that `array.abs()` makes of whole numbers as whole numbers, `1,2`, as on TradingView. `array.join()` wrote `1.000000,2.000000` in 1.16.0.
- Fixed: `array.join()` and `str.format()` write each number of a list of whole numbers without its fraction, as TradingView does: `1,1` for `array.from(1, 3 / 2)` and `-1,0,1` for `array.standardize()` of 1, 2 and 4. The same holds for `matrix.eigenvalues()` and for a row of `matrix.inv()`. The numbers themselves keep their fractions.
- Fixed: What `abs()`, `standardize()`, `inv()`, `pinv()` and `eigenvectors()` make of whole numbers goes into a variable or a field for whole numbers, as on TradingView, and keeps its fractions. The C++ of `array<int> x = sizes.abs()` did not compile in 1.16.0.
- Fixed: `str.format()` now shows the minus sign of a zero that the script works out, as TradingView does: with `x = close - close`, `str.format("{0}", -x)` is `-0`, not `0`. A list made by `array.from()` has none in front of its first other value: `array.join(array.from(-x, x), "|")` is `0.0|0.0`.
- Fixed: `str.tostring()` of an enum variable that is `na` gives an empty text, as on TradingView. 1.16.0 gave the title of a member: after `Mode mode = Mode.slow` and `mode := na` it was still "Slow mode".
- Changed: `str.format()` refuses a member of an enum, as TradingView does (`PF-E2095`). 1.16.0 wrote the member's number: `str.format("{0}", Mode.fast)` gave "0". Use `str.tostring()` for its title.
- Changed: `array.join()` without a separator now puts nothing between the elements, as on TradingView. 1.16.0 put a comma there. To keep it, write `array.join(a, ",")`.
- Added: `str.tostring()`, `str.format()` and the `log.*()` functions with arguments now write whole arrays as TradingView does, such as `[1.5, 2, 0.14]`, and `str.tostring()` a whole matrix, too, one row in each line. The C++ of such a script did not compile. An array of colors, drawings or objects is refused with `PF-E2095`.
- Added: `str.format()` now takes a text by a number, as in `str.format("{0,choice,0#none|1#one|1<many}", n)`. 1.16.0 printed the pattern itself.
- Fixed: Some array functions gave other values than TradingView, in 1.16.0 too. `array.percentile_linear_interpolation()` ran on below the smallest element for a small percentage (0 % of 2, 6, 14, 30 gave 0, not 2). `array.percentile_nearest_rank()` could take the next element. `array.sort_indices(order.descending)` left equal elements in ascending order. `array.binary_search_leftmost()` gave -1, not 0, when no element is smaller, and `array.binary_search()` gave another one of several equal elements. `array.percentrank()` could differ in the last digit ([#837](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/837)).
- Fixed: `array.min()` and `array.max()` with a rank choose among the elements that are there, and a rank past the last of them gives that last one. A rank outside the array and a percentage outside 0 to 100 stop the run, as on TradingView. `array.median()`, the ranked `array.min()` and `array.max()`, `array.standardize()` and the binary searches take an infinite element as a number ([#646](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/646), [#837](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/837)).
- Fixed: `array.every()` of an array without elements is false, as on TradingView; it was true in 1.16.0.
- Fixed: Array functions on numbers that lie close together gave other values than TradingView, in 1.16.0 too. `array.variance()`, `array.stdev()` and `array.standardize()` now take the mean of the squares less the square of the mean, as TradingView does: equal decimals such as three times 0.1 no longer get scores of 1 or -1 where TradingView gives 0 or `na`. `array.sum()` and `array.covariance()` set a running total within 1e-10 of zero to zero. `array.indexof()`, `array.lastindexof()` and `array.includes()` find a float at most 1e-10 away ([#842](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/842)).
- Fixed: `math.asin()`, `math.acos()`, `math.atan()`, `math.cos()`, `math.tan()` and `math.log10()` of a running script end in the digit that TradingView gives. A value worked out with one of them can change in its last digit ([pineforge-engine#1767](https://github.com/pineforge-4pass/pineforge-engine/issues/1767)).
- Fixed: What a script works out from constants alone has 16 places after the point in the running script, as on TradingView: `1.0 / 7.0` is 0.1428571428571428 there and `0.1 + 0.2` is 0.3. What counts is how the script writes it: `0.1 * 0.2 * x` is 0.02 times `x`, but in `0.1 * (0.2 * x)` the product of 0.1 and 0.2 keeps all its digits. The default of an input and a number nearer to zero than 0.001 keep all their digits. `math.log()` and eight like it end in the digit TradingView gives for a constant, and `math.rphi` is 0.6180339887498948. A price or a size worked out with such a constant can change in its last digit ([pineforge-engine#1767](https://github.com/pineforge-4pass/pineforge-engine/issues/1767)).
- Fixed: In `str.format()` the named forms of a time now print as on TradingView. `long` and `full` name the time zone, as in `10:13:20 PM UTC`. In `short`, `medium`, `long` and `full` the space in front of `AM` and `PM` is the narrow one (U+202F), so a comparison with a typed space is false; a pattern of the script's own, such as `h:mm a`, keeps its characters. A missing time prints as the first moment of 1970, such as `Jan 1, 1970`. A text that `str.format_time()` writes may be longer than 40,960 characters, as on TradingView. This needs the engine of the same release.
- Fixed: `timestamp(text)` now takes its text from a variable, an input, a list or a function, and reads it as TradingView does. It was refused unless the text stood in the call itself, and it knew few ways to write a date. A text made only of constants, also through functions, `switch`, `if` and tuples, but not through `str.format`, is read before the first bar, in nearly every way to write a date: `2024/02/01`, `Feb 1, 2024`, `3:04 PM`, `EST`; 31 April is 1 May. A text that can change is read on its bar. TradingView knows fewer forms there, and any other text gives `na` ([#812](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/812)).
- Fixed: A part of the date that is missing in `timestamp()` now counts as 0, as on TradingView: `timestamp(2024, month[1], 1)` on the first bar is 1 December 2023. 1.16.0 gave a moment more than five million years ahead.
- Changed: In `timestamp("01 Feb 2024 00:00+02:00")` the time zone is left out, as on TradingView; it moved the time before. This is only so when the zone stands directly behind the time and the month is given by its name. With a space in front of it the zone counts.
- Added: [Scripts that run fast](docs/faster-scripts.md), a page about ways of writing Pine that cost a lot of time. Each stands beside a faster one with the same trades, with both scripts and their times.
- Fixed: A very large number keeps its value, as on TradingView. A whole number of 2^64 or more counts as a float; it was refused. `int(1e19)` keeps its digits; 1.16.0 cut it. `var float lowest = 1e100` begins with that number; it began with 0.
- Fixed: A whole number that a division by zero makes infinite now stays infinite, as on TradingView, whoever reads it and wherever the script keeps it: in a variable of a function or a block, a `var`, an earlier value, a field, an array, a map, a matrix, a tuple, a loop's counter, a parameter or a function's result. It calculates like a float. With such a `shares`, `shares + 1` and `shares / 2` are infinite, `-shares` is minus infinity, `shares - shares` and `shares * 0` are `na`, `math.max(shares, 5)` is infinite, `math.min(shares, 5)` is 5 and `math.sign(shares)` is 1. `na(shares)` is true, and a comparison such as `shares > 0` goes by the sign, for a float, too. A sorted array has minus infinity in front of all numbers, plus infinity behind them and `na` last. A loop to such an end, as in `for i = 0 to shares`, goes on until something in it leaves it, and the loop time limit stops one that nothing leaves; 1.16.0 made no pass. A loop from such a start to a number goes on, too. Until now only a plain variable of the script kept the infinity, another use such as `strategy.close(qty = shares)` took it from all readers, and most calculations gave `na` ([#643](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/643)).
- Fixed: An infinite number now stays infinite in the past of a function's parameter, a float too, as on TradingView. With `earlier(float v) => v[1]`, `earlier(100 / (close - close))` gave `na`. The same goes for the past of a script variable that a function reads ([#853](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/853)).
- Fixed: A loop that counts whole numbers now makes one pass when its step is `na`, as on TradingView and like a loop that counts floats. It made none.
- Fixed: A `for` loop whose start, end or step is a missing whole number out of an array, a map or a matrix, or out of a function or a method of the script, now ends as on TradingView: it makes no pass with a missing start or end, and one pass with a missing step. With `na` in the array, `for i = starts.get(0) to 3` counted from the lowest whole number on, and 1.16.0 stopped the run with `loop time limit exceeded`.
- Fixed: A whole number that is still missing now counts as missing also where a later line gives it a fixed value. With `int level = na` above and `level := 3` below, `level < 5` was true between them, and `level + 1` was a large negative number.
- Fixed: A missing whole number now stays missing in more calculations, as on TradingView: in `nz()` when its replacement is missing, too; in `x + 1` when the script also reads `x[1]`; in a `?:` whose other arm is an `nz()`; as one of the numbers of `math.max`, `math.min` and `math.avg`; at the right of `matrix.mult`, `matrix.diff` and `matrix.sum`; and in a counter that starts as `na`, such as `bars := close > open ? 0 : bars + 1`, until it is first set. It counted as 0 or as about -2.1 billion there ([#836](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/836), [#844](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/844), [#847](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/847)).
- Fixed: Whole numbers now count as on TradingView in every variable, calculation, parameter and result: `100000 * 100000` is 10000000000, and `int(5000000000)` keeps its value. Past 2^53 a sum, a difference or a product is rounded as TradingView rounds it, in constants too, so a script that makes its own random numbers, such as `seed := (seed * 1103515245 + 12345) % 2147483648`, gets those of TradingView. 1.16.0 kept large numbers only where a time went in; everywhere else they were cut, and these random numbers differed from the second step on ([#850](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/850)).
- Fixed: A whole-number variable now keeps the fraction that a division gives it, as on TradingView, whichever operator writes it and wherever the variable stands: with `n = 5`, both `n /= 2` and `int half = n / 2` give 2.5, also in a function, in a block and in a `var`, and `int x = matrix.avg(m)` keeps its fraction. So do an element of an `array<int>`, a map or a `matrix<int>`, an `int` field or parameter, a part of a tuple, the number that `fixnan()` goes back to and the counter of a loop that starts at such a number. `int(n / 2)` cuts it. For a call such a value is still an `int`, so a function with an `int` parameter takes it, as in `add(bar_index / 2)`. 1.16.0 cut the value in many of these places, and refused such a call. The trades of a script that divides whole numbers can change.
- Fixed: A whole-number setting now keeps a value past 2147483647 when its default, its `minval`, its `maxval` or one of its `options` goes that far. In 1.16.0 `input.int(5000000000)` gave the script 705032704, and a typed number that large was refused even below a larger `maxval`.
- Fixed: A whole-number input whose default is `na` now stays missing until somebody sets it: with `n = input.int(na)`, `n + 1` is `na`. It was -2147483647.
- Fixed: A map and a matrix now keep whole numbers past 2147483647. In 1.16.0 a value past 2147483647, such as a time or a total volume, was stored there as 2147483647, with a warning, and `values()`, `row()`, `col()`, a loop over them and the product with an array gave it cut. A missing element of a `matrix<int>` is missing where it is read as a float, too, and `array<int> k = m.keys()` of a map with whole-number keys compiles.
- Fixed: A map and a matrix now hold a value of every type that an array holds. 1.16.0 refused a color, a line, a label, a box, a linefill, a polyline, a chart point, a table and an enum as the value of a map, and an enum as its key. In a matrix it took only the color of these, and refused a type with a map in it as well. `request.security` now takes a function whose tuple has a color, and `request.security_lower_tf` takes a text or a color alone; 1.16.0 refused both. A missing color in a tuple out of a function is `na`; in 1.16.0 it could be a number. The elements of a new array of tables are `na`, where 1.16.0 had 0.
- Fixed: After `b = a` both names now stand for one array while the bar runs, as on TradingView: what `b.push(1)` adds is seen through `a`. The same holds for an array read from a field of an object, for the parts of a tuple and for an array that a function gives back. From the next bar on each of them has an array of its own. In 1.16.0 such a change went into a copy, without a word. An array out of `request.security` stays one array until its next value comes: what the script pushes into it on one bar is there on the next one. In 1.16.0 it was gone.
- Fixed: What a script adds to a slice or removes from it now comes into the array behind the slice or goes from there, as on TradingView. After `part = a.slice(0, 2)`, `part.push(4)` puts the 4 into `a`, behind its first two elements. PineForge cut the slice loose at its first change of size, in 1.16.0 too: `a` kept its size, and from then on the two had elements of their own. The same happened when `a` changed its size. A slice now goes on showing the same places of `a`, whatever stands there. When `a` becomes too short for that, the slice has the places that are left, and `part.get()` of a place that is gone stops the run ([#816](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/816)).
- Fixed: A `varip` array of which the script makes a slice now keeps its elements when an order fill has the bar calculated again, as on TradingView, and a slice that is `varip` itself stays on it. What `array.set()` had written on that bar went back to the bar's opening, in 1.16.0 too.
- Fixed: In a function, a name for an array that it was given no longer writes into that array when it takes another one. With `y = a` and then `y := b`, the elements of `b` were copied into the caller's `a`.
- Fixed: A copy that nobody takes, such as `a.copy()` on a line of its own, now leaves the array as it is. In 1.16.0 the lines below it in the same block read a new, empty array instead of `a`; in a function the C++ did not compile. The copy of a `chart.point` had the same fault.
- Fixed: The arrays of `[closes, lows] = request.security_lower_tf(...)` can now be given to another variable and to a parameter without a type, and they have a history like every other array: `closes[1]` is the array of the bar before. The C++ of such a script did not compile in 1.16.0.
- Fixed: `request.security` can now give a tuple with a matrix or a `chart.point` in it, as in `[grid, n] = request.security(syminfo.tickerid, "60", f())` with a function that ends in `[m, 2.0]`. 1.16.0 refused such a script, and with the tuple written in the request its C++ did not compile.
- Fixed: `request.security()` can now give an array, a map, a matrix or a `chart.point` by itself, as in `pair = request.security(syminfo.tickerid, "60", array.from(close, open))`, and a text out of `array.join()`. The C++ of such a script did not compile in 1.16.0.
- Fixed: A function of the script can now be given the array of every request, also of one that reads another symbol or finds its timeframe during the run, as in `total(request.security_lower_tf(other, "5", close))`. The same goes for what `array.concat()` gives for an array without a name: `total(two(1.0).concat(more))`. The C++ of such a script did not compile.
- Changed: `array.slice()` and `array.fill()` now stop the run when the first place they name is behind the last element, as on TradingView. So both stop for an array without elements, also for the one that `request.security_lower_tf()` returns where the run has no bars that small; so does `a.fill(0)`: "In 'array.fill()' function. Index 0 is out of bounds, array size is 0." 1.16.0 ran on.
- Fixed: After `q = p` both names now stand for one `chart.point`, as on TradingView: what `q.price := 5` writes is seen through `p`, and through every array, every object and every function that holds the point. In 1.16.0 such a change went into a copy, without a word. `(p[1]).price` now works in a script that writes a field of the point, and reads the point as it is now; 1.16.0 refused it. A field that is given `na` or a missing whole number is now missing; it could hold a number.
- Fixed: The bar number that a point made with `chart.point.from_time` lacks, and the time that one made with `chart.point.from_index` lacks, is now `na` wherever it is read: in a variable, a calculation, a comparison or a function's result. In 1.16.0 `bar` was -9223372036854775808 after `int bar = p.index`.
- Fixed: In a function that `request.security` calls, a `for` or `while` loop can now keep state: an indicator such as `ta.ema` or `ta.obv`, a `var`, a local that is read with history, or a call of another function. The function runs on the requested bars as it does on a chart of that timeframe. Every pass of the loop writes a `var`. An indicator takes one sample for each requested bar, that of the last pass that calls it; `ta.valuewhen`, `ta.rising`, `ta.falling`, `ta.percentile_linear_interpolation` and `ta.percentile_nearest_rank` count every call. The conversion stopped with "request.security helper loops cannot hold ...". It still does where a request can't run the script's lines on its own bars.
- Added: A request in the expression of another request, and the one around it, can now read an earlier matrix or map, as in `(m[1]).get(0, 0)`, and hold any loop: one that ends at an indicator, as in `for i = 1 to int(ta.sma(close, 5))`, one over a list, one with a `varip` and one that makes a request. 1.16.0 refused such a script (`PF-E6062`, `PF-E3026`, `PF-E3030` to `PF-E3039`) ([#812](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/812)).
- Fixed: The timeframe of a request can come from an indicator, as in `request.security(syminfo.tickerid, volatile ? "60" : "240", close)` with `volatile = ta.atr(14) > 2`. It is now read on every bar, as on TradingView. Until now the choice of the first bar stayed for the whole run.
- Added: `request.security()` now takes all eight arguments of TradingView, by name and by place. With `calc_bars_count` a request reads only that many of the last bars of its series; `request.security_lower_tf()` does so, too. The number is a written one, an input or another value that is fixed before the first bar. Zero or less stops the run before its first bar (`RE10001`). Where every request of the chart's own symbol and timeframe has such a number and `strategy()` names no larger one, the whole script runs on that many of the chart's last bars; the largest of the numbers counts. The number in `strategy()` alone changes nothing. 1.16.0 refused `currency`, `ignore_invalid_timeframe`, `calc_bars_count` and a sixth argument by place.
- Added: `ticker.new()` gives the ticker id as on TradingView, and a request of it reads the bars of that symbol. PineForge has no bars for a `session`, an `adjustment`, a `backadjustment` or a `settlement_as_close` that the call sets: such a request gives `na` where its value is only drawn, and stops the run where an order needs it. `ticker.standard()` gives the symbol without such settings. 1.16.0 refused every `ticker.new()`. `ticker.modify()` of the chart's own id without such a setting is that id; 1.16.0 refused every one of these calls, too.
- Added: `request.security()` and `request.security_lower_tf()` now give their prices in the `currency` they name, for the chart's own symbol and for another one, at the rates the run was given. The currency can change from bar to bar. Without a rate the run stops where an order needs the price, and a price that is only drawn is `na`. 1.16.0 refused `request.security()` with a `currency`, and `request.security_lower_tf()` ignored it. `request.currency_rate()` now asks for the rate of any pair; 1.16.0 stopped the run for every pair but that of the chart and the account, also with `ignore_invalid_currency = true`, which now gives `na` for a pair without a rate. The capabilities receipt sets `fx_curve` for both.
- Added: The symbol of a request can now change from bar to bar, as on TradingView, and so can the timeframe, the currency and `ignore_invalid_symbol`, also where a method, a variable that is written again or a text that the script puts together gives them. Each combination keeps bars, indicators and history of its own. A symbol without bars for that timeframe stops the run where an order needs the value. In 1.16.0 the run stopped where it read the value of a symbol that changes.
- Fixed: A request that is only drawn and whose symbol a variable takes later, as in `var string sym = na` and then `sym := syminfo.tickerid`, now shows the chart's bars from the first bar on, as on TradingView. In 1.16.0 it was `na` on every bar. A request whose symbol stays `na` shows the chart's bars, too.
- Added: The id of a request can now choose its candles, as in `useHA ? ticker.heikinashi(id) : id`, also from bar to bar. The run stops where the chosen candles can't be had, for example those of another symbol.
- Fixed: `ticker.inherit()` now hands on the candles of its first id, as in `ticker.inherit(ticker.heikinashi(syminfo.tickerid), syminfo.tickerid)`. A request of that id read the ordinary candles in 1.16.0, without a word ([#739](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/739)).
- Fixed: A request inside another request now runs on the bars of the outer one, as on TradingView. With `before() => request.security(syminfo.tickerid, "", close[1])`, the call `request.security(syminfo.tickerid, "60", before())` gives the close of the hour before. 1.16.0 worked the inner one out as on the chart, and stopped the run where it asked for Heikin-Ashi candles. With `dynamic_requests = false` in `strategy()` TradingView evaluates each request on its own, so there the inner one still asks for the chart's symbol and timeframe, as in 1.16.0.
- Fixed: A request inside another request can now read a part of an indicator's tuple, or a variable that a line with an indicator writes: `request.security(id, "60", request.security(id, "240", middle))` after `[middle, upper, lower] = ta.bb(close, 20, 2)`. Such a strategy did not compile.
- Fixed: A request can now read the past of a text out of a tuple that another request in the same function, block or loop gives, such as `word[1]` after `[word, n] = request.security(syminfo.tickerid, "30", [str.tostring(close), 1])`. In 1.16.0 such a strategy did not compile where a loop holds both, and in an `if` the value was wrong.
- Fixed: Where a request inside another one names no symbol of its own, it has the symbol and the candles of the outer one, as on TradingView (with `dynamic_requests = false` the chart's). In a request of Heikin-Ashi bars `syminfo.tickerid` gives Heikin-Ashi bars and `ticker.standard(syminfo.tickerid)` the plain ones; in a request of another symbol it gives that symbol's bars, and `syminfo.main_tickerid` the chart's. 1.16.0 gave the chart's values inside a request of Heikin-Ashi bars; where the inner one asked for Heikin-Ashi bars, or one of the two for another symbol, it stopped the run. The run needs the bars of each symbol and timeframe that comes up, and `requests` in the converter's result names them. The new warning `PF-W3016` names an inner request that still reads the chart. That is left where its variable goes into a call beside a value that only the chart has, and a loop calls the function that makes the outer request and changes what that one reads ([#851](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/851)).
- Fixed: A `bool` that a request takes from another request is now false until the inner one has its first bar, as on the chart. With `bool up = request.security(syminfo.tickerid, "D", close > open)`, `request.security(syminfo.tickerid, "60", up ? 1 : 0)` gave 1 through the first day in 1.16.0.
- Fixed: In a request of Heikin-Ashi bars `syminfo.tickerid` is now the id of those bars, as on TradingView: the long text that `ticker.heikinashi` gives, so it is not equal to the symbol's name there. 1.16.0 gave the name. An `input.symbol` that is left empty asks for the outer request's bars there, too ([#851](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/851)).
- Fixed: A function that a request runs can now ask for finer bars as a tuple. After `[times, closes] = request.security_lower_tf(syminfo.tickerid, "15", [time, close])` both arrays hold the finer bars of the requested period. 1.16.0 refused a script whose function gave `[time, times.size()]` back ([#822](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/822)).
- Added: `time()` and `time_close()` with a bar offset now work inside a request: `bars_back` steps over the request's own bars, and an empty timeframe is the requested one. 1.16.0 refused them there.
- Fixed: `time_close` in a request of a week or a month is now the end of the last session in it, as on TradingView. It was the opening of the next one.
- Added: `request.security()` can give an object of the script's own type when the expression makes it, as in `R.new(high, low)`. Its fields are worked out on the requested bars, and the object is `na` before the first value.
- Changed: A request that gives an object which PineForge can't hand to the chart, such as one with an enum, a drawing, a `chart.point` or a list of objects in a field, is refused with the reason (`PF-E3131`). 1.16.0 handed out C++ that did not compile. Ask for the values as a tuple and make the object on the chart.
- Fixed: `request.security_lower_tf()` of another symbol now reads that symbol's feed, and the list of feeds that the strategy needs names it. 1.16.0 stopped the run where a trade read such a value, and otherwise read the chart's bars with a warning.
- Fixed: A request now runs the script's own lines on the requested bars, whatever lines they are. That holds for a function that it calls (of several lines, under a built-in call, behind `?:` or `and`, with `for ... in`, a `switch`, `varip`, or a `var` that holds a list or an object), for the lines above the request that write a variable it reads, in a loop or a block too, and for the names of the function or the block in which the request stands. 1.16.0 refused most of these scripts, or wrote C++ for them that did not compile; in others it took the chart's value, with a warning. A variable that a block works out with a `var` of its own, or that a line inside a value writes, as `s := close[1]` in the branch of `t = if close > open`, kept its first value in the request, without a word. Where PineForge still can't work a value out on the requested bars, the script is refused with a message that names it. So is a parameter in the request whose argument makes a request itself (`PF-E3112`): write the expression directly in the request. If the script has a variable of the parameter's name, 1.16.0 read that one instead, without a message.
- Fixed: An indicator in a line that writes a variable of the script, such as `level := ta.sma(close, 3)` in an `if`, now takes one step on each requested bar where a request reads the variable through a function, as in `close - reads()` with `reads() => level`. It took two, so its value was wrong.
- Fixed: In a request, a variable that is made of `timeframe.multiplier` or another `timeframe` value, or in a request of another symbol of a `syminfo` value, now has the request's own value inside a built-in call, too. With `g = timeframe.multiplier * 1.0` on a chart of 15 minutes, `request.security(syminfo.tickerid, "60", nz(g))` gave 15 instead of 60 in 1.16.0; `g` alone gave 60.
- Fixed: A variable that is worked out of inputs now has its value on a request's first bar inside a built-in call, too. With `lim = start * 2`, `nz(close[1], lim)` in a request of the chart's own timeframe gave 0 there in 1.16.0.
- Fixed: In a function that a request runs, arrays now work as on the chart. `ta.sma(close, lengths.get(0))` takes its length from an array of the function, and an array of whole numbers can hold times. A function on the side of `?:` that is not taken does not run. 1.16.0 gave wrong values there without a word, refused the script or wrote C++ that did not compile ([#830](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/830)).
- Fixed: In a request, a function can now hand an array that it makes to another function whose parameter has another name, as in `first_of(ys)` with `first_of(array<float> xs) => xs.get(0)`. 1.16.0 refused such a script with `PF-E5035` ([#803](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/803)).
- Fixed: A `request.security` whose expression reads what another request gives, as in `other = request.security(t, "240", close)` and then `f(close) + other`, is now worked out on the requested bars as a whole: the functions and methods of the script in it, the past of a tuple's name or of an argument, a list that gets the value, a condition that looks at it. Version 1.16.0 had the value of the chart's bar there, with a warning or without one, or refused the script.
- Fixed: Inside a request, the `session` flags now speak of the requested bar, also of a day, a week or a month. 1.16.0 judged such a bar by the time it opens, and warned ([#764](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/764)).
- Fixed: A request now sees only the lines above its call, as on TradingView. In many scripts 1.16.0 also ran the lines below it, without a word: with `s := open` above the request and `s := 100.0` below it, a request of `s` gave 100 on every bar, and a `var` took what the lines below added to it.
- Fixed: A request now reads the script's own variable where that has the name of a value of the bar, as with `time = high + low` and a request of `nz(time)`. 1.16.0 gave what the variable had on the chart's bar before.
- Fixed: In a live run, a request now works its open bar out anew at every update, so a `var` of the script that it reads starts each time from what the last closed bar left; only a `varip` carries changes from one update to the next. In 1.16.0, in a request with `barmerge.lookahead_on`, `total += close` on an hour added the close of every chart bar of that hour.
- Fixed: In a live run, an indicator behind a condition in a request starts each update of an open requested bar from what the last closed bar left, as on TradingView. With `request.security(syminfo.tickerid, "60", close >= 5 ? ta.sma(close, 2) : -1)` on a chart of 15 minutes, an hour that was at 5 or above only while it was open stayed in the average, and the next hours had another value. A backtest was right. In 1.16.0, too.
- Fixed: The past of an argument, as `x[1]` in `f(x) => x - x[1]`, is now read on the requested bars also where the call stands behind an `if` or in a loop, and for a text or a true/false value. 1.16.0 refused the call in a loop and those values. Behind an `if` it read the requested bar before without a word, also where that bar had not reached the call ([#466](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/466)).
- Added: In a request the earlier value of an indicator, a text or a part of a tuple can now be read wherever the script makes it: `e = ta.ema(close, 5)` and then `e[1]` in a function of several lines, `ta.ema(close, 5)[n]` with an `n` that changes from bar to bar, and `nz(a[1])` of a name out of a tuple. It is the value of the requested bar before. 1.16.0 refused these scripts, or read the chart's bar before and warned. On the first requested bar `ta.crossover(a, b)[1]` is false, and so is the earlier value of `ta.crossunder`, `ta.cross`, `ta.rising` and `ta.falling`; it was true.
- Fixed: A request can now read a list that has a second name in the script or that a function of the script fills, also where it hands out the whole list. With `other = samples` and `other.push(close)` above the call, or with `fill(samples)` where `fill` pushes the close, the request reads the requested bar's close in `samples` too, as on a chart of that timeframe. 1.16.0 gave a value out of such a list without what they had put in, without a word, and the C++ of a request for the whole list did not compile.
- Fixed: A request can now read a text out of a list of the script, as in `request.security(syminfo.tickerid, "60", array.get(names, 0))`. The C++ of such a script did not compile in 1.16.0.
- Changed: `strategy.position_size`, `strategy.equity` and `strategy.initial_capital` written in an argument of a request are now refused with `PF-E2120`, as on TradingView (`CE10059`), and so is a function there that places an order with `strategy.entry()` or `strategy.order()`. 1.16.0 mixed the chart's value into the request without a word. Read the value, or place the order, outside of the request.
- Added: A request that reads another value of the strategy, such as `strategy.closedtrades.profit(0)`, or one of these three through a variable or a function, now has the warning `PF-W3014` where the value stands: in the request, in a function that it calls, or in a line above it that leads to its value. The position, the orders and the trades belong to the chart, so the request has the chart's value; 1.16.0 mixed it in without a word. `PF-W3015` names another order in a function that a request calls, such as `strategy.close()`: it places nothing there.
- Fixed: Every call of a function or a method with a request in it now has a request of its own, with the symbol, the timeframe, the currency and the lengths that this call gives, by name or by place. Up to 1.16.0 calls that differed only in a length got that of the first one: with `g(len) => request.security(syminfo.tickerid, "60", [ta.highest(high, len), ta.lowest(low, len)])`, a `g(3)` after a `g(2)` looked back two bars. The values of such scripts change.
- Added: A request in a method can use what the method is called with, also where two calls give it different values: it works its expression out on its own bars for every call. For example `method scaled(float factor) => request.security(syminfo.tickerid, "60", s * factor)`, called as `close.scaled()` and `(10.0 - close).scaled()`, where `s` is a sum that a `for ... in` loop works out. 1.16.0 refused such a script (`PF-E3041`).
- Fixed: A request in a function can now read an earlier value of what the function is given, as in `f(v) => request.security(syminfo.tickerid, tf, v[1])` with `f(math.abs(close))`: the value of the requested bar before, at the timeframe that `tf` has on the bar. In 1.16.0 it was `na` on every bar, with the warning `PF-W3002`. The same holds for a variable that the function makes and writes again, as in `m = close`, `m := math.abs(m)` and a request that reads `m[1]`: 1.16.0 gave wrong numbers there, without a warning ([#862](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/862)).
- Fixed: A request in a function now has the right earlier value of a variable that an `if` or a `switch` gives its value there. With `level = if close > open`, `close[1]`, `else`, `high[1]`, a request of `level[1]` gives the value of the requested bar before. In 1.16.0 it was the chart's own value of an earlier bar.
- Fixed: A function that holds its request now reads an earlier value of what it is given also where a built-in function takes it. With `holds(v) => request.security(syminfo.tickerid, "60", nz(v[1], -1.0))`, `holds(math.abs(close))` gave -1 on every bar after the first hour in 1.16.0, without a warning. With a text, as in `str.tonumber(v[1])`, 1.16.0's C++ did not compile ([#861](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/861)).
- Fixed: A length or a setting made of `syminfo.*` that a function hands to an indicator in a request of another symbol is now that of the requested symbol: `mean(syminfo.mintick > 0.5 ? 3 : 2)`, where `mean(int k) => ta.sma(close, k)`. Up to 1.16.0 every such request got the length of the symbol whose bar came first in the run. A length that is made from a variable and handed to a function there, such as `mean(int(steps))` with `steps = timeframe.isdaily ? 5 : 3`, is now worked out from the line that sets the variable; it could be zero on the first requested bar.
- Fixed: The bands of `ta.vwap` inside a request now take the multiplier of each call, also one that changes from bar to bar. Up to 1.16.0 a function with `ta.vwap(close, stdev_mult = m)` that was requested with two multipliers used the first one for both. A request of these bands with an anchor, such as `[v, u, l] = request.security(syminfo.tickerid, "60", ta.vwap(close, close > open, 2.0))`, now compiles.
- Fixed: With `barmerge.gaps_on`, an earlier value inside a request, such as `close[1]`, is now that of the previous requested bar. Each gap used to empty it, so it was `na` ([#720](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/720)).
- Added: A timeframe that is `na` now means the chart's own, as on TradingView, in `request.security()` and `request.security_lower_tf()`: an `na` arm of a `switch`, or a `switch` in which no arm matches. 1.16.0 refused an `na` arm, and for `request.security_lower_tf()` a `switch` without a default arm as well.
- Fixed: `request.security()` and `request.security_lower_tf()` now ask for the timeframe that a block gives its own variable, as on TradingView. After `frame = timeframe.period` and, inside an `if` block, `string frame = "60"`, a request in the block with `frame` asked for the chart's timeframe, because the script has a variable of the same name. Of two blocks that each declare `string wanted = ...`, both requests got the timeframe of the last one. 1.16.0 does the same in both cases, without a message. With `dynamic_requests = false`, a request whose timeframe only the lines of its block or its function know is refused (`PF-E3001`). Where a function keeps the timeframe in a `var` and changes it, 1.16.0 read the chart's own timeframe there, without a message. Leave the setting out for such a request.
- Added: `gaps` and `lookahead` of a request may now be chosen by any value that is fixed before the first bar: an input, as in `gaps = i_gaps ? barmerge.gaps_on : barmerge.gaps_off`, a `var` that nothing writes again, a function or a method. Calls that choose differently have results of their own. 1.16.0 took only the constant itself for `gaps` and refused the rest with `PF-E1084`. A `lookahead` chosen by a variable that is declared `series` is refused now (`PF-E1085`); 1.16.0 took it.
- Added: An earlier value of a `session` flag, such as `session.ismarket[1]`, can now be read in a method, also in one that is called on the result of a function, as in `clock().wasOpen()`, and inside a request also through a variable, a function or a method. 1.16.0 refused that with `PF-E5047`. In a request an earlier value of a word of the clock, such as `hour[1]`, is that of the previous requested bar, too.
- Fixed: An indicator that a loop calls several times on a bar now takes one sample for that bar, the one of the last call, as on TradingView ([#800](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/800)). Each pass starts again from what the bar before left. This covers the functions and variables of `ta.*` and `math.sum`, in a `for` or `while` loop and in a function or method that a loop calls. Every pass used to add a sample, and the values were wrong without a message. `ta.sma` was right already. `ta.valuewhen`, `ta.rising`, `ta.falling`, `ta.percentile_linear_interpolation`, `ta.percentile_nearest_rank` and `fixnan` count every call, as on TradingView, and do not change. The C++ of an indicator that no loop reaches stays the same. Regenerate the C++ and relink to apply the fix.
- Fixed: An indicator that a bar can skip now counts as on TradingView, wherever its call stands: in an `if` or a `switch`, behind `and`, `or` or `?:`, or in a function, and in a request on its own bars. Its sums, averages and windows take one value for each bar that reaches the call, while `source[n]` goes by the chart's bars. A call with a history mark, as in `ta.sma(close, 5)[1]`, is worked out on every bar on which its block runs. `ta.obv`, `ta.nvi`, `ta.pvi`, `ta.pvt`, `ta.wad`, `ta.wvad` and `ta.iii` move on every bar. `ta.accdist` and the variable `ta.vwap` do, too, but read in a function they go by its calls, and `ta.vwap` begins anew with the first call of a day. 1.16.0 did so for some functions and some places only ([#723](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/723), [#586](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/586)).
- Fixed: An earlier value, `x[n]`, now goes by the chart's bars wherever `x` is declared: a bar that skipped its block shows the value given last. In a function or a method, each call reads what that call saw, for variables of every type and for every built-in variable but the bar's prices, its volume and its times. 1.16.0 did this only in plain functions, for the script's numbers and `bar_index`; the past of an array, a matrix, an object or a drawing in a block, a function or a method counted the runs of that block.
- Added: The built-in names with a dot have a history like every other one: `ta.tr[1]`, `ta.obv[1]`, `barstate.isfirst[1]`, `syminfo.mintick[1]`, `timeframe.isdaily[1]`. The C++ of such a script did not compile in 1.16.0, and `timeframe.period[1]` gave one letter of the text.
- Changed: The past of a literal or of a built-in constant, as in `strategy.long[1]`, `color.red[1]` or `6[1]`, is refused, as on TradingView (`PF-E2114`). In 1.16.0 an order whose side came from `side = strategy.long[1]` went short, without a word. Leave the brackets out: a constant is the same on every bar.
- Fixed: A series read at an offset that is `na`, as in `high[ta.barssince(x)]` before the first event, gives the bar's own value, as on TradingView. 1.16.0 stopped the run there.
- Added: An earlier value of an array or a matrix, such as `a[1]`, can now be read wherever the variable stands: in a function or a method, also of a parameter, in a loop, in a block whose variable has the name of a script variable, for the names of a tuple, and for an expression such as `(c ? a : b)[1]`, `f(x)[1]` or `(a[1])[1]`, which is what `a[1]` was on the bar before. An arm of a `?:`, a function's result, a tuple and a field of an object can hand it on. Two brackets in a row, `a[1][0]`, stay refused, as on TradingView (`PF-E6083`). For an element of that array write `array.get(a[1], 0)`. 1.16.0 had this for variables of the script and of its blocks only; elsewhere it read the current array with a warning or refused the script. In a request that can't run the script's lines on its own bars the history of a matrix stays refused, and so does that of an array where PineForge can't repeat the lines that fill it (`PF-E6062`).
- Fixed: The text of an earlier array, as in `str.tostring(a[1])` or `str.format("{0}", a[1])`, is now the whole array as that bar left it, and `NaN` where there was none yet. `str.tostring()` takes an earlier matrix, too. With `b = a[1]`, `na(b)` is now true where there was no array yet, also in a script that writes `b` as a text. 1.16.0 wrote, and asked, one element of the current array, with a warning, and refused a matrix there and, in `str.tostring()`, an array of texts ([#812](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/812)).
- Added: `request.security_lower_tf()` follows `ignore_invalid_timeframe`. With `true`, a timeframe that is larger than the one it is asked from gives `na` instead of an array, and the run goes on; 1.16.0 stopped it. A request of several arrays at once still stops there, and the converter warns of it (`PF-W1557`).
- Fixed: `request.security_lower_tf()` can now ask a list, a map or a matrix for a value, as in `request.security_lower_tf(syminfo.tickerid, "5", seen.size())`, also through a function. 1.16.0 refused it (`PF-E2037`), except in a tuple.
- Changed: An offset that only the run knows can now go back 10,000 bars for the prices, `volume` and `time`, and 5,000 for any other series, on the chart and in a request. A written offset is always kept, whatever `max_bars_back` says. 1.16.0 kept 5,000 for plain series, and 500 for arrays and for calls behind a condition.
- Added: A map has a history: `(m[1]).get("k")`, `na(m[1])`, `older = m[1]`. It is the map as the bar before left it, with the keys it had then, as on TradingView. That holds in blocks, loops, functions, methods and tuples, and for a map that a choice or a call gives. 1.16.0 refused it (`PF-E2028`). In a request that can't run the script's lines on its own bars it stays refused (`PF-E6062`).
- Added: An object with a map in it has a history: `(o[1]).n`, `(o[1]).m.get("k")`. It is the object itself, so the map is read as it is now, as on TradingView. 1.16.0 refused it (`PF-E2029`). A line, a box, a label or a linefill that a function gives in a tuple has one too: `[l, b] = make()`, then `l[1]`. 1.16.0 refused that with `PF-E1015`.
- Fixed: The history of a variable that holds one constant for the whole run (`seventh = 1.0 / 7.0`, or a `var` that is never written again) follows TradingView in a block: `seventh[1]` in an `if`, an arm of a `switch`, a loop or a function called there is `na` for the bars before the first that ran the block, and the constant from then on. 1.16.0 gave the constant on every bar, so a script that asks `na(x[1])` in a block, or calculates with such a value, can trade differently. In a request the same rule holds on the requested bars.
- Fixed: In a request, the history of an expression or of a call now holds one value for each requested bar, also where a condition leaves it out, as in `close > 5 ? (close - open)[1] : 0`, and a block that some bars skip keeps the value given last. 1.16.0 gave the value of the last requested bar on which the condition held, and counted only the bars that run the block.
- Fixed: In a request, a function that some of the requested bars skip, as in `close > open ? f() : 0`, now reads the past of a script variable, of `bar_index` or of a constant as its call before saw it, as on TradingView and as it already did on the chart.
- Added: More lengths may change from bar to bar, as on TradingView: those of `ta.sma` and `ta.change`, and `biased` of `ta.stdev` and `ta.variance`. The functions that take such a length now also take it in a loop, inside `request.security()`, as a parameter of a function, and from a script-level `var`. 1.16.0 refused these with `PF-E5092` or `PF-E5009`.
- Fixed: `timeframe.change()` now compares a bar with the one that the same place saw last, as on TradingView, so a call in an `if` notices a change that came on a bar it skipped. The very first call is false, a function called from several places keeps one time for each, and in a request the bars are the requested ones. 1.16.0 compared with the chart's bar before.
- Fixed: `ta.pivothigh` and `ta.pivotlow` with a strength that changes from bar to bar now follow the rule that TradingView shows for fixed strengths: the window is the last `leftbars + rightbars + 1` numbers that the call was given, and a pivot stands where the newest of the equal extremes lies exactly `rightbars` bars of the chart back. Up to 1.16.0 such a call counted its own runs instead of the chart's bars and gave `na` for every window with a missing value.
- Fixed: The length of `ta.change`, the occurrence of `ta.valuewhen` and the multipliers of `ta.bb` and `ta.vwap` can now be worked out by a function of the script, by `nz` or by a selection, as every other length can. A length of `ta.change`, an occurrence of `ta.valuewhen` or a strength of a pivot that comes from the symbol, such as `syminfo.type == "crypto" ? 0 : 1`, may be zero. Up to 1.16.0 the conversion stopped with "Unsupported TA constructor length", and a zero from the symbol stopped the run.
- Fixed: `ta.ema`, `ta.rsi`, `ta.atr` and the like now take a length that a function or a block keeps in a variable of its own when a function of the script, `nz`, `timeframe.in_seconds`, a comparison of texts, an `if`, a `switch` or a tuple works it out. 1.16.0 took only a calculation there and refused the others with `PF-E5009`.
- Changed: A value that changes from bar to bar where an indicator takes one for the whole run, such as the length of `ta.ema`, is now refused at that value with `PF-E2080`, as on TradingView. So is a variable that is declared `series`. Give it a constant or an input. 1.16.0 refused most of these at the call, in words about an indicator buffer (`PF-E5009`), and took a changing percentage of `ta.percentile_nearest_rank` and `ta.percentile_linear_interpolation`, which TradingView refuses.
- Changed: A length of zero or less, written or from an input, now stops the run with an error that names the argument in `ta.range`, `ta.stoch`, `ta.wpr`, `ta.alma`, `ta.linreg`, `ta.stdev`, `ta.variance`, `ta.percentrank`, `ta.percentile_nearest_rank`, `ta.percentile_linear_interpolation` and `math.sum`, as it already did in `ta.sma`, `ta.rsi`, `ta.highest` and others. So does a percentage below 0 or above 100 in the two percentiles. Up to 1.16.0 the run went on without a word.
- Fixed: A field of an object that the script never gave a value is now `na`, as on TradingView: `Level.new()` with `float price` or `int bar` in the type. It was 0, so `na(level.price)` was false, and a script that fills its levels later could trade differently or not at all. A missing whole number in a field stays missing when it is copied into a variable or an array, handed to a function or given back by one, whatever put it there: a written `na` as in `Level.new(bar = na)`, an earlier value as in `Level.new(bar = bar_index[1])`, a built-in function, a request, an element of an array or another object ([#843](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/843)).
- Fixed: A whole-number field of an object that takes the value of an `if` or a `switch`, as in `level.bar := if close < open` with a number below it, is now `na` where no arm runs and where the arm gives a missing whole number. It held a number like -2147483648 there, and `na()` of it was false.
- Added: A field of a type can be declared `varip`, as in `varip int ticks = 0`. It keeps what was written to it when a bar is calculated again, while the other fields go back. 1.16.0 refused the word there.
- Fixed: An array in a `varip` line keeps what the script assigns to it. From the next bar on it was the first array again.
- Fixed: A table can be made in the arms of an `if` or a `switch`: `var table board = if shown` with `table.new()` below it. PineForge refused it and said the `if` returns no value.
- Fixed: A number chosen by an `if` or a `switch` now keeps its fraction when another arm is a whole number, as on TradingView: with `1` in the first arm and `1.5` in the second, the choice is 1.5 where the second is taken. It was 1 there, so a test such as `x > 1.2` never held. The same goes for an arm that is a parameter without a type, in a `?:`, too: `pick(v) => close > open ? 1 : v` gives 1.5 for `pick(1.5)` on a bar that does not close above its open ([#814](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/814)).
- Fixed: A `switch` on decimals now takes an arm when the two numbers are equal as in `==`, as on TradingView: with `term = input.float(0.1)`, `switch term + 0.2` takes the arm `0.3`. 1.16.0 compared them to the last digit and took another arm.
- Fixed: A `switch` whose only arm is its default now runs that arm on every bar, as on TradingView. In 1.16.0 it ran right behind an `if` block only on the bars where the `if` did not hold, without a word, and behind any other line its C++ did not compile.
- Fixed: A request now uses the timeframe that the script has set when it comes to the request, as on TradingView, also where a function of the script (`tf := frame(mode)`), a `switch`, the test of a colour or a loop sets it, and where an earlier request reads the same name. In 1.16.0 such a request got the chart's own timeframe or the one that a later line sets, with a warning, and with a number that a loop makes the run stopped.
- Fixed: A loop can now choose the timeframe of a request, as on TradingView, also through a function. With `for period in array.from("60", "240")`, each turn of `request.security(syminfo.tickerid, period, close)` reads its own timeframe. PineForge refused such a script and said that the timeframe cannot be resolved before the first bar. With `dynamic_requests = false` it still does, since every request is made before the first bar there.
- Changed: `dynamic_requests` in `strategy()` now also counts where a constant or a calculation gives it, such as `not true`. A request whose timeframe changes from bar to bar, as one that an `if` works out from `bar_index`, is then refused (`PF-E3085`), as it is with `false`. 1.16.0 ran such a script as if its requests were dynamic. Leave the setting out where the timeframe has to change.
- Fixed: In a request whose timeframe changes during the run, `fixnan()` now keeps a last value for each timeframe. In 1.16.0 all of them shared one, so a bar without a value of its own could give that of another timeframe.
- Added: The expression of a request can now change a list, a map, a matrix or an object that the script keeps, as in `request.security(syminfo.tickerid, "60", adds())` where `adds()` runs `kept.count += 1`. 1.16.0 refused such a script, or its C++ did not compile. As on TradingView, the chart works the expression out on its own list or object whenever a bar comes to that line, and a request further down runs it ahead of its own, also the second of two requests in a function, an `if` or a loop. In a loop every pass gets the request's one value of the requested bar, and the chart works the expression out in each pass. In an `if` the chart does so only on the bars that come to the line; in an arm of `?:`, behind `and` and in the first value of a `var` it does so on every bar. Of several requests that one line writes out each runs what all of them ask for, in the order of the line; two calls of functions in one line, as in `of("60") - of("240")`, don't see each other. A script is still refused, with `PF-E3126`, where nobody has recorded what TradingView does: where a function with such a request gives a `var` its first value, where a line above the request in the same block or loop calls such a function, and where one line of a loop calls it twice. So is an expression that changes something and makes a request itself. Write the request, or the call of the function, on a line of its own there.
- Changed: A list that a request takes a value out of is now shorter on the chart, too, as on TradingView. With `q = array.from(1, 2, 3, 4)` and `x = request.security(syminfo.tickerid, "60", q.pop())`, `q.size()` is 3 below that line; in 1.16.0 it was 4. A second request for `q.pop()` below the first one gives the next number, 3. The same holds for an object that each bar makes anew and that the expression changes. In a function, `a = request.security(syminfo.tickerid, "60", q.pop())` and the same for `b` right below it are one request, as on TradingView: both give 4, where 1.16.0 gave 4 and 3. The same holds where both have it inside a longer expression, as in `nz(...)`, for two declarations of a tuple, and in a block of a function, such as an `if`. In a loop (`for`, `for ... in`, `while`) the list gets shorter with every pass, and the request takes from a list of its own bars. In a counted loop 1.16.0 gave it values of the chart's list, those of the bar before, without a message; in the other two it stopped the run. Where one line of a loop calls a function with such a request twice, as in `asks() + asks()`, the script is refused now (`PF-E3126`). 1.16.0 ran it in a counted loop. Call the function on a line of its own outside of the loop, and use its value there. In an `if` the list gets shorter on the bars that come to the line, and in an arm of `?:` on every bar. Where a function with such a request gives a `var` its first value, the chart's list stays as it was, with the warning `PF-W3018`. Asked for the chart's own timeframe, 1.16.0 stopped such a run with "Cannot use pop() if array is empty."; from a line of its own the request now works there.
- Changed: A request in an `if` or a `switch` now runs the lines above it there on each of its own bars, as TradingView does, also on a requested bar on which the condition doesn't hold. With `if bar_index % 3 == 0`, `v := bar_index + 1` and below it `x := request.security(syminfo.tickerid, "60", v)`, the hours 1 to 7 give 1 to 7; 1.16.0 gave 1, 0, 0, 4, 0, 0 and 7 without a message. A variable that the block declares and writes again, as in `float v = open` and `v := close`, gave 0 or `na` on every bar in 1.16.0; the request now reads its value. A `for` loop above the request in the block no longer refuses the script (`PF-E3041`). The same holds where a function stands between the line and the request, as in `x := asks(v)` with a request in `asks()`. 1.16.0 refused such a call that hands the variable over (`PF-E5036`); for one that doesn't, it gave the chart's value of an earlier bar. If a loop around the call also changes the variable from pass to pass, the script is refused (`PF-E3126`). A request below the block reads the variable as before.
- Changed: A request whose expression is only a call of a function now gives the chart's own value of a variable that this function reads, also through a second function, and that the script writes again, as TradingView does, with lookahead and without it and for any symbol. With `reads() => v` and `v := bar_index + 1` in an `if`, `request.security(syminfo.tickerid, "60", reads())` gives `v` as it is on that bar of the chart. 1.16.0 worked `v` out on the requested bar, by the condition of the `if` there, without a word about it. The past of the variable, as in `before() => v[1]`, is still the requested bar's, as on TradingView. For the value of the requested bar write the variable into the expression itself. We haven't compared timeframes shorter than the chart's.
- Corrected in the next release (see Unreleased above): this holds only for a function of one expression that reads nothing but variables without `var` which an `if` or a loop has written above the request. Any other one is worked out on the requested bars.
- Added: The new warning `PF-W3020` names a variable that a request reads through a function where another line of the same loop changes it, or a line in another arm of the same `if` or `switch`, as in `held.push(close)` with `x := asks(held.size())`, where `asks()` makes the request; we haven't compared that with TradingView. It also names a variable that a line above the request in the same block changes and that only a function reads which the expression calls, as in `close + reads()`, which we haven't compared with TradingView, or whose past such a function reads; there the value is TradingView's. Put the loop into the function that the request calls, or the call on a line of its own below the `if` or the `switch`; where only a called function reads the variable, write it into the expression itself.
- Added: The new warning `PF-W3021` names a list or an object that a request in a loop reads itself where a line above it there changes it, as in `held.push(close)` with `x := request.security(syminfo.tickerid, "60", held.size())` below it, or where a line below the request changes an object. The request has what the declaration or an earlier bar has left there. We haven't compared this form with TradingView. Write the request ahead of the loop, below the lines that change the list or the object: there it sees every line above it.
- Fixed: One request can now read both the value of an assigned `if` and a variable that both of its arms write, as on TradingView: `[a, b] = request.security(syminfo.tickerid, "60", [stored, chosen])` below `float chosen = if close > open` with `stored := close` in it and `stored := open` below `else`. 1.16.0 refused such a script. The declaration has to name its type. Without one, for a variable that is assigned again, for a `switch` and where only one arm writes the variable, the script is refused with a new code (`PF-E3129`). A request that reads the written variable alone is still refused (`PF-E5102`), as on TradingView.
- Fixed: Installed as compiled files only, the converter refused every script.
- Fixed: A sum or a difference in parentheses after `+`, and a product in parentheses after `*`, are now worked out from the left, as TradingView does: `x + (y - z)` is `(x + y) - z`. An operation of two constants is still worked out first. A result can differ from before in its last digits.
- Fixed: A line that is indented with tabs and one to three spaces now goes on from the line above, as one that is indented with spaces alone does. Below `n := 10`, a line `- 3` two columns deeper gives 7. The minus counted as a line of its own, so `n` stayed 10, without a message. A statement that ends in a comma above such a line is refused, as with spaces (`PF-E0040`).
- Fixed: An array now ends at 100,000 elements, as on TradingView. The call that would add one more stops the run with "Array is too large. Maximum size is 100000." It had no end, so a script could use up the memory of its host.
- Changed: A script that reads more than 10,000 bars back by a constant, as in `close[10001]`, now stops before its first bar with TradingView's words. Keep older values in a variable or an array of the script. It used to read `na` there. Behind `if false`, or in a function that nobody calls, such a read does no harm, as on TradingView ([#849](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/849)).
- Fixed: A string now ends at 40,960 characters, as on TradingView. Whatever would make a longer one stops the run with "String is too long 40961, max allowed length is 40960."; `str.repeat` stops it with TradingView's own words for that call. A string had no end, so a script that added to one on every bar needed more memory the longer it ran.
- Added: The end of an array is now a setting of the run. The generated C++ reads the number that the run was made with (`--limit-array-elements`, or `pf_array_elements_limit_set_checked` in C): 100,000 if nobody set one, and 0 for no end. The effective settings receipt names the ends of arrays, matrices and maps that aren't the default, as `list_limits`.
- Fixed: With `calc_on_order_fills = true`, a loop that changes one array many times needs the memory of one copy of the array. It kept a copy for each change and every element that it replaced or removed.
- Fixed: `for v in a` now asks for the array's size before each pass, as on TradingView, so a pass may change the array that it walks. When the loop gives `a` another array, it goes on over the one it began with. 1.16.0 fixed the last place before the first pass, and a pass that shortened the array, or gave `a` a shorter one, could read past the end ([#827](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/827)). A loop over a map checks its keys at the next pair and reads the values as they are then.
- Fixed: The end of a `for` that changes something, such as `list.pop()` or a function that counts its calls, is now worked out once more ahead of the first pass, as on TradingView. With `list = array.from(7, 1, 5, 5, 9)`, `for k = 0 to list.pop()` makes two passes; 1.16.0 made three.
- Changed: A loop that can move its own end is left out, as on TradingView, when nothing shown or traded reads what it makes. One that is read is stopped at once with the loop-time error when its end runs ahead of its counter and no `break` can end it. 1.16.0 left out only simple loops.
- Changed: A loop may now run for 60 seconds before the run stops; it was 2 seconds in 1.16.0. Two seconds by the clock ended honest runs on a slow machine. `loop_timeout_ms` sets the limit, and the message of such a stop now says so.
- Fixed: `str.repeat` with an `na` count now gives an `na` text, and `na` as its text or its separator counts as an empty string. The first gave an empty text and the second a character with the code 0.
- Fixed: `str.replace_all()` and `str.replace()` now find an empty text as TradingView does, in front of every letter and behind the last one: `str.replace_all("abab", "", "x")` gives `xaxbxaxbx`. In 1.16.0 a run with such a `str.replace_all()` never ended, and `str.replace()` with a number gave the text back unchanged.
- Fixed: An object of a user type is now freed when no variable, list or history can reach it any more. A script that made objects on every bar needed more memory the longer it ran. A script that uses objects in a request whose timeframe it only works out during the run still keeps them all.
- Fixed: A script that makes objects in a loop no longer needs more memory with every pass. An object that nothing can reach any more is now freed while the calculation runs, too.
- Added: Every generated library now states the arrays it can hold at one time, through `strategy_memory_sites_receipt`, so that a host can work out the memory of a run before it starts.
- Fixed: `syminfo.session` now gives the kind of session, `"regular"` or `"extended"`. It gave the trading hours, so a comparison with `session.regular` was always false. In `time()` and `time_close()` it stands for those hours of the symbol.
- Changed: `timeframe.period` and `timeframe.main_period` of a single day, week or month are now `"1D"`, `"1W"` and `"1M"`, as on TradingView, however the run was given its timeframe. 1.16.0 gave the run's spelling, so `timeframe.period == "1D"` could be false on a daily chart. Compare with `"1D"`, no longer with `"D"`, or ask `timeframe.isdaily`. A version 5 library still reads the letter alone.
- Added: `ask` and `bid` can be read and are `na` on every bar, because Pine gives a quote only on single ticks. The script was refused with `PF-E5037`.
- Fixed: `timeframe.from_seconds()` rounds a quotient of whole numbers up, as TradingView does: `timeframe.from_seconds(61 / 2)` is `"1"`. 1.16.0 cut the half off and returned `"30S"`.
- Added: `syminfo.root`, `syminfo.current_contract`, `syminfo.isin`, `syminfo.sector`, `syminfo.industry` and `syminfo.expiration_date` now give what the run supplies. They were always `na`. The warning about a fact that the run may not have is `PF-W1520` for all of them; `PF-W1521` and `PF-W1522` are no longer reported.
- Changed: `syminfo.country` is now the country that the run supplies as `country` in the symbol data, and `na` without one. 1.16.0 worked it out from the exchange in the ticker id.
- Changed: `syminfo.main_tickerid` is now the chart's full ticker id, also inside a request. 1.16.0 cut off the digits at its end: `"EXCHANGE:ABC1!"` gave `"EXCHANGE:ABC"`.
- Fixed: `syminfo.prefix` and `syminfo.ticker` now take every ticker id apart by one rule, on the chart, in a request and in a call with a text: the prefix stands before the first colon and the ticker behind it, and data settings such as extended hours play no part. The prefix of an id without a colon is empty; 1.16.0 gave the whole id there.
- Changed: In a live run, `barstate.ishistory`, `barstate.isrealtime` and `barstate.islastconfirmedhistory` now follow the run: the loaded bars are history, and every new bar is live. In 1.16.0 every bar counted as history. A backtest reads as before.
- Fixed: `syminfo.pricescale` and `syminfo.minmove` now give the values the run supplies in `syminfo_metadata`. They were `na` in every run, so a script that rounded a price or a size with them got `na`. A run that supplies no value still reads `na`, and `PF-W1520` now notes each read, as for `syminfo.mincontract`.
- Fixed: `math.round_to_mintick` and `math.round` with a precision now give the very number TradingView gives, to the last bit: with a tick of 0.01, 1.823 gives 1.8199999999999998, where it gave 1.82, and `math.round(3.7778, 2)` gives 3.7800000000000002, where it gave 3.78. A script that compares such numbers can act differently, and with a very small tick an order at one could stand a tick too far away. A value that lies less than 1e-10 of a step below the half is now rounded away from zero: `math.round(1.005, 2)` is 1.01; it was 1. Below zero `math.round_to_mintick` takes a half away from zero, too; 1.16.0 took it up. Order fill prices keep their own rounding ([#676](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/676)).
- Fixed: In `strategy()`, a text for `default_qty_type`, `commission_type`, `currency` or `format` now counts like the constant that holds it. `commission_type = "cash_per_order"` was read as a percentage.
- Fixed: `strategy.cash`, `strategy.commission.percent`, `strategy.commission.cash_per_order` and `strategy.commission.cash_per_contract` are now the texts that TradingView has, such as `"cash_per_order"` for the first and `"percent"` for the second. The first was `"cash"` and the others were numbers, so a label showed the wrong word, and an input that held `"cash_per_order"` stopped the run at the order that used it. A script that compares one of the last three, or `strategy.oca.cancel`, `strategy.oca.reduce` or `strategy.oca.none`, with a number, as in `strategy.oca.cancel > 0`, is refused now (`PF-E2052`); 1.16.0 compared the numbers. A text can be compared with another one by `==` and `!=`.
- Fixed: `default_qty_type = "cash"` is now refused with `PF-E5110`, as on TradingView. So is every other constant text that is no value of `default_qty_type`, `commission_type`, `close_entries_rule` or `format`. It was ignored, so an amount of money was read as a number of units. A `commission_type` that is `na`, also through a constant, is refused with `PF-E5082`; 1.16.0 counted the commission as a percentage. Leave the setting out for that.
- Changed: Calls of `strategy.*`, `request.security`, `ta.*`, `math.*`, `str.*`, `input.*` and `timeframe.*`, of the casts, of the time functions, of `color.*` and `chart.point.*`, of `na()`, `fixnan()`, `max_bars_back()`, `syminfo.ticker()`, `syminfo.prefix()` and `runtime.error()`, and of everything that only draws or logs, such as `plot()`, `label.new()`, `log.info()` or `alert()`, are now checked against TradingView's list of their arguments. A needed argument that is missing, one too many and a name that the function does not have are refused with `PF-E1088`; 1.16.0 checked a few functions only. So `strategy.entry` and `strategy.order` have no `qty_type` (`PF-E2027`), and a request has no `adjustment`, `backadjustment` or `settlement_as_close`: these belong to `ticker.new()`. The new warning `PF-W1557` names an argument that a run does not act on.
- Fixed: A call of a script's own function must now fit its parameters, as the call of a method does. With `f(x) => x + 1`, `f()` is refused at the call with `PF-E2025`; its C++ did not compile in 1.16.0. One value too many gives `PF-E2026`, a name that the function does not have `PF-E2027`, and a parameter given twice `PF-E2024`. A function that the script never calls is not held to this, as on TradingView.
- Changed: A constructor is now held to the fields of its type, too, as on TradingView (`CE10115`). For a type `Held` with the one field `price`, `Held.new(1, 2)` is refused with `PF-E2026`, `Held.new(1, cost = 2)` with `PF-E2027`, and `Held.new(1, price = 2)`, which gives the field twice, with `PF-E2024`. 1.16.0 left the 2 out of the first two without a word, and in the last one it took the 2. Take the value out, or add a field for it to the type.
- Changed: Numbers outside TradingView's range are now refused with `PF-E1088`: in `strategy()`, a `pyramiding` or `backtest_fill_limits_assumption` outside 0 to 1000000, a negative `initial_capital`, `default_qty_value` or `commission_value`, and `2.0` where a whole number belongs (`6 / 2` counts as 3); a negative `qty` written in `strategy.order` or `strategy.close`; and a written `qty_percent` outside 0 to 100 in `strategy.exit` or `strategy.close`. 1.16.0 took them.
- Fixed: The arguments of an `input.*()` call written by position now stand in TradingView's places: `options` of `input.string()`, `input.timeframe()`, `input.session()` and `input.enum()` is the third, `confirm` stands before `display`, and `active` has a place. 1.16.0 read the third argument of `input.timeframe()`, `input.session()` and `input.enum()` as the tooltip; give a tooltip by its name. One call of `input.int()` or `input.float()` takes either `options` or a range (`minval`, `maxval`, `step`); 1.16.0 took both together.
- Fixed: `input.session()` no longer warns about a default with days, such as `"0930-1600:23456"`, or with several windows, such as `"0900-1130,1300-1500"`. 1.16.0 called it possibly invalid.
- Changed: `strategy()` needs a `title` and refuses an argument that TradingView does not have, such as `timeframe`; 1.16.0 ignored such an argument. `strategy()` used as a value, as in `x = strategy("again")`, is refused at its place (`PF-E5034`); 1.16.0 wrote C++ that did not compile.
- Changed: A reading of a trade, such as `strategy.closedtrades.profit()`, needs its trade number and takes nothing else (`PF-E1088`), as on TradingView. 1.16.0 read the first trade where the number was missing and ignored a second argument.
- Changed: A loop such as `for i = 0 to strategy.closedtrades - 1` that only adds up now reads every trade on every bar; 1.16.0 kept such a sum by itself. With more than about 4,500 closed trades the script takes longer than before. Keep the sum and add each trade once, when it is new: [the page on fast scripts](docs/faster-scripts.md#1-adding-up-all-closed-trades-on-every-bar) shows how.
- Changed: `math.atan2()` is now refused, as on TradingView, which has no such function. 1.16.0 took it. Write `math.atan(y / x)` and add or take away `math.pi` where `x` is negative.
- Changed: A generated file names its helpers and the script's own types from the global namespace (`::pfudt::...`), so it can't be placed inside a namespace. Build each strategy as a library of its own.
- Fixed: A `for` loop with a float counter now also runs the pass whose counter lies exactly 1e-10 beyond the end, as on TradingView: `for i = 1.0 to 1e-10 by 0.25` runs five times. It ran four times ([#852](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/852)).
- Fixed: The counter of a loop that starts at a float is now a float for everything that reads it, as on TradingView. With `twice(v) => v * 2`, the values of `twice(x)` in `for x = 0.0 to 1.0 by 0.25` add up to 5; a function without types and `array.from(x)` got whole numbers, and the sum was 2.
- Fixed: A loop that starts at a parameter of a function or a method, as `for i = start to 3`, now keeps the fraction of its start. 1.16.0 could cut 0.5 to 0, so that the counter added up to 6 instead of 4.5 ([#860](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/860)).
- Changed: A call that starts a `for` loop at a whole number is now refused, as on TradingView, if the loop's step is a float. With `for v = x to 1.0 by 0.25` in `f(x)`, `f(0)` gets `PF-E2079` at the step, and `f(0.0)` runs. 1.16.0 ran `f(0)`, too.
- Fixed: A loop that counts whole numbers now keeps the fraction of its end, as on TradingView: `for i = 4 / 2 to 0.5` makes two passes. 1.16.0 cut the end to 0 and made three; on the way up to an end such as -0.5 it made one pass too many, too. The counter may lie up to 1e-10 past that end, like a float counter: `for i = 0 to 1.15 * 100`, whose end is 114.99999999999999, makes 116 passes; 1.16.0 made 115. A loop in a library of version 5 still cuts its end.
- Fixed: Variables of one name in different places of a script now each keep a value, a type and a history of their own: in the script, in a function or a method, in a block, a loop, an arm of a `switch` or an `else if` chain, out of a tuple, beside a parameter, as a `var` and as a drawing. 1.16.0 refused many such scripts (`PF-E2007`, `PF-E2008`, `PF-E2011` to `PF-E2013`). In others a function read a method's value, two methods shared one history, a `var` of the script never got its first value, or the C++ did not compile. A function and a variable may share a name, too, and a library may be imported under the name of any group of built-ins; 1.16.0 refused both (`PF-E2003`, `PF-E4024`) ([#782](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/782), [#785](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/785), [#812](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/812), [#839](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/839)).
- Fixed: Two blocks of a script can now give one name to a list and to an object or a map. 1.16.0 refused some of these scripts (`PF-E5035`).
- Changed: A function or a method that assigns to a variable of the script is now refused with `PF-E2110`, as on TradingView (`CE10088`). 1.16.0 refused it only inside a request. Return the new value and assign it where the function is called, or keep it in a field, an array, a map or a matrix, which a function may change.
- Changed: A name declared twice in one scope is now refused with `PF-E2140`, as on TradingView (`CE10095`): a plain variable, a `var`, a part of a tuple, or a parameter and a variable of its function's body. 1.16.0 refused only some of these. Give one of the two another name, or write `:=` to change the first.
- Changed: A variable can't have the name of a built-in one that a line of the script above it reads, as on TradingView (`CE10190`): below `first = hour`, the line `hour = 99` is refused (`PF-E2116`). 1.16.0 ran such a script. Give the variable another name.
- Changed: A function with the name of a built-in one that calls this name itself, as `nz(float x) => nz(x)`, is refused with `PF-E2056`: a function can't call itself. 1.16.0 took the inner call for the built-in function. Give your own function another name.
- Changed: A call of a function above its definition is now refused in every form with `PF-E5108`, as on TradingView (`CE10271`). 1.16.0 refused the plain call and ran others, such as `reader() => array.from(later()).get(0)` above `later() => 2.0`. Put the definition above the call.
- Changed: A name without a type can't start as `na` in any form, as on TradingView. `var x = na`, `x = (na)`, an `if` or a `switch` that gives nothing else, and a tuple with `na` at the place of that name are refused (`PF-E2061`), and so are a function that gives nothing but `na` (`PF-E2111`) and `na` for a parameter without a type (`PF-E2112`). Write a type in front of the name, or `float(na)`. 1.16.0 refused only `x = na`. A bool takes no `na` in more places (`PF-E2042`, `PF-E2044`, `PF-E2069`): as the default of a field, as the first value in `array.new_bool()` and `matrix.new<bool>()`, in `unshift`, `insert` and `fill`, and where every arm of a choice is `na`.
- Changed: A name without a value, as in `x = strategy` (`PF-E2152`), and more names than values, as in `[a, b, c, d] = ta.macd(close, 12, 26, 9)` (`PF-E2151`), are now refused with a sentence, also fewer names than values where the program could not be built. In 1.16.0 the C++ of the first did not compile; the second ran, and `d` was 0.
- Fixed: Two kinds of script are no longer refused for an `na`: a comparison with a request that has no data, such as `request.security("OTHER:SYMBOL", "D", close) == 5`, and an object that takes `na` for a number between a field of an enum and a bool field, as in `Order.new(Side.long, na, true)`, or for a table in front of a bool field, as in `Panel.new(na, true)`.
- Changed: `math.random` with a seed now gives TradingView's numbers, one stream for each place in the script and each seed; each execution takes the next number, so a loop gets a new number on every pass. A place used to give one number for each bar. In a request the numbers are those of the requested bars, and a request whose timeframe is only known during the run can draw, too; it was refused. Convert and compile your scripts anew.
- Fixed: With `calc_on_every_history_tick = true`, a `varip` of every type, an array, a matrix, a map and an object, too, now gets its first value once in a run and keeps what was written to it; 1.16.0 treated it like a `var`. An object made after a bar opened stays as it is when that bar is calculated again. `x[1]` of a `varip` is the last value of the bar before in every calculation of a bar, also with `calc_on_order_fills`, as on TradingView; it was the value of the calculation before ([#823](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/823)).
- Fixed: An object of a declared type in a `varip` array, matrix or map keeps what a calculation wrote into it when the bar is calculated again, unless a `var` or `varip` variable holds the object itself. In 1.16.0 it went back to its state at the bar's open.
- Fixed: A list that a `varip` shares with another `varip`, with an object in one or with a `var` stays shared through every calculation of a bar, as on TradingView. Before, one of the names missed what the other wrote, or lost it with the next calculation.
- Fixed: A `request.security()` of a constant now counts as that constant, whatever its symbol and timeframe and however they are written, as on TradingView. `strategy.risk.allow_entry_in()` took such a request only with all three written on the spot, and only for a direction constant.
- Fixed: A request now has its value from the chart's first bar on, as on TradingView, where it asks for a number, as in `request.security(syminfo.tickerid, "D", 5)`, for a name that stands for a number or a text and that no other line writes, as in `length = 10` and `request.security(syminfo.tickerid, "D", length)`, for a function that gives a number, as `seven() => 7` does, for a constant such as `strategy.direction.long`, or for a tuple of written numbers and such constants. In 1.16.0 it was `na` until the first requested bar had closed. An input still waits for that bar, as on TradingView. So does `math.pi`, as before.
- Fixed: `request.security_lower_tf()` now takes `ignore_invalid_symbol`. With `true`, an invalid symbol gives an empty array on every bar. The run stopped there before ([#795](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/795)).
- Fixed: Long scripts convert, and faster. A chain of more than 512 terms of one kind, such as `a + a + a + ...`, `a * a * ...`, `a / b / ...`, `a % b % ...`, `a and b and ...` or `a or b or ...`, was refused because it counted as nesting. A `ta.*` length behind a chain of more than 33 names read a variable that had no value yet. Thirty lines that each use the one before it twice could keep the converter busy for more than a minute, and in one case it was still at work after fifteen: where the length of an indicator or the symbol or the timeframe of a request depends on the last of them, or where the script has an array, too. They convert within seconds now. The limit of two minutes for one conversion (`PF-E0010`) now counts the processor's time, so waiting on a busy computer no longer ends a conversion ([#787](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/787), [#794](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/794)).
- Added: A limit on how far a script may grow while it is converted. A function that keeps values from bar to bar is written once for each way a call reaches it, so in a chain of functions that each call the one before twice the copies double with every line. Past the limit the script is refused with `PF-E0048`, which names the function and its line, or with `PF-E0049`, which names the place of the value; both give the number of copied parts and the limit. The new keyword-only option `expansion_limit` of `transpile()`, `transpile_full()`, `transpile_with_request_inventory()` and `gate/glue.py` sets it. The default is at least ten times what the largest script needs that PineForge is measured with.
- Fixed: `a.copy()` and `T.copy(a)` now work for an object that has an array as a field and is kept from bar to bar. Both objects hold the same array until the bar of the copy ends; from the next bar on each has its own. The script was refused with `PF-E5012`. A copy of `na` of such a type is `na` ([#786](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/786)).
- Fixed: A script whose only `ta.vwap` or `time()` call stands inside a tuple now compiles.
- Fixed: `max_lines_count`, `max_boxes_count` and `max_labels_count` now also take a constant name or an expression. They were ignored there, and the script got 50 drawings of each kind. A count above 2147483642 is refused there as well (`PF-E0036`), also that of `max_polylines_count`.
- Added: `matrix.median()` of an `int` or `float` matrix, written `matrix.median(id)` or `id.median()`. It is the median of the matrix's elements by the rule of `array.median`: `na` elements are left out, an even count gives the mean of the two in the middle, and a matrix without a number gives `na`. It was refused, and in an arm of a `switch` it gave 0.0 with only a warning.
- Fixed: `matrix.concat` adds the rows of the second matrix to the first matrix itself and gives that matrix back, as on TradingView. It used to set the two side by side in a new matrix ([#848](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/848)).
- Changed: `matrix.concat` refuses a second matrix with elements of another type (`PF-E2115`), such as a `matrix<float>` for a `matrix<int>`; whole numbers go among decimals. The C++ of such a script did not compile in 1.16.0. Create both matrices with one type.
- Changed: What goes into an array, a matrix or a map must have the type of its elements, as on TradingView. `sizes.push(1.5)` is refused for an array of whole numbers (`PF-E2095`), and so is a whole array, row or matrix with elements of another type (`PF-E2115`). The same holds for a map's key and for the value that `includes()`, `indexof()` and `lastindexof()` look for. 1.16.0 stored the `1.5` as 1 without a word. Write `int(x)`, or make an array of floats. An int still goes among floats.
- Changed: An array, a matrix or a map is refused where another type is declared and PineForge can't turn it into that type: with `PF-E2117` for a variable or a field, such as `array<float> x = sizes` with whole numbers in `sizes`, and with `PF-E2095` for an argument. So is a collection of another kind, such as a matrix where an array is declared. TradingView refuses a `matrix<int>` where `matrix<float>` is declared, too. The C++ of such a script did not compile in 1.16.0, apart from a few forms. Where a function changes the collection by its second name, with `array<float> x = sizes` and `x.push(1.5)`, the 1.5 was stored as 1; that form is refused, also where only whole numbers are put in. The array of an earlier bar in a declaration, `array<float> x = sizes[1]`, ran and kept the elements that `sizes` has. And where a name without a type gets the other array on a later line, as with `x := sizes` below `x = array.from(1.5)`, it held whole numbers from the start, so the 1.5 was 1. Declare the type that the value has, here `array<int>`, or put the elements into a new collection in a loop. A new array in the declaration itself gets the declared elements: `array<float> x = array.from(1, 2)`.
- Changed: A third argument of `matrix.concat`, which Pine does not have, is refused at conversion (`PF-E5025`). Before, `true` set the two matrices side by side and `false` set the second one below the first. For side by side write `matrix.transpose(matrix.concat(matrix.transpose(a), matrix.transpose(b)))` ([#848](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/848)).
- Changed: `matrix.add_row()` takes the place of the new row by Pine's name `row` alone, and `matrix.add_col()` that of the new column by `column`. A call with `row_index` or `col_index`, which 1.16.0 took as well, is refused (`PF-E5025`).
- Fixed: A `strategy.risk` rule whose value is fixed before the first bar now holds from the first bar on, wherever its line stands and however the value is made: a constant, an input, a script function, a `switch` or an `if`, a tuple, a text put together. `strategy.risk.allow_entry_in()` does so too. Only a rule whose value can't be known before a bar begins at its line; in 1.16.0 every rule began there.
- Fixed: A method call now follows the type of its receiver. An array, a map or an object that shares its name with a table lost its method calls, and so did one named `size`, `position`, `chart`, `display`, `table`, `polyline`, `ticker`, `splits`, `earnings` or `dividends`, as in `ticker.size()` ([#812](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/812)).
- Fixed: More scripts with a `table` compile: with a method of the script's own on a table, a function whose only line calls a method of one, an object that takes one in its constructor, and a function that is called at two places and keeps a table out of an array in a `var`.
- Fixed: A script that keeps `strategy.position_entry_name` in a variable, or joins it to another text, now compiles.
- Fixed: More functions take their arguments by name, too: the calls of `line`, `box`, `label` and `linefill`, `chart.point.copy`, `na`, the conversions `int`, `float` and `bool`, as in `int(x = close)`, and the functions and methods of arrays, among them the array itself, the bias of variance, standard deviation and covariance, the rank of min and max, and the separator of join. A conversion gives the same value with the name as without it: `bool(x = na)` is false. Before, a drawing call with its handle by name did nothing or read 0, `na(x = ta.sma(close, 50))` was always true, and the conversions were refused ([#620](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/620), [#634](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/634), [#812](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/812), [#817](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/817)).
- Fixed: Every built-in constant may now stand wherever a value of its type may stand: in a variable, an array, a field, a comparison, an argument, an arm of a choice or an input's options. That goes for the constants of drawings, such as `shape.circle`, `plot.style_line`, `text.align_left`, `location.abovebar` and `extend.both`, and for `earnings.actual`, `dividends.gross`, `splits.numerator` and the like. 1.16.0 refused them outside the calls that they belong to (`PF-E1078` for drawings). Printed, each is the text that TradingView prints, such as `AboveBar` for `location.abovebar` ([#812](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/812)).
- Fixed: `adjustment.none`, `adjustment.splits` and `adjustment.dividends` are texts, as on TradingView; 1.16.0 gave numbers ([#765](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/765)).
- Fixed: `color.from_gradient` now gives the colour of the gradient, also with an `na` end; it gave a placeholder. `xloc`, `yloc` and `extend` now take a value held in a variable ([#738](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/738)).
- Fixed: `color.rgb()` with constants takes a red, green or blue above 255 as 255 and one below 0 as 0, as on TradingView, also in the default of a color input and where a function takes the constants. 1.16.0 kept the last eight bits: `color.rgb(256.5, 0, 0)` had a red of 0. With an input or a value from the bars nothing is cut, as on TradingView: what lies beyond eight bits goes into the parts behind it. With a red of -1 green, blue and the opacity are 255, too.
- Fixed: `color.new()` cuts the fraction of a constant transparency, as on TradingView: `color.t(color.new(color.red, 10.5))` is 10. 1.16.0 gave 11. A transparency from an input or from the bars, and that of `color.rgb()`, is still rounded: 10.5 gives 11.
- Fixed: An indicator that stands inside an expression and reads a variable with a source input, as in `src = input.source(close)` and `ta.sma(src, 5) - 1`, takes the value that the variable holds, as on TradingView, also where it is a `var` or the script writes it again. In a run that was given no timeframe 1.16.0 gave `na` for a `var`, and behind a second write it still read the input.
- Fixed: A call that changes something now also runs inside an argument whose value PineForge drops, in the order of the parameters: in a `table` call, in the color, style, size or tooltip of a new `line`, `box`, `label` or `linefill`, and in the alert arguments of an order call. `table.cell(t, 0, 0, str.tostring(array.shift(queue)))` left the array as it was.
- Fixed: In an expression such as `a.read() + a.next()`, where `next` changes the object, the left side is now worked out first also when the object has the name of a group of built-ins, such as `math`. 1.16.0 left the order to the C++ compiler there, so a counter that starts at 0 could give `11` instead of `01`.
- Fixed: A function, a method and an arm of an `if` or a `switch` now give whatever their last line gives: a drawing, also one out of `band.get_line1()`, a table, an object, an array, a map, a matrix, the values of `ta.bb(...)` or `ta.macd(...)`, and a tuple out of an `if`, a `switch`, a loop, a request or another call. Before, a drawing came back as `na`, an array from an arm stayed empty, and the other forms stopped the conversion or the C++ compile.
- Added: A function can give a list of drawings together with other values, as in `pair() => [line.all, line.all.size()]`; so can `box.all` and the other kinds, a drawing out of such a list and the levels of a pivot. 1.16.0 refused this example (`PF-E5086`).
- Fixed: An `if` and a `switch` can now choose between two objects of one type, or between two drawings, as `?:` can: `x = if close > open` with `a` and `b` in its arms, and then `x.v`. 1.16.0 refused such a script at the first field or method of `x`.
- Fixed: An array that a function gives back is the array itself and can be handed on, whatever variable holds it: `addTwo(getHeld(held))` changes `held`. 1.16.0 refused it with `PF-E5023`. It also refused a call that makes an array in an arm of a `?:`, as in `total(close > open ? prices.copy() : prices)`, which now works too.
- Fixed: `b = a[k]` with a `k` that the script works out is now the array itself on a bar where `k` is 0, so a later change of `a` shows in `b`. It was a copy, in 1.16.0 too.
- Changed: A call that PineForge can't run, and a function that Pine does not have, such as `math.rond` or `ta.smaa`, are now errors in every arm of a `switch`, as they are everywhere else. 1.16.0 only warned there, and the script ran with 0, `na`, an empty text or what was left of the call: a request in another currency gave prices that were not converted.
- Fixed: A constant or a built-in variable called as a function, such as `math.pi()` or `syminfo.mintick()`, is now an error: write it without the brackets. They gave 0, `na` or an empty text.
- Fixed: A `math` function written without a call, such as `x = math.abs`, is now refused with `PF-E5036`, as on TradingView; it got a made-up value. Write the call, as in `math.abs(close)` ([#745](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/745)).
- Added: Both strategy setters now take `max_unfilled_orders`, a limit on open orders with no fills. The effective settings receipt shows the limit, which defaults to 100000.
- Added: `run_backtest_full` and `run_backtest_full_checked` now hand the `bar_magnifier` number on as it is. 0 is off, a positive number is on, and a negative number means that the caller gives none, so the script's `use_bar_magnifier` decides. In 1.16.0 a negative number switched the magnifier on, and a script that declares the magnifier could lose the 0 of a run without timeframes.
- Changed: `strategy_set_override` now refuses an unknown key or a bad value, as its checked twin does. That strategy handle can't run any more; free it and create a new one. What the call takes during a run counts for the next run. `strategy_set_input` stays permissive. 1.16.0 ignored such a key or value.
- Changed for programs that read the receipts: the confirmed-bar receipt no longer has the list `orders`, which releases 1.3.0 to 1.16.0 wrote, and certifies no order shape. `strategy_order_shapes_receipt` still describes every order call. `unresolved` now says for `barstate.ishistory`, `isrealtime`, `islast` and `islastconfirmedhistory` whether they are read on the chart or inside a request. The expression of a request stands there as the script wrote it; 1.16.0 could put one of the converter's own names into it, such as `second__pfhist1`.
- Added: Where the run chooses the timeframe of a request, for example through an input, the library exports `strategy_requested_periods_receipt` and `strategy_requested_periods_api_version`. The receipt names the timeframe that a live run registered for each request when it began.
- Fixed: A request of another symbol now finds its feed and its symbol data also where the script writes the ticker without its exchange, or in small letters. 1.16.0 looked for the written text alone.
- Fixed: A request whose symbol is a ticker without its exchange now reads the chart only when the chart shows the listing that TradingView gives for that ticker (`pro_name` in the symbol data). On another listing of the same ticker it is a request of another symbol; 1.16.0 read the chart there, too. That goes for a ticker that is written as a text, such as `"BTCUSDT"`. A script that requests `syminfo.ticker` itself reads the chart, with the warning `PF-W2020`; if the symbol data name another listing for that ticker than the chart's, the run now stops before its first bar and says what to write. For the chart's own symbol write `syminfo.tickerid`. Capital and small letters count alike: the chart's own id in small letters reads the chart, where 1.16.0 found no data.
- Added: The new warning `PF-W2020` names a request of `syminfo.ticker`, as in `request.security(syminfo.ticker, "D", close)`, also where the request gets it from a variable, an input or a `?:`. That is the ticker without its exchange: TradingView may take another exchange's market for it, while PineForge reads the chart's own bars, as 1.16.0 did without a word. Write `syminfo.tickerid`. The hints of other warnings that recommended both names now name `syminfo.tickerid` alone.
- Fixed: An unknown name in a group of built-ins, a field that an object doesn't have, a missing argument that `PF-E1088` doesn't name and an unknown function are now refused in TradingView's words, and the message marks the whole name: `PF-E5105`, `PF-E5106`, `PF-E5107` and `PF-E5108`. Some of them got a made-up value, and the message marked only the first word. `array.size()` without its array, which 1.16.0 took, is refused with `PF-E2025`.
- Fixed: A method that a value doesn't have is now refused in TradingView's words, at its name (`PF-E5115`). With `v = ta.sma(close, 3)`, `v.size()` gave C++ that did not compile in 1.16.0; with `v = close` its message said that `size` isn't implemented. On a table 1.16.0 took such a call, as `mark.no_such_name()`.
- Fixed: The history of a call in a branch that some bars skip counts those bars, too, where the call has named arguments, stands in the subject of a `switch`, has a choice in it or is the offset of another history. With `f(float v) => v`, `close > open ? f(v = close)[1] : na` gives the close of the bar before, as on TradingView. It gave the close of the rising bar before.
- Fixed: An `if` or a `switch` that gives a value now sets its variable also when a branch declares a variable of the same name ([#724](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/724)).
- Changed: `strategy()` now refuses a negative `margin_long` or `margin_short` with `PF-E5104`, as on TradingView (`CE10039`). Zero stays valid.
- Fixed: Functions and methods can now ask `na()` of an array's earlier value before they read its elements. An array that is not there yet is missing, which an empty one is not ([#699](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/699)).
- Fixed: A function that a request calls can now keep a whole number from one requested bar to the next, however large it is, change it with `+=` and the like, and find it missing: `int prev = bar_index[1]` is `na` on the first requested bar. A missing one could become -2147483648 there.
- Fixed: A variable or a parameter of type `float` stays a float in a `request.security` expression when it holds a whole number, as on the chart. After `float x = bar_index`, `request.security(syminfo.tickerid, "15", x * x)` turned negative from `bar_index` 46,341 on, and `math.abs(x) / 2` lost its half. The same held for a function `f(float v) => v * v` that a request calls with a whole number. 1.16.0 gave these wrong numbers without a message.
- Changed: `strategy()` now refuses a constant `slippage` outside 0 through 1000000 ticks with `PF-E5103`, and `strategy.exit()` rejects a single trailing argument (`trail_points`, `trail_price` or `trail_offset`) without `profit`, `loss`, `limit` or `stop` with `PF-E2094`. Both used to compile; TradingView refuses them with `CE10041` and `CE10042` ([#688](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/688)).
- Changed: `strategy.exit()` without any exit level is now refused with `PF-E2100`, as on TradingView (`CE10042`). Give it `profit`, `loss`, `limit`, `stop` or a trailing pair, or close at the market with `strategy.close()`.
- Changed: `strategy.risk.max_position_size()` with a negative number is now refused with `PF-E2099`, as on TradingView (`CE10039`). Pass a positive number, or leave the call out for no limit.
- Changed: `request.security()` without an expression is now refused with `PF-E1088`, and `request.security_lower_tf()` has that code, too. Pass what the request should give back.
- Changed: A text that is no timeframe, such as `"4H"`, is now refused when the script is converted, with TradingView's words: `PF-E1098` in a request, `PF-E1099` in `time()`, `time_close()` and `timeframe.change()`, `PF-E1100` in `timeframe.in_seconds()`. 1.16.0 read `"4H"` as 4 minutes. Write minutes: `"240"`. Where only some runs use such a text, as in an arm of a `?:`, an `if` or a `switch` or behind a condition, the script converts, and the run that uses it stops with the same words. 1.16.0 refused some of these scripts, such as one with `"1Q"` in an arm that no run takes.
- Changed: A request without data now stops the run only where its value decides something: an order, how the run goes on, or a position, a count or a length. Where it is only drawn, logged or formatted it is `na`, with a note or a warning that names the request; where the script keeps it, the run stops when something that decides reads it. That holds for another symbol without bars and for company figures, and now also for `request.economic`, `request.quandl` and `request.seed` and for the ids of `ticker.renko`, `ticker.kagi`, `ticker.linebreak`, `ticker.pointfigure`, and of a `ticker.modify` that changes a setting or names another symbol, which 1.16.0 refused. A function or a method that the script never calls makes no request, and `PF-W1556` names it where a call would be refused. 1.16.0 stopped the run already where such a value was formatted or kept for display, and gave `na` without a word where the expression of another request read it.
- Fixed: A footprint can now be handed to a method of the script, as to a function, and read there with `delta()`: `method total(footprint this) => this.delta()`. 1.16.0 refused such a script.
- Fixed: An indicator now takes the length that its own line reads, as on TradingView, on the chart and in a request. 1.16.0 took the value that the variable has at the end of the script: with `n = 5`, `a = ta.sma(close, n)` and then `n := 9` it averaged nine closes. Inside a request it refused such a length (`PF-E3042`). Where a request can't know the value at its line, `PF-E3107` now refuses the length and `PF-E3106` the flag. This is a limit of PineForge; TradingView runs such a script. Write the number into the call, or finish changing the variable before the request.
- Added: The new warning `PF-W2015` names the lines where `strategy.exit` uses one written id both with and without `from_entry`. The two calls share one exit: when a price of the call with `from_entry` has filled and no lot of that entry is left, the other call ends too and covers no later lot. The results can differ from TradingView's. Use two ids for two exits.
- Changed: A plot can no longer stand for a number in three places, as on TradingView. After `p = plot(close)` and `q = plot(open)`, `p == q` is refused with `PF-E2066` and `na(p)` with `PF-E2095` (`CE10123`), and so is `float x = plot(close)` with `PF-E2107` (`CE10173`). 1.16.0 took 0 for every plot, so `p == q` was always true. Read the value that is drawn instead: `close == open`, `na(close)`, `float x = close`.
- Added: Four new warnings name a value that a script does not get. `PF-W2016`: a plot that a variable keeps counts as 0 where the script reads it as a number, as in `p + 1` or `p > q` after `p = plot(close)` and `q = plot(open)`; so does a line of `hline()`. `PF-W2017`: in a function that nothing calls, `Held.new(1, 2)` leaves the 2 out if the type `Held` has one field. `PF-W2018`: in `foo x = 1.0` neither Pine nor the script has a type `foo`; an array of such a type, as in `array<foo> xs`, is refused, as on TradingView (`PF-E0050`), where 1.16.0 took it for an array of floats. `PF-W2019`: a color in an imported library of version 5, such as `#12345`, has no parts that a script can read. With a warning the script is converted all the same.
- Fixed: A call such as `hour(time)` has the type of the function also where the script has a variable of that name, for example `hour = "60"`, in a request as on the chart. That holds for every built-in function. In 1.16.0, after `x = hour(time)` and `y = x`, `y` was a text of one character, and in a request `x` was one, too.
- Fixed: Where the script's own variable of a built-in's name can't be seen yet, above its line or outside its block, a request reads the built-in, as in `request.security(syminfo.tickerid, "60", hour)` above `hour = 9`. 1.16.0 gave 9 on every bar.
- Changed: The Python source archive now includes `AGENTS.md`, so the links to it in the README and the contributor guide work offline. The npm package ships only the archive that it loads ([#687](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/687)).
- Changed: `LICENSE` has one sentence more: "The library that ships in this package under its own LICENSE file stays under the Apache License, Version 2.0, also when it is embedded in or linked into Output; these terms do not apply to it." ([#722](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/722))
- Changed: A warning about a request of another symbol now names the call that made the request, `request.security_lower_tf` too ([#646](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/646)).
- Fixed: a function whose lines each read an earlier line more than once converts at once when a request uses it. 1.16.0 followed every such read back to the first line, so each further line could double the time: thirty of them came to no end.
- Fixed: An array that a choice gives keeps its type when its earlier value is read. Invalid Unicode in a text that runs over several lines is marked at its opening quote. A `// @pf-trace` comment can hold an indicator of its own, such as `delta=ta.change(close)`, and records a missing whole number as missing, where 1.16.0 recorded a very large negative one. A request follows a variable through the copies that the script makes of it ([#393](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/393), [#435](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/435), [#492](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/492)).
- Fixed: A function of the script that is called `fill`, `hline`, `plotchar`, `barcolor`, `plotbar` or `plotarrow` now gives its value in an assignment or a calculation; 1.16.0 gave 0 ([#620](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/620), [#646](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/646)).
- Added: A map can hold objects of the script's own types, in declarations and parameters too. When a fill calculates a bar again, the map and the fields of its objects go back to what they were ([#622](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/622)).
- Added: `array.new_color()` and `array.new_table()` make an array of colors and one of tables, like `array.new<color>()` and `array.new<table>()`. 1.16.0 refused the second, except in an arm of a `switch` ([#620](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/620)).
- Fixed: The earlier value of a number of the strategy, such as `strategy.equity[1]`, a count of trades or the average price, is now the value that the script itself read on the bar before ([#625](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/625), [#630]).
- Fixed: A request whose timeframe is put together from several choices no longer asks for timeframes that no bar can have ([#604](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/604), [#630]).
- Fixed: `strategy.order` now hands its `comment` to the engine, so its trades carry it. 1.16.0 dropped it and said that it isn't supported ([#592](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/592), [#630]).
- Fixed: Words of Pine itself may now be names in a script wherever TradingView takes them. `float`, `int`, `bool`, `string`, `na` and `method` may name a variable, a function, a parameter, a field and the like, as in `add(float) => float + 1`, and `range` a part of a tuple, as in `[low, range] = f()`. The name of a group of built-ins may name a method, as in `method strategy(float price) => price + 1`, a type, as in `type line`, a line, a box, a label or a table, and a variable that holds an object, as in `position = Position.new(5)`; `strategy` and `indicator` may name a function. The group keeps its own functions beside it: `float math = close - open`, then `math.abs(math)`. PineForge refused such scripts. An order that leaves out its quantity or a price takes it from the script's own `na` that it sees, as on TradingView. 1.16.0 gave an order beside a tuple's part named `na` its default quantity. A method named `text` stays refused, as on TradingView, and so does an object of the script's own type under the name of a group that the script uses. PineForge also still refuses to calculate with a constant named `na` (`PF-E2106`), and it refuses a function's own variable of that name beside an order outside the function (`PF-E2105`). Give such a variable another name, for example `na_value` ([#812](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/812)).
- Fixed: A method of the script with the name of a built-in one, such as `method get(array<float> this, int i, int step)`, no longer hides it: `list.get(0)`, which the script's own can't take, calls the built-in method, as on TradingView. 1.16.0 refused such a script, or its C++ didn't compile.
- Fixed: A missing table can be written as `table(na)`. PineForge refused it ([#812](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/812)).
- Fixed: The default of an input and its options can now be a constant that the script puts together: `c = color.blue`, then `input.color(c)`, or `word = seed + "ward"`, then `input.string(word)`. 1.16.0 refused such a script, or took an empty text ([#812](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/812)).
- Changed: An input refuses a default that can change from bar to bar, such as `input.int(close > open ? 1 : 2, "Length")` or `input.string(close > open ? "up" : "down", "Word")` (`PF-E5117`): an input has one value for the whole run. 1.16.0 kept the first bar's number on every bar without a word, and gave an empty text. Write a constant as the default and work the changing value out on a line below.
- Fixed: The length of an indicator can be a constant that is declared inside a block or a function. PineForge refused it ([#812](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/812)).
- Fixed: A function may hand its parameter to `request.security_lower_tf` as the value to ask for, as it can with `request.security`, and to `request.security` also a value that reads `bar_index`. PineForge called the parameter an unknown variable ([#812](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/812)).
- Changed: A script of an older Pine version is told so before anything else, with the menu entry in TradingView's editor that converts it. The editor converts from version 3 on, so a script of version 1 or 2 is told to reach version 3 by hand first. A script without a version line is told to add `//@version=6` if it is written for version 6. PineForge could complain about an argument first.
- Changed: A script that imports one of TradingView's own libraries, such as `TradingView/ta/7`, is told so by name, with the steps that take the functions and types it uses into the script. The code is now `PF-E2108`; it was `PF-E2040`.
- Changed: The element of a loop can't have the name of a group of built-ins that the script uses when it is an object of the script's own type, as on TradingView: `for math in cells` beside `math.abs(x)` is refused (`PF-E2065`). Give the element another name. PineForge let it pass.
- Fixed: The first parameter of a method may have `series`, `simple` or `const` before its type, and a method on a colour or on a member of an enum can be called inside a request. PineForge refused both ([#812](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/812)).
- Fixed: Of several definitions of one name a call takes the one that fits its arguments best, as on TradingView: `pick(7)` means `pick(simple int n)` rather than `pick(series int n)`. A definition whose typed parameters take the arguments comes before one without types: with `f(float v) => 2` and then `f(v) => 1`, `f(2.5)` is 2, whichever stands first; 1.16.0 gave 1. Some calls took the last definition, a call with a bare `na` among them: `f(na)` means the narrowest one that takes it now, and of several equal ones the first ([#784](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/784)).
- Changed: Two definitions of one name with the same required parameters are refused (`PF-E2055`), as on TradingView. Until now only those with the same types throughout were ([#784](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/784)).
- Changed: A choice between drawing constants of two kinds, such as `plot.style_line` in one arm and `hline.style_dashed` in the other, is refused, as on TradingView. Take constants of one kind in every arm. Some of these passed with a warning ([#812](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/812)).
- Fixed: An array variable can be `na`, as on TradingView. Until it gets an array, `na(x)` is true and an array function stops the run with TradingView's words. It held an empty array; for one, write `array.new<float>()` in place of `na` ([#832](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/832)).
- Fixed: An empty timeframe in a request (`""`) names the chart's timeframe also when the run makes the chart from finer bars, as `timeframe.period` does. The request read the finer bars.
- Fixed: A function can give back an array that it was handed together with other values, as in `pair(source) => [source, 0]`, or one that it makes of its parameters, as in `f(x) => array.from(x, x)`, also when they have no type. The C++ did not compile.
- Fixed: A parameter whose name ends like one of the converter's own names, such as `value_cs1`, no longer gets in the way of a variable of a block. The C++ did not compile.
- Fixed: A function can hand session hours and time zones on to `time()` and `time_close()` inside a request. They were taken for bar offsets.
- Fixed: `matrix.new()` takes a missing row or column count for zero and reports an infinite size before it creates the matrix.
- Fixed: `m = matrix.new<float>(2)` keeps its two rows. A declaration with a row count alone made an empty matrix.
- Fixed: `matrix.remove_row()` and `matrix.remove_col()` give the removed cells back as an array of the matrix's type. They gave 0.
- Fixed: `na` can be put into a map, an array or a matrix of texts, colors, drawings or objects, and `array.includes()` and `array.indexof()` work on objects and points. The C++ did not compile.
- Fixed: `request.security` can return a choice between a text and `na`, such as `close > open ? "UP" : na`, and the text of a function whose `switch` has no default. 1.16.0 took such a choice, and its C++ did not compile (#802).
- Fixed: Settings of `strategy()` can be chosen by comparing constants, and a missing or wrongly typed setting is refused at its argument. Some of them silently took the default.
- Fixed: A request takes a symbol or a timeframe that a function builds in steps from fixed values and inputs before the first bar.
- Fixed: `table.all` gives the tables that stand, one for each place of the chart. A script that read it did not compile.
- Fixed: An `if` or a `switch` that gives several values can have an indicator in one arm and a written tuple in another: `[middle, upper, lower] = if ready` with `ta.bb(close, 20, 2)` in the first arm and `[float(na), float(na), float(na)]` in the `else`. The C++ of such a script did not compile.
- Fixed: `request.security` in a function can give an object whose fields are worked out from the function's own variables, as in `m := m * 10` and then `Reading.new(bar_index, m)`. The fields are worked out on the requested bars. 1.16.0 refused such a script.
- Fixed: `na()` of a table is true before the table is made, after `table.delete()` and when another table takes its place. It was always false ([#856](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/856)).
- Fixed: A function without types that is called with a table and with a price, as `gone(v) => na(v)` with `gone(close)` and `gone(t)`, now answers for each of them. 1.16.0 never saw that the table was missing.

### Known issues

- An object from `request.security` can't hold an enum, a `chart.point`, a drawing or a list of objects. The script is refused with the reason (`PF-E3131`). Ask for the parts as a tuple and make the object from them.
- Nor can such an object hold a list that is `na` or a field of its own type: the same refusal (`PF-E3131`), the same way out.
- A request that changes a list or an object of the script is refused in a few rare places, such as the first value of a `var` (`PF-E3126`). Write the request on a line of its own.
- A request in a loop is refused when it calls a function that reads what the loop changes (`PF-E3133`). Call the function in the loop itself, without a request.
- A few more rare forms are refused, each with a message that says what to write instead.
- These rare forms are: a variable with the name `na`; a list in an object that `copy()` made; in some kinds of requests the earlier value of `request.earnings()`, `request.splits()`, `request.financial()` or `request.currency_rate()`; one request for the value of an `if` or a `switch` and for a variable that its arms write, in a few forms; and in a loop a request that reads a variable with its value from another request.
- Four rare forms of a request have the value of earlier versions, and a warning says what to write instead. In two of them Pine's value can be another one (`PF-W3016`, `PF-W3017`); the other two nobody has compared with Pine yet (`PF-W3020`, `PF-W3021`). In a fifth form a list that only the request changes stays as it was on the chart (`PF-W3018`).
- A function that asks for another timeframe and reads a `var` variable can see the changes that stand below the call in the same `if`, `switch` or loop, on every requested bar. Earlier versions gave the same values, and nobody has compared this form with Pine yet. Write the request itself in that place instead of the call.
- In a request for a symbol written in small letters, `syminfo.tickerid`, `syminfo.prefix` and `syminfo.ticker` have the chart's spelling. The prices that an order reads are right.
- A request of `syminfo.ticker`, the ticker without its exchange, reads the chart's own bars, also where another exchange's market is meant. `PF-W2020` warns of it. Write `syminfo.tickerid`.
- In a text the sign of a zero can be another one: a rounded number in an `int` variable and a count such as `bar_index` lose the minus sign, and a list or a matrix can write `-0`. Add `0` to the value for a plain zero.
- `array.join()` writes `1.0,2.0`, not `1,2`, where a function whose parameter has no type joins the list that `array.abs()` makes of whole numbers. Write the type of the parameter: `array<int> l`.
- The text of a list or a matrix from an earlier bar is `NaN` on the bars before it existed, such as `str.tostring(prices[1])` on the first bar. Pine stops the script there if it is a list of numbers; the other forms nobody has compared with Pine yet.
- A script that writes one variable thousands of times, as with `r += ...`, converts slowly, because each read of it looks at every write. Our longest test script does so 4,000 times and takes more than 80 seconds of processor time on our machine; 200 such lines cost a tenth of a second, 800 cost two seconds. A script that needs more than 120 seconds is refused (`PF-E0010`). None of more than 9,000 other long scripts that we convert meets this, and scripts convert in about half the time of 1.16.0. Use several variables and add them up at the end: with ten of them that script takes about a quarter of the time.
- After `value = color(x = na)`, without a type in front, `na(value)` is false; in Pine it is true. Here `value = color(na)` does the same. Write the type in front: `color value = color(na)`.
- With `dynamic_requests = false` in `strategy()`, `request.security_lower_tf()` inside another request gives the shorter bars of the outer request's whole bar, not those of one chart bar as 1.16.0 did. Make the request for the shorter bars on the chart, outside of the other one: there it has those of each chart bar.
- `for item in list[1]`, a loop straight over the list of the bar before, walks over today's list. Give the earlier list a name first: `earlier = list[1]`, then `for item in earlier`.

## 1.16.0 — 2026-12-10

- When a non-`var` top-level scalar changes only after `request.security`,
  the call reads its declaration value on the requested bar, directly or
  through a copy. `PF-W2014` names the later writer. A plain assignment
  before the copy and the call takes effect on the requested bar
  ([#530](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/530)).
- An assigned `if` or `switch` is refused with `PF-E5102` when an arm stores a
  value of any type, not only a string, into a variable that a later
  `request.security` call reads, and the script reads the assigned result.
  This covers every arm of a declaration and the first arm of a
  reassignment; a reassignment is refused at its own line
  ([#538](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/538)).
- The time element of a tuple returned by `request.security` keeps the full
  millisecond timestamp (it was cut to 32 bits) and is `na` before the first
  requested bar
  ([#572](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/572)).
- `time_tradingday` reads the engine's symbol calendar when the engine offers
  it, so a night session that opens the evening before an exchange holiday
  names the next open day; with an older engine, and inside a
  `request.security` call on another symbol, it keeps its earlier value
  ([pineforge-engine#1385](https://github.com/pineforge-4pass/pineforge-engine/issues/1385)).
- `ta.highest`, `ta.lowest` and `ta.highestbars` called inside a condition no
  longer count a missing source as one of their last N samples, and the offset
  form reports the newest of equal extremes
  ([pineforge-engine#1404](https://github.com/pineforge-4pass/pineforge-engine/issues/1404)).
- `strategy(calc_on_every_history_tick = true)` now reaches the engine: the
  generated strategy sets `calc_on_every_history_tick` in its configuration,
  with `varip_storage` stating that `varip` state stays outside the rollback
  checkpoint, so the script runs on each history tick of a bar as on
  TradingView, with `var` state rolled back between a bar's executions. The
  setting no longer raises the "not emulated" warning `PF-W1554` (the code
  stays in the catalog). Trades of such a strategy can change. Requires an
  engine whose `PineStrategyConfig` has both fields; regenerate C++ and
  relink
  ([#598](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/598)).

## 1.15.0 — 2026-12-02

- `timeframe.from_seconds()` is no longer refused at translation. It returns the shortest timeframe at least as long as the count of seconds, at most `12M`, the larger unit winning a tie (86,400 is `1D` and 604,800 is `1W`), except where TradingView was measured to answer otherwise: there the count is rounded up to whole minutes below one day and to whole days from one day on, and an exact multiple of 2,628,003 seconds is that many months. Counts TradingView has not been measured on follow the first rule ([#431](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/431), [#508](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/508)).

- `strategy.risk.*` calls whose first argument is written by name (`count =`, `value =` or `contracts =`) now generate the same `set_pine_risk_*` calls as positional ones. Except for `strategy.risk.allow_entry_in(value = ...)`, such a call used to stop the transpiler with an internal error naming the unhandled `strategy.risk.*` call; positional calls are unchanged ([#539](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/539), [#540](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/540)).

- `strategy(backtest_fill_limits_assumption = N)` with a positive whole `N` now reaches the paired engine: the generated strategy sets it in its configuration, so a limit order fills only once the price passes the limit by `N` ticks, as on TradingView. The generated code used to leave it unset. Requires the paired engine 1.15.0; regenerate C++ and relink ([#552](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/552)).

- A negative literal quantity in `strategy.entry`, such as `strategy.entry("L", strategy.long, qty = -1)`, now fails with `PF-E2098` at the literal, naming `strategy.entry()` and `qty`; it used to compile and place a 1-unit order. TradingView refuses it with `CE10039`. `qty = 0`, a small positive literal such as `qty = 1e-9`, and a quantity that is negative only when computed at run time compile as before ([#565](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/565), [#567](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/567)).

- A script variable declared with the name of a built-in variable such as `close`, `high` or `hl2` now reads its own value. It used to read the built-in value without an error, also through `high[0]` inside a `ta.*` call and inside `request.security` ([#423](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/423), [#564](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/564)).

- A variable declaration initialized by an `if` or `switch` whose present
  branches all return nothing now fails with `PF-E5100` at the `if` or
  `switch`. TradingView refuses the same declarations with `CE10098`
  ([#560](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/560)).

- Reassigning with `:=` from an `if` or `switch` whose present branches all
  return nothing now fails with `PF-E5101` at the selection. TradingView
  refuses the `if` form with `CE10173`
  ([#561](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/561)).

- An `if` or `switch` whose result is assigned now fails with `PF-E5102`
  when one of its arms stores a string into a variable that
  `request.security` reads and the script reads the assigned variable.
  TradingView refuses these with `CE10098` for a declaration and `CE10173`
  for a reassignment; the store belongs in a separate statement outside
  the selection
  ([#564](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/564)).

- Generated Pine loops now report the chart bar index and Pine source
  line when a clock sample reaches `loop_timeout_ms` (default 2000 ms per
  loop entry). A loop samples every 256 iterations across entries on a bar.
  The worst case for the added clock overhead is a short inner loop inside
  a tight outer loop: every inner entry costs one clock read.
  Regenerate C++ and relink to apply the watchdog
  ([#440](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/440)).

- A direct same-symbol daily `request.security(..., close,
  lookahead = barmerge.lookahead_on)` now reads the paired engine's historical
  chart publication for [issue #694](https://github.com/pineforge-4pass/pineforge-engine/issues/694) case 5. This emitted C++ requires
  `PINEFORGE_HAS_SECURITY_CHART_PUBLICATION_V1`; offset payloads and other
  request shapes retain their existing route. Regenerate and relink with the
  paired engine.
- `request.security` statement replay for later stores now replays top-level
  `for`, `while` and `switch` writers (including `break`/`continue` and
  non-`var` locals) on the requested clock without warning, and tuple-declared
  names that join through the unread-declaration rule stay outside replay only
  when the request itself reads their history (a chart-only history read no
  longer blocks joining) or when the tuple name is read before its
  unconditional overwrite. Shapes that statement replay still cannot emit fall
  back to reading the chart value and emit compile-time warnings stating that
  the requested value may differ from TradingView's: `PF-W2010` for an
  unreplayable `for`, `for...in`, `switch` or `while` writer (such as
  `for...in`, a `switch` expression used as a value, or a loop/switch with a
  persistent `var` local) and `PF-W2012` for a write inside an `if` expression
  used as a value
  ([#526](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/526),
  [#528](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/528)).
- When a `request.security` replay reads the history of a tuple-declared
  variable, PineForge now warns with `PF-W2013`: the tuple declaration
  cannot be replayed with history, so the request reads the chart history
  instead and the requested value may differ from TradingView's
  ([#564](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/564)).
- A non-`var` top-level scalar variable declared before `request.security` and
  first reassigned only after the request (read directly or through a top-level
  scalar copy, with plain or loop writers after the call) now replays its
  pre-call declaration on the requested clock and returns the requested value
  at offset 0 instead of the chart value, extending the value-copy boundary
  introduced in
  [#393](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/393).
  When a copied source's pre-call declaration cannot be emitted by statement
  replay (for example a tuple declaration), PineForge keeps reading the chart
  value and emits compile-time warning `PF-W2011`. Caveat for history reads:
  because post-call reassignments of such a non-`var` variable are not
  replayed, a non-zero history read (such as `x[1]`) inside `request.security`
  reads the prior requested bar's pre-call declaration value rather than its
  post-reassignment end-of-bar value
  ([#526](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/526),
  [#530](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/530)).
- In the then body of a top-level chart `if`, a direct reassignment such as
  `x := ta.lowest(src, length)` uses the last `length` executions. This covers
  `ta.lowest` and `ta.highest` with literal, input, simple or series lengths,
  and `ta.highestbars` with simple or series lengths. Its offset counts chart
  bars back to the winning execution, including skipped bars
  ([#458](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/458)).
- `ta.sma` called more than once on a bar, for example inside a `for` loop or
  in a function a loop calls, now keeps one sample per bar for that call: the
  input of the bar's last call, as TradingView does. Its window holds the
  last `length` bars' samples. Every call used to add its input, so the
  window held the last `length` call inputs, across bars, and the result
  differed from TradingView on every bar where the call ran more than once,
  with no message. This covers a constant, input, simple or per-bar length.
  A `ta.sma` call that no loop reaches emits the same C++ as before, and
  every other `ta.*` function called from a loop is unchanged. Regenerate
  C++ and relink to apply the fix
  ([#502](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/502)).
- `ta.lowest` and `ta.highest` reassigned in the then body of a top-level
  `if`, the form that uses the last `length` executions (#458, above), now
  stop the run on the call's first execution when a constant or input length
  is zero or less, as on TradingView, with its text for the call ("Invalid
  value of the 'length' argument (0) in the 'lowest' function. It must be >
  0."). Such a call used to return `na` on every bar and keep running. The
  generated call now passes its length to the window as well; a valid length
  computes what it computed before. `ta.highestbars` in the same form keeps
  returning `na` for such a length: TradingView's answer there is not
  measured. Regenerate C++ and relink
  ([#503](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/503)).
- `// @pf-trace` now reads prior values of `time`, `time_close`, `bar_index` and other built-in series even when only the pragma indexes them. An indexed built-in without traceable history reports an error at the pragma ([#486](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/486)).

- `// @pf-trace` can now read bar history such as `close[1]` even when the strategy body never reads that history ([#482](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/482)).

- A `// @pf-trace` expression that reads the history of a scalar built-in, such as `time[1]`, `bar_index[1]` or `strategy.position_size[1]`, now reads the same history buffer as the strategy body. An indexed built-in that has no history is reported as `PF-E5099` instead of tracing its current value ([#486](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/486)).

- String variables named after calendar built-ins, such as `second` or `minute`,
  now compile when concatenated with another string.
- `ta.pivothigh` and `ta.pivotlow` accept a `leftbars` or `rightbars` that
  changes from bar to bar, in both overloads. Such a call used to be refused
  with `PF-E5009` ("Unsupported TA constructor length"); it now reads its
  source and both strengths on every call. Calls with constant or input
  strengths emit the same C++ as before.
- `ta.mom` and `ta.roc` read `source[length]` by bar position, as TradingView
  does: a bar whose source is `na` keeps its place, and the call returns `na`
  when the current value or the value `length` bars back is `na`. They used to
  count back over present values, which read an older value for the `length`
  bars after an `na` bar. Results change only for a source that has an `na`
  bar after its first value. A call that runs only on some bars and reads its
  own held source (below `and`, `or` or `?:`, or in a top-level `if` block) is
  unchanged. Requires the `PineMom` and `PineRoc` APIs in
  `pineforge/source/pine_ta_length.hpp`; regenerate C++ and relink.
- A `ta.supertrend` call whose factor and ATR period are constants or inputs
  now stops the run on its first execution when the factor is zero or less or
  the ATR period is zero or less, with the error a factor that is not a
  constant already raised ("Invalid value of the 'factor' argument (0) in the
  'supertrend' function. It must be > 0."). Such a call used to compute.
  Valid arguments compute what they computed before. Generated code uses the
  paired engine's `PineFixedSupertrend` for these calls, including helper and
  requested-context copies and precalculation, and requires
  `PINEFORGE_HAS_PINE_FIXED_SUPERTREND` from
  `pineforge/source/pine_ta_length.hpp`; regenerate C++ and relink.
- `ta.vwma` follows TradingView's definition, `ta.sma(source * volume, length)
  / ta.sma(volume, length)`, with each of the two averages skipping an `na`
  value on its own. On a bar whose source is `na` the call used to return
  `na`; it now returns the held average of `source * volume` over the new
  average of `volume`, and the two averages cover different bars until
  `length` further bars with a source have arrived. On a feed with no `na`
  source the results can differ from the earlier ones only in the last digit
  of a double. Generated code uses the paired engine's `PineFixedVwma`, which
  wraps `PineVwma` (see the fixed-length entry below), from
  `pineforge/source/pine_ta_length.hpp`; regenerate C++ and relink.
- `ta.iii` and `ta.wvad` are `na` on a bar whose high equals its low, as on
  TradingView; they used to be 0 there. A bar with a range keeps its value,
  a genuine 0 included. Generated code uses the paired engine's `PineIii` and
  `PineWvad` and requires `PINEFORGE_HAS_PINE_FLAT_RANGE` from
  `pineforge/source/pine_ta_flat_range.hpp`; regenerate C++ and relink.
- `ta.sar`, `ta.dmi`, `ta.mfi`, `ta.rci` and `ta.cci` are built from the paired
  engine's Pine-layer types `PineSar`, `PineFixedDmi`, `PineFixedMfi`,
  `PineRci` and `PineCci`, which apply the Pine rule where the engine's own
  class differs (`PineFixedDmi` and `PineFixedMfi` wrap `PineDmiReference` and
  `PineMfi`, which hold the rule; see the fixed-length entry below). Results
  change only on these bars, and in what follows from them:
  `ta.sar` compares prices as a Pine relational operator does, so two values
  within 1e-10 of each other read as equal; `ta.dmi` keeps both directional
  indices on a bar whose averaged true range is zero, where all three results
  used to be `na`, and ADX takes its step on that bar; `ta.mfi` has its first
  value on bar `length - 1`, one bar earlier; `ta.rci` is `na` through bar
  `length - 1`, one bar longer; `ta.cci` is 0 on a window whose mean deviation
  is zero within 1e-10, where it used to divide by a rounding residue.
  Generated code includes `pineforge/source/pine_ta_length.hpp` for the first
  four and `pineforge/source/pine_ta_cci.hpp` for `ta.cci`, and reserves the
  names `PINEFORGE_HAS_PINE_SAR`, `PINEFORGE_HAS_PINE_DMI_REFERENCE`,
  `PINEFORGE_HAS_PINE_MFI`, `PINEFORGE_HAS_PINE_RCI` and
  `PINEFORGE_HAS_PINE_CCI`. Generated code that declares `PineSar`, `PineRci`
  or `PineCci` requires `PINEFORGE_HAS_PINE_SAR`, `PINEFORGE_HAS_PINE_RCI` or
  `PINEFORGE_HAS_PINE_CCI` after the include: an engine whose header lacks
  the type stops the build at an `#error` that names the macro. An engine
  without the header file itself (`pineforge/source/pine_ta_cci.hpp` for
  `ta.cci`) stops earlier, at the `#include`. Regenerate C++ and relink.
- A chart call whose length the script computes on each bar is no longer
  refused with `PF-E5009` for `ta.wma`, `ta.vwma`, `ta.alma`, `ta.linreg`,
  `ta.bb`, `ta.bbw`, `ta.stdev`, `ta.variance`, `ta.dev`, `ta.range`,
  `ta.median`, `ta.mode`, `ta.percentrank`,
  `ta.percentile_linear_interpolation`, `ta.correlation`, `math.sum`,
  `ta.stoch`, `ta.cci`, `ta.mfi`, `ta.mom`, `ta.roc`, `ta.cmo`, `ta.wpr`,
  `ta.cog`, `ta.rising` and `ta.falling`, nor is a per-bar stdev multiplier of
  `ta.vwap`'s bands. TradingView compiles these calls. Each is lowered to the
  function's `pineforge::source::Series*` class of the paired engine, which
  takes the length (for `ta.vwap`, the multiplier) on every call; a length
  that never changes gives the fixed-length call's values. Generated code
  includes `pineforge/source/pine_ta_series_ma.hpp`,
  `pine_ta_series_stats.hpp` or `pine_ta_series_osc.hpp` for the classes it
  uses and requires each class's `PINEFORGE_HAS_PINE_SERIES_*` macro; those
  names are now reserved. A constant or input length keeps its fixed-length
  class. Still refused: such a length inside `request.security`, one a
  function receives from its caller, one that reads a script-level `var` not
  shown to change, a call a loop runs (one written inside a loop, with a
  loop-counter length for example, or in a function or method that a loop
  calls, itself or through other functions: the call runs once on every pass,
  and no TradingView value of such a call is recorded), and any other
  argument of these calls that varies by bar (the `mult` of `ta.bb`, for
  example, which TradingView refuses too).
- A `ta.linreg` `offset` that varies by bar, which TradingView refuses, is now
  refused with `PF-E5009`; it used to be read on every bar. A constant or
  input offset is unchanged.
- `ta.rma`, `ta.sma`, `ta.rsi`, `ta.atr`, `ta.hma`, `ta.vwma`, `ta.mfi`,
  `ta.highest`, `ta.lowest`, `ta.highestbars`, `ta.lowestbars` and `ta.dmi`
  with a constant or input length of zero or less now stop the run on the
  call's first execution, as on TradingView, with its text for the call
  ("Invalid value of the 'length' argument (0) in the 'sma' function. It must
  be > 0."; `ta.rsi` names the argument `y`, `ta.atr` the function
  `'atr'->'rma'`, `ta.vwma` `'vwma'->'sma'`, and `ta.dmi` its two lengths
  `DI Length` and `ADX Smoothing`). Such a call used to compute: `na` on every
  bar for most of them, 100 for `ta.mfi`, and no defined value for `ta.sma`
  and `ta.vwma`. A valid length computes what it computed before. Generated
  code declares these calls with the paired engine's `PineFixedRma`,
  `PineFixedSma`, `PineFixedRsi`, `PineFixedAtr`, `PineFixedHma`,
  `PineFixedVwma`, `PineFixedMfi`, `PineFixedHighest`, `PineFixedLowest`,
  `PineFixedHighestBars`, `PineFixedLowestBars` and `PineFixedDmi` (those of
  `ta.vwma`, `ta.mfi` and `ta.dmi` wrap `PineVwma`, `PineMfi` and
  `PineDmiReference`), including helper and requested-context copies, a
  simple length and precalculation, and requires
  `PINEFORGE_HAS_PINE_FIXED_LENGTH` from
  `pineforge/source/pine_ta_length.hpp`; that name is now reserved. A length
  the script computes on each bar keeps its series class. A `ta.lowest` or
  `ta.highest` call that uses the last `length` executions of a top-level
  `if` body (#458, above) is not declared with these types on the chart; with
  a constant or input length of zero or less it stops the same way (#503).
  Regenerate C++ and relink.
- Generated code requires a `PINEFORGE_HAS_PINE_*` feature macro after an
  engine header's include only when it declares an object of the type the
  macro stands for (the type itself, or the object a simple length builds on
  the call's first execution). A script whose only call of such a function
  declares another type or none used to carry the `#ifndef` / `#error` guard
  as well: a call with a per-bar length (it declares the function's
  `Series*` class, which keeps its own macro), a `ta.lowest` or `ta.highest`
  call that uses the executions of a top-level `if` body, a `ta.supertrend`
  whose factor is not a constant or an input, and a call in a function the
  script never calls. This covers `PINEFORGE_HAS_PINE_SAR`,
  `PINEFORGE_HAS_PINE_RCI`, `PINEFORGE_HAS_PINE_CCI`,
  `PINEFORGE_HAS_PINE_FIXED_LENGTH`, `PINEFORGE_HAS_PINE_FIXED_SUPERTREND` and
  `PINEFORGE_HAS_PINE_FLAT_RANGE`. The include lines are unchanged. A script
  that declares the type keeps its guard; the fixed-length guard, one macro
  for twelve types, now stands with the first of them the script declares.
- A `ta.*` call in a `?:` arm or on the right of `and` or `or`, with no `[]` read on the call, now computes the same values in a run that may precalculate (no bar magnifier, empty timeframes) as in every other run: it is evaluated only on the bars that reach it. Such a run used to fill the call on every chart bar, so with `y = bar_index % 2 == 0 ? ta.sma(close, 3) : na` the closes of the odd bars entered the average. This applies to every `ta.*` function; `ta.ema`, and `ta.sma` on the right of `and`, already behaved this way. Unconditional calls and calls read with `[]` are unchanged.
- An untyped user function now receives the fractional result of an array
  calculation even when another call passes an integer. Previously, a median
  of `2.5` could arrive as `2`, changing formatted comments and order quantities
  calculated inside the function ([#476](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/476)).

- Both strategy conversions and `request.currency_rate` use the host's rate in effect on each bar for the chart and account currencies, in either direction. Without a rate for the pair the request stops the run with the currency-conversion error, or returns `na` with a run warning when `ignore_invalid_currency` is true; other pairs still stop the run ([#376](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/376)).

- The `PF-W1544` warning for recorded earnings, dividends, splits and financial
  data now explains that the request returns `na` for a bar without a recorded
  value ([#459](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/459)).

- `PF-W1520` now says that `syminfo.mincontract` is `na` unless the run
  declares a value for `mincontract` in its symbol metadata. The warning code
  and runtime behavior stay the same ([#459](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/459)).

- `PF-W1520` also covers other symbol fields that the run can supply, such as
  `syminfo.employees`. `PF-W1521` and `PF-W1522` say which field PineForge
  returns `na` for. A condition such as `na(syminfo.pricescale)` can still
  be true.

- The collection-history diagnostics `PF-E6067`, `PF-E6068`, `PF-E6069`, `PF-E6072`, `PF-E6073`, `PF-E6074` and `PF-W5010` no longer show a path into PineForge's test fixtures, their messages are reworded, and so is the explanation of `PF-W5010`. Their codes, arguments and severities stay the same ([#459](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/459)).

- A TA length held in a never-reassigned top-level `var int` literal is no longer refused with PF-E5092 when the script also declares a `method`; a script that declares a user function, `type` or `enum` still refuses it ([#422](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/422)).

- `timeframe.in_seconds(size)` accepts a function-local `var string size`, even though `size` is also a Pine namespace ([#424](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/424)).

- `str.substring` now stops the run when the begin position is after the end position, and counts a `na` begin or end as 0, as TradingView does ([#382](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/382)).

- `str.trim` also removes the other white space and line terminators of the ECMAScript `trim` set, such as U+3000 and U+FEFF, which TradingView removes. It previously removed only space, tab, LF and CR ([#382](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/382)).


- `str.upper` and `str.lower` now apply the Unicode case mappings (Unicode 15.0, no locale rules), including é and É, ß to SS and the final sigma, where they previously changed only ASCII letters ([#382](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/382)).

- A script whose only `str.length`, `str.pos`, `str.match` or `str.substring` call is inside a non-constant `request.security` timeframe no longer fails to build: the helper block that those calls need is kept.

- A compound argument that is passed to a function whose TA length uses the parameter keeps its grouping. With `f(simple int n) => ta.sma(close, 2 * n)`, `f(1 + 2)` builds the length 6, not `2 * 1 + 2 = 4`, and `f(2 - 2)` with `ta.ema` stops like `f(0)` instead of building a length of 2; an argument that is an identifier or a literal generates the same code as before ([#427](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/427); see also [#291](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/291)).

- `math.round` in a constant TA length rounds like TradingView, half away from zero (and decimal-aware with a precision): `ta.sma(close, math.round(9 / 2))` is `ta.sma(close, 5)`, `ta.ema(close, math.round(2.5))` is `ta.ema(close, 3)`, and `ta.ema(close, 1 - math.round(0.5))` stops; the constant folder used Python's rounding (4, 2 and 1). The same rule applies to every constant the generator folds with `math.round` or `round`, including negative ties (`math.round(-2.5)` is -3) ([#428](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/428); see also [#291](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/291)).

- A TA length inside a `request.security` payload that reads a timeframe built-in is sized in the requested context, like the rest of the payload, when the request's timeframe is known before the first bar (a literal, or a value chosen from a closed set of timeframes): `request.security(syminfo.tickerid, "D", ta.sma(close, timeframe.isdaily ? 5 : 3))` is `ta.sma(close, 5)` and `ta.ema(close, timeframe.isdaily ? 0 : 3)` stops; both used the chart's timeframe. A request whose timeframe is chosen at run time from an open set of values now sizes such a length in the requested context too, once for each timeframe it requests, when the request for that timeframe is first created: with a run-time-chosen `"D"` on a chart that is not daily, `ta.sma(close, timeframe.isdaily ? 5 : 3)` is `ta.sma(close, 5)` whether the payload holds the call, passes the length to a function, or calls a function that holds it. The direct form used the chart's timeframe (`ta.sma(close, 3)`), and the two function forms did not build. Other ways for such a request to reach the built-in are not tested and can still size from the chart's timeframe ([#429](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/429), [#438](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/438), [#445](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/445); see also [#291](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/291)).

- String literals containing lone surrogate code points now produce a located compile diagnostic (`PF-E0046`) instead of escaping `transpile()` as `UnicodeEncodeError` ([#435](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/435)).

- `array.new<T>(size, ...)` and its supported typed aliases create an empty
  array when `size` is `na`, and execution continues. A non-`na` size that is
  not finite, is negative, or exceeds the runtime container's limit stops the
  run. See [Array constructor sizes](docs/reference/support-contracts.md#array-constructor-sizes)
  (#436). This behavior dates to 1.11.0
  ([#327](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/327)).

- Stable TA length expressions preserve the required space after the Pine `not` operator when their runtime reset is reconstructed.

- `strategy.risk.allow_entry_in()` now reports `PF-E2097` at the call in local scope, matching TradingView. Move the call to global scope ([#434](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/434)).

- `CompileError` preserves its message and diagnostics when sent from a Python process pool, so a refused script no longer breaks unrelated tasks, and `CodegenInvariantError` keeps its message through a pickle round trip ([#457](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/457)).

- A call of a user function that keeps state of its own (for example a `var`, a history read of one of its variables, or a `ta.*` call), read with `[]` in a ternary arm or on the right of `and` or `or` in a statement of the top level or of a function body, now runs before the branch is chosen, which matches the TradingView trade counts and net profit reported in #456. This applies only when the call passes every parameter positionally with names, literals and operators, and the function and the functions it calls assign only their own variables and call only `ta.*`, `math.*`, `str.*`, the time, timeframe, cast and `na`/`nz`/`fixnan` built-ins, each other, and `array.*` functions on arrays they create; quirk 15 of `docs/reference/known-codegen-quirks.md` gives the exact conditions. Calls without `[]`, reads inside `if`, `switch` or loop blocks, methods, and functions that place orders, alert, log, call `runtime.error`, draw, use tables, requests, maps, matrices or `varip`, write outside their own variables, read an object field or a `strategy.*` variable, or read or iterate a collection they did not create keep lazy evaluation ([#456](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/456)).

- Numeric inputs with positional options compile with their choices in the declared order, and bare `input()` preserves string defaults it can resolve at translation time.

- Bare `input()` follows immutable string aliases, through a flat chain of up to 512 declarations and for a string without a NUL character. Constant comparisons that the generator evaluates, for a bare `input()` default and for the other constants it folds (such as `strategy()` parameters, history offsets and constant request timeframes), treat float operands within the inclusive `1e-10` band as equal, as the generated comparison does. A division or remainder in a bare `input()` default is computed as the generated code computes it, after both operands are converted to doubles.

## 1.14.0 — 2026-11-20

- Generated EMA, TSI, KC, KCW and MACD calls use the paired engine's checked
  source adapters for fixed, input and simple lengths, including helper and
  requested-context copies and precalculation. Invalid lengths are checked
  when the call executes, including with an unavailable source. Keltner calls
  restore their existing seeding context if validation throws. Requires the
  `PineEma`, `PineTsi`, `PineKc`, `PineKcw` and `PineMacd` APIs in
  `pineforge/source/pine_ta_length.hpp`; regenerate C++ and relink.

- `ta.sma` accepts supported lengths that vary by bar, including lengths from inline inputs, local variables, and loop counters. Unsupported lengths that depend on `var` or `varip` still report an error, and tuple declarations that reuse a parameter name in the same function body are rejected before C++ is generated. This also fixes Unicode handling in `str.match` and `na` separators in `str.split`.

- A chart `ta.sma` length that varies by bar is no longer refused with `PF-E5092` because one of the names it reads is a script-level `var` or `varip`: with `var int base = 2` and `n = base + bar_index % 2`, `ta.sma(close, n)` averages each bar's own window, and so does a `var` length that the script reassigns from its own value (`p := p + 1`). A `var` or `varip` length that is not shown to vary by bar keeps its previous handling (the constructor for an admitted literal or an input, the refusal otherwise), as do a `request.security` copy and a length that a function receives from its callers.

- `strategy.convert_to_account` and `strategy.convert_to_symbol` now warn in the run report and return the input unchanged, still in its original currency, when no conversion rate is available ([#376](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/376)).

### Known issues

- Fractional arguments to user functions can be truncated. When an untyped
  function parameter receives a fractional value at one call site and an
  integer at another, the fraction can be lost before the function runs. This
  can change an order quantity: for example, doubling 2.5 can place an order
  for 4 units instead of 5. The first affected release is 1.13.0. There is no
  verified workaround. Fixed in the next release for the reported forms. The
  same truncation remains when the argument's array type cannot be proven from
  syntax (for example values read through `array.get`, `map.get`, UDT fields
  or `for … in` elements); that case is tracked in [#490](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/490)
  ([#476](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/476)).

## 1.13.0 — 2026-11-18

- Strategy sizing constants retain their string values in expressions, aliases
  and helper calls. Host order and risk settings convert these values to their
  numeric representation only at the setting boundary.

- `timeframe.in_seconds` and `timeframe.change` resolve an evaluated empty
  string to the chart period, including input, variable, function-return and
  named arguments. The argument is evaluated once, and nonempty strings keep
  their explicit period. Bare `na` remains accepted; the value returned by
  `timeframe.change(na)` is still awaiting verification against TradingView.
  Non-string timeframe arguments are refused before C++ emission with the
  stable `PF-E2095` type diagnostic and a source location, including input
  values, reassignments, indicator results and helper parameters. Equally
  specific diagnostic templates distinguish primitive types from qualifiers
  using their catalog argument kinds. Dotted builtin signatures retain supplied
  arguments, including escaped string literals and VWAP anchors. (#394)

- Script identifiers spelled like integer-to-float conversion temporaries,
  including the underscore suffixes of nested conversions, now use the
  generator's reserved-name escaping.

- Reference-typed UDT fields keep their type when initialized or reassigned
  with `na`, including array defaults. Drawing handles cross user-function
  and tuple boundaries by value, and `label(na)` produces a missing label
  handle. Polyline locals, arrays, fields and delete methods retain opaque
  handles and argument evaluation while rendering remains a visual no-op.

- Generated function variants and persistent local copies avoid authored and
  generated member names, including names ending in `_cs1` and composed names
  that overlap collection-history or requested-context storage. Persistent
  declarations in sibling blocks also retain distinct storage when a script
  uses their generated spelling. Declarations, calls and history storage use
  the same allocated identities, including when selecting reachable variants
  for emission. Regenerate C++ and relink affected strategies.

- Persistent declarations accept a type qualifier after `var` or `varip`.
  Lower-timeframe requests return independently typed arrays for inline and
  helper-returned tuple payloads.

- Complete nested indentation levels can combine tabs and spaces. Requested
  `na`/`nz` helper parameters retain their bindings beside time operations;
  global tuple declarations and their member histories share one requested
  sample. Uncalled forwarding helpers no longer allocate unresolved TA buffers
  for their unreachable call variants (#372). Bare tuple-element history
  payloads retain their located refusal. Tuple histories rendered through the
  expression visitor, including reads through globals, retain their chart
  series and warning. Resolvable variants of a reachable helper retain their
  TA state even when registered through an uncalled caller. Requested builtin
  tuples reuse their existing sampled results, and mixed-clock tuple history
  uses the registered history diagnostic.

- Built-in size, position, line/label style and shape constants retain their
  string values in variables, selections, function arguments and returns, and
  string input defaults/options. This fixes ambiguous C++ assignments, NUL
  strings, unsupported size inputs and null-pointer string construction (#389).
  Sort-order constants retain their distinct `sort_order` identity through
  defaults and comparisons; invalid string conversions are diagnosed at their
  Pine location, including individual elements of string input options.
  `array.sort_indices` honors a supplied sort direction.
  Scalar function overloads no longer crash during type checking.
  Regenerate C++ and relink affected strategies.

- A zone name the engine rejects now makes calendar-form `timestamp()` stop the
  run at its first evaluation, instead of silently calculating a UTC value.
  The paired engine reports a typed timezone error identifying the failed bar.
  An engine without the typed helper prints the text without the bar prefix, an
  arm that paired releases do not meet. Accepted zones and UTC are unchanged;
  the single `TIMESTAMP_REJECTED_ZONE_STOPS_RUN` switch restores the old behavior
  (the compatibility macros stay in the output of a script that calls
  `timestamp()` with a calendar). Not covered: the unchecked
  `setenv("TZ", ...)` of the sealed branch and the restoring `setenv` or `unsetenv`
  in the same lambda; on ENOMEM the environment stays unchanged and the conversion
  silently uses the previous zone.
  Setting the switch to `False` restores behavior, not the original emitted
  bytes: the timezone macro block and newly reserved names remain.
  Regenerate C++ and relink affected strategies.

- User functions retain array, object and string result types through branch
  returns and history clones. Untyped arguments retain collection element
  types through nested calls and tuple bindings, and reassigned matrix locals
  keep their initializer's matrix type. (#391)

- Deeply nested user-function calls share type-inference work within each
  expression query, including when a return type remains unresolved.

- `array.sort_indices` returns integer indices, accepts typed `array<int>`
  results and honors ascending/default or descending order in namespace and
  method calls, including named arguments. Numeric `na` values sort last in
  ascending order and first in descending order; string arrays use lexical
  ordering. The source array is unchanged. (#392)

- `request.security` keeps the requested-bar history and declaration-time
  value of top-level scalar copies of persistent or reassigned globals,
  including copy chains. A declared float copy preserves an integer source's
  missing value, and replayed updates use the requested `bar_index`.
  Compound assignments in requested selections retain the lexical binding
  of their target and its request-owned `var` or `varip` storage.
  See [#393](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/393).

### Known issues

- Fractional arguments to user functions can be truncated. When an untyped
  function parameter receives a fractional value at one call site and an
  integer at another, the fraction can be lost before the function runs. This
  can change an order quantity: for example, doubling 2.5 can place an order
  for 4 units instead of 5. The first affected release is 1.13.0. There is no
  verified workaround. Fixed in the next release for the reported forms. The
  same truncation remains when the argument's array type cannot be proven from
  syntax (for example values read through `array.get`, `map.get`, UDT fields
  or `for … in` elements); that case is tracked in [#490](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/490)
  ([#476](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/476)).

## 1.12.0 — 2026-11-12

- Pine v6 reports located errors for a missing `color.new` transparency,
  `fill(transp=...)`, calendar-number timestamp defaults in `input.time` with
  a time zone string as the first timestamp argument or a `timezone` keyword,
  literal plot widths below one, and variable or function declarations named
  `range`.
- `input.string`, `input.timeframe`, `input.symbol`, `input.session` and
  `input.text_area` carry never-reassigned global string literals into defaults
  and options, including var declarations; an unproven variable default is now
  a located error instead of a silent empty default, while an option that
  cannot be proven keeps the existing unsupported marker in the manifest.
- Untyped history parameters now infer the enclosing call's primitive type
  through immutable plain locals, fixed-result builtins and user-call variants
  whose result the callee body proves, to the same type family as an explicit
  parameter declaration.
- Pine v6 now refuses an `if` or `while` condition whose numeric value comes
  from a `ta.*` call or a built-in variable such as `strategy.position_size`,
  as TradingView does. Use a comparison such as `ta.change(t) != 0` for a bool
  condition. Bool overloads and Pine v5 libraries keep their existing behavior. (#361)
- A Pine string literal that holds a NUL now keeps its whole length. Codegen
  built every string literal with `std::string("...")`, which is made from a C
  string and ends at the first NUL, so "a", NUL, "b" had length 1 (TradingView
  gives 3), equalled its own one-letter prefix, and two literals that differed
  only after the NUL compared equal. A literal with a NUL is now built with the
  number of bytes it stands for; a literal without one is spelled as before, so
  the generated code of every other script is unchanged. Not covered, and still
  cut at the first NUL as before: the default and the options of the string
  inputs (`input.string`, `input.symbol`, `input.session`, `input.timeframe`,
  `input.text_area`), which the settings receipt and the manifest equal, an
  input title, and the timeframe and footprint-column literals. One comparison
  changes with it: a string input whose default holds a NUL no longer equals
  the literal it was given, because the default is cut and the literal is not
  (the two were equal before only because both were cut). A `var` that is read
  with history and starts from a literal with a NUL was refused (its first
  value put the NUL byte itself into the generated code); it now translates
  and keeps the whole literal.
- Direct retained record fields built from stable `var` arrays, and direct
  plain `var` array aliases, stay live through their creation bar and then
  keep their own copy of the array as it stood at the end of that bar; two
  holders built from one array do not share it. `copy()` of such a record
  keeps its existing compile error. Requested evaluations, collection
  history, nested records and intrabar recalculations keep their previous
  lowering. Regenerate C++ and relink affected strategies.
- `str.split(source, "")` with an empty separator now returns one part per
  UTF-16 unit, as TradingView does: "axb" gives three parts, an accent or a CJK
  character between two letters three, an emoji between two letters four (an
  emoji is a high and a low surrogate, each kept as its own three-byte part).
  It returned the whole string as one part, even for plain ASCII. The empty
  text still has one part, as in TradingView. A separator that is not empty
  splits as before, through the engine.
- A script variable spelled like one of the generator's tuple element bindings (`_tuple_result_0_elem_0`) now gets a private name instead of redeclaring the binding.
- A local declared in a function or method and spelled like a built-in variable now keeps its own type, history storage and reads. Exceptions: a string local spelled like a price field (`open`, `high`, `low`, `close`, `hl2`, `hlc3`, `hlcc4`, `ohlc4`, `volume`) that is read with history in a function requested through `request.security` is still refused, as before; the support check still warns that `bar_index`, `last_bar_index` and `timenow` diverge from TradingView at every read of a local with that name; a script that declares the same built-in name in several callable shapes is accepted where an ordinary name is refused by the shared-Series check; and the confirmed-bar request receipt of a request inside the declaring function names the local by its internal storage spelling.
- A function-local string read with history now keeps its string type in concatenations, so the emitted C++ joins the current and previous values without applying `std::to_string` to a string (#354).
- A function or method parameter spelled like a built-in variable (`close`,
  `high`, ...) now keeps its `[n]` history operator and gives the same values
  as when the parameter has another name (#360).
- A `var` declared in one block no longer shares storage with a plain variable
  of the same name in a sibling block, so it keeps its value across runs (#359).
- A float setting of a built-in indicator computed from an input now keeps
  its fraction, as on TradingView: the multiplier of `ta.bb`, `ta.bbw`,
  `ta.kc`, `ta.kcw` and the `ta.vwap` bands, the factor of `ta.supertrend`,
  the arguments of `ta.sar`, and the offset and sigma of `ta.alma` (#362).
  Regenerate C++ and relink affected strategies.
- `str.length`, `str.pos` and `str.substring` now count and cut text in UTF-16
  code units, as TradingView does: an emoji is two units and every other
  character one. They counted UTF-8 bytes, so an accent counted 2, a CJK
  character 3 and an emoji 4, and a position or a cut after such a character
  was off by the extra bytes. The helpers are emitted into the generated file
  only when its code calls one of the three functions (a call that is only a
  plot argument emits nothing), so every other script keeps the text it had;
  the engine is not involved. A cut between the two units of an emoji keeps
  each half as its own three-byte sequence (the length of a half is one unit),
  the form `str.split` gives its parts. Such a half never occurs inside a text
  that holds the whole character, so three things differ from TradingView:
  joining the two halves again, with `+` or `array.join`, does not give back
  the original four bytes, so the joined text does not equal the original text;
  a search for a half in the text it was cut from finds nothing (`str.pos`
  returns -1, where the one byte the old cut gave was found at the same
  position, and `str.contains` returns false); and a half is not equal to, or
  at the start or end of, a part of that text that holds the whole character.
  A begin position that lies inside the bytes of a text but past its units
  (5 on "a", an emoji, "b") now stops the run; before, it returned the bytes
  after that position.

## 1.11.0 — 2026-11-09

- `str.format_time` now uses TradingView's documented defaults when arguments
  are omitted: `"yyyy-MM-dd'T'HH:mm:ssZ"` for the format and the exchange time
  zone (`syminfo.timezone`) for the timezone. Pass `"yyyy-MM-dd"` and `"UTC"`
  explicitly to restore the previous output. Regenerate C++ and relink
  affected strategies.
- A `when` argument on a strategy order call in Pine v6 now reports `PF-E2081`,
  explaining that v6 removed the argument and recommending an `if` statement
  around the call. Other unknown keywords keep `PF-E2027`.
- Pine identifiers spelled like generated state members or helpers use the C++ name allocator, including history-bearing locals in requested helpers.
- History retention can be selected with keyword-only `history_capacity`
  in `transpile()`, `transpile_full()`, `transpile_with_request_inventory()`
  and `gate/glue.py::transpile_json()`. The JavaScript worker template does
  not pass this option. Without a Pine directive, large constant offsets
  infer sufficient bare history and dynamic offsets select this package's
  5000-slot retention default. Static operator overflow and invalid capacities
  have typed diagnostics. Explicit runtime history bounds
  stop with `pine_runtime_limit` and arguments `limit=max_bars_back`, `max=N`;
  in-capacity warmup reads retain their missing-value behavior. A Pine
  `max_bars_back` larger than `history_capacity` keeps its slots in the
  stores, but the offset checks use `history_capacity` alone. Requested-helper
  history references preserve their C++ members when a helper local or a
  mutable global that the request reads has the same name as one of them.
  Regenerate C++ and relink affected strategies.
- `drawing_capacity`, accepted by `transpile()`, `transpile_full()`,
  `transpile_with_request_inventory()` and `gate/glue.py::transpile_json()`,
  bounds live lines, boxes and labels independently after
  Pine's existing collection step. Creating or copying beyond the selected
  bound stops with `pine_runtime_limit` and arguments `limit=live_drawings`,
  `max=N`. Pine declaration counts keep their ordinary TradingView collection
  behavior; linefills are outside the bound. Typed stops require the paired
  engine catalog's `live_drawings` value. Omitting the option preserves drawing
  emission and collection. The JavaScript worker template does not pass this
  option. Capacities outside the native int64 domain are refused even for
  scripts without drawings. Regenerate C++ and relink affected strategies.
- Typed `array.from()` initializers now match their declared element type, including function-local `var` and `varip` arrays of timestamps.
- Variables initialized from `backadjustment.*`, `settlement_as_close.*` and
  `adjustment.*` constants now use integer storage in emitted C++.
- `int(x)` of a floating value, and a stored `math.floor(x)`, `math.ceil(x)`
  or `math.round(x)`, is a 64-bit integer whatever its magnitude, as in
  TradingView: `int(1.7e12)`, `int(math.floor(1.7e12))` and
  `v = math.floor(1.7e12)` are all 1700000000000. The generated C++ used to
  read such a value outside the 32-bit range as the integer `na`
  (-2147483648), which then flowed into arithmetic as that number. A value
  that does not fit 64 bits, and a NaN, read `na` on every compiler and
  architecture. A variable, function result, record field or int array that
  holds the result of such an expression is `int64_t`, and a function
  parameter that receives one follows. A 32-bit integer `na` (`int(na)`,
  `bar_index`, a narrow input) that meets one of them in a selection arm, a
  position of a tuple-valued selection, a store or a `request.security`
  payload stays `na` instead of becoming the
  number -2147483648. A history read (`int(x[1])`), a builtin float member
  (`int(strategy.equity)`) and a float field of a record (`int(b.v)`) count as
  floating values too. This changes generated C++ for scripts that use these
  forms: regenerate and relink affected strategies.
- Repeated explicit input titles now have separate override keys: the first
  keeps the bare title, and later inputs use `<title>#<n>`, starting at 2 and
  skipping authored titles and keys already assigned. The manifest, effective
  settings receipt and input getters use the same keys. The checked input
  setter now accepts the bare title for the first input instead of refusing
  it as ambiguous; the legacy input setter now sets only the first input
  instead of every input with that title. Repeated explicit titles no longer
  trigger the shared-key warning; remaining collisions involving untitled
  fallbacks still warn.
- A chart TA constructor length that shadows a global input or constant now follows its lexical binding; a series length for `ta.percentile_nearest_rank` now uses the engine's `SeriesPercentileNearestRank` buffer at each call site, including repeated calls from a loop. A call inside a conditional appends only when it runs. `PF-E5092` remains the refusal for a series length of `ta.sma` (#295), and its message names the Pine function (`ta.sma`, not `ta::SMA`) and says that TradingView accepts the call. Every other `ta.*` function keeps `PF-E5009` and its wording, which makes no claim about TradingView: the functions where TradingView refuses a series length too (`ta.rma`, `ta.ema`, `ta.rsi`, `ta.atr`, `ta.dmi`, `ta.macd`, `ta.kc`, `ta.hma`, `ta.tsi`, `ta.rci` and the `atrPeriod` of `ta.supertrend`) and the ones with no recorded result.
- Constant-expression input defaults can size TA constructors while retaining the input getter in runtime resets (#295).
- A `request.security` payload may read a global that is an element of a tuple declaration of a pure user function (`[_, g] = pair(x)` with `pair(value) => [value, value + 7.0]`), directly or through a function that reads it: the declaration is evaluated on the requested bar, as in TradingView, and only the element read is lowered. The function must have a one-tuple-literal body over its parameters, the requested bar's fields and literals, and be called positionally with arguments that have no state. A function with a `ta.*` call, `var`, `varip`, a request or a method, a multi-statement body, and the history of an element (`g[1]`) keep their refusals.
- `line(na)` and `box(na)` emit the same missing handles as typed drawing declarations initialized with `na` (#295).
- Literal `na` in emitted strategy string parameters uses the empty-string sentinel, including `strategy.exit`'s `from_entry` (#295).
- Array bindings destructured from a helper's tuple retain their collection type for built-in method calls (#295).
- `if` and `switch` expressions reassigned to a history-bearing variable update its current Series slot (#295).
- Pine identifiers `bar` and `HUGE` use the existing C++ name escape without changing authored input titles (#295).
- Colliding direct scalar history locals in ordinary functions get declaration-owned Series storage and retain separate call-site histories, including computed initializers that read a same-named global and locals of different scalar families (#295).
- Direct `size`, `first`, `last` and `get` reads of `line.all`, `box.all`, `label.all` and `linefill.all` use live arena order; aliases and mutations raise `PF-E5086`, and `polyline.all` requires engine support (`PF-E5085`) (#295).
- C++ name escaping covers the macros defined by the audited math, limits, C++ wrapper and paired engine headers, retaining authored input keys (#295).
- A keyword argument of a built-in call reaches its own parameter. `timeframe.in_seconds(timeframe = ...)` and `timeframe.change(timeframe = ...)` used the chart's timeframe instead of the named one, `strategy.closedtrades.*(trade_num = ...)` and `strategy.opentrades.*(trade_num = ...)` read trade 0 instead of the named trade, `str.format_time(time, timezone = ...)` read the timezone as the format, `timestamp(timezone = ..., year = ..., ...)` dropped the timezone and a skipped `hour` moved `minute` into its slot, `matrix.new<float>(rows = 2, columns = 3)` built a matrix with no rows and no columns, `time("60", timezone = ...)` and `time_close` read the timezone as the session, and `math.random(seed = 3)` read the seed as the minimum; none of them raised a diagnostic. A keyword none of these calls declares is now refused with the unknown-keyword diagnostic, as TradingView refuses it. Regenerate C++ and relink strategies.
- Strategy order calls report unknown keyword arguments at the keyword
  (#286;
  [#327](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/327)).
- Strategy orders with omitted `qty` use the default size; integer `switch` and
  `if` results with an explicit `na` arm preserve NaN, and
  `strategy.risk.allow_entry_in` retains input-dependent directions (#292).
- `strategy.risk.max_drawdown()` and `strategy.risk.max_intraday_loss()` called with `type = strategy.percent_of_equity`, or with `strategy.percent_of_equity` held in a variable, apply the percentage limit as the positional form does. The keyword and variable forms were read as an amount of account currency, so a limit of 10 halted trading early (#325, #326, #327). Regenerate C++ and relink strategies.
- `max_bars_back(series, DEPTH)` with a `const int` `DEPTH` keeps that many bars of history for the series, as the literal depth does. The named constant was ignored, so history reads beyond the default depth returned `na` (#326, #327). Regenerate C++ and relink strategies.
- A `var` array with a non-empty initializer declared inside an `if` block is initialized when the declaration is first reached, as in TradingView. The generated code reset it to empty and did not apply the initializer, so `array.size` and element reads differed (#333, #327). Regenerate C++ and relink strategies.
- Methods whose first parameter is never referenced in their body now report `PF-E5087` at that parameter, with a hint to use it or declare a function instead.
- Consumed `if`/`switch` selections mixing value and void arms now report located `PF-E5088`; requested void selections keep `PF-E3102`.
- A `request.security` payload that reads the history of an expression inside
  a loop, or at several reads of one helper parameter, commits one history
  slot per requested bar holding the last evaluation of that bar, as
  TradingView does. Every read of the bar sees the history before this bar.
  Regenerate C++ and relink strategies (#287;
  [#327](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/327)).
- `request.security` registers input-derived `lookahead` selections using the
  selected input values, including overrides; choices that depend on bar data
  still report `PF-E1085`. A literal empty timeframe (`""`) now uses the chart
  timeframe instead of being refused; an `if`/`switch` timeframe arm known to
  be empty still reports `PF-E3105`.
  History reads of requested values now compile inside another request's TA
  expression, including aliases and repeated reads. Uncalled request wrappers
  no longer interfere with compiling unrelated direct requests (#294;
  [#327](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/327)).
- `input.enum` options named through immutable enum-member declarations now retain their choices and checked-settings support.
- Array fields in records that stay within one bar preserve omitted and explicit `na` IDs, distinct from empty arrays.
- Copying a record that stays within one bar shares its array fields while keeping scalar fields independent.
- A block-local `string` declaration at top level may now shadow a script-level `float` binding with declared or literal types without sharing storage; every other cross-type shadow keeps its existing refusal.
- A series variable declared or written inside a loop now opens one history
  slot per bar at the first reach and updates it on later iterations, as in
  TradingView. Previously, each iteration opened a separate slot, so `y[i]`
  could read prior iterations instead of prior bars. Expression histories in
  loops also keep one slot per bar, holding its last evaluation. Functions
  read current globals produced by tuple declarations; ordinary `string`
  declarations initialized with `na` reset on each execution; named
  array-constructor arguments bind to `size` and `initial_value`.
  Reassigned ordinary inputs restart from the selected input value at their
  declaration on each bar; `var` and `varip` inputs retain their accumulated
  state. Regenerate C++ and relink strategies
  (#291; [#324](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/324),
  [#327](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/327)).
- Runtime history offsets below 0 or above 10000 stop at the read with an
  error naming the Pine line and offset, before integer narrowing. Constant
  offsets keep their existing behavior (#311;
  [#327](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/327)).
- `timestamp("...")` now accepts full English month names, including
  `"01 February 2024 00:00"`. The existing 64-bit timestamp handling through
  `input.time` and function or tuple results is preserved (#293;
  [#327](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/327)).
- `timestamp("...")` date strings with a `UTC` or `GMT` zone word now give
  TradingView's value for four forms that differed. A negative zone with a
  zero hour keeps its sign (`GMT-00:30`, `UTC-0:30`). Minutes of 60 or more
  are dropped and the hours kept (`UTC+01:60`, `UTC+00:90`). A number without
  a sign after the word is ignored (`UTC30`, `UTC5`). With a numeric offset
  and a word in one string the last one decides (`+0000 UTC+2`,
  `UTC+2 +0000`). `UTC5` and `UTC+2 +0000` are no longer refused.
- `timestamp("...")` with a UTC or GMT zone word of 24 hours or more, for
  example `UTC+24`, `GMT-24` or `UTC+25`, now translates instead of stopping
  with an internal `ValueError`. As in TradingView, the zone word is plain
  arithmetic on the date fields: the value is the fields read as UTC minus the
  signed offset.
- In `//@version=6` scripts and libraries, type field defaults containing calls
  or user-declared variable references now report `PF-E2087` at the default
  expression's first token. V5 sources keep their earlier handling.
- `strategy.default_entry_qty(fill_price)` reads the engine host's query of the
  default order size at a price (`default_entry_qty`); it used to lower to an
  undeclared function, so a script that used it did not build. It needs an
  engine whose strategy host provides the query. The calls TradingView refuses
  are refused too, at the offending argument or call, also inside the arm of a
  switch: no price, a second price, a price given both by position and by name,
  an unknown argument name (`PF-E1088`), and a string, bool, color or
  collection price (`PF-E2083` to `PF-E2086`, only for a type the syntax proves).
- PF-W1505 now explains both EMA seeding modes and names the engine run option
  `series_origin_ms`, passed through the run's `syminfo`. The default first-value
  seed matches TradingView charts with history before the range; when the
  reference starts at the range start, declaring its first bar's open time in
  epoch milliseconds selects `na` for the first `length-1` bars followed by an
  SMA seed. This also applies to `ta.macd` and `ta.tsi`; `ta.kc` and `ta.kcw`
  already start that way in every run, because the generated code applies the
  warm-up to their EMA basis. Declared origins
  start `request.security` at the first whole higher-timeframe bucket at or
  after that time, with plain expressions `na` until its first bar completes.
  In a measured 336-exit reference starting at the range start, 37 exit comments
  differ by default, including 5 finite values where TradingView is `na`; none
  differ with the origin declared. Six corpus cases add, drop or shift 1 to 3
  trades in the first days by default; all six are exact with the declared
  origin. A wrong origin gives wrong values; do not set it for live runs, where
  it has no defined meaning. `ta.rsi`, `ta.rma` and `ta.atr` already use SMA
  seeds. Migration: none; undeclared runs are unchanged. The diagnostic stays
  an unconditional note at each `ta.ema` call; this text change leaves generated
  C++ unchanged.
- Missing integer values remain `na` in float writes, numeric selections,
  float arguments and arithmetic. Explicit float declarations keep fractional
  values after integer initialization. Regenerate C++ and relink strategies.

## 1.10.0 — 2026-11-03

- Since 1.10.0, identifiers and import paths in Pine v6 scripts must be ASCII:
  a non-ASCII character in a name is refused at that character (`no viable
  alternative at character ...`); 1.9.1 encoded such names. Strings and
  comments keep non-ASCII text, spelled as octal escapes in the generated C++
  (#290).
- An affine chart loop proved endless is stopped with the loop-time error when
  its result reaches an effect. Omission is limited to an unused loop statement
  with no calls, whose writes have no readers except self-updates, a break
  condition or one further unused variable declaration. Other flagged loops
  stop when their result is read in a shape not measured, where TradingView
  may drop them. Endless loops in functions, methods and `request.security`
  still never end here while TradingView stops them; data-dependent endless
  loops still hang.
- Pine v6 calls refuse a positional argument after a named argument with
  `PF-E2074` at that positional expression. The check also covers strategy
  declarations, unused functions and v6 library bodies before lowering.
- A v6 counted loop whose start has positive int check evidence now refuses a
  float-typed step during translation with `PF-E2079` at the step expression
  and the hint "Use an int step or a float counter." An unknown start with
  a positively float step still selects a float counter.
- Counted loops can read their own counter in the end and step expressions,
  including when it shadows an outer binding and inside a `request.security`
  helper. The counter now wins over an outer same-named variable. The step is
  read once at counter 0. TradingView measurements establish that direction
  is fixed from the start and the first end read at counter 0, then an end
  that reads this counter is read again at the start before the first
  continuation test. The v6 end also refreshes between iterations. A non-positive
  v6 step stops the run instead of being converted into a positive step.
  This changes generated C++ for explicit-step loops; regenerate and
  relink affected strategies.
- A v6 counted loop uses a float counter when its start has positive float
  evidence, or when its start is unknown and its step has positive float
  evidence, including inside a `request.security` helper. A start whose value
  has positive int evidence keeps an int counter. Without float evidence, the
  existing int route is unchanged; v5 library loops keep their existing
  int-counter route.
  Counter-family inference follows declaration sources in a dedicated query,
  independently of shared expression and storage inference.
  A division in a loop start keeps its fraction unless it is a constant
  division with an exact integer result, which keeps the int route. The float-step
  refusal follows TradingView's check type (a division of two ints is int).
- Float-counter loops accumulate the counter by repeated double addition.
  TradingView's measured loop-end rule admits a counter whose excess beyond
  the end, computed as one double subtraction in the loop's direction, is
  strictly below `1e-10`. The named value `kTvFloatStepEnd` is emitted only
  for float-counter loops. Measured on TradingView at the 0.3 scale (counted
  up to a 9.999e-11 shortfall, not counted from 1.0e-10) and at counter
  magnitudes of about 1, 1e3, 1e6 and 1e9; no magnitude-independent constant
  is claimed; not a constant TradingView publishes.
  `0.0 to 0.3 by 0.1` counts four iterations;
  `0.0 to 2999.9999999999 by 1000.0` counts three.
  A positive infinite step exits after one iteration with a finite end
  and needs no non-finite-step guard.
- Known loop gaps: a float counter passed to
  an untyped helper truncates here, while TradingView passes the fractional
  value (accumulating `twice(x)` from 0.0 to 1.0 by 0.25 gives 2 here and 5
  on TradingView). `array.from(x)` can also truncate a float counter through
  inferred `array<int>` storage. An unknown start from an untyped parameter
  with a positively float step now selects a float counter, independently
  of shared parameter inference. For `f(x)` containing
  `for v = x to 1.0 by 0.25`, TradingView refuses `f(0)` with CE10106 and
  accepts `f(0.0)`. PineForge accepts and runs both with a float counter
  because this inference cannot distinguish their call-argument types;
  refusing the unknown start would also refuse the valid float-argument call.
  Block-local/enclosing-counter bindings and stops inside `request.security`
  have no TradingView tape.
- A Pine v6 function or method reading a later local without an earlier
  visible binding is refused during analysis at the read (`PF-E2075`),
  using the same declaration-order rule as later globals (`PF-E2053`).
  Reading a loop counter or `for ... in` binder after its loop without
  another visible binding is now refused at translate time (`PF-E2054`);
  these reads were previously accepted.
  TradingView accepts a namespace call after an expired block local with the
  same name; PineForge's analysis no longer refuses it, but code generation
  still rejects some such calls (a known gap).

## 1.9.1 — 2026-10-31

- Translation checks the generated C++ against a fixed allowlist and refuses a
  script whose output contains a construct outside it, with a fixed reason and
  no script text in the message (diagnostic codes `PF-E5053` through
  `PF-E5079`). The allowlist now also refuses namespace, mount and
  thread-creation names (`unshare`, `setns`, `clone`, `clone3`, `mount`,
  `umount`, `umount2`, `pivot_root`, `chroot`, `prctl`, `seccomp`,
  `pthread_create`, `thrd_create`, `__clone`, `thread`, `jthread`, `async`),
  and an authored identifier spelled like one of these is renamed with the
  usual escape prefix. A script that uses none of these names and no
  non-ASCII text translates to the same C++ as before, except for the timestamp
  change below.
- Every generated timestamp and time-field lambda that takes a timezone asks
  the engine whether the zone is accepted before it sets the process timezone;
  a rejected zone is read as UTC instead of being set. The generated C++ of
  every script that uses such a lambda changes by that one term, and the built
  strategy calls an engine library function (declared in the engine since 1.8.0),
  so it must be linked against the paired engine library.
- Identifiers, strings and comments in generated C++ are spelled in ASCII:
  non-ASCII identifier characters become encoded tokens and string bytes become
  octal escapes, with the same bytes at run time. A script with non-ASCII text
  generates different C++ text.
- The fallback renderer for a runtime technical-analysis length expression no
  longer rewrites text inside a string literal. It substituted identifier-shaped
  words everywhere in the expression, so a literal that spelled an input
  variable's name or a known string constant's name received that value's
  rendering and could close the literal early; it now substitutes identifier
  tokens only. The fallback is not reached by any script accepted so far, so no
  translated output changes.
- A string literal inside the length argument of a technical-analysis call is
  no longer rewritten when the call sits in a user function. The function's
  parameter substitution and local-variable expansion replaced identifier-shaped
  words everywhere in the argument text, so `ta.sma(close, mode == "fast" ? fast : 10)`
  inside `smooth(int fast)` called as `smooth(5)` compared `mode` with `"5"`
  instead of `"fast"` and chose the wrong length. Both now substitute outside
  string literals only, and so do the three earlier passes of the fallback
  renderer (`timeframe.` members, `math.` members and the words `and`, `or`,
  `not`), which changed the text of a literal such as `"buy and hold"`
  (the fallback renderer). A script
  without a string literal in such an argument generates the same C++ as before.
- A script that loops over every closed trade on every bar to sum profits
  under entry-id or profit conditions now generates a resumable fold: settled
  closed trades are folded once into prefix sums and only the unsettled tail is
  folded again each bar, in the plain loop's order, so every accumulated value
  is identical bit for bit. The per-bar work grows with the trades closed at
  the newest exit time and the trades closed since the previous bar, not with
  the number of closed trades. A script that does not match the loop shape
  generates the same C++ as before.

## 1.9.0 — 2026-10-30

- Generated closed-trade text comparisons against a NUL-free string literal
  call the engine's in-place closed-trade comparison members, introduced in
  the engine release after `v1.8.0`. Generated C++ using these members builds
  only against that paired engine release. Every other shape keeps its owning
  string emission.

## 1.8.0 — 2026-10-29

Planned as 1.8.0, a minor release of the exact engine/codegen pair, paired with
engine `v1.8.0`. This entry records what changed in this repository since
1.7.0 and nothing else: the behaviour changes, the CHANGELOG-only change and
the fixes that ship in the same release. The behaviour changes alter the
published input manifest, the emitted C++ for scripts that read
`strategy.account_currency`, have a persistent declaration whose initializer
depends on earlier statements, have a helper-local `var color` or a
`request.security` rollback hook, use a pivot-levels helper or an array or
matrix history read, bind `fclose`, have a calendar timestamp lambda whose body
identifiers collide with requested-context bindings, or use
`calc_on_order_fills` with growing primitive arrays, maps or matrices, and the
accepted input (line endings, one-line field assignments, an unevaluated
`request.currency_rate`).

### Compatibility and migration

- Pairs with engine `v1.8.0` exactly. Regenerate strategy C++ with this release
  and relink every strategy library against the engine `v1.8.0` headers and
  `libpineforge.a`, even when the C ABI number is unchanged (README
  [Engine pairing](README.md#engine-pairing)).
- **Hosts must recognize the new input type `color`.** The input manifest
  (`transpile_full()` and the Pyodide/glue manifest) now reports every
  `input.color` entry as `"type": "color"` with an unsigned packed
  `0xAARRGGBB` integer `default` (`color.red` is `4294063685`, `0xFFF23645`;
  transparency is included), where 1.7.0 and earlier reported `"type": "string"`
  with a Pine-spelling default such as `"color.red"`. A host with a closed list
  of manifest types needs a `color` arm. Treat the default as a number in
  `0..4294967295`: do not parse it as a signed 32-bit integer, and send its
  decimal text to the native setter (`get_input_int64`). A default that cannot
  be folded to a constant keeps its previous (null) metadata. `supported`, the
  emitted C++, the native setters and receipts, and the C ABI are unchanged.
  `pineforge-hpo` accepts color inputs from its 1.8.0 release (a packed integer
  in `0..4294967295`, booleans refused).
- Every generated strategy library gains the two id-sites receipt exports (see
  the entry below); trading code is unchanged. Apart from that, the emitted C++
  is intended to change only for the scripts the entries below name: those that
  read `strategy.account_currency`, whose persistent declarations depend on
  earlier statements, with a helper-local `var color`, with a helper that reads
  the history of a derived argument, with a pivot-levels helper or an array or
  matrix history read, that bind `fclose`, with a calendar timestamp lambda
  whose body identifiers collide with requested-context bindings, or with a
  `request.security` (for the late-restore change alone, only the
  generated `restore_script_state()` changes, in 72 of the 555 corpus and
  fixture scripts; the other entries change the scripts they name). This is
  the design intent of the pull requests and their tests, not a byte
  comparison of generated C++ against 1.7.0. Nine diagnostic codes are added
  (`PF-E3093`, the refusal for a helper-local `var` of an unsupported type, and
  `PF-E3094` through `PF-E3101`, the refusals of a derived helper-argument
  history) and
  the user-facing text of `PF-E1088` and `PF-W1088` is reworded; the catalog
  schema is not changed.
- Engine behavior changes are described in the paired engine's own release
  notes; this entry does not summarize them.

### Changes since 1.7.0

- Preserve the calendar timestamp lambda's fixed body when a request
  expression also reads a mutable global, helper local, loop counter or tuple
  element whose name matches a body identifier, including history reads.
  Calendar argument expressions still read their requested-context bindings.
- Avoid libc name collisions in generated C++: pivot-level helpers use
  `open_price`, array and matrix history helpers use `open_slot`, and authored
  `fclose` names are escaped. Scripts using either helper change only that
  renamed identifier; scripts binding `fclose` change its escaped spelling.
- Avoid copying growing primitive arrays at each order-fill checkpoint when
  their writes can be tracked completely. Rollback records individual edits;
  bulk operations retain full preimages, and other arrays keep their existing
  snapshots. The generated strategy class of a script that uses this is not
  copyable or movable.
- Avoid checkpoint copies for isolated primitive maps and matrices with fully
  tracked writes. Sparse writes use individual undo records; bulk mutations
  save at most one full preimage per root between checkpoint or restore
  boundaries. Dense writes switch to that preimage after exhausting the
  element-count budget, preserving key order, matrix shape and handle identity.
- Reuse unchanged primitive-array history snapshots when every write can be
  tracked, while preserving detached historical values and order-fill rollback.
  The generated strategy class of a script that uses this is not copyable or
  movable.
- Fix a silent wrong value under `calc_on_order_fills`: a fill recalculation
  that ran after a deferred `request.security` evaluation (for example a late
  margin-call liquidation) restored the strategy checkpoint taken before that
  evaluation and rolled the requested context's own state back (helper-local
  `var` series, requested TA objects, OHLC and expression histories, mutable
  copies and bar-index clocks), while the engine's requested aggregators had
  already advanced. The generated `restore_script_state()` now leaves that
  requested progression alone and still restores the chart's state and the
  merged request results; payloads that keep user calls on the chart's bar
  (the chart-fallback warning) keep their old rollback, and so do the shared
  helper-local `var` series of a script that has such a payload, so the
  late-restore loss is fixed for every script without that warning and not
  for the helper-local state of a script that has it. The emitted C++ changes
  only in that one function; no engine change or ABI change is involved.
- Initialize a persistent (`var`) UDT, array, map or matrix once at its
  declaration, in statement order, when its initializer reads a value computed
  earlier in the statement walk: an earlier declaration, reassignment, field
  write, collection method or global read by a user helper
  ([#226](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/226)).
  The first-bar preamble previously read the zero default. Emitted C++ changes
  only for scripts with such a dependency; independent constructors and
  callable-local declarations keep their routes. A `varip` declaration with the
  same dependency takes the same route, with its storage and once flag left out
  of the `calc_on_order_fills` rollback checkpoint
  ([#258](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/258)).
- Raise currency-conversion errors only when `request.currency_rate` is
  evaluated, not when the call merely appears in a branch that never runs
  ([#228](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/228)).
  No currency-rate data feed is added: an evaluated call stops the run with a
  no-data error. Only the diagnostic text of scripts that previously failed to
  translate changes, and the wording of one warning; a call that names its second argument `to = ...` still
  does not parse, as before.
- Support explicit and inferred helper-local `var color` state in
  `request.security`, preserving persistence, transparency and `na`
  ([#229](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/229)).
  The epoch-width integer and the collection, object and drawing refusals are
  unchanged; the refusal for any other unsupported helper-local `var` type has
  the new code `PF-E3093`.
- Sample the history of a derived helper argument on the requested context's
  own bars in `request.security`: a helper such as `f(x) => x[1]` called as
  `f(close - open)` now reads the previous value of the argument on the
  requested bars, not the chart's bars
  ([#229](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/229)).
  The argument is sampled through one ring per call site, which the
  late-restore rule above leaves alone with the rest of the requested state.
  Shapes that cannot be sampled are refused with located errors, `PF-E3094`
  through `PF-E3101`: a derived history offset that is not a non-negative
  constant integer, a ring capacity that is not representable, a call that is
  not unconditional, a helper that depends on other helpers' state, history
  composed with helper-result history, a mutable global that cannot be
  replayed, and a parameter whose type or width has no lossless history.
  Direct OHLC and time bindings, builtin forms and method envelopes keep their
  existing lowering.
- Accept a UDT field assignment (`:=`, `+=`, ...) as the body of a one-line
  function or method, `set(State s) => s.value := 1`, translating like the same
  body on its own indented line
  ([#230](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/230)).
  A plain-name or subscript target in a one-line body keeps its parser error.
- Fix `input.color` metadata so its default round-trips through the native
  input setter ([#231](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/231),
  [#251](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/251)).
  Python `transpile_full()` and the Pyodide/glue manifest now report
  `type: "color"` and an unsigned packed `0xAARRGGBB` integer default for named
  Pine v6 colors, hex literals and literal `color.new` / `color.rgb`
  expressions, including transparency. Unfoldable defaults retain their previous
  metadata; accepted expressions are unchanged. See the migration note above.
- Fix `strategy.account_currency` to return the declared constant currency,
  falling back to the symbol currency when omitted or `currency.NONE`, and
  support currency-constant comparisons and string concatenation
  ([#227](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/227),
  [#250](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/250)).
  No currency conversion is added; only the value the script reads changes, so a
  script that branches on `strategy.account_currency` can now take a different
  branch than under 1.7.0.
- Accept CRLF and lone CR code line endings like LF across the Python and JSON
  translation entry points, preserving generated C++, diagnostics and literal
  string contents
  ([#230](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/230),
  [#252](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/252)).
  This is the line-ending part of #230; a lone `\r` inside a string literal
  stays data. Output for LF sources is unchanged.
- Report how many order sites create a computed id in one execution of the
  script (not per bar: `calc_on_order_fills` runs the script again after each
  fill). Every generated
  strategy library also defines `strategy_id_sites_api_version()`, which returns
  1, and `strategy_id_sites_receipt(s, json, capacity, required, error,
  error_capacity)`, beside the order-shapes receipt and with the same buffer
  protocol. Its canonical JSON, `{"strategy":{"ids":{"freshPerBar":K}},"version":1}`,
  counts the lowered `strategy.entry`, `strategy.order` and `strategy.exit` sites
  whose `id` is not a literal, once per static call of the function that holds
  them and once per iteration of a `for` loop with known bounds; a loop without a
  static bound or a recursion around a computed id gives
  `{"strategy":{"ids":{"freshPerBarStatus":"unbounded"}},"version":1}`. The
  emitted C++ of every strategy gains the two exports; trading code is unchanged.
- Backfill release notes for earlier codegen releases, including the Security
  entry for GHSA-5www-2x9c-mgr6
  ([#248](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/248)).

## 1.7.0 — 2026-10-25

A minor release of the exact engine/codegen pair, paired with engine `v1.7.0`
and dated 2026-10-25. This entry records what changed in this repository since
1.6.3, and nothing else: three pull requests merged after `v1.6.3`, one of which
changes the emitted C++ and the other two only the repository's own CI.

### Compatibility and migration

- Pairs with engine `v1.7.0` exactly. Regenerate strategy C++ with this release
  and relink every strategy library against the engine `v1.7.0` headers and
  `libpineforge.a`; this applies even when the C ABI number is unchanged
  (README [Engine pairing](README.md#engine-pairing)). Replacing the archive
  alone does not update a statically linked strategy library.
- The emitted C++ changes, as described below: every generated library gains a
  new exported function, the generated constructor gains a guarded statement
  for scripts that do not read closed-trade rows, and the set of reserved names
  grows. The Python API, the diagnostic codes and severities, and the catalog
  schema are not changed; the order-shapes receipt's `host_reads` list gains
  `set_trade_history_streamable` for scripts that do not read closed-trade rows.
- Engine behavior changes are described in the paired engine's own release
  notes; this entry does not summarize them.

### Changes since 1.6.3

- Declare whether the emitted code reads closed-trade rows, and let scripts that
  do not read them opt into streamed trade history
  ([#213](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/213)).
  Generated libraries now export `int strategy_reads_trade_history(void)`: `1`
  when the emitted code reads a `strategy.closedtrades.*` accessor, `0` when it
  does not. The closed-trade count (`strategy.closedtrades` alone) and the
  open-trade accessors (`strategy.opentrades.*`) do not count as reads. For a
  script that does not read closed-trade rows, the generated constructor calls
  `this->set_trade_history_streamable(true)`, guarded by
  `#if defined(PINEFORGE_HAS_TRADE_HISTORY_POLICY_V1)` so that it compiles
  against engine headers that lack the setter; a script that reads closed-trade
  rows emits no such call, and the order-shapes receipt's `host_reads` names the
  setter for non-readers only. The constructor's host calls are now qualified
  (`this->configure_pine_strategy(cfg)`). A library generated by an earlier
  release has no such export, and its absence does not establish that the
  script is a non-reader. What the engine does with the streaming setting is
  described in the engine `v1.7.0` release notes.
- Reserve more names in generated C++ and escape them as `pf_safe_<name>` when a
  Pine identifier uses one (same pull request, documented in the new
  "Identifiers in generated C++" section of
  [docs/PUBLIC_CONTRACT.md](docs/PUBLIC_CONTRACT.md)): the engine namespaces and
  types that `using namespace pineforge;` brings into scope (`report`,
  `report_sink`, `report_sequence`, `source`, `native_calendar`, `pine_color`,
  `RunFailureCode`, `RunFailureInfo`, `QtyType`, `CommissionType`, `XLoc`,
  `YLoc`, `normalize_timezone_for_posix`), the generated C exports
  (`strategy_create`, `strategy_create_checked`, `run_backtest`,
  `run_backtest_full`, `run_backtest_full_checked`, `strategy_free`,
  `report_free`, `strategy_set_input`, `strategy_set_input_checked`,
  `strategy_set_override`, `strategy_set_override_checked`,
  `strategy_set_magnifier_volume_weighted` and the new
  `strategy_reads_trade_history`), the feature macros
  `PINEFORGE_HAS_TRADE_HISTORY_POLICY_V1` and
  `PINEFORGE_HAS_SYMBOL_SECURITY_EVAL_V1`, and the host member
  `set_trade_history_streamable`. A Pine `type report`, for example, now becomes
  `struct pf_safe_report`; before, such a script could fail to compile against the
  1.7.0 engine headers with an ambiguous reference. User-defined type handles
  and `request.security` evaluators use the escaped spelling too. An identifier
  that does not collide keeps its spelling. The existing `CPP_RESERVED` export lists the new
  names; no new reserved-name API is introduced.
- Repository and CI only, no effect on emitted C++ or on the Python and JSON
  contract: the `promote-baseline` workflow refuses untrusted heads and actors
  (SEC846,
  [#242](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/242)),
  and `test.yml` adopts the organization's CI canon
  ([#243](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/243)).

## 1.6.3 — 2026-10-23

A patch release of the exact engine/codegen pair, paired with engine `v1.6.3`
and dated 2026-10-23. This entry records what changed in this repository since
1.6.2 and nothing else: one security fix to the emitted C++, merged from a
private fork (commit `041889818e2206fdf7261574128064fb0b4142ad`), and four pull
requests that change only the repository's own CI, publishing and documentation.

### Security

- Published advisory
  [GHSA-5www-2x9c-mgr6](https://github.com/pineforge-4pass/pineforge-codegen-oss/security/advisories/GHSA-5www-2x9c-mgr6),
  "Codegen can emit C++ calls and type names taken from the input script"
  (severity high, CWE-94). Fixed in 1.6.3 of both packages. The affected
  versions are `pineforge-codegen` from 0.6.4 up to but not including 1.6.3 and
  `@pineforge/codegen-pyodide` from 0.7.0 up to but not including 1.6.3, which
  ships the same Python sources. Images of
  `ghcr.io/pineforge-4pass/pineforge-release` before 1.6.3 contain an affected
  codegen; the 1.6.3 image contains the fixed one. Upgrade to 1.6.3 or later; the
  advisory states the mitigation and the upgrade steps and, like this entry,
  contains no reproduction recipe.

### Compatibility and migration

- Scripts that reached the two affected paths are now refused instead of
  transpiled. A call or member that the codegen has no lowering for ends with
  `<name>(...) is not implemented in PineForge runtime.` where it used to be
  written into the emitted C++; a token that is not a type, in a type position
  or inside `<...>`, ends with a located parse error; and `array.new` or
  `array.from` with an undeclared element type is refused with the same
  "not implemented" message. A script that compiled under 1.6.2 can therefore
  fail with a compile or parse error under 1.6.3, and this is the intended
  effect of the fix. For scripts that stay accepted the emitted C++ is unchanged
  except that the default of an enum-typed element is `na<double>()` (a type
  name that is not a declared user type falls back to its slot's default) and
  `format`, `currency` and `order` values are typed `std::string`. A pair change
  requires regenerated C++ and relinked strategy libraries against the paired
  engine release's headers and `libpineforge.a` (README
  [Engine pairing](README.md#engine-pairing)); regenerate any C++ that an
  affected release produced from a script you do not trust.

### Changes since 1.6.2

- Run every codegen job on GitHub-hosted runners
  ([#237](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/237)).
- Publish to npm only by operator dispatch, in the main-only `npm-publish`
  environment
  ([#238](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/238)),
  and state the npm publishing bound as it now exists: both npm jobs run in that
  environment
  ([#240](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/240)).
- Stop naming a retired private campaign repository in five lines of the
  documentation
  ([#239](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/239)).

## 1.6.2 — 2026-10-21

A patch release of the exact engine/codegen pair, paired with engine `v1.6.2`
and dated 2026-10-21; the prerelease `1.6.2-rc.1` (2026-10-19) pairs with engine
`v1.6.2-rc.1`. This entry records what changed in this repository since 1.6.1
and nothing else: a checker for generated C++ and a reserved-name change in the
emitter, a change of the licensor's written entity, and CI changes.

### Compatibility and migration

- New command `pf-cpp-allowlist` (`pineforge_codegen.cpp_allowlist:main`,
  installed with the package), a checker for a generated C++ translation unit
  that flags dangerous primitives
  ([#210](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/210)).
  It is a denylist with known false positives, a mitigation and not
  proof that a unit is safe (the wording of the 1.6.3 security advisory).
- A script identifier equal to a symbol that the checker refuses when it appears
  bare (`system`, `free`, `socket`, `open` and the rest of the list in
  `pineforge_codegen/codegen/helpers.py`, `LIBC_RESERVED_NAMES`) is now emitted
  as `pf_safe_<name>` instead of the bare libc name, so the emitted C++ for
  scripts that declare such a name changes.
- A pair change requires regenerated C++ and relinked strategy libraries against
  the paired engine release's headers and `libpineforge.a` (README
  [Engine pairing](README.md#engine-pairing)).

### Changes since 1.6.1

- The licensor entity is written exactly as `PINEFORGE LLC` in `LICENSE`,
  `LEGAL.md` and `CONTRIBUTING.md`
  ([#234](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/234)).
- CI: Linux x64 jobs on the pf-ci-spot pool
  ([#212](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/212),
  tracked at fragment b240f6d7 in
  [#215](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/215)),
  credentialed release and deploy jobs kept on hosted runners
  ([#214](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/214)), a
  guarded job and a token-free OIDC job to claim the PyPI `tunaxis-codegen` and
  npm `@tunaxis/codegen-pyodide` names with a 0.0.1 placeholder
  ([#216](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/216),
  [#217](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/217)), the
  App-token owner following the repository owner
  ([#221](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/221)),
  the open Dependabot bumps folded and pinned by SHA with the exact release
  ([#223](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/223)),
  superseded pull-request runs of the gate and test workflows cancelled
  ([#225](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/225)),
  `timeout-minutes` dropped from `gate.yml` and `test.yml`
  ([#233](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/233)),
  and the pull-request suite skipped on draft pull requests
  ([#236](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/236)).

## 1.6.1 — 2026-10-18

A patch release of the exact engine/codegen pair, paired with engine `v1.6.1`
and dated 2026-10-18; the prerelease `1.6.1-rc.1` pairs with engine
`v1.6.1-rc.1`. This entry records what changed in this repository since 1.6.0,
and nothing else: after
[#209](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/209) added
the 1.6.1 changelog entry for `v1.6.1-rc.1`, only the final release-note and
pairing documentation updates landed before `1.6.1`.

### Compatibility and migration

- No Python, JSON, diagnostic or C ABI contract changes.
- Strategies that previously failed native C++ compilation when calling a
  calendar built-in (`hour`, `minute`, `second`, `dayofmonth`, `dayofweek`,
  `month`, `year`, `weekofyear`) with `timezone=` and no positional `time`
  argument, or when initializing a `var` array with `array.from(...)` over
  unary-signed or mixed numeric constants, now emit matching C++ types and
  compile cleanly.
- A pair change requires regenerated C++ and relinked strategy libraries against
  the paired engine release's headers and `libpineforge.a` (README
  [Engine pairing](README.md#engine-pairing)).

### Changes since 1.6.0

- Bind the omitted `time` argument of calendar built-ins (`hour`, `minute`,
  `second`, `dayofmonth`, `dayofweek`, `month`, `year`, `weekofyear`) to the
  active bar's timestamp (`current_bar_.timestamp` on the chart, `bar.timestamp`
  inside `request.security`) when called with a `timezone=` keyword argument
  only
  ([#205](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/205)).
- Infer a single consistent element type across every `array.from(...)` call
  (`var` array declarations, plain declarations and inline arguments alike) in
  `pineforge_codegen/codegen/types.py` and `pineforge_codegen/analyzer/types.py`,
  preserving `int` for integer constants (including unary-signed constants and
  function-local constants) and promoting to `double` when any element is
  `float`. For previously compiling scripts, the observable emitted-C++ change
  is that an `array.from` whose arguments are all integer, including
  unary-signed ones like `array.from(-1, 1)`, now emits `std::vector<int>`
  instead of `std::vector<double>`; with `na` mixed in (`array.from(-1, na)`) it
  emits `int` with the `int` `na` sentinel, as `array.from(1, na)` already did.
  Values are unchanged for arithmetic, since `/`, `%`, `math.max` and the array
  reductions already work in `double`
  ([#205](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/205)).
- Group weekly Dependabot pull requests into one pull request per ecosystem
  (`npm` and `pip`) in `.github/dependabot.yml`
  ([#206](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/206)).

## 1.6.0 — 2026-10-17

A minor release of the exact engine/codegen pair, paired with engine `v1.6.0`
and dated 2026-10-17; the prerelease `1.6.0-rc.1` pairs with engine
`v1.6.0-rc.1`. This entry records what changed in this repository since 1.5.0,
and nothing else: after
[#203](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/203) added
the 1.6.0 changelog entry for `v1.6.0-rc.1`, only the final release-note and
pairing documentation updates landed before `1.6.0`.

### Compatibility and migration

- The analyzer and the code generator do not change behavior: the only edits
  under `pineforge_codegen/` since 1.5.0 are comments and docstrings in five
  files (#202), so the C++ the transpiler emits for a script and the Python
  and JSON contract are unchanged. No diagnostic code, severity or catalog
  schema changes.
- The [release note policy](#release-note-policy) still applies: "A pair
  change requires regenerated C++ and relinked strategy libraries, even
  when the C ABI number is unchanged." Regenerate and relink against the
  new engine's headers and static library.
- Engine behavior changes, including failure codes and the report contract,
  are described in the paired engine's own release notes; this entry does
  not summarize them.

### Changes since 1.5.0

- Remove the 11 gate-corpus pines that copy probes leaving the engine corpus
  ([#200](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/200)).
- Remove the subprocess time limits of CI tests and checks
  ([#201](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/201)).
- Move the recorded US-listed, futures, forex and metal tapes of the tests to
  the private fixtures, and reword the comments and docstrings that cited them
  ([#202](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/202)).

## 1.5.0 — 2026-10-12

This release adds `transpile_with_request_inventory()`, which returns the five
keys of `transpile_full()` plus a request-feed inventory bound to the generated
C++. The release pairs with engine `v1.5.0`, adds diagnostic notes and user
messages, and documents which run owns a report.

### Compatibility and migration

- **`transpile_with_request_inventory()` runs the pipeline once.** Its new
  `request_feed_inventory` field lists every bar request the compiled strategy
  can make, including requests for the chart symbol. The `requests` field
  still lists only requests for other symbols
  ([#195](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/195)).
- **`note` is a third diagnostic severity, and it is nonfatal.** A diagnostic
  is now an `error`, a `warning` or a `note`: `Level.NOTE` in Python and `"note"`
  as the `severity` of a catalog entry and of a JSON diagnostic. A note is
  nonfatal like a warning. `transpile_full()["diagnostics"]` and the success
  envelope's `diagnostics` list warnings and notes, a script with only notes
  still returns `ok: true` and its C++, and a `CompileError` can carry notes
  beside its errors. `transpile()` still returns no nonfatal diagnostics.
  `CompileError.format()` prints `note[...]` where it printed `warning[...]` for
  the codes below. Code written for two severities must handle `note`: read an
  unknown severity as a warning, never as an error. A note does not mean that
  results are unaffected; PF-W1505 describes a warmup approximation.
- **Exactly eleven codes change from warning to note:** PF-W1505, PF-W1508,
  PF-W1509, PF-W1525, PF-W1526, PF-W1527, PF-W1528, PF-W1529, PF-W1530,
  PF-W1531 and PF-W1532. They describe calls PineForge skips as visual only
  (`plot(...)`, `table.new(...)`), earnings, dividends, splits, financial,
  footprint and other-symbol requests whose value reaches only display and alert
  sinks and is lowered to `na`, and the `ta.ema` warmup approximation. Every
  other code keeps its severity. PF-W1502 (`color(...)` cast), PF-W1506
  (`color.from_gradient`), PF-W1507 (drawing setters that drop color, style or
  size), PF-W1078 (visual or style constants) and PF-W1552 (a
  `request.security_lower_tf` whose value reaches only display and alert sinks)
  also speak of visual-only or display-only handling and remain warnings: a
  message's wording does not classify it. A consumer that tallied these eleven
  codes as warnings, to gate a run, count warnings or color a banner, now
  receives notes. PF-W1509 still classifies as PF-W1508 where the two templates
  tie, so no new emitted code appears.
- **`user_message` is a raw ICU template over `args`.** Every catalog entry,
  every `Diagnostic` (`Diagnostic.user_message`) and every JSON diagnostic gains
  `user_message`: a short English ICU template that uses only that diagnostic's
  existing `args` names and may be constant (`{name}() does nothing in a backtest.`
  with `args.name = "plot"`). It is not pre-rendered English. Render it with
  `args` as plain text, never as template syntax or markup, or translate by
  `code`; do not display the unrendered template. It does not replace `message`
  and `hint`. The templates of the eleven migrated codes are fixed string for
  string by a delta fixture. Every template is checked for form (short,
  parseable, over that code's own `args` names). Each of the 97 warning twins
  of an error (`PF-W1nnn` for `PF-E1nnn`) has a sentence of its own that says
  PineForge warns, and the 91 that warn only inside a `switch` arm also say it
  keeps the arm's lowering. No warning or note template says that PineForge
  refuses or rejects something, though one may say what TradingView refuses or
  rejects. Beyond these checks a template's exact wording is not pinned.
- **Legacy fields are stable.** `code`, `args`, `message`, `hint`, `line`,
  `col`, `endCol`, `ok`, `error` and the envelope keys keep their meaning and
  values: no key is renamed or removed, and no code is renumbered or reused (the
  notes keep their `PF-W` codes, and the prefix is not the severity).
  `render_diagnostic()` still returns the unchanged English `message` and
  `hint`. The catalog schema id stays `pineforge-diagnostics-catalog/v1`, so a
  reader that checks `severity` against two values or rejects unknown entry
  fields must accept `note` and `user_message`. The receiver examples in
  `tests/fixtures/diagnostic_notes/receiver.json` specify the compatibility
  rule; they are not evidence of any application's behavior.
- **The warmup sidecar is later work.** No compile-time or runtime sidecar
  exists in this entry. PF-W1505 stays the static `ta.ema` note it was, with
  only its severity changed: the support checker emits it at each `ta.ema` call
  it visits, with no per-call condition or suppression and no call-site
  identifier. The startup inventory and extraction that would bind a versioned
  sidecar to a diagnostic by `call_site_id` and source range, so that a consumer
  can show a startup sentence only for a known finite shortfall, are not part of
  this entry, and no diagnostic carries a call-site identifier or a startup
  length.

### Documentation

The engine side of the report-ownership text below is a report fix, in
preparation, that engine `v1.4.0` does not carry.

- The [public contract](docs/PUBLIC_CONTRACT.md#a-report-belongs-to-the-call-that-returned-it)
  states that a report belongs to the call that returned it. A call the engine
  refuses without beginning gets the empty report, never an earlier run's rows;
  a run that began and then failed keeps its partial rows; the explicit stream
  snapshot keeps the owner's rows; recorded outputs keep their own record of
  the last run that began.
- Read the error text, the error code **and** the run status after every run.
  A refusal the engine makes before it admits the begin leaves the status at its
  earlier value (0 after a completed run), so the status alone misses it. The
  README's "Compile & run against the engine" section says the same.
- Pairing is unchanged in kind: regenerate the strategy C++ and relink against
  the engine release's headers and `libpineforge.a` on a pair change (README
  [Engine pairing](README.md#engine-pairing)).

## 1.4.0 — 2026-10-08

A minor release of the exact engine/codegen pair. Its behavior was validated
before tagging on codegen `bfc4ddce` and engine `b3192bfc`.
It consolidates the seven requests landed
since `v1.3.0`: [#183](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/183)
(emission ordering), [#184](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/184)
(coded run stops), [#185](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/185)
(input manifests), [#186](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/186)
(collection history and binding), [#188](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/188)
(CI history), [#189](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/189)
(reference tests), and [#190](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/190)
(emitted-string regressions and edge cases). Recorded-output support from
engine request #356 is excluded. The pre-tag validation used these commits
with `VERSION` equal to `1.3.0`; those results are not post-tag measurements.

### Compatibility and migration

- Codegen 1.4.0 supports only engine `v1.4.0`. Regenerate every strategy's C++
  and relink with that release's generated headers and `libpineforge.a`.
  The pair retains C ABI version 4, settings/capability API version 1 and the
  `engine_script_run_v19` epoch; equal version numbers for those interfaces
  do not make mixed engine/codegen releases supported.
  A report's fingerprint records engine/codegen versions, generated C++'s
  hash and the paired engine's corrected provenance values. The retained
  epoch and hash domain tags do not promise equal fingerprints, state-hash
  values or trades across 1.3.0 and 1.4.0.
- Emitted C++ changes, including common run-stop shims and collection history
  wrappers. Do not reuse a 1.3.0 strategy library or assume source identity.
  The public Python call signatures and override keys stay the same, but
  `inputs` values and the Python/Pyodide success envelopes change as described
  below. These are not blanket byte-identity promises for emission or envelopes.
- Every manifest row now carries `supported`. When it is `false`, hide the
  input, exclude it from sweeps and optimization, and do not send a value:
  the strategy uses its compiled default, and the paired engine refuses a
  supplied value with `setting_unsupported`. `supported: true` alone does
  not validate the value's type, bounds or options, or make a shared key safe.
  A supported empty dropdown and an unsupported string input can both have
  `options: []`; that list does not determine support.
- Give each input a unique title before upgrading. Calls with the same title
  or fallback declaration key still produce separate manifest rows with the
  same `title`; their `supported` flags do not detect the collision. Different
  `group=` labels do not separate keys. On the paired 1.4.0 engine's normal
  checked path, a completed run of such a script has `fingerprint: null` even
  without an override. Supplying the shared key fails before execution with
  `setting_rejected`, reason `ambiguous_key`. For example,
  `Period="7"` returned a success report on 1.3.0, whose legacy setter applied
  a shared key to all matching inputs. Legacy-path unresolved provenance rows
  may still appear inside a fingerprint; that differs from the whole
  fingerprint being null on the checked path.
- The paired engine's run harness now uses the checked settings API. Stored
  presets and sweep values must satisfy the compiled input's type, bounds and
  options. Two other examples that succeeded on 1.3.0 now fail with
  `setting_rejected`: `Color="color.blue"` (`expected_integer`) and
  `Choice="15"` for options `[10, 20, 30]` (`invalid_input_option`). A color's
  manifest still has `type: "string"` and a Pine spelling such as `"color.red"`
  as its default, but the checked native input requires the packed integer;
  do not forward that manifest string as a native color value. The checked
  API also validates parseable numbers, booleans, enum members and known keys.
  This does not mean all invalid settings previously succeeded:
  `initial_capital="abc"` and `initial_capital="-1"` already failed on 1.3.0;
  they now report `expected_finite_decimal` and `value_below_minimum` reasons.
  Legacy C setters retain their existing behavior.
- The paired engine adds `strategy_get_last_error_code` and
  `strategy_get_last_error_args` beside the existing English error getter,
  under `PINEFORGE_HAS_RUN_FAILURE_CODES_V1`. Its run harness exposes `code`
  and typed `args` beside `error` on failures. Check the failure channel even
  when the English message is empty; do not accept a stopped run's partial
  output as success or parse the English to recover a code. These run failures
  are distinct from transpile-time `CompileError` diagnostics.
  `setting_rejected` is catalog class `input`; `setting_unsupported` is class
  `unsupported`. A deliberate `runtime.error` is `strategy_runtime_error`,
  class `strategy`. The installed engine entrypoint returns exit 4 for all
  three codes: exit 4 alone does not select a billing or refund decision.
- The paired engine certifies scalar input/override types in fingerprint
  provenance; unresolved values remain explicit rather than being treated as
  certified native values. This is an engine report change, not another field
  added to the transpile-time input manifest. See the paired engine's release
  notes for report resolution reasons and counts.

### Emission and run failures

- Requested-context history resets and TA variant position ties no longer
  use address or set order; they preserve traversal order. Refusal
  diagnostics for conflicting scalar history and map locals are hash-seed
  independent.
- Generated run stops use stable engine failure codes when the paired engine
  advertises `PINEFORGE_HAS_RUN_FAILURE_CODES_V1`. No-data and other-symbol
  stops carry compile-time request provenance; copying their English into
  `runtime.error` cannot select their codes. Older engines keep the legacy
  throws and English messages.
- `runtime.error(message = "...")` now passes the named message. With the
  coded engine and run harness, a run stopped by `runtime.error()` with an
  empty or named message no longer reports success or exposes partial results.
- `str.tonumber` no longer hides a stop raised while evaluating its argument;
  only numeric parse failures become `na`. Invalid array sizes, substring
  positions and overflowing format-placeholder indices have checked stops.
  String parsing and checked substring calls do not capture authored helper-like
  names; substring arguments retain source order without copying the source text.
- Generated run wrappers preserve the inner failure code, and latched setter
  failures and checked strategy construction retain their failure identity.

### Python and Pyodide input metadata

- The transpile-time input manifest (`transpile_full()["inputs"]` and the JSON
  envelope of the Pyodide package) gains `supported`, the checked-settings
  receipt's flag, on every input, and reads its defaults, choices and bounds
  from the descriptor that generates the receipt, with the retained limitations
  below. No manifest key is renamed or removed, but these values of existing
  keys change:
  - Source inputs (`input.source`, a plain `input(close)`): `default` is the
    series name, where it was `null`, and `options` lists the nine native
    sources, where it was absent.
  - Enum inputs: `options` lists the `Enum.member` choices, where it was
    absent; `default` keeps its `Enum.member` spelling. The compiled receipt
    encodes that default as its integer member value.
  - String inputs: a built-in constant publishes its runtime value
    (`alert.freq_all` is `"all"`, `currency.USD` is `"USD"`; the manifest held
    the Pine names), a named string constant its value, and the choices of
    `input.timeframe` and `input.session` are listed. What the receipt cannot
    represent (`size.small`, `position.top_right`, `na`) has `supported: false`
    and `options: []`; an unavailable default is `""`, but a representable
    default survives an unsupported choice. String decoding uses the emitter
    escape grammar, keeps literal Unicode and escaped backslashes, and stops
    at the first NUL like the receipt's `std::string(const char*)` constructor.
    NUL is emitted as a fixed three-digit octal escape even before digits;
    this is consistency with current native truncation, not lossless NUL storage.
  - Typed `int`, `float`, `price` and `time` inputs: a signed or
    named-constant `default` is a number, where it was `null`; `min`, `max` and
    `step` appear for signed and named-constant bounds (`minval=-80` was left
    out); an `options=[...]` dropdown lists its numbers. A literal or inlined
    `bool` default publishes a boolean, not a number.
  - A plain `input(-5)` or `input(-2.5)` is typed `int` or `float` with its
    number as `default`, where it was `string` with `null`. The compiled
    getter and checked receipt keep their existing float type for these
    signed plain inputs; this manifest correction does not change that lowering.

  Values the receipt computes at run time (`LEN * 2`, `not true`,
  `timestamp(year, month, ...)`) stay unpublished: the default remains
  `None`/JSON `null`, an unfoldable bound is omitted, and the whole `options`
  field is omitted when any numeric choice is unfoldable. An `input.color`
  retains its Pine spelling as a string default, not the receipt's packed
  integer; other nonliteral plain `input()` calls remain `string` with no
  published default (the source case above is the exception). A folded
  `timestamp("...")` is a publishable literal. These gaps
  are explicit in `tests/test_input_metadata_receipt.py::KNOWN_LIMITS`, not a
  claim of arbitrary expression evaluation or language soundness.
- Documents the timeframe spellings of two surfaces, both stable: a capability
  receipt records a request's timeframe as the script wrote it (`"D"`), and
  request discovery and feed keys use the engine's spelling (`"1D"`).

### Collection lowering and refusals

- Bind keyword arguments of the matrix methods and the checked array methods to their own parameter slot, with the omitted optional parameters taking their defaults in place (`matrix.sort(m, order = order.descending)`, `m.submatrix(to_column = 1)`, `a.fill(7.0, index_to = 1)` no longer drop or shift a keyword), and refuse a keyword that names no parameter, or a parameter given twice, with the existing argument diagnostics. A defaulted `submatrix` evaluates its receiver once, an index-only `add_row` / `add_col` takes any numeric index, and a bound `array.concat` result (`c = a.concat(b)`, `c := array.concat(a, b)`) keeps the unsupported-function refusal. An array history that reaches a user function's or method's parameter keeps its earlier copy lowering and the earlier refusal of a callee that checks it with `na()`; a bound missing-history matrix reports the recorded na-ID runtime error.
- Compile matrix/matrix and matrix/scalar `matrix.sum` overloads with matrix-valued results, including helpers and history. Support scalar `matrix.diff`/`matrix.mult` and omitted optional arguments to matrix row/column insertion, submatrix, sort and array fill; unsupported matrix/vector multiplication and bound `array.concat` results report an existing unsupported-function diagnostic instead of failing C++ compilation.
- Preserve na array IDs when a history offset has no value, including aliases and `na()`-only bindings; array methods on those IDs report the existing runtime error instead of crashing. Bounds-check legacy collection-element reads and writes to prevent unchecked access.

The inherited follow-ups remain: keywords on UDT matrix fields, `matrix.new`
and array methods outside the checked table; `matrix.fill` range handling
(both spellings still fill the whole matrix); matrix diff/mult dimension
checks; and nullable history across callable/iteration shapes not covered by
the documented lowering. This release does not claim those cases resolved.

### Emitted-string edge cases and maintenance

- Return the prefix or ticker of the supplied symbol in `syminfo.prefix(symbol)`
  and `syminfo.ticker(symbol)` instead of always reading the chart symbol; the
  variable forms, no-argument calls and direct chart-ID calls keep their
  chart lowering. Supplied-symbol calls split at the first colon; a prefix
  is empty without a colon or with no ticker after it, and a ticker without
  a colon is the full string. Non-string arguments still compile and yield
  an empty string, including the retained string-`na` typing gap.
- Refuse malformed library versions with the existing import diagnostic instead
  of allowing them to raise outside the JSON gate, including non-ASCII decimal
  digits and ASCII versions exceeding Python's integer-conversion limit.
- Reserve generated receipt exports and version macros against script names.
- Escape embedded NUL values in generated C++ string literals, and strengthen
  emitted-string regression tests with explicit emitter reach and round trips.
- CI fetches full branch history for historical reference tests (#188); two
  whole-C++ comparisons use the accepted immutable scaffold (#189). These
  changes affect verification only, not the compiler or execution semantics.

The hardening wording remains scoped to the previously documented emitted-string
validation and escaping; these edge-case repairs and regression checks are not
a new arbitrary-source security guarantee. No exploit payloads are included.

### Known issues with consumers

The new numeric options expose an exact-type comparison in
`pineforge-hpo` 0.11.0: a JSON integer `20` is refused with
`invalid_input_option` for an `input.float` choice `20.0`, although the
numbers are equal. For HPO 0.11.0, send each selected value with the number
type the original manifest publishes for that option: `20.0` when it lists
`20.0` (explicit JSON `20.0` or a Python float), and integer `20` when it lists
`20`. A float input written with whole-number-literal options such as
`options=[10, 20, 30]` publishes integer options; mixed lists retain mixed
number types. The input's `float` type alone does not choose the workaround.

This can affect a caller that reads a float-spelled manifest default and
sends it back through JavaScript's ordinary JSON serialization, which writes
a whole-number value as `20`, losing its float spelling. Writing `20.0` in
JavaScript before ordinary serialization does not preserve that distinction;
preserve each option's original number type at the HPO boundary. Upgrade to
HPO 0.11.1 or a later release containing the fix when available. This fix is
separate from the engine/codegen release; HPO 0.11.1 has not been released at
the time of writing.

### Recorded validation and grades

The landed #190 candidate recorded 9,254 engine-enabled pytest passes with
12 audited skips, 2,164 focused passes each under GCC and Clang without skips,
314 public corpus compilation passes, and 279 fixtures in each of the JSON
and Pyodide fixture-parity checks. Those
are the request's retained native measurements, not a new native suite run
for this documentation change. The release-pair baseline records
excellent: <!-- pf:releases[1.4.0].scoreboard.excellent|int -->7,983<!-- /pf -->;
strong: <!-- pf:releases[1.4.0].scoreboard.strong|int -->6<!-- /pf -->;
graded: <!-- pf:releases[1.4.0].scoreboard.graded|int -->7,989<!-- /pf --> probes,
with <!-- pf:releases[1.4.0].scoreboard.belowStrong|int -->0<!-- /pf --> below strong
and <!-- pf:releases[1.4.0].scoreboard.engineErrors|int -->0<!-- /pf --> engine errors.
These are recorded grading outcomes, not a statement that no internal attempt
ever failed. Baseline <!-- pf:releases[1.4.0].scoreboard.id|code -->`pineforge-parity-baseline-20261007-engine-b3192bfc`<!-- /pf -->
measures engine <!-- pf:releases[1.4.0].scoreboard.engineCommit|short-code -->`b3192bfc`<!-- /pf -->
and codegen <!-- pf:releases[1.4.0].scoreboard.codegenCommit|short-code -->`bfc4ddce`<!-- /pf -->;
these quantities render from the public release facts, not numeric overrides.

## 1.3.0 — 2026-10-06

A minor release: generated strategy libraries gain two receipts beside 1.2.0's
capability receipt, the confirmed-bar receipt, which engine `v1.3.0`'s live
runner reads, and the order-shapes receipt; a string dropdown that uses a
built-in constant no longer breaks the checked settings; and the package is
licensed under the PineForge Source License 1.2. It covers the changes merged
to `main` since 1.2.0:
[#173](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/173) and
[#178](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/178) add
the receipts to the emitted C++,
[#179](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/179)
changes its checked settings metadata,
[#177](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/177)
replaces the license, string values derived from a script are validated and
escaped wherever they are written into generated C++ (see "Hardening"),
[#174](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/174)
renders the README's scoreboard, and
[#175](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/175)
changes the repository's CI only. Codegen `1.3.0` supports only engine
`v1.3.0`. Engine `v1.3.0`'s `<pineforge/pineforge.h>` is the same file as
`v1.2.0`'s: the pair keeps C ABI version 4, `PF_SETTINGS_API_VERSION` and
`PF_CAPABILITIES_API_VERSION` 1 and the script ABI epoch
`engine_script_run_v19`, and no engine header declares the new receipt
functions, which a host looks up in the library by name.

### Compatibility and migration

- Regenerate C++ with 1.3.0 and relink it against engine `v1.3.0`'s headers
  and `libpineforge.a`. The C++ defines the two new receipts beside the
  capability functions, only when the engine's `pineforge/pineforge.h` defines
  both `PF_SETTINGS_API_VERSION` and `PF_CAPABILITIES_API_VERSION`, as engine
  `v1.3.0`'s does. Engine `v1.2.0`'s header defines both too; that does not
  make 1.3.0 with engine `v1.2.0` a supported pair. C++ generated by 1.2.0 has
  neither receipt, and engine `v1.3.0`'s live runner keeps its original
  receipt policy for it (see "Confirmed-bar receipt").
- Every generated C++ file changes: it gains the two receipts. Beyond that,
  the C++ does not change for the engine's 325 public corpus sources and this
  repository's 277 gate fixtures: each transpiled in a fresh process, 1.3.0's
  C++ with the confirmed-bar and order-shapes functions removed is 1.2.0's C++
  byte for byte, and the 13 fixtures the gate expects to be refused are
  refused with the same message. Elsewhere, #173 changes the capability
  receipt's request entries and `unresolved` list, and #179 the settings
  metadata of a string input that uses a built-in constant (see below),
  shapes none of those sources has. The trading code is unchanged.
- The Python and JSON contract does not change: no argument, result key or
  envelope is added, removed or renamed. Since 1.2.0 the package's code
  changed only in the code generator (`pineforge_codegen/codegen/`) and its
  support checker (`pineforge_codegen/support_checker.py`):
  `pineforge_codegen/__init__.py`, `pineforge_codegen/errors.py`,
  `gate/glue.py` and `pineforge_codegen/diagnostics_catalog.json` (628 codes)
  are 1.2.0's files. For the 602 sources above, each in a fresh process,
  `transpile_full()`'s result without `cpp`, the diagnostics' codes and
  arguments included, and the `transpile_json` envelope without `cpp` are
  1.2.0's. The GitHub release attaches the catalog as
  `diagnostics_catalog-v1.3.0.json`.
- Report keys: the engine's Docker harness (`docker/run_json.py`, which the
  `pineforge-release` image runs) is the same file in engine `v1.3.0` as in
  `v1.2.0`, so no report key is added, removed or renamed;
  `metrics.equity.sharpe_tv` and `sortino_tv` (`EQUITY_REPORT_KEYS`) are
  unchanged, and the engine's ADR-0001 keeps serialized report keys as they
  are. A report's fingerprint still differs between 1.2.0 and 1.3.0, since it
  records the engine and codegen versions and the generated C++'s hash, and
  the engine's Pine adapter changes since `v1.2.0`
  ([pineforge-engine#341](https://github.com/pineforge-4pass/pineforge-engine/pull/341),
  [#345](https://github.com/pineforge-4pass/pineforge-engine/pull/345),
  [#347](https://github.com/pineforge-4pass/pineforge-engine/pull/347)) can
  change a run's trades.
- 1.3.0 is the first release under the PineForge Source License 1.2. 1.2.0
  shipped under the PineForge Source License 1.1, and releases up to and
  including 1.1.0 under "PineForge Codegen — License"; copies of each release
  keep the license it shipped with (see "License").

### Confirmed-bar receipt

From [#173](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/173):

- Built against engine `v1.3.0`, a generated strategy library also defines
  `strategy_confirmed_bar_api_version()`, which returns 1, and
  `strategy_confirmed_bar_receipt(s, json, capacity, required, error,
  error_capacity)`, with the buffer protocol and statuses of
  `strategy_capabilities_receipt`. Its canonical JSON is written into the C++
  when it is generated, as the capability receipt's is, and has the keys
  `version`, `requests` (the capability receipt's request fields and the
  lowered `expression`), `orders` and `intrabar_persistence`. `orders` lists
  the distinct classified shapes of the script's `strategy.*` order calls,
  sorted: `entry:market`, `entry:stop`, `entry:limit`, `exit:short_bracket`
  and `close:market` for the modeled calls and arguments, and the call's name
  marked unproven, such as `strategy.exit (unproven exit terms)`, for any other
  call or argument, risk rules and an order ID that is not a string literal
  included. With `process_orders_on_close=true`, `strategy()` sizing, slippage
  or account settings outside the tested literal profiles add
  `strategy() (unproven POOC sizing, slippage or account settings)`.
- The capability receipt keeps its version and keys, but its request entries
  now take their timeframe, Heikin-Ashi flag and feed from the request's
  registration, as the confirmed-bar receipt's do. A timeframe held by a
  constant global (`htf = "D"`) or passed as a literal to a helper called once
  (`f("5")`) is that timeframe, where 1.2.0 wrote the name (`htf`) and listed
  `request.security[N].timeframe` in `unresolved`. A Heikin-Ashi request of the
  chart's symbol is `feed: "chart"`, where 1.2.0 wrote `auxiliary` and set
  `requirements.auxiliary_security_feeds`. Symbol `""`, which lowers through
  another symbol's feed, is `feed: "auxiliary"` and sets
  `requirements.auxiliary_security_feeds`, where 1.2.0 wrote `chart`. A request
  of `close`, `close[1]`, `ta.sma(close, 4)` or `ta.ema(close, 3)` in a script
  that declares its own `close` adds
  `request.security.expression (user-bound close)` to `unresolved`. An input,
  reassigned or other run-time timeframe stays unresolved.
- Engine `v1.3.0`'s live runner, `pineforge-live`, reads both receipts
  ([pineforge-engine#342](https://github.com/pineforge-4pass/pineforge-engine/pull/342)),
  checks that they agree and fails closed on a malformed field or a missing
  proof. With the confirmed-bar receipt it admits a same-chart request in the
  proven shapes the engine's `docs/strategy-capabilities.md` lists (such as
  `close` requested at `5`, `60` or `D`, on confirmed one-minute bars) and a
  standalone close-only `varip` on script clock `1`, where engine `v1.2.0`'s
  runner refused every request and every `varip`. Two requests together, a
  request with `varip`, and `process_orders_on_close=true` whatever the order
  shapes stay refused. A library without the confirmed-bar receipt, such as
  one generated by 1.2.0, keeps the original receipt's policy. A batch run
  reads neither receipt, and its computation is unchanged.

### Order-shapes receipt

From [#178](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/178):

- A generated strategy library also defines
  `strategy_order_shapes_api_version()`, which returns 1, and
  `strategy_order_shapes_receipt(s, json, capacity, required, error,
  error_capacity)`, with the same buffer protocol, whether
  `process_orders_on_close` is on or off. Its canonical JSON describes the
  strategy's order calls as they are lowered, for closing-time order
  processing: the keys are `version`, `process_orders_on_close`, `calls`,
  `entry_ids`, `host_reads`, `settings` and `unmodeled`. `calls` has one entry
  per lowered `strategy.entry`, `strategy.order`, `strategy.exit`,
  `strategy.close`, `strategy.close_all`, `strategy.cancel` or
  `strategy.cancel_all` site, in source order, classing each parameter the
  call passes: a number as `absent` (the default), `literal`, `never_na` or
  `maybe_na`, and text, enums, directions and IDs in classes of their own, an
  ID without its string; a site in a loop, a user function or a method is
  marked `repeatable`. `entry_ids` counts the IDs that `strategy.entry` and
  `strategy.order` sites set, by direction, shared and repeated; `host_reads`
  lists the execution members the generated C++ references; `settings` holds
  the compiled `strategy()` order settings (`pyramiding`, `default_qty_type`,
  `initial_capital`, `slippage`, ...), not later overrides; `unmodeled` names
  every other `strategy.*` call that is not read-only, risk rules included.
- The receipt describes the calls; it is not an admission decision. Engine
  `v1.3.0` does not read it: the runner-side policy that reads it ships in a
  separate engine change. #178 leaves the capability and confirmed-bar
  receipts byte for byte as they were, the confirmed-bar `orders` included
  (`tests/test_order_shapes.py` pins both), and the trading code unchanged.
  The [public contract](docs/PUBLIC_CONTRACT.md#optional-compiled-execution-capabilities)
  describes both new receipts.

### Checked settings

From [#179](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/179):

- A strategy whose `input.string` dropdown uses a built-in constant as its
  default or an option no longer breaks its checked settings. 1.2.0 wrote a
  display constant's integer code, such as `size.tiny`'s or
  `position.top_left`'s, where an option of the settings metadata needs a
  string, so building the metadata made a string from a null pointer and
  `strategy_get_effective_settings` or `strategy_set_input_checked` failed or
  crashed. A constant that the generated code reads as a string
  (`alert.freq_*`, `order.ascending` and `descending`, `session.regular` and
  `extended`, and the `currency.*` and `format.*` members, which publish their
  own names) keeps its exact default and choices. A default or option with no
  faithful string marks the input `"supported": false` in the settings
  receipt, with `"options": []` and, when the default is such a constant,
  `"default": ""`, where 1.2.0 published the input as supported;
  `strategy_set_input_checked` refuses it with `PF_SETTINGS_UNSUPPORTED`. The
  legacy `strategy_set_input`, the input getters and the strategy's execution
  are unchanged.

### Hardening

- String values derived from a script are validated and escaped wherever
  they are written into generated C++. The generated C++ of the 602 sources
  measured under "Compatibility and migration" does not change.

### License

From [#177](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/177):

- 1.3.0 is the first release under the PineForge Source License 1.2.
  Compared with 1.1 it changes two places and nothing else. In the Personal
  Trading section, an account that a proprietary-trading firm or a
  funded-trader program provides or allocates to the person to trade,
  including a challenge, evaluation or simulated account, whether the capital
  in it is real or simulated, is not the person's own account and is not
  funded by the person's own capital. In the Commercial Use section, the
  capital in such an account is investment capital whether it is real or
  simulated, so trading it, or researching, developing or backtesting
  strategies for it, is Investment Management, which `LICENSE` makes
  Commercial Use for every individual and every organization unless it is
  Personal Trading. 1.2.0 shipped under the PineForge Source License 1.1, and
  releases up to and including 1.1.0 under "PineForge Codegen — License", the
  PolyForm Noncommercial License 1.0.0 with PineForge's supplemental sections;
  copies of those releases keep the license they shipped with. `LICENSE` is the
  controlling text; `LEGAL.md` summarizes it and is not legal advice.
- Packaging: the PyPI classifier and `@pineforge/codegen-pyodide`'s
  `package.json` license field are 1.2.0's; the `LICENSE` both packages carry
  is version 1.2.

### Documentation

- The README's scoreboard of `main` renders from the facts tokens of
  `pineforge-release` at 3e39d64
  ([#174](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/174)):
  baseline `pineforge-parity-baseline-20261005-input-reanchor-781b8f00`
  (engine 3c414528, this repository at 39545379), 7,975 excellent and 14
  strong of 7,989 graded probes, none below strong.
  Release 1.3.0 is graded on registry baseline <!-- pf:releases[1.3.0].scoreboard.id|code -->`pineforge-parity-baseline-20261006-engine-7a1f01c0`<!-- /pf -->,
  which holds <!-- pf:releases[1.3.0].scoreboard.excellent|int -->7,982<!-- /pf --> excellent and <!-- pf:releases[1.3.0].scoreboard.strong|int -->7<!-- /pf --> strong of <!-- pf:releases[1.3.0].scoreboard.graded|int -->7,989<!-- /pf --> graded probes,
  and <!-- pf:releases[1.3.0].scoreboard.belowStrong|int -->0<!-- /pf --> below strong. It measured engine <!-- pf:releases[1.3.0].scoreboard.engineCommit|short -->7a1f01c0<!-- /pf -->
  ([pineforge-engine#347](https://github.com/pineforge-4pass/pineforge-engine/pull/347)'s
  merge), which v1.3.0 equals in behaviour, and this repository at <!-- pf:releases[1.3.0].scoreboard.codegenCommit|short -->3e50082f<!-- /pf -->
  ([#177](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/177)'s
  merge). The pr-gates of the later code changes, #178's receipts and the
  hardening of emitted string values, changed no graded probe, and the
  release's other changes are documentation.
- `docs/PUBLIC_CONTRACT.md` describes the confirmed-bar and order-shapes
  receipts ([#173](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/173),
  [#178](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/178)),
  and the README's License section, `LEGAL.md` and the npm README name the
  PineForge Source License 1.2
  ([#177](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/177)).

## 1.2.0 — 2026-10-05

A minor release: generated strategy libraries gain the compiled execution
capability receipt that engine `v1.2.0` adds to the C ABI, every diagnostic
carries a stable code and named arguments, and the package is licensed under
the PineForge Source License 1.1. It covers the changes merged to `main` since
1.1.0:
[#167](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/167)
changes the emitted C++,
[#166](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/166)
adds diagnostic codes to the Python and JSON results and raises a script's
first error in source order again,
[#171](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/171)
classifies diagnostic codes in linear time, moves to the PineForge Source
License 1.1 and renders the README's scoreboard, and
[#168](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/168)
replaces the license. Codegen `1.2.0` supports only engine `v1.2.0`. Engine
`v1.2.0` defines `PF_CAPABILITIES_API_VERSION` (1) and declares two functions
in `<pineforge/pineforge.h>`
([pineforge-engine#332](https://github.com/pineforge-4pass/pineforge-engine/pull/332))
that the C++ of codegen 1.2.0 defines; the pair keeps C ABI version 4 and the
script ABI epoch `engine_script_run_v19`.

### Compatibility and migration

- Regenerate C++ with 1.2.0 and relink it against engine `v1.2.0`'s headers
  and `libpineforge.a`. The C++ defines the capability functions only when the
  engine's `pineforge/pineforge.h` defines both `PF_SETTINGS_API_VERSION` and
  `PF_CAPABILITIES_API_VERSION`, as engine `v1.2.0`'s does. Against headers
  without `PF_CAPABILITIES_API_VERSION`, such as engine `v1.1.0`'s, that block
  compiles to nothing and the library has no receipt; this does not make such
  a pair supported. C++ generated by 1.1.0 has no receipt either. Engine
  `v1.2.0`'s live runner warns that it cannot prove a library without a
  receipt eligible, and runs it (see "Compiled execution capabilities").
- Every generated C++ file changes: it gains the capability block. Beyond
  that, the C++ does not change: for the engine's 325 public corpus sources
  and this repository's 277 gate fixtures, each transpiled in a fresh process,
  1.2.0's C++ with the capability block removed is 1.1.0's C++ byte for byte,
  and the 13 fixtures the gate expects to be refused are refused with the same
  message. A script name spelled `strategy_capabilities_api_version` or
  `strategy_capabilities_receipt` is renamed in the C++ (for example
  `pf_safe_strategy_capabilities_receipt`), so a script cannot shadow the new
  functions; input keys are unaffected.
- The Python and JSON contract is additive: each `Diagnostic` gains the
  properties `code` and `args`, `pineforge_codegen` exports
  `diagnostics_catalog()` and `render_diagnostic()`, and each JSON diagnostic
  of `gate/glue.py`'s `transpile_json` success and error envelopes gains the
  keys `code` and `args` (see "Diagnostic codes"). No argument, result key or
  envelope is removed or renamed: `transpile()` and `transpile_full()` keep
  their signatures and result keys, the envelopes keep every key they had, and
  each diagnostic keeps its `message`, `hint`, severity and location. One
  result changes: the error raised for a script with errors in more than one
  place (see "First error in source order").
- Report keys: the engine's Docker harness (`docker/run_json.py`, which the
  `pineforge-release` image runs) is the same file in engine `v1.2.0` as in
  `v1.1.0`, so no report key is added, removed or renamed;
  `metrics.equity.sharpe_tv` and `sortino_tv` (`EQUITY_REPORT_KEYS`) are
  unchanged, and the engine's ADR-0001 keeps serialized report keys as they
  are. A report's fingerprint still differs between 1.1.0 and 1.2.0, since it
  records the engine and codegen versions and the generated C++'s hash, and
  the engine's Pine adapter changes since `v1.1.0` (such as
  [pineforge-engine#330](https://github.com/pineforge-4pass/pineforge-engine/pull/330))
  can change a run's trades.
- 1.2.0 is the first release under the PineForge Source License 1.1. Releases
  up to and including 1.1.0 keep the license they shipped with (see
  "License").

### Compiled execution capabilities

From [#167](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/167):

- Built against engine `v1.2.0`, a generated strategy library defines
  `strategy_capabilities_api_version()`, which returns
  `PF_CAPABILITIES_API_VERSION` (1), and `strategy_capabilities_receipt(s,
  json, capacity, required, error, error_capacity)`, which writes the
  strategy's capability receipt. It uses the statuses and the buffer protocol
  of 1.1.0's `strategy_get_effective_settings`: called with a NULL buffer and
  0, it returns `PF_SETTINGS_BUFFER_TOO_SMALL` and the size to allocate, the
  NUL included; a short buffer gets an empty string, never partial JSON; a
  NULL strategy returns `PF_SETTINGS_INVALID_ARGUMENT`; no exception gets
  through. The base C ABI does not change.
- The receipt is canonical JSON (sorted keys, compact separators) written
  into the C++ when it is generated, not read from a running strategy: every
  handle returns the same bytes, before and after runs and setting changes.
  Version 1 has the keys `version`, `declarations`, `requests`,
  `requirements` and `unresolved`. `declarations` holds the `strategy()`
  values of `calc_on_every_tick`, `calc_on_order_fills`,
  `calc_on_every_history_tick`, `process_orders_on_close`,
  `use_bar_magnifier`, `fill_orders_on_standard_ohlc`,
  `backtest_fill_limits_assumption`, `currency`, `timeframe`,
  `timeframe_gaps` and `dynamic_requests`, Pine's defaults where omitted;
  positional arguments are read in Pine's parameter order. `requests` lists
  each `request.security` and `request.security_lower_tf` site, recorded
  request and request lowered to a run-time stop, with its function, symbol,
  timeframe, lookahead, gaps, Heikin-Ashi flag and feed (`chart`,
  `auxiliary`, `recorded` or `unpinned`). `requirements` says whether the
  script needs other symbols' feeds, an FX curve (a `currency` other than
  `currency.NONE`), recorded series or intrabar persistence (`varip`).
  `unresolved` names what the receipt cannot state as a literal (a nonliteral
  `strategy()` argument, a request's nonliteral timeframe or lookahead, a
  request lowered to a run-time stop) and every use of `barstate.isrealtime`,
  `timenow`, `barstate.islast`, `barstate.islastconfirmedhistory`,
  `last_bar_index` and `last_bar_time`, in plots, labels and tables too. The
  receipt proves declarations only, not that a stream computes what a batch
  run computes.
- A host reads the receipt before it runs a strategy, to tell whether its
  execution mode can honour what the strategy declares. Engine `v1.2.0`'s
  live runner, `pineforge-live`, reads it before it opens its ledger
  ([pineforge-engine#332](https://github.com/pineforge-4pass/pineforge-engine/pull/332))
  and refuses, naming the requirement, intrabar calculation
  (`calc_on_every_tick`, `calc_on_order_fills`, `calc_on_every_history_tick`),
  `process_orders_on_close`, the bar magnifier, standard-OHLC fills, nonzero
  limit-fill verification, a `currency` or a `timeframe` declared in
  `strategy()`, every true requirement, every request whatever its
  timeframe, and every name in `unresolved`. A library without the
  extension, such as one generated by 1.1.0, gets a warning that its
  eligibility cannot be proved, and runs, its requests included. A batch run
  does not read the receipt, and its computation is unchanged. The engine's
  `docs/strategy-capabilities.md` gives the schema and the runner's policy,
  and the
  [public contract](docs/PUBLIC_CONTRACT.md#optional-compiled-execution-capabilities)
  the codegen side.

### Diagnostic codes

From [#166](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/166):

- Every diagnostic carries a stable `code` (`PF-E1203` for an error,
  `PF-W0412` for a warning) and `args`, the named raw values (identifiers,
  types, keywords, numbers) its English `message` and `hint` were built from:
  in `transpile_full(...)["diagnostics"]`, in `CompileError.diagnostics` and
  in the JSON diagnostics of the `transpile_json` envelopes. They are read off
  the diagnostic's text when first asked for, after the transpile, so the
  emitted C++ does not depend on them; `message` and `hint` keep their text.
- `diagnostics_catalog()` returns the catalog, and `render_diagnostic(code,
  args)` the English `(message, hint)` a code renders, equal to the
  diagnostic's byte for byte. The catalog (schema
  `pineforge-diagnostics-catalog/v1`, 628 codes) gives each code its
  severity, area, ICU MessageFormat message and hint templates, argument
  kinds and a one-line explanation, so an application can translate a
  diagnostic by its code. It ships in the package as
  `pineforge_codegen/diagnostics_catalog.json`, in
  `@pineforge/codegen-pyodide` as the `./diagnostics_catalog.json` export,
  and with the GitHub release as `diagnostics_catalog-v1.2.0.json`.
- A code is never removed or reused, and a changed meaning gets a new code
  (`tests/fixtures/diagnostic_codes_pin.json`). See
  [Diagnostic codes](docs/PUBLIC_CONTRACT.md#diagnostic-codes).

### First error in source order

- 1.1.0's settings metadata read every input's `defval`, `options`,
  `minval`, `maxval` and `step` ahead of the script body, so an error there,
  such as an unknown name in a later input's `minval`, was raised before an
  error on an earlier line. 1.2.0 raises the script's first error in source
  order again, as 1.0.1 did
  ([#166](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/166)).
  The emitted C++ does not change.

### Security

- Classifying a diagnostic's code no longer stalls on crafted script text
  ([#171](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/171)).
  As #166 merged it, the classifier matched each catalog template as a
  backtracking regular expression over the message and hint, which carry text
  the script spells: 1.8 KB of one template's text took 0.55 s to classify
  and 3.4 KB took 23 s, a denial of service for `transpile_json`, which
  classifies every diagnostic it returns, and for any host that reads
  `code` or `args`. Classification now takes time linear in the text: the
  same text grown to 6.6 MB classifies in milliseconds, with the same codes
  and arguments. No release had the stall: it was on `main` from #166 to
  #171, and 1.1.0 has no diagnostic codes.

### License

From [#168](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/168)
and [#171](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/171):

- 1.2.0 is the first release under the PineForge Source License 1.1, whose
  licensor is pineforge, LLC. Releases up to and including 1.1.0 shipped
  under "PineForge Codegen — License", the PolyForm Noncommercial License
  1.0.0 with PineForge's supplemental sections, and copies of those releases
  keep that license. The PineForge Source License is not a PolyForm license.
  `LICENSE` is the controlling text; `LEGAL.md` summarizes it and is not
  legal advice.
- The permitted purposes, free of charge, are noncommercial purposes,
  personal uses, use by the noncommercial organizations `LICENSE` lists for
  their teaching, research and other operations, and Personal Trading: a
  natural person's research, development and backtesting of strategies and
  execution of trades for their own account with their own capital, as
  `LICENSE` defines them. Investment Management (managing, advising on or
  trading investment capital, researching, developing or backtesting
  strategies for it, or operating the software for others who do, whoever
  the capital belongs to and whether or not for a fee) is Commercial Use for
  every individual and every organization, noncommercial organizations
  included, unless it is Personal Trading. So is any other use that is not a
  permitted purpose, such as use by, for or on behalf of a company, fund,
  partnership or other organization. Commercial Use needs a commercial
  license from pineforge, LLC (enterprise@pineforge.dev).
- Distributing copies is not Commercial Use, except that distributing the
  software, changed or not, embedded in or bundled with a product or service
  made available to others is Commercial Use unless it is a permitted
  purpose. That exception is what 1.1 adds to the PineForge Source License
  1.0, which #168 put on `main` and no release carried.
- `LICENSE` defines Output: the code the software generates, such as the
  C++ it generates from PineScript, and any program or library built from
  it; backtest results, charts, reports and trade signals are not Output.
- Packaging: the PyPI classifier is `License :: Other/Proprietary License`
  (it was `License :: Free for non-commercial use`), and
  `@pineforge/codegen-pyodide`'s `package.json` says
  `"license": "SEE LICENSE IN LICENSE"` (it said
  `PolyForm-Noncommercial-1.0.0`) and the package contains `LICENSE`.

### Documentation

- The README's scoreboard of `main` renders from the facts tokens of
  `pineforge-release` at 03b8dcc
  ([#171](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/171)):
  baseline `pineforge-parity-baseline-20261004-engine-6b77f061` (engine
  6b77f061, this repository at 285ac035), 7,970 excellent and 19 strong of
  7,989 graded probes, none below strong.
  Release 1.2.0 is graded on registry baseline
  `pineforge-parity-baseline-20261005-engine-52292db9`: 7,970 excellent and
  19 strong of 7,989 graded probes, none below strong, with engine 52292db9
  ([pineforge-engine#339](https://github.com/pineforge-4pass/pineforge-engine/pull/339)'s
  merge), which v1.2.0 equals in behaviour, and this repository at 48e7a13b,
  whose emitted C++ is codegen 1.2.0's: the release's remaining changes are
  documentation.
- `docs/PUBLIC_CONTRACT.md` describes the capability functions
  ([#167](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/167))
  and diagnostic codes
  ([#166](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/166)).
  The README's License section and `LEGAL.md` name the PineForge Source
  License and pineforge, LLC and give enterprise@pineforge.dev for commercial
  licenses, and `CONTRIBUTING.md` names pineforge, LLC as the party a
  Contributor License Agreement grants rights to
  ([#168](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/168),
  [#171](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/171)).

## 1.1.0 — 2026-10-04

A minor release: generated strategy libraries gain the checked settings
functions that engine `v1.1.0` adds to the C ABI, and `transpile_full()` lists
the other symbols' feeds a script requests. It covers the changes merged to
`main` since 1.0.1:
[#159](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/159)
changes the emitted C++,
[#164](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/164)
adds request discovery to the Python and JSON results, and
[#160](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/160) and
[#162](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/162) the
documentation. Codegen `1.1.0` supports only engine `v1.1.0`. Engine
`v1.1.0` declares six functions in `<pineforge/pineforge.h>`
([pineforge-engine#317](https://github.com/pineforge-4pass/pineforge-engine/pull/317))
that the C++ of codegen 1.1.0 defines; the pair keeps C ABI version 4 and the
script ABI epoch `engine_script_run_v19`.

### Compatibility and migration

- Regenerate C++ with 1.1.0 and relink it against engine `v1.1.0`'s headers
  and `libpineforge.a`. The C++ includes `pineforge/checked_settings.hpp` and
  compiles the checked settings functions only when the engine's headers
  provide that file and define `PF_SETTINGS_API_VERSION` in
  `pineforge/pineforge.h`, as engine `v1.1.0`'s do. Engine `v1.1.0`'s library
  refuses to begin a run of a strategy whose setter failed (see "Exceptions at
  the C ABI"). C++ generated by 1.0.1 has neither the checked functions nor
  the exception handling.
- Every generated C++ file changes: it gains the settings code and the
  exception handlers described below. Beyond that, the C++ changes only for
  the enum defaults and the renamed names described below: for the engine's
  325 public corpus sources and this repository's 277 gate fixtures, 1.1.0's
  C++ with the settings code removed (`tests/_legacy_cpp.py`) is 1.0.1's C++
  byte for byte, and the 13 fixtures the gate expects to be refused are refused
  with the same message.
- Request discovery does not change the emitted C++
  ([#164](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/164)):
  the engine's 325 public corpus sources and this repository's 540
  test-fixture `.pine` files transpile to the same C++ as before it, byte for
  byte, each in a fresh process, and the 51 refused are refused with the same
  message.
- The Python and JSON contract is additive: `transpile_full()`'s result and
  `gate/glue.py`'s `transpile_json` success envelope gain the key `requests`,
  and each `input.symbol` entry of the input manifest gains
  `"kind": "symbol"` (see "Request discovery"). No argument, result key or
  envelope is removed or renamed, and `transpile()` and the error envelope are
  unchanged. One value changes: the `default` reported for an `input.enum`
  whose default is a variable (see "Enum input defaults").
- Report keys: the JSON report of the engine's Docker harness
  (`docker/run_json.py`, which the `pineforge-release` image runs) keeps every
  key it had with 1.0.1, `metrics.equity.sharpe_tv` and `sortino_tv` included,
  and adds `applied_runtime.syminfo`, `{"qty_step": v, "mincontract": v}`,
  present only when the `--syminfo` / `PINEFORGE_SYMINFO` file carries a valid
  `syminfo.mincontract`, which the harness now applies as the lot grid
  ([pineforge-engine#322](https://github.com/pineforge-4pass/pineforge-engine/pull/322));
  1.0.1 ignored it. `fingerprint.provenance.runtime` equals
  `applied_runtime`, so a run on such a grid has a different fingerprint; for a
  run without one, #322 changes no byte of the report apart from
  `elapsed_seconds`. A `mincontract` the harness cannot apply is new failure
  output: one stdout line `{"engine":"pineforge","error":...}`, harness exit
  status 1 and image entrypoint exit status 4 (the existing backtest-failure
  status), with `syminfo.mincontract must be a positive finite number, got
  <json>` for an invalid value, or `the strategy library has no
  strategy_set_syminfo_metadata, so syminfo.mincontract cannot be applied` for
  a library without that function.
- The same harness also installs other symbols' bars for `request.security`
  on another symbol: `--symbol-feeds <index.json>` (the image's
  `PINEFORGE_SYMBOL_FEEDS`), a JSON index keyed by the exact symbol string the
  script passes and by timeframe, each feed an OHLCV CSV, with the symbol's
  catalog `syminfo`
  ([pineforge-engine#327](https://github.com/pineforge-4pass/pineforge-engine/pull/327),
  [pineforge-release#23](https://github.com/pineforge-4pass/pineforge-release/pull/23)).
  It needs one feed per requested timeframe: nothing aggregates another
  symbol's bars. It installs them through `strategy_set_symbol_facts` and
  `strategy_set_symbol_feed`, C ABI calls since 1.0.0, so the generated C++
  does not change for it. What it installed is recorded as
  `applied_runtime.symbol_feeds`, `{"canonicalization": ..., "symbols":
  {"<symbol>": {"facts": {...}, "feeds": {"<timeframe>": {"bars": ...,
  "first_ts": ..., "last_ts": ..., "source_values_sha256": ...}}}}}`, present
  only when it installed a symbol, so such a run has its own fingerprint. An
  index or a feed it cannot install fails the run the same way: one stdout
  line `{"engine":"pineforge","error":"--symbol-feeds: ..."}`, harness exit
  status 1, image entrypoint exit status 4.
- Between 1.0.1 and 1.1.0 a report's fingerprint differs in any case, since it
  records the engine and codegen versions and the generated C++'s hash, and
  the Pine adapter changes in engine `v1.1.0`
  ([pineforge-engine#315](https://github.com/pineforge-4pass/pineforge-engine/pull/315),
  [#316](https://github.com/pineforge-4pass/pineforge-engine/pull/316)) can
  change a run's trades.

### Checked strategy settings

Built against engine `v1.1.0`, a generated strategy library defines
`strategy_settings_api_version()`, which returns 1, and five checked functions
([#159](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/159)).
Each returns a `pf_settings_status_t`, writes its message to an optional
caller buffer and lets no exception through. The legacy setters still accept
or ignore what they accepted or ignored, an unknown key included; a value that
makes one of them throw now fails the strategy (see "Exceptions at the C
ABI").

- `strategy_set_input_checked` takes the key the legacy getters read: the
  input's title, else its variable's name, else the empty key. Before it
  changes anything, it refuses an unknown key, a key two inputs share, an
  invalid boolean, enum member or option, trailing characters (`3x`), a
  fractional or out-of-range int (`5.5`, `2147483648.0`), `NaN` and `Inf`, and
  a value outside the input's `minval` / `maxval`. `step` is not enforced. An
  `input.enum` is supported only when its options are literal members of one
  enum.
- `strategy_set_override_checked` takes `initial_capital`,
  `commission_value`, `default_qty_value`, `pyramiding`, `slippage`,
  `process_orders_on_close`, `calc_on_order_fills`, `close_entries_rule`,
  `default_qty_type` and `commission_type`, with the aliases the legacy setter
  accepts (such as `strategy.cash`), and refuses an unknown key and an invalid
  enum value, boolean or number.
- Both setters refuse once a run has processed a bar or a stream has begun.
- `strategy_create_checked` refuses a nonempty `params_json`, which the legacy
  factory ignores.
- `strategy_get_effective_settings` writes a JSON receipt of every declared
  input, inline inputs included, in source order, and of the overrides above:
  type, options, default and effective value as canonical strings, and
  `min` / `max` / `step` as numbers or `null`. Called with a NULL buffer and 0,
  it returns `PF_SETTINGS_BUFFER_TOO_SMALL` and the size to allocate.
- `run_backtest_full_checked` runs the batch `run_backtest_full` runs and
  returns `PF_SETTINGS_RUN_FAILED` for a failure the run reports and
  `PF_SETTINGS_EXCEPTION` for an exception.
- Script names that the settings code uses (`config_`, `inputs_`,
  `override_`, `last_error`, `last_error_`, `script_bars_processed`,
  `stream_phase_`, `StreamPhase`, `checked_settings` and the `_pf_` helpers)
  are renamed in the C++, so a script cannot shadow that code. Input keys are
  unaffected.

The engine's `pineforge/pineforge.h` and `docs/checked-settings.md` give the
signatures, the statuses and the buffer rules.

### Exceptions at the C ABI

1.0.1's C++ let an exception thrown in a generated entry point propagate into
the host, where a C caller cannot catch it. From
[#159](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/159):

- `strategy_create`, `run_backtest`, `run_backtest_full`,
  `strategy_set_input`, `strategy_set_override`,
  `strategy_set_magnifier_volume_weighted`, `strategy_free` and `report_free`
  catch every exception. `strategy_create` then returns NULL; `run_backtest`
  and `run_backtest_full` zero the report and record `run_backtest: <message>`
  (or `run_backtest_full: …`) as the error `strategy_get_last_error` returns.
- A legacy setter that throws, such as
  `strategy_set_override(s, "pyramiding", "abc")`, fails the strategy for good.
  `strategy_get_last_error` returns `strategy_set_override: <message>`;
  `run_backtest` and `run_backtest_full` return an empty report;
  `run_backtest_full_checked`, the checked setters and
  `strategy_get_effective_settings` return `PF_SETTINGS_RUN_FAILED` with that
  message; `strategy_stream_begin` returns -1 and `strategy_last_run_status`
  1 (not completed). A call that clears the last error, such as feed
  configuration, does not clear the failure: the next run reports it again.
  Free the strategy and create a new one. A stream already running keeps the
  settings it began with. A legacy setter that does not throw behaves as
  before.
- With engine `v1.1.0`, `strategy_stream_begin` also fails with the message
  and status 1 when preparing the script throws for any other reason; a batch
  run keeps 1.0.1's empty report and completed status for such a failure
  ([pineforge-engine#317](https://github.com/pineforge-4pass/pineforge-engine/pull/317)).

### Enum input defaults

From [#159](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/159):

- A value that came out silently wrong: an `input.enum` whose default is a
  variable, as in `defaultSide = Side.long` followed by
  `input.enum(defaultSide, "Side")`, now defaults to that member. 1.0.1's C++
  read the variable before the script assigned it, so unless the host set the
  input, it held the enum's first member for the whole run.
- `transpile_full()`'s `inputs` and `transpile_json` report that member
  (`"Side.long"`) as the input's `default`, where 1.0.1 reported `null`.
- This holds for a top-level variable declared once before the input, never
  reassigned, and set to a literal member, directly or through another such
  variable. With any other variable, such as a `var` or one set by an
  expression (`c ? Side.long : Side.short`), the input reads it as 1.0.1's C++
  does; `strategy_set_input_checked` refuses such an input as unsupported, and
  the receipt reports its default as `na`.

### Request discovery

From [#164](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/164):

- `transpile_full()` returns a new key, `requests`: every request site that
  reads another symbol's feed, so a host can fetch the bars a run needs before
  it starts it. Each entry gives the request's `line` and `fn`, its symbol
  (`literal`, `input` with its override key and default, `computed` with its
  value at the inputs' defaults where literals and inputs compute it, or
  `unresolvable`), its timeframe (`literal` in the engine's feed spelling,
  `chart`, `input` or `computed`), `lookahead`, `gaps` and
  `ignore_invalid_symbol`. A request lowered to `na` (its value reaches only
  plots and alerts) is not listed. See the
  [public contract](docs/PUBLIC_CONTRACT.md#request-discovery).
- `gate/glue.py`'s `transpile_json` success envelope carries the same list
  under `requests`.
- The input manifest marks each `input.symbol` entry with `"kind": "symbol"`;
  its `title`, `type` and `default` are unchanged.

### Documentation

- The README's parity scoreboard renders from the public facts tokens of
  [`pineforge-release`](https://github.com/pineforge-4pass/pineforge-release),
  and a release's grades are stated apart from the scoreboard of `main`
  ([#160](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/160));
  no fact marker starts a line, so GitHub renders each sentence in its
  paragraph ([#162](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/162)).
  Release 1.1.0 is graded on registry baseline
  `pineforge-parity-baseline-20261004-engine-7b596622`: 7,951 excellent and
  38 strong of 7,989 graded probes, with engine 7b596622, which v1.1.0 equals
  in behaviour: v1.1.0 adds a performance fix that its merge gate shows
  changes no trade or report. This repository was at c5d97ee, whose emitted
  C++ is codegen 1.1.0's.
- `docs/PUBLIC_CONTRACT.md` describes the checked settings functions and the
  exception handling
  ([#159](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/159))
  and request discovery
  ([#164](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/164)).

## 1.0.1 — 2026-10-02

A patch release of translation fixes. It covers the changes merged to `main`
since 1.0.0:
[#156](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/156) and
[#157](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/157)
change the translation, and
[#154](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/154) and
[#155](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/155)
the documentation. Codegen `1.0.1` supports only engine `v1.0.1`. Engine
`v1.0.1` changes only documentation since `v1.0.0`, so the pair keeps C ABI
version 4 and the script ABI epoch `engine_script_run_v19`.

### Compatibility and migration

- Regenerate C++ with 1.0.1 and relink it against engine `v1.0.1`'s headers
  and `libpineforge.a`. A pair change requires it, even though the C ABI
  number is unchanged.
- The Python and JSON contract is unchanged: `transpile()`,
  `transpile_full()` and `gate/glue.py`'s `transpile_json` keep their
  arguments, result keys and envelopes. No report key changes: the engine's
  JSON report keeps the keys it had with 1.0.0, `metrics.equity.sharpe_tv`
  and `sortino_tv` included.
- The engine's 325 public corpus sources and this repository's 277 gate
  fixtures transpile to the same C++ as with 1.0.0, byte for byte (the 13
  fixtures the gate expects to be refused are refused with the same message),
  and so do the 1,384 real-world strategy sources the two pull requests
  measured, transpiled in fresh processes.
- Some scripts that 1.0.0 transpiled are refused now, each with the code
  TradingView's compiler refuses it with. Among them are an array's history
  used as an operand or as a value (`a[1] + 1`, `c.push(a[1])`: CE10123),
  which 1.0.0 read, with a warning, as an element of the current array, and
  a method straight after a history read (`m[1].get(0, 0)`: CE10011), which
  is written `(m[1]).get(0, 0)`. "Refused at compile time" below lists them
  all.

### History of user-defined objects and drawings

1.0.0 emitted C++ that did not compile for the history of an object: it
declared a variable of a user-defined type or a drawing type whose history
was read `Series<double>`
([#156](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/156)).

- `obj[k]` is the reference the variable held k bars back, `na` before the
  first, and `(obj[k]).field` reads that object as it is now, as on
  TradingView, for boxes, lines and labels too. This holds for globals, `var`
  objects, block and function locals, function parameters and method
  receivers, and a drawing parameter's or receiver's history takes its
  built-in methods (`(this[1]).get_top()`).
- In a function, a method and an `if` block the history counts the executions
  of the scope. At a call site that skips bars, a function's object
  parameter keeps one slot per chart bar, as TradingView does; a typed
  method's receiver does not yet (see "Not covered" below).
- A temporary drawing passed to a drawing parameter compiles: a history read,
  a new drawing or chart point, or a call's result.
- The history of an expression whose value is an object (`o.inner[1]`,
  `f()[1]`, `(c ? a : b)[1]`) is the reference it produced at its previous
  evaluation. Below a lazy edge, such as a `?:` arm, a read that is safe to
  evaluate (a pure or constructor call over pure arguments, a ternary over
  names, a named object's field) is kept on every bar, as TradingView keeps
  it.
- `==` / `!=` compare two lines or two labels by identity, `na` included.

### History of arrays and matrices

1.0.0 emitted C++ that did not compile for the history of an array or a
matrix, such as `(a[1]).size()`, `array.size(a[1])` and `(m[1]).get(0, 0)`
([#157](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/157)).

- `a[k]` of an array or matrix variable, top-level or a block's local, is a
  read-only copy of the collection as the variable left it at the end of its
  scope's execution k executions back: the bar k bars back for a top-level
  variable, the block's previous run for a block's local. A built-in reads
  it, `na()` tests it, a variable or a function argument can hold it, and
  `matrix.copy(m[1])` has the variable's element type. A `for...in` loop over
  `a[1]` iterates the array the variable holds now, as on TradingView.
- Two sibling blocks that declare the same name keep a history each.
- A change to the copy, to a slice of it, or through a variable or parameter
  bound to it stops the run with TradingView's runtime error RE10051. A method
  on it before the variable has a history stops the run with RE10052 for an
  array and RE10053 for a matrix.

### Int values in float fields

From [#157](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/157):

- `Cell.new(v = bar_index)`, a non-constant int given to a `float` field of a
  user-defined type, compiles: the int converts to a double and an int `na`
  to `na`. 1.0.0 narrowed it in a braced initializer, which did not compile.
- A value that came out silently wrong: `c.v := iv`, an int assigned to a
  `float` field, stored an int `na` as -2147483648; it now stores `na`, as
  TradingView does. On the `uassign_float` tape 112 of 336 exits differed
  before.
- A bool given to a `float` field converts to 1 or 0 and is never `na`.
  TradingView refuses a bool there (CE10123 in a constructor, CE10173 in an
  assignment).

### Refused at compile time

A located `CompileError` now refuses, with TradingView's error code, what
TradingView's compiler refuses
([#156](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/156),
[#157](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/157)):

- a field or method straight after the history operator: `c[1].v` (CE10011),
  `b[1].get_top()` (CE10010), `a[1].size()` (CE10011). The parenthesized
  `(c[1]).v` is the valid spelling;
- the history of a field: a value field (`c.v[1]`, `(c.v)[1]`) and an
  object's array, matrix or map field (`h.xs[1]`, `(h.xs)[1]`), CE10290;
- `==` / `!=` of references other than lines and labels (CE10123), and of a
  reference with `na` (CE10187);
- an array's history where a number, a condition, a string or an element is
  expected: an operator's operand, `nz`, `math.*`, a value slot of an array
  function (`c.push(a[1])`, `array.new<float>(2, a[1])`), `log.*`'s message,
  `label.new`'s text and `str.tostring` of a color array (CE10123); a scalar
  variable or field (CE10173); an `if` or `while` condition (CE10101);
  `array.from`, and `str.format` of a color array (CE10122); a bare statement
  at the top level (CE10009).

Refused by name, where TradingView compiles the script; none of these
compiled under 1.0.0:

- the history of an object or a drawing inside a `request.security`
  expression (TradingView reads the requested timeframe's objects, which
  PineForge does not keep), and the history of a `chart.point` variable whose
  fields the script changes (PineForge holds a point as a value)
  ([#156](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/156));
- an array or matrix history read whose earlier lowering did not compile,
  but for the two gaps below
  ([#157](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/157)).

### Not covered

- A typed method's receiver at a call site that skips bars counts calls,
  where TradingView keeps one slot per chart bar: from the third call on,
  `this[2]` reads three bars further back
  ([#156](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/156)).
- The history of a function's array or matrix parameter or local, of a call's
  result and of a selection is not kept (TradingView keeps one per call). Such
  a read keeps 1.0.0's lowering where that compiled, and is refused otherwise
  ([#157](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/157)).
- Two kinds of history read keep the C++ they had, which does not compile: an
  element function's value of a string array's history where the earlier
  lowering is kept (in a function, a method, a loop or a block `var`), such
  as `f() => str.length(array.first(s[1]))`; and the history of a variable or
  a call that the analyzer does not type as an array or a matrix (a method's
  or `matrix.row`'s new array, a selection of arrays, a tuple's element, an
  array of drawings)
  ([#157](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/157)).
- PineForge holds no `na` array: a variable bound to a history before the
  variable has one holds an empty array where TradingView's is `na`, and one
  the script also tests with `na()` is refused
  ([#157](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/157)).
- As in 1.0.0, these do not compile: an int from `matrix.rows()`,
  `columns()`, `elements_count()` or `strategy.wintrades` given to a `float`
  field; `matrix.sum(m1, m2)` and other matrix results used without a
  declared type; a method called on an operator expression
  (`(close * 2).m()`). `str.tostring` of an array is not lowered.

### Documentation

- The README, the changelog and the docs describe the 1.0.0 release
  ([#154](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/154)),
  and the README calls no version the latest
  ([#155](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/155)).
  PyPI shows each release's README as its description, so 1.0.1's PyPI page
  shows the README of the `v1.0.1` tag; 1.0.0's keeps the one it was uploaded
  with.

## 1.0.0 — 2026-09-30

This is the 1.0 release note. It covers the changes merged to `main`
since 0.10.4 (2026-09-06), through
[#152](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/152);
[#153](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/153)
then updated the documentation. Codegen `1.0.0` supports only engine
`v1.0.0`; `1.0.0-rc.1` supports only engine `v1.0.0-rc.1`. The notes of
0.10.4 and earlier releases are on the
[GitHub releases page](https://github.com/pineforge-4pass/pineforge-codegen-oss/releases).

### Compatibility and execution

- Generated strategies use the engine's `PineStrategyHost` source layer and
  explicitly attach Pine execution policies and cap compatibility
  ([#127](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/127),
  [#128](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/128),
  [#129](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/129)).
  Regenerate C++ and relink libraries for the exact engine pair.
- Reused strategy handles reset persistent generated state before a new run
  ([#126](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/126)).
  Price-less `strategy.exit` follows the bracket-cancel command and the
  first-tick predicate uses its accessor
  ([#130](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/130)).
- A `strategy()` that omits `initial_capital`, `default_qty_type` or
  `default_qty_value` gets TradingView's Pine v6 defaults (100,000,
  `strategy.percent_of_equity`, 100); before, the engine's own defaults
  applied (1,000,000 and 1 contract)
  ([#147](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/147)).
  Such a script sizes its orders differently and can book different trades;
  declare the arguments to keep the old sizing.
- `time()` / `time_close()` with a nonzero `bars_back` or
  `timeframe_bars_back` read another bar's time through the engine host's
  `pine_time_offset`, which the paired engine provides
  ([#152](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/152)).

### Pine translation and diagnostics

- Replace Python expression execution in constant folding with bounded
  evaluation ([#125](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/125)).
  Preserve `na` when double-valued expressions enter integer slots
  ([#131](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/131)).
- Inline `input.*()` TA lengths use the same reset and override path as bound
  inputs ([#133](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/133)).
  `ta.change` receives its lookback in `compute()`, and input titles are
  escaped consistently
  ([#134](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/134)).
- Input overrides reach precalculated TA sites; `ta.valuewhen`, VWAP anchors,
  input keys, and Pine string escapes follow the validated spellings
  ([#135](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/135)).
  TA arguments are routed by signature; multiline strings, nested input keys,
  generic `input()` lengths, and formatted `log.*` calls are covered
  ([#136](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/136)).
- Bare `ta.tr`, located parser errors, TradingView numeric text,
  `str.format(formatString=...)`, string-safe trace pragmas, and the native
  floating-point contraction flag are pinned by tests
  ([#138](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/138)).
  The paired TA1 engine handles ALMA `floor`, KC `useTrueRange`, explicit
  VWAP anchors, and pivot-level anchors/developing values
  ([#139](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/139)).
- `na` follows Pine's rules wherever the generated C++ converts a value: it
  is false in `if`, `?:`, `and`/`or` and boolean parameters, an integer
  conversion of `na` stays `na`, and stored booleans and dynamic series
  indices keep it. Keltner Channel middle bands are `na` until their length
  is warm, as on TradingView. Standalone `ta.ema` warmup, collection history
  and a nullable `str.repeat` result, which the engine cannot yet represent
  exactly, now warn
  ([#140](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/140)).
- An inverted `array.fill` range leaves the array unchanged and an inverted
  `array.slice` raises TradingView's runtime error, as on TradingView; every
  `array.slice` warns that PineForge copies the slice where TradingView
  aliases it. `request.security` resolves a chart-symbol name by lexical
  scope, so a function-local rebind no longer blocks an unrelated global
  ([#140](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/140)).
  A `?:` symbol that can select another symbol warned there; see the next
  section for what it does since #148.

### Libraries and requests for outside data

- Pine library imports are inlined at transpile time: pass the sources as
  `transpile(..., libraries={"user/name/version": source})`, or let the
  script's own requests manifest pin them (`$PINEFORGE_PINE_LIBRARIES` with
  `$PINEFORGE_REQUESTS_ROOT`). Only what the script reaches is inlined, and a
  v5 library is lowered by v5's rules or refused naming the rule it would
  need ([#148](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/148)).
  An import whose alias is `ta`, `math` or `str` and that names only that
  namespace's built-ins is a no-op
  ([#146](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/146)).
  Any other import without a source is still refused.
- A `request.security` of another symbol whose value can reach a trade reads
  the feed a requests manifest pins for that symbol, and stops the run where
  its value is read when none is installed; it never reads the chart's bars in
  its place. A `?:` symbol that
  can select another symbol and whose value can reach a trade registers the
  symbol the run computes
  ([#148](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/148)).
- `request.financial`, `request.earnings`, `request.dividends` and
  `request.splits` read the per-bar series a requests manifest records, and a
  `request.security` whose expression is `request.footprint(ticks, va)` reads
  the pinned feed's delta column
  ([#148](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/148)).
  Without that data, a request whose value reaches only plots, alerts, tables
  or logs lowers to `na` with a warning, and one that can reach a trade stops
  the run where its value is read
  ([#146](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/146)).
- A `request.security` symbol, timeframe or payload parameter that reaches the
  request through helper functions resolves on every call path, one context
  per value
  ([#146](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/146),
  [#148](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/148)).
  Payloads accept helpers with mixed tuples, multi-statement bodies and `var`
  state ([#144](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/144)),
  read `input.source` values and `hl2`-family history on the requested bars,
  register a computed lower timeframe with its first-bar value, keep epochs in
  64 bits ([#146](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/146)),
  and run helper `for` / `while` loops and a global's history on the requested
  bars ([#152](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/152)).

### Sessions

- `session.ismarket`, `session.ispremarket` and `session.ispostmarket` read the
  engine's session calendar and in-session facts, and `session.isfirstbar` /
  `islastbar` and their `_regular` forms read the engine's session-day members
  ([#142](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/142),
  [#145](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/145),
  [#150](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/150)).
  Inside a `request.security` payload they keep time-of-day predicates and
  warn. `session.<flag>[k]` reads the flag's history
  ([#144](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/144)).

### Values that came out silently wrong

- Pine's `int` is 64-bit: constant arithmetic such as `400 * 7200000` folds in
  64 bits, and an integer sum or product whose operands' known bounds can
  leave the 32-bit range (`days * 86400000`), or a product that `%` or `/`
  reads, is computed in 64 bits
  ([#149](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/149),
  [#151](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/151),
  [#152](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/152)).
- Inputs are read before `var` initializers
  ([#144](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/144)),
  and a `var` read with history initializes at its declaration
  ([#149](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/149)).
- `fixnan` and 17 other built-in argument slots evaluate their argument once, a
  function returns its last statement's value, and a script variable read
  with history inside a function reads that call site's history
  ([#146](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/146)).
  An `if` without `else` that runs no arm is `na`
  ([#148](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/148)).
- A deleted or collected drawing reads as `na`, and drawings are collected
  as TradingView collects them
  ([#146](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/146)).
- `color.new` / `color.rgb` bind a keyword transparency like a positional one
  ([#151](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/151)),
  and a fractional input or series transparency rounds to the nearest alpha
  byte as TradingView's does, where it was truncated
  ([#150](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/150)).
  A fractional constant `color.new` transparency, which TradingView
  truncates, now rounds too: a known divergence (10.5 reads back 11 where
  TradingView reads 10).
- A function whose untyped parameter receives different types gets one body
  per call site
  ([#151](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/151)).
- A binary operator evaluates its left operand first when the other operand
  can observe its effect
  ([#147](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/147)).

### Other translation changes

- A `ta.*` length fixed for the run builds the constant-length indicator on
  its first execution, and a series length of `ta.highest`, `ta.lowest`,
  `ta.highestbars` or `ta.lowestbars` re-windows every call, and
  `ta.supertrend` takes a series factor or ATR length and reads the values of
  its first execution, as TradingView does; a series length of any other
  `ta.*` stays refused
  ([#144](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/144)).
- A `switch` arm written on its `=>` line may be a comma list of statements,
  library overloads that differ by qualifier bind as TradingView binds them, a
  generic `input()` takes its default's type, and `syminfo.timezone` spells a
  UTC exchange zone `Etc/UTC`
  ([#152](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/152)).
- A script that declares `use_bar_magnifier = true` exports
  `strategy_declares_bar_magnifier()` to the host, and `syminfo.mincontract`
  reads the symbol fact the run declares
  ([#146](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/146)).

### Limits and generated names

- Untrusted source that would crash or hang the transpiler raises a located
  `CompileError`: source over 5 MiB (TradingView's 5MB compilation request),
  nesting over 512 levels, or a transpilation over 120 seconds (TradingView's
  compile limit). There is no statement-count limit. A 500-link `?:` chain, a
  500-branch `else if` ladder and a 2,000-element `array.from` transpile and
  compile; deeply nested calls no longer take exponential time.
  `transpile()` raises Python's recursion limit to 20,480 frames when it is
  lower. Numeric literals outside the C++ range raise a located error
  ([#140](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/140)).
- A Pine name that is a C++17/C++20 keyword, a standard macro or an engine
  name (for example `namespace`, `NULL` or `Box`) compiles: the generated C++
  spells it `pf_safe_<name>`, for variables, parameters, types, fields and
  tuple or loop bindings alike
  ([#140](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/140)).
  A script name that equals a host member the generated class reads is
  escaped too
  ([#144](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/144)).

### Packaging and documentation

- Update the direct build-tool `tar` dependency past the reported advisories
  and require a high-severity npm audit in release and publish gates
  ([#140](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/140)).
- Limit the Python source archive to package code and release documents so a
  VCS-free RC build cannot include installed Node dependencies or generated
  gate payloads
  ([#140](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/140)).
- One `VERSION` value gives every channel its spelling: a prerelease such as
  `1.0.0-rc.1` ships as PyPI `1.0.0rc1`, on npm dist-tag `next` and as a
  GitHub prerelease, never as `latest`
  ([#141](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/141)).
- Document the supported Python and gate/glue JSON contract, exact engine
  pairing, contribution checks, and release-note policy. Classify the package
  as Production/Stable for the 1.0 release
  ([#140](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/140)).

## 1.0.0-rc.1 — 2026-09-30

The release candidate for 1.0.0. Its changes since 0.10.4 are the ones listed
under 1.0.0; 1.0.0 changed only the version after it. It shipped as PyPI
`1.0.0rc1`, on npm dist-tag `next` and as a GitHub prerelease, and supports
only engine `v1.0.0-rc.1`.
