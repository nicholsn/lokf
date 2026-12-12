"""Tests for ``lokf.rdf`` — markdown (concept or bundle) to RDF."""
from __future__ import annotations

import pathlib

import pytest
from rdflib import Graph, URIRef

from lokf import rdf

BUNDLE = pathlib.Path(__file__).resolve().parents[1] / "examples" / "acme-knowledge"
METRIC = BUNDLE / "metrics" / "weekly-active-users.md"
WAU = URIRef("https://acme.example/knowledge/metrics/weekly-active-users")
# A bundle whose `genetics/` section has an `index.md` of its own.
NESTED = pathlib.Path(__file__).resolve().parent / "fixtures" / "nested-index"
NESTED_LRRK2 = NESTED / "genetics" / "lrrk2.md"


@pytest.mark.parametrize("fmt", ["ttl", "nt", "jsonld", "xml"])
def test_serialize_single_concept_is_parseable(fmt):
    """Each format serializes to non-empty text that rdflib can re-parse."""
    text = rdf.serialize(METRIC, fmt=fmt)
    assert isinstance(text, str)
    assert text.strip()
    g = Graph()
    g.parse(data=text, format=rdf._rdflib_format(fmt))
    assert len(g) > 0


def test_graph_of_single_file_has_wau_subject_and_relations():
    """The single metric file yields the WAU subject with prov + dcterms links."""
    g = rdf.graph_of(METRIC)
    preds = {str(p) for s, p, o in g if s == WAU}
    assert str(WAU) in {str(s) for s, _, _ in g}
    assert "http://www.w3.org/ns/prov#wasDerivedFrom" in preds
    assert "http://purl.org/dc/terms/requires" in preds


def test_graph_of_bundle_dir_triple_count():
    """The whole acme bundle projects to exactly 171 triples."""
    g = rdf.graph_of(BUNDLE)
    assert len(g) == 171


def test_unknown_type_projects_as_concept_and_keeps_its_spelling(tmp_path):
    """SPEC §8.2: a `type` naming no LOKF class is read as `lokf:Concept`.

    Before, `Skill` minted an undeclared `lokf:Skill` and OKF's spaced
    `BigQuery Table` expanded to an invalid IRI the JSON-LD parser dropped,
    leaving the node with no rdf:type at all. The producer's string now
    survives as `schema:additionalType`, so nothing is lost either way.
    """
    from rdflib import Literal, RDF

    (tmp_path / "index.md").write_text("---\nokf_version: \"0.2\"\n---\n# KB\n", encoding="utf-8")
    (tmp_path / "orders.md").write_text(
        "---\ntype: BigQuery Table\ntitle: Orders\n---\n# Orders\n", encoding="utf-8"
    )
    (tmp_path / "skill.md").write_text(
        "---\ntype: Skill\ntitle: Run\n---\n# Run\n", encoding="utf-8"
    )
    (tmp_path / "wau.md").write_text(
        "---\ntype: Metric\ntitle: WAU\n---\n# WAU\n", encoding="utf-8"
    )
    g = rdf.graph_of(tmp_path)
    concept = URIRef("https://w3id.org/lokf/Concept")
    additional = URIRef("http://schema.org/additionalType")
    typed_concept = {s for s in g.subjects(RDF.type, concept)}
    assert len(typed_concept) == 2
    assert {str(o) for o in g.objects(None, additional)} == {"BigQuery Table", "Skill"}
    # A declared type is untouched: no fallback, no additionalType.
    (metric,) = g.subjects(RDF.type, URIRef("https://w3id.org/lokf/Metric"))
    assert (metric, additional, None) not in g
    assert (metric, RDF.type, concept) not in g
    assert Literal("Metric") not in set(g.objects(None, additional))


def test_revision_projects_as_a_literal_on_the_event(tmp_path):
    """`verified[].revision` lands on the lokf:Verification node as a plain
    literal under lokf:revision - an opaque version token, never an IRI."""
    from rdflib import Literal

    p = tmp_path / "thing.md"
    p.write_text(
        "---\ntype: Metric\nid: https://x.example/thing\n"
        "verified: { by: human:ada, at: 2026-09-17T09:00:00Z, revision: 3f9c2a1 }\n"
        "---\n# T\n",
        encoding="utf-8",
    )
    g = rdf.graph_of(p)
    (event,) = g.objects(URIRef("https://x.example/thing"), URIRef("https://w3id.org/lokf/verified"))
    assert (event, URIRef("https://w3id.org/lokf/revision"), Literal("3f9c2a1")) in g


