"""MCP tools for a local client or a single read-only bundle.

LOKF is a semantic profile of the Open Knowledge Framework: a knowledge base
is a *bundle* of markdown *concepts* (frontmatter + prose) that projects to
RDF and is queryable with SPARQL. The tools here let an agent list and inspect
concepts, run SPARQL, convert markdown to RDF, propose typed relations from
prose links, read the relation vocabulary, validate and summarize a bundle. Point tools
at a bundle directory (e.g. ``examples/acme-knowledge``) unless noted.
"""
from __future__ import annotations

from collections import deque
from functools import wraps
from hashlib import sha256
from itertools import islice
from pathlib import Path
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from mcp_types import SERVER_INFO_META_KEY
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import Field, TypeAdapter, ValidationError

from lokf import mcp_pages as pages
from lokf.validation import MAX_DIAGNOSTICS, ValidationResult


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


_READ_BYTES = TypeAdapter(Annotated[int, Field(ge=pages.MIN_BYTES)])
_READ_SELECTORS = {"cursor", "snapshot", "member", "paginate", "limit", "max_bytes"}


class ReadServer(MCPServer):
    """Apply the same read limits on stdio and Streamable HTTP."""

    max_response_bytes = pages.RESPONSE_BYTES
    max_rows = pages.ROWS_MAX
    max_triples = pages.TRIPLES_MAX

    async def call_tool(self, name, arguments, context=None):
        # The SDK ignores extra arguments and can decode the string "null"
        # as an absent selector. Neither should silently start a new read.
        if "next_cursor" in arguments or "nextCursor" in arguments:
            raise ToolError("Pass next_cursor as cursor to continue a read.")
        selectors = _READ_SELECTORS.intersection(arguments)
        if selectors:
            schema = next((t.input_schema for t in await self.list_tools() if t.name == name), {})
            fields = schema.get("properties", {})
            unsupported = selectors.difference(fields)
            if unsupported:
                raise ToolError("Unsupported read selectors: " + ", ".join(sorted(unsupported)))
            for key in sorted(selectors):
                value = arguments[key]
                if isinstance(value, str) and value.strip() == "null":
                    raise ToolError(f"Invalid {key}. Omit it or supply the original value.")

        # A committed operation and its recovery receipt are indivisible.
        if name in ("apply_changes", "inspect_operation"):
            return await super().call_tool(name, arguments, context)

        limit = self.max_response_bytes
        requested = arguments.get("max_bytes")
        if requested is not None:
            # The SDK also accepts integer-valued floats and numeric strings.
            # Apply the same bound to failures before dispatching the tool.
            try:
                limit = min(limit, _READ_BYTES.validate_python(requested))
            except ValidationError:
                raise ToolError(f"max_bytes must be an integer of at least {pages.MIN_BYTES}") from None
        modern = context is not None and context.protocol_version in MODERN_PROTOCOL_VERSIONS
        limits = pages.ReadLimits(
            limit, self.max_rows, self.max_triples,
            result_meta={SERVER_INFO_META_KEY: self._lowlevel_server.server_info_stamp} if modern else None,
            ascii_only=modern and context.headers is not None,
        )
        token = pages.read_limits.set(limits)
        try:
            result = await super().call_tool(name, arguments, context)
        except ToolError as exc:
            if isinstance(exc.__cause__, pages.PageError):
                raise ToolError(str(exc.__cause__)) from exc
            failure = CallToolResult(content=[TextContent(type="text", text=str(exc))], is_error=True)
            if pages.encoded_size(failure) <= limit:
                raise
            raise ToolError("Tool error exceeds the response budget. Narrow the request.") from None
        finally:
            pages.read_limits.reset(token)
        if pages.encoded_size(result, limits) > limit:
            hint = "Narrow the request or raise --max-response-bytes."
            if name == "list_concepts":
                hint = "Use list_concepts_page."
            if self.name == "lokf-snapshots" and name == "read_document":
                hint = "Use read_document_chunk."
            raise ToolError(f"Result exceeds the response budget. {hint}")
        return result


