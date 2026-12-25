"""Opt-in check that each ``sources[].excerpt`` occurs in its local resource.

An excerpt is a verbatim copy of the passage in ``resource`` that the concept
relies on (SPEC §5.4). This pass finds it there under one grammar (SPEC §9,
"Excerpt checks"), so a quote that drifted from its source is caught by the
toolkit rather than by a reader. The cases of the grammar are a corpus,
``tests/fixtures/excerpt-corpus.yaml``, that any other checker can run.

- Whitespace runs collapse to one space and case is folded; punctuation is
  kept, since a dropped "not" matters where a dropped comma rarely does.
- ``...`` (also ``…``, ``[...]`` and ``[…]``) marks a gap: an excerpt is at
  most two spans, found in source order inside one heading section. A line
  beginning ``#`` or ``##`` outside a fenced code block starts a section of a
  Markdown resource; any other file is one section.
- An excerpt is first matched as written. Failing that, ``[sic]``, a
  bracketed editorial note of at most forty characters that stands alone, is
  skipped and the excerpt is matched again. Link text, a footnote mark, a
  wikilink and an index such as ``a[0]`` are not notes, and a longer note is
  matched as written, as is a Markdown resource's own syntax: ``**no**`` is
  the passage, not ``no``.

A URL is never fetched, as ``--check-resources`` never fetches one. A scope
description, a directory or a pattern holds no text, so an excerpt on one is
an error, as is a file that is not text.

:func:`excerpt_conflicts` is not opt-in: ``lokf validate`` always warns when
concepts give one source ``id`` different excerpts.
"""
from __future__ import annotations

import re
import stat
import subprocess
from pathlib import Path

from lokf.paths import legacy_paths
from lokf.resources import (TrackedFiles, _entries, checked_path, git_failure, kind_of, leaving_path, legacy_root,
                            tracked_files)

GAP = re.compile(r"\[\s*(?:\.{3}|…)\s*\]|\.{3}|…")
#: A note stands alone: no word character, ``[`` or ``]`` just before it
#: (``a[0]``, ``[[x]]``, ``][ref]``), no ``^`` first inside it (``[^1]``), and
#: no ``(``, ``[`` or ``:`` just after it (link text, a reference, a definition).
NOTE = re.compile(r"(?<![\w\[\]])\[(?!\^)[^\[\]\n]{1,40}\](?![(\[:])")
HEADING = re.compile(r"^#{1,2}\s")
_SPACE = re.compile(r"\s+")
MARKDOWN = frozenset({".md", ".mdx", ".markdown", ".mkd"})
#: A resource over this size is reported unchecked rather than read.
MAX_BYTES = 16 * 1024 * 1024


def normalize(text: str) -> str:
    """Whitespace runs to one space, case folded, punctuation kept."""
    return _SPACE.sub(" ", text).strip().casefold()


def spans(excerpt: str, skip_notes: bool = True) -> list[str]:
    """The excerpt's spans around its gaps, normalized, with notes removed
    unless *skip_notes* is false; an empty span (a leading or trailing gap)
    is dropped."""
    return [s for part in GAP.split(excerpt)
            if (s := normalize(NOTE.sub(" ", part) if skip_notes else part))]


def sections(text: str, markdown: bool) -> list[str]:
    """The heading sections of a Markdown text, else the whole text."""
    if not markdown:
        return [text]
    out: list[str] = []
    current: list[str] = []
    fence = None
    for line in text.splitlines(keepends=True):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line.rstrip("\r\n"))
        if fence is not None:
            if (marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence)
                    and not marker[2].strip()):
                fence = None
        elif marker and (marker[1][0] != "`" or "`" not in marker[2]):
            fence = marker[1]
        elif HEADING.match(line) and current:
            out.append("".join(current))
            current = []
        current.append(line)
    out.append("".join(current))
    return out


def find(excerpt: str, text: str, markdown: bool = True, where: str = "the resource") -> str | None:
    """None when *excerpt* occurs in *text* under the grammar, else why not:
    as written first, then with its notes skipped."""
    whole = normalize(text)
    written = spans(excerpt, skip_notes=False)
    problem = _locate(written, text, whole, markdown, where)
    if problem is None:
        return None
    skipped = spans(excerpt)
    return problem if skipped == written else _locate(skipped, text, whole, markdown, where)


