"""An MCP stdio server that exposes the LOKF toolkit to agents.

LOKF is a semantic profile of the Open Knowledge Framework: a knowledge base
is a *bundle* of markdown *concepts* (frontmatter + prose) that projects to
RDF and is queryable with SPARQL. The tools here let an agent list and inspect
concepts, run SPARQL, convert markdown to RDF, propose typed relations from
prose links, read the relation vocabulary, validate and summarize a bundle. Point tools
at a bundle directory (e.g. ``examples/acme-knowledge``) unless noted.
"""
from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from lokf.validation import ValidationResult


def _version() -> str:
    """The installed package version, for the MCP `serverInfo` block.

    MCPServer defaults `version` to "", so without this a client sees a blank
    version and cannot tell which lokf it is talking to.
    """
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("lokf")
    except PackageNotFoundError:  # running from a source tree, not installed
        return "0+unknown"

_INSTRUCTIONS = (
    "LOKF is a semantic profile of the Open Knowledge Framework (OKF). A "
    "knowledge base is a bundle of markdown concepts (YAML frontmatter + "
    "prose) that projects to RDF and is queryable with SPARQL. Use "
    "list_concepts/describe_concept to explore a bundle, sparql_query to ask "
    "questions of its graph (schema prefixes lokf/schema/prov/dcterms/skos/"
    "foaf/rdf/rdfs/owl/xsd/dcat are preset), convert to serialize markdown to "
    "RDF, propose_relations to mine typed relations from prose links, "
    "get_vocabulary to read the relation vocabulary, and bundle_summary for a "
    "quick orientation. Use validate_bundle to check authored knowledge. Pass a bundle directory as the bundle/source argument."
)

server = MCPServer("lokf", instructions=_INSTRUCTIONS, version=_version())


def _schema(path: str):
    """The domain vocabulary the project around *path* declares in its
    pyproject.toml, or None: the same default the CLI applies, so an agent
    and a person see one graph."""
    from lokf.schema import project_schema

    return project_schema(path)


@server.tool()
def list_concepts(bundle: str) -> list[dict]:
    """List every concept as {concept_id, type, title, iri, status, trust_tier}.

    ``bundle`` is a LOKF bundle directory. A fast index of what the knowledge
    base contains — including each concept's OKF v0.3 lifecycle status and
    derived trust tier — use describe_concept for the full record of any one.
    """
    from lokf import trust
    from lokf.model import load_bundle

    b = load_bundle(bundle)
    return [
        {
            "concept_id": c.concept_id,
            "type": c.type,
            "title": c.title,
            "iri": b.iri(c),
            "status": trust.effective_status(c.data),
            "trust_tier": trust.trust_tier(c.data),
        }
        for c in b.concepts
    ]


@server.tool()
def describe_concept(bundle: str, concept_id: str) -> dict:
    """Describe one concept: {iri, type, title, body, frontmatter, turtle}.

    ``concept_id`` is a bundle-relative id (e.g. ``metrics/weekly-active-users``,
    with or without ``.md``). ``turtle`` is the concept's RDF projection.
    For an Attested Computation, ``computation`` describes the definition
    and whether the declared contract makes it eligible for attestation.
    Returns {error: ...} if no concept matches.
    """
    from lokf import rdf, trust
    from lokf.computation import describe_computation
    from lokf.model import load_bundle

    b = load_bundle(bundle)
    wanted = concept_id.removesuffix(".md")
    concept = next((c for c in b.concepts if c.concept_id == wanted), None)
    if concept is None:
        return {"error": f"concept {concept_id!r} not found in {bundle}"}
    result = {
        "iri": b.iri(concept),
        "type": concept.type,
        "title": concept.title,
        "body": concept.body,
        "frontmatter": concept.data,
        "trust": trust.trust_summary(concept.data),
        "turtle": rdf.serialize(concept.path, "ttl", schema=_schema(bundle)),
    }
    computation = describe_computation(b, concept)
    if computation is not None:
        result["computation"] = computation
    return result


@server.tool()
def sparql_query(bundle: str, query: str) -> dict:
    """Run a SPARQL query over a bundle's in-memory graph.

    Schema prefixes (lokf/schema/prov/dcterms/skos/foaf/rdf/rdfs/owl/xsd/dcat)
    are preset, so queries need no PREFIX block. SELECT returns
    {columns: [...], rows: [{...}]}; ASK returns {boolean: bool};
    CONSTRUCT/DESCRIBE returns {turtle: '...'}. Returns {error: ...} on a bad
    query.
    """
    from lokf.store import GraphStore, query_form

    form = query_form(query)
    try:
        store = GraphStore.from_bundle(bundle, schema=_schema(bundle))
        if form in ("construct", "describe"):
            return {"turtle": store.construct(query, fmt="ttl")}
        if form == "ask":
            return {"boolean": store.ask(query)}
        rows = store.select(query)
        columns = list(dict.fromkeys(k for row in rows for k in row))
        return {"columns": columns, "rows": rows}
    except Exception as exc:  # noqa: BLE001 — surface SPARQL errors to the agent
        return {"error": f"query failed: {exc}"}


@server.tool()
def convert(source: str, format: str = "ttl") -> dict:
    """Convert LOKF markdown to RDF: {format, rdf}.

    ``source`` is a concept .md file or a bundle directory; ``format`` is one
    of ttl | nt | jsonld | xml | n3 | trig. Returns {error: ...} for a bad
    format.
    """
    from lokf import rdf

    try:
        data = rdf.serialize(source, format, schema=_schema(source))
    except ValueError as exc:
        return {"error": str(exc)}
    return {"format": format, "rdf": data}


