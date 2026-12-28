"""The ``lokf`` command-line interface (Typer).

    lokf new my-kb                                    # scaffold a knowledge base
    lokf convert path/to/concept.md --format ttl      # markdown -> RDF
    lokf validate knowledge                           # assemble + validate a bundle
    lokf query examples/acme-knowledge "SELECT ..."   # SPARQL over a bundle
    lokf serve examples/acme-knowledge                # local SPARQL endpoint + viz
    lokf propose examples/acme-knowledge --apply      # typed relations from links
    lokf vocab                                        # the typed-relation vocabulary
    lokf vocab --all --json                           # the full vocabulary + descriptions
    lokf adapt biolink_model.yaml                     # a schema as a LOKF domain vocabulary
    lokf skills                                        # bundled agent skills
    lokf mcp                                           # run the MCP server
    lokf --version                                     # print the lokf version
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

import typer

app = typer.Typer(
    name="lokf",
    help="LOKF toolkit — author, convert, query, serve, and automate "
    "linked-open knowledge bundles.",
    no_args_is_help=True,
    add_completion=False,
)


def _err(message: str) -> None:
    typer.echo(message, err=True)


def _version_callback(value: bool) -> None:
    if value:
        from importlib.metadata import version

        typer.echo(f"lokf {version('lokf')}")
        raise typer.Exit()


@app.callback()
def _root(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        help="Show the lokf version and exit.",
        callback=_version_callback,
        is_eager=True,
    ),
) -> None:
    pass


# ---------------------------------------------------------------------------
# new
# ---------------------------------------------------------------------------
@app.command()
def new(
    name: str = typer.Argument(..., help="Directory name for the new knowledge base."),
    path: Path = typer.Option(Path("."), "--path", help="Where to create it."),
    title: Optional[str] = typer.Option(
        None, "--title", help="Human-readable title (default: derived from name)."
    ),
    base_iri: Optional[str] = typer.Option(
        None, "--base-iri",
        help="Bundle base IRI (default: https://example.org/<name>/).",
    ),
) -> None:
    """Scaffold a knowledge-base repo: bundle + Astro site with the graph browser + agent skills."""
    from lokf import scaffold

    try:
        root = scaffold.new(name, path=path, title=title, base_iri=base_iri)
    except FileExistsError as exc:
        _err(str(exc))
        raise typer.Exit(1)
    typer.echo(f"created {root}/")
    typer.echo(
        "next: cd in, `just setup && just dev` to preview (concept pages + /graph), "
        "edit knowledge/, then push and enable GitHub Pages (Source: GitHub Actions)."
    )


# ---------------------------------------------------------------------------
# convert
# ---------------------------------------------------------------------------
_SCHEMA_HELP = (
    "A domain vocabulary that `imports: [lokf]`, as passed to `lokf validate "
    "--schema`: project its classes and slots under their own IRIs rather than "
    "as lokf: terms. Default: the `[tool.lokf] schema` of the nearest "
    "pyproject.toml above the bundle. Needs lokf[build]."
)


def _shown(path: Path) -> str:
    """*path* relative to the working directory when it is under it."""
    try:
        return str(path.resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(path)


def _domain_schema(schema: Optional[Path], source: Path) -> Optional[Path]:
    """``--schema``, else the domain vocabulary the pyproject.toml above
    *source* declares. A declaration naming a missing file is an error, not a
    fall-back to core."""
    from lokf.schema import domain_schema

    try:
        return domain_schema(schema, source)
    except (FileNotFoundError, ValueError) as exc:
        _err(str(exc))
        raise typer.Exit(1)


def _schema_or_exit(schema: Optional[Path], source: Path) -> Optional[Path]:
    """Resolve the domain vocabulary and build its context up front, so a lean
    install without LinkML fails with an install hint rather than a traceback.
    The context is cached, so the projection that follows does not build it
    again. Returns the file to project under, ``None`` for core LOKF."""
    schema = _domain_schema(schema, source)
    if schema is None:
        return None
    from lokf.schema import schema_context

    try:
        schema_context(schema)
    except ModuleNotFoundError as exc:
        if not (exc.name or "").startswith("linkml"):
            raise
        _err(
            "--schema needs LinkML, which the core install leaves out.\n"
            "  install:  uv pip install 'lokf[build]'"
        )
        raise typer.Exit(1)
    return schema


@app.command()
def convert(
    source: Path = typer.Argument(
        ..., exists=True, help="A concept .md file or a bundle directory."
    ),
    format: str = typer.Option(
        "ttl", "--format", "-f", help="ttl | nt | jsonld | xml | n3 | trig."
    ),
    output: Optional[Path] = typer.Option(
        None, "--output", "-o", help="Write to this file instead of stdout."
    ),
    schema: Optional[Path] = typer.Option(
        None, "--schema", "-s", exists=True, dir_okay=False, help=_SCHEMA_HELP
    ),
) -> None:
    """Convert markdown (a concept or whole bundle) to RDF."""
    from lokf import rdf

    schema = _schema_or_exit(schema, source)
    try:
        data = rdf.serialize(source, format, schema=schema)
    except ValueError as exc:
        _err(str(exc))
        raise typer.Exit(2)
    except OSError as exc:
        _err(f"could not read {source}: {exc}")
        raise typer.Exit(1)
    if output is not None:
        output.write_text(data, encoding="utf-8")
        typer.echo(f"wrote {output}")
    else:
        typer.echo(data, nl=False)


# ---------------------------------------------------------------------------
# validate
# ---------------------------------------------------------------------------
@app.command()
def validate(
    bundle_dir: Path = typer.Argument(
        Path("knowledge"), exists=True, file_okay=False,
        help="A LOKF bundle directory to assemble and validate.",
    ),
    schema: Optional[Path] = typer.Option(
        None, "--schema", "-s", exists=True, dir_okay=False,
        help="Schema file (default: the `[tool.lokf] schema` of the nearest "
        "pyproject.toml above the bundle, else a local lokf.yaml checkout, else the copy "
        "packaged with lokf). Pass a domain vocabulary here to validate concepts "
        "that go beyond stock LOKF: a LinkML file that `imports: [lokf]` and adds "
        "the bundle's own types and keys.",
    ),
    check_refs: bool = typer.Option(
        False, "--check-refs",
        help="Also check that every typed-relation target in this bundle's own "
        "namespace (isPartOf, dependsOn, about, relations[].target, ...) "
        "resolves to a concept in the bundle - something JSON Schema cannot "
        "express. External resources are not checked.",
    ),
    shacl: bool = typer.Option(
        False, "--shacl", help="Also validate the projected RDF graph (requires lokf[shacl]).",
    ),
    check_resources: bool = typer.Option(
        False, "--check-resources",
        help="Check local resource paths; never fetch remote identifiers.",
    ),
    check_excerpts: bool = typer.Option(
        False, "--check-excerpts",
        help="Check that each sources[].excerpt occurs in its local resource; never fetch a URL.",
    ),
    root: Optional[Path] = typer.Option(
        None, "--root", exists=True, file_okay=False,
        help="Legacy resource root for --check-resources and --check-excerpts. "
        "OKF 0.3 uses the bundle boundary.",
    ),
    check_ids: bool = typer.Option(
        False, "--check-ids",
        help="Also check that every concept IRI is declared by one file. Two "
        "files with one `id` - a sync client's conflict copy, a pasted "
        "duplicate - each validate on their own and then merge into one "
        "subject in the graph, which neither JSON Schema nor SHACL can see.",
    ),
    strict: bool = typer.Option(
        False, "--strict",
        help="Fail on a content warning, such as one source id with different "
        "excerpts. A warning that a check left something unchecked stays a warning.",
    ),
) -> None:
    """Validate a local OKF or LOKF bundle.

    A root index declaring only OKF 0.3 selects open validation. Unknown types
    and extension keys are accepted at every level. A declared LOKF version
    or selected domain schema enables the LOKF producer checks.

    Works on any bundle directory. The schema is resolved from ``--schema`` if
    passed, otherwise from the ``[tool.lokf] schema`` the nearest
    ``pyproject.toml`` above the bundle declares, otherwise from a ``lokf.yaml`` found in the
    current directory or an ancestor, otherwise from the copy shipped inside
    the installed ``lokf`` package - so a bundle needs no schema file of its
    own to be validated. A concept using a type or frontmatter key this schema
    doesn't declare needs a domain vocabulary that ``imports: [lokf]`` and adds
    it - pass that file via ``--schema``, or declare it once in
    ``pyproject.toml``. The verdict names a domain vocabulary when one is used.

    ``--check-refs`` adds a referential-integrity pass: a relation target
    naming this bundle's own namespace must resolve to a concept in it, so a
    fabricated or stale IRI is caught instead of passing as a valid string.
    Targets outside the bundle's ``base_iri`` are left alone - slots like
    ``definedBy`` and ``source`` are defined as taking an external resource.

    ``--check-ids`` adds the other pass the schema cannot make, across files:
    every concept IRI declared by exactly one file. Both are opt-in so that
    the default stays the schema, as OKF's permissive stance intends.

    ``--check-resources`` resolves each local ``resource`` inside the
    resource root, and ``--check-excerpts`` finds each ``sources[].excerpt``
    in its local resource under the grammar of SPEC §9: whitespace collapsed,
    case folded, punctuation kept, ``...`` joining at most two spans in order
    inside one heading section. Neither fetches a URL.

    Reserved ``log.md`` files are also checked: malformed date headings are
    errors; duplicate dates and out-of-order groups are warnings. A source
    ``id`` that concepts give different excerpts is a warning: the id is one
    node in the graph, and ``--shacl`` allows it one excerpt.

    ``--strict`` turns these content warnings into errors. A warning that a
    check left something unchecked stays a warning.

    LOKF schema checks need LinkML, available with ``pip install
    'lokf[build]'`` (or ``uvx --from 'lokf[build]' lokf validate ...``).
    """
    from lokf.validation import validate_bundle

    report = validate_bundle(bundle_dir, schema=schema, check_ids=check_ids, check_refs=check_refs,
                             shacl=shacl, check_resources=check_resources, check_excerpts=check_excerpts,
                             root=root, strict=strict, emit=_err)
    if report.exit_code:
        raise typer.Exit(report.exit_code)
    schema = report.selected_schema
    excerpts = report.excerpts
    target = "OKF 0.3" if report.open_okf else "KnowledgeBundle"
    ok = (
        f"OK — {report.concept_count} concepts in {bundle_dir} validate "
        f"against {target}{f' ({_shown(schema)})' if schema else ''}."
    )
    if check_refs:
        ok += " All in-namespace relation targets resolve."
    if check_ids:
        ok += " Every IRI is declared by one file."
    if check_resources:
        ok += " Local resource checks completed."
    if check_excerpts:
        if excerpts["unchecked"]:
            ok += f" {excerpts['local']} local excerpts checked; {excerpts['unchecked']} local excerpts left unchecked"
        else:
            ok += " Every local excerpt is in its resource" if excerpts["local"] else " No local excerpt to check"
        ok += f"; {excerpts['remote']} on remote resources not fetched." if excerpts["remote"] else "."
    if shacl:
        ok += " RDF conforms to SHACL shapes."
    typer.echo(ok)


# ---------------------------------------------------------------------------
# tables
# ---------------------------------------------------------------------------
@app.command()
def tables(
    source: Path = typer.Argument(
        ..., exists=True, help="A bundle directory to project to tables."
    ),
    format: str = typer.Option(
        "csv", "--format", "-f",
        help="csv | parquet | sqlite | bigquery | athena",
    ),
    output: Path = typer.Option(
        Path("lokf-tables"), "--output", "-o",
        help="Output directory (or a .db path for sqlite).",
    ),
    engine: str = typer.Option("pandas", help="DataFrame engine: pandas | polars."),
    location: str = typer.Option(
        "gs://your-bucket/lokf", "--location",
        help="Parquet location referenced by the bigquery/athena DDL.",
    ),
) -> None:
    """Project a bundle to linked tables: one per concept type + a relations edge table.

    csv/parquet/sqlite write the data; bigquery/athena write the Parquet and
    print CREATE EXTERNAL TABLE DDL that registers it as a lakehouse.
    """
    from lokf import tables as t
    from lokf.model import load_bundle

    try:
        frames = t.to_frames(load_bundle(source), engine=engine)
    except ModuleNotFoundError as exc:
        _err(str(exc))
        raise typer.Exit(1)

    if format == "csv":
        typer.echo(f"wrote {t.write_csv(frames, output)}/")
    elif format == "parquet":
        typer.echo(f"wrote {t.write_parquet(frames, output)}/")
    elif format == "sqlite":
        typer.echo(f"wrote {t.to_sqlite(frames, output)}")
    elif format in ("bigquery", "athena"):
        t.write_parquet(frames, output)
        _err(f"# wrote Parquet to {output}/ ; register it with the DDL below")
        typer.echo(t.external_table_ddl(frames, format, location))
    else:
        _err(f"unknown format: {format} (csv | parquet | sqlite | bigquery | athena)")
        raise typer.Exit(2)


# ---------------------------------------------------------------------------
# query
# ---------------------------------------------------------------------------
@app.command()
def query(
    source: Path = typer.Argument(
        ..., exists=True, help="A bundle directory or concept file to load."
    ),
    sparql: str = typer.Argument(..., help="A SPARQL query (schema prefixes preset)."),
    format: str = typer.Option(
        "table", "--format", "-f", help="table | json | csv | tsv | ttl (CONSTRUCT)."
    ),
    schema: Optional[Path] = typer.Option(
        None, "--schema", "-s", exists=True, dir_okay=False,
        help=_SCHEMA_HELP + " Its prefixes are preset too.",
    ),
) -> None:
    """Run SPARQL over a knowledge base loaded into an in-memory store."""
    from lokf.store import GraphStore

    schema = _schema_or_exit(schema, source)
    _run_query(GraphStore.from_bundle(source, schema=schema), sparql, format)


def _run_query(store, sparql: str, format: str) -> None:
    """Run *sparql* on *store* and print it in *format* (shared by
    ``query`` and ``registry query``)."""
    from lokf.store import query_form

    form = query_form(sparql)
    try:
        if form in ("construct", "describe"):
            fmt = "ttl" if format == "table" else format
            typer.echo(store.construct(sparql, fmt=fmt), nl=False)
        elif format == "table" and form == "ask":
            # An ASK answer is a boolean, not rows: `select` would reach for
            # `.variables` on it and fail.
            typer.echo("true" if store.ask(sparql) else "false")
        elif format == "table":
            _print_rows(store.select(sparql))
        else:
            typer.echo(store.serialize_results(sparql, format).decode("utf-8"), nl=False)
    except Exception as exc:  # noqa: BLE001 — surface SPARQL errors to the user
        _err(f"query failed: {exc}")
        raise typer.Exit(1)


def _print_rows(rows: list[dict]) -> None:
    if not rows:
        typer.echo("(no results)")
        return
    cols = list(dict.fromkeys(k for row in rows for k in row))
    widths = {c: max(len(c), *(len(str(r.get(c, ""))) for r in rows)) for c in cols}
    typer.echo("  ".join(c.ljust(widths[c]) for c in cols))
    for row in rows:
        typer.echo("  ".join(str(row.get(c, "")).ljust(widths[c]) for c in cols))


# ---------------------------------------------------------------------------
# serve
# ---------------------------------------------------------------------------
@app.command()
def serve(
    source: Path = typer.Argument(
        ..., exists=True, help="A bundle directory or concept file to publish."
    ),
    host: str = typer.Option("127.0.0.1", help="Bind host."),
    port: int = typer.Option(8000, help="Bind port."),
    schema: Optional[Path] = typer.Option(
        None, "--schema", "-s", exists=True, dir_okay=False,
        help=_SCHEMA_HELP + " Its prefixes are preset too.",
    ),
) -> None:
    """Publish a knowledge base locally: SPARQL endpoint + live graph viz."""
    from lokf.server import serve as run_server

    schema = _schema_or_exit(schema, source)
    run_server(source, host=host, port=port, schema=schema)


# ---------------------------------------------------------------------------
# propose
# ---------------------------------------------------------------------------
@app.command()
def propose(
    bundle_dir: Path = typer.Argument(
        ..., exists=True, file_okay=False, help="A LOKF bundle directory."
    ),
    apply_: bool = typer.Option(
        False, "--apply", help="Write accepted proposals into frontmatter."
    ),
    min_confidence: float = typer.Option(
        0.0, "--min-confidence", metavar="F", help="Drop proposals below this."
    ),
    json_: bool = typer.Option(
        False, "--json", help="Emit JSON instead of a table (composes with --apply)."
    ),
    schema: Optional[Path] = typer.Option(None, "--schema", help="Override the bundle's declared schema."),
) -> None:
    """Propose typed relations from markdown links in concept bodies."""
    from lokf.model import load_bundle
    from lokf.propose import apply, proposal_row
    from lokf.propose import propose as propose_relations
    vocab, _ = _discover_or_exit(bundle_dir, schema)
    bundle = load_bundle(bundle_dir)
    if not bundle.concepts:
        _err(f"no concepts found in {bundle_dir}")
        raise typer.Exit(1)
    proposals = [
        p
        for p in propose_relations(bundle, vocab)
        if p.confidence >= min_confidence
    ]
    applied: list = []
    if apply_:
        applied = apply(proposals, min_confidence=min_confidence)
    applied_ids = {id(p) for p in applied}

    if json_:
        ids = applied_ids if apply_ else None
        rows = [proposal_row(p, ids) for p in proposals]
        typer.echo(json.dumps(rows, indent=2))
        return

    if not proposals:
        typer.echo("no proposals.")
        return
    _print_proposals(proposals)
    if apply_:
        typer.echo("")
        for p in applied:
            typer.echo(f"wrote {p.relation.name} -> {p.target_iri} in {p.source.path}")
        typer.echo(f"applied {len(applied)} of {len(proposals)} proposal(s).")


def _print_proposals(proposals) -> None:
    header = ("SOURCE", "LINK", "PREDICATE", "CONF", "RATIONALE")
    rows = [
        (
            p.source.concept_id,
            p.link.text,
            p.relation.curie,
            f"{p.confidence:.2f}",
            p.rationale,
        )
        for p in proposals
    ]
    widths = [max(len(r[i]) for r in (header, *rows)) for i in range(4)]
    for row in (header, *rows):
        cells = [row[i].ljust(widths[i]) for i in range(4)]
        typer.echo("  ".join([*cells, row[4]]))


# ---------------------------------------------------------------------------
# vocab
# ---------------------------------------------------------------------------
@app.command()
def vocab(
    json_: bool = typer.Option(False, "--json", help="Emit JSON instead of a table."),
    all_: bool = typer.Option(
        False,
        "--all",
        "-a",
        help="Emit the full vocabulary - classes, slots, and value enums with their "
        "descriptions - not just the typed relations.",
    ),
    bundle: Optional[Path] = typer.Option(None, "--bundle", help="Bundle, concept or project path for schema discovery."),
    schema: Optional[Path] = typer.Option(None, "--schema", help="Explicit schema; takes precedence over --bundle."),
    include_metadata: bool = typer.Option(False, "--include-metadata", help="Include schema/import identity; requires --json."),
) -> None:
    """Show the typed-relation vocabulary; pass --all for the full schema reference."""
    if include_metadata and not json_:
        _err("--include-metadata requires --json")
        raise typer.Exit(1)
    v, metadata = _discover_or_exit(bundle, schema, include_metadata=include_metadata)
    if all_:
        manifest = v.manifest()
        if include_metadata:
            manifest["schema_metadata"] = metadata
        if json_:
            typer.echo(json.dumps(manifest, indent=2))
            return
        _echo_vocab_manifest(manifest)
        return
    relations = v.relations()
    if json_:
        rows = [r.as_row() for r in relations]
        result = {"relations": rows, "schema_metadata": metadata} if include_metadata else rows
        typer.echo(json.dumps(result, indent=2))
        return
    if not relations:
        return
    name_w = max(len(r.name) for r in relations)
    curie_w = max(len(r.curie) for r in relations)
    for r in relations:
        key = "slot" if r.is_slot else "rel "
        typer.echo(
            f"{r.name.ljust(name_w)}  {key}  {r.curie.ljust(curie_w)}  {r.description}"
        )


def _discover_or_exit(bundle, schema, *, include_metadata=False):
    import yaml
    from lokf.schema import discover_vocabulary

    try:
        return discover_vocabulary(bundle, schema, include_metadata=include_metadata)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        _err(str(exc))
        raise typer.Exit(1) from exc


def _echo_vocab_manifest(manifest: dict) -> None:
    """Render the full vocabulary as readable sections (the non-JSON `--all`)."""

    def section(title: str, rows: list[dict]) -> None:
        typer.echo(f"# {title}")
        for row in rows:
            label = row.get("name") or row.get("value") or ""
            if row.get("class"):
                label = f"{row['class']}.{label}"
            typer.echo(f"  {label}  -  {row.get('description', '')}")

    section("Classes", manifest["classes"])
    section("Slots", manifest["slots"])
    for enum_name, values in manifest["enums"].items():
        section(enum_name, values)


# ---------------------------------------------------------------------------
# adapt — a published schema becomes a domain vocabulary; SPEC §6.2
# ---------------------------------------------------------------------------
@app.command()
def adapt(
    vocab: Path = typer.Argument(
        ..., exists=True, dir_okay=False, metavar="schema",
        help="A published LinkML schema: its root file. With --again, the copy to write again.",
    ),
    # A string, not a Path: Path drops the trailing slash that marks a new
    # directory.
    output: Optional[str] = typer.Option(
        None, "--output", "-o", metavar="PATH",
        help="Where to write the copy: a file, or a directory that gets <stem>_lokf.yaml, "
        "with a trailing slash for a new one (default: beside the input).",
    ),
    root: list[str] = typer.Option(
        [], "--root",
        help="A class to re-root on Concept, as the schema names it; repeatable. "
        "Default: every rootless, non-mixin class that carries the schema's identifier.",
    ),
    lokf: Optional[Path] = typer.Option(
        None, "--lokf", exists=True, dir_okay=False,
        help="The lokf.yaml the copy must share no name with (default: a local "
        "checkout, else the copy packaged with lokf).",
    ),
    beside: list[Path] = typer.Option(
        [], "--beside", exists=True, dir_okay=False,
        help="Another domain vocabulary the copy will share a host with; repeatable. "
        "Avoid its element and attribute names and verify the combined imports.",
    ),
    prefix: Optional[str] = typer.Option(
        None, "--prefix",
        help="Prefix for renamed elements (default: the schema's default_prefix).",
    ),
    fold: list[str] = typer.Option(
        [], "--fold", metavar="SCHEMA_SLOT=LOKF_SLOT",
        help="Fold one of the schema's slots, or a class attribute as Class.attr, into the LOKF slot "
        "it means; repeatable. A slot whose IRI matches one of Concept's slots folds "
        "without this flag.",
    ),
    keep: list[str] = typer.Option(
        [], "--keep", metavar="SCHEMA_SLOT",
        help="Leave one of the schema's slots, or a Class.attr attribute, out of the fold by IRI; "
        "repeatable. It is renamed, or left as it is, as if no IRI matched.",
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Report the moves; write nothing."),
    check: bool = typer.Option(
        False, "--check",
        help="Write nothing; exit 1 unless --output already holds exactly this copy "
        "and it verifies beside lokf.yaml. For CI, when either schema moves.",
    ),
    again: bool = typer.Option(
        False, "--again",
        help="Write a copy again with the arguments its own header records: name the "
        "copy in place of the schema, and give no other option but --check or --dry-run.",
    ),
) -> None:
    """Copy a published LinkML schema into a LOKF domain vocabulary beside lokf.yaml."""
    from lokf import adapt as adapter
    from lokf.schema import schema_path

    import os
    import shlex
    import tempfile

    import yaml

    if again:
        if output is not None or root or lokf or beside or prefix or fold or keep:
            _err("--again takes its arguments from the copy; give only --check or --dry-run with it.")
            raise typer.Exit(2)
        copy = vocab
        recorded = adapter.recorded_arguments(copy)
        if not recorded:
            _err(f"{copy} records no arguments; run `lokf adapt` over its source once, with them.")
            raise typer.Exit(1)
        output, vocab, values = str(copy), copy.parent / recorded[0], recorded[1:]
        takes = {"--root": root, "--fold": fold, "--keep": keep, "--beside": beside}
        while values:
            option = values.pop(0)
            if not values or option not in {*takes, "--prefix", "--lokf"}:
                _err(f"{copy} records an argument this lokf does not read: {option}")
                raise typer.Exit(1)
            value = values.pop(0)
            if option == "--prefix":
                prefix = value
            elif option == "--lokf":
                lokf = copy.parent / value
            elif option == "--beside":
                beside.append(copy.parent / value)
            else:
                takes[option].append(value)
        for path in (vocab, *([lokf] if lokf else []), *beside):
            if not path.is_file():
                _err(f"{copy} was written from {path}, which is not there.")
                raise typer.Exit(1)

    folds: dict[str, str] = {}
    for pair in fold:
        want, _, target = (part.strip() for part in pair.partition("="))
        if not (want and target):
            raise typer.BadParameter(f"{pair!r} is not SCHEMA_SLOT=LOKF_SLOT", param_hint="--fold")
        if folds.setdefault(want, target) != target:
            raise typer.BadParameter(f"{want} is folded into two slots", param_hint="--fold")
    default_name = f"{vocab.stem}_lokf.yaml"
    if output is None:
        out = vocab.with_name(default_name)
    elif output.endswith(("/", os.sep)) or Path(output).is_dir():
        # A directory, existing or new, gets the default name inside it, since
        # the candidate cannot be renamed over a directory. A trailing slash is
        # the only sign of a directory that does not exist yet.
        out = Path(output) / default_name
    else:
        out = Path(output)
    if out.resolve() in {path.resolve() for path in beside}:
        _err(f"{out} is a --beside input; write the copy elsewhere.")
        raise typer.Exit(2)
    if out.resolve() == vocab.resolve():
        _err(f"{out} is the input; pass --output to write the copy elsewhere.")
        raise typer.Exit(2)
    try:
        lokf_path = schema_path(lokf)
        schema, report = adapter.adapt(
            vocab, lokf=lokf, roots=root, prefix=prefix, name=out.stem, folds=folds, keep=keep, beside=beside,
        )
    except (FileNotFoundError, ValueError, yaml.YAMLError) as exc:
        _err(str(exc))
        raise typer.Exit(1)
    def from_copy(path: Path) -> str:
        """A path as the copy's header records it: from the copy's folder."""
        try:
            return Path(os.path.relpath(path.resolve(), out.parent.resolve())).as_posix()
        except ValueError:  # another drive on Windows
            return path.resolve().as_posix()

    arguments = [from_copy(vocab)]
    for name in root:
        arguments += ["--root", name]
    if prefix:
        arguments += ["--prefix", prefix]
    for want, target in folds.items():
        arguments += ["--fold", f"{want}={target}"]
    for name in keep:
        arguments += ["--keep", name]
    for path in beside:
        arguments += ["--beside", from_copy(path)]
    if lokf:
        arguments += ["--lokf", from_copy(lokf)]
    text = adapter.dump(schema, adapter.header(report, shlex.join(arguments)))
    typer.echo(f"{report.source} -> {out}")
    for line in report.lines():
        typer.echo(f"  {line}")
    if report.problems:
        raise typer.Exit(1)
    if check:
        if not out.exists():
            _err(f"{out} does not exist; run without --check to write it.")
            raise typer.Exit(1)
        # A copy written before the header recorded its arguments is held to
        # the same text without that line.
        held = out.read_text(encoding="utf-8")
        if adapter.recorded_arguments(out) is None:
            text = adapter.dump(schema, adapter.header(report))
        if held != text:
            _err(f"{out} is stale: it differs from a fresh `lokf adapt` over {vocab.name} and {lokf_path.name}.")
            raise typer.Exit(1)
    if dry_run or check:
        # Verify what would be written, so a dry run reports what a real one would.
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / out.name
            probe.write_text(text, encoding="utf-8")
            problems = adapter.verify(probe, lokf_path, beside=beside)
    else:
        # Verify a candidate beside the output and replace it only then, so a
        # copy that fails never overwrites one that worked.
        out.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=out.parent, prefix=f".{out.stem}.", suffix=".yaml")
        candidate = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            # mkstemp makes the file readable by its owner only. Keep the mode
            # of the copy it replaces, or give a new one what a plain write
            # would under the current umask.
            if out.exists():
                mode = out.stat().st_mode & 0o777
            else:
                umask = os.umask(0)
                os.umask(umask)
                mode = 0o666 & ~umask
            candidate.chmod(mode)
            problems = adapter.verify(candidate, lokf_path, beside=beside)
            if not problems:
                os.replace(candidate, out)
        finally:
            candidate.unlink(missing_ok=True)
    for p in problems:
        _err(f"  problem: {p}")
    if problems:
        raise typer.Exit(1)
    typer.echo(f"  verified beside {lokf_path.name}{' (dry run, nothing written)' if dry_run else ''}")
    typer.echo("It is a LOKF domain vocabulary: pass it as --schema, or import it from one of your own beside lokf.yaml:")
    typer.echo(f"  imports: [linkml:types, lokf, {out.stem}]")


# ---------------------------------------------------------------------------
# skills
# ---------------------------------------------------------------------------
@app.command()
def skills(
    action: str = typer.Argument("list", help="list | path | install"),
    dest: Optional[Path] = typer.Option(
        None, "--dest", help="Target for `install` (default: .claude/skills)."
    ),
) -> None:
    """List, locate, or install the bundled agent skills."""
    from lokf import agentskills

    if action == "path":
        typer.echo(str(agentskills.skills_dir()))
    elif action == "list":
        for name, summary in agentskills.list_skills():
            typer.echo(f"{name}\t{summary}")
    elif action == "install":
        target = agentskills.install(dest)
        count = len(list(target.glob("*/SKILL.md")))
        typer.echo(f"installed {count} skills into {target}")
    else:
        _err(f"unknown action {action!r}; choose list | path | install")
        raise typer.Exit(2)


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------
_VIEW_PLAN_FORMAT = "lokf:compiled-views-v1"


def _remove_generated_view_plan(path: Path) -> None:
    # An export destination can also hold a site's own public assets. Inspect
    # only the first member of our compact serialization before removing it.
    if path.is_symlink() or not path.is_file():
        return
    prefix = f'{{"format":"{_VIEW_PLAN_FORMAT}",'.encode("utf-8")
    try:
        with path.open("rb") as stream:
            generated = stream.read(len(prefix)) == prefix
    except OSError:
        return
    if generated:
        path.unlink(missing_ok=True)


@app.command()
def export(
    bundle_dir: Path = typer.Argument(
        ..., exists=True, file_okay=False, help="A LOKF bundle directory."
    ),
    out_dir: Path = typer.Option(
        ...,
        "--out-dir",
        "-d",
        help="Directory to write graph.json, datasets.jsonld, graph.nt, concepts.jsonld.",
    ),
    source_base: Optional[str] = typer.Option(
        None, "--source-base", help="URL prefix for a node's source file (graph meta)."
    ),
    schema: Optional[Path] = typer.Option(
        None, "--schema", "-s", exists=True, dir_okay=False, help=_SCHEMA_HELP
    ),
    schema_docs: bool = typer.Option(
        False, "--schema-docs", help="Also export the resolved data model as schema.json.",
    ),
    views: Optional[Path] = typer.Option(
        None, "--views", exists=True, dir_okay=False,
        help="Compile a static-site view manifest into views.json alongside the graph.",
    ),
) -> None:
    """Export a bundle's artifacts for a static site — and a registry — to consume.

    Writes four files (the *producer contract* a meta-lokf registry harvests):

    - ``graph.json`` — cytoscape.js elements (typed-relation edges) plus
      ``meta.source_base`` and ``meta.vocabulary``, the schema's titles for
      the types, relations and fields the graph uses; drives the docs-site
      graph explorer and the labels on a generated site.
    - ``datasets.jsonld`` — schema.org Dataset docs for Google Dataset Search.
    - ``graph.nt`` — the whole bundle as N-Triples; the RDF a registry loads
      into its federated store for cross-bundle SPARQL.
    - ``concepts.jsonld`` — every concept's frontmatter + body under one
      ``@context``/``@graph``; lets a registry read a foreign concept's source
      document offline, without re-fetching the markdown.

    With ``--schema-docs``, also write ``schema.json`` with the resolved LinkML
    definitions for the schema browser. Use ``--schema`` to select a domain
    vocabulary explicitly, or declare it in the project's pyproject.toml.

    With ``--views lokf.views.yaml``, also write ``views.json`` for the site's
    navigation indexes, concept sections, and return links. A subsequent
    successful export without a manifest removes that generated plan.
    """
    from lokf import rdf
    from lokf.export import dataset_search_jsonld, to_cytoscape, vocabulary_meta
    from lokf.model import load_bundle
    from lokf.schema import schema_context, vocabulary

    # Under a domain vocabulary the four files carry its IRIs, as convert does,
    # so a registry sees `a analytics:Dashboard`, not `a lokf:Concept`.
    schema = _schema_or_exit(schema, bundle_dir)
    vocab = vocabulary(schema)
    bundle = load_bundle(bundle_dir)
    graph = to_cytoscape(bundle, vocab)
    graph["meta"] = {"source_base": source_base} if source_base else {}
    graph["meta"]["vocabulary"] = vocabulary_meta(graph, vocab)
    view_plan = None
    if views is not None:
        from lokf.views import compile_views

        try:
            view_plan = compile_views(views, bundle, vocab, graph)
        except (ValueError, OSError) as exc:
            _err(str(exc))
            raise typer.Exit(2)
    documentation = None
    if schema_docs:
        from lokf.schema_docs import schema_documentation
        documentation = schema_documentation(schema)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "graph.json").write_text(json.dumps(graph, indent=2), encoding="utf-8")
    (out_dir / "datasets.jsonld").write_text(
        json.dumps(dataset_search_jsonld(bundle, vocab), indent=2), encoding="utf-8"
    )
    (out_dir / "graph.nt").write_text(rdf.serialize(bundle_dir, "nt", schema=schema), encoding="utf-8")
    # Preserve footnote labels for Markdown readers without adding RDF triples.
    ctx = [schema_context(schema), {"@base": bundle.projection_base, rdf.FOOTNOTE_KEY: None}]
    docs = rdf.jsonld_nodes((bundle.projected_doc(c) for c in bundle.concepts), schema,
                           base=bundle.projection_base, context=ctx, authored=rdf.FOOTNOTE_KEY)
    (out_dir / "concepts.jsonld").write_text(
        json.dumps({"@context": ctx, "@graph": docs}, indent=2),
        encoding="utf-8",
    )
    if documentation is not None:
        (out_dir / "schema.json").write_text(
            json.dumps(documentation, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    view_path = out_dir / "views.json"
    if view_plan is not None:
        view_path.write_text(
            json.dumps({"format": _VIEW_PLAN_FORMAT, **view_plan}, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        for diagnostic in view_plan.get("diagnostics", []):
            typer.echo(diagnostic)
    else:
        _remove_generated_view_plan(view_path)
    typer.echo(
        f"wrote {out_dir}/graph.json ({len(graph['nodes'])} nodes, "
        f"{len(graph['edges'])} edges), datasets.jsonld, graph.nt, "
        f"and concepts.jsonld ({len(bundle.concepts)} concepts)"
    )


# ---------------------------------------------------------------------------
# MCP — stdio by default, or one loopback endpoint per operator-selected server
# ---------------------------------------------------------------------------
def _request_bytes(ctx: typer.Context, value: Optional[int]) -> Optional[int]:
    # Validate before opening a store or fetching the registry, in either option order.
    if value is not None and ctx.params.get("http_port") is None:
        raise typer.BadParameter("requires --http-port")
    return value


_HTTP_PORT = typer.Option(
    None, "--http-port", min=0, max=65535, is_eager=True,
    help="Serve Streamable HTTP on 127.0.0.1 at /mcp behind an authenticated proxy. Default: stdio.",
)
_REQUEST_BYTES = typer.Option(
    None, "--max-request-bytes", min=1, callback=_request_bytes,
    help="Limit each HTTP request body, including JSON framing (default 4 MiB).",
)
_RESPONSE_BYTES = typer.Option(
    None, "--max-response-bytes", min=1024,
    help="Limit encoded MCP read results on stdio and HTTP (default 2 MiB).",
)
_MAX_ROWS = typer.Option(
    None, "--max-rows", min=1, help="Limit SELECT rows or concepts per response (default 1000).",
)
_MAX_TRIPLES = typer.Option(
    None, "--max-triples", min=1, help="Limit triples per graph response (default 2000).",
)


def _run_mcp(server, port, max_request_bytes, max_response_bytes, max_rows=None, max_triples=None):
    from lokf import mcp_pages as pages

    server.max_response_bytes = max_response_bytes or pages.RESPONSE_BYTES
    server.max_rows = max_rows or pages.ROWS_MAX
    server.max_triples = max_triples or pages.TRIPLES_MAX
    if port is None:
        server.run(transport="stdio")
        return

    import uvicorn
    from mcp.server.transport_security import TransportSecuritySettings

    # One audience per process. Only the authenticating proxy should reach
    # this socket. Accept machine clients without a browser Origin.
    hosts = [f"{host}:{port or '*'}" for host in ("127.0.0.1", "localhost")]
    if port == 80:
        hosts.extend(["127.0.0.1", "localhost"])  # HTTP clients omit the default port.
    security = TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=[])
    endpoint = server.streamable_http_app(
        stateless_http=True, json_response=True, transport_security=security,
        max_request_body_size=max_request_bytes or 4 * 1024 * 1024,
    )
    uvicorn.run(endpoint, host="127.0.0.1", port=port, proxy_headers=False, ws="none",
                access_log=False, limit_concurrency=32)


@app.command()
def mcp(
    http_port: Optional[int] = _HTTP_PORT,
    max_request_bytes: Optional[int] = _REQUEST_BYTES,
    max_response_bytes: Optional[int] = _RESPONSE_BYTES,
    max_rows: Optional[int] = _MAX_ROWS,
    max_triples: Optional[int] = _MAX_TRIPLES,
    bundle: Optional[Path] = typer.Option(None, "--bundle", exists=True, file_okay=False,
                                          help="The single read-only bundle to expose over HTTP."),
    root: Optional[Path] = typer.Option(None, "--root", exists=True, file_okay=False,
                                        help="Trusted project and resource root for HTTP (default: the bundle)."),
) -> None:
    """Run the LOKF toolkit MCP server."""
    from lokf.mcp_server import build_server, server

    if http_port is None:
        if bundle is not None or root is not None:
            raise typer.BadParameter("--bundle and --root require --http-port")
    else:
        if bundle is None:
            raise typer.BadParameter("--http-port requires --bundle")
        try:
            server = build_server(bundle, root=root)
        except Exception as exc:
            _err(f"cannot serve bundle: {exc}")
            raise typer.Exit(1)
    _run_mcp(server, http_port, max_request_bytes, max_response_bytes, max_rows, max_triples)


def mcp_main() -> None:
    """The standalone lokf-mcp entry point takes the same options as lokf mcp."""
    typer.run(mcp)


snapshot_app = typer.Typer(help="Capture and read immutable knowledge revisions.", no_args_is_help=True)
app.add_typer(snapshot_app, name="snapshot")


@snapshot_app.command("capture")
def snapshot_capture(
    source: Path = typer.Argument(..., exists=True, help="Bundle directory or registry manifest."),
    store: Path = typer.Option(..., "--store", dir_okay=False, help="SQLite file retaining captured revisions."),
    clear_member: list[str] = typer.Option([], "--clear-member", help="Permit this sensitive member in the store."),
) -> None:
    """Capture all members and advance the head after the complete capture succeeds."""
    from lokf.snapshots import capture_snapshot

    try:
        receipt = capture_snapshot(source, store, cleared_members=clear_member)
    except Exception as exc:
        _err(f"cannot capture snapshot: {exc}")
        raise typer.Exit(1)
    typer.echo(json.dumps(receipt, indent=2))


@snapshot_app.command("mcp")
def snapshot_mcp(
    store: Path = typer.Option(..., "--store", exists=True, dir_okay=False, help="Snapshot store to read."),
    http_port: Optional[int] = _HTTP_PORT,
    max_request_bytes: Optional[int] = _REQUEST_BYTES,
    max_response_bytes: Optional[int] = _RESPONSE_BYTES,
    max_rows: Optional[int] = _MAX_ROWS,
    max_triples: Optional[int] = _MAX_TRIPLES,
) -> None:
    """Serve captured documents, graphs and vocabularies over read-only MCP."""
    import sqlite3
    from lokf.snapshots import SnapshotReader, build_server

    try:
        reader = SnapshotReader(store)
    except (ValueError, OSError, sqlite3.Error) as exc:
        _err(f"cannot open snapshot store: {exc}")
        raise typer.Exit(1)
    _run_mcp(build_server(reader), http_port, max_request_bytes, max_response_bytes, max_rows, max_triples)


# ---------------------------------------------------------------------------
# managed — publish one validated bundle
# ---------------------------------------------------------------------------
managed_app = typer.Typer(help="Publish validated changes to a managed bundle.", no_args_is_help=True)
app.add_typer(managed_app, name="managed")


def _managed_result(fn, *args, **kwargs):
    try:
        result = fn(*args, **kwargs)
    except Exception as exc:
        _err(str(exc))
        raise typer.Exit(1)
    if result is not None:
        typer.echo(json.dumps(result, indent=2))
        if result.get("outcome") not in (None, "published"):
            raise typer.Exit(1)


@managed_app.command("init")
def managed_init(
    source: Path = typer.Argument(..., exists=True, file_okay=False),
    store: Path = typer.Option(..., "--store", dir_okay=False),
    writer: list[str] = typer.Option(..., "--writer", help="Allowed writer. Repeat for each identity."),
    root: Optional[Path] = typer.Option(None, "--root", exists=True, file_okay=False,
                                       help="Dedicated resource tree containing the bundle. Defaults to SOURCE."),
    shacl: bool = typer.Option(False, "--shacl"),
    strict: bool = typer.Option(False, "--strict"),
) -> None:
    """Validate and import a bundle into a fresh managed store."""
    from lokf.authoring import initialize_store

    _managed_result(initialize_store, source, store, writers=writer, root=root, shacl=shacl, strict=strict)


@managed_app.command("configure")
def managed_configure(
    store: Path = typer.Option(..., "--store", exists=True, dir_okay=False),
    writer: list[str] = typer.Option([], "--writer", help="Repeat for each allowed writer. Omit to revoke all."),
    shacl: bool = typer.Option(False, "--shacl"),
    strict: bool = typer.Option(False, "--strict"),
) -> None:
    """Replace the entire writer list and validation policy."""
    from lokf.authoring import configure_store

    _managed_result(configure_store, store, writers=writer, shacl=shacl, strict=strict)


@managed_app.command("head")
def managed_head(store: Path = typer.Option(..., "--store"), writer: str = typer.Option(..., "--writer")) -> None:
    """Print the current generation and snapshot."""
    from lokf.authoring import ManagedBundle

    _managed_result(lambda: ManagedBundle(store, writer).get_publication())


@managed_app.command("apply")
def managed_apply(
    changes: Path = typer.Argument(..., exists=True, dir_okay=False, help="JSON array of concept changes."),
    store: Path = typer.Option(..., "--store"),
    writer: str = typer.Option(..., "--writer"),
    expected_generation: str = typer.Option(..., "--expected-generation"),
    operation_id: str = typer.Option(..., "--operation-id"),
) -> None:
    """Publish a batch, or recover the receipt of an identical request."""
    from lokf.authoring import ManagedBundle

    def apply():
        batch = json.loads(changes.read_text(encoding="utf-8"))
        return ManagedBundle(store, writer).apply_changes(expected_generation, operation_id, batch)

    _managed_result(apply)


@managed_app.command("inspect")
def managed_inspect(operation_id: str, store: Path = typer.Option(..., "--store"),
                    writer: str = typer.Option(..., "--writer")) -> None:
    """Look up one writer's operation after an interrupted request."""
    from lokf.authoring import ManagedBundle

    _managed_result(lambda: ManagedBundle(store, writer).inspect_operation(operation_id))


