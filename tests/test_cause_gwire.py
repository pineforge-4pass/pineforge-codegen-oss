"""Wire contracts survive stale copies of the old module constants.

Compare source text, emitted C++, compact inventory JSON and CLI streams at
their boundaries. No strategy is linked or run.
"""

import json

import pytest

from pineforge_codegen import (
    pine_libraries, request_feed_inventory, timeframe_token_cli, transpile,
    transpile_with_request_inventory,
)
from tests._pine_libraries import Layout, library_text, sha256
from tests.test_timeframe_token_cli import MALFORMED_TEXT, _main

BASE = "pftest/Base/1"
SCRIPT = """//@version=6
strategy("wire")
import pftest/Base/1 as B
if B.twice(close) > open
    strategy.entry("L", strategy.long)
"""


@pytest.fixture
def layout(tmp_path, monkeypatch):
    layout = Layout(tmp_path)
    for key, value in layout.env.items():
        monkeypatch.setenv(key, value)
    return layout


def test_index_tag_is_optional_only_when_absent(layout, monkeypatch):
    text = library_text(BASE)
    data = text.encode("utf-8")
    layout.add_probe("probe", SCRIPT.encode(), {BASE: sha256(data)})
    # Only the index can locate these bytes.
    (layout.libraries / "only.pine").write_bytes(data)
    index = layout.libraries / "libraries.json"
    entries = b'"libraries":{"pftest/Base/1":{"file":"only.pine"}}}'
    expected = transpile(SCRIPT, libraries={BASE: text})
    monkeypatch.setattr(pine_libraries, "LIBRARIES_SCHEMA", "stale")
    for prefix in (b'{', b'{"schemaVersion":"pineforge-pine-libraries/v1",'):
        index.write_bytes(prefix + entries)
        assert transpile(SCRIPT) == expected
    for prefix in (b'{"schemaVersion":null,', b'{"schemaVersion":"stale",'):
        index.write_bytes(prefix + entries)
        with pytest.raises(pine_libraries.LibraryResolveError, match="source is missing"):
            pine_libraries.library_resolver(SCRIPT, None).load(BASE)


def test_manifest_requires_its_own_tag(layout, monkeypatch):
    digest = layout.add_library(BASE)
    probe = layout.requests / "probe"
    probe.mkdir()
    manifest = probe / "requests.json"
    pins = (b'"probe":{"strategySha256":"%s"},"libraries":['
            b'{"import":"pftest/Base/1","access":"open","sha256":"%s"}]}'
            % (sha256(SCRIPT.encode()).encode(), digest.encode()))
    monkeypatch.setattr(pine_libraries, "REQUESTS_SCHEMA", "stale")
    manifest.write_bytes(b'{"schemaVersion":"pineforge-probe-requests/v1",' + pins)
    assert pine_libraries.library_resolver(SCRIPT, None).load(BASE).text == library_text(BASE)
    for prefix in (b'{', b'{"schemaVersion":"stale",', b'{"schemaVersion":null,'):
        manifest.write_bytes(prefix + pins)
        assert not pine_libraries.library_resolver(SCRIPT, None).configured


def _compact(inventory):
    return json.dumps(inventory, separators=(",", ":")).encode("ascii")


def test_build_writes_the_inventory_contract(monkeypatch):
    source = ('//@version=6\nstrategy("wire")\n'
              'c = request.security(syminfo.tickerid, "D", close)\n'
              'if c > 0\n    strategy.entry("L", strategy.long)\n')
    monkeypatch.setattr(request_feed_inventory, "SCHEMA", "stale")
    result = transpile_with_request_inventory(source, primary_chart_timeframe="1W")
    assert result["cpp"] == transpile(source)
    assert _compact(result["request_feed_inventory"]) == (
        b'{"schema":"pineforge-request-feed-inventory/v1","source_sha256":"%s",'
        b'"artifact_sha256":null,"primary_chart_timeframe":"W",'
        b'"entries":[{"kind":"token","timeframe":"D"}]}'
        % sha256(result["cpp"].encode("utf-8")).encode())


def test_bind_reads_and_rewrites_the_inventory_contract(monkeypatch):
    wire = (b'{"schema":"pineforge-request-feed-inventory/v1","source_sha256":"'
            b'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",'
            b'"artifact_sha256":%s,"primary_chart_timeframe":null,'
            b'"entries":[{"kind":"input","key":"HTF","default":"240"},{"kind":"unknown"}]}')
    inventory = json.loads(wire % b"null")
    monkeypatch.setattr(request_feed_inventory, "SCHEMA", "stale")
    bound = request_feed_inventory.bind_request_feed_inventory(inventory, b"abc", b"")
    assert _compact(bound) == wire % (
        b'"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"')
    with pytest.raises(request_feed_inventory.RequestFeedInventoryError,
                       match="inventory schema is not pineforge-request-feed-inventory/v1"):
        request_feed_inventory.bind_request_feed_inventory(
            dict(inventory, schema="stale"), b"abc", b"")


def test_token_request_ignores_the_cli_version_copy(monkeypatch):
    monkeypatch.setattr(timeframe_token_cli, "PROTOCOL_VERSION", 2)
    assert _main(monkeypatch, b'{"version":2,"values":[]}') == (2, b"", MALFORMED_TEXT)
    assert _main(monkeypatch, b'{"version":1,"values":[1e0,"1W"]}') == (
        0, b'{"version":1,"tokens":[null,"W"]}\n', "")


def test_token_result_uses_the_protocol_after_conversion(monkeypatch):
    def convert(value):
        monkeypatch.setattr(timeframe_token_cli, "PROTOCOL_VERSION", 2)
        return request_feed_inventory.canonical_wire_timeframe(value)

    monkeypatch.setattr(timeframe_token_cli, "canonical_wire_timeframe", convert)
    assert _main(monkeypatch, b'{"version":1,"values":["M",true]}') == (
        0, b'{"version":1,"tokens":["1M",null]}\n', "")
