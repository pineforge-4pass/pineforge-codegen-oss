# Non-finite int TradingView trade evidence: a Pine int holding an infinity

A public probe for a nonfinite Pine int and its unedited TradingView trade export. It contains
no closed or scraped source. Exported on 2026-09-29 from TradingView on
`BINANCE:ETHUSDT.P`, 15-minute chart (`2025-04-01` through `2025-04-04`; the
export covers the whole requested range). The tape's `Date and time` column
is the exporting account's chart timezone, Asia/Taipei (UTC+8). A test finds
the tape through `tests/_private_fixtures.py`.

| File | sha256 |
|---|---|
| `int_inf.pine` | `2ff7116658ee3b6740c6fe0cd96ddf1a457270692a54c475b0dae997c657e1a8` |
| `int_inf_tv_trades.csv` | `30bae365cf898bc0dcf14300f5898731b2c0eadb7ebc257fb0df1f5e7b7c013f` |

One leg per UTC hour (`hour % 9`), entered at the hh:00 bar's close under
`process_orders_on_close`, closed by `strategy.close_all()` at the hh:15 bar's close with a
comment that reads out `int iInf = math.floor(100 / z)` and `int iNaF = math.floor(z / z)`
(`z = close - close`, a series zero): comparisons against -5, 0 and 5, `str.tostring`, `na()`
and `nz(v, -1)`. Every exit reads the same: the infinity
orders above every number (`> -5`, `> 0`, `> 5`, `>= 5` hold; `< 5`, `<= 5` do not), while
`==` and `!=` are both false and `str.tostring`, `na()` and `nz()` treat it as na; `floor(NaN)`
compares false throughout. Every leg -- a 0.02 control, a float +Infinity, the int
infinity, the int infinity entered only `if iInf > 0`, na, an int declared na, `floor(NaN)`
and a float -Infinity -- enters: the non-finite ones at the default 0.01.
`tests/test_e2e_nonfinite_int.py` replays the tape on the corpus 15m feed over TradingView's
range; the engine half (an infinite `strategy.entry` quantity trades the default quantity) is
pinned in pineforge-engine's `tests/fixtures/nonfinite_entry_qty`. `tests/test_e2e_made_chart.py`
holds the script to the same on made prices. On PR #149 the replay
misses every IINF, GINF and INAF trade, and no comparison of the infinity holds.
