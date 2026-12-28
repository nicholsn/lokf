"""`lokf adapt`: a published LinkML schema becomes a LOKF domain vocabulary.

The fixture schema-with-root.yaml is shaped like biolink-model: a root of
its own with an identifier, an rdf:type slot and a designator, lowercase names
with spaces, names LOKF also defines, and a sibling import. The unit tests take
each move on its own; the end-to-end tests import the copy from a domain
vocabulary and run the bundle through `lokf validate` and `lokf convert`. The
biolink test itself runs only after `just biolink` has fetched the model.
"""
import os
import pathlib
import stat

import pytest
import yaml
from typer.testing import CliRunner

from lokf import adapt as A
from lokf.cli import app
from lokf.schema import load_schema

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "domain-vocabulary"
SCHEMA = FIXTURES / "schema-with-root.yaml"
LOKF = ROOT / "lokf.yaml"
runner = CliRunner()


def _folded() -> dict:
    schema, _ = A.fold_imports(SCHEMA)
    return schema


# --- the moves, one at a time ------------------------------------------------

def test_fold_imports_inlines_the_sibling_and_imports_lokf():
    schema, folded = A.fold_imports(SCHEMA)
    assert folded == ["schema-with-root-attributes"]
    assert "has attribute" in schema["slots"]
    assert schema["imports"] == ["linkml:types", "lokf"]


def test_fold_imports_lets_each_schema_win_over_its_own_imports(tmp_path):
    """Root over its import, and that import over what it imports itself:
    the deepest definition must not come out on top."""
    (tmp_path / "deep.yaml").write_text("name: deep\nslots:\n  x: {description: deep}\n  y: {description: deep}\n", encoding="utf-8")
    (tmp_path / "mid.yaml").write_text("name: mid\nimports: [deep]\nslots:\n  x: {description: mid}\n", encoding="utf-8")
    (tmp_path / "top.yaml").write_text("name: top\nimports: [linkml:types, mid]\nslots:\n  y: {description: top}\n", encoding="utf-8")
    schema, folded = A.fold_imports(tmp_path / "top.yaml")
    assert folded == ["deep", "mid"]
    assert schema["slots"]["x"]["description"] == "mid"
    assert schema["slots"]["y"]["description"] == "top"


def test_fold_imports_pins_iris_from_a_differently_prefixed_import(tmp_path):
    (tmp_path / "other.yaml").write_text(
        "name: other\ndefault_prefix: other\nprefixes: {other: https://ex.org/other/}\nslots:\n  z: {}\nclasses:\n  thing: {}\n",
        encoding="utf-8",
    )
    (tmp_path / "top.yaml").write_text(
        "name: top\ndefault_prefix: top\nprefixes: {top: https://ex.org/top/}\nimports: [other]\n", encoding="utf-8"
    )
    schema, _ = A.fold_imports(tmp_path / "top.yaml")
    assert schema["slots"]["z"]["slot_uri"] == "other:z"
    assert schema["classes"]["thing"]["class_uri"] == "other:Thing"
    assert schema["prefixes"] == {"other": "https://ex.org/other/", "top": "https://ex.org/top/"}


def test_shared_names_compares_as_linkml_normalises():
    shared = A.shared_names(_folded(), load_schema(LOKF))
    assert shared["classes"] == ["dataset"]  # LOKF's Dataset
    assert set(shared["slots"]) == {"id", "type", "name", "description", "license"}
    assert shared["types"] == ["unit"]  # LOKF's *slot* unit: one namespace
    lokf_like = {"classes": {"NamedThing": {}}, "slots": {"in_taxon": {}}}
    assert A.shared_names(_folded(), lokf_like) == {"classes": ["named thing"], "slots": ["in taxon"]}
    # across sections only names as written clash: LOKF's own Source class and source slot coexist
    assert A.shared_names({"classes": {"Symbol": {}}, "slots": {"Gene": {}}}, {"slots": {"symbol": {}}, "classes": {"gene": {}}}) == {}
    assert A.shared_names({"types": {"unit": {}}}, {"slots": {"unit": {}}}) == {"types": ["unit"]}


def test_drop_twins_removes_the_identifier_and_rdf_type_and_detaches_their_children():
    schema = _folded()
    dropped, detached = A.drop_twins(schema)
    assert dropped == {"id": "id", "type": "type"}
    assert detached == ["category"]
    assert "id" not in schema["slots"] and "type" not in schema["slots"]
    assert "is_a" not in schema["slots"]["category"]
    # name and description stay: their IRIs differ from LOKF's
    assert "name" in schema["slots"] and "description" in schema["slots"]
    # the class still lists id and type, now LOKF's
    assert schema["classes"]["entity"]["slots"][:2] == ["id", "type"]


def test_drop_twins_points_a_differently_named_identifier_at_lokfs_id():
    schema = {
        "classes": {"thing": {"slots": ["identifier", "label"]}},
        "slots": {"identifier": {"identifier": True}, "label": {}},
    }
    dropped, _ = A.drop_twins(schema)
    assert dropped == {"identifier": "id"}
    assert schema["classes"]["thing"]["slots"] == ["id", "label"]


def test_drop_twins_replaces_an_identifier_attribute_with_lokfs_id():
    schema = {"classes": {"thing": {"attributes": {"uid": {"identifier": True}, "n": {}}}}, "slots": {}}
    dropped, _ = A.drop_twins(schema)
    assert dropped == {"uid": "id"}
    assert schema["classes"]["thing"] == {"attributes": {"n": {}}, "slots": ["id"]}


def test_rename_shared_refuses_a_name_the_schema_already_has():
    schema = {"default_prefix": "v", "prefixes": {"v": "https://ex.org/v/"}, "slots": {"license": {}, "v_license": {}}}
    with pytest.raises(ValueError, match="v_license"):
        A.rename_shared(schema, {"slots": ["license"]}, "v")


def test_demote_designators_leaves_category_an_ordinary_slot():
    schema = _folded()
    A.drop_twins(schema)
    assert A.demote_designators(schema) == ["category"]
    assert "designates_type" not in schema["slots"]["category"]
    assert "is_class_field" not in schema["slots"]["category"]
    assert schema["slots"]["category"]["range"] == "uriorcurie"


def test_rename_shared_keeps_iris_and_follows_every_reference():
    schema = _folded()
    A.drop_twins(schema)
    renamed = A.rename_shared(schema, A.shared_names(schema, load_schema(LOKF)), "vocab")
    assert renamed == {
        "dataset": "VocabDataset", "unit": "vocab_unit", "name": "vocab_name",
        "description": "vocab_description", "license": "vocab_license",
    }
    assert schema["types"]["vocab_unit"] == {"typeof": "string", "aliases": ["unit"]}  # no uri pinned on a type
    assert schema["slots"]["symbol"]["range"] == "vocab_unit"
    slots, classes = schema["slots"], schema["classes"]
    assert slots["vocab_license"]["slot_uri"] == "vocab:license"  # pinned, was implicit
    assert slots["vocab_name"]["slot_uri"] == "rdfs:label"  # explicit, kept
    assert slots["vocab_license"]["aliases"] == ["license"]
    assert classes["VocabDataset"]["class_uri"] == "vocab:Dataset"
    assert classes["named thing"]["slots"] == ["vocab_license"]
    assert "vocab_license" in classes["named thing"]["slot_usage"]
    assert slots["described in"]["any_of"][0] == {"range": "VocabDataset"}
    assert classes["entity"]["slots"] == ["id", "type", "vocab_name", "vocab_description", "category", "has attribute"]


def test_find_roots_picks_the_rootless_class_with_an_identifier():
    schema = _folded()
    A.drop_twins(schema)
    assert A.find_roots(schema) == ["entity"]  # not the mixin, not edge


def test_find_roots_sees_an_identifier_a_mixin_supplies():
    schema = {"classes": {"identified": {"mixin": True, "slots": ["id"]}, "thing": {"mixins": ["identified"]}, "edge": {}}}
    assert A.find_roots(schema) == ["thing"]


def test_canonical_names_camelcase_classes_underscore_slots_and_follow_references():
    schema = _folded()
    collided, mapping = A.canonical_names(schema, "v")
    assert collided == {}
    assert mapping == {
        "entity": "Entity", "named thing": "NamedThing", "gene": "Gene",
        "organism taxon": "OrganismTaxon", "dataset": "Dataset", "taggable": "Taggable",
        "edge": "Edge", "in taxon": "in_taxon", "described in": "described_in",
        "has attribute": "has_attribute",
    }
    assert schema["classes"]["Gene"]["is_a"] == "NamedThing"
    assert schema["classes"]["Gene"]["slots"] == ["symbol", "in_taxon", "described_in"]
    assert schema["slots"]["in_taxon"]["range"] == "OrganismTaxon"
    assert schema["slots"]["subject"]["range"] == "Entity"


@pytest.mark.parametrize(
    "section, names, kept, old, renamed, uri_key, uri",
    [
        # The canonical spelling keeps its name; the other is renamed with the prefix, IRI pinned.
        ("classes", ["knowledge graph", "KnowledgeGraph"], "KnowledgeGraph", "knowledge graph", "VKnowledgeGraph", "class_uri", "v:KnowledgeGraph"),
        ("slots", ["in taxon", "in_taxon"], "in_taxon", "in taxon", "v_in_taxon", "slot_uri", "v:in_taxon"),
        # Neither canonical: the first keeps its name, canonicalised; the second is renamed.
        ("classes", ["sample record", "sample_record"], "SampleRecord", "sample_record", "VSampleRecord", "class_uri", "v:SampleRecord"),
    ],
)
def test_canonical_names_renames_all_but_one_of_the_names_with_one_form(section, names, kept, old, renamed, uri_key, uri):
    schema = {"default_prefix": "v", "prefixes": {"v": "https://v.example/"}, section: {n: {} for n in names}}
    collided, mapping = A.canonical_names(schema, "v")
    assert collided == {old: renamed}
    assert set(schema[section]) == {kept, renamed}
    assert schema[section][renamed] == {uri_key: uri, "aliases": [old]}
    assert old not in mapping  # renamed once, as a collision, not again as canonical


