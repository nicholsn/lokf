"""Validated, single-bundle publication on the local snapshot store.

The operator selects the bundle, validation policy and writers. Only the initial
import reads Markdown from the checkout. Each edit starts from a retained head.
"""
from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager, nullcontext
from dataclasses import dataclass
import errno
from functools import wraps
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4

from typing_extensions import NotRequired, TypedDict

from lokf import snapshots
from lokf.model import RESERVED, bundle_markdown_files, load_bundle
from lokf.parse import read_markdown, split_frontmatter
from lokf.propose import _rt_yaml, proposal_row, propose
from lokf.registry_mcp import DOCUMENT_MAX_BYTES
from lokf.resources import TrackedFiles
from lokf.schema import _PinnedProject, vocabulary
from lokf.snapshots import _digest, _json
from lokf.validation import _bounded, _validate_bundle


class Publication(TypedDict):
    """The write precondition and corresponding read pin."""
    generation: str
    snapshot: str


class OperationReceipt(TypedDict):
    """A writer-scoped outcome. An unknown operation may still be in flight."""
    operation_id: str
    outcome: Literal["published", "conflict", "invalid", "incomplete", "rejected", "unknown"]
    expected_generation: NotRequired[str]
    generation: NotRequired[str]
    snapshot: NotRequired[str]
    validation: NotRequired[dict]
    error: NotRequired[str]


def _identifier(value):
    if not isinstance(value, str) or not value.isprintable() or not value.strip() or len(value) > 128:
        raise ValueError("Expected a non-empty identifier of at most 128 printable characters")
    return value


def _policy(writers, shacl, strict):
    if not isinstance(writers, list) or type(shacl) is not bool or type(strict) is not bool:
        raise ValueError("Supply a list of writers and boolean validation flags")
    return _json({"writers": sorted({_identifier(w) for w in writers}),
                  "shacl": shacl, "strict": strict})


def _encoded_chunks(text):
    for offset in range(0, len(text), 65536):
        yield text[offset:offset + 65536].encode()


def _request_digest(generation, changes):
    """Bind the ordered request without serializing a second copy of every document."""
    manifest = []
    for change in changes:
        if "markdown" in change:
            digest = sha256()
            for block in _encoded_chunks(change["markdown"]):
                digest.update(block)
            change = dict(change, markdown=digest.hexdigest())
        manifest.append(change)
    return _digest(_json([generation, manifest]).encode())


@contextmanager
def _connection(store, *, write=False):
    mode = "rw" if write else "ro"
    uri = Path(store).resolve().as_uri() + "?mode=" + mode
    with closing(sqlite3.connect(uri, uri=True, timeout=snapshots._LOCK_TIMEOUT)) as db, db:
        if write:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
        else:
            db.execute("BEGIN")
        snapshots._check_format(db)
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='publication'").fetchone():
            raise ValueError("Expected a managed bundle store")
        yield db


def configure_store(store: Path, *, writers: list[str], shacl: bool = False, strict: bool = False) -> None:
    """Replace the operator's complete writer list and check policy. An empty list revokes all writers."""
    policy = _policy(writers, shacl, strict)
    with _connection(store, write=True) as db:
        db.execute("UPDATE publication SET policy=?, epoch=epoch+1", (policy,))


@dataclass(frozen=True)
class _Head:
    source: Path
    root: Path
    policy: dict
    epoch: int
    generation: str
    snapshot: str

    @property
    def scope(self):
        return _json([str(self.source), "managed", str(self.root)])

    def info(self):
        return {"generation": self.generation, "snapshot": self.snapshot}


def _head(db, writer):
    source, root, policy, epoch, generation, snapshot = db.execute(
        "SELECT source, root, policy, epoch, generation, revision FROM publication CROSS JOIN head"
    ).fetchone()
    policy = json.loads(policy)
    if writer not in policy.pop("writers"):
        raise PermissionError("Writer is not authorized for this bundle")
    return _Head(Path(source), Path(root), policy, epoch, generation, snapshot)


def _file_digest(path, info, buffer, destination):
    """Hash the same bytes we copy, using one buffer for the whole tree."""
    digest = sha256()
    with path.open("rb") as stream, (destination.open("xb") if destination else nullcontext()) as copy:
        if not stat.S_ISREG(info.st_mode) or not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError(f"Resource changed during staging: {path.name}")
        while size := stream.readinto(buffer):
            digest.update(buffer[:size])
            if copy:
                copy.write(buffer[:size])
    return "sha256:" + digest.hexdigest()


