"""``tests._private_fixtures.private_fixture``: how a codegen test finds a fixture that lives in the private repository.

The private fixtures are overlaid onto the paired ENGINE tree (``<engine>/tests/codegen-fixtures/...``), never onto
this repository. A test names the file relative to that folder. Three worlds:

* the file is there: the helper returns its path;
* the file is not there and no overlay was asked for: the test SKIPS with ``private fixtures not present: <path>``;
* the file is not there but the job says the overlay is present (``PINEFORGE_PRIVATE_FIXTURES`` is nonempty): that is
  a failure, never a skip, so a broken overlay cannot turn a private test into a silent pass.

``private_folder`` finds a whole folder in the same three ways.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests import _private_fixtures as pf


def _engine(tmp_path: Path) -> Path:
    engine = tmp_path / "pineforge-engine"
    (engine / "include").mkdir(parents=True)
    return engine


def _must_not_skip(rel: str, find=pf.private_fixture) -> Path:
    try:
        return find(rel)
    except pytest.skip.Exception as exc:
        pytest.fail(f"{find.__name__} unexpectedly skipped: {exc}")


def test_present_file_is_returned(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    target = engine / "tests" / "codegen-fixtures" / "group" / "tape" / "tv_trades.csv"
    target.parent.mkdir(parents=True)
    target.write_text("x\n")
    monkeypatch.setenv("PINEFORGE_ENGINE_INCLUDE", str(engine / "include"))
    monkeypatch.delenv("PINEFORGE_PRIVATE_FIXTURES", raising=False)
    assert _must_not_skip("group/tape/tv_trades.csv") == target


def test_present_file_with_overlay_is_returned(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    target = engine / "tests" / "codegen-fixtures" / "group" / "tape" / "tv_trades.csv"
    target.parent.mkdir(parents=True)
    target.write_text("x\n")
    monkeypatch.setenv("PINEFORGE_ENGINE_INCLUDE", str(engine / "include"))
    monkeypatch.setenv("PINEFORGE_PRIVATE_FIXTURES", "0" * 40)
    assert _must_not_skip("group/tape/tv_trades.csv") == target


def test_absent_file_without_overlay_skips_with_the_path(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    monkeypatch.setenv("PINEFORGE_ENGINE_INCLUDE", str(engine / "include"))
    monkeypatch.delenv("PINEFORGE_PRIVATE_FIXTURES", raising=False)
    with pytest.raises(pytest.skip.Exception) as info:
        pf.private_fixture("group/tape/tv_trades.csv")
    assert str(info.value) == "private fixtures not present: group/tape/tv_trades.csv"


def test_absent_file_with_overlay_fails_not_skips(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    monkeypatch.setenv("PINEFORGE_ENGINE_INCLUDE", str(engine / "include"))
    monkeypatch.setenv("PINEFORGE_PRIVATE_FIXTURES", "0" * 40)
    with pytest.raises(AssertionError) as info:
        _must_not_skip("group/tape/tv_trades.csv")
    assert "group/tape/tv_trades.csv" in str(info.value)


def test_no_engine_dir_is_the_absent_world(monkeypatch):
    monkeypatch.delenv("PINEFORGE_ENGINE_INCLUDE", raising=False)
    monkeypatch.delenv("PINEFORGE_PRIVATE_FIXTURES", raising=False)
    with pytest.raises(pytest.skip.Exception):
        pf.private_fixture("group/tape/tv_trades.csv")


def test_a_path_that_leaves_the_folder_is_refused(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    (engine / "tests" / "codegen-fixtures").mkdir(parents=True)
    target = engine / "tests" / "tests" / "other.py"
    target.parent.mkdir(parents=True)
    target.write_text("x\n")
    monkeypatch.setenv("PINEFORGE_ENGINE_INCLUDE", str(engine / "include"))
    monkeypatch.delenv("PINEFORGE_PRIVATE_FIXTURES", raising=False)
    with pytest.raises(ValueError):
        _must_not_skip("../tests/other.py")


def test_an_absolute_path_is_refused(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    target = tmp_path / "outside.csv"
    target.write_text("x\n")
    monkeypatch.setenv("PINEFORGE_ENGINE_INCLUDE", str(engine / "include"))
    monkeypatch.delenv("PINEFORGE_PRIVATE_FIXTURES", raising=False)
    with pytest.raises(ValueError):
        _must_not_skip(str(target))


def test_empty_overlay_is_the_absent_world_and_skips(tmp_path, monkeypatch):
    """An empty PINEFORGE_PRIVATE_FIXTURES counts as no overlay: skip, with the path."""
    engine = _engine(tmp_path)
    monkeypatch.setenv("PINEFORGE_ENGINE_INCLUDE", str(engine / "include"))
    monkeypatch.setenv("PINEFORGE_PRIVATE_FIXTURES", "")
    with pytest.raises(pytest.skip.Exception) as info:
        pf.private_fixture("group/tape/tv_trades.csv")
    assert str(info.value) == "private fixtures not present: group/tape/tv_trades.csv"


def test_overlay_declared_without_an_engine_tree_fails_not_skips(monkeypatch):
    """The overlay is declared but there is no paired engine tree to look in: a failure, never a skip."""
    monkeypatch.delenv("PINEFORGE_ENGINE_INCLUDE", raising=False)
    monkeypatch.setenv("PINEFORGE_PRIVATE_FIXTURES", "0" * 40)
    with pytest.raises(AssertionError) as info:
        _must_not_skip("group/tape/tv_trades.csv")
    assert "group/tape/tv_trades.csv" in str(info.value)


def test_a_path_that_climbs_out_after_a_descent_is_refused(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    (engine / "tests" / "codegen-fixtures" / "a").mkdir(parents=True)
    (engine / "tests" / "x.csv").write_text("x\n")
    monkeypatch.setenv("PINEFORGE_ENGINE_INCLUDE", str(engine / "include"))
    monkeypatch.delenv("PINEFORGE_PRIVATE_FIXTURES", raising=False)
    with pytest.raises(ValueError):
        _must_not_skip("a/../../x.csv")


def test_a_directory_at_the_path_is_not_a_fixture(tmp_path, monkeypatch):
    """Only a file counts: a directory of that name is the absent world (skip), and the overlay case fails."""
    engine = _engine(tmp_path)
    (engine / "tests" / "codegen-fixtures" / "group" / "tape").mkdir(parents=True)
    monkeypatch.setenv("PINEFORGE_ENGINE_INCLUDE", str(engine / "include"))
    monkeypatch.delenv("PINEFORGE_PRIVATE_FIXTURES", raising=False)
    with pytest.raises(pytest.skip.Exception):
        pf.private_fixture("group/tape")
    monkeypatch.setenv("PINEFORGE_PRIVATE_FIXTURES", "0" * 40)
    with pytest.raises(AssertionError):
        _must_not_skip("group/tape")


@pytest.mark.parametrize("overlaid", [False, True])
def test_a_folder_is_found_in_the_same_three_ways(tmp_path, monkeypatch, overlaid):
    engine = _engine(tmp_path)
    folder = engine / "tests" / "codegen-fixtures" / "group" / "scripts"
    folder.mkdir(parents=True)
    (folder.parent / "one.pine").write_text("x\n")
    monkeypatch.setenv("PINEFORGE_ENGINE_INCLUDE", str(engine / "include"))
    monkeypatch.setenv("PINEFORGE_PRIVATE_FIXTURES", "0" * 40 if overlaid else "")
    assert _must_not_skip("group/scripts", pf.private_folder) == folder
    for absent in ("group/others", "group/one.pine"):
        if overlaid:
            with pytest.raises(AssertionError) as info:
                _must_not_skip(absent, pf.private_folder)
            assert absent in str(info.value)
        else:
            with pytest.raises(pytest.skip.Exception) as info:
                pf.private_folder(absent)
            assert str(info.value) == f"private fixtures not present: {absent}"


def test_a_store_with_only_a_few_of_the_scripts_is_broken(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    folder = engine / "tests" / "codegen-fixtures" / "gate-corpus" / "ok"
    folder.mkdir(parents=True)
    monkeypatch.setenv("PINEFORGE_ENGINE_INCLUDE", str(engine / "include"))
    scripts = [folder / f"{number:03}.pine" for number in range(201)]
    for script in scripts[:-1]:
        script.write_text("x\n")
    with pytest.raises(AssertionError, match="only 200 private scripts"):
        pf.private_scripts()
    scripts[-1].write_text("x\n")
    assert pf.private_scripts() == scripts


def test_no_recorded_list_stands_in_this_tree():
    """TradingView's lists of trades, and the summaries beside them, live in the private repository
    alone. A list is known by its name and, under any other name, by its first line: a table begins
    as TradingView's do, or says that it was read there."""
    tests = Path(__file__).parent
    names = ("*tv_trades*.csv", "*metrics.json", "*meta.json", "tv_*.tsv", "*-ids.txt")
    found = {path for name in names for path in tests.rglob(name)}
    heads = {path: path.read_text(encoding="utf-8-sig").partition("\n")[0]
             for path in tests.rglob("*.[ct]sv")}
    found |= {path for path, head in heads.items()
              if head.startswith("Trade ") or "TradingView" in head}
    assert not found, sorted(path.relative_to(tests).as_posix() for path in found)