@managed_app.command("mcp")
def managed_mcp(
    store: Path = typer.Option(..., "--store"),
    writer: str = typer.Option(..., "--writer"),
    http_port: Optional[int] = _HTTP_PORT,
    max_request_bytes: Optional[int] = _REQUEST_BYTES,
    max_response_bytes: Optional[int] = _RESPONSE_BYTES,
) -> None:
    """Serve managed authoring over MCP with a host-assigned writer identity."""
    from lokf.authoring import ManagedBundle, build_server

    try:
        server = build_server(ManagedBundle(store, writer))
    except Exception as exc:
        _err(str(exc))
        raise typer.Exit(1)
    _run_mcp(server, http_port, max_request_bytes, max_response_bytes)


# ---------------------------------------------------------------------------
# registry — federate multiple bundles (meta-lokf); see SPEC §11
# ---------------------------------------------------------------------------
registry_app = typer.Typer(
    help="Federate bundles: a registry of LOKF bundles (meta-lokf).",
    no_args_is_help=True,
)
app.add_typer(registry_app, name="registry")


@registry_app.command("init")
def registry_init(
    registry: Path = typer.Option(
        Path("lokf-registry.yaml"), "--registry", "-r", help="Manifest path to create."
    ),
    catalog_id: str = typer.Option("", "--id", help="Registry IRI (dcat:Catalog @id)."),
    title: str = typer.Option("", "--title", help="Registry title."),
) -> None:
    """Scaffold an empty registry manifest."""
    from lokf.registry import Registry

    if registry.exists():
        _err(f"{registry} already exists")
        raise typer.Exit(1)
    Registry(path=registry, id=catalog_id, title=title).save()
    typer.echo(f"wrote {registry}")


