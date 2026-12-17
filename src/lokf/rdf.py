"""Convert LOKF markdown (a single concept or a whole bundle) to RDF.

This is the engine behind ``lokf convert``. A concept file is lifted to
JSON-LD via the published context and parsed with rdflib, so it serializes to
any format rdflib supports.

    from lokf import rdf

    print(rdf.serialize("examples/acme-knowledge/metrics/weekly-active-users.md"))
    print(rdf.serialize("examples/acme-knowledge", fmt="nt"))
"""
from __future__ import annotations

import json
import os
import pathlib
import re
from urllib.parse import quote, urldefrag, urljoin

from lokf.parse import parse_concept, parse_index_text
from lokf.schema import SchemaSource, projection_schema, schema_context

# CLI/RDF short names -> the format rdflib understands.
FORMATS: dict[str, str] = {
    "ttl": "turtle",
    "turtle": "turtle",
    "nt": "nt",
    "ntriples": "nt",
    "n-triples": "nt",
    "jsonld": "json-ld",
    "json-ld": "json-ld",
    "xml": "xml",
    "rdfxml": "xml",
    "rdf": "xml",
    "n3": "n3",
    "trig": "trig",
}


def _rdflib_format(fmt: str) -> str:
    key = fmt.lower()
    if key not in FORMATS:
        raise ValueError(
            f"unknown format {fmt!r}; choose from {', '.join(sorted(FORMATS))}"
        )
    return FORMATS[key]


def _strip_context(obj):
    """Recursively drop any ``@context`` keys from concept data.

    Concepts get their meaning from the trusted published context attached to
    the wrapper; a concept that declares its own ``@context`` (e.g. a remote
    IRI in attacker-supplied frontmatter) would otherwise make the JSON-LD
    parser fetch that URL — an SSRF vector. Stripping it closes that.
    """
    if isinstance(obj, dict):
        return {k: _strip_context(v) for k, v in obj.items() if k != "@context"}
    if isinstance(obj, list):
        return [_strip_context(v) for v in obj]
    return obj


_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
# What a local source label keeps unencoded. `/` is not among them, so `//`
# never comes from a label.
_LABEL_SAFE = "?:@!$&'()*+,;=-._~"
#: The key under which `lokf export` keeps a local source id as authored beside
#: the node IRI; the file's context maps it to null.
FOOTNOTE_KEY = "footnote"


def context_prefixes(context=None) -> dict[str, str]:
    """The prefixes a JSON-LD context defines, by name. *context* is a
    mapping, a list of them, or None for the published context."""
    if context is None:
        from lokf.schema import load_context

        context = load_context()
    out: dict[str, str] = {}
    for part in context if isinstance(context, list) else [context]:
        if not isinstance(part, dict):
            continue
        part = part.get("@context", part)
        for term, value in part.items() if isinstance(part, dict) else ():
            if term.startswith("@") or ":" in term:
                continue
            if isinstance(value, str) and value[-1:] in ":/?#[]@":
                out[term] = value
            elif isinstance(value, dict) and value.get("@prefix") is True and isinstance(value.get("@id"), str):
                out[term] = value["@id"]
    return out


def shadowed_prefixes(declared: dict[str, str] | None, context=None) -> dict[str, str]:
    """The prefixes of *declared*, a schema's, that *context* no longer
    defines: a domain slot named like a prefix (a ``schema`` slot) takes that
    prefix's key, and JSON-LD then reads ``schema:Thing`` as an IRI with the
    scheme ``schema``."""
    defined = context_prefixes(context)
    return {name: iri for name, iri in (declared or {}).items() if name not in defined}


def projection_prefixes(context=None, declared: dict[str, str] | None = None) -> dict[str, str]:
    """The prefixes an id expands under in the projection: those *context*
    defines, and those of *declared* that a domain slot shadows in it."""
    return {**shadowed_prefixes(declared, context), **context_prefixes(context)}


