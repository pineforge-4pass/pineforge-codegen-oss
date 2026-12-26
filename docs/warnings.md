<!-- Made by scripts/gen_diagnostics_catalog.py from pineforge_codegen/diagnostics_catalog.json.
Don't edit this page by hand. -->

# Warnings and notes

A script with one of these messages is converted all the same. The message says what to
look out for: a value that can differ from TradingView's, or a call that does nothing in a
backtest.

The block under a code is the message; `<...>` stands for a name, a type or a number from
your script. Messages that stop a script are on the page
[Why a script is refused](refusals.md).

- [What PineForge does not support](#what-pineforge-does-not-support): 53
- [Names and types](#names-and-types): 17
- [Other symbols and timeframes](#other-symbols-and-timeframes): 14
- [The conversion itself](#the-conversion-itself): 4
- [Codes of earlier versions](#codes-of-earlier-versions): 123

## What PineForge does not support

### PF-W1028

```text
<full>(...) is not supported.
```

ticker.kagi builds a Kagi symbol, and PineForge has no bars of that type of chart. The run stops where a trade reads the value.

**What to do:** Leave ticker.kagi() out and ask for the symbol itself, as in request.security(syminfo.tickerid, "D", close); the values are then those of its ordinary bars.

### PF-W1029

```text
<full>(...) is not supported.
```

ticker.linebreak builds a Line Break symbol, and PineForge has no bars of that type of chart. The run stops where a trade reads the value.

**What to do:** Leave ticker.linebreak() out and ask for the symbol itself, as in request.security(syminfo.tickerid, "D", close); the values are then those of its ordinary bars.

### PF-W1030

```text
<full>(...) is not supported.
```

ticker.modify gives a symbol another session or another adjustment, and PineForge has no bars for it. The run stops where a trade reads the value.

**What to do:** Leave ticker.modify() out and ask for the symbol itself, as in request.security(syminfo.tickerid, "D", close); the values are then those of its ordinary bars.

### PF-W1032

```text
<full>(...) is not supported.
```

ticker.pointfigure builds a Point and Figure symbol, and PineForge has no bars of that type of chart. The run stops where a trade reads the value.

**What to do:** Leave ticker.pointfigure() out and ask for the symbol itself, as in request.security(syminfo.tickerid, "D", close); the values are then those of its ordinary bars.

### PF-W1033

```text
<full>(...) is not supported.
```

ticker.renko builds a Renko symbol, and PineForge has no bars of that type of chart. The run stops where a trade reads the value.

**What to do:** Leave ticker.renko() out and ask for the symbol itself, as in request.security(syminfo.tickerid, "D", close); the values are then those of its ordinary bars.

### PF-W1067

```text
<name> diverges from TradingView semantics in PineForge.
```

bar\_index counts bars of the data window PineForge is fed, so its value can differ from TradingView's for the same script.

**What to do:** bar\_index depends on the data window; PineForge and TradingView produce different values for the same script.

### PF-W1068

```text
<name> diverges from TradingView semantics in PineForge.
```

last\_bar\_index is the last index of the data window PineForge is fed, so it can differ from TradingView's when the history windows differ.

**What to do:** last\_bar\_index is the final index of PineForge's fed data window; it can diverge from TradingView when the window does not cover the same chart history.

### PF-W1069

```text
<name> diverges from TradingView semantics in PineForge.
```

timenow is aliased to the current bar's time in PineForge, not real wall-clock time, so logic relying on the real time will differ.

**What to do:** timenow is aliased to the current bar timestamp in PineForge; it is not real wall-clock time.

### PF-W1070

```text
<chain> diverges from TradingView semantics in PineForge.
```

bar\_index counts bars of the data window PineForge is fed, so its value can differ from TradingView's for the same script.

**What to do:** bar\_index depends on the data window; PineForge and TradingView produce different values for the same script.

### PF-W1071

```text
<chain> diverges from TradingView semantics in PineForge.
```

last\_bar\_index is the last index of the data window PineForge is fed, so it can differ from TradingView's when the history windows differ.

**What to do:** last\_bar\_index is the final index of PineForge's fed data window; it can diverge from TradingView when the window does not cover the same chart history.

### PF-W1072

```text
<chain> diverges from TradingView semantics in PineForge.
```

timenow is aliased to the current bar's time in PineForge, not real wall-clock time, so logic relying on the real time will differ.

**What to do:** timenow is aliased to the current bar timestamp in PineForge; it is not real wall-clock time.

### PF-W1503

```text
strategy.risk.<name>(...) has partial PineForge runtime support.
```

A strategy.risk.\* call has only partial runtime support in PineForge, so check that your risk limits behave as they do on TradingView.

**What to do:** Verify risk behavior against PineForge results; unsupported risk edge cases may diverge from TradingView.

### PF-W1504

```text
strategy.<name> parameter '<param_name>' is not supported by PineForge and is ignored.
```

A strategy order call passes a parameter PineForge does not support, so the parameter is ignored and the order runs without it.

### PF-W1507

```text
<ns>.<name>(...) is a visual no-op in PineForge backtests (drawing geometry is data; color/style/size are dropped).
```

A drawing setter for color, style or size is a visual no-op in PineForge, which keeps only the drawing's geometry as data.

### PF-W1508

```text
<name>(...) has no effect in PineForge backtests (visual only).
```

A call into a visual-only namespace such as table or polyline has no effect on backtest results, so PineForge ignores it.

### PF-W1509

```text
<full>(...) has no effect in PineForge backtests (visual only).
```

A call into a visual-only namespace such as table or polyline has no effect on backtest results, so PineForge ignores it.

### PF-W1510

```text
<chain> is approximated in PineForge.
```

barstate.islast is true only on the last bar of PineForge's fed data, and inside a request.security history index it selects the false branch.

**What to do:** In direct batch chart-scope evaluation, barstate.islast is true only on the final bar of PineForge's fed chart-data window. Inside a request.security() history index, PineForge currently selects the false branch; requested-context last-bar state is not modeled.

### PF-W1511

```text
<chain> is approximated in PineForge.
```

barstate.islastconfirmedhistory is approximated as true only on the final bar of the fed data window, and as false inside a request.security history index.

**What to do:** In direct historical batch chart-scope evaluation, PineForge approximates barstate.islastconfirmedhistory as true only on the final bar of the fed chart-data window. Inside a request.security() history index, PineForge currently selects the false branch; TradingView's requested-context and realtime-boundary semantics are not modeled.

### PF-W1512

```text
<chain> is approximated in PineForge.
```

barstate.isconfirmed follows PineForge's last-tick execution state, so it can differ from TradingView's confirmation behavior.

**What to do:** barstate.isconfirmed follows PineForge last-tick execution state.

### PF-W1513

```text
<chain> is approximated in PineForge.
```

barstate.ishistory is always true in PineForge batch backtests, because there is no real-time bar.

**What to do:** barstate.ishistory is always true in PineForge batch backtests.

### PF-W1514

```text
<chain> is approximated in PineForge.
```

barstate.isnew is only approximated in PineForge, following its first-tick execution state, so it may behave differently from TradingView.

**What to do:** barstate.isnew follows PineForge first-tick execution state.

### PF-W1515

```text
<chain> is approximated in PineForge.
```

barstate.isrealtime is always false because PineForge runs batch backtests on historical bars only, so real-time-only logic never runs.

**What to do:** barstate.isrealtime is always false in PineForge batch backtests.

### PF-W1516

```text
<object_name>.<member>: chart.bg_color has no meaning in a batch backtest (no chart theme); emits a default color.
```

chart.bg\_color depends on the chart theme, which a batch backtest does not have, so PineForge substitutes a default color.

### PF-W1517

```text
<object_name>.<member>: chart.fg_color has no meaning in a batch backtest (no chart theme); emits a default color.
```

chart.fg\_color depends on the chart theme, which a batch backtest does not have, so PineForge substitutes a default color.

### PF-W1518

```text
<object_name>.<member>: chart.left_visible_bar_time has no meaning in a batch backtest (no viewport); emits 0.
```

chart.left\_visible\_bar\_time depends on the chart viewport, which a batch backtest does not have, so PineForge substitutes 0.

### PF-W1519

```text
<object_name>.<member>: chart.right_visible_bar_time has no meaning in a batch backtest (no viewport); emits 0.
```

chart.right\_visible\_bar\_time depends on the chart viewport, which a batch backtest does not have, so PineForge substitutes 0.

### PF-W1520

```text
syminfo.<member> is na unless the run declares a value for "<member>" in its symbol metadata.
```

PineForge reads the value supplied with the run and returns na when no value is supplied.

### PF-W1523

```text
<call>: this request can select another symbol, and PineForge has no bars of it for this request. With that symbol a value that is only drawn is na, and any other read of it stops the run.
```

With the chart's symbol the request reads the chart's bars. PineForge has no bars of another symbol for it: a value that is only drawn or sent as an alert is na then, and the run stops where anything else reads the value.

**What to do:** Every reachable symbol value must resolve to syminfo.tickerid for exact results.

### PF-W1524

```text
request.security lookahead_on changes HTF timing: the completed higher-timeframe value is exposed from the bucket's first chart bar. PineForge emits this (engine-supported) but results differ from lookahead_off and, with a 0-offset HTF expression, repaint future data.
```

request.security with lookahead\_on exposes higher-timeframe values early and can repaint future data; pair it with a \[1\] offset such as close\[1\] to stay safe.

**What to do:** The safe non-repainting form pairs lookahead\_on with a \[1\] offset (e.g. close\[1\]) to read only completed prior HTF bars.

### PF-W1525

```text
<call>: value reaches only display/alert sinks; lowered to na; trades are unaffected.
```

No recorded series applies to this earnings, dividends or splits request, but its value only feeds plots, alerts or tables, so it becomes na; trades are unaffected.

**What to do:** External corporate-action data not available in PineForge. A recorded series is read when \<blocker\>. The value it lowers to reaches alerts, plots and tables only.

### PF-W1526

```text
<call>: value reaches only display/alert sinks; lowered to na; trades are unaffected.
```

PineForge has no earnings, dividends or splits data; this request's value only feeds plots, alerts or tables, so it becomes na and trades are unaffected.

**What to do:** External corporate-action data not available in PineForge. The value it lowers to reaches alerts, plots and tables only.

### PF-W1527

```text
<call>: value reaches only display/alert sinks; lowered to na; trades are unaffected.
```

No recorded series applies to this request.financial call, but its value only feeds plots, alerts or tables, so it becomes na and trades are unaffected.

**What to do:** External fundamentals data not available in PineForge. A recorded series is read when \<blocker\>. The value it lowers to reaches alerts, plots and tables only.

### PF-W1528

```text
<call>: value reaches only display/alert sinks; lowered to na; trades are unaffected.
```

PineForge has no fundamentals data for request.financial; its value only feeds plots, alerts or tables, so it becomes na and trades are unaffected.

**What to do:** External fundamentals data not available in PineForge. The value it lowers to reaches alerts, plots and tables only.

### PF-W1529

```text
<call>: value reaches only display/alert sinks; lowered to na; trades are unaffected.
```

No recorded series applies to this request.footprint call, but its value only feeds plots, alerts or tables, so it becomes na and trades are unaffected.

**What to do:** Footprint (bid/ask volume) data not available in PineForge. A recorded series is read when \<blocker\>. The value it lowers to reaches alerts, plots and tables only.

### PF-W1530

```text
<call>: value reaches only display/alert sinks; lowered to na; trades are unaffected.
```

PineForge has no footprint (bid/ask volume) data for request.footprint; its value only feeds plots, alerts or tables, so it becomes na and trades are unaffected.

**What to do:** Footprint (bid/ask volume) data not available in PineForge. The value it lowers to reaches alerts, plots and tables only.

### PF-W1531

```text
<call>: value reaches only display/alert sinks; lowered to na; trades are unaffected.
```

Another symbol's feed is read only in the stated case; here the request's value only feeds plots, alerts or tables, so it becomes na and trades are unaffected.

**What to do:** PineForge backtests load the chart's symbol only (syminfo.tickerid), and reads another symbol's feed only when \<blocker\>. The value it lowers to reaches alerts, plots and tables only.

### PF-W1532

```text
<call>: value reaches only display/alert sinks; lowered to na; trades are unaffected.
```

PineForge loads only the chart's symbol; this request for another symbol only feeds plots, alerts or tables, so it becomes na and trades are unaffected.

**What to do:** PineForge backtests load the chart's symbol only (syminfo.tickerid). The value it lowers to reaches alerts, plots and tables only.

### PF-W1533

```text
<call>: no data is pinned for this request; the run stops with an error where its value is read.
```

No recorded series applies to this earnings, dividends or splits request and its value can reach a trade, so the run stops with an error where the value is read.

**What to do:** External corporate-action data not available in PineForge. A recorded series is read when \<blocker\>. Its value can reach a trade: \<reason\>.

### PF-W1534

```text
<call>: no data is pinned for this request; the run stops with an error where its value is read.
```

PineForge has no earnings, dividends or splits data and this request's value can reach a trade, so the run stops with an error where the value is read.

**What to do:** External corporate-action data not available in PineForge. Its value can reach a trade: \<reason\>.

### PF-W1535

```text
<call>: no data is pinned for this request; the run stops with an error where its value is read.
```

No recorded series applies to this request.financial call and its value can reach a trade, so the run stops with an error where the value is read.

**What to do:** External fundamentals data not available in PineForge. A recorded series is read when \<blocker\>. Its value can reach a trade: \<reason\>.

### PF-W1536

```text
<call>: no data is pinned for this request; the run stops with an error where its value is read.
```

PineForge has no fundamentals data for request.financial and its value can reach a trade, so the run stops with an error where the value is read.

**What to do:** External fundamentals data not available in PineForge. Its value can reach a trade: \<reason\>.

### PF-W1537

```text
<call>: no data is pinned for this request; the run stops with an error where its value is read.
```

No recorded series applies to this request.footprint call and its value can reach a trade, so the run stops with an error where the value is read.

**What to do:** Footprint (bid/ask volume) data not available in PineForge. A recorded series is read when \<blocker\>. Its value can reach a trade: \<reason\>.

### PF-W1538

```text
<call>: no data is pinned for this request; the run stops with an error where its value is read.
```

PineForge has no footprint (bid/ask volume) data and this request's value can reach a trade, so the run stops with an error where the value is read.

**What to do:** Footprint (bid/ask volume) data not available in PineForge. Its value can reach a trade: \<reason\>.

### PF-W1539

```text
<call>: no data is pinned for this request; the run stops with an error where its value is read.
```

PineForge reads another symbol's feed only in the stated case, and this request's value can reach a trade, so the run stops with an error where it is read.

**What to do:** PineForge backtests load the chart's symbol only (syminfo.tickerid), and reads another symbol's feed only when \<blocker\>. Its value can reach a trade: \<reason\>.

### PF-W1540

```text
<call>: no data is pinned for this request; the run stops with an error where its value is read.
```

PineForge loads only the chart's symbol, and this request for another symbol can reach a trade, so the run stops with an error where its value is read.

**What to do:** PineForge backtests load the chart's symbol only (syminfo.tickerid). Its value can reach a trade: \<reason\>.

### PF-W1541

```text
<call>: another symbol's bars, read from the feed the requests manifest pins for it; with none installed, the run stops with an error where its value is read.
```

request.security on another symbol reads that symbol's pinned feed; if none is installed, the run stops with an error where the value is read.

**What to do:** PineForge runs the expression on that symbol's own bars (history, ta.\* and syminfo.\* in its context) and merges them by time as TradingView does; a symbol equal to the chart's reads the chart.

### PF-W1542

```text
<call>: its symbol can select another symbol: registered by the string the run computes, a footprint reads the feed the requests manifest pins for each symbol, the chart's too (the chart's bars carry no footprint); with none installed, the run stops with an error where its value is read.
```

The footprint symbol can vary: every symbol, the chart's too, reads its own pinned feed, and a missing feed stops the run where the value is read.

**What to do:** It read the chart's bars for every symbol: another symbol's value never comes from the chart.

### PF-W1543

```text
<call>: its symbol can select another symbol: registered by the string the run computes, the chart's reads the chart and another symbol's the feed the requests manifest pins for it; with none installed, the run stops with an error where its value is read.
```

The request.security symbol can be the chart's or another symbol: the chart's reads the chart, another reads its pinned feed, and a missing feed stops the run.

**What to do:** It read the chart's bars for every symbol: another symbol's value never comes from the chart.

### PF-W1544

```text
<call>: TradingView's values per chart bar, read from the series the requests manifest records under <parts>|<its symbol>|<parts2>|<parts3>|gaps_<parts4>|lookahead_<parts5>; with none installed, the run stops with an error where its value is read.
```

This request replays the values TradingView returned on each chart bar, from the requests manifest; with no recording installed the run stops where it is read.

**What to do:** PineForge replays the values TradingView returned on the chart's own bars (chart\_open\_ms,value). If the recording has no value for a bar, the request returns na for that bar.

### PF-W1553

```text
color(...) cast preserves color values and na; PineForge does not render visual output.
```

A color cast retains its argument's packed value and missing-color sentinel; PineForge does not render the visual output.

### PF-W1555

```text
strategy.exit parameter '<param_name>' sends no alert in PineForge, but its text is part of the order, as the comment is.
```

A strategy.exit call gives an alert text. PineForge sends no alerts in a backtest, but an exit's order is made with this text, as with its comment. Called again with another text, the exit is a new order: one that its group had cut gets all its units back.

### PF-W1557

```text
<name> does not act on this '<parameter>' in PineForge.
```

PineForge takes the call, but the run cannot follow this argument. Without ignore\_invalid\_timeframe a timeframe that is too large stops the run. Without currency the request has no data: its value is na where it is only drawn, and the run stops where a trade reads it.

**What to do:** Give the argument a value that is known before the first bar. With ignore\_invalid\_timeframe, also request each array by itself: a tuple of arrays cannot be na.

### PF-W1558

```text
<name> writes its text without the values that this call gives by name.
```

The first two values of str.format or of a log call can have the names arg0 and arg1. What TradingView does with a name from arg2 on, or with arg1 without arg0, we haven't compared. The text of such a call stands as it is written, with the values given by place alone, as in earlier versions.

**What to do:** Give the values by place, behind the text and in the order of their numbers.

## Names and types

### PF-W2004

```text
input.source defval is not a native chart series (open, high, low, close, …); complex indicators or expressions are not supported in PineForge.
```

input.source needs a built-in chart series such as close as its default; indicators or other expressions are not supported in PineForge.

### PF-W2005

```text
input.timeframe defval '<defval>' is not a typical Pine timeframe string.
```

The default of input.timeframe is not a usual Pine timeframe string such as 15, 1D or W; check its spelling.

### PF-W2006

```text
input.session defval '<defval>' may be invalid (expected e.g. '24x7', '0930-1600', or weekday flags).
```

The default of input.session may not be a valid session string; use forms like 24x7 or 0930-1600, optionally with weekday flags.

### PF-W2007

```text
input.string defval is not among the options list values.
```

The default of input.string is not among its listed options; choose a default that appears in the options list.

### PF-W2008

```text
input.enum defval <ename>.<emem> is not a member of enum <ename>.
```

The default of input.enum names a member the enum does not declare; use one of the enum's own members.

### PF-W2009

```text
input defval '<name>' is not a known chart series (open, high, low, close, …); verify spelling or use a series variable.
```

The default of this input is not a known chart series such as close; check the spelling or use a series variable.

### PF-W2010

```text
request.security does not replay later store dependency '<name>' because a <statement> statement cannot be replayed; the request reads the chart value instead, so the requested value may differ from TradingView's.
```

The request reads a variable that a switch or a loop updates. Most requests run such lines on the requested bars. This one cannot. The value is then the chart's and can differ from TradingView's.

### PF-W2011

```text
request.security does not replay '<source>' because it is first reassigned after the request; the copied value reads the chart value instead, so the requested value may differ from TradingView's.
```

The request reads a copy of a variable that a line below it changes. Most requests run such lines on the requested bars. This one cannot. The value is then the chart's and can differ from TradingView's.

### PF-W2012

```text
request.security does not replay later store dependency '<name>' because a write inside an if expression cannot be replayed; the request reads the chart value instead, so the requested value may differ from TradingView's.
```

The request reads a variable that an if used as a value updates. Most requests run such lines on the requested bars. This one cannot. The value is then the chart's and can differ from TradingView's.

### PF-W2013

```text
request.security does not replay '<name>' because its tuple declaration cannot be replayed with history; the request reads the chart history instead, so the requested value may differ from TradingView's.
```

The request reads an earlier value of a variable from a tuple declaration. Most requests keep it on the requested bars. This one cannot. The value is then the chart's and can differ from TradingView's.

### PF-W2014

```text
request.security on line <line> reads '<name>' before this <statement> writes it.
```

The request evaluates the variable's declaration on the requested bars. Its first later write cannot affect that read, including a read through a copy.

### PF-W2015

```text
On lines <lines>, strategy.exit uses ID "<id>" with and without from_entry. Both calls share one exit: when a price of the call with from_entry has filled and no lot of that entry is left, the other call ends too. Use two IDs for two exits.
```

One strategy.exit ID refers both to a specific entry and to all entries. Passing from\_entry = "" uses the default (all entries), just like omitting it. PineForge checks only IDs written as string literals, not variables, expressions or series.

### PF-W2016

```text
'<name>' counts as 0 here, because <function>() gives no number.
```

A plot that a variable keeps counts as 0 where the script reads it as a number, as in p + 1 or p \> q after p = plot(close) and q = plot(open); so does a line of hline(). Both are drawn on a chart and hold no value. Read the number that is drawn instead, such as close for plot(close).

### PF-W2017

```text
<function_name>: <problem>. This value is not used.
```

A constructor takes one value for each field. A value behind the last field and one whose name no field has are left out, and of two for one field the one given by name counts. TradingView refuses such a call where the script reaches it (CE10115). Nothing calls the function around this one.

### PF-W2018

```text
Neither Pine nor the script has a type '<name>'. A variable or a parameter takes the type of its value instead, and a field or an element is a number.
```

The word in front of a name must be a type of Pine, such as float or string, or a type or an enum that the script declares. PineForge leaves an unknown word out and does not check the value by it. Check the spelling.

### PF-W2019

```text
PineForge cannot read the color '<color>'. color.r(), color.g() and color.b() give 0 for it, and color.t() gives 100.
```

An imported library of version 5 can hold a color with another number of digits than six or eight, or call color.new() without a transparency. PineForge holds both as the color 0, black and invisible. That matters only where a script reads the parts of a color.

### PF-W2020

```text
This request names the ticker without its exchange. TradingView may take another exchange's market for it; PineForge reads the chart's own bars.
```

syminfo.ticker is a name such as BTCUSDT that more than one exchange can have. TradingView then takes its own first choice among them, so a request can show another market than the chart does. syminfo.tickerid names the exchange as well and always stands for the chart itself.

**What to do:** Use syminfo.tickerid.

## Other symbols and timeframes

### PF-W3002

```text
request.security payload reads the history of '<name>', a parameter of '<helper>' whose argument PineForge does not recompute on the requested bars: it reads na
```

A request.security expression reads the history of a function parameter PineForge does not recompute on the requested bars, so the read gives na.

### PF-W3003

```text
request.security payload reads the history of '<name>', a parameter of '<helper>' whose argument PineForge does not recompute on the requested bars: it reads the global '<name>' instead
```

A request.security expression reads the history of a function parameter PineForge does not recompute on requested bars, so it reads the same-named global instead.

### PF-W3006

```text
request.security payload calls function '<callee_name>' on the chart's bar: the evaluator cannot inline it (<reason>); TradingView evaluates it on the requested bar.
```

Most requests run such a function on the requested bars. This one cannot. The function then runs on the chart's bar, where its value can differ from TradingView's.

### PF-W3009

```text
request.security payload calls method '<callee_member>' on the chart's bar: the evaluator cannot inline it (<reason>); TradingView evaluates it on the requested bar.
```

Most requests run such a method on the requested bars. This one cannot. The method then runs on the chart's bar, where its value can differ from TradingView's.

### PF-W3010

```text
request.security payload keeps its user calls under builtin calls and its methods on the chart's bar, as before: <message> (line <line>); TradingView evaluates them on the requested bar.
```

Most requests run such calls on the requested bars. This one cannot. The calls then run on the chart's bar, where their values can differ from TradingView's.

### PF-W3012

```text
request.security payload reads the history of '<name>', an element of a tuple declaration, on the chart's bar; TradingView reads it on the requested bar.
```

The request reads an earlier value of a variable from a tuple declaration. Most requests keep it on the requested bars. This one cannot. The value is then the chart's and can differ from TradingView's.

### PF-W3013

```text
request.security payload reads the history of '<object_name>' under a builtin call on the chart's bar; TradingView evaluates it on the requested bar.
```

The request reads an earlier value of a variable inside a built-in call. Most requests keep it on the requested bars. This one cannot. The value is then the chart's and can differ from TradingView's.

### PF-W3014

```text
request.security on line <line> reads '<name>' on the chart's bar: only the chart knows it.
```

A request runs the script's lines on the requested bars, but the position, the orders and the trades belong to the chart. A value of the strategy in the request, in a function it calls or in a line above it that leads to its value is the chart's.

### PF-W3015

```text
request.security on line <line> leads to '<name>', which has no effect there: only the chart places orders.
```

A function that a request calls runs on the requested bars. An order, a cancellation or a risk rule in it is left out there: the strategy trades on the chart's bars only.

### PF-W3016

```text
A request inside another request is calculated as on the chart, because it cannot run on the bars of the outer request, where TradingView evaluates it.
```

On TradingView a request inside another one runs on the bars of the outer one. PineForge leaves it on the chart's if a call takes it beside a value that only the chart has, and a loop calls the function that makes the outer request and changes what that one reads.

**What to do:** Write it as a request of its own, outside the other one, with its symbol and timeframe.

### PF-W3017

```text
A request reads '<name>' on the chart's bar; TradingView works it out on the requested bar.
```

On TradingView the lines that a requested variable has its value from run on the requested bars. PineForge can't run them there if a loop around the request changes the variable. A chain of over five requests, or a method in these lines, can stop it, too. The request then gets the chart's value.

**What to do:** Put the lines that work it out into a function of their own, and ask for a call of that function.

### PF-W3018

```text
request.<request_name>() changes '<name>' in its expression, but on the chart '<name>' stays as it was. On TradingView it can change there, too.
```

TradingView works out the expression of a request on the chart as well, so what it changes is changed there, too. PineForge does the same with the line of the request. Where it isn't known when TradingView does so, the chart keeps the list or the object as it was, until the next bar makes it anew.

**What to do:** Write the request, or the call of the function that makes it, on a line of its own outside of blocks, loops and functions, and use its value here.

### PF-W3020

```text
The request of this call reads '<name>' through a function, and another line of the same if, switch or loop changes '<name>'. TradingView can give another value there.
```

TradingView runs the lines above a request in its block on each of its bars, also where a function makes the request. We have compared only some forms of a call in a loop, a line in another arm or an expression that calls a function. The variable is as the rest of the script leaves it.

**What to do:** In an if or a switch, write the request itself below that line, with '\<name\>' in its expression. If only another arm has that line, write this call on a line of its own below the if or the switch. In a loop, put the loop into the function that the request calls.

### PF-W3021

```text
This request stands in a loop and reads what '<name>' holds. It doesn't see what the script has put into '<name>' up to that pass. We haven't compared this form with TradingView, so the value can differ.
```

TradingView refuses a request in a loop that reads out of a list or an object what the loop changes above it. We haven't compared one that takes the whole of it or has it under another name, nor an object that a line below changes. The request has what the declaration or an earlier bar left there.

**What to do:** Write the request ahead of the loop, below the lines that change '\<name\>': there it sees every line above it. Where the passes need different values, write one request for each.

## The conversion itself

### PF-W5002

```text
input key '<key>' is shared by the inputs at <spots> and <spots2>: PineForge sets an input override by its title, else by the name of the declaration holding it, so one override sets all of them.
```

Several inputs share one override key (their title, else their declaration's name), so one override sets all of them; give each input its own title.

**What to do:** Give each input its own title to override them apart.

### PF-W5010

```text
<object_name>[...] reads the current <kind> in PineForge because the parameter has no stored history.
```

Indexing a function parameter's array or matrix with \[\] reads the current collection in PineForge, because PineForge stores no history for the parameter.

### PF-W5011

```text
<object_name>[...] reads the current <name> reference in PineForge: no history of this variable is kept here, where TradingView reads the reference it held that many bars back.
```

Indexing an object or drawing variable with \[\] reads its current reference in PineForge, while TradingView reads the reference it held that many bars back.

### PF-W5012

```text
<kind> history indexing uses the current collection element in PineForge; the engine does not retain per-bar collection IDs, so this result can differ from TradingView and a missing index is not represented faithfully.
```

PineForge keeps no history of this array or map here and reads the element that it has now, so the result can differ from TradingView.

## Codes of earlier versions

This version gives none of these codes. If you see one of them, an earlier version converted
your script: convert it again with the newest one.

PF-W1001, PF-W1002, PF-W1003, PF-W1004, PF-W1005, PF-W1006, PF-W1007, PF-W1008, PF-W1009, PF-W1010,
PF-W1011, PF-W1012, PF-W1013, PF-W1014, PF-W1015, PF-W1016, PF-W1017, PF-W1018, PF-W1019, PF-W1020,
PF-W1021, PF-W1022, PF-W1023, PF-W1024, PF-W1025, PF-W1026, PF-W1027, PF-W1031, PF-W1034, PF-W1035,
PF-W1036, PF-W1037, PF-W1038, PF-W1039, PF-W1040, PF-W1041, PF-W1042, PF-W1043, PF-W1044, PF-W1045,
PF-W1046, PF-W1047, PF-W1048, PF-W1049, PF-W1050, PF-W1051, PF-W1052, PF-W1053, PF-W1054, PF-W1055,
PF-W1056, PF-W1057, PF-W1058, PF-W1059, PF-W1060, PF-W1061, PF-W1062, PF-W1063, PF-W1064, PF-W1065,
PF-W1066, PF-W1073, PF-W1074, PF-W1075, PF-W1076, PF-W1077, PF-W1078, PF-W1079, PF-W1080, PF-W1081,
PF-W1082, PF-W1083, PF-W1084, PF-W1085, PF-W1086, PF-W1087, PF-W1088, PF-W1089, PF-W1090, PF-W1091,
PF-W1092, PF-W1093, PF-W1094, PF-W1095, PF-W1096, PF-W1097, PF-W1098, PF-W1099, PF-W1100, PF-W1500,
PF-W1501, PF-W1502, PF-W1505, PF-W1506, PF-W1521, PF-W1522, PF-W1545, PF-W1546, PF-W1547, PF-W1548,
PF-W1549, PF-W1550, PF-W1551, PF-W1552, PF-W1554, PF-W1556, PF-W2001, PF-W2002, PF-W2003, PF-W3001,
PF-W3004, PF-W3005, PF-W3007, PF-W3008, PF-W3011, PF-W5001, PF-W5003, PF-W5004, PF-W5005, PF-W5006,
PF-W5007, PF-W5008, PF-W5009.