def _beside(registry: Path, location: str) -> str:
    """*location*, a local path, relative to the manifest's directory."""
    import os

    return Path(os.path.relpath(Path(location).resolve(), registry.resolve().parent)).as_posix()


def _manifest(registry: Path):
    """Load *registry*, or exit cleanly when it is missing or malformed."""
    from lokf.registry import load_registry

    if not registry.exists():
        _err(f"{registry} not found — run `lokf registry init` first")
        raise typer.Exit(1)
    try:
        return load_registry(registry)
    except (ValueError, OSError) as exc:
        _err(f"cannot read the registry: {exc}")
        raise typer.Exit(1)


@registry_app.command("add")
def registry_add(
    source: str = typer.Argument(
        ...,
        help="A local LOKF bundle directory, a bundle zip, or the URL of one.",
    ),
    registry: Path = typer.Option(
        Path("lokf-registry.yaml"), "--registry", "-r", help="Manifest to append to."
    ),
    source_base: Optional[str] = typer.Option(
        None,
        "--source-base",
        help="URL prefix for source .md files. Without it a directory's files are "
        "found through its path, and a zip's have no URL.",
    ),
    checksum: Optional[str] = typer.Option(
        None,
        "--checksum",
        help="Expected sha256 of a zip (sha256:<hex> or bare hex); a mismatch is refused.",
    ),
    archive_url: Optional[str] = typer.Option(
        None,
        "--archive-url",
        help="Where a local zip is published, recorded in place of its local path.",
    ),
    allow_foreign_ids: bool = typer.Option(
        False,
        "--allow-foreign-ids",
        help="Index explicit ids that lie outside the bundle's base_iri instead of refusing.",
    ),
) -> None:
    """Register a bundle: derive its base_iri, VoID index, and id_index."""
    from lokf.registry import entry_for_archive, entry_for_bundle, is_url

    reg = _manifest(registry)
    local = Path(source)
    if not is_url(source) and not local.exists():
        _err(f"{source} not found")
        raise typer.Exit(1)
    if (checksum or archive_url) and local.is_dir():
        _err("--checksum and --archive-url apply to a zip, not a directory")
        raise typer.Exit(1)
    try:
        if local.is_dir():
            entry = entry_for_bundle(
                local, source_base=source_base, allow_foreign_ids=allow_foreign_ids
            )
        else:
            entry = entry_for_archive(
                source,
                source_base=source_base,
                checksum=checksum,
                allow_foreign_ids=allow_foreign_ids,
                archive_url=archive_url,
            )
        # Local locations are written relative to the manifest, so a manifest
        # built on a CI runner reads the same in a checkout anywhere else.
        if entry.path:
            entry.path = _beside(registry, entry.path)
        archive = entry.distribution.get("archive")
        if archive and not is_url(archive):
            entry.distribution["archive"] = _beside(registry, archive)
        added = reg.add(entry)
    except (ValueError, OSError) as exc:
        _err(f"cannot register {source}: {exc}")
        raise typer.Exit(1)
    if not added:
        from lokf.registry import fill_locations

        held = next(e for e in reg.repos if e.base_iri == entry.base_iri)
        if fill_locations(held, entry):
            _check_tree(reg, source)
            reg.save()
            typer.echo(f"{entry.base_iri} is already registered at this release in "
                       f"{registry}; recorded the locations it lacked")
        else:
            typer.echo(f"{entry.base_iri} is already registered at this release in {registry}")
        return
    _check_tree(reg, source)
    reg.save()
    foreign = sum(1 for iri in entry.id_index if not iri.startswith(entry.base_iri))
    typer.echo(
        f"registered {entry.base_iri} "
        f"({entry.void.get('triples', 0)} triples) in {registry}"
        + (f"; indexed {foreign} explicit id(s) outside base_iri" if foreign else "")
    )


