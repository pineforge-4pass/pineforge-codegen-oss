"""The three readers of recordings compare trades both ways.

The recording and the trades are made up, and a stand-in for the engine's
runner hands back the trades a test names, so no engine is needed.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tests import _e2e, _security_tapes, _tail_e_tapes, _tape_trades, _tv_tapes


ENGINE, FEED = Path("engine"), Path("feed.csv")
DAY_MS = 1743465600000  # 2025-04-01 00:00 UTC, 08:00 in the recording's clock

# (entry, exit, entry price, exit price, size); times in minutes after DAY_MS.
FIRST = (15, 30, 100.0, 101.5, 0.3)  # 08:15 -> 08:30
SECOND = (75, 90, 102.0, 101.0, 0.3)  # 09:15 -> 09:30, the recording's last close
BETWEEN = (45, 60, 101.0, 102.0, 0.3)  # 08:45 -> 09:00
AFTER = (105, 120, 101.0, 103.0, 0.3)  # 09:45 -> 10:00


def _record(folder: Path, trades: list[tuple], last_signal: str = "X") -> Path:
    """TradingView's export of ``trades``: an exit row, then its entry row."""
    lines = ["Trade number,Type,Date and time,Signal,Price USDT,Size (qty)"]
    for number, (entry, close, entry_price, exit_price, size) in enumerate(trades, 1):
        signal = last_signal if number == len(trades) else "X"
        for kind, minute, name, price in (("Exit", close, signal, exit_price),
                                          ("Entry", entry, "L", entry_price)):
            lines.append(f"{number},{kind} long,2025-04-01 {8 + minute // 60:02d}:"
                         f"{minute % 60:02d},{name},{price},{size}")
    path = folder / "made_up_tv_trades.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _ours(trades: list[tuple]) -> list[dict]:
    return [{"entry_time": DAY_MS + entry * 60_000, "exit_time": DAY_MS + close * 60_000,
             "entry_price": entry_price, "exit_price": exit_price, "qty": size,
             "is_long": True, "open_at_end": False, "entry_id": "L", "exit_comment": "X"}
            for entry, close, entry_price, exit_price, size in trades]


@pytest.fixture
def replayed(tmp_path, monkeypatch):
    """``replayed(ours)``: a recording of FIRST and SECOND in the folder it
    returns, and ``ours`` as the trades of every run."""
    _record(tmp_path, [FIRST, SECOND])
    monkeypatch.setattr(_tape_trades, "symbol_facts", lambda: {"qty_step": 0.1})
    for reader in (_tail_e_tapes, _tv_tapes):
        monkeypatch.setattr(reader, "FIXTURES", tmp_path)
    monkeypatch.setattr(_security_tapes, "execute_all",
                        lambda *args: {"probe": SimpleNamespace(error=None)})

    def with_trades(ours: list[tuple]) -> Path:
        strategy = SimpleNamespace(run=lambda *args, **kwargs: {"trades": _ours(ours)})
        monkeypatch.setitem(_e2e._RUN_STRATEGY_MODULES, ENGINE,
                            SimpleNamespace(Strategy=lambda library: strategy))
        return tmp_path

    return with_trades


def by_exit(base: Path) -> list[str]:
    exits = _security_tapes.replay(ENGINE, base, {"probe": None}, feed=FEED)["probe"]
    return _security_tapes.mismatches(_security_tapes.tape_exits("made_up", base), exits)


def by_fill(base: Path) -> list[str]:
    rows, _ = _tail_e_tapes.engine_rows(ENGINE, base, FEED)
    return _tail_e_tapes.mismatches(_tail_e_tapes.tape_rows("made_up"), rows)


def by_entry(base: Path) -> list[str]:
    return _tv_tapes.exit_misses(ENGINE, base, FEED, _tv_tapes.tape("made_up"))


EACH_READER = pytest.mark.parametrize("reader", [by_exit, by_fill, by_entry])


@EACH_READER
def test_a_trade_only_we_hold_is_reported(reader, replayed):
    # It closes at 09:00, before the recording's last close at 09:30.
    assert reader(replayed([FIRST, BETWEEN, SECOND])) == [
        "only ours: long 04-01 08:45 -> 04-01 09:00 UTC+8, 101.0 -> 102.0, size 0.3; "
        "TradingView enters next at 04-01 09:15"]


@EACH_READER
def test_a_second_trade_at_the_same_close_is_reported(reader, replayed):
    # By closing time both are one row: the trades are counted, not the rows.
    assert reader(replayed([FIRST, FIRST, SECOND])) == [
        "only ours: long 04-01 08:15 -> 04-01 08:30 UTC+8, 100.0 -> 101.5, size 0.3; "
        "TradingView enters next at 04-01 09:15"]


@EACH_READER
@pytest.mark.parametrize("ours", [
    pytest.param((15, 30, 99.99, 101.5, 0.3), id="entry price, 100 less a tick of 0.01"),
    pytest.param((15, 30, 100.0, 101.51, 0.3), id="exit price, 101.5 and a tick of 0.01"),
    pytest.param((15, 30, 100.0, 101.5, 0.3001), id="size, 0.3 and a lot of 0.0001"),
    pytest.param((15, 30, 100.0, 101.5, 0.30004), id="size, not cut to whole lots"),
])
def test_another_price_or_size_is_reported(reader, replayed, ours):
    found = reader(replayed([ours, SECOND]))
    assert sorted(line.split(":")[0] for line in found) == ["only TradingView", "only ours"]


@EACH_READER
@pytest.mark.parametrize("ours", [
    pytest.param([FIRST, SECOND, AFTER], id="a trade after the last close"),
    # 3 * 0.1 is 0.30000000000000004.
    pytest.param([(15, 30, 100.0, 101.5, 3 * 0.1), SECOND], id="binary noise in a size"),
])
def test_the_recorded_trades_are_no_difference(reader, replayed, ours):
    assert reader(replayed(ours)) == []


def test_only_the_closes_still_count_every_trade(replayed):
    """A test may ask for the closes alone: our entries are then no rows it
    knows, and a trade too many is still reported."""
    def closes(ours: list[tuple]) -> list[str]:
        rows, _ = _tail_e_tapes.engine_rows(ENGINE, replayed(ours), FEED)
        tape = _tail_e_tapes.tape_rows("made_up").only(lambda key, signal: key[0] == "X")
        return _tail_e_tapes.mismatches(tape, rows)

    assert closes([FIRST, SECOND]) == []
    assert len(closes([FIRST, BETWEEN, SECOND])) == 1


def test_a_position_open_at_the_recordings_end_is_left_out(tmp_path):
    """TradingView writes its exit at the end of the range, without a Signal;
    our price data runs on, and ours closes half an hour later."""
    from tests._tape_trades import tape_trades, trade_differences

    tape = tape_trades(_record(tmp_path, [FIRST, SECOND, AFTER], last_signal=""))
    assert trade_differences(tape, _ours([FIRST, SECOND, (105, 150, 101.0, 104.0, 0.3)])) == []


def test_a_position_of_ours_still_open_is_left_out(tmp_path):
    """Our price data may end on the bar of the recording's last close: what
    we still hold there has not closed."""
    from tests._tape_trades import tape_trades, trade_differences

    held = {**_ours([(75, 90, 102.0, 101.5, 0.3)])[0], "open_at_end": True}
    tape = tape_trades(_record(tmp_path, [FIRST, SECOND]))
    assert trade_differences(tape, [*_ours([FIRST, SECOND]), held]) == []
