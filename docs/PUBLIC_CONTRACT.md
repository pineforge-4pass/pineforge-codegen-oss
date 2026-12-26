# Public contract for 1.0

The supported Python/JSON contract began in 1.0.0; the sections below identify
later additions. This revision includes the 1.6.1 pair (2026-10-18).

Text marked **since 1.5.0** describes diagnostic additions that 1.4.0 and
earlier releases do not have: the `note` severity, the `user_message` template
and the eleven codes that became notes.

## Numeric conversions

Supported numeric conversions preserve missingness in the original type:
an integer `na` becomes floating `na` when a float destination consumes it.
Integer arithmetic propagates missing operands before a numeric conversion.
Consumed `if`/`switch` selections with both a value arm and a void arm report `PF-E5088` at the selection; statement selections, implicit missing arms and uniformly value or void arms retain their policy, and requested void selections keep `PF-E3102`.

## Identifiers in generated C++

Each Pine user-defined type has a handle struct named `pf_safe_<name>` in the
global `pfudt` namespace. Type references use the fully qualified name
`::pfudt::pf_safe_<name>`, so user types avoid engine names without a reserved
name list. For example, the Pine type `report` is referenced as
`::pfudt::pf_safe_report`.

The following escape rules still apply to other Pine names, including class
members.
Legal Pine identifiers that collide with C++ keywords, engine names or emitter
temporaries are escaped in generated C++; they remain valid Pine names. The
existing `pineforge_codegen.codegen.CPP_RESERVED` export contains the explicit
reserved names. `_safe_name` also escapes emitter temporary patterns and
allocates a distinct name when the script already uses the preferred escape.
An identifier that does not collide keeps its spelling.
Generated state members, helper types and unallocated numbered member families
use the same escape rule, including locals of requested helpers.

`bar` and `HUGE` use the existing C++ escape; unique input titles keep their
Pine spellings. Repeated input titles use the ordinal override keys described
under "Input manifest and override keys".

The imported engine names `report`, `report_sink`, `report_sequence`, `source`,
`native_calendar`, `pine_color`, `RunFailureCode`, `RunFailureInfo`, `QtyType`,
`CommissionType`, `XLoc`, `YLoc` and `normalize_timezone_for_posix` are reserved
because `using namespace pineforge;` brings them into unqualified lookup.
These names live in `codegen/helpers.py`'s
`CPP_EMITTER_NAMES`, which also reserves the generated C export
`strategy_reads_trade_history`. A Pine function of that name uses
`pf_safe_strategy_reads_trade_history`; the export keeps its public spelling.
The same set explicitly reserves the exports `strategy_create`,
`strategy_create_checked`, `run_backtest`, `run_backtest_full`, `strategy_free`,
`report_free`, `strategy_set_input`, `strategy_set_override`,
`strategy_set_magnifier_volume_weighted`, `strategy_set_input_checked`,
`strategy_set_override_checked` and `run_backtest_full_checked`. Pine identifiers
use `pf_safe_<name>`; these exports keep their public spellings.
`CPP_STANDARD_MACROS` reserves `PINEFORGE_HAS_TRADE_HISTORY_POLICY_V1`, so a Pine
variable of that name uses `pf_safe_PINEFORGE_HAS_TRADE_HISTORY_POLICY_V1`
instead of expanding the engine's feature macro in a declaration. It also
explicitly reserves `PINEFORGE_HAS_SYMBOL_SECURITY_EVAL_V1`, using the same
`pf_safe_` escape for a Pine identifier.
`codegen/host_members.py`'s `HOST_MEMBER_NAMES` separately reserves the public or
protected host members the emitter spells, including
`set_trade_history_streamable`, inherited from `BacktestEngine`. All three sets
feed the existing `CPP_RESERVED` export; no new reserved-name API is introduced.

Since the 1.7.0 trade-history policy addition, generated libraries export
`int strategy_reads_trade_history(void)`: `1` means the emitted code reads
closed-trade rows, and `0` means no such read was emitted. A closed-trade count
alone does not require those rows. For a non-reader, the constructor calls
`set_trade_history_streamable(true)`; a reader emits no policy call.
The order-shapes receipt's `host_reads` therefore includes the setter only for
non-readers. Older generated libraries can lack the export; its absence does
not establish that the script is a non-reader.

## Value lowering

Translation also preserves these value contracts:

- A chart TA constructor argument that shadows a global constant or input follows its lexical binding. A call of `ta.percentile_nearest_rank` keeps a buffer of its own; one inside an `if` appends only when it runs, and no tape pins that conditional shape. `PF-E5092` is the refusal for a series length of a `ta.*` function that has a series class (`ta.sma` and the ones named below), where such a call is still refused; its message names the function and says that TradingView accepts the call. A value that changes from bar to bar where an indicator takes one for the whole run, such as the length of `ta.ema`, the `mult` of `ta.bb` or the `offset` of `ta.linreg`, is refused at the value with `PF-E2080`, as TradingView refuses it. `PF-E5009` keeps the plain wording, which makes no claim about TradingView, for a length that isn't shown to change and that no class takes, such as one made of `strategy.equity`. A call of `ta.highest`, `ta.lowest`, `ta.highestbars`, `ta.lowestbars`, `ta.sma`, `ta.wma`, `ta.vwma`, `ta.alma`, `ta.linreg`, `ta.bb`, `ta.bbw`, `ta.stdev`, `ta.variance`, `ta.dev`, `ta.range`, `ta.median`, `ta.mode`, `ta.percentrank`, `ta.percentile_nearest_rank`, `ta.percentile_linear_interpolation`, `ta.correlation`, `math.sum`, `ta.stoch`, `ta.cci`, `ta.mfi`, `ta.mom`, `ta.change`, `ta.roc`, `ta.cmo`, `ta.wpr`, `ta.cog`, `ta.rising`, `ta.falling`, `ta.pivothigh` or `ta.pivotlow` whose length or strengths the script computes on each bar, a call of `ta.stdev` or `ta.variance` with such a `biased`, and a `ta.vwap` bands call with such a stdev multiplier, is lowered to the function's `pineforge::source::Series*` class of the paired engine (`pineforge/source/pine_ta_length.hpp`, `pine_ta_series_ma.hpp`, `pine_ta_series_stats.hpp`, `pine_ta_series_osc.hpp`). It is so wherever the call stands: on the chart, in a loop, inside `request.security`, in a function that receives the length from its caller, and with a length that reads a script-level `var`.
- A constant-expression input default can size a TA constructor; runtime resets still read the input getter. A TA call takes the length that its own line reads, also where a later line changes the variable, on the chart and in `request.security`. Where a request can't know the value of its line, `PF-E3107` refuses the length and `PF-E3106` the flag. `PF-E3042`, which refused every length made of a variable that the request keeps, is retired: the code stays in the catalog and is no longer emitted.
- `line(na)`, `box(na)` and `table(na)` produce the same missing handles as typed declarations initialized with `na`.
- Literal `na` in emitted strategy string slots uses the host's empty-string sentinel, including `from_entry`, `id`, `comment` and `oca_name`.
- Array bindings from helper tuple destructuring retain their element type for built-in method lowering.
- `request.security` whose expression gives an object of one of the script's own types, by the type's constructor, a variable, a function or a choice, gives the chart an object whose fields are worked out on the requested bars, also as a part of a tuple; until the first value the object is `na` and its fields read `na`. What the script writes into a field of the object, or of an object inside it, stays there until the request's next value. An array of such objects comes to the chart the same way. `request.security_lower_tf` of such an expression gives a list of objects, one for each finer bar. See [Support contracts](reference/support-contracts.md#support-contracts).
- An array that `request.security` gives is `na` until the request's first value and, with gaps, on each bar without a new one, wherever the script asks `na()` of it. It can be read there as an empty array.
- `array.new<T>(size, ...)` and its supported typed aliases create an empty
  array for an `na` size, and execution continues. Invalid sizes other than
  `na` stop the run.
  See [Array constructor sizes](reference/support-contracts.md#array-constructor-sizes).
- `array.slice` gives a window on the array that it is taken from, whatever that
  is: a variable, a part of a tuple, a row in a loop over a matrix, a field, a
  choice or a function's result. An element that is set through one of the two
  shows in the other, and what the window adds or removes comes into the array
  or goes from it there. `PF-W5003`, which warned of a copy, is retired: the
  code stays in the catalog and is no longer emitted.
- `strategy.default_entry_qty(fill_price)` lowers to the engine strategy host's query `default_entry_qty(price)`, the order size the default quantity settings give at that price; it needs a paired engine whose strategy host provides the query. The calls TradingView refuses are refused: no price, a second price, a price given both by position and by name, an unknown argument name (`PF-E1088`), and a string, bool, color or collection price (`PF-E2095`, only for a type that is known). `PF-E5084`, which refused every call until the host had the query, is retired, and so are `PF-E2083` to `PF-E2086`, which named the four kinds one by one: the codes stay in the catalog and are no longer emitted. An entry with omitted `qty` keeps engine default sizing.
- An `if` or `switch` value reassigned to a Series updates the current slot in each selected branch.
- Every declaration of a scalar, an object or a drawing whose history is read keeps a buffer of its own, whatever its name and wherever it stands: in the script's body, a function, a method, an `if`, a loop's body or a `switch` arm, from a tuple, set by an `input` call or as a parameter, and also where its initializer reads the script's variable of its name. Each written call of a function or a method has its own buffers. A buffer's type follows its declaration, not another one of its name. The history of a declaration goes by the chart's bars wherever it stands: a bar that skips its block or its function shows the value given last, and in a loop's body it keeps one value for each bar, the last one. A call or an expression with a history mark, `f(x)[1]` or `(a + b)[1]`, is such a variable of the block its statement stands in, and is worked out whenever that block runs, also behind `and`, `or` and `?:`. Where declarations share a name, the generated C++ gives a history a private name; messages and input keys show the name the script wrote. That holds for a `var` too, in a block or a method beside a variable of the script and where a map has its name, and for a parameter beside a `var` map of its name in another function. `PF-E2007`, `PF-E2008`, `PF-E2009` and `PF-E2031`, which refused such scripts, are retired: the codes stay in the catalog and are no longer emitted.
- A variable that holds one constant for the whole run, a `var` that is never written again too, is that constant wherever it is read. So `c[1]` in a block is such an expression: `na` for the bars before the first that ran the block, and the constant from then on, also for bars that the block skipped. At the script's top level it is the constant for every bar from the first on.
- An array, a matrix and a map have a history by the same rule. `m[1]` is a copy that can only be read: what the variable held when the bar before ended, a map's keys included. A call that changes it stops the run. `(a[1])[1]` is what `a[1]` was on the bar before; a second bracket straight after the first one, `a[1][0]`, is refused with `PF-E6083`, as on TradingView (CE10156). `str.tostring(a[1])` writes the whole array or matrix as that bar left it, and so does `str.format()` with an array; where there was none yet, that stops the run, as any other call on an array or a matrix that is `na` does. It makes no difference what reads the copy: a built-in function, `na()`, a name, a parameter with or without a type, or an arm of `?:`. An object's history is the object itself, so an array or a map in it is read as it is now. A drawing that a function gives in a tuple has a history like any other. In a request that can't run the script's lines on its own bars such a history is refused (`PF-E6062`, in a function `PF-E6067` to `PF-E6069` and `PF-E6072` to `PF-E6074`), except for what a built-in function reads of an array whose lines PineForge can repeat; `docs/reference/support-contracts.md` names such requests. A function whose parameter has no type takes maps of different types in different calls, as it takes numbers and texts. `PF-E2028` and `PF-E2029`, which refused the history of a map and of an object that holds one, `PF-E1015` and `PF-W1015`, which refused that of a drawing out of a tuple, `PF-E6011` and `PF-E6012`, which refused `(a[1])[1]`, `PF-E6030`, which refused an earlier array as the argument of a method that several types have, `PF-E6059` and `PF-E6060`, which refused a name that holds an earlier array or matrix and is read both as one and with `na()` or as a text, `PF-E6061` and `PF-E6063`, which listed the few places that took one, `PF-E6076` to `PF-E6078`, which refused that of an expression, and `PF-W2003`, which warned that `(c ? a : b)[1]` reads the present array, are retired: the codes stay in the catalog and are no longer emitted.
- Every other declaration keeps a value of its own as well, of its own type: a `var` in a block, a function or a method beside another one of its name, a block's variable beside the script's, and a variable below a parameter, a local or a loop's variable of its name. The value given to such a variable reads the one further out (`float s = s * 2`), which is unchanged after the block. A function reads the script's variable, not a block's. Where one member could not hold two of them, the generated C++ gives a private name to each but the script's own. `PF-E2010` to `PF-E2013`, which refused a block's text beside an indicator's length and drawings of one name, are retired: the codes stay in the catalog and are no longer emitted.
- One scope declares a name once. A second declaration there, plain, `var` or as an element of a tuple, is refused with `PF-E2140` on its line, as TradingView refuses it (CE10095). A function's parameters belong to the scope of its body; the body of a loop may declare the name of the loop's own variable. `PF-E2006` and `PF-E2096`, which refused some of these, are retired: the codes stay in the catalog and are no longer emitted.
- What a script gives to a place that it declares with a type has to be of a type that this place takes. PineForge refuses what TradingView is recorded to refuse, and takes every other pair as 1.16.0 did. An `int` variable takes no float, neither as its first value nor later (`int x = close`, `n *= 0.5`), a `float` one no text, a `bool` one no number as its first value and no float later (`PF-E2107`; TradingView's CE10173 and CE10083). A name without a type word has the type of its first value: after `n = 5`, the write `n := close` is refused. In `Type.new()` a `bool` field takes no number and a `float` field no bool (`PF-E2095`, CE10123); written later, a `bool` field takes no float and a `float` field no bool (`PF-E2107`). For the script's own function or method a `bool` parameter takes no number (`PF-E2095`) and an `int` one no float (`PF-E2073`). A number beside a bool in `c ? true : close` is refused (`PF-E2066`), and so is a float in one block of an `if` with a bool in another where a declaration takes its first value from the `if` (`PF-E2063`, CE10235). Write the conversion: `x != 0`, `int(x)`, `c ? 1 : 0`, `str.tostring(x)`. The types decide, not the numbers: an int divided by an int is an int, so `n /= 2` and `f(5 / 2)` are accepted and give 2.5. A decimal as the script writes it keeps its own code in an `int` declaration (`int n = 2.5`, `PF-E2045`). Taken, because no recording answers them, are a bool or a color for a number, a number for a color, an int for a `bool` field written later, a float for an `int` field, and a default of another type. Taken is a value whose type is not certain where it stands, too. Refused without a recording is what no C++ can hold: a text or a list for a number, and a number for a text as an argument, a default or the first value of a variable inside a function or a block (`PF-E2107`, `PF-E2095`, `PF-E2093`). An array, a matrix and a map take more strictly: TradingView asks there for the type of the elements (CE10123), and only whole numbers go among decimals, also as a whole matrix, a row, a column or an array. That holds for a value in `array.push`, `matrix.set`, `map.put` and the like, for the first value in `array.new<bool>(n, true)`, for what `array.includes` looks for and for a map's key (`PF-E2095`), for a list that joins another one (`PF-E2115`), and for a list that goes to a place declared with other elements (`PF-E2107`, `PF-E2095`).
- `na` has no type of its own. A name without a type cannot start with it: `x = na`, `var x = na`, an `if` or a `switch` that gives nothing else, and a function's tuple with `na` at the place of that name are refused with `PF-E2061`, as TradingView refuses them (CE10097). A function whose last value is `na` is refused with `PF-E2111` (CE10096), and `na` for a function's parameter without a type with `PF-E2112` (CE10189). Write a type in front of the name, or `float(na)`. `c ? na : na` is an int and is accepted for a name without a type. A bool takes neither `na` nor `c ? na : na`: not in a declaration, a later value, the parameter of a definition that is alone in its name, a field of `Type.new()` or a choice beside a bool (`PF-E2042` to `PF-E2044`, `PF-E2066`, `PF-E2069`).
- A literal value and a built-in constant have no history: `6[1]` and `strategy.long[1]` are refused, as TradingView refuses them (CE10167 and CE10123). A variable that holds the constant has one, and a library of version 5 may read that of the constant itself.
- A loop's own variable has no history values: `i[1]` in `for i = 0 to 5` and `x[1]` in `for x in list` are refused with `PF-E5111`, as TradingView refuses them (CE10070). The same goes for both names of `for [i, x] in list`, and for a loop over a map or a matrix. An operation on such a variable is refused as well, as `(i * 2)[1]` or `(i > 2 ? close : open)[1]`. What a call gives for it has a past: `math.abs(i)[1]` is the value of the loop's last pass on the bar before, in every pass. `i[0]` and `x[0]` are the variable itself. A variable that the loop's body declares has a history: give it the value, and read its past.
- The position, the money and the orders of the strategy belong to the chart. `strategy.position_size`, `strategy.equity` or `strategy.initial_capital` in an argument of a `request.*` function is refused with `PF-E2120`, and so is an argument that calls a function which places an order with `strategy.entry` or `strategy.order`, as TradingView refuses them (CE10059). Another value of the strategy, and one that reaches the request through a variable or a function, is taken: the request has the chart's value, and the converter reports it as `PF-W3014`. What TradingView does there is not recorded yet.
- `line.all`, `box.all`, `label.all`, `linefill.all`, `polyline.all` and `table.all` are arrays like every other one. Each reading gives a new array of the drawings that stand, oldest first. A name, a field, an argument or a result holds the list as it was when it was read: a later drawing is not in it, a `var` keeps the list of its first bar, and a drawing deleted since is `na`. Setters and deletion through an element reach the drawing. A change of the list, `line.all.clear()` too, changes that one array and no drawing. Direct `size`, `first`, `last` and `get` read the living drawings without making an array, with the normal array bounds checks. A search in a list, or in a script's own array of these drawings, compares the drawing itself, never its points. A `polyline` counts and is removed as a line is, by `max_polylines_count`, and a `linefill` by `max_lines_count`. Two lines have one linefill: a second `linefill.new` for them, whichever is named first, gives the one that stands. `line.delete` takes the linefills of its line along; a line that is removed by the count leaves them standing. A request gives no drawings: a drawing or a list of them as the value of `request.security` or `request.security_lower_tf` is refused with `PF-E2095`, and so are `sort`, `join`, `every` and `some` on an array of drawings or objects, and an array of drawings or objects handed to a parameter written as an array of another type. `PF-E5086`, which refused most uses of a list, and `PF-E5085`, which refused `polyline.all`, are retired: the codes stay in the catalog and are no longer emitted.
- `table.all` holds at most one table at each of the nine chart positions. Creating or moving a table to an occupied position displaces the previous table. Moving keeps the table's identity and creation order. `table.clear` leaves the table standing. After deletion or displacement, `na(t)` is true even for a handle saved in an earlier array.
- Authored identifiers that collide with macros defined by the audited math, limits, C++ wrapper and paired engine headers use the existing C++ name allocator; authored input keys remain unchanged.
- A call names a function and a bare name a variable, also where both have one name: `array.from(item(), item)` in a function with a parameter `item` calls the function and reads the parameter. `PF-E2003`, which refused such a call, is retired: the code stays in the catalog and is no longer emitted.
- A variable, a parameter or a loop's variable may be named `na`; outside its scope `na` is the missing value. An order that leaves out its quantity or a price takes it from the `na` that it sees, as on TradingView. Texts, flags and the share to close keep their defaults, and a name that holds no number leaves every default. A function's own variable of that name reaches an order outside the function on TradingView: `PF-E2105` refuses such a script. A script may draw a constant of that name; one that it calculates with, or that an order would read, is refused with `PF-E2106`.
- Several functions or methods may have one name, in a script and in a library it imports. A call means a definition above it that its arguments fit. Of several, one is out where another is at least as narrow for every argument, by type and by qualifier, and narrower for one: an int is narrower than a float, any type than none, a simple value than a series. Of those that are left the first in the script is meant. The word `na` goes to a number, a text, a color or a bool, where it is `false`, before any other type, and to an int before a float. A call that no definition takes is refused with `PF-E2095`, and one that passes a value of unknown type to definitions of unlike types with `PF-E5112`. `PF-E4011`, which refused a library's function with several definitions, and `PF-E4026`, which refused a library's method for a receiver type that another method of its name has, are retired: the codes stay in the catalog and are no longer emitted.

## Optional compiled execution capabilities

Availability: **since 1.2.0**, with engine `v1.2.0`'s capability extension and
the receipt-based admission policy of its live runner.

The receipt proves declarations only, not general live-versus-batch equivalence.
Its `strategy()` positional arguments follow Pine signature order independently
of batch configuration extraction. Every unresolved argument is named in
`unresolved`, a symbol that only the run knows as `request.security[N].symbol`.
Runtime-lowered unpinned request sites retain their request kind,
symbol and timeframe in `requests` with `feed: "unpinned"`, and in `unresolved`.
The original receipt alone retains conservative request/POOC/varip refusals.
From 1.3.0 on, libraries also export an independently versioned confirmed-bar receipt;
engine `v1.3.0`'s runner admits only its explicitly proven same-chart security shapes
and standalone close-only varip, not arbitrary requests or observed-tick calculation.
`process_orders_on_close=true` remains refused for every order shape and
request composition. The confirmed-bar receipt certifies no order shape.
Legacy libraries without a receipt warn and run, including their requests.
Realtime
builtins are conservatively named: `timenow` reads the bar timestamp in both
warmup and realtime, and for `last_bar_index` and `last_bar_time` a stream's
delivered endpoint differs from the completed batch's final bar. These three are
refused including display-only use (plots, labels, tables): the receipt records
their use conservatively rather than certifying that display-only code cannot
influence strategy execution.

Four flags depend on whether a bar is history: `barstate.ishistory`,
`barstate.isrealtime`, `barstate.islast` and `barstate.islastconfirmedhistory`.
The generated code asks the engine. In a backtest every bar is history, and the
last two are true on its last bar. A stream's warmup is history, too:
`islastconfirmedhistory` is true on its last bar, while `islast` isn't, because the
first new bar follows. On every new bar `isrealtime` and `islast` are true and the
other two are false.

For each of the four that a script reads, `unresolved` says where. The paired
engine's live runner takes `barstate.isrealtime (read on the chart only)`. It refuses
`barstate.isrealtime (read inside a request)`: the expression of a request may then
depend on the flag, and a requested bar doesn't have a flag of its own. That is so
when the expression reads the flag itself or through a variable, a function or a
parameter, and when the flag decides whether one of these is stored. The converter
goes by names, and an expression that handles an array, an object or the strategy's
own state counts as reading every flag of the script. So it can name a request
without need, but it overlooks none. The default values of parameters count for all
seven names.

From 1.2.0 on, generated C++ adds `strategy_capabilities_api_version()`
(version 1) and
`strategy_capabilities_receipt(handle, json, capacity, required, error, error_capacity)`.
The receipt uses the checked-settings status and buffer protocol: NULL/0 queries
return `PF_SETTINGS_BUFFER_TOO_SMALL`, `required` includes the NUL, and short
buffers return no partial JSON. Canonical JSON is emitted from `strategy()`
declarations and analyzed security/request sites, not guessed from a handle's
runtime behavior. It is immutable across settings changes and fresh/reused runs.

From 1.3.0 on, with engine `v1.3.0`, `strategy_confirmed_bar_api_version()` returns 1 and
`strategy_confirmed_bar_receipt(handle, json, capacity, required, error, error_capacity)`
uses the same immutable buffer protocol. Its JSON has `version`, `requests`
(including the expression) and `intrabar_persistence`; releases 1.3.0 to 1.16.0
also wrote `orders`, a sorted list that classified the script's order calls.
Actual emitter `foreign`/`heikinashi` flags determine
feed classification and static registration metadata resolves constant and
single-call helper clocks. Symbol `""` is a foreign-feed requirement, not chart
data. Runtime/input/mutable timeframes remain unresolved.

No new fields are added to the original receipt: old runners ignore the extra
symbols and retain their original policy. A new runner paired with an old
library without these new symbols also retains its original admission policy.
These exports add metadata only; generated trading code is unchanged.

Where the script leaves a request's timeframe to the run, for example to an
input, the library also defines `strategy_requested_periods_api_version()`, which
returns 1, and
`strategy_requested_periods_receipt(handle, json, capacity, required, error, error_capacity)`,
with the same buffer protocol. Its canonical JSON, such as
`{"periods":["60","240"],"version":1}`, has one timeframe for each of the
`requests` in the confirmed-bar receipt, in their order: the one that a live run
registered when it began. So this receipt, unlike the others, follows the inputs.
An empty text is the chart's own timeframe. `null` stands for a request that is
not registered: before the run each of them, and later one whose symbol or
timeframe the script works out bar by bar. The two older receipts stay as they
are, and `unresolved` still names each request whose timeframe is left to the run.

From 1.3.0 on, with engine `v1.3.0`, `strategy_order_shapes_api_version()` returns 1 and
`strategy_order_shapes_receipt(handle, json, capacity, required, error, error_capacity)`
uses the same checked-settings buffer protocol. Every generated strategy includes
this immutable receipt, whether closing-time order processing
(`process_orders_on_close`) is enabled or not. The declaration and constructor
settings echo describe the compiled defaults, not later input or setting overrides.

The canonical JSON contains `version`, `process_orders_on_close`, `calls`,
`entry_ids`, `host_reads`, `settings` and `unmodeled`. Each `calls` entry describes
one lowered Pine `strategy.entry`, `strategy.order`, `strategy.exit`,
`strategy.close`, `strategy.close_all`, `strategy.cancel` or `strategy.cancel_all`
site, in source order. It classifies each parameter that the call actually passes:
numeric values are default (`absent`), finite constants (`literal`), expressions
from a conservative non-missing-value allowlist (`never_na`), or potentially
missing (`maybe_na`). Text, enums, directions and IDs have separate classes.
IDs are classified without exposing their literal strings. Entry counts and
target relations include IDs from both `strategy.entry` and `strategy.order`;
they distinguish direction, shared IDs, repeated sites and exit ordering.
Loops and user functions or methods are marked `repeatable`.

Defaults are compared per lowered parameter, including the expanded optional
entry parameters. Dropped alert arguments do not affect the shape. An exit
can use its alert texts to distinguish orders. The engine can ask for those
texts during `strategy_exit_with_leg_comments` when the exit belongs to a group
and reaches its entry. `calls` lists neither the texts nor the leg comments;
`host_reads` names the host call. An omitted
`from_entry` and `from_entry=""` both target entries globally. An exit lowered as
bracket cancellation records only its cancellation parameters; the receipt does
not relax existing Pine support checks. `host_reads`
lists generated execution-member references, excluding strings and comments;
`unmodeled` names other non-read-only `strategy.*` calls, including risk rules.
For a `timeframe.change` call, `host_reads` includes `tf_change`, declared in
the engine header `include/pineforge/timeframe.hpp`.
The receipt is a static description, not an admission decision or proof that an
arbitrary order shape is supported in a live run; engine `v1.3.0` does not read it.
It changes neither the capability receipt nor the confirmed-bar receipt.

Every generated strategy library also defines `strategy_id_sites_api_version()`,
which returns 1, and
`strategy_id_sites_receipt(handle, json, capacity, required, error, error_capacity)`,
beside the order-shapes receipt and with the same checked-settings buffer
protocol, whether or not the script places orders. Its immutable canonical JSON
(sorted keys, no whitespace) is `{"strategy":{"ids":{"freshPerBar":K}},"version":1}`,
where `K` is the number of lowered `strategy.entry`, `strategy.order` and
`strategy.exit` sites that can create an order id the script computes: sites whose
`id` is not a literal string. A literal or empty `id` adds nothing, and
`strategy.close`, `strategy.close_all`, `strategy.cancel`, `strategy.cancel_all` and
drawings are never counted. A site in a user function or method counts once per
static call of that function, transitively, so a function called twice from a
function called twice counts four times. A site in a `for` loop whose start, end
and step are known when the script is translated counts once per iteration. When a
`while` or `for ... in` loop, a `for` loop with a computed bound, or a recursive
call surrounds a computed `id`, the count has no static bound and the JSON is
`{"strategy":{"ids":{"freshPerBarStatus":"unbounded"}},"version":1}`, with no
`freshPerBar` key; a count above 4294967295 is reported the same way. A loop that
holds only literal ids does not make the count unbounded. `K` is an upper bound,
not an exact count: both arms of a conditional count, a method call counts by the
method's name, and a function parameter used as an `id` counts as computed. It
counts sites per execution of the script body, not per bar: the translator cannot bound how often
the body runs on one bar, because `calc_on_order_fills` (set by the script or by a
run-time override) runs it again after each fill. A host can size its order-id
bookkeeping from `K` times the number of executions it expects, and should treat
the demand as unbounded when `calc_on_order_fills` is on. The receipt describes the compiled script
and adds metadata only: generated trading code is unchanged, and a host that does
not look for the export is unaffected.

Every generated library also defines `strategy_memory_sites_api_version()`, which
returns 1, and
`strategy_memory_sites_receipt(handle, json, capacity, required, error, error_capacity)`,
with the same checked-settings buffer protocol. Its immutable JSON states the
lists (Pine arrays) the program can hold at one time, so that a host can work out
from the script and its bars, before the run, the most memory they take. The JSON
has no whitespace, and its keys stand in this order, not sorted:

| Key | Meaning |
| --- | --- |
| `version` | 1 |
| `recalculates` | whether the declaration sets `calc_on_order_fills = true`; the program then also writes down the changes of its lists that it may have to take back |
| `lists_in_objects` | whether the script declares a type of its own. The run decides how many objects there are, so they and the lists in them have no rows |
| `longest_list` | the most elements a call gives a list when every length is a constant and no call makes a list longer, also when a run ends its arrays before that; otherwise `null`, and [the end of the run's arrays](#optional-coded-run-failures) holds |
| `longest_label` | bytes, in UTF-8, of the longest order id, `from_entry`, `oca_name`, comment or alert text; `null` when the run or an input decides one of them |
| `longest_pattern` | the same for the pattern of `str.match` |
| `session_texts_made` | whether the session handed to `time()` or `time_close()` can be a text the run makes: not a constant, not an input and not `syminfo.session` |
| `lists` | one row such as `{"bytes":8,"text":false,"var":true,"history":0}` for each list |

A row's `bytes` is the size of one element; `text` says that the elements are
strings, whose letters can take memory of their own; `var` says that the list
lives from bar to bar, with or without the word `var`; `history` is the number of
past copies the program keeps for `[]`: 0 when nothing reads a past list, the
largest constant offset plus one but at least 2, and 5001 or a larger `max_bars_back`
for an offset only the run knows. A list in a function has one row for each place that
calls the function, and a call that makes a list of its own (`array.copy(a)`,
`str.split(...)`, `matrix.row(m, 0)`) has a row too. A 0 in `longest_list`,
`longest_label` or `longest_pattern` says that the script has none. Where the
script leaves something open, the receipt states the larger demand: both arms of
a conditional count, for example. One kind of list can be longer than the end of the
run's arrays: a `request.security_lower_tf` of objects that hold arrays, matrices or
maps keeps the values of all of them, for one bar of the chart, in one list that is
none of the script's arrays. The objects made from it hold these values once more.
Generated trading code is unchanged, and a host
that does not look for the export is unaffected.

Version 1 has `version`, `declarations`, `requests`, `requirements` and `unresolved`
keys. Declarations include calculation cadence, close execution, magnifier,
standard-OHLC fill mode, limit verification, currency and clock settings. Requests
name their function, symbol, timeframe, gaps, lookahead, Heikin-Ashi transform and
feed source; one whose id can name either the plain or the Heikin-Ashi candles is
listed for each of them. Requirements name historical-only data and intrabar persistence;
nonliteral contexts remain explicit rather than silently assuming defaults.
See the paired engine's `docs/strategy-capabilities.md` for the exact schema and
live-runner refusal policy. No batch dispatch, strategy calculation, matching,
margin or numeric behavior changes.

Timeframe spellings differ by surface, and both are stable. A capability
receipt records a request's `timeframe` as the script wrote it: a literal
verbatim (`"D"` stays `"D"`, `"1D"` stays `"1D"`), anything else as its Pine
expression (`timeframe.period`, a variable's name). [Request
discovery](#request-discovery) and feed keys use the engine's spelling, in
which Pine's bare `"D"` / `"W"` / `"M"` / `"S"` are `"1D"` / `"1W"` / `"1M"` /
`"1S"` and any other text is kept. Discovery folds `literal` and `computed`
values (`pineforge_codegen.request_discovery.canonical_timeframe`); the engine
folds the requested timeframe when it looks a feed up, so a script's `"D"` and
`"1D"` read the same feed, keyed `"1D"`. An `input` timeframe's `default` and
its override are raw: fold them the same way. To match a receipt's request to a
feed, fold the receipt's literal timeframe with that rule (folding twice
changes nothing); never map a feed key back to `"D"`.

## Optional coded run failures

Availability: **since 1.4.0**, with engine `v1.4.0`.

Generated no-data/other-symbol, collection, UDT, unsupported-request and
checked-string stops carry compile-time provenance through coded helpers.
A script's `runtime.error` always selects `strategy_runtime_error`; neither
its message nor an English message copied from another failure selects a
code. Named `message` arguments are passed, and an omitted message stays empty.
`str.tonumber` evaluates its argument outside the numeric parser's narrow
catches so a run stop propagates; only numeric parsing failures become `na`.
The generated run wrappers retain inner codes. A legacy setter's first failure
latches its English and `setting_rejected` identity for subsequent begins.

The arrays, matrices and maps of a script end where TradingView's end. The caller
of a run can set another end, or none:

| Kind | End | C function of the engine | Option of `pineforge-run` and `run_json.py` |
| --- | --- | --- | --- |
| array | 100000 elements | `pf_array_elements_limit_set_checked` | `--limit-array-elements N` |
| matrix | 100000 cells | `pf_matrix_elements_limit_set_checked` | `--limit-matrix-elements N` |
| map | 50000 pairs | `pf_map_pairs_limit_set_checked` | `--limit-map-pairs N` |

0 takes the end away. A C host calls the function before it makes the strategy, and
the strategy keeps the end that it was made with. The engine ends matrices and maps.
Arrays end in the generated C++, which asks the run for the number.
When an end is not the one in the table, `strategy_get_effective_settings` names it
in `list_limits`, with 0 for none.

The call that would make an array longer than its end (`array.push`,
`array.unshift`, `array.insert`, `array.concat`, `array.new` and its typed forms, or
a longer `request.security_lower_tf` result) stops the run with
`pine_runtime_limit`, the typed arguments `{"limit":"array_elements","max":100000}`
and TradingView's words, `Array is too large. Maximum size is 100000.`, both with
the end that this run has. That is also so when the script would shorten the array
right after the call. A script whose arrays don't go beyond their end computes what
it computes without one.

A string holds at most 40960 UTF-16 units, as on TradingView, counted as
`str.length` counts them: a character outside the basic plane, such as an emoji,
is two. Whatever would make a longer one (`+`, `+=`, `str.repeat`, `str.replace`,
`str.replace_all`, `str.format` or `array.join`) stops the run with
`pine_runtime_limit`, the typed arguments `{"limit":"string_length","max":40960}`
and TradingView's words, such as `String is too long 40961, max allowed length is
40960.`; `str.repeat` has words of its own. A string that comes from outside the
script, such as an input or the name of a symbol, and one that `str.format_time`
writes are taken as they are, and only the first longer one made from them stops
the run. A script whose strings stay at or under 40960 units computes what it
computed before.

The paired engine provides `strategy_get_last_error_code` and
`strategy_get_last_error_args` beside `strategy_get_last_error`; its run harness
adds `code` and typed `args` beside failure `error`. An empty English message
does not make the run successful or authorize use of its partial results.
Without the feature, generated shims retain the legacy exceptions and English.
This is a runtime failure channel, distinct from the `CompileError` and
`diagnostics` contract of transpilation. Regenerate and relink for the new pair;
C ABI version 4 alone does not authorize reusing a 1.3.0 strategy library.

The paired 1.4.0 harness uses the checked settings API for generated libraries;
the 1.3.0 harness used the legacy setters. Some requests that previously
returned success now fail before execution: a shared `Period` key set to `"7"`
is `setting_rejected` with reason `ambiguous_key`, textual color `"color.blue"`
is `expected_integer`, and `"15"` outside choices `[10, 20, 30]` is
`invalid_input_option`. The 1.4.0 color manifest's `string` type and Pine-spelling
default did not describe the native setter's packed-integer encoding. Current
manifests use `type: "color"` with a packed integer default, as defined under
[Input manifest and override keys](#input-manifest-and-override-keys). Validate
presets against the compiled settings, including types, bounds and options;
the checked path also refuses unknown keys and invalid numeric, boolean or
enum values. An input with `supported: false` rejects a supplied value with
`setting_unsupported`; leave it at its compiled default.

These examples do not imply that every invalid request used to succeed.
`initial_capital="abc"` and `initial_capital="-1"` already failed on 1.3.0;
the paired engine now reports `setting_rejected` with
`expected_finite_decimal` and `value_below_minimum`, respectively.
`setting_rejected` is catalog class `input`; `setting_unsupported` is class
`unsupported`. A deliberate `runtime.error` is `strategy_runtime_error`,
class `strategy`. The installed engine entrypoint returns exit 4 for all
three codes: exit 4 alone does not select a billing or refund decision.

## A report belongs to the call that returned it

Availability: **since 1.5.0**, with engine `v1.5.0`. This is the contract of a
report fix in the paired engine. The report fix
itself changes neither the generated C++ nor the transpiler's Python and JSON
contract: the wrappers still run the strategy and then ask the engine for its
report.

A generated `run_backtest` and `run_backtest_full` run the strategy and then
ask the paired engine for its report. The engine hands out the rows of the
attempt that call began. For a call that did not begin (a bar array or run
option it rejects, a handle that is not Ready, a calendar or timezone refusal,
a begin over a live stream) it hands out the empty report instead: every array
`NULL`, every count 0, overwritten and never freed. The report never answers a
refused call with the rows of an earlier run. A refused call on a fresh handle
already read empty; the rule extends that to a handle that has run before.

A refusal records its cause on the failure channel, `strategy_get_last_error`
(text) and `strategy_get_last_error_code` (code), and most refusals also set
`strategy_last_run_status` to 1. Not all do. A call the engine refuses before it
admits the begin writes the text and the code and leaves the run status as it
was: a bar array whose open, high, low or close is not finite (the source host
that a generated strategy derives from validates the array first) and a
repeated stream begin on a stream that is already realtime are two. A rerun on
a handle whose last run completed then reads status 0 together with a non-empty
error, the same status that the settings extension below calls "completed" for
an ordinary batch preparation failure. Read the error text, the error code
**and** the run status after every run. The run failed when the text is
non-empty, the code is non-empty, or the status is 1. The status alone misses
the refusals that leave it at 0, and the report alone does not tell a failed run
from a completed one. The paired engine's run harness applies this rule.

What a refusal does to the handle depends on why the call was refused, and the
report fix changes none of it. A begin on a Completed, Failed or unconfigured
handle, and a rejected bar array or run option, leave the lifecycle, the run
identity and the retained rows as they were. A calendar or timezone failure
inside the begin itself comes after the consumed run-number high-water moved
and fails the lifecycle; a calendar or timezone parse failure at configure time
comes earlier, fails the lifecycle there, and leaves the high-water where it
was. A batch begin over a live stream, or a begin made from a callback, is a
contract failure that latches Failed, so the stream cannot be driven on
afterwards, although its snapshot stays readable. A repeated stream begin on a
stream that is already realtime is the exception: the engine refuses it before
it admits the begin, latches nothing, and the stream stays running.

A run that began owns its rows whatever became of it: a completed report and the
partial rows of a run that began and then failed are handed out as they are, and
the failure is on the same channel. The engine's explicit stream snapshot,
`strategy_stream_fill_report`, asks for the rows' own owner. A live stream's
rows survive a batch call refused over it, which itself reads empty, and the
batch reader stays empty after the snapshot until the next run call. When no
live attempt owns rows (a refusal with nothing running) the snapshot is the
empty report. A run call made from inside a running run's callback reads empty
in the same way, while the outer run, which began, hands out its own rows when
it ends. The snapshot returns 0 when it wrote its output and -1 for a NULL
handle or output and for an exception contained at the C boundary. In that
case the output may hold the arrays built before the exception, so pass a
zero-initialized `pf_report_t` and release it with the library's `report_free`
(the engine's `strategy_native_report_free_v1` for a host that links the kernel
archive on its own) whatever the result.

Recorded outputs (`strategy_outputs_*`), on an engine that provides them, keep
their own record, the last run that began, and their own documentation. The
rule above does not cover them and this section does not change them. Engine
`v1.4.0` does not provide them.

This needs an engine release that carries the report gate: the first release
that contains this change. Against an older engine, a rerun on a reused handle
can return the previous run's rows together with the refusal, so read the
failure channel and the status after every run. Regenerate the strategy C++ and
relink against the new engine as for any pair change.

## Optional generated settings extension

From 1.1.0 on, generated C++ includes the engine's
`pineforge/checked_settings.hpp` and adds
`strategy_settings_api_version()` (version 1), `strategy_create_checked`,
`strategy_set_input_checked`, `strategy_set_override_checked`,
`strategy_get_effective_settings` and `run_backtest_full_checked` to generated
libraries. The existing symbols and their successful default computations are
unchanged. All generated factory, setter and batch entry points contain both
standard and non-standard exceptions; checked variants return a status and an
optional caller-buffer error instead of silently substituting defaults.

Checked inputs are keyed exactly as the generated getters. The first explicit
title keeps that title as its key; later inputs of the exact same title use
`<title>#2`, `<title>#3`, etc., in declaration order, across groups and input
types. Untitled inputs keep their binding-name fallback (or the empty key).
The manifest's `title` and receipt's `name` publish these opaque override keys;
consumers must use them verbatim. Metadata lists every declared input (including
inline inputs), its storage type, default, options, declared numeric limits and
UI step. Unknown/ambiguous keys, invalid booleans/enums/options, numeric suffixes,
integer overflow, non-finite numeric strings and limit violations are refused
before mutation, by the older `strategy_set_override` too; `strategy_set_input`
stays permissive. It checks neither `minval` and `maxval` nor `options`, on which
the generated program relies: a number outside them can overflow in a calculation
with whole numbers. Receipts read the actual getters and effective overrides, in
source order, with canonical string values. Query the required JSON buffer size
with NULL/0 before reading it. Configure checked settings before execution starts.
The exact C signatures, statuses and buffer contract are documented in the paired
engine's `pineforge/pineforge.h` and `docs/checked-settings.md`.

A legacy setter that throws, or a key or value that `strategy_set_override`
refuses, permanently invalidates that generated strategy handle. Its first failure
message is retained independently of the engine's last-error buffer: auxiliary-feed
configuration and other diagnostic-clearing calls cannot clear the failure. Both
batch and stream begins refuse execution, and `strategy_get_last_error` reports the
original setter failure. `strategy_last_run_status` is 1 at once, but an open stream
keeps its own status: read `strategy_get_last_error` after every setter.
Legacy batch reports remain empty; checked batch returns
`PF_SETTINGS_RUN_FAILED`. Free and recreate the handle to recover. What
`strategy_set_override` takes during a run counts for the next run.

Settings helper references are root-qualified.
Paired batch and stream refusals report NOT_COMPLETED through the shared native
begin. Checked setters and receipt queries on a latched handle also return
`PF_SETTINGS_RUN_FAILED`. An active stream keeps its begin-time settings after
a mid-stream legacy setter throws; the sticky failure applies to subsequent
begins.

Immutable identifier defaults for `input.enum` now resolve to their declared
member instead of reading an uninitialized script member (the old default was
incorrectly member zero). Both the getter and deterministic receipt use that
literal. Unfoldable defaults remain unsupported by checked setters and their
receipt uses `na` without reading script state; the legacy getter is unchanged.
Enum options use the same immutable initializer resolution as defaults:
an identifier must have one non-reassigned declaration before the input call,
and every declaration in its chain must be neither `var` nor `varip`.
Every resolved option and the default must be members of the same enum for
checked support. Choices retain their written order and member-index encoding.
Stream begin fails on any script-preparation exception with its message and
NOT_COMPLETED; ordinary batch preparation failures keep their historical empty
report, diagnostic and completed status. Legacy exception text is standard-
library-dependent, and legacy run catches zero their output report.

## Request discovery

From 1.1.0 on, `transpile_full()`'s result and `gate/glue.py`'s
`transpile_json` success envelope carry a `requests` key, and each
`input.symbol` entry of the input manifest has `"kind": "symbol"` (its other
fields are unchanged). Request discovery does not change the emitted C++.

`requests` lists, in source order, every request site that reads another
symbol's feed: a `request.security` or `request.security_lower_tf` of another
symbol whose value can reach a trade. A run supplies such bars as one feed per
(symbol string, timeframe) and the engine matches both byte for byte, so each
entry states them as the generated code computes them before the first bar:

```json
{"line": 7, "fn": "request.security",
 "symbol":    {"kind": "input", "title": "Other symbol", "default": "BINANCE:ETHUSDT"},
 "timeframe": {"kind": "chart"},
 "lookahead": false, "gaps": false, "ignore_invalid_symbol": false}
```

| Field | Value |
| --- | --- |
| `line` | The 1-based line of the `request.security` call. A helper's request is listed once per symbol and timeframe its call paths pass, each at the request's line. |
| `fn` | The Pine function, `"request.security"` or `"request.security_lower_tf"`. |
| `symbol` | `{"kind": "literal", "value"}`: the exact key, exchange prefix and suffix kept (`"BINANCE:ETHUSDT.P"`). `{"kind": "input", "title", "default"}`: an `input.symbol`, `input.string` or string `input()` (`ticker.standard` / `ticker.inherit` of one too); the key is the run's value of the input, overridden under `title` (the manifest's override key), else `default`. `{"kind": "computed", "expr"[, "value"][, "inputs"]}`: `expr` spells the expression as written, `value` is its key at the inputs' defaults when literals and inputs compute it (string `+`, `==`, `!=`, `and`, `or`, `not`, `?:`; never the chart's own `syminfo.*` strings), and `inputs` names the override keys of the inputs it reads. `{"kind": "unresolvable", "expr"}`: a request that no feed serves, such as one whose expression asks for earnings; the run stops where its value is read. An empty `default` or `value` is the chart's own symbol. |
| `timeframe` | `{"kind": "literal", "value"}` in the engine's spelling: whole minutes (`"240"`), `<n>D`, `<n>W`, `<n>M` or `<n>S` (`"1D"`), Pine's bare `"D"` / `"W"` / `"M"` / `"S"` as `"1D"` / `"1W"` / `"1M"` / `"1S"`; other text is kept as written and no feed matches it. `{"kind": "chart"}`: `timeframe.period`, `timeframe.main_period` or `""`, the chart's timeframe (a run that reads another symbol's feed takes the chart's bars unaggregated). `{"kind": "input", "title", "default"}`: an input's raw value, spelled by the same rule, `""` the chart's. `{"kind": "computed", "expr"[, "value"][, "inputs"]}` as for the symbol, a `switch` of one-expression arms included (no matching arm and no default is the chart's); an empty `value` is the chart's timeframe. |
| `lookahead`, `gaps` | Booleans: `barmerge.lookahead_on`, `barmerge.gaps_on`. |
| `ignore_invalid_symbol` | `false` when omitted, else its value (at the inputs' defaults), `null` when not computable. |
| `column` | Present for a `request.footprint` payload: the feed column it reads (`"fp_delta_100_70"`). |
| `currency` | Present when the request names a `currency`, which its prices are converted to. `{"kind": "literal", "value"}`: the code (`"EUR"`). `{"kind": "input", "title", "default"}` as for the symbol. `{"kind": "computed", "expr", "binding"}`: any other expression, with no code. |
| `key` | Present beside `currency`: a text that two requests share when they ask for the same values, their currency included. It names no feed: the bars are those of the symbol and the timeframe. |

Where a script chooses the symbol, the timeframe or the currency while its bars
run, the request is listed once for each combination that the script names for
it. The chart's own symbol is listed only with a currency, because it needs no
feed. A symbol that the script puts together on each bar is `computed` without
a `value`: only the run knows its key. Releases up to 1.16.0 list a request
whose symbol or timeframe changes in this way once, as `unresolvable`.

A request inside another one has the symbol and the timeframe of that one where
it names none itself. So it is listed once for each request that makes it, with
the symbol and the timeframe that it has there. With `dynamic_requests = false`
in `strategy()` it has the chart's, as on TradingView, and is listed once with
those. Releases up to 1.16.0 list such a request of another symbol as
`unresolvable`, and one of the chart's own symbol not at all.

A request whose value reaches only plots, alerts, tables or logs is lowered to
`na` and reads no feed; a request in a function or a method that no line of the
script reaches never runs. Neither is listed. Releases up to 1.16.0 list the
request of such a method.
Nor are requests listed that read no other symbol's bars: the chart's own
symbol (`syminfo.tickerid`, `syminfo.ticker`, the empty string `""` and
`ticker.*` of them), and `request.earnings` / `dividends` / `splits` /
`financial` (recorded series, not bars). `syminfo.ticker` names no exchange: a
request of it reads the chart's own market, also where that isn't the one that
TradingView takes, and the warning `PF-W2020` says so. If the host has told the
one that TradingView takes (`pro_name` in the symbol data) and the chart is
another one, the run stops before its first bar. A request of the chart's
own symbol is listed only where it names a `currency`: it needs no feed, but a
rate to that currency. A `request.security_lower_tf` follows
its symbol as `request.security` does: it reads another symbol's feed, and only
without a feed does the run stop, where the value is read. A symbol string equal
to the chart's at run time reads the chart, and so does an empty one where the
script can compute it (the literal `""`, an input that starts empty, or a text
that changes with the bars). A
request with an input that starts empty follows the input: left empty, it reads
the chart and does not stop the run.

## Released contract

This is the contract that 1.0.0, released 2026-09-30, implements, and 1.0.1,
released 2026-10-02, implements unchanged. 1.1.0, released 2026-10-04,
implements it with the generated settings extension and request discovery
above added: `transpile_full()`'s result and the JSON success envelope gain
`requests`, and `input.symbol` manifest entries gain `kind`. No argument,
result key or envelope is removed or renamed. 1.2.0, released 2026-10-05,
implements it with the compiled execution capabilities and the diagnostic
codes described here added: each `Diagnostic` and each JSON diagnostic gain
`code` and `args`, and `pineforge_codegen` exports `diagnostics_catalog()`
and `render_diagnostic()`. No argument, result key or envelope is removed or
renamed. 1.3.0, released 2026-10-06, implements it unchanged, with the
confirmed-bar and order-shapes receipts described here added to the generated
C++: no argument, result key or envelope is added, removed or renamed.
The last 0.x release, 0.10.4, has
neither the `libraries` argument nor the `diagnostics` key described below.

The supported programmatic entry points are the Python functions
`pineforge_codegen.transpile` and `pineforge_codegen.transpile_full`, plus the
`gate/glue.py` `transpile_json` protocol shipped in the Pyodide package. The
pipeline classes shown in the [README](../README.md#advanced-run-the-pipeline-stages-directly)
are for advanced inspection and are not part of this 1.0 stability promise.

## Python functions

```python
transpile(pine_source: str, *, check_support: bool = True,
          filename: str = "<input>",
          libraries: Mapping[str, str] | None = None,
          history_capacity: int | None = None,
          drawing_capacity: int | None = None,
          loop_timeout_ms: int | None = None,
          expansion_limit: int | None = None) -> str

transpile_full(pine_source: str, *, check_support: bool = True,
               filename: str = "<input>",
               libraries: Mapping[str, str] | None = None,
               history_capacity: int | None = None,
               drawing_capacity: int | None = None,
               loop_timeout_ms: int | None = None,
               expansion_limit: int | None = None) -> dict
```

The same keyword-only capacity, loop timeout and expansion options are accepted by
`transpile_with_request_inventory()` and root `gate/glue.py`.
The JavaScript worker template in `scripts/worker-template.mjs` passes only
the source and uses the defaults.
`history_capacity` is an exact integer of at least 2 or `None`;
`drawing_capacity` is an exact integer of at least 1 or `None`.
Booleans, floating values, strings and smaller integers raise `PF-E5094`
with `option` and `minimum` arguments.

`loop_timeout_ms` is the wall time available each time a generated Pine
`for`, `for … in` or `while` is entered. `None` selects **60000 ms** (2000 ms in
1.15.0 and 1.16.0); an override is an exact integer from 1 through 2147483647.
It is compiled into the strategy; it is not a Pine `input`. Invalid types and
nonpositive values raise `PF-E5094`; integers above the native range raise
`PF-E0036`.

Each entry starts a fresh `std::chrono::steady_clock` timer, including loops
in called functions and requested evaluators. If a helper runs the same loop
twice on one bar, the second entry gets the full budget.

In a nest, the outer timer keeps running while the inner loop executes, but
the watchdog checks it only at the outer loop's own samples. Each inner
entry can use a full budget, so the total time of nested loops can exceed a
single limit. Lower `loop_timeout_ms` to shorten each entry's budget, or
enter the inner loop fewer times.

TradingView sets a
[500 ms loop limit and times out the outer loop first](https://www.tradingview.com/pine-script-docs/writing/limitations/#loop-execution).
PineForge reports the loop whose sample detects an expired deadline. A long
inner loop can therefore report its own line before the outer loop samples.

Only the iteration count carries across entries to the same generated loop
on a chart bar; a new bar or run resets it. After every **256 iterations**,
the watchdog checks the current entry's deadline just before the next
iteration or when leaving the loop, including by `break`. A partial batch
incurs no exit clock read: a loop that executes three iterations per call
first checks its deadline on the 86th call on that bar. A long-running
iteration cannot be interrupted, and a loop that never completes 256
iterations on a bar has no elapsed-time check on that bar.
An expired timer stops the run through `runtime.error`'s path: for example,
`Error on bar 17: Pine line 6: loop time limit exceeded (60000 ms); loop_timeout_ms sets it`.
The bar is the zero-based chart bar being processed; the line is the
one-based Pine loop header. Proven-endless counted loops that already stop
immediately retain their TradingView stop and report the configured limit.
Scripts with no generated Pine loops need no clock.

The worst case for the added clock overhead is a short inner loop inside a
tight outer loop: every inner entry costs one clock read.

[Scripts that run fast](faster-scripts.md) shows loops that a script can do
without, and what to write instead.

`expansion_limit` is how far a script may grow while it is converted. Some
parts of a script are written more than once: a function that keeps values from
bar to bar once for each way a call reaches it, and the length of an indicator
in a function or an argument of a request once for each read of the names it is
made of. Where every step uses the one before it twice, the copies double with
every line, and a short script fills the memory. They are counted before they
are made, in parts of the script's syntax tree: `ta.sma(close, 2)` has five.
`None` selects `DEFAULT_EXPANSION_LIMIT` in `pineforge_codegen/limits.py`, at
least ten times what the largest script PineForge is measured with needs; an
override is an exact integer of at least 1, and anything else raises
`PF-E5094`. The option changes no C++: a script converts to the same text or is
refused, at the same number on every machine and in the browser package.
`PF-E0048` names the function whose calls multiply and its line, `PF-E0049` the
place of a value whose reads do; both carry the number and the limit. Call the
function once and keep the result in a variable, let each step read the one
before it once, or raise `expansion_limit`, which takes more memory and time.

History retention depends on the source and these parameters, never the
number of bars or trades. With `history_capacity=None`, a script keeps as many
bars of a series as its deepest read of that series can ask for, the current
bar included. One rule holds for a price, a variable, an indicator and a
collection snapshot, on the chart and in a request:

- A statically proven offset is always kept, whatever a Pine `max_bars_back`
  directive says, within the existing evaluated-offset range.
- A nonconstant offset can ask for as many bars back as TradingView's manual
  gives the series: 10000 for `open`, `high`, `low`, `close`, `volume`, `hl2`,
  `hlc3`, `ohlc4`, `hlcc4` and `time`, and 5000 for any other
  (`PRICE_HISTORY_LIMIT` and `HISTORY_LIMIT` in `codegen/capacities.py`).
- A directive only adds bars, to every bare series and to a snapshot read at
  a nonconstant offset.

A bare series that needs no more keeps the engine's 500 slots; a snapshot
keeps what is asked for, at least 2. The local series of a requested helper
share one size, that of the script's deepest read. This is a retention rule,
not a refusal threshold: at default settings, reads beyond the retained
capacity preserve their existing missing-value behavior, including scalar
`na`. An indicator such as `ta.roc(close, 200)` keeps what its own length
requires, wherever the call is written: `history_capacity` neither shrinks nor
refuses it.

An explicit `history_capacity=N` replaces fallback retention in bare series,
collection snapshots and numeric/string requested-helper histories. Existing
Pine directives and literal-sized stores are never reduced by a smaller
fallback. With no larger Pine directive, every collection-snapshot ring has
N slots under the option even when its reads use small literal offsets.
A statically proven offset at or above N raises `PF-E5095` with
`offset` and `capacity` arguments. A nonconstant offset is evaluated once,
checked by the existing 0..10000 guard before narrowing, then compared with N
before the history read. An offset at or above N stops the run with the
existing engine code `pine_runtime_limit` and typed arguments
`{"limit":"max_bars_back","max":N}`. Its English text reports the evaluated
offset and selected capacity; the code and arguments identify the failure.
The stop's `max` is the operator's slot count N, so a read at offset k fits
when k < N, and its text has no `Error on bar` prefix.
The same rule covers collection snapshots, requested histories and
numeric/string helper-map reads.
An in-capacity read during warmup retains its existing missing-value behavior.
Generated code uses the existing `_PF_LIMIT_STOP` macro.
An integer outside the native Series constructor's signed-int domain raises
`PF-E5097` with a `capacity` argument instead of emitting a narrowing conversion.
There is no additional upper bound on `history_capacity` within that native
integer range; memory grows with N times the number of retained series.

When a Pine `max_bars_back=D` directive exceeds the operator's N, stores keep
D slots, but both offset checks still use N alone: a constant offset at or
above N raises `PF-E5095`, and a nonconstant offset at or above N stops at
runtime with `max=N`, even if it is smaller than D.

Capacity inference scans the whole script, including functions that are never
called, so a subscript in an uncalled function can raise inferred retention
or, with an option, cause the constant-offset refusal.

Pine's `max_lines_count`, `max_boxes_count`, `max_labels_count` and
`max_polylines_count` are collection targets, defaulting to 50, with one
collection timing and one rule for held handles. `max_lines_count` is the target
for linefills as well. `drawing_capacity` denotes an
operator bound on live drawings per collected type, after that collection,
including the new drawing. When a line, box, label, linefill or polyline
creation or copy leaves its kind's live count
greater than N, the run stops with `pine_runtime_limit` and typed arguments
`{"limit":"live_drawings","max":N}`. Each kind has its own count.
Reaching a Pine declaration's count remains ordinary
TradingView collection, not an error. Pinned drawings retain their existing
protection and still contribute to the live count.

`None` preserves existing arenas and collection.
An integer outside the helper's signed int64 maximum argument domain raises
`PF-E5098` with a `capacity` argument before C++ is emitted. Those arenas
currently use the signed 32-bit ID-domain maximum as their legacy storage
argument; this is not a true unlimited arena policy. Replacing it requires
an explicit engine policy, including physical reclamation of deleted records.

`transpile()` returns one complete C++ source string. It raises
`pineforge_codegen.errors.CompileError` for a located parse, support, analysis,
or generation error; its `diagnostics` attribute carries `Diagnostic` objects.
`filename` appears in their source locations and in `str(error)`.
`transpile()` returns no nonfatal diagnostics, neither warnings nor (since
1.5.0) notes; use `transpile_full()` to read them. The `diagnostics` of a
`CompileError` can carry them beside its errors.

A counted-loop counter is visible in its loop's end and step expressions
and its body, but not after the loop. A `for ... in` binder is local to the
loop body. Reading either outside its scope raises analyzer `PF-E2054` at
the identifier, unless an enclosing declaration or builtin supplies that
name. Reassigning a name with no visible declaration retains `PF-E2020`.

`transpile()`, `transpile_full()` and `transpile_with_request_inventory()` check
the generated C++ allowlist even with `check_support=False` and raise
`CompileError` with at most 20 fixed reasons at `filename:1:1` when it reports
findings.

`libraries` maps a Pine library's import path to its source
(`{"user/name/version": source_text}`); each import the script uses is inlined
from it before the support check. With `None`, the default, the sources are
read through the script's own requests manifest when `$PINEFORGE_PINE_LIBRARIES`
and `$PINEFORGE_REQUESTS_ROOT` name one. An import with no source is refused by
name, except one under a built-in name (`ta`, `array`, `color`, ...) with which
the script names only Pine's own members, which is a no-op.
A library can be imported under every built-in name: Pine's own member comes
first, and any other member is the library's. `PF-E4024`, which refused every
name but `ta`, `math` and `str`, is retired: the code stays in the catalog and
is no longer emitted.
Library imports are supported only when the library source is supplied;
otherwise compilation fails with the diagnostic above.
An unresolved import carries a hint. With a resolver reason the code is
`PF-E2041`. Without one it is `PF-E2108` for a library that TradingView itself
publishes: the message names it, and the hint says how to take its functions
and types into the script. Every other import gets `PF-E2040`, whose hint asks
for the library source or for its code in the script. `PF-E2040` and
`PF-E2041` keep the message and the arguments of `PF-E2018` and `PF-E2019`,
which remain catalog entries for the forms without a hint.

`transpile_full()` runs the same translation once and returns these keys on
success:

| Key | Python value | Meaning |
| --- | --- | --- |
| `cpp` | `str` | The generated source, identical to `transpile()` for the same inputs. |
| `inputs` | `list[dict]` | Input manifest in global source order, one entry per global-scope input call, including inline calls. |
| `strategyParams` | `dict` | Values extracted from the `strategy(...)` declaration; a nonliteral value can be `None`, and an omitted argument is absent even where the C++ applies a default. |
| `diagnostics` | `list[Diagnostic]` | Nonfatal diagnostics with source locations: warnings (`Level.WARNING`) and, since 1.5.0, notes (`Level.NOTE`). |
| `requests` | `list[dict]` | Since 1.1.0: the other symbols' feeds the script reads, one entry per request site; see [Request discovery](#request-discovery). |

An error still raises `CompileError`; there is no partial success dict. The
diagnostic severity enum values are `"warning"`, `"error"` and, since 1.5.0,
`"note"` ([Diagnostic codes](#diagnostic-codes)). A successful
`transpile_full()` returns warnings and notes; a `CompileError` can carry
errors together with either nonfatal level.

### Input manifest and override keys

Each manifest entry has `title` (string), `type` (one of `int`, `float`,
`bool`, `string`, `source`, `enum`, `color`), `default` (a literal scalar or
`None`) and `supported` (boolean; the manifests of releases up to 1.3.0 lack it).
It may also have `min`, `max`, `step` numeric values and an `options` list. Since 1.1.0,
an `input.symbol` entry also has `kind` equal to `"symbol"`. An optional field
is omitted when its argument is absent or cannot be reduced to the supported
literal form.

From 1.4.0, `supported` and the values below come from the checked-settings
descriptor, subject to the explicit retained limits below (what
the compiled strategy's `strategy_get_effective_settings` reports): the manifest
is read from the descriptor that generates the receipt, and PyPI's
`transpile_full()` and the npm package's Pyodide/glue success envelope carry
them identically.

- `supported` is `false` for an input the compiled strategy cannot honour: a
  string input whose default or a choice is no constant text (`na`,
  `order.ascending`, which has a type of its own, a name whose value only the
  run can tell), or an `input.enum` whose default or choices do not resolve to members
  of one enum through direct members or immutable declarations before the call.
  Hide such inputs, exclude them from sweeps and optimization, and
  do not send a value: the strategy uses its compiled default, and the paired
  engine rejects a supplied value with `setting_unsupported`. Use `supported`
  to determine eligibility rather than `options` emptiness: every unsupported
  string input has `options: []`, with or without `options=`, and so does a
  supported input written `options=[]`. A true flag does not validate a value's
  type, bounds or choices, or detect duplicate override keys.
- A string input (`input.string`, `.timeframe`, `.session`, `.symbol`, ...)
  publishes the lowered strings: a built-in constant its runtime value
  (`alert.freq_all` is `"all"`, `currency.USD` `"USD"`, `format.price`
  `"price"`, `strategy.cash` `"cash_per_order"`, `session.regular` `"regular"`)
  and a name the text it holds. An unrepresentable default is `""`; a
  representable default is kept when only a choice is unsupported. The
  descriptor decodes only the emitter's C++ string-literal escape grammar,
  preserves literal Unicode and escaped backslashes, and stops at the first
  embedded NUL, matching native `std::string(const char*)` construction. The
  emitter spells NUL as fixed three-digit octal `\000` (one backslash), including before
  digits. This is current manifest/receipt consistency, not lossless storage
  of a string containing NUL.
- A source input (`input.source(hl2)`, a plain `input(close)`) publishes its
  series as `default` and the nine native sources (`close`, `high`, `hl2`,
  `hlc3`, `hlcc4`, `low`, `ohlc4`, `open`, `volume`) as `options`; a plain
  `input(close)` keeps its `string` type.
- An enum input publishes its `Enum.member` choices as `options` in written
  option order, or enum declaration order when options are omitted. It keeps
  its `Enum.member` `default`, which the receipt encodes as the member's index
  (map it through the receipt's `option_values`).
- A color input (`input.color`) has `type: "color"`. Its literal-foldable
  `default` is an unsigned packed `0xAARRGGBB` integer (0 through 4294967295),
  where `AA` is opacity: 255 is opaque and 0 is transparent. Named Pine v6
  constants, hex color literals, and `color.new` / `color.rgb` with literal
  arguments publish the value the generated `get_input_int64` default uses,
  including transparency. For example, `input.color(color.red, "Line color")`
  publishes `{"title":"Line color","type":"color","default":4294063685,"supported":true}`
  (`0xFFF23645`); `color.new(color.red, 50)` publishes `0x80F23645` as an
  integer. Preserve the unsigned value when reading the JSON. Pass its decimal
  representation to the native input setter; a Pine expression such as
  `"color.red"` is not a native input value. This corrects the `string` type and
  Pine-spelling default published through 1.7.0. `supported` and other input
  fields, the emitted C++ and the native receipt's storage type (`int`, 64-bit)
  and historical `kind: "string"` are unchanged. An unfoldable color default
  retains its previous unpublished value (`None`/JSON `null`); accepted default
  expressions are unchanged.
- A typed numeric input (`input.int`, `.float`, `.price`, `.time`) publishes
  numeric `default`, `min`, `max`, `step` and the numeric choices of an
  `options=[...]` dropdown where the receipt's value is a literal: a signed number (`-2.5`), a named constant (`LEN = 14`,
  `minval=-RATIO`) or `timestamp("2024-01-02T00:00:00")` of a constant text. A
  plain `input(-5)` or `input(-2.5)` is typed `int` or `float` by its literal;
  these signed forms retain a double getter and a `float` receipt type.
  A plain `input(5)` uses an int getter and receipt.
  An `input.bool` default is a boolean when the
  descriptor lowers it to literal `true` or `false`, including an inlined
  constant; `not true` remains a run-time expression.
- Not published, because the receipt computes it at run time: arithmetic over
  constants (`LEN * 2`), a call (`math.pow(2, 3)`), `timestamp(year, month,
  ...)` (it reads the symbol's time zone) and `not true`. Such a `default` is
  `None` and such a `min` or `max` is omitted. The whole numeric `options`
  field is omitted when any choice is unfoldable. These gaps are pinned in
  `tests/test_input_metadata_receipt.py`'s `KNOWN_LIMITS`; its test view maps
  an absent options field to `[]`, which is not the public manifest shape.
  Apart from the source-input case
  above, a plain `input(...)` whose default is not a literal is typed
  `string` with a `None` default.

For a script whose explicit input titles are all different, no key is renamed
or removed; a later input of a repeated title gets `<title>#<n>` as described
in rule 1 below.
The `title` is the **actual override key read by the emitted C++**:

1. The value of an explicit compile-time constant `title`, if supplied. The
   first occurrence keeps that value. Later occurrences of that exact title
   append `#<n>` in declaration order, starting at 2 and taking the next
   ordinal whose key is neither an authored explicit title anywhere in the
   script nor a key already assigned. Groups and input types do not restart
   the count.
2. Otherwise, the name of the declaration containing the input call.
3. Otherwise, the empty string `""`.

For example, `length = input.int(14)` has key `"length"`, and
`ta.ema(close, input.int(9, "Fast"))` has key `"Fast"`. The manifest includes
both declared and inline global-scope calls, one row per call. Two inputs
titled `"Length"` publish `"Length"` and `"Length#2"` when no input authors
`"Length#2"`; a `"Length"` override sets only the first, and `"Length#2"` sets
only the second. If another input authors `"Length#2"`, it keeps that key and
the repeated `"Length"` gets `"Length#3"`, whether the authored `"Length#2"`
comes before or after it.
If several calls still share a key because of unchanged untitled fallbacks
(including a fallback matching an explicit or assigned key), those rows retain
the same `title` and their per-input `supported` flags do not reflect the
collision. The translator warns about the colliding inputs. The legacy setters
apply a shared override to all matching inputs; the checked setters refuse the
key as ambiguous.
On the paired 1.4.0 engine's normal checked path, a supplied shared key fails
with `setting_rejected`, reason `ambiguous_key`; a completed run with no such
override still reports the whole `fingerprint` as `null`. This differs from
legacy-path unresolved provenance rows, which may remain inside a fingerprint.
Give those remaining colliding inputs different explicit titles.
An explicit title that is not a compile-time string constant raises
`CompileError`.

## Pyodide and gate/glue JSON

`gate/glue.py` defines
`transpile_json(source: str, *, history_capacity: int | None = None, drawing_capacity: int | None = None, loop_timeout_ms: int | None = None, expansion_limit: int | None = None) -> str`.
It returns a
serialized JSON **string**. The shipped Pyodide worker runs that glue. Its
success and compile-error envelopes are:

```json
{"ok":true,"cpp":"...","inputs":[],"strategyParams":{},"diagnostics":[],"requests":[]}
```

```json
{"ok":false,"error":"<input>:2:1: ...","diagnostics":[{"line":2,"col":1,"message":"...","severity":"error","endCol":10}]}
```

`ok` is a boolean. On success, `cpp`, `inputs`, `strategyParams` and (since
1.1.0) `requests` have the same meanings as in `transpile_full()`, and
`diagnostics` contains warnings and, since 1.5.0, notes. On a `CompileError`,
`error` is `str(error)` and `diagnostics` contains the error's diagnostics,
nonfatal ones collected with the errors included; `cpp`, `inputs`,
`strategyParams` and `requests` are absent. Every JSON diagnostic has 1-based
integer `line` and `col`, a `message` string, and `severity` equal to
`"warning"`, `"error"` or, since 1.5.0, `"note"`. `endCol` is included when the
source location provides it. A diagnostic hint, when present, is appended to
`message` after ` — `. Since 1.2.0 every JSON diagnostic also has `code` and
`args`; since 1.5.0 it also has `user_message`, the short ICU template
([Diagnostic codes](#diagnostic-codes)). The glue catches
`CompileError`; an unexpected Python exception may propagate instead of
producing an envelope. The JSON entry point does not accept a `filename`
argument.

## Diagnostic codes

Methods whose first parameter is never referenced in their body report the fatal analyzer diagnostic `PF-E5087` at that parameter, with a hint to use it or declare a function instead; later unused parameters and ordinary functions remain accepted.

Pine v6 call arguments must put all positional arguments before named
arguments. `PF-E2074` is a fatal analyzer diagnostic at the first positional
expression that follows a named argument in the same call. It covers calls
and strategy declarations before argument rewriting or unused-code removal,
including v6 library bodies, and remains enforced with `check_support=False`.
Nested calls have independent argument lists; all-named calls may name
parameters in any order. Imported v5 libraries retain their existing policy.

Callable value reads follow declaration order. A Pine v6 function or method
reading a later local without an earlier visible binding reports `PF-E2075`
at that identifier; a later direct global retains `PF-E2053`. Earlier outer
bindings remain visible before a local shadow is declared.

A function or a method cannot assign to a variable of the script: `:=` and the
compound updates report `PF-E2110` at the name, on the chart and in a request
alike, as TradingView refuses them (CE10088). It can still change what such a
variable holds: a field of an object, an array, a map or a matrix. `PF-E3104`,
which refused such a write inside a request alone, is retired: the code stays in
the catalog and is no longer emitted.

`str.repeat` with a count that is `na` gives an `na` string, held as every other
`na` string is. `PF-W5008`, which warned about it, is retired: the code stays in
the catalog and is no longer emitted. A call without a count is refused like any
other call that lacks an argument it needs, and so is one that gives the count
another name than `repeat`. `PF-W5007`, which warned about such a call, is
retired too.

A call that only shows something, such as `plot()`, `fill()`, `label.new()` or
`alert()`, is asked for its arguments like any other call: one that lacks an
argument it needs, has one too many or names one that the function does not have
reports `PF-E1088`, as TradingView refuses it. `PF-E2088` and `PF-E2089`, which
refused a `color.new()` without its transparency and a `fill()` with `transp`,
are retired: the codes stay in the catalog and are no longer emitted.

A Pine v6 `for` loop whose counter start has positive int evidence reports
`PF-E2079` for a float-typed step. This fatal analyzer diagnostic points at the
step expression, with the hint "Use an int step or a float counter."
In a function without types a call gives the evidence, as on TradingView: `f(0)`
is refused where `f(0.0)` runs. Unknown starts are not refused by this diagnostic.

A timeframe is a whole number of minutes, 1 or more, or one of `S`, `D`, `W`
and `M` with or without such a number before it. Where every run makes the
call, `PF-E1098` refuses any other fixed text as a request's `timeframe`,
`PF-E1099` such a text in `time()`, `time_close()` or `timeframe.change()`, and
`PF-E1100` in `timeframe.in_seconds()`. Their messages are the ones TradingView
stops the run with; for `"4H"` they are
`Invalid value of the 'timeframe' argument ('4H') in the 'security' function.`,
`Cannot parse resolution '4H'. - Invalid format` and
`Invalid value of the 'period' argument ('4H') in the 'timeframe.in_seconds()' function.`
A run can take another arm of a `?:`, an `if` or a `switch` than the one that
holds the text or the call, and it can set an input to another text. Such a
script is not refused: the run that uses the text stops in the same words.
`PF-E1090` to `PF-E1097` stay in the catalog and are no longer reported.
The same holds for `PF-E1077` to `PF-E1080` and `PF-W1077` to `PF-W1080`: a
built-in constant is a value and may stand wherever a value of its type may
stand. A member that no group of constants has is `PF-E5105`. `PF-E5037` is no
longer reported either: `ask` and `bid` are prices, and they are `na` on a bar.

The matrix functions that work with numbers take a matrix of ints as they take
one of floats, whatever gives the matrix. `PF-E2095` refuses a matrix of another
type. `PF-E5002` and `PF-E5031` stay in the catalog and are no longer reported.

A function takes an array as the array itself, whatever gives it: a variable, a
field, another function. `PF-E5023` stays in the catalog and is no longer
reported. A `chart.point` is an object as every other, and its history holds the
point itself. `PF-E5050` stays in the catalog and is no longer reported.

`PF-E3004`, `PF-E3006` to `PF-E3009`, `PF-E5002`, `PF-E5031` and `PF-W1505`
stay in the catalog so readers can interpret older diagnostics. PineForge no
longer reports these codes.

Translator changes must follow the
[emission invariant](../AGENTS.md#emission-invariant). Missing lowerings require
a `PF-E` refusal at the construct's source location where that rule permits
refusal. TradingView-valid scripts that already transpile and compile keep
compiling while their semantics are implemented. The existing diagnostic
catalog and Python/JSON error envelopes carry located refusals.

Every `Diagnostic` (in `transpile_full(...)["diagnostics"]`, in a
`CompileError`'s `diagnostics`, and in the glue envelopes) carries the stable
`code` and `args` introduced in 1.2.0. Since 1.5.0 it also carries
`user_message`, and its severity can be `note`:

- `code`: a stable string `PF-<S><NNNN>`. `E` and `W` are historical identity
  prefixes, not the severity: the eleven codes that became notes in 1.5.0
  kept their `PF-W` codes, including the retired `PF-W1505`. The first digit
  identifies the area that spells the text: `0`
  source (lexer, parser, limits), `1` support checker and requests, `2`
  analysis, `3` `request.security`, `4` libraries and imports, `5` code
  generation, `6` array and matrix history, `7` `ta.*`. `PF-W1nnn` with `nnn`
  below 500 is the text of `PF-E1nnn` as a warning. Releases up to 1.16.0 give
  most of them for what the support checker refuses inside a `switch` arm;
  later ones refuse such a form in every arm. A function of Pine that has no
  data in PineForge is refused nowhere. `request.economic`, `request.quandl`
  and `request.seed` give the diagnostics of a request of another symbol, and
  `ticker.renko`, `kagi`, `linebreak`, `pointfigure` and `modify` warn. The run
  stops where a trade reads the value of one.
- Severity (`Diagnostic.level`, the `severity` of a glue diagnostic and of a
  catalog entry): `"error"`, `"warning"` or, since 1.5.0, `"note"`. An error is
  fatal and raises `CompileError`. A warning and a note are nonfatal: a script
  that transpiles with either returns its C++ (`ok: true` in the glue
  envelope), and a `CompileError` can carry them beside its errors. The catalog
  declares each code's severity and the diagnostic carries it; read it, never
  infer it from the `E` / `W` prefix or from the words of a message ("visual
  only", "display"). For example, `PF-W1508` is a note that a call such as
  `plot(close)` has no effect in a backtest.
- `args`: an object of named values, raw: identifiers, types, keywords and
  Pine spellings as strings, counts as JSON numbers; never quoting, backticks
  or a formatted number.
- `user_message` (since 1.5.0): one short English ICU **template**, identical
  on the catalog entry, `Diagnostic.user_message` and the JSON diagnostic. It
  uses only the diagnostic's existing `args` names and may be constant. It is
  the raw template over `args`, not pre-rendered English; it does not replace
  `message` and `hint`, and it never substitutes the unbounded raw diagnostic
  as its whole sentence. For example, `"{name}() does nothing in a backtest."`
  travels with `args.name = "plot"`; a receiver renders or translates it.

`diagnostics_catalog()` returns the catalog, which ships as
`pineforge_codegen/diagnostics_catalog.json` (schema
`pineforge-diagnostics-catalog/v1`, whose id the 1.5.0 additions do not
change) and is attached to each GitHub release
(`diagnostics_catalog-v1.3.0.json` for 1.3.0).
Per code it gives `severity` (`error`, `warning` or, since 1.5.0, `note`),
`area`, the English ICU MessageFormat `message` template, the `hint` template
or `null`, a one-line `explanation`, `args` and, since 1.5.0, the short
`user_message` template. A warning or a note also has `visual_only`: `true` if
the call that it names, such as `plot(...)`, only draws or alerts and so moves
no value and no trade, else `false`. An error has no such key. `args` gives
each argument's
`kind` — `identifier`, `type`, `keyword`, `number`, `vocab`
(an English word or phrase the transpiler picks from the closed set listed in
`values`, which an application may translate) or `text` (open English text the
transpiler builds, such as a nested reason; shown as is). The templates use
simple `{name}` arguments and ICU apostrophe quoting (`''` is one apostrophe,
`'{'` a literal brace); a string argument renders as is and a number in plain
decimal digits. `render_diagnostic(code, args)` returns the English
`(message, hint)`, which equal the diagnostic's `message` and `hint` byte for
byte; in the glue envelope `message` is the message, plus ` — ` and the hint
when there is one.

`PF-E2081` identifies the removed `when` argument on `strategy.entry`,
`strategy.order`, `strategy.exit`, `strategy.close`, `strategy.close_all`,
`strategy.cancel` and `strategy.cancel_all` in a Pine v6 source. Its
`args.key` names the function and `args.name` is `"when"`; the location
covers the keyword name. The message explains that Pine v6 removed the
argument and recommends placing the call inside an `if` statement.
Other unknown names keep `PF-E2027` and its generic wording.

A script that is not written for Pine v6 is refused before its code is read,
with support checking or without it. Version 5 gives `PF-E2102`, versions 4 and
3 give `PF-E2103`, versions 2 and 1 give `PF-E2109`, and a script without a
version line gives `PF-E2104`. Each hint names the way to v6 in TradingView's
editor. `PF-E2002` remains for a number that is no version of Pine, such as 7.
`PF-E2001` is retired: the code stays in the catalog and is no longer emitted.

From 1.5.0 on, receivers translate by stable code using their own locale
catalogs; the English `user_message` template is the translation source and
fallback for an unknown code. An unknown code is shown at its declared
recognized severity. An unknown severity is read as `warning`, including when
the code is known; code prefixes do not override that rule. Render the
template with the separate argument values as text, not as new template syntax
or markup.
The receiver examples in `tests/fixtures/diagnostic_notes/receiver.json`
specify this compatibility rule; they are not evidence of an app deployment.

In 1.5.0 eleven warnings became notes: PF-W1505,
PF-W1508, PF-W1509, PF-W1525, PF-W1526, PF-W1527, PF-W1528, PF-W1529,
PF-W1530, PF-W1531 and PF-W1532. All other severities and all stable codes
stayed the same. At that migration, every existing
message, hint, explanation and argument definition was unchanged, and no
existing key of a `Diagnostic`, a JSON diagnostic, the catalog or the envelopes
was renamed or removed: `severity` gained the value `note` and `user_message`
was added, while `code`, `args`,
`message`, `hint`, `line`, `col` and `endCol` kept their values. PineForge
no longer reports PF-W1505, the note about how `ta.ema` starts.
The prior catalog and pin remain explicit legacy fixtures beside the exact
delta in `tests/fixtures/diagnostic_notes/`. PF-W1509 remains a legacy
template alias: the existing text classifier selects PF-W1508 when those
two templates tie. The migration does not invent a new emitted identity.

Those eleven are the only codes the catalog declares as notes; a message that
says "visual only" or "display" does not make its code one. PF-W1508 and
PF-W1509 describe a call PineForge skips as visual only (`plot(...)`,
`table.new(...)`). PF-W1525 to PF-W1532 describe an earnings, dividends,
splits, financial, footprint or other-symbol request whose value reaches only
display and alert sinks and is lowered to `na`. Four diagnostics that also speak of
visual-only or display-only handling remain warnings: PF-W1502 (a `color(...)`
cast), PF-W1506 (`color.from_gradient`), PF-W1507 (a drawing setter that drops
color, style or size) and PF-W1552 (a
`request.security_lower_tf` whose symbol can be another symbol's and whose
value reaches only display and alert sinks). Every other diagnostic keeps its
declared severity as well: executable missing feeds, partial risk support,
ignored trading values, repainting, numerical approximations, lossy values and
invalid arguments stay warnings or errors.

Since engine 1.15.0, a chart's `ta.ema` returns `na` for the first
`length - 1` bars, then starts with the average of the first `length`
values, as on TradingView. The EMAs in `ta.macd`, `ta.tsi` and `ta.kc`
start the same way. If TradingView's chart had earlier bars, its `ta.ema`,
`ta.rsi`, `ta.rma` and `ta.atr` are further along. Give PineForge those
earlier bars too.

The engine run option `series_origin_ms` (epoch milliseconds) is for a
TradingView chart that begins later than your data. The script's
calculations, `ta.ema` included, start with the first bar that opens at or
after that time. Requested series start at 00:00 UTC of that date, unless
`security_range_start_ms` names another one. A wrong time gives wrong
values, and the option has no defined meaning in a live run.

A code is never removed or reused, and a changed meaning gets a new code
(`tests/fixtures/diagnostic_codes_pin.json` pins each code's severity,
`message` and `hint` templates and argument names; it does not pin
`user_message`). Since 1.5.0 the `user_message` templates are checked as
follows. The templates of the eleven migrated codes are fixed string for string
by `tests/fixtures/diagnostic_notes/delta.json`. Every template is checked for
form: a short, parseable sentence over the entry's own argument names. Each of
the 99 warning twins of an error (`PF-W1nnn` for `PF-E1nnn`) has a sentence of
its own, not its error's. Eleven say that PineForge warns: PF-W1028 to PF-W1030,
PF-W1032 and PF-W1033 of an id of another type of chart, and PF-W1067 to
PF-W1072 of variables such as `bar_index`. The other 88 say that PineForge no
longer reports them: what it refuses, it refuses in an arm of a `switch` as
well, where 1.16.0 only warned. No warning or note
template says that PineForge refuses or rejects something, though one may say
what TradingView refuses or rejects. Beyond these checks a template's exact
wording is not pinned. A text no template renders carries `PF-E0000` /
`PF-W0000` with the text in `args.message` (and `args.hint`); the test suite
refuses it. The `message` field contains the English rendering. For 1.15.0,
`PF-W1520` says that the field is `na` if the run supplies no value in its
symbol metadata. The run can supply every such field, so `PF-W1521` and
`PF-W1522`, which named a field that is always `na`, stay in the catalog and
are no longer reported. `PF-W1544`'s hint says that the request returns `na`
for a bar without a recorded value, and `PF-E6067`, `PF-E6068`, `PF-E6069`,
`PF-E6072`, `PF-E6073`, `PF-E6074` and `PF-W5010` no longer name a path into
the test fixtures (the explanation of `PF-W5010` is reworded with its message);
each catalog entry keeps its code, severity and arguments.
`runtime.error` text a strategy
authors is not a transpile diagnostic. Since 1.5.0 an uncatalogued note uses
the existing PF-W0000 fallback with its actual `note` level preserved;
PF-W0000's catalog severity remains `warning`. The diagnostic level is the
wire authority in that fallback case. No new fallback code is allocated.

`scripts/gen_diagnostics_catalog.py --write` adds identities for newly
spelled templates and preserves existing pins. Since 1.5.0 new entries require
an authored `user_message`; the generator reports missing, malformed or
unknown-argument presentation templates rather than copying raw diagnostics.
`tests/fixtures/diagnostic_notes/delta.json` and
`tests/test_diagnostic_notes.py` record every change to an existing pin, field
by field, and keep the historical catalog and pins intact; these listed changes
are exceptions, not a general permission to regenerate existing pins.

## Compatibility boundary

`check_support=False` on either Python function is **experimental**. It skips
the support gate; the 1.0 compatibility promise applies with the default
`check_support=True`. Existing bypass paths can produce C++ that fails to
compile or does not match Pine behavior. Those are defects under the emission
invariant, which applies with either value of `check_support`; see the
[cases that are still open](codegen-coverage-gaps.md).

The package installs one command, `pf-cpp-allowlist [FILE ...]`, which checks
generated C++ against the allowlist. It reads UTF-8 files or standard input
(`-` or no files) and prints each finding with its file, line, column, rule
and reason. A completed check exits with `0` for no findings or `1` for one
or more findings.

The package makes no exit-code promises for shell wrappers or gate scripts.
For transpilation, use the Python exception and return-value contract or the
JSON `ok`/`diagnostics` contract.

Generated C++ has a separate runtime pairing requirement: from 1.0.0 on,
codegen `X.Y.Z` supports only engine `vX.Y.Z` with that release's generated
headers and static library; prerelease tags match exactly. (The 0.x releases
pair by the `pineforge-release` image's record instead; see the README.)
Regenerate C++ and relink strategy libraries on every pair change.
`PF_ABI_VERSION` equality alone is insufficient. See
[CONTRIBUTING.md](../CONTRIBUTING.md#engine-pairing).