def test_adapt_is_deterministic_and_reports_every_move():
    one, report = A.adapt(SCHEMA)
    two, _ = A.adapt(SCHEMA)
    assert A.dump(one) == A.dump(two)
    assert report.roots == ["Entity"]
    assert report.dropped == {"id": "id", "type": "type"}
    assert report.demoted == ["category"]
    assert report.detached == ["category"]
    assert report.tree_roots == ["Edge"]
    assert report.folded_into == {}  # name is rdfs:label, which only LOKF's relation_label carries
    assert "tree_root" not in one["classes"]["Edge"]
    assert one["classes"]["Entity"]["is_a"] == "Concept"
    assert one["name"] == "schema-with-root_lokf"
    assert one["id"] == "https://ex.org/schema/vocab-lokf"
    assert one["notes"][-1].startswith("Adapted for LOKF by `lokf adapt`.")
    text = A.dump(one, A.header(report))
    assert text.startswith("# Generated by `lokf adapt` from schema-with-root.yaml (schema_with_root 1.2.3)")


def test_adapt_honours_root_and_reports_an_unknown_one():
    schema, report = A.adapt(SCHEMA, roots=["edge"])
    assert report.roots == ["Edge"]
    assert schema["classes"]["Edge"]["is_a"] == "Concept"
    assert "is_a" not in schema["classes"]["Entity"]
    _, report = A.adapt(SCHEMA, roots=["nonesuch"])
    assert report.problems == ["--root names no class: Nonesuch"]


def test_a_root_with_a_parent_is_refused_and_its_ancestor_named(tmp_path):
    source = _folds_schema(tmp_path, (
        "id: https://ex.org/l\nname: l\ndefault_prefix: l\nimports: [linkml:types]\n"
        "prefixes: {l: https://ex.org/l/, linkml: https://w3id.org/linkml/}\n"
        "classes: {Dataset: {slots: [isbn]}, Book: {is_a: Dataset}, Novel: {is_a: Book, slots: [pages]}}\n"
        "slots: {isbn: {}, pages: {}}\n"
    ))
    schema, report = A.adapt(source, roots=["Novel"])
    # Dataset is LOKF's name too, and is reported as the source has it.
    assert report.problems == ["--root Novel: Novel is a kind of Dataset, and would lose what it inherits; pass --root Dataset"]
    assert "re-rooted on Concept:    none" in report.lines()  # with no hint to pass --root: it was passed
    assert schema["classes"]["Novel"]["is_a"] == "Book"
    schema, report = A.adapt(source, roots=["Dataset", "Novel"])  # under a root already
    assert report.problems == []
    assert report.roots == ["LDataset"]
    assert schema["classes"]["Novel"]["is_a"] == "Book"


def test_a_class_and_a_slot_of_one_name_are_both_reported_and_the_class_can_be_a_root(tmp_path):
    source = _folds_schema(tmp_path, (
        "id: https://ex.org/b\nname: b\ndefault_prefix: b\nimports: [linkml:types]\n"
        "prefixes: {b: https://ex.org/b/, linkml: https://w3id.org/linkml/}\n"
        "classes: {Role: {slots: [Role]}, Other: {slots: [Role]}}\nslots: {Role: {}}\n"
    ))
    schema, report = A.adapt(source, roots=["Role"])
    assert report.problems == []
    assert report.renamed == {"Role (class)": "BRole", "Role": "b_Role"}
    assert report.roots == ["BRole"]
    assert schema["classes"]["BRole"]["is_a"] == "Concept"


def test_a_slot_that_every_class_makes_its_identifier_is_dropped_as_one(tmp_path):
    text = (
        "id: https://ex.org/r\nname: r\ndefault_prefix: r\nimports: [linkml:types]\n"
        "prefixes: {r: https://ex.org/r/, linkml: https://w3id.org/linkml/}\n"
        "classes:\n  setting: {slots: [handle, value], slot_usage: {handle: {identifier: true, required: true}}}\n"
        "  other: {slots: [value]}\n"
        "slots: {handle: {}, value: {}}\n"
    )
    schema, report = A.adapt(_folds_schema(tmp_path, text))
    assert report.dropped == {"handle": "id"}
    assert report.roots == ["Setting"]
    assert schema["classes"]["Setting"]["slots"] == ["id", "value"]
    assert schema["classes"]["Setting"]["slot_usage"] == {"id": {"required": True}}


def test_a_slot_that_one_class_makes_its_identifier_is_dropped_on_that_class(tmp_path):
    """The other classes keep it as the plain slot it is for them."""
    source = _folds_schema(tmp_path, (
        "id: https://ex.org/r\nname: r\ndefault_prefix: r\nimports: [linkml:types]\n"
        "prefixes: {r: https://ex.org/r/, linkml: https://w3id.org/linkml/}\n"
        "classes:\n  setting: {slots: [handle, value], slot_usage: {handle: {identifier: true, required: true}}}\n"
        "  toggle: {is_a: setting, slot_usage: {handle: {pattern: on|off}}}\n"
        "  link: {slots: [handle]}\n"
        "slots: {handle: {}, value: {}}\n"
    ))
    schema, report = A.adapt(source)
    assert report.problems == []
    assert report.dropped == {"setting.handle": "id"}
    assert report.roots == ["Setting"]
    classes = schema["classes"]
    assert classes["Setting"]["slots"] == ["id", "value"]
    assert classes["Setting"]["slot_usage"] == {"id": {"required": True}}
    assert classes["Toggle"]["slot_usage"] == {"id": {}}  # a pattern would reshape LOKF's id
    assert classes["Link"]["slots"] == ["handle"]
    assert "handle" in schema["slots"]
    view = _view_beside_lokf(tmp_path, source)
    assert view.get_identifier_slot("Toggle").name == "id"
    assert view.get_identifier_slot("Link") is None
    # A class that has an identifier keeps the second one, for LinkML to refuse.
    text = source.read_text(encoding="utf-8").replace("slots: [handle, value]", "slots: [code, handle]")
    schema, report = A.adapt(_folds_schema(tmp_path, text.replace("handle: {}, value: {}", "handle: {}, code: {identifier: true}")))
    assert report.dropped == {"code": "id"}
    assert schema["classes"]["Setting"]["slot_usage"]["handle"]["identifier"] is True


