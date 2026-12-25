<!-- Made by scripts/gen_diagnostics_catalog.py from pineforge_codegen/diagnostics_catalog.json.
Don't edit this page by hand. -->

# Why a script is refused

PineForge refuses a script that it can't convert faithfully, and names the line. Every
refusal has a code, such as PF-E1009. Look for the code on this page, or for a few words
of the message.

The block under a code is the message; `<...>` stands for a name, a type or a number from
your script. Below it you read what it means and, where there is a way around it, what to do.

Nothing here helps? [Write to us](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/new/choose)
with the smallest script that shows it. Messages that don't stop a script have their own
page, [Warnings and notes](warnings.md).

- [Reading the script](#reading-the-script): 50
- [What PineForge does not support](#what-pineforge-does-not-support): 59
- [Names and types](#names-and-types): 95
- [Other symbols and timeframes](#other-symbols-and-timeframes): 123
- [Imported libraries](#imported-libraries): 36
- [Earlier values of arrays and maps](#earlier-values-of-arrays-and-maps): 63
- [Indicators](#indicators): 4
- [The conversion itself](#the-conversion-itself): 100
- [Codes of earlier versions](#codes-of-earlier-versions): 117

## Reading the script

### PF-E0001

```text
Block nesting depth exceeds <max_nesting_depth> levels.
```

Indented blocks (if, for, while, functions) are nested deeper than PineForge allows; flatten the structure.

### PF-E0002

```text
Invalid color literal: expected hex digits after '#'
```

A '\#' starts a color literal but no hex digits follow it; write the color as \#RRGGBB or \#RRGGBBAA.

**What to do:** Color literals must be \#RRGGBB or \#RRGGBBAA

### PF-E0003

```text
Delimiter nesting depth exceeds <max_nesting_depth> levels.
```

Parentheses or square brackets are nested deeper than PineForge allows; split the expression into simpler steps.

### PF-E0004

```text
Unexpected character: '<ch>'
```

The script contains a character that is not valid Pine syntax outside a string; remove or replace it.

### PF-E0005

```text
Malformed scientific notation: expected digits after exponent
```

A number in scientific notation has an exponent marker (e or E) with no digits after it; add the exponent digits or drop the marker.

**What to do:** Example: 1.5e-3 or 2E10

### PF-E0006

```text
Unterminated string literal: the line ends before its closing quote and the next line is not indented as a wrapped line.
```

A string is not closed on its line and the next line is not an indented continuation; close the quote or use a triple-quoted string.

**What to do:** Close the string on its line, indent the line it wraps onto, or use a multiline string ("""...""").

### PF-E0007

```text
Unterminated multiline string literal: no closing <delimiter> before the end of the script.
```

A triple-quoted string never reaches its closing delimiter before the script ends; add the closing triple quote or escape an early quote.

**What to do:** A multiline string ends at the next """ (or ''' for one opened with '''); escape a quote that would end it early.

### PF-E0008

```text
Source size exceeds <max_source_chars> characters.
```

The script is larger than the maximum source size PineForge accepts; shorten it.

### PF-E0009

```text
AST nesting depth exceeds <max_nesting_depth> nodes.
```

An expression or operator chain is so long that its syntax tree is deeper than PineForge allows; break it into several statements.

### PF-E0010

```text
Transpilation time exceeds <max_transpile_seconds> seconds.
```

Transpiling the script ran past the time limit; simplify it, for example by reducing very large or deeply nested code.

### PF-E0011

```text
Expected <expected_token>, got <token_type>('<token>'). <msg>
```

The parser required one specific token here and found another; fix the syntax at the reported position.

### PF-E0012

```text
Nesting depth exceeds <max_nesting_depth> levels.
```

Blocks, else-if chains, prefix operators or nested expressions go deeper than PineForge's nesting limit; flatten the code.

### PF-E0013

```text
Unexpected token <token_type>('<token>') after statement; expected a line break or comma
```

Two expressions sit on one line with nothing between them; separate statements with a line break or a comma.

### PF-E0014

```text
'export' declarations belong to Pine libraries; PineForge transpiles strategies only
```

export marks a Pine library declaration, but PineForge transpiles strategies only; remove export or write a strategy.

### PF-E0015

```text
Expected LPAREN, got <token_type>('<token>').
```

A '(' is missing where a call, a declaration's argument list or a function definition requires one.

### PF-E0016

```text
Expected RPAREN, got <token_type>('<token>').
```

A ')' is missing or misplaced: a call, parameter list or parenthesized expression is not closed properly.

### PF-E0017

```text
'export' must precede a function, method, type, enum or const declaration
```

In a library, export must be followed by a function, method, type, enum or const declaration; nothing else can be exported.

### PF-E0018

```text
Expected IMPORT, got <token_type>('<token>').
```

The parser expected the import keyword to start an import statement but found another token; check the line's spelling.

### PF-E0019

```text
Expected IDENT, got <token_type>('<token>').
```

A name was expected here (a variable, function, parameter, field, type or loop variable) but another token was found.

### PF-E0020

```text
Expected EQUALS, got <token_type>('<token>').
```

An '=' was expected after the declared name (variable, tuple or for-loop start); add it or fix the declaration.

### PF-E0021

```text
Expected LBRACKET, got <token_type>('<token>').
```

A tuple declaration must start with '\[' as in \[a, b\] = f(); the opening bracket is missing or misplaced.

### PF-E0022

```text
Expected RBRACKET, got <token_type>('<token>').
```

A '\]' is missing: a tuple declaration, for-in destructuring, array literal or index expression is not closed.

### PF-E0023

```text
Expected FAT_ARROW, got <token_type>('<token>').
```

A function or method definition, or a switch case, needs '=\>' here; it is missing or misplaced.

### PF-E0024

```text
Expected IF, got <token_type>('<token>').
```

The parser expected the if keyword at the start of an if statement but found another token.

### PF-E0025

```text
Expected NEWLINE, got <token_type>('<token>').
```

An if, else, for, while or switch header must end its line before its indented body; other tokens follow it on the same line.

### PF-E0026

```text
Expected INDENT, got <token_type>('<token>').
```

An indented block was expected after the header or definition, but the next line is not indented further; indent the block's statements.

### PF-E0027

```text
Expected DEDENT, got <token_type>('<token>').
```

The parser expected an indented block to end but found other tokens; check the indentation of the block's lines.

### PF-E0028

```text
Expected FOR, got <token_type>('<token>').
```

The parser expected the for keyword at the start of a for loop but found another token.

### PF-E0029

```text
Expected IN, got <token_type>('<token>').
```

A for-in loop with destructured variables is missing the in keyword after them.

### PF-E0030

```text
Expected TO, got <token_type>('<token>').
```

A counted for loop is missing the to keyword between its start and end values, as in for i = 0 to n.

### PF-E0031

```text
Expected WHILE, got <token_type>('<token>').
```

The parser expected the while keyword at the start of a while loop but found another token.

### PF-E0032

```text
Expected SWITCH, got <token_type>('<token>').
```

The parser expected the switch keyword at the start of a switch but found another token.

### PF-E0033

```text
Expected COLON, got <token_type>('<token>'). Expected ':' in ternary
```

A ternary condition ? value must be followed by ':' and an else value; add the colon or complete the expression.

### PF-E0034

```text
Expected IDENT, got <token_type>('<token>'). Expected member name
```

A '.' must be followed by a member name (a field or method); the token after the dot is not a name.

### PF-E0035

```text
duplicate keyword argument '<key_tok>'
```

A call binds the same keyword argument twice; keep only one binding.

**What to do:** Remove one '\<key\_tok\>=' binding; a keyword argument may be specified only once.

### PF-E0036

```text
Numeric literal exceeds the generated C++ range.
```

A numeric literal is too large to be written in the generated C++ code; use a smaller number.

### PF-E0037

```text
Unexpected token <token_type>('<token>')
```

The parser found a token that cannot start or continue an expression here; look for a stray or misplaced token.

### PF-E0038

```text
Line continuation outside parentheses or brackets requires space indentation that is not a multiple of four.
```

A trailing operator needs a continued logical line; use a nonmultiple of four spaces or enclose the expression in parentheses.

### PF-E0039

```text
A block must begin exactly one indentation level deeper than its header.
```

The first line of a block skips an indentation level; use four spaces or one tab beyond the enclosing block.

### PF-E0040

```text
A statement cannot end with a trailing comma.
```

A comma separates ordinary statements on the same physical line; it cannot continue the statement onto the next line.

### PF-E0041

```text
A function call cannot end with a trailing comma.
```

A comma in a function call must be followed by another argument before the closing parenthesis.

### PF-E0042

```text
Indentation cannot contain spaces followed by a tab.
```

Structural indentation cannot contain a tab after spaces; indent a block with spaces only or tabs only.

### PF-E0043

```text
Syntax error at input '<value>'
```

A Pine v6 color literal must contain six or eight hexadecimal digits after the hash sign; use \#RRGGBB or \#RRGGBBAA.

### PF-E0044

```text
no viable alternative at character '<ch>'
```

This character cannot begin a Pine v6 number or identifier; use ASCII digits and letters for source tokens.

### PF-E0045

```text
Mismatched input '=>' expecting set 'a case expression'.
```

A switch default arm appears before a case expression; place the default arm after the case arms.

### PF-E0046

```text
String literal text is not valid Unicode.
```

A string literal contains a surrogate code point that cannot be encoded as UTF-8; replace it with valid Unicode text.

### PF-E0047

```text
Too many copies of functions: this call of '<name>' needs number <copies>, and their C++ exceeds <max_function_copies_chars> characters.
```

A function that keeps values between its calls needs one copy for each path of calls that leads to it, and helpers that call the next one twice double them at each step; call the helper once and reuse its result.

### PF-E0048

```text
Function '<name>' makes the script grow to <expanded> copied parts; the limit is <expansion_limit>.
```

A function that keeps values from bar to bar is written once for each way a call reaches it, so calls of calls multiply. Call it once and keep the result in a variable, or raise the expansion\_limit option.

**What to do:** Call it once and keep the result in a variable, or raise expansion\_limit.

### PF-E0049

```text
The value read here makes the script grow to <expanded> copied parts; the limit is <expansion_limit>.
```

A length or an argument of a request holds the value of a name once for each read of it, so values built from each other multiply. Read each step once, or raise the expansion\_limit option.

**What to do:** Let each step of the value read the step before it only once, or raise expansion\_limit.

### PF-E0050

```text
"<name>" is not a valid type keyword.
```

The word between the brackets of array\<...\> must be a type of Pine, such as float or string, or a type or an enum that the script declares. TradingView refuses any other word (CE10149). Check the spelling, or declare the type.

## What PineForge does not support

### PF-E1002

```text
<context>: the value type of a map must be a type of Pine or of the script, and not another collection.
```

The values of a map have one type: float, int, bool, string, color, a drawing type, chart.point, an enum or an object type of the script. An array, a matrix or another map is no such type; put the collection into a field of an object.

### PF-E1004

```text
matrix<<element_type>>: nested collection element types not supported in v1.
```

A matrix cannot hold another collection as its element type in PineForge; use float, int, bool, string, color or a user-defined type.

### PF-E1006

```text
input.color(...) defval must be a color constant (color.red, ...), a color literal (#rrggbb), or a color.new(...) / color.rgb(...) builder. Arbitrary expressions are not supported: the engine has no color helper, so codegen routes input.color through the int getter — any non-color defval would silently store a numeric value with no color encoding.
```

The default of input.color must be a color constant, a \#rrggbb literal or a color.new or color.rgb call; other expressions are refused.

**What to do:** Replace the defval with color.\<name\> or color.new(...).

### PF-E1008

```text
input.source(...) defval must be a native chart series (open, high, low, close, volume, hl2, hlc3, ohlc4, hlcc4). User series, computed expressions, and indicator outputs are not supported: input.source is restricted to native OHLCV series.
```

The default of input.source must be a native chart series (open, high, low, close, volume, hl2, hlc3, ohlc4, hlcc4); computed series are refused.

**What to do:** Use one of: close, open, high, low, hl2, hlc3, ohlc4.

### PF-E1009

```text
<kind>() declarations are not supported; PineForge runs strategies only.
```

PineForge runs strategies only, so a script declared with indicator() or library() is refused; declare it with strategy() and add orders.

**What to do:** Replace the declaration with strategy(...) and add explicit entry/exit calls.

### PF-E1010

```text
Tuple reassignment [..] <op> is not Pine syntax: TradingView declares a tuple with '=' and has no tuple reassignment.
```

Pine has no tuple reassignment: declare a tuple once with '=' and reassign each variable on its own line.

**What to do:** Declare new names with \[a, b\] = f(), then reassign each variable on its own line.

### PF-E1011

```text
A tuple literal [..] cannot be a variable's value: TradingView rejects it here (Syntax error at input '[', CE10156). A tuple is only a function's or an if/switch arm's value or a request.security expression.
```

A tuple literal such as \[a, b\] cannot be assigned to a variable; return it from a function or if/switch arm and destructure the result.

**What to do:** Declare each variable on its own line (a = x, b = y), or return the tuple from a function: f() =\> \[x, y\], then \[a, b\] = f().

### PF-E1012

```text
A ternary cannot return a tuple: TradingView rejects [a, b] = c ? [..] : [..] ("Ternary operations cannot return tuples").
```

A ternary cannot produce a tuple (TradingView rejects it too); choose between tuples with an if or switch instead.

**What to do:** Select the tuple with an if or switch: \[a, b\] = if c, each arm ending in its tuple.

### PF-E1013

```text
ta.stoch(...) returns a single series in PineForge; tuple destructuring is not supported.
```

ta.stoch returns one series in PineForge, so destructuring it into a tuple is refused; assign it to a single variable.

**What to do:** Use k = ta.stoch(...) and compute smoothing separately if needed.

### PF-E1014

```text
History references on UDT drawing fields are not supported in PineForge.
```

A history index on a drawing field of a user-defined type would silently read the current field, so it is refused; copy the field to a variable first.

**What to do:** \<var\_name\>.\<object\_member\>\[...\] would be read as the current-bar field, not prior-bar history. Copy the field to a bare drawing variable first, or remove the history reference.

### PF-E1016

```text
x[k].<member>(): TradingView refuses a method call straight after the history-referencing operator (CE10010; CE10011 after an array's or a matrix's history).
```

TradingView rejects a method call written straight after a history index, x\[k\].method(); put the history reference in parentheses.

**What to do:** Call the method on the history reference in parentheses: (x\[k\]).\<member\>().

### PF-E1017

```text
x[k].<member>(): TradingView refuses a method call straight after the history-referencing operator (CE10010; CE10011 after an array's or a matrix's history).
```

TradingView rejects a method call written straight after a history index, x\[k\].method(); put the history reference in parentheses.

**What to do:** Call the method on the history reference in parentheses: (\<object\_name\>\[\<index\>\]).\<member\>().

### PF-E1018

```text
<object_name>[<index>].<member>(): TradingView refuses a method call straight after the history-referencing operator (CE10010; CE10011 after an array's or a matrix's history).
```

TradingView rejects a method call written straight after a history index, x\[k\].method(); put the history reference in parentheses.

**What to do:** Call the method on the history reference in parentheses: (x\[k\]).\<member\>().

### PF-E1019

```text
<object_name>[<index>].<member>(): TradingView refuses a method call straight after the history-referencing operator (CE10010; CE10011 after an array's or a matrix's history).
```

TradingView rejects a method call written straight after a history index, x\[k\].method(); put the history reference in parentheses.

**What to do:** Call the method on the history reference in parentheses: (\<object\_name\>\[\<index\>\]).\<member\>().

### PF-E1020

```text
x[k].<member>: TradingView refuses a field read straight after the history-referencing operator (CE10011: "User variable identifiers should not contain '.'").
```

TradingView rejects a field read written straight after a history index, x\[k\].field; put the history reference in parentheses.

**What to do:** Read the field of the history reference in parentheses: (x\[k\]).\<member\>.

### PF-E1021

```text
x[k].<member>: TradingView refuses a field read straight after the history-referencing operator (CE10011: "User variable identifiers should not contain '.'").
```

TradingView rejects a field read written straight after a history index, x\[k\].field; put the history reference in parentheses.

**What to do:** Read the field of the history reference in parentheses: (\<object\_name\>\[\<index\>\]).\<member\>.

### PF-E1022

```text
<object_name>[<index>].<member>: TradingView refuses a field read straight after the history-referencing operator (CE10011: "User variable identifiers should not contain '.'").
```

TradingView rejects a field read written straight after a history index, x\[k\].field; put the history reference in parentheses.

**What to do:** Read the field of the history reference in parentheses: (x\[k\]).\<member\>.

### PF-E1023

```text
<object_name>[<index>].<member>: TradingView refuses a field read straight after the history-referencing operator (CE10011: "User variable identifiers should not contain '.'").
```

TradingView rejects a field read written straight after a history index, x\[k\].field; put the history reference in parentheses.

**What to do:** Read the field of the history reference in parentheses: (\<object\_name\>\[\<index\>\]).\<member\>.

### PF-E1024

```text
footprint.<footprint>(...) is not supported.
```

PineForge reads only the delta of a footprint value; every other footprint member is refused.

**What to do:** PineForge reads a footprint's delta() only: the fp\_delta\_\<ticks\>\_\<va\> column of the feed a requests manifest pins for the symbol requested.

### PF-E1034

```text
ticker.heikinashi(...) is supported only for the chart's own symbol.
```

ticker.heikinashi is accepted only for the chart's own symbol (syminfo.tickerid); another symbol's Heikin-Ashi candles cannot be loaded.

**What to do:** Pass syminfo.tickerid: PineForge applies the Heikin-Ashi candle transform to the chart symbol inside request.security, but cannot load an alternate symbol's HA candles.

### PF-E1037

```text
<full>: footprint.* (bid/ask volume rows) is not supported in PineForge batch backtests; it requires tick-level data the engine does not consume.
```

footprint.\* calls need tick-level bid/ask volume rows, which a PineForge batch backtest does not load.

**What to do:** Remove the call or replace it with native OHLCV-based logic.

### PF-E1038

```text
<full>: volume_row.* is not supported in PineForge batch backtests; same reason as footprint.*.
```

volume\_row.\* calls need tick-level volume rows, which a PineForge batch backtest does not load.

**What to do:** Remove the call or replace it with native OHLCV-based logic.

### PF-E1039

```text
library() declarations are not supported; PineForge runs strategies only.
```

PineForge runs strategies only, so a library() declaration is refused; use strategy() and paste any library code into the script.

**What to do:** Use strategy(...) and inline or pre-expand library code before uploading.

### PF-E1040

```text
Bare barssince(...) is broken in PineForge codegen.
```

The bare barssince(...) form does not work in PineForge; call ta.barssince(...) instead.

**What to do:** Use ta.barssince(...) instead.

### PF-E1041

```text
ta.sum is not a PineScript v6 function.
```

ta.sum does not exist in Pine v6; use math.sum(source, length) for a rolling sum.

**What to do:** Use math.sum(...) instead.

### PF-E1042

```text
ta.<name> is a PineScript v6 variable, not a function.
```

This ta.\* name is a built-in variable, not a function, so write it without parentheses.

**What to do:** Use ta.\<name\> without parentheses.

### PF-E1043

```text
<full>(...) is not implemented in PineForge runtime.
```

This strategy.closedtrades or strategy.opentrades accessor is not available in PineForge; use one of the supported trade accessors.

### PF-E1044

```text
<full>(...) is not implemented in PineForge runtime.
```

Open trades have no exit data in Pine v6: this accessor exists only on strategy.closedtrades, so it cannot be read from strategy.opentrades.

**What to do:** \<hint\>

### PF-E1045

```text
strategy.<name>(...) is not implemented in PineForge runtime.
```

This strategy.\* function is not implemented in PineForge; check the spelling or use a supported strategy function.

### PF-E1047

```text
<full>(...) is not supported. Only request.security(...) and request.security_lower_tf(...) are available in PineForge.
```

Only request.security and request.security\_lower\_tf are supported; other request.\* calls need data feeds PineForge does not provide.

**What to do:** External request feeds and other request.\* variants are intentionally unavailable.

### PF-E1048

```text
ta.<name>(...) is not implemented in PineForge runtime.
```

PineForge has no implementation of this ta.\* function, so the call is refused instead of compiling to a silent stub.

### PF-E1049

```text
math.<name>(...) is not implemented in PineForge runtime.
```

PineForge has no implementation of this math.\* function, so the call is refused instead of compiling to a silent stub.

### PF-E1050

```text
str.<name>(...) is not implemented in PineForge runtime.
```

PineForge has no implementation of this str.\* function, so the call is refused instead of compiling to a silent stub.

### PF-E1051

```text
input.<name>(...) is not implemented in PineForge runtime.
```

PineForge has no implementation of this input.\* function, so the call is refused; use one of the supported input functions.

### PF-E1052

```text
timeframe.<name>(...) is not implemented in PineForge runtime.
```

PineForge implements only timeframe.change and timeframe.in\_seconds; any other timeframe.\* function is refused.

### PF-E1053

```text
color.<name>(...) is not implemented in PineForge runtime.
```

PineForge implements only color.new, color.rgb and color.r/g/b/t; any other color.\* function is refused.

### PF-E1054

```text
runtime.<name>(...) is not implemented in PineForge runtime.
```

PineForge implements only runtime.error; any other runtime.\* function is refused.

### PF-E1055

```text
log.<name>(...) is not implemented in PineForge runtime.
```

PineForge implements only log.info, log.warning and log.error; any other log.\* function is refused.

### PF-E1056

```text
array.<name>(...) is not implemented in PineForge runtime.
```

PineForge has no implementation of this array.\* function, so the call is refused instead of compiling to a silent stub.

### PF-E1057

```text
map.<name>(...) is not implemented in PineForge runtime.
```

PineForge has no implementation of this map.\* function, so the call is refused instead of compiling to a silent stub.

### PF-E1059

```text
The value type of a map must be a type of Pine or of the script, and not another collection.
```

The value type of map.new can be float, int, bool, string, color, a drawing type, chart.point, an enum or an object type of the script. An array, a matrix or another map is no such type; put the collection into a field of an object.

### PF-E1060

```text
matrix<<t>>: nested collection element types not supported in v1.
```

A matrix cannot hold another collection as its element type in PineForge; use float, int, bool, string, color or a user-defined type.

### PF-E1062

```text
matrix<<t>>: the element type must be a type of Pine or of the script.
```

The elements of a matrix have one type: float, int, bool, string, color, a drawing type, chart.point, an enum or an object type of the script. The name between the angle brackets is none of these.

**What to do:** Check how the type is spelled, or declare it with \`type\`.

### PF-E1063

```text
matrix.<name>(...) is not implemented in PineForge runtime.
```

PineForge has no implementation of this matrix.\* function, so the call is refused instead of compiling to a silent stub.

### PF-E1064

```text
<ns>.<name>(...) is not implemented in PineForge runtime.
```

PineForge implements only part of the line, box, label and linefill functions; this one is not implemented, so the call is refused.

### PF-E1065

```text
chart.point.<name>(...) is not implemented in PineForge runtime.
```

PineForge implements only chart.point.new, now, from\_index, from\_time and copy; any other chart.point.\* function is refused.

### PF-E1066

```text
'export' is a Pine library keyword; PineForge runs strategies only and does not support exported functions/types.
```

'export' marks library code; PineForge runs strategies only, so remove the keyword and inline any library code into the strategy.

**What to do:** Remove the 'export' keyword (and inline any library code into the strategy script).

### PF-E1073

```text
<object_name>.<member>: footprint.* (bid/ask volume rows) is not supported in PineForge batch backtests; it requires tick-level data the engine does not consume.
```

Members of the footprint.\* namespace need tick-level bid/ask volume rows, which a PineForge batch backtest does not load.

### PF-E1074

```text
<object_name>.<member>: volume_row.* is not supported in PineForge batch backtests; same reason as footprint.*.
```

Members of the volume\_row.\* namespace need tick-level volume rows, which a PineForge batch backtest does not load.

### PF-E1075

```text
<object_name>.<member>: dividends.* is not available in PineForge — fundamental dividend data is not loaded.
```

dividends.\* fields read fundamental dividend data, which PineForge does not load outside a recorded request.

### PF-E1076

```text
<object_name>.<member>: earnings.* is not available in PineForge — fundamental earnings data is not loaded.
```

earnings.\* fields read fundamental earnings data, which PineForge does not load outside a recorded request.

### PF-E1081

```text
syminfo.<member> is not implemented in PineForge runtime.
```

PineForge does not implement this syminfo.\* member, so reading it is refused.

### PF-E1084

```text
request.security gaps must be barmerge.gaps_on or barmerge.gaps_off.
```

The gaps argument of request.security must be written literally as barmerge.gaps\_on or barmerge.gaps\_off, the only forms PineForge reads.

**What to do:** Codegen only recognizes the barmerge.gaps\_\* literal; other values are silently treated as gaps\_off.

### PF-E1085

```text
request.security lookahead must be barmerge.lookahead_on or barmerge.lookahead_off.
```

request.security accepts barmerge.lookahead\_on or barmerge.lookahead\_off directly or through immutable simple or input-selected values fixed before the first bar; series-dependent or mutable selections are unsupported.

**What to do:** Use barmerge.lookahead\_\* constants selected by values fixed before the first bar.

### PF-E1088

```text
<name> <message> (TradingView: <spelled>).
```

The call has an argument that TradingView's function does not have, lacks one that it needs, or gives one a value that TradingView does not take, such as a number outside its range.

**What to do:** Go by the brackets at the end of the message: they show TradingView's list of arguments, or its own words.

### PF-E1089

```text
ta.<name> <message> (TradingView: <signature>).
```

A ta.\* call whose arguments match none of TradingView's signatures (unknown or repeated parameter, too many or missing arguments) is refused.

**What to do:** Use the parameters of TradingView's signature.

### PF-E1098

```text
Invalid value of the 'timeframe' argument ('<timeframe>') in the '<function>' function.
```

TradingView stops the run with this message when a request's timeframe is no timeframe, so a text written in the script is refused. "4H" is none: four hours are "240".

**What to do:** Write a whole number of minutes, 1 or more ("240" for four hours), or S, D, W or M, alone or after such a number.

### PF-E1099

```text
Cannot parse resolution '<timeframe>'. - Invalid format
```

TradingView stops the run with this message at time() and timeframe.change(), and PineForge also at time\_close(). A text written where every run makes the call is refused.

**What to do:** Write a whole number of minutes, 1 or more ("240" for four hours), or S, D, W or M, alone or after such a number.

### PF-E1100

```text
Invalid value of the 'period' argument ('<timeframe>') in the 'timeframe.in_seconds()' function.
```

TradingView stops the run with this message at timeframe.in\_seconds(). A text written where every run makes the call is refused. "4H" is no timeframe: four hours are "240".

**What to do:** Write a whole number of minutes, 1 or more ("240" for four hours), or S, D, W or M, alone or after such a number.

## Names and types

### PF-E2002

```text
PineForge supports PineScript v6 only (found //@version=<version>).
```

The script declares a Pine version other than 6, which PineForge does not support; migrate it to v6 using TradingView's editor.

**What to do:** Migrate the script to //@version=6 using TradingView's editor.

### PF-E2004

```text
Tuple-return helper wrapper '<wrapper_name>' calls later-defined helper '<callee_name>'; forward tuple-wrapper calls are not supported yet. Move '<callee_name>' above '<wrapper_name>' before passing the wrapper to request.security().
```

A function that returns another function's tuple must come after it; define the called helper above the wrapper before passing the wrapper to request.security.

### PF-E2014

```text
Callable TA ownership propagation did not converge; recursive stateful call paths are unsupported.
```

PineForge could not work out which functions own the ta.\* state because stateful functions call each other recursively; remove the recursion.

### PF-E2016

```text
Cannot infer the per-callsite primitive type of history parameter '<param>' in callable '<name>' variant cs<cs_idx>; declare its type explicitly.
```

A function reads history of a parameter whose type PineForge cannot infer at this call; declare the parameter type explicitly.

### PF-E2020

```text
Undefined variable: '<name>'
```

The script assigns a new value (:=) to a name that was never declared; declare the variable first.

### PF-E2021

```text
PineScript has no ta.sum; use math.sum(source, length) for rolling sum
```

ta.sum does not exist in Pine v6; use math.sum(source, length) for a rolling sum.

### PF-E2022

```text
<name>.copy(...) expects exactly one object argument
```

The functional copy form Type.copy(obj) needs exactly one object argument and no named arguments.

### PF-E2023

```text
<receiver_spec_name>.copy() expects no arguments
```

obj.copy() on a user-defined type takes no arguments; call it with empty parentheses.

### PF-E2024

```text
<key>: argument '<name>' passed both positionally and by keyword
```

A call gives the same parameter both by position and by keyword; pass it only once.

### PF-E2025

```text
<key>: missing required argument '<name>'
```

A call omits a parameter that has no default value; pass an argument for it.

### PF-E2026

```text
<key>: too many positional arguments (expected <names_count>, got <args_count>)
```

A call passes more positional arguments than the function or method has parameters; remove the extra arguments.

### PF-E2027

```text
<key>: unknown keyword argument '<name>'
```

A call uses a keyword argument name that the function or method does not declare; check the parameter spelling.

### PF-E2030

```text
User function '<owner>' is called with incompatible map parameter types; PineForge cannot emit multiple map specializations for one untyped function.
```

The function reads an earlier value of a parameter without a type, such as x\[1\]. One call gives it a map and another a value of another kind, and PineForge can't keep both in one function. Write a function for each kind.

### PF-E2032

```text
<receiver>.<member>[...]: TradingView refuses the history-referencing operator on fields of user-defined types (CE10290).
```

TradingView refuses the \[\] history operator on a field of a user-defined type; read the field of the object's history instead, as (obj\[1\]).field.

**What to do:** Read the field of the object's history: (\<receiver\>\[1\]).\<member\>.

### PF-E2033

```text
request.security tuple-return helpers support two or more int, float, bool, string or color elements; inferred <tuple_size> element(s) [<inferred_types>]
```

A function called inside request.security that gives a tuple has to give two or more int, float, bool, string or color values. PineForge read another shape here: a single value, or one of another type, such as an object or a drawing.

**What to do:** For a single value leave the square brackets out. For an object ask for its fields.

### PF-E2034

```text
request.security_lower_tf has unknown parameter(s): <unknown>. Supported parameters: <param_names>
```

request.security\_lower\_tf was called with keyword arguments it does not accept; use only the supported parameters listed.

### PF-E2037

```text
request.security_lower_tf cannot collect values of the type '<element_label>'. It collects int, float, bool, string and color values.
```

request.security\_lower\_tf collects int, float, bool, string and color values per intrabar; an object or a drawing cannot be collected.

### PF-E2038

```text
Enum '<ename>' must be declared above this input.enum() call (or the name is misspelled).
```

input.enum() names an enum that is not declared above the call (or is misspelled); declare the enum first or fix the name.

### PF-E2039

```text
Cannot materialize callable state for unknown function '<func_name>'.
```

Internal error: PineForge could not find a user function or method whose indicator state it needed to copy; this is a transpiler bug to report.

### PF-E2040

```text
Import is not supported: '<import_path>'
```

The script imports a library PineForge cannot inline, usually because its source was not supplied or pinned, or it is not open source.

**What to do:** Libraries are supported only when the library source is supplied: remove the import, or paste the library code into the script.

### PF-E2041

```text
Import is not supported: '<import_path>': <reason>
```

The script imports a library PineForge cannot inline, usually because its source was not supplied or pinned, or it is not open source.

**What to do:** Libraries are supported only when the library source is supplied: remove the import, or paste the library code into the script.

### PF-E2042

```text
Invalid bool declaration: a bool cannot be na in Pine v6.
```

Pine v6 bool values cannot be na; an explicit bool declaration needs a bool initializer.

### PF-E2043

```text
Invalid ternary operator ?: a bool cannot be na in Pine v6.
```

Pine v6 refuses a ternary with a bool arm and a bare na arm because a bool cannot be na.

### PF-E2044

```text
Invalid bool value: a bool cannot be na in Pine v6.
```

A bool is true or false. A value assigned to a bool, the value or default of a bool parameter, the default of a bool field or of input.bool, the first value of array.new\<bool\>() and a value put into a bool map cannot be na. A function that gives only na cannot be the condition of ?:.

### PF-E2045

```text
An int declaration cannot initialize '<name>' with a float literal.
```

An explicitly typed int variable is initialized directly from a float literal; use an integer literal or an explicit conversion.

### PF-E2046

```text
An if condition must have bool type; found <condition_type>.
```

An if statement or expression has an int or float condition; supply a bool expression such as a comparison or an explicit bool conversion.

### PF-E2047

```text
Cannot call '<callee_name>' with a string argument: its source must be a numeric, bool or color series.
```

nz and fixnan replace na in a numeric, bool or color series; Pine v6 refuses a string source. Convert the value or test it with an explicit comparison.

### PF-E2048

```text
The not operator requires a bool operand; found <operand_type>.
```

The not operator was applied to a proven int or float expression; compare the expression or convert it to bool first.

### PF-E2049

```text
Cannot compare a bool value with a numeric value using <op>.
```

Equality and inequality require compatible proven scalar types; Pine does not compare bool values with int or float values.

### PF-E2050

```text
Cannot compare a value to "na" directly. Use the "na()" function instead.
```

Pine requires na(value) for missing-value checks; direct equality or inequality with the na literal is refused.

### PF-E2051

```text
"not" cannot be used as a variable or function name.
```

A consecutive not expression is parsed by TradingView as an attempt to use the keyword as a name.

### PF-E2052

```text
Cannot order string values with <op>.
```

Pine supports equality and inequality for strings but does not order strings with relational operators.

### PF-E2053

```text
Global variable '<name>' is read before its declaration in a function.
```

A function reads a script variable declared below its definition; declare the variable above the function.

### PF-E2054

```text
Block-local variable '<name>' is read outside its block.
```

A variable declared in a script block is read after that block has ended; keep the read inside its scope or declare an outer variable.

### PF-E2055

```text
Function '<name>' has more than one definition with the same required parameters.
```

Overloads must differ in the number, types or qualifiers of their required parameters. Parameter names and parameters with defaults do not distinguish them.

### PF-E2056

```text
Function '<callee_name>' cannot call itself.
```

A function with no overloads calls itself directly, which Pine refuses even when a conditional would terminate the recursion.

### PF-E2057

```text
Function '<name>' cannot be defined inside a function.
```

A function definition is nested inside another function; move it to the script's global scope.

### PF-E2058

```text
Function '<name>' cannot be defined inside a local block.
```

A function definition is inside a script's conditional or loop block; move it to the global scope.

### PF-E2059

```text
Function parameter '<name>' cannot be reassigned.
```

A function reassigns one of its parameters with :=; assign the parameter to a local variable and update that local instead.

### PF-E2060

```text
Method '<member>' is called before its definition.
```

A script calls a method on a known receiver before declaring that method; put the method definition above the call.

### PF-E2061

```text
Value with NA type cannot be assigned to a variable that was defined without type keyword.
```

A variable that starts as na needs a type in front of its name, such as float, int or string. It is the same when an if or a switch gives it nothing but na, or when a function gives na at its place among several values.

### PF-E2062

```text
The condition of the "while" statement must evaluate to a "bool" value.
```

A proven numeric expression is used as a while condition; Pine v6 requires the condition to evaluate to bool.

### PF-E2063

```text
Return type of one of the "if" or "switch" blocks is not compatible with return type of other block(s) (<first_type>, <certain_type>).
```

The blocks of an if or a switch end in values that have no type in common, such as a bool and a float. Let every block give a value of one type; an int beside a float is fine.

### PF-E2064

```text
"<name>" cannot be used as a variable or function name.
```

A user-defined method is named text, a word that Pine keeps for itself; give the method another name. The names of the other built-in namespaces may name a method.

### PF-E2065

```text
Invalid object name: <name>. Namespaces of built-ins cannot be used.
```

An object of the script's own type has the name of a built-in namespace that the script uses as well, by a call or by reading one of its constants or variables; rename the object.

### PF-E2066

```text
Operator '<op>' cannot combine <left> and <right>.
```

Pine v6 requires an operator to receive compatible proven operand types; use operands with a type that the operator accepts.

### PF-E2067

```text
Cannot store a value of the 'na' type in <kind><bool>.
```

Pine v6 bool arrays and matrices cannot store bare na; use a concrete bool value or a nullable element type.

### PF-E2068

```text
A bool result cannot be na in an if or switch expression in Pine v6.
```

Pine v6 requires every if and switch branch that yields a bool to yield a bool value; a bare na branch is not allowed.

### PF-E2069

```text
Cannot call '<udt_name>.new' with a bare na value for bool field '<field_name>'.
```

A user-defined type constructor cannot initialize a bool field with bare na in Pine v6; provide a bool value.

### PF-E2070

```text
Cannot assign a value of the 'na' type to the '<member>' variable. The variable is declared with the 'bool' type.
```

A user-defined type bool field is assigned bare na in Pine v6, but bool fields cannot hold na.

### PF-E2071

```text
Cannot call '<callee_name>' with a bool argument: its source must be a numeric or color series.
```

Pine v6 nz and fixnan accept numeric or color sources; a proven bool source is not a nullable numeric series.

### PF-E2072

```text
Cannot call 'na' with a bool argument: Pine v6 bool values cannot be na.
```

Pine v6 bool values have no na state, so na() cannot receive a proven bool argument.

### PF-E2073

```text
Cannot call '<function_name>' with a float argument for int parameter '<name>'.
```

A proven float argument is passed to a user function parameter declared as int; use an int expression or an explicit conversion.

### PF-E2074

```text
Positional arguments cannot follow keyword arguments.
```

In a v6 call, positional arguments must precede every keyword argument; the diagnostic points to the first late positional expression.

### PF-E2075

```text
Variable '<name>' is not declared in the current lexical scope before this use.
```

An authored declaration is unavailable at this value use: it follows the use or belongs to another scope. Callable parameters and field labels cannot bind defaults. A default that names an earlier global is still accepted; TradingView refuses it (a known gap).

### PF-E2076

```text
Operator '<op>' requires a numeric operand; found <operand_type>.
```

Unary plus and minus require a numeric operand; use an int or float expression.

### PF-E2077

```text
The ?: operator requires a bool condition; found <condition_type>.
```

Conditional selection requires a bool condition; compare the value or convert it to bool first.

### PF-E2078

```text
Operator '<op>' cannot combine <operator_operand_description> and <operator_operand_description2>.
```

Pine v6 requires an operator to receive compatible proven operand types; an operand is named by its type, or by its source text when it is a call result.

### PF-E2079

```text
The step of a 'for' loop has type <step_type>, but counter '<counter_name>' has type <counter_type>.
```

Pine v6 refuses a float step for a loop counter whose start has int type; use an int step or a float counter.

**What to do:** Use an int step or a float counter.

### PF-E2080

```text
Cannot call '<function_name>' with a <argument_qualifier> argument for <parameter_qualifier> parameter '<name>'.
```

An argument has a stronger qualifier than the parameter accepts. Qualifiers increase from const through input and simple to series. Give it a value that does not change from bar to bar: a constant or, unless the parameter is const, an input.

### PF-E2081

```text
<key>: the '<name>' argument was removed in Pine v6; place the order conditionally with an if statement around the call
```

Pine v6 removed the when argument from strategy order functions. Put the condition in an if statement around the call instead.

**What to do:** if close \> open strategy.entry("L", strategy.long)

### PF-E2082

```text
Functions that accept a variable number of arguments cannot accept keyword arguments.
```

array.from accepts a variable number of positional elements. Its elements cannot be supplied by keyword.

### PF-E2087

```text
The default value cannot be a function, variable or calculation.
```

The default of a parameter or of a type's field is a written value, such as 5, or a built-in variable, such as close. TradingView refuses a variable of the script, a call and a quotient such as 5 / 2 there (CE10132, CE10134). Write the value itself, or give it at the call.

### PF-E2090

```text
input.time() needs a constant default in Pine v6: timestamp() with a time zone and calendar numbers is not a constant. Use the date-string form, for example timestamp("01 Jan 2023 00:00 +0000").
```

The time-zone overload of timestamp, which takes a zone and calendar numbers, returns a simple int, while a Pine v6 input.time default requires a const int.

**What to do:** Use a single date string in timestamp or an integer timestamp literal for the default.

### PF-E2091

```text
plot() cannot have a linewidth below 1 in Pine v6: use a value of 1 or greater.
```

A Pine v6 plot call cannot use an integer literal below one for linewidth; variable and calculated widths retain their existing handling.

**What to do:** Set the plot linewidth to an integer of at least 1.

### PF-E2092

```text
"range" cannot be used as a variable or function name in Pine v6: use another name.
```

Pine v6 reserves range as a variable and callable declaration name; parameters, user type fields and member access retain their existing handling.

**What to do:** Rename the variable, function or method declaration.

### PF-E2093

```text
Cannot use <actual> as <expected> for <context>.
```

A text cannot be the default of a number, nor a number the default of a text; convert the value, for example with str.tostring(). A built-in enum is a type of its own wherever it is used.

### PF-E2094

```text
strategy.exit() cannot use "<name>" as its only exit level (TradingView CE10042). Supply "profit", "limit", "loss", "stop" or pair "trail_offset" and "trail_price" / "trail_points". For a market exit, use "strategy.close".
```

TradingView refuses strategy.exit with just one of trail\_points, trail\_price or trail\_offset and none of profit, loss, limit or stop.

### PF-E2095

```text
Cannot call '<function_name>' with an argument of type <argument_type> for <parameter_type> parameter '<name>'.
```

A value goes to a parameter of its own type, and an int to a float as well. Pass a value of the parameter's type; na fits every type but bool.

### PF-E2097

```text
Cannot use '<function_name>' in local scope.
```

This built-in must be called from the script's global scope. TradingView reports CE10188 for a call in a function, method or local block.

### PF-E2098

```text
strategy.entry() cannot have a negative "qty" value (TradingView CE10039).
```

TradingView refuses a negative numeric literal for strategy.entry qty at compile time.

### PF-E2099

```text
strategy.risk.max_position_size() cannot have a negative "contracts" value (TradingView CE10039).
```

TradingView refuses a negative numeric literal for strategy.risk.max\_position\_size contracts at compile time.

### PF-E2100

```text
strategy.exit must have at least one of the following parameters: "profit", "limit", "loss", "stop" or one of the following pairs: "trail_offset" and "trail_price" / "trail_points". To close the position at market price, use "strategy.close" (TradingView CE10042).
```

TradingView requires a fixed exit level or a trailing activation with an offset. A written na counts as a supplied argument.

### PF-E2102

```text
PineForge supports Pine Script v6 only (found //@version=<version>).
```

The Pine Editor can convert a script directly to v6 if it compiles in v5.

**What to do:** Open the script in TradingView's Pine Editor. In the "Manage script" menu (three dots), choose "Convert code to v6".

### PF-E2103

```text
PineForge supports Pine Script v6 only (found //@version=<version>).
```

Scripts written in v4 or earlier must reach v5 before the Pine Editor can convert them to v6.

**What to do:** Open the script in TradingView's Pine Editor. In the "Manage script" menu (three dots), convert to v5 one version at a time, then choose "Convert code to v6".

### PF-E2104

```text
This script has no version directive, so TradingView reads it as v1. PineForge supports Pine Script v6 only.
```

TradingView reads a script without a version directive as v1. A v6 script only needs its first line back; an older one has to reach v3 by hand before the Pine Editor can convert it one version at a time to v6.

**What to do:** If this script is written for version 6, add //@version=6 as its first line. If it is older: TradingView's editor converts scripts from version 3 on, so bring this script to version 3 by hand first. Then open it in TradingView's Pine Editor. In the "Manage script" menu (three dots), convert to v5 one version at a time, then choose "Convert code to v6".

### PF-E2105

```text
TradingView accepts the name na for a variable, but then reads that variable wherever <function_name> leaves out an argument, such as the <argument>.
```

When a function has its own variable named na, TradingView can use its value for an argument that an order outside the function leaves out. For example, na = close in a function can set the quantity of an order below it to the closing price.

**What to do:** Give the variable another name, for example na\_value.

### PF-E2106

```text
TradingView reads a constant named na as the missing value in some places and as its value in others.
```

When na names a constant or a parameter given a constant, multiplying it can give a missing value even when nz reads the constant itself.

**What to do:** Give the variable another name, for example na\_value.

### PF-E2107

```text
Cannot assign a value of the "<actual>" type to the "<name>" variable. The variable is declared with the "<declared>" type. Use a value such as <example>.
```

Pine converts an int to a float on its own, and nothing else between ints, floats, strings, bools and colors. A declared type holds for the first value and for later ones, and so does the type of a first value without a declared type. A quotient of two ints is an int there and keeps its fraction.

### PF-E2108

```text
This script uses TradingView's own library '<library_name>' (<import_path>), which PineForge does not include yet.
```

PineForge does not include this TradingView library yet, so copy the functions and types your script uses, and whatever those use, without the export keyword, then delete the import and remove the library prefix from the copied names.

**What to do:** Open the library's page on TradingView and copy the functions and types that your script uses, and whatever those use themselves, into the script without the word export. Then delete the import line and write the copied names without '\<prefix\>.' in front.

### PF-E2109

```text
PineForge supports Pine Script v6 only (found //@version=<version>).
```

The Pine Editor converts scripts starting at v3, so bring a v1 or v2 script to v3 by hand before converting it one version at a time to v6.

**What to do:** TradingView's editor converts scripts from version 3 on, so bring this script to version 3 by hand first. Then open it in TradingView's Pine Editor. In the "Manage script" menu (three dots), convert to v5 one version at a time, then choose "Convert code to v6".

### PF-E2110

```text
Cannot modify global variable '<name>' in function
```

A function or a method assigns to a variable of the script, which TradingView refuses (CE10088). Return the new value and assign it at the call, or keep the value in a field, an array, a map or a matrix, which a function may change.

### PF-E2111

```text
The "<name>()" function cannot return "na" values without specified types.
```

The last value of the function is na, so its result has no type. Give that value a type, as in float(na), or return a variable that was declared with a type.

### PF-E2112

```text
Cannot call "<name>" with "na" as a value for a non-typified argument. The argument "<parameter>" should be explicitly typified.
```

A parameter without a type takes the type of the value it is given, and na has none. Write a type in front of the parameter, as in f(float v), or give it a value with a type, as in float(na).

### PF-E2113

```text
'<name>' in '<callee>' is a text in one call and a value of another type in another call, which PineForge cannot keep
```

TradingView makes a function without parameter types anew for each type of argument. PineForge does so, too, but a variable that the function keeps from bar to bar, or whose past it reads, has one type for all its calls, and a number has no room for a text.

**What to do:** Write one function for the calls with a text and another one for the others.

### PF-E2114

```text
The history-referencing operator can not be used on literals or built-in constants.
```

A literal, such as 6 or true, and a built-in constant, such as strategy.long or color.red, have one value for the whole run and no history. TradingView refuses the brackets behind them (CE10167, and CE10123 for strategy.long). A variable that holds the value has a history.

**What to do:** The value is the same on every bar. Leave the brackets out.

### PF-E2115

```text
<function_name>() cannot join <second_type> to <first_type>.
```

The elements of the second matrix, array or map go into the first one, so both need the same types. Only whole numbers go among decimals, though not from map to map. Create both with the same types, as in matrix.new\<float\>(), or copy the elements one by one.

**What to do:** Give both the same element type.

### PF-E2116

```text
Cannot shadow the built-in variable "<name>" because it has already been used as a built-in.
```

A line above reads the built-in variable of this name, so the script can't give the name to a variable of its own below that line. TradingView refuses the declaration (CE10190). A variable that stands above the first such line may have the name.

**What to do:** Give the variable another name.

### PF-E2117

```text
PineForge cannot store <given_type> in a place for <written_type>.
```

An array, a matrix and a map go into a variable or a field only with the type declared there. TradingView refuses a matrix\<int\> where matrix\<float\> is declared (CE10173). To get decimals from an array of whole numbers, make a new array\<float\> and push each number into it in a loop.

**What to do:** Declare the place as \<given\_type\>, or put the elements into a new \<written\_type\> in a loop.

### PF-E2120

```text
"<name>" cannot be used with any parameter of the "request.*()" functions.
```

TradingView refuses this name in every argument of a request (CE10059), an order also where a function that the argument calls places it. The position, the money and the orders are the chart's alone: read the value, or place the order, outside of the request.

### PF-E2140

```text
"<name>" is already defined in this scope. Use another name, or write := to change the value of an existing variable.
```

A scope can define a name only once. The script's body, a block and a function are scopes of their own, and a function's parameters belong to its scope. An inner block can define the name again.

### PF-E2150

```text
<name>() returns no value, so it cannot be used as one.
```

A built-in that places or cancels an order, writes to the log, stops the script, or changes an array, a map, a matrix or a drawing returns nothing. A variable, an operator, a condition or an argument needs a value, so the call has to stand on a line of its own.

**What to do:** Call it on a line of its own.

### PF-E2151

```text
Names in brackets take the values of a call that gives several, one each. Names here: <names>, values: <values>.
```

A function that ends in \[a, b\], an indicator such as ta.macd() and a request of \[a, b\] give several values at once. Their names stand in brackets, as many as there are values. Everything else gives one value and takes one name.

**What to do:** Write one name for each value, with \_ for one that is not needed. A single value takes one name without brackets.

### PF-E2152

```text
"<name>" has no value: it is the name of a group of built-ins, a type, an enum or a function.
```

The name of a group such as strategy, of a type, an enum or a function stands for what it holds or does. A variable, an operator, a condition or an argument needs a value: a member of the group or the enum, an object that the type's new() makes, or the result of a call.

**What to do:** Write a member of it, as in math.pi, or call the function.

### PF-E5087

```text
The first method parameter "<name>" is never used in the method body.
```

A method must reference its first parameter in its body. Use the receiver or declare an ordinary function instead.

**What to do:** Use the first parameter or declare a function instead.

## Other symbols and timeframes

### PF-E3001

```text
request.security timeframe '<name>' cannot be resolved before the first bar: PineForge registers every requested timeframe before the script runs.
```

The timeframe given to request.security is a name whose value PineForge cannot compute before the first bar; use a literal, an input or a global.

**What to do:** Pass a literal, an input or a global to the helper that holds request.security.

### PF-E3002

```text
request.security timeframe expression cannot be resolved before the first bar: PineForge registers every requested timeframe before the script runs.
```

The timeframe expression given to request.security cannot be computed before the first bar; use a literal, an input or a global.

**What to do:** Pass a literal, an input or a global to the helper that holds request.security.

### PF-E3003

```text
request.security timeframe switch arms must contain one expression
```

A switch that picks a request.security timeframe must have exactly one expression in each arm; compute multi-statement logic beforehand.

**What to do:** Compute multi-statement timeframe logic before the request.security call or rewrite it as pure switch arms.

### PF-E3006

```text
request.security timeframe switch arm could not be resolved at setup
```

PineForge no longer reports this error. An arm of a switch may give a timeframe that only the run knows: the request reads it when it runs.

### PF-E3008

```text
request.security timeframe switch selector could not be resolved at setup
```

PineForge no longer reports this error. The selector of a switch that picks a timeframe may be a value that only the run knows: the request reads its timeframe when it runs.

### PF-E3009

```text
request.security timeframe switch case could not be resolved at setup
```

PineForge no longer reports this error. A case of a switch that picks a timeframe may be a value that only the run knows: the request reads its timeframe when it runs.

### PF-E3011

```text
request.security helper-parameter history currently requires a direct OHLC/time bar-series binding
```

History of a helper parameter inside request.security is only supported when the argument is a plain bar series such as close or time.

### PF-E3012

```text
request.security payload reads '<name>' with history and outside the helper block its call is lowered in: its state would advance twice a bar
```

A global holding a stateful call is read with history both inside and outside the helper block that lowers it, so its state would advance twice per bar.

**What to do:** Read '\<name\>' once at the helper's top level and use that local in the block.

### PF-E3014

```text
Internal security helper emission requested for a non-linear helper plan
```

Internal error: PineForge tried to emit a request.security helper as straight-line code although its shape is not; this is a transpiler bug to report.

### PF-E3016

```text
A request runs a function that writes to a field, and PineForge cannot do that on the requested bars from here
```

TradingView works out the expression of a request on the chart as well, so an object of the script that it changes is changed there, too. PineForge does the same for a request that every bar makes, on a line of its own. Elsewhere the chart would keep the old value, so the script is refused.

**What to do:** If the object belongs to the script, make it inside the function, or let the function give the new value back as its value. Or write the request on a line of its own, with the call of the function as its expression.

### PF-E3017

```text
request.security multi-statement helper assignment target must be declared before use
```

A multi-statement request.security helper assigns to a variable it never declared; declare the local before assigning to it.

### PF-E3018

```text
request.security helper tuple declaration: a string element read with history is not supported
```

A string element of a tuple declared in a request.security helper is read with history, which is unsupported; declare it as its own string variable.

**What to do:** Declare the element with its own string variable.

### PF-E3019

```text
A request runs a function with a statement that PineForge cannot run on the requested bars from here
```

TradingView works out a request's expression on the chart as well, so an array, a map or a matrix of the script that it changes is changed there, too. PineForge does so for a request that every bar makes, on a line of its own. Elsewhere the chart would keep the old content, so the script is refused.

**What to do:** If the statement changes an array, a map or a matrix of the script, make it inside the function, or let the function give its content back as its value. Or write the request on a line of its own, with the call of the function as its expression.

### PF-E3020

```text
request.security helper while-loop conditions must be plain expressions of the helper's values
```

A while-loop condition in a request.security helper must be a plain expression of the helper's own values.

### PF-E3021

```text
request.security helper calls must target named user-defined functions
```

request.security can only inline calls to named user-defined functions or typed methods, not other call forms.

### PF-E3022

```text
request.security helper function '<func_name>' is not defined
```

A function called while inlining a request.security helper is not a user-defined function PineForge knows, so it cannot be inlined.

### PF-E3023

```text
request.security helper call has unknown parameter(s): <unknown_list>
```

A helper called inside request.security is given keyword arguments that are not among the function's parameters.

### PF-E3024

```text
request.security helper calls must bind every parameter explicitly
```

A helper called inside request.security must be given an argument for every parameter; omitted defaults are not filled in there.

### PF-E3025

```text
request.security multi-statement helpers must end with a final expression result
```

A multi-statement request.security helper must end with an expression, declaration or assignment that gives its result.

### PF-E3026

```text
request.security does not support multi-statement helpers with control flow
```

Most requests run such a function with the lines of the script on their own bars. This one can't, because of an object that copy() makes. Make that object from its fields. If there is none, write the function without for ... in, break, continue and a switch on a line of its own.

**What to do:** Make a copied object from its fields, two = T.new(one.a) instead of two = one.copy(). If there is none, write the function without for ... in, break, continue and a switch on a line of its own.

### PF-E3027

```text
request.security does not support helper-local varip state
```

varip state is not available in a request.security helper; use var instead, since tick-level varip state does not exist in batch backtests.

**What to do:** Use var for requested-context bar state; varip tick state is unavailable in batch backtests.

### PF-E3028

```text
request.security helper-local var declarations inside conditional control flow are not supported
```

A var declared inside an if or other conditional block of a request.security helper is not supported; declare it at the helper's top level.

**What to do:** Declare persistent requested-context state at the helper's top level.

### PF-E3029

```text
request.security method TA constructor argument '<cpp>' is not a stable per-run scalar
```

A typed method called inside request.security builds a TA indicator whose argument is not fixed for the whole run; use a constant or input value.

### PF-E3030

```text
request.security helper loops cannot hold a TA call
```

Most requests can run such a loop on the requested bars. This one cannot. Compute the value before the loop, or ask for it in a request of its own.

**What to do:** Compute it before the loop, on the requested bar.

### PF-E3031

```text
request.security helper loops cannot hold a TA call (through <via>)
```

Most requests can run such a loop on the requested bars. This one cannot. Compute the value before the loop, or ask for it in a request of its own.

**What to do:** Compute it before the loop, on the requested bar.

### PF-E3032

```text
request.security helper loops cannot hold a user function call
```

Most requests can run such a loop on the requested bars. This one cannot. Compute the value before the loop, or ask for it in a request of its own.

**What to do:** Compute it before the loop, on the requested bar.

### PF-E3033

```text
request.security helper loops cannot hold a user function call (through <via>)
```

Most requests can run such a loop on the requested bars. This one cannot. Compute the value before the loop, or ask for it in a request of its own.

**What to do:** Compute it before the loop, on the requested bar.

### PF-E3034

```text
request.security helper loops cannot hold a var declaration
```

Most requests can run such a loop on the requested bars. This one cannot. Compute the value before the loop, or ask for it in a request of its own.

**What to do:** Compute it before the loop, on the requested bar.

### PF-E3035

```text
request.security helper loops cannot hold a var declaration (through <via>)
```

Most requests can run such a loop on the requested bars. This one cannot. Compute the value before the loop, or ask for it in a request of its own.

**What to do:** Compute it before the loop, on the requested bar.

### PF-E3036

```text
request.security helper loops cannot hold a <namespace>.* call
```

Most requests can run such a loop on the requested bars. This one cannot. Compute the value before the loop, or ask for it in a request of its own.

**What to do:** Compute it before the loop, on the requested bar.

### PF-E3037

```text
request.security helper loops cannot hold a <namespace>.* call (through <via>)
```

Most requests can run such a loop on the requested bars. This one cannot. Compute the value before the loop, or ask for it in a request of its own.

**What to do:** Compute it before the loop, on the requested bar.

### PF-E3038

```text
request.security helper loops cannot hold the local '<name>', which is read with history
```

Most requests can run such a loop on the requested bars. This one cannot. Compute the value before the loop, or ask for it in a request of its own.

**What to do:** Compute it before the loop, on the requested bar.

### PF-E3039

```text
request.security helper loops cannot hold the local '<name>', which is read with history (through <via>)
```

Most requests can run such a loop on the requested bars. This one cannot. Compute the value before the loop, or ask for it in a request of its own.

**What to do:** Compute it before the loop, on the requested bar.

### PF-E3040

```text
request.security mutable global rebinding does not support top-level switch
```

A global read by the request.security expression is rebound inside a top-level switch, which PineForge cannot replay; rewrite it as if/else assignments.

**What to do:** Rewrite the switch as if/else assignments before passing the value to request.security().

### PF-E3041

```text
request.security mutable global rebinding does not support top-level loops
```

A global read by the request.security expression is rebound inside a top-level loop, which PineForge cannot replay; use direct assignments or move it out.

**What to do:** Move loop-driven mutable state out of request.security() expressions or rewrite it as direct assignments.

### PF-E3043

```text
History of a <kind> reference inside a request.security expression is not supported in PineForge: TradingView reads the references the variable held on the requested timeframe's bars, which PineForge does not keep.
```

request.security cannot read the history of a user-defined type or drawing reference, because PineForge keeps no references from the requested bars.

**What to do:** Request the field values the expression needs (request.security(..., obj.field)) and read their history on the chart.

### PF-E3044

```text
request.security payload reads '<name>', an element of a tuple declaration it cannot re-evaluate
```

The request.security expression reads a name bound by a tuple declaration that PineForge cannot re-evaluate on the requested bar.

### PF-E3045

```text
request.security payload reads '<name>', an element of a TA tuple it does not compute once per requested bar
```

The request.security expression reads an element of a TA tuple that PineForge does not compute once per requested bar.

### PF-E3046

```text
request.security() bar-field history index must be non-negative
```

A negative history offset on a bar series such as close\[-1\] is not allowed inside request.security.

### PF-E3047

```text
request.security payload reads the history of '<object_name>', an element of a tuple declaration
```

The request.security expression reads the history of a name bound by a tuple declaration, which PineForge cannot do on the requested bars.

### PF-E3048

```text
request.security payload reads the string global '<object_name>' with history, which the requested clock does not keep
```

A string global read with history inside request.security is not supported, because the requested clock keeps no string history.

### PF-E3049

```text
request.security() TA history index must be a literal integer (e.g. ta.ema(close, 55)[1])
```

A history offset on a TA call inside request.security must be an integer literal or a number computed from inputs and literals, not a series.

**What to do:** An int computed from inputs and literals is admitted; a series index is not.

### PF-E3050

```text
request.security() TA history index must be non-negative
```

A negative history offset on a TA call inside request.security is not allowed.

### PF-E3051

```text
request.security multi-statement helper TA history is not supported
```

A TA history offset inside a multi-statement request.security helper is not supported; use a single-expression helper.

**What to do:** Use a single-expression helper for TA history offsets.

### PF-E3052

```text
request.security helper functions must not recurse while building a security context
```

A request.security helper calls itself, directly or through other helpers, which PineForge cannot inline; remove the recursion.

### PF-E3053

```text
request.security multi-statement helpers require statement-capable security evaluation context
```

A multi-statement helper is used inside a request.security expression at a spot where PineForge cannot emit statements, so it cannot be inlined there.

### PF-E3054

```text
the payload reads '<func_name>' on the chart's bar
```

The request.security expression reads something that PineForge knows on the chart's bar alone. An object that copy() makes is one: make it from its fields, two = T.new(one.a) instead of two = one.copy(). In a block, a loop or a function, write the request on a line of its own ahead of it.

### PF-E3055

```text
the payload reads '<namespace>.<func_name>' on the chart's bar
```

The request.security expression mixes a value evaluated on the requested bar with one PineForge can only read on the chart's bar.

### PF-E3056

```text
the payload reads '<name>' on the chart's bar
```

The request.security expression mixes a value evaluated on the requested bar with one PineForge can only read on the chart's bar.

### PF-E3058

```text
the payload reads a <node_type> on the chart's bar
```

The request.security expression mixes a value evaluated on the requested bar with one PineForge can only read on the chart's bar.

### PF-E3059

```text
the payload reads history it does not keep on the requested clock on the chart's bar
```

A request.security payload reads something PineForge would evaluate on the chart's bar, where TradingView evaluates it on the requested bar, so it is refused.

### PF-E3060

```text
request.security payload reads the history of '<name>', an element of a tuple declaration
```

The request.security expression reads the history of a name bound by a tuple declaration, which PineForge cannot do on the requested bars.

### PF-E3061

```text
request.security helper switch arms must each be one expression
```

A switch used as a request.security helper's value must have a single expression in each arm; move multi-statement arms into their own helper.

**What to do:** Compute a multi-statement arm in its own helper, or on the chart.

### PF-E3062

```text
request.<request_name> context: helper '<func>' <problem>
```

A helper holding a request.security cannot have its symbol and timeframe resolved per call path, because it is overloaded or called from a method.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3063

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: '<expr_name>' is not a value fixed before the first bar
```

The symbol or timeframe of a request inside a helper cannot be computed before the first bar on this call path; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3064

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: '<expr>' is not a value fixed before the first bar
```

The symbol or timeframe of a request inside a helper cannot be computed before the first bar on this call path; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3065

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: '<func>' declares '<names>'
```

The symbol or timeframe of a request inside a helper cannot be computed before the first bar on this call path; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3066

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: '<name>' is not a value the requested bars recompute
```

A request's symbol or timeframe reached through helper parameters cannot be computed before the first bar on this call path; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3067

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: '<name>' is reassigned or declared var
```

The symbol or timeframe of a request inside a helper cannot be computed before the first bar on this call path; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3068

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: a <node_type> is not a value fixed before the first bar
```

The symbol or timeframe of a request inside a helper cannot be computed before the first bar on this call path; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3069

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: it holds a request.<request_name2> call
```

The symbol or timeframe of a request inside a helper cannot be computed before the first bar on this call path; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3070

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: it reads '<expr_name>', a series
```

The symbol or timeframe of a request inside a helper cannot be computed before the first bar on this call path; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3071

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: its value is too large
```

The symbol or timeframe of a request inside a helper cannot be computed before the first bar on this call path; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3072

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: parameter '<binding>' has no argument
```

The symbol or timeframe of a request inside a helper cannot be computed before the first bar on this call path; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3073

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: parameter '<param>' has no argument
```

The symbol or timeframe of a request inside a helper cannot be computed before the first bar on this call path; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3074

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: the helpers reach it through too many call paths
```

A request's symbol or timeframe reached through helper parameters cannot be computed before the first bar on this call path; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3075

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: the method call <expr>
```

The symbol or timeframe of a request inside a helper cannot be computed before the first bar on this call path; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3076

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: the user function call <callee_name>(...)
```

The symbol or timeframe of a request inside a helper cannot be computed before the first bar on this call path; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3077

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: the value of '<param>' is not lowered on the requested bars
```

A request's symbol or timeframe reached through helper parameters cannot be computed before the first bar on this call path; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3078

```text
request.<request_name> context: '<expr_name>' is not a value fixed before the first bar
```

A request's symbol, timeframe or payload parameter reads a value PineForge cannot compute before the first bar or recompute on the requested bars; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3079

```text
request.<request_name> context: '<expr>' is not a value fixed before the first bar
```

A request's symbol, timeframe or payload parameter reads a value PineForge cannot compute before the first bar or recompute on the requested bars; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3080

```text
request.<request_name> context: '<func>' declares '<names>'
```

A request's symbol, timeframe or payload parameter reads a value PineForge cannot compute before the first bar or recompute on the requested bars; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3081

```text
request.<request_name> context: '<name>' is not a value the requested bars recompute
```

A request's symbol, timeframe or payload parameter reads a value PineForge cannot compute before the first bar or recompute on the requested bars; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3082

```text
request.<request_name> context: '<name>' is reassigned or declared var
```

A request's symbol, timeframe or payload parameter reads a value PineForge cannot compute before the first bar or recompute on the requested bars; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3083

```text
request.<request_name> context: a <node_type> is not a value fixed before the first bar
```

A request's symbol, timeframe or payload parameter reads a value PineForge cannot compute before the first bar or recompute on the requested bars; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3084

```text
request.<request_name> context: it holds a request.<request_name2> call
```

A request's symbol or timeframe holds another request, which PineForge cannot compute before the first bar.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3085

```text
request.<request_name> context: it reads '<expr_name>', a series
```

A request's symbol, timeframe or payload parameter reads a value PineForge cannot compute before the first bar or recompute on the requested bars; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3086

```text
request.<request_name> context: its value is too large
```

The value a request's context reads is too large for PineForge to resolve before the first bar.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3087

```text
request.<request_name> context: parameter '<binding>' has no argument
```

A helper call leaves out the parameter the request's symbol or timeframe reads, so PineForge cannot resolve the request's context.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3088

```text
request.<request_name> context: parameter '<param>' has no argument
```

A helper call leaves out the parameter the request's symbol or timeframe reads, so PineForge cannot resolve the request's context.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3089

```text
request.<request_name> context: the helpers reach it through too many call paths
```

The helpers holding this request are reached through too many call paths for PineForge to resolve each one's symbol and timeframe.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3090

```text
request.<request_name> context: the method call <expr>
```

A request's symbol, timeframe or payload parameter reads a value PineForge cannot compute before the first bar or recompute on the requested bars; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3091

```text
request.<request_name> context: the user function call <callee_name>(...)
```

A request's symbol, timeframe or payload parameter reads a value PineForge cannot compute before the first bar or recompute on the requested bars; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3092

```text
request.<request_name> context: the value of '<param>' is not lowered on the requested bars
```

A request's symbol, timeframe or payload parameter reads a value PineForge cannot compute before the first bar or recompute on the requested bars; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3093

```text
request.security helper-local var state currently supports only int, float, bool and string values or color values
```

A var inside a request.security helper can only hold int, float, bool, string or color values; move collection, object or drawing state outside the request.

**What to do:** Hoist collection, UDT, or drawing state outside request.security().

### PF-E3094

```text
request.security helper-parameter history currently requires a direct OHLC/time bar-series binding; derived helper-parameter history requires a non-negative constant integer offset
```

A derived argument needs a fixed nonnegative history offset to size its requested-context sample store without using an input default.

### PF-E3095

```text
derived helper-parameter history capacity is not representable by the requested argument-history store
```

The requested argument history includes its current slot and must fit the positive int capacity accepted by Series.

### PF-E3096

```text
derived helper-parameter history requires an unconditional call outside branches and loops
```

The requested argument store supports calls reached on every requested bar; conditional, repeated and once-only calls need separate clock semantics.

### PF-E3097

```text
derived helper-parameter history requires dependency-aware helper evaluation for this body
```

TA consuming a sampled parameter, nested history calls and multi-statement consumers need sample-to-body dependency scheduling.

### PF-E3098

```text
composing derived helper-parameter and helper-result history is not yet supported
```

The new argument store cannot yet compose its parameter history with history on the helper result.

### PF-E3099

```text
derived helper-parameter history cannot replay this mutable global on requested-bar recomputation
```

A recurrent mutable global producer lacks proven requested-slot rollback; an unconditional overwrite independent of prior state is supported.

### PF-E3100

```text
derived helper-parameter history currently supports numeric scalar arguments only
```

The new requested argument store holds numeric scalar samples; reference, string and boolean samples need typed storage.

### PF-E3101

```text
this parameter type or width has no lossless requested argument-history store
```

An integer argument without a proven exact double representation needs a lossless typed requested history store.

### PF-E3102

```text
request.security expression must yield a value; a void result cannot be requested
```

A request expression must return a value, including through helpers and selection arms. A terminal void call cannot supply it; TradingView refuses a void argument (CE10123) and an if or switch whose blocks return incompatible types (CE10235).

### PF-E3103

```text
request.security selection cannot write an outer binding without request-persisted var or varip storage
```

A requested selection can write its own copy of a plain scalar. It cannot write an enclosing variable or mutate an enclosing collection for which it has no suitable requested storage.

### PF-E3106

```text
Unsupported requested-context TA constructor flag '<read_name>' for <class_name>: another line writes '<read_name>', and its value where the request runs is not known.
```

A TA flag inside request.security reads a variable that another line writes, and its value at the request's line is not a known constant, so PineForge cannot initialize the indicator; use a literal, or finish writing the variable before the request.

### PF-E3107

```text
Unsupported requested-context TA constructor length '<read_name>' for <class_name>: another line writes '<read_name>', and its value where the request runs is not known.
```

A TA length inside request.security reads a variable that another line writes, and its value at the request's line is not a known constant, so PineForge cannot size the indicator buffer; use a literal, or finish writing the variable before the request.

### PF-E3108

```text
the array '<name>' reads something on the chart's bar
```

An array that the requested expression fills takes a value that the script works out on the chart's bar, and the requested bar has none. Work the value out inside the requested expression.

### PF-E3109

```text
the payload reads '<name>', a collection of the script that other lines can write, on the chart's bar
```

The requested expression reads an array, a matrix or a map of the script that other lines change, so what it holds on the requested bar isn't known there. Fill it inside the requested expression.

### PF-E3110

```text
A requested timeframe cannot be chosen by a condition that reads a chart series value.
```

Requested timeframe registration runs before the first chart bar. A series-dependent if condition is a temporary compile gap until a TradingView value comparison establishes its correct lowering.

### PF-E3111

```text
A series-chosen requested timeframe cannot be lowered: <reason>.
```

The requested timeframe needs a bounded inventory of setup values. Unproved values leave an open set; persistent requested expression state needs independent state on each requested clock.

### PF-E3112

```text
PineForge cannot evaluate the argument for parameter '<name>' of '<helper>' on the requested bars. Write the expression directly in request.<request_name> instead.
```

The parameter is declared, but PineForge cannot substitute its argument into the expression that runs on the requested bars.

### PF-E3113

```text
the payload reads '<operand_name>' on the chart's bar
```

The requested expression reads a variable that the script works out on the chart's bar, and the requested bar has none. Work it out inside the requested expression.

### PF-E3114

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: '<name>' is a variable of the function
```

The symbol or timeframe of a request inside a function is a variable of that function, and PineForge has to know it before the first bar; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3115

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: it holds a request
```

The symbol or timeframe of a request inside a function comes from another request, whose value exists only while the script runs; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3116

```text
request.<request_name> context: '<name>' is a variable of the function
```

The symbol or timeframe of a request inside a function is a variable of that function, and PineForge has to know it before the first bar; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3117

```text
request.<request_name> context: it holds a request
```

The symbol or timeframe of a request inside a function comes from another request, whose value exists only while the script runs; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3119

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: it reads a variable of the function
```

The symbol or timeframe of a request inside a function reads a variable of that function, and PineForge has to know it before the first bar; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3120

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: its value differs from pass to pass of a loop
```

The symbol or timeframe of a request inside a function differs from pass to pass of a loop, and PineForge has to know it before the first bar; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3121

```text
request.<request_name> <what> cannot be resolved before the first bar on the call path <chain>: the script changes what it reads on the way to it
```

The symbol or timeframe of a request inside a function reads a value that the script changes on the way to it, and PineForge has to know it before the first bar; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3122

```text
request.<request_name> context: it reads a variable of the function
```

A request inside a function reads a variable of that function, and PineForge has to know what it asks for before the first bar; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3123

```text
request.<request_name> context: its value differs from pass to pass of a loop
```

What a request inside a function asks for differs from pass to pass of a loop, and PineForge has to know it before the first bar; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3124

```text
request.<request_name> context: the script changes what it reads on the way to it
```

A request inside a function reads a value that the script changes on the way to it, and PineForge has to know what the request asks for before the first bar; pass literals, inputs or globals.

**What to do:** Pass the symbol and timeframe as literals, inputs or globals at the helper's call sites.

### PF-E3125

```text
an earlier value of request.<request_name>() can be read in request.security() only without lookahead and without gaps, and not in a request inside another one
```

This request has one value for each bar of the chart. Which one is the earlier one with lookahead, with gaps, in request.security\_lower\_tf and in a request inside another one is known for request.dividends() alone. For the others it is refused, also in a calculation and in what a function gives.

**What to do:** Ask for the earlier value in a request.security() of its own, without lookahead and without gaps in either request. Use its result on the chart, not in another request.

### PF-E3126

```text
request.<request_name>() and the chart would not see the same changes of '<name>' here
```

TradingView works out a request's expression on the chart, too, and a request runs what the lines above it change. Here PineForge can't tell when the chart does so, or can't run those lines for the request. A change of the list or the object would be missed, so the script is refused.

**What to do:** Write the request, or the call of the function that makes it, on a line of its own outside of blocks, loops and functions, and use its value here. Its expression can't hold another request.

### PF-E3127

```text
the requested expression reads 'request.<callee_member>' on the chart's bar
```

A request of recorded data or of a currency's rate stands inside another request, and its symbol or its currency is a value that PineForge can only read on the chart's bar.

**What to do:** Make it a request of its own, outside the other one, or give it a symbol and a currency that the script writes out.

### PF-E3129

```text
PineForge does not support a request that reads both the value of this <kind> and a variable that one of its arms writes.
```

TradingView runs a script whose request reads both the value of an if, declared with a type, and a variable that both arms store. PineForge converts that form. We haven't compared these forms with TradingView: without the type, with := in its place, with a switch, or with a store in only one arm.

**What to do:** Write the variable in an if or a switch of its own, above this one. Or declare this one with its type, as in float x = if close \> open, and write the variable in both arms.

### PF-E3130

```text
the expression of a request reads '<name>', which the loop around it gives or changes; TradingView refuses this as well (CE10052)
```

The expression of a request is worked out on the requested bars, and the loop around the request does not run there. TradingView refuses what that loop gives, such as its counter, what it changes above the request and what it works out from one of these, with CE10052.

**What to do:** Work the value out in a function that has the loop inside it, and ask the request for that function. Or write one request for each value ahead of the loop, keep the results in an array and read that in the loop.

### PF-E3131

```text
request.<request_name>() gives an object of the type '<type_name>', which PineForge can't hand to the chart: <reason>
```

A request hands over numbers, bools, texts, colors and points, arrays, matrices and maps of these, members of an enum, and objects with such fields or arrays of such objects. It can't hand over an object with another field, such as a drawing, nor one that can't be worked out on the requested bars.

**What to do:** Ask for the values that it is made of as a tuple, as in \[a, b\] = request.security(symbol, timeframe, \[high, low\]), and make the object from them on the chart.

### PF-E3133

```text
the expression of a request calls a function that reads '<name>', which a loop around the request changes; PineForge does not support this
```

TradingView runs this and gives the function the value that the variable has on the chart in that pass of the loop. PineForge works the expression of a request out on the requested bars, and a loop around the request does not run there.

**What to do:** Call the function in the loop itself, without a request: the variable has the value of the chart on TradingView, too. Ask a request only for what has to come from the requested bars.

### PF-E3134

```text
the expression of a request reads '<name>', which has its value from another request; PineForge can't work that out on the requested bars here
```

On TradingView the lines that a requested variable has its value from run on the requested bars. PineForge can't run them there if a loop around the request, or around the call of its function, changes the variable. The request would get the chart's value, so the script is refused.

**What to do:** Put the lines that give '\<name\>' its value into a function of their own, with the loop if there is one around them, and write a call of that function as the expression of the request.

### PF-E3135

```text
This request can't stand in a @pf-trace comment.
```

PineForge sets a request up with the script's own lines. This one stands outside of them, so its value would be missing. A variable that holds what the request gives can be traced like any other one.

**What to do:** Give the request a variable in the script and trace that variable.

### PF-E5088

```text
The branches of this <kind> return incompatible types: one returns a value and another returns nothing.
```

TradingView refuses a consumed if or switch with a value arm and a terminal void arm (CE10235). Only present arms count. PF-E5100 covers variable declarations whose present arms all return nothing (CE10098).

**What to do:** Give every branch a value, or call the void function as a separate statement.

## Imported libraries

### PF-E4001

```text
Import is not supported: '<path>': library '<path>' has no valid sha256 in <where>
```

The imported library cannot be inlined: its pinned source is missing, unreadable or not configured for this script.

### PF-E4002

```text
Import is not supported: '<path>': library '<path>' is not among the libraries passed to transpile()
```

The imported library was not among the library sources supplied to the transpiler, so it cannot be inlined; supply its source text.

### PF-E4003

```text
Import is not supported: '<path>': library '<path>' is not open-source (access '<access>'); PineForge inlines open libraries only
```

The library's manifest entry says it is not open-source, and PineForge inlines open libraries only.

### PF-E4004

```text
Import is not supported: '<path>': library '<path>' is not open-source (access '<indexed_access>' in libraries.json); PineForge inlines open libraries only
```

The library index marks this library as not open-source, and PineForge inlines open libraries only.

### PF-E4005

```text
Import is not supported: '<path>': library '<path>' is not pinned by this script's requests manifest (<where>)
```

The script's requests manifest does not pin this imported library, so PineForge will not use any other source for it; add the library to the manifest.

### PF-E4006

```text
Import is not supported: '<path>': library '<path>' source does not match its pinned sha256 <sha>... (found <found_sha>...)
```

The library source that was found does not match the SHA-256 hash pinned in the manifest, so PineForge refuses to use it.

### PF-E4007

```text
Import is not supported: '<path>': library '<path>' source is missing (sha256 <sha>... under $<requests_env>/<slug_dir_name>/files and $<libraries_env>)
```

No file matching the library's pinned SHA-256 hash was found in the configured directories, so its source is missing.

### PF-E4008

```text
Import is not supported: '<path>': library '<path>' source is not UTF-8 text
```

The imported library cannot be inlined: its pinned source is missing, unreadable or not configured for this script.

### PF-E4009

```text
Import is not supported: '<path>': no library sources are configured
```

The imported library cannot be inlined: its pinned source is missing, unreadable or not configured for this script.

### PF-E4010

```text
library '<path>' spells '<clash>', a name PineForge gave to an inlined definition
```

An imported library uses a name PineForge generates for its own inlined definitions, so the library cannot be inlined without a name clash.

### PF-E4012

```text
no overload of '<name>' of library '<path>' takes the arguments of this call
```

None of the library function's overloads accepts the arguments in this call; check the number of arguments and any keyword names.

### PF-E4013

```text
library '<path>' does not export '<member>'
```

The name exists in the imported library but is not exported, so the script cannot use it through the import; use an exported name.

### PF-E4014

```text
library '<path>' does not export '<member>': it has no '<member>'
```

The imported library has no such name at all; check the spelling of the member you access through the import alias.

### PF-E4015

```text
'<token>' is not a type of library '<targets>'
```

A type written as alias.Type is not an exported type or enum of that library; check the type's name and that the library exports it.

### PF-E4016

```text
library '<path>': a <statement> inside a function is not supported
```

A function in an imported library contains a nested declaration (function, method, type, enum, import or script declaration), which PineForge cannot inline.

### PF-E4017

```text
'<alias>.<member>' of library '<targets>' is a <kind>, not a value
```

The script reads a library function or method as a plain value; only exported constants, types and enums can be read that way, so call it instead.

### PF-E4018

```text
library method '<member>' called without its receiver as the first positional argument
```

A library method was called through its import alias without the receiver as the first argument; pass the receiver first or call it as receiver.method().

### PF-E4019

```text
'<alias>.<member>' of library '<targets>' is a <kind>, not a function
```

The script calls an exported library type or constant like a function; only exported functions and methods can be called, so use it as a type or value.

### PF-E4020

```text
method '<member>' is exported by <exporters_count> imported libraries; a keyword argument cannot be bound to one
```

Several imported libraries export a method with this name, so a call that uses keyword arguments is ambiguous; pass the arguments by position.

### PF-E4021

```text
'<alias>.<member>' of library '<main_targets>' is a <kind>, not a value
```

The script reads a library function or method as a plain value; only exported constants, types and enums can be read that way, so call it instead.

### PF-E4022

```text
'<alias>.<member>' of library '<main_targets>' is a <kind>, not a function
```

The script calls an exported library type or constant like a function; only exported functions and methods can be called, so use it as a type or value.

### PF-E4023

```text
import alias '<alias>' is used by two imports
```

Two imports use the same alias, so names like alias.member would be ambiguous; give each import its own alias.

### PF-E4025

```text
import alias '<alias>' is also declared as a variable, parameter or function
```

The import alias is also the name of a variable, parameter or function in the script, which would make the alias ambiguous; rename one of them.

### PF-E4028

```text
library '<path>' has <found>; PineForge inlines v5 and v6 libraries only
```

The imported library has no //@version line or a version other than 5 or 6; PineForge inlines only version 5 and 6 libraries.

### PF-E4029

```text
'<path>' is not a library: it has <found>, not one library() declaration
```

The imported source is not a library: it must hold exactly one library() declaration, but it has none or a different kind of declaration.

### PF-E4030

```text
library '<path>' has a malformed import: '<path2>'
```

An import inside the library is malformed (it lacks a version or an alias), so PineForge cannot follow it.

### PF-E4031

```text
library '<path>' is //@version=5: <exc>
```

A Pine v5 library uses a v5 behaviour that PineForge does not implement, so the library is refused; the reason names the construct.

### PF-E4032

```text
no library sources are configured
```

No library sources were given to the transpiler and none are configured in the environment, so imports cannot be resolved.

### PF-E4033

```text
library '<path>' is not among the libraries passed to transpile()
```

The imported library was not among the library sources supplied to the transpiler, so it cannot be inlined; supply its source text.

### PF-E4034

```text
library '<path>' is not pinned by this script's requests manifest (<where>)
```

The script's requests manifest does not pin this imported library, so PineForge will not use any other source for it; add the library to the manifest.

### PF-E4035

```text
library '<path>' is not open-source (access '<access>'); PineForge inlines open libraries only
```

The library's manifest entry says it is not open-source, and PineForge inlines open libraries only.

### PF-E4036

```text
library '<path>' has no valid sha256 in <where>
```

The library's entry in the requests manifest has no valid SHA-256 hash, so its source cannot be verified; fix the entry.

### PF-E4037

```text
library '<path>' is not open-source (access '<indexed_access>' in libraries.json); PineForge inlines open libraries only
```

The library index marks this library as not open-source, and PineForge inlines open libraries only.

### PF-E4038

```text
library '<path>' source is not UTF-8 text
```

The library's source is not valid UTF-8 text, so it cannot be read or inlined.

### PF-E4039

```text
library '<path>' source does not match its pinned sha256 <sha>... (found <found_sha>...)
```

The library source that was found does not match the SHA-256 hash pinned in the manifest, so PineForge refuses to use it.

### PF-E4040

```text
library '<path>' source is missing (sha256 <sha>... under $<requests_env>/<slug_dir_name>/files and $<libraries_env>)
```

No file matching the library's pinned SHA-256 hash was found in the configured directories, so its source is missing.

## Earlier values of arrays and maps

### PF-E6001

```text
matrix.<method>: wrong number of arguments
```

A matrix method call has the wrong number of arguments; check the Pine v6 matrix method signature and whether arguments are positional or keyword.

**What to do:** Check Pine v6 matrix method signature (positional vs keyword).

### PF-E6002

```text
<label> := ...: an assignment to the history-referencing operator is not supported in PineForge.
```

TradingView refuses an assignment to a history reference; assign the variable itself.

### PF-E6007

```text
<label> is a <kind>, which TradingView refuses as the condition of an if statement (CE10101).
```

An array or matrix history read is the condition of an if statement, which TradingView refuses; test an element or the size instead.

### PF-E6008

```text
<label> is a <kind>, which TradingView refuses as the condition of an while statement (CE10101).
```

An array or matrix history read is the condition of a while loop, which TradingView refuses; test an element or the size instead.

### PF-E6009

```text
<label> is an <kind>, which TradingView refuses as the condition of an if statement (CE10101).
```

An array or matrix history read is the condition of an if statement, which TradingView refuses; test an element or the size instead.

### PF-E6010

```text
<label> is an <kind>, which TradingView refuses as the condition of an while statement (CE10101).
```

An array or matrix history read is the condition of a while loop, which TradingView refuses; test an element or the size instead.

### PF-E6013

```text
<label> is not supported in PineForge here.
```

A history read bound to a variable or passed to a function is used there in a way PineForge cannot lower; use it only with built-in array or matrix functions.

### PF-E6014

```text
<label>.<method>: a <kind> has no fields.
```

An array or a matrix has no fields; a field read after its history reference is refused.

### PF-E6015

```text
<label>.<method>: an <kind> has no fields.
```

An array or a matrix has no fields; a field read after its history reference is refused.

### PF-E6016

```text
<label>.<method>(): no array or matrix method of that name.
```

No array or matrix method has this name, so the call on the collection's history is refused.

### PF-E6018

```text
<label> is a <kind>, which TradingView refuses as an argument of <name> (CE10123).
```

An array or matrix history read is passed to a built-in function that takes only plain numbers, strings or conditions, which TradingView refuses; pass an element.

### PF-E6019

```text
<label> is an <kind>, which TradingView refuses as an argument of <name> (CE10123).
```

An array or matrix history read is passed to a built-in function that takes only plain numbers, strings or conditions, which TradingView refuses; pass an element.

### PF-E6020

```text
<label> as an argument of <name> is not supported in PineForge.
```

PineForge would hand over a changeable copy of the collection's history here, where TradingView passes the read-only history, so the use is refused.

### PF-E6021

```text
<label> is a <kind>, which TradingView refuses as an element of array.from (CE10122).
```

An array or matrix history read is used as an element of array.from(), which TradingView refuses; pass its elements instead.

### PF-E6022

```text
<label> is an <kind>, which TradingView refuses as an element of array.from (CE10122).
```

An array or matrix history read is used as an element of array.from(), which TradingView refuses; pass its elements instead.

### PF-E6023

```text
<label> is a <kind>, which TradingView refuses as an argument of <namespace>.<member> (CE10123).
```

An array or matrix history read is passed to a built-in namespace function that takes plain values, which TradingView refuses; pass an element or the size instead.

### PF-E6024

```text
<label> is an <kind>, which TradingView refuses as an argument of <namespace>.<member> (CE10123).
```

An array or matrix history read is passed to a built-in namespace function that takes plain values, which TradingView refuses; pass an element or the size instead.

### PF-E6025

```text
<label> as a field of a new <namespace> is not supported in PineForge: the field would hold a changeable copy, where TradingView's holds the read-only history.
```

PineForge would hand over a changeable copy of the collection's history here, where TradingView passes the read-only history, so the use is refused.

### PF-E6026

```text
<label> is a <kind>, which TradingView refuses as an argument of str.<member> (CE10123).
```

An array or matrix history read is passed to a str function that takes a plain value, which TradingView refuses; pass an element or the size instead.

### PF-E6027

```text
<label> is an <kind>, which TradingView refuses as an argument of str.<member> (CE10123).
```

An array or matrix history read is passed to a str function that takes a plain value, which TradingView refuses; pass an element or the size instead.

### PF-E6028

```text
<label> is a <kind>, which TradingView refuses as the message of log.<member> (CE10123).
```

An array or matrix history read is used as the message of a log call, which TradingView refuses; log an element or a string built from it instead.

### PF-E6029

```text
<label> is an <kind>, which TradingView refuses as the message of log.<member> (CE10123).
```

An array or matrix history read is used as the message of a log call, which TradingView refuses; log an element or a string built from it instead.

### PF-E6031

```text
<label> is a <kind>, which TradingView refuses as a value of <member>() (CE10123).
```

An array or matrix history read is passed as a plain value, not as the collection, to an array or matrix method, which TradingView refuses.

### PF-E6032

```text
<label> is an <kind>, which TradingView refuses as a value of <member>() (CE10123).
```

An array or matrix history read is passed as a plain value, not as the collection, to an array or matrix method, which TradingView refuses.

### PF-E6033

```text
<label> as an argument of <function>.<member> is not supported in PineForge.
```

PineForge would hand over a changeable copy of the collection's history here, where TradingView passes the read-only history, so the use is refused.

### PF-E6034

```text
<label> is a <kind>, which TradingView refuses as a value of <namespace>.<member> (CE10123).
```

An array or matrix history read is passed as a plain value, not as the collection, to an array or matrix function, which TradingView refuses.

### PF-E6035

```text
<label> is an <kind>, which TradingView refuses as a value of <namespace>.<member> (CE10123).
```

An array or matrix history read is passed as a plain value, not as the collection, to an array or matrix function, which TradingView refuses.

### PF-E6036

```text
<label> is an array of colors, which TradingView refuses for log.<member> (CE10122).
```

A history read of an array of colors is a format argument of a log call, which TradingView refuses; log its elements instead.

### PF-E6037

```text
<label> is an array of colors, which TradingView refuses for log.<member> (CE10123).
```

A history read of an array of colors is passed to a log call, which TradingView refuses; log its elements instead.

### PF-E6038

```text
<label> is an array of colors, which TradingView refuses for str.format (CE10122).
```

A history read of an array of colors is a format argument of str.format, which TradingView refuses; format its elements instead.

### PF-E6039

```text
<label> is an array of colors, which TradingView refuses for str.format (CE10123).
```

A history read of an array of colors is passed to str.format, which TradingView refuses; format its elements instead.

### PF-E6040

```text
<label> is an array of colors, which TradingView refuses for str.tostring (CE10122).
```

A history read of an array of colors is passed to str.tostring, which TradingView refuses; convert its elements instead.

### PF-E6041

```text
<label> is an array of colors, which TradingView refuses for str.tostring (CE10123).
```

A history read of an array of colors is passed to str.tostring, which TradingView refuses; convert its elements instead.

### PF-E6042

```text
<label> is an array of objects, which TradingView refuses for log.<member> (CE10122).
```

A history read of an array of objects is a format argument of a log call, which TradingView refuses; log fields of its elements instead.

### PF-E6043

```text
<label> is an array of objects, which TradingView refuses for log.<member> (CE10123).
```

A history read of an array of objects is passed to a log call, which TradingView refuses; log fields of its elements instead.

### PF-E6044

```text
<label> is an array of objects, which TradingView refuses for str.format (CE10122).
```

A history read of an array of objects is a format argument of str.format, which TradingView refuses; format fields of its elements instead.

### PF-E6045

```text
<label> is an array of objects, which TradingView refuses for str.format (CE10123).
```

A history read of an array of objects is passed to str.format, which TradingView refuses; format fields of its elements instead.

### PF-E6046

```text
<label> is an array of objects, which TradingView refuses for str.tostring (CE10122).
```

A history read of an array of objects is passed to str.tostring, which TradingView refuses; convert fields of its elements instead.

### PF-E6047

```text
<label> is an array of objects, which TradingView refuses for str.tostring (CE10123).
```

A history read of an array of objects is passed to str.tostring, which TradingView refuses; convert fields of its elements instead.

### PF-E6048

```text
<label> is a <kind>, which TradingView refuses for the <type_hint> variable <name> (CE10173).
```

An array or matrix history read is assigned to a variable declared with a scalar type, which TradingView refuses; assign an element or declare a collection type.

### PF-E6049

```text
<label> is an <kind>, which TradingView refuses for the <type_hint> variable <name> (CE10173).
```

An array or matrix history read is assigned to a variable declared with a scalar type, which TradingView refuses; assign an element or declare a collection type.

### PF-E6050

```text
<label> is a <kind>, which TradingView refuses for the <field_type> field <member> (CE10173).
```

An array or matrix history read is assigned to an object field of a scalar type, which TradingView refuses; assign an element or change the field's type.

### PF-E6051

```text
<label> is an <kind>, which TradingView refuses for the <field_type> field <member> (CE10173).
```

An array or matrix history read is assigned to an object field of a scalar type, which TradingView refuses; assign an element or change the field's type.

### PF-E6052

```text
<label> assigned to a field is not supported in PineForge: the field would hold a changeable copy, where TradingView's holds the read-only history.
```

PineForge would hand over a changeable copy of the collection's history here, where TradingView passes the read-only history, so the use is refused.

### PF-E6053

```text
<label> is a <kind>, which TradingView refuses for the variable <name> of another type (CE10173).
```

An array or matrix history read is assigned to an existing variable of another type, which TradingView refuses; use a variable of the matching collection type.

### PF-E6054

```text
<label> is an <kind>, which TradingView refuses for the variable <name> of another type (CE10173).
```

An array or matrix history read is assigned to an existing variable of another type, which TradingView refuses; use a variable of the matching collection type.

### PF-E6055

```text
<label> assigned to <name> is not supported in PineForge here.
```

A history read bound to a variable or passed to a function is used there in a way PineForge cannot lower; use it only with built-in array or matrix functions.

### PF-E6056

```text
<label> as a statement: TradingView reads it as a declaration and refuses it (CE10009, "Extraneous input").
```

An array or matrix history read written alone as a top-level statement is refused because TradingView reads it as a declaration; remove it or bind it to a variable.

### PF-E6057

```text
<label> in a tuple is not supported in PineForge.
```

A history read bound to a variable or passed to a function is used there in a way PineForge cannot lower; use it only with built-in array or matrix functions.

### PF-E6058

```text
<label>.slice() is not supported in PineForge here.
```

A slice of an array's history is used in a way PineForge cannot lower; simplify the expression or copy the array first.

### PF-E6062

```text
<label> inside a request.security expression is not supported in PineForge here: TradingView reads the copies the requested timeframe's bars left, and this request cannot run the script's lines on its own bars to keep them. Ask for that value in a request.security of its own at the top level of the script.
```

A request keeps an earlier array, matrix or map where the script's lines can run on the requested bars. Here they cannot. Ask for the value in a request of its own at the top level of the script.

### PF-E6067

```text
<label>: history for a <kind> variable declared in a function is not supported in PineForge.
```

PineForge keeps the history of an array or matrix only for the script's top level and its blocks, not for this kind of declaration.

### PF-E6068

```text
<label>: history for a <kind> parameter is not supported in PineForge.
```

PineForge keeps the history of an array or matrix only for the script's top level and its blocks, not for this kind of declaration.

### PF-E6069

```text
<label>: history for a <kind> script variable read in a function is not supported in PineForge.
```

PineForge keeps the history of an array or matrix only for the script's top level and its blocks, not for this kind of declaration.

### PF-E6072

```text
<label>: history for an <kind> variable declared in a function is not supported in PineForge.
```

PineForge keeps the history of an array or matrix only for the script's top level and its blocks, not for this kind of declaration.

### PF-E6073

```text
<label>: history for an <kind> parameter is not supported in PineForge.
```

PineForge keeps the history of an array or matrix only for the script's top level and its blocks, not for this kind of declaration.

### PF-E6074

```text
<label>: history for an <kind> script variable read in a function is not supported in PineForge.
```

PineForge keeps the history of an array or matrix only for the script's top level and its blocks, not for this kind of declaration.

### PF-E6075

```text
<label>: the history of this <read_kind> is not supported in PineForge (only a variable the script's top level or one of its blocks declares keeps one).
```

PineForge keeps the history of an array or matrix only for a variable the script's top level or one of its blocks declares.

### PF-E6079

```text
<label> reaches a change through a name bound to it (line ?): TradingView stops the run there (RE10051: "Cannot modify the elements of a historical array"); PineForge, which holds a copy, does not.
```

A name bound to an array or matrix history is changed, which stops the run on TradingView; PineForge would change a copy silently, so copy the history first.

**What to do:** Copy it first (array.copy(\<label\>) or matrix.copy()) to change it.

### PF-E6080

```text
<label> reaches a change through a name bound to it (line <line>): TradingView stops the run there (RE10051: "Cannot modify the elements of a historical array"); PineForge, which holds a copy, does not.
```

A name bound to an array or matrix history is changed on the given line, which stops the run on TradingView; PineForge would change a copy, so copy it first.

**What to do:** Copy it first (array.copy(\<label\>) or matrix.copy()) to change it.

### PF-E6081

```text
<label> reaches a change through a slice of it (line ?): TradingView stops the run there (RE10051: "Cannot modify the elements of a historical array"); PineForge, which holds a copy, does not.
```

A slice of an array or matrix history is changed, which stops the run on TradingView; PineForge would silently change a copy, so copy the history first.

**What to do:** Copy it first (array.copy(\<label\>) or matrix.copy()) to change it.

### PF-E6082

```text
<label> reaches a change through a slice of it (line <line>): TradingView stops the run there (RE10051: "Cannot modify the elements of a historical array"); PineForge, which holds a copy, does not.
```

A slice of an array or matrix history is changed on the given line, which stops the run on TradingView; PineForge would change a copy, so copy it first.

**What to do:** Copy it first (array.copy(\<label\>) or matrix.copy()) to change it.

### PF-E6083

```text
<label>[...]: TradingView refuses a history bracket straight after another one (CE10156: "Syntax error at input '['").
```

One history bracket can follow a name or a call. With the first in parentheses, (a\[1\])\[2\] is what a\[1\] was two bars before. To read an element of the past array, use array.get(a\[1\], 2).

**What to do:** Put the first one in parentheses: (\<label\>)\[...\].

## Indicators

### PF-E7001

```text
Unsupported requested-context TA constructor for <class_name>: PineForge cannot bind the helper call's arguments to its constructor arguments.
```

A TA function called through a helper inside request.security cannot have the helper's arguments bound to its constructor; call the ta.\* function directly.

**What to do:** Call the ta.\* function directly inside request.security().

### PF-E7002

```text
Unsupported requested-context TA constructor flag '<shown>' for <class_name>: the helper-bound expression is not a stable per-run scalar<reason>.
```

A boolean option of a TA call inside request.security comes from a helper-bound value that is not fixed for the run; use a literal, an input or timeframe metadata.

**What to do:** Use a literal, an input.\*() value, timeframe.\* metadata, or arithmetic over those for TA lengths.

### PF-E7003

```text
Unsupported requested-context TA constructor length '<shown>' for <class_name>: the helper-bound expression is not a stable per-run scalar<reason>.
```

A TA length inside request.security comes from a helper-bound value not fixed for the run; use a literal, an input, timeframe metadata or arithmetic on them.

**What to do:** Use a literal, an input.\*() value, timeframe.\* metadata, or arithmetic over those for TA lengths.

### PF-E7004

```text
Unsupported TA constructor length for <class_name> inside request.security in '<containing>': its call sites pass different lengths (<spellings>), and one requested-context evaluator serves them all.
```

A function with a request.security TA call is called with different lengths, but one evaluator serves all calls; use one length or call request.security per site.

**What to do:** Call request.security() at each call site, or pass the same length from every call.

## The conversion itself

### PF-E5001

```text
Recursive stateful callable cycle is not supported: <cycle>.
```

Stateful functions (with TA calls, var variables or history reads) call each other in a cycle; Pine forbids recursion, so remove the recursive call.

**What to do:** Remove the recursive call; Pine user-defined functions cannot execute recursively.

### PF-E5003

```text
matrix.sort requires int, bool, string, or float element type; got <elem_name>
```

matrix.sort can sort only int, bool, string or float matrices, and this matrix has a different element type.

### PF-E5004

```text
matrix.sort requires int, bool, string, or float element type; UDT matrices cannot be sorted
```

matrix.sort cannot sort a matrix of user-defined objects; only int, bool, string and float matrices can be sorted.

### PF-E5005

```text
request.security helper call history is only supported in the payload itself
```

Reading the history (\[k\]) of a call inside a function used by request.security is not supported; do it in the expression passed to request.security itself.

### PF-E5006

```text
Unsupported TA constructor flag '<a>' for <class_name>: it is neither a compile-time constant nor derived from an input, so PineForge cannot initialize the indicator with a stable per-run value.
```

A TA indicator's boolean argument is neither a literal nor derived from an input, so PineForge cannot fix it once per run; use a literal or an input.

**What to do:** Use a literal, an input.\*() value, or arithmetic over those for TA constructor arguments.

### PF-E5007

```text
Unsupported TA constructor flag '<a>' for <class_name>: it is neither a compile-time constant nor derived from an input, so PineForge cannot initialize the indicator with a stable per-run value.
```

A TA indicator's flag argument is neither a constant nor input-derived, so PineForge cannot set it once per run; use a literal or an input-based value.

**What to do:** Use a literal, an input.\*() value, or arithmetic over those for TA lengths.

### PF-E5008

```text
Unsupported TA constructor length '<a>' for <class_name>: it is neither a compile-time constant nor derived from an input, so PineForge cannot size the indicator buffer.
```

A TA indicator's length is neither a constant nor derived from an input, so PineForge cannot size its buffer; use a literal, an input or arithmetic on those.

**What to do:** Use a literal, an input.\*() value, or arithmetic over those for TA constructor arguments.

### PF-E5009

```text
Unsupported TA constructor length '<a>' for <class_name>: it is neither a compile-time constant nor derived from an input, so PineForge cannot size the indicator buffer.
```

A TA indicator's length is not a literal and not derived from an input, so PineForge cannot size its buffer; use a literal, an input or arithmetic on those.

**What to do:** Use a literal, an input.\*() value, or arithmetic over those for TA lengths.

### PF-E5010

```text
request.security timeframe was not resolved for registration
```

PineForge could not work out this request.security timeframe before the run starts, so it cannot register the request; use a constant, input or syminfo value.

### PF-E5011

```text
input title <spelled>is not a constant string: TradingView declares title (const string), and PineForge keys an input override by its title.
```

An input's title must be a constant string (a literal or a name bound once to one), because PineForge keys each input override by its title.

**What to do:** Use a string literal, or a name bound once at global scope to one (T = "Length").

### PF-E5012

```text
<type_name>.copy() is unsupported because direct array field(s) <rendered> still use value storage
```

Copying an object whose type has array fields is unsupported, since PineForge would copy the arrays by value; keep the arrays outside the type.

**What to do:** Move the array outside the UDT and store a supported shared-ID map/matrix or nested UDT handle until array fields gain handle identity.

### PF-E5013

```text
array.<method> requires a numeric array
```

This array function (sum, avg, stdev and similar) needs an array of numbers, and the array has another element type.

**What to do:** Use numeric arrays for aggregate/statistical array functions.

### PF-E5015

```text
array.copy: expected exactly one receiver 'id'
```

array.copy takes exactly one array, either positionally or as id=; this call does not match that.

**What to do:** Use array.copy(source) or array.copy(id=source).

### PF-E5016

```text
map.<method>: unknown keyword argument '<name>'
```

A map function was called with a keyword argument it does not have; use the parameter names it expects.

**What to do:** Expected map.\<method\>(\<param\_names\>).

### PF-E5017

```text
map.<method>: unknown keyword argument '<name>'
```

map.put\_all was called with from=; its source map parameter is named id2, so use id2= or pass the map by position.

**What to do:** Use 'id2=' for the source map. Expected map.\<method\>(\<param\_names\>).

### PF-E5018

```text
map.<method>: too many positional arguments (expected <param_names_count>, got <args_count>)
```

A map function got more positional arguments than it accepts; remove the extra ones.

**What to do:** Expected map.\<method\>(\<param\_names\>).

### PF-E5019

```text
map.<method>: argument '<name>' passed both positionally and by keyword
```

A map function argument is given both by position and by keyword; pass each argument only once.

**What to do:** Expected map.\<method\>(\<param\_names\>); bind each argument once.

### PF-E5020

```text
map.<method>: missing required argument '<missing>'
```

A required argument of a map function is missing from the call; pass it by position or by keyword.

**What to do:** Expected map.\<method\>(\<param\_names\>).

### PF-E5024

```text
<recv_spec_name>.copy() expects no arguments
```

copy() on an object takes no arguments; call it as object.copy().

**What to do:** Call copy() on the UDT object without arguments.

### PF-E5025

```text
matrix.<meth_raw>: wrong number of arguments
```

A matrix method call has the wrong number of arguments; check the Pine v6 matrix method signature and whether arguments are positional or keyword.

**What to do:** Check Pine v6 matrix method signature (positional vs keyword).

### PF-E5026

```text
matrix.<func_name>: wrong number of arguments
```

A matrix method call has the wrong number of arguments; check the Pine v6 matrix method signature and whether arguments are positional or keyword.

**What to do:** Check Pine v6 matrix method signature (positional vs keyword).

### PF-E5027

```text
timestamp(dateString): could not parse '<args>'.
```

timestamp() got a date string PineForge cannot parse; use an ISO-8601 or 'DD MMM YYYY' form, or pass year, month and day numbers.

**What to do:** Supported forms: ISO-8601 ("2025-01-01\[THH:MM:SS\]\[±HH:MM\]") and "DD MMM YYYY \[hh:mm\[:ss\]\] \[±HHMM\]" / "MMM DD YYYY ..."; no time zone = GMT+0.

### PF-E5029

```text
timestamp(timezone, ...) requires year, month, and day arguments.
```

timestamp() with a timezone first needs year, month and day after it; add the missing arguments.

**What to do:** Pine v6 signature: timestamp(timezone, year, month, day\[, hour, minute, second\]).

### PF-E5030

```text
timestamp(...) with <merged_count> argument(s) is not supported — year, month, and day are required.
```

timestamp() with numeric arguments needs at least year, month and day; add the missing ones.

**What to do:** Pine v6 signature: timestamp(year, month, day\[, hour, minute, second\]); the dateString overload is not supported in PineForge.

### PF-E5032

```text
matrix.<func_name>: receiver '<recv_name>' is not a known matrix variable
```

The matrix function's first argument is a variable PineForge does not know as a matrix, so it cannot check its element type.

### PF-E5033

```text
<namespace>.copy(...) expects exactly one object argument
```

Type.copy(...) takes exactly one object of that type; pass one object, or write object.copy().

**What to do:** Prefer the canonical object.copy() form.

### PF-E5034

```text
Unknown function '<func_name>(...)' — not a PineForge builtin or a user-defined function.
```

The called function is neither a PineForge built-in nor defined in the script; check the spelling or add its namespace, such as math. or str.

**What to do:** Check the spelling; the function may not be supported by PineForge, or needs its namespace (e.g. math./str.).

### PF-E5035

```text
Unknown call '<namespace>.<func_name>(...)' — '<namespace>' is not a PineForge-supported namespace or a user-defined type.
```

The call's namespace is neither a supported PineForge namespace nor a user-defined type; check the spelling.

**What to do:** Check the spelling; this namespace may not be supported by PineForge.

### PF-E5036

```text
Unknown variable '<name>' — not a PineForge builtin or a declared variable.
```

The script reads a name that is neither a PineForge built-in nor a declared variable; check the spelling or declare it first.

### PF-E5038

```text
ta.<member> property read could not be bound to a TA call site.
```

A bare ta.\<name\> read could not be tied to a calculation; call the function form ta.name(...) instead.

**What to do:** Use the function form ta.\<member\>(...) instead of the bare property read.

### PF-E5039

```text
ta.<member> is not readable as a bare property in PineForge.
```

That ta member is not a variable in PineForge, so it cannot be read without parentheses; call it as a function with its arguments.

**What to do:** Call the function form ta.\<member\>(...) with its arguments instead.

### PF-E5040

```text
<op> na on a <kind> reference: TradingView refuses a comparison with na (CE10187: "Cannot compare a value to \"na\" directly").
```

Comparing an object or drawing reference with na using == or != is rejected, as in TradingView; test it with na(...) instead.

**What to do:** Test the reference with na(...).

### PF-E5041

```text
<op> on a <kind> reference: TradingView compares only line and label references (CE10123: "Cannot call 'operator <op>'" with an argument of the <kind> type).
```

PineForge refuses == and != on object or drawing references other than line or label of the same kind, as TradingView does; compare fields or test na().

**What to do:** Compare the fields or getter values the objects hold, or test na(...).

### PF-E5042

```text
library '<library>' is //@version=5: '<op>' of a bool reads v5's third bool state (na), which PineForge's two-state bool does not keep
```

A //@version=5 library compares a bool with == or !=, but v5 bools can be na and PineForge's two-state bool cannot, so it refuses the library.

### PF-E5043

```text
library '<library>' is //@version=5: str.format() of a bool reads v5's third bool state (na), which PineForge's two-state bool does not keep
```

A //@version=5 library passes a bool to str.format(), but v5 bools can be na and PineForge's two-state bool cannot, so it refuses the call.

### PF-E5044

```text
library '<library>' is //@version=5: str.tostring() of a bool reads v5's third bool state (na), which PineForge's two-state bool does not keep
```

A //@version=5 library passes a bool to str.tostring(), but v5 bools can be na and PineForge's two-state bool cannot, so it refuses the call.

### PF-E5045

```text
library '<library>' is //@version=5: string() of a bool reads v5's third bool state (na), which PineForge's two-state bool does not keep
```

A //@version=5 library passes a bool to string(), but v5 bools can be na and PineForge's two-state bool cannot, so it refuses the call.

### PF-E5046

```text
library '<library>' is //@version=5: <func_name>() of a bool reads v5's third bool state (na), which PineForge's two-state bool does not keep
```

A //@version=5 library tests a bool with na(), nz() or fixnan(), but v5 bools can be na and PineForge's two-state bool cannot, so it refuses the call.

### PF-E5048

```text
session.<flag>[...] cannot be read in <owner>(), <why>: PineForge keeps a session flag's history in a function by each of its call sites, and cannot tell this one apart.
```

A session flag history read is in a function PineForge cannot split per call site: a method, or one a method, request.security or UDT field default calls.

### PF-E5049

```text
session.<flag>[...] is not supported here: PineForge keeps a session flag's history for the script's top level, a function body and a request.security expression that reads it.
```

A session flag history read is supported only at the top level, in a function body or in a request.security expression, and this read is none of those.

### PF-E5051

```text
matrix '<target_label>' element type mismatch on reassignment: expected <target_type>, got <rhs_type>
```

A matrix variable is reassigned a matrix with a different element type, which Pine forbids; make the new matrix's element type match the variable's.

### PF-E5052

```text
array.<method>: wrong number of arguments
```

An array method call has too few arguments for its lowering; check the Pine v6 array method signature.

### PF-E5053

```text
#define is outside codegen's fixed emitted macro set
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5054

```text
#include is not in the generated-C++ include allowlist
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5055

```text
#undef is outside codegen's fixed emitted macro set
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5056

```text
NUL bytes are not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5057

```text
a backslash outside a literal, comment or directive is not allowed
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5058

```text
a function pointer to a libc function is not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5059

```text
digit separators are not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5060

```text
digraph tokens are not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5061

```text
dynamic loading is not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5062

```text
environment access is not allowed outside the sealed timezone templates
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5063

```text
extern is only allowed as the generated C export block
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5064

```text
file I/O is not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5065

```text
identifiers must be ASCII
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5066

```text
inline assembly is not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5067

```text
line splices are not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5068

```text
namespace or mount primitive is not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5069

```text
preprocessor directive is not part of codegen's fixed emitted set
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5070

```text
preprocessor pragmas are not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5071

```text
process or system-call primitive is not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5072

```text
raw string literals are not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5073

```text
reinterpret_cast is not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5074

```text
socket primitives are not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5075

```text
standard file or filesystem streams are not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5076

```text
string or character literal is not terminated
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5077

```text
thread creation is not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5078

```text
trigraphs are not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5079

```text
user-defined numeric literals are not allowed in generated C++
```

The translator checks the C++ it generates against a fixed allowlist and refuses output with this construct, which it never emits itself.

**What to do:** Report this generated C++ allowlist failure to PineForge.

### PF-E5080

```text
strategy(): too many positional arguments (expected <expected_count>, got <actual_count>)
```

A strategy declaration has more positional values than its signature accepts. Remove the extra values or use the declared parameter names.

### PF-E5081

```text
strategy(): argument '<name>' passed both positionally and by keyword
```

A strategy declaration supplies the same parameter by position and by name. Supply each parameter only once.

### PF-E5082

```text
strategy(): setting '<name>' must be a compile-time constant
```

A strategy declaration setting depends on a series, input, mutable variable or unresolved name. Supply a literal or an expression over earlier constants.

### PF-E5083

```text
Internal error: no value lowering for AST node '<node_kind>'.
```

An AST value reached code generation without an implementation. This is a translator defect; report the source and the located diagnostic.

**What to do:** Report this translator error to PineForge.

### PF-E5089

```text
<function>: TradingView refuses keyword arguments for functions with a variable number of arguments.
```

TradingView refuses every keyword argument on variadic math functions; supply their arguments by position.

**What to do:** Pass every argument to \<function\> positionally.

### PF-E5090

```text
<function>: unknown keyword argument '<name>'; accepted keyword names: <accepted>.
```

The math function does not declare this keyword; use the parameter names recorded for that function.

**What to do:** Use these parameter names for \<function\>: \<accepted\>.

### PF-E5091

```text
Unsupported TA constructor length '<a>' for ta.<func_name>: it is neither a compile-time constant nor derived from an input, so PineForge cannot size the indicator buffer. TradingView accepts a series length for ta.<func_name>(); PineForge does not support it yet.
```

A TA indicator's length is neither a constant nor derived from an input, so PineForge cannot size its buffer. TradingView compiles a series length for this function, so this is a limit of PineForge, not an error in the script; use a literal, an input or arithmetic on those.

**What to do:** Use a literal, an input.\*() value, or arithmetic over those for TA constructor arguments.

### PF-E5092

```text
Unsupported TA constructor length '<a>' for ta.<func_name>: it is neither a compile-time constant nor derived from an input, so PineForge cannot size the indicator buffer. TradingView accepts a series length for ta.<func_name>(); PineForge does not support it yet.
```

A TA indicator's length is not a literal and not derived from an input, so PineForge cannot size its buffer. TradingView compiles a series length for this function, so this is a limit of PineForge, not an error in the script; use a literal, an input or arithmetic on those.

**What to do:** Use a literal, an input.\*() value, or arithmetic over those for TA lengths.

### PF-E5093

```text
max_bars_back(): num must resolve to a positive compile-time integer.
```

A max\_bars\_back call needs a positive integer depth proven at compile time. Mutable, input-dependent, non-integer and nonpositive depths cannot size its history buffers.

### PF-E5094

```text
Codegen option <option> must be an integer of at least <minimum>, or None.
```

An operator capacity must be an exact integer at or above its documented minimum, or None. Booleans, floating values, strings and smaller integers are invalid.

### PF-E5095

```text
History offset <offset> cannot fit history_capacity=<capacity>.
```

A statically proven history offset requires more slots than the operator selected. Raise history\_capacity to at least offset plus one, or use None.

### PF-E5096

```text
The default of a string input is a variable that PineForge cannot resolve to one constant string when it reads the input.
```

A variable used as the default of a string input needs one preceding global declaration with a literal initializer and no reassignment; an unproven value would otherwise become an empty default.

**What to do:** Declare the variable once with a string literal and never assign to it, or write the literal in the call.

### PF-E5097

```text
history_capacity=<capacity> cannot be represented by the native Series constructor.
```

The selected Python integer cannot be passed to the native Series constructor without an invalid integer narrowing. Use a capacity representable by that constructor.

### PF-E5098

```text
drawing_capacity=<capacity> cannot be represented by the native int64 limit argument.
```

The selected Python integer cannot be passed as the signed int64 maximum of the native runtime-limit helper. Use a capacity representable by that argument.

### PF-E5099

```text
@pf-trace cannot read the history of <name>.
```

This built-in has no history buffer that a trace can read. A trace with a history offset must not silently record the current value.

**What to do:** Trace a script variable that holds the value you want to inspect.

### PF-E5100

```text
This <kind> returns no value, so it cannot initialize a variable.
```

TradingView refuses a variable declaration initialized by an if or switch whose present arms all return nothing (CE10098).

**What to do:** Give every branch a value, or use the selection as a statement.

### PF-E5101

```text
This <kind> returns no value, so it cannot be used in a reassignment.
```

TradingView refuses reassignment from an if whose present arms all return nothing (CE10173). PineForge applies the same rule to switch.

**What to do:** Give every branch a value, or use the selection as a statement.

### PF-E5102

```text
This <kind> returns no assignable value when request.security reads a variable written in one of its arms (TradingView <tv_code>).
```

TradingView takes an assigned if or switch for void when the script reads its value and a request reads only a variable stored in an arm (for a reassignment: a value of any type in its first arm, or a string in any arm). It reports CE10098 for a declaration and CE10173 for a reassignment.

**What to do:** Move the store to a separate statement outside the assigned selection.

### PF-E5103

```text
strategy() requires "slippage" between 0 and 1000000 inclusive (TradingView CE10041).
```

TradingView refuses a constant slippage value below 0 or above 1000000 ticks in the strategy declaration.

### PF-E5104

```text
strategy() requires a nonnegative "<name>" value (TradingView CE10039).
```

TradingView refuses a negative constant for margin\_long or margin\_short in the strategy declaration.

### PF-E5105

```text
Undeclared identifier "<name>"
```

Neither Pine nor the script declares this name, or the namespace in front of its dot has no such member. Check the spelling.

### PF-E5106

```text
Object has no field <name>
```

The value before the dot has no field with this name.

### PF-E5107

```text
No value assigned to the "<name>" parameter in <key>()
```

The call omits a required parameter. Supply a value for it.

### PF-E5108

```text
Could not find function or function reference '<name>'
```

No function with this name is known at the call. A function of the script can be called only below its definition.

### PF-E5109

```text
An array<int> store would truncate a 64-bit integer.
```

The array was planned with 32-bit elements, and this store can hold a larger integer. The translator refuses the store instead of changing the number.

### PF-E5110

```text
Invalid value "<word>" for "<name>" parameter of the "strategy()" function. Possible values: <possible>
```

TradingView refuses a constant text that is none of the setting's values (CE10036). A text counts when it is the own text of one of the setting's constants, such as "cash\_per\_order" for strategy.cash.

### PF-E5111

```text
Variable <name> doesn't have history values
```

TradingView holds no history values for a loop's own variable (CE10070): the counter of a counting loop, or what a for...in loop takes out of a list, a map or a matrix. Keep the value in another variable and read the past of that one, or read the series a counter points into, such as close\[i + 1\].

### PF-E5112

```text
The call of '<name>' can mean <listed>: the types of its arguments do not tell which.
```

Several definitions share this name and the types of their parameters tell them apart, but the type of an argument of this call is not known here.

**What to do:** Write the type of the variable or parameter the call passes.

### PF-E5114

```text
PineForge can't use this call of '<name>': it needs the value a second time, where the values of earlier bars are missing.
```

Indicators and math.sum keep the values of earlier bars, a set for each call that the script writes. PineForge needs this call at a second place too and has no such values there. This is a limit of PineForge, not an error in the script.

**What to do:** Report this script to PineForge.

### PF-E5115

```text
Could not find method or method reference '<name>'
```

The value before the dot has no method with this name: neither its type in Pine nor the script gives it one. Check the name of the method and what the value is.

### PF-E5117

```text
The default of an input can change from bar to bar, but an input has one value for the whole run.
```

The settings of a script are read once, before its first bar. TradingView refuses a default that follows the bars (CE10123): every bar would keep the value of the first one without a word. What holds for the whole run, such as syminfo.mintick, is taken.

**What to do:** Write a constant as the default and work the changing value out on a line below the input.

## Codes of earlier versions

This version gives none of these codes. If you see one of them, an earlier version converted
your script: convert it again with the newest one.

PF-E1001, PF-E1003, PF-E1005, PF-E1007, PF-E1015, PF-E1025, PF-E1026, PF-E1027, PF-E1028, PF-E1029,
PF-E1030, PF-E1031, PF-E1032, PF-E1033, PF-E1035, PF-E1036, PF-E1046, PF-E1058, PF-E1061, PF-E1067,
PF-E1068, PF-E1069, PF-E1070, PF-E1071, PF-E1072, PF-E1077, PF-E1078, PF-E1079, PF-E1080, PF-E1082,
PF-E1083, PF-E1086, PF-E1087, PF-E1090, PF-E1091, PF-E1092, PF-E1093, PF-E1094, PF-E1095, PF-E1096,
PF-E1097, PF-E2001, PF-E2003, PF-E2005, PF-E2006, PF-E2007, PF-E2008, PF-E2009, PF-E2010, PF-E2011,
PF-E2012, PF-E2013, PF-E2015, PF-E2017, PF-E2018, PF-E2019, PF-E2028, PF-E2029, PF-E2031, PF-E2035,
PF-E2036, PF-E2083, PF-E2084, PF-E2085, PF-E2086, PF-E2088, PF-E2089, PF-E2096, PF-E2101, PF-E3004,
PF-E3005, PF-E3007, PF-E3010, PF-E3013, PF-E3015, PF-E3042, PF-E3057, PF-E3104, PF-E3105, PF-E3118,
PF-E4011, PF-E4024, PF-E4026, PF-E4027, PF-E5002, PF-E5014, PF-E5021, PF-E5022, PF-E5023, PF-E5028,
PF-E5031, PF-E5037, PF-E5047, PF-E5050, PF-E5084, PF-E5085, PF-E5086, PF-E6003, PF-E6004, PF-E6005,
PF-E6006, PF-E6011, PF-E6012, PF-E6017, PF-E6030, PF-E6059, PF-E6060, PF-E6061, PF-E6063, PF-E6064,
PF-E6065, PF-E6066, PF-E6070, PF-E6071, PF-E6076, PF-E6077, PF-E6078.
