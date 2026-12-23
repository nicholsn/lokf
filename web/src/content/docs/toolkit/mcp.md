---
title: MCP server
description: Run the toolkit, registry, snapshot reader and managed writer over stdio or Streamable HTTP.
sidebar:
  order: 6
---

LOKF ships a [Model Context Protocol](https://modelcontextprotocol.io) server
so an agent can drive the toolkit directly — load a bundle, run SPARQL,
project RDF, propose relations — without shelling out to the CLI or parsing
its text output. Every tool returns JSON-serializable values.

## Running it

The server uses **stdio** by default. These commands start the same server.

```bash
uv run lokf mcp     # the CLI subcommand
lokf-mcp            # the dedicated console script (same server)
```

Use stdio when the client can start a subprocess. For a service behind an
authenticated proxy, use [Streamable HTTP](#streamable-http).

## Client configuration

Most MCP clients read an `mcpServers` block. Register `lokf-mcp` as the
command:

```json
{
  "mcpServers": {
    "lokf": {
      "command": "lokf-mcp"
    }
  }
}
```

If `lokf` is installed in a project virtualenv rather than on the global
`PATH`, run it through `uv` instead:

```json
{
  "mcpServers": {
    "lokf": {
      "command": "uv",
      "args": ["run", "lokf-mcp"]
    }
  }
}
```

## The tools

Over stdio, use a bundle directory on the server's filesystem for `bundle`.
Over HTTP, use `"."` for the configured bundle. In
`describe_concept`, `concept_id` is a path relative to the bundle, such as
`metrics/weekly-active-users`. Tools take named JSON arguments. Optional
arguments below show their defaults.

| Tool and arguments | Result |
| --- | --- |
| `list_concepts(bundle)` | One row per concept with `concept_id`, `type`, `title`, `iri`, lifecycle `status` and `trust_tier`. |
| `list_concepts_page(bundle, limit=200, cursor=null, max_bytes=null)` | A page of `concepts` in bundle order, the input `revision` and a continuation when more are available. |
| `describe_concept(bundle, concept_id)` | IRI, type, title, Markdown body, frontmatter, trust summary and Turtle projection. For an Attested Computation, `computation` also gives the definition and its eligibility for runtime attestation. |
| `sparql_query(bundle, query, limit=null, max_bytes=null)` | SELECT returns `columns` and `rows`, ASK returns `boolean`, and CONSTRUCT or DESCRIBE returns `turtle`. Schema prefixes are preset. |
| `convert(source, format="ttl")` | A concept file or bundle as RDF, with `format` and `rdf`. Formats include `ttl`, `nt`, `jsonld`, `xml`, `n3` and `trig`. |
| `propose_relations(bundle, min_confidence=0.0, apply=false, schema=null)` | Typed relations suggested from prose links, with confidence and rationale. With `apply=true`, writes accepted proposals to frontmatter and reports `applied` for each row. |
| `get_vocabulary(all=false, bundle=null, schema=null, include_metadata=false)` | Class CURIEs and relation rows. Use `all=true` for the manifest of classes, slots and enums. |
| `validate_bundle(bundle, schema=null, check_ids=false, check_refs=false, check_resources=false, check_excerpts=false, shacl=false, root=null, max_diagnostics=50, strict=false)` | Content verdict, check statuses, located diagnostics and coverage of local evidence. |
| `bundle_summary(bundle)` | Concept, triple and relation-edge counts, counts by type and trust tier, and a stale-concept count. |

To query several bundles together, use the [registry MCP server](/toolkit/registry/#for-agents).

## Read limits

Each server limits a read to **2 MiB** by default. Set `--max-response-bytes`
on stdio or HTTP to change it. Tools with `max_bytes` let the caller request
a smaller budget. The minimum for either setting is 1,024 bytes. The budget
covers the encoded JSON tool result, including text, structured content,
server metadata, transport-specific escaping and cursors. Leave room for
the JSON-RPC envelope and any client framing or re-encoding.
The HTTP request limit is separate.

The toolkit, registry and snapshot servers also accept two count limits.
`--max-rows` caps SELECT rows and concept listings at **1,000** per response
by default. `--max-triples` caps CONSTRUCT, DESCRIBE and registry walks at
**2,000** triples by default. Both settings take positive integers. A tool's
`limit` can request fewer items. Listings and walks that default to 200
items need an explicit `limit` for larger pages. The byte limit still applies.

```bash
lokf mcp --max-rows 2500 --max-triples 5000 --max-response-bytes 8388608
```

`list_concepts` returns the whole index or an error. For large indexes, call
`list_concepts_page` with the same bundle and pass each `next_cursor` back as
`cursor`. Each call scans the Markdown again to check the revision. If an
edit invalidates the cursor, restart the listing. The first page checks the
whole index and identifies invalid UTF-8 or frontmatter by relative path.
If an input is unavailable, check file access and retry.

`sparql_query` fails on an oversized answer by default. Pass `limit` or `max_bytes`
to accept a preview. The tool limit applies after any SPARQL LIMIT and
OFFSET. ASK always returns a single boolean.

For listings, previews and retained pages, check the following fields.

- `truncated: false` means the result is complete.
- With `next_cursor`, the result continues. Repeat the original selection
  on the same server, passing the token as `cursor`. The string `"null"`,
  an invalid or expired cursor, and selectors unsupported by the tool give
  an error. Omit optional selectors to use their defaults.
- With `truncated: true` and no cursor, the result is incomplete. Check
  `reason` and narrow the request. Live graph queries and walks stop here.

`bytes` refers to the encoded result and `limit` to a row or triple
count. For Turtle and TriG, `staging` means the distinct RDF terms
exceeded the temporary storage budget (2 MiB or the effective response
limit, whichever is larger). Repeated terms count once. For a paginated
SELECT, `retention` means the reader could not keep the complete answer.
These reasons remain visible even if the preview also has to shrink to fit.

If even one item cannot fit, the tool returns an error. Indivisible reads
such as vocabulary, conversion and snapshot manifests also fail if too large.
Validation can return fewer diagnostics while preserving the verdict,
`diagnostic_count` and `omitted`. The read ceiling excludes managed writes
and operation recovery receipts.

Response bounds control what reaches the client. Graph construction, query
evaluation and source reads can still require substantial time and memory.

## Streamable HTTP

Pass `--http-port` to serve [Streamable HTTP](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)
at `http://127.0.0.1:PORT/mcp`. Responses use JSON. Each request is independent.
The [graph browser and SPARQL endpoint](/toolkit/serve/) run separately.

**Anyone who can reach the listening port gets all the tools on that server.**
LOKF binds to IPv4 loopback and delegates authentication to the deployment.
Run the server and its authenticating proxy in an isolated network namespace.
Keep unrelated processes out of that namespace. Publish only the proxy's TLS
listener. A shared machine's loopback interface alone cannot isolate users.

Choose the command for the access you intend to grant. These examples assume
an existing bundle, registry or [managed store](#publish-a-managed-bundle).

```bash
lokf mcp --bundle ./knowledge --root . --http-port 8001
lokf registry mcp --registry ./lokf-registry.yaml --http-port 8002
lokf snapshot mcp --store ./team.sqlite --http-port 8003
lokf managed mcp --store ./team.sqlite --writer curator --http-port 8004
```

* **Toolkit.** Serve one read-only bundle. Call `bundle_summary(bundle=".")`
  or `convert(source="people/sam.md")`. Conversion accepts `"."` or the exact
  path of a visible concept. Omit `schema` and `root` from calls. The operator
  selects the resource root, which defaults to the bundle. Include the project
  directory when its domain schema, local imports or evidence live beside the
  bundle. Keep the project and working directory trusted and mounted read-only.
  Restart to adopt changes to the schema, its imports or the core context.
  Single-concept reads load the document and its link targets on demand.
  Run `validate_bundle` to check the entire bundle. Set `base_iri` to avoid
  exposing the bundle directory in generated `file:` IRIs.
  `propose_relations` can suggest edits. HTTP rejects `apply=true`.
* **Registry.** The operator controls the manifest, index, built graph and
  member clearances. Startup can fetch configured registries and member graphs.
  HTTP tool calls read only local checkouts and local distributions.
  The server omits local file locations from owner and source metadata.
  Restart after moving a checkout or distribution. Use
  [snapshots](#read-a-retained-revision) for pinned reads.
* **Reader.** Grant access to one store's entire retained history. Keep
  separate stores for audiences with different permissions, including access
  to earlier revisions and cleared members.
* **Writer.** Route only the authenticated `curator` identity to port 8004.
  Use a separate process and route for each additional writer. The operator's
  `--writer` determines who can publish and recover receipts. Keep that identity
  stable across credential rotation. After a lost reply, inspect the operation
  under the same writer before retrying the exact batch.

At the proxy, validate the public host, authenticate and authorise **every**
request before routing, including discovery, and reject browser origins.
Forward the backend Host (for example `127.0.0.1:8003`) and preserve MCP
protocol headers. Strip client credentials after authentication. The backend
accepts machine clients without an Origin header. Remove revoked grants at
the proxy and restrict filesystem and outbound network access to the inputs
needed by each process.

Set proxy timeouts and concurrency limits appropriate for the workload.
The backend sets a concurrency limit of 32 and caps each request body at
4 MiB. `--max-request-bytes` changes the cap for that process. The smaller of
the proxy and server limits applies to the whole encoded request, including
JSON escaping and all edits. An oversized request receives HTTP 413 before
dispatch. Raise both limits to accommodate a larger batch when appropriate.
Splitting a batch loses its atomicity.

## Read a retained revision

Capture a bundle directory or registry manifest, then start the snapshot MCP server over stdio.

```bash
lokf snapshot capture examples/acme-knowledge --store ./knowledge.sqlite
lokf snapshot mcp --store ./knowledge.sqlite
```

Capture prints a JSON receipt. Call `get_snapshot()` to discover the current head and its members. Pass its `snapshot` value to every read for the same task.

| Tool | Example arguments |
| --- | --- |
| `get_snapshot` | `{"snapshot": "sha256:…"}` returns the members, each bundle revision, its schema revision and projection profile. |
| `federated_sparql` | `{"snapshot": "sha256:…", "query": "SELECT ?g ?s WHERE { GRAPH ?g { ?s a lokf:Metric } }"}` returns the graph IRI and subject. |
| `read_document_chunk` | Use the same selectors as `read_document`, optionally with `max_bytes`. Returns a slice of `markdown` with the full document digest. |
| `read_document` | `{"snapshot": "sha256:…", "member": "<graph IRI>", "iri": "<subject IRI>"}` returns the captured Markdown and its byte digest. Use `"path": "metrics/revenue.md"` to select a file by name. |
| `get_vocabulary` | `{"snapshot": "sha256:…", "member": "<graph IRI>"}` returns the captured vocabulary and schema import metadata. |

For a long document, concatenate the chunks in order. Each covers UTF-8
bytes from `offset` up to but excluding `end`. Check the final length against
`total_bytes` and the digest against `sha256`. Continue with the same
`snapshot`, member and path or IRI even if the head advances. Each reader
can reuse one verified document (up to 5 MiB) for continuations. Starting
a new read verifies the stored bytes again.

For SELECT, set `paginate` to retain one answer. For example, start with

```json
{"snapshot": "sha256:…", "query": "SELECT ?s WHERE { ?s a schema:Person }", "paginate": true, "limit": 50}
```

On the next call send the identical query, the returned `snapshot` and
`next_cursor` as `cursor`. You may change `limit` or `max_bytes`. This reads
the original rows in order, even for computed values such as UUIDs. A
reader keeps up to 16 answers for five minutes, with at most 10,000 rows
per answer and 8 MiB of encoded rows and columns in total. Older answers
can be evicted early. Restart after expiry, eviction or a server restart.
Raising `--max-rows` leaves these retention limits unchanged. An answer
too large to retain can still fit in one response. If it needs another
page, the reader returns a preview with `reason: "retention"` and no cursor.
Graph queries return a complete Turtle serialization of the selected triples
and have no continuation.

A single-member snapshot supplies the member by default. Omitting `snapshot` resolves the head once for that call. A missing revision, member or document produces an error. Run the capture command again to adopt edits. A running server sees the new head on its next unpinned read. Earlier revisions remain readable after a restart or removal of the source checkout.

Document lookup accepts the authored ID and its expanded graph IRI.

Each registry capture selects all bundle members together. Checkouts use their declared project schema. A release archive requires its registered checksum and uses core LOKF. An unavailable member, skipped subregistry or unpinned schema import fails the capture and preserves the previous head. The graph and vocabulary are materialized at capture time. Markdown retains its original UTF-8 bytes, including line endings. Capture checks for observed edits and binds the acquired bytes; use a fixed checkout when a group of source edits must be adopted together. Cited URLs and external evidence remain references. Use `validate_bundle` on the source for a validation verdict.

The operator controls capture. Each store belongs to one source path and one set of explicit `--clear-member` permissions. Access to the file or its MCP connection grants access to the retained history, including cleared members. Use a separate store for each audience and withdraw that audience's access when its permissions change. Repeated captures reuse identical member revisions and document bytes.

Keep the live store on a local filesystem shared by the capture and MCP processes on the same host. SQLite uses write-ahead logging (WAL) so readers can use the published snapshot throughout a refresh. The MCP process opens the database read-only and needs either readable `-wal` and `-shm` files beside it or permission to create them in that directory. [SQLite WAL documentation](https://www.sqlite.org/wal.html#read_only_databases)

## Publish a managed bundle

Use a managed store when several writers need to edit one bundle and readers
need a consistent revision. Install `lokf[build]` for validation or `lokf[shacl]`
for the additional RDF checks. Import the Markdown once, then launch the
writer and reader as separate stdio processes from your client.

```bash
lokf managed init examples/acme-knowledge --store ./team.sqlite --writer curator --shacl
lokf managed mcp --store ./team.sqlite --writer curator
lokf snapshot mcp --store ./team.sqlite
```

The host assigns the writer identity and controls access to the processes and
the database. Give each writer its own connection. Anyone who can run arbitrary
commands as the operator can choose an identity or change the store. Give a
reader access to the snapshot server only. One store grants access to the
whole retained bundle history.

1. Call `get_publication()` on the writer. Use its `snapshot` on the reader
   for `read_document`, `get_vocabulary` and `federated_sparql`. Keep the
   `generation` for the write. It changes on each publication, even when
   identical content yields an earlier snapshot ID.
2. Optionally call `propose_relations()` on the writer for suggestions and
   their generation. Include accepted edits in the Markdown of an update.
3. Call `apply_changes` with that generation and a fresh operation ID. On
   success, use the receipt's snapshot immediately on the reader.

```json
{
  "expected_generation": "<generation from get_publication>",
  "operation_id": "people-17",
  "changes": [
    {"op": "create", "path": "people/pat.md", "markdown": "---\ntype: Person\ntitle: Pat\n---\n"}
  ]
}
```

Each visible, bundle-relative concept path can occur once per batch. Use
`update` with complete Markdown to preserve a concept's identity. To give a
successor its own identity, create a new concept and include a change such as
`{"op":"retire","path":"people/previous.md","superseded_by":"pat.md"}`.
Retirement sets `status: deprecated` and keeps the document. The optional
successor path resolves from the retired document and must point to another
concept in the same bundle. Imports and writes reject cycles, including
those that pass through unchanged documents. The operator owns `index.md`,
`log.md`, schemas and resource files.

The equivalent CLI takes a JSON file containing the `changes` array alone.

```bash
lokf managed head --store ./team.sqlite --writer curator
lokf managed apply changes.json --store ./team.sqlite --writer curator --expected-generation "$generation" --operation-id people-17
lokf managed inspect people-17 --store ./team.sqlite --writer curator
```

### Recover a write

After an interrupted reply, call `inspect_operation(operation_id)` as the same
writer. An `unknown` operation may still be running. Repeating the exact
request is safe. The same ID with different changes or a different expected
generation fails. A `conflict` requires reading the head again, reviewing the
changes and using a fresh ID. For `invalid`, `incomplete` or `rejected`, inspect
the diagnostics and submit a corrected request with a new ID. The CLI returns
a nonzero exit code for these outcomes and for an unknown operation.

The store retains snapshots and receipts for its lifetime. Each publication
uses a single local SQLite WAL transaction with full synchronization for the
documents, graph, head and receipt. After recovery, an operation that committed
has a receipt even if the client lost the response. Registry captures advance
independently.

Allow disk space for history and a private staging copy per concurrent writer.
A hard process stop can leave a `.lokf-edit-*`, `.lokf-propose-*` or
`.lokf-import-*` directory beside the database. After stopping the writers,
the operator can remove these temporary directories.

### Inputs and permissions

The store owns published Markdown. Edits to the original files, including
`lokf propose --apply`, affect only the checkout. Submit intended changes
through the managed writer. Keep the original project available to supply the
schema and local evidence for future batches. The operator can replace the
entire writer list and check policy with `lokf managed configure`. Repeat
`--writer` for each identity, omit it to revoke all, and repeat any desired
`--shacl` and `--strict` flags. Configuration changes fence off pending writes.

Each batch privately stages the complete candidate and visible resources.
Use a dedicated bundle directory of regular files without symlinks. For a
bundle with project-relative evidence, `--root` at initialization can select
a dedicated ancestor tree. The entire visible tree is copied and hashed. The
copy leaves out hidden files and folders, so a hidden file such as
`.github/workflows/ci.yml` is out of the writer's reach. A 0.3 bundle's `../`
paths are checked against the files Git tracks in that tree.
Keep the database outside that tree.

The writer checks IDs, local references,
resources and excerpts alongside normal validation. A failed or incomplete
required check blocks publication. The receipt identifies the staged bytes,
schema revision, policy and coverage. Local evidence contributes to the digest
and stays outside the Markdown archive. Remote URLs remain live references.

## Validate a bundle

Over stdio, call `validate_bundle(bundle="/project/knowledge", check_ids=true, check_refs=true,
shacl=true)` to check content against its declared vocabulary. The optional
`schema`, `check_resources`, `check_excerpts` and `root` arguments mirror
`lokf validate`. Install `lokf[build]` for validation and `lokf[shacl]` for SHACL.

- `outcome` is `valid`, `invalid` or `incomplete`. A confirmed content error
  yields `invalid` even if a later check cannot finish. A missing validator yields
  `incomplete` when no content error has been established. If a bundle directory
  cannot be scanned, the input check is unavailable and the concept count is null.
- `checks` records each check as `passed`, `failed`, `unavailable`, `skipped`
  (selected but never reached) or `disabled`. Warnings alone permit a pass.
  Reference checks find missing local targets. SHACL also checks target classes.
- Each diagnostic carries a stable `code`, `severity`, check name and message.
  Where available, `document` is bundle-relative, `field` is a JSON Pointer for
  the authored frontmatter or a predicate IRI for RDF, and `line` starts at 1.
  A SHACL finding can have a null document when several files declare its subject. Use
  `max_diagnostics` (1–100, default 50) to limit the response. `diagnostic_count`
  counts all findings and `omitted` counts those beyond the limit. Text fields
  are capped at 512 characters. The limit applies only to the displayed findings.
- `excerpts` and `resources` give local, remote and unchecked counts when those
  checks run. Remote evidence is never fetched. For excerpts, `local` counts
  comparisons actually performed. An unreadable evidence file counts as
  `unchecked` and makes the excerpt check `unavailable`. A binary file also
  counts as `unchecked` and produces a content error because a quote needs text.
  Resource counts refer to authored resource entries. An inaccessible path or
  glob directory makes the resource check unavailable. A missing path or a
  fully scanned pattern with no matches produces a content error.
- `schema.revision` identifies the captured local schema and imports. It is
  null with a reason when unavailable. `source.kind` is `live_bundle` and
  `source.revision` is null. A second call can observe edits to Markdown or cited
  files. A validation report describes one run and grants no write permission.

## Discover a project's vocabulary

Over HTTP, `get_vocabulary()` uses the configured bundle. The following path
selectors apply to stdio clients.

Use `get_vocabulary(bundle="/projects/example/knowledge")` to read the schema
declared by the project's nearest `[tool.lokf].schema` in `pyproject.toml`.
The path can also identify a concept file or project directory. An explicit
`schema="/schemas/domain.yaml"` takes precedence. Relative explicit paths use
the server's working directory; paths declared in a project are relative to
that project's `pyproject.toml`. Missing or malformed declarations are errors.

With neither selector, `get_vocabulary()` keeps its existing cwd/core lookup;
it does not implicitly switch to a project's declared domain. Existing calls
and response shapes, including `get_vocabulary(all=true)`, remain supported.
Short discovery includes custom relation slots as well as enum relations. When
both have the same name, the enum row keeps its existing meaning and description.
The full manifest continues to list documented slots; it is not a substitute
for validation against the schema.

`propose_relations` now uses its bundle's declared schema, with an optional
`schema` override. It recognizes existing custom references and inherited slot
domains. It still uses fixed prose cues; declaring a new predicate does not teach
it new cues. Its `apply` option still edits in place without general validation.

### Optional schema identity

`get_vocabulary(bundle="/projects/example/knowledge", include_metadata=true)`
adds `schema_metadata` to either response shape:

| Field | Meaning |
| --- | --- |
| `complete` | Whether all schema inputs were captured locally. |
| `revision` | `sha256:` digest of the canonical identity manifest, or `null` for live remote imports. |
| `format` | `lokf-schema-inputs-v1`. |
| `root_sha256` | SHA-256 of the root schema's exact bytes. |
| `sources` | Root and transitive dependencies, including packaged LinkML types; each has `id`, `sha256` and ordered direct-import hashes. |
| `linkml_runtime` | Runtime version used to interpret those inputs. |

The digest hashes UTF-8 JSON containing `format`, `root_sha256`, `sources` and
`linkml_runtime`, with sorted object keys and compact separators. Sources are
ordered by ID then hash; absolute local paths are excluded. Moving a project
without changing its inputs preserves the identity; editing a dependency changes
it even if the root, file sizes and timestamps stay the same.

Local schemas and contexts use bounded caches checked against source contents
on each read. Parsing and generation consume captured bytes. Concurrent source
changes detected during capture cause an error; callers can retry. This is a
schema-input identity, not an immutable document/graph snapshot or an identity
for a generated JSON-LD context. Context caches also depend on the core context
bytes, and the generator version is fixed for the running installation.

Closures larger than 256 files are rejected. Live remote imports retain their
existing reading behavior but bypass these caches. Their metadata contains
`complete=false`, `revision=null` and a `reason`, rather than claiming a complete
revision for sources the service did not capture. Project selectors do not grant
access: paths are interpreted with the server process's existing permissions.

## What agents can automate

With the server connected, an agent can run an end-to-end loop over a knowledge
base with no bespoke code:

- **Orient** — call `bundle_summary` and `list_concepts` to learn what a
  knowledge base holds before touching it.
- **Author-and-check** — write a concept, `convert` it (or read its `turtle`
  from `describe_concept`), and `sparql_query` the graph to confirm the new
  triples landed on the right subjects.
- **Enrich** — call `propose_relations` to surface typed edges the prose already
  implies, review the confidence and rationale, and pass `min_confidence`
  and `apply=true` over stdio to write proposals at or above the chosen threshold.
- **Answer questions** — turn a natural-language question into a `sparql_query`
  against the bundle and read back the rows.
- **Stay schema-correct** — call `get_vocabulary` to discover the classes and relations a
  project defines.

For the skills that package these workflows for coding agents, see
[Agents](/toolkit/agents/).
