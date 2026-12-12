"""Consumer-side trust, provenance, and lifecycle semantics (OKF v0.3 §5).

OKF v0.3 records trust *signals* in frontmatter; deriving meaning from them
is the consumer's job. This module implements the derivations the spec
defines, on plain concept-frontmatter dicts (:attr:`Concept.data`):

- :func:`verifications` — the ``verified`` events, normalizing the bare
  single-mapping form to a one-element list (a consumer MUST, §5.2).
- :func:`trust_tier` — unverified / machine-confirmed / human-reviewed,
  from events current at the last meaningful edit (§5.3, §7).
- :func:`effective_status` — ``status`` with the specified default
  (absent ⇒ ``stable``, §5.4).
- :func:`is_stale` — instant comparison against ``stale_after`` (§5.5).
- :func:`generated_at` — ``generated.at`` with the sanctioned fallback to
  the superseded v0.1 ``timestamp`` field (§13.1).
- :func:`revised_at` / :func:`last_changed_at` — the latest in-place edit a
  producer records apart from ``generated`` (LOKF ``revised``), and the
  last meaningful change read as the later of the two.
- :func:`refutations` / :func:`active_refutations` / :func:`refuted_at` —
  the ``refuted`` events (LOKF's negative counterpart of ``verified``), the
  ones not older than the last meaningful change, and the latest of those.
  A refutation never changes the tier, which OKF derives from ``verified``.

Consumers retain unknown status strings and treat malformed expiry times
as stale. Earlier verification events remain available as history (§11).
"""
from __future__ import annotations

import datetime as dt
import re

#: Trust tiers, lowest to highest (§5.3).
UNVERIFIED = "unverified"
MACHINE_CONFIRMED = "machine-confirmed"
HUMAN_REVIEWED = "human-reviewed"

#: Lifecycle states (§5.4). Absent ``status`` means stable.
STATUSES = ("draft", "stable", "deprecated")
DEFAULT_STATUS = "stable"


