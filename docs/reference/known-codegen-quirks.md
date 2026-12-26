## Known codegen quirks (read before changing)

These bit us once and are now pinned by `test_compile_smoke.py`'s
`test_regression_*` cases. Treat the regression tests as canaries — if
you weaken one of these rules, its test will tell you.

1. **`year(time)` / `month(time)` / `dayofmonth` / `dayofweek` /
  `hour(time, tz)` / `minute` / `second` / `weekofyear`** — BOTH the
   function-call form and the bare variable form lower to the engine's
   cached, timezone-aware `pine_<field>(ts_ms, tz)` helpers
   (`session_time.hpp`): the variable form via `BAR_BUILTINS`
   (`pine_year(current_bar_.timestamp, syminfo_.timezone)` …), the
   function form via `visit_call.py` (a guarded `pine_hour(ts, tz)`),
   so the two forms agree for present timestamps. A function-call `na`
   timestamp uses epoch zero; `weekofyear(na)` returns 1, as covered
   TradingView UTC and New York tapes show. The two-arg form uses the explicit tz; the
   one-arg form defaults to `syminfo_.timezone` (engine
   `SymInfo::timezone`, "UTC" by default). No inline
   `setenv("TZ")+localtime_r` lambda is emitted: per-call tzset churn
   caused a macOS notifyd IPC storm.
   Chart display TZ is a separate engine slot (`chart_timezone_`,
   `strategy_set_chart_timezone`) intentionally NOT consulted by these
   builtins; harnesses validating metrics against TV exports for
   non-UTC charts must still set chart_tz to match the chart's TZ at
   export time.
2. **Matrix-returning methods** (`inv` / `pinv` / `transpose` / `copy` /
  `submatrix` / `concat` / `diff` / `mult` / `pow` / `eigenvectors` /
   `kron`) live in `MATRIX_RETURNING_METHODS` (`codegen/tables.py`).
   `concat` gives back its first matrix, grown; the others give a new one.
   Both `_register_global_aggregate_member_types` (codegen/base.py) and
   `_visit_var_decl` (codegen/visit_stmt.py) consult this set to declare
   the LHS as the matrix the call gives (`matrix_overloads.matrix_result_spec`)
   instead of the analyzer's default `double`; `mult` by an array gives an
   array. Methods returning primitives (`det`, `rank`, `trace`, …) or arrays only
   (`row`, `col`, `eigenvalues`) must NOT be in the set: `_type_spec_from_expr`
   types those as arrays in both the method and the namespace form
   (`matrix.row(m, 0)`), as it does the array methods that build a new array
   (`array_binding.array_result_spec`, for example `abs`, `standardize` and `sort_indices`), so an
   untyped LHS is declared a vector (`tests/test_e2e_untyped_collection_results.py`).
