<!-- SPDX-License-Identifier: Apache-2.0 -->
# Map, matrix and drawing types

The Pine library stays under Apache 2.0, including when it is embedded or
linked into generated code. See the Output section of [LICENSE](LICENSE).

`map.hpp`, `map_capacity.hpp`, `generic_matrix.hpp` and `drawing.hpp`
come from the PineForge engine. Each copy adds an SPDX notice. The matrix
and drawing headers also use ASCII characters in comments because generated
strategies are ASCII text. The map headers already use ASCII.

Generated strategies that use maps, non-float matrices or drawings contain
the corresponding definitions. The compiler uses the engine header when
present and the embedded definitions otherwise. The embedded map makes
the same choice for `map_capacity.hpp`. It still uses the engine's store,
strings, missing values and error reporting.
