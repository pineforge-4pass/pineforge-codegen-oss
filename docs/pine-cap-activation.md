# Pine intraday-cap activation

This note came with the explicit cap attachment
([#127](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/127)). It
now also covers the execution-adapter attachment that followed
([#128](https://github.com/pineforge-4pass/pineforge-codegen-oss/pull/128)) and
describes the codegen 1.4.0 / engine `v1.4.0` pair (2026-10-08).
Pre-tag validation used codegen `bfc4ddce` and engine `b3192bfc`, whose
version files then read `1.3.0`.

Generated strategies attach the Pine execution adapter in their constructor,
which calls `attach_pine_execution_adapter()`. The daily limit of filled
orders needs no call of its own; the script's risk statement sets it.
Attachment finishes before `strategy_create` returns, so host metadata setters
see the attached adapter. It is constructor configuration, outside script-state
reset and rollback.

`strategy.risk.max_intraday_filled_orders(expression)` remains a statement,
in global scope only. An expression whose value takes a bar is evaluated only
where the source executes it; every other one is also evaluated in the run
setup, so the limit holds from the first bar on. Limit updates preserve the
existing quota and pending obligations. Attachment does not evaluate a limit or
move a statement into the constructor.

The call is declared in `pineforge/source/pine_strategy_host.hpp`, the header
the generated C++ includes. Matching
runtime headers and library are required; this source bridge does not make
stale compiled C++ objects compatible across internal ABI versions.

Engine `v1.4.0`, like `v1.3.0`, `v1.0.0`, `v1.0.1`,
`v1.1.0` and `v1.2.0`, no longer has the `script_has_strategy_close_` member
that the C++ of codegen 0.10.4 and earlier assigns, so that C++ does not
compile there. Regenerate with codegen 1.4.0 and
relink with the exact paired engine release; unchanged interface numbers
do not authorize mixing releases.
