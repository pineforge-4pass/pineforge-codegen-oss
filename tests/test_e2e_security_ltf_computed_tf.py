"""A request timeframe the first bar computes with ``:=`` is registered with
the value the first bar computes.

Before the first bar, a member still holds its initial value. Reading it
instead of replaying ``lowerSeconds := math.max(60, lowerSeconds)`` registered
one minute instead of 72 on a daily chart. A dynamic request can also read
the value on its own line when registration cannot compute it.

On a 15-minute chart the five-minute timeframe gives three intrabars per
chart bar, through a declaration or through reassignments. The replay uses
the one-minute feed for those intrabars.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests._e2e import (
    build_strategy_library, reference_codegen, skip_unless_e2e_env, transpile_json,
)
from tests._security_tapes import (
    END_MS, START_MS, engine_exits, mismatches, source, tape_exits, tape_feed,
)
from tests._numeric_expected import integer_arithmetic, require_numeric_hunk

FIXTURES = Path(__file__).parent / "fixtures" / "security_ltf_tv"
NAME = "w9sec_ltf_computed_tf"
PRE_CHANGE = "fdcdcbb"  # pre-change baseline (PR #145, including payload helper lowering, originally commit 4e5d482)


def _aux_1m_feed(engine: Path, base: Path) -> Path:
    """The corpus 1m feed over the tapes' range: the lower-timeframe feed."""
    full = engine / "corpus" / "data" / "ohlcv_ETH-USDT-USDT_1m.csv"
    aux = base / "aux_1m.csv"
    with full.open() as inp, aux.open("w") as out:
        out.write(next(inp))
        for line in inp:
            ts = int(line.split(",", 1)[0])
            if ts >= END_MS:
                break
            if ts >= START_MS:
                out.write(line)
    return aux


def _exits(engine: Path, base: Path, key: str, pine: str, feed: Path, aux: Path,
           params: dict | None = None) -> dict[int, str]:
    workdir = base / key
    workdir.mkdir()
    (workdir / "strategy.pine").write_text(pine, encoding="utf-8")
    result = transpile_json(workdir / "strategy.pine")
    assert result.get("ok"), result.get("diagnostics")
    build_strategy_library(result["cpp"], workdir)
    return engine_exits(
        engine, workdir, feed, params, input_tf="15", script_tf="15",
        aux_security_ohlcv_csv=aux, aux_security_input_tf="1",
    )


