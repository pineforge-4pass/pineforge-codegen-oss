# Codegen coverage gaps

What the code generator does with a name, a call or a value that it can't translate, and which
cases are still open. The page is for people who change the generator.
[The public contract](PUBLIC_CONTRACT.md) says what a script may use.

Two steps look at a script before its C++ is written:

- The **support check** (`pineforge_codegen/support_checker.py`) refuses what isn't supported, in
  every branch of the script, and leaves out what is only drawn.
- The **emitter** (`pineforge_codegen/codegen/`) writes the C++. The tables say what it does with
  a construct that reaches it, also if the support check would have refused it before. An unknown
  color, for example, gets PF-E5036 from the check and PF-E5105 from the emitter alone.

The emitter must not write a stand-in value for something that it can't translate, not even
behind the check ([emission invariant](../AGENTS.md#emission-invariant)). Where it still does,
that is a fault waiting for its repair. These places stand under
[Array calls and remaining emitter gaps](#array-calls-and-remaining-emitter-gaps). A script that
TradingView accepts and that compiles today has to compile after such a repair, too.

## What the emitter refuses

The files of the tables are in `pineforge_codegen/codegen/`.

| Location | Construct | Result |
|---|---|---|
| `visit_expr.py`: `_refuse_unknown_member` | A name that a built-in namespace, an enum, a type or a function of the script doesn't have | PF-E5105, `Undeclared identifier` with the full dotted name. Members of a declared enum and the lists of drawings are looked up first. |
| `visit_expr.py`: `_refuse_unknown_field` | An unknown field of a built-in value, such as `close`, `dayofweek`, `strategy.opentrades` or `strategy.closedtrades` | PF-E5106, `Object has no field` with just the name of the field. |
| `visit_call.py`: `_visit_func_call`, `_trade_index_cpp` | An array call whose named arguments don't fit, or a call on a trade without `trade_num` | PF-E5107 names the first missing parameter and the function. |
| `visit_call.py`: `_refuse_unknown_function` | An unknown function of a built-in namespace (`strategy`, `color`, `array`, `map` and `matrix` have codes of their own), a function behind a name that has none (`strategy.oca.entry`), or a method that a drawing doesn't have | PF-E5108, `Could not find function or function reference` with the dotted name. A call that stands alone or gives a variable its first value is refused, too, and not left out as a drawing. |
| `visit_call.py`: `_refuse_unknown_method` | A method that the value before the dot doesn't have, also where the emitter can't tell what that value is | PF-E5115, `Could not find method or method reference` with the name after the dot. |
| `visit_call.py`: `_visit_str_call`, `_visit_format_time_call`, `_visit_func_call`, `_require_math_arguments`; `drawing.py`: `_emit_chart_point`, `_emit_drawing_method`, `_emit_table_change` | A `str`, `math`, `log`, `ticker`, drawing, table or `chart.point.copy` call without a required argument | PF-E5107 names the first missing parameter and the function, for `math` inside a request as well. |
| `input.py`: `_source_base_series` | `input.source` with a default that is no price of the chart | PF-E1008, as in the support check. |
| `visit_call.py`: `_refuse_called_variable`, `_visit_func_call`; `security.py`: `_build_security_math_call` | A `math` constant or a `syminfo` variable called as a function | PF-E5108, inside a request as well. |
| `requested_run.py`: `_copy_without_state` | A copy of a `ta` call or of `math.sum`, made after the analysis. The values of earlier bars belong to the call as the script wrote it, and the copy has none | PF-E5114 names the function, if the finished C++ still holds the copy. A request around it gets lines of its own before that. |

An error points at the whole name, from its first word to its last member, without the
parentheses and the arguments (`name_span` in `pineforge_codegen/pine_spelling.py`).
`tests/test_emitter_name_refusals.py` checks the messages, their codes and their places, but not
PF-E5115, which has its rows in `tests/test_codegen_raw_emit_refusal.py`. It
also lists every place in the two visitor files that returns a bare literal, and every bare
`ValueError` in the emitter, so that a new one is noticed.

### Values and earlier guards

| Location | Construct | What it gives |
|---|---|---|
| `visit_expr.py`: `_ordinary_expr`, `_visit_ident` | `na`, written as a literal or as a name | A missing value in both spellings. |
| `visit_expr.py`: `_ordinary_expr`, `_visit_member_access` | Color literals and named colors | A color in one packed integer. A name that the palette doesn't have gets PF-E5105. |
| `visit_expr.py`: `_visit_member_access` | Sizing and direction | `strategy.fixed` is a text; `strategy.short` is the direction `false`. |
| `visit_expr.py`: `_visit_member_access`, `../builtin_constants.py` | Every group of built-in constants (`order`, `size`, `barmerge`, `font`, ...) | One table gives each constant its type and its value. An unknown weekday gets PF-E5106; an unknown name in another group, and in `box`, `table` or `polyline`, gets PF-E5105. |
| `visit_expr.py`: `_visit_member_access` | `chart` | The bars of a run are standard ones. What a script reads of the theme and the visible range has documented defaults. Unknown names get PF-E5105. |
| `visit_expr.py`: `_visit_member_access` | `timeframe`, `syminfo` | `timeframe.isticks` is false in a run over history. Unknown names get PF-E5036 and PF-E1081. |
| `visit_expr.py`: `_visit_member_access` | `barstate`, `session` | The engine says whether a bar is history. Unknown names get PF-E5105. |
| `visit_expr.py`: `_visit_member_access` | Members of `strategy` with two dots | The constants of `commission`, `direction` and `oca` are texts of that table; an order turns the text of `oca` into the engine's number. `opentrades.capital_held` is read from the engine; `closedtrades.first_index` is zero, because no trade is dropped. |
| `visit_call.py`: `_time_offset_call`, `_visit_func_call` | A time offset that is left out, and `max_bars_back` | The offset is zero. `max_bars_back` has done its work when the length of the history was set. |
| `visit_call.py`: `_visit_func_call` | Functions of maps and arrays | Unknown ones get PF-E1057 and PF-E1056. An array method without arguments gets PF-E2025, `array.copy` its own message about the missing array. |
| `visit_call.py`: `_visit_func_call`; `drawing.py`: `_emit_table_change` | Calls that draw | Chart points, polylines and functions of the script have ways of their own. So have the calls that make, move or delete a table where the script looks at which tables stand. The value of a plot is still open. |
| `drawing.py`: `_lower_location`, `_lower_extend` | `xloc`, `yloc` and `extend` of a drawing | The text that the script hands over decides, also one in a field of a parameter named `xloc`. A variable that holds a record can't have such a name where the script uses the built-in one, too (PF-E2065). |
| `visit_call.py`: `_visit_func_call` | Data from outside | A request without data can still give `na`, and the id of another type of chart an empty text, for a value that is only shown. Where the value can reach a trade, its first read stops the run. An unknown request is refused. |
| `visit_call.py`: `_visit_func_call` | `timestamp` and `barssince` | `timestamp` takes numbers, a time zone and a date as text, each with its own messages. `barssince` without `ta.` gets PF-E1040, unless the script has a function of that name. |
| `visit_call.py`: `_visit_strategy_call` | Calls on trades and on `strategy` | `strategy.opentrades.exit_time` and the other reads of an exit that an open trade doesn't have get PF-E1044, other unknown calls PF-E1045. |
| `visit_call.py`: `_visit_color_call`, `_gradient_color` | Color calls | A missing argument gets PF-E2025, an unknown function PF-E1053. A gradient mixes each channel by itself. A gradient in a local variable that nothing reads is written as zero. |
| `visit_stmt.py`: `_visit_tuple_assign` | Names declared from a value that is no tuple, such as `[a, b] = close` | PF-E2151 at the declaration, as where a call gives fewer values than there are names. |

### Array calls and remaining emitter gaps

`array.new_color(size, initial_value)` makes the same array as `array.new<color>`, also without
an initial value and with named arguments. The list of TradingView's functions in
`tests/test_official_surface.py` names it, and `tests/test_array_new_color_fill_and_na_size.py`
compares the two spellings.

The array itself is the argument `id` of an array call, or `id1` where the call takes two arrays.
Named arguments are put into the order of the parameters first. If one is missing, the error
names it: `array.covariance(id2 = b)` lacks `id1`, and `array.covariance(id1 = a)` lacks `id2`.

These cases are open:

| Construct | What it does today, and what isn't known |
| --- | --- |
| Drawing calls used in an expression (`visit_call.py`: `_visit_func_call`) | A plot that a variable keeps needs a value that tells it from other plots, although nothing is drawn. It is zero, and so is a line of `hline()`. Where the script reads one as a number, PF-W2016 says so; `p == q`, `na(p)` and `float x = plot(close)` are refused, as on TradingView. |
| A table field in a record of the script | If the script never looks at which tables stand, the record is written without the field. Reading it gives zero. |
| A color literal with wrong digits | It becomes zero, and PF-W2019 says so if the script reads the parts of a color. Whether TradingView takes it, and with which value, isn't known. |
| `color.new(c)` with one argument in an imported v5 library (`visit_call.py`: `_visit_color_call`) | It gives zero, with the same PF-W2019. Which transparency the older form has isn't known. |
| Requests for data that no feed supplies (`visit_call.py`: `_visit_func_call`) | Each kind needs a source of its own and a rule for its result. |

## Types in a map and a matrix

A map and a matrix hold every type that an array holds: a number, a bool, a string, a color, a
drawing, a `chart.point`, a table, and an enum or a record that the script declares
(`pineforge_codegen/codegen/value_types.py`). A key is a string, a number, a bool, a color or an
enum. A table is kept as a number if the script looks at which tables stand. A map or a matrix
whose elements are arrays, maps or matrices is refused.

## Map values of a user-defined type

`map.new<K, T>()` and the type `map<K, T>` take a record `T` that the script declares, with
string and with integer keys, too. The map keeps a reference to the record, so `get` and `put`
don't copy its fields. When a bar is calculated again, the map gets its entries back, also where
two keys share a record, and each record its fields. Records made in between are dropped.

`tests/fixtures/udt_shapes_tv/ushape_map_values.pine` uses both kinds of key.
`tests/test_e2e_udt_shapes.py` also compares calculations after fills with a script that keeps
the keys and the fields in maps of plain values. Its bars are made up; it isn't a comparison with
TradingView.
