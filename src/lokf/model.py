"""Load and represent LOKF knowledge bundles.

A bundle is a directory of markdown concept files (OKF layout). This module
lifts it into Python objects and, via the published JSON-LD context, into an
RDF graph::

    import lokf

    bundle = lokf.load_bundle("examples/acme-knowledge")
    g = bundle.graph()          # rdflib.Graph of the whole bundle
"""
from __future__ import annotations

import json
import os
import pathlib
from dataclasses import dataclass
from functools import cached_property
from urllib.parse import quote, unquote

from linkml_runtime.utils.formatutils import underscore

from lokf.parse import (effective_okf_version, normalize_for_consumption, parse_concept_fields,
                        parse_index_text, read_markdown)
from lokf.schema import SchemaSource, projection_schema, schema_context

RESERVED = ("index.md", "log.md")


@dataclass
class Concept:
    """One concept document: frontmatter ``data`` (with ``body``) plus its file."""

    path: pathlib.Path
    data: dict
    concept_id: str  # bundle-relative id, e.g. "metrics/weekly-active-users"
    authored_mappings: tuple[str, ...] = ()

    @property
    def type(self) -> str:
        return self.data.get("type", "Concept")

    @property
    def title(self) -> str:
        return self.data.get("title", self.concept_id)

    @property
    def body(self) -> str:
        return self.data.get("body", "")


    def reference_values(self, slot: str) -> list:
        """Read the authored or LinkML-normalized key, in either cardinality."""
        value = self.data.get(slot)
        if value is None:
            value = self.data.get(underscore(slot))
        if value is None:
            return []
        return value if isinstance(value, list) else [value]


def _is_curie(ref: str) -> bool:
    """``prefix:local`` with a scheme-like prefix: what JSON-LD reads as a
    compact IRI rather than a relative one. An absolute IRI is not one."""
    prefix, sep, local = ref.partition(":")
    return bool(sep and local and prefix) and "/" not in prefix and not ref.startswith(Bundle._ABSOLUTE)


