"""Generated strategies can supply their own map, matrix and drawing definitions."""

from hashlib import sha256
from pathlib import Path
import shutil

import pytest

import pineforge_codegen
from pineforge_codegen import transpile
from tests import _compile
from tests._cpp_tokens import with_engine_includes
from tests._e2e import reference_codegen, transpile_json


_PACKAGE = Path(pineforge_codegen.__file__).parent / "script_types"
_HEADERS = ("generic_matrix.hpp", "drawing.hpp")
_MAP_HEADERS = ("map_capacity.hpp", "map.hpp")
_BEFORE_EMBEDDING = "98b06f4eada13e32b67c441fe5d86388aae60cf0"
_PRELUDE = '//@version=6\nstrategy("Script types")\n'
_MAP = '''var levels = map.new<string, float>()
levels.put("first", open)
observed = levels.get("first")
'''
_MATRICES = '''var counts = matrix.new<int>(1, 1, 2)
var names = matrix.new<string>(1, 1, "ready")
'''
_DRAWINGS = '''startPoint = chart.point.now(close)
endPoint = chart.point.from_index(bar_index + 1, high)
upper = line.new(startPoint, endPoint)
lower = line.new(bar_index, low, bar_index + 1, low)
shade = linefill.new(upper, lower, color.red)
region = box.new(bar_index, high, bar_index + 1, low)
tag = label.new(bar_index, close, "price")
'''
_BOTH = _PRELUDE + _MATRICES + _DRAWINGS
_PLAIN = _PRELUDE + "plot(close)\n"
_STRATEGIES = [
    pytest.param(_PRELUDE + _MAP, _MAP_HEADERS, id="map"),
    pytest.param(_BOTH, _HEADERS, id="both"),
    pytest.param(_PRELUDE + _DRAWINGS, _HEADERS, id="drawings"),
    pytest.param(_PRELUDE + _MATRICES, _HEADERS, id="matrices"),
]


def test_script_types_license_and_apache_notices():
    files = {path.name for path in _PACKAGE.iterdir() if path.is_file()}
    assert {"LICENSE", "README.md", "__init__.py", *_HEADERS, *_MAP_HEADERS} <= files
    assert (_PACKAGE / "LICENSE").read_bytes() == (_PACKAGE.parents[1] / "LICENSE").read_bytes()
    spdx = "SPDX-License-Identifier: Apache-2.0"
    notices = {".hpp": f"// {spdx}", ".py": f"# {spdx}", ".md": f"<!-- {spdx} -->"}
    for name in sorted(files - {"LICENSE"}):
        path = _PACKAGE / name
        assert path.suffix in notices, name
        with path.open(encoding="utf-8") as file:
            assert file.readline().rstrip("\n") == notices[path.suffix], name


def _engine_headers(tmp_path: Path, *, present: bool, headers: tuple[str, ...]) -> Path:
    _compile.skip_if_no_compile_env()
    engine = _compile._ENGINE_INC
    assert engine is not None
    if (host := _compile._host_include()) != engine:
        # Keep the packaged host available while varying only the script
        # types. Do not add the real include tree back to the search path.
        merged = shutil.copytree(host, tmp_path / ("present" if present else "absent"))
        engine = shutil.copytree(engine, merged, dirs_exist_ok=True)
    if present:
        if all((engine / "pineforge" / name).is_file() for name in headers):
            return engine
        # Keep exercising the include branch after the engine drops the files.
        tree = shutil.copytree(engine, tmp_path / "with")
        for name in headers:
            target = tree / "pineforge" / name
            if not target.exists():
                shutil.copyfile(_PACKAGE / name, target)
        return tree
    return shutil.copytree(engine, tmp_path / "without", ignore=shutil.ignore_patterns(*headers))


# Check the actual search path too: an installed header could mask a missing one.
def _check_absent(headers: tuple[str, ...]) -> str:
    return "".join(
        f"\n#if __has_include(<pineforge/{name}>)\n"
        f'#error "NOT COMPARED: expected {name} absent, found it on the include path"\n'
        "#endif\n"
        for name in headers
    )


