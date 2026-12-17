"""Vocabulary derivation from lokf.yaml."""
import pathlib

import pytest
import yaml

from lokf.schema import Vocabulary, humanize, load_context, load_schema, schema_context, vocabulary

ROOT = pathlib.Path(__file__).parent.parent
FIXTURES = ROOT / "tests" / "fixtures"


@pytest.fixture(scope="module")
def vocab():
    return vocabulary()


def test_relation_slots_discovered(vocab):
    # The ten Concept-level typed-relation keys, Metric's `measures`, and
    # Role's `memberOf` / `holder`.
    assert set(vocab.relation_slots) == {
        "isPartOf", "hasPart", "references", "dependsOn", "derivedFrom", "isReplacedBy",
        "about", "sameAs", "relatedTo", "definedBy", "source", "measures",
        "memberOf", "holder",
    }
    assert vocab.relation_slots["derivedFrom"].curie == "prov:wasDerivedFrom"
    assert vocab.relation_slots["dependsOn"].uri == "http://purl.org/dc/terms/requires"


def test_relation_slot_domains(vocab):
    assert vocab.relation_slots["derivedFrom"].domains == {"Concept"}
    assert vocab.relation_slots["measures"].domains == {"Metric"}


def test_relation_types_cover_slots_plus_reified(vocab):
    assert set(vocab.relation_slots) < set(vocab.relation_types)
    assert vocab.relation_types["joinsWith"].is_slot is False
    assert vocab.relation_types["measures"].curie == "lokf:measures"


def test_expand_and_compact_roundtrip(vocab):
    assert vocab.expand("schema:about") == "http://schema.org/about"
    assert vocab.compact("http://schema.org/about") == "schema:about"
    assert vocab.expand("noprefix") == "noprefix"


def test_classes_have_uris(vocab):
    assert vocab.classes["Dataset"] == "schema:Dataset"
    assert vocab.classes["Metric"] == "lokf:Metric"


def test_manifest_emits_the_full_vocabulary_with_descriptions(vocab):
    m = vocab.manifest()
    assert m["schema_version"]

    # Every schema enum is present - not a hand-picked subset (regression
    # guard: manifest() must derive its enum list from the schema itself).
    assert set(m["enums"]) == set(vocab._schema.get("enums", {}))
    assert "ParameterType" in m["enums"] and m["enums"]["ParameterType"]
    assert "FieldType" in m["enums"] and m["enums"]["FieldType"]

    # Slots carry the schema's own field descriptions (the field reference).
    slots = {s["name"]: s for s in m["slots"] if "class" not in s}
    assert slots["base_iri"]["description"]
    assert slots["genre"]["description"]

    # The type vocabulary is present, and at least some classes are described.
    classes = {c["name"]: c for c in m["classes"]}
    assert "Metric" in classes and "Dataset" in classes
    assert any(c.get("description") for c in m["classes"])

    # Value enums carry their permissible values, with descriptions.
    genres = {g["value"]: g for g in m["enums"]["DiataxisMode"]}
    assert {"tutorial", "how-to", "reference", "explanation"} <= set(genres)
    assert genres["how-to"].get("description")
    statuses = {s["value"] for s in m["enums"]["ConceptStatus"]}
    assert {"draft", "stable", "deprecated"} <= statuses
    relations = {r["value"] for r in m["enums"]["RelationType"]}
    assert "dependsOn" in relations


def test_manifest_is_json_serializable(vocab):
    import json

    json.dumps(vocab.manifest())  # must not raise (no sets, frozensets, etc.)


def test_class_docs_covers_embedded_object_classes_too(vocab):
    classes = {c["name"]: c for c in vocab.class_docs()}

    # Concept/Agent descendants are the `type:` vocabulary.
    assert classes["Metric"]["is_type_value"] is True
    assert classes["Dataset"]["is_type_value"] is True

    # Embedded object shapes are documented too, just flagged as not valid
    # `type:` values - they were silently dropped before this fix.
    assert classes["Parameter"]["is_type_value"] is False
    assert classes["Source"]["is_type_value"] is False
    assert classes["Parameter"]["description"]

    # Person/Organization reach Concept only via `mixins: [Concept]`, not a
    # pure `is_a` chain - confirms _descends_from honors mixins.
    assert classes["Person"]["is_type_value"] is True


def test_slot_docs_surfaces_class_local_overrides(vocab):
    rows = vocab.slot_docs()
    generic_type = next(r for r in rows if r["name"] == "type" and "class" not in r)
    parameter_type = next(
        r for r in rows if r["name"] == "type" and r.get("class") == "Parameter"
    )
    assert parameter_type["description"] != generic_type["description"]


def test_enum_values_matches_relation_types_curie_convention(vocab):
    # enum_values("RelationType") must agree with the pre-existing
    # relation_types computation for the same value (both fall back to a
    # minted lokf:<name> term when no explicit `meaning` is given).
    rows = {r["value"]: r for r in vocab.enum_values("RelationType")}
    for name, rel in vocab.relation_types.items():
        assert rows[name]["curie"] == rel.curie
        assert rows[name]["uri"] == rel.uri
# -- excerpt / reference-validator wiring (Source) ---------------------------
def test_source_declares_excerpt_slot():
    schema = load_schema()
    source = schema["classes"]["Source"]
    assert "excerpt" in source["slots"]
    # Optional: a Source may cite a resource without quoting it verbatim.
    assert "required" not in source.get("slot_usage", {}).get("excerpt", {})
    # The 0.8.0 name is gone from the schema, not aliased into it: a bundle
    # still writing it fails validation and says so.
    assert "supporting_text" not in schema["slots"]
    assert "supporting_text" in schema["slots"]["excerpt"]["aliases"]


def test_excerpt_slot_implements_linkml_excerpt(vocab):
    slot = load_schema()["slots"]["excerpt"]
    assert slot["range"] == "string"
    assert slot["implements"] == ["linkml:excerpt"]
    # Named as proposed for OKF §5.1 (knowledge-catalog#438); LOKF's own
    # predicate until OKF adopts it, so it sits in lokf_semantic, not okf_v02.
    assert slot["slot_uri"] == "lokf:excerpt"
    assert slot["in_subset"] == ["lokf_semantic"]
    # linkml_reference_validator's field_detection matches this legacy URI
    # (canonical is oa:exact) to find excerpt fields for validation.
    assert vocab.expand("linkml:excerpt") == "https://w3id.org/linkml/excerpt"