@dataclass
class Bundle:
    """A knowledge bundle: root ``index.md`` metadata plus its concepts."""

    root: pathlib.Path
    meta: dict
    concepts: list[Concept]
    origin: pathlib.Path | None = None  # Logical directory of a privately staged bundle.

    @property
    def base_iri(self) -> str:
        base = self.meta.get("base_iri")
        # Keep the authored value in meta for validation. Only strings can resolve IDs.
        return base if isinstance(base, str) else ""

    @property
    def projection_base(self) -> str:
        """Namespace used for RDF ids when a plain OKF bundle omits base_iri."""
        return self.base_iri or (self.origin or self.root.resolve()).as_uri().rstrip("/") + "/"

    def resolve(self, ref: str) -> str:
        """Resolve a Concept ID or IRI to an absolute Concept IRI."""
        if ref.startswith(self._ABSOLUTE) or _is_curie(ref):
            return ref
        return self.projection_base + ref.lstrip("/")

    def iri(self, concept: Concept) -> str:
        """A concept's IRI: explicit ``id`` or ``base_iri`` + Concept ID."""
        value = concept.data.get("id")
        return self.resolve(value if isinstance(value, str) and value else quote(concept.concept_id, safe="/"))

    @cached_property
    def concepts_by_path(self):
        """Case-sensitive bundle paths, independent of the concept's explicit IRI."""
        return {c.concept_id + ".md": c for c in self.concepts}

    def concept_at(self, name: str) -> Concept | None:
        """Resolve an exact, bundle-relative Markdown path."""
        return self.concepts_by_path.get(name)

    def projected_doc(self, concept: Concept) -> dict:
        """The JSON-LD projection of one concept in its bundle's path context."""
        from lokf.paths import projected_doc

        return projected_doc(self, concept)

    def _declared_iris(self):
        for concept in self.concepts:
            # A malformed explicit id cannot declare a target under the file's name.
            if isinstance(concept.data.get("id", ""), str):
                yield self.iri(concept), concept

    def by_iri(self) -> dict[str, Concept]:
        """IRI -> Concept index (built once, cached)."""
        if not hasattr(self, "_by_iri"):
            self._by_iri = dict(self._declared_iris())
        return self._by_iri

    def duplicate_iris(self) -> list[tuple[str, list[str]]]:
        """IRIs that more than one file declares, each with those files' Concept IDs.

        A second file carrying an existing ``id`` - a sync client's conflict
        copy, a pasted duplicate, or an explicit ``id`` equal to another
        file's path-derived one - validates on its own and then merges into
        the first in :meth:`by_iri` and in the projected graph, where nothing
        can tell two subjects were meant. Only the loaded bundle, before that
        merge, can see it; the schema validates concepts one at a time.
        """
        files: dict[str, list[str]] = {}
        for iri, concept in self._declared_iris():
            files.setdefault(iri, []).append(concept.concept_id)
        return [(iri, ids) for iri, ids in files.items() if len(ids) > 1]

    def get(self, ref: str) -> Concept | None:
        """Look up a concept by IRI, Concept ID, or bundle-relative path."""
        found = self.by_iri().get(ref) or self.by_iri().get(self.resolve(ref.removesuffix(".md")))
        if found is not None:
            return found
        path = unquote(ref.lstrip("/")).removesuffix(".md") + ".md"
        return self.concept_at(path)


    _ABSOLUTE = ("http://", "https://", "urn:")

    def in_namespace(self, ref: str) -> bool:
        """Whether *ref* names something this bundle is responsible for.

        A relative ref (``metrics/wau``, ``/glossary/active-user.md``) always
        is - :meth:`resolve` mints it under ``base_iri``. An absolute IRI is
        only if it sits under ``base_iri``; anything else is an external
        resource, and a bundle cannot vouch for what it does not contain.
        """
        if ref.startswith(self._ABSOLUTE):
            return bool(self.base_iri) and ref.startswith(self.base_iri)
        return True

    def dangling_refs(
        self, schema_path: "str | pathlib.Path | None" = None
    ) -> list[tuple[str, str, str]]:
        """Typed-relation targets in this bundle's namespace that resolve to no concept.

        Covers every slot a ``Concept`` class holds concept ids in, single- or
        multivalued (``isPartOf``, ``dependsOn``, ``about`` - see
        :attr:`lokf.schema.Vocabulary.reference_slots`), plus the ``target`` of
        each reified entry under the generic ``relations`` slot, whose domain
        is ``Relation`` rather than ``Concept`` and so is not in that set. JSON
        Schema cannot express this: a fabricated or stale IRI is a perfectly
        valid string.

        Only targets satisfying :meth:`in_namespace` are checked. Several
        relation slots are documented as taking an external resource -
        ``definedBy`` is "a resource that formally defines this concept",
        ``source`` "a resource from which this concept is derived" - so an
        off-site URL there is correct usage, not a broken link, and flagging it
        would make the check unusable on any bundle that cites the outside
        world.

        A target containing whitespace is skipped: some slots (``measures``)
        are documented as accepting a description instead of an IRI, and no
        valid IRI or bundle-relative path contains a space.

        ``schema_path`` should be the schema the caller validated against, so
        the relation vocabulary matches an explicit ``--schema``; the default
        resolves independently and may disagree with one.

        Returns ``(concept_id, slot, target)`` per unresolved target.
        """
        from lokf.paths import local_path
        from lokf.schema import vocabulary

        vocab = vocabulary(schema_path)

        def dangling(target: object) -> bool:
            if not (
                isinstance(target, str)
                and bool(target.strip())
                and not any(ch.isspace() for ch in target)
            ):
                return False
            # A `prefix:local` target is a CURIE, never a relative ref: JSON-LD
            # reads a colon in `@id` as an IRI. It is the IRI it expands to
            # under a prefix the schema declares, and under one it does not
            # (biolink leaves `NCBITaxon:9606` to LinkML's default CURIE maps)
            # it is at any rate not this bundle's to resolve.
            expanded = vocab.expand(target)
            if expanded == target and _is_curie(target):
                return False
            return (self.in_namespace(expanded)
                    and self.resolve(expanded.removesuffix(".md")) not in self.by_iri())

        out: list[tuple[str, str, str]] = []
        slots_by_type: dict[str, list[str]] = {}
        for c in self.concepts:
            replacement = c.data.get("superseded_by")
            if c.data.get("status") == "deprecated" and isinstance(replacement, str) and replacement:
                path = local_path(self, c, replacement)
                if (path is not None
                        and path.relative_to(self.root.resolve()).as_posix() not in self.concepts_by_path):
                    out.append((c.concept_id, "superseded_by", replacement))
            # Only the slots that hold concept ids on this concept's type: a
            # class can narrow an inherited reference slot to a string.
            type_name = c.type
            if not isinstance(type_name, str) or type_name not in vocab.classes:
                type_name = "Concept"
            if type_name not in slots_by_type:
                slots_by_type[type_name] = sorted(vocab.references(type_name) - {"superseded_by"})
            for slot in slots_by_type[type_name]:
                for target in c.reference_values(slot):
                    if dangling(target):
                        out.append((c.concept_id, slot, target))
        for c in self.concepts:
            relations = c.data.get("relations")
            if not isinstance(relations, list):
                continue
            for relation in relations:
                target = relation.get("target") if isinstance(relation, dict) else None
                if dangling(target):
                    out.append((c.concept_id, "relations", target))
        return out

    def docs(self) -> list[dict]:
        """Each concept's frontmatter with its IRI injected as ``id``."""
        out = []
        for c in self.concepts:
            doc = dict(c.data)
            doc.setdefault("id", self.iri(c))
            out.append(doc)
        return out

    def to_jsonld(self, context: dict | None = None, schema: SchemaSource = None) -> list[dict]:
        """Each concept's frontmatter as a JSON-LD document (context attached),
        its local source ids absolute as in :meth:`graph`."""
        from lokf.rdf import jsonld_nodes

        schema = projection_schema(schema)
        ctx = context if context is not None else schema_context(schema)
        ctx = {**ctx, "@base": self.projection_base}
        docs = jsonld_nodes((self.projected_doc(c) for c in self.concepts), schema,
                           base=self.projection_base, context=ctx)
        return [{**doc, "@context": ctx} for doc in docs]

    def graph(self, context: dict | None = None, schema: SchemaSource = None):
        """The whole bundle as one :class:`rdflib.Graph`, under the domain
        vocabulary *schema* when one is given.

        All concepts are parsed in a single pass (one ``@graph`` document) so
        the JSON-LD context is compiled once, not once per concept.
        """
        from lokf.rdf import docs_to_graph

        return docs_to_graph([self.projected_doc(c) for c in self.concepts], context,
                             base=self.projection_base, schema=schema)


