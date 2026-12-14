"""JSON boundaries for library resolution, feed inventories and token batches.

Only the codecs handle schema and version fields. The records passed to the
generator carry the payload, including any values needed for diagnostics.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass


LIBRARIES_SCHEMA = "pineforge-pine-libraries/v1"


@dataclass(frozen=True, slots=True)
class IndexedLibrary:
    access: object = None
    file: str | None = None


def decode_library_index(text: str) -> dict[str, IndexedLibrary]:
    """An absent tag is valid for the index alone."""
    doc = json.loads(text)
    if (not isinstance(doc, dict)
            or doc.get("schemaVersion", LIBRARIES_SCHEMA) != LIBRARIES_SCHEMA
            or not isinstance(doc.get("libraries"), dict)):
        return {}
    index = {}
    for path, entry in doc["libraries"].items():
        if isinstance(entry, dict):
            file = entry.get("file")
            index[path] = IndexedLibrary(
                entry.get("access"), file if isinstance(file, str) else None)
    return index


REQUESTS_SCHEMA = "pineforge-probe-requests/v1"


@dataclass(frozen=True, slots=True)
class LibraryPin:
    path: str
    access: object
    sha256: str | None


@dataclass(frozen=True, slots=True)
class RequestManifest:
    strategy_sha256: str
    libraries: Iterator[LibraryPin]


def _library_pins(entries) -> Iterator[LibraryPin]:
    # Only the uniquely selected manifest's libraries are ever inspected.
    for entry in entries or ():
        if isinstance(entry, dict) and isinstance(entry.get("import"), str):
            sha = entry.get("sha256")
            yield LibraryPin(
                entry["import"], entry.get("access"), sha if isinstance(sha, str) else None)


def decode_request_manifest(text: str) -> RequestManifest | None:
    doc = json.loads(text)
    if not isinstance(doc, dict) or doc.get("schemaVersion") != REQUESTS_SCHEMA:
        return None
    probe = doc.get("probe")
    sha = probe.get("strategySha256") if isinstance(probe, dict) else None
    if not isinstance(sha, str):
        return None
    return RequestManifest(sha.lower(), _library_pins(doc.get("libraries")))


FEED_SCHEMA = "pineforge-request-feed-inventory/v1"
_FEED_KEYS = ("schema", "source_sha256", "artifact_sha256", "primary_chart_timeframe", "entries")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_WIRE_TOKEN = re.compile(r"(?:([1-9][0-9]*)([DWMS])?|([DWMS]))")


class RequestFeedInventoryError(ValueError):
    """An inventory input the producer or bind helper cannot use."""


def canonical_wire_timeframe(text) -> str | None:
    """``text`` as the inventory's wire token, or None when it is none."""
    if type(text) is not str:
        return None
    matched = _WIRE_TOKEN.fullmatch(text)
    if matched is None:
        return None
    digits, unit, bare = matched.groups()
    if bare is not None:
        return bare if bare in ("D", "W") else "1" + bare
    if unit is None:
        return digits
    if digits == "1" and unit in ("D", "W"):
        return unit
    return digits + unit


@dataclass(frozen=True, slots=True)
class TokenFeed:
    timeframe: str


@dataclass(frozen=True, slots=True)
class InputFeed:
    key: str
    default: str


@dataclass(frozen=True, slots=True)
class UnknownFeed:
    """A request whose timeframe cannot be established at compile time."""


FeedEntry = TokenFeed | InputFeed | UnknownFeed


@dataclass(frozen=True, slots=True)
class FeedInventory:
    source_sha256: str
    artifact_sha256: str | None
    primary_chart_timeframe: str | None
    entries: list[FeedEntry]


def _is_hex64(value) -> bool:
    return type(value) is str and _HEX64.fullmatch(value) is not None


def _is_wire_token(value) -> bool:
    return type(value) is str and canonical_wire_timeframe(value) == value


def _decode_feed_entry(entry) -> FeedEntry | None:
    if not isinstance(entry, dict):
        return None
    kind = entry.get("kind")
    if (kind == "token" and set(entry) == {"kind", "timeframe"}
            and _is_wire_token(entry["timeframe"])):
        return TokenFeed(entry["timeframe"])
    if (kind == "input" and set(entry) == {"kind", "key", "default"}
            and type(entry["key"]) is str and type(entry["default"]) is str):
        return InputFeed(entry["key"], entry["default"])
    if kind == "unknown" and set(entry) == {"kind"}:
        return UnknownFeed()
    return None