def test_source_resource_implements_dcterms_source(vocab):
    resource_usage = load_schema()["classes"]["Source"]["slot_usage"]["resource"]
    assert resource_usage["implements"] == ["dcterms:source"]
    assert resource_usage["required"] is True
    # linkml_reference_validator pairs this with the excerpt field above to
    # fetch `resource` and confirm `excerpt` actually appears in it.
    assert vocab.expand("dcterms:source") == "http://purl.org/dc/terms/source"


def test_revision_is_lokfs_own_event_field_until_okf_adopts_it():
    """`revision` pins which state of the resource a `generated` or `verified`
    event refers to. Proposed for OKF as knowledge-catalog#437, so it lives
    in lokf_semantic under LOKF's own predicate, on both event classes, and
    is never required."""
    schema = load_schema()
    slot = schema["slots"]["revision"]
    assert slot["range"] == "string"
    assert slot["slot_uri"] == "lokf:revision"
    assert slot["in_subset"] == ["lokf_semantic"]
    assert "required" not in slot
    for cls in ("Generation", "Revision", "Verification", "Refutation"):
        assert "revision" in schema["classes"][cls]["slots"], cls


def test_refuted_is_verifieds_negative_counterpart(vocab):
    """`refuted` accumulates as `verified` does, each event with a required
    `by` and `reason`, under LOKF's own predicate until OKF adopts
    open-knowledge-format#13."""
    schema = load_schema()
    slot, concept = schema["slots"]["refuted"], schema["classes"]["Concept"]["slots"]
    assert concept.index("refuted") == concept.index("verified") + 1
    assert slot["range"] == "Refutation"
    assert slot["multivalued"] is True and slot["inlined_as_list"] is True
    assert slot["slot_uri"] == "lokf:refuted"
    assert slot["in_subset"] == ["lokf_semantic"]
    assert "required" not in slot
    refutation = schema["classes"]["Refutation"]
    assert refutation["class_uri"] == "lokf:Refutation"
    assert refutation["slots"] == ["by", "at", "reason", "revision"]
    assert refutation["slot_usage"]["by"]["required"] is True
    assert refutation["slot_usage"]["reason"]["required"] is True
    assert "prov:Activity" in refutation["close_mappings"]
    assert vocab.expand("lokf:refuted") == "https://w3id.org/lokf/refuted"


def test_revised_is_a_single_edit_event_beside_generated(vocab):
    """`revised` is the latest in-place edit, one `{by, at}` mapping shaped as
    `generated` is, under LOKF's own predicate until OKF adopts
    open-knowledge-format#28; `generated` is untouched by it."""
    schema = load_schema()
    slot, concept = schema["slots"]["revised"], schema["classes"]["Concept"]["slots"]
    assert concept.index("revised") == concept.index("generated") + 1
    assert slot["range"] == "Revision"
    assert slot["inlined"] is True and "multivalued" not in slot
    assert slot["slot_uri"] == "lokf:revised"
    assert slot["in_subset"] == ["lokf_semantic"]
    assert "required" not in slot
    revision = schema["classes"]["Revision"]
    assert revision["class_uri"] == "lokf:Revision"
    assert revision["slots"] == schema["classes"]["Generation"]["slots"] == ["by", "at", "revision"]
    assert revision["slot_usage"]["by"]["required"] is True
    assert "prov:Activity" in revision["close_mappings"]
    assert schema["slots"]["generated"]["slot_uri"] == "prov:wasGeneratedBy"
    assert vocab.expand("lokf:revised") == "https://w3id.org/lokf/revised"


# -- OKF §5 timestamps -------------------------------------------------------
def test_datetime_slots_match_the_parser_shorthand_set():
    """OKF types every timestamp as a datetime; LOKF reads a bare date under
    those keys as midnight UTC. The parser's key set must be the schema's, or
    a slot gains the datetime range and loses the shorthand silently."""
    from lokf.parse import DATETIME_SLOTS

    schema = load_schema()
    datetime_slots = {
        name for name, slot in schema["slots"].items()
        if (slot or {}).get("range") == "datetime"
    }
    assert datetime_slots == set(DATETIME_SLOTS)
    # No slot is left on the narrower `date` range OKF never uses.
    assert not [n for n, s in schema["slots"].items() if (s or {}).get("range") == "date"]


# -- vocab manifest carries the constraints, not just the glosses ------------
def test_manifest_reports_patterns_required_and_slot_usage(vocab):
    """A client that cannot run `lokf validate` (the MCP `get_vocabulary`
    route) must see every constraint lokf.schema.json enforces, and each
    class's narrowing of a slot - or it writes values the validator rejects."""
    schema = load_schema()
    m = vocab.manifest()
    slots = {s["name"]: s for s in m["slots"] if "class" not in s}
    for name, slot in schema["slots"].items():
        slot = slot or {}
        if slot.get("pattern"):
            assert slots[name]["pattern"] == slot["pattern"], name
        if slot.get("required"):
            assert slots[name]["required"] is True, name

    classes = {c["name"]: c for c in m["classes"]}
    for name, cls in schema["classes"].items():
        for slot_name, override in ((cls or {}).get("slot_usage") or {}).items():
            if override and override.get("recommended"):
                assert classes[name]["slot_usage"][slot_name]["recommended"] is True
    # Source narrows the Agent-list `author` to one patterned string; the
    # top-level row alone would have a client write a list of objects.
    author = classes["Source"]["slot_usage"]["author"]
    assert author["range"] == "string"
    assert author["multivalued"] is False
    assert author["pattern"] == schema["classes"]["Source"]["slot_usage"]["author"]["pattern"]
    # Loader mechanics stay out of the contract.
    assert "inlined_as_list" not in author and "implements" not in classes["Source"]["slot_usage"]["resource"]


# Slot descriptions are canonical, verbatim glosses surfaced one-per-row by
# consumers such as gen-doc and the Enforcer lookup. Keep rationale, mappings,
# and loader mechanics in `comments:`/`notes:` instead.
#
# 400 chars is the shared soft cap for a readable lookup row; classes and enums
# are exempt because their descriptions summarize whole types or vocabularies.
# Raise the cap only when a field genuinely cannot be glossed shorter,
# and hopefully downstream consumers don't mind the occasional long one.
SLOT_DESCRIPTION_MAX = 400


