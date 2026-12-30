# pineforge-codegen

> PineScript v6 → C++ transpiler that emits against the [pineforge-engine](https://github.com/pineforge-4pass/pineforge-engine) runtime.

[![PyPI](https://img.shields.io/pypi/v/pineforge-codegen.svg)](https://pypi.org/project/pineforge-codegen/)
[![Python](https://img.shields.io/pypi/pyversions/pineforge-codegen.svg)](https://pypi.org/project/pineforge-codegen/)
[![License](https://img.shields.io/badge/license-PineForge%20Source%201.2-orange.svg)](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/LICENSE)
[![Personal use](https://img.shields.io/badge/personal%20trading-free-22c55e.svg)](#license)

A pure-Python library that turns a PineScript v6 strategy into a complete C++
source file you can compile against the [`pineforge-engine`](https://github.com/pineforge-4pass/pineforge-engine)
runtime.

To see a result first, start with our [ready image](https://github.com/pineforge-4pass/pineforge-release#see-a-backtest):
one block to copy converts a script and runs its backtest. It needs only Docker.

**We ran more than 1,000 strategies on <!-- pf:scoreboard.markets|int -->11<!-- /pf --> markets and compared them with TradingView <!-- pf:scoreboard.graded|int -->11,080<!-- /pf --> times:
every trade is the same.**
One comparison is one strategy on one market and timeframe: the trades of TradingView's list
against ours, on the same bars. What counts as the same stands in the engine's
[validation scoreboard](https://github.com/pineforge-4pass/pineforge-engine#validation-scoreboard),
and the whole test in the [white paper](https://pineforge.dev/en/white-paper/). This says what was
measured, not what any other script will do.

Measured <!-- pf:scoreboard.date -->2026-12-25<!-- /pf --> on release 2.0.2, engine <!-- pf:scoreboard.engineCommit|short-code -->`99e74e6d`<!-- /pf --> with codegen-oss <!-- pf:scoreboard.codegenCommit|short-code -->`09e93490`<!-- /pf --> (baseline <!-- pf:scoreboard.id|code -->`pineforge-parity-baseline-20261225-release-tag-5739034d`<!-- /pf -->, snapshot <!-- pf:scoreboard.snapshotSha256|short-code -->`5739034d`<!-- /pf -->): <!-- pf:scoreboard.excellent|int -->11,080<!-- /pf --> graded excellent.
<!-- pf:scoreboard.anomaliesExcluded|int -->18<!-- /pf --> more had been set aside before 2.0.0 and are not counted; run again, every trade of theirs is the
same as well, for 7 of them with the lists that TradingView gave on 26 December 2026.
This part is renewed when a release's baseline is recorded.

<!-- Maintainers: these numbers come from facts/facts.json in the pineforge-release repository. "lab facts render" fills them in, "lab facts check" reports drift. -->

It is **source-available and free for personal trading** — research, backtest,
and trade your own account with your own capital at no cost. See
[License](#license) for the line between personal and commercial use.

See the [changelog](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/CHANGELOG.md)
for the changes in each release from 1.0.0 on and the release-note policy.

Your script is refused? [Every message, what it means and what to do](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/docs/refusals.md).
A question, or a result you don't expect?
[Write to us](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/new/choose).

- **Pure Python, zero runtime dependencies** — `transpile()` and
  `transpile_full()` are the Python entry points covered by the 1.0 contract; `transpile_with_request_inventory()` adds a request feed inventory.
- **Located diagnostics** — the support checker rejects unsupported Pine with
  a `file:line:col` location before any C++ is emitted, and
  `transpile_full()` returns nonfatal warnings and, since 1.5.0, notes for supported scripts,
  including those with documented approximations.

## Releases and this README

<!-- Before tagging a release, add it to the Engine pairing table.
Update references to the outgoing release and its engine tag where they
describe the current pair: this section's version and date, the engine
`src/source/` link and label, and "This section describes …". Check the
baseline, the `@pf-trace` note and every "on `main`" marker. Keep historical
versions with their changes, measured output and timing notes. The clone
example reads the installed version.
PyPI shows the README as it is at the tag. -->

This README ships with each release as its package description on PyPI
(`pineforge-codegen`); releases from 0.7.0 on are also on npm as
`@pineforge/codegen-pyodide`. It describes 2.0.2 (2026-12-25), which has the
program of 2.0.0, and what changed since 0.10.4. A measured example names the version it was run
on. The
[PyPI release history](https://pypi.org/project/pineforge-codegen/#history)
lists every release; the
[changelog](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/CHANGELOG.md)
covers 1.0.0 on and links the notes of earlier releases. A source install
reports the version in `VERSION`, which the release workflow sets when it tags
a release.

"Since 1.5.0" in the text means the 1.5.0 release and every later one.

### Upgrading from 1.3.0

For the 1.4.0 pair, regenerate C++ and relink against engine
`v1.4.0`'s generated headers and runtime, even though C ABI version 4 and the
script ABI epoch are retained. Emission and input manifests change; neither
generated C++ nor Python/Pyodide envelopes are promised byte-identical. Every
input row now has `supported`: when false, hide it, exclude it from sweeps and
optimization, and do not send a value. Its compiled default is used; a supplied
value is refused with `setting_unsupported`. A true flag still requires type,
bounds and options validation, and does not detect duplicate keys. Account for
corrected source/enum choices, string values, signed bounds and plain-input types.

Give each input a unique title; different `group=` labels do not separate
override keys. The paired checked path refuses a shared key and returns a null
fingerprint for a completed run of such a script even without an override.
The [1.4.0 migration notes](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/CHANGELOG.md#140--2026-10-08) cover this change,
new refusals of some previously accepted settings, and that release's color
metadata mismatch. Current color manifests use `type: "color"` with a packed
integer default; check stored presets before submitting them.
Users of `pineforge-hpo` 0.11.0 must preserve the manifest's number type for
each option at its input boundary; see the [known issue](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/CHANGELOG.md#known-issues-with-consumers).

The paired engine adds coded run failures and typed fingerprint provenance.
Its run harness returns failure `code` and typed `args` beside `error`; an
empty message still means failure. Transpile-time diagnostics remain a separate
Python/JSON surface. Read the [1.4.0 changelog](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/CHANGELOG.md#140--2026-10-08)
for migration details and inherited collection/metadata limitations.

### Upgrading from 0.10.4

0.10.4 (2026-09-06) was the last 0.x release. Its README is at the
[`v0.10.4` tag](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/v0.10.4/README.md).
This README marks where 0.10.4 is known to differ from 1.0.0; the changelog is
the complete list. The differences a user meets first:

- 0.10.4's C++ derives `GeneratedStrategy` from `BacktestEngine` in
  `<pineforge/engine.hpp>`; 1.0.0's derives it from
  `pineforge::source::PineStrategyHost`. The two need different engines (see
  [Engine pairing](#engine-pairing)).
- 0.10.4 has no `libraries=` argument, no `diagnostics` key in
  `transpile_full()`'s result and none of the [input limits](#limits).
- 0.10.4 recovers from some syntax errors and still returns C++; 1.0.0 raises
  a located `CompileError` instead.
- Many scripts that 0.10.4 refuses transpile with 1.0.0, and some lower
  differently; the [changelog](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/CHANGELOG.md)
  lists them.

## What this owns

This repository owns **Pine → C++ translation only**. It turns a Pine v6 script
into a `GeneratedStrategy`: the indicator math plus the `strategy.entry` /
`exit` / `close` / … calls, emitted on the engine's
`pineforge::source::PineStrategyHost`.

It does **not** own execution semantics. Order lifecycle, bracket legs,
fill-price and slippage rules, `process_orders_on_close` / `calc_on_order_fills`,
margin calls and trail/stop behaviour — everything TradingView parity depends
on at run time — live in the engine. Its
[`src/source/`](https://github.com/pineforge-4pass/pineforge-engine/tree/v2.0.0/src/source)
hands a script's calls to one
[order machine](https://github.com/pineforge-4pass/pineforge-engine/blob/v2.0.0/docs/order-machine.md),
which knows nothing about Pine.
See [The two layers, and the one rule](https://github.com/pineforge-4pass/pineforge-engine/blob/main/CONTRIBUTING.md#the-two-layers-and-the-one-rule)
in the engine's guide.

---

## Install

On Debian and Ubuntu, Python's own environments are a package of their own:

```bash
sudo apt-get update
sudo apt-get install -y python3-venv
```

Make an environment, switch to it and install the latest release:

```bash
python3 -m venv pineforge
. pineforge/bin/activate
pip install pineforge-codegen
```

In a new terminal, the second line switches to it again. Requires Python ≥ 3.11.
No runtime dependencies.

To get `main`, install from source (this is also the development setup):

```bash
git clone https://github.com/pineforge-4pass/pineforge-codegen-oss.git
cd pineforge-codegen-oss
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
```

## Quick start

```python
from pineforge_codegen import transpile

pine = """
//@version=6
strategy("SMA cross", overlay=true)
fast = ta.sma(close, 10)
slow = ta.sma(close, 30)
if ta.crossover(fast, slow)
    strategy.entry("long", strategy.long)
if ta.crossunder(fast, slow)
    strategy.close("long")
"""

cpp = transpile(pine)
print(cpp)          # complete C++ source string
```

The output `#include`s `<pineforge/source/pine_strategy_host.hpp>`,
`<pineforge/ta.hpp>`, …; its `GeneratedStrategy` derives from
`pineforge::source::PineStrategyHost` and compiles into a `.so` exposing the
engine's documented C-ABI. 0.10.4's output includes `<pineforge/engine.hpp>`
and derives from `BacktestEngine`. [Compile & run against the engine](#compile--run-against-the-engine)
builds and runs this strategy.

## Usage

### The `transpile()` function

```python
transpile(
    pine_source: str,
    *,
    check_support: bool = True,   # run the support checker before codegen
    filename: str = "<input>",    # name used in error locations
    libraries: Mapping[str, str] | None = None,   # imported Pine libraries (new in 1.0.0)
    history_capacity: int | None = None,
    drawing_capacity: int | None = None,
    loop_timeout_ms: int | None = None,   # 60000 ms per loop entry
    expansion_limit: int | None = None,   # how far a script may grow while it is converted
) -> str
```

Returns the generated C++ source as a string. Raises
`pineforge_codegen.errors.CompileError` on a rejected construct and, since 1.0.0,
on a syntax error or an input limit (0.10.4 recovers from some syntax errors
and has no input limits). It does not return nonfatal diagnostics (warnings and,
since 1.5.0, notes); use `transpile_full()` to inspect them.

Each generated `for`, `for … in` and `while` has a wall-time limit of
**60000 ms per entry**, one minute. It stops a loop that never ends.
TradingView stops a loop after 500 ms. The default here is much longer because
the clock runs on while a slow or busy machine is held up: the 2000 ms of
1.15.0 and 1.16.0 also stopped loops that would have ended. To change it, pass
e.g. `transpile(pine, loop_timeout_ms=100)`, then rebuild the strategy. The
timer restarts each time the loop is reached, even on the same bar. The
iteration count carries forward on that bar: after each 256 iterations the
watchdog checks the current entry's deadline. Exits with a partial count add
no clock read. An overrun detected at a sample stops the run with the chart
bar index, the loop's Pine line, the limit and the name of this option.

An inner loop can use a full budget each time it runs, so the total time
of nested loops can exceed a single limit. Lower `loop_timeout_ms` to
shorten each entry's budget, or enter the inner loop fewer times.
See the [public contract](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/docs/PUBLIC_CONTRACT.md#python-functions) for sampling details.

A function that keeps values from bar to bar, such as one that calls
`ta.sma`, is written once for each way a call reaches it. A chain of functions
that each call the one before twice doubles with every line, so a script that
grows past `expansion_limit` is refused with the function, its line, the number
and the limit. The default is far above what ordinary scripts need. Call the
function once and keep the result in a variable, or pass a higher limit.

`libraries` is new in 1.0.0. It maps an import path to the library's
source (`{"user/name/version": source_text}`), and each import the script uses
is inlined from it. With `libraries=None` (the default) the sources are read
through the script's own requests manifest when the environment names one
(`$PINEFORGE_PINE_LIBRARIES` with `$PINEFORGE_REQUESTS_ROOT`); otherwise an
import is refused by name, as in 0.10.4. A library can be imported under one of
Pine's own names, such as `ta` or `array`: Pine's own member of a name comes
first, then the library's. Such an import needs no source while the script names
only Pine's own members. Releases 1.0.0 to 1.16.0 took `ta`, `math` and `str` alone.

### The `transpile_full()` function

```python
transpile_full(
    pine_source: str,
    *,
    check_support: bool = True,
    filename: str = "<input>",
    libraries: Mapping[str, str] | None = None,   # new in 1.0.0
    history_capacity: int | None = None,
    drawing_capacity: int | None = None,
    loop_timeout_ms: int | None = None,
    expansion_limit: int | None = None,
) -> dict
```

It returns `{"cpp": str, "inputs": list[dict], "strategyParams": dict,
"diagnostics": list[Diagnostic], "requests": list[dict]}` on success (0.10.4
returns the first three keys; `requests` is new in 1.1.0). `inputs` is the input
manifest; its `title` is the actual override key, and an `input.symbol` entry
also has `"kind": "symbol"` (since 1.1.0). `diagnostics` contains the nonfatal
warnings and, since 1.5.0, notes. Since 1.4.0, each input also has `supported`, the checked-settings receipt's
flag. Hide inputs with a false flag, exclude them from sweeps and optimization,
and do not send a value: the compiled default is used, and the paired engine
refuses a supplied value with `setting_unsupported`. A true flag is not a full
validation or duplicate-key check. Defaults, bounds and choices are the
receipt's values where it holds a literal: string inputs spell a built-in constant by its runtime
value (`alert.freq_all` is `"all"`, not the Pine name), a source or enum input
lists its choices, and a typed number input publishes a signed or named-constant
default and bound and the numbers of an `options=[...]` dropdown. An
unrepresentable string default is `""`, and every unsupported string input has
`options: []` (a representable default is kept), so key on `supported`, not on
`options`. Plain `input(-5)` and `input(-2.5)` now publish `int` and `float`
manifest types and numeric defaults; their compiled getters and checked
receipts retain the existing float type. A plain `input(close)` publishes
source choices but retains its `string` manifest type. String metadata
follows native C-string construction: an
embedded NUL truncates the published default/choice at the first NUL; it is
not a lossless-string promise. Literal Unicode and escaped backslashes are
retained. Run-time arithmetic, `not true` and calendar-part `timestamp` values
still have no published default or unfoldable bounds; a folded
`timestamp("...")` is a literal. The whole numeric `options` field is omitted
if any choice is unfoldable. An `input.color` has manifest `type: "color"` and
a literal-foldable `default` encoded as an unsigned `0xAARRGGBB` integer:
`color.red` is `4294063685` (`0xFFF23645`), and `color.new` / `color.rgb` include
their literal transparency. Preserve that integer and pass its decimal text to
the native input setter. Releases through 1.7.0 published a `string` type and
Pine spelling for colors; the generated C++ and other input types are unchanged.
The [contract](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/docs/PUBLIC_CONTRACT.md#input-manifest-and-override-keys) lists
these retained limits. The PyPI and Pyodide manifests carry the same fields; no key is
renamed or removed, and the changelog lists the values that changed.
`requests` lists the other symbols' feeds the script reads (see
[List the other symbols a script requests](#list-the-other-symbols-a-script-requests)).
A rejected script raises `CompileError` with its diagnostics. The Pyodide
package ships `gate/glue.py`'s `transpile_json(source) -> str`, whose JSON
manifest appears only in the success envelope. Both envelopes carry, since 1.0.0, the same
warnings; since 1.1.0 the success envelope also carries `requests`. Since 1.5.0, notes, the
informational level described under [Diagnostic codes](#diagnostic-codes),
travel in the same `diagnostics` lists with `"severity": "note"`. See the
[1.0 public contract](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/docs/PUBLIC_CONTRACT.md)
for the exact fields, severity values, and input key rules. There is no
transpilation CLI or exit-code contract. The package installs `pf-cpp-allowlist` to check generated C++.

### Diagnostic codes

Every diagnostic carries a stable `code` (of the form `PF-E1203` or `PF-W0412`)
and named `args` (since 1.2.0): the data its English `message` and `hint` were
built from — identifiers, types, keywords and numbers, raw.

An `E` code is an error. A `W` code can be a warning or, since 1.5.0, a note:
read its declared `level` (`severity` in JSON entries and the catalog).
A note is a nonfatal, informational diagnostic, and it keeps
the `PF-W` code it had as a warning. PF-W1508 and its alias PF-W1509 describe
a call such as `plot` or `alert` that has no effect in a backtest. PF-W1525
to PF-W1532 describe requests for outside data used only for display or
alerts, which PineForge replaces with `na`. The catalog keeps PF-W1505 for
older diagnostics, but `ta.ema` no longer gets that note. Other visual and
display diagnostics can still be warnings.

```python
from pineforge_codegen import diagnostics_catalog, transpile_full

for d in transpile_full(source)["diagnostics"]:
    print(d.code, d.args, d.message)
# PF-W1067 {'name': 'bar_index'} bar_index diverges from TradingView semantics in PineForge.

entry = diagnostics_catalog()["codes"]["PF-W1067"]
# {'severity': 'warning', 'area': 'support',
#  'message': '{name} diverges from TradingView semantics in PineForge.',
#  'hint': '...', 'explanation': '...', 'args': {'name': {'kind': 'identifier'}},
#  'user_message': '...', 'visual_only': False}
```

The catalog (`pineforge_codegen/diagnostics_catalog.json`, also attached to
each GitHub release) gives each code its severity, English ICU MessageFormat
`message` and `hint` templates, a one-line explanation and a short
`user_message` template; rendering the `message` and `hint` templates with
`args` gives the diagnostic's `message` and `hint` byte for byte, so an
application can translate a diagnostic by its code. `user_message` is a
separate short English ICU template (since 1.5.0) over the same `args` (it may be constant):
the translation source and the fallback for a code an application does not
know. It is a template, not pre-rendered English, and each `Diagnostic` and
JSON diagnostic entry carries it as `user_message` too. For a warning or a note
`visual_only` says whether the call that it names only draws or alerts, as
`plot` does. Codes are never reused.
See [Diagnostic codes](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/docs/PUBLIC_CONTRACT.md#diagnostic-codes).

Two pages list every code that this version gives, with its message, its meaning and what to do:
[Why a script is refused](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/docs/refusals.md)
and [Warnings and notes](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/docs/warnings.md).

### List the other symbols a script requests

A run reads another symbol's bars only from the feed it is given for that
symbol string and timeframe, matched byte for byte. `transpile_full()`'s
`requests` (new in 1.1.0) names those feeds before the run, one entry per
symbol and timeframe combination at each request site:

```python
from pineforge_codegen import transpile_full

full = transpile_full(open("my_strategy.pine").read())
for request in full["requests"]:
    print(request)
# {'line': 7, 'fn': 'request.security',
#  'symbol': {'kind': 'input', 'title': 'Other symbol', 'default': 'BINANCE:ETHUSDT'},
#  'timeframe': {'kind': 'chart'},
#  'lookahead': False, 'gaps': False, 'ignore_invalid_symbol': False}
```

The symbol is a `literal` (its `value`), an `input` (its override key `title`
and its `default`: the run keys the feed on the override, else the default),
`computed` (its `expr`, the `value` at the inputs' defaults when it can be
computed, and the `inputs` it reads) or `unresolvable` (a request that no feed
serves: the run stops where its value is read). The
timeframe is a `literal` in the engine's spelling (whole minutes such as
`"240"`, `<n>D|W|M|S` such as `"1D"`, Pine's bare `"D"` as `"1D"`), the
`chart`'s, an `input` or `computed` (an empty `value` is the chart's). A
request whose value reaches only plots and alerts is lowered to `na` and
reads no feed, so it is not listed.

Timeframe spellings differ by surface, and both are stable. A capability
receipt records a request's `timeframe` as the script wrote it: a literal
verbatim (`"D"` stays `"D"`, `"1D"` stays `"1D"`), anything else as its Pine
expression (`timeframe.period`, a variable's name). Request discovery and feed
keys use the engine's spelling, in which Pine's bare `"D"` / `"W"` / `"M"` /
`"S"` are `"1D"` / `"1W"` / `"1M"` / `"1S"` and any other text is kept.
Discovery folds `literal` and `computed` values
(`pineforge_codegen.request_discovery.canonical_timeframe`); the engine folds
the requested timeframe when it looks a feed up, so a script's `"D"` and
`"1D"` read the same feed, keyed `"1D"`. An `input` timeframe's `default` and
its override are raw: fold them the same way. To match a receipt's request to a
feed, fold the receipt's literal timeframe with that rule (folding twice
changes nothing); never map a feed key back to `"D"`. The
[public contract](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/docs/PUBLIC_CONTRACT.md)
gives every field.

### Transpile a file to a `.cpp`

Missing integers stay `na` when used as floats, including history reads,
assignments and float parameters. Regenerate C++ and relink strategy libraries
to apply corrections to previously generated code.

```python
from pathlib import Path
from pineforge_codegen import transpile

pine = Path("strategy.pine")
cpp = transpile(pine.read_text(), filename=pine.name)   # filename → better errors
Path("strategy.generated.cpp").write_text(cpp)
```

### Handle unsupported features

The support checker raises a `CompileError` with the exact source location
instead of emitting broken C++:

```python
from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError

try:
    transpile('//@version=6\nindicator("x")\n')
except CompileError as e:
    print(e)
    # <input>:2:1: indicator() declarations are not supported; PineForge runs strategies only.

try:
    transpile('//@version=6\nstrategy("x")\n'
              'x = ticker.heikinashi("BINANCE:BTCUSDT")\n')
except CompileError as e:
    print(e)
    # <input>:3:22: ticker.heikinashi(...) is supported only for the chart's own symbol.
```

[Why a script is refused](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/docs/refusals.md)
says what each message means and what to do.

Pass `filename=` so the location points back at the user's file:

```python
transpile(src, filename="my_strategy.pine")
# raises e.g.  my_strategy.pine:12:5: ...
```

A request for outside data is not refused. `request.financial()`,
`request.economic()` and the others transpile with a note or a warning. One
whose value reaches only plots, alerts, tables or logs reads `na`; without the
data, any other stops the run with an error where its value is read. Releases
up to 1.16.0 refuse `request.economic()`, `request.quandl()` and
`request.seed()`, and 0.10.4 refuses all of them. The
[changelog](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/CHANGELOG.md)
lists what 1.0.0 reads, warns about or refuses for such requests.

### Skip the support checker

`check_support=False` on either Python function is **experimental**. It
bypasses the support gate. Existing paths can produce C++ the engine will
not accept or execute faithfully; those are defects under the
[emission invariant](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/AGENTS.md#emission-invariant), which applies even when
the gate is bypassed. See the [cases that are still open](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/docs/codegen-coverage-gaps.md).

```python
from pathlib import Path
from pineforge_codegen import transpile

src = Path("strategy.pine").read_text()
cpp = transpile(src, check_support=False)
```

### Trace intermediate expressions (`@pf-trace`)

A `// @pf-trace name=expr` comment, alone on its line, makes the compiled
strategy record `name`'s value on every bar when tracing is enabled with the
engine's `strategy_set_trace_enabled()`; the values come back in the report's
`trace` array (`pf_report_t::trace`). That is useful for debugging parity
against TradingView:

```python
from pineforge_codegen import transpile

pine = """
//@version=6
strategy("traced")
// @pf-trace rsi=r
r = ta.rsi(close, 14)
e = ta.ema(close, 20)
if close > e
    strategy.entry("L", strategy.long)
"""
cpp = transpile(pine)   # emitted on_bar tail records `r` each bar
```

Trace a script variable or an expression over script variables and bar
fields, such as `// @pf-trace gap=close - e` or
`// @pf-trace body=math.abs(close - open)`. A stateful call written in
the pragma, such as `// @pf-trace delta=ta.change(close)`, has its own
call site and runs when tracing is enabled. To observe the exact value
already computed by the script, trace its variable as in the example above.
Give a request, or a function that makes one, a variable in the script and
trace that variable: in the comment itself it can be refused or record
another value.

### Advanced: run the pipeline stages directly

Drive the main stages yourself to inspect tokens, the AST, or the analyzer
context. These classes are outside the
[1.0 public contract](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/docs/PUBLIC_CONTRACT.md):

```python
from pineforge_codegen import (
    Lexer, Parser, Analyzer, CodeGen,
    extract_pf_trace_pragmas, check_support_or_raise,
)

src = open("strategy.pine").read()
pragmas = extract_pf_trace_pragmas(src)
tokens  = Lexer(src, filename="strategy.pine").tokenize()
ast     = Parser(tokens, source=src, filename="strategy.pine").parse()
check_support_or_raise(ast, filename="strategy.pine")
ctx     = Analyzer(ast, filename="strategy.pine").analyze(trace_pragmas=pragmas)
cpp     = CodeGen(ctx).generate()
```

This skips the library inlining, the AST rewrites and the reruns that
`transpile()` also performs (see [How it works](#how-it-works)). Its C++ equals
`transpile()`'s only for scripts those passes leave unchanged, such as the
quick-start strategy.

## Limits

These limits are new in 1.0.0; 0.10.4 has none of them. They turn a crash or
a hang on untrusted source into a `CompileError` with a Pine `file:line:col`
location. Where TradingView documents a limit, PineForge's is at least as
large. Exceeding one does not return partial C++, and `check_support=False`
does not bypass them.

| Limit | Maximum | TradingView's documented limit |
| --- | ---: | --- |
| Source size | 5,242,880 characters (5 MiB) | Compilation request of at most 5MB |
| Nesting depth | 512 levels | None |
| Transpilation time | 120 seconds | Two-minute compilation limit |

Real scripts stay far below: the largest of our 312 test strategies has fewer
than 10,000 characters.

Nesting counts brackets, indented blocks, prefix operators, `?:` and
`else if` chains, and the depth of the parsed syntax tree. A chain of
operators of the same precedence, such as `a + b - c`, `a * b / c` or
`a and b and c`, takes one level, however long it is.
The limit stops well before Pyodide's stack does, at about 2,000 levels.
There is no statement-count or statement-size limit: TradingView measures a
script in compiled tokens, not source lines. `transpile()` raises Python's
recursion limit to 20,480 frames when it is lower, and never lowers it. The
time limit counts the processor's time that the conversion takes, so waiting
on a busy computer costs nothing; where a platform can't tell that time, the
clock counts. The lexer, parser, analyzer and code generator check it as they
go. Numeric literals outside the generated C++ range also raise a located
error.

## How it works

These are selected steps of `transpile()`, in order:

```
pine source
  │
  ├─ 1. extract_pf_trace_pragmas   // @pf-trace comments pulled out first
  ├─ 2. Lexer → Parser             token stream → Pine v6 AST
  ├─ 3. library inlining           imported Pine libraries inlined into the AST
  ├─ 4. support_checker            reject unsupported forms and report some approximations
  ├─ 5. AST rewrites               requests with no data, request.security contexts,
  │                                bounded TA lengths, builtin keyword arguments
  ├─ 6. Analyzer                   type inference, scope resolution, TA bookkeeping
  └─ 7. CodeGen                    → C++ source string
```

The passes run again, from pass 1, when the generated C++ needs a renamed
block-local declaration or a per-call-site clone of a function that reads
`session.<flag>[k]`; `_generate` in `pineforge_codegen/__init__.py` holds the
loop. 0.10.4 runs passes 1, 2, 4, 6 and 7 once, with only the bounded TA
length rewrite of pass 5.

The emitted `GeneratedStrategy` does not execute orders itself: its
`strategy.*` calls go to the engine's `PineStrategyHost`, which hands them to the
order machine.

## Engine pairing

Generated C++ is supported only with the matching engine release:

| Codegen | Engine | Status |
| --- | --- | --- |
| 0.10.4 (PyPI, 2026-09-06) | `v0.13.1` | The last 0.x pair, which the `pineforge-release` image `0.1.25` ships. Its C++ does not compile against engine `v1.0.0`. |
| 1.0.0 (PyPI, 2026-09-30) | `v1.0.0` | The pair the `pineforge-release` image `1.0.0` ships. Its C++ needs `pineforge/source/pine_strategy_host.hpp`, which engine `v0.13.1` does not have. |
| 1.0.1 (PyPI, 2026-10-02) | `v1.0.1` | The pair the `pineforge-release` image `1.0.1` ships. Engine `v1.0.1` changes only documentation since `v1.0.0`; regenerate and relink all the same. |
| 1.1.0 (PyPI, 2026-10-04) | `v1.1.0` | The pair the `pineforge-release` image `1.1.0` ships. Its C++ defines the checked settings functions that engine `v1.1.0` adds to `<pineforge/pineforge.h>`; regenerate and relink. |
| 1.2.0 (PyPI, 2026-10-05) | `v1.2.0` | The pair the `pineforge-release` image `1.2.0` ships. Its C++ defines the compiled execution capability functions that engine `v1.2.0` adds to `<pineforge/pineforge.h>`; regenerate and relink. |
| 1.3.0 (PyPI, 2026-10-06) | `v1.3.0` | The pair the `pineforge-release` image `1.3.0` ships. Its C++ adds the confirmed-bar receipt, which engine `v1.3.0`'s live runner reads, and the order-shapes receipt; engine `v1.3.0`'s `<pineforge/pineforge.h>` is `v1.2.0`'s. Regenerate and relink. |
| 1.4.0 (PyPI, 2026-10-08) | `v1.4.0` | Adds paired coded failures, corrected input manifests and collection lowering. C ABI 4 does not authorize a mixed pair. Regenerate and relink. |
| 1.5.0 (PyPI, 2026-10-12) | `v1.5.0` | Adds the nonfatal `note` diagnostic severity and diagnostic `user_message` templates. Regenerate and relink. |
| 1.6.0 (PyPI, 2026-10-17) | `v1.6.0` | Emitted C++ and the Python, JSON and diagnostic contract are unchanged since 1.5.0; test and comment cleanup only (#200, #201, #202). Regenerate and relink. |
| 1.6.1 (PyPI, 2026-10-18) | `v1.6.1` | Fixes emitted C++ for calendar built-ins called with `timezone=` and no positional `time`, and for `var` array initializers over unary-signed or mixed numeric constants (#205); the Python, JSON and diagnostic contract are unchanged since 1.6.0. Regenerate and relink. |
| 1.15.0 | `v1.15.0` | Regenerate and relink. |
| 1.16.0 | `v1.16.0` | Regenerate and relink. |
| 2.0.0 | `v2.0.0` | Regenerate and relink. |
| 2.0.2 | `v2.0.2` | The converter's program is that of 2.0.0: a script gives the same C++. Engine `v2.0.2` mends live runs. Regenerate and relink all the same. |
| Later `X.Y.Z` releases | `vX.Y.Z` of the same version | See below. |

Some forms of a request give a wrong value or an empty array in 2.0.2, and
nothing warns of it. They stand first in
[#867](https://github.com/pineforge-4pass/pineforge-codegen-oss/issues/867),
each with what helps until the next release.

On the 0.x line the engine and codegen versions are independent, and the
[`pineforge-release`](https://github.com/pineforge-4pass/pineforge-release)
image records which pair it ships. From 1.0.0 on, a released codegen `X.Y.Z`
is supported only with engine tag `vX.Y.Z`, using that release's generated
headers and static library. Prereleases match exactly: codegen `1.0.0-rc.1`
requires engine `v1.0.0-rc.1`. On every pair change, regenerate the strategy
C++ from Pine and relink it against that engine release's headers and
`libpineforge.a`. `PF_ABI_VERSION` equality alone is insufficient; it does not
guarantee the C++ source layout or behavior. Development branches can test
paired in-progress commits, but they are not supported cross-version release
pairs. See [CONTRIBUTING.md](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/CONTRIBUTING.md#engine-pairing)
for the setup and checks.

## Compile & run against the engine

The emitted C++ targets the C-ABI in `<pineforge/pineforge.h>`. The engine's
[`tutorial/`](https://github.com/pineforge-4pass/pineforge-engine/tree/main/tutorial)
builds `libpineforge.a` and a strategy `.so` and runs it on 672 frozen
BTCUSDT 15m bars. To run your transpiled strategy there, save the quick-start
Pine as `strategy.pine`, write `strategy.generated.cpp` with the
[file example](#transpile-a-file-to-a-cpp) above, then from the same directory:

```bash
# Use the Python environment that generated the C++.
codegen=$(python -c 'from importlib.metadata import version; print(version("pineforge-codegen"))')
# Git tags spell PyPI prereleases like 1.0.0rc1 as v1.0.0-rc.1.
case "$codegen" in
  0.10.4) engine_tag=v0.13.1 ;;
  *a*)    engine_tag="v${codegen/a/-alpha.}" ;;
  *b*)    engine_tag="v${codegen/b/-beta.}" ;;
  *rc*)   engine_tag="v${codegen/rc/-rc.}" ;;
  *)      engine_tag="v$codegen" ;;
esac
git clone --branch "$engine_tag" https://github.com/pineforge-4pass/pineforge-engine.git
cd pineforge-engine
cp ../strategy.generated.cpp tutorial/macd/generated.cpp   # the tutorial's strategy slot
bash tutorial/run.sh    # needs cmake, a C++17 compiler and python3
```

`run.sh` configures CMake once, builds `libpineforge.a` and
`tutorial/macd/strategy.so`, and runs `tutorial/run.py`, which loads the `.so`,
feeds it the bars and reads back the trades. For the quick-start SMA cross,
2.0.0 with engine `v2.0.0` prints:

```
MACD(12,26,9) on BTCUSDT 15m — 672 bars, 2026-04-29 18:15 → 2026-05-06 18:00 UTC
  trades:    13  (7W / 6L, 53.8% win)
  net pnl:   +1613.73
  best/worst:+1901.36 / -630.21
  max dd:    -802.58
  elapsed:   1.3 ms
```

The `MACD(12,26,9)` label on the first line is fixed text in `run.py`,
whatever strategy the `.so` holds, and `elapsed` varies by machine.

The strategy names no size, so each entry takes the whole account: 100,000 at
the start, TradingView's default for Pine v6. As on TradingView, its size is
worked out at a bar's close and cut to the symbol's quantity step. It has to be
paid at the next opening, and an entry that costs more there than the account
holds is left out. Here the cut leaves enough for a bar that opens a tick higher.
This run doesn't know the step, so the engine cuts a size to its first six
digits. With the pair's own step it makes the same 13 trades. Without a
step 1.16.0 cut nothing off: for four of these entries the account was a cent
short, and it made 9 trades.

For a run of your own name the step, `mincontract` in the file with the symbol's
facts, as our
[lessons](https://github.com/pineforge-4pass/pineforge-engine/blob/main/docs/pages/lessons.md)
do. Without it the report has the warning `quantity_step_missing`.

If a strategy takes longer than you expect, see
[Scripts that run fast](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/docs/faster-scripts.md):
it shows ways of writing Pine that cost a lot of time, each beside a faster one
that gives the same trades.

Since 1.0.0, generated strategies reset persistent Pine state before each new
batch or stream warmup through the engine's script-run preparation hook. Input
settings survive a new run, and ticks within one stream preserve accumulated
state. Regenerate the strategy C++ and rebuild compiled modules with matching
engine headers and library to use this lifecycle; replacing only the runtime
archive does not retrofit already compiled modules.

Since 1.0.0, generated constructors do not configure order behavior from the
presence of `strategy.close` or `strategy.close_all` in the source. Older C++
(0.10.4's included) assigns `script_has_strategy_close_`, which engine `v1.0.0`
has removed; regenerate it before compiling there. Reachable close commands
keep their ordinary runtime lowering.

Check how a run ended before you use its report. Read the error text
(`strategy_get_last_error`), the error code (`strategy_get_last_error_code`)
**and** the run status (`strategy_last_run_status`): the run failed when the
text or the code is non-empty or the status is 1. A refusal the engine makes
before it admits the begin, such as a bar array with a non-finite price, leaves
the status at its earlier value, so a rerun on a handle whose last run completed
can read status 0 beside a non-empty error. An engine without the report gate
(`v1.4.0` and earlier) can also hand a refused rerun on a reused handle the
previous run's rows. The
[public contract](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/docs/PUBLIC_CONTRACT.md#a-report-belongs-to-the-call-that-returned-it)
states the report rule and the engine release that carries it.

Prefer no local build? [pineforge.dev](https://www.pineforge.dev) runs a free
hosted MCP server, with a weekly backtest quota, whose `backtest_pine` tool
transpiles and backtests a strategy for an AI agent. The
[`pineforge-backtest-mcp`](https://github.com/pineforge-4pass/pineforge-backtest-mcp)
Docker image is a local MCP server with `transpile_pine` and `backtest_pine`
tools that runs on your machine.
Both are built on the `pineforge-release` image, which ships a released codegen
and engine pair; their `engine_info` tool reports the image's version.

## Running tests

The full release check needs matching engine headers, a generated
`pineforge/version.h`, Eigen, the built runtime, and the engine's test corpus.
The corpus is private: tests that need it are skipped without it, but for one
that fails and names the missing folder.
With those paths set, run `python -m pytest -ra` once. The totals include the
corpus sweep. Check the `-ra` summary for failures and skip reasons in
`tests/test_compile_corpus.py` and the other compiler and runtime tests.
The full Pyodide parity gate and npm audit are also required. The exact setup and
commands are in [CONTRIBUTING.md](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/CONTRIBUTING.md#required-checks);
use `python -m pytest --collect-only -q` for the current collection count.

## License

Source-available under the [PineForge Source License 1.2](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/LICENSE);
the `LICENSE` file is the controlling text. The licensor is PINEFORGE LLC.

- **Free for noncommercial use:** any noncommercial purpose, and use by a
  charitable organization, educational institution, public research
  organization, public safety or health organization, environmental
  protection organization or government institution for its teaching,
  research and other operations.
- **Free for Personal Trading:** a natural person may research, develop or
  backtest strategies and execute trades for their own account with their
  own capital. Their own account includes joint and household accounts
  (spouse or domestic partner, dependants), retirement and other
  tax-advantaged accounts and a revocable trust for their benefit; their own
  capital includes margin and other ordinary borrowing from a broker or
  lender. A company's or fund's account is not a personal account, even if
  the person wholly owns the company. An account that a proprietary-trading
  firm or funded-trader program provides or allocates to them, including a
  challenge, evaluation or simulated account, is not their own account, and
  its capital, real or simulated, is not their own capital, so trading it is
  investment management, not Personal Trading.
- **Investment management is never free**, except Personal Trading:
  managing, advising on or trading investment capital, or researching
  strategies for it, whether the capital is a friend's, clients' or
  investors', an endowment, a pension fund, a public fund, a foundation's
  treasury or an account a proprietary-trading firm or funded-trader program
  provides or allocates (a challenge, evaluation or simulated account
  included), is Commercial Use for every individual and every organization,
  noncommercial organizations included.
- **Commercial Use needs a commercial license:** besides investment
  management, any other use that is not free, such as use by, for or on
  behalf of a company, fund, partnership or other organization (including an
  individual's work for one); embedding the software or its output in, or
  distributing either bundled with, a product or service made available to
  others; or operating a hosted, software-as-a-service or other public-facing
  service through which others run the software or receive its output.

This is source-available, not OSI open source.

### Buying a commercial license

Commercial licenses are annual: Solo for one person, Team for an
organization's own use, Fund for managers of others' capital and for
institutional investment capital such as endowments and pension or public
funds (by assets under management), and OEM / Embedded for products and
hosted services. Email **enterprise@pineforge.dev** with questions or for a
quote. You can also order online at [license.pineforge.dev](https://license.pineforge.dev).

## Explicit Pine execution attachment

This section describes the 2.0.0 and engine `v2.0.0` pair. Every generated
strategy is built on `PineStrategyHost` in the engine's `src/source/`. It takes
the script's `strategy.*` calls and hands them to the engine's order machine,
which holds the orders and the lots and decides what trades, when and at which
price. Codegen's job is to emit the strategy and its calls against a matching
engine ABI.

Generated constructors configure their `PineStrategyConfig` before host
metadata. They still call `attach_pine_execution_adapter()`, which chose the
execution up to 1.16.0 and does nothing now; its history stands in
[`docs/pine-cap-activation.md`](https://github.com/pineforge-4pass/pineforge-codegen-oss/blob/main/docs/pine-cap-activation.md).
Risk statements remain in source execution order. Generated C++ needs matching
engine headers and runtime; it is not compatible across versions.

Regenerate old generated C++ before using a new engine, and rebuild all modules
with it. C++ generated before the source-layer cut
([#129](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/129)),
0.10.4's included, derives from `BacktestEngine` and does not compile against
engine `v2.0.0`. Two releases need not give equal fingerprints, state hashes or
trades.
