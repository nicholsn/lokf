"""Propose typed relations from the markdown links in concept bodies.

Concept prose often links to other concepts without asserting the
relationship in frontmatter. This module extracts those links
(:func:`extract_links`), classifies each one against a cue-phrase table
(:func:`propose`), and can write accepted proposals back into the source
files' frontmatter without disturbing formatting (:func:`apply`).
"""
from __future__ import annotations

import io
import pathlib
import re
from dataclasses import dataclass

from markdown_it import MarkdownIt

from lokf.model import Bundle, Concept
from lokf.paths import concept_target
from lokf.parse import frontmatter_yaml, split_frontmatter
from lokf.schema import Relation, Vocabulary, vocabulary

_MARKDOWN = MarkdownIt("commonmark", {"store_labels": True}).enable("table")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")

# Cue-phrase heuristics, in match-priority order: (regex, relation name,
# base confidence). The first row whose regex matches the link's sentence
# (and whose relation's domains admit the source concept's type) wins;
# adjacency of the cue to the link text adds _ADJACENCY_BOOST.
CUE_TABLE: tuple[tuple[re.Pattern, str, float], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), name, confidence)
    for pattern, name, confidence in (
        (r"\breplaced by\b|\bsuperseded by\b", "isReplacedBy", 0.8),
        (r"\bsame as\b|\balias(?:es)?\b", "sameAs", 0.8),
        (r"\brevision of\b|\brevised (?:version )?of\b", "wasRevisionOf", 0.75),
        (r"\bderived\b|\bcomputed\b|\bbuilt from\b", "derivedFrom", 0.75),
        (r"\bpart of\b|\bwithin\b", "isPartOf", 0.75),
        (r"\bcontains?\b|\bincludes?\b|\bincluding\b", "hasPart", 0.7),
        (r"\bdepends?\b|\brequires?\b|\bneeds?\b", "dependsOn", 0.7),
        (r"\bdefined by\b|\bdefinitions?\b", "definedBy", 0.7),
        (r"\bmeasures?\b|\bcounts?\b", "measures", 0.7),
        (r"\bjoins? with\b|\bjoined (?:on|with)\b", "joinsWith", 0.7),
        (
            r"\battributed to\b|\bauthored by\b|\bwritten by\b|\bmaintained by\b",
            "wasAttributedTo",
            0.7,
        ),
        (r"\babout\b|\bcovers?\b|\bdescribes?\b", "about", 0.6),
        (r"\bsee\b|\brefer(?:s|ence)?\b|\bused by\b", "references", 0.55),
        (r"\bsource\b|\bfrom\b", "source", 0.5),
    )
)
_FALLBACK = ("relatedTo", 0.25)
# RelationType names deliberately absent from CUE_TABLE: relatedTo is the
# _FALLBACK when no cue matches, so a cue row for it would be redundant.
# memberOf / holder are structural Role fields authored in frontmatter, not
# inferred from prose links, so they carry no cue phrase.
UNCUED: frozenset[str] = frozenset({"relatedTo", "memberOf", "holder"})
_ADJACENCY_BOOST = 0.15
_ADJACENCY_GAP = 24  # max chars between cue and link text to count as adjacent
_CONFIDENCE_CAP = 0.95


@dataclass
class Link:
    """One markdown prose link, resolved (where possible) to a bundle concept."""

    text: str
    target_raw: str
    target: Concept | None
    sentence: str


@dataclass
class Proposal:
    """A proposed relation from ``source`` to ``link.target``."""

    source: Concept
    link: Link
    relation: Relation
    confidence: float
    rationale: str
    target_iri: str  # resolved at propose() time; apply() writes exactly this


