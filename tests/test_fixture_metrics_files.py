"""Validate fixture metrics.json files parse cleanly and keep reader keys."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_ROOT = REPO_ROOT / "tests" / "fixtures"

# SHA-256 digest of the unused fixture metadata key removed from metrics.json.
REMOVED_METADATA_KEY_SHA256 = (
    "db5dc0c48fb8fb7ebffdc93645e5b5ed3962e73d592f3ea386210620ea7e028f"
)

READER_KEYS: tuple[str, ...] = ("trades", "tvTradesCsvHash", "symbol", "interval")

# Derived from every tests/fixtures/**/metrics.json blob on base
# 9a9151318f38f38bfe3553bbf54b0796e9aa1dfc: all 48 files carried all four keys.
BASE_METRICS_READER_KEYS: dict[str, tuple[str, ...]] = {
    "tests/fixtures/bar_magnifier/mi-fx-us_eq_a-15/metrics.json": READER_KEYS,
    "tests/fixtures/bar_magnifier/w9mag-fx-us_eq_a-15-off/metrics.json": READER_KEYS,
    "tests/fixtures/c7_tv_evidence/tv-us_eq_a/metrics.json": READER_KEYS,
    "tests/fixtures/color_tv/color-v5-eth15/metrics.json": READER_KEYS,
    "tests/fixtures/color_tv/color-v6-eth15/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w8b-box-delete-setter/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w8b-box-evict-array/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w8b-box-evict-readout/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w8b-box-evict-readout2/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w8b-box-evict-readout3/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w8b-box-evict-setter/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w8b-box-evict-timing/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w8b-box-gc-cap100/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w8b-box-gc-steps/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w8b-drawing-na-after-delete/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w8b-line-delete-collect/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w9dg-default-cap/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w9dg-label-collect/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w9dg-label-collect2/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w9dg-pin-holders/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w9dg-pin-holders2/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w9dg-pin-holders3/metrics.json": READER_KEYS,
    "tests/fixtures/drawing_lifetime/w9dg-pin-locals/metrics.json": READER_KEYS,
    "tests/fixtures/function_global_history/w8e-r4-fn-global-history/metrics.json": READER_KEYS,
    "tests/fixtures/function_global_history/w8e-r5-fn-builtin-history/metrics.json": READER_KEYS,
    "tests/fixtures/function_global_history/w9-fn-history-conditional/metrics.json": READER_KEYS,
    "tests/fixtures/function_global_history/w9-fn-history-model/metrics.json": READER_KEYS,
    "tests/fixtures/lazy_call_history/tg-lazyhist-btc15/metrics.json": READER_KEYS,
    "tests/fixtures/session_ismarket/cgim-flags-us_eq_a-60-24x7/metrics.json": READER_KEYS,
    "tests/fixtures/session_ismarket/cgs2-flags-hkex700-15/metrics.json": READER_KEYS,
    "tests/fixtures/session_ismarket/cgs2-flags-tse7203-15/metrics.json": READER_KEYS,
    "tests/fixtures/session_ismarket/hm-g236-us_eq_a-60-24x7/metrics.json": READER_KEYS,
    "tests/fixtures/session_ismarket/ksw-flags-hkex700-240/metrics.json": READER_KEYS,
    "tests/fixtures/session_ismarket/ksw-flags-hkex700-60/metrics.json": READER_KEYS,
    "tests/fixtures/session_ismarket/ksw-flags-tse7203-240/metrics.json": READER_KEYS,
    "tests/fixtures/session_ismarket/ksw-flags-tse7203-60/metrics.json": READER_KEYS,
    "tests/fixtures/strategy_defaults/tvd-all-omit-v6-eth15/metrics.json": READER_KEYS,
    "tests/fixtures/strategy_defaults/tvd-cap-omit-v6-eth15/metrics.json": READER_KEYS,
    "tests/fixtures/strategy_defaults/tvd-cap-x1m-v6-eth15/metrics.json": READER_KEYS,
    "tests/fixtures/strategy_defaults/tvd-qty-fixed1-v6-eth15/metrics.json": READER_KEYS,
    "tests/fixtures/strategy_defaults/tvd-qty-typecash-v6-eth15/metrics.json": READER_KEYS,
    "tests/fixtures/strategy_defaults/tvd-qty-typefixed-v6-eth15/metrics.json": READER_KEYS,
    "tests/fixtures/strategy_defaults/tvd-qty-value1-v6-eth15/metrics.json": READER_KEYS,
    "tests/fixtures/ta_dynamic_length/scoping_copies/metrics.json": READER_KEYS,
    "tests/fixtures/ta_dynamic_length/series_extremes/metrics.json": READER_KEYS,
    "tests/fixtures/ta_dynamic_length/simple_length/metrics.json": READER_KEYS,
    "tests/fixtures/ta_dynamic_length/simple_window/metrics.json": READER_KEYS,
    "tests/fixtures/ta_dynamic_length/supertrend_factor/metrics.json": READER_KEYS,
}


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _find_banned_key_paths(
    value: object, digest: str, prefix: str = ""
) -> list[str]:
    hits: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            if isinstance(key, str):
                loc = f"{prefix}.{key}" if prefix else key
                if _sha256(key) == digest:
                    hits.append(loc)
                hits.extend(_find_banned_key_paths(child, digest, loc))
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            hits.extend(_find_banned_key_paths(item, digest, f"{prefix}[{idx}]"))
    return hits


def test_fixture_metrics_files_parse_and_omit_removed_key() -> None:
    metrics_files = sorted(FIXTURES_ROOT.rglob("metrics.json"))
    assert metrics_files, "No fixture metrics.json files found"

    offenders: list[str] = []
    for path in metrics_files:
        rel = path.relative_to(REPO_ROOT).as_posix()
        with path.open(encoding="utf-8") as fh:
            data = json.load(fh)
        assert isinstance(data, dict), f"{rel} did not parse as a JSON object"
        for loc in _find_banned_key_paths(data, REMOVED_METADATA_KEY_SHA256):
            offenders.append(f"{rel}: {loc}")

    assert not offenders, (
        "Removed metadata key still present in fixture metrics.json files:\n"
        + "\n".join(offenders)
    )


def test_fixture_metrics_files_keep_base_reader_keys() -> None:
    discovered = {
        path.relative_to(REPO_ROOT).as_posix()
        for path in FIXTURES_ROOT.rglob("metrics.json")
    }
    missing_files = sorted(set(BASE_METRICS_READER_KEYS) - discovered)
    assert not missing_files, f"Missing fixture metrics.json files: {missing_files}"

    missing_keys: list[str] = []
    for rel, expected_keys in BASE_METRICS_READER_KEYS.items():
        path = REPO_ROOT / rel
        with path.open(encoding="utf-8") as fh:
            data = json.load(fh)
        assert isinstance(data, dict), f"{rel} did not parse as a JSON object"
        for key in expected_keys:
            if key not in data:
                missing_keys.append(f"{rel}: missing {key}")

    assert not missing_keys, (
        "Reader keys missing from fixture metrics.json files:\n"
        + "\n".join(missing_keys)
    )


def test_find_banned_key_paths_detects_nested_key() -> None:
    key = "sentinelKeyName"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    payload = {"outer": [{"nested": {key: "v1"}}]}
    assert _find_banned_key_paths(payload, digest) == [f"outer[0].nested.{key}"]
    assert _find_banned_key_paths({"trades": 1, "symbol": "X"}, digest) == []