def test_revised_projects_as_an_activity_beside_generated(tmp_path):
    """`revised` hangs off the concept under lokf:revised as its own activity
    node, with the actor and time as `generated` carries them, and
    `generated` keeps its own node."""
    from rdflib import Literal

    p = tmp_path / "thing.md"
    p.write_text(
        "---\ntype: Metric\nid: https://x.example/thing\n"
        "generated: { by: process:librarian, at: 2026-09-01T09:00:00Z }\n"
        "revised: { by: human:ada, at: 2026-10-01T09:00:00Z, revision: 3f9c2a1 }\n"
        "---\n# T\n",
        encoding="utf-8",
    )
    g = rdf.graph_of(p)
    thing = URIRef("https://x.example/thing")
    (edit,) = g.objects(thing, URIRef("https://w3id.org/lokf/revised"))
    (production,) = g.objects(thing, URIRef("http://www.w3.org/ns/prov#wasGeneratedBy"))
    assert edit != production
    assert (edit, URIRef("http://www.w3.org/ns/prov#wasAssociatedWith"), Literal("human:ada")) in g
    assert (edit, URIRef("https://w3id.org/lokf/revision"), Literal("3f9c2a1")) in g
    assert (production, URIRef("http://www.w3.org/ns/prov#wasAssociatedWith"), Literal("process:librarian")) in g


def test_refuted_projects_as_activities_with_their_reason(tmp_path):
    """`refuted[]` lands under lokf:refuted, one node per event, each with
    its actor, time and `lokf:reason`, and never under lokf:verified."""
    from rdflib import Literal

    p = tmp_path / "thing.md"
    p.write_text(
        "---\ntype: Metric\nid: https://x.example/thing\n"
        "verified: { by: human:bob, at: 2026-09-01T09:00:00Z }\n"
        "refuted:\n  - { by: human:ada, at: 2026-10-01T09:00:00Z, reason: counts the wrong table }\n"
        "---\n# T\n",
        encoding="utf-8",
    )
    g = rdf.graph_of(p)
    thing = URIRef("https://x.example/thing")
    (no,) = g.objects(thing, URIRef("https://w3id.org/lokf/refuted"))
    (yes,) = g.objects(thing, URIRef("https://w3id.org/lokf/verified"))
    assert no != yes
    assert (no, URIRef("http://www.w3.org/ns/prov#wasAssociatedWith"), Literal("human:ada")) in g
    assert (no, URIRef("https://w3id.org/lokf/reason"), Literal("counts the wrong table")) in g
    assert (yes, URIRef("https://w3id.org/lokf/reason"), None) not in g


def test_bare_date_under_a_datetime_slot_projects_as_midnight_utc(tmp_path):
    """`stale_after: 2026-12-31` is read as that day at 00:00:00Z and typed
    xsd:dateTime, the same as OKF's own `2026-12-31T00:00:00Z` spelling."""
    from rdflib import Literal, XSD

    p = tmp_path / "thing.md"
    p.write_text(
        "---\ntype: Metric\nid: https://x.example/thing\nstale_after: 2026-12-31\n---\n# T\n",
        encoding="utf-8",
    )
    g = rdf.graph_of(p)
    (value,) = g.objects(URIRef("https://x.example/thing"), URIRef("http://schema.org/expires"))
    assert value.datatype == XSD.dateTime
    assert value == Literal("2026-12-31T00:00:00+00:00", datatype=XSD.dateTime)


def test_unknown_format_raises_value_error():
    """An unrecognized format is rejected by serialize()."""
    with pytest.raises(ValueError):
        rdf.serialize(METRIC, fmt="bogus")