def decode_feed_inventory(inventory) -> FeedInventory:
    """Validate the entire untrusted object before checking binding inputs."""
    if not isinstance(inventory, dict) or set(inventory) != set(_FEED_KEYS):
        raise RequestFeedInventoryError(
            "inventory is not an object with exactly the keys " + ", ".join(_FEED_KEYS))
    if type(inventory["schema"]) is not str or inventory["schema"] != FEED_SCHEMA:
        raise RequestFeedInventoryError(f"inventory schema is not {FEED_SCHEMA}")
    source = inventory["source_sha256"]
    if not _is_hex64(source):
        raise RequestFeedInventoryError("inventory source_sha256 is not 64 lowercase hex digits")
    artifact = inventory["artifact_sha256"]
    if artifact is not None and not _is_hex64(artifact):
        raise RequestFeedInventoryError(
            "inventory artifact_sha256 is neither null nor 64 lowercase hex digits")
    primary = inventory["primary_chart_timeframe"]
    if primary is not None and not _is_wire_token(primary):
        raise RequestFeedInventoryError(
            "inventory primary_chart_timeframe is neither null nor a canonical wire token")
    entries = inventory["entries"]
    if not isinstance(entries, list):
        raise RequestFeedInventoryError("inventory entries is not a list")
    decoded = []
    for position, entry in enumerate(entries):
        item = _decode_feed_entry(entry)
        if item is None:
            raise RequestFeedInventoryError(
                f"inventory entries[{position}] is not exactly one of token, input or unknown")
        decoded.append(item)
    return FeedInventory(source, artifact, primary, decoded)


def _encode_feed_entry(entry: FeedEntry) -> dict:
    if isinstance(entry, TokenFeed):
        return {"kind": "token", "timeframe": entry.timeframe}
    if isinstance(entry, InputFeed):
        return {"kind": "input", "key": entry.key, "default": entry.default}
    return {"kind": "unknown"}


def encode_feed_inventory(inventory: FeedInventory) -> dict:
    """Both production and binding emit fresh dictionaries in wire order."""
    return {
        "schema": FEED_SCHEMA,
        "source_sha256": inventory.source_sha256,
        "artifact_sha256": inventory.artifact_sha256,
        "primary_chart_timeframe": inventory.primary_chart_timeframe,
        "entries": [_encode_feed_entry(entry) for entry in inventory.entries],
    }


PROTOCOL_VERSION = 1
_REQUEST_KEYS = frozenset({"version", "values"})


@dataclass(frozen=True, slots=True)
class TokenRequest:
    values: list[object]


@dataclass(frozen=True, slots=True)
class TokenResult:
    tokens: list[str | None]


class MalformedTokenRequest(Exception):
    """The token batch is not a well-formed request."""


@dataclass(slots=True)
class _JsonNumber:
    """Keep the literal without converting it or imposing a digit limit."""

    literal: str
    is_integer: bool


def _object(pairs: list) -> dict:
    """A JSON object's members; a repeated key is refused (strict JSON)."""
    members = {}
    for key, value in pairs:
        if key in members:
            raise ValueError("duplicate key")
        members[key] = value
    return members


def _refuse_constant(name: str):
    """NaN, Infinity and -Infinity are not JSON."""
    raise ValueError("not strict JSON")


def decode_token_request(raw: bytes) -> TokenRequest:
    """Strict UTF-8 JSON, with the version checked as an integer literal."""
    try:
        request = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_object,
            parse_int=lambda literal: _JsonNumber(literal, True),
            parse_float=lambda literal: _JsonNumber(literal, False),
            parse_constant=_refuse_constant,
        )
    except (ValueError, RecursionError):
        # UnicodeDecodeError is a ValueError. A document nested past the
        # parser's recursion limit is JSON the parser cannot read.
        raise MalformedTokenRequest from None
    if type(request) is not dict or set(request) != _REQUEST_KEYS:
        raise MalformedTokenRequest
    version = request["version"]
    if not (isinstance(version, _JsonNumber) and version.is_integer
            and version.literal == str(PROTOCOL_VERSION)):
        raise MalformedTokenRequest
    if type(request["values"]) is not list:
        raise MalformedTokenRequest
    return TokenRequest(request["values"])


def encode_token_result(result: TokenResult) -> bytes:
    text = json.dumps({"version": PROTOCOL_VERSION, "tokens": result.tokens},
                      separators=(",", ":"))
    return (text + "\n").encode("ascii")