def _check_tree(reg, source: str) -> None:
    """Refuse an add that would break the tree below *reg*: a bundle that a
    sub-registry names at another release, say, which the top manifest alone
    cannot show."""
    from lokf.registry import load_tree

    try:
        load_tree(reg)
    except (ValueError, OSError) as exc:
        _err(f"cannot register {source}: the registry tree would not load: {exc}")
        raise typer.Exit(1)


@registry_app.command("list")
def registry_list(
    registry: Path = typer.Option(
        Path("lokf-registry.yaml"), "--registry", "-r", help="Manifest to read."
    ),
) -> None:
    """Print the routing table: base_iri, title, triples, status."""
    reg = _manifest(registry)
    if not reg.repos:
        typer.echo("(no members registered)")
        return
    from lokf.registry import is_catalog

    for e in sorted(reg.repos, key=lambda e: e.base_iri):
        size = f"registry {e.registry}" if is_catalog(e) else f"{e.void.get('triples', '?')} triples"
        typer.echo(f"{e.base_iri}\t{e.title}\t{size}\t{e.status}")


@registry_app.command("resolve")
def registry_resolve(
    iri: str = typer.Argument(..., help="An absolute concept IRI to resolve."),
    registry: Path = typer.Option(
        Path("lokf-registry.yaml"), "--registry", "-r", help="Manifest to read."
    ),
) -> None:
    """Resolve an IRI to its owning bundle, Concept ID, and source URL.

    Reads no bundle; only a sub-registry the tree names by URL is fetched.
    Exits non-zero for an IRI no member owns — a tolerated dangling cross-link,
    not owned here.
    """
    res = _registry_tree(registry).resolve(iri)
    if res.external:
        typer.echo(f"{iri}\n  external: not owned by any registered bundle")
        raise typer.Exit(1)
    typer.echo(iri)
    typer.echo(f"  owner:      {res.entry.base_iri} ({res.entry.title})")
    if res.concept_id:
        typer.echo(f"  concept_id: {res.concept_id}")
        typer.echo(f"  source_url: {res.source_url or '(none)'}")
    else:
        typer.echo("  concept_id: (namespace root — not a concept)")
    typer.echo(f"  via:        {res.via}")



