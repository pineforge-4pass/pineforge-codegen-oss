# Codegen coverage gaps — running follow-up list

Follow the [emission invariant](../AGENTS.md#emission-invariant) for translator
changes. The historical acceptance of defensive placeholder fallthroughs below
is superseded; an upstream check does not authorize a placeholder in the emitter.
Existing placeholders are open defects, even behind an upstream refusal.
Preserve compilation for TradingView-valid scripts that already transpile
and compile while implementing their semantics, as the invariant requires.

> **Historical record.** The dated audits below the current triage describe
> the tree of their date. For example, the 2026-09-25
> `request.security` follow-up is superseded: a request of another symbol
> whose value can reach a trade now reads the feed a requests manifest pins for
> it or stops the run where its value is read (one that reaches only plots,
> alerts, tables or logs lowers to `na` with a warning), and a symbol that the
> run chooses reads the chart for the chart's own symbol only (see `CHANGELOG.md`,
> "Libraries and requests for outside data"). `AGENTS.md` describes the current
> support contracts.

## Current emitter triage — 2026-12-17

The locations name functions in `pineforge_codegen/codegen/`. The rows describe what
happens **if the expression reaches emission**. The support checker can
refuse a construct earlier, in a switch arm as anywhere else, or omit a visual
statement.
For example, the checker refuses an unknown color with PF-E5036, while the
emitter reports PF-E5105 if the support pass is bypassed.

`name_span` in `pineforge_codegen/pine_spelling.py` spans the first token through the final member,
excluding parentheses and arguments. `tests/test_emitter_name_refusals.py`
checks the four messages, codes and spans below the analyzer, and inventories
direct literal returns and bare `ValueError` raises in both visitors.

| Location | Construct | Result |
|---|---|---|
| `visit_expr.py`: `_refuse_unknown_member` | Missing namespace constant or drawing member | PF-E5105, `Undeclared identifier` with the full dotted name. Declared enum members and drawing collections resolve first. |
| `visit_expr.py`: `_refuse_unknown_field` | Unknown field of `dayofweek`, `strategy.opentrades` or `strategy.closedtrades` | PF-E5106, `Object has no field` with just the field name. |
| `visit_call.py`: `_visit_func_call`, `_trade_index_cpp` | An empty array keyword binding or a trade getter missing `trade_num` | PF-E5107 names the first missing parameter and the function. The getter and direct text comparison share the same check. |
| `visit_call.py`: `_refuse_unknown_function` | Unknown function on a visual namespace without remaining methods, `request`, `ticker`, `timeframe`, `runtime`, `ta`, `math`, `str`, `syminfo` or `log` | PF-E5108, `Could not find function or function reference` with the dotted name. Table methods remain open. |
| `visit_call.py`: `_visit_str_call`, `_visit_format_time_call`; `drawing.py`: `_emit_chart_point`, `_emit_drawing_method`, `_emit_table_change` | A `str`, drawing, table or `chart.point.copy` call without a required argument | PF-E5107 names the first missing parameter and the function. |
| `visit_call.py`: `_refuse_called_variable`, `_visit_func_call`; `security.py`: `_build_security_math_call` | A `math` constant or a `syminfo` variable called as a function | PF-E5108, in a requested expression too. |

### Values and earlier guards

