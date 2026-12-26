# Composition TradingView trade evidence (wide products, lazy clocks and helper loops)

Synthetic integration probes picked onto codegen main (PR #151) and their
unedited TradingView trade exports. They contain no closed or scraped source.
Each was exported on 2026-09-29 from TradingView (`BINANCE:ETHUSDT.P`,
15-minute chart, starting `2025-04-01` through the probe's end date below).

TradingView ran each from 2025-04-01 00:00 UTC (the export's requested and
returned range, `rangeProof: covered`). Every probe trades a fixed quantity
of 1. The tapes' `Date and time` column is the exporting account's chart
timezone, Asia/Taipei (UTC+8). A test finds a tape through
`tests/_private_fixtures.py`.

| Probe | End | sha256 of the `.pine` | Tape sha256 | Entries |
|---|---|---|---|---|
| `cgint7_int_products` | 2025-04-08 | `b47011c54ee3b110fda6adc6107017cfee9481fd1fe57acda7e3766d64cf3ede` | `a9ddf761111a7abca93d347017200aea4c11b82c87790e0b636e1373045dfc77` | from 12:00 UTC on |
| `cgint7_lazy` | 2025-04-05 | `ce043ca7e55e6ede18b4b390bb1af630340c08879769e01760edde66fb181995` | `c88781858929975242e28bef47476c6e8d18a601b010ae48f602f3a3908305ec` | one row per bar |
| `cgint7_loop_products` | 2025-04-08 | `077ea67d7e8fda01191c7b154ff223306bd7c32dae4c43a9fe83ea0cde5efb07` | `ec665d696fb16a990eb73a61fe289444a83e42362d1259dd45f4961f045be8c1` | from 12:00 UTC on |

- `cgint7_int_products` enters on the bars at minute 0 and 30 and closes on
  the bars at minute 15 and 45; each close's comment joins `pm`, `ag`, `w`,
  `r`, `dv`, `dd`, `zz`, `fl`, `p`, `q2`, `pr` with `|` (the probe's header
  names each). TradingView computes every integer exactly in 64 bits: a
  Park-Miller step over a `var int` and over an int array's element, a product
  past int32 whether a `%` or `/` reads it or not, an input's, a function
  parameter's, an `na` operand's (`NaN`), and in a 60-minute payload the
  history of a global holding `bar_index * 86400000` (`p`, past int32 from the
  second day), of a script variable's product (`q2`) and a product a `%`
  reads (`pr`). Main at PR #151 does not compile the probe (the payload's `g[1]`
  indexed a scalar) and, without `p` and `q2`, reads `ag` wrapped on every
  exit; the modulo/division rule alone reads `w`, `zz` and `pr` wrong on most exits or on all;
  earlier builds before the composition read `p` and `q2` wrapped on most
  exits.
- `cgint7_lazy` spells on every bar the last values of `ta.roc` / `ta.change`
  in an if block whose head reads `t(bar_index)[1]` below a lazy `and`, of
  `ta.mom` in a value-form if and a nested if whose heads call `isNew(s) =>
  inS(s) and not inS(s)[1]`, and of a ternary whose head reads the lazy call
  history beside a lazy `ta.change`: `bar|r|c|v|m|b|e`, flat bars as the
  entry's name and bars holding the position as the close's comment. Main,
  the hold-last clock alone and lazy call history alone each read some of `r`, `c`, `v`, `m`, `b`,
  `e` differently (lazy call history alone: `r`, `c` on nearly every row; hold-last clock
  alone: `r`, `c`, `m`, `e` on most rows, `b` on some): the fields need both
  rules.
- `cgint7_loop_products` samples like `cgint7_int_products` (`s|w|q|v`): a
  60-minute payload's `request.security` helper loop summing its counter
  times 86400000 over `0 .. bar_index % 40` (past int32 from 7), the same
  loop over `(i * 1000000007) % 2147483647`, and both loops on the chart.
  TradingView computes every sum exactly; a helper loop's counter was a
  helper-bound name the payload's 64-bit rule left 32 bits wide (the requested-context
  meeting main's rule), which overflowed.