def test_adapt_takes_a_renamed_root_by_its_own_name(tmp_path):
    source = _folds_schema(tmp_path, SCHEMA.read_text(encoding="utf-8").replace("  dataset:\n    is_a: named thing\n", "  dataset:\n"))
    (tmp_path / "schema-with-root-attributes.yaml").write_text(
        (FIXTURES / "schema-with-root-attributes.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    schema, report = A.adapt(source, roots=["dataset"])
    assert report.problems == []
    assert report.roots == ["VocabDataset"]
    assert schema["classes"]["VocabDataset"]["is_a"] == "Concept"


# --- folds: a slot that means what one of LOKF's means -------------------------

_FOLDS = (
    "id: https://ex.org/f\nname: f\ndefault_prefix: f\nimports: [linkml:types]\n"
    "prefixes: {f: https://ex.org/f/, sdo: http://schema.org/, linkml: https://w3id.org/linkml/}\n"
    "classes:\n"
    "  thing: {slots: [uid, label, summary, title, size], slot_usage: {label: {pattern: '^[A-Z]'}}}\n"
    "  other: {slots: [uid, label]}\n"
    "slots:\n"
    "  uid: {identifier: true}\n"
    "  label: {slot_uri: sdo:name, required: true, pattern: '^[a-z]'}\n"
    "  summary: {exact_mappings: [sdo:description]}\n"
    "  title: {slot_uri: dcterms:title}\n"
    "  size: {}\n"
    "  short label: {is_a: label}\n"
)
_LABEL = "label: {slot_uri: sdo:name, required: true, pattern: '^[a-z]'}"


def _folds_schema(tmp_path, text=_FOLDS) -> pathlib.Path:
    source = tmp_path / "f.yaml"
    source.write_text(text, encoding="utf-8")
    return source


def _view_beside_lokf(tmp_path, source, **kw):
    """SchemaView over the copy of *source*, written beside the pinned lokf.yaml."""
    from linkml_runtime.utils.schemaview import SchemaView

    (tmp_path / "lokf.yaml").write_text(LOKF.read_text(encoding="utf-8"), encoding="utf-8")
    schema, report = A.adapt(source, name="copy", **kw)
    assert report.problems == []
    out = tmp_path / "copy.yaml"
    out.write_text(A.dump(schema, A.header(report)), encoding="utf-8")
    assert A.verify(out, LOKF) == []
    return SchemaView(str(out))


def test_a_slot_with_the_iri_of_lokfs_title_folds_into_it_not_into_lokfs_name(tmp_path):
    """schema:name is LOKF's title and its name; only title is a concept's."""
    schema, report = A.adapt(_folds_schema(tmp_path))
    assert report.problems == []
    assert report.folded_into == {"label": "title", "summary": "description"}
    assert "label" not in schema["slots"] and "summary" not in schema["slots"]
    # the schema's own title is renamed first; the fold's title is LOKF's
    assert report.renamed == {"title": "f_title"}
    assert schema["classes"]["Thing"]["slots"] == ["id", "title", "description", "f_title", "size"]
    assert schema["slots"]["short_label"]["is_a"] == "title"


def test_a_fold_carries_the_slots_constraints_and_the_classs_own_win(tmp_path):
    schema, _ = A.adapt(_folds_schema(tmp_path))
    # what the slot required of its values, under what the class already said
    assert schema["classes"]["Thing"]["slot_usage"] == {"title": {"required": True, "pattern": "^[A-Z]"}}
    assert schema["classes"]["Other"]["slot_usage"] == {"title": {"required": True, "pattern": "^[a-z]"}}
    view = _view_beside_lokf(tmp_path, _folds_schema(tmp_path))
    thing, other = view.induced_slot("title", "Thing"), view.induced_slot("title", "Other")
    assert (thing.required, thing.pattern) == (True, "^[A-Z]")
    assert (other.required, other.pattern) == (True, "^[a-z]")
    assert not view.induced_slot("title", "Concept").required  # LOKF's slot itself is untouched


def test_a_fold_carries_a_range_that_refines_the_targets():
    """One of the schema's types over string, renamed as shared, is a narrower string."""
    schema, report = A.adapt(SCHEMA, folds={"symbol": "title"})
    assert report.problems == []
    assert schema["classes"]["Gene"]["slot_usage"]["title"] == {"range": "vocab_unit"}


@pytest.mark.parametrize(
    "v, t, refines",
    [
        ("uriorcurie", "string", True), ("date", "string", True), ("label type", "string", True),
        ("integer", "string", False), ("boolean", "string", False), ("string", "uriorcurie", False),
        ("uri", "uriorcurie", True), ("date", "datetime", False), ("Person", "Agent", True),
        ("Organization", "Person", False), ("thing", "Agent", False), ("Agent", "string", False),
        ("DiataxisMode", "string", False), ("nonesuch", "string", False),
    ],
)
def test_a_range_refines_the_targets_when_its_values_are_a_subset(v, t, refines):
    schema = {"classes": {"thing": {}}, "types": {"label type": {"typeof": "string"}}}
    assert A._refines(v, t, schema, load_schema(LOKF)) is refines


@pytest.mark.parametrize(
    "label, target, conflict",
    [
        ("label: {slot_uri: sdo:name, multivalued: true}", "title", "is multivalued and LOKF's title is not"),
        ("label: {slot_uri: sdo:keywords}", "tags", "is not multivalued and LOKF's tags is"),
        ("label: {slot_uri: sdo:name, range: integer}", "title", "has range integer where LOKF's title takes string"),
        (
            "label: {slot_uri: sdo:author, multivalued: true, range: thing}", "author",
            "has range thing (a class) where LOKF's author takes Agent",
        ),
    ],
)
def test_a_fold_whose_shape_differs_is_refused_by_iri_and_by_flag(tmp_path, label, target, conflict):
    source = _folds_schema(tmp_path, _FOLDS.replace(_LABEL, label).replace("slot_usage: {label: {pattern: '^[A-Z]'}}", ""))
    schema, report = A.adapt(source)
    assert report.problems == [f"slot label has the IRI of LOKF's {target} but {conflict}; --keep label leaves it"]
    assert "label" in schema["slots"]  # not folded; the conflict is a fact, so the flag refuses too
    _, report = A.adapt(source, folds={"label": target})
    assert report.problems == [f"--fold label={target}: label {conflict}"]


def test_a_classs_slot_usage_can_make_the_conflict(tmp_path):
    source = _folds_schema(tmp_path, _FOLDS.replace("{pattern: '^[A-Z]'}", "{range: integer}"))
    _, report = A.adapt(source)
    assert report.problems == [
        "slot label has the IRI of LOKF's title but has range integer on class thing "
        "where LOKF's title takes string; --keep label leaves it"
    ]


def test_an_exact_mapping_folds_as_a_slot_uri_does():
    lokf = load_schema(LOKF)
    schema = {"prefixes": {"schema": "http://schema.org/"}, "slots": {"summary": {"exact_mappings": ["schema:description"]}}}
    assert A.find_folds(schema, lokf) == ({"summary": "description"}, [], [])
    # a close mapping is not the same meaning
    schema["slots"]["summary"] = {"close_mappings": ["schema:description"]}
    assert A.find_folds(schema, lokf) == ({}, [], [])


def test_schema_org_over_https_is_the_same_term_and_no_other_iri_is():
    lokf = load_schema(LOKF)
    schema = {"prefixes": {"schema": "https://schema.org/"}, "slots": {"label": {"slot_uri": "schema:name"}}}
    assert A.find_folds(schema, lokf) == ({"label": "title"}, [], [])
    schema = {"slots": {"label": {"slot_uri": "https://schema.org/name"}}}
    assert A.find_folds(schema, lokf) == ({"label": "title"}, [], [])
    # lokf:excludes is https; its http form is another IRI
    schema = {"slots": {"x": {"slot_uri": "http://w3id.org/lokf/excludes", "multivalued": True}}}
    assert A.find_folds(schema, lokf) == ({}, [], [])
    # a second CURIE prefix for one IRI prefix (biolink's dct beside LOKF's dcterms) still resolves
    schema = {"prefixes": {"dct": "http://purl.org/dc/terms/"}, "slots": {"rel": {"slot_uri": "dct:relation", "multivalued": True}}}
    assert A.find_folds(schema, lokf) == ({"rel": "relatedTo"}, [], [])


def test_two_of_concepts_slots_with_one_iri_refuse_the_fold_until_a_flag_chooses():
    lokf = {
        "prefixes": {"s": "https://s.example/"},
        "classes": {"Concept": {"slots": ["title", "headline"]}},
        "slots": {"title": {"slot_uri": "s:name"}, "headline": {"slot_uri": "s:name"}},
    }
    schema = {"slots": {"label": {"slot_uri": "https://s.example/name"}}}
    folds, kept, problems = A.find_folds(schema, lokf)
    assert (folds, kept) == ({}, [])
    assert problems == ["slot label has the IRI of LOKF's headline and title; pass --fold label=<one of them>"]
    assert A.find_folds(schema, lokf, {"label": "title"}) == ({"label": "title"}, [], [])


def test_fold_flag_folds_a_slot_that_declares_no_mapping():
    schema, report = A.adapt(SCHEMA, folds={"name": "title", "description": "description"})
    assert report.problems == []
    assert report.folded_into == {"name": "title", "description": "description"}
    assert {"name", "description"}.isdisjoint(report.renamed)  # folded, so not renamed as shared
    assert "vocab_name" not in schema["slots"] and "description" not in schema["slots"]
    assert schema["classes"]["Entity"]["slots"][:4] == ["id", "type", "title", "description"]
    assert "Adapted for LOKF by `lokf adapt`." in schema["notes"][-1]
    assert "folded into LOKF's: name -> title, description -> description" in schema["notes"][-1]


def test_fold_flag_takes_the_schemas_spelling_or_the_underscored_one():
    _, report = A.adapt(SCHEMA, folds={"has_attribute": "tags"})
    assert report.folded_into == {"has attribute": "tags"}


def test_fold_flag_refuses_a_slot_either_side_lacks():
    _, report = A.adapt(SCHEMA, folds={"nonesuch": "title", "name": "nonesuch"})
    assert report.problems == [
        "--fold nonesuch=title: the source schema has no slot nonesuch",
        "--fold name=nonesuch: lokf.yaml has no slot nonesuch",
    ]


def test_fold_flag_on_a_slot_dropped_as_a_twin_says_so():
    _, report = A.adapt(SCHEMA, folds={"id": "title"}, keep=["type"])
    assert report.problems == [
        "--fold id=title: the source schema's id was dropped as LOKF's id",
        "--keep type: the source schema's type was dropped as LOKF's type",
    ]


def test_a_refusal_names_the_lokf_file_it_was_given(tmp_path):
    other = tmp_path / "other-lokf.yaml"
    other.write_text(LOKF.read_text(encoding="utf-8"), encoding="utf-8")
    _, report = A.adapt(SCHEMA, lokf=other, folds={"name": "nonesuch"})
    assert report.problems == ["--fold name=nonesuch: other-lokf.yaml has no slot nonesuch"]


# --- attributes, and a slot held back ---------------------------------------------

_ATTRS = (
    "id: https://ex.org/w\nname: w\ndefault_prefix: w\nimports: [linkml:types]\n"
    "prefixes: {w: https://ex.org/w/, sdo: http://schema.org/, linkml: https://w3id.org/linkml/}\n"
    "classes:\n"
    "  widget:\n"
    "    attributes:\n"
    "      uid: {identifier: true}\n"
    "      label: {slot_uri: sdo:name, required: true}\n"
    "      size: {range: string}\n"
    "  gadget: {is_a: widget, attributes: {description: {}}}\n"
    "  part: {attributes: {description: {}}}\n"
)


def test_an_attribute_folds_by_iri_as_an_identifier_attribute_is_dropped(tmp_path):
    schema, report = A.adapt(_folds_schema(tmp_path, _ATTRS))
    assert report.problems == []
    assert report.folded_into == {"widget.label": "title"}
    widget = schema["classes"]["Widget"]
    assert widget["attributes"] == {"size": {"range": "string"}}
    assert widget["slots"] == ["id", "title"]
    assert widget["slot_usage"] == {"title": {"required": True}}
    view = _view_beside_lokf(tmp_path, _folds_schema(tmp_path, _ATTRS))
    assert view.induced_slot("title", "Widget").required is True


def test_fold_flag_takes_an_attribute_as_class_dot_attr(tmp_path):
    schema, report = A.adapt(_folds_schema(tmp_path, _ATTRS), folds={"Widget.size": "version"})
    assert report.problems == []
    assert report.folded_into == {"widget.label": "title", "widget.size": "version"}
    widget = schema["classes"]["Widget"]
    assert "attributes" not in widget
    assert widget["slots"] == ["id", "title", "version"]
    assert widget["slot_usage"]["version"] == {"range": "string"}
    _, report = A.adapt(_folds_schema(tmp_path, _ATTRS), folds={"nonesuch.x": "title", "widget.nope": "title"})
    assert report.problems == [
        "--fold nonesuch.x=title: the source schema has no class nonesuch",
        "--fold widget.nope=title: class widget has no attribute nope",
    ]


def test_an_attribute_named_like_a_lokf_slot_is_renamed_as_a_slot_is(tmp_path):
    """Its key is in the one JSON-LD context that LOKF's slot is in, whatever its class."""
    schema, report = A.adapt(_folds_schema(tmp_path, _ATTRS))
    assert report.roots == ["Widget"]
    assert report.renamed == {"description": "w_description"}
    renamed = {"w_description": {"slot_uri": "w:description", "aliases": ["description"]}}
    assert schema["classes"]["Gadget"]["attributes"] == renamed
    assert schema["classes"]["Part"]["attributes"] == renamed  # a value class too
    # One that folds is not renamed, and the other still is.
    schema, report = A.adapt(_folds_schema(tmp_path, _ATTRS), folds={"gadget.description": "description"})
    assert "attributes" not in schema["classes"]["Gadget"]
    assert schema["classes"]["Part"]["attributes"] == renamed


_RENAMED_ATTRS = (
    "id: https://ex.org/d\nname: d\ndefault_prefix: d\nimports: [linkml:types]\n"
    "prefixes: {d: https://ex.org/d/, sdo: http://schema.org/, linkml: https://w3id.org/linkml/}\n"
)


def test_an_attribute_is_renamed_where_it_is_inherited_and_no_slot_of_its_name_is(tmp_path):
    schema, report = A.adapt(_folds_schema(tmp_path, _RENAMED_ATTRS + (
        "classes:\n"
        "  ticket: {slots: [code], attributes: {status: {}}, unique_keys: {main: {unique_key_slots: [status]}}}\n"
        "  bug: {is_a: ticket, slot_usage: {status: {required: true}}}\n"
        "  note: {slots: [code, status]}\n"
        "slots: {code: {identifier: true}, status: {slot_uri: sdo:creativeWorkStatus}}\n"
    )), keep=["status"], roots=["ticket", "note"])
    # The slot has the IRI of LOKF's status and --keep holds it back from the fold, so it is renamed as before.
    assert report.problems == []
    classes = schema["classes"]
    assert list(classes["Ticket"]["attributes"]) == ["d_status"]
    assert classes["Ticket"]["unique_keys"]["main"]["unique_key_slots"] == ["d_status"]
    assert classes["Bug"]["slot_usage"] == {"d_status": {"required": True}}


def test_a_folded_slot_and_an_attribute_of_its_name_part_ways(tmp_path):
    schema, report = A.adapt(_folds_schema(tmp_path, _RENAMED_ATTRS + (
        "classes:\n  ticket: {slots: [code], attributes: {title: {}}}\n  note: {slots: [code, title]}\n"
        "slots: {code: {identifier: true}, title: {slot_uri: sdo:name}}\n"
    )))
    assert report.problems == []
    assert report.folded_into == {"title": "title"}
    assert report.renamed == {"title": "d_title"}
    assert schema["classes"]["Note"]["slots"] == ["id", "title"]  # LOKF's
    assert list(schema["classes"]["Ticket"]["attributes"]) == ["d_title"]


def test_an_attribute_with_the_iri_of_lokfs_slot_keeps_its_name(tmp_path):
    schema, report = A.adapt(_folds_schema(tmp_path, _RENAMED_ATTRS + (
        "classes: {ticket: {slots: [code], attributes: {unit: {slot_uri: sdo:unitText}, name: {name: name}}}}\n"
        "slots: {code: {identifier: true}}\n"
    )))
    assert list(schema["classes"]["Ticket"]["attributes"]) == ["unit", "d_name"]
    assert report.renamed == {"name": "d_name"}
    assert schema["classes"]["Ticket"]["attributes"]["d_name"]["name"] == "d_name"  # LinkML wants the two equal


def test_a_plain_type_slot_and_an_attribute_of_its_name_are_renamed_together(tmp_path):
    schema, report = A.adapt(_folds_schema(tmp_path, _RENAMED_ATTRS + (
        "classes: {thing: {slots: [code, type]}, pair: {attributes: {type: {key: true}}}}\n"
        "slots: {code: {identifier: true}, type: {}}\n"
    )))
    assert report.problems == []
    assert report.renamed == {"type": "d_type"}
    assert schema["classes"]["Thing"]["slots"] == ["id", "d_type"]
    assert list(schema["classes"]["Pair"]["attributes"]) == ["d_type"]


def test_an_alias_that_is_lokfs_name_is_renamed(tmp_path):
    schema, report = A.adapt(_folds_schema(tmp_path, _RENAMED_ATTRS + (
        "classes: {thing: {slots: [code, thing_status], attributes: {size: {alias: version}}}}\n"
        "slots: {code: {identifier: true}, thing_status: {alias: status}}\n"
    )))
    assert report.renamed == {"status": "d_status", "version": "d_version"}
    assert schema["slots"]["thing_status"] == {"alias": "d_status", "aliases": ["status"]}
    assert schema["classes"]["Thing"]["attributes"]["size"]["alias"] == "d_version"


@pytest.mark.parametrize(
    "text",
    [
        "classes: {part: {slots: [code, id]}}\nslots: {code: {identifier: true}, id: {}}\n",
        "classes: {part: {slots: [code], attributes: {id: {}}}}\nslots: {code: {identifier: true}}\n",
    ],
    ids=["slot", "attribute"],
)
def test_a_plain_id_is_renamed_and_the_class_still_lists_lokfs(tmp_path, text):
    schema, report = A.adapt(_folds_schema(tmp_path, _RENAMED_ATTRS + text))
    assert report.problems == []
    assert report.dropped == {"code": "id"}
    assert report.renamed == {"id": "d_id"}
    assert report.roots == ["Part"]
    part = schema["classes"]["Part"]
    assert "id" in part["slots"]
    assert "d_id" in [*part["slots"], *(part.get("attributes") or {})]
    assert (part.get("attributes") or schema["slots"])["d_id"]["slot_uri"] == "d:id"
    # --fold still takes the name the source schema gives it.
    want = "part.id" if "attributes" in text else "id"
    _, report = A.adapt(_folds_schema(tmp_path, _RENAMED_ATTRS + text), folds={want: "version"})
    assert report.problems == []
    assert list(report.folded_into.values()) == ["version"]


def test_a_renamed_definition_that_states_its_name_states_the_new_one(tmp_path):
    """LinkML refuses a definition whose ``name`` differs from its key."""
    source = _folds_schema(tmp_path, _RENAMED_ATTRS + (
        "classes:\n  thing: {slots: [code, status]}\n  Role: {name: Role, slots: [code]}\n"
        "  other: {slots: [code], attributes: {status: {name: status}}}\n"
        "slots: {code: {identifier: true}, status: {name: status}}\n"
    ))
    schema, report = A.adapt(source)
    assert report.renamed == {"Role": "DRole", "status": "d_status"}
    assert schema["classes"]["DRole"]["name"] == "DRole"
    assert schema["slots"]["d_status"]["name"] == "d_status"
    assert schema["classes"]["Other"]["attributes"]["d_status"]["name"] == "d_status"
    _view_beside_lokf(tmp_path, source)


def test_a_class_and_an_attribute_of_one_name_are_both_reported(tmp_path):
    schema, report = A.adapt(_folds_schema(tmp_path, _RENAMED_ATTRS + (
        "classes: {Role: {slots: [code]}, term: {slots: [code], attributes: {Role: {}}}}\n"
        "slots: {code: {identifier: true}}\n"
    )))
    assert report.renamed == {"term.Role": "d_Role", "Role": "DRole"}
    assert "renamed, IRIs kept:      term.Role -> d_Role, Role -> DRole" in report.lines()
    assert "renamed, IRIs unchanged: term.Role -> d_Role, Role -> DRole" in schema["notes"][-1]


def test_an_identifier_attribute_stays_one_beside_a_plain_slot_of_its_name(tmp_path):
    source = _folds_schema(tmp_path, _RENAMED_ATTRS + (
        "classes:\n  part: {attributes: {id: {identifier: true}}}\n"
        "  bolt: {is_a: part, slot_usage: {id: {required: true}}}\n  note: {slots: [id]}\n"
        "slots: {id: {}}\n"
    ))
    schema, report = A.adapt(source)
    assert report.problems == []
    assert report.renamed == {"id": "d_id"}
    assert report.roots == ["Part"]
    classes = schema["classes"]
    assert classes["Part"]["slots"] == ["id"]  # LOKF's
    assert classes["Bolt"]["slot_usage"] == {"id": {"required": True}}
    assert classes["Note"]["slots"] == ["d_id"]
    assert "Concept" in _view_beside_lokf(tmp_path, source).class_ancestors("Bolt")


def test_keep_holds_a_slot_back_from_the_iri_route(tmp_path):
    schema, report = A.adapt(_folds_schema(tmp_path), keep=["label"])
    assert report.problems == []
    assert report.kept == ["label"]
    assert report.folded_into == {"summary": "description"}
    assert schema["slots"]["label"]["slot_uri"] == "sdo:name"
    assert "kept from folding: label" in schema["notes"][-1]
    _, report = A.adapt(_folds_schema(tmp_path, _ATTRS), keep=["Widget.label"])
    assert (report.kept, report.folded_into) == (["widget.label"], {})


def test_keep_refuses_a_name_the_schema_lacks_or_fold_names_too(tmp_path):
    _, report = A.adapt(_folds_schema(tmp_path), keep=["nonesuch", "label"], folds={"label": "title"})
    assert report.problems == [
        "--keep nonesuch: the source schema has no slot nonesuch",
        "--keep label: --fold names label too",
    ]


# --- end to end ------------------------------------------------------------------

def _adapted(tmp_path) -> pathlib.Path:
    """The copy, beside the pinned lokf.yaml its `lokf` import names."""
    (tmp_path / "lokf.yaml").write_text(LOKF.read_text(encoding="utf-8"), encoding="utf-8")
    schema, report = A.adapt(SCHEMA, name="schema_lokf")
    out = tmp_path / "schema_lokf.yaml"
    out.write_text(A.dump(schema, A.header(report)), encoding="utf-8")
    return out


def _domain(tmp_path) -> pathlib.Path:
    """A domain vocabulary that imports lokf and the copy, and declares nothing."""
    domain = tmp_path / "genomics.yaml"
    domain.write_text(
        "id: https://ex.org/schema/genomics\nname: genomics\n"
        "imports: [linkml:types, lokf, schema_lokf]\n"
        "default_prefix: genomics\n"
        "prefixes: {genomics: https://ex.org/schema/genomics/, linkml: https://w3id.org/linkml/}\n",
        encoding="utf-8",
    )
    return domain


def _bundle(tmp_path, taxon_target="taxa/human") -> pathlib.Path:
    kb = tmp_path / "knowledge"
    (kb / "genes").mkdir(parents=True, exist_ok=True)
    (kb / "taxa").mkdir(exist_ok=True)
    (kb / "index.md").write_text("---\nbase_iri: https://ex.org/kb/\ntitle: KB\n---\n", encoding="utf-8")
    (kb / "taxa" / "human.md").write_text(
        "---\ntype: OrganismTaxon\ntitle: Human\ncategory: [vocab:OrganismTaxon]\n---\n\n# Human\n",
        encoding="utf-8",
    )
    (kb / "genes" / "brca1.md").write_text(
        "---\ntype: Gene\ntitle: BRCA1\ncategory: [vocab:Gene]\nvocab_name: BRCA1\n"
        f"symbol: BRCA1\nin_taxon: [{taxon_target}]\nvocab_license: CC0\nweight: 1.5\n---\n\n# BRCA1\n",
        encoding="utf-8",
    )
    return kb


def test_verify_finds_nothing_wrong_with_the_copy(tmp_path):
    out = _adapted(tmp_path)
    assert A.verify(out, LOKF) == []
    assert A.shared_names(yaml.safe_load(out.read_text()), load_schema(LOKF)) == {}


def test_verify_reports_a_name_still_shared_and_a_dangling_reference(tmp_path):
    out = _adapted(tmp_path)
    schema = yaml.safe_load(out.read_text())
    schema["slots"]["license"] = {}
    schema["slots"]["symbol"]["range"] = "Nonesuch"
    out.write_text(yaml.safe_dump(schema, sort_keys=False), encoding="utf-8")
    problems = A.verify(out, LOKF)
    assert any("slots still shared" in p and "license" in p for p in problems)
    assert any("Nonesuch" in p for p in problems)


def _key_problems(tmp_path, text) -> list[str]:
    """What verify() says of a copy written by hand, whatever adapt() would repair."""
    out = tmp_path / "copy.yaml"
    out.write_text(
        "id: https://ex.org/k\nname: k\ndefault_prefix: k\nimports: [linkml:types, lokf]\n"
        "prefixes: {k: https://ex.org/k/, linkml: https://w3id.org/linkml/}\n" + text, encoding="utf-8")
    return A.verify(out, LOKF)


@pytest.mark.parametrize(
    "text, key, iris",
    [
        ("classes: {Release: {is_a: Concept, slots: [level]}, Alert: {is_a: Concept, attributes: {level: {slot_uri: k:alertLevel}}}}\n"
         "slots: {level: {}}\n", "level",
         ["https://ex.org/k/level (level)", "https://ex.org/k/alertLevel (Alert.level)"]),
        ("classes: {Ticket: {is_a: Concept, attributes: {status: {}}}}\n", "status",
         ["https://ex.org/k/status (Ticket.status)"]),
        ("classes: {Ticket: {is_a: Concept, attributes: {Role: {}}}}\n", "Role",
         ["http://schema.org/OrganizationRole (class Role)", "https://ex.org/k/Role (Ticket.Role)"]),
        ("classes: {Thing: {is_a: Concept, slots: [thing_status]}}\nslots: {thing_status: {alias: status}}\n",
         "status", ["https://ex.org/k/thing_status (thing_status)"]),
        ("classes: {Thing: {is_a: Concept, slots: [score]}, Other: {is_a: Thing, slot_usage: {score: {slot_uri: k:otherScore}}}}\n"
         "slots: {score: {}}\n", "score",
         ["https://ex.org/k/score (score)", "https://ex.org/k/otherScore (Other.score)"]),
        ("classes: {Thing: {is_a: Concept, slots: [score, mark]}, Other: {is_a: Thing, slot_usage: {mark: {alias: score}}}}\n"
         "slots: {score: {}, mark: {}}\n", "score",
         ["https://ex.org/k/score (score)", "https://ex.org/k/mark (Other.mark)"]),
    ],
    ids=["a slot and an attribute", "lokf's slot", "lokf's class", "an alias", "an IRI in slot_usage", "an alias in slot_usage"],
)
def test_verify_refuses_a_key_with_two_iris(tmp_path, text, key, iris):
    """A bundle's one JSON-LD context gives a key one IRI for every concept."""
    problems = _key_problems(tmp_path, text)
    assert len(problems) == 1
    assert problems[0].startswith(f"key {key} has 2 IRIs, and a bundle gives a key one: ")
    assert all(iri in problems[0] for iri in iris)


def test_verify_refuses_a_key_that_is_an_identifier_on_one_class_and_plain_on_another(tmp_path):
    text = (
        "classes:\n  Deployment: {is_a: Concept, slots: [handle]}\n"
        "  Setting: {slots: [handle], slot_usage: {handle: {identifier: true}}}\nslots: {handle: {}}\n"
    )
    assert _key_problems(tmp_path, text) == [
        "key handle is an identifier (class Setting, by slot_usage) and a plain slot (class Deployment), "
        "and a bundle reads a key one way"
    ]
    # The identifier of every class that has the slot is one meaning.
    assert _key_problems(tmp_path, text.replace("Deployment: {is_a: Concept, slots: [handle]}", "Deployment: {is_a: Concept}")) == []


def test_verify_accepts_an_attribute_that_repeats_a_slots_iri(tmp_path):
    text = (
        "classes: {A: {is_a: Concept, slots: [level]}, B: {is_a: Concept, attributes: {level: {slot_uri: k:level}}}}\n"
        "slots: {level: {}}\n"
    )
    assert _key_problems(tmp_path, text) == []


def test_the_copy_is_a_domain_vocabulary_and_a_file_that_imports_it_is_another(tmp_path):
    copy, kb = _adapted(tmp_path), _bundle(tmp_path)
    for schema in (copy, _domain(tmp_path)):
        result = runner.invoke(app, ["validate", str(kb), "--schema", str(schema), "--check-refs"])
        assert result.exit_code == 0, result.output
        assert result.output.startswith("OK")


def test_check_refs_covers_the_schemas_relation_slots(tmp_path):
    _adapted(tmp_path)
    domain, kb = _domain(tmp_path), _bundle(tmp_path, taxon_target="taxa/nope")
    result = runner.invoke(app, ["validate", str(kb), "--schema", str(domain), "--check-refs"])
    assert result.exit_code != 0
    assert "`in_taxon` target does not resolve" in result.output


def test_check_refs_reads_a_curie_as_the_iri_it_expands_to(tmp_path):
    """`NCBITaxon:9606` names an external taxon, as the projection reads it;
    a CURIE under the bundle's own prefix is still the bundle's to resolve."""
    _adapted(tmp_path)
    domain = _domain(tmp_path)
    domain.write_text(
        domain.read_text().replace(
            "prefixes: {", "prefixes: {NCBITaxon: http://purl.obolibrary.org/obo/NCBITaxon_, kb: https://ex.org/kb/, "
        ),
        encoding="utf-8",
    )
    kb = _bundle(tmp_path, taxon_target="NCBITaxon:9606")
    result = runner.invoke(app, ["validate", str(kb), "--schema", str(domain), "--check-refs"])
    assert result.exit_code == 0, result.output
    kb = _bundle(tmp_path, taxon_target="kb:taxa/nope")
    result = runner.invoke(app, ["validate", str(kb), "--schema", str(domain), "--check-refs"])
    assert result.exit_code != 0
    assert "kb:taxa/nope" in result.output


def test_the_copy_projects_under_the_schemas_iris(tmp_path):
    _adapted(tmp_path)
    domain, kb = _domain(tmp_path), _bundle(tmp_path)
    result = runner.invoke(app, ["convert", str(kb / "genes" / "brca1.md"), "-f", "nt", "--schema", str(domain)])
    assert result.exit_code == 0, result.output
    nt = result.stdout
    assert "<https://ex.org/schema/vocab/Gene>" in nt  # the class, not lokf:Concept
    assert "additionalType" not in nt
    assert '<http://www.w3.org/2000/01/rdf-schema#label> "BRCA1"' in nt  # vocab_name kept rdfs:label
    assert "<https://ex.org/schema/vocab/in_taxon> <https://ex.org/kb/taxa/human>" in nt  # an IRI
    assert "<https://ex.org/schema/vocab/license>" in nt  # renamed slot, original IRI
    assert "w3id.org/lokf/vocab_license" not in nt


# --- the command ----------------------------------------------------------------

def test_cli_writes_beside_the_input_by_default(tmp_path):
    source = tmp_path / "schema.yaml"
    source.write_text(SCHEMA.read_text(encoding="utf-8"), encoding="utf-8")
    sibling = FIXTURES / "schema-with-root-attributes.yaml"
    (tmp_path / sibling.name).write_text(sibling.read_text(encoding="utf-8"), encoding="utf-8")
    result = runner.invoke(app, ["adapt", str(source)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "schema_lokf.yaml").exists()
    assert "re-rooted on Concept:    Entity" in result.output
    assert "imports: [linkml:types, lokf, schema_lokf]" in result.output


def test_cli_dry_run_writes_nothing_but_still_verifies(tmp_path):
    out = tmp_path / "copy.yaml"
    result = runner.invoke(app, ["adapt", str(SCHEMA), "-o", str(out), "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "renamed, IRIs kept:" in result.output
    assert "verified beside lokf.yaml (dry run, nothing written)" in result.output
    assert not out.exists()


def test_cli_creates_the_output_directory(tmp_path):
    out = tmp_path / "new" / "copy.yaml"
    result = runner.invoke(app, ["adapt", str(SCHEMA), "-o", str(out)])
    assert result.exit_code == 0, result.output
    assert out.exists()


def test_cli_writes_the_default_name_into_an_output_directory(tmp_path):
    result = runner.invoke(app, ["adapt", str(SCHEMA), "-o", str(tmp_path)])
    assert result.exit_code == 0, result.output
    out = tmp_path / f"{SCHEMA.stem}_lokf.yaml"
    assert out.exists()
    assert f"-> {out}" in result.output
    assert runner.invoke(app, ["adapt", str(SCHEMA), "-o", str(tmp_path), "--check"]).exit_code == 0


def test_cli_reads_a_trailing_slash_as_a_new_directory(tmp_path):
    result = runner.invoke(app, ["adapt", str(SCHEMA), "-o", f"{tmp_path / 'new'}/"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "new" / f"{SCHEMA.stem}_lokf.yaml").is_file()


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_cli_gives_the_copy_a_plain_file_mode_and_keeps_the_mode_of_a_replaced_one(tmp_path):
    out = tmp_path / "copy.yaml"
    umask = os.umask(0)
    os.umask(umask)
    assert runner.invoke(app, ["adapt", str(SCHEMA), "-o", str(out)]).exit_code == 0
    assert stat.S_IMODE(out.stat().st_mode) == 0o666 & ~umask
    out.chmod(0o640)
    assert runner.invoke(app, ["adapt", str(SCHEMA), "-o", str(out)]).exit_code == 0
    assert stat.S_IMODE(out.stat().st_mode) == 0o640


def test_cli_refuses_to_overwrite_the_input(tmp_path):
    source = tmp_path / "v.yaml"
    source.write_text(SCHEMA.read_text(encoding="utf-8"), encoding="utf-8")
    result = runner.invoke(app, ["adapt", str(source), "-o", str(source)])
    assert result.exit_code == 2
    assert "is the input" in result.output


def test_cli_reports_a_malformed_schema(tmp_path):
    source = tmp_path / "v.yaml"
    source.write_text("- just\n- a list\n", encoding="utf-8")
    result = runner.invoke(app, ["adapt", str(source), "-o", str(tmp_path / "x.yaml")])
    assert result.exit_code == 1
    assert "not a LinkML schema" in result.output


def test_cli_check_passes_a_fresh_copy_and_fails_a_stale_or_missing_one(tmp_path):
    out = tmp_path / "copy.yaml"
    assert runner.invoke(app, ["adapt", str(SCHEMA), "-o", str(out), "--check"]).exit_code == 1
    assert runner.invoke(app, ["adapt", str(SCHEMA), "-o", str(out)]).exit_code == 0
    assert runner.invoke(app, ["adapt", str(SCHEMA), "-o", str(out), "--check"]).exit_code == 0
    out.write_text(out.read_text() + "\n# edited\n", encoding="utf-8")
    result = runner.invoke(app, ["adapt", str(SCHEMA), "-o", str(out), "--check"])
    assert result.exit_code == 1
    assert "is stale" in result.output


def test_cli_reports_a_fold_and_check_holds_the_copy_to_it(tmp_path):
    out = tmp_path / "copy.yaml"
    fold = ["--fold", "name=title"]
    result = runner.invoke(app, ["adapt", str(SCHEMA), "-o", str(out), *fold])
    assert result.exit_code == 0, result.output
    assert "folded into LOKF's:      name -> title" in result.output
    assert runner.invoke(app, ["adapt", str(SCHEMA), "-o", str(out), "--check", *fold]).exit_code == 0
    result = runner.invoke(app, ["adapt", str(SCHEMA), "-o", str(out), "--check"])
    assert result.exit_code == 1
    assert "is stale" in result.output


def test_cli_keep_is_reported_and_check_holds_the_copy_to_it(tmp_path):
    source, out = _folds_schema(tmp_path), tmp_path / "copy.yaml"
    keep = ["--keep", "label"]
    result = runner.invoke(app, ["adapt", str(source), "-o", str(out), *keep])
    assert result.exit_code == 0, result.output
    assert "kept from folding:       label" in result.output
    assert "folded into LOKF's:      summary -> description" in result.output
    assert runner.invoke(app, ["adapt", str(source), "-o", str(out), "--check", *keep]).exit_code == 0
    result = runner.invoke(app, ["adapt", str(source), "-o", str(out), "--check"])
    assert result.exit_code == 1
    assert "is stale" in result.output
    result = runner.invoke(app, ["adapt", str(source), "-o", str(out), "--keep", "nonesuch"])
    assert result.exit_code == 1
    assert "--keep nonesuch: the source schema has no slot nonesuch" in result.output


def test_cli_folds_one_attribute_and_renames_another(tmp_path):
    source, out = _folds_schema(tmp_path, _ATTRS), tmp_path / "copy.yaml"
    result = runner.invoke(app, ["adapt", str(source), "-o", str(out), "--fold", "Widget.size=version"])
    assert result.exit_code == 0, result.output
    assert "folded into LOKF's:      widget.label -> title, widget.size -> version" in result.output
    assert "renamed, IRIs kept:      description -> w_description" in result.output


def test_cli_refuses_a_fold_it_cannot_make(tmp_path):
    out = tmp_path / "copy.yaml"
    result = runner.invoke(app, ["adapt", str(SCHEMA), "-o", str(out), "--fold", "name=nonesuch"])
    assert result.exit_code == 1
    assert "lokf.yaml has no slot nonesuch" in result.output
    assert not out.exists()
    result = runner.invoke(app, ["adapt", str(SCHEMA), "-o", str(out), "--fold", "name"])
    assert result.exit_code == 2
    assert "SCHEMA_SLOT=LOKF_SLOT" in result.output


def test_cli_exits_one_when_root_names_no_class(tmp_path):
    result = runner.invoke(app, ["adapt", str(SCHEMA), "-o", str(tmp_path / "x.yaml"), "--root", "nonesuch"])
    assert result.exit_code == 1
    assert "--root names no class" in result.output


_BROKEN = (
    "id: https://ex.org/v\nname: v\ndefault_prefix: v\nimports: [linkml:types]\n"
    "prefixes: {v: https://ex.org/v/, linkml: https://w3id.org/linkml/}\n"
    "classes:\n  thing: {slots: [uid, part]}\n"
    "slots:\n  uid: {identifier: true}\n  part: {range: nonesuch}\n"
)


def test_cli_says_when_no_class_of_the_copy_is_a_concept(tmp_path):
    source = _folds_schema(tmp_path, (
        "id: https://ex.org/n\nname: n\ndefault_prefix: n\nimports: [linkml:types]\n"
        "prefixes: {n: https://ex.org/n/, linkml: https://w3id.org/linkml/}\n"
        "classes: {requirement: {slots: [wording]}, clause: {is_a: requirement}, tagged: {mixin: true}}\nslots: {wording: {}}\n"
    ))
    result = runner.invoke(app, ["adapt", str(source)])
    assert result.exit_code == 0  # its slots and classes can still be imported
    assert "No class of the copy is a kind of Concept" in result.output
    assert "Pass --root for each class that should be, out of: Requirement\n" in result.output
    assert "It is a LOKF domain vocabulary" not in result.output
    result = runner.invoke(app, ["adapt", str(source), "--root", "requirement"])
    assert "It is a LOKF domain vocabulary" in result.output


def test_cli_leaves_an_existing_copy_when_the_new_one_fails_to_verify(tmp_path):
    source = tmp_path / "v.yaml"
    source.write_text(_BROKEN, encoding="utf-8")
    out = tmp_path / "out" / "v_lokf.yaml"
    out.parent.mkdir()
    out.write_text("# the copy that worked\n", encoding="utf-8")
    result = runner.invoke(app, ["adapt", str(source), "-o", str(out)])
    assert result.exit_code == 1
    assert "nonesuch is not defined" in result.output
    assert out.read_text(encoding="utf-8") == "# the copy that worked\n"
    assert [p.name for p in out.parent.iterdir()] == ["v_lokf.yaml"]  # no candidate left behind


def test_cli_renames_a_canonical_name_collision_and_reports_it(tmp_path):
    source = tmp_path / "v.yaml"
    source.write_text(_BROKEN.replace("part: {range: nonesuch}", "part: {}\n  has part: {}\n  has_part: {}"), encoding="utf-8")
    out = tmp_path / "v_lokf.yaml"
    result = runner.invoke(app, ["adapt", str(source), "-o", str(out)])
    assert result.exit_code == 0, result.output
    assert "one canonical form:      has part -> v_has_part" in result.output
    copy = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert {"has_part", "v_has_part"} <= set(copy["slots"])
    assert copy["slots"]["v_has_part"]["aliases"] == ["has part"]


# --- biolink-model, when fetched -------------------------------------------------

BIOLINK = ROOT / "examples" / "biolink"


def test_biolink_round_trip(tmp_path):
    upstream = BIOLINK / "upstream" / "biolink_model.yaml"
    if not upstream.exists():
        pytest.skip("run `just biolink` to fetch biolink-model first")
    schema, report = A.adapt(upstream, name="biolink_lokf")
    assert report.roots == ["Entity"]
    assert report.dropped == {"id": "id", "type": "type"}
    assert report.demoted == ["category"]
    assert {"name", "description", "license", "agent", "dataset"} <= set(report.renamed)
    assert report.collided == {"knowledge graph": "BiolinkKnowledgeGraph"}  # biolink 4.4.4 has both spellings
    copy = BIOLINK / "biolink_lokf.yaml"
    copy.write_text(A.dump(schema, A.header(report)), encoding="utf-8")
    assert A.verify(copy, LOKF) == []
    # The copy is the LOKF domain vocabulary: nothing of the bundle's own imports it.
    result = runner.invoke(app, ["validate", str(BIOLINK / "knowledge"), "--schema", str(copy), "--check-refs"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(app, ["convert", str(BIOLINK / "knowledge"), "-f", "nt", "--schema", str(copy)])
    assert result.exit_code == 0, result.output
    assert "<https://w3id.org/biolink/vocab/Gene>" in result.stdout


def test_fold_checks_inherited_range():
    schema = {"slots": {"base": {"range": "integer"},
                        "label": {"is_a": "base", "slot_uri": "http://schema.org/name"}}}
    folds, _, problems = A.find_folds(schema, load_schema(LOKF))
    assert "label" not in folds
    assert any("range integer" in problem for problem in problems)


def test_fold_carries_inherited_value_constraints():
    schema = {"slots": {"base": {"equals_string": "fixed", "pattern": "^f"},
                        "label": {"is_a": "base", "slot_uri": "http://schema.org/name"}},
              "classes": {"Thing": {"slots": ["label"]}}}
    folds, _, problems = A.find_folds(schema, load_schema(LOKF))
    assert problems == []
    A.fold_twins(schema, folds)
    usage = schema["classes"]["Thing"]["slot_usage"]["title"]
    assert usage["equals_string"] == "fixed" and usage["pattern"] == "^f"



def test_two_folds_to_one_target_keep_both_patterns():
    schema = {"slots": {"first": {"pattern": "^a"}, "second": {"pattern": "z$"}},
              "classes": {"Thing": {"slots": ["first", "second"]}}}
    A.fold_twins(schema, {"first": "title", "second": "title"})
    usage = schema["classes"]["Thing"]["slot_usage"]["title"]
    assert usage == {"all_of": [{"pattern": "^a"}, {"pattern": "z$"}]}
    assert schema["classes"]["Thing"]["slots"] == ["title"]


def test_folded_constraints_validate_actual_instances(tmp_path):
    import json
    import jsonschema
    from linkml.generators.jsonschemagen import JsonSchemaGenerator

    schema = {"id": "https://example.org/fold", "name": "fold",
              "imports": ["linkml:types", str(LOKF.with_suffix(''))],
              "prefixes": {"ex": "https://example.org/fold/"}, "default_prefix": "ex",
              "slots": {"first": {"pattern": "^a"}, "second": {"pattern": "z$"}},
              "classes": {"Thing": {"is_a": "Concept", "slots": ["first", "second"]}}}
    A.fold_twins(schema, {"first": "title", "second": "title"})
    path = tmp_path / "fold.yaml"
    path.write_text(A.dump(schema))
    generated = json.loads(JsonSchemaGenerator(str(path), top_class='Thing').serialize())
    validator = jsonschema.validators.validator_for(generated)(generated)
    assert not list(validator.iter_errors({"id": "https://example.org/thing", "type": "Thing", "title": "az"}))
    assert list(validator.iter_errors({"id": "https://example.org/thing", "type": "Thing", "title": "ax"}))
    assert list(validator.iter_errors({"id": "https://example.org/thing", "type": "Thing", "title": "bz"}))



def test_unfolded_child_keeps_removed_parent_constraints():
    schema = {"slots": {"label": {"equals_string": "fixed"},
                        "child": {"is_a": "label"}},
              "classes": {"Thing": {"slots": ["child"]}}}
    A.fold_twins(schema, {"label": "title"})
    assert schema["slots"]["child"]["equals_string"] == "fixed"
    assert schema["slots"]["child"]["is_a"] == "title"


def test_fold_uses_linkml_numeric_refinement_rules():
    schema = {"slots": {"level": {"range": "integer", "minimum_value": 10}},
              "classes": {"Thing": {"slots": ["level"],
                                     "slot_usage": {"level": {"minimum_value": 5}}}}}
    A.fold_twins(schema, {"level": "rating"})
    assert schema["classes"]["Thing"]["slot_usage"]["rating"]["minimum_value"] == 10



def test_folded_attribute_preserves_descendant_usage():
    schema = {"classes": {
        "Base": {"attributes": {"label": {"slot_uri": "http://schema.org/name", "pattern": "^a"}}},
        "Child": {"is_a": "Base", "slot_usage": {"label": {"pattern": "^b"}}},
        "Shadow": {"is_a": "Base", "attributes": {"label": {"range": "integer"}}}}}
    folds, _, problems = A.find_folds(schema, load_schema(LOKF))
    assert problems == []
    A.fold_twins(schema, folds)
    assert schema["classes"]["Child"]["slot_usage"]["title"]["pattern"] == "^b"
    assert "label" not in schema["classes"]["Child"]["slot_usage"]
    assert schema["classes"]["Shadow"]["attributes"]["label"]["range"] == "integer"


def test_folded_attribute_checks_descendant_range():
    schema = {"classes": {
        "Base": {"attributes": {"label": {"slot_uri": "http://schema.org/name"}}},
        "Child": {"is_a": "Base", "slot_usage": {"label": {"range": "integer"}}}}}
    folds, _, problems = A.find_folds(schema, load_schema(LOKF))
    assert not folds and any("range integer on class Child" in p for p in problems)



def test_fold_does_not_turn_an_object_reference_into_an_inlined_value():
    schema = {"slots": {"creators": {"slot_uri": "http://schema.org/author",
                                     "range": "Agent", "multivalued": True}}}
    folds, _, problems = A.find_folds(schema, load_schema(LOKF))
    assert not folds and any("inlined" in p for p in problems)


@pytest.mark.parametrize('default_prefix, schema_id, expected', [
    ('https://example.org/term#', 'https://example.org/module', 'https://example.org/term#'),
    ('https://example.org/term', 'https://example.org/module', 'https://example.org/term'),
    (None, 'https://example.org/module#', 'https://example.org/module#'),
    (None, 'https://example.org/module_', 'https://example.org/module_'),
    (None, 'https://example.org/module:', 'https://example.org/module:'),
    (None, 'https://example.org/module', 'https://example.org/module/'),
])
def test_fold_preserves_module_iris_and_attributes(tmp_path, default_prefix, schema_id, expected):
    module = {'id': schema_id, 'name': 'module', 'classes': {'Widget': {'attributes': {'part code': {}}}},
              'slots': {'part label': {}}, 'enums': {'Choice': {}}}
    if default_prefix:
        module['default_prefix'] = default_prefix
    (tmp_path / 'module.yaml').write_text(yaml.safe_dump(module))
    root = tmp_path / 'root.yaml'
    root.write_text('id: https://example.org/root\nname: root\ndefault_prefix: root\nprefixes: {root: https://example.org/root/}\nimports: [module]\n')
    schema, _ = A.fold_imports(root)
    assert schema['classes']['Widget']['class_uri'] == expected + 'Widget'
    assert schema['classes']['Widget']['attributes']['part code']['slot_uri'] == expected + 'part_code'
    assert schema['slots']['part label']['slot_uri'] == expected + 'part_label'
    assert schema['enums']['Choice']['enum_uri'] == expected + 'Choice'


def test_adapt_preserves_root_id_based_iris_and_yaml_aliases(tmp_path):
    source = tmp_path / 'root.yaml'
    source.write_text('''id: https://example.org/root#
name: root
classes:
  Widget: &cls
    attributes:
      first: &attr {range: string}
      second: *attr
  Other: *cls
''')
    schema, report = A.adapt(source, lokf=LOKF)
    assert not report.problems
    assert schema['classes']['Widget']['class_uri'] == 'https://example.org/root#Widget'
    assert schema['classes']['Other']['class_uri'] == 'https://example.org/root#Other'
    for cls in schema['classes'].values():
        for name, attr in cls['attributes'].items():
            assert attr['slot_uri'] == 'https://example.org/root#' + name


def test_fold_carries_pattern_settings_and_rejects_conflicts(tmp_path):
    (tmp_path / 'module.yaml').write_text('''id: https://example.org/module
name: module
settings:
  code: {setting_value: '[A-Z]+'}
slots:
  code_value:
    structured_pattern: {syntax: '{code}', interpolated: true}
''')
    root = tmp_path / 'root.yaml'
    root.write_text('id: https://example.org/root\nname: root\nimports: [module]\n')
    schema, _ = A.fold_imports(root)
    assert schema['settings']['code']['setting_value'] == '[A-Z]+'
    from linkml_runtime.utils.schemaview import SchemaView
    schema['imports'] = ['linkml:types']
    view = SchemaView(yaml.safe_dump(schema))
    import re
    pattern = view.resolve_pattern(view.get_slot('code_value'))
    assert re.fullmatch(pattern, 'ABC')
    assert not re.fullmatch(pattern, '123')
    with root.open('a') as f:
        f.write("settings:\n  code: {setting_value: '[0-9]+'}\n")
    with pytest.raises(ValueError, match='conflicting imported setting'):
        A.fold_imports(root)


def _beside_schema(tmp_path, prefix, attribute=False, key='custom_code'):
    path = tmp_path / f'{prefix}.yaml'
    cls = {'attributes': {key: {'range': 'string', 'slot_uri': f'{prefix}:code'}}} if attribute else {'slots': [key]}
    schema = {'id': f'https://example.org/{prefix}', 'name': prefix,
              'default_prefix': prefix, 'prefixes': {prefix: f'https://example.org/{prefix}/'},
              'classes': {prefix.title(): cls}}
    if not attribute:
        schema['slots'] = {key: {'range': 'string', 'slot_uri': f'{prefix}:code'}}
    path.write_text(yaml.safe_dump(schema))
    return path


@pytest.mark.parametrize('first_attribute', [False, True])
@pytest.mark.parametrize('second_attribute', [False, True])
def test_beside_preserves_both_schemas_in_combined_rdf(tmp_path, first_attribute, second_attribute):
    from lokf.schema import schema_context
    from rdflib import Graph, URIRef, Literal
    import json

    first = _beside_schema(tmp_path, 'foo', first_attribute)
    second = _beside_schema(tmp_path, 'bar', second_attribute)
    a, report = A.adapt(first, lokf=LOKF, roots=['Foo'])
    assert not report.problems
    neighbour = tmp_path / 'foo_lokf.yaml'
    neighbour.write_text(A.dump(a))
    b, report = A.adapt(second, lokf=LOKF, roots=['Bar'], beside=[neighbour])
    assert not report.problems
    assert report.renamed['custom_code'] == 'bar_custom_code'
    output = tmp_path / 'bar_lokf.yaml'
    output.write_text(A.dump(b))
    # Verification resolves lokf even when the neighbours live elsewhere.
    assert A.verify(output, LOKF, beside=[neighbour]) == []
    (tmp_path / 'lokf.yaml').symlink_to(LOKF)
    host = tmp_path / 'host.yaml'
    host.write_text('id: https://example.org/host\nname: host\nprefixes: {linkml: https://w3id.org/linkml/}\nimports: [linkml:types, lokf, foo_lokf, bar_lokf]\n')
    context = schema_context(host)
    graph = Graph().parse(data=json.dumps({'@context': context, '@graph': [
        {'id': 'https://example.org/a', 'type': 'Foo', 'custom_code': 'first'},
        {'id': 'https://example.org/b', 'type': 'Bar', 'bar_custom_code': 'second'},
    ]}), format='json-ld')
    assert (URIRef('https://example.org/a'), URIRef('https://example.org/foo/code'), Literal('first')) in graph
    assert (URIRef('https://example.org/b'), URIRef('https://example.org/bar/code'), Literal('second')) in graph
    assert not list(graph.triples((URIRef('https://example.org/b'), URIRef('https://example.org/foo/code'), None)))


def test_verify_reports_unadapted_neighbour_collision(tmp_path):
    first = _beside_schema(tmp_path, 'foo', True)
    second = _beside_schema(tmp_path, 'bar')
    schema, _ = A.adapt(second, lokf=LOKF)
    out = tmp_path / 'out.yaml'
    out.write_text(A.dump(schema))
    assert any('custom_code' in p and 'foo.yaml' in p for p in A.verify(out, LOKF, beside=[first]))


def test_beside_cli_repeats_and_checks_and_protects_inputs(tmp_path):
    first = _beside_schema(tmp_path, 'foo', True)
    second = _beside_schema(tmp_path, 'baz', key='other_code')
    source = _beside_schema(tmp_path, 'bar')
    data = yaml.safe_load(source.read_text())
    data['slots']['other_code'] = {'range': 'string'}
    data['classes']['Bar']['slots'].append('other_code')
    source.write_text(yaml.safe_dump(data))
    out = tmp_path / 'out.yaml'
    args = ['adapt', str(source), '--lokf', str(LOKF), '--beside', str(first), '--beside', str(second), '-o', str(out)]
    result = runner.invoke(app, args + ['--dry-run'])
    assert result.exit_code == 0, result.output
    assert not out.exists()
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert {'bar_custom_code', 'bar_other_code'} <= yaml.safe_load(out.read_text())['slots'].keys()
    result = runner.invoke(app, args + ['--check'])
    assert result.exit_code == 0, result.output
    original = first.read_bytes()
    result = runner.invoke(app, args + ['-o', str(first)])
    assert result.exit_code == 2
    assert first.read_bytes() == original


def test_beside_rejects_conflicting_prefixes_and_rename_targets(tmp_path):
    neighbour = _beside_schema(tmp_path, 'foo', key='bar_custom_code')
    source = _beside_schema(tmp_path, 'bar')
    data = yaml.safe_load(neighbour.read_text())
    data['slots']['custom_code'] = {'range': 'string'}
    neighbour.write_text(yaml.safe_dump(data))
    _, report = A.adapt(source, lokf=LOKF, beside=[neighbour])
    assert any('bar_custom_code' in p for p in report.problems)
    data['prefixes']['bar'] = 'https://example.org/wrong/'
    neighbour.write_text(yaml.safe_dump(data))
    _, report = A.adapt(source, lokf=LOKF, beside=[neighbour])
    assert any("prefix 'bar' conflicts" in p for p in report.problems)


def test_beside_finds_attributes_in_transitive_imports(tmp_path):
    neighbour = _beside_schema(tmp_path, 'foo', True, key='custom code')
    wrapper = tmp_path / 'wrapper.yaml'
    wrapper.write_text('id: https://example.org/wrapper\nname: wrapper\nimports: [foo, lokf]\n')
    source = _beside_schema(tmp_path, 'bar')
    _, report = A.adapt(source, lokf=LOKF, beside=[wrapper])
    assert not report.problems
    assert report.renamed['custom_code'] == 'bar_custom_code'


def test_beside_renames_class_and_updates_references_and_root_report(tmp_path):
    neighbour = _beside_schema(tmp_path, 'foo')
    source = _beside_schema(tmp_path, 'bar')
    data = yaml.safe_load(source.read_text())
    data['classes']['Foo'] = data['classes'].pop('Bar')
    data['slots']['related'] = {'range': 'Foo'}
    source.write_text(yaml.safe_dump(data))
    schema, report = A.adapt(source, lokf=LOKF, roots=['Foo'], beside=[neighbour])
    assert not report.problems
    assert report.roots == ['BarFoo']
    assert schema['classes']['BarFoo']['class_uri'] == 'bar:Foo'
    assert schema['slots']['related']['range'] == 'BarFoo'


def test_beside_rejects_rename_over_existing_attribute(tmp_path):
    neighbour = _beside_schema(tmp_path, 'foo')
    source = _beside_schema(tmp_path, 'bar', True)
    data = yaml.safe_load(source.read_text())
    data['classes']['Bar']['attributes']['bar_custom_code'] = {'range': 'string'}
    source.write_text(yaml.safe_dump(data))
    _, report = A.adapt(source, lokf=LOKF, beside=[neighbour])
    assert any('cannot rename' in problem for problem in report.problems)


def test_beside_failure_does_not_replace_existing_output(tmp_path):
    neighbour = _beside_schema(tmp_path, 'foo')
    source = _beside_schema(tmp_path, 'bar')
    data = yaml.safe_load(neighbour.read_text())
    data['prefixes']['bar'] = 'https://example.org/wrong/'
    neighbour.write_text(yaml.safe_dump(data))
    out = tmp_path / 'out.yaml'
    out.write_text('existing output')
    result = runner.invoke(app, ['adapt', str(source), '--beside', str(neighbour), '-o', str(out)])
    assert result.exit_code == 1
    assert 'conflicts' in result.output
    assert out.read_text() == 'existing output'