def _registry_tree(registry: Path, cleared_members=()):
    """*registry* with every registry below it, as one flat registry.

    A broken tree (two releases of one bundle, a cycle) is a clean error, and
    what the walk left out is named on stderr.
    """
    from lokf.registry import load_tree

    if not registry.exists():
        _err(f"{registry} not found — run `lokf registry init` first")
        raise typer.Exit(1)
    try:
        tree = load_tree(registry, cleared_members=cleared_members)
    except (ValueError, OSError) as exc:
        _err(f"cannot read the registry tree: {exc}")
        raise typer.Exit(1)
    for note in tree.notes:
        _err(note)
    for skipped in tree.skipped:
        _err(f"skipped registry {skipped}")
    return tree


def _registry_store(registry: Path, quads: Optional[Path], tree=None, cleared_members=()):
    """A union store over the tree's members, or over a built *quads* file.

    Members that cannot be loaded are named on stderr and skipped; a
    manifest or quads file that cannot be read is a clean error.
    """
    from lokf.store import GraphStore

    if quads is not None:
        try:
            return GraphStore.from_quads(quads.read_bytes())
        except (SyntaxError, ValueError, OSError) as exc:
            _err(f"cannot read {quads}: {exc}")
            raise typer.Exit(1)
    store = GraphStore.from_registry(tree if tree is not None else _registry_tree(registry, cleared_members), cleared_members=cleared_members)
    for base_iri, why in store.load_errors.items():
        _err(f"skipped {base_iri}: {why}")
    return store