server = ReadServer("lokf", instructions=_INSTRUCTIONS, version=_version())


def _schema(path: str):
    """The domain vocabulary the project around *path* declares in its
    pyproject.toml, or None: the same default the CLI applies, so an agent
    and a person see one graph."""
    from lokf.schema import project_schema

    return project_schema(path)


def _concept_row(reader, c):
    from lokf import trust

    return {
        "concept_id": c.concept_id,
        "type": c.type,
        "title": c.title,
        "iri": reader.iri(c),
        "status": trust.effective_status(c.data),
        "trust_tier": trust.trust_tier(c.data),
    }


@server.tool()
def list_concepts(bundle: str) -> list[dict]:
    """List every concept as {concept_id, type, title, iri, status, trust_tier}.

    Use list_concepts_page for large bundles and describe_concept for a full record.
    """
    from lokf.model import _ConceptReader

    reader = _ConceptReader(Path(bundle))
    limits = pages.read_limits.get()
    rows, cut = pages.take((_concept_row(reader, c) for c in reader.iter_concepts()), limits.max_rows,
                           limits.max_bytes, weight=lambda row: len(pages.to_json(row)))
    if cut:
        raise ToolError("Index exceeds the read limit. Use list_concepts_page.")
    return rows


@server.tool()
def list_concepts_page(bundle: str, limit: int = 200, cursor: str | None = None,
                       max_bytes: int | None = None) -> dict[str, object]:
    """Read up to limit concepts within the server's row cap. Pass next_cursor as cursor
    with the same bundle. An edit invalidates the cursor. max_bytes can lower
    the server's response budget."""
    from lokf.parse import DocumentEncodingError, DocumentError

    cap = pages.budget(max_bytes)
    try:
        root = Path(bundle).resolve()
        return _index_page(root, limit, cursor, cap)
    except DocumentError as exc:
        # A first page parsed the whole index successfully. A newly invalid
        # document invalidates a continuation wherever it falls in the scan.
        if cursor is not None:
            raise pages.PageError("Invalid or stale cursor. Restart the read.") from exc
        issue = "Invalid UTF-8" if isinstance(exc, DocumentEncodingError) else "Invalid frontmatter"
        name = Path(exc.where).relative_to(root).as_posix()
        raise ToolError(f"{issue} in {ascii(name)[:160]}. Correct the document and retry.") from exc
    except OSError as exc:
        raise ToolError("Bundle input unavailable. Check file access and retry.") from exc


def _index_page(root, limit, cursor, cap):
    from lokf.model import RESERVED, Bundle, _iter_concepts, _read_index, bundle_markdown_files
    from lokf.parse import DocumentEncodingError

    start = pages.offset(cursor)
    digest = sha256()

    def fingerprint(path):
        raw = path.read_bytes()
        digest.update(pages.to_json([path.relative_to(root).as_posix(), sha256(raw).hexdigest()]))
        return raw

    def read(path):
        # Match the bundle reader's universal newlines, hashing the exact input.
        try:
            return fingerprint(path).decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        except UnicodeDecodeError as exc:
            raise DocumentEncodingError(str(path), "Markdown must be encoded as UTF-8.") from exc

    files = bundle_markdown_files(root)
    reader = Bundle(root, _read_index(root, root / "index.md" in files, read), [])
    paths = (p for p in files if p.name not in RESERVED)
    for path in islice(paths, start):
        fingerprint(path)

    def indexed():
        # A Markdown file may be prose without a concept. Resume at the
        # actual file position, including any skipped files.
        for i, path in enumerate(paths, start + 1):
            for c in _iter_concepts(root, reader.meta, [path], read=read):
                yield i, _concept_row(reader, c)

    rows = indexed()
    batch, cut = pages.take(rows, pages.read_limits.get().rows(limit), cap,
                            weight=lambda item: len(pages.to_json(item[1])))
    # Validate all inputs on the first scan. Later pages still hash the
    # whole listing, but need only parse the requested range.
    if cursor is None:
        deque(rows, maxlen=0)
    else:
        for path in paths:
            fingerprint(path)
    revision = digest.hexdigest()
    scope = ("list", str(root), revision)
    if cursor is not None:
        pages.position(cursor, scope)

    def render(items, reason):
        data = {"revision": revision, "concepts": [row for _, row in items], "truncated": bool(reason)}
        if reason:
            data["next_cursor"] = pages.cursor(scope, items[-1][0])
        return data

    return pages.fit(batch, cut, render, cap, structured=True)