| Location | Construct | Status |
|---|---|---|
| `visit_expr.py`: `_ordinary_expr`, `_visit_ident` | Literal or named `na` | Both spellings denote a missing value. |
| `visit_expr.py`: `_ordinary_expr`, `_visit_member_access` | Color literals and named colors | Valid literals use packed integers. The palette supplies named colors; a miss reaches PF-E5105. |
| `visit_expr.py`: `_visit_member_access` | Sizing and direction | `strategy.fixed` has a string value; `strategy.short` is the false direction. |
| `visit_expr.py`: `_visit_member_access`, `../builtin_constants.py` | Every group of builtin constants (`order`, `size`, `barmerge`, `font`, ...) | One table gives each constant its type and its value. A weekday miss reaches PF-E5106; a miss in another group, and in `box`, `table` or `polyline`, reaches PF-E5105. |
| `visit_expr.py`: `_visit_member_access` | `chart` | Batch bars are standard. Theme and viewport reads keep their documented defaults. Unknown names reach PF-E5105. |
| `visit_expr.py`: `_visit_member_access` | `timeframe`, `syminfo` | `isticks` is false on batch data. Unknown reads retain PF-E5036 and PF-E1081 respectively. |
| `visit_expr.py`: `_visit_member_access` | `barstate`, `session` | The engine says whether a bar is history. Unknown predicates reach PF-E5105. |
| `visit_expr.py`: `_visit_member_access` | Nested `strategy` members | `commission`, `direction` and `oca` constants are texts of that table; an order turns the text of `oca` into the host's number. `opentrades.capital_held` reads the host; `closedtrades.first_index` is zero without trimming. |
| `visit_call.py`: `_time_offset_call`, `_visit_func_call` | Omitted time offset and `max_bars_back` | The offset defaults to zero. History sizing already applied the directive. |
| `visit_call.py`: `_visit_func_call` | Map and array functions | Unknown functions keep PF-E1057 and PF-E1056. An array method without arguments keeps PF-E2025 or its `array.copy` receiver diagnostic. |
| `visit_call.py`: `_visit_func_call`; `drawing.py`: `_emit_table_change` | Visual calls | Chart points, polyline handles and bound script functions have separate paths. So have the calls that make, move or delete a table, where the script looks at which tables stand. Plot values remain open. |
| `visit_call.py`: `_visit_func_call` | External data | A declared feed without data can still produce `na`, and the id of another type of chart an empty text, for a value that is only shown. Where the value can reach a trade, its first read stops the run. An unknown request is refused. |
| `visit_call.py`: `_visit_func_call` | `timestamp` and `barssince` | Numeric, timezone and date string overloads retain their lowerings and diagnostics. Bare `barssince` keeps PF-E1040. |
| `visit_call.py`: `_visit_strategy_call` | Trade and strategy calls | The existing PF-E1044 guard covers `strategy.opentrades.exit_time` and the other exit accessors. Unknown trade accessors and strategy calls retain PF-E1045. |
| `visit_call.py`: `_visit_color_call`, `_gradient_color` | Color calls | Missing required arguments retain PF-E2025, unknown functions PF-E1053. Gradients interpolate packed channels. Only an unread local gradient without effects uses a zero initializer. |

### Array calls and remaining emitter gaps

`array.new_color(size, initial_value)` uses the same packed color elements,
missing fill and argument binding as `array.new<color>`. The frozen TradingView
function inventory in `tests/test_official_surface.py` lists the named
constructor. `tests/test_array_new_color_fill_and_na_size.py` compares the
two spellings and checks the emitted element type.

For an array namespace call, the receiver's slot is `id`, or `id1` for
operations on two arrays. Where the supplied arguments bind, the receiver
and the other arguments reach the positional lowering in parameter order.
If binding a keyword-only call yields no arguments, the emitter checks the
declared slots before accessing the receiver. `array.covariance(id2 = b)`
is missing `id1`, while `array.covariance(id1 = a)` is missing `id2`.

| Construct | What remains to establish or implement |
| --- | --- |
| A record named `xloc`, `yloc` or `extend` in a drawing call | The coordinate and extension helpers select literal modes from the spelling. A TradingView example must establish which declarations are legal and the mode chosen from the record's field. |
| A declared function named `barssince` | The checker and emitter refuse the bare call. The declaration of `ta.barssince` does not establish whether a script can declare and call its own `barssince`. A corpus example or capture of that call is needed. |
| Visual calls used in an expression (`visit_call.py`: `_visit_func_call`) | Plot references need identity even without rendering. |
| A table field in a user-defined record | When no table identity is observed, the backing record still omits the field. Reading it evaluates the receiver's effects and gives zero. |
| Malformed color literal | The color literal helper returns zero when it cannot decode the digits. A TradingView compile result, and the value if accepted, are needed. |
| One-argument `color.new(c)` in an imported v5 library (`visit_call.py`: `_visit_color_call`) | The older overload needs a confirmed transparency rule. |
| A `ta` function or `math.sum` without a call site of its own | The emitter can copy a call, for example for a length or a timeframe. The copy keeps no state: the fallback emits `na`, or zero for `math.sum`, with a comment. |
| Declared requests without feed data (`visit_call.py`: `_visit_func_call`) | Each needs its own data source and result contract. |