def expand_shadowed(ref: str, shadowed: dict[str, str]) -> str:
    """*ref* written in full when it is a CURIE whose prefix is in *shadowed*."""
    prefix, sep, suffix = ref.partition(":")
    if sep and prefix in shadowed and not suffix.startswith("//"):
        return shadowed[prefix] + suffix
    return ref


def _names_node(ref: str, prefixes: dict[str, str]) -> bool:
    """Whether *ref* is a CURIE, blank node or absolute IRI, as JSON-LD reads it."""
    prefix, sep, suffix = ref.partition(":")
    return bool(sep) and (prefix in prefixes or prefix == "_" or bool(_SCHEME.match(ref)))


def _expand(ref: str, prefixes: dict[str, str], base: str | None) -> str:
    """*ref* expanded as JSON-LD expands an ``@id`` (prefix, absolute, relative)."""
    prefix, sep, suffix = ref.partition(":")
    if sep and prefix in prefixes and not suffix.startswith("//"):
        return prefixes[prefix] + suffix
    if sep and prefix == "_":
        return ref
    return urljoin(base or "", ref)


def _owner_prefix(concept: str) -> str:
    """What a local source label follows in its node IRI (SPEC §5.4)."""
    url, fragment = urldefrag(concept)
    return f"{url}#{fragment}//" if fragment else f"{url}#"


def source_node_iri(concept_iri: str | None, ref: str, base: str | None = None,
                    context=None, *, prefixes: dict[str, str] | None = None) -> str:
    """The IRI of the source node a ``sources[].id`` names (SPEC §5.4).

    A CURIE or absolute IRI names a shared node, expanded under *context*
    (default: the published one). Any other id is a label local to its
    concept: ``<concept IRI>#<id>``, or ``<concept IRI>//<id>`` when the
    concept IRI has a fragment already. The label is percent-encoded, ``/``
    included, so ``//`` never comes from a label, and a path-derived Concept
    ID has no empty segment, so ``//`` names no concept. A relative concept
    IRI gives a relative node IRI.

    Raises ``ValueError`` for an id that is not a valid IRI reference.
    """
    if prefixes is None:
        prefixes = context_prefixes(context)
    if _names_node(ref, prefixes):
        return _expand(ref, prefixes, base)
    if not concept_iri:
        return urljoin(base or "", ref)
    concept = _expand(concept_iri, prefixes, base)
    return _owner_prefix(concept) + quote(ref, safe=_LABEL_SAFE)


def with_source_nodes(docs: list[dict], base: str | None = None, context=None, *,
                      authored: str | None = None) -> list[dict]:
    """Copies of *docs* with each local ``sources[].id`` made absolute by
    :func:`source_node_iri` under *context*, since JSON-LD would resolve it
    against the document base. A blank or invalid id is left for JSON-LD to
    report. With *authored*, a rewritten entry keeps the id as written under
    that key.
    """
    prefixes = context_prefixes(context)
    out = []
    for doc in docs:
        sources = doc.get("sources")
        concept = doc.get("id")
        if not isinstance(sources, (list, dict)) or not isinstance(concept, str):
            out.append(doc)
            continue
        entries = []
        for entry in sources if isinstance(sources, list) else [sources]:
            ref = entry.get("id") if isinstance(entry, dict) else None
            if isinstance(ref, str) and ref.strip() and not _names_node(ref, prefixes):
                try:
                    node = source_node_iri(concept, ref, base, prefixes=prefixes)
                except ValueError:
                    pass
                else:
                    entry = {**entry, "id": node}
                    if authored:
                        entry[authored] = ref
            entries.append(entry)
        out.append({**doc, "sources": entries if isinstance(sources, list) else entries[0]})
    return out