def test_computed_lower_timeframe_matches_the_tape_and_its_override(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp(NAME)
    feed = tape_feed(engine, base)
    aux = _aux_1m_feed(engine, base)
    pine = source(NAME, FIXTURES)
    probe = _exits(engine, base, "probe", pine, feed, aux)
    tape = tape_exits(NAME, FIXTURES)
    assert len(tape) == 265
    missed = mismatches(tape, probe)
    assert not missed, f"{len(missed)} of {len(tape)} exits differ:\n" + "\n".join(missed[:10])
    # Profile=Fine reassigns the target inside an input-guarded block: the
    # computed timeframe is "1", as the literal "1" registers it.
    override = _exits(engine, base, "override", pine, feed, aux, {"Profile": "Fine"})
    literal = _exits(engine, base, "literal", pine.replace(
        "string ltf = str.tostring(int(math.max(1, lowerSeconds / 60)))",
        'string ltf = "1"'), feed, aux)
    assert override == literal
    assert override != probe
    # Fifteen 1-minute intrabars on every close (the run's last close, at the
    # end of the data, carries no comment).
    assert all(comment.split("|")[2:4] == ["1", "15"] for comment in literal.values() if comment)
    print(f"computed lower timeframe: {len(tape)} of {len(tape)} exit Signals equal "
          f"TradingView's; Profile=Fine equals the literal \"1\" on {len(literal)} exits")


def _configure(cpp: str) -> str:
    start = cpp.index("void configure_security_evaluators")
    return cpp[start:cpp.index("\n    }\n", start)]


def test_registration_replays_the_first_bar_in_source_order():
    from pineforge_codegen import transpile_full

    result = transpile_full(source(NAME, FIXTURES))
    configure = _configure(result["cpp"])
    replay = configure.index("decltype(this->target) target{};")
    assert replay < configure.index("decltype(this->lowerSeconds) lowerSeconds{};")
    # The input read through its getter, the guarded reassignment, then the
    # declaration and both reassignments of lowerSeconds, before registering.
    assert configure.index('get_input_string("Profile"') < configure.index("target = 15;")
    assert configure.count("lowerSeconds = ") == 3
    assert configure.rindex("lowerSeconds = ") < configure.index("register_security_lower_tf_eval(1,")
    assert not any("reassigns" in d.message for d in result["diagnostics"])


def test_only_static_lower_timeframes_keep_the_old_registration_and_warn(tmp_path):
    from pineforge_codegen import transpile_full

    # Registration missed both loop increments. The request needs the 300
    # seconds held after the loop, or before the later write in the next case.
    looped = '''//@version=6
strategy("replay fallback")
int sec = 150
for i = 0 to 1
    sec := sec + 75
string ltf = str.tostring(sec / 60)
a = request.security_lower_tf(syminfo.tickerid, ltf, close)
plot(array.size(a))
'''
    after = '''//@version=6
strategy("replay after the request")
int sec = 300
a = request.security_lower_tf(syminfo.tickerid, str.tostring(sec / 60), close)
sec := 60
plot(array.size(a))
'''
    legacy = reference_codegen(PRE_CHANGE)
    cases = (
        (looped, (("((double)(sec) / (double)(60))",
                   integer_arithmetic("sec", "/", "60")),)),
        # The request runs before the write, while sec holds 300: registration
        # uses 300 / 60, where earlier builds used the final value 60.
        (after, (("((double)(60) / (double)(60))", "((double)(300) / (double)(60))"),)),
    )
    for i, (pine, replacements) in enumerate(cases):
        result = transpile_full(pine)
        configure = _configure(result["cpp"])
        assert "runtime_contexts().enable_history();" in configure
        assert "register_security_lower_tf_eval(" not in configure
        assert not any("reassigns" in d.message for d in result["diagnostics"])

        # Only a script that disables dynamic requests still needs the old
        # registration and its warning about the value used before the bars.
        static = pine.replace('")\n', '", dynamic_requests = false)\n', 1)
        result = transpile_full(static)
        configure = _configure(result["cpp"])
        assert "decltype(this->sec)" not in configure
        warnings = [d.message for d in result["diagnostics"] if "reassigns" in d.message]
        assert len(warnings) == 1 and "'sec'" in warnings[0], result["diagnostics"]
        assert ("is assigned a value it cannot compute there" in warnings[0]
                or "is assigned after the first request" in warnings[0]), warnings
        assert legacy is not None, f"NOT COMPARED: codegen {PRE_CHANGE} is not in this checkout's history"
        path = tmp_path / f"s{i}.pine"
        path.write_text(static, encoding="utf-8")
        # Registered as every earlier build registered it.
        # The loop leaves an integer member read; the request before the
        # later literal write reads the initializer.
        pinned = configure
        for previous, expected in replacements:
            pinned = require_numeric_hunk(pinned, previous, expected)
        assert pinned == _configure(transpile_json(path, legacy)["cpp"])


def test_a_global_built_from_a_reassigned_one_is_computed_at_its_declaration():
    from pineforge_codegen import transpile_full

    # TradingView: snap = 60 * 2 before mins := mins * 4 runs.
    result = transpile_full('''//@version=6
strategy("declaration order")
int base = input.int(60, "Base")
int mins = base
int snap = mins * 2
mins := mins * 4
v = request.security(syminfo.tickerid, str.tostring(snap), close)
plot(v)
''')
    configure = _configure(result["cpp"])
    # Nothing bounds a variable that multiplies itself, so both members are
    # doubles. Recorded on TradingView: a whole number has 53 bits, and its
    # products have no end.
    assert configure.index("snap = (mins * 2);") < configure.index("mins = (mins * 4);")
    assert "pine_str_tostring_tv(snap," in configure


def test_var_inline_input_and_method_requests_replay():
    from pineforge_codegen import transpile_full

    result = transpile_full('''//@version=6
strategy("replay shapes")
method htf(float self) => self + request.security(syminfo.tickerid, "D", close)
var string tf = "240"
mins = input.int(60, "Minutes")
mins := mins * 2
v = request.security(syminfo.tickerid, tf, close)
w = request.security(syminfo.tickerid, str.tostring(mins), close)
plot(v + w + close.htf())
''')
    configure = _configure(result["cpp"])
    assert 'tf = std::string("240");' in configure
    # The member is a double, as in the test above.
    assert re.search(r'(?m)^ *mins = .*\(get_input_int\("Minutes", 60\)\);$', configure)
    assert "mins = (mins * 2);" in configure
    assert not any("reassigns" in d.message for d in result["diagnostics"])


def test_a_helper_parameter_named_like_a_reassigned_global_is_not_replayed(tmp_path):
    from pineforge_codegen import transpile_full

    pine = '''//@version=6
strategy("parameter shadow")
tf = "60"
if timeframe.isintraday
    tf := "240"
f(tf) => request.security(syminfo.tickerid, tf, close)
v = f("D")
plot(v)
'''
    configure = _configure(transpile_full(pine)["cpp"])
    assert "decltype(this->tf)" not in configure
    legacy = reference_codegen(PRE_CHANGE)
    assert legacy is not None, f"NOT COMPARED: codegen {PRE_CHANGE} is not in this checkout's history"
    path = tmp_path / "shadow.pine"
    path.write_text(pine, encoding="utf-8")
    assert configure == _configure(transpile_json(path, legacy)["cpp"])