def test_standalone_file_keeps_explicit_id(tmp_path):
    """A concept file outside any bundle keeps its explicit ``id`` as subject."""
    p = tmp_path / "thing.md"
    p.write_text(
        "---\n"
        "type: Metric\n"
        "id: https://x.example/thing\n"
        "title: A Thing\n"
        "---\n\n# Body\n",
        encoding="utf-8",
    )
    g = rdf.graph_of(p)
    subjects = {str(s) for s, _, _ in g}
    assert "https://x.example/thing" in subjects
    # Nothing should be minted under a file:// IRI when an id is given.
    assert not any(s.startswith("file://") for s in subjects)


def test_standalone_file_without_id_gets_file_iri(tmp_path):
    """A standalone concept with no ``id`` falls back to a file:// IRI subject."""
    p = tmp_path / "noid.md"
    p.write_text(
        "---\ntype: Metric\ntitle: No Id\n---\n\n# Body\n",
        encoding="utf-8",
    )
    g = rdf.graph_of(p)
    subjects = {str(s) for s, _, _ in g}
    assert p.resolve().as_uri() in subjects


def test_single_file_under_a_section_index_gets_the_bundles_iris():
    """OKF reserves `index.md` at any depth, so a section may have an index
    page of its own. Converting one file below it must root at the `index.md`
    that declares the bundle: the section's has no `base_iri`, and rooting
    there minted `file://` IRIs for the concept and its relative
    `sources[].id`. The file gives the triples the whole bundle gives it."""
    single = set(rdf.serialize(NESTED_LRRK2, "nt").splitlines())
    whole = set(rdf.serialize(NESTED, "nt").splitlines())
    assert single and single <= whole
    text = "\n".join(single)
    assert "<https://kb.example/knowledge/genetics/lrrk2>" in text
    assert "<https://kb.example/knowledge/genetics/lrrk2#smith-2020>" in text
    assert "file://" not in text


def test_single_file_finds_a_bundle_root_above_the_working_directory(monkeypatch):
    """Run from inside a section, the bundle root is above the working
    directory, where the parents of a relative path never reach."""
    monkeypatch.chdir(NESTED_LRRK2.parent)
    text = rdf.serialize(NESTED_LRRK2.name, "nt")
    assert "<https://kb.example/knowledge/genetics/lrrk2>" in text
    assert "file://" not in text


def test_bundle_root_is_the_index_md_that_declares_the_bundle(tmp_path):
    """The nearest `index.md` declaring the bundle (`base_iri`,
    `lokf_version`, ...) is the root, so a nested bundle with its own keeps
    its files; with no declaration anywhere, the outermost `index.md` is."""
    def write(rel: str, text: str = "---\ntype: Explanation\ntitle: C\n---\n") -> pathlib.Path:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    write("a/index.md", "---\nbase_iri: https://ex.org/a/\n---\n")
    write("a/s/index.md", "# A section\n")
    assert rdf._bundle_root(write("a/s/c.md")) == tmp_path / "a"
    write("a/sub/index.md", '---\nlokf_version: "0.2"\nbase_iri: https://ex.org/sub/\n---\n')
    assert rdf._bundle_root(write("a/sub/c.md")) == tmp_path / "a" / "sub"
    write("b/index.md", "# B\n")
    write("b/s/index.md", "# A section\n")
    assert rdf._bundle_root(write("b/s/c.md")) == tmp_path / "b"


@pytest.mark.parametrize("single_file", [False, True])
def test_who_a_concept_is_written_for_projects_under_schema_org(tmp_path, single_file):
    """`typicalAgeRange` is a schema.org literal, and `audience` a node with
    schema.org's age properties as typed integers."""
    from rdflib import Literal
    from rdflib.namespace import RDF, XSD

    (tmp_path / "index.md").write_text(
        "---\nbase_iri: https://ex.org/kb/\n---\n# KB\n", encoding="utf-8"
    )
    (tmp_path / "pen.md").write_text(
        "---\ntype: GlossaryTerm\ntitle: The pen\ntypicalAgeRange: 13-18\n"
        "audience:\n  audienceType: students\n  suggestedMinAge: 13\n---\n# The pen\n",
        encoding="utf-8",
    )
    g = rdf.graph_of(tmp_path / "pen.md" if single_file else tmp_path)
    sdo = "http://schema.org/"
    pen = URIRef("https://ex.org/kb/pen")
    assert (pen, URIRef(sdo + "typicalAgeRange"), Literal("13-18")) in g
    audience = g.value(pen, URIRef(sdo + "audience"))
    assert audience is not None
    assert (audience, RDF.type, URIRef(sdo + "PeopleAudience")) in g
    assert (audience, URIRef(sdo + "suggestedMinAge"), Literal(13, datatype=XSD.integer)) in g
    assert (audience, URIRef(sdo + "audienceType"), Literal("students")) in g