def test_slot_descriptions_stay_a_gloss_not_an_essay(vocab):
    too_long = {
        s["name"]: len(s["description"])
        for s in vocab.manifest()["slots"]
        if len(s.get("description", "")) > SLOT_DESCRIPTION_MAX
    }
    assert not too_long, (
        f"slot descriptions over {SLOT_DESCRIPTION_MAX} chars: {too_long}. "
        "A description is the canonical gloss; move rationale, mapping choices, "
        "and loader mechanics into the slot's `comments:`/`notes:`."
    )


def test_context_has_authoring_aliases():
    ctx = load_context()
    assert ctx["type"] == "@type"
    assert ctx["id"] == "@id"


def test_schema_loads():
    schema = load_schema()
    assert schema["name"] == "lokf" or "lokf" in schema.get("id", "")


def test_subclasses_of_is_inclusive(vocab):
    assert vocab.subclasses_of("Dataset") == {"Dataset", "Table"}


def test_packaged_data_matches_root_files():
    """Drift guard: lokf-build must keep the packaged copies byte-identical."""
    for name in ("lokf.yaml", "lokf.context.jsonld"):
        packaged = ROOT / "src" / "lokf" / "data" / name
        assert packaged.read_bytes() == (ROOT / name).read_bytes(), (
            f"src/lokf/data/{name} is out of sync with the repo-root {name}; "
            "run lokf-build"
        )


def test_load_schema_resolves_root_checkout():
    # Run from inside the repo, the no-arg load resolves the checkout's root
    # lokf.yaml (ancestors-first), matching an explicitly-pathed load.
    assert load_schema() == load_schema(ROOT / "lokf.yaml")


