"""Managed batch publication, fencing, and recovery through the public entry points."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Barrier

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest
from typer.testing import CliRunner

from lokf import authoring
from lokf.authoring import ManagedBundle, configure_store, initialize_store
from lokf.cli import app
from lokf.snapshots import SnapshotReader, capture_snapshot

NOTE = "---\r\ntype: Person\r\ntitle: Pat  # keep\r\n---\r\nSee [Sam](sam.md).\r\n"
UPDATE = {"op": "update", "path": "note.md", "markdown": NOTE.replace("Pat", "Patricia")}
CREATE = {"op": "create", "path": "sam.md", "markdown": "---\ntype: Person\ntitle: Sam\n---\n"}


@pytest.fixture
def source(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "note.md").write_bytes(NOTE.encode())
    return kb


@pytest.fixture
def writer(source, tmp_path):
    store = tmp_path / "store.sqlite"
    initialize_store(source, store, writers=["pat", "sam"])
    return ManagedBundle(store, "pat")


def test_cli_and_stdio_publication_and_retirement(source, tmp_path):
    store = tmp_path / "store.sqlite"
    flags = ["--store", str(store), "--writer", "pat"]

    def cli(*args):
        result = CliRunner().invoke(app, ["managed", *args, *flags])
        assert result.exit_code == 0, result.output
        return json.loads(result.output)

    first = cli("init", str(source))

    async def run():
        params = StdioServerParameters(command=sys.executable, args=["-m", "lokf.cli", "managed", "mcp", *flags])
        async with stdio_client(params) as (r, w), ClientSession(r, w) as client:
            await client.initialize()
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert tools["propose_relations"].annotations.read_only_hint
            assert "apply" not in tools["propose_relations"].input_schema["properties"]
            assert "writer" not in tools["apply_changes"].input_schema["properties"]

            async def call(tool, **kw):
                result = await client.call_tool(tool, kw)
                assert not result.is_error, result.content
                return result.structured_content

            head = await call("get_publication")
            assert head["generation"] == first["generation"]
            assert await call("inspect_operation", operation_id="add") == {"operation_id": "add", "outcome": "unknown"}
            added = await call("apply_changes", expected_generation=head["generation"],
                               operation_id="add", changes=[UPDATE, CREATE])
            assert added["outcome"] == "published"
            assert await call("inspect_operation", operation_id="add") == added
            reuse = await client.call_tool("apply_changes", {"expected_generation": head["generation"],
                                                              "operation_id": "add", "changes": [CREATE]})
            assert reuse.is_error and "different request" in reuse.content[0].text
            suggestions = await call("propose_relations")
            assert suggestions["proposals"][0]["target"] == source.as_uri() + "/sam"
            assert (await call("get_publication"))["generation"] == added["generation"]
            return added

    second = asyncio.run(run())
    batch = tmp_path / "changes.json"
    batch.write_text(json.dumps([{"op": "retire", "path": "note.md", "superseded_by": "sam.md"}]))
    third = cli("apply", str(batch), "--expected-generation", second["generation"], "--operation-id", "retire")
    assert cli("inspect", "retire") == third
    assert cli("head")["snapshot"] == third["snapshot"]
    reader = SnapshotReader(store)
    assert reader.read_document("note.md", snapshot=first["snapshot"])["markdown"] == NOTE
    assert reader.read_document("note.md", snapshot=second["snapshot"])["markdown"] == UPDATE["markdown"]
    retired = reader.read_document(iri=source.as_uri() + "/note")
    assert "status: deprecated\r\n" in retired["markdown"] and "# keep" in retired["markdown"]
    assert retired["markdown"].endswith("---\r\nSee [Sam](sam.md).\r\n")
    assert reader.federated_sparql("ASK { ?s <http://purl.org/dc/terms/isReplacedBy> ?o }")["boolean"]
    assert reader.get_vocabulary()["snapshot"] == retired["snapshot"] == third["snapshot"]
    assert (source / "note.md").read_bytes() == NOTE.encode() and not (source / "sam.md").exists()


def test_retirement_checks_the_whole_successor_chain(source, tmp_path):
    store = tmp_path / "store.sqlite"
    note = source / "note.md"
    note.write_text("---\ntype: Person\nstatus: deprecated\nsuperseded_by: ./note.md\n---\n")
    with pytest.raises(ValueError, match="successor"):
        initialize_store(source, store, writers=["pat"])

    note.write_bytes(NOTE.encode())
    (source / "sam.md").write_text(CREATE["markdown"])
    initialize_store(source, store, writers=["pat"])
    writer = ManagedBundle(store, "pat")
    first = writer.get_publication()
    retire = {"op": "retire", "path": "note.md", "superseded_by": "sam.md"}
    back = {"op": "retire", "path": "sam.md", "superseded_by": "note.md"}
    rejected = writer.apply_changes(first["generation"], "cycle", [retire, back])
    assert rejected["outcome"] == "invalid" and "cycle" in rejected["validation"]["error"]
    assert writer.get_publication() == first

    chain = [retire, dict(back, superseded_by="new.md"), dict(CREATE, path="new.md")]
    published = writer.apply_changes(first["generation"], "chain", chain)
    assert published["outcome"] == "published"
    second = writer.get_publication()
    # Closing the chain changes only its last concept.
    rejected = writer.apply_changes(second["generation"], "close", [dict(back, path="new.md")])
    assert rejected["outcome"] == "invalid"
    assert writer.get_publication() == second


def test_managed_import_with_a_slot_named_like_a_prefix(source, tmp_path):
    schema = Path(__file__).parent / "fixtures" / "domain-vocabulary" / "names-a-slot-like-a-prefix.yaml"
    (tmp_path / "pyproject.toml").write_text(f'[tool.lokf]\nschema = "{schema.as_posix()}"\n')
    (source / "index.md").write_text("---\nbase_iri: https://example.org/kb/\ntitle: KB\n---\n")
    (source / "place.md").write_text(
        "---\ntype: Extension\nid: schema:Place\ntitle: A place\n"
        "sources: [{id: schema:Book, resource: https://example.org/book, excerpt: first}]\n---\n")
    store = tmp_path / "store.sqlite"
    initialize_store(source, store, writers=["pat"], strict=True)
    reader = SnapshotReader(store)
    assert (reader.read_document(iri="schema:Place")["path"]
            == reader.read_document(iri="http://schema.org/Place")["path"] == "place.md")

    (source / "other.md").write_text(
        "---\ntype: Extension\ntitle: Another place\n"
        "sources: [{id: http://schema.org/Book, resource: https://example.org/book, excerpt: second}]\n---\n")
    with pytest.raises(ValueError, match=r"excerpt\.conflict"):
        initialize_store(source, tmp_path / "conflict.sqlite", writers=["pat"], strict=True)


def test_failed_batch_and_write_boundaries(writer, source):
    initial = writer.get_publication()
    generation = initial["generation"]
    invalid = [CREATE, dict(UPDATE, markdown="---\ntype: [\n---\n")]
    receipt = writer.apply_changes(generation, "invalid", invalid)
    assert receipt["outcome"] == "invalid"
    assert receipt["validation"]["diagnostics"][0]["document"] == "note.md"
    assert writer.apply_changes(generation, "invalid", invalid) == receipt
    with pytest.raises(ValueError, match="different request"):
        writer.apply_changes(generation, "invalid", [CREATE])
    for i, name in enumerate(("../escape.md", ".private.md", "a/index.md", "log.md", "a\\alias.md",
                              "/other.md", "index.md/child.md", "note.md", "x" * 300 + ".md")):
        assert writer.apply_changes(generation, f"path-{i}", [dict(CREATE, path=name)])["outcome"] == "invalid"
    empty = {"op": "retire", "path": "note.md", "superseded_by": ""}
    assert writer.apply_changes(generation, "empty", [empty])["outcome"] == "invalid"
    changed = dict(UPDATE, markdown=NOTE.replace("type:", "id: another\ntype:"))
    assert writer.apply_changes(generation, "identity", [changed])["outcome"] == "invalid"
    unnamed = dict(CREATE, markdown=CREATE["markdown"].replace("type:", "id: _:sam\ntype:"))
    assert writer.apply_changes(generation, "blank", [unnamed])["outcome"] == "invalid"
    with pytest.raises(ValueError, match="scope"):
        capture_snapshot(source, writer.store)
    (source / "alias.md").symlink_to("note.md")
    assert "symbolic" in writer.apply_changes(generation, "link", [CREATE])["validation"]["error"]
    assert writer.get_publication() == initial
    with pytest.raises(ValueError, match="unavailable"):
        SnapshotReader(writer.store).read_document("sam.md")


def test_two_writers_and_retries_from_one_generation(writer, monkeypatch):
    sam = ManagedBundle(writer.store, "sam")
    first = writer.get_publication()
    ready = Barrier(2, timeout=30)
    validate = authoring._validate_bundle

    def overlap(*args, **kwargs):
        result = validate(*args, **kwargs)
        ready.wait()
        return result

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=2) as pool:
        patch.setattr(authoring, "_validate_bundle", overlap)
        results = list(pool.map(lambda w: w.apply_changes(first["generation"], "edit", [UPDATE]), [writer, sam]))
        assert sorted(r["outcome"] for r in results) == ["conflict", "published"]
        assert [w.inspect_operation("edit") for w in (writer, sam)] == results
        generation = writer.get_publication()["generation"]
        restore = [dict(UPDATE, markdown=NOTE)]
        a, b = pool.map(lambda _: writer.apply_changes(generation, "restore", restore), range(2))
    assert a == b and a["snapshot"] == first["snapshot"] and a["generation"] != first["generation"]
    assert sam.inspect_operation("restore")["outcome"] == "unknown"
    monkeypatch.setattr(authoring, "TemporaryDirectory", lambda **kw: pytest.fail("unexpected staging"))
    assert writer.apply_changes(generation, "restore", restore) == a
    assert writer.apply_changes(first["generation"], "stale", [CREATE])["outcome"] == "conflict"


def test_recheck_project_evidence_and_policy_before_commit(source, tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    source = source.rename(project / "kb")
    shutil.copyfile(Path(__file__).parents[1] / "lokf.yaml", project / "lokf.yaml")
    (project / "pyproject.toml").write_text('[tool.lokf]\nschema = "domain.yaml"\n')
    schema = project / "domain.yaml"
    schema.write_text("id: https://example.org/domain\nname: domain\nimports: [lokf]\n"
                      "default_prefix: ex\nprefixes: {ex: https://example.org/domain/}\n"
                      "classes: {Course: {is_a: Concept}}\n")
    (source / "index.md").write_text("---\nbase_iri: https://example.org/kb/\n---\n")
    (source / "class.md").write_text("---\nid: ex:course\ntype: Course\ntitle: Course\n"
                                     "sources: [{resource: evidence.txt, excerpt: blue}]\n---\n")
    evidence = project / "evidence.txt"
    evidence.write_text("blue sky")
    store = tmp_path / "managed.sqlite"
    init = initialize_store(source, store, writers=["pat"], root=project, shacl=True)
    assert init["validation"]["excerpts"]["local"] == 1
    assert init["validation"]["checks"]["shacl"] == "passed"
    writer = ManagedBundle(store, "pat")
    validate = authoring._validate_bundle
    original = schema.read_text()
    schema.write_text(original.replace("domain/", "other/"))
    drift = writer.apply_changes(init["generation"], "prefix", [UPDATE])
    assert drift["outcome"] == "invalid" and "identity" in drift["validation"]["error"]
    schema.write_text(original)

    def interrupted(operation, change):
        def interrupt(*args, **kwargs):
            result = validate(*args, **kwargs)
            assert result[0].outcome == "valid"
            change()
            return result

        monkeypatch.setattr(authoring, "_validate_bundle", interrupt)
        return writer.apply_changes(init["generation"], operation, [UPDATE])["outcome"]

    assert interrupted("evidence", lambda: evidence.write_text("cloudy")) == "rejected"
    evidence.write_text("blue sky")
    assert interrupted("schema", lambda: schema.write_text(schema.read_text() + "# changed\n")) == "rejected"
    (project / "lokf.yaml").rename(project / "missing.yaml")
    receipt = writer.apply_changes(init["generation"], "missing", [UPDATE])
    assert receipt["outcome"] == "incomplete" and writer.inspect_operation("missing") == receipt
    (project / "missing.yaml").rename(project / "lokf.yaml")
    assert interrupted("policy", lambda: configure_store(store, writers=["pat"], strict=True)) == "conflict"
    with pytest.raises(PermissionError):
        interrupted("access", lambda: configure_store(store, writers=[]))
    with pytest.raises(PermissionError):
        writer.inspect_operation("evidence")
    assert SnapshotReader(store).get_snapshot()["snapshot"] == init["snapshot"]


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_the_writer_checks_a_03_bundles_project_files_against_git(source, tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    source = source.rename(project / "kb")
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (project / "evidence.txt").write_text("blue sky")
    (project / "notes.txt").write_text("blue sky")
    subprocess.run(["git", "-C", str(project), "add", "evidence.txt"], check=True)
    (source / "index.md").write_text('---\nbase_iri: https://example.org/kb/\nokf_version: "0.3"\n---\n')
    (source / "class.md").write_text("---\ntype: Person\ntitle: Course\n"
                                     "sources: [{resource: ../evidence.txt, excerpt: blue}]\n---\n")
    store = tmp_path / "managed.sqlite"
    init = initialize_store(source, store, writers=["pat"], root=project)
    assert init["validation"]["outcome"] == "valid", init["validation"]
    assert init["validation"]["excerpts"]["local"] == 1
    writer = ManagedBundle(store, "pat")
    untracked = {"op": "update", "path": "class.md", "markdown": (source / "class.md").read_text()
                 .replace("evidence.txt", "notes.txt")}
    receipt = writer.apply_changes(init["generation"], "untracked", [untracked])
    assert receipt["outcome"] == "invalid"
    messages = [d["message"] for d in receipt["validation"]["diagnostics"]]
    assert any(f"names no file Git tracks in resource root {project}" in m for m in messages), messages
    # Evidence Git stops tracking after validation is not published either.
    validate = authoring._validate_bundle

    def interrupt(*args, **kwargs):
        result = validate(*args, **kwargs)
        assert result[0].outcome == "valid"
        subprocess.run(["git", "-C", str(project), "rm", "-q", "--cached", "evidence.txt"], check=True)
        return result

    monkeypatch.setattr(authoring, "_validate_bundle", interrupt)
    retitled = {"op": "update", "path": "class.md", "markdown": (source / "class.md").read_text()
                .replace("Course", "Courses")}
    receipt = writer.apply_changes(init["generation"], "untracked-late", [retitled])
    assert receipt["outcome"] == "rejected" and "changed during staging" in receipt["error"]
    assert SnapshotReader(store).get_snapshot()["snapshot"] == init["snapshot"]
    monkeypatch.undo()
    subprocess.run(["git", "-C", str(project), "add", "evidence.txt"], check=True)
    assert writer.apply_changes(init["generation"], "tracked-again", [retitled])["outcome"] == "published"


def test_process_exit_before_during_and_after_publication(writer):
    script = """