## Fall-through sites after real lowering (2026-12-11)

This historical inventory predates the current triage above.

`E` is `pineforge_codegen/codegen/visit_expr.py`, `C` is `pineforge_codegen/codegen/visit_call.py`.
`L` means the value has a source; `G` means the remaining form lacks an established lowering;
`U` means the indicated form cannot get there. “Unlisted” means any suffix left after the
named cases in that row, not a claim that Pine declares such a suffix. “Warned arm” stands
for a run without the support check, which refuses a spelling in every arm. The last six rows are guards:
reaching one produces a diagnostic, not a placeholder.

| Site (file, function, condition) | Reached names or arguments | Class | What a lowering needs |
| --- | --- | --- | --- |
| E `_visit_member_access`: omitted record field | Any field declared `table` that the emitted record omits | G | A storable table reference shared by construction, assignment and reads. |
| `codegen/color_constants.py` `color_literal_to_int64`: undecodable digits | Imported v5 literal with hex length other than six or eight, e.g. `#abc`; v6 rejects the length in the lexer | G (v5); U (v6) | The older language's accepted spellings and their packed values. |
| E `_visit_member_access`: barmerge member outside the two on constants | `gaps_off` and `lookahead_off` already have value zero; unlisted suffixes in a constant-argument context or warned arm | G for unlisted | A declaration and value. The two off constants do not establish a value for another name. |
| C `_trade_index_cpp`: no positional argument | Open or closed trade accessors without `trade_num`; an ordinary call naming `trade_num` already binds it | G | The registered signature requires an index; it defines no default trade. |
| C `_visit_func_call`: remaining `ta` call | Unlisted calls that get through a warned arm without a TA site; a registered indicator on its normal path does not reach this return | G | A declared calculation and its site on the correct series clock. |
| C `_visit_func_call`: remaining `syminfo` call | Calls other than `prefix` and `ticker`, including a variable spelling called as a function or an unlisted name in a warned arm | G | A function signature and its result. A variable of the same name is not a function. |
| E `_visit_member_access`: `barstate` miss | Members other than `isfirst`, `islast`, `isnew`, `isconfirmed`, `ishistory`, `isrealtime`, `islastconfirmedhistory` | G | A declared predicate and its bar-state source. |
| E `_visit_member_access`: `backadjustment` or `settlement_as_close` lookup default | Members other than `on`, `off`, `inherit` | G | A declared adjustment setting and value, not the code for `inherit`. |
| E `_visit_member_access`: `adjustment` lookup default | Members other than `none`, `dividends`, `splits` | G | A declared adjustment setting and value. |
| E `_visit_member_access`: `dayofweek` lookup default | Members outside `DAYOFWEEK_MAP` (the seven weekdays) | G | A declared day constant and value. |
| E `_visit_member_access`: `session` miss | Members other than `regular`, `extended` and the seven `SESSION_FLAG_MEMBERS` | G | A declared session value or bar predicate and its source. |
| E `_visit_member_access`: `display` lookup default | Members outside `DISPLAY_MAP` | G | A declared display option and value. The default is indistinguishable from `display.all`. |
| E `_visit_member_access`: `color` miss | Members outside `COLOR_CONST_MAP` | G | A declared color and its packed channels. |
| E `_visit_member_access`: `DRAWING_STYLE_NS` | Unlisted `line`, `box`, `label` members after known style and collection reads | G | A declared style value; the line styles used by box borders are already `line` constants. |
| E `_visit_member_access`: `SKIP_NAMESPACES` | Unlisted `table`, `polyline`, `size`, `position` members. Drawing lists dispatch earlier. | G | Member declarations and values for these reads. |
| E `_visit_member_access`: `order` lookup default | Members other than `ascending`, `descending` | G | A declared sort direction, not the string for `ascending`. |
| E `_visit_member_access`: nested `strategy.oca` miss | Members other than `none`, `cancel`, `reduce` | G | A declared order-group constant and value. |
| E `_visit_member_access`: nested `strategy.direction` miss | Members outside `STRATEGY_DIRECTION_VALUES` | G | A declared direction constant and value. |
| E `_visit_member_access`: nested `strategy.commission` miss | Members other than `percent`, `cash_per_order`, `cash_per_contract` | G | A declared commission constant and value. |
| E `_visit_member_access`: remaining nested `strategy` read | Other `strategy.<group>.<member>` reads, including bare trade accessors; `closedtrades.first_index` and `opentrades.capital_held` already return earlier | G | A declared property and value. The accessor signatures describe calls with an index. |
| C `_visit_func_call`: array method binds no nodes | All-keyword calls to `ARRAY_METHODS` for which both binders leave the receiver empty. A checked-method binding error, zero arguments or a failed `copy` binding takes another path. | G | Reference parameter names and optional slots for the method. Positional templates alone do not specify keywords. |
| C `_visit_func_call`: skipped namespace or variable type | Expression calls on `table`, `polyline`, `chart`, `display`, `size`, `position` after typed dispatch; point constructors and polyline `new`/`delete` return earlier | G | A declared operation and its result or effects. In particular, `table.new` needs a table reference. |
| C `_visit_func_call`: bare `SKIP_FUNC_NAMES` | Bound script calls named `plotbar` or `plotarrow`; remaining built-in calls to `plot`, `plotshape`, `plotchar`, `plotcandle`, `plotbar`, `plotarrow`, `fill`, `hline`, `barcolor`, `bgcolor`, `alert`, `alertcondition` in expressions | L (bound script calls); G (remaining) | The emitter follows the analyzer's binding: it emits an ordinary script call when bound and keeps the visual path otherwise. Built-in `plot` and `hline` need reference values; void visuals and alerts need their expression-use and effect contract. |
| C `_visit_func_call`: `request.security` without a matched payload | Missing `expression`, or a payload with no matching registered expression in this context | G | The expression, symbol, timeframe and matching registration. A missing expression has no defined requested value. |
| C `_visit_func_call`: remaining `request` call | Requests without data (`economic`, `financial`, ...) in a run without the support check, which lowers each of them before codegen; recorded requests take a different path | G | The request's declared inputs, data stream and result. |
| C `_visit_color_call`: `from_gradient` without effects | The five bound arguments, positional or named. Calls with effects also yield zero after evaluating them. | G | Channel interpolation, rounding, transparency, missing inputs and equal bounds. The argument-order evidence does not measure colors. |
| C `_visit_color_call`: `new` with only its color | Imported v5 `color.new(c)`; v6 refuses this before emission | G (v5); U (v6) | The older signature and the resulting transparency. |
| E `_visit_member_access`: remaining `chart` read | Unknown `chart.<member>` in a value expression | G (guard) | A declared chart property and its value source; currently `PF-E5036`. |
| E `_visit_member_access`: remaining `timeframe` read | Unknown `timeframe.<member>` | G (guard) | A declared timeframe property and its value source; currently `PF-E5036`. |
| E `_visit_member_access`: `syminfo` lookup miss | Member outside `SYMINFO_MEMBER_MAP`, e.g. in a warned arm | G (guard) | A declared metadata property and source; currently `PF-E1081`. |
| C `_visit_func_call`: bare `barssince` | Bare call in a warned arm. Ordinary uses are rejected by the support checker. | G (guard) | A declaration for that bare name or an established script binding; the declaration of `ta.barssince` is qualified. Currently `PF-E1040`. |
| C `_visit_strategy_call`: unhandled strategy function or trade accessor | Unknown direct or nested call, including an unlisted trade accessor in a warned arm | G (guard) | A declared strategy operation or indexed getter; currently `PF-E1045`. |
| C `_visit_func_call`: remaining `timeframe` call | Unknown `timeframe.<function>(...)` in a warned arm | G (guard) | A declared conversion or predicate beyond `change`, `in_seconds` and `from_seconds`; currently `PF-E1052`. |