_QUADS_HELP = "Load this federation.nq from `lokf registry build` instead of fetching members."


@registry_app.command("build")
def registry_build(
    registry: Path = typer.Option(
        Path("lokf-registry.yaml"), "--registry", "-r", help="Manifest to read."
    ),
    out_dir: Path = typer.Option(
        ..., "--out-dir", "-d", help="Directory to write federation.nq to."
    ),
    strict: bool = typer.Option(
        False, "--strict", help="Exit 1 when a member fails to load or a target does not resolve."
    ),
    clear_member: list[str] = typer.Option(
        [], "--clear-member", help="Explicitly clear this sensitive member base_iri for this run; repeatable."
    ),
) -> None:
    """Load each member into a named graph (its base_iri) and write them as N-Quads.

    Also reports every typed-relation target, outside the asserting member,
    that no member owns or that its owner does not hold.
    """
    import pyoxigraph as ox

    from lokf.registry import has_bundle, unresolved_targets

    reg = _registry_tree(registry, clear_member)
    store = _registry_store(registry, None, reg, clear_member)
    members = [e for e in reg.repos if has_bundle(e)]
    loaded = len(members) - len(store.load_errors)
    if members and not loaded:
        _err(f"no member of {registry} could be loaded")
        raise typer.Exit(1)
    out_dir.mkdir(parents=True, exist_ok=True)
    text = store.dump(ox.RdfFormat.N_QUADS).decode("utf-8")
    # One statement per line: split on newlines only, as N-Quads escapes
    # them, and not on the other line breaks a literal may hold (U+2028).
    lines = sorted(line for line in text.split("\n") if line.strip())
    (out_dir / "federation.nq").write_text("\n".join(lines) + "\n", encoding="utf-8")
    typer.echo(f"wrote {out_dir}/federation.nq ({len(lines)} quads, {loaded} of {len(members)} members)")
    unresolved = unresolved_targets(reg, store)
    for u in unresolved:
        typer.echo(f"{u.kind}: {u.target} (asserted in {u.graph} via {u.predicate})")
    if strict and (unresolved or store.load_errors or reg.skipped):
        raise typer.Exit(1)