def _as_declared_type(doc: dict, classes: set[str]) -> dict:
    """Type an unknown ``type`` as ``Concept``, keeping the producer's string.

    ``type`` is the JSON-LD ``@type`` alias, so an OKF type the schema does
    not declare would either mint an undeclared ``lokf:<Type>`` class or, for
    a spaced spelling such as ``BigQuery Table``, expand to an invalid IRI the
    parser drops — leaving the node untyped. SPEC §8 says unknown types are
    read as ``lokf:Concept``; the original spelling goes to
    ``additionalType`` (``schema:additionalType``) so it is not lost.
    """
    t = doc.get("type")
    if not isinstance(t, str) or t in classes:
        return doc
    out = dict(doc)
    out["type"] = "Concept"
    out.setdefault("additionalType", t)
    return out


def _context_terms(context) -> dict:
    """The term definitions of a JSON-LD context, its parts merged in order."""
    out: dict = {}
    for part in context if isinstance(context, list) else [context]:
        part = part.get("@context", part) if isinstance(part, dict) else None
        if isinstance(part, dict):
            out.update(part)
    return out


def _iri_keys(terms: dict) -> set[str]:
    """The keys whose string values JSON-LD reads as IRIs under *terms*: those
    typed ``@id`` or ``@vocab``, and the aliases of ``@id``."""
    out = {"@id"}
    for term, value in terms.items():
        if value == "@id" or (isinstance(value, dict) and (
                value.get("@type") in ("@id", "@vocab") or value.get("@id") == "@id")):
            out.add(term)
    return out


def with_shadowed_curies(docs: list[dict], declared: dict[str, str], context=None, *,
                         authored: str | None = None) -> list[dict]:
    """Copies of *docs* with each CURIE in an IRI-valued field written in full
    when *context* no longer defines its prefix.

    A domain slot named like a prefix (a ``schema`` slot) takes that prefix's
    key in the context, and JSON-LD then reads ``schema:Thing`` as an IRI with
    the scheme ``schema``. *declared* holds the schema's prefixes. A field is
    IRI-valued when the context types it ``@id`` or ``@vocab`` or aliases it to
    ``@id``, such as ``sources[].id``, unless the context the node's type
    scopes redefines it: a ``Source``-typed entry's ``id`` is a literal
    identifier. A value in any other field, such as a title, stays as written.
    With *authored*, a source entry whose ``id`` is rewritten keeps the id as
    written under that key, as :func:`with_source_nodes` does.
    """
    if context is None:
        from lokf.schema import load_context

        context = load_context()
    shadowed = shadowed_prefixes(declared, context)
    if not shadowed:
        return docs
    terms = _context_terms(context)
    keys = _iri_keys(terms)
    type_keys = {"@type"} | {term for term, value in terms.items() if value == "@type"}

    def iri(value, source=False):
        if isinstance(value, str):
            return expand_shadowed(value, shadowed)
        if isinstance(value, list):
            return [iri(item, source) for item in value]
        return node(value, source=source) if isinstance(value, dict) else value

    def node_keys(value: dict) -> set[str]:
        out = keys
        for key in type_keys & value.keys():
            for name in value[key] if isinstance(value[key], list) else [value[key]]:
                scoped = terms.get(name) if isinstance(name, str) else None
                scoped = scoped.get("@context") if isinstance(scoped, dict) else None
                if isinstance(scoped, dict):
                    out = (out - scoped.keys()) | _iri_keys(scoped)
        return out

    def node(value, top=False, source=False):
        if isinstance(value, list):
            return [node(item, source=source) for item in value]
        if not isinstance(value, dict):
            return value
        local = node_keys(value)
        out = {key: (iri if key in local else node)(item, source=top and key == "sources")
               for key, item in value.items()}
        if source and authored and out.get("id") != value.get("id"):
            out[authored] = value["id"]
        return out

    return [node(doc, top=True) for doc in docs]


def jsonld_nodes(docs, schema: SchemaSource = None, *, base=None, context=None, authored=None) -> list[dict]:
    """Use the declared vocabulary and trusted context for exported concept nodes."""
    from lokf.schema import vocabulary

    vocab = vocabulary(schema)
    classes = set(vocab.classes)
    docs = with_shadowed_curies(list(docs), vocab.prefixes, context, authored=authored)
    nodes = with_source_nodes(docs, base, context, authored=authored)
    return [_as_declared_type(_strip_context(doc), classes) for doc in nodes]


