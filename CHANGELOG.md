# Changelog

Notable changes to the `lokf` package and the LinkML schema it ships.

The **format version** (`lokf_version` in a bundle's `index.md`) and the
**package version** are separate tracks — see [SPEC §12](./SPEC.md#12-versioning).
This file tracks the package. Releases before 0.8.0 are described on the
[GitHub releases page](https://github.com/nicholsn/lokf/releases).

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html)
with the 0.x caveat that a minor release may tighten validation.

## [Unreleased]

### Fixed

- `lokf adapt` refuses a copy in which one frontmatter key has two IRIs, or
  is an identifier on one class and a plain slot on another. Such a copy
  passed, and a bundle under it projected wrong RDF with no error.
- `lokf adapt` renames a class attribute or an `alias` that has a name of
  LOKF's, as it does a slot. A `status` attribute changed the IRI of LOKF's
  `status` on every concept. A bundle that writes such a key must use the new
  one, which the report lists.
- `lokf adapt` keeps a class's identifier when the schema also has a plain
  slot named `id`.
- `lokf adapt` renames the `name` that a slot, class or attribute states when
  it renames the definition. LinkML refused a copy in which the two differed.
- `lokf adapt --root` refuses a class that has a parent, and names the
  ancestor to pass. It removed the parent, and the class lost its slots.
- `lokf adapt` reads an identifier that `slot_usage` declares, on the classes
  that declare it: the others keep the slot as a plain one. For a copy
  with no root it lists the classes `--root` could name, and no longer calls
  the copy a domain vocabulary.
- `lokf adapt` reports both renames when a class and a slot have one name,
  and `--root` finds that class. The report listed the slot alone.

## [0.13.0] — 2026-12-24

### Added

- MCP servers can limit response bytes, rows and triples on stdio and HTTP.
  Page through concept indexes, retained Markdown and snapshot SELECT
  answers. Query previews and registry walks report incomplete results.
- The toolkit, registry, snapshot reader and managed writer can serve
  Streamable HTTP on loopback behind an authenticated proxy. Use
  `--http-port` to opt in. The HTTP toolkit reads one configured bundle.
  Stdio remains the default.
- `lokf managed` publishes validated batches of concept creations, updates
  and retirements. The CLI and stdio MCP server share generation checks and
  durable operation receipts. The snapshot server reads the published history.

### Fixed

- The registry MCP server's `read_document` tool now reports `read_error`
  if a live source sends fewer bytes than its `Content-Length` declares.
- Require MCP 2.1 or later so optional receipt fields can be absent.
  MCP 2.0 could report a tool error after a successful managed publication.
- A domain slot named like a prefix, such as a `schema` slot, no longer
  breaks every CURIE that uses that prefix: the projection, snapshot lookups
  and excerpt conflict checks write it out in full, so `relatedTo:
  [schema:Thing]` projects as `http://schema.org/Thing`.
- `lokf validate --check-excerpts` matches an excerpt as written before it
  skips editorial notes, and skips only a note that stands alone, so an
  excerpt can quote link text and a wrong link text is caught.
- `lokf validate --shacl` no longer makes an optional slot with a
  `minimum_cardinality` required. The shapes check the minimum only on a
  list that has a value, as JSON Schema does.
- `lokf validate --shacl` no longer checks a reference slot's `pattern`
  against the IRI the reference expands to. The pattern is written for the
  CURIE an author types, which JSON Schema already checks.

## [0.12.0] — 2026-12-12

### Added

- The toolkit reads OKF 0.3 and implements the draft LOKF 0.3 profile. It
  discovers typed Markdown, preserves custom fields, follows `superseded_by`
  on deprecated concepts and locates a computation in a declared file or a
  fenced code block. [Migration guide](.github/OKF_0_3_SUPPORT_PLAN.md#migration)
- The new `lokf snapshot capture` and `lokf snapshot mcp` commands retain
  revisioned bundle and registry reads. Agents can pin Markdown, RDF queries
  and vocabulary metadata to the same capture across server restarts.
- The bundle MCP server exposes `validate_bundle`, backed by the same Python
  validator as `lokf validate`. Agents can inspect which checks ran, locate
  errors in individual documents, and distinguish invalid content from an
  unavailable check.
- `lokf validate --strict` fails on a content warning, such as one source id
  with different excerpts; a warning that a check left something unchecked
  stays a warning. MCP's `validate_bundle` takes `strict` too.

### Changed

- In 0.3 bundles, paths resolve relative to the file containing them. Prefix
  bundle-root paths with `/`. Older and unversioned bundles retain a fallback
  to the bundle root.
- Across all bundle versions, only verifications at or after the last
  meaningful edit count toward a concept's trust tier.
- A relative `sources[].id` names the node `<concept IRI>#<id>`, so two
  concepts quoting one file under one label no longer share a node and its
  excerpts (SPEC §5.4). An absolute IRI or CURIE still names a shared node.
  Source IRIs change for every bundle with a relative id; `lokf export`
  writes them absolute in `concepts.jsonld`, the authored id beside each as
  `footnote`.

## [0.11.0] — 2026-11-22

### Added

- Generated sites now include a searchable **Schema** tab with per-term
  pages and class diagrams. The browser displays imported definitions,
  class-specific attributes, inherited fields and effective cardinalities.
  Set `schemaBrowser: false` in `site.config.mjs` to turn it off.
  `lokf export --schema-docs` writes the same model to `schema.json`.
- `lokf vocab --bundle PATH` discovers the project's domain vocabulary.
  `--schema PATH` selects it explicitly. Add `--json --include-metadata` for
  schema revision information. MCP's `get_vocabulary` accepts the same
  selectors and metadata option.
- The published CLI reference lists commands, arguments and options directly
  from the installed command tree. The Python and MCP references include
  the schema browser, view compiler and registry tools.

- Sites created with `lokf new` support an optional `lokf.views.yaml` for
  task-oriented navigation. Declare starting concepts and relation paths to
  generate family indexes, ordered lists, timelines, and tables with linked
  concept columns. `lokf export --views` validates the manifest and writes
  the static site's `views.json` plan alongside the graph. A view's sections
  follow each root concept's authored text, or come before it when the view
  sets `placement: before_text`. A section with no rows for a root is left off
  that root's page.
- A site created with `lokf new` names types, relations and fields as the
  schema does. `lokf export` writes `meta.vocabulary` into `graph.json`: a
  title for each type and relation the graph uses (the class's or slot's
  `title`, else its name made readable), an `inverse_title` for each relation
  that declares one, and each type's own value fields. Concept pages, search,
  the home page, the timeline and the graph explorer show these titles in
  place of class names and CURIEs. A concept's page lists its type's fields
  under its description. Backlinks on a target's page read from the target,
  as "Has derivative" rather than "Derived from". The core relations in
  `lokf.yaml` carry `inverse_title` annotations; a domain vocabulary can add
  its own, or name a LinkML `inverse`.
- A site created with `lokf new` publishes each `index.md` below the bundle
  root as its section's page, at the directory's address (`/metrics/`). A
  Markdown link to a section's `index.md` goes there, and a link to the root
  `index.md` goes to the home page. Before, the site left section guides
  unpublished, and such links went to `/metrics/index`, which did not exist.

### Changed

- The timeline in a site created with `lokf new` is off until
  `src/temporal.config.mjs` sets `enabled: true`. Its default dates
  (`created`, `generated.at`, `timestamp`) record when concepts were written,
  so in most bundles it charted authoring dates as if they were evidence. A
  site made with 0.10.0 that takes this template's `src/lib/temporal-data.ts`
  needs `enabled: true` in its config to keep its timeline.

### Fixed

- The scaffold's `serve`, `rdf`, and `validate` recipes install the matching
  toolkit with LinkML support so they can read the project's domain vocabulary.
- Loaded schema and context mappings can be modified by a caller without
  affecting vocabulary discovery for another project with identical inputs.
- Vocabulary discovery and relation proposals in the CLI and MCP now use the
  selected bundle's declared domain vocabulary. A running MCP server picks up
  edits to that vocabulary and its local imports on the next call.
- The graph explorer's concept picker ranks the exact title first, then
  titles that start with the term, so typing a concept's name and pressing
  Enter opens it. Before, Enter opened the first title, alphabetically, that
  contained the term anywhere.
- Every concept type in a graph gets its own color. With more than seven
  types, domain types shared palette colors, and `Reference` and
  `GlossaryTerm` always shared one.
- The graph explorer's list says "1 connection", not "1 connections".
- The timeline page names the site in its title, and its introduction keeps
  the space before "relation".
- A site created with `lokf new` now builds when its `pyproject.toml` declares
  a domain vocabulary (`[tool.lokf] schema`). The build exports the graph with
  `uvx --from 'lokf[build]==<version>'`: reading the vocabulary needs LinkML,
  which the `lokf==<version>` it installed leaves out, so `npm run build` and
  `npm run dev` stopped with "--schema needs LinkML". A site made with 0.10.0
  can set `LOKF_TOOLKIT_SPEC='lokf[build]==0.10.0'`, or make the same change in
  its `scripts/export-graph.mjs`.

## [0.10.0] — 2026-11-18

### Changed

- A LinkML file extending a bundle's types is now called a **domain vocabulary**,
  (SPEC §6.2). The term **domain schema** is reserved for a LinkML schema that
  models a domain (and never imports `lokf.yaml`). `lokf adapt` reads a published
  schema and writes a domain vocabulary. `--schema`, `[tool.lokf] schema` and the
  Python names are unchanged. `/guide/domain-vocabularies/` is the redirect.

### Added

- Sites created with `lokf new` now include build-time full-text search over
  concept titles, tags, descriptions, bodies, and present claim, thesis, or
  summary text.
  Search shows snippets, type/tag/status/genre/trust/freshness/date filters,
  relevance or newest sorting, and links into each result's graph neighborhood.
  The static site needs no search service.
- The generated graph explorer now offers bounded concept neighborhoods for
  large bundles, connected/community/type/spread/hub layouts, a list view,
  relation filters, shortest typed-relation paths, and shareable view URLs.
  Complete `graph.json` and JSON-LD exports remain available. The LOKF docs
  graph page uses this same explorer.
- Generated concept pages now show incoming and outgoing typed relations,
  provenance and review signals, sources, and permalink/citation/correction
  actions. The generated home page renders the introduction authored in
  `knowledge/index.md` before the concept browser.
- Generated sites can include an evidence-over-time view when a bundle has
  enough dated, linked concepts; `src/temporal.config.mjs` chooses candidate
  dates and grouping relations. A new CI smoke job builds fresh root-domain
  and GitHub project-page sites with this checkout's toolkit and checks their
  routes, base-aware links, search index, and graph exports.
- The site serves `lokf.yaml` and its generated artifacts at
  `https://lokf.nolan-nichols.com/<file>`, copied in at build time, and
  `lokf new` declares the context by the published site URL,
  `https://lokf.nolan-nichols.com/lokf.context.jsonld`, in `index.md` and in the scaffolded
  site's `graph.jsonld`, in place of a raw GitHub URL that moved with `main`.
- `lokf validate` warns when concepts give one source `id` different excerpts,
  naming the id and the files. The id is one node in the graph, so its excerpts
  all land on it, and `--shacl` failed on that node without naming a file. The
  warning does not change the verdict. An unresolvable source id produces a
  diagnostic warning without aborting checks on the remaining entries.

### Fixed

- One concept file given to `lokf convert`, `query` or `serve`, or to the MCP
  `convert` and `describe_concept` tools, is now read in the bundle whose
  `index.md` declares it (`base_iri`, `lokf_version`, `okf_version` or
  `context`), the nearest such one above the file, else the outermost
  `index.md`. The nearest `index.md` of any kind was taken, so in a bundle with
  an index page per section a file below one lost `base_iri`: the concept and
  its relative `sources[].id` came out as `file://` IRIs. The root is also
  found above the working directory now. Malformed or unreadable ancestor
  index metadata raises an error instead of silently selecting an outer namespace.
- A `---` inside a frontmatter value no longer ends the block, which dropped
  later keys such as `verified` while `lokf validate` still passed. A delimiter
  must now be `---` on a line of its own.
- An `index.md` that opens a block and does not close it is now an error, and an
  index with a byte order mark or a leading blank line keeps its `base_iri`.
- Frontmatter that is invalid YAML or not a mapping now fails with the file's name.
- `lokf propose --apply` keeps a file's CRLF or CR line endings, where it rewrote
  the whole file with LF.
- A concept's block must now come first in the file, after at most a byte order
  mark or blank lines. A block inside an HTML comment used to win over the real
  one, so tools read what a rendered page hid.
- `lokf convert`, `lokf export` and the build label blank nodes with
  pyoxigraph's RDFC-1.0, as `lokf registry build` does, in place of rdflib's
  canonicaliser. In a benchmark of 1,000 concepts with 3,000 blank nodes,
  conversion took under a second instead of five minutes. Blank-node labels in
  generated files change once; the graphs are the same.

### Known limitations

- Bounded graph views duplicate data across static scope files: a local
  1,002-concept fixture produced 36.3 MB of scope JSON, although each view
  stayed at or below 180 nodes. The graph explorer's JavaScript is about
  177 KB gzip.

## [0.9.0] — 2026-10-28

Format version is unchanged: **LOKF v0.2**. The schema now accepts what
OKF v0.2 writes.

### Changed

- Require LinkML and linkml-runtime 1.12.0 or newer, and regenerate the
  committed schema and Python bindings with 1.12.0. Optional enum fields
  such as `status` and `genre` now accept explicit null values, matching
  runtime validation. Invalid non-null enum values remain errors.
- Generated JSON Schema now enforces closed classes at the bundle root
  as well as on concepts; undeclared bundle metadata is rejected by
  schema validation. Runtime validation and the published artifact agree.
- `by` is required by the event classes (`generated`, `verified`) rather than
  on the slot, and the schema notes where LOKF requires more than OKF: `id`,
  and `by` on a verification.
- **`supporting_text` is renamed `excerpt`** on `Source`, the name proposed
  for OKF in [knowledge-catalog#438]; its predicate is `lokf:excerpt`. A
  bundle written against 0.8.0 must rename the key.
- **`stale_after`, `usage_window.from`/`to` and `sources[].last_modified` are
  `datetime`**, as OKF defines every timestamp, so OKF's own
  `stale_after: 2026-09-23T00:00:00Z` now validates. A bare `YYYY-MM-DD` is
  read as that day at midnight UTC, so existing bundles need no change.

### Added

- `lokf adapt` folds a vocabulary slot or class attribute into LOKF's when
  its `slot_uri` or an `exact_mappings` entry is the IRI of a slot on
  `Concept`, or when `--fold` names it; `--keep` holds one back. A fold
  copies the slot's constraints into `slot_usage`, and is refused
  when its shape differs from LOKF's slot.
- `Distribution` takes an optional `checksum` (`spdx:Checksum`, as DCAT 3
  models it: the SPDX algorithm individual and an `xsd:hexBinary` digest as
  long as that algorithm's) and `byte_size` (`dcat:byteSize`).
- `lokf registry build`, `query` and `serve`: one named graph per member, keyed
  by its `base_iri`, queried as a union (SPEC §11.4).
- `lokf registry mcp`: the `lokf-registry` MCP server, with `resolve_iri`,
  `neighbors`, `subgraph`, `federated_sparql` and `read_document`, each bounded.
- Registries of registries: an entry of `type: dcat:Catalog` names another
  registry, which `build`, `query`, `serve`, `mcp` and `resolve` follow to the
  top registry's `max_depth` (SPEC §11.2-11.4).
  The walk goes tier by tier, skips a registry it cannot read, and takes from
  a manifest at a URL only URLs.
- `exclusions` on a concept: materials looked at and left out on purpose, each
  with a required `reason` and an optional `by`, projected as `lokf:excludes`.
- `lokf validate` warns when a concept lists one material as both a source and
  an exclusion.
- `--check-resources` accepts a pattern such as `docs/*.svg` in a source or an
  exclusion when it matches a file inside the root.
- `lokf validate --check-excerpts` finds each `sources[].excerpt` in its local
  `resource`: whitespace collapsed, case folded, punctuation kept; `...` joins
  at most two spans in source order inside one heading section, and a
  bracketed note of up to forty characters is skipped. A URL is not fetched
  and is counted in the verdict; a scope description, a directory or a
  pattern holds no text, so an excerpt on one is an error. The grammar's
  cases are a corpus, `tests/fixtures/excerpt-corpus.yaml`, for any other
  checker to run.
- `validate --shacl` and the `lokf[shacl]` extra validate projected RDF with
  local relation range checks, inheritance/mixins, nested value constraints,
  and domain schemas. External reference classes remain unverified.
- Wheels ship the generated JSON Schema and SHACL artifacts alongside the
  source schema and authoring context.
- `isReplacedBy` relates a deprecated concept to one or more successors, with
  RDF mapping, reference checks, and replacement-language proposal cues.
- Opt-in local resource existence checks with an explicit root, symlink
  containment, and diagnostics for ambiguous source descriptions.
- Validate reserved change logs, rejecting malformed dates and warning about
  duplicate dates or groups not ordered newest-first.
- Trust summaries report the latest human review and whether content changed
  since that review, without changing the existing trust tiers.
- `audience`, `typicalAgeRange` and `educationalLevel` say who a concept
  is written for, such as a version of another concept for younger
  readers. They map to `schema:audience` (exact `dcterms:audience`),
  `schema:typicalAgeRange` (exact `lrmi:typicalAgeRange`) and
  `schema:educationalLevel` (close `dcterms:educationLevel`,
  `lrmi:educationalLevel`). `audience` holds an inlined `Audience`, a
  `schema:PeopleAudience` with `audienceType`, `suggestedMinAge` and
  `suggestedMaxAge`, and `typicalAgeRange` takes schema.org's `8-12` or
  `13-` form. All three are optional.
- `RelationType` gains `wasRevisionOf` (`prov:wasRevisionOf`), a derivation
  that keeps substantial content of the original, and `lokf propose` reads
  "revised version of" as its cue.
- `lokf validate --check-ids` fails a bundle in which two files declare one
  `id` - a sync client's conflict copy, a pasted duplicate, or an explicit
  `id` equal to another file's path-derived one - naming the IRI and the
  files. Each file validates on its own and the pair then merges into one
  subject in the graph, which neither JSON Schema nor SHACL can see. Opt-in
  like `--check-refs`, so the default verdict stays the schema's;
  `Bundle.duplicate_iris()` is the check behind it.
- `lokf convert`, `query` and `serve` take `--schema`, the domain schema
  `lokf validate --schema` checks against. The graph then uses a JSON-LD
  context generated from that schema, so its classes and slots project under
  their own IRIs instead of as `lokf:` terms, and its classes count as
  declared instead of reading as `lokf:Concept`. A key neither schema
  declares still projects as a `lokf:` term. `query` and `serve` also
  preset its prefixes. Needs the `build` extra; without the flag nothing
  changes. `lokf.schema.schema_context()` builds the context, and
  `authoring_context()` holds the fixes `lokf-build` applies to LOKF's own.
- `lokf adapt VOCAB.yaml` writes a published LinkML vocabulary as a LOKF
  domain schema beside `lokf.yaml`, to pass as `--schema` or import from a schema
  of your own: its own imports folded in, its root re-rooted on `Concept`,
  its identifier and `rdf:type` slots dropped for LOKF's, any other type
  designator demoted, every name it shares with `lokf.yaml` renamed with the
  IRI kept, two names with one canonical form kept apart the same way, class
  names CamelCased and slot names underscored, and the result verified with
  SchemaView. `just biolink` runs it over biolink-model 4.4.4
  (`examples/biolink/`, nothing upstream committed); `--check` guards a CI
  job. Needs only the core install.
- A project declares its domain schema once, as `[tool.lokf] schema` in the
  `pyproject.toml` above its bundle; `validate`, `convert`, `query`, `serve`,
  `export` and the MCP server read it when `--schema` is absent, and
  `validate`'s verdict names the domain schema it used. `export` also takes
  `--schema`, so `graph.nt` carries the domain's IRIs as `convert` does. A
  declared file that does not exist is an error, not a fall-back to core.
  `lokf.schema.project_schema()` finds it.
- `lokf vocab --all --json` and MCP `get_vocabulary(all=True)` report each
  slot's `pattern` and `required`, and each class's `slot_usage` including
  its `recommended` fields. Follow-up to [#61].
- `additionalType` (`schema:additionalType`) on `Concept`: the producer's
  `type` when it names no LOKF class.
- `revision` on `generated` and `verified[]` events (`lokf:revision`): the
  commit id, ETag or content digest of the resource the event checked,
  proposed for OKF in [knowledge-catalog#437]. Absent means unrecorded.
- `revised` on a concept (`lokf:revised`): the latest in-place edit as
  `{by, at}`, kept apart from `generated`, which then stays the production
  event, as [open-knowledge-format#28] settles it. The last meaningful change
  is the later of the two, so a bundle that restamps `generated.at` reads as
  before; trust summaries report it as `last_changed_at`, beside
  `revised_at`. `lokf validate` rejects a `revised.at` earlier than
  `generated.at`.
- `refuted` on a concept (`lokf:refuted`): the negative counterpart of
  `verified`, each `{by, at, reason}` a `lokf:Refutation`, as
  [open-knowledge-format#13] proposes it. A refutation is active while it is
  not older than the last meaningful change, and never changes the trust
  tier; trust summaries report `refuted` and `refuted_at`.

### Fixed

- `lokf export`, `lokf convert`, `lokf query` CONSTRUCT and the MCP server label
  blank nodes from content and fix their order, so one bundle gives the same
  bytes in N-Triples, Turtle, N3, TriG and JSON-LD.
- Turtle output writes schema.org terms as `schema:`, not rdflib's `schema1:`.
- Sorting N-Triples splits on newlines only, so a literal holding U+2028 no
  longer breaks `graph.nt`.
- A query rdflib cannot parse, such as one with an RDF 1.2 triple term, no
  longer slips a `SERVICE` past the refusal in `lokf serve` and `query`.
- `query_form` reads a query whose `PREFIX` or `BASE` shares its line, so a
  one-line ASK or CONSTRUCT is no longer run as a SELECT.
- `Registry.add` accepts an entry for a registered `base_iri` when it names the
  same release, so two registries that share a bundle can be merged.
- `lokf registry add` takes a bundle zip or its URL and records the archive and
  its `checksum`; local locations are written relative to the manifest.
- Registration now refuses explicit ids outside `base_iri` unless
  `--allow-foreign-ids` is given, and ids inside another member's namespace.
- An explicit `id` under a member's `base_iri` that differs from its file path
  now resolves to the concept that declares it.
- SHACL artifacts now match the authoring RDF projection, preserve separate
  Source/Citation shapes, and avoid false failures from inherited properties
  and fields sharing a predicate. Closed frontmatter checks remain in JSON Schema.
- Nested validation errors name the field path and unexpected provenance keys.
- A domain schema's slot named like a ParameterType value, such as `uri`
  or `date`, keeps its own IRI under `--schema` instead of projecting as a
  Parameter-kind class. LOKF's published context is unchanged.
- `lokf validate --check-refs` reads a slot the schema names with spaces
  (`in taxon`) by the key LinkML derives for frontmatter (`in_taxon`); it
  looked up the spaced name and never found the value. `lokf vocab --all`
  gives an imported class without `class_uri` its own schema's IRI, not
  `lokf:`.
- `lokf validate --check-refs` reads a `prefix:local` target as the CURIE it
  is: expanded under a prefix the schema declares, and external under one it
  does not, as the projection reads it. Previously a biolink slot's
  `NCBITaxon:9606` was checked as a relative ref and reported unresolved.
- `lokf validate --check-refs --schema` checks the relation slots a domain
  schema gets through `imports: [lokf]`. Previously it read only the
  domain schema file and not the schemas it imports, so it found no named
  relation slots (`isPartOf`, `about`, ...) and checked only
  `relations[].target`.
- `lokf validate --check-refs` reads a slot's range as LinkML does, through
  `slot_usage` and inheritance, so it also checks a slot a domain class ranges
  over `Concept` or a subclass, a slot inherited from a mixin, and a
  single-valued reference, a class attribute, and a slot whose `any_of`
  includes `Concept`, and skips a slot the concept's own class narrows to a
  string. It read only a slot's own range before.
- `lokf validate --schema` resolves the domain schema's imports next to the
  schema file. Previously it resolved them against the current directory, so
  `imports: [lokf]` failed unless lokf ran from the schema's own directory.
- The RDF projection dropped an unknown `type` (`BigQuery Table` left the
  node untyped; `Skill` minted an undeclared class). Both are now
  `lokf:Concept`, with the original string kept as `additionalType`, as
  SPEC §8 states. A class declared only in a domain schema (`--schema`)
  projects the same way, where it minted `lokf:<Class>` before.
- SPEC §8 names `lokf validate` as the strict producer-side check and
  `convert`/`query`/`serve` as the permissive OKF consumers; §9.1 states
  that the 0.8.0 patterns narrow nothing OKF defines.
- `lokf adapt -o <directory>` writes `<stem>_lokf.yaml` into that directory,
  or into a new one when the name ends in a slash, and `--check` reads it
  from there; it ended in a traceback before. The copy gets the mode a plain
  write gives, or keeps the mode of the file it replaces, where it was
  readable by its owner only.

### Internal

- The site's validation guide names `--check-resources`, `--check-excerpts`,
  `--root` and `--shacl`, and a toolkit page covers `lokf registry` and the
  files `lokf export` writes for it.
- Domain schemas documented as the sixth thing LOKF adds over OKF: SPEC §6.2, with pointers from §1, §2, §3, §6, §8, §9 and §12.
- A *Domain schemas* how-to guide on the site, with biolink-model and gist
  as the adapted vocabularies, and a toolkit page for `lokf adapt`; the validation guide now names `--schema`, `--check-refs`
  and `--check-ids`.

## [0.8.0] — 2026-09-16

Format version is unchanged: **LOKF v0.2**, realized by schema 0.8.0.

### Changed — validation is stricter

The schema now carries `pattern` constraints, which the generated
`lokf.schema.json` enforces. **A bundle that validated under 0.7.0 can fail
under 0.8.0** ([#69]):

| Field | Constraint |
|---|---|
| `base_iri` | absolute `http(s)`, ending in `/` or `#` |
| `generated.by`, `verified[].by` | `human:<id>`, `process:<id>`, or `<producer>/<version>` |
| `sources[].author` | any `<prefix>:<id>` or `<producer>/<version>` (looser than `by`) |
| `email` | an address shape |

`http_method` is now the closed `HttpMethod` enum — `GET`, `POST`, `PUT`,
`PATCH`, `DELETE`, `HEAD`, `OPTIONS`, uppercase. A lowercase or non-listed
verb no longer validates.

These are documented in [SPEC §9.1](./SPEC.md#91-field-constraints). If a
bundle trips one, the fix is normally in the bundle; a project that needs
different rules can validate against its own schema that `imports: [lokf]`
via `lokf validate --schema`.

### Added

- `lokf validate --check-refs` — referential integrity for typed relations. A
  relation target naming the bundle's own namespace must resolve to a concept
  in it, so a stale or invented IRI is caught instead of passing as a valid
  string. Scoped to the bundle's namespace, so external resources in
  `definedBy`/`source` are not errors. Opt-in. ([#79], closes [#64])
- `lokf vocab --all` and MCP `get_vocabulary(all=True)` — the full schema
  reference (classes, slots, value enums with descriptions), not just the
  typed-relation table. ([#74])
- `supporting_text` on `Source` (`linkml:excerpt`) — the exact quoted passage
  from a source, so a claim stays re-verifiable. ([#67])
- `recommended:` on `Metric` (`unit`, `formula`, `measures`), `GlossaryTerm`
  (`definition`) and `Service` (`endpoint`, `documentation`). Advisory schema
  metadata; no generator emits it yet. ([#69])

### Fixed

- The MCP server reported an empty `serverInfo.version`, so clients could not
  tell which `lokf` they were talking to. ([#80])
- `lokf validate` reported a bare "is not valid under any of the given
  schemas" for an undeclared frontmatter key. It now names the offending key
  and class, and an unrecognized `type:` points at `--schema` and the
  `imports: [lokf]` extension path. ([#77], closes [#73])
- `lokf new` appended a second terminator to a `#`-terminated `base_iri`,
  minting ids like `…#/thing`. ([#69])

### Internal

- `lokf-build` is byte-reproducible. Re-running the generators over an
  unmodified `lokf.yaml` used to rewrite ~2,575 lines; it now produces none.
  Wall-clock stamps dropped, the `CREATE INDEX` block sorted, set-valued
  `rdf:List`s sorted and blank nodes relabelled by content hash. A
  `generated-fresh` CI job now fails if the committed artifacts do not match
  a fresh build. ([#78])
- Slot descriptions capped at 400 characters, with rationale moved into
  `comments:`. ([#75])
- `base_iri` documented as an identifier namespace rather than a hyperlink —
  it need not resolve. ([#76])
- Docs guarded against drift: the package version quoted in prose, the
  existence of every documented `lokf` command, and root-doc links are now
  asserted by tests. ([#80])
- Dependency updates. ([#62], [#63], [#70], [#71], [#72])

[knowledge-catalog#437]: https://github.com/GoogleCloudPlatform/knowledge-catalog/issues/437
[knowledge-catalog#438]: https://github.com/GoogleCloudPlatform/knowledge-catalog/issues/438
[open-knowledge-format#13]: https://github.com/GoogleCloudPlatform/open-knowledge-format/issues/13
[open-knowledge-format#28]: https://github.com/GoogleCloudPlatform/open-knowledge-format/issues/28
[#61]: https://github.com/nicholsn/lokf/issues/61
[#62]: https://github.com/nicholsn/lokf/pull/62
[#63]: https://github.com/nicholsn/lokf/pull/63
[#64]: https://github.com/nicholsn/lokf/issues/64
[#67]: https://github.com/nicholsn/lokf/pull/67
[#69]: https://github.com/nicholsn/lokf/pull/69
[#70]: https://github.com/nicholsn/lokf/pull/70
[#71]: https://github.com/nicholsn/lokf/pull/71
[#72]: https://github.com/nicholsn/lokf/pull/72
[#73]: https://github.com/nicholsn/lokf/issues/73
[#74]: https://github.com/nicholsn/lokf/pull/74
[#75]: https://github.com/nicholsn/lokf/pull/75
[#76]: https://github.com/nicholsn/lokf/pull/76
[#77]: https://github.com/nicholsn/lokf/pull/77
[#78]: https://github.com/nicholsn/lokf/pull/78
[#79]: https://github.com/nicholsn/lokf/pull/79
[#80]: https://github.com/nicholsn/lokf/pull/80
[Unreleased]: https://github.com/nicholsn/lokf/compare/v0.13.0...HEAD
[0.13.0]: https://github.com/nicholsn/lokf/compare/v0.12.0...v0.13.0
[0.12.0]: https://github.com/nicholsn/lokf/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/nicholsn/lokf/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/nicholsn/lokf/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/nicholsn/lokf/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/nicholsn/lokf/compare/v0.7.0...v0.8.0