@registry_app.command("query")
def registry_query(
    sparql: str = typer.Argument(..., help="A SPARQL query; GRAPH ?g binds a member's base_iri."),
    registry: Path = typer.Option(
        Path("lokf-registry.yaml"), "--registry", "-r", help="Manifest to read."
    ),
    quads: Optional[Path] = typer.Option(
        None, "--quads", exists=True, dir_okay=False, help=_QUADS_HELP
    ),
    format: str = typer.Option(
        "table", "--format", "-f", help="table | json | csv | tsv | ttl (CONSTRUCT)."
    ),
    clear_member: list[str] = typer.Option(
        [], "--clear-member", help="Explicitly clear this sensitive member base_iri for this run; repeatable."
    ),
) -> None:
    """Run SPARQL over every member at once, the default graph being their union."""
    _run_query(_registry_store(registry, quads, cleared_members=clear_member), sparql, format)


@registry_app.command("serve")
def registry_serve(
    registry: Path = typer.Option(
        Path("lokf-registry.yaml"), "--registry", "-r", help="Manifest to read."
    ),
    quads: Optional[Path] = typer.Option(
        None, "--quads", exists=True, dir_okay=False, help=_QUADS_HELP
    ),
    host: str = typer.Option("127.0.0.1", help="Bind host."),
    port: int = typer.Option(8000, help="Bind port."),
    clear_member: list[str] = typer.Option(
        [], "--clear-member", help="Explicitly clear this sensitive member base_iri for this run; repeatable."
    ),
) -> None:
    """Publish the federation locally: SPARQL endpoint + live graph viz."""
    from lokf.server import serve_store

    store = _registry_store(registry, quads, cleared_members=clear_member)
    serve_store(store, str(quads or registry), host=host, port=port)