def extract_links(concept: Concept, bundle: Bundle) -> list[Link]:
    """Inline and reference-style Markdown links with their surrounding sentences."""
    links = []
    if "[" not in concept.body:
        return links
    # GFM tables contain normal inline link tokens, including reference links.
    for block in _MARKDOWN.parse(concept.body):
        if block.type != "inline":
            continue
        text = ""
        pending = []
        for token in block.children or []:
            if (token.type == "link_open" and token.markup != "autolink"
                    and not token.meta.get("label", "").startswith("^")):
                pending.append((len(text), token.attrGet("href"), None))
            elif token.type == "link_close" and pending and pending[-1][2] is None:
                start, href, _ = pending[-1]
                pending[-1] = (start, href, text[start:])
            elif token.type in ("text", "code_inline", "image"):
                text += token.content
            elif token.type in ("hardbreak", "softbreak"):
                text += " "
        for start, href, label in pending:
            if href is None or label is None:
                continue
            sentence_start, sentence_end = 0, len(text)
            for boundary in _SENTENCE_SPLIT_RE.finditer(text):
                if boundary.end() <= start:
                    sentence_start = boundary.end()
                elif boundary.start() >= start:
                    sentence_end = boundary.start()
                    break
            sentence = " ".join(text[sentence_start:sentence_end].split())
            target = concept_target(bundle, concept, href, path_field=False)
            links.append(Link(label, href, target, sentence))
    return links


def _asserted_iris(concept: Concept, bundle: Bundle, vocab: Vocabulary, slots: dict[str, bool]) -> set[str]:
    """Target IRIs already asserted in frontmatter (slots + reified relations)."""
    iris = set()
    for name in slots:
        if name == "superseded_by":
            replacement = (concept_target(bundle, concept, concept.data.get(name))
                           if concept.data.get("status") == "deprecated" else None)
            if replacement:
                iris.add(bundle.iri(replacement))
            continue
        for value in concept.reference_values(name):
            if isinstance(value, str):
                iris.add(bundle.resolve(vocab.expand(value)))
    for rel in concept.data.get("relations") or []:
        if isinstance(rel, dict) and isinstance(rel.get("target"), str):
            iris.add(bundle.resolve(vocab.expand(rel["target"])))
    return iris


def _domain_ok(relation: Relation, source: Concept, slots: dict[str, bool]) -> bool:
    if relation.is_slot:
        return slots.get(relation.name, False)
    return (
        not relation.domains
        or "Concept" in relation.domains
        or source.type in relation.domains
    )


def _adjacent(sentence: str, link_text: str, cue: re.Match) -> bool:
    """Whether the cue match sits next to (or inside) the link text."""
    text = " ".join(link_text.split())
    link_start = sentence.find(text)
    if link_start == -1:
        return False
    link_end = link_start + len(text)
    return (
        cue.start() < link_end + _ADJACENCY_GAP
        and cue.end() > link_start - _ADJACENCY_GAP
    )


def _classify(
    source: Concept, link: Link, vocab: Vocabulary, target_iri: str, slots: dict[str, bool]
) -> Proposal | None:
    """Pick a relation for one link from the cue table (fallback: relatedTo)."""
    for pattern, name, confidence in CUE_TABLE:
        relation = vocab.relation_slots.get(name) or vocab.relation_types.get(name)
        if relation is None or not _domain_ok(relation, source, slots):
            continue
        match = pattern.search(link.sentence)
        if match is None:
            continue
        boosted = _adjacent(link.sentence, link.text, match)
        return Proposal(
            source=source,
            link=link,
            relation=relation,
            confidence=min(
                confidence + (_ADJACENCY_BOOST if boosted else 0), _CONFIDENCE_CAP
            ),
            rationale=f'cue "{match.group(0).lower()}" '
            + ("adjacent to link" if boosted else "in sentence"),
            target_iri=target_iri,
        )
    name, confidence = _FALLBACK
    relation = vocab.relation_slots.get(name) or vocab.relation_types.get(name)
    if relation is None or not _domain_ok(relation, source, slots):
        return None
    return Proposal(
        source=source,
        link=link,
        relation=relation,
        confidence=confidence,
        rationale="no cue phrase matched",
        target_iri=target_iri,
    )


def propose(
    bundle: Bundle,
    vocab: Vocabulary | None = None,
    concept: Concept | None = None,
) -> list[Proposal]:
    """Propose relations for prose links not already asserted in frontmatter."""
    vocab = vocab if vocab is not None else vocabulary()
    proposals = []
    slots_by_type = {}
    for source in [concept] if concept is not None else bundle.concepts:
        links = [link for link in extract_links(source, bundle) if link.target is not None]
        if not links:
            continue
        if source.type not in slots_by_type:
            slots_by_type[source.type] = vocab.reference_cardinalities(source.type)
        slots = slots_by_type[source.type]
        asserted = _asserted_iris(source, bundle, vocab, slots)
        for link in links:
            target_iri = bundle.iri(link.target)
            if vocab.expand(target_iri) in asserted:
                continue
            proposal = _classify(source, link, vocab, target_iri, slots)
            if proposal is not None:
                proposals.append(proposal)
    return proposals