def load_bundle(path: str | pathlib.Path) -> Bundle:
    """Load a bundle directory into a :class:`Bundle`.

    ``index.md``/``log.md`` are reserved (OKF §3) and not parsed as concepts;
    the root ``index.md`` frontmatter becomes :attr:`Bundle.meta`.
    """
    root = pathlib.Path(path)
    markdown_files = bundle_markdown_files(root)
    return _load_bundle_files(root, markdown_files, root / "index.md" in markdown_files)


def bundle_markdown_files(root: pathlib.Path, *, for_snapshot: bool = False) -> list[pathlib.Path]:
    """Collect visible Markdown files without following links outside the bundle."""
    files = []
    pending = [root]
    boundary = root.resolve()
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                path = pathlib.Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    pending.append(path)
                elif entry.name.endswith(".md"):
                    if entry.is_symlink():
                        try:
                            target = path.resolve(strict=True)
                        except (FileNotFoundError, RuntimeError):
                            if for_snapshot:
                                raise ValueError(f"Cannot capture unresolved Markdown link: {path}")
                            continue
                        if not target.is_relative_to(boundary):
                            if for_snapshot:
                                raise ValueError(f"Cannot capture Markdown outside the bundle: {path}")
                            continue
                        if any(
                            part.startswith(".") for part in target.relative_to(boundary).parts
                        ):
                            continue
                    if entry.is_file():
                        files.append(path)
                    elif for_snapshot:
                        raise ValueError(f"Expected a regular Markdown file: {path}")
    return sorted(files)


def _read_index(root, has_index, read=read_markdown):
    index = root / "index.md"
    return parse_index_text(read(index), str(index)) if has_index else {}


def _load_bundle_files(root, markdown_files, has_index, *, read=read_markdown, validating=False, skipped=None):
    meta = _read_index(root, has_index, read)
    concepts = _iter_concepts(root, meta, markdown_files, read=read, validating=validating, skipped=skipped)
    return Bundle(root=root, meta=meta, concepts=list(concepts))


def _iter_concepts(root, meta, markdown_files, *, read=read_markdown, validating=False, skipped=None):
    exact = effective_okf_version(meta) == "0.3"
    for p in markdown_files:
        if p.name in RESERVED:
            continue
        data, mappings = parse_concept_fields(read(p), str(p), optional=True, exact=exact)
        type_name = data.get("type")
        if not isinstance(type_name, str) or not type_name.strip():
            if skipped is not None:
                skipped(p, type_name)
            continue
        if not validating:
            normalize_for_consumption(data)
        yield Concept(p, data, p.relative_to(root).with_suffix("").as_posix(), mappings)


class _ConceptReader(Bundle):
    """Scan once per request. Stream the index or load individual link targets."""

    def __init__(self, root):
        self._files = bundle_markdown_files(root)
        super().__init__(root, _read_index(root, root / "index.md" in self._files), [])

    def iter_concepts(self):
        return _iter_concepts(self.root, self.meta, self._files)

    @cached_property
    def _by_path(self):
        return {p.relative_to(self.root).as_posix(): p for p in self._files if p.name not in RESERVED}

    def concept_at(self, name):
        # Only open paths found by the bundle scanner, never a caller's path.
        path = self._by_path.pop(name, None)
        if path is not None:
            found = next(_iter_concepts(self.root, self.meta, [path]), None)
            if found:
                self.concepts_by_path[name] = found
                self.concepts.append(found)
        return self.concepts_by_path.get(name)