@registry_app.command("mcp")
def registry_mcp(
    registry: Path = typer.Option(
        Path("lokf-registry.yaml"), "--registry", "-r", help="Manifest to read."
    ),
    quads: Optional[Path] = typer.Option(
        None, "--quads", exists=True, dir_okay=False, help=_QUADS_HELP
    ),
    index: Optional[Path] = typer.Option(
        None, "--index", exists=True, dir_okay=False,
        help="Markdown to serve as the index instead of the one built from the manifest.",
    ),
    clear_member: list[str] = typer.Option(
        [], "--clear-member", help="Explicitly clear this sensitive member base_iri for this run; repeatable."
    ),
    http_port: Optional[int] = _HTTP_PORT,
    max_request_bytes: Optional[int] = _REQUEST_BYTES,
    max_response_bytes: Optional[int] = _RESPONSE_BYTES,
    max_rows: Optional[int] = _MAX_ROWS,
    max_triples: Optional[int] = _MAX_TRIPLES,
) -> None:
    """Run the lokf-registry MCP server over the federation (SPEC §11.4)."""
    import signal

    from lokf.registry_mcp import RegistryTools, build_server

    tree = _registry_tree(registry, clear_member)
    store = _registry_store(registry, quads, tree, clear_member)
    text = index.read_text(encoding="utf-8") if index else None
    tools = RegistryTools(tree, store, index=text, cleared_members=clear_member, offline=http_port is not None)
    # A client stops a stdio server with SIGTERM as often as by closing its
    # input; exiting through SystemExit lets the finally below remove the
    # downloaded archives.
    transport = "stdio" if http_port is None else "Streamable HTTP"
    previous = signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        _err(f"lokf-registry: {len(store)} quads from {quads or registry}; five tools; {transport}")
        _run_mcp(build_server(tools), http_port, max_request_bytes, max_response_bytes, max_rows, max_triples)
    finally:
        signal.signal(signal.SIGTERM, previous)
        tools.close()

def main(argv: list[str] | None = None) -> int:
    """Programmatic entry point (tests use ``typer.testing.CliRunner``).

    Runs the app in standalone mode so Typer converts ``typer.Exit`` and
    argument errors into ``SystemExit`` (with a printed message); the code is
    returned here so ``python -m lokf.cli`` and ``sys.exit(main())`` report
    failures correctly instead of always exiting 0.
    """
    try:
        app(args=argv, standalone_mode=True)
        return 0
    except SystemExit as exc:
        return int(exc.code or 0)


if __name__ == "__main__":
    sys.exit(main())
