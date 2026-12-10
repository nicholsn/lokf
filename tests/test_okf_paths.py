"""OKF §6 resolution across RDF, export, proposals and local file checks."""
import json

import pytest
from rdflib import Graph, URIRef
from rdflib.namespace import DCTERMS

from lokf import load_bundle, rdf
from lokf.export import to_cytoscape
from lokf.excerpts import check_excerpts
from lokf.paths import local_path
from lokf.resources import check_resources


def write(root, name, front="type: Note", body=""):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{front}\n---\n{body}", encoding="utf-8")
    return path


def test_resolved_edges_match_across_graph_projections(tmp_path):
    write(tmp_path, "index.md", 'okf_version: "0.3"')
    write(tmp_path, "other.md")  # same name at bundle root and in the subdirectory
    write(tmp_path, "notes/other.md", "type: Note\nid: urn:example:other")
    write(tmp_path, "notes/2026 #50% é.md")
    write(tmp_path, "code.md", "type: Reference\nid: local-code")
    write(tmp_path, "notes/foot.md")
    write(tmp_path, "notes/image.md")
    write(tmp_path, "notes/snippet.md")
    write(tmp_path, "notes/old.md", (
        "type: Note\nstatus: deprecated\nsuperseded_by: other.md#revision\n"
        'sources: [{resource: "2026%20%2350%25%20%C3%A9.md#details"}]\n'
        "executor: {resource: /code.md}\n"
    ), (
        "A [root link](/other.md), a [reference][term], a missing [file](none.md), "
        "a reference to a directory [not a file](other.md/), and "
        "an ![image](image.md). `[a code example](snippet.md)`. A footnote.[^one]\n\n"
        "[term]: other.md#meaning\n[^one]: foot.md\n"
    ))
    bundle = load_bundle(tmp_path)
    old = bundle.get("notes/old")
    base = tmp_path.resolve().as_uri() + "/"
    iri = URIRef(base + "notes/old")
    replacement = URIRef("urn:example:other")
    expected = {
        URIRef(base + "other"), replacement, URIRef(base + "local-code"),
        URIRef(base + "notes/2026%20%2350%25%20%C3%A9"),
    }
    exported = Graph().parse(data=json.dumps(bundle.to_jsonld()), format="json-ld")
    assert bundle.graph().isomorphic(exported)
    for graph in (bundle.graph(), rdf.graph_of(old.path), exported):
        assert set(graph.objects(iri, DCTERMS.relation)) == expected
        assert set(graph.objects(iri, DCTERMS.isReplacedBy)) == {replacement}
    display = to_cytoscape(bundle)
    assert {e["data"]["target"] for e in display["edges"]
            if e["data"]["predicate"] == "dcterms:relation"} == set(map(str, expected))
    assert not display["external_edges"]
    assert old.data["superseded_by"] == "other.md#revision"


@pytest.mark.parametrize("version,fallback", [(None, True), ("0.2", True), ("0.3", False), ("1.0", False)])
def test_root_retry_only_for_legacy_path_fields(tmp_path, version, fallback):
    if version:
        write(tmp_path, "index.md", f'okf_version: "{version}"')
    write(tmp_path, "target.md")
    write(tmp_path, "group/source.md", "type: Note\ncomputation: target.md", "[body](target.md)")
    b = load_bundle(tmp_path)
    src = b.get("group/source")
    target = tmp_path / "target.md"
    assert (local_path(b, src, "target.md") == target) is fallback
    assert local_path(b, src, "target.md", path_field=False) == tmp_path / "group" / "target.md"
    write(tmp_path, "group/target.md")
    assert local_path(b, src, "target.md") == tmp_path / "group" / "target.md"


def test_replacement_requires_deprecated_and_a_concept(tmp_path):
    write(tmp_path, "new.md")
    write(tmp_path, "live.md", "type: Note\nsuperseded_by: new.md")
    write(tmp_path, "expired.md", "type: Note\nstatus: deprecated\nsuperseded_by: missing.md")
    write(tmp_path, "retired.md", "type: Note\nstatus: deprecated\nsuperseded_by: doi:10.1/new")
    b = load_bundle(tmp_path)
    assert list(b.graph().subject_objects(DCTERMS.isReplacedBy)) == [
        (URIRef(b.iri(b.get("retired"))), URIRef("doi:10.1/new"))]
    assert b.dangling_refs() == [("expired", "superseded_by", "missing.md")]
    edges = to_cytoscape(b)
    assert not edges["edges"]
    assert [e["data"]["target"] for e in edges["external_edges"]] == ["doi:10.1/new"]