def docs_to_graph(
    docs: list[dict],
    context: dict | None = None,
    base: str | None = None,
    schema: SchemaSource = None,
):
    """Parse a list of concept docs into one :class:`rdflib.Graph`.

    The docs are wrapped in a single ``@graph`` JSON-LD document so the
    context is compiled once. This is the shared seam behind
    :meth:`lokf.model.Bundle.graph` and :func:`graph_of`.

    ``base`` (normally the bundle's ``base_iri``) anchors relative ``@id``
    values. Concept ids are injected absolute. A relative ``sources[].id`` is
    a label local to its concept and becomes ``<concept IRI>#<id>``
    (:func:`source_node_iri`).

    ``schema`` is a domain vocabulary to project under. Its context replaces the
    published one unless *context* is given, and its classes count as
    declared, so a domain type keeps its own class instead of reading as
    ``lokf:Concept``.
    """
    from rdflib import BNode, Graph, URIRef
    from rdflib.namespace import RDF

    schema = projection_schema(schema)
    ctx = context if context is not None else schema_context(schema)
    docs = jsonld_nodes(docs, schema, base=base, context=ctx)
    g = Graph()
    g.parse(
        data=json.dumps({"@context": ctx, "@graph": docs}),
        format="json-ld",
        publicID=base or None,
    )
    # JSON-LD's @id coercion connects an inlined audience or checksum but
    # does not infer its class from the LinkML range. Supply the declared
    # default so projected nodes satisfy the generated SHACL class
    # constraints. Work with expanded IRIs so a custom context's unrelated
    # `audience` property is unaffected, and preserve explicit types.
    for predicate, cls in _NODE_CLASSES:
        for node in list(g.objects(None, URIRef(predicate))):
            if isinstance(node, (BNode, URIRef)) and not any(g.objects(node, RDF.type)):
                g.add((node, RDF.type, URIRef(cls)))
    return g


#: The class an inlined object takes by default, by the property that holds
#: it: JSON-LD cannot infer a class from a LinkML range, and a consumer
#: reading DCAT 3 expects an spdx:Checksum.
_NODE_CLASSES = (
    ("http://schema.org/audience", "http://schema.org/PeopleAudience"),
    ("http://spdx.org/rdf/terms#checksum", "http://spdx.org/rdf/terms#Checksum"),
)


def _bundle_root(path: pathlib.Path) -> pathlib.Path | None:
    """The root of the bundle enclosing *path*, or ``None`` outside any.

    That is the nearest ancestor whose ``index.md`` declares the bundle
    through frontmatter, else the outermost ancestor with an ``index.md``.
    The nearest ``index.md`` alone may be a section's, and rooting there loses
    ``base_iri``. Ancestors are those of the absolute path, so a root above the
    working directory is found too.
    """
    outer = declared = None
    for parent in reversed(pathlib.Path(os.path.abspath(path)).parents):
        if outer is not None and (parent.is_symlink() or parent.name.startswith(".")):
            break
        index = parent / "index.md"
        if index.is_symlink() and not index.resolve().is_relative_to(parent.resolve()):
            continue
        if index.is_file():
            outer = outer or parent
            if parse_index_text(index.read_text(encoding="utf-8"), str(index)):
                declared = parent
    return declared or outer