def test_audience_projection_preserves_explicit_types_and_custom_properties():
    from rdflib.namespace import RDF

    doc = {
        "id": "https://ex.org/term", "type": "GlossaryTerm",
        "audience": {"type": "https://ex.org/SpecialAudience", "audienceType": "students"},
    }
    g = rdf.docs_to_graph([doc])
    audience = g.value(URIRef(doc["id"]), URIRef("http://schema.org/audience"))
    assert set(g.objects(audience, RDF.type)) == {URIRef("https://ex.org/SpecialAudience")}

    from lokf.schema import load_context

    context = {**load_context(), "audience": {"@id": "https://ex.org/otherAudience"}}
    doc["audience"] = {"audienceType": "students"}
    g = rdf.docs_to_graph([doc], context=context)
    audience = g.value(URIRef(doc["id"]), URIRef("https://ex.org/otherAudience"))
    assert audience is not None
    assert not list(g.objects(audience, RDF.type))


def test_replacement_multiple_successors_and_reference_checks(tmp_path):
    from lokf.model import load_bundle
    (tmp_path / "index.md").write_text("---\nbase_iri: https://example.org/\ntitle: KB\n---\n")
    (tmp_path / "old.md").write_text("---\ntype: Service\ntitle: Old\nstatus: deprecated\nisReplacedBy: [new, split]\n---\n")
    (tmp_path / "new.md").write_text("---\ntype: Service\ntitle: New\n---\n")
    graph = rdf.graph_of(tmp_path)
    predicate = URIRef("http://purl.org/dc/terms/isReplacedBy")
    assert set(graph.objects(URIRef("https://example.org/old"), predicate)) == {
        URIRef("https://example.org/new"), URIRef("https://example.org/split")}
    assert load_bundle(tmp_path).dangling_refs() == [("old", "isReplacedBy", "split")]


def test_exclusions_project_apart_from_sources(tmp_path):
    """A material left out is lokf:excludes with its reason, never schema:isBasedOn."""
    from rdflib import Literal

    (tmp_path / "index.md").write_text(
        "---\nbase_iri: https://ex.org/kb/\n---\n# KB\n", encoding="utf-8"
    )
    (tmp_path / "map.md").write_text(
        "---\ntype: Playbook\ntitle: Source map\nsources:\n  - resource: docs/a.md\n"
        "exclusions:\n  - resource: tests\n    reason: behavioural tests\n    by: human:jsmith\n"
        "---\n# Map\n",
        encoding="utf-8",
    )
    g = rdf.graph_of(tmp_path)
    lokf, sdo = "https://w3id.org/lokf/", "http://schema.org/"
    concept = URIRef("https://ex.org/kb/map")
    excluded = g.value(concept, URIRef(lokf + "excludes"))
    assert (excluded, URIRef(lokf + "reason"), Literal("behavioural tests")) in g
    assert (excluded, URIRef("http://www.w3.org/ns/prov#wasAssociatedWith"), Literal("human:jsmith")) in g
    based_on = {str(g.value(o, URIRef(sdo + "url"))) for o in g.objects(concept, URIRef(sdo + "isBasedOn"))}
    assert based_on == {"https://ex.org/kb/docs/a.md"}


