"""Bounds and continuations for MCP reads. A page is measured as a tool
result, including the text copy of structured data and the cursor itself.
"""
from __future__ import annotations

from collections import OrderedDict
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cache, cached_property, partial
from hashlib import sha256
import hmac
from io import BytesIO
from itertools import chain
import json
import secrets
from threading import Lock
from time import monotonic
from typing import Any

from pydantic import TypeAdapter
import pyoxigraph as ox


to_json = TypeAdapter(Any).dump_json
_decode_row = TypeAdapter(dict[str, str | None]).validate_json
RESPONSE_BYTES = 2 * 1024 * 1024
MIN_BYTES = 1024
ROWS_MAX = 1000
TRIPLES_MAX = 2000
GRAPH_TERM_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class ReadLimits:
    max_bytes: int = RESPONSE_BYTES
    max_rows: int = ROWS_MAX
    max_triples: int = TRIPLES_MAX
    result_meta: dict | None = None
    ascii_only: bool = False

    def rows(self, limit=None):
        return self.max_rows if limit is None else max(1, min(limit, self.max_rows))

    def triples(self, limit=None):
        return self.max_triples if limit is None else max(1, min(limit, self.max_triples))


# The SDK runs sync tools in worker threads with the caller's context.
read_limits = ContextVar("read_limits", default=ReadLimits())
_CURSOR_KEY = secrets.token_bytes(32)
# A decimal offset, a dot and a hex tag. SELECT prepends a hex answer ID and a colon.
_MAX_OFFSET_DIGITS = 16
_TAG_CHARS = 2 * sha256().digest_size
_MAX_CURSOR_CHARS = _MAX_OFFSET_DIGITS + 1 + _TAG_CHARS
_ANSWER_ID_BYTES = 16
_MAX_SELECT_CURSOR_CHARS = 2 * _ANSWER_ID_BYTES + 1 + _MAX_CURSOR_CHARS


class PageError(ValueError):
    """An unavailable continuation or a page that cannot make progress."""


def budget(max_bytes):
    cap = read_limits.get().max_bytes
    if max_bytes is None:
        return cap
    if type(max_bytes) is not int or max_bytes < MIN_BYTES:
        raise PageError(f"max_bytes must be at least {MIN_BYTES}")
    return min(max_bytes, cap)


def encoded_size(result, limits=None):
    """Measure the JSON result as the negotiated transport will send it."""
    limits = limits or read_limits.get()
    if limits.result_meta:
        # The runner stamps modern replies after call_tool returns. Include it
        # while fitting pages, without changing the SDK's actual return value.
        result = result.model_copy(update={"meta": {**limits.result_meta, **(result.meta or {})}})
    if limits.ascii_only:
        # Modern Streamable HTTP uses compact json.dumps with ensure_ascii.
        data = result.model_dump(mode="json", by_alias=True, exclude_none=True)
        return len(json.dumps(data, ensure_ascii=True, separators=(",", ":")))
    return len(to_json(result, by_alias=True, exclude_none=True))


def result_size(data, *, structured=False):
    """Mirror the SDK's text rendering for a JSON object. The server checks
    the actual converted result too, including on SDK upgrades."""
    from mcp.types import CallToolResult, TextContent

    def block(item):
        return TextContent(type="text", text=to_json(item, indent=2).decode())

    if isinstance(data, list):
        result = CallToolResult(content=[block(row) for row in data], structured_content={"result": data})
    else:
        result = CallToolResult(content=[block(data)], structured_content=data if structured else None)
    return encoded_size(result)


def cursor(scope, offset):
    """Bind the next position to the exact read, without putting paths or queries on the wire."""
    tag = hmac.new(_CURSOR_KEY, to_json([scope, offset]), sha256).hexdigest()
    return f"{offset}.{tag}"


def offset(token):
    if token is None:
        return 0
    if len(token) <= _MAX_CURSOR_CHARS and token.isascii():
        start, _, tag = token.partition(".")
        if len(tag) == _TAG_CHARS and start.isdecimal() and not start.startswith("0"):
            return int(start)
    raise PageError("Invalid cursor. Restart the read.")


def position(token, scope):
    start = offset(token)
    if token is None or hmac.compare_digest(token, cursor(scope, start)):
        return start
    raise PageError("Invalid or stale cursor. Restart the read.")


def take(items, limit, max_bytes, *, weight):
    """Stop collecting at a count or byte bound, with one item of lookahead."""
    page = []
    remaining = max_bytes
    for item in items:
        if len(page) == limit:
            return page, "limit"
        remaining -= weight(item)
        if remaining < 0:
            return page, "bytes"
        page.append(item)
    return page, None