def _locate(parts: list[str], text: str, whole: str, markdown: bool, where: str) -> str | None:
    """None when the spans *parts* occur in *text* (normalized: *whole*)."""
    if not parts:
        return "is empty"
    if len(parts) > 2:
        return f"joins {len(parts)} spans; at most two, around one `...`"
    first = parts[0]
    if len(parts) == 1:
        return None if first in whole else f"is not in {where}"
    second = parts[1]
    if first not in whole:
        return f"starts with a span that is not in {where}"
    if second not in whole:
        return f"ends with a span that is not in {where}"
    for section in sections(text, markdown):
        n = normalize(section)
        i = n.find(first)
        while i != -1:
            if n.find(second, i + len(first)) != -1:
                return None
            i = n.find(first, i + 1)
    return f"has two spans that are not in order inside one heading section of {where}"


def check_excerpts(bundle, root: Path | None, stats: dict | None = None):
    """Yield (severity, message) for check excerpts."""
    for _, _, _, severity, message in excerpt_findings(bundle, root, stats):
        yield severity, message


def excerpt_findings(bundle, root: Path | None, stats: dict | None = None, *, tracked: TrackedFiles | None = None):
    """Yield located findings for each ``sources[].excerpt`` not found in
    its local resource. *stats*, when given, receives ``local``, the excerpts
    checked against a file, and ``remote``, the ones on a URL, which is never
    fetched, plus ``unchecked`` for local files that could not be compared.
    A 0.3 bundle's *tracked* index, built once by the caller, serves both passes."""
    legacy = legacy_paths(bundle)
    tracked = None if legacy else tracked or tracked_files(bundle, root)
    root = legacy_root(bundle, root) if legacy else bundle.root.resolve()
    local = remote = unchecked = 0
    for concept in bundle.concepts:
        for i, entry in _entries(concept, "sources"):
            excerpt, value = entry.get("excerpt"), entry.get("resource")
            if not isinstance(excerpt, str) or not isinstance(value, str) or not value:
                continue  # Absent, or a shape the schema reports.
            where = concept.path.relative_to(bundle.root).as_posix()
            key = f"/sources/{i}/excerpt"
            label = f"{bundle.iri(concept)}: `sources[{i}].excerpt` ({_short(excerpt)})"
            kind = kind_of(value, uri_reference=not legacy)
            if kind == "uri":
                remote += 1
                continue
            if kind == "scope":
                yield "excerpt.resource", where, key, "ERROR", f"{label} quotes a scope description, which holds no text: {value!r}"
                continue
            if kind == "windows":
                yield "excerpt.resource", where, key, "ERROR", f"{label} names a Windows path that cannot be checked on this platform: {value!r}"
                continue
            if kind == "pattern":
                yield "excerpt.resource", where, key, "ERROR", f"{label} quotes a pattern; an excerpt needs one file: {value!r}"
                continue
            leaving = leaving_path(bundle, concept, value) if tracked else None
            if leaving is not None:
                target, folder = leaving
                try:
                    path = tracked.find(target, folder=folder)
                except (OSError, subprocess.SubprocessError) as exc:
                    unchecked += 1
                    yield "excerpt.unavailable", where, key, "ERROR", f"{label} cannot list the files Git tracks in {tracked.repository}: {git_failure(exc)}"
                    continue
                if path is None:
                    yield "excerpt.resource", where, key, "ERROR", f"{label} names no file Git tracks in resource root {tracked.repository}: {value!r}"
                    continue
            else:
                try:
                    path = checked_path(bundle, concept, value, root)
                except OSError as exc:
                    unchecked += 1
                    yield "excerpt.unavailable", where, key, "ERROR", f"{label} cannot resolve {value!r}: {exc}"
                    continue
                except (RuntimeError, ValueError) as exc:
                    yield "excerpt.resource", where, key, "ERROR", f"{label} cannot resolve {value!r}: {exc}"
                    continue
            if leaving is None and not path.is_relative_to(root):
                yield "excerpt.resource", where, key, "ERROR", f"{label} resolves outside resource root {root}: {value!r}"
            else:
                finding = _check_file(excerpt, path, value)
                if finding is None or finding[0] == "excerpt.mismatch":
                    local += 1
                else:
                    unchecked += 1
                if finding:
                    code, severity, message = finding
                    yield code, where, key, severity, f"{label} {message}"
    if stats is not None:
        stats["local"], stats["remote"], stats["unchecked"] = local, remote, unchecked