def test_ancestor_schema_wins_over_packaged(tmp_path, monkeypatch):
    # A locally edited lokf.yaml in an ancestor of cwd must beat the copy
    # packaged under lokf/data/ (resolution order: ancestors first).
    doctored = yaml.safe_load((ROOT / "lokf.yaml").read_text(encoding="utf-8"))
    doctored["name"] = "lokf-local-edit"
    (tmp_path / "lokf.yaml").write_text(yaml.safe_dump(doctored), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert load_schema()["name"] == "lokf-local-edit"


def test_vocabulary_follows_a_domain_vocabularys_imports():
    # vocabulary() over a domain vocabulary that imports lokf must include
    # LOKF's slots as well as the domain's own, not only the slots in its own
    # file.
    domain = FIXTURES / "domain-vocabulary" / "adds-a-slot.yaml"
    stock, own = vocabulary(ROOT / "lokf.yaml"), vocabulary(domain)
    assert set(own.relation_slots) == set(stock.relation_slots) | {"taughtBy"}
    assert own.relation_slots["isPartOf"] == stock.relation_slots["isPartOf"]
    assert own.relation_slots["taughtBy"].uri == "https://ex.org/schema/domain/taughtBy"


def test_vocabulary_reads_a_relation_from_slot_usage():
    # An imported schema's slot that a domain class ranges over Concept
    # with slot_usage is a relation on that class, and only on that class.
    own = vocabulary(FIXTURES / "domain-vocabulary" / "reranges-a-slot.yaml")
    governed_by = own.relation_slots["governedBy"]
    assert governed_by.domains == {"Regulation"}
    assert governed_by.uri == "https://ex.org/schema/published/governedBy"
    assert "governedBy" not in vocabulary(FIXTURES / "domain-vocabulary" / "schema.yaml").relation_slots


def test_vocabulary_resolves_references_by_inheritance():
    # Course narrows a relation to a subclass, Requirement gets its slot from
    # a mixin, Unit's reference is single-valued, and Tag's mixin overrides
    # Base's slot_usage, so Tag's label is a string, as LinkML reads it.
    own = vocabulary(FIXTURES / "domain-vocabulary" / "inherits-references.yaml")
    assert own.relation_slots["taughtBy"].domains == {"Course"}
    assert own.relation_slots["governedBy"].domains == {"Requirement"}
    assert own.reference_slots["ownedBy"] == {"Unit"}
    assert "ownedBy" not in own.relation_slots
    assert own.relation_slots["label"].domains == {"Base"}
    assert set(own.relation_slots) <= set(own.reference_slots)


def test_references_follow_the_concepts_type():
    # A concept holds concept ids in the reference slots of its class and
    # ancestors, not in one a mixin narrows to a string, and a type no class
    # declares holds Concept's.
    own = vocabulary(FIXTURES / "domain-vocabulary" / "inherits-references.yaml")
    assert "label" in own.references("Base") and "label" not in own.references("Tag")
    assert {"isPartOf", "taughtBy"} <= own.references("Course")
    assert own.references("Widget") == own.references("Concept")
    assert "taughtBy" not in own.references("Concept")


def test_stock_reference_slots_are_the_relation_slots(vocab):
    # superseded_by is an OKF path field. LOKF's typed relation slots can
    # each hold multiple targets, including isReplacedBy for a split.
    assert set(vocab.reference_slots) == set(vocab.relation_slots) | {"superseded_by"}
    assert vocab.reference_slots["isPartOf"] == {"Concept"}


def test_vocabulary_reads_attributes_and_any_of_ranges():
    # A class's attributes are its slots, and a slot whose any_of includes
    # Concept holds concept ids. An attribute with no slot_uri has no
    # predicate to propose, so it is a reference but not a relation.
    own = vocabulary(FIXTURES / "domain-vocabulary" / "attribute-references.yaml")
    assert {"taughtBy", "advisedBy", "mentoredBy"} <= set(own.reference_slots)
    assert "code" not in own.reference_slots
    assert "taughtBy" not in own.relation_slots
    assert own.relation_slots["advisedBy"].uri == "https://ex.org/schema/domain/advisedBy"
    assert own.relation_slots["mentoredBy"].domains == {"Course"}
    assert {"taughtBy", "advisedBy", "mentoredBy"} <= own.references("Course")


def test_induced_slot_matches_linkml():
    # Vocabulary resolves range and multivalued without LinkML; check it
    # agrees with SchemaView.induced_slot on every class and slot of a schema
    # built to disagree: mixins against is_a, slot is_a, default_range, an
    # inherited attribute, and an any_of range narrowed by slot_usage.
    from linkml_runtime.utils.schemaview import SchemaView

    schema = yaml.safe_load(
        """
        id: https://ex.org/induced
        name: induced
        imports: [linkml:types]
        prefixes: {linkml: https://w3id.org/linkml/, ex: https://ex.org/}
        default_prefix: ex
        default_range: Thing
        classes:
          Thing: {slots: [a, b, c, d]}
          GrandBase: {is_a: Thing, slot_usage: {a: {range: Thing}, b: {multivalued: false}}}
          Base: {is_a: GrandBase, slot_usage: {c: {range: string}}}
          Mixin: {mixin: true, slot_usage: {a: {range: string}, b: {multivalued: true}}}
          Other: {mixin: true, slot_usage: {c: {range: Thing}}}
          Leaf: {is_a: Base, mixins: [Mixin, Other]}
          Owner: {is_a: Thing, attributes: {a: {range: Thing, multivalued: true}}}
          Heir: {is_a: Owner, slot_usage: {e: {any_of: [{range: string}]}}}
        slots:
          a: {range: integer}
          b: {multivalued: true}
          parent: {range: Thing, multivalued: true}
          c: {is_a: parent}
          d: {}
          e: {multivalued: true, any_of: [{range: Thing}, {range: string}]}
        """
    )
    vocab = Vocabulary(schema)
    view = SchemaView(yaml.safe_dump(schema))
    for cls in schema["classes"]:
        for slot in "abcde":
            induced = view.induced_slot(slot, cls)
            assert vocab._induced(cls, slot) == {
                "range": induced.range,
                "multivalued": induced.multivalued,
                "any_of": [e.range for e in induced.any_of],
            }, (cls, slot)


def test_datamodel_usage_window_from_keyword():
    """The generated dataclasses accept a raw `from`-keyed usage_window dict.

    `from` is a Python keyword (the field is generated as `from_`), but
    reconstruction from YAML/JSON-LD dicts still carries the authored key —
    the build patch must bridge it (regression: TypeError on the example).
    """
    from lokf.datamodel import Metric, UsageWindow

    m = Metric(
        id="https://acme.example/knowledge/metrics/wau",
        type="Metric",
        usage_window={"from": "2026-06-01T00:00:00Z", "to": "2026-06-30T00:00:00Z"},
    )
    assert isinstance(m.usage_window, UsageWindow)
    assert str(m.usage_window.from_) == "2026-06-01T00:00:00+00:00"
    assert str(m.usage_window.to) == "2026-06-30T00:00:00+00:00"


# -- PR #69: recommended fields, slot patterns, HttpMethod enum ----------
# -- recommended fields + the vocabulary manifest ----------------------------
def test_recommended_fields_are_declared_per_type():
    schema = load_schema()

    def recommended(cls):
        usage = schema["classes"][cls].get("slot_usage") or {}
        return {s for s, u in usage.items() if (u or {}).get("recommended")}

    assert recommended("Metric") == {"unit", "formula", "measures"}
    assert recommended("GlossaryTerm") == {"definition"}
    # http_method is excluded on purpose: its own description says "if
    # applicable", and a GraphQL or gRPC Service has no single verb.
    assert recommended("Service") == {"endpoint", "documentation"}
    assert "http_method" not in recommended("Service")


def test_dataset_recommends_nothing_so_table_inherits_nothing():
    # Table is_a Dataset, so anything recommended on Dataset propagates to it.
    # `distribution` is meaningless for a warehouse table, and neither the SPEC
    # nor the enforcer plugin treats either field as a SHOULD.
    schema = load_schema()
    assert schema["classes"]["Table"]["is_a"] == "Dataset"
    assert not (schema["classes"]["Dataset"].get("slot_usage") or {})


# -- `base_iri` pattern (SPEC §5: absolute http(s), `/`- or `#`-terminated) ---
def test_base_iri_slot_has_absolute_terminated_pattern():
    import re

    pattern = load_schema()["slots"]["base_iri"]["pattern"]
    good = [
        "https://acme.example/knowledge/",
        "http://ex.org/kb/",
        "https://ex.org/ns#",  # hash namespaces are valid, per registry.add()
    ]
    bad = [
        "https://acme.example/knowledge",  # unterminated: ids would mint glued
        "acme.example/knowledge/",  # not absolute
        "ftp://ex.org/kb/",  # not http(s)
        "https://ex.org/a b/",  # whitespace
    ]
    for value in good:
        assert re.fullmatch(pattern, value), f"{value!r} should match {pattern!r}"
    for value in bad:
        assert not re.fullmatch(pattern, value), f"{value!r} should not match {pattern!r}"


def test_base_iri_pattern_admits_every_registrable_base_iri():
    # The schema pattern must not be narrower than the rule registry.add()
    # enforces, or a bundle that routes today would stop validating.
    import re

    from lokf.registry import Registry, RepoEntry

    pattern = load_schema()["slots"]["base_iri"]["pattern"]
    for value in ["https://acme.example/knowledge/", "https://ex.org/ns#"]:
        Registry(path=pathlib.Path("lokf-registry.yaml")).add(RepoEntry(base_iri=value))
        assert re.fullmatch(pattern, value), f"registry accepts {value!r}, schema rejects it"


# -- `by` actor-string pattern (OKF §7: <scheme>:<id> | <producer>/<version>) --
def test_by_slot_has_actor_string_pattern():
    import re

    pattern = load_schema()["slots"]["by"]["pattern"]
    good = [
        "human:jsmith@acme",
        "process:metrics-nightly",
        "team:analytics",
        "service:nightly",
        "reference_agent/gemini-2.5-pro",
    ]
    bad = ["John Smith", "human:", "has space/version", "no-scheme-no-slash"]
    for value in good:
        assert re.fullmatch(pattern, value), f"{value!r} should match {pattern!r}"
    for value in bad:
        assert not re.fullmatch(pattern, value), f"{value!r} should not match {pattern!r}"


def test_source_author_admits_any_prefixed_actor():
    # Source.author carries an actor string but is a distinct slot from `by`
    # (the global `author` ranges over Agent, so nothing is inherited). It is
    # governed by the same OKF §7 convention.
    import re

    schema = load_schema()
    pattern = schema["classes"]["Source"]["slot_usage"]["author"]["pattern"]
    good = ["team:analytics", "human:jsmith@acme", "process:crawler", "ga4-docs/v2"]
    bad = ["Jordan Smith", "team:", "has space/version", "noprefix"]
    for value in good:
        assert re.fullmatch(pattern, value), f"{value!r} should match {pattern!r}"
    for value in bad:
        assert not re.fullmatch(pattern, value), f"{value!r} should not match {pattern!r}"
    assert pattern == schema["slots"]["by"]["pattern"]


# -- who a concept is written for: audience, typicalAgeRange, educationalLevel -
def test_audience_fields_map_to_schema_org_dublin_core_and_lrmi(vocab):
    """Three optional fields say who a concept is written for, under
    schema.org's IRIs, with Dublin Core and LRMI as mappings."""
    schema = load_schema()
    slots = schema["slots"]
    assert slots["audience"]["slot_uri"] == "schema:audience"
    assert slots["audience"]["exact_mappings"] == ["dcterms:audience"]
    assert slots["audience"]["range"] == "Audience"
    assert slots["audience"]["inlined"] is True
    audience = schema["classes"]["Audience"]
    assert audience["class_uri"] == "schema:PeopleAudience"
    assert audience["slots"] == ["audienceType", "suggestedMinAge", "suggestedMaxAge"]
    assert slots["typicalAgeRange"]["slot_uri"] == "schema:typicalAgeRange"
    assert slots["typicalAgeRange"]["exact_mappings"] == ["lrmi:typicalAgeRange"]
    assert slots["educationalLevel"]["slot_uri"] == "schema:educationalLevel"
    assert slots["educationalLevel"]["close_mappings"] == ["dcterms:educationLevel", "lrmi:educationalLevel"]
    for name in ("audience", "typicalAgeRange", "educationalLevel"):
        assert name in schema["classes"]["Concept"]["slots"], name
        assert "required" not in slots[name], name
        assert slots[name]["in_subset"] == ["lokf_semantic"], name
    assert vocab.expand("lrmi:typicalAgeRange") == "http://purl.org/dcx/lrmi-terms/typicalAgeRange"


def test_typical_age_range_takes_schema_orgs_form():
    import re

    pattern = load_schema()["slots"]["typicalAgeRange"]["pattern"]
    for value in ["8-12", "13-18", "13-", "0-5"]:
        assert re.fullmatch(pattern, value), f"{value!r} should match {pattern!r}"
    for value in ["8 to 12", "teens", "-12", "8-12-15", "12"]:
        assert not re.fullmatch(pattern, value), f"{value!r} should not match {pattern!r}"


def test_was_revision_of_is_a_relation_type(vocab):
    assert vocab.relation_types["wasRevisionOf"].uri == "http://www.w3.org/ns/prov#wasRevisionOf"


# -- `email` pattern and `http_method` enum ----------------------------------
def test_email_slot_has_pattern():
    import re

    pattern = load_schema()["slots"]["email"]["pattern"]
    for value in ["jsmith@acme.example", "a.b+tag@sub.example.co"]:
        assert re.fullmatch(pattern, value), f"{value!r} should match {pattern!r}"
    for value in ["not-an-email", "missing-domain@", "@no-local.com", "no at sign.com"]:
        assert not re.fullmatch(pattern, value), f"{value!r} should not match {pattern!r}"


def test_http_method_is_an_enum_of_iana_verbs():
    schema = load_schema()
    assert schema["slots"]["http_method"]["range"] == "HttpMethod"
    assert set(schema["enums"]["HttpMethod"]["permissible_values"]) == {
        "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS",
    }


def test_schema_context_of_lokf_itself_is_the_published_context():
    """A domain vocabulary's context is built the way lokf-build builds LOKF's:
    built from lokf.yaml, it is the published context."""
    pytest.importorskip("linkml")
    root = pathlib.Path(__file__).resolve().parents[1]
    assert schema_context(root / "lokf.yaml") == load_context(root / "lokf.context.jsonld")


def test_vocabulary_gives_an_imported_class_its_own_schemas_iri(tmp_path):
    """A domain class without class_uri derives it from the domain's default
    prefix, not from lokf's, when read through the domain vocabulary."""
    domain = FIXTURES / "domain-vocabulary" / "adds-a-slot.yaml"
    v = vocabulary(domain)
    assert v.classes["Course"] == "domain:Course"
    assert v.classes["Metric"] == "lokf:Metric"


def test_schema_context_of_a_domain_falls_back_to_lokf():
    """A domain vocabulary's context keeps LOKF's @vocab, so an undeclared key
    projects as it does without ``--schema``, and every term the domain writes
    relative to its own namespace is made absolute first."""
    pytest.importorskip("linkml")
    from lokf.schema import _vocab_relative

    ctx = schema_context(FIXTURES / "domain-vocabulary" / "adds-a-slot.yaml")
    assert ctx["@vocab"] == load_context()["@vocab"]
    assert ctx["Course"] == {"@id": "https://ex.org/schema/domain/Course"}
    assert ctx["taughtBy"]["@id"] == "https://ex.org/schema/domain/taughtBy"
    for key, value in ctx.items():
        iri = value.get("@id") if isinstance(value, dict) else value
        assert not _vocab_relative(iri), key


def test_schema_context_keeps_a_domain_slot_named_like_a_parameter_type():
    """A domain slot named `uri` or `date` keeps its own IRI, and a
    ParameterType value the domain does not declare still expands to its
    Parameter-kind class."""
    pytest.importorskip("linkml")
    ctx = schema_context(FIXTURES / "domain-vocabulary" / "names-a-slot-like-a-parameter-type.yaml")
    assert ctx["uri"] == {"@id": "https://ex.org/schema/domain/uri"}
    assert ctx["date"] == {"@id": "https://ex.org/schema/domain/date"}
    assert ctx["string"] == {"@id": "https://w3id.org/lokf/StringParameter"}
    assert ctx["time"] == {"@id": "https://w3id.org/lokf/TimeParameter"}


def test_schema_context_expands_a_prefix_a_slot_shadows():
    """A domain slot named `schema` takes the `schema` prefix's key, so every
    `schema:` CURIE in the context is written out in full."""
    pytest.importorskip("linkml")
    ctx = schema_context(FIXTURES / "domain-vocabulary" / "names-a-slot-like-a-prefix.yaml")
    assert ctx["schema"] == {"@id": "https://ex.org/schema/domain/schema"}
    assert ctx["title"] == {"@id": "http://schema.org/name"}
    assert not any(
        str(item).startswith("schema:")
        for value in ctx.values()
        for item in (value.values() if isinstance(value, dict) else [value])
    )


def test_a_slot_named_like_a_prefix_projects_lokf_terms(tmp_path):
    """The concept's title still projects as schema:name."""
    pytest.importorskip("linkml")
    from rdflib import URIRef

    from lokf.model import load_bundle

    (tmp_path / "index.md").write_text("---\nbase_iri: https://example.org/kb/\ntitle: KB\n---\n")
    (tmp_path / "ext.md").write_text(
        "---\ntype: Extension\ntitle: An extension\nschema: https://example.org/ext.json\n---\nBody\n"
    )
    schema = FIXTURES / "domain-vocabulary" / "names-a-slot-like-a-prefix.yaml"
    graph = load_bundle(tmp_path).graph(schema=schema)
    node = URIRef("https://example.org/kb/ext")
    assert graph.value(node, URIRef("http://schema.org/name")) is not None
    assert graph.value(node, URIRef("https://ex.org/schema/domain/schema")) is not None


def test_a_slot_named_like_a_prefix_keeps_curie_values_in_its_namespace(tmp_path):
    """A `schema:` CURIE in an IRI-valued field names the same resource in the
    RDF projection as in the Cytoscape export; in a title it stays a string."""
    pytest.importorskip("linkml")
    from rdflib import Literal, URIRef

    from lokf.export import to_cytoscape
    from lokf.model import load_bundle
    from lokf.schema import vocabulary

    (tmp_path / "index.md").write_text("---\nbase_iri: https://example.org/kb/\ntitle: KB\n---\n")
    (tmp_path / "ext.md").write_text(
        "---\ntype: Extension\ntitle: schema:Thing\nschema: https://example.org/ext.json\n"
        "relatedTo: [schema:Thing]\n---\nBody\n"
    )
    schema = FIXTURES / "domain-vocabulary" / "names-a-slot-like-a-prefix.yaml"
    bundle = load_bundle(tmp_path)
    graph = bundle.graph(schema=schema)
    node = URIRef("https://example.org/kb/ext")
    relation = URIRef("http://purl.org/dc/terms/relation")
    cytoscape = to_cytoscape(bundle, vocabulary(schema))
    targets = {e["data"]["target"] for e in cytoscape["external_edges"] if e["data"]["slot"] == "relatedTo"}
    assert {str(o) for o in graph.objects(node, relation)} == targets == {"http://schema.org/Thing"}
    assert graph.value(node, URIRef("http://schema.org/name")) == Literal("schema:Thing")


def test_a_slot_named_like_a_prefix_keeps_source_ids_in_its_namespace(tmp_path):
    """A `schema:` source id names the node the published context gives it; a
    Source-typed entry's id stays a literal identifier, as its scoped context
    says."""
    pytest.importorskip("linkml")
    from rdflib import Literal, URIRef

    from lokf.model import load_bundle

    (tmp_path / "index.md").write_text("---\nbase_iri: https://example.org/kb/\ntitle: KB\n---\n")
    (tmp_path / "ext.md").write_text(
        "---\ntype: Extension\ntitle: An extension\nsources:\n"
        "  - id: schema:Thing\n    resource: https://example.org/a\n"
        "  - id: schema:Other\n    type: Source\n    resource: https://example.org/b\n---\nBody\n"
    )
    schema = FIXTURES / "domain-vocabulary" / "names-a-slot-like-a-prefix.yaml"
    bundle = load_bundle(tmp_path)
    graph = bundle.graph(schema=schema)
    based_on = URIRef("http://schema.org/isBasedOn")
    node = URIRef("https://example.org/kb/ext")
    thing = URIRef("http://schema.org/Thing")
    assert thing in set(graph.objects(node, based_on))
    assert str(graph.value(thing, URIRef("http://schema.org/url"))) == "https://example.org/a"
    identifier = URIRef("http://schema.org/identifier")
    assert set(graph.objects(None, identifier)) == {Literal("schema:Other")}



def test_a_slot_named_like_a_prefix_reads_a_snapshot_document_by_either_spelling(tmp_path):
    """The graph subject of `id: schema:Place` reads the same snapshot
    document as the CURIE."""
    pytest.importorskip("linkml")
    from lokf.snapshots import SnapshotReader, capture_snapshot

    schema = FIXTURES / "domain-vocabulary" / "names-a-slot-like-a-prefix.yaml"
    (tmp_path / "pyproject.toml").write_text(f'[tool.lokf]\nschema = "{schema.as_posix()}"\n')
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "index.md").write_text("---\nbase_iri: https://example.org/kb/\ntitle: KB\n---\n")
    (kb / "place.md").write_text("---\ntype: Extension\nid: schema:Place\ntitle: A place\n---\nBody\n")
    store = tmp_path / "store.sqlite"
    capture_snapshot(kb, store)
    reader = SnapshotReader(store)
    rows = reader.federated_sparql('SELECT ?s WHERE { GRAPH ?g { ?s schema:name "A place" } }')["rows"]
    assert rows == [{"s": "http://schema.org/Place"}]
    assert (reader.read_document(iri=rows[0]["s"])["path"]
            == reader.read_document(iri="schema:Place")["path"] == "place.md")


