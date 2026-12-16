"""Validate the real projection, and reject deliberately corrupted RDF."""
from pathlib import Path

import pytest
import yaml
from rdflib import BNode, Graph, Literal, URIRef
from rdflib.namespace import RDF, XSD
from typer.testing import CliRunner

from lokf.cli import app
from lokf.model import load_bundle
from lokf.shacl import build_shapes, validate_graph

ROOT = Path(__file__).resolve().parents[1]
BASE = 'https://example.org/kb/'
LOKF = 'https://w3id.org/lokf/'
SCHEMA = 'http://schema.org/'


@pytest.fixture(scope='module')
def shapes():
    return Graph().parse(ROOT / 'lokf.shacl.ttl')


def make_bundle(tmp_path, **docs):
    (tmp_path / 'index.md').write_text('---\nbase_iri: ' + BASE + '\ntitle: KB\n---\n')
    for name, data in docs.items():
        (tmp_path / (name + '.md')).write_text('---\n' + yaml.safe_dump(data) + '---\nBody\n')
    return load_bundle(tmp_path)


def test_reference_bundle_passes_shacl_cli():
    result = CliRunner().invoke(app, ['validate', str(ROOT / 'examples/acme-knowledge'), '--shacl'])
    assert result.exit_code == 0, result.output
    assert 'RDF conforms' in result.output


def test_packaged_shapes_only_for_unmodified_default(tmp_path, monkeypatch):
    from unittest.mock import patch
    from lokf.validation import validate_bundle

    monkeypatch.chdir(tmp_path)
    schema = tmp_path / 'lokf.yaml'
    schema.write_bytes((ROOT / 'lokf.yaml').read_bytes())
    make_bundle(tmp_path, service={'type': 'Service', 'title': 'Service', 'dependsOn': ['term']},
                term={'type': 'GlossaryTerm', 'title': 'Term'})
    with patch('lokf.shacl.build_shapes', wraps=build_shapes) as generate:
        assert validate_bundle(tmp_path, shacl=True).checks['shacl'] == 'passed'
        assert generate.call_count == 0

        assert validate_bundle(tmp_path, shacl=True, schema=schema).checks['shacl'] == 'passed'
        assert generate.call_count == 1

        edited = yaml.safe_load(schema.read_bytes())
        edited['slots']['dependsOn']['range'] = 'Person'
        schema.write_text(yaml.safe_dump(edited, sort_keys=False))
        report = validate_bundle(tmp_path, shacl=True)
        assert report.checks['shacl'] == 'failed'
        assert report.diagnostics[0]['code'] == 'shacl.Class'


def test_people_organizations_external_targets_and_helpers(tmp_path, shapes):
    b = make_bundle(tmp_path,
        service={'type': 'Service', 'title': 'Service', 'dependsOn': ['person', 'org'],
                 'source': ['https://external.example/source'], 'status': 'stable', 'genre': 'reference',
                 'generated': {'by': 'process:x', 'at': '2026-01-01T00:00:00Z'},
                 'revised': {'by': 'human:x', 'at': '2026-02-01T00:00:00Z', 'revision': 'abc1234'},
                 'verified': [{'by': 'human:x', 'at': '2026-02-01T00:00:00Z'}],
                 'refuted': [{'by': 'human:y', 'at': '2026-03-01T00:00:00Z', 'reason': 'wrong table'}],
                 'sources': [{'resource': 'all queries in X', 'author': 'team:x'}],
                 'citations': [{'title': 'A citation', 'url': 'https://external.example/citation'}],
                 'relations': [{'predicate': 'references', 'target': 'person'}]},
        person={'type': 'Person', 'title': 'Person', 'name': 'Pat'},
        org={'type': 'Organization', 'title': 'Org', 'name': 'Example'},
    )
    graph = b.graph()
    before = set(graph)
    conforms, _, report = validate_graph(graph, shapes, b.base_iri, b.by_iri())
    assert conforms, report
    assert set(graph) == before


@pytest.mark.parametrize('bad_target', ['wrong_class', 'literal', 'missing', 'explicit_wrong_class'])
def test_relation_range_and_kind_are_enforced(tmp_path, shapes, bad_target):
    b = make_bundle(tmp_path, service={'type': 'Service', 'title': 'Service'})
    graph = b.graph()
    target = URIRef(BASE + 'bad')
    local = list(b.by_iri())
    if bad_target == 'literal':
        target = Literal('not-an-iri')
    elif bad_target == 'explicit_wrong_class':
        target = URIRef('https://other.example/explicit-local')
        local.append(str(target))
    if bad_target in ('wrong_class', 'explicit_wrong_class'):
        graph.add((target, RDF.type, URIRef(SCHEMA + 'PropertyValue')))
    graph.add((URIRef(BASE + 'service'), URIRef('http://purl.org/dc/terms/requires'), target))
    conforms, _, _ = validate_graph(graph, shapes, BASE, local)
    assert not conforms