def _tree(root, *, destination=None, skip_markdown=None):
    """Fingerprint a dedicated resource tree, optionally copying it into private staging."""
    files = {}
    pending = [root]
    buffer = memoryview(bytearray(256 * 1024))
    while pending:
        directory = pending.pop()
        if directory.resolve(strict=True) != directory:
            raise ValueError("Resource directory was redirected")
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                path = Path(entry.path)
                name = path.relative_to(root).as_posix()
                if entry.is_symlink():
                    raise ValueError(f"Managed inputs cannot be symbolic links: {name}")
                if entry.is_dir(follow_symlinks=False):
                    pending.append(path)
                    files[name] = None
                    if destination:
                        (destination / name).mkdir(exist_ok=True)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    raise ValueError(f"Expected a regular file: {name}")
                if entry.name.endswith(".md") and skip_markdown and path.is_relative_to(skip_markdown):
                    continue
                info = entry.stat(follow_symlinks=False)
                if entry.name.endswith(".md") and info.st_size > DOCUMENT_MAX_BYTES:
                    raise ValueError(f"Document exceeds {DOCUMENT_MAX_BYTES} bytes: {name}")
                files[name] = _file_digest(path, info, buffer, destination / name if destination else None)
    return files


def _restore(db, head, directory):
    manifest = snapshots.SnapshotReader._manifest(snapshots.SnapshotReader._snapshot_row(db, head.snapshot))
    member = manifest["members"][0]
    documents = {}
    for path, digest, raw in db.execute(
        "SELECT path, digest, markdown FROM documents LEFT JOIN blobs USING (digest) WHERE member=?",
        (member["revision"],),
    ):
        target = directory / path
        if not target.resolve().is_relative_to(directory) or raw is None or _digest(raw) != digest:
            raise ValueError("Invalid stored document or digest")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(raw)
        del raw
        documents[path] = digest
    if _digest(_json(documents).encode()) != member["profile"]["documents"]:
        raise ValueError("Incomplete managed document set")
    return member, documents


def _retire(raw, successor):
    """Preserve the authored body, line endings and frontmatter comments."""
    lead, front, body = split_frontmatter(raw)
    yaml = _rt_yaml()
    fields = yaml.load(front)
    fields["status"] = "deprecated"
    if successor is not None:
        fields["superseded_by"] = successor
    else:
        fields.pop("superseded_by", None)
    buf = io.StringIO()
    yaml.dump(fields, buf)
    eol = "\r\n" if "\r\n" in front else "\r" if "\r" in front else "\n"
    return lead + "---" + eol + buf.getvalue().replace("\n", eol) + "---" + body


def _edit(directory, concepts, documents, changes):
    """Accept each visible concept path once. Only full updates can replace its Markdown."""
    touched = set()
    for change in changes:
        name, op = change.get("path", ""), change.get("op")
        path = Path(name)
        if (not name.endswith(".md") or path.is_absolute() or path.as_posix() != name
                or "\\" in name or ":" in name or not name.isprintable()
                or any(p.startswith(".") or p in RESERVED for p in path.parts) or name in touched):
            raise ValueError(f"Expected a unique, visible concept path: {name!r}")
        touched.add(name)
        target = directory / path
        if op != "create" and (op not in ("update", "retire") or name not in concepts):
            raise ValueError(f"Expected create or an existing concept to update or retire: {name}")
        if op == "retire":
            successor = change.get("superseded_by")
            if change.keys() - {"path", "op", "superseded_by"} or (successor is not None and not successor.strip()):
                raise ValueError("Retirement accepts only an optional, non-empty superseded_by path")
            text = _retire(target.read_bytes().decode(), successor)
        else:
            if change.keys() != {"path", "op", "markdown"}:
                raise ValueError("Create and update require path and markdown")
            text = change["markdown"]
        try:
            if op == "create":
                target.parent.mkdir(exist_ok=True, parents=True)
            digest = sha256()
            with target.open("xb" if op == "create" else "wb") as stream:
                for block in _encoded_chunks(text):
                    if stream.tell() + len(block) > DOCUMENT_MAX_BYTES:
                        raise ValueError(f"Document exceeds {DOCUMENT_MAX_BYTES} bytes: {name}")
                    digest.update(block)
                    stream.write(block)
            documents[name] = "sha256:" + digest.hexdigest()
        except OSError as exc:
            if exc.errno not in (errno.ENAMETOOLONG, errno.EEXIST, errno.ENOTDIR, errno.EISDIR):
                raise
            raise ValueError(f"Cannot {op} {name!r}: {exc.strerror}") from exc


