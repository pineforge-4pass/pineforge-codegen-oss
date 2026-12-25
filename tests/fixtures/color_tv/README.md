# Colors as TradingView reads them back

These fixtures come from the engine's color tests for
`include/pineforge/color.hpp`. Here `tests/test_e2e_color_tapes.py` checks
the same color reads through the transpiler.

TradingView stores a color's transparency `t` (0 opaque, 100 invisible) as
the alpha byte nearest `255 * (100 - t) / 100`. `color.t` reads a byte `a`
back as `100 - a * 100 / 255`, rounded to the nearest whole number. A whole
`t` therefore reads back as itself (`color.new(c, 90)` is 90), and a
fractional one goes through the byte (`color.new(c, 10.5)` reads 11 and
`color.new(c, 20.5)` 20). The named constants are Pine v6's; v5 differs in
`color.red` (#FF5252), `color.teal` (#00897B) and `color.yellow` (#FFEB3B)
only.

The v6 packed ARGB inventory used by the input-color manifest is
`aqua=0xFF00BCD4`, `black=0xFF363A45`, `blue=0xFF2962FF`,
`fuchsia=0xFFE040FB`, `gray=0xFF787B86`, `green=0xFF4CAF50`,
`lime=0xFF00E676`, `maroon=0xFF880E4F`, `navy=0xFF311B92`,
`olive=0xFF808000`, `orange=0xFFFF9800`, `purple=0xFF9C27B0`,
`red=0xFFF23645`, `silver=0xFFB2B5BE`, `teal=0xFF089981`,
`white=0xFFFFFFFF`, and `yellow=0xFFFDD835`. Every value has `t=0`
and therefore an `0xFF` alpha byte.

Each tape covers the full requested range on BINANCE:ETHUSDT.P
(15 minutes), starting at 2025-04-01 00:00 UTC. `strategy.pine` matches the
exported script except for the reworded comment and shorter title. A test finds the
tape itself, `tv_trades.csv` (times at UTC+8) byte for byte with its
`metrics.json` and `meta.json`, through `tests/_private_fixtures.py`. Each
strategy opens positions on even bars and closes them on
odd bars, and each exit's comment spells what the script read on the bar
before its fill:

- `color-v6-eth15` and its `//@version=5` twin `color-v5-eth15`:
  - `n0` / `n1` / `n2`: `r,g,b,t` of the seventeen named constants;
  - `t<k>:`: `color.t` of `color.new(color.red, k)`, `color.new(color.red,
    k + 0.5)`, `color.rgb(10, 20, 30, k)`, `color.new(#123456, k)` and
    `color.new(color.new(color.blue, 50), k)`, for `k = 0 .. 100`.

PineForge refuses a `//@version=5` script, so the v5 replay uses a script
that calls a synthetic Pine v5 library for its color reads
(`../library_scripts/color_v5_import.pine`, `../pine_libraries`).

| tape | range | tv_trades.csv sha256 | strategy.pine sha256 |
|---|---|---|---|
| `color-v6-eth15` | 2025-04-01 .. 2025-04-04 | `a15d2aae0d9c4a4a234e9dd545fcee3b571076626515adfefd01d990096132a6` | `a84dbec115570583ae09810fb1e45b87c858cfad8b5fb9580f5cd5985295a0c3` |
| `color-v5-eth15` | 2025-04-01 .. 2025-04-04 | `6173b30fbb1a0f21ed49b98b1678b51ff8badf500cc171ec0ae3eadc13e5688c` | `022c82b9a805c4943f47864283f0242d3bd0f497542a1edfc493b02e6b41e5a9` |
