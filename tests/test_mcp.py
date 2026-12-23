"""Tests for the LOKF MCP stdio server in ``lokf.mcp_server``.

MCPServer's introspection API is async; sync tests wrap it in ``asyncio.run``
(no pytest-asyncio). The tool functions themselves are plain callables, so the
functional tests invoke them directly against ``examples/acme-knowledge``.
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import shutil

from mcp.server.mcpserver.exceptions import ToolError
import pytest

import lokf.mcp_server as mcp

BUNDLE = str(pathlib.Path(__file__).resolve().parents[1] / "examples" / "acme-knowledge")

TOOL_NAMES = {
    "list_concepts",
    "list_concepts_page",
    "describe_concept",
    "sparql_query",
    "convert",
    "propose_relations",
    "get_vocabulary",
    "bundle_summary",
    "validate_bundle",
}


def test_server_imports_and_named():
    assert mcp.server.name == "lokf"


def test_tool_inventory():
    tools = asyncio.run(mcp.server.list_tools())
    assert {t.name for t in tools} == TOOL_NAMES


def test_list_concepts():
    concepts = mcp.list_concepts(BUNDLE)
    assert len(concepts) == 8
    assert all(
        set(c) == {"concept_id", "type", "title", "iri", "status", "trust_tier"}
        for c in concepts
    )
    # No trust frontmatter in the bundle yet ⇒ the specified defaults.
    assert all(c["status"] == "stable" for c in concepts)


def test_describe_concept():
    d = mcp.describe_concept(BUNDLE, "metrics/weekly-active-users")
    assert d["type"] == "Metric"
    assert "human_reviewed_at" in d["trust"]
    assert "edited_since_human_review" in d["trust"]
    assert d["turtle"]
    assert "lokf:Metric" in d["turtle"]


def test_describe_concept_not_found():
    assert "error" in mcp.describe_concept(BUNDLE, "no/such-concept")


def test_concept_under_a_section_index_projects_under_the_bundle_base_iri():
    """describe_concept and convert project one file, which roots at the
    `index.md` declaring the bundle rather than the section's own: rooted at
    the section, the turtle named `file://` IRIs while `iri` named the
    bundle's."""
    nested = pathlib.Path(__file__).resolve().parent / "fixtures" / "nested-index"
    d = mcp.describe_concept(str(nested), "genetics/lrrk2")
    assert d["iri"] == "https://kb.example/knowledge/genetics/lrrk2"
    assert f"<{d['iri']}>" in d["turtle"]
    assert "file://" not in d["turtle"]
    out = mcp.convert(str(nested / "genetics" / "lrrk2.md"), "nt")
    assert "<https://kb.example/knowledge/genetics/lrrk2#smith-2020>" in out["rdf"]
    assert "file://" not in out["rdf"]


def test_sparql_select_metrics():
    result = mcp.sparql_query(
        BUNDLE, "SELECT ?m ?t WHERE { ?m a lokf:Metric ; schema:name ?t }"
    )
    assert result["columns"] == ["m", "t"]
    assert result["rows"] == [
        {
            "m": "https://acme.example/knowledge/metrics/weekly-active-users",
            "t": "Weekly Active Users",
        }
    ]


def test_sparql_ask():
    result = mcp.sparql_query(BUNDLE, "ASK { ?s prov:wasDerivedFrom ?o }")
    assert result == {"boolean": True}


def test_sparql_construct():
    from rdflib import Graph

    result = mcp.sparql_query(
        BUNDLE, "CONSTRUCT { ?s a lokf:Metric } WHERE { ?s a lokf:Metric }"
    )
    assert "turtle" in result
    assert result["turtle"].strip()
    query = "CONSTRUCT { <urn:s> <urn:p> ?n } WHERE { VALUES ?n { 1 2 } }"
    page = mcp.sparql_query(BUNDLE, query, limit=1, max_bytes=1024)
    assert page["truncated"] and len(Graph().parse(data=page["turtle"], format="turtle")) == 1
    # Turtle writes the repeated predicate once. The expanded triples exceed 1 KiB.
    query = query.replace("1 2", " ".join(map(str, range(30))))
    page = mcp.sparql_query(BUNDLE, query, max_bytes=1024)
    assert not page["truncated"] and len(Graph().parse(data=page["turtle"], format="turtle")) == 30