def proposal_row(proposal: Proposal, applied_ids: set[int] | None = None) -> dict:
    """A JSON-serializable row for a proposal.

    Shared wire shape for ``lokf propose --json`` and the MCP
    ``propose_relations`` tool. When *applied_ids* is given (apply mode), the
    row gains an ``applied`` flag; in dry-run mode it is omitted.
    """
    row = {
        "source": proposal.source.concept_id,
        "link_text": proposal.link.text,
        "target": proposal.target_iri,
        "predicate": proposal.relation.name,
        "curie": proposal.relation.curie,
        "confidence": round(proposal.confidence, 2),
        "rationale": proposal.rationale,
    }
    if applied_ids is not None:
        row["applied"] = id(proposal) in applied_ids
    return row


def _rt_yaml():
    y = frontmatter_yaml(round_trip=True)
    y.preserve_quotes = True
    y.width = 100000
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def apply(proposals: list[Proposal], min_confidence: float = 0.0) -> list[Proposal]:
    """Write accepted proposals into source frontmatter; return those written.

    Slot relations append the target IRI under the slot key; non-slot
    relations append ``{predicate, target}`` to ``relations``. Files are
    edited with round-trip YAML so comments, key order, and quoting survive;
    duplicates are never written, and everything outside the frontmatter
    block (a byte order mark or blank lines before its opening ``---`` and the
    whole body after its closing one) is preserved byte-for-byte, and the block
    keeps the line endings it had.
    """
    by_path: dict[pathlib.Path, list[Proposal]] = {}
    for p in proposals:
        if p.confidence >= min_confidence:
            by_path.setdefault(p.source.path, []).append(p)
    yaml_rt = _rt_yaml()
    applied = []
    for path, batch in by_path.items():
        with path.open(encoding="utf-8", newline="") as f:
            raw = f.read()
        parts = split_frontmatter(raw)
        if parts is None:
            continue
        prefix, front, remainder = parts
        eol = "\r\n" if "\r\n" in front else "\r" if "\r" in front else "\n"
        # A comment keeps the line break it was read with, so read only "\n".
        fm = yaml_rt.load(front.replace("\r\n", "\n").replace("\r", "\n"))
        if not isinstance(fm, dict) or not isinstance(fm.get("type"), str) or not fm["type"].strip():
            continue  # A proposal's source may have become a non-concept since discovery.
        existing_keys = set(fm)
        changed_keys = set()
        for p in batch:
            iri = p.target_iri
            if p.relation.is_slot:
                values = fm.setdefault(p.relation.name, [])
                if not isinstance(values, list):
                    values = fm[p.relation.name] = [values]
                if iri in values:
                    continue
                values.append(iri)
            else:
                entry = {"predicate": p.relation.name, "target": iri}
                relations = fm.setdefault("relations", [])
                if any(
                    r.get("predicate") == entry["predicate"]
                    and r.get("target") == entry["target"]
                    for r in relations
                    if isinstance(r, dict)
                ):
                    continue
                relations.append(entry)
            applied.append(p)
            changed_keys.add(p.relation.name if p.relation.is_slot else "relations")
        if changed_keys:
            buf = io.StringIO()
            if existing_keys.isdisjoint(changed_keys) and not fm.fa.flow_style():
                # A new key can be appended without reserializing any authored YAML.
                yaml_rt.dump({k: v for k, v in fm.items() if k in changed_keys}, buf)
                updated = front + buf.getvalue().replace("\n", eol)
            else:
                yaml_rt.dump(fm, buf)
                updated = eol + buf.getvalue().replace("\n", eol)
            path.write_text(
                prefix + "---" + updated + "---" + remainder,
                encoding="utf-8",
                newline="",
            )
    return applied