def test_a_slot_named_like_a_prefix_finds_an_excerpt_conflict_across_spellings(tmp_path):
    """`schema:Book` and its full IRI name one source node, so two excerpts
    for it fail strict validation."""
    pytest.importorskip("linkml")
    from lokf.validation import validate_bundle

    schema = FIXTURES / "domain-vocabulary" / "names-a-slot-like-a-prefix.yaml"
    (tmp_path / "index.md").write_text("---\nbase_iri: https://example.org/kb/\ntitle: KB\n---\n")
    for name, ref in (("a", "schema:Book"), ("b", "http://schema.org/Book")):
        source = {"id": ref, "resource": "https://example.org/book", "excerpt": f"passage {name}"}
        (tmp_path / f"{name}.md").write_text(
            "---\n" + yaml.safe_dump({"type": "Extension", "title": name, "sources": [source]}) + "---\n")
    report = validate_bundle(tmp_path, schema=schema, strict=True).as_dict()
    assert report["outcome"] == "invalid" and report["checks"]["excerpt_conflicts"] == "failed"
    assert [d["code"] for d in report["diagnostics"]] == ["excerpt.conflict"]


def test_a_slot_named_like_a_prefix_keeps_the_authored_source_id_in_concepts_jsonld(tmp_path):
    """The export writes a `schema:` source id in full and keeps the CURIE
    for the footnote, so the Markdown read back cites the same id."""
    pytest.importorskip("linkml")
    import json

    from typer.testing import CliRunner

    from lokf.cli import app
    from lokf.parse import parse_concept_text
    from lokf.registry import Registry, entry_for_bundle
    from lokf.registry_mcp import RegistryTools
    from lokf.store import GraphStore

    schema = FIXTURES / "domain-vocabulary" / "names-a-slot-like-a-prefix.yaml"
    base = "https://example.org/kb/"
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "index.md").write_text(f"---\nbase_iri: {base}\ntitle: KB\n---\n")
    (kb / "ext.md").write_text(
        "---\ntype: Extension\ntitle: An extension\nsources:\n"
        "  - id: schema:Book\n    resource: https://example.org/book\n---\nA claim.[^schema:Book]\n")
    out = tmp_path / "site"
    result = CliRunner().invoke(app, ["export", str(kb), "-d", str(out), "--schema", str(schema)])
    assert result.exit_code == 0, result.output
    exported = json.loads((out / "concepts.jsonld").read_text(encoding="utf-8"))
    assert exported["@graph"][0]["sources"] == [
        {"id": "http://schema.org/Book", "resource": "https://example.org/book", "footnote": "schema:Book"}]
    reg = Registry(path=tmp_path / "lokf-registry.yaml", title="KB")
    reg.add(entry_for_bundle(kb))
    reg.repos[0].path = None
    reg.repos[0].source_base = ""
    reg.repos[0].distribution = {"concepts": str(out / "concepts.jsonld")}
    tools = RegistryTools(reg, GraphStore.from_registry(reg))
    try:
        doc = tools.read_document(base + "ext")
    finally:
        tools.close()
    assert doc["read_from"] == "concepts.jsonld", doc
    parsed = parse_concept_text(doc["markdown"], doc["path"])
    assert parsed["sources"] == [{"id": "schema:Book", "resource": "https://example.org/book"}]
    assert "[^schema:Book]" in parsed["body"]