import os, sys
from lokf import snapshots
from lokf.authoring import ManagedBundle
writer = ManagedBundle(sys.argv[1], 'pat')
publish = snapshots._publish
def stop(*args, **kwargs):
    publish(*args, **kwargs)
    assert writer.get_publication()["generation"] == sys.argv[2]
    os._exit(71)
if sys.argv[3] == 'before':
    snapshots._store_member = lambda *args: os._exit(70)
elif sys.argv[3] == 'during':
    snapshots._publish = stop
writer.apply_changes(sys.argv[2], 'op', [{'op': 'retire', 'path': 'note.md'}])
os._exit(72)
"""
    head = writer.get_publication()
    for phase, code in (("before", 70), ("during", 71), ("after", 72)):
        result = subprocess.run([sys.executable, "-c", script, str(writer.store), head["generation"], phase],
                                timeout=60)
        assert result.returncode == code
        restarted = ManagedBundle(writer.store, "pat")
        receipt = restarted.inspect_operation("op")
        if phase != "after":
            assert receipt["outcome"] == "unknown" and restarted.get_publication() == head
        else:
            assert receipt["outcome"] == "published"
            assert restarted.apply_changes(head["generation"], "op", [{"op": "retire", "path": "note.md"}]) == receipt
            doc = SnapshotReader(writer.store).read_document("note.md")
            assert doc["snapshot"] == receipt["snapshot"] and "status: deprecated" in doc["markdown"]