3. **`str.format` / `str.tostring` / `log.*` number text.** The emitted
   helper in `codegen/tv_number_format.py` takes typed format arguments and
   renders TradingView's `#,###.###` default for `str.format`, its
   `{0,number,...}` styles and apostrophe quoting, and `str.tostring`'s
   `#.##########` default, custom `#`/`0`/`%` patterns, percent and volume.
   `format.mintick` delegates to the engine's tick-rounding formatter. It hands
   over the run's price scale, which gives the places: 1.5 on a tick of 0.1 is
   `1.50` at a scale of 100. Without a scale the tick gives them (`1.5`).
   The helper is emitted when any syntax child calls a formatter
   (`iter_ast_nodes`: `_walk_ast` skipped a tuple literal, so a
   `request.security` tuple payload's `str.tostring` left it undeclared;
   `tests/test_e2e_tostring_tuple_payload.py`), or when the body joins an array
   of floats. `array.join` writes a float as Java does without a pattern: all its
   digits, at least one behind the point (`2.0`), and an exponent below 0.001 and
   from ten millions on (`5.0E-11`). A list that TradingView types as one of whole
   numbers shows the whole part of each, `1,1` for `array.from(1, 3 / 2)`, while
   the numbers keep their fractions. `array.abs()`, `array.standardize()` and
   `matrix.eigenvalues()` make such a list of whole numbers, and `matrix.inv()`
   such a matrix, though the C++ holds floats. A parameter without a type holds
   whole numbers when every call gives it some (`loop_types._ShownListQuery`).
   When another call gives it decimals, PineForge writes these whole numbers as
   decimals too; TradingView goes by each call.
   A number has all the digits of its shortest round-trip decimal
   (`std::to_chars`), however wide the pattern is; a pattern rounds those digits
   half-up at its last place and pads required fraction places with zeros.
   That is `str.tostring` with a pattern; without one, and in `str.format`, a half
   goes to the even digit, by the number's exact value (`1.25` under `#.#`
   prints `1.2`).
   A whole number has all its digits below 2^58; from there to 2^63 its last
   digit or two are zeros. Without a pattern a number of 10^21 and more has an
   exponent (`1E21`), and so has one of 10^-21 and less (`1E-21`).
   An infinity prints `∞` in `str.format`, `NaN` in `str.tostring`, but
   `Infinity` with `format.mintick` and `NaNT` with `format.volume`.
   A pattern is read as Java's `DecimalFormat` reads it: a text, the places for
   the digits and a text again, and behind a `;` the two texts of a number below
   zero. Places behind a text go on counting, and all of the text stands at the
   end: `1.5` under `0 0` prints `02 `, `1234.5` under `# ##0.00` `1234.50 `.
   Quotes hide a sign. A `%` multiplies the number by 100, a `‰` by 1000,
   and the places behind the last comma are the size of a group. With a `%` in
   its pattern `str.tostring` rounds by the exact value too, a half up, and so it
   does without a point (`0.7` under `#E0` prints `.7E0`, `0.0678` under `#‰`
   `68‰`); with a point and a `‰` it rounds before it multiplies (`0.12345` under
   `#.##‰` prints `120‰`).
   A pattern that Java refuses stops the run, as on TradingView: a place that
   may stay empty on the wrong side (`0#`, `#.#0`), a comma without a place
   behind it, a second point (also behind a text: `#.## pts.`) or percent sign, an
   `E` behind the places without a `0` (`0.00EUR`) or a quote that stays open
   (`_pf_tv_pattern_fault`).
   `str.format` says it in Java's words, `str.tostring` in TradingView's own.
   A negative number that rounds to zero keeps its minus sign in `str.format`
   (`-0`), in `str.tostring` only beside a text and under a pattern with a `%`,
   without a point or without a place: `-0.3` prints `-0 lots` under `0 lots` and
   `000` under `000`.
   TradingView leaves an array or a matrix as it was first filled while every
   value that comes is equal to that, so a calculated minus zero can lose its
   sign there. `array.from` begins with plain zeros, here too
   (`_plain_first_zeros`). On TradingView the past counts (recorded): a list that
   has held another number takes the sign, also when nothing but plain zeros is
   left in it. `set`, `fill`, `push`, `insert` and `unshift` of an array and `set`
   and `fill` of a matrix all go by that there; here they always write the zero
   as it comes, as 1.16.0 did. A script that wants no sign adds 0.0 to the value.
   `array.sum` of minus zeros gives 0, as on TradingView. So does `array.avg`;
   there it gives -0 for an array that has never held another number.
   `array.sort` puts -0 before 0 there; here the two count as equal.
   An empty pattern (`str.tostring(x, "")`) isn't the same as none: it groups by
   three, has every place behind the point and no 0 in front of it (`-.5`). The
   fourth argument of `pine_str_tostring_tv` says that the call has a pattern.
   `format.percent` always writes two places, and `NaN%` for a missing number;
   `format.volume` writes up to three places from a thousand on (`12.345K`).
   `tests/test_tv_number_format_rounding.py` pins the edge cases on
   AppleClang arm64 and GCC 13 Linux amd64.
   `str.format` reads its pattern as Java's `MessageFormat` does: once, from
   left to right, before it looks at an argument. A fault in the pattern stops
   the run first, then an argument that isn't of its placeholder's type
   (`tests/test_coded_run_stops.py`). `{0,date,...}` and `{0,time,...}` print a
   time in milliseconds, in UTC, through the engine's `pine_str_format_time`
   (`tests/test_str_format_patterns.py`), which also stops the run at a letter
   that is no pattern letter. A missing time prints as the first moment of 1970.
   `{0,choice,0#none|1#one|1<{0} of them}` takes a text by the number, as Java's
   `ChoiceFormat` does, and reads one with a brace in it as a pattern once more.
   The lowering is `visit_call._str_format_expr`, shared with
   `log.info` / `log.warning` / `log.error(fmt, arg0, ...)` (TradingView:
   the second overloads of `log.*()` have "the same parameter signature and
   formatting behaviors as str.format()"; the arguments used to be dropped);
   `log.*(message)` logs its message as is. A generated program has the helper
   in itself and asks the engine only for `format.mintick` and for dates and
   times. For programs written in C++ the engine's own `str_tostring` and
   `str_format_values` read and write numbers by the same rules
   (`pineforge/str_utils.hpp`); its `str_format` puts texts into plain `{i}`.
   `tests/test_e2e_tv_number_rendering.py` pins 28 numbers as TradingView's order
   Signals spell them, while `tests/test_e2e_log_format.py` pins dynamic log lines.
   `signatures.py` names the first `str.format` parameter `formatString`,
   and the call visitor binds `str.format(formatString="...")`. `str.format`
   and a log call take their first two values by name as well, `arg0` and
   `arg1`, in any order (`builtin_keywords._bind_logged_values`). Whether
   TradingView takes a name from `arg2` on, or `arg1` without `arg0`, isn't
   recorded: the text of such a call stands as it is written, and `PF-W1558`
   names it.
4. **Per-call-site TA cloning.** Multiple `ta.sma(close, ...)` call
  sites need separate `ta::SMA` instances (one per call site),
   addressed via `_cs0`, `_cs1`, … suffixes. The analyzer assigns
   call-site indices in `ctx.func_call_cs_map`; the codegen's
   `_active_call_site_idx` machinery threads them through user-defined
   functions. When adding TA dispatch, make sure the new path respects
   `cs_info` / `_func_cs_var_remap`. A helper reached through a second call
   of its caller runs as a context-sensitive instance (`g__ni1`,
   `_build_func_instances`) with fresh copies of the path's TA, `var`,
   fixnan and history-read local (`f := ... f[1]`) state;
   `tests/test_e2e_nested_path_series.py` pins the locals. Such an instance takes the parameter and return types
   of the written call it runs, as that call's `_csN` clone does
   (`type_call_site_idx`): typed from the shared inference, an untyped
   string parameter was a double (`tests/test_e2e_nested_instance_param_types.py`).
5. `**Series<T>` ring buffer.** Bar-related fields (`close`, `high`,
  `low`, `open`, `volume`, derived `hl2/hlc3/ohlc4/hlcc4`) auto-promote
   to `_s_<name>` series whenever the script reads them with `[k]`. The
   analyzer registers them in `ctx.series_bar_fields`; the codegen
   declares `Series<double> _s_close;` etc. and pushes the current bar's
   value at the top of `on_bar`. `pivot_point_levels` reads the
   PREVIOUS bar's HLC (`_s_high[1]`, `_s_low[1]`, `_s_close[1]`) on the
   free-function `anchor=true, developing=false` route. Other forms use the
   TA1 anchored-period class.
6. **`request.security` is strict.** It takes TradingView's eight
   arguments, and its `currency` converts the bars of any symbol.
   With `calc_bars_count` a request reads only the last bars of its series.
   The count is a literal, an input or another value fixed before the first
   bar, and `request.security_lower_tf` takes it, too. In a request of the
   chart's own symbol and timeframe, however that timeframe is written, it
   holds for the whole script. Only the run knows the chart's timeframe, so
   the emitted class lists what each request says (`last_chart_bars`) and the
   engine decides. A number of zero or less stops the run. One that turns out to
   be missing or infinite is no number, like a written `na`.
   Another symbol reads its pinned feed, `ignore_invalid_symbol`
   honoured ("Requests of other symbols" above), or lowers to na or a
   deferred refusal ("Requests with no data").
   Chart-symbol aliases resolve by lexical
   binding, so a local rebind cannot taint an unrelated global. A helper
   parameter is the chart's symbol when every call of its helper binds one
   to it, through further helpers' parameters too (a method's or an
   overloaded helper's parameter stays refused), and each call path's
   symbol, Heikin-Ashi or plain, is part of its request's context
   (`tests/test_security_symbol_helper_param.py`). A symbol
   that can select another symbol is the string the run computes, before
   the first bar or where the line is reached: the chart's own reads the
   chart and another one its pinned feed, or stops the run where read
   (never the chart's bars in its place); one reaching display sinks only
   warns, and is `na` for another symbol. Safe
   forms include `syminfo.tickerid`, the empty string
   `""` and `ticker.inherit/standard/heikinashi(<chart sym>)`
   (`ticker.inherit`'s symbol is its second argument), and a `?:`, an `if`
   or a `switch` with such a form in every arm. `syminfo.ticker` reads the
   chart's own market, too, but it names no exchange. Where the chart's
   isn't TradingView's first choice for that ticker, TradingView reads
   another market, so `PF-W2020` warns of each such request
   (`tests/test_ticker_without_its_exchange.py`), and the run stops before
   its first bar if the host has told that market as `pro_name`
   (`tests/test_ticker_beside_another_listing.py`). An input that starts
   empty can select the chart's or another symbol, as a ternary does. The
   id names the candles as well, plain or Heikin-Ashi, on each bar anew
   ("Candles of a request" in the support contracts).
   `gaps` and
   `lookahead` must be the literal `barmerge.gaps_*` /
   `barmerge.lookahead_*` member access (codegen does not parse other
   shapes). `barmerge.lookahead_on` is ACCEPTED with a repaint WARNING —
   engine-supported (first-intrabar publication; script-tf publish gating
   for finer-than-chart targets): see `_check_request_security`'s lookahead
   branch and `test_request_security_lookahead_on_kwarg_warns`. The old
   "hard-rejected" wording here was verified stale against the code on
   2026-07-07 — do not restore it. The `timeframe` argument, when a string
   literal, is refused at translation when it is no Pine timeframe (`"4H"` is
   none, four hours are `"240"`): "TF literal validation" in
   [support contracts](support-contracts.md).
7. `**SUPPORTED_LOG`** gates `log.{info,warning,error}`. Without it,
  typos like `log.foo("x")` previously emitted a dead empty-string
   statement. Don't remove the gate.
8. `**CLOSED_TRADE_ACCESSOR_METHODS` vs `OPEN_TRADE_ACCESSOR_METHODS`**
  are intentionally asymmetric. `opentrades` has no `exit_*` fields
   in Pine v6; both lack `direction`.
9. **Preserve `na` at numeric boundaries.** A `double`
  expression reaching an `int` / `int64_t` slot, or an integer crossing
   between those widths, must go through
   `helpers.na_preserving_int_cast` (`is_na(_pf_v) ? na<int>() :
   (int)_pf_v`), applied by `types._coerce_int_slot`. An *implicit*
   narrowing of a NaN is undefined ([conv.fpint]) and the compilers
   disagree: AppleClang arm64 and g++ aarch64 give 0 at every `-O`,
   g++ x86-64 gives `INT_MIN` at `-O0`/`-O1` and 0 from `-O2`. The
   engine's contract (`include/pineforge/na.hpp`) is that an integer
   `na` IS `std::numeric_limits<T>::min()`, which is what `is_na(T)`
   tests. The cast helper checks the original numeric type before narrowing:
   converting `na<int64_t>()` to `double` first loses its sentinel. A finite
   `double` outside the range of `int` or `int64_t` stops at the largest whole
   number of that type, or at its negative. A NaN narrows to `na`, and so does
   an infinity. Dynamic
   history and matrix indices use `pine_index_int_cast` for the same
   reason. One bench slot booked one trade more at `-O3` than at `-O1`
   from the same source; TradingView agrees with `-O1`. A plain
   `(int)x` cast does NOT fix this — it only silences the warning; the
   `is_na` test is what makes it defined. Where the value is needed is
   decided by `types._emitted_value_is_double`, which is deliberately
   NOT `_infer_type(node) == "double"`: `_infer_type` answers "what
   does this slot hold" (Pine's `int` for `math.round(x)`, whose
   emission is a `double` `std::round(x)`) and falls back to `double`
   for shapes it cannot resolve (integer arithmetic, loop binders,
   colour constants, `bar_index`). Both directions of that mismatch
   are enumerated there; extend it, not `_infer_type`, when adding a
   lowering. A place that takes the C++ text as it is, such as a store or an
   argument, goes through `types._coerce_raw_slot`: it also converts a whole
   number that is worked out from inputs or constants (`k = length * 2`). Such
   a number counts as a whole one in a calculation and a comparison, and its
   slot is a `double`. The check that keeps the class closed is the compiler:
   `tests/test_na_int_narrowing.py` compiles a per-site battery with
   `-Wfloat-conversion` and requires an empty diagnostic list.
   Numeric values entering a boolean context must use the Pine truthiness
   helper: `na` is false, while C++ would treat both NaN and the integer
   `na` sentinel as true. `types._coerce_bool_expr` covers `if` / `while` /
   ternary / `and` / `or` and user-function or TA bool parameters, and `==`,
   `!=` and a `switch` between bools of which C++ keeps one as a number, as it
   does with the past of `ta.crossover()`
   (`types._compares_a_bool_kept_as_number`);
   compile-time literals and already-boolean values are proven non-`na` and
   stay native. `tests/test_na_truthiness.py` pins the generated form and
   runtime rows. The integer narrowing and truthiness batteries together are
   the closed conversion-site check. An int of TradingView is not always a
   finite whole number: it can be na, it keeps the +Infinity of a division by
   zero, and it keeps the fraction of a quotient (`n = 5`, then `n /= 2`, is
   2.5), wherever it is stored
   (`tests/test_fraction_in_a_whole_number_place.py`). One question decides the
   storage of a variable of the script, a function or a block, of a `var`, a
   history, a field, a parameter, a script function's result, a part of a tuple
   and the counter of a loop, to which its start and its step are written: is
   every value written there always a finite whole number
   (`types._plan_index_int_reads`)? If not, it is a `double`, and so is every
   other place that has one type with it: the same part in the tuples of the
   other arms. Such a counter counts like a float (`types._counted_loop`); na
   alone does not make a counter one, for a loop from or to na makes no pass.
   `timestamp()` of numbers is never na: on TradingView a missing part of the
   date, as `month[1]` is on the first bar, counts as 0
   (`visit_call._date_parts_that_can_lack`). Month 0 is the December before, day
   0 the last day of the month before. A missing year is the year 0. A date
   before 15 October 1582 counts by the old calendar, and in a zone by its
   standard time of today, as on TradingView (`tables.OLD_DATE_BODY`).
   `str.format_time()` writes it by the old calendar, too. `year()` and the
   other readers of a time count by today's calendar, there too: the day of
   `timestamp(1200, 5, 17)` is the 24th.
   The whole numbers in all arrays, matrices and maps of a script, the keys of
   maps too, are one place, with the variables of `for ... in` over them: an
   array has many names, and each can write to it. An inverse of whole numbers
   is one of whole numbers in Pine and holds floats, and so are some results of
   arrays (`signatures.pine_collection_result`): a parameter for whole numbers
   that takes one writes these floats there.
   So one such value that can be written there makes all these containers hold
   doubles (`types._element_cpp_type`), which are exact up to 2^53. As a key
   of a map an infinity is an entry apart from that of na. An infinity can be
   written when a written value contains a division by anything but a fixed
   number other than zero, or `math.exp` / `log` / `log10` / `pow` of
   something not fixed. A fraction can be, when it contains a quotient that is
   no fixed whole number, or a mean. And na can be, when it contains `na`, an
   earlier value (`x[1]`), a built-in that `signatures.NEVER_NA` does not name,
   an input with the default na, an element read at an index that can be, an
   array or an object made without a value, or a block or a function that can
   end without one. All of them are
   followed through names, fields, elements, signs, sums, products, selected
   values, parameters and script functions (`types._can_be`,
   `types._whole_number_parts`). A method call whose receiver has no type where
   it is written, as `v.twice()` in `f(v) => v.twice()`, is a call of each method
   it can mean (`types._possible_callable_args`): the copy of `f` tells which one
   runs, and their results have one type. In the same way a parameter without a
   type, as `list` in `add(list, v) => list.push(v)`, stands for a list of each
   type that a call hands it (`types._collection_specs`). A list, an object and a
   tuple are no number, so nobody asks whether one is missing: where no
   signature tells what a call gives, as with `array.from(close, open)`, its
   type does (`types._kinds_without_signature`). And a list of numbers holds
   numbers alone, whatever other lists the script has.
   An earlier value, such a built-in and such an
   element become a `double` where they are read, but not where nobody reads
   them, as in a line that is only `sizes.put("a", 1)`
   (`types._missing_number_cpp`), so a missing number is the na of a `double`
   for whoever takes it. Where another call of the function hands over a color,
   a bool or a text, each copy goes by its own call (`types._is_number_here`).
   Who reads the number does not matter, and every read
   takes it as it is: it compares and calculates like a float, as recorded on
   TradingView. +Infinity is above every number,
   and `==` / `!=` with it are false. Adding a number, multiplying or dividing
   by one leaves it infinite, `-n` is minus infinity, and `n - n`, `n % 2` and
   `n * 0` are na. `math.max(n, 5)` is infinite, `math.min(n, 5)` is 5 and
   `math.sign(n)` is 1. `na()` is true, `str.tostring()` gives `NaN`, and an
   entry quantity of it trades the default quantity (the engine's rule;
   `tests/test_e2e_nonfinite_int.py`, `fixtures/nonfinite_int_tv`). As an
   index, a row or a column of an array's or a matrix's call it stops the
   script. Everything else that needs a whole number of C++ reads na: a length,
   an offset in bars, the size of a new array, the count of `str.repeat`, the
   occurrence of `str.replace`, a time, a coordinate, a channel of a color. All
   this is as in version 1.16.0; what TradingView
   does there is not recorded. A missing offset in bars is another matter:
   TradingView reads the bar itself there, so `high[ta.barssince(x)]` is the
   bar's own high before the first event (`run_stops.missing_offset_as_zero`).
   And an infinite limit is never reached: with an infinite count
   `strategy.risk.max_cons_loss_days` lets the script trade on, as recorded on
   TradingView, and `max_intraday_filled_orders` does so by the same rule, which
   is not recorded for it (`helpers.limit_int_cast`). Minus infinity stops the
   run, as every count below 1 does; that is not recorded, either.
   A loop from an infinite start or to an infinite
   end, up or down, goes on until something in it leaves it
   (`visit_stmt._for_test_and_advance`).
   Among the elements of an array,
   `array.sort`, `array.sort_indices`, `array.mode`, `array.median`, the two
   percentiles, `array.min` and `array.max` with a rank, the binary searches and
   `array.abs` take an infinity as a number: minus infinity is the first and
   +Infinity the last of all numbers, and na comes behind it. A sum, a mean, an
   extreme without a rank, `array.indexof` and `array.includes` skip it like na,
   and `array.standardize` leaves it infinite (`tables._is_na_alone`,
   `tables._is_na_or_infinite`, `tests/test_array_missing_elements.py`,
   `tests/test_array_recorded_values.py`).
   It is also na where C++ still keeps a whole number
   (`types._index_int_in_slot`): a place that takes something that is no number
   as well, such as an untyped parameter that another call gives a color. A
   fraction is cut there, a finite number beyond 2^63 stops at 2^63,
   and na is the smallest number of the type, which each read turns into the na
   of a `double`. A whole number that isn't known to stay below 2^53
   (`types._leaves_exact_range`) has the same storage, by the same walk: a whole
   number of TradingView is a double, and its sums, differences and products are
   rounded to 53 bits ("Int products" in
   [support contracts](support-contracts.md)). A number that is always a finite
   whole number and is known to stay below 2^53 is an ordinary whole number of
   C++, whoever reads it.
   An index of `array.get` or `array.set` is taken at once where it lies in the
   array, in a `double` as well as in a whole number of C++. Only any other one,
   such as a missing or a negative one, goes through the whole check
   (`tables._checked_array_index_prelude`, `tests/test_array_checked_access.py`).
   The other direction: a non-constant integer reaching a user-defined
   record's `float` field (`Cell.new(v = bar_index)`, an epoch) is
   converted where the designated initializer would narrow it, an
   integer na to na (`types._coerce_double_slot`): it did not compile
   (`tests/test_e2e_udt_float_field_ctor.py`, tape
   `fixtures/array_history_tv/uctor_float`); an expression of int
   literals a double holds exactly keeps its spelling. A `:=` to such a
   field converts the same way: it compiled, but an int na became
   -2147483648 where TradingView's field is na (tape
   `fixtures/array_history_tv/uassign_float`).
   Float destinations share the same original-type check: an integer `na`
   becomes floating `na` before a write, numeric branch join or float argument.
   Explicit float declarations retain double storage, including integer
   initializers followed by fractional writes. Integer arithmetic takes no
   missing operand: a number that can be na is a `double` before it gets there.
   `tests/test_e2e_na_float_boundaries.py` checks native values and quantities.
10. **An inline `input.*()` call is one leaf of a TA length.** TA ctor
   args (and derived / user-function lengths) reach the codegen as Pine
   source spellings. `pine_spelling.py` keeps an inline input call whole
   there — keyword args included, strings escaped — and the codegen
   masks its argument text (title string, keyword names) out of every
   identifier scan, so `ta.ema(close, input.int(9, "fast"))` gets the
   same reset, placeholder and manifest entry as
   `len = input.int(9, "fast")` + `ta.ema(close, len)` (issue #132; the
   title used to read as an unknown identifier). An inline call is
   admitted exactly when its bound spelling would be input-backed
   (`_is_stable_inline_input`: not a source input, constant defval); a
   length that is otherwise a series stays refused. A generic `input()` is
   the same leaf in a declared length (`len = input(9) + 1`:
   `_expr_is_stable` admits it through `_is_stable_inline_input`;
   `tests/test_e2e_generic_input_length.py`), and it is the type of its
   default -- `input("x")` a string input, `input(3)` an int one,
   `input(true)` a bool one -- for its member, the static-input
   initialisation and the inline read alike (`_input_getter_for_call`; a
   string default assigned a `std::string` to a double member;
   `tests/test_e2e_generic_input_types.py`). The input manifest
   lists every global-scope input call, inline ones too, with `title` =
   the key the C++ reads it by. `tests/test_e2e_inline_input_ta_length.py`
   pins it end to end, for every TA constructor.
11. **A lookback that is a `compute()` argument goes to `compute()`.** Most
   `ta::` classes take their length in the constructor and only sources in
   `compute()`. `ta::Change` splits it: the constructor's `max_length`
   only bounds the kept history, `compute(src, length = 1)` reads the
   lookback, so `TA_COMPUTE_ARGS["change"] = [0, 1]` (analyzer) sends the
   length to both — without it every `ta.change(src, n)` was a one-bar
   change. `ta::ValueWhen` is the mirror image: `occurrence` always reached
   `compute()`, but the history bound is the constructor's `max_occurrence`
   (default 1, two values kept), so `TA_PERIOD_ARG["valuewhen"] = 2` sends
   it to the constructor as well (it sat in `TA_NO_CTOR`, and every
   `occurrence >= 2` read `na`). `ta.vwap`'s default anchor keeps the
   historical VWAP route; every other anchor is carried in the anchored
   shim's per-bar compute arguments. `ta.alma`'s `floor` and `ta.kc` /
   `ta.kcw`'s `useTrueRange` are constructor arguments.
   The routing table is the
   ANALYZER's `TA_COMPUTE_ARGS` (analyzer/tables.py):
   without an entry every non-constructor argument goes to `compute()`, so a
   new TA whose `compute()` in `ta.hpp` does not take every such Pine
   parameter needs one. The one-arg `ta.highest` / `lowest` / `highestbars`
   / `lowestbars(length)` forms (positional or `length=`) read high / low
   (`TA_LENGTH_ONLY_DEFAULT_SOURCE`). `tests/test_e2e_ta_argument_routing.py`
   compares every routed spelling with a spelled-out reference, every warned
   one with the pre-C5 (e6a64cd) build of the same script, and pins every
   refusal. `tests/test_e2e_ta_change_length_and_input_keys.py`
   pins `ta.change` bar by bar against `src - src[n]`,
   `tests/test_e2e_valuewhen_occurrence.py` `ta.valuewhen` against a
   spelled-out chain, `tests/test_e2e_vwap_anchor.py` `ta.vwap` against a
   spelled-out anchored VWAP.
12. **One key per input, whichever path reads it.** A `get_input_*()` read
   keys the input by `_get_input_title(call, ...)`, the string the manifest
   lists: the title's value (`_input_title_value`: a literal, a `+` of
   constants, or a never-reassigned non-`var` global name bound to one;
   `_check_input_titles` refuses any other title before generation), else
   the name of the declaration holding the call
   (`pine_spelling.input_binding_names`: `v = input.*()`, or a call nested
   anywhere in a declaration's value, `var` or not — TradingView: "If not
   specified, the variable name is used as the input's title"), else `""`.
   The name comes from the call node, not from the caller, so the member,
   the TA reset, a
   request.security timeframe and an alias's read (`b = a`) agree; a call
   re-spelled for a derived length carries it as `title=`, since the
   re-parsed node has no declaration. `_input_key_literal` spells the key
   as a C++ literal (a title holding `"` or `\` used to break the TU).
   `input_keys.assign_input_keys` normalizes later explicit duplicate titles
   to `<title>#<n>` before helper copying and TA spelling, starting at 2 and
   taking the next ordinal whose key is neither a provable authored title
   anywhere in the script nor already assigned by the pass;
   the first title and all untitled keys retain their previous spelling.
   Remaining shared keys cannot be overridden apart, so `_check_input_keys` warns
   (see "Input keys" above; an untitled call nested in a plain declaration
   used to be keyed `""`).
   `tests/test_e2e_untitled_input_keys.py`,
   `tests/test_e2e_nested_input_keys.py` and
   `tests/test_e2e_input_title_constant.py` pin it end to end.
13. **A precalculated TA site is built like the live one.** A static chart
   TA site (bar-data `compute()` arguments) is precalculated:
   `prepare_script_run()` calls `precalculate()` when the engine allows it
   (no magnifier, empty timeframes), and a call nested in an expression
   then reads `_precalc_<member>[bar_index_]` (a direct `x = ta.foo(...)`
   assignment does not). Only a call that every bar reaches is precalculated:
   one that a bar can skip (in a `?:` arm, on the right of `and` / `or`) is
   stepped on the bars that reach it, in a batch run as in an inline one
   (`_ta_site_uses_precalc`, `tests/test_lazy_edge_ta_batch_clock.py`). So is
   one whose argument reads an expression's history
   (`ta.sma((close + open)[1], 3)`), which is written as the bars run.
   `precalculate()` builds each site from `_ta_run_ctor_args`, the same
   override-aware arguments as the `_ta_initialized_` reset, never from
   compile-time values — those are the input's default (or the placeholder
   `1` for a length that does not fold), and an override never reached a
   nested call. `tests/test_e2e_precalc_input_override.py` pins every
   spelling against literal-length twins. A length read through a plain
   alias of an input-derived scalar (`emaLen = calcEmaLen` over
   `calcEmaLen = swingLen * emaRatio`) is rebuilt from the inputs too:
   the alias is a derived expression of the name it copies
   (`_collect_known_var`), where the reset read the alias's own member
   before the body set it, an EMA of length 0 for the whole run
   (`tests/test_e2e_alias_ta_length.py`, tapes `fixtures/alias_len_tv`).
   Where a runtime constructor argument was narrowed to an integer, a float
   signature slot instead retains its fraction, including VWAP band
   multipliers; integer slots keep their narrowing and preserve `na`.
14. **String escapes are the Pine manual's.** The lexer (`_read_quoted`)
   reads `\n` / `\t` as U+000A / U+0009 and `\\`, `\"`, `\'` as the
   character; any other `\X` reads as `X` ("the character's meaning does
   not change": `\T`, `\r`, `\u`, `\x`, `\0`, ...). A value reaches C++
   through `_cpp_string_escape` (escapes `\n`, `\r`, `\t`) and a Pine
   re-spelling through `pine_string_literal` (spells `\n`, `\t`). A
   multiline `"""..."""` / `'''...'''` literal (`_read_multiline`) is
   everything up to the first three unescaped delimiter quotes, line breaks
   as U+000A and indentation kept; a single-line literal that continues on
   an indented line reads the break as one space (the manual's deprecated
   line wrapping); one never closed is refused at its opening quote. A
   `// @pf-trace` line inside a multiline or wrapped string is text, not a
   pragma: the pre-pass uses the Pine lexer to exclude string spans.
   `tests/test_e2e_string_escapes.py`
   and `tests/test_e2e_multiline_strings.py` pin each escape and the
   manual's multiline examples through the manifest, an override and
   per-bar `str.*` traces.
15. **A history mark makes a call a variable of its block.** `ready and
    ta.sma(x, 5)[1] > t` is written as if the script said
    `tmp = ta.sma(x, 5)` right before the statement and then
    `ready and tmp[1] > t`, as on TradingView: the call is worked out whenever
    the block of its statement runs, and only the read is behind the condition.
    The scripts `marked-1` to `marked-3` in `tests/fixtures/call_memory` work it
    out, and the check sums beside them stand for the right answers. An `if`
    with its `else if` parts is one statement, and so is a `switch`. The same holds for a function of the
    script (`own(x)[1]`) and for an expression with a mark (`(a + b)[1]`), and
    in the script's own scope, a function, a block and a loop's body alike; a
    call in the condition of a `while` is worked out again on every pass. The
    history goes by the chart's bars, as that of any variable of the script: a
    bar that skips the block shows the value given last.
    `codegen/marked_calls.py` writes such a call on a line of its own before
    the statement; one that its statement reaches in any case keeps its place,
    where the values are the same (`tests/test_marked_calls.py`,
    `tests/test_variable_history_by_bars.py`). An array, a matrix or a map
    (`(c ? a : b)[1]`, `make(x)[1]`) always goes before its statement: its
    history takes what it holds when the block ends
    (`tests/test_local_array_history.py`).

    A variable that holds one constant for the whole run, a `var` that is
    never written again too, is that constant wherever it is read
    (`constants-1` and `constants-2` in the same folder). So `c[1]` in a
    block is an expression with a mark: `na` for the bars before the first
    that ran the block, and the constant from then on. Outside of a block the
    variable's own history gives the same.

    **Without a mark a call moves when it is reached, wherever it is
    written** (`places-1` to `places-3`, `clocks-1` and `clocks-2` in the same
    folder): behind `and`, `or` or `?:`, in a block, in a function, in a loop. Its sums, averages, counters and windows
    take one value for each bar that reaches it. `source[i]` goes by the
    chart's bars, and a bar that skipped the call shows the value given last:
    `ta.mom(close, 3)` behind a condition takes away the last close it was
    given up to three bars back. Which of the two a function works with is
    the business of its class in the engine, so the C++ names the same class
    and takes the same step at every place
    (`codegen/ta.py::_ta_plan_cpp_type`, `tests/test_indicator_places.py`). The
    place decides one thing only: a call that a bar can skip isn't worked out
    before the run (quirk 13). TradingView's answers for single calls are in
    `tests/test_conditional_extreme_execution_window.py`,
    `tests/test_e2e_lazy_if_source_clock.py` and
    `tests/test_e2e_lazy_held_source.py`.

    `ta.obv`, `ta.accdist`, `ta.nvi`, `ta.pvi`, `ta.pvt`, `ta.wad`, `ta.wvad`,
    `ta.iii` and the variable `ta.vwap` are no calls. They move on every bar,
    wherever the script reads them: one that a bar can skip is moved at the
    start of the bar, and the read in its place gives the same value
    (`_emit_ta_variables`). Read in a function, `ta.accdist` and `ta.vwap` go on
    with the function's own calls instead, and `ta.vwap` begins anew with the
    first call of a day.
16. **Every call argument is evaluated once.** Pine evaluates each argument
    of a call exactly once per execution; only `and` / `or` and the `?:` arms
    are lazy (a TradingView counting-probe tape, `fixtures/w2_trio_tv/eval_counts`,
    shows every builtin slot below once per bar). A lowering template that
    reads an argument twice, or once per loop iteration, re-runs its C++, so a
    stateful call in it (a `ta.*` compute(), a user function with state) runs
    more than once. `fixnan(x)` did that (TradingView's DMI/ADX helpers then
    double-stepped their RMA), and `nz(x, y)` ran `y` only on na bars. Bind
    such an argument first: `nz` and `fixnan` bind their own, and
    `helpers.evaluate_args_once` binds every argument a template reads
    repeatedly that is not a plain read (`cpp_is_plain_read`: a literal, a
    name or member chain, a literal-offset history read), which keeps plain
    reads byte for byte. `STR_ARGS_READ_REPEATEDLY` and
    `ARRAY_ARGS_READ_REPEATEDLY` (`codegen/tables.py`) list the table-driven
    slots (`math.round`, `str.substring` and `str.replace` bind where they
    lower); add one when a template reads an argument more than once.
    `color.from_gradient` is a warned visual-only stub yielding the na
    colour that still evaluates, once each in parameter order, every
    argument that can have an effect (`_may_have_effects`: any call but a
    pure builtin; `tests/test_e2e_from_gradient_arguments.py`).
    `tests/test_e2e_argument_evaluation_once.py` runs every slot through a
    counting probe and replays the tape; `tests/test_e2e_fixnan_single_eval.py`
    replays a TradingView ADX tape. Keyword arguments take TradingView's
    names -- `nz(source, replacement)`, `fixnan(source)`, `str.repeat(source,
    repeat, separator)` -- and TradingView evaluates them in parameter order
    whatever order they are written in: the support checker binds a call to
    its record in `signatures.py` (`_check_builtin_arguments`, refusing what
    TradingView refuses) and `builtin_keywords` rewrites positionally each
    built-in whose lowering reads its arguments by position: those without a
    namespace, the casts `int`, `float`, `bool` and `string` among them,
    `math.*`, `timeframe.*`, the trade accessors of `strategy.closedtrades`
    and `strategy.opentrades`, and `matrix.new`
    (`tests/test_e2e_builtin_keyword_names.py`). The others bind by parameter
    slot (`str.format_time`, `timestamp`, `time`, `time_close`). In both, a
    keyword that skips a parameter keeps the later arguments in their own
    slots, a skipped parameter takes its declared default, and a keyword the
    call does not have is refused with `PF-E2027` or `PF-E1088` (`PF-E5090`
    for math). In Pine v6,
    `when` on the seven strategy order functions instead reports `PF-E2081`
    and explains that v6 removed the argument: wrap the call in an `if`
    statement (`tests/test_public_issue_286.py`); the rule for every other
    name is covered by
    (`tests/test_e2e_keyword_arguments.py`,
    `tests/test_e2e_keyword_arguments_construct.py`,
    `tests/test_e2e_keyword_hole_binding.py`).
    For `str.format_time`, an omitted format uses `"yyyy-MM-dd'T'HH:mm:ssZ"`
    and an omitted timezone uses the exchange time zone (`syminfo.timezone`),
    as documented in the Pine User Manual's
    [Formatting dates and times](https://www.tradingview.com/pine-script-docs/concepts/time/#formatting-dates-and-times)
    section. Explicit format and timezone arguments retain their values.
17. **A function's last statement is its value.** TradingView returns the
    value of a function's (or an if/switch arm's) last statement, whatever
    the statement: `x := e` and every `x op= e` yield x's new value (typed as
    x: `analyzer._statement_value_type`), `obj.f := e` the field's, a
    declaration `[var] [T] x = e` the variable, a tuple declaration
    `[p, q] = f()` the tuple, and a `for` / `for ... in` / `while` loop the
    value its body's last statement produced on the last iteration that
    reached it (`na` when none did; an if without else or a switch without
    default ending the body is `na` after an iteration that ran no arm).
    A loop behind `=` or `:=` gives that value, too: the parser reads it as
    the value of an `if` that always runs (`_parse_value`).
    `emit_top`'s function emitter and `visit_stmt._emit_body_with_assign`
    handle each through `_statement_value_node` / `_emit_loop_with_assign`,
    and return a value that fits the slot (`_tail_value_fits`, judged from
    the statement, not its emitted local): a scalar in a scalar slot, a
    string, and the handle of a drawing, an object or a collection in a slot
    of its own type (`_left_value_spec` types the function and the arm with
    it, `tests/test_declared_function_values.py`). A function whose
    last statement declares or assigns an object or a collection gives it only
    when some call reads the result, so nobody pays for a copy without a
    reader: a call that stands alone as a statement reads nothing, nor does
    one in the last line of a function whose own result nobody reads
    (`unread_results.py`). A loop as a function's
    last statement has no such type yet: a handle it leaves is dropped. So
    is a handle in one arm of a function whose other arms return a scalar:
    the arm runs, the result keeps its default. Any other last statement
    falls through to the default return. An if without else (an else-if chain
    without a final else, a switch without default) that runs no arm is `na` --
    a numeric or string na, false for a bool, `na<int64_t>()` for an `int` an
    epoch reaches (see "Epoch ints") -- as a function's last statement,
    nested in a taken arm, and as the value a global, reassigned or local
    variable takes, which does not keep its previous bar's value
    (`visit_stmt._visit_selection_value`;
    `tests/test_e2e_if_without_else_na.py`, tape
    `fixtures/open_items_tv/if_tail_na`).
    A tuple reassignment `[p, q] := f()` is a TradingView syntax error
    (CE10156) and is refused, as are a tuple literal as a variable's value
    (`[a, b] = [x, y]`, `t = [x, y]`: CE10156) and a ternary returning
    tuples (`support_checker._check_tuple_literal_value`,
    `tests/test_tuple_literal_value.py`). `tests/test_e2e_function_tail_value.py` replays
    seven TradingView tapes (`fixtures/w2_trio_tv/tail_*`) and compiles the
    handle shapes.
18. **A variable read through history in a function or a method reads
    its call site's history.** TradingView builds the history of a series
    used in a function through each call of it (BINANCE:ETHUSDT.P 15,
    `tests/fixtures/function_global_history`): there `x[k]` on a script
    variable of any type (`var` or not) or on a built-in one is `x` as that call
    site saw it at its latest call at or before `k` bars ago -- one slot per chart
    bar, `na` before the first call, the value at the call even when `x`
    changes later in the bar or the function runs on every bar; each call
    site, a nested one included, has its own. Eleven names keep the chart's
    history there: `open`, `high`, `low`, `close`, `volume`, `time`,
    `time_close`, `hl2`, `hlc3`, `ohlc4` and `hlcc4` (recorded on TradingView,
    as are `bar_index`, `hour`, `ta.tr`, `strategy.equity` and 24 other names
    that follow the rule). On the chart every built-in name has the chart's
    history, in a block too: a name with a dot (`ta.tr`, `timeframe.period`)
    has one Series there that every bar writes. The analyzer records the
    reads (`func_global_history_reads` / `_nodes`) and marks the function
    stateful, so every call site gets its own body; each chart-executed body
    owns an `_fn_global_hist_N` Series on the `udf_series_arg` clock (advanced
    in the on_bar preamble, updated at the body's entry;
    `tests/test_e2e_function_global_history.py`,
    `tests/test_history_in_every_body.py`). A body that only a request runs, and
    a method that one call can mean among several, keep the chart's history. The
    rule holds on requested bars, too (recorded on TradingView for a script
    variable, `hour`, `bar_index` and a constant): a request that calls such a
    function on some of its bars only gets lines of its own, and with them each
    call site's history (`tests/test_history_on_requested_bars.py`). In a
    callable body the clone var remap lists every callable's members for
    nested-instance composition, so a read the analyzer resolved to a global,
    a loop binder or a parameter is not renamed (`_call_site_var_name`):
    renaming a script variable `src` to another callable's `src_cs1` read
    `na`. A callable stateful only through this rule keeps its old shared
    typing when two primitive types meet in one variant, with a WARNING
    (`tests/test_function_global_history_clones.py`).
19. **A binary operator evaluates its left operand first.** C++ leaves the
    order of the operands of `+ - * / %` and of an overloaded operator
    (`std::string`'s `+` and `==`, `std::fmod`) unspecified: AppleClang goes
    left to right, GCC on x86-64 ran `std::string` `operator+`'s right operand
    first. When one operand has an effect
    (`visit_expr._expr_has_ordered_effect`: an array/map/matrix mutation, a
    drawing, an order, a log line, an alert, `runtime.error`, or a user
    function or method doing one or assigning a UDT field) and the other can
    observe it (it is not `_binop_operand_is_order_free`: literals,
    variables, and `str.*`/`math.*`/`color.*`/`ta.*`/`nz`/`na`/cast calls and
    operators over them), `_left_operand_first` emits
    `[&]{ auto __pf_binop_lhs_N = (<left>); return <op>; }()` (`bool` for a
    bool operand: a `std::vector<bool>` element is a proxy), for
    `_visit_binop` and the `request.security` builder alike. `&&`/`||` and
    the relational wrappers already order their operands; every other binop
    keeps its C++ (the 325 corpus, 277 gate and 1,430 population sources are
    byte-identical). TradingView's negative-index tape spells the left-first order
    (`tests/test_e2e_krunerr_array_negative_index.py`);
    `tests/test_binop_operand_order.py` pins the form and the values.
    The parts of a call or a tuple have one question of their own on top of
    this one, `visit_expr._parts_need_order`: does one part have an effect
    that another part can see? Then `_ordered_user_call_expr` (script
    functions and methods) or `_staged_parts_expr` (built-in calls, tuples,
    requested expressions) makes each such part the parameter
    `__pf_call_arg_N` of a lambda, the first part outermost, in the order of
    the function's parameter list, also when the call names its arguments in
    another order. A value is copied, because a later part can change the
    element or the field it was read from; an array, a map or a matrix stays
    the thing itself. A script function that never mentions a parameter does
    not get that argument worked out: the missing value of its type stands
    there instead when the argument has an effect. What a request in the
    function asks for is a part of its text, as the script wrote it
    (`requested_lines.written_payload`). Both the order and the
    argument that is left out are recorded on TradingView for functions; a
    method called with names is not recorded and follows the same rule.
    `tests/test_argument_order.py` pins the form and the values. A call with
    at most one such part keeps its C++. An argument that the C++ has no place
    for, such as a label's tooltip or what an object is given for a `table`
    field, has its turn as well: `_call_keeping_effects` works each earlier
    argument that its effect can change out into a local first
    (`tests/test_argument_order_with_dropped_values.py`). The expression of a
    request follows the same order, because its lines run as lines of the
    script (`requested_lines.py`; `tests/test_requested_call_arguments.py`).
    A request that changes a list of the script and can't have lines of its
    own, as where one line of a loop calls its function twice, is refused (PF-E3126;
    [#779](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/779)).
    Some lowerings bind their arguments anyway:
    `helpers.evaluate_args_once` (quirk 16) those a template reads more than
    once, and the checked `array.*` lowerings receiver, index and value in
    turn.
20. **Four math functions come from the engine.** While a script runs,
    `math.asin`, `math.acos`, `math.atan` and `math.log10` end in another digit
    on TradingView than in a C library now and then (`math.asin(0.507)` is
    0.5317007169557098 there). The C++ calls `::pineforge::source::pine_asin`
    and its like for them, and includes `pineforge/source/pine_math.hpp` only
    when it calls one. `tests/test_running_math_functions.py` pins recorded
    values.