def test_replacement_slot_and_enum(vocab):
    assert vocab.relation_slots["isReplacedBy"].uri == "http://purl.org/dc/terms/isReplacedBy"
    assert vocab.relation_types["isReplacedBy"].is_slot
    assert load_schema()["slots"]["isReplacedBy"]["multivalued"] is True


def test_packaged_validation_artifacts_match_published_files():
    from importlib.resources import files
    for name in ("lokf.schema.json", "lokf.shacl.ttl"):
        assert (files("lokf") / "data" / name).read_bytes() == (ROOT / name).read_bytes()


# -- required where used: `by` on provenance events ------------------------------
def test_by_is_required_by_the_event_classes_not_the_slot():
    """`by` is required on a generation or verification event by `slot_usage`,
    so a class that shares the slot can leave it optional."""
    from lokf import datamodel as dm

    schema = load_schema()
    assert "required" not in schema["slots"]["by"]
    for event in ("Generation", "Revision", "Verification", "Refutation"):
        assert schema["classes"][event]["slot_usage"]["by"]["required"] is True
    with pytest.raises(ValueError):
        dm.Verification(at="2026-01-01T00:00:00Z")
    with pytest.raises(ValueError):
        dm.Verification(by="team:analytics")
    with pytest.raises(ValueError):
        dm.Revision(at="2026-01-01T00:00:00Z")
    with pytest.raises(ValueError):
        dm.Refutation(by="human:x", at="2026-01-01T00:00:00Z")  # no reason


