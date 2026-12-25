# Pivot levels, and the first value of a VWAP

Two scripts of our own that TradingView has run, and in words what it showed
for them.

`pivot_levels_probe.pine` places one order for each level that
`ta.pivot_point_levels` gives for its six types, and the size of the order
carries the level. TradingView's levels are those of the known formulas over
the high, the low and the close of the closed period. Two types read more:
Woodie takes the open of the bar that begins the next period, and DM the open
of the closed period beside its close. A level that a type doesn't have is
`na`: Fibonacci ends at the third, Woodie and Classic at the fourth, DM at the
first.

`vwap_first_value_probe.pine`, whose text also stands in `tv-eth/strategy.pine`,
marks the first bar on which `ta.vwap(close)` has a value: without an anchor
that is the chart's first bar, with `timeframe.change("1D")` the first bar of
the next day, and with `bar_index == 5` that very bar. The two forms with an
anchor therefore take the anchored class of the engine.
`tests/test_e2e_vwap_anchor.py` checks the three on our own run.