def _check_file(excerpt: str, path: Path, value: str) -> tuple[str, str, str] | None:
    try:
        info = path.stat()
        if stat.S_ISDIR(info.st_mode):
            return "excerpt.resource", "ERROR", f"quotes a directory; an excerpt needs a file: {value!r}"
        if not stat.S_ISREG(info.st_mode):
            return "excerpt.resource", "ERROR", f"names no file: {value!r} (looked at {path})"
        if info.st_size > MAX_BYTES:
            return "excerpt.unchecked", "WARNING", f"is not checked against a file over {MAX_BYTES >> 20} MiB: {value!r}"
        with path.open("rb") as stream:
            data = stream.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            return "excerpt.unchecked", "WARNING", f"is not checked against a file over {MAX_BYTES >> 20} MiB: {value!r}"
    except (FileNotFoundError, NotADirectoryError):
        return "excerpt.resource", "ERROR", f"names no file: {value!r} (looked at {path})"
    except OSError as exc:
        return "excerpt.unavailable", "ERROR", f"cannot read {value!r}: {exc}"
    if b"\x00" in data[:8192]:
        return "excerpt.resource", "ERROR", f"quotes a file that is not text: {value!r}"
    problem = find(excerpt, data.decode("utf-8", errors="replace"),
                   markdown=path.suffix.lower() in MARKDOWN, where=repr(value))
    return ("excerpt.mismatch", "ERROR", problem) if problem else None


def excerpt_conflicts(bundle, context=None, declared=None):
    """Yield (severity, message) for excerpt conflicts."""
    for _, _, _, severity, message in excerpt_conflict_findings(bundle, context, declared):
        yield severity, message


def excerpt_conflict_findings(bundle, context=None, declared=None):
    """Yield a warning for each source node cited with different excerpts.

    A relative ``id`` names a node under its own concept; an absolute IRI or
    CURIE names one node that every concept giving it shares (SPEC §5.4).
    SHACL allows a node one ``lokf:excerpt`` and reports the node, not the
    files. Nodes are found as the projection finds them under *context*
    (default: the published one) and the schema's *declared* prefixes, so two
    spellings of one IRI are one node, a CURIE whose prefix a domain slot
    shadows included.
    """
    from lokf.rdf import projection_prefixes, source_node_iri

    prefixes = projection_prefixes(context, declared)

    nodes: dict[str, list[tuple[str, str, int, str]]] = {}
    for concept in bundle.concepts:
        where = concept.path.relative_to(bundle.root).as_posix()
        for i, entry in _entries(concept, "sources"):
            ref, excerpt = entry.get("id"), entry.get("excerpt")
            if isinstance(ref, str) and ref.strip() and isinstance(excerpt, str):
                try:
                    node = source_node_iri(bundle.iri(concept), ref, bundle.base_iri, prefixes=prefixes)
                except ValueError as exc:
                    yield "excerpt.source_id", where, f"/sources/{i}/id", "WARNING", (
                        f"{where} sources[{i}]: cannot resolve source id {ref!r} "
                        f"against base_iri {bundle.base_iri!r}: {exc}; "
                        "excerpt conflict check skipped for this entry")
                    continue
                nodes.setdefault(node, []).append(
                    (ref, where, i, excerpt))
    for node, uses in nodes.items():
        sides: dict[str, list[str]] = {}
        for _, where, index, excerpt in uses:
            sides.setdefault(excerpt, []).append(f"{where} sources[{index}]")
        if len(sides) < 2:
            continue
        ref, where, index, _ = uses[0]
        shown = f"'{ref}'" + (f" ({node})" if node != ref else "")
        yield "excerpt.conflict", where, f"/sources/{index}/id", "WARNING", (
            f"source id {shown} has {len(sides)} different excerpts: "
            + " vs. ".join(", ".join(ats) for ats in sides.values())
            + ". The id names one source node, and SHACL allows that node one "
            "excerpt, so --shacl fails on it")


def _short(excerpt: str) -> str:
    flat = _SPACE.sub(" ", excerpt).strip()
    return repr(flat[:40] + ("…" if len(flat) > 40 else ""))