# -- materials left out on purpose: exclusions ----------------------------------
def test_exclusions_are_a_sibling_of_sources_under_lokf(vocab):
    """`exclusions` projects under lokf:excludes, never schema:isBasedOn; each
    entry needs a resource and a reason, and `by` is optional."""
    schema = load_schema()
    slots, concept = schema["slots"], schema["classes"]["Concept"]["slots"]
    assert concept.index("exclusions") == concept.index("sources") + 1
    assert slots["exclusions"]["slot_uri"] == "lokf:excludes"
    assert slots["exclusions"]["range"] == "Exclusion"
    assert "required" not in slots["exclusions"]
    exclusion = schema["classes"]["Exclusion"]
    assert exclusion["class_uri"] == "lokf:Exclusion"
    assert exclusion["slots"] == ["resource", "reason", "by"]
    assert exclusion["slot_usage"]["resource"]["required"] is True
    assert exclusion["slot_usage"]["reason"]["required"] is True
    assert slots["reason"]["slot_uri"] == "lokf:reason"
    # `reason` is required where it is used, not on the slot, so a domain
    # slot of the same name is not made required.
    assert "required" not in slots["reason"]


def test_the_generated_datamodel_agrees_on_what_is_required():
    """gen-python reads `required` from the slot, not a `false` override, so
    the generated classes are checked, not only the YAML."""
    from lokf import datamodel as dm

    dm.Exclusion(resource="tests", reason="behavioural tests")  # `by` optional
    with pytest.raises(ValueError):
        dm.Exclusion(resource="tests")


# -- a distribution's checksum and size (DCAT 3) -----------------------------
def test_distribution_checksum_follows_dcat_3(vocab):
    """`checksum` is DCAT 3's spdx:checksum to an spdx:Checksum node, and
    `byte_size` is dcat:byteSize; both optional."""
    schema = load_schema()
    slots = schema["slots"]
    assert schema["classes"]["Distribution"]["slots"][-2:] == ["checksum", "byte_size"]
    assert slots["checksum"]["slot_uri"] == "spdx:checksum"
    assert slots["checksum"]["range"] == "Checksum"
    assert slots["byte_size"]["slot_uri"] == "dcat:byteSize"
    assert schema["types"]["NonNegativeInteger"]["uri"] == "xsd:nonNegativeInteger"
    assert slots["byte_size"]["range"] == "NonNegativeInteger"
    assert schema["types"]["HexBinary"]["uri"] == "xsd:hexBinary"
    assert slots["checksum_value"]["range"] == "HexBinary"
    checksum = schema["classes"]["Checksum"]
    assert checksum["class_uri"] == "spdx:Checksum"
    assert checksum["slots"] == ["algorithm", "checksum_value"]
    assert slots["algorithm"]["slot_uri"] == "spdx:algorithm"
    assert slots["checksum_value"]["slot_uri"] == "spdx:checksumValue"
    # Required only inside a Checksum, so a domain vocabulary's own slot of
    # the same name is not made required.
    for name in ("checksum", "byte_size", "algorithm", "checksum_value"):
        assert "required" not in slots[name], name
    assert checksum["slot_usage"]["algorithm"]["required"] is True
    assert checksum["slot_usage"]["checksum_value"]["required"] is True
    meaning = schema["enums"]["ChecksumAlgorithm"]["permissible_values"]["sha256"]["meaning"]
    assert vocab.expand(meaning) == "http://spdx.org/rdf/terms#checksumAlgorithm_sha256"