_ACTOR = re.compile(r"[^\s:/]+:\S+|[^\s/]+/[^\s/]+")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_DATE_TIME = re.compile(
    _DATE.pattern + r"[Tt][0-9]{2}:[0-5][0-9]:[0-5][0-9](?:\.[0-9]+)?"
    r"(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def _absent(value) -> bool:
    return value is None or value == "" or value == []


def _actor(value) -> bool:
    return isinstance(value, str) and _ACTOR.fullmatch(value) is not None


def is_human_actor(actor: str) -> bool:
    """True for a ``human:<id>`` actor (§7)."""
    return _actor(actor) and actor.startswith("human:")


def _items(value) -> list:
    if _absent(value):
        return []
    return value if isinstance(value, list) else [value]


def verifications(data: dict) -> list[dict]:
    """Well-formed verification events, including history (§5.2)."""
    return [
        event for event in _items(data.get("verified"))
        if isinstance(event, dict) and _actor(event.get("by"))
        and _as_datetime(event.get("at")) is not None
    ]


def refutations(data: dict) -> list[dict]:
    """The concept's ``refuted`` events as a list of ``{by, at, reason}``
    dicts, normalized as :func:`verifications` normalizes ``verified``."""
    r = data.get("refuted")
    if isinstance(r, dict):
        return [r]
    if isinstance(r, list):
        return [e for e in r if isinstance(e, dict)]
    return []


def trust_tier(data: dict) -> str:
    """Derive the §5.3 tier from events at or after the last meaningful edit."""
    cutoff = None
    for key in ("generated", "revised"):
        event = data.get(key)
        if _absent(event):
            continue
        changed = _as_datetime(event.get("at")) if isinstance(event, dict) else None
        if changed is None:
            # A change was recorded but its time is unknown.
            return UNVERIFIED
        if cutoff is None or changed > cutoff:
            cutoff = changed
    tier = UNVERIFIED
    for event in verifications(data):
        if cutoff is not None and _as_datetime(event["at"]) < cutoff:
            continue
        if is_human_actor(event["by"]):
            return HUMAN_REVIEWED
        tier = MACHINE_CONFIRMED
    return tier


def effective_status(data: dict) -> str:
    """Return the authored lifecycle status. Only an absent status defaults to stable."""
    value = data.get("status")
    return DEFAULT_STATUS if _absent(value) else str(value)


def is_stale(data: dict, today: dt.date | None = None) -> bool:
    """Compare the current instant to the deadline, inclusively (§5.5).

    A supplied date selects midnight UTC. An unparseable deadline needs a recheck.
    """
    value = data.get("stale_after")
    if _absent(value):
        return False
    after = _as_datetime(value)
    now = _as_datetime(today) if today is not None else dt.datetime.now(dt.timezone.utc)
    return after is None or now is None or now >= after


def _time_text(value) -> str | None:
    if isinstance(value, dt.date):
        return value.isoformat()
    return str(value) if value else None


def generated_at(data: dict) -> str | None:
    """When the content last meaningfully changed.

    ``generated.at`` when present. The superseded v0.1 ``timestamp`` is
    consulted **only when ``generated`` is absent** — §13.1 licenses the
    fallback for absence alone, so a ``generated`` that carries no ``at``
    (legal: only ``by`` is required) yields None rather than an unrelated
    legacy timestamp. Returned as the ISO string the frontmatter carries.
    """
    gen = data.get("generated")
    if gen is not None:
        at = gen.get("at") if isinstance(gen, dict) else None
        return _time_text(at)
    ts = data.get("timestamp")
    return _time_text(ts)


def revised_at(data: dict) -> str | None:
    """``revised.at``: the latest in-place edit, when the producer keeps
    ``generated`` as the production event and records edits apart from it
    (LOKF ``revised``, open-knowledge-format#28). None when absent, or when
    the event carries no ``at``."""
    rev = data.get("revised")
    at = rev.get("at") if isinstance(rev, dict) else None
    return _time_text(at)


def last_changed_at(data: dict) -> str | None:
    """When the content last meaningfully changed: the later of
    :func:`revised_at` and :func:`generated_at`, as the ISO string the
    frontmatter carries.

    A producer that restamps ``generated.at`` on each edit writes no
    ``revised``; one that keeps ``generated`` as the production event
    writes ``revised`` on each edit. Both read the same way here. A time
    that does not parse yields to the other; when neither parses, the
    first present is returned as it is, as :func:`generated_at` does.
    """
    present = [(t, _as_datetime(t)) for t in (revised_at(data), generated_at(data)) if t]
    dated = [(t, d) for t, d in present if d is not None]
    if dated:
        return max(dated, key=lambda td: td[1])[0]
    return present[0][0] if present else None


def _as_datetime(value) -> dt.datetime | None:
    """Read an RFC 3339 date or offset date-time and return its UTC instant (§5)."""
    try:
        if isinstance(value, dt.datetime):
            parsed = value
        elif isinstance(value, dt.date):
            return dt.datetime.combine(value, dt.time(), tzinfo=dt.timezone.utc)
        elif isinstance(value, str) and _DATE.fullmatch(value):
            return dt.datetime.combine(dt.date.fromisoformat(value), dt.time(), tzinfo=dt.timezone.utc)
        elif isinstance(value, str) and _DATE_TIME.fullmatch(value):
            parsed = dt.datetime.fromisoformat(value.upper().replace("Z", "+00:00"))
        else:
            return None
        return parsed.astimezone(dt.timezone.utc) if parsed.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def _timestamp_warning(path, value):
    if not _absent(value) and _as_datetime(value) is None:
        yield "okf.timestamp", path, "Expected an RFC 3339 date or a date-time with an offset."


def _window_warnings(path, window):
    if isinstance(window, dict):
        for key in ("from", "to"):
            yield from _timestamp_warning((*path, key), window.get(key))


def okf_diagnostics(data: dict):
    """Yield (code, field path, message) warnings for OKF trust and lifecycle fields."""
    status = data.get("status")
    if not _absent(status) and status not in STATUSES:
        yield "okf.status", ("status",), "Unrecognized status. This concept is excluded from stable results."
    yield from _timestamp_warning(("stale_after",), data.get("stale_after"))
    generation = data.get("generated")
    if isinstance(generation, dict):
        yield from _timestamp_warning(("generated", "at"), generation.get("at"))
    yield from _window_warnings(("usage_window",), data.get("usage_window"))
    for index, source in enumerate(_items(data.get("sources"))):
        if isinstance(source, dict):
            path = ("sources", index)
            yield from _timestamp_warning((*path, "last_modified"), source.get("last_modified"))
            yield from _window_warnings((*path, "usage_window"), source.get("usage_window"))
    for index, event in enumerate(_items(data.get("verified"))):
        path = ("verified", index)
        if not isinstance(event, dict):
            yield "okf.verification", path, "Expected a verification event with by and at."
            continue
        if not _actor(event.get("by")):
            yield "okf.actor", (*path, "by"), "Verification requires a scheme:id or producer/version actor."
        if _absent(event.get("at")):
            yield "okf.required", (*path, "at"), "Verification requires a timestamp."
        else:
            yield from _timestamp_warning((*path, "at"), event["at"])


def human_reviewed_at(data: dict) -> str | None:
    """Latest valid human review timestamp, normalized to UTC."""
    times = [
        at for event in verifications(data)
        if is_human_actor(event.get("by"))
        if (at := _as_datetime(event.get("at"))) is not None
    ]
    return max(times).isoformat().replace("+00:00", "Z") if times else None


def edited_since_human_review(data: dict) -> bool:
    """Whether a meaningful edit follows the latest dated human review.

    The edit is :func:`last_changed_at`, so a producer that writes ``revised``
    and one that restamps ``generated.at`` are read alike. Missing or
    malformed timestamps mean unknown (False), not unchanged. Review revision
    identifiers do not alter this timestamp comparison.
    """
    changed = _as_datetime(last_changed_at(data))
    reviewed = _as_datetime(human_reviewed_at(data))
    return changed > reviewed if changed is not None and reviewed is not None else False


def active_refutations(data: dict) -> list[dict]:
    """The refutations that still stand: each not older than the last
    meaningful change (:func:`last_changed_at`). An edit dated after a
    refutation leaves it on record as history. An undated refutation, or one
    on content whose last change is undated, stands until it is removed:
    unknown is never read as resolved."""
    changed = _as_datetime(last_changed_at(data))
    return [
        event for event in refutations(data)
        if changed is None or (at := _as_datetime(event.get("at"))) is None or at >= changed
    ]


def refuted_at(data: dict) -> str | None:
    """Latest dated active refutation, normalized to UTC."""
    times = [
        at for event in active_refutations(data)
        if (at := _as_datetime(event.get("at"))) is not None
    ]
    return max(times).isoformat().replace("+00:00", "Z") if times else None


def trust_summary(data: dict, today: dt.date | None = None) -> dict:
    """All derived signals in one dict — the shape consumer surfaces show."""
    return {
        "trust_tier": trust_tier(data),
        "status": effective_status(data),
        "stale": is_stale(data, today),
        "generated_at": generated_at(data),
        "revised_at": revised_at(data),
        "last_changed_at": last_changed_at(data),
        "verified_count": len(verifications(data)),
        "human_reviewed_at": human_reviewed_at(data),
        "edited_since_human_review": edited_since_human_review(data),
        "refuted": bool(active_refutations(data)),
        "refuted_at": refuted_at(data),
    }
