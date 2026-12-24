"""Measure the actual JSON result, before a client decodes and re-encodes it."""
import asyncio
import json
import sys

import httpx2
from mcp_types import CLIENT_CAPABILITIES_META_KEY, PROTOCOL_VERSION_META_KEY, SERVER_INFO_META_KEY
from mcp_types.version import LATEST_MODERN_VERSION
import pytest

from lokf.snapshots import SnapshotReader, build_server, capture_snapshot


@pytest.fixture
def store(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "index.md").write_text("---\nbase_iri: https://example.org/kb/\n---\n")
    (kb / "note.md").write_text("---\ntype: Person\ntitle: Test\n---\n" + "a" * 4000)
    (kb / "unicode.md").write_text("---\ntype: Person\ntitle: Test\n---\n" + '🌵漢"\\\n' * 500, encoding="utf-8")
    path = tmp_path / "store.sqlite"
    capture_snapshot(kb, path)
    return path


def request(path, **args):
    meta = {PROTOCOL_VERSION_META_KEY: LATEST_MODERN_VERSION, CLIENT_CAPABILITIES_META_KEY: {}}
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "read_document_chunk", "_meta": meta, "arguments": {"path": path, **args}}}


def check_page(raw, cap):
    # Exclude only the JSON-RPC envelope. In particular, keep ASCII escapes intact.
    text = raw.decode().split('"result":', 1)[1].lstrip()
    result, end = json.JSONDecoder().raw_decode(text)
    assert result == json.loads(raw)["result"] and not result["isError"]
    assert SERVER_INFO_META_KEY in result["_meta"]
    assert len(text[:end].encode()) <= cap
    return result["structuredContent"]


def test_modern_stdio_reserves_server_metadata(store):
    async def run():
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "lokf.cli", "snapshot", "mcp", "--store", str(store), "--max-response-bytes", "2048",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        )
        try:
            proc.stdin.write(json.dumps(request("note.md")).encode() + b"\n")
            await proc.stdin.drain()
            page = check_page(await asyncio.wait_for(proc.stdout.readline(), 30), 2048)
            assert page["next_cursor"] and page["end"] > 0
        finally:
            proc.stdin.close()
            await asyncio.wait_for(proc.wait(), 10)

    asyncio.run(run())


def test_modern_http_counts_unicode_escapes_and_cursors(store):
    async def run():
        server = build_server(SnapshotReader(store))
        app = server.streamable_http_app(stateless_http=True, json_response=True)
        headers = {"MCP-Protocol-Version": LATEST_MODERN_VERSION, "MCP-Method": "tools/call",
                   "MCP-Name": "read_document_chunk", "Accept": "application/json, text/event-stream"}
        async with app.router.lifespan_context(app), httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://127.0.0.1:8000", headers=headers,
        ) as client:
            args = {}
            chunks = []
            while True:
                response = await client.post("/mcp", json=request("unicode.md", max_bytes=2048, **args))
                assert response.status_code == 200
                page = check_page(response.content, 2048)
                assert page["end"] > page["offset"]
                chunks.append(page["markdown"])
                if not page["truncated"]:
                    break
                args = {"snapshot": page["snapshot"], "cursor": page["next_cursor"]}
            assert len(chunks) > 1
            assert "".join(chunks) == (store.parent / "kb/unicode.md").read_text(encoding="utf-8")

    asyncio.run(run())
