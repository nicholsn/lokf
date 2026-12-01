"""Parse OKF/LOKF concept markdown into JSON-LD-ready dictionaries.

These helpers are the seed of the LOKF toolkit's parser: ``parse_concept``
splits a concept file into frontmatter + body, and ``isoify`` normalizes
YAML-parsed dates to the ISO-8601 ``Z`` form used by the committed RDF
projections.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from ruamel.yaml import YAML, YAMLError
from ruamel.yaml.resolver import VersionedResolver


class _CoreResolver(VersionedResolver):
    """Use only the implicit scalar types from YAML 1.2 §10.3.2."""

    yaml_implicit_resolvers = {}

    @property
    def versioned_resolver(self):
        return self.yaml_implicit_resolvers


for tag, pattern, first in (
    ("null", r"^(?:~|null|Null|NULL|)$", ["", "~", "n", "N"]),
    ("bool", r"^(?:true|True|TRUE|false|False|FALSE)$", "tTfF"),
    ("int", r"^(?:[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+)$", "-+0123456789"),
    ("float", r"^(?:[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?"
              r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$", "-+0123456789."),
):
    _CoreResolver.add_implicit_resolver_base("tag:yaml.org,2002:" + tag, re.compile(pattern), first)


def frontmatter_yaml(*, round_trip=False):
    parser = YAML(typ="rt" if round_trip else "safe", pure=True)
    parser.Resolver = _CoreResolver
    return parser


#: OKF type spellings normalized to their LOKF class names. OKF v0.2 writes
#: ``type: Attested Computation`` (§10); LOKF classes are single-word (the
#: GlossaryTerm precedent), and a spaced @type would not expand to a valid
#: vocab IRI. Applied in :func:`parse_concept`, so every consumer sees the
#: canonical form while authors may use either spelling.
OKF_TYPE_ALIASES = {
    "Attested Computation": "AttestedComputation",
    "Glossary Term": "GlossaryTerm",
}

#: The slots the schema types ``datetime``. OKF §5 makes every timestamp an
#: ISO 8601 datetime with an offset; LOKF bundles commonly write ``stale_after``
#: and the usage-window bounds as a bare ``YYYY-MM-DD``, which the JSON Schema
#: ``date-time`` format would reject. A bare date under one of these keys is
#: read as that day at 00:00:00Z, so both spellings validate and project as
#: ``xsd:dateTime``. ``tests/test_schema.py`` keeps this set equal to the
#: schema's datetime-ranged slots.
_DATE_FIELDS = {
    "concept": ("created", "timestamp", "stale_after"), "sources": ("last_modified",),
    "generated": ("at",), "verified": ("at",), "revised": ("at",), "refuted": ("at",),
    "usage_window": ("from", "to"),
}
DATETIME_SLOTS = frozenset(slot for slots in _DATE_FIELDS.values() for slot in slots)
_BARE_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_DATE_FAMILIES = {
    "concept": ("sources", "usage_window", "generated", "verified", "revised", "refuted"),
    "sources": ("usage_window",),
}


def isoify(o, key: str | None = None, *, family="concept"):
    """Recursively convert ``datetime``/``date`` values to ISO-8601 strings.

    ``+00:00`` offsets are normalized to ``Z`` so JSON/RDF output matches the
    committed ``examples/*.nt`` projections byte-for-byte. *key* is the
    frontmatter key the value sits under: a bare date (YAML-typed or quoted)
    under a :data:`DATETIME_SLOTS` key becomes midnight UTC of that day.
    """
    if isinstance(o, dict):
        dates = _DATE_FIELDS.get(family, ())
        return {
            k: isoify(v, k if k in dates else None,
                      family=k if k in _DATE_FAMILIES.get(family, ()) else None)
            for k, v in o.items()
        }
    if isinstance(o, list):
        return [isoify(v, key, family=family) for v in o]
    if isinstance(o, dt.datetime):
        return o.isoformat().replace("+00:00", "Z")
    if isinstance(o, dt.date):
        o = o.isoformat()
    if key in DATETIME_SLOTS and isinstance(o, str) and _BARE_DATE.match(o):
        return f"{o}T00:00:00Z"
    return o


def parse_concept(path: str) -> dict:
    """Read one concept markdown file into a dict of frontmatter + ``body``.

    Raises ``ValueError`` with a clear message if the file has no ``---``
    delimited YAML frontmatter (e.g. a plain markdown or reserved file).
    """
    return parse_concept_text(read_markdown(Path(path)), path)


#: A delimiter of a frontmatter block: ``---`` at the start of a line, with
#: nothing after it but spaces or tabs. YAML also takes a comment or a value
#: after its ``---``; a delimiter does not.
_DELIMITER = re.compile(r"(?:\A|(?<=\A\ufeff)|(?<=[\r\n]))---[ \t]*(?=[\r\n]|\Z)")
_EXACT_DELIMITER = re.compile(r"(?:\A|(?<=[\r\n]))---(?=[\r\n]|\Z)")
#: The start of a page that means to open with a block: three dashes are its
#: first text, whatever follows them. Four or more are a rule.
_OPENS_WITH_DASHES = re.compile(r"[\ufeff \t\r\n]*---(?!-)")


def split_frontmatter(raw: str, *, exact: bool = False) -> tuple[str, str, str] | None:
    """Split markdown into ``(lead, frontmatter, body)``, or ``None`` with no closed block at the top.

    The block comes first: only a byte order mark or blank lines may stand before
    it, and they are returned as *lead* for a caller that rewrites the file. It
    opens and closes at the first two delimiter lines, so a ``---`` inside a
    value stays in the value. Pass exact=True for OKF 0.3 delimiter lines.
    """
    delimiter = _EXACT_DELIMITER if exact else _DELIMITER
    opening = delimiter.match(raw) if exact else delimiter.search(raw)
    if opening is None or raw[: opening.start()].strip("\ufeff \t\r\n"):
        return None
    closing = delimiter.search(raw, opening.end())
    if closing is None:
        return None
    return raw[: opening.start()], raw[opening.end() : closing.start()], raw[closing.end() :]


class DocumentError(ValueError):
    """A Markdown input error with a filename and optional line number."""

    def __init__(self, where: str, reason: str, line: int | None = None):
        self.where = where
        self.reason = reason
        self.line = line
        super().__init__(f"{where}: {reason}")


class FrontmatterError(DocumentError):
    code = "document.frontmatter"


class DocumentEncodingError(DocumentError):
    code = "document.encoding"


def read_markdown(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise DocumentEncodingError(str(path), "Markdown must be encoded as UTF-8.") from exc


def _load_frontmatter(front: str, where: str, lead: str, *, exact=False) -> dict:
    """The mapping a frontmatter block holds; *where* names the file in errors."""
    try:
        data = frontmatter_yaml().load(front)
        if not exact and data is None and all(not line.split("#", 1)[0].strip() for line in front.splitlines()):
            data = {}  # Historical producers sometimes wrote an empty block.
    except (YAMLError, ValueError, OverflowError) as exc:
        # Explicit scalar tags can reject a date or number without a YAML mark.
        mark = getattr(exc, "problem_mark", None)
        line = len(re.findall(r"\r\n?|\n", lead)) + mark.line + 1 if mark is not None else None
        problem = getattr(exc, "problem", None) or str(exc)
        raise FrontmatterError(where, f"frontmatter is not valid YAML: {problem}", line) from exc
    if not isinstance(data, dict):
        raise FrontmatterError(where, f"frontmatter must be a mapping, not {type(data).__name__}")
    return data


def effective_okf_version(meta: dict):
    """An explicit OKF version wins. Each known LOKF profile identifies its OKF version."""
    version = meta.get("okf_version")
    if version is not None and version != "" and version != []:
        return version
    profile = meta.get("lokf_version")
    return profile if profile in ("0.1", "0.2", "0.3") else None


def parse_index_text(raw: str, where: str = "<text>") -> dict:
    """The frontmatter of a bundle's ``index.md``, or ``{}`` for a plain page.

    An index needs no block, unlike a concept. A page that opens with ``---``
    and has no closed block is an error all the same, as ``base_iri`` would go
    unread.
    """
    parts = split_frontmatter(raw)
    if parts:
        data = _load_frontmatter(parts[1], where, parts[0])
        _normalize_fields(data, "index")
        if effective_okf_version(data) == "0.3" and split_frontmatter(raw, exact=True) != parts:
            raise FrontmatterError(where, "OKF 0.3 requires exact opening and closing delimiter lines")
        return isoify(data, family="index")
    if _OPENS_WITH_DASHES.match(raw):
        raise FrontmatterError(where, "frontmatter is not closed by '---' on a line of its own")
    return {}


def parse_concept_text(raw: str, where: str = "<text>") -> dict:
    """:func:`parse_concept` for markdown already read; *where* names it in errors."""
    data, _ = parse_concept_fields(raw, where)
    if not isinstance(data.get("type"), str) or not data["type"].strip():
        raise FrontmatterError(where, "a concept must have a non-empty string type")
    normalize_for_consumption(data)
    return data


def parse_concept_fields(raw: str, where: str, *, optional=False, exact=False) -> tuple[dict, tuple[str, ...]]:
    """Parse once, retaining which authored mappings were wrapped for projection."""
    parts = split_frontmatter(raw, exact=exact)
    if parts is None:
        opening = _EXACT_DELIMITER.match(raw) if exact else _DELIMITER.match(raw.lstrip("\ufeff \t\r\n"))
        if optional and opening is None:
            return {}, ()
        raise FrontmatterError(
            where, "no YAML frontmatter (expected a block at the top of the file, "
            "opened and closed by '---' on a line of its own)"
        )
    lead, front, body = parts
    d = isoify(_load_frontmatter(front, where, lead, exact=exact))
    d["body"] = body.strip()
    if isinstance(d.get("type"), str) and d["type"] in OKF_TYPE_ALIASES:
        d["type"] = OKF_TYPE_ALIASES[d["type"]]
    # Normalize OKF cardinalities before passing a document to any consumer.
    # Unknown extension values keep their authored shape, including nulls.
    _normalize_fields(d)
    mappings = tuple(k for k in ("tags", "sources", "parameters", "verified", "refuted")
                     if k in d and (isinstance(d[k], dict) or k == "tags" and isinstance(d[k], str)))
    for key in mappings:
        d[key] = [d[key]]
    return d, mappings


# Empty values have absent-key semantics only in the standard fields. Descend
# through known families so an extension's private keys are left untouched.
_OKF_FIELDS = {
    "concept": ("type title description resource tags sources usage_window generated verified "
                "status stale_after superseded_by runtime parameters computation executor attester"),
    "sources": "resource id title author usage_count last_modified usage_window",
    "usage_window": "from to",
    "generated": "by at",
    "verified": "by at",
    "parameters": "name type required",
    "executor": "resource receipt",
    "attester": "resource",
    "index": "okf_version title description license",
}


def _normalize_fields(data, family="concept"):
    if not isinstance(data, dict):
        return
    for key in _OKF_FIELDS[family].split():
        if key not in data:
            continue
        value = data[key]
        if value is None or value == "" or value == []:
            del data[key]
        elif key in _OKF_FIELDS:
            for entry in value if isinstance(value, list) else [value]:
                _normalize_fields(entry, key)
        elif key == "receipt" and isinstance(value, str):
            data[key] = [value]


def incomplete_entries(data):
    """Family entries whose required fields are absent (normalized list indexes)."""
    for family, keys in (("sources", ("resource",)), ("verified", ("by", "at")),
                         ("parameters", ("name", "type")), ("generated", ("by",))):
        if family not in data:
            continue
        value = data[family]
        listed = family != "generated"
        entries = value if listed and isinstance(value, list) else [value]
        for i, entry in enumerate(entries):
            missing = [k for k in keys if not isinstance(entry, dict) or k not in entry]
            if missing:
                yield family, i if listed else None, missing


def normalize_for_consumption(data):
    """Drop incomplete standard-family entries from a consumer's working copy."""
    for family, index, _ in reversed(list(incomplete_entries(data))):
        if index is None or not isinstance(data[family], list):
            del data[family]
        else:
            del data[family][index]
            if not data[family]:
                del data[family]
    for entry in data.get("parameters", []):
        if isinstance(entry, dict):
            entry.setdefault("required", False)