def _check_successors(bundle):
    """Check the final bundle, including redirects inherited from the previous publication."""
    from lokf.paths import concept_target

    successors = TopologicalSorter()
    for path, concept in bundle.concepts_by_path.items():
        if concept.data.get("status") != "deprecated" or "superseded_by" not in concept.data:
            continue
        successor = concept_target(bundle, concept, concept.data["superseded_by"])
        if successor is None or successor is concept:
            raise ValueError(f"Expected another concept in this bundle as successor of {path}")
        successors.add(successor.concept_id + ".md", path)
    try:
        successors.prepare()
    except CycleError as exc:
        cycle = " → ".join(exc.args[1])
        raise ValueError(f"Successor cycle: {cycle}") from exc


def _check_identities(bundle, changes, subjects, previous):
    for path, concept in bundle.concepts_by_path.items():
        if not isinstance(concept.data.get("id", ""), str):
            raise ValueError(f"Expected a string id in {path}")
    declared = set(subjects.values())
    if len(declared) != len(bundle.concepts) or bundle.projection_base in declared:
        raise ValueError("Concepts must have distinct graph identities within the bundle")
    created = set()
    for change in changes:
        name = change["path"]
        if name not in bundle.concepts_by_path:
            raise ValueError(f"Expected a typed concept: {name}")
        if change["op"] == "create":
            created.add(name)
    if previous:
        # A new context can change the expansion of a CURIE even in an untouched file.
        retained = subjects.copy() if created else subjects
        for path in created:
            del retained[path]
        if _digest(_json(retained).encode()) != previous:
            raise ValueError("An update must preserve every published concept identity")


class _Candidate:
    """One private copy shared by validation and graph capture."""

    def __init__(self, head, directory, *, initial=False):
        self.head = head
        self.root = directory
        self.bundle = directory / head.source.relative_to(head.root)
        # A 0.3 bundle's paths that leave it are checked against the files Git tracks in the source tree.
        self.tracked = TrackedFiles(directory, head.root)
        self.skip_markdown = None if initial else head.source
        self.previous = None
        self.bundle.mkdir(exist_ok=True, parents=True)

    def restore(self, db):
        member, self.documents = _restore(db, self.head, self.bundle)
        self.previous = member["profile"]["identities"]
        rows = db.execute("SELECT path FROM document_iris WHERE member=? AND path != 'index.md'",
                          (member["revision"],))
        self.concepts = {path for path, in rows}

    def stage(self, changes):
        """Assemble the expected tree from the bytes copied, restored and edited."""
        try:
            self.resources = _tree(self.head.root, destination=self.root, skip_markdown=self.skip_markdown)
        except (FileExistsError, IsADirectoryError, NotADirectoryError) as exc:
            raise ValueError("Resource path conflicts with a published document") from exc
        if not changes:
            self.documents = {}
            for path in bundle_markdown_files(self.bundle, for_snapshot=True):
                if path.name in RESERVED:
                    read_markdown(path)  # Even pages skipped by the model must be readable at the new pin.
                name = path.relative_to(self.bundle).as_posix()
                self.documents[name] = self.resources[path.relative_to(self.root).as_posix()]
            return self.resources

        _edit(self.bundle, self.concepts, self.documents, changes)
        prefix = self.bundle.relative_to(self.root)
        files = self.resources.copy()
        for name, digest in self.documents.items():
            path = prefix / name
            files[path.as_posix()] = digest
            for parent in path.parents:
                if not parent.parts or parent.as_posix() in files:
                    break
                files[parent.as_posix()] = None
        return files

    def validate(self, changes):
        if self.head.source.resolve() != self.head.source:
            raise ValueError("Bundle was redirected")
        try:
            self.project = _PinnedProject.capture(self.head.source)
        except Exception as exc:
            # LinkML and its import loaders raise different errors for unavailable inputs.
            return {"outcome": "incomplete", "error": f"Could not pin the project schema ({type(exc).__name__})."}
        files = self.stage(changes)
        digest = _digest(_json(files).encode())
        report, bundle, graph = _validate_bundle(self.bundle, root=self.root, project=self.project,
                                                 tracked=self.tracked, check_ids=True, check_refs=True,
                                                 check_resources=True, check_excerpts=True, **self.head.policy)
        result = report.as_dict()
        result["source"] = {"kind": "staged", "revision": digest, "reason": None}
        result["policy"] = self.head.policy
        if report.outcome == "valid" and (report.resources.get("unchecked") or report.excerpts.get("unchecked")):
            result["outcome"] = "incomplete"
        if result["outcome"] != "valid":
            return result
        subjects = self.project.subjects(bundle)
        _check_identities(bundle, changes, subjects, self.previous)
        _check_successors(bundle)
        validation = _digest(_json([digest, self.head.policy, report.checks]).encode())
        self.member = snapshots._project_member(bundle, self.documents, self.project, snapshots._SchemaProjection,
                                                validation=validation, subjects=subjects, graph=graph)
        if _tree(self.root) != files:
            raise ValueError("Staged inputs changed during validation")
        return result

    def publish(self, db, store, report):
        snapshots._store_member(db, self.bundle, store.stat(), self.member)
        try:
            changed = (_tree(self.head.root, skip_markdown=self.skip_markdown) != self.resources
                       or not self.project.unchanged()
                       # Git must still track the evidence the candidate's paths left the bundle for.
                       or self.tracked.listed and TrackedFiles(self.head.root).names() != self.tracked.names())
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("A required input became unavailable during staging") from exc
        if changed:
            raise ValueError("Bundle, evidence or schema changed during staging")
        snapshot = snapshots._publish(db, self.head.scope, "bundle", [self.member.info])
        generation = uuid4().hex
        db.execute("UPDATE publication SET generation=?", (generation,))
        return {"generation": generation, "snapshot": snapshot["snapshot"], "validation": report}


