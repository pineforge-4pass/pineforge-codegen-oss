# Drawing lifetime tapes

Which drawings does TradingView delete, and what does a deleted one read? Each
tape is one TradingView export (BINANCE:ETHUSDT.P 15,
2025-04-01 .. 2025-05-01; the export covers the whole requested range) of the
`strategy.pine` in its folder: `tv_trades.csv` (times at UTC+8) byte for byte with its
`metrics.json` and `meta.json`. A test finds these three through
`tests/_private_fixtures.py`. The probes are synthetic, written for these cases; no closed or
scraped strategy is involved. Every readout is an entry whose comment carries
the values the script read on its bar (the entry fills at the next bar's open).
The `w8b-*` and `w9dg-*` tapes cover box, line and label eviction and collection.

TradingView strategy exports:
`BINANCE:ETHUSDT.P`, 15-minute chart, `2025-04-01` through `2025-05-01`.

The rules, and the tapes that pin them:

1. **A deleted drawing reads like a na handle.** Every getter returns na, every
   setter does nothing (`box.set_top` / `line.set_y2` after the delete still
   read na) and `na()` is true: `w8b-box-evict-readout`,
   `w8b-box-delete-setter`, `w8b-line-delete-collect`,
   `w8b-drawing-na-after-delete`. A getter of a na handle
   reads na too (`w8b-box-evict-setter`: D is still na at `set1` / `set5`).
2. **The collection.** With `max_<kind>_count = N`, the live count of a kind
   may reach N + 5; the new drawing that makes it N + 6 deletes the oldest
   collectable drawings of that kind until N remain, and each reads na as in
   1. `w8b-box-gc-steps` (N = 100: 0 na through box 105, then n - 100 at
   n = 106 + 6k), `w8b-box-gc-cap100`, `w8b-box-evict-timing` (N = 5: the box
   an array holds dies when the eleventh is drawn), `w9dg-label-collect2`
   (labels alike), `w9dg-default-cap` (N omitted: 50, the box dies at 56).
   Linefills go alike, by the count of lines (recorded later, 2026-12-23:
   `tests/test_drawing_lists_as_arrays.py`). The 128 calls of
   `w9dg-default-cap` never read na, for all of them name the same two
   lines, and two lines have one linefill.
3. **Which drawings are collectable.** A `var` holds its drawing, wherever it
   is declared (`w8b-box-evict-readout2`, `-readout3`: a `var box` after 1000
   more boxes on a 100-box chart, `-setter`, `-array`, `-timing`;
   `w9dg-pin-holders3`: a function's `var`). A drawing held only by an array,
   a map (`w9dg-pin-holders`: M),
   an object field (`w9dg-pin-holders3`: U, W), a local of an `if` block, a
   function or a `for` loop (`w9dg-pin-locals`), or a plain non-var global,
   even one that holds it when the collection runs (`w9dg-pin-holders3`: P),
   is collectable, as is one a `var` held before it was reassigned
   (`w9dg-pin-holders3`: O). A non-var variable whose history is read holds
   its drawing (`w9dg-pin-holders2`: S, carried by `s := s[1]`).

| tape | what it shows | tv_trades.csv sha256 |
|---|---|---|
| `w8b-box-evict-readout` | a box a `var` holds stays, a deleted one is na | `d08ae8ee7be3374c9197ad305d47c5815b84c18a9bd9845c00c8a345c2cc64af` |
| `w8b-box-evict-readout2` | A and B (var) stay after leaving the five newest | `3d02151a0f55e71619eb6d89c5270c118c3cc5a4f804b39e0ac77fea1c251050` |
| `w8b-box-evict-readout3` | A (var) stays however many boxes come after it (N = 100) | `e2e25cc33072ca5e3504ff48105c13c12d00b63935c1423032aac2408cc28d9e` |
| `w8b-box-evict-setter` | var A and B, extended or not, stay; D is na until it is drawn | `7fc9a243de3b148a06f42a909f31f885838df082638e4ec78a64633c81242c39` |
| `w8b-box-evict-array` | B, in an array alone, dies | `19185bb44e18a9abeac3da17f3b76e9ed1dbe9eb0fad2acbd3be7d0da3e99bc1` |
| `w8b-box-evict-timing` | B dies on the eleventh box | `4cd7162b9b32f22eadaf14cf41e04d6eaaef624389bb3848ac04c2fc91ac4f5a` |
| `w8b-box-gc-cap100` | the oldest boxes die in steps, those behind them stay | `4761d022317d44aa405bf71e13a665845ff5365222a3e404e3d6ff28daf83538` |
| `w8b-box-gc-steps` | how many are dead at each count of boxes | `daab96f7e1c0330f50b06a2d6100bb72f7e47746ac3e901f1600b4840929971e` |
| `w8b-box-delete-setter` | a deleted box stays na under `set_top`, a collected one alike | `736d96419c44fcb1440b91ef6ef41be4508a9bf67e71f9b2f446a0ff62d80d34` |
| `w8b-line-delete-collect` | the same of lines | `1006d86d8d454c0c15f74f55b1e5d6230a34721f4468f1aa949809fe14a6e80b` |
| `w8b-drawing-na-after-delete` | `na()` of new, deleted and collected lines and boxes | `801d0b635a79dd1358152298fee10649366a76f5069376cae7fcaead962f0dd5` |
| `w9dg-pin-holders3` | of U P F Q W O R only F and R are held | `ad3ea87137d949f6e3536ebe9cf8f3900419e107cd7de170fca24f58da0f9c1c` |
| `w9dg-pin-locals` | block, function, loop locals and a bar-scoped global: none is held | `f3d3ae8ae6e9a7fcb8cf25fd0110d7323cb11d368ccd5b943a6ed830c8e9b9f2` |
| `w9dg-label-collect2` | label B dies on the eleventh label | `c3aed04061372459d1eaa875d6db6b537ff522fee7278c52ef8b0de804e7e73b` |
| `w9dg-default-cap` | boxes with N omitted; the one linefill never dies | `2bed4e6d437fdb1d4f0695648539b8ef8d7b203a2a7920102cf9824cdc520189` |
| `w9dg-pin-holders` | of U S F M W O R only S, F and R are held; M is the value of a `map<int, box>` | `7098c7ae594890b2144947a90af4aea28dbcaa001bea0baa94a4e8f6ac041aeb` |
| `w9dg-pin-holders2` | S (`s := s[1]`) is held | `684f00bdd64d614ecd17c944b6f134ea599bf4b62fdafc4a8232f85b84cbd144` |
| `w9dg-label-collect` | a collected label's text is na (evidence only) | `3ae3510e142d37efa99ce2b2479980cdd179bc5e276a6d2655941de42162d48e` |

The evidence-only tape does not replay through PineForge today: `na()` of a
string does not compile. `-label-collect2` is its replayable
variant. `w9dg-pin-holders2`, whose non-var box carried by `s := s[1]`
declared as `Series<double>` and did not compile, replays now that
drawing history is stored as handles.

`tests/test_e2e_drawing_lifetime.py` replays the seventeen replayable tapes end
to end -- `transpile_json`, the built runtime, `run_strategy.py` over the corpus
15m feed from 2025-04-01 00:00 UTC, where TradingView's chart starts, so
`bar_index` is the tape's -- and requires every trade and every readout value
to be TradingView's. The values come back through `@pf-trace` lines appended to
the source, each evaluated only on its readout's bars. The pre-change baseline
(before drawing-lifetime tracking was added; originally checked against
`d7e095f`, matching PR #145) misses fourteen of them: it reads a deleted or evicted
drawing's data, never calls a deleted drawing na, refuses the map of boxes
(`w9dg-pin-holders`), evicts at exactly the cap and
halts on `box.get_top` of a na box (`w8b-box-evict-setter`); the two tapes that
only pin `var` drawings pass on both builds. The same scripts also run on made
prices there, where every readout is held to the rules above alone.