def test_distribution_checksum_projects_as_dcat_3(tmp_path):
    """A distribution's checksum is an spdx:Checksum node and its size dcat:byteSize."""
    from rdflib import Literal
    from rdflib.namespace import RDF, XSD

    (tmp_path / "index.md").write_text(
        "---\nbase_iri: https://ex.org/kb/\n---\n# KB\n", encoding="utf-8"
    )
    digest = "e6a8030d" * 8
    (tmp_path / "release.md").write_text(
        "---\ntype: Dataset\ntitle: Release\ndistribution:\n"
        "  - access_url: https://ex.org/r/v1.zip\n    byte_size: 12345\n"
        f"    checksum:\n      algorithm: sha256\n      checksum_value: {digest}\n"
        "---\n# Release\n",
        encoding="utf-8",
    )
    g = rdf.graph_of(tmp_path)
    dcat, spdx = "http://www.w3.org/ns/dcat#", "http://spdx.org/rdf/terms#"
    dist = g.value(URIRef("https://ex.org/kb/release"), URIRef(dcat + "distribution"))
    assert (dist, URIRef(dcat + "byteSize"), Literal("12345", datatype=XSD.nonNegativeInteger)) in g
    checksum = g.value(dist, URIRef(spdx + "checksum"))
    assert (checksum, RDF.type, URIRef(spdx + "Checksum")) in g
    assert (checksum, URIRef(spdx + "algorithm"), URIRef(spdx + "checksumAlgorithm_sha256")) in g
    assert (checksum, URIRef(spdx + "checksumValue"), Literal(digest, datatype=XSD.hexBinary)) in g


def test_algorithm_names_are_iris_only_under_algorithm(tmp_path):
    """The SPDX names are scoped to `algorithm`: elsewhere `sha256` is a word."""
    from rdflib import Literal

    (tmp_path / "index.md").write_text("---\nbase_iri: https://ex.org/kb/\n---\n", encoding="utf-8")
    (tmp_path / "w.md").write_text("---\ntype: GlossaryTerm\ntitle: sha256\n---\n", encoding="utf-8")
    g = rdf.graph_of(tmp_path)
    assert (URIRef("https://ex.org/kb/w"), URIRef("http://schema.org/name"), Literal("sha256")) in g

def test_serialize_is_byte_stable_with_blank_nodes():
    """Blank nodes are labelled from content, so the same input gives the same bytes."""
    bundle = pathlib.Path(__file__).resolve().parents[1] / "examples" / "acme-knowledge"
    for fmt in ("nt", "ttl", "n3", "trig", "jsonld"):
        assert rdf.serialize(bundle, fmt) == rdf.serialize(bundle, fmt), fmt


def test_construct_answers_are_byte_stable():
    from lokf.store import GraphStore

    bundle = pathlib.Path(__file__).resolve().parents[1] / "examples" / "acme-knowledge"
    q = "CONSTRUCT WHERE { ?s ?p ?o }"
    assert GraphStore.from_bundle(bundle).construct(q, "nt") == GraphStore.from_bundle(bundle).construct(q, "nt")


def test_relabel_keeps_nodes_apart_that_differ_only_in_term_kind():
    """A plain "1", a typed 1 and the IRI <1> hash apart, so each blank node
    keeps one label whatever ids rdflib minted for it."""
    import json as _json

    from rdflib import Graph

    doc = {
        "@context": {"ex": "http://ex/", "xsd": "http://www.w3.org/2001/XMLSchema#"},
        "@id": "http://ex/s",
        "ex:q": [{"ex:p": "1"}, {"ex:p": {"@value": "1", "@type": "xsd:integer"}},
                 {"ex:p": {"@id": "http://ex/1"}},
                 # parents that differ only through such children
                 {"ex:r": {"ex:p": "2"}}, {"ex:r": {"ex:p": {"@value": "2", "@type": "xsd:integer"}}}],
    }
    outs = {
        "\n".join(sorted(rdf.relabel_bnodes(Graph().parse(data=_json.dumps(doc), format="json-ld"))
                         .serialize(format="nt").splitlines()))
        for _ in range(12)
    }
    assert len(outs) == 1