def test_complete_toolkit_graph_has_stable_blank_nodes_and_order():
    from rdflib import Graph

    query = "CONSTRUCT { <urn:s> <urn:p> _:b . _:b <urn:v> ?v } WHERE { VALUES ?v { 1 2 } }"
    first = mcp.sparql_query(BUNDLE, query)["turtle"]
    assert len(Graph().parse(data=first, format="turtle")) == 4
    assert mcp.sparql_query(BUNDLE, query)["turtle"] == first
    second = mcp.sparql_query(BUNDLE, query.replace("1 2", "2 1"), limit=4)
    assert not second["truncated"] and second["turtle"] == first


def test_compact_graph_reuses_long_terms_and_reports_staging_limit(monkeypatch):
    from rdflib import Graph
    from lokf import mcp_pages

    subject = "urn:" + "s" * 1100
    values = " ".join(map(str, range(2000)))
    query = f"CONSTRUCT {{ <{subject}> <urn:p> ?x }} WHERE {{ VALUES ?x {{ {values} }} }}"
    result = mcp.sparql_query(BUNDLE, query)
    assert len(Graph().parse(data=result["turtle"], format="turtle")) == 2000

    monkeypatch.setattr(mcp_pages, "GRAPH_TERM_BYTES", 4096)
    page = mcp.sparql_query(BUNDLE, query, max_bytes=2048)
    assert page["truncated"] and page["reason"] == "staging" and 0 < page["count"] < 2000


def test_cursor_offset_checks_the_format_before_scanning_the_index():
    from lokf import mcp_pages as pages

    last = 10**16 - 1
    token = pages.cursor("index", last)
    assert pages.position(token, "index") == last
    for bad in (pages.cursor("index", last + 1), token[:-1], token + "0", "0" + pages.cursor("index", 1)):
        with pytest.raises(pages.PageError, match="Invalid cursor"):
            pages.offset(bad)


def test_index_reports_unavailable_files_without_exposing_server_paths(tmp_path, monkeypatch):
    note = tmp_path / "note.md"
    note.write_text("---\ntype: Person\n---\n")

    def denied(path):
        raise PermissionError(str(path))

    monkeypatch.setattr(pathlib.Path, "read_bytes", denied)
    with pytest.raises(ToolError, match="unavailable") as error:
        mcp.list_concepts_page(str(tmp_path))
    assert str(tmp_path) not in str(error.value)


def test_sparql_error():
    assert "error" in mcp.sparql_query(BUNDLE, "SELCT nonsense")


def test_convert_dir():
    result = mcp.convert(BUNDLE, "ttl")
    assert result["format"] == "ttl"
    assert "lokf:Metric" in result["rdf"]


def test_convert_bad_format():
    assert "error" in mcp.convert(BUNDLE, "bogus")


def test_propose_relations():
    rows = mcp.propose_relations(BUNDLE)
    assert rows
    for row in rows:
        assert {
            "source",
            "link_text",
            "predicate",
            "curie",
            "confidence",
            "rationale",
        } <= set(row)
        assert "applied" not in row


def test_oversized_proposal_receipt_leaves_files_untouched(tmp_path, monkeypatch):
    kb = shutil.copytree(BUNDLE, tmp_path / "kb")
    shutil.copyfile(kb / "glossary/active-user.md", kb / "glossary/second-user.md")
    before = {path: path.read_bytes() for path in kb.rglob("*.md")}
    monkeypatch.setattr(mcp.server, "max_response_bytes", 1024)
    with pytest.raises(ToolError, match="budget"):
        asyncio.run(mcp.server.call_tool("propose_relations", {"bundle": str(kb), "apply": True}))
    assert all(path.read_bytes() == data for path, data in before.items())


def test_get_vocabulary():
    vocab = mcp.get_vocabulary()
    assert len(vocab["relations"]) >= 10
    assert "Dataset" in vocab["classes"]
    for rel in vocab["relations"]:
        assert set(rel) == {"name", "curie", "uri", "frontmatter_key", "description"}