@server.tool()
def propose_relations(
    bundle: str, min_confidence: float = 0.0, apply: bool = False,
    schema: str | None = None,
) -> list[dict]:
    """Propose typed relations from the markdown links in concept prose.

    Each proposal is {source, link_text, target, predicate, curie, confidence,
    rationale}. Proposals below ``min_confidence`` are dropped. When ``apply``
    is True the accepted proposals are written into the source files'
    frontmatter and each carries an ``applied`` flag.
    Resolve the bundle's declared vocabulary, or use an explicit ``schema``.
    """
    from lokf.model import load_bundle
    from lokf.propose import apply as apply_proposals
    from lokf.propose import propose, proposal_row
    from lokf.schema import discover_vocabulary

    vocab, _ = discover_vocabulary(bundle, schema)
    b = load_bundle(bundle)
    proposals = [
        p
        for p in propose(b, vocab)
        if p.confidence >= min_confidence
    ]
    applied_ids: set[int] | None = None
    if apply:
        applied_ids = {
            id(p) for p in apply_proposals(proposals, min_confidence=min_confidence)
        }
    return [proposal_row(p, applied_ids) for p in proposals]


@server.tool()
def get_vocabulary(
    all: bool = False, bundle: str | None = None, schema: str | None = None,
    include_metadata: bool = False,
) -> dict:
    """Return the LOKF vocabulary: {classes, relations} by default.

    ``classes`` maps class name -> CURIE. ``relations`` is a list of
    {name, curie, uri, frontmatter_key, description}, where ``frontmatter_key``
    is True when the relation can be asserted as a frontmatter slot (else it is
    used via a ``relations:`` entry).

    Pass ``all=True`` for the full schema reference instead: every class,
    frontmatter slot, and value enum with its own description (see
    ``Vocabulary.manifest()``) - the same data as ``lokf vocab --all --json``.
    ``bundle`` anchors project discovery; ``schema`` overrides it. With neither,
    retain the legacy cwd/core vocabulary. ``include_metadata`` adds
    ``schema_metadata`` with a content/import identity (not a bundle revision).
    A live remote import yields complete=False and revision=None.
    """
    from lokf.schema import discover_vocabulary

    v, metadata = discover_vocabulary(bundle, schema, include_metadata=include_metadata)
    if all:
        result = v.manifest()
    else:
        result = {"classes": dict(v.classes), "relations": [r.as_row() for r in v.relations()]}
    if include_metadata:
        result["schema_metadata"] = metadata
    return result


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def validate_bundle(
    bundle: str, schema: str | None = None, check_ids: bool = False, check_refs: bool = False,
    check_resources: bool = False, check_excerpts: bool = False, shacl: bool = False,
    root: str | None = None, max_diagnostics: int = 50, strict: bool = False,
) -> ValidationResult:
    """Validate a local bundle and return its verdict, checks, coverage and located diagnostics.

    Flags match the validate CLI. Request shacl to check RDF ranges, check_refs for local
    target existence, check_excerpts to compare quotes with local resources, and strict to fail
    on content warnings such as one source id with different excerpts. An incomplete
    verdict means validation could not finish. max_diagnostics (1–100) limits the displayed
    findings; diagnostic_count and the verdict cover every finding. A live bundle has no
    source revision. Validation reads the bundle without authorizing or publishing changes.
    """
    from lokf.validation import validate_bundle as validate

    return validate(bundle, schema=schema, check_ids=check_ids, check_refs=check_refs,
                    check_resources=check_resources, check_excerpts=check_excerpts, shacl=shacl,
                    root=root, strict=strict, max_diagnostics=max_diagnostics).as_dict()


@server.tool()
def bundle_summary(bundle: str) -> dict:
    """Summarize a bundle for quick orientation.

    Returns {concept_count, types, triple_count, relation_edge_count,
    trust_tiers, stale_count}: the number of concepts, a per-type count, the
    size of the RDF projection, the number of typed-relation edges between
    concepts, a per-trust-tier count (OKF v0.2 §5.3), and how many concepts
    are past their ``stale_after`` date.
    """
    from lokf import trust
    from lokf.export import to_cytoscape
    from lokf.model import load_bundle
    from lokf.schema import projection_schema, vocabulary
    from lokf.store import GraphStore

    schema = projection_schema(_schema(bundle))
    b = load_bundle(bundle)
    types: dict[str, int] = {}
    tiers: dict[str, int] = {}
    stale = 0
    for c in b.concepts:
        types[c.type] = types.get(c.type, 0) + 1
        tier = trust.trust_tier(c.data)
        tiers[tier] = tiers.get(tier, 0) + 1
        stale += trust.is_stale(c.data)
    edges = to_cytoscape(b, vocabulary(schema))["edges"]
    return {
        "concept_count": len(b.concepts),
        "types": types,
        # Reuse the already-loaded bundle instead of re-reading it from disk.
        "triple_count": len(GraphStore.from_graph(b.graph(schema=schema))),
        "relation_edge_count": len(edges),
        "trust_tiers": tiers,
        "stale_count": stale,
    }


def main() -> None:
    """Run the LOKF MCP server over stdio."""
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
