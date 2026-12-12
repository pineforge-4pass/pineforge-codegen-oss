# Codegen coverage gaps — running follow-up list

Follow the [emission invariant](../AGENTS.md#emission-invariant) for translator
changes. The historical acceptance of defensive placeholder fallthroughs below
is superseded; an upstream check does not authorize a placeholder in the emitter.
Existing placeholders are open defects, even behind an upstream refusal.
Preserve compilation for TradingView-valid scripts that already transpile
and compile while implementing their semantics, as the invariant requires.

> **Historical record.** Each section below is dated and describes the tree of
> its date, not `main`. The Phase B audit ran on 2026-05-28, before the first
> public release, so its `file:line` references point into that tree. Since
> then, `color.from_gradient` has become a visual-only stub that transpiles
> with a warning (it is no longer rejected), and the 2026-09-25
> `request.security` follow-up is superseded: a request of another symbol
> whose value can reach a trade now reads the feed a requests manifest pins for
> it or stops the run where its value is read (one that reaches only plots,
> alerts, tables or logs lowers to `na` with a warning), and a `?:` symbol that
> can reach a trade registers the symbol the run computes (see `CHANGELOG.md`,
> "Libraries and requests for outside data"). `AGENTS.md` describes the current
> support contracts.

Tracks fallthrough paths in `pineforge_codegen/codegen/visit_call.py` and
`pineforge_codegen/codegen/visit_expr.py` that emit a literal `"false"` /
`"0"` / `"na<double>()"` for an unrecognized construct, and whether the
analyzer (`support_checker.py`) already rejects the construct before
codegen ever sees it.

The historical audit counted a gap only when **both** were true:

1. The fallthrough is reachable from a valid Pine v6 construct.
2. The fallthrough produces silently-wrong behavior (not a defensive
   sentinel that the engine ignores).

The audit treated a fallthrough behind an analyzer refusal as a defensive
safety net. Under the emission invariant, such a fallback must raise an
internal error that becomes a located refusal instead of emitting a value,
subject to the invariant's non-regression precedence.

## Status — 2026-05-28 (end of Phase B)

The historical audit reported no additional gaps beyond those it closed.
That conclusion used the narrower criteria above; it does not close the
defensive-placeholder defects identified below.

### Audit method

Ran `grep -n 'return "false"\|return "0"' pineforge_codegen/codegen/visit_call.py pineforge_codegen/codegen/visit_expr.py`
and triaged each of the 34 matches against the analyzer's rejection
tables (`HARD_REJECT_FUNC`, `HARD_REJECT_NAMESPACE`, `NOT_YET_FUNC`,
`UNSUPPORTED_BARE_FUNCS`, `UNSUPPORTED_NAMESPACES`,
`UNSUPPORTED_MEMBERS`, `UNSUPPORTED_NAMESPACE_VARS`,
`SUPPORTED_TIMEFRAME_FUNC`, `SUPPORTED_SYMINFO`, `SUPPORTED_MATH`,
`SUPPORTED_STR`, `SUPPORTED_TA`, `SUPPORTED_ARRAY`, `SUPPORTED_MAP`,
`SUPPORTED_COLOR_CONST`, `SUPPORTED_COLOR_FUNC`, `SUPPORTED_LOG`,
`SUPPORTED_RUNTIME_FUNC`).

### Triage summary

The locations are those of the 2026-05-28 tree; the status column was
updated on 2026-12-10. `tests/test_emitter_refusals.py` pins each refusal
named below except five: `tests/test_codegen_fallthrough_guards.py` pins
the refusals of an unknown `timeframe.*` or `syminfo.*` member, a bare
`barssince(...)` and a generic `strategy.<unknown>(...)`, and
`tests/test_emitter_unknown_member_refusals.py` pins the refusal of an
unknown named color in analysis and in emission.
`tests/test_emitter_placeholder_returns.py` inventories literal returns and
mapping defaults in the two visitors and the color literal helper. It counts
both arms of returned conditional expressions, including values followed
by a C++ comment.

| Location | Construct | Status |
|---|---|---|
| `visit_expr.py:140` | `ColorLiteral` → `"0"` | Valid color literals lower to int64 constants. A zero substituted for a malformed literal is a placeholder defect. |
| `visit_expr.py:218` | `strategy.short` → `"false"` | Known enum constant. |
| `visit_expr.py:288` | `strategy.fixed` → `"0"` | Known qty-type constant. |
| `visit_expr.py:339` | `chart.is_*` non-standard chart types → `"false"` | Correct semantics (batch is always standard OHLCV). |
| `visit_expr.py:340-345` | `chart.<unknown>` → `raise ValueError` | Refused with PF-E5036 at the read. |
| `visit_expr.py:371-372` | `timeframe.isticks` → `"false"`; other `timeframe.*` → `"0"` | The known `isticks` branch describes batch data; an unknown member is refused with PF-E5036 at the read. |
| `visit_expr.py:385,388` | `barstate.isrealtime` → `"false"`; other `barstate.*` → `"false"` | The known historical-bar value is separate from the unknown-member catch-all, which is a placeholder defect. |
| `visit_expr.py:396,405,412,417,423` | `backadjustment.*`, `settlement_as_close.*`, `adjustment.*`, `dayofweek.*` catch-alls | Known constants have defined values; unknown-member defaults are placeholder defects. An engine accepting an int does not establish Pine semantics. |
| `visit_expr.py:443` | `session.<unknown>` → `"false"` | Known members being enumerated does not justify a value for an unknown member. The catch-all is a placeholder defect. |
| `visit_expr.py:448` | `syminfo.<unknown>` → `"0"` | Refused with PF-E1081, the support checker's code, at the read, including in a switch arm, where the checker only warns. |
| `visit_expr.py:459` | `color.<unknown>` → `"0"` | A read outside the Pine v6 named color palette is refused at the start of the read with PF-E5036, in analysis and, when the support pass is bypassed, in emission. `tests/test_input_color_manifest.py` pins the palette equal to an independent reference. |
| `visit_expr.py:461` (historical audit) | Legacy visual namespace fallbacks → `"0"` | Inventoried size, position, line/label style and shape constants now use typed string values from `builtin_constants.py` before these fallbacks. Remaining missing value lowerings are defects; rendering omissions do not justify substituting zero for a value. |
| `visit_expr.py:484-507` | `strategy.oca.<unknown>`, `strategy.direction.<unknown>`, `strategy.commission.<unknown>`, `strategy.closedtrades.<unknown>`, `strategy.opentrades.<unknown>` catch-alls | Known enum values do not define unknown members. The catch-all defaults are placeholder defects. |
| `visit_call.py:357` | `map.<unknown>(...)` → `"0"` | Refused with PF-E1057 at the call, including in a switch arm, where the support checker only warns. |
| `visit_call.py:404` | `array.<unknown>(...)` → `"0"` | An unknown function is refused with PF-E1056, including in a switch arm. A method called without its required array is refused; `array.copy` has its own receiver diagnostic. Named receivers with matching argument slots use the positional lowering. `array.new_color` uses the color array constructor. `array.new_table` and a keyword call that still binds no array retain the placeholder. |
| `visit_call.py:411-414` | `SKIP_NAMESPACES`/`SKIP_VAR_TYPES`/`SKIP_FUNC_NAMES` → `"0"` | A bare call bound to an emitted script function uses that function. Built-in visual results still need their own value lowering. |
| `visit_call.py:664,689` | `timestamp()` with 0 or 1 positional args → `"0"` | No placeholder remains: the current tree lowers the overloads, the string overload included, and refuses a call without year, month and day or with a date string it cannot read (PF-E5027 to PF-E5030). |
| `visit_call.py:693` | `barssince(...)` → `"0"` | A bare call is refused with PF-E1040, the support checker's code and hint, at the call, including in a switch arm, where the checker only warns. |
| `visit_call.py:809-815` | `timeframe.<unknown>(...)` → `raise ValueError` | Refused with PF-E1052 at the call, including in a switch arm. |
| `visit_call.py:1057` | `strategy.opentrades.exit_time(idx)` → `"0"` | TradingView declares the exit accessors on `strategy.closedtrades` only: every `strategy.opentrades.exit_*` call is refused with PF-E1044, including in a switch arm. An unknown trade accessor, which read the trade's profit, is refused with PF-E1045. |
| `visit_call.py:1088` | Generic `strategy.<unknown>(...)` → `"0"` | Refused with PF-E1045 at the call, including in a switch arm, where the support checker only warns. |
| `visit_call.py:1096-1109` | `color.new/r/g/b/t/rgb/from_gradient` with missing args → `"0"` | A call that leaves a required parameter without an argument is refused with PF-E2025, as is the cast `color()`; an unknown `color.*` function is refused with PF-E1053. The one-argument `color.new` of a v5 library and the transparent-black approximation of `color.from_gradient` remain open gaps. |

### Conclusion

The historical audit closed the reachable fallthroughs it identified with
analyzer checks. Its remaining known-constant branches are distinct from
defensive placeholders and missing visual lowerings. The latter remain
defects under the emission invariant, even if an upstream check blocks them
or the engine ignores the result.

Two `raise ValueError` guards (`visit_call.py:812`, `visit_expr.py:342`)
were added to expose internal failures. Those errors still need conversion
to located refusals where the emission invariant permits refusal.
(2026-12-10: both are now located refusals, PF-E1052 and PF-E5036. So
are the four guards that an older test pinned to `ValueError`: an unknown
`timeframe.*` member (PF-E5036), an unknown `syminfo.*` member (PF-E1081),
a bare `barssince(...)` (PF-E1040) and a generic `strategy.<unknown>(...)`
(PF-E1045).)

The audit's original conclusion of no further work does not resolve these
defects or authorize new refusals of TradingView-valid, compiling scripts.

### Array calls and remaining emitter gaps

`array.new_color(size, initial_value)` uses the same packed color elements,
missing fill and argument binding as `array.new<color>`. The frozen TradingView
function inventory in `tests/test_official_surface.py` lists the named
constructor. `tests/test_array_new_color_fill_and_na_size.py` compares the
two spellings and checks the emitted element type.

For an array namespace call, the receiver's slot is `id`, or `id1` for
operations on two arrays. Where the supplied arguments bind, the receiver
and the other arguments reach the positional lowering in parameter order.
The positional and named forms of `array.copy` already had a receiver
binder. An empty result from keyword binding is still a gap: parameter
names not established for a lowering need a reference signature or a
TradingView example before a missing receiver can be diagnosed.

| Construct | What remains to establish or implement |
| --- | --- |
| A declared record named `syminfo` | The support checker reads `syminfo.factor` as a namespace member. The analyzer also checks declarations of objects named like builtin namespaces. A TradingView compile result for the declaration and an observed field read are needed. |
| A record named `xloc`, `yloc` or `extend` in a drawing call | The coordinate and extension helpers select literal modes from the spelling. A TradingView example must establish which declarations are legal and the mode chosen from the record's field. |
| A declared function named `barssince` | The checker and emitter refuse the bare call. The declaration of `ta.barssince` does not establish whether a script can declare and call its own `barssince`. A corpus example or capture of that call is needed. |
| Unlisted `barstate`, `session`, `adjustment`, `backadjustment`, `settlement_as_close`, `dayofweek` and `order` members | Keep the existing defaults. A lowering needs a reference declaration and value; a refusal needs evidence that the member is invalid. The runtime tables and captures for known members do not establish either for an unlisted member. |
| Unlisted nested `strategy` members | The same requirement applies to `strategy.oca`, `strategy.direction`, `strategy.commission`, `strategy.opentrades` and `strategy.closedtrades`. The inventory of callable accessors does not give values to member reads. |
| Unlisted `line`, `box`, `label`, `table`, `polyline`, `size` and `position` members | The known style values do not define missing ones. A reference value or a capture of the read is needed. |
| Visual calls used in an expression | The expression needs a value for the visual object or plot reference. Skipping a drawing does not supply its handle. |
| `table.all`; `array.new_table` | The former needs the engine's live table collection; the latter needs storable table handles. |
| A table field in a user-defined record | The backing record omits the field and a read emits zero. It needs a storable engine table handle. |
| `color.from_gradient` | Argument evaluation is covered separately. Correct channel values need a reference for interpolation or a capture observing the result, including transparency and missing inputs. |
| Malformed color literal | The color literal helper returns zero when it cannot decode the digits. A TradingView compile result, and the value if accepted, are needed. |
| One-argument `color.new(c)` in an imported v5 library | Need a reference signature and result or a capture of the library call. |
| Unlisted `display` member | The host value is that of `display.all`. A reference inventory or a capture of the member is needed. |
| Unlisted `barmerge` member | The fallback shares the off value. The measured on and off constants do not establish the result for another member. |
| Trade accessor without a trade number | The fallback reads trade zero. The accessor registry names `trade_num`; the missing-argument path still needs a located diagnostic against that signature. |
| `ta.*` function with no lowering | The fallback emits `na` with a comment. Bind the declared function to its calculation or diagnose a call the reference excludes. |
| `syminfo.*` function with no lowering | The fallback emits `na` with a comment. A declaration and metadata source, or evidence for a located refusal, are needed. |
| `request.security` without a registered call; other `request.*` calls without a lowering | The first needs the requested expression and context at registration. Other calls need the data source and result defined by their own request contract. |

## Fall-through sites after real lowering (2026-12-11)

`E` is `pineforge_codegen/codegen/visit_expr.py`, `C` is `pineforge_codegen/codegen/visit_call.py`.
`L` means the value has a source; `G` means the remaining form lacks an established lowering;
`U` means the indicated form cannot get there. “Unlisted” means any suffix left after the
named cases in that row, not a claim that Pine declares such a suffix. A warning in a
non-default switch arm can let a spelling reach the emitter. The last six rows are guards:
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
| E `_visit_member_access`: `SKIP_NAMESPACES` | `table.all` and unlisted `table`, `polyline`, `size`, `position` members. `chart` and `display` dispatch earlier; `polyline.all` is refused earlier. | G | A live table collection for `table.all`; member declarations and values for the other reads. |
| E `_visit_member_access`: `order` lookup default | Members other than `ascending`, `descending` | G | A declared sort direction, not the string for `ascending`. |
| E `_visit_member_access`: nested `strategy.oca` miss | Members other than `none`, `cancel`, `reduce` | G | A declared order-group constant and value. |
| E `_visit_member_access`: nested `strategy.direction` miss | Members outside `STRATEGY_DIRECTION_VALUES` | G | A declared direction constant and value. |
| E `_visit_member_access`: nested `strategy.commission` miss | Members other than `percent`, `cash_per_order`, `cash_per_contract` | G | A declared commission constant and value. |
| E `_visit_member_access`: remaining nested `strategy` read | Other `strategy.<group>.<member>` reads, including bare trade accessors; `closedtrades.first_index` and `opentrades.capital_held` already return earlier | G | A declared property and value. The accessor signatures describe calls with an index. |
| C `_visit_func_call`: array method binds no nodes | All-keyword calls to `ARRAY_METHODS` for which both binders leave the receiver empty. A checked-method binding error, zero arguments or a failed `copy` binding takes another path. | G | Reference parameter names and optional slots for the method. Positional templates alone do not specify keywords. |
| C `_visit_func_call`: `_UNLOWERED_ARRAY_FUNCTIONS` | `array.new_table` in a warned arm | G | A typed table reference that an array can store and initialize. |
| C `_visit_func_call`: skipped namespace or variable type | Expression calls on `table`, `polyline`, `chart`, `display`, `size`, `position` after typed dispatch; point constructors and polyline `new`/`delete` return earlier | G | A declared operation and its result or effects. In particular, `table.new` needs a table reference. |
| C `_visit_func_call`: bare `SKIP_FUNC_NAMES` | Bound script calls named `plotbar` or `plotarrow`; remaining built-in calls to `plot`, `plotshape`, `plotchar`, `plotcandle`, `plotbar`, `plotarrow`, `fill`, `hline`, `barcolor`, `bgcolor`, `alert`, `alertcondition` in expressions | L (bound script calls); G (remaining) | The emitter follows the analyzer's binding: it emits an ordinary script call when bound and keeps the visual path otherwise. Built-in `plot` and `hline` need reference values; void visuals and alerts need their expression-use and effect contract. |
| C `_visit_func_call`: `request.security` without a matched payload | Missing `expression`, or a payload with no matching registered expression in this context | G | The expression, symbol, timeframe and matching registration. A missing expression has no defined requested value. |
| C `_visit_func_call`: remaining `request` call | `economic`, `quandl`, `seed` or unlisted requests admitted in a warned arm; recorded or explicitly lowered requests take a different path | G | The request's declared inputs, data stream and result. |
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