def test_relabel_preserves_plain_and_explicit_xsd_string_literals():
    """Round-tripping through Oxigraph must not fold RDFLib literal forms."""
    from rdflib import BNode, Graph, Literal, URIRef
    from rdflib.compare import isomorphic
    from rdflib.namespace import XSD

    subject = URIRef("urn:subject")
    predicate = URIRef("urn:predicate")
    sentinel_datatype = URIRef("urn:lokf:internal:literal")
    graph = Graph()
    graph.add((subject, predicate, Literal("same")))
    graph.add((subject, predicate, Literal("same", datatype=XSD.string)))
    # A user datatype matching the first internal candidate must remain intact.
    graph.add((subject, predicate, Literal("same", datatype=sentinel_datatype)))
    graph.add((BNode("source"), predicate, Literal("anchor")))
    graph.add((URIRef("urn:upper"), predicate, Literal("same", lang="EN")))
    graph.add((URIRef("urn:lower"), predicate, Literal("same", lang="en")))

    canonical = rdf.relabel_bnodes(graph)
    assert len(canonical) == len(graph)
    assert isomorphic(graph, canonical)
    for _, _, literal in graph.triples((subject, predicate, None)):
        assert (subject, predicate, literal) in canonical
    assert next(canonical.objects(URIRef("urn:upper"), predicate)).language == "EN"
    assert next(canonical.objects(URIRef("urn:lower"), predicate)).language == "en"

    renamed = Graph()
    for s, p, o in graph:
        renamed.add((BNode("other") if isinstance(s, BNode) else s, p, o))
    assert sorted(canonical.serialize(format="nt").splitlines()) == sorted(
        rdf.relabel_bnodes(renamed).serialize(format="nt").splitlines()
    )


def test_relabel_preserves_relative_iris_and_datatypes():
    """RDFLib graphs can contain IRIs rejected by Oxigraph's NamedNode."""
    from rdflib import BNode, Graph, Literal, URIRef
    from rdflib.compare import isomorphic

    relative = URIRef("relative")
    predicate = URIRef("relative-predicate")
    datatype = URIRef("relative-datatype")
    collision = URIRef("urn:lokf:internal:invalid-iri:0")
    graph = Graph()
    graph.add((relative, predicate, BNode("source")))
    graph.add((collision, predicate, relative))
    graph.add((relative, collision, Literal("value", datatype=datatype)))

    canonical = rdf.relabel_bnodes(graph)
    assert len(canonical) == len(graph)
    assert isomorphic(graph, canonical)
    assert (collision, predicate, relative) in canonical
    assert (relative, collision, Literal("value", datatype=datatype)) in canonical


def test_turtle_uses_the_schemas_prefixes():
    """schema.org terms print as `schema:`, not rdflib's fallback `schema1:`."""
    bundle = pathlib.Path(__file__).resolve().parents[1] / "examples" / "acme-knowledge"
    ttl = rdf.serialize(bundle, "ttl")
    assert "@prefix schema: <http://schema.org/> ." in ttl
    assert "schema1:" not in ttl


def test_nt_keeps_a_literal_with_unicode_line_breaks_whole(tmp_path):
    """U+2028, U+0085 and form feed sit raw inside an N-Triples literal; sorting
    the lines must not split the statement there."""
    from rdflib import Graph

    (tmp_path / "index.md").write_text("---\nbase_iri: https://ex.org/kb/\n---\n", encoding="utf-8")
    (tmp_path / "odd.md").write_text(
        '---\ntype: Concept\ntitle: Odd\ndescription: "one\\u2028two\\u0085three\\ffour"\n---\nbody\n',
        encoding="utf-8",
    )
    assert len(Graph().parse(data=rdf.serialize(tmp_path, "nt"), format="nt")) > 0


def test_canonical_labels_for_long_paths_and_symmetric_cycles():
    from rdflib import BNode, Graph, Literal, URIRef
    from rdflib.compare import isomorphic

    for cycle in (False, True):
        outputs = set()
        for run in range(3):
            graph = Graph()
            nodes = [BNode() for _ in range(40 if not cycle else 8)]
            edges = list(zip(nodes, nodes[1:]))
            if cycle:
                edges.append((nodes[-1], nodes[0]))
            if run % 2:
                edges.reverse()
            for source, target in edges:
                graph.add((source, URIRef("urn:next"), target))
            if not cycle:
                graph.add((nodes[0], URIRef("urn:value"), Literal("unchanged")))
            canonical = rdf.relabel_bnodes(graph)
            assert len(canonical) == len(graph)
            assert isomorphic(graph, canonical)
            outputs.add(rdf.serialize_graph(graph, "nt"))
        assert len(outputs) == 1