## Strategy variable follow-up (2026-12-10)

| Location | Construct | Status |
| --- | --- | --- |
| `codegen/visit_expr.py`, `codegen/base.py` (`_generate_cpp`) | A direct strategy member without a scalar lowering | The scalar read keeps the escaped member name as a string. `_generate_cpp` chooses `0` for its history sample. Both are open lowering gaps until the TradingView variable list can be compared. |

## Array range and slice follow-up (2026-09-25)

TradingView probes on `BINANCE:ETHUSDT.P`, 15 minutes, 2025-04-01 through
2025-04-08 used the operation's result in each order signal. An earlier
unobserved probe let TradingView eliminate the operation and was dropped.

| Operation | TradingView evidence | PineForge behavior |
|---|---|---|
| Primitive `array<float>` slice, then write through slice and source | 32/32 entries signal `both-alias`; covered tape SHA-256 `fbd83309262bfd1a8a06e8f3cc82228fad1b1358b03b135b200246d5f4cfb7c0` | The same source run against the built engine signals `no-alias`. Both syntax forms emit a located warning in `transpile_full` / `transpile_json`. |
| `array.fill(a, 9, 2, 1)` on `[1,2,3]` | 32/32 entries signal `123` (no-op); covered tape SHA-256 `83243e37dd66678e1b9127baac2ba42ef74815d31097c0c2095a08efffca575e` | Guarded no-op, without invalid STL iterator arithmetic. |
| `array.slice(a, 2, 1)` | `request_error` RE10044, “Index 'from' should be less than index 'to'.” | Runtime error with the same message. |
| Negative `index_from` or `index_to` in `fill` / `slice` | Four observed probes return `request_error` RE10045, index `-1` out of bounds for size 3. | Both endpoints reject before iterator arithmetic; existing guard was correct. |

