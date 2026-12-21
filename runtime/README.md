# Script runtime staging

These files are outside the build. The engine supplies the live definitions
until the build and its consumers switch together. At that point the converter
supplies the definitions below and the engine retires the corresponding copies.

Paths on the left are relative to this directory. Within each pair of ranges,
lines correspond in order, including nested declarations and inline bodies.

| Converter location | Engine source at c067f533 |
| --- | --- |
| `include/pineforge/color.hpp:1-48` | `engine-main/include/pineforge/color.hpp:1-48` |
| `include/pineforge/drawing.hpp:1-1774` | `engine-main/include/pineforge/drawing.hpp:1-1774` |
| `include/pineforge/map.hpp:1-1595` | `engine-main/include/pineforge/map.hpp:1-1595` |
| `include/pineforge/source/script_lifecycle.hpp:5-6` | `engine-main/include/pineforge/engine.hpp:956-957` |
| `include/pineforge/source/script_lifecycle.hpp:8` | `engine-main/include/pineforge/engine.hpp:1612` |
| `include/pineforge/source/script_lifecycle.hpp:11-13` | `engine-main/include/pineforge/engine.hpp:1873-1875` |
| `include/pineforge/source/script_lifecycle.hpp:16-18` | `engine-main/include/pineforge/engine.hpp:1903-1905` |
| `include/pineforge/source/session_aliases.hpp:8` | `engine-main/include/pineforge/session_time.hpp:76` |
| `include/pineforge/source/session_aliases.hpp:10` | `engine-main/include/pineforge/session_time.hpp:124` |
| `include/pineforge/source/session_aliases.hpp:13-83` | `engine-main/include/pineforge/session_time.hpp:262-332` |
| `include/pineforge/source/timeframe_detection.hpp:9` | `engine-main/include/pineforge/timeframe.hpp:133` |
| `src/timeframe_detection.cpp:12-63` | `engine-main/src/timeframe.cpp:26-77` |

The lifecycle file is a member fragment for the protected section of
`PineStrategyHost`. Remove the original members of `BacktestEngine` in the
same switch and rebuild users of both classes. The session aliases need the
engine's `session_time.hpp` with only the neutral operations left in place.
The converter compiles `timeframe_detection.cpp` once. The engine keeps its
calendar arithmetic, store and scratch services.