@server.tool()
def describe_concept(bundle: str, concept_id: str) -> dict:
    """Describe one concept: {iri, type, title, body, frontmatter, turtle}.

    ``concept_id`` is a bundle-relative id (e.g. ``metrics/weekly-active-users``,
    with or without ``.md``). ``turtle`` is the concept's RDF projection.
    For an Attested Computation, ``computation`` describes the definition
    and whether the declared contract makes it eligible for attestation.
    Returns {error: ...} if no concept matches.
    """
    from lokf.model import load_bundle

    return _describe(load_bundle(bundle), concept_id, bundle)


def _describe(b, concept_id, local_path=None, *, project=None):
    from lokf import rdf, trust
    from lokf.computation import describe_computation

    wanted = concept_id.removesuffix(".md")
    concept = b.concept_at(wanted + ".md")
    if concept is None:
        return {"error": f"concept {concept_id!r} not found in {local_path or '.'}"}
    result = {
        "iri": b.iri(concept),
        "type": concept.type,
        "title": concept.title,
        "body": concept.body,
        "frontmatter": concept.data,
        "trust": trust.trust_summary(concept.data),
        "turtle": (rdf.serialize(concept.path, "ttl", schema=_schema(local_path)) if local_path is not None
                   else _concept_rdf(b, concept, "ttl", project)),
    }
    computation = describe_computation(b, concept)
    if computation is not None:
        result["computation"] = computation
    return result


def _concept_rdf(bundle, concept, fmt, project):
    """Project in the given bundle, without searching a file's ancestors for another root."""
    from lokf import rdf
    from lokf.schema import vocabulary

    graph = rdf.docs_to_graph([bundle.projected_doc(concept)], project.context,
                              base=bundle.projection_base, schema=project.inputs)
    return rdf.serialize_graph(graph, fmt, vocabulary(project.inputs).prefixes)


@server.tool()
def sparql_query(bundle: str, query: str, limit: int | None = None, max_bytes: int | None = None) -> dict:
    """Query a bundle with schema prefixes preset. SELECT returns columns and
    rows, ASK a boolean, CONSTRUCT/DESCRIBE Turtle. Pass limit or max_bytes
    for a preview within the server's row, triple and byte limits. Check
    truncated. Without either argument, an oversized answer is an error."""
    from lokf.store import GraphStore

    try:
        store = GraphStore.from_bundle(bundle, schema=_schema(bundle))
    except Exception as exc:
        return {"error": f"query failed: {exc}"}
    return pages.query_page(store, query, limit, max_bytes, toolkit=True)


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
    from lokf.schema import discover_vocabulary

    vocab, _ = discover_vocabulary(bundle, schema)
    return _propose(bundle, vocab, min_confidence, apply)


def _propose(bundle, vocab, min_confidence, apply=False):
    from lokf.model import load_bundle
    from lokf.propose import apply as apply_proposals
    from lokf.propose import propose, proposal_row

    b = load_bundle(bundle)
    proposals = [
        p
        for p in propose(b, vocab)
        if p.confidence >= min_confidence
    ]
    applied_ids: set[int] | None = None
    if apply:
        # A false applied flag is one byte longer than a true one. Check
        # the largest possible receipt before changing any source files.
        if pages.result_size([proposal_row(p, set()) for p in proposals]) > pages.read_limits.get().max_bytes:
            raise ToolError("Proposals exceed the response budget. Raise min_confidence before applying.")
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
    return _vocabulary(v, all, metadata)