def test_get_vocabulary_all_returns_the_full_manifest():
    manifest = mcp.get_vocabulary(all=True)
    assert set(manifest) == {"schema_version", "classes", "slots", "enums"}
    assert any(c["name"] == "Parameter" for c in manifest["classes"])


def test_bundle_summary():
    summary = mcp.bundle_summary(BUNDLE)
    assert summary["triple_count"] == 171
    assert summary["concept_count"] == 8
    assert summary["relation_edge_count"] == 22


def test_all_tool_results_json_serializable():
    payloads = [
        mcp.list_concepts(BUNDLE),
        mcp.describe_concept(BUNDLE, "metrics/weekly-active-users"),
        mcp.sparql_query(BUNDLE, "SELECT ?m WHERE { ?m a lokf:Metric }"),
        mcp.convert(BUNDLE, "ttl"),
        mcp.propose_relations(BUNDLE),
        mcp.get_vocabulary(),
        mcp.get_vocabulary(all=True),
        mcp.bundle_summary(BUNDLE),
    ]
    json.dumps(payloads)


def test_validate_bundle_strict_fails_a_content_warning(tmp_path):
    (tmp_path / "index.md").write_text("---\nbase_iri: https://example.org/kb/\ntitle: KB\n---\n")
    (tmp_path / "log.md").write_text("## 2026-01-01\n\n## 2026-02-01\n")
    assert mcp.validate_bundle(str(tmp_path))["outcome"] == "valid"
    result = mcp.validate_bundle(str(tmp_path), strict=True)
    assert result["outcome"] == "invalid" and result["checks"]["logs"] == "failed"
    assert [(d["code"], d["severity"]) for d in result["diagnostics"]] == [("log.heading", "error")]


def test_validate_bundle_keeps_max_diagnostics_in_its_positional_slot(tmp_path):
    (tmp_path / "index.md").write_text("---\nbase_iri: https://example.org/kb/\ntitle: KB\n---\n")
    (tmp_path / "log.md").write_text("## 2026-01-01\n\n## 2026-02-01\n\n## 2026-03-01\n")
    result = mcp.validate_bundle(str(tmp_path), None, False, False, False, False, False, None, 1)
    assert result["outcome"] == "valid"
    assert result["diagnostic_count"] == 2 and len(result["diagnostics"]) == 1


def test_sparql_bounds_and_legacy_answers():
    query = "SELECT ?x WHERE { VALUES ?x { " + "1 " * 1001 + "} }"
    assert "error" in mcp.sparql_query(BUNDLE, query)
    preview = mcp.sparql_query(BUNDLE, query, limit=5000)
    assert len(preview["rows"]) == 1000 and preview["truncated"] and "next_cursor" not in preview
    empty = mcp.sparql_query(BUNDLE, "SELECT ?x WHERE { FILTER(false) }")
    assert empty == {"columns": ["x"], "rows": []}
    assert "error" in mcp.sparql_query(BUNDLE, "SELECT * WHERE { SERVICE <http://example.org> {} }")


def test_sparql_measures_the_encoded_result():
    async def run():
        big = "🌵" * 300
        query = f'SELECT ?x WHERE {{ VALUES ?x {{ "{big}" }} }}'

        async def read(cap):
            result = await mcp.server.call_tool("sparql_query", {"bundle": BUNDLE, "query": query, "max_bytes": cap})
            size = len(result.model_dump_json(by_alias=True, exclude_none=True).encode())
            assert size <= cap
            return json.loads(result.content[0].text), size

        full, size = await read(4096)
        assert not full["truncated"] and await read(size) == (full, size)
        with pytest.raises(ToolError, match="budget"):
            await read(size - 1)
        query = f'SELECT ?x WHERE {{ VALUES ?x {{ "end" "{big}" }} }} ORDER BY STRLEN(?x)'
        partial, _ = await read(1024)
        assert partial["rows"] == [{"x": "end"}] and partial["reason"] == "bytes"

    asyncio.run(run())