@pytest.mark.parametrize(("source", "headers"), _STRATEGIES)
def test_compile_without_engine_headers(source, headers, tmp_path):
    include = _engine_headers(tmp_path, present=False, headers=headers)
    _compile.compile_cpp(transpile(source) + _check_absent(headers), engine_include=include)


@pytest.mark.parametrize(("source", "headers"), _STRATEGIES)
def test_compile_with_engine_headers(source, headers, tmp_path):
    include = _engine_headers(tmp_path, present=True, headers=headers)
    # Each engine header has #pragma once. If the strategy used its copy
    # instead, including the engine header here would redefine the type.
    again = "".join(f"\n#include <pineforge/{name}>\n" for name in headers)
    _compile.compile_cpp(transpile(source) + again, engine_include=include)


def test_map_uses_existing_capacity_header(tmp_path):
    include = _engine_headers(tmp_path, present=False, headers=("map.hpp",))
    capacity = include / "pineforge" / "map_capacity.hpp"
    if not capacity.exists():
        shutil.copyfile(_PACKAGE / capacity.name, capacity)
    # Including it first makes a second, embedded definition an error.
    cpp = "#include <pineforge/map_capacity.hpp>\n" + transpile(_PRELUDE + _MAP)
    _compile.compile_cpp(cpp + _check_absent(("map.hpp",)), engine_include=include)


@pytest.mark.parametrize(("name", "digest"), [
    ("map.hpp", "932d5c97a75159ee94db13a47be80d177700fd77ef06ec729c39e6e14503cb3b"),
    ("map_capacity.hpp", "ce7a8113e2bc64155351ec1834fafb94e283508236b1ce4838d12bdef0e16fd5"),
])
def test_packaged_map_headers_match_engine(name, digest):
    # Only the SPDX line is local. Pin the original bytes even when the
    # engine no longer ships the header or no engine tree is available.
    notice, packaged = (_PACKAGE / name).read_bytes().split(b"\n", 1)
    assert notice == b"// SPDX-License-Identifier: Apache-2.0"
    assert packaged.isascii() and sha256(packaged).hexdigest() == digest
    if _compile._ENGINE_INC is not None:
        original = _compile._ENGINE_INC / "pineforge" / name
        if original.is_file():
            assert packaged == original.read_bytes()


@pytest.mark.parametrize("source", [_PLAIN, _BOTH], ids=["plain", "matrix-and-drawing"])
def test_only_script_type_definitions_change_cpp(source, tmp_path):
    reference = reference_codegen(_BEFORE_EMBEDDING)
    assert reference is not None, f"NOT COMPARED: expected {_BEFORE_EMBEDDING}, tree unavailable"
    path = tmp_path / "strategy.pine"
    path.write_text(source, encoding="utf-8")
    before = transpile_json(path, root=reference)
    assert before["ok"] and before["cpp"], (
        f"NOT COMPARED: expected base C++, got {before.get('diagnostics')}")
    actual = with_engine_includes(transpile(source))
    assert actual.encode() == before["cpp"].encode()