def test_nested_value_validation_is_not_skipped(tmp_path, shapes):
    b = make_bundle(tmp_path, service={'type': 'Service', 'title': 'Service', 'generated': {'by': 'process:x'}})
    graph = b.graph()
    by = URIRef('http://www.w3.org/ns/prov#wasAssociatedWith')
    event = next(graph.subjects(by, None))
    graph.set((event, by, Literal(42, datatype=XSD.integer)))
    conforms, _, report = validate_graph(graph, shapes, BASE, b.by_iri())
    assert not conforms and 'wasAssociatedWith' in report


def test_domain_shapes_follow_slot_ranges(tmp_path):
    schema = ROOT / 'tests/fixtures/domain-vocabulary/reranges-a-slot.yaml'
    b = make_bundle(tmp_path, rule={'type': 'Regulation', 'title': 'Rule', 'governedBy': ['person']},
                    person={'type': 'Person', 'title': 'Person', 'name': 'Pat'})
    graph = b.graph(schema=schema)
    shapes = build_shapes(schema)
    conforms, _, report = validate_graph(graph, shapes, BASE, b.by_iri())
    assert conforms, report
    person = URIRef(BASE + 'person')
    graph.remove((person, RDF.type, None))
    graph.add((person, RDF.type, URIRef(SCHEMA + 'PropertyValue')))
    assert not validate_graph(graph, shapes, BASE, b.by_iri())[0]


def test_missing_optional_extra_has_install_hint(tmp_path, monkeypatch):
    import sys
    make_bundle(tmp_path)
    monkeypatch.setitem(sys.modules, 'pyshacl', None)
    result = CliRunner().invoke(app, ['validate', str(tmp_path), '--shacl'])
    assert result.exit_code == 1
    assert "pip install 'lokf[shacl]'" in result.output


def test_cli_domain_vocabulary_is_used_for_projection_and_shapes():
    result = CliRunner().invoke(app, ['validate', str(ROOT / 'examples/acme-knowledge'),
        '--shacl', '--schema', str(ROOT / 'tests/fixtures/domain-vocabulary/imports-only.yaml')])
    assert result.exit_code == 0, result.output


def test_known_concept_cannot_silently_lose_its_type(tmp_path, shapes):
    b = make_bundle(tmp_path, service={'type': 'Service', 'title': 'Service'})
    graph = b.graph()
    graph.remove((URIRef(BASE + 'service'), RDF.type, None))
    assert not validate_graph(graph, shapes, BASE, b.by_iri())[0]


def test_distribution_checksum_projection_validates_and_rejects_bad_fields(tmp_path, shapes):
    spdx = 'http://spdx.org/rdf/terms#'
    bundle = make_bundle(tmp_path, release={
        'type': 'Dataset', 'title': 'Release', 'distribution': [{
            'access_url': 'https://example.org/release.zip', 'byte_size': 42,
            'checksum': {'algorithm': 'sha256', 'checksum_value': 'e' * 64}}]})
    graph = bundle.graph()
    assert validate_graph(graph, shapes, BASE, bundle.by_iri())[0]
    checksum = next(graph.subjects(RDF.type, URIRef(spdx + 'Checksum')))
    graph.remove((checksum, URIRef(spdx + 'algorithm'), None))
    assert not validate_graph(graph, shapes, BASE, bundle.by_iri())[0]


@pytest.mark.parametrize(('extra', 'conforms'), [
    ({}, True), ({'workarounds': ['Patch']}, True), ({'pair': ['a', 'b']}, True),
    ({'pair': ['a']}, False), ({'products': []}, False)])
def test_an_optional_list_with_a_minimum_may_be_left_out(tmp_path, extra, conforms):
    """A cardinality bounds a list that is written, which may be left out; a
    required list still needs a value."""
    schema = ROOT / 'tests/fixtures/domain-vocabulary/bounds-an-optional-list.yaml'
    b = make_bundle(tmp_path, advisory={'type': 'Advisory', 'title': 'Advisory',
                                        'products': ['Example'], **extra})
    ok, _, report = validate_graph(b.graph(schema=schema), build_shapes(schema), BASE, b.by_iri())
    assert ok is conforms, report


@pytest.mark.parametrize(('code', 'conforms'), [('AB', True), ('ab', False)])
def test_a_pattern_on_an_iri_slot_is_left_to_json_schema(tmp_path, code, conforms):
    """The pattern on an IRI-valued slot names the CURIE, which the graph
    expands, so the shapes drop it; a text slot keeps its pattern."""
    schema = ROOT / 'tests/fixtures/domain-vocabulary/patterns-an-iri-slot.yaml'
    b = make_bundle(tmp_path, message={'type': 'Message', 'title': 'Message',
                                       'member_field': 'field:452', 'code': code})
    ok, _, report = validate_graph(b.graph(schema=schema), build_shapes(schema), BASE, b.by_iri())
    assert ok is conforms, report