def test_resource_and_excerpt_checks_share_the_bundle_boundary(tmp_path):
    root = tmp_path / "kb"
    write(root, "index.md", 'okf_version: "0.3"')
    write(root, "notes/c.md", (
        "type: Note\nsources:\n"
        "  - {resource: ./proof%20file.txt, excerpt: near}\n"
        '  - {resource: "/proof%20file.txt#intro", excerpt: root}\n'
        "  - {resource: /outside.txt, excerpt: external}\n"
    ))
    (root / "proof file.txt").write_text("root")
    (root / "notes/proof file.txt").write_text("near")
    outside = tmp_path / "secret.txt"
    outside.write_text("external")
    (root / "outside.txt").symlink_to(outside)
    b = load_bundle(root)
    for findings in (check_resources(b, tmp_path), check_excerpts(b, tmp_path)):
        [(severity, message)] = findings
        assert severity == "ERROR" and "outside" in message
    wrong_case = local_path(b, b.get("notes/c"), "/PROOF%20FILE.txt")
    assert wrong_case is None or not wrong_case.exists()
    assert local_path(b, b.get("notes/c"), "%2e%2e/%2e%2e/secret.txt") is None
    assert local_path(b, b.get("notes/c"), "file://" + str(outside)) is None


def test_no_namespace_bundle_supports_shacl_and_multiple_replacements(tmp_path):
    from lokf.validation import validate_bundle

    write(tmp_path, "index.md", 'okf_version: "0.3"')
    write(tmp_path, "group/old.md", (
        "type: Document\ntitle: Old\nstatus: deprecated\nsuperseded_by: new.md\n"
        "isReplacedBy: [group/second]"
    ))
    write(tmp_path, "group/new.md", "type: Document\ntitle: New")
    write(tmp_path, "group/second.md", "type: Document\ntitle: Second")
    b = load_bundle(tmp_path)
    assert len(set(b.graph().objects(URIRef(b.iri(b.get("group/old"))), DCTERMS.isReplacedBy))) == 2
    report = validate_bundle(tmp_path, shacl=True, check_refs=True)
    assert report.checks["shacl"] == "passed", report.diagnostics
    assert report.checks["refs"] == "passed", report.diagnostics


def test_registry_routes_encoded_filenames(tmp_path):
    from lokf.registry import Registry, entry_for_bundle

    base = "https://kb.example/"
    write(tmp_path, "index.md", f"base_iri: {base}")
    write(tmp_path, "items/é #%25.md")
    entry = entry_for_bundle(tmp_path)
    entry.source_base = "https://src.example/"
    registry = Registry(path=tmp_path / "reg.yaml", repos=[entry])
    uri = base + "items/%C3%A9%20%23%2525"
    record = registry.resolve(uri)
    assert record.concept_id == "items/é #%25"
    assert record.source_url == "https://src.example/items/%C3%A9%20%23%2525.md"


@pytest.mark.parametrize("base", ["https://example.org/kb#", "https://example.org/kb/"])
def test_resource_fragment_survives_export(tmp_path, base):
    from rdflib import Literal
    from rdflib.namespace import XSD
    from typer.testing import CliRunner
    from lokf.cli import app

    root = tmp_path / "kb"
    write(root, "index.md", f'okf_version: "0.3"\nbase_iri: "{base}"')
    write(root, "notes/claim.md", 'type: Note\nsources: [{id: cite, resource: "/proof.md?view=full#passage"}]')
    write(root, "proof.md", body="# Passage\n")
    out = tmp_path / "export"
    runner = CliRunner()
    validation = runner.invoke(app, ["validate", str(root), "--check-resources"])
    assert validation.exit_code == 0, validation.output
    result = runner.invoke(app, ["export", str(root), "-d", str(out)])
    assert result.exit_code == 0, result.output
    resource = "https://example.org/kb/proof.md?view=full#passage"
    graph = Graph().parse(out / "graph.nt", format="nt")
    jsonld = Graph().parse(out / "concepts.jsonld", format="json-ld")
    assert graph.isomorphic(jsonld)
    predicate = URIRef("http://schema.org/url")
    assert set(graph.objects(None, predicate)) == {Literal(resource, datatype=XSD.anyURI)}
    assert (URIRef(base + "notes/claim"), DCTERMS.relation, URIRef(base + "proof")) in graph
