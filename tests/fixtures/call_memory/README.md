# What a call remembers

Each script writes what its calls answered into the comments of its orders. The
numbers it works on are made up and follow from the bar's number, so no feed is
needed: the bars only have to be as many and as far apart as the test says.
`tests/_order_comments.py` plays a script and compares.

- `<name>.pine`: the script.
- `<name>.order.txt`: the names of the places. A comment has one sign for each
  behind `D=`, in this order.
- `check-sums.json`: SHA-256 sums that stand for the right answers. Where a
  script has an `.order.txt`, one sum is over what the comments say before
  ` D=`, and one for each place over its signs, all in the order of the fills
  and with a line end between them. The other scripts have one sum for each
  comment. So a red test names the place.

| Script | What a sign says |
|---|---|
| `marked-1`, `marked-2`, `marked-3` | A call with `[1]` or `[3]`, asked on the bars where `reached` holds, beside four references in the same script. The sign is the sum, in base 16, of those that agree: 1 the plain call's value that many bars back, 2 the value of the last reached bar by then, 4 the call worked out on every bar, 8 the value that many calls back (`marked-1`) or the call worked out in the block around it (the others). `0<value>`: none of them. |
| `places-1`, `places-2`, `places-3` | 15 functions in 18 places, asked on the bars where `reached` holds, beside four references in the same script. The sign is the sum, in base 16, of those that agree: 1 the call in the arm of a `?:`, 2 the call on every bar over the source held from the last reached bar, 4 the call on every bar over the source, 8 the call on every bar over a source that is `na` where the bar isn't reached. `0<value>`: none of them. |
| `clocks-1`, `clocks-2` | 54 values of the functions in the arm of a `?:`. The signs are the same, but 1 is the call over the reached bars alone, as if no other bar were there. |
| `period-change` | `timeframe.change` in 18 places, one comment for each. One sign for each bar: `.` the bar skips the call, `1` true, `0` false. |
| `constants-1`, `constants-2` | The past of a constant in 14 places. A text names its place and gives, for each bar that asks, the bar's number and a sign for each read: `n` the constant, `-` `na`. |