The slice copy remains a semantic gap. A safe alias requires a collection view
whose source storage survives slice lifetime and mutations, including source
resizing and temporary receivers. The current `std::vector` representation is
used throughout codegen, so the implementation preserves the compiling
lowering and warns at each slice call. The probe establishes that primitive elements alias
in TradingView; the earlier “UDTs only” possibility is refuted.

## request.security symbol follow-up (2026-09-25)

The support checker now indexes declarations, reads and rebinds by lexical
binding for the security symbol argument. A local `sym` inside a function no
longer taints an unrelated global `sym`; a rebind of the global inside an `if`
still disqualifies it. A TradingView probe with the local rebind and a global
chart-symbol request recorded 32/32 `chart-feed` entries (covered tape SHA-256
`8a0492f71ffc489e45c3eb80907bf796658719e2ef7efa7c0df312e8eeb28917`).

A second TradingView probe chose `BINANCE:BTCUSDT.P` in the true ternary arm
on an ETH chart and recorded 32/32 `alternate-feed` entries (covered tape
SHA-256 `a9aa27e13b64260eba08cafec3e345ddc7e06f378f5c6b94e5f6955eb32abaf3`).
The generated security evaluation has no alternate-symbol feed. The checker
therefore tests *both* ternary arms, including arms reached through aliases,
and warns when any path can select another symbol. It preserves previously
accepted scripts and their current-symbol lowering; an unconditional alternate
symbol remains rejected. A legacy bare-name admission that lexical resolution
finds unsafe also remains accepted with a warning. These approximations
remain semantic defects to fix while preserving compilation.

The 314 public corpus strategies all still transpile, and their emitted C++
hashes are unchanged. There is no public TU or public trade tape to regrade
for this change; the changed behavior is diagnostic or accepts a formerly
over-rejected source.

## Types in a map and a matrix

A map and a matrix hold every type that an array holds: a number, a bool, a
string, a color, a drawing, a `chart.point`, a table, and an enum or a record
that the script declares (`pineforge_codegen/codegen/value_types.py`). A key is
a string, a number, a bool, a color or an enum. A collection stores a table
as a numeric handle when the script observes table identities. A map or a matrix of
collections stays refused.

## Map values of a user-defined type

`map.new<K, T>()` and the type hint `map<K, T>` accept a declared record
type `T`, including with string and integer keys. The value stored in the
map is the record's nullable handle. A `get` and a `put` therefore do not
copy the fields. On rollback the map restores its entries, including keys
that shared a handle. The owning arena restores fields on the same objects
and discards objects created since the checkpoint. This requires
[engine support for reference values](https://github.com/pineforge-4pass/pineforge-engine/pull/1573).

`tests/fixtures/udt_shapes_tv/ushape_map_values.pine` exercises both key
types. `tests/test_e2e_udt_shapes.py` also compares fill recalculations
with a strategy that keeps the key bindings and fields in primitive maps.
That comparison uses synthetic bars; it is not a TradingView recording.