def fit(items, reason, render, max_bytes, *, structured=False, allow_empty=False, fallback=None):
    """Try the full candidate first, then shrink it at item boundaries.
    Always measure the final metadata, even on an empty answer."""
    def attempt(n, why):
        batch = items if n == len(items) else items[:n]
        # A long prefix block can crowd a small graph out of the result.
        for encode in (render, fallback) if fallback else (render,):
            try:
                data = encode(batch, why)
            except _RDFTooLarge:
                continue
            if result_size(data, structured=structured) <= max_bytes:
                return data
        return None

    if not items and reason == "staging":
        raise PageError("One RDF statement exceeds the staging limit. Narrow the request.")
    if items or not reason:
        full = attempt(len(items), reason)
        if full is not None:
            return full
    # A smaller preview still reflects any triples lost during staging.
    cut = "staging" if reason == "staging" else "bytes"
    lo, hi, best = 0 if allow_empty else 1, len(items) - 1, None
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = attempt(mid, cut)
        if candidate is None:
            hi = mid - 1
        else:
            best, lo = candidate, mid + 1
    if best is None:
        raise PageError("One item or its metadata exceeds the response budget. Narrow the request or raise the limit.")
    return best


def fit_text(text, start, render, cap):
    """Find a UTF-8 chunk without repeatedly encoding the accepted prefix.
    JSON string escaping is additive. Charge only the extra text on each
    step, but always measure the current byte offsets and cursor."""
    lo, hi, end = 0, len(text), start
    mid = hi  # Try the complete answer first. It may need no cursor.
    while True:
        part = text[lo:mid]
        stop = end + len(part.encode())
        # Both copies contain at least the original UTF-8 bytes.
        data = render(part, stop)
        overhead = result_size(render("", stop), structured=True)
        size = overhead + 2 * (stop - end)
        if size <= cap:
            size = result_size(data, structured=True)
        if size <= cap:
            if mid == len(text):
                return data
            cap -= size - overhead
            lo, end = mid, stop
        else:
            hi = mid - 1
        if lo >= hi:
            break
        mid = (lo + hi + 1) // 2
    if not lo:
        raise PageError("Document metadata or one character exceeds the response budget. Raise the limit.")
    return render(text[:lo], end)


def _query_triples(result, limit, cap):
    """Keep native triples while they fit. Switch to shared terms without
    replaying the query or dropping the triple that crossed the bound."""
    remaining = max(GRAPH_TERM_BYTES, cap)
    batch = []
    for triple in result:
        if len(batch) == limit:
            return batch, "limit"
        remaining -= len(str(triple).encode())
        if remaining < 0:
            return take_graph(chain(batch, (triple,), result), limit, cap)
        batch.append(triple)
    return batch, None


def take_graph(triples, limit, cap, *, weight=None):
    """Stage each distinct RDF term once. A repeated subject can be much
    larger in expanded triples than in the Turtle or TriG answer."""
    remaining = max(GRAPH_TERM_BYTES, cap)
    terms, seen, batch = {}, set(), []
    for triple in triples:
        row = tuple(triple)
        if isinstance(triple, ox.Quad) and row in seen:
            continue
        if len(batch) == limit:
            return batch, "limit"
        if weight is None:
            for term in row:
                if term not in terms:
                    remaining -= len(str(term).encode())
                    if remaining < 0:
                        return batch, "staging"
                    terms[term] = term
            row = tuple(map(terms.__getitem__, row))
        else:
            cap -= weight(triple)
            if cap < 0:
                return batch, "bytes"
        if isinstance(triple, ox.Quad):
            seen.add(row)  # A walk can reach the same quad from either end.
        batch.append(row)
    return batch, None


def _canonical_triples(rows):
    """Stabilize complete toolkit answers without expanding repeated terms."""
    if any(isinstance(term, (ox.BlankNode, ox.Triple)) for row in rows for term in row):
        dataset = ox.Dataset(ox.Quad(*row) for row in rows)
        dataset.canonicalize(ox.CanonicalizationAlgorithm.RDFC_1_0)
        terms = {}
        rows = [tuple(terms.setdefault(t, t) for t in (q.subject, q.predicate, q.object)) for q in dataset]
    # A long subject or predicate may occur in thousands of triples. Share
    # its sort key as well as the term itself for the duration of this sort.
    key = cache(str)
    return sorted(rows, key=lambda row: tuple(map(key, row)))


class _RDFTooLarge(Exception):
    pass


class _RDFBuffer(BytesIO):
    def __init__(self, cap):
        super().__init__()
        self.cap = cap

    def write(self, data):
        if self.tell() + len(data) > self.cap:
            raise _RDFTooLarge
        return super().write(data)


def serialize_graph(rows, fmt, prefixes, cap):
    """Stream from shared terms. Even the unprefixed fallback may expand
    far beyond the page budget, so stop the serializer at the byte limit."""
    output = _RDFBuffer(cap)
    if rows and isinstance(rows[0], ox.Triple):
        items = rows
    elif fmt == ox.RdfFormat.TURTLE:
        items = (ox.Triple(*row[:3]) for row in rows)
    else:
        items = (ox.Quad(*row) for row in rows)
    ox.serialize(items, output=output, format=fmt, prefixes=prefixes)
    return output.getvalue().decode()


@dataclass
class _Select:
    columns: list[str]
    rows: list[bytes]
    cut: str | None

    @cached_property
    def size(self):
        return len(to_json(self.columns)) + sum(map(len, self.rows))