@pytest.mark.parametrize('index_text', ['---\nbase_iri: [broken\n---\n', '---\nbase_iri: https://inner.example/\n'])
def test_malformed_inner_index_does_not_inherit_outer_namespace(tmp_path, index_text):
    (tmp_path / 'index.md').write_text('---\nbase_iri: https://outer.example/\n---\n')
    inner = tmp_path / 'inner'
    inner.mkdir()
    (inner / 'index.md').write_text(index_text)
    concept = inner / 'concept.md'
    concept.write_text('---\ntype: Explanation\ntitle: Concept\n---\n')
    for source in (concept, inner):
        with pytest.raises(ValueError, match='inner/index.md: frontmatter'):
            rdf.graph_of(source)


def test_source_node_iri_is_local_to_the_concept_unless_absolute():
    """SPEC §5.4: a relative source id is a fragment of its concept's IRI; an
    absolute IRI or a CURIE names a node that concepts share."""
    from lokf.rdf import source_node_iri

    base, concept = "https://kb.example/k/", "https://kb.example/k/services/api"
    assert source_node_iri(concept, "changelog", base) == concept + "#changelog"
    assert source_node_iri("services/api", "changelog", base) == concept + "#changelog"
    assert source_node_iri(concept, "https://doi.org/10.1/x", base) == "https://doi.org/10.1/x"
    assert source_node_iri(concept, "ex:paper", base) == "ex:paper"
    assert source_node_iri(concept, "schema:Article", base) == "http://schema.org/Article"
    assert source_node_iri(concept, "adms_status:Completed", base) == "http://purl.org/adms/status/Completed"
    assert source_node_iri("https://kb.example/k#api", "log", base) == "https://kb.example/k#api//log"
    assert source_node_iri("prov:Entity", "log", base) == "http://www.w3.org/ns/prov#Entity//log"
    assert source_node_iri(concept, "a b#c", base) == concept + "#a%20b%23c"
    assert source_node_iri(concept, "100%", base) == concept + "#100%25"
    assert source_node_iri(concept, "b/fig", base) == concept + "#b%2Ffig"
    assert source_node_iri(None, "changelog", base) == base + "changelog"
    assert source_node_iri("services/api", "changelog") == "services/api#changelog"


def test_source_nodes_under_a_hash_base_name_no_concept_or_other_source():
    """Under a base ending in `#`, a label follows `//`, which a Concept ID
    derived from a path never holds and an encoded label never contains."""
    from lokf.rdf import source_node_iri

    base = "https://kb.example/k#"
    a, ab = base + "a", base + "a/b"
    nodes = {
        source_node_iri(a, "evidence", base), source_node_iri(a, "b/fig", base),
        source_node_iri(ab, "fig", base), base + "a/evidence", base + "a/b/fig",
    }
    assert len(nodes) == 5
    assert source_node_iri(a, "b/fig", base) == base + "a//b%2Ffig"
    report = "https://kb.example/k/report"
    assert source_node_iri(report, "part//evidence") == report + "#part%2F%2Fevidence"
    assert source_node_iri(report + "#part", "evidence") == report + "#part//evidence"
    assert source_node_iri(report, "part%2F%2Fevidence") == report + "#part%252F%252Fevidence"


def test_with_source_nodes_leaves_a_blank_or_absolute_id_alone():
    from lokf.rdf import with_source_nodes

    concept = "https://kb.example/k/services/api"
    docs = [{"id": concept, "sources": [{"id": "changelog", "resource": "r"}, {"id": "  ", "resource": "r"},
                                        {"id": "ex:paper", "resource": "r"}, {"resource": "r"},
                                        {"id": "adms_status:Completed", "resource": "r"}]}]
    out = with_source_nodes(docs, "https://kb.example/k/")
    assert [s.get("id") for s in out[0]["sources"]] == [
        concept + "#changelog", "  ", "ex:paper", None, "adms_status:Completed"]
    assert docs[0]["sources"][0]["id"] == "changelog"  # the input is not changed
    kept = with_source_nodes(docs, "https://kb.example/k/", authored="footnote")[0]["sources"]
    assert kept[0] == {"id": concept + "#changelog", "resource": "r", "footnote": "changelog"}
    assert all("footnote" not in entry for entry in kept[1:])
