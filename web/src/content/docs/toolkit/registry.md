---
title: Registry
description: Federate bundles with lokf registry, one manifest and one named graph per member, with SPARQL and an MCP server across all of them.
sidebar:
  order: 10
---

A **registry** is a manifest of LOKF bundles. `lokf registry` loads each
member into its own named graph, named by the member's `base_iri`. It then
answers SPARQL across all of them, resolves any concept IRI to the bundle that
owns it, and serves the federation to people and to agents. The format is
[SPEC §11](/specification/#11-federation-registries-of-bundles); this page
is the commands.

## What a member publishes

A member runs [`lokf export`](/toolkit/) and serves the four files it
writes, the *producer contract* a registry harvests:

```bash
lokf export knowledge --out-dir public --source-base https://github.com/acme/knowledge/tree/main/knowledge
```

| File | What a registry does with it |
|---|---|
| `graph.nt` | loads it into the member's named graph |
| `concepts.jsonld` | reads a foreign concept's source document offline |
| `datasets.jsonld` | schema.org `Dataset` descriptions, for search engines |
| `graph.json` | the graph explorer's nodes and edges |

## Register members

`init` writes an empty manifest, with `--id` and `--title` for the
catalogue's IRI and name. `add` registers a bundle from a local directory, a
bundle zip, or the URL of one, deriving its `base_iri`, VoID counts and the
index of explicit `id`s. `list` prints the routing table. Every
`lokf registry` command works on `lokf-registry.yaml` in the current
directory; `-r` names another manifest.

```bash
lokf registry init
# -> wrote lokf-registry.yaml
lokf registry add acme --source-base https://github.com/nicholsn/lokf/tree/main/examples/acme-knowledge
# -> registered https://acme.example/knowledge/ (171 triples) in lokf-registry.yaml
lokf registry list
# -> https://acme.example/knowledge/  Acme Knowledge Bundle  171 triples  ok
```

The manifest is a `dcat:Catalog`; each entry is a `void:Dataset` keyed by its
`base_iri`:

```yaml
lokf_registry_version: '0.1'
type: dcat:Catalog
repos:
- base_iri: https://acme.example/knowledge/
  title: Acme Knowledge Bundle
  source_base: https://github.com/nicholsn/lokf/tree/main/examples/acme-knowledge
  path: acme
  void:
    triples: 171
    class_partition:
      AttestedComputation: 1
      Dataset: 1
      GlossaryTerm: 1
      Metric: 1
      Playbook: 1
      Reference: 1
      Service: 1
      Table: 1
```

Two `base_iri`s may not nest, so at most one member owns any IRI. A zip is
registered with its `--checksum`, and `--archive-url` records where it is
published in place of a local path. An explicit `id` outside the bundle's own
namespace is refused unless `--allow-foreign-ids` is given.

## Resolve an IRI

`resolve` routes an IRI to its owning member by longest `base_iri` prefix. It
reads no bundle, and fetches nothing unless the tree names a sub-registry by
URL:

```bash
lokf registry resolve https://acme.example/knowledge/metrics/weekly-active-users
# https://acme.example/knowledge/metrics/weekly-active-users
#   owner:      https://acme.example/knowledge/ (Acme Knowledge Bundle)
#   concept_id: metrics/weekly-active-users
#   source_url: https://github.com/nicholsn/lokf/tree/main/examples/acme-knowledge/metrics/weekly-active-users.md
#   via:        prefix
```

It exits non-zero for an IRI no member owns: a dangling cross-link the
federation tolerates.

## Build, query and serve the federation

`build` loads every member into its named graph and writes the union as
N-Quads, reporting each relation target that no member owns or that its
owner does not hold. `--strict` fails the build when a member cannot be
loaded or a target does not resolve.

```bash
lokf registry build --out-dir out
# -> wrote out/federation.nq (171 quads, 1 of 1 members)
# -> unowned: https://wiki.acme.example/rfc/metric-defs (asserted in https://acme.example/knowledge/ via http://www.w3.org/2000/01/rdf-schema#isDefinedBy)
```

`query` runs SPARQL over all members at once, the default graph being their
union; `GRAPH ?g` binds a member's `base_iri`, so a result says which bundle
asserted it:

```bash
lokf registry query 'SELECT ?g (COUNT(*) AS ?n) WHERE { GRAPH ?g { ?s ?p ?o } } GROUP BY ?g'
# g                                n
# https://acme.example/knowledge/  171
```

`serve` publishes the same store as a SPARQL endpoint with the graph
explorer, as [`lokf serve`](/toolkit/serve/) does for one bundle. `query`,
`serve` and `mcp` take `--quads out/federation.nq` to load a built snapshot
instead of fetching the members again.

## For agents

Start the `lokf-registry` MCP server over stdio with an existing manifest.
A client can use `lokf` as its command and pass the remaining words as arguments.

```sh
lokf registry mcp -r /path/to/lokf-registry.yaml
```

For [Streamable HTTP](/toolkit/mcp/#streamable-http), add `--http-port PORT`
behind an authenticated proxy. In this mode a tool call can read a checkout
or a local distribution. Only startup can fetch remote inputs.

The server includes its member index in its instructions. Pass `--index FILE`
to supply a Markdown introduction of your own. Tools take named JSON arguments.
Optional arguments below show their defaults.

| Tool and arguments | Result |
| --- | --- |
| `resolve_iri(iri)` | The owning member, concept ID, resolution method and source URL. Includes concept metadata and trust when available offline. |
| `neighbors(iri, depth=1, limit=200, max_bytes=null)` | Incoming and outgoing triples with their asserting graph, a count and a truncation flag. Maximum depth is 3 hops. |
| `subgraph(iris, depth=1, limit=200, format="trig", max_bytes=null)` | The neighborhood of an array of IRIs using the same bounds. `trig` and `nquads` retain the graph names. `turtle` returns a single graph. |
| `federated_sparql(query, limit=null, max_bytes=null)` | SELECT returns rows, ASK returns a boolean, and CONSTRUCT or DESCRIBE returns triples as Turtle. Row and triple responses indicate truncation. |
| `read_document(iri="")` | Markdown, source and trust information. Omit `iri` for the registry index or pass a member's base IRI for its index. |

The [MCP read limits](/toolkit/mcp/#read-limits) apply on both transports.
Set `--max-rows` for SELECT (default 1,000) and `--max-triples` for graph
queries and walks (default 2,000). A subgraph accepts up to 2,000 starting
IRIs regardless of the result limit.
Walks report the effective `depth` in hops. If the requested depth, result
count or byte budget cuts a walk, `truncated` is true and `reason` indicates
`depth`, `limit` or `bytes`. For Turtle and TriG, `staging` indicates that the
distinct RDF terms reached the temporary storage limit. A query's optional
`limit` caps rows or triples. Live queries and walks have no continuation.
Use the snapshot reader for pinned queries and retained SELECT pages.

`read_document` tries the checkout, release zip and `concepts.jsonld` in order.
Over stdio it can then try the source URL. Over HTTP a miss means no local
copy was available and the source was not checked. A missing document lets
the reader try the next copy. A failed read stops the search so an older
copy cannot hide the problem.

On failure, `error` explains the problem and `code` lets the client act on it.
Check the IRI for `unknown_member`, `invalid_path` or `not_found`. Check access
for `permission_denied` and the content for `invalid_utf8`, `too_large` or
`checksum_mismatch`. Other failures return `read_error`. The server retries
failed distribution loads on the next request after five minutes.

See the [CLI reference](/reference/cli/#lokf-registry-mcp) for server options
and the [bundle MCP server](/toolkit/mcp/) for tools that work on a single local bundle.

## Sensitive members and registries of registries

A member whose entry carries a `sensitivity` other than `public` is skipped
before its content is read. The registry's owner clears one for a run with
`--clear-member IRI` on `build`, `query`, `serve` or `mcp`; clearance is never
written into the manifest, and a prebuilt N-Quads file is loaded as supplied.

An entry of `type: dcat:Catalog` names another registry. `build`, `query`,
`serve`, `mcp` and `resolve` follow it, tier by tier, to the top registry's
`max_depth`, skip a registry they cannot read, and take only URLs from a
manifest fetched by URL.