@dataclass
class _Graph:
    triples: list
    cut: str | None


class SelectPages:
    """Short-lived answers owned by one snapshot reader. Replaying a query
    with OFFSET would change unordered rows, blank nodes and computed values.
    Keep bounded encoded rows, never an iterator, transaction or live graph.
    """

    max_bytes = 8 * 1024 * 1024
    max_rows = 10_000
    max_results = 16
    lifetime = 300

    def __init__(self):
        self._lock = Lock()
        self._answers = OrderedDict()

    def _expire(self, now):
        # All entries have the same lifetime and are stored in creation order.
        while self._answers and next(iter(self._answers.values()))[0] <= now:
            self._answers.popitem(last=False)

    def remember(self, key, answer):
        size = answer.size
        with self._lock:
            now = monotonic()
            self._expire(now)
            used = sum(entry[1] for entry in self._answers.values())
            while self._answers and (len(self._answers) >= self.max_results or used + size > self.max_bytes):
                _, old = self._answers.popitem(last=False)
                used -= old[1]
            self._answers[key] = (now + self.lifetime, size, answer)

    def resume(self, token, scope):
        if len(token) > _MAX_SELECT_CURSOR_CHARS:
            raise PageError("Invalid cursor. Restart the query.")
        key, _, part = token.partition(":")
        start = position(part, (scope, key))
        with self._lock:
            self._expire(monotonic())
            hit = self._answers.get(key)
            if hit is None:
                raise PageError("Query result unavailable. Restart the query.")
            return key, start, hit[2]


def _collect(store, query, limit, cap, pages):
    """Consume the thread-bound Oxigraph iterator here. Nothing in a cursor
    or a subsequent page-size error should keep it alive across workers."""
    result = store.query(query)
    if isinstance(result, ox.QueryBoolean):
        return bool(result)
    if isinstance(result, ox.QueryTriples):
        count = read_limits.get().triples(limit)
        return _Graph(*_query_triples(result, count, cap))

    columns = [v.value for v in result.variables]
    rows = (to_json({c: term.value if term is not None else None for c, term in zip(columns, solution)})
            for solution in result)
    count = read_limits.get().rows(limit)
    if pages is not None:
        # Only an explicit request for pagination reads past the first page.
        count = max(count, pages.max_rows)
        cap = max(cap, pages.max_bytes - len(to_json(columns)))
    return _Select(columns, *take(rows, count, cap, weight=len))


def query_page(store, query, limit=None, max_bytes=None, *, snapshot=None, pages=None, token=None, toolkit=False):
    """Read one bounded SPARQL answer. Only a frozen SELECT can continue."""
    cap = budget(max_bytes)
    meta = {"snapshot": snapshot} if snapshot else {}

    def answer(data, reason, **fields):
        if toolkit and limit is None and max_bytes is None:
            if reason:
                return {"error": "Result exceeds the read limit. Narrow the query or pass limit for a preview."}
            return data
        out = {**meta, **data, **fields, "truncated": bool(reason)}
        if reason:
            out["reason"] = reason
        return out

    scope = (snapshot, sha256(query.encode()).hexdigest()) if pages is not None else None
    start = 0
    if token is not None:
        key, start, result = pages.resume(token, scope)
    else:
        try:
            result = _collect(store, query, limit, cap, pages)
        except Exception as exc:  # noqa: BLE001 — surface SPARQL errors to the agent
            return {**meta, "error": f"query failed: {exc}"}
        if isinstance(result, bool):
            return {**meta, "boolean": result}
        if isinstance(result, _Graph):
            if toolkit and not result.cut:
                result.triples = _canonical_triples(result.triples)

            def graph(batch, reason, prefixes=store.prefixes):
                turtle = serialize_graph(batch, ox.RdfFormat.TURTLE, prefixes, cap)
                return answer({"turtle": turtle}, reason, count=len(batch))

            fallback = partial(graph, prefixes=None) if store.prefixes else None
            return fit(result.triples, result.cut, graph, cap, structured=bool(snapshot), fallback=fallback)

    rows, cut = result.rows, result.cut
    resumable = False
    if pages is not None:
        if token is None:
            key = secrets.token_hex(_ANSWER_ID_BYTES)
        count = read_limits.get().rows(limit)
        rows, cut = take(rows[start:start + count + 1], count, cap, weight=len)
        cut = cut or result.cut
        resumable = not result.cut and len(result.rows) <= pages.max_rows and result.size <= pages.max_bytes

    # A Python caller may mutate a returned page. Keep cache metadata private.
    columns = result.columns.copy()

    def render(batch, reason):
        # A complete answer can exceed the cache. Only a preview needs a continuation.
        if reason and pages is not None and not resumable:
            reason = "retention"
        data = answer({"columns": columns, "rows": batch}, reason)
        if reason and resumable:
            data["next_cursor"] = key + ":" + cursor((scope, key), start + len(batch))
        return data

    data = fit(list(map(_decode_row, rows)), cut, render, cap, structured=bool(snapshot))
    if token is None and "next_cursor" in data:
        pages.remember(key, result)
    return data