@pytest.mark.parametrize(("source", "expected"), [
    (_PLAIN, ()),
    (_PRELUDE + "var prices = matrix.new<float>(1, 1, 0.0)\n", ()),
    (_PRELUDE + _DRAWINGS, ("drawing.hpp",)),
    (_PRELUDE + _MATRICES, ("generic_matrix.hpp",)),
    (_PRELUDE + "var map<string, int> counts = na\n", _MAP_HEADERS),
    # Array slice lowering rewrites vector types in strategy code only.
    (_BOTH + "values = array.from(1, 2)\npart = values.slice(0, 1)\n", _HEADERS),
    (_BOTH + _MAP + "values = array.from(1, 2)\npart = values.slice(0, 1)\n",
     _HEADERS + _MAP_HEADERS),
], ids=["plain", "float", "drawings", "matrices", "typed-map", "both-with-slice", "all-with-slice"])
def test_only_required_headers_are_embedded_verbatim(source, expected):
    cpp = transpile(source)
    credit = "// From the PineForge engine, Apache License 2.0.\n"
    assert cpp.count(credit) == len(expected)
    assert cpp.count("// SPDX-License-Identifier: Apache-2.0\n") == len(expected)
    assert "#pragma once" not in cpp
    # Check the inner block first, then restore the include it replaces.
    for name in _HEADERS + _MAP_HEADERS:
        header = (_PACKAGE / name).read_text(encoding="ascii")
        notice, pragma, definitions = header.split("\n", 2)
        assert pragma == "#pragma once" and definitions
        if name not in expected:
            assert f"pineforge/{name}" not in cpp
            assert definitions not in cpp
            continue
        body = f"{notice}\n{definitions}"
        block = (f"#if __has_include(<pineforge/{name}>)\n"
                 f"#include <pineforge/{name}>\n#else\n{credit}{body}#endif\n")
        assert cpp.count(block) == 1
        assert cpp.index(block) < cpp.index("using namespace pineforge;")
        if name == "map_capacity.hpp":
            cpp = cpp.replace(block, f"#include <pineforge/{name}>\n", 1)


_TRADING = _PRELUDE + _MATRICES + '''level = line.new(bar_index, open, bar_index + 1, open)
if close > line.get_y1(level) and bar_index % counts.get(0, 0) == 0
    strategy.entry("L", strategy.long, qty=1)
if close < open
    strategy.close("L")
'''
_MAP_TRADING = _PRELUDE + _MAP + '''if close > observed
    strategy.entry("L", strategy.long, qty=1)
if close < observed
    strategy.close("L")
'''

_TRADES = r'''
#include <iostream>

int main() {
    Bar bars[] = {
        {100, 102, 99, 101, 1, 60000},
        {101, 102, 98,  99, 1, 120000},
        { 99, 101, 98, 100, 1, 180000},
        {100, 101, 96,  97, 1, 240000},
        { 97,  99, 95,  96, 1, 300000},
    };
    void* strategy = strategy_create(nullptr);
    if (!strategy) return 1;
    ReportC report{};
    run_backtest(strategy, bars, 5, &report);
    const char* error = strategy_get_last_error(strategy);
    if (error && *error) {
        std::cerr << error;
        return 2;
    }
    std::cout << std::hexfloat;
    for (int i = 0; i < report.trades_len; ++i) {
        const auto& t = report.trades[i];
        if (t.open_at_end) return 3;
        std::cout << t.entry_time << ' ' << t.exit_time << ' '
                  << t.entry_price << ' ' << t.exit_price << ' ' << t.qty << ' '
                  << t.pnl << ' ' << t.pnl_pct << ' ' << int(t.is_long) << ' '
                  << t.commission << ' ' << t.max_runup << ' ' << t.max_drawdown << ' '
                  << t.entry_bar_index << ' ' << t.exit_bar_index << '\n';
    }
    report_free(&report);
    strategy_free(strategy);
}
'''


@pytest.mark.parametrize(("source", "headers"), [
    pytest.param(_TRADING, _HEADERS, id="matrix-and-drawing"),
    pytest.param(_MAP_TRADING, _MAP_HEADERS, id="map"),
])
def test_header_choice_preserves_trades(source, headers, tmp_path):
    _compile.skip_if_no_engine_lib()
    cpp = transpile(source)
    original = _compile.run_emitted_tu(
        cpp, _TRADES, opt="-O0",
        engine_include=_engine_headers(tmp_path, present=True, headers=headers))
    embedded = _compile.run_emitted_tu(
        cpp, _check_absent(headers) + _TRADES, opt="-O0",
        engine_include=_engine_headers(tmp_path, present=False, headers=headers))
    counts = len(original.splitlines()), len(embedded.splitlines())
    assert counts[0] == counts[1] > 0, (
        f"NOT COMPARED: closed trades with headers={counts[0]}, without={counts[1]}")
    assert original == embedded