def graph_of(
    source: str | pathlib.Path,
    context: dict | None = None,
    schema: SchemaSource = None,
):
    """RDF graph for a concept file or a bundle directory.

    A directory is projected as a whole bundle. A single ``.md`` file is
    resolved against its enclosing bundle when one exists (so ``id`` follows
    the bundle's ``base_iri``); a standalone file falls back to its explicit
    ``id`` or a ``file://`` IRI derived from its path. ``schema`` is as for
    :func:`docs_to_graph`.
    """
    from lokf.model import RESERVED, Bundle, Concept, load_bundle

    path = pathlib.Path(source)
    if path.is_dir():
        return load_bundle(path).graph(context, schema=schema)

    if path.name in RESERVED or not path.name.endswith(".md") or path.name.startswith("."):
        raise ValueError(f"{path} is not a concept file")
    root = _bundle_root(path)
    if root is not None:
        bundle = load_bundle(root)
        concept = next(
            (c for c in bundle.concepts if c.path.absolute() == path.absolute()),
            None,
        )
        if concept is not None:
            doc = bundle.projected_doc(concept)
            return docs_to_graph([doc], context, base=bundle.projection_base, schema=schema)

        raise ValueError(f"{path} is not a concept file in {root}")

    # Standalone concept file: honor an explicit id, else mint a file:// IRI.
    doc = parse_concept(str(path))
    doc.setdefault("id", path.resolve().as_uri())
    standalone = Concept(path, doc, path.stem)
    bundle = Bundle(path.parent, {"base_iri": path.parent.resolve().as_uri() + "/"}, [standalone])
    return docs_to_graph([bundle.projected_doc(standalone)], context, base=bundle.projection_base, schema=schema)


def relabel_bnodes(g):
    """Copy a graph with canonical blank-node labels, preserving its triples.

    The labels come from pyoxigraph's RDFC-1.0, which resolves ties that
    refinement alone cannot (long paths and symmetric cycles). Its worst-case
    complexity is exponential for highly symmetric graphs. The common case
    uses the same algorithm as ``GraphStore.from_registry``.
    """
    import pyoxigraph as ox
    from rdflib import BNode, Graph, Literal, URIRef
    from rdflib.graph import DATASET_DEFAULT_GRAPH_ID

    literals = []
    iris = set()
    for triple in g:
        for term in triple:
            if isinstance(term, URIRef):
                iris.add(str(term))
            elif isinstance(term, Literal):
                literals.append(term)
                if term.datatype is not None:
                    iris.add(str(term.datatype))

    # RDFLib permits relative or otherwise invalid IRIs that Oxigraph rejects.
    # Give these temporary absolute IRIs, choosing a prefix absent from the
    # input so no two RDFLib terms collapse to one Oxigraph term.
    iri_nodes = {}
    invalid_iris = []
    for iri in sorted(iris):
        try:
            iri_nodes[iri] = ox.NamedNode(iri)
        except ValueError:
            invalid_iris.append(iri)
    if invalid_iris:
        prefix = "urn:lokf:internal:invalid-iri:"
        while any(f"{prefix}{i}" in iris for i in range(len(invalid_iris))):
            prefix += ":"
        for i, iri in enumerate(invalid_iris):
            iri_nodes[iri] = ox.NamedNode(f"{prefix}{i}")

    def literal_signature(term):
        return (str(term), term.language, str(term.datatype) if term.datatype is not None else None)

    # Oxigraph can fold RDFLib literals with distinct representations, such as
    # plain vs explicit xsd:string or uppercase vs lowercase language tags.
    # Encode just those collisions with a datatype absent from the input.
    literal_nodes = {}
    for literal in literals:
        signature = literal_signature(literal)
        if signature not in literal_nodes:
            datatype = None if literal.language or literal.datatype is None else iri_nodes[str(literal.datatype)]
            literal_nodes[signature] = ox.Literal(str(literal), language=literal.language, datatype=datatype)
    signatures_by_node = {}
    for signature, node in literal_nodes.items():
        signatures_by_node.setdefault(node, []).append(signature)
    collisions = {signature for signatures in signatures_by_node.values() if len(signatures) > 1 for signature in signatures}
    if collisions:
        datatypes = {str(o.datatype) for o in literals if o.datatype is not None}
        sentinel_iri = "urn:lokf:internal:literal"
        while sentinel_iri in datatypes:
            sentinel_iri += ":"
        sentinel = ox.NamedNode(sentinel_iri)
        for signature in collisions:
            encoded = json.dumps(signature, ensure_ascii=False, separators=(",", ":"))
            literal_nodes[signature] = ox.Literal(encoded, datatype=sentinel)

    blanks: dict = {}
    terms: dict = {}  # pyoxigraph term -> the rdflib term it came from

    def to_ox(term):
        if isinstance(term, BNode):
            return blanks.setdefault(term, ox.BlankNode())
        if isinstance(term, URIRef):
            node = iri_nodes[str(term)]
        else:
            node = literal_nodes[literal_signature(term)]
        terms.setdefault(node, term)
        return node

    def to_rdflib(term):
        return BNode(term.value) if isinstance(term, ox.BlankNode) else terms[term]

    dataset = ox.Dataset(ox.Quad(to_ox(s), to_ox(p), to_ox(o)) for s, p, o in g)
    dataset.canonicalize(ox.CanonicalizationAlgorithm.RDFC_1_0)

    out = Graph(identifier=DATASET_DEFAULT_GRAPH_ID)
    for prefix, ns in g.namespaces():
        out.bind(prefix, ns)
    for quad in dataset:
        out.add((to_rdflib(quad.subject), to_rdflib(quad.predicate), to_rdflib(quad.object)))
    return out


