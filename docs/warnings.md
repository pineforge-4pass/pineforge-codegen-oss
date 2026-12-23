<!-- Made by scripts/gen_diagnostics_catalog.py from pineforge_codegen/diagnostics_catalog.json.
Don't edit this page by hand. -->

# Warnings and notes

A script with one of these messages is converted all the same. The message says what to
look out for: a value that can differ from TradingView's, or a call that does nothing in a
backtest.

The block under a code is the message; `<...>` stands for a name, a type or a number from
your script. Messages that stop a script are on the page
[Why a script is refused](refusals.md).

- [What PineForge does not support](#what-pineforge-does-not-support): 156
- [Names and types](#names-and-types): 15
- [Other symbols and timeframes](#other-symbols-and-timeframes): 16
- [The conversion itself](#the-conversion-itself): 12

## What PineForge does not support

### PF-W1001

```text
<context>: map keys must be string in PineForge's supported map subset.
```

PineForge supports maps with string keys only; declare the map's key type as string; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1002

```text
<context>: map values must be primitive in PineForge's supported map subset.
```

PineForge supports maps whose values are float, int, bool or string only; use one of those as the value type; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1003

```text
matrix<<element_type>> is not supported when the UDT contains a map field; rollback would retain live map aliases.
```

A matrix of a user-defined type with a map field is refused because rollback would keep live map references; use an array of that type instead; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Use array\<UDT\> for recursively checkpointed state.

### PF-W1004

```text
matrix<<element_type>>: nested collection element types not supported in v1.
```

A matrix cannot hold another collection as its element type in PineForge; use float, int, bool, string, color or a user-defined type; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1005

```text
input.color(...) requires a color defval (e.g. color.red or color.new(color.red, 50)).
```

input.color needs a color as its default value, for example color.red or color.new(color.red, 50); inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1006

```text
input.color(...) defval must be a color constant (color.red, ...), a color literal (#rrggbb), or a color.new(...) / color.rgb(...) builder. Arbitrary expressions are not supported: the engine has no color helper, so codegen routes input.color through the int getter — any non-color defval would silently store a numeric value with no color encoding.
```

The default of input.color must be a color constant, a \#rrggbb literal or a color.new or color.rgb call; other expressions are refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Replace the defval with color.\<name\> or color.new(...).

### PF-W1007

```text
input.source(...) requires a native series defval (close, open, high, low, hl2, hlc3, ohlc4, ...).
```

input.source needs a default chart series such as close as its first argument or defval; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1008

```text
input.source(...) defval must be a native chart series (open, high, low, close, volume, hl2, hlc3, ohlc4, hlcc4). User series, computed expressions, and indicator outputs are not supported: input.source is restricted to native OHLCV series.
```

The default of input.source must be a native chart series (open, high, low, close, volume, hl2, hlc3, ohlc4, hlcc4); computed series are refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Use one of: close, open, high, low, hl2, hlc3, ohlc4.

### PF-W1009

```text
<kind>() declarations are not supported; PineForge runs strategies only.
```

PineForge runs strategies only, so a script declared with indicator() or library() is refused; declare it with strategy() and add orders; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Replace the declaration with strategy(...) and add explicit entry/exit calls.

### PF-W1010

```text
Tuple reassignment [..] <op> is not Pine syntax: TradingView declares a tuple with '=' and has no tuple reassignment.
```

Pine has no tuple reassignment: declare a tuple once with '=' and reassign each variable on its own line; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Declare new names with \[a, b\] = f(), then reassign each variable on its own line.

### PF-W1011

```text
A tuple literal [..] cannot be a variable's value: TradingView rejects it here (Syntax error at input '[', CE10156). A tuple is only a function's or an if/switch arm's value or a request.security expression.
```

A tuple literal such as \[a, b\] cannot be assigned to a variable; return it from a function or if/switch arm and destructure the result; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Declare each variable on its own line (a = x, b = y), or return the tuple from a function: f() =\> \[x, y\], then \[a, b\] = f().

### PF-W1012

```text
A ternary cannot return a tuple: TradingView rejects [a, b] = c ? [..] : [..] ("Ternary operations cannot return tuples").
```

A ternary cannot produce a tuple (TradingView rejects it too); choose between tuples with an if or switch instead; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Select the tuple with an if or switch: \[a, b\] = if c, each arm ending in its tuple.

### PF-W1013

```text
ta.stoch(...) returns a single series in PineForge; tuple destructuring is not supported.
```

ta.stoch returns one series in PineForge, so destructuring it into a tuple is refused; assign it to a single variable; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Use k = ta.stoch(...) and compute smoothing separately if needed.

### PF-W1014

```text
History references on UDT drawing fields are not supported in PineForge.
```

A history index on a drawing field of a user-defined type would silently read the current field, so it is refused; copy the field to a variable first; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** \<var\_name\>.\<object\_member\>\[...\] would be read as the current-bar field, not prior-bar history. Copy the field to a bare drawing variable first, or remove the history reference.

### PF-W1015

```text
History references on tuple-destructured drawing handles are not supported in PineForge.
```

A drawing handle bound by tuple destructuring cannot be read through a history index; remove the history reference; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** \<object\_name\>\[...\] is a drawing handle from tuple destructuring; PineForge cannot historize that tuple element safely.

### PF-W1016

```text
x[k].<member>(): TradingView refuses a method call straight after the history-referencing operator (CE10010; CE10011 after an array's or a matrix's history).
```

TradingView rejects a method call written straight after a history index, x\[k\].method(); put the history reference in parentheses; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Call the method on the history reference in parentheses: (x\[k\]).\<member\>().

### PF-W1017

```text
x[k].<member>(): TradingView refuses a method call straight after the history-referencing operator (CE10010; CE10011 after an array's or a matrix's history).
```

TradingView rejects a method call written straight after a history index, x\[k\].method(); put the history reference in parentheses; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Call the method on the history reference in parentheses: (\<object\_name\>\[\<index\>\]).\<member\>().

### PF-W1018

```text
<object_name>[<index>].<member>(): TradingView refuses a method call straight after the history-referencing operator (CE10010; CE10011 after an array's or a matrix's history).
```

TradingView rejects a method call written straight after a history index, x\[k\].method(); put the history reference in parentheses; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Call the method on the history reference in parentheses: (x\[k\]).\<member\>().

### PF-W1019

```text
<object_name>[<index>].<member>(): TradingView refuses a method call straight after the history-referencing operator (CE10010; CE10011 after an array's or a matrix's history).
```

TradingView rejects a method call written straight after a history index, x\[k\].method(); put the history reference in parentheses; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Call the method on the history reference in parentheses: (\<object\_name\>\[\<index\>\]).\<member\>().

### PF-W1020

```text
x[k].<member>: TradingView refuses a field read straight after the history-referencing operator (CE10011: "User variable identifiers should not contain '.'").
```

TradingView rejects a field read written straight after a history index, x\[k\].field; put the history reference in parentheses; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Read the field of the history reference in parentheses: (x\[k\]).\<member\>.

### PF-W1021

```text
x[k].<member>: TradingView refuses a field read straight after the history-referencing operator (CE10011: "User variable identifiers should not contain '.'").
```

TradingView rejects a field read written straight after a history index, x\[k\].field; put the history reference in parentheses; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Read the field of the history reference in parentheses: (\<object\_name\>\[\<index\>\]).\<member\>.

### PF-W1022

```text
<object_name>[<index>].<member>: TradingView refuses a field read straight after the history-referencing operator (CE10011: "User variable identifiers should not contain '.'").
```

TradingView rejects a field read written straight after a history index, x\[k\].field; put the history reference in parentheses; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Read the field of the history reference in parentheses: (x\[k\]).\<member\>.

### PF-W1023

```text
<object_name>[<index>].<member>: TradingView refuses a field read straight after the history-referencing operator (CE10011: "User variable identifiers should not contain '.'").
```

TradingView rejects a field read written straight after a history index, x\[k\].field; put the history reference in parentheses; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Read the field of the history reference in parentheses: (\<object\_name\>\[\<index\>\]).\<member\>.

### PF-W1024

```text
footprint.<footprint>(...) is not supported.
```

PineForge reads only the delta of a footprint value; every other footprint member is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** PineForge reads a footprint's delta() only: the fp\_delta\_\<ticks\>\_\<va\> column of the feed a requests manifest pins for the symbol requested.

### PF-W1025

```text
<full>(...) is not supported.
```

PineForge has no currency-conversion data, so request.currency\_rate is refused; supply the rate yourself, for example as an input; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Currency conversion data not available in PineForge.

### PF-W1026

```text
<full>(...) is not supported.
```

PineForge cannot load external Quandl data, so request.quandl is refused; remove it; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** External Quandl data not available in PineForge.

### PF-W1027

```text
<full>(...) is not supported.
```

PineForge cannot load external seed data feeds, so request.seed is refused; remove it; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** External seed data feeds not available in PineForge.

### PF-W1028

```text
<full>(...) is not supported.
```

ticker.kagi builds a Kagi symbol, which PineForge cannot run; PineForge supports multi-timeframe requests on the chart's own symbol only; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** ticker.kagi() chart-type modifier / cross-symbol construction not supported — PineForge runs same-symbol MTF only via request.security with the chart's own tickerid.

### PF-W1029

```text
<full>(...) is not supported.
```

ticker.linebreak builds a Line Break symbol, which PineForge cannot run; PineForge supports multi-timeframe requests on the chart's own symbol only; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** ticker.linebreak() chart-type modifier / cross-symbol construction not supported — PineForge runs same-symbol MTF only via request.security with the chart's own tickerid.

### PF-W1030

```text
<full>(...) is not supported.
```

ticker.modify builds a modified symbol identifier, which PineForge cannot request; PineForge supports multi-timeframe requests on the chart's own symbol only; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** ticker.modify() chart-type modifier / cross-symbol construction not supported — PineForge runs same-symbol MTF only via request.security with the chart's own tickerid.

### PF-W1031

```text
<full>(...) is not supported.
```

ticker.new builds another symbol identifier, which PineForge cannot request; PineForge supports multi-timeframe requests on the chart's own symbol only; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** ticker.new() chart-type modifier / cross-symbol construction not supported — PineForge runs same-symbol MTF only via request.security with the chart's own tickerid.

### PF-W1032

```text
<full>(...) is not supported.
```

ticker.pointfigure builds a Point and Figure symbol, which PineForge cannot run; PineForge supports multi-timeframe requests on the chart's own symbol only; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** ticker.pointfigure() chart-type modifier / cross-symbol construction not supported — PineForge runs same-symbol MTF only via request.security with the chart's own tickerid.

### PF-W1033

```text
<full>(...) is not supported.
```

ticker.renko builds a Renko symbol, which PineForge cannot run; PineForge supports multi-timeframe requests on the chart's own symbol only; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** ticker.renko() chart-type modifier / cross-symbol construction not supported — PineForge runs same-symbol MTF only via request.security with the chart's own tickerid.

### PF-W1034

```text
ticker.heikinashi(...) is supported only for the chart's own symbol.
```

ticker.heikinashi is accepted only for the chart's own symbol (syminfo.tickerid); another symbol's Heikin-Ashi candles cannot be loaded; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Pass syminfo.tickerid: PineForge applies the Heikin-Ashi candle transform to the chart symbol inside request.security, but cannot load an alternate symbol's HA candles.

### PF-W1035

```text
<full>(...) is not implemented yet.
```

This call names a function on PineForge's not-yet-implemented list, so it is refused rather than compiled into something that silently misbehaves; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** timeframe.from\_seconds is not yet implemented; codegen would emit 'false' and silently produce wrong TF strings.

### PF-W1036

```text
<name>(...) is not implemented yet.
```

This call names a function on PineForge's not-yet-implemented list, so it is refused rather than compiled into something that silently misbehaves; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** timeframe.from\_seconds is not yet implemented; codegen would emit 'false' and silently produce wrong TF strings.

### PF-W1037

```text
<full>: footprint.* (bid/ask volume rows) is not supported in PineForge batch backtests; it requires tick-level data the engine does not consume.
```

footprint.\* calls need tick-level bid/ask volume rows, which a PineForge batch backtest does not load; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Remove the call or replace it with native OHLCV-based logic.

### PF-W1038

```text
<full>: volume_row.* is not supported in PineForge batch backtests; same reason as footprint.*.
```

volume\_row.\* calls need tick-level volume rows, which a PineForge batch backtest does not load; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Remove the call or replace it with native OHLCV-based logic.

### PF-W1039

```text
library() declarations are not supported; PineForge runs strategies only.
```

PineForge runs strategies only, so a library() declaration is refused; use strategy() and paste any library code into the script; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Use strategy(...) and inline or pre-expand library code before uploading.

### PF-W1040

```text
Bare barssince(...) is broken in PineForge codegen.
```

The bare barssince(...) form does not work in PineForge; call ta.barssince(...) instead; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Use ta.barssince(...) instead.

### PF-W1041

```text
ta.sum is not a PineScript v6 function.
```

ta.sum does not exist in Pine v6; use math.sum(source, length) for a rolling sum; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Use math.sum(...) instead.

### PF-W1042

```text
ta.<name> is a PineScript v6 variable, not a function.
```

This ta.\* name is a built-in variable, not a function, so write it without parentheses; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Use ta.\<name\> without parentheses.

### PF-W1043

```text
<full>(...) is not implemented in PineForge runtime.
```

This strategy.closedtrades or strategy.opentrades accessor is not available in PineForge; use one of the supported trade accessors; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1044

```text
<full>(...) is not implemented in PineForge runtime.
```

Open trades have no exit data in Pine v6: this accessor exists only on strategy.closedtrades, so it cannot be read from strategy.opentrades; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** \<hint\>

### PF-W1045

```text
strategy.<name>(...) is not implemented in PineForge runtime.
```

This strategy.\* function is not implemented in PineForge; check the spelling or use a supported strategy function; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1046

```text
strategy.exit(...) requires at least one price or trailing parameter in PineForge.
```

strategy.exit needs a price or trailing parameter (profit, loss, limit, stop or a trail setting); use strategy.close for a plain market exit; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Use strategy.close(...) for market exits.

### PF-W1047

```text
<full>(...) is not supported. Only request.security(...) and request.security_lower_tf(...) are available in PineForge.
```

Only request.security and request.security\_lower\_tf are supported; other request.\* calls need data feeds PineForge does not provide; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** External request feeds and other request.\* variants are intentionally unavailable.

### PF-W1048

```text
ta.<name>(...) is not implemented in PineForge runtime.
```

PineForge has no implementation of this ta.\* function, so the call is refused instead of compiling to a silent stub; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1049

```text
math.<name>(...) is not implemented in PineForge runtime.
```

PineForge has no implementation of this math.\* function, so the call is refused instead of compiling to a silent stub; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1050

```text
str.<name>(...) is not implemented in PineForge runtime.
```

PineForge has no implementation of this str.\* function, so the call is refused instead of compiling to a silent stub; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1051

```text
input.<name>(...) is not implemented in PineForge runtime.
```

PineForge has no implementation of this input.\* function, so the call is refused; use one of the supported input functions; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1052

```text
timeframe.<name>(...) is not implemented in PineForge runtime.
```

PineForge implements only timeframe.change and timeframe.in\_seconds; any other timeframe.\* function is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1053

```text
color.<name>(...) is not implemented in PineForge runtime.
```

PineForge implements only color.new, color.rgb and color.r/g/b/t; any other color.\* function is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1054

```text
runtime.<name>(...) is not implemented in PineForge runtime.
```

PineForge implements only runtime.error; any other runtime.\* function is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1055

```text
log.<name>(...) is not implemented in PineForge runtime.
```

PineForge implements only log.info, log.warning and log.error; any other log.\* function is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1056

```text
array.<name>(...) is not implemented in PineForge runtime.
```

PineForge has no implementation of this array.\* function, so the call is refused instead of compiling to a silent stub; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1057

```text
map.<name>(...) is not implemented in PineForge runtime.
```

PineForge has no implementation of this map.\* function, so the call is refused instead of compiling to a silent stub; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1058

```text
map keys must be string in PineForge's supported map subset.
```

PineForge maps support only string keys; declare the map with string as its key type; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1059

```text
map values must be primitive in PineForge's supported map subset.
```

PineForge maps can hold only float, int, bool or string values; other value types such as collections or objects are refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1060

```text
matrix<<t>>: nested collection element types not supported in v1.
```

A matrix cannot hold another collection as its element type in PineForge; use float, int, bool, string, color or a user-defined type; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1061

```text
matrix<<t>> is not supported when the UDT contains a map field; rollback would retain live map aliases.
```

A matrix of a user-defined type with a map field is refused because rollback would keep live map references; use an array of that type instead; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Use array\<UDT\> for recursively checkpointed state.

### PF-W1062

```text
matrix<<t>> element type not supported. Allowed: float, int, bool, string, color, or a declared UDT.
```

A matrix element must be float, int, bool, string, color or a declared user-defined type; any other element type is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1063

```text
matrix.<name>(...) is not implemented in PineForge runtime.
```

PineForge has no implementation of this matrix.\* function, so the call is refused instead of compiling to a silent stub; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1064

```text
<ns>.<name>(...) is not implemented in PineForge runtime.
```

PineForge implements only part of the line, box, label and linefill functions; this one is not implemented, so the call is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1065

```text
chart.point.<name>(...) is not implemented in PineForge runtime.
```

PineForge implements only chart.point.new, now, from\_index, from\_time and copy; any other chart.point.\* function is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1066

```text
'export' is a Pine library keyword; PineForge runs strategies only and does not support exported functions/types.
```

'export' marks library code; PineForge runs strategies only, so remove the keyword and inline any library code into the strategy; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Remove the 'export' keyword (and inline any library code into the strategy script).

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

### PF-W1073

```text
<object_name>.<member>: footprint.* (bid/ask volume rows) is not supported in PineForge batch backtests; it requires tick-level data the engine does not consume.
```

Members of the footprint.\* namespace need tick-level bid/ask volume rows, which a PineForge batch backtest does not load; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1074

```text
<object_name>.<member>: volume_row.* is not supported in PineForge batch backtests; same reason as footprint.*.
```

Members of the volume\_row.\* namespace need tick-level volume rows, which a PineForge batch backtest does not load; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1075

```text
<object_name>.<member>: dividends.* is not available in PineForge — fundamental dividend data is not loaded.
```

dividends.\* fields read fundamental dividend data, which PineForge does not load outside a recorded request; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1076

```text
<object_name>.<member>: earnings.* is not available in PineForge — fundamental earnings data is not loaded.
```

earnings.\* fields read fundamental earnings data, which PineForge does not load outside a recorded request; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1077

```text
<object_name>.<member>: splits.* is not available in PineForge — corporate-action split data is not loaded.
```

splits.\* fields read corporate-action split data, which PineForge does not load outside a recorded request; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1078

```text
<object_name>.<member> is a visual/style constant with no runtime value in PineForge backtests; it is only accepted as an argument to visual calls (plot, plotshape, hline, label.new, table.cell, ...), which PineForge parses and skips.
```

A visual or style constant has no value in a backtest; it may only be passed to plotting and drawing calls, which PineForge skips; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Constant-namespace members cannot flow into strategy logic; codegen would emit a string literal while the analyzer types the read as int.

### PF-W1079

```text
<object_name>.<member> is not a Pine alert constant; only alert.freq_all, alert.freq_once_per_bar and alert.freq_once_per_bar_close exist.
```

The alert.\* member is not one of Pine's alert frequency constants; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Constant-namespace members cannot flow into strategy logic; codegen would emit a string literal while the analyzer types the read as int.

### PF-W1080

```text
<object_name>.<member> is not a barmerge constant; only barmerge.gaps_on, barmerge.gaps_off, barmerge.lookahead_on and barmerge.lookahead_off exist.
```

The barmerge.\* member is not one of Pine's gaps or lookahead constants; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Constant-namespace members cannot flow into strategy logic; codegen would emit a string literal while the analyzer types the read as int.

### PF-W1081

```text
syminfo.<member> is not implemented in PineForge runtime.
```

PineForge does not implement this syminfo.\* member, so reading it is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

### PF-W1082

```text
request.security parameter '<kw_name>' is not allowed in PineForge.
```

request.security accepts only a few named parameters in PineForge; this one is refused instead of being silently ignored, so remove it; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Only symbol, timeframe, expression, gaps, and lookahead are accepted.

### PF-W1083

```text
Extra positional arguments to request.security are not allowed in PineForge.
```

request.security accepts at most five positional arguments (symbol, timeframe, expression, gaps, lookahead); remove the extra ones; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Only symbol, timeframe, expression, gaps, and lookahead are accepted.

### PF-W1084

```text
request.security gaps must be barmerge.gaps_on or barmerge.gaps_off.
```

The gaps argument of request.security must be written literally as barmerge.gaps\_on or barmerge.gaps\_off, the only forms PineForge reads; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Codegen only recognizes the barmerge.gaps\_\* literal; other values are silently treated as gaps\_off.

### PF-W1085

```text
request.security lookahead must be barmerge.lookahead_on or barmerge.lookahead_off.
```

request.security accepts barmerge.lookahead\_on or barmerge.lookahead\_off directly or through immutable simple or input-selected values fixed before the first bar; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Use barmerge.lookahead\_\* constants selected by values fixed before the first bar.

### PF-W1086

```text
request.security: <kw_name>=<object_name>.<val_member> is not supported. The engine ignores this kwarg, which would silently produce different prices from TradingView.
```

PineForge ignores request.security's price-adjustment settings, so only no-op values are accepted; others would silently give prices unlike TradingView's; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Allowed values: \<allowed\>.

### PF-W1087

```text
request.security: <kw_name>=... must be a constant member access of the form <kw_name>.<value> (got a non-constant expression).
```

A request.security price-adjustment setting must be a plain constant of the form name.value (like adjustment.none), not a computed expression; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Allowed values: \<allowed\>.

### PF-W1088

```text
<name> <message> (TradingView: <spelled>).
```

A nz or fixnan call whose arguments match none of TradingView's signatures (unknown name, too many or missing arguments) is refused, as TradingView refuses it; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Use the parameters of TradingView's signature.

### PF-W1089

```text
ta.<name> <message> (TradingView: <signature>).
```

A ta.\* call whose arguments match none of TradingView's signatures (unknown or repeated parameter, too many or missing arguments) is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Use the parameters of TradingView's signature.

### PF-W1090

```text
request.security: invalid timeframe literal '<timeframe>'. Expected Pine TF format like '1', '15', '1H', '1D', '15S'.
```

The timeframe string given to request.security is not a valid Pine timeframe such as 1, 15, 1H, 1D or 15S, so it is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** empty timeframe literal

### PF-W1091

```text
request.security: invalid timeframe literal '<timeframe>'. Expected Pine TF format like '1', '15', '1H', '1D', '15S'.
```

The timeframe string given to request.security is not a valid Pine timeframe such as 1, 15, 1H, 1D or 15S, so it is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** non-integer timeframe magnitude '\<digits\>'

### PF-W1092

```text
request.security: invalid timeframe literal '<timeframe>'. Expected Pine TF format like '1', '15', '1H', '1D', '15S'.
```

The timeframe string given to request.security is not a valid Pine timeframe such as 1, 15, 1H, 1D or 15S, so it is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** timeframe magnitude must be positive

### PF-W1093

```text
request.security: invalid timeframe literal '<timeframe>'. Expected Pine TF format like '1', '15', '1H', '1D', '15S'.
```

The timeframe string given to request.security is not a valid Pine timeframe such as 1, 15, 1H, 1D or 15S, so it is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** unknown timeframe suffix '\<suffix\>'

### PF-W1094

```text
request.security_lower_tf: invalid timeframe literal '<timeframe>'. Expected Pine TF format like '1', '15', '1H', '1D', '15S'.
```

The timeframe string given to request.security\_lower\_tf is not a valid Pine timeframe such as 1, 15, 1H, 1D or 15S, so it is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** empty timeframe literal

### PF-W1095

```text
request.security_lower_tf: invalid timeframe literal '<timeframe>'. Expected Pine TF format like '1', '15', '1H', '1D', '15S'.
```

The timeframe string given to request.security\_lower\_tf is not a valid Pine timeframe such as 1, 15, 1H, 1D or 15S, so it is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** non-integer timeframe magnitude '\<digits\>'

### PF-W1096

```text
request.security_lower_tf: invalid timeframe literal '<timeframe>'. Expected Pine TF format like '1', '15', '1H', '1D', '15S'.
```

The timeframe string given to request.security\_lower\_tf is not a valid Pine timeframe such as 1, 15, 1H, 1D or 15S, so it is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** timeframe magnitude must be positive

### PF-W1097

```text
request.security_lower_tf: invalid timeframe literal '<timeframe>'. Expected Pine TF format like '1', '15', '1H', '1D', '15S'.
```

The timeframe string given to request.security\_lower\_tf is not a valid Pine timeframe such as 1, 15, 1H, 1D or 15S, so it is refused; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** unknown timeframe suffix '\<suffix\>'

### PF-W1098

```text
Invalid value of the 'timeframe' argument ('<timeframe>') in the '<function>' function.
```

TradingView stops the run with this message when a request's timeframe is no timeframe; inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Write a whole number of minutes, 1 or more ("240" for four hours), or S, D, W or M, alone or after such a number.

### PF-W1099

```text
Cannot parse resolution '<timeframe>'. - Invalid format
```

TradingView stops the run with this message at time() and timeframe.change(), and PineForge also at time\_close() and timeframe.in\_seconds(); inside a switch arm PineForge warns instead and keeps the arm's lowering.

**What to do:** Write a whole number of minutes, 1 or more ("240" for four hours), or S, D, W or M, alone or after such a number.

### PF-W1500

```text
<call>: this request can select an alternate symbol, but PineForge always loads the current chart symbol.
```

PineForge no longer reports this warning. PF-W1523 is reported for a request that can select another symbol.

**What to do:** It reads no feed of another symbol: \<reasons\>. Every reachable symbol value must resolve to syminfo.tickerid or syminfo.ticker for exact results.

### PF-W1501

```text
<call>: no data is pinned for this request; the run stops with an error where its value is read.
```

A request.security of another symbol has no pinned data, so the run stops with an error where its value is read; its symbol and timeframe must be known up front.

**What to do:** PineForge reads another symbol's feed only for a symbol and timeframe registration computes before the first bar; \<reasons\>.

### PF-W1502

```text
color(...) cast has no effect in PineForge backtests (visual only); it emits a default color.
```

A color(...) cast is visual only and has no effect on a backtest, so PineForge ignores it and uses a default color.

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

### PF-W1505

```text
ta.ema seeds from the first value of the data PineForge runs, so it can differ from TradingView at the start of a run whose reference started where your range starts.
```

PineForge no longer reports this note. Since engine 1.15.0, a chart EMA starts by default with the average of the first length values.

**What to do:** The first-value seed matches TradingView when its chart had history before your range, and the difference has decayed by then. If your TradingView reference starts at your range start, declare it: set series\_origin\_ms to the open time of its first bar (a run option, passed through syminfo). The indicator is then na for the first length-1 bars and starts from the SMA of the first length bars, as TradingView does. The same holds for ta.macd and ta.tsi; ta.kc and ta.kcw already start that way in every run. Declaring it also starts request.security series at the first whole higher-timeframe bucket at or after that time, and a plain security expression stays na until the first higher-timeframe bar completes.

### PF-W1506

```text
color.<name>(...) has no effect in PineForge backtests (visual only); it evaluates its arguments and emits a default color.
```

A cosmetic color function has no effect on a backtest, so PineForge evaluates its arguments and uses a default color.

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

### PF-W1521

```text
PineForge returns na for syminfo.<member>.
```

PineForge always returns na for this field. An expression can still use that missing value to choose another value.

### PF-W1522

```text
In this condition, PineForge returns na for syminfo.<member>.
```

PineForge always returns na for this field. A condition that checks for a missing value can still be true.

### PF-W1523

```text
<call>: this request can select another symbol, and PineForge has no bars of it for this request. With that symbol a value that is only drawn is na, and any other read of it stops the run.
```

With the chart's symbol the request reads the chart's bars. PineForge has no bars of another symbol for it: a value that is only drawn or sent as an alert is na then, and the run stops where anything else reads the value.

**What to do:** Every reachable symbol value must resolve to syminfo.tickerid or syminfo.ticker for exact results.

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

**What to do:** PineForge backtests load the chart's symbol only (syminfo.tickerid, syminfo.ticker), and reads another symbol's feed only when \<blocker\>. The value it lowers to reaches alerts, plots and tables only.

### PF-W1532

```text
<call>: value reaches only display/alert sinks; lowered to na; trades are unaffected.
```

PineForge loads only the chart's symbol; this request for another symbol only feeds plots, alerts or tables, so it becomes na and trades are unaffected.

**What to do:** PineForge backtests load the chart's symbol only (syminfo.tickerid, syminfo.ticker). The value it lowers to reaches alerts, plots and tables only.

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

**What to do:** PineForge backtests load the chart's symbol only (syminfo.tickerid, syminfo.ticker), and reads another symbol's feed only when \<blocker\>. Its value can reach a trade: \<reason\>.

### PF-W1540

```text
<call>: no data is pinned for this request; the run stops with an error where its value is read.
```

PineForge loads only the chart's symbol, and this request for another symbol can reach a trade, so the run stops with an error where its value is read.

**What to do:** PineForge backtests load the chart's symbol only (syminfo.tickerid, syminfo.ticker). Its value can reach a trade: \<reason\>.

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

### PF-W1545

```text
<call>: no data is pinned for this request; the run stops with an error where it is evaluated.
```

PineForge loads no other symbol's lower-timeframe bars, and this request's value can reach a trade, so the run stops with an error where it is evaluated.

**What to do:** PineForge loads no other symbol's lower-timeframe bars. Its value can reach a trade: it decides a loop's break or continue.

### PF-W1546

```text
<call>: no data is pinned for this request; the run stops with an error where it is evaluated.
```

PineForge loads no other symbol's lower-timeframe bars, and this request's value can reach a trade, so the run stops with an error where it is evaluated.

**What to do:** PineForge loads no other symbol's lower-timeframe bars. Its value can reach a trade: it is a history offset.

### PF-W1547

```text
<call>: no data is pinned for this request; the run stops with an error where it is evaluated.
```

PineForge loads no other symbol's lower-timeframe bars, and this request's value can reach a trade, so the run stops with an error where it is evaluated.

**What to do:** PineForge loads no other symbol's lower-timeframe bars. Its value can reach a trade: it is written to a field or element.

### PF-W1548

```text
<call>: no data is pinned for this request; the run stops with an error where it is evaluated.
```

PineForge loads no other symbol's lower-timeframe bars, and this request's value can reach a trade, so the run stops with an error where it is evaluated.

**What to do:** PineForge loads no other symbol's lower-timeframe bars. Its value can reach a trade: it reaches \<label\>.

### PF-W1549

```text
<call>: no data is pinned for this request; the run stops with an error where it is evaluated.
```

PineForge loads no other symbol's lower-timeframe bars, and this request's value can reach a trade, so the run stops with an error where it is evaluated.

**What to do:** PineForge loads no other symbol's lower-timeframe bars. Its value can reach a trade: its expression calls \<label\>.

### PF-W1550

```text
<call>: no data is pinned for this request; the run stops with an error where it is evaluated.
```

PineForge loads no other symbol's lower-timeframe bars, and this request's value can reach a trade, so the run stops with an error where it is evaluated.

**What to do:** PineForge loads no other symbol's lower-timeframe bars. Its value can reach a trade: its expression calls \<ns\>.\<name\>.

### PF-W1551

```text
<call>: its symbol can be another symbol's, whose lower-timeframe bars PineForge reads from the chart.
```

The request.security\_lower\_tf symbol can be another symbol, but PineForge only has the chart's lower-timeframe bars and reads those, so results can differ.

**What to do:** PineForge loads no other symbol's lower-timeframe bars. Every reachable symbol value must resolve to syminfo.tickerid or syminfo.ticker for exact results.

### PF-W1552

```text
<call>: its symbol can be another symbol's, whose lower-timeframe bars PineForge reads from the chart; its value reaches only display/alert sinks, so trades are unaffected.
```

The lower-timeframe request may name another symbol but reads the chart's bars; its value only feeds plots, alerts or tables, so trades are unaffected.

**What to do:** PineForge loads no other symbol's lower-timeframe bars. Every reachable symbol value must resolve to syminfo.tickerid or syminfo.ticker for exact results.

### PF-W1553

```text
color(...) cast preserves color values and na; PineForge does not render visual output.
```

A color cast retains its argument's packed value and missing-color sentinel; PineForge does not render the visual output.

### PF-W1554

```text
strategy(...) setting 'calc_on_every_history_tick = true' is not emulated by PineForge; the backtest runs once per bar
```

PineForge runs historical backtest bars once per bar rather than on simulated intrabar ticks, so calc\_on\_every\_history\_tick = true has no effect and results can differ from TradingView.

### PF-W1555

```text
strategy.exit parameter '<param_name>' sends no alert in PineForge, but its text is part of the order, as the comment is.
```

A strategy.exit call gives an alert text. PineForge sends no alerts in a backtest, but an exit's order is made with this text, as with its comment. Called again with another text, the exit is a new order: one that its group had cut gets all its units back.

### PF-W1556

```text
PineForge leaves out <function>() because the script never calls it. Calling it would cause this error: <reason>
```

A request in a function the script never calls needs no data. The warning explains why PineForge could not run the request.

## Names and types

### PF-W2001

```text
Untyped parameter '<param>' of callable '<callee>' receives <shared> and <incoming> at its written calls; a copy per call path would exceed <max_family_variants> copies and four per written call, so the calls share one body. When calls mix only int and float, PineForge converts int arguments to float. Other mixtures keep the type of the first call. Declare the parameter type to choose it.
```

The copy limit makes calls share one parameter type. If the arguments are all int or float and any is float, the parameter takes float. Other combinations keep the first argument type.

### PF-W2002

```text
Untyped parameter '<param>' of callable '<callee>' receives <current> and <candidate> through calls that share one written-call variant (cs<cs_idx>); PineForge types it <current>, so the other argument is converted. Declare the parameter type to choose it.
```

An untyped parameter receives two argument types through calls sharing one variant; PineForge types it by the first and converts the other, so declare the type.

### PF-W2003

```text
(...)[...] reads an element of the selected current array in PineForge: no history of a selection is kept, where TradingView reads the array it selected that many bars back.
```

Indexing a selected array with \[\] reads the current array, since PineForge keeps no history of selections; TradingView reads the array from that many bars back.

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

A variable read by a later store in a request.security replay is updated inside a switch or loop statement that replay cannot emit, so the request reads the chart value instead and the requested value may differ from TradingView's.

### PF-W2011

```text
request.security does not replay '<source>' because it is first reassigned after the request; the copied value reads the chart value instead, so the requested value may differ from TradingView's.
```

A scalar copy read by request.security copies a variable whose first reassignment appears after the request, so PineForge does not replay that variable and reads the chart value instead; the requested value may differ from TradingView's.

### PF-W2012

```text
request.security does not replay later store dependency '<name>' because a write inside an if expression cannot be replayed; the request reads the chart value instead, so the requested value may differ from TradingView's.
```

A variable read by a later store in a request.security replay is updated inside an if expression used as a value that statement replay cannot emit, so the request reads the chart value instead and the requested value may differ from TradingView's.

### PF-W2013

```text
request.security does not replay '<name>' because its tuple declaration cannot be replayed with history; the request reads the chart history instead, so the requested value may differ from TradingView's.
```

A tuple-declared variable read with history inside a request.security replay cannot have its tuple declaration replayed to advance its history, so the request reads the chart history instead and the requested value may differ from TradingView's.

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

## Other symbols and timeframes

### PF-W3001

```text
request.security timeframe reads '<name>', which the script reassigns: PineForge registers every request before the first bar, where it holds its initial value, and cannot compute it there ('<where>' <reason>)
```

With dynamic\_requests = false, PineForge must register requests before the first bar. If it cannot compute a reassigned variable then, it uses its initial value. With dynamic requests on, the request reads the timeframe when it runs.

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

### PF-W3004

```text
request.security payload calls function '<callee_name>' on the chart's bar: a payload inlines a function under a builtin call only when its body is a single expression and so is every user call it makes, directly or through a global's value; TradingView evaluates it on the requested bar.
```

PineForge no longer reports this warning.

### PF-W3005

```text
request.security payload calls function '<callee_name>' on the chart's bar: a payload inlines a method on the requested bar only for a scalar receiver and arguments and a single-expression body reading no mutable global, whose user calls, directly or through a global's value, are single expressions too; TradingView evaluates it on the requested bar.
```

PineForge no longer reports this warning.

### PF-W3006

```text
request.security payload calls function '<callee_name>' on the chart's bar: the evaluator cannot inline it (<reason>); TradingView evaluates it on the requested bar.
```

A function in a request.security expression runs on the chart's bar, not the requested one, because PineForge's evaluator cannot inline it for the stated reason.

### PF-W3007

```text
request.security payload calls method '<callee_member>' on the chart's bar: a payload inlines a function under a builtin call only when its body is a single expression and so is every user call it makes, directly or through a global's value; TradingView evaluates it on the requested bar.
```

PineForge no longer reports this warning.

### PF-W3008

```text
request.security payload calls method '<callee_member>' on the chart's bar: a payload inlines a method on the requested bar only for a scalar receiver and arguments and a single-expression body reading no mutable global, whose user calls, directly or through a global's value, are single expressions too; TradingView evaluates it on the requested bar.
```

PineForge no longer reports this warning.

### PF-W3009

```text
request.security payload calls method '<callee_member>' on the chart's bar: the evaluator cannot inline it (<reason>); TradingView evaluates it on the requested bar.
```

A method in a request.security expression runs on the chart's bar, not the requested one, because PineForge's evaluator cannot inline it for the stated reason.

### PF-W3010

```text
request.security payload keeps its user calls under builtin calls and its methods on the chart's bar, as before: <message> (line <line>); TradingView evaluates them on the requested bar.
```

PineForge keeps this request.security payload's user calls under builtin calls and its methods on the chart's bar, for the stated reason, unlike TradingView.

### PF-W3011

```text
request.security payload keeps its user calls under builtin calls and its methods on the chart's bar, as before: <message>; TradingView evaluates them on the requested bar.
```

PineForge no longer reports this warning.

### PF-W3012

```text
request.security payload reads the history of '<name>', an element of a tuple declaration, on the chart's bar; TradingView reads it on the requested bar.
```

A request.security expression reads the history of a tuple-declared variable on the chart's bar, where TradingView reads it on the requested bar.

### PF-W3013

```text
request.security payload reads the history of '<object_name>' under a builtin call on the chart's bar; TradingView evaluates it on the requested bar.
```

A request.security expression reads a variable's history inside a builtin call on the chart's bar, where TradingView evaluates it on the requested bar.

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

PineForge calculates a request inside another one on the bars of the outer one, as TradingView does. It cannot yet if the outer one has Heikin-Ashi bars or one of the two is of another symbol: the inner one is then the chart's, and its value can differ.

**What to do:** Write it as a request of its own, outside the other one, with its symbol and timeframe.

## The conversion itself

### PF-W5001

```text
strategy(use_bar_magnifier=...) is not a literal bool: the generated strategy does not declare the bar magnifier, so a host runs it without one.
```

Write use\_bar\_magnifier as a literal true or false; any other expression is ignored, so the strategy declares no bar magnifier and the host runs without one.

**What to do:** Write use\_bar\_magnifier = true or false.

### PF-W5002

```text
input key '<key>' is shared by the inputs at <spots> and <spots2>: PineForge sets an input override by its title, else by the name of the declaration holding it, so one override sets all of them.
```

Several inputs share one override key (their title, else their declaration's name), so one override sets all of them; give each input its own title.

**What to do:** Give each input its own title to override them apart.

### PF-W5003

```text
array.slice returns a copy in PineForge; TradingView slices share source elements, so writes through either array can diverge.
```

array.slice returns an independent copy in PineForge, while TradingView's slice shares elements, so avoid mutating a slice or its source while both are used.

**What to do:** Avoid mutating a slice or its source while the slice is used.

### PF-W5004

```text
A <kind> is stored as a 32-bit int in PineForge; this value can exceed int32, where TradingView's int is 64-bit, and is truncated (or read as na) there.
```

This collection element is stored as a 32-bit int, so a value beyond int32 is truncated or read as na, unlike TradingView's 64-bit int; declare the values float.

**What to do:** Declare the values float to keep every digit.

### PF-W5005

```text
An <kind> is stored as a 32-bit int in PineForge; this value can exceed int32, where TradingView's int is 64-bit, and is truncated (or read as na) there.
```

This collection element is stored as a 32-bit int, so a value beyond int32 is truncated or read as na, unlike TradingView's 64-bit int; declare the values float.

**What to do:** Declare the values float to keep every digit.

### PF-W5006

```text
na() of a string reads the empty string as na: PineForge stores a string na as "", so an authored empty string is na here, while TradingView tells the two apart.
```

na() of a string treats the empty string as na because PineForge stores a string na as an empty string, so an authored empty string reads as na.

### PF-W5007

```text
str.repeat is missing its count argument; PineForge emits an empty string for this invalid TradingView call.
```

str.repeat was called without its count argument, which TradingView rejects; PineForge emits an empty string instead.

### PF-W5008

```text
str.repeat count can be na: PineForge returns an empty string for that value, while TradingView returns na string. The engine has no nullable string value.
```

str.repeat's count can be na; PineForge then returns an empty string where TradingView returns na, so check na(count) first if the result drives logic.

**What to do:** Check na(count) before calling str.repeat when the result affects strategy logic.

### PF-W5009

```text
session.<member> inside request.security keeps the time-of-day predicate at the security bar's open time, which can differ from TradingView: <opens>a D/W/M bar, <daily> on TradingView, reads its open's time of day. The chart's own session flags read the engine's session facts.
```

A session flag inside request.security is tested at the security bar's open time, which can differ from TradingView, notably for D/W/M bars.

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

History indexing of an array or map reads the current element, as PineForge keeps no per-bar collection history, so results can differ from TradingView.