def test_checksum_value_is_a_whole_lowercase_hex_digest():
    import re

    pattern = load_schema()["slots"]["checksum_value"]["pattern"]
    for length in (32, 40, 56, 64, 96, 128):
        assert re.fullmatch(pattern, "e" * length), length
    for value in ["E6A8030D" * 8, "sha256:" + "e" * 64, "e6 a8", "", "e" * 63, "e" * 65]:
        assert not re.fullmatch(pattern, value), f"{value!r} should not match {pattern!r}"


def test_the_scoped_algorithm_names_match_the_enum():
    from lokf.schema import _CHECKSUM_ALGORITHMS

    values = load_schema()["enums"]["ChecksumAlgorithm"]["permissible_values"]
    assert set(_CHECKSUM_ALGORITHMS) == set(values)
    for name, value in values.items():
        assert value["meaning"] == f"spdx:checksumAlgorithm_{name}" and value["description"], name


def test_a_digest_must_be_as_long_as_its_algorithm_makes_it(tmp_path):
    from typer.testing import CliRunner

    from lokf.cli import app

    (tmp_path / "index.md").write_text("---\nbase_iri: https://ex.org/kb/\n---\n", encoding="utf-8")

    def release(algorithm, digits):
        (tmp_path / "r.md").write_text(
            "---\ntype: Dataset\ntitle: R\ndistribution:\n  - access_url: https://ex.org/r.zip\n"
            f"    checksum:\n      algorithm: {algorithm}\n      checksum_value: {'e' * digits}\n---\n",
            encoding="utf-8",
        )
        return CliRunner().invoke(app, ["validate", str(tmp_path)]).exit_code

    assert release("sha256", 64) == 0 and release("md5", 32) == 0 and release("sha512", 128) == 0
    assert release("sha256", 32) == 1 and release("md5", 64) == 1


@pytest.mark.parametrize("namespace", ["https://example.org/domain/", "http://spdx.org/rdf/terms#"])
def test_algorithm_coercion_respects_the_property_iri(namespace):
    from lokf.schema import authoring_context
    from rdflib import Graph, URIRef, Literal
    import json

    original = {"custom": namespace, "algorithm": {"@id": "custom:algorithm"}}
    context = authoring_context(original)
    graph = Graph().parse(data=json.dumps({"@context": context, "@id": "urn:example",
                                          "algorithm": "sha256"}), format="json-ld")
    expected = (URIRef("http://spdx.org/rdf/terms#checksumAlgorithm_sha256")
                if namespace == "http://spdx.org/rdf/terms#" else Literal("sha256"))
    assert (URIRef("urn:example"), URIRef(namespace + "algorithm"), expected) in graph
    assert original["algorithm"] == {"@id": "custom:algorithm"}


def test_distribution_byte_size_is_an_integer_in_generated_sql():
    import sqlite3
    from pathlib import Path

    connection = sqlite3.connect(":memory:")
    connection.executescript((Path(__file__).resolve().parents[1] / "lokf.sql").read_text())
    columns = {row[1]: row[2] for row in connection.execute('PRAGMA table_info("Distribution")')}
    assert columns["byte_size"] == "INTEGER"
    connection.close()


@pytest.mark.parametrize(
    "name, title",
    [
        ("DataStage", "Data stage"),
        ("isPartOf", "Is part of"),
        ("processing_step", "Processing step"),
        ("URLField", "URL field"),
        ("SAA", "SAA"),
        ("taughtBy", "Taught by"),
    ],
)
def test_humanize_reads_a_schema_name_as_words(name, title):
    assert humanize(name) == title


LABELLED = yaml.safe_load(
    """
    classes:
      Concept: {slots: [title]}
      Course:
        is_a: Concept
        title: Course of study
        description: A taught course.
        slots: [title, taughtBy, credits, level, syllabus, prerequisite, cites]
        attributes:
          code: {description: The course code.}
      Syllabus: {}
      Teacher: {is_a: Concept, slots: [teaches]}
    slots:
      title: {}
      taughtBy:
        range: Concept
        multivalued: true
        slot_uri: ex:taughtBy
        annotations: {inverse_title: Teaches}
      teaches: {range: Concept, multivalued: true, slot_uri: ex:teaches, inverse: taughtBy}
      prerequisite:
        title: Prerequisite
        range: Concept
        multivalued: true
        slot_uri: ex:prerequisite
        annotations: {inverse_title: {tag: inverse_title, value: Prerequisite for}}
      cites: {range: Concept, multivalued: true, slot_uri: ex:cites, description: A cited work.}
      credits: {range: integer, title: Credit points}
      level: {range: Level, multivalued: true}
      syllabus: {range: Syllabus}
    enums:
      Level: {permissible_values: {intro: {}, advanced: {}}}
    """
)


def test_type_label_takes_the_class_title_else_its_name_as_words():
    vocab = Vocabulary(LABELLED)
    assert vocab.type_label("Course") == {"title": "Course of study", "description": "A taught course."}
    assert vocab.type_label("Teacher") == {"title": "Teacher"}
    # a type no class declares is a plain Concept, still named readably
    assert vocab.type_label("ReadingList") == {"title": "Reading list"}


def test_relation_label_reads_both_ways_when_the_schema_says_how():
    vocab = Vocabulary(LABELLED)
    assert vocab.relation_label("taughtBy") == {"title": "Taught by", "inverse_title": "Teaches"}
    # the annotation's expanded {tag, value} spelling reads the same
    assert vocab.relation_label("prerequisite") == {
        "title": "Prerequisite", "inverse_title": "Prerequisite for",
    }
    # a LinkML `inverse` lends the other slot's name
    assert vocab.relation_label("teaches") == {"title": "Teaches", "inverse_title": "Taught by"}
    # with neither, there is no inverse title to guess at
    assert vocab.relation_label("cites") == {"title": "Cites", "description": "A cited work."}


def test_fields_are_a_types_own_value_slots_in_declared_order():
    """Concept's slots, relations and class-ranged slots are left out."""
    assert Vocabulary(LABELLED).fields("Course") == [
        {"name": "credits", "title": "Credit points"},
        {"name": "level", "title": "Level", "multivalued": True},
        {"name": "code", "title": "Code", "description": "The course code."},
    ]
    assert Vocabulary(LABELLED).fields("Teacher") == []
    assert Vocabulary(LABELLED).fields("ReadingList") == []


def test_every_core_relation_reads_in_both_directions(vocab):
    """A new core relation needs an `inverse_title`, or its backlinks on a
    generated site would read as if they pointed the other way."""
    names = [*vocab.relation_slots, *vocab.relation_types]
    assert [n for n in names if "inverse_title" not in vocab.relation_label(n)] == []