def _sorted_jsonld(text: str) -> str:
    """rdflib's JSON-LD with its node list and value arrays in a fixed order.

    Both are unordered in JSON-LD, and rdflib fills them in whatever order its
    store hands back, so the same graph prints differently from run to run.
    An ``@list`` keeps its order: it is the one ordered array.
    """
    def key(value) -> str:
        return json.dumps(value, sort_keys=True, ensure_ascii=False)

    def node(obj):
        if not isinstance(obj, dict):
            return obj
        return {k: (sorted((node(v) for v in vs), key=key)
                    if isinstance(vs, list) and k != "@list" else vs)
                for k, vs in obj.items()}

    data = json.loads(text)
    if isinstance(data, list):
        data = sorted((node(n) for n in data), key=lambda n: (n.get("@id", ""), key(n)))
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _sorted_nt(g):
    # Split on newlines only: N-Triples escapes them, but writes other
    # line breaks a literal may hold (U+2028, U+0085, form feed) as they are.
    text = g.serialize(format="nt")
    return "\n".join(sorted(line for line in text.split("\n") if line.strip())) + "\n"


def serialize_graph(g, fmt: str = "ttl", prefixes: dict[str, str] | None = None) -> str:
    """Serialize *g* to RDF text in *fmt*, the same bytes for the same graph.

    Blank nodes, which rdflib labels at random, are relabelled from content,
    N-Triples lines sorted and JSON-LD arrays put in order, so N-Triples,
    Turtle, N3, TriG and JSON-LD come out the same every run. RDF/XML keeps
    the same labels, but rdflib may order its descriptions differently.
    *prefixes* are bound over rdflib's defaults, which map ``schema:`` to
    https://schema.org/ and would leave LOKF's http://schema.org/ terms as
    ``schema1:``.
    """
    rdflib_fmt = _rdflib_format(fmt)
    g = relabel_bnodes(g)
    for prefix, ns in (prefixes or {}).items():
        g.bind(prefix, ns, override=True, replace=True)
    if rdflib_fmt == "nt":
        return _sorted_nt(g)
    data = g.serialize(format=rdflib_fmt)
    text = data if isinstance(data, str) else data.decode("utf-8")
    if rdflib_fmt == "json-ld":
        text = _sorted_jsonld(text)
    return text


def serialize(
    source: str | pathlib.Path,
    fmt: str = "ttl",
    context: dict | None = None,
    schema: SchemaSource = None,
) -> str:
    """Serialize a concept file or bundle to RDF text in *fmt* (default Turtle),
    under the domain *schema* when one is given, the same bytes for the same
    bundle (see :func:`serialize_graph`)."""
    from lokf.schema import vocabulary

    schema = projection_schema(schema)
    return serialize_graph(
        graph_of(source, context, schema=schema), fmt, vocabulary(schema).prefixes
    )
