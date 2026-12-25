"""Exercise the CLI's actual Streamable HTTP endpoints with an MCP client."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import re
import shutil
import subprocess
import sys

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import pytest
from rich.text import Text
from typer.testing import CliRunner

from lokf.authoring import initialize_store
from lokf.cli import app
from lokf.registry import Registry, entry_for_bundle

BASE = "https://example.org/kb/"
NOTE = "---\ntype: Person\ntitle: First\n---\n"


@pytest.fixture
def bundle(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "index.md").write_text(f"---\nbase_iri: {BASE}\ntitle: Test\n---\n")
    (kb / "note.md").write_text(NOTE)
    return kb


@asynccontextmanager
async def endpoint(*args):
    # Port zero lets the kernel allocate a port and keeps it bound through startup.
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "lokf.cli", *map(str, args), "--http-port", "0", stderr=asyncio.subprocess.PIPE,
    )
    try:
        while line := await asyncio.wait_for(process.stderr.readline(), 30):
            match = re.search(rb"http://127\.0\.0\.1:\d+", line)
            if match:
                break
        else:
            pytest.fail(f"MCP server exited before listening: {args}")
        url = match[0].decode() + "/mcp"
        async with httpx2.AsyncClient(trust_env=False) as http:
            async with streamable_http_client(url, http_client=http) as streams, ClientSession(*streams) as client:
                hello = await client.initialize()
                page = await client.list_tools()
                yield client, hello.server_info.name, {t.name for t in page.tools}, url
    finally:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 10)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
                raise


async def call(client, tool, **args):
    result = await client.call_tool(tool, args)
    assert not result.is_error, result.content
    return result.structured_content or json.loads(result.content[0].text)


def test_http_toolkit_is_bound_and_read_only(bundle, tmp_path):
    runner = CliRunner()
    assert runner.invoke(app, ["mcp", "--http-port", "8000"]).exit_code == 2
    assert runner.invoke(app, ["mcp", "--bundle", str(bundle)]).exit_code == 2
    outside = tmp_path / "private.md"
    outside.write_text(NOTE)
    (bundle / "link.md").symlink_to(outside)

    async def run():
        async with endpoint("mcp", "--bundle", bundle) as (client, name, tools, url):
            assert name == "lokf" and len(tools) == 9
            assert (await call(client, "bundle_summary", bundle="."))["concept_count"] == 1
            doc = await call(client, "describe_concept", bundle=".", concept_id="note")
            assert doc["turtle"] == (await call(client, "convert", source="note.md"))["rdf"]
            assert (await call(client, "sparql_query", bundle=".", query="ASK { ?s ?p ?o }"))["boolean"]
            assert (await call(client, "validate_bundle", bundle="."))["concept_count"] == 1
            for limit in (0, 101):
                result = await client.call_tool("validate_bundle", {"bundle": ".", "max_diagnostics": limit})
                assert result.is_error and "max_diagnostics" in result.content[0].text
            assert "unknown format" in (await call(client, "convert", source="note.md", format="bad"))["error"]
            # Single-concept projections read link targets but skip unrelated documents.
            (bundle / "note.md").write_text(NOTE + "[Person](target.md)")
            (bundle / "target.md").write_text(NOTE.replace("type:", "id: alternate\ntype:"))
            (bundle / "broken.md").write_bytes(b"\xff")
            rdf = await call(client, "convert", source="note.md", format="nt")
            assert f"<{BASE}alternate>" in rdf["rdf"]
            failure = await client.call_tool("sparql_query", {"bundle": ".", "query": "ASK {}"})
            assert failure.is_error and str(tmp_path) not in failure.content[0].text
            for tool, args in [
                ("list_concepts", {"bundle": str(tmp_path)}),
                ("convert", {"source": "../private.md"}),
                ("convert", {"source": "link.md"}),
                ("get_vocabulary", {"schema": str(outside)}),
                ("validate_bundle", {"bundle": ".", "check_resources": True, "root": ".."}),
                ("propose_relations", {"bundle": ".", "apply": True}),
            ]:
                result = await client.call_tool(tool, args)
                assert result.is_error and str(tmp_path) not in result.content[0].text
            async with httpx2.AsyncClient(trust_env=False) as http:
                assert (await http.post(url, json={}, headers={"Origin": "https://other.invalid"})).status_code == 403
                assert (await http.post(url, json={}, headers={"Host": "other.invalid"})).status_code == 421

    asyncio.run(run())


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_http_validation_checks_a_03_bundles_project_files(bundle, tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text("Run make.\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "docs"], check=True)
    (bundle / "index.md").write_text(f'---\nbase_iri: {BASE}\ntitle: Test\nokf_version: "0.3"\n---\n')
    (bundle / "note.md").write_text(NOTE.replace("---\n", "---\n", 1).rstrip("-\n")
                                    + "\nsources: [{resource: ../docs/guide.md, excerpt: Run make.}]\n---\n")

    async def run():
        async with endpoint("mcp", "--bundle", bundle, "--root", tmp_path) as (client, _, _, _):
            result = await call(client, "validate_bundle", bundle=".", check_resources=True, check_excerpts=True)
            assert result["outcome"] == "valid", result["diagnostics"]
            assert result["excerpts"]["local"] == 1 and result["resources"]["local"] == 1

    asyncio.run(run())


def test_http_validation_resolves_shared_subjects(bundle):
    (bundle / "a.md").write_text("---\ntype: Service\nid: schema:Place\ndependsOn: [missing]\n---\n")
    other = bundle / "z.md"
    other.write_text("---\ntype: Service\nid: http://schema.org/Place\n---\n")

    async def run():
        async with endpoint("mcp", "--bundle", bundle) as (client, *_):
            ids = await call(client, "validate_bundle", bundle=".", check_ids=True)
            assert ids["outcome"] == "invalid" and ids["diagnostics"][0]["code"] == "id.duplicate"

            async def sources():
                report = await call(client, "validate_bundle", bundle=".", shacl=True)
                return {d["document"] for d in report["diagnostics"] if d["code"] == "shacl.Class"
                        and d["field"] == "http://purl.org/dc/terms/requires"}

            assert await sources() == {"a.md"}
            other.write_bytes((bundle / "a.md").read_bytes())
            assert await sources() == {None}

    asyncio.run(run())


def test_http_registry(bundle, tmp_path):
    bad = CliRunner().invoke(app, ["registry", "mcp", "--max-request-bytes", "512",
                                   "--registry", str(tmp_path / "absent.yaml")])
    assert bad.exit_code == 2
    message = Text.from_ansi(bad.output).plain
    assert "requires" in message and "--http-port" in message
    reg = Registry(path=tmp_path / "registry.yaml", title="Test")
    reg.add(entry_for_bundle(bundle))
    reg.save()

    async def run():
        async with endpoint("registry", "mcp", "--registry", reg.path, "--max-triples", 1) as (client, name, tools, _):
            assert name == "lokf-registry" and len(tools) == 5
            walk = await call(client, "subgraph", iris=[BASE, BASE + "note"], limit=100)
            assert walk["count"] == 1 and walk["reason"] == "limit"
            for selector in ({"snapshot": "old"}, {"cursor": "previous"}, {"paginate": True}):
                reply = await client.call_tool("federated_sparql", {"query": "ASK {}", **selector})
                assert reply.is_error and "Unsupported" in reply.content[0].text
            description = next(t for t in (await client.list_tools()).tools if t.name == "read_document").description
            assert "no local copy" in description and "source URL was not checked" in description
            assert (await call(client, "read_document", iri=BASE + "note"))["markdown"] == NOTE
            assert (await call(client, "resolve_iri", iri=BASE + "note"))["source_url"] is None
            (bundle / "note.md").write_bytes(b"\xff")
            failure = await call(client, "read_document", iri=BASE + "note")
            assert failure["code"] == "invalid_utf8" and str(bundle) not in str(failure)
            (bundle / "note.md").write_text(NOTE)
            bundle.rename(tmp_path / "moved")
            bundle.symlink_to(tmp_path / "moved", target_is_directory=True)
            assert (await call(client, "read_document", iri=BASE + "note"))["code"] == "read_error"

    asyncio.run(run())


def test_http_writer_recovery_and_independent_snapshot_reader(bundle, tmp_path):
    store = tmp_path / "store.sqlite"
    first = initialize_store(bundle, store, writers=["pat"])
    writer = ("managed", "mcp", "--store", store, "--writer", "pat", "--max-request-bytes", "2048")
    updated = NOTE.replace("First", "Second")
    args = {"operation_id": "edit", "expected_generation": first["generation"],
            "changes": [{"op": "update", "path": "note.md", "markdown": updated}]}

    async def run():
        async with endpoint(*writer) as (client, name, tools, url):
            assert name == "lokf-authoring" and "apply_changes" in tools
            assert (await call(client, "get_publication"))["generation"] == first["generation"]
            request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "apply_changes", "arguments": args}}
            headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
            body = json.dumps(request).encode()

            async def chunks():
                yield body
                yield b" " * 2048

            async with httpx2.AsyncClient(headers=headers, trust_env=False) as http:
                for data in (body + b" " * 2048, chunks()):
                    assert (await http.post(url, content=data)).status_code == 413
                assert (await call(client, "inspect_operation", operation_id="edit"))["outcome"] == "unknown"
                # Discard the response body. The caller only knows the operation ID after reconnecting.
                async with http.stream("POST", url, content=body) as response:
                    assert response.status_code == 200
        async with endpoint(*writer) as (client, _, _, _):
            receipt = await call(client, "inspect_operation", operation_id="edit")
            assert receipt["outcome"] == "published"
            assert await call(client, "apply_changes", **args) == receipt
        async with endpoint("snapshot", "mcp", "--store", store) as (client, name, tools, _):
            assert name == "lokf-snapshots" and "apply_changes" not in tools
            assert (await client.call_tool("apply_changes", args)).is_error
            for pin, expected in [(first["snapshot"], NOTE), (receipt["snapshot"], updated)]:
                doc = await call(client, "read_document", snapshot=pin, path="note.md")
                assert doc["markdown"] == expected

    asyncio.run(run())


def test_http_read_limit_and_live_index_cursor(bundle):
    (bundle / "0-prose.md").write_text("Plain Markdown with no concept")
    (bundle / "5-prose.md").write_text("Another page of prose")
    for i in range(8):
        (bundle / f"{i}.md").write_text(NOTE)

    async def run():
        async with endpoint("mcp", "--bundle", bundle, "--max-response-bytes", "2048", "--max-rows", 2) as (client, *_):
            async def read(tool, **args):
                result = await client.call_tool(tool, {"bundle": ".", **args})
                size = len(result.model_dump_json(by_alias=True, exclude_none=True).encode())
                assert size <= min(2048, args.get("max_bytes", 2048))
                return result

            assert (await read("list_concepts")).is_error
            assert (await read("get_vocabulary")).is_error
            (bundle / "log.md").write_text("## 2026-01-01\n" * 10)
            report = (await read("validate_bundle", strict=True)).structured_content
            assert report["outcome"] == "invalid" and report["omitted"] > 0
            assert report["diagnostic_count"] == len(report["diagnostics"]) + report["omitted"]
            first = (await read("list_concepts_page", max_bytes=65536)).structured_content
            assert len(first["concepts"]) == 2
            names, page = [], first
            while True:
                names.extend(item["concept_id"] for item in page["concepts"])
                if not page["truncated"]:
                    assert "next_cursor" not in page
                    break
                assert len(names) <= 9 and page["concepts"]
                page = (await read("list_concepts_page", cursor=page["next_cursor"],
                                   max_bytes=1400)).structured_content
                assert page["revision"] == first["revision"]
            assert names == [str(i) for i in range(8)] + ["note"]

            for filename in ("0.md", f"{len(first['concepts'])}.md", "note.md"):
                (bundle / filename).write_bytes(b"\xff")
                stale = await read("list_concepts_page", cursor=first["next_cursor"])
                assert stale.is_error and "stale" in stale.content[0].text
                broken = await read("list_concepts_page")
                message = broken.content[0].text
                assert broken.is_error and "UTF-8" in message and filename in message and str(bundle) not in message
                (bundle / filename).write_text(NOTE)
            (bundle / "0.md").write_bytes(NOTE.replace("\n", "\r\n").encode())
            assert (await read("list_concepts_page", cursor=first["next_cursor"])).is_error
            (bundle / "0.md").write_text(NOTE)
            (bundle / "note.md").write_text(NOTE + "New body")
            stale = await read("list_concepts_page", cursor=first["next_cursor"])
            assert stale.is_error and "stale" in stale.content[0].text
            assert (await read("list_concepts_page", cursor="bad")).is_error
            assert (await read("describe_concept", concept_id="x" * 3000)).is_error

    asyncio.run(run())