def _vocabulary(v, all, metadata):
    if all:
        result = v.manifest()
    else:
        result = {"classes": dict(v.classes), "relations": [r.as_row() for r in v.relations()]}
    if metadata is not None:
        result["schema_metadata"] = metadata
    return result


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def validate_bundle(
    bundle: str, schema: str | None = None, check_ids: bool = False, check_refs: bool = False,
    check_resources: bool = False, check_excerpts: bool = False, shacl: bool = False,
    root: str | None = None, max_diagnostics: Annotated[int, Field(ge=1, le=MAX_DIAGNOSTICS)] = 50,
    strict: bool = False,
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

    report = validate(bundle, schema=schema, check_ids=check_ids, check_refs=check_refs,
                      check_resources=check_resources, check_excerpts=check_excerpts, shacl=shacl,
                      root=root, strict=strict, max_diagnostics=max_diagnostics)
    return _validation(report.as_dict())


def _validation(report):
    def render(items, reason):
        return {**report, "diagnostics": items, "omitted": report["diagnostic_count"] - len(items)}

    return pages.fit(report["diagnostics"], None, render, pages.read_limits.get().max_bytes,
                     structured=True, allow_empty=True)


@server.tool()
def bundle_summary(bundle: str) -> dict:
    """Summarize a bundle for quick orientation.

    Returns {concept_count, types, triple_count, relation_edge_count,
    trust_tiers, stale_count}: the number of concepts, a per-type count, the
    size of the RDF projection, the number of typed-relation edges between
    concepts, a per-trust-tier count (OKF v0.2 §5.3), and how many concepts
    are past their ``stale_after`` date.
    """
    from lokf.model import load_bundle
    from lokf.schema import projection_schema

    schema = projection_schema(_schema(bundle))
    return _summary(load_bundle(bundle), schema)


def _summary(b, schema, context=None):
    from lokf import trust
    from lokf.export import to_cytoscape
    from lokf.schema import vocabulary

    types: dict[str, int] = {}
    tiers: dict[str, int] = {}
    stale = 0
    for c in b.concepts:
        types[c.type] = types.get(c.type, 0) + 1
        tier = trust.trust_tier(c.data)
        tiers[tier] = tiers.get(tier, 0) + 1
        stale += trust.is_stale(c.data)
    edge_count = len(to_cytoscape(b, vocabulary(schema))["edges"])
    return {
        "concept_count": len(b.concepts),
        "types": types,
        "triple_count": len(b.graph(context, schema=schema)),
        "relation_edge_count": edge_count,
        "trust_tiers": tiers,
        "stale_count": stale,
    }


def _check_selectors(args):
    """Reject unsupported selectors before touching the configured project."""
    if args.get("bundle") not in (None, ".") or args.get("schema") is not None or args.get("root") is not None:
        raise ToolError("Use '.' for the configured bundle and omit schema and root")
    if args.get("apply"):
        raise ToolError("This bundle is read-only. Submit edits to a managed writer.")


def _read(fn, args, project, root):
    """Execute against the checked schema bytes, including all local imports."""
    from lokf import rdf
    from lokf.model import _ConceptReader, load_bundle
    from lokf.schema import vocabulary
    from lokf.store import GraphStore
    from lokf.validation import _validate_bundle

    bundle, inputs = project.root, project.inputs
    if fn is list_concepts:
        return list_concepts(str(bundle))
    if fn is list_concepts_page:
        args["bundle"] = str(bundle)
        return list_concepts_page(**args)
    if fn is get_vocabulary:
        metadata = inputs.metadata() if args["include_metadata"] else None
        return _vocabulary(vocabulary(inputs), args["all"], metadata)
    if fn is propose_relations:
        return _propose(bundle, vocabulary(inputs), args["min_confidence"])

    if fn is validate_bundle:
        args["bundle"] = bundle
        if args["check_resources"] or args["check_excerpts"]:
            args["root"] = root
        report, _, _ = _validate_bundle(**args, project=project)
        result = report.as_dict()
        for item in result["diagnostics"]:
            item["message"] = item["message"].replace(str(root), ".")
        return _validation(result)

    if fn is describe_concept:
        return _describe(_ConceptReader(bundle), args["concept_id"], project=project)
    if fn is convert and args["source"] != ".":
        kb = _ConceptReader(bundle)
        concept = kb.concept_at(args["source"])
        if concept is None:
            raise ToolError("Expected a visible concept path relative to the configured bundle")
        fmt = args["format"]
        return {"format": fmt, "rdf": _concept_rdf(kb, concept, fmt, project)}

    kb = load_bundle(bundle)
    if fn is bundle_summary:
        return _summary(kb, inputs, project.context)
    graph = kb.graph(project.context, schema=inputs)
    prefixes = vocabulary(inputs).prefixes
    if fn is sparql_query:
        return pages.query_page(GraphStore.from_graph(graph, prefixes=prefixes), args["query"],
                                args["limit"], args["max_bytes"], toolkit=True)
    if fn is convert:
        fmt = args["format"]
        return {"format": fmt, "rdf": rdf.serialize_graph(graph, fmt, prefixes)}
    raise ToolError("Unknown bundle tool")


def build_server(bundle: Path, *, root: Path | None = None):
    """Bind the toolkit to one operator-selected project. Never register the local server over HTTP."""
    from lokf.schema import _PinnedProject, schema_path
    from lokf.schema_sources import capture

    bundle = bundle.resolve(strict=True)
    root = root.resolve(strict=True) if root else bundle
    if not bundle.is_dir() or not bundle.is_relative_to(root):
        raise ValueError("The bundle must be a directory under the project root")

    # The installed core and its LinkML dependencies are trusted independently
    # of this project's local imports. A live import cannot be pinned.
    core = capture(schema_path())
    trusted = {Path(source.path) for source in core.sources}

    def check_path(path):
        if not path.is_relative_to(root) and path not in trusted:
            raise ValueError("The project schema or an import is outside --root")

    project = _PinnedProject.capture(bundle, check_domain_path=check_path)
    scoped = ReadServer("lokf", version=_version(), instructions=(
        "Read one LOKF bundle. Use '.' for bundle and for whole-bundle conversion, or give convert "
        "an exact bundle-relative concept path ending in .md. The server selects the schema and "
        "resource root. Relations are proposals only. Use the managed writer to publish edits."
    ))

    def expose(fn):
        @wraps(fn)
        def call(**args):
            _check_selectors(args)
            if fn is convert:
                from lokf.rdf import _rdflib_format

                try:
                    _rdflib_format(args["format"])
                except ValueError as exc:
                    return {"error": str(exc)}
            try:
                if (bundle.resolve(strict=True) != bundle or root.resolve(strict=True) != root
                        or not project.unchanged()):
                    raise ToolError("The project changed. Restart the server to adopt it.")
                return _read(fn, args, project, root)
            except (ToolError, pages.PageError):
                raise
            except Exception as exc:
                raise ToolError("Could not read the configured bundle") from exc

        if fn is propose_relations:
            call.__doc__ = "Suggest typed relations from prose links. Leave apply false and omit schema."
        elif fn is get_vocabulary:
            call.__doc__ = "Read the configured project's vocabulary. Omit schema and use '.' for the bundle."
        scoped.tool(annotations=ToolAnnotations(read_only_hint=True))(call)

    for fn in (list_concepts, list_concepts_page, describe_concept, sparql_query, convert, propose_relations,
               get_vocabulary, validate_bundle, bundle_summary):
        expose(fn)
    return scoped


def main() -> None:
    """Run the LOKF MCP server over stdio."""
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