def initialize_store(source: Path, store: Path, *, writers: list[str], root: Path | None = None,
                     shacl: bool = False, strict: bool = False) -> dict:
    """Validate and import a bundle once. Keep the SQLite store outside the dedicated resource root."""
    source = Path(source).resolve(strict=True)
    root = Path(root).resolve(strict=True) if root is not None else source
    store = Path(store).resolve()
    if not source.is_dir() or not source.is_relative_to(root) or store.is_relative_to(root):
        raise ValueError("The resource root must contain the bundle and exclude the store")
    if any(p.startswith(".") for p in source.relative_to(root).parts):
        raise ValueError("Bundle must be visible under the resource root")
    policy = _policy(writers, shacl, strict)
    head = _Head(source, root, {"shacl": shacl, "strict": strict}, 1, "", "")
    with TemporaryDirectory(dir=store.parent, prefix=".lokf-import-") as directory:
        candidate = _Candidate(head, Path(directory), initial=True)
        report = candidate.validate([])
        if report["outcome"] != "valid":
            raise ValueError(f"Cannot import bundle: {_json(report)}")
        with snapshots._writer(store, head.scope) as db:
            if db.execute("SELECT 1 FROM head").fetchone():
                raise ValueError("Store already initialized")
            db.execute("CREATE TABLE publication (source TEXT, root TEXT, policy TEXT, epoch INTEGER, generation TEXT)")
            db.execute("INSERT INTO publication VALUES (?, ?, ?, 1, '')", (str(source), str(root), policy))
            db.execute("CREATE TABLE operations (writer TEXT, id TEXT, request TEXT, receipt TEXT,"
                       " PRIMARY KEY (writer, id)) WITHOUT ROWID")
            return candidate.publish(db, store, report)


def _receipt(db, writer, operation_id, request=None):
    row = db.execute("SELECT request, receipt FROM operations WHERE writer=? AND id=?",
                     (writer, operation_id)).fetchone()
    if row is None:
        return None
    if request is not None and row[0] != request:
        raise ValueError("Operation ID already used for a different request")
    return json.loads(row[1])


