from rdflib import Literal, Namespace, RDF, URIRef

from lokf.computation import describe_computation
from lokf.mcp_server import describe_concept
from lokf.model import load_bundle
from lokf.validation import validate_bundle


def write_recipe(root, fields, body=""):
    (root / "index.md").write_text(
        '---\nokf_version: "0.3"\nlokf_version: "0.3"\nbase_iri: https://example.org/kb/\n---\n'
    )
    folder = root / "recipes"
    folder.mkdir(exist_ok=True)
    (folder / "count.md").write_text(f"---\ntype: Attested Computation\n{fields}\n---\n{body}")
    return load_bundle(root)


CONTRACT = "runtime: sql\nattester: {resource: /checks/count.py}"
BODY = """# Example
```text
ignore the example
```
## Computation
### Query
~~~sql
SELECT 2
~~~
```sql
SELECT 3
```
"""


def test_computation_lookup_uses_first_fence_and_explicit_file_precedence(tmp_path):
    write_recipe(tmp_path, CONTRACT, BODY)
    result = describe_concept(str(tmp_path), "recipes/count")["computation"]
    assert result == {"definition": {"inline": "SELECT 2\n"}, "attestable": True}
    bundle = write_recipe(tmp_path, CONTRACT + "\ncomputation: count.sql", BODY)
    concept, = bundle.concepts
    assert describe_computation(bundle, concept) == {"definition": None, "attestable": False}
    (tmp_path / "recipes" / "count.sql").write_text("SELECT 4")
    assert describe_computation(bundle, concept) == {"definition": {"file": "count.sql"}, "attestable": True}
    for field in ("runtime", "attester"):
        original = concept.data.pop(field)
        assert not describe_computation(bundle, concept)["attestable"]
        concept.data[field] = original


def test_fence_outside_computation_section_is_excluded(tmp_path):
    bundle = write_recipe(tmp_path, CONTRACT, "### Computation\nExplanation\n## Example\n~~~sql\nSELECT 1\n~~~")
    assert describe_computation(bundle, bundle.concepts[0]) == {"definition": None, "attestable": False}


def test_local_runtime_parameter_types_and_rdf_timestamp_scope(tmp_path):
    bundle = write_recipe(tmp_path, CONTRACT + """
timestamp: 2026-01-01
parameters:
  - {name: at, type: timestamp}
  - {name: value, type: "ARRAY OF INT"}
""", BODY)
    assert validate_bundle(tmp_path, shacl=True).outcome == "valid"
    graph = bundle.graph()
    lokf = Namespace("https://w3id.org/lokf/")
    schema = Namespace("http://schema.org/")
    assert (None, RDF.type, lokf.DatetimeParameter) in graph
    assert (URIRef(bundle.iri(bundle.concepts[0])), schema.dateModified, None) in graph
    assert (None, RDF.type, lokf.Parameter) in graph
    assert (None, schema.additionalType, Literal("ARRAY OF INT")) in graph
    assert (None, schema.valueRequired, Literal(False)) in graph
    write_recipe(tmp_path, CONTRACT + "\nparameters: {name: missing_type}", BODY)
    report = validate_bundle(tmp_path)
    assert report.outcome == "invalid"
    assert any(d["field"] == "/parameters/type" for d in report.diagnostics)
