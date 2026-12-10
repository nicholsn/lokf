"""OKF URI references, resolved relative to the Markdown file that contains them."""
from __future__ import annotations

from copy import deepcopy
import posixpath
import re
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit

from lokf.parse import effective_okf_version


def legacy_paths(bundle) -> bool:
    """Whether OKF §12.1 permits a bundle-root retry for a relative path field."""
    version = effective_okf_version(bundle.meta)
    if version in (None, ""):
        return True
    return bool(re.fullmatch(r"0+\.0*[012]", str(version)))


def local_path(bundle, concept, value: str, *, path_field: bool = True) -> Path | None:
    """Resolve a URI reference within the bundle, including percent-escaped names.

    The result may name a missing file. External, hidden and malformed paths give
    None. Only path fields in older bundles retry an existing bundle-root target.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        uri = urlsplit(value)
        if uri.scheme or uri.netloc:
            return None
        path = unquote(uri.path, errors="strict")
        if "\0" in path or "\\" in path:
            return None
        source = concept.concept_id + ".md"
        relative = posixpath.join(posixpath.dirname(source), path) if path else source
        root = bundle.root.resolve()

        def inside(relative_path):
            name = posixpath.normpath(relative_path.lstrip("/"))
            if any(part.startswith(".") for part in name.split("/") if part != "."):
                return None
            candidate = root / name
            physical = candidate.resolve()
            if not physical.is_relative_to(root):
                return None
            if any(part.startswith(".") for part in physical.relative_to(root).parts):
                return None
            if name not in bundle.concepts_by_path and candidate.exists():
                # On a case-insensitive filesystem, exists() alone may find a
                # different spelling. The concept index already has exact names.
                parent = root
                for component in candidate.relative_to(root).parts:
                    if not any(entry.name == component for entry in parent.iterdir()):
                        return None
                    parent = parent / component
            if path.endswith(("/", "/.", "/..")) and not physical.is_dir():
                return None
            return candidate

        candidate = inside(relative)
        if (candidate is not None and path_field and path and not path.startswith("/")
                and legacy_paths(bundle) and not candidate.exists()):
            fallback = inside(path)
            if fallback is not None and fallback.exists():
                return fallback
        return candidate
    except (OSError, RuntimeError, UnicodeError, ValueError):
        # A bad link or a symlink loop cannot make a concept unreadable.
        return None


def concept_target(bundle, concept, value: str, *, path_field: bool = True):
    """Only a path to a discovered concept file contributes a bundle edge."""
    path = local_path(bundle, concept, value, path_field=path_field)
    if path is not None:
        relative = path.relative_to(bundle.root.resolve()).as_posix()
        return bundle.concepts_by_path.get(relative)
    return None


def projected_doc(bundle, concept):
    """Resolve OKF paths and derive §6.4 edges without changing authored data."""
    from lokf.computation import project_parameters
    from lokf.propose import extract_links
    from lokf.resources import kind_of

    doc = deepcopy(concept.data)
    doc["id"] = bundle.iri(concept)
    edges = {bundle.iri(link.target) for link in extract_links(concept, bundle) if link.target}

    def resolve_field(entry, key, *, source=False):
        value = entry.get(key)
        if not isinstance(value, str) or not value:
            return
        if kind_of(value, source, uri_reference=not legacy_paths(bundle)) != "path":
            return
        path = local_path(bundle, concept, value)
        if path is None:
            if key == "superseded_by":
                entry.pop(key)
            return
        relative = path.relative_to(bundle.root.resolve()).as_posix()
        target = bundle.concepts_by_path.get(relative)
        if key == "superseded_by":
            if target:
                entry[key] = bundle.iri(target)
            else:
                entry.pop(key)
        else:
            if target:
                edges.add(bundle.iri(target))
            # Keep the resource's file URI distinct from its concept's RDF id.
            uri = urlsplit(value)
            suffix = ("?" + uri.query if uri.query else "") + ("#" + uri.fragment if uri.fragment else "")
            # File URLs need a directory base so they can carry their own fragment.
            base = bundle.projection_base
            if base.endswith("#"):
                base = base[:-1].rstrip("/") + "/"
            entry[key] = base + quote(relative, safe="/") + suffix

    for field in ("resource", "computation"):
        resolve_field(doc, field)
    replacement = doc.get("superseded_by")
    if doc.get("status") == "deprecated" and isinstance(replacement, str) and replacement.strip():
        if replacement.startswith("//"):
            doc["superseded_by"] = urljoin(bundle.projection_base, replacement)
        else:
            resolve_field(doc, "superseded_by")
    else:
        doc.pop("superseded_by", None)
    sources = doc.get("sources")
    for entry in sources if isinstance(sources, list) else [sources]:
        if isinstance(entry, dict):
            resolve_field(entry, "resource", source=True)
    for key in ("executor", "attester"):
        if isinstance(doc.get(key), dict):
            resolve_field(doc[key], "resource")
    if edges:
        related = concept.reference_values("relatedTo")
        doc["relatedTo"] = related + sorted(edge for edge in edges if edge not in related)
    return project_parameters(doc)
