# C6 TradingView trade evidence

These are public probes written for C6 and their unedited TradingView trade
exports. They contain no closed benchmark source or artifact. Exported on
2026-09-24 from TradingView on `BINANCE:ETHUSDT.P`, 15-minute chart,
`2025-04-01` through `2025-04-10`:

- `ta_tr_bar_zero.pine` (`c6-ta-tr-bar-zero`)
- `number_rendering.pine` (`c6-number-rendering`)
- `number_edge.pine` (`c6-number-edge`)
- `number_pattern.pine` (`c6-format-pattern`)

A test finds a tape through `tests/_private_fixtures.py`. The `ta.tr` tape
enters on its first chart bar, and the Signal says that the bare `ta.tr` is na
there. The three number tapes' entry Signals carry each numeric
string, keyed by the prefix before `:`. The E2Es cross-check these Signals
against independent codegen traces and trades on the engine's chart feed.