class ManagedBundle:
    """A trusted host binds one writer to one store for the lifetime of a connection."""

    def __init__(self, store: Path, writer: str):
        self.store = Path(store).resolve()
        self.writer = _identifier(writer)

    def get_publication(self) -> Publication:
        """Get the current generation for writes and the snapshot to pin for reads."""
        with _connection(self.store) as db:
            return _head(db, self.writer).info()

    def inspect_operation(self, operation_id: str) -> OperationReceipt:
        """Recover this writer's receipt. An unknown ID may still be in flight."""
        with _connection(self.store) as db:
            _head(db, self.writer)
            return _receipt(db, self.writer, _identifier(operation_id)) or {
                "operation_id": operation_id, "outcome": "unknown"}

    def propose_relations(self, min_confidence: float = 0.0) -> dict[str, object]:
        """Suggest relations at the current publication. Submit accepted edits as explicit updates."""
        with TemporaryDirectory(dir=self.store.parent, prefix=".lokf-propose-") as directory:
            with _connection(self.store) as db:
                head = _head(db, self.writer)
                member, _ = _restore(db, head, Path(directory))
            project = _PinnedProject.capture(head.source)
            if project.inputs.metadata()["revision"] != member["schema_revision"]:
                raise ValueError("The project schema has changed since publication")
            bundle = load_bundle(directory)
            bundle.origin = head.source
            rows = [proposal_row(p) for p in propose(bundle, vocabulary(project.inputs))
                    if p.confidence >= min_confidence]
            self.get_publication()  # Recheck access after preparing the suggestions.
            return {**head.info(), "proposals": rows}

    def apply_changes(self, expected_generation: str, operation_id: str,
                      changes: list[dict[str, str]]) -> OperationReceipt:
        """Publish one batch against get_publication's generation. Retry with identical arguments.

        Each change has op and a bundle-relative .md path. Use create or update with complete
        markdown, or retire with an optional relative superseded_by path. Use each path once.
        """
        _identifier(operation_id)
        _identifier(expected_generation)
        if not isinstance(changes, list) or not changes:
            raise ValueError("Expected a non-empty list of changes with string fields")
        for change in changes:
            if not isinstance(change, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                       for k, v in change.items()):
                raise ValueError("Expected a mapping of string fields for each change")
        changes = [dict(c) for c in changes]
        request = _request_digest(expected_generation, changes)
        candidate = None
        with ExitStack() as staging:
            with _connection(self.store) as db:
                head = _head(db, self.writer)
                prior = _receipt(db, self.writer, operation_id, request)
                if prior:
                    return prior
                if head.generation == expected_generation:
                    directory = staging.enter_context(TemporaryDirectory(dir=self.store.parent, prefix=".lokf-edit-"))
                    candidate = _Candidate(head, Path(directory))
                    candidate.restore(db)
            report = None
            if candidate:
                try:
                    report = candidate.validate(changes)
                except ValueError as exc:
                    report = {"outcome": "invalid", "error": _bounded(str(exc))}
                except FileNotFoundError:
                    report = {"outcome": "incomplete", "error": "A required input disappeared during staging"}
            with _connection(self.store, write=True) as db:
                current = _head(db, self.writer)
                # A concurrent retry may have won while we were validating.
                prior = _receipt(db, self.writer, operation_id, request)
                if prior:
                    return prior
                receipt = {"operation_id": operation_id, "expected_generation": expected_generation}
                if candidate is None or current.generation != expected_generation or current.epoch != head.epoch:
                    receipt.update(outcome="conflict", **current.info())
                elif report["outcome"] != "valid":
                    receipt.update(outcome=report["outcome"], validation=report)
                else:
                    db.execute("SAVEPOINT candidate")
                    try:
                        publication = candidate.publish(db, self.store, report)
                    except ValueError as exc:
                        db.execute("ROLLBACK TO candidate")
                        receipt.update(outcome="rejected", error=_bounded(str(exc)))
                    else:
                        receipt.update(outcome="published", **publication)
                db.execute("INSERT INTO operations VALUES (?, ?, ?, ?)",
                           (self.writer, operation_id, request, _json(receipt)))
                return receipt


def build_server(bundle: ManagedBundle):
    """Serve one writer's publication, proposal, mutation and recovery tools over MCP."""
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import ToolAnnotations
    from lokf.mcp_server import ReadServer, _version

    bundle.get_publication()
    server = ReadServer("lokf-authoring", version=_version(), instructions=(
        "Use get_publication to obtain the expected generation and a snapshot for the snapshot "
        "reader. Submit a complete batch with a fresh operation ID. After an interrupted reply "
        "inspect that ID or repeat exactly the same request."
    ))

    def expose(fn, *, write=False):
        @wraps(fn)
        def call(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except (ValueError, PermissionError) as exc:
                raise ToolError(_bounded(str(exc))) from exc
            except (OSError, sqlite3.Error) as exc:
                raise ToolError("Storage unavailable. Inspect the operation before retrying a write.") from exc
        server.tool(annotations=ToolAnnotations(read_only_hint=not write, idempotent_hint=True))(call)

    for fn in (bundle.get_publication, bundle.inspect_operation, bundle.propose_relations):
        expose(fn)
    expose(bundle.apply_changes, write=True)
    return server
